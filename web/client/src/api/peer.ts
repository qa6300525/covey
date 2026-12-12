import type {
  DeliveryItem,
  LaunchData,
  LaunchWorkspace,
  SearchHit,
  SettingsAsks,
  SnapshotResponse,
  SnapshotTopic,
  StatsResponse,
  TurnsResponse,
} from '@shared/api.interface';

export interface PeerInfo {
  label: string;
  url: string;
  /** 最近同步时间 ISO 字符串（来自 /api/me 的 last_sync@<node>） */
  last_sync?: string;
}

export const LOCAL_NODE_LABEL = '主节点';
export const LOCAL_NODE_PICKER_LABEL = '主节点（本机）';
/** 与页面顶栏 SyncDot 口径一致：3 分钟内有同步视为在线 */
export const NODE_ONLINE_MS = 180_000;

export interface NodeSyncStatus {
  online: boolean;
  state: 'online' | 'offline' | 'unknown';
  label: string;
  detail: string;
}

/** 判定机器节点在线/离线状态与可读说明 */
export function nodeSyncStatus(lastSync: string | null | undefined, nowMs: number = Date.now()): NodeSyncStatus {
  const raw = (lastSync ?? '').trim();
  if (!raw) return { online: false, state: 'unknown', label: '未同步', detail: '尚未收到同步心跳' };
  const ts = Date.parse(raw);
  if (!Number.isFinite(ts)) return { online: false, state: 'unknown', label: '未同步', detail: `同步时间：${raw}` };
  const diffMs = Math.max(0, nowMs - ts);
  if (diffMs <= NODE_ONLINE_MS) {
    return { online: true, state: 'online', label: '在线', detail: `最近同步 ${raw}` };
  }
  const mins = Math.floor(diffMs / 60_000);
  const ago =
    mins < 60
      ? `${mins} 分钟前`
      : mins < 1440
        ? `${Math.floor(mins / 60)} 小时前`
        : `${Math.floor(mins / 1440)} 天前`;
  return { online: false, state: 'offline', label: '离线', detail: `已离线（最后同步 ${ago}，${raw}）` };
}

export interface TopicNodeInfo {
  isPeer: boolean;
  nodeId: string;
  peerUrl?: string;
  label: string;
}

/** 解析会话所属机器节点（主节点与副节点均返回明确标签） */
export function topicNodeInfo(
  topic: { key?: string | null; node?: string | null } | null | undefined,
  peers: readonly PeerInfo[] = currentPeers,
): TopicNodeInfo {
  const safePeers = peers.length ? disambiguatePeers(peers) : currentPeers;
  const regUrl = topic?.key ? peerUrlForTopic(topic.key) : undefined;
  const rawNode = (topic?.node ?? '').trim();
  const targetUrl = regUrl || (rawNode ? `node:${rawNode}` : '');
  if (!targetUrl) {
    return { isPeer: false, nodeId: '', label: LOCAL_NODE_LABEL };
  }
  const nodeId = peerNodeId(targetUrl);
  const matched =
    safePeers.find((p) => p.url === targetUrl) ??
    safePeers.find((p) => peerNodeId(p.url) === nodeId) ??
    getPeerByUrl(targetUrl);
  return {
    isPeer: true,
    nodeId,
    peerUrl: targetUrl,
    label: matched?.label || fallbackPeerInfo(targetUrl).label,
  };
}

/** 在明确展示节点名后，去掉工作区里重复的「节点名 / 」前缀，避免界面出现双份机器名 */
export function displayWorkspaceForNode(
  displayWorkspace: string | null | undefined,
  node: Pick<TopicNodeInfo, 'isPeer' | 'label'> | null | undefined,
): string {
  const ws = (displayWorkspace ?? '').trim();
  if (!ws || !node?.isPeer) return ws;
  const prefix = `${node.label}${WS_SEP}`;
  if (ws.startsWith(prefix)) return ws.slice(prefix.length) || 'workspace';
  if (ws === node.label) return 'workspace';
  return ws;
}

/** 从 peer.url 提取节点唯一短标识（node:win-pc -> win-pc） */
export function peerNodeId(url: string): string {
  const m = /^node:(.+)$/u.exec(url.trim());
  return m ? m[1] : url.trim();
}

