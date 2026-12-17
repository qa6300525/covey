// v26+：Covey 推的用量快照（sync_state name='usage' 的 data）里按天的那部分（history）→ /api/usage 的 UsageResponse。
// 纯函数，服务端用，scripts/usage.test.mjs 直接测。
import type {
  TokenUsage,
  TurnLiveMetrics,
  UsageBreakdownRow,
  UsageDay,
  UsageFigures,
  UsageHarness,
  UsagePriceSource,
  UsagePricingItem,
  UsageRate,
  UsageResponse,
  UsageSliceCell,
  UsageSpan,
} from './api.interface';

// 同一运行任务的累计值可能经推送和轮询乱序到达。终态直接使用完整同步的结算值。
export function mergeRunningUsage(prev?: TokenUsage, next?: TokenUsage): TokenUsage | undefined {
  if (!next) return prev;
  const usage = { ...prev };
  for (const key of ['input', 'output', 'cache_read', 'total'] as const) {
    const value = next[key];
    if (value !== undefined) usage[key] = Math.max(usage[key] ?? 0, value);
  }
  if (usage.input !== undefined && usage.output !== undefined) usage.total = usage.input + usage.output;
  return usage;
}

export function mergeLiveUsage(prev?: TokenUsage, metrics?: TurnLiveMetrics): TokenUsage | undefined {
  if (!metrics || (metrics.input_tokens === undefined && metrics.output_tokens === undefined && metrics.total_tokens === undefined)) return prev;
  return mergeRunningUsage(prev, {
    input: metrics.input_tokens, output: metrics.output_tokens,
    cache_read: metrics.cache_read_tokens, total: metrics.total_tokens,
  });
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/u;
type Rec = Record<string, unknown>;
const rec = (v: unknown): Rec => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Rec) : {});
const list = (v: unknown): Rec[] => (Array.isArray(v) ? v.map(rec) : []);
const count = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0);
const nonneg = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : 0);
const optPos = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null);
const text = (v: unknown): string => (typeof v === 'string' ? v : '');

function parseSource(v: unknown): UsagePriceSource {
  return v === 'custom' || v === 'builtin' ? v : 'unpriced';
}

function parseRate(v: unknown): UsageRate | null {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
  const r: Rec = v as Rec;
  if (typeof r.input !== 'number' || typeof r.output !== 'number') return null;
  return {
    input: nonneg(r.input),
    output: nonneg(r.output),
    cache_read: nonneg(r.cache_read),
    cache_write: nonneg(r.cache_write),
  };
}

function parseSliceMap(v: unknown): Record<string, UsageSliceCell> {
  const out: Record<string, UsageSliceCell> = {};
  if (!v || typeof v !== 'object' || Array.isArray(v)) return out;
  for (const [k, raw] of Object.entries(v as Rec)) {
    const key: string = k.trim();
    if (!key) continue;
    const cell: Rec = rec(raw);
    out[key] = {
      tasks: count(cell.tasks),
      tokens: count(cell.tokens),
      cost_usd: nonneg(cell.cost_usd),
    };
  }
  return out;
}

function parseBreakdownRows(v: unknown): UsageBreakdownRow[] {
  return list(v)
    .filter((r: Rec) => Boolean(text(r.key) || text(r.title)))
    .map((r: Rec): UsageBreakdownRow => {
      const key: string = text(r.key) || text(r.title);
      const row: UsageBreakdownRow = {
        key,
        title: text(r.title) || key,
        tasks: count(r.tasks),
        tokens: count(r.tokens),
        input: count(r.input),
        cache: count(r.cache),
        cache_write: count(r.cache_write),
        output: count(r.output),
        untracked: count(r.untracked),
        cost_usd: nonneg(r.cost_usd),
        unpriced: count(r.unpriced),
        stopped: count(r.stopped),
        retried_ok: count(r.retried_ok),
        timed_tasks: count(r.timed_tasks),
        tps: optPos(r.tps),
        ttft_s: optPos(r.ttft_s),
      };
      const vendor: string = text(r.vendor);
      if (vendor) row.vendor = vendor;
      if (r.price_source !== undefined) row.price_source = parseSource(r.price_source);
      if (r.rate !== undefined) row.rate = parseRate(r.rate);
      if (Array.isArray(r.models)) row.models = parseBreakdownRows(r.models);
      return row;
    });
}

