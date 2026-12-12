/**
 * 产物页内预览的纯领域模型与解析器（零 React / DOM / 网络依赖，供组件与 node:test 单测共用）：
 * - 能力判定（按 canDo(ops, 'artifact_fetch') 与合法 job_id/key 或旧轮次同名兜底）；
 * - 4 类渲染器分流（Markdown / Unified Diff / Log & JSON & Code & SVG 源码 / 图片与降级）；
 * - Unified Diff 文件树与双列行号解析、Log ERROR 过滤（保堆栈续行）、JSON 结构校验与格式化；
 * - 截断区间说明、划词引用文本与降级原因文案。
 */
import {
  ARTIFACT_KEY_RE,
  ARTIFACT_TEXT_MAX_BYTES,
  type ArtifactFallbackReason,
  type ArtifactFetchResult,
  type ArtifactFetchText,
  type ArtifactItem,
} from '@shared/api.interface';
import { fileSize } from './artifactList';
import { canDo } from './webOps';

/** 前端单次拉取产物等待上限（15 秒无响应进入超时降级卡，避免长时间干等） */
export const ARTIFACT_FETCH_WAIT_MS = 15_000;

/** 超过 128 KiB 的 Markdown 默认按源码展示，避免主线程同步解析数万节点造成卡顿 */
export const ARTIFACT_MD_AUTO_RAW_BYTES = 128 * 1024;

/** Markdown 目录大纲条目上限，避免上万个标题渲染出上万个目录按钮 */
export const ARTIFACT_TOC_MAX_HEADINGS = 500;

/** JSON 结构树「全部展开」行预算上限，避免超宽嵌套网格瞬间展开数十万行 */
export const JSON_EXPAND_ALL_MAX_ROWS = 5000;

/** JSON 单层默认分页展示条目数（与渲染器 JsonNodeRow 保持一致） */
export const JSON_CHILDREN_PAGE = 200;

/** 合法的任务号格式（与服务端 workbench.outbox-check.ts 保持一致） */
const JOB_ID_RE = /^\d{1,12}$/u;

const utf8Encoder: TextEncoder | null = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null;

/** 计算字符串的 UTF-8 字节长度（供大 Markdown 默认源码阈值判定） */
export function utf8ByteLength(text: string): number {
  if (!text) return 0;
  if (utf8Encoder) return utf8Encoder.encode(text).length;
  let bytes = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code: number = text.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff) {
      bytes += 4;
      i += 1;
    } else bytes += 3;
  }
  return bytes;
}

/** 超过 128 KiB 的 Markdown 产物默认按源码展示，由用户按需点击渲染 */
export function shouldDefaultMarkdownToRaw(text: string): boolean {
  if (!text) return false;
  // 纯 ASCII 下字符数即为字节数，先快速短路避免不必要编码
  if (text.length > ARTIFACT_MD_AUTO_RAW_BYTES) return true;
  if (text.length * 3 <= ARTIFACT_MD_AUTO_RAW_BYTES) return false;
  return utf8ByteLength(text) > ARTIFACT_MD_AUTO_RAW_BYTES;
}

const COVEY_TOPIC_SCHEME = 'covey-topic:';

/** 安全解析 covey-topic: 站内话题链接，遇畸形百分号编码（如 %E0）返回 null 避免整页崩溃 */
export function decodeCoveyTopicHref(href: string | undefined): string | null {
  if (!href || !href.startsWith(COVEY_TOPIC_SCHEME)) return null;
  const raw: string = href.slice(COVEY_TOPIC_SCHEME.length);
  if (!raw) return null;
  try {
    const decoded: string = decodeURIComponent(raw);
    return decoded || null;
  } catch {
    return null;
  }
}

export interface ArtifactMarkdownHeading {
  index: number;
  level: number;
  text: string;
}

export interface ArtifactTocResult {
  headings: ArtifactMarkdownHeading[];
  total: number;
  truncated: boolean;
}

