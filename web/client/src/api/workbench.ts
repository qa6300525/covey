import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import type { CreateShareRequest, CreateShareResponse, ShareMeta } from '@shared/shareHtml';
import { snapshotQuery, type SnapshotAsk } from '@client/src/data/snapshotQuery';
import { buildHeader, noteServed } from '@client/src/data/webBuild';
import {
  getPeerByUrl,
  getPeerInfos,
  mergeSnapshotsMulti,
  mergeStatsMulti,
  peersOfMe,
  peerUrlForOp,
  peerUrlForTopic,
  registerPeerOp,
  registerPeerSnapshot,
  registerPeerTurns,
  setPeerInfos,
  type PeerInfo,
} from './peer';
import type {
  LocateResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ReportResponse,
  RoomReadRequest,
  RoomReadResponse,
  RoomResponse,
  RoomRoleFilter,
  RoomScopeKind,
  SearchGroup,
  SearchHit,
  SearchResult,
  SettingsResponse,
  StatsResponse,
  StepsFetchResult,
  TidyResponse,
  UsageDetailResponse,
  UsageReportResponse,
  UsageResponse,
  SnapshotResponse,
  TurnsResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse, MainMemoryResponse, UpgradeResponse, QuotaResponse, MemoryKeyResponse, SchedulesResponse, HomeFilesResponse, BrowserResponse,
  SnapshotReply,
} from '@shared/api.interface';

/* ---- 灵敏度根治的几项可选契约（T1081，K1–K5）：类型由服务端一侧统一维护（shared/api.interface.ts，T1082 落地）。
 * 字段全是可选的：旧服务端不带，页面照旧；新服务端认得请求里的新参数才带。 ---- */

/** 请求意图（K4，请求头 X-Covey-Intent）：user 点了以后要的，poll 轮询，prefetch 预取（忙时让路）。旧服务端不认，按默认处理 */
export type Intent = 'user' | 'poll' | 'prefetch';
const INTENT_HEADER = 'X-Covey-Intent';

/** 最近一次接口响应带回的容器水位降级信号（X-Covey-Degraded: high | critical） */
export type ServerDegraded = 'ok' | 'high' | 'critical';
let serverDegraded: ServerDegraded = 'ok';
export const getServerDegraded = (): ServerDegraded => serverDegraded;
function noteDegraded(headers: unknown): void {
  const h = headers as Record<string, unknown> | null | undefined;
  const raw: unknown = h?.['x-covey-degraded'] ?? h?.['X-Covey-Degraded'];
  const v: string = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  serverDegraded = v === 'critical' ? 'critical' : v === 'high' ? 'high' : 'ok';
}

/** 取数的附加项：意图头、取消（预取在用户点别处时取消） */
interface ReqOpts {
  intent?: Intent;
  signal?: AbortSignal;
}
const extra = (o?: ReqOpts): { headers?: Record<string, string>; signal?: AbortSignal } => ({
  ...(o?.intent ? { headers: { [INTENT_HEADER]: o.intent } } : {}),
  ...(o?.signal ? { signal: o.signal } : {}),
});

/* 契约字段（K1 专项增量、K2/K3 has_more、K5 patched）已经进了 shared/api.interface.ts（T1082）：这里起几个别名，页面照用 */

/** K1：快照（含专项增量、data_rev）；带 rev 且没变时服务端只回 { unchanged, data_rev, synced_at }（SnapshotUnchanged） */
/** K1、K7（T1082 二期）：服务端真正发出来的快照（questions_unchanged 时没有 questions）和“没变”的短回执，类型在 shared */
export type { SnapshotReply } from '@shared/api.interface';
/** K2：话题轮次分页（limit、before），has_more 是还有更早的 */
export type TurnsWire = TurnsResponse;
/** K3：大厅分页（limit、before），has_more 是还有更早的 */
export type RoomWire = RoomResponse;
/** K5：回执随带的补丁（patched：{ items: [{type, key}], data_rev }，正文已在库里） */
type OutboxStatusWire = OutboxStatus;

