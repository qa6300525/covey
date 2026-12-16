import React from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { ErrorBoundary } from 'react-error-boundary';

import { AppContainer } from '@lark-apaas/client-toolkit/components/AppContainer';
import { ErrorRender } from '@lark-apaas/client-toolkit/components/ErrorRender';
import { logger } from '@lark-apaas/client-toolkit/logger';

import RoutesComponent from './app.tsx';
import './index.css';
import { createPortal } from 'react-dom';
import { Toaster } from '@client/src/components/ui/sonner';
import { ThemeLayer } from '@client/src/cv/ThemeLayer';
import { installCoveyBrandHeadGuard } from './cv/brandHead';

// 防御 Chrome 翻译或第三方浏览器插件外部改写 DOM 节点导致 React 抛出 NotFoundError (insertBefore / removeChild) 整页白屏（React #11538）
if (typeof Node === 'function' && Node.prototype) {
  const origRemoveChild = Node.prototype.removeChild;
  Node.prototype.removeChild = function <T extends Node>(child: T): T {
    if (child && child.parentNode !== this) {
      logger.warn('[covey] skipped removeChild on detached node');
      return child;
    }
    return origRemoveChild.call(this, child) as T;
  };
  const origInsertBefore = Node.prototype.insertBefore;
  Node.prototype.insertBefore = function <T extends Node>(newNode: T, referenceNode: Node | null): T {
    if (referenceNode && referenceNode.parentNode !== this) {
      logger.warn('[covey] fallback insertBefore on detached referenceNode');
      return this.appendChild(newNode);
    }
    return origInsertBefore.call(this, newNode, referenceNode) as T;
  };
}

const CLIENT_BASE_PATH = process.env.CLIENT_BASE_PATH || '/';
installCoveyBrandHeadGuard(CLIENT_BASE_PATH);

/** React 接管首屏时摘除残留的静态冷启骨架并标记 bootReady */
function dismissBootSkeleton(): void {
  if (typeof document === 'undefined') return;
  document.documentElement.dataset.bootReady = '1';
  const ph: HTMLElement | null = document.getElementById('boot-ph');
  if (ph && ph.parentNode) ph.parentNode.removeChild(ph);
}

const MainApp = () => {
  return (
    <BrowserRouter basename={CLIENT_BASE_PATH}>
      <AppContainer defaultTheme="light">
        <ErrorBoundary
          fallbackRender={({ error, resetErrorBoundary }) => (
            <ErrorRender
              error={error as Error}
              resetErrorBoundary={resetErrorBoundary}
            />
          )}
        >
          <RoutesComponent />
          {/* 套上配色层：浅色主题下提示框不再是黑底（T86 体检 #20a） */}
          {createPortal(<ThemeLayer><Toaster /></ThemeLayer>, document.body)}
        </ErrorBoundary>
      </AppContainer>
    </BrowserRouter>
  );
};

const rootEl: HTMLElement = document.getElementById('root')!;
dismissBootSkeleton();
createRoot(rootEl).render(<MainApp />);
