// 用量页和看板「本周用量」的数（Covey 数据约定 v26+ 的 usage.history）：取哪几天、合计、坐标刻度、日期与费用的写法。
// 只放纯函数（node --test scripts/usage.test.mjs 直接测），画在 UsageBars.tsx、UsagePage.tsx、Board.tsx。
import type { UsageBreakdownRow, UsageDay, UsageFigures, UsageResponse, UsageSliceCell, UsageSpan } from '@shared/api.interface';

/** 用量页能选的几段：今天（1 天）及最近 7、30、90 天（含今天） */
export const RANGES: readonly number[] = [1, 7, 30, 90];

export type UsageMetric = 'tokens' | 'cost' | 'tasks';
export type UsageDimension = 'model' | 'provider' | 'harness';

/** 堆叠柱状图与排行明细共用的辨识色（品牌靛蓝为首，低饱和易区分，第 6 项给「其他」） */
export const STACK_PALETTE: readonly string[] = [
  '#7C83FF',
  '#4EA8DE',
  '#3DD68C',
  '#F5A524',
  '#E879A0',
  '#6B7280',
];

export const TOP_STACK = 5;

export interface StackedLegendItem {
  key: string;
  title: string;
  color: string;
}

const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

/** 时间范围按钮文案 */
export const rangeLabel = (days: number): string => (days === 1 ? '今天' : `${days} 天`);

/** 2026-11-21 是星期几（0 是周日）；按日期本身算，和浏览器在哪个时区无关 */
export function weekdayOf(date: string): number {
  return new Date(`${date}T00:00:00Z`).getUTCDay();
}
export const weekWord = (date: string): string => WEEK[weekdayOf(date)] ?? '';
/** 11-21 */
export const mmdd = (date: string): string => date.slice(5);
/** 11-21 周五 */
export const dayWords = (date: string): string => `${mmdd(date)} ${weekWord(date)}`;

/** 最近 n 天（旧的在前，今天最后）；Covey 说了记录从哪天开始，那之前的天不算（不是 0，是还没有记录） */
export function shownDays(u: UsageResponse, n: number): UsageDay[] {
  const last: UsageDay[] = u.days.slice(-n);
  const first: string | null = u.first;
  return first ? last.filter((d: UsageDay) => d.date >= first) : last;
}

/** 几天的数加起来（话题数不能这样加，留给 spanOf 用 Covey 的） */
export function sumDays(days: UsageDay[]): UsageFigures {
  const z: UsageFigures = { tasks: 0, topics: 0, tokens: 0, input: 0, cache: 0, output: 0, untracked: 0 };
  for (const d of days) {
    z.tasks += d.tasks;
    z.topics += d.topics;
    z.tokens += d.tokens;
    z.input += d.input;
    z.cache += d.cache;
    z.output += d.output;
    z.untracked += d.untracked;
  }
  return z;
}

/** 最近 n 天的合计：Covey 算好的那段（话题去重、各模型/渠道/Harness）；没有就把每天加起来 */
export function spanOf(u: UsageResponse, n: number): UsageSpan & { exact: boolean } {
  const s: UsageSpan | undefined = u.spans.find((x: UsageSpan) => x.days === n);
  if (s) return { ...s, exact: true };
  const days: UsageDay[] = u.days.slice(-n);
  const base: UsageFigures = sumDays(days);
  const hasCost: boolean = days.some((d: UsageDay) => typeof d.cost_usd === 'number');
  return {
    ...base,
    days: n,
    since: days[0]?.date ?? '',
    harnesses: [],
    exact: false,
    ...(hasCost
      ? {
          cost_usd: days.reduce((acc: number, d: UsageDay) => acc + (d.cost_usd ?? 0), 0),
          unpriced: days.reduce((acc: number, d: UsageDay) => acc + (d.unpriced ?? 0), 0),
          cache_write: days.reduce((acc: number, d: UsageDay) => acc + (d.cache_write ?? 0), 0),
          stopped: days.reduce((acc: number, d: UsageDay) => acc + (d.stopped ?? 0), 0),
          retried_ok: days.reduce((acc: number, d: UsageDay) => acc + (d.retried_ok ?? 0), 0),
        }
      : {}),
  };
}

/** 缓存命中占输入的百分比；没有输入是 null */
export const cachePct = (f: Pick<UsageFigures, 'input' | 'cache'>): number | null =>
  f.input > 0 ? Math.round((f.cache / f.input) * 100) : null;

/** 未缓存输入（总输入扣除缓存读取与缓存写入） */
export function uncachedInput(f: { input: number; cache: number; cache_write?: number }): number {
  const read: number = Math.min(Math.max(0, f.cache), Math.max(0, f.input));
  const write: number = Math.min(Math.max(0, f.cache_write ?? 0), Math.max(0, f.input - read));
  return Math.max(0, f.input - read - write);
}

/** 表格和浮窗里的 token：比首屏大字多一位，好比较（2.63B、327M、12.4M、8.2K） */
export function tokText(n: number): string {
  if (!n) return '0';
  const unit = (v: number, u: string): string => `${v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2)}${u}`;
  if (n >= 1e9) return unit(n / 1e9, 'B');
  if (n >= 1e6) return unit(n / 1e6, 'M');
  if (n >= 1e4) return `${Math.round(n / 1e3)}K`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(Math.round(n));
}

/** 美元金额格式化（如 $16,414、$142.80、≈$3,854+、<$0.01） */
export function costText(usd: number, approx = false, unpriced = 0): string {
  const prefix: string = approx ? '≈$' : '$';
  const suffix: string = unpriced > 0 ? '+' : '';
  if (!(usd > 0)) {
    return unpriced > 0 ? '未设单价' : '$0';
  }
  if (usd < 0.01) {
    return `<$0.01${suffix}`;
  }
  if (usd >= 100) {
    return `${prefix}${Math.round(usd).toLocaleString('en-US')}${suffix}`;
  }
  return `${prefix}${usd.toFixed(2)}${suffix}`;
}

