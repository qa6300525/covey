import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import type {
  ArchiveTopicResponse,
  LocateResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  RenameTopicResponse,
  ReportResponse,
  RoomResponse,
  SearchHit,
  SettingsAsks,
  SettingsResponse,
  SnapshotResponse,
  StatsResponse,
  SubagentDetailResponse,
  TidyResponse,
  TopicByNumberResponse,
  TurnsResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse,
  UsageResponse,
} from '@shared/api.interface';
import {
  fallbackPeerInfo,
  getPeerByUrl,
  getPeerInfo,
  getPeerInfos,
  mergeSearchHitsMulti,
  mergeSnapshotsMulti,
  mergeStatsMulti,
  peersOfMe,
  peerUrlForImage,
  peerUrlForOp,
  peerUrlForSubagent,
  peerUrlForTopic,
  peerUrlForUpload,
  registerPeerOp,
  registerPeerSnapshot,
  registerPeerSubagent,
  registerPeerTopic,
  registerPeerTurns,
  registerPeerUpload,
  setPeerInfos,
  type PeerInfo,
} from './peer';
import { buildHeader, noteServed } from '@client/src/cv/webBuild';
import { snapshotOptimisticGuard } from '@client/src/cv/optimisticGuard';

export interface WorkbenchMe {
  name: string | null;
  peer?: PeerInfo;
  peers?: PeerInfo[];
}

let meLoaded = false;
let meInflight: Promise<WorkbenchMe> | null = null;
let latestMe: WorkbenchMe | null = null;
const missingNodeRefreshAt = new Map<string, number>();
const MISSING_NODE_REFRESH_COOLDOWN_MS = 5000;
const lastPeerSnaps = new Map<string, SnapshotResponse>();
const snapshotEtags = new Map<string, { etag: string; snap: SnapshotResponse }>();
const PEER_SNAPSHOT_TIMEOUT_MS = 2500;

export function getLatestMe(): WorkbenchMe | null {
  return latestMe;
}

/** 读取当前主节点或指定节点缓存的快照 ETag（供乐观态版本护栏防 304 踩踏） */
export function getSnapshotEtag(peer?: string): string {
  return snapshotEtags.get(peer ?? '')?.etag ?? '';
}

/** 写入已拉取的 /api/me 结果（供自托管 AppContainer 复用，消除冷启重复请求） */
export function primeMe(data: WorkbenchMe): void {
  meLoaded = true;
  latestMe = data;
  setPeerInfos(peersOfMe(data));
}

export async function fetchMe(force = false): Promise<WorkbenchMe> {
  if (!force && meLoaded && latestMe) return latestMe;
  if (meInflight) return meInflight;
  meInflight = axiosForBackend({ url: '/api/me', method: 'GET' })
    .then((res) => {
      const data = res.data as WorkbenchMe;
      primeMe(data);
      return data;
    })
    .finally(() => {
      meInflight = null;
    });
  return meInflight;
}

export async function ensurePeers(): Promise<PeerInfo[]> {
  if (meLoaded) return getPeerInfos();
  try {
    const me = await fetchMe();
    return peersOfMe(me);
  } catch {
    return getPeerInfos();
  }
}

/** 按 node URL 解析副节点信息；遇到当前清单里没有的新接入节点时刷新一次 /api/me 同步真实配置名，否则统一走 fallbackPeerInfo */
async function resolvePeer(targetUrl: string): Promise<PeerInfo> {
  const existing = getPeerByUrl(targetUrl);
  if (existing) return existing;
  const now = Date.now();
  const lastTry = missingNodeRefreshAt.get(targetUrl) ?? 0;
  if (!meLoaded || now - lastTry >= MISSING_NODE_REFRESH_COOLDOWN_MS) {
    missingNodeRefreshAt.set(targetUrl, now);
    try {
      const me = await fetchMe(true);
      const found = peersOfMe(me).find((p) => p.url === targetUrl);
      if (found) return found;
    } catch {
      // 刷新失败时保持统一默认名，不中断详情读取
    }
  }
  return getPeerByUrl(targetUrl) ?? fallbackPeerInfo(targetUrl);
}

