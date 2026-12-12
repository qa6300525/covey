/* 周期任务页（数据约定 v48）的纯函数：时刻怎么写、表单的草稿和校验、每一条和每一次结果写什么。规则的中文写法和下一次时刻
 * 在 shared/schedules.ts（和 Covey 一样算），这里只管页面上的字。单测在 scripts/schedules.test.mjs。 */
import type { ScheduleCheck, ScheduleEvery, ScheduleItem, ScheduleLimits, ScheduleRule, ScheduleRun, SchedulesData, SchedulesResponse } from '@shared/api.interface';
import { CHECK_MINUTES, CHECK_RUN_CHARS, DAY_NAMES, SCHEDULE_LIMITS, ZONE_SECONDS, dayStart, nextAfter, ruleOf, ruleText, weekdayOf } from '@shared/schedules';
import { canDo } from './webOps';

export { nextAfter, ruleOf, ruleText };

/** 表单里的几种规则和它们的叫法（下拉的先后）；v63 的“条件满足时”只在 Covey 说能用（limits.check）时列 */
export const EVERY_WORDS: { value: ScheduleEvery; label: string }[] = [
  { value: 'workday', label: '工作日' },
  { value: 'day', label: '每天' },
  { value: 'week', label: '每周几' },
  { value: 'hours', label: '每隔几小时' },
  { value: 'check', label: '条件满足时' },
];
/** 下拉里列哪几种：Covey 没开条件检查时不列“条件满足时”（正在改的那条本来就是的照列） */
export const everyWords = (lim: ScheduleLimits, current?: ScheduleEvery): { value: ScheduleEvery; label: string }[] =>
  EVERY_WORDS.filter((w) => w.value !== 'check' || lim.check === true || current === 'check');
/** 检查间隔的几个选项（分钟） */
export const CHECK_MINUTE_CHOICES: number[] = [1, 2, 5, 10, 15, 30, 60, 120, 240];
/** 检查命令下面那一行 */
export const CHECK_HINT = '一条命令和它的参数，不经 shell（不能用管道、分号、&&、重定向）；在 Covey 的主目录跑，30 秒内要跑完。文件用 test -e 路径，网页用 curl -fsS 网址。';
/** 怎么算满足 */
export const WHEN_WORDS: { value: ScheduleCheck['when']; label: string }[] = [
  { value: 'ok', label: '退出码 0 算满足' },
  { value: 'changed', label: '结果变了算满足' },
];

/** 要做的事下面那一行：到点那一轮看不到现在的对话 */
export const PROMPT_HINT = '执行时不包含当前对话上下文，请写清背景、检查位置和交付方式。';

const two = (n: number): string => String(n).padStart(2, '0');
const chars = (s: string): number => Array.from(s).length;

/** 一个时刻怎么写（UTC+8）：今天 09:00、明天 09:00、昨天 09:00，其余 11-30 周一 09:00 */
export function whenWords(at: number, now: number): string {
  const local: Date = new Date((at + ZONE_SECONDS) * 1000);
  const clock = `${two(local.getUTCHours())}:${two(local.getUTCMinutes())}`;
  const days: number = Math.round((dayStart(at) - dayStart(now)) / 86400);
  if (days === 0) return `今天 ${clock}`;
  if (days === 1) return `明天 ${clock}`;
  if (days === -1) return `昨天 ${clock}`;
  return `${two(local.getUTCMonth() + 1)}-${two(local.getUTCDate())} 周${DAY_NAMES[weekdayOf(at) - 1]} ${clock}`;
}

/** 规则下面的实时预览：工作日 09:00 · 下一次 11-30 周一 09:00；规则不对是那句说哪里不对的话（bad 为真） */
export function previewLine(rule: ScheduleRule | string, now: number): { text: string; bad: boolean } {
  if (typeof rule === 'string') return { text: rule, bad: true };
  if (rule.every === 'check') return { text: `${ruleText(rule)} · 设下时先查一次，记下眼下的结果；之后从不满足变成满足才执行，每小时最多 6 次`, bad: false };
  const next: number | null = nextAfter(rule, now);
  return { text: next === null ? ruleText(rule) : `${ruleText(rule)} · 下一次 ${whenWords(next, now)}`, bad: false };
}

