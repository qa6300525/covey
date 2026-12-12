/* 会话状态（数据约定 v47 / v74，docs/web.md「会话体检」）：管家、负责人和普通话题的上下文水位、构成、实测效率与策略。
 * 纯函数：圆环画多少、什么颜色，弹层各区块写什么。Covey 推 code 和数，字都在这里写；单测 npm run test:session。
 * 颜色只表示状态（docs/ui.md 2.2）：离线还远是灰，过了七成是品牌色，下一轮要压缩、新开或接近窗口上限时加一个点，正在后台压缩是在做的蓝；
 * 不用橙色和红色（橙色只说等你和可能卡住）。 */
import type { BreakdownKey, ContextUse, SessionBreakdownItem, SessionHealth, SessionMetrics } from '@shared/api.interface';

/** calm 离线还远；near 过了七成；due 下一轮会压缩/新开/近窗；now 正在后台压缩；fresh 刚压过；unknown 未知上限（虚线环） */
export type RingTone = 'calm' | 'near' | 'due' | 'now' | 'fresh' | 'unknown';
const NEAR = 0.7;

export interface HealthRow {
  label: string;
  text: string;
  sub?: string;
}

export interface BreakdownRow {
  key: BreakdownKey;
  label: string;
  /** 规则与记忆的带入条数（如“9 条”），仅实测有值时出现 */
  note?: string;
  /** 悬停提示（如系统与工具为差值估算时说明） */
  tip?: string;
  tokens: string;
  pct: number;
}

export interface MetricCell {
  label: string;
  value: string;
}

export interface HeroView {
  /** 主数字，如“27.5 万” */
  usedText: string;
  /** 分母，如“/ 压缩线 30 万”“/ 窗口 100 万”；未知上限为空串 */
  denText: string;
  /** 右侧精简状态，如“92% · 差 2.5 万”“53% · 剩 47.1 万”“窗口未知” */
  rightText: string;
  /** 右侧是否用品牌色强调（近线/超线/待压） */
  accent: boolean;
  /** 仅当目标线小于已知模型窗口时补一句“模型窗口 100 万”，否则为空 */
  note?: string;
  /** 堆叠条总填充比例（0–1；未知上限且有构成时为 1，无构成且未知上限为 0 不画条） */
  fillPct: number;
  /** 是否绘制进度/构成条 */
  showBar: boolean;
}

export interface HealthView {
  used: number;
  line: number;
  pct: number;
  tone: RingTone;
  /** 胶囊上的字（27.5 万；刚压过写“已压缩”） */
  short: string;
  /** 悬停一句 */
  title: string;
  /** 弹层标题，如“会话 · 管家”“会话 · 负责人”“会话 · T12” */
  head: string;
  hero: HeroView;
  breakdown: BreakdownRow[];
  metrics: MetricCell[];
  rows: HealthRow[];
}

/** 6.7 万、15 万、28.8 万；不到 1000 写原数 */
export function wan(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0';
  if (n < 1000) return String(Math.round(n));
  return `${Math.round(n / 1000) / 10} 万`;
}

/** 带正负号的变化量，如“+1.8 万”“-19.2 万”“0” */
export function signedWan(n: number): string {
  if (!Number.isFinite(n) || n === 0) return '0';
  return `${n > 0 ? '+' : '-'}${wan(Math.abs(n))}`;
}

const SH = 'Asia/Shanghai';
const dayOf = (sec: number): string =>
  new Date(sec * 1000).toLocaleDateString('zh-CN', { timeZone: SH, month: '2-digit', day: '2-digit' }).replace(/\//gu, '-');
const timeOf = (sec: number): string =>
  new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: SH });

/** 今天 11:22、昨天 23:10、明天 11:43，再远写 11-27 00:25（上海时间） */
export function when(sec: number, now: number): string {
  const d: string = dayOf(sec);
  const word: string = d === dayOf(now) ? '今天' : d === dayOf(now - 86400) ? '昨天' : d === dayOf(now + 86400) ? '明天' : d;
  return `${word} ${timeOf(sec)}`;
}

const WHY: Record<string, (s: SessionHealth) => string> = {
  tokens: (s) => (s.mode === 'rebuild' && s.threshold > 0 ? `超 ${wan(s.threshold)} 新开` : '上下文超限新开'),
  idle: () => '空闲超 24h 新开',
  model: () => '换模型新开',
  binding: () => '换配置新开',
  prev_failed: () => '上轮异常新开',
};

