/**
 * 页面的快照和话题的轮次（GET /api/snapshot、/api/topics/:key/turns）：侧栏、看板、专项页的列表一条 SQL 取齐，话题页的轮次增量取和往前翻。
 * 话题、轮次、问题的一行怎么理成页面要的形状（snapTopic、turnView、questionView）也在这里，大厅（workbench.room.ts）和门面类（workbench.query.service.ts）共用。
 */
import { NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  artifactsOf,
  canvasesOf,
  HANDOFF_REF_KINDS,
  ROOM_KEY_RE,
  TURN_EVENTS,
  TURN_SOURCES,
  TURNS_LIMIT_MAX,
  type AutoControl,
  type BriefAction,
  type ChecklistItem,
  type CollabView,
  type HandedTarget,
  type HandoffRefKind,
  type LibraryItem,
  type MemoryItem,
  type PlanItem,
  type ProjectCounts,
  type ProjectGap,
  type ProjectNote,
  type QuestionView,
  type RunningNow,
  type SettingsAsks,
  type SnapshotProject,
  type SnapshotReply,
  type SnapshotTopic,
  type SnapshotWire,
  type StepView,
  type StepsFetchResult,
  type SyncTombstone,
  type OutboxView,
  type TopicKind,
  type TopicView,
  type TurnHandoffRef,
  type TurnImage,
  type TurnEvent,
  type TurnRanWith,
  type TurnSource,
  type TurnsResponse,
  type TurnView,
} from '@shared/api.interface';
import { collabOf, turnCollabOf } from '@shared/collab';
import { deliveryStateOf } from '@shared/deliveries';
import { countProjectTopics } from '@shared/topicView';
import type { Executes } from './workbench.guard';
import { turnMemoryOf } from './workbench.memory-edit';
import { ON_DEMAND_KINDS_SQL, OUT_PAYLOAD } from './workbench.outbox';
import { REV_SQL, REV_SQL_NO_READS, syncedOf } from './workbench.rev';
import {
  RoomReadStore,
  finalizeRoomUnread,
  parseSnapshotRoomReads,
  snapshotRoomReadSql,
  type UnreadTopicInput,
} from './workbench.room-read';
import { autoControlOf } from './workbench.shapes';
import {
  actionsOf, answersOf, asksOf, autoWakeOf, backgroundOf, bgCommandsOf, boundSchedulesOf, chatOf, checklistOf, configOf, criteriaOf, deliveryOf, failureOf, gapsOf, gistOf, handoverOf, harnessActionsOf, noteMetaOf, opsOf, outsideOf, ownerSendOf, progressOf,
  projectNotesOf, progressNotesOf, queuedJobsOf, quoteOf, reposOf, revisitOf, sessionOf, starterOf, subagentsOf, topicViewOf, turnAttachmentsOf, wakeOf,
  workerFailoverOf,
} from './workbench.shapes';
import { arr, asRows, clipBody, jsonRows, missingColumn, missingTable, nodeStateName, num, obj, oneLine, safeJson, setHash, str, unescapeHtml, verOf } from './workbench.util';

export interface ProjectRow {
  key: string;
  title: string;
  status: string;
  updated_at: number;
  ver?: number | string;
  data: Record<string, unknown>;
}
export interface QuestionRow {
  key: string;
  topic_key: string;
  turn_key: string | null;
  state: string;
  ver?: number | string;
  data: Record<string, unknown>;
}
interface SnapTopicRow {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  ver?: number | string;
  kind: string;
  harness: string | null;
  model: string | null;
  model_name: string | null;
  latest: string | null;
  latest_role: string | null;
  round: string | null;
  started_at: number | null;
  context: Record<string, unknown> | null;
  rdata: Record<string, unknown> | null;
  gist: unknown;
  progress: unknown;
  latest_status: string | null;
  latest_key: string | null;
  latest_job: string | null;
  latest_failure: unknown;
  tone: string | null;
  board: string | null;
  view?: unknown;
  joined_at: number | string | null;
  config: unknown;
  revisit: unknown;
  bg_commands?: unknown;
  bound_schedules?: unknown;
  owner_send: unknown;
  session: unknown;
  pinned_at: number | string | null;
  title_custom: boolean | null;
  /** v43：话题实际用到的仓库（仅普通话题） */
  repos?: unknown;
  /** v61 群里的话题：所在的群、谁开的、网页能做的操作（私聊的话题三个都是 null） */
  chat?: unknown;
  started_by?: unknown;
  ops?: unknown;
  /** v95：插件会话里开的直答话题，那个会话的名字 */
  outside?: unknown;
  /** v62：Harness 声明的名字、它在下一轮的配置下能做什么（门控表）；旧 Covey 推的是 null */
  harness_title?: string | null;
  harness_actions?: unknown;
  /** 模型不在 Harness 自带账号上时的供应商名（Flux）；自带的和旧 Covey 推的是 null */
  provider_name?: string | null;
  /** v72：排在当前运行任务后面的待执行消息列表与总数 */
  queued_jobs?: unknown;
  queued_total?: number | string | null;
  /** v82：话题精读笔记轻摘要（rev、计数、飞书文档状态） */
  note_meta?: unknown;
  /** 结果收件箱的层和交付走到哪了（普通话题，Covey 推了才有） */
  delivery_state?: unknown;
  /** 干活话题当前已切到备用模型（普通话题，Covey 推了才有） */
  worker_failover?: unknown;
  /** 多台机器共用一个后端：话题所在的机器（主节点为空/null） */
  node?: string | null;
  /** 话题内多模型讨论记录列表 */
  councils?: unknown;
  /** @-model 受邀子 Agent 列表与活跃标记 */
  subagents?: unknown;
  subagents_live?: unknown;
  subagents_only?: unknown;
}
export interface TurnRow {
  key: string;
  seq: number;
  role: string;
  status: string;
  body: string;
  data: Record<string, unknown>;
  ver?: number | string;
}

/** v31：协助方答咨询的那几行（collab.role = helper，含回执行）不算话题自己的最新一轮：侧栏摘要、停住和“先放着”都照它自己的工作算。
 * T1082 三期：先看 role。协助方那几行只由 Covey 的 helper_rows 推，从 T642 起一直是 role = event，所以先比 role，别的行不用为了看
 * collab 把整份 data 从 TOAST 解压出来（现网整份快照里这一项每个话题要解压十来行，只读 EXPLAIN 实测约 50 毫秒） */
const ownTurn = (a: string): ReturnType<typeof sql> => sql.raw(`(${a}.role <> 'event' or coalesce(${a}.data->'collab'->>'role', '') <> 'helper')`);

/**
 * 话题最新一轮（自己的）。T1082 三期：先只按 (topic_key, seq) 挑出那一行的 key，再按 key 取这一行的正文和 data。
 * 以前是在每个候选行上都算好正文（解压 body、data）再排序取第一行；页面身份下有行级权限，planner 把每个话题的候选行估成 1 行，
 * 选了“位图扫描全部候选 + 排序”，现网 982 个话题每个解压十来行，只读 EXPLAIN 实测这一段约 265 毫秒，改完约 80 毫秒。
 * 末尾的 limit 1 是栅栏：不让 planner 把这个 lateral 拍平成对整张 turns 的哈希连接（那样更慢，试过约 130 毫秒）。
 */
const turnTrackOrder = (a: string, dir: 'asc' | 'desc'): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track') = 'number' then (${a}.data->>'track')::int end, 0) ${dir}, coalesce(case when jsonb_typeof(${a}.data->'track_seq') = 'number' then (${a}.data->>'track_seq')::int end, 0) ${dir}`;

export const LATEST_OWN = (cols: string): ReturnType<typeof sql> => sql`select ${sql.raw(cols)} from turns u
    where u.key = (select w.key from turns w where w.topic_key = t.key and ${ownTurn('w')} order by w.seq desc, ${sql.raw(turnTrackOrder('w', 'desc'))}, w.key desc limit 1)
    limit 1`;

/**
 * 快照里在跑的那一轮只用到 data 的 started_at、plan 和最后一个在跑的步骤（runningNow）：库里就只拼这三样，
 * 不把整串 steps（现网在跑的几轮合计约 110 KB）读出来再扔掉。拼出来的 steps 只有那一个步骤（没有就是空数组），runningNow 照旧找它
 */
const RUNNING_DATA = sql.raw(`jsonb_build_object('started_at', w.data->'started_at', 'plan', w.data->'plan', 'steps', coalesce((
      select jsonb_agg(z.s) from (select e.s from jsonb_array_elements(case when jsonb_typeof(w.data->'steps') = 'array' then w.data->'steps' else '[]'::jsonb end)
        with ordinality e(s, i) where e.s->>'status' = 'running' order by e.i desc limit 1) z), '[]'::jsonb))`);

