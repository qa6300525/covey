import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import type { LaunchData, LaunchModel, LaunchPayload, LaunchWorkspace, SayFile, SettingsOption, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import {
  disambiguatePeers,
  displayWorkspaceForNode,
  LOCAL_NODE_LABEL,
  LOCAL_NODE_PICKER_LABEL,
  mergeLaunchWorkspacesMulti,
  nodeSyncStatus,
  normalizePeerLaunchData,
  peerForWorkspace,
  peerLastSync,
  peerUrlForTopic,
  rawPeerWorkspace,
  type PeerInfo,
} from '@client/src/api/peer';
import { newOpId, SNAPSHOT_KEY, useAllPeerSettings, usePeers, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { isEndedProject, joinable, joinBlock } from './joinPlan';
import { inheritedWorkspace, newLocalTopic, openedNumber } from './workspaceView';
import { pref, setPref } from './lib';
import { opWords } from './opWords';
import { sendOp, type OpResult } from './sendOp';

/* ---------- 联动（和飞书启动卡一样，只有这几条；v17） ---------- */
export type Sel = Omit<LaunchPayload, 'text'>;

const modelOf = (d: LaunchData, key: string): LaunchModel | undefined => d.models.find((m: LaunchModel) => m.key === key);
const workspaceOf = (d: LaunchData, name: string): LaunchWorkspace | undefined => d.workspaces.find((w: LaunchWorkspace) => w.name === name);

/** 一项选择画成什么（设置页「配置」和启动、换配置面板共用）：只有一个选项是只读文字，其余一律下拉（含关/开、原目录/独立 worktree） */
export function pickKind(options: SettingsOption[]): 'one' | 'sel' {
  return options.length <= 1 ? 'one' : 'sel';
}

/** 规则 3：换了模型，思考预算取新模型的 start_budget；工作模式取第一个（没有就空）；不能脱敏的模型脱敏视为 off */
export function withModel(m: LaunchModel, sel: Sel): Sel {
  return { ...sel, model: m.key, effort: m.start_budget, work_mode: m.work_modes[0] ?? '', redaction: m.redaction ? sel.redaction : 'off' };
}

/** 选项 = models 里出现过的值，按出现顺序 */
function uniq(d: LaunchData, pick: (m: LaunchModel) => [string, string], keep: (m: LaunchModel) => boolean = () => true): SettingsOption[] {
  const out: SettingsOption[] = [];
  for (const m of d.models) {
    if (!keep(m)) continue;
    const [value, text] = pick(m);
    if (!out.some((o: SettingsOption) => o.value === value)) out.push({ value, text });
  }
  return out;
}
export const harnessOptions = (d: LaunchData): SettingsOption[] => uniq(d, (m: LaunchModel) => [m.harness, m.harness_title]);
export const providerOptions = (d: LaunchData, harness: string): SettingsOption[] =>
  uniq(d, (m: LaunchModel) => [m.provider, m.provider_title], (m: LaunchModel) => m.harness === harness);

/** 规则 2：换 Harness */
export function pickHarness(d: LaunchData, sel: Sel, harness: string): Sel {
  const cur: LaunchModel | undefined = modelOf(d, sel.model);
  if (cur?.harness === harness) return sel;
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.harness === harness);
  return m ? withModel(m, sel) : sel;
}
/** 规则 2：换供应商 */
export function pickProvider(d: LaunchData, sel: Sel, provider: string): Sel {
  const cur: LaunchModel | undefined = modelOf(d, sel.model);
  if (!cur) return sel;
  const pool: LaunchModel[] = d.models.filter((x: LaunchModel) => x.harness === cur.harness && x.provider === provider);
  if (pool.some((x: LaunchModel) => x.key === cur.key)) return sel;
  return pool[0] ? withModel(pool[0], sel) : sel;
}
export function pickModel(d: LaunchData, sel: Sel, key: string): Sel {
  const m: LaunchModel | undefined = modelOf(d, key);
  return m && m.key !== sel.model ? withModel(m, sel) : sel;
}
/** 远端执行目标支持的 Harness 列表：显式数组原样返回（含空数组，fail-closed），仅旧快照缺失字段时回退默认 */
export function remoteHarnessesOf(ws: LaunchWorkspace | undefined): string[] {
  if (!ws?.exec_node) return [];
  return Array.isArray(ws.harnesses) ? ws.harnesses : ['agy', 'claude', 'codex'];
}

export interface RemoteExecNodeGroup {
  /** exec_node 名称（如 'mac'、'win-pc'） */
  node: string;
  /** 该远端执行节点下的全部已登记工作区/工作目录 */
  workspaces: LaunchWorkspace[];
  /** 切换到该节点时默认选中的工作区：优先取同名工作区（如 name === 'mac'），否则取首个 */
  defaultWorkspace: LaunchWorkspace;
  /** 该节点的在线态：任一工作区为 true 视为在线，全为 false 视为离线，否则 undefined */
  online: boolean | undefined;
}

/** 按 exec_node 聚合远端工作区：使「执行位置」行每个远端节点只占一个按钮，其下目录交给「工作目录」选择器 */
export function remoteExecNodes(workspaces: readonly LaunchWorkspace[]): RemoteExecNodeGroup[] {
  const byNode = new Map<string, LaunchWorkspace[]>();
  for (const w of workspaces) {
    if (!w.exec_node) continue;
    const list = byNode.get(w.exec_node);
    if (list) list.push(w);
    else byNode.set(w.exec_node, [w]);
  }
  const out: RemoteExecNodeGroup[] = [];
  for (const [node, list] of byNode.entries()) {
    const defaultWorkspace = list.find((w) => w.name === node) ?? list[0];
    const online = list.some((w) => w.exec_online === true)
      ? true
      : list.every((w) => w.exec_online === false)
        ? false
        : undefined;
    out.push({ node, workspaces: list, defaultWorkspace, online });
  }
  return out;
}

/** 返回当前执行位置下可选的工作区/工作目录列表：本机取无 exec_node 的目录，远端取同 exec_node 的全部目录 */
export function workspacesForExecNode(
  workspaces: readonly LaunchWorkspace[],
  execNode: string | undefined,
): LaunchWorkspace[] {
  if (!execNode) return workspaces.filter((w) => !w.exec_node);
  return workspaces.filter((w) => w.exec_node === execNode);
}

/** 规则 4：换工作区 */
export function pickWorkspace(d: LaunchData, sel: Sel, name: string): Sel {
  const ws: LaunchWorkspace | undefined = workspaceOf(d, name);
  let next: Sel = { ...sel, workspace: name };
  if (!ws) return next;
  const cur: LaunchModel | undefined = modelOf(d, sel.model);
  const allowed: string[] = ws.exec_node ? remoteHarnessesOf(ws) : (ws.harnesses ?? []);
  if (allowed.length && cur && !allowed.includes(cur.harness)) {
    const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => allowed.includes(x.harness));
    if (m) next = withModel(m, next);
  }
  if (ws.device || ws.exec_node) next = { ...next, run_mode: 'direct' };
  return next;
}
export const onDevice = (d: LaunchData, sel: Sel): boolean => {
  const ws = workspaceOf(d, sel.workspace);
  return !!(ws?.device || ws?.exec_node);
};

