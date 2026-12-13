/**
 * 自托管静态资源压缩中间件（纯 Node，无 Nest 装饰器，零新增依赖，可直接被单测导入）：
 * - 优先复用构建期预生成的 .br / .gz 伴随文件；
 * - 伴随文件缺失或过期时，对 512B ~ 8MiB 的文本资源按需压缩并做有界内存缓存（最多 64 项）；
 * - 返回 Vary: Accept-Encoding、静态缓存头与弱 ETag / 304 校验；
 * - 显式跳过 Range / If-Range、/api/*、/openapi/*、路径穿越与二进制图片文件。
 */
import { existsSync, readFileSync, statSync } from 'node:fs';
import { extname, resolve, sep } from 'node:path';
import { brotliCompressSync, constants as zlibConstants, gzipSync } from 'node:zlib';
import type { NextFunction, Request, Response } from 'express';

type Encoding = 'br' | 'gzip';

const COMPRESSIBLE_MIME: Record<string, string> = {
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.xml': 'application/xml; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
};

const MIN_COMPRESS_BYTES = 512;
const MAX_COMPRESS_BYTES = 8 * 1024 * 1024;
const CACHE_MAX_ENTRIES = 64;

interface CacheItem {
  body: Buffer;
  etag: string;
}

const dynamicCache = new Map<string, CacheItem>();

/** 解析 Accept-Encoding 优先选择 br 或 gzip / x-gzip（尊重 q 权重与 q=0 禁用） */
export function pickEncoding(header: unknown): Encoding | null {
  if (typeof header !== 'string' || !header) return null;
  let brQ = -1;
  let gzQ = -1;
  for (const part of header.split(',')) {
    const [rawName, ...params] = part.trim().toLowerCase().split(';');
    const name: string = rawName.trim();
    if (name !== 'br' && name !== 'gzip' && name !== 'x-gzip') continue;
    let q = 1;
    for (const p of params) {
      const m: RegExpMatchArray | null = /^q\s*=\s*([0-9.]+)$/u.exec(p.trim());
      if (m) q = Number(m[1]);
    }
    if (!Number.isFinite(q)) continue;
    if (name === 'br') brQ = Math.max(brQ, q);
    else gzQ = Math.max(gzQ, q);
  }
  if (brQ > 0 && brQ >= gzQ) return 'br';
  if (gzQ > 0) return 'gzip';
  return null;
}

