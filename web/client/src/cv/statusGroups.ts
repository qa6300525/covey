/** 侧栏与看板的状态分组（T753 / W50 UI-A3）：「待拍板」「报错停住」「在做」纯函数 */
import type { QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic, TidyProposal } from '@shared/api.interface';
import type { Asks } from './projectData';
import { byNumberDesc } from './lib';
import { leadName } from './room';
import { stewardPath, stewardRole } from './stewardQuestions';
import { splitTitle } from './topicText';
import { STOPPING_WORD } from './opWords';

export type GroupTone = 'waiting' | 'stopped' | 'stuck' | 'running';

export interface StatusRow {
  key: string;
  to: string;
  kind: 'topic' | 'butler' | 'lead' | 'project' | 'tidy';
  tone: GroupTone;
  title: string;
  sub: string;
  number: number | null;
  avatar?: string;
  since?: number;
  plan?: string;
}

export interface StatusGroups {
  act: StatusRow[];
  /** 待拍板（等你答题 + 整理专项建议） */
  decide: StatusRow[];
  /** 报错停住（停住话题/管家/负责人 + 护栏停住专项 + B1 可能卡住） */
  error: StatusRow[];
  running: StatusRow[];
}

export interface BoardAskCounts {
  waiting: number;
  stopped: number;
  stuck: number;
}

export interface BoardAskBuckets {
  /** 待拍板：需要动脑确认或回答的条目 */
  decide: SnapshotTopic[];
  /** 报错停住：执行报错停住的话题/管家/负责人 */
  errorStopped: SnapshotTopic[];
  /** 报错停住：护栏停住的专项 */
  errorHalted: SnapshotProject[];
  /** 报错停住：B1 疑似卡住的话题 */
  errorStuck: SnapshotTopic[];
  decideCount: number;
  errorCount: number;
  hasDecide: boolean;
  hasError: boolean;
}

/**
 * 看板「要你处理」拆成两栏：
 * - 待拍板（waiting）：等你确认或回答
 * - 报错停住（stopped + 护栏停住专项 halted + B1 可能卡住 stuck）
 * 若传入 Covey 权威计数 counts（askNumbers 结果），标题计数严格与总账对齐。
 */
export function partitionBoardAsks(a: Asks, counts?: BoardAskCounts): BoardAskBuckets {
  const decide: SnapshotTopic[] = a.waiting;
  const errorStopped: SnapshotTopic[] = a.stopped;
  const errorHalted: SnapshotProject[] = a.projects;
  const errorStuck: SnapshotTopic[] = a.stuck;
  const decideCount: number = counts ? counts.waiting : decide.length;
  const errorCount: number = counts
    ? counts.stopped + counts.stuck
    : errorStopped.length + errorHalted.length + errorStuck.length;
  return {
    decide,
    errorStopped,
    errorHalted,
    errorStuck,
    decideCount,
    errorCount,
    hasDecide: decide.length > 0,
    hasError: errorStopped.length > 0 || errorHalted.length > 0 || errorStuck.length > 0,
  };
}

/** 手机端按钮收折：保留唯一主按钮（优先 primary，否则首颗），其余收进「更多」底部弹层 */
export function foldRecoverButtons<T extends { primary: boolean }>(
  buttons: readonly T[],
): { main: T | null; rest: T[] } {
  const main: T | null = buttons.find((b: T) => b.primary) ?? buttons[0] ?? null;
  return {
    main,
    rest: main ? buttons.filter((b: T) => b !== main) : [],
  };
}

type Snap = Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'> & Partial<Pick<SnapshotResponse, 'steward_name'>>;

const topicTo = (t: SnapshotTopic, p: SnapshotProject | undefined, q?: QuestionView): string => {
  if (q?.steward) return stewardPath(q.steward.id);
  if (t.kind === 'butler') return '/butler';
  if (t.kind === 'lead' && t.project_key) return p?.is_steward ? stewardPath(p.key) : `/projects/${encodeURIComponent(t.project_key)}`;
  return `/topics/${encodeURIComponent(t.key)}`;
};