const MD_FENCE_RE = /^\s{0,3}(`{3,}|~{3,})/u;
const MD_HEADING_RE = /^(#{1,6})[ \t]+(.*)$/u;
const MD_CLOSING_HASHES_RE = /(?:^|[ \t])#+$/u;

/** 线性解析 Markdown 标题目录（无回溯爆炸，忽略围栏代码块内 #，并按上限截断） */
export function extractArtifactMarkdownHeadings(
  markdown: string,
  maxCount: number = ARTIFACT_TOC_MAX_HEADINGS,
): ArtifactTocResult {
  if (!markdown) return { headings: [], total: 0, truncated: false };
  const headings: ArtifactMarkdownHeading[] = [];
  let total = 0;
  let fenceChar = '';
  let fenceLen = 0;
  const lines: string[] = markdown.split(/\r?\n/u);
  for (const raw of lines) {
    const fm = MD_FENCE_RE.exec(raw);
    if (fm) {
      const ch: string = fm[1][0];
      const len: number = fm[1].length;
      if (!fenceChar) {
        fenceChar = ch;
        fenceLen = len;
      } else if (ch === fenceChar && len >= fenceLen && raw.trim().length === len) {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }
    if (fenceChar) continue;
    const hm = MD_HEADING_RE.exec(raw);
    if (!hm) continue;
    const body: string = hm[2]
      .trimEnd()
      .replace(MD_CLOSING_HASHES_RE, '')
      .replace(/\[([^\]]+)\]\([^)]+\)/gu, '$1')
      .replace(/[*_`~]/gu, '')
      .trim();
    if (!body) continue;
    if (headings.length < maxCount) {
      headings.push({ index: total, level: hm[1].length, text: body });
    }
    total += 1;
  }
  return {
    headings,
    total,
    truncated: total > headings.length,
  };
}

export type ArtifactRendererKind =
  | 'markdown'
  | 'diff'
  | 'log'
  | 'json'
  | 'svg-source'
  | 'code'
  | 'text';

export type ArtifactIconKind =
  | 'markdown'
  | 'diff'
  | 'json'
  | 'log'
  | 'image'
  | 'code'
  | 'file';

const MARKDOWN_EXTS: ReadonlySet<string> = new Set(['.md', '.markdown', '.mdx']);
const DIFF_EXTS: ReadonlySet<string> = new Set(['.patch', '.diff']);
const LOG_EXTS: ReadonlySet<string> = new Set(['.log', '.out', '.err']);
const JSON_EXTS: ReadonlySet<string> = new Set(['.json', '.jsonl']);
const IMAGE_EXTS: ReadonlySet<string> = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp']);

const EXT_TO_HIGHLIGHT_LANG: Readonly<Record<string, string>> = {
  '.svg': 'xml',
  '.xml': 'xml',
  '.html': 'xml',
  '.htm': 'xml',
  '.py': 'python',
  '.pyi': 'python',
  '.ts': 'typescript',
  '.tsx': 'typescript',
  '.mts': 'typescript',
  '.cts': 'typescript',
  '.js': 'javascript',
  '.jsx': 'javascript',
  '.mjs': 'javascript',
  '.cjs': 'javascript',
  '.json': 'json',
  '.jsonl': 'json',
  '.css': 'css',
  '.scss': 'scss',
  '.less': 'less',
  '.sh': 'bash',
  '.bash': 'bash',
  '.zsh': 'bash',
  '.yaml': 'yaml',
  '.yml': 'yaml',
  '.toml': 'ini',
  '.ini': 'ini',
  '.conf': 'ini',
  '.sql': 'sql',
  '.go': 'go',
  '.rs': 'rust',
  '.java': 'java',
  '.kt': 'kotlin',
  '.swift': 'swift',
  '.c': 'c',
  '.h': 'c',
  '.cc': 'cpp',
  '.cpp': 'cpp',
  '.cxx': 'cpp',
  '.hpp': 'cpp',
  '.rb': 'ruby',
  '.php': 'php',
  '.makefile': 'makefile',
  '.dockerfile': 'dockerfile',
};

/** 从文件名取小写扩展名（含点，无扩展名返回空串） */
export function extOfName(name: string): string {
  const clean: string = (name || '').trim();
  const slash: number = Math.max(clean.lastIndexOf('/'), clean.lastIndexOf('\\'));
  const base: string = slash >= 0 ? clean.slice(slash + 1) : clean;
  const dot: number = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return '';
  return base.slice(dot).toLowerCase();
}

