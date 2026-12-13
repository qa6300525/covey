import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { NextFunction, Request, Response } from 'express';

export const MANIFEST_CONTENT_TYPE = 'application/manifest+json; charset=utf-8';
export const MANIFEST_CACHE_CONTROL = 'public, max-age=0, must-revalidate';

const SAFE_SEGMENT_RE = /^[A-Za-z0-9._-]+$/u;

interface ManifestIcon {
  src?: unknown;
  sizes?: unknown;
  type?: unknown;
  purpose?: unknown;
  [k: string]: unknown;
}

/**
 * 归一化视图模板中静态资源前缀：
 * - 自定义域名或根路径部署（"/" 或空）返回 ""，避免拼出 "//manifest.webmanifest"
 * - 妙搭子路径部署（"/app/<appId>"）去掉末尾斜杠，便于拼 "{{publicBase}}/manifest.webmanifest"
 * - 拒绝含 ".." / "." 或非法字符的越界路径段
 */
export function normalizePublicBase(basename?: string | null): string {
  if (typeof basename !== 'string') return '';
  const trimmed: string = basename.trim().replace(/\/+$/u, '');
  if (!trimmed || !trimmed.startsWith('/')) return '';
  const segments: string[] = trimmed.split('/').filter(Boolean);
  if (!segments.length) return '';
  for (const seg of segments) {
    if (seg === '.' || seg === '..' || !SAFE_SEGMENT_RE.test(seg)) return '';
  }
  return `/${segments.join('/')}`;
}

/**
 * 判断请求是否指向合法 manifest.webmanifest，并提取命中的子路径前缀：
 * 放行 /manifest.webmanifest、配置的 <basePath>/manifest.webmanifest 与标准妙搭子路径 /app/<id>/manifest.webmanifest，
 * 拒绝深路由误命中（如 /app/<id>/projects/manifest.webmanifest）与越界段。
 */
export function matchManifestRequestPath(
  pathname: string,
  basePath?: string | null,
): { matched: boolean; pathBase: string } {
  const clean: string = String(pathname || '').split('?')[0];
  if (clean === '/manifest.webmanifest') return { matched: true, pathBase: '' };
  if (!clean.endsWith('/manifest.webmanifest')) return { matched: false, pathBase: '' };
  const rawPrefix: string = clean.slice(0, -'/manifest.webmanifest'.length);
  const norm: string = normalizePublicBase(rawPrefix);
  if (!norm) return { matched: false, pathBase: '' };
  const prefix: string = normalizePublicBase(basePath);
  if (prefix && norm === prefix) return { matched: true, pathBase: norm };
  const segs: string[] = norm.split('/').filter(Boolean);
  if (segs.length === 2 && segs[0] === 'app') {
    return { matched: true, pathBase: norm };
  }
  return { matched: false, pathBase: '' };
}

/** 判断请求去除 basePath 后是否指向合法 manifest.webmanifest */
export function isManifestRequest(pathname: string, basePath?: string | null): boolean {
  return matchManifestRequestPath(pathname, basePath).matched;
}

/** 从构建后的 index.html 提取公开 CDN 图标前缀（若 apple-touch-icon 或 icon 指向 https://...，返回末尾带 / 的前缀） */
export function extractCdnBaseFromHtml(html: string): string {
  if (!html) return '';
  const patterns: RegExp[] = [
    /<link\b[^>]*\brel=(?:"apple-touch-icon"|'apple-touch-icon')[^>]*>/iu,
    /<link\b[^>]*\brel=(?:"icon"|'icon')[^>]*>/iu,
  ];
  for (const re of patterns) {
    const m: RegExpMatchArray | null = re.exec(html);
    if (!m) continue;
    const hrefMatch: RegExpMatchArray | null = /\bhref=(?:"([^"]+)"|'([^']+)')/iu.exec(m[0]);
    const href: string = (hrefMatch?.[1] ?? hrefMatch?.[2] ?? '').trim();
    if (!/^https?:\/\//iu.test(href)) continue;
    const idx: number = href.lastIndexOf('/');
    if (idx >= 0) return href.slice(0, idx + 1);
  }
  return '';
}

