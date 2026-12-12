/** 时间、时长、数字和文字的格式化（以前分在 cv/lib.ts 的 fmt 一组和 lib/workbench-format.ts）。时区一律上海（TZ），
 *  只有 reposPage.ts 的 mmdd 照本地时区，没并进来（会改边界行为）。 */
/** 秒 → “18 分 52 秒”“1 小时 13 分” */
export function fmtDur(sec: number | null | undefined, withSec = true): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return '—';
  const s: number = Math.max(0, Math.round(sec));
  const h: number = Math.floor(s / 3600);
  const m: number = Math.floor((s % 3600) / 60);
  const r: number = s % 60;
  if (h > 0) return `${h} 小时 ${m} 分`;
  if (m > 0) return withSec ? `${m} 分 ${String(r).padStart(2, '0')} 秒` : `${m} 分`;
  return `${r} 秒`;
}

/** 一步的时长，短写：0.4 秒 / 12 秒 / 6 分 / 1 小时 5 分（ui.md 第 7 节：中文单位，数字和单位之间留空格） */
export function fmtShort(sec: number): string {
  const s: number = Math.max(0, sec);
  if (s < 10) return `${s.toFixed(1)} 秒`;
  if (s < 60) return `${Math.round(s)} 秒`;
  if (s < 3600) return `${Math.round(s / 60)} 分`;
  const m: number = Math.round(s / 60);
  return m % 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m / 60} 小时`;
}

export function fmtTok(n: number | null | undefined): string {
  if (!n) return '0';
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e8 ? 0 : 1)}M`;
  if (n >= 1e3) return `${Math.round(n / 1e3)}K`;
  return String(Math.round(n));
}

