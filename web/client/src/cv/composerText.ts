/**
 * 输入框里的 Markdown 编辑（T616）：列表续行、Tab 缩进列表项。纯函数，不碰 DOM：Composer.tsx 把文字和光标喂进来，按结果改写。
 * 防回归：scripts/composer-text.test.mjs。
 *
 * - 光标在列表项（`- `、`* `、`+ `、`1. `、`1) `、`- [ ] `）的内容里按 Enter：断开这一行，下一行续同样的符号，编号加一，勾选框续成空的。
 * - 空的一项再按 Enter：去掉这一项的符号，列表到此结束。
 * - Tab：选中的各行里是列表项的，缩进到上一项的内容开头（成为它的子项）；Shift+Tab 退回上一级。选中的行没有列表项时不处理（交给浏览器）。
 */

export interface TextEdit {
  value: string;
  start: number;
  end: number;
}

/** 列表项：缩进、符号（含编号）、编号、勾选框 */
const ITEM = /^([ \t]*)([-*+]|(\d{1,9})([.)]))[ \t]+(\[[ xX]\][ \t]+)?/u;

interface Item {
  indent: string;
  /** 符号连同后面的空格和勾选框 */
  marker: string;
  /** 内容从这一行的第几个字开始 */
  content: number;
}

function itemOf(line: string): Item | null {
  const m: RegExpExecArray | null = ITEM.exec(line);
  if (!m) return null;
  return { indent: m[1], marker: m[0].slice(m[1].length), content: m[0].length };
}

const lineStartOf = (value: string, at: number): number => value.lastIndexOf('\n', at - 1) + 1;
const lineEndOf = (value: string, at: number): number => {
  const i: number = value.indexOf('\n', at);
  return i < 0 ? value.length : i;
};

/** 下一项的符号：编号加一，勾选框续成空的 */
function nextMarker(line: string): string {
  const m: RegExpExecArray | null = ITEM.exec(line);
  if (!m) return '';
  const bullet: string = m[3] ? `${Number(m[3]) + 1}${m[4]}` : m[2];
  return `${m[1]}${bullet} ${m[5] ? '[ ] ' : ''}`;
}

/** Enter：列表续行或结束列表；不是列表项（或有选区、光标在符号里）返回 null，交给浏览器换行 */
export function listEnter(value: string, start: number, end: number): TextEdit | null {
  if (start !== end) return null;
  const ls: number = lineStartOf(value, start);
  const le: number = lineEndOf(value, start);
  const line: string = value.slice(ls, le);
  const item: Item | null = itemOf(line);
  if (!item || start - ls < item.content) return null;
  if (!line.slice(item.content).trim()) {
    // 空的一项：去掉符号，列表结束（光标留在这一行行首）
    const v: string = value.slice(0, ls) + value.slice(le);
    return { value: v, start: ls, end: ls };
  }
  const insert: string = `\n${nextMarker(line)}`;
  const v: string = value.slice(0, start) + insert + value.slice(end);
  const at: number = start + insert.length;
  return { value: v, start: at, end: at };
}

/** 往上找第一个缩进比 width 小（outdent）或不大于 width（indent）的列表项 */
function parentItem(lines: string[], i: number, width: number, strict: boolean): Item | null {
  for (let k: number = i - 1; k >= 0; k -= 1) {
    const it: Item | null = itemOf(lines[k]);
    if (!it) {
      if (!lines[k].trim()) continue;
      // 列表项的续行（缩进过的正文）不打断列表；顶格的正文打断
      if (/^[ \t]/u.test(lines[k])) continue;
      return null;
    }
    const w: number = it.indent.length;
    if (strict ? w < width : w <= width) return it;
  }
  return null;
}