function parsePricingCatalog(v: unknown): UsagePricingItem[] {
  return list(v)
    .filter((r: Rec) => Boolean(text(r.key)))
    .map((r: Rec): UsagePricingItem => ({
      key: text(r.key),
      title: text(r.title) || text(r.key),
      vendor: text(r.vendor),
      tasks: count(r.tasks),
      tokens: count(r.tokens),
      cost_usd: nonneg(r.cost_usd),
      source: parseSource(r.source),
      rate: parseRate(r.rate),
      builtin_rate: parseRate(r.builtin_rate),
    }));
}

/** 一组数（一天、一段时间）：认不得、负的当 0 */
function figures(x: Rec): UsageFigures {
  return {
    tasks: count(x.tasks), topics: count(x.topics), tokens: count(x.tokens), input: count(x.input), cache: count(x.cache),
    output: count(x.output), untracked: count(x.untracked),
  };
}

function parseSpan(x: Rec): UsageSpan {
  const base: UsageSpan = {
    days: count(x.days),
    since: DATE_RE.test(text(x.since)) ? text(x.since) : '',
    ...figures(x),
    harnesses: list(x.harnesses).map((y: Rec): UsageHarness => ({
      title: text(y.title), tasks: count(y.tasks), tokens: count(y.tokens), input: count(y.input), cache: count(y.cache), untracked: count(y.untracked),
    })),
  };
  const hasRich: boolean =
    typeof x.cost_usd === 'number' ||
    Array.isArray(x.models) ||
    Array.isArray(x.providers) ||
    Array.isArray(x.harness_details);
  if (hasRich) {
    base.cache_write = count(x.cache_write);
    base.cost_usd = nonneg(x.cost_usd);
    base.unpriced = count(x.unpriced);
    base.stopped = count(x.stopped);
    base.retried_ok = count(x.retried_ok);
    base.timed_tasks = count(x.timed_tasks);
    base.tps = optPos(x.tps);
    base.ttft_s = optPos(x.ttft_s);
    base.models = parseBreakdownRows(x.models);
    base.providers = parseBreakdownRows(x.providers);
    base.harness_details = parseBreakdownRows(x.harness_details);
  }
  return base;
}

/** 快照 → 用量页；没有 history（旧 Covey）或一天都没有是 null */
export function usageFromSnapshot(u: unknown): UsageResponse | null {
  const top: Rec = rec(u);
  const h: Rec = rec(top.history);
  const detailsByDate = new Map<string, Rec>();
  if (Array.isArray(h.daily_details)) {
    for (const item of list(h.daily_details)) {
      const dt: string = text(item.date);
      if (DATE_RE.test(dt)) detailsByDate.set(dt, item);
    }
  }
  const days: UsageDay[] = list(h.days).filter((x: Rec) => DATE_RE.test(text(x.date)))
    .map((x: Rec): UsageDay => {
      const dt: string = text(x.date);
      const day: UsageDay = { date: dt, ...figures(x) };
      const detail: Rec | undefined = detailsByDate.get(dt);
      if (detail) {
        day.cache_write = count(detail.cache_write);
        day.cost_usd = nonneg(detail.cost_usd);
        day.unpriced = count(detail.unpriced);
        day.stopped = count(detail.stopped);
        day.retried_ok = count(detail.retried_ok);
        day.by_model = parseSliceMap(detail.by_model);
        day.by_provider = parseSliceMap(detail.by_provider);
        if (detail.by_provider_model && typeof detail.by_provider_model === 'object' && !Array.isArray(detail.by_provider_model)) {
          const pmOut: Record<string, Record<string, UsageSliceCell>> = {};
          for (const [pk, pmRaw] of Object.entries(detail.by_provider_model as Rec)) {
            const pClean: string = pk.trim();
            if (pClean) pmOut[pClean] = parseSliceMap(pmRaw);
          }
          day.by_provider_model = pmOut;
        }
        day.by_harness = parseSliceMap(detail.by_harness);
      }
      return day;
    });
  if (!days.length) return null;

  const spans: UsageSpan[] = [];
  const todayRec: Rec = rec(h.today);
  if (count(todayRec.days) > 0) {
    spans.push(parseSpan(todayRec));
  }
  for (const sRec of list(h.spans)) {
    const dCount: number = count(sRec.days);
    if (dCount > 0 && !spans.some((existing: UsageSpan) => existing.days === dCount)) {
      spans.push(parseSpan(sRec));
    }
  }

  const first: string = text(h.first);
  const out: UsageResponse = {
    at: typeof top.at === 'number' ? top.at : null,
    days,
    spans,
    first: DATE_RE.test(first) ? first : null,
  };
  if (Array.isArray(h.pricing_catalog)) {
    out.pricingCatalog = parsePricingCatalog(h.pricing_catalog);
  }
  return out;
}
