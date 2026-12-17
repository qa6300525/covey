/** 专项进展单独按需读取。摘要只带选中的两条，不含历史、原文和布局。 */
export interface ProgressMetric {
  name: string;
  value: number;
  unit: string;
  basis: string;
}
export interface ProgressLink {
  id: string;
  kind: '演进' | '回退' | '另试' | '沿用';
  part: string;
}
interface Fact {
  id: string;
  title: string;
  group: string;
  result: string;
  topic_key: string;
  job_id: string;
  metrics: ProgressMetric[];
  choice: string;
  reason?: string;
}
export interface ProgressCard extends Fact {
  sources: string[];
}
export interface ProgressSummary {
  current: ProgressCard | null;
  focus: ProgressCard | null;
  revision: string;
  total: number;
  next: string;
  gap: string;
  gap_topic: string;
}
export interface ProgressDecision {
  job_id: string;
  at: number;
  choice: string;
  reason: string;
  next: string;
  parents: ProgressLink[];
}
export interface ProgressNode extends Fact {
  outcome: 'done' | 'failed' | 'cancelled';
  at: number;
  seq?: number;
  next?: string;
  evidence: string;
  corrects: string;
  parents: ProgressLink[];
  history: ProgressDecision[];
  history_count: number;
}
export interface ProgressResponse {
  revision: string;
  nodes: ProgressNode[];
}

const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const text = (v: unknown): v is string => typeof v === 'string';
const validId = (v: unknown): v is string => text(v) && /^p\d{1,18}\.[1-4]$/.test(v);
function fact(v: unknown): v is Record<string, unknown> {
  return record(v) && validId(v.id) && v.id.split('.')[0] === `p${String(v.job_id)}` &&
    [v.title, v.group, v.result, v.topic_key, v.job_id, v.choice].every(text) &&
    (v.reason === undefined || text(v.reason)) && Array.isArray(v.metrics) && v.metrics.length <= 4 &&
    v.metrics.every((m: unknown) => record(m) && [m.name, m.unit, m.basis].every(text) && !!m.basis && Number.isFinite(m.value));
}
function links(v: unknown): boolean {
  return Array.isArray(v) && v.length <= 6 && v.every((p: unknown) => record(p) && validId(p.id) &&
    text(p.part) && text(p.kind) && ['演进', '沿用', '回退', '另试'].includes(p.kind));
}
function card(v: unknown): boolean {
  return v === null || (fact(v) && Array.isArray(v.sources) && v.sources.every(text));
}
export function isProgressSummary(v: unknown): v is ProgressSummary {
  return record(v) && text(v.revision) && /^[a-f0-9]{16}$/.test(v.revision) && Number.isSafeInteger(v.total) &&
    card(v.current) && card(v.focus) && [v.next, v.gap, v.gap_topic].every(text);
}
export function isProgressNode(v: unknown): v is ProgressNode {
  return fact(v) && links(v.parents) && text(v.evidence) && text(v.corrects) && text(v.outcome) &&
    (v.next === undefined || text(v.next)) && Number.isFinite(v.at) && Number.isSafeInteger(v.history_count) &&
    Array.isArray(v.history) && v.history.every((d: unknown) => record(d) && links(d.parents) && Number.isFinite(d.at) &&
      [d.job_id, d.choice, d.reason, d.next].every(text));
}
