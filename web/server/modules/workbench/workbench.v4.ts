/* 数据约定 v4 的可选字段：话题要点 gist、进度 progress、问题卡的回答 answers、没做成的一轮 failure。
 * Covey 推来的是 jsonb，形状不对就当没有（返回 undefined），页面拿不到就不画那一块。 */
import {
  FAILURE_ACTIONS,
  FAILURE_HOWS,
  QUESTION_SOURCE_TOPICS_MAX,
  QUESTION_SUMMARY_MAX_CHARS,
  RECOVER_ACTIONS,
  SAY_TO_MAX,
  type AnsweredReview,
  type AnsweredReviewSource,
  type FailureAction,
  type OwnerSendDraft,
  type QuestionSourceRef,
  type QuestionSteward,
  type SessionHealth,
  type SessionNext,
  type SettingsAsks,
  type TopicRevisit,
  type TopicRevisitProgress,
  type TurnCriterion,
  type TurnDelivery,
  type FailureButton,
  type FailureHow,
  type TopicCommand,
  type TopicConfig,
  type TopicGist,
  type TopicProgress,
  type TopicSlowStep,
  type TurnAnswer,
  type TurnAutoRetry,
  type TurnFailure,
} from '@shared/api.interface';
import { normalizeJobId } from '@shared/liveStage';
import { obj, str } from './workbench.util';

const isObj = (v: unknown): boolean => !!v && typeof v === 'object' && !Array.isArray(v);
const finite = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

export function gistOf(v: unknown): TopicGist | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const g: TopicGist = {};
  for (const k of ['essence', 'goal', 'involves', 'changed'] as const) {
    const s: string = str(d[k]).trim();
    if (s) g[k] = s;
  }
  if (Array.isArray(d.related)) {
    const rel: number[] = d.related.map((x: unknown) => (typeof x === 'string' ? Number(x.replace(/^T/iu, '')) : x)).filter((x: unknown): x is number => typeof x === 'number' && Number.isInteger(x) && x > 0);
    if (rel.length) g.related = rel.slice(0, 20);
  }
  const at: number | undefined = finite(d.updated_at);
  if (at !== undefined) g.updated_at = at;
  return Object.keys(g).length ? g : undefined;
}

export function progressOf(v: unknown): TopicProgress | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const p: TopicProgress = {};
  if ('job_id' in d && d.job_id !== undefined) {
    const jid: string = normalizeJobId(d.job_id);
    p.job_id = jid ? Number(jid) : null;
  }
  const phase: string = str(d.phase).trim();
  if (phase) p.phase = phase;
  const done: number | undefined = finite(d.plan_done);
  const total: number | undefined = finite(d.plan_total);
  if (total !== undefined && total > 0) {
    p.plan_total = Math.round(total);
    p.plan_done = Math.max(0, Math.min(Math.round(done ?? 0), p.plan_total));
  }
  const lastAt: number | undefined = finite(d.last_activity_at);
  if (lastAt !== undefined && lastAt > 0) p.last_activity_at = lastAt;
  const firstOut: number | undefined = finite(d.first_output);
  if (firstOut !== undefined && firstOut > 0) p.first_output = firstOut;
  if (d.has_steps === true) p.has_steps = true;
  const last: string = str(d.last_activity).trim();
  if (last) p.last_activity = last;
  if ('eta_seconds' in d) {
    const eta: number | undefined = finite(d.eta_seconds);
    p.eta_seconds = eta !== undefined && eta >= 0 ? eta : null;
  }
  if (d.maybe_stuck === true) p.maybe_stuck = true;
  // 进度说明（docs/web.md 进度）：这步比平均慢、在等一条命令跑完。形状不对就当没有
  if ('slow_step' in d) p.slow_step = slowStepOf(d.slow_step);
  const command: TopicCommand | undefined = commandOf(d.command);
  if (command) p.command = command;
  // v58：已请求停止、还没停下
  if (d.stopping === true) p.stopping = true;
  return Object.keys(p).length ? p : undefined;
}

