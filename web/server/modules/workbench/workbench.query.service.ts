import { Injectable, Inject, NotFoundException, BadRequestException, ConflictException, Optional } from '@nestjs/common';
import { createHash } from 'crypto';
import { DRIZZLE_DATABASE, type PostgresJsDatabase } from '@lark-apaas/fullstack-nestjs-core';
import { sql } from 'drizzle-orm';
import {
  isOutboxKind,
  MEMORY_FIXES,
  PROXY_OPS,
  LAUNCH_RUN_MODES,
  ROOM_LIMIT_MAX,
  SAY_TO_MAX,
  UPLOAD_MAX_BYTES,
  UPLOAD_MAX_FILES,
  type SayFile,
  SETTINGS_WHATS,
  type SettingsResponse,
  type TidyResponse,
  artifactsOf,
  oneMinPageOf,
  type LibraryItem,
  type MemoryItem,
  type OutboxRequest,
  type OutboxResponse,
  type OutboxView,
  type QuestionView,
  type ActivityItem,
  type ArchiveTopicResponse,
  type QueuedInputView,
  type RenameTopicResponse,
  type FeedItem,
  type OutboxStatus,
  type ReportResponse,
  type RunningNow,
  type SearchHit,
  type SearchHitSource,
  type StatsResponse,
  type UsageResponse,
  type StepView,
  type LiveProcessEvent,
  type PlanItem,
  type SnapshotProject,
  type SnapshotResponse,
  type SnapshotTopic,
  type SubagentCard,
  type SubagentDetailResponse,
  type SubagentToolCall,
  type SubagentTurnView,
  type TopicByNumberResponse,
  type TopicKind,
  type TurnsResponse,
  type RoomResponse,
  type HandedTarget,
  type CollabView,
  type CouncilView,
  type LocateResponse,
  type TurnRanWith,
  type TurnImage,
  type TurnView,
  type SettingsAsks,
} from '@shared/api.interface';
import { normalizeJobId } from '@shared/liveStage';
import { isProgressNode, isProgressSummary, type ProgressResponse } from '@shared/projectProgress';
import { usageFromSnapshot } from '@shared/usage';
import { WorkbenchWakeService } from './workbench.wake.service';
import { WorkbenchLiveService } from './workbench.live.service';
import { WAKE_FALLBACK_MS } from './workbench.wake.logic';
import { collabOf, turnCollabOf } from '@shared/collab';
import { arr, asRows, missingTable, nodeName, nodeStateName, num, obj, oneLine, str, unescapeHtml } from './workbench.util';
import {
  answeredReviewsOf, answersOf, asksOf, configOf, criteriaOf, deliveryOf, failureOf, gistOf, memoryUndoShape, ownerSendOf, progressOf, projectJoinShape, projectLaneShape, projectMoveShape, projectOpShape, projectPinShape, questionSourcesOf, questionSummaryOf, recoverShape, revisitCancelShape, revisitNowShape, revisitOf, sessionOf, stewardAppendShape, stewardOf, stuckLookShape, terminalTicketShape, topicArchiveShape, topicPinShape,
} from './workbench.v4';

interface ProjectRow {
  key: string;
  title: string;
  status: string;
  updated_at: number;
  data: Record<string, unknown>;
}
interface QuestionRow {
  key: string;
  topic_key: string;
  turn_key: string | null;
  state: string;
  data: Record<string, unknown>;
}
interface SnapTopicRow {
  key: string;
  node: string | null;
  number: number | null;
  title: string;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  kind: string;
  harness: string | null;
  model: string | null;
  model_name: string | null;
  workspace: string | null;
  latest: string | null;
  latest_role: string | null;
  round: string | null;
  started_at: number | null;
  context: Record<string, unknown> | null;
  rdata: Record<string, unknown> | null;
  r_has_body?: boolean | null;
  gist: unknown;
  progress: unknown;
  latest_status: string | null;
  latest_key: string | null;
  latest_job: string | null;
  latest_failure: unknown;
  tone: string | null;
  board: string | null;
  joined_at: number | string | null;
  config: unknown;
  revisit: unknown;
  owner_send: unknown;
  session: unknown;
  pinned_at: number | string | null;
  c_archived: boolean | null;
  archived_at: number | string | null;
  subagents: unknown;
  councils: unknown;
  queued_inputs: unknown;
}
import { parseSearchQuery, type ParsedSearchQuery } from './search-query';

interface SearchRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  seq: number | null;
  role: string | null;
  by: string | null;
  snippet: string;
  at: number;
  source?: SearchHitSource;
  artifact_name?: string | null;
  artifact_path?: string | null;
  artifact_link?: string | null;
}
interface TurnRow {
  key: string;
  seq: number;
  role: string;
  status: string;
  body: string;
  data: Record<string, unknown>;
}

/** v7：一轮给人看的正文（去掉内部前缀的 display，没有就是 body）；先 `|| ''` 见下面 SNAP_TOPICS 的说明 */
const SHOWN = sql.raw(`(coalesce(nullif(u.data->>'display', ''), u.body) || '')`);
/** v31：协助方答咨询的那几行（collab.role = helper，含回执行）不算话题自己的最新一轮：侧栏摘要、停住和“先放着”都照它自己的工作算 */
const OWN_TURN = sql.raw(`coalesce(u.data->'collab'->>'role', '') <> 'helper'`);

/** 快照用的话题一行：每个话题带最新一轮（lateral + 索引 (topic_key, seq)），正文只取前 600 字。
 * 截正文一律先 `body || ''`：PostgreSQL 17.5 对压缩存放（TOAST）的长中文直接 left()/substring() 只解压一段，
 * 段尾切在汉字中间就报 22021“invalid byte sequence”，整条查询失败（2026-11-18 现网首推后整页 500）。 */
const SNAP_TOPICS_COLS = sql`t.key, t.number, t.title, t.project_key, t.state, t.unseen, t.updated_at,
  coalesce(nullif(t.data->>'kind', ''), 'topic') as kind, t.data->>'node' as node, t.data->>'harness' as harness, t.data->>'model' as model,
  t.data->>'model_name' as model_name, t.data->>'workspace' as workspace,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->>'body' else left(l.body || '', 600) end as latest,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->>'role' else l.role end as latest_role,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->>'status' else l.status end as latest_status,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->>'key' else l.lkey end as latest_key,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->>'job_id' else l.ljob end as latest_job,
  case when t.data ? '_latest_preview' then t.data->'_latest_preview'->'failure' else l.failure end as latest_failure,
  t.data->>'round' as round,
  case when jsonb_typeof(t.data->'started_at') = 'number' then (t.data->>'started_at')::float8 end as started_at,
  t.data->'context' as context, t.data->'gist' as gist, t.data->'progress' as progress, t.data->>'tone' as tone, t.data->>'board' as board,
  case when jsonb_typeof(t.data->'joined_at') = 'number' then (t.data->>'joined_at')::float8 end as joined_at, t.data->'config' as config,
  case when jsonb_typeof(t.data->'pinned_at') = 'number' then (t.data->>'pinned_at')::float8 end as pinned_at,
  (t.data->>'archived') = 'true' as c_archived,
  case when jsonb_typeof(t.data->'archived_at') = 'number' then (t.data->>'archived_at')::float8 end as archived_at,
  t.data->'revisit' as revisit, t.data->'owner_send' as owner_send, t.data->'session' as session, t.data->'subagents' as subagents, t.data->'councils' as councils, t.data->'queued_inputs' as queued_inputs, r.data as rdata, r.has_body as r_has_body`;

const SNAP_TOPICS_FROM = sql`from topics t left join lateral (
    select ${SHOWN} as body, role, status, u.key as lkey, u.data->>'job_id' as ljob, u.data->'failure' as failure from turns u where u.topic_key = t.key and ${OWN_TURN}
      order by u.seq desc limit 1
  ) l on not (t.data ? '_latest_preview')
  left join lateral (
    select data, coalesce(btrim(body), '') <> '' as has_body from turns w where w.topic_key = t.key and w.status = 'running' and w.role <> 'owner'
      order by w.seq desc limit 1
  ) r on (t.state = '在做' or t.data->>'tone' in ('running', 'stuck'))`;

const SNAP_TOPICS = sql`select ${SNAP_TOPICS_COLS} ${SNAP_TOPICS_FROM}`;

/** 这一行属于哪台机器（data.node，主节点没有）：alias 是表别名 */
const onNode = (alias: 't' | 'q' | 'u' | 'a' | 'p', node: string) => sql`coalesce(${sql.raw(alias)}.data->>'node', '') = ${node}`;

const UPLOAD_ID = /^[0-9a-f]{32}$/u;
/** 话题、协作、记忆条目的 key：Covey 给的 id（十六进制哈希、web-<op_id> 之类），不含空白和斜杠 */
const ID = /^[A-Za-z0-9_.:-]{1,128}$/u;
const isId = (v: unknown): v is string => typeof v === 'string' && ID.test(v);

/** v31：say 的 to、integrator、quote、room。形状不对抛 400；旧网页发的 to（一个 key）、quote（{key, text}，Covey 从来不读）
 * 换成新形状或去掉，免得开着旧页面的人发不出去 */
function sayRouting(payload: Record<string, unknown>, topicKey: string): void {
  if (payload.queue !== undefined && typeof payload.queue !== 'boolean') throw new BadRequestException('queue 要是布尔');
  if (payload.room !== undefined && typeof payload.room !== 'boolean') throw new BadRequestException('room 要是布尔');
  if (payload.models !== undefined) {
    const models: unknown = payload.models;
    if (
      !Array.isArray(models)
      || !models.length
      || models.length > 6
      || !models.every((m: unknown) => typeof m === 'string' && m.trim().length > 0 && m.length <= 200)
    ) {
      throw new BadRequestException('models 要是 1–6 个模型');
    }
  }
  if (typeof payload.to === 'string') payload.to = payload.to ? [payload.to] : undefined;
  if (payload.to !== undefined) {
    const to: unknown = payload.to;
    if (!Array.isArray(to) || !to.length || to.length > SAY_TO_MAX || !to.every(isId)) throw new BadRequestException(`to 要是 1–${SAY_TO_MAX} 个参与者的 key`);
    if (new Set(to).size !== to.length) throw new BadRequestException('to 里有重复的参与者');
    // 旧版引用会在下方兼容处理中被移除，不能把它变成无引用的委托。
    if (to.includes('steward:new') && payload.quote !== undefined) throw new BadRequestException('交办幕僚长不能带引用');
  }
  if (payload.integrator !== undefined) {
    const to: string[] = arr<string>(payload.to);
    if (!isId(payload.integrator)) throw new BadRequestException('integrator 要是参与者的 key');
    if (!to.includes(payload.integrator) && payload.integrator !== topicKey) throw new BadRequestException('汇总方要是点到的一位或当前话题');
  }
  if (payload.quote !== undefined) {
    const q: Record<string, unknown> = obj(payload.quote);
    if (!q.topic_key && (q.key !== undefined || q.text !== undefined)) {
      delete payload.quote;
      return;
    }
    if (!isId(q.topic_key)) throw new BadRequestException('quote 要 topic_key');
    if (q.seq !== undefined && !(typeof q.seq === 'number' && Number.isInteger(q.seq) && q.seq >= 0)) throw new BadRequestException('quote 的 seq 要是整数');
    if (q.collab !== undefined && !isId(q.collab)) throw new BadRequestException('quote 的 collab 不合法');
    payload.quote = { topic_key: q.topic_key, ...(q.seq !== undefined ? { seq: q.seq } : {}), ...(q.collab !== undefined ? { collab: q.collab } : {}) };
  }
}

/** v31：协作条目，collabs 表还没建时是 [] */
async function collabRows(run: () => Promise<unknown>): Promise<CollabView[]> {
  try {
    return asRows<{ key: string; data: unknown }>(await run()).map((r: { key: string; data: unknown }) => collabOf(r.key, r.data))
      .filter((c: CollabView | null): c is CollabView => c !== null);
  } catch (e) {
    if (missingTable(e)) return [];
    throw e;
  }
}
/** v20：say 的 files，形状不对抛 400；没有是 [] */
function sayFiles(v: unknown): SayFile[] {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v)) throw new BadRequestException('files 要是数组');
  if (v.length > UPLOAD_MAX_FILES) throw new BadRequestException(`一句话最多 ${UPLOAD_MAX_FILES} 个附件`);
  return v.map((x: unknown): SayFile => {
    const d: Record<string, unknown> = obj(x);
    const id: string = str(d.id);
    const name: string = str(d.name);
    const size: number = num(d.size);
    if (!UPLOAD_ID.test(id)) throw new BadRequestException('附件 id 不合法');
    if (!name || Array.from(name).length > 200) throw new BadRequestException('附件名不合法');
    if (size <= 0 || size > UPLOAD_MAX_BYTES) throw new BadRequestException('附件大小不合法');
    return { id, name, mime: str(d.mime).slice(0, 128) || 'application/octet-stream', size };
  });
}

function nonNegFinite(v: unknown): number | null {
  const n: number | null = typeof v === 'number' && Number.isFinite(v) ? v : null;
  return n !== null && n >= 0 ? n : null;
}

export function runningNow(d: Record<string, unknown>, hasBody = false): RunningNow {
  const steps: StepView[] = arr<StepView>(d.steps);
  const plan: PlanItem[] = arr<PlanItem>(d.plan);
  const live: StepView | undefined = [...steps].reverse().find((x: StepView) => x.status === 'running');
  const jobId: string = normalizeJobId(d.job_id);
  const firstOut: number | null = nonNegFinite(d.first_output);
  const lastAt: number | null = nonNegFinite(d.last_activity_at);
  const totalSteps: number = nonNegFinite(d.total_steps) ?? 0;
  const hasSteps: boolean = d.has_steps === true || steps.length > 0 || totalSteps > 0;
  const hasLiveEvents: boolean = Array.isArray(d.live_events) && d.live_events.length > 0;
  const hasTtft: boolean = (nonNegFinite(d.ttft_ms) ?? 0) > 0;
  const hasOutput: boolean =
    d.has_output === true
    || hasSteps
    || hasBody
    || hasLiveEvents
    || hasTtft
    || (firstOut !== null && firstOut > 0)
    || Boolean(d.usage && typeof d.usage === 'object')
    || typeof d.speed === 'number'
    || Boolean(d.context && typeof d.context === 'object');
  return {
    step_label: unescapeHtml(str(live?.label)),
    step_kind: str(live?.kind),
    plan_done: plan.filter((x: PlanItem) => x.state === 'done').length,
    plan_total: plan.length,
    plan_doing: str(plan.find((x: PlanItem) => x.state === 'doing')?.title),
    started_at: nonNegFinite(d.started_at),
    ...(jobId ? { job_id: jobId } : {}),
    ...(firstOut !== null && firstOut > 0 ? { first_output: firstOut } : {}),
    ...(lastAt !== null && lastAt > 0 ? { last_activity_at: lastAt } : {}),
    ...(hasSteps ? { has_steps: true } : {}),
    ...(hasOutput ? { has_output: true } : {}),
  };
}

/** v4 的话题字段：有才带上，形状不对就不带 */
function v4Topic(r: SnapTopicRow): Partial<SnapshotTopic> {
  const out: Partial<SnapshotTopic> = {};
  const gist = gistOf(r.gist);
  const progress = progressOf(r.progress);
  const failure = failureOf(r.latest_failure);
  if (gist) out.gist = gist;
  if (progress) out.progress = progress;
  if (r.latest_status) out.latest_status = r.latest_status;
  if (r.latest_key) out.latest_key = r.latest_key;
  // v33 recover 要任务号：看板上停住的那张卡直接点「检查并继续」
  if (r.latest_job && /^\d{1,12}$/u.test(r.latest_job)) out.latest_job_id = r.latest_job;
  if (failure) out.latest_failure = failure;
  if (r.tone) out.tone = r.tone;
  if (typeof r.board === 'string') out.board = r.board;
  if (r.joined_at !== null && r.joined_at !== undefined && Number(r.joined_at) > 0) out.joined_at = Number(r.joined_at);
  // v59 置顶与 v60 归档：只有普通话题有
  if ((r.kind === 'topic' || !r.kind) && r.pinned_at !== null && r.pinned_at !== undefined && Number(r.pinned_at) > 0) out.pinned_at = Number(r.pinned_at);
  if ((r.kind === 'topic' || !r.kind) && r.c_archived === true) out.archived = true;
  if ((r.kind === 'topic' || !r.kind) && r.archived_at !== null && r.archived_at !== undefined && Number(r.archived_at) > 0) out.archived_at = Number(r.archived_at);
  // v20 话题现在的配置；v36 起负责人也带（它的换配置）。管家的不在这里换
  const config = r.kind === 'topic' || r.kind === 'lead' || !r.kind ? configOf(r.config) : undefined;
  if (config) out.config = config;
  // v34：约好到点回来看、等你确认的代发草稿（Covey 开关关着或没有时不推，这里也就没有）
  const revisit = revisitOf(r.revisit);
  if (revisit) out.revisit = revisit;
  const drafts = ownerSendOf(r.owner_send);
  if (drafts) out.owner_send = drafts;
  // v47 会话体检：只有管家和负责人有
  const session = r.kind === 'butler' || r.kind === 'lead' ? sessionOf(r.session) : undefined;
  if (session) out.session = session;
  return out;
}

/** “已交回「专项名」负责人续推，无需你操作”的上限：专项名最多 60 字，再留余量 */
const HANDED_BACK_MAX = 120;