/** 未知或尚未刷新进节点清单时的统一默认副节点描述（首次与后续轮询口径严格一致） */
export function fallbackPeerInfo(urlOrNode: string): PeerInfo {
  const trimmed = urlOrNode.trim();
  const nodeId = peerNodeId(trimmed);
  const url = trimmed.startsWith('node:') ? trimmed : `node:${nodeId}`;
  return { label: nodeId ? `数据机 ${nodeId}` : '数据机', url };
}

/** 为多个副节点按 url 去重并在展示名冲突时追加唯一节点标识（幂等），避免同名吞节点与错投 */
export function disambiguatePeers(peers: readonly PeerInfo[]): PeerInfo[] {
  const uniq: PeerInfo[] = [];
  const seen = new Set<string>();
  for (const p of peers) {
    if (!p?.url || seen.has(p.url)) continue;
    seen.add(p.url);
    uniq.push({ ...p, label: p.label.trim() || '数据机' });
  }
  const counts = new Map<string, number>();
  for (const p of uniq) counts.set(p.label, (counts.get(p.label) ?? 0) + 1);
  return uniq.map((p) => {
    if ((counts.get(p.label) ?? 0) <= 1) return p;
    const id = peerNodeId(p.url);
    return p.label.endsWith(`(${id})`) ? p : { ...p, label: `${p.label} (${id})` };
  });
}

/** 从 /api/me 响应中提取并去重所有副节点（兼容旧后端只返回单 peer 的情况，同名自动消歧） */
export function peersOfMe(me?: { peer?: PeerInfo | null; peers?: readonly PeerInfo[] | null } | null): PeerInfo[] {
  const raw: PeerInfo[] = [];
  for (const p of me?.peers ?? []) if (p?.url) raw.push(p);
  if (me?.peer?.url) raw.push(me.peer);
  return disambiguatePeers(raw);
}

const WS_SEP = ' / ';

/** 数据机工作区在统一工作台里的展示名：默认工作区（workspace）直接用机器名，其余拼成「机器名 / 工作区」 */
export function peerWorkspaceName(peerLabel: string, rawWorkspace?: string | null): string {
  const label: string = peerLabel.trim() || '数据机';
  const raw: string = (rawWorkspace ?? '').trim();
  if (!raw || raw === 'workspace') return label;
  if (raw === label || raw.startsWith(`${label}${WS_SEP}`)) return raw;
  return `${label}${WS_SEP}${raw}`;
}

/** 展示工作区名是否属于这个数据机 */
export function isPeerWorkspace(displayWorkspace: string | null | undefined, peer: PeerInfo | null | undefined): boolean {
  if (!peer || !displayWorkspace) return false;
  const label: string = peer.label.trim() || '数据机';
  const ws: string = displayWorkspace.trim();
  return ws === label || ws.startsWith(`${label}${WS_SEP}`);
}

/** 根据展示工作区名找出归属的副节点（按最长 label 优先匹配，避免前缀冲突） */
export function peerForWorkspace(
  displayWorkspace: string | null | undefined,
  peers: readonly PeerInfo[],
): PeerInfo | null {
  if (!displayWorkspace || !peers.length) return null;
  let best: PeerInfo | null = null;
  let bestLen = -1;
  for (const p of peers) {
    if (!isPeerWorkspace(displayWorkspace, p)) continue;
    const len = (p.label.trim() || '数据机').length;
    if (len > bestLen) {
      best = p;
      bestLen = len;
    }
  }
  return best;
}

/** 把展示工作区名还原为数据机自己的工作区名（发 launch / switch 前用） */
export function rawPeerWorkspace(
  displayWorkspace: string,
  peer: PeerInfo | null | undefined,
  defaultWorkspace = 'workspace',
): string {
  if (!peer) return displayWorkspace;
  const label: string = peer.label.trim() || '数据机';
  const ws: string = displayWorkspace.trim();
  if (ws === label) return defaultWorkspace;
  if (ws.startsWith(`${label}${WS_SEP}`)) return ws.slice(label.length + WS_SEP.length) || defaultWorkspace;
  return displayWorkspace;
}

/** 把数据机话题的 workspace 和 config.workspace 统一映射为展示名 */
export function normalizePeerTopic<T extends SnapshotTopic>(t: T, peer: PeerInfo): T {
  const ws: string = peerWorkspaceName(peer.label, t.workspace || t.config?.workspace);
  const config = t.config
    ? { ...t.config, workspace: peerWorkspaceName(peer.label, t.config.workspace || t.workspace) }
    : t.config;
  return { ...t, workspace: ws, ...(config ? { config } : {}) };
}

