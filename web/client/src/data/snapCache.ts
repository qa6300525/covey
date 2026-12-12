/**
 * 首屏本地快照（T992，学 Collie 的 SWR 快照）：冷启动时先用上一次存下的快照把看板、侧栏和大厅最近的一段画出来，
 * 同一时刻请求线上的数据，到了原地替换（按 key 对齐，没变的行不重画，不跳）。没有它，打开网页要等 /api/snapshot 回来才有内容
 * （现网实测约 5 到 6 秒，大厅再等 /api/room 约 1 秒多，见 docs/web.md「首屏快照」）。
 *
 * 存什么：只存首屏要的两份——快照（话题、专项、等你回答的问题、asks）和大厅最近的一段（轮次、发件、协作）。
 * 其他页（话题页、设置、记忆）照旧现取。快照里话题按“要你处理、在做、停住、没看过、管家和负责人”优先，其余按最近动过的，
 * 取不全没关系：第一次取一定是整份（没有游标，data/snapshotMerge.ts planSnapshot），整份回来就整个换掉。
 *
 * 规矩：
 * - 键 = 站点 + 登录身份的哈希（covey.snap.<哈希>）。站点是页面的源加妙搭的 /app/<应用> 前缀，身份是 /api/me 的 id 和名字；
 *   另有 covey.snap.who 记最近一次验过的身份哈希，冷启动靠它找到键（身份要等 /api/me 回来才知道）。
 *   /api/me 回来的身份和它不一样就丢掉、不再画；退出登录、会话失效（401、403）整份清掉。
 * - 上限 200 KB（UTF-8 字节）：话题、专项、问题、轮次、发件、协作都有条数上限，装不下就按档位往下缩；写入配额满（QuotaExceededError）也缩小再试，缩到底还不行就不存。
 * - 写入去抖 350 ms；页面切到后台时马上写一次。
 * - 30 天过期；版本（SNAP_VERSION）、站点、身份对不上就丢。
 * - 存的是网页自己读到的数据（话题、轮次、问题……），不含会话 cookie、CSRF、开放接口密钥或任何登录令牌；
 *   问题的 token 是问题的编号（QuestionView.token，“key 即问题 token”），不是凭据。
 *
 * 纯函数加一点 localStorage 存取，不碰 React：use-workbench.ts 和 Shell.tsx 把它接进查询缓存。防回归：scripts/snap-cache.test.mjs。
 *
 * T1081 改存 IndexedDB（idb-keyval，异步、结构化克隆，不再每次 JSON.stringify 一两百 KB 再同步写 localStorage）：
 * - 存什么：快照、大厅最后 ROOM_TAIL 轮，外加最近打开过的 RECENT_TOPICS 个话题各自最后 TAIL_TURNS 轮（手机冷启、二次进话题当场就有）；
 * - 什么时候写：页面切到后台、关页面时，另外每 SAVE_EVERY_MS 最多一次（数据真变了才写），都在空闲时做；
 * - 读：入口在渲染前读一次（primeBoot，最多等 BOOT_WAIT_MS，读不到就退回老的 localStorage 那份：留一版过渡，之后去掉）；
 * - 身份指针 covey.snap.who 还在 localStorage（几个字节，冷启要同步读）。
 */