/** 校验当前环境与产物条目是否允许走页内按需预览（旧 Bridge 缺 artifact_fetch 时自动保持飞书原链） */
export function canPreviewArtifact(
  item: Pick<ArtifactItem, 'key' | 'name'> | null | undefined,
  jobId: string | number | null | undefined,
  ops: readonly string[] | null | undefined,
): boolean {
  if (!item || !canDo(ops, 'artifact_fetch')) return false;
  const job: string = jobId === null || jobId === undefined ? '' : String(jobId).trim();
  if (!JOB_ID_RE.test(job)) return false;
  if (typeof item.key === 'string' && ARTIFACT_KEY_RE.test(item.key)) return true;
  const name: string = (item.name || '').trim();
  return Boolean(name && name.length <= 200 && !name.includes('/'));
}

/** 根据文件名与扩展名决定文本类渲染器；.svg 强制走 svg-source，绝不作为图片或内联 HTML 渲染 */
export function classifyArtifactRenderer(name: string, ext?: string): ArtifactRendererKind {
  const normalized: string = (ext || extOfName(name)).toLowerCase();
  if (normalized === '.svg') return 'svg-source';
  if (MARKDOWN_EXTS.has(normalized)) return 'markdown';
  if (DIFF_EXTS.has(normalized)) return 'diff';
  if (LOG_EXTS.has(normalized)) return 'log';
  if (JSON_EXTS.has(normalized)) return 'json';
  if (normalized && normalized in EXT_TO_HIGHLIGHT_LANG) return 'code';
  const baseLower: string = (name || '').trim().toLowerCase();
  if (baseLower === 'makefile' || baseLower === 'dockerfile') return 'code';
  return 'text';
}

/** 为顶签栏、产物列表行与分屏头挑选文件类型图标语义 */
export function artifactIconKind(name: string, ext?: string): ArtifactIconKind {
  const normalized: string = (ext || extOfName(name)).toLowerCase();
  if (normalized === '.svg') return 'code';
  if (MARKDOWN_EXTS.has(normalized)) return 'markdown';
  if (DIFF_EXTS.has(normalized)) return 'diff';
  if (JSON_EXTS.has(normalized)) return 'json';
  if (LOG_EXTS.has(normalized)) return 'log';
  if (IMAGE_EXTS.has(normalized)) return 'image';
  if (normalized && normalized in EXT_TO_HIGHLIGHT_LANG) return 'code';
  return 'file';
}

/** 返回传给 lowlight 的语言名；不认识的扩展名返回空串（走纯文本） */
export function highlightLangForExt(ext: string, name = ''): string {
  const normalized: string = (ext || extOfName(name)).toLowerCase();
  if (normalized && normalized in EXT_TO_HIGHLIGHT_LANG) return EXT_TO_HIGHLIGHT_LANG[normalized];
  const baseLower: string = (name || '').trim().toLowerCase();
  if (baseLower === 'makefile') return 'makefile';
  if (baseLower === 'dockerfile') return 'dockerfile';
  return '';
}

/** 判断后端回执 data 是否为合法的 ArtifactFetchResult（防旧服务端或异常包导致渲染崩溃） */
export function asArtifactFetchResult(data: unknown): ArtifactFetchResult | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const o = data as Record<string, unknown>;
  const kind: unknown = o.kind;
  if (kind === 'text' && typeof o.text === 'string' && typeof o.truncated === 'boolean') {
    const slice = o.slice === 'head' || o.slice === 'tail' ? o.slice : 'full';
    return {
      kind: 'text',
      key: typeof o.key === 'string' ? o.key : '',
      name: typeof o.name === 'string' ? o.name : '',
      ext: typeof o.ext === 'string' ? o.ext : '',
      ...(typeof o.size === 'number' && Number.isFinite(o.size) ? { size: o.size } : {}),
      text: o.text,
      encoding: 'utf-8',
      truncated: o.truncated,
      slice,
      shown_bytes: typeof o.shown_bytes === 'number' && Number.isFinite(o.shown_bytes) ? o.shown_bytes : o.text.length,
    };
  }
  if (kind === 'image' && typeof o.image_id === 'string' && o.image_id) {
    return {
      kind: 'image',
      key: typeof o.key === 'string' ? o.key : '',
      name: typeof o.name === 'string' ? o.name : '',
      ext: typeof o.ext === 'string' ? o.ext : '',
      ...(typeof o.size === 'number' && Number.isFinite(o.size) ? { size: o.size } : {}),
      image_id: o.image_id,
      w: typeof o.w === 'number' && Number.isFinite(o.w) ? o.w : 0,
      h: typeof o.h === 'number' && Number.isFinite(o.h) ? o.h : 0,
      mime: typeof o.mime === 'string' ? o.mime : 'image/webp',
    };
  }
  if (kind === 'file' && typeof o.file_id === 'string' && o.file_id) {
    return {
      kind: 'file',
      key: typeof o.key === 'string' ? o.key : '',
      name: typeof o.name === 'string' ? o.name : '',
      ext: typeof o.ext === 'string' ? o.ext : '',
      ...(typeof o.size === 'number' && Number.isFinite(o.size) ? { size: o.size } : {}),
      file_id: o.file_id,
      mime: typeof o.mime === 'string' ? o.mime : 'application/octet-stream',
    };
  }
  if (kind === 'fallback' && typeof o.reason === 'string') {
    const reason: ArtifactFallbackReason =
      o.reason === 'too_large'
      || o.reason === 'is_dir'
      || o.reason === 'not_found'
      || o.reason === 'denied'
      || o.reason === 'unreadable'
        ? o.reason
        : 'unreadable';
    return {
      kind: 'fallback',
      key: typeof o.key === 'string' ? o.key : '',
      name: typeof o.name === 'string' ? o.name : '',
      ext: typeof o.ext === 'string' ? o.ext : '',
      ...(typeof o.size === 'number' && Number.isFinite(o.size) ? { size: o.size } : {}),
      reason,
      message: typeof o.message === 'string' ? o.message : '',
    };
  }
  return undefined;
}