export interface LaunchNodeOption {
  /** 'local' 表示主节点，其余为 peer.url（如 'node:win-pc'） */
  key: string;
  peerUrl: string | null;
  /** 选择器里展示的完整名称（如「主节点（本机）」「数据机 win-pc」） */
  label: string;
  /** 摘要标签里的短名（如「主节点」「数据机 win-pc」） */
  shortLabel: string;
  isPeer: boolean;
  online: boolean;
  state: 'online' | 'offline' | 'unknown';
  statusLabel: string;
  statusDetail: string;
  /** 是否有可用的开题配置（launch 目录） */
  available: boolean;
}

/** 构造新建会话的「机器节点」可选项列表（主节点 + 全部已接入副节点，含在线状态与可用性） */
export function buildLaunchNodes(params: {
  localAvailable: boolean;
  localLastSync?: string | null;
  peers: readonly PeerInfo[];
  peerAvailable: ReadonlySet<string>;
  peerLastSyncByUrl?: ReadonlyMap<string, string | undefined>;
  nowMs?: number;
}): LaunchNodeOption[] {
  const nowMs = params.nowMs ?? Date.now();
  const localSt = nodeSyncStatus(params.localLastSync, nowMs);
  const out: LaunchNodeOption[] = [
    {
      key: 'local',
      peerUrl: null,
      label: LOCAL_NODE_PICKER_LABEL,
      shortLabel: LOCAL_NODE_LABEL,
      isPeer: false,
      online: localSt.online,
      state: localSt.state,
      statusLabel: localSt.label,
      statusDetail: localSt.detail,
      available: params.localAvailable,
    },
  ];
  for (const peer of disambiguatePeers(params.peers)) {
    const syncAt = params.peerLastSyncByUrl?.get(peer.url) ?? peer.last_sync;
    const st = nodeSyncStatus(syncAt, nowMs);
    out.push({
      key: peer.url,
      peerUrl: peer.url,
      label: peer.label,
      shortLabel: peer.label,
      isPeer: true,
      online: st.online,
      state: st.state,
      statusLabel: st.label,
      statusDetail: st.detail,
      available: params.peerAvailable.has(peer.url),
    });
  }
  return out;
}