/** Tab / Shift+Tab：缩进或退回选中各行里的列表项；没有一行能动时返回 null */
export function listIndent(value: string, start: number, end: number, outdent: boolean): TextEdit | null {
  const from: number = lineStartOf(value, start);
  const to: number = lineEndOf(value, Math.max(start, end > start && value[end - 1] === '\n' ? end - 1 : end));
  const lines: string[] = value.split('\n');
  // 选中的是第几行到第几行
  const first: number = value.slice(0, from).split('\n').length - 1;
  const last: number = value.slice(0, to).split('\n').length - 1;
  let changed = false;
  let firstDelta = 0;
  let total = 0;
  for (let i: number = first; i <= last; i += 1) {
    const it: Item | null = itemOf(lines[i]);
    if (!it) continue;
    const w: number = it.indent.length;
    let next: number;
    if (outdent) {
      if (w === 0) continue;
      const parent: Item | null = parentItem(lines, i, w, true);
      next = parent ? parent.indent.length : 0;
    } else {
      const parent: Item | null = parentItem(lines, i, w, false);
      if (!parent) continue;
      next = parent.indent.length + parent.marker.replace(/\[[ xX]\][ \t]+$/u, '').length;
      if (next <= w) continue;
    }
    const delta: number = next - w;
    lines[i] = ' '.repeat(next) + lines[i].slice(w);
    if (i === first) firstDelta = delta;
    total += delta;
    changed = true;
  }
  if (!changed) return null;
  const v: string = lines.join('\n');
  // 光标不能退到行首之前
  const s: number = Math.max(from, start + firstDelta);
  return { value: v, start: s, end: start === end ? s : Math.max(s, end + total) };
}

/** 组合回车键的说法：Mac 上是 ⌘+Enter，别处是 Ctrl+Enter */
export function sendKey(platform: string): string {
  return /Mac|iPhone|iPad|iPod/u.test(platform) ? '⌘+Enter' : 'Ctrl+Enter';
}

/** 换行快捷键（⌘+Enter / Ctrl+Enter） */
export const NEWLINE_KEY: string = sendKey(typeof navigator === 'undefined' ? '' : navigator.platform || navigator.userAgent || '');

/** 发送快捷键：Enter */
export const SEND_KEY = 'Enter';

/** 纯触屏设备（无精细指针）上回车保留给软键盘换行，点发送按钮发出 */
export function isTouchOnly(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(pointer: coarse)').matches && !window.matchMedia('(pointer: fine)').matches;
}

/** 文件大小：12 KB、3.4 MB */
export function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}

export interface SlashTrigger {
  prefix: '/' | '$';
  query: string;
  from: number;
  to: number;
}

const SLASH_AT = /(?:^|[\s\u3000])([/$])([A-Za-z0-9_.-]*)$/u;

/** 检测光标前是否正在输入 /命令 或 $skill（行首或空白之后才触发，避免 URL 里的斜杠误弹） */
export function slashAt(text: string, caret: number): SlashTrigger | null {
  const before: string = text.slice(0, caret);
  const m: RegExpExecArray | null = SLASH_AT.exec(before);
  if (!m) return null;
  const prefix = m[1] as '/' | '$';
  const query: string = m[2];
  const from: number = caret - query.length - 1;
  return { prefix, query, from, to: caret };
}

/* ---------- UI-B2′：粘贴 HTML 链接转 Markdown ---------- */

const HTML_ENTITIES: Record<string, string> = {
  amp: '&',
  lt: '<',
  gt: '>',
  quot: '"',
  apos: "'",
  nbsp: ' ',
};

function decodeHtmlEntities(input: string): string {
  return input.replace(/&(?:#x([0-9a-fA-F]+)|#(\d+)|([a-zA-Z]+));/gu, (raw: string, hex?: string, dec?: string, named?: string): string => {
    if (hex) {
      const code = Number.parseInt(hex, 16);
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : raw;
    }
    if (dec) {
      const code = Number.parseInt(dec, 10);
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : raw;
    }
    if (named && Object.prototype.hasOwnProperty.call(HTML_ENTITIES, named.toLowerCase())) {
      return HTML_ENTITIES[named.toLowerCase()];
    }
    return raw;
  });
}

function safePasteHref(raw: string): string | null {
  const decoded: string = decodeHtmlEntities(raw).trim();
  if (!decoded || /[\u0000-\u001f\u007f]/u.test(decoded)) return null;
  if (!/^(?:https?:\/\/|mailto:)/iu.test(decoded)) return null;
  return decoded
    .replace(/\(/gu, '%28')
    .replace(/\)/gu, '%29')
    .replace(/\s+/gu, '%20');
}

function escapeMdLinkLabel(label: string): string {
  return label.replace(/([\\[\]])/gu, '\\$1');
}

