/** 侧栏的状态分组（T753）：「要你处理」和「在做」两组，纯函数 */
import type { QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic, TidyProposal } from '@shared/api.interface';
import type { Asks } from './projectData';
import { byNumberDesc } from './lib';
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
  running: StatusRow[];
}

type Snap = Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>;

const topicTo = (t: SnapshotTopic): string =>
  t.kind === 'butler' ? '/butler' : t.kind === 'lead' && t.project_key ? `/projects/${encodeURIComponent(t.project_key)}` : `/topics/${encodeURIComponent(t.key)}`;

function row(t: SnapshotTopic, tone: GroupTone, snap: Snap, qBy: Map<string, QuestionView>): StatusRow {
  const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const kind = t.kind === 'butler' ? 'butler' : t.kind === 'lead' ? 'lead' : 'topic';
  const title: string = kind === 'butler' ? '管家' : kind === 'lead' ? `${p?.title ?? '专项'} · 负责人` : t.title;
  const q: QuestionView | undefined = qBy.get(t.key);
  const phase: string = t.progress?.phase ?? '';
  let sub: string;
  let since: number | undefined = t.updated_at;
  if (tone === 'waiting') {
    sub = q?.questions[0]?.question ? `要你定：${q.questions[0].question}` : '在等你';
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
  return { key: t.key, to: topicTo(t), kind, tone, title, sub, number: kind === 'topic' ? t.number ?? null : null, avatar: kind === 'lead' ? p?.avatar : undefined, since, plan };
}

export function statusGroups(a: Asks & { proposals?: TidyProposal[] }, snap: Snap, running: SnapshotTopic[]): StatusGroups {
  const qBy = new Map<string, QuestionView>(snap.questions.filter((q: QuestionView) => q.state === 'open').map((q: QuestionView) => [q.topic_key, q]));
  const halted: StatusRow[] = a.projects.map((p: SnapshotProject): StatusRow => ({
    key: `p:${p.key}`, to: `/projects/${encodeURIComponent(p.key)}`, kind: 'project', tone: 'stopped', title: p.title,
    sub: `停住了：${p.status_reason || '已自动暂停'}`, number: null, avatar: p.avatar, since: p.updated_at,
  }));
  const proposals: StatusRow[] = (a.proposals ?? []).map((p: TidyProposal): StatusRow => ({
    key: `tidy:${p.id}`, to: '/board', kind: 'tidy', tone: 'waiting', title: '整理专项',
    sub: `要你定：${p.headline || p.verb || '一条建议'}`, number: null, since: p.at || undefined,
  }));
  return {
    act: [
      ...a.waiting.map((t: SnapshotTopic) => row(t, 'waiting', snap, qBy)),
      ...proposals,
      ...a.stopped.map((t: SnapshotTopic) => row(t, 'stopped', snap, qBy)),
      ...halted,
      ...a.stuck.map((t: SnapshotTopic) => row(t, 'stuck', snap, qBy)),
    ],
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
