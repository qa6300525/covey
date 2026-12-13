/* 会话体检（数据约定 v47，docs/web.md「会话体检」）：管家和负责人的会话离压缩或新开还有多远。
 * 纯函数：圆环画多少、什么颜色，点开那几行写什么。Covey 推 code 和数，字都在这里写；单测 npm run test:session。
 * 颜色只表示状态（docs/ui.md 2.2）：离线还远是灰，过了七成是品牌靛，下一轮要压缩或新开是靛加一个点，正在后台压缩是在做的蓝；
 * 不用橙色（橙色只说等你和可能卡住）。 */
import type { ContextUse, SessionHealth } from '@shared/api.interface';

/** calm 离线还远；near 过了七成；due 下一轮会压缩或新开；now 正在后台压缩；fresh 刚压过，压缩后多大要等下一轮才知道 */
export type RingTone = 'calm' | 'near' | 'due' | 'now' | 'fresh';
export const NEAR = 0.7;

export interface HealthRow {
  label: string;
  text: string;
  sub?: string;
  /** 行尾的灰字（还差多少） */
  aside?: string;
}

export interface HealthView {
  /** 圆环满一圈是 line，用了 used；line 为 0 时不知道线在哪，只写用了多少 */
  used: number;
  line: number;
  pct: number;
  tone: RingTone;
  /** 胶囊上的字（6.7 万；刚压过写“已压缩”） */
  short: string;
  /** 悬停的一句 */
  title: string;
  /** 点开的标题和几行：上下文、压缩、会话、下一轮 */
  head: string;
  rows: HealthRow[];
}

/** 6.7 万、15 万、28.8 万；不到 1000 写原数 */
export function wan(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0';
  if (n < 1000) return String(Math.round(n));
  return `${Math.round(n / 1000) / 10} 万`;
}

const SH = 'Asia/Shanghai';
const dayOf = (sec: number): string => new Date(sec * 1000).toLocaleDateString('zh-CN', { timeZone: SH, month: '2-digit', day: '2-digit' }).replace(/\//gu, '-');
const timeOf = (sec: number): string => new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: SH });

/** 今天 11:22、昨天 23:10、明天 11:43，再远写 11-27 00:25（上海时间） */
export function when(sec: number, now: number): string {
  const d: string = dayOf(sec);
  const word: string = d === dayOf(now) ? '今天' : d === dayOf(now - 86400) ? '昨天' : d === dayOf(now + 86400) ? '明天' : d;
  return `${word} ${timeOf(sec)}`;
}

const WHY: Record<string, (s: SessionHealth) => string> = {
  tokens: (s) => `上一个会话结束时超过 ${wan(s.threshold)}`,
  idle: () => '空闲超过 24 小时',
  model: () => '换了模型',
  binding: () => '换了 Harness 或配置',
  prev_failed: () => '上一轮没正常结束（停住或被停止）',
};

/** 会话那一行的灰字：为什么新开；看不出来时没有 */
export function startedWhy(s: SessionHealth): string {
  const f = WHY[s.started_why];
  return f ? `新开原因：${f(s)}` : '';
}

/** 下一轮那一行：做什么、为什么 */
export function nextWords(s: SessionHealth, now: number): { text: string; sub: string } {
  const line: string = wan(s.threshold);
  const n = s.next;
  const compact: boolean = s.mode === 'compact';
  switch (n.code) {
    case 'running':
      return compact
        ? { text: '这一轮还在做', sub: s.threshold > 0 ? `结束时上下文到 ${line}，就在空闲时压缩` : '压缩线设成 0，两轮之间不压缩' }
        : { text: '这一轮还在做', sub: `结束时超过 ${line}，下一轮就新开会话` };
    case 'compacting':
      return { text: '正在后台压缩', sub: '这时你说话，会先停下压缩，这一轮照原样接着做' };
    case 'idle':
      return { text: '空闲一会儿后在后台压缩', sub: `上一轮结束时 ${wan(s.tokens ?? 0)}，到了压缩线；你不用等` };
    case 'failed':
      return { text: '下一轮开始前先压缩', sub: '上次后台压缩没成' };
    case 'fallback':
      return { text: '下一轮开始前先压缩', sub: `上下文已到压缩线的 1.5 倍，不再等空闲` };
    case 'pending':
      return { text: '下一轮开始前先压缩', sub: '' };
    case 'compacted':
      return { text: '不压缩，接着用压缩后的会话', sub: s.compacted_at ? `两轮之间已在 ${when(s.compacted_at, now)} 压缩过` : '两轮之间已压缩过' };
    case 'off':
      return { text: '不压缩', sub: '压缩线设成 0，两轮之间不压缩' };
    case 'over':
      return { text: '不压缩', sub: '过了压缩线，但这次没有排上两轮之间的压缩' };
    case 'tokens':
      return { text: '下一轮新开会话', sub: `上一轮结束时 ${wan(s.tokens ?? 0)}，过了新开线 ${line}` };
    case 'idle_day':
      return { text: '下一轮新开会话', sub: '空闲超过 24 小时，缓存早没了，新开不多花' };
    case 'model':
      return { text: '下一轮新开会话', sub: n.before && n.after ? `换了模型（${n.before} → ${n.after}）` : '换了模型' };
    default: {
      if (compact) return { text: '不压缩，接着用这个会话', sub: s.threshold > 0 ? `哪一轮结束时到了 ${line}，就在空闲时压缩` : '压缩线设成 0，两轮之间不压缩' };
      const idle: string = s.idle_reset && s.ended_at ? `；空闲超过 ${Math.round(s.idle_reset / 3600)} 小时（${when(s.ended_at + s.idle_reset, now)} 后）也新开` : '';
      return { text: '接着用这个会话', sub: `这一轮结束时超过 ${line}，下一轮就新开${idle}` };
    }
  }
}

