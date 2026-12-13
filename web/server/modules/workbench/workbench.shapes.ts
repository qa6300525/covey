/* 读取时的整形：Covey 推来的 jsonb 里各个可选字段（v4 起陆续加的：话题要点 gist、进度 progress、问题卡的回答 answers、
 * 没做成的一轮 failure，到配置、回看、代发草稿、完成标准、交付、会话体检、专项的检查表、动作、缺口、里程碑……），
 * 只留认得的字段、按上限截断，形状不对就当没有（返回 undefined），页面拿不到就不画那一块。
 * 发件 payload 的形状校验不在这里，在 workbench.outbox-check.ts。 */
import {
  ACTION_STATES,
  ARTIFACT_FALLBACK_REASONS,
  ARTIFACT_KEY_RE,
  ARTIFACT_TEXT_MAX_BYTES,
  AUTO_WAKE_KINDS,
  CHECKLIST_STATES,
  FAILURE_ACTIONS,
  FAILURE_HOWS,
  HARNESS_ACTIONS,
  IM_ASSIST_ERROR_CODES,
  IM_ASSIST_MODES,
  OWNER_SEND_PICKS_MAX,
  OWNER_SEND_STATES,
  OWNER_SEND_TEXT_MAX,
  type ActionStoredState,
  type ArtifactFallbackReason,
  type AutoControl,
  type AutoControlState,
  type ArtifactFetchResult,
  type AutoWakeKind,
  type BgCommandKind,
  type BgCommandState,
  type BgLogActivity,
  type BriefAction,
  type ChecklistItem,
  type ChecklistState,
  type FailureAction,
  type HarnessAction,
  type ImAssistErrorCode,
  type ImAssistMode,
  type ImAssistResult,
  type OwnerSendCandidate,
  type OwnerSendDraft,
  type OwnerSendRecipient,
  type OwnerSendState,
  type ProjectGap,
  type ProjectNote,
  type BreakdownKey,
  type QueuedJobView,
  type SessionBreakdown,
  type SessionBreakdownItem,
  type SessionHealth,
  type SessionMetrics,
  type SessionNext,
  type SettingsAsks,
  type StepView,
  type StepsFetchResult,
  type ShareDocResult,
  type TopicBgCommand,
  type TopicBoundSchedule,
  type TopicRevisit,
  type TopicRevisitCheck,
  type TopicRevisitHit,
  type TurnAutoWake,
  type TurnCriterion,
  type TurnDelivery,
  type FailureButton,
  type FailureHow,
  type TopicCommand,
  type TopicConfig,
  type TopicChat,
  type TopicGist,
  type TopicProgress,
  type TopicRepo,
  type TurnHandover,
  type TurnHandoverPhase,
  type TopicStarter,
  type TopicSlowStep,
  type TopicView,
  type TopicWorkerFailover,
  type TopicWorkerFailoverRoute,
  type TurnAnswer,
  type TurnAutoRetry,
  type TurnFailure,
  type TurnFailureBackup,
  type TurnProgressNote,
  type TurnQuote,
  type TurnWake,
  type StuckLookOverviewItem,
  type StuckLookProcess,
  type StuckLookResult,
  type StuckLookStep,
  type SubagentCard,
} from '@shared/api.interface';
import { isCanonicalTone, isTopicViewGroup, VIEW_SORT_KEYS } from '@shared/topicView';
import { finite, isObj, obj, str, unescapeHtml } from './workbench.util';

/** v69：一轮执行过程中的中文进展说明 [{id, at, text}]；形状不对或为空时返回 undefined */
export function progressNotesOf(v: unknown, limit = 40): TurnProgressNote[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: TurnProgressNote[] = [];
  for (const item of v.slice(-Math.max(1, limit))) {
    if (!isObj(item)) continue;
    const o: Record<string, unknown> = obj(item);
    const text: string = str(o.text).trim().slice(0, 1500);
    if (!text) continue;
    const atVal: number | undefined = finite(o.at);
    out.push({
      id: str(o.id).trim().slice(0, 80) || `pn-${out.length + 1}`,
      at: atVal !== undefined && atVal > 0 ? atVal : null,
      text,
    });
  }
  return out.length ? out : undefined;
}

const STEPS_FETCH_MAX = 3000;
const STEPS_FETCH_NOTES_MAX = 400;

export interface StepsFetchWindow {
  start: number;
  end: number;
  kept: number;
  omitted: number;
  reason: 'max_steps' | 'max_bytes';
}

export type StepsFetchPayload = StepsFetchResult & {
  window?: StepsFetchWindow;
  notice?: string;
};

/** 步骤按步数或体积做尾窗口截断时的中文提示 */
export function stepsWindowNotice(total: number, kept: number, reason: 'max_steps' | 'max_bytes'): string {
  const omitted: number = Math.max(0, total - kept);
  if (reason === 'max_bytes') {
    if (kept <= 0) return `步骤数据超过单次传输上限，已省略全部 ${total} 步明细`;
    if (omitted <= 0) return `步骤明细超过单次传输上限，已压缩保留最近 ${kept} 步（共 ${total} 步）`;
    return `步骤数据超过单次传输上限，已截断至最近 ${kept} 步（共 ${total} 步，省略前面 ${omitted} 步）`;
  }
  return `步骤较多（共 ${total} 步），当前仅展示最近 ${kept} 步（省略前面 ${omitted} 步）`;
}

function stepsWindowOf(
  v: unknown,
  totalSteps: number,
  keptSteps: number,
  forceReason?: 'max_steps' | 'max_bytes',
): StepsFetchWindow {
  const omitted: number = Math.max(0, totalSteps - keptSteps);
  const fallbackStart: number = keptSteps > 0 ? Math.max(1, totalSteps - keptSteps + 1) : 0;
  const fallbackEnd: number = keptSteps > 0 ? totalSteps : 0;
  const o: Record<string, unknown> = isObj(v) ? obj(v) : {};
  const rawReason = o.reason === 'max_bytes' || o.reason === 'max_steps' ? o.reason : undefined;
  const reason: 'max_steps' | 'max_bytes' = forceReason
    ?? rawReason
    ?? (totalSteps > STEPS_FETCH_MAX ? 'max_steps' : 'max_bytes');
  const rawStart: number | undefined = finite(o.start);
  const rawEnd: number | undefined = finite(o.end);
  const rawKept: number | undefined = finite(o.kept);
  const rawOmitted: number | undefined = finite(o.omitted);
  const validUpstream: boolean = !forceReason
    && rawStart !== undefined && rawEnd !== undefined && rawKept !== undefined && rawOmitted !== undefined
    && Math.round(rawKept) === keptSteps
    && Math.round(rawOmitted) === omitted
    && Math.round(rawStart) >= 0 && Math.round(rawEnd) >= Math.round(rawStart);
  return validUpstream
    ? { start: Math.round(rawStart as number), end: Math.round(rawEnd as number), kept: keptSteps, omitted, reason }
    : { start: fallbackStart, end: fallbackEnd, kept: keptSteps, omitted, reason };
}

/** v71：share_doc 回执里的飞书云文档链接 {url, title, token?} */
export { noteMetaOf, noteOpResultOf } from './workbench.notes';

export function shareDocResultOf(v: unknown): ShareDocResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const url: string = str(o.url).trim();
  if (!/^https?:\/\//iu.test(url)) return undefined;
  const title: string = clip(o.title, 120) || '飞书云文档';
  const token: string = clip(o.token, 128);
  return { url: url.slice(0, 1000), title, ...(token ? { token } : {}) };
}

