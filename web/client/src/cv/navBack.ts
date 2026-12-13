import { useNavigate } from 'react-router-dom';

/** 站内上一页的路径（外壳每次换页记一下）：用来判断“后退”是不是正好回到想去的那一页 */
let currentPath = '';
let previousPath = '';

export function notePath(path: string): void {
  if (path === currentPath) return;
  previousPath = currentPath;
  currentPath = path;
}

export function getNavPaths(): { currentPath: string; previousPath: string } {
  return { currentPath, previousPath };
}

export type BackStepResult = { delta: number } | { to: string; replace: boolean };

/** 归一化返回兜底路径：把裸 "/" 收口为 "/board"（留在妙搭 PWA 带尾斜杠 scope 内），并防回退到当前页形成死循环 */
function safeFallbackPath(fallback: string, curPath?: string): string {
  const norm: string = !fallback || fallback === '/' ? '/board' : fallback;
  if (curPath && norm === curPath) return '/board';
  return norm;
}

/**
 * 深链回退防呆纯函数（供单测与 useBack 共用）：
 * - 站内有上一页（history.state.idx > 0 且非原地打转）时真正后退（delta: -1），保留原滚动位置；
 * - 深链直达（idx === 0 或缺失）时用 replace 跳转到安全上一级，避免再点返回在两页间死循环；
 * - only：仅当上一页正好是指定路径时后退，否则直接导航到 fallback。
 */
export function backStep(
  idx: unknown,
  fallback: string,
  opts?: { currentPath?: string; previousPath?: string; only?: string },
): BackStepResult {
  const hasIdx: boolean = typeof idx === 'number' && idx > 0;
  const target: string = safeFallbackPath(fallback, opts?.currentPath);
  if (opts?.only !== undefined) {
    if (hasIdx && opts.previousPath === opts.only) return { delta: -1 };
    return { to: target, replace: false };
  }
  const sameAsCurrent: boolean = Boolean(opts?.currentPath && opts?.previousPath && opts.previousPath === opts.currentPath);
  if (hasIdx && !sameAsCurrent) return { delta: -1 };
  return { to: target, replace: true };
}

/**
 * 返回键：站内有上一页就真的后退（和系统返回、左缘右滑是同一个结果，回去的页还在原来的位置）；
 * 直接打开的链接没有上一页，才去上一级（fallback），并且用 replace 不往历史里再加一条，避免深链回退死循环。
 * only：只有上一页正好是它时才后退（“返回 T84”这种写明了去哪的按钮），不是就照常跳过去。
 */
export function useBack(fallback: string, only?: string): () => void {
  const nav = useNavigate();
  return (): void => {
    const idx: unknown = typeof window !== 'undefined'
      ? (window.history.state as { idx?: unknown } | null)?.idx
      : undefined;
    const step: BackStepResult = backStep(idx, fallback, { currentPath, previousPath, only });
    if ('delta' in step) {
      void nav(step.delta);
      return;
    }
    void nav(step.to, step.replace ? { replace: true } : undefined);
  };
}