/** 压缩那一行 */
export function compactWords(s: SessionHealth, now: number): HealthRow {
  const last: string = s.compacted_at ? ` · 上次${when(s.compacted_at, now)}` : '';
  if (s.mode === 'rebuild') {
    return s.compactions > 0
      ? { label: '压缩', text: `这个会话里压过 ${s.compactions} 次${last}`, sub: '是模型自己在窗口满前压的；负责人到新开线就换新会话' }
      : { label: '压缩', text: '负责人不压缩', sub: '过了新开线就换新会话，专项的状态包整份带过去' };
  }
  const sub: string = s.threshold > 0 ? '到了压缩线，空闲时在后台压，你不用等' : '压缩线设成 0，两轮之间不压缩';
  return { label: '压缩', text: s.compactions > 0 ? `这个会话压过 ${s.compactions} 次${last}` : '这个会话还没压过', sub };
}

/** 话题（管家、负责人）的会话体检；没有 session（旧 Covey、还没跑过一轮）时为 null，页面就不画圆环 */
export function healthView(
  t: { kind: string; context?: ContextUse | null; session?: SessionHealth },
  now: number,
): HealthView | null {
  const s: SessionHealth | undefined = t.session;
  if (!s || (t.kind !== 'butler' && t.kind !== 'lead')) return null;
  const limit: number = t.context && t.context.limit > 0 ? t.context.limit : 0;
  // 在跑时看这一轮此刻的上下文；不在跑时看上一轮结束时的（Covey 判压缩、新开用的就是它）
  const live: boolean = s.next.code === 'running';
  const used: number = (live ? t.context?.used : (s.tokens ?? t.context?.used)) ?? 0;
  const line: number = s.threshold > 0 ? (limit > 0 ? Math.min(s.threshold, limit) : s.threshold) : limit;
  const lineName: string = line > 0 && line === s.threshold ? (s.mode === 'compact' ? '压缩线' : '新开线') : '窗口';
  const fresh: boolean = s.next.code === 'compacted';
  const pct: number = fresh || line <= 0 ? 0 : Math.min(1, used / line);
  const tone: RingTone =
    s.next.code === 'compacting' ? 'now' : fresh ? 'fresh' : s.next.what !== 'none' ? 'due' : pct >= NEAR ? 'near' : 'calm';
  const who: string = t.kind === 'butler' ? '管家' : '负责人';
  const ctx: HealthRow = line > 0
    ? {
        label: '上下文',
        text: `${wan(used)} / ${lineName} ${wan(line)}`,
        aside: used < line ? `还差 ${wan(line - used)}` : `过了 ${wan(used - line)}`,
        ...(fresh ? { sub: '这是压缩前的，压缩后多大下一轮才知道' } : limit > 0 && limit !== line ? { sub: `模型窗口 ${wan(limit)}` } : {}),
      }
    : { label: '上下文', text: wan(used) };
  const start: HealthRow = {
    label: '会话',
    text: `${s.started_at ? `${when(s.started_at, now)} 新开 · ` : ''}已 ${s.turns} 轮`,
    ...(startedWhy(s) ? { sub: startedWhy(s) } : {}),
  };
  const next = nextWords(s, now);
  const rows: HealthRow[] = [ctx, compactWords(s, now), start, { label: '下一轮', text: next.text, ...(next.sub ? { sub: next.sub } : {}) }];
  const short: string = fresh ? '已压缩' : wan(used);
  const title: string = line > 0 ? `上下文 ${wan(used)} / ${lineName} ${wan(line)} · ${next.text}` : `上下文 ${wan(used)} · ${next.text}`;
  return { used, line, pct, tone, short, title, head: `会话体检 · ${who}`, rows };
}
