/* 快照按增量取（T765 D2，数据约定 v38）：带 ?since=<上次的 cursor> 只返回这之后变过的话题和现在所有话题的 key，
 * 页面把它按 key 并进上一份。旧服务端不认 since、响应里没有 partial，就是整份，直接替换。纯函数，单测在 scripts/snapshot-merge.test.mjs。
 * 专项也按增量（T1081，契约 K1）：请求带 pinc=1，新服务端只回变过的专项（projects_partial）和全部专项的 key（project_keys），
 * 计数（project_counts）单独带；页面按 key 并进上一份，没变的专项沿用原来的对象。旧服务端不认 pinc，照旧每次整份专项。
 *
 * 什么时候取整份（T876 校准，T1081 收紧，单测在 scripts/calib.test.mjs）：只在有理由时取——
 * 第一次（缓存里没有、或服务端从没给过游标）、并不进去（keys 里有话题上一份和响应里都没有，增量断了档）、连着取失败满 10 分钟后的
 * 第一次成功（断线重连）、离线满 10 分钟后网络恢复（online）、页面在后台待满 10 分钟又切回前台；另留 FULL_BACKSTOP_MS 的长兜底。
 * 单次失败按退避接着取增量（pollMs），不再整份重取。
 * 状态（上一次整份的时刻、待校准的原因、切到后台的时刻、失败的次数）由 hooks/use-workbench.ts 的模块变量拿着，这里只算。 */
import type { QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic, SnapshotWire, SyncTombstone } from '@shared/api.interface';

/**
 * 长兜底：没有别的理由时，距上一次整份满 30 分钟也取一次整份。增量靠服务端按 _updated_at 找变过的话题，照不到的边角
 * （话题删了又用同一个 key 建回、库里改了数据却没动 _updated_at）靠它半小时内补齐，代价是半小时一份整份（几百 KB）。
 * 去掉：改成 Infinity（只剩上面那几种理由）。
 */
export const FULL_BACKSTOP_MS = 30 * 60 * 1000;
/**
 * 断线、离线或在后台待满这么久才取整份（T1081）：以前取失败一次、网络一恢复、在后台待满 30 秒切回来都整份重取（现网约 1.93 MB），
 * 飞书里切出去回个消息再回来正好撞上，回来第一下点击排在它后面。增量本来就能补齐这段时间的变化（服务端按游标找变过的），
 * 短时间断开先接着取增量；断开超过 10 分钟再整份，防游标太旧、边角对不上。
 */
export const OFFLINE_FULL_MS = 10 * 60 * 1000;
/** 页面在后台待了这么久，切回前台的第一次取整份；不满就先取增量（切回来马上就有，不等整份） */
export const AWAY_FULL_MS = OFFLINE_FULL_MS;
/** 取失败后隔多久再取：1 秒起每次翻倍，最多 30 秒（单次失败不再整份重取，见 calibFailed） */
export const BACKOFF_MAX_MS = 30 * 1000;
/** 静置（没有在跑的任务、30 秒没碰页面）时快照几秒取一次 */
export const IDLE_POLL_MS = 3000;
export const IDLE_AFTER_MS = 30 * 1000;

/** 取整份的理由：first 第一次（或服务端不给游标），gap 增量并不进去，reconnect 失败了好一阵（满 OFFLINE_FULL_MS），online 离线好一阵后网络恢复，back 在后台待了好一阵，backstop 长兜底 */
type CalibReason = 'first' | 'gap' | 'reconnect' | 'online' | 'back' | 'backstop';

export interface Calib {
  /** 上一次拿到整份的时刻（毫秒）；0 是还没有 */
  lastFullAt: number;
  /** 下一次取快照要整份的理由（网络恢复、从后台回来）；null 是没有 */
  pending: CalibReason | null;
  /** 页面切到后台的时刻；null 是在前台 */
  hiddenAt: number | null;
  /** 连着取失败的第一次的时刻；null 是上一次成功了 */
  failedAt: number | null;
  /** 连着取失败了几次（退避用） */
  fails: number;
  /** 浏览器报离线（offline 事件）的时刻；null 是没离线 */
  offlineAt: number | null;
}