/** v88：Covey 送上来的图片、文件编号（web_images 内容哈希、web_files 上传编号） */
const FETCHED_ID_RE = /^[0-9a-f]{16,64}$/u;

/** v88：artifact_fetch 回执里的产物内容，只留认得的四种（text / image / file / fallback）和各自的字段；文本按 UTF-8 字节超过
 * ARTIFACT_TEXT_MAX_BYTES 的、编号不对的、形状不对的返回 undefined，收回执时（workbench.sync.service.ts ack）据此把这条改成 failed 并说明。fallback 的原因不认识就当 unreadable，给人看的话照留 */
export function artifactFetchResultOf(v: unknown): ArtifactFetchResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const key: string = str(o.key);
  const size: number | undefined = finite(o.size);
  const base = {
    key: ARTIFACT_KEY_RE.test(key) ? key : '',
    name: str(o.name).trim().slice(0, 200),
    ext: str(o.ext).toLowerCase().slice(0, 32),
    ...(size !== undefined && size >= 0 ? { size: Math.round(size) } : {}),
  };
  const kind: string = str(o.kind);
  if (kind === 'text') {
    const text: string = str(o.text);
    const slice: string = str(o.slice);
    if (Buffer.byteLength(text, 'utf8') > ARTIFACT_TEXT_MAX_BYTES || !['full', 'head', 'tail'].includes(slice)) return undefined;
    const shown: number | undefined = finite(o.shown_bytes);
    return {
      ...base, kind, text, encoding: 'utf-8', truncated: o.truncated === true, slice: slice as 'full' | 'head' | 'tail',
      shown_bytes: shown !== undefined && shown >= 0 ? Math.round(shown) : Buffer.byteLength(text, 'utf8'),
    };
  }
  if (kind === 'image') {
    const id: string = str(o.image_id);
    if (!FETCHED_ID_RE.test(id)) return undefined;
    return { ...base, kind, image_id: id, w: Math.max(0, Math.round(finite(o.w) ?? 0)), h: Math.max(0, Math.round(finite(o.h) ?? 0)), mime: str(o.mime).slice(0, 128) };
  }
  if (kind === 'file') {
    const id: string = str(o.file_id);
    if (!FETCHED_ID_RE.test(id)) return undefined;
    return { ...base, kind, file_id: id, mime: str(o.mime).slice(0, 128) || 'application/octet-stream' };
  }
  if (kind === 'fallback') {
    const reason: string = str(o.reason);
    const known: ArtifactFallbackReason = (ARTIFACT_FALLBACK_REASONS as readonly string[]).includes(reason) ? (reason as ArtifactFallbackReason) : 'unreadable';
    return { ...base, kind, reason: known, message: str(o.message).trim().slice(0, 300) || '这个产物在网页上打不开，请在飞书云空间打开' };
  }
  return undefined;
}

/** v93：im_assist 回执的正文（摘要或草稿）、出错说明最多几个字 */
const IM_ASSIST_RESULT_TEXT_MAX_CHARS = 8000;
const IM_ASSIST_ERROR_TEXT_MAX_CHARS = 240;

/** v93：im_assist 回执里的辅助结果，只留认得的字段，字数按码点数（和 Bridge 用 Python len 数的一致）。
 * ok 不是布尔、mode 不认识、text 不是文字或超过 8000 字、ok 却没有正文的算形状不对，返回 undefined，
 * 收回执时（workbench.sync.service.ts ack）据此把这条改成 failed 并说明；可选字段（ms、truncated、used、error_code、error_text）
 * 形状不对或超长的整项丢掉，不截断 */
export function imAssistResultOf(v: unknown): ImAssistResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (typeof o.ok !== 'boolean' || !(IM_ASSIST_MODES as readonly unknown[]).includes(o.mode)) return undefined;
  if (o.text !== undefined && (typeof o.text !== 'string' || [...o.text].length > IM_ASSIST_RESULT_TEXT_MAX_CHARS)) return undefined;
  if (o.ok && !str(o.text).trim()) return undefined;
  const count = (x: unknown): number | undefined => (typeof x === 'number' && Number.isInteger(x) && x >= 0 ? x : undefined);
  const ms: number | undefined = count(o.ms);
  const used: number | undefined = count(o.used);
  const errorText: string = typeof o.error_text === 'string' && [...o.error_text].length <= IM_ASSIST_ERROR_TEXT_MAX_CHARS ? o.error_text : '';
  return {
    ok: o.ok,
    mode: o.mode as ImAssistMode,
    ...(typeof o.text === 'string' ? { text: o.text } : {}),
    ...(ms !== undefined ? { ms } : {}),
    ...(typeof o.truncated === 'boolean' ? { truncated: o.truncated } : {}),
    ...(used !== undefined ? { used } : {}),
    ...((IM_ASSIST_ERROR_CODES as readonly unknown[]).includes(o.error_code) ? { error_code: o.error_code as ImAssistErrorCode } : {}),
    ...(errorText ? { error_text: errorText } : {}),
  };
}