/** 把数据机开题/换配置目录里的工作区名映射为展示名 */
export function normalizePeerLaunchData(launch: LaunchData, peer: PeerInfo): LaunchData {
  const workspaces: LaunchWorkspace[] = launch.workspaces.map((w: LaunchWorkspace) => ({
    ...w,
    name: peerWorkspaceName(peer.label, w.name),
  }));
  return {
    ...launch,
    workspaces,
    preselect: {
      ...launch.preselect,
      workspace: peerWorkspaceName(peer.label, launch.preselect.workspace),
    },
  };
}

/** 合并本机与多个数据机的工作区列表（按机器唯一标识 + 工作区名去重，同名副节点先消歧） */
export function mergeLaunchWorkspacesMulti(
  local: LaunchData | undefined,
  peerEntries: ReadonlyArray<{ peer: PeerInfo; launch?: LaunchData | null }>,
): LaunchWorkspace[] {
  const out: LaunchWorkspace[] = [];
  const seen = new Set<string>();
  for (const w of local?.workspaces ?? []) {
    if (!w.name) continue;
    const key = `local::${w.name}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(w);
  }
  const safePeers = disambiguatePeers(peerEntries.map((e) => e.peer));
  const peerByUrl = new Map<string, PeerInfo>(safePeers.map((p) => [p.url, p]));
  for (const entry of peerEntries) {
    if (!entry.launch) continue;
    const peer = peerByUrl.get(entry.peer.url) ?? entry.peer;
    for (const w of normalizePeerLaunchData(entry.launch, peer).workspaces) {
      if (!w.name) continue;
      const key = `${peer.url}::${w.name}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(w);
    }
  }
  return out;
}

/** 合并本机与数据机的工作区列表（按名称去重） */
export function mergeLaunchWorkspaces(
  local: LaunchData | undefined,
  peerLaunch: LaunchData | undefined,
  peer: PeerInfo | null | undefined,
): LaunchWorkspace[] {
  return mergeLaunchWorkspacesMulti(local, peer && peerLaunch ? [{ peer, launch: peerLaunch }] : []);
}

function newerIso(a: string | null | undefined, b: string | null | undefined): string | null {
  if (!a) return b ?? null;
  if (!b) return a;
  const ta: number = Date.parse(a);
  const tb: number = Date.parse(b);
  if (!Number.isFinite(ta)) return b;
  if (!Number.isFinite(tb)) return a;
  return tb > ta ? b : a;
}

function validAsks(a: SettingsAsks | null | undefined): a is SettingsAsks {
  return !!a && [a.waiting, a.stopped, a.stuck].every((n: number) => Number.isInteger(n) && n >= 0);
}

/** 把数据机的普通话题、待答问题合进本机快照：数据机作为额外工作空间，不动本机管家和专项 */
export function mergeSnapshots(
  local: SnapshotResponse,
  peerSnap: SnapshotResponse | null | undefined,
  peer: PeerInfo | null | undefined,
  countPeerAsks?: (s: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>) => SettingsAsks,
): SnapshotResponse {
  if (!peerSnap || !peer) return local;
  const localTopicKeys = new Set<string>(local.topics.map((t: SnapshotTopic) => t.key));
  const peerTopics: SnapshotTopic[] = peerSnap.topics
    .filter((t: SnapshotTopic) => t.kind === 'topic' && !localTopicKeys.has(t.key))
    .map((t: SnapshotTopic) => normalizePeerTopic(t, peer));
  const peerKeySet = new Set<string>(peerTopics.map((t: SnapshotTopic) => t.key));
  const localQTokens = new Set<string>(local.questions.map((q) => q.token));
  const peerQuestions = peerSnap.questions.filter((q) => peerKeySet.has(q.topic_key) && !localQTokens.has(q.token));

  let asks: SettingsAsks | undefined = local.asks;
  if (validAsks(local.asks)) {
    const extra: SettingsAsks | undefined = countPeerAsks
      ? countPeerAsks({ topics: peerTopics, projects: [], questions: peerQuestions })
      : validAsks(peerSnap.asks)
        ? peerSnap.asks
        : undefined;
    if (extra) {
      asks = {
        waiting: local.asks.waiting + extra.waiting,
        stopped: local.asks.stopped + extra.stopped,
        stuck: local.asks.stuck + extra.stuck,
      };
    }
  }

  return {
    ...local,
    topics: [...local.topics, ...peerTopics],
    questions: [...local.questions, ...peerQuestions],
    synced_at: newerIso(local.synced_at, peerSnap.synced_at),
    local_synced_at: local.local_synced_at !== undefined ? local.local_synced_at : local.synced_at,
    ...(asks ? { asks } : {}),
  };
}

