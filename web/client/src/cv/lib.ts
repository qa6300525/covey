import type { SnapshotTopic, StepView, TurnView } from '@shared/api.interface';

import { STATES, TONE_KEYS, type ToneKey } from './look.gen';
import { formatModelName } from './modelName';

export type { ToneKey } from './look.gen';

/** v4 及更早的数据没有 tone，只有中文 state：只在这里换一次，别处一律看 tone */
const V4_STATE: Record<string, ToneKey> = { 等你: 'waiting', 在做: 'running', 失败: 'stopped', 停住了: 'stopped', 可能卡住: 'stuck', 已停止: 'cancelled', 空闲: 'idle' };

/** 话题此刻的状态（数据约定 v5 的 tone，core/look.py STATES 的 key） */
export function toneOf(t: Pick<SnapshotTopic, 'state' | 'unseen'> & { tone?: string | null }): ToneKey {
  if (t.tone && (TONE_KEYS as readonly string[]).includes(t.tone)) return t.tone as ToneKey;
  if (t.state === '做完') return t.unseen ? 'result' : 'done';
  return V4_STATE[t.state] ?? 'idle';
}
export const toneWord = (k: ToneKey): string => STATES[k].word;
/** 在跑（含可能卡住） */
export const isRunningTone = (k: ToneKey): boolean => k === 'running' || k === 'stuck';
export const isWaiting = (t: Parameters<typeof toneOf>[0]): boolean => toneOf(t) === 'waiting';
export const isRunning = (t: Parameters<typeof toneOf>[0]): boolean => isRunningTone(toneOf(t));
/** 判断轮次是否在跑一律用 isRunningTurn（排除 role='event' 的协作/系统事件行，避免已停止话题被协作事件锁死） */
export const isRunningTurn = (t: { role?: string; status: string }): boolean => t.role !== 'event' && t.status === 'running';
/** 缓存态（boot）下不展示“可能卡住”这类依赖时钟推进的红黄告警，统一温和降级为“在做” */
export const bootSafeTone = (tone: ToneKey, live: boolean): ToneKey => (!live && tone === 'stuck' ? 'running' : tone);
/** 话题页运行态单一判定：轮次数据就绪后一律以 turns 里的真实运行轮次为准，不再和低频快照做 OR 导致刚结束又闪回“在做”；仅首帧轮次尚未到达时暂用快照占位 */
export function resolveTopicRunning(opts: {
  turnsReady: boolean;
  turns: readonly Pick<TurnView, 'role' | 'status' | 'topic_key'>[];
  topicKey?: string;
  snapTopic?: Pick<SnapshotTopic, 'state' | 'unseen'> & { tone?: string | null };
}): boolean {
  if (opts.turnsReady) {
    return opts.turns.some((t) => isRunningTurn(t) && (!opts.topicKey || !t.topic_key || t.topic_key === opts.topicKey));
  }
  return !!opts.snapTopic && isRunning(opts.snapTopic);
}
/** 话题页头状态胶囊色调：轮次就绪后以 turns 真实运行态为准，避免滞后快照把已结束话题拖回“在做”或把刚开跑的压成“做完” */
export function resolveTopicHeadTone(opts: {
  topic: Pick<SnapshotTopic, 'state' | 'unseen' | 'board'> & { tone?: string | null };
  baseTone: ToneKey;
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  pressing: boolean;
  lastStatus?: string;
  snapLive: boolean;
}): ToneKey {
  if (opts.turnsReady && opts.running && !isRunningTone(opts.baseTone)) {
    return 'running';
  }
  if (opts.turnsReady && !opts.running && isRunningTone(opts.baseTone)) {
    if (opts.failed) return opts.pressing ? 'stopped' : 'cancelled';
    if (opts.lastStatus === 'stopped') return 'cancelled';
    if (opts.lastStatus === 'waiting') return 'waiting';
    if (opts.lastStatus === 'done') return opts.topic.unseen ? 'result' : 'done';
    return 'idle';
  }
  const resolved: ToneKey = opts.failed && !opts.running && !isWaiting(opts.topic)
    ? (opts.pressing ? 'stopped' : 'cancelled')
    : opts.baseTone;
  return bootSafeTone(resolved, opts.snapLive);
}
/** 排序用：要你处理的在前（look 的 PRESSING），其余按背景 */
export const TONE_RANK: Record<ToneKey, number> = { waiting: 0, stopped: 1, stuck: 1, running: 2, result: 3, queued: 4, done: 5, cancelled: 6, idle: 7 };
/** 做完了（看过没看过都算） */
export const isFinished = (t: Parameters<typeof toneOf>[0]): boolean => ['result', 'done'].includes(toneOf(t));

