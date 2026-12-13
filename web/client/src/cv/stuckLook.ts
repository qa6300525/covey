/**
 * B1（1b95e8f5）：疑似卡死橙色只读提示与 stuck_look 只读诊断解析。
 * 约定：疑似卡死只是提示，绝不提供自动或一键杀进程按钮。
 */
import type {
  SnapshotTopic,
  StuckLookOverviewItem,
  StuckLookOverviewResult,
  StuckLookResult,
  StuckLookTopicResult,
} from '@shared/api.interface';
import { progressNote } from './topicText';

export function isTopicStuck(t: Pick<SnapshotTopic, 'tone' | 'progress'> | null | undefined): boolean {
  if (!t) return false;
  if (t.progress?.stopping) return false;
  return t.tone === 'stuck' || t.progress?.maybe_stuck === true;
}

export function canStuckLook(ops: readonly string[] | null | undefined): boolean {
  return Array.isArray(ops) && ops.includes('stuck_look');
}

export function formatStuckBannerSummary(
  t: Pick<SnapshotTopic, 'tone' | 'progress' | 'updated_at'>,
  now: number,
): string {
  const note = progressNote(t.progress, now);
  if (note.stuck && note.text) return note.text;
  const lastAt: number = t.progress?.last_activity_at ?? t.updated_at;
  const mins: number = Math.max(1, Math.round(Math.max(0, now - lastAt) / 60));
  const wait: string = mins < 60
    ? `${mins} 分钟`
    : mins % 60 === 0
      ? `${Math.floor(mins / 60)} 小时`
      : `${Math.floor(mins / 60)} 小时 ${mins % 60} 分钟`;
  const cmdPrefix: string = t.progress?.command ? '在等命令返回，' : '';
  return `${cmdPrefix}${wait}没有动静，可能卡住了`;
}

export function formatQuietShort(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec) || sec < 0) return '动静时间未知';
  const s: number = Math.floor(sec);
  if (s < 60) return `${s} 秒无新动静`;
  const m: number = Math.floor(s / 60);
  if (m < 60) return `${m} 分钟无新动静`;
  const h: number = Math.floor(m / 60);
  const rem: number = m % 60;
  return rem > 0 ? `${h} 小时 ${rem} 分无新动静` : `${h} 小时无新动静`;
}

export function formatElapsedShort(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec) || sec < 0) return '';
  const s: number = Math.floor(sec);
  if (s < 60) return `已运行 ${s} 秒`;
  const m: number = Math.floor(s / 60);
  if (m < 60) return `已运行 ${m} 分钟`;
  const h: number = Math.floor(m / 60);
  const rem: number = m % 60;
  return rem > 0 ? `已运行 ${h} 小时 ${rem} 分` : `已运行 ${h} 小时`;
}

function asStr(v: unknown): string {
  return typeof v === 'string' ? v : '';
}

function asNum(v: unknown, fallback = 0): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : fallback;
}

export function parseStuckLookResult(raw: string | null | undefined): StuckLookResult | null {
  if (!raw || typeof raw !== 'string') return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const o = parsed as Record<string, unknown>;
  if (o.mode === 'topic') {
    const verdict: string = asStr(o.verdict).trim();
    if (!verdict) return null;
    const lines: string[] = Array.isArray(o.lines)
      ? o.lines.filter((x): x is string => typeof x === 'string' && x.trim().length > 0)
      : [];
    const out: StuckLookTopicResult = {
      mode: 'topic',
      topic_key: asStr(o.topic_key) || undefined,
      job_id: typeof o.job_id === 'number' || typeof o.job_id === 'string' ? o.job_id : null,
      status: asStr(o.status),
      ended: o.ended === true ? true : undefined,
      verdict,
      lines,
      quiet_seconds: typeof o.quiet_seconds === 'number' && Number.isFinite(o.quiet_seconds) ? o.quiet_seconds : null,
      runner: typeof o.runner === 'boolean' ? o.runner : undefined,
      detached: typeof o.detached === 'boolean' ? o.detached : undefined,
      process_count: typeof o.process_count === 'number' && Number.isFinite(o.process_count) ? o.process_count : undefined,
      log_quiet: typeof o.log_quiet === 'number' && Number.isFinite(o.log_quiet) ? o.log_quiet : null,
      checked_at: asNum(o.checked_at, 0),
    };
    return out;
  }
  if (o.mode === 'overview') {
    const rawItems: unknown[] = Array.isArray(o.items) ? o.items : [];
    const items: StuckLookOverviewItem[] = rawItems
      .filter((x): x is Record<string, unknown> => !!x && typeof x === 'object' && !Array.isArray(x))
      .map((x): StuckLookOverviewItem => ({
        job_id: typeof x.job_id === 'number' || typeof x.job_id === 'string' ? x.job_id : null,
        key: asStr(x.key),
        topic_id: asStr(x.topic_id),
        status: asStr(x.status),
        phase: asStr(x.phase),
        elapsed_seconds: asNum(x.elapsed_seconds, 0),
        quiet_seconds: typeof x.quiet_seconds === 'number' && Number.isFinite(x.quiet_seconds) ? x.quiet_seconds : null,
        last_activity_at: typeof x.last_activity_at === 'number' && Number.isFinite(x.last_activity_at) ? x.last_activity_at : null,
        last_activity: asStr(x.last_activity),
        maybe_stuck: x.maybe_stuck === true,
        command: x.command && typeof x.command === 'object' ? (x.command as StuckLookOverviewItem['command']) : null,
        over_24h: x.over_24h === true,
        runner_alive: typeof x.runner_alive === 'boolean' ? x.runner_alive : null,
      }));
    const out: StuckLookOverviewResult = {
      mode: 'overview',
      running_count: asNum(o.running_count, items.length),
      maybe_stuck_count: asNum(o.maybe_stuck_count, items.filter((i) => i.maybe_stuck).length),
      command_silent_count: asNum(o.command_silent_count, 0),
      over_24h_count: asNum(o.over_24h_count, items.filter((i) => i.over_24h).length),
      stuck_after_seconds: asNum(o.stuck_after_seconds, 1800),
      checked_at: asNum(o.checked_at, 0),
      items,
    };
    return out;
  }
  return null;
}