const seconds = (v: unknown): number | undefined => {
  const n: number | undefined = finite(v);
  return n !== undefined && n >= 0 ? n : undefined;
};
const moment = (v: unknown): number | null => {
  const n: number | undefined = finite(v);
  return n !== undefined && n > 0 ? n : null;
};

/** 当前这步比此前平均每步慢：{number, since, seconds, usual}；不是这样的对象就是 null */
function slowStepOf(v: unknown): TopicSlowStep | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const number: number | undefined = finite(d.number);
  const secs: number | undefined = seconds(d.seconds);
  if (number === undefined || number < 1 || secs === undefined) return null;
  const usual: number | undefined = seconds(d.usual);
  return { number: Math.round(number), since: moment(d.since), seconds: secs, usual: usual ?? null };
}

/** 最新一步是还在跑的命令：{since, seconds, long} */
function commandOf(v: unknown): TopicCommand | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const secs: number | undefined = seconds(d.seconds);
  if (secs === undefined) return undefined;
  return { since: moment(d.since), seconds: secs, long: d.long === true };
}

export function answersOf(v: unknown): TurnAnswer[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: TurnAnswer[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const question: string = str(d.question).trim();
    const choice: string = str(d.choice).trim();
    if (question || choice) out.push({ question, choice: choice || '没答' });
  }
  return out.length ? out.slice(0, 40) : undefined;
}

/** 按钮的 key：没成功的一轮能做的，加上排着自动重试时的“停止自动重试” */
const BUTTONS: readonly FailureButton[] = [...FAILURE_ACTIONS, 'stop_auto_retry'];

export function failureOf(v: unknown): TurnFailure | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const title: string = str(d.title).trim();
  if (!title) return undefined;
  const actions: FailureAction[] = Array.isArray(d.actions)
    ? d.actions.filter((a: unknown): a is FailureAction => typeof a === 'string' && (FAILURE_ACTIONS as readonly string[]).includes(a))
    : [];
  const detail: string = str(d.detail).trim();
  const out: TurnFailure = { title, ...(detail ? { detail } : {}), actions: [...new Set(actions)] };
  // v33：按钮的字、怎么做、排着的自动重试（只留认得的 key；旧 Covey 不推就没有）
  const labels: Partial<Record<FailureButton, string>> = {};
  const how: Partial<Record<FailureButton, FailureHow>> = {};
  const lo: Record<string, unknown> = obj(d.labels);
  const ho: Record<string, unknown> = obj(d.how);
  for (const k of BUTTONS) {
    const label: string = str(lo[k]).trim();
    if (label) labels[k] = Array.from(label).slice(0, 20).join('');
    if ((FAILURE_HOWS as readonly string[]).includes(str(ho[k]))) how[k] = ho[k] as FailureHow;
  }
  if (Object.keys(labels).length) out.labels = labels;
  if (Object.keys(how).length) out.how = how;
  const auto: TurnAutoRetry | undefined = autoRetryOf(d.auto_retry);
  if (auto) out.auto_retry = auto;
  return out;
}


/** v33：排着的自动重试 {state: pending, at, attempt, total, kind, now}；不在排着（或形状不对）就没有 */
function autoRetryOf(v: unknown): TurnAutoRetry | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  if (d.state !== 'pending') return undefined;
  const whole = (x: unknown): number | null => {
    const n: number | undefined = finite(x);
    return n !== undefined && n > 0 ? Math.round(n) : null;
  };
  return {
    state: 'pending',
    at: moment(d.at),
    attempt: whole(d.attempt),
    total: whole(d.total),
    kind: str(d.kind).slice(0, 40),
    now: d.now === 'continue' ? 'continue' : 'retry',
  };
}

