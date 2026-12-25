import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { movable } from './joinPlan';

export function splitReason(p: SnapshotProject, t: SnapshotTopic): string {
  if (t.project_key !== p.key || t.kind !== 'topic') return '不属于这个专项';
  if (p.checklist_topic_keys?.includes(t.key)) return '仍关联未完成的目标检查表，请先完成或改派';
  if (t.archived) return '已归档，请先取消归档';
  if (!movable(t, null, [p])) return '当前不能拆出这个话题';
  return '';
}

/** 只生成给当前负责人的草稿。确认前按最新快照重新核对所有成员，不允许部分提交。 */
export function branchDraft(
  p: SnapshotProject, topics: SnapshotTopic[], keys: string[], title: string, goal: string,
): string {
  if (!keys.length || new Set(keys).size !== keys.length || !title.trim() || !goal.trim()
    || title.length > 40 || goal.length > 2000 || p.is_steward || p.expired) return '';
  const byKey = new Map(topics.map((t) => [t.key, t]));
  const ids: string[] = [];
  for (const key of keys) {
    const t = byKey.get(key);
    if (!t || splitReason(p, t)) return '';
    ids.push(t.number ? `T${t.number}` : t.key);
  }
  if (new Set(ids).size !== ids.length) return '';
  const args = { title: title.trim(), goal: goal.trim(), why: '这些话题有独立的目标和完成标准，需要单独跟进。', topics: ids };
  return [
    '请从本专项拆出新专项。先核对所有话题仍属于本专项，且没有关联未完成的目标检查表。',
    '如有变化，停止并说明原因。核对通过后，仅调用一次 project_branch，按以下参数一起拆出全部话题。不要逐条移动。',
    '保留分支和 worktree，不中断任务，不重选工作区。请回报实际归属。',
    JSON.stringify(args, null, 2),
  ].join('\n');
}