import { clear as idbClear, createStore, del as idbDel, get as idbGet, keys as idbKeys, set as idbSet, type UseStore } from 'idb-keyval';
import type { QuestionView, RoomResponse, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';
import type { TurnsWire } from '@client/src/api/workbench';
import { browserStore } from '@client/src/lib/browserStore';
import { toneOf, type ToneKey } from '@client/src/cv/lib';
import { isPinned } from './topicPins';

export const SNAP_VERSION = 1;
export const SNAP_MAX_BYTES = 200 * 1024;
export const SNAP_TTL_MS = 30 * 86400 * 1000;
export const SNAP_DEBOUNCE_MS = 350;
const SNAP_PREFIX = 'covey.snap.';
/** 最近一次验过的身份哈希（冷启动找键用） */
export const SNAP_WHO = 'covey.snap.who';
/** 轻量同步游标元信息（<250 B，供首行与 IndexedDB 并行发起增量快照） */
export const SNAP_SYNC = 'covey.snap.sync';

/** 一档的条数上限；装不下就换下一档（越往后越小） */
interface Limits {
  topics: number;
  projects: number;
  questions: number;
  roomTurns: number;
  outbox: number;
  collabs: number;
}
const LADDER: readonly Limits[] = [
  { topics: 150, projects: 40, questions: 40, roomTurns: 60, outbox: 10, collabs: 10 },
  { topics: 100, projects: 30, questions: 30, roomTurns: 40, outbox: 8, collabs: 5 },
  { topics: 60, projects: 20, questions: 20, roomTurns: 24, outbox: 5, collabs: 0 },
  { topics: 30, projects: 12, questions: 12, roomTurns: 12, outbox: 3, collabs: 0 },
  { topics: 15, projects: 8, questions: 8, roomTurns: 6, outbox: 0, collabs: 0 },
];

interface Entry {
  v: number;
  site: string;
  who: string;
  /** 快照上一次从线上取到的时刻（毫秒） */
  at: number;
  /** 大厅那一份上一次从线上取到的时刻（毫秒）；没有大厅数据是 0 */
  roomAt: number;
  snapshot: SnapshotResponse;
  room: RoomResponse | null;
}

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>;

/** 一个短哈希（cyrb53，不是密码学哈希；只为键里不出现身份原文） */
export function hash(s: string): string {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < s.length; i += 1) {
    const c: number = s.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 2654435761);
    h2 = Math.imul(h2 ^ c, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

/** 站点：页面的源，加妙搭的 /app/<应用> 前缀（自托管没有前缀） */
export function siteOf(loc: { origin: string; pathname: string }): string {
  const m: RegExpMatchArray | null = /^\/app\/[^/]+/u.exec(loc.pathname);
  return `${loc.origin}${m ? m[0] : ''}`;
}

/** 登录身份的哈希：/api/me 的 id 和名字（自托管只有一位用户，id 是常量，名字是空） */
export const whoOf = (me: { id?: string | null; name?: string | null }): string => hash(`${me.id ?? ''}\u0000${me.name ?? ''}`);

export const keyOf = (site: string, who: string): string => `${SNAP_PREFIX}${hash(`${site}\u0000${who}`)}`;

const bytesOf = (s: string): number => new TextEncoder().encode(s).length;

/* -- 取舍 ------------------------------------------------------------------------------------------ */

/** 按 tone 判断优先保留的话题，避免匹配会变动的中文状态文案 */
const HOT = new Set<ToneKey>(['waiting', 'running', 'stuck', 'stopped']);

/** 话题留哪些：管家和负责人、要你处理（等你、在做、可能卡住、停住了、没看过）、置顶的一律先留，剩下的按原来的顺序（最近动过的在前）补满。顺序不变 */
export function pickTopics(topics: readonly SnapshotTopic[], max: number): SnapshotTopic[] {
  if (topics.length <= max) return [...topics];
  const must: boolean[] = topics.map((t: SnapshotTopic) => t.kind !== 'topic' || HOT.has(toneOf(t)) || t.unseen || isPinned(t));
  let room: number = max - must.filter(Boolean).length;
  const keep: boolean[] = must.map((m: boolean) => {
    if (m) return true;
    if (room > 0) {
      room -= 1;
      return true;
    }
    return false;
  });
  const out: SnapshotTopic[] = topics.filter((_t: SnapshotTopic, i: number) => keep[i]);
  return out.length > max ? out.slice(0, max) : out;
}

/** 快照缩到这一档：去掉游标和增量的记号（存下的是不完整的，下次一定取整份） */
function cleanSnapshotWire(s: SnapshotResponse): SnapshotResponse {
  const { cursor: _cursor, partial: _partial, keys: _keys, deleted: _deleted, ...rest } = s as SnapshotResponse & { deleted?: unknown };
  return rest as SnapshotResponse;
}

function trimSnapshot(s: SnapshotResponse, l: Limits): SnapshotResponse {
  const rest: SnapshotResponse = cleanSnapshotWire(s);
  const topics: SnapshotTopic[] = pickTopics(s.topics, l.topics);
  return {
    ...rest,
    topics,
    projects: s.projects.slice(0, l.projects) as SnapshotProject[],
    questions: s.questions.slice(0, l.questions) as QuestionView[],
  };
}

/** 房间最近的一段：时间最近的几轮（优先取 v83 room_at，同 data/feedPage.ts turnAt），去掉游标（下次一定取整份） */
function trimRoom(r: RoomResponse, l: Limits): RoomResponse {
  const at = (t: TurnView): number =>
    (typeof t.room_at === 'number' && Number.isFinite(t.room_at) && t.room_at > 0 ? t.room_at : 0)
    || t.relayed_at
    || (t.role === 'owner' ? t.started_at ?? t.ended_at ?? 0 : t.ended_at || t.started_at || 0);
  const turns: TurnView[] = [...r.turns].sort((a: TurnView, b: TurnView) => at(b) - at(a)).slice(0, l.roomTurns).sort((a: TurnView, b: TurnView) => at(a) - at(b));
  // 往上翻的下界（data/feedPage.ts floor）也去掉：留下的只是最近几轮，按它们自己的最早处往上翻
  const { cursor: _cursor, collabs, floor: _floor, ...rest } = r as RoomResponse & { floor?: number };
  return {
    ...rest,
    turns,
    outbox: r.outbox.slice(0, l.outbox),
    ...(collabs && l.collabs ? { collabs: collabs.slice(0, l.collabs) } : {}),
  } as RoomResponse;
}

export interface Built {
  json: string;
  stage: number;
}

/** 从第 from 档起，找第一档装得进上限的；都装不下是 null */
export function fit(
  site: string, who: string, snapshot: SnapshotResponse, room: RoomResponse | null, at: number, roomAt: number,
  from = 0, max: number = SNAP_MAX_BYTES,
): Built | null {
  for (let stage: number = from; stage < LADDER.length; stage += 1) {
    const l: Limits = LADDER[stage];
    const e: Entry = { v: SNAP_VERSION, site, who, at, roomAt: room ? roomAt : 0, snapshot: trimSnapshot(snapshot, l), room: room ? trimRoom(room, l) : null };
    const json: string = JSON.stringify(e);
    if (bytesOf(json) <= max) return { json, stage };
  }
  return null;
}

/* -- 存取 ------------------------------------------------------------------------------------------ */

/** 删掉所有快照键（和身份指针）；keep 是要留的键 */
export function clearAll(store: Store | null = browserStore(), keep = ''): void {
  if (!store) return;
  try {
    const gone: string[] = [];
    for (let i = 0; i < store.length; i += 1) {
      const k: string | null = store.key(i);
      if (k && k.startsWith(SNAP_PREFIX) && k !== keep && !(keep && (k === SNAP_WHO || k === SNAP_SYNC))) gone.push(k);
    }
    gone.forEach((k: string) => store.removeItem(k));
  } catch {
    /* 隐私模式 */
  }
}

/** 写一份：装不下上限就往下缩；setItem 配额满也缩小再试；都不行就不存（返回 false）。写成功时别的键（别的身份、别的站点留下的）一并删掉 */
export function save(
  store: Store | null, site: string, who: string, snapshot: SnapshotResponse, room: RoomResponse | null, at: number, roomAt: number,
): boolean {
  if (!store) return false;
  const key: string = keyOf(site, who);
  let from = 0;
  for (;;) {
    const built: Built | null = fit(site, who, snapshot, room, at, roomAt, from);
    if (!built) {
      try {
        store.removeItem(key);
      } catch {
        /* 隐私模式 */
      }
      return false;
    }
    try {
      store.setItem(key, built.json);
      store.setItem(SNAP_WHO, who);
      clearAll(store, key);
      return true;
    } catch {
      from = built.stage + 1;
    }
  }
}

const isArr = (v: unknown): boolean => Array.isArray(v);

/** 读一份：版本、站点、身份、过期、形状都对才给；不对的当场删掉 */
export function load(store: Store | null, site: string, who: string, now: number): Entry | null {
  if (!store) return null;
  const key: string = keyOf(site, who);
  try {
    const raw: string | null = store.getItem(key);
    if (!raw) return null;
    const e = JSON.parse(raw) as Partial<Entry> | null;
    const ok: boolean = !!e && e.v === SNAP_VERSION && e.site === site && e.who === who && typeof e.at === 'number'
      && e.at <= now + 60000 && now - e.at <= SNAP_TTL_MS
      && !!e.snapshot && isArr(e.snapshot.topics) && isArr(e.snapshot.projects) && isArr(e.snapshot.questions);
    if (!ok) {
      store.removeItem(key);
      return null;
    }
    const entry = e as Entry;
    const roomOk: boolean = !!entry.room && isArr(entry.room.turns) && isArr(entry.room.outbox) && typeof entry.roomAt === 'number'
      && entry.roomAt <= now + 60000 && now - entry.roomAt <= SNAP_TTL_MS;
    return { ...entry, room: roomOk ? entry.room : null, roomAt: roomOk ? entry.roomAt : 0 };
  } catch {
    try {
      store.removeItem(key);
    } catch {
      /* 隐私模式 */
    }
    return null;
  }
}

/** 冷启动：用最近一次验过的身份找键读一份（身份还没和 /api/me 对过） */
export function loadBoot(store: Store | null, site: string, now: number): Entry | null {
  try {
    const who: string | null = store?.getItem(SNAP_WHO) ?? null;
    return who ? load(store, site, who, now) : null;
  } catch {
    return null;
  }
}

/** /api/me 回来了：身份和冷启动时用的不一样（换了人，或第一次验）就把别的整份清掉。返回 true 是“不一样，已经画出来的快照要撤掉” */
export function settle(store: Store | null, who: string, booted: string | null): boolean {
  if (!store) return false;
  let before: string | null = null;
  try {
    before = store.getItem(SNAP_WHO);
  } catch {
    /* 隐私模式 */
  }
  if (before === who) return false;
  clearAll(store);
  try {
    store.setItem(SNAP_WHO, who);
  } catch {
    /* 隐私模式 */
  }
  return booted !== null && booted !== who;
}

/* -- IndexedDB --------------------------------------------------------------------------------------------- */

export const IDB_VERSION = 3;
/** IndexedDB 增量冷启最大安全窗口（6 天，严格短于服务端 7 天墓碑保留期）；超过后冷启回退为全量轻快照 */
export const BOOT_INC_MAX_AGE_MS = 6 * 86400 * 1000;
/** IndexedDB 单条记录体积上限（4 MB）：全量轻快照优先不裁话题，超限时先丢轮次尾巴，再退回裁剪模式 */
export const IDB_MAX_BYTES = 4 * 1024 * 1024;
/** 存最近打开过的几个话题、每个存最后几轮 */
const RECENT_TOPICS = 8;
export const TAIL_TURNS = 25;
/** 大厅存最后几轮 */
export const ROOM_TAIL = 25;
/** 冷启最多等 IndexedDB 多久（再慢就先画骨架、照常取线上的） */
const BOOT_WAIT_MS = 150;
/** 在前台时最多多久写一次（数据变了才写） */
export const SAVE_EVERY_MS = 60_000;
/** IndexedDB 极端超限兜底档位：快照同 localStorage 第一档，大厅只留最后 ROOM_TAIL 轮 */
const IDB_LIMITS: Limits = { ...LADDER[0], roomTurns: ROOM_TAIL };

/** 冷启增量续传所需的已确认同步元信息（独立存在顶层，不混进 snapshot 字段） */
export interface IdbSyncMeta {
  cursor: string;
  dataRev: string | null;
  keysHash: string | null;
  questionsHash: string | null;
  /** true 表示快照保留了全量话题与专项（未裁员），冷启可直接发增量快照请求 */
  complete: boolean;
  maxVer?: number;
}

/** 一个话题最后几轮（存下去的那份） */
interface TopicTail {
  at: number;
  data: TurnsWire;
}

export interface IdbEntry extends Entry {
  /** 最近打开过的话题：key → 最后几轮 */
  turns: Record<string, TopicTail>;
  /** 增量冷启同步元信息（仅当快照完整未裁员且服务端返回了有效游标时写入） */
  sync?: IdbSyncMeta;
}

/** 一个话题的对话只留最后 n 轮：去掉游标；裁掉了前面的就标 has_more（往上翻再按 K2 取，旧服务端回最近 200 轮） */
function tailTurns(r: TurnsWire, n: number = TAIL_TURNS): TurnsWire {
  const { cursor: _cursor, ...rest } = r;
  if (r.turns.length <= n) return rest;
  return { ...rest, turns: r.turns.slice(-n), has_more: true };
}

/** 校验并整理同步元信息：游标必须是合法时间串且 complete 为真才可用于增量冷启 */
function normalizeSyncMeta(sync: unknown): IdbSyncMeta | undefined {
  if (!sync || typeof sync !== 'object') return undefined;
  const s = sync as Partial<IdbSyncMeta>;
  if (s.complete !== true || typeof s.cursor !== 'string' || !s.cursor || Number.isNaN(Date.parse(s.cursor))) return undefined;
  return {
    cursor: s.cursor,
    dataRev: typeof s.dataRev === 'string' && s.dataRev ? s.dataRev : null,
    keysHash: typeof s.keysHash === 'string' && s.keysHash ? s.keysHash : null,
    questionsHash: typeof s.questionsHash === 'string' && s.questionsHash ? s.questionsHash : null,
    complete: true,
    ...(typeof s.maxVer === 'number' && Number.isFinite(s.maxVer) && s.maxVer > 0 ? { maxVer: s.maxVer } : {}),
  };
}

/** 判断冷启条目是否具备增量冷启条件（未裁员、带有效游标且在 6 天墓碑安全窗口内） */
export function validBootSync(e: IdbEntry | Entry | null | undefined, now: number = Date.now()): IdbSyncMeta | null {
  if (!e || !('sync' in e) || !e.sync) return null;
  if (e.at > now + 60000 || now - e.at > BOOT_INC_MAX_AGE_MS) return null;
  return normalizeSyncMeta(e.sync) ?? null;
}

interface BootSyncEntry {
  v: number;
  site: string;
  who: string;
  at: number;
  sync: IdbSyncMeta;
}

/** 将轻游标元信息同步写入 localStorage（<250 B），供下次页面首行无需等 IndexedDB 即可并行发起增量快照 */
export function saveBootSync(
  store: Store | null,
  site: string,
  who: string,
  sync: IdbSyncMeta | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!store || !who) return false;
  const clean: IdbSyncMeta | undefined = normalizeSyncMeta(sync);
  if (!clean) return false;
  try {
    const entry: BootSyncEntry = { v: IDB_VERSION, site, who, at: now, sync: clean };
    store.setItem(SNAP_SYNC, JSON.stringify(entry));
    store.setItem(SNAP_WHO, who);
    return true;
  } catch {
    return false;
  }
}

/** 同步读取当前站点与身份的未过期轻游标（6 天墓碑安全窗口内）；校验不通过返回 null */
export function loadBootSync(store: Store | null, site: string, now: number = Date.now()): IdbSyncMeta | null {
  if (!store) return null;
  try {
    const who: string | null = store.getItem(SNAP_WHO);
    const raw: string | null = store.getItem(SNAP_SYNC);
    if (!who || !raw) return null;
    const e = JSON.parse(raw) as Partial<BootSyncEntry> | null;
    if (!e || e.v !== IDB_VERSION || e.site !== site || e.who !== who) return null;
    if (typeof e.at !== 'number' || e.at > now + 60000 || now - e.at > BOOT_INC_MAX_AGE_MS) return null;
    return normalizeSyncMeta(e.sync) ?? null;
  } catch {
    return null;
  }
}

/**
 * 存进 IndexedDB 的一份：在 IDB_MAX_BYTES 预算内完整保留全部话题与专项（不裁员）并附带 sync 元信息以支持冷启直接增量；
 * 超出预算时先裁掉最近话题的轮次尾巴，仍超限时退回 IDB_LIMITS 裁剪并去掉 sync（下次冷启走全量轻快照）。
 */
export function buildIdbEntry(
  site: string, who: string, snapshot: SnapshotResponse, room: RoomResponse | null, at: number, roomAt: number,
  topics: readonly { key: string; at: number; data: TurnsWire }[],
  sync: IdbSyncMeta | null = null,
  maxBytes: number = IDB_MAX_BYTES,
): IdbEntry {
  const turns: Record<string, TopicTail> = {};
  [...topics].sort((a, b) => b.at - a.at).slice(0, RECENT_TOPICS).forEach((t) => {
    turns[t.key] = { at: t.at, data: tailTurns(t.data) };
  });
  const roomTrimmed: RoomResponse | null = room ? trimRoom(room, IDB_LIMITS) : null;
  const cleanSync: IdbSyncMeta | undefined = normalizeSyncMeta(sync);
  const fullSnap: SnapshotResponse = cleanSnapshotWire(snapshot);
  const fullEntry: IdbEntry = {
    v: IDB_VERSION,
    site,
    who,
    at,
    roomAt: room ? roomAt : 0,
    snapshot: fullSnap,
    room: roomTrimmed,
    turns,
    ...(cleanSync ? { sync: cleanSync } : {}),
  };
  if (bytesOf(JSON.stringify(fullEntry)) <= maxBytes) return fullEntry;
  const noTurnsEntry: IdbEntry = { ...fullEntry, turns: {} };
  if (bytesOf(JSON.stringify(noTurnsEntry)) <= maxBytes) return noTurnsEntry;
  return {
    v: IDB_VERSION,
    site,
    who,
    at,
    roomAt: room ? roomAt : 0,
    snapshot: trimSnapshot(snapshot, IDB_LIMITS),
    room: roomTrimmed,
    turns: {},
  };
}

/** 读回来的那份对不对得上（版本、站点、身份、过期、形状）；对得上给出来（大厅、话题过期的去掉），不对是 null */
export function checkIdb(e: unknown, site: string, who: string, now: number): IdbEntry | null {
  const x = e as Partial<IdbEntry> | null;
  const fresh = (t: unknown): boolean => typeof t === 'number' && t <= now + 60000 && now - t <= SNAP_TTL_MS;
  if (!x || typeof x !== 'object' || x.v !== IDB_VERSION || x.site !== site || x.who !== who || !fresh(x.at)
    || !x.snapshot || !isArr(x.snapshot.topics) || !isArr(x.snapshot.projects) || !isArr(x.snapshot.questions)) return null;
  const roomOk: boolean = !!x.room && isArr(x.room.turns) && isArr(x.room.outbox) && fresh(x.roomAt);
  const turns: Record<string, TopicTail> = {};
  for (const [k, t] of Object.entries(x.turns ?? {})) if (t && fresh(t.at) && t.data && isArr(t.data.turns)) turns[k] = t;
  const sync: IdbSyncMeta | undefined = normalizeSyncMeta(x.sync);
  const out: IdbEntry = {
    ...(x as IdbEntry),
    room: roomOk ? (x.room as RoomResponse) : null,
    roomAt: roomOk ? (x.roomAt as number) : 0,
    turns,
  };
  if (sync) out.sync = sync;
  else delete out.sync;
  return out;
}

let idbStore: UseStore | null | undefined;
function idb(): UseStore | null {
  if (idbStore === undefined) {
    try {
      idbStore = typeof indexedDB === 'undefined' ? null : createStore('covey-snap', 'kv');
    } catch {
      idbStore = null;
    }
  }
  return idbStore;
}

/** 写一份进 IndexedDB；写成了就把老的 localStorage 那份删掉（只留身份指针）。写不进（隐私模式、配额）返回 false，不报错 */
export async function saveIdb(e: IdbEntry): Promise<boolean> {
  const st: UseStore | null = idb();
  if (!st) return false;
  try {
    await idbSet(keyOf(e.site, e.who), e, st);
    const store: Store | null = browserStore();
    try {
      store?.setItem(SNAP_WHO, e.who);
      if (e.sync) saveBootSync(store, e.site, e.who, e.sync, e.at);
      else store?.removeItem(SNAP_SYNC);
    } catch {
      /* 隐私模式 */
    }
    clearAll(store, '__none__');
    return true;
  } catch {
    return false;
  }
}

/** 身份验过以后：IndexedDB 里别的身份、别的站点留下的都删掉（同 localStorage 写成功后清别的键） */
export async function pruneIdb(site: string, who: string): Promise<void> {
  const st: UseStore | null = idb();
  if (!st) return;
  try {
    const mine: string = keyOf(site, who);
    const rooms: string = roomsKey(site, who);
    for (const k of await idbKeys(st)) if (k !== mine && k !== rooms) await idbDel(k, st);
  } catch {
    /* 读不了就算了 */
  }
}

/* -- 进程内：冷启动读到的那一份（读一次） ---------------------------------------------------------------- */

let boot: IdbEntry | Entry | null | undefined;
/** IndexedDB 那份来晚了（超过 BOOT_WAIT_MS 才读到）：先画了骨架，读到了再交给订阅的人补进查询缓存（慢设备上最需要它） */
let late: IdbEntry | null = null;
let latePromise: Promise<IdbEntry | null> | null = null;
const lateSubs = new Set<(e: IdbEntry) => void>();
/** 订阅来晚了的那份（读到时还没订阅的，订阅时马上给） */
export function onLateBoot(cb: (e: IdbEntry) => void): () => void {
  if (late) cb(late);
  lateSubs.add(cb);
  return () => lateSubs.delete(cb);
}
/** 若 primeBoot 超时后 IndexedDB 仍在读盘，短等其读完（最多 maxMs），供首包并行增量预取复用底稿不误杀回退全量 */
export function waitLateBoot(maxMs = 600): Promise<IdbEntry | null> {
  if (late) return Promise.resolve(late);
  if (!latePromise) return Promise.resolve(null);
  if (typeof window === 'undefined' || maxMs <= 0) return latePromise;
  return Promise.race([latePromise, new Promise<null>((r) => window.setTimeout(() => r(null), maxMs))]);
}

/**
 * 入口在渲染前调一次（index.tsx、自托管 main.tsx）：按最近验过的身份从 IndexedDB 读；最多等 BOOT_WAIT_MS，
 * 读不到、对不上就退回老的 localStorage 那份（过渡一版）
 */
export async function primeBoot(waitMs: number = BOOT_WAIT_MS): Promise<void> {
  if (boot !== undefined || typeof window === 'undefined') return;
  const store: Store | null = browserStore();
  const site: string = siteOf(window.location);
  let who: string | null = null;
  try {
    who = store?.getItem(SNAP_WHO) ?? null;
  } catch {
    who = null;
  }
  if (!who) {
    boot = null;
    return;
  }
  const st: UseStore | null = idb();
  if (st) {
    // 专项负责人对话的尾巴另存一个键：读到就收下（来得晚也收，专项页挂上时用得上），不和快照一起等
    const owner: string = who;
    void idbGet(roomsKey(site, owner), st).then((v: unknown) => {
      if (!dropped) bootRooms = checkRooms(v, Date.now());
    }, () => undefined);
    try {
      const reading: Promise<unknown> = idbGet(keyOf(site, who), st);
      const got: unknown = await Promise.race([reading, new Promise<'late'>((r) => window.setTimeout(() => r('late'), waitMs))]);
      if (boot !== undefined) return;
      if (got === 'late') {
        // 先不等它：读到了再交给 onLateBoot 的订阅者（use-snapshot-cache.ts 补进还空着的查询）并供 waitLateBoot 复用
        latePromise = reading.then((v: unknown) => {
          const e: IdbEntry | null = checkIdb(v, site, who, Date.now());
          if (!e || (boot === null && dropped)) return null;
          late = e;
          lateSubs.forEach((cb) => cb(e));
          return e;
        }, () => null);
      } else {
        const e: IdbEntry | null = checkIdb(got, site, who, Date.now());
        if (e) {
          boot = e;
          return;
        }
      }
    } catch {
      /* 读不了 IndexedDB：退回 localStorage */
    }
  }
  if (boot === undefined) boot = load(store, site, who, Date.now());
}

/** 冷启动读到的快照；没有、过期、对不上都是 null。整个页面生命里只读一次（入口没先 primeBoot 时同步读老的 localStorage 那份） */
export function bootEntry(): Entry | null {
  if (boot === undefined) {
    const store: Store | null = browserStore();
    boot = typeof window === 'undefined' ? null : loadBoot(store, siteOf(window.location), Date.now());
  }
  return boot;
}
/** 冷启动读到的最近几个话题的最后几轮（只有 IndexedDB 那份有） */
export function bootTurns(): Record<string, TopicTail> {
  const b = bootEntry() as IdbEntry | null;
  return b && 'turns' in b && b.turns ? b.turns : {};
}
/** 撤掉冷启动读到的（身份不对、退出登录） */
let dropped = false;
export function dropBoot(): void {
  boot = null;
  late = null;
  latePromise = null;
  bootRooms = {};
  seenRooms.clear();
  dropped = true;
}
/* -- 专项负责人对话的尾巴（冷启动当场画出上一屏） ------------------------------------------------------------ */
/*
 * 快照只带大厅（管家那一路）最近一段，专项页的负责人对话一直是现取：冷启动、关了网页再开，专项页先是一片空白再出“载入对话…”。
 * 这里另存最近打开过的 ROOMS_KEEP 个专项各自最后 ROOM_TAIL 轮（同大厅的裁法：去掉游标，下次一定取一整段再按 key 并），
 * 存在同一个 IndexedDB 里、键是快照键加 .rooms（同站点、同身份才认，退出登录时 clearStored 一起清）。
 * 什么时候写：专项页每次从线上取到负责人对话就记一笔，最多每 ROOMS_SAVE_MS 写一次，切到后台、关页面时马上写；身份还没验过（没有 covey.snap.who）不写。
 */
const ROOMS_KEEP = 8;
const ROOMS_SAVE_MS = 15_000;
export const roomsKey = (site: string, who: string): string => `${keyOf(site, who)}.rooms`;
/** 一个专项负责人对话的尾巴：存下的时刻（毫秒）和裁过的那一段 */
export interface RoomTail {
  at: number;
  data: RoomResponse;
}
/** 冷启动读到的各专项尾巴（读一次）；本页取到过的另在 seenRooms，写盘时两份合起来，最近的在前留 ROOMS_KEEP 个 */
let bootRooms: Record<string, RoomTail> = {};
const seenRooms = new Map<string, RoomTail>();

/** 读回来的那份：每个专项的尾巴形状对、没过期才留 */
export function checkRooms(v: unknown, now: number): Record<string, RoomTail> {
  const out: Record<string, RoomTail> = {};
  if (!v || typeof v !== 'object') return out;
  for (const [k, t] of Object.entries(v as Record<string, Partial<RoomTail>>)) {
    const fresh: boolean = typeof t?.at === 'number' && t.at <= now + 60000 && now - t.at <= SNAP_TTL_MS;
    if (k && fresh && t.data && isArr(t.data.turns) && isArr(t.data.outbox)) out[k] = t as RoomTail;
  }
  return out;
}

/** 要存的那份：本页取到的盖过冷启动读到的，按时刻最近的在前留 ROOMS_KEEP 个，每个裁成最后 ROOM_TAIL 轮 */
export function keepRooms(stored: Record<string, RoomTail>, seen: ReadonlyMap<string, RoomTail>): Record<string, RoomTail> {
  const all = new Map<string, RoomTail>(Object.entries(stored));
  for (const [k, t] of seen) all.set(k, t);
  const out: Record<string, RoomTail> = {};
  [...all.entries()].sort((a, b) => b[1].at - a[1].at).slice(0, ROOMS_KEEP).forEach(([k, t]) => {
    out[k] = { at: t.at, data: trimRoom(t.data, IDB_LIMITS) };
  });
  return out;
}

/** 冷启动读到的这个专项负责人对话的尾巴（本页已经取到过的不算：那份在查询缓存里） */
export function bootRoom(project: string): RoomTail | null {
  return bootRooms[project] ?? null;
}

let roomsTimer: number | undefined;
let roomsHooked = false;
function writeRooms(): void {
  if (roomsTimer !== undefined) window.clearTimeout(roomsTimer);
  roomsTimer = undefined;
  const st: UseStore | null = idb();
  let who: string | null = null;
  try {
    who = browserStore()?.getItem(SNAP_WHO) ?? null;
  } catch {
    who = null;
  }
  if (!st || !who || dropped || !seenRooms.size) return;
  const kept: Record<string, RoomTail> = keepRooms(bootRooms, seenRooms);
  void idbSet(roomsKey(siteOf(window.location), who), kept, st).catch(() => undefined);
}

/** 专项页从线上取到负责人对话：记下，最多每 ROOMS_SAVE_MS 写一次盘；第一次记时挂上切后台、关页面马上写 */
export function rememberRoom(project: string, data: RoomResponse, at: number = Date.now()): void {
  if (typeof window === 'undefined' || !project) return;
  seenRooms.set(project, { at, data });
  if (!roomsHooked) {
    roomsHooked = true;
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') writeRooms(); });
    window.addEventListener('pagehide', writeRooms);
  }
  if (roomsTimer === undefined) roomsTimer = window.setTimeout(writeRooms, ROOMS_SAVE_MS);
}

/** 整份清掉：localStorage 的和 IndexedDB 的 */
export const clearStored = (): void => {
  clearAll(browserStore());
  const st: UseStore | null = idb();
  if (st) void idbClear(st).catch(() => undefined);
};
export const hasBoot = (): boolean => bootEntry() !== null;
export const bootWho = (): string | null => bootEntry()?.who ?? null;
export const storeNow = (): Store | null => browserStore();
