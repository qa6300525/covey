/** 群里的话题（v61，docs/web.md「数据约定 v61」，UI 拍板 U36：样张 A）：群里 @ 机器人开的话题带 chat（哪个群）、started_by（谁开的）、
 *  ops（网页能做的操作）。侧栏、手机「话题」页单独一节「群聊」，一个群一行；要你处理、在做里照样有它们，第二行写“# 群名”；
 *  同事开的不算进要你处理（同事的题同事答）。纯函数，单测在 scripts/groups.test.mjs。 */
import type { SnapshotTopic, TopicChat } from '@shared/api.interface';
import { compareTopicsByRecent } from './topicSelectors';

/** 群名，不知道时写“群聊” */
export const groupName = (c: Pick<TopicChat, 'name'> | undefined | null): string => (c?.name || '').trim() || '群聊';

/** 第二行灰字前面的那一截：“# 群名”（私聊的话题是空串） */
export const groupTag = (t: Pick<SnapshotTopic, 'chat'>): string => (t.chat ? `# ${groupName(t.chat)}` : '');

/** 第二行灰字：群话题前面加“# 群名 · ” */
export const withGroup = (t: Pick<SnapshotTopic, 'chat'>, sub: string): string => (t.chat ? [groupTag(t), sub].filter(Boolean).join(' · ') : sub);

/** 群里的同事开的话题：不算进要你处理 */
export const byMember = (t: Pick<SnapshotTopic, 'chat' | 'started_by'>): boolean => !!t.chat && t.started_by?.by === 'member';

/** 谁开的：“你发起”“张三发起”（名字不知道写“群成员发起”）；私聊的、没记下的为空串 */
export function starterWords(t: Pick<SnapshotTopic, 'chat' | 'started_by'>): string {
  if (!t.chat || !t.started_by) return '';
  return t.started_by.by === 'owner' ? '你发起' : `${(t.started_by.name || '').trim() || '群成员'}发起`;
}

/** 话题页页头那一截：“# 群名 · 张三发起” */
export const groupLine = (t: Pick<SnapshotTopic, 'chat' | 'started_by'>): string => [groupTag(t), starterWords(t)].filter(Boolean).join(' · ');

/** 机器人已经不在该群：网页仅允许看和本地整理（置顶、改名、记为看过） */
export const isLeftGroup = (t: Pick<SnapshotTopic, 'chat'> | undefined | null): boolean => !!t?.chat?.left;

/** 外部直答话题（别人私聊或群里通过 /agent 触发，仅支持受控查看与停止） */
export const isOutsideTopic = (t: Pick<SnapshotTopic, 'outside'> | undefined | null): boolean => Boolean(t?.outside);

/** 外部直答话题来源会话名（未知返回空串） */
export const outsideTopicTitle = (t: Pick<SnapshotTopic, 'outside'> | undefined | null): string =>
  (t?.outside?.title || '').trim();

/** 网页对这个话题能不能做 kind（发件的 kind）：话题没给 ops（私聊、活跃群话题、旧 Covey）就是都能做 */
export const topicAllows = (t: Pick<SnapshotTopic, 'ops'> | undefined | null, kind: string): boolean => !t?.ops || t.ops.includes(kind);

/** 退群话题在网页上不能发言时输入框换成的那句 */
export const READONLY_WORDS = '机器人已不在该群，这个话题现在只能看和整理（置顶、改名、记为看过）';

/** 按话题类型生成只读原因说明 */
export const readonlyWords = (t: Pick<SnapshotTopic, 'chat' | 'outside' | 'ops'> | undefined | null): string => {
  if (t?.outside) {
    const src: string = outsideTopicTitle(t);
    const canStop: boolean = topicAllows(t, 'stop');
    const tail: string = canStop ? '网页上仅支持查看进度与停止' : '网页上仅支持查看进度';
    return src ? `来自「${src}」的外部直答话题，${tail}` : `来自外部会话的直答话题，${tail}`;
  }
  return isLeftGroup(t) ? READONLY_WORDS : '当前话题在网页上暂只支持查看和整理';
};

