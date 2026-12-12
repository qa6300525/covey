/**
 * 输入框下沿往上浮的面板（换配置 .cfg-pop）放在哪（T789）：按输入框在视口里的位置固定定位，不再靠外层容器给的地方。
 * 原来是 absolute 挂在输入框上沿外面：对话区（.conv）是 overflow:hidden，输入框长高或放大编辑时上面只剩几十像素，面板上半截被裁掉，
 * 只看得见「取消 / 确认更换」。固定定位不受祖先的裁切；高度不超过输入框上沿到视口顶的那段（放不下就在面板里滚）。
 * 纯函数，不碰 DOM：防回归 scripts/switch-config.test.mjs。
 */

/** 面板和输入框上沿隔多少、离视口顶至少留多少 */
export const POP_GAP = 8;
const POP_EDGE = 8;

export interface PopPlace {
  left: number;
  width: number;
  /** 离视口底多少（面板下沿贴着输入框上沿往上 gap） */
  bottom: number;
  /** 最多多高：输入框上沿往上到视口顶（留 edge）；CSS 里再和 70vh、620px 取小 */
  room: number;
}

/** host：输入框（手机是配置栏那一行）的框，视口坐标；vh：视口高 */
export function popPlace(host: { top: number; left: number; width: number }, vh: number, gap: number = POP_GAP, edge: number = POP_EDGE): PopPlace {
  const top: number = Math.min(Math.max(host.top, 0), vh);
  return {
    left: Math.round(host.left),
    width: Math.round(host.width),
    bottom: Math.round(vh - top + gap),
    room: Math.max(0, Math.floor(top - gap - edge)),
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
  /** 期望浮层宽度（px）；窄屏下自动收缩不超过安全区宽度 */
  width: number;
  /** 实测或预估高度（px），用于决定向下还是向上展开 */
  height: number;
  viewport: { width: number; height: number };
  /** 水平安全边界（默认 [edge, vw - edge]；在 .main 内时左界取 .main 左沿 + edge，避免被左侧边栏遮挡） */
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

/** 通用浮层固定定位计算：先按期望对齐，若撞边则自动翻转，最后严格夹紧在安全边界内，确保不被侧栏或视口左右/上下裁切 */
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
