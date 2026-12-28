/* 前后端共享的类型。字段名照 CONTRACT.md（snake_case 保持不变）。 */

/** 这份网页（服务端和页面同一个构建）实现到的数据约定版本 */
export const CONTRACT_VERSION = 63;

/** 大厅分页单次上限（K3，T1082） */
export const ROOM_LIMIT_MAX = 200;
/** 大厅一句话最多点名的参与者数，包含幕僚长入口。 */
export const SAY_TO_MAX = 8;

export const PROJECT_STATUSES = ['在做', '等你', '停住', '收起', '做完', '已取消'] as const;
export type ProjectStatus = (typeof PROJECT_STATUSES)[number];

export const TOPIC_STATES = ['等你', '在做', '做完', '已停止', '失败', '空闲'] as const;
export type TopicState = (typeof TOPIC_STATES)[number];

/** memory_fix（v31）：三层记忆的纠正（改条件、只限当次、确认长期），见 MemoryFixPayload；topic_pin（v59）：置顶或取消置顶普通话题；stop_and_retry/stop_and_switch（v63）：运行中原子停并重试/停并切模型 */
export const OUTBOX_KINDS = ['say', 'answer', 'stop', 'reopen', 'seen', 'forget', 'tidy', 'tidy_decide', 'settings', 'dismiss', 'launch', 'switch', 'memory_fix', 'recover', 'project_finish', 'project_stop', 'memory_undo', 'revisit_cancel', 'revisit_now', 'file_preview', 'file_open', 'semantic_search', 'edit_resend', 'end', 'council', 'council_say', 'council_decide', 'council_stop', 'queue_edit', 'queue_remove', 'queue_steer', 'quota_refresh', 'quota_config', 'project_join', 'project_move', 'project_pin', 'project_lane', 'project_expire', 'topic_pin', 'topic_archive', 'steward_append', 'stuck_look', 'stop_and_retry', 'stop_and_switch', 'terminal_ticket'] as const;
export type OutboxKind = (typeof OUTBOX_KINDS)[number];
export const isOutboxKind = (v: string): v is OutboxKind =>
  (OUTBOX_KINDS as readonly string[]).includes(v);

export const OUTBOX_STATES = ['new', 'done', 'failed'] as const;
export type OutboxState = (typeof OUTBOX_STATES)[number];

/** collab（v31）：一次协作（多参与者的往返），见 CollabView。
 * login（自托管，T653）：主人在飞书对一个网页登录请求点了允许或拒绝，key 是请求 id，data 是 `{decision: 'approved' | 'denied', decided_at}`；妙搭模式没有这张表，收到就跳过 */
export const SYNC_TYPES = ['project', 'topic', 'turn', 'question', 'settings', 'collab', 'login'] as const;
export type SyncType = (typeof SYNC_TYPES)[number];
export const isSyncType = (v: string): v is SyncType =>
  (SYNC_TYPES as readonly string[]).includes(v);

/** 三层记忆（v31，docs/web.md 协作与三层记忆）：rule 长期约定、decision 当前决定、history 历史记录 */
export const MEMORY_LAYERS = ['rule', 'decision', 'history'] as const;
export type MemoryLayer = (typeof MEMORY_LAYERS)[number];
/** 一条记忆现在还算不算数：active 有效、done 做完、superseded 被替代（带 superseded_by）、void 作废 */
export const MEMORY_VALID = ['active', 'done', 'superseded', 'void'] as const;
export type MemoryValid = (typeof MEMORY_VALID)[number];
/** 来源方（Covey core/turn_source.py 的 PARTIES）；level 只由 Bridge 按真实入口写：owner 是主人原话且出处是 Bridge 收进来的，其余 agent */
export type MemoryParty = 'owner' | 'butler' | 'lead' | 'topic' | 'bridge';
/** 一条记忆的出处：旧数据只有 at（记下的时刻）；v31（Covey app/web_collect.py memory_row）知道的另带 message_id（那条消息）
 * 或 question（那道题的记录）和它的 item、index，topic 和它的 topic_number，job，主人的原话 quote */
export interface MemoryOrigin {
  topic_number?: number;
  at?: number | string;
  message_id?: string;
  question?: string;
  item?: string;
  index?: number;
  topic?: string;
  seq?: number;
  job?: string;
  quote?: string;
  chat?: string;
}
/** 适用范围和条件：Covey 推的是一句话（空串是没写）；也认分开写的几项（范围、什么时候、例外） */
export type MemoryApplies = string | { scope?: string; when?: string; except?: string; [k: string]: unknown };
/** 一轮带它的那一段（Covey core/memory.py 的 PARTS）：主人的话在它那一层（rule 长期约定、decision 当前决定），别人记的是 reference 待核对参考；历史记录和风格行没有 */
export type MemoryPart = 'rule' | 'decision' | 'reference';
export interface MemoryItem {
  id?: string;
  said_by?: string;
  origin?: MemoryOrigin;
  text: string;
  kind?: string;
  source?: string;
  at?: number | string;
  /** v31，都可选：没有 layer 的是旧数据，面板照旧画。layer 风格行也是 rule（kind 是 style） */
  layer?: MemoryLayer | string;
  asserted_by?: MemoryParty | string;
  recorded_by?: MemoryParty | string;
  level?: 'owner' | 'agent' | string;
  applies?: MemoryApplies;
  valid?: MemoryValid | string;
  superseded_by?: string;
  /** owner 或 lead（said_by 跟着它） */
  by?: string;
  part?: MemoryPart | string | null;
  /** project:<专项>:<id>，和任务记录的 memory_ids 一样 */
  ref?: string;
  /** 专项的话题下一轮带不带它 */
  carried?: boolean;
  /** 来自开了脱敏的话题：只有开了脱敏的话题带它 */
  redacted?: boolean;
}
export interface LibraryItem {
  topic_number?: number;
  kind?: string;
  size?: number;
  name: string;
  link?: string;
  at?: number | string;
}
/** 一轮的一个产物（Covey 数据约定 v32，和飞书答案卡的「产物」同一份）：只有文件名，没有本机路径 */
export interface ArtifactItem {
  name: string;
  /** 本机绝对路径（用于网页内右侧预览与本机打开） */
  path?: string;
  /** 传到云空间后的链接（https） */
  link?: string;
  /** v32：传上去的字节数 */
  size?: number;
  /** v32：没传上的原因 */
  error?: string;
  /** v32：还在往云空间传 */
  uploading?: boolean;
}

/** v32：服务端收下一轮的产物时只留认得的字段：文件名（必有，200 字内）、本机路径、云空间链接（只认 https）、大小、没传上的原因、在传；最多 50 个 */
export function artifactsOf(v: unknown): ArtifactItem[] {
  const out: ArtifactItem[] = [];
  for (const x of Array.isArray(v) ? v.slice(0, 50) : []) {
    const o: Record<string, unknown> = x && typeof x === 'object' && !Array.isArray(x) ? (x as Record<string, unknown>) : {};
    const name: string = typeof o.name === 'string' ? o.name.trim().slice(0, 200) : '';
    if (!name) continue;
    const item: ArtifactItem = { name };
    if (
      typeof o.path === 'string' &&
      o.path.length <= 1024 &&
      (o.path.startsWith('/Users/') || o.path.startsWith('/home/') || o.path.startsWith('/tmp/') || o.path.startsWith('/private/tmp/') || o.path.startsWith('~/'))
    ) {
      item.path = o.path;
    }
    if (typeof o.link === 'string' && /^https:\/\/[^\s]+$/u.test(o.link) && o.link.length <= 2000) item.link = o.link;
    if (typeof o.size === 'number' && Number.isFinite(o.size) && o.size >= 0) item.size = Math.round(o.size);
    if (typeof o.error === 'string' && o.error.trim()) item.error = o.error.trim().slice(0, 300);
    if (o.uploading === true) item.uploading = true;
    out.push(item);
  }
  return out;
}

/** v63 兼容可选字段：1 分钟静态页引用（决策前背景页 / 交付后核对页） */
export interface OneMinPageRef {
  name: string;
  kind?: 'decision' | 'delivery';
  path?: string;
  link?: string;
  size?: number;
  uploading?: boolean;
}

export function oneMinPageOf(v: unknown): OneMinPageRef | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined;
  const o: Record<string, unknown> = v as Record<string, unknown>;
  const name: string = typeof o.name === 'string' ? o.name.trim().slice(0, 200) : '';
  if (!name) return undefined;
  const item: OneMinPageRef = { name };
  if (o.kind === 'decision' || o.kind === 'delivery') item.kind = o.kind;
  if (
    typeof o.path === 'string' &&
    o.path.length <= 1024 &&
    (o.path.startsWith('/Users/') || o.path.startsWith('/home/') || o.path.startsWith('/tmp/') || o.path.startsWith('/private/tmp/') || o.path.startsWith('~/'))
  ) {
    item.path = o.path;
  }
  if (typeof o.link === 'string' && /^https:\/\/[^\s]+$/u.test(o.link) && o.link.length <= 2000) item.link = o.link;
  if (typeof o.size === 'number' && Number.isFinite(o.size) && o.size >= 0) item.size = Math.round(o.size);
  if (o.uploading === true && !item.link) item.uploading = true;
  return item.path || item.link || item.uploading ? item : undefined;
}
export const QUESTION_SUMMARY_MAX_CHARS = 300;
export const QUESTION_SOURCE_TOPICS_MAX = 6;

export interface QuestionSourceRef {
  topic_key: string;
  number: number;
  title: string;
  inferred?: boolean;
  auto_linked?: boolean;
}

export interface TopicByNumberFound {
  found: true;
  key: string;
  number: number;
  title: string;
  kind: 'topic' | 'lead' | 'butler';
  project_key: string | null;
  state: string;
  archived?: boolean;
  node?: string;
}

export interface TopicByNumberMissing {
  found: false;
  number: number;
}

export type TopicByNumberResponse = TopicByNumberFound | TopicByNumberMissing;

