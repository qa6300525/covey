import type {
  FeedItem,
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

/** 合并本机与数据机的工作区列表（按名称去重） */
export function mergeLaunchWorkspaces(
  local: LaunchData | undefined,
  peerLaunch: LaunchData | undefined,
  peer: PeerInfo | null | undefined,
): LaunchWorkspace[] {
  const out: LaunchWorkspace[] = [];
  const seen = new Set<string>();
  for (const w of local?.workspaces ?? []) {
    if (!w.name || seen.has(w.name)) continue;
    seen.add(w.name);
    out.push(w);
  }
  if (peer && peerLaunch) {
    for (const w of normalizePeerLaunchData(peerLaunch, peer).workspaces) {
      if (!w.name || seen.has(w.name)) continue;
      seen.add(w.name);
      out.push(w);
    }
  }
  return out;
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
    ...(asks ? { asks } : {}),
  };
}

/** 合并两台机器的最近动态（只合 feed / activity，周用量保留本机口径） */
export function mergeStats(local: StatsResponse, peerStats: StatsResponse | null | undefined): StatsResponse {
  if (!peerStats) return local;
  const feedMap = new Map<string, FeedItem>();
  for (const f of [...(local.feed ?? []), ...(peerStats.feed ?? [])]) {
    const prev = feedMap.get(f.topic_key);
    if (!prev || f.at > prev.at) feedMap.set(f.topic_key, f);
  }
  const feed: FeedItem[] | undefined =
    local.feed || peerStats.feed ? [...feedMap.values()].sort((a, b) => b.at - a.at).slice(0, 20) : undefined;
  const activity = [...local.activity, ...peerStats.activity].sort((a, b) => b.at - a.at).slice(0, 40);
  return { ...local, activity, ...(feed ? { feed } : {}) };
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

/* ---------- 运行时归属登记表（按 key 自动把请求路由到对应机器） ---------- */
let currentPeer: PeerInfo | null = null;
const peerTopics = new Map<string, string>();
const peerOps = new Map<string, string>();
const peerUploads = new Map<string, string>();
const peerImages = new Map<string, string>();
const peerSubagents = new Map<string, string>();

export function setPeerInfo(peer: PeerInfo | null): void {
  currentPeer = peer;
}
export function getPeerInfo(): PeerInfo | null {
  return currentPeer;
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
  currentPeer = null;
  peerTopics.clear();
  peerOps.clear();
  peerUploads.clear();
  peerImages.clear();
  peerSubagents.clear();
}
