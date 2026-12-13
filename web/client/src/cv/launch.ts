import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchData, LaunchModel, LaunchPayload, LaunchWorkspace, SayFile, SettingsOption, SnapshotResponse } from '@shared/api.interface';
import { nodeSyncStatus, type PeerInfo } from '@client/src/api/peer';
import { newOpId, SNAPSHOT_KEY, usePeers, usePeerSettings, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { pref, setPref } from './lib';
import { formatModelName, formatModelOptions } from './modelName';
import { isRepoMode, launchPayload } from './launchRepos';
import { opWords } from './opWords';
import { sendOp, type OpResult } from './sendOp';

/* ---------- 联动（和飞书启动卡一样，只有这几条；v17） ---------- */
type Sel = Omit<LaunchPayload, 'text'>;

const modelOf = (d: LaunchData, key: string): LaunchModel | undefined => d.models.find((m: LaunchModel) => m.key === key);
const workspaceOf = (d: LaunchData, name: string): LaunchWorkspace | undefined => (d.workspaces ?? []).find((w: LaunchWorkspace) => w.name === name);

/** 一项选择画成什么（设置页「配置」和启动、换配置面板共用）：只有一个选项是只读文字，其余一律下拉（含关/开、原目录/独立 worktree） */
export function pickKind(options: SettingsOption[]): 'one' | 'sel' {
  return options.length <= 1 ? 'one' : 'sel';
}

/** 规则 3：换了模型，思考预算取新模型的 start_budget；工作模式取第一个（没有就空） */
function withModel(m: LaunchModel, sel: Sel): Sel {
  return { ...sel, model: m.key, effort: m.start_budget, work_mode: m.work_modes[0] ?? '' };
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
export const modelOptions = (d: LaunchData, harness: string, provider: string): SettingsOption[] =>
  formatModelOptions(uniq(d, (m: LaunchModel) => [m.key, m.label], (m: LaunchModel) => m.harness === harness && m.provider === provider));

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
export function remoteHarnessesOf(ws: LaunchWorkspace | undefined): string[] {
  if (!ws?.exec_node) return [];
  if (Array.isArray(ws.harnesses)) return ws.harnesses;
  return ['agy', 'claude', 'codex'];
}

/** 规则 4：换工作区 */
export function pickWorkspace(d: LaunchData, sel: Sel, name: string): Sel {
  const ws: LaunchWorkspace | undefined = workspaceOf(d, name);
  let next: Sel = { ...sel, workspace: name };
  if (!ws) return next;
  const cur: LaunchModel | undefined = modelOf(d, sel.model);
  const allowed: string[] = ws.exec_node ? remoteHarnessesOf(ws) : ws.harnesses;
  if (allowed.length && cur && !allowed.includes(cur.harness)) {
    const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => allowed.includes(x.harness));
    if (m) next = withModel(m, next);
  }
  if (ws.device || ws.exec_node) next = { ...next, run_mode: 'direct' };
  return next;
}
export const onDevice = (d: LaunchData, sel: Sel): boolean => !!workspaceOf(d, sel.workspace)?.device;

/** 一行标签：Harness ·（不是自带的供应商）· 模型 · 思考 <预算>（有工作模式加一个；旧 Covey 再加工作区 · 运行方式） */
export function summaryTags(d: LaunchData, sel: Sel): string[] {
  const m: LaunchModel | undefined = modelOf(d, sel.model);
  const out: string[] = [m?.harness_title ?? sel.model];
  if (m?.provider_name) out.push(m.provider_name);
  out.push(formatModelName(m?.label ?? sel.model) || (m?.label ?? sel.model));
  out.push(`思考 ${m?.budgets.find((b: SettingsOption) => b.value === sel.effort)?.text ?? sel.effort}`);
  // 卡上的叫法去掉括号里的说明（“自适应（按任务自己定）”→“自适应”）
  if (sel.work_mode) out.push((m?.work_mode_texts?.[sel.work_mode] ?? sel.work_mode).split('（')[0]);
  // 新 Covey：没有工作区和运行方式，不写执行设备（D2Y4T），也不选仓库（T985：从主目录开工，用到哪个由 Covey 记下）
  // compat(旧的新话题面板，L3)：推 workspaces、run_modes 的旧 Covey 照旧多工作区、运行方式两行；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
  if (!isRepoMode(d)) {
    out.push(sel.workspace ?? '', (d.run_modes ?? []).find((r: SettingsOption) => r.value === sel.run_mode)?.text ?? sel.run_mode ?? '');
  } else {
    const execWs = sel.workspace ? workspaceOf(d, sel.workspace) : undefined;
    if (execWs?.exec_node) out.push(`远端 · ${execWs.exec_node}`);
  }
  return out;
}

/* ---------- 选择的状态：没动过就跟着快照的 preselect，动过就保留到发出；A、B 两处共用 ---------- */
interface Store {
  touched: Sel | null;
  peerUrl: string | null;
  mode: 'butler' | 'new';
  open: boolean;
}
let store: Store = { touched: null, peerUrl: null, mode: pref('launch_mode', 'butler') === 'new' ? 'new' : 'butler', open: false };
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

/** 大厅输入框切到「开新话题」（T1022）：旧地址 /new 跳到大厅时用，和点「开新话题」一样记在本机 */
export function openNewTopicMode(): void {
  setPref('launch_mode', 'new');
  put({ mode: 'new' });
}

/** late：等满了 Covey 还没回音（不是失败：操作还在发件箱里，Covey 回来会照开；说法同 opWords，P1-C2） */
type Phase = 'idle' | 'sending' | 'done' | 'failed' | 'late';
export interface LaunchNodeOption {
  key: string;
  peerUrl: string | null;
  label: string;
  isPeer: boolean;
  online: boolean;
  statusLabel: string;
  statusDetail: string;
}
export interface LaunchBox {
  data: LaunchData;
  sel: Sel;
  mode: 'butler' | 'new';
  open: boolean;
  setMode: (m: 'butler' | 'new') => void;
  setOpen: (v: boolean) => void;
  edit: (f: (d: LaunchData, s: Sel) => Sel) => void;
  phase: Phase;
  message: string;
  /** 多节点工作台：当前所选目标机器（null 为主节点）与可选机器清单 */
  peerUrl?: string | null;
  nodes?: LaunchNodeOption[];
  selectedNodeKey?: string;
  selectNode?: (peerUrl: string | null) => void;
  /** 所选远端执行目标离线或状态未确认时阻止发送的提示 */
  executionBlocked?: string;
  /** 发出；done 时调用 onDone（清输入框）；之后等话题出现在快照里再跳过去 */
  send: (text: string, onDone: () => void, files?: SayFile[]) => void;
}

/** 页面用的开新话题：没有 launch 块（旧 Covey）是 null；传 projectKey 时直接归属到该专项 */
export function useLaunchBox(projectKey?: string | null): LaunchBox | null {
  const { data: settings } = useSettings();
  const peers: PeerInfo[] = usePeers();
  const { data: peerSettings } = usePeerSettings();
  const { data: snap } = useSnapshot();
  const st: Store = useStore();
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
  const localData: LaunchData | undefined = settings?.data?.launch;
  if (!localData) return null;
  const knownPeer: PeerInfo | undefined = st.peerUrl ? peers.find((p) => p.url === st.peerUrl) : undefined;
  // d81bdbff 防误投保护：冷启动 /api/me 尚未发现目标副节点前，保留 st.peerUrl 不静默回落为主节点 null
  const pendingPeerUrl: string | null = st.peerUrl && !knownPeer ? st.peerUrl : null;
  const activePeerUrl: string | null = knownPeer ? knownPeer.url : null;
  const peerLaunch: LaunchData | undefined = activePeerUrl ? peerSettings?.[activePeerUrl]?.data?.launch : undefined;
  const data: LaunchData = peerLaunch ?? localData;
  const nodes: LaunchNodeOption[] = peers.length
    ? [
        (() => {
          const stLocal = nodeSyncStatus((snap as (SnapshotResponse & { local_synced_at?: string }) | undefined)?.local_synced_at ?? snap?.synced_at);
          return {
            key: 'local',
            peerUrl: null,
            label: '主节点（本机）',
            isPeer: false,
            online: stLocal.online,
            statusLabel: stLocal.label,
            statusDetail: stLocal.detail,
          };
        })(),
        ...peers.map((p) => {
          const stPeer = nodeSyncStatus(p.last_sync);
          return {
            key: p.url,
            peerUrl: p.url,
            label: p.label,
            isPeer: true,
            online: stPeer.online,
            statusLabel: stPeer.label,
            statusDetail: stPeer.detail,
          };
        }),
      ]
    : [];
  const selectedNodeKey: string = activePeerUrl ?? pendingPeerUrl ?? 'local';
  const selectNode = (peerUrl: string | null): void => {
    if (phase === 'sending') return;
    put({ peerUrl, touched: null });
    setMessage('');
    setPhase('idle');
  };
  const keptBase: Sel | null = st.touched && modelOf(data, st.touched.model) ? st.touched : null;
  const kept: Sel | null = keptBase && activePeerUrl && peerLaunch && keptBase.workspace && !workspaceOf(peerLaunch, keptBase.workspace)
    ? { ...keptBase, workspace: peerLaunch.preselect.workspace }
    : keptBase;
  const rawSel: Sel = kept ?? data.preselect;
  const workspace: LaunchWorkspace | undefined = rawSel.workspace ? workspaceOf(data, rawSel.workspace) : undefined;
  const execNode: string | undefined = !activePeerUrl ? workspace?.exec_node : undefined;
  const peerBlocked: string | undefined = pendingPeerUrl
    ? `节点「${pendingPeerUrl}」尚未完成发现同步，请稍后重试`
    : activePeerUrl && !peerLaunch
      ? `节点「${peers.find((p) => p.url === activePeerUrl)?.label ?? activePeerUrl}」尚未同步配置，请稍后重试`
      : undefined;
  const executionBlocked: string | undefined = peerBlocked ?? (execNode && !workspace?.exec_online
    ? `远端 · ${execNode} ${workspace?.exec_online === false ? '已离线，请启动执行端' : '状态未确认，请稍后重试'}`
    : undefined);
  const sel: Sel = execNode && rawSel.workspace ? pickWorkspace(data, rawSel, rawSel.workspace) : rawSel;
  const edit = (f: (d: LaunchData, s: Sel) => Sel): void => put({ touched: f(data, sel) });
  const targetProject: string | undefined = !activePeerUrl && projectKey && data.supports_project ? projectKey : undefined;
  const send = (text: string, onDone: () => void, files: SayFile[] = []): void => {
    const value: string = text.trim();
    if (!value || phase === 'sending' || executionBlocked) return;
    if (execNode) {
      const allowedRemote = remoteHarnessesOf(workspace);
      const curHarness = modelOf(data, sel.model)?.harness ?? '';
      if (!allowedRemote.includes(curHarness)) {
        setPhase('failed');
        if (!allowedRemote.length) {
          setMessage(`远端执行 ${execNode} 当前没有可用的 Harness（请检查 exec_targets.json 配置）`);
        } else {
          const names = allowedRemote
            .map((h) => data.models.find((m) => m.harness === h)?.harness_title ?? h)
            .join(' / ');
          setMessage(`远端执行 ${execNode} 需要 ${names}，当前没有可用模型`);
        }
        return;
      }
    }
    const payload: LaunchPayload = launchPayload(data, sel, value, files, onDevice(data, sel), targetProject);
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
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'launch', payload: { ...payload } }, qc, undefined, () => !alive.current, 120000, activePeerUrl ?? undefined);
      if (r.phase === 'unsent' || r.phase === 'failed') {
        show('failed', opWords(r.phase, r.message));
        return;
      }
      if (r.phase === 'timeout') {
        show('late', opWords('timeout'));
        return;
      }
      put({ touched: null });
      if (alive.current) onDone();
      show('done', r.message);
      // 等新话题推上来再跳：新 Covey 在回执里随带新话题条目（r.settled 拉一次快照即到）；
      // 若尚未入缓存，则订阅快照查询缓存更新，一到就跳，免 500ms 步进盲等（最多等 90 秒）
      const num: number = Number(/T(\d+)/.exec(r.message)?.[1] ?? 0);
      if (!num) return;
      await r.settled;
      const tryJump = (): boolean => {
        if (!alive.current) return true;
        const t = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)?.topics.find((x) => x.number === num && x.kind === 'topic');
        if (!t) return false;
        if (targetProject && t.project_key !== targetProject) {
          toast.warning('话题已开，但未归入指定专项，可在侧栏拖进专项');
        }
        nav(`/topics/${encodeURIComponent(t.key)}`, { replace: true });
        return true;
      };
      if (tryJump()) return;
      await new Promise<void>((resolve) => {
        let done = false;
        let unsub: (() => void) | null = null;
        let timer = 0;
        const finish = (): void => {
          if (done) return;
          done = true;
          unsub?.();
          window.clearTimeout(timer);
          resolve();
        };
        unsub = qc.getQueryCache().subscribe((ev) => {
          if (ev.query.queryKey[0] !== SNAPSHOT_KEY[0]) return;
          if (tryJump()) finish();
        });
        timer = window.setTimeout(finish, 90_000);
        if (tryJump()) finish();
      });
    })();
  };
  return {
    data,
    sel,
    mode: st.mode,
    open: st.open,
    setMode: (m: 'butler' | 'new') => {
      setPref('launch_mode', m);
      put({ mode: m });
      setMessage('');
      setPhase('idle');
    },
    setOpen: (v: boolean) => put({ open: v }),
    edit,
    phase,
    message,
    peerUrl: activePeerUrl ?? pendingPeerUrl,
    nodes,
    selectedNodeKey,
    selectNode,
    executionBlocked,
    send,
  };
}