export interface QuestionOption {
  label: string;
  description?: string;
}
export interface QuestionItem {
  id: string;
  header?: string;
  question: string;
  options: QuestionOption[];
  multiple?: boolean;
  /** 题目下面那行“背景”（Covey v20） */
  context?: string;
  /** v63 兼容可选字段（W52 FEAT-054）：题级背景/依据/代价 */
  background?: string;
  evidence?: string;
  cost?: string;
  /** v63 兼容可选字段（W51 FEAT-028）：是否必须由本人确认（一档高危、审批、owner_asked、敏感题或幕僚长题）；仅显式 false 时允许按推荐代填 */
  must_owner?: boolean;
}

export interface QuestionSteward {
  id: string;
  name: string;
  project_key: string;
  project_name: string;
  lead: boolean;
  risk: string;
  why?: string;
  context?: string;
  recommend?: string;
  if_not?: string;
}

export interface AnsweredReviewSource {
  id: string;
  name: string;
  project_key: string;
  project_name: string;
  lead: boolean;
  risk?: string;
}

export interface AnsweredReview {
  token: string;
  topic_key: string;
  source: AnsweredReviewSource;
  at: number;
  text: string;
  grounds: string[];
}

/** 一个 open 的问题（key 即问题 token） */
export interface QuestionView {
  token: string;
  topic_key: string;
  turn_key: string | null;
  questions: QuestionItem[];
  state: string;
  answer: unknown;
  /** 幕僚长接管审阅/出面发卡元信息（旧记录或普通问题不带） */
  steward?: QuestionSteward;
  /** v63 兼容可选字段（W52 FEAT-054）：整张问题卡的总背景与来源话题列表 */
  summary?: string;
  source_topic_key?: string;
  source_topics?: QuestionSourceRef[];
  source_topics_omitted?: number;
  /** v63 兼容可选字段：1 分钟决策背景静态页入口 */
  decision_page?: OneMinPageRef;
  /** “不处理”能不能点（Covey v20，同飞书问题卡；v29 去掉了先问一句） */
  extras?: boolean;
  /** 点了“不处理”、话题下一轮还没带走：还能撤销（这时 state 不是 open） */
  restorable?: boolean;
  closed_at?: number | null;
  /** 什么时候问的（秒，Covey v9）：大厅按它把问题排进时间线 */
  asked_at?: number | null;
}

export interface OutboxView {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  state: string;
  message: string;
  created_at: string;
}

export interface StepView {
  id?: string;
  kind: string;
  label: string;
  /** 点开一行时显示：模型说了目的的那一步的命令，或被截断的完整名字（Covey contract v18，旧版没有） */
  detail?: string;
  started_at: number | null;
  ended_at: number | null;
  status: string;
}

/** 执行过程中带时间戳的模型中间回复 / 思考摘要，用于在过程流里按时间排在对应工具调用上方（v63 补齐可选 id/seq/streaming） */
export interface LiveProcessEvent {
  id?: string;
  seq?: number;
  ts: number;
  kind: 'content' | 'reasoning';
  text: string;
  streaming?: boolean;
}

/** v63：统一实时阶段规范码（解析层同时兼容 waiting_model/thinking/tool_running/streaming_text 等字符串别名） */
export const LIVE_STAGE_CODES = [
  'submitted',
  'queued',
  'spawning',
  'connecting',
  'reading_context',
  'waiting_ttft',
  'reasoning',
  'tool_use',
  'streaming',
  'settling',
] as const;
export type LiveStageCode = (typeof LIVE_STAGE_CODES)[number];

export interface LiveActiveStep {
  id?: string;
  kind?: string;
  title?: string;
  label?: string;
  started_at?: number | null;
}

export interface LiveRetryInfo {
  attempt?: number;
  limit?: number | null;
  next_at?: number | null;
  since?: number | null;
  reason?: string;
  delay_s?: number | null;
}

export interface LiveFailoverInfo {
  from_model?: string;
  to_model?: string;
  from_harness?: string;
  to_harness?: string;
  reason?: string;
  at?: number | null;
}

export interface LiveStageObject {
  code: LiveStageCode | string;
  label?: string;
  detail?: string;
  since?: number | null;
  heartbeat_at?: number | null;
  process_alive?: boolean;
  ttft_ms?: number | null;
  active_step?: LiveActiveStep | null;
  retry?: LiveRetryInfo | null;
  failover?: LiveFailoverInfo | null;
  reasoning_preview?: string;
  reasoning_chars?: number;
  redacted?: boolean;
}

/** v63：同时兼容字符串（含别名）与结构化对象 */
export type LiveStage = LiveStageCode | string | LiveStageObject;
export interface PlanItem {
  title: string;
  state: string;
}
export interface TokenUsage {
  input?: number;
  output?: number;
  cache_read?: number;
  total?: number;
}
export interface TurnNote {
  kind: string;
  text: string;
  scope?: string;
  entry_id?: string;
}
export interface StartedTopic {
  key: string;
  number: number;
  title: string;
  harness?: string;
}
/** v23：管家交给了谁。kind=topic 是话题（how：start 开的、send 转的、fork 分叉的），kind=lead 是专项的负责人（title 是专项名） */
export interface HandedTarget {
  key: string;
  kind: 'topic' | 'lead';
  number: number;
  title: string;
  project_key: string;
  how: string;
}
export interface ContextUse {
  used: number;
  limit: number;
}

/* ---- v4：话题要点、进度、问题卡的回答、没做成的一轮（都可选，拿不到就不画） ---- */
export interface TopicGist {
  essence?: string;
  goal?: string;
  involves?: string;
  related?: number[];
  changed?: string;
  updated_at?: number;
}
export interface TopicProgress {
  /** 当前运行任务号（正整数或 null；旧版 Bridge 缺此字段时为 undefined，保持 v63 向后兼容） */
  job_id?: number | null;
  /** 当前运行任务收到首个模型输出的时刻（秒）；未收到或旧快照省略 */
  first_output?: number | null;
  /** 当前运行任务是否已有真实执行步骤或轨迹事件；旧快照省略 */
  has_steps?: boolean;
  /** 检查点的阶段那句话 */
  phase?: string;
  plan_done?: number;
  plan_total?: number;
  last_activity_at?: number | null;
  /** 最后一步的人话，如“在跑测试” */
  last_activity?: string;
  /** 估不出来时为 null */
  eta_seconds?: number | null;
  /** 超过 Covey 设的分钟数（COVEY_PROGRESS_STUCK_MINUTES）没有动静；最新一步是还在跑的命令时不算 */
  maybe_stuck?: boolean;
  /** 当前这步比此前平均每步慢时才有（docs/web.md 进度）：第几步、几时开始、已做几秒、此前平均每步几秒；否则为 null */
  slow_step?: TopicSlowStep | null;
  /** 最新一步是还在跑的命令时才有：几时开始、已跑几秒（到分钟）、是否已跑满卡住的分钟数 */
  command?: TopicCommand;
  /** v58：已请求停止、任务还没停下（记录是 cancel_requested）：网页把“在做”写成“正在停…”；停下后这一轮不再推 progress */
  stopping?: boolean;
  /** v63：结构化实时阶段（兼容字符串与对象）、心跳与重试/切换叠加态 */
  live_stage?: LiveStage;
  heartbeat_at?: number | null;
  process_alive?: boolean;
  retry?: LiveRetryInfo | null;
  failover?: LiveFailoverInfo | null;
}
export interface TopicSlowStep {
  number: number;
  since: number | null;
  seconds: number;
  usual: number | null;
}
export interface TopicCommand {
  since: number | null;
  seconds: number;
  long: boolean;
}
export interface TurnAnswer {
  question: string;
  choice: string;
}
export const FAILURE_ACTIONS = ['continue', 'retry', 'diagnose', 'split', 'switch_model'] as const;
export type FailureAction = (typeof FAILURE_ACTIONS)[number];
/** v33：网页发 recover 操作能做的（和任务卡上同名按钮是同一个调用）；stop_auto_retry 只在排着自动重试时有 */
export const RECOVER_ACTIONS = ['continue', 'retry', 'diagnose', 'split', 'stop_auto_retry'] as const;
export type RecoverAction = (typeof RECOVER_ACTIONS)[number];
/** 一颗按钮在网页上怎么做（v33 failure.how）：recover 发 recover 操作、switch 打开同页的换配置、feishu 只有飞书能做 */
export const FAILURE_HOWS = ['recover', 'switch', 'feishu'] as const;
export type FailureHow = (typeof FAILURE_HOWS)[number];
/** 按钮的 key：没成功的一轮能做的，加上排着自动重试时的“停止自动重试” */
export type FailureButton = FailureAction | 'stop_auto_retry';
/** v33：排好的自动重试（只在排着时有）：几点重试（秒）、第几次、一共几次（限流那条有进展就重新数，为 null）、为什么、现在就跑它的是哪个 action */
export interface TurnAutoRetry {
  state: 'pending';
  at: number | null;
  attempt: number | null;
  total: number | null;
  kind: string;
  now: 'retry' | 'continue';
}
export interface TurnFailure {
  title: string;
  detail?: string;
  actions: FailureAction[];
  /** v33：按钮上的字（和任务卡一样：continue 是“检查并继续”，结果没发出去时是“重新投递结果”；retry 是“现在重试”） */
  labels?: Partial<Record<FailureButton, string>>;
  /** v33：每颗按钮怎么做 */
  how?: Partial<Record<FailureButton, FailureHow>>;
  /** v33：排着的自动重试；有它时只画“现在重试”“停止自动重试”和 actions 里别的，不另画 continue/retry */
  auto_retry?: TurnAutoRetry;
}
/** v33：recover 操作的 payload（topic_key 是那一轮所在的话题、管家或负责人） */
export interface RecoverPayload {
  job_id: string;
  action: RecoverAction;
}

