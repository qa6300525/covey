/**
 * 对话区跟随到底（T603）：在做的一轮持续刷新时，新内容贴底；你往上翻就不再拉你回去。
 *
 * 纯函数，不碰 DOM：Conversation.tsx 把滚动区的数字和“你做了什么”喂进来，按结果滚动、收起或展开总览。
 * 防回归：scripts/scroll-follow.test.mjs。
 *
 * 规则：
 * - 跟随时（follow），新内容来了程序把滚动区拉到底；这次滚动是程序自己的（ownTop），不算你滚的。
 * - 你表示要往上看（滚轮向上、触控板往上推、手指往下拖、↑ / PageUp / Home）马上停止跟随，不等滚过一段距离。
 * - 你自己滚（含拖滚动条）往下回到底部附近（NEAR_BOTTOM 以内）再恢复跟随；点「回到最新」也恢复。
 * - 话题页的总览只跟你滚的走：你往下滚收起（内容多出不到 COMPACT_ROOM 不收），滚到顶、或在顶上还往上滚时展开；程序的滚动不动它。
 */

export const NEAR_BOTTOM = 80;
/** 你往下滚过这么多才收起总览 */
const COMPACT_AFTER = 24;
/**
 * 内容比滚动区多出这么多才收起总览：总览收起约省 200px，多出的不够时一收起就全放得下、滚动区滚不动，
 * 浏览器把 scrollTop 夹回 0，又被当成“滚到顶”展开，来回跳
 */
const COMPACT_ROOM = 240;
/** 离顶这么近算在顶上 */
const AT_TOP = 4;

export interface Metrics {
  /** scrollTop */
  top: number;
  /** scrollHeight */
  height: number;
  /** clientHeight */
  client: number;
}

export interface Follow {
  follow: boolean;
  /** 上一次滚动事件时的 scrollTop */
  lastTop: number;
  /** 程序刚把 scrollTop 设成的值，等它的滚动事件来了认出来；没有就是 null */
  ownTop: number | null;
  /** 点了「回到最新」、正平滑滚过去：途中的滚动事件不打断跟随 */
  homing: boolean;
  /** 你连续往下滚了多少，够 COMPACT_AFTER 就收起总览 */
  downBy: number;
}

/** 一次滚动是谁滚的：程序自己设的（own）、你滚的（user）、别的（内容变短被夹回、滚动锚定等） */
export type Cause = 'own' | 'user' | 'other';
type Overview = 'compact' | 'expand' | null;
export interface Step {
  s: Follow;
  cause: Cause;
  overview: Overview;
}

export const distance = (m: Metrics): number => Math.max(0, m.height - m.top - m.client);
const atBottom = (m: Metrics): boolean => distance(m) <= 1;

export const start = (follow: boolean, top: number = 0): Follow => ({ follow, lastTop: top, ownTop: null, homing: false, downBy: 0 });

/**
 * 你在滚动区里做了一个有方向的动作（滚轮、触控板、手指拖、翻页键），在它滚起来之前。
 * up：停止跟随；已经在顶上（或根本滚不动）时展开总览，否则收起后滚不动就再也展不开。
 * down：已经在底（滚不动了）就恢复跟随，因为不会再有滚动事件。
 */
export function intent(s: Follow, dir: 'up' | 'down', m: Metrics): Step {
  if (dir === 'up') {
    return { s: { ...s, follow: false, homing: false, ownTop: null, downBy: 0 }, cause: 'user', overview: m.top <= AT_TOP ? 'expand' : null };
  }
  return { s: { ...s, follow: s.follow || atBottom(m), homing: false, ownTop: null }, cause: 'user', overview: null };
}

/**
 * 一次滚动事件。user：最近有你的输入（滚轮、触摸、按键、按下滚动条），由调用方按时间窗判断。
 * 程序自己设的 scrollTop（ownTop）优先认出来，哪怕你刚动过滚轮：这就是 T603 的 bug，
 * 跟随拉到底被当成“你往下滚”，总览收起，滚动区变得滚不动，往上滚就失败了。
 */
