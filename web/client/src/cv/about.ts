/* 设置页「关于本机」（只读，/settings/about，以及「更新与关于」下方折叠区）：
 * 只展示这台机器的 4 项实时状态：主机名、可用与不可用运行环境（含原因）、运行环境托管状态、已启用扩展。
 * 旧服务端若仍携带 groups/features 字段，解析层照常兼容但不上页面。纯函数，单测在 scripts/about.test.mjs。 */
import type {
  ProjectMemoryWaterlineDiag,
  ProjectMemoryWaterlineItem,
  SettingsAbout,
  SettingsAboutFeature,
  SettingsData,
  SettingsHostingStatus,
  SettingsWorkerHealth,
} from '@shared/api.interface';

/** 设置页里的独立兜底页签（无「更新」页时显示） */
export const ABOUT_TAB = { key: 'about', label: '关于本机' } as const;
export const ABOUT_TO = '/settings/about';

const strs = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x: unknown): x is string => typeof x === 'string') : []);
const pairs = (v: unknown): [string, string][] =>
  (Array.isArray(v) ? v.filter((x: unknown): x is [string, string] => Array.isArray(x) && typeof x[0] === 'string' && typeof x[1] === 'string') : []);

/** 设置条目里的 about：缺了或形状不对返回 null（旧 Covey 不推），缺的列表当空的 */
export function aboutOf(data: Pick<SettingsData, 'about'> | null | undefined): SettingsAbout | null {
  const a = data?.about as Partial<SettingsAbout> | undefined;
  if (!a || typeof a !== 'object') return null;
  if (!Array.isArray(a.harnesses) && !Array.isArray(a.features)) return null;
  const features: SettingsAboutFeature[] = Array.isArray(a.features)
    ? a.features
      .filter((f): f is SettingsAboutFeature => !!f && typeof f === 'object' && typeof f.name === 'string')
      .map((f) => ({ name: f.name, group: String(f.group ?? ''), good: String(f.good ?? ''), on: f.on === true, line: String(f.line ?? ''), switch: String(f.switch ?? '') }))
    : [];
  const out: SettingsAbout = {
    host: String(a.host ?? ''),
    harnesses: strs(a.harnesses),
    down: pairs(a.down),
    groups: pairs(a.groups),
    features,
    extensions: strs(a.extensions),
    state_dir: String(a.state_dir ?? ''),
  };
  const hosting = hostingOf(a.hosting);
  const projectMemory = projectMemoryOf(a.project_memory);
  return {
    ...out,
    ...(hosting ? { hosting } : {}),
    ...(projectMemory ? { project_memory: projectMemory } : {}),
  };
}

function waterlineItemsOf(raw: unknown): ProjectMemoryWaterlineItem[] {
  if (!Array.isArray(raw)) return [];
  const out: ProjectMemoryWaterlineItem[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const d = item as Partial<ProjectMemoryWaterlineItem>;
    const pid = typeof d.project_id === 'string' ? d.project_id.trim() : '';
    const name = typeof d.name === 'string' ? d.name.trim() : '';
    if (!pid && !name) continue;
    out.push({
      project_id: pid,
      name: name || pid,
      state: String(d.state ?? ''),
      active_entries: typeof d.active_entries === 'number' && Number.isFinite(d.active_entries) ? Math.max(0, Math.floor(d.active_entries)) : 0,
      ...(typeof d.limit === 'number' && Number.isFinite(d.limit) ? { limit: Math.max(0, Math.floor(d.limit)) } : {}),
      ...(typeof d.reason === 'string' && d.reason ? { reason: d.reason } : {}),
      bytes: typeof d.bytes === 'number' && Number.isFinite(d.bytes) ? Math.max(0, Math.floor(d.bytes)) : 0,
      updated_at: typeof d.updated_at === 'number' && Number.isFinite(d.updated_at) ? d.updated_at : 0,
      idle_days: typeof d.idle_days === 'number' && Number.isFinite(d.idle_days) ? Math.max(0, d.idle_days) : 0,
    });
  }
  return out;
}

/** W50 B5：解析 settings.about.project_memory 专项记忆水位只读诊断；形状不对或无标记项返回 null */
export function projectMemoryOf(raw: unknown): ProjectMemoryWaterlineDiag | null {
  if (!raw || typeof raw !== 'object') return null;
  const d = raw as Partial<ProjectMemoryWaterlineDiag>;
  const over = waterlineItemsOf(d.over_waterline);
  const archive = waterlineItemsOf(d.needs_archive);
  const overCount = typeof d.over_waterline_count === 'number' && Number.isFinite(d.over_waterline_count) ? Math.max(0, Math.floor(d.over_waterline_count)) : over.length;
  const archiveCount = typeof d.needs_archive_count === 'number' && Number.isFinite(d.needs_archive_count) ? Math.max(0, Math.floor(d.needs_archive_count)) : archive.length;
  const flaggedCount = typeof d.flagged_count === 'number' && Number.isFinite(d.flagged_count) ? Math.max(0, Math.floor(d.flagged_count)) : overCount + archiveCount;
  if (!flaggedCount && !over.length && !archive.length) return null;
  const th = d.thresholds && typeof d.thresholds === 'object' ? d.thresholds : { active_entries: 50, paused_days: 7 };
  return {
    thresholds: {
      active_entries: typeof th.active_entries === 'number' && Number.isFinite(th.active_entries) ? Math.max(0, Math.floor(th.active_entries)) : 50,
      paused_days: typeof th.paused_days === 'number' && Number.isFinite(th.paused_days) ? Math.max(0, th.paused_days) : 7,
    },
    scanned: typeof d.scanned === 'number' && Number.isFinite(d.scanned) ? Math.max(0, Math.floor(d.scanned)) : 0,
    over_waterline_count: overCount,
    needs_archive_count: archiveCount,
    flagged_count: flaggedCount,
    over_waterline: over,
    needs_archive: archive,
  };
}

