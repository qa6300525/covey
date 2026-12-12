import { Injectable, Inject, BadRequestException, Logger, ServiceUnavailableException } from '@nestjs/common';
import type { Executes } from './workbench.guard';
import { sql } from 'drizzle-orm';
import type {
  ImageBatchUploadRequest,
  ImageBatchUploadResponse,
  ImageHaveRequest,
  ImageHaveResponse,
  ImageUploadRequest,
} from '@shared/api.interface';
import { arr, asRows, num, str } from './workbench.util';
import { BlobPlace, imagePath, missingColumn } from './workbench.blobs';
import { INLINE_THUMB_MAX_BYTES, type ThumbIn, keepThumbInDb, storeBlob, sweepExpired, writePath, writeThumbBytea, writeThumbs } from './workbench.images.write';
import { memory } from './workbench.guard';
import { imageBytes } from './workbench.limits';
import { IMAGE_BLOBS, WB_DB } from './workbench.tokens';
import { THUMB_CACHE_MAX_BYTES, ThumbLruCache, type StoredImage, type ThumbCacheStats } from './workbench.thumb-cache';
import { ThumbLookup, type ThumbRow } from './workbench.images.read';
import { canHold, waitFor, wake } from './workbench.wake';

export { THUMB_CACHE_MAX_BYTES, ThumbLruCache, type StoredImage } from './workbench.thumb-cache';

/** 一轮的图片（Covey 数据约定 v19，T582）：Covey 经 /openapi 传上来，页面只经 /api/images/:id 取（要登录、只有用户）。
 *  不发签名直链给页面、不放公开存储；过期（消息之后 90 天）的每小时清一次。
 *  v44（T876）：字节放妙搭文件存储，images 表只存路径（thumb_path、full_path）和元数据；文件存储用不了、库还没有路径列时照旧放 bytea。
 *  老的 bytea 行照常读；有路径也有 bytea 的（回迁复制过、还没清）原图先读文件存储，取不到再读 bytea。
 *  不超过 32 KiB 的缩略图（头像这类小图）直接存 bytea、不进文件存储，缩略图有 bytea 就先读 bytea（workbench.images.write.ts）。 */
const ID = /^[0-9a-f]{16,64}$/u;
const MIMES: readonly string[] = ['image/webp', 'image/png', 'image/jpeg', 'image/gif'];
/** 一份图片的字节上限：请求体上限推出来（workbench.limits.ts），1 MiB 的旧上限下是 760 KB */
export const MAX_IMAGE_BYTES = imageBytes();
/** 批量上传缩略图上限：单次最多 20 张、总解码字节不超过 1 MiB */
export const BATCH_IMAGE_MAX = 20;
export const BATCH_IMAGE_TOTAL_BYTES = 1024 * 1024;
const IMAGE_FULL_STEP_MS = 200;
const HAVE_MAX = 200;
const SWEEP_MS = 3600 * 1000;
/** 回迁一次最多搬几行（每行两份） */
export const BACKFILL_MAX = 50;

interface ImageRow {
  mime: string;
  path: string | null;
  data: string | null;
  expired: boolean | null;
  has_full?: boolean | null;
  exp_sec?: number | null;
}

/** 取一份的结果：字节；'expired' 过了消息之后 90 天（控制器回 410）；null 网页上没有这张图（404）。
 *  文件存储这会儿取不到时 get 抛 ServiceUnavailableException（503），页面过一会儿再取，不说成过期或没有 */
export type ImageGot = StoredImage | 'expired' | null;

@Injectable()
export class WorkbenchImagesService {
  private swept = 0;
  private readonly thumbCache = new ThumbLruCache(THUMB_CACHE_MAX_BYTES);
  /** 没命中缓存的缩略图合批查库（workbench.images.read.ts） */
  private readonly thumbRows = new ThumbLookup((ids: string[]) => this.thumbRowsOf(ids));
  /** 正在取的缩略图：同一张同时来的几个请求共用一次查库（和回源文件存储） */
  private readonly thumbGets = new Map<string, Promise<ImageGot>>();
  private readonly log = new Logger('WorkbenchImages');

