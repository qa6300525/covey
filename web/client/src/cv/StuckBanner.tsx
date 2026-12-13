import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ChevronDown, ChevronRight, RefreshCw, Search } from 'lucide-react';
import type {
  SnapshotTopic,
  StuckLookOverviewItem,
  StuckLookOverviewResult,
  StuckLookTopicResult,
} from '@shared/api.interface';
import { newOpId, useSettingsForTopic, useSnapshot } from '@client/src/hooks/use-workbench';
import { useOutboxOp, type OpResult } from './sendOp';
import { hhmm } from './lib';
import { useTick } from './ui';
import {
  canStuckLook,
  formatElapsedShort,
  formatQuietShort,
  formatStuckBannerSummary,
  isTopicStuck,
  parseStuckLookResult,
} from './stuckLook';
import './stuck-banner.css';

function useTopicStuckLook(topicKey: string): {
  busy: boolean;
  result: StuckLookTopicResult | null;
  error: string;
  look: () => void;
  clear: () => void;
} {
  const op = useOutboxOp();
  const [result, setResult] = useState<StuckLookTopicResult | null>(null);
  const [error, setError] = useState<string>('');

  const look = (): void => {
    setError('');
    void op
      .run({ op_id: newOpId(), kind: 'stuck_look', topic_key: topicKey, payload: {} })
      .then((res: OpResult) => {
        if (res.phase !== 'done') {
          setError(op.line || res.message || '这次没看成，任务本身没有动');
          return;
        }
        const parsed = parseStuckLookResult(res.message);
        if (parsed && parsed.mode === 'topic') {
          setResult(parsed);
          return;
        }
        setError(res.message || '返回了无法识别的诊断格式');
      });
  };

  return {
    busy: op.busy,
    result,
    error: error || (op.phase === 'failed' || op.phase === 'unsent' || op.phase === 'timeout' ? op.line : ''),
    look,
    clear: () => {
      setResult(null);
      setError('');
    },
  };
}

const TopicDiagResult: React.FC<{ res: StuckLookTopicResult; onClose?: () => void }> = ({ res, onClose }) => (
  <div className="sb-diag" data-testid="stuck-look-result" role="region" aria-label="只读运行诊断结果">
    <div className="sb-diag-head">
      <span className="sb-verdict">{res.verdict}</span>
      {res.checked_at ? <span className="sb-time">{hhmm(res.checked_at)} 查过</span> : null}
      {onClose ? (
        <button type="button" className="sb-close" onClick={onClose}>
          收起
        </button>
      ) : null}
    </div>
    {res.lines.length ? (
      <ul className="sb-lines">
        {res.lines.map((line: string, i: number) => (
          <li key={i}>{line}</li>
        ))}
      </ul>
    ) : null}
  </div>
);

/**
 * 话题页 B1 疑似卡死橙色提示条（只读提示 + 只读「看看」诊断，严禁放任何会杀进程的按钮）。
 */
export const TopicStuckBanner: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const now: number = useTick(30000);
  const settings = useSettingsForTopic(topic?.key ?? '');
  const lookable: boolean = canStuckLook(settings.data?.data.ops);
  const { busy, result, error, look, clear } = useTopicStuckLook(topic?.key ?? '');

  if (!topic || !isTopicStuck(topic)) return null;

  const summary: string = formatStuckBannerSummary(topic, now);
  return (
    <section
      className="sb-banner"
      data-testid="topic-stuck-banner"
      role="status"
      aria-label="疑似卡住提示"
    >
      <div className="sb-row">
        <AlertTriangle className="sb-ico" aria-hidden="true" />
        <div className="sb-copy">
          <div className="sb-headline">{summary}</div>
          <div className="sb-hint">仅提示状态，不会自动中断或结束正在跑的命令。</div>
        </div>
        {lookable ? (
          <button
            type="button"
            className="btn sm sb-btn"
            data-testid="stuck-look-btn"
            disabled={busy}
            onClick={look}
          >
            {busy ? <RefreshCw className="sb-spin" /> : <Search />}
            <span>{busy ? '正在查看…' : result ? '刷新看看' : '看看'}</span>
          </button>
        ) : null}
      </div>
      {error ? <div className="sb-err" role="alert">{error}</div> : null}
      {result ? <TopicDiagResult res={result} onClose={clear} /> : null}
    </section>
  );
};

/**
 * 看板页「可能卡住」行动卡上的按钮行与只读诊断结果（无杀进程按钮）。
 */