export async function ensurePeer(): Promise<PeerInfo | null> {
  const peers = await ensurePeers();
  return peers[0] ?? getPeerInfo();
}

/** 别的机器和主节点共用一个后端（docs/web.md 多台机器）：peer 写成 node:<机器名>，读它的数据时带 x-covey-node 请求头 */
function peerConfig(peer?: string) {
  if (!peer) return {};
  const m = /^node:([a-z0-9][a-z0-9_-]{0,31})$/u.exec(peer);
  if (!m) throw new Error('数据机的标识不对，刷新页面再试');
  return { headers: { 'x-covey-node': m[1] } };
}

function isNotFound(err: unknown): boolean {
  const status = (err as { response?: { status?: number } } | null)?.response?.status;
  return status === 404;
}

async function fetchRawSnapshot(peer?: string, signal?: AbortSignal): Promise<SnapshotResponse> {
  const cacheKey = peer ?? '';
  const cached = snapshotEtags.get(cacheKey);
  const pcfg = peerConfig(peer);
  const headers: Record<string, string> = {
    ...(pcfg.headers ?? {}),
    ...(cached?.etag ? { 'If-None-Match': cached.etag } : {}),
  };
  const res = await axiosForBackend({
    url: '/api/snapshot',
    method: 'GET',
    headers: Object.keys(headers).length ? headers : undefined,
    timeout: peer ? PEER_SNAPSHOT_TIMEOUT_MS : undefined,
    signal,
    validateStatus: (s: number) => (s >= 200 && s < 300) || s === 304,
  });
  if (!peer) noteServed(res.headers);
  if (res.status === 304 && cached) {
    return snapshotOptimisticGuard.apply(cached.snap, cached.etag, true);
  }
  if (peer && !Array.isArray(res.data?.topics)) throw new Error('未读到数据机话题，请检查工作台的登录状态');
  const snap = res.data as SnapshotResponse;
  const rawEtag = res.headers?.etag ?? res.headers?.ETag;
  const etag = typeof rawEtag === 'string' ? rawEtag.trim() : '';
  if (etag) snapshotEtags.set(cacheKey, { etag, snap });
  return snapshotOptimisticGuard.apply(snap, etag, false);
}

export async function fetchSnapshot(
  countPeerAsks?: (s: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>) => SettingsAsks,
  signal?: AbortSignal,
): Promise<SnapshotResponse> {
  const localPromise = fetchRawSnapshot(undefined, signal);
  const peers = await ensurePeers();
  if (!peers.length) return localPromise;
  const [localSnap, peerResults] = await Promise.all([
    localPromise,
    Promise.all(
      peers.map((peer) =>
        fetchRawSnapshot(peer.url, signal).then(
          (snap) => ({ peer, ok: true as const, snap }),
          () => ({ peer, ok: false as const, snap: null }),
        ),
      ),
    ),
  ]);
  const entries = peerResults.map(({ peer, ok, snap }) => {
    if (ok && snap) {
      registerPeerSnapshot(snap, peer);
      lastPeerSnaps.set(peer.url, snap);
    }
    return { peer, snap: ok ? snap : (lastPeerSnaps.get(peer.url) ?? null) };
  });
  return mergeSnapshotsMulti(localSnap, entries, countPeerAsks);
}

async function fetchRawTurns(
  key: string,
  after: number | null,
  since: string | null = null,
  peer?: string,
  signal?: AbortSignal,
  liveOnly = false,
): Promise<TurnsResponse> {
  const params: Record<string, string | number> = {};
  if (after !== null) {
    params.after = after;
    if (since) params.since = since;
  }
  if (liveOnly) params.live_only = 1;
  const res = await axiosForBackend({
    ...peerConfig(peer),
    url: `/api/topics/${encodeURIComponent(key)}/turns`,
    method: 'GET',
    params: Object.keys(params).length ? params : undefined,
    signal,
  });
  if (peer && !Array.isArray(res.data?.turns)) throw new Error('未读到数据机的对话，请检查工作台的登录状态');
  return res.data as TurnsResponse;
}

