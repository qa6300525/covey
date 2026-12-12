/* 未同步老话题状态页与取回操作（topic_fetch）的纯状态推导、超时计算与文案生成。
 * 无 DOM 与定时器依赖，由 ArchiveFetch.tsx 消费，单测在 scripts/archive-fetch.test.mjs。 */
import { plainReceipt } from './opWords';
import { topicKeyOf } from './topicSlot';

/** 等待本机 Covey 返回 topic_fetch 操作回执的超时上限（常态实测 0.15–1.3 秒） */
export const ARCHIVE_FETCH_RECEIPT_TIMEOUT_MS = 30_000;
/** 收到 done 回执后等待话题同步进网页快照的超时上限（常态实测 0.6–1.4 秒） */
export const ARCHIVE_FETCH_SYNC_TIMEOUT_MS = 25_000;
/** 从发起取回到话题落入网页快照的总超时硬上限，避免回执偏慢叠加同步卡顿时过久转圈 */
export const ARCHIVE_FETCH_TOTAL_TIMEOUT_MS = 45_000;

export type ArchiveFetchOrigin = 'direct' | 'search' | 'chat';

export type ArchiveFetchStage =
  | 'idle'
  | 'checking'
  | 'unsupported'
  | 'requesting'
  | 'syncing'
  | 'receipt_timeout'
  | 'sync_timeout'
  | 'unsent'
  | 'failed';

export type ArchiveFetchTone = 'neutral' | 'loading' | 'warn' | 'error';

export interface TopicHint {
  number: number | null;
  title: string;
}

export interface ArchiveFetchResultLike {
  phase: 'done' | 'failed' | 'unsent' | 'timeout';
  message?: string;
}

export interface ArchiveFetchSnapshot {
  requested: boolean;
  startedAt: number | null;
  doneAt: number | null;
  result: ArchiveFetchResultLike | null;
}

export interface ArchiveFetchView {
  stage: ArchiveFetchStage;
  tone: ArchiveFetchTone;
  title: string;
  detail: string;
  primaryAction: 'fetch' | 'retry' | null;
  primaryLabel: string;
  showBoardLink: boolean;
  showSearchLink: boolean;
  busy: boolean;
}

/** 外边界一次校验：从路由 state 中提取可选的话题编号与标题提示（如派出话题胶囊带入） */
export function parseTopicHint(state: unknown): TopicHint | null {
  if (!state || typeof state !== 'object') return null;
  const raw: unknown = (state as { topicHint?: unknown }).topicHint;
  if (!raw || typeof raw !== 'object') return null;
  const rec = raw as { number?: unknown; title?: unknown };
  const num: number | null = typeof rec.number === 'number' && Number.isInteger(rec.number) && rec.number > 0
    ? rec.number
    : null;
  const title: string = typeof rec.title === 'string' ? rec.title.trim().slice(0, 160) : '';
  if (num === null && !title) return null;
  return { number: num, title };
}

/** 外边界一次校验：从链接 data-topic-number / data-topic-title 提取话题提示（供 Alt+点击分屏打开复用） */
export function parseTopicHintFromDataset(
  dataset: { topicNumber?: string; topicTitle?: string } | null | undefined,
): TopicHint | null {
  if (!dataset) return null;
  const parsedNum: number = dataset.topicNumber ? Number(dataset.topicNumber) : NaN;
  const num: number | null = Number.isInteger(parsedNum) && parsedNum > 0 ? parsedNum : null;
  const title: string = typeof dataset.topicTitle === 'string' ? dataset.topicTitle.trim().slice(0, 160) : '';
  if (num === null && !title) return null;
  return { number: num, title };
}

/** 生成未同步/取回中话题的友好页签标题，避免在页签栏裸露 32 位十六进制话题 key */
export function formatUnsyncedTabTitle(
  hint: TopicHint | null | undefined,
  origin: ArchiveFetchOrigin = 'direct',
): string {
  const num: number | null = hint?.number ?? null;
  const title: string = hint?.title?.trim() ?? '';
  if (num !== null && title) return `T${num} ${title}`;
  if (num !== null) return `T${num}`;
  if (title) return title;
  if (origin === 'chat') return '直答话题';
  if (origin === 'search') return '归档话题';
  return '未同步的话题';
}