const SKIP_HTML_TAGS = new Set(['script', 'style', 'head', 'title', 'noscript', 'template']);
const BLOCK_CLOSE_TAGS = new Set(['p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'section', 'article']);

/**
 * 将剪贴板 HTML 中的安全链接（http/https/mailto）转为 Markdown `[标题](url)`。
 * - 忽略 script/style/head/title 等不可见标签；
 * - 保留 `<pre>` 代码块原样不转链接；
 * - 裸 URL（标签与 href 相同）不冗余包裹，已有 Markdown `](url)` 不重复套娃；
 * - 若整段未产生任何有效链接转换，返回 `null` 交给浏览器原生粘贴。
 */
export function htmlLinksToMarkdown(html: string, plainText = ''): string | null {
  if (!html || !/<a\b/iu.test(html)) return null;
  let body: string = html;
  const startFrag: number = body.indexOf('<!--StartFragment-->');
  const endFrag: number = body.lastIndexOf('<!--EndFragment-->');
  if (startFrag >= 0 && endFrag > startFrag) {
    body = body.slice(startFrag + '<!--StartFragment-->'.length, endFrag);
  }

  let out = '';
  let skipDepth = 0;
  let preDepth = 0;
  let convertedCount = 0;
  let anchor: { href: string | null; text: string } | null = null;

  const append = (chunk: string): void => {
    if (!chunk) return;
    if (anchor) anchor.text += chunk;
    else out += chunk;
  };

  const closeAnchor = (): void => {
    if (!anchor) return;
    const { href, text } = anchor;
    anchor = null;
    const lead: string = /^\s/u.test(text) ? ' ' : '';
    const trail: string = /\s$/u.test(text) ? ' ' : '';
    const cleanLabel: string = text.replace(/\s+/gu, ' ').trim();
    if (!cleanLabel) {
      out += lead || trail;
      return;
    }
    if (href && cleanLabel !== href && !plainText.includes(`](${href})`)) {
      out += `${lead}[${escapeMdLinkLabel(cleanLabel)}](${href})${trail}`;
      convertedCount += 1;
    } else {
      out += `${lead}${cleanLabel}${trail}`;
    }
  };

  const tokenRe = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][a-zA-Z0-9:-]*)([^>]*)>|([^<]+)/gu;
  let m: RegExpExecArray | null;
  while ((m = tokenRe.exec(body)) !== null) {
    const [, slash, rawTag, rawAttrs, textChunk] = m;
    if (textChunk !== undefined) {
      if (skipDepth > 0) continue;
      const decoded: string = decodeHtmlEntities(textChunk);
      if (preDepth > 0) {
        append(decoded);
      } else {
        const collapsed: string = decoded.replace(/\r\n?/gu, '\n').replace(/[ \t\f\v\n]+/gu, ' ');
        append(collapsed);
      }
      continue;
    }
    if (!rawTag) continue;
    const tag: string = rawTag.toLowerCase();
    const closing: boolean = slash === '/';
    const selfClosing: boolean = /\/\s*$/u.test(rawAttrs ?? '');

    if (SKIP_HTML_TAGS.has(tag)) {
      if (closing) skipDepth = Math.max(0, skipDepth - 1);
      else if (!selfClosing) skipDepth += 1;
      continue;
    }
    if (skipDepth > 0) continue;

    if (tag === 'pre') {
      if (closing) preDepth = Math.max(0, preDepth - 1);
      else if (!selfClosing) {
        closeAnchor();
        preDepth += 1;
      }
      continue;
    }
    if (preDepth > 0) {
      if (tag === 'br') append('\n');
      continue;
    }

    if (tag === 'a') {
      if (closing) {
        closeAnchor();
      } else {
        closeAnchor();
        const hrefMatch: RegExpExecArray | null = /\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))/iu.exec(rawAttrs ?? '');
        const rawHref: string = hrefMatch ? (hrefMatch[1] ?? hrefMatch[2] ?? hrefMatch[3] ?? '') : '';
        anchor = { href: safePasteHref(rawHref), text: '' };
      }
      continue;
    }

    if (tag === 'br') {
      append(anchor ? ' ' : '\n');
      continue;
    }

    if (closing && (tag === 'td' || tag === 'th')) {
      append('\t');
      continue;
    }

    if (closing && BLOCK_CLOSE_TAGS.has(tag)) {
      if (anchor) append(' ');
      else if (out && !out.endsWith('\n')) out += '\n';
    }
  }
  closeAnchor();

  if (convertedCount === 0) return null;
  const cleaned: string = out
    .replace(/[ \t]+\n/gu, '\n')
    .replace(/\n[ \t]+/gu, '\n')
    .replace(/\n{3,}/gu, '\n\n')
    .trim();
  return cleaned || null;
}