  constructor(
    @Inject(WB_DB) private readonly db: Executes,
    @Inject(IMAGE_BLOBS) private readonly blobs: BlobPlace,
  ) {}

  thumbCacheStats(): ThumbCacheStats {
    return this.thumbCache.stats();
  }

  /** Covey 传一份（thumb 或 full）；同一个 id 再传就覆盖那一份 */
  async upload(body: ImageUploadRequest): Promise<{ ok: true }> {
    const id: string = str(body?.id);
    const v: string = str(body?.v);
    const mime: string = str(body?.mime);
    if (!ID.test(id)) throw new BadRequestException('id 要是 16–64 位十六进制');
    if (v !== 'thumb' && v !== 'full') throw new BadRequestException('v 只能是 thumb 或 full');
    if (!MIMES.includes(mime)) throw new BadRequestException('只收 webp、png、jpeg、gif');
    if (memory.pressure() !== 'ok') throw new ServiceUnavailableException('服务端内存紧张，稍后再传');
    const data: Buffer = Buffer.from(str(body?.data), 'base64');
    if (!data.length) throw new BadRequestException('data 为空');
    if (data.length > MAX_IMAGE_BYTES) throw new BadRequestException('图片太大');
    const w: number = Math.max(0, Math.floor(num(body?.w)));
    const h: number = Math.max(0, Math.floor(num(body?.h)));
    const expires: number = num(body?.expires_at);
    if (!expires) throw new BadRequestException('要有 expires_at（秒）');
    const at: string = new Date(expires * 1000).toISOString();
    const it: ThumbIn = { id, mime, w, h, data, at, expiresAtMs: expires * 1000 };
    if (v === 'thumb' && data.length <= INLINE_THUMB_MAX_BYTES) {
      await writeThumbBytea(this.db, [it]);
      this.thumbCache.set(id, mime, data, it.expiresAtMs);
      await this.sweep();
      return { ok: true };
    }
    const path: string | null = await storeBlob(this.blobs, id, v, mime, data);
    if (path !== null && (await writePath(this.db, this.blobs, it, v, path))) {
      if (v === 'thumb') this.thumbCache.set(id, mime, data, it.expiresAtMs);
      else wake('image_full');
      await this.sweep();
      return { ok: true };
    }
    if (v === 'thumb') {
      await writeThumbBytea(this.db, [it]);
      this.thumbCache.set(id, mime, data, it.expiresAtMs);
    } else {
      // 现网的库连接把 Buffer 参数当文字传（bytea 列报 42804），所以按 base64 文字传、在库里 decode
      const b64: string = data.toString('base64');
      await this.db.execute(sql`insert into images(id, mime, w, h, full_data, expires_at) values (${id}, ${mime}, ${w}, ${h}, decode(${b64}, 'base64'), ${at})
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, full_data = excluded.full_data,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
      wake('image_full');
    }
    await this.sweep();
    return { ok: true };
  }

  /** 批量上传缩略图（单次最多 20 张、总解码字节不超过 1 MiB，面向头像等小图消除网关限流）：小图一条语句直接进库，大图并发传文件存储 */
  async uploadBatch(body: ImageBatchUploadRequest): Promise<ImageBatchUploadResponse> {
    if (memory.pressure() !== 'ok') throw new ServiceUnavailableException('服务端内存紧张，稍后再传');
    const rawItems: ImageUploadRequest[] = arr<ImageUploadRequest>(body?.items);
    if (rawItems.length > BATCH_IMAGE_MAX) {
      throw new BadRequestException(`一批最多上传 ${BATCH_IMAGE_MAX} 张缩略图`);
    }
    if (!rawItems.length) return { ok: true, uploaded: [] };
    const byId = new Map<string, ThumbIn>();
    const rejected: Array<{ id: string; reason: string }> = [];
    let totalBytes = 0;
    for (const item of rawItems) {
      const id: string = str(item?.id);
      const v: string = str(item?.v);
      const mime: string = str(item?.mime);
      if (!ID.test(id)) {
        rejected.push({ id, reason: 'id 不合法' });
        continue;
      }
      if (v !== 'thumb') {
        rejected.push({ id, reason: '批量上传仅支持 thumb' });
        continue;
      }
      if (!MIMES.includes(mime)) {
        rejected.push({ id, reason: '不支持的图片格式' });
        continue;
      }
      const data: Buffer = Buffer.from(str(item?.data), 'base64');
      if (!data.length) {
        rejected.push({ id, reason: 'data 为空' });
        continue;
      }
      if (data.length > MAX_IMAGE_BYTES) {
        rejected.push({ id, reason: '图片太大' });
        continue;
      }
      const expires: number = num(item?.expires_at);
      if (!expires) {
        rejected.push({ id, reason: '缺少 expires_at' });
        continue;
      }
      totalBytes += data.length;
      if (totalBytes > BATCH_IMAGE_TOTAL_BYTES) {
        throw new BadRequestException('批量缩略图总大小超过 1 MiB 上限');
      }
      byId.set(id, {
        id,
        mime,
        w: Math.max(0, Math.floor(num(item?.w))),
        h: Math.max(0, Math.floor(num(item?.h))),
        data,
        at: new Date(expires * 1000).toISOString(),
        expiresAtMs: expires * 1000,
      });
    }
    const valid: ThumbIn[] = Array.from(byId.values());
    if (!valid.length) {
      return { ok: true, uploaded: [], ...(rejected.length ? { rejected } : {}) };
    }
    const uploaded: string[] = await writeThumbs(this.db, this.blobs, this.thumbCache, valid);
    await this.sweep();
    return { ok: true, uploaded, ...(rejected.length ? { rejected } : {}) };
  }

  /** 哪些 id 已有（默认两份都有；v='thumb' 时仅检查缩略图，供头像极速通道使用）。
   *  v91：带 expires_at（秒）时，已有的这些顺手把过期时间延到它（取两者较晚的），响应带 extended: true。以前 Covey 这边以为
   *  延了一周、库里没延，到了原来的过期时间页面就取到 410，看过的图坏掉 */
  async have(body: ImageHaveRequest): Promise<ImageHaveResponse> {
    const ids: string[] = arr<unknown>(body?.ids).map((x: unknown) => str(x)).filter((x: string) => ID.test(x)).slice(0, HAVE_MAX);
    if (!ids.length) return { have: [] };
    const thumbOnly = body?.v === 'thumb';
    const list = sql.join(ids.map((x: string) => sql`${x}`), sql`, `);
    const until: number = num(body?.expires_at);
    if (until > 0) {
      const at: string = new Date(until * 1000).toISOString();
      const res = await this.withColumns(
        () => this.db.execute(
          thumbOnly
            ? sql`update images set expires_at = greatest(expires_at, ${at}::timestamptz), _updated_at = now()
                where id in (${list}) and (thumb_data is not null or thumb_path is not null) and expires_at > now() returning id`
            : sql`update images set expires_at = greatest(expires_at, ${at}::timestamptz), _updated_at = now()
                where id in (${list}) and (thumb_data is not null or thumb_path is not null)
                  and (full_data is not null or full_path is not null) and expires_at > now() returning id`,
        ),
        () => this.db.execute(
          thumbOnly
            ? sql`update images set expires_at = greatest(expires_at, ${at}::timestamptz), _updated_at = now()
                where id in (${list}) and thumb_data is not null and expires_at > now() returning id`
            : sql`update images set expires_at = greatest(expires_at, ${at}::timestamptz), _updated_at = now()
                where id in (${list}) and thumb_data is not null and full_data is not null and expires_at > now() returning id`,
        ),
      );
      const extended: string[] = asRows<{ id: string }>(res).map((r: { id: string }) => r.id);
      this.thumbCache.extend(extended, until * 1000);
      return { have: extended, extended: true };
    }
    const res = await this.withColumns(
      () => this.db.execute(
        thumbOnly
          ? sql`select id from images where id in (${list})
              and (thumb_data is not null or thumb_path is not null) and expires_at > now()`
          : sql`select id from images where id in (${list})
              and (thumb_data is not null or thumb_path is not null) and (full_data is not null or full_path is not null) and expires_at > now()`,
      ),
      () => this.db.execute(
        thumbOnly
          ? sql`select id from images where id in (${list})
              and thumb_data is not null and expires_at > now()`
          : sql`select id from images where id in (${list})
              and thumb_data is not null and full_data is not null and expires_at > now()`,
      ),
    );
    return { have: asRows<{ id: string }>(res).map((r: { id: string }) => r.id) };
  }

  /** 页面取一份（缩略图先看进程内热缓存，再看库里的 bytea，都没有才回源文件存储）：过期了是 'expired'（还没清掉的行；清掉了就和没有一样是 null，过没过期由 Covey 推的 gone 说），没有是 null；
   *  有这一行、字节在文件存储里却取不到（连不上、超时）抛 503。以前这三种都回 404，页面全画成“已过期，网页上只留 90 天”
   *  （2026-11-30 现网：文件存储 ETIMEDOUT，刚发的图显示已过期） */
  async get(id: string, v: 'thumb' | 'full'): Promise<ImageGot> {
    if (!ID.test(id)) return null;
    if (v === 'thumb') {
      const cached = this.thumbCache.get(id);
      if (cached) return cached;
      const going: Promise<ImageGot> | undefined = this.thumbGets.get(id);
      if (going) return going;
      const got: Promise<ImageGot> = this.thumbRows.get(id)
        .then((row: ThumbRow | null) => this.fromRow(id, 'thumb', row ?? undefined))
        .finally(() => this.thumbGets.delete(id));
      this.thumbGets.set(id, got);
      return got;
    }
    const res = await this.withColumns(
      () => this.db.execute(sql`select mime, coalesce(full_path, case when full_data is null then thumb_path end) as path,
          case when full_path is null then encode(coalesce(full_data, case when thumb_path is null then thumb_data end), 'base64') end as data,
          expires_at <= now() as expired, (full_path is not null or full_data is not null) as has_full,
          extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`),
      () => this.db.execute(sql`select mime, null as path, encode(coalesce(full_data, thumb_data), 'base64') as data, expires_at <= now() as expired,
          (full_data is not null) as has_full, extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`),
    );
    return this.fromRow(id, 'full', asRows<ImageRow>(res)[0]);
  }

  /** 一组缩略图行（ThumbLookup 合批来查）：一条 `id in (...)` */
  private async thumbRowsOf(ids: string[]): Promise<ThumbRow[]> {
    const list = sql.join(ids.map((x: string) => sql`${x}`), sql`, `);
    return asRows<ThumbRow>(await this.withColumns(
      () => this.db.execute(sql`select id, mime, case when thumb_data is null then thumb_path end as path, encode(thumb_data, 'base64') as data,
          expires_at <= now() as expired, extract(epoch from expires_at)::double precision as exp_sec from images where id in (${list})`),
      () => this.db.execute(sql`select id, mime, null as path, encode(thumb_data, 'base64') as data, expires_at <= now() as expired,
          extract(epoch from expires_at)::double precision as exp_sec from images where id in (${list})`),
    ));
  }

  /** 库里查到的一行变成取图结果：过期、回源文件存储、补进缓存 */
  private async fromRow(id: string, v: 'thumb' | 'full', row: ImageRow | undefined): Promise<ImageGot> {
    if (!row) return null;
    if (row.expired === true) {
      this.thumbCache.delete(id);
      return 'expired';
    }
    const mime: string = MIMES.includes(row.mime) ? row.mime : 'application/octet-stream';
    const variant: 'thumb' | 'full' = v === 'thumb' ? 'thumb' : row.has_full === true ? 'full' : 'thumb';
    const expMs: number = num(row.exp_sec) > 0 ? num(row.exp_sec) * 1000 : Date.now() + 600_000;
    if (row.path) {
      const got: Buffer | null | 'unavailable' = await this.fetchBlob(row.path);
      if (got && got !== 'unavailable') {
        if (v === 'thumb') {
          this.thumbCache.set(id, mime, got, expMs);
          // 不等它写完：这次已经拿到字节了，补进库只是让以后别的实例冷读不再回源文件存储
          keepThumbInDb(this.db, id, got).catch((e: unknown) => this.log.warn(`缩略图补进库失败 ${id}: ${e instanceof Error ? e.message : String(e)}`));
        }
        return { mime, data: got, variant, source: 'blob' };
      }
      // 文件存储里没有或取不到：回迁复制过的行 bytea 还在，再读一次 bytea
      const old = asRows<{ data: string | null }>(await this.db.execute(
        v === 'thumb'
          ? sql`select encode(thumb_data, 'base64') as data from images where id = ${id}`
          : sql`select encode(coalesce(full_data, thumb_data), 'base64') as data from images where id = ${id}`,
      ))[0];
      if (old?.data) {
        const buf = decode64(old.data);
        if (v === 'thumb') this.thumbCache.set(id, mime, buf, expMs);
        return { mime, data: buf, variant, source: 'db' };
      }
      if (got === 'unavailable') throw new ServiceUnavailableException('图片暂时取不到，稍后再试');
      return null;
    }
    if (!row.data) return null;
    const buf = decode64(row.data);
    if (v === 'thumb') this.thumbCache.set(id, mime, buf, expMs);
    return { mime, data: buf, variant, source: 'db' };
  }

  /** 按需等待原图补传（仅在 v='full'、waitMs>0 且当前只有 thumb 时挂等，补传完成毫秒唤醒，超时回退 thumb） */
  async getWait(
    id: string,
    v: 'thumb' | 'full',
    waitMs = 0,
    aborted: () => boolean = () => false,
  ): Promise<ImageGot> {
    let latest: ImageGot = await this.get(id, v);
    if (v !== 'full' || waitMs <= 0 || !latest || latest === 'expired' || latest.variant === 'full' || !canHold('image_full')) {
      return latest;
    }
    let firstCheck = true;
    return waitFor<ImageGot>(
      'image_full',
      waitMs,
      IMAGE_FULL_STEP_MS,
      async () => {
        if (firstCheck) {
          firstCheck = false;
          return null;
        }
        // 每 200 ms 只问库里有没有原图（不带字节）；有了、过期了或没这行了，才按原来的取一次
        const state: 'full' | 'thumb' | 'gone' = await this.fullState(id);
        if (state === 'thumb') return null;
        latest = await this.get(id, 'full');
        if (!latest || latest === 'expired' || latest.variant === 'full') return latest;
        return null;
      },
      () => latest,
      aborted,
    );
  }

  /** 等原图时的轻查询：'full' 原图到了，'thumb' 还只有缩略图，'gone' 这行没了或过期了 */
  private async fullState(id: string): Promise<'full' | 'thumb' | 'gone'> {
    const row = asRows<{ has_full: boolean | null; expired: boolean | null }>(await this.withColumns(
      () => this.db.execute(sql`select (full_path is not null or full_data is not null) as has_full, expires_at <= now() as expired
          from images where id = ${id}`),
      () => this.db.execute(sql`select (full_data is not null) as has_full, expires_at <= now() as expired from images where id = ${id}`),
    ))[0];
    if (!row || row.expired === true) return 'gone';
    return row.has_full === true ? 'full' : 'thumb';
  }

  /** 文件存储里的一份；没有这个文件是 null，这会儿取不到（连不上、超时、平台报错）是 'unavailable' */
  private async fetchBlob(path: string): Promise<Buffer | null | 'unavailable'> {
    if (!this.blobs.store) return 'unavailable';
    try {
      return await this.blobs.store.get(path);
    } catch (e) {
      this.blobs.failed('取图', e);
      return 'unavailable';
    }
  }

  /**
   * 历史回迁（T876，只经开放接口手动触发，不自动跑）：把还只在 bytea 里的图搬进文件存储，一次最多 limit 行。
   * drop=false（默认）只复制：写上路径、bytea 留着，页面先读文件存储、取不到再读 bytea，不会丢；drop=true 才在复制并读回核对大小以后清掉 bytea。
   * 回 搬了几份、清了几份、还剩几行、出错几份。
   */
  async backfill(limit: number, drop: boolean): Promise<{ copied: number; dropped: number; left: number; errors: number; store: 'file' | 'db' }> {
    const out = { copied: 0, dropped: 0, left: 0, errors: 0, store: this.blobs.mode };
    if (!this.blobs.store || !this.blobs.usable()) return out;
    const n: number = Math.min(BACKFILL_MAX, Math.max(1, Math.floor(limit) || 1));
    const rows = asRows<{ id: string; mime: string; thumb: string | null; full: string | null; tp: string | null; fp: string | null }>(
      await this.withColumns(
        () => this.db.execute(sql`select id, mime, encode(thumb_data, 'base64') as thumb, encode(full_data, 'base64') as full,
          thumb_path as tp, full_path as fp from images where expires_at > now()
          and ((thumb_data is not null and (thumb_path is null or ${drop})) or (full_data is not null and (full_path is null or ${drop})))
          order by _created_at asc limit ${n}`),
        () => Promise.resolve([]),
      ),
    );
    for (const r of rows) {
      for (const v of ['thumb', 'full'] as const) {
        const b64: string | null = v === 'thumb' ? r.thumb : r.full;
        if (!b64) continue;
        const data: Buffer = decode64(b64);
        try {
          let path: string | null = v === 'thumb' ? r.tp : r.fp;
          if (!path) {
            path = await this.blobs.store.put(imagePath(r.id, v, r.mime), data, r.mime);
            await this.db.execute(v === 'thumb'
              ? sql`update images set thumb_path = ${path}, _updated_at = now() where id = ${r.id} and thumb_path is null`
              : sql`update images set full_path = ${path}, _updated_at = now() where id = ${r.id} and full_path is null`);
            out.copied += 1;
          }
          if (drop) {
            const back: Buffer | null = await this.blobs.store.get(path);
            if (!back || back.length !== data.length) throw new Error('读回的大小对不上');
            await this.db.execute(v === 'thumb'
              ? sql`update images set thumb_data = null, _updated_at = now() where id = ${r.id} and thumb_path = ${path}`
              : sql`update images set full_data = null, _updated_at = now() where id = ${r.id} and full_path = ${path}`);
            out.dropped += 1;
          }
        } catch (e) {
          out.errors += 1;
          this.blobs.failed('回迁', e);
        }
      }
    }
    const left = asRows<{ n: number }>(await this.withColumns(
      () => this.db.execute(sql`select count(*)::int as n from images where expires_at > now()
        and ((thumb_data is not null and thumb_path is null) or (full_data is not null and full_path is null))`),
      () => this.db.execute(sql`select count(*)::int as n from images where expires_at > now()`),
    ))[0];
    out.left = num(left?.n);
    return out;
  }

  /** 先按有路径列的写法查；库还没迁（列不存在）就记下、改用老写法 */
  private async withColumns<T>(withCols: () => Promise<T>, without: () => Promise<T>): Promise<T> {
    if (this.blobs.columns === false) return without();
    try {
      const r: T = await withCols();
      this.blobs.columns = true;
      return r;
    } catch (e) {
      if (!missingColumn(e)) throw e;
      this.blobs.noColumns();
      return without();
    }
  }

  /** 过期的删掉：每小时最多一次，跟着上传做（sweepExpired） */
  private async sweep(): Promise<void> {
    const now: number = Date.now();
    if (now - this.swept < SWEEP_MS) return;
    this.swept = now;
    await sweepExpired(this.db, this.blobs);
  }
}

/** encode() 每 76 个字符换一行 */
function decode64(b64: string): Buffer {
  return Buffer.from(b64.replace(/\s+/gu, ''), 'base64');
}
