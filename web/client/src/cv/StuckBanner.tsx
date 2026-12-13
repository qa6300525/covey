/**
 * W50 B1（IMP-010）卡死橙色提示条、只读「看看」诊断（stuck_look）与一键停止（绝不自动杀进程）。
 * - TopicStuckBanner：话题页顶部橙色提示条（支持只读查看进程/日志与用户主动一键停止）
 * - BoardStuckActions：看板停住/卡住卡片动作区（看看 + 停止 + 打开话题）
 * - RunningDiagSection：设置页「关于本机」全局运行中任务诊断只读区块
 */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Search, Square } from 'lucide-react';
import type {
  SnapshotTopic,
  StuckLookOverviewResult,
  StuckLookTopicResult,
} from '@shared/api.interface';
import { newOpId, useSnapshotLive, useWebOps } from '@client/src/hooks/use-workbench';
import { topicAllows } from './groups';
import { STOPPING_WORD } from './opWords';
import { useOutboxOp, type OpResult } from './sendOp';
import { progressNote } from './topicText';
import { useTick } from './ui';
import { canDo } from './webOps';
import './stuck-banner.css';

function isTopicDiag(d: unknown): d is StuckLookTopicResult {
  return !!d && typeof d === 'object' && (d as { mode?: unknown }).mode === 'topic' && typeof (d as { verdict?: unknown }).verdict === 'string';
}

function isOverviewDiag(d: unknown): d is StuckLookOverviewResult {
  return !!d && typeof d === 'object' && (d as { mode?: unknown }).mode === 'overview' && Array.isArray((d as { items?: unknown }).items);
}

function fmtSeconds(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return '未知';
  const s: number = Math.max(0, Math.floor(sec));
  if (s < 60) return `${s} 秒`;
  const m: number = Math.floor(s / 60);
  if (m < 60) return `${m} 分钟`;
  const h: number = Math.floor(m / 60);
  const rm: number = m % 60;
  return rm ? `${h} 小时 ${rm} 分` : `${h} 小时`;
}

