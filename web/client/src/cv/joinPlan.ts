// 把话题收进专项（project_join）和跨专项移动（project_move）：纯函数，单测在 scripts/join-plan.test.mjs。
// 桌面上把侧栏或专项一览页里的话题拖到专项上，手机上在话题页点「移到专项」再选专项；办成后快照里先把话题挂到目标专项下，等 Covey 推来新数据再以它为准。
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { isPeerTopic } from '@client/src/api/peer';

/** 拖话题时 dataTransfer 里的类型：放下时只认它 */
export const TOPIC_DRAG_TYPE = 'application/x-covey-topic';

/** Covey 不再收/移出话题的专项状态：做完、已取消（收起、停住的允许） */
const ENDED: ReadonlySet<string> = new Set<string>(['做完', '已取消']);

export const isEndedProject = (p: Pick<SnapshotProject, 'status'> | undefined): boolean =>
  !!p && ENDED.has(p.status);

const isRemoteTopic = (t: Pick<SnapshotTopic, 'key' | 'node'>): boolean =>
  isPeerTopic(t.key) || !!(t.node && t.node.trim());

/** 能拖起来收进专项的普通话题：没归专项、没归档、不是管家、不是副节点话题 */
export const joinable = (t: SnapshotTopic | undefined, butlerKey?: string | null): t is SnapshotTopic =>
  !!t && t.kind === 'topic' && !t.project_key && !t.archived && t.key !== butlerKey && !isRemoteTopic(t);

/** 能跨专项拖动的话题：普通话题、已在某个未结束的专项里、没归档、不是管家、不是副节点话题 */
export const movable = (
  t: SnapshotTopic | undefined,
  butlerKey?: string | null,
  projects?: readonly SnapshotProject[],
): t is SnapshotTopic => {
  if (!t || t.kind !== 'topic' || !t.project_key || t.archived || t.key === butlerKey || isRemoteTopic(t)) return false;
  if (projects) {
    const src: SnapshotProject | undefined = projects.find((x: SnapshotProject) => x.key === t.project_key);
    if (src && ENDED.has(src.status)) return false;
  }
  return true;
};

/** 话题 t 放进专项 p 为什么不行（显示在专项上）；能放是 ''。最后由 Covey 按记录再判一次，它说不行时原样告诉你。
 * allowMove=true 时允许跨专项移动（需来源与目标专项均未结束）。 */
export function joinBlock(
  t: SnapshotTopic,
  p: SnapshotProject,
  projects: readonly SnapshotProject[] = [],
  allowMove = false,
): string {
  if (p.is_steward) return '跟进委托不接收话题';
  if (isRemoteTopic(t)) return '数据机的话题不能收进本机专项';
  if (t.kind === 'lead') return '负责人话题不能收进专项';
  if (t.kind !== 'topic') return '管家的对话不能收进专项';
  if (t.project_key === p.key) return '已经在这个专项里';
  if (t.project_key) {
    const other: SnapshotProject | undefined = projects.find((x: SnapshotProject) => x.key === t.project_key);
    if (!allowMove) {
      return `已经在专项「${other?.title ?? '另一个专项'}」里，不能在专项之间移动`;
    }
    if (other && ENDED.has(other.status)) {
      return `来源专项「${other.title}」已经${other.status === '做完' ? '做完' : '取消'}了，不能移出`;
    }
  }
  if (t.archived) return '已归档的话题先取消归档';
  if (ENDED.has(p.status)) return `这个专项已经${p.status === '做完' ? '做完' : '取消'}了`;
  return '';
}

/** 刚收进或刚换专项、Covey 的新数据还没到的一条：目标专项、可选的来源专项（跨专项移动时有）、什么时候（毫秒） */
export interface PendingJoin {
  project: string;
  from?: string | null;
  at: number;
}

/** 刚收进/移动的话题最多先挂多久：Covey 回执前已推了新数据，通常一两秒就对上；万一没推到，过了这么久就照快照来 */
export const PENDING_MS = 120_000;

/** 去掉已经对上的（快照里话题已归目标专项）和过期的 */
export function settleJoins(snap: SnapshotResponse, pending: ReadonlyMap<string, PendingJoin>, now: number): Map<string, PendingJoin> {
  const out = new Map<string, PendingJoin>();
  const where = new Map<string, string | null>(snap.topics.map((t: SnapshotTopic) => [t.key, t.project_key]));
  for (const [key, j] of pending) {
    if (now - j.at > PENDING_MS || where.get(key) === j.project) continue;
    out.set(key, j);
  }
  return out;
}

/** 快照里把刚收进或刚移走的话题挂到目标专项下（并从来源专项摘除）：如果快照里的归属已变成别处，就不覆盖它 */
export function withJoins(snap: SnapshotResponse, pending: ReadonlyMap<string, PendingJoin>, now: number): SnapshotResponse {
  const live: [string, PendingJoin][] = [...pending].filter(([, j]: [string, PendingJoin]) => now - j.at <= PENDING_MS);
  if (!live.length) return snap;
  const movedTo = new Map<string, string>();
  const movedFrom = new Map<string, string>();
  const topics: SnapshotTopic[] = snap.topics.map((t: SnapshotTopic) => {
    const j: PendingJoin | undefined = live.find(([key]: [string, PendingJoin]) => key === t.key)?.[1];
    if (!j) return t;
    if (j.from) {
      if (t.project_key !== j.from) return t;
      movedFrom.set(t.key, j.from);
      movedTo.set(t.key, j.project);
      return { ...t, project_key: j.project };
    }
    if (t.project_key) return t;
    movedTo.set(t.key, j.project);
    return { ...t, project_key: j.project };
  });
  if (!movedTo.size) return snap;
  const projects: SnapshotProject[] = snap.projects.map((p: SnapshotProject) => {
    const remove: Set<string> = new Set<string>(
      [...movedFrom].filter(([, pk]: [string, string]) => pk === p.key).map(([key]: [string, string]) => key),
    );
    const add: string[] = [...movedTo]
      .filter(([key, pk]: [string, string]) => pk === p.key && !p.topic_keys.includes(key))
      .map(([key]: [string, string]) => key);
    if (!remove.size && !add.length) return p;
    const removedCount: number = p.topic_keys.filter((k: string) => remove.has(k)).length;
    const nextKeys: string[] = [...p.topic_keys.filter((k: string) => !remove.has(k)), ...add];
    const nextCount: number = Math.max(0, p.counts.topics - removedCount + add.length);
    return { ...p, topic_keys: nextKeys, counts: { ...p.counts, topics: nextCount } };
  });
  return { ...snap, topics, projects };
}

let pending: ReadonlyMap<string, PendingJoin> = new Map<string, PendingJoin>();

/** 记下刚收进或刚移动的一条（Covey 回了 done） */
export function addPendingJoin(topic: string, project: string, now: number = Date.now(), from?: string | null): void {
  const entry: PendingJoin = from ? { project, from, at: now } : { project, at: now };
  pending = new Map<string, PendingJoin>([...pending, [topic, entry]]);
}

/** 每次拿到快照都过一遍：先去掉已对上的、过期的，再把还没对上的挂上去 */
export function applyPendingJoins(snap: SnapshotResponse, now: number = Date.now()): SnapshotResponse {
  if (!pending.size) return snap;
  pending = settleJoins(snap, pending, now);
  return withJoins(snap, pending, now);
}