/** 纵轴刻度：0 起，步长取 1、2、2.5、5 × 10 的幂，最多 count 格，最上一格不低于 max */
export function niceTicks(max: number, count = 3): number[] {
  if (!(max > 0)) return [0];
  const raw: number = max / count;
  const pow: number = 10 ** Math.floor(Math.log10(raw));
  const step: number = [1, 2, 2.5, 5, 10].map((m: number) => m * pow).find((s: number) => s >= raw) ?? 10 * pow;
  const ticks: number[] = [];
  for (let v = 0; v < max + step * 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  if (ticks[ticks.length - 1] < max) ticks.push(Number((ticks[ticks.length - 1] + step).toPrecision(12)));
  return ticks;
}

/** 刻度上的字：Token 是 0、500M、1B；费用是 $0、$500、$1.5K；任务是 0、50、1.2K */
export function axisText(v: number, metric: UsageMetric = 'tokens'): string {
  const strip = (x: number): string => String(Number(x.toFixed(2)));
  if (metric === 'cost') {
    if (!v) return '$0';
    if (v >= 1e6) return `$${strip(v / 1e6)}M`;
    if (v >= 1e3) return `$${strip(v / 1e3)}K`;
    return `$${strip(v)}`;
  }
  if (!v) return '0';
  if (v >= 1e9) return `${strip(v / 1e9)}B`;
  if (v >= 1e6) return `${strip(v / 1e6)}M`;
  if (v >= 1e3) return `${strip(v / 1e3)}K`;
  return strip(v);
}

/** 一天的某个指标值 */
export function dayMetricValue(d: UsageDay, metric: UsageMetric): number {
  if (metric === 'cost') return d.cost_usd ?? 0;
  if (metric === 'tasks') return d.tasks;
  return d.tokens;
}

/** 一个分摊格子的某个指标值 */
export function cellMetricValue(c: UsageSliceCell | undefined, metric: UsageMetric): number {
  if (!c) return 0;
  if (metric === 'cost') return c.cost_usd;
  if (metric === 'tasks') return c.tasks;
  return c.tokens;
}

/** 一个排行行的某个指标值 */
export function rowMetricValue(r: UsageBreakdownRow, metric: UsageMetric): number {
  if (metric === 'cost') return r.cost_usd;
  if (metric === 'tasks') return r.tasks;
  return r.tokens;
}

/** 按指定渠道过滤每日数据（选全部渠道时原样返回；选单渠道时同步提取该渠道下的模型堆叠分布） */
export function filterDaysByProvider(days: UsageDay[], providerKey: string): UsageDay[] {
  if (!providerKey || providerKey === 'all') return days;
  return days.map((d: UsageDay): UsageDay => {
    const cell: UsageSliceCell | undefined = d.by_provider?.[providerKey];
    const pm: Record<string, UsageSliceCell> | undefined = d.by_provider_model?.[providerKey];
    return {
      ...d,
      tasks: cell?.tasks ?? 0,
      tokens: cell?.tokens ?? 0,
      cost_usd: cell?.cost_usd ?? 0,
      by_model: pm ?? {},
      by_provider: cell ? { [providerKey]: cell } : {},
    };
  });
}

/** 取某一天在指定维度下的分项字典 */
export function dayDimensionMap(d: UsageDay, dimension: UsageDimension): Record<string, UsageSliceCell> | undefined {
  if (dimension === 'model') return d.by_model;
  if (dimension === 'provider') return d.by_provider;
  return d.by_harness;
}

/** 为排行前 TOP_STACK 项生成图例与配色（其余归为「其他」） */
export function buildStackLegend(rows: UsageBreakdownRow[], dimension: UsageDimension): StackedLegendItem[] {
  const active: UsageBreakdownRow[] = rows.filter((r: UsageBreakdownRow) => r.tasks > 0 || r.tokens > 0 || r.cost_usd > 0);
  const top: UsageBreakdownRow[] = active.slice(0, TOP_STACK);
  const legend: StackedLegendItem[] = top.map((r: UsageBreakdownRow, idx: number) => ({
    key: dimension === 'harness' ? r.title : r.key,
    title: r.title,
    color: STACK_PALETTE[idx % (STACK_PALETTE.length - 1)],
  }));
  if (active.length > TOP_STACK) {
    legend.push({
      key: '__other__',
      title: '其他',
      color: STACK_PALETTE[STACK_PALETTE.length - 1],
    });
  }
  return legend;
}

/** 排行第 idx 行的圆点颜色（前 TOP_STACK 名对应堆叠色，其余用中性色） */
export const rankDotColor = (idx: number): string =>
  idx < TOP_STACK ? STACK_PALETTE[idx] : STACK_PALETTE[STACK_PALETTE.length - 1];

/** 横轴哪几天写日期：7 天以内每天都写；更长的只写周一，排不下就隔几个周一写一个 */
export function xTicks(days: UsageDay[], maxLabels: number): number[] {
  if (days.length <= 7) return days.map((_: UsageDay, i: number) => i);
  const mondays: number[] = days.flatMap((d: UsageDay, i: number) => (weekdayOf(d.date) === 1 ? [i] : []));
  const every: number = Math.max(1, Math.ceil(mondays.length / Math.max(1, maxLabels)));
  return mondays.filter((_: number, k: number) => k % every === 0);
}

/** 用量页的日均：合计除以画出来的天数（今天没过完也算一天） */
export const perDay = (value: number, days: number): number => (days > 0 ? value / days : 0);