/** 幂等分批回填历史 topics.latest_summary（不改 _updated_at，不扰动增量游标），返回本批写入行数 */
export async function backfillTopicsLatestSummary(db: Executes, batchSize = 200): Promise<number> {
  const cap: number = Math.max(1, Math.min(1000, Math.floor(batchSize)));
  const res = await db.execute(sql`with todo as (
      select key from topics where latest_summary is null limit ${cap}
    ), calc as (
      select t.key, coalesce(l.summary, '{}'::jsonb) as summary
      from todo t
      left join lateral (
        ${LATEST_OWN(`jsonb_build_object('body', left((coalesce(nullif(u.data->>'display', ''), u.body) || ''), 160), 'role', u.role, 'status', u.status, 'key', u.key, 'job_id', u.data->>'job_id') as summary`)}
      ) l on true
    )
    update topics t set latest_summary = calc.summary
    from calc
    where t.key = calc.key and t.latest_summary is null
    returning t.key`);
  return asRows<{ key: string }>(res).length;
}

/** 快照用的话题一行：每个话题带最新一轮（LATEST_OWN），正文只取前 preview 字（页面再截成一行 120 字）。
 * 截正文一律先 `body || ''`：PostgreSQL 17.5 对压缩存放（TOAST）的长中文直接 left()/substring() 只解压一段，
 * 段尾切在汉字中间就报 22021“invalid byte sequence”，整条查询失败。
 * 首屏轻快照（compact=1）实行“瘦身不裁员”：保留全部话题行与侧栏/看板/导航所需轻字段，
 * 普通话题（非管家、非负责人）剥离 repos/session/context 并把 gist 压成一句 essence/goal；
 * 静止普通话题跳过 LATEST_OWN 的 turns 回表，直接从 topics.latest_summary 读 <=80 字轻摘要，
 * 同时剥离 config/actions/queued_jobs/progress/latest_failure/latest_key，打开话题页时由 /turns 补齐。 */
function snapTopicsSql(preview: number, compact: boolean, withVer = true, withLatestSummary = true): ReturnType<typeof sql> {
  const cap: number = Math.floor(preview);
  const verCol = withVer ? sql`, t.ver` : sql``;
  const latest = compact
    ? (withLatestSummary
        ? sql.raw(`case when ${QUIET_TOPIC} then left(coalesce(t.latest_summary->>'body', '') || '', 80) else left(l.body || '', ${cap}) end`)
        : sql.raw(`case when ${QUIET_TOPIC} then '' else left(l.body || '', ${cap}) end`))
    : sql.raw(`left(l.body || '', ${cap})`);
  const latestRole = compact
    ? (withLatestSummary
        ? sql.raw(`case when ${QUIET_TOPIC} then coalesce(t.latest_summary->>'role', '') else l.role end`)
        : sql.raw(`case when ${QUIET_TOPIC} then '' else l.role end`))
    : sql.raw(`l.role`);
  const latestFailure = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null else l.failure end`)
    : sql.raw(`l.failure`);
  const context = compact
    ? sql.raw(`case when ${ORDINARY_TOPIC} then null else t.data->'context' end`)
    : sql.raw(`t.data->'context'`);
  const gist = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then ${COMPACT_GIST_QUIET} when ${ORDINARY_TOPIC} then ${COMPACT_GIST} else t.data->'gist' end`)
    : sql.raw(`t.data->'gist'`);
  const progress = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null else t.data->'progress' end`)
    : sql.raw(`t.data->'progress'`);
  const config = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null else t.data->'config' end`)
    : sql.raw(`t.data->'config'`);
  const repos = compact
    ? sql.raw(`case when ${ORDINARY_TOPIC} then null else t.data->'repos' end`)
    : sql.raw(`t.data->'repos'`);
  const actions = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null else t.data->'actions' end`)
    : sql.raw(`t.data->'actions'`);
  const queuedJobs = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null else t.data->'queued_jobs' end`)
    : sql.raw(`t.data->'queued_jobs'`);
  const queuedTotal = compact
    ? sql.raw(`case when ${QUIET_TOPIC} then null when jsonb_typeof(t.data->'queued_total') = 'number' then (t.data->>'queued_total')::int end`)
    : sql.raw(`case when jsonb_typeof(t.data->'queued_total') = 'number' then (t.data->>'queued_total')::int end`);
  const session = compact
    ? sql.raw(`case when ${ORDINARY_TOPIC} then null else t.data->'session' end`)
    : sql.raw(`t.data->'session'`);
  const latestLateral = compact
    ? sql`select (coalesce(nullif(u.data->>'display', ''), u.body) || '') as body, u.role, u.status, u.key as lkey, u.data->>'job_id' as ljob, u.data->'failure' as failure
        from turns u
        where not (${sql.raw(QUIET_TOPIC)})
          and u.key = (select w.key from turns w where not (${sql.raw(QUIET_TOPIC)}) and w.topic_key = t.key and ${ownTurn('w')} order by w.seq desc, ${sql.raw(turnTrackOrder('w', 'desc'))}, w.key desc limit 1)
        limit 1`
    : LATEST_OWN(`(coalesce(nullif(u.data->>'display', ''), u.body) || '') as body, u.role, u.status, u.key as lkey, u.data->>'job_id' as ljob, u.data->'failure' as failure`);
  return sql`select t.key, t.number, t.title, t.project_key, t.state, t.unseen, t.updated_at${verCol},
  coalesce(nullif(t.data->>'kind', ''), 'topic') as kind, t.data->>'harness' as harness, t.data->>'model' as model,
  t.data->>'model_name' as model_name, ${latest} as latest, ${latestRole} as latest_role, l.status as latest_status, l.lkey as latest_key, l.ljob as latest_job, ${latestFailure} as latest_failure,
  t.data->>'round' as round,
  case when jsonb_typeof(t.data->'started_at') = 'number' then (t.data->>'started_at')::float8 end as started_at,
  ${context} as context, ${gist} as gist, ${progress} as progress, t.data->>'tone' as tone, t.data->>'board' as board, t.data->'view' as view,
  case when jsonb_typeof(t.data->'joined_at') = 'number' then (t.data->>'joined_at')::float8 end as joined_at, ${config} as config,
  case when jsonb_typeof(t.data->'pinned_at') = 'number' then (t.data->>'pinned_at')::float8 end as pinned_at,
  (t.data->>'title_custom') = 'true' as title_custom,
  ${repos} as repos,
  t.data->'chat' as chat, t.data->'started_by' as started_by, t.data->'ops' as ops, t.data->'outside' as outside,
  t.data->>'harness_title' as harness_title, t.data->>'provider_name' as provider_name, ${actions} as harness_actions, ${queuedJobs} as queued_jobs, ${queuedTotal} as queued_total,
  t.data->'revisit' as revisit, t.data->'bg_commands' as bg_commands, t.data->'bound_schedules' as bound_schedules, t.data->'owner_send' as owner_send, t.data->'note_meta' as note_meta, t.data->'delivery_state' as delivery_state, t.data->'worker_failover' as worker_failover, t.data->>'node' as node, t.data->'councils' as councils, t.data->'subagents' as subagents, t.data->'subagents_live' as subagents_live, t.data->'subagents_only' as subagents_only, ${session} as session, r.data as rdata
  from topics t left join lateral (
    ${latestLateral}
  ) l on true
  left join lateral (
    select ${RUNNING_DATA} as data from turns w where (t.data->'view'->>'group' = 'running' or t.state = '在做' or t.data->>'tone' in ('running', 'stuck', 'queued'))
      and w.topic_key = t.key and w.status = 'running' and w.role <> 'owner' and w.role <> 'event'
      order by w.seq desc, ${sql.raw(turnTrackOrder('w', 'desc'))}, w.key desc limit 1
  ) r on true`;
}

/** 普通话题（非管家、非负责人）：管家页和专项页直接读快照里的 session/context，普通话题则在打开话题页时由 /turns 补齐 */
const ORDINARY_TOPIC = `(coalesce(nullif(t.data->>'kind', ''), 'topic') = 'topic')`;
/** 首屏轻快照里的精简要点：只保留 essence（或退回 goal），去掉 involves/changed/related 等详情字段 */
const compactGistExpr = (maxChars: number): string => `(case
  when jsonb_typeof(t.data->'gist') <> 'object' then null
  when coalesce(t.data->'gist'->>'essence', '') <> '' then jsonb_build_object('essence', left((t.data->'gist'->>'essence') || '', ${maxChars}))
  when coalesce(t.data->'gist'->>'goal', '') <> '' then jsonb_build_object('goal', left((t.data->'gist'->>'goal') || '', ${maxChars}))
  else null
end)`;
const COMPACT_GIST = compactGistExpr(120);
const COMPACT_GIST_QUIET = compactGistExpr(80);
/** 静止普通话题：不在做、不等你、不卡住、未停住、无未读、无待答进度，首屏仅需列表轻字段；打开话题页时 /turns 补齐全部重字段 */
const QUIET_TOPIC = `(${ORDINARY_TOPIC}
  and coalesce(t.data->'view'->>'live', '') <> 'true'
  and coalesce(t.data->'view'->>'pressing', '') <> 'true'
  and coalesce(t.data->'view'->>'group', '') not in ('act', 'running')
  and t.state not in ('在做', '等你', '停住了', '可能卡住', '排队中')
  and not t.unseen
  and coalesce(t.data->>'tone', '') not in ('running', 'stuck', 'waiting', 'queued', 'stopped')
  and coalesce(t.data->>'board', '') not in ('wait', 'act', 'run', 'stop')
  and coalesce(t.data->'progress'->>'waiting', '') = '')`;
