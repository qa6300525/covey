/** 看大图的缩放（用户反馈：手机上看图放不大）：整页的捏合、双击放大在 11-29 关掉了（pageMotion.ts 的 useNoZoom），
 *  看大图自己接手势——双指捏合、双击（或双击鼠标）放大到点的位置、放大后拖着看、没放大时左右滑换一张、电脑上滚轮或触控板捏合。
 *  这里只有算法（纯函数，web/scripts/image-zoom.test.mjs）；手势在 ZoomStage.tsx。
 *  坐标都是相对舞台中心的像素：图在舞台里居中，变换是 translate(x, y) scale(s)，变换原点在图中心。 */

export interface View {
  /** 放大倍数，1 是放进舞台的大小 */
  s: number;
  /** 图中心离舞台中心多远（像素） */
  x: number;
  y: number;
}

export interface Pt {
  x: number;
  y: number;
}

export interface Box {
  w: number;
  h: number;
}

export const FIT: View = { s: 1, x: 0, y: 0 };
/** 最多放大几倍：手机竖截图（1170 宽）放进 390 宽的屏是 1/3，放到 5 倍已经超过原图的一像素一点 */
export const MAX_SCALE = 5;
/** 双击、按放大钮放到几倍 */
export const TAP_SCALE = 2.5;
/** 两下点击算双击：间隔、两点距离 */
const DOUBLE_MS = 300;
const DOUBLE_PX = 30;
/** 手指动了这么多才算拖，不算点 */
export const MOVE_PX = 8;
/** 没放大时横着滑这么远（且横向为主）才换一张 */
export const SWIPE_PX = 60;

const clamp = (v: number, lo: number, hi: number): number => Math.min(hi, Math.max(lo, v));

/** 放大了没有（留一点浮点误差） */
export const zoomed = (v: View): boolean => v.s > 1.01;

/** 旋转角度归一化为 0 / 90 / 180 / 270 */
export function normalizeRotation(deg: number): number {
  if (!Number.isFinite(deg)) return 0;
  return (((Math.round(deg / 90) * 90) % 360) + 360) % 360;
}

/** 旋转 90°/270° 时图片的视觉宽高互换，供缩放拖动边界与自适应缩放计算 */
export function rotatedBox(img: Box, rot = 0): Box {
  return normalizeRotation(rot) % 180 === 0 ? img : { w: img.h, h: img.w };
}

/** 旋转 90°/270° 时防止长宽比悬殊的图超出舞台：算一个 <= 1 的自适应基准系数 */
export function fitScaleForRotation(stage: Box, img: Box, rot = 0): number {
  if (normalizeRotation(rot) % 180 === 0) return 1;
  if (stage.w <= 0 || stage.h <= 0 || img.w <= 0 || img.h <= 0) return 1;
  return Math.min(1, stage.w / img.h, stage.h / img.w);
}

/** 收进能去的范围：倍数在 1 到 max；图比舞台大的那一边，边不离开舞台的边（不露出空白），比舞台小的那一边居中；未加载完零尺寸或非法坐标安全回退 FIT */
export function clampView(v: View, stage: Box, img: Box, max: number = MAX_SCALE, rot = 0): View {
  if (
    !Number.isFinite(stage.w) || !Number.isFinite(stage.h)
    || !Number.isFinite(img.w) || !Number.isFinite(img.h)
    || stage.w <= 0 || stage.h <= 0 || img.w <= 0 || img.h <= 0
  ) {
    return FIT;
  }
  const s: number = clamp(Number.isFinite(v.s) ? v.s : 1, 1, max);
  const vx: number = Number.isFinite(v.x) ? v.x : 0;
  const vy: number = Number.isFinite(v.y) ? v.y : 0;
  const vis: Box = rotatedBox(img, rot);
  const base: number = fitScaleForRotation(stage, img, rot);
  const mx: number = Math.max(0, (vis.w * base * s - stage.w) / 2);
  const my: number = Math.max(0, (vis.h * base * s - stage.h) / 2);
  const x: number = clamp(vx, -mx, mx);
  const y: number = clamp(vy, -my, my);
  return { s, x: x || 0, y: y || 0 };
}

/** 放到 s 倍（先钳位到 1..max，防到顶后再放大把画面推离焦点），点 p 下面的那一处图不动（手指、鼠标在哪就放大哪） */
export function zoomAt(v: View, s: number, p: Pt, max: number = MAX_SCALE): View {
  const ns: number = clamp(Number.isFinite(s) ? s : 1, 1, max);
  const k: number = v.s > 0 ? ns / v.s : 1;
  return { s: ns, x: p.x - (p.x - v.x) * k, y: p.y - (p.y - v.y) * k };
}

const dist = (a: Pt, b: Pt): number => Math.hypot(a.x - b.x, a.y - b.y);
const mid = (a: Pt, b: Pt): Pt => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

/** 双指捏合的一步：按两指距离的比例缩放（以起始两指的中点为准），图跟着两指中点平移 */
export function pinch(start: View, a0: Pt, b0: Pt, a1: Pt, b1: Pt): View {
  const d0: number = dist(a0, b0);
  const s: number = start.s * (d0 > 0 ? dist(a1, b1) / d0 : 1);
  const m0: Pt = mid(a0, b0);
  const m1: Pt = mid(a1, b1);
  const z: View = zoomAt(start, s, m0);
  return { s, x: z.x + (m1.x - m0.x), y: z.y + (m1.y - m0.y) };
}

/** 双击：放大了就回到放进舞台的大小，没放大就以点的位置放到 TAP_SCALE 倍 */
export function toggleAt(v: View, p: Pt, stage: Box, img: Box): View {
  return zoomed(v) ? FIT : clampView(zoomAt(v, TAP_SCALE, p), stage, img);
}

/** 滚轮（电脑）：往上滚放大、往下缩小；触控板捏合在浏览器里是带 Ctrl 的滚轮，一下的 deltaY 小，给得灵一些 */
export function wheelScale(s: number, deltaY: number, ctrl: boolean): number {
  const d: number = clamp(deltaY, -200, 200);
  return s * Math.exp(-d * (ctrl ? 0.01 : 0.0025));
}

/** 没放大时一指滑完：-1 上一张，1 下一张，0 不换（距离不够或主要是竖着滑） */
export function swipeOf(dx: number, dy: number): -1 | 0 | 1 {
  if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(dy) * 1.2) return 0;
  return dx < 0 ? 1 : -1;
}

export interface Tap {
  t: number;
  x: number;
  y: number;
}

/** 这一下和上一下合起来是不是双击 */
export function isDoubleTap(prev: Tap | null, now: Tap): boolean {
  return !!prev && now.t - prev.t <= DOUBLE_MS && Math.hypot(now.x - prev.x, now.y - prev.y) <= DOUBLE_PX;
}

/** 写进 style.transform 的那一串（默认 rot=0 保持纯平移+缩放） */
export const transformOf = (v: View, rot = 0): string => {
  const base = `translate3d(${v.x.toFixed(1)}px, ${v.y.toFixed(1)}px, 0) scale(${v.s.toFixed(4)})`;
  const deg = normalizeRotation(rot);
  return deg ? `${base} rotate(${deg}deg)` : base;
};