export const calibStart = (): Calib => ({ lastFullAt: 0, pending: null, hiddenAt: null, failedAt: null, fails: 0, offlineAt: null });

/**
 * 这次取快照怎么取：since 是增量的游标（null 是取整份），reason 是取整份的理由（增量时 null），next 是领走待校准理由以后的状态
 * （这次失败了由 calibFailed 记下，理由在 failedAt 里，不会丢）。cursor 是上一份响应的游标，hasPrev 是缓存里有没有上一份。
 * since 是游标原样，不要自己算时间。
 */
export function planSnapshot(cursor: string | null | undefined, hasPrev: boolean, c: Calib, now: number): { since: string | null; reason: CalibReason | null; next: Calib } {
  if (!hasPrev || !cursor) return { since: null, reason: 'first', next: { ...c, pending: null } };
  if (c.pending) return { since: null, reason: c.pending, next: { ...c, pending: null } };
  if (c.failedAt !== null && now - c.failedAt >= OFFLINE_FULL_MS) return { since: null, reason: 'reconnect', next: c };
  if (now - c.lastFullAt >= FULL_BACKSTOP_MS) return { since: null, reason: 'backstop', next: c };
  return { since: cursor, reason: null, next: c };
}

/** 拿到了一份整份（直接取的，或并不进去再取的） */
export const calibGotFull = (c: Calib, now: number): Calib => ({ ...c, lastFullAt: now });
/** 这次取快照成功了（增量或整份）：失败的记录清掉 */
export const calibOk = (c: Calib): Calib => (c.fails || c.failedAt !== null ? { ...c, fails: 0, failedAt: null } : c);
/**
 * 这次取快照失败了（断线、网关 429、服务端 5xx）：记下第一次失败的时刻和次数。下一次照常取增量（按退避间隔，pollMs），
 * 连着失败满 OFFLINE_FULL_MS 以后的第一次成功才取整份（planSnapshot 的 reconnect）
 */
export const calibFailed = (c: Calib, now: number): Calib => ({ ...c, fails: c.fails + 1, failedAt: c.failedAt ?? now });
/** 浏览器报离线（offline 事件）：记下时刻，连着几次只记第一次 */
export const calibOffline = (c: Calib, now: number): Calib => ({ ...c, offlineAt: c.offlineAt ?? now });
/** 浏览器报网络恢复（online 事件）：离线满 OFFLINE_FULL_MS 才记下 online（下一次整份），不满马上照常取增量 */
export function calibOnline(c: Calib, now: number): Calib {
  const long: boolean = c.offlineAt !== null && now - c.offlineAt >= OFFLINE_FULL_MS;
  return { ...c, offlineAt: null, pending: long ? (c.pending ?? 'online') : c.pending };
}
/** 页面切到后台（visibilitychange 到 hidden）：记下时刻，连着几次只记第一次 */
export const calibHidden = (c: Calib, now: number): Calib => ({ ...c, hiddenAt: c.hiddenAt ?? now });
/** 页面回到前台：在后台待满 AWAY_FULL_MS 就记下 back，下一次取整份；没满照常增量 */
export function calibVisible(c: Calib, now: number): Calib {
  const away: boolean = c.hiddenAt !== null && now - c.hiddenAt >= AWAY_FULL_MS;
  return { ...c, hiddenAt: null, pending: away ? (c.pending ?? 'back') : c.pending };
}

/**
 * 快照隔多久取一次：失败了按次数退避（1、2、4……秒，最多 BACKOFF_MAX_MS）；静置（idle：没有在跑的任务、IDLE_AFTER_MS 没碰页面）
 * IDLE_POLL_MS；其余 base（1 秒）
 */
export function pollMs(c: Calib, idle: boolean, base = 1000): number {
  if (c.fails > 0) return Math.min(BACKOFF_MAX_MS, base * 2 ** Math.min(c.fails, 5));
  return idle ? Math.max(base, IDLE_POLL_MS) : base;
}