/** 一行标签：[机器节点] · Harness · 模型 · 思考 <预算> · 工作区 · 运行方式 · 脱敏/不脱敏（有工作模式加一个） */
export function summaryTags(d: LaunchData, sel: Sel, nodeLabel?: string, showPlace = true): string[] {
  const m: LaunchModel | undefined = modelOf(d, sel.model);
  const out: string[] = [];
  const remote = workspaceOf(d, sel.workspace)?.exec_node;
  if (remote) out.push(`模型在${nodeLabel || LOCAL_NODE_LABEL}`, `远端执行 · ${remote}`);
  else if (nodeLabel) out.push(nodeLabel);
  out.push(m?.harness_title ?? sel.model, m?.label ?? sel.model);
  out.push(`思考 ${m?.budgets.find((b: SettingsOption) => b.value === sel.effort)?.text ?? sel.effort}`);
  // 卡上的叫法去掉括号里的说明（“自适应（按任务自己定）”→“自适应”）
  if (sel.work_mode) out.push((m?.work_mode_texts?.[sel.work_mode] ?? sel.work_mode).split('（')[0]);
  const wsText: string =
    nodeLabel && nodeLabel !== LOCAL_NODE_LABEL
      ? displayWorkspaceForNode(sel.workspace, { isPeer: true, label: nodeLabel })
      : sel.workspace;
  if (showPlace && wsText !== remote) out.push(wsText);
  if (showPlace || sel.run_mode === 'worktree') out.push(d.run_modes.find((r: SettingsOption) => r.value === sel.run_mode)?.text ?? sel.run_mode);
  out.push(m?.redaction && sel.redaction === 'on' ? '脱敏' : '不脱敏');
  return out;
}

/* ---------- 选择的状态：没动过就跟着快照的 preselect，动过就保留到发出；A、B 两处共用 ---------- */
interface Store {
  manualWorkspace?: boolean;
  touched: Sel | null;
  /** 用户明确选中的目标节点唯一标识：undefined 未主动选择，null 明确选了主节点，string 明确选了该 peer.url */
  targetPeerUrl?: string | null;
  mode: 'butler' | 'new';
  open: boolean;
}
let store: Store = { touched: null, targetPeerUrl: undefined, mode: pref('launch_mode', 'butler') === 'new' ? 'new' : 'butler', open: false };
const listeners = new Set<() => void>();
const put = (p: Partial<Store>): void => {
  store = { ...store, ...p };
  listeners.forEach((l: () => void) => l());
};
const useStore = (): Store =>
  useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => store,
  );

