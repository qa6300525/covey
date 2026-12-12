// v26：Covey 推的用量快照（sync_state name='usage' 的 data）里按天的那部分（history）→ /api/usage 的 UsageResponse。
// v51：用量明细（sync_state name='usage_detail'）→ /api/usage/detail 的 UsageDetailResponse。
// 纯函数，服务端用，scripts/usage.test.mjs 直接测。
import type {
  UsageDay, UsageDetailDay, UsageDetailResponse, UsageFigures, UsageHarness, UsageModelCell, UsageModelRef, UsageProjectRef, UsageResponse,
  UsageSpan, UsageTopicCell, UsageTopicRef,
} from './api.interface';

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/u;
type Rec = Record<string, unknown>;
const rec = (v: unknown): Rec => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Rec) : {});
const list = (v: unknown): Rec[] => (Array.isArray(v) ? v.map(rec) : []);
const count = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0);
const text = (v: unknown): string => (typeof v === 'string' ? v : '');

/** 一组数（一天、一段时间）：认不得、负的当 0 */
function figures(x: Rec): UsageFigures {
  return {
    tasks: count(x.tasks), topics: count(x.topics), tokens: count(x.tokens), input: count(x.input), cache: count(x.cache),
    output: count(x.output), untracked: count(x.untracked),
  };
}

/** 快照 → 用量页；没有 history（旧 Covey）或一天都没有是 null */
export function usageFromSnapshot(u: unknown): UsageResponse | null {
  const top: Rec = rec(u);
  const h: Rec = rec(top.history);
  const days: UsageDay[] = list(h.days).filter((x: Rec) => DATE_RE.test(text(x.date)))
    .map((x: Rec): UsageDay => ({ date: text(x.date), ...figures(x) }));
  if (!days.length) return null;
  const spans: UsageSpan[] = list(h.spans).filter((x: Rec) => count(x.days) > 0).map((x: Rec): UsageSpan => ({
    days: count(x.days), since: DATE_RE.test(text(x.since)) ? text(x.since) : '', ...figures(x),
    harnesses: list(x.harnesses).map((y: Rec): UsageHarness => ({
      title: text(y.title), tasks: count(y.tasks), tokens: count(y.tokens), input: count(y.input), cache: count(y.cache), untracked: count(y.untracked),
    })),
  }));
  const first: string = text(h.first);
  return { at: typeof top.at === 'number' ? top.at : null, days, spans, first: DATE_RE.test(first) ? first : null };
}

const KINDS: readonly string[] = ['topic', 'butler', 'lead', 'proxy'];
const nat = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : -1);

/** 一天里的一格：第一项是下标（要落在 size 里），后面几项是数（认不得当 0）；下标不对的整格丢掉 */
function cells<T extends number[]>(v: unknown, size: number, width: number): T[] {
  if (!Array.isArray(v)) return [];
  return v.flatMap((c: unknown): T[] => {
    if (!Array.isArray(c)) return [];
    const at: number = nat(c[0]);
    if (at < 0 || at >= size) return [];
    return [[at, ...Array.from({ length: width - 1 }, (_: unknown, i: number) => count(c[i + 1]))] as T];
  });
}

/** 用量明细快照 → 用量页；旧 Covey 没推、或一天都没有是 null */
export function usageDetailFromSnapshot(u: unknown): UsageDetailResponse | null {
  const top: Rec = rec(u);
  const topics: UsageTopicRef[] = list(top.topics).map((x: Rec): UsageTopicRef => ({
    key: text(x.key), label: text(x.label), title: text(x.title),
    kind: (KINDS.includes(text(x.kind)) ? text(x.kind) : 'topic') as UsageTopicRef['kind'], project: text(x.project),
  }));
  const models: UsageModelRef[] = list(top.models).map((x: Rec): UsageModelRef => ({
    harness: text(x.harness), harness_title: text(x.harness_title) || text(x.harness), name: text(x.name),
  }));
  const projects: UsageProjectRef[] = list(top.projects).filter((x: Rec) => text(x.id)).map((x: Rec): UsageProjectRef => ({ id: text(x.id), title: text(x.title) }));
  const days: UsageDetailDay[] = list(top.days).filter((x: Rec) => DATE_RE.test(text(x.date))).map((x: Rec): UsageDetailDay => ({
    date: text(x.date), ...figures(x),
    t: cells<UsageTopicCell>(x.t, topics.length, 3), m: cells<UsageModelCell>(x.m, models.length, 5),
  }));
  if (!days.length) return null;
  const first: string = text(top.first);
  return { at: typeof top.at === 'number' ? top.at : null, days, first: DATE_RE.test(first) ? first : null, topics, models, projects };
}