export interface WorkbenchMe {
  name: string | null;
  id?: string;
  peer?: PeerInfo;
  peers?: PeerInfo[];
}

async function peerJson<T>(peerUrl: string, path: string, init?: RequestInit): Promise<T> {
  const base = peerUrl.replace(/\/+$/u, '');
  const res = await fetch(`${base}${path}`, { credentials: 'include', ...init });
  if (!res.ok) throw new Error(`Peer HTTP ${res.status}`);
  return (await res.json()) as T;
}

export async function fetchMe(): Promise<WorkbenchMe> {
  const res = await axiosForBackend({ url: '/api/me', method: 'GET' });
  const data = res.data as WorkbenchMe;
  setPeerInfos(peersOfMe(data));
  return data;
}

/** since：上一份响应的 cursor（v38），只取这之后变过的话题；null 是整份。旧服务端不认 since，回的就是整份。
 * pinc=1（K1）：声明页面会并专项增量，新服务端配 since 只回变过的专项；rev（K1）：上一份的 data_rev，没变时新服务端只回 unchanged */
export async function fetchSnapshot(since: string | null = null, o: ReqOpts & SnapshotAsk = {}): Promise<SnapshotReply> {
  // 带上这一页的构建时刻：服务端记下还开着的旧构建标签页，告诉 Covey（v92）
  const ask = extra(o);
  const res = await axiosForBackend({ url: '/api/snapshot', method: 'GET', params: snapshotQuery(since, o), ...ask, headers: { ...(ask.headers ?? {}), ...buildHeader() } });
  noteServed(res.headers);  // 服务端这一版网页的构建时刻：认出这一页是不是没刷新的旧页面（data/webBuild.ts）
  const reply = res.data as SnapshotReply;
  const peers = getPeerInfos();
  if (!peers.length || ('unchanged' in reply && reply.unchanged) || since) return reply;
  const peerSnaps = await Promise.all(
    peers.map(async (peer) => {
      try {
        const snap = await peerJson<SnapshotResponse>(peer.url, '/api/snapshot');
        registerPeerSnapshot(snap, peer);
        return { peer, snap };
      } catch {
        return { peer, snap: null };
      }
    }),
  );
  return mergeSnapshotsMulti(reply as SnapshotResponse, peerSnaps);
}

/** 首屏和预取只取最近这么多轮（K2）；往上翻再按 before 分段取，手机端保持轻量 */
export const TURNS_FIRST = 60;
export const TURNS_FIRST_PHONE = 30;
export const TURNS_PREFETCH = 25;
export const TURNS_PAGE = 80;
export const TURNS_PAGE_PHONE = 40;

/** after：增量的起点（seq）；since：上一份响应的 cursor，这之后改过的轮次也一起回来（旧服务端不认，照旧只按 after）。
 * 没有 after 时（第一次取、往上翻）可带 limit 和 before（K2）：新服务端只回 seq < before 的最近 limit 轮和 has_more；旧服务端不认，回最近 200 轮 */
export async function fetchTurns(
  key: string, after: number | null, since: string | null = null, o: ReqOpts & { limit?: number; before?: number } = {},
): Promise<TurnsWire> {
  const page: Record<string, number> = {};
  if (o.limit) page.limit = o.limit;
  if (o.before !== undefined) page.before = o.before;
  const peerUrl = peerUrlForTopic(key);
  if (peerUrl) {
    const qs = new URLSearchParams();
    if (after === null) {
      if (page.limit) qs.set('limit', String(page.limit));
      if (page.before !== undefined) qs.set('before', String(page.before));
    } else {
      qs.set('after', String(after));
      if (since) qs.set('since', since);
    }
    const q = qs.toString();
    const raw = await peerJson<TurnsWire>(peerUrl, `/api/topics/${encodeURIComponent(key)}/turns${q ? `?${q}` : ''}`);
    const peer = getPeerByUrl(peerUrl);
    return peer ? registerPeerTurns(raw, peer) : raw;
  }
  const res = await axiosForBackend({
    url: `/api/topics/${encodeURIComponent(key)}/turns`,
    method: 'GET',
    params: after === null ? (Object.keys(page).length ? page : undefined) : { after, ...(since ? { since } : {}) },
    ...extra(o),
  });
  return res.data as TurnsWire;
}

