/** 首屏本地快照取舍纯函数（T992 + v59 置顶保留）：留管家、负责人、要你处理、置顶的话题，其余按原顺序补满 */
import type { SnapshotTopic } from '@shared/api.interface';
import { isPinned } from './topicPins';

const HOT = new Set<string>(['等你', '在做', '停住']);

/** 话题留哪些：管家和负责人、要你处理（等你、在做、停住、没看过）、置顶的（v59）一律先留，剩下的按原来的顺序补满。顺序不变 */
export function pickTopics(topics: readonly SnapshotTopic[], max: number): SnapshotTopic[] {
  if (topics.length <= max) return [...topics];
  const must: boolean[] = topics.map(
    (t: SnapshotTopic) => t.kind !== 'topic' || HOT.has(t.state) || t.unseen || t.tone === 'running' || t.tone === 'stuck' || isPinned(t),
  );
  let room: number = max - must.filter(Boolean).length;
  const keep: boolean[] = must.map((m: boolean) => {
    if (m) return true;
    if (room > 0) {
      room -= 1;
      return true;
    }
    return false;
  });
  const out: SnapshotTopic[] = topics.filter((_t: SnapshotTopic, i: number) => keep[i]);
  return out.length > max ? out.slice(0, max) : out;
}
