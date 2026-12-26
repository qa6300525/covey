/**
 * 内嵌终端面板轻量状态存储（不导入 xterm，保证未打开终端时零包体开销）。
 */
import { useSyncExternalStore } from 'react';
import { DRAWER_DEFAULT_HEIGHT, normalizeCwd, resolveOpenTerminal, type TerminalConnState } from './terminalLogic';

export interface TerminalUiState {
  open: boolean;
  maximized: boolean;
  height: number;
  cwd: string;
  topicKey: string;
  sessionId: string;
  sessionCwd: string;
  connState: TerminalConnState;
}

let state: TerminalUiState = {
  open: false,
  maximized: false,
  height: DRAWER_DEFAULT_HEIGHT,
  cwd: '',
  topicKey: '',
  sessionId: '',
  sessionCwd: '',
  connState: 'idle',
};

const listeners = new Set<() => void>();

function set(patch: Partial<TerminalUiState>): void {
  state = { ...state, ...patch };
  listeners.forEach((fn: () => void) => fn());
}

export function useTerminalUi(): TerminalUiState {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
  );
}

export function openTerminal(opts?: { cwd?: string; topicKey?: string }): void {
  const next = resolveOpenTerminal(state, opts);
  set({ open: true, ...next });
}

export function hideTerminal(): void {
  set({ open: false });
}

export function toggleTerminal(opts?: { cwd?: string; topicKey?: string }): void {
  const reqCwd = opts?.cwd !== undefined ? normalizeCwd(opts.cwd) : '';
  const boundCwd = normalizeCwd(state.sessionCwd || state.cwd);
  if (state.open && (!reqCwd || !boundCwd || reqCwd === boundCwd)) {
    hideTerminal();
  } else {
    openTerminal(opts);
  }
}

export function setTerminalMaximized(maximized: boolean): void {
  set({ maximized });
}

export function setTerminalHeight(height: number): void {
  set({ height });
}

export function setTerminalCwd(cwd: string): void {
  set({ cwd: normalizeCwd(cwd), sessionId: '', sessionCwd: '' });
}

export function updateTerminalRuntime(patch: {
  sessionId?: string;
  sessionCwd?: string;
  connState?: TerminalConnState;
  cwd?: string;
}): void {
  set(patch);
}