/**
 * 双环境 PWA Manifest 适配：
 * - 妙搭环境构建产物把图标托管到公开 CDN 时，将相对 icons[].src 重写为 CDN 绝对地址，防系统 PWA 安装器无 Cookie 拉图标撞 SSO 302 变白方块；
 * - 自托管或本地环境保留相对图标路径；
 * - 严保 T287 launch_handler 与尾斜杠作用域；仅在自定义域名无租户前缀（forceRootScope）时覆写根路径 "/"。
 */
export function buildManifestPayload(
  rawManifestJson: string,
  opts: { cdnIconBase?: string; forceRootScope?: boolean } = {},
): string {
  const parsed = JSON.parse(rawManifestJson) as Record<string, unknown>;
  const cdnBase: string = opts.cdnIconBase && /^https?:\/\//iu.test(opts.cdnIconBase)
    ? (opts.cdnIconBase.endsWith('/') ? opts.cdnIconBase : `${opts.cdnIconBase}/`)
    : '';

  const icons: unknown = Array.isArray(parsed.icons)
    ? (parsed.icons as ManifestIcon[]).map((icon) => {
      const rawSrc: string = typeof icon?.src === 'string' ? icon.src.trim() : '';
      if (!rawSrc || /^https?:\/\//iu.test(rawSrc)) return icon;
      if (!cdnBase) return icon;
      const cleanRel: string = rawSrc.replace(/^\.\//u, '').replace(/^\/+/u, '');
      return { ...icon, src: `${cdnBase}${cleanRel}` };
    })
    : parsed.icons;

  const out: Record<string, unknown> = {
    ...parsed,
    ...(icons !== undefined ? { icons } : {}),
  };

  if (opts.forceRootScope) {
    out.id = '/';
    out.start_url = '/';
    out.scope = '/';
  }

  return JSON.stringify(out, null, 2);
}

/** 判断请求是否属于自定义域名（无租户前缀）模式 */
export function isCustomHostRequest(headers?: Request['headers']): boolean {
  if (!headers) return false;
  return Boolean(headers['x-miaoda-custom-host']) && !headers['x-miaoda-tenant-host'];
}

/**
 * 为 manifest.webmanifest 返回标准 MIME 类型（application/manifest+json）并完成双环境 CDN 图标与自定义域名适配。
 * 妙搭内置 publicAssetsMiddleware 未收录 .webmanifest，会回退为 application/octet-stream。
 */
export function createManifestMiddleware(clientDir: string, basePath?: string | null) {
  const manifestPath: string = join(clientDir, 'manifest.webmanifest');
  const htmlPath: string = join(clientDir, 'index.html');
  return function manifestMiddleware(req: Request, res: Response, next: NextFunction): void {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      next();
      return;
    }
    const rawPath: string = req.path || req.url || '';
    if (!isManifestRequest(rawPath, basePath)) {
      next();
      return;
    }
    if (!existsSync(manifestPath)) {
      next();
      return;
    }
    const rawManifest: string = readFileSync(manifestPath, 'utf8');
    let cdnIconBase = '';
    if (existsSync(htmlPath)) {
      try {
        cdnIconBase = extractCdnBaseFromHtml(readFileSync(htmlPath, 'utf8'));
      } catch {
        cdnIconBase = '';
      }
    }
    const forceRootScope: boolean = isCustomHostRequest(req.headers);
    let bodyBuf: Buffer;
    if (!cdnIconBase && !forceRootScope) {
      bodyBuf = Buffer.from(rawManifest, 'utf8');
    } else {
      try {
        const rendered: string = buildManifestPayload(rawManifest, { cdnIconBase, forceRootScope });
        bodyBuf = Buffer.from(rendered, 'utf8');
      } catch {
        bodyBuf = Buffer.from(rawManifest, 'utf8');
      }
    }
    res.setHeader('Content-Type', MANIFEST_CONTENT_TYPE);
    res.setHeader('Content-Length', bodyBuf.length);
    res.setHeader('Cache-Control', MANIFEST_CACHE_CONTROL);
    res.setHeader('Vary', 'Host, X-Miaoda-Custom-Host, X-Miaoda-Tenant-Host');
    if (req.method === 'HEAD') {
      res.end();
      return;
    }
    res.send(bodyBuf);
  };
}
