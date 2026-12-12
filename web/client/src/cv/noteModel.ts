/**
 * 飞书直连笔记与工作区全局宽笔记栏的纯领域模型（零 React / DOM / 网络依赖，供组件与 node:test 单测共用）：
 * - 三档像素自适应布局计算（单格 520/640px、双开 >=1504px 并排 / 1308-1503px 自动暂收侧栏 / <1308px 或三四开走工作区浮层）；
 * - 双视图默认选择（手机 / <440px / Safari 默认暖石精读，其余桌面宽屏默认飞书编辑视图）；
 * - 飞书链接校验、目录大纲抽取、划词摘录/AI 改写/评论反哺文案构造与去重发送目标列表（严格遵守已结束专项只读）。
 */
import type {
  LaunchData,
  NoteDocComment,
  NoteScope,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
} from '@shared/api.interface';
import { resolveProjectStatus } from '@shared/topicView';
import { MIN_PANE_W } from './splitLayout';

export const NOTES_FROM = 82;

export const GLOBAL_NOTE_WIDTH_DEFAULT = 520;
export const GLOBAL_NOTE_WIDTH_WIDE = 640;
export const GLOBAL_NOTE_WIDTH_MIN = 360;
export const GLOBAL_NOTE_WIDTH_MAX = 840;
export const GLOBAL_NOTE_SIDE_BY_SIDE_MIN_VW = 1504;
export const GLOBAL_NOTE_AUTO_MINI_MIN_VW = 1308;
export const GLOBAL_NOTE_SINGLE_DOCK_MIN_VW = 960;
export const GLOBAL_NOTE_COMPACT_READ_MAX_PX = 440;

const SIDEBAR_EXPANDED_EST_PX = 256;
const SIDEBAR_MINI_PX = 52;
const WORKSPACE_GAP_AND_PAD_PX = 16;

export type NoteViewMode = 'edit' | 'read';
export type NoteFollowMode = 'auto' | 'pinned';
export type NoteWidthPreset = 'default' | 'wide';

export interface NoteAnchorInfo {
  seq: number;
  topicKey?: string;
  label: string;
  snippet: string;
}

export interface GlobalNoteRailLayoutInput {
  viewportWidth: number;
  visiblePaneCount: number;
  split2Dir?: 'row' | 'col';
  widthPreset: NoteWidthPreset;
  userSideCollapsed?: boolean;
}

export interface GlobalNoteRailLayout {
  mode: 'docked' | 'overlay';
  widthPx: number;
  autoCollapseSide: boolean;
  defaultCompactRead: boolean;
  /** 停靠态按 Esc 不关；工作区浮层降级态按 Esc 逐层关 */
  closeOnEscape: boolean;
}