/* ---------- 1. Unified Diff / Patch 解析 ---------- */

export interface DiffLine {
  kind: 'ctx' | 'add' | 'del' | 'hunk' | 'meta';
  oldNum: number | null;
  newNum: number | null;
  text: string;
}

export interface DiffFile {
  id: string;
  path: string;
  oldPath?: string;
  status: 'modified' | 'added' | 'deleted' | 'renamed' | 'binary';
  added: number;
  deleted: number;
  lines: DiffLine[];
}

export interface ParsedDiff {
  files: DiffFile[];
  totalAdded: number;
  totalDeleted: number;
  preamble: string[];
}

const DIFF_GIT_RE = /^diff --git a\/(.+?) b\/(.+)$/u;
const HUNK_RE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/u;

function cleanDiffPath(raw: string): string {
  const trimmed: string = raw.trim().replace(/\t.*$/u, '');
  if (trimmed === '/dev/null') return '/dev/null';
  if (trimmed.startsWith('a/') || trimmed.startsWith('b/')) return trimmed.slice(2);
  return trimmed;
}

/** 解析 git diff / unified diff 文本，产出左侧文件树统计与右侧双列行号数据 */
export function parseUnifiedDiff(text: string): ParsedDiff {
  if (!text) return { files: [], totalAdded: 0, totalDeleted: 0, preamble: [] };
  const rawLines: string[] = text.replace(/\r\n/gu, '\n').split('\n');
  const files: DiffFile[] = [];
  const preamble: string[] = [];
  let current: DiffFile | null = null;
  let oldLine = 0;
  let newLine = 0;
  let inHunk = false;

  const pushFile = (path: string, oldPath?: string): DiffFile => {
    const file: DiffFile = {
      id: `df-${files.length}`,
      path,
      ...(oldPath && oldPath !== path ? { oldPath } : {}),
      status: 'modified',
      added: 0,
      deleted: 0,
      lines: [],
    };
    files.push(file);
    current = file;
    inHunk = false;
    return file;
  };

  for (let i = 0; i < rawLines.length; i += 1) {
    const line: string = rawLines[i];
    const gitMatch = DIFF_GIT_RE.exec(line);
    if (gitMatch) {
      pushFile(gitMatch[2], gitMatch[1]);
      continue;
    }

    // 兼容不带 diff --git 头的普通 diff -u 补丁（--- a/... 后紧跟 +++ b/...）
    if (!inHunk && line.startsWith('--- ') && i + 1 < rawLines.length && rawLines[i + 1].startsWith('+++ ')) {
      const oldP: string = cleanDiffPath(line.slice(4));
      const newP: string = cleanDiffPath(rawLines[i + 1].slice(4));
      if (!current) {
        const displayPath: string = newP !== '/dev/null' ? newP : oldP;
        pushFile(displayPath, oldP !== '/dev/null' ? oldP : undefined);
      }
      if (current) {
        if (oldP === '/dev/null') current.status = 'added';
        else if (newP === '/dev/null') current.status = 'deleted';
        else if (newP && newP !== current.path) current.path = newP;
      }
      i += 1;
      continue;
    }

    if (!current) {
      preamble.push(line);
      continue;
    }

    if (line.startsWith('new file mode ')) {
      current.status = 'added';
      continue;
    }
    if (line.startsWith('deleted file mode ')) {
      current.status = 'deleted';
      continue;
    }
    if (line.startsWith('rename from ')) {
      current.status = 'renamed';
      current.oldPath = line.slice('rename from '.length).trim();
      continue;
    }
    if (line.startsWith('rename to ')) {
      current.status = 'renamed';
      current.path = line.slice('rename to '.length).trim();
      continue;
    }
    if (line.startsWith('Binary files ') || line === 'GIT binary patch') {
      current.status = 'binary';
      current.lines.push({ kind: 'meta', oldNum: null, newNum: null, text: line });
      inHunk = false;
      continue;
    }

    const hm = HUNK_RE.exec(line);
    if (hm) {
      oldLine = Number(hm[1]);
      newLine = Number(hm[3]);
      inHunk = true;
      current.lines.push({ kind: 'hunk', oldNum: null, newNum: null, text: line });
      continue;
    }

    if (!inHunk) {
      if (
        line.startsWith('index ')
        || line.startsWith('old mode ')
        || line.startsWith('new mode ')
        || line.startsWith('similarity index ')
        || line.startsWith('dissimilarity index ')
        || line.startsWith('--- ')
        || line.startsWith('+++ ')
      ) {
        continue;
      }
      if (line.trim()) {
        current.lines.push({ kind: 'meta', oldNum: null, newNum: null, text: line });
      }
      continue;
    }

    if (line.startsWith('+')) {
      current.added += 1;
      current.lines.push({ kind: 'add', oldNum: null, newNum: newLine, text: line.slice(1) });
      newLine += 1;
    } else if (line.startsWith('-')) {
      current.deleted += 1;
      current.lines.push({ kind: 'del', oldNum: oldLine, newNum: null, text: line.slice(1) });
      oldLine += 1;
    } else if (line.startsWith('\\')) {
      current.lines.push({ kind: 'meta', oldNum: null, newNum: null, text: line });
    } else {
      // 末尾空行不伪造成多出来的上下文行
      if (i === rawLines.length - 1 && line === '') continue;
      const body: string = line.startsWith(' ') ? line.slice(1) : line;
      current.lines.push({ kind: 'ctx', oldNum: oldLine, newNum: newLine, text: body });
      oldLine += 1;
      newLine += 1;
    }
  }

  let totalAdded = 0;
  let totalDeleted = 0;
  for (const f of files) {
    totalAdded += f.added;
    totalDeleted += f.deleted;
  }
  const cleanPreamble: string[] = preamble.some((l: string) => l.trim()) ? preamble : [];
  return { files, totalAdded, totalDeleted, preamble: cleanPreamble };
}