export function scrolled(s: Follow, m: Metrics, user: boolean): Step {
  const delta: number = m.top - s.lastTop;
  const d: number = distance(m);
  if (s.ownTop !== null && Math.abs(m.top - s.ownTop) < 2) {
    return { s: { ...s, lastTop: m.top, ownTop: null }, cause: 'own', overview: null };
  }
  if (s.homing) {
    const done: boolean = d < NEAR_BOTTOM;
    return { s: { ...s, lastTop: m.top, follow: true, homing: !done, ownTop: null }, cause: 'own', overview: null };
  }
  if (user) {
    let follow: boolean = s.follow;
    if (delta < 0 && d > 1) follow = false;
    else if (delta >= 0 && d < NEAR_BOTTOM) follow = true;
    let downBy: number = delta > 0 ? s.downBy + delta : 0;
    let overview: Overview = null;
    if (m.top <= AT_TOP) {
      downBy = 0;
      overview = 'expand';
    } else if (downBy > COMPACT_AFTER && m.height - m.client > COMPACT_ROOM) overview = 'compact';
    return { s: { ...s, lastTop: m.top, follow, downBy, ownTop: null }, cause: 'user', overview };
  }
  // 别的（内容变短被浏览器夹回、跳到某一轮、滚动锚定）：只按位置判断，且不动总览
  const follow: boolean = d < NEAR_BOTTOM && (s.follow || d <= 1);
  return { s: { ...s, lastTop: m.top, follow }, cause: 'other', overview: null };
}

/** 程序把 scrollTop 从 before 设成了 after（after 是设完读回来的值）。没变就不会有滚动事件，不记 */
export const pulled = (s: Follow, before: number, after: number): Follow =>
  Math.abs(after - before) < 1 ? s : { ...s, ownTop: after };

/** 点「回到最新」 */
export const home = (s: Follow): Follow => ({ ...s, follow: true, homing: true, ownTop: null, downBy: 0 });

/** 跳到某一轮（链接带 seq）或别的不是贴底的程序定位 */
export const unfollow = (s: Follow): Follow => ({ ...s, follow: false, homing: false });

/** 刚点了滚动区里的东西（展开一轮、展开全文），内容随之变了：不在底部附近就停止跟随，免得下一次刷新把你拉走 */
export const clickedResize = (s: Follow, m: Metrics): Follow => (s.follow && distance(m) >= NEAR_BOTTOM ? { ...s, follow: false } : s);

/** 「回到最新」按钮：没在跟随，而且下面还有东西 */
export const showLatest = (s: Follow, m: Metrics): boolean => !s.follow && !s.homing && distance(m) > 1;

/** 上下两条边（视口坐标）：滚动区、问题卡 */
interface Edges {
  top: number;
  bottom: number;
}

/** 问题卡露在滚动区的可视区里（哪怕只露出上沿一截）：这时不画「回到最新」。按钮浮在滚动区底边上方，
 *  问题卡在最底下只露一截时正好被它压住上沿（窄屏话题页）；问题卡就是最新、要你处理的那块，看得见它就不用“回到最新”。没有问题卡是 null */
export const questionInView = (panel: Edges | null, view: Edges): boolean =>
  !!panel && panel.top < view.bottom - 1 && panel.bottom > view.top + 1;

/** 运行中过程卡（live-process-card）仍在滚动区可视范围内：已在眼前展示运行进展，不再重复弹出底部运行胶囊挤压卡片底边 */
export const liveCardInView = (card: Edges | null, view: Edges): boolean =>
  !!card && card.top < view.bottom - 1 && card.bottom > view.top + 1;