/* ---- v31：多参与者协作（docs/web.md 协作与三层记忆；规则在 Covey core/collab.py，网页一侧的移植在 shared/collab.ts） ---- */
/** 一轮属于哪次协作：汇总方交结论的那一轮是 integrator，协助方答咨询的那一轮（和它的回执行）是 helper */
export interface TurnCollab {
  key: string;
  role: 'integrator' | 'helper';
}
/** 一条证据：一句话，或带出处（话题的哪一轮、链接） */
export interface CollabEvidence {
  text: string;
  link?: string;
  topic_key?: string;
  seq?: number;
}
/** 协助方的答复：正文、证据、出处话题的哪一轮、核查时刻（秒） */
export interface CollabReply {
  text: string;
  evidence: CollabEvidence[];
  topic_key?: string;
  seq?: number;
  at?: number;
}
/** 一次咨询（number 1）或澄清（number 2）：谁问谁、状态（core/collab.py 的 ASK_TRANSITIONS）、问的话、答复 */
export interface CollabAsk {
  id: string;
  from: string;
  to: string;
  number: number;
  state: string;
  text: string;
  reply: CollabReply | null;
  /** 未接手、失败、到期、已取消时的原因（Covey collab_records.view 的 reason）；没有是空串 */
  reason: string;
  /** Covey 给的状态词（ASK_WORDS 的词），没有时网页自己按 state 取 */
  words?: string;
  /** 已结束（取消、到期）后才到的答复：只留档，不唤醒 */
  late?: { text: string; at?: number } | null;
}
/** 根请求：主人发起这次协作的那句话（消息 id；网页发的是 web-<op_id>），可另带任务键 */
export interface CollabRoot {
  message_id?: string;
  job?: string;
}
/** 协作条目（type=collab）：一次协作只有一个汇总方，其余是协助方；state 是 open、done、cancelled */
export interface CollabView {
  key: string;
  root: CollabRoot;
  integrator: string;
  helpers: string[];
  state: string;
  goal_rev?: string;
  created_at: number;
  updated_at: number;
  asks: CollabAsk[];
}

/** v7：主人那一轮是谁说的（你、专项负责人、管家） */
export type TurnBy = 'owner' | 'lead' | 'butler';
/** v19：一轮带的一张图。id 是内容哈希，图从 /api/images/:id 取（要登录、只有主人）；sent 主人发的，shown 任务推给主人看的（show_images，带 note）；gone 是网页上已过期 */
export interface TurnImage {
  id: string;
  w?: number;
  h?: number;
  kind?: 'sent' | 'shown';
  note?: string;
  gone?: boolean;
}

/** v27：这一轮用的什么配置（启动卡上的叫法），网页写在回答下面 */
export interface TurnRanWith {
  harness?: string;
  provider?: string;
  model?: string;
  /** 模型响应实际返回的真实 model ID（如 claude-opus-4-6-20250514） */
  actual_model?: string;
  effort?: string;
  workspace?: string;
  redaction?: string;
}

export interface TurnView {
  /** v58：在跑的这一轮已请求停止、还没停下（同话题 progress.stopping）：这一轮的“在做”写成“正在停…” */
  stopping?: boolean;
  /** v31 新增，可选：这一轮属于哪次协作、是汇总方还是协助方 */
  collab?: TurnCollab;
  /** v31 新增，可选：这一轮主人那句话的消息 id（记忆的“查看原文”按它找） */
  message_id?: string;
  /** v27 新增，可选：这一轮用的 Harness、供应商、模型、思考、工作区、脱敏 */
  ran_with?: TurnRanWith;
  /** v19 新增，可选：这一轮的图 */
  images?: TurnImage[];
  /** v19：主人对上一条消息的编辑，改后的全文已经放在原消息那一行（display、edited），这一行不再单画 */
  merged?: boolean;
  /** v7 新增，可选：谁说的；via 是把你的原话转来的一方 */
  by?: TurnBy;
  via?: 'lead' | 'butler';
  /** v7：去掉内部前缀、给人看的正文（和 body 不同时才有）；edited 是你编辑过的消息；note 是答题时选项之外写的字 */
  display?: string;
  edited?: boolean;
  note?: string;
  /** v4 新增，可选 */
  answers?: TurnAnswer[];
  failure?: TurnFailure;
  /** v3 新增，都可选 */
  steps?: StepView[];
  /** 可选（保持 v63 契约兼容）：步骤截断或尚未下发明细时的总步数 */
  total_steps?: number;
  /** 运行轮次收到首个模型输出的时刻（秒，来自后端 timings.first_output）；未收到或旧快照省略 */
  first_output?: number | null;
  /** 运行轮次最近一次真实活动时刻（秒，来自后端任务记录与轨迹）；无或旧快照省略 */
  last_activity_at?: number | null;
  /** 运行轮次是否已有真实执行步骤或轨迹事件（即使明细未下发或已全部结束）；旧快照省略 */
  has_steps?: boolean;
  plan?: PlanItem[];
  usage?: TokenUsage;
  seconds?: number;
  speed?: number;
  context?: ContextUse;
  notes?: TurnNote[];
  started_topics?: StartedTopic[];
  /** v23：管家这一轮把你的话交给了谁（开的、转的话题，转给的负责人） */
  handed?: HandedTarget[];
  /** v23：普通话题这一轮的结论发到私聊顶层的时刻（秒） */
  relayed_at?: number;
  /** 可选，版本不升（保持 v63 契约兼容）：专项的话题由负责人接着推的一轮（负责人派的、替答续跑的、到点回来看叫醒的，
   *  或你答了这几种轮问的题），正常做完、没留问题卡、没带 failure 时带：“已交回「专项名」负责人续推，无需你操作”（最多 120 字）。
   *  你自己在话题里说的（含同专项协调请求）、留了问题卡或没做完的、普通话题和停住/过期的专项、管家和负责人的轮次都不带 */
  handed_back?: string;
  /** 大厅（/api/room）：这一轮属于哪个话题（管家、负责人或普通话题） */
  topic_key?: string;
  /** 管家并行支线（1..4）折回主线时的轨号与轨内序号（可选，保持 v63 契约兼容） */
  track?: number;
  track_seq?: number;
  /** v63 兼容可选字段：1 分钟交付核对静态页入口 */
  review_page?: OneMinPageRef;
  key: string;
  seq: number;
  role: string;
  status: string;
  body: string;
  job_id: string | null;
  started_at: number | null;
  ended_at: number | null;
  artifacts: ArtifactItem[];
  /** v34：这一轮检查点里的完成标准（{item, state: 满足|没满足|没查, evidence}），没有就不带 */
  criteria?: TurnCriterion[];
  /** v34：这一轮检查点里的交付（提交号、部署到哪、怎么验的），没有就不带 */
  delivery?: TurnDelivery;
  /** 执行过程中带时间戳的模型中间回复与思考摘要（用于过程流按时间与工具分组展示） */
  live_events?: LiveProcessEvent[];
  /** v63：流式直推实时阶段、序号、心跳、首字耗时与思考预览（均可选，向后兼容旧版 Bridge） */
  live_stage?: LiveStage;
  live_seq?: number;
  heartbeat_at?: number | null;
  process_alive?: boolean;
  ttft_ms?: number | null;
  retry?: LiveRetryInfo | null;
  failover?: LiveFailoverInfo | null;
  reasoning_preview?: string;
  reasoning_chars?: number;
}

export interface OutboxRequest {
  op_id: string;
  kind: OutboxKind;
  topic_key?: string;
  project_key?: string;
  payload: Record<string, unknown>;
}
export interface OutboxResponse {
  seq: number;
  op_id: string;
  state: string;
  message?: string;
}
/** 按 op_id 读一条发件的结果（看板「整理」这种不属于话题的动作用） */
export interface OutboxStatus {
  op_id: string;
  kind: string;
  state: string;
  message: string;
  created_at: string;
}

/* ---- v1：快照、增量 turns、搜索 ---- */
export type TopicKind = 'topic' | 'butler' | 'lead';

export interface SnapshotProject {
  progress_summary?: import('./projectProgress').ProgressSummary;
  key: string;
  /** Bridge 分配的固定头像名，与飞书卡片相同；旧数据可能没有。 */
  avatar?: string;
  title: string;
  goal: string;
  status: string;
  status_reason: string;
  lead_topic_key: string | null;
  is_steward?: boolean;
  coordinating_count?: number;
  /** 跟进的专项键。旧快照只有数量；空数组表示委托已解除。 */
  coordinating?: string[];
  /** 幕僚长按据代答留痕（旧快照或普通专项不带） */
  answered_reviews?: AnsweredReview[];
  started_at: number | null;
  topic_keys: string[];
  /** 当前未完成目标检查表条目关联的主线话题 key 列表 */
  checklist_topic_keys?: string[];
  memory: MemoryItem[];
  /** v31：专项记忆的版本（8 位十六进制，增删一条就变；负责人的状态包末尾那行“专项记忆版本”是同一个值） */
  memory_version?: string;
  library: LibraryItem[];
  updated_at: number;
  /** 置顶时间（秒，Covey 推来）：置顶的专项排在最前，且不会被自动放到“更早的专项” */
  pinned_at?: number;
  /** 主线 / 副线赛道（Covey 推来）：工作日白天仅主线主动打扰，副线静默等待 */
  lane?: 'main' | 'side';
  expired?: boolean;
  counts: { topics: number; waiting: number; running: number };
}

