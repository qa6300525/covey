import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bot, Check, ChevronDown, ChevronRight, Copy, ExternalLink, FileCode2, Square, Terminal } from 'lucide-react';
import type { SubagentCard } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { Md } from './Md';
import { fmtTok } from './lib';
import { sendAndWait } from './sendOp';
import { useTick } from './ui';
import './subagents.css';

const STATUS_META: Record<SubagentCard['status'], { label: string; cls: string }> = {
  preparing: { label: '准备中', cls: 'st-run' },
  running: { label: '运行中', cls: 'st-run' },
  waiting: { label: '等待中', cls: 'st-wait' },
  completed: { label: '做完', cls: 'st-done' },
  failed: { label: '出错', cls: 'st-fail' },
  interrupted: { label: '被中断', cls: 'st-stop' },
};

export const isSubagentActive = (s: SubagentCard['status']): boolean =>
  s === 'preparing' || s === 'running' || s === 'waiting';

export const subagentStatusMeta = (s: SubagentCard['status']): { label: string; cls: string } =>
  STATUS_META[s] ?? { label: s, cls: 'st-stop' };

const CopyChip: React.FC<{ value: string; label: string; title: string }> = ({ value, label, title }) => {
  const [copied, setCopied] = useState<boolean>(false);
  const onCopy = (e: React.MouseEvent): void => {
    e.stopPropagation();
    void navigator.clipboard?.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };
  return (
    <button type="button" className="sa-copy" onClick={onCopy} title={title}>
      {copied ? <Check /> : <Copy />}
      <span>{copied ? '已复制' : label}</span>
    </button>
  );
};

const SubagentItem: React.FC<{
  card: SubagentCard;
  topicKey?: string;
  parentRunning: boolean;
  now: number;
  parentName?: string;
}> = ({ card, topicKey, parentRunning, now, parentName }) => {
  const [fullConclusion, setFullConclusion] = useState<boolean>(false);
  const [stopping, setStopping] = useState<boolean>(false);
  const active: boolean = isSubagentActive(card.status);
  const canStopInvited: boolean = active && !!topicKey && card.thread_id.startsWith('at-');
  const meta = subagentStatusMeta(card.status);
  const idleMin: number = active && card.last_activity_at && now > card.last_activity_at
    ? Math.floor((now - card.last_activity_at) / 60)
    : 0;
  const longConclusion: boolean = card.conclusion.length > 260;
  const shownConclusion: string = fullConclusion || !longConclusion
    ? card.conclusion
    : `${card.conclusion.slice(0, 260)}…`;
  const onStopSubagent = async (): Promise<void> => {
    if (!topicKey || stopping) return;
    setStopping(true);
    await sendAndWait(
      { op_id: newOpId(), kind: 'council_stop', topic_key: topicKey, payload: { council_id: card.thread_id } },
      `已停止子 Agent ${card.name}`,
    );
    setStopping(false);
  };
  return (
    <div className={`sa-card${active ? ' is-live' : ''}`}>
      <div className="sa-head">
        <span className="sa-name">
          <Bot className="sa-ic" aria-hidden="true" />
          <b>{card.name}</b>
          {card.depth > 1 ? (
            <span className="sa-tag">子级{parentName ? ` · 父 ${parentName}` : ''}</span>
          ) : null}
          {card.model_name ? <span className="sa-tag">{card.model_name}</span> : null}
        </span>
        <span className="sa-badges">
          {idleMin >= 10 ? <span className="sa-pill st-wait">已 {idleMin} 分钟无活动</span> : null}
          <span className={`sa-pill ${meta.cls}`}>{meta.label}</span>
          {canStopInvited ? (
            <button
              type="button"
              className="sa-stop"
              disabled={stopping}
              onClick={() => void onStopSubagent()}
              title="停止这个受邀子 Agent"
            >
              <Square />
              <span>{stopping ? '停止中…' : '停止'}</span>
            </button>
          ) : null}
        </span>
      </div>
      {active && !parentRunning ? (
        <div className="sa-detach">主对话这一轮已结束，子 Agent 仍在后台跟踪中</div>
      ) : null}
      {card.task ? <div className="sa-task" title={card.task}>{card.task}</div> : null}
      <div className="sa-meta">
        {card.started_at ? <span>开始 {shortTime(card.started_at)}</span> : null}
        {card.last_activity_at ? <span>活动 {shortTime(card.last_activity_at)}</span> : null}
        {card.step_count ? <span>{card.step_count} 步</span> : null}
        {card.tokens.total ? <span>{fmtTok(card.tokens.total)} tok</span> : null}
        <CopyChip value={card.thread_id} label={card.thread_id.slice(0, 8)} title={`点击复制线程 ID：${card.thread_id}`} />
        {card.rollout_path ? (
          <CopyChip value={card.rollout_path} label="记录路径" title={`点击复制会话记录路径：${card.rollout_path}`} />
        ) : null}
      </div>
      {card.recent_steps.length ? (
        <div className="sa-steps">
          {card.recent_steps.map((s, idx) => (
            <div key={`${s.at}-${idx}`} className={`sa-step st-${s.status}`}>
              <Terminal aria-hidden="true" />
              <span className="sa-sname">{s.name}</span>
              <span className="sa-sdet" title={s.detail}>{s.detail || '执行中'}</span>
            </div>
          ))}
        </div>
      ) : null}
      {card.conclusion ? (
        <div className="sa-conc">
          <div className="sa-conc-h">
            <span>结论</span>
            {longConclusion ? (
              <button type="button" className="sa-morebtn" onClick={() => setFullConclusion(!fullConclusion)}>
                {fullConclusion ? '收起' : '展开全文'}
              </button>
            ) : null}
          </div>
          <div className="sa-conc-body">
            <Md body={shownConclusion} dim={false} />
          </div>
        </div>
      ) : null}
      {card.artifacts.length ? (
        <div className="sa-arts">
          {card.artifacts.map((art: string) => (
            <span key={art} className="sa-art" title={art}>
              <FileCode2 aria-hidden="true" />
              <span>{art}</span>
            </span>
          ))}
        </div>
      ) : null}
      <div className="sa-foot">
        <Link to={`/subagents/${encodeURIComponent(card.thread_id)}`} className="sa-open">
          查看完整对话 <ExternalLink aria-hidden="true" />
        </Link>
      </div>
    </div>
  );
};

