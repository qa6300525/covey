/* 话题页的保活槽和“去回答”第 0 帧（T1081 三期）用到的纯函数；单测在 scripts/sensitivity.test.mjs */
import type { QuestionView } from '@shared/api.interface';
import { isOpenQuestion } from '@shared/topicView';

/** 一个路径是不是话题页（/topics/<key>，不含话题列表 /topics）：保活池里最近一个话题槽认它 */
export const isTopicPath = (pathname: string): boolean => /^\/topics\/[^/]+$/u.test(pathname);

/** 话题 key 从路径里取（不用 useParams）：话题页在保活池里，藏着时路由已经换到别处，useParams 会跟着变成空；
 *  保活池给它的位置是它离开时的那一个（冻住），按位置取才稳 */
export function topicKeyOf(pathname: string): string {
  const m: RegExpExecArray | null = /^\/topics\/([^/]+)/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

/** 仅当路径确实属于 /topics/<非空key> 且线上快照与轮次接口均确认不存在时，才判为缺失话题并允许回看板或清冷启路径。 */
export function shouldTreatTopicMissing(o: {
  pathname: string;
  hasTopic: boolean;
  snapReady: boolean;
  snapLive: boolean;
  fetchWanted: boolean;
  turnsLoading: boolean;
  turnsError: boolean;
  hasTurnsTopic: boolean;
}): boolean {
  const key: string = topicKeyOf(o.pathname);
  return Boolean(key && o.snapReady && o.snapLive && !o.hasTopic && !o.fetchWanted && !o.turnsLoading && (o.turnsError || !o.hasTurnsTopic));
}

/** 这个话题有没有开着的题（快照里的，不等轮次接口）：有就第 0 帧先画问题卡 */
export const hasOpenAsk = (questions: readonly Pick<QuestionView, 'topic_key' | 'state'>[] | undefined, key: string): boolean =>
  !!key && !!questions?.some((q) => q.topic_key === key && q.state === 'open');

/** 地址里带了要定位的那一轮（?seq=、?turn=、?collab=，搜索结果、记忆“查看原文”、协作链接）：进页时不“先只画问题卡”（T1120 F1） */
export function hasDeepLink(search: string): boolean {
  const p = new URLSearchParams(search);
  return p.has('seq') || p.has('turn') || p.has('collab');
}

/** 移除 URL 中已消费的一次性深链参数（如 seq、turn、collab、switch），保留其余查询参数与锚点；无需改动时返回 null */
export function stripOneShotSearchParams(
  loc: { pathname: string; search: string; hash: string },
  keys: readonly string[],
): string | null {
  if (!loc.search) return null;
  const params = new URLSearchParams(loc.search);
  let changed = false;
  for (const k of keys) {
    if (params.has(k)) {
      params.delete(k);
      changed = true;
    }
  }
  if (!changed) return null;
  const nextSearch: string = params.toString();
  return `${loc.pathname}${nextSearch ? `?${nextSearch}` : ''}${loc.hash}`;
}

/** 话题 ?seq= 定位补拉是否允许发起：只有当前未在请求、未因失败/空结果/无推进停拉且存在更早轮次时才补拉 */
export function canFetchTopicForLocate(p: {
  room: boolean;
  older: boolean;
  earliestSeq: number | null;
  wantSeq: number;
  fetchingFor: string;
  stoppedFor: string;
  seqId: string;
}): boolean {
  if (p.room || !p.older || p.earliestSeq === null) return false;
  if (p.wantSeq >= p.earliestSeq) return false;
  return p.fetchingFor !== p.seqId && p.stoppedFor !== p.seqId;
}

/** 话题 ?seq= 补拉一次结束后判断是否应停止该次定位的继续重拉：失败、空结果或最早轮序号未往前推进即立即停止 */
export function shouldStopTopicLocateFetch(
  status: 'loaded' | 'empty' | 'error',
  earliestSeqBefore: number | null,
  earliestSeqAfter: number | null,
): boolean {
  if (status !== 'loaded') return true;
  if (earliestSeqBefore !== null && earliestSeqAfter !== null && earliestSeqAfter >= earliestSeqBefore) {
    return true;
  }
  return false;
}

/** 进一个话题时第 0 帧要不要先只画问题卡：有开着的题、而且地址里没带要定位的那一轮 */
export const enterHold = (asking: boolean, search: string): boolean => asking && !hasDeepLink(search);

/** 深链定位（?seq=、?collab=）这一次该做什么（Conversation 的两个定位 effect 共用）：
 *  wait 是还不能定位（第 0 帧只画问题卡的那一帧、轮次还没到）：不记成“定位过”，放开后再来；
 *  scroll 是目标已画出来，滚过去；expand 是在窗口外更早的组里，放大窗口；
 *  reveal 是目标已在当前窗口内但藏在折叠动态组中尚未挂载 DOM，需先展开动态组再滚动；
 *  fetch 是还没取到，往前取；none 是找不到也没法取 */
export type LocateAction = 'wait' | 'scroll' | 'expand' | 'reveal' | 'fetch' | 'none';
export function locateAction(o: { hold: boolean; loaded: boolean; found: boolean; groupIndex: number; start: number; canFetchOlder: boolean }): LocateAction {
  if (o.hold || !o.loaded) return 'wait';
  if (o.found) return 'scroll';
  if (o.groupIndex >= 0 && o.groupIndex < o.start) return 'expand';
  if (o.groupIndex >= 0 && o.groupIndex >= o.start) return 'reveal';
  if (o.groupIndex < 0 && o.canFetchOlder) return 'fetch';
  return 'none';
}

/** 问题卡用哪张题：第 0 帧只画问题卡时先用快照里这个话题开着的那张（轮次缓存可能是冷启从本地恢复的旧数据，
 *  里面的题已经答过了或是空的）；平时轮次取到了用轮次里的（它通常最新），没取到（或是上一个话题的占位）、
 *  或轮次里那张已被更新的快照判了过期（turnsStale，见 answeredElsewhere），用快照里的 */
export function pickQuestion<Q>(o: { hold: boolean; turnsReady: boolean; turnsStale?: boolean; fromTurns: Q | null | undefined; fromSnap: Q | null }): Q | null {
  if (o.hold && o.fromSnap) return o.fromSnap;
  if (o.turnsReady && !o.turnsStale) return o.fromTurns ?? null;
  return o.fromSnap;
}

/**
 * 轮次里还开着的这道题，是不是已经在别处答完了（飞书上、另一个页面）而轮次接口那份还没跟上：轮次要等下一次拉取，
 * 快照通常先到，这段时间问题卡不该还挂着让人再选一次。要有把握才算：快照是线上取到的（冷启本地那份只存了一部分题），
 * 快照里这个话题的版本（Bridge 读盘时刻的单调 ver）比轮次接口那份新，快照里这个话题开着的题没有它，
 * 而且不是本页正在交的那道（交卷期间快照叠加先把它去掉了，卡要留着显示提交中）。版本缺失（旧服务端）一律不算。
 * 轮次正在拉（fetching）时也不算：快照里题的变化会立刻触发补拉，等它回来就是准的；本页点了“不处理”、
 * 快照先把操作收掉时，这样“已暂不处理，等待刷新”那张卡不会先闪掉再换成“撤销”那一行。
 */
export function answeredElsewhere(
  q: { token: string; state?: string | null } | null | undefined,
  o: { snapLive: boolean; fetching: boolean; snapTopicVer: number | undefined; turnsTopicVer: number | undefined; snapOpen: readonly { token: string }[]; answering: readonly string[] },
): boolean {
  if (!q || !isOpenQuestion(q) || !o.snapLive || o.fetching) return false;
  const snapVer: number = o.snapTopicVer ?? 0;
  const turnsVer: number = o.turnsTopicVer ?? 0;
  if (snapVer <= 0 || turnsVer <= 0 || snapVer <= turnsVer) return false;
  if (o.answering.includes(q.token)) return false;
  return !o.snapOpen.some((s: { token: string }) => s.token === q.token);
}

/** 滚距顶部不超过该像素时自动续载更早对话 */
export const AUTO_LOAD_TOP_PX = 280;
/** 单次停在顶部区内最多连续自动续载次数，防止连续多页被折成极短内容时无限连拉 */
export const AUTO_CHAIN_MAX = 3;

/** 计算对话末屏窗口的起始下标：未读分界线存在时至少保留其上方 2 组 */
export function computeFeedStart(groupsLen: number, win: number, lineIdx: number): number {
  return Math.max(0, Math.min(groupsLen - win, lineIdx >= 0 ? lineIdx - 2 : Infinity));
}

/**
 * 回底裁剪的新起点，按留下的像素高度定，不按组数：组数和高度对不上（几十条动态折成一行 36px 的动态组），
 * 只按组数裁回基线会把内容裁得比顶部续载区还矮，停在底部时 scrollTop 落进 AUTO_LOAD_TOP_PX，下一帧又自动扩回去，
 * 1.5 秒后再裁，来回跳个不停。
 *
 * 从按组数算的基线起点 baseStart 往前挪，直到留下的内容停在底部时，scrollTop 比续载区还高出一屏；挪到不比现在的起点
 * start 靠后，就是裁不了，返回 null。tops[i] 是第 i 组在滚动内容里的上沿；折进动态组、没单独画出来的组是 null，
 * 按它后面第一个画出来的组算（少算了动态组那一行，偏向少裁）。
 */
export function trimStartByHeight(p: { start: number; baseStart: number; tops: readonly (number | null)[]; height: number; client: number }): number | null {
  if (p.client <= 0) return null;
  const need: number = p.client * 2 + AUTO_LOAD_TOP_PX;
  let below: number | null = null;
  const at: (number | null)[] = new Array<number | null>(p.tops.length).fill(null);
  for (let i = p.tops.length - 1; i >= 0; i -= 1) {
    below = p.tops[i] ?? below;
    at[i] = below;
  }
  for (let i = Math.min(p.baseStart, p.tops.length - 1); i > p.start; i -= 1) {
    const top: number | null = at[i];
    if (top !== null && p.height - top >= need) return i;
  }
  return null;
}

/**
 * 回底裁剪还要等多久（毫秒，0 是现在就裁）：要你停手、滚动停稳满 idle 才裁。裁的那一下会把窗口收短再贴底，
 * 手指还在底部附近拖、或者惯性还在走的时候裁，内容会从手指下突然跳到底。quiet：离你最后一次动手或滚动过了多少毫秒
 */
export const trimWait = (quiet: number, idle: number): number => Math.max(0, idle - quiet);

/** 判断首帧把窗口扩到 targetWin 时，起始下标是否真会往前推；不变时不得记录 grow 锚点，避免永久锁死自动续载 */
export function willWindowExpandStart(groupsLen: number, currentWin: number, targetWin: number, lineIdx: number): boolean {
  const curStart: number = computeFeedStart(groupsLen, currentWin, lineIdx);
  if (curStart <= 0) return false;
  const nextStart: number = computeFeedStart(groupsLen, Math.max(currentWin, targetWin), lineIdx);
  return nextStart < curStart;
}

/** 深链定位动作是否为终态（已滚到目标或确认找不到目标）：终态不再阻塞顶部自动续载 */
export function isLocateTerminal(act: LocateAction): boolean {
  return act === 'scroll' || act === 'none';
}

export type OlderBannerKind = 'hidden' | 'loading' | 'error' | 'more-capped' | 'more' | 'end';

/** 对话顶部「载入更早的对话」提示区状态：只要还有更早历史且未加载中，始终提供轻量手动文字按钮作兜底入口。
 *  这一屏里出现过续载条（seen）、往上载到了最早一轮时换成同样高的「已经是最早的对话」（end），不直接拿掉：
 *  这时你多半正停在最顶上（scrollTop 接近 0），条一拿掉下面整段往上跳它那么高，滚动位置没法再往上补 */
export function olderBannerState(p: {
  loaded: boolean;
  canEarlier: boolean;
  hold: boolean;
  fetchingOlder: boolean;
  olderError: boolean;
  autoCapped: boolean;
  seen?: boolean;
}): OlderBannerKind {
  if (!p.loaded || p.hold) return 'hidden';
  if (!p.canEarlier) return p.seen ? 'end' : 'hidden';
  if (p.fetchingOlder) return 'loading';
  if (p.olderError) return 'error';
  return p.autoCapped ? 'more-capped' : 'more';
}

export function shouldAutoLoadOlder(p: {
  paneActive: boolean;
  hold: boolean;
  loaded: boolean;
  restored: boolean;
  canEarlier: boolean;
  fetchingOlder: boolean;
  olderError: boolean;
  scrollTop: number;
  clientHeight: number;
  autoChain: number;
  hasPendingJump: boolean;
}): boolean {
  if (!p.paneActive || p.hold || !p.loaded || !p.restored) return false;
  if (!p.canEarlier || p.fetchingOlder || p.olderError || p.hasPendingJump) return false;
  if (p.clientHeight <= 0 || p.autoChain >= AUTO_CHAIN_MAX) return false;
  return p.scrollTop <= AUTO_LOAD_TOP_PX;
}
