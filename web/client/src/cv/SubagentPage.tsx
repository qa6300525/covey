import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { ArrowDown, ArrowLeft, Bot, Brain, Check, ChevronDown, ChevronRight, Copy, Square, Terminal } from 'lucide-react';
import type { SubagentToolCall, SubagentTurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useSnapshot, useSubagent } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { Head } from './Head';
import { useBack } from './navBack';
import { Md } from './Md';
import { fmtDur, fmtTok, hhmm } from './lib';
import { sendAndWait } from './sendOp';
import { ConfirmButton, useTick } from './ui';
import { ArtifactChip, isSubagentActive, subagentStatusMeta } from './SubagentCards';
import { subagentPillText, timeLimitText } from './subagentWords';
import { subagentCardSig as cardSig, subagentPollMs } from './pollPlan';
import './subagents.css';

/** 离底这么近算在看最新的：新内容来了接着贴底 */
const NEAR_BOTTOM = 80;

const ToolCallRow: React.FC<{ tc: SubagentToolCall }> = ({ tc }) => {
  const [open, setOpen] = useState<boolean>(false);
  const hasOut: boolean = !!tc.output;
  return (
    <div className={`sad-tc st-${tc.status}`}>
      <button
        type="button"
        className="sad-tc-h"
        onClick={() => hasOut && setOpen(!open)}
        disabled={!hasOut}
        aria-expanded={hasOut ? open : undefined}
      >
        {hasOut ? (open ? <ChevronDown /> : <ChevronRight />) : <span className="sad-tc-sp" />}
        <Terminal className="sad-tc-ic" aria-hidden="true" />
        <span className="sad-tc-name">{tc.name}</span>
        <span className="sad-tc-det" title={tc.detail}>{tc.detail || '（无参数摘要）'}</span>
        {tc.error ? <span className="sad-tc-err">出错</span> : null}
      </button>
      {open && hasOut ? (
        <pre className="sad-tc-out">{tc.output}</pre>
      ) : null}
    </div>
  );
};

