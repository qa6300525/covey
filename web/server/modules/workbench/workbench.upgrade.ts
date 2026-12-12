/* 数据约定 v39 / v71：版本与更新。Covey 推来的 settings 条目 upgrade（jsonb）理成页面要的形状，形状不对的字段当没有；
 * 发件 upgrade 的 payload 校验。纯函数，单测在 scripts/upgrade.test.mjs。 */
import { PIPELINE_MAX_BYTES, UPGRADE_ACTIONS, type DeliveryPipeline, type UpgradeAction, type UpgradeBlocker, type UpgradeChange, type UpgradeData, type UpgradeLast, type UpgradeRelease, type UpgradeRunning, type UpgradeWeb } from '@shared/api.interface';
import { cut, isObj, obj, seconds, str } from './workbench.util';

/** 正整数（提交数、行数这类），别的当 0：和 workbench.util.ts 的 count（非负）不同，0 也当没有 */
const count = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v > 0 ? v : 0);
/** 非负整数（分项计数允许为 0），缺失或非法返回 undefined */
const nonNeg = (v: unknown): number | undefined => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : undefined);

/** 列出来的新提交最多几个，升级输出最后几行最多几行，正式版本条目最多几条，结构化拦下项最多几条 */
export const UPGRADE_CHANGES = 20;
export const UPGRADE_TAIL = 20;
export const UPGRADE_RELEASES = 8;
export const UPGRADE_HIGHLIGHTS = 8;
export const UPGRADE_BREAKING = 4;
export const UPGRADE_BLOCKERS = 10;

function blockerOf(v: unknown): UpgradeBlocker | null {
  if (!isObj(v)) return null;
  const b: Record<string, unknown> = obj(v);
  const title: string = cut(b.title, 200);
  if (!title) return null;
  const code: string = cut(b.code, 48) || 'blocked';
  const detail: string = cut(b.detail, 300);
  const action: string = cut(b.action, 300);
  return {
    code,
    title,
    ...(detail ? { detail } : {}),
    ...(action ? { action } : {}),
  };
}

function blockersOf(v: unknown): UpgradeBlocker[] {
  return (Array.isArray(v) ? v : [])
    .map(blockerOf)
    .filter((b: UpgradeBlocker | null): b is UpgradeBlocker => b !== null)
    .slice(0, UPGRADE_BLOCKERS);
}

function webOf(v: unknown): UpgradeWeb | null {
  if (!isObj(v)) return null;
  const w: Record<string, unknown> = obj(v);
  return { kind: cut(w.kind, 20), current: w.current === true, manual: w.manual === true };
}

function runningOf(v: unknown): UpgradeRunning | null {
  if (!isObj(v)) return null;
  const r: Record<string, unknown> = obj(v);
  return { op_id: cut(r.op_id, 64), started_at: seconds(r.started_at), log: cut(r.log, 500) };
}

function lastOf(v: unknown): UpgradeLast | null {
  if (!isObj(v)) return null;
  const l: Record<string, unknown> = obj(v);
  const state: string = str(l.state);
  if (!state) return null;
  const tail: string[] = Array.isArray(l.tail) ? l.tail.filter((x: unknown) => typeof x === 'string').slice(-UPGRADE_TAIL).map((x: string) => x.slice(0, 400)) : [];
  const blockers: UpgradeBlocker[] = blockersOf(l.blockers);
  return {
    state: state.slice(0, 20),
    message: cut(l.message, 600),
    at: seconds(l.at),
    ...(str(l.release) ? { release: cut(l.release, 80) } : {}),
    ...(str(l.version) ? { version: cut(l.version, 48) } : {}),
    ...(str(l.log) ? { log: cut(l.log, 500) } : {}),
    ...(tail.length ? { tail } : {}),
    ...(blockers.length ? { blockers } : {}),
  };
}

function releaseOf(v: unknown): UpgradeRelease | null {
  if (!isObj(v)) return null;
  const r: Record<string, unknown> = obj(v);
  const version: string = cut(r.version, 48);
  if (!version) return null;
  const rawDate: string = str(r.date);
  const date: string = /^\d{4}-\d{2}-\d{2}$/u.test(rawDate) ? rawDate : '';
  const highlights: string[] = (Array.isArray(r.highlights) ? r.highlights : [])
    .filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0)
    .slice(0, UPGRADE_HIGHLIGHTS)
    .map((x: string) => cut(x, 200));
  const breaking: string[] = (Array.isArray(r.breaking) ? r.breaking : [])
    .filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0)
    .slice(0, UPGRADE_BREAKING)
    .map((x: string) => cut(x, 200));
  return {
    version,
    date,
    title: cut(r.title, 140),
    highlights,
    ...(breaking.length ? { breaking } : {}),
  };
}

