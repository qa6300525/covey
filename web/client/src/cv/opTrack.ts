/* 网页发给 Covey 的操作发出去以后怎么等、等到什么再拉什么（T765 F1）：全是纯函数，网络、定时器、缓存都从 deps 传进来，
 * 所以节奏和状态能在单测里用假时钟走一遍（scripts/op-track.test.mjs）。接真请求和 react-query 的在 sendOp.ts。
 *
 * 一条操作的两段：
 *  1. 等回执：小间隔问 /api/outbox/:opId（250 毫秒起，几次后 500 毫秒，一分钟后 1 秒）；带 wait 的新服务端挂着等、有回执马上回，
 *     旧服务端不认 wait 就马上回，照间隔再问。
 *  2. 回执到了以后拉数据：先把这条操作碰到的话题轮次（大厅取大厅）和快照各取一次，之后约 3 秒内每 500 毫秒只取这个话题的轮次，
 *     直到看到预期的新状态（你的那一轮出现了、问题收起了、话题停了…）。
 * 取数一律“上一次还没回来就跳过”（cancelRefetch: false，在 sendOp.ts 的 pull 里）：CUA 第一版每 300 毫秒取整份快照并取消在途请求，
 * 单次取数一超过 300 毫秒就永远落不了地，反而慢到 11–14 秒。 */
import type { OutboxRequest, OutboxStatus, OutboxView, PendingSwitchInfo, QuestionView, RoomResponse, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnsResponse } from '@shared/api.interface';
import { turnSourceOp } from '@client/src/data/pendingOps';
import { reopenable, resolveProjectStatus } from '@shared/topicView';
import { OP_WAIT_MS } from './opWords';
import { isRunningTurn } from './lib';

/** 带给服务端的 wait（秒）：新服务端最多挂这么久等回执，旧服务端不认、马上回 */
export const SERVER_WAIT_S = 5;

/** 第 i 次问回执之前隔多久：头 4 次 250 毫秒，到约 11 秒是 500 毫秒，之后 1 秒 */
// 第一次马上问（T970：POST 已经回来、发件已在库里，服务端挂着等回执；以前先睡 250 毫秒），之后 250 毫秒起
export const pollGap = (i: number): number => (i === 0 ? 0 : i < 4 ? 250 : i < 20 ? 500 : 1000);

/**
 * 不在乎结果的操作（seen：记为看过）怎么问回执（T1081）：不挂 ?wait=5 长轮询（以前每打开一个没看过的话题就有一条请求挂 5 秒，
 * 自托管 HTTP/1.1 下占着浏览器 6 条连接里的一条），隔一会儿问一次、问几次就停
 */
export const QUIET_WAIT_S = 0;
export const quietGap = (i: number): number => (i === 0 ? 1500 : i < 3 ? 3000 : 10000);
export const QUIET_MS = OP_WAIT_MS;

/** 回执到了以后，取这个话题的轮次最多再取多久、隔多久 */
export const SETTLE_MS = 3000;
const SETTLE_GAP_MS = 500;
/** 没有“预期的新状态”可看的操作，回执后再补取几次（Covey 回执前后推的新数据落库有先后） */
export const SETTLE_BLIND = 2;
/**
 * 回执只说“已转交”、新状态要等后台真做完才推来的操作，回执后跟得久一些（T1130）：stop 的回执是“已转给任务进程停止”，
 * 任务进程停下、记录写成已停止、Covey 推来，实测要回执后 1.5–10 秒；3 秒的窗口常常错过，之后只剩每 1–2 秒的常规取数，
 * 点了停止要再多等一两秒才看到停下。看到预期的新状态就停，不会多取。
 * 普通发话（say）也一样：回执只说 Covey 收下了，你那一轮写进记录、推到网页在挂载盘慢的时候要回执后几秒到几十秒。
 * 本地待发气泡另有 60 秒宽限（pendingOps.ts 的 ECHO_GRACE_MS）不会提前收掉，这里多跟一会儿是让那一轮一推来就接上。
 * 重新打开、停止专项（reopen、project_stop）：新 Covey 回执随带专项条目，取一次就到；旧 Covey 要等下一轮快看重建专项，
 * 以前回执后只补取两次（约 1 秒）就停，只读底条一直挂到常规取数碰上（12-09 17:11 实测约一分钟）。
 */
const SETTLE_LONG: Readonly<Record<string, number>> = {
  stop: 15000,
  answer: 15000,
  say: 15000,
  reopen: 15000,
  project_finish: 15000,
  project_stop: 15000,
  recover: 15000,
  switch: 15000,
  topic_fetch: 20000,
};
/** 这种操作回执后最多跟多久（不处理和撤销不产生新轮次，仍走常规 3 秒窗口） */
export const settleMs = (kind: string, payload?: Record<string, unknown>): number => {
  if (kind === 'answer' && (payload?.aside === true || payload?.restore === true || payload?.hold_auto === true)) return SETTLE_MS;
  if (kind === 'settings' && payload?.kind === 'bridge_worker_backup_restore') return 8000;
  return SETTLE_LONG[kind] ?? SETTLE_MS;
};

/** 要取的数据：一个话题的轮次、大厅、快照、设置、整理建议、主记忆、版本与更新、账号与额度、周期任务、插件索引与详情 */
export type Pull =
  | { t: 'turns'; key: string }
  | { t: 'room' }
  | { t: 'snapshot' }
  | { t: 'settings' }
  | { t: 'tidy' }
  | { t: 'memory' }
  | { t: 'upgrade' }
  | { t: 'quota' }
  | { t: 'schedules' }
  | { t: 'browser' }
  | { t: 'plugins' }
  | { t: 'plugin_detail'; id: string };

/**
 * 记忆回执后只重取两个查询：旧的 ['memory']（v37 设置页）和 ['memory','memory:index']（v43 的小键）。
 * 带 rev 的数据键（['memory', 键名, rev]）不重取：它们 staleTime 为 Infinity，缓存键里的 rev 就是内容的版本；
 * 回执后立刻重取，会把 Bridge 此刻（可能已是新 rev）的内容写进旧 rev 的键里，rev 走 A→B→A 时就读到 B 的内容。
 * 新 rev 由 index 带出来，页面自然去取新键。
 */
