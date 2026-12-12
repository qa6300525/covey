/** 置顶（v59）：用户在网页侧栏钉住的话题。纯函数，单测在 scripts/topic-pins.test.mjs。
 *  只有普通话题（kind=topic）能置顶，Covey 推来的话题条目带 pinned_at（什么时候置顶的，秒）；置顶区按它从早到晚排，
 *  新置顶的排最后、已有的不挪。不设置顶数量上限，侧栏超过 PIN_SHOWN 个时其余折起来。 */
import type { SnapshotTopic } from '@shared/api.interface';

export const PIN_SHOWN = 5;
export const PIN_UNDO_MS = 5000;

export interface PinToastPlan {
  kind: 'success' | 'message';
  title: string;
  description?: string;
  duration: number;
  undo: { pinned: boolean; at?: number };
}

/** 置顶与取消置顶的提示及 5 秒即时撤销方案；点击「撤销」本身触发的反向操作不再弹第二次提示 */
export function pinToastPlan({
  name,
  pinned,
  at,
  wasPinnedAt,
  fromUndo = false,
  desktop = true,
  desktopDescription = '在侧栏最上面的「置顶」里',
  mobileDescription = '在列表最上面的「置顶」里',
}: {
  name: string;
  pinned: boolean;
  at?: number;
  wasPinnedAt?: number;
  fromUndo?: boolean;
  desktop?: boolean;
  desktopDescription?: string;
  mobileDescription?: string;
}): PinToastPlan | null {
  if (fromUndo) return null;
  if (!pinned && typeof wasPinnedAt === 'number') {
    return {
      kind: 'message',
      title: `已取消置顶：${name}`,
      duration: PIN_UNDO_MS,
      undo: { pinned: true, at: wasPinnedAt },
    };
  }
  if (pinned && at === undefined) {
    return {
      kind: 'success',
      title: `已置顶：${name}`,
      description: desktop ? desktopDescription : mobileDescription,
      duration: PIN_UNDO_MS,
      undo: { pinned: false },
    };
  }
  return null;
}

export const isPinned = (t: Pick<SnapshotTopic, 'kind' | 'pinned_at'>): boolean =>
  t.kind === 'topic' && typeof t.pinned_at === 'number' && t.pinned_at > 0;

/** 置顶的话题，从早到晚（同一秒的按 key，顺序稳定） */
export function pinnedTopics<T extends Pick<SnapshotTopic, 'kind' | 'pinned_at' | 'key'>>(topics: readonly T[]): T[] {
  return topics
    .filter(isPinned)
    .sort((a: T, b: T) => (a.pinned_at as number) - (b.pinned_at as number) || a.key.localeCompare(b.key));
}

/** 侧栏置顶区画几行：不超过 PIN_SHOWN + 1 个就全画（只多一个不折），否则画 PIN_SHOWN 个、其余折成“其余 N 个置顶”；open 是展开了 */
export const pinsShown = (total: number, open: boolean): number => (open || total <= PIN_SHOWN + 1 ? total : PIN_SHOWN);

/** 点了置顶、取消置顶，Covey 还没推回来（或侧栏正被鼠标冻住画旧快照，sideHold.ts）时，先按点的画：key -> 这次点的结果。
 *  at 是置顶时间（秒），t 是点的时刻（毫秒）；INTENT_MS 以后不再盖（那时同步早到了，或已经退回），失败的由调用方去掉 */
export interface PinIntent {
  pinned: boolean;
  at: number;
  t: number;
}
export const INTENT_MS = 60000;

/** 把还作数的点击叠到话题上：没有要盖的就原样返回同一个数组（侧栏的 memo 不失效） */
export function withPinIntents<T extends Pick<SnapshotTopic, 'kind' | 'pinned_at' | 'key'>>(topics: readonly T[], intents: ReadonlyMap<string, PinIntent>, nowMs: number): readonly T[] {
  if (!intents.size) return topics;
  let changed = false;
  const out: T[] = topics.map((t: T) => {
    const i: PinIntent | undefined = intents.get(t.key);
    if (!i || nowMs - i.t >= INTENT_MS || t.kind !== 'topic' || isPinned(t) === i.pinned) return t;
    changed = true;
    if (i.pinned) return { ...t, pinned_at: i.at };
    const rest: T = { ...t };
    delete rest.pinned_at;
    return rest;
  });
  return changed ? out : topics;
}