export interface SnapshotTopic {
  key: string;
  /** 多台机器共用一个后端：话题所在的机器（主节点不带） */
  node?: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  harness: string;
  model: string;
  /** v7：Covey 给的可读模型名（Opus 5.5） */
  model_name?: string;
  /** 工作区名（用于侧栏按「工作区 + 会话」分组） */
  workspace?: string;
  /** 最新一轮一句话，≤120 字 */
  latest: string;
  latest_role: string;
  /** v3：已有几轮、第一轮开始、上下文、在跑那一轮此刻的样子 */
  round: number;
  started_at: number | null;
  context: ContextUse | null;
  running: RunningNow | null;
  /** v4，可选 */
  gist?: TopicGist;
  progress?: TopicProgress;
  /** 最新一轮的 status 和它的 failure（看板“停住”用） */
  latest_status?: string;
  latest_failure?: TurnFailure;
  /** 最新一轮的 key（“先放着”记的是它） */
  latest_key?: string;
  /** 最新一轮的任务号（v33 recover 要它：看板上的「检查并继续」直接点，不用先进话题） */
  latest_job_id?: string;
  /** v5：状态词表的 key（covey core/look.py STATES：waiting、stopped、stuck、result、running、queued、done、cancelled、idle）。
   * 网页按它上色、取词；旧 Bridge 推的数据没有它，退回看 state */
  tone?: string;
  /** v6：它在 Covey 看板上的哪一组（同 tone 的 key；空串＝不在看板上：看过 12 小时的结果、点了“不管了”的）。
   * “要你处理”里的停住了和侧栏红点按它算，和看板一致；没开看板的 Bridge 不推它，退回看 tone */
  board?: string;
  /** v13：成员话题什么时候进的专项（秒）。专项报告只算它进来以后结束的轮次，和专项卡的 token 同一个口径；没有就从专项开始算 */
  joined_at?: number;
  /** v20：话题现在的配置（只有 kind=topic、Covey 读得到模型目录时才有）。有它且设置里有 launch 时，输入框下的配置栏能点开换配置。
   * v36 起专项负责人（kind=lead）也带：同一个面板只列 bridge_tools 的模型、不画工作区和运行方式（负责人留在它读的地方） */
  config?: TopicConfig;
  /** v34：Covey 的定时回看（开了到点回来看、有预约才有）：几点（秒）、看什么；v35 起带 set_at（取消时核对）和 running（Covey 正在回看） */
  revisit?: TopicRevisit;
  /** v34：等你在飞书卡上确认的代发草稿（开了代发、有草稿才有）；网页只读，确认和发送都在飞书原卡上 */
  owner_send?: OwnerSendDraft[];
  /** 独立跟踪的子 Agent 卡片列表（不依赖主任务这一轮生命周期） */
  subagents?: SubagentCard[];
  /** v37：话题里在做的子 Agent 有几个（preparing、running、waiting）；没有就不带。主模型在不在跑都算 */
  subagents_live?: number;
  /** v37：话题“在做”只是因为子 Agent 在跑（主模型这一轮已结束、没有排队或在做的任务）。这时 tone 是 running、running 为 null，
   * 主人新发的话 Bridge 排进待发队列，等子 Agent 交回、主模型接手那一轮结束后再发；`queue_steer`（立即发送）不等 */
  subagents_only?: boolean;
  /** 话题内多模型讨论记录列表 */
  councils?: CouncilView[];
  /** 话题内可编辑的待发消息队列（Codex 风格：当前轮执行期间暂存，执行前可改/可删/可改为插入本轮） */
  queued_inputs?: QueuedInputView[];
  /** 是否已被归档（v60 起由 Covey 在 <state>/web/archived.json 持久化并支持新轮次自动恢复，兼容网页本地记录） */
  archived?: boolean;
  /** v60：归档时刻（秒） */
  archived_at?: number;
  /** v59：主人置顶的时刻（秒，Covey core/topic_pins.py）；只有普通话题（kind=topic）有，侧栏置顶区按它从早到晚排 */
  pinned_at?: number;
  /** v47 会话体检：管家（kind=butler）和负责人（kind=lead）的会话离压缩或新开还有多远；跑过一轮才有（covey app/web_session.py） */
  session?: SessionHealth;
}

/** v59：outbox kind=topic_pin 的 payload（只认主人、只对普通话题）；at 只在点「取消置顶」5 秒内「撤销」时带：放回原来的位置 */
export interface TopicPinPayload {
  pinned: boolean;
  at?: number;
}

/** v47：下一轮对会话做什么。what 是 compact（压缩）、rebuild（新开会话）或 none；when 是 now（正在压）、idle（空闲时后台压）、
 * before_turn（下一轮开头）、after_turn（这一轮还在做，结束时再定）或空串。code 见 docs/web.md「会话体检」 */
export interface SessionNext {
  code: string;
  what: 'compact' | 'rebuild' | 'none';
  when: 'now' | 'idle' | 'before_turn' | 'after_turn' | '';
  /** code=model：换前、换后的模型名 */
  before?: string;
  after?: string;
}

/** v47 会话体检。mode=compact（管家：上下文到 threshold 后压缩，0 是不压）、rebuild（负责人：上一轮超过 threshold 就新开会话） */
export interface SessionHealth {
  mode: 'compact' | 'rebuild';
  threshold: number;
  /** 这个会话跑了几轮、第一轮开始的时刻（秒） */
  turns: number;
  started_at: number | null;
  /** 为什么新开：tokens、idle、model、binding、prev_failed；空串是第一个会话或看不出来 */
  started_why: string;
  /** 这个会话压过几次（轮内、轮前、两轮之间），上一次在什么时候（秒） */
  compactions: number;
  compacted_at: number | null;
  /** 上一轮结束时的上下文（token）和结束时刻（秒）；在跑时 ended_at 为 null */
  tokens: number | null;
  ended_at: number | null;
  /** 负责人：空闲这么多秒，下一轮就新开 */
  idle_reset?: number;
  next: SessionNext;
}

export interface QueuedInputView {
  id: string;
  text: string;
  created_at: number;
  updated_at: number;
}

export type CouncilAngle = 'balanced' | 'critique' | 'architecture';
export type CouncilPreset = 'quick' | 'debate' | 'deep';
export type CouncilDecidePolicy = 'always' | 'on_consensus' | 'never';

export interface CouncilParticipant {
  key: string;
  harness: string;
  harness_title: string;
  model: string;
  label: string;
}

export interface CouncilEntry {
  round: number;
  key: string;
  harness: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped';
  started_at: number | null;
  ended_at: number | null;
  seconds: number | null;
  body: string;
  error: string;
}

export interface CouncilAgenda {
  title: string;
  summary: string;
  focus_points: string[];
}

export interface CouncilModerator {
  key?: string;
  label: string;
  harness: string;
  custom?: boolean;
}

export interface CouncilMessage {
  id: string;
  seq: number;
  role: 'moderator' | 'guest' | 'owner' | string;
  speaker_key: string;
  speaker_label: string;
  harness: string;
  stage: string;
  round: number;
  reply_to: string;
  target_keys: string[];
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | string;
  body: string;
  error: string;
  created_at: number | null;
  ended_at: number | null;
  seconds: number | null;
}

export interface CouncilView {
  id: string;
  message_id: string;
  prompt: string;
  mode?: 'classic' | 'chatroom';
  preset?: CouncilPreset;
  decide_policy?: CouncilDecidePolicy;
  auto_decide?: boolean;
  rounds: number;
  angle: CouncilAngle | string;
  status: 'running' | 'awaiting_owner' | 'synthesizing' | 'done' | 'stopped' | 'failed';
  stage: 'framing' | 'opening' | 'debate' | 'tiebreaker' | 'interject_reply' | 'awaiting_owner' | 'briefing' | 'round_1' | 'round_2' | 'synthesizing' | 'done' | 'stopped' | 'failed' | string;
  current_round: number;
  created_at: number | null;
  updated_at: number | null;
  ended_at: number | null;
  synth_job_id: string;
  brief?: string;
  error: string;
  moderator?: CouncilModerator;
  agenda?: CouncilAgenda | null;
  messages?: CouncilMessage[];
  participants: CouncilParticipant[];
  entries: CouncilEntry[];
}

export interface CouncilPayload {
  text: string;
  models: string[];
  moderator_model?: string;
  rounds?: 1 | 2;
  angle?: CouncilAngle;
  mode?: 'classic' | 'chatroom';
  preset?: CouncilPreset;
  decide_policy?: CouncilDecidePolicy;
  auto_decide?: boolean;
}

export interface CouncilSayPayload {
  council_id: string;
  text: string;
  target_keys?: string[];
}

export interface CouncilDecidePayload {
  council_id: string;
  text?: string;
}

export interface CouncilStopPayload {
  council_id: string;
}

export interface ArchiveTopicRequest {
  archived: boolean;
  why?: string;
}

export interface ArchiveTopicResponse {
  ok: boolean;
  key: string;
  archived: boolean;
}

export interface RenameTopicRequest {
  title: string;
}

export interface RenameTopicResponse {
  ok: boolean;
  key: string;
  title: string;
}

export interface FilePreviewDirEntry {
  name: string;
  is_dir: boolean;
  size: number;
}

export interface FilePreviewData {
  kind: 'text' | 'image' | 'html' | 'binary' | 'dir';
  path: string;
  name: string;
  ext: string;
  size: number;
  total_lines?: number;
  truncated?: boolean;
  content?: string;
  encoding?: 'gzip+base64';
  content_b64?: string;
  mime?: string;
  data_url?: string;
  compressed?: boolean;
  original_size?: number;
  width?: number;
  height?: number;
  source_node?: string;
  source_path?: string;
  render_blocked_reason?: string;
  entries?: FilePreviewDirEntry[];
}

export interface SubagentStep {
  name: string;
  detail: string;
  at: number;
  status: 'running' | 'done' | 'failed';
}

export interface SubagentTokens {
  input: number;
  output: number;
  cache_read: number;
  total: number;
}

export interface SubagentCard {
  thread_id: string;
  parent_thread_id: string;
  parent_agent_id: string;
  name: string;
  agent_path: string;
  role: string;
  depth: number;
  model: string;
  model_name: string;
  task: string;
  rollout_path: string;
  status: 'preparing' | 'running' | 'waiting' | 'completed' | 'failed' | 'interrupted';
  started_at: number;
  last_activity_at: number;
  ended_at: number;
  tokens: SubagentTokens;
  recent_steps: SubagentStep[];
  step_count: number;
  conclusion: string;
  artifacts: string[];
  /** v37：停住的原因，只在 failed 时带：timeout、rate_limited、quota_exhausted、server_fault、authentication_error、region_blocked、
   * error（其他运行异常）。和 covey/app/model_council.py 的 `_ERROR_ZH` 同一套错误码；旧记录没有 */
  end_reason?: string;
  /** v37：这个子 Agent 的时限（秒，@模型 邀请的才有） */
  time_limit?: number;
}

export interface SubagentToolCall {
  id: string;
  name: string;
  detail: string;
  status: 'running' | 'done' | 'failed';
  at: number;
  output: string;
  error: boolean;
}

export interface SubagentTurnView {
  key: string;
  seq: number;
  role: string;
  status: string;
  body: string;
  started_at: number | null;
  ended_at: number | null;
  thinking: string[];
  tool_calls: SubagentToolCall[];
}

export interface SubagentDetailResponse {
  card: SubagentCard;
  parent: {
    key: string;
    number: number | null;
    title: string;
    workspace: string;
    node?: string;
  } | null;
  turns: SubagentTurnView[];
  synced_at: string | null;
}