/** 剥离托管子路径前缀（如 `/app/<appId>`），返回站内相对路径 */
export function appRelativePathname(pathname: string): string {
  const stripped: string = pathname.replace(/^\/app\/[^/]+(?=\/|$)/iu, '');
  return stripped || '/';
}

/** 当前路径是否直达工作台插件应用页（兼容自托管 `/apps/...` 与托管子路径 `/app/<id>/apps/...`） */
export function isAppsPathname(pathname: string): boolean {
  return /^\/apps(?:\/|$)/iu.test(appRelativePathname(pathname));
}

/** 入口首行快照预取需跳过的路径：配对登录页与直达插件应用页，避免冷启首屏抢占带宽和数据库闸门 */
export function shouldSkipBootSnapshotPrefetch(pathname: string): boolean {
  return /^\/(?:pair|apps)(?:\/|$)/iu.test(appRelativePathname(pathname));
}

/** 现在在哪类页（快照分级节拍用）：conv 话题页、大厅、专项对话（对话自己另取，快照只管侧栏角标）；quiet 设置、记忆、搜索这类；app 工作台插件应用页（降频至 60 秒）；其余 board */
export type PollPage = 'conv' | 'board' | 'quiet' | 'app';
export const APP_SNAPSHOT_POLL_MS = 60_000;
export function pollPage(pathname: string): PollPage {
  const rel: string = appRelativePathname(pathname);
  if (/^\/(butler|activity|topics\/[^/]+|projects\/[^/]+(?:$|\/(chat|t\/)))/u.test(rel)) return 'conv';
  if (/^\/apps(\/|$)/u.test(rel)) return 'app';
  if (/^\/(settings|memory|search|usage|schedules|new)(\/|$)/u.test(rel)) return 'quiet';
  return 'board';
}

/** 多窗格在屏时取所有可见窗格里最紧急的快照节拍：board > conv > quiet > app */
export function pickPollPage(pathnames: readonly string[]): PollPage {
  if (!pathnames.length) return 'board';
  let best: PollPage = 'app';
  for (const p of pathnames) {
    const cur: PollPage = pollPage(p);
    if (cur === 'board') return 'board';
    if (cur === 'conv') best = 'conv';
    else if (cur === 'quiet' && best === 'app') best = 'quiet';
  }
  return best;
}

/**
 * 快照隔多久取一次（按页分级）：失败了照旧退避；应用页（/apps/...）降频至 60 秒，不与插件消息/列表抢带宽与 DB 闸门；
 * 对话页（大厅、话题）快照只管侧栏角标：碰过 20 秒内 2.5 秒、之后 4 秒；
 * 设置、记忆、搜索：碰过 10 秒内 2.5 秒、之后 5 秒；看板、专项简报、话题列表：碰过 10 秒内 1.5 秒，30 秒内有在跑的 1.5 秒、没有 2.5 秒，
 * 再往后有在跑的 3.5 秒、全站都没在跑 5 秒。一碰页面、离上次取过 2 秒以上就马上补取一次（use-workbench.ts watchPage，应用页除外）
 */
export function pagePollMs(c: Calib, page: PollPage, touchedAgo: number, running: boolean): number {
  if (c.fails > 0) return page === 'app' ? Math.max(APP_SNAPSHOT_POLL_MS, pollMs(c, false)) : pollMs(c, false);
  if (page === 'app') return APP_SNAPSHOT_POLL_MS;
  if (page === 'conv') return touchedAgo < 20_000 ? 2500 : 4000;
  if (page === 'quiet') return touchedAgo < 10_000 ? 2500 : 5000;
  if (touchedAgo < 10_000) return 1500;
  if (touchedAgo < 30_000) return running ? 1500 : 2500;
  return running ? 3500 : 5000;
}

/**
 * 响应是不是一份快照（T876）：axios 遇到截断或不是 JSON 的响应体会原样返回字符串（或空串），以前直接当快照存进缓存，
 * 侧栏读 topics.filter 时整页报错（现网无头验收见过一次：一次 5 秒的慢响应之后）。不是就当这次取失败：缓存留着上一份，下一次取整份。
 */