/** v20：话题现在的配置。model、workspace 必须有；别的缺了按空串、direct、off 补，页面按它预选换配置面板 */
export function configOf(v: unknown): TopicConfig | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const model: string = str(d.model).trim();
  const workspace: string = str(d.workspace).trim();
  if (!model || !workspace) return undefined;
  const out: TopicConfig = {
    model,
    effort: str(d.effort),
    work_mode: str(d.work_mode),
    workspace,
    run_mode: d.run_mode === 'worktree' ? 'worktree' : 'direct',
    redaction: d.redaction === 'on' ? 'on' : 'off',
  };
  if (isObj(d.fallback)) {
    const fb = obj(d.fallback);
    const originModel = str(fb.origin_model).trim();
    const originLabel = str(fb.origin_label).trim();
    if (fb.active === true && originModel && originLabel) {
      const fbAt = finite(fb.at);
      out.fallback = {
        active: true,
        origin_model: originModel.slice(0, 200),
        ...(str(fb.origin_effort).trim() ? { origin_effort: str(fb.origin_effort).trim().slice(0, 80) } : {}),
        ...(str(fb.origin_work_mode).trim() ? { origin_work_mode: str(fb.origin_work_mode).trim().slice(0, 80) } : {}),
        origin_label: originLabel.slice(0, 200),
        ...(str(fb.current_label).trim() ? { current_label: str(fb.current_label).trim().slice(0, 200) } : {}),
        ...(fbAt !== undefined && fbAt > 0 ? { at: fbAt } : {}),
      };
    }
  }
  if (isObj(d.pending_switch)) {
    const ps = obj(d.pending_switch);
    const psModel = str(ps.model).trim();
    const psAt = finite(ps.at);
    if (psModel && psAt !== undefined && psAt > 0) {
      const mode = ps.mode === 'stop_and_switch' || ps.force === true ? 'stop_and_switch' : 'next_turn';
      out.pending_switch = {
        mode,
        force: mode === 'stop_and_switch',
        model: psModel.slice(0, 200),
        ...(str(ps.effort).trim() ? { effort: str(ps.effort).trim().slice(0, 80) } : {}),
        label: (str(ps.label).trim() || psModel).slice(0, 200),
        at: psAt,
      };
    }
  }
  return out;
}

/** v33：recover 操作的形状（没成功的一轮上的按钮：检查并继续、现在重试、看原因、拆小再试、停止自动重试）：
 * 要 topic_key、不带 project_key，payload 只有 job_id（任务号，数字或数字串）和 action。能不能做由 Covey 按记录定，这里只挡形状不对的。
 * 对就返回规整后的任务号，不对返回原因（400 的消息） */
export function recoverShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { job_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'recover 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'job_id' && k !== 'action')) return { error: 'recover 只有 job_id 和 action' };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'recover 要任务号 job_id' };
  if (!(RECOVER_ACTIONS as readonly string[]).includes(str(payload.action))) return { error: 'recover 的 action 不合法' };
  return { job_id: job };
}

/* ---- v34：到点回来看、代发草稿、完成标准与改动；形状不对就当没有 ---- */
const clip = (v: unknown, n: number): string => Array.from(str(v).trim()).slice(0, n).join('');

function revisitProgressOf(v: unknown): string | TopicRevisitProgress | undefined {
  if (typeof v === 'string') {
    const text: string = clip(v.replace(/\s+/gu, ' '), 80);
    return text || undefined;
  }
  if (isObj(v)) {
    const d: Record<string, unknown> = obj(v);
    const done: number | undefined = finite(d.done);
    const total: number | undefined = finite(d.total);
    const label: string = clip(str(d.label).replace(/\s+/gu, ' '), 40);
    if (done !== undefined && total !== undefined && done >= 0 && total > 0) {
      return { done, total, ...(label ? { label } : {}) };
    }
    return label || undefined;
  }
  return undefined;
}

/** 话题的定时回看 {at, what, set_at?, running?, round?, max_round?, minutes?, progress?}：at 是正数秒；set_at 是正数秒（v35）；running 只认 true */
export function revisitOf(v: unknown): TopicRevisit | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const at: number | undefined = finite(d.at);
  if (at === undefined || at <= 0) return undefined;
  const setAt: number | undefined = finite(d.set_at);
  const round: number | undefined = finite(d.round);
  const maxRound: number | undefined = finite(d.max_round);
  const minutes: number | undefined = finite(d.minutes);
  const progress: string | TopicRevisitProgress | undefined = revisitProgressOf(d.progress);
  return {
    at,
    what: clip(d.what, 200),
    ...(setAt !== undefined && setAt > 0 ? { set_at: setAt } : {}),
    ...(d.running === true ? { running: true } : {}),
    ...(round !== undefined && round >= 1 ? { round: Math.round(round) } : {}),
    ...(maxRound !== undefined && maxRound >= 1 ? { max_round: Math.round(maxRound) } : {}),
    ...(minutes !== undefined && minutes > 0 ? { minutes } : {}),
    ...(progress !== undefined ? { progress } : {}),
  };
}

