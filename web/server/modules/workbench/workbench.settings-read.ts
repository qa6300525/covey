/** 设置类条目的读（sync_state 里 Covey 推来的一行一个）：用量、主目录文件、设置、记忆、版本与更新、额度、周期任务、整理专项的建议、编号总账 */
import { sql } from 'drizzle-orm';
import type {
  BrowserData,
  BrowserResponse,
  HomeFiles,
  HomeFilesResponse,
  MainMemoryData,
  MainMemoryResponse,
  MemoryKeyResponse,
  PluginDetailData,
  PluginDetailResponse,
  PluginDirtyLogItem,
  PluginDirtyResponse,
  PluginIndexData,
  PluginIndexResponse,
  QuotaData,
  QuotaResponse,
  SchedulesData,
  SchedulesResponse,
  SettingsResponse,
  TidyResponse,
  TopicLedgerResponse,
  UpgradeData,
  UpgradeResponse,
  UsageDetailResponse,
  UsageReportResponse,
  UsageResponse,
} from '@shared/api.interface';
import { ledgerOf } from '@shared/topicLedger';
import { usageDetailFromSnapshot, usageFromSnapshot } from '@shared/usage';
import type { Executes } from './workbench.guard';
import { quotaOf } from './workbench.quota';
import { browserOf } from './workbench.browser';
import { schedulesOf } from './workbench.schedules';
import { upgradeOf } from './workbench.upgrade';
import { asRows, nodeStateName, obj, str } from './workbench.util';
import { canHold, pressureNow, waitFor } from './workbench.wake';

/** 跨实例场景下 /api/plugins/dirty 长轮询的数据库兜底检查间隔（同实例由 wake('plugin_dirty') 毫秒唤醒） */
const PLUGIN_DIRTY_STEP_MS = 500;

export interface PluginDirtySnapshot {
  rev: string;
  index_rev: string;
  dirty_revs: Record<string, number>;
  badge_revs: Record<string, number>;
  badge_sig: string;
  dirty_logs: Record<string, PluginDirtyLogItem[]>;
  at: string;
}

interface ParsedDirtySince {
  dirtyRevs: Record<string, number>;
  badgeSig: string;
}

function parseDirtySince(since: string): ParsedDirtySince | null {
  const raw = since.trim();
  if (!raw) return null;
  let dirtyPart = raw;
  let badgeSig = '';
  const badgeIdx = raw.indexOf('|b:');
  if (badgeIdx >= 0) {
    dirtyPart = raw.slice(0, badgeIdx);
    badgeSig = raw.slice(badgeIdx + 3);
  } else if (raw.startsWith('b:')) {
    dirtyPart = '';
    badgeSig = raw.slice(2);
  }
  const dirtyRevs: Record<string, number> = {};
  if (dirtyPart.startsWith('d:')) {
    for (const seg of dirtyPart.slice(2).split(';')) {
      const eq = seg.lastIndexOf('=');
      if (eq <= 0) continue;
      const k = seg.slice(0, eq);
      const n = Number(seg.slice(eq + 1));
      if (k && Number.isFinite(n) && n > 0) dirtyRevs[k] = Math.floor(n);
    }
  }
  return { dirtyRevs, badgeSig };
}

function normalizeDirtyLog(raw: unknown): PluginDirtyLogItem[] {
  if (!Array.isArray(raw)) return [];
  const out: PluginDirtyLogItem[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as { rev?: unknown; chats?: unknown; all?: unknown };
    const rev = typeof rec.rev === 'number' && Number.isFinite(rec.rev) && rec.rev > 0 ? Math.floor(rec.rev) : 0;
    if (!rev) continue;
    const chats: string[] = [];
    if (Array.isArray(rec.chats)) {
      const seen = new Set<string>();
      for (const cid of rec.chats) {
        const s = str(cid);
        if (s && s.length <= 128 && !seen.has(s)) {
          seen.add(s);
          chats.push(s);
          if (chats.length >= 32) break;
        }
      }
    }
    out.push({
      rev,
      ...(chats.length ? { chats } : {}),
      ...(rec.all === true ? { all: true } : {}),
    });
  }
  out.sort((a, b) => a.rev - b.rev);
  return out;
}