const BREAKDOWN_LABELS: Record<BreakdownKey, string> = {
  tools: '工具输出',
  chat: '对话',
  system: '系统与工具',
  rules: '规则与记忆',
  thinking: '思考',
};

function startedWhy(s: SessionHealth): string {
  const f = WHY[s.started_why];
  return f ? f(s) : '';
}

function idleResetSub(s: SessionHealth, now: number): string {
  return s.idle_reset && s.ended_at
    ? `空闲 ${Math.round(s.idle_reset / 3600)}h（${when(s.ended_at + s.idle_reset, now)} 后）也会新开`
    : '';
}

/** 下一轮那一行：精简直白，不堆废话 */
export function nextWords(s: SessionHealth, now: number): { text: string; sub?: string } {
  const line: string = wan(s.threshold);
  const n = s.next;
  const idleSub: string = idleResetSub(s, now);
  switch (n.code) {
    case 'running':
      return { text: '本轮在做' };
    case 'compacting':
      return { text: '后台压缩中', sub: '发消息将暂停压缩并继续' };
    case 'idle':
      return { text: '空闲后压缩' };
    case 'failed':
      return { text: '下轮先压缩', sub: '上次后台压缩失败' };
    case 'fallback':
      return { text: '下轮先压缩', sub: '已达压缩线 1.5 倍' };
    case 'pending':
      return { text: '下轮先压缩' };
    case 'compacted':
      return { text: s.compacted_at ? `继续 · ${when(s.compacted_at, now)} 已压` : '继续 · 已压缩' };
    case 'off':
      return { text: '继续 · 自动压缩已关' };
    case 'over':
      return { text: '继续 · 未触发压缩' };
    case 'window_high':
      return { text: '继续 · 接近窗口上限', ...(idleSub ? { sub: idleSub } : {}) };
    case 'tokens':
      return { text: `下轮新开 · 超 ${line}` };
    case 'idle_day':
      return { text: '下轮新开 · 空闲超 24h' };
    case 'model':
      return { text: '下轮新开 · 已换模型', ...(n.before && n.after ? { sub: `${n.before} → ${n.after}` } : {}) };
    default: {
      if (s.mode === 'compact') {
        return { text: s.threshold > 0 ? `继续 · 达 ${line} 空闲压缩` : '继续当前会话' };
      }
      if (s.mode === 'rebuild') {
        return { text: `继续 · 超 ${line} 新开`, ...(idleSub ? { sub: idleSub } : {}) };
      }
      return { text: '继续当前会话', ...(idleSub ? { sub: idleSub } : {}) };
    }
  }
}

/** 压缩那一行：简短直给 */
export function compactWords(s: SessionHealth, now: number): HealthRow {
  const last: string = s.compacted_at ? ` · ${when(s.compacted_at, now)}` : '';
  if (s.mode === 'rebuild') {
    return s.compactions > 0
      ? { label: '压缩', text: `${s.compactions} 次${last}` }
      : { label: '压缩', text: `不压缩 · 超 ${wan(s.threshold)} 新开` };
  }
  if (s.mode === 'window') {
    return s.compactions > 0
      ? { label: '压缩', text: `${s.compactions} 次${last}` }
      : { label: '压缩', text: '未压缩 · 原生自动' };
  }
  return s.compactions > 0
    ? { label: '压缩', text: `${s.compactions} 次${last}` }
    : { label: '压缩', text: s.threshold > 0 ? '未压缩' : '未压缩 · 已关自动' };
}

function buildBreakdown(s: SessionHealth, fresh: boolean): BreakdownRow[] {
  const items: SessionBreakdownItem[] = s.breakdown?.items ?? [];
  if (!items.length || fresh) return [];
  const memCount: number = s.metrics?.memory_count ?? 0;
  return items.map((it: SessionBreakdownItem) => ({
    key: it.key,
    label: BREAKDOWN_LABELS[it.key],
    ...(it.key === 'rules' && memCount > 0 ? { note: `${memCount} 条` } : {}),
    ...(it.residual ? { tip: '含后端未公开系统提示与工具定义，按总上下文差值估算' } : {}),
    tokens: wan(it.tokens),
    pct: it.pct,
  }));
}