export const isMemoryPullKey = (key: readonly unknown[]): boolean =>
  key[0] === 'memory' && (key.length === 1 || (key.length === 2 && key[1] === 'memory:index'));

export const pullId = (p: Pull): string => (
  p.t === 'turns' ? `turns:${p.key}`
  : p.t === 'plugin_detail' ? `plugin_detail:${p.id}`
  : p.t
);

const PLUGIN_NO_PULL_ACTIONS: ReadonlySet<string> = new Set([
  'catalog_fetch',
  'logs_fetch',
  'inbox_fetch',
  'auth_poll',
  'preview',
  'preview_status',
  'preview_cancel',
  'im_chats',
  'im_contacts_search',
  'im_chats_search',
  'im_search',
  'im_open_dm',
  'im_messages',
  'im_threads',
  'im_thread_messages',
  'im_members',
  'im_media',
  'im_avatars',
  'im_merge_forward',
  'im_emojis',
  'im_emoji_catalog',
  'im_link_preview',
  'im_chat_info',
  'im_user_profile',
  'im_chat_resources',
  'im_read_state',
  'workbench_view',
  'im_send',
  'im_reply',
  'im_mark_read',
  'im_forward',
  'im_recall',
  'im_edit',
  'im_set_pin',
  'im_set_mute',
  'workbench_action',
]);

/**
 * 这条操作回执以后要取的：先一次取齐 all，之后每 500 毫秒只取 follow（话题轮次、大厅，或者设置、整理建议、主记忆）。seen 的操作不用取。
 * turnsActive：这个话题的页面开着。没开着（看板上答题、不管了）取话题轮次没有用，改取快照（增量，很小）看卡片有没有消失。
 */
export function pullPlan(body: Pick<OutboxRequest, 'kind' | 'topic_key' | 'payload'>, turnsActive = true): { all: Pull[]; follow: Pull[]; done?: Pull[] } {
  const kind: string = body.kind;
  // seen、topic_pin（v59）、topic_rename（v60）、topic_move / project_rename / project_avatar（v66）、steps_fetch（v70）、share_doc（v71）、artifact_fetch（v88）、stuck_look（W50-B1）：不用再轮询刷新列表
  if (kind === 'seen' || kind === 'topic_pin' || kind === 'topic_rename' || kind === 'topic_move' || kind === 'project_rename' || kind === 'project_avatar' || kind === 'steps_fetch' || kind === 'share_doc' || kind === 'artifact_fetch' || kind === 'stuck_look') return { all: [], follow: [] };
  if (kind === 'note_op') {
    const action: string = typeof body.payload?.action === 'string' ? body.payload.action : '';
    return (
      action === 'fetch'
      || action === 'doc_fetch_view'
      || action === 'doc_comments'
      || action === 'doc_append_excerpt'
    ) ? { all: [], follow: [] } : { all: [{ t: 'snapshot' }], follow: [] };
  }
  const own: Pull[] = [];
  if (body.topic_key) own.push({ t: 'turns', key: body.topic_key });
  if (
    body.payload?.room === true
    || body.payload?.from_activity === true
    || (typeof body.payload?.target_room === 'string' && body.payload.target_room.length > 0)
  ) own.push({ t: 'room' });
  if (kind === 'settings') {
    if (body.payload?.kind === 'bridge_main_backup_restore') {
      return { all: [{ t: 'settings' }, { t: 'snapshot' }], follow: [] };
    }
    if (body.payload?.kind === 'bridge_worker_backup_restore') {
      const targetKey: string = body.topic_key || bodyOf(body.payload, 'option');
      const topicPulls: Pull[] = targetKey ? [{ t: 'turns', key: targetKey }] : [];
      return {
        all: [...topicPulls, { t: 'snapshot' }, { t: 'settings' }],
        follow: [...topicPulls, { t: 'snapshot' }],
      };
    }
    return { all: [{ t: 'settings' }], follow: [] };
  }
  if (kind === 'memory_edit') return { all: [{ t: 'memory' }], follow: [] };
  // v39：Covey 回执之前推好了检查的结果；开始升级后 running 随后推来，再补取一会儿
  if (kind === 'upgrade') return { all: [{ t: 'upgrade' }], follow: [{ t: 'upgrade' }] };
  // v42：Covey 回执之前推了“正在读取”（或“刚查过”）；读完新的快照随后推来，再补取一会儿
  if (kind === 'quota_refresh') return { all: [{ t: 'quota' }], follow: [{ t: 'quota' }] };
  // v48：Covey 回执之前推了改过的周期任务；下一次、最近几次随后可能再推一次，再补取一会儿
  if (kind === 'schedule_save' || kind === 'schedule_remove') return { all: [{ t: 'schedules' }], follow: [{ t: 'schedules' }] };
  if (kind === 'browser_op') {
    const action: string = typeof body.payload?.action === 'string' ? body.payload.action : '';
    return action === 'watch'
      ? { all: [{ t: 'browser' }], follow: [] }
      : { all: [{ t: 'browser' }], follow: [{ t: 'browser' }] };
  }
  // v80：插件只读/预检操作结果直接随回执返回，不拉列表；写操作重拉插件索引与目标插件详情
  if (kind === 'plugin_op') {
    const action: string = typeof body.payload?.action === 'string' ? body.payload.action : '';
    if (PLUGIN_NO_PULL_ACTIONS.has(action)) return { all: [], follow: [] };
    const pluginId: string = typeof body.payload?.plugin_id === 'string' ? body.payload.plugin_id : '';
    const all: Pull[] = pluginId ? [{ t: 'plugins' }, { t: 'plugin_detail', id: pluginId }] : [{ t: 'plugins' }];
    return { all, follow: [{ t: 'plugins' }] };
  }
  if (kind === 'tidy' || kind === 'tidy_decide') return { all: [{ t: 'tidy' }, { t: 'snapshot' }], follow: [{ t: 'tidy' }] };
  if (kind === 'forget') return { all: [{ t: 'snapshot' }], follow: [] };
  if (kind === 'launch') return { all: [{ t: 'snapshot' }], follow: [{ t: 'snapshot' }] };
  // 取回老话题：先反复拉轻量增量快照确认话题已入库，再补拉该话题轮次，避免话题未推回前持续打 404
  if (kind === 'topic_fetch' && body.topic_key) {
    return { all: [{ t: 'snapshot' }], follow: [{ t: 'snapshot' }], done: [{ t: 'turns', key: body.topic_key }] };
  }
  // 专项的状态都在快照里：回执后取快照，没看到新状态就接着取快照（不带话题，own 是空的，以前 follow 为空取一次就停）
  if (kind === 'reopen' || kind === 'project_stop' || kind === 'project_finish') return { all: [{ t: 'snapshot' }], follow: [{ t: 'snapshot' }] };
  // 停下来 / 改选自动推进的问题卡：同步刷新话题轮次、快照与设置页「近期自动推进」账本
  if (kind === 'answer' && (body.payload?.stop_auto === true || body.payload?.override_auto === true)) {
    const all: Pull[] = [...own, { t: 'snapshot' }, { t: 'settings' }];
    const follow: Pull[] = turnsActive && own.length ? [...own, { t: 'settings' }] : [{ t: 'snapshot' }, { t: 'settings' }];
    return { all, follow, done: [{ t: 'snapshot' }, { t: 'settings' }] };
  }
  // stop、提交回答：轮次里看到新状态后再补取一次快照，及时更新页头和侧栏状态
  if (
    turnsActive
    && own.length
    && (kind === 'stop' || (kind === 'answer' && body.payload?.aside !== true && body.payload?.restore !== true && body.payload?.hold_auto !== true))
  ) {
    return { all: [...own, { t: 'snapshot' }], follow: own, done: [{ t: 'snapshot' }] };
  }
  if (kind === 'owner_send_act') return { all: [...own, { t: 'snapshot' }], follow: [...own, { t: 'snapshot' }] };
  return { all: [...own, { t: 'snapshot' }], follow: turnsActive ? own : [...own, { t: 'snapshot' }] };
}