const TurnBlock: React.FC<{ turn: SubagentTurnView }> = ({ turn }) => {
  const [thinkOpen, setThinkOpen] = useState<boolean>(false);
  const [toolsOpen, setToolsOpen] = useState<boolean>(turn.tool_calls.length <= 5);
  if (turn.role === 'owner') {
    return (
      <div className="um" data-seq={turn.seq}>
        <div className="um-tx">
          <span className="a-who">主对话派发任务</span>
          <Md body={turn.body} said />
        </div>
        <span className="tm">{hhmm(turn.started_at)}</span>
      </div>
    );
  }
  return (
    <div className="msg sad-msg" data-seq={turn.seq}>
      <div className="who">
        <span className="avc"><Bot style={{ width: 13, height: 13 }} /></span>
        <b>子 Agent</b>
        <span>{hhmm(turn.ended_at || turn.started_at)}</span>
        {turn.status === 'running' ? <span className="sa-pill st-run">在做</span> : null}
      </div>
      {turn.thinking.length ? (
        <div className="sad-fold">
          <button type="button" className="sad-fold-h" onClick={() => setThinkOpen(!thinkOpen)} aria-expanded={thinkOpen}>
            {thinkOpen ? <ChevronDown /> : <ChevronRight />}
            <Brain aria-hidden="true" />
            <span>思考过程（{turn.thinking.length} 段）</span>
          </button>
          {thinkOpen ? (
            <div className="sad-think-list">
              {turn.thinking.map((th: string, idx: number) => (
                <blockquote key={idx} className="sad-think">{th}</blockquote>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
      {turn.tool_calls.length ? (
        <div className="sad-fold">
          <button type="button" className="sad-fold-h" onClick={() => setToolsOpen(!toolsOpen)} aria-expanded={toolsOpen}>
            {toolsOpen ? <ChevronDown /> : <ChevronRight />}
            <Terminal aria-hidden="true" />
            <span>工具调用（{turn.tool_calls.length} 次）</span>
          </button>
          {toolsOpen ? (
            <div className="sad-tcs">
              {turn.tool_calls.map((tc: SubagentToolCall, idx: number) => (
                <ToolCallRow key={`${tc.id}-${idx}`} tc={tc} />
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
      {turn.body ? <Md body={turn.body} dim={false} /> : null}
    </div>
  );
};

const SubagentPage: React.FC = () => {
  const { tid = '' } = useParams();
  const desktop: boolean = useIsDesktop();
  const { data, isLoading, isError, error, refetch } = useSubagent(tid);
  // 结束了的不再轮询（T86 体检第 10 条）；快照里父话题的这张卡变了（又在做了、有新活动），说明这里旧了，取一次
  const { data: snap } = useSnapshot();
  const parentKey: string = data?.parent?.key ?? '';
  const snapCard = parentKey ? snap?.topics.find((t) => t.key === parentKey)?.subagents?.find((c) => c.thread_id === tid) : undefined;
  const snapSig: string = snapCard ? cardSig(snapCard) : '';
  useEffect(() => {
    if (!data || !snapSig || snapSig === cardSig(data.card)) return;
    if (subagentPollMs(data.card, Date.now() / 1000) === false) void refetch();
    // 只看快照里那张卡的变化：详情取回来以后两边一样，不会接着取
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [snapSig]);
  // 从哪个话题的卡片点进来的（SubagentCards 的链接带着）：数据还没到或取不到时，返回键也回那个话题，不去看板
  const fromTopic: unknown = (useLocation().state as { parent?: unknown } | null)?.parent;
  const fromUrl: string = typeof fromTopic === 'string' && fromTopic ? `/topics/${encodeURIComponent(fromTopic)}` : '/board';
  // “返回 T84”：就是从它的话题点进来的，真的后退（话题还停在刚才看的那张子 Agent 卡）；从别处来的才跳过去
  const parentUrl: string = data?.parent ? `/topics/${encodeURIComponent(data.parent.key)}` : fromUrl;
  const backToParent = useBack(parentUrl, parentUrl);
  const [copiedKey, setCopiedKey] = useState<string>('');
  const [stopping, setStopping] = useState<boolean>(false);
  const active: boolean = !!data && isSubagentActive(data.card.status);
  const now: number = useTick(active ? 15000 : 60000);
  const copy = (k: string, val: string): void => {
    void navigator.clipboard?.writeText(val);
    setCopiedKey(k);
    window.setTimeout(() => setCopiedKey(''), 1500);
  };

  // 在做的：打开就到最新，新内容来了接着贴底；你往上翻了就不拉回去，给一个“回到最新”。结束了的从头看
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef<boolean>(false);
  const placed = useRef<boolean>(false);
  const [away, setAway] = useState<boolean>(false);
  const last: SubagentTurnView | undefined = data?.turns[data.turns.length - 1];
  const signal: string = `${data?.turns.length ?? 0}:${last?.body.length ?? 0}:${last?.tool_calls.length ?? 0}:${last?.thinking.length ?? 0}`;
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = scroller.current;
    if (!el || !data) return;
    if (!placed.current) {
      placed.current = true;
      stick.current = active;
    }
    if (stick.current) el.scrollTop = el.scrollHeight;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signal, !!data]);
  useEffect(() => {
    placed.current = false;
    stick.current = false;
    setAway(false);
  }, [tid]);
  const onScroll = (): void => {
    const el: HTMLDivElement | null = scroller.current;
    if (!el) return;
    const near: boolean = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM;
    stick.current = near && active;
    setAway(active && !near);
  };
  const toLatest = (): void => {
    const el: HTMLDivElement | null = scroller.current;
    if (!el) return;
    stick.current = true;
    setAway(false);
    el.scrollTop = el.scrollHeight;
  };

  if (isLoading) {
    return (
      <div className="sad-page">
        <Head title="子 Agent 对话" back={fromUrl} />
        <p className="t3" style={{ padding: 24 }}>正在载入子 Agent 记录…</p>
      </div>
    );
  }
  if (isError || !data) {
    return (
      <div className="sad-page">
        <Head title="子 Agent 对话" back={fromUrl} />
        <p className="t3" style={{ padding: 24 }}>{error instanceof Error ? error.message : '没有找到这个子 Agent 记录'}</p>
      </div>
    );
  }
  const { card, parent, turns } = data;
  const meta = subagentStatusMeta(card.status);
  const backUrl: string = parent ? `/topics/${encodeURIComponent(parent.key)}` : fromUrl;
  const idleMin: number = active && card.last_activity_at && now > card.last_activity_at
    ? Math.floor((now - card.last_activity_at) / 60)
    : 0;
  const usedSec: number = !active && card.ended_at && card.started_at && card.ended_at > card.started_at ? card.ended_at - card.started_at : 0;
  // 这里列出来的步数比它一共做的少：记录只留最近的若干步
  const shownSteps: number = turns.reduce((n: number, t: SubagentTurnView) => n + t.tool_calls.length, 0);
  const cutSteps: boolean = shownSteps > 0 && card.step_count > shownSteps;
  // 能在这里停的只有 @ 出来的子 Agent（和卡片上的停止是同一个操作）
  const canStop: boolean = active && !!parent && card.thread_id.startsWith('at-');
  const onStop = async (): Promise<void> => {
    if (!parent || stopping) return;
    setStopping(true);
    await sendAndWait(
      { op_id: newOpId(), kind: 'council_stop', topic_key: parent.key, payload: { council_id: card.thread_id } },
      `已停止子 Agent ${card.name}`,
    );
    setStopping(false);
  };
  const stopBtn: React.ReactNode = canStop ? (
    <ConfirmButton className="btn sm" confirm="确认停止" disabled={stopping} onConfirm={() => void onStop()} title="停止这个子 Agent。停了接不回来，要再点一下">
      <Square style={{ width: 11, height: 11 }} /> {stopping ? '停止中…' : '停止'}
    </ConfirmButton>
  ) : null;
  return (
    <div className="sad-page">
      <Head
        title={card.name}
        back={backUrl}
        badge={<span className={`sa-pill ${meta.cls}`}>{subagentPillText(meta.label, card)}</span>}
        right={desktop ? (
          <span className="a-hmeta">
            {card.model_name ? <span>{card.model_name}</span> : null}
            {card.tokens.total ? <span>{fmtTok(card.tokens.total)} tok</span> : null}
            {stopBtn}
            {parent ? (
              <a role="button" className="btn sm" onClick={backToParent}>
                <ArrowLeft style={{ width: 13, height: 13 }} /> 返回 {parent.number ? `T${parent.number}` : '父话题'}
              </a>
            ) : null}
          </span>
        ) : stopBtn /* 手机顶栏只放名字、状态和停止：左上角的返回键就是回父话题，模型和 token 在下面那一栏 */}
      />
      <div className="sad-scroll" ref={scroller} onScroll={onScroll}>
        <div className="sad-in">
          <div className="sad-banner">
            <div className="sad-bmeta">
              {parent ? (
                <span>
                  父话题：<Link to={backUrl} className="sad-link">{parent.number ? `T${parent.number} · ` : ''}{parent.title}</Link>
                </span>
              ) : null}
              {!desktop && card.model_name ? <span>{card.model_name}</span> : null}
              {card.started_at ? <span>开始：{shortTime(card.started_at)}</span> : null}
              {card.last_activity_at && (active || !usedSec) ? <span>最后活动：{shortTime(card.last_activity_at)}</span> : null}
              {usedSec > 0 ? <span>用时：{fmtDur(usedSec, false)}</span> : null}
              {(active || card.end_reason === 'timeout') && timeLimitText(card) ? <span>{timeLimitText(card)}</span> : null}
              {card.step_count ? <span>工具调用：{card.step_count} 次</span> : null}
              {!desktop && card.tokens.total ? <span>{fmtTok(card.tokens.total)} tok</span> : null}
              {idleMin >= 10 ? <span className="sa-pill st-wait">已 {idleMin} 分钟无活动</span> : null}
            </div>
            <div className="sad-bactions">
              <button type="button" className="sa-copy" onClick={() => copy('tid', card.thread_id)}>
                {copiedKey === 'tid' ? <Check /> : <Copy />}
                <span>{copiedKey === 'tid' ? '已复制线程 ID' : `线程 ${card.thread_id}`}</span>
              </button>
              {card.rollout_path ? (
                <button type="button" className="sa-copy" onClick={() => copy('path', card.rollout_path)} title={card.rollout_path}>
                  {copiedKey === 'path' ? <Check /> : <Copy />}
                  <span>{copiedKey === 'path' ? '已复制路径' : '复制会话记录路径'}</span>
                </button>
              ) : null}
            </div>
            {card.artifacts.length ? (
              <div className="sa-arts">
                {card.artifacts.map((art: string) => <ArtifactChip key={art} art={art} />)}
              </div>
            ) : null}
          </div>
          <div className="feed sad-feed">
            {cutSteps ? (
              <p className="sad-note">这里是最近 {shownSteps} 步，它一共做了 {card.step_count} 步；更早的在会话记录里{card.rollout_path ? '（上面可以复制路径）' : ''}。</p>
            ) : null}
            {turns.length ? (
              turns.map((t: SubagentTurnView) => <TurnBlock key={t.key} turn={t} />)
            ) : (
              <p className="t3" style={{ textAlign: 'center', padding: 24 }}>
                {card.conclusion ? '以下是子 Agent 交回的结论：' : '暂无同步到的对话轮次，稍候会自动刷新。'}
              </p>
            )}
            {!turns.length && card.conclusion ? (
              <div className="msg sad-msg">
                <Md body={card.conclusion} dim={false} />
              </div>
            ) : null}
            {away ? (
              <button type="button" className="btn sm sad-latest" onClick={toLatest}>
                <ArrowDown style={{ width: 13, height: 13 }} /> 回到最新
              </button>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
};

export default SubagentPage;
