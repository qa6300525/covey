import type { Lane, Plan, ReportModel, Round } from './reportData';
import { dayKey, hhmm, mmdd, shortWhen } from './format';
import { isManualStoppedTurn, isRunningTurn, isWaitingTurn, selectTopicView } from './topicSelectors';
import type { ToneKey } from './look.gen';

/** 报告页三块要显示什么，从 buildReport 的结果再算一层（纯函数）：时间轴的窗口、分组和合并的段，预计 vs 实际的结论，token 的结论 */

/** 简报里「复盘 · 时间轴」那一块的锚点（旧的 /report 链接跳回简报时滚到这里）：放在这个纯数据模块里，专项页不为一个常量载入整个时间轴 */
export const TIMELINE_ID = 'bo-timeline';

/** 连着的两轮隔不到这么久算同一段 */
const MERGE_GAP = 180;
/** 时间轴上“做完”默认只显示最近几个 */
export const DONE_SHOWN = 6;
/** 等你超过这么久才在横线上写字 */
export const WAIT_LABEL = 3600;
/** 明显超出（或提前）：差 10 分钟以上且 20% 以上 */
const OVER_SEC = 600;
const OVER_PCT = 0.2;
/** 预计 vs 实际用时默认展示前几条（与 token 用量排行 FIRST = 6 一致） */
export const PLAN_PREVIEW = 6;
/** 预计用时口径说明：对应 core/progress.py 的 estimate 条件 */
export const PLAN_EXPLAIN = '按任务跑满 1 分钟且完成前几步后的推进节奏自动推算，未列步骤或极短轮次无预估';

export interface Seg {
  s: number;
  e: number;
  /** 合进来几轮 */
  k: number;
  live: boolean;
  failed: boolean;
}

export interface Window {
  key: string;
  label: string;
  w0: number;
  w1: number;
}

const DAY = 86400;

function dayStart(v: number): number {
  const d = new Date(v * 1000);
  d.setHours(0, 0, 0, 0);
  return d.getTime() / 1000;
}

/** 可选的时间段：最近 24 小时、全部，跨了几天时每天一个 */
/** 时间轴刻度上的字：都在今天只写钟点；跨天时第一个刻度和换了一天的刻度带月-日（12-03 06:00）；一格一天的只写月-日 */
export function tickLabels(ticks: number[], now: number): string[] {
  if (ticks.every((v: number) => dayKey(v) === dayKey(now))) return ticks.map(hhmm);
  if (ticks.length > 1 && ticks[1] - ticks[0] >= DAY) return ticks.map(mmdd);
  return ticks.map((v: number, i: number) => (i === 0 || dayKey(v) !== dayKey(ticks[i - 1]) ? `${mmdd(v)} ${hhmm(v)}` : hhmm(v)));
}

export function windows(t0: number, now: number): Window[] {
  const out: Window[] = [{ key: '24h', label: '最近 24 小时', w0: Math.max(t0, now - DAY), w1: now }];
  if (now - t0 > DAY) {
    const hours: number = Math.round((now - t0) / 3600);
    out.push({ key: 'all', label: `全部 ${hours} 小时`, w0: t0, w1: now });
  }
  const days: number[] = [];
  for (let d = dayStart(t0); d <= now; d += DAY) days.push(d);
  if (days.length > 1) {
    for (const d of days) {
      const date = new Date(d * 1000);
      out.push({ key: `d${d}`, label: `${date.getMonth() + 1}/${date.getDate()}`, w0: Math.max(d, t0), w1: Math.min(d + DAY, now) });
    }
  }
  return out;
}

/** 一个话题的轮次合成段：隔不到 MERGE_GAP 的连着几轮算一段；没做成的单独一段 */
export function segments(rounds: Round[]): Seg[] {
  const out: Seg[] = [];
  for (const r of [...rounds].sort((a, b) => a.s - b.s)) {
    const last: Seg | undefined = out[out.length - 1];
    if (last && r.s - last.e < MERGE_GAP && !r.failed && !last.failed) {
      last.e = Math.max(last.e, r.e);
      last.k += 1;
      last.live = last.live || r.live || r.hold;
    } else {
      out.push({ s: r.s, e: r.e, k: 1, live: r.live || r.hold, failed: r.failed });
    }
  }
  return out;
}

