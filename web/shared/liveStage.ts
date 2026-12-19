/**
 * v63 统一实时阶段（LiveStage）解析、别名归一化、6 段进度映射与长等待分级文案（纯函数，前后端与单测共用）。
 */
import type {
  LiveActiveStep,
  LiveFailoverInfo,
  LiveRetryInfo,
  LiveStage,
  LiveStageCode,
  LiveStageObject,
} from './api.interface';

const STAGE_ALIAS: Readonly<Record<string, LiveStageCode>> = {
  submitted: 'submitted',
  queued: 'queued',
  waiting_workspace: 'queued',
  spawning: 'spawning',
  starting: 'spawning',
  connecting: 'connecting',
  reading_context: 'reading_context',
  loading_context: 'reading_context',
  waiting_ttft: 'waiting_ttft',
  waiting_model: 'waiting_ttft',
  waiting_for_model: 'waiting_ttft',
  reasoning: 'reasoning',
  thinking: 'reasoning',
  tool_use: 'tool_use',
  tool_running: 'tool_use',
  tool: 'tool_use',
  streaming: 'streaming',
  streaming_text: 'streaming',
  output: 'streaming',
  settling: 'settling',
  collecting: 'settling',
};

export interface NormalizedLiveStage {
  code: LiveStageCode;
  label: string;
  detail: string;
  since: number | null;
  heartbeat_at: number | null;
  process_alive: boolean;
  ttft_ms: number | null;
  active_step: LiveActiveStep | null;
  retry: LiveRetryInfo | null;
  failover: LiveFailoverInfo | null;
  reasoning_preview: string;
  reasoning_chars: number;
  redacted: boolean;
}

export function normalizeLiveStageCode(raw: unknown): LiveStageCode | null {
  if (typeof raw !== 'string') return null;
  const k = raw.trim().toLowerCase().replace(/[\s-]+/gu, '_');
  return STAGE_ALIAS[k] ?? null;
}

