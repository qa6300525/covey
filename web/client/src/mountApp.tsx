/**
 * 妙搭和自托管两份构建共用的挂载。入口（妙搭 index.tsx、自托管 selfhost/main.tsx）各自写路由和 AppContainer 两层：
 * basename 不同（妙搭是平台给的 CLIENT_BASE_PATH，自托管从根起），AppContainer 一个是平台的、一个是垫片，
 * 而且妙搭的 lint（@lark-apaas/require-app-container）要在 index.tsx 里看到 <AppContainer>。里面的错误边界、通知条，
 * 和“先读本地快照再画”在这里。
 */
import React from 'react';
import { createRoot } from 'react-dom/client';
import { ErrorBoundary } from 'react-error-boundary';

import RoutesComponent from './app.tsx';
import { primeBoot } from '@client/src/data/snapCache';
import { primePendingOps } from '@client/src/data/pendingOps';
import { prefetchBootSnapshot, seedBootMeta } from '@client/src/hooks/use-workbench';
import { installCoveyBrandHeadGuard, setCoveyDocTitle } from '@client/src/cv/brandHead';

type ErrorRenderer = React.ComponentType<{ error: Error; resetErrorBoundary: (...args: any[]) => void }>;

/** AppContainer 里面的部分：页面的路由，出错时画 ErrorRender（平台的或垫片）；通知条已迁入 .cv 主题子树内渲染 */
export const AppBody: React.FC<{ ErrorRender: ErrorRenderer }> = ({ ErrorRender }) => (
  <ErrorBoundary fallbackRender={({ error, resetErrorBoundary }) => <ErrorRender error={error as Error} resetErrorBoundary={resetErrorBoundary} />}>
    <RoutesComponent />
  </ErrorBoundary>
);

/** 首行并行预取快照（直达 /apps/ 应用页时自动跳过，避免抢占应用首屏带宽），并同时读本地快照与未确认操作（IndexedDB，最多等 150 毫秒）再画 */
export function mountApp(app: React.ReactElement): void {
  setCoveyDocTitle('Covey · 我的 AI 团队');
  installCoveyBrandHeadGuard();
  prefetchBootSnapshot();
  const opsReady: Promise<number> = primePendingOps();
  void primeBoot().finally(() => {
    void opsReady.finally(() => {
      seedBootMeta();
      createRoot(document.getElementById('root')!).render(app);
    });
  });
}