/** 将粘贴文本替换进选区并计算新光标位置 */
export function applyTextPaste(value: string, start: number, end: number, inserted: string): TextEdit {
  const from: number = Math.max(0, Math.min(start, value.length));
  const to: number = Math.max(from, Math.min(end, value.length));
  const next: string = value.slice(0, from) + inserted + value.slice(to);
  const pos: number = from + inserted.length;
  return { value: next, start: pos, end: pos };
}

/* ---------- UI-B2′：LiteComposer 首屏秒弹与同帧升格判定 ---------- */

export function shouldStartLite(opts: {
  desktop: boolean;
  source: boolean;
  hasDraft: boolean;
  hasAttachments: boolean;
  forceRich?: boolean;
}): boolean {
  if (opts.source || opts.forceRich) return false;
  if (opts.hasDraft || opts.hasAttachments) return false;
  return true;
}

export function shouldUpgradeLiteOnInput(opts: {
  reason: 'focus' | 'change' | 'paste_rich' | 'drop' | 'action';
  text?: string;
}): boolean {
  if (opts.reason === 'focus' || opts.reason === 'paste_rich' || opts.reason === 'drop' || opts.reason === 'action') {
    return true;
  }
  return typeof opts.text === 'string' && opts.text.length > 0;
}

/* ---------- UI-B2′：排队消息合并、双击 Esc 与空框 ↑ 撤回 ---------- */

export const ESC_DOUBLE_WINDOW_MS = 650;

export interface QueuedItemLike {
  id: string;
  text: string;
  created_at: number;
  updated_at: number;
}

/** 合并服务端未消费排队列表与前端尚未同步回来的乐观排队项，剔除隐藏项并应用本地编辑覆盖 */
export function mergeQueuedInputs<T extends QueuedItemLike>(
  serverItems: readonly T[],
  optimisticItems: readonly T[],
  hiddenIds: ReadonlySet<string>,
  textOverrides: Readonly<Record<string, string>>,
): T[] {
  const merged: T[] = [];
  const seen = new Set<string>();
  for (const it of serverItems) {
    if (hiddenIds.has(it.id)) continue;
    seen.add(it.id);
    merged.push(textOverrides[it.id] !== undefined ? { ...it, text: textOverrides[it.id] } : it);
  }
  for (const opt of optimisticItems) {
    if (seen.has(opt.id) || hiddenIds.has(opt.id)) continue;
    merged.push(textOverrides[opt.id] !== undefined ? { ...opt, text: textOverrides[opt.id] } : opt);
  }
  return merged;
}

export type DoubleEscAction = 'none' | 'recall_queued' | 'stop_only';

/**
 * 双击 Esc 动作判定：
 * - 有浮层/弹层阻断 -> 不处理；
 * - 存在尚未被消费的排队消息 -> 撤回最近一条未消费排队消息；
 * - 无未消费排队消息但正在运行且未在停止中 -> 仅停止当前轮，绝不撤回已消费消息。
 */
export function decideDoubleEscAction(opts: {
  running: boolean;
  stopping: boolean;
  unconsumedQueuedCount: number;
  hasBlockedOverlay: boolean;
}): DoubleEscAction {
  if (opts.hasBlockedOverlay) return 'none';
  if (opts.unconsumedQueuedCount > 0) return 'recall_queued';
  if (opts.running && !opts.stopping) return 'stop_only';
  return 'none';
}

/** 空框按 ↑ 撤回最近一条未投递排队消息的门控判定 */
export function canUpArrowRecall(opts: {
  text: string;
  hasAttachments: boolean;
  hasBlockedOverlay: boolean;
  unconsumedQueuedCount: number;
}): boolean {
  if (opts.hasBlockedOverlay) return false;
  if (opts.hasAttachments) return false;
  if (opts.text.trim().length > 0) return false;
  return opts.unconsumedQueuedCount > 0;
}