/** W50 B3：规范化 settings.worker_health（后端推送数组，兼容旧对象形态），仅返回异常/退避中的后台服务 */
export function degradedWorkersOf(raw: unknown): SettingsWorkerHealth[] {
  if (!raw) return [];
  const list: unknown[] = Array.isArray(raw)
    ? raw
    : typeof raw === 'object'
      ? Object.entries(raw as Record<string, unknown>).map(([k, v]) => (
        v && typeof v === 'object' ? { name: k, ...(v as Record<string, unknown>) } : null
      ))
      : [];
  const out: SettingsWorkerHealth[] = [];
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const d = item as Partial<SettingsWorkerHealth>;
    const state = String(d.state ?? '');
    const consecutive = typeof d.consecutive_failures === 'number' && Number.isFinite(d.consecutive_failures) ? Math.max(0, Math.floor(d.consecutive_failures)) : 0;
    if (state === 'ok' && consecutive <= 0) continue;
    const name = typeof d.name === 'string' && d.name.trim() ? d.name.trim() : '后台服务';
    out.push({
      name,
      state: state === 'ok' ? 'ok' : 'retrying',
      consecutive_failures: consecutive,
      total_failures: typeof d.total_failures === 'number' && Number.isFinite(d.total_failures) ? Math.max(0, Math.floor(d.total_failures)) : consecutive,
      backoff_seconds: typeof d.backoff_seconds === 'number' && Number.isFinite(d.backoff_seconds) ? Math.max(0, Math.floor(d.backoff_seconds)) : 0,
      last_error: typeof d.last_error === 'string' ? d.last_error.trim() : '',
      last_failed_at: typeof d.last_failed_at === 'number' && Number.isFinite(d.last_failed_at) ? d.last_failed_at : null,
      last_started_at: typeof d.last_started_at === 'number' && Number.isFinite(d.last_started_at) ? d.last_started_at : null,
    });
  }
  return out;
}

/** W50 B3：单条降级后台服务的可读中文摘要 */
export function workerHealthLine(w: SettingsWorkerHealth): string {
  const st = w.state === 'retrying' ? '退避重试中' : w.state;
  const parts: string[] = [st];
  if (w.consecutive_failures > 0) parts.push(`连续失败 ${w.consecutive_failures} 次`);
  if (w.backoff_seconds > 0) parts.push(`退避 ${w.backoff_seconds} 秒`);
  if (w.last_error) parts.push(w.last_error);
  return parts.join(' · ');
}

/** 运行环境托管那一行：形状不对或没写的不画（旧服务端没有这一项） */
export function hostingOf(raw: unknown): SettingsHostingStatus | null {
  const h = raw as Partial<SettingsHostingStatus> | undefined;
  if (!h || typeof h !== 'object' || typeof h.summary !== 'string' || !h.summary.trim()) return null;
  const status: SettingsHostingStatus['status'] = h.status && h.status in HOSTING_WORD ? h.status : 'unknown';
  return { status, summary: h.summary, next: String(h.next ?? '') };
}

/** 一行字里的部署参数名（大写下划线，可带 =值）切出来放等宽字；其余照原样 */
export function codeParts(text: string): { code: boolean; text: string }[] {
  const out: { code: boolean; text: string }[] = [];
  const re = /[A-Z][A-Z0-9]*_[A-Z0-9_]+(?:=[^\s、，,。；）)]+)?/g;
  let at = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > at) out.push({ code: false, text: text.slice(at, i) });
    out.push({ code: true, text: m[0] });
    at = i + m[0].length;
  }
  if (at < text.length) out.push({ code: false, text: text.slice(at) });
  return out;
}

/** 运行环境托管那一行的小标签：正常不写字，只在要人管时写 */
export const HOSTING_WORD: Readonly<Record<'ok' | 'warn' | 'fail' | 'unknown', { word: string; tone: string }>> = {
  ok: { word: '正常', tone: 'tone-result' },
  warn: { word: '要留意', tone: 'tone-waiting' },
  fail: { word: '没装好', tone: 'tone-stopped' },
  unknown: { word: '没核实', tone: 'tone-waiting' },
};