export function isSnapshot(v: unknown): v is SnapshotResponse {
  const o = v as (Partial<SnapshotResponse> & { questions_unchanged?: unknown }) | null;
  // K7：问题没变时（questions_unchanged）服务端不带 questions
  return !!o && typeof o === 'object' && Array.isArray(o.topics) && Array.isArray(o.projects) && (Array.isArray(o.questions) || o.questions_unchanged === true);
}

const byUpdatedDesc = (a: SnapshotTopic, b: SnapshotTopic): number => b.updated_at - a.updated_at;

const verOf = (v: { ver?: number } | undefined | null): number =>
  (typeof v?.ver === 'number' && Number.isFinite(v.ver) && v.ver > 0 ? v.ver : 0);

/** 单调版本合并：两方都带 ver > 0 时，旧 ver 绝不覆盖新 ver；任一方无 ver（兼容旧服务端/老 Bridge）照旧替换 */
function pickByVer<T extends { ver?: number }>(prev: T | undefined, next: T): T {
  if (!prev) return next;
  const pv: number = verOf(prev);
  const nv: number = verOf(next);
  if (pv > 0 && nv > 0 && nv < pv) return prev;
  return next;
}

/** 删除墓碑是否对当前实体生效：墓碑 ver 不低于实体 ver（或任一方为 0 兼容旧数据）时应删除 */
export function tombstoneApplies(entity: { ver?: number } | undefined, tombVer: number): boolean {
  if (!entity) return false;
  const ev: number = verOf(entity);
  if (ev > 0 && tombVer > 0 && tombVer < ev) return false;
  return true;
}

/**
 * 判断服务端 data_rev（格式 `<base>.<n>-<ms>` 或 `<n>-<ms>`）是否发生换库/重置或序号倒退：
 * 发生冲突时增量游标不可信，调用方须回退到全量轻快照
 */
export function revEpochConflict(prevRev: string | null | undefined, nextRev: string | null | undefined): boolean {
  if (!prevRev || !nextRev || prevRev === nextRev) return false;
  const parse = (s: string): { base: string; n: number } | null => {
    const dash: number = s.indexOf('-');
    const head: string = dash >= 0 ? s.slice(0, dash) : s;
    const dot: number = head.indexOf('.');
    if (dot > 0) {
      const n: number = Number(head.slice(dot + 1));
      return Number.isFinite(n) ? { base: head.slice(0, dot), n } : null;
    }
    const n: number = Number(head);
    return Number.isFinite(n) ? { base: '', n } : null;
  };
  const a = parse(prevRev);
  const b = parse(nextRev);
  if (!a || !b) return false;
  if (a.base !== b.base) return true;
  return b.n < a.n;
}

/** 从删除墓碑里按实体类型收出每个 key 的最大墓碑版本 */
function tombstoneMap(deleted: readonly SyncTombstone[] | undefined, type: SyncTombstone['type']): Map<string, number> {
  const m = new Map<string, number>();
  for (const d of deleted ?? []) {
    if (d.type !== type || !d.key) continue;
    const v: number = verOf(d);
    const old: number | undefined = m.get(d.key);
    if (old === undefined || v >= old) m.set(d.key, v);
  }
  return m;
}

/** 用单调 ver 保护整份列表（不让晚到的旧整份把本地已收到的新 ver 回滚）；无冲突时原样复用数组引用 */
function guardListByVer<T extends { ver?: number }>(
  prev: readonly T[] | undefined,
  next: T[],
  keyOfItem: (x: T) => string,
  del: Map<string, number>,
): T[] {
  let out: T[] = next;
  if (prev?.length) {
    const byKey = new Map<string, T>(prev.map((x: T) => [keyOfItem(x), x]));
    let changed = false;
    const guarded: T[] = out.map((x: T) => {
      const picked: T = pickByVer(byKey.get(keyOfItem(x)), x);
      if (picked !== x) changed = true;
      return picked;
    });
    if (changed) out = guarded;
  }
  if (del.size) {
    const filtered: T[] = out.filter((x: T) => {
      const dv: number | undefined = del.get(keyOfItem(x));
      return dv === undefined || !tombstoneApplies(x, dv);
    });
    if (filtered.length !== out.length) out = filtered;
  }
  return out;
}