function dirtyDeltaFields(
  latest: PluginDirtySnapshot,
  since: string,
): Pick<PluginDirtyResponse, 'chat_ids' | 'chat_ids_by_entry' | 'badge_changed' | 'badge_revs' | 'full_refresh'> {
  const baseBadgeRevs = Object.keys(latest.badge_revs).length ? { badge_revs: latest.badge_revs } : {};
  const parsed = parseDirtySince(since);
  if (!parsed) {
    return {
      chat_ids: [],
      chat_ids_by_entry: {},
      badge_changed: false,
      full_refresh: false,
      ...baseBadgeRevs,
    };
  }
  const badgeChanged = latest.badge_sig !== parsed.badgeSig;
  const allChats = new Set<string>();
  const byEntry: Record<string, string[]> = {};
  let fullRefresh = false;
  for (const [k, curRev] of Object.entries(latest.dirty_revs)) {
    const prevRev = parsed.dirtyRevs[k] ?? 0;
    if (curRev <= prevRev) continue;
    const logs = latest.dirty_logs[k] ?? [];
    if (prevRev <= 0 || !logs.length || logs[0].rev > prevRev + 1) {
      fullRefresh = true;
      continue;
    }
    const relevant = logs.filter((ev) => ev.rev > prevRev && ev.rev <= curRev);
    if (!relevant.length || relevant.some((ev) => ev.all === true)) {
      fullRefresh = true;
      continue;
    }
    const entryChats: string[] = [];
    const seen = new Set<string>();
    for (const ev of relevant) {
      for (const cid of ev.chats ?? []) {
        if (!seen.has(cid)) {
          seen.add(cid);
          entryChats.push(cid);
          allChats.add(cid);
        }
      }
    }
    byEntry[k] = entryChats;
  }
  return {
    chat_ids: Array.from(allChats),
    chat_ids_by_entry: byEntry,
    badge_changed: badgeChanged,
    full_refresh: fullRefresh,
    ...baseBadgeRevs,
  };
}

/** 从 plugin:index 快照提取全部工作台入口的 dirty_rev、角标签名、增量变更日志与稳定签名 */
export function extractPluginDirty(idx: PluginIndexResponse | null): PluginDirtySnapshot {
  const dirtyRevs: Record<string, number> = {};
  const badgeRevs: Record<string, number> = {};
  const badgeTokens: Record<string, string> = {};
  const dirtyLogs: Record<string, PluginDirtyLogItem[]> = {};
  const items = Array.isArray(idx?.data?.items) ? idx.data.items : [];
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const pid = str((item as { id?: unknown }).id);
    if (!pid) continue;
    const entries = (item as { workbench?: unknown }).workbench;
    if (!Array.isArray(entries)) continue;
    for (const entry of entries) {
      if (!entry || typeof entry !== 'object') continue;
      const rec = entry as {
        entry_id?: unknown;
        id?: unknown;
        dirty_rev?: unknown;
        badge_rev?: unknown;
        badge?: unknown;
        dirty_log?: unknown;
      };
      const eid = str(rec.entry_id ?? rec.id);
      if (!eid) continue;
      const key = `${pid}/${eid}`;
      const rawRev = rec.dirty_rev;
      if (typeof rawRev === 'number' && Number.isFinite(rawRev) && rawRev > 0) {
        dirtyRevs[key] = Math.floor(rawRev);
      }
      const rawBadgeRev = rec.badge_rev;
      const bRev = typeof rawBadgeRev === 'number' && Number.isFinite(rawBadgeRev) && rawBadgeRev > 0 ? Math.floor(rawBadgeRev) : 0;
      if (bRev > 0) badgeRevs[key] = bRev;
      const bObj = rec.badge && typeof rec.badge === 'object' ? (rec.badge as { text?: unknown; tone?: unknown }) : null;
      const bText = bObj ? str(bObj.text) : '';
      const bTone = bObj ? str(bObj.tone) : '';
      if (bRev > 0 || bText || bTone) {
        badgeTokens[key] = `${bRev}:${encodeURIComponent(bText)}:${bTone}`;
      }
      const logs = normalizeDirtyLog(rec.dirty_log);
      if (logs.length) dirtyLogs[key] = logs;
    }
  }
  const indexRev = idx?.rev ?? '';
  const dirtySig = Object.keys(dirtyRevs)
    .sort()
    .map((k) => `${k}=${dirtyRevs[k]}`)
    .join(';');
  const badgeSig = Object.keys(badgeTokens)
    .sort()
    .map((k) => `${k}=${badgeTokens[k]}`)
    .join(';');
  const baseRev = dirtySig ? `d:${dirtySig}` : indexRev ? `i:${indexRev}` : '';
  const rev = badgeSig ? (baseRev ? `${baseRev}|b:${badgeSig}` : `b:${badgeSig}`) : baseRev;
  return { rev, index_rev: indexRev, dirty_revs: dirtyRevs, badge_revs: badgeRevs, badge_sig: badgeSig, dirty_logs: dirtyLogs, at: idx?.at ?? '' };
}

