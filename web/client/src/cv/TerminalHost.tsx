/**
 * 内嵌终端懒加载宿主：未开启 COVEY_TERMINAL_LISTEN 或未打开抽屉时零 DOM、零 xterm 包体加载。
 */
import React, { Suspense, lazy } from 'react';
import { useSettings } from '@client/src/hooks/use-workbench';
import { terminalCapabilityOf } from './terminalLogic';
import { useTerminalUi } from './terminalStore';

const LazyTerminalPane = lazy(() => import('./TerminalPane'));

export const TerminalHost: React.FC = () => {
  const { data: settings } = useSettings();
  const ui = useTerminalUi();
  const cap = terminalCapabilityOf(settings);
  if (!cap || !ui.open) return null;
  return (
    <Suspense
      fallback={(
        <div className="cv-term-loading" role="status">
          正在载入内嵌终端…
        </div>
      )}
    >
      <LazyTerminalPane capability={cap} />
    </Suspense>
  );
};