const MAX_TOPIC_HINTS = 64;
const rememberedHints = new Map<string, TopicHint>();

/** 跨路由与分屏打开临时记住话题编号与标题提示（有界 LRU，供 Alt+点击或重挂状态页复用） */
export function rememberTopicHint(topicKey: string, hint: TopicHint | null): void {
  const key: string = topicKey.trim();
  if (!key || !hint || (hint.number === null && !hint.title.trim())) return;
  if (rememberedHints.has(key)) rememberedHints.delete(key);
  rememberedHints.set(key, { number: hint.number, title: hint.title.trim().slice(0, 160) });
  while (rememberedHints.size > MAX_TOPIC_HINTS) {
    const oldest: string | undefined = rememberedHints.keys().next().value;
    if (!oldest) break;
    rememberedHints.delete(oldest);
  }
}

export function readTopicHint(topicKey: string): TopicHint | null {
  const key: string = topicKey.trim();
  if (!key) return null;
  return rememberedHints.get(key) ?? null;
}

export function clearRememberedTopicHints(): void {
  rememberedHints.clear();
}

/** 计算收到 done 回执后剩余可等待网页同步的毫秒数（同时受同步窗口与总超时约束） */
export function remainingSyncTimeoutMs(
  startedAt: number | null,
  doneAt: number | null,
  now: number,
  syncTimeoutMs: number = ARCHIVE_FETCH_SYNC_TIMEOUT_MS,
  totalTimeoutMs: number = ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
): number | null {
  if (doneAt === null) return null;
  const syncLeft: number = syncTimeoutMs - Math.max(0, now - doneAt);
  const totalLeft: number = startedAt !== null
    ? totalTimeoutMs - Math.max(0, now - startedAt)
    : syncLeft;
  return Math.max(0, Math.min(syncLeft, totalLeft));
}

/** 计算请求发出后的剩余总超时毫秒数（作为回执等待的兜底上限） */
export function remainingTotalTimeoutMs(
  startedAt: number | null,
  now: number,
  totalTimeoutMs: number = ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
): number | null {
  if (startedAt === null) return null;
  return Math.max(0, totalTimeoutMs - Math.max(0, now - startedAt));
}

/** 汇总需在快照裁剪时豁免的话题 key：当前直达路由、在屏未同步状态页与正在取回的话题 */
export function collectPreservedTopicKeys(
  locPathname: string,
  mountedUnsyncedKeys: ReadonlySet<string>,
  fetchingKeys: ReadonlySet<string>,
): ReadonlySet<string> {
  const out = new Set<string>();
  const routeKey: string = topicKeyOf(locPathname);
  if (routeKey) out.add(routeKey);
  for (const k of mountedUnsyncedKeys) {
    if (k) out.add(k);
  }
  for (const k of fetchingKeys) {
    if (k) out.add(k);
  }
  return out;
}

