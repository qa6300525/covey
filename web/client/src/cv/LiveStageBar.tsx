import React from 'react';
import { AlertTriangle, Check, RefreshCw, Repeat2, Search, WifiOff } from 'lucide-react';
import type { LiveStage, RunningNow, SnapshotTopic, TopicProgress, TurnView } from '@shared/api.interface';
import {
  evaluateLongWait,
  formatOverlayBadge,
  liveStageLabel,
  liveStageStepIndex,
  normalizeJobId,
  parseLiveStage,
  resolveLiveStageStopping,
  STAGE_TRACK,
  type NormalizedLiveStage,
} from '@shared/liveStage';
import { fmtDur } from './lib';
import { STOPPING_WORD } from './opWords';
import {
  hasLiveTurnOutput,
  latestLiveActivityAt,
  resolveSnapshotSyncDelay,
  resolveTurnLiveProgress,
  resolveTurnLiveRunning,
  SYNC_DELAY_WARN_SEC,
} from './topicText';

export { resolveLiveStageStopping };

export interface LiveStageBarProps {
  /** 优先使用 turn.live_stage，回退到 topic.progress.live_stage 或本地乐观态 */
  stage?: LiveStage | null;
  turn?: TurnView | null;
  liveTopic?: SnapshotTopic;
  /** 显式停止态（如 chatTurn 结合 turn.stopping 与命中本轮的在途乐观 stop）；未传时有实时 turn 以 turn.stopping 为准 */
  stopping?: boolean;
  elapsedSec: number;
  nowSec: number;
  modelName?: string;
  connectionLost?: boolean;
  sseMode?: 'idle' | 'connecting' | 'sse' | 'degraded';
  /** 服务端最近同步时间与本页最近拉取快照时刻（毫秒），用于快照同步滞后时改报延迟而不误报未收到首包 */
  syncedAt?: string | null;
  snapshotUpdatedAt?: number;
  snapLive?: boolean;
  onReconnect?: () => void;
  onStopAndRetry?: () => void;
  onStopAndSwitch?: () => void;
  onDiagnose?: () => void;
  busyAction?: boolean;
}

/**
 * v63 零盲等 6 段真实阶段进度条 + 首字前秒表 + 15s 原因说明 + 30s 内联「停并重试 / 停并换模型」+ 断网停表。
 */