/* ---------- 2. Log 解析与 ERROR 筛选（去 ANSI、按错误块计数、保留紧跟堆栈） ---------- */

export type LogLevel = 'error' | 'warn' | 'normal';

export interface LogLine {
  num: number;
  level: LogLevel;
  text: string;
}

export interface ParsedLogLines {
  lines: LogLine[];
  errorCount: number;
  warnCount: number;
  droppedLeadingPartial: boolean;
}

// 剥离 ANSI CSI/OSC 控制转义序列，避免 loguru/rich 等彩色日志干扰错误识别与展示
// eslint-disable-next-line no-control-regex
const ANSI_ESCAPE_RE = /\u001b\[[0-9;?]*[ -/]*[@-~]|\u001b\][^\u0007\u001b]*(?:\u0007|\u001b\\)/gu;

/** 去除日志中的 ANSI 终端颜色与控制转义序列 */
export function stripAnsi(text: string): string {
  return text.includes('\u001b') ? text.replace(ANSI_ESCAPE_RE, '') : text;
}

const LOG_ERROR_CI_RE = /\b(?:ERROR|FATAL|CRITICAL|PANIC|PANICKED|EXCEPTION|TRACEBACK)\b|^\s*Traceback \(most recent call last\):|\bERR\b|\[E\]|"level"\s*:\s*"(?:error|fatal|critical)"|\blevel=(?:error|fatal|panic)\b/iu;
const LOG_ERROR_CS_RE = /^\s*(?:E\d{4}\s+\d{2}:\d{2}:\d{2}|FAILED\b|E {3,}\S)/u;
const LOG_WARN_CI_RE = /\b(?:WARN|WARNING)\b|\[W\]|"level"\s*:\s*"warn(?:ing)?"|\blevel=warn(?:ing)?\b/iu;
const LOG_WARN_CS_RE = /^\s*W\d{4}\s+\d{2}:\d{2}:\d{2}/u;
const LOG_TIMESTAMP_HEAD_RE = /^\s*(?:\d{4}[-/]\d{2}[-/]\d{2}[T\s]\d{2}:\d{2}:\d{2}|\d{2}:\d{2}:\d{2}|[IWEF]\d{4}\s+\d{2}:\d{2}:\d{2})/u;
const LOG_NEW_NON_ERR_RE = /^\s*(?:\d{4}[-/]\d{2}[-/]\d{2}[T\s]\d{2}:\d{2}:\d{2}|\d{2}:\d{2}:\d{2})[\s.,\d|]*(?:\[?(?:INFO|DEBUG|TRACE|WARN|WARNING)\]?)|^\s*[IW]\d{4}\s+\d{2}:\d{2}:\d{2}/iu;
const STACK_CONT_RE = /^(?:\s+\S|Caused by:|During handling of the above exception|[A-Za-z_][\w.]*(?:Error|Exception|Failure)\s*:|goroutine \d+\b|created by\s|E {3,}\S|[A-Za-z0-9_./-]+\([0-9a-fx, .]*\)$)/u;