const SNAP_TOPICS = snapTopicsSql(600, false, true);
const SNAP_TOPICS_LEGACY = snapTopicsSql(600, false, false);

/** 删除墓碑安全增量窗口（6 天，严格短于服务端 7 天保留期）；超过该窗口的 since 自动回退为全量轻快照 */
export const TOMBSTONE_SAFE_MS = 6 * 86400 * 1000;

/**
 * 快照和轮次增量的游标往前留多少秒，保证并发写入、同一秒里的写入不漏。写入行的 _updated_at 是语句开始的时刻，一条写入从开始到提交
 * 可能等行锁、写几 MB 的一批，超过 5 秒时提交前取过增量的页面就再也取不到这一行（快照要等半小时一次的整份兜底，轮次没有兜底）。
 * 留 60 秒：重叠的部分前端按 key 合并，内容没变的行结构共享后不重画
 */
export const CURSOR_OVERLAP_S = 60;

/** K1（T1082）：GET /api/snapshot 的可选参数（见 snapshotFor()） */
export interface SnapshotOptions {
  pinc?: boolean;
  compact?: boolean;
  /** 带了（空串也算）就读 data_rev；和库里一样就只回 unchanged */
  rev?: string | null;
  /** K7（T1082 二期）：上一份的 keys_hash、questions_hash；带 since 且对上了就不发 keys、questions */
  khash?: string | null;
  qhash?: string | null;
  /** 多台机器共用一个后端：机器名（空串＝主节点） */
  node?: string;
}
/** K2、K3（T1082）：轮次和大厅的分页参数。limit 只在不带 after 时起作用；before 是往前翻（轮次是 seq，大厅是时刻，秒） */
export interface PageOptions {
  limit?: number | null;
  before?: number | null;
}

function runningNow(d: Record<string, unknown>): RunningNow {
  const steps: StepView[] = arr<StepView>(d.steps);
  const plan: PlanItem[] = arr<PlanItem>(d.plan);
  const live: StepView | undefined = [...steps].reverse().find((x: StepView) => x.status === 'running');
  return {
    step_label: unescapeHtml(str(live?.label)),
    step_kind: str(live?.kind),
    plan_done: plan.filter((x: PlanItem) => x.state === 'done').length,
    plan_total: plan.length,
    plan_doing: str(plan.find((x: PlanItem) => x.state === 'doing')?.title),
    started_at: typeof d.started_at === 'number' ? d.started_at : null,
  };
}

/** 话题的可选字段（v4 起陆续加的：要点、进度、停在哪、配置、回看、代发草稿、会话体检…）：有才带上，形状不对就不带 */
function topicExtras(r: SnapTopicRow): Partial<SnapshotTopic> {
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
  const view: TopicView | undefined = topicViewOf(r.view);
  if (view) out.view = view;
  if (r.joined_at !== null && r.joined_at !== undefined && Number(r.joined_at) > 0) out.joined_at = Number(r.joined_at);
  // v60 改名：title 是用户起的名字
  if ((r.kind === 'topic' || !r.kind) && r.title_custom === true) out.title_custom = true;
  // v59 置顶：只有普通话题有
  if ((r.kind === 'topic' || !r.kind) && r.pinned_at !== null && r.pinned_at !== undefined && Number(r.pinned_at) > 0) out.pinned_at = Number(r.pinned_at);
  // v43 话题用到的仓库与 v61 群里的话题：所在的群、谁开的、能做哪些操作（只有普通话题有）
  if (r.kind === 'topic' || !r.kind) {
    const repos = reposOf(r.repos);
    if (repos) out.repos = repos;
    const chat = chatOf(r.chat);
    if (chat) out.chat = chat;
    const starter = starterOf(r.started_by);
    if (starter) out.started_by = starter;
    const ops = opsOf(r.ops);
    if (ops) out.ops = ops;
    const outside = outsideOf(r.outside);
    if (outside) out.outside = outside;
    // 结果收件箱的层（待拍板、报错停住、已生效可用、排队上线中）和最新交付的提交走到哪了
    const delivery = deliveryStateOf(r.delivery_state);
    if (delivery) out.delivery_state = delivery;
    // 干活话题当前是否已切到备用模型
    const workerFailover = workerFailoverOf(r.worker_failover);
    if (workerFailover) out.worker_failover = workerFailover;
  }
  // v62：Harness 声明的名字、能做什么（门控表的键）；管家、负责人也带
  if (r.harness_title) out.harness_title = Array.from(r.harness_title).slice(0, 60).join('');
  // 跑在模型网关上的话题，供应商名（Antigravity · Flux · …的 Flux）：页头、输入框下那行和上下文浮层写出来，别看着像自带账号
  if (r.provider_name) out.provider_name = Array.from(r.provider_name).slice(0, 60).join('');
  const can = harnessActionsOf(r.harness_actions);
  if (can) out.actions = can;
  // v72：排在运行中任务后面的待执行消息（及超限时总条数）
  const queuedJobs = queuedJobsOf(r.queued_jobs);
  if (queuedJobs) {
    out.queued_jobs = queuedJobs;
    const total = Number(r.queued_total);
    if (Number.isInteger(total) && total > queuedJobs.length) out.queued_total = total;
  }
  // v20 话题现在的配置；v36 起负责人也带（它的换配置）。管家的不在这里换
  const config = r.kind === 'topic' || r.kind === 'lead' || !r.kind ? configOf(r.config) : undefined;
  if (config) out.config = config;
  // v34：约好到点回来看、等你确认的代发草稿（Covey 开关关着或没有时不推，这里也就没有）
  const revisit = revisitOf(r.revisit);
  if (revisit) out.revisit = revisit;
  // v77：本机长命令列表（带 os.stat 日志活跃度与 can_stop）
  const bgCommands = bgCommandsOf(r.bg_commands);
  if (bgCommands) out.bg_commands = bgCommands;
  // 绑定到本话题或近期驱动过本话题的周期任务
  const boundSchedules = boundSchedulesOf(r.bound_schedules);
  if (boundSchedules) out.bound_schedules = boundSchedules;
  const drafts = ownerSendOf(r.owner_send);
  if (drafts) out.owner_send = drafts;
  // v47 / v71 会话状态：管家、负责人与普通话题均透传
  const session = sessionOf(r.session);
  if (session) out.session = session;
  // v82：话题精读笔记轻摘要
  const noteMeta = noteMetaOf(r.note_meta);
  if (noteMeta) out.note_meta = noteMeta;
  if (typeof r.node === 'string' && r.node) out.node = r.node;
  if (Array.isArray(r.councils) && r.councils.length) {
    out.councils = r.councils as SnapshotTopic['councils'];
  }
  const subagents = subagentsOf(r.subagents);
  if (subagents) out.subagents = subagents;
  const subLive: number = Number(r.subagents_live);
  if (Number.isInteger(subLive) && subLive > 0) out.subagents_live = subLive;
  if (r.subagents_only === true || r.subagents_only === 'true') out.subagents_only = true;
  return out;
}