/** 大厅与专项对话首屏和翻页批量（K3）；首屏收紧到 40 轮减少冷启动载荷与渲染，手机端保持轻量 */
export const ROOM_FIRST = 40;
export const ROOM_FIRST_PHONE = 40;
export const ROOM_PAGE = 100;
export const ROOM_PAGE_PHONE = 40;

/** 按轮次键直查单轮完整执行步骤与进展说明（大厅已完成轮次折叠后展开时按需拉取） */
export async function fetchTurnSteps(turnKey: string, o: ReqOpts = {}): Promise<StepsFetchResult> {
  const res = await axiosForBackend({ url: `/api/turns/${encodeURIComponent(turnKey)}/steps`, method: 'GET', ...extra(o) });
  return res.data as StepsFetchResult;
}

export interface FetchRoomOpts extends ReqOpts {
  limit?: number;
  before?: number;
  project?: string | null;
  scope?: RoomScopeKind;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

/** 房间对话流（v83 三路分房：butler 纯管家 / lead 专项负责人 / activity 全部动态）：
 * after 是上次的 cursor，只取这之后改过的；没有 after 时可带 limit、before（秒）。 */
export async function fetchRoom(after: string | null, o: FetchRoomOpts = {}): Promise<RoomWire> {
  const params: Record<string, string | number> = {};
  if (o.scope) params.scope = o.scope;
  if (o.project) params.project = o.project;
  if (o.role && o.role !== 'all') params.role = o.role;
  if (o.unreadOnly) params.unread_only = '1';
  if (after) params.after = after;
  else {
    if (o.limit) params.limit = o.limit;
    if (o.before !== undefined) params.before = o.before;
  }
  const res = await axiosForBackend({ url: '/api/room', method: 'GET', params: Object.keys(params).length ? params : undefined, ...extra(o) });
  return res.data as RoomWire;
}

/** v83：跨端上报单房或批量已读水位（服务端单调防回退） */
export async function putRoomRead(body: RoomReadRequest, o: ReqOpts = {}): Promise<RoomReadResponse> {
  const res = await axiosForBackend({ url: '/api/room/read', method: 'PUT', data: body, ...extra(o) });
  return res.data as RoomReadResponse;
}

/** 切后台或关页时使用 fetch keepalive 立即上报未落库的已读水位，兼容自托管与托管前缀 */
export function flushRoomReadKeepalive(body: RoomReadRequest): void {
  if (typeof fetch !== 'function') return;
  let url = '/api/room/read';
  try {
    const resolved: string = typeof axiosForBackend.getUri === 'function'
      ? axiosForBackend.getUri({ url: '/api/room/read' })
      : '';
    if (resolved) url = resolved;
  } catch {
    url = '/api/room/read';
  }
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    'x-covey-csrf': '1',
  };
  const sudaCsrf: unknown = typeof window !== 'undefined'
    ? (window as unknown as { csrfToken?: unknown }).csrfToken
    : undefined;
  if (typeof sudaCsrf === 'string' && sudaCsrf) {
    headers['X-Suda-Csrf-Token'] = sudaCsrf;
  }
  try {
    void fetch(url, {
      method: 'PUT',
      credentials: 'include',
      keepalive: true,
      headers,
      body: JSON.stringify(body),
    }).catch(() => undefined);
  } catch {
    /* 页面卸载或离线时静默忽略，本地缓存保留水位待下次同步 */
  }
}

/** v68：按会话聚合的搜索（?v=2）。是打字时要的，按交互排（意图 user）；signal 在换了词时取消上一次。
 *  万一碰上还没升级的服务端（回的是旧的平铺数组），照旧拼成一会话一组 */
