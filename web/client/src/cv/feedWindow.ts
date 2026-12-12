/**
 * 对话末屏窗口的纯核心：窗口画最后 win 组，起点是 computeFeedStart(组数, win, 未读分界线)；这里只管各种事件下 win 怎么变，
 * 量像素、计时、取更早的对话留在 useFeedWindow。
 *
 * scripts/feed-window.test.mjs 用随机事件序列对着一个只记“哪几组在画”的模型核对：你翻在上面看历史时新来组、补到更早的组，
 * 原来画着的一组都不卸（卸了就是 T1955 那种闪一下自己折起来、图片重取）；跟着最新时窗口不越涨越大、最新一组一直在；
 * 往上续画、定位只加不减；回底裁剪只裁上面，不裁掉最新一组和未读分界线。
 */
import { computeFeedStart } from './topicSlot';

export type WinEvent =
  /** 这次渲染组数从 lenWas 变成 len。你翻在上面看（不跟随）时新来了组，窗口跟着变大、起点不动，最上面那组不被卸掉；
   *  跟随时不变（起点跟着往后挪）；首屏数据刚到（lenWas 为 0）不算新来的 */
  | { t: 'groups'; lenWas: number; len: number; follow: boolean; lineIdx: number }
  /** 往上续画 step 组：至少越过现在的起点（未读分界线钉住的起点也算） */
  | { t: 'earlier'; len: number; start: number; step: number }
  /** 第一帧轻绘以后扩到整窗 */
  | { t: 'expand'; target: number }
  /** 要定位的那组（下标 gi）不在窗口里：放到它，上面再多留两组 */
  | { t: 'locate'; len: number; gi: number }
  /** 回底裁剪：起点收到 start（topicSlot.ts trimStartByHeight 量过像素定的） */
  | { t: 'trim'; len: number; start: number };

export function nextWin(win: number, ev: WinEvent): number {
  switch (ev.t) {
    case 'groups': {
      const d: number = ev.len - ev.lenWas;
      return ev.lenWas > 0 && d > 0 && !ev.follow && computeFeedStart(ev.len, win, ev.lineIdx) > 0 ? win + d : win;
    }
    case 'earlier':
      return Math.max(win, ev.len - ev.start) + ev.step;
    case 'expand':
      return Math.max(win, ev.target);
    case 'locate':
      return Math.max(win, ev.len - ev.gi + 2);
    case 'trim':
      return ev.len - ev.start;
  }
}