function row(t: SnapshotTopic, tone: GroupTone, snap: Snap, qBy: Map<string, QuestionView>): StatusRow {
  const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const q: QuestionView | undefined = qBy.get(t.key);
  const stewardAsk = tone === 'waiting' && q?.steward ? q.steward : undefined;
  const stewardProj: SnapshotProject | undefined = stewardAsk
    ? snap.projects.find((x: SnapshotProject) => x.key === stewardAsk.id)
    : undefined;
  const kind = t.kind === 'butler' ? 'butler' : t.kind === 'lead' || stewardAsk ? 'lead' : 'topic';
  const title: string = stewardAsk
    ? stewardRole(q, snap)
    : kind === 'butler'
      ? '管家'
      : kind === 'lead'
        ? (p?.is_steward ? leadName(p.title, true, snap) : `${p?.title ?? '专项'} · 负责人`)
        : t.title;
  const phase: string = t.progress?.phase ?? '';
  let sub: string;
  let since: number | undefined = t.updated_at;
  if (tone === 'waiting') {
    const askText = q?.questions[0]?.question ? `要你定：${q.questions[0].question}` : '在等你';
    if (stewardAsk) {
      const riskPrefix = stewardAsk.risk ? '高危确认 · ' : '';
      const srcSuffix = stewardAsk.project_name ? ` · 来源 ${stewardAsk.project_name}` : '';
      sub = `${riskPrefix}${askText}${srcSuffix}`;
    } else {
      sub = askText;
    }
    since = q?.asked_at ?? t.updated_at;
  } else if (tone === 'stopped') {
    sub = `停住了：${t.latest_failure ? splitTitle(t.latest_failure.title)[0] : '上一轮没做完'}`;
  } else if (tone === 'stuck') {
    sub = t.progress?.stopping ? STOPPING_WORD : phase ? `可能卡住 · ${phase}` : '可能卡住';
    since = t.progress?.last_activity_at ?? t.updated_at;
  } else {
    // 已请求停止、还没停下（v58，T1130）：状态照旧是在做，小字写正在停
    sub = t.progress?.stopping ? STOPPING_WORD : phase || '在做';
    since = undefined;
  }
  const plan: string | undefined = tone === 'running' && t.progress?.plan_total ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total}` : undefined;
  return {
    key: t.key,
    to: topicTo(t, p, stewardAsk ? q : undefined),
    kind,
    tone,
    title,
    sub,
    number: kind === 'topic' ? t.number ?? null : null,
    avatar: stewardAsk ? stewardProj?.avatar : kind === 'lead' ? p?.avatar : undefined,
    since,
    plan,
  };
}

export function statusGroups(a: Asks & { proposals?: TidyProposal[] }, snap: Snap, running: SnapshotTopic[]): StatusGroups {
  const qBy = new Map<string, QuestionView>(snap.questions.filter((q: QuestionView) => q.state === 'open').map((q: QuestionView) => [q.topic_key, q]));
  const halted: StatusRow[] = a.projects.map((p: SnapshotProject): StatusRow => ({
    key: `p:${p.key}`,
    to: p.is_steward ? stewardPath(p.key) : `/projects/${encodeURIComponent(p.key)}`,
    kind: 'project',
    tone: 'stopped',
    title: p.is_steward ? leadName(p.title, true, snap) : p.title,
    sub: `停住了：${p.status_reason || '已自动暂停'}`,
    number: null,
    avatar: p.avatar,
    since: p.updated_at,
  }));
  const proposals: StatusRow[] = (a.proposals ?? []).map((p: TidyProposal): StatusRow => ({
    key: `tidy:${p.id}`, to: '/board', kind: 'tidy', tone: 'waiting', title: '整理专项',
    sub: `要你定：${p.headline || p.verb || '一条建议'}`, number: null, since: p.at || undefined,
  }));
  const decide: StatusRow[] = [
    ...a.waiting.map((t: SnapshotTopic) => row(t, 'waiting', snap, qBy)),
    ...proposals,
  ];
  const error: StatusRow[] = [
    ...a.stopped.map((t: SnapshotTopic) => row(t, 'stopped', snap, qBy)),
    ...halted,
    ...a.stuck.map((t: SnapshotTopic) => row(t, 'stuck', snap, qBy)),
  ];
  return {
    act: [...decide, ...error],
    decide,
    error,
    running: running.filter((t: SnapshotTopic) => !qBy.has(t.key)).sort(byNumberDesc).map((t: SnapshotTopic) => row(t, 'running', snap, qBy)),
  };
}

export const SHOWN = 6;

export function shownRows(total: number, open: boolean): number {
  return open || total <= SHOWN + 1 ? total : SHOWN;
}

export function sinceWords(sec: number): string {
  if (sec < 60) return '刚刚';
  if (sec < 3600) return `${Math.floor(sec / 60)} 分`;
  if (sec < 86400) return `${Math.floor(sec / 3600)} 小时`;
  return `${Math.floor(sec / 86400)} 天`;
}
