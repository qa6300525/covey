/**
 * 话题页「在等什么」（长命令、到点/条件回看、最近交给这里的周期任务）与对话流触发来源视觉组件：
 * - TopicAutoWakeBar：停靠在输入框上方的紧凑提示条，展开可看详情、停掉长命令或取消回看；无挂起时零占位。
 * - TopicWakeHeadChip：话题页头状态旁的轻量呼应标签，无挂起时不渲染。
 * - TurnAutoWakeRow：对话流自动触发轮次头下方的来源标签与可展开原触发内容。
 */
import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { CalendarClock, ChevronDown, ChevronRight, Repeat, Terminal } from 'lucide-react';
import { Fold } from '@/components/ui/motion';
import type { SnapshotTopic, TopicBgCommand, TopicBoundSchedule, TopicRevisit, TurnView } from '@shared/api.interface';
import { peerUrlForTopic } from '@client/src/api/peer';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, usePeerSettings, useWebOps } from '@client/src/hooks/use-workbench';
import { putStopped, useStoppedBg } from './BgCommandBits';
import { bgLogWords, bgMark, bgStatusWords, canStopBg, shortLogPath } from './bgWords';
import { putCancelled, useCancelled } from './LaterBits';
import { canCancelRevisit, canTriggerRevisitNow, revisitMark } from './laterWords';
import { useOutboxOp, type OpResult } from './sendOp';
import { useTick } from './ui';
import {
  bgTimeoutHookLine,
  resolveTopicWakeState,
  resolveTurnAutoWake,
  revisitCheckLastLine,
  revisitCheckSummary,
  revisitGoalText,
  revisitScheduleLine,
  shortWakeClock,
  type ResolvedTurnAutoWake,
  type TopicWakeKind,
  type TopicWakeState,
} from './autoWake';
import './topic-auto-wake.css';

function useTopicWake(topic: SnapshotTopic | undefined): { state: TopicWakeState; now: number } {
  const cancelled = useCancelled();
  const stoppedBg = useStoppedBg();
  const hasLiveTick: boolean = Boolean(
    topic?.bg_commands?.length || topic?.revisit || topic?.bound_schedules?.length,
  );
  const now: number = useTick(hasLiveTick ? 15000 : 0);
  const state: TopicWakeState = useMemo(
    () =>
      resolveTopicWakeState({
        topic,
        cancelledRevisits: cancelled,
        stoppedBgMarks: stoppedBg,
        now,
      }),
    [topic, cancelled, stoppedBg, now],
  );
  return { state, now };
}

function WakeKindIcon({ kind }: { kind: TopicWakeKind | null }): React.ReactElement {
  if (kind === 'bg') return <Terminal aria-hidden="true" />;
  if (kind === 'schedule') return <Repeat aria-hidden="true" />;
  return <CalendarClock aria-hidden="true" />;
}

/** 面向界面的长命令状态词（严格对齐名词表，不露内部实现词） */
function topicBgStatusWords(cmd: TopicBgCommand, now: number): string {
  if (cmd.state === 'running') return bgStatusWords(cmd, now);
  if (cmd.state === 'abnormal') {
    if (cmd.end_reason === 'rebooted') return '机器重启过，等待继续';
    if (cmd.end_reason === 'wrapper_killed') return '外层进程被强杀，等待继续';
    return '异常结束，等待继续';
  }
  if (cmd.end_reason === 'watch_gone') return '外部进程已结束，等待继续';
  if (typeof cmd.rc === 'number') return `退出码 ${cmd.rc}，等待继续`;
  return '已结束，等待继续';
}

