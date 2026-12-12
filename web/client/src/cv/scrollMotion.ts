/** 平滑滚动尊重系统的“减弱动效”（docs/ui.md 第 9 节：开着时动效全部关掉）：开着就直接跳过去 */
export const scrollBehavior = (): ScrollBehavior =>
  typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
