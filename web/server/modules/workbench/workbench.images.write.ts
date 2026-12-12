/** 传图时写库、存文件存储的那部分（批量缩略图和单张上传共用）。不带 Nest 装饰器，单测拿假库、假文件存储直接跑（scripts/perf-server.test.mjs） */
import { sql } from 'drizzle-orm';
import type { Executes } from './workbench.guard';
import { type BlobPlace, imagePath, missingColumn } from './workbench.blobs';
import type { ThumbLruCache } from './workbench.thumb-cache';
import { asRows } from './workbench.util';

/** 不超过这么大的缩略图（头像大多 2–8 KiB）直接存进库里的 thumb_data，不传文件存储。
 *  以前一批 20 张头像逐张串行传文件存储，一批要 5–11 秒；页面冷读这类小图也不用再回源文件存储（单张 0.4–1.2 秒） */
export const INLINE_THUMB_MAX_BYTES = 32 * 1024;
/** 比上面那条线大、要进文件存储的，一批里同时最多传几张 */
export const BLOB_PUT_CONCURRENCY = 6;

/** 校验过的一张缩略图 */
export interface ThumbIn {
  id: string;
  mime: string;
  w: number;
  h: number;
  data: Buffer;
  /** 过期时间（ISO 文字，写库用） */
  at: string;
  expiresAtMs: number;
}

/** 按 limit 个一组并发跑 fn，结果和 items 一一对应 */
export async function mapLimit<T, R>(items: readonly T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array<R>(items.length);
  let next = 0;
  const worker = async (): Promise<void> => {
    while (next < items.length) {
      const i: number = next;
      next += 1;
      out[i] = await fn(items[i]);
    }
  };
  await Promise.all(Array.from({ length: Math.min(Math.max(1, limit), items.length) }, worker));
  return out;
}

/** 存进文件存储，回路径；不该或不能存（自托管、库没有路径列、平台报错）是 null，调用方存 bytea */
export async function storeBlob(blobs: BlobPlace, id: string, v: 'thumb' | 'full', mime: string, data: Buffer): Promise<string | null> {
  if (!blobs.usable() || !blobs.store) return null;
  try {
    const path: string = await blobs.store.put(imagePath(id, v, mime), data, mime);
    blobs.ok();
    return path;
  } catch (e) {
    blobs.failed('存图', e);
    return null;
  }
}

/** 新路径顶掉的旧对象（每次写的路径都不同，见 imagePath）删掉；删不掉只多留一份没人引用的文件，记一行 */
async function dropReplaced(blobs: BlobPlace, rows: unknown, written: ReadonlySet<string>): Promise<void> {
  const old: string[] = asRows<{ old: string | null }>(rows).map((r) => r.old).filter((p): p is string => !!p && !written.has(p));
  if (!old.length || !blobs.store) return;
  await blobs.store.remove(old).catch((e: unknown) => blobs.failed('清旧图', e));
}

/** 路径写进库；这一份原来的 bytea 清掉（同一份的新字节在文件存储里），原来的那份对象删掉。库还没有路径列回 false */
export async function writePath(
  db: Executes,
  blobs: BlobPlace,
  it: { id: string; mime: string; w: number; h: number; at: string },
  v: 'thumb' | 'full',
  path: string,
): Promise<boolean> {
  try {
    // prev 是这一句开始时库里的旧路径（同一句里的快照，写完以后也读得到）。两路同时传同一张图，最坏是先写的那份没人删、多占一份空间，
    // 不会删到行正引用着的：删的只是这一句开始时引用的、已被新路径顶掉的那份
    const rows = v === 'thumb'
      ? await db.execute(sql`with prev as (select thumb_path as old from images where id = ${it.id})
        insert into images(id, mime, w, h, thumb_path, expires_at) values (${it.id}, ${it.mime}, ${it.w}, ${it.h}, ${path}, ${it.at})
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_path = excluded.thumb_path, thumb_data = null,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()
        returning (select old from prev) as old`)
      : await db.execute(sql`with prev as (select full_path as old from images where id = ${it.id})
        insert into images(id, mime, w, h, full_path, expires_at) values (${it.id}, ${it.mime}, ${it.w}, ${it.h}, ${path}, ${it.at})
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, full_path = excluded.full_path, full_data = null,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()
        returning (select old from prev) as old`);
    blobs.columns = true;
    await dropReplaced(blobs, rows, new Set([path]));
    return true;
  } catch (e) {
    if (!missingColumn(e)) throw e;
    blobs.noColumns();
    // 刚存进文件存储的那份没人引用了，删掉（删不掉也不影响这次退回 bytea）
    await blobs.store?.remove([path]).catch(() => undefined);
    return false;
  }
}

/** 几张缩略图的字节写进 thumb_data：一条 jsonb_to_recordset 写完，失败再逐张写（逐张也失败就抛出）。
 *  thumb_path 不动：图片 id 是内容哈希，同一个 id 文件存储里那份和库里这份是同样的字节，读的时候先读库（WorkbenchImagesService.get） */
