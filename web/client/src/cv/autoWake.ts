/**
 * 话题页「在等什么」（长命令、到点回来看 / 条件回看、最近交给这里的周期任务）与历史自动触发轮次纯函数：
 * 1. 汇总当前话题有效挂起项，所有界面词严格对齐 docs/glossary.md 名词表；
 * 2. 解析回答轮的触发来源：只认后端结构化 auto_wake 或被并入的触发行（绝不对回答正文跑关键词猜类型），
 *    负责人页沿用原有「同步进展」，界面不出现内部词「叫醒」；
 * 3. 在话题页对话流中将紧邻自动触发回答前的单条非高亮系统触发行并入回答头，避免重复与错标。
 */
import type {
  AutoWakeKind,
  SnapshotTopic,
  TopicBgCommand,
  TopicBoundSchedule,
  TopicRevisit,
  TopicRevisitCheck,
  TurnAutoWake,
  TurnView,
} from '@shared/api.interface';
import { bgAgeWords, bgDurationWords, bgMark } from './bgWords';
import type { ActRowItem, FeedRow } from './feedRows';
import { revisitMark, revisitWords } from './laterWords';

export type TopicWakeKind = 'bg' | 'revisit' | 'schedule';
export type TopicWakeTone = 'live' | 'pending' | 'scheduled';

export interface TopicWakeState {
  active: boolean;
  totalCount: number;
  extraCount: number;
  primaryKind: TopicWakeKind | null;
  tone: TopicWakeTone;
  tag: string;
  headline: string;
  timing: string;
  headChip: string;
  mobileChip: string;
  bgCommands: TopicBgCommand[];
  revisit: TopicRevisit | null;
  schedules: TopicBoundSchedule[];
}

export interface ResolvedTurnAutoWake {
  kind: Exclude<AutoWakeKind, 'lead_wake'>;
  label: string;
  summary: string;
  detail: string;
}

export interface PairedTopicWakeRows {
  skipKeys: Set<string>;
  triggerByDialogKey: Map<string, TurnView>;
  transferredLineDialogKey: string | null;
}

const WAKE_LABELS: Record<Exclude<AutoWakeKind, 'lead_wake'>, string> = {
  bg_exit: '长命令结束',
  bg_timeout: '长命令超时提醒',
  revisit_due: '到点回来看',
  revisit_check: '条件回看',
  schedule: '周期任务',
};

const WAKE_LINE_HEAD = /^(?:[⏰⚡]\s*|\[Bridge (?:叫醒|唤醒|周期任务)\]\s*)/u;
const WAKE_INTERNAL_TAILS: readonly string[] = [
  '先看日志末尾判断结果',
  '请检查进程状态和日志活跃度',
  '先看现在的状态',
  '这是连续自动回看的第 ',
  '照常回复用户现在的状态',
  '多半是命令写错了、目录不对或缺权限',
  '设这个周期任务时指定过交给 ',
  '交给谁照管家规则自己判断',
  '回复里用一句话说这次怎么处理的',
  '如果一切正常无需打扰用户',
  '不用写 revisit',
];
const REVISIT_PREFIX = '到了上一轮约定的回看时间，要看的是：';
const REVISIT_CHECK_SUFFIX = /[（(](?:条件满足|结果变化)[^）)]*[）)]\s*$/u;
const SUMMARY_MAX = 84;

function shanghaiClock(sec: number): string {
  return new Date(sec * 1000).toLocaleTimeString('zh-CN', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'Asia/Shanghai',
  });
}

