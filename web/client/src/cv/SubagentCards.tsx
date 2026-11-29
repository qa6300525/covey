import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bot, Check, ChevronDown, ChevronRight, Copy, ExternalLink, FileCode2, Square, Terminal } from 'lucide-react';
import type { SubagentCard } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { openFilePreview, parseLocalTextPath, type FileTarget } from './filePreview';
import { Md } from './Md';
import { fmtDur, fmtTok } from './lib';
import { sendAndWait } from './sendOp';
import { subagentPillText, timeLimitText } from './subagentWords';
import { ConfirmButton, useTick } from './ui';
import './subagents.css';

// 状态词照 docs/ui.md 第 3 节：在做、做完、停住了（没做成）、已停止（被停掉的）；刚起来还没出第一步的也算在做
const STATUS_META: Record<SubagentCard['status'], { label: string; cls: string }> = {
  preparing: { label: '在做', cls: 'st-run' },
  running: { label: '在做', cls: 'st-run' },
  waiting: { label: '等待中', cls: 'st-wait' },
  completed: { label: '做完', cls: 'st-done' },
  failed: { label: '停住了', cls: 'st-fail' },
  interrupted: { label: '已停止', cls: 'st-stop' },
};

export const isSubagentActive = (s: SubagentCard['status']): boolean =>
  s === 'preparing' || s === 'running' || s === 'waiting';

/** 没做成：停住了或被停掉了 */
const isSubagentOff = (s: SubagentCard['status']): boolean => s === 'failed' || s === 'interrupted';

/** 结论收起时的高度（约 6 行）；比它高不了多少的不折 */
const CONC_CLAMP = 132;

/** 结论：完整渲染后按高度折叠（按字数切 Markdown 会切在代码块、表格中间，后面整段画错） */
const Conclusion: React.FC<{ body: string }> = ({ body }) => {
  const ref = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<boolean>(false);
  const [tall, setTall] = useState<boolean>(false);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = ref.current;
    if (!el) return undefined;
    const measure = (): void => setTall(el.scrollHeight > CONC_CLAMP + 28);
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    // 代码高亮、图片载入后高度会变：盯着里面那层
    const ro = new ResizeObserver(measure);
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => ro.disconnect();
  }, [body]);
  return (
    <div className="sa-conc">
      <div className="sa-conc-h">
        <span>结论</span>
        {tall ? (
          <button type="button" className="sa-morebtn" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open ? '收起' : '展开全文'}
          </button>
        ) : null}
      </div>
      <div ref={ref} className={`sa-conc-body${tall && !open ? ' clamp' : ''}`} style={tall && !open ? { maxHeight: CONC_CLAMP } : undefined}>
        <Md body={body} dim={false} />
      </div>
    </div>
  );
};

/** 任务原文：先露两行；放不下的点一下展开全文（原来全文只在鼠标悬停时出，手机上看不了） */
const TaskLine: React.FC<{ task: string }> = ({ task }) => {
  const ref = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<boolean>(false);
  const [more, setMore] = useState<boolean>(false);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = ref.current;
    if (!el || open) return undefined;
    const measure = (): void => setMore(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [task, open]);
  if (!more) return <div ref={ref} className="sa-task">{task}</div>;
  return (
    <div
      ref={ref}
      className={`sa-task more${open ? ' open' : ''}`}
      role="button"
      tabIndex={0}
      aria-expanded={open}
      title={open ? '点一下收起' : '点一下看全文'}
      onClick={() => setOpen(!open)}
      onKeyDown={(e: React.KeyboardEvent) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        setOpen(!open);
      }}
    >
      {task}
    </div>
  );
};