/** 看缓存里“预期的新状态”到了没有：每个视图是这几份数据此刻在缓存里的样子 */
export interface View {
  turns?: TurnsResponse;
  room?: RoomResponse;
  snap?: SnapshotResponse;
}
type Expect = (v: View) => boolean;

const bodyOf = (p: Record<string, unknown> | undefined, k: string): string => (typeof p?.[k] === 'string' ? (p[k] as string).trim() : '');
const isRunning = (t: TurnsResponse): boolean => t.topic.state === '在做' || t.turns.some(isRunningTurn);
/** 快照里还算没停下的话题状态：在做、可能卡住、排队 */
const LIVE_TONES: ReadonlySet<string> = new Set(['running', 'stuck', 'queued']);

/**
 * 这条操作做完以后页面上该有的样子（没有就是 null：回执后只补取几次）。before 是发出时缓存里已有的轮次 key；
 * receipt 是 Covey 的回执原文（开新话题要从里面读 T 号）。
 * say：多了一条你的轮次（正文同你说的，带附件的正文后面有附件块，所以按开头比）；大厅里是 ob-<op_id> 或同样的你的轮次。
 * answer：问题收起（不处理同）；撤销不处理：问题又开着。stop：话题不在跑了。recover：开了新一轮或话题在做。dismiss：不在看板上。launch：快照里有这个 T 号。
 * reopen：快照里这个专项不再是做完、收起、停住。project_stop：不再是在做、等你。
 */
