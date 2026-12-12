/* 编号 → 话题的小表（T1081 topicIndexStore）：正文里的 T12 链到那个话题。以前每段 Markdown 都订阅整份快照、各自建一张 959 项的表，
 * 快照一变（Covey 每推一批）所有 Markdown 重新解析。现在只在“编号:key”的集合变了（新编号的话题出现、话题没了）时才换一张新表，
 * 其余时候 Markdown 不重画。 */
import { create } from 'zustand';
import type { SnapshotTopic } from '@shared/api.interface';

export interface TopicIndex {
  /** “编号:key”排好序连起来：表的版本，Markdown 的渲染缓存按它分 */
  sig: string;
  byNumber: ReadonlyMap<number, string>;
}

const EMPTY: TopicIndex = { sig: '', byNumber: new Map<number, string>() };
export const useTopicIndexStore = create<TopicIndex>(() => EMPTY);

/** 话题编号的签名：普通话题里有编号的 */
export function topicSig(topics: readonly SnapshotTopic[]): { sig: string; pairs: [number, string][] } {
  const pairs: [number, string][] = [];
  for (const t of topics) if (t.number !== null && t.number !== undefined && t.kind === 'topic') pairs.push([t.number, t.key]);
  pairs.sort((a: [number, string], b: [number, string]) => a[0] - b[0] || (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  return { sig: pairs.map((p: [number, string]) => `${p[0]}:${p[1]}`).join(','), pairs };
}

let lastTopics: readonly SnapshotTopic[] | null = null;
/** 快照到了：话题数组换了才算签名，签名变了才换表 */
export function syncTopicIndex(topics: readonly SnapshotTopic[] | undefined): void {
  if (!topics || topics === lastTopics) return;
  lastTopics = topics;
  const { sig, pairs } = topicSig(topics);
  if (sig === useTopicIndexStore.getState().sig) return;
  useTopicIndexStore.setState({ sig, byNumber: new Map<number, string>(pairs) });
}