export interface RunningNow {
  step_label: string;
  step_kind: string;
  /** 检查点里正在做的那一步（plan 里 state=doing 的标题），没有就空 */
  plan_doing?: string;
  plan_done: number;
  plan_total: number;
  started_at: number | null;
  /** 当前运行轮次任务号，供前端与 TurnView.job_id 对齐，防止跨轮串状态 */
  job_id?: string | null;
  /** 当前运行轮次收到首个模型输出的时刻（秒） */
  first_output?: number | null;
  /** 当前运行轮次最近一次真实活动时刻（秒） */
  last_activity_at?: number | null;
  /** 当前运行轮次是否已有真实执行步骤（即使此刻无 status=running 步骤） */
  has_steps?: boolean;
  /** 当前运行轮次是否已有模型输出（首包、步骤、进展、正文或用量） */
  has_output?: boolean;
}

export interface SnapshotResponse {
  synced_at: string | null;
  steward_name?: string;
  /** 多节点快照合并后保留的主节点自身同步时间（不借用副节点心跳） */
  local_synced_at?: string | null;
  butler_key: string | null;
  projects: SnapshotProject[];
  topics: SnapshotTopic[];
  questions: QuestionView[];
  /** v34：Covey 算好的要你处理（settings 类条目 asks，和话题同一步推来）；旧 Covey 没有，网页自己数 */
  asks?: SettingsAsks;
}

export interface TurnsResponse {
  topic: SnapshotTopic & { workspace: string; project_title: string | null };
  turns: TurnView[];
  question: QuestionView | null;
  outbox: OutboxView[];
  /** v31：这个话题当汇总方或协助方的协作（没有就不带）。增量取时只带还开着的和两小时内动过的，页面按 key 合并 */
  collabs?: CollabView[];
  /** v31：话题自己的记忆（Covey 推在话题条目的 memory 里；没有就不带） */
  memory?: MemoryItem[];
  /** 下次增量取数带回来的 since：这之后改过的轮次也一起回来（排在在跑那一轮前面、后来补上图的那一行）。旧服务端不带 */
  cursor?: string;
  /** v63：本次增量/live_only 查询是否命中条数上限被截断（用于前端 roomFloor 准确判定响应完整性） */
  truncated?: boolean;
  /** v63：当前话题在库中最新 max(seq)，用于在 seq 整体前移删除尾部旧行后准确裁剪前端缓存 */
  max_seq?: number;
}

/** 大厅：管家、各负责人的对话和发到私聊的话题结论排在一条时间线上（按 room_at 排）；cursor 是增量取数的起点 */
export interface RoomResponse {
  butler_key: string | null;
  turns: TurnView[];
  /** 大厅发出的话（管家、负责人和引用转给话题的），最近的在前 */
  outbox: OutboxView[];
  cursor: string | null;
  /** v31：最近的协作（按 cursor 增量，同 turns），页面按 key 合并 */
  collabs?: CollabView[];
  /** K3（T1082）：不带 after 时才有；大厅更早处还有没有轮次 */
  has_more?: boolean;
  /** 可选（保持 v63 契约兼容）：增量（after）查询命中某路行数上限被截断；前端据以补拉最近一页对齐防缺段 */
  truncated?: boolean;
  /** v63：本批次涉及话题在库中最新 max(seq)，用于在 seq 整体前移删除尾部旧行后清理已删轮次 */
  topic_max_seq?: Record<string, number>;
}

export type SearchHitSource = 'topic' | 'artifact' | 'gist' | 'message';

export interface SearchHit {
  topic_key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  /** 标题或要点命中时为 null */
  seq: number | null;
  role: string | null;
  /** v7：主人那一轮是谁说的 */
  by?: string | null;
  snippet: string;
  at: number;
  /** T165：命中来源（topic 标题/编号、artifact 产物、gist 话题要点、message 对话正文） */
  source?: SearchHitSource;
  /** T165：产物命中时的文件名、路径与链接 */
  artifact_name?: string;
  artifact_path?: string;
  artifact_link?: string;
}

/** 主节点 OpenAPI 只读查询副节点（GET /openapi/sync/nodes 与 /openapi/sync/peers/*） */
export interface OpenPeerNode {
  node: string;
  label: string;
  at: string;
}

export interface OpenPeerNodesResponse {
  nodes: OpenPeerNode[];
}

export interface OpenPeerTopicsResponse {
  node: string;
  synced_at: string | null;
  total: number;
  truncated: boolean;
  topics: SnapshotTopic[];
  questions: QuestionView[];
}

export interface OpenPeerTurnsResponse extends TurnsResponse {
  node: string;
  synced_at: string | null;
  total_turns: number;
  turns_truncated: boolean;
}

export interface OpenPeerSearchResponse {
  node: string;
  synced_at: string | null;
  q: string;
  hits: SearchHit[];
}

export interface SemanticSearchHit {
  topic_key: string;
  number: number | null;
  title: string;
  workspace?: string;
  project_key?: string | null;
  /** 能定位到具体轮次时给 seq，否则 null */
  seq: number | null;
  /** 小模型给出的一句中文命中理由 */
  reason: string;
  /** 该话题近期或命中的产物名（最多 3 个） */
  artifacts?: string[];
  at: number;
}

export interface SemanticSearchResponse {
  query: string;
  hits: SemanticSearchHit[];
  scanned: number;
  degraded?: string;
}

/* ---- v3：统计与报告 ---- */
export interface ActivityItem {
  at: number;
  kind: 'done' | 'asked' | 'answered' | 'failed';
  topic_key: string;
  number: number | null;
  title: string;
  text: string;
}
export interface StatsResponse {
  today_tokens: number;
  today_work_seconds: number;
  avg_wait_seconds: number | null;
  today_done: number;
  /** 现在还开着的问题数，和其中等得最久的（秒） */
  open_wait_count: number;
  longest_open_wait_seconds: number | null;
  token_series: number[];
  work_series: number[];
  wait_series: number[];
  activity: ActivityItem[];
  /** 近 24 小时按话题合并的动态（“T518 · 做完 5 轮 · 问过 2 次”），新近的在前 */
  feed?: FeedItem[];
  /** 近 7 天（按北京时间的自然日，今天在最后）：每天的 token、合计、做完的轮数；旧服务端没有 */
  week_series?: number[];
  week_tokens?: number;
  week_turns?: number;
  /** 近 7 天输入里缓存命中的比例（%），没有输入时 null */
  week_cache_pct?: number | null;
  /** v15：本周用量来自 Covey 的 usage 快照时带上：话题数、各 Harness */
  week_topics?: number;
  week_harnesses?: { title: string; tasks: number; tokens: number }[];
}
/** v26：用量按天，和飞书「用量」卡同一个算法（按任务开始的那天算，含子任务；token 含缓存命中），按 Covey 那台机器的本地自然日切开 */
export interface UsageFigures {
  tasks: number;
  /** 这些任务里的话题数（去重） */
  topics: number;
  tokens: number;
  input: number;
  /** 缓存命中，算在 input 里 */
  cache: number;
  output: number;
  /** 没有 token 记录的任务（如还没收到回复就停了），算进 tasks，不在 token 里 */
  untracked: number;
}
export interface UsageSliceCell {
  tasks: number;
  tokens: number;
  cost_usd: number;
}
export interface UsageRate {
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
}
export type UsagePriceSource = 'builtin' | 'custom' | 'unpriced';
export interface UsageBreakdownRow {
  key: string;
  title: string;
  vendor?: string;
  tasks: number;
  tokens: number;
  input: number;
  cache: number;
  cache_write: number;
  output: number;
  untracked: number;
  cost_usd: number;
  unpriced: number;
  stopped: number;
  retried_ok: number;
  timed_tasks: number;
  tps: number | null;
  ttft_s: number | null;
  price_source?: UsagePriceSource;
  rate?: UsageRate | null;
  models?: UsageBreakdownRow[];
}
export interface UsagePricingItem {
  key: string;
  title: string;
  vendor: string;
  tasks: number;
  tokens: number;
  cost_usd: number;
  source: UsagePriceSource;
  rate: UsageRate | null;
  builtin_rate: UsageRate | null;
}
export interface UsageDay extends UsageFigures {
  /** 2026-11-21 */
  date: string;
  cache_write?: number;
  cost_usd?: number;
  unpriced?: number;
  stopped?: number;
  retried_ok?: number;
  by_model?: Record<string, UsageSliceCell>;
  by_provider?: Record<string, UsageSliceCell>;
  by_provider_model?: Record<string, Record<string, UsageSliceCell>>;
  by_harness?: Record<string, UsageSliceCell>;
}
export interface UsageHarness {
  title: string;
  tasks: number;
  tokens: number;
  input: number;
  cache: number;
  untracked: number;
}
/** 一段时间（最近 days 天，含今天）的合计：话题数不是每天相加，所以由 Covey 单算 */
export interface UsageSpan extends UsageFigures {
  days: number;
  since: string;
  harnesses: UsageHarness[];
  cache_write?: number;
  cost_usd?: number;
  unpriced?: number;
  stopped?: number;
  retried_ok?: number;
  timed_tasks?: number;
  tps?: number | null;
  ttft_s?: number | null;
  models?: UsageBreakdownRow[];
  providers?: UsageBreakdownRow[];
  harness_details?: UsageBreakdownRow[];
}
export interface ResourceQuotaField {
  key: string;
  label: string;
  value: string;
  placeholder?: string;
}
export interface ResourceQuotaCatalogItem {
  id: string;
  defaultName: string;
  name: string;
  removed: boolean;
  fields: ResourceQuotaField[];
}
export interface ResourceQuota {
  id: string;
  name: string;
  status: string;
  updatedAt: number | null;
  stale: boolean;
  windows: { id: string; label: string; remainingPct: number | null; resetsAt: string | null }[];
  balances: { label: string; remaining: number }[];
}
export interface UsageResponse {
  resourceQuota?: ResourceQuota[];
  resourceQuotaCatalog?: ResourceQuotaCatalogItem[];
  /** 模型单价配置表（内置参考价 + 本机覆盖价） */
  pricingCatalog?: UsagePricingItem[];
  /** Covey 算这份数的时刻（秒） */
  at: number | null;
  /** 最近 90 天，旧的在前，最后一天是今天（还没过完）；没任务的天也在 */
  days: UsageDay[];
  /** 1（今天）、7、30、90 天各自的合计 */
  spans: UsageSpan[];
  /** 最早一条任务记录的日期，落在这些天里才有；那之前还没有记录，不画成 0 */
  first: string | null;
}
export interface FeedItem {
  topic_key: string;
  number: number | null;
  title: string;
  done: number;
  failed: number;
  asked: number;
  at: number;
}
export interface ReportTurn {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  harness: string;
  seq: number;
  role: string;
  status: string;
  started_at: number | null;
  ended_at: number | null;
  seconds: number;
  usage: TokenUsage | null;
  artifacts: number;
  /** 第一个产物的名字（有产物才有） */
  artifact?: string | null;
  /** Covey 第一次估出来的这一轮总用时（秒）：开始到估的那一刻 + 当时估的剩余；没估过为 null */
  estimate_seconds?: number | null;
  /** 估过用时的轮次：回答的开头（最多 160 字），报告页取第一句说这一轮做了什么 */
  head?: string | null;
}
export interface ReportQuestion {
  topic_key: string;
  number: number | null;
  asked_at: number | null;
  answered_at: number | null;
  /** open 还在等你；held 在负责人手上；answered、cancelled 已经不等了 */
  state: string;
  /** 不再等的时刻（Covey 数据约定 v7）；还在等、或旧推送不知道时为 null */
  closed_at: number | null;
  /** 怎么不等的：owner、feedback、skipped、lead、superseded、stale、switched、rewound、lead_stop、web_stop、cancelled；还在等为空 */
  closed_by: string;
}
export interface ReportResponse {
  project_key: string;
  turns: ReportTurn[];
  questions: ReportQuestion[];
}