/** 根据当前能力、入口来源、请求状态与时钟推导出用户可见的页面状态与动作 */
export function resolveArchiveFetchView(input: {
  opsReady: boolean;
  able: boolean;
  origin: ArchiveFetchOrigin;
  state: ArchiveFetchSnapshot;
  now: number;
  syncTimeoutMs?: number;
  totalTimeoutMs?: number;
}): ArchiveFetchView {
  const { opsReady, able, origin, state, now } = input;
  const syncTimeoutMs: number = input.syncTimeoutMs ?? ARCHIVE_FETCH_SYNC_TIMEOUT_MS;
  const totalTimeoutMs: number = input.totalTimeoutMs ?? ARCHIVE_FETCH_TOTAL_TIMEOUT_MS;
  const showSearchLink: boolean = origin === 'search';

  if (!opsReady) {
    return {
      stage: 'checking',
      tone: 'neutral',
      title: origin === 'direct'
        ? '这个话题还没同步到网页'
        : origin === 'chat'
          ? '正在准备取回直答话题'
          : '正在准备取回老话题',
      detail: '正在读取当前 Covey 支持的操作，请稍候…',
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink,
      busy: true,
    };
  }

  if (!able) {
    return {
      stage: 'unsupported',
      tone: 'warn',
      title: origin === 'chat' ? '当前 Covey 暂不支持取回直答话题' : '这个话题还没同步到网页',
      detail: origin === 'chat'
        ? '当前 Covey 还不能把外部直答话题取回网页，请升级到新版本后再试。'
        : '当前 Covey 还不能把老话题取回网页，请升级到新版本后再试；原话题在飞书里照常可以查看。',
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink,
      busy: false,
    };
  }

  if (!state.requested) {
    return {
      stage: 'idle',
      tone: 'neutral',
      title: '这个话题还没同步到网页',
      detail: '超过 30 天没动静的话题不常驻网页，点下方按钮可从本机取回，取回后保留 7 天。',
      primaryAction: 'fetch',
      primaryLabel: '取回话题',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  if (state.result?.phase === 'unsent') {
    const reason: string = plainReceipt(state.result.message);
    return {
      stage: 'unsent',
      tone: 'error',
      title: '取回请求没发出去',
      detail: reason
        ? `请求没能送到网页服务（${reason}）。请检查网络连接后再试一次。`
        : '请求没能送到网页服务，请检查网络连接后再试一次。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink,
      busy: false,
    };
  }

  if (state.result?.phase === 'failed') {
    const reason: string = plainReceipt(state.result.message);
    return {
      stage: 'failed',
      tone: 'error',
      title: '没能取回这个话题',
      detail: reason
        ? `Covey 返回：${reason}。如果本地记录已清理，可在飞书原话题串里查看。`
        : 'Covey 没能从本机取回这个话题，可能是记录已不存在。你可以再试一次，或在飞书原话题串里查看。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink,
      busy: false,
    };
  }

  if (state.result?.phase === 'timeout') {
    return {
      stage: 'receipt_timeout',
      tone: 'warn',
      title: '等待本地取回超时',
      detail: '取回请求已发出，但等待本机 Covey 回执超时（运行 Covey 的机器可能暂时不在线或正在重启）。你可以再试一次，或先返回看板。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink,
      busy: false,
    };
  }

  if (state.result?.phase === 'done') {
    const left: number | null = remainingSyncTimeoutMs(state.startedAt, state.doneAt, now, syncTimeoutMs, totalTimeoutMs);
    if (left !== null && left <= 0) {
      return {
        stage: 'sync_timeout',
        tone: 'warn',
        title: '同步到网页超时',
        detail: origin === 'chat'
          ? 'Covey 已收到取回请求，但等待同步到网页超时，还没载入这条直答话题。你可以再试一次，或先返回看板。'
          : 'Covey 已收到取回请求，但等待同步到网页超时，还没载入这个话题的对话。你可以再试一次，或先返回看板。',
        primaryAction: 'retry',
        primaryLabel: '再试一次',
        showBoardLink: true,
        showSearchLink,
        busy: false,
      };
    }
    return {
      stage: 'syncing',
      tone: 'loading',
      title: '已收到本地回执，正在同步对话…',
      detail: origin === 'chat'
        ? 'Covey 正在把这条直答话题同步到网页，通常需要几秒，请稍候。'
        : 'Covey 正在把这个老话题的记录同步到网页，通常需要几秒；超时后会自动停止等待并允许重试。',
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink,
      busy: true,
    };
  }

  const totalLeft: number | null = remainingTotalTimeoutMs(state.startedAt, now, totalTimeoutMs);
  if (totalLeft !== null && totalLeft <= 0) {
    return {
      stage: 'receipt_timeout',
      tone: 'warn',
      title: '等待本地取回超时',
      detail: '取回请求已发出，但等待本机 Covey 回执超时（运行 Covey 的机器可能暂时不在线或正在重启）。你可以再试一次，或先返回看板。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink,
      busy: false,
    };
  }

  return {
    stage: 'requesting',
    tone: 'loading',
    title: origin === 'chat' ? '正在取回直答话题…' : '正在请 Covey 取回这个话题…',
    detail: origin === 'chat'
      ? '正在请 Covey 把这条直答话题取回网页，稍候即可查看进度与结果。'
      : '正在通知本机 Covey 拉回历史记录，通常需要 1–3 秒；取回后会自动打开对话并保留 7 天。',
    primaryAction: null,
    primaryLabel: '',
    showBoardLink: true,
    showSearchLink,
    busy: true,
  };
}