/** after：增量的起点（seq）；since：上一份响应的 cursor，这之后改过的轮次也一起回来（旧服务端不认，照旧只按 after） */
export async function fetchTurns(
  key: string,
  after: number | null,
  since: string | null = null,
  signal?: AbortSignal,
  liveOnly = false,
): Promise<TurnsResponse> {
  const knownPeerUrl = peerUrlForTopic(key);
  if (knownPeerUrl) {
    const [raw, peer] = await Promise.all([
      fetchRawTurns(key, after, since, knownPeerUrl, signal, liveOnly),
      resolvePeer(knownPeerUrl),
    ]);
    return registerPeerTurns(raw, peer);
  }
  // 同一个后端：主节点的请求也读得到别的机器的话题，服务端在 topic.node 上标明归属，照它登记，之后的操作带上机器名
  const res: TurnsResponse = await fetchRawTurns(key, after, since, undefined, signal, liveOnly);
  if (res.topic?.node) {
    const targetUrl = `node:${res.topic.node}`;
    const peer = await resolvePeer(targetUrl);
    return registerPeerTurns(res, peer);
  }
  return res;
}

async function fetchRawSubagent(threadId: string, peer?: string): Promise<SubagentDetailResponse> {
  const res = await axiosForBackend({
    ...peerConfig(peer),
    url: `/api/subagents/${encodeURIComponent(threadId)}`,
    method: 'GET',
  });
  return res.data as SubagentDetailResponse;
}

export async function fetchSubagent(threadId: string): Promise<SubagentDetailResponse> {
  const knownPeerUrl = peerUrlForSubagent(threadId);
  if (knownPeerUrl) return fetchRawSubagent(threadId, knownPeerUrl);
  try {
    const res = await fetchRawSubagent(threadId);
    if (res.parent?.node) {
      const targetUrl = `node:${res.parent.node}`;
      const peer = await resolvePeer(targetUrl);
      registerPeerSubagent(threadId, peer.url);
      registerPeerTopic(res.parent.key, peer.url);
    }
    return res;
  } catch (err) {
    if (!isNotFound(err)) throw err;
    const peers = await ensurePeers();
    for (const peer of peers) {
      try {
        const res = await fetchRawSubagent(threadId, peer.url);
        registerPeerSubagent(threadId, peer.url);
        if (res.parent?.key) registerPeerTopic(res.parent.key, peer.url);
        return res;
      } catch (e) {
        if (!isNotFound(e)) throw e;
      }
    }
    throw err;
  }
}

/** 大厅首屏取最近这么多条（K3）；往上翻按 before（秒）分段取 */
export const ROOM_FIRST = 40;

/** 大厅：after 是上次的 cursor，只取这之后改过的。没有 after 时可带 limit、before（K3，秒）；旧服务端不认，照旧回最近的一大段。
 * project（T1144）：专项页的负责人对话，服务端只回这个专项的那部分（增量、分页都是）；旧服务端不认，回的是整个大厅，页面照旧筛 */
export async function fetchRoom(
  after: string | null,
  o: { limit?: number; before?: number; project?: string | null; signal?: AbortSignal } = {},
): Promise<RoomResponse> {
  const params: Record<string, string | number> = {};
  if (o.project) params.project = o.project;
  if (after) params.after = after;
  else {
    if (o.limit) params.limit = o.limit;
    if (o.before !== undefined) params.before = o.before;
  }
  const res = await axiosForBackend({
    url: '/api/room',
    method: 'GET',
    params: Object.keys(params).length ? params : undefined,
    signal: o.signal,
  });
  return res.data as RoomResponse;
}

async function fetchRawSearch(q: string, peer?: string): Promise<SearchHit[]> {
  const res = await axiosForBackend({
    ...peerConfig(peer),
    url: '/api/search',
    method: 'GET',
    params: { q, limit: 30 },
  });
  return Array.isArray(res.data) ? (res.data as SearchHit[]) : [];
}

export async function fetchSearch(q: string): Promise<SearchHit[]> {
  const localPromise = fetchRawSearch(q);
  const peers = await ensurePeers();
  if (!peers.length) return localPromise;
  const [localHits, peerHitLists] = await Promise.all([
    localPromise,
    Promise.all(
      peers.map(async (peer) => {
        const hits = await fetchRawSearch(q, peer.url).catch(() => [] as SearchHit[]);
        const topicHits = hits.filter((h) => h.kind === 'topic');
        for (const h of topicHits) registerPeerTopic(h.topic_key, peer.url);
        return topicHits;
      }),
    ),
  ]);
  return mergeSearchHitsMulti(localHits, peerHitLists);
}