/** 一轮的可选字段，v4：answers（这一轮是回答问题卡）、failure（没做成）；v7：by、via、display、edited、note */
function turnExtras(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const answers = answersOf(d.answers);
  const failure = failureOf(d.failure);
  if (answers) out.answers = answers;
  // v100：回答这一轮带的附件摘要行
  const attachments = turnAttachmentsOf(d.attachments);
  if (attachments) out.attachments = attachments;
  if (failure) out.failure = failure;
  if (d.by === 'owner' || d.by === 'lead' || d.by === 'butler' || d.by === 'member' || d.by === 'auto') out.by = d.by;
  // v61：群里的同事说的那一行带名字（不知道时为空串）
  if (d.by === 'member') out.by_name = Array.from(str(d.by_name).trim()).slice(0, 40).join('');
  if (d.via === 'lead' || d.via === 'butler') out.via = d.via;
  if (typeof d.display === 'string' && d.display) out.display = d.display;
  if (d.edited === true) out.edited = true;
  if (d.merged === true) out.merged = true;
  if (typeof d.note === 'string' && d.note) out.note = d.note;
  const quote = quoteOf(d.quote);
  if (quote) out.quote = quote;
  const handed: HandedTarget[] = handedOf(d.handed);
  if (handed.length) out.handed = handed;
  if (typeof d.relayed_at === 'number' && d.relayed_at > 0) out.relayed_at = d.relayed_at;
  // v83：分房归属元数据、轮次冻结专项、网页语义可见域、统一排序时刻与持久化转交引用
  if (typeof d.home_room === 'string' && d.home_room.length <= 160
      && /^(butler|lead:[A-Za-z0-9_-]{1,128}|topic:[A-Za-z0-9_.:-]{1,128})$/u.test(d.home_room)) {
    out.home_room = d.home_room;
  }
  if (typeof d.turn_project_key === 'string' && d.turn_project_key.length <= 128) {
    out.turn_project_key = d.turn_project_key;
  }
  if (Array.isArray(d.feed_scopes)) {
    out.feed_scopes = d.feed_scopes
      .filter((s: unknown): s is string => typeof s === 'string' && s.length <= 160 && ROOM_KEY_RE.test(s))
      .slice(0, 8);
  }
  if (typeof d.room_at === 'number' && Number.isFinite(d.room_at) && d.room_at >= 0) {
    out.room_at = d.room_at;
  }
  const handoffRef = handoffRefOf(d.handoff_ref);
  if (handoffRef) out.handoff_ref = handoffRef;
  if (d.feishu_deduped === true) out.feishu_deduped = true;
  if (typeof d.source_op === 'string' && d.source_op && d.source_op.length <= 128) {
    out.source_op = d.source_op;
  }
  // v78：这一轮是谁起的（source）、是不是 Covey 自己起的（auto），事件行的小类（event）；只放行认得的值
  if (typeof d.source === 'string' && (TURN_SOURCES as readonly string[]).includes(d.source)) out.source = d.source as TurnSource;
  if (d.auto === true) out.auto = true;
  const autoWake = autoWakeOf(d.auto_wake);
  if (autoWake) out.auto_wake = autoWake;
  if (typeof d.event === 'string' && (TURN_EVENTS as readonly string[]).includes(d.event)) out.event = d.event as TurnEvent;
  // 管家同时做几件事时其余并行槽位的行并在管家这一个对话里：第几路、那一路里的第几条
  if (typeof d.track === 'number' && Number.isInteger(d.track) && d.track >= 1 && d.track <= 32) out.track = d.track;
  if (typeof d.track_seq === 'number' && Number.isInteger(d.track_seq) && d.track_seq >= 1) out.track_seq = d.track_seq;
  const ran: TurnRanWith = ranWithOf(d.ran_with);
  if (Object.keys(ran).length) out.ran_with = ran;
  const canvases = canvasesOf(d.canvases);
  if (canvases) out.canvases = canvases;
  // v97：改写过的长回复的大白话简版，body 是完整原稿；和 body 一样截到 64 KiB
  if (typeof d.plain_body === 'string' && d.plain_body) out.plain_body = clipBody(d.plain_body);
  return out;
}

/** 一轮属于哪次协作（v31）：属于哪次协作（collab）、用户那句话的消息 id（记忆的“查看原文”按它找） */
function turnCollab(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const collab = turnCollabOf(d.collab);
  if (collab) out.collab = collab;
  if (typeof d.message_id === 'string' && d.message_id && d.message_id.length <= 160) out.message_id = d.message_id;
  return out;
}

/** 一轮的完成标准和交付（v34）：完成标准（criteria）和交付（delivery），来自这一轮的检查点，没有就不带 */
function turnChecks(d: Record<string, unknown>): Partial<TurnView> {
  const out: Partial<TurnView> = {};
  const criteria = criteriaOf(d.criteria);
  if (criteria) out.criteria = criteria;
  const delivery = deliveryOf(d.delivery);
  if (delivery) out.delivery = delivery;
  return out;
}

/** 一轮带的记忆（v43）：这一轮带了几条记忆（memory，Covey 推来才有） */
function turnMemory(d: Record<string, unknown>): Partial<TurnView> {
  const memory = turnMemoryOf(d.memory);
  return memory ? { memory } : {};
}

/** v27：这一轮用的什么配置，只留认得的字段、每个最多 60 字 */
function ranWithOf(v: unknown): TurnRanWith {
  const o: Record<string, unknown> = obj(v);
  const out: TurnRanWith = {};
  for (const k of ['harness', 'provider', 'model', 'effort', 'workspace'] as const) {
    if (typeof o[k] === 'string' && o[k]) out[k] = (o[k] as string).slice(0, 60);
  }
  return out;
}

/** v83：持久化房间级转交引用白名单清洗 */
function handoffRefOf(v: unknown): TurnHandoffRef | undefined {
  const o: Record<string, unknown> = obj(v);
  const kind: string = str(o.kind);
  const fromRoom: string = str(o.from_room).slice(0, 160);
  const toRoom: string = str(o.to_room).slice(0, 160);
  if (!(HANDOFF_REF_KINDS as readonly string[]).includes(kind) || !fromRoom || !toRoom) return undefined;
  const fromJobKey: string = str(o.from_job_key).slice(0, 160);
  const sourceMessageId: string = str(o.source_message_id).slice(0, 160);
  return {
    kind: kind as HandoffRefKind,
    from_room: fromRoom,
    to_room: toRoom,
    ...(fromJobKey ? { from_job_key: fromJobKey } : {}),
    ...(sourceMessageId ? { source_message_id: sourceMessageId } : {}),
  };
}

/** v23：管家这一轮交给了谁，只留认得的字段 */
function handedOf(v: unknown): HandedTarget[] {
  return arr<unknown>(v).map((x: unknown) => obj(x)).filter((x: Record<string, unknown>) => typeof x.key === 'string' && x.key
    && (x.kind === 'topic' || x.kind === 'lead')).slice(0, 8).map((x: Record<string, unknown>): HandedTarget => ({
    key: str(x.key), kind: x.kind === 'lead' ? 'lead' : 'topic', number: num(x.number), title: str(x.title),
    project_key: str(x.project_key), how: str(x.how),
  }));
}

/** sync_state 一行设置条目的值 → 它的 data（同 snapshotData：不是对象或空对象是 null） */
function settingsData(v: unknown): Record<string, unknown> | null {
  const d: Record<string, unknown> = obj(obj(typeof v === 'string' ? safeJson(v) : v).data);
  return Object.keys(d).length ? d : null;
}

const TURN_COLS = sql`key, seq, role, status, body, data, ver`;
const TURN_COLS_LEGACY = sql`key, seq, role, status, body, data`;

interface TombstoneWireRow {
  type: string;
  key: string;
  topic_key?: string | null;
  ver?: number | string;
}

/** 把库里查出的删除墓碑行整理为前端消费的 SyncTombstone[] */
export function tombstonesOf(raw: unknown): SyncTombstone[] {
  const rows: TombstoneWireRow[] = Array.isArray(raw) ? raw as TombstoneWireRow[] : jsonRows<TombstoneWireRow>(raw);
  const out: SyncTombstone[] = [];
  for (const r of rows) {
    if (r.type !== 'topic' && r.type !== 'project' && r.type !== 'question' && r.type !== 'turn') continue;
    const key: string = str(r.key);
    if (!key) continue;
    const topicKey: string = str(r.topic_key);
    out.push({
      type: r.type,
      key,
      ...(topicKey ? { topic_key: topicKey } : {}),
      ver: verOf(r.ver),
    });
  }
  return out;
}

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

export function questionView(q: QuestionRow): QuestionView {
  const d: Record<string, unknown> = obj(q.data);
  const ver: number = verOf(q.ver);
  const autoControl: AutoControl | undefined = autoControlOf(d.auto_control);
  return {
    token: q.key,
    topic_key: q.topic_key,
    turn_key: q.turn_key,
    questions: arr(d.questions),
    state: q.state,
    answer: d.answer ?? null,
    extras: d.extras === true,
    delegatable: d.delegatable === true,
    ...(typeof d.auto_advance_at === 'number' ? { auto_advance_at: d.auto_advance_at } : {}),
    ...(d.auto_advance_mode === 'night' || d.auto_advance_mode === 'busy' ? { auto_advance_mode: d.auto_advance_mode } : {}),
    ...(d.auto_advance_level === 'light' || d.auto_advance_level === 'standard' || d.auto_advance_level === 'trust'
      ? { auto_advance_level: d.auto_advance_level } : {}),
    ...(typeof d.auto_advance_label === 'string' && d.auto_advance_label ? { auto_advance_label: d.auto_advance_label } : {}),
    ...(typeof d.auto_advance_hint === 'string' && d.auto_advance_hint ? { auto_advance_hint: d.auto_advance_hint } : {}),
    ...(d.auto_advance_holdable === true ? { auto_advance_holdable: true } : {}),
    ...(typeof d.closed_by === 'string' && d.closed_by ? { closed_by: d.closed_by } : {}),
    restorable: d.restorable === true,
    closed_at: typeof d.closed_at === 'number' ? d.closed_at : null,
    asked_at: typeof d.asked_at === 'number' ? d.asked_at : null,
    ...(typeof d.project_key === 'string' && d.project_key ? { project_key: d.project_key } : {}),
    ...(typeof d.topic_number === 'number' && d.topic_number > 0 ? { topic_number: d.topic_number } : {}),
    ...(typeof d.source_topic_key === 'string' && d.source_topic_key ? { source_topic_key: d.source_topic_key } : {}),
    ...(autoControl ? { auto_control: autoControl } : {}),
    ...(ver > 0 ? { ver } : {}),
  };
}