export const LiveStageBar: React.FC<LiveStageBarProps> = ({
  stage,
  turn,
  liveTopic,
  stopping,
  elapsedSec,
  nowSec,
  modelName,
  connectionLost = false,
  sseMode,
  syncedAt,
  snapshotUpdatedAt,
  snapLive = true,
  onReconnect,
  onStopAndRetry,
  onStopAndSwitch,
  onDiagnose,
  busyAction = false,
}) => {
  const effectiveStopping: boolean = resolveLiveStageStopping({ stopping, turn, liveTopic });
  const alignedProgress: TopicProgress | undefined = turn
    ? resolveTurnLiveProgress(turn, liveTopic?.progress, effectiveStopping)
    : liveTopic?.progress;
  const alignedRunning: RunningNow | undefined = turn
    ? resolveTurnLiveRunning(turn, liveTopic?.running)
    : (liveTopic?.running ?? undefined);
  const sameProgressJob: boolean = !turn || Boolean(alignedProgress) || !normalizeJobId(liveTopic?.progress?.job_id);
  const hasStreamingText: boolean = Boolean(turn?.body && turn.body.trim().length > 0);
  const hasOutput: boolean = hasLiveTurnOutput({
    turn,
    progress: alignedProgress,
    running: alignedRunning,
    stepHeadline: alignedRunning?.step_label || '',
  });
  const hasSteps: boolean = Boolean(
    turn?.steps?.length
    || turn?.has_steps
    || (turn?.total_steps ?? 0) > 0
    || alignedProgress?.has_steps
    || alignedRunning?.has_steps,
  );
  const rawStage: LiveStage | null | undefined = stage ?? turn?.live_stage ?? alignedProgress?.live_stage;
  const inferredCode = hasStreamingText
    ? 'streaming'
    : turn?.steps?.some((s) => s.status === 'running')
      ? 'tool_use'
      : turn?.live_events?.some((e) => e.kind === 'reasoning') || hasOutput
        ? 'reasoning'
        : 'waiting_ttft';
  const liveActivityAt: number | null = latestLiveActivityAt({
    turn,
    progress: alignedProgress,
    running: alignedRunning,
  });
  const parsed: NormalizedLiveStage = parseLiveStage(rawStage ?? inferredCode, {
    heartbeatAt: turn?.heartbeat_at ?? alignedProgress?.heartbeat_at ?? liveActivityAt,
    processAlive: turn?.process_alive ?? alignedProgress?.process_alive,
    ttftMs: turn?.ttft_ms,
    retry: turn?.retry ?? alignedProgress?.retry,
    failover: turn?.failover ?? alignedProgress?.failover,
    reasoningPreview: turn?.reasoning_preview,
    reasoningChars: turn?.reasoning_chars,
  }) ?? {
    code: 'waiting_ttft',
    label: '',
    detail: '',
    since: null,
    heartbeat_at: null,
    process_alive: true,
    ttft_ms: null,
    active_step: null,
    retry: null,
    failover: null,
    reasoning_preview: '',
    reasoning_chars: 0,
    redacted: false,
  };

  const activeIdx: number = liveStageStepIndex(parsed.code);
  const lastSignalAt: number = Math.max(
    parsed.heartbeat_at ?? 0,
    liveActivityAt ?? 0,
  ) || (parsed.since ?? turn?.started_at ?? nowSec);
  const quietSec: number = Math.max(0, nowSec - lastSignalAt);
  const stageLabel: string = liveStageLabel(parsed, modelName);
  const overlayBadge: string = formatOverlayBadge(parsed);
  const phaseHint: string = alignedProgress?.phase || (sameProgressJob ? alignedRunning?.plan_doing : '') || parsed.detail || '';
  // T387 SSE 直推优先：SSE 已连接且近期有实时心跳或已收到实时首包时，不因轮询快照滞后误判同步延迟
  const sseFresh: boolean = sseMode === 'sse' && (
    (typeof parsed.heartbeat_at === 'number' && nowSec - parsed.heartbeat_at < SYNC_DELAY_WARN_SEC)
    || hasOutput
  );
  const syncDelay = resolveSnapshotSyncDelay({
    snapLive: Boolean(snapLive && (syncedAt !== undefined || snapshotUpdatedAt !== undefined)),
    syncedAt,
    snapshotUpdatedAt,
    now: nowSec,
  });
  const waitNotice = connectionLost
    ? { severity: 'warn' as const, text: '连接中断 · 状态可能已过期，计时已暂停', showActions: false, showDiagnose: false }
    : effectiveStopping
      ? { severity: 'none' as const, text: '', showActions: false, showDiagnose: false }
      : syncDelay.delayed && !sseFresh
        ? { severity: 'info' as const, text: syncDelay.text, showActions: false, showDiagnose: false }
        : evaluateLongWait({
            stage: parsed,
            elapsedSec,
            quietSec,
            hasSteps: hasSteps || hasOutput,
            hasStreamingText,
            modelName,
          });

  return (
    <div
      className={`lsb${connectionLost ? ' is-offline' : ''}`}
      data-testid="live-stage-bar"
      data-stage={parsed.code}
      data-stopping={effectiveStopping ? '1' : undefined}
    >
      <div className="lsb-top">
        <span className={`lsb-dot${connectionLost ? ' off' : ''}`} aria-hidden="true" />
        <span className="lsb-label">{connectionLost ? '连接中断 · 等待恢复' : effectiveStopping ? STOPPING_WORD : stageLabel}</span>
        {phaseHint && !connectionLost && !effectiveStopping ? <span className="lsb-phase">· {phaseHint}</span> : null}
        <span className="sp" />
        <span className="lsb-timer" data-testid="live-stage-timer">
          {connectionLost ? '已暂停' : `已等待 ${fmtDur(Math.max(0, Math.floor(elapsedSec)))}`}
        </span>
        {parsed.ttft_ms !== null && parsed.ttft_ms > 0 ? (
          <span className="lsb-meta" title="模型首字耗时（TTFT）">首字 {(parsed.ttft_ms / 1000).toFixed(1)}s</span>
        ) : null}
        {sseMode === 'sse' && !connectionLost ? (
          <span className="lsb-sse" title="实时直推已连接">直推</span>
        ) : null}
      </div>

      <div className="lsb-track" role="progressbar" aria-valuenow={activeIdx + 1} aria-valuemin={1} aria-valuemax={STAGE_TRACK.length}>
        {STAGE_TRACK.map((step, idx) => {
          const done = idx < activeIdx;
          const current = idx === activeIdx;
          return (
            <span key={step.id} className={`lsb-step${done ? ' done' : ''}${current ? ' cur' : ''}`}>
              <i className="lsb-node" aria-hidden="true">{done ? <Check /> : null}</i>
              <span>{step.label}</span>
            </span>
          );
        })}
      </div>

      {overlayBadge && !connectionLost ? (
        <div className="lsb-overlay" role="status">
          <AlertTriangle aria-hidden="true" />
          <span>{overlayBadge}</span>
        </div>
      ) : null}

      {parsed.reasoning_preview && !parsed.redacted && parsed.code === 'reasoning' && !connectionLost ? (
        <div className="lsb-rprev" data-testid="live-reasoning-preview">
          <span>{parsed.reasoning_preview}</span>
        </div>
      ) : null}

      {waitNotice.text ? (
        <div className={`lsb-notice sev-${waitNotice.severity}`} role="status" data-testid="long-wait-notice">
          {connectionLost ? <WifiOff aria-hidden="true" /> : waitNotice.severity !== 'none' ? <AlertTriangle aria-hidden="true" /> : null}
          <span className="lsb-ntxt">{waitNotice.text}</span>
          <span className="sp" />
          {connectionLost && onReconnect ? (
            <button type="button" className="btn sm" onClick={onReconnect}>
              <RefreshCw /> 重连
            </button>
          ) : null}
          {!connectionLost && waitNotice.showActions ? (
            <span className="lsb-acts" data-testid="long-wait-actions">
              {onStopAndRetry ? (
                <button type="button" className="btn sm" disabled={busyAction} onClick={onStopAndRetry}>
                  <RefreshCw /> 停并重试
                </button>
              ) : null}
              {onStopAndSwitch ? (
                <button type="button" className="btn sm" disabled={busyAction} onClick={onStopAndSwitch}>
                  <Repeat2 /> 停并换模型
                </button>
              ) : null}
              {waitNotice.showDiagnose && onDiagnose ? (
                <button type="button" className="btn sm" disabled={busyAction} onClick={onDiagnose}>
                  <Search /> 看看
                </button>
              ) : null}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};