/**
 * 专项并进上一份（K1）：响应不是专项增量（没有 projects_partial）就是它自己的整份；增量时先应用删除墓碑、再按单调 ver 合并变过的、
 * 没变的留着、不在 project_keys 里的拿掉，顺序照 project_keys；project_counts 里计数变了的换成带新计数的对象。
 * 并不出来（没带 project_keys、或 project_keys 里有专项上一份和响应里都没有）是 null：调用方改取整份。
 * 什么都没变时沿用上一份的数组（依赖它的侧栏、看板不重算）
 */
function mergeProjects(prev: readonly SnapshotProject[], res: SnapshotWire, del: Map<string, number>): SnapshotProject[] | null {
  let list: SnapshotProject[];
  if (!res.projects_partial) list = guardListByVer(prev, res.projects, (p: SnapshotProject) => p.key, del);
  else {
    if (!res.project_keys) return null;
    const byKey = new Map<string, SnapshotProject>(prev.map((p: SnapshotProject) => [p.key, p]));
    for (const [k, dv] of del) {
      if (tombstoneApplies(byKey.get(k), dv)) byKey.delete(k);
    }
    for (const p of res.projects) {
      const dv: number | undefined = del.get(p.key);
      if (dv !== undefined && tombstoneApplies(p, dv)) continue;
      byKey.set(p.key, pickByVer(byKey.get(p.key), p));
    }
    list = [];
    for (const k of res.project_keys) {
      const p: SnapshotProject | undefined = byKey.get(k);
      if (!p) return null;
      list.push(p);
    }
  }
  const counts = res.project_counts;
  if (counts) {
    list = list.map((p: SnapshotProject) => {
      const c = counts[p.key];
      if (!c || (p.counts && p.counts.topics === c.topics && p.counts.waiting === c.waiting && p.counts.running === c.running)) return p;
      return { ...p, counts: { topics: c.topics, waiting: c.waiting, running: c.running } };
    });
  }
  const same: boolean = list.length === prev.length && list.every((p: SnapshotProject, i: number) => p === prev[i]);
  return same ? (prev as SnapshotProject[]) : list;
}

/**
 * 这次快照里有改动的专项（T1089 回归 B）：精简快照（compact=1）时专项页的记忆、文件另取（['project', key]），不再随快照刷新，
 * 有改动时要让开着的专项页重取一次。增量（projects_partial）带回来的专项都算改了；整份时和上一份比 updated_at、记忆条数、文件份数，
 * 新冒出来的也算。只是话题计数变了（project_counts）不算。没有上一份（冷启第一份、没有本地缓存）不算：专项页挂上时自己会取
 */
export function changedProjects(
  prev: Pick<SnapshotResponse, 'projects'> | undefined,
  res: Pick<SnapshotWire, 'projects' | 'projects_partial'>,
): string[] {
  if (!prev) return [];
  const before = new Map<string, SnapshotProject>(prev.projects.map((p: SnapshotProject) => [p.key, p]));
  const out: string[] = [];
  for (const p of res.projects ?? []) {
    const b: SnapshotProject | undefined = before.get(p.key);
    if (res.projects_partial || !b || b.updated_at !== p.updated_at || b.memory_count !== p.memory_count || b.library_count !== p.library_count) out.push(p.key);
  }
  return out;
}

/**
 * 把一次响应并进上一份：不是增量（没有 partial）就是它自己；增量时变过的话题盖掉旧的、没变的留着、不在 keys 里的拿掉，
 * 话题的顺序照 keys（服务端按 updated_at 倒序）；projects、questions、asks、同步时间照响应的（它们每次都是整份）。
 * 并不出来（没有上一份、响应没带 keys、keys 里有话题上一份和响应里都没有）返回 null：调用方改取整份。
 * 合出来的是一份和整份一样的数据（没有 partial、keys），游标是这次响应的。
 */