function jobIdOf(v: unknown): string | null {
  if (typeof v === 'number' && Number.isInteger(v) && v > 0) return String(v);
  const s: string = str(v).trim();
  return s || null;
}

/** 同一话题（按并行轨分组）只保留最新一条非事件在跑轮次，避免乱序写入或残留造成双在跑卡 */
export function dedupeRunningTurns<T extends TurnView & { topic_key?: string }>(turns: T[]): T[] {
  const winners = new Map<string, T>();
  const newer = (cand: T, prev: T): boolean => {
    if (cand.seq !== prev.seq) return cand.seq > prev.seq;
    const cv: number = cand.ver ?? 0;
    const pv: number = prev.ver ?? 0;
    if (cv !== pv) return cv > pv;
    const cs: number = cand.started_at ?? 0;
    const ps: number = prev.started_at ?? 0;
    if (cs !== ps) return cs > ps;
    return cand.key > prev.key;
  };
  for (const t of turns) {
    if (t.role === 'event' || t.status !== 'running') continue;
    const gk = `${typeof t.topic_key === 'string' && t.topic_key ? t.topic_key : '__single__'}::${t.track ?? 0}`;
    const prev: T | undefined = winners.get(gk);
    if (!prev || newer(t, prev)) winners.set(gk, t);
  }
  if (!winners.size) return turns;
  const keep = new Set<string>(Array.from(winners.values()).map((t: T) => t.key));
  return turns.filter((t: T) => t.role === 'event' || t.status !== 'running' || keep.has(t.key));
}

export function turnView(r: TurnRow): TurnView {
  const d: Record<string, unknown> = obj(r.data);
  const ver: number = verOf(r.ver);
  return {
    key: r.key,
    seq: r.seq,
    role: r.role,
    status: r.status,
    body: r.body,
    job_id: jobIdOf(d.job_id),
    started_at: typeof d.started_at === 'number' ? d.started_at : null,
    ended_at: typeof d.ended_at === 'number' ? d.ended_at : null,
    artifacts: artifactsOf(d.artifacts),
    ...(ver > 0 ? { ver } : {}),
    ...(Array.isArray(d.steps) ? { steps: arr<StepView>(d.steps).map((x: StepView) => (typeof x.label === 'string' ? { ...x, label: unescapeHtml(x.label) } : x)) } : {}),
    ...(typeof d.total_steps === 'number' && Number.isFinite(d.total_steps) && d.total_steps > 0
      ? { total_steps: Math.round(d.total_steps) }
      : {}),
    ...(typeof d.steps_count === 'number' && Number.isFinite(d.steps_count) && d.steps_count > 0
      ? { steps_count: Math.round(d.steps_count) }
      : {}),
    ...(typeof d.tool_steps === 'number' && Number.isFinite(d.tool_steps) && d.tool_steps > 0
      ? { tool_steps: Math.round(d.tool_steps) }
      : {}),
    ...(typeof d.think_steps === 'number' && Number.isFinite(d.think_steps) && d.think_steps > 0
      ? { think_steps: Math.round(d.think_steps) }
      : {}),
    // v69：一轮执行过程中的带时间戳中文进展说明（叙事主线交织流）
    ...(progressNotesOf(d.progress_notes) ? { progress_notes: progressNotesOf(d.progress_notes) } : {}),
    ...(typeof d.progress_notes_count === 'number' && Number.isFinite(d.progress_notes_count) && d.progress_notes_count > 0
      ? { progress_notes_count: Math.round(d.progress_notes_count) }
      : {}),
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
    // v68：负责人没对外汇报的唤醒轮（event 行）：为什么醒、调度记录原文
    ...(wakeOf(d.wake) ? { wake: wakeOf(d.wake) } : {}),
    ...(handoverOf(d.handover) ? { handover: handoverOf(d.handover) } : {}),
    // v58：在跑的这一轮已请求停止、还没停下
    ...(d.stopping === true ? { stopping: true } : {}),
    ...turnExtras(d),
    ...turnCollab(d),
    ...turnChecks(d),
    ...turnMemory(d),
  };
}

export function snapTopic(r: SnapTopicRow): SnapshotTopic {
  const kind: TopicKind = r.kind === 'butler' ? 'butler' : r.kind === 'lead' ? 'lead' : 'topic';
  const ctx = obj(r.context);
  const ver: number = verOf(r.ver);
  return {
    round: num(Number(r.round)),
    started_at: typeof r.started_at === 'number' ? r.started_at : null,
    context: typeof ctx.used === 'number' && typeof ctx.limit === 'number' ? { used: ctx.used, limit: ctx.limit } : null,
    running: r.rdata ? runningNow(obj(r.rdata)) : null,
    key: r.key,
    number: r.number,
    title: r.title,
    kind,
    project_key: r.project_key || null,
    state: r.state,
    // 负责人的 unseen 是整个专项的「有结果」（子话题做完没看，shared/topicView.ts）；管家没有
    unseen: kind === 'butler' ? false : r.unseen,
    updated_at: num(r.updated_at),
    harness: r.harness ?? '',
    model: r.model ?? '',
    ...(r.model_name ? { model_name: r.model_name } : {}),
    latest: oneLine(r.latest ?? ''),
    latest_role: r.latest_role ?? '',
    ...(ver > 0 ? { ver } : {}),
    ...topicExtras(r),
  };
}

/** 快照和话题轮次的读：门面类（workbench.query.service.ts）转过来 */
export class SnapshotReads {
  private readonly db: Executes;
  private readonly readStore: RoomReadStore;
  private noTombstoneTable = false;
  private noCollabTable = false;
  private noVerColumn = false;
  private noRoomAtColumn = false;
  private noLatestSummaryColumn = false;

  constructor(db: Executes, readStore?: RoomReadStore) {
    this.db = db;
    this.readStore = readStore ?? new RoomReadStore(db);
  }