/** Harness 的显示名：Covey 推的 harness_title（v62，Harness 声明的 title，卡片上写的同一个）。
 * compat(v62 之前的 Covey 不推 harness_title)：没有时按名字认 Claude Code、Codex、Antigravity，别的原样；
 * retire when 在用的 Covey 都报到 ≥ v62（版本握手），再预告一个版本后删 */
export const harnessName = (h: string, title?: string): string =>
  title || (h ? (/codex/iu.test(h) ? 'Codex' : /claude/iu.test(h) ? 'Claude Code' : /^agy\b|antigravity/iu.test(h) ? 'Antigravity' : h) : '');
/** 话题（或带 harness 的条目）的 Harness 显示名，见 harnessName */
export const harnessTitle = (t: { harness?: string; harness_title?: string } | null | undefined): string =>
  t ? harnessName(t.harness ?? '', t.harness_title) : '';
/** “Claude Code · Opus 5.5”：模型用 Covey 推的可读名（v7 model_name），并统一格式化裸露的内部模型代号；
 * 模型不在 Harness 自带账号上时中间写供应商（Antigravity · Flux · Gemini 4 Neon），和设置、启动卡同一个叫法 */
export const engineText = (t: { harness?: string; harness_title?: string; model?: string; model_name?: string; provider_name?: string } | null | undefined): string =>
  t ? [harnessTitle(t), t.provider_name ?? '', formatModelName(t.model_name ?? t.model ?? '')].filter(Boolean).join(' · ') : '';
/** v62：话题的 Harness 能不能做 action（Covey 按门控表算的 actions）；旧 Covey 不推 actions 时是 undefined（不知道） */
export const harnessCan = (t: { actions?: readonly string[] } | null | undefined, action: string): boolean | undefined =>
  Array.isArray(t?.actions) ? t.actions.includes(action) : undefined;
/** v62：话题在做、它的 Harness 收不了补充（actions 里没有 steer）：这时说的话 Covey 排到下一轮，输入框要明说，不让人以为这一轮会看到。
 * 旧 Covey（没有 actions）不知道，照旧不提示；管家不按它：管家在做时你说的话另开一路或由它判断，不排到下一轮 */
export const steerQueues = (t: { actions?: readonly string[]; kind?: string } | null | undefined, running: boolean): boolean =>
  running && !!t && t.kind !== 'butler' && harnessCan(t, 'steer') === false;
/** steerQueues 时输入框的占位和下面那行提示（who：Harness 的名字）；手机上占位只留前半句 */
export const queuedWords = (who: string, desktop: boolean): { placeholder: string; hint: string } => ({
  placeholder: desktop ? `会排到下一轮：${who}${/[A-Za-z0-9]$/u.test(who) ? ' ' : ''}在做时收不了补充` : '会排到下一轮…',
  hint: `现在发的话会排到下一轮，${who}${/[A-Za-z0-9]$/u.test(who) ? ' ' : ''}做完这一轮才看到`,
});

export const STEP_CLS: Record<string, string> = {
  read: 'read', search: 'read', edit: 'write', command: 'bash', subagent: 'sub', think: 'think', web: 'web', other: '',
};
/** 一轮的真实总步数（v66 截断时用 total_steps，大厅省略 steps 明细时读 steps_count，其余回退 steps.length） */
export function turnTotalSteps(t: Pick<TurnView, 'steps' | 'total_steps' | 'steps_count'>): number {
  const shown: number = t.steps?.length ?? 0;
  const raw: number = typeof t.total_steps === 'number' && Number.isFinite(t.total_steps) && t.total_steps > 0 ? Math.round(t.total_steps) : 0;
  const count: number = typeof t.steps_count === 'number' && Number.isFinite(t.steps_count) && t.steps_count > 0 ? Math.round(t.steps_count) : 0;
  return Math.max(raw, shown, count);
}