export function classifyLogLine(line: string): LogLevel {
  const clean: string = stripAnsi(line);
  if (LOG_ERROR_CI_RE.test(clean) || LOG_ERROR_CS_RE.test(clean)) return 'error';
  if (LOG_WARN_CI_RE.test(clean) || LOG_WARN_CS_RE.test(clean)) return 'warn';
  return 'normal';
}

export function parseLogLines(
  text: string,
  opts?: { truncated?: boolean; slice?: 'full' | 'head' | 'tail' },
): ParsedLogLines {
  if (!text) return { lines: [], errorCount: 0, warnCount: 0, droppedLeadingPartial: false };
  const raw: string[] = text.replace(/\r\n/gu, '\n').split('\n');
  if (raw.length > 1 && raw[raw.length - 1] === '') raw.pop();

  let droppedLeadingPartial = false;
  if (opts?.truncated && opts.slice === 'tail' && raw.length > 1) {
    // 末尾按字节截断时，首行通常是上一行的残缺半行，丢弃避免误导阅读与筛选
    raw.shift();
    droppedLeadingPartial = true;
  }

  const lines: LogLine[] = [];
  let errorCount = 0;
  let warnCount = 0;
  let inErrorBlock = false;
  for (let i = 0; i < raw.length; i += 1) {
    const clean: string = stripAnsi(raw[i]);
    const level: LogLevel = classifyLogLine(clean);
    if (level === 'error') {
      const startsNewBlock: boolean = !inErrorBlock || LOG_TIMESTAMP_HEAD_RE.test(clean);
      if (startsNewBlock) errorCount += 1;
      inErrorBlock = true;
    } else if (
      inErrorBlock
      && clean.length > 0
      && level !== 'warn'
      && !LOG_NEW_NON_ERR_RE.test(clean)
      && STACK_CONT_RE.test(clean)
    ) {
      // 紧跟在错误行后的堆栈/异常总结续行归属同一错误块
    } else {
      inErrorBlock = false;
      if (level === 'warn') warnCount += 1;
    }
    lines.push({ num: i + 1, level, text: clean });
  }
  return { lines, errorCount, warnCount, droppedLeadingPartial };
}

/** 只看 ERROR 时保留每一条 ERROR 及其紧跟的缩进堆栈与 Go goroutine 续行，避免报错上下文被截断 */
export function filterErrorLogLines(lines: readonly LogLine[]): LogLine[] {
  const out: LogLine[] = [];
  let keepStack = false;
  for (const row of lines) {
    if (row.level === 'error') {
      out.push(row);
      keepStack = true;
      continue;
    }
    if (keepStack && row.text.length > 0 && row.level !== 'warn' && !LOG_NEW_NON_ERR_RE.test(row.text) && STACK_CONT_RE.test(row.text)) {
      out.push({ ...row, level: 'error' });
      continue;
    }
    keepStack = false;
  }
  return out;
}

