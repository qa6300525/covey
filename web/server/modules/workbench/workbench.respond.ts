/**
 * 大响应自己写出去（T1082，K1–K3 的配套）。纯函数，不带 Nest 装饰器，单测直接导入（scripts/perf-server.test.mjs）。
 *
 * 为什么：控制器 return 一个对象时，平台包的日志拦截器（@lark-apaas 的 nestjs-logger，默认 trace 级）先把整个返回值
 * JSON.stringify 一遍记日志，Nest 再 res.json 序列化一遍；快照、大厅、统计、报告这些几百 KB 到几 MB 的响应在 0.5 核上要多花几十毫秒，
 * 还多一份同样大的瞬时内存。这里只序列化一次成 Buffer，直接 res.end（和 /api/images 同一个办法），处理函数返回 undefined，
 * 拦截器就没有东西可序列化。
 *
 * - Server-Timing：gate（这个请求的库查询在闸门里排队的墙钟时间）、db（在库里跑的墙钟时间）、app（处理函数从头到尾），
 *   浏览器的 performance 条目里能读到；多条并行查询重叠的部分只算一次（workbench.guard.ts 的 ReqCost）。
 * - ETag（opts.etag）：内容不带“此刻”的接口（大厅、专项报告、用量明细、主目录文件）给弱 ETag，带 If-None-Match 且没变时回 304、
 *   不带正文。浏览器自己的缓存会带 If-None-Match，页面代码看到的仍是 200 和完整的数据（Express 默认给 res.json 加的 ETag 也是这样用的）。
 * - 返回 null / undefined：和 Nest 一样回 200、空正文（旧页面认的就是这个）。
 */
import { createHash } from 'crypto';
import type { Request, Response } from 'express';
import { currentCost, type ReqCost } from './workbench.guard';

export interface SendOptions {
  /** 处理开始的时刻（process.hrtime.bigint()），算 app;dur */
  t0?: bigint;
  /** 给弱 ETag，If-None-Match 对上了回 304 */
  etag?: boolean;
  /** HTTP 状态码（默认 200，POST 接口可传 201） */
  status?: number;
}

const ms = (n: number): string => (Number.isFinite(n) && n > 0 ? n : 0).toFixed(1);

/** Server-Timing 的值：gate、db（有这个请求的耗时记录时）和 app */
export function serverTiming(t0: bigint | undefined, cost: ReqCost | undefined = currentCost(), now: bigint = process.hrtime.bigint()): string {
  const parts: string[] = [];
  if (cost) {
    parts.push(`gate;dur=${ms(cost.gateMs)}`, `db;dur=${ms(cost.dbMs)};desc="${cost.queries}q"`);
  }
  if (t0 !== undefined) parts.push(`app;dur=${ms(Number(now - t0) / 1e6)}`);
  return parts.join(', ');
}

/** 弱 ETag：长度 + 内容的 sha1 前 27 位（base64url） */
export function weakEtag(buf: Buffer): string {
  return `W/"${buf.length.toString(16)}-${createHash('sha1').update(buf).digest('base64url').slice(0, 27)}"`;
}

/** If-None-Match 里有没有这个 ETag（弱比较：W/ 前缀不论；* 算有） */
export function etagMatches(header: unknown, tag: string): boolean {
  if (typeof header !== 'string' || !header) return false;
  const bare = (t: string): string => t.trim().replace(/^W\//u, '');
  const want: string = bare(tag);
  return header.split(',').some((t: string) => t.trim() === '*' || bare(t) === want);
}

/** 序列化一次、res.end 写出。返回写出的字节数（304 是 0） */
export function sendJson(req: Request, res: Response, payload: unknown, opts: SendOptions = {}): number {
  const body: Buffer | null = payload === null || payload === undefined ? null : Buffer.from(JSON.stringify(payload), 'utf8');
  const timing: string = serverTiming(opts.t0);
  if (timing) res.setHeader('Server-Timing', timing);
  if (body === null) {
    res.statusCode = 200;
    res.setHeader('Content-Length', '0');
    res.end();
    return 0;
  }
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  if (opts.etag) {
    const tag: string = weakEtag(body);
    res.setHeader('ETag', tag);
    res.setHeader('Cache-Control', 'private, no-cache');
    if (etagMatches(req.headers['if-none-match'], tag)) {
      res.statusCode = 304;
      res.removeHeader('Content-Type');
      res.end();
      return 0;
    }
  }
  res.statusCode = opts.status ?? 200;
  res.setHeader('Content-Length', String(body.length));
  res.end(body);
  return body.length;
}

/** 控制器用：跑 fn，把结果 sendJson 出去；出错照常抛给 Nest 的异常过滤器（还没写响应头） */
export async function respond<T>(req: Request, res: Response, fn: () => Promise<T>, opts: Omit<SendOptions, 't0'> = {}): Promise<void> {
  const t0: bigint = process.hrtime.bigint();
  const payload: T = await fn();
  sendJson(req, res, payload, { ...opts, t0 });
}

/**
 * 大请求体用完就丢（T1082）：平台日志拦截器在处理函数返回后把 req.body 整个 JSON.stringify 进日志（不看 LOG_REQUEST_BODY），
 * Covey 一批推送、一张图、附件的一段动辄几 MB。处理函数取到 body 以后调它，拦截器看到的就是空的。
 */
export function forgetBody(req: Request): void {
  (req as { body?: unknown }).body = undefined;
}

/** passthrough 的接口（Nest 自己写响应）也带 Server-Timing */
export async function timed<T>(res: Response, fn: () => Promise<T>): Promise<T> {
  const t0: bigint = process.hrtime.bigint();
  try {
    return await fn();
  } finally {
    if (!res.headersSent) res.setHeader('Server-Timing', serverTiming(t0));
  }
}
