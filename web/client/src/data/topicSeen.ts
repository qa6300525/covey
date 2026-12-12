/** 已读意图（看过的乐观状态）：点进「有结果」话题、点进专项页（负责人代表整个专项的有结果）或在看板点「记为看过」后，
 *  Covey 回执与下一次同步回来之前，先按已看画，避免并发的 /api/snapshot 轮询或侧栏鼠标悬停冻结（sideHold.ts）把蓝点闪回来。
 *  只覆盖同一轮或更早的结果：一旦有新一轮结果回来（round 增加或 latest_job_id 变化），旧意图自动让位。纯函数，便于单测。 */
import type { SnapshotTopic } from '@shared/api.interface';

export const SEEN_INTENT_MS = 60000;

export type SeenTopicLike = Pick<
  SnapshotTopic,
  'key' | 'kind' | 'unseen' | 'tone' | 'round' | 'updated_at' | 'latest_job_id' | 'latest_key'
>;

export interface SeenIntent {
  round: number;
  updatedAt: number;
  latestId: string;
  token: string;
  wasTone?: string;
  t: number;
}

/** 标识一个话题当前这版结果的去重键：同一版结果只发一次 seen，新一轮结果回来后允许再次发 seen */
export const seenToken = (
  t: Pick<SnapshotTopic, 'round' | 'updated_at' | 'latest_job_id' | 'latest_key'>,
): string => `${t.round ?? 0}:${t.latest_job_id || t.latest_key || t.updated_at || 0}`;

/** 这条已读意图是否仍覆盖话题 t 当前展示的这一版结果；新一轮结果已到时返回 false */
export function seenCovers(
  t: Pick<SnapshotTopic, 'round' | 'updated_at' | 'latest_job_id' | 'latest_key'>,
  intent: SeenIntent,
): boolean {
  const round: number = t.round ?? 0;
  if (round > intent.round) return false;
  const id: string = t.latest_job_id || t.latest_key || '';
  if (intent.latestId && id) return id === intent.latestId;
  return (t.updated_at ?? 0) <= intent.updatedAt;
}

/** 能记为看过的：普通话题和专项负责人（它的 unseen 是整个专项的有结果） */
export const seenable = (t: Pick<SnapshotTopic, 'kind'>): boolean => t.kind === 'topic' || t.kind === 'lead';

/** 从当前话题快照构造一条已读意图；本来就不是未读结果时返回 null */
export function makeSeenIntent(t: SeenTopicLike, nowMs: number = Date.now()): SeenIntent | null {
  if (!seenable(t)) return null;
  if (!t.unseen && t.tone !== 'result') return null;
  return {
    round: t.round ?? 0,
    updatedAt: t.updated_at ?? 0,
    latestId: t.latest_job_id || t.latest_key || '',
    token: seenToken(t),
    wasTone: t.tone,
    t: nowMs,
  };
}

/** 把仍有效的已读意图叠到话题列表上：没有要改的就原样返回同一个数组引用 */
export function withSeenIntents<T extends SeenTopicLike>(
  topics: readonly T[],
  intents: ReadonlyMap<string, SeenIntent>,
  nowMs: number,
): readonly T[] {
  if (!intents.size) return topics;
  let changed = false;
  const out: T[] = topics.map((t: T) => {
    const i: SeenIntent | undefined = intents.get(t.key);
    if (!i || nowMs - i.t >= SEEN_INTENT_MS || !seenable(t)) return t;
    if (!t.unseen && t.tone !== 'result') return t;
    if (!seenCovers(t, i)) return t;
    changed = true;
    return {
      ...t,
      unseen: false,
      ...(t.tone === 'result' ? { tone: 'done' } : {}),
    };
  });
  return changed ? out : topics;
}

/** seen 请求失败或超时后回滚单个话题：只回滚仍停在同一版结果上的乐观已读 */
export function restoreSeenTopic<T extends SeenTopicLike>(t: T, intent: SeenIntent): T {
  if (!seenable(t) || t.unseen || !seenCovers(t, intent)) return t;
  return {
    ...t,
    unseen: true,
    ...(intent.wasTone ? { tone: intent.wasTone } : {}),
  };
}
