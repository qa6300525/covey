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
    return '直连 wss:// 握手失败或已中断：请确认已开启公司 VPN；如使用 Chrome 首次连接看到「允许访问本地网络」提示，请点允许后重试。';
  }
  if (fallbackMsg) return fallbackMsg;
  return `终端连接已断开（代码 ${code}），可点击「重连」恢复会话。`;
}

export function shortCwdName(cwd: string): string {
  const parts = cwd.split('/').filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '/';
}