/** 侧栏、手机话题页「群聊」一节的一个群 */
export interface SideGroup {
  key: string;
  name: string;
  space: TopicChat['space'];
  open_url: string;
  left: boolean;
  topics: SnapshotTopic[];
  /** 要紧的数：等你、停住了（用户开的才算，同要你处理）；在做；同事开的 */
  waiting: number;
  stopped: number;
  running: number;
  /** 最近活动（秒，排先后用：在跑的话题每次同步都变，不拿它排，调用方给 steadyAt） */
  steady: number;
}

/** 所有群话题按群分好：要紧的群（有等你、停住）在前，再是有在做的，其余按最近活动；群里的话题按最近排。
 *  waits / stops / runs / steadyAt 由调用方给（侧栏、手机页各自的口径：lib.ts isWaiting、projectData.ts stoppedSet、isRunning、steadyAt） */
export function sideGroups(
  topics: readonly SnapshotTopic[],
  waits: (t: SnapshotTopic) => boolean,
  stops: (t: SnapshotTopic) => boolean,
  runs: (t: SnapshotTopic) => boolean,
  steadyAt: (t: SnapshotTopic) => number,
): SideGroup[] {
  const by = new Map<string, SideGroup>();
  for (const t of topics) {
    if (t.kind !== 'topic' || !t.chat) continue;
    let g: SideGroup | undefined = by.get(t.chat.key);
    if (!g) {
      g = { key: t.chat.key, name: groupName(t.chat), space: t.chat.space, open_url: t.chat.open_url ?? '', left: !!t.chat.left,
            topics: [], waiting: 0, stopped: 0, running: 0, steady: 0 };
      by.set(t.chat.key, g);
    }
    g.topics.push(t);
    if (!byMember(t) && waits(t)) g.waiting += 1;
    else if (!byMember(t) && stops(t)) g.stopped += 1;
    if (runs(t)) g.running += 1;
    g.steady = Math.max(g.steady, steadyAt(t));
    if (t.chat.name && g.name === '群聊') g.name = t.chat.name;
  }
  const rank = (g: SideGroup): number => (g.waiting || g.stopped ? 0 : g.running ? 1 : 2);
  const out: SideGroup[] = [...by.values()];
  for (const g of out) g.topics.sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b));
  return out.sort((a: SideGroup, b: SideGroup) => rank(a) - rank(b) || b.steady - a.steady || a.key.localeCompare(b.key));
}

/** 一个群名字后面的数：有等你、停住写它们的和（状态色），否则有在做写在做的个数（灰），都没有不写（同侧栏专项名后面的数） */
export function groupCount(g: Pick<SideGroup, 'waiting' | 'stopped' | 'running'>): { n: number; loud: boolean } | null {
  if (g.waiting || g.stopped) return { n: g.waiting + g.stopped, loud: true };
  if (g.running) return { n: g.running, loud: false };
  return null;
}

/** 一个群下面那行灰字（手机「群聊」一节）：“T12 等你 · T11 在做”，没有要紧的就写最近一个话题的 T 号和状态词；同事开的写谁开的 */
export function groupSub(g: SideGroup, wordOf: (t: SnapshotTopic) => string, hot: (t: SnapshotTopic) => boolean): string {
  const shown: SnapshotTopic[] = g.topics.filter(hot).slice(0, 3);
  const list: SnapshotTopic[] = shown.length ? shown : g.topics.slice(0, 1);
  return list.map((t: SnapshotTopic) => [t.number ? `T${t.number}` : t.title, wordOf(t), byMember(t) ? starterWords(t) : ''].filter(Boolean).join(' ')).join(' · ');
}

/** 群的话题列表页（手机、电脑都是「话题」页带 group）：/topics?group=<key> */
export const groupTo = (key: string): string => `/topics?group=${encodeURIComponent(key)}`;