/* ---------- 3. JSON 解析、超深嵌套保护与全部展开预算规划 ---------- */

export type JsonParseOutcome =
  | { ok: true; value: unknown; formatted: string }
  | { ok: false; reason: 'truncated' | 'jsonl' | 'too_deep' | 'invalid' };

export function tryParseJsonDocument(text: string, truncated: boolean, ext = '.json'): JsonParseOutcome {
  if (truncated) return { ok: false, reason: 'truncated' };
  if (ext.toLowerCase() === '.jsonl') return { ok: false, reason: 'jsonl' };
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch (err) {
    if (err instanceof RangeError) return { ok: false, reason: 'too_deep' };
    return { ok: false, reason: 'invalid' };
  }
  try {
    const formatted: string = JSON.stringify(value, null, 2);
    return { ok: true, value, formatted };
  } catch (err) {
    if (err instanceof RangeError) return { ok: false, reason: 'too_deep' };
    return { ok: false, reason: 'invalid' };
  }
}

export interface JsonExpandPlan {
  expandedPaths: Set<string>;
  truncated: boolean;
  shownRows: number;
}

/** 迭代规划 JSON「全部展开」的节点集合，按行预算上限截停，防超宽网格展开数十万行且零递归栈溢出 */
export function planJsonExpandAll(
  rootValue: unknown,
  maxRows: number = JSON_EXPAND_ALL_MAX_ROWS,
  pageLimit: number = JSON_CHILDREN_PAGE,
): JsonExpandPlan {
  const expandedPaths = new Set<string>();
  const isBranch = (v: unknown): boolean => v !== null && typeof v === 'object';
  if (!isBranch(rootValue)) {
    return { expandedPaths, truncated: false, shownRows: 1 };
  }
  // 使用显式队列（BFS 优先展开浅层再展开深层）遍历，确保顶部结构优先可见且无递归栈溢出
  const queue: { path: string; value: unknown }[] = [{ path: 'root', value: rootValue }];
  let qHead = 0;
  let shownRows = 1;
  let truncated = false;

  while (qHead < queue.length) {
    const cur = queue[qHead];
    qHead += 1;
    const raw = cur.value;
    const childList: [string, unknown][] = Array.isArray(raw)
      ? raw.map((item: unknown, idx: number): [string, unknown] => [String(idx), item])
      : Object.entries(raw as Record<string, unknown>);
    if (childList.length === 0) continue;

    const visibleCount: number = Math.min(childList.length, pageLimit);
    // 展开该分支新增：visibleCount 个子项行 + 闭合括号行（以及可能存在的“展开其余”按钮行）
    const cost: number = visibleCount + 1 + (childList.length > visibleCount ? 1 : 0);
    if (shownRows + cost > maxRows && expandedPaths.size > 0) {
      truncated = true;
      break;
    }
    expandedPaths.add(cur.path);
    shownRows += cost;
    for (let i = 0; i < visibleCount; i += 1) {
      const [k, v] = childList[i];
      if (isBranch(v)) {
        queue.push({ path: `${cur.path}.${k}`, value: v });
      }
    }
    if (shownRows >= maxRows) {
      if (qHead < queue.length) truncated = true;
      break;
    }
  }
  return { expandedPaths, truncated, shownRows };
}

/* ---------- 4. 截断区间说明、划词引用与降级原因文案 ---------- */

export interface SliceDisplayInfo {
  totalLabel: string;
  shownLabel: string;
  rangeLabel: string;
  headline: string;
}