export async function fetchSearchResult(q: string, signal?: AbortSignal): Promise<SearchResult> {
  const res = await axiosForBackend({ url: '/api/search', method: 'GET', params: { q, v: 2 }, ...extra({ intent: 'user', signal }) });
  const data: unknown = res.data;
  if (!Array.isArray(data)) return data as SearchResult;
  const groups = new Map<string, SearchGroup>();
  for (const h of data as SearchHit[]) {
    const g: SearchGroup = groups.get(h.topic_key) ?? {
      topic_key: h.topic_key, number: h.number, title: h.title, kind: h.kind, project_key: h.project_key, fields: [], count: 0, hits: [], at: h.at,
    };
    if (h.seq === null) g.fields = ['title'];
    else {
      g.count += 1;
      if (g.hits.length < 3) g.hits.push({ seq: h.seq, role: h.role ?? '', by: h.by ?? null, snippet: h.snippet, at: h.at });
    }
    groups.set(h.topic_key, g);
  }
  return { terms: [], groups: [...groups.values()], projects: [], archived: [], more: false };
}

export async function fetchProject(key: string, o: ReqOpts = {}): Promise<ProjectDetailResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}`, method: 'GET', ...extra({ intent: 'user', ...o }) });
  return res.data as ProjectDetailResponse;
}

/** 托管版 client-toolkit 拦截器会把 HTTP 403 降级成已兑现的 response；显式抛错，避免 postOutbox / fetchOutboxStatus 误判成功 */
function throwIfHttpError(res: { status?: number; data?: unknown }): void {
  if (typeof res?.status === 'number' && res.status >= 400) {
    throw Object.assign(new Error(`Request failed with status code ${res.status}`), {
      response: res,
      status: res.status,
    });
  }
}

export async function postOutbox(body: OutboxRequest, wait = 0): Promise<OutboxResponse> {
  const peerUrl = body.topic_key ? peerUrlForTopic(body.topic_key) : undefined;
  if (peerUrl) {
    registerPeerOp(body.op_id, peerUrl);
    return await peerJson<OutboxResponse>(peerUrl, `/api/outbox${wait > 0 ? `?wait=${wait}` : ''}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-covey-csrf': '1', ...buildHeader() },
      body: JSON.stringify(body),
    });
  }
  // 带上这一页的构建时刻：没刷新的旧页面发的话服务端拦下（data/webBuild.ts）；只读 plugin_op 可带 wait 一跳直返
  const res = await axiosForBackend({ url: '/api/outbox', method: 'POST', data: body, params: wait > 0 ? { wait } : undefined, headers: { [INTENT_HEADER]: 'user', ...buildHeader() } });
  noteServed(res.headers);
  noteDegraded(res.headers);
  throwIfHttpError(res);
  return res.data as OutboxResponse;
}

export async function fetchStats(): Promise<StatsResponse> {
  const res = await axiosForBackend({ url: '/api/stats', method: 'GET', headers: { [INTENT_HEADER]: 'prefetch' } });
  const local = res.data as StatsResponse;
  const peers = getPeerInfos();
  if (!peers.length) return local;
  const peerStats = await Promise.all(peers.map((p) => peerJson<StatsResponse>(p.url, '/api/stats').catch(() => null)));
  return mergeStatsMulti(local, peerStats);
}
/** v26：用量页的按天用量；Covey 还没推按天的是 null */
export async function fetchUsage(): Promise<UsageResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage', method: 'GET' });
  return (res.data as UsageResponse | null) ?? null;
}

/** v51：用量页的用量明细；旧 Covey 没推是 null */
export async function fetchUsageDetail(): Promise<UsageDetailResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage/detail', method: 'GET' });
  return (res.data as UsageDetailResponse | null) ?? null;
}