/** W50 B1：stuck_look 只读运行诊断回执（mode='topic' 或 'overview'）；形状不对返回 undefined */
export function stuckLookResultOf(v: unknown): StuckLookResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const mode: string = str(o.mode);
  const checkedAt: number = typeof o.checked_at === 'number' && Number.isFinite(o.checked_at) ? Math.floor(o.checked_at) : 0;
  if (mode === 'topic') {
    const verdict: string = str(o.verdict).trim();
    if (!verdict) return undefined;
    const lines: string[] = Array.isArray(o.lines)
      ? o.lines.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((x: string) => x.slice(0, 300)).slice(0, 20)
      : [];
    const processes: StuckLookProcess[] | undefined = Array.isArray(o.processes)
      ? o.processes
        .filter((x: unknown) => isObj(x))
        .slice(0, 12)
        .map((x: unknown): StuckLookProcess => {
          const d = obj(x);
          return {
            name: str(d.name).slice(0, 80),
            state: str(d.state).slice(0, 16),
            depth: typeof d.depth === 'number' && Number.isFinite(d.depth) ? Math.floor(d.depth) : 0,
            busy: d.busy === true,
          };
        })
      : undefined;
    const steps: StuckLookStep[] | undefined = Array.isArray(o.steps)
      ? o.steps
        .filter((x: unknown) => isObj(x))
        .slice(0, 10)
        .map((x: unknown): StuckLookStep => {
          const d = obj(x);
          return {
            at: typeof d.at === 'number' && Number.isFinite(d.at) ? Math.floor(d.at) : 0,
            did: str(d.did).slice(0, 200),
          };
        })
      : undefined;
    const jobId: number | string | null = typeof o.job_id === 'number' || typeof o.job_id === 'string' ? o.job_id : null;
    const prog = progressOf(o.progress);
    return {
      mode: 'topic',
      job_id: jobId,
      status: str(o.status).slice(0, 40),
      ...(o.ended === true ? { ended: true } : {}),
      verdict: verdict.slice(0, 600),
      lines,
      ...(prog ? { progress: prog } : {}),
      ...(typeof o.quiet_seconds === 'number' && Number.isFinite(o.quiet_seconds) ? { quiet_seconds: Math.max(0, Math.floor(o.quiet_seconds)) } : o.quiet_seconds === null ? { quiet_seconds: null } : {}),
      ...(typeof o.runner === 'boolean' ? { runner: o.runner } : {}),
      ...(typeof o.detached === 'boolean' ? { detached: o.detached } : {}),
      ...(processes ? { processes } : {}),
      ...(typeof o.process_count === 'number' && Number.isFinite(o.process_count) ? { process_count: Math.max(0, Math.floor(o.process_count)) } : {}),
      ...(typeof o.log_quiet === 'number' && Number.isFinite(o.log_quiet) ? { log_quiet: Math.max(0, o.log_quiet) } : o.log_quiet === null ? { log_quiet: null } : {}),
      ...(steps ? { steps } : {}),
      checked_at: checkedAt,
    };
  }
  if (mode === 'overview') {
    const rawItems: unknown[] = Array.isArray(o.items) ? o.items : [];
    const items: StuckLookOverviewItem[] = [];
    for (const raw of rawItems.slice(0, 100)) {
      if (!isObj(raw)) continue;
      const d = obj(raw);
      const jobId: number | string | null = typeof d.job_id === 'number' || typeof d.job_id === 'string' ? d.job_id : null;
      const item: StuckLookOverviewItem = {
        job_id: jobId,
        key: str(d.key).slice(0, 160),
        topic_id: str(d.topic_id).slice(0, 128),
        status: str(d.status).slice(0, 40),
        phase: str(d.phase).slice(0, 200),
        elapsed_seconds: typeof d.elapsed_seconds === 'number' && Number.isFinite(d.elapsed_seconds) ? Math.max(0, Math.floor(d.elapsed_seconds)) : 0,
        quiet_seconds: typeof d.quiet_seconds === 'number' && Number.isFinite(d.quiet_seconds) ? Math.max(0, Math.floor(d.quiet_seconds)) : null,
        last_activity_at: typeof d.last_activity_at === 'number' && Number.isFinite(d.last_activity_at) ? d.last_activity_at : null,
        last_activity: str(d.last_activity).slice(0, 200),
        maybe_stuck: d.maybe_stuck === true,
        runner_alive: typeof d.runner_alive === 'boolean' ? d.runner_alive : null,
      };
      if (isObj(d.command)) {
        const c = obj(d.command);
        item.command = {
          since: typeof c.since === 'number' && Number.isFinite(c.since) ? c.since : null,
          seconds: typeof c.seconds === 'number' && Number.isFinite(c.seconds) ? Math.max(0, Math.floor(c.seconds)) : 0,
          long: c.long === true,
        };
      }
      items.push(item);
    }
    const nn = (x: unknown): number => (typeof x === 'number' && Number.isFinite(x) ? Math.max(0, Math.floor(x)) : 0);
    return {
      mode: 'overview',
      checked_at: checkedAt,
      stuck_after: nn(o.stuck_after),
      running_count: nn(o.running_count),
      maybe_stuck_count: nn(o.maybe_stuck_count),
      command_silent_count: nn(o.command_silent_count),
      over_24h_count: nn(o.over_24h_count),
      items,
    };
  }
  return undefined;
}

/** @-model 受邀子 Agent 卡片透传清洗 */
export function subagentsOf(v: unknown): SubagentCard[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: SubagentCard[] = [];
  for (const raw of v.slice(0, 20)) {
    if (!isObj(raw)) continue;
    const d = obj(raw);
    const tid: string = str(d.thread_id).trim();
    if (!tid) continue;
    const card: SubagentCard = { thread_id: tid.slice(0, 128) };
    if (typeof d.topic_id === 'string' && d.topic_id) card.topic_id = d.topic_id.slice(0, 128);
    if (typeof d.parent_topic_id === 'string' && d.parent_topic_id) card.parent_topic_id = d.parent_topic_id.slice(0, 128);
    if (typeof d.parent_job_id === 'number' || typeof d.parent_job_id === 'string') card.parent_job_id = d.parent_job_id;
    if (typeof d.model === 'string' && d.model) card.model = d.model.slice(0, 120);
    if (typeof d.model_name === 'string' && d.model_name) card.model_name = d.model_name.slice(0, 120);
    if (typeof d.harness === 'string' && d.harness) card.harness = d.harness.slice(0, 40);
    if (typeof d.role === 'string' && d.role) card.role = d.role.slice(0, 80);
    if (typeof d.label === 'string' && d.label) card.label = d.label.slice(0, 120);
    if (typeof d.title === 'string' && d.title) card.title = d.title.slice(0, 200);
    if (typeof d.status === 'string' && d.status) card.status = d.status.slice(0, 40);
    if (typeof d.summary === 'string' && d.summary) card.summary = d.summary.slice(0, 400);
    if (typeof d.prompt === 'string' && d.prompt) card.prompt = d.prompt.slice(0, 300);
    if (typeof d.steps === 'number' && Number.isFinite(d.steps)) card.steps = Math.max(0, Math.floor(d.steps));
    if (typeof d.started_at === 'number' && Number.isFinite(d.started_at)) card.started_at = d.started_at;
    if (typeof d.updated_at === 'number' && Number.isFinite(d.updated_at)) card.updated_at = d.updated_at;
    if (typeof d.ended_at === 'number' && Number.isFinite(d.ended_at)) card.ended_at = d.ended_at;
    if (typeof d.source === 'string' && d.source) card.source = d.source.slice(0, 40);
    out.push(card);
  }
  return out.length ? out : undefined;
}

/** v70：steps_fetch 回执里的完整执行过程 {steps, total_steps, progress_notes?, complete?, window?, notice?}；形状不对返回 undefined */
export function stepsFetchResultOf(v: unknown): StepsFetchPayload | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const rawSteps: unknown[] = Array.isArray(o.steps) ? o.steps : [];
  const steps: StepView[] = [];
  for (const item of rawSteps.slice(-STEPS_FETCH_MAX)) {
    if (!isObj(item)) continue;
    const d: Record<string, unknown> = obj(item);
    const label: string = unescapeHtml(str(d.label)).slice(0, 200);
    if (!label) continue;
    const st: number | undefined = finite(d.started_at);
    const en: number | undefined = finite(d.ended_at);
    const id: string = str(d.id).trim().slice(0, 80);
    const detail: string = str(d.detail).slice(0, 600);
    steps.push({
      ...(id ? { id } : {}),
      kind: str(d.kind, 'other').slice(0, 32),
      label,
      ...(detail ? { detail } : {}),
      started_at: st !== undefined && st > 0 ? st : null,
      ended_at: en !== undefined && en > 0 ? en : null,
      status: str(d.status, 'done').slice(0, 24),
    });
  }
  const notes: TurnProgressNote[] | undefined = progressNotesOf(o.progress_notes, STEPS_FETCH_NOTES_MAX);
  if (!steps.length && !notes?.length) return undefined;
  const rawTotal: number | undefined = finite(o.total_steps);
  const totalSteps: number = Math.max(
    steps.length,
    rawSteps.length,
    rawTotal !== undefined && rawTotal >= 0 ? Math.round(rawTotal) : 0,
  );
  const rawExceeded: boolean = rawSteps.length > STEPS_FETCH_MAX;
  const truncated: boolean = rawExceeded || totalSteps > steps.length || o.complete === false;
  if (truncated) {
    const win: StepsFetchWindow = stepsWindowOf(o.window, totalSteps, steps.length, rawExceeded ? 'max_steps' : undefined);
    const upstreamNotice: string = !rawExceeded ? clip(o.notice, 240) : '';
    const notice: string = upstreamNotice || stepsWindowNotice(totalSteps, steps.length, win.reason);
    return {
      steps,
      total_steps: totalSteps,
      ...(notes ? { progress_notes: notes } : {}),
      complete: false,
      window: win,
      notice,
    };
  }
  return {
    steps,
    total_steps: totalSteps,
    ...(notes ? { progress_notes: notes } : {}),
    ...(typeof o.complete === 'boolean' ? { complete: o.complete } : {}),
  };
}