const overlaps = (s: number, e: number, w0: number, w1: number): boolean => e >= w0 && s <= w1;

const laneTone = (l: Lane): ToneKey => l.tone ?? selectTopicView({ state: l.state }).tone;
/** 话题现在在做（含排队）还是等你，这类排最上 */
const isLive = (l: Lane): boolean => {
  const tn: ToneKey = laneTone(l);
  return tn === 'running' || tn === 'queued' || tn === 'stuck' || tn === 'waiting' || l.rounds.some((r: Round) => r.live || r.hold);
};
/** 停止组或未跑过：一轮都没有、用户手动停止（cancelled），或全部轮次都未正常完成（失败/手动停止） */
const isIdle = (l: Lane): boolean => (
  !l.rounds.length
  || laneTone(l) === 'cancelled'
  || l.rounds.every((r: Round) => r.failed || Boolean(r.stopped) || isManualStoppedTurn(r.turn?.status))
);
export const lastAt = (l: Lane): number => Math.max(0, ...l.rounds.map((r: Round) => r.e));

interface TimelineGroups {
  live: Lane[];
  done: Lane[];
  /** 做完的、这段时间没动静的 */
  older: Lane[];
  idle: Lane[];
}

/** 一打开看哪一段（T971）：最近 24 小时里有话题在做或动过就看它；全在更早做完、没跑过的（闲了一天以上的专项）就看全部，
 * 不让人一打开先看一片空的时间轴 */
export function defaultWindow(lanes: Lane[], opts: Window[]): string {
  const day: Window | undefined = opts.find((o: Window) => o.key === '24h');
  if (!day) return opts[0]?.key ?? '24h';
  const g: TimelineGroups = groupLanes(lanes, day);
  return g.live.length || g.done.length || !opts.some((o: Window) => o.key === 'all') ? '24h' : 'all';
}

/** 时间轴的分组：负责人不在里面；在做（含等你）的总在，做完的按最近动静排，窗口里没动静的归“更早做完” */
export function groupLanes(lanes: Lane[], w: Window): TimelineGroups {
  const out: TimelineGroups = { live: [], done: [], older: [], idle: [] };
  for (const l of lanes) {
    if (l.lead) continue;
    if (isIdle(l) && !isLive(l)) out.idle.push(l);
    else if (isLive(l)) out.live.push(l);
    else if (l.rounds.some((r: Round) => overlaps(r.s, r.e, w.w0, w.w1)) || l.waits.some((x) => overlaps(x.s, x.e, w.w0, w.w1))) out.done.push(l);
    else out.older.push(l);
  }
  const recent = (a: Lane, b: Lane): number => lastAt(b) - lastAt(a);
  out.live.sort(recent);
  out.done.sort(recent);
  out.older.sort(recent);
  return out;
}

/** 时间轴底部三组折叠行文案：自然日常中文且遵循名词表（状态词用“做完”“已停止”）。
 *  - done：当前时段内默认露出之后剩余的做完话题，展开态切为“收起其余 N 个”指向其上方展开的行；
 *  - older：当前时段之外做完的话题，延伸至今的窗口称“更早做完的话题”，单日窗口称“其他时段做完的话题”；
 *  - idle：已停止、停住没跑成或尚未跑过的话题。 */
export type TimelineFoldKind = 'done' | 'older' | 'idle';

export interface TimelineFoldLabel {
  title: string;
  countText: string;
}

export function timelineFoldLabel(kind: TimelineFoldKind, count: number, windowKey: string, open = false): TimelineFoldLabel {
  if (kind === 'done') {
    return open
      ? { title: `收起其余 ${count} 个`, countText: '' }
      : { title: '其余做完的话题', countText: `${count} 个` };
  }
  if (kind === 'older') {
    return { title: windowKey.startsWith('d') ? '其他时段做完的话题' : '更早做完的话题', countText: `${count} 个` };
  }
  return { title: '已停止或未运行', countText: `${count} 个` };
}

export interface Overrun {
  plan: Plan;
  lane: Lane;
  d: number;
  pct: number;
  over: boolean;
  under: boolean;
  /** 超得最多的那一轮 */
  worst: Round | null;
  /** 那一轮回答的第一句 */
  why: string;
}