const BgWakeDetailItem: React.FC<{ topicKey: string; cmd: TopicBgCommand; now: number }> = ({
  topicKey,
  cmd,
  now,
}) => {
  const ops = useWebOps();
  const op = useOutboxOp();
  const title: string = cmd.label || cmd.id;
  const status: string = topicBgStatusWords(cmd, now);
  const logLine: string = bgLogWords(cmd.log_activity, now);
  const logShort: string = shortLogPath(cmd.log_path);
  const hookLine: string = bgTimeoutHookLine(cmd, now);
  const showStop: boolean = canStopBg(ops, cmd) && op.phase !== 'done';

  return (
    <div className="twk-item" data-testid="twk-bg-item">
      <div className="twk-item-hd">
        <span className="twk-item-lead">
          <Terminal aria-hidden="true" />
          <b className="twk-item-title" title={cmd.command || title}>{title}</b>
          {cmd.label ? <span className="twk-mono">{cmd.id}</span> : null}
        </span>
        <span className="twk-item-right">
          <span className="twk-item-st">{status}</span>
          {showStop ? (
            <button
              type="button"
              className="twk-act-btn is-danger short"
              disabled={op.busy}
              title="停掉这条长命令及其进程组"
              data-testid="twk-bg-stop-btn"
              onClick={() => {
                void op
                  .run({
                    op_id: newOpId(),
                    kind: 'bg_stop',
                    topic_key: topicKey,
                    payload: { bg_id: cmd.id },
                  })
                  .then((res: OpResult) => {
                    if (res.phase === 'done') putStopped(bgMark(topicKey, cmd.id));
                  });
              }}
            >
              停掉
            </button>
          ) : cmd.kind === 'watch' ? (
            <span className="twk-meta-tag short" title="外部进程不是 Covey 启动的，不提供停掉按钮">
              外部进程
            </span>
          ) : null}
        </span>
      </div>
      {cmd.command ? <div className="twk-cmd">{cmd.command}</div> : null}
      <div className="twk-meta">
        <span>日志 {logLine}</span>
        {logShort ? <span className="twk-mono" title={cmd.log_path}>{logShort}</span> : null}
        {hookLine ? <span>{hookLine}</span> : null}
      </div>
      {op.line && op.phase !== 'done' ? (
        <div className={`twk-op${op.phase === 'failed' || op.phase === 'unsent' ? ' is-bad' : ''}`} role="status">
          {op.line}
        </div>
      ) : null}
    </div>
  );
};

/** 按话题所属节点选择可用 ops（T242 83f303ff：副节点话题按副节点 settings.ops 门控，防止旧版副节点误显按钮） */
function useTopicNodeOps(topicKey: string): readonly string[] | undefined {
  const localOps = useWebOps();
  const { data: peerSettings } = usePeerSettings();
  const peerUrl: string | null = topicKey ? peerUrlForTopic(topicKey) : null;
  if (!peerUrl) return localOps;
  const peerOps = peerSettings?.[peerUrl]?.data?.ops;
  return Array.isArray(peerOps) ? peerOps : [];
}

const RevisitWakeDetailItem: React.FC<{ topicKey: string; revisit: TopicRevisit; now: number }> = ({
  topicKey,
  revisit,
  now,
}) => {
  const ops = useTopicNodeOps(topicKey);
  const cancelOp = useOutboxOp();
  const nowOp = useOutboxOp();
  const busy: boolean = cancelOp.busy || nowOp.busy;
  const done: boolean = cancelOp.phase === 'done' || nowOp.phase === 'done';
  const canCancel: boolean = canCancelRevisit(ops, revisit) && !done;
  const canNow: boolean = canTriggerRevisitNow(ops, revisit) && !done;
  const kindWord: string = revisit.check ? '条件回看' : '到点回来看';
  const scheduleLine: string = revisitScheduleLine(revisit, now);
  const goalText: string = revisitGoalText(revisit);
  const activeOp = nowOp.line ? nowOp : cancelOp;

  return (
    <div className="twk-item" data-testid="twk-revisit-item">
      <div className="twk-item-hd">
        <span className="twk-item-lead">
          <CalendarClock aria-hidden="true" />
          <b className="twk-item-title">{kindWord}</b>
          {revisit.round && revisit.round > 1 ? (
            <span className="twk-meta-tag short">第 {revisit.round} 次续约</span>
          ) : null}
        </span>
        <span className="twk-item-right">
          <span className="twk-item-st">{scheduleLine}</span>
          {canNow ? (
            <button
              type="button"
              className="twk-act-btn short"
              disabled={busy}
              title="不等到点，现在就让 Covey 回看一次"
              data-testid="twk-revisit-now-btn"
              onClick={() => {
                void nowOp.run({
                  op_id: newOpId(),
                  kind: 'revisit_now',
                  topic_key: topicKey,
                  payload: { set_at: revisit.set_at },
                });
              }}
            >
              立即回看
            </button>
          ) : null}
          {canCancel ? (
            <button
              type="button"
              className="twk-act-btn is-danger short"
              disabled={busy}
              title="不让 Covey 到点或条件满足时自动回看"
              data-testid="twk-revisit-cancel-btn"
              onClick={() => {
                void cancelOp
                  .run({
                    op_id: newOpId(),
                    kind: 'revisit_cancel',
                    topic_key: topicKey,
                    payload: { set_at: revisit.set_at },
                  })
                  .then((res: OpResult) => {
                    if (res.phase === 'done') putCancelled(revisitMark(topicKey, revisit.set_at));
                  });
              }}
            >
              取消回看
            </button>
          ) : null}
        </span>
      </div>
      {goalText ? <div className="twk-desc">{goalText}</div> : null}
      {revisit.note ? <div className="twk-desc is-sub">{revisit.note}</div> : null}
      {revisit.check ? (
        <div className="twk-check-box">
          <div className="twk-meta">
            <span>{revisitCheckSummary(revisit.check)}</span>
          </div>
          <div className="twk-meta">
            <span>最近检查：{revisitCheckLastLine(revisit.check, now)}</span>
          </div>
          {revisit.check.run_text ? <div className="twk-cmd">{revisit.check.run_text}</div> : null}
        </div>
      ) : null}
      {revisit.hit?.said ? (
        <div className="twk-meta">
          <span>检查结果：{revisit.hit.said}</span>
        </div>
      ) : null}
      {activeOp.line && activeOp.phase !== 'done' ? (
        <div className={`twk-op${activeOp.phase === 'failed' || activeOp.phase === 'unsent' ? ' is-bad' : ''}`} role="status">
          {activeOp.line}
        </div>
      ) : null}
    </div>
  );
};