export function expectation(
  body: Pick<OutboxRequest, 'op_id' | 'kind' | 'topic_key' | 'payload'> & Partial<Pick<OutboxRequest, 'project_key'>>,
  before: ReadonlySet<string>,
  receipt = '',
  prevPending?: PendingSwitchInfo,
): Expect | null {
  const p: Record<string, unknown> | undefined = body.payload;
  switch (body.kind) {
    case 'say': {
      const text: string = bodyOf(p, 'text');
      const mine = (turns: ReadonlyArray<{ key: string; role: string; body: string; source_op?: string; message_id?: string }> | undefined): boolean =>
        !!turns?.some((t) => {
          const srcOp: string = turnSourceOp(t);
          if (srcOp) return srcOp === body.op_id;
          return !before.has(t.key) && t.role === 'owner' && (text ? t.body.trim().startsWith(text) : true);
        });
      const queued = (jobs: ReadonlyArray<{ message_id: string }> | undefined): boolean =>
        !!jobs?.some((j) => j.message_id === `web-${body.op_id}`);
      return (v: View): boolean => mine(v.turns?.turns) || mine(v.room?.turns)
        || queued(v.turns?.topic?.queued_jobs)
        || queued(v.snap?.topics.find((x) => x.key === body.topic_key)?.queued_jobs);
    }
    case 'answer': {
      const token: string = bodyOf(p, 'token');
      // 话题页开着看话题里的问题；看板上答的话看快照里还开着的问题（快照只带开着的）
      const open = (v: View): boolean | null =>
        v.turns ? !!v.turns.question && v.turns.question.token === token && v.turns.question.state === 'open'
          : v.snap ? v.snap.questions.some((q) => q.token === token) : null;
      if (p?.restore === true) return (v: View): boolean => open(v) === true;
      if (p?.aside === true) return (v: View): boolean => open(v) === false;
      if (p?.hold_auto === true) {
        return (v: View): boolean => {
          const q = v.turns?.question?.token === token ? v.turns.question : v.snap?.questions.find((x) => x.token === token);
          return !!q && q.auto_advance_holdable !== true;
        };
      }
      if (p?.stop_auto === true) {
        return (v: View): boolean => {
          if (!v.turns) return true;
          const q = v.turns.question;
          if (!q || q.token !== token) return true;
          return q.auto_control?.can_stop !== true;
        };
      }
      if (p?.override_auto === true) {
        return (v: View): boolean => {
          if (!v.turns) return true;
          const q = v.turns.question;
          if (!q) return false;
          if (q.token !== token && q.state === 'open') return true;
          return q.token === token && q.auto_control?.can_override !== true;
        };
      }
      const echoed = (turns: ReadonlyArray<{ key: string; role: string; source_op?: string; message_id?: string }> | undefined): boolean =>
        !!turns?.some((t) => {
          const srcOp: string = turnSourceOp(t);
          if (srcOp) return srcOp === body.op_id;
          return !before.has(t.key) && t.role === 'owner';
        });
      return (v: View): boolean => {
        if (open(v) !== false) return false;
        // 话题页开着时，必须等问题收起且新的用户回答轮次真正推回后再停止刷新；看板上答只看快照里问题收起
        if (v.turns) return echoed(v.turns.turns) || echoed(v.room?.turns);
        return true;
      };
    }
    case 'stop': {
      if (p?.collab) return null;
      const key: string = body.topic_key ?? '';
      const withdrawJob: string = bodyOf(p, 'job_id');
      if (withdrawJob) {
        return (v: View): boolean => {
          if (v.turns) return !(v.turns.topic.queued_jobs ?? []).some((q) => q.job_id === withdrawJob);
          const t = v.snap?.topics.find((x) => x.key === key);
          return !!v.snap && !(t?.queued_jobs ?? []).some((q) => q.job_id === withdrawJob);
        };
      }
      // 话题页开着看它的轮次；没开着（看板、专项页上停的）看快照里这个话题还在不在做、排队。
      // 回执写着停的是哪个任务（“已转给任务进程停止 #4”）：那个任务不在跑了就算停下，后面排着的接着开跑也一样（Neon 评审 #6）。
      // 还要等它等你回答的题收掉（只在等你时点的停止，Neon 评审 #5）
      const job: string = /#(\d+)/u.exec(receipt)?.[1] ?? bodyOf(p, 'target_job_id');
      return (v: View): boolean => {
        if (v.turns) {
          const live = v.turns.turns.filter(isRunningTurn);
          const ended: boolean = job ? !live.some((x) => x.job_id === job) && (live.length > 0 || v.turns.topic.state !== '在做') : !isRunning(v.turns);
          return ended && v.turns.question?.state !== 'open';
        }
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && (!t || !LIVE_TONES.has(t.tone ?? '')) && !v.snap.questions.some((q) => q.topic_key === key);
      };
    }
    case 'queue_edit': {
      const editJob: string = bodyOf(p, 'job_id');
      const nextText: string = bodyOf(p, 'text');
      const key: string = body.topic_key ?? '';
      if (!editJob) return null;
      const matched = (jobs: ReadonlyArray<{ job_id: string; text: string; body_empty?: true }> | undefined): boolean => {
        const hit = (jobs ?? []).find((q) => q.job_id === editJob);
        if (!hit) return true;
        return nextText ? hit.text.trim() === nextText : hit.body_empty === true;
      };
      return (v: View): boolean => {
        if (v.turns) return matched(v.turns.topic.queued_jobs);
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && matched(t?.queued_jobs);
      };
    }
    case 'switch': {
      const model: string = bodyOf(p, 'model');
      if (!model) return null;
      const effort: string = bodyOf(p, 'effort');
      const workMode: string = bodyOf(p, 'work_mode');
      const workspace: string | undefined = typeof p?.workspace === 'string' ? p.workspace.trim() : undefined;
      const runMode: string | undefined = typeof p?.run_mode === 'string' ? p.run_mode.trim() : undefined;
      const device: string | undefined = typeof p?.device === 'string' ? p.device.trim() : undefined;
      const forceFlag: boolean | undefined = typeof p?.force === 'boolean' ? p.force : undefined;
      const receiptLabel: string = /(?:自动)?切换为\s*([^；，。\n]+)/u.exec(receipt)?.[1]?.trim() ?? '';
      const prevLabel: string = prevPending?.label?.trim() ?? '';
      const prevSameForce: boolean = !!prevLabel && forceFlag !== undefined && (prevPending?.force !== false) === forceFlag;
      const key: string = body.topic_key ?? '';
      const matched = (cfg: SnapshotTopic['config'] | undefined): boolean => {
        if (!cfg) return false;
        const switched: boolean = cfg.model === model
          && cfg.effort === effort
          && (cfg.work_mode ?? '') === workMode
          && (workspace === undefined || (cfg.workspace ?? '') === workspace)
          && (runMode === undefined || (cfg.run_mode ?? '') === runMode)
          && (device === undefined || (cfg.device ?? '') === device);
        if (switched) return true;
        if (forceFlag === undefined) return false;
        const cur: PendingSwitchInfo | undefined = cfg.pending_switch;
        const curLabel: string = cur?.label?.trim() ?? '';
        if (!curLabel || (cur?.force !== false) !== forceFlag) return false;
        if (receiptLabel && curLabel !== receiptLabel) return false;
        if (prevSameForce && curLabel === prevLabel && (cur?.at ?? null) === (prevPending?.at ?? null)) return false;
        return true;
      };
      return (v: View): boolean => {
        if (v.turns) return matched(v.turns.topic.config);
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && matched(t?.config);
      };
    }
    case 'recover': {
      const action: string = bodyOf(p, 'action');
      if (action === 'stop_auto_retry') return null;
      const key: string = body.topic_key ?? '';
      return (v: View): boolean => {
        if (v.turns) return v.turns.topic.state === '在做' || v.turns.turns.some((t) => !before.has(t.key));
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && !!t && (LIVE_TONES.has(t.view?.tone ?? t.tone ?? '') || t.state === '在做');
      };
    }
    case 'dismiss':
      return (v: View): boolean => {
        const t = v.snap?.topics.find((x) => x.key === body.topic_key);
        return !!v.snap && (!t || !t.board);
      };
    case 'launch': {
      const num: number = Number(/T(\d+)/u.exec(receipt)?.[1] ?? 0);
      return num ? (v: View): boolean => !!v.snap?.topics.some((t) => t.number === num && t.kind === 'topic') : null;
    }
    case 'topic_fetch': {
      const key: string = body.topic_key ?? '';
      return key ? (v: View): boolean => !!v.snap?.topics.some((t) => t.key === key) : null;
    }
    case 'reopen':
    case 'project_finish':
    case 'project_stop': {
      const key: string = body.project_key ?? '';
      if (!key) return null;
      const moved = body.kind === 'project_stop'
        ? (p: SnapshotProject): boolean => !resolveProjectStatus(p).canStop
        : (p: SnapshotProject): boolean => !reopenable(p);
      return (v: View): boolean => {
        const p = v.snap?.projects.find((x: SnapshotProject) => x.key === key);
        return !!v.snap && (!p || moved(p));
      };
    }
    case 'bg_stop': {
      const bgId: string = bodyOf(p, 'bg_id');
      const key: string = body.topic_key ?? '';
      if (!bgId) return null;
      return (v: View): boolean => {
        if (v.turns) return !(v.turns.topic.bg_commands ?? []).some((c) => c.id === bgId);
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && !(t?.bg_commands ?? []).some((c) => c.id === bgId);
      };
    }
    case 'owner_send_act': {
      const draftId: string = bodyOf(p, 'draft_id');
      const action: string = bodyOf(p, 'action');
      const key: string = body.topic_key ?? '';
      if (!draftId || action === 'ask') return null;
      const draftsOf = (v: View) => {
        const snapTopic = v.snap?.topics.find((x) => x.key === key);
        return snapTopic?.owner_send ?? v.turns?.topic.owner_send ?? [];
      };
      return (v: View): boolean => {
        if (!v.snap && !v.turns) return false;
        const hit = draftsOf(v).find((d) => d.id === draftId);
        if (action === 'drop') return !hit;
        if (action === 'pick') return !hit || hit.state !== 'choose';
        if (action === 'send') return !hit || (hit.state !== 'drafted' && hit.state !== 'unsent' && hit.state !== 'waiting' && hit.state !== 'failed');
        return true;
      };
    }
    case 'settings': {
      if (p?.kind !== 'bridge_worker_backup_restore') return null;
      const key: string = body.topic_key || bodyOf(p, 'option');
      if (!key) return null;
      return (v: View): boolean => {
        if (v.turns && v.turns.topic.key === key) return !v.turns.topic.worker_failover;
        const t = v.snap?.topics.find((x) => x.key === key);
        return !!v.snap && (!t || !t.worker_failover);
      };
    }
    default:
      return null;
  }
}

