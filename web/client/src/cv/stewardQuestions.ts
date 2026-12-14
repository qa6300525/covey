import type { AnsweredReviewSource, QuestionView, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';

export const STEWARD_NOTE_MAX = 2;

/** 与后端 covey/app/steward.py ROOM_PROGRESS 严格对齐的预置进度短语 */
export const STEWARD_NOTE_PRESETS = [
  '正常推进',
  '按计划推进',
  '稳步推进',
  '本周内收口',
  '周五前交付',
  '盯紧进度',
  '及时反馈进展',
  '有风险及时提醒',
] as const;

const PRESET_SET = new Set<string>(STEWARD_NOTE_PRESETS);

/** 过滤并按顺序拼装最多两条预置进度短语，空选返回空串 */
export function formatStewardNotes(notes: readonly string[]): string {
  const picked: string[] = [];
  for (const item of notes) {
    if (PRESET_SET.has(item) && !picked.includes(item)) {
      picked.push(item);
      if (picked.length >= STEWARD_NOTE_MAX) break;
    }
  }
  return picked.join('、');
}

export function stewardPath(projectKey: string): string {
  return `/steward?id=${encodeURIComponent(projectKey)}`;
}

export function stewardRole(
  q: Pick<QuestionView, 'steward'>,
  snap?: Pick<SnapshotResponse, 'steward_name'>,
): string {
  return snap?.steward_name?.trim() || q.steward?.name?.trim() || '幕僚长';
}

export function stewardSceneHref(
  topicKey: string,
  source: Pick<AnsweredReviewSource, 'project_key' | 'lead'>,
): string {
  return source.lead
    ? `/projects/${encodeURIComponent(source.project_key)}`
    : `/topics/${encodeURIComponent(topicKey)}`;
}

export function stewardSourceLabel(
  topicKey: string,
  source: Pick<AnsweredReviewSource, 'project_name' | 'lead'>,
  topics?: readonly SnapshotTopic[],
): string {
  const project = source.project_name || '原专项';
  if (source.lead) return `${project} · 负责人`;
  const t = topics?.find((x) => x.key === topicKey);
  const origin = t?.number ? `T${t.number}` : t?.title || '成员话题';
  return `${project} · ${origin}`;
}

/** 已被幕僚长接管并处于待拍板（open）的原现场 topic_key 集合，用于原专项防双计 */
export function stewardTakenKeys(questions: readonly QuestionView[] | undefined): Set<string> {
  const out = new Set<string>();
  for (const q of questions ?? []) {
    if (q.state === 'open' && q.steward) out.add(q.topic_key);
  }
  return out;
}

/** 筛选幕僚长名下待拍板的问题（可按委托 id 过滤），按提问时间升序 */
export function stewardPendingQuestions(
  snap: Pick<SnapshotResponse, 'questions'>,
  stewardId?: string,
): QuestionView[] {
  return (snap.questions ?? [])
    .filter((q) => q.state === 'open' && !!q.steward && (!stewardId || q.steward.id === stewardId))
    .sort((a, b) => (a.asked_at ?? 0) - (b.asked_at ?? 0));
}