export function mergeSnapshot(prev: SnapshotResponse | undefined, res: SnapshotWire): SnapshotResponse | null {
  const delTopics: Map<string, number> = tombstoneMap(res.deleted, 'topic');
  const delProjects: Map<string, number> = tombstoneMap(res.deleted, 'project');
  const delQuestions: Map<string, number> = tombstoneMap(res.deleted, 'question');
  // K7：问题没变就沿用上一份的数组（同一个引用，依赖它的不重算）；有删除墓碑或新版本时按 ver 过滤与合并
  const rawQuestions: QuestionView[] | undefined = res.questions_unchanged ? prev?.questions : res.questions;
  if (!rawQuestions) return null;
  const questions: QuestionView[] = res.questions_unchanged
    ? guardListByVer(undefined, rawQuestions, (q: QuestionView) => q.token, delQuestions)
    : guardListByVer(prev?.questions, rawQuestions, (q: QuestionView) => q.token, delQuestions);
  const roomMeta = (base: SnapshotResponse): SnapshotResponse => {
    const keepReads: boolean = base.room_reads === undefined && prev?.room_reads !== undefined;
    const keepUnread: boolean = base.room_unread === undefined && prev?.room_unread !== undefined;
    if (!keepReads && !keepUnread) return base;
    return {
      ...base,
      ...(keepReads ? { room_reads: prev!.room_reads } : {}),
      ...(keepUnread ? { room_unread: prev!.room_unread } : {}),
    };
  };
  if (!res.partial && !res.projects_partial) {
    const base: SnapshotResponse = roomMeta(strip(res));
    const topics: SnapshotTopic[] = guardListByVer(prev?.topics, base.topics, (t: SnapshotTopic) => t.key, delTopics);
    const projects: SnapshotProject[] = guardListByVer(prev?.projects, base.projects, (p: SnapshotProject) => p.key, delProjects);
    if (!res.questions_unchanged && topics === base.topics && projects === base.projects && questions === base.questions) return base;
    return { ...base, topics, projects, questions };
  }
  if (!prev) return null;
  const projects: SnapshotProject[] | null = mergeProjects(prev.projects, res, delProjects);
  if (!projects) return null;
  if (!res.partial) {
    const base: SnapshotResponse = roomMeta(strip(res));
    const topics: SnapshotTopic[] = guardListByVer(prev.topics, base.topics, (t: SnapshotTopic) => t.key, delTopics);
    return { ...base, topics, projects, questions };
  }
  let topics: SnapshotTopic[];
  if (res.keys_unchanged) {
    // K7：话题集合没变（服务端按 key 字典序算的集合哈希），这次不带 keys：沿用上一份的话题，先扣删除墓碑再按单调 ver 合并，按 updated_at 倒序重排。
    // 冒出上一份没有的 key（并发窗口的极端情况）就并不进去，调用方取一次整份
    if (!res.topics.length && !delTopics.size) topics = prev.topics;
    else {
      const byKey = new Map<string, SnapshotTopic>(prev.topics.map((t: SnapshotTopic) => [t.key, t]));
      for (const [k, dv] of delTopics) {
        if (tombstoneApplies(byKey.get(k), dv)) byKey.delete(k);
      }
      for (const t of res.topics) {
        const dv: number | undefined = delTopics.get(t.key);
        if (dv !== undefined && tombstoneApplies(t, dv)) continue;
        if (!byKey.has(t.key)) return null;
        byKey.set(t.key, pickByVer(byKey.get(t.key), t));
      }
      topics = [...byKey.values()].sort(byUpdatedDesc);
    }
  } else {
    if (!res.keys) return null;
    const byKey = new Map<string, SnapshotTopic>(prev.topics.map((t: SnapshotTopic) => [t.key, t]));
    for (const [k, dv] of delTopics) {
      if (tombstoneApplies(byKey.get(k), dv)) byKey.delete(k);
    }
    for (const t of res.topics) {
      const dv: number | undefined = delTopics.get(t.key);
      if (dv !== undefined && tombstoneApplies(t, dv)) continue;
      byKey.set(t.key, pickByVer(byKey.get(t.key), t));
    }
    topics = [];
    for (const k of res.keys) {
      const t: SnapshotTopic | undefined = byKey.get(k);
      if (!t) return null;
      topics.push(t);
    }
  }
  // 没有话题变过、顺序也没变：沿用上一份的数组，别让依赖它的组件白重算
  const same: boolean = topics === prev.topics || (!res.topics.length && !delTopics.size && topics.length === prev.topics.length && topics.every((t: SnapshotTopic, i: number) => t === prev.topics[i]));
  return { ...roomMeta(strip(res)), projects, questions, topics: same ? prev.topics : topics };
}