export const BoardStuckLook: React.FC<{
  topicKey: string;
  ops?: readonly string[];
  onOpen: () => void;
  projLabel?: string;
}> = ({ topicKey, ops, onOpen, projLabel = '' }) => {
  const { busy, result, error, look, clear } = useTopicStuckLook(topicKey);
  const lookable: boolean = canStuckLook(ops);
  return (
    <>
      <div className="nb-btns">
        <button type="button" className="btn sm pri" onClick={onOpen}>打开话题</button>
        {lookable ? (
          <button
            type="button"
            className="btn sm sb-btn"
            data-testid="board-stuck-look-btn"
            disabled={busy}
            onClick={look}
            title="只读查看进程、日志与最近步骤，不会停止任务"
          >
            {busy ? <RefreshCw className="sb-spin" /> : <Search />}
            <span>{busy ? '查看中…' : result ? '刷新看看' : '看看'}</span>
          </button>
        ) : null}
        {projLabel ? <span className="nb-meta nb-proj">{projLabel}</span> : null}
      </div>
      {error ? <div className="sb-err" role="alert">{error}</div> : null}
      {result ? <TopicDiagResult res={result} onClose={clear} /> : null}
    </>
  );
};

/**
 * 设置页只读运行诊断卡（调用 stuck_look overview 模式，纯只读，无杀进程按钮）。
 */
export const RunningDiagCard: React.FC<{ ops?: readonly string[] }> = ({ ops }) => {
  const { data: snap } = useSnapshot();
  const op = useOutboxOp();
  const [open, setOpen] = useState<boolean>(false);
  const [overview, setOverview] = useState<StuckLookOverviewResult | null>(null);
  const [error, setError] = useState<string>('');

  if (!canStuckLook(ops)) return null;

  const titleByKey = new Map<string, string>(
    (snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t.number ? `T${t.number} ${t.title}` : t.title]),
  );

  const runOverview = (): void => {
    setError('');
    setOpen(true);
    void op
      .run({ op_id: newOpId(), kind: 'stuck_look', payload: {} })
      .then((res: OpResult) => {
        if (res.phase !== 'done') {
          setError(op.line || res.message || '这次没查到运行诊断');
          return;
        }
        const parsed = parseStuckLookResult(res.message);
        if (parsed && parsed.mode === 'overview') {
          setOverview(parsed);
          return;
        }
        setError(res.message || '返回了无法识别的诊断格式');
      });
  };

  return (
    <section className="sb-ov-card" data-testid="running-diag-card" aria-label="运行中任务诊断">
      <div className="sb-ov-head">
        <button
          type="button"
          className="sb-ov-toggle"
          aria-expanded={open}
          onClick={() => {
            if (!open && !overview && !op.busy) {
              runOverview();
            } else {
              setOpen(!open);
            }
          }}
        >
          {open ? <ChevronDown className="sb-chev" /> : <ChevronRight className="sb-chev" />}
          <span className="sb-ov-title">运行中任务只读诊断</span>
          {overview ? (
            <span className="sb-ov-meta">
              在做 {overview.running_count} · 疑似卡住 {overview.maybe_stuck_count}
              {overview.over_24h_count > 0 ? ` · 超 24h ${overview.over_24h_count}` : ''}
            </span>
          ) : (
            <span className="sb-ov-meta">按需拉取当前任务静默与进程状态（只读，不中断任务）</span>
          )}
        </button>
        <button
          type="button"
          className="btn sm sb-btn"
          data-testid="running-diag-refresh"
          disabled={op.busy}
          onClick={runOverview}
        >
          {op.busy ? <RefreshCw className="sb-spin" /> : <Search />}
          <span>{op.busy ? '查询中…' : overview ? '刷新' : '查一下'}</span>
        </button>
      </div>
      {open ? (
        <div className="sb-ov-body" data-testid="running-diag-body">
          {error ? <div className="sb-err" role="alert">{error}</div> : null}
          {overview ? (
            overview.items.length ? (
              <div className="sb-ov-list">
                {overview.items.map((item: StuckLookOverviewItem) => {
                  const label: string = titleByKey.get(item.topic_id) || item.topic_id || `任务 #${item.job_id ?? ''}`;
                  const href: string = item.topic_id ? `/topics/${encodeURIComponent(item.topic_id)}` : '';
                  const inner = (
                    <>
                      <span className={`sb-pill${item.maybe_stuck ? ' is-stuck' : ''}`}>
                        {item.maybe_stuck ? '疑似卡住' : '在做'}
                      </span>
                      <span className="sb-ov-item-body">
                        <span className="sb-ov-item-name">{label}</span>
                        <span className="sb-ov-item-sub">
                          {formatQuietShort(item.quiet_seconds)}
                          {item.elapsed_seconds > 0 ? ` · ${formatElapsedShort(item.elapsed_seconds)}` : ''}
                          {item.command ? ' · 等命令' : ''}
                          {item.over_24h ? ' · 超 24 小时' : ''}
                          {item.runner_alive === false ? ' · 进程不在' : ''}
                        </span>
                      </span>
                    </>
                  );
                  return href ? (
                    <Link key={item.key || String(item.job_id)} to={href} className="sb-ov-item">
                      {inner}
                    </Link>
                  ) : (
                    <div key={item.key || String(item.job_id)} className="sb-ov-item">
                      {inner}
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="sb-ov-empty">当前没有正在运行的任务。</p>
            )
          ) : !error ? (
            <p className="sb-ov-empty">{op.busy ? '正在查询当前运行中的任务…' : '点右侧「查一下」拉取只读诊断。'}</p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};