function changeOf(v: unknown): UpgradeChange | null {
  if (!isObj(v)) return null;
  const c: Record<string, unknown> = obj(v);
  const sha: string = str(c.sha);
  if (!/^[0-9a-f]{4,40}$/u.test(sha)) return null;
  return { repo: cut(c.repo, 60), sha: sha.slice(0, 12), subject: cut(c.subject, 300), at: seconds(c.at) };
}

/** v92：交付进度原样带给页面（Covey 已经清过形状）；不是对象、没有 stages、或超过 PIPELINE_MAX_BYTES 就当没有 */
export function pipelineOf(v: unknown): DeliveryPipeline | undefined {
  if (!isObj(v) || !Array.isArray(obj(v).stages)) return undefined;
  return Buffer.byteLength(JSON.stringify(v), 'utf8') <= PIPELINE_MAX_BYTES ? (v as unknown as DeliveryPipeline) : undefined;
}

/** settings 条目 upgrade 的 data → 页面要的形状；不是对象、或连现网 release 都没有就是 undefined（页面不画「版本与更新」） */
export function upgradeOf(v: unknown): UpgradeData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const live: string = cut(d.live, 80);
  if (!live) return undefined;
  const changes: UpgradeChange[] = (Array.isArray(d.changes) ? d.changes : [])
    .map(changeOf)
    .filter((c: UpgradeChange | null): c is UpgradeChange => c !== null)
    .slice(0, UPGRADE_CHANGES);
  const releases: UpgradeRelease[] = (Array.isArray(d.releases) ? d.releases : [])
    .map(releaseOf)
    .filter((r: UpgradeRelease | null): r is UpgradeRelease => r !== null)
    .slice(0, UPGRADE_RELEASES);
  const liveVersion: string = cut(d.live_version, 48);
  const latestVersion: string = cut(d.latest_version, 48);
  const channel: string = cut(d.channel, 24);
  const coreCount: number | undefined = nonNeg(d.core_count);
  const extCount: number | undefined = nonNeg(d.ext_count);
  const webCount: number | undefined = nonNeg(d.web_count);
  const blockers: UpgradeBlocker[] = blockersOf(d.blockers);
  const pipeline: DeliveryPipeline | undefined = pipelineOf(d.pipeline);
  return {
    live,
    latest: cut(d.latest, 80),
    ...(liveVersion ? { live_version: liveVersion } : {}),
    ...(latestVersion ? { latest_version: latestVersion } : {}),
    ...(channel ? { channel } : {}),
    ...(releases.length ? { releases } : {}),
    available: d.available === true,
    bridge: d.bridge === true,
    web: webOf(d.web),
    count: Math.max(count(d.count), changes.length),
    ...(coreCount !== undefined ? { core_count: coreCount } : {}),
    ...(extCount !== undefined ? { ext_count: extCount } : {}),
    ...(webCount !== undefined ? { web_count: webCount } : {}),
    changes,
    checked_at: seconds(d.checked_at),
    checking: d.checking === true,
    error: cut(d.error, 600),
    blocked: cut(d.blocked, 600),
    ...(blockers.length ? { blockers } : {}),
    running: runningOf(d.running),
    last: lastOf(d.last),
    ...(pipeline ? { pipeline } : {}),
  };
}

/** v39：发件 upgrade：不带 topic_key、project_key，payload 只有 action（check 检查更新、run 全部更新） */
export function upgradeShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { action: UpgradeAction } | { error: string } {
  if (topicKey || projectKey) return { error: 'upgrade 不带 topic_key、project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'action')) return { error: 'upgrade 只有 action' };
  const action: string = str(payload.action);
  if (!(UPGRADE_ACTIONS as readonly string[]).includes(action)) return { error: 'upgrade 的 action 只能是 check 或 run' };
  return { action: action as UpgradeAction };
}
