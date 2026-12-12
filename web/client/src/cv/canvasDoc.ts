/**
 * 网页工作台隔离沙箱图解的文档拼装、安全消息校验、导航计数守卫与匹配工具（v89，零 React / DOM 依赖，Node 单测直接导入）。
 * - 使用严格 CSP（default-src 'none'; connect-src 'none'）与无 allow-same-origin 的 iframe srcdoc 隔离执行；
 * - 网页端使用工作台暖石浅/深语义色板（飞书与分享 PNG 仍保留 figure.css 原配色），并与 figure.css 共享同一套语义变量与布局类；
 * - 主页面仅接受经随机实例令牌校验的只读交互事件（resize / select / selection / error / nav），写动作（摘录/追问）只由宿主按钮触发。
 */
import type { NativeKvItem, TurnCanvas } from '@shared/api.interface';

export const CANVAS_MSG_TAG = '__coveyCanvas';
export const CANVAS_MIN_HEIGHT = 120;
export const CANVAS_MAX_INLINE_HEIGHT = 1400;
export const CANVAS_DEFAULT_HEIGHT = 300;

export const CANVAS_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none';";

const SANS_STACK =
  '"Covey Quote", -apple-system, BlinkMacSystemFont, "Segoe UI Variable Text", "Segoe UI", "Inter", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Noto Sans SC", "Noto Sans CJK SC", sans-serif';
const MONO_STACK =
  'ui-monospace, "SF Mono", SFMono-Regular, "JetBrains Mono", "Cascadia Mono", Menlo, Consolas, "Noto Sans Mono", monospace';