/** 表单的草稿：规则拆成几个控件各自的值，换种类时别的种类填过的不丢 */
export interface Draft {
  title: string;
  prompt: string;
  every: ScheduleEvery;
  at: string;
  days: number[];
  hours: number;
  enabled: boolean;
  /** v63：条件满足时的检查间隔（分钟）、命令（一行）、怎么算满足 */
  minutes: number;
  run: string;
  when: ScheduleCheck['when'];
}

/** 新建从这里起：工作日 09:00；改一条从它现在的样子起。交给谁不选：到点由管家判断（自己答、开话题、交给已有话题或专项负责人） */
export function draftOf(item: ScheduleItem | null): Draft {
  const fresh = { minutes: CHECK_MINUTES.default, run: '', when: 'ok' as const };
  if (!item) return { title: '', prompt: '', every: 'workday', at: '09:00', days: [1], hours: 2, enabled: true, ...fresh };
  const r: ScheduleRule | null = item.rule;
  return {
    title: item.title,
    prompt: item.prompt,
    every: r?.every ?? 'workday',
    at: r?.at || '09:00',
    days: r?.every === 'week' && r.days.length ? r.days : [1],
    hours: r?.every === 'hours' && r.hours ? r.hours : 2,
    enabled: item.enabled,
    minutes: r?.every === 'check' && r.minutes ? r.minutes : fresh.minutes,
    run: item.check?.run_text ?? '',
    when: item.check?.when ?? 'ok',
  };
}

/** 草稿的规则（照 Covey 的认法）：认不了是一句说哪里不对的话 */
export const draftRule = (d: Draft, hoursMax: number = SCHEDULE_LIMITS.hours_max): ScheduleRule | string =>
  d.every === 'check'
    ? ruleOf({ every: 'check', minutes: d.minutes }, hoursMax)
    : ruleOf({ every: d.every, at: d.at, ...(d.every === 'week' ? { days: d.days } : {}), ...(d.every === 'hours' ? { hours: d.hours } : {}) }, hoursMax);

/** 草稿还差什么（按表单从上到下），都齐了是空串 */
export function draftProblem(d: Draft, lim: ScheduleLimits = SCHEDULE_LIMITS): string {
  const title: string = d.title.trim();
  if (!title) return '请填写标题';
  if (chars(title) > lim.title) return `标题最多 ${lim.title} 字`;
  const rule: ScheduleRule | string = draftRule(d, lim.hours_max);
  if (typeof rule === 'string') return rule;
  if (d.every === 'check') {
    const run: string = d.run.trim();
    if (!run) return '请填写检查命令';
    if (chars(run) > CHECK_RUN_CHARS) return `检查命令最多 ${CHECK_RUN_CHARS} 字`;
  }
  const prompt: string = d.prompt.trim();
  if (!prompt) return '请填写要做的事';
  if (chars(prompt) > lim.prompt) return `要做的事最多 ${lim.prompt} 字`;
  return '';
}

/** 发件 schedule_save 的 payload：新建带全部，改一条带 id 和表单上的几项（不带 enabled：开关单独点） */
export function savePayload(d: Draft, id?: string): Record<string, unknown> {
  const rule: ScheduleRule | string = draftRule(d);
  return {
    ...(id ? { id } : {}),
    title: d.title.trim(),
    prompt: d.prompt.trim(),
    rule: typeof rule === 'string' ? null : rule,
    ...(d.every === 'check' ? { check: { run: d.run.trim(), when: d.when } } : {}),
  };
}

