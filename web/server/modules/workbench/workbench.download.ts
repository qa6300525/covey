/**
 * 附件下载（GET /api/uploads/:id/download）的纯逻辑：能不能在页面里直接播放、Range 请求头怎么解析、
 * 要的那一段字节落在哪几段上传分段里、每段切哪一截。不碰库、不带 Nest 装饰器，单测在 scripts/plugins.test.mjs。
 */
import { INLINE_MEDIA_MAX_BYTES, INLINE_MEDIA_MIMES } from '@shared/api.interface';

/** 能在页面里直接播放时回规范化的类型（去掉 `;` 后的参数、去空白、小写），否则 null。
 *  条件：类型在 INLINE_MEDIA_MIMES 里，且 0 < size ≤ INLINE_MEDIA_MAX_BYTES */
export function inlineMediaMime(mime: string, size: number): string | null {
  const bare: string = mime.split(';')[0].trim().toLowerCase();
  if (!(INLINE_MEDIA_MIMES as readonly string[]).includes(bare)) return null;
  return size > 0 && size <= INLINE_MEDIA_MAX_BYTES ? bare : null;
}

/** Content-Disposition：filename 里非 ASCII 可见字符、引号、反斜杠换成下划线，另带 RFC 5987 的 UTF-8 文件名 */
export function contentDisposition(type: 'inline' | 'attachment', name: string): string {
  const asciiName: string = name.replace(/[^\x20-\x7e]/gu, '_').replace(/["\\]/gu, '_') || 'download';
  return `${type}; filename="${asciiName}"; filename*=UTF-8''${encodeURIComponent(name)}`;
}

/** 闭区间 [start, end] 的一段字节 */
export interface ByteRange {
  start: number;
  end: number;
}

const BYTES_UNIT_RE = /^bytes=/iu;
const SINGLE_RANGE_RE = /^bytes=\s*(\d*)-(\d*)\s*$/iu;

/**
 * 解析 Range 请求头，只认单段：`bytes=a-b`、`bytes=a-`（a 到末尾）、`bytes=-n`（最后 n 字节）。
 * - 'full'：没带、带了多段（有逗号）、单位不是 bytes。忽略 Range 回 200 全量（RFC 9110 允许不支持多段，不认识的单位要忽略）
 * - 'unsatisfiable'：语法错、a > b、起点不小于 size、`-0` 这类一个字节也取不到的，回 416
 * - 其余回 {start, end}，终点超过末尾的截到 size - 1
 */
export function parseByteRange(header: string | undefined, size: number): ByteRange | 'full' | 'unsatisfiable' {
  const raw: string = (header ?? '').trim();
  if (!raw || raw.includes(',') || !BYTES_UNIT_RE.test(raw)) return 'full';
  const m: RegExpExecArray | null = SINGLE_RANGE_RE.exec(raw);
  if (!m || (!m[1] && !m[2]) || size <= 0) return 'unsatisfiable';
  if (!m[1]) {
    const tail: number = Number(m[2]);
    return tail > 0 ? { start: Math.max(0, size - tail), end: size - 1 } : 'unsatisfiable';
  }
  const start: number = Number(m[1]);
  const end: number = m[2] ? Number(m[2]) : size - 1;
  if (start >= size || end < start) return 'unsatisfiable';
  return { start, end: Math.min(end, size - 1) };
}

/** 第 n 段里要写出的那一截 [from, to)；bytes 是这段记下的总字节数，读出来的长度对不上就不能切 */
export interface PartSlice {
  n: number;
  from: number;
  to: number;
  bytes: number;
}

/**
 * 按各段的字节数（按段号从 0 排好）算出 range 落在哪几段、每段切哪一截。
 * 不假设每段都是 PART_BYTES：段长跟着请求体上限变过，Covey 经 /openapi/sync/upload 传上来的也按它自己的段长切，所以按库里记的逐段累加。
 * 段号不连续、某段字节数不是正整数、各段之和和文件大小对不上、range 不在文件里的直接抛错，不硬切出错位的字节。
 */
export function planPartSlices(parts: readonly { n: number; bytes: number }[], size: number, range: ByteRange): PartSlice[] {
  let total = 0;
  for (let i = 0; i < parts.length; i += 1) {
    const { n, bytes } = parts[i];
    if (n !== i || !Number.isInteger(bytes) || bytes <= 0) throw new Error(`附件第 ${i} 段的记录不对（段号 ${n}，${bytes} 字节）`);
    total += bytes;
  }
  if (total !== size) throw new Error(`附件各段加起来 ${total} 字节，和文件大小 ${size} 字节对不上`);
  if (range.start < 0 || range.end < range.start || range.end >= size) throw new Error(`字节段 ${range.start}-${range.end} 不在 ${size} 字节的文件里`);
  const out: PartSlice[] = [];
  let offset = 0;
  for (const { n, bytes } of parts) {
    const next: number = offset + bytes;
    if (next > range.start) {
      out.push({ n, from: Math.max(range.start - offset, 0), to: Math.min(range.end + 1, next) - offset, bytes });
    }
    if (next > range.end) break;
    offset = next;
  }
  return out;
}