function fmtByteBound(bytes: number): string {
  if (bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  return fileSize(bytes);
}

/** 构造 >512 KiB 琥珀色截断条的清晰字节区间文案（绝不静默截断） */
export function formatArtifactSliceInfo(res: Pick<ArtifactFetchText, 'size' | 'shown_bytes' | 'slice' | 'truncated'>): SliceDisplayInfo {
  const total: number = typeof res.size === 'number' && res.size > 0 ? res.size : res.shown_bytes;
  const shown: number = Math.max(0, Math.min(res.shown_bytes, total || res.shown_bytes));
  const totalLabel: string = fmtByteBound(total);
  const shownLabel: string = fmtByteBound(shown);
  if (!res.truncated || res.slice === 'full') {
    return {
      totalLabel,
      shownLabel,
      rangeLabel: `全文 ${totalLabel}`,
      headline: `完整内容（${totalLabel}）`,
    };
  }
  const limitLabel: string = `${Math.round(ARTIFACT_TEXT_MAX_BYTES / 1024)} KB`;
  if (res.slice === 'tail') {
    const startBytes: number = Math.max(0, total - shown);
    const rangeLabel = `${fmtByteBound(startBytes)} – ${totalLabel}`;
    return {
      totalLabel,
      shownLabel,
      rangeLabel,
      headline: `文件共 ${totalLabel}（超过 ${limitLabel}），当前显示末尾 ${shownLabel}（${rangeLabel}）`,
    };
  }
  const rangeLabel = `0 B – ${shownLabel}`;
  return {
    totalLabel,
    shownLabel,
    rangeLabel,
    headline: `文件共 ${totalLabel}（超过 ${limitLabel}），当前显示开头 ${shownLabel}（${rangeLabel}）`,
  };
}

/** Markdown 产物划词「引用到当前话题输入框」的干净 Markdown 摘录 */
export function buildArtifactQuoteSnippet(opts: {
  name: string;
  text: string;
  link?: string;
}): string {
  const clean: string = opts.text.replace(/\r\n?/gu, '\n').trim();
  if (!clean) return '';
  const name: string = opts.name.trim() || '产物文件';
  const header: string = opts.link ? `参考产物「[\`${name}\`](${opts.link})」：` : `参考产物「\`${name}\`」：`;
  const quoted: string = clean
    .split('\n')
    .map((line: string) => (line.trim() ? `> ${line}` : '>'))
    .join('\n');
  return `${header}\n${quoted}`;
}

export type ArtifactErrorKind = ArtifactFallbackReason | 'offline' | 'timeout' | 'failed' | 'unsupported';

export interface ArtifactFallbackCopy {
  title: string;
  detail: string;
  canRetry: boolean;
}

export function describeArtifactFallback(
  kind: ArtifactErrorKind,
  backendMessage?: string,
): ArtifactFallbackCopy {
  const msg: string = (backendMessage || '').trim();
  switch (kind) {
    case 'offline':
      return {
        title: '当前离线，无法拉取开发机产物',
        detail: msg || '网络恢复后点重试即可查看；如果这份文件已经传到飞书云空间，也可以直接打开原链。',
        canRetry: true,
      };
    case 'timeout':
      return {
        title: '读取超时（超过 15 秒无响应）',
        detail: msg || '开发机上的 Covey 可能暂时离线或正在忙；可点重新拉取，或直接去飞书云空间打开。',
        canRetry: true,
      };
    case 'too_large':
      return {
        title: '文件超过 20 MB，不支持页内打开',
        detail: msg || '大文件请直接前往飞书云空间查看或下载。',
        canRetry: false,
      };
    case 'is_dir':
      return {
        title: '这是目录，无法直接页内预览',
        detail: msg || '目录产物请前往飞书云空间或开发机查看。',
        canRetry: false,
      };
    case 'not_found':
      return {
        title: '开发机上已找不到这份产物',
        detail: msg || '该文件可能已被清理、改名，或旧轮次存在同名文件；如果已上传云空间，可直接打开飞书原链。',
        canRetry: true,
      };
    case 'denied':
      return {
        title: '出于安全限制，不支持页内查看',
        detail: msg || '配置文件、凭据文件或符号链接默认禁止通过网页读取。',
        canRetry: false,
      };
    case 'unsupported':
      return {
        title: '当前开发机版本暂不支持页内预览',
        detail: msg || '升级本机 Covey 后即可页内秒开产物；目前可先去飞书云空间查看。',
        canRetry: false,
      };
    case 'unreadable':
      return {
        title: '暂时无法读取这份产物',
        detail: msg || '文件所在设备可能离线或不是普通文件，请稍后重试或去飞书云空间打开。',
        canRetry: true,
      };
    default:
      return {
        title: '未能拉取这份产物',
        detail: msg || '请稍后重试，或直接打开飞书云空间原链。',
        canRetry: true,
      };
  }
}
