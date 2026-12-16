/**
 * `/api/*` 自动 gzip 压缩中间件（妙搭与 selfhost 共用，零新增外部依赖，仅用 Node 内置 node:zlib）。
 *
 * 规则：
 * - 响应体 UTF-8 字节数 >= 256B 且客户端 Accept-Encoding 接受 gzip（尊重 q=0 拒绝）时自动压缩；
 * - 正确追加并去重 Vary: Accept-Encoding，兼容弱 ETag（已有 W/"..." 原样保留，强 ETag 自动弱化为 W/"..."）；
 * - 显式跳过：text/event-stream 与其它流式 MIME、Range / If-Range 请求、/api/uploads、/openapi 下载链路、
 *   /api/__platform__ 平台内部转发、小响应（< 256B）、HEAD / 1xx / 204 / 304、图片/二进制 MIME、
 *   已有非 identity Content-Encoding、Cache-Control: no-transform、X-Accel-Buffering: no 与 Upgrade。
 */
import type { OutgoingHttpHeaders } from 'node:http';
import { createGzip, gzip, type Gzip } from 'node:zlib';
import type { NextFunction, Request, Response } from 'express';

export const API_GZIP_THRESHOLD = 256;

const STREAMING_TYPES = new Set([
  'text/event-stream',
  'application/x-ndjson',
  'application/ndjson',
  'application/jsonl',
  'application/json-seq',
  'application/stream+json',
]);

const COMPRESSIBLE_TYPES = new Set([
  'application/json',
  'application/javascript',
  'application/x-javascript',
  'application/ecmascript',
  'application/xml',
  'image/svg+xml',
]);

function headerText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return String(value);
  if (Array.isArray(value)) return value.map((item: unknown) => String(item)).join(', ');
  return '';
}

function normalizeBasePrefix(basePath?: string | null): string {
  if (typeof basePath !== 'string') return '';
  const trimmed: string = basePath.trim().replace(/\/+$/u, '');
  if (!trimmed || !trimmed.startsWith('/')) return '';
  return trimmed;
}

/** 解析 Accept-Encoding，遵循 q 权重与 gzip / x-gzip / * 优先级（显式 q=0 拒绝） */
export function acceptsGzip(header: unknown): boolean {
  const raw: string = headerText(header).trim();
  if (!raw) return false;
  let explicitQ: number | null = null;
  let starQ: number | null = null;
  for (const part of raw.split(',')) {
    const pieces: string[] = part.trim().split(';');
    const coding: string = (pieces[0] ?? '').trim().toLowerCase();
    if (!coding) continue;
    let q = 1;
    for (let i = 1; i < pieces.length; i += 1) {
      const m: RegExpMatchArray | null = pieces[i].trim().match(/^q\s*=\s*([0-9.]+)$/iu);
      if (m) {
        const parsed: number = Number(m[1]);
        q = Number.isFinite(parsed) ? parsed : 0;
      }
    }
    if (coding === 'gzip' || coding === 'x-gzip') {
      explicitQ = explicitQ === null ? q : Math.max(explicitQ, q);
    } else if (coding === '*') {
      starQ = starQ === null ? q : Math.max(starQ, q);
    }
  }
  if (explicitQ !== null) return explicitQ > 0;
  return starQ !== null && starQ > 0;
}

/** 判断 Content-Type 是否适合 gzip：放行 JSON/文本/XML/SVG，跳过 SSE/流式/图片/二进制 */
export function isCompressibleContentType(contentType: unknown): boolean {
  const raw: string = headerText(contentType).trim();
  if (!raw) return false;
  const mediaType: string = (raw.split(';')[0] ?? '').trim().toLowerCase();
  if (!mediaType || STREAMING_TYPES.has(mediaType)) return false;
  if (mediaType.startsWith('text/')) return true;
  if (COMPRESSIBLE_TYPES.has(mediaType)) return true;
  return mediaType.startsWith('application/') && (mediaType.endsWith('+json') || mediaType.endsWith('+xml'));
}