/* ---------- 乐观更新（T876）：写进发件箱以后、Covey 回执之前，先在快照缓存里改掉这个话题 ---------- */

/**
 * 前端乐观更新（Covey 回执前先在快照缓存里反映结果，失败或超时自动回滚）：
 * - seen（记为看过）：unseen 置 false，result → done
 * - dismiss（不管了）：board 置空串
 * - topic_pin（置顶/取消置顶）：写上或移除 pinned_at
 * - topic_rename（改名）：立即写入新标题
 * - stop（停止）：立即标 progress.stopping = true
 * - answer（答题/暂不处理）：立即更新等待状态（并配合 applyOptimistic 移除快照里的待答问题）
 */
export function optimisticTopic(body: Pick<OutboxRequest, 'kind'> & Partial<Pick<OutboxRequest, 'payload'>>, t: SnapshotTopic, now: number = Date.now() / 1000): SnapshotTopic | null {
  if (body.kind === 'seen') {
    if (!t.unseen && t.tone !== 'result') return null;
    return { ...t, unseen: false, ...(t.tone === 'result' ? { tone: 'done' } : {}) };
  }
  if (body.kind === 'dismiss') {
    if (typeof t.board !== 'string' || t.board === '') return null;
    return { ...t, board: '' };
  }
  if (body.kind === 'topic_rename') {
    // v60 改名：新名字网页自己就知道；恢复成自动的标题时那个标题只有 Covey 知道，等它推回来
    const title: unknown = (body.payload ?? {}).title;
    if (t.kind !== 'topic' || typeof title !== 'string') return null;
    const clean: string = title.split(/\s+/u).filter(Boolean).join(' ');
    if (!clean || (clean === t.title && t.title_custom)) return null;
    return { ...t, title: clean, title_custom: true };
  }
  if (body.kind === 'topic_pin') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (t.kind !== 'topic' || typeof p.pinned !== 'boolean') return null;
    const pinned: boolean = typeof t.pinned_at === 'number';
    if (p.pinned === pinned) return null;
    if (!p.pinned) {
      const rest: SnapshotTopic = { ...t };
      delete rest.pinned_at;
      return rest;
    }
    return { ...t, pinned_at: typeof p.at === 'number' && p.at > 0 ? p.at : now };
  }
  if (body.kind === 'topic_move') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (t.kind !== 'topic' || t.chat) return null;
    const raw: unknown = p.project_key;
    const nextKey: string | null = typeof raw === 'string' && raw ? raw : null;
    if ((t.project_key || null) === nextKey) return null;
    return { ...t, project_key: nextKey };
  }
  if (body.kind === 'stop') {
    if (body.payload?.collab) return null;
    const withdrawJob: string = bodyOf(body.payload, 'job_id');
    if (withdrawJob) {
      if (!t.queued_jobs?.some((q) => q.job_id === withdrawJob)) return null;
      const next = t.queued_jobs.filter((q) => q.job_id !== withdrawJob);
      const out: SnapshotTopic = { ...t };
      if (next.length) out.queued_jobs = next;
      else delete out.queued_jobs;
      return out;
    }
    if (t.progress?.stopping || !LIVE_TONES.has(t.tone ?? '')) return null;
    return { ...t, progress: { ...(t.progress ?? {}), stopping: true } };
  }
  if (body.kind === 'queue_edit') {
    const editJob: string = bodyOf(body.payload, 'job_id');
    if (!editJob || typeof body.payload?.text !== 'string') return null;
    if (!t.queued_jobs?.some((q) => q.job_id === editJob)) return null;
    const nextText: string = body.payload.text.trim();
    const next = t.queued_jobs.map((q) => {
      if (q.job_id !== editJob) return q;
      const out = { ...q };
      if (nextText) {
        out.text = nextText;
        delete out.body_empty;
      } else if (out.attachments?.length) {
        out.text = out.attachments.join('；');
        out.body_empty = true;
      }
      return out;
    });
    return { ...t, queued_jobs: next };
  }
  if (body.kind === 'answer') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (p.hold_auto === true || p.stop_auto === true || p.override_auto === true) return null;
    if (p.restore === true) {
      if (t.tone === 'waiting' && t.state === '等你') return null;
      return { ...t, tone: 'waiting', state: '等你', board: t.board || 'waiting' };
    }
    if (t.tone !== 'waiting') return null;
    return { ...t, tone: p.aside === true ? 'idle' : 'running' };
  }
  if (body.kind === 'recover') {
    const action: string = bodyOf(body.payload, 'action');
    if (!action || action === 'stop_auto_retry' || LIVE_TONES.has(t.tone ?? '') || t.state === '在做') return null;
    return { ...t, tone: 'running', state: '在做', board: '' };
  }
  if (body.kind === 'switch') {
    const model: string = bodyOf(body.payload, 'model');
    if (!model) return null;
    const effort: string = bodyOf(body.payload, 'effort');
    const workMode: string = bodyOf(body.payload, 'work_mode');
    const colon: number = model.indexOf(':');
    const nextHarness: string = colon >= 0 ? model.slice(0, colon) : t.harness;
    const nextModel: string = colon >= 0 ? model.slice(colon + 1) : model;
    return {
      ...t,
      harness: nextHarness,
      model: nextModel,
      config: {
        ...(t.config ?? { model: '', effort: '', work_mode: '', workspace: '', run_mode: '', device: '' }),
        model,
        effort,
        work_mode: workMode,
      },
    };
  }
  return null;
}