const ScheduleWakeDetailItem: React.FC<{ schedule: TopicBoundSchedule; now: number }> = ({
  schedule,
  now,
}) => {
  const nextText: string = schedule.running
    ? '运行中'
    : schedule.next_at
      ? `下次 ${shortWakeClock(schedule.next_at, now)}`
      : schedule.rule_text || '按计划执行';

  return (
    <div className="twk-item" data-testid="twk-schedule-item">
      <div className="twk-item-hd">
        <span className="twk-item-lead">
          <Repeat aria-hidden="true" />
          <b className="twk-item-title">{schedule.title}</b>
          <span className="twk-meta-tag short">最近交给这里的周期任务</span>
        </span>
        <span className="twk-item-right">
          <span className="twk-item-st">{nextText}</span>
          <Link className="twk-act-btn short" to="/schedules">
            查看周期任务
          </Link>
        </span>
      </div>
      <div className="twk-meta">
        {schedule.rule_text ? <span>{schedule.rule_text}</span> : null}
        <span>到点由管家判断去向</span>
        {schedule.paused_why ? <span className="twk-err-txt">暂停原因：{schedule.paused_why}</span> : null}
      </div>
    </div>
  );
};

/** 话题页输入框上方常驻紧凑提示条：有挂起的长命令、到点/条件回看或最近交给这里的周期任务时展示，无则零占位 */
export const TopicAutoWakeBar: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const desktop: boolean = useIsDesktop();
  const ops = useTopicNodeOps(topic?.key ?? '');
  const quickOp = useOutboxOp();
  const quickNowOp = useOutboxOp();
  const [open, setOpen] = useState<boolean>(false);
  const { state, now } = useTopicWake(topic);

  if (!topic || !state.active) return null;

  const singleRevisit: TopicRevisit | null =
    state.totalCount === 1 && state.revisit ? state.revisit : null;
  const quickBusy: boolean = quickOp.busy || quickNowOp.busy;
  const quickDone: boolean = quickOp.phase === 'done' || quickNowOp.phase === 'done';
  const showQuickNow: boolean =
    desktop && Boolean(singleRevisit && canTriggerRevisitNow(ops, singleRevisit) && !quickDone);
  const showQuickCancel: boolean =
    desktop && Boolean(singleRevisit && canCancelRevisit(ops, singleRevisit) && !quickDone);
  const activeQuickOp = quickNowOp.line ? quickNowOp : quickOp;

  return (
    <div className="twk-dock" data-testid="topic-auto-wake-bar" data-wake-kind={state.primaryKind ?? undefined}>
      <section className={`twk-bar tone-${state.tone}${open ? ' is-open' : ''}`} aria-label="在等什么">
        <div className="twk-hd">
          <button
            type="button"
            className="twk-toggle"
            aria-expanded={open}
            data-testid="twk-toggle-btn"
            onClick={() => setOpen((v: boolean) => !v)}
          >
            <span className={`twk-tag tone-${state.tone} short`}>
              <WakeKindIcon kind={state.primaryKind} />
              <span>{state.tag}</span>
            </span>
            <span className="twk-headline" title={state.headline}>{state.headline}</span>
            {state.extraCount > 0 ? (
              <span className="twk-cnt short" title={`共 ${state.totalCount} 项`}>
                +{state.extraCount}
              </span>
            ) : null}
            <span className="twk-time short">{state.timing}</span>
            <span className="twk-chev" aria-hidden="true">
              {open ? <ChevronDown /> : <ChevronRight />}
            </span>
          </button>
          {showQuickNow && singleRevisit ? (
            <button
              type="button"
              className="twk-quick-cancel short"
              disabled={quickBusy}
              title="不等到点，现在就让 Covey 回看一次"
              data-testid="twk-quick-now-btn"
              onClick={() => {
                void quickNowOp.run({
                  op_id: newOpId(),
                  kind: 'revisit_now',
                  topic_key: topic.key,
                  payload: { set_at: singleRevisit.set_at },
                });
              }}
            >
              立即回看
            </button>
          ) : null}
          {showQuickCancel && singleRevisit ? (
            <button
              type="button"
              className="twk-quick-cancel short"
              disabled={quickBusy}
              title="不让 Covey 到点自动回看这个话题"
              data-testid="twk-quick-cancel-btn"
              onClick={() => {
                void quickOp
                  .run({
                    op_id: newOpId(),
                    kind: 'revisit_cancel',
                    topic_key: topic.key,
                    payload: { set_at: singleRevisit.set_at },
                  })
                  .then((res: OpResult) => {
                    if (res.phase === 'done') putCancelled(revisitMark(topic.key, singleRevisit.set_at));
                  });
              }}
            >
              取消
            </button>
          ) : null}
        </div>
        {!open && activeQuickOp.line && activeQuickOp.phase !== 'done' ? (
          <div className={`twk-op twk-op-bar${activeQuickOp.phase === 'failed' || activeQuickOp.phase === 'unsent' ? ' is-bad' : ''}`} role="status">
            {activeQuickOp.line}
          </div>
        ) : null}
        <Fold open={open}>
          <div className="twk-panel" data-testid="twk-detail-panel">
            {state.bgCommands.map((cmd: TopicBgCommand) => (
              <BgWakeDetailItem key={cmd.id} topicKey={topic.key} cmd={cmd} now={now} />
            ))}
            {state.revisit ? (
              <RevisitWakeDetailItem topicKey={topic.key} revisit={state.revisit} now={now} />
            ) : null}
            {state.schedules.map((sched: TopicBoundSchedule) => (
              <ScheduleWakeDetailItem key={sched.id} schedule={sched} now={now} />
            ))}
          </div>
        </Fold>
      </section>
    </div>
  );
};