export function hasNoTransform(cacheControl: unknown): boolean {
  const raw: string = headerText(cacheControl);
  if (!raw) return false;
  return raw.split(',').some((part: string) => part.trim().toLowerCase() === 'no-transform');
}

export function hasNonIdentityEncoding(contentEncoding: unknown): boolean {
  const raw: string = headerText(contentEncoding).trim();
  if (!raw) return false;
  return raw.split(',').some((part: string) => {
    const token: string = part.trim().toLowerCase();
    return token !== '' && token !== 'identity';
  });
}

/** 按 RFC 9110 将强 ETag 弱化为 W/"..."；已有弱 ETag 原样返回 */
export function weakenEtag(etag: unknown): string | null {
  const raw: string = headerText(etag).trim();
  if (!raw) return null;
  if (raw.startsWith('W/')) return raw;
  return `W/${raw}`;
}

/** 大小写无关追加 Vary 字段并去重 */
export function appendVary(res: Response, token: string): void {
  const existing: string = headerText(res.getHeader('Vary')).trim();
  if (!existing) {
    res.setHeader('Vary', token);
    return;
  }
  const tokens: string[] = existing.split(',').map((item: string) => item.trim()).filter(Boolean);
  const lower: string = token.toLowerCase();
  if (tokens.some((item: string) => item === '*' || item.toLowerCase() === lower)) return;
  res.setHeader('Vary', [...tokens, token].join(', '));
}

function toBuffer(chunk: unknown, encoding?: BufferEncoding): Buffer {
  if (chunk === null || chunk === undefined) return Buffer.alloc(0);
  if (Buffer.isBuffer(chunk)) return chunk;
  if (chunk instanceof Uint8Array) return Buffer.from(chunk.buffer, chunk.byteOffset, chunk.byteLength);
  if (typeof chunk === 'string') return Buffer.from(chunk, encoding ?? 'utf8');
  return Buffer.from(String(chunk), encoding ?? 'utf8');
}

function parseContentLength(value: unknown): number {
  const raw: string = headerText(value).trim();
  if (!raw || !/^\d+$/u.test(raw)) return -1;
  return Number(raw);
}

function applyHeadersToRes(res: Response, headers: OutgoingHttpHeaders | readonly string[]): void {
  if (Array.isArray(headers)) {
    const multi = new Map<string, { name: string; values: string[] }>();
    for (let i = 0; i + 1 < headers.length; i += 2) {
      const name: string = String(headers[i]);
      const val: string = String(headers[i + 1]);
      const key: string = name.toLowerCase();
      const prev = multi.get(key);
      if (prev) {
        prev.values.push(val);
      } else {
        multi.set(key, { name, values: [val] });
      }
    }
    for (const { name, values } of multi.values()) {
      res.setHeader(name, values.length === 1 ? values[0] : values);
    }
    return;
  }
  for (const [key, value] of Object.entries(headers as OutgoingHttpHeaders)) {
    if (value !== undefined) res.setHeader(key, value);
  }
}

function requestPath(req: Request): string {
  const raw: string = typeof req.originalUrl === 'string' && req.originalUrl
    ? req.originalUrl
    : typeof req.baseUrl === 'string' && req.baseUrl
      ? `${req.baseUrl}${typeof req.url === 'string' ? req.url : ''}`
      : typeof req.url === 'string'
        ? req.url
        : '';
  const q: number = raw.indexOf('?');
  return q >= 0 ? raw.slice(0, q) : raw;
}

const OPENAPI_BINARY_RE = /^\/openapi\/(?:selfhost\/backup(?:\/|$)|(?:node\/[^/]+\/)?sync\/(?:upload|image)(?:\/|$))/u;

function matchBypassNormalized(rel: string): boolean {
  return (
    rel === '/api/__platform__' ||
    rel.startsWith('/api/__platform__/') ||
    rel === '/api/uploads' ||
    rel.startsWith('/api/uploads/') ||
    OPENAPI_BINARY_RE.test(rel)
  );
}