/* ---- openapi（Covey 一侧） ---- */
export interface SyncItem {
  type: SyncType;
  key: string;
  rev?: string;
  /** 可选单调同步序号（T379）：多通道并发 upsert 时防止旧帧覆盖新帧；缺省回退现行 rev 比对 */
  sync_seq?: number;
  data: Record<string, unknown>;
}
export interface SyncDeleted {
  type: SyncType;
  key: string;
}
/** v19：Covey 传一张图的一份（POST /openapi/sync/image）；data 是 base64，解出来不超过 760 KB */
export interface ImageUploadRequest {
  id: string;
  v: 'thumb' | 'full';
  mime: string;
  w?: number;
  h?: number;
  /** 秒：消息之后 90 天，过了就删 */
  expires_at: number;
  data: string;
}
/** v19：POST /openapi/sync/images/have，哪些图两份都有了 */
export interface ImageHaveRequest {
  ids: string[];
}
export interface ImageHaveResponse {
  have: string[];
}

export interface SyncUpsertRequest {
  items?: SyncItem[];
  deleted?: SyncDeleted[];
}
export interface SyncUpsertResponse {
  ok: boolean;
  upserted: number;
  skipped: number;
  deleted: number;
}
export interface InboxItem {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}
export interface InboxResponse {
  items: InboxItem[];
  /** T379：服务端确实经过长轮询等待后返回，避免 Bridge 在短 wait_ms 下误判空轮询退避 */
  waited?: boolean;
}
export interface AckResult {
  seq?: number;
  op_id: string;
  state: 'done' | 'failed';
  message?: string;
}
export interface SyncAckRequest {
  results: AckResult[];
}
export interface SyncAckResponse {
  ok: boolean;
  updated: number;
}

/* ---- v7：设置页（Covey 推一条 type=settings, key=settings；页面用 outbox kind=settings 改） ---- */
export type SettingsTone = 'green' | 'orange' | 'red' | 'neutral' | 'blue';
export interface SettingsTab {
  key: string;
  label: string;
}
export interface SettingsOption {
  value: string;
  text: string;
}
export interface SettingsRow {
  key: string;
  kind: string;
  label: string;
  current: string;
  text: string;
  options: SettingsOption[];
  editable: boolean;
  /** v15：要先确认的选项（管家的“私聊顶层的消息”改成 topics） */
  confirm?: { topics?: string };
}
export interface SettingsError {
  error: string;
}
/** 配置（v22，T619）：飞书设置卡的「配置」一页，分段：新话题、管家（部署允许管家时）、独立复核（开了 COVEY_REVIEW 时）、
 * 专项负责人（v36，开了 COVEY_PROJECTS 时）、更多。网页上各段都展开 */
export interface SettingsConfigSection {
  title: string;
  rows: SettingsRow[];
  note?: string;
}
export interface SettingsConfigTopic extends SettingsConfigSection {
  /** 直接开工下线后新版 Covey 不再推（start 行、trusted、start_note）；旧数据有就照旧显示 */
  start_note?: string;
  trusted?: { key: string; text: string }[] | null;
}
export interface SettingsConfigMain extends SettingsConfigSection {
  on: boolean;
}
export interface SettingsConfigCouncilOption {
  value: string;
  label: string;
}
export interface SettingsConfigCouncil {
  title: string;
  note?: string;
  preset: '' | CouncilPreset;
  mode: '' | 'chatroom' | 'classic';
  models: string[];
  max_models?: number;
  /** 单轮发言超时（秒）；0 或省略表示沿用内置默认（180s），配置范围 60–600 */
  timeout?: number;
  default_timeout?: number;
  min_timeout?: number;
  max_timeout?: number;
  timeout_presets?: number[];
  presets?: SettingsConfigCouncilOption[];
  modes?: SettingsConfigCouncilOption[];
}
export interface SettingsLaneQuiet {
  enabled: boolean;
  start: string;
  end: string;
  days: number[];
  tz: string;
  feishu_response_only?: boolean;
  summary: string;
}
export interface StewardStyle {
  value: string;
  text: string;
  hint: string;
}
export interface SettingsConfigPage {
  summary: string;
  topic: SettingsConfigTopic;
  main?: SettingsConfigMain;
  review?: SettingsConfigSection;
  /** v36：专项负责人（开了 COVEY_PROJECTS 才有）：新建的专项，负责人用这里选的 Harness、模型、思考预算；行的 key 是 l_harness、l_provider、l_model、l_effort，
   * 改行同独立复核（settings 的 row）。已有专项的负责人在它自己的配置栏换（话题条目 kind=lead 的 config） */
  lead?: SettingsConfigSection;
  /** 新建幕僚长的独立配置。旧版 Bridge 不推送。 */
  steward?: SettingsConfigSection & {
    name?: string;
    persona?: string;
    traits?: string;
    styles?: StewardStyle[];
  };
  /** 多模型讨论室默认配置（main-thread.json council）：默认讨论形式、模式与默认加入模型列表 */
  council?: SettingsConfigCouncil;
  /** 主副线静默免打扰配置（开了 COVEY_SIDE_QUIET 才有）：静默开关、开始/结束时间、生效星期与时区 */
  lane_quiet?: SettingsLaneQuiet;
  /** 外部脚本、环境变量或 settings.json 固定/钉死 Claude Code 模型版本时的只读提醒与解除步骤 */
  model_overrides?: SettingsModelOverrides;
  more: SettingsRow[];
  more_note: string;
  locked: string;
}
export interface SettingsModelOverrideItem {
  harness: string;
  tier: string;
  var: string;
  source: 'bridge_env' | 'manager_env' | 'shell_env' | 'claude_settings' | 'wrapper' | string;
  source_label: string;
  path?: string;
  pinned: string;
  pinned_display: string;
  native: string;
  native_display: string;
  stale: boolean;
  summary: string;
}
export interface SettingsModelOverrides {
  status: 'stale' | 'pinned';
  headline: string;
  detail: string;
  items: SettingsModelOverrideItem[];
  steps: string[];
}
export interface SettingsWorkspaceItem {
  name: string;
  path: string;
  tags: { text: string; tone: SettingsTone }[];
  used: number | null;
  note?: string;
  /** v15：默认那条不能移除 */
  removable?: boolean;
}
export interface SettingsWorkspacePage {
  summary: string;
  items: SettingsWorkspaceItem[];
  notes: boolean;
  note: string;
  note_length: number;
  /** v15：目录确认不存在的有几个 */
  missing?: number;
}
export interface SettingsRedactionPage {
  summary: string;
  count: number;
  week: number;
  topics: { number: number; title: string; hits: number; last: number | null }[];
  switches: { name: string; label: string; hint: string; on: boolean; editable: boolean }[];
  /** v14（T567）：词表原词，按词表顺序（旧的在前）；不带替身词。旧 Covey 不推 */
  terms: string[];
  ignore_case: boolean;
  max_terms: number;
  max_length: number;
  /** v15：最近几轮的记录（只读） */
  records?: { time: number; number: number | null; model: string; requests: number; replaced: number }[];
}
export interface SettingsGroupItem {
  key: string;
  name: string;
  space: string;
  state: { text: string; tone: SettingsTone } | null;
  free: string;
  switch: 'off' | 'on' | '';
  /** v15：免@ 的当前值（没开免@ 是 null）和网页能选的（只有“关闭”“只有你”，或空） */
  free_mode?: '' | 'owner' | 'some' | 'all' | null;
  free_choices?: SettingsOption[];
}
export interface SettingsGroupsPage {
  summary: string;
  items: SettingsGroupItem[];
}
export type SettingsNodeDot = 'ok' | 'tight' | 'down' | 'never';
export interface SettingsNodesPage {
  summary: string;
  items: { alias: string; title: string; line: string; grey: boolean; local: boolean; dot?: SettingsNodeDot }[];
  /** v15：正在经 ssh 添加的和失败的 */
  joins?: { alias: string; state: 'joining' | 'failed' | 'done'; message: string }[];
  can_add?: boolean;
}
export interface SettingsProxyContact {
  key: string;
  name: string;
  kind: string;
  paused: boolean;
  from?: string | null;
}
/** v15：代答页 */
export interface SettingsProxyPage {
  summary: string;
  enabled: boolean;
  group: string;
  login_ok: boolean;
  problems: string[];
  rows: SettingsRow[];
  contacts: SettingsProxyContact[];
}
/* ---- v17：开新话题（settings.launch；页面用 outbox kind=launch 发，payload = LaunchPayload） ---- */
export type ModelHealthState = 'healthy' | 'degraded' | 'cooldown' | 'half_open' | 'unknown';
export interface ModelHealthBadge {
  state: ModelHealthState;
  label: string;
  detail?: string;
  error?: string;
  cooldown_remaining?: number;
  age_seconds?: number | null;
  checked_at?: number | null;
}
export interface LaunchModel {
  key: string;
  harness: string;
  harness_title: string;
  provider: string;
  provider_title: string;
  label: string;
  health?: ModelHealthBadge;
  budgets: SettingsOption[];
  default_budget: string;
  start_budget: string;
  redaction: boolean;
  work_modes: string[];
  /** 卡上对每个工作模式的叫法（Covey v16 后补的字段，旧 Covey 没有） */
  work_mode_texts?: Record<string, string>;
  /** v36：这个模型能当专项负责人（它的 Harness 能接 Bridge 工具，和管家能选的一样）。负责人的换配置只列这些；旧 Covey 没有 */
  bridge_tools?: boolean;
}
export interface LaunchWorkspace {
  name: string;
  device: string;
  /** 仅工具在这台机器执行，模型和话题仍在原节点。 */
  exec_node?: string;
  /** 妙搭根据执行端心跳填写，与整机同步状态无关。 */
  exec_online?: boolean;
  harnesses: string[];
}
export interface LaunchPreselect {
  model: string;
  effort: string;
  work_mode: string;
  redaction: 'on' | 'off';
  workspace: string;
  run_mode: string;
}
export interface SlashCommandItem {
  id: string;
  kind: 'command' | 'skill';
  harness: string;
  name: string;
  label: string;
  description: string;
  insert: string;
}
export interface LaunchData {
  models: LaunchModel[];
  workspaces: LaunchWorkspace[];
  commands?: SlashCommandItem[];
  run_modes: SettingsOption[];
  preselect: LaunchPreselect;
}
export interface LaunchPayload extends LaunchPreselect {
  text: string;
  /** v25：第一轮带的附件（同 say 的 files，传完的） */
  files?: SayFile[];
}