/** 回执里的步骤载荷超过单次体积上限时，做尾窗口裁剪并确保 JSON UTF-8 字节严格落在 maxBytes 内；非步骤对象返回 null */
export function windowStepsPayload(raw: Record<string, unknown>, maxBytes: number): { data: StepsFetchPayload; message: string } | null {
  if (!Array.isArray(raw.steps)) return null;
  const base: StepsFetchPayload | undefined = stepsFetchResultOf(raw);
  if (!base) return null;
  const budget: number = Math.max(4096, Math.floor(maxBytes));
  const totalSteps: number = base.total_steps;
  let steps: StepView[] = [...base.steps];
  let notes: TurnProgressNote[] = base.progress_notes ? [...base.progress_notes] : [];
  const build = (curSteps: StepView[], curNotes: TurnProgressNote[]): StepsFetchPayload => {
    const kept: number = curSteps.length;
    const omitted: number = Math.max(0, totalSteps - kept);
    const win: StepsFetchWindow = {
      start: kept > 0 ? Math.max(1, totalSteps - kept + 1) : 0,
      end: kept > 0 ? totalSteps : 0,
      kept,
      omitted,
      reason: 'max_bytes',
    };
    const notice: string = stepsWindowNotice(totalSteps, kept, 'max_bytes');
    return {
      steps: curSteps,
      total_steps: totalSteps,
      ...(curNotes.length ? { progress_notes: curNotes } : {}),
      complete: false,
      window: win,
      notice,
    };
  };
  const byteLen = (p: StepsFetchPayload): number => Buffer.byteLength(JSON.stringify(p), 'utf8');
  let payload: StepsFetchPayload = build(steps, notes);
  if (byteLen(payload) > budget) {
    // 进展说明最多占四分之一预算，优先把空间留给最近步骤
    const notesCap: number = Math.floor(budget / 4);
    while (notes.length > 0 && Buffer.byteLength(JSON.stringify(notes), 'utf8') > notesCap) {
      notes.shift();
    }
    let lo = 0;
    let hi = steps.length;
    while (lo < hi) {
      const mid: number = Math.ceil((lo + hi) / 2);
      if (byteLen(build(steps.slice(steps.length - mid), notes)) <= budget) lo = mid;
      else hi = mid - 1;
    }
    steps = lo > 0 ? steps.slice(steps.length - lo) : [];
    if (!steps.length && base.steps.length > 0) {
      const { detail: _drop, ...slimLast } = base.steps[base.steps.length - 1];
      const oneStep: StepView[] = [slimLast];
      while (notes.length > 0 && byteLen(build(oneStep, notes)) > budget) {
        notes.shift();
      }
      if (byteLen(build(oneStep, notes)) <= budget) steps = oneStep;
    }
    payload = build(steps, notes);
    while (notes.length > 0 && byteLen(payload) > budget) {
      notes.shift();
      payload = build(steps, notes);
    }
    if (byteLen(payload) > budget) return null;
  }
  return { data: payload, message: payload.notice || stepsWindowNotice(totalSteps, payload.steps.length, 'max_bytes') };
}

const QUEUED_JOBS_MAX = 20;
const QUEUED_TEXT_MAX = 4000;
const QUEUED_ATTACHMENTS_MAX = 6;

/** v72/v75：话题排在运行中任务后面的待执行消息列表（取队头）；形状不对或为空时返回 undefined */
export function queuedJobsOf(v: unknown): QueuedJobView[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: QueuedJobView[] = [];
  for (const item of v.slice(0, QUEUED_JOBS_MAX)) {
    if (!isObj(item)) continue;
    const o: Record<string, unknown> = obj(item);
    const jobId: string = typeof o.job_id === 'number' && Number.isInteger(o.job_id) ? String(o.job_id) : str(o.job_id).trim();
    const rawText: string = str(o.text).trim();
    const cut: boolean = rawText.length > QUEUED_TEXT_MAX;
    const text: string = cut ? `${rawText.slice(0, QUEUED_TEXT_MAX - 1).trimEnd()}…` : rawText;
    if (!/^[1-9]\d{0,11}$/u.test(jobId) || !text) continue;
    const atVal: number | undefined = finite(o.created_at);
    const atts: string[] = Array.isArray(o.attachments)
      ? o.attachments.map((a: unknown) => str(a).trim().slice(0, 200)).filter(Boolean).slice(0, QUEUED_ATTACHMENTS_MAX)
      : [];
    out.push({
      job_id: jobId,
      message_id: str(o.message_id).trim().slice(0, 128),
      text,
      created_at: atVal !== undefined && atVal > 0 ? atVal : 0,
      ...(o.truncated === true || cut ? { truncated: true as const } : {}),
      ...(atts.length ? { attachments: atts } : {}),
      ...(o.body_empty === true ? { body_empty: true as const } : {}),
    });
  }
  return out.length ? out : undefined;
}

/** v68：负责人没对外汇报的唤醒轮（event 行）的 wake：为什么醒、调度记录原文；不是对象就没有 */
export function wakeOf(v: unknown): TurnWake | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  return { why: str(o.why), text: str(o.text) };
}

const HANDOVER_PHASES = new Set<TurnHandoverPhase>(['queued', 'running', 'waiting_user', 'done', 'failed']);

/** 转交状态回执（event 行）的 handover：{ target, phase }；形状不对就没有 */
export function handoverOf(v: unknown): TurnHandover | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const target = o.target === 'lead' ? 'lead' : o.target === 'butler' ? 'butler' : null;
  const phase = typeof o.phase === 'string' && HANDOVER_PHASES.has(o.phase as TurnHandoverPhase)
    ? (o.phase as TurnHandoverPhase)
    : null;
  return target && phase ? { target, phase } : undefined;
}

const QUOTE_TEXT_MAX = 8000;
const QUOTE_LABEL_MAX = 40;

/** 一轮附带的引用或转发内容 {label?, text}；形状不对或正文为空时返回 undefined */
export function quoteOf(v: unknown): TurnQuote | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const text: string = str(o.text).trim().slice(0, QUOTE_TEXT_MAX);
  if (!text) return undefined;
  const label: string = Array.from(str(o.label).trim()).slice(0, QUOTE_LABEL_MAX).join('');
  return { ...(label ? { label } : {}), text };
}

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
  // v41：下一步、在等用户答什么（专项「简报」的 session 行用）
  const next: string = clip(d.next_step, 120);
  if (next) p.next_step = next;
  const waiting: string = clip(d.waiting, 160);
  if (waiting) p.waiting = waiting;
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

/** v100：回答这一轮随回答带的附件摘要行（“附件：图片 1 张、文件 1 个”），一回答一行，留几行防坏数据；不是字符串数组或全空就没有 */
export function turnAttachmentsOf(v: unknown): string[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: string[] = v.map((a: unknown) => str(a).trim().slice(0, 200)).filter(Boolean).slice(0, 4);
  return out.length ? out : undefined;
}

/** 按钮的 key：没成功的一轮能做的，加上排着自动重试时的“停止自动重试”与备用池“用备用模型接着做” */
const BUTTONS: readonly FailureButton[] = [...FAILURE_ACTIONS, 'stop_auto_retry', 'backup'];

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
  const backup: TurnFailureBackup | undefined = failureBackupOf(d.backup);
  if (backup) out.backup = backup;
  return out;
}