/** 条件满足时的一条，最近一次检查怎么写：还没查过；14:30 还没满足；14:30 满足了；14:30 出错：原因 */
export function checkLine(check: ScheduleCheck | undefined, now: number): string {
  const last = check?.last;
  if (!last) return '还没查过';
  const word: string = last.found === 'met' ? '满足了' : last.found === 'error' ? `出错：${last.said}` : '还没满足';
  return `最近一次 ${whenWords(last.at, now)} ${word}`;
}

/** 一条的第二行：开着写规则和下一次；停着写“已停用”，Covey 自己停的写原因 */
export function itemLine(item: ScheduleItem, now: number): string {
  if (!item.enabled) return item.paused_why ? `已停用 · ${item.paused_why}` : `已停用 · ${item.rule_text}`;
  if (item.rule?.every === 'check') return `${item.rule_text} · ${checkLine(item.check, now)}`;
  return item.next_at ? `${item.rule_text} · 下一次 ${whenWords(item.next_at, now)}` : item.rule_text;
}

/** 开着的按下一次先后，停着的在后（最近改过的在前）；Covey 已经这样排，这里再排一次防旧推送 */
export function sortItems(items: readonly ScheduleItem[]): ScheduleItem[] {
  return [...items].sort((a: ScheduleItem, b: ScheduleItem) => {
    if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
    if (a.enabled) return (a.next_at ?? Infinity) - (b.next_at ?? Infinity);
    return b.updated_at - a.updated_at;
  });
}

type RunTone = 'ok' | 'bad' | 'run' | 'faint';
/** 一次结果的字和颜色：做完了、没做成：原因、跳过：原因…；补跑和错过的次数写在后面 */
export function runWords(r: ScheduleRun, now: number): { when: string; text: string; tone: RunTone } {
  const why: string = r.why.trim();
  const base: { text: string; tone: RunTone } =
    r.state === 'done' ? { text: '做完', tone: 'ok' }
    : r.state === 'running' ? { text: why ? `在做（${why}）` : '在做', tone: 'run' }
    : r.state === 'queued' ? { text: '排队中', tone: 'run' }
    : r.state === 'stopped' ? { text: '已停止', tone: 'faint' }
    : r.state === 'skipped' ? { text: `跳过${why ? `：${why}` : ''}`, tone: 'faint' }
    : { text: `出错${why ? `：${why}` : ''}`, tone: 'bad' };
  const notes: string[] = [];
  if (r.late) notes.push('离线补跑');
  if (r.missed > 0) notes.push(`此前跳过 ${r.missed} 次，仅补跑最近一次`);
  return { when: whenWords(r.at, now), text: notes.length ? `${base.text}（${notes.join('，')}）` : base.text, tone: base.tone };
}

/** 一次结果“打开”去哪：管家的去大厅，话题的去话题页；没排出去是 null */
export const runHref = (r: ScheduleRun, butlerKey: string | null | undefined): string | null =>
  !r.topic_key ? null : r.topic_key === butlerKey ? '/butler' : `/topics/${r.topic_key}`;

/** 删之前问的那句 */
export const removeAsk = (item: Pick<ScheduleItem, 'title'>): string => `确认删除「${item.title}」？删除后不可恢复。`;

/** 侧栏画不画「周期任务」：Covey 认 schedule_save 操作就画；推了 {on: false}（关着）才不画。一条都没有时 Covey 不推这个条目，照画 */
export const schedulesOn = (ops: readonly string[] | null | undefined, r: SchedulesResponse | null | undefined): boolean =>
  canDo(ops, 'schedule_save') && r?.data?.on !== false;

/** 页面用的那份：Covey 没推过（一条都没有）当空列表，limits 用默认 */
export const dataOf = (r: SchedulesResponse | null | undefined): SchedulesData => r?.data ?? { on: true, limits: { ...SCHEDULE_LIMITS }, items: [] };

/** 还能不能新建：没到 Covey 说的条数上限 */
export const canAdd = (data: SchedulesData): boolean => data.items.length < data.limits.count;
