/**
 * 页面侧全部读写的门面：控制器只认它（workbench.controller.ts）。各块在自己的文件里，这里转过去：
 * 快照和话题轮次 workbench.snapshot.ts，大厅 workbench.room.ts，统计和报告 workbench.stats.ts，发件箱 workbench.outbox.ts
 * （形状校验 workbench.outbox-check.ts），设置类条目 workbench.settings-read.ts，搜索 workbench.search.ts。这里自己只留专项详情和定位原文。
 */
import { Injectable, Inject, NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import { checkOutbox as checkOutboxPayload } from './workbench.outbox-check';
import type {
  BriefAction,
  ChecklistItem,
  HomeFilesResponse,
  LibraryItem,
  LocateResponse,
  MainMemoryResponse,
  MemoryItem,
  MemoryKeyResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ProjectGap,
  ProjectNote,
  QuotaResponse,
  ReportResponse,
  RoomReadResponse,
  SchedulesResponse,
  BrowserResponse,
  SearchHit,
  SearchResult,
  SettingsResponse,
  SnapshotReply,
  StatsResponse,
  StepsFetchResult,
  TidyResponse,
  TopicLedgerResponse,
  TopicBrief,
  TopicKind,
  TurnsResponse,
  UpgradeResponse,
  UsageDetailResponse,
  UsageReportResponse,
  UsageResponse,
} from '@shared/api.interface';
import type { Executes } from './workbench.guard';
import { OutboxStore, outboxOf } from './workbench.outbox';
import { RoomReads, type RoomQueryOptions, type ServerRoomResponse } from './workbench.room';
import { RoomReadStore } from './workbench.room-read';
import { SearchReads } from './workbench.search';
import { SettingsReads } from './workbench.settings-read';
import {
  LATEST_OWN, SnapshotReads, type PageOptions, type ProjectRow, type SnapshotOptions,
} from './workbench.snapshot';
import { actionsOf, backgroundOf, checklistOf, gapsOf, projectNotesOf, reposOf } from './workbench.shapes';
import { StatsReads } from './workbench.stats';
import { WB_DB } from './workbench.tokens';
import { arr, asRows, nodeName, nodeStateName, num, obj, oneLine, str } from './workbench.util';

interface TopicRow {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  data: Record<string, unknown>;
  latest: string | null;
  latest_role: string | null;
  latest_status: string | null;
}


const TOPIC_SELECT = sql`select t.key, t.number, t.title, t.project_key, t.state, t.unseen, t.updated_at, t.data,
  l.body as latest, l.role as latest_role, l.status as latest_status
  from topics t left join lateral (
    ${LATEST_OWN(`(coalesce(nullif(u.data->>'display', ''), u.body) || '') as body, u.role, u.status`)}
  ) l on true`;

@Injectable()
export class WorkbenchQueryService {
  private readonly roomReadStore: RoomReadStore;
  private readonly snaps: SnapshotReads;
  private readonly rooms: RoomReads;
  private readonly figures: StatsReads;
  private readonly outbox: OutboxStore;
  private readonly entries: SettingsReads;
  private readonly finder: SearchReads;

  constructor(@Inject(WB_DB) private readonly db: Executes) {
    this.roomReadStore = new RoomReadStore(db);
    this.snaps = new SnapshotReads(db, this.roomReadStore);
    this.rooms = new RoomReads(db, this.roomReadStore);
    this.figures = new StatsReads(db);
    this.outbox = new OutboxStore(db);
    this.entries = new SettingsReads(db);
    this.finder = new SearchReads(db);
  }

  private brief(r: TopicRow): TopicBrief {
    const kind: string = str(r.data?.kind);
    const repos = !kind || kind === 'topic' ? reposOf(r.data?.repos) : undefined;
    return {
      key: r.key,
      number: r.number,
      title: r.title,
      project_key: r.project_key,
      state: r.state,
      unseen: r.unseen,
      updated_at: num(r.updated_at),
      harness: str(r.data?.harness),
      model: str(r.data?.model),
      ...(str(r.data?.model_name) ? { model_name: str(r.data?.model_name) } : {}),
      ...(repos ? { repos } : {}),
      latest: oneLine(r.latest ?? ''),
      latest_role: r.latest_role ?? '',
      latest_status: r.latest_status ?? '',
    };
  }

  async syncedAt(node = ''): Promise<string | null> {
    const name: string = nodeStateName('last_sync', node);
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const row = asRows<{ value: Record<string, unknown> }>(res)[0];
    return row ? str(row.value?.at) || null : null;
  }

  /** 已同步过的副节点列表（sync_state 里 last_sync@<机器名>），按最近同步时间降序 */
  async nodes(): Promise<{ node: string; label: string; at: string }[]> {
    const res = await this.db.execute(sql`select substr(name, 11) as node, value->>'at' as at from sync_state
      where name like 'last_sync@%' order by value->>'at' desc`);
    const names = new Map<string, string>();
    for (const part of (process.env.COVEY_WEB_NODE_NAMES ?? '').split(',')) {
      const i: number = part.indexOf('=');
      if (i > 0) names.set(part.slice(0, i).trim(), part.slice(i + 1).trim());
    }
    return asRows<{ node: string; at: string | null }>(res)
      .filter((r) => Boolean(nodeName(r.node)))
      .map((r) => ({
        node: r.node,
        label: names.get(r.node) || `数据机 ${r.node}`,
        at: str(r.at),
      }));
  }

  async countTurns(key: string): Promise<number> {
    const res = await this.db.execute(sql`select count(*)::int as n from turns where topic_key = ${key}`);
    return num(asRows<{ n: number }>(res)[0]?.n);
  }

  /** 专项页（compact=1 的快照不带记忆和文件时由它补）：四条查询并行发 */
  async project(key: string): Promise<ProjectDetailResponse> {
    const [res, topicRes, outbox, syncedAt] = await Promise.all([
      this.db.execute(sql`select key, title, status, updated_at, data from projects where key = ${key}`),
      this.db.execute(sql`${TOPIC_SELECT} where t.project_key = ${key} order by t.number asc nulls last`),
      outboxOf(this.db, 'project_key', key, 10),
      this.syncedAt(),
    ]);
    const p: ProjectRow | undefined = asRows<ProjectRow>(res)[0];
    if (!p) throw new NotFoundException('没有这个专项');
    const topicRows = asRows<TopicRow>(topicRes);
    const d: Record<string, unknown> = obj(p.data);
    const checklist: ChecklistItem[] | undefined = checklistOf(d.checklist);
    const milestones: ProjectNote[] | undefined = projectNotesOf(d.milestones);
    const decisions: ProjectNote[] | undefined = projectNotesOf(d.decisions);
    const background: string | undefined = backgroundOf(d.background);
    const actions: BriefAction[] | undefined = actionsOf(d.actions);
    const gaps: ProjectGap[] | undefined = gapsOf(d.gaps);
    const topicKeys: string[] = arr<string>(d.topic_keys);
    return {
      key: p.key,
      title: p.title,
      goal: str(d.goal),
      status: p.status,
      status_reason: str(d.status_reason),
      lead_topic_key: str(d.lead_topic_key) || null,
      memory: arr<MemoryItem>(d.memory),
      library: arr<LibraryItem>(d.library),
      ...(topicKeys.length ? { topic_keys: topicKeys } : {}),
      ...(checklist ? { checklist } : {}),
      ...(milestones ? { milestones } : {}),
      ...(decisions ? { decisions } : {}),
      ...(background ? { background } : {}),
      ...(actions ? { actions } : {}),
      ...(gaps ? { gaps } : {}),
      updated_at: num(p.updated_at),
      topics: topicRows.map((r: TopicRow) => this.brief(r)),
      outbox,
      synced_at: syncedAt,
    };
  }

  /** v31：记忆的“查看原文”：一道题（question 是它的 token）或一条消息（message_id）在哪个话题的哪一轮。
   * 消息先按一轮带的 message_id 找；网页发的（web-<op_id>）退回发件箱，只知道话题。找不到 404 */
  async locate(messageId: string, question: string): Promise<LocateResponse> {
    let topicKey = '';
    let seq: number | null = null;
    let turnKey: string | null = null;
    if (question) {
      const row = asRows<{ topic_key: string; turn_key: string | null; seq: number | null }>(await this.db.execute(sql`select q.topic_key, q.turn_key,
          u.seq from questions q left join turns u on u.key = q.turn_key where q.key = ${question} limit 1`))[0];
      if (row) [topicKey, seq, turnKey] = [row.topic_key, row.seq ?? null, row.turn_key ?? null];
    }
    if (!topicKey && messageId) {
      const row = asRows<{ topic_key: string; seq: number; key: string }>(await this.db.execute(sql`select topic_key, seq, key from turns
          where data->>'message_id' = ${messageId} order by seq asc limit 1`))[0];
      if (row) [topicKey, seq, turnKey] = [row.topic_key, row.seq, row.key];
      else if (messageId.startsWith('web-')) {
        const op = asRows<{ topic_key: string | null }>(await this.db.execute(sql`select topic_key from outbox where op_id = ${messageId.slice(4)}`))[0];
        topicKey = op?.topic_key ?? '';
      }
    }
    const t = topicKey
      ? asRows<{ kind: string; project_key: string | null }>(await this.db.execute(sql`select coalesce(nullif(data->>'kind', ''), 'topic') as kind,
          project_key from topics where key = ${topicKey}`))[0]
      : undefined;
    if (!t) throw new NotFoundException('网页上找不到原文（可能太早，或只在飞书里）');
    const kind: TopicKind = t.kind === 'butler' ? 'butler' : t.kind === 'lead' ? 'lead' : 'topic';
    return { topic_key: topicKey, kind, project_key: t.project_key || null, seq, turn_key: turnKey };
  }

  /** v68：按会话聚合的搜索（workbench.search.ts）；aborted 为真时不再起后面的查询 */
  search(q: string, aborted: () => boolean = () => false, node = ''): Promise<SearchResult> {
    return this.finder.search(q, aborted, node);
  }

  /** 旧页面（不带 v=2）的平铺结果 */
  searchLegacy(q: string, limit: number, node = ''): Promise<SearchHit[]> {
    return this.finder.legacy(q, limit, node);
  }

  /* ---- 转给各块 ---- */

  snapshotFor(sinceRaw: string | null = null, opts: SnapshotOptions = {}): Promise<SnapshotReply> {
    return this.snaps.snapshotFor(sinceRaw, opts);
  }

  turns(key: string, after: number | null, sinceRaw: string | null = null, page: PageOptions = {}): Promise<TurnsResponse> {
    return this.snaps.turns(key, after, sinceRaw, page);
  }

  turnSteps(key: string): Promise<StepsFetchResult> {
    return this.snaps.turnSteps(key);
  }

  room(
    after: string | null,
    page: PageOptions = {},
    project: string | null = null,
    opts: RoomQueryOptions = {},
  ): Promise<ServerRoomResponse> {
    return this.rooms.room(after, page, project, opts);
  }

  markRoomRead(body: unknown): Promise<RoomReadResponse> {
    return this.roomReadStore.upsert(body);
  }

  stats(node = ''): Promise<StatsResponse> {
    return this.figures.stats(node);
  }

  report(key: string): Promise<ReportResponse> {
    return this.figures.report(key);
  }

  addOutbox(req: OutboxRequest, node = ''): Promise<OutboxResponse> {
    return this.outbox.addOutbox(req, node);
  }

  addOutboxAndWait(req: OutboxRequest, waitMs = 0, aborted: () => boolean = () => false, node = ''): Promise<OutboxResponse> {
    return this.outbox.addOutboxAndWait(req, waitMs, aborted, node);
  }

  outboxStatus(opId: string, waitMs = 0, aborted: () => boolean = () => false): Promise<OutboxStatus> {
    return this.outbox.outboxStatus(opId, waitMs, aborted);
  }

  usage(): Promise<UsageResponse | null> {
    return this.entries.usage();
  }

  usageDetail(): Promise<UsageDetailResponse | null> {
    return this.entries.usageDetail();
  }

  usageReport(): Promise<UsageReportResponse | null> {
    return this.entries.usageReport();
  }

  homeFiles(): Promise<HomeFilesResponse | null> {
    return this.entries.homeFiles();
  }

  settings(node = ''): Promise<SettingsResponse | null> {
    return this.entries.settings(node);
  }

  memory(): Promise<MainMemoryResponse | null> {
    return this.entries.memory();
  }

  memoryKey(name: string): Promise<MemoryKeyResponse | null> {
    return this.entries.memoryKey(name);
  }

  upgrade(): Promise<UpgradeResponse | null> {
    return this.entries.upgrade();
  }

  quota(): Promise<QuotaResponse | null> {
    return this.entries.quota();
  }

  schedules(): Promise<SchedulesResponse | null> {
    return this.entries.schedules();
  }

  /** v94：网页签（常驻浏览器的页面、驾驶权、直连令牌、看进度的最新一帧） */
  browser(): Promise<BrowserResponse | null> {
    return this.entries.browser();
  }

  pluginsIndex(): Promise<PluginIndexResponse | null> {
    return this.entries.pluginsIndex();
  }

  pluginsDirty(since = '', waitMs = 0, aborted: () => boolean = () => false): Promise<PluginDirtyResponse> {
    return this.entries.pluginsDirty(since, waitMs, aborted);
  }

  pluginDetail(id: string): Promise<PluginDetailResponse | null> {
    return this.entries.pluginDetail(id);
  }

  tidy(): Promise<TidyResponse> {
    return this.entries.tidy();
  }

  ledger(): Promise<TopicLedgerResponse> {
    return this.entries.ledger();
  }

  /** 兼容测试与调用方直接走 WorkbenchQueryService.checkPayload 校验发件箱请求 */
  checkPayload(kind: string, payload: Record<string, unknown>, req: OutboxRequest): void {
    checkOutboxPayload(kind as OutboxRequest['kind'], payload, req);
  }
}
