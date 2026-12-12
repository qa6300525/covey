/**
 * PWA 桌面应用清单同源下发与路径规范化（纯 Node + Express 中间件，无 Nest 装饰器，供单测直接导入）：
 * - 解决托管平台下构建期把 manifest 改到 CDN 跨域、子路径 /app/<id> 落到根路径 404、
 *   以及平台静态中间件缺 .webmanifest MIME（回 application/octet-stream）导致浏览器拒绝安装的问题；
 * - 同时兼容默认子路径（/app/<id>）、自定义域名根路径（/）和自托管根路径，按实际访问前缀生成同源 id / start_url / scope；
 * - 托管态优先把图标地址指向构建期写进 index.html 的公开 CDN 前缀，避免系统安装器不带登录态拉取图标被鉴权拦下。
 */
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { NextFunction, Request, Response } from 'express';

export const MANIFEST_CONTENT_TYPE = 'application/manifest+json; charset=utf-8';
export const MANIFEST_CACHE_CONTROL = 'public, max-age=0, must-revalidate';

const SAFE_SEGMENT_RE = /^[A-Za-z0-9._~-]+$/u;

interface ManifestIcon {
  src?: unknown;
  sizes?: unknown;
  type?: unknown;
  purpose?: unknown;
  [k: string]: unknown;
}

/** 规范化站点前缀：根路径返回空串，子路径返回不带尾斜杠的 "/app/app_xxx" 形式，拒绝非法字符或越界段 */
export function normalizePwaBasePath(raw?: string | null): string {
  const trimmed: string = String(raw ?? '').trim();
  if (!trimmed || trimmed === '/') return '';
  const withoutTrailing: string = trimmed.replace(/\/+$/u, '');
  const withLeading: string = withoutTrailing.startsWith('/') ? withoutTrailing : `/${withoutTrailing}`;
  const segments: string[] = withLeading.split('/').filter(Boolean);
  if (!segments.length) return '';
  for (const seg of segments) {
    if (seg === '.' || seg === '..' || !SAFE_SEGMENT_RE.test(seg)) return '';
  }
  return `/${segments.join('/')}`;
}

/** 为入口 HTML 拼出同源 manifest 链接地址 */
export function manifestHrefFor(basePath?: string | null): string {
  const norm: string = normalizePwaBasePath(basePath);
  return norm ? `${norm}/manifest.webmanifest` : '/manifest.webmanifest';
}

/** 从构建后的 index.html 提取公开 CDN 图标前缀（若 apple-touch-icon 指向 https://...，返回末尾带 / 的前缀） */
export function extractCdnBaseFromHtml(html: string): string {
  if (!html) return '';
  const m: RegExpMatchArray | null = /<link\b[^>]*\brel=(?:"apple-touch-icon"|'apple-touch-icon')[^>]*>/iu.exec(html);
  if (!m) return '';
  const hrefMatch: RegExpMatchArray | null = /\bhref=(?:"([^"]+)"|'([^']+)')/iu.exec(m[0]);
  const href: string = (hrefMatch?.[1] ?? hrefMatch?.[2] ?? '').trim();
  if (!/^https?:\/\//iu.test(href)) return '';
  const idx: number = href.lastIndexOf('/');
  return idx >= 0 ? href.slice(0, idx + 1) : '';
}