export const FEISHU_ALLOWED_ROOT_DOMAINS = ['feishu.cn', 'larksuite.com', 'larkoffice.com'] as const; // privacy: allow 飞书公开的文档域名，不是内部名
export const FEISHU_IFRAME_SANDBOX = 'allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads';
const FEISHU_DOC_PATH_RE = /^\/(docx|wiki)\/([A-Za-z0-9_-]{8,128})(?:\/|$)/u;
const IPV4_RE = /^\d{1,3}(?:\.\d{1,3}){3}$/u;
const VALID_DNS_HOST_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/u;
const CONTROL_OR_SPACE_RE = /[\s\u0000-\u001f\u007f\u0085\u2028\u2029]/u;
const DOT_SEG_RAW_RE = /^(?:\.|%2e){1,2}$/iu;
const FENCE_RE = /^\s{0,3}(`{3,}|~{3,})/u;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*\s*$/u;

export function noteKeyOf(scope: NoteScope, key: string): string {
  return `${scope}:${key}`;
}

/** 校验当前 Covey 后端是否支持旁栏笔记（按 NOTES_FROM 契约版本与 settings.ops 双重判定） */
export function isNotesSupported(
  contract: number | undefined,
  ops: readonly string[] | null | undefined,
): boolean {
  if (typeof contract === 'number' && Number.isFinite(contract)) {
    if (contract < NOTES_FROM) return false;
    return ops == null ? true : Array.isArray(ops) && ops.includes('note_op');
  }
  return Array.isArray(ops) && ops.includes('note_op');
}

/** 判断专项是否已结束（完成或取消）：已结束专项的笔记只读且禁止发消息给负责人 */
export function isProjectNoteEnded(project: (Pick<SnapshotProject, 'status'> & { status_reason?: string }) | undefined | null): boolean {
  if (!project) return false;
  const st = resolveProjectStatus(project);
  return st.finished || st.cancelled;
}

/**
 * 工作区级全局宽笔记栏三档像素自适应规则（精确不压破 MIN_PANE_W = 360px）：
 * - 单格态：右侧停靠 520px / 640px，不折叠左侧栏（<960px 窄桌面退化为工作区浮层）；
 * - 左右双开分屏态：
 *   - 视口 >= 1504px（如 1728px / 1920px）：侧栏、双分屏与笔记栏三方直接并排（1504–1623px 若切 640px 才临时收侧栏保双格 >=360px）；
 *   - 视口 1308–1503px（如主流 1440px）：自动临时折叠左侧栏至 52px .split-mini，双格（>=426px / 切 640px >=366px）与宽笔记共存，关闭自动复原；
 *   - 视口 < 1308px：自动切换工作区级浮层抽屉（紧贴顶栏下缘、不遮顶栏，按 Esc 逐层关闭）；
 * - 三/四分屏态：一律走工作区级浮层抽屉。
 */
export function computeGlobalNoteRailLayout(input: GlobalNoteRailLayoutInput): GlobalNoteRailLayout {
  const vw: number = Number.isFinite(input.viewportWidth) && input.viewportWidth > 0 ? Math.round(input.viewportWidth) : 1440;
  const panes: number = Math.max(1, Math.round(input.visiblePaneCount || 1));
  const desired: number = input.widthPreset === 'wide' ? GLOBAL_NOTE_WIDTH_WIDE : GLOBAL_NOTE_WIDTH_DEFAULT;
  const userCollapsed: boolean = Boolean(input.userSideCollapsed);

  const overlayFor = (w: number): GlobalNoteRailLayout => {
    const safeMax: number = Math.max(GLOBAL_NOTE_WIDTH_MIN, vw - 48);
    const widthPx: number = Math.min(w, safeMax);
    return {
      mode: 'overlay',
      widthPx,
      autoCollapseSide: false,
      defaultCompactRead: widthPx < GLOBAL_NOTE_COMPACT_READ_MAX_PX,
      closeOnEscape: true,
    };
  };

  if (panes >= 3) {
    return overlayFor(desired);
  }

  if (panes === 2 && input.split2Dir !== 'col') {
    if (vw < GLOBAL_NOTE_AUTO_MINI_MIN_VW) {
      return overlayFor(desired);
    }
    const minTwoPanes: number = MIN_PANE_W * 2;
    if (vw >= GLOBAL_NOTE_SIDE_BY_SIDE_MIN_VW) {
      const sideW: number = userCollapsed ? SIDEBAR_MINI_PX : SIDEBAR_EXPANDED_EST_PX;
      const roomExpanded: number = vw - sideW - WORKSPACE_GAP_AND_PAD_PX - minTwoPanes;
      // 1504px 默认 520px 直接并排不折侧栏；1504–1623px 若用户切 640px 宽编辑则临时暂收侧栏保双格 >=360px
      if (desired <= GLOBAL_NOTE_WIDTH_DEFAULT || roomExpanded >= desired) {
        const widthPx: number = desired <= GLOBAL_NOTE_WIDTH_DEFAULT
          ? GLOBAL_NOTE_WIDTH_DEFAULT
          : Math.min(desired, Math.max(GLOBAL_NOTE_WIDTH_DEFAULT, roomExpanded));
        return {
          mode: 'docked',
          widthPx,
          autoCollapseSide: false,
          defaultCompactRead: widthPx < GLOBAL_NOTE_COMPACT_READ_MAX_PX,
          closeOnEscape: false,
        };
      }
      const roomMini: number = vw - SIDEBAR_MINI_PX - WORKSPACE_GAP_AND_PAD_PX - minTwoPanes;
      const widthPx: number = Math.max(GLOBAL_NOTE_WIDTH_DEFAULT, Math.min(desired, roomMini));
      return {
        mode: 'docked',
        widthPx,
        autoCollapseSide: !userCollapsed,
        defaultCompactRead: widthPx < GLOBAL_NOTE_COMPACT_READ_MAX_PX,
        closeOnEscape: false,
      };
    }
    // 1308..1503px（主流 1440px）：自动暂收左侧栏至 52px，腾出双格 >= 426px + 520px（切 640px >= 366px）
    const roomMini: number = vw - SIDEBAR_MINI_PX - WORKSPACE_GAP_AND_PAD_PX - minTwoPanes;
    const widthPx: number = Math.max(GLOBAL_NOTE_WIDTH_DEFAULT, Math.min(desired, Math.max(GLOBAL_NOTE_WIDTH_DEFAULT, roomMini)));
    return {
      mode: 'docked',
      widthPx,
      autoCollapseSide: !userCollapsed,
      defaultCompactRead: widthPx < GLOBAL_NOTE_COMPACT_READ_MAX_PX,
      closeOnEscape: false,
    };
  }

  // 单格态或上下双开：不折叠左侧栏
  if (vw < GLOBAL_NOTE_SINGLE_DOCK_MIN_VW) {
    return overlayFor(desired);
  }
  const sideW: number = userCollapsed ? SIDEBAR_MINI_PX : SIDEBAR_EXPANDED_EST_PX;
  const maxSingleFit: number = Math.max(GLOBAL_NOTE_COMPACT_READ_MAX_PX, vw - sideW - WORKSPACE_GAP_AND_PAD_PX - MIN_PANE_W);
  const widthPx: number = Math.min(desired, maxSingleFit);
  return {
    mode: 'docked',
    widthPx,
    autoCollapseSide: false,
    defaultCompactRead: widthPx < GLOBAL_NOTE_COMPACT_READ_MAX_PX,
    closeOnEscape: false,
  };
}

/** 检测 Safari 浏览器（不包含 Chrome / Edge / Firefox / 飞书内置浏览器），用于自动降级到暖石精读视图 */
export function isSafariBrowser(userAgent?: string): boolean {
  const ua: string = userAgent ?? (typeof navigator !== 'undefined' ? navigator.userAgent : '');
  if (!ua) return false;
  return /safari/iu.test(ua) && !/(?:chrome|chromium|crios|edg|edgios|firefox|fxios|lark|feishu)/iu.test(ua);
}

/** 决定飞书直连笔记的默认视图：手机 / <440px 窄栏 / Safari 默认精读，其余桌面宽屏默认编辑 */
export function resolveDefaultNoteView(opts: {
  mobile?: boolean;
  containerWidth?: number;
  userAgent?: string;
}): NoteViewMode {
  if (opts.mobile) return 'read';
  if (typeof opts.containerWidth === 'number' && opts.containerWidth > 0 && opts.containerWidth < GLOBAL_NOTE_COMPACT_READ_MAX_PX) {
    return 'read';
  }
  if (isSafariBrowser(opts.userAgent)) return 'read';
  return 'edit';
}

/** 校验并规范化飞书租户域名（支持纯主机名或 https:// 地址，拒绝 IP、localhost、非 443 端口与 userinfo） */
export function normalizeFeishuTenantHost(raw: string | undefined | null): string | null {
  const clean: string = (raw ?? '').trim().toLowerCase();
  if (!clean || CONTROL_OR_SPACE_RE.test(clean) || clean.includes('\\')) return null;
  let host: string = clean;
  if (clean.includes('://')) {
    if (!clean.startsWith('https://')) return null;
    const afterScheme: string = clean.slice('https://'.length);
    const authEnd: number = afterScheme.search(/[/?#]/u);
    const authority: string = authEnd >= 0 ? afterScheme.slice(0, authEnd) : afterScheme;
    if (!authority || authority.includes('@')) return null;
    try {
      const parsed = new URL(clean);
      if (parsed.protocol !== 'https:' || parsed.username || parsed.password || parsed.port !== '') return null;
      host = parsed.hostname.toLowerCase();
    } catch {
      return null;
    }
  }
  if (!host || host.includes(':') || host.includes('[') || host.includes(']') || host.endsWith('.') || host.startsWith('.')) {
    return null;
  }
  if (host === 'localhost' || IPV4_RE.test(host) || !VALID_DNS_HOST_RE.test(host)) return null;
  return host;
}

/** 判断主机名是否属于允许的飞书根域子域或当前租户域 */
export function isAllowedFeishuDocHost(
  host: string,
  opts?: { tenantHost?: string | null; allowedHosts?: readonly string[] },
): boolean {
  const lower: string = host.trim().toLowerCase();
  if (!lower || IPV4_RE.test(lower) || !VALID_DNS_HOST_RE.test(lower)) return false;
  for (const root of FEISHU_ALLOWED_ROOT_DOMAINS) {
    if (lower.length > root.length + 1 && lower.endsWith(`.${root}`)) return true;
  }
  const tenant: string | null = normalizeFeishuTenantHost(opts?.tenantHost);
  if (tenant && lower === tenant) return true;
  if (opts?.allowedHosts) {
    for (const extra of opts.allowedHosts) {
      const norm: string | null = normalizeFeishuTenantHost(extra);
      if (norm && lower === norm) return true;
    }
  }
  return false;
}

/** 按校验通过的飞书源构造 iframe 剪贴板 Permissions Policy（绝不对任意域放开剪贴板读写） */
export function buildFeishuIframeAllow(origin: string): string {
  return `clipboard-read ${origin}; clipboard-write ${origin}`;
}

export interface FeishuDocUrlValidationOk {
  ok: true;
  url: string;
  origin: string;
  host: string;
  docType: 'docx' | 'wiki';
  token: string;
}

export function validateFeishuDocUrl(
  rawUrl: string,
  opts?: { tenantHost?: string | null; allowedHosts?: readonly string[] },
): FeishuDocUrlValidationOk | { ok: false; error: string } {
  const clean: string = rawUrl.trim();
  if (!clean) {
    return { ok: false, error: '请先粘贴飞书云文档或知识库链接' };
  }
  if (clean.length > 1000) {
    return { ok: false, error: '链接太长，请检查是否贴了多余文字' };
  }
  if (CONTROL_OR_SPACE_RE.test(clean) || clean.includes('\\')) {
    return { ok: false, error: '链接包含非法空白或反斜杠，请重新复制完整的飞书链接' };
  }
  if (!/^https:\/\//iu.test(clean)) {
    return { ok: false, error: '仅支持 https:// 开头的飞书 /docx/ 或 /wiki/ 链接' };
  }
  const afterScheme: string = clean.slice('https://'.length);
  const authEnd: number = afterScheme.search(/[/?#]/u);
  const authority: string = authEnd >= 0 ? afterScheme.slice(0, authEnd) : afterScheme;
  if (!authority) {
    return { ok: false, error: '链接缺少域名，请检查是否复制完整' };
  }
  if (authority.includes('@')) {
    return { ok: false, error: '链接不能包含用户名或 @ 认证信息' };
  }
  if (authEnd < 0 || afterScheme[authEnd] !== '/') {
    return { ok: false, error: '仅支持飞书 /docx/ 或 /wiki/ 文档链接' };
  }
  const rest: string = afterScheme.slice(authEnd);
  const queryOrHash: number = rest.search(/[?#]/u);
  const rawPath: string = queryOrHash >= 0 ? rest.slice(0, queryOrHash) : rest;
  for (const seg of rawPath.split('/')) {
    if (!seg) continue;
    if (DOT_SEG_RAW_RE.test(seg)) {
      return { ok: false, error: '链接路径不能包含 . 或 .. 跳转段' };
    }
    try {
      const decoded: string = decodeURIComponent(seg);
      if (decoded === '.' || decoded === '..' || decoded.includes('/') || decoded.includes('\\')) {
        return { ok: false, error: '链接路径不能包含 . 或 .. 跳转段' };
      }
    } catch {
      return { ok: false, error: '链接路径编码格式不合法' };
    }
  }

  let parsed: URL;
  try {
    parsed = new URL(clean);
  } catch {
    return { ok: false, error: '链接格式不合法，请重新复制完整的飞书文档地址' };
  }
  if (parsed.protocol !== 'https:') {
    return { ok: false, error: '仅支持 https:// 开头的飞书 /docx/ 或 /wiki/ 链接' };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: '链接不能包含用户名或密码信息' };
  }
  if (parsed.port !== '') {
    return { ok: false, error: '不支持非 443 端口的文档链接' };
  }
  const host: string = parsed.hostname.toLowerCase();
  if (!host || host.includes(':') || host.includes('[') || host.includes(']') || IPV4_RE.test(host)) {
    return { ok: false, error: '不支持 IP 地址链接，请使用飞书文档域名' };
  }
  if (!isAllowedFeishuDocHost(host, opts)) {
    return { ok: false, error: '仅支持 feishu.cn、larksuite.com、larkoffice.com 子域或当前租户域的飞书链接' }; // privacy: allow 飞书公开的文档域名，不是内部名
  }
  const pathMatch = FEISHU_DOC_PATH_RE.exec(parsed.pathname);
  if (!pathMatch) {
    return { ok: false, error: '仅支持飞书 /docx/ 或 /wiki/ 文档链接' };
  }
  return {
    ok: true,
    url: parsed.href,
    origin: parsed.origin,
    host,
    docType: pathMatch[1] === 'wiki' ? 'wiki' : 'docx',
    token: pathMatch[2],
  };
}

export interface MarkdownHeading {
  index: number;
  level: number;
  text: string;
}

function stripInlineMd(raw: string): string {
  return raw
    .replace(/!\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/gu, '$1')
    .replace(/`([^`]+)`/gu, '$1')
    .replace(/[*_~]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
}

/** 从飞书 im-markdown 抽取 h1–h6 目录大纲（跳过围栏代码块内的 #） */
export function extractMarkdownHeadings(markdown: string): MarkdownHeading[] {
  if (!markdown) return [];
  const lines: string[] = markdown.replace(/\r\n?/gu, '\n').split('\n');
  const out: MarkdownHeading[] = [];
  let fenceChar = '';
  let fenceLen = 0;
  for (const line of lines) {
    const trimmed: string = line.trim();
    if (fenceChar) {
      if (trimmed.startsWith(fenceChar.repeat(fenceLen)) && trimmed.split(fenceChar).join('') === '') {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }
    const fm = FENCE_RE.exec(line);
    if (fm) {
      fenceChar = fm[1][0];
      fenceLen = fm[1].length;
      continue;
    }
    const hm = HEADING_RE.exec(line);
    if (!hm) continue;
    const text: string = stripInlineMd(hm[2]);
    if (!text) continue;
    out.push({ index: out.length, level: hm[1].length, text });
  }
  return out;
}

export function tableRowsToMarkdown(rows: readonly (readonly string[])[]): string {
  const cleanRows: string[][] = rows
    .map((r: readonly string[]) => r.map((cell: string) => cell.replace(/[\t\r\n]+/gu, ' ').replace(/\|/gu, '\\|').trim()))
    .filter((r: string[]) => r.some(Boolean));
  if (cleanRows.length === 0) return '';
  const colCount: number = Math.max(...cleanRows.map((r: string[]) => r.length));
  const pad = (r: string[]): string => `| ${Array.from({ length: colCount }, (_, i) => r[i] ?? '').join(' | ')} |`;
  const sep = `| ${Array.from({ length: colCount }, () => '---').join(' | ')} |`;
  const [head, ...body] = cleanRows;
  return [pad(head), sep, ...body.map(pad)].join('\n');
}

/** 构造发往 doc_append_excerpt 的干净 Markdown 摘录正文（不夹杂内部 HTML 注释，来源链接由后端统一补在文末） */
export function buildFeishuExcerptMarkdown(opts: {
  text: string;
  heading?: string;
  kind?: 'selection' | 'paragraph' | 'table';
}): string {
  const body: string = opts.text.replace(/\r\n?/gu, '\n').trim();
  if (!body) return '';
  const heading: string = opts.heading?.replace(/\s+/gu, ' ').trim() ?? '';
  if (opts.kind === 'table') {
    return heading ? `**§ ${heading}**\n\n${body}` : body;
  }
  const quoted: string = body
    .split('\n')
    .map((line: string) => (line.trim() ? `> ${line}` : '>'))
    .join('\n');
  return heading && heading !== body ? `**§ ${heading}**\n${quoted}` : quoted;
}

export function appendToDraftMarkdown(existingDraft: string, addition: string): string {
  const cleanAdd: string = addition.trim();
  if (!cleanAdd) return existingDraft;
  const base: string = existingDraft.trimEnd();
  if (!base) return cleanAdd;
  return `${base}\n\n${cleanAdd}`;
}

/** 精读视图划词「加为上下文」填入底部输入框的引用文本 */
export function buildNoteContextSnippet(opts: {
  docTitle: string;
  docUrl?: string;
  text: string;
}): string {
  const clean: string = opts.text.replace(/\r\n?/gu, '\n').trim();
  if (!clean) return '';
  const title: string = opts.docTitle.trim() || '飞书笔记';
  const header: string = opts.docUrl ? `参考笔记「[${title}](${opts.docUrl})」：` : `参考笔记「${title}」：`;
  const quoted: string = clean
    .split('\n')
    .map((line: string) => (line.trim() ? `> ${line}` : '>'))
    .join('\n');
  return `${header}\n${quoted}`;
}

/** 精读视图划词「让 AI 改这段」发给话题/负责人的修改请求正文 */
export function buildAiEditPrompt(opts: {
  docTitle: string;
  docUrl?: string;
  docToken?: string;
  selectedText: string;
  instruction: string;
}): string {
  const sel: string = opts.selectedText.replace(/\r\n?/gu, '\n').trim();
  const inst: string = opts.instruction.trim();
  const title: string = opts.docTitle.trim() || '关联飞书笔记';
  const refParts: string[] = [`「${title}」`];
  if (opts.docUrl) refParts.push(opts.docUrl);
  if (opts.docToken) refParts.push(`doc_token: ${opts.docToken}`);
  const quoted: string = sel
    .split('\n')
    .map((line: string) => (line.trim() ? `> ${line}` : '>'))
    .join('\n');
  return [
    `请帮我直接修改飞书文档 ${refParts.join(' · ')} 中的这一段（使用 lark-cli docs +update 原地更新）：`,
    '',
    quoted,
    '',
    `修改要求：${inst}`,
  ].join('\n');
}

/** 评论叠层勾选评论后发给 AI 或填入输入框的处理文本 */
export function buildCommentsFeedbackPrompt(opts: {
  docTitle: string;
  docUrl?: string;
  comments: readonly NoteDocComment[];
}): string {
  if (!opts.comments.length) return '';
  const title: string = opts.docTitle.trim() || '飞书笔记';
  const head: string = opts.docUrl
    ? `请结合飞书笔记「[${title}](${opts.docUrl})」中的以下 ${opts.comments.length} 条评论一起处理：`
    : `请结合飞书笔记「${title}」中的以下 ${opts.comments.length} 条评论一起处理：`;
  const blocks: string[] = opts.comments.map((c: NoteDocComment, i: number) => {
    const lines: string[] = [];
    const quote: string = (c.quote || '').replace(/\s+/gu, ' ').trim();
    if (quote) lines.push(`${i + 1}. 划词原文：「${quote}」`);
    lines.push(`${quote ? '   评论：' : `${i + 1}. `}${c.text.trim()}`);
    for (const r of c.replies) {
      if (r.text.trim()) lines.push(`   回复：${r.text.trim()}`);
    }
    return lines.join('\n');
  });
  return `${head}\n\n${blocks.join('\n\n')}`;
}

/** 划词浮条锚在选区上方时自己占的高度（约 36px 再留 4px） */
const SEL_BAR_ROOM = 40;

export interface SelectionRectBox {
  left: number;
  top: number;
  width: number;
  height: number;
  right?: number;
  bottom?: number;
}

/**
 * 判断选区矩形是否仍与当前阅读容器可视区及视口相交；
 * 选区滚出容器上/下/左/右边界或容器不可见时返回 false，防止划词条浮在别段正文上。
 */
export function isSelectionRectVisible(
  rect: SelectionRectBox,
  bounds: { left: number; top: number; right: number; bottom: number },
  viewport?: { width: number; height: number },
): boolean {
  if (rect.width <= 0 && rect.height <= 0) return false;
  const rRight: number = rect.right ?? rect.left + rect.width;
  const rBottom: number = rect.bottom ?? rect.top + rect.height;
  const visLeft: number = Math.max(bounds.left, 0);
  const visTop: number = Math.max(bounds.top, 0);
  const visRight: number = viewport ? Math.min(bounds.right, viewport.width) : bounds.right;
  const visBottom: number = viewport ? Math.min(bounds.bottom, viewport.height) : bounds.bottom;
  if (visRight <= visLeft || visBottom <= visTop) return false;
  return rBottom > visTop && rect.top < visBottom && rRight > visLeft && rect.left < visRight;
}

/**
 * 计算划词浮条在视口中的安全锚点（桌面与手机 390px 边缘不裁切）。
 * viewport.top 是选区所在滚动区的上沿：浮条放在选区上方会越过它时改放到选区下方，
 * 不然选区顶部压在页头下面时，浮条会盖到页头和顶部工作标签栏上，点标签点到的是浮条。
 */
export function clampSelectionCoords(
  rect: { left: number; width: number; top: number; bottom?: number },
  viewport: { width: number; height: number; top?: number; bottom?: number; left?: number; right?: number },
  barWidth = 228,
  barHeight = SEL_BAR_ROOM,
): { x: number; y: number } {
  const roomH: number = Math.max(28, Math.ceil(barHeight));
  const half: number = Math.ceil(barWidth / 2) + 8;
  const boundLeft: number = Math.max(0, viewport.left ?? 0);
  const boundRight: number = Math.min(viewport.width, viewport.right ?? viewport.width);
  const fitsBounds: boolean = boundRight - boundLeft >= half * 2;
  const edgeLeft: number = fitsBounds ? boundLeft : 0;
  const edgeRight: number = fitsBounds ? boundRight : viewport.width;
  const minX: number = Math.min(edgeLeft + half, Math.max(12, Math.floor((edgeLeft + edgeRight) / 2)));
  const maxX: number = Math.max(minX, edgeRight - half);
  const rawX: number = rect.left + rect.width / 2;
  const x: number = Math.round(Math.min(Math.max(rawX, minX), maxX));
  const topBound: number = Math.max(8, viewport.top ?? 0);
  const bottomBound: number = Math.min(viewport.height - 8, viewport.bottom ?? viewport.height - 8);
  const preferredTop: number = rect.top - 8;
  if (preferredTop - roomH >= topBound) {
    return { x, y: Math.round(Math.min(bottomBound, preferredTop)) };
  }
  const belowY: number = (rect.bottom ?? rect.top + 24) + 8 + roomH;
  const minY: number = Math.min(bottomBound, topBound + roomH);
  const y: number = Math.round(Math.max(minY, Math.min(bottomBound, belowY)));
  return { x, y };
}

export type NoteSendTargetKind = 'current_topic' | 'project_lead' | 'butler' | 'new_topic';

export interface NoteSendTargetOption {
  kind: NoteSendTargetKind;
  label: string;
  shortLabel: string;
  targetTopicKey?: string;
}

/**
 * 构造笔记反哺发送目标清单：
 * - 严格按 targetTopicKey 去重（在专项负责人页中不重复出现「当前话题」与「专项负责人」）；
 * - 严格遵守已结束专项只读策略（已结束或已取消专项不提供发给负责人的选项）。
 */
export function buildSendTargetOptions(opts: {
  topic: Pick<SnapshotTopic, 'key' | 'number'> | undefined;
  topicKey: string;
  topicReadOnly: boolean;
  project?: Pick<SnapshotProject, 'key' | 'title' | 'lead_topic_key' | 'status'>;
  projectReadOnly?: boolean;
  snap?: Pick<SnapshotResponse, 'butler_key'>;
  launchData?: LaunchData;
}): NoteSendTargetOption[] {
  const list: NoteSendTargetOption[] = [];
  const seenKeys = new Set<string>();
  const projEnded: boolean = Boolean(opts.projectReadOnly) || isProjectNoteEnded(opts.project);
  const leadKey: string = opts.project?.lead_topic_key ?? '';
  const isLeadTopicHere: boolean = Boolean(leadKey && opts.topicKey && leadKey === opts.topicKey);

  if (leadKey && !projEnded && isLeadTopicHere) {
    seenKeys.add(leadKey);
    list.push({
      kind: 'project_lead',
      label: `专项负责人（${opts.project!.title}）`,
      shortLabel: '专项负责人',
      targetTopicKey: leadKey,
    });
  } else if (!opts.topicReadOnly && opts.topicKey && !(isLeadTopicHere && projEnded)) {
    seenKeys.add(opts.topicKey);
    const tLabel: string = opts.topic?.number ? `T${opts.topic.number}` : '当前话题';
    list.push({ kind: 'current_topic', label: '当前话题', shortLabel: tLabel, targetTopicKey: opts.topicKey });
  }

  if (leadKey && !projEnded && !seenKeys.has(leadKey)) {
    seenKeys.add(leadKey);
    list.push({
      kind: 'project_lead',
      label: `专项负责人（${opts.project!.title}）`,
      shortLabel: '专项负责人',
      targetTopicKey: leadKey,
    });
  }
  if (opts.snap?.butler_key && !seenKeys.has(opts.snap.butler_key)) {
    seenKeys.add(opts.snap.butler_key);
    list.push({ kind: 'butler', label: '管家', shortLabel: '管家', targetTopicKey: opts.snap.butler_key });
  }
  if (opts.launchData) {
    list.push({ kind: 'new_topic', label: '新开话题', shortLabel: '新话题' });
  }
  return list;
}
