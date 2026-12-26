/* 话题页（样张 A）用的纯函数：把轮次分成“你问 → 结论”，取结论第一段、第一句，概括主人那句话。 */
import type { RunningNow, SnapshotTopic, TopicProgress, TurnFailure, TurnView } from '@shared/api.interface';
import { normalizeJobId, parseLiveStage } from '@shared/liveStage';
import { isRunningTone, shortWhen, toneOf, waitText, type ToneKey } from './lib';
import { STOPPING_WORD } from './opWords';

/** 一轮：主人的几句话 + Covey 的回答（还没回答时 agent 为 null）；event 行单独成一组 */
export interface Round {
  /** 第几轮（含网页上没载入的更早轮次） */
  n: number;
  owner: TurnView[];
  agent: TurnView | null;
  event?: boolean;
  /** 这一轮所有 seq，用于 ?seq= 定位 */
  seqs: number[];
}

export function groupRounds(turns: TurnView[], totalRounds: number): Round[] {
  const out: Round[] = [];
  let owner: TurnView[] = [];
  for (const t of turns) {
    // v19：主人编辑的那一行已经并进原消息那一行（Covey 给原消息改后的全文），不再单画
    if (t.role === 'owner') {
      if (!t.merged) owner.push(t);
    }
    else if (t.role === 'event') out.push({ n: 0, owner: [], agent: t, event: true, seqs: [t.seq] });
    else {
      out.push({ n: 0, owner, agent: t, seqs: [...owner.map((o: TurnView) => o.seq), t.seq] });
      owner = [];
    }
  }
  if (owner.length) out.push({ n: 0, owner, agent: null, seqs: owner.map((o: TurnView) => o.seq) });
  const answered: number = out.filter((r: Round) => !r.event && r.agent).length;
  // 网页只载入最近 200 条：编号从话题的总轮数往回数
  let n: number = Math.max(0, (totalRounds || 0) - answered);
  for (const r of out) {
    if (r.event) continue;
    if (r.agent) n += 1;
    r.n = r.agent ? n : n + 1;
  }
  return out;
}