/** 运行中话题的底部提示条是否需要露出：尚未同步出运行轮次，或上翻历史把运行中过程卡滚出可视区后才显示 */
export const shouldShowLivePill = (p: {
  hasRunningTurn: boolean;
  stage: string;
  liveCardVisible: boolean;
}): boolean => !p.hasRunningTurn || (p.stage === 'latest' && !p.liveCardVisible);

/** 专项负责人对话顶部「等你 · 去回答」单行跳转条显示条件：底部完整问题卡已挂载且滚出可视区时才显示 */
export const shouldShowAskJump = (p: {
  isLeadRoom: boolean;
  hasAsking: boolean;
  hold: boolean;
  mounted: boolean;
  questionVisible: boolean;
}): boolean => p.isLeadRoom && p.hasAsking && !p.hold && p.mounted && !p.questionVisible;

/** 键盘上哪些键是往上、往下看 */
export const keyDir = (key: string, shift: boolean = false): 'up' | 'down' | null => {
  if (key === 'ArrowUp' || key === 'PageUp' || key === 'Home' || (key === ' ' && shift)) return 'up';
  if (key === 'ArrowDown' || key === 'PageDown' || key === 'End' || key === ' ') return 'down';
  return null;
};

/**
 * 新消息到达或内容撑高时是否自动贴底跟随：
 * 只要窗格已就位、当前处于在屏可见态（含分屏里的非聚焦可见窗格）且用户仍停在底部（follow），就继续贴底；
 * 一旦用户往上翻阅历史（follow = false）或窗格被保活隐藏（paneActive = false），绝不强拉。
 */
export const shouldAutoFollowPull = (p: {
  restored: boolean;
  follow: boolean;
  paneActive: boolean;
}): boolean => p.restored && p.follow && p.paneActive;

/**
 * 手指离开屏幕后惯性还在走，滚动事件会一帧一帧连着来；连续这么久没有你的输入、也没有非程序的滚动事件，才算停稳
 */
export const SETTLE_MS = 150;

/**
 * 该贴底时现在贴还是等停稳再贴：手指按着（quiet = 0）或者惯性还在走（离上次你的输入或滚动不到 SETTLE_MS）时，
 * 程序改 scrollTop 会把手指下的内容拽走一截（底部附近往下拖、慢慢回到 NEAR_BOTTOM 里，在跑的一轮一刷新就被拉到底），
 * iOS 上还会把惯性掐断。这时记下来，停稳后再贴（later）。quiet：离你最后一次动手或滚动过了多少毫秒，按着时传 0。
 */
export const followPull = (p: {
  restored: boolean;
  follow: boolean;
  paneActive: boolean;
  quiet: number;
}): 'skip' | 'later' | 'now' => {
  if (!shouldAutoFollowPull(p)) return 'skip';
  return p.quiet < SETTLE_MS ? 'later' : 'now';
};

/** 手指拖动多远算有方向（像素） */
const TOUCH_INTENT_PX = 4;

/**
 * 手指从 from 拖到 y 是往上看还是往下看：位移从上次认定方向（或按下）的位置累计，超过 TOUCH_INTENT_PX 才算。
 * 不能每个 touchmove 都拿上一个事件比：120Hz 屏幕慢慢拖一帧只挪 1～3px，逐个比永远不过阈值，跟随停不下来。
 * 手指往下拖是往上看。
 */
export const touchDir = (from: number, y: number): 'up' | 'down' | null => {
  if (y - from > TOUCH_INTENT_PX) return 'up';
  if (from - y > TOUCH_INTENT_PX) return 'down';
  return null;
};

/**
 * 是否推进未读游标与自动标记已读：
 * 仅当页面前台可见、窗格在屏可见且为当前聚焦窗格时才推进，非聚焦分屏跟随新输出也不偷标已读。
 */
export const shouldAdvanceReadCursor = (p: {
  pageVisible: boolean;
  paneActive: boolean;
  paneFocused: boolean;
}): boolean => p.pageVisible && p.paneActive && p.paneFocused;