/** 干活话题备用池给这一轮的备用模型建议：必须包含 harness、model 与 action='backup'，否则当没有 */
function failureBackupOf(v: unknown): TurnFailureBackup | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const harness: string = str(d.harness).trim();
  const model: string = str(d.model).trim();
  if (!harness || !model || d.action !== 'backup') return undefined;
  const effort: string = str(d.effort).trim();
  const label: string = clip(d.label, 120) || `${harness} · ${model}`;
  return { harness, model, effort, label, action: 'backup' };
}

function workerFailoverRouteOf(v: unknown): TopicWorkerFailoverRoute | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const harness: string = str(d.harness).trim();
  if (!harness) return undefined;
  const model: string = str(d.model).trim();
  const effort: string = str(d.effort).trim();
  const label: string = clip(d.label, 120) || (model ? `${harness} · ${model}` : harness);
  return { harness, model, ...(effort ? { effort } : {}), label };
}

/** 话题条目上的干活话题备用池激活态：切回或换配置后为空，形状不对就当没有 */
export function workerFailoverOf(v: unknown): TopicWorkerFailover | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const from: TopicWorkerFailoverRoute | undefined = workerFailoverRouteOf(d.from);
  const to: TopicWorkerFailoverRoute | undefined = workerFailoverRouteOf(d.to);
  if (!from || !to) return undefined;
  const rawJob: unknown = d.job_id;
  const jobId: number | string | null = typeof rawJob === 'number' && Number.isInteger(rawJob) && rawJob > 0
    ? rawJob
    : /^\d{1,12}$/u.test(str(rawJob).trim())
      ? str(rawJob).trim()
      : null;
  return {
    from,
    to,
    reason: clip(d.reason, 40),
    reason_words: clip(d.reason_words, 40),
    auto: d.auto === true,
    at: moment(d.at),
    job_id: jobId,
  };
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
  const kind: string = str(d.kind).slice(0, 40);
  const now: 'retry' | 'continue' | null = d.now === 'continue'
    ? 'continue'
    : d.now === 'retry'
      ? 'retry'
      : kind === 'policy_retry' || d.now === null
        ? null
        : 'retry';
  return {
    state: 'pending',
    at: moment(d.at),
    attempt: whole(d.attempt),
    total: whole(d.total),
    kind,
    now,
  };
}

/** v20：话题现在的配置。model、workspace 必须有；别的缺了按空串、direct、off 补，页面按它预选换配置面板 */
export function configOf(v: unknown): TopicConfig | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const model: string = str(d.model).trim();
  const workspace: string = str(d.workspace).trim();
  if (!model || !workspace) return undefined;
  let pendingSwitch: TopicConfig['pending_switch'];
  if (isObj(d.pending_switch)) {
    const ps: Record<string, unknown> = obj(d.pending_switch);
    const label: string = clip(ps.label, 120);
    if (label) {
      pendingSwitch = {
        label,
        ...(typeof ps.at === 'number' && Number.isFinite(ps.at) ? { at: ps.at } : {}),
        ...(typeof ps.force === 'boolean' ? { force: ps.force } : {}),
      };
    }
  }
  return {
    model,
    effort: str(d.effort),
    work_mode: str(d.work_mode),
    workspace,
    run_mode: d.run_mode === 'worktree' ? 'worktree' : 'direct',
    ...(pendingSwitch ? { pending_switch: pendingSwitch } : {}),
  };
}

/* ---- v34：到点回来看、代发草稿、完成标准与改动；形状不对就当没有 ---- */
const clip = (v: unknown, n: number): string => Array.from(str(v).trim()).slice(0, n).join('');

const REPOS_MAX = 20;

/** v43：话题用到的仓库 [{name, mode, worktree_tail?, branch?, rules_read}]；形状不对或为空时返回 undefined */
export function reposOf(v: unknown): TopicRepo[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: TopicRepo[] = [];
  for (const item of v) {
    if (!isObj(item)) continue;
    const d: Record<string, unknown> = obj(item);
    const name: string = clip(d.name, 64);
    if (!name) continue;
    const worktreeTail: string = clip(d.worktree_tail, 120);
    const branch: string = clip(d.branch, 120);
    out.push({
      name,
      mode: d.mode === 'write' ? 'write' : 'read',
      ...(worktreeTail ? { worktree_tail: worktreeTail } : {}),
      ...(branch ? { branch } : {}),
      rules_read: d.rules_read === true,
    });
    if (out.length >= REPOS_MAX) break;
  }
  return out.length ? out : undefined;
}

/** 话题的定时回看 {at, what, set_at?, running?, look?, round?, check?, hit?, note?}：at 是正数秒；set_at 是正数秒（v35，取消时核对）；running 只认 true（Covey 正在回看） */
export function revisitOf(v: unknown): TopicRevisit | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const at: number | undefined = finite(d.at);
  if (at === undefined || at <= 0) return undefined;
  const setAt: number | undefined = finite(d.set_at);
  const what: string = clip(d.what, 200);
  const look: string = clip(d.look, 200);
  const roundRaw: number | undefined = finite(d.round);
  const note: string = clip(d.note, 120);
  let check: TopicRevisitCheck | undefined;
  if (isObj(d.check)) {
    const c: Record<string, unknown> = obj(d.check);
    const runText: string = clip(c.run_text, 160);
    const everyRaw: number | undefined = finite(c.every);
    if (runText && everyRaw !== undefined && everyRaw >= 1) {
      const nextAt: number | undefined = finite(c.next_at);
      const runsRaw: number | undefined = finite(c.runs);
      const errRaw: number | undefined = finite(c.errors);
      let last: TopicRevisitCheck['last'];
      if (isObj(c.last)) {
        const l: Record<string, unknown> = obj(c.last);
        const lat: number | undefined = finite(l.at);
        if (lat !== undefined && lat > 0) {
          last = { at: lat, found: clip(l.found, 20), said: clip(l.said, 120) };
        }
      }
      check = {
        every: Math.floor(everyRaw),
        when: c.when === 'changed' ? 'changed' : 'ok',
        run_text: runText,
        ...(nextAt !== undefined && nextAt > 0 ? { next_at: nextAt } : {}),
        runs: runsRaw !== undefined && runsRaw >= 0 ? Math.floor(runsRaw) : 0,
        errors: errRaw !== undefined && errRaw >= 0 ? Math.floor(errRaw) : 0,
        ...(last ? { last } : {}),
      };
    }
  }
  let hit: TopicRevisitHit | undefined;
  if (isObj(d.hit)) {
    const h: Record<string, unknown> = obj(d.hit);
    const why: string = clip(h.why, 24);
    if (why) {
      const hat: number | undefined = finite(h.at);
      hit = {
        ...(hat !== undefined && hat > 0 ? { at: hat } : {}),
        why,
        said: clip(h.said, 120),
      };
    }
  }
  return {
    at,
    what,
    ...(look && look !== what ? { look } : {}),
    ...(roundRaw !== undefined && Number.isInteger(roundRaw) && roundRaw >= 1 ? { round: roundRaw } : {}),
    ...(check ? { check } : {}),
    ...(hit ? { hit } : {}),
    ...(note ? { note } : {}),
    ...(setAt !== undefined && setAt > 0 ? { set_at: setAt } : {}),
    ...(d.running === true ? { running: true } : {}),
  };
}

