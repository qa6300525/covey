/**
 * 内嵌终端面板轻量状态存储（不导入 xterm，保证未打开终端时零包体开销）。
 */
import { useSyncExternalStore } from 'react';
import { DRAWER_DEFAULT_HEIGHT, type TerminalConnState } from './terminalLogic';

export interface TerminalUiState {
  open: boolean;
  maximized: boolean;
  height: number;
  cwd: string;
  topicKey: string;
  sessionId: string;
  connState: TerminalConnState;
}

let state: TerminalUiState = {
  open: false,
  maximized: false,
  height: DRAWER_DEFAULT_HEIGHT,
  cwd: '',
  topicKey: '',
  sessionId: '',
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
  const nextCwd = opts?.cwd !== undefined ? opts.cwd : state.cwd;
  const nextTopic = opts?.topicKey !== undefined ? opts.topicKey : state.topicKey;
  set({ open: true, cwd: nextCwd, topicKey: nextTopic });
}

export function hideTerminal(): void {
  set({ open: false });
}

export function toggleTerminal(opts?: { cwd?: string; topicKey?: string }): void {
  if (state.open) {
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
  set({ cwd, sessionId: '' });
}

export function updateTerminalRuntime(patch: { sessionId?: string; connState?: TerminalConnState; cwd?: string }): void {
  set(patch);
}