/** 回答开头的第一句：到第一个句号、问号、叹号或换行，去掉 Markdown 记号，最多 60 字 */
export function firstSentence(text: string | null | undefined): string {
  const plain: string = (text ?? '').replace(/[#*`>|]/g, '').replace(/\s+/g, ' ').trim();
  const m: RegExpMatchArray | null = plain.match(/^(.+?[。！？!?])/);
  const one: string = (m ? m[1] : plain.split(/\n/)[0]).trim();
  return one.length > 60 ? `${one.slice(0, 59)}…` : one;
}

export interface PlanSummary {
  rows: Overrun[];
  over: Overrun[];
  under: Overrun[];
  within: Overrun[];
  /** 已结束轮次均未估出来的话题 */
  never: Lane[];
  /** 仅有未结束（在跑 / 等你）轮次或当前轮带预估尚未结束、暂不纳入对比的话题 */
  inProgress: Lane[];
  overSec: number;
  underSec: number;
}

const isPendingRound = (r: Round): boolean => r.live || r.hold || isRunningTurn(r.turn) || isWaitingTurn(r.turn.status);

const isComparableFinishedRound = (r: Round): boolean => !r.stopped && !isManualStoppedTurn(r.turn.status) && !isPendingRound(r);

export function planSummary(model: ReportModel): PlanSummary {
  const byKey = new Map<string, Lane>(model.lanes.map((l: Lane) => [l.key, l]));
  const rows: Overrun[] = [];
  for (const p of model.plans) {
    const lane: Lane | undefined = byKey.get(p.key);
    if (!lane || p.plan <= 0) continue;
    const d: number = p.act - p.plan;
    const pct: number = d / p.plan;
    const est: Round[] = lane.rounds.filter((r: Round) => (r.turn.estimate_seconds ?? 0) > 0 && isComparableFinishedRound(r));
    if (!est.length) continue;
    const worst: Round | null = est.reduce<Round | null>((a, r) => (!a || r.seconds - (r.turn.estimate_seconds ?? 0) > a.seconds - (a.turn.estimate_seconds ?? 0) ? r : a), null);
    rows.push({ plan: p, lane, d, pct, over: d > OVER_SEC && pct > OVER_PCT, under: -d > OVER_SEC && -pct > OVER_PCT, worst, why: firstSentence(worst?.turn.head) });
  }
  const over: Overrun[] = rows.filter((r) => r.over).sort((a, b) => b.d - a.d);
  const under: Overrun[] = rows.filter((r) => r.under).sort((a, b) => a.d - b.d);
  const within: Overrun[] = rows.filter((r) => !r.over && !r.under);
  const estimated = new Set<string>(rows.map((r) => r.lane.key));
  const never: Lane[] = [];
  const inProgress: Lane[] = [];
  for (const l of model.lanes) {
    if (l.lead || !l.rounds.length || isIdle(l) || estimated.has(l.key)) continue;
    const hasPending: boolean = l.rounds.some(isPendingRound);
    const hasFinished: boolean = l.rounds.some(isComparableFinishedRound);
    const hasPendingEst: boolean = l.rounds.some((r: Round) => isPendingRound(r) && (r.turn.estimate_seconds ?? 0) > 0);
    if (hasPending && (!hasFinished || hasPendingEst)) inProgress.push(l);
    else if (hasFinished) never.push(l);
  }
  const byLabel = (a: Lane, b: Lane): number => a.label.localeCompare(b.label, 'zh', { numeric: true });
  never.sort(byLabel);
  inProgress.sort(byLabel);
  return {
    rows,
    over,
    under,
    within,
    never,
    inProgress,
    overSec: over.reduce((s: number, r) => s + r.d, 0),
    underSec: under.reduce((s: number, r) => s - r.d, 0),
  };
}

export type PlanFilter = 'over' | 'all' | 'under';

export interface PlanFilterTab {
  key: PlanFilter;
  label: string;
  count: number;
}

export interface PlanListView {
  filters: PlanFilterTab[];
  activeFilter: PlanFilter;
  rows: Overrun[];
  shown: Overrun[];
  restCount: number;
  scale: number;
  foldTitle: string;
}

/** 预计 vs 实际列表的时长格式（统一分钟单位，方便直接核对差值） */
export function planMins(sec: number): string {
  return `${Math.max(0, Math.round(sec / 60))} 分`;
}

/** 预计 vs 实际右侧差值文本（如 +219 分 / -8 分 / 0 分） */
export function planDeltaText(diffSec: number): string {
  const m: number = Math.round(diffSec / 60);
  if (m > 0) return `+${m} 分`;
  if (m < 0) return `-${Math.abs(m)} 分`;
  return '0 分';
}

/** 预计 vs 实际用时单一通纸排行视图：默认展示超出最多的前 PLAN_PREVIEW 条，超出与提前并存时提供「超出 / 全部 / 提前」切换 */
export function selectPlanList(
  sum: PlanSummary,
  opts: { filter?: PlanFilter; expanded?: boolean; preview?: number } = {},
): PlanListView {
  const filters: PlanFilterTab[] = [];
  if (sum.over.length > 0 && sum.under.length > 0) {
    filters.push(
      { key: 'over', label: '超出', count: sum.over.length },
      { key: 'all', label: '全部', count: sum.rows.length },
      { key: 'under', label: '提前', count: sum.under.length },
    );
  } else if (sum.over.length > 0 && sum.within.length > 0) {
    filters.push(
      { key: 'over', label: '超出', count: sum.over.length },
      { key: 'all', label: '全部', count: sum.rows.length },
    );
  } else if (sum.under.length > 0 && sum.within.length > 0) {
    filters.push(
      { key: 'all', label: '全部', count: sum.rows.length },
      { key: 'under', label: '提前', count: sum.under.length },
    );
  }

  const defaultFilter: PlanFilter = sum.over.length > 0 && filters.some((f: PlanFilterTab) => f.key === 'over')
    ? 'over'
    : 'all';
  const activeFilter: PlanFilter = opts.filter && (!filters.length || filters.some((f: PlanFilterTab) => f.key === opts.filter))
    ? opts.filter
    : defaultFilter;

  const rows: Overrun[] = activeFilter === 'over'
    ? sum.over
    : activeFilter === 'under'
      ? sum.under
      : [...sum.rows].sort((a: Overrun, b: Overrun) => b.d - a.d || b.plan.act - a.plan.act);

  const preview: number = Math.max(1, opts.preview ?? PLAN_PREVIEW);
  const restCount: number = Math.max(0, rows.length - preview);
  const shown: Overrun[] = opts.expanded ? rows : rows.slice(0, preview);
  const scale: number = Math.max(1, ...rows.map((r: Overrun) => Math.max(r.plan.plan, r.plan.act)));
  const foldTitle: string = activeFilter === 'over'
    ? '其余超出预计的话题'
    : activeFilter === 'under'
      ? '其余提前的话题'
      : '其余话题';

  return { filters, activeFilter, rows, shown, restCount, scale, foldTitle };
}

/* ---- 手机上的时间轴（手机端重构第 3 批）：时间范围不再是一天一项的长条，完成勾按时刻聚在一起，点一行看那一处的时间 ---- */

/** 手机的时间范围：「今天」「7 天」「全部」三个常用的（专项跨的时间不够长的不重复列），其余每一天收进「日期」面板 */
export interface PhoneWindows {
  quick: Window[];
  days: Window[];
}
export function phoneWindows(t0: number, now: number): PhoneWindows {
  const today: number = dayStart(now);
  const quick: Window[] = [{ key: 'today', label: '今天', w0: Math.max(t0, today), w1: now }];
  if (t0 < today) quick.push({ key: '7d', label: '7 天', w0: Math.max(t0, now - 7 * DAY), w1: now });
  if (t0 < now - 7 * DAY) quick.push({ key: 'all', label: '全部', w0: t0, w1: now });
  // 日期面板：最近的一天在最上面（今天已经是快捷项，不再列）
  const days: Window[] = windows(t0, now).filter((o: Window) => o.key.startsWith('d') && o.w0 < today).reverse();
  return { quick, days };
}

/** 手机一打开看哪一段：今天有话题在做或动过看今天；没有就看 7 天；7 天里也没有就看全部（同 defaultWindow 的意思：不一打开先看一片空的） */
export function phoneDefault(lanes: Lane[], o: PhoneWindows): string {
  for (const w of o.quick) {
    const g: TimelineGroups = groupLanes(lanes, w);
    if (g.live.length || g.done.length) return w.key;
  }
  return o.quick[o.quick.length - 1].key;
}

/** 一组做完的话题的勾按时刻聚在一起：离上一个勾不到 MARK_GAP（轨道宽的百分比，手机上约 36px，够放下一个「✓×N」）的并进上一个，
 *  合成一个勾（带 ×N），位置按这一堆里最晚做完的那个；在窗口外的不画。这样手机上两个勾、两个角标不会叠在一起 */
export interface DoneMark {
  /** 勾的位置（0–100） */
  pct: number;
  at: number;
  lanes: Lane[];
}
const MARK_GAP = 12;
export function doneMarks(lanes: Lane[], w: Window): DoneMark[] {
  const span: number = Math.max(w.w1 - w.w0, 60);
  const done: { l: Lane; at: number }[] = lanes
    .filter((l: Lane) => l.rounds.length && selectTopicView({ tone: l.tone, state: l.state }).finished)
    .map((l: Lane) => ({ l, at: lastAt(l) }))
    .filter((x) => x.at >= w.w0 && x.at <= w.w1)
    .sort((a, b) => a.at - b.at);
  const out: DoneMark[] = [];
  for (const { l, at } of done) {
    const pct: number = Math.min(100, Math.max(0, ((at - w.w0) / span) * 100));
    const last: DoneMark | undefined = out[out.length - 1];
    if (last && pct - last.pct < MARK_GAP) {
      last.lanes.push(l);
      Object.assign(last, { at, pct });
    } else out.push({ pct, at, lanes: [l] });
  }
  return out;
}

/** 手机点时间轴的一行，弹出来的那张小卡写什么：离点的位置最近的一处（一段轮次、等你的一段、做完、预计做完），写清起止时刻。
 *  pct 是点在轨道上的位置（0–100）；这一行在窗口里什么都没有时说一句 */
export function laneTip(l: Lane, w: Window, pct: number, now: number): string {
  const span: number = Math.max(w.w1 - w.w0, 60);
  const at: number = w.w0 + (Math.min(100, Math.max(0, pct)) / 100) * span;
  const when = (v: number): string => shortWhen(v, now);
  const until = (s: number, e: number): string => (dayKey(s) === dayKey(e) ? hhmm(e) : when(e));
  const name: string = l.lead ? '负责人' : l.label;
  const near: { d: number; text: string }[] = [];
  const dist = (s: number, e: number): number => (at < s ? s - at : at > e ? at - e : 0);
  // 一样近时先说做完、预计做完（点在那个勾上就是想看它），再说等你、轮次
  const done: number | null = !l.lead && l.rounds.length && selectTopicView({ tone: l.tone, state: l.state }).finished ? lastAt(l) : null;
  if (done && done >= w.w0 && done <= w.w1) near.push({ d: Math.abs(at - done), text: `${name} · ${when(done)} 做完` });
  if (l.due && l.due <= w.w1 + 3600) near.push({ d: Math.abs(at - Math.min(l.due, w.w1)), text: `${name} · 预计 ${when(l.due)} 做完` });
  for (const x of l.waits) {
    if (x.e < w.w0 || x.s > w.w1) continue;
    near.push({ d: dist(x.s, x.e), text: `${name} · ${x.open ? '还在等你' : '等过你'} ${waitWords(x.e - x.s)}（${when(x.s)} 起）` });
  }
  for (const g of segments(l.rounds)) {
    if (g.e < w.w0 || g.s > w.w1) continue;
    near.push({ d: dist(g.s, g.e), text: `${name} · ${g.k} 轮 · ${when(g.s)}–${g.live ? '现在' : until(g.s, g.e)}${g.failed ? ' · 停住了' : ''}` });
  }
  if (!near.length) return `${name} · 这段时间没有动静`;
  return near.reduce((a, b) => (b.d < a.d ? b : a)).text;
}

/** 等了多久：时间轴小卡里用，到分钟（“2 小时 5 分”） */
function waitWords(sec: number): string {
  const m: number = Math.max(1, Math.round(sec / 60));
  const h: number = Math.floor(m / 60);
  return h ? `${h} 小时${m % 60 ? ` ${m % 60} 分` : ''}` : `${m} 分`;
}