const SESSION_WHAT: readonly string[] = ['compact', 'rebuild', 'none'];
const SESSION_WHEN: readonly string[] = ['now', 'idle', 'before_turn', 'after_turn', ''];

/** v47 会话体检：形状不对（没有 mode、next）就不带；数都要是非负的有限数，时刻没有就是 null */
export function sessionOf(v: unknown): SessionHealth | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const n: Record<string, unknown> = obj(d.next);
  if ((d.mode !== 'compact' && d.mode !== 'rebuild') || !isObj(d.next) || !SESSION_WHAT.includes(str(n.what)) || !SESSION_WHEN.includes(str(n.when))) {
    return undefined;
  }
  const count = (x: unknown): number => Math.max(0, Math.round(finite(x) ?? 0));
  const at = (x: unknown): number | null => {
    const t: number | undefined = finite(x);
    return t !== undefined && t > 0 ? t : null;
  };
  const next: SessionNext = { code: clip(n.code, 24), what: n.what as SessionNext['what'], when: n.when as SessionNext['when'] };
  if (n.before !== undefined) next.before = clip(n.before, 60);
  if (n.after !== undefined) next.after = clip(n.after, 60);
  const tokens: number = count(d.tokens);
  const reset: number = count(d.idle_reset);
  return {
    mode: d.mode, threshold: count(d.threshold), turns: count(d.turns), started_at: at(d.started_at), started_why: clip(d.started_why, 24),
    compactions: count(d.compactions), compacted_at: at(d.compacted_at), tokens: tokens > 0 ? tokens : null, ended_at: at(d.ended_at),
    ...(reset > 0 ? { idle_reset: reset } : {}), next,
  };
}

/** 等你确认的代发草稿：只留认得的字段，链接只认 https；最多 5 条 */
export function ownerSendOf(v: unknown): OwnerSendDraft[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: OwnerSendDraft[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const id: string = clip(d.id, 64);
    if (!id) continue;
    const link: string = str(d.link).trim();
    const at: number | undefined = finite(d.created_at);
    out.push({
      id, to: clip(d.to, 60), state: clip(d.state, 20) || 'waiting', preview: clip(d.preview, 120), created_at: at !== undefined && at > 0 ? at : null,
      ...(/^https:\/\//u.test(link) ? { link: link.slice(0, 500) } : {}),
    });
  }
  return out.length ? out.slice(0, 5) : undefined;
}

/** 一轮的完成标准 [{item, state, evidence}]：最多 20 条 */
export function criteriaOf(v: unknown): TurnCriterion[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: TurnCriterion[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const item: string = clip(d.item, 300);
    if (!item) continue;
    const evidence: string = clip(d.evidence, 300);
    out.push({ item, state: clip(d.state, 10) || '没查', ...(evidence ? { evidence } : {}) });
  }
  return out.length ? out.slice(0, 20) : undefined;
}

/** 一轮的交付 {commit, deployed, verified}：都空就没有 */
export function deliveryOf(v: unknown): TurnDelivery | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const out: TurnDelivery = {};
  const commit: string = clip(d.commit, 400);
  const deployed: string = clip(d.deployed, 200);
  const verified: string = clip(d.verified, 400);
  if (commit) out.commit = commit;
  if (deployed) out.deployed = deployed;
  if (verified) out.verified = verified;
  return Object.keys(out).length ? out : undefined;
}

/** v34：专项的收尾、停止（同飞书专项卡、停住卡上的按钮）：要 project_key、不带 topic_key，payload 是空的 */
export function projectOpShape(kind: string, payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!projectKey || topicKey) return `${kind} 要 project_key、不带 topic_key`;
  if (Object.keys(payload).some((k: string) => k !== 'project_key')) return `${kind} 的 payload 要是空的`;
  return null;
}