function buildMetrics(m: SessionMetrics | undefined): MetricCell[] {
  if (!m) return [];
  const out: MetricCell[] = [];
  if (typeof m.cache_hit === 'number' && Number.isFinite(m.cache_hit)) {
    out.push({ label: '缓存命中', value: `${m.cache_hit.toFixed(1)}%` });
  }
  if (typeof m.delta === 'number' && Number.isFinite(m.delta)) {
    out.push({ label: '上轮', value: signedWan(m.delta) });
  }
  if (typeof m.session_total === 'number' && m.session_total > 0) {
    out.push({ label: '累计', value: wan(m.session_total) });
  }
  return out;
}

/** 管家、负责人与普通话题的会话状态；没有 session（旧 Covey、还没跑过一轮）时为 null，页面就不画胶囊 */
export function healthView(
  t: { kind: string; number?: number | null; context?: ContextUse | null; session?: SessionHealth },
  now: number,
): HealthView | null {
  const s: SessionHealth | undefined = t.session;
  if (!s || (t.kind !== 'butler' && t.kind !== 'lead' && t.kind !== 'topic')) return null;
  const limit: number =
    (t.context && t.context.limit > 0 ? t.context.limit : 0) || (s.window && s.window > 0 ? s.window : 0);
  // 在跑时看这一轮此刻的上下文；不在跑时看上一轮结束时的（Covey 判压缩、新开用的就是它）
  const live: boolean = s.next.code === 'running';
  const used: number = (live ? t.context?.used : (s.tokens ?? t.context?.used)) ?? 0;
  const line: number = s.threshold > 0 ? (limit > 0 ? Math.min(s.threshold, limit) : s.threshold) : limit;
  const lineName: string = line > 0 && line === s.threshold ? (s.mode === 'compact' ? '压缩线' : '新开线') : '窗口';
  const fresh: boolean = s.next.code === 'compacted';
  const pct: number = fresh || line <= 0 ? 0 : Math.min(1, used / line);
  const due: boolean = s.next.what !== 'none' || s.next.code === 'window_high';
  const tone: RingTone =
    s.next.code === 'compacting'
      ? 'now'
      : fresh
        ? 'fresh'
        : due
          ? 'due'
          : line <= 0
            ? 'unknown'
            : pct >= NEAR
              ? 'near'
              : 'calm';

  const who: string = t.kind === 'butler' ? '管家' : t.kind === 'lead' ? '负责人' : t.number ? `T${t.number}` : '话题';
  const pctNum: number = line > 0 ? Math.round((used / line) * 100) : 0;
  const remWord: string = lineName === '窗口' ? '剩' : '差';
  let rightText: string;
  if (fresh) {
    rightText = '压缩前 · 下轮更新';
  } else if (line > 0) {
    const reached: string = lineName === '窗口' ? '已达上限' : `已达${lineName}`;
    rightText =
      used < line
        ? `${pctNum}% · ${remWord} ${wan(line - used)}`
        : used === line
          ? `100% · ${reached}`
          : `超出 ${wan(used - line)}`;
  } else {
    rightText = '窗口未知';
  }

  const breakdown: BreakdownRow[] = buildBreakdown(s, fresh);
  const hero: HeroView = {
    usedText: wan(used),
    denText: line > 0 ? `/ ${lineName} ${wan(line)}` : '',
    rightText,
    accent: !fresh && (tone === 'near' || tone === 'due' || tone === 'now'),
    ...(limit > 0 && line > 0 && limit !== line ? { note: `模型窗口 ${wan(limit)}` } : {}),
    fillPct: line > 0 ? pct : breakdown.length > 0 ? 1 : 0,
    showBar: !fresh && (line > 0 || breakdown.length > 0),
  };

  const metrics: MetricCell[] = buildMetrics(s.metrics);
  const startWhy: string = startedWhy(s);
  const start: HealthRow = {
    label: '会话',
    text: `${s.turns} 轮${s.started_at ? ` · ${when(s.started_at, now)} 起` : ''}`,
    ...(startWhy ? { sub: startWhy } : {}),
  };
  const next = nextWords(s, now);
  const rows: HealthRow[] = [
    compactWords(s, now),
    start,
    { label: '下一轮', text: next.text, ...(next.sub ? { sub: next.sub } : {}) },
  ];

  const short: string = fresh ? '已压缩' : wan(used);
  const title: string =
    line > 0 ? `上下文 ${wan(used)} / ${lineName} ${wan(line)} · ${next.text}` : `上下文 ${wan(used)} · ${next.text}`;
  return { used, line, pct, tone, short, title, head: `会话 · ${who}`, hero, breakdown, metrics, rows };
}