const BG_ID_RE = /^bg-[0-9a-f]{6,16}$/u;
const BG_STATES: readonly BgCommandState[] = ['running', 'exited', 'abnormal', 'stopped'];
const BG_MAX = 20;

/** v77：话题活跃长命令列表；只留认得的字段，外部 watch 与已结束条目强制 can_stop=false */
export function bgCommandsOf(v: unknown): TopicBgCommand[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: TopicBgCommand[] = [];
  for (const raw of v) {
    if (!isObj(raw)) continue;
    const d: Record<string, unknown> = obj(raw);
    const id: string = clip(d.id, 32);
    if (!BG_ID_RE.test(id)) continue;
    const kind: BgCommandKind | null = d.kind === 'managed' || d.kind === 'watch' ? d.kind : null;
    if (!kind) continue;
    const state: BgCommandState | null = typeof d.state === 'string' && (BG_STATES as readonly string[]).includes(d.state) ? d.state as BgCommandState : null;
    if (!state) continue;
    const startedAt: number | undefined = finite(d.started_at);
    if (startedAt === undefined || startedAt <= 0) continue;
    const actRaw: Record<string, unknown> = isObj(d.log_activity) ? obj(d.log_activity) : {};
    const exists: boolean = actRaw.exists === true;
    const sizeBytes: number | undefined = finite(actRaw.size_bytes);
    const mtime: number | undefined = finite(actRaw.mtime);
    const logActivity: BgLogActivity = exists
      ? {
        exists: true,
        ...(sizeBytes !== undefined && sizeBytes >= 0 ? { size_bytes: Math.floor(sizeBytes) } : {}),
        ...(mtime !== undefined && mtime > 0 ? { mtime } : {}),
      }
      : { exists: false };
    const endedAt: number | undefined = finite(d.ended_at);
    const rc: number | undefined = finite(d.rc);
    const endReason: string = clip(d.end_reason, 40);
    const hookSecs: number | undefined = finite(d.timeout_hook_seconds);
    const hookCnt: number | undefined = finite(d.hook_count);
    const lastHook: number | undefined = finite(d.last_hook_at);
    const dueHook: number | undefined = finite(d.hook_due_at);
    out.push({
      id,
      kind,
      label: clip(d.label, 80),
      command: clip(d.command, 160),
      log_path: clip(d.log_path, 260),
      log_activity: logActivity,
      started_at: startedAt,
      ...(endedAt !== undefined && endedAt > 0 ? { ended_at: endedAt } : {}),
      state,
      ...(rc !== undefined && Number.isInteger(rc) ? { rc } : {}),
      ...(endReason ? { end_reason: endReason } : {}),
      ...(hookSecs !== undefined && hookSecs > 0 ? { timeout_hook_seconds: Math.floor(hookSecs) } : {}),
      ...(hookCnt !== undefined && hookCnt > 0 ? { hook_count: Math.floor(hookCnt) } : {}),
      ...(lastHook !== undefined && lastHook > 0 ? { last_hook_at: lastHook } : {}),
      ...(dueHook !== undefined && dueHook > 0 ? { hook_due_at: dueHook } : {}),
      can_stop: d.can_stop === true && kind === 'managed' && state === 'running',
    });
    if (out.length >= BG_MAX) break;
  }
  return out.length ? out : undefined;
}

const SCHED_ID_RE = /^[0-9a-f]{8}$/u;
const BOUND_SCHEDULES_MAX = 8;

/** 绑定到本话题或近期驱动过本话题的周期任务轻量列表 */
export function boundSchedulesOf(v: unknown): TopicBoundSchedule[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: TopicBoundSchedule[] = [];
  for (const raw of v) {
    if (!isObj(raw)) continue;
    const d: Record<string, unknown> = obj(raw);
    const id: string = clip(d.id, 16);
    if (!SCHED_ID_RE.test(id)) continue;
    const title: string = clip(d.title, 60);
    if (!title) continue;
    const enabled: boolean = d.enabled === true;
    const nextRaw: number | undefined = finite(d.next_at);
    const nextAt: number | null = enabled && nextRaw !== undefined && nextRaw > 0 ? nextRaw : null;
    const pausedWhy: string = clip(d.paused_why, 120);
    out.push({
      id,
      title,
      rule_text: clip(d.rule_text, 80),
      enabled,
      next_at: nextAt,
      ...(d.running === true ? { running: true } : {}),
      ...(pausedWhy ? { paused_why: pausedWhy } : {}),
    });
    if (out.length >= BOUND_SCHEDULES_MAX) break;
  }
  return out.length ? out : undefined;
}

/** 一轮的结构化自动拉起元数据 {kind, summary?, detail?} */
export function autoWakeOf(v: unknown): TurnAutoWake | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const kind: string = str(d.kind);
  if (!(AUTO_WAKE_KINDS as readonly string[]).includes(kind)) return undefined;
  const summary: string = clip(d.summary, 120);
  const detail: string = clip(d.detail, 600);
  return {
    kind: kind as AutoWakeKind,
    ...(summary ? { summary } : {}),
    ...(detail ? { detail } : {}),
  };
}

const SESSION_MODES: readonly string[] = ['compact', 'rebuild', 'window'];
const SESSION_WHAT: readonly string[] = ['compact', 'rebuild', 'none'];
const SESSION_WHEN: readonly string[] = ['now', 'idle', 'before_turn', 'after_turn', ''];
const BREAKDOWN_KEYS: readonly string[] = ['tools', 'chat', 'system', 'rules', 'thinking'];

function sessionMetricsOf(v: unknown): SessionMetrics | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const out: SessionMetrics = {};
  const hit: number | undefined = finite(d.cache_hit);
  if (hit !== undefined && hit >= 0 && hit <= 100) out.cache_hit = Math.round(hit * 10) / 10;
  const delta: number | undefined = finite(d.delta);
  if (delta !== undefined) out.delta = Math.round(delta);
  const total: number = Math.round(finite(d.session_total) ?? 0);
  if (total > 0) out.session_total = total;
  const mem: number = Math.round(finite(d.memory_count) ?? 0);
  if (mem > 0) out.memory_count = mem;
  return Object.keys(out).length ? out : undefined;
}

function sessionBreakdownOf(v: unknown): SessionBreakdown | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const total: number = Math.round(finite(d.total) ?? 0);
  if (total <= 0 || !Array.isArray(d.items)) return undefined;
  const items: SessionBreakdownItem[] = [];
  const seen = new Set<string>();
  for (const raw of d.items.slice(0, 6)) {
    if (!isObj(raw)) continue;
    const r: Record<string, unknown> = obj(raw);
    const key: string = str(r.key);
    const tok: number = Math.round(finite(r.tokens) ?? 0);
    const pct: number | undefined = finite(r.pct);
    if (!BREAKDOWN_KEYS.includes(key) || seen.has(key) || tok <= 0 || pct === undefined || pct < 0 || pct > 100) continue;
    seen.add(key);
    items.push({
      key: key as BreakdownKey,
      tokens: tok,
      pct: Math.round(pct),
      ...(r.residual === true ? { residual: true } : {}),
    });
  }
  return items.length ? { estimated: true, total, items } : undefined;
}

