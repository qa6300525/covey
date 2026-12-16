export function asRows<T>(res: unknown): T[] {
  if (Array.isArray(res)) return res as T[];
  const rows: unknown = (res as { rows?: unknown } | null)?.rows;
  return Array.isArray(rows) ? (rows as T[]) : [];
}

export function str(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : fallback;
}

export function num(v: unknown, fallback = 0): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : fallback;
}

export function arr<T>(v: unknown): T[] {
  return Array.isArray(v) ? (v as T[]) : [];
}

export function obj(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

/** 查询报“表不存在”（42P01）：新表还没在这个库里建。drizzle 可能把驱动的错包一层（cause） */
export function missingTable(e: unknown): boolean {
  const err = e as { code?: unknown; cause?: { code?: unknown } } | null;
  return err?.code === '42P01' || err?.cause?.code === '42P01';
}

/** 查询参数里的整数：不是整数、超出 [lo, hi] 就是 null（调用方用默认） */
export function intParam(raw: unknown, lo: number, hi: number): number | null {
  if (raw === undefined || raw === null || raw === '') return null;
  const n: number = Number(raw);
  return Number.isInteger(n) && n >= lo && n <= hi ? n : null;
}

/** 查询参数里的数（秒、seq 这类）：不是有限数就是 null */
export function numParam(raw: unknown): number | null {
  if (raw === undefined || raw === null || raw === '') return null;
  const n: number = Number(raw);
  return Number.isFinite(n) ? n : null;
}

/** 多台机器共用一个后端（docs/web.md 多台机器）：机器名。主节点（老地址 /openapi/sync 来的 Bridge）是空串，
 * 别的机器走 /openapi/node/<机器名>/sync，页面读它的数据时带请求头 x-covey-node */
export const NODE_HEADER = 'x-covey-node';
const NODE_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;

/** 机器名：空或没给是主节点 ''；不合法返回 null（调用方回 400） */
export function nodeName(v: unknown): string | null {
  const s: string = typeof v === 'string' ? v.trim() : Array.isArray(v) && typeof v[0] === 'string' ? v[0].trim() : '';
  if (!s) return '';
  return NODE_RE.test(s) ? s : null;
}

/** 主节点之外的机器的 sync_state 行名：settings@rubrics、asks@rubrics、last_sync@rubrics */
export function nodeStateName(name: string, node: string): string {
  return node ? `${name}@${node}` : name;
}

export const MAX_BODY_BYTES = 64 * 1024;

/** 正文单条 ≤64 KB，超了截断并写明 */
export function clipBody(body: string): string {
  const buf: Buffer = Buffer.from(body, 'utf8');
  if (buf.length <= MAX_BODY_BYTES) return body;
  const head: string = buf.subarray(0, MAX_BODY_BYTES).toString('utf8');
  return `${head}\n\n…（正文超过 64 KB，已截断）`;
}

export function oneLine(text: string, max = 120): string {
  const flat: string = text.replace(/\s+/gu, ' ').trim();
  return flat.length > max ? `${flat.slice(0, max)}…` : flat;
}

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", '#39': "'", '#x27': "'", '#x2F': '/', '#47': '/' };

/** 步骤说明在 Covey 的执行轨迹里是给飞书卡片转义过的（`&amp;&amp;`、`&lt;&lt;`、`&quot;`），网页按纯文字显示，
 * 要先还原一次，不然页面上看到的是 `cd … &amp;&amp; git fetch`（T550 评审 P1-10）。只还原这几个常见实体，没转义过的原样不动。 */
export function unescapeHtml(s: string): string {
  return s.includes('&') ? s.replace(/&(amp|lt|gt|quot|apos|#39|#x27|#x2F|#47);/giu, (m: string, k: string) => ENTITIES[k] ?? ENTITIES[k.toLowerCase()] ?? m) : s;
}

const BASE64_CLEAN_RE = /^[A-Za-z0-9+/]*={0,2}$/u;

/**
 * 校验并清洗 base64 文本、精确计算原始字节数（T379）：
 * 直接把合法 base64 传给 PG `decode(..., 'base64')`，避免 Node 侧 `Buffer.from(raw, 'base64').toString('base64')` 往返拷贝。
 * 返回 `{ b64, bytes }`；非法或超限时返回 `{ b64: '', bytes: 0 | -1 }`（`-1` 表示超限）。
 */
export function validateBase64(raw: string, maxBytes: number): { b64: string; bytes: number } {
  const cleaned: string = raw.replace(/\s+/gu, '');
  if (!cleaned) return { b64: '', bytes: 0 };
  // 兼容未补齐 '=' 或标准 base64：长度取 4 的倍数对齐
  const rem: number = cleaned.length % 4;
  if (rem === 1) return { b64: '', bytes: 0 };
  const padded: string = rem === 0 ? cleaned : `${cleaned}${'='.repeat(4 - rem)}`;
  if (!BASE64_CLEAN_RE.test(padded)) {
    // 含非标准字符时回退 Node 宽松解码保持 100% 向后兼容
    const buf: Buffer = Buffer.from(raw, 'base64');
    if (!buf.length) return { b64: '', bytes: 0 };
    if (buf.length > maxBytes) return { b64: '', bytes: -1 };
    return { b64: buf.toString('base64'), bytes: buf.length };
  }
  const pad: number = padded.endsWith('==') ? 2 : padded.endsWith('=') ? 1 : 0;
  const bytes: number = (padded.length / 4) * 3 - pad;
  if (bytes <= 0) return { b64: '', bytes: 0 };
  if (bytes > maxBytes) return { b64: '', bytes: -1 };
  return { b64: padded, bytes };
}