/* ---- v20：话题页换配置（outbox kind=switch，payload = SwitchPayload）、输入框附件 ---- */
/** 自动切备（本地 auto_fallback.py）只读暴露：当前回退态与原模型，供话题顶栏提示条与一键切回使用 */
export interface TopicAutoFallback {
  active: true;
  origin_model: string;
  origin_effort?: string;
  origin_work_mode?: string;
  origin_label: string;
  current_label?: string;
  at?: number;
}
/** 负责人运行中两态切换（next_turn 下一轮生效 / stop_and_switch 停止本轮并切换） */
export type SwitchMode = 'next_turn' | 'stop_and_switch';
export interface TopicPendingSwitch {
  mode: SwitchMode;
  force: boolean;
  model: string;
  effort?: string;
  label: string;
  at: number;
}
/** 话题现在的配置：和开新话题同一套键（model 是 launch.models[].key；键不在目录里时网页要你重选模型） */
export interface TopicConfig extends LaunchPreselect {
  fallback?: TopicAutoFallback;
  pending_switch?: TopicPendingSwitch;
}
/** outbox kind=switch 的 payload：同飞书 🔁 换配置的“确认更换”；负责人运行中可带 mode（next_turn / stop_and_switch） */
export interface SwitchPayload extends LaunchPreselect {
  mode?: SwitchMode;
  force?: boolean;
}

/** v63：outbox kind=stop_and_retry 的 payload（中断当前运行轮并保留原话立即重跑） */
export interface StopAndRetryPayload {
  job_id?: string;
  reason?: string;
  resend_prompt?: boolean;
}

/** v63：outbox kind=stop_and_switch 的 payload（中断当前运行轮、切换模型并保留原话重跑） */
export interface StopAndSwitchPayload extends Partial<LaunchPreselect> {
  job_id?: string;
  target_harness?: string;
  target_model?: string;
  resend_prompt?: boolean;
  force?: boolean;
}

/** v63：POST /openapi/sync/turn-live 单条活跃轮次增量帧 */
export interface TurnLiveMetrics {
  elapsed_s?: number;
  ttft_ms?: number | null;
  output_tokens?: number;
  input_tokens?: number;
  cache_read_tokens?: number;
  total_tokens?: number;
  tps?: number;
  speed?: number;
  context_used?: number;
  context_limit?: number;
  context_pct?: number;
}

export interface TurnLiveItem {
  topic_key: string;
  turn_key?: string;
  turn_seq: number;
  job_id?: string | null;
  live_seq: number;
  stage?: LiveStage;
  live_stage?: LiveStage;
  stage_since?: number | null;
  heartbeat_at?: number | null;
  process_alive?: boolean;
  model?: string;
  harness?: string;
  ttft_ms?: number | null;
  retry?: LiveRetryInfo | null;
  failover?: LiveFailoverInfo | null;
  active_step?: LiveActiveStep | null;
  reasoning_preview?: string;
  reasoning_chars?: number;
  redacted?: boolean;
  delta_text_offset?: number;
  delta_text?: string;
  full_text?: string;
  delta_events?: LiveProcessEvent[];
  delta_steps?: StepView[];
  metrics?: TurnLiveMetrics;
  status?: string;
}

export interface TurnLiveRequest {
  node?: string;
  sync_seq?: number;
  items: TurnLiveItem[];
}

export interface TurnLiveResponse {
  ok: true;
  accepted: number;
  capabilities: string[];
}

export interface TurnLiveSseEvent {
  topic_key: string;
  turn_key?: string;
  turn_seq: number;
  job_id?: string | null;
  live_seq: number;
  live_stage?: LiveStageObject;
  heartbeat_at?: number | null;
  process_alive?: boolean;
  ttft_ms?: number | null;
  retry?: LiveRetryInfo | null;
  failover?: LiveFailoverInfo | null;
  reasoning_preview?: string;
  reasoning_chars?: number;
  delta_text_offset?: number;
  delta_text?: string;
  full_text?: string;
  delta_events?: LiveProcessEvent[];
  delta_steps?: StepView[];
  metrics?: TurnLiveMetrics;
  status?: string;
  resync?: boolean;
}

/** say 的 payload 里的一个附件（先经 /api/uploads 传完） */
export interface SayFile {
  id: string;
  name: string;
  mime: string;
  size: number;
}
/** v31：结构化引用，引的是哪个话题的哪一轮、属于哪次协作（大厅自己补的行没有 seq） */
export interface SayQuote {
  topic_key: string;
  seq?: number;
  collab?: string;
}
/** outbox kind=say 的 payload；有附件时 text 可以为空。
 * v31：to 是点到的参与者（管家、负责人、话题的 key，按点的顺序；网页不从正文里的 @ 或 T 号猜）；integrator 是主人选的汇总方
 * （to 里的一位或当前话题，只在和 route 的默认不同时带）；quote 是结构化引用。交给谁、谁汇总由 Covey 按 core/collab.py 的 route 定 */
export interface SayPayload {
  text: string;
  files?: SayFile[];
  /** true 时加入队列等本轮结束后执行，不插入正在跑的任务 */
  queue?: boolean;
  /** 大厅发的（不是话题页） */
  room?: boolean;
  to?: string[];
  integrator?: string;
  quote?: SayQuote;
  /** 话题页通过 @ 邀请作为完整子 Agent 工作的模型目录 key 列表 */
  models?: string[];
}
/** outbox kind=answer 的 payload（UI-B1：支持随回答或纯附图提交 files，复用现有 uploads 表，零 SQL 迁移） */
export interface AnswerPayload {
  token: string;
  answers?: Record<string, string | string[] | { skip: true }>;
  note?: string;
  files?: SayFile[];
  skip?: boolean;
  aside?: boolean;
  restore?: boolean;
}
/** outbox kind=stop 的 payload（v31）：带 collab 时只停这次协作排队和在跑的咨询轮；room 表示专项页负责人对话；target_job_id 绑定点击时在跑任务号 */
export interface StopPayload {
  collab?: string;
  room?: boolean;
  target_job_id?: string;
}
/** memory_fix 的 what：scope 改适用范围或条件（带 applies）、once 只限当次、confirm 确认长期（只认主人） */
export const MEMORY_FIXES = ['scope', 'once', 'confirm'] as const;
export type MemoryFix = (typeof MEMORY_FIXES)[number];
/** outbox kind=memory_fix 的 payload（v31）：专项记忆带 project_key，话题记忆带 topic_key（和发件行上的一致） */
export interface MemoryFixPayload {
  project_key?: string;
  topic_key?: string;
  entry_id: string;
  what: MemoryFix;
  applies?: string;
}
/** GET /api/locate?message_id=|question=：记忆的“查看原文”找那条消息或那道题在哪个话题的哪一轮；seq 不知道是 null */
export interface LocateResponse {
  topic_key: string;
  kind: TopicKind;
  project_key: string | null;
  seq: number | null;
  turn_key: string | null;
}
/** 附件：单个文件上限、每段原始字节上限、一句话最多几个 */
export const UPLOAD_MAX_BYTES = 20 * 1024 * 1024;
export const UPLOAD_PART_BYTES = 512 * 1024;
export const UPLOAD_MAX_FILES = 9;
/** POST /api/uploads */
export interface UploadStartRequest {
  name: string;
  mime: string;
  size: number;
}
export interface UploadStartResponse {
  id: string;
  parts: number;
}
/** POST /api/uploads/:id/parts：n 从 0 起，data 是 base64 */
export interface UploadPartRequest {
  n: number;
  data: string;
}
/** POST /api/uploads/:id/done */
export type UploadDoneResponse = SayFile;
/** GET /openapi/sync/upload?id= */
export interface OpenUploadInfo extends SayFile {
  parts: number;
  done: boolean;
}
/** GET /openapi/sync/upload/part?id=&n= */
export interface OpenUploadPart {
  n: number;
  data: string;
}
export const LAUNCH_RUN_MODES = ['direct', 'worktree'] as const;

export interface SettingsWorkerHealth {
  name: string;
  state: 'ok' | 'retrying';
  consecutive_failures: number;
  total_failures: number;
  backoff_seconds: number;
  last_error: string;
  last_failed_at?: number | null;
  last_started_at?: number | null;
}