/** v38：把普通话题收进专项（网页上拖到专项上，手机上「移到专项」）：topic_key 和 project_key 都要，payload 是空的；能不能收由 Covey 按记录定 */
export function projectJoinShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!topicKey || !projectKey) return 'project_join 要 topic_key 和 project_key';
  if (Object.keys(payload).some((k: string) => k !== 'project_key')) return 'project_join 的 payload 要是空的';
  return null;
}

/** 跨专项移动会话（侧栏、专项一览页、看板或手机面板）：topic_key 和目标 project_key 都要，payload 可选带 from_project（来源专项 CAS 校验） */
export function projectMoveShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!topicKey || !projectKey) return 'project_move 要 topic_key 和 project_key';
  const extra: string[] = Object.keys(payload).filter((k: string) => k !== 'project_key' && k !== 'from_project');
  if (extra.length) return `project_move 不认识 ${extra[0]}`;
  if (payload.from_project !== undefined) {
    if (typeof payload.from_project !== 'string' || !payload.from_project.trim()) {
      return 'project_move 的 from_project 要是非空字符串';
    }
  }
  return null;
}

/** v34：撤销刚记下的一条记忆（同答案卡上的「不对」）：要 topic_key，payload 是 job_id（任务号）和 entry_id */
export function memoryUndoShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { job_id: string; entry_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'memory_undo 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'job_id' && k !== 'entry_id')) return { error: 'memory_undo 只有 job_id 和 entry_id' };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'memory_undo 要任务号 job_id' };
  const entry: string = str(payload.entry_id).trim();
  if (!/^[A-Za-z0-9_.:-]{1,64}$/u.test(entry)) return { error: 'memory_undo 要 entry_id' };
  return { job_id: job, entry_id: entry };
}

/** v35：取消一条定时回看：要 topic_key、不带 project_key，payload 只有 set_at（正数秒，Covey 核对是同一条才取消） */
export function revisitCancelShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { set_at: number } | { error: string } {
  if (!topicKey || projectKey) return { error: 'revisit_cancel 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'set_at')) return { error: 'revisit_cancel 只有 set_at' };
  const at: number | undefined = finite(payload.set_at);
  if (at === undefined || at <= 0) return { error: 'revisit_cancel 要预约时刻 set_at' };
  return { set_at: at };
}

/** 立即触发一条定时回看：要 topic_key、不带 project_key，payload 只有 set_at（正数秒，Covey 核对是同一条才触发） */
export function revisitNowShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { set_at: number } | { error: string } {
  if (!topicKey || projectKey) return { error: 'revisit_now 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'set_at')) return { error: 'revisit_now 只有 set_at' };
  const at: number | undefined = finite(payload.set_at);
  if (at === undefined || at <= 0) return { error: 'revisit_now 要预约时刻 set_at' };
  return { set_at: at };
}

/** v59：置顶、取消置顶（网页侧栏的「置顶」）：要 topic_key、不带 project_key，payload 是 pinned（真假）和可选的 at（撤销时放回原位，正数秒） */
export function topicPinShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { pinned: boolean; at?: number } | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_pin 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'pinned' && k !== 'at');
  if (extra.length) return { error: `topic_pin 不认识 ${extra[0]}` };
  if (typeof payload.pinned !== 'boolean') return { error: 'topic_pin 的 pinned 要是 true 或 false' };
  if (payload.at === undefined) return { pinned: payload.pinned };
  if (typeof payload.at !== 'number' || !Number.isFinite(payload.at) || payload.at <= 0) return { error: 'topic_pin 的 at 要是正数（秒）' };
  return { pinned: payload.pinned, at: payload.at };
}

