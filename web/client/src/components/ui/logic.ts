/**
 * components/ui 里不依赖 React 的那部分：动效原语的算法、切深浅色那一帧、计数和分段选择的取值。
 * 单测（web/scripts/ui-kit.test.mjs）直接测这里；组件只是把它们接到 DOM 和状态上。
 */

/** 跑完以后多久自动收起过程卡（毫秒，规格书“约 2.6 秒”） */
export const AUTO_FOLD_MS = 2600;

/** 挂在 <html> 上、停掉所有过渡的那个类（ui.css 的 @layer state） */
export const THEME_SWITCHING = 'theme-switching';

/** 用户开了“减弱动效” */
export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * 切深浅色一帧干净重绘：先在 <html> 上挂 .theme-switching（所有过渡停住），再换主题，读一次样式让浏览器当场算完，
 * 下一帧画完以后摘掉。减弱动效时本来就没有过渡，直接换。apply 抛错也照样摘掉类。
 */
export function switchTheme(apply: () => void): void {
  if (typeof document === 'undefined' || prefersReducedMotion()) {
    apply();
    return;
  }
  const root: HTMLElement = document.documentElement;
  root.classList.add(THEME_SWITCHING);
  try {
    apply();
    void getComputedStyle(root).getPropertyValue('--ui-page');
  } finally {
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove(THEME_SWITCHING)));
  }
}

/** GlideMenu 的底块该停在哪：行的上沿相对容器内容顶端的距离（容器自己能滚时加上已滚过的） */
export function glideOffset(rowTop: number, boxTop: number, scrollTop: number): number {
  return Math.round(rowTop - boxTop + scrollTop);
}

/** 翻题往哪滑：往后翻（第 2 题到第 3 题）往上滑，往回翻往下滑 */
export function slideDirection(prev: number, next: number): 'up' | 'down' {
  return next >= prev ? 'up' : 'down';
}

export type OdometerPart = { digit: number } | { text: string };

/** 里程表数字拆成一位一位：数字位滚动，别的字（“/”“+”）原样 */
export function odometerParts(value: number | string): OdometerPart[] {
  return [...String(value)].map((ch) => (/^\d$/u.test(ch) ? { digit: Number(ch) } : { text: ch }));
}

/**
 * 分段选择的新值：Base UI ToggleGroup 给的是按下的那一组值。点了另一项就是它；再点已选中的那项（数组变空）不取消，
 * 返回 null 表示不变。
 */
export function segmentedPick(next: readonly string[], value: string): string | null {
  const picked: string | undefined = next.find((v) => v !== value);
  return picked === undefined ? null : picked;
}

/** 徽标上的计数：超过 99 写 99+ */
export function countText(count: number): string {
  return count > 99 ? '99+' : String(Math.max(0, Math.trunc(count)));
}
