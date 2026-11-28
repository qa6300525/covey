import React, { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, Bot, Brain, Check, ChevronDown, ChevronRight, Copy, FileCode2, Terminal } from 'lucide-react';
import type { SubagentToolCall, SubagentTurnView } from '@shared/api.interface';
import { useSubagent } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { Head } from './Shell';
import { useBack } from './navBack';
import { Md } from './Md';
import { fmtTok, hhmm } from './lib';
import { useTick } from './ui';
import { isSubagentActive, subagentStatusMeta } from './SubagentCards';
import './subagents.css';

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
  const { data, isLoading, isError, error } = useSubagent(tid);
  // “返回 T84”：就是从它的话题点进来的，真的后退（话题还停在刚才看的那张子 Agent 卡）；从别处来的才跳过去
  const parentUrl: string = data?.parent ? `/topics/${encodeURIComponent(data.parent.key)}` : '/';
  const backToParent = useBack(parentUrl, parentUrl);
  const [copiedKey, setCopiedKey] = useState<string>('');
  const active: boolean = !!data && isSubagentActive(data.card.status);
  const now: number = useTick(active ? 15000 : 60000);
  const copy = (k: string, val: string): void => {
    void navigator.clipboard?.writeText(val);
    setCopiedKey(k);
    window.setTimeout(() => setCopiedKey(''), 1500);
  };
  if (isLoading) {
    return (
      <div className="sad-page">
        <Head title="子 Agent 对话" back="/" />
        <p className="t3" style={{ padding: 24 }}>正在载入子 Agent 记录…</p>
      </div>
    );
  }
  if (isError || !data) {
    return (
      <div className="sad-page">
        <Head title="子 Agent 对话" back="/" />
        <p className="t3" style={{ padding: 24 }}>{error instanceof Error ? error.message : '没有找到这个子 Agent 记录'}</p>
      </div>
    );
  }
  const { card, parent, turns } = data;
  const meta = subagentStatusMeta(card.status);
  const backUrl: string = parent ? `/topics/${encodeURIComponent(parent.key)}` : '/';
  const idleMin: number = active && card.last_activity_at && now > card.last_activity_at
    ? Math.floor((now - card.last_activity_at) / 60)
    : 0;
  return (
    <div className="sad-page">
      <Head
        title={card.name}
        back={backUrl}
        badge={<span className={`sa-pill ${meta.cls}`}>{meta.label}</span>}
        right={
          <span className="a-hmeta">
            {card.model_name ? <span>{card.model_name}</span> : null}
            {card.tokens.total ? <span>{fmtTok(card.tokens.total)} tok</span> : null}
            {parent ? (
              <a role="button" className="btn sm" onClick={backToParent}>
                <ArrowLeft style={{ width: 13, height: 13 }} /> 返回 {parent.number ? `T${parent.number}` : '父话题'}
              </a>
            ) : null}
          </span>
        }
      />
      <div className="sad-scroll">
        <div className="sad-in">
          <div className="sad-banner">
            <div className="sad-bmeta">
              {parent ? (
                <span>
                  父话题：<Link to={backUrl} className="sad-link">{parent.number ? `T${parent.number} · ` : ''}{parent.title}</Link>
                </span>
              ) : null}
              {card.started_at ? <span>开始：{shortTime(card.started_at)}</span> : null}
              {card.last_activity_at ? <span>最后活动：{shortTime(card.last_activity_at)}</span> : null}
              {card.step_count ? <span>工具调用：{card.step_count} 次</span> : null}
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
                {card.artifacts.map((art: string) => (
                  <span key={art} className="sa-art" title={art}>
                    <FileCode2 aria-hidden="true" />
                    <span>{art}</span>
                  </span>
                ))}
              </div>
            ) : null}
          </div>
          <div className="feed sad-feed">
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
          </div>
        </div>
      </div>
    </div>
  );
};

export default SubagentPage;