/** 对比前后两份快照中状态、版本、开着的题或房间已读水位发生变化的话题/负责人/管家/全部动态，供开着的窗格按需补拉轮次 */
export function changedTopicSignals(
  prev: Pick<SnapshotResponse, 'topics' | 'room_reads' | 'room_unread'> & Partial<Pick<SnapshotResponse, 'questions'>> | undefined,
  next: Pick<SnapshotResponse, 'topics' | 'room_reads' | 'room_unread'> & Partial<Pick<SnapshotResponse, 'questions'>>,
): { topicKeys: string[]; leadProjects: string[]; butlerChanged: boolean; activityChanged: boolean } {
  if (!prev) return { topicKeys: [], leadProjects: [], butlerChanged: false, activityChanged: false };
  const before = new Map<string, SnapshotTopic>(prev.topics.map((t: SnapshotTopic) => [t.key, t]));
  const topicKeys: string[] = [];
  const leadSet = new Set<string>();
  let butlerChanged = false;
  let activityChanged = false;
  for (const t of next.topics) {
    const b: SnapshotTopic | undefined = before.get(t.key);
    if (
      !b
      || b.updated_at !== t.updated_at
      || b.ver !== t.ver
      || b.state !== t.state
      || b.round !== t.round
      || b.latest_job_id !== t.latest_job_id
      || b.latest_status !== t.latest_status
      || b.unseen !== t.unseen
    ) {
      topicKeys.push(t.key);
      if (t.kind === 'lead' && t.project_key) {
        leadSet.add(t.project_key);
        activityChanged = true;
      } else if (t.kind === 'butler') {
        butlerChanged = true;
        activityChanged = true;
      } else if (t.kind === 'topic' && !t.chat) {
        const roomVisibleChanged: boolean = !b
          || b.state !== t.state
          || b.tone !== t.tone
          || b.latest !== t.latest
          || b.unseen !== t.unseen
          || b.project_key !== t.project_key;
        if (roomVisibleChanged) {
          activityChanged = true;
          if (t.project_key) leadSet.add(t.project_key);
          else butlerChanged = true;
        }
      }
    }
  }
  // 快照里开着的题变了（飞书上答完、又问了一道），话题那几个字段却可能没变：照样补拉这个话题的轮次，
  // 不然安静的窗格不定时轮询，问题卡要挂到下一次别的变化才消失
  if (prev.questions && next.questions && prev.questions !== next.questions) {
    const pairs = (list: readonly QuestionView[]): Set<string> => new Set<string>(list.map((q: QuestionView) => `${q.topic_key}\u0000${q.token}`));
    const wasOpen: Set<string> = pairs(prev.questions);
    const nowOpen: Set<string> = pairs(next.questions);
    const keys = new Set<string>(topicKeys);
    for (const [from, to] of [[wasOpen, nowOpen], [nowOpen, wasOpen]] as const) {
      for (const pair of from) {
        if (to.has(pair)) continue;
        const key: string = pair.slice(0, pair.indexOf('\u0000'));
        if (keys.has(key)) continue;
        keys.add(key);
        topicKeys.push(key);
      }
    }
  }
  const prevReads = prev.room_reads ?? {};
  const nextReads = next.room_reads ?? {};
  const readKeys = new Set<string>([...Object.keys(prevReads), ...Object.keys(nextReads)]);
  for (const rk of readKeys) {
    const pr = prevReads[rk];
    const nr = nextReads[rk];
    if (pr?.key === nr?.key && pr?.at === nr?.at) continue;
    if (rk === 'butler') butlerChanged = true;
    else if (rk === 'activity') activityChanged = true;
    else if (rk.startsWith('lead:')) leadSet.add(rk.slice(5));
    activityChanged = true;
  }
  return { topicKeys, leadProjects: [...leadSet], butlerChanged, activityChanged };
}