/** 沙箱内部基础样式：与 covey/assets/figure/figure.css 变量及类对齐，网页内自适应满宽并支持浅/深实时切换 */
export const CANVAS_BASE_CSS = `
:root, [data-theme="light"] {
  --sans: ${SANS_STACK};
  --mono: ${MONO_STACK};
  --bg: #FAF9F6;
  --surface: #FFFFFF;
  --cell: #F3F1EB;
  --line: rgba(28, 27, 24, 0.12);
  --fg: #1C1B18;
  --muted: #5B574E;
  --hl: #9A4600;
  --hl-soft: rgba(154, 70, 0, 0.11);
  --ok: #147548;
  --ok-soft: rgba(20, 117, 72, 0.12);
  --blue: #1F54C7;
  --blue-soft: rgba(31, 84, 199, 0.11);
  --red: #B82626;
  --red-soft: rgba(184, 38, 38, 0.11);
}
[data-theme="dark"] {
  --bg: #141311;
  --surface: #1E1D1A;
  --cell: #262420;
  --line: rgba(245, 240, 230, 0.12);
  --fg: #EFECE6;
  --muted: #A6A094;
  --hl: #F5A524;
  --hl-soft: rgba(245, 165, 36, 0.18);
  --ok: #3DD68C;
  --ok-soft: rgba(61, 214, 140, 0.18);
  --blue: #68A2FF;
  --blue-soft: rgba(104, 162, 255, 0.18);
  --red: #F47276;
  --red-soft: rgba(244, 114, 118, 0.18);
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--surface); color: var(--fg); }
body { width: 100%; max-width: 100%; font: 400 13px/1.55 var(--sans); -webkit-font-smoothing: antialiased; overflow-x: auto; }
.mono { font-family: var(--mono); }
.tabular { font-variant-numeric: tabular-nums; }
.fig { width: 100%; max-width: 100%; padding: 14px 16px; background: var(--surface); display: flex; flex-direction: column; gap: 12px; container-type: inline-size; }
.cap { color: var(--muted); font-size: 12px; }
.note { color: var(--muted); font-size: 11px; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.grow { flex: 1; min-width: 0; }
.arrow { text-align: center; color: var(--muted); line-height: 1; }
.grid-2, .grid-3 { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
.flow { display: flex; flex-direction: column; gap: 8px; }
.flow > .arrow { flex: none; }
@container (min-width: 460px) {
  .grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
}
@container (min-width: 480px) {
  .flow { flex-direction: row; align-items: stretch; gap: 8px; }
  .flow > .box { flex: 1; min-width: 0; }
  .flow > .arrow { display: flex; align-items: center; justify-content: center; transform: rotate(-90deg); }
}
@container (min-width: 560px) {
  .grid-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
}
.cells { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 4px; }
.cell { background: var(--cell); border-radius: 7px; text-align: center; padding: 5px 0 3px; min-width: 0; }
.cell b { display: block; font-size: 18px; font-weight: 500; }
.cell .sub { display: block; font-size: 11px; color: var(--muted); }
.cell.hl { background: var(--hl-soft); }
.cell.hl b { color: var(--hl); }
.cell.ok { background: var(--ok-soft); }
.cell.ok b { color: var(--ok); }
.lane { display: grid; grid-template-columns: 74px 1fr; align-items: center; gap: 6px; }
@container (min-width: 520px) {
  .lane { grid-template-columns: 112px 1fr; gap: 10px; }
}
.lane .name { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bits { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 1.5px; }
.bits i { height: 14px; border-radius: 2px; background: var(--cell); }
.bits i.on { background: var(--hl); }
.bits i.ok { background: var(--ok); }
.bits i.blue { background: var(--blue); }
.seg { display: flex; gap: 4px; }
.seg span { flex: 1; text-align: center; padding: 5px 0; border-radius: 8px; color: var(--muted); }
.seg .on { background: var(--cell); color: var(--fg); font-weight: 500; }
.stats { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 12px; }
@container (min-width: 560px) {
  .stats { grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); }
}
.stat .k { color: var(--muted); font-size: 12px; }
.stat .v { font-size: 20px; font-weight: 500; line-height: 1.3; font-variant-numeric: tabular-nums; }
.stat .u { color: var(--muted); font-size: 12px; margin-left: 3px; font-weight: 400; }
.meter { position: relative; height: 26px; }
.meter .track { position: absolute; left: 0; right: 0; top: 8px; height: 6px; border-radius: 3px; background: var(--cell); }
.meter .fill { position: absolute; left: 0; top: 8px; height: 6px; border-radius: 3px; background: var(--blue); }
.meter .mark { position: absolute; top: 3px; width: 2px; height: 16px; background: var(--fg); opacity: .55; }
.meter .lab { position: absolute; top: 19px; font-size: 11px; color: var(--muted); transform: translateX(-50%); white-space: nowrap; }
.box { border: 1px solid var(--line); background: var(--bg); border-radius: 10px; padding: 8px 10px; }
.box.hl { border-color: var(--hl); background: var(--hl-soft); }
.box.ok { border-color: var(--ok); background: var(--ok-soft); }
.box.blue { border-color: var(--blue); background: var(--blue-soft); }
[data-node] { cursor: pointer; transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease; }
[data-node]:hover { border-color: var(--blue); }
[data-node].is-selected { border-color: var(--blue); background: var(--blue-soft); box-shadow: 0 0 0 1px var(--blue); }
.result { text-align: center; padding: 9px 10px; border-radius: 10px; background: var(--cell); font-weight: 500; }
svg { max-width: 100%; height: auto; }
svg text { font-family: var(--sans); }
`.trim();

function escapeJsonScript(v: unknown): string {
  return JSON.stringify(v).replace(/</gu, '\\u003c').replace(/>/gu, '\\u003e').replace(/\u2028/gu, '\\u2028').replace(/\u2029/gu, '\\u2029');
}

export interface CanvasDocOptions {
  html: string;
  theme: 'light' | 'dark';
  varyName?: string;
  stateValue?: string;
  token: string;
  mode?: 'inline' | 'split';
}