/** 设置类条目的读：门面类（workbench.query.service.ts）转过来 */
export class SettingsReads {
  private readonly db: Executes;

  constructor(db: Executes) {
    this.db = db;
  }

  /** v15：本周用量快照（sync_state name='usage'）的 data；没有是 null */
  private usageSnapshot(): Promise<Record<string, unknown> | null> {
    return this.snapshotData('usage');
  }

  /** v26：用量页：Covey 推的按天用量；没收到过、或 Covey 还不推按天的是 null */
  async usage(): Promise<UsageResponse | null> {
    const u: Record<string, unknown> | null = await this.usageSnapshot();
    return u ? usageFromSnapshot(u) : null;
  }

  /** v51：用量页的用量明细（每天按话题、按模型拆开）；Covey 还没推过是 null */
  async usageDetail(): Promise<UsageDetailResponse | null> {
    const u: Record<string, unknown> | null = await this.snapshotData('usage_detail');
    return u ? usageDetailFromSnapshot(u) : null;
  }

  /** v99：用量战报，Covey 推的 latest.json 原样给（源头已只留白名单字段，app/panels/usage_report.py）；没推过或没有 periods 是 null */
  async usageReport(): Promise<UsageReportResponse | null> {
    const d: Record<string, unknown> | null = await this.snapshotData('usage_report');
    return d && d.periods && typeof d.periods === 'object' ? (d as unknown as UsageReportResponse) : null;
  }