export interface SettingsProjectMemoryWaterlineItem {
  project_id: string;
  name: string;
  state: string;
  active_entries: number;
  limit: number;
  bytes: number;
  updated_at: number;
  idle_days: number;
}

export interface SettingsProjectMemoryArchiveItem {
  project_id: string;
  name: string;
  state: string;
  reason: 'done' | 'long_paused' | string;
  active_entries: number;
  bytes: number;
  updated_at: number;
  idle_days: number;
}

export interface SettingsProjectMemoryHealth {
  thresholds?: {
    active_entries?: number;
    paused_days?: number;
  };
  scanned: number;
  over_waterline_count: number;
  needs_archive_count: number;
  flagged_count: number;
  over_waterline: SettingsProjectMemoryWaterlineItem[];
  needs_archive: SettingsProjectMemoryArchiveItem[];
}

export interface SettingsAutoFallback {
  enabled: boolean;
  retries: number;
  harness: string;
  model: string;
  effort: string;
  target_label: string;
  /** M901：支持网页直接修改并写入 main-thread.json（高于环境变量默认） */
  editable?: boolean;
  source?: 'settings' | 'env';
}

export interface TerminalWorkspaceOption {
  name: string;
  path: string;
}

export interface TerminalCapability {
  enabled: boolean;
  ws_url: string;
  default_cwd: string;
  workspaces?: TerminalWorkspaceOption[];
  idle_minutes?: number;
  detach_minutes?: number;
  max_sessions?: number;
}

export interface TerminalTicketResult {
  ws_url: string;
  ticket: string;
  expires_at: number;
  cwd: string;
  attach_id?: string;
  idle_minutes?: number;
  detach_minutes?: number;
}

export interface SettingsCapabilities {
  terminal?: TerminalCapability;
}

export interface SettingsData {
  launch?: LaunchData;
  /** v34：要你处理的权威计数 */
  asks?: SettingsAsks;
  tabs: SettingsTab[];
  feishu: string;
  /** v34：这个 Covey 认的网页操作；有 project_finish、project_stop、memory_undo 才画收尾、停止和记忆的「不对」，有 revisit_cancel（v35）才画定时回看的「取消」，有 project_join（v38）才能把话题拖进专项、手机上才有「移到专项」 */
  ops?: string[];
  /** 按节点显式开启的可选能力（未配置时缺失） */
  capabilities?: SettingsCapabilities;
  /** 本地 auto_fallback.py 当前只读配置态（供设置页只读展示） */
  auto_fallback?: SettingsAutoFallback;
  /** 后台 worker 连续出错退避中的只读诊断态（仅存在异常时携带） */
  worker_health?: SettingsWorkerHealth[];
  /** B5：专项记忆水位只读诊断（仅扫描到至少 1 个非取消专项时携带） */
  project_memory_health?: SettingsProjectMemoryHealth;
  config?: SettingsConfigPage | SettingsError;
  workspace?: SettingsWorkspacePage | SettingsError;
  redaction?: SettingsRedactionPage | SettingsError;
  groups?: SettingsGroupsPage | SettingsError;
  nodes?: SettingsNodesPage | SettingsError;
  proxy?: SettingsProxyPage | SettingsError;
}
/** GET /api/settings：sync_state 里 name='settings' 的那一行；没收到过是 null */
export interface SettingsResponse {
  rev: string;
  data: SettingsData;
  at: string;
}
/** outbox kind=settings 的 payload（v7；terms 是 v14：{add: string[], remove: string[]}） */
export const SETTINGS_WHATS = [
  'row', 'untrust', 'note', 'redaction', 'terms', 'group', 'steward_profile',
  'free', 'workspace_add', 'workspace_remove', 'workspace_prune', 'node_add', 'node_remove', 'refresh', 'proxy', 'probe_model', 'model_pricing', 'council', 'lane_quiet', 'auto_fallback',
] as const;
export type SettingsWhat = (typeof SETTINGS_WHATS)[number];
/** v15：proxy 的 op */
export const PROXY_OPS = ['enable', 'disable', 'row', 'pause', 'resume', 'remove'] as const;
/** 同步条目 type=settings 的 key；settings 是设置快照，usage 是本周用量（v15），tidy 是整理专项的建议（v16） */
export const SETTINGS_KEYS = ['settings', 'usage', 'tidy', 'asks', 'resource_quota'] as const;
export const isSettingsKey = (v: string): boolean => (SETTINGS_KEYS as readonly string[]).includes(v);

/** v16：整理专项的建议。kind 对应的标签词、按钮字由 Covey 给（tag、verb），headline、from 也是 Covey 拼好的 */
export const TIDY_KINDS = ['split', 'create', 'leave', 'join', 'merge', 'rename', 'fold'] as const;
export type TidyKind = (typeof TIDY_KINDS)[number];
/** open 待定；done 照办了；declined 不用；failed 没做成；expired 已过时；never 以后别提议 */
export const TIDY_STATES = ['open', 'done', 'declined', 'failed', 'expired', 'never'] as const;
export type TidyState = (typeof TIDY_STATES)[number];
export interface TidyTopic {
  /** 话题 key（64 位十六进制） */
  key: string;
  /** “T566” */
  label: string;
  title: string;
}
export interface TidyProposal {
  id: string;
  /** 哪一次整理 */
  run: string;
  kind: TidyKind;
  tag: string;
  verb: string;
  headline: string;
  from: string;
  why: string;
  goal: string;
  topics: TidyTopic[];
  state: TidyState;
  /** 非 open 时的一行灰字 */
  note: string;
  /** v28：照办了以后「去专项」打开哪个专项（新建、拆出是新的那个，合并是留下的那个，其余是动到的那个）；没有、或专项没了是空串；旧版 Covey 不带 */
  project?: string;
  at: number;
}
export interface TidyData {
  proposals: TidyProposal[];
  /** 正在整理时有 */
  running: { done: number; total: number } | null;
  updated_at: number;
}
/** GET /api/tidy：sync_state 里 name='tidy' 的 data；没收到过是 null */
export type TidyResponse = TidyData | null;
/** outbox kind=tidy_decide 的 payload：不带 topic_key */
export interface TidyDecidePayload {
  proposal: string;
  choice: 'ok' | 'decline';
}

/* ---- v34：到点回来看、代发草稿、完成标准与改动、要你处理的权威计数 ---- */
export interface TopicRevisitProgress {
  done: number;
  total: number;
  label?: string;
}
export interface TopicRevisit {
  /** 约好的时刻（秒） */
  at: number;
  /** 到点要看什么（一句话） */
  what: string;
  /** v35：这条预约是几点约下的（秒，带小数）；「取消」/「立即看」带上它，Covey 只操作同一条，换了新的不误删。旧 Covey 没有，就不画操作按钮 */
  set_at?: number;
  /** v35：Covey 已经排出回看那一轮、正在回看（这时取消/立即看不了） */
  running?: boolean;
  /** 第几次回看（从 1 开始） */
  round?: number;
  /** 连续自动回看上限（默认 24） */
  max_round?: number;
  /** 本次等待间隔（分钟） */
  minutes?: number;
  /** 可选外部任务真实进度（字符串如 "34/77" 或对象 {done, total, label?}） */
  progress?: string | TopicRevisitProgress;
}
export interface OwnerSendDraft {
  id: string;
  /** 发给谁（名字或群名，给人看的） */
  to: string;
  /** 草稿的状态：waiting 等你确认，sending 在发，failed 没发出去 */
  state: string;
  /** 正文开头（给人认出是哪条，全文只在飞书卡上） */
  preview: string;
  created_at: number | null;
  /** 打开飞书里那张草稿卡的链接（拿得到才有） */
  link?: string;
}
export const CRITERION_STATES = ['满足', '没满足', '没查'] as const;
export interface TurnCriterion {
  item: string;
  state: string;
  evidence?: string;
}
export interface TurnDelivery {
  commit?: string;
  deployed?: string;
  verified?: string;
}
/** v34：Covey 算好的要你处理（core/board_read.py Asks.counts），网页有它就以它为准；v63 兼容可选透传 waiting_keys */
export interface SettingsAsks {
  waiting: number;
  stopped: number;
  stuck: number;
  /** 算的时刻（秒） */
  at?: number;
  /** v63 兼容可选字段（W51 FEAT-028/030）：按后端等你顺序排好的话题键，供侧栏等你区与 Ctrl/⌘+Shift+J 复用 */
  waiting_keys?: string[];
  /** v63 兼容可选字段：waiting_keys 超过 500 条上限被截断时置 true */
  waiting_keys_truncated?: boolean;
}
/** v34：撤销刚记下的一条记忆（同答案卡上的「不对」）；topic_key 是那一轮所在的话题 */
export interface MemoryUndoPayload {
  job_id: string;
  entry_id: string;
}

/** B1：只读运行诊断（app/stuck_check.py diagnostic_view / running_diagnostics，经 outbox kind=stuck_look 回执 JSON 透传） */
export interface StuckLookProcess {
  name: string;
  state: string;
  depth: number;
  busy: boolean;
}
export interface StuckLookStep {
  at: number;
  did: string;
}
export interface StuckLookTopicResult {
  mode: 'topic';
  topic_key?: string;
  job_id: number | string | null;
  status: string;
  ended?: boolean;
  verdict: string;
  lines: string[];
  progress?: TopicProgress;
  quiet_seconds?: number | null;
  runner?: boolean;
  detached?: boolean;
  processes?: StuckLookProcess[];
  process_count?: number;
  log_quiet?: number | null;
  steps?: StuckLookStep[];
  checked_at: number;
}
export interface StuckLookOverviewItem {
  job_id: number | string | null;
  key: string;
  topic_id: string;
  status: string;
  phase: string;
  elapsed_seconds: number;
  quiet_seconds: number | null;
  last_activity_at?: number | null;
  last_activity: string;
  maybe_stuck: boolean;
  command?: TopicCommand | null;
  over_24h: boolean;
  runner_alive: boolean | null;
}
export interface StuckLookOverviewResult {
  mode: 'overview';
  running_count: number;
  maybe_stuck_count: number;
  command_silent_count: number;
  over_24h_count: number;
  stuck_after_seconds: number;
  checked_at: number;
  items: StuckLookOverviewItem[];
}
export type StuckLookResult = StuckLookTopicResult | StuckLookOverviewResult;