/** 构造隔离 iframe 的 srcDoc：带严格 CSP、自适应暖石样式与带实例令牌的 postMessage 桥接脚本 */
export function buildCanvasSrcDoc(opts: CanvasDocOptions): string {
  const theme: 'light' | 'dark' = opts.theme === 'dark' ? 'dark' : 'light';
  const mode: 'inline' | 'split' = opts.mode === 'split' ? 'split' : 'inline';
  const figObj: Record<string, string> = { theme };
  if (opts.varyName && opts.stateValue !== undefined) {
    figObj[opts.varyName] = opts.stateValue;
  }
  const boot = escapeJsonScript({
    tag: CANVAS_MSG_TAG,
    token: opts.token,
    fig: figObj,
  });

  const bridgeScript = `
(function(){
  var BOOT = ${boot};
  window.FIG = Object.assign({}, BOOT.fig);
  function post(payload) {
    try {
      window.parent.postMessage(Object.assign({ __coveyCanvas: 1, token: BOOT.token }, payload), '*');
    } catch (_e) {}
  }
  window.COVEY_CANVAS = {
    select: function(label, detail) {
      post({ type: 'select', label: String(label || ''), detail: String(detail || '') });
    }
  };
  var lastH = 0;
  function measure() {
    var root = document.querySelector('.fig') || document.body;
    if (!root) return;
    var h = Math.ceil(Math.max(root.scrollHeight || 0, root.getBoundingClientRect().height || 0));
    if (h > 0 && Math.abs(h - lastH) >= 2) {
      lastH = h;
      post({ type: 'resize', height: h });
    }
  }
  window.addEventListener('message', function(ev) {
    var d = ev && ev.data;
    if (!d || d.__coveyCanvas !== 1 || d.token !== BOOT.token) return;
    if (d.type === 'theme' && (d.theme === 'light' || d.theme === 'dark')) {
      document.body.setAttribute('data-theme', d.theme);
      window.FIG.theme = d.theme;
      try {
        window.dispatchEvent(new CustomEvent('covey:theme', { detail: { theme: d.theme } }));
      } catch (_e) {}
      setTimeout(measure, 30);
    } else if (d.type === 'clear-selection') {
      document.querySelectorAll('[data-node].is-selected').forEach(function(el) {
        el.classList.remove('is-selected');
      });
    }
  });
  document.addEventListener('click', function(ev) {
    var target = ev.target && ev.target.closest ? ev.target.closest('[data-node]') : null;
    if (!target) return;
    var was = target.classList.contains('is-selected');
    document.querySelectorAll('[data-node].is-selected').forEach(function(el) {
      el.classList.remove('is-selected');
    });
    if (was) {
      post({ type: 'select', label: '', detail: '' });
      return;
    }
    target.classList.add('is-selected');
    var label = target.getAttribute('data-node') || '';
    var detail = target.getAttribute('data-detail') || (target.innerText || target.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 400);
    post({ type: 'select', label: label, detail: detail });
  });
  var selTimer = 0;
  function reportSelection() {
    if (selTimer) clearTimeout(selTimer);
    selTimer = setTimeout(function() {
      var sel = window.getSelection ? window.getSelection() : null;
      var txt = sel ? String(sel.toString() || '').replace(/\\s+/g, ' ').trim() : '';
      if (txt.length >= 2) {
        post({ type: 'selection', text: txt.slice(0, 1200) });
      }
    }, 120);
  }
  document.addEventListener('mouseup', reportSelection);
  document.addEventListener('keyup', reportSelection);
  window.addEventListener('pagehide', function(ev) {
    if (ev && ev.persisted) return;
    post({ type: 'nav' });
  });
  window.addEventListener('error', function(ev) {
    post({ type: 'error', message: String((ev && ev.message) || '脚本执行异常') });
  });
  window.addEventListener('unhandledrejection', function(ev) {
    var reason = ev && ev.reason;
    post({ type: 'error', message: String((reason && reason.message) || reason || '异步执行异常') });
  });
  window.addEventListener('load', function() {
    post({ type: 'ready' });
    measure();
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(measure, function(){});
    }
    if (typeof ResizeObserver !== 'undefined') {
      var ro = new ResizeObserver(function() { measure(); });
      ro.observe(document.querySelector('.fig') || document.body);
    }
    setTimeout(measure, 80);
    setTimeout(measure, 260);
  });
})();`.trim();

  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${CANVAS_CSP}"><style>${CANVAS_BASE_CSS}</style></head><body data-theme="${theme}" data-mode="${mode}"><script>${bridgeScript}</script>\n${opts.html}\n</body></html>`;
}

export type CanvasBridgeEvent =
  | { type: 'ready' }
  | { type: 'resize'; height: number }
  | { type: 'select'; label: string; detail: string }
  | { type: 'selection'; text: string }
  | { type: 'error'; message: string }
  | { type: 'nav' };

export interface CanvasLoadState {
  loads: number;
  allowTheme: boolean;
  navBlocked: boolean;
}

export interface CanvasTokenEntry {
  loads: number;
  ready: boolean;
  navBlocked: boolean;
  scriptError: boolean;
  syncedTheme: 'light' | 'dark';
}