  /** v52：主目录的文件（设置条目 key home_files：AGENTS.md 全文、快照、仓库预览）；Covey 没推过是 null */
  async homeFiles(): Promise<HomeFilesResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'home_files'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as HomeFiles, at: str(o.at) };
  }

  /** v7：设置快照；没收到过是 null */
  async settings(node = ''): Promise<SettingsResponse | null> {
    const name: string = nodeStateName('settings', node);
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data) return null;
    return { rev: str(o.rev), data: o.data as SettingsResponse['data'], at: str(o.at) };
  }

  /** v37：主记忆（设置条目 key memory）；Covey 还没推过是 null */
  async memory(): Promise<MainMemoryResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'memory'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data) return null;
    return { rev: str(o.rev), data: o.data as MainMemoryData, at: str(o.at) };
  }

  /** v43：记忆中心的一键（memory:index、memory:global…，键已由调用方按 MEMORY_KEY_RE 核过）；Covey 没推过、或 data 不是对象是 null */
  async memoryKey(name: string): Promise<MemoryKeyResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data, at: str(o.at) };
  }

  /** v39：版本与更新（设置条目 key upgrade）；Covey 没推过、或形状不对是 null */
  async upgrade(): Promise<UpgradeResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'upgrade'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: UpgradeData | undefined = upgradeOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v42：账号与额度（设置条目 key quota）；Covey 没推过、或形状不对是 null */
  async quota(): Promise<QuotaResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'quota'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: QuotaData | undefined = quotaOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v48：周期任务（设置条目 key schedules）；Covey 没推过、或形状不对是 null */
  async schedules(): Promise<SchedulesResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'schedules'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: SchedulesData | undefined = schedulesOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v94：网页签（设置条目 key browser）；Covey 没推过、或形状不对是 null */
  async browser(): Promise<BrowserResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'browser'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: BrowserData | undefined = browserOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v80：插件中心全局紧凑索引（sync_state name='plugin:index'）；未推过或形状不对返回 null */
  async pluginsIndex(): Promise<PluginIndexResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'plugin:index'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as PluginIndexData, at: str(o.at) };
  }

  /** 长轮询插件工作台脏版本（复用 wake('plugin_dirty')，返回自 since 起的增量 chat_ids 与 badge_changed，内存吃紧自动降级短回） */
  async pluginsDirty(
    since = '',
    waitMs = 0,
    aborted: () => boolean = () => false,
  ): Promise<PluginDirtyResponse> {
    const build = (snap: PluginDirtySnapshot, changed: boolean, waited: boolean, degraded: boolean): PluginDirtyResponse => ({
      rev: snap.rev,
      index_rev: snap.index_rev,
      dirty_revs: snap.dirty_revs,
      ...dirtyDeltaFields(snap, since),
      changed,
      waited,
      degraded,
      at: snap.at,
    });
    let latest = extractPluginDirty(await this.pluginsIndex());
    if (!since || latest.rev !== since) {
      return build(latest, Boolean(since && latest.rev !== since), false, pressureNow() !== 'ok');
    }
    if (waitMs <= 0 || !canHold('plugin_dirty')) {
      return build(latest, false, false, waitMs > 0 ? !canHold('plugin_dirty') : pressureNow() !== 'ok');
    }
    let firstCheck = true;
    return waitFor<PluginDirtyResponse>(
      'plugin_dirty',
      waitMs,
      PLUGIN_DIRTY_STEP_MS,
      async () => {
        if (firstCheck) {
          firstCheck = false;
          return null;
        }
        latest = extractPluginDirty(await this.pluginsIndex());
        if (latest.rev !== since) {
          return build(latest, true, true, false);
        }
        return null;
      },
      () => build(latest, false, true, pressureNow() !== 'ok'),
      aborted,
    );
  }

  /** v80：单插件 5 段式详情（sync_state name='plugin:item:<id>'，id 已由调用方经 PLUGIN_ID_RE 校验） */
  async pluginDetail(id: string): Promise<PluginDetailResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${`plugin:item:${id}`}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as PluginDetailData, at: str(o.at) };
  }

  /** v16：整理专项的建议；没收到过是 null */
  async tidy(): Promise<TidyResponse> {
    const d: Record<string, unknown> | null = await this.snapshotData('tidy');
    return d && Array.isArray(d.proposals) ? (d as unknown as TidyResponse) : null;
  }

  /** v98：编号总账（设置条目 key topic_ledger）；Covey 没推过、或形状不对、各行加起来不等于最新号是 null */
  async ledger(): Promise<TopicLedgerResponse> {
    return ledgerOf(await this.snapshotData('topic_ledger'));
  }

  private async snapshotData(name: string): Promise<Record<string, unknown> | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const d: Record<string, unknown> = obj(o.data);
    return Object.keys(d).length ? d : null;
  }
}