/** 合并两台机器的最近统计（合并 deliveries；兼容测试里传入的旧 feed/activity 字段） */
export function mergeStats(local: StatsResponse, peerStats: StatsResponse | null | undefined): StatsResponse {
  if (!peerStats) return local;
  const localDel = local.deliveries;
  const peerDel = peerStats.deliveries;
  let deliveries = localDel;
  if (localDel || peerDel) {
    const map = new Map<string, DeliveryItem>();
    for (const item of [...(localDel?.items ?? []), ...(peerDel?.items ?? [])]) {
      const prev = map.get(item.topic_key);
      if (!prev || item.at > prev.at) map.set(item.topic_key, item);
    }
    const items = [...map.values()].sort((a, b) => b.at - a.at).slice(0, 20);
    deliveries = {
      items,
      topics: (localDel?.topics ?? 0) + (peerDel?.topics ?? 0),
      live: (localDel?.live ?? 0) + (peerDel?.live ?? 0),
    };
  }
  const extra: Record<string, unknown> = {};
  const lAny = local as unknown as Record<string, unknown>;
  const pAny = peerStats as unknown as Record<string, unknown>;
  if (Array.isArray(lAny.feed) || Array.isArray(pAny.feed)) {
    const feedMap = new Map<string, { topic_key: string; at: number }>();
    for (const f of [...((lAny.feed as Array<{ topic_key: string; at: number }>) ?? []), ...((pAny.feed as Array<{ topic_key: string; at: number }>) ?? [])]) {
      const prev = feedMap.get(f.topic_key);
      if (!prev || f.at > prev.at) feedMap.set(f.topic_key, f);
    }
    extra.feed = [...feedMap.values()].sort((a, b) => b.at - a.at).slice(0, 20);
  }
  if (Array.isArray(lAny.activity) || Array.isArray(pAny.activity)) {
    extra.activity = [
      ...((lAny.activity as Array<{ at: number }>) ?? []),
      ...((pAny.activity as Array<{ at: number }>) ?? []),
    ].sort((a, b) => b.at - a.at).slice(0, 40);
  }
  return { ...local, ...(deliveries ? { deliveries } : {}), ...extra };
}

/** 合并两台机器的搜索结果（按时间倒序去重） */
export function mergeSearchHits(local: SearchHit[], peerHits: SearchHit[]): SearchHit[] {
  const seen = new Set<string>();
  const out: SearchHit[] = [];
  for (const h of [...local, ...peerHits]) {
    const id = `${h.topic_key}:${h.seq ?? 't'}`;
    if (seen.has(id)) continue;
    seen.add(id);
    out.push(h);
  }
  return out.sort((a, b) => b.at - a.at);
}

/** 把多个数据机的普通话题、待答问题依次合进本机快照（同名副节点先消歧） */
export function mergeSnapshotsMulti(
  local: SnapshotResponse,
  entries: ReadonlyArray<{ peer: PeerInfo; snap?: SnapshotResponse | null }>,
  countPeerAsks?: (s: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>) => SettingsAsks,
): SnapshotResponse {
  const safePeers = disambiguatePeers(entries.map((e) => e.peer));
  const peerByUrl = new Map<string, PeerInfo>(safePeers.map((p) => [p.url, p]));
  let acc: SnapshotResponse = local;
  for (const entry of entries) {
    if (!entry.snap) continue;
    acc = mergeSnapshots(acc, entry.snap, peerByUrl.get(entry.peer.url) ?? entry.peer, countPeerAsks);
  }
  return acc;
}

/** 合并多台机器的最近动态（只合 feed / activity，周用量保留本机口径） */
export function mergeStatsMulti(
  local: StatsResponse,
  peerStatsList: ReadonlyArray<StatsResponse | null | undefined>,
): StatsResponse {
  let acc: StatsResponse = local;
  for (const ps of peerStatsList) {
    if (ps) acc = mergeStats(acc, ps);
  }
  return acc;
}

