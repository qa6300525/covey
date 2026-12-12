/**
 * 内置网页签纯函数与状态派生：连接档位、驾驶权四态文案、画面坐标映射、键鼠映射、
 * 直连二进制帧解析、令牌选取、查询参数 ?tab=browser 处理与「交给当前话题」格式构造。
 * 零 React / DOM 运行时依赖，供页面组件与单测直接共用。
 */
import type {
  BrowserControl,
  BrowserData,
  BrowserLive,
  BrowserRequest,
  BrowserSession,
} from '@shared/api.interface';

export const BROWSER_KEY = ['browser'] as const;

export type BrowserConnTier = 'probing' | 'live' | 'progress' | 'unconfigured';

export interface BrowserPageSize {
  w: number;
  h: number;
}

export interface BrowserRectLike {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface BrowserMappedPoint {
  x: number;
  y: number;
  /** 点击落点相对画面绘制区域的百分比（0..100），供触点圆环反馈定位 */
  pctX: number;
  pctY: number;
  inside: boolean;
}

export interface ParsedLiveFrame {
  seq: number;
  w: number;
  h: number;
  jpeg: Uint8Array;
}

export interface BrowserUrlParts {
  raw: string;
  host: string;
  path: string;
  secure: boolean;
  empty: boolean;
}

export interface BrowserControlCopy {
  control: BrowserControl;
  title: string;
  shortLabel: string;
  detail: string;
  showDriveStrip: boolean;
  lockedForHuman: boolean;
  isConfirm: boolean;
}

export interface BrowserConnCopy {
  tier: BrowserConnTier;
  dot: 'live' | 'progress' | 'warn';
  label: string;
  shortLabel: string;
  detail: string;
}

/** 后端是否支持网页签数据约定（v94 起支持 browser_op 与 GET /api/browser） */
export function isBrowserSupported(ops?: readonly string[], contract?: number): boolean {
  if (Array.isArray(ops)) return ops.includes('browser_op');
  if (typeof contract === 'number' && Number.isFinite(contract)) return contract >= 94;
  return false;
}

/** 从 URL 查询串里识别 ?tab=browser 直达标记 */
export function hasBrowserTabQuery(search: string): boolean {
  if (!search) return false;
  return new URLSearchParams(search).get('tab') === 'browser';
}

/** 消费 ?tab=browser 后从查询串移除该参数，保留其余参数 */
export function stripBrowserTabQuery(search: string): string {
  if (!search) return '';
  const sp = new URLSearchParams(search);
  if (sp.get('tab') !== 'browser') return search;
  sp.delete('tab');
  const next: string = sp.toString();
  return next ? `?${next}` : '';
}

/** 拆解网址用于地址胶囊（域名高亮、路径弱化），无效或空串安全回落 */
export function splitBrowserUrl(rawUrl: string): BrowserUrlParts {
  const raw: string = String(rawUrl || '').trim();
  if (!raw || raw === 'about:blank') {
    return { raw: '', host: '等待打开页面', path: '', secure: false, empty: true };
  }
  try {
    const u = new URL(raw);
    const tail: string = `${u.pathname === '/' ? '' : u.pathname}${u.search}${u.hash}`;
    return {
      raw,
      host: u.host || raw,
      path: tail,
      secure: u.protocol === 'https:',
      empty: false,
    };
  } catch {
    return { raw, host: raw, path: '', secure: raw.startsWith('https://'), empty: false };
  }
}

/** 地址栏编辑提交时补齐协议并只放行 http / https */
export function normalizeNavUrl(rawInput: string): string | null {
  const trimmed: string = rawInput.trim();
  if (!trimmed) return null;
  const candidate: string = /^https?:\/\//iu.test(trimmed) ? trimmed : `https://${trimmed}`;
  try {
    const u = new URL(candidate);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    return u.toString();
  } catch {
    return null;
  }
}

/** 根据后端会话与直连状态派生四态驾驶权展示文案 */
export function describeBrowserControl(
  control: BrowserControl,
  topicLabel: string,
  request: BrowserRequest | null,
  opts: { title?: string; warned?: boolean; returnsIn?: number | null } = {},
): BrowserControlCopy {
  const who: string = topicLabel || '当前话题';
  const isConfirm: boolean = Boolean(request && request.kind === 'confirm');
  if (control === 'watching') {
    return {
      control,
      title: '你在看',
      shortLabel: '你在看',
      detail: `${who} 未操作页面，点击画布可直接操作`,
      showDriveStrip: false,
      lockedForHuman: false,
      isConfirm: false,
    };
  }
  if (control === 'agent') {
    const pageHint: string = opts.title ? `正在查看「${opts.title}」` : '正在操作当前页面';
    return {
      control,
      title: `${who} 正在操作`,
      shortLabel: '操作中',
      detail: pageHint,
      showDriveStrip: true,
      lockedForHuman: true,
      isConfirm: false,
    };
  }
  if (control === 'need_human') {
    const reason: string = request?.reason?.trim()
      || (isConfirm ? '涉及改数据操作，需要你确认后再继续' : '需要你完成登录、扫码或验证码后交还');
    return {
      control,
      title: isConfirm ? '请你确认' : '请你接手',
      shortLabel: '等你接手',
      detail: `${reason}，${who} 已暂停`,
      showDriveStrip: true,
      lockedForHuman: false,
      isConfirm,
    };
  }
  const idleNote: string = opts.warned && typeof opts.returnsIn === 'number'
    ? `闲置提醒：约 ${Math.max(1, Math.round(opts.returnsIn))} 秒后自动交还`
    : `${who} 已暂停等待`;
  return {
    control: 'human',
    title: '你在操作',
    shortLabel: '你在操作',
    detail: idleNote,
    showDriveStrip: true,
    lockedForHuman: false,
    isConfirm: false,
  };
}

/** 连接档位徽标与说明 */
export function connTierMeta(tier: BrowserConnTier, rttMs?: number | null): BrowserConnCopy {
  if (tier === 'live') {
    const latency: string = typeof rttMs === 'number' && Number.isFinite(rttMs) && rttMs >= 0
      ? `${Math.max(1, Math.round(rttMs))} ms`
      : '已直连';
    return {
      tier,
      dot: 'live',
      label: '实时',
      shortLabel: latency,
      detail: '已通过开发机回环 WebSocket 内存直传，页面有变化才推帧，鼠标、滚轮与中文输入法即时响应。',
    };
  }
  if (tier === 'unconfigured') {
    return {
      tier,
      dot: 'warn',
      label: '看进度 · 未配直连',
      shortLabel: '约 1–2 秒',
      detail: '当前连不上开发机直连端口，已自动退回看进度档（变化时刷新，约 1–2 秒一张）；扫码、点确认与输入仍可用。',
    };
  }
  if (tier === 'probing') {
    return {
      tier,
      dot: 'progress',
      label: '检测直连…',
      shortLabel: '检测中',
      detail: '正在检测开发机直连实时通道，连不上会自动退回看进度档。',
    };
  }
  return {
    tier: 'progress',
    dot: 'progress',
    label: '看进度',
    shortLabel: '约 1–2 秒',
    detail: '当前通过同步链路看进度（页面变化时刷新，约 1–2 秒一张）；点击、按键、接管与整段输入均可用。',
  };
}

/** 构造可供用户一键复制的端口转发命令 */
export function resolveSshCommand(live: BrowserLive | null | undefined): string {
  const fromServer: string = (live?.ssh ?? '').trim();
  if (fromServer) return fromServer;
  const port: number = live?.port && live.port > 0 ? live.port : 18766;
  const host: string = (live?.host ?? '').trim() || 'dev';
  return `ssh -N -L ${port}:127.0.0.1:${port} ${host}`;
}

/** 解析直连 WebSocket 二进制帧：'F'(1B) + seq(uint32 BE) + w(uint16 BE) + h(uint16 BE) + JPEG */
export function parseLiveFramePacket(buffer: ArrayBuffer): ParsedLiveFrame | null {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength <= 9) return null;
  const view = new DataView(buffer);
  if (view.getUint8(0) !== 0x46) return null;
  const seq: number = view.getUint32(1, false);
  const w: number = view.getUint16(5, false);
  const h: number = view.getUint16(7, false);
  if (w <= 0 || h <= 0) return null;
  return { seq, w, h, jpeg: new Uint8Array(buffer, 9) };
}