export const SubagentCards: React.FC<{
  topicKey?: string;
  subagents: SubagentCard[] | undefined;
  parentRunning: boolean;
  compact?: boolean;
}> = ({ topicKey, subagents, parentRunning, compact = false }) => {
  const list: SubagentCard[] = subagents ?? [];
  const activeCount: number = list.filter((c) => isSubagentActive(c.status)).length;
  const [open, setOpen] = useState<boolean>(() => activeCount > 0);
  const userToggled = useRef<boolean>(false);
  const prevActive = useRef<number>(activeCount);
  const [showAll, setShowAll] = useState<boolean>(false);
  const now: number = useTick(activeCount > 0 ? 15000 : 60000);
  useEffect(() => {
    const prev = prevActive.current;
    prevActive.current = activeCount;
    if (prev === 0 && activeCount > 0) {
      setOpen(true);
    } else if (prev > 0 && activeCount === 0 && !userToggled.current) {
      setOpen(false);
    }
  }, [activeCount]);
  if (!list.length) return null;
  const nameById = new Map<string, string>(list.map((c) => [c.thread_id, c.name]));
  const visible: SubagentCard[] = showAll ? list : list.slice(0, Math.max(2, activeCount));
  const hiddenCount: number = list.length - visible.length;
  return (
    <section className={`sa-wrap${compact ? ' is-compact' : ''}`} aria-label="子 Agent 列表">
      <button
        type="button"
        className="sa-bar"
        onClick={() => {
          userToggled.current = true;
          setOpen(!open);
        }}
        aria-expanded={open}
      >
        {open ? <ChevronDown /> : <ChevronRight />}
        <Bot className="sa-ic" aria-hidden="true" />
        <b>子 Agent</b>
        <span className="sa-cnt">{list.length}</span>
        {activeCount ? <span className="sa-pill st-run">{activeCount} 运行中</span> : null}
        <span className="sa-preview">
          {!open ? list.slice(0, 3).map((c) => c.name).join('、') : ''}
        </span>
      </button>
      {open ? (
        <div className="sa-list">
          {visible.map((c) => (
            <SubagentItem
              key={c.thread_id}
              card={c}
              topicKey={topicKey}
              parentRunning={parentRunning}
              now={now}
              parentName={c.parent_agent_id ? nameById.get(c.parent_agent_id) : undefined}
            />
          ))}
          {hiddenCount > 0 || showAll ? (
            <button type="button" className="sa-showall" onClick={() => setShowAll(!showAll)}>
              {showAll ? '收起其余子 Agent' : `展开其余 ${hiddenCount} 个子 Agent`}
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};