export interface CanvasLoadTracker {
  setActive(token: string, bakedTheme: 'light' | 'dark'): CanvasTokenEntry;
  get(token: string, bakedTheme: 'light' | 'dark'): CanvasTokenEntry;
  isActive(token: string): boolean;
  onLoad(token: string, bakedTheme: 'light' | 'dark'): CanvasLoadState | null;
}

/** 按随机实例 token 隔离追踪沙箱 iframe 的加载计数与握手状态，避免轮询刷新或旧帧迟到 load 引发误判与闪烁 */
export function createCanvasLoadTracker(maxEntries = 4): CanvasLoadTracker {
  const map = new Map<string, CanvasTokenEntry>();
  let activeToken = '';
  const ensure = (token: string, bakedTheme: 'light' | 'dark'): CanvasTokenEntry => {
    const hit = map.get(token);
    if (hit) return hit;
    const fresh: CanvasTokenEntry = {
      loads: 0,
      ready: false,
      navBlocked: false,
      scriptError: false,
      syncedTheme: bakedTheme,
    };
    map.set(token, fresh);
    while (map.size > Math.max(2, maxEntries)) {
      const oldest = map.keys().next().value;
      if (oldest === undefined || oldest === activeToken) break;
      map.delete(oldest);
    }
    return fresh;
  };
  return {
    setActive(token: string, bakedTheme: 'light' | 'dark'): CanvasTokenEntry {
      activeToken = token;
      return ensure(token, bakedTheme);
    },
    get(token: string, bakedTheme: 'light' | 'dark'): CanvasTokenEntry {
      return ensure(token, bakedTheme);
    },
    isActive(token: string): boolean {
      return Boolean(token) && token === activeToken;
    },
    onLoad(token: string, bakedTheme: 'light' | 'dark'): CanvasLoadState | null {
      if (!token || token !== activeToken) return null;
      const st = ensure(token, bakedTheme);
      if (st.navBlocked || st.scriptError) return null;
      const next = advanceCanvasLoad(st.loads);
      st.loads = next.loads;
      if (next.navBlocked) st.navBlocked = true;
      return next;
    },
  };
}

/** 沙箱 iframe 加载计数状态机：首次 load 允许下发主题，第二次起判定为异常跳转并立即拦截 */
export function advanceCanvasLoad(prevLoads: number): CanvasLoadState {
  const loads: number = Math.max(0, Math.floor(prevLoads)) + 1;
  if (loads === 1) {
    return { loads, allowTheme: true, navBlocked: false };
  }
  return { loads, allowTheme: false, navBlocked: true };
}

/** 仅当首载完成、未被跳转拦截且收到初始 srcDoc 的 ready 握手时，才允许向沙箱下发带令牌的主题消息 */
export function canPushCanvasTheme(loads: number, navBlocked: boolean, ready = true): boolean {
  return loads === 1 && !navBlocked && ready;
}

function cleanPlainText(raw: unknown, maxLen: number): string {
  if (typeof raw !== 'string') return '';
  // 去掉控制字符（保留换行与常规空白），超出上限时明确补省略号避免静默截断
  const cleaned: string = raw
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/gu, '')
    .replace(/[ \t]+/gu, ' ')
    .trim();
  if (cleaned.length <= maxLen) return cleaned;
  return maxLen > 1 ? `${cleaned.slice(0, maxLen - 1)}…` : '…';
}

