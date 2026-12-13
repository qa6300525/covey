/**
 * B5：专项记忆水位只读诊断（读 settings.project_memory_health）。
 * 后端口径见 covey/core/project_memory.py diagnose_waterline：
 * - over_waterline：活跃专项有效记忆条数 > active_entries（默认 50）
 * - needs_archive：已结束或暂停 >= paused_days（默认 7）天仍留未归档有效记忆
 */
import type {
  SettingsProjectMemoryArchiveItem,
  SettingsProjectMemoryHealth,
  SettingsProjectMemoryWaterlineItem,
} from '@shared/api.interface';

export const DEFAULT_ACTIVE_LIMIT = 50;
export const DEFAULT_PAUSED_DAYS = 7;

export interface ProjectMemoryHealthRow {
  kind: 'over_waterline' | 'needs_archive';
  projectId: string;
  name: string;
  href: string;
  badge: string;
  detail: string;
}

export interface ProjectMemoryHealthView {
  tone: 'ok' | 'warn';
  scanned: number;
  flaggedCount: number;
  overCount: number;
  archiveCount: number;
  activeLimit: number;
  pausedDays: number;
  headline: string;
  summary: string;
  thresholdNote: string;
  overRows: ProjectMemoryHealthRow[];
  archiveRows: ProjectMemoryHealthRow[];
}

export function formatMemoryBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function archiveReasonText(item: Pick<SettingsProjectMemoryArchiveItem, 'reason' | 'idle_days'>): string {
  if (item.reason === 'done') return '已结束未归档';
  if (item.reason === 'long_paused') {
    const days: string = Number.isFinite(item.idle_days) && item.idle_days > 0
      ? (Number.isInteger(item.idle_days) ? String(item.idle_days) : item.idle_days.toFixed(1))
      : String(DEFAULT_PAUSED_DAYS);
    return `已暂停 ${days} 天未归档`;
  }
  return '待归档';
}

function projectHref(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`;
}

function formatOverRow(item: SettingsProjectMemoryWaterlineItem, fallbackLimit: number): ProjectMemoryHealthRow {
  const limit: number = Number.isFinite(item.limit) && item.limit > 0 ? item.limit : fallbackLimit;
  const size: string = formatMemoryBytes(item.bytes);
  return {
    kind: 'over_waterline',
    projectId: item.project_id,
    name: item.name || item.project_id,
    href: projectHref(item.project_id),
    badge: '超水位',
    detail: `${item.active_entries} / ${limit} 条 · ${size}`,
  };
}

function formatArchiveRow(item: SettingsProjectMemoryArchiveItem): ProjectMemoryHealthRow {
  const size: string = formatMemoryBytes(item.bytes);
  return {
    kind: 'needs_archive',
    projectId: item.project_id,
    name: item.name || item.project_id,
    href: projectHref(item.project_id),
    badge: '待归档',
    detail: `${archiveReasonText(item)} · ${item.active_entries} 条 · ${size}`,
  };
}

export function summarizeProjectMemoryHealth(
  health: SettingsProjectMemoryHealth | null | undefined,
): ProjectMemoryHealthView | null {
  if (!health || typeof health !== 'object') return null;
  const scanned: number = Number.isFinite(health.scanned) ? Math.max(0, Math.floor(health.scanned)) : 0;
  if (scanned <= 0) return null;

  const activeLimit: number = Number.isFinite(health.thresholds?.active_entries) && (health.thresholds?.active_entries ?? 0) > 0
    ? Math.floor(health.thresholds!.active_entries!)
    : DEFAULT_ACTIVE_LIMIT;
  const pausedDays: number = Number.isFinite(health.thresholds?.paused_days) && (health.thresholds?.paused_days ?? 0) > 0
    ? health.thresholds!.paused_days!
    : DEFAULT_PAUSED_DAYS;

  const overList: SettingsProjectMemoryWaterlineItem[] = Array.isArray(health.over_waterline) ? health.over_waterline : [];
  const archiveList: SettingsProjectMemoryArchiveItem[] = Array.isArray(health.needs_archive) ? health.needs_archive : [];
  const overCount: number = Number.isFinite(health.over_waterline_count) ? Math.max(0, Math.floor(health.over_waterline_count)) : overList.length;
  const archiveCount: number = Number.isFinite(health.needs_archive_count) ? Math.max(0, Math.floor(health.needs_archive_count)) : archiveList.length;
  const flaggedCount: number = Number.isFinite(health.flagged_count)
    ? Math.max(0, Math.floor(health.flagged_count))
    : overCount + archiveCount;

  const tone: 'ok' | 'warn' = flaggedCount > 0 ? 'warn' : 'ok';
  const headline: string = tone === 'warn' ? `专项记忆水位提醒（${flaggedCount} 项）` : '专项记忆水位正常';

  const parts: string[] = [`已查 ${scanned} 个专项`];
  if (tone === 'warn') {
    if (overCount > 0) parts.push(`超水位 ${overCount} 个`);
    if (archiveCount > 0) parts.push(`待归档 ${archiveCount} 个`);
  } else {
    parts.push(`均在 ${activeLimit} 条水位线以内，无待归档项`);
  }

  const pausedLabel: string = Number.isInteger(pausedDays) ? String(pausedDays) : pausedDays.toFixed(1);
  return {
    tone,
    scanned,
    flaggedCount,
    overCount,
    archiveCount,
    activeLimit,
    pausedDays,
    headline,
    summary: parts.join(' · '),
    thresholdNote: `只读诊断阈值：活跃专项 > ${activeLimit} 条，已结束或暂停 ≥ ${pausedLabel} 天未归档（不自动改写记忆文件）`,
    overRows: overList.map((item) => formatOverRow(item, activeLimit)),
    archiveRows: archiveList.map(formatArchiveRow),
  };
}