/** v47 / v74 会话状态：形状不对（没有合法 mode、next）就不带；数都要是非负有限数，时刻没有就是 null */
export function sessionOf(v: unknown): SessionHealth | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const n: Record<string, unknown> = obj(d.next);
  if (!SESSION_MODES.includes(str(d.mode)) || !isObj(d.next) || !SESSION_WHAT.includes(str(n.what)) || !SESSION_WHEN.includes(str(n.when))) {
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
  const win: number = count(d.window);
  const reset: number = count(d.idle_reset);
  const metrics: SessionMetrics | undefined = sessionMetricsOf(d.metrics);
  const breakdown: SessionBreakdown | undefined = sessionBreakdownOf(d.breakdown);
  return {
    mode: d.mode as SessionHealth['mode'], threshold: count(d.threshold), turns: count(d.turns), started_at: at(d.started_at), started_why: clip(d.started_why, 24),
    compactions: count(d.compactions), compacted_at: at(d.compacted_at), tokens: tokens > 0 ? tokens : null, ended_at: at(d.ended_at),
    ...(win > 0 ? { window: win } : {}),
    ...(reset > 0 ? { idle_reset: reset } : {}),
    ...(metrics ? { metrics } : {}),
    ...(breakdown ? { breakdown } : {}),
    next,
  };
}

/** v61 话题所在的群：key 要像 c_ 加十六进制，space 只认三种，链接只认飞书的 applink（https） */
export function chatOf(v: unknown): TopicChat | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const key: string = str(d.key);
  const space: unknown = d.space;
  if (!/^c_[0-9a-f]{6,32}$/u.test(key) || (space !== 'team' && space !== 'external' && space !== 'personal')) return undefined;
  const link: string = str(d.open_url).trim();
  return {
    key, space, name: clip(d.name, 100),
    ...(/^https:\/\//u.test(link) ? { open_url: link.slice(0, 500) } : {}),
    ...(d.left === true ? { left: true } : {}),
  };
}

/** v61 群里的话题谁开的：owner 或 member（member 带名字，最多 40 字） */
export function starterOf(v: unknown): TopicStarter | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  if (d.by === 'owner') return { by: 'owner' };
  if (d.by === 'member') return { by: 'member', name: clip(d.name, 40) };
  return undefined;
}

/** v61 网页对这个话题能做的操作：字符串数组，每个不超过 40 字，最多 40 个；不是数组就当没给（都能做） */
export function opsOf(v: unknown): string[] | undefined {
  if (!Array.isArray(v)) return undefined;
  return v.filter((x: unknown): x is string => typeof x === 'string' && x.length > 0 && x.length <= 40).slice(0, 40);
}

/** v95 插件会话里开的直答话题：那个会话的名字（最多 120 字）；不是对象就当没给 */
export function outsideOf(v: unknown): { title: string } | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined;
  return { title: Array.from(str((v as Record<string, unknown>).title)).slice(0, 120).join('') };
}

/** v62 话题的 Harness 能做什么：只留 HARNESS_ACTIONS 里认得的键（新 Covey 多出来的新功能这一版不认，不画），去重、照原顺序；
 * 不是数组就当没给（旧 Covey，网页照旧不提示） */
export function harnessActionsOf(v: unknown): HarnessAction[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const known: ReadonlySet<string> = new Set<string>(HARNESS_ACTIONS);
  return [...new Set(v.filter((x: unknown): x is HarnessAction => typeof x === 'string' && known.has(x)))];
}

const OWNER_SEND_KNOWN_STATES: ReadonlySet<string> = new Set([...OWNER_SEND_STATES, 'waiting', 'failed']);
const DRAFT_DIGEST_RE = /^[0-9a-f]{12}$/u;

function ownerSendRecipientOf(v: unknown): OwnerSendRecipient | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const name: string = clip(d.name, 80);
  const department: string = clip(d.department, 120);
  const email: string = clip(d.email, 160);
  if (!name && !department && !email) return undefined;
  return {
    ...(name ? { name } : {}),
    ...(department ? { department } : {}),
    ...(email ? { email } : {}),
  };
}

function ownerSendCandidatesOf(v: unknown): OwnerSendCandidate[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: OwnerSendCandidate[] = [];
  for (let i = 0; i < v.length && out.length < OWNER_SEND_PICKS_MAX; i += 1) {
    if (!isObj(v[i])) continue;
    const d: Record<string, unknown> = obj(v[i]);
    const name: string = clip(d.name, 80);
    const department: string = clip(d.department, 120);
    const email: string = clip(d.email, 160);
    if (!name && !email) continue;
    const idxRaw: number | undefined = finite(d.index);
    const index: number = idxRaw !== undefined && Number.isInteger(idxRaw) && idxRaw >= 0 && idxRaw < OWNER_SEND_PICKS_MAX
      ? idxRaw
      : i;
    out.push({
      index,
      name,
      ...(department ? { department } : {}),
      ...(email ? { email } : {}),
    });
  }
  return out.length ? out : undefined;
}

/** 等你确认的代发草稿（v34 / v79）：保留旧字段并透传 v79 完整确认字段，链接只认 https；最多 5 条 */
/** 平台上的会话或人的编号：1..128 个可见 ASCII 字符，不带空白 */
const PLATFORM_ID_RE = /^[\x21-\x7e]{1,128}$/u;