/** 记下的一次乐观改动：哪个话题/专项、放进去的对象、原来的对象，以及被乐观移除的待答问题（改回用） */
export interface Optimistic {
  key: string;
  placed: SnapshotTopic | null;
  was: SnapshotTopic | null;
  removedQuestion?: QuestionView;
  projectPlaced?: SnapshotProject | null;
  projectWas?: SnapshotProject | null;
}

/** 把乐观的改动放进快照：返回新快照和记下的改动；不用改、缓存里没有快照或没有目标条目是 null */
export function applyOptimistic(snap: SnapshotResponse | undefined, body: Pick<OutboxRequest, 'kind' | 'topic_key' | 'project_key'> & Partial<Pick<OutboxRequest, 'payload'>>): { snap: SnapshotResponse; mark: Optimistic } | null {
  if (!snap) return null;
  if (body.kind === 'project_rename' && body.project_key) {
    const title: unknown = (body.payload ?? {}).title;
    if (typeof title !== 'string') return null;
    const clean: string = title.split(/\s+/u).filter(Boolean).join(' ');
    if (!clean) return null;
    const pi: number = snap.projects.findIndex((p: SnapshotProject) => p.key === body.project_key);
    if (pi < 0) return null;
    const projectWas: SnapshotProject = snap.projects[pi];
    if (projectWas.title === clean) return null;
    const projectPlaced: SnapshotProject = { ...projectWas, title: clean };
    const projects: SnapshotProject[] = snap.projects.slice();
    projects[pi] = projectPlaced;
    return {
      snap: { ...snap, projects },
      mark: { key: body.project_key, placed: null, was: null, projectPlaced, projectWas },
    };
  }
  if (body.kind === 'project_avatar' && body.project_key) {
    const avatar: unknown = (body.payload ?? {}).avatar;
    if (typeof avatar !== 'string' || !avatar) return null;
    const pi: number = snap.projects.findIndex((p: SnapshotProject) => p.key === body.project_key);
    if (pi < 0) return null;
    const projectWas: SnapshotProject = snap.projects[pi];
    if (projectWas.avatar === avatar) return null;
    const projectPlaced: SnapshotProject = { ...projectWas, avatar };
    const projects: SnapshotProject[] = snap.projects.slice();
    projects[pi] = projectPlaced;
    return {
      snap: { ...snap, projects },
      mark: { key: body.project_key, placed: null, was: null, projectPlaced, projectWas },
    };
  }
  if (!body.topic_key) return null;
  const i: number = snap.topics.findIndex((t: SnapshotTopic) => t.key === body.topic_key);
  const was: SnapshotTopic | null = i >= 0 ? snap.topics[i] : null;
  const placed: SnapshotTopic | null = was ? optimisticTopic(body, was) : null;
  let removedQuestion: QuestionView | undefined;
  let nextQuestions: QuestionView[] | undefined;
  if (
    body.kind === 'answer'
    && body.payload?.restore !== true
    && body.payload?.hold_auto !== true
    && body.payload?.stop_auto !== true
    && body.payload?.override_auto !== true
  ) {
    const token: unknown = body.payload?.token;
    if (typeof token === 'string' && token) {
      const q: QuestionView | undefined = snap.questions.find((x: QuestionView) => x.token === token);
      if (q) {
        removedQuestion = q;
        nextQuestions = snap.questions.filter((x: QuestionView) => x.token !== token);
      }
    }
  }
  if (!placed && !removedQuestion) return null;
  const topics: SnapshotTopic[] = placed && i >= 0 ? snap.topics.slice() : snap.topics;
  if (placed && i >= 0) topics[i] = placed;
  return {
    snap: { ...snap, topics, ...(nextQuestions ? { questions: nextQuestions } : {}) },
    mark: { key: body.topic_key, placed, was, ...(removedQuestion ? { removedQuestion } : {}) },
  };
}

/**
 * 改回（回执没办成、或等满了没回音）：缓存里这个话题或专项还是放进去的那个对象才换回原来的；
 * 同时补回被乐观移除的待答问题（若尚不在当前列表里）。
 */