/** 无损合入撤回文字：当前草稿为空时直接填入；非空时前置拼接不覆盖已有草稿 */
export function mergeRecallIntoDraft(currentDraft: string, recalledText: string): string {
  const rec: string = recalledText.trim();
  if (!rec) return currentDraft;
  const cur: string = currentDraft.trim();
  if (!cur) return rec;
  return `${rec}\n\n${currentDraft.replace(/^\s+/u, '')}`;
}

/* ---------- UI-B2′：原生 Canvas 标注几何纯函数 ---------- */

export interface CropRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** 计算标注画布在舞台内的显示尺寸（等比缩放、不超过原图 1:1） */
export function fitAnnotatorBox(
  imgW: number,
  imgH: number,
  stageW: number,
  stageH: number,
): { width: number; height: number; scale: number } {
  const iw: number = Math.max(1, imgW);
  const ih: number = Math.max(1, imgH);
  const sw: number = Math.max(1, stageW);
  const sh: number = Math.max(1, stageH);
  const scale: number = Math.min(1, sw / iw, sh / ih);
  return {
    width: Math.max(1, Math.round(iw * scale)),
    height: Math.max(1, Math.round(ih * scale)),
    scale,
  };
}

/** 夹紧裁切框到原图范围内，并保证最小宽高不小于 minSize（不超过原图本身） */
export function clampCropRect(rect: CropRect, imgW: number, imgH: number, minSize = 16): CropRect {
  const maxW: number = Math.max(1, Math.round(imgW));
  const maxH: number = Math.max(1, Math.round(imgH));
  const minW: number = Math.min(minSize, maxW);
  const minH: number = Math.min(minSize, maxH);
  let x: number = Math.round(rect.x);
  let y: number = Math.round(rect.y);
  let w: number = Math.round(rect.w);
  let h: number = Math.round(rect.h);
  if (w < 0) {
    x += w;
    w = -w;
  }
  if (h < 0) {
    y += h;
    h = -h;
  }
  x = Math.max(0, Math.min(x, maxW - minW));
  y = Math.max(0, Math.min(y, maxH - minH));
  w = Math.max(minW, Math.min(w, maxW - x));
  h = Math.max(minH, Math.min(h, maxH - y));
  return { x, y, w, h };
}

/** 构造标注后的文件名（已带 `-标注` 时不重复拼接） */
export function annotatedFileName(originalName: string, mime: string): string {
  const ext: string = mime === 'image/jpeg' ? 'jpg' : 'png';
  const dot: number = originalName.lastIndexOf('.');
  const base: string = (dot > 0 ? originalName.slice(0, dot) : originalName) || '图片';
  const stem: string = base.endsWith('-标注') ? base : `${base}-标注`;
  return `${stem}.${ext}`;
}

/* ---------- UI-B2′：带文件归属校验的分片上传执行器（防原图上传与标注 replace 竞态） ---------- */

export interface OwnedUploadOps<TFile> {
  isCurrent: () => boolean;
  onStart: () => void;
  start: () => Promise<{ id: string; parts: number }>;
  readPart: (n: number) => Promise<string>;
  sendPart: (id: string, n: number, data: string) => Promise<unknown>;
  onProgress: (progress: number) => void;
  finish: (id: string) => Promise<TFile>;
  onDone: (file: TFile) => void;
  onFail: (error: unknown) => void;
}

/** 每次异步边界与 catch 前均确认当前文件仍占着该附件槽位，避免旧上传晚到覆盖标注图或误标失败 */
export async function runOwnedUpload<TFile>(ops: OwnedUploadOps<TFile>): Promise<boolean> {
  if (!ops.isCurrent()) return false;
  ops.onStart();
  try {
    const { id, parts } = await ops.start();
    if (!ops.isCurrent()) return false;
    for (let n = 0; n < parts; n += 1) {
      if (!ops.isCurrent()) return false;
      const data: string = await ops.readPart(n);
      if (!ops.isCurrent()) return false;
      await ops.sendPart(id, n, data);
      if (!ops.isCurrent()) return false;
      ops.onProgress((n + 1) / parts);
    }
    const file: TFile = await ops.finish(id);
    if (!ops.isCurrent()) return false;
    ops.onDone(file);
    return true;
  } catch (e) {
    if (!ops.isCurrent()) return false;
    ops.onFail(e);
    return false;
  }
}