/**
 * 将视口指针坐标映射到远端页面 CSS 像素坐标：
 * 画布使用 object-fit: contain 等比居中显示时，先算出真实绘制子矩形（去除上下或左右留白），再按 pageSize 换算。
 */
export function mapClientPointToBrowserCss(
  clientX: number,
  clientY: number,
  box: BrowserRectLike,
  pageSize: BrowserPageSize,
): BrowserMappedPoint {
  const pageW: number = pageSize.w > 0 ? pageSize.w : 1280;
  const pageH: number = pageSize.h > 0 ? pageSize.h : 800;
  if (box.width <= 0 || box.height <= 0) {
    return { x: 0, y: 0, pctX: 0, pctY: 0, inside: false };
  }
  const pageAspect: number = pageW / pageH;
  const boxAspect: number = box.width / box.height;
  let drawW: number = box.width;
  let drawH: number = box.height;
  let offsetX = 0;
  let offsetY = 0;
  if (boxAspect > pageAspect) {
    drawH = box.height;
    drawW = drawH * pageAspect;
    offsetX = (box.width - drawW) / 2;
  } else {
    drawW = box.width;
    drawH = drawW / pageAspect;
    offsetY = (box.height - drawH) / 2;
  }
  const relX: number = clientX - box.left - offsetX;
  const relY: number = clientY - box.top - offsetY;
  const inside: boolean = relX >= 0 && relX <= drawW && relY >= 0 && relY <= drawH;
  const clampedX: number = Math.max(0, Math.min(drawW, relX));
  const clampedY: number = Math.max(0, Math.min(drawH, relY));
  return {
    x: Math.round((clampedX / drawW) * pageW),
    y: Math.round((clampedY / drawH) * pageH),
    pctX: Math.round(((offsetX + clampedX) / box.width) * 1000) / 10,
    pctY: Math.round(((offsetY + clampedY) / box.height) * 1000) / 10,
    inside,
  };
}

