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

/** 解析 Markdown 链接 href（支持 file:///Users/...#L10-L20、/Users/...:10、~/...） */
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
  } else if (href.startsWith('/Users/') || href.startsWith('/tmp/') || href.startsWith('/private/tmp/') || href.startsWith('~/')) {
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

/** 判断一段行内代码/纯文本是否像本机文件路径（如 /Users/bytedance/foo/bar.py:12 或 ~/a/b.md） */
export function parseLocalTextPath(raw: string): FileTarget | null {
  const s: string = raw.trim();
  if (!s || s.includes('\n') || s.length > 512) return null;
  if (/^file:\/\//iu.test(s)) return parseLocalHref(s);
  if (!(s.startsWith('/Users/') || s.startsWith('/tmp/') || s.startsWith('/private/tmp/') || s.startsWith('~/'))) {
    return null;
  }
  // 排除包含空白的命令串（允许路径里偶发空格仅当最后段带扩展名且不含常见 shell 操作符）
  if (/[|;&><`$"'()]/u.test(s)) return null;
  const parts = s.split('/');
  if (parts.length < 3) return null;
  return parseLocalHref(s);
}