/** late：等满了 Covey 还没回音（不是失败：操作还在发件箱里，Covey 回来会照开；说法同 opWords，P1-C2） */
export type Phase = 'idle' | 'sending' | 'done' | 'failed' | 'late';
type ProjectJoin = (topic: SnapshotTopic, project: SnapshotProject) => Promise<boolean>;

export interface LaunchBox {
  projects: SnapshotProject[];
  project?: SnapshotProject;
  projectKey: string;
  selectProject: (key: string) => void;
  inherited: boolean;
  chooseWorkspace: (name: string) => void;
  restorePlace: () => void;
  data: LaunchData;
  sel: Sel;
  mode: 'butler' | 'new';
  open: boolean;
  setMode: (m: 'butler' | 'new') => void;
  setOpen: (v: boolean) => void;
  edit: (f: (d: LaunchData, s: Sel) => Sel) => void;
  setRedaction: (v: 'on' | 'off') => void;
  phase: Phase;
  message: string;
  /** 目标数据机地址（选中数据机工作区时有值，本机为 undefined） */
  peerUrl?: string;
  /** 可选机器节点列表（主节点 + 所有已接入副节点，含在线状态） */
  nodes: LaunchNodeOption[];
  /** 当前选中的机器节点 key（'local' 或 peer.url） */
  selectedNodeKey: string;
  /** 当前选中的机器节点短名（'主节点' 或副节点名称） */
  selectedNodeLabel: string;
  /** 切换目标机器节点（null 切回主节点） */
  selectNode: (peerUrl: string | null) => void;
  /** 当前选中机器节点自己的工作区列表 */
  activeWorkspaces: LaunchWorkspace[];
  /** 当前选中机器节点离线或配置不可用时的提示 */
  nodeHint?: string;
  executionBlocked?: string;
  /** 发出；done 时调用 onDone（清输入框）；之后等话题出现在快照里再跳过去 */
  send: (text: string, onDone: () => void, files?: SayFile[]) => void;
}

const sleep = (ms: number): Promise<void> => new Promise<void>((r) => window.setTimeout(r, ms));

