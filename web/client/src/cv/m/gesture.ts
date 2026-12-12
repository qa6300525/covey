/** 手机原语里的几处判断（纯函数，单测见 web/scripts/m-primitives.test.mjs）：
 *  底部弹层往下拖多少算关、正文滚到顶后下滑接管的方向锁定与选区保护、平滑阻尼偏移与横滑框渐隐。 */

/** 往下拖过这么远就关（px） */
export const SHEET_CLOSE_DY = 96;
/** 拖得快（每毫秒超过这么多 px）、又拖过 SHEET_FLICK_DY 时也关：轻轻往下一甩 */
export const SHEET_FLICK_V = 0.5;
export const SHEET_FLICK_DY = 24;
/** 正文下拉接管的方向锁定阈值：竖向位移至少为横向位移的 1.3 倍才接管，避免误拦横向滑块 */
export const SHEET_DIR_LOCK_RATIO = 1.3;
/** 触发方向判定前的最小位移防抖（px） */
export const SHEET_DRAG_SLOP = 6;

/** 底部弹层松手时关不关：dy 是往下拖了多少（往上拖是负的，不关），ms 是按下到松手多久 */
export function sheetDragClose(dy: number, ms: number): boolean {
  if (dy <= 0) return false;
  if (dy >= SHEET_CLOSE_DY) return true;
  return dy >= SHEET_FLICK_DY && ms > 0 && dy / ms >= SHEET_FLICK_V;
}

/** 当前是否存在非空文本选区：正在选字或拖拉选区手柄时不接管抽屉下拉 */
export function hasActiveSelection(
  sel: { isCollapsed?: boolean; toString?: () => string } | null | undefined,
): boolean {
  if (!sel || sel.isCollapsed) return false;
  return Boolean(sel.toString?.().trim());
}

/** 抽屉下拉位移阻尼曲线：关闭阈值内 1:1 跟手，超过阈值后平滑阻尼衰减 */
export function sheetDragOffset(rawDy: number): number {
  if (!Number.isFinite(rawDy) || rawDy <= 0) return 0;
  if (rawDy <= SHEET_CLOSE_DY) return Math.round(rawDy);
  return Math.round(SHEET_CLOSE_DY + (rawDy - SHEET_CLOSE_DY) * 0.55);
}

/** 随抽屉下拉距离联动的遮罩透明度（平滑淡出至 0.35，保留层次感） */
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

/** 正文按下时初始化下拉接管候选：未滚到顶或正在选字时直接返回 null，交回原生滚动与选字 */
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

/** 移动中推进正文下拉状态机：按 1.3 方向比锁定为下拉关闭（drag）或原生滚动（scroll） */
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

/** 横滑框两头还有没有藏着的内容：有就在那一头画渐隐，提示还能滑（差 1px 以内算到头，分数像素和缩放会差一点） */
export function hscrollFade(scrollLeft: number, clientWidth: number, scrollWidth: number): { start: boolean; end: boolean } {
  if (scrollWidth <= clientWidth + 1) return { start: false, end: false };
  return { start: scrollLeft > 1, end: scrollLeft + clientWidth < scrollWidth - 1 };
}