const SH = 'Asia/Shanghai';
const SH_OFFSET_MS = 8 * 3600 * 1000;
// 1992-01-01T00:00:00Z 起上海固定 UTC+8 无夏令时，直接 UTC 算术避免高频列表滚动时每行 6 次 ICU Intl 转换
const SH_FIXED_SINCE_SEC = 694_224_000;
const pad2 = (n: number): string => (n < 10 ? `0${n}` : String(n));
// 1992 年以前的旧时间戳回退到 Intl 格式器
const HM = new Intl.DateTimeFormat('zh-CN', { timeZone: SH, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const MD = new Intl.DateTimeFormat('zh-CN', { timeZone: SH, month: '2-digit', day: '2-digit' });
const DAY = new Intl.DateTimeFormat('en-CA', { timeZone: SH, year: 'numeric', month: '2-digit', day: '2-digit' });
const part = (f: Intl.DateTimeFormat, d: Date, type: string): string => f.formatToParts(d).find((x) => x.type === type)?.value ?? '';

/** 只写时刻（14:05）。只给同一天里的刻度、起止的后半段这类日期不会错的地方用；单独一个时间用 shortWhen */
export const hhmm = (sec: number | null | undefined): string => {
  if (!sec) return '';
  if (sec >= SH_FIXED_SINCE_SEC) {
    const d = new Date(sec * 1000 + SH_OFFSET_MS);
    return `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
  }
  const d = new Date(sec * 1000);
  return `${part(HM, d, 'hour')}:${part(HM, d, 'minute')}`;
};

/** 上海的月-日（12-03） */
export const mmdd = (sec: number): string => {
  if (sec >= SH_FIXED_SINCE_SEC) {
    const d = new Date(sec * 1000 + SH_OFFSET_MS);
    return `${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
  }
  const d = new Date(sec * 1000);
  return `${part(MD, d, 'month')}-${part(MD, d, 'day')}`;
};

const nowSec = (): number => Date.now() / 1000;

/** 上海的哪一天（2026-12-03），比是不是同一天用：只比月-日会把去年的今天当成今天 */
export const dayKey = (sec: number): string => {
  if (sec >= SH_FIXED_SINCE_SEC) {
    const d = new Date(sec * 1000 + SH_OFFSET_MS);
    return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
  }
  return DAY.format(new Date(sec * 1000));
};

/** 今天写 23:10，不是今天写 11-17 23:10（docs/ui.md 第 7 节）；日子按上海算 */
export function shortWhen(sec: number | null | undefined, now: number = nowSec()): string {
  if (!sec) return '';
  if (sec >= SH_FIXED_SINCE_SEC && now >= SH_FIXED_SINCE_SEC) {
    const d = new Date(sec * 1000 + SH_OFFSET_MS);
    const n = new Date(now * 1000 + SH_OFFSET_MS);
    const hm: string = `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
    if (d.getUTCFullYear() === n.getUTCFullYear() && d.getUTCMonth() === n.getUTCMonth() && d.getUTCDate() === n.getUTCDate()) {
      return hm;
    }
    return `${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())} ${hm}`;
  }
  return dayKey(sec) === dayKey(now) ? hhmm(sec) : `${mmdd(sec)} ${hhmm(sec)}`;
}

/** 对话流里的跨天日期分隔线（按上海自然日）：今天 12-04 / 昨天 12-03 / 11-28 / 2025-12-31 */
export function dateDividerLabel(sec: number | null | undefined, now: number = nowSec()): string {
  if (!sec) return '';
  const d: string = dayKey(sec);
  const today: string = dayKey(now);
  if (d === today) return `今天 ${mmdd(sec)}`;
  if (d === dayKey(now - 86400)) return `昨天 ${mmdd(sec)}`;
  return d.slice(0, 4) === today.slice(0, 4) ? mmdd(sec) : d;
}

/** 网页超过这么久没收到 Covey 的同步，就说“N 分钟没同步”（docs/ui.md 第 7 节：3 分钟，灰字，不用橙色） */
const STALE_MS = 3 * 60 * 1000;

/** Covey 停推的那句灰字：同步在 3 分钟内是空串；“5 分钟没同步”“2 小时没同步”“3 天没同步”；从没同步过是“还没同步” */
export function staleWords(at: string | number | null | undefined, nowMs: number = Date.now()): string {
  if (at === null || at === undefined || at === '') return '还没同步';
  const t: number = typeof at === 'number' ? (at < 1e12 ? at * 1000 : at) : Date.parse(at);
  if (!Number.isFinite(t)) return '还没同步';
  const age: number = nowMs - t;
  if (age <= STALE_MS) return '';
  const m: number = Math.floor(age / 60000);
  if (m < 60) return `${m} 分钟没同步`;
  if (m < 48 * 60) return `${Math.floor(m / 60)} 小时没同步`;
  return `${Math.floor(m / 1440)} 天没同步`;
}

export function waitText(sec: number): string {
  const m: number = Math.max(1, Math.round(sec / 60));
  if (m >= 24 * 60) return `${Math.floor(m / 1440)} 天 ${Math.floor((m % 1440) / 60)} 小时`;
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分钟` : `${m} 分钟`;
}

export const fmtWindow = (limit: number): string => (limit >= 1e6 ? `${limit / 1e6}M` : `${Math.round(limit / 1000)}K`);

const TZ = 'Asia/Shanghai';

/** 接受秒级时间戳、毫秒时间戳或 ISO 字符串 */
export function toDate(v: number | string | null | undefined): Date | null {
  if (v === null || v === undefined || v === '') return null;
  if (typeof v === 'number') {
    if (v <= 0) return null;
    return new Date(v < 1e12 ? v * 1000 : v);
  }
  const d: Date = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function clock(v: number | string | null | undefined): string {
  const d: Date | null = toDate(v);
  if (!d) return '';
  return d.toLocaleTimeString('zh-CN', { hour12: false, timeZone: TZ });
}

export function shortTime(v: number | string | null | undefined): string {
  const d: Date | null = toDate(v);
  if (!d) return '';
  const day: string = d.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric', timeZone: TZ });
  const hm: string = d.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: TZ });
  return `${day} ${hm}`;
}

export function errorText(e: unknown): string {
  const err = e as { response?: { data?: { error?: { message?: string }; message?: string | string[] } }; message?: string };
  const topMsg = err?.response?.data?.message;
  const flatMsg = Array.isArray(topMsg) ? topMsg[0] : topMsg;
  return err?.response?.data?.error?.message ?? flatMsg ?? err?.message ?? '出错了';
}

/** 读数据没读到时给人看的一句：哪种情况、原文放在括号里，不把英文的请求报错直接摆给人看 */
export function loadErrorText(e: unknown): string {
  const err = e as { response?: { status?: number; data?: { error?: { message?: string }; message?: string | string[] } }; message?: string };
  const status: number | undefined = err?.response?.status;
  const topMsg = err?.response?.data?.message;
  const flatMsg = Array.isArray(topMsg) ? topMsg[0] : topMsg;
  const said: string | undefined = err?.response?.data?.error?.message ?? flatMsg;
  if (!err?.response) return '连不上网页服务（网络断了，或网页服务正在重启）';
  if (status && status >= 500) return `网页服务出错了（${status}${said ? `：${said}` : ''}）`;
  return `网页服务没给数据（${status ?? '?'}${said ? `：${said}` : ''}）`;
}

export function ageMs(v: number | string | null | undefined): number | null {
  const d: Date | null = toDate(v);
  return d ? Math.max(0, Date.now() - d.getTime()) : null;
}

/** 去掉常见 Markdown 记号、压成一行，用于列表里的“最新一句” */
export function oneLineText(text: string, max = 140): string {
  const flat: string = text
    .replace(/```[\s\S]*?```/gu, ' ')
    .replace(/[#>*`_|-]+/gu, ' ')
    .replace(/\s+/gu, ' ')
    .trim();
  return flat.length > max ? `${flat.slice(0, max)}…` : flat;
}
