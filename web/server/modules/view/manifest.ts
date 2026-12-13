import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { NextFunction, Request, Response } from 'express';

export const MANIFEST_CONTENT_TYPE = 'application/manifest+json; charset=utf-8';

/**
 * 归一化视图模板中静态资源前缀：
 * - 自定义域名或根路径部署（"/" 或空）返回 ""，避免拼出 "//manifest.webmanifest"
 * - 妙搭子路径部署（"/app/<appId>"）去掉末尾斜杠，便于拼 "{{publicBase}}/manifest.webmanifest"
 */
export function normalizePublicBase(basename?: string | null): string {
  if (typeof basename !== 'string') return '';
  const trimmed = basename.trim().replace(/\/+$/, '');
  if (!trimmed || !trimmed.startsWith('/')) return '';
  return trimmed;
}

/** 判断请求去除 basePath 后是否指向根目录 manifest.webmanifest */
export function isManifestRequest(pathname: string, basePath?: string | null): boolean {
  const prefix = normalizePublicBase(basePath);
  let rel = pathname;
  if (prefix && (rel === prefix || rel.startsWith(`${prefix}/`))) {
    rel = rel.slice(prefix.length);
  }
  return rel.replace(/^\/+/, '') === 'manifest.webmanifest';
}

/**
 * 为 manifest.webmanifest 返回标准 MIME 类型（application/manifest+json）。
 * 妙搭内置 publicAssetsMiddleware 未收录 .webmanifest，会回退为 application/octet-stream。
 */
export function createManifestMiddleware(clientDir: string, basePath?: string | null) {
  const manifestPath = join(clientDir, 'manifest.webmanifest');
  return function manifestMiddleware(req: Request, res: Response, next: NextFunction): void {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      next();
      return;
    }
    if (!isManifestRequest(req.path, basePath)) {
      next();
      return;
    }
    if (!existsSync(manifestPath)) {
      next();
      return;
    }
    const body = readFileSync(manifestPath);
    res.setHeader('Content-Type', MANIFEST_CONTENT_TYPE);
    res.setHeader('Content-Length', body.length);
    res.setHeader('Cache-Control', 'public, max-age=0, must-revalidate');
    if (req.method === 'HEAD') {
      res.end();
      return;
    }
    res.send(body);
  };
}
