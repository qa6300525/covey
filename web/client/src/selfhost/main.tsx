import React from 'react';
import { createRoot } from 'react-dom/client';
import { createPortal } from 'react-dom';
import { BrowserRouter } from 'react-router-dom';
import { ErrorBoundary } from 'react-error-boundary';

import { AppContainer } from './AppContainer';
import { ErrorRender } from './ErrorRender';
import RoutesComponent from '../app.tsx';
import './index.css';
import { Toaster } from '@client/src/components/ui/sonner';
import { ThemeLayer } from '@client/src/cv/ThemeLayer';

/** React 接管首屏时摘除残留的静态冷启骨架并标记 bootReady（与妙搭入口 index.tsx 保持一致） */
export function dismissBootSkeleton(): void {
  if (typeof document === 'undefined') return;
  document.documentElement.dataset.bootReady = '1';
  const ph: HTMLElement | null = document.getElementById('boot-ph');
  if (ph && ph.parentNode) ph.parentNode.removeChild(ph);
}

const MainApp = () => (
  <BrowserRouter basename="/">
    <AppContainer defaultTheme="light">
      <ErrorBoundary fallbackRender={({ error, resetErrorBoundary }) => <ErrorRender error={error as Error} resetErrorBoundary={resetErrorBoundary} />}>
        <RoutesComponent />
        {createPortal(<ThemeLayer><Toaster /></ThemeLayer>, document.body)}
      </ErrorBoundary>
    </AppContainer>
  </BrowserRouter>
);

const rootEl: HTMLElement = document.getElementById('root')!;
dismissBootSkeleton();
createRoot(rootEl).render(<MainApp />);