  /**
   * 侧栏、看板、专项页的列表都从这里来：一条 SQL（T1082 二期：以前是先读版本、再并行 6 条，在平台 7 条连接的池子里一次占 6 条），
   * 一次返回。since（v38，上一次响应的 cursor）：只返回这之后变过的话题（话题行或它的轮次的 _updated_at 晚于 since），外加 keys
   * （现在所有话题的 key）和新的 cursor，响应带 partial: true；projects、questions、asks 照旧整份。since 不合法就当没带，返回整份。
   * 每次响应都带 cursor。cursor 是查询开始时数据库的 now() 往前留 CURSOR_OVERLAP_S 秒：并发写入、同一秒里的写入都不会漏，
   * 重叠的部分前端按 key 合并。一条语句里版本、游标和数据是同一个快照，对得上。
   *
   * K1（T1082，都是可选的，旧页面不带就和以前完全一样）：
   * - pinc：和 since 一起带时，专项也只回 since 之后改过的（projects_partial），外加 project_keys（所有专项的 key）和 project_counts（所有专项的计数）；
   * - compact：专项的 memory、library 不下发（空数组，响应带 compact: true），另给 memory_count、library_count（K1b）；
   *   话题最新一轮只读 240 字，归档的普通话题不带 config（ARCHIVED）；
   * - rev（不是 null 就算带了，空串也算）：和库里的 data_rev 一样（且不是空串）就只回 { unchanged, data_rev, synced_at }：
   *   同一条语句里先算版本，对上了别的部分一行都不扫（WHERE NOT hit 是整段跳过的一次性条件）。
   * K7（T1082 二期）：带了 pinc、khash 或 qhash 时响应带 keys_hash（所有话题 key 的集合哈希，按 key 排序，话题增删才变，
   * updated_at 换先后不变）和 questions_hash（开着的问题按 key 排序的 key、rev、改动时刻）；带 since 且 khash 对上时不发 keys、
   * 回 keys_unchanged: true，qhash 对上时不发 questions、回 questions_unchanged: true。
   */
  async snapshotFor(sinceRaw: string | null = null, opts: SnapshotOptions = {}): Promise<SnapshotReply> {
    const sinceMs: number = sinceRaw ? Date.parse(sinceRaw) : NaN;
    const sinceValid: boolean = !Number.isNaN(sinceMs) && (Date.now() - sinceMs <= TOMBSTONE_SAFE_MS);
    const since: string | null = sinceValid ? new Date(sinceMs).toISOString() : null;
    const wantRev: boolean = typeof opts.rev === 'string';
    const pinc: boolean = !!(since && opts.pinc);
    const compact: boolean = opts.compact === true;
    const hashes: boolean = !!(opts.pinc || opts.khash || opts.qhash);
    const gate = sql.raw('not (select ok from hit)');
    const changed = since
      ? sql` and (t._updated_at > ${since}::timestamptz or t.key in (select topic_key from turns where _updated_at > ${since}::timestamptz))`
      : sql``;
    // compact：专项的 memory、library 与 6 个详情大字段及 gaps 在库里就剥离，不读出来（详情由 /api/projects/:key 按需补齐）；pinc：没改过的专项只取 key 与计数列
    const pdata = compact
      ? sql`data - 'memory' - 'library' - 'checklist' - 'milestones' - 'actions' - 'decisions' - 'topic_keys' - 'background' - 'gaps'`
      : sql`data`;
    const counts = compact
      ? sql`, case when jsonb_typeof(data->'memory') = 'array' then jsonb_array_length(data->'memory') else 0 end as memory_count,
          case when jsonb_typeof(data->'library') = 'array' then jsonb_array_length(data->'library') else 0 end as library_count`
      : sql``;
    const projectCols = pinc
      ? sql`case when _updated_at > ${since}::timestamptz then ${pdata} end as data, (_updated_at > ${since}::timestamptz) as changed`
      : sql`${pdata} as data, true as changed`;
    const agg = (body: ReturnType<typeof sql>, order: string): ReturnType<typeof sql> =>
      sql`(select coalesce(json_agg(x order by ${sql.raw(order)}), '[]'::json) from (${body}) x)`;
    const clientRev: string = wantRev ? String(opts.rev) : '';
    const node: string = opts.node || '';
    const lastSyncName: string = nodeStateName('last_sync', node);
    const asksName: string = nodeStateName('asks', node);
    const nodeTopicCond = sql` and coalesce(t.data->>'node', '') = ${node}`;
    const nodePlainCond = sql` and coalesce(data->>'node', '') = ${node}`;
    const runSnap = (withTombstones: boolean, withVer: boolean, withReads: boolean, withRoomAt: boolean, withLatestSummary: boolean): Promise<unknown> => {
      const revExpr = node
        ? sql`(select coalesce(value->>'base', '') || '-' || coalesce(value->>'n', '0') from sync_state where name = ${nodeStateName('data_rev', node)})`
        : withReads ? REV_SQL : REV_SQL_NO_READS;
      const deletedCol = !node && since && withTombstones && withVer
        ? agg(sql`select entity_type as type, entity_key as key, topic_key, ver from sync_tombstones
            where deleted_at > ${since}::timestamptz and entity_type in ('topic', 'project', 'question') and ${gate}`, 'x.ver desc, x.key')
        : sql`'[]'::json`;
      const projectSql = node
        ? sql`select key, title, status, updated_at, '{}'::jsonb as data, false as changed from projects where false`
        : withVer
          ? sql`select key, title, status, updated_at, ver, ${projectCols}${counts} from projects where ${gate}`
          : sql`select key, title, status, updated_at, ${projectCols}${counts} from projects where ${gate}`;
      const questionSql = withVer
        ? sql`select key, topic_key, turn_key, state, data, ver, rev, floor(extract(epoch from _updated_at) * 1000)::bigint as touched
            from questions where state = 'open'${nodePlainCond} and ${gate}`
        : sql`select key, topic_key, turn_key, state, data, rev, floor(extract(epoch from _updated_at) * 1000)::bigint as touched
            from questions where state = 'open'${nodePlainCond} and ${gate}`;
      const readCols = node ? sql`'{}'::json as room_reads, '{}'::json as room_unread_turns` : snapshotRoomReadSql(gate, withReads, withRoomAt);
      // 一条语句：版本和游标、话题、轻量话题（算计数和 keys）、专项、开着的问题、asks、删除墓碑与跨端分房水位/未读。版本对上时其余各段整段跳过
      return this.db.execute(sql`with head as (
          select now() - make_interval(secs => ${CURSOR_OVERLAP_S}) as c, ${revExpr} as rev,
            (select value from sync_state where name = ${lastSyncName}) as synced,
            (select key from topics where data->>'kind' = 'butler'${nodePlainCond} order by updated_at desc limit 1) as butler_key
        ), hit as (
          select (${clientRev} <> '' and ${clientRev} = (select rev from head)) as ok
        )
        select (select c from head) as c, (select rev from head) as rev, (select synced from head) as synced, (select ok from hit) as hit,
          ${agg(sql`${snapTopicsSql(compact ? 160 : 600, compact, withVer, withLatestSummary)} where ${gate}${nodeTopicCond}${changed}`, 'x.updated_at desc, x.key')} as topics,
          ${since
            ? sql`(select coalesce(json_agg(json_build_array(key, project_key, state, coalesce(nullif(data->>'kind', ''), 'topic'), data->>'tone', data->>'board', data->'view', coalesce(data->'chat'->>'key', '')) order by updated_at desc, key), '[]'::json)
                from topics where ${gate}${nodePlainCond})`
            : sql`'[]'::json`} as lights,
          ${agg(projectSql, 'x.updated_at desc, x.key')} as projects,
          ${agg(questionSql, 'x.key')} as questions,
          (select value from sync_state where name = ${asksName} and ${gate}) as asks,
          ${deletedCol} as deleted,
          ${readCols}`);
    };
    let res: unknown;
    for (let attempt = 0; ; attempt += 1) {
      try {
        res = await runSnap(!this.noTombstoneTable, !this.noVerColumn, !this.readStore.missing, !this.noRoomAtColumn, !this.noLatestSummaryColumn);
        break;
      } catch (e: unknown) {
        const msg = `${String((e as { message?: unknown })?.message ?? '')} ${String((e as { cause?: { message?: unknown } })?.cause?.message ?? '')}`;
        if (attempt < 6 && missingTable(e)) {
          if (!this.readStore.missing && (msg.includes('room_read_state') || !since || this.noTombstoneTable)) {
            this.readStore.markMissing();
            continue;
          }
          if (since && !this.noTombstoneTable) {
            this.noTombstoneTable = true;
            continue;
          }
          if (!this.readStore.missing) {
            this.readStore.markMissing();
            continue;
          }
        }
        if (attempt < 6 && missingColumn(e)) {
          if (msg.includes('room_at') && !this.noRoomAtColumn) {
            this.noRoomAtColumn = true;
            continue;
          }
          if (msg.includes('latest_summary') && !this.noLatestSummaryColumn) {
            this.noLatestSummaryColumn = true;
            continue;
          }
          if (!this.noVerColumn) {
            this.noVerColumn = true;
            continue;
          }
          if (!this.noRoomAtColumn) {
            this.noRoomAtColumn = true;
            continue;
          }
          if (!this.noLatestSummaryColumn) {
            this.noLatestSummaryColumn = true;
            continue;
          }
        }
        throw e;
      }
    }
    const row = asRows<{ c: string | Date; rev: string | null; synced: unknown; hit: boolean; topics: unknown; lights: unknown; projects: unknown; questions: unknown; asks: unknown; deleted: unknown; room_reads: unknown; room_unread_turns: unknown }>(res)[0];
    const rev: string = str(row?.rev) || '0-0';
    const syncedAt: string | null = syncedOf(row?.synced);
    if (row?.hit === true) return { unchanged: true, data_rev: rev, synced_at: syncedAt };
    const cursor: string = new Date(row?.c ?? Date.now()).toISOString();
    const all: SnapshotTopic[] = jsonRows<SnapTopicRow>(row?.topics).map((r: SnapTopicRow) => snapTopic(r));
    // 网页里 kind=butler 的话题只留一个（updated_at 最新，已按它倒序）。增量时变过的只是一部分，最新的那个要从所有话题里找
    interface Light { key: string; project_key: string | null; state: string; kind: string; tone?: string | null; board?: string | null; view?: TopicView; isGroup?: boolean }
    // 轻量话题按紧凑数组从库里出来（不带键名，省带宽），附带 view 供服务端直数专项计数
    const lights: Light[] = since
      ? jsonRows<unknown[]>(row?.lights).map((a: unknown[]): Light => {
        const view: TopicView | undefined = topicViewOf(a[6]);
        return {
          key: str(a[0]),
          project_key: typeof a[1] === 'string' ? a[1] : null,
          state: str(a[2]),
          kind: str(a[3]),
          tone: typeof a[4] === 'string' ? a[4] : null,
          board: typeof a[5] === 'string' ? a[5] : null,
          ...(view ? { view } : {}),
          isGroup: Boolean(str(a[7])),
        };
      })
      : [];
    const butlerKey: string | undefined = since ? lights.find((t: Light) => t.kind === 'butler')?.key : all.find((t: SnapshotTopic) => t.kind === 'butler')?.key;
    const topics: SnapshotTopic[] = all.filter((t: SnapshotTopic) => t.kind !== 'butler' || t.key === butlerKey);
    type QuestionSnapRow = QuestionRow & { rev?: string; touched?: number };
    const questionRows: QuestionSnapRow[] = jsonRows<QuestionSnapRow>(row?.questions);
    const openQuestionKeys = new Set<string>(questionRows.map((q: QuestionSnapRow) => q.topic_key));
    // 专项卡上的话题计数直接数 view（成员与负责人在跑、排队或等你均纳入，旧数据由 shared/topicView.ts 同口径回退）
    const counted: Light[] = since ? lights.filter((t: Light) => t.kind !== 'butler' || t.key === butlerKey) : topics;
    const countsOf = (key: string): ProjectCounts => countProjectTopics(counted, key, openQuestionKeys);
    type ProjectSnapRow = ProjectRow & { changed?: boolean; memory_count?: number; library_count?: number };
    const projectRows: ProjectSnapRow[] = jsonRows<ProjectSnapRow>(row?.projects);
    const projects: SnapshotProject[] = projectRows.filter((p: ProjectSnapRow) => !pinc || p.changed === true).map((p: ProjectSnapRow): SnapshotProject => {
      const d: Record<string, unknown> = obj(p.data);
      // v40：「进度」标签的三样，按类型过滤；没推的不带这个键
      const checklist: ChecklistItem[] | undefined = checklistOf(d.checklist);
      const milestones: ProjectNote[] | undefined = projectNotesOf(d.milestones);
      const decisions: ProjectNote[] | undefined = projectNotesOf(d.decisions);
      // v41：「简报」的背景、动作、缺口，同样按类型过滤
      const background: string | undefined = backgroundOf(d.background);
      const actions: BriefAction[] | undefined = actionsOf(d.actions);
      const gaps: ProjectGap[] | undefined = gapsOf(d.gaps);
      const noteMeta = noteMetaOf(d.note_meta);
      const pver: number = verOf(p.ver);
      return {
        key: p.key,
        avatar: str(d.avatar),
        title: p.title,
        goal: str(d.goal),
        status: p.status,
        status_reason: str(d.status_reason),
        lead_topic_key: str(d.lead_topic_key) || null,
        started_at: typeof d.started_at === 'number' ? d.started_at : null,
        topic_keys: arr<string>(d.topic_keys),
        memory: compact ? [] : arr<MemoryItem>(d.memory),
        ...(/^[0-9a-f]{1,64}$/u.test(str(d.memory_version)) ? { memory_version: str(d.memory_version) } : {}),
        library: compact ? [] : arr<LibraryItem>(d.library),
        // K1b：compact 时 memory、library 是空数组，真的条数在这两个数里
        ...(compact ? { memory_count: num(p.memory_count), library_count: num(p.library_count) } : {}),
        updated_at: num(p.updated_at),
        ...(typeof d.pinned_at === 'number' && Number.isFinite(d.pinned_at) && d.pinned_at > 0 ? { pinned_at: d.pinned_at } : {}),
        ...(d.lane === 'main' || d.lane === 'side' ? { lane: d.lane } : {}),
        counts: countsOf(p.key),
        ...(pver > 0 ? { ver: pver } : {}),
        ...(checklist ? { checklist } : {}),
        ...(milestones ? { milestones } : {}),
        ...(decisions ? { decisions } : {}),
        ...(background ? { background } : {}),
        ...(actions ? { actions } : {}),
        ...(gaps ? { gaps } : {}),
        ...(noteMeta ? { note_meta: noteMeta } : {}),
      };
    });
    const asked: SettingsAsks | undefined = asksOf(settingsData(row?.asks));
    // K7：集合哈希。keys 按 key 排（话题增删才变，两个在跑的话题 updated_at 换先后不变）；问题按 key 排，带 rev 和改动时刻（内容变了也变）
    const keysHash: string = setHash(counted.map((t: Light) => t.key));
    const questionsHash: string = setHash(questionRows.map((q: QuestionSnapRow) => `${q.key}:${str(q.rev)}:${num(q.touched)}`));
    const keysSame: boolean = !!(since && opts.khash && opts.khash === keysHash);
    const questionsSame: boolean = !!(since && opts.qhash && opts.qhash === questionsHash);
    const deleted: SyncTombstone[] = since ? tombstonesOf(row?.deleted) : [];
    const resolvedButler: string | null = (since ? butlerKey : topics.find((t: SnapshotTopic) => t.kind === 'butler')?.key) ?? null;
    const readAvailable: boolean = !this.readStore.missing;
    const roomReads = readAvailable ? parseSnapshotRoomReads(row?.room_reads) : {};
    let roomUnread: Record<string, number> = {};
    if (readAvailable) {
      const topicsByKey = new Map<string, UnreadTopicInput>();
      if (since) {
        for (const t of counted) {
          topicsByKey.set(t.key, { key: t.key, project_key: t.project_key, kind: t.kind, isGroup: Boolean(t.isGroup) });
        }
      } else {
        for (const t of topics) {
          topicsByKey.set(t.key, { key: t.key, project_key: t.project_key, kind: t.kind, isGroup: Boolean(t.chat?.key) });
        }
      }
      const unreadProjects = projectRows.map((p: ProjectSnapRow) => {
        const d: Record<string, unknown> = obj(p.data);
        return { key: p.key, status: p.status, lead_topic_key: str(d.lead_topic_key) || null };
      });
      const unreadQuestions = questionRows.map((q: QuestionSnapRow) => {
        const d: Record<string, unknown> = obj(q.data);
        return {
          topic_key: q.topic_key,
          turn_key: q.turn_key,
          asked_at: typeof d.asked_at === 'number' ? d.asked_at : null,
        };
      });
      roomUnread = finalizeRoomUnread(roomReads, row?.room_unread_turns, unreadProjects, unreadQuestions, topicsByKey);
    }
    const out: SnapshotWire = {
      synced_at: syncedAt,
      butler_key: resolvedButler,
      projects,
      topics,
      ...(questionsSame ? {} : { questions: questionRows.map((q: QuestionSnapRow) => questionView(q)) }),
      // v34：Covey 算好的要你处理，和话题同一步推来；旧 Covey 没推过就不带，网页自己数
      ...(asked ? { asks: asked } : {}),
      ...(deleted.length ? { deleted } : {}),
      room_reads: roomReads,
      room_unread: roomUnread,
      cursor,
      ...(since ? { partial: true as const, keys: keysSame ? undefined : counted.map((t: Light) => t.key) } : {}),
      ...(pinc
        ? {
            projects_partial: true as const,
            project_keys: projectRows.map((p: ProjectSnapRow) => p.key),
            project_counts: Object.fromEntries(projectRows.map((p: ProjectSnapRow) => [p.key, countsOf(p.key)])),
          }
        : {}),
      ...(compact ? { compact: true as const } : {}),
      ...(wantRev || hashes ? { data_rev: rev } : {}),
      ...(hashes ? { keys_hash: keysHash, questions_hash: questionsHash } : {}),
      ...(keysSame ? { keys_unchanged: true as const } : {}),
      ...(questionsSame ? { questions_unchanged: true as const } : {}),
    };
    if (keysSame) delete out.keys;
    return out as SnapshotReply;
  }