function asNum(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

function asStr(v: unknown): string {
  return typeof v === 'string' ? v.trim() : '';
}

function asObj(v: unknown): Record<string, unknown> | null {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

export function parseLiveStage(
  raw: LiveStage | null | undefined,
  extra?: {
    stageSince?: number | null;
    heartbeatAt?: number | null;
    processAlive?: boolean;
    ttftMs?: number | null;
    retry?: LiveRetryInfo | null;
    failover?: LiveFailoverInfo | null;
    activeStep?: LiveActiveStep | null;
    reasoningPreview?: string;
    reasoningChars?: number;
    redacted?: boolean;
  },
): NormalizedLiveStage | null {
  if (raw == null) return null;
  if (typeof raw === 'string') {
    const code = normalizeLiveStageCode(raw);
    if (!code) return null;
    return {
      code,
      label: '',
      detail: '',
      since: asNum(extra?.stageSince),
      heartbeat_at: asNum(extra?.heartbeatAt),
      process_alive: extra?.processAlive !== false,
      ttft_ms: asNum(extra?.ttftMs),
      active_step: extra?.activeStep ?? null,
      retry: extra?.retry ?? null,
      failover: extra?.failover ?? null,
      reasoning_preview: asStr(extra?.reasoningPreview),
      reasoning_chars: Math.max(0, Math.floor(asNum(extra?.reasoningChars) ?? 0)),
      redacted: extra?.redacted === true,
    };
  }
  const o = asObj(raw);
  if (!o) return null;
  const code = normalizeLiveStageCode(o.code ?? o.stage);
  if (!code) return null;
  const activeStep = (asObj(o.active_step) as LiveActiveStep | null) ?? extra?.activeStep ?? null;
  const retry = (asObj(o.retry) as LiveRetryInfo | null) ?? extra?.retry ?? null;
  const failover = (asObj(o.failover) as LiveFailoverInfo | null) ?? extra?.failover ?? null;
  return {
    code,
    label: asStr(o.label),
    detail: asStr(o.detail),
    since: asNum(o.since) ?? asNum(o.stage_since) ?? asNum(extra?.stageSince),
    heartbeat_at: asNum(o.heartbeat_at) ?? asNum(extra?.heartbeatAt),
    process_alive: typeof o.process_alive === 'boolean' ? o.process_alive : extra?.processAlive !== false,
    ttft_ms: asNum(o.ttft_ms) ?? asNum(extra?.ttftMs),
    active_step: activeStep,
    retry,
    failover,
    reasoning_preview: asStr(o.reasoning_preview) || asStr(extra?.reasoningPreview),
    reasoning_chars: Math.max(0, Math.floor(asNum(o.reasoning_chars) ?? asNum(extra?.reasoningChars) ?? 0)),
    redacted: typeof o.redacted === 'boolean' ? o.redacted : extra?.redacted === true,
  };
}

export function toLiveStageObject(s: NormalizedLiveStage): LiveStageObject {
  return {
    code: s.code,
    ...(s.label ? { label: s.label } : {}),
    ...(s.detail ? { detail: s.detail } : {}),
    ...(s.since !== null ? { since: s.since } : {}),
    ...(s.heartbeat_at !== null ? { heartbeat_at: s.heartbeat_at } : {}),
    process_alive: s.process_alive,
    ...(s.ttft_ms !== null ? { ttft_ms: s.ttft_ms } : {}),
    ...(s.active_step ? { active_step: s.active_step } : {}),
    ...(s.retry ? { retry: s.retry } : {}),
    ...(s.failover ? { failover: s.failover } : {}),
    ...(s.reasoning_preview ? { reasoning_preview: s.reasoning_preview } : {}),
    ...(s.reasoning_chars > 0 ? { reasoning_chars: s.reasoning_chars } : {}),
    ...(s.redacted ? { redacted: true } : {}),
  };
}

/** 6 段离散进度条（0ms 零盲等展示） */
export const STAGE_TRACK = [
  { id: 'submitted', label: '已送达' },
  { id: 'spawning', label: '启动' },
  { id: 'waiting_ttft', label: '连模型' },
  { id: 'reasoning', label: '思考' },
  { id: 'tool_use', label: '工具' },
  { id: 'streaming', label: '输出' },
] as const;

export function liveStageStepIndex(code: LiveStageCode): number {
  switch (code) {
    case 'submitted':
    case 'queued':
      return 0;
    case 'spawning':
      return 1;
    case 'connecting':
    case 'reading_context':
    case 'waiting_ttft':
      return 2;
    case 'reasoning':
      return 3;
    case 'tool_use':
      return 4;
    case 'streaming':
    case 'settling':
      return 5;
  }
}

export function liveStageLabel(stage: NormalizedLiveStage, modelName?: string): string {
  if (stage.label) return stage.label;
  const m = modelName ? ` ${modelName}` : '';
  const stepName = stage.active_step?.title || stage.active_step?.label || '';
  switch (stage.code) {
    case 'submitted':
      return '已送达，等待接手';
    case 'queued':
      return '排队中，等待空闲槽位';
    case 'spawning':
      return '启动执行环境';
    case 'connecting':
      return '恢复会话与加载工具';
    case 'reading_context':
      return '读取上下文与记忆';
    case 'waiting_ttft':
      return m ? `已提交给${m}，等待首字` : '已提交给模型，等待首字';
    case 'reasoning':
      return stage.reasoning_chars > 0 ? `模型思考中（${stage.reasoning_chars} 字）` : '模型思考中';
    case 'tool_use':
      return stepName ? `执行工具：${stepName}` : '执行工具中';
    case 'streaming':
      return '正在生成回复';
    case 'settling':
      return '整理回复与投递中';
  }
}

export function formatOverlayBadge(stage: NormalizedLiveStage): string {
  if (stage.retry) {
    const attempt = stage.retry.attempt ? `第 ${stage.retry.attempt} 次` : '';
    const reason = stage.retry.reason ? `（${stage.retry.reason}）` : '';
    return `上游波动，正在${attempt}重试${reason}`;
  }
  if (stage.failover) {
    const to = stage.failover.to_model || stage.failover.to_harness || '备用模型';
    return `已自动切换至 ${to}`;
  }
  return '';
}

export type WaitSeverity = 'none' | 'info' | 'warn' | 'alert';

export interface LongWaitNotice {
  severity: WaitSeverity;
  text: string;
  showActions: boolean;
  showDiagnose: boolean;
}

/**
 * 长等待分级透明提示（已定稿规则）：
 * - <15s：不打扰（5–15s 仅在首字等待期给轻提示）；
 * - 15–30s：展示明确原因说明（深度思考/首字偏慢/上游重试），不提前弹自救按钮；
 * - ≥30s 无进展：展示黄色原因说明并内联露出「停并重试 / 停并换模型」；
 * - ≥90s 无心跳且非活跃工具：升级疑似静默卡顿并开放「一键诊断（看看）」。
 */
export function evaluateLongWait(input: {
  stage: NormalizedLiveStage | null;
  elapsedSec: number;
  quietSec: number;
  hasSteps: boolean;
  hasStreamingText: boolean;
  modelName?: string;
}): LongWaitNotice {
  const { stage, elapsedSec, quietSec, hasSteps, hasStreamingText, modelName } = input;
  const code: LiveStageCode = stage?.code ?? (hasStreamingText ? 'streaming' : hasSteps ? 'tool_use' : 'waiting_ttft');
  const retryText = stage?.retry ? formatOverlayBadge(stage) : '';
  const elapsed = Math.max(0, Math.floor(elapsedSec));
  const quiet = Math.max(0, Math.floor(quietSec));
  const preFirstToken = !hasStreamingText && !hasSteps && (code === 'submitted' || code === 'queued' || code === 'spawning' || code === 'connecting' || code === 'reading_context' || code === 'waiting_ttft');

  if (retryText && elapsed >= 15) {
    return {
      severity: elapsed >= 30 ? 'warn' : 'info',
      text: `${retryText} · 已等待 ${elapsed}s`,
      showActions: elapsed >= 30,
      showDiagnose: quiet >= 90,
    };
  }

  if (quiet >= 90 && code !== 'streaming' && (code !== 'tool_use' || !stage?.process_alive)) {
    const aliveWord = stage && !stage.process_alive ? '进程已退出' : '进程存活';
    return {
      severity: 'alert',
      text: `疑似静默卡顿（${aliveWord}，已 ${quiet}s 无新事件）`,
      showActions: true,
      showDiagnose: true,
    };
  }

  if (elapsed >= 30 && (preFirstToken || quiet >= 30)) {
    const m = modelName ? `（${modelName}）` : '';
    const reason = preFirstToken
      ? `等待模型${m}首字已达 ${elapsed}s，可能正在排队或长上下文处理`
      : code === 'reasoning'
        ? `模型已连续思考 ${elapsed}s（距上次信号 ${quiet}s）`
        : code === 'tool_use'
          ? `当前步骤执行已达 ${quiet}s（${stage?.process_alive === false ? '进程已退出' : '进程存活'}）`
          : `已有 ${quiet}s 未收到新输出`;
    return {
      severity: 'warn',
      text: reason,
      showActions: true,
      showDiagnose: quiet >= 90,
    };
  }

  if (elapsed >= 15 && (preFirstToken || quiet >= 15)) {
    const reason = code === 'reasoning'
      ? `模型深度思考中（已 ${elapsed}s，心跳正常）`
      : code === 'reading_context' || code === 'connecting'
        ? `正在恢复会话与读取上下文（已 ${elapsed}s）`
        : `首字等待偏慢（已 ${elapsed}s，模型暂未返回首包）`;
    return {
      severity: 'info',
      text: reason,
      showActions: false,
      showDiagnose: false,
    };
  }

  if (elapsed >= 5 && preFirstToken) {
    return {
      severity: 'none',
      text: '模型正在读取上下文并生成首字，通常需 10–15s',
      showActions: false,
      showDiagnose: false,
    };
  }

  return { severity: 'none', text: '', showActions: false, showDiagnose: false };
}

const POSITIVE_JOB_ID_RE = /^[1-9]\d{0,11}$/u;

/** 将任务号（1–12 位正整数或对应数字字符串）规范化为字符串；null、undefined 或非法值返回空串 */
export function normalizeJobId(v: unknown): string {
  if (typeof v === 'number') {
    return Number.isInteger(v) && v > 0 && v <= 999_999_999_999 ? String(v) : '';
  }
  if (typeof v === 'string') {
    const s: string = v.trim();
    return POSITIVE_JOB_ID_RE.test(s) ? s : '';
  }
  return '';
}

/** 解析 LiveStageBar 停止态：显式 stopping 优先；有实时 turn 时严格以 turn.stopping 为准，无 turn 时才回退快照 progress.stopping */
export function resolveLiveStageStopping(opts: {
  stopping?: boolean;
  turn?: { job_id?: string | null; stopping?: boolean } | null;
  liveTopic?: { progress?: { stopping?: boolean } };
}): boolean {
  if (opts.stopping !== undefined) return Boolean(opts.stopping);
  if (opts.turn) return Boolean(opts.turn.stopping);
  return Boolean(opts.liveTopic?.progress?.stopping);
}