export function undoOptimistic(snap: SnapshotResponse | undefined, mark: Optimistic): SnapshotResponse | null {
  if (!snap) return null;
  let changed = false;
  let topics: SnapshotTopic[] = snap.topics;
  if (mark.placed && mark.was) {
    const i: number = snap.topics.findIndex((t: SnapshotTopic) => t === mark.placed);
    if (i >= 0) {
      topics = snap.topics.slice();
      topics[i] = mark.was;
      changed = true;
    }
  }
  let projects: SnapshotProject[] = snap.projects;
  if (mark.projectPlaced && mark.projectWas) {
    const pi: number = snap.projects.findIndex((p: SnapshotProject) => p === mark.projectPlaced);
    if (pi >= 0) {
      projects = snap.projects.slice();
      projects[pi] = mark.projectWas;
      changed = true;
    }
  }
  let questions: QuestionView[] = snap.questions;
  if (mark.removedQuestion && !snap.questions.some((q: QuestionView) => q.token === mark.removedQuestion?.token)) {
    questions = [mark.removedQuestion, ...snap.questions];
    changed = true;
  }
  return changed ? { ...snap, topics, projects, questions } : null;
}

/** 回执以后要不要改回：只有服务端明确拒绝（failed）才回滚；等满没回音（timeout）进入“等 Covey 确认”不静默回滚，防止按钮和状态闪跳 */
export const shouldUndo = (phase: TrackResult['phase'], _gone = false): boolean => phase === 'failed';

/** 一条 answer 发件是哪种动作：提交回答、不处理（aside）、撤销不处理（restore）、先等我（hold_auto）、停下来（stop_auto）、改选（override_auto） */
export const answerAct = (o: Pick<OutboxView, 'payload'>): 'answer' | 'aside' | 'restore' | 'hold_auto' | 'stop_auto' | 'override_auto' =>
  o.payload?.override_auto === true ? 'override_auto'
    : o.payload?.stop_auto === true ? 'stop_auto'
    : o.payload?.hold_auto === true ? 'hold_auto'
    : o.payload?.restore === true ? 'restore'
    : o.payload?.aside === true ? 'aside'
    : 'answer';

/**
 * 这道题已经在网页上交过、Covey 的新状态还没推来时的那条发件（T837）：这个话题的发件行（取轮次时带的最近 20 条）里，对这道题
 * （payload.token）最新的一条 answer，还在等 Covey（new）或者 Covey 办成了（done）。最新的是“撤销不处理”、“先等我”、“停下来”、“改选”或没办成（failed）就是 null，
 * 题照常能答。题面锁不锁由它定，不只看这个组件自己发过什么：刷新、换页面回来、在另一个窗口打开，交过的题都锁着，不会让人以为
 * 没发出去再点一次（11-26 T732：回答 18:17 已交给任务，网页 3 分半后才收到新状态，其间又点了“不处理”，回“这题你已经答过了”）。
 */
export function priorAnswer(ops: ReadonlyArray<OutboxView>, token: string): OutboxView | null {
  let last: OutboxView | null = null;
  for (const o of ops) if (o.kind === 'answer' && o.payload?.token === token && (!last || o.seq > last.seq)) last = o;
  const act = last ? answerAct(last) : null;
  if (!last || act === 'restore' || act === 'hold_auto' || act === 'stop_auto' || act === 'override_auto' || (last.state !== 'new' && last.state !== 'done')) return null;
  return last;
}

/** 跟踪一条操作要用到的外面的东西：时钟、睡觉、问回执、取数、读缓存 */
export interface TrackDeps {
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  /** 问一次回执；waitSec 是带给服务端的 wait。网络出错就抛。patched（K5）：Covey 在回执里一起写进了这次操作改的条目；data（v70）：只读按需拉取的结果 */
  status: (opId: string, waitSec: number) => Promise<{ state: string; message?: string; patched?: unknown; data?: OutboxStatus['data'] }>;
  /** 取一份数据；上一次还没回来就跳过（不取消它） */
  pull: (p: Pull) => Promise<void>;
  /** 读缓存里这几份数据此刻的样子（预期的新状态用） */
  view: () => View;
}

export interface TrackResult {
  /** timeout：等满了还没回音（不是失败） */
  phase: 'done' | 'failed' | 'timeout';
  message: string;
  /** 回执随带了改过的条目（K5，新服务端 + 新 Covey）：数据已经在库里，取一次就是新的，不用再勤取几秒等推送 */
  patched?: boolean;
  /** 随带的是哪几条（只有 type 和 key，正文在库里）：按它补取对应的数据（patchedPulls） */
  patchedItems?: { type: string; key: string }[];
  /** v70：只读按需拉取操作（steps_fetch）随回执返回的结果数据 */
  data?: OutboxStatus['data'];
}

/**
 * 回执随带的条目（K5，OutboxStatus.patched.items，只有 type、key）要补取哪些数据：话题、轮次、问题、专项、协作都在快照里（增量），
 * 话题和轮次另取那个话题的轮次；settings 类条目按 key 取对应的那一份（tidy、记忆、版本与更新、额度、周期任务，其余是设置）
 */
export function patchedPulls(items: ReadonlyArray<{ type: string; key: string }>, topicKey?: string): Pull[] {
  const out = new Map<string, Pull>();
  const add = (p: Pull): void => {
    out.set(pullId(p), p);
  };
  for (const it of items) {
    if (it.type === 'settings') {
      const k: string = it.key;
      if (k === 'plugin:index') {
        add({ t: 'plugins' });
      } else if (k.startsWith('plugin:item:')) {
        add({ t: 'plugin_detail', id: k.slice('plugin:item:'.length) });
      } else {
        add(k === 'tidy' ? { t: 'tidy' } : k === 'upgrade' ? { t: 'upgrade' } : k === 'quota' ? { t: 'quota' } : k === 'schedules' ? { t: 'schedules' }
          : k === 'memory' || k.startsWith('memory:') ? { t: 'memory' } : { t: 'settings' });
      }
    } else if (it.type !== 'login') {
      add({ t: 'snapshot' });
      if ((it.type === 'topic' && it.key) || (it.type === 'turn' && topicKey)) add({ t: 'turns', key: it.type === 'topic' ? it.key : topicKey ?? '' });
    }
  }
  return [...out.values()];
}