  /** 增量 turns：seq > after 的，加上在跑的那一轮（每次都带）；after 省略 = 最近 200 轮 */
  /**
   * after：增量取数的起点（seq），只取它之后的和在跑的。since（上一次响应的 cursor）：另外带上这之后改过的轮次，排在在跑那一轮
   * 前面、后来才补全的那几行（你那一行的图后传上来、编辑并进原消息、答题记上回答）也换成新的，不用刷新页面。每次响应都带 cursor，
   * 和快照一样是数据库的 now() 往前留 CURSOR_OVERLAP_S 秒；since 不合法就当没带。
   * K2（T1082）：不带 after 时，limit（1..200，默认 200）是取最近几轮（按不同的 seq 数，同一个 seq 的几行一起给），before 是只取 seq
   * 比它小的（往前翻）；响应带 has_more
   * （比这次最早那一轮还早的有没有）。带 before 时不带 cursor：翻页不推进增量的游标。带 after 时 limit、before 不起作用。
   * 每次响应都带话题现在的 last_seq（Covey 推过才有）：服务端删掉 seq 比它大的轮次（推丢了的旧“在跑”行，trimTurns），增量里不会说，
   * 页面按它剪掉自己缓存里的这些行。
   */
  /** 单轮执行步骤直查（大厅等列表接口折叠步骤后展开时直接按主键读库，无需经 Bridge 往返） */
  async turnSteps(key: string): Promise<StepsFetchResult> {
    const res = await this.db.execute(sql`select data->'steps' as steps, data->'total_steps' as total_steps, data->'progress_notes' as progress_notes
      from turns where key = ${key} limit 1`);
    const row = asRows<{ steps: unknown; total_steps: unknown; progress_notes: unknown }>(res)[0];
    if (!row) throw new NotFoundException('没有这一轮');
    const steps: StepView[] = arr<StepView>(row.steps).map((x: StepView) => (typeof x.label === 'string' ? { ...x, label: unescapeHtml(x.label) } : x));
    const rawTotal: number = typeof row.total_steps === 'number' && Number.isFinite(row.total_steps) && row.total_steps > 0
      ? Math.round(row.total_steps)
      : steps.length;
    const totalSteps: number = Math.max(rawTotal, steps.length);
    const notes = progressNotesOf(row.progress_notes);
    return {
      steps,
      total_steps: totalSteps,
      ...(notes ? { progress_notes: notes } : {}),
      complete: totalSteps <= steps.length,
    };
  }

