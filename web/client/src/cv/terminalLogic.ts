/**
 * 内嵌直连 Web Terminal 纯逻辑（不依赖 xterm 与 React，供组件和 Node 单测共用）。
 * 覆盖能力探测、黏滞 Ctrl 组合键映射、特殊按键 ANSI 序列、断线诊断与抽屉高度约束。
 */
import type { SettingsResponse, TerminalCapability, TerminalTicketResult } from '@shared/api.interface';

export type TerminalConnState = 'idle' | 'ticket' | 'connecting' | 'connected' | 'reconnecting' | 'disconnected';

export type SpecialKeyName = 'TAB' | 'ESC' | 'UP' | 'DOWN' | 'LEFT' | 'RIGHT';

export const SPECIAL_KEY_SEQ: Readonly<Record<SpecialKeyName, string>> = {
  TAB: '\t',
  ESC: '\x1b',
  UP: '\x1b[A',
  DOWN: '\x1b[B',
  LEFT: '\x1b[D',
  RIGHT: '\x1b[C',
};

export const RECONNECT_DELAYS_MS: readonly number[] = [1000, 2000, 4000, 8000, 15000];
export const HEARTBEAT_INTERVAL_MS = 25000;
export const DRAWER_MIN_HEIGHT = 220;
export const DRAWER_DEFAULT_HEIGHT = 360;

export function terminalCapabilityOf(settings: SettingsResponse | null | undefined): TerminalCapability | null {
  const cap = settings?.data?.capabilities?.terminal;
  if (!cap || cap.enabled !== true || typeof cap.ws_url !== 'string' || !cap.ws_url.trim()) {
    return null;
  }
  const ops = settings?.data?.ops;
  if (Array.isArray(ops) && !ops.includes('terminal_ticket')) {
    return null;
  }
  return cap;
}

export function isTerminalEnabled(settings: SettingsResponse | null | undefined): boolean {
  return terminalCapabilityOf(settings) !== null;
}

/** 黏滞 Ctrl 键：将单个 ASCII 字母或控制符号映射为对应的 Ctrl 控制字节 */
export function ctrlCombo(input: string): string | null {
  if (!input || input.length !== 1) return null;
  const ch = input.toLowerCase();
  const code = ch.charCodeAt(0);
  if (code >= 97 && code <= 122) {
    return String.fromCharCode(code - 96);
  }
  if (ch === '[') return '\x1b';
  if (ch === '\\') return '\x1c';
  if (ch === ']') return '\x1d';
  if (ch === '^' || ch === '6') return '\x1e';
  if (ch === '_' || ch === '-') return '\x1f';
  return null;
}

export function clampDrawerHeight(height: number, viewportHeight: number): number {
  const maxH = Math.max(DRAWER_MIN_HEIGHT + 40, Math.floor(viewportHeight * 0.82));
  if (!Number.isFinite(height)) return Math.min(DRAWER_DEFAULT_HEIGHT, maxH);
  return Math.max(DRAWER_MIN_HEIGHT, Math.min(maxH, Math.round(height)));
}

export function parseTerminalTicket(raw: string): TerminalTicketResult | null {
  try {
    const parsed = JSON.parse(raw) as Partial<TerminalTicketResult>;
    if (
      !parsed
      || typeof parsed.ws_url !== 'string'
      || !parsed.ws_url
      || typeof parsed.ticket !== 'string'
      || !parsed.ticket
    ) {
      return null;
    }
    return {
      ws_url: parsed.ws_url,
      ticket: parsed.ticket,
      expires_at: typeof parsed.expires_at === 'number' ? parsed.expires_at : 0,
      cwd: typeof parsed.cwd === 'string' ? parsed.cwd : '',
      attach_id: typeof parsed.attach_id === 'string' ? parsed.attach_id : undefined,
      idle_minutes: typeof parsed.idle_minutes === 'number' ? parsed.idle_minutes : undefined,
      detach_minutes: typeof parsed.detach_minutes === 'number' ? parsed.detach_minutes : undefined,
    };
  } catch {
    return null;
  }
}

export function diagnoseTerminalError(code: number, serverCode?: string, fallbackMsg?: string): string {
  if (serverCode === 'AUTH_FAILED' || code === 4001) {
    return '一次性终端票据已失效或过期，请点「重连」重新申请票据。';
  }
  if (serverCode === 'MAX_SESSIONS' || code === 4003) {
    return fallbackMsg || '当前节点终端会话已达上限，请先结束其他会话再试。';
  }
  if (code === 4002) {
    return '该终端会话已在另一窗口接管，点击「重连」可切回本页。';
  }
  if (code === 1006 || code === 0) {
    return '直连 wss:// 握手失败或已断开：请确认已开启公司 VPN；如使用 Chrome 首次连接看到「允许访问本地网络」提示，请点允许后重试。';
  }
  if (fallbackMsg) return fallbackMsg;
  return `终端连接已断开（代码 ${code}），可点击「重连」恢复会话。`;
}