/** 按当前访问前缀与可选 CDN 图标前缀生成有效 Web App Manifest JSON */
export function buildManifestPayload(
  rawManifestJson: string,
  opts: { basePath?: string | null; cdnIconBase?: string },
): string {
  const parsed = JSON.parse(rawManifestJson) as Record<string, unknown>;
  const base: string = normalizePwaBasePath(opts.basePath);
  const startUrl: string = base ? `${base}/` : '/';
  const scope: string = base || '/';
  const cdnBase: string = opts.cdnIconBase && /^https?:\/\//iu.test(opts.cdnIconBase)
    ? (opts.cdnIconBase.endsWith('/') ? opts.cdnIconBase : `${opts.cdnIconBase}/`)
    : '';

  const icons: unknown = Array.isArray(parsed.icons)
    ? (parsed.icons as ManifestIcon[]).map((icon) => {
      const rawSrc: string = typeof icon?.src === 'string' ? icon.src.trim() : '';
      if (!rawSrc) return icon;
      if (/^https?:\/\//iu.test(rawSrc)) return icon;
      const cleanRel: string = rawSrc.replace(/^\.\//u, '').replace(/^\/+/u, '');
      const resolvedSrc: string = cdnBase ? `${cdnBase}${cleanRel}` : `${base}/${cleanRel}`;
      return { ...icon, src: resolvedSrc };
    })
    : parsed.icons;

  return JSON.stringify({
    ...parsed,
    id: startUrl,
    start_url: startUrl,
    scope,
    ...(icons !== undefined ? { icons } : {}),
  }, null, 2);
}

/**
 * 解析请求路径是否为合法的 manifest.webmanifest 请求，并提取路径前缀：
 * 仅放行根路径 /manifest.webmanifest、配置的 defaultBase/manifest.webmanifest 与标准托管子路径 /app/<id>/manifest.webmanifest，
 * 拒绝 /app/<id>/topics/... 这类深路由误命中及非法/越界段。
 */
export function matchManifestRequestPath(
  pathname: string,
  defaultBasePath?: string | null,
): { matched: boolean; pathBase: string } {
  const clean: string = String(pathname || '').split('?')[0];
  if (clean === '/manifest.webmanifest') return { matched: true, pathBase: '' };
  if (!clean.endsWith('/manifest.webmanifest')) return { matched: false, pathBase: '' };
  const rawPrefix: string = clean.slice(0, -'/manifest.webmanifest'.length);
  const norm: string = normalizePwaBasePath(rawPrefix);
  if (!norm) return { matched: false, pathBase: '' };
  const normDefault: string = normalizePwaBasePath(defaultBasePath);
  if (normDefault && norm === normDefault) return { matched: true, pathBase: norm };
  const segs: string[] = norm.split('/').filter(Boolean);
  if (segs.length === 2 && segs[0] === 'app') {
    return { matched: true, pathBase: norm };
  }
  return { matched: false, pathBase: '' };
}

export interface PwaManifestMiddlewareOpts {
  clientDir: string;
  fallbackPublicDir?: string;
  defaultBasePath?: string;
}

/**
 * 托管端 Express 中间件（须注册在 configureApp / createPublicAssetsMiddleware 之前）：
 * 拦截 /manifest.webmanifest 与任意安全子路径下的 <prefix>/manifest.webmanifest，
 * 以标准 application/manifest+json; charset=utf-8 返回与当前访问域/子路径同源匹配的清单。
 */
export function createPwaManifestMiddleware(opts: PwaManifestMiddlewareOpts) {
  const defaultBase: string = normalizePwaBasePath(opts.defaultBasePath);
  const manifestCandidates: string[] = [
    join(opts.clientDir, 'manifest.webmanifest'),
    ...(opts.fallbackPublicDir ? [join(opts.fallbackPublicDir, 'manifest.webmanifest')] : []),
  ];
  const htmlPath: string = join(opts.clientDir, 'index.html');

  const readTemplate = (): { rawManifest: string; cdnIconBase: string } | null => {
    let rawManifest = '';
    for (const p of manifestCandidates) {
      if (existsSync(p)) {
        try {
          rawManifest = readFileSync(p, 'utf8');
          break;
        } catch {
          /* 继续尝试下一个候选项 */
        }
      }
    }
    if (!rawManifest) return null;
    let cdnIconBase = '';
    if (existsSync(htmlPath)) {
      try {
        cdnIconBase = extractCdnBaseFromHtml(readFileSync(htmlPath, 'utf8'));
      } catch {
        cdnIconBase = '';
      }
    }
    return { rawManifest, cdnIconBase };
  };

  return (req: Request, res: Response, next: NextFunction): void => {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      next();
      return;
    }
    const rawPath: string = req.path || req.url || '';
    const hit = matchManifestRequestPath(rawPath, defaultBase);
    if (!hit.matched) {
      next();
      return;
    }
    const tpl = readTemplate();
    if (!tpl) {
      next();
      return;
    }
    // 与托管平台 resolveBasename 规则对齐：有自定义域名且无租户域名时一律走根路径，避免网关补前缀导致 scope 失配
    const hasCustomHost: boolean = Boolean(req.headers['x-miaoda-custom-host']);
    const hasTenantHost: boolean = Boolean(req.headers['x-miaoda-tenant-host']);
    const effectiveBase: string = hasCustomHost && !hasTenantHost
      ? ''
      : (hit.pathBase || defaultBase);
    let body: string;
    try {
      body = buildManifestPayload(tpl.rawManifest, {
        basePath: effectiveBase,
        cdnIconBase: tpl.cdnIconBase,
      });
    } catch {
      next();
      return;
    }
    const buf: Buffer = Buffer.from(body, 'utf8');
    res.statusCode = 200;
    res.setHeader('Content-Type', MANIFEST_CONTENT_TYPE);
    res.setHeader('Cache-Control', MANIFEST_CACHE_CONTROL);
    res.setHeader('Vary', 'Host, X-Miaoda-Custom-Host, X-Miaoda-Tenant-Host');
    res.setHeader('Content-Length', String(buf.length));
    if (req.method === 'HEAD') {
      res.end();
    } else {
      res.end(buf);
    }
  };
}