export async function writeThumbBytea(db: Executes, items: readonly ThumbIn[]): Promise<void> {
  if (!items.length) return;
  try {
    const rowsJson: string = JSON.stringify(
      items.map((it: ThumbIn) => ({ id: it.id, mime: it.mime, w: it.w, h: it.h, b64: it.data.toString('base64'), expires_at: it.at })),
    );
    await db.execute(sql`insert into images(id, mime, w, h, thumb_data, expires_at)
      select r.id, r.mime, r.w, r.h, decode(r.b64, 'base64'), r.expires_at::timestamptz
      from jsonb_to_recordset(${rowsJson}::jsonb) as r(id varchar(64), mime varchar(32), w integer, h integer, b64 text, expires_at text)
      on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_data = excluded.thumb_data,
        expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
    return;
  } catch (e) {
    if (items.length === 1) throw e;
  }
  for (const it of items) {
    // 现网的库连接把 Buffer 参数当文字传（bytea 列报 42804），所以按 base64 文字传、在库里 decode
    await db.execute(sql`insert into images(id, mime, w, h, thumb_data, expires_at) values (${it.id}, ${it.mime}, ${it.w}, ${it.h}, decode(${it.data.toString('base64')}, 'base64'), ${it.at})
      on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_data = excluded.thumb_data,
        expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
  }
}

/** 一批缩略图（批量上传）：不超过 INLINE_THUMB_MAX_BYTES 的直接一条语句写进库，不碰文件存储；大的 BLOB_PUT_CONCURRENCY 张并发传文件存储，
 *  再一条语句写路径。文件存储用不了、库没有路径列的退回库里。写好的都进热缓存，回写好的 id（顺序同 items） */
export async function writeThumbs(db: Executes, blobs: BlobPlace, cache: ThumbLruCache, items: readonly ThumbIn[]): Promise<string[]> {
  const bytea: ThumbIn[] = items.filter((it: ThumbIn) => it.data.length <= INLINE_THUMB_MAX_BYTES);
  const large: ThumbIn[] = items.filter((it: ThumbIn) => it.data.length > INLINE_THUMB_MAX_BYTES);
  const paths: Array<string | null> = await mapLimit(large, BLOB_PUT_CONCURRENCY,
    (it: ThumbIn) => storeBlob(blobs, it.id, 'thumb', it.mime, it.data));
  const stored: Array<ThumbIn & { path: string }> = [];
  large.forEach((it: ThumbIn, i: number) => {
    const path: string | null = paths[i];
    if (path !== null) stored.push({ ...it, path });
    else bytea.push(it);
  });
  const done = new Set<string>();
  if (stored.length) {
    let bulkOk = false;
    try {
      const rowsJson: string = JSON.stringify(
        stored.map((it) => ({ id: it.id, mime: it.mime, w: it.w, h: it.h, path: it.path, expires_at: it.at })),
      );
      const rows = await db.execute(sql`with r as (
          select * from jsonb_to_recordset(${rowsJson}::jsonb) as r(id varchar(64), mime varchar(32), w integer, h integer, path text, expires_at text)),
        prev as (select images.id, images.thumb_path as old from images join r on r.id = images.id)
        insert into images(id, mime, w, h, thumb_path, expires_at)
        select r.id, r.mime, r.w, r.h, r.path, r.expires_at::timestamptz from r
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_path = excluded.thumb_path, thumb_data = null,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()
        returning (select old from prev where prev.id = images.id) as old`);
      blobs.columns = true;
      bulkOk = true;
      for (const it of stored) done.add(it.id);
      await dropReplaced(blobs, rows, new Set(stored.map((it) => it.path)));
    } catch (e) {
      if (missingColumn(e)) {
        blobs.noColumns();
        await blobs.store?.remove(stored.map((it) => it.path)).catch(() => undefined);
        bytea.push(...stored);
        bulkOk = true;
      }
    }
    if (!bulkOk) {
      for (const it of stored) {
        if (await writePath(db, blobs, it, 'thumb', it.path)) done.add(it.id);
        else bytea.push(it);
      }
    }
  }
  await writeThumbBytea(db, bytea);
  for (const it of bytea) done.add(it.id);
  for (const it of items) {
    if (done.has(it.id)) cache.set(it.id, it.mime, it.data, it.expiresAtMs);
  }
  return items.filter((it: ThumbIn) => done.has(it.id)).map((it: ThumbIn) => it.id);
}

/** 只在文件存储里的小缩略图被页面读过一次以后，字节补进库里：别的实例、重启后再冷读就直接读库，不再回源文件存储 */
export async function keepThumbInDb(db: Executes, id: string, data: Buffer): Promise<void> {
  if (data.length > INLINE_THUMB_MAX_BYTES) return;
  await db.execute(sql`update images set thumb_data = decode(${data.toString('base64')}, 'base64')
    where id = ${id} and thumb_data is null and thumb_path is not null`);
}

/** 过期的图片删掉（WorkbenchImagesService 每小时最多跑一次）。先删行、再删这些行引用的文件：删行那一句再核一次过期，
 *  这期间被重传续了期的行留着、它的文件也不删；重传写的是新路径（imagePath），删掉的文件不会再被哪一行引用。
 *  以前先删文件再删行，同一张图这时重传，行续期留下了、文件却被删掉，这张图一直 404。
 *  文件删不掉的记一行、留下没人引用的文件（只占空间），不回头恢复行 */
export async function sweepExpired(db: Executes, blobs: BlobPlace): Promise<void> {
  if (blobs.store && blobs.columns !== false) {
    try {
      const gone = asRows<{ tp: string | null; fp: string | null }>(await db.execute(sql`delete from images
        where expires_at < now() and id in (
          select id from images where expires_at < now() and (thumb_path is not null or full_path is not null) limit 500)
        returning thumb_path as tp, full_path as fp`));
      blobs.columns = true;
      const paths: string[] = gone.flatMap((r) => [r.tp, r.fp]).filter((p): p is string => !!p);
      if (paths.length) await blobs.store.remove(paths).catch((e: unknown) => blobs.failed('清过期图', e));
      // 有路径的这一轮没轮到的留到下一轮：一起删了行，就没人记得它们的文件了
      await db.execute(sql`delete from images where expires_at < now() and thumb_path is null and full_path is null`);
      return;
    } catch (e) {
      if (!missingColumn(e)) throw e;
      blobs.noColumns();
    }
  }
  await db.execute(sql`delete from images where expires_at < now()`);
}
