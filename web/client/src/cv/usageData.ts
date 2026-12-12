// 用量页和看板「本周用量」的数（Covey 数据约定 v26 的 usage.history）：取哪几天、合计、坐标刻度、日期的写法。
// 只放纯函数（node --test scripts/usage.test.mjs 直接测），画在 UsageBars.tsx、UsagePage.tsx、Board.tsx。
import type { UsageDay, UsageFigures, UsageResponse, UsageSpan } from '@shared/api.interface';

const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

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

/** 最近 n 天的合计：Covey 算好的那段（话题去重、各 Harness）；没有就把每天加起来，话题数和 Harness 不给 */
export function spanOf(u: UsageResponse, n: number): UsageSpan & { exact: boolean } {
  const s: UsageSpan | undefined = u.spans.find((x: UsageSpan) => x.days === n);
  if (s) return { ...s, exact: true };
  const days: UsageDay[] = u.days.slice(-n);
  return { ...sumDays(days), days: n, since: days[0]?.date ?? '', harnesses: [], exact: false };
}

/** 缓存命中占输入的百分比；没有输入是 null */
export const cachePct = (f: Pick<UsageFigures, 'input' | 'cache'>): number | null => (f.input > 0 ? Math.round((f.cache / f.input) * 100) : null);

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

/** 纵轴刻度：0 起，步长取 1、2、2.5、5 × 10 的幂，最多 count 格，最上一格不低于 max；whole（话题数、任务数）只取整数步长 */
export function niceTicks(max: number, count = 3, whole = false): number[] {
  if (!(max > 0)) return [0];
  const raw: number = max / count;
  const pow: number = whole ? Math.max(1, 10 ** Math.floor(Math.log10(raw))) : 10 ** Math.floor(Math.log10(raw));
  const steps: number[] = whole ? [1, 2, 5, 10] : [1, 2, 2.5, 5, 10];
  const step: number = steps.map((m: number) => m * pow).find((s: number) => s >= raw) ?? 10 * pow;
  const ticks: number[] = [];
  for (let v = 0; v < max + step * 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  if (ticks[ticks.length - 1] < max) ticks.push(Number((ticks[ticks.length - 1] + step).toPrecision(12)));
  return ticks;
}

/** 刻度上的字：0、500M、1B、2.5B */
export function axisText(v: number): string {
  if (!v) return '0';
  const strip = (x: number): string => String(Number(x.toFixed(2)));
  if (v >= 1e9) return `${strip(v / 1e9)}B`;
  if (v >= 1e6) return `${strip(v / 1e6)}M`;
  if (v >= 1e3) return `${strip(v / 1e3)}K`;
  return strip(v);
}

/** 横轴哪几天写日期：7 天以内每天都写；更长的只写周一，排不下就隔几个周一写一个 */
export function xTicks(days: UsageDay[], maxLabels: number): number[] {
  if (days.length <= 7) return days.map((_: UsageDay, i: number) => i);
  const mondays: number[] = days.flatMap((d: UsageDay, i: number) => (weekdayOf(d.date) === 1 ? [i] : []));
  const every: number = Math.max(1, Math.ceil(mondays.length / Math.max(1, maxLabels)));
  return mondays.filter((_: number, k: number) => k % every === 0);
}

/** 用量页的日均：合计除以画出来的天数（今天没过完也算一天） */
export const perDay = (tokens: number, days: number): number => (days > 0 ? tokens / days : 0);