let lastUserActionAt = 0;

export function isActionBurstWindow(windowMs = 15000): boolean {
  return Date.now() - lastUserActionAt < windowMs;
}

export async function postOutbox(
  body: OutboxRequest,
  opts?: { waitMs?: number; signal?: AbortSignal; peer?: string },
): Promise<OutboxResponse> {
  if (body.kind !== 'seen') lastUserActionAt = Date.now();
  const peerUrl = opts?.peer ?? peerUrlForTopic(body.topic_key);
  if (peerUrl) registerPeerOp(body.op_id, peerUrl);
  const pcfg = peerConfig(peerUrl);
  const res = await axiosForBackend({
    url: '/api/outbox', method: 'POST', headers: { ...pcfg.headers, ...buildHeader() },
    params: opts?.waitMs ? { wait_ms: opts.waitMs } : undefined,
    data: body,
    signal: opts?.signal,
  });
  if (!peerUrl) noteServed(res.headers);
  if (peerUrl && res.data?.op_id !== body.op_id) throw new Error('数据机的投递结果未知，请查看话题后再操作');
  return res.data as OutboxResponse;
}

export async function postTopicArchive(key: string, archived: boolean): Promise<ArchiveTopicResponse> {
  const peerUrl = peerUrlForTopic(key);
  const res = await axiosForBackend({
    ...peerConfig(peerUrl),
    url: `/api/topics/${encodeURIComponent(key)}/archive`,
    method: 'POST',
    data: { archived },
  });
  return res.data as ArchiveTopicResponse;
}

export async function postTopicTitle(key: string, title: string): Promise<RenameTopicResponse> {
  const peerUrl = peerUrlForTopic(key);
  const res = await axiosForBackend({
    ...peerConfig(peerUrl),
    url: `/api/topics/${encodeURIComponent(key)}/title`,
    method: 'POST',
    data: { title },
  });
  return res.data as RenameTopicResponse;
}

async function fetchRawStats(peer?: string): Promise<StatsResponse> {
  const res = await axiosForBackend({ ...peerConfig(peer), url: '/api/stats', method: 'GET' });
  return res.data as StatsResponse;
}

export async function fetchStats(): Promise<StatsResponse> {
  const localPromise = fetchRawStats();
  const peers = await ensurePeers();
  if (!peers.length) return localPromise;
  const [localStats, peerStatsList] = await Promise.all([
    localPromise,
    Promise.all(
      peers.map(async (peer) => {
        const stats = await fetchRawStats(peer.url).catch(() => null);
        for (const f of stats?.feed ?? []) registerPeerTopic(f.topic_key, peer.url);
        return stats;
      }),
    ),
  ]);
  return mergeStatsMulti(localStats, peerStatsList);
}

/** v26：用量页的按天用量；Covey 还没推按天的是 null */
export async function fetchUsage(): Promise<UsageResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage', method: 'GET' });
  return (res.data as UsageResponse | null) ?? null;
}
export async function fetchProjectProgress(key: string): Promise<import('@shared/projectProgress').ProgressResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}/progress`, method: 'GET' });
  return res.data as import('@shared/projectProgress').ProgressResponse;
}

export async function fetchReport(key: string): Promise<ReportResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}/report`, method: 'GET' });
  return res.data as ReportResponse;
}

/** v31：记忆的“查看原文”：那道题、那条消息在哪个话题的哪一轮；找不到是 404 */
export async function fetchLocate(q: { message_id?: string; question?: string }): Promise<LocateResponse> {
  const res = await axiosForBackend({ url: '/api/locate', method: 'GET', params: q });
  return res.data as LocateResponse;
}

export async function fetchOutboxStatus(
  opId: string,
  opts?: { waitMs?: number; signal?: AbortSignal; peer?: string },
): Promise<OutboxStatus> {
  const peerUrl = opts?.peer ?? peerUrlForOp(opId);
  const res = await axiosForBackend({
    ...peerConfig(peerUrl),
    url: `/api/outbox/${encodeURIComponent(opId)}`,
    method: 'GET',
    params: opts?.waitMs ? { wait_ms: opts.waitMs } : undefined,
    signal: opts?.signal,
  });
  return res.data as OutboxStatus;
}