export interface BrowserKeyEventLike {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
}

export type MappedBrowserKey =
  | { kind: 'copy' }
  | { kind: 'cut' }
  | { kind: 'paste' }
  | { kind: 'cmd'; name: 'selectAll' | 'undo' | 'redo' }
  | { kind: 'key'; key: string };

const MODIFIER_ONLY_KEYS = new Set(['Control', 'Meta', 'Alt', 'Shift', 'CapsLock', 'NumLock', 'ScrollLock']);

/** 把浏览器键盘事件转为常驻浏览器 input 事件（中文输入法组字期返回 null 交由 compositionend 整段发送） */
export function mapKeyboardEventToBrowserInput(e: BrowserKeyEventLike): MappedBrowserKey | null {
  if (e.isComposing || e.keyCode === 229 || e.key === 'Process' || e.key === 'Dead') return null;
  if (!e.key || MODIFIER_ONLY_KEYS.has(e.key)) return null;
  const primary: boolean = (e.ctrlKey || e.metaKey) && !e.altKey;
  const lower: string = e.key.toLowerCase();
  if (primary && !e.shiftKey) {
    if (lower === 'c') return { kind: 'copy' };
    if (lower === 'x') return { kind: 'cut' };
    if (lower === 'v') return { kind: 'paste' };
    if (lower === 'a') return { kind: 'cmd', name: 'selectAll' };
    if (lower === 'z') return { kind: 'cmd', name: 'undo' };
    if (lower === 'y') return { kind: 'cmd', name: 'redo' };
  }
  if (primary && e.shiftKey && lower === 'z') {
    return { kind: 'cmd', name: 'redo' };
  }
  const mods: string[] = [];
  if (e.ctrlKey) mods.push('Control');
  if (e.metaKey) mods.push('Meta');
  if (e.altKey) mods.push('Alt');
  if (e.shiftKey && e.key.length > 1) mods.push('Shift');
  return { kind: 'key', key: mods.length ? `${mods.join('+')}+${e.key}` : e.key };
}

