/** 改名（v60）还没推回来时先按改的画：侧栏被鼠标冻住画旧快照时（sideHold.ts），自己刚改的名字也马上出现。纯函数，单测在 scripts/topic-pins.test.mjs。
 *  key -> 这次改的结果：title 新名字（"" 是恢复自动标题，那个标题只有 Covey 知道，不盖），t 改的时刻（毫秒）；RENAME_MS 以后不再盖 */
import type { SnapshotTopic } from '@shared/api.interface';

export interface RenameIntent {
  title: string;
  t: number;
}
export const RENAME_MS = 60000;

export function withRenameIntents<T extends Pick<SnapshotTopic, 'kind' | 'key' | 'title' | 'title_custom'>>(topics: readonly T[], intents: ReadonlyMap<string, RenameIntent>, nowMs: number): readonly T[] {
  if (!intents.size) return topics;
  let changed = false;
  const out: T[] = topics.map((t: T) => {
    const i: RenameIntent | undefined = intents.get(t.key);
    if (!i || !i.title || nowMs - i.t >= RENAME_MS || t.kind !== 'topic' || (t.title === i.title && t.title_custom)) return t;
    changed = true;
    return { ...t, title: i.title, title_custom: true };
  });
  return changed ? out : topics;
}