/** v7：设置快照；Covey 还没推过时服务端返回 null（空响应体），这里统一成 null */
export async function fetchSettings(): Promise<SettingsResponse | null> {
  return readSettings();
}
export async function readSettings(peer?: string): Promise<SettingsResponse | null> {
  const res = await axiosForBackend({ ...peerConfig(peer), url: '/api/settings', method: 'GET' });
  const d = res.data as SettingsResponse | '' | null;
  return d && typeof d === 'object' && d.data ? d : null;
}

export async function fetchAllPeerSettings(): Promise<Record<string, SettingsResponse | null>> {
  const peers = await ensurePeers();
  if (!peers.length) return {};
  const entries = await Promise.all(
    peers.map(async (peer): Promise<[string, SettingsResponse | null]> => {
      try {
        return [peer.url, await readSettings(peer.url)];
      } catch {
        return [peer.url, null];
      }
    }),
  );
  return Object.fromEntries(entries);
}

export async function fetchPeerSettings(peerUrl?: string): Promise<SettingsResponse | null> {
  const targetUrl = peerUrl ?? (await ensurePeer())?.url;
  if (!targetUrl) return null;
  try {
    return await readSettings(targetUrl);
  } catch {
    return null;
  }
}

/** v16：整理专项的建议；Covey 还没推过时是 null（空响应体） */
export async function fetchTidy(): Promise<TidyResponse> {
  const res = await axiosForBackend({ url: '/api/tidy', method: 'GET' });
  const d = res.data as TidyResponse | '';
  return d && typeof d === 'object' && Array.isArray(d.proposals) ? d : null;
}

/* v20：输入框附件，分段传 */
export async function uploadStart(body: UploadStartRequest, opts?: { peer?: string }): Promise<UploadStartResponse> {
  const res = await axiosForBackend({ ...peerConfig(opts?.peer), url: '/api/uploads', method: 'POST', data: body });
  const out = res.data as UploadStartResponse;
  if (opts?.peer && out?.id) registerPeerUpload(out.id, opts.peer);
  return out;
}
export async function uploadPart(id: string, body: UploadPartRequest): Promise<void> {
  await axiosForBackend({ ...peerConfig(peerUrlForUpload(id)), url: `/api/uploads/${encodeURIComponent(id)}/parts`, method: 'POST', data: body });
}
export async function uploadDone(id: string): Promise<UploadDoneResponse> {
  const res = await axiosForBackend({ ...peerConfig(peerUrlForUpload(id)), url: `/api/uploads/${encodeURIComponent(id)}/done`, method: 'POST' });
  return res.data as UploadDoneResponse;
}

/** v19：按图片归属自动从本机或数据机取 blob */
export async function fetchImageBlob(id: string, v: 'thumb' | 'full'): Promise<Blob> {
  const res = await axiosForBackend({
    ...peerConfig(peerUrlForImage(id)),
    url: `/api/images/${encodeURIComponent(id)}`,
    method: 'GET',
    params: { v },
    responseType: 'blob',
  });
  return res.data as Blob;
}

/** v63 兼容（W52 FEAT-054）：按话题号反查话题路由（老话题/未进当前快照列表时兜底） */
export async function fetchTopicByNumber(number: number, signal?: AbortSignal): Promise<TopicByNumberResponse> {
  const clean = Math.trunc(number);
  if (!Number.isInteger(clean) || clean < 1 || clean > 999999) {
    return { found: false, number: clean };
  }
  try {
    const res = await axiosForBackend({
      url: `/api/topics/by-number/${clean}`,
      method: 'GET',
      signal,
    });
    const data = res.data as TopicByNumberResponse | null | undefined;
    if (data && typeof data === 'object' && typeof data.found === 'boolean') {
      return data;
    }
    return { found: false, number: clean };
  } catch (err: unknown) {
    const status = (err as { response?: { status?: number } } | null)?.response?.status;
    if (status === 404 || status === 501) {
      return { found: false, number: clean };
    }
    throw err;
  }
}