/** v4 的一轮字段：answers（这一轮是回答问题卡）、failure（没做成）；v7：by、via、display、edited、note */
function v4Turn(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const answers = answersOf(d.answers);
  const failure = failureOf(d.failure);
  if (answers) out.answers = answers;
  if (failure) out.failure = failure;
  if (d.by === 'owner' || d.by === 'lead' || d.by === 'butler') out.by = d.by;
  if (d.via === 'lead' || d.via === 'butler') out.via = d.via;
  if (typeof d.display === 'string' && d.display) out.display = d.display;
  if (d.edited === true) out.edited = true;
  if (d.merged === true) out.merged = true;
  if (typeof d.note === 'string' && d.note) out.note = d.note;
  const handed: HandedTarget[] = handedOf(d.handed);
  if (handed.length) out.handed = handed;
  if (typeof d.relayed_at === 'number' && d.relayed_at > 0) out.relayed_at = d.relayed_at;
  // 专项话题由负责人接着推的一轮：可选字段（不升 v63 契约版本），空白不带，压成单行截断至 120 字
  if (typeof d.handed_back === 'string' && d.handed_back.trim()) out.handed_back = oneLine(d.handed_back, HANDED_BACK_MAX);
  const ran: TurnRanWith = ranWithOf(d.ran_with);
  if (Object.keys(ran).length) out.ran_with = ran;
  return out;
}

/** v31 的一轮字段：属于哪次协作（collab）、主人那句话的消息 id（记忆的“查看原文”按它找） */
function v31Turn(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const collab = turnCollabOf(d.collab);
  if (collab) out.collab = collab;
  if (typeof d.message_id === 'string' && d.message_id && d.message_id.length <= 160) out.message_id = d.message_id;
  return out;
}

/** v34 的一轮字段：完成标准（criteria）和交付（delivery），来自这一轮的检查点，没有就不带 */
function v34Turn(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const criteria = criteriaOf(d.criteria);
  if (criteria) out.criteria = criteria;
  const delivery = deliveryOf(d.delivery);
  if (delivery) out.delivery = delivery;
  const reviewPage = oneMinPageOf(d.review_page);
  if (reviewPage) out.review_page = reviewPage;
  return out;
}

/** v27：这一轮用的什么配置，只留认得的字段、每个最多 60 字（真实模型 ID 最多 120 字） */
function ranWithOf(v: unknown): TurnRanWith {
  const o: Record<string, unknown> = obj(v);
  const out: TurnRanWith = {};
  for (const k of ['harness', 'provider', 'model', 'effort', 'workspace', 'redaction'] as const) {
    if (typeof o[k] === 'string' && o[k]) out[k] = (o[k] as string).slice(0, 60);
  }
  if (typeof o.actual_model === 'string' && o.actual_model) out.actual_model = o.actual_model.slice(0, 120);
  return out;
}

/** v23：管家这一轮交给了谁，只留认得的字段 */
function handedOf(v: unknown): HandedTarget[] {
  return arr<unknown>(v).map((x: unknown) => obj(x)).filter((x: Record<string, unknown>) => typeof x.key === 'string' && x.key
    && (x.kind === 'topic' || x.kind === 'lead')).slice(0, 8).map((x: Record<string, unknown>): HandedTarget => ({
    key: str(x.key), kind: x.kind === 'lead' ? 'lead' : 'topic', number: num(x.number), title: str(x.title),
    project_key: str(x.project_key), how: str(x.how),
  }));
}

/** 大厅每类最多取多少轮：管家、每位负责人、发到私聊的话题结论 */
const ROOM_BUTLER = 160;
const ROOM_LEAD = 60;
const ROOM_RELAYED = 80;
/** 房间增量游标回退重叠秒数：防止并发事务提交时按行 _updated_at 推进游标导致边界漏行 */
export const CURSOR_OVERLAP_S = 60;
const ROOM_PAGE = 40;
/** 发到私聊的话题结论：relayed_at 是数的行，按它排 */
const RELAYED = sql.raw(`jsonb_typeof(u.data->'relayed_at') = 'number'`);
const RELAYED_AT = sql.raw(`((u.data->>'relayed_at')::double precision)`);
/** K3：一行在大厅时间线上的时刻（秒），同页面 room.ts 的 turnAt：发到私聊的按 relayed_at，你说的按开始，回答按结束（在跑的按开始） */
const ROOM_AT = sql.raw(`coalesce(
    case when jsonb_typeof(u.data->'relayed_at') = 'number' and (u.data->>'relayed_at')::double precision <> 0 then (u.data->>'relayed_at')::double precision end,
    case when u.role = 'owner'
      then coalesce(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end,
        case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end)
      else coalesce(nullif(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end, 0),
        nullif(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end, 0)) end,
    0)`);
const OUT_PAYLOAD = sql.raw(`payload - '_patched' as payload`);
type RoomRow = TurnRow & { topic_key: string; at: string | Date };
type Frag = ReturnType<typeof sql>;

export interface PageOptions {
  limit?: number | null;
  before?: number | null;
}

/** 专项页的负责人对话（T1144）：大厅里只和一个专项有关的那部分（仅限主节点） */
interface RoomScope {
  lead: string;
  topics: string[];
}
const keyList = (keys: string[]): Frag => sql.join(keys.map((k: string) => sql`${k}`), sql`, `);
const inKeys = (col: Frag, keys: string[]): Frag => (keys.length ? sql`${col} in (${keyList(keys)})` : sql`false`);
const scopeKeys = (s: RoomScope): string[] => (s.lead ? [s.lead, ...s.topics] : s.topics);

/** 管家交给这位负责人的那几轮（仅限主节点轮次） */
function butlerToLead(butler: string, lead: string): Frag {
  const handed: Frag = sql`jsonb_build_array(jsonb_build_object('key', ${lead}::text))`;
  return sql`turns u join (select a.key, a.seq, a._updated_at as at,
        (select max(p.seq) from turns p where p.topic_key = ${butler} and ${onNode('p', '')} and p.role <> 'owner' and p.seq < a.seq) as prev
      from turns a where a.topic_key = ${butler} and ${onNode('a', '')} and a.role <> 'owner' and a.data->'handed' @> ${handed}) ans
    on u.topic_key = ${butler} and ${onNode('u', '')} and (u.key = ans.key or (u.role = 'owner' and u.seq < ans.seq and u.seq > coalesce(ans.prev, -1)))`;
}
/** 协作：汇总方或协助方是这几位之一 */
function collabIn(keys: string[]): Frag {
  if (!keys.length) return sql`false`;
  return sql`(integrator in (${keyList(keys)}) or exists (select 1 from jsonb_array_elements_text(case when jsonb_typeof(data->'helpers') = 'array'
    then data->'helpers' else '[]'::jsonb end) h(k) where h.k in (${keyList(keys)})))`;
}

function safeJson(s: string): unknown {
  try {
    return JSON.parse(s);
  } catch {
    return null;
  }
}

function jsonRows<T>(v: unknown): T[] {
  const raw: unknown = typeof v === 'string' ? safeJson(v) : v;
  return Array.isArray(raw) ? (raw as T[]) : [];
}

/** Covey 的本周用量快照 → 看板右栏的数：总 token = input + output（input 已含缓存读），缓存命中 = cache_read / input，每日取 daily 最后 7 天 */
function weekFromUsage(u: Record<string, unknown>): {
  series: number[]; tokens: number; tasks: number; topics: number; cachePct: number | null; harnesses: { title: string; tasks: number; tokens: number }[];
} {
  const t: Record<string, unknown> = obj(u.tokens);
  const input: number = num(t.input_tokens);
  const daily: number[] = arr<Record<string, unknown>>(u.daily).slice(-7).map((d: Record<string, unknown>) => num(d.tokens));
  return {
    series: [...new Array<number>(Math.max(0, 7 - daily.length)).fill(0), ...daily],
    tokens: input + num(t.output_tokens),
    tasks: num(u.tasks),
    topics: num(u.topics),
    cachePct: input > 0 ? Math.round((num(t.cache_read_tokens) / input) * 100) : null,
    harnesses: arr<Record<string, unknown>>(u.harnesses).map((h: Record<string, unknown>) => ({ title: str(h.title), tasks: num(h.tasks), tokens: num(h.tokens) })),
  };
}

const NUMF = (col: string, key: string) =>
  sql.raw(`case when jsonb_typeof(${col}->'${key}') = 'number' then (${col}->>'${key}')::float8 end`);

const TURN_COLS = sql`key, seq, role, status, body, data`;

/** v19：一轮的图片，只留认得的字段（id 是十六进制哈希，过期的没有 id） */
function turnImages(v: unknown): TurnImage[] {
  return arr<unknown>(v).map((x: unknown) => obj(x)).filter((x: Record<string, unknown>) => typeof x.id === 'string' && /^[0-9a-f]{0,64}$/u.test(x.id))
    .slice(0, 9).map((x: Record<string, unknown>): TurnImage => ({
      id: str(x.id),
      ...(typeof x.w === 'number' ? { w: x.w } : {}),
      ...(typeof x.h === 'number' ? { h: x.h } : {}),
      kind: x.kind === 'shown' ? 'shown' : 'sent',
      ...(typeof x.note === 'string' && x.note ? { note: x.note.slice(0, 200) } : {}),
      ...(x.gone === true ? { gone: true } : {}),
    }));
}

@Injectable()
export class WorkbenchQueryService {
  constructor(
    @Inject(DRIZZLE_DATABASE) private readonly db: PostgresJsDatabase,
    @Optional() private readonly wake?: WorkbenchWakeService,
    @Optional() private readonly live?: WorkbenchLiveService,
  ) {}

  private questionView(q: QuestionRow): QuestionView {
    const d: Record<string, unknown> = obj(q.data);
    const steward = stewardOf(d.steward);
    const summary = questionSummaryOf(d.summary);
    const decisionPage = oneMinPageOf(d.decision_page);
    const sourceTopics = questionSourcesOf(d.source_topics);
    const sourceTopicKey =
      typeof d.source_topic_key === 'string' && d.source_topic_key.trim()
        ? d.source_topic_key.trim().slice(0, 128)
        : sourceTopics?.[0]?.topic_key;
    const omittedRaw = typeof d.source_topics_omitted === 'number' && Number.isInteger(d.source_topics_omitted)
      ? d.source_topics_omitted
      : 0;
    const questions = arr<Record<string, unknown>>(d.questions).map((item) => {
      if (!item || typeof item !== 'object') return item;
      const mustOwner: boolean | undefined = steward
        ? true
        : typeof item.must_owner === 'boolean'
          ? item.must_owner
          : undefined;
      return mustOwner !== undefined ? { ...item, must_owner: mustOwner } : item;
    });
    return {
      token: q.key,
      topic_key: q.topic_key,
      turn_key: q.turn_key,
      questions: questions as unknown as QuestionView['questions'],
      state: q.state,
      answer: d.answer ?? null,
      ...(steward ? { steward } : {}),
      ...(summary ? { summary } : {}),
      ...(decisionPage ? { decision_page: decisionPage } : {}),
      ...(sourceTopicKey ? { source_topic_key: sourceTopicKey } : {}),
      ...(sourceTopics ? { source_topics: sourceTopics } : {}),
      ...(sourceTopics && omittedRaw > 0 ? { source_topics_omitted: omittedRaw } : {}),
      extras: d.extras === true,
      restorable: d.restorable === true,
      closed_at: typeof d.closed_at === 'number' ? d.closed_at : null,
      asked_at: typeof d.asked_at === 'number' ? d.asked_at : null,
    };
  }

  /** v63 兼容（W52 FEAT-054）：按话题号反查话题路由（先查活跃 topics 表，未命中再兜底 sync_state.topic_archive，零 SQL 迁移） */
  async topicByNumber(number: number, node = ''): Promise<TopicByNumberResponse> {
    if (!Number.isInteger(number) || number < 1 || number > 999999) {
      return { found: false, number };
    }
    const res = await this.db.execute(sql`
      select key, number, title, project_key,
             coalesce(data->>'kind', 'topic') as kind,
             state,
             coalesce(data->>'node', '') as node,
             (data->>'archived' = 'true' or coalesce(data->'archived'->>'at', '') <> '') as archived
      from topics
      where number = ${number}
      order by
        case
          when coalesce(data->>'node', '') = ${node} then 0
          when coalesce(data->>'node', '') = '' then 1
          else 2
        end asc,
        updated_at desc,
        key desc
      limit 1
    `);
    const row = asRows<{
      key: string;
      number: number;
      title: string;
      project_key: string | null;
      kind: string;
      state: string;
      node: string;
      archived: boolean;
    }>(res)[0];
    if (row && row.key) {
      const kind: TopicKind = row.kind === 'butler' ? 'butler' : row.kind === 'lead' ? 'lead' : 'topic';
      return {
        found: true,
        key: row.key,
        number: Number(row.number) || number,
        title: str(row.title),
        kind,
        project_key: row.project_key ? String(row.project_key) : null,
        state: str(row.state) || '空闲',
        ...(row.archived ? { archived: true } : {}),
        ...(row.node ? { node: row.node } : {}),
      };
    }
    try {
      const archRes = await this.db.execute(sql`select value from sync_state where name = 'topic_archive' limit 1`);
      const archVal = asRows<{ value: unknown }>(archRes)[0]?.value;
      const entries: Record<string, unknown>[] = Array.isArray(archVal)
        ? archVal.filter((x): x is Record<string, unknown> => !!x && typeof x === 'object' && !Array.isArray(x))
        : archVal && typeof archVal === 'object'
          ? Object.values(archVal as Record<string, unknown>).filter(
              (x): x is Record<string, unknown> => !!x && typeof x === 'object' && !Array.isArray(x),
            )
          : [];
      const hit = entries.find((e) => Number(e.number) === number && typeof e.key === 'string' && e.key.trim());
      if (hit) {
        const rawKind = str(hit.kind);
        const kind: TopicKind = rawKind === 'butler' ? 'butler' : rawKind === 'lead' ? 'lead' : 'topic';
        return {
          found: true,
          key: str(hit.key).trim(),
          number,
          title: str(hit.title),
          kind,
          project_key: typeof hit.project_key === 'string' && hit.project_key.trim() ? hit.project_key.trim() : null,
          state: str(hit.state) || '空闲',
          archived: true,
          ...(typeof hit.node === 'string' && hit.node.trim() ? { node: hit.node.trim() } : {}),
        };
      }
    } catch {
      // Optional archive fallback; ignore malformed or absent sync_state rows.
    }
    return { found: false, number };
  }