// 词里的下划线（frontier_llm、toolu_01…）不是记号，留着
const MD_NOISE = /[*`~>#|]+|(?<![\p{L}\p{N}])_+|_+(?![\p{L}\p{N}])/gu;
const flat = (s: string): string => s.replace(/\s+/gu, ' ').trim();

/** Markdown 的第一段正文：跳过标题、代码块、表格、分隔线，去掉记号 */
export function firstParagraph(md: string, max = 220): string {
  const text: string = (md || '').replace(/\r\n/gu, '\n').replace(/```[\s\S]*?(```|$)/gu, '\n\n');
  for (const block of text.split(/\n\s*\n/u)) {
    const lines: string[] = block.split('\n').map((l: string) => l.trim()).filter(Boolean);
    if (!lines.length) continue;
    if (lines.every((l: string) => /^(#{1,6}\s|\|.*\||[-*_]{3,}$)/u.test(l))) continue;
    const body: string[] = lines.filter((l: string) => !/^#{1,6}\s/u.test(l) && !/^\|.*\|$/u.test(l));
    const s: string = flat(body.join(' ').replace(/!?\[([^\]]*)\]\([^)]*\)/gu, '$1').replace(MD_NOISE, ' ').replace(/^\s*[-+]\s+/u, ''));
    if (!s) continue;
    return s.length > max ? `${s.slice(0, max)}…` : s;
  }
  return '';
}

/** 第一句：到第一个句号/问号/感叹号为止（含），没有就整段 */
export function firstSentence(md: string, max = 120): string {
  const p: string = firstParagraph(md, 400);
  const m: RegExpMatchArray | null = p.match(/^.+?[。！？!?](?=\s|$|[^。！？!?])/u);
  const s: string = m ? m[0] : p;
  return s.length > max ? `${s.slice(0, max)}…` : s;
}

/** v7：一轮给人看的正文（Covey 去掉了内部前缀），旧数据没有 display 时是原文 */
export const shownText = (t: TurnView): string => t.display ?? t.body;

/** 展开后那一块的标题：你说 / 负责人说 / 管家说；答题的是“你的回答 / 负责人替你答 / 管家替你答” */
export function saidLabel(t: TurnView, answer: boolean): string {
  const by: string = t.by ?? 'owner';
  if (answer) return by === 'lead' ? '负责人替你答' : by === 'butler' ? '管家替你答' : '你的回答';
  if (by === 'lead') return '负责人说';
  if (by === 'butler') return '管家说';
  return t.via === 'lead' ? '你说（负责人转来）' : t.via === 'butler' ? '你说（管家转来）' : '你说';
}

const ANSWER_HEAD = '用户补充回答：';
/** 旧数据：主人回答问题卡那一轮的正文（没有 answers 字段时） */
export const isAnswerBody = (body: string): boolean => (body || '').trimStart().startsWith(ANSWER_HEAD) || (body || '').trimStart().startsWith('用户对当前提问的反馈');

/** v31：协助方答咨询的那几行（collab.role = helper）不是这个话题自己的工作：最近一轮、最新结论都不算它们 */
export const isHelperTurn = (t: TurnView): boolean => t.collab?.role === 'helper';

/** 话题最新的一轮回答（不含 event、不含答咨询的那一轮） */
export function lastAgent(turns: TurnView[]): TurnView | undefined {
  for (let i = turns.length - 1; i >= 0; i -= 1) if (turns[i].role !== 'owner' && turns[i].role !== 'event' && !isHelperTurn(turns[i])) return turns[i];
  return undefined;
}

/** 最新结论：最后一个做完、有正文的回答 */
export function lastDoneAgent(turns: TurnView[]): TurnView | undefined {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t: TurnView = turns[i];
    if (t.role !== 'owner' && t.role !== 'event' && !isHelperTurn(t) && t.status === 'done' && t.body.trim()) return t;
  }
  return undefined;
}

/* 没成功的一轮的按钮怎么叫、怎么做在 recover.ts（v33：照 failure.labels、how 发 recover，不再替你说一句话） */

/** 没有 failure 字段的失败轮：只给「检查并继续」（发 recover，Covey 按记录定能不能做） */
export const FALLBACK_FAILURE: TurnFailure = { title: '上一轮没做完', actions: ['continue'] };

/** 在做的话题此刻的进度说明（T647 P1-C4，同飞书任务卡的状态行；docs/web.md 进度 slow_step、command）：
 * - 在等一条命令跑完：“在等一条命令跑完 · 已 38 分钟”（仍是在做，不算卡住）；
 * - 这步比平均慢：“第 3 步已做 35 分钟，此前平均每步约 6 分钟”；
 * - 可能卡住：“40 分钟没有动静，可能卡住了”（分钟数从最后动静算，不写死 30 分钟：阈值是 Covey 的 COVEY_PROGRESS_STUCK_MINUTES）。
 * 都没有是空串。stuck：这句说的是可能卡住（橙色） */
export function progressNote(p: TopicProgress | undefined, now: number): { text: string; stuck: boolean } {
  if (!p) return { text: '', stuck: false };
  // 已请求停止、还没停下（v58，T1130）：别的都不说了，只说在停
  if (p.stopping) return { text: STOPPING_WORD, stuck: false };
  const since = (at: number | null | undefined, secs: number): number => (at ? Math.max(secs, now - at) : secs);
  // B1（1b95e8f5）：运行中命令静默超阈值后 maybe_stuck 为真、同时保留 command 防自动杀进程；橙色提示须优先于 command 显示
  if (p.maybe_stuck) {
    const quiet: string = p.last_activity_at ? `${waitText(now - p.last_activity_at)}没有动静，` : '';
    const prefix: string = p.command ? '在等命令返回，' : '';
    return { text: `${prefix}${quiet}可能卡住了`, stuck: true };
  }
  if (p.command) return { text: `在等一条命令跑完 · 已 ${waitText(since(p.command.since, p.command.seconds))}`, stuck: false };
  if (p.slow_step) {
    const s = p.slow_step;
    const usual: string = s.usual ? `，此前平均每步约 ${waitText(s.usual)}` : '';
    return { text: `第 ${s.number} 步已做 ${waitText(since(s.since, s.seconds))}${usual}`, stuck: false };
  }
  return { text: '', stuck: false };
}

/** 首包前无输出静默提醒线（3 分钟）：提醒用户仍在等待首包，不误判正在跑命令或已有进展的轮次 */
export const PRE_OUTPUT_QUIET_WARN_SEC = 180;
/** 快照同步延迟提醒线（3 分钟，与顶栏同步点、staleWords 统一口径）：超时未更新时提示同步延迟而非误报未收到首包 */
export const SYNC_DELAY_WARN_SEC = 180;
export const PRE_OUTPUT_WAIT_LABEL = '正在等待模型回应';
export const POST_OUTPUT_GENERATING_LABEL = '模型思考或生成回复中';

const validEpoch = (v: unknown): number =>
  typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0;

/** 把秒级时间戳、毫秒时间戳或 ISO 串统一解析为秒级 epoch（无效返回 null） */
function parseEpochSec(v: string | number | null | undefined): number | null {
  if (v === null || v === undefined || v === '') return null;
  if (typeof v === 'number') {
    if (!Number.isFinite(v) || v <= 0) return null;
    return v >= 1e12 ? v / 1000 : v;
  }
  const ms: number = Date.parse(v);
  return Number.isFinite(ms) && ms > 0 ? ms / 1000 : null;
}

export interface SnapshotSyncDelay {
  delayed: boolean;
  updatedAt: number | null;
  text: string;
}

/** 统一判断快照同步是否停滞：服务端最近同步（syncedAt）或本页拉取（snapshotUpdatedAt）任一满 3 分钟未更新即报延迟 */
export function resolveSnapshotSyncDelay(input: {
  snapLive: boolean;
  syncedAt?: string | number | null;
  snapshotUpdatedAt?: number | null;
  now: number;
}): SnapshotSyncDelay {
  if (!input.snapLive) return { delayed: false, updatedAt: null, text: '' };
  const syncedSec: number | null = parseEpochSec(input.syncedAt);
  const fetchedSec: number | null = parseEpochSec(input.snapshotUpdatedAt);
  const staleSynced: boolean = syncedSec !== null && input.now - syncedSec >= SYNC_DELAY_WARN_SEC;
  const staleFetched: boolean = fetchedSec !== null && input.now - fetchedSec >= SYNC_DELAY_WARN_SEC;
  if (!staleSynced && !staleFetched) {
    return { delayed: false, updatedAt: syncedSec ?? fetchedSec, text: '' };
  }
  const updatedAt: number =
    staleSynced && staleFetched
      ? Math.min(syncedSec as number, fetchedSec as number)
      : (staleSynced ? (syncedSec as number) : (fetchedSec as number));
  const when: string = shortWhen(updatedAt, input.now);
  return {
    delayed: true,
    updatedAt,
    text: when ? `状态同步延迟，最后更新于 ${when}` : '状态同步延迟',
  };
}

export interface LiveOutputSignals {
  turn?: Pick<
    TurnView,
    'status' | 'job_id' | 'started_at' | 'body' | 'steps' | 'total_steps'
    | 'images' | 'usage' | 'speed' | 'context'
    | 'first_output' | 'last_activity_at' | 'has_steps'
    | 'live_events' | 'live_stage' | 'ttft_ms' | 'reasoning_preview' | 'reasoning_chars'
  > | null;
  /** 已按 job_id 对齐（或话题级运行胶囊传入）的运行进度 */
  progress?: TopicProgress | null;
  /** 已按 job_id 对齐（或话题级运行胶囊传入）的运行摘要 */
  running?: RunningNow | null;
  hideBody?: boolean;
  stepHeadline?: string;
}

const POST_OUTPUT_STAGES = new Set(['reasoning', 'tool_use', 'streaming', 'settling']);

/** 唯一公共入口：判断运行中的轮次或话题是否已收到模型输出（T387 SSE 实时首包优先，再认后端真实首包/步骤/正文/图片/用量与对齐进度） */
export function hasLiveTurnOutput(input: LiveOutputSignals): boolean {
  const { turn, progress, running, hideBody = false, stepHeadline = '' } = input;
  if (stepHeadline.trim()) return true;
  if (turn) {
    // T387 SSE 实时首包信号优先于轮询快照
    if (typeof turn.ttft_ms === 'number' && Number.isFinite(turn.ttft_ms) && turn.ttft_ms > 0) return true;
    if ((turn.live_events?.length ?? 0) > 0) return true;
    if ((turn.reasoning_chars ?? 0) > 0 || Boolean((turn.reasoning_preview || '').trim())) return true;
    const stageCode = parseLiveStage(turn.live_stage)?.code;
    if (stageCode && POST_OUTPUT_STAGES.has(stageCode)) return true;

    if (validEpoch(turn.first_output) > 0) return true;
    if (turn.has_steps === true) return true;
    if ((turn.steps?.length ?? 0) > 0 || (turn.total_steps ?? 0) > 0) return true;
    if (!hideBody && (turn.body || '').trim()) return true;
    if ((turn.images?.length ?? 0) > 0) return true;
    if (turn.usage || turn.speed || turn.context) return true;
  }
  if (running) {
    if (validEpoch(running.first_output) > 0) return true;
    if (running.has_steps === true || running.has_output === true) return true;
    if ((running.step_label || '').trim() || (running.plan_doing || '').trim()) return true;
    if ((running.plan_done ?? 0) > 0) return true;
  }
  if (progress) {
    const progStageCode = parseLiveStage(progress.live_stage)?.code;
    if (progStageCode && POST_OUTPUT_STAGES.has(progStageCode)) return true;
    if (validEpoch(progress.first_output) > 0) return true;
    if (progress.has_steps === true) return true;
    if ((progress.phase || '').trim()) return true;
    if (progress.command || progress.slow_step) return true;
    if ((progress.plan_done ?? 0) > 0 || (progress.plan_total ?? 0) > 0) return true;
  }
  return false;
}

/** 统一取运行轮次/话题的最新真实活动时刻（秒） */
export function latestLiveActivityAt(input: {
  turn?: Pick<TurnView, 'heartbeat_at' | 'last_activity_at' | 'first_output'> | null;
  progress?: TopicProgress | null;
  running?: RunningNow | null;
}): number | null {
  const { turn, progress, running } = input;
  let best = 0;
  for (const cand of [
    turn?.heartbeat_at,
    turn?.last_activity_at,
    turn?.first_output,
    progress?.heartbeat_at,
    progress?.last_activity_at,
    progress?.first_output,
    running?.last_activity_at,
    running?.first_output,
  ]) {
    const t: number = validEpoch(cand);
    if (t > best) best = t;
  }
  return best > 0 ? best : null;
}

export interface LiveCardPresentation {
  headline: string;
  waitSub: string;
  stuck: boolean;
}

/** 运行中过程卡顶栏统一文案推导：清晰区分“真实尚未收到首包”“模型已出首包正在思考或跑步骤”和“状态同步延迟”，终态轮次永不误报等待首包 */
export function liveCardPresentation(input: {
  stopping: boolean;
  stepHeadline?: string;
  note: { text: string; stuck: boolean } | null;
  phase?: string | null;
  hasOutput: boolean;
  startedAt?: number | null;
  lastActivityAt?: number | null;
  now: number;
  snapLive: boolean;
  syncedAt?: string | number | null;
  snapshotUpdatedAt?: number | null;
  turnStatus?: string | null;
}): LiveCardPresentation {
  if (input.turnStatus && input.turnStatus !== 'running') {
    return { headline: '', waitSub: '', stuck: false };
  }
  if (input.stopping) {
    return { headline: STOPPING_WORD, waitSub: '', stuck: false };
  }
  const syncDelay: SnapshotSyncDelay = resolveSnapshotSyncDelay({
    snapLive: input.snapLive,
    syncedAt: input.syncedAt,
    snapshotUpdatedAt: input.snapshotUpdatedAt,
    now: input.now,
  });
  const stepHead: string = (input.stepHeadline || '').trim();
  const rawNoteText: string = (input.note?.text || '').trim();
  const noteText: string = syncDelay.delayed && input.note?.stuck ? '' : rawNoteText;
  const phase: string = (input.phase || '').trim();
  const hasOutput: boolean = input.hasOutput || Boolean(stepHead) || Boolean(phase);
  if (stepHead) {
    const waitSub: string = syncDelay.delayed
      ? syncDelay.text
      : (noteText && noteText !== stepHead ? noteText : '');
    return { headline: stepHead, waitSub, stuck: !syncDelay.delayed && Boolean(input.note?.stuck) };
  }
  const headline: string = noteText || phase || (hasOutput ? POST_OUTPUT_GENERATING_LABEL : PRE_OUTPUT_WAIT_LABEL);
  if (syncDelay.delayed) {
    return { headline, waitSub: syncDelay.text, stuck: false };
  }
  if (noteText) {
    return { headline, waitSub: '', stuck: Boolean(input.note?.stuck) };
  }
  if (input.snapLive && !hasOutput) {
    const base: number | null =
      typeof input.lastActivityAt === 'number' && Number.isFinite(input.lastActivityAt) && input.lastActivityAt > 0
        ? input.lastActivityAt
        : typeof input.startedAt === 'number' && Number.isFinite(input.startedAt) && input.startedAt > 0
          ? input.startedAt
          : null;
    if (base !== null) {
      const quietSec: number = Math.max(0, input.now - base);
      if (quietSec >= PRE_OUTPUT_QUIET_WARN_SEC) {
        return {
          headline,
          waitSub: `已静默 ${waitText(quietSec)}，仍未收到首包`,
          stuck: true,
        };
      }
    }
  }
  return { headline, waitSub: '', stuck: false };
}

/** 对齐实时运行轮次与快照进度：
 *  - turn 缺合法 job_id 时拒接快照进度，避免新一轮在空 job_id 窗口串用上一轮旧进度；
 *  - 快照 job_id 与本轮不一致、或显式为 null/空时丢弃；
 *  - 兼容缺 progress.job_id 的旧后端快照，但若其活动/首包时刻早于本轮启动超过 10 秒仍丢弃；
 *  - 停止态以实时 turn.stopping 或命中本轮 job_id 的在途停止意图为准。 */
export function resolveTurnLiveProgress(
  turn: Pick<TurnView, 'job_id' | 'stopping'> & { started_at?: number | null },
  progress: TopicProgress | undefined,
  optimisticStopping = false,
): TopicProgress | undefined {
  if (!progress) return undefined;
  const turnJob: string = normalizeJobId(turn.job_id);
  if (!turnJob) return undefined;
  const hasExplicitProgJob: boolean = Object.prototype.hasOwnProperty.call(progress, 'job_id') && progress.job_id !== undefined;
  const progJob: string = normalizeJobId(progress.job_id);
  if (progJob && progJob !== turnJob) return undefined;
  if (hasExplicitProgJob && !progJob) return undefined;
  if (!progJob) {
    const turnStart: number = validEpoch(turn.started_at);
    const progAt: number = Math.max(validEpoch(progress.last_activity_at), validEpoch(progress.first_output));
    if (turnStart > 0 && progAt > 0 && progAt < turnStart - 10) return undefined;
  }
  const stopping: boolean = Boolean(turn.stopping) || optimisticStopping;
  if (Boolean(progress.stopping) === stopping) return progress;
  return { ...progress, stopping };
}

/** 对齐实时运行轮次与快照 running 摘要：防止上一轮残留的 step_label 或步骤存在态串到新一轮 */
export function resolveTurnLiveRunning(
  turn: Pick<TurnView, 'job_id'> & { started_at?: number | null },
  running: RunningNow | null | undefined,
): RunningNow | undefined {
  if (!running) return undefined;
  const turnJob: string = normalizeJobId(turn.job_id);
  if (!turnJob) return undefined;
  const hasExplicitRunJob: boolean = Object.prototype.hasOwnProperty.call(running, 'job_id') && running.job_id !== undefined;
  const runJob: string = normalizeJobId(running.job_id);
  if (runJob && runJob !== turnJob) return undefined;
  if (hasExplicitRunJob && !runJob) return undefined;
  if (!runJob) {
    const turnStart: number = validEpoch(turn.started_at);
    const runStart: number = validEpoch(running.started_at);
    if (turnStart > 0 && runStart > 0 && Math.abs(runStart - turnStart) > 15) return undefined;
  }
  return running;
}

/** “3 分钟前”“2 小时前” */
export function ago(sec: number | null | undefined, now: number): string {
  if (!sec) return '';
  const d: number = Math.max(0, now - sec);
  if (d < 60) return '刚刚';
  if (d < 3600) return `${Math.round(d / 60)} 分钟前`;
  if (d < 86400) return `${Math.floor(d / 3600)} 小时前`;
  return `${Math.floor(d / 86400)} 天前`;
}

/** 预计还要多久：秒 → “约 1 小时 30 分”“约 40 分” */
export function etaText(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return '';
  const m: number = Math.max(1, Math.round(sec / 60));
  if (m < 60) return `约 ${m} 分`;
  const h: number = Math.floor(m / 60);
  const r: number = m % 60;
  return r ? `约 ${h} 小时 ${r} 分` : `约 ${h} 小时`;
}

/** 列表里的颜色：停住了的话题不在看板上了（看过 12 小时、点了“不管了”），就和已停止一样灰着，不再是红点 */
export function listTone(t: SnapshotTopic): ToneKey {
  const k: ToneKey = toneOf(t);
  return k === 'stopped' && typeof t.board === 'string' && t.board !== 'stopped' ? 'cancelled' : k;
}

/** 停住：最新一轮没做完、话题不在做也不在等你。开着看板时跟看板分组走（点了「不管了」、看过 12 小时的不算，和飞书一个数）；
 * 没开看板的旧数据取三天内的（更早的不再占要你处理） */
const STOP_WINDOW = 3 * 86400;
export function isStopped(t: SnapshotTopic, now: number): boolean {
  if (t.kind !== 'topic') return false;
  if (typeof t.board === 'string') return t.board === 'stopped';
  const k = toneOf(t);
  if (isRunningTone(k) || k === 'waiting' || k === 'cancelled') return false;
  return (k === 'stopped' || t.latest_status === 'failed') && now - t.updated_at < STOP_WINDOW;
}

/** failure 的那句话拆成（原因，能做什么）：第一个“；”前是原因，超过 40 字的原因在 40 字前最后一个“，”再拆（同 core/failure.py split_title） */
const HEADLINE_CHARS = 40;
export function splitTitle(title: string): [string, string] {
  const s: string = title || '';
  const at: number = s.indexOf('；');
  let head: string = at >= 0 ? s.slice(0, at) : s;
  let rest: string = at >= 0 ? s.slice(at + 1) : '';
  if ([...head].length > HEADLINE_CHARS) {
    const cut: number = head.lastIndexOf('，', HEADLINE_CHARS);
    if (cut > 0) {
      rest = head.slice(cut + 1) + (rest ? `；${rest}` : '');
      head = head.slice(0, cut);
    }
  }
  return [head, rest];
}

/** 停住的话题还算不算“要你处理”：跟看板分组走（v6 board）；没有 board 的旧数据照旧算 */
export function stopPressing(t: Pick<SnapshotTopic, 'board'>): boolean {
  return typeof t.board === 'string' ? t.board === 'stopped' : true;
}

/** “等你 · 要你定”那条带子的两行：话题页的总览和专项页负责人对话的顶上（T952）是同一条，一处写 */
export function askBand(q: { questions: { question?: string }[] }): { label: string; head: string } {
  const n: number = q.questions.length;
  return { label: `等你 · 要你定${n > 1 ? `（共 ${n} 题）` : ''}`, head: q.questions[0]?.question || '在等你的回答' };
}