/** v99：用量战报的六期快照和成稿（Covey 每 15 分钟推一次）；还没推过是 null */
export async function fetchUsageReport(): Promise<UsageReportResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage/report', method: 'GET' });
  return (res.data as UsageReportResponse | null) ?? null;
}
export async function fetchReport(key: string): Promise<ReportResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}/report`, method: 'GET', headers: { [INTENT_HEADER]: 'user' } });
  return res.data as ReportResponse;
}

/** v31：记忆的“查看原文”：那道题、那条消息在哪个话题的哪一轮；找不到是 404 */
export async function fetchLocate(q: { message_id?: string; question?: string }): Promise<LocateResponse> {
  const res = await axiosForBackend({ url: '/api/locate', method: 'GET', params: q });
  return res.data as LocateResponse;
}

/** wait（秒，v38）：新服务端还没回执就挂着等，旧服务端不认、马上回 */
export async function fetchOutboxStatus(opId: string, wait = 0): Promise<OutboxStatusWire> {
  const peerUrl = peerUrlForOp(opId);
  if (peerUrl) {
    return await peerJson<OutboxStatusWire>(peerUrl, `/api/outbox/${encodeURIComponent(opId)}${wait > 0 ? `?wait=${wait}` : ''}`);
  }
  const res = await axiosForBackend({ url: `/api/outbox/${encodeURIComponent(opId)}`, method: 'GET', params: wait > 0 ? { wait } : undefined, headers: { [INTENT_HEADER]: 'user' } });
  noteDegraded(res.headers);
  throwIfHttpError(res);
  return res.data as OutboxStatusWire;
}

/** v7：设置快照；Covey 还没推过时服务端返回 null（空响应体），这里统一成 null */
export async function fetchSettings(): Promise<SettingsResponse | null> {
  const res = await axiosForBackend({ url: '/api/settings', method: 'GET' });
  const d = res.data as SettingsResponse | '' | null;
  return d && typeof d === 'object' && d.data ? d : null;
}

/** v37：主记忆；Covey 还没推过时是 null（空响应体） */
export async function fetchMemory(): Promise<MainMemoryResponse | null> {
  const res = await axiosForBackend({ url: '/api/memory', method: 'GET' });
  const d = res.data as MainMemoryResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v43：记忆中心的一键（memory:index、memory:global、memory:p:<专项>…）；Covey 没推过时是 null（空响应体）。
 *  旧服务端不认 ?key=，回的是 v37 的 memory：形状对不上由调用方（memoryCenter.ts 的 isMemoryIndex 等）当没有 */
export async function fetchMemoryKey<T = unknown>(key: string): Promise<MemoryKeyResponse<T> | null> {
  const res = await axiosForBackend({ url: '/api/memory', method: 'GET', params: { key } });
  const d = res.data as MemoryKeyResponse<T> | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v39：版本与更新；Covey 没推过时是 null（空响应体） */
export async function fetchUpgrade(): Promise<UpgradeResponse | null> {
  const res = await axiosForBackend({ url: '/api/upgrade', method: 'GET' });
  const d = res.data as UpgradeResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v42：账号与额度；Covey 没推过时是 null（空响应体） */
export async function fetchQuota(): Promise<QuotaResponse | null> {
  const res = await axiosForBackend({ url: '/api/quota', method: 'GET' });
  const d = res.data as QuotaResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v48：周期任务；Covey 没推过时是 null（空响应体） */
export async function fetchSchedules(): Promise<SchedulesResponse | null> {
  const res = await axiosForBackend({ url: '/api/schedules', method: 'GET' });
  const d = res.data as SchedulesResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v94：网页签状态（常驻浏览器各话题页面、驾驶权四态、直连端口令牌、看进度最新帧）；Covey 没推过时是 null */
export async function fetchBrowser(): Promise<BrowserResponse | null> {
  const res = await axiosForBackend({ url: '/api/browser', method: 'GET' });
  const d = res.data as BrowserResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** 取看进度档的一帧画面（经 axiosForBackend 走同源前缀并带 CSRF 头，返回 JPEG Blob） */
export async function fetchBrowserFrameBlob(imageId: string, signal?: AbortSignal): Promise<Blob> {
  const res = await axiosForBackend({
    url: `/api/images/${encodeURIComponent(imageId)}`,
    method: 'GET',
    params: { v: 'thumb' },
    responseType: 'blob',
    ...(signal ? { signal } : {}),
  });
  return res.data as Blob;
}

/** v52：主目录的文件（设置条目 home_files：AGENTS.md 全文、快照、仓库预览）；Covey 没推过时是 null（空响应体） */
export async function fetchHomeFiles(): Promise<HomeFilesResponse | null> {
  const res = await axiosForBackend({ url: '/api/home-files', method: 'GET' });
  const d = res.data as HomeFilesResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v80：插件中心索引（plugin:index）；旧 Bridge 未推过时返回 null */
export async function fetchPluginsIndex(): Promise<PluginIndexResponse | null> {
  const res = await axiosForBackend({ url: '/api/plugins/index', method: 'GET' });
  noteDegraded(res.headers);
  const d = res.data as PluginIndexResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** 插件工作台脏通知长轮询（GET /api/plugins/dirty?wait=15&since=<rev>）；支持 AbortSignal 及时断开 */
export async function fetchPluginsDirty(
  since: string,
  wait = 15,
  signal?: AbortSignal,
): Promise<PluginDirtyResponse | null> {
  const params: Record<string, string | number> = {};
  if (wait > 0) params.wait = wait;
  if (since) params.since = since;
  const res = await axiosForBackend({
    url: '/api/plugins/dirty',
    method: 'GET',
    params,
    headers: { [INTENT_HEADER]: 'poll' },
    ...(signal ? { signal } : {}),
  });
  noteDegraded(res.headers);
  const d = res.data as PluginDirtyResponse | '' | null;
  return d && typeof d === 'object' && typeof d.rev === 'string' && d.dirty_revs && typeof d.dirty_revs === 'object'
    ? d
    : null;
}

/** v80：单个插件 5 段式详情（plugin:item:<id>）；未推过或已卸载返回 null */
export async function fetchPluginDetail(id: string): Promise<PluginDetailResponse | null> {
  const res = await axiosForBackend({ url: `/api/plugins/${encodeURIComponent(id)}`, method: 'GET' });
  noteDegraded(res.headers);
  const d = res.data as PluginDetailResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v16：整理专项的建议；Covey 还没推过时是 null（空响应体） */
export async function fetchTidy(): Promise<TidyResponse> {
  const res = await axiosForBackend({ url: '/api/tidy', method: 'GET' });
  const d = res.data as TidyResponse | '';
  return d && typeof d === 'object' && Array.isArray(d.proposals) ? d : null;
}

/* v20：输入框附件，分段传（支持取消信号，删卡时立即中断在途上传） */
export async function uploadStart(body: UploadStartRequest, signal?: AbortSignal): Promise<UploadStartResponse> {
  const res = await axiosForBackend({ url: '/api/uploads', method: 'POST', data: body, ...(signal ? { signal } : {}) });
  return res.data as UploadStartResponse;
}
export async function uploadPart(id: string, body: UploadPartRequest, signal?: AbortSignal): Promise<void> {
  await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/parts`, method: 'POST', data: body, ...(signal ? { signal } : {}) });
}
export async function uploadDone(id: string, signal?: AbortSignal): Promise<UploadDoneResponse> {
  const res = await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/done`, method: 'POST', ...(signal ? { signal } : {}) });
  return res.data as UploadDoneResponse;
}
export async function downloadUploadFile(id: string): Promise<Blob> {
  const res = await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/download`, method: 'GET', responseType: 'blob' });
  return res.data as Blob;
}

/* v71：网页只读分享快照 */
export async function createShare(body: CreateShareRequest): Promise<CreateShareResponse> {
  const res = await axiosForBackend({ url: '/api/shares', method: 'POST', data: body, headers: { [INTENT_HEADER]: 'user' } });
  return res.data as CreateShareResponse;
}
export async function fetchShares(): Promise<ShareMeta[]> {
  const res = await axiosForBackend({ url: '/api/shares', method: 'GET', headers: { [INTENT_HEADER]: 'user' } });
  return Array.isArray(res.data) ? (res.data as ShareMeta[]) : [];
}
export async function deleteShare(token: string): Promise<{ ok: boolean }> {
  const res = await axiosForBackend({ url: `/api/shares/${encodeURIComponent(token)}`, method: 'DELETE', headers: { [INTENT_HEADER]: 'user' } });
  return res.data as { ok: boolean };
}