/** 选出当前可用的一次性令牌：优先直连下发的续约令牌，次选同步数据里的令牌，跳过已用过或已过期的 */
export function pickUsableTicket(opts: {
  renewedTicket?: string;
  renewedExpiresAt?: number;
  sessionTicket?: string;
  sessionExpiresAt?: number;
  consumedTickets: ReadonlySet<string>;
  nowSec: number;
}): string | null {
  const check = (ticket: string | undefined, exp: number | undefined): string | null => {
    const clean: string = (ticket ?? '').trim();
    if (!clean || opts.consumedTickets.has(clean)) return null;
    if (typeof exp === 'number' && exp > 0 && exp <= opts.nowSec + 2) return null;
    return clean;
  };
  return check(opts.renewedTicket, opts.renewedExpiresAt)
    ?? check(opts.sessionTicket, opts.sessionExpiresAt);
}

/** 判断按 Esc 是否应该立即接管网页：仅本窗格聚焦且无打开浮层、未组字、焦点不在可编辑输入框时接管 */
export function shouldEscTakeover(opts: {
  control: BrowserControl;
  hasOpenPopover: boolean;
  editing: boolean;
  composing: boolean;
  inModal: boolean;
  paneFocused?: boolean;
}): boolean {
  if (opts.paneFocused === false) return false;
  if (opts.hasOpenPopover || opts.editing || opts.composing || opts.inModal) return false;
  return opts.control === 'agent' || opts.control === 'need_human';
}

/** 直连 WS 断线后的指数退避重连延时（1.2s 起步翻倍，封顶 30s） */
export function liveReconnectDelayMs(attempt: number): number {
  const safe: number = Math.max(0, Math.min(6, Math.floor(attempt)));
  return Math.min(30000, 1200 * (2 ** safe));
}

/** 生成放入话题输入框的「交给当前话题」摘录草稿（不自动发送） */
export function formatBrowserHandoverText(opts: {
  kind: 'page' | 'selection';
  title: string;
  url: string;
  selection?: string;
}): string {
  const title: string = opts.title.trim() || '当前网页';
  const url: string = opts.url.trim();
  if (opts.kind === 'selection') {
    const picked: string = (opts.selection ?? '').trim();
    if (!picked) return '';
    const header: string = url ? `> 来自网页签「${title}」（${url}）的选中文字：` : `> 来自网页签「${title}」的选中文字：`;
    const quoted: string = picked.split(/\r?\n/u).map((line: string) => `> ${line}`).join('\n');
    return `${header}\n${quoted}\n\n`;
  }
  const lines: string[] = [`> 来自网页签：${title}`];
  if (url) lines.push(`> 地址：${url}`);
  return `${lines.join('\n')}\n\n`;
}

/** 把实时推送的 drive 对象规范化为四态 control */
export function controlFromLiveDrive(drive: {
  state?: string;
  requests?: readonly BrowserRequest[];
} | null | undefined): BrowserControl {
  if (!drive) return 'watching';
  if (drive.state === 'human') return 'human';
  if (Array.isArray(drive.requests) && drive.requests.length > 0) return 'need_human';
  if (drive.state === 'harness') return 'agent';
  return 'watching';
}

/** 识别两次轮询之间后台新出现的浏览器会话（仅在所属话题或专项负责人页正处于当前可见窗格时自动出预览签，不抢焦点） */
export function diffNewBackgroundSessions(
  knownKeys: ReadonlySet<string>,
  sessions: readonly BrowserSession[],
): BrowserSession[] {
  return sessions.filter((s: BrowserSession) => Boolean(s.topic_key) && !knownKeys.has(s.topic_key));
}

/** 根据当前是否打开网页签、是否有活跃会话及连接档位决定 /api/browser 轮询间隔 */
export function browserPollIntervalMs(opts: {
  hasOpenBrowserTab: boolean;
  openTabUsingProgress: boolean;
  openTabHasSession?: boolean;
  data: BrowserData | null | undefined;
}): number {
  if (opts.hasOpenBrowserTab) {
    if (opts.openTabHasSession === false) {
      return opts.data && !opts.data.on ? 30000 : 8000;
    }
    return opts.openTabUsingProgress ? 2000 : 10000;
  }
  if (!opts.data) return 15000;
  if (!opts.data.on) return 60000;
  return opts.data.sessions.length > 0 ? 8000 : 30000;
}