/** 改记忆的几种操作：认不出是哪个专项的（改、删、挪已有条目只带条目 key）时，开着的专项页都重取详情 */
const MEMORY_OP_KINDS: readonly string[] = ['memory_edit', 'memory_undo', 'forget'];
/** projectsTouched 里的“认不出是哪个专项”：失效整个 ['project'] 前缀（只有开着的那一个专项页会重取） */
export const ANY_PROJECT = '*';

/**
 * 这条操作办成后，哪些专项的详情（compact=1 时专项页另取的 ['project', key]：记忆、文件）要重取（T1089 回归 B）：
 * 操作本身带的 project_key、payload 里的 project_key（记忆编辑 v43）和 ops 里每一处的 project_key（记忆画布批量），
 * 回执随带的条目（K5）里 type 为 project 的；改记忆、却一个专项都认不出时是 ANY_PROJECT。纯函数，单测在 scripts/calib.test.mjs
 */
export function projectsTouched(body: Pick<OutboxRequest, 'kind' | 'project_key' | 'payload'>, items?: ReadonlyArray<{ type: string; key: string }>): string[] {
  const out = new Set<string>();
  const put = (k: unknown): void => {
    if (typeof k === 'string' && k) out.add(k);
  };
  put(body.project_key);
  const pl: Record<string, unknown> = body.payload ?? {};
  put(pl.project_key);
  if (Array.isArray(pl.ops)) for (const op of pl.ops as unknown[]) if (op && typeof op === 'object') put((op as { project_key?: unknown }).project_key);
  for (const it of items ?? []) if (it.type === 'project') put(it.key);
  if (!out.size && MEMORY_OP_KINDS.includes(body.kind)) out.add(ANY_PROJECT);
  return [...out];
}

/**
 * 等回执：先隔 pollGap(0) 再问第一次，之后问完隔 pollGap(i) 再问（问的时间算在间隔里，新服务端挂着等时不会连着打）。
 * done、failed 马上返回；问不到（网络抖）接着问；等满 ms 是 timeout；gone() 为真（组件卸了）也按 timeout 返回，不再问。
 */
export async function trackReceipt(
  d: Pick<TrackDeps, 'now' | 'sleep' | 'status'>,
  opId: string,
  o: { ms?: number; gone?: () => boolean; waitSec?: number; gap?: (i: number) => number } = {},
): Promise<TrackResult> {
  const ms: number = o.ms ?? OP_WAIT_MS;
  const gap: (i: number) => number = o.gap ?? pollGap;
  const t0: number = d.now();
  let started: number = t0;
  for (let i = 0; d.now() - t0 < ms; i += 1) {
    await d.sleep(Math.max(0, gap(i) - (d.now() - started)));
    if (o.gone?.()) break;
    started = d.now();
    try {
      const r = await d.status(opId, o.waitSec ?? SERVER_WAIT_S);
      if (r.state === 'done' || r.state === 'failed') {
        const p = r.patched as { items?: unknown } | null | undefined;
        const extra = r.data ? { data: r.data } : {};
        if (!p || typeof p !== 'object') return { phase: r.state, message: r.message ?? '', ...extra };
        const items = (Array.isArray(p.items) ? p.items : []).filter(
          (x: unknown): x is { type: string; key: string } => !!x && typeof (x as { type?: unknown }).type === 'string' && typeof (x as { key?: unknown }).key === 'string',
        );
        return { phase: r.state, message: r.message ?? '', patched: true, patchedItems: items, ...extra };
      }
    } catch {
      /* 取不到就接着问 */
    }
  }
  return { phase: 'timeout', message: '' };
}

/** 一次取一组；有一份取失败了不影响别的 */
const pullAll = (d: Pick<TrackDeps, 'pull'>, ps: Pull[]): Promise<unknown> => Promise.all(ps.map((p: Pull) => d.pull(p).catch(() => undefined)));

/**
 * 回执到了以后拉数据：先取齐 plan.all；办成的操作再看预期的新状态到了没有，没到就每 500 毫秒取 plan.follow，最长 ms（默认 SETTLE_MS，
 * stop 这类见 SETTLE_LONG），跟着跟着看到了再取一次 plan.done（stop 的快照）。没有预期的（expect 为 null）补取 SETTLE_BLIND 次就停。没办成的取一次就够（让发件行和失败原因出来）。
 * 返回有没有看到预期的新状态
 */
export async function settle(
  d: Pick<TrackDeps, 'now' | 'sleep' | 'pull' | 'view'>,
  plan: { all: Pull[]; follow: Pull[]; done?: Pull[] },
  result: TrackResult,
  expect: Expect | null,
  ms: number = SETTLE_MS,
): Promise<boolean> {
  await pullAll(d, plan.all);
  // 回执随带了补丁（K5）：服务端在回执的同一个请求里已经把改过的条目写进库，取这一次就是新的，不再每 500 毫秒勤取几秒等推送。
  // 跟得久的（stop）例外：补丁是回执那一刻的样子（还在停），停下的新状态之后才推来
  if (result.patched && ms <= SETTLE_MS) return !expect || expect(d.view());
  if (result.phase !== 'done' || !plan.follow.length) return !expect || expect(d.view());
  if (expect && expect(d.view())) {
    // 第一次取齐就看到了：快照和轮次是同时取的，快照可能还是旧的（Neon 评审 #4），再补取一次 plan.done
    if (plan.done?.length) await pullAll(d, plan.done);
    return true;
  }
  const t0: number = d.now();
  for (let k = 0; d.now() - t0 < ms && (expect || k < SETTLE_BLIND); k += 1) {
    await d.sleep(SETTLE_GAP_MS);
    await pullAll(d, plan.follow);
    if (expect && expect(d.view())) {
      if (plan.done?.length) await pullAll(d, plan.done);
      return true;
    }
  }
  return !expect;
}
