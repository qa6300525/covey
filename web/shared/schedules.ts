// v48：周期任务的规则（docs/web.md 数据约定 v48）：认规则、中文写法、下一次时刻，和 Covey 的 core/schedules.py 一样算。
// 时间一律按 UTC+8（Asia/Shanghai，没有夏令时，不用时区库）。纯函数，服务端校验和页面都用，单测在 scripts/schedules.test.mjs。
import { SCHEDULE_EVERY, type ScheduleEvery, type ScheduleRule } from './api.interface';

/** UTC+8 比 UTC 早几秒 */
export const ZONE_SECONDS = 8 * 3600;
const DAY = 86400;
/** 往后（往前）找下一次（上一次）最多看几天：每条规则一周内都有 */
const LOOK_DAYS = 8;
/** 星期的字：1 周一 … 7 周日 */
export const DAY_NAMES = '一二三四五六日';
/** 每隔几小时最多几小时；标题、要做的事最多几个字；最多几条（和 Covey 推的 limits 一样，没推时用它） */
export const SCHEDULE_LIMITS = { title: 20, prompt: 2000, count: 30, hours_max: 12 } as const;
/** v63：条件满足时的检查间隔（分钟）范围、默认值，检查命令最多几个字（和 Covey 的 core/revisit_checks.py 一样） */
export const CHECK_MINUTES = { min: 1, max: 1440, default: 5 } as const;
export const CHECK_RUN_CHARS = 1000;
const AT_RE = /^([01]\d|2[0-3]):([0-5]\d)$/u;

/**
 * 认一条规则：字段按顺序、days 去重升序、hours 只有 hours 有；认不了是一句说哪里不对的话（同 core/schedules.py rule_of 的说法）。
 * “9:00”补成“09:00”。
 */
export function ruleOf(raw: unknown, hoursMax: number = SCHEDULE_LIMITS.hours_max): ScheduleRule | string {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return '请设置完整的执行时间规则';
  const r = raw as Record<string, unknown>;
  const every: unknown = r.every;
  if (every === 'check') {
    const m: unknown = r.minutes;
    if (typeof m !== 'number' || !Number.isInteger(m) || m < CHECK_MINUTES.min || m > CHECK_MINUTES.max) {
      return `检查间隔需为 ${CHECK_MINUTES.min}–${CHECK_MINUTES.max} 的整数分钟`;
    }
    return { every: 'check', at: '', days: [], hours: 0, minutes: m };
  }
  if (typeof every !== 'string' || !(SCHEDULE_EVERY as readonly string[]).includes(every)) return '执行频率仅支持每天、工作日、每周或间隔小时';
  let at: string = typeof r.at === 'string' ? r.at.trim() : '';
  if (at.length === 4 && at[1] === ':') at = `0${at}`;
  if (!AT_RE.test(at)) return '时间格式需为 HH:MM（00:00–23:59）';
  let days: number[] = [];
  let hours = 0;
  if (every === 'week') {
    const found: unknown = r.days;
    if (!Array.isArray(found) || !found.length || found.some((d: unknown) => typeof d !== 'number' || !Number.isInteger(d) || d < 1 || d > 7)) {
      return '请至少选择一天（周一至周日）';
    }
    days = [...new Set(found as number[])].sort((a: number, b: number) => a - b);
  }
  if (every === 'hours') {
    const found: unknown = r.hours;
    if (typeof found !== 'number' || !Number.isInteger(found) || found < 1 || found > hoursMax) return `间隔小时需为 1–${hoursMax} 的整数`;
    hours = found;
  }
  return { every: every as ScheduleEvery, at, days, hours };
}

const sameDays = (a: readonly number[], b: readonly number[]): boolean => a.length === b.length && a.every((x: number, i: number) => x === b[i]);

/** 规则的中文写法：每天 09:00、工作日 09:00、周末 10:00、每周一、三、五 18:30、每天 09:00 起每 2 小时 */
export function ruleText(rule: ScheduleRule): string {
  const { every, at, days } = rule;
  if (every === 'check') return `条件满足时（每 ${rule.minutes ?? CHECK_MINUTES.default} 分钟查一次）`;
  if (every === 'hours') return `每天 ${at} 起每 ${rule.hours} 小时`;
  if (every === 'workday' || (every === 'week' && sameDays(days, [1, 2, 3, 4, 5]))) return `工作日 ${at}`;
  if (every === 'day' || (every === 'week' && days.length === 7)) return `每天 ${at}`;
  if (sameDays(days, [6, 7])) return `周末 ${at}`;
  return `每周${days.map((d: number) => DAY_NAMES[d - 1]).join('、')} ${at}`;
}

/** t（秒）所在那天（UTC+8）零点的时刻（秒） */
export const dayStart = (t: number): number => Math.floor((t + ZONE_SECONDS) / DAY) * DAY - ZONE_SECONDS;
/** 那天是星期几：1 周一 … 7 周日（UTC+8） */
export const weekdayOf = (t: number): number => {
  const d: number = new Date((t + ZONE_SECONDS) * 1000).getUTCDay();
  return d === 0 ? 7 : d;
};

const dayOk = (rule: ScheduleRule, weekday: number): boolean =>
  rule.every === 'day' || rule.every === 'hours' || (rule.every === 'workday' && weekday <= 5) || (rule.every === 'week' && rule.days.includes(weekday));

/** 一天里的哪几分钟：hours 是 at、at+N 小时…（不过 24:00），别的只有 at */
function minutesOf(rule: ScheduleRule): number[] {
  const [h, m] = rule.at.split(':').map(Number);
  const first: number = h * 60 + m;
  if (rule.every !== 'hours' || rule.hours < 1) return [first];
  const out: number[] = [];
  for (let x = first; x < 24 * 60; x += rule.hours * 60) out.push(x);
  return out;
}

/** start 那天（零点，秒）规则的各个时刻；那天不跑是 [] */
function timesOn(rule: ScheduleRule, start: number): number[] {
  if (!dayOk(rule, weekdayOf(start))) return [];
  return minutesOf(rule).map((x: number) => start + x * 60);
}

/** 严格晚于 t（秒）的第一次；从 t 那天起看 8 天，找不到（规则不对）是 null */
export function nextAfter(rule: ScheduleRule, t: number): number | null {
  if (rule.every === 'check') return t + (rule.minutes ?? CHECK_MINUTES.default) * 60;
  const first: number = dayStart(t);
  for (let k = 0; k < LOOK_DAYS; k += 1) {
    for (const at of timesOn(rule, first + k * DAY)) if (at > t) return at;
  }
  return null;
}