/** 一轮的“工具 N · 思考 N”（发生 80 步截断或大厅省略 steps 明细时按真实计数展示，并标记 truncated 以便按需加载） */
export function turnStats(t: TurnView): { tools: number; thinks: number; total: number; shown: number; truncated: boolean; seconds: number | null } | null {
  const seconds: number | null = t.seconds ?? (t.started_at && t.ended_at ? t.ended_at - t.started_at : null);
  if (t.steps && t.steps.length) {
    const shown: number = t.steps.length;
    const total: number = turnTotalSteps(t);
    const truncated: boolean = total > shown;
    const thinks: number = t.steps.filter((s: StepView) => s.kind === 'think').length;
    return truncated
      ? { tools: total, thinks: 0, total, shown, truncated: true, seconds }
      : { tools: shown - thinks, thinks, total: shown, shown, truncated: false, seconds };
  }
  const count: number = typeof t.steps_count === 'number' && Number.isFinite(t.steps_count) && t.steps_count > 0 ? Math.round(t.steps_count) : 0;
  if (!count) return null;
  const toolSteps: number = typeof t.tool_steps === 'number' && Number.isFinite(t.tool_steps) && t.tool_steps > 0 ? Math.round(t.tool_steps) : 0;
  const thinkSteps: number = typeof t.think_steps === 'number' && Number.isFinite(t.think_steps) && t.think_steps > 0 ? Math.round(t.think_steps) : 0;
  if (toolSteps + thinkSteps > 0 && toolSteps + thinkSteps >= count) {
    return { tools: toolSteps, thinks: thinkSteps, total: count, shown: 0, truncated: false, seconds };
  }
  return { tools: count, thinks: 0, total: count, shown: 0, truncated: true, seconds };
}