/** 非聚焦可见窗格在跑时的降频轮询间隔（毫秒）；安静态停定时轮询，改随全局快照变化按需刷新 */
export const UNFOCUSED_POLL_MS = 2800;

/** 切回前台时各可见窗格轮询错峰间隔（毫秒） */
export const FOREGROUND_STAGGER_MS = 150;

export type PollPaneTier = 'focused' | 'visible' | 'hidden';

/** 按窗格三级活跃度计算对话轮次轮询间隔（纯函数，供单测验证）：
 *  - hidden：false（停轮询）
 *  - visible（分屏非聚焦）：在跑降频到 2.8s，空闲 false（改由快照 diff 按需刷新）
 *  - focused（当前聚焦）：电脑 1s/2s，手机 2s/5s */
export function panePollInterval(
  tier: PollPaneTier,
  running: boolean,
  phone: boolean,
  pollMs = 1000,
  slowPollMs = 2000,
): number | false {
  if (tier === 'hidden') return false;
  if (tier === 'visible') return running ? UNFOCUSED_POLL_MS : false;
  return running ? (phone ? 2000 : pollMs) : (phone ? 5000 : slowPollMs);
}

/** 规划切回前台时的补拉时序（纯函数，供单测验证）：聚焦窗格 0ms 立即补拉，其余可见窗格按 150ms 递增错峰 */
export function planStaggeredRefetch<T>(
  items: readonly T[],
  isFocused: (item: T) => boolean,
  stepMs: number = FOREGROUND_STAGGER_MS,
): { item: T; delayMs: number }[] {
  const out: { item: T; delayMs: number }[] = [];
  let bgIndex = 0;
  for (const item of items) {
    if (isFocused(item)) {
      out.push({ item, delayMs: 0 });
    } else {
      bgIndex += 1;
      out.push({ item, delayMs: bgIndex * stepMs });
    }
  }
  return out;
}

/** 登记当前处于聚焦态的对话查询键，供切回前台时区分聚焦格（0ms）与其余可见格（150ms 错峰） */
const focusedQueryKeys = new Map<string, number>();

export function trackFocusedQueryKey(sig: string): () => void {
  focusedQueryKeys.set(sig, (focusedQueryKeys.get(sig) ?? 0) + 1);
  return () => {
    const next: number = (focusedQueryKeys.get(sig) ?? 1) - 1;
    if (next <= 0) focusedQueryKeys.delete(sig);
    else focusedQueryKeys.set(sig, next);
  };
}

export function isFocusedQueryKey(queryKey: readonly unknown[]): boolean {
  return (focusedQueryKeys.get(JSON.stringify(queryKey)) ?? 0) > 0;
}

/** 去掉增量的记号（partial、keys、专项增量的几项、unchanged、data_rev、deleted），合出来的是一份和整份一样的数据；游标留着（调用方另存） */
const WIRE_ONLY: readonly string[] = ['partial', 'keys', 'projects_partial', 'project_keys', 'project_counts', 'data_rev', 'keys_hash', 'questions_hash', 'keys_unchanged', 'questions_unchanged', 'deleted'];
function strip(res: SnapshotWire): SnapshotResponse {
  if (!WIRE_ONLY.some((k: string) => k in res)) return res as SnapshotResponse;
  const { partial: _p, keys: _k, projects_partial: _pp, project_keys: _pk, project_counts: _pc, data_rev: _r,
    keys_hash: _kh, questions_hash: _qh, keys_unchanged: _ku, questions_unchanged: _qu, deleted: _d, ...rest } = res;
  return rest as SnapshotResponse;
}