/** 跳过平台内部转发、/api/uploads 上传链路与 /openapi 下载/同步链路 */
export function isBypassPath(path: string, basePath?: string | null): boolean {
  const clean: string = path.split('?')[0] || '';
  if (matchBypassNormalized(clean)) return true;
  const prefix: string = normalizeBasePrefix(basePath);
  if (prefix && (clean === prefix || clean.startsWith(`${prefix}/`))) {
    const stripped: string = clean.slice(prefix.length) || '/';
    if (matchBypassNormalized(stripped)) return true;
  }
  return false;
}

const wrappedResponses = new WeakSet<Response>();

type GzipState = 'pending' | 'buffering' | 'streaming' | 'passthrough';

export function createApiGzipMiddleware(
  threshold: number = API_GZIP_THRESHOLD,
  basePath?: string | null,
): (req: Request, res: Response, next: NextFunction) => void {
  const prefix: string = normalizeBasePrefix(basePath);
  return function apiGzip(req: Request, res: Response, next: NextFunction): void {
    const reqPath: string = requestPath(req);
    const mountRel: string = typeof req.path === 'string' ? req.path : '';
    const mountBypass: boolean =
      typeof req.baseUrl === 'string' &&
      req.baseUrl.endsWith('/api') &&
      (mountRel === '/uploads' ||
        mountRel.startsWith('/uploads/') ||
        mountRel === '/__platform__' ||
        mountRel.startsWith('/__platform__/'));

    if (
      wrappedResponses.has(res) ||
      mountBypass ||
      isBypassPath(reqPath, prefix) ||
      req.method === 'HEAD' ||
      req.headers.upgrade !== undefined ||
      req.headers.range !== undefined ||
      req.headers['if-range'] !== undefined
    ) {
      next();
      return;
    }
    wrappedResponses.add(res);

    const clientWantsGzip: boolean = acceptsGzip(req.headers['accept-encoding']);
    const origWriteHead = res.writeHead.bind(res);
    const origWrite = res.write.bind(res);
    const origEnd = res.end.bind(res);
    const origFlushHeaders = typeof res.flushHeaders === 'function' ? res.flushHeaders.bind(res) : null;

    let state: GzipState = 'pending';
    let buffered: Buffer[] = [];
    let bufferedBytes = 0;
    let gzipStream: Gzip | null = null;
    let pendingEndCb: (() => void) | undefined;
    let headRestored = false;
    let ended = false;
    let downstreamPaused = false;
    let upstreamBackpressured = false;
    let emittingDrain = false;

    const restoreWriteHead = (): void => {
      if (headRestored) return;
      headRestored = true;
      res.writeHead = origWriteHead;
    };

    const onResDrain = (): void => {
      if (emittingDrain) return;
      if (downstreamPaused && gzipStream && !gzipStream.destroyed) {
        downstreamPaused = false;
        gzipStream.resume();
      }
    };

    const detachDrain = (): void => {
      if (typeof res.off === 'function') res.off('drain', onResDrain);
      else if (typeof res.removeListener === 'function') res.removeListener('drain', onResDrain);
    };

    const decideEligibility = (): 'compress' | 'skip' => {
      const status: number = res.statusCode || 200;
      if (status === 304) {
        appendVary(res, 'Accept-Encoding');
        return 'skip';
      }
      if (status < 200 || status === 204) return 'skip';
      if (hasNonIdentityEncoding(res.getHeader('Content-Encoding')) || hasNoTransform(res.getHeader('Cache-Control'))) {
        return 'skip';
      }
      if (!isCompressibleContentType(res.getHeader('Content-Type'))) return 'skip';
      appendVary(res, 'Accept-Encoding');
      if (!clientWantsGzip) return 'skip';
      if (headerText(res.getHeader('X-Accel-Buffering')).trim().toLowerCase() === 'no') return 'skip';
      return 'compress';
    };

    const weakenHeaderEtag = (): void => {
      const weak: string | null = weakenEtag(res.getHeader('ETag'));
      if (weak !== null) res.setHeader('ETag', weak);
    };

    const flushBufferedPassthrough = (): void => {
      state = 'passthrough';
      restoreWriteHead();
      if (buffered.length === 0) return;
      const chunks: Buffer[] = buffered;
      buffered = [];
      bufferedBytes = 0;
      for (const piece of chunks) {
        if (piece.length > 0 && !res.destroyed) origWrite(piece);
      }
    };

    const startStreamGzip = (): boolean => {
      res.removeHeader('Content-Length');
      weakenHeaderEtag();
      res.setHeader('Content-Encoding', 'gzip');
      restoreWriteHead();
      const stream: Gzip = createGzip();
      gzipStream = stream;
      state = 'streaming';
      res.on('drain', onResDrain);
      stream.on('data', (chunk: Buffer) => {
        if (res.destroyed) return;
        const ok: boolean = origWrite(chunk);
        if (!ok && !downstreamPaused) {
          downstreamPaused = true;
          stream.pause();
        }
      });
      stream.on('drain', () => {
        if (!upstreamBackpressured || res.destroyed || res.writableEnded) return;
        upstreamBackpressured = false;
        emittingDrain = true;
        try {
          res.emit('drain');
        } finally {
          emittingDrain = false;
        }
      });
      stream.on('end', () => {
        detachDrain();
        if (!res.destroyed && !res.writableEnded) origEnd(pendingEndCb);
      });
      stream.on('error', () => {
        detachDrain();
        if (!res.destroyed && !res.writableEnded) origEnd();
      });
      res.once('close', () => {
        detachDrain();
        if (gzipStream && !gzipStream.destroyed) gzipStream.destroy();
      });
      let ok = true;
      if (buffered.length > 0) {
        const chunks: Buffer[] = buffered;
        buffered = [];
        bufferedBytes = 0;
        for (const piece of chunks) {
          if (piece.length > 0 && !stream.write(piece)) ok = false;
        }
      }
      if (!ok) upstreamBackpressured = true;
      return ok;
    };

    const sendSingleGzip = (body: Buffer, cb?: () => void): void => {
      state = 'passthrough';
      gzip(body, (err: Error | null, compressed: Buffer) => {
        if (res.destroyed || res.writableEnded) return;
        restoreWriteHead();
        if (err || !compressed) {
          origEnd(body, cb);
          return;
        }
        weakenHeaderEtag();
        res.setHeader('Content-Encoding', 'gzip');
        res.setHeader('Content-Length', String(compressed.length));
        origEnd(compressed, cb);
      });
    };

    res.writeHead = function patchedWriteHead(
      statusCode: number,
      statusMessageOrHeaders?: string | OutgoingHttpHeaders | readonly string[],
      maybeHeaders?: OutgoingHttpHeaders | readonly string[],
    ): Response {
      res.statusCode = statusCode;
      let headers: OutgoingHttpHeaders | readonly string[] | undefined;
      if (typeof statusMessageOrHeaders === 'string') {
        res.statusMessage = statusMessageOrHeaders;
        headers = maybeHeaders;
      } else {
        headers = statusMessageOrHeaders;
      }
      if (headers) applyHeadersToRes(res, headers);
      if (statusCode >= 100 && statusCode < 200) {
        if (statusCode === 101) {
          state = 'passthrough';
          restoreWriteHead();
        }
        return origWriteHead(statusCode, res.statusMessage);
      }
      return res;
    } as typeof res.writeHead;

    if (origFlushHeaders) {
      res.flushHeaders = function patchedFlushHeaders(): void {
        if (state === 'pending') {
          decideEligibility();
          state = 'passthrough';
          restoreWriteHead();
        } else if (state === 'buffering') {
          flushBufferedPassthrough();
        }
        origFlushHeaders();
      };
    }

    res.write = function patchedWrite(
      chunk: unknown,
      encodingOrCb?: BufferEncoding | ((error: Error | null | undefined) => void),
      maybeCb?: (error: Error | null | undefined) => void,
    ): boolean {
      const encoding: BufferEncoding | undefined = typeof encodingOrCb === 'string' ? encodingOrCb : undefined;
      const cb = typeof encodingOrCb === 'function' ? encodingOrCb : maybeCb;

      if (state === 'passthrough') {
        restoreWriteHead();
        return encoding ? origWrite(chunk, encoding, cb) : origWrite(chunk, cb);
      }
      if (state === 'streaming' && gzipStream) {
        const ok: boolean = gzipStream.write(toBuffer(chunk, encoding), cb);
        if (!ok) upstreamBackpressured = true;
        return ok;
      }
      if (state === 'pending') {
        if (decideEligibility() === 'skip') {
          state = 'passthrough';
          restoreWriteHead();
          return encoding ? origWrite(chunk, encoding, cb) : origWrite(chunk, cb);
        }
        const knownLen: number = parseContentLength(res.getHeader('Content-Length'));
        if (knownLen >= 0 && knownLen < threshold) {
          state = 'passthrough';
          restoreWriteHead();
          return encoding ? origWrite(chunk, encoding, cb) : origWrite(chunk, cb);
        }
        if (knownLen >= threshold) {
          startStreamGzip();
          if (!gzipStream) return true;
          const ok: boolean = gzipStream.write(toBuffer(chunk, encoding), cb);
          if (!ok) upstreamBackpressured = true;
          return ok;
        }
        state = 'buffering';
      }

      const buf: Buffer = toBuffer(chunk, encoding);
      if (buf.length > 0) {
        buffered.push(buf);
        bufferedBytes += buf.length;
      }
      if (bufferedBytes >= threshold) {
        const ok: boolean = startStreamGzip();
        if (cb) process.nextTick(cb, null);
        return ok;
      }
      if (cb) process.nextTick(cb, null);
      return true;
    } as typeof res.write;

    res.end = function patchedEnd(
      chunkOrCb?: unknown,
      encodingOrCb?: BufferEncoding | (() => void),
      maybeCb?: () => void,
    ): Response {
      let chunk: unknown;
      let encoding: BufferEncoding | undefined;
      let cb: (() => void) | undefined;

      if (typeof chunkOrCb === 'function') {
        cb = chunkOrCb as () => void;
      } else {
        chunk = chunkOrCb;
        if (typeof encodingOrCb === 'function') {
          cb = encodingOrCb;
        } else {
          encoding = encodingOrCb;
          cb = maybeCb;
        }
      }

      if (ended) {
        if (cb) process.nextTick(cb);
        return res;
      }
      ended = true;

      if (state === 'passthrough') {
        restoreWriteHead();
        if (chunk === undefined) return origEnd(cb);
        return encoding ? origEnd(chunk, encoding, cb) : origEnd(chunk, cb);
      }
      if (state === 'streaming' && gzipStream) {
        pendingEndCb = cb;
        const tail: Buffer = toBuffer(chunk, encoding);
        if (tail.length > 0) gzipStream.write(tail);
        gzipStream.end();
        return res;
      }
      if (state === 'buffering') {
        const tail: Buffer = toBuffer(chunk, encoding);
        if (tail.length > 0) buffered.push(tail);
        const full: Buffer = Buffer.concat(buffered);
        buffered = [];
        bufferedBytes = 0;
        if (full.length < threshold) {
          state = 'passthrough';
          restoreWriteHead();
          return origEnd(full, cb);
        }
        sendSingleGzip(full, cb);
        return res;
      }

      // state === 'pending'：单次 res.end 热路径（Express res.json / NestJS JSON 返回）
      if (decideEligibility() === 'skip') {
        state = 'passthrough';
        restoreWriteHead();
        if (chunk === undefined) return origEnd(cb);
        return encoding ? origEnd(chunk, encoding, cb) : origEnd(chunk, cb);
      }
      const body: Buffer = toBuffer(chunk, encoding);
      if (body.length < threshold) {
        state = 'passthrough';
        restoreWriteHead();
        return origEnd(body, cb);
      }
      sendSingleGzip(body, cb);
      return res;
    } as typeof res.end;

    next();
  };
}

export const apiGzipMiddleware = createApiGzipMiddleware();