/** 把运行中 `turn.body` 里的多条进展说明按顶层空行分块（保留围栏代码块完整），默认只展开最新 keep 条、较早条目可折叠展开 */
export function splitLiveProgress(body: string, keep = 3): { blocks: string[]; earlier: string[]; recent: string[] } {
  const raw: string = String(body || '').trim();
  if (!raw) return { blocks: [], earlier: [], recent: [] };
  const lines: string[] = raw.replace(/\r\n/gu, '\n').split('\n');
  const blocks: string[] = [];
  let cur: string[] = [];
  let fence = '';
  const flush = (): void => {
    const text: string = cur.join('\n').trim();
    if (text) blocks.push(text);
    cur = [];
  };
  for (const line of lines) {
    const m: RegExpMatchArray | null = /^\s*(`{3,}|~{3,})/u.exec(line);
    if (m) {
      if (!fence) fence = m[1][0];
      else if (line.trim().startsWith(fence.repeat(3))) fence = '';
      cur.push(line);
      continue;
    }
    if (!fence && !line.trim()) {
      flush();
      continue;
    }
    cur.push(line);
  }
  flush();
  const limit: number = Math.max(1, keep);
  if (blocks.length <= limit) return { blocks, earlier: [], recent: blocks };
  return {
    blocks,
    earlier: blocks.slice(0, blocks.length - limit),
    recent: blocks.slice(blocks.length - limit),
  };
}

/** 在做 / 等你 在前，其余按最近 */
type NumberOrd = { number: number | null; key: string };
type Ord = NumberOrd & { updated_at: number };
const tie = (a: NumberOrd, b: NumberOrd): number => (b.number ?? 0) - (a.number ?? 0) || a.key.localeCompare(b.key);
/** 侧栏稳定排序。等你：问得最早的在前（不会随同步抖）；在做：编号大的在前（在做的话题每次同步 updated_at 都变，不能拿它排）；其余：最近活动在前，同秒按编号、再按 key */
export const byAsked = (a: Ord, b: Ord): number => a.updated_at - b.updated_at || tie(a, b);
export const byNumberDesc = (a: NumberOrd, b: NumberOrd): number => tie(a, b);
export const byRecent = (a: Ord, b: Ord): number => b.updated_at - a.updated_at || tie(a, b);
/** 排专项与群聊先后用的“稳定最近活动”：在跑、排队与可能卡住的话题不算，避免每次工具步骤心跳刷新 updated_at 带动整块来回换位 */
export const steadyAt = (t: SnapshotTopic): number => {
  if (t.view && (t.view.group === 'running' || t.view.tone === 'stuck')) return 0;
  const k: ToneKey = toneOf(t);
  return k === 'running' || k === 'stuck' || k === 'queued' ? 0 : t.updated_at;
};

/** 上下文窗口：limit 为 0 或缺失时没有窗口，不能算百分比 */
export const ctxLimitOk = (c: { limit: number } | null | undefined): boolean => !!c && Number.isFinite(c.limit) && c.limit > 0;
export const byUpdated = (a: { updated_at: number }, b: { updated_at: number }): number => b.updated_at - a.updated_at;

export function topicHref(t: { key: string; project_key: string | null; kind?: string }): string {
  if (t.kind === 'butler') return '/butler';
  return `/topics/${encodeURIComponent(t.key)}`;
}

/** 搜索词是不是一个 T 号（T514、t 514）：是就给出编号 */
export function topicNumberOf(q: string): number | null {
  const m: RegExpMatchArray | null = /^\s*[tT]\s*(\d{1,6})\s*$/u.exec(q);
  return m ? Number(m[1]) : null;
}

/** 以前只记在这台浏览器上的「先放着」（covey.later，一列轮次 key）。T647 P1-C3 起并成会告诉 Covey 的「不管了」，
 * 这份不再读：打开页面时删掉，免得旧缓存悄悄把话题从要你处理里藏起来 */
const LEGACY_KEYS: readonly string[] = ['covey.later'];
export function dropLegacy(storage: Pick<Storage, 'getItem' | 'removeItem'> | null | undefined): string[] {
  const gone: string[] = [];
  if (!storage) return gone;
  for (const k of LEGACY_KEYS) {
    try {
      if (storage.getItem(k) !== null) {
        storage.removeItem(k);
        gone.push(k);
      }
    } catch {
      /* 隐私模式：读写都可能抛 */
    }
  }
  return gone;
}

/** 开着看板（Covey 推话题的 board，v6）：只有这时「不管了」才有用（Covey 把话题从看板拿掉，要你处理跟着少一件） */
export const boardOn = (topics: readonly { board?: string }[]): boolean => topics.some((t: { board?: string }) => typeof t.board === 'string');

const prefCaches = new WeakMap<Storage, Map<string, string | null>>();
let prefStorageBound = false;

function prefMapFor(storage: Storage): Map<string, string | null> {
  let cache: Map<string, string | null> | undefined = prefCaches.get(storage);
  if (!cache) {
    cache = new Map<string, string | null>();
    prefCaches.set(storage, cache);
  }
  if (!prefStorageBound && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    prefStorageBound = true;
    window.addEventListener('storage', (e: StorageEvent) => {
      try {
        const cur: Storage | undefined = window.localStorage;
        if (!cur) return;
        const m: Map<string, string | null> | undefined = prefCaches.get(cur);
        if (!m) return;
        if (e.key === null) m.clear();
        else if (e.key.startsWith('covey.')) m.set(e.key, e.newValue);
      } catch {
        /* 隐私模式 */
      }
    });
  }
  return cache;
}

/** 本地偏好（按 Storage 实例建内存缓存，避免列表与分组渲染重复同步读 localStorage） */
export function pref(name: string, fallback: string): string {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return fallback;
    const storage: Storage = window.localStorage;
    const k = `covey.${name}`;
    const cache: Map<string, string | null> = prefMapFor(storage);
    if (cache.has(k)) return cache.get(k) ?? fallback;
    const raw: string | null = storage.getItem(k);
    cache.set(k, raw);
    return raw ?? fallback;
  } catch {
    return fallback;
  }
}
export function setPref(name: string, v: string): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    const storage: Storage = window.localStorage;
    const k = `covey.${name}`;
    prefMapFor(storage).set(k, v);
    storage.setItem(k, v);
  } catch {
    /* 隐私模式 */
  }
}