  async syncedAt(node = ''): Promise<string | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${nodeStateName('last_sync', node)}`);
    const row = asRows<{ value: Record<string, unknown> }>(res)[0];
    return row ? str(row.value?.at) || null : null;
  }

  async countTurns(key: string): Promise<number> {
    const res = await this.db.execute(sql`select count(*)::int as n from turns where topic_key = ${key}`);
    const row = asRows<{ n: number }>(res)[0];
    return Number(row?.n ?? 0) || 0;
  }

  private async outboxFor(column: 'topic_key' | 'project_key', key: string, n: number): Promise<OutboxView[]> {
    const res =
      column === 'topic_key'
        ? await this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, payload, state, message,
            _created_at as created_at from outbox where topic_key = ${key} order by seq desc limit ${n}`)
        : await this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, payload, state, message,
            _created_at as created_at from outbox where project_key = ${key} order by seq desc limit ${n}`);
    return asRows<OutboxView>(res);
  }

  private turnView(r: TurnRow): TurnView {
    const d: Record<string, unknown> = obj(r.data);
    return {
      key: r.key,
      seq: r.seq,
      role: r.role,
      status: r.status,
      body: r.body,
      job_id: str(d.job_id) || null,
      started_at: typeof d.started_at === 'number' ? d.started_at : null,
      ended_at: typeof d.ended_at === 'number' ? d.ended_at : null,
      artifacts: artifactsOf(d.artifacts),
      ...(Array.isArray(d.steps) ? { steps: arr<StepView>(d.steps).map((x: StepView) => (typeof x.label === 'string' ? { ...x, label: unescapeHtml(x.label) } : x)) } : {}),
      ...(typeof d.total_steps === 'number' && Number.isFinite(d.total_steps) && d.total_steps > 0 ? { total_steps: Math.round(d.total_steps) } : {}),
      ...(typeof d.first_output === 'number' && Number.isFinite(d.first_output) && d.first_output > 0 ? { first_output: d.first_output } : {}),
      ...(typeof d.last_activity_at === 'number' && Number.isFinite(d.last_activity_at) && d.last_activity_at > 0 ? { last_activity_at: d.last_activity_at } : {}),
      ...(d.has_steps === true ? { has_steps: true } : {}),
      ...(Array.isArray(d.live_events) ? { live_events: arr<LiveProcessEvent>(d.live_events) } : {}),
      ...(Array.isArray(d.plan) ? { plan: arr<PlanItem>(d.plan) } : {}),
      ...(d.usage && typeof d.usage === 'object' ? { usage: obj(d.usage) } : {}),
      ...(typeof d.seconds === 'number' ? { seconds: d.seconds } : {}),
      ...(typeof d.speed === 'number' ? { speed: d.speed } : {}),
      ...(d.context && typeof d.context === 'object' ? { context: obj(d.context) as { used: number; limit: number } } : {}),
      ...(Array.isArray(d.notes) ? { notes: arr<NonNullable<TurnView['notes']>[number]>(d.notes) } : {}),
      ...(Array.isArray(d.started_topics)
        ? { started_topics: arr<NonNullable<TurnView['started_topics']>[number]>(d.started_topics) }
        : {}),
      ...(Array.isArray(d.images) ? { images: turnImages(d.images) } : {}),
      // v58：在跑的这一轮已请求停止、还没停下
      ...(d.stopping === true ? { stopping: true } : {}),
      // v63：流式直推实时阶段、序号、心跳与思考预览
      ...(d.live_stage !== undefined && d.live_stage !== null ? { live_stage: d.live_stage as TurnView['live_stage'] } : {}),
      ...(typeof d.live_seq === 'number' ? { live_seq: d.live_seq } : {}),
      ...(typeof d.heartbeat_at === 'number' ? { heartbeat_at: d.heartbeat_at } : {}),
      ...(typeof d.process_alive === 'boolean' ? { process_alive: d.process_alive } : {}),
      ...(typeof d.ttft_ms === 'number' ? { ttft_ms: d.ttft_ms } : {}),
      ...(d.retry && typeof d.retry === 'object' ? { retry: obj(d.retry) as TurnView['retry'] } : {}),
      ...(d.failover && typeof d.failover === 'object' ? { failover: obj(d.failover) as TurnView['failover'] } : {}),
      ...(typeof d.reasoning_preview === 'string' && d.reasoning_preview ? { reasoning_preview: d.reasoning_preview } : {}),
      ...(typeof d.reasoning_chars === 'number' && d.reasoning_chars > 0 ? { reasoning_chars: d.reasoning_chars } : {}),
      ...(typeof d.track === 'number' && d.track > 0 ? { track: d.track } : {}),
      ...(typeof d.track_seq === 'number' && d.track_seq > 0 ? { track_seq: d.track_seq } : {}),
      ...v4Turn(d),
      ...v31Turn(d),
      ...v34Turn(d),
    };
  }

  private snapTopic(r: SnapTopicRow): SnapshotTopic {
    const kind: TopicKind = r.kind === 'butler' ? 'butler' : r.kind === 'lead' ? 'lead' : 'topic';
    const ctx = obj(r.context);
    return {
      round: num(Number(r.round)),
      started_at: typeof r.started_at === 'number' ? r.started_at : null,
      context: typeof ctx.used === 'number' && typeof ctx.limit === 'number' ? { used: ctx.used, limit: ctx.limit } : null,
      running: r.rdata ? runningNow(obj(r.rdata), r.r_has_body === true) : null,
      key: r.key,
      number: r.number,
      title: r.title,
      kind,
      project_key: r.project_key || null,
      state: r.state,
      unseen: kind !== 'topic' ? false : r.unseen,
      updated_at: num(r.updated_at),
      harness: r.harness ?? '',
      model: r.model ?? '',
      ...(r.model_name ? { model_name: r.model_name } : {}),
      ...(r.workspace ? { workspace: r.workspace } : {}),
      ...(r.node ? { node: r.node } : {}),
      ...(Array.isArray(r.subagents) && r.subagents.length ? { subagents: arr<SubagentCard>(r.subagents) } : {}),
      ...(Array.isArray(r.councils) && r.councils.length ? { councils: arr<CouncilView>(r.councils) } : {}),
      ...(Array.isArray(r.queued_inputs) && r.queued_inputs.length ? { queued_inputs: arr<QueuedInputView>(r.queued_inputs) } : {}),
      latest: oneLine(r.latest ?? ''),
      latest_role: r.latest_role ?? '',
      ...v4Topic(r),
    };
  }

  private async archiveState(): Promise<{ legacy: Set<string>; overrides: Record<string, { archived: boolean; at: number }> }> {
    const res = await this.db.execute(sql`select payload from outbox where op_id = 'web-archived-topics'`);
    const p = obj(asRows<{ payload: unknown }>(res)[0]?.payload);
    const keys = arr<unknown>(p.keys).filter((k: unknown): k is string => typeof k === 'string' && !!k);
    const rawOverrides = obj(p.overrides);
    const nowSec: number = Date.now() / 1000;
    const overrides: Record<string, { archived: boolean; at: number }> = {};
    for (const [k, v] of Object.entries(rawOverrides)) {
      const d = obj(v);
      const at = typeof d.at === 'number' && Number.isFinite(d.at) ? d.at : 0;
      if (typeof d.archived === 'boolean' && at > 0 && nowSec - at < 25) {
        overrides[k] = { archived: d.archived, at };
      }
    }
    return { legacy: new Set<string>(keys), overrides };
  }

  private resolveTopicArchived(
    t: SnapshotTopic,
    coveySupportsArchive: boolean,
    state: { legacy: Set<string>; overrides: Record<string, { archived: boolean; at: number }> },
  ): boolean {
    if (t.kind !== 'topic') return false;
    const ov = state.overrides[t.key];
    if (ov && t.updated_at <= ov.at + 2) return ov.archived;
    if (coveySupportsArchive) return t.archived === true;
    return t.archived === true || state.legacy.has(t.key);
  }

  /** 归档或取消归档话题：v60 起发 topic_archive 由 Covey 持久化（支持新消息自动解封与取消归档记保留偏好），同时兼容旧版 Covey */
  async setTopicArchived(key: string, archived: boolean, why = ''): Promise<ArchiveTopicResponse> {
    const k: string = str(key).trim();
    if (!isId(k)) throw new BadRequestException('话题 key 不合法');
    const cleanWhy: string = str(why).trim().slice(0, 120);
    const topicRow = asRows<{ node: string }>(await this.db.execute(sql`select coalesce(data->>'node', '') as node from topics where key = ${k} limit 1`))[0];
    const node: string = str(topicRow?.node);
    const settingsSnap = await this.snapshotData(nodeStateName('settings', node));
    const ops = arr<unknown>(settingsSnap?.ops).filter((x: unknown): x is string => typeof x === 'string');
    const supportsCoveyArchive: boolean = ops.includes('topic_archive');
    const nowSec: number = Date.now() / 1000;
    const at: string = new Date().toISOString();
    if (supportsCoveyArchive) {
      const opId = `arch-${Math.random().toString(36).slice(2, 10)}-${Date.now().toString(36)}`;
      const opPayload: Record<string, unknown> = { archived, ...(cleanWhy ? { why: cleanWhy } : {}), ...(node ? { _node: node } : {}) };
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload)
          values (${opId}, 'topic_archive', ${k}, null, ${JSON.stringify(opPayload)}::jsonb)
          on conflict (op_id) do nothing`,
      );
      this.wake?.notifyInbox();
      const initVal: string = JSON.stringify({ keys: [], overrides: { [k]: { archived, at: nowSec } }, at });
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
          values ('web-archived-topics', 'archive_state', null, null, ${initVal}::jsonb, 'done', '')
          on conflict (op_id) do update set
            payload = jsonb_build_object(
              'keys',
              (select coalesce(jsonb_agg(elem), '[]'::jsonb)
                from jsonb_array_elements(
                  case when jsonb_typeof(outbox.payload->'keys') = 'array' then outbox.payload->'keys' else '[]'::jsonb end
                ) as elem
                where elem <> to_jsonb(${k}::text)),
              'overrides',
              jsonb_set(
                case when jsonb_typeof(outbox.payload->'overrides') = 'object' then outbox.payload->'overrides' else '{}'::jsonb end,
                array[${k}::text],
                jsonb_build_object('archived', ${archived}::boolean, 'at', ${nowSec}::double precision),
                true
              ),
              'at', ${at}::text
            ),
            state = 'done',
            _updated_at = now()`,
      );
    } else if (archived) {
      const initVal: string = JSON.stringify({ keys: [k], overrides: {}, at });
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
          values ('web-archived-topics', 'archive_state', null, null, ${initVal}::jsonb, 'done', '')
          on conflict (op_id) do update set
            payload = jsonb_build_object(
              'keys',
              (select coalesce(jsonb_agg(elem), '[]'::jsonb)
                from jsonb_array_elements(
                  case when jsonb_typeof(outbox.payload->'keys') = 'array' then outbox.payload->'keys' else '[]'::jsonb end
                ) as elem
                where elem <> to_jsonb(${k}::text)) || jsonb_build_array(${k}::text),
              'overrides',
              (case when jsonb_typeof(outbox.payload->'overrides') = 'object' then outbox.payload->'overrides' else '{}'::jsonb end)
                - ${k}::text,
              'at', ${at}::text
            ),
            state = 'done',
            _updated_at = now()`,
      );
    } else {
      const initVal: string = JSON.stringify({ keys: [], overrides: {}, at });
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
          values ('web-archived-topics', 'archive_state', null, null, ${initVal}::jsonb, 'done', '')
          on conflict (op_id) do update set
            payload = jsonb_build_object(
              'keys',
              (select coalesce(jsonb_agg(elem), '[]'::jsonb)
                from jsonb_array_elements(
                  case when jsonb_typeof(outbox.payload->'keys') = 'array' then outbox.payload->'keys' else '[]'::jsonb end
                ) as elem
                where elem <> to_jsonb(${k}::text)),
              'overrides',
              (case when jsonb_typeof(outbox.payload->'overrides') = 'object' then outbox.payload->'overrides' else '{}'::jsonb end)
                - ${k}::text,
              'at', ${at}::text
            ),
            state = 'done',
            _updated_at = now()`,
      );
    }
    return { ok: true, key: k, archived };
  }

  private async customTitles(): Promise<Record<string, string>> {
    const res = await this.db.execute(sql`select payload from outbox where op_id = 'web-topic-titles'`);
    const row = asRows<{ payload: unknown }>(res)[0];
    const raw = obj(obj(row?.payload).titles);
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(raw)) {
      if (typeof v === 'string' && v.trim()) out[k] = v.trim();
    }
    return out;
  }

  /** 重命名话题（存 outbox 的专用行 web-topic-titles，state='done' 不进 Covey 收件箱；行内原子增删指定话题键，满足妙搭 RLS 主人读写策略，跨设备同步；传空串恢复原标题） */
  async setTopicTitle(key: string, title: string): Promise<RenameTopicResponse> {
    const k: string = str(key).trim();
    if (!isId(k)) throw new BadRequestException('话题 key 不合法');
    const clean: string = str(title).replace(/\s+/gu, ' ').trim().slice(0, 120);
    const at: string = new Date().toISOString();
    if (clean) {
      const initVal: string = JSON.stringify({ titles: { [k]: clean }, at });
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
          values ('web-topic-titles', 'title_state', null, null, ${initVal}::jsonb, 'done', '')
          on conflict (op_id) do update set
            payload = jsonb_build_object(
              'titles',
              (case when jsonb_typeof(outbox.payload->'titles') = 'object' then outbox.payload->'titles' else '{}'::jsonb end)
                || jsonb_build_object(${k}::text, ${clean}::text),
              'at', ${at}::text
            ),
            state = 'done',
            _updated_at = now()`,
      );
    } else {
      const initVal: string = JSON.stringify({ titles: {}, at });
      await this.db.execute(
        sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
          values ('web-topic-titles', 'title_state', null, null, ${initVal}::jsonb, 'done', '')
          on conflict (op_id) do update set
            payload = jsonb_build_object(
              'titles',
              (case when jsonb_typeof(outbox.payload->'titles') = 'object' then outbox.payload->'titles' else '{}'::jsonb end)
                - ${k}::text,
              'at', ${at}::text
            ),
            state = 'done',
            _updated_at = now()`,
      );
    }
    return { ok: true, key: k, title: clean };
  }

  private async seenWatermarks(): Promise<Record<string, number>> {
    const res = await this.db.execute(sql`select payload from outbox where op_id = 'web-seen-topics'`);
    const row = asRows<{ payload: unknown }>(res)[0];
    const raw = obj(obj(row?.payload).seen);
    const out: Record<string, number> = {};
    for (const [k, v] of Object.entries(raw)) {
      if (typeof v === 'number' && Number.isFinite(v) && v > 0) out[k] = v;
    }
    return out;
  }

  /** 网页侧持久化话题已读水位（存 outbox 专用行 web-seen-topics，state='done' 不进 Covey 收件箱，满足妙搭 RLS 主人读写策略）：
   * 按页面实际看到的版本 seenAt 与已有水位取 GREATEST 单调合并；即使副节点不支持 seen 或延迟回推，刷新也不回弹，且晚到的旧 seen 绝不覆盖新一轮 */
  private async recordWebSeen(topicKey: string, seenAt: number): Promise<void> {
    const k: string = str(topicKey).trim();
    if (!k || !Number.isFinite(seenAt) || seenAt <= 0) return;
    const at: string = new Date().toISOString();
    const initVal: string = JSON.stringify({ seen: { [k]: seenAt }, at });
    await this.db.execute(
      sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
        values ('web-seen-topics', 'seen_state', null, null, ${initVal}::jsonb, 'done', '')
        on conflict (op_id) do update set
          payload = jsonb_build_object(
            'seen',
            (case when jsonb_typeof(outbox.payload->'seen') = 'object' then outbox.payload->'seen' else '{}'::jsonb end)
              || jsonb_build_object(
                ${k}::text,
                greatest(
                  case
                    when jsonb_typeof(outbox.payload->'seen'->${k}::text) = 'number'
                    then (outbox.payload->'seen'->>${k}::text)::double precision
                    else 0::double precision
                  end,
                  ${seenAt}::double precision
                )
              ),
            'at', ${at}::text
          ),
          state = 'done',
          _updated_at = now()`,
    );
  }

  private applyTopicSeen(t: SnapshotTopic, seenMap: Record<string, number>): SnapshotTopic {
    if (t.kind !== 'topic') return t;
    if (!t.unseen && t.tone !== 'result') return t;
    const seenAt: number | undefined = seenMap[t.key];
    if (typeof seenAt !== 'number' || seenAt < t.updated_at) return t;
    return { ...t, unseen: false, ...(t.tone === 'result' ? { tone: 'done' } : {}) };
  }

  /** 单条 SQL 合并读取 3 条网页哨兵行（归档、重命名、已读水位），替代 3 次独立点查 */
  private async readWebSentinels(): Promise<{
    archState: { legacy: Set<string>; overrides: Record<string, { archived: boolean; at: number }> };
    titleMap: Record<string, string>;
    seenMap: Record<string, number>;
  }> {
    const res = await this.db.execute(
      sql`select op_id, payload from outbox where op_id in ('web-archived-topics', 'web-topic-titles', 'web-seen-topics')`,
    );
    const byId = new Map<string, unknown>();
    for (const r of asRows<{ op_id: string; payload: unknown }>(res)) byId.set(r.op_id, r.payload);
    // 1) archiveState
    const ap = obj(byId.get('web-archived-topics'));
    const keys = arr<unknown>(ap.keys).filter((k: unknown): k is string => typeof k === 'string' && !!k);
    const rawOverrides = obj(ap.overrides);
    const nowSec: number = Date.now() / 1000;
    const overrides: Record<string, { archived: boolean; at: number }> = {};
    for (const [k, v] of Object.entries(rawOverrides)) {
      const d = obj(v);
      const at = typeof d.at === 'number' && Number.isFinite(d.at) ? d.at : 0;
      if (typeof d.archived === 'boolean' && at > 0 && nowSec - at < 25) {
        overrides[k] = { archived: d.archived, at };
      }
    }
    // 2) customTitles
    const rawTitles = obj(obj(byId.get('web-topic-titles')).titles);
    const titleMap: Record<string, string> = {};
    for (const [k, v] of Object.entries(rawTitles)) {
      if (typeof v === 'string' && v.trim()) titleMap[k] = v.trim();
    }
    // 3) seenWatermarks
    const rawSeen = obj(obj(byId.get('web-seen-topics')).seen);
    const seenMap: Record<string, number> = {};
    for (const [k, v] of Object.entries(rawSeen)) {
      if (typeof v === 'number' && Number.isFinite(v) && v > 0) seenMap[k] = v;
    }
    return { archState: { legacy: new Set<string>(keys), overrides }, titleMap, seenMap };
  }

  /** 单条 SQL 合并读取 snapshot 所需的 sync_state（last_sync / asks / settings），3 SQL -> 1 SQL */
  private async readSnapshotStates(node: string): Promise<{
    syncedAt: string | null;
    asks: Record<string, unknown> | null;
    settingsSnap: Record<string, unknown> | null;
  }> {
    const syncName = nodeStateName('last_sync', node);
    const asksName = nodeStateName('asks', node);
    const settingsName = nodeStateName('settings', node);
    const res = await this.db.execute(
      sql`select name, value from sync_state where name in (${syncName}, ${asksName}, ${settingsName})`,
    );
    const byName = new Map<string, Record<string, unknown>>();
    for (const r of asRows<{ name: string; value: unknown }>(res)) byName.set(r.name, obj(r.value));
    const at = str(byName.get(syncName)?.at);
    const asksVal = byName.get(asksName);
    const settingsVal = byName.get(settingsName);
    return {
      syncedAt: at || null,
      asks: asksVal?.data ? obj(asksVal.data) : null,
      settingsSnap: settingsVal?.data ? obj(settingsVal.data) : null,
    };
  }

  /** 生成 /api/snapshot 弱 ETag（T379）：仅 1 条轻 SQL，数据未变直接 304 跳过全量查库与序列化 */
  async snapshotEtag(node = '', buildStamp = ''): Promise<string> {
    const syncName = nodeStateName('last_sync', node);
    const asksName = nodeStateName('asks', node);
    const settingsName = nodeStateName('settings', node);
    const res = await this.db.execute(sql`select
      coalesce((select max(_updated_at)::text from sync_state where name in (${syncName}, ${asksName}, ${settingsName})), '') as s_at,
      coalesce((select max(_updated_at)::text from outbox where op_id in ('web-archived-topics', 'web-topic-titles', 'web-seen-topics')), '') as o_at,
      coalesce((select extract(epoch from (now() - _updated_at))::float8 from outbox where op_id = 'web-archived-topics'), 999.0) as arch_age`);
    const row = asRows<{ s_at: string; o_at: string; arch_age: number }>(res)[0];
    const archBucket = row && num(row.arch_age, 999) < 30 ? String(Math.floor(Date.now() / 5000)) : '0';
    const raw = `${node}|${buildStamp}|${row?.s_at ?? ''}|${row?.o_at ?? ''}|${archBucket}`;
    const hash = createHash('sha1').update(raw).digest('base64url').slice(0, 16);
    return `W/"snap-${hash}"`;
  }

  /** 侧栏、看板、专项页的列表都从这里来：5 条 SQL 并行，一次返回 */
  /** node：读哪台机器的（页面带 x-covey-node 请求头），主节点 ''。专项只在主节点 */
  async snapshot(node = ''): Promise<SnapshotResponse> {
    const [topicRes, projectRes, questionRes, states, sentinels] = await Promise.all([
      this.db.execute(sql`${SNAP_TOPICS} where ${onNode('t', node)} order by t.updated_at desc`),
      node ? Promise.resolve([]) : this.db.execute(sql`select key, title, status, updated_at, data - 'progress_nodes' as data from projects order by updated_at desc`),
      this.db.execute(sql`select key, topic_key, turn_key, state, data from questions q where state = 'open' and ${onNode('q', node)}`),
      this.readSnapshotStates(node),
      this.readWebSentinels(),
    ]);
    const { syncedAt, asks, settingsSnap } = states;
    const { archState, titleMap, seenMap } = sentinels;
    const coveyArchiveOn: boolean = arr<unknown>(settingsSnap?.ops).includes('topic_archive');
    const all: SnapshotTopic[] = asRows<SnapTopicRow>(topicRes).map((r: SnapTopicRow) => {
      const t: SnapshotTopic = this.applyTopicSeen(this.snapTopic(r), seenMap);
      const customTitle: string | undefined = titleMap[t.key];
      const archived: boolean = this.resolveTopicArchived(t, coveyArchiveOn, archState);
      if (!customTitle && archived === (t.archived === true)) return t;
      const next: SnapshotTopic = { ...t, ...(customTitle ? { title: customTitle } : {}) };
      if (archived) next.archived = true;
      else delete next.archived;
      return next;
    });
    // 网页里 kind=butler 的话题只留一个（updated_at 最新，已按它倒序）；别的机器不暴露管家和专项负责人
    const butler: SnapshotTopic | undefined = node ? undefined : all.find((t: SnapshotTopic) => t.kind === 'butler');
    const topics: SnapshotTopic[] = node
      ? all.filter((t: SnapshotTopic) => t.kind !== 'butler' && t.kind !== 'lead')
      : all.filter((t: SnapshotTopic) => t.kind !== 'butler' || t === butler);
    const questions: QuestionView[] = asRows<QuestionRow>(questionRes).map((q: QuestionRow) => this.questionView(q));
    const stewardTaken = new Set<string>(questions.filter((q: QuestionView) => !!q.steward).map((q: QuestionView) => q.topic_key));
    // O(P+T) 按 project_key 预分组，替代 O(P×T) 重复遍历
    const topicsByProject = new Map<string, SnapshotTopic[]>();
    for (const t of topics) {
      if (!t.project_key || t.kind === 'lead') continue;
      let list = topicsByProject.get(t.project_key);
      if (!list) {
        list = [];
        topicsByProject.set(t.project_key, list);
      }
      list.push(t);
    }
    const projects: SnapshotProject[] = asRows<ProjectRow>(projectRes).map((p: ProjectRow): SnapshotProject => {
      const d: Record<string, unknown> = obj(p.data);
      const own: SnapshotTopic[] = topicsByProject.get(p.key) ?? [];
      const reviews = d.is_steward === true ? answeredReviewsOf(d.answered_reviews) : undefined;
      let waitingCount = 0;
      let runningCount = 0;
      for (const t of own) {
        if (t.state === '等你' && (d.is_steward === true || !stewardTaken.has(t.key))) waitingCount += 1;
        else if (t.state === '在做') runningCount += 1;
      }
      return {
        key: p.key,
        avatar: str(d.avatar),
        title: p.title,
        goal: str(d.goal),
        status: p.status,
        status_reason: str(d.status_reason),
        lead_topic_key: str(d.lead_topic_key) || null,
        ...(isProgressSummary(d.progress_summary) ? { progress_summary: d.progress_summary } : {}),
        ...(d.is_steward === true ? { is_steward: true, coordinating_count: num(d.coordinating_count) } : {}),
        ...(d.is_steward === true && Array.isArray(d.coordinating) ? { coordinating: d.coordinating.filter(isId) } : {}),
        ...(reviews ? { answered_reviews: reviews } : {}),
        started_at: typeof d.started_at === 'number' ? d.started_at : null,
        topic_keys: arr<string>(d.topic_keys),
        memory: arr<MemoryItem>(d.memory),
        ...(/^[0-9a-f]{1,64}$/u.test(str(d.memory_version)) ? { memory_version: str(d.memory_version) } : {}),
        library: arr<LibraryItem>(d.library),
        updated_at: num(p.updated_at),
        ...(typeof d.pinned_at === 'number' && Number.isFinite(d.pinned_at) && d.pinned_at > 0 ? { pinned_at: d.pinned_at } : {}),
        ...(d.lane === 'main' || d.lane === 'side' ? { lane: d.lane } : {}),
        ...(d.expired === true ? { expired: true } : {}),
        counts: {
          topics: own.length,
          waiting: waitingCount,
          running: runningCount,
        },
      };
    });
    const counted: SettingsAsks | undefined = asksOf(asks);
    const stewardName = str(obj(obj(settingsSnap?.config).steward).name);
    return {
      synced_at: syncedAt,
      butler_key: butler?.key ?? null,
      ...(stewardName ? { steward_name: stewardName } : {}),
      projects,
      topics,
      questions,
      // v34：Covey 算好的要你处理，和话题同一步推来；旧 Covey 没推过就不带，网页自己数
      ...(counted ? { asks: counted } : {}),
    };
  }

  /** 子 Agent 完整对话页（R5）：用 JSONB @> 走 GIN 索引直接命中父话题，替代全表拉取线性扫描 */
  async subagent(threadId: string): Promise<SubagentDetailResponse> {
    const tid: string = str(threadId).trim();
    if (!isId(tid)) throw new BadRequestException('threadId 不合法');
    const [parentRes, turnRes, titleMap] = await Promise.all([
      this.db.execute(sql`select key, number, title, data->>'workspace' as workspace, data->>'node' as node,
          coalesce(nullif(data->>'kind', ''), 'topic') as kind, data->'subagents' as subagents
        from topics
        where jsonb_typeof(data->'subagents') = 'array'
          and data->'subagents' @> jsonb_build_array(jsonb_build_object('thread_id', ${tid}::text))
        limit 5`),
      this.db.execute(sql`select key, seq, role, status, body, data from turns
        where topic_key = ${`subagent:${tid}`} order by seq asc`),
      this.customTitles(),
    ]);
    let card: SubagentCard | null = null;
    let parent: SubagentDetailResponse['parent'] = null;
    let parentNode = '';
    for (const row of asRows<{ key: string; number: number | null; title: string; workspace: string | null; node: string | null; kind: string; subagents: unknown }>(parentRes)) {
      const rNode: string = str(row.node);
      if (rNode && (row.kind === 'butler' || row.kind === 'lead')) continue;
      const list: SubagentCard[] = arr<SubagentCard>(row.subagents);
      const hit: SubagentCard | undefined = list.find((c: SubagentCard) => c && c.thread_id === tid);
      if (hit) {
        card = hit;
        parentNode = rNode;
        parent = {
          key: row.key,
          number: row.number,
          title: titleMap[row.key] || row.title,
          workspace: row.workspace ?? '',
          ...(rNode ? { node: rNode } : {}),
        };
        break;
      }
    }
    if (!card) throw new NotFoundException('没有找到这个子 Agent');
    const syncedAt: string | null = await this.syncedAt(parentNode);
    const turns: SubagentTurnView[] = asRows<TurnRow>(turnRes)
      .filter((r: TurnRow) => str(obj(r.data).node) === parentNode)
      .map((r: TurnRow): SubagentTurnView => {
        const d: Record<string, unknown> = obj(r.data);
        return {
          key: r.key,
          seq: r.seq,
          role: r.role,
          status: r.status,
          body: r.body,
          started_at: typeof d.started_at === 'number' ? d.started_at : null,
          ended_at: typeof d.ended_at === 'number' ? d.ended_at : null,
          thinking: arr<string>(d.thinking).filter((x: unknown): x is string => typeof x === 'string' && !!x.trim()),
          tool_calls: arr<SubagentToolCall>(d.tool_calls),
        };
      });
    return { card, parent, turns, synced_at: syncedAt };
  }

  /**
   * after：增量取数的起点（seq），只取它之后的和在跑的。since（上一次响应的 cursor）：另外带上这之后改过的轮次，排在在跑那一轮
   * 前面、后来才补全的那几行（你那一行的图后传上来、编辑并进原消息、答题记上回答）也换成新的，不用刷新页面。每次响应都带 cursor，
   * 和快照一样是数据库的 now() 往前留 5 秒；since 不合法就当没带。
   * T379：由串行 3 轮 11 条 SQL 压平为 1 轮并发 SQL，削减 2 个串行 DB RTT。
   */
  async turns(key: string, after: number | null, sinceRaw: string | null = null, liveOnly = false): Promise<TurnsResponse> {
    const sinceMs: number = sinceRaw ? Date.parse(sinceRaw) : NaN;
    const since: string | null = Number.isNaN(sinceMs) ? null : new Date(sinceMs).toISOString();
    const changed = since ? sql` or _updated_at > ${since}::timestamptz` : sql``;
    if (liveOnly) {
      // v63 SSE 降级短轮询快路径：仅拉取话题头、运行中/增量轮次与最新问题，叠加进程内 TurnLiveStore 热缓存
      const [headRes, turnRes, qRes] = await Promise.all([
        this.db.execute(sql`select ${SNAP_TOPICS_COLS},
            now() - make_interval(secs => 5) as cursor_at,
            coalesce((select max(seq) from turns where topic_key = t.key), 0)::int as max_seq,
            (select title from projects p where p.key = t.project_key) as project_title
          ${SNAP_TOPICS_FROM} where t.key = ${key}`),
        after === null
          ? this.db.execute(sql`select ${TURN_COLS} from turns where topic_key = ${key}
              and (status = 'running' or seq >= coalesce((select max(seq) - 1 from turns where topic_key = ${key}), 0))
              order by seq asc limit 20`)
          : this.db.execute(sql`select ${TURN_COLS} from turns where topic_key = ${key}
              and (seq > ${after} or status = 'running'${changed}) order by seq asc limit 50`),
        this.db.execute(sql`select key, topic_key, turn_key, state, data from questions
          where topic_key = ${key} and (state = 'open' or data->>'restorable' = 'true') order by _created_at desc limit 1`),
      ]);
      type LiveHead = SnapTopicRow & { cursor_at?: string | Date; max_seq?: number | string | null; project_title?: string | null };
      const head: LiveHead | undefined = asRows<LiveHead>(headRes)[0];
      if (!head) throw new NotFoundException('没有这个话题');
      const q: QuestionRow | undefined = asRows<QuestionRow>(qRes)[0];
      const builtHead: SnapshotTopic = this.snapTopic(head);
      const liveLimit = after === null ? 20 : 50;
      const liveTurns: TurnView[] = asRows<TurnRow>(turnRes).map((r: TurnRow) => {
        const view = this.turnView(r);
        return this.live ? this.live.applyOverlayToTurn(key, view) : view;
      });
      const liveMaxSeq = head.max_seq !== undefined && head.max_seq !== null ? Number(head.max_seq) : NaN;
      return {
        topic: { ...builtHead, workspace: head.workspace ?? '', project_title: head.project_title ?? null },
        turns: liveTurns,
        cursor: new Date(head.cursor_at ?? Date.now()).toISOString(),
        question: q ? this.questionView(q) : null,
        outbox: [],
        ...(liveTurns.length >= liveLimit ? { truncated: true } : {}),
        ...(Number.isFinite(liveMaxSeq) ? { max_seq: liveMaxSeq } : {}),
      };
    }
    const [headRes, turnRes, qRes, outbox, collabs, sentinels, settingsRes] = await Promise.all([
      this.db.execute(sql`select ${SNAP_TOPICS_COLS},
          now() - make_interval(secs => 5) as cursor_at,
          coalesce((select max(seq) from turns where topic_key = t.key), 0)::int as max_seq,
          t.data->'memory' as topic_memory,
          (select title from projects p where p.key = t.project_key) as project_title
        ${SNAP_TOPICS_FROM} where t.key = ${key}`),
      after === null
        ? this.db.execute(sql`select * from (select ${TURN_COLS} from turns where topic_key = ${key}
            order by seq desc limit 200) x order by seq asc`)
        : this.db.execute(sql`select ${TURN_COLS} from turns where topic_key = ${key}
            and (seq > ${after} or status = 'running'${changed}) order by seq asc limit 500`),
      this.db.execute(sql`select key, topic_key, turn_key, state, data from questions
        where topic_key = ${key} and (state = 'open' or data->>'restorable' = 'true') order by _created_at desc limit 1`),
      this.outboxFor('topic_key', key, 20),
      collabRows(() => this.db.execute(sql`select key, data from collabs
        where (integrator = ${key} or data->'helpers' @> jsonb_build_array(${key}::text))
          ${after === null ? sql`` : sql`and (state = 'open' or _updated_at > now() - interval '2 hours')`}
        order by updated_at desc limit 20`)),
      this.readWebSentinels(),
      this.db.execute(sql`select name, value from sync_state where name = 'settings' or name like 'settings@%'`),
    ]);
    type HeadWithExtra = SnapTopicRow & { cursor_at?: string | Date; max_seq?: number | string | null; topic_memory?: unknown; project_title?: string | null };
    const head: HeadWithExtra | undefined = asRows<HeadWithExtra>(headRes)[0];
    if (!head) throw new NotFoundException('没有这个话题');
    const q: QuestionRow | undefined = asRows<QuestionRow>(qRes)[0];
    const memory: MemoryItem[] = arr<MemoryItem>(head.topic_memory);
    const { archState, titleMap, seenMap } = sentinels;
    const targetSettingsName = nodeStateName('settings', str(head.node));
    const settingsRow = asRows<{ name: string; value: unknown }>(settingsRes).find((r) => r.name === targetSettingsName);
    const settingsSnap = settingsRow ? obj(obj(settingsRow.value).data) : null;
    const builtHead: SnapshotTopic = this.applyTopicSeen(this.snapTopic(head), seenMap);
    const customTitle: string | undefined = titleMap[builtHead.key];
    if (customTitle) builtHead.title = customTitle;
    const headArchived: boolean = this.resolveTopicArchived(builtHead, arr<unknown>(settingsSnap?.ops).includes('topic_archive'), archState);
    if (headArchived) builtHead.archived = true;
    else delete builtHead.archived;
    const allTurns = asRows<TurnRow>(turnRes).map((r: TurnRow) => {
      const view = this.turnView(r);
      return this.live ? this.live.applyOverlayToTurn(key, view) : view;
    });
    const fullMaxSeq = head.max_seq !== undefined && head.max_seq !== null ? Number(head.max_seq) : NaN;
    return {
      topic: { ...builtHead, workspace: head.workspace ?? '', project_title: head.project_title ?? null },
      turns: allTurns,
      cursor: new Date(head.cursor_at ?? Date.now()).toISOString(),
      question: q ? this.questionView(q) : null,
      outbox,
      ...(after !== null && allTurns.length >= 500 ? { truncated: true } : {}),
      ...(Number.isFinite(fullMaxSeq) ? { max_seq: fullMaxSeq } : {}),
      ...(collabs.length ? { collabs } : {}),
      ...(memory.length ? { memory } : {}),
    };
  }

  /** 大厅：管家的对话、各负责人的对话、结论发到私聊的话题轮次，一条时间线（前端按时间排）。
   * after 省略 = 各取最近一段；after 是上次的 cursor（行的 _updated_at），只取这之后改过的和在跑的。
   * K3（T1082）：不带 after、带 limit 或 before 时按一条时间线分页（roomPage）。
   * project（T1144）：专项页的负责人对话，只取这个专项的那部分（RoomScope）；分页和增量都只在这部分里算，且始终严格只读主节点数据 */
  async room(after: string | null, page: PageOptions = {}, project: string | null = null): Promise<RoomResponse> {
    const since = after && !Number.isNaN(Date.parse(after)) ? new Date(after).toISOString() : null;
    const [butlerRes, scope] = await Promise.all([
      this.db.execute(sql`select key from topics t
        where t.data->>'kind' = 'butler' and ${onNode('t', '')} order by t.updated_at desc limit 1`),
      project ? this.roomScope(project) : Promise.resolve(null),
    ]);
    const butler: string | null = asRows<{ key: string }>(butlerRes)[0]?.key ?? null;
    const paged: boolean = !since && (typeof page.limit === 'number' || typeof page.before === 'number' || !!scope);
    if (paged) return this.roomPage(butler, page, scope);
    const fresh = since ? sql`and (u._updated_at > ${since}::timestamptz or u.status = 'running')` : sql``;
    const keys: string[] = scope ? scopeKeys(scope) : [];
    const collabWhere: Frag[] = [...(since ? [sql`_updated_at > ${since}::timestamptz`] : []), ...(scope ? [collabIn(keys)] : [])];
    const cols = sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at`;
    const butlerTurns = (): Promise<unknown> => {
      if (!butler || (scope && !scope.lead)) return Promise.resolve([]);
      // 专项：你说的那句没变、它的回答刚交给这位负责人时，你说的那句也要带上（页面靠回答认出它的去向）
      if (scope) {
        return this.db.execute(sql`select ${cols} from ${butlerToLead(butler, scope.lead)}
          ${since ? sql`where (u._updated_at > ${since}::timestamptz or ans.at > ${since}::timestamptz or u.status = 'running')` : sql``}
          order by u.seq desc limit ${ROOM_BUTLER + 1}`);
      }
      return this.db.execute(sql`select * from (select ${cols} from turns u where u.topic_key = ${butler} and ${onNode('u', '')} ${fresh} order by u.seq desc limit ${ROOM_BUTLER + 1}) x`);
    };
    const [mineRes, leadsRes, relayedRes, outRes, collabRes, cursorRes] = await Promise.all([
      butlerTurns(),
      scope
        ? this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${scope.lead} and ${onNode('u', '')} and u.role <> 'event' ${fresh}
            order by u.seq desc limit ${ROOM_LEAD + 1}`)
        : this.db.execute(sql`select * from (select ${cols}, row_number() over (partition by u.topic_key order by u.seq desc) as rn
            from turns u where u.topic_key in (select key from topics t where t.data->>'kind' = 'lead' and ${onNode('t', '')}) and ${onNode('u', '')} ${fresh}) x where x.rn <= ${ROOM_LEAD + 1}`),
      this.db.execute(sql`select ${cols} from turns u
          where ${RELAYED} and ${onNode('u', '')}${scope ? sql` and ${inKeys(sql`u.topic_key`, scope.topics)}` : sql``} ${fresh} order by ${RELAYED_AT} desc limit ${ROOM_RELAYED + 1}`),
      this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
          from outbox o where o.kind = 'say' and coalesce(o.payload->>'_node', '') = ''
            and (o.topic_key is null or o.topic_key = '' or not exists (
              select 1 from topics t where t.key = o.topic_key and coalesce(t.data->>'node', '') <> ''))
            and (o.payload->>'room' = 'true' or o.topic_key = ${butler ?? ''})${scope ? sql` and ${inKeys(sql`o.topic_key`, keys)}` : sql``}
          order by o.seq desc limit 40`),
      // v31：最近的协作，和轮次一样按 cursor（行的 _updated_at）增量取
      this.db.execute(sql`select key, data, _updated_at as at from collabs${collabWhere.length ? sql` where ${sql.join(collabWhere, sql` and `)}` : sql``}
          order by updated_at desc limit 40`)
        .catch((e: unknown) => { if (missingTable(e)) return []; throw e; }),
      this.db.execute(sql`select now() - make_interval(secs => ${CURSOR_OVERLAP_S}) as c`),
    ]);
    // 多查一条判断截断：刚好取满上限不算截断，真正超过才置 truncated=true
    let truncated = false;
    const rawMine: RoomRow[] = asRows<RoomRow>(mineRes);
    const mine: RoomRow[] = rawMine.length > ROOM_BUTLER ? (truncated = true, rawMine.slice(0, ROOM_BUTLER)) : rawMine;
    const rawLeads: (RoomRow & { rn?: number | string })[] = asRows<RoomRow & { rn?: number | string }>(leadsRes);
    let leads: RoomRow[];
    if (scope) {
      leads = rawLeads.length > ROOM_LEAD ? (truncated = true, rawLeads.slice(0, ROOM_LEAD)) : rawLeads;
    } else {
      const leadCounts = new Map<string, number>();
      leads = [];
      for (const r of rawLeads) {
        const c: number = (leadCounts.get(r.topic_key) ?? 0) + 1;
        leadCounts.set(r.topic_key, c);
        if (c > ROOM_LEAD) {
          truncated = true;
        } else {
          leads.push(r);
        }
      }
    }
    const rawRelayed: RoomRow[] = asRows<RoomRow>(relayedRes);
    const relayed: RoomRow[] = rawRelayed.length > ROOM_RELAYED ? (truncated = true, rawRelayed.slice(0, ROOM_RELAYED)) : rawRelayed;
    const rows: RoomRow[] = [...mine, ...leads, ...relayed];
    const { turns } = this.roomTurns(rows, since);
    const maxSeqKeys: string[] = [...new Set<string>([
      ...rows.map((r: RoomRow) => r.topic_key),
      ...(scope?.lead ? [scope.lead] : []),
      ...(!scope && butler ? [butler] : []),
    ].filter(Boolean))];
    const topicMaxSeq: Record<string, number> = {};
    if (maxSeqKeys.length) {
      const maxRes = await this.db.execute(sql`select u.topic_key, max(u.seq)::int as max_seq
        from turns u where u.topic_key in (${keyList(maxSeqKeys)}) and ${onNode('u', '')} group by u.topic_key`);
      for (const r of asRows<{ topic_key: string; max_seq: number | string }>(maxRes)) {
        const n = Number(r.max_seq);
        if (r.topic_key && Number.isFinite(n)) topicMaxSeq[r.topic_key] = n;
      }
    }
    const cursorRow = asRows<{ c: string | Date }>(cursorRes)[0];
    const cursor: string = new Date(cursorRow?.c ?? (Date.now() - CURSOR_OVERLAP_S * 1000)).toISOString();
    const collabs: CollabView[] = [];
    for (const r of asRows<{ key: string; data: unknown; at: string | Date }>(collabRes)) {
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    return {
      butler_key: butler,
      turns,
      outbox: asRows<OutboxView>(outRes),
      cursor,
      ...(since && truncated ? { truncated: true } : {}),
      ...(collabs.length ? { collabs } : {}),
      ...(Object.keys(topicMaxSeq).length ? { topic_max_seq: topicMaxSeq } : {}),
    };
  }

  /** 大厅的行 → TurnView（带 topic_key），按 key 去重；cursor 是这些行里最晚的 _updated_at（没有行就是 start） */
  private roomTurns(rows: RoomRow[], start: string | null): { turns: TurnView[]; cursor: string | null } {
    let cursor: string | null = start;
    const seen = new Set<string>();
    const turns: TurnView[] = [];
    for (const r of rows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
      if (seen.has(r.key)) continue;
      seen.add(r.key);
      const view = this.turnView(r);
      const overlaid = this.live ? this.live.applyOverlayToTurn(r.topic_key, view) : view;
      turns.push({ ...overlaid, topic_key: r.topic_key });
    }
    return { turns, cursor };
  }

  /**
   * K3：大厅按一条时间线分页。先只取 key 和时刻（三类各取 limit+1 条候选，合起来按时刻倒序取 limit+1），再按 key 取这几行的全部列。
   * scope（T1144）：专项页的负责人对话，三类都只取这个专项的那部分（仅限主节点），一页 n 条全是它的。
   */
  private async roomPage(butler: string | null, page: PageOptions, scope: RoomScope | null = null): Promise<RoomResponse> {
    const n: number = Math.min(Math.max(Math.floor(page.limit ?? ROOM_PAGE), 1), ROOM_LIMIT_MAX);
    const before: number | null = typeof page.before === 'number' && Number.isFinite(page.before) && page.before >= 0 && page.before < 1e11 ? page.before : null;
    const older = before === null ? sql`` : sql` and ${ROOM_AT} < ${before}`;
    const olderRelayed = before === null ? sql`` : sql` and ${RELAYED_AT} < ${before}`;
    const pick = (at: Frag, olderThan: Frag, cap: number): Frag => {
      const parts: Frag[] = [];
      if (!scope) {
        parts.push(sql`(select u.key, ${ROOM_AT} as room_at from turns u where u.topic_key = ${butler ?? ''} and ${onNode('u', '')}${olderThan}${at} order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
        parts.push(sql`(select x.key, x.room_at from (select u.key, ${ROOM_AT} as room_at,
            row_number() over (partition by u.topic_key order by ${ROOM_AT} desc, u.key desc) as rn
          from turns u where u.topic_key in (select key from topics t where t.data->>'kind' = 'lead' and ${onNode('t', '')}) and ${onNode('u', '')}${olderThan}${at}) x where x.rn <= ${cap})`);
      } else {
        if (butler && scope.lead) {
          parts.push(sql`(select u.key, ${ROOM_AT} as room_at from ${butlerToLead(butler, scope.lead)} where true${olderThan}${at}
            order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        parts.push(sql`(select u.key, ${ROOM_AT} as room_at from turns u where u.topic_key = ${scope.lead} and ${onNode('u', '')} and u.role <> 'event'${olderThan}${at}
          order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
      }
      const mine: Frag = scope ? sql` and ${inKeys(sql`u.topic_key`, scope.topics)}` : sql``;
      parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u where ${RELAYED} and ${onNode('u', '')}${mine}${olderRelayed}${at} order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
      return sql`select key, room_at from (${sql.join(parts, sql` union all `)}) z order by room_at desc, key desc`;
    };
    const ranked = (rows: { key: string; room_at: number }[]): { key: string; at: number }[] => {
      const seen = new Set<string>();
      const out: { key: string; at: number }[] = [];
      for (const r of rows) {
        if (seen.has(r.key)) continue;
        seen.add(r.key);
        out.push({ key: r.key, at: Number(r.room_at) || 0 });
      }
      return out;
    };
    const cands = ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(pick(sql``, older, n + 1))));
    const hasMore: boolean = cands.length > n;
    let take: string[] = cands.slice(0, n).map((c) => c.key);
    if (hasMore) {
      const edge: number = cands[n].at;
      if (cands[n - 1].at === edge) {
        take = cands.slice(0, n).filter((c) => c.at !== edge).map((c) => c.key);
        if (!take.length) {
          const same = sql` and ${ROOM_AT} = ${edge}`;
          take = ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(pick(same, older, ROOM_LIMIT_MAX * 2)))).map((c) => c.key);
        }
      }
    }
    const outOlder = before === null ? sql`` : sql` and o._created_at < to_timestamp(${before})`;
    const keys: string[] = scope ? scopeKeys(scope) : [];
    const [rowRes, outRes, collabRes, cursorRes] = await Promise.all([
      take.length
        ? this.db.execute(sql`select u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at from turns u
            where u.key in (${keyList(take)}) and ${onNode('u', '')}`)
        : Promise.resolve([]),
      this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
          from outbox o where o.kind = 'say' and coalesce(o.payload->>'_node', '') = ''
            and (o.topic_key is null or o.topic_key = '' or not exists (
              select 1 from topics t where t.key = o.topic_key and coalesce(t.data->>'node', '') <> ''))
            and (o.payload->>'room' = 'true' or o.topic_key = ${butler ?? ''})${scope ? sql` and ${inKeys(sql`o.topic_key`, keys)}` : sql``}${outOlder}
          order by o.seq desc limit ${before === null ? 40 : n}`),
      before === null
        ? this.db.execute(sql`select key, data, _updated_at as at from collabs${scope ? sql` where ${collabIn(keys)}` : sql``} order by updated_at desc limit 40`)
            .catch((e: unknown) => { if (missingTable(e)) return []; throw e; })
        : Promise.resolve([]),
      before === null
        ? this.db.execute(sql`select now() - make_interval(secs => ${CURSOR_OVERLAP_S}) as c`)
        : Promise.resolve([]),
    ]);
    const order = new Map<string, number>(take.map((k: string, i: number) => [k, i]));
    const rows: RoomRow[] = asRows<RoomRow>(rowRes).sort((a: RoomRow, b: RoomRow) => (order.get(a.key) ?? 0) - (order.get(b.key) ?? 0));
    const { turns } = this.roomTurns(rows, null);
    const cursorRow = asRows<{ c: string | Date }>(cursorRes)[0];
    const cursor: string | null = before === null
      ? new Date(cursorRow?.c ?? (Date.now() - CURSOR_OVERLAP_S * 1000)).toISOString()
      : null;
    const collabs: CollabView[] = [];
    for (const r of asRows<{ key: string; data: unknown; at: string | Date }>(collabRes)) {
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    return { butler_key: butler, turns, outbox: asRows<OutboxView>(outRes), cursor, ...(collabs.length ? { collabs } : {}), has_more: hasMore };
  }

  /** T1144：专项页负责人对话的范围：负责人（专项条目的 lead_topic_key）和专项里的主节点普通话题 */
  private async roomScope(project: string): Promise<RoomScope> {
    const row = asRows<{ lead: string | null; topics: unknown }>(await this.db.execute(sql`select
        (select p.data->>'lead_topic_key' from projects p where p.key = ${project} limit 1) as lead,
        (select json_agg(t.key) from topics t where t.project_key = ${project}
          and ${onNode('t', '')}
          and coalesce(t.data->>'kind', '') not in ('butler', 'lead')) as topics`))[0];
    const rawLead: string = str(row?.lead);
    const peerLead = rawLead
      ? asRows<{ ok: number }>(await this.db.execute(sql`select 1 as ok from topics t where t.key = ${rawLead} and coalesce(t.data->>'node', '') <> '' limit 1`))[0]
      : undefined;
    return {
      lead: peerLead ? '' : rawLead,
      topics: jsonRows<unknown>(row?.topics).filter((k: unknown): k is string => typeof k === 'string' && k !== ''),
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

  /** 看板指标：今天（Asia/Shanghai）的 token、话题共工作时长、平均等你，加最近动态 */
  /** node：只算这台机器的（页面合并各机器的动态） */
  async stats(node = ''): Promise<StatsResponse> {
    // T379：先查轻量 usageSnapshot（单行主键点查）；命中即跳过 8 天全表 weekRes 聚合
    const usage: Record<string, unknown> | null = await this.usageSnapshot();
    const weekFrom = usage ? weekFromUsage(usage) : null;
    const [turnRes, qRes, evRes, qevRes, openRes, feedRes, weekRes] = await Promise.all([
      this.db.execute(sql`select ${NUMF('u.data', 'started_at')} as s, ${NUMF('u.data', 'ended_at')} as e,
          ${NUMF('u.data', 'seconds')} as sec, ${NUMF("u.data->'usage'", 'total')} as tok, u.status as status
        from turns u where u.role <> 'owner' and u._updated_at > now() - interval '36 hours' and ${onNode('u', node)} limit 4000`),
      this.db.execute(sql`select ${NUMF('q.data', 'asked_at')} as a, ${NUMF('q.data', 'answered_at')} as b
        from questions q where q._updated_at > now() - interval '36 hours' and ${onNode('q', node)} limit 2000`),
      this.db.execute(sql`select ${NUMF('u.data', 'ended_at')} as at, u.status, t.key as topic_key, t.number, t.title,
          left(u.body || '', 80) as body from turns u join topics t on t.key = u.topic_key
        where u.role <> 'owner' and u.status in ('done', 'failed') and u._updated_at > now() - interval '30 days'
          and ${NUMF('u.data', 'ended_at')} is not null
          and coalesce(t.data->>'kind', '') <> 'butler' and ${onNode('t', node)}
        order by ${NUMF('u.data', 'ended_at')} desc limit 12`),
      this.db.execute(sql`select ${NUMF('q.data', 'asked_at')} as a, ${NUMF('q.data', 'answered_at')} as b,
          t.key as topic_key, t.number, t.title from questions q join topics t on t.key = q.topic_key
        where q._updated_at > now() - interval '30 days'
          and ${NUMF('q.data', 'asked_at')} is not null and ${onNode('t', node)} order by ${NUMF('q.data', 'asked_at')} desc limit 12`),
      this.db.execute(sql`select ${NUMF('q.data', 'asked_at')} as a from questions q where q.state = 'open' and ${onNode('q', node)}`),
      // 近 24 小时按话题合并：做完几轮、没做成几轮、问过几次，取最近一次的时间（加 _updated_at 索引窗口防全表扫）
      this.db.execute(sql`with ev as (
          select u.topic_key, ${NUMF('u.data', 'ended_at')} as at, case when u.status = 'done' then 1 else 0 end as d,
            case when u.status = 'failed' then 1 else 0 end as f, 0 as q
          from turns u where u.role not in ('owner', 'event') and u.status in ('done', 'failed')
            and u._updated_at > now() - interval '36 hours'
            and ${NUMF('u.data', 'ended_at')} > extract(epoch from now()) - 86400
          union all
          select q.topic_key, ${NUMF('q.data', 'asked_at')} as at, 0, 0, 1 from questions q
          where q._updated_at > now() - interval '36 hours'
            and ${NUMF('q.data', 'asked_at')} > extract(epoch from now()) - 86400
        )
        select t.key as topic_key, t.number, t.title, sum(ev.d)::int as done, sum(ev.f)::int as failed, sum(ev.q)::int as asked,
          max(ev.at) as at
        from ev join topics t on t.key = ev.topic_key
        where coalesce(t.data->>'kind', '') not in ('butler', 'lead') and ${onNode('t', node)}
        group by t.key, t.number, t.title order by max(ev.at) desc limit 12`),
      // 仅在 usageSnapshot 不存在时回退 8 天轮次聚合
      weekFrom
        ? Promise.resolve([])
        : this.db.execute(sql`select floor((x.e + 28800) / 86400)::int as d, coalesce(sum(x.tok), 0)::float8 as tok, count(*)::int as n,
            coalesce(sum(x.inp), 0)::float8 as inp, coalesce(sum(x.cr), 0)::float8 as cr
          from (select ${NUMF('u.data', 'ended_at')} as e, ${NUMF("u.data->'usage'", 'total')} as tok,
              ${NUMF("u.data->'usage'", 'input')} as inp, ${NUMF("u.data->'usage'", 'cache_read')} as cr from turns u
            where u.role not in ('owner', 'event') and u.status in ('done', 'failed') and ${onNode('u', node)}
              and u._updated_at > now() - interval '9 days'
              and ${NUMF('u.data', 'ended_at')} > extract(epoch from now()) - 8 * 86400) x
          group by 1`),
    ]);
    const now: number = Date.now() / 1000;
    const day0: number = Math.floor((now + 8 * 3600) / 86400) * 86400 - 8 * 3600;
    const hourBuckets = (): number[] => new Array<number>(12).fill(0);
    const tokS: number[] = hourBuckets();
    const workS: number[] = hourBuckets();
    const bucket = (t: number): number => Math.min(11, Math.max(0, 11 - Math.floor((now - t) / 3600)));
    let tokens = 0;
    let work = 0;
    let done = 0;
    for (const r of asRows<{ s: number | null; e: number | null; sec: number | null; tok: number | null; status: string }>(turnRes)) {
      if (r.status === 'running' && r.s) {
        // 还在跑的一轮：今天已经干了多久也算进工作时间
        work += Math.max(0, now - Math.max(r.s, day0));
        continue;
      }
      const end: number = r.e ?? r.s ?? 0;
      if (end >= now - 12 * 3600) {
        tokS[bucket(end)] += num(r.tok);
        workS[bucket(end)] += num(r.sec) || (r.s && r.e ? r.e - r.s : 0);
      }
      if (end < day0) continue;
      tokens += num(r.tok);
      work += num(r.sec) || (r.s && r.e ? r.e - r.s : 0);
      if (r.e) done += 1;
    }
    const waits: number[] = [];
    const waitS: number[] = hourBuckets();
    for (const r of asRows<{ a: number | null; b: number | null }>(qRes)) {
      if (r.a && r.b && r.b >= r.a) {
        if (r.b >= day0) waits.push(r.b - r.a);
        if (r.b >= now - 12 * 3600) waitS[bucket(r.b)] = Math.max(waitS[bucket(r.b)], r.b - r.a);
      }
    }
    const openWaits: number[] = asRows<{ a: number | null }>(openRes).filter((r) => r.a).map((r) => Math.max(0, now - (r.a ?? now)));
    const activity: ActivityItem[] = [];
    for (const r of asRows<{ at: number; status: string; topic_key: string; number: number | null; title: string; body: string }>(evRes)) {
      activity.push({ at: r.at, kind: r.status === 'failed' ? 'failed' : 'done', topic_key: r.topic_key, number: r.number, title: r.title, text: oneLine(r.body ?? '', 60) });
    }
    for (const r of asRows<{ a: number | null; b: number | null; topic_key: string; number: number | null; title: string }>(qevRes)) {
      if (r.a) activity.push({ at: r.a, kind: 'asked', topic_key: r.topic_key, number: r.number, title: r.title, text: '问了你一个问题' });
      if (r.b) activity.push({ at: r.b, kind: 'answered', topic_key: r.topic_key, number: r.number, title: r.title, text: '你回答了' });
    }
    activity.sort((a: ActivityItem, b: ActivityItem) => b.at - a.at);
    const today: number = Math.floor((now + 8 * 3600) / 86400);
    const week: number[] = new Array<number>(7).fill(0);
    let weekTurns = 0;
    let weekIn = 0;
    let weekCache = 0;
    for (const r of asRows<{ d: number; tok: number; n: number; inp: number; cr: number }>(weekRes)) {
      const i: number = 6 - (today - num(r.d));
      if (i < 0 || i > 6) continue;
      week[i] += num(r.tok);
      weekTurns += num(r.n);
      weekIn += num(r.inp);
      weekCache += num(r.cr);
    }
    return {
      week_series: weekFrom?.series ?? week,
      week_tokens: weekFrom?.tokens ?? week.reduce((x: number, y: number) => x + y, 0),
      week_turns: weekFrom?.tasks ?? weekTurns,
      week_cache_pct: weekFrom ? weekFrom.cachePct : weekIn > 0 ? Math.round((weekCache / weekIn) * 100) : null,
      ...(weekFrom ? { week_topics: weekFrom.topics, week_harnesses: weekFrom.harnesses } : {}),
      today_tokens: tokens,
      today_work_seconds: work,
      avg_wait_seconds: waits.length ? waits.reduce((x: number, y: number) => x + y, 0) / waits.length : null,
      today_done: done,
      open_wait_count: openWaits.length,
      longest_open_wait_seconds: openWaits.length ? Math.max(...openWaits) : null,
      token_series: tokS,
      work_series: workS,
      wait_series: waitS,
      activity: activity.slice(0, 14),
      feed: asRows<FeedItem>(feedRes).map((r: FeedItem): FeedItem => ({ ...r, done: num(r.done), failed: num(r.failed), asked: num(r.asked), at: num(r.at) })),
    };
  }

  /** 专项报告：这个专项所有话题（含负责人）每一轮的起止、用时、token、预计用时，主人的话（role owner，画成菱形），加问题的提出和回答时间 */
  async projectProgress(key: string): Promise<ProgressResponse> {
    const result = await this.db.execute(sql`select data->'progress_summary' as summary, data->'progress_nodes' as nodes
      from projects where key = ${key}`);
    const raw = asRows<{ summary: unknown; nodes: unknown }>(result)[0];
    if (!isProgressSummary(raw?.summary)) return { revision: '', nodes: [] };
    const nodes = arr<unknown>(raw.nodes).slice(0, 240).filter(isProgressNode);
    const revision = raw.summary.revision;
    if (!nodes.length) return { revision, nodes: [] };
    // A task number alone may match another machine. Bind the turn to this project, topic and primary node.
    const pairs = JSON.stringify(nodes.map(({ topic_key, job_id }) => ({ topic_key, job_id })));
    const found = await this.db.execute(sql`
      select t.key, x.job_id, max(u.seq) as seq
      from jsonb_to_recordset(${pairs}::jsonb) as x(topic_key text, job_id text)
      join topics t on t.key = x.topic_key and t.project_key = ${key} and ${onNode('t', '')}
      left join turns u on u.topic_key = t.key and u.data->>'job_id' = x.job_id and u.role = 'agent'
        and ${onNode('u', '')} and ${OWN_TURN}
      group by t.key, x.job_id`);
    const matches = new Map(asRows<{ key: string; job_id: string; seq: unknown }>(found)
      .map((r) => [`${r.key}:${r.job_id}`, num(r.seq)]));
    return { revision, nodes: nodes.flatMap((n) => {
      const seq = matches.get(`${n.topic_key}:${n.job_id}`);
      return seq === undefined ? [] : [{ ...n, seq: seq > 0 ? seq : undefined }];
    }) };
  }

  async report(key: string): Promise<ReportResponse> {
    const [turnRes, qRes] = await Promise.all([
      this.db.execute(sql`select t.key as topic_key, t.number, t.title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          coalesce(t.data->>'harness', '') as harness, u.seq, u.role, u.status,
          ${NUMF('u.data', 'started_at')} as started_at, ${NUMF('u.data', 'ended_at')} as ended_at,
          coalesce(${NUMF('u.data', 'seconds')}, 0) as seconds, u.data->'usage' as usage,
          case when jsonb_typeof(u.data->'artifacts') = 'array' then jsonb_array_length(u.data->'artifacts') else 0 end as artifacts,
          case when jsonb_typeof(u.data->'artifacts') = 'array' then u.data->'artifacts'->0->>'name' end as artifact,
          ${NUMF('u.data', 'estimate_seconds')} as estimate_seconds,
          case when u.role = 'agent' and u.data->>'estimate_seconds' is not null then encode(substring(convert_to(u.body, 'UTF8') from 1 for 480), 'hex') end as head_hex
        from turns u join topics t on t.key = u.topic_key
        where t.project_key = ${key} and u.role <> 'event' order by u.seq asc limit 1200`),
      this.db.execute(sql`select t.key as topic_key, t.number, ${NUMF('q.data', 'asked_at')} as asked_at,
          ${NUMF('q.data', 'answered_at')} as answered_at, q.state, ${NUMF('q.data', 'closed_at')} as closed_at,
          coalesce(q.data->>'closed_by', '') as closed_by
        from questions q join topics t on t.key = q.topic_key where t.project_key = ${key}
        order by ${NUMF('q.data', 'asked_at')} desc nulls last limit 500`),
    ]);
    return {
      project_key: key,
      turns: asRows<ReportResponse['turns'][number] & { usage: unknown; head_hex?: string | null }>(turnRes).map(({ head_hex: headHex, ...r }) => ({
        ...r,
        number: r.number,
        seconds: num(r.seconds),
        usage: r.usage && typeof r.usage === 'object' ? obj(r.usage) : null,
        artifact: r.artifact ?? null,
        estimate_seconds: r.estimate_seconds === null || r.estimate_seconds === undefined ? null : num(r.estimate_seconds),
        // 按字节截的开头（在 SQL 里按字截正文，现网库会报编码错）：解出来，去掉截断的半个字
        head: typeof headHex === 'string' && headHex ? Buffer.from(headHex, 'hex').toString('utf8').replace(/\uFFFD+$/, '') || null : null,
      })),
      questions: asRows<ReportResponse['questions'][number]>(qRes).map((q) => ({
        ...q,
        asked_at: q.asked_at === null || q.asked_at === undefined ? null : num(q.asked_at),
        answered_at: q.answered_at === null || q.answered_at === undefined ? null : num(q.answered_at),
        closed_at: q.closed_at === null || q.closed_at === undefined ? null : num(q.closed_at),
        state: q.state || 'open',
        closed_by: q.closed_by || '',
      })),
    };
  }

  /** 在产物、话题标题、话题要点和轮次正文里不分大小写找（用 position 而不是 ILIKE，免得转义 % _；支持飞书链接提取 token 与路径尾两段回退） */
  async search(q: string, limit: number, node = ''): Promise<SearchHit[]> {
    const parsed: ParsedSearchQuery | null = parseSearchQuery(q);
    if (!parsed) return [];
    const needle: string = parsed.needle;
    const tail: string = parsed.tail;
    const n: number = Math.min(Math.max(Math.floor(limit) || 30, 1), 100);
    const hasTail: boolean = tail.length > 0;
    const matchExpr = (expr: ReturnType<typeof sql.raw>) =>
      hasTail
        ? sql`(position(${needle} in lower(${expr})) > 0 or position(${tail} in lower(${expr})) > 0)`
        : sql`position(${needle} in lower(${expr})) > 0`;
    const posExpr = (expr: ReturnType<typeof sql.raw>) =>
      hasTail
        ? sql`(case when position(${needle} in lower(${expr})) > 0 then position(${needle} in lower(${expr})) else position(${tail} in lower(${expr})) end)`
        : sql`position(${needle} in lower(${expr}))`;
    const ART_HAYSTACK = sql.raw(`(coalesce(a->>'name', '') || ' ' || coalesce(a->>'path', '') || ' ' || coalesce(a->>'link', ''))`);
    const GIST_HAYSTACK = sql.raw(`(coalesce(t.data->'gist'->>'essence', '') || ' ' || coalesce(t.data->'gist'->>'goal', '') || ' ' || coalesce(t.data->'gist'->>'involves', ''))`);
    const CUSTOM_TITLES_JOIN = sql.raw(`left join (select payload->'titles' as titles from outbox where op_id = 'web-topic-titles') ct on true`);
    const EFFECTIVE_TITLE = sql.raw(`coalesce(nullif(btrim(ct.titles->>t.key), ''), t.title)`);
    const TITLE_COL = sql.raw(`t.title`);

    const [artifactRes, bodyRes, titleRes, gistRes] = await Promise.all([
      this.db.execute(sql`select t.key as topic_key, t.number, ${EFFECTIVE_TITLE} as title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          t.project_key, u.seq, u.role, u.data->>'by' as by,
          coalesce(nullif(a->>'path', ''), nullif(a->>'link', ''), a->>'name', '') as snippet,
          a->>'name' as artifact_name, a->>'path' as artifact_path, a->>'link' as artifact_link,
          'artifact'::text as source,
          coalesce(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::float8 end,
            case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::float8 end,
            extract(epoch from u._updated_at)) as at
        from turns u
        join topics t on t.key = u.topic_key
        ${CUSTOM_TITLES_JOIN}
        cross join lateral jsonb_array_elements(
          case when jsonb_typeof(u.data->'artifacts') = 'array' then u.data->'artifacts' else '[]'::jsonb end
        ) as a
        where ${matchExpr(ART_HAYSTACK)} and ${onNode('t', node)}
        order by at desc limit ${n}`),
      this.db.execute(sql`select t.key as topic_key, t.number, ${EFFECTIVE_TITLE} as title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          t.project_key, u.seq, u.role, u.data->>'by' as by,
          substring(${SHOWN} from greatest(${posExpr(SHOWN)} - 40, 1) for 100) as snippet,
          'message'::text as source,
          coalesce(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::float8 end,
            case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::float8 end,
            extract(epoch from u._updated_at)) as at
        from turns u join topics t on t.key = u.topic_key
        ${CUSTOM_TITLES_JOIN}
        where ${matchExpr(SHOWN)} and ${onNode('t', node)}
        order by at desc limit ${n}`),
      this.db.execute(sql`select t.key as topic_key, t.number, ${EFFECTIVE_TITLE} as title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          t.project_key, null::int as seq, null::text as role, null::text as by, ${EFFECTIVE_TITLE} as snippet,
          'topic'::text as source, t.updated_at as at
        from topics t
        ${CUSTOM_TITLES_JOIN}
        where (${matchExpr(EFFECTIVE_TITLE)} or ${matchExpr(TITLE_COL)}) and ${onNode('t', node)}
        order by t.updated_at desc limit ${n}`),
      this.db.execute(sql`select t.key as topic_key, t.number, ${EFFECTIVE_TITLE} as title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          t.project_key, null::int as seq, null::text as role, null::text as by,
          substring(${GIST_HAYSTACK} from greatest(${posExpr(GIST_HAYSTACK)} - 40, 1) for 100) as snippet,
          'gist'::text as source, t.updated_at as at
        from topics t
        ${CUSTOM_TITLES_JOIN}
        where t.data->'gist' is not null and ${matchExpr(GIST_HAYSTACK)} and ${onNode('t', node)}
        order by t.updated_at desc limit ${n}`),
    ]);
    // 搜的是 T 号（T514）：那个话题本身排第一；其次产物命中、标题/要点命中、对话正文，各自按时间新到旧
    const tNum: RegExpMatchArray | null = /^t\s*(\d{1,6})$/u.exec(needle);
    const numberRows: SearchRow[] = tNum
      ? asRows<SearchRow>(
          await this.db.execute(sql`select t.key as topic_key, t.number, ${EFFECTIVE_TITLE} as title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
              t.project_key, null::int as seq, null::text as role, ${EFFECTIVE_TITLE} as snippet, 'topic'::text as source, t.updated_at as at
            from topics t
            ${CUSTOM_TITLES_JOIN}
            where t.number = ${Number(tNum[1])} and coalesce(nullif(t.data->>'kind', ''), 'topic') = 'topic'
              and ${onNode('t', node)}
            order by t.updated_at desc limit 1`),
        )
      : [];
    const byAt = (a: SearchRow, b: SearchRow): number => num(b.at) - num(a.at);
    const seenArt = new Set<string>();
    const artifacts: SearchRow[] = asRows<SearchRow>(artifactRes)
      .sort(byAt)
      .filter((r: SearchRow) => {
        const k = `${r.topic_key}:${r.seq ?? ''}:${r.artifact_name ?? ''}:${r.artifact_path ?? ''}`;
        if (seenArt.has(k)) return false;
        seenArt.add(k);
        return true;
      });
    const seenTopic = new Set<string>(numberRows.map((r: SearchRow) => r.topic_key));
    const titles: SearchRow[] = asRows<SearchRow>(titleRes).filter((r: SearchRow) => !seenTopic.has(r.topic_key)).sort(byAt);
    titles.forEach((r: SearchRow) => seenTopic.add(r.topic_key));
    const gists: SearchRow[] = asRows<SearchRow>(gistRes).filter((r: SearchRow) => !seenTopic.has(r.topic_key)).sort(byAt);
    const rows: SearchRow[] = [...numberRows, ...artifacts, ...titles, ...gists, ...asRows<SearchRow>(bodyRes).sort(byAt)];
    return rows.slice(0, n).map(
      (r: SearchRow): SearchHit => ({
        topic_key: r.topic_key,
        number: r.number,
        title: r.title,
        kind: r.kind === 'butler' ? 'butler' : r.kind === 'lead' ? 'lead' : 'topic',
        project_key: r.project_key || null,
        seq: r.seq,
        role: r.role,
        by: r.by ?? null,
        snippet: (r.snippet || '').replace(/\s+/gu, ' ').trim(),
        at: num(r.at),
        source: r.source ?? (r.seq === null ? 'topic' : 'message'),
        ...(r.artifact_name ? { artifact_name: r.artifact_name } : {}),
        ...(r.artifact_path ? { artifact_path: r.artifact_path } : {}),
        ...(r.artifact_link ? { artifact_link: r.artifact_link } : {}),
      }),
    );
  }

  /** node：页面发给哪台机器（x-covey-node）。对着话题的操作交给话题所在的机器（发件箱按话题认），
   * 不对着话题的（开新话题、改设置）记在 payload._node，Covey 取走时去掉 */
  async addOutbox(req: OutboxRequest, waitMs = 0, signal?: AbortSignal, node = ''): Promise<OutboxResponse> {
    const opId: string = str(req?.op_id);
    if (!opId || opId.length > 64) throw new BadRequestException('op_id 不合法');
    if (!isOutboxKind(str(req?.kind))) throw new BadRequestException('kind 不合法');
    const payload: Record<string, unknown> = obj(req.payload);
    delete payload._node;
    this.checkPayload(req.kind, payload, req);
    if (node) payload._node = node;
    // v25 / UI-B1：开新话题与问题卡回答也能带附件，同 say（复用现有 uploads 表，零 SQL 迁移）
    if ((req.kind === 'say' || req.kind === 'launch' || req.kind === 'answer') && payload.files !== undefined) {
      const files: SayFile[] = sayFiles(payload.files);
      payload.files = files;
      if (files.length) {
        const ids: string[] = files.map((f: SayFile) => f.id);
        const ok = asRows<{ n: number }>(await this.db.execute(sql`select count(*)::int as n from uploads
          where id in (${sql.join(ids.map((x: string) => sql`${x}`), sql`, `)}) and done and expires_at > now()`))[0];
        if (num(ok?.n) !== new Set(ids).size) throw new BadRequestException('有附件没传完或已过期，删掉重传');
      }
    }
    const topicKey: string = str(req.topic_key);
    let staleSeen = false;
    let effectiveSeenAt = 0;
    if (req.kind === 'seen' && topicKey) {
      const rawSeenAt: unknown = payload.seen_at;
      const clientSeenAt: number | null = typeof rawSeenAt === 'number' && Number.isFinite(rawSeenAt) && rawSeenAt > 0 ? rawSeenAt : null;
      if (clientSeenAt !== null) {
        const topicRow = asRows<{ updated_at: number | string | null }>(
          await this.db.execute(sql`select updated_at from topics where key = ${topicKey} limit 1`),
        )[0];
        const currentUpdatedAt: number = num(topicRow?.updated_at);
        effectiveSeenAt = clientSeenAt;
        staleSeen = currentUpdatedAt > clientSeenAt;
      }
    }
    const initState: string = staleSeen ? 'done' : 'new';
    const initMessage: string = staleSeen ? 'stale_seen' : '';
    const res = await this.db.execute(
      sql`insert into outbox(op_id, kind, topic_key, project_key, payload, state, message)
        values (${opId}, ${req.kind}, ${topicKey || null}, ${str(req.project_key) || null},
          ${JSON.stringify(payload)}::jsonb, ${initState}, ${initMessage})
        on conflict (op_id) do nothing returning seq::int as seq, op_id, state`,
    );
    const row = asRows<OutboxResponse>(res)[0];
    if (!row) throw new ConflictException('这个操作已经发过了');
    if (req.kind === 'seen' && topicKey && effectiveSeenAt > 0) {
      await this.recordWebSeen(topicKey, effectiveSeenAt);
    }
    if (!staleSeen) this.wake?.notifyInbox();
    const clampedWait: number = Math.min(Math.max(Math.floor(waitMs) || 0, 0), 10000);
    if (clampedWait <= 0 || row.state !== 'new') return row;
    const finished = await this.waitOutboxSettled(opId, clampedWait, signal);
    return finished ? { seq: row.seq, op_id: row.op_id, state: finished.state, message: finished.message } : row;
  }

  /** 一条发件的结果（不属于话题的动作，如看板的「整理」或文件预览），页面按 op_id 查询或短挂起等待回执 */
  async outboxStatus(opId: string, waitMs = 0, signal?: AbortSignal): Promise<OutboxStatus> {
    const readRow = async (): Promise<OutboxStatus | undefined> =>
      asRows<OutboxStatus>(
        await this.db.execute(sql`select op_id, kind, state, coalesce(message, '') as message, _created_at as created_at
          from outbox where op_id = ${opId}`),
      )[0];
    const row = await readRow();
    if (!row) throw new NotFoundException('没有这条发件');
    const clampedWait: number = Math.min(Math.max(Math.floor(waitMs) || 0, 0), 10000);
    if (clampedWait <= 0 || row.state !== 'new') return row;
    const finished = await this.waitOutboxSettled(opId, clampedWait, signal);
    return finished ? { ...row, state: finished.state, message: finished.message } : ((await readRow()) ?? row);
  }

  private async waitOutboxSettled(
    opId: string,
    waitMs: number,
    signal?: AbortSignal,
  ): Promise<{ state: string; message: string } | null> {
    const deadline: number = Date.now() + waitMs;
    while (Date.now() < deadline && !signal?.aborted) {
      const slice: number = Math.min(this.wake ? this.wake.fallbackMs() : 250, deadline - Date.now());
      if (slice <= 0) break;
      if (this.wake) {
        // 回执到了 waitForAck 立刻返回；没到挂满 WAKE_FALLBACK_MS 才查一次库兜底，不再每 250ms 空查
        const mem = await this.wake.waitForAck(opId, slice, signal);
        if (mem) return mem;
      } else {
        await new Promise((r) => setTimeout(r, slice));
      }
      if (signal?.aborted) break;
      const cur = asRows<{ state: string; message: string }>(
        await this.db.execute(sql`select state, coalesce(message, '') as message from outbox where op_id = ${opId}`),
      )[0];
      if (cur && cur.state !== 'new') return cur;
    }
    return null;
  }

  /** v15：本周用量快照（sync_state name='usage'）的 data；没有是 null */
  private usageSnapshot(): Promise<Record<string, unknown> | null> {
    return this.snapshotData('usage');
  }

  /** v26：用量页：Covey 推的按天用量；没收到过、或 Covey 还不推按天的是 null */
  async usage(): Promise<UsageResponse | null> {
    const u: Record<string, unknown> | null = await this.usageSnapshot();
    const usage = u ? usageFromSnapshot(u) : null;
    if (usage && u?.resource_quota_enabled === true) {
      const quota = await this.snapshotData('resource_quota');
      usage.resourceQuota = (quota?.resources ?? []) as NonNullable<UsageResponse['resourceQuota']>;
      if (Array.isArray(quota?.catalog)) {
        usage.resourceQuotaCatalog = quota.catalog as NonNullable<UsageResponse['resourceQuotaCatalog']>;
      }
    }
    return usage;
  }

  /** 推过数据的别的机器（sync_state 里有 last_sync@<机器名>），最近同步的在前。名字默认“数据机 <机器名>”，
   * 环境变量 COVEY_WEB_NODE_NAMES（rubrics=数据机 rubrics,spark=…）可以改 */
  async nodes(): Promise<{ node: string; label: string; at: string }[]> {
    const res = await this.db.execute(sql`select substr(name, 11) as node, value->>'at' as at from sync_state
      where name like 'last_sync@%' order by value->>'at' desc`);
    const names = new Map<string, string>();
    for (const part of (process.env.COVEY_WEB_NODE_NAMES ?? '').split(',')) {
      const i: number = part.indexOf('=');
      if (i > 0) names.set(part.slice(0, i).trim(), part.slice(i + 1).trim());
    }
    const list = asRows<{ node: string; at: string | null }>(res)
      .filter((r) => nodeName(r.node))
      .map((r) => ({ node: r.node, label: names.get(r.node) || `数据机 ${r.node}`, at: str(r.at) }));
    const counts = new Map<string, number>();
    for (const item of list) counts.set(item.label, (counts.get(item.label) ?? 0) + 1);
    return list.map((item) =>
      (counts.get(item.label) ?? 0) > 1 && !item.label.endsWith(`(${item.node})`)
        ? { ...item, label: `${item.label} (${item.node})` }
        : item,
    );
  }

  /** v7：设置快照；没收到过是 null */
  async settings(node = ''): Promise<SettingsResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${nodeStateName('settings', node)}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data) return null;
    return { rev: str(o.rev), data: o.data as SettingsResponse['data'], at: str(o.at) };
  }

  /** v16：整理专项的建议；没收到过是 null */
  async tidy(): Promise<TidyResponse> {
    const d: Record<string, unknown> | null = await this.snapshotData('tidy');
    return d && Array.isArray(d.proposals) ? (d as unknown as TidyResponse) : null;
  }

  private async snapshotData(name: string): Promise<Record<string, unknown> | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const d: Record<string, unknown> = obj(o.data);
    return Object.keys(d).length ? d : null;
  }

  private checkSettings(payload: Record<string, unknown>): void {
    const what: string = str(payload.what);
    if (!(SETTINGS_WHATS as readonly string[]).includes(what)) throw new BadRequestException('settings 的 what 不合法');
    if (what === 'row') {
      if (!str(payload.kind)) throw new BadRequestException('row 要 kind');
      if (typeof payload.option !== 'string') throw new BadRequestException('row 要 option（可为空串）');
      if (payload.confirm !== undefined && typeof payload.confirm !== 'boolean') throw new BadRequestException('row 的 confirm 要是布尔');
    } else if (what === 'steward_profile') {
      if (!['name', 'persona', 'traits'].every((key) => typeof payload[key] === 'string')) {
        throw new BadRequestException('称呼、行事风格和补充特性都应为文字');
      }
    } else if (what === 'untrust') {
      if (!str(payload.key)) throw new BadRequestException('untrust 要 key');
    } else if (what === 'note') {
      if (!str(payload.workspace)) throw new BadRequestException('note 要 workspace');
      if (typeof payload.note !== 'string') throw new BadRequestException('note 要 note');
      if (Array.from(payload.note).length > 100) throw new BadRequestException('用途最多 100 字');
    } else if (what === 'terms') {
      // 脱敏词表一次批量增删（v14）：原词列表；提示里不写词
      for (const k of ['add', 'remove'] as const) {
        const v: unknown = payload[k];
        if (!Array.isArray(v) || !v.every((t: unknown) => typeof t === 'string')) throw new BadRequestException(`terms 的 ${k} 要是文字列表`);
        if (v.length > 2000) throw new BadRequestException(`terms 的 ${k} 太多`);
        if (v.some((t: string) => Array.from(t).length > 400)) throw new BadRequestException(`terms 的 ${k} 里有太长的词`);
      }
    } else if (what === 'redaction') {
      if (payload.name !== 'ignore_case' && payload.name !== 'restore') throw new BadRequestException('redaction 的 name 不合法');
      if (typeof payload.on !== 'boolean') throw new BadRequestException('redaction 要 on（布尔）');
    } else if (what === 'group') {
      if (!str(payload.group)) throw new BadRequestException('group 要 group');
      if (typeof payload.on !== 'boolean') throw new BadRequestException('group 要 on（布尔）');
    } else if (what === 'free') {
      if (!str(payload.group)) throw new BadRequestException('free 要 group');
      if (payload.mode !== '' && payload.mode !== 'owner') throw new BadRequestException('free 的 mode 只能是空串或 owner');
    } else if (what === 'workspace_add') {
      const path: string = str(payload.path).trim();
      if (!path) throw new BadRequestException('workspace_add 要 path');
      if (path.length > 1000) throw new BadRequestException('path 最多 1000 字');
    } else if (what === 'workspace_remove') {
      if (!str(payload.workspace) || str(payload.workspace).length > 200) throw new BadRequestException('workspace_remove 要 workspace');
    } else if (what === 'workspace_prune' || what === 'refresh') {
      return;
    } else if (what === 'node_add') {
      if (!/^[a-z][a-z0-9-]{0,23}$/u.test(str(payload.name))) throw new BadRequestException('名字要小写字母开头，只用小写字母、数字和 -，最多 24 个');
      if (payload.title !== undefined && (typeof payload.title !== 'string' || Array.from(payload.title).length > 40)) throw new BadRequestException('显示名最多 40 字');
      const ssh: string = str(payload.ssh).trim();
      if (!ssh) throw new BadRequestException('node_add 要 ssh');
      if (ssh.length > 200) throw new BadRequestException('ssh 最多 200 字');
    } else if (what === 'node_remove') {
      if (!str(payload.alias) || str(payload.alias).length > 24) throw new BadRequestException('node_remove 要 alias');
    } else if (what === 'proxy') {
      const op: string = str(payload.op);
      if (!(PROXY_OPS as readonly string[]).includes(op)) throw new BadRequestException('proxy 的 op 不合法');
      if (op === 'row') {
        if (!str(payload.kind) || str(payload.kind).length > 100) throw new BadRequestException('proxy row 要 kind');
        if (typeof payload.option !== 'string' || payload.option.length > 200) throw new BadRequestException('proxy row 要 option（可为空串）');
      } else if (op === 'pause' || op === 'resume' || op === 'remove') {
        if (!str(payload.contact) || str(payload.contact).length > 200) throw new BadRequestException(`proxy ${op} 要 contact`);
      }
    } else if (what === 'probe_model') {
      if (payload.models !== undefined) {
        if (!Array.isArray(payload.models) || !payload.models.length || payload.models.length > 8) {
          throw new BadRequestException('probe_model 的 models 要是 1–8 个模型');
        }
        if (!payload.models.every((m: unknown) => typeof m === 'string' && m.trim().length > 0 && m.length <= 200)) {
          throw new BadRequestException('probe_model 的 models 里有不合法的模型名');
        }
      } else {
        const model: string = str(payload.model).trim();
        if (!model || model.length > 200) throw new BadRequestException('probe_model 要 model');
      }
    } else if (what === 'model_pricing') {
      const action: string = payload.action === undefined ? 'set' : str(payload.action).trim().toLowerCase();
      if (action !== 'set' && action !== 'reset') {
        throw new BadRequestException('model_pricing 的 action 只能是 set 或 reset');
      }
      const modelKey: string = str(payload.model_key).trim();
      if (!modelKey || modelKey.length > 200) {
        throw new BadRequestException('model_pricing 要 model_key');
      }
      if (action === 'set') {
        const rate = payload.rate;
        if (!rate || typeof rate !== 'object' || Array.isArray(rate)) {
          throw new BadRequestException('model_pricing set 要 rate 对象');
        }
        const rateObj = rate as Record<string, unknown>;
        for (const field of ['input', 'output'] as const) {
          const v = rateObj[field];
          if (typeof v !== 'number' || !Number.isFinite(v) || v < 0) {
            throw new BadRequestException(`model_pricing 的 rate.${field} 必须是非负数字`);
          }
        }
        for (const field of ['cache_read', 'cache_write'] as const) {
          const v = rateObj[field];
          if (v !== undefined && (typeof v !== 'number' || !Number.isFinite(v) || v < 0)) {
            throw new BadRequestException(`model_pricing 的 rate.${field} 必须是非负数字`);
          }
        }
      }
    } else if (what === 'council') {
      const preset = payload.preset === undefined ? '' : payload.preset;
      if (typeof preset !== 'string' || !['', 'quick', 'debate', 'deep'].includes(preset.trim().toLowerCase())) {
        throw new BadRequestException('council 的 preset 不合法');
      }
      const mode = payload.mode === undefined ? '' : payload.mode;
      if (typeof mode !== 'string' || !['', 'chatroom', 'classic'].includes(mode.trim().toLowerCase())) {
        throw new BadRequestException('council 的 mode 不合法');
      }
      const models = payload.models === undefined ? [] : payload.models;
      if (!Array.isArray(models) || models.length > 4) {
        throw new BadRequestException('council 的 models 最多 4 个模型');
      }
      if (!models.every((m: unknown) => typeof m === 'string' && m.trim().length > 0 && m.length <= 200)) {
        throw new BadRequestException('council 的 models 里有不合法的模型名');
      }
      if (payload.timeout !== undefined && payload.timeout !== null && payload.timeout !== '') {
        const t = payload.timeout;
        if (typeof t !== 'number' || !Number.isInteger(t) || (t !== 0 && (t < 60 || t > 600))) {
          throw new BadRequestException('council 的 timeout 需为 0（默认）或 60–600 秒整数');
        }
      }
    } else if (what === 'lane_quiet') {
      if (typeof payload.enabled !== 'boolean') {
        throw new BadRequestException('lane_quiet 的 enabled 必须是布尔值');
      }
      if (payload.enabled) {
        const start = str(payload.start).trim();
        const end = str(payload.end).trim();
        const hhmm = /^([01]\d|2[0-3]):[0-5]\d$/;
        if (!hhmm.test(start) || !hhmm.test(end)) {
          throw new BadRequestException('lane_quiet 的 start/end 格式必须是 HH:MM');
        }
        if (start === end) {
          throw new BadRequestException('lane_quiet 的开始时间和结束时间不能相同');
        }
        const days = payload.days;
        if (
          !Array.isArray(days) ||
          !days.length ||
          days.length > 7 ||
          !days.every((d: unknown) => typeof d === 'number' && Number.isInteger(d) && d >= 1 && d <= 7)
        ) {
          throw new BadRequestException('lane_quiet 的 days 必须是 1–7 的非空整数列表');
        }
      }
      if (payload.tz !== undefined && (typeof payload.tz !== 'string' || payload.tz.trim().length > 80)) {
        throw new BadRequestException('lane_quiet 的 tz 格式不合法');
      }
      if (payload.feishu_response_only !== undefined && typeof payload.feishu_response_only !== 'boolean') {
        throw new BadRequestException('lane_quiet 的 feishu_response_only 必须是布尔值');
      }
    } else if (what === 'auto_fallback') {
      if (typeof payload.enabled !== 'boolean') {
        throw new BadRequestException('auto_fallback 的 enabled 必须是布尔值');
      }
      const retries = payload.retries;
      if (typeof retries !== 'number' || !Number.isInteger(retries) || retries < 0 || retries > 10) {
        throw new BadRequestException('auto_fallback 的 retries 需为 0–10 的整数');
      }
      const harness = payload.harness === undefined ? '' : payload.harness;
      const model = payload.model === undefined ? '' : payload.model;
      const effort = payload.effort === undefined ? '' : payload.effort;
      if (typeof harness !== 'string' || harness.trim().length > 64) {
        throw new BadRequestException('auto_fallback 的 harness 不合法');
      }
      if (typeof model !== 'string' || model.trim().length > 200) {
        throw new BadRequestException('auto_fallback 的 model 不合法');
      }
      if (typeof effort !== 'string' || effort.trim().length > 64) {
        throw new BadRequestException('auto_fallback 的 effort 不合法');
      }
      if (payload.enabled && !harness.trim()) {
        throw new BadRequestException('开启自动切备时请先选择备用模型');
      }
    }
  }

  private checkPayload(kind: string, payload: Record<string, unknown>, req: OutboxRequest): void {
    if (kind === 'edit_resend') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('edit_resend 要 topic_key、不带 project_key');
      const seq = payload.seq;
      if (typeof seq !== 'number' || !Number.isInteger(seq) || seq < 1) throw new BadRequestException('edit_resend 的 seq 要是正整数');
      const text: string = str(payload.text).trim();
      if (!text) throw new BadRequestException('修改后的内容不能为空');
      if (Array.from(text).length > 20000) throw new BadRequestException('话太长（最多 20000 字）');
      return;
    }
    if (kind === 'file_preview' || kind === 'file_open') {
      if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException(`${kind} 不带 topic_key、project_key`);
      const p: string = str(payload.path).trim();
      if (!p || p.length > 1024) throw new BadRequestException(`${kind} 的 path 不合法`);
      return;
    }
    if (kind === 'semantic_search') {
      if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('semantic_search 不带 topic_key、project_key');
      const q: string = str(payload.query).trim();
      if (!q || Array.from(q).length > 500) throw new BadRequestException('semantic_search 的 query 要是 1–500 字的文字');
      if (payload.limit !== undefined && (!Number.isInteger(payload.limit) || (payload.limit as number) < 1 || (payload.limit as number) > 15)) {
        throw new BadRequestException('semantic_search 的 limit 要是 1–15 的整数');
      }
      return;
    }
    if (kind === 'settings') {
      this.checkSettings(payload);
      return;
    }
    if (kind === 'tidy_decide') {
      // v16：对整理专项的一条建议点「照办」或「不用」；不带 topic_key，payload 只有 proposal 和 choice
      if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('tidy_decide 不带 topic_key');
      if (Object.keys(payload).some((k: string) => k !== 'proposal' && k !== 'choice')) throw new BadRequestException('tidy_decide 只有 proposal 和 choice');
      if (!/^[A-Za-z0-9-]{1,64}$/u.test(str(payload.proposal))) throw new BadRequestException('tidy_decide 的 proposal 不合法');
      if (payload.choice !== 'ok' && payload.choice !== 'decline') throw new BadRequestException('tidy_decide 的 choice 只能是 ok 或 decline');
      return;
    }
    if (kind === 'launch') {
      if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('launch 不带 topic_key、project_key');
      const text: string = str(payload.text);
      if (!text.trim()) throw new BadRequestException('话不能为空');
      if (Array.from(text).length > 20000) throw new BadRequestException('话太长（最多 20000 字）');
      for (const k of ['model', 'effort', 'workspace'] as const) {
        const v: unknown = payload[k];
        if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException(`launch 的 ${k} 要是 1–200 字的文字`);
      }
      if (!(LAUNCH_RUN_MODES as readonly string[]).includes(str(payload.run_mode))) throw new BadRequestException('launch 的 run_mode 要是 direct 或 worktree');
      if (payload.redaction !== 'on' && payload.redaction !== 'off') throw new BadRequestException('launch 的 redaction 要是 on 或 off');
      if (typeof payload.work_mode !== 'string' || Array.from(payload.work_mode).length > 200) throw new BadRequestException('launch 的 work_mode 要是文字（可为空）');
      return;
    }
    if (kind === 'switch') {
      // v20：话题页换配置，同飞书 🔁 换配置的“确认更换”；校验交给 Covey，这里只挡形状不对的
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('switch 要 topic_key、不带 project_key');
      for (const k of ['model', 'workspace'] as const) {
        const v: unknown = payload[k];
        if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException(`switch 的 ${k} 要是 1–200 字的文字`);
      }
      for (const k of ['effort', 'work_mode'] as const) {
        const v: unknown = payload[k];
        if (typeof v !== 'string' || Array.from(v).length > 200) throw new BadRequestException(`switch 的 ${k} 要是文字（可为空）`);
      }
      if (!(LAUNCH_RUN_MODES as readonly string[]).includes(str(payload.run_mode))) throw new BadRequestException('switch 的 run_mode 要是 direct 或 worktree');
      if (payload.redaction !== 'on' && payload.redaction !== 'off') throw new BadRequestException('switch 的 redaction 要是 on 或 off');
      return;
    }
    if (kind === 'council') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('council 要 topic_key、不带 project_key');
      const text: string = str(payload.text).trim();
      if (!text) throw new BadRequestException('请先写清楚要讨论的问题');
      if (Array.from(text).length > 20000) throw new BadRequestException('话太长（最多 20000 字）');
      const models: unknown = payload.models;
      if (models !== undefined) {
        if (!Array.isArray(models) || models.length > 4) {
          throw new BadRequestException('models 要是自动选择的空数组或 1–4 个模型');
        }
        if (!models.every((m: unknown) => typeof m === 'string' && m.trim().length > 0 && m.length <= 200)) {
          throw new BadRequestException('models 里有不合法的模型名');
        }
      }
      if (payload.rounds !== undefined && payload.rounds !== 1 && payload.rounds !== 2) {
        throw new BadRequestException('rounds 只能是 1 或 2');
      }
      if (payload.angle !== undefined && !['balanced', 'critique', 'architecture'].includes(str(payload.angle))) {
        throw new BadRequestException('angle 不合法');
      }
      if (payload.mode !== undefined && !['classic', 'chatroom'].includes(str(payload.mode))) {
        throw new BadRequestException('mode 不合法');
      }
      if (payload.auto_decide !== undefined && typeof payload.auto_decide !== 'boolean') {
        throw new BadRequestException('auto_decide 要是布尔值');
      }
      if (payload.timeout !== undefined && payload.timeout !== null && payload.timeout !== '') {
        const t = payload.timeout;
        if (typeof t !== 'number' || !Number.isInteger(t) || (t !== 0 && (t < 60 || t > 600))) {
          throw new BadRequestException('timeout 需在 60–600 秒之间');
        }
      }
      return;
    }
    if (kind === 'council_say') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('council_say 要 topic_key、不带 project_key');
      if (!isId(payload.council_id)) throw new BadRequestException('council_say 要 council_id');
      const text: string = str(payload.text).trim();
      if (!text) throw new BadRequestException('请写清楚要插话或追问的内容');
      if (Array.from(text).length > 10000) throw new BadRequestException('插话太长（最多 10000 字）');
      if (payload.target_keys !== undefined) {
        if (!Array.isArray(payload.target_keys) || payload.target_keys.length > 4
          || !payload.target_keys.every((k: unknown) => typeof k === 'string' && k.trim().length > 0 && k.length <= 200)) {
          throw new BadRequestException('target_keys 不合法');
        }
      }
      return;
    }
    if (kind === 'council_decide') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('council_decide 要 topic_key、不带 project_key');
      if (!isId(payload.council_id)) throw new BadRequestException('council_decide 要 council_id');
      if (payload.text !== undefined && (typeof payload.text !== 'string' || Array.from(payload.text).length > 4000)) {
        throw new BadRequestException('决断附言太长（最多 4000 字）');
      }
      return;
    }
    if (kind === 'council_stop') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('council_stop 要 topic_key、不带 project_key');
      if (!isId(payload.council_id)) throw new BadRequestException('council_stop 要 council_id');
      return;
    }
    if (kind === 'queue_edit') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('queue_edit 要 topic_key、不带 project_key');
      if (!isId(payload.item_id)) throw new BadRequestException('queue_edit 要 item_id');
      const txt = str(payload.text).trim();
      if (!txt) throw new BadRequestException('修改后的内容不能为空');
      if (txt.length > 20000) throw new BadRequestException('话太长（超过 20000 字）');
      return;
    }
    if (kind === 'queue_remove' || kind === 'queue_steer') {
      if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException(`${kind} 要 topic_key、不带 project_key`);
      if (!isId(payload.item_id)) throw new BadRequestException(`${kind} 要 item_id`);
      return;
    }
    if (kind === 'topic_pin') {
      const shape = topicPinShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      return;
    }
    if (kind === 'project_pin') {
      const shape = projectPinShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      return;
    }
    if (kind === 'project_expire') {
      if (!str(req.project_key) || str(req.topic_key) || typeof payload.expired !== 'boolean' || Object.keys(payload).length !== 1) {
        throw new BadRequestException('专项过期操作需要专项编号和布尔值 expired');
      }
      return;
    }
    if (kind === 'project_lane') {
      const shape = projectLaneShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      return;
    }
    if (kind === 'topic_archive') {
      const shape = topicArchiveShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      return;
    }
    if (kind === 'dismiss' || kind === 'end') {
      if (!str(req.topic_key)) throw new BadRequestException(`${kind} 要 topic_key`);
      if (Object.keys(payload).length) throw new BadRequestException(`${kind} 的 payload 要是空的`);
      return;
    }
    if (kind === 'quota_refresh') {
      const { skip, ...rest } = payload;
      if (str(req.topic_key) || str(req.project_key) || Object.keys(rest).length) {
        throw new BadRequestException('额度刷新不带话题、专项，参数只有 skip');
      }
      if (skip !== undefined && (!Array.isArray(skip) || skip.length > 20 || !skip.every(isId))) {
        throw new BadRequestException('skip 要是资源 id 的列表');
      }
      return;
    }
    if (kind === 'quota_config') {
      const { action, id, name, fields, ...rest } = payload;
      if (str(req.topic_key) || str(req.project_key) || Object.keys(rest).length) {
        throw new BadRequestException('额度配置不带话题、专项或多余字段');
      }
      if (action !== 'remove' && action !== 'restore' && action !== 'update') {
        throw new BadRequestException('quota_config 的 action 只能是 remove、restore 或 update');
      }
      if (!isId(id)) {
        throw new BadRequestException('quota_config 要有合法的资源 id');
      }
      if (name !== undefined && (typeof name !== 'string' || name.length > 40)) {
        throw new BadRequestException('显示名称要是 40 字以内的文字');
      }
      if (fields !== undefined) {
        if (!fields || typeof fields !== 'object' || Array.isArray(fields)) {
          throw new BadRequestException('fields 要是键值对象');
        }
        const entries = Object.entries(fields as Record<string, unknown>);
        if (entries.length > 10 || entries.some(([k, v]) => !isId(k) || typeof v !== 'string' || v.length > 300)) {
          throw new BadRequestException('连接参数键值不合法或过长');
        }
      }
      return;
    }
    if (kind === 'tidy') {
      // 整理专项：scope 为空就是整理全部，也可以是专项 id 或一个词
      if (payload.scope !== undefined && typeof payload.scope !== 'string') throw new BadRequestException('tidy 的 scope 要是文字');
      if (str(payload.scope).length > 200) throw new BadRequestException('scope 太长');
      return;
    }
    if (kind === 'forget') {
      if (!str(req.project_key) || !str(payload.entry_id)) throw new BadRequestException('forget 要 project_key 和 entry_id');
      return;
    }
    if (kind === 'memory_fix') {
      // v31：三层记忆的纠正。专项记忆带 project_key、话题记忆带 topic_key（只带一个），payload 里也写一份
      const project: string = str(req.project_key);
      const topic: string = str(req.topic_key);
      if (!project === !topic) throw new BadRequestException('memory_fix 要 project_key 或 topic_key（只带一个）');
      if (!isId(payload.entry_id)) throw new BadRequestException('memory_fix 要 entry_id');
      if (!(MEMORY_FIXES as readonly string[]).includes(str(payload.what))) throw new BadRequestException('memory_fix 的 what 只能是 scope、once 或 confirm');
      if (payload.what === 'scope') {
        const applies: string = str(payload.applies).trim();
        if (!applies) throw new BadRequestException('改条件要写上适用的范围或条件');
        if (Array.from(applies).length > 500) throw new BadRequestException('条件最多 500 字');
        payload.applies = applies;
      } else if (payload.applies !== undefined) {
        throw new BadRequestException('只有改条件（scope）带 applies');
      }
      if (project) payload.project_key = project;
      else payload.topic_key = topic;
      return;
    }
    if (kind === 'reopen') {
      if (!str(req.project_key)) throw new BadRequestException('reopen 要 project_key');
      return;
    }
    if (kind === 'project_finish' || kind === 'project_stop') {
      // v34：专项的收尾、停止，同飞书专项卡、停住卡上的按钮；能不能做由 Covey 按专项记录和守卫定
      const bad: string | null = projectOpShape(kind, payload, str(req.topic_key), str(req.project_key));
      if (bad) throw new BadRequestException(bad);
      payload.project_key = str(req.project_key);
      return;
    }
    if (kind === 'project_join') {
      // v38：把普通话题收进专项，同管家、负责人收话题的 join_topic，归入记录写“主人收进”；能不能收由 Covey 按专项和话题的记录定
      const bad: string | null = projectJoinShape(payload, str(req.topic_key), str(req.project_key));
      if (bad) throw new BadRequestException(bad);
      payload.project_key = str(req.project_key);
      return;
    }
    if (kind === 'project_move') {
      // 跨专项移动会话：由 Covey 在话题锁内原子切换专项归属并处理检查表与分流副作用
      const bad: string | null = projectMoveShape(payload, str(req.topic_key), str(req.project_key));
      if (bad) throw new BadRequestException(bad);
      payload.project_key = str(req.project_key);
      if (typeof payload.from_project === 'string') payload.from_project = payload.from_project.trim();
      return;
    }
    if (kind === 'steward_append') {
      // 向已有正在跟进的幕僚长追加 1 个及以上在做普通专项
      const shape = stewardAppendShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      payload.project_key = str(req.project_key);
      payload.targets = shape.targets;
      if (shape.note !== undefined) payload.note = shape.note;
      else delete payload.note;
      return;
    }
    if (kind === 'memory_undo') {
      // v34：撤销刚记下的一条记忆，同答案卡上的「不对」
      const shape = memoryUndoShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      payload.job_id = shape.job_id;
      payload.entry_id = shape.entry_id;
      return;
    }
    if (kind === 'revisit_cancel') {
      // v35：取消话题的定时回看；set_at 是约下它的时刻，Covey 只取消同一条
      const shape = revisitCancelShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      payload.set_at = shape.set_at;
      return;
    }
    if (kind === 'revisit_now') {
      // 立即触发话题的定时回看；set_at 是约下它的时刻，Covey 只触发同一条
      const shape = revisitNowShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      payload.set_at = shape.set_at;
      return;
    }
    if (kind === 'stuck_look') {
      // B1：只读运行诊断，不杀进程、不改状态；topic_key 可选（省略时查当前全部运行中任务总览）
      const shape = stuckLookShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      if (shape.job_id !== undefined) payload.job_id = shape.job_id;
      return;
    }
    if (kind === 'terminal_ticket') {
      // T536：向本机 Bridge 申请 30s 一次性直连终端握手票据（不含任何终端击键与输出）
      const shape = terminalTicketShape(payload, str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      if (shape.cwd !== undefined) payload.cwd = shape.cwd;
      if (shape.attach_id !== undefined) payload.attach_id = shape.attach_id;
      return;
    }
    if (kind === 'recover') {
      // v33：没成功的一轮上的按钮（检查并继续、现在重试、看原因、拆小再试、停止自动重试），同任务卡上点同名按钮；能不能做由 Covey 按记录定
      const shape = recoverShape(payload, str(req.topic_key), str(req.project_key));
      if ('error' in shape) throw new BadRequestException(shape.error);
      payload.job_id = shape.job_id;
      return;
    }
    if (!str(req.topic_key)) throw new BadRequestException(`${kind} 要 topic_key`);
    if (kind === 'seen') {
      if (payload.seen_at !== undefined && (typeof payload.seen_at !== 'number' || !Number.isFinite(payload.seen_at) || payload.seen_at < 0)) {
        throw new BadRequestException('seen_at 要是非负数字');
      }
      return;
    }
    if (kind === 'stop') {
      // v31：带 collab 时只停这次协作排队和在跑的咨询轮；专项页负责人对话可带 room: true
      if (payload.collab !== undefined && !isId(payload.collab)) throw new BadRequestException('stop 的 collab 不合法');
      if (payload.room !== undefined && typeof payload.room !== 'boolean') throw new BadRequestException('stop 的 room 要是布尔');
      return;
    }
    if (kind === 'say') {
      const files: SayFile[] = sayFiles(payload.files);
      if (!str(payload.text).trim() && !files.length) throw new BadRequestException('话不能为空');
      sayRouting(payload, str(req.topic_key));
      return;
    }
    if (kind !== 'answer') return;
    if (!str(payload.token)) throw new BadRequestException('answer 要 token');
    // 不处理和它的撤销不带答案（Covey v20；以前这里要 answers，网页上点不处理会被拒）
    if (payload.aside === true || payload.restore === true) return;
    const files: SayFile[] = payload.files !== undefined ? sayFiles(payload.files) : [];
    const note: string = str(payload.note).trim();
    // skip：只交补充说明（UI-B1：允许纯附图空文本提交）；ask 是 v29 前的网页发的“先问一句”，Covey 按 skip 处理
    if (payload.skip === true || payload.ask === true) {
      if (!note && !files.length) throw new BadRequestException('补充说明是空的：写上你想说的或附上文件再提交');
      return;
    }
    const answers: unknown = payload.answers;
    if (answers !== undefined && (answers === null || typeof answers !== 'object' || Array.isArray(answers))) {
      throw new BadRequestException('answers 要是“题目 id → 回答”的对象');
    }
    // 提交回答：带了补充说明或附件时没答的题算不回答，answers 可以为空（Covey v29 + UI-B1 纯附图提交）
    if (!note && !files.length && (!answers || !Object.keys(answers as Record<string, unknown>).length)) {
      throw new BadRequestException('先答题，或写上补充说明、附上文件再提交');
    }
  }
}