/** 话题顶栏状态旁的轻量呼应：无挂起时返回 null */
export const TopicWakeHeadChip: React.FC<{
  topic: SnapshotTopic | undefined;
  compact?: boolean;
}> = ({ topic, compact = false }) => {
  const { state } = useTopicWake(topic);
  if (!state.active) return null;
  const label: string = compact ? state.mobileChip : state.headChip;
  const title: string = `${state.tag}：${state.headline}（${state.timing}）`;

  if (compact) {
    return (
      <>
        <span className="m-conv-sub-sep" aria-hidden="true">·</span>
        <span className={`twk-m-sub tone-${state.tone}`} title={title} data-testid="mobile-topic-wake">
          {label}
        </span>
      </>
    );
  }
  return (
    <span
      className={`twk-head-badge tone-${state.tone} short`}
      title={title}
      data-testid="topic-head-wake"
    >
      <WakeKindIcon kind={state.primaryKind} />
      <span>{label}</span>
    </span>
  );
};

/** 对话流自动触发轮次头下方的轻来源行：标明触发来源并按需原地展开原触发内容 */
export const TurnAutoWakeRow: React.FC<{
  turn: TurnView;
  trigger?: TurnView | null;
}> = ({ turn, trigger }) => {
  const [open, setOpen] = useState<boolean>(false);
  const wake: ResolvedTurnAutoWake | null = useMemo(
    () => resolveTurnAutoWake(turn, trigger),
    [turn, trigger],
  );
  if (!wake) return null;

  const hasDetail: boolean = Boolean(
    wake.detail
    && (wake.detail.includes('\n') || !wake.summary || wake.detail !== wake.summary),
  );
  const iconKind: TopicWakeKind =
    wake.kind === 'bg_exit' || wake.kind === 'bg_timeout'
      ? 'bg'
      : wake.kind === 'schedule'
        ? 'schedule'
        : 'revisit';

  return (
    <div
      className={`twk-turn${open ? ' is-open' : ''}`}
      data-testid="turn-auto-wake"
      data-wake-kind={wake.kind}
    >
      <div className="twk-turn-row">
        <span className={`twk-turn-tag kind-${iconKind} short`}>
          <WakeKindIcon kind={iconKind} />
          <span>{wake.label}</span>
        </span>
        {wake.summary && !open ? (
          <span className="twk-turn-sum" title={wake.summary}>{wake.summary}</span>
        ) : null}
        {hasDetail ? (
          <button
            type="button"
            className="twk-turn-btn short"
            aria-expanded={open}
            data-testid="turn-auto-wake-toggle"
            onClick={() => setOpen((v: boolean) => !v)}
          >
            <span>{open ? '收起' : '原触发内容'}</span>
            {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
          </button>
        ) : null}
      </div>
      {hasDetail ? (
        <Fold open={open}>
          <div className="twk-turn-detail" data-testid="turn-auto-wake-detail">
            {wake.detail}
          </div>
        </Fold>
      ) : null}
    </div>
  );
};