function etagMatches(header: unknown, tag: string): boolean {
  if (typeof header !== 'string' || !header) return false;
  const bare = (v: string): string => v.trim().replace(/^W\//u, '');
  const want: string = bare(tag);
  return header.split(',').some((t: string) => t.trim() === '*' || bare(t) === want);
}

function readCompressed(filePath: string, encoding: Encoding, mtimeMs: number, rawSize: number): CacheItem | null {
  const sidecarPath = `${filePath}.${encoding === 'br' ? 'br' : 'gz'}`;
  if (existsSync(sidecarPath)) {
    try {
      const st = statSync(sidecarPath);
      if (st.isFile() && st.mtimeMs + 1000 >= mtimeMs) {
        const body: Buffer = readFileSync(sidecarPath);
        const etag = `W/"${st.size.toString(16)}-${Math.floor(st.mtimeMs).toString(16)}-${encoding}"`;
        return { body, etag };
      }
    } catch {
      /* 伴随文件不可读时退回实时压缩 */
    }
  }
  if (rawSize < MIN_COMPRESS_BYTES || rawSize > MAX_COMPRESS_BYTES) return null;
  const key = `${filePath}:${encoding}:${Math.floor(mtimeMs)}:${rawSize}`;
  const hit: CacheItem | undefined = dynamicCache.get(key);
  if (hit) return hit;
  try {
    const raw: Buffer = readFileSync(filePath);
    const body: Buffer = encoding === 'br'
      ? brotliCompressSync(raw, { params: { [zlibConstants.BROTLI_PARAM_QUALITY]: 4 } })
      : gzipSync(raw, { level: 6 });
    const etag = `W/"${body.length.toString(16)}-${Math.floor(mtimeMs).toString(16)}-${encoding}"`;
    const item: CacheItem = { body, etag };
    if (dynamicCache.size >= CACHE_MAX_ENTRIES) {
      const oldest: string | undefined = dynamicCache.keys().next().value;
      if (oldest !== undefined) dynamicCache.delete(oldest);
    }
    dynamicCache.set(key, item);
    return item;
  } catch {
    return null;
  }
}

/** 按 Accept-Encoding 发送单个静态文件（命中 .br/.gz 或实时压缩）；无法处理返回 false 交由调用方回退 */
export function sendCompressedFile(
  req: Pick<Request, 'method' | 'headers'>,
  res: Pick<Response, 'statusCode' | 'setHeader' | 'removeHeader' | 'end'>,
  filePath: string,
  cacheControl: string,
): boolean {
  if (req.headers.range !== undefined || req.headers['if-range'] !== undefined) return false;
  const ext: string = extname(filePath).toLowerCase();
  const mime: string | undefined = COMPRESSIBLE_MIME[ext];
  if (!mime) return false;
  const encoding: Encoding | null = pickEncoding(req.headers['accept-encoding']);
  if (!encoding) return false;
  let st;
  try {
    st = statSync(filePath);
  } catch {
    return false;
  }
  if (!st.isFile()) return false;
  const item: CacheItem | null = readCompressed(filePath, encoding, st.mtimeMs, st.size);
  if (!item) return false;
  res.setHeader('Vary', 'Accept-Encoding');
  res.setHeader('Cache-Control', cacheControl);
  res.setHeader('ETag', item.etag);
  if (etagMatches(req.headers['if-none-match'], item.etag)) {
    res.statusCode = 304;
    res.removeHeader('Content-Type');
    res.end();
    return true;
  }
  res.statusCode = 200;
  res.setHeader('Content-Type', mime);
  res.setHeader('Content-Encoding', encoding);
  res.setHeader('Content-Length', String(item.body.length));
  if (req.method === 'HEAD') {
    res.end();
  } else {
    res.end(item.body);
  }
  return true;
}

/** Express 静态资源压缩中间件：挂在 useStaticAssets 之前，拦截静态文件提供 .br/.gz 传输 */
export function createStaticCompressMiddleware(staticDir: string) {
  const root: string = resolve(staticDir);
  const rootWithSep: string = root.endsWith(sep) ? root : `${root}${sep}`;
  return (req: Request, res: Response, next: NextFunction): void => {
    if (
      (req.method !== 'GET' && req.method !== 'HEAD') ||
      req.headers.range !== undefined ||
      req.headers['if-range'] !== undefined
    ) {
      next();
      return;
    }
    const rawPath: string = (req.path || req.url || '').split('?')[0];
    if (
      !rawPath ||
      rawPath === '/' ||
      rawPath.endsWith('/') ||
      rawPath.endsWith('.br') ||
      rawPath.endsWith('.gz') ||
      rawPath === '/api' ||
      rawPath.startsWith('/api/') ||
      rawPath === '/openapi' ||
      rawPath.startsWith('/openapi/')
    ) {
      next();
      return;
    }
    let decoded: string;
    try {
      decoded = decodeURIComponent(rawPath);
    } catch {
      next();
      return;
    }
    if (decoded.includes('\0')) {
      next();
      return;
    }
    const rel: string = decoded.replace(/^\/+/u, '');
    const full: string = resolve(root, rel);
    if (!full.startsWith(rootWithSep)) {
      next();
      return;
    }
    const ext: string = extname(full).toLowerCase();
    const cacheControl: string = decoded.startsWith('/assets/')
      ? 'public, max-age=31536000, immutable'
      : ext === '.html'
        ? 'no-cache'
        : ext === '.webmanifest'
          ? 'public, max-age=0, must-revalidate'
          : 'public, max-age=3600';
    if (sendCompressedFile(req, res, full, cacheControl)) return;
    next();
  };
}