/** 置顶、取消置顶专项：要 project_key、不带 topic_key，payload 是 pinned（真假）和可选的 at（撤销时放回原位，正数秒） */
export function projectPinShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { pinned: boolean; at?: number } | { error: string } {
  if (!projectKey || topicKey) return { error: 'project_pin 要 project_key、不带 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'pinned' && k !== 'at');
  if (extra.length) return { error: `project_pin 不认识 ${extra[0]}` };
  if (typeof payload.pinned !== 'boolean') return { error: 'project_pin 的 pinned 要是 true 或 false' };
  if (payload.at === undefined) return { pinned: payload.pinned };
  if (typeof payload.at !== 'number' || !Number.isFinite(payload.at) || payload.at <= 0) return { error: 'project_pin 的 at 要是正数（秒）' };
  return { pinned: payload.pinned, at: payload.at };
}

/** 切换专项主线/副线：要 project_key、不带 topic_key，payload 是 lane（'main' 或 'side'） */
export function projectLaneShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { lane: 'main' | 'side' } | { error: string } {
  if (!projectKey || topicKey) return { error: 'project_lane 要 project_key、不带 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'lane');
  if (extra.length) return { error: `project_lane 不认识 ${extra[0]}` };
  if (payload.lane !== 'main' && payload.lane !== 'side') return { error: 'project_lane 的 lane 要是 main 或 side' };
  return { lane: payload.lane };
}

/** v60：网页侧栏话题归档、取消归档（记保留偏好）或一键扫描/撤销批次 */
export function topicArchiveShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { ok: true } | { error: string } {
  if (projectKey) return { error: 'topic_archive 不带 project_key' };
  if (payload.scan === true) {
    if (topicKey || Object.keys(payload).some((k: string) => k !== 'scan')) return { error: 'topic_archive 的 scan 不带其他参数' };
    return { ok: true };
  }
  if (typeof payload.undo_batch === 'string' && payload.undo_batch.trim()) {
    if (topicKey || Object.keys(payload).some((k: string) => k !== 'undo_batch')) return { error: 'topic_archive 的 undo_batch 不带其他参数' };
    if (!/^a[0-9a-f]{8}$/u.test(payload.undo_batch.trim())) return { error: 'undo_batch 格式不合法' };
    return { ok: true };
  }
  if (!topicKey) return { error: 'topic_archive 要 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'archived' && k !== 'why');
  if (extra.length) return { error: `topic_archive 不认识 ${extra[0]}` };
  if (typeof payload.archived !== 'boolean') return { error: 'topic_archive 的 archived 要是 true 或 false' };
  if (payload.why !== undefined && (typeof payload.why !== 'string' || Array.from(payload.why).length > 120)) {
    return { error: '保留原因最多 120 字' };
  }
  return { ok: true };
}

/** B1：只读运行诊断 stuck_look；topic_key 可选（缺省为全局运行中总览），不带 project_key，payload 仅允许可选 job_id */
export function stuckLookShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { job_id?: string } | { error: string } {
  if (projectKey) return { error: 'stuck_look 不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'job_id' && k !== '_node');
  if (extra.length) return { error: `stuck_look 不认识 ${extra[0]}` };
  if (payload.job_id !== undefined && payload.job_id !== null && payload.job_id !== '') {
    if (!topicKey) return { error: 'stuck_look 指定 job_id 时要带 topic_key' };
    const raw: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) && payload.job_id > 0
      ? String(payload.job_id)
      : typeof payload.job_id === 'string' ? payload.job_id.trim() : '';
    if (!/^[1-9][0-9]{0,11}$/u.test(raw)) return { error: 'stuck_look 的 job_id 不合法' };
    return { job_id: raw };
  }
  return {};
}

/** T536：内嵌直连 Web Terminal 一次性握手票据；topic_key 可选，不带 project_key，payload 仅允许可选 cwd / attach_id */
export function terminalTicketShape(
  payload: Record<string, unknown>,
  projectKey: string,
): { cwd?: string; attach_id?: string } | { error: string } {
  if (projectKey) return { error: 'terminal_ticket 不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'cwd' && k !== 'attach_id' && k !== '_node');
  if (extra.length) return { error: `terminal_ticket 不认识 ${extra[0]}` };
  const out: { cwd?: string; attach_id?: string } = {};
  if (payload.cwd !== undefined && payload.cwd !== null && payload.cwd !== '') {
    if (typeof payload.cwd !== 'string') return { error: 'terminal_ticket 的 cwd 要是文字' };
    const cwd = payload.cwd.trim();
    if (cwd.length > 512 || cwd.includes('\0')) return { error: 'terminal_ticket 的 cwd 不合法' };
    if (cwd) out.cwd = cwd;
  }
  if (payload.attach_id !== undefined && payload.attach_id !== null && payload.attach_id !== '') {
    if (typeof payload.attach_id !== 'string') return { error: 'terminal_ticket 的 attach_id 要是文字' };
    const aid = payload.attach_id.trim();
    if (aid.length > 64 || !/^[A-Za-z0-9_-]+$/u.test(aid)) return { error: 'terminal_ticket 的 attach_id 不合法' };
    out.attach_id = aid;
  }
  return out;
}

/** v34：Covey 算好的要你处理 {waiting, stopped, stuck}（settings 类条目 asks）：三个都是非负整数才认；v63 兼容可选透传去重 waiting_keys */
export function asksOf(v: unknown): SettingsAsks | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const n = (x: unknown): number | undefined => (typeof x === 'number' && Number.isInteger(x) && x >= 0 ? x : undefined);
  const waiting: number | undefined = n(d.waiting);
  const stopped: number | undefined = n(d.stopped);
  const stuck: number | undefined = n(d.stuck);
  if (waiting === undefined || stopped === undefined || stuck === undefined) return undefined;
  const rawKeys: unknown = d.waiting_keys;
  let waitingKeys: string[] | undefined;
  let waitingKeysTruncated: boolean = d.waiting_keys_truncated === true;
  if (Array.isArray(rawKeys)) {
    const seen = new Set<string>();
    const kept: string[] = [];
    for (const item of rawKeys) {
      if (typeof item !== 'string') continue;
      const key: string = item.trim();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      if (kept.length >= 500) {
        waitingKeysTruncated = true;
        break;
      }
      kept.push(key);
    }
    waitingKeys = kept;
  }
  return waitingKeys !== undefined
    ? { waiting, stopped, stuck, waiting_keys: waitingKeys, ...(waitingKeysTruncated ? { waiting_keys_truncated: true } : {}) }
    : { waiting, stopped, stuck };
}

const clipText = (v: unknown, max: number): string => {
  const s: string = str(v).trim();
  return s ? Array.from(s).slice(0, max).join('') : '';
};

const safeKey = (v: unknown): string => {
  const s: string = str(v).trim();
  return s && s.length <= 128 && /^[\w:-]+$/u.test(s) ? s : '';
};

/** 幕僚长动态追加跟进专项 steward_append：带 project_key、不带 topic_key，targets 为 1..(SAY_TO_MAX-1) 个不重复合法 id，可选 note */
export function stewardAppendShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { targets: string[]; note?: string } | { error: string } {
  if (!projectKey || topicKey) return { error: 'steward_append 要 project_key、不带 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'targets' && k !== 'note' && k !== 'project_key');
  if (extra.length) return { error: `steward_append 不认识 ${extra[0]}` };
  const rawTargets: unknown = payload.targets;
  const maxTargets = SAY_TO_MAX - 1;
  if (!Array.isArray(rawTargets) || !rawTargets.length || rawTargets.length > maxTargets) {
    return { error: `steward_append 的 targets 要是 1–${maxTargets} 个专项 id` };
  }
  const targets: string[] = [];
  const seen = new Set<string>();
  for (const item of rawTargets) {
    const id = safeKey(item);
    if (!id || seen.has(id)) return { error: 'steward_append 的 targets 不能重复或含非法 id' };
    seen.add(id);
    targets.push(id);
  }
  if (payload.note !== undefined && payload.note !== '') {
    if (typeof payload.note !== 'string' || Array.from(payload.note.trim()).length > 120) {
      return { error: 'steward_append 的 note 最多 120 字' };
    }
    const note = payload.note.trim();
    return note ? { targets, note } : { targets };
  }
  return { targets };
}

/** 幕僚长接管问题的元信息：缺少关键键或形状不对时当没有（兼容旧记录） */
export function stewardOf(v: unknown): QuestionSteward | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const id: string = safeKey(d.id);
  const projectKey: string = safeKey(d.project_key);
  if (!id || !projectKey) return undefined;
  const out: QuestionSteward = {
    id,
    name: clipText(d.name, 40),
    project_key: projectKey,
    project_name: clipText(d.project_name, 120),
    lead: d.lead === true,
    risk: clipText(d.risk, 80),
  };
  for (const k of ['why', 'context', 'recommend', 'if_not'] as const) {
    const val: string = clipText(d[k], 300);
    if (val) out[k] = val;
  }
  return out;
}

/** 幕僚长按据代答留痕列表：旧快照缺字段或形状畸形时静默省略 */
export function answeredReviewsOf(v: unknown): AnsweredReview[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: AnsweredReview[] = [];
  for (const raw of v.slice(0, 50)) {
    if (!isObj(raw)) continue;
    const d: Record<string, unknown> = obj(raw);
    const token: string = safeKey(d.token);
    const topicKey: string = safeKey(d.topic_key);
    if (!token || !topicKey || !isObj(d.source)) continue;
    const srcRaw: Record<string, unknown> = obj(d.source);
    const srcProj: string = safeKey(srcRaw.project_key);
    if (!srcProj) continue;
    const source: AnsweredReviewSource = {
      id: safeKey(srcRaw.id),
      name: clipText(srcRaw.name, 40),
      project_key: srcProj,
      project_name: clipText(srcRaw.project_name, 120),
      lead: srcRaw.lead === true,
      ...(clipText(srcRaw.risk, 80) ? { risk: clipText(srcRaw.risk, 80) } : {}),
    };
    const atVal: number | undefined = finite(d.at);
    const grounds: string[] = Array.isArray(d.grounds)
      ? d.grounds.map((g: unknown) => clipText(g, 300)).filter(Boolean).slice(0, 20)
      : [];
    out.push({
      token,
      topic_key: topicKey,
      source,
      at: atVal !== undefined && atVal > 0 ? atVal : 0,
      text: clipText(d.text, 400),
      grounds,
    });
  }
  return out.length ? out : undefined;
}

/** v63 兼容（W52 FEAT-054）：问题卡整卡总背景，保留段落空行并截断至 QUESTION_SUMMARY_MAX_CHARS */
export function questionSummaryOf(v: unknown): string | undefined {
  if (typeof v !== 'string') return undefined;
  const norm = v
    .replace(/\r\n?/gu, '\n')
    .split('\n')
    .map((line) => line.replace(/[ \t]+/gu, ' ').trim())
    .join('\n')
    .replace(/\n{3,}/gu, '\n\n')
    .trim();
  if (!norm) return undefined;
  const chars = Array.from(norm);
  if (chars.length <= QUESTION_SUMMARY_MAX_CHARS) return norm;
  return `${chars.slice(0, QUESTION_SUMMARY_MAX_CHARS - 1).join('').trimEnd()}…`;
}

/** v63 兼容（W52 FEAT-054）：问题卡来源话题白名单清洗与去重，最多 QUESTION_SOURCE_TOPICS_MAX 项 */
export function questionSourcesOf(v: unknown): QuestionSourceRef[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: QuestionSourceRef[] = [];
  const seen = new Set<string>();
  for (const raw of v) {
    if (out.length >= QUESTION_SOURCE_TOPICS_MAX) break;
    if (!isObj(raw)) continue;
    const d: Record<string, unknown> = obj(raw);
    const topicKey: string = safeKey(d.topic_key);
    if (!topicKey || seen.has(topicKey)) continue;
    const numRaw: number | undefined = finite(d.number);
    const numVal: number = numRaw !== undefined && Number.isInteger(numRaw) && numRaw > 0 ? numRaw : 0;
    const title: string = clipText(d.title, 80);
    if (!numVal && !title) continue;
    seen.add(topicKey);
    const ref: QuestionSourceRef = { topic_key: topicKey, number: numVal, title };
    if (d.inferred === true) ref.inferred = true;
    if (d.auto_linked === true) ref.auto_linked = true;
    out.push(ref);
  }
  return out.length ? out : undefined;
}
