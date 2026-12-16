/** 本地文件预览抽屉的轻量状态与路径解析器（无外部依赖，避免与 Md.tsx 循环引用） */

export interface FileTarget {
  path: string;
  lineStart?: number;
  lineEnd?: number;
  label?: string;
}

type Listener = (target: FileTarget | null) => void;
let currentTarget: FileTarget | null = null;
const listeners = new Set<Listener>();

export function openFilePreview(target: FileTarget): void {
  currentTarget = { ...target };
  listeners.forEach((fn) => fn(currentTarget));
}

export function closeFilePreview(): void {
  currentTarget = null;
  listeners.forEach((fn) => fn(null));
}

export function subscribeFilePreview(fn: Listener): () => void {
  listeners.add(fn);
  fn(currentTarget);
  return () => {
    listeners.delete(fn);
  };
}

function parseLineHash(frag: string): { lineStart?: number; lineEnd?: number } {
  const m = /^L?(\d+)(?:-L?(\d+))?$/iu.exec(frag.trim());
  if (!m) return {};
  const s = Number(m[1]);
  const e = m[2] ? Number(m[2]) : s;
  if (!Number.isFinite(s) || s <= 0) return {};
  return { lineStart: s, lineEnd: Number.isFinite(e) && e >= s ? e : s };
}

function safeDecode(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}

export const HTML_SANDBOX_ATTR = 'allow-scripts';
export const HTML_PREVIEW_CSP =
  "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' data: blob:; style-src 'unsafe-inline' data: blob:; img-src data: blob:; font-src data: blob:; media-src data: blob:; connect-src 'none'; form-action 'none'; object-src 'none'; base-uri 'none';";

export function isPreviewableLocalPrefix(raw: string): boolean {
  return (
    raw.startsWith('/Users/') ||
    raw.startsWith('/home/') ||
    raw.startsWith('/tmp/') ||
    raw.startsWith('/private/tmp/') ||
    raw.startsWith('~/')
  );
}

export function isHtmlExt(ext: string | undefined): boolean {
  const lower: string = (ext || '').trim().toLowerCase();
  return lower === '.html' || lower === '.htm';
}

/** 为单文件 HTML 预览注入强隔离 CSP（配合 iframe sandbox="allow-scripts" 且绝无 allow-same-origin） */
export function buildSandboxedHtml(rawHtml: string): string {
  const metaTag = `<meta http-equiv="Content-Security-Policy" content="${HTML_PREVIEW_CSP}">`;
  const headMatch: RegExpExecArray | null = /<head\b[^>]*>/iu.exec(rawHtml);
  if (headMatch && headMatch.index !== undefined) {
    const insertAt: number = headMatch.index + headMatch[0].length;
    return `${rawHtml.slice(0, insertAt)}${metaTag}${rawHtml.slice(insertAt)}`;
  }
  const htmlMatch: RegExpExecArray | null = /<html\b[^>]*>/iu.exec(rawHtml);
  if (htmlMatch && htmlMatch.index !== undefined) {
    const insertAt: number = htmlMatch.index + htmlMatch[0].length;
    return `${rawHtml.slice(0, insertAt)}<head>${metaTag}</head>${rawHtml.slice(insertAt)}`;
  }
  const docMatch: RegExpExecArray | null = /^\s*<!doctype\b[^>]*>/iu.exec(rawHtml);
  if (docMatch && docMatch.index !== undefined) {
    const insertAt: number = docMatch.index + docMatch[0].length;
    return `${rawHtml.slice(0, insertAt)}${metaTag}${rawHtml.slice(insertAt)}`;
  }
  return `${metaTag}${rawHtml}`;
}

/** 解压后端通过 gzip+base64 传回的大型 HTML 文本（使用原生 DecompressionStream，零外部依赖） */
export async function decodeGzipBase64Text(b64: string): Promise<string> {
  if (typeof DecompressionStream !== 'function') {
    throw new Error('当前浏览器不支持在线解压大型 HTML，请点击「在本机打开」查看');
  }
  const bin: string = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Response(stream).text();
}

/** 解析 Markdown 链接 href（支持 file:///Users/...#L10-L20、/Users/...:10、Linux /home/user/...、~/...） */
export function parseLocalHref(rawHref: string | undefined): FileTarget | null {
  if (!rawHref) return null;
  const href: string = rawHref.trim();
  if (!href) return null;
  if (/^https?:\/\//iu.test(href) || /^mailto:/iu.test(href) || /^covey-topic:/iu.test(href)) return null;

  let pathPart = '';
  let hashPart = '';
  if (/^file:\/\//iu.test(href)) {
    const hashIdx = href.indexOf('#');
    const main = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
    hashPart = hashIdx >= 0 ? href.slice(hashIdx + 1) : '';
    pathPart = safeDecode(main.replace(/^file:\/\/(?:localhost)?/iu, ''));
  } else if (isPreviewableLocalPrefix(href)) {
    const hashIdx = href.indexOf('#');
    const main = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
    hashPart = hashIdx >= 0 ? href.slice(hashIdx + 1) : '';
    pathPart = safeDecode(main);
  } else {
    return null;
  }

  let lines = hashPart ? parseLineHash(hashPart) : {};
  if (!lines.lineStart) {
    const colon = /:(\d+)(?:-(\d+))?$/u.exec(pathPart);
    if (colon) {
      pathPart = pathPart.slice(0, colon.index);
      lines = parseLineHash(colon[2] ? `${colon[1]}-${colon[2]}` : colon[1]);
    }
  }
  if (!pathPart || pathPart.length < 3) return null;
  return { path: pathPart, ...lines };
}

/** 判断一段行内代码/纯文本是否像本机文件路径（如 /Users/alice/foo/bar.py:12、/home/user/a.html 或 ~/a/b.md） */
export function parseLocalTextPath(raw: string): FileTarget | null {
  const s: string = raw.trim();
  if (!s || s.includes('\n') || s.length > 512) return null;
  if (/^file:\/\//iu.test(s)) return parseLocalHref(s);
  if (!isPreviewableLocalPrefix(s)) {
    return null;
  }
  // 排除包含空白的命令串（允许路径里偶发空格仅当最后段带扩展名且不含常见 shell 操作符）
  if (/[|;&><`$"'()]/u.test(s)) return null;
  const parts = s.split('/');
  if (parts.length < 3) return null;
  return parseLocalHref(s);
}