function shanghaiDay(sec: number): string {
  return new Date(sec * 1000)
    .toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' })
    .replace(/\//gu, '-');
}

export function shortWakeClock(sec: number, now: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '';
  return shanghaiDay(sec) === shanghaiDay(now)
    ? shanghaiClock(sec)
    : `${shanghaiDay(sec)} ${shanghaiClock(sec)}`;
}

/** 回看目标纯文案：条件回看优先取纯 look，避免把 shown_look 拼出的检查命令重复塞进标题和明细 */
export function revisitGoalText(r: Pick<TopicRevisit, 'what' | 'look' | 'check'>): string {
  if (r.check) {
    const pureLook: string = (r.look || '').trim();
    if (pureLook) return pureLook;
    const stripped: string = (r.what || '').replace(REVISIT_CHECK_SUFFIX, '').trim();
    if (stripped) return stripped;
  }
  return (r.what || r.look || '').trim();
}

/** 汇总一个话题此刻所有有效挂起项（长命令、到点/条件回看、最近交给这里的周期任务） */
export function resolveTopicWakeState(params: {
  topic: Pick<SnapshotTopic, 'key' | 'bg_commands' | 'revisit' | 'bound_schedules'> | undefined;
  cancelledRevisits: ReadonlySet<string>;
  stoppedBgMarks: ReadonlySet<string>;
  now: number;
}): TopicWakeState {
  const { topic, cancelledRevisits, stoppedBgMarks, now } = params;
  if (!topic) {
    return {
      active: false,
      totalCount: 0,
      extraCount: 0,
      primaryKind: null,
      tone: 'scheduled',
      tag: '',
      headline: '',
      timing: '',
      headChip: '',
      mobileChip: '',
      bgCommands: [],
      revisit: null,
      schedules: [],
    };
  }

  const bgCommands: TopicBgCommand[] = (topic.bg_commands ?? []).filter(
    (c: TopicBgCommand) => c.state !== 'stopped' && !stoppedBgMarks.has(bgMark(topic.key, c.id)),
  );
  const revisit: TopicRevisit | null =
    topic.revisit && !cancelledRevisits.has(revisitMark(topic.key, topic.revisit.set_at))
      ? topic.revisit
      : null;
  const schedules: TopicBoundSchedule[] = (topic.bound_schedules ?? []).filter(
    (s: TopicBoundSchedule) => s.enabled !== false,
  );

  const totalCount: number = bgCommands.length + (revisit ? 1 : 0) + schedules.length;
  if (totalCount === 0) {
    return {
      active: false,
      totalCount: 0,
      extraCount: 0,
      primaryKind: null,
      tone: 'scheduled',
      tag: '',
      headline: '',
      timing: '',
      headChip: '',
      mobileChip: '',
      bgCommands: [],
      revisit: null,
      schedules: [],
    };
  }

  const extraCount: number = totalCount - 1;
  const extraSuffix: string = extraCount > 0 ? ` +${extraCount}` : '';

  if (bgCommands.length > 0) {
    const runningCmds: TopicBgCommand[] = bgCommands.filter((c: TopicBgCommand) => c.state === 'running');
    const first: TopicBgCommand = runningCmds[0] ?? bgCommands[0];
    const headline: string = first.label || first.id;
    const isRunning: boolean = runningCmds.length > 0;
    const earliestStart: number = isRunning
      ? Math.min(...runningCmds.map((c: TopicBgCommand) => c.started_at))
      : first.started_at;
    const timing: string = isRunning
      ? `已跑 ${bgDurationWords(Math.max(0, now - earliestStart))}`
      : '准备继续';
    return {
      active: true,
      totalCount,
      extraCount,
      primaryKind: 'bg',
      tone: isRunning ? 'live' : 'pending',
      tag: isRunning ? '长命令运行中' : '长命令已结束',
      headline,
      timing,
      headChip: `${isRunning ? '等长命令' : '长命令已结束'}${extraSuffix}`,
      mobileChip: isRunning ? '等长命令' : '长命令已结束',
      bgCommands,
      revisit,
      schedules,
    };
  }

  if (revisit) {
    const hasCheck: boolean = Boolean(revisit.check);
    const headline: string = revisitGoalText(revisit) || '到点检查话题进展';
    let timing: string;
    if (revisit.running) {
      timing = '回看中';
    } else if (revisit.check?.next_at) {
      timing = revisit.check.next_at <= now ? '即将检查' : `下次检查 ${shortWakeClock(revisit.check.next_at, now)}`;
    } else {
      timing = revisit.at <= now ? '即将回看' : `${shortWakeClock(revisit.at, now)} 回看`;
    }
    const baseChip: string = revisit.running
      ? '自动回看中'
      : hasCheck
        ? '等条件回看'
        : revisit.at <= now
          ? '即将回看'
          : `${shortWakeClock(revisit.at, now)} 回看`;
    return {
      active: true,
      totalCount,
      extraCount,
      primaryKind: 'revisit',
      tone: revisit.running ? 'live' : 'scheduled',
      tag: revisit.running ? '正在自动回看' : hasCheck ? '条件回看' : '到点回来看',
      headline,
      timing,
      headChip: `${baseChip}${extraSuffix}`,
      mobileChip: revisit.running ? '回看中' : hasCheck ? '等条件回看' : `${shortWakeClock(revisit.at, now)} 回看`,
      bgCommands,
      revisit,
      schedules,
    };
  }

  const firstSched: TopicBoundSchedule = schedules[0];
  const headline: string = firstSched.title;
  const timing: string = firstSched.running
    ? '运行中'
    : firstSched.next_at
      ? `下次 ${shortWakeClock(firstSched.next_at, now)}`
      : firstSched.rule_text || '按计划执行';
  return {
    active: true,
    totalCount,
    extraCount,
    primaryKind: 'schedule',
    tone: firstSched.running ? 'live' : 'scheduled',
    tag: firstSched.running ? '周期任务运行中' : '最近交给这里的周期任务',
    headline,
    timing,
    headChip: `${firstSched.running ? '周期任务运行中' : '周期任务'}${extraSuffix}`,
    mobileChip: firstSched.running ? '周期任务运行中' : '周期任务',
    bgCommands,
    revisit,
    schedules,
  };
}

/** 条件回看的检查规则与已检查次数 */
export function revisitCheckSummary(check: TopicRevisitCheck): string {
  const mode: string = check.when === 'changed' ? '结果变化就提前' : '条件满足就提前';
  const parts: string[] = [`每 ${check.every} 分钟检查一次（${mode}）`];
  if (typeof check.runs === 'number' && check.runs > 0) parts.push(`已查 ${check.runs} 次`);
  if (typeof check.errors === 'number' && check.errors > 0) parts.push(`连续出错 ${check.errors} 次`);
  return parts.join(' · ');
}

/** 条件回看最近一次检查结果文案 */
export function revisitCheckLastLine(check: TopicRevisitCheck, now: number): string {
  if (!check.last) return '尚未执行首次检查';
  const outcomeWord: string =
    check.last.found === 'met'
      ? '条件已满足'
      : check.last.found === 'not'
        ? '暂未满足'
        : check.last.found === 'error'
          ? '检查出错'
          : check.last.found || '已检查';
  const when: string = check.last.at ? `${bgAgeWords(check.last.at, now)} · ` : '';
  const tail: string = check.last.said ? `：${check.last.said}` : '';
  return `${when}${outcomeWord}${tail}`;
}

/** 到点回来看或条件回看的预计时间行 */
export function revisitScheduleLine(r: TopicRevisit, now: number): string {
  if (r.running) return 'Covey 正在自动回看';
  if (r.check) {
    const nextPart: string = r.check.next_at
      ? r.check.next_at <= now
        ? '即将执行下一次检查'
        : `下次检查 ${shortWakeClock(r.check.next_at, now)}`
      : '';
    const capPart: string = r.at > 0 ? `最晚 ${shortWakeClock(r.at, now)} 兜底回看` : '';
    return [nextPart, capPart].filter(Boolean).join(' · ') || revisitWords(r, now);
  }
  return revisitWords(r, now);
}

/** 长命令超时提醒说明 */
export function bgTimeoutHookLine(cmd: TopicBgCommand, now: number): string {
  if (!cmd.timeout_hook_seconds || cmd.timeout_hook_seconds <= 0) return '';
  const parts: string[] = [`每 ${bgDurationWords(cmd.timeout_hook_seconds)} 超时提醒`];
  if (cmd.hook_count && cmd.hook_count > 0) parts.push(`已提醒 ${cmd.hook_count} 次`);
  if (cmd.state === 'running' && cmd.hook_due_at && cmd.hook_due_at > 0) {
    parts.push(cmd.hook_due_at <= now ? '即将提醒' : `下次 ${shortWakeClock(cmd.hook_due_at, now)}`);
  }
  return parts.join(' · ');
}

export function autoWakeLabel(kind: Exclude<AutoWakeKind, 'lead_wake'>): string {
  return WAKE_LABELS[kind];
}

function clipText(text: string, limit: number): string {
  const clean: string = text.trim();
  if (clean.length <= limit) return clean;
  return `${clean.slice(0, Math.max(1, limit - 1)).trimEnd()}…`;
}

function cleanLegacyWakeDetail(raw: string): string {
  const lines: string[] = [];
  for (const rawLine of raw.replace(/\r\n/gu, '\n').split('\n')) {
    const line: string = rawLine.trim();
    if (!line) continue;
    if (WAKE_INTERNAL_TAILS.some((tail: string) => line.startsWith(tail))) continue;
    let cleaned: string = lines.length === 0 ? line.replace(WAKE_LINE_HEAD, '').trim() : line;
    cleaned = cleaned.replace('（结束时会再叫醒你）', '（结束后会自动继续）').replace('，提前叫醒你：', '，提前回来看：');
    if (lines.length === 0 && cleaned.startsWith(REVISIT_PREFIX)) {
      cleaned = cleaned.slice(REVISIT_PREFIX.length).trim();
    }
    if (cleaned) lines.push(cleaned);
  }
  return lines.join('\n').trim();
}

/**
 * 仅对 Bridge 写入的系统触发行（role 为 owner/event）按确定性来源与模板推导旧数据的自动触发类型。
 * 严禁对模型回答（role === 'agent'）调用，防止把普通回答正文误判成系统触发。
 */
export function inferLegacyAutoWake(
  turn: Pick<TurnView, 'role' | 'source' | 'body' | 'display' | 'auto_wake'> | undefined,
): TurnAutoWake | null {
  if (!turn) return null;
  if (turn.role && turn.role !== 'owner' && turn.role !== 'event') return null;
  if (turn.auto_wake) return turn.auto_wake.kind === 'lead_wake' ? null : turn.auto_wake;
  const raw: string = (turn.body || turn.display || '').trim();
  const display: string = (turn.display || '').trim();
  const first: string = (raw.split('\n', 1)[0] ?? '').trim();

  let kind: Exclude<AutoWakeKind, 'lead_wake'> | null = null;
  if (turn.source === 'schedule' || /^[⏰⚡]\s*周期任务/u.test(first)) {
    kind = 'schedule';
  } else if (turn.source === 'wake') {
    return null;
  } else if (turn.source === 'bridge_wake' || /^\[Bridge (?:叫醒|唤醒)\]/u.test(first)) {
    if (raw.includes('已超时未结束') || raw.includes('长命令运行超时') || raw.includes('超时提醒')) {
      kind = 'bg_timeout';
    } else if (
      raw.includes('这个话题起的长命令有结束的了')
      || raw.includes('后台长命令')
      || raw.includes('本机长命令')
      || display.includes('长命令')
    ) {
      kind = 'bg_exit';
    } else if (
      raw.includes('你约的条件')
      || raw.includes('检查命令')
      || raw.includes('检查结果变了')
      || raw.includes('条件已满足')
    ) {
      kind = 'revisit_check';
    } else if (
      raw.includes(REVISIT_PREFIX)
      || raw.includes('到点回来看')
      || display.startsWith('到点回来看')
      || raw.includes('约定的回看时间')
    ) {
      kind = 'revisit_due';
    }
  }
  if (!kind) return null;

  const detail: string = cleanLegacyWakeDetail(raw || display);
  const firstLine: string = detail.split('\n', 1)[0] ?? '';
  const summarySource: string =
    display && !display.startsWith('[Bridge ')
      ? display.replace(/^到点回来看[：:]\s*/u, '').trim()
      : firstLine;
  const summary: string = clipText(summarySource || firstLine, SUMMARY_MAX);
  return {
    kind,
    ...(summary ? { summary } : {}),
    ...(detail ? { detail } : {}),
  };
}

/**
 * 解析回答轮展示用的触发来源标签与原触发内容：
 * - 只认回答轮自身的结构化 auto_wake 或被并入的前置系统触发行；
 * - 绝不对回答正文跑关键词匹配；
 * - 负责人唤醒（lead_wake / source==='wake'）返回 null，让负责人页沿用原有「同步进展」。
 */
export function resolveTurnAutoWake(
  turn: Pick<TurnView, 'role' | 'auto_wake' | 'source' | 'body' | 'display'>,
  trigger?: Pick<TurnView, 'role' | 'auto_wake' | 'source' | 'body' | 'display'> | null,
): ResolvedTurnAutoWake | null {
  const triggerWake: TurnAutoWake | null = trigger
    ? (trigger.auto_wake ?? inferLegacyAutoWake(trigger))
    : null;
  const structured: TurnAutoWake | null = turn.auto_wake ?? triggerWake;
  if (structured) {
    if (structured.kind === 'lead_wake') return null;
    const summary: string = (structured.summary || triggerWake?.summary || '').trim();
    const detail: string = (structured.detail || triggerWake?.detail || summary).trim();
    return {
      kind: structured.kind,
      label: autoWakeLabel(structured.kind),
      summary: clipText(summary || (detail.split('\n', 1)[0] ?? ''), SUMMARY_MAX),
      detail,
    };
  }
  if (turn.source === 'schedule') {
    return { kind: 'schedule', label: autoWakeLabel('schedule'), summary: '', detail: '' };
  }
  return null;
}

/** 判断一条系统动作行是否属于可并入紧随回答头的触发行（排除 handover 转交行与负责人 wake 行） */
export function isTopicWakeTriggerAct(row: ActRowItem): boolean {
  if (row.actKind !== 'system' || row.pinned) return false;
  const t: TurnView = row.turn;
  if (t.source === 'handover' || t.source === 'wake') return false;
  if (t.auto_wake?.kind === 'lead_wake') return false;
  return Boolean(t.auto_wake || t.source === 'bridge_wake' || t.source === 'schedule' || inferLegacyAutoWake(t));
}

/**
 * 话题页对话流配对：当紧邻某轮自动触发回答前有一条独立的系统触发动作行，且该动作行未被深链高亮时，
 * 将其并入紧随其后的回答轮，避免既画重复行又错标成「到点回来看」。
 */
export function pairTopicWakeTriggers(
  rows: readonly FeedRow[],
  options?: {
    isHighlighted?: (row: ActRowItem) => boolean;
    unreadLineKey?: string | null;
  },
): PairedTopicWakeRows {
  const skipKeys = new Set<string>();
  const triggerByDialogKey = new Map<string, TurnView>();
  let transferredLineDialogKey: string | null = null;
  const isHighlighted = options?.isHighlighted;
  const unreadLineKey: string | null = options?.unreadLineKey ?? null;

  for (let i = 0; i < rows.length - 1; i += 1) {
    const cur: FeedRow = rows[i];
    const next: FeedRow = rows[i + 1];
    if (cur.kind !== 'act' || next.kind !== 'dialog') continue;
    if (next.group.owner.length > 0 || !next.group.agent) continue;
    if (!isTopicWakeTriggerAct(cur)) continue;
    if (isHighlighted?.(cur)) continue;
    skipKeys.add(cur.key);
    triggerByDialogKey.set(next.key, cur.turn);
    if (unreadLineKey && (cur.turn.key === unreadLineKey || cur.group.agent?.key === unreadLineKey)) {
      transferredLineDialogKey = next.key;
    }
  }

  return { skipKeys, triggerByDialogKey, transferredLineDialogKey };
}