  async turns(key: string, after: number | null, sinceRaw: string | null = null, page: PageOptions = {}): Promise<TurnsResponse> {
    const sinceMs: number = sinceRaw ? Date.parse(sinceRaw) : NaN;
    const since: string | null = Number.isNaN(sinceMs) ? null : new Date(sinceMs).toISOString();
    const changed = since ? sql` or _updated_at > ${since}::timestamptz` : sql``;
    const limit: number = Math.min(Math.max(Math.floor(page.limit ?? TURNS_LIMIT_MAX), 1), TURNS_LIMIT_MAX);
    const before: number | null = after === null && typeof page.before === 'number' && Number.isInteger(page.before) && page.before >= 0 && page.before <= 2147483647 ? page.before : null;
    const older = before === null ? sql`` : sql` and seq < ${before}`;
    const runSingle = (withVer: boolean, withCollabs: boolean, withTombstones: boolean): Promise<unknown> => {
      const turnCols = withVer ? TURN_COLS : TURN_COLS_LEGACY;
      const headBase = withVer ? SNAP_TOPICS : SNAP_TOPICS_LEGACY;
      const turnsSub = after === null
        ? sql`select ${turnCols} from turns where topic_key = ${key} and seq in (
              select distinct seq from turns where topic_key = ${key}${older} order by seq desc limit ${limit + 1})
            order by seq asc, ${sql.raw(turnTrackOrder('turns', 'asc'))}, key asc`
        : sql`select ${turnCols} from turns where topic_key = ${key}
            and (seq > ${after} or status = 'running'${changed}) order by seq asc, ${sql.raw(turnTrackOrder('turns', 'asc'))}, key asc limit 500`;
      const qSub = withVer
        ? sql`select key, topic_key, turn_key, state, data, ver from questions
            where topic_key = ${key} and (state = 'open' or data->>'restorable' = 'true') order by _created_at desc limit 1`
        : sql`select key, topic_key, turn_key, state, data from questions
            where topic_key = ${key} and (state = 'open' or data->>'restorable' = 'true') order by _created_at desc limit 1`;
      const outboxSub = sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
        from outbox where topic_key = ${key} and kind not in ${ON_DEMAND_KINDS_SQL} order by seq desc limit 20`;
      const collabCol = withCollabs
        ? sql`(select coalesce(json_agg(cl order by cl.updated_at desc), '[]'::json) from (
            select key, data, updated_at from collabs
            where (integrator = ${key} or data->'helpers' @> jsonb_build_array(${key}::text))
              ${after === null ? sql`` : sql`and (state = 'open' or _updated_at > now() - interval '2 hours')`}
            order by updated_at desc limit 20) cl)`
        : sql`'[]'::json`;
      const delCol = after !== null && since && withTombstones && withVer
        ? sql`(select coalesce(json_agg(dl order by dl.ver desc, dl.key asc), '[]'::json) from (
            select entity_type as type, entity_key as key, topic_key, ver from sync_tombstones
            where topic_key = ${key} and deleted_at > ${since}::timestamptz and entity_type in ('turn', 'question')
            order by ver desc, entity_key asc limit 200) dl)`
        : sql`'[]'::json`;
      return this.db.execute(sql`with tk as (
          select key, data->>'workspace' as workspace, data->'memory' as memory, data->'last_seq' as last_seq,
            (select title from projects p where p.key = topics.project_key) as project_title
          from topics where key = ${key} limit 1
        )
        select
          now() - make_interval(secs => ${CURSOR_OVERLAP_S}) as c,
          (select row_to_json(h) from (${headBase} where t.key = ${key}) h) as head,
          (select row_to_json(e) from tk e) as extra,
          case when exists (select 1 from tk) then (select coalesce(json_agg(u order by u.seq asc, ${sql.raw(turnTrackOrder('u', 'asc'))}, u.key asc), '[]'::json) from (${turnsSub}) u) else '[]'::json end as turns,
          case when exists (select 1 from tk) then (select row_to_json(q) from (${qSub}) q) else null end as question,
          case when exists (select 1 from tk) then (select coalesce(json_agg(o order by o.seq desc), '[]'::json) from (${outboxSub}) o) else '[]'::json end as outbox,
          case when exists (select 1 from tk) then ${collabCol} else '[]'::json end as collabs,
          case when exists (select 1 from tk) then ${delCol} else '[]'::json end as deleted`);
    };
    let res: unknown;
    for (let attempt = 0; ; attempt += 1) {
      try {
        res = await runSingle(!this.noVerColumn, !this.noCollabTable, !this.noTombstoneTable);
        break;
      } catch (e: unknown) {
        const msg = `${String((e as { message?: unknown })?.message ?? '')} ${String((e as { cause?: { message?: unknown } })?.cause?.message ?? '')}`;
        if (attempt < 5 && missingTable(e)) {
          if (!this.noCollabTable && (msg.includes('collabs') || this.noTombstoneTable || !since || after === null)) {
            this.noCollabTable = true;
            continue;
          }
          if (!this.noTombstoneTable) {
            this.noTombstoneTable = true;
            continue;
          }
        }
        if (attempt < 5 && !this.noVerColumn && missingColumn(e)) {
          this.noVerColumn = true;
          continue;
        }
        throw e;
      }
    }
    const row = asRows<{
      c: string | Date;
      head: SnapTopicRow | null;
      extra: { workspace: string | null; project_title: string | null; memory: unknown; last_seq: unknown } | null;
      turns: unknown;
      question: QuestionRow | null;
      outbox: unknown;
      collabs: unknown;
      deleted: unknown;
    }>(res)[0];
    const head: SnapTopicRow | undefined = row?.head ?? undefined;
    if (!head) throw new NotFoundException('没有这个话题');
    const extra = row?.extra;
    const lastSeq: unknown = extra?.last_seq;
    const q: QuestionRow | undefined = row?.question ?? undefined;
    const memory: MemoryItem[] = arr<MemoryItem>(extra?.memory);
    const outbox: OutboxView[] = jsonRows<OutboxView>(row?.outbox);
    const collabs: CollabView[] = jsonRows<{ key: string; data: unknown }>(row?.collabs)
      .map((r: { key: string; data: unknown }) => collabOf(r.key, r.data))
      .filter((c: CollabView | null): c is CollabView => c !== null);
    const deleted: SyncTombstone[] = tombstonesOf(row?.deleted);
    let rows: TurnRow[] = jsonRows<TurnRow>(row?.turns);
    // 不带 after 时按“几个不同的 seq”取（协作的协助方那几行和话题里某一轮共用 seq，同一个 seq 的几行要么都在这一页、要么都不在，
    // 下一页带 before=<这一页最早的 seq> 才不会漏），多取了一个 seq 用来看前面还有没有
    const seqs: number[] = [...new Set(rows.map((r: TurnRow) => r.seq))];
    const hasMore: boolean = after === null && seqs.length > limit;
    if (hasMore) rows = rows.filter((r: TurnRow) => r.seq !== seqs[0]);
    return {
      topic: { ...snapTopic(head), workspace: extra?.workspace ?? '', project_title: extra?.project_title ?? null },
      turns: dedupeRunningTurns(rows.map((r: TurnRow) => turnView(r))),
      ...(before === null ? { cursor: new Date(row?.c ?? Date.now()).toISOString() } : {}),
      question: q ? questionView(q) : null,
      outbox,
      ...(collabs.length ? { collabs } : {}),
      ...(memory.length ? { memory } : {}),
      ...(deleted.length ? { deleted } : {}),
      ...(after === null ? { has_more: hasMore } : {}),
      ...(typeof lastSeq === 'number' && Number.isInteger(lastSeq) && lastSeq >= 0 ? { last_seq: lastSeq } : {}),
    };
  }
}