/** 话题页卡死橙色提示条：只在实时快照确认 maybe_stuck 且未进入 stopping 时展示，绝不自动杀进程 */
export const TopicStuckBanner: React.FC<{
  topic: SnapshotTopic | undefined;
  runningJobId?: string | number | null;
}> = ({ topic, runningJobId }) => {
  const live: boolean = useSnapshotLive();
  const ops = useWebOps();
  const now: number = useTick(15000);
  const lookOp = useOutboxOp();
  const stopOp = useOutboxOp();
  const [diag, setDiag] = useState<StuckLookTopicResult | null>(null);
  const [diagMsg, setDiagMsg] = useState<string>('');

  const topicKey: string = topic?.key ?? '';
  useEffect(() => {
    setDiag(null);
    setDiagMsg('');
  }, [topicKey]);

  const progress = topic?.progress;
  const note = progressNote(progress, now);
  const isStuck: boolean = Boolean(
    topic
    && live
    && !progress?.stopping
    && (note.stuck || topic.tone === 'stuck'),
  );
  if (!isStuck || !topic) return null;

  const canLook: boolean = canDo(ops, 'stuck_look') && topicAllows(topic, 'stuck_look');
  const canStop: boolean = topicAllows(topic, 'stop');
  const stopping: boolean = stopOp.busy || stopOp.phase === 'done';

  const runLook = (): void => {
    setDiagMsg('');
    const payload: Record<string, unknown> = {};
    const jid = runningJobId ?? topic.latest_job_id;
    if (jid !== undefined && jid !== null && String(jid).trim()) payload.job_id = jid;
    void lookOp
      .run({
        op_id: newOpId(),
        kind: 'stuck_look',
        topic_key: topic.key,
        payload,
      })
      .then((res: OpResult) => {
        if (res.phase === 'done') {
          if (isTopicDiag(res.data)) {
            setDiag(res.data);
          } else if (res.message) {
            setDiagMsg(res.message);
          }
        }
      });
  };

  const runStop = (): void => {
    void stopOp.run({
      op_id: newOpId(),
      kind: 'stop',
      topic_key: topic.key,
      payload: {},
    });
  };

  return (
    <section
      className="sk-bar"
      role="status"
      aria-label="可能卡住提示"
      data-testid="topic-stuck-banner"
    >
      <div className="sk-top">
        <div className="sk-lead">
          <AlertTriangle className="sk-ic" aria-hidden="true" />
          <div>
            <span className="sk-title">可能卡住：</span>
            <span>{note.text || '长时间没有新动静，可能卡住了'}</span>
            <span className="sk-sub">（不会自动强杀进程，可先只读看看或手动停止）</span>
          </div>
        </div>
        <div className="sk-acts">
          {canLook ? (
            <button
              type="button"
              className="btn sm"
              data-testid="stuck-look-btn"
              disabled={lookOp.busy}
              onClick={runLook}
            >
              <Search size={13} aria-hidden="true" />
              {lookOp.busy ? '查看中…' : diag ? '再看看' : '看看'}
            </button>
          ) : null}
          {canStop ? (
            <button
              type="button"
              className="btn sm danger"
              data-testid="stuck-stop-btn"
              disabled={stopping}
              onClick={runStop}
            >
              <Square size={12} aria-hidden="true" />
              {stopping ? STOPPING_WORD : '停止'}
            </button>
          ) : null}
        </div>
      </div>

      {lookOp.line && lookOp.phase !== 'done' ? (
        <div className={lookOp.phase === 'failed' || lookOp.phase === 'unsent' ? 'sk-err' : 'sk-sub'} role="status">
          {lookOp.line}
        </div>
      ) : null}
      {stopOp.line && stopOp.phase !== 'done' ? (
        <div className={stopOp.phase === 'failed' || stopOp.phase === 'unsent' ? 'sk-err' : 'sk-sub'} role="status">
          {stopOp.line}
        </div>
      ) : null}

      {diag ? (
        <div className="sk-result" data-testid="stuck-look-result">
          <div className="sk-verdict">{diag.verdict}</div>
          {diag.lines.length > 0 ? (
            <ul className="sk-lines">
              {diag.lines.map((line: string, idx: number) => (
                <li key={idx}>{line}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : diagMsg ? (
        <div className="sk-result" data-testid="stuck-look-result">
          <div className="sk-verdict">{diagMsg}</div>
        </div>
      ) : null}
    </section>
  );
};

/** 看板「可能卡住」卡片底部按钮与只读诊断结果 */
export const BoardStuckActions: React.FC<{
  topic: SnapshotTopic;
  mobile?: boolean;
  openHref: string;
  onOpen: () => void;
  intentProps?: Record<string, unknown>;
}> = ({ topic, mobile, openHref, onOpen, intentProps }) => {
  const ops = useWebOps();
  const lookOp = useOutboxOp();
  const stopOp = useOutboxOp();
  const [verdict, setVerdict] = useState<string>('');
  const [lines, setLines] = useState<string[]>([]);

  const canLook: boolean = canDo(ops, 'stuck_look') && topicAllows(topic, 'stuck_look');
  const canStop: boolean = topicAllows(topic, 'stop');
  const stopping: boolean = stopOp.busy || stopOp.phase === 'done' || Boolean(topic.progress?.stopping);

  const runLook = (): void => {
    void lookOp
      .run({
        op_id: newOpId(),
        kind: 'stuck_look',
        topic_key: topic.key,
        payload: topic.latest_job_id ? { job_id: topic.latest_job_id } : {},
      })
      .then((res: OpResult) => {
        if (res.phase === 'done') {
          if (isTopicDiag(res.data)) {
            setVerdict(res.data.verdict);
            setLines(res.data.lines.slice(0, 3));
          } else if (res.message) {
            setVerdict(res.message);
            setLines([]);
          }
        }
      });
  };

  const runStop = (): void => {
    void stopOp.run({
      op_id: newOpId(),
      kind: 'stop',
      topic_key: topic.key,
      payload: {},
    });
  };

  return (
    <>
      {verdict ? (
        <div className="sk-board-res" data-testid="board-stuck-look-result">
          <div className="sk-verdict">{verdict}</div>
          {lines.length ? (
            <ul className="sk-lines">
              {lines.map((l: string, i: number) => <li key={i}>{l}</li>)}
            </ul>
          ) : null}
        </div>
      ) : null}
      {lookOp.line && lookOp.phase !== 'done' ? (
        <div className={lookOp.phase === 'failed' || lookOp.phase === 'unsent' ? 'sk-err' : 'sk-sub'}>{lookOp.line}</div>
      ) : null}
      <div className={mobile ? 'nb-btns nb-macts' : 'nb-btns'}>
        {canLook ? (
          <button
            type="button"
            className="btn sm"
            data-testid="board-stuck-look-btn"
            disabled={lookOp.busy}
            onClick={runLook}
          >
            {lookOp.busy ? '查看中…' : '看看'}
          </button>
        ) : null}
        {canStop ? (
          <button
            type="button"
            className="btn sm danger"
            data-testid="board-stuck-stop-btn"
            disabled={stopping}
            onClick={runStop}
          >
            {stopping ? STOPPING_WORD : '停止'}
          </button>
        ) : null}
        {mobile ? (
          <Link to={openHref} className="nb-ctx-link" data-testid="board-ask-context">
            看上下文 ›
          </Link>
        ) : (
          <button type="button" className="btn sm pri" onClick={onOpen} {...(intentProps ?? {})}>
            打开话题
          </button>
        )}
      </div>
    </>
  );
};

/** 设置页「关于本机」全局运行中任务只读诊断区块（无 topic_key 调用 stuck_look） */
export const RunningDiagSection: React.FC = () => {
  const ops = useWebOps();
  const op = useOutboxOp();
  const [overview, setOverview] = useState<StuckLookOverviewResult | null>(null);

  if (!canDo(ops, 'stuck_look')) return null;

  const inspect = (): void => {
    void op
      .run({
        op_id: newOpId(),
        kind: 'stuck_look',
        payload: {},
      })
      .then((res: OpResult) => {
        if (res.phase === 'done' && isOverviewDiag(res.data)) {
          setOverview(res.data);
        }
      });
  };

  return (
    <div className="st-item" data-testid="about-running-diag">
      <div className="st-item-t">
        <div className="st-item-l">运行中任务诊断</div>
        <div className="st-item-d">只读检查当前所有运行中任务的静默时长与进程存活（不停止任何任务）。</div>
        {op.line && op.phase !== 'done' ? (
          <div className={op.phase === 'failed' || op.phase === 'unsent' ? 'sk-err' : 'sk-sub'} role="status">
            {op.line}
          </div>
        ) : null}
        {overview ? (
          <div data-testid="about-running-diag-result">
            <div className="sk-diag-grid">
              <span>运行中 <b>{overview.running_count}</b></span>
              <span>疑似卡住 <b className={overview.maybe_stuck_count > 0 ? 'is-warn' : ''}>{overview.maybe_stuck_count}</b></span>
              <span>命令静默 <b className={overview.command_silent_count > 0 ? 'is-warn' : ''}>{overview.command_silent_count}</b></span>
              <span>超 24 小时 <b className={overview.over_24h_count > 0 ? 'is-warn' : ''}>{overview.over_24h_count}</b></span>
            </div>
            {overview.items.length > 0 ? (
              <ul className="sk-diag-list">
                {overview.items.slice(0, 12).map((item) => (
                  <li key={`${item.key}:${String(item.job_id ?? '')}`} className={`sk-diag-row${item.maybe_stuck ? ' is-stuck' : ''}`}>
                    <span>
                      {item.topic_id ? (
                        <Link className="st-link" to={`/topics/${encodeURIComponent(item.topic_id)}`}>
                          任务 #{String(item.job_id ?? '?')}
                        </Link>
                      ) : (
                        <>任务 #{String(item.job_id ?? '?')}</>
                      )}
                      {item.phase ? ` · ${item.phase}` : ''}
                    </span>
                    <span className="sk-diag-meta">
                      已跑 {fmtSeconds(item.elapsed_seconds)}
                      {item.quiet_seconds !== null ? ` · 静默 ${fmtSeconds(item.quiet_seconds)}` : ''}
                      {item.maybe_stuck ? ' · 可能卡住' : ''}
                      {item.runner_alive === false ? ' · 进程已退出' : ''}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="st-item-d">当前没有正在运行的任务。</div>
            )}
          </div>
        ) : null}
      </div>
      <button
        type="button"
        className="btn sm"
        data-testid="about-running-diag-btn"
        disabled={op.busy}
        onClick={inspect}
      >
        {op.busy ? '诊断中…' : overview ? '重新检查' : '检查运行任务'}
      </button>
    </div>
  );
};
