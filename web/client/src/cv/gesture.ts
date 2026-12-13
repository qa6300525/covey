/**
 * 移动端底部弹层手势纯函数（W50 UI-B3）：
 * - 速度惯性甩手关闭（0.5px/ms 且位移 >= 24px）与长距拖关（>= 96px）
 * - 正文滚到顶下拉接管状态机 + 1.3 垂直/水平方向锁（避免误拦横向滑块与表格）
 * - 文本选区保护、阻尼偏移与遮罩透明度联动
 */

/** 往下拖过该距离直接关闭（px） */
export const SHEET_CLOSE_DY = 96;
/** 惯性甩手关闭速度阈值（px/ms）与最小位移（px） */
export const SHEET_FLICK_V = 0.5;
export const SHEET_FLICK_DY = 24;
/** 垂直/水平方向锁比值：|dy| >= |dx| * 1.3 才锁定为下拉关闭，防止横滑误关 */
export const SHEET_DIR_LOCK_RATIO = 1.3;
/** 方向判定前的最小位移防抖（px） */
export const SHEET_DRAG_SLOP = 6;

/** 松手时是否满足关闭条件 */
export function sheetDragClose(dy: number, ms: number): boolean {
  if (dy <= 0) return false;
  if (dy >= SHEET_CLOSE_DY) return true;
  return dy >= SHEET_FLICK_DY && ms > 0 && dy / ms >= SHEET_FLICK_V;
}

/** 是否存在非空文本选区：正在选字时不接管下拉手势 */
export function hasActiveSelection(
  sel: { isCollapsed?: boolean; toString?: () => string } | null | undefined,
): boolean {
  if (!sel || sel.isCollapsed) return false;
  return Boolean(sel.toString?.().trim());
}

/** 下拉位移阻尼曲线：阈值内 1:1 跟手，超出后 0.55 平滑阻尼 */
export function sheetDragOffset(rawDy: number): number {
  if (!Number.isFinite(rawDy) || rawDy <= 0) return 0;
  if (rawDy <= SHEET_CLOSE_DY) return Math.round(rawDy);
  return Math.round(SHEET_CLOSE_DY + (rawDy - SHEET_CLOSE_DY) * 0.55);
}

/** 随下拉位移联动的遮罩透明度（平滑淡出，下限 0.35） */
export function sheetScrimOpacity(offsetPx: number, sheetHeight = 480): number {
  if (!Number.isFinite(offsetPx) || offsetPx <= 0) return 1;
  const h: number = Math.max(200, sheetHeight);
  const progress: number = Math.min(1, offsetPx / h);
  return Math.max(0.35, Number((1 - progress * 0.65).toFixed(3)));
}

export interface SheetBodyDragState {
  readonly mode: 'pending' | 'drag' | 'scroll';
  readonly startX: number;
  readonly startY: number;
  readonly startAt: number;
  readonly lockY: number;
  readonly lockAt: number;
}

export interface SheetBodyDragPoint {
  x: number;
  y: number;
  at: number;
  atTop: boolean;
  selecting: boolean;
}

/** 按下时初始化下拉接管候选：未滚到顶或正在选字时返回 null，交回原生滚动 */
export function beginSheetBodyDrag(p: SheetBodyDragPoint): SheetBodyDragState | null {
  if (!p.atTop || p.selecting) return null;
  return {
    mode: 'pending',
    startX: p.x,
    startY: p.y,
    startAt: p.at,
    lockY: p.y,
    lockAt: p.at,
  };
}

/** 移动中推进状态机：按 1.3 方向比锁定为下拉关闭（drag）或让给原生滚动（scroll） */
export function moveSheetBodyDrag(
  state: SheetBodyDragState,
  p: SheetBodyDragPoint,
): { state: SheetBodyDragState; offset: number } {
  if (state.mode === 'scroll') return { state, offset: 0 };
  if (state.mode === 'drag') {
    return { state, offset: sheetDragOffset(p.y - state.lockY) };
  }
  if (p.selecting || !p.atTop) {
    return { state: { ...state, mode: 'scroll' }, offset: 0 };
  }
  const dx: number = p.x - state.startX;
  const dy: number = p.y - state.startY;
  if (Math.hypot(dx, dy) < SHEET_DRAG_SLOP) {
    return { state, offset: 0 };
  }
  if (dy <= 0 || Math.abs(dy) < Math.abs(dx) * SHEET_DIR_LOCK_RATIO) {
    return { state: { ...state, mode: 'scroll' }, offset: 0 };
  }
  const locked: SheetBodyDragState = {
    ...state,
    mode: 'drag',
    lockY: state.startY,
    lockAt: state.startAt,
  };
  return { state: locked, offset: sheetDragOffset(dy) };
}

/** 横滑容器两头渐隐判定 */
export function hscrollFade(scrollLeft: number, clientWidth: number, scrollWidth: number): { start: boolean; end: boolean } {
  if (scrollWidth <= clientWidth + 1) return { start: false, end: false };
  return { start: scrollLeft > 1, end: scrollLeft + clientWidth < scrollWidth - 1 };
}