/** 合并多台机器的搜索结果（按时间倒序去重） */
export function mergeSearchHitsMulti(
  local: SearchHit[],
  peerHitsList: ReadonlyArray<SearchHit[]>,
): SearchHit[] {
  let acc: SearchHit[] = local;
  for (const hits of peerHitsList) {
    if (hits.length) acc = mergeSearchHits(acc, hits);
  }
  return acc;
}

/* ---------- 运行时归属登记表（按 key 自动把请求路由到对应机器） ---------- */
let currentPeers: PeerInfo[] = [];
const peerSyncAt = new Map<string, string>();
const peerTopics = new Map<string, string>();
const peerOps = new Map<string, string>();
const peerUploads = new Map<string, string>();
const peerImages = new Map<string, string>();
const peerSubagents = new Map<string, string>();

export function setPeerInfos(peers: readonly PeerInfo[]): void {
  currentPeers = peersOfMe({ peers });
  for (const p of currentPeers) {
    if (p.last_sync) peerSyncAt.set(p.url, p.last_sync);
  }
}
export function peerLastSync(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  return peerSyncAt.get(url) ?? currentPeers.find((p) => p.url === url)?.last_sync;
}
export function getPeerInfos(): PeerInfo[] {
  return currentPeers;
}
export function getPeerByUrl(url: string | null | undefined): PeerInfo | null {
  if (!url) return null;
  return currentPeers.find((p) => p.url === url) ?? null;
}
export function setPeerInfo(peer: PeerInfo | null): void {
  currentPeers = peer ? [peer] : [];
}
export function getPeerInfo(): PeerInfo | null {
  return currentPeers[0] ?? null;
}

export function registerPeerTopic(key: string | null | undefined, peerUrl: string): void {
  if (key) peerTopics.set(key, peerUrl);
}
export function peerUrlForTopic(key: string | null | undefined): string | undefined {
  return key ? peerTopics.get(key) : undefined;
}
export function isPeerTopic(key: string | null | undefined): boolean {
  return !!peerUrlForTopic(key);
}

export function registerPeerOp(opId: string, peerUrl: string): void {
  if (opId) peerOps.set(opId, peerUrl);
}
export function peerUrlForOp(opId: string): string | undefined {
  return peerOps.get(opId);
}

export function registerPeerUpload(id: string, peerUrl: string): void {
  if (id) peerUploads.set(id, peerUrl);
}
export function peerUrlForUpload(id: string): string | undefined {
  return peerUploads.get(id);
}

export function registerPeerImage(id: string, peerUrl: string): void {
  if (id) peerImages.set(id, peerUrl);
}
export function peerUrlForImage(id: string): string | undefined {
  return peerImages.get(id);
}

export function registerPeerSubagent(threadId: string, peerUrl: string): void {
  if (threadId) peerSubagents.set(threadId, peerUrl);
}
export function peerUrlForSubagent(threadId: string): string | undefined {
  return peerSubagents.get(threadId);
}

/** 登记快照里所有数据机话题和子 Agent */
export function registerPeerSnapshot(snap: SnapshotResponse, peer: PeerInfo): void {
  if (snap.synced_at) peerSyncAt.set(peer.url, snap.synced_at);
  for (const t of snap.topics) {
    if (t.kind !== 'topic') continue;
    peerTopics.set(t.key, peer.url);
    for (const s of t.subagents ?? []) peerSubagents.set(s.thread_id, peer.url);
  }
}

/** 登记对话详情里的话题、图片、子 Agent，并统一工作区展示名 */
export function registerPeerTurns(res: TurnsResponse, peer: PeerInfo): TurnsResponse {
  peerTopics.set(res.topic.key, peer.url);
  for (const s of res.topic.subagents ?? []) peerSubagents.set(s.thread_id, peer.url);
  for (const turn of res.turns) {
    for (const img of turn.images ?? []) {
      if (img.id) peerImages.set(img.id, peer.url);
    }
  }
  return {
    ...res,
    topic: normalizePeerTopic(res.topic, peer),
  };
}

/** 单测重置用 */
export function resetPeerRegistry(): void {
  currentPeers = [];
  peerSyncAt.clear();
  peerTopics.clear();
  peerOps.clear();
  peerUploads.clear();
  peerImages.clear();
  peerSubagents.clear();
}