export function ownerSendOf(v: unknown): OwnerSendDraft[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: OwnerSendDraft[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const id: string = clip(d.id, 64);
    if (!id) continue;
    const link: string = str(d.link).trim();
    const at: number | undefined = finite(d.created_at);
    const updatedAt: number | undefined = finite(d.updated_at);
    const rawState: string = clip(d.state, 20);
    const state: OwnerSendState = OWNER_SEND_KNOWN_STATES.has(rawState) ? (rawState as OwnerSendState) : 'waiting';
    const toKind: 'p2p' | 'group' | undefined = d.to_kind === 'p2p' || d.to_kind === 'group' ? d.to_kind : undefined;
    const recipient: OwnerSendRecipient | undefined = ownerSendRecipientOf(d.recipient);
    const why: string = clip(d.why, 200);
    const text: string = typeof d.text === 'string' ? clip(d.text, OWNER_SEND_TEXT_MAX) : '';
    const digestRaw: string = str(d.digest).trim();
    const digest: string = DRAFT_DIGEST_RE.test(digestRaw) ? digestRaw : '';
    const reason: string = clip(d.reason, 300);
    const candidates: OwnerSendCandidate[] | undefined = ownerSendCandidatesOf(d.candidates);
    const placeholders: string[] | undefined = Array.isArray(d.placeholders)
      ? d.placeholders.map((p: unknown) => clip(p, 60)).filter(Boolean).slice(0, 10)
      : undefined;
    // v95：收件会话和收件人在平台上的编号，聊天区拿它认出当前会话的草稿；不像编号的不收
    const targetChat: string = str(d.target_chat_id).trim();
    const targetOpen: string = str(d.target_open_id).trim();
    out.push({
      id,
      to: clip(d.to, 60),
      state,
      preview: clip(d.preview, 120),
      created_at: at !== undefined && at > 0 ? at : null,
      ...(/^https:\/\/[^\s]+$/u.test(link) ? { link: link.slice(0, 500) } : {}),
      ...(toKind ? { to_kind: toKind } : {}),
      ...(recipient ? { recipient } : {}),
      ...(why ? { why } : {}),
      ...(text ? { text } : {}),
      ...(digest ? { digest } : {}),
      ...(reason ? { reason } : {}),
      ...(candidates ? { candidates } : {}),
      ...(placeholders?.length ? { placeholders } : {}),
      ...(updatedAt !== undefined && updatedAt > 0 ? { updated_at: updatedAt } : {}),
      ...(PLATFORM_ID_RE.test(targetChat) ? { target_chat_id: targetChat } : {}),
      ...(PLATFORM_ID_RE.test(targetOpen) ? { target_open_id: targetOpen } : {}),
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

/** 话题统一派生视图（web_collect.py topic_view）：tone 与 group 合法才收，旧数据未推时返 undefined 由上层同口径回退 */
export function topicViewOf(v: unknown): TopicView | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  if (!isCanonicalTone(d.tone) || !isTopicViewGroup(d.group)) return undefined;
  const rawTone: string | undefined = isCanonicalTone(d.raw_tone) && d.raw_tone !== d.tone ? d.raw_tone : undefined;
  const sortKey: number = typeof d.sort_key === 'number' && Number.isInteger(d.sort_key) && d.sort_key >= 0
    ? d.sort_key
    : VIEW_SORT_KEYS[d.tone];
  return {
    tone: d.tone,
    ...(rawTone ? { raw_tone: rawTone } : {}),
    group: d.group,
    pressing: d.pressing === true,
    live: d.live === true,
    unread_result: d.unread_result === true,
    sort_key: sortKey,
  };
}

/** v34：Covey 算好的要你处理 {waiting, stopped, stuck}（settings 类条目 asks）：三个都是非负整数才认 */
export function asksOf(v: unknown): SettingsAsks | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const n = (x: unknown): number | undefined => (typeof x === 'number' && Number.isInteger(x) && x >= 0 ? x : undefined);
  const waiting: number | undefined = n(d.waiting);
  const stopped: number | undefined = n(d.stopped);
  const stuck: number | undefined = n(d.stuck);
  if (waiting === undefined || stopped === undefined || stuck === undefined) return undefined;
  return { waiting, stopped, stuck };
}

/* v40：专项的「进度」标签（Covey app/web/web_collect.py progress_fields）。数组才收，每条按类型过滤，形状不对的那条不要；
 * 一条都不剩就当没推（undefined），页面写“这个专项还没有目标检查表” */
const ITEM_ID = /^c[1-9][0-9]{0,3}$/u;
const isState = (v: unknown): v is ChecklistState => (CHECKLIST_STATES as readonly unknown[]).includes(v);

/** 目标检查表（≤20 条，Covey 的 MAX_ITEMS；这里放宽到 50）：id 是 c 加数字，criterion 不空；state 只认 open、done、blocked、dropped */
export function checklistOf(v: unknown): ChecklistItem[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: ChecklistItem[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const id: string = str(d.id);
    const criterion: string = clip(d.criterion, 400);
    if (!ITEM_ID.test(id) || !criterion || !isState(d.state) || out.some((it: ChecklistItem) => it.id === id)) continue;
    const needs: string[] = Array.isArray(d.needs) ? d.needs.filter((n: unknown): n is string => typeof n === 'string' && ITEM_ID.test(n)).slice(0, 12) : [];
    const item: ChecklistItem = { id, criterion, topic: clip(d.topic, 64), needs, evidence: clip(d.evidence, 400), gap: clip(d.gap, 400), state: d.state, at: finite(d.at) ?? 0 };
    // v41 的可选字段：没有（或形状不对）就不带键，旧页面照旧
    const title: string = clip(d.title, 40);
    if (title) item.title = title;
    if (d.waiting_on === 'owner' || d.waiting_on === '') item.waiting_on = d.waiting_on;
    const doneAt: number | undefined = finite(d.done_at);
    if (doneAt !== undefined && doneAt > 0) item.done_at = doneAt;
    const since: number | undefined = finite(d.waiting_since);
    if (since !== undefined && since > 0) item.waiting_since = since;
    const topics: string[] = refsOf(d.topics, 12);
    if (topics.length) item.topics = topics;
    out.push(item);
  }
  return out.length ? out.slice(0, 50) : undefined;
}

/** 话题引用的列表（key 或 T 号）：字符串、去空去重、各 64 字 */
function refsOf(v: unknown, max: number): string[] {
  if (!Array.isArray(v)) return [];
  return [...new Set(v.map((x: unknown) => clip(x, 64)).filter(Boolean))].slice(0, max);
}

/* v41：专项「简报」（Covey app/web/web_collect.py progress_fields）。动作、缺口都是数组，每条按类型过滤；一条都不剩就当没推 */
const ACTION_ID = /^a[1-9][0-9]{0,3}$/u;

/** 动作（Covey 限没 dropped 的最多 10 个，id 不复用，所以 dropped 的也会推来；这里放宽到 40）：id 是 a 加数字，title 不空，
 * state 只认 open、dropped；items 只留条目 id，topics 是话题引用 */
export function actionsOf(v: unknown): BriefAction[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: BriefAction[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const id: string = str(d.id);
    const title: string = clip(d.title, 60);
    if (!ACTION_ID.test(id) || !title || !(ACTION_STATES as readonly unknown[]).includes(d.state) || out.some((a: BriefAction) => a.id === id)) continue;
    const items: string[] = Array.isArray(d.items) ? [...new Set(d.items.filter((n: unknown): n is string => typeof n === 'string' && ITEM_ID.test(n)))].slice(0, 50) : [];
    out.push({ id, title, note: clip(d.note, 200), items, topics: refsOf(d.topics, 40), state: d.state as ActionStoredState, at: finite(d.at) ?? 0 });
  }
  return out.length ? out.slice(0, 40) : undefined;
}

/** 没处理的协作缺口（最多 50 条）：id 和 text 不空才要 */
export function gapsOf(v: unknown): ProjectGap[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: ProjectGap[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const id: string = clip(d.id, 32);
    const text: string = clip(d.text, 200);
    if (!id || !text) continue;
    out.push({ id, thread: clip(d.thread, 64), text, at: finite(d.at) ?? 0 });
  }
  return out.length ? out.slice(0, 50) : undefined;
}

/** 背景（≤300 字）：非空字符串才要 */
export const backgroundOf = (v: unknown): string | undefined => clip(v, 300) || undefined;

/** 里程碑、决定日志（各最新 10 条，旧的在前）：text 不空才要 */
export function projectNotesOf(v: unknown): ProjectNote[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: ProjectNote[] = [];
  for (const x of v) {
    const d: Record<string, unknown> = obj(x);
    const text: string = clip(d.text, 400);
    if (!text) continue;
    out.push({ id: clip(d.id, 32), at: finite(d.at) ?? 0, kind: clip(d.kind, 20) || 'note', text });
  }
  return out.length ? out.slice(-10) : undefined;
}

const AUTO_CONTROL_STATES: readonly AutoControlState[] = ['running', 'done', 'stopped', 'overridden', 'failed', 'advanced'];

/** 自动推进了的问题卡现在走到哪和能不能「停下来」「改选」（Covey core/night_auto_advance.py 的 controls，设置页近期自动推进同一份）；
 *  state 认不得就没有，按钮只认 true，时刻只认有限数，新卡 token 只认十六进制 */
export function autoControlOf(v: unknown): AutoControl | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const state: AutoControlState | undefined = AUTO_CONTROL_STATES.find((one: AutoControlState) => one === d.state);
  if (!state) return undefined;
  const out: AutoControl = { state, state_label: clip(d.state_label, 20), can_stop: d.can_stop === true, can_override: d.can_override === true };
  const stopped: number | undefined = finite(d.stopped_at);
  const overridden: number | undefined = finite(d.overridden_at);
  if (stopped !== undefined) out.stopped_at = stopped;
  if (overridden !== undefined) out.overridden_at = overridden;
  if (typeof d.override_token === 'string' && /^[0-9a-f]{8,64}$/u.test(d.override_token)) out.override_token = d.override_token;
  return out;
}
