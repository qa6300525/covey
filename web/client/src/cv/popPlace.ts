/**
 * 输入框下沿往上浮的面板（换配置 .cfg-pop）固定定位计算（UI-B4′ / popPlace）：
 * 通过 Portal 挂载到顶层并按输入框/锚点在视口里的位置计算 fixed 坐标，彻底摆脱祖先 overflow:hidden 裁切，
 * 同时夹紧在视口安全边界内，高度不超过输入框上沿到视口顶的可用空间（放不下则在面板内滚动）。
 * 纯函数，不碰 DOM，供 node:test 直接测。
 */

export const POP_GAP = 8;
export const POP_EDGE = 8;

export interface PopHostRect {
  top: number;
  left: number;
  width: number;
  bottom?: number;
  right?: number;
}

export interface PopPlace {
  left: number;
  width: number;
  /** 离视口底的距离（px）：面板下沿贴着锚点上沿往上 gap */
  bottom: number;
  /** 面板最大可用高度（px）：不超过锚点上沿到视口顶（留 edge） */
  room: number;
}

/** 计算配置弹层在视口里的 fixed 位置：不超出视口左右边界，也不高于锚点上沿到视口顶。 */
export function popPlace(
  host: PopHostRect,
  vh: number,
  gap: number = POP_GAP,
  edge: number = POP_EDGE,
  vw?: number,
  minWidth = 360,
): PopPlace {
  const safeVh: number = Math.max(0, vh);
  const top: number = Math.min(Math.max(host.top, 0), safeVh);
  let width: number = Math.round(Math.max(host.width, minWidth));
  let left: number = Math.round(host.left);
  if (typeof vw === 'number' && Number.isFinite(vw) && vw > 0) {
    const maxW: number = Math.max(200, Math.floor(vw - edge * 2));
    width = Math.min(width, maxW);
    left = Math.max(edge, Math.min(left, Math.round(vw - edge - width)));
  }
  return {
    left,
    width,
    bottom: Math.round(Math.max(edge, safeVh - top + gap)),
    room: Math.max(120, Math.floor(top - gap - edge)),
  };
}

export interface RectBox {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

export interface AnchorPopInput {
  trigger: RectBox;
  width: number;
  height: number;
  viewport: { width: number; height: number };
  bounds?: { left: number; right: number };
  align?: 'left' | 'right';
  prefer?: 'below' | 'above';
  gap?: number;
  edge?: number;
}

export interface AnchorPopBox {
  left: number;
  width: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
  side: 'below' | 'above';
}

/** 通用浮层固定定位计算：优先按期望方向和对齐方式展开，撞边自动翻转并夹紧在安全区内。 */
export function anchorPop(input: AnchorPopInput): AnchorPopBox {
  const gap: number = input.gap ?? 6;
  const edge: number = input.edge ?? POP_EDGE;
  const vw: number = Math.max(0, input.viewport.width);
  const vh: number = Math.max(0, input.viewport.height);
  const minX: number = Math.max(edge, Math.round(input.bounds?.left ?? edge));
  const maxX: number = Math.min(vw - edge, Math.round(input.bounds?.right ?? (vw - edge)));
  const availW: number = Math.max(120, maxX - minX);
  const width: number = Math.round(Math.min(input.width, availW));

  const align: 'left' | 'right' = input.align ?? 'right';
  const leftAligned: number = input.trigger.left;
  const rightAligned: number = input.trigger.right - width;
  let left: number;
  if (align === 'right') {
    if (rightAligned >= minX) left = rightAligned;
    else if (leftAligned + width <= maxX) left = leftAligned;
    else left = minX;
  } else {
    if (leftAligned + width <= maxX) left = leftAligned;
    else if (rightAligned >= minX) left = rightAligned;
    else left = maxX - width;
  }
  left = Math.round(Math.max(minX, Math.min(left, maxX - width)));

  const belowTop: number = Math.round(input.trigger.bottom + gap);
  const belowRoom: number = Math.max(0, Math.floor(vh - edge - belowTop));
  const aboveRoom: number = Math.max(0, Math.floor(input.trigger.top - gap - edge));
  const needH: number = Math.max(120, Math.min(input.height, vh - edge * 2));
  const prefer: 'below' | 'above' = input.prefer ?? 'below';
  const useAbove: boolean = prefer === 'above'
    ? aboveRoom >= Math.min(needH, 160) || aboveRoom >= belowRoom
    : belowRoom < Math.min(needH, 220) && aboveRoom > belowRoom;

  if (useAbove) {
    const bottom: number = Math.round(Math.max(edge, vh - input.trigger.top + gap));
    const maxHeight: number = Math.max(120, Math.min(vh - edge * 2, Math.floor(vh - bottom - edge)));
    return { left, width, bottom, maxHeight, side: 'above' };
  }
  const top: number = Math.round(Math.max(edge, Math.min(belowTop, vh - edge - Math.min(needH, 140))));
  const maxHeight: number = Math.max(120, Math.floor(vh - top - edge));
  return { left, width, top, maxHeight, side: 'below' };
}