/** 页面用的开新话题：没有 launch 块（旧 Covey）是 null；配置了数据机时把数据机工作区一并纳入工作区下拉 */
export function useLaunchBox(join?: ProjectJoin): LaunchBox | null {
  const { data: settings, isError } = useSettings();
  const { data: snap } = useSnapshot();
  const { data: peerSettingsMap } = useAllPeerSettings();
  const peers = usePeers();
  const st: Store = useStore();
  const [projectKey, selectProject] = useState('');
  const qc = useQueryClient();
  const nav = useNavigate();
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState<string>('');
  const alive = useRef<boolean>(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 先等本机目录，避免冷启动时把同名整机当成默认的执行位置。
  if (settings === undefined) return null;
  const saved = settings?.data?.launch;
  const localLaunch = isError && saved
    ? { ...saved, workspaces: saved.workspaces.map((w) => w.exec_node ? { ...w, exec_online: undefined } : w) }
    : saved;
  const executionPeers = new Set(
    localLaunch?.workspaces.filter((w) => w.exec_node).map((w) => `node:${w.exec_node}`),
  );
  // Only retire the duplicate launch route. History and existing topics still use the full peer registry.
  const safePeers: PeerInfo[] = disambiguatePeers(peers).filter((p) => !executionPeers.has(p.url));
  const peerByUrl = new Map<string, PeerInfo>(safePeers.map((p) => [p.url, p]));
  const peerEntries: Array<{ peer: PeerInfo; raw: LaunchData; normalized: LaunchData }> = [];
  for (const peer of safePeers) {
    const raw: LaunchData | undefined = peerSettingsMap?.[peer.url]?.data?.launch;
    if (raw) peerEntries.push({ peer, raw, normalized: normalizePeerLaunchData(raw, peer) });
  }
  const entryByUrl = new Map(peerEntries.map((e) => [e.peer.url, e]));
  const firstPeerEntry = peerEntries[0] ?? null;
  if (!localLaunch && !firstPeerEntry) return null;

  const allWorkspaces: LaunchWorkspace[] = mergeLaunchWorkspacesMulti(
    localLaunch,
    peerEntries.map((e) => ({ peer: e.peer, launch: e.raw })),
  );
  const resolvePeerForWs = (ws: string | null | undefined): PeerInfo | null => peerForWorkspace(ws, safePeers);
  const localWsNames = new Set((localLaunch?.workspaces ?? []).map((w) => w.name));

  // 优先按显式绑定的 targetPeerUrl 锁定目标节点；未显式绑定（undefined）时从已选工作区反查全量 safePeers：
  // 仅当明确匹配到某个副节点或本机工作区时才确定归属，未发现节点前保持 undefined（绝不误锁死为本机）
  const touchedPeer = st.touched ? resolvePeerForWs(st.touched.workspace) : null;
  const touchedIsLocal: boolean = !!st.touched && localWsNames.has(st.touched.workspace);
  const touchedPeerUrl: string | null | undefined = st.touched
    ? (touchedPeer ? touchedPeer.url : touchedIsLocal ? null : undefined)
    : undefined;
  const boundPeerUrl: string | null | undefined =
    st.targetPeerUrl !== undefined
      ? st.targetPeerUrl
      : st.touched
        ? touchedPeerUrl
        : localLaunch
          ? null
          : (firstPeerEntry?.peer.url ?? null);

  const boundPeer: PeerInfo | null = boundPeerUrl ? (peerByUrl.get(boundPeerUrl) ?? { label: boundPeerUrl, url: boundPeerUrl }) : null;
  const activeEntry = boundPeerUrl ? (entryByUrl.get(boundPeerUrl) ?? null) : null;
  // 已绑定到某个副节点但该节点设置刷新失败/不可用时，绝不静默改投到其他副节点或主节点
  const targetUnavailable: boolean = !!boundPeerUrl && !activeEntry;
  const targetLocalUnavailable: boolean = boundPeerUrl === null && !localLaunch;
  // 若已选工作区既不在主节点也不属于任何已发现的副节点（如冷启动 /api/me 未完成、或传入冲突裸名），同样阻止静默错投
  const ambiguousWorkspace: boolean = !!st.touched && boundPeerUrl === undefined;

  const activeBase: LaunchData = activeEntry
    ? activeEntry.normalized
    : (localLaunch ?? firstPeerEntry!.normalized);
  const data: LaunchData = { ...activeBase, workspaces: allWorkspaces };
  const activeWorkspaces: LaunchWorkspace[] = boundPeerUrl
    ? (activeEntry?.normalized.workspaces ?? [])
    : (localLaunch?.workspaces ?? []);
  const activeWsNames = new Set(activeWorkspaces.map((w) => w.name));
  const fallbackWs: string =
    (data.preselect.workspace && activeWsNames.has(data.preselect.workspace)
      ? data.preselect.workspace
      : activeWorkspaces[0]?.name) ?? data.preselect.workspace;
  const nodeReady: boolean = !targetUnavailable && !targetLocalUnavailable && !ambiguousWorkspace;
  const kept: Sel | null = st.touched && modelOf(data, st.touched.model) ? st.touched : null;
  const rawSel: Sel =
    kept ??
    (st.touched && touchedPeerUrl === boundPeerUrl
      ? { ...data.preselect, workspace: st.touched.workspace }
      : (targetUnavailable || ambiguousWorkspace) && st.touched
        ? st.touched
        : data.preselect);
  // 节点配置可用后，若工作区为空或不属于当前节点有效工作区（如从“离线无配置”恢复同步），自动回填该节点默认工作区并保留用户选定的模型/预算
  const initial: Sel =
    nodeReady && fallbackWs && (!rawSel.workspace || (activeWsNames.size > 0 && !activeWsNames.has(rawSel.workspace)))
      ? pickWorkspace(data, { ...rawSel, workspace: fallbackWs }, fallbackWs)
      : rawSel;
  // 网页开题本身不接收专项键。只有本机明确支持收进专项时，才提供两步操作。
  const projects = join && settings?.data?.ops?.includes('project_join') && !boundPeerUrl
    ? (snap?.projects ?? []).filter((p) => !p.is_steward && !p.expired && !isEndedProject(p))
    : [];
  const project = projects.find((p) => p.key === projectKey);
  const inherited = project && !st.manualWorkspace && nodeReady
    ? inheritedWorkspace(project, activeWorkspaces) : '';
  const selected = inherited ? pickWorkspace(data, initial, inherited) : initial;
  const workspace = workspaceOf(data, selected.workspace);
  const execNode = workspace?.exec_node;
  const executionBlocked = projectKey && !project
    ? '所选专项已不可用，请重新选择所属专项或改为普通话题'
    : execNode && !workspace.exec_online
    ? `远端 · ${execNode} ${workspace.exec_online === false ? '已离线，请启动执行端' : '状态未确认，请稍后重试'}`
    : undefined;
  const sel = execNode ? pickWorkspace(data, selected, selected.workspace) : selected;
  const peerUrl: string | undefined = boundPeerUrl ?? undefined;
  const selectedNodeKey: string = boundPeerUrl ?? 'local';
  const peerAvailable = new Set<string>(peerEntries.map((e) => e.peer.url));
  const peerLastSyncByUrl = new Map<string, string | undefined>(
    safePeers.map((p) => [p.url, peerLastSync(p.url) ?? p.last_sync ?? peerSettingsMap?.[p.url]?.at]),
  );
  const nodes: LaunchNodeOption[] = buildLaunchNodes({
    localAvailable: !!localLaunch,
    localLastSync: snap ? (snap.local_synced_at !== undefined ? snap.local_synced_at : snap.synced_at) : settings?.at,
    peers: safePeers,
    peerAvailable,
    peerLastSyncByUrl,
  });
  const selectedNode: LaunchNodeOption | undefined = nodes.find((n) => n.key === selectedNodeKey);
  const selectedNodeLabel: string = selectedNode?.shortLabel ?? (boundPeer?.label || LOCAL_NODE_LABEL);
  const nodeHint: string | undefined = targetUnavailable
    ? `${boundPeer?.label ?? boundPeerUrl} 当前暂无可用开题配置（可能已离线或未同步），暂无法直接发送`
    : targetLocalUnavailable
      ? '主节点开题配置当前不可用，请稍后重试或切换其他节点'
      : selectedNode && !selectedNode.online
        ? `${selectedNode.label} 当前显示${selectedNode.statusLabel}（${selectedNode.statusDetail}），发出后需等该节点恢复同步才会执行`
        : undefined;

  const selectNode = (nextPeerUrl: string | null): void => {
    // 发送进行中/等待回执期间禁止切节点或重置发送状态，防止同一草稿重复入队
    if (phase === 'sending') return;
    // 点击当前已选中的节点直接 no-op
    if (nextPeerUrl === (boundPeerUrl ?? null)) return;
    put({ manualWorkspace: false });
    setMessage('');
    setPhase('idle');
    if (nextPeerUrl === null) {
      if (localLaunch) {
        put({ touched: { ...localLaunch.preselect }, targetPeerUrl: null });
      } else {
        put({ touched: { ...sel, workspace: '' }, targetPeerUrl: null });
      }
      return;
    }
    const nextEntry = entryByUrl.get(nextPeerUrl) ?? null;
    if (nextEntry) {
      put({ touched: { ...nextEntry.normalized.preselect }, targetPeerUrl: nextPeerUrl });
      return;
    }
    put({ touched: { ...sel, workspace: '' }, targetPeerUrl: nextPeerUrl });
  };

  const edit = (f: (d: LaunchData, s: Sel) => Sel): void => {
    const rawNext: Sel = f(data, sel);
    // 仅当修改了工作区时才按工作区反推目标节点；改思考预算/模型/Harness 等配置必须保持当前已选机器节点，不得被旧工作区改写
    if (rawNext.workspace === sel.workspace) {
      // 专项带出的默认值不写回全局选择，换专项或取消归属后仍使用原来的工作区。
      put({ touched: inherited && !store.manualWorkspace ? { ...rawNext, workspace: initial.workspace } : rawNext });
      return;
    }
    const nextPeer = resolvePeerForWs(rawNext.workspace);
    const nextIsLocal: boolean = localWsNames.has(rawNext.workspace);
    // 只有明确匹配到副节点或本机工作区时才锁定 targetPeerUrl；冷启动节点尚未发现时置为 undefined 待恢复后自动重绑
    const nextPeerUrl: string | null | undefined = nextPeer ? nextPeer.url : nextIsLocal ? null : undefined;
    if (nextPeerUrl !== boundPeerUrl) {
      const nextEntry = nextPeerUrl ? (entryByUrl.get(nextPeerUrl) ?? null) : null;
      const nextBase: LaunchData | undefined = nextPeerUrl ? nextEntry?.normalized : nextPeerUrl === null ? localLaunch : undefined;
      if (nextBase) {
        const nextData: LaunchData = { ...nextBase, workspaces: allWorkspaces };
        const switched: Sel = pickWorkspace(nextData, { ...nextBase.preselect, workspace: rawNext.workspace }, rawNext.workspace);
        put({ touched: switched, targetPeerUrl: nextPeerUrl });
        return;
      }
      put({ touched: rawNext, targetPeerUrl: nextPeerUrl });
      return;
    }
    put({ touched: rawNext, targetPeerUrl: nextPeerUrl });
  };

  const chooseWorkspace = (name: string): void => {
    put({ manualWorkspace: true });
    edit((d, s) => pickWorkspace(d, s, name));
  };
  const restorePlace = (): void => {
    const fallback = activeWorkspaces.find((w) => w.name === fallbackWs);
    if (!fallback) return;
    put({ manualWorkspace: false, touched: pickWorkspace(data, { ...sel, run_mode: data.preselect.run_mode }, fallback.name) });
  };

  const send = (text: string, onDone: () => void, files: SayFile[] = []): void => {
    const value: string = text.trim();
    if (!value || phase === 'sending' || executionBlocked) return;
    const allowedRemote = remoteHarnessesOf(workspace);
    if (execNode && !allowedRemote.includes(modelOf(data, sel.model)?.harness ?? '')) {
      if (!allowedRemote.length) {
        setPhase('failed');
        setMessage(`远端执行 ${execNode} 当前没有可用的 Harness（请检查 exec_targets.json 配置）`);
        return;
      }
      const names = allowedRemote
        .map((h) => data.models.find((m) => m.harness === h)?.harness_title ?? h)
        .join(' / ');
      setPhase('failed');
      setMessage(`远端执行 ${execNode} 需要 ${names}，当前没有可用模型`);
      return;
    }
    if (targetUnavailable) {
      setPhase('failed');
      setMessage(`${boundPeer?.label ?? boundPeerUrl} 当前不可用（设置刷新失败），已阻止发送，请稍后重试或切换工作区`);
      return;
    }
    if (targetLocalUnavailable) {
      setPhase('failed');
      setMessage('本机开题配置当前不可用，已阻止发送，请稍后重试或切换工作区');
      return;
    }
    if (ambiguousWorkspace) {
      setPhase('failed');
      setMessage(`工作区「${sel.workspace}」归属不明确，请从下拉列表重新选择目标节点工作区`);
      return;
    }
    const rawWs: string = activeEntry
      ? rawPeerWorkspace(sel.workspace, activeEntry.peer, activeEntry.raw.preselect.workspace || 'workspace')
      : sel.workspace;
    const payload: LaunchPayload = {
      ...sel,
      workspace: rawWs,
      text: value,
      run_mode: onDevice(data, sel) ? 'direct' : sel.run_mode,
      ...(files.length ? { files } : {}),
    };
    const previous = new Set(snap?.topics?.map((t) => t.key));
    setPhase('sending');
    setMessage('');
    void (async (): Promise<void> => {
      const show = (p: Phase, m: string): void => {
        if (alive.current) {
          setPhase(p);
          setMessage(m);
        }
      };
      // 开话题要先取回附件，回执可能比别的操作慢：多等一会（2 分钟），等满了也不算失败
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'launch', payload: { ...payload } }, undefined, () => !alive.current, 120000, peerUrl);
      if (r.phase === 'unsent' || r.phase === 'failed') {
        show('failed', opWords(r.phase, r.message));
        return;
      }
      if (r.phase === 'timeout') {
        show('late', opWords('timeout'));
        return;
      }
      put({ touched: null, targetPeerUrl: undefined, manualWorkspace: false });
      if (alive.current) onDone();
      const num = project ? openedNumber(r.message) : Number(/T(\d+)/.exec(r.message)?.[1] ?? 0);
      if (!project) show('done', r.message);
      else show('sending', `话题已开，正在等同步后收进「${project.title}」…`);
      // 等新话题推上来再跳：按目标机器匹配 T 号，防止本机与多台数据机同号跳错
      for (let k = 0; num && k < 90 && alive.current; k += 1) {
        if (k > 0) await sleep(k < 12 ? 350 : 1000);
        if (!alive.current) return;
        await qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' });
        if (!alive.current) return;
        const fresh = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
        if (!fresh) continue;
        const t = project
          ? newLocalTopic(fresh, num, previous, (key) => !peerUrlForTopic(key))
          : fresh.topics.find((x) => x.number === num && x.kind === 'topic' && (peerUrlForTopic(x.key) ?? undefined) === peerUrl);
        if (!t) continue;
        if (project && t.project_key !== project.key) {
          const target = fresh.projects.find((p) => p.key === project.key);
          if (!join || !joinable(t, fresh.butler_key) || !target || target.expired || joinBlock(t, target, fresh.projects)) {
            show('done', `T${num} 已开，归属或目标专项有变化，未自动收进。请到话题页查看。`);
            return;
          }
          // 只收进这一条明确的新话题，失败或未收到回执都不重开、不重投。
          if (!await join(t, target)) {
            show('done', `T${num} 已开，尚未确认收进「${target.title}」。请到话题页查看归属，勿重复开题。`);
            return;
          }
        }
        if (alive.current) {
          show('done', r.message);
          nav(`/topics/${encodeURIComponent(t.key)}`);
        }
        return;
      }
      if (project) show('done', '话题已开，未能确认新话题编号或归属。请到话题页查看，勿重复开题。');
    })();
  };
  return {
    projects, project, projectKey, selectProject, inherited: !!inherited, chooseWorkspace, restorePlace,
    data,
    sel,
    mode: st.mode,
    open: st.open,
    peerUrl,
    nodes,
    selectedNodeKey,
    selectedNodeLabel,
    selectNode,
    activeWorkspaces,
    nodeHint,
    executionBlocked,
    setMode: (m: 'butler' | 'new') => {
      if (phase === 'sending') return;
      setPref('launch_mode', m);
      put({ mode: m });
      setMessage('');
      setPhase('idle');
    },
    setOpen: (v: boolean) => put({ open: v }),
    edit,
    setRedaction: (v: 'on' | 'off') => edit((_d, s) => ({ ...s, redaction: v })),
    phase,
    message,
    send,
  };
}