/** 涉及的产物：本机路径点开预览（和正文里的路径一样），网址新标签打开，其余只显示 */
export const ArtifactChip: React.FC<{ art: string }> = ({ art }) => {
  const local: FileTarget | null = parseLocalTextPath(art);
  if (local) {
    return (
      <button type="button" className="sa-art go" title={`点击预览：${local.path}`} onClick={() => openFilePreview(local)}>
        <FileCode2 aria-hidden="true" />
        <span>{art}</span>
      </button>
    );
  }
  if (/^https?:\/\//iu.test(art)) {
    return (
      <a className="sa-art go" href={art} target="_blank" rel="noreferrer" title={art}>
        <FileCode2 aria-hidden="true" />
        <span>{art}</span>
      </a>
    );
  }
  return (
    <span className="sa-art" title={art}>
      <FileCode2 aria-hidden="true" />
      <span>{art}</span>
    </span>
  );
};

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
  const [stopping, setStopping] = useState<boolean>(false);
  const active: boolean = isSubagentActive(card.status);
  const canStopInvited: boolean = active && !!topicKey && card.thread_id.startsWith('at-');
  const meta = subagentStatusMeta(card.status);
  const idleMin: number = active && card.last_activity_at && now > card.last_activity_at
    ? Math.floor((now - card.last_activity_at) / 60)
    : 0;
  // 结束了的写一共用了多久（在做的看“活动”那一项）
  const usedSec: number = !active && card.ended_at && card.started_at && card.ended_at > card.started_at ? card.ended_at - card.started_at : 0;
  // 时限（v37）：在做的、超时停住的写出来，别的不写
  const limit: string = active || card.end_reason === 'timeout' ? timeLimitText(card) : '';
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
          <span className={`sa-pill ${meta.cls}`}>{subagentPillText(meta.label, card)}</span>
          {canStopInvited ? (
            <ConfirmButton className="sa-stop" confirm="确认停止" disabled={stopping} onConfirm={() => void onStopSubagent()} title="停止这个受邀子 Agent。停了接不回来，要再点一下">
              <Square />
              <span>{stopping ? '停止中…' : '停止'}</span>
            </ConfirmButton>
          ) : null}
        </span>
      </div>
      {active && !parentRunning ? (
        <div className="sa-detach">主对话这一轮已结束，子 Agent 仍在后台跟踪中</div>
      ) : null}
      {card.task ? <TaskLine task={card.task} /> : null}
      <div className="sa-meta">
        {card.started_at ? <span>开始 {shortTime(card.started_at)}</span> : null}
        {card.last_activity_at && (active || !usedSec) ? <span>活动 {shortTime(card.last_activity_at)}</span> : null}
        {usedSec > 0 ? <span>用时 {fmtDur(usedSec, false)}</span> : null}
        {limit ? <span>{limit}</span> : null}
        {card.step_count ? <span>{card.step_count} 步</span> : null}
        {card.tokens.total ? <span>{fmtTok(card.tokens.total)} tok</span> : null}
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
      {card.conclusion ? <Conclusion body={card.conclusion} /> : null}
      {card.artifacts.length ? (
        <div className="sa-arts">
          {card.artifacts.map((art: string) => <ArtifactChip key={art} art={art} />)}
        </div>
      ) : null}
      {/* 线程 ID 和记录路径是排查时才用的，放到最下面一行，不和开始时间、步数抢位置 */}
      <div className="sa-foot">
        <span className="sa-ids">
          <CopyChip value={card.thread_id} label={card.thread_id.slice(0, 8)} title={`点击复制线程 ID：${card.thread_id}`} />
          {card.rollout_path ? (
            <CopyChip value={card.rollout_path} label="记录路径" title={`点击复制会话记录路径：${card.rollout_path}`} />
          ) : null}
        </span>
        {/* 带上是从哪个话题点进来的：详情页还在载入或出错时，返回键也回这个话题 */}
        <Link to={`/subagents/${encodeURIComponent(card.thread_id)}`} state={topicKey ? { parent: topicKey } : undefined} className="sa-open">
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
  const doneCount: number = list.filter((c) => c.status === 'completed').length;
  const failedCount: number = list.filter((c) => c.status === 'failed').length;
  const stoppedCount: number = list.filter((c) => c.status === 'interrupted').length;
  const offCount: number = failedCount + stoppedCount;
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
    } else if (prev > 0 && activeCount === 0 && !userToggled.current && offCount === 0) {
      // 都做完了才自动收起；有没做成的留着展开，别让它悄悄被收起来
      setOpen(false);
    }
  }, [activeCount, offCount]);
  if (!list.length) return null;
  const nameById = new Map<string, string>(list.map((c) => [c.thread_id, c.name]));
  // 默认先列两个；在做的和没做成的都列出来
  const visible: SubagentCard[] = showAll ? list : list.filter((c, i) => i < 2 || isSubagentActive(c.status) || isSubagentOff(c.status));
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
        {/* 收起时也看得出成败：几个在做、几个做完、几个没做成 */}
        {activeCount ? <span className="sa-pill st-run">{activeCount} 在做</span> : null}
        {doneCount ? <span className="sa-pill st-done">{doneCount} 做完</span> : null}
        {failedCount ? <span className="sa-pill st-fail">{failedCount} 停住了</span> : null}
        {stoppedCount ? <span className="sa-pill st-stop">{stoppedCount} 已停止</span> : null}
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