export function shortCwdName(cwd: string): string {
  const parts = cwd.split('/').filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '/';
}

export function normalizeCwd(cwd: string): string {
  const trimmed = String(cwd || '').trim();
  if (!trimmed) return '';
  return trimmed.length > 1 ? trimmed.replace(/\/+$/u, '') : trimmed;
}

export interface TerminalSessionTarget {
  cwd: string;
  topicKey: string;
  sessionId: string;
  sessionCwd: string;
}

/** 决定打开终端时是否复用已有 sessionId：跨目录或无 cwd 跨话题时强制新建，同目录或侧栏重开时保留原会话 */
export function resolveOpenTerminal(
  prev: TerminalSessionTarget,
  opts?: { cwd?: string; topicKey?: string },
): TerminalSessionTarget {
  const reqCwd = opts?.cwd !== undefined ? normalizeCwd(opts.cwd) : '';
  const prevBoundCwd = normalizeCwd(prev.sessionCwd || prev.cwd);
  const nextCwd = reqCwd || normalizeCwd(prev.cwd);
  const nextTopic = opts?.topicKey !== undefined ? opts.topicKey : prev.topicKey;
  const cwdMismatch = Boolean(reqCwd && prevBoundCwd && reqCwd !== prevBoundCwd);
  const topicSwitchedWithoutCwd = Boolean(!reqCwd && opts?.topicKey && prev.topicKey && opts.topicKey !== prev.topicKey);
  if (cwdMismatch || topicSwitchedWithoutCwd) {
    return { cwd: nextCwd, topicKey: nextTopic, sessionId: '', sessionCwd: '' };
  }
  return {
    cwd: nextCwd,
    topicKey: nextTopic,
    sessionId: prev.sessionId,
    sessionCwd: prev.sessionCwd,
  };
}

export interface TerminateActionPlan {
  ok: boolean;
  keepSessionId: string;
  terminating: boolean;
  bannerTone: 'info' | 'warn' | 'err';
  bannerText: string;
}

/** 点击「结束」时根据 WS 发送结果决定状态：未连接时保留 sessionId 与重连入口，已发送时等待服务端确认 */
export function planTerminateAction(sent: boolean, currentSessionId: string): TerminateActionPlan {
  if (!sent) {
    return {
      ok: false,
      keepSessionId: currentSessionId,
      terminating: false,
      bannerTone: 'err',
      bannerText: '未连接，无法通知本机结束，请先重连后再结束。',
    };
  }
  return {
    ok: true,
    keepSessionId: currentSessionId,
    terminating: true,
    bannerTone: 'info',
    bannerText: '正在结束终端会话并回收本机进程组…',
  };
}

export interface TerminateCloseResolution {
  confirmed: boolean;
  nextSessionId: string;
  bannerTone: 'warn' | 'err';
  bannerText: string;
}

/** 处理结束请求发出后 WS 关闭事件：仅正常关闭（1000）视为确认收口，异常断线保留 sessionId 供重连确认 */
export function resolveTerminateClose(code: number, currentSessionId: string): TerminateCloseResolution {
  if (code === 1000) {
    return {
      confirmed: true,
      nextSessionId: '',
      bannerTone: 'warn',
      bannerText: '已结束终端会话并回收本机进程组。',
    };
  }
  return {
    confirmed: false,
    nextSessionId: currentSessionId,
    bannerTone: 'err',
    bannerText: '未收到本机结束确认（连接已断开），已保留会话标识，请先重连后再结束。',
  };
}

/** 连接代际与目标目录守卫：防止票据等待中或握手未 ready 时跨目录切换被旧请求/旧连接回写覆盖 */
export interface ConnectGuard {
  seq: number;
  targetCwd: string;
  sessionCwd: string;
}

export function createConnectGuard(initialCwd = ''): ConnectGuard {
  const norm = normalizeCwd(initialCwd);
  return { seq: 0, targetCwd: norm, sessionCwd: norm };
}

export function beginConnectAttempt(guard: ConnectGuard, targetCwd: string, clearSessionCwd: boolean): number {
  guard.seq += 1;
  guard.targetCwd = normalizeCwd(targetCwd);
  if (clearSessionCwd) {
    guard.sessionCwd = '';
  }
  return guard.seq;
}

export function isCurrentAttempt(guard: ConnectGuard, seq: number): boolean {
  return guard.seq === seq;
}

export function shouldSwitchWorkspaceOnCwdChange(
  guard: ConnectGuard,
  nextUiCwd: string,
  nextUiSessionId: string,
): boolean {
  const nextNorm = normalizeCwd(nextUiCwd);
  if (!nextNorm || nextUiSessionId) return false;
  const activeTarget = normalizeCwd(guard.targetCwd || guard.sessionCwd);
  return Boolean(activeTarget && nextNorm !== activeTarget);
}
