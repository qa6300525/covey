import { useNavigate } from 'react-router-dom';

/** 站内上一页的路径（外壳每次换页记一下）：用来判断“后退”是不是正好回到想去的那一页 */
let currentPath = '';
let previousPath = '';

export function notePath(path: string): void {
  if (path === currentPath) return;
  previousPath = currentPath;
  currentPath = path;
}

/** 这一条历史前面还有没有站内的页（react-router 把序号记在 history.state.idx 里；直接打开的链接是 0） */
function hasHistory(): boolean {
  const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof idx === 'number' && idx > 0;
}

/**
 * 返回键：站内有上一页就真的后退（和系统返回、左缘右滑是同一个结果，回去的页还在原来的位置）；
 * 直接打开的链接没有上一页，才去上一级（fallback），并且不往历史里再加一条。
 * only：只有上一页正好是它时才后退（“返回 T84”这种写明了去哪的按钮），不是就照常跳过去。
 */
export function useBack(fallback: string, only?: string): () => void {
  const nav = useNavigate();
  return (): void => {
    if (hasHistory() && (only === undefined || previousPath === only)) {
      void nav(-1);
      return;
    }
    void nav(fallback, only === undefined ? { replace: true } : undefined);
  };
}