/** 校验并解包沙箱 iframe 发来的 postMessage：仅放行只读 UI 事件，写动作须由宿主按钮触发 */
export function parseCanvasMessage(raw: unknown, expectedToken: string): CanvasBridgeEvent | null {
  if (!expectedToken || !raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  if (o[CANVAS_MSG_TAG] !== 1 || o.token !== expectedToken || typeof o.type !== 'string') return null;
  switch (o.type) {
    case 'ready': {
      return { type: 'ready' };
    }
    case 'resize': {
      const h = Number(o.height);
      if (!Number.isFinite(h) || h <= 0) return null;
      return { type: 'resize', height: Math.max(80, Math.min(2400, Math.round(h))) };
    }
    case 'select': {
      return {
        type: 'select',
        label: cleanPlainText(o.label, 120),
        detail: cleanPlainText(o.detail, 800),
      };
    }
    case 'selection': {
      const text = cleanPlainText(o.text, 1200);
      return text ? { type: 'selection', text } : null;
    }
    case 'error': {
      return { type: 'error', message: cleanPlainText(o.message, 300) || '脚本执行异常' };
    }
    case 'nav': {
      return { type: 'nav' };
    }
    default:
      return null;
  }
}

/** 把图解与选中节点/选区整理为插入输入框的追问引用 */
export function formatCanvasAskPrompt(caption: string, label?: string, detail?: string): string {
  const cap = cleanPlainText(caption, 160);
  const node = cleanPlainText(label, 120);
  const det = cleanPlainText(detail, 500);
  const lines: string[] = [];
  if (cap && node) {
    lines.push(`> 图解「${cap}」 · 节点「${node}」`);
  } else if (cap) {
    lines.push(`> 图解「${cap}」`);
  } else if (node) {
    lines.push(`> 节点「${node}」`);
  }
  if (det && det !== node) {
    lines.push(`> ${det}`);
  }
  return lines.length ? `${lines.join('\n')}\n\n` : '';
}

/** 把图解与选中节点/选区整理为摘录进笔记的正文 */
export function formatCanvasExcerptText(caption: string, label?: string, detail?: string): string {
  const cap = cleanPlainText(caption, 160);
  const node = cleanPlainText(label, 120);
  const det = cleanPlainText(detail, 800);
  if (node && det && det !== node) return `【图解 · ${cap || '未命名'}】${node}：${det}`;
  if (node) return `【图解 · ${cap || '未命名'}】${node}`;
  if (det) return `【图解 · ${cap || '未命名'}】${det}`;
  return `【图解】${cap || '图解'}`;
}

/** 按 img:<id>（首选）或归一化标题（兜底）为正文里的 figure 块匹配本轮同步的画布 */
export function matchTurnCanvas(
  canvases: readonly TurnCanvas[] | undefined,
  states: readonly [string, string][],
  caption: string,
): { canvas: TurnCanvas; index: number } | null {
  if (!canvases?.length) return null;
  const imgIds = new Set<string>();
  for (const [, pic] of states) {
    if (typeof pic === 'string' && pic.startsWith('img:')) {
      imgIds.add(pic.slice(4).trim().toLowerCase());
    }
  }
  if (imgIds.size > 0) {
    for (let i = 0; i < canvases.length; i += 1) {
      const cid = canvases[i].image_id?.trim().toLowerCase();
      if (cid && imgIds.has(cid)) return { canvas: canvases[i], index: i };
    }
  }
  const normCap = caption.replace(/\s+/gu, ' ').trim();
  if (normCap) {
    for (let i = 0; i < canvases.length; i += 1) {
      if (canvases[i].caption.replace(/\s+/gu, ' ').trim() === normCap) {
        return { canvas: canvases[i], index: i };
      }
    }
  }
  return null;
}

/** 生成每个图解沙箱实例专属的加密级随机通信令牌 */
export function createCanvasToken(): string {
  const c =
    typeof globalThis !== 'undefined'
      ? (globalThis as { crypto?: { randomUUID?: () => string; getRandomValues?: (arr: Uint8Array) => Uint8Array } }).crypto
      : undefined;
  if (c?.randomUUID) return c.randomUUID();
  if (c?.getRandomValues) {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    return Array.from(bytes, (b: number) => b.toString(16).padStart(2, '0')).join('');
  }
  return `cvc-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** 原生视图统一数字格式（整数千分位，小数最多保留两位） */
export function formatCanvasNumber(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  if (Number.isInteger(val)) return val.toLocaleString('en-US');
  return val.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

/** 仅当选区落在当前点击的节点/行元素内时跳过点击切换，不误伤键盘操作与页面别处选区 */
export function hasSelectionInside(el: Element | null): boolean {
  if (!el || typeof window === 'undefined' || !window.getSelection) return false;
  const sel: Selection | null = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.toString().trim()) return false;
  const anchor = sel.anchorNode;
  const focus = sel.focusNode;
  return Boolean((anchor && el.contains(anchor)) || (focus && el.contains(focus)));
}

/** 详情栏元信息不静默截断：超过上限时显式提示其余项见上方说明 */
export function capCanvasMeta(items: NativeKvItem[], limit = 8): NativeKvItem[] {
  if (items.length <= limit) return items;
  const keep = Math.max(1, limit - 1);
  return [...items.slice(0, keep), { k: '更多', v: `其余 ${items.length - keep} 项见上方说明` }];
}
