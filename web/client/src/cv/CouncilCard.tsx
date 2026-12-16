import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Columns2,
  CornerUpLeft,
  Gavel,
  Loader2,
  MessageSquare,
  Send,
  Sparkles,
  Square,
  User,
} from 'lucide-react';
import type { CouncilEntry, CouncilMessage, CouncilParticipant, CouncilView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Md } from './Md';
import { fmtDur } from './lib';
import { ConfirmButton } from './ui';
import { useSendAndWait } from './sendOp';
import { ANGLE_LABEL } from './CouncilPicker';
import './council.css';

const isLive = (c: CouncilView): boolean =>
  c.status === 'running' || c.status === 'awaiting_owner' || c.status === 'synthesizing';

function statusIcon(status: CouncilEntry['status']): React.ReactNode {
  if (status === 'done') return <CheckCircle2 />;
  if (status === 'running') return <Loader2 className="mc-spin" />;
  return <AlertTriangle />;
}

function totalSeconds(c: CouncilView): number | null {
  if (!c.created_at) return null;
  const end = c.ended_at ?? c.updated_at;
  if (!end || end < c.created_at) return null;
  return Math.max(1, Math.round(end - c.created_at));
}

function speakerInitials(label: string): string {
  const clean = label.trim();
  if (!clean) return 'AI';
  const lower = clean.toLowerCase();
  if (lower.includes('claude')) return 'CL';
  if (lower.includes('gpt') || lower.includes('codex')) return 'GP';
  if (lower.includes('gemini')) return 'GM';
  if (lower.includes('seed') || lower.includes('doubao')) return 'SD';
  return Array.from(clean).slice(0, 2).join('').toUpperCase();
}

function speakerTone(harness: string, idx: number): string {
  const h = harness.toLowerCase();
  if (h === 'claude') return 'tone-claude';
  if (h === 'codex') return 'tone-codex';
  if (h === 'agy') return 'tone-agy';
  if (h === 'maso') return 'tone-maso';
  return `tone-${idx % 4}`;
}

export const CouncilCard: React.FC<{
  council: CouncilView;
  topicKey: string;
}> = ({ council, topicKey }) => {
  const desktop: boolean = useIsDesktop();
  const live: boolean = isLive(council);
  const isChatroom: boolean = council.mode === 'chatroom' || (council.messages?.length ?? 0) > 0;
  const [open, setOpen] = useState<boolean>(() => live);
  const userToggled = useRef<boolean>(false);
  const prevStatus = useRef<string>(council.status);
  const [round, setRound] = useState<number>(() => (council.current_round >= 2 ? 2 : 1));
  const [activeKey, setActiveKey] = useState<string>(() => council.participants[0]?.key ?? '');
  const [compare, setCompare] = useState<boolean>(false);
  const [showBrief, setShowBrief] = useState<boolean>(false);
  const [stopping, setStopping] = useState<boolean>(false);
  const [sayText, setSayText] = useState<string>('');
  const [targetKeys, setTargetKeys] = useState<string[]>([]);
  const [sendingSay, setSendingSay] = useState<boolean>(false);
  const [deciding, setDeciding] = useState<boolean>(false);
  const streamEndRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  // 自动折叠：从进行中变为已完成时，若用户没手动固定，自动收起为紧凑摘要条
  useEffect(() => {
    const wasLive =
      prevStatus.current === 'running' ||
      prevStatus.current === 'awaiting_owner' ||
      prevStatus.current === 'synthesizing';
    prevStatus.current = council.status;
    if (wasLive && council.status === 'done' && !userToggled.current) {
      setOpen(false);
    } else if (live && !open && !userToggled.current) {
      setOpen(true);
    }
  }, [council.status, live, open]);

  // 进入第 2 轮时自动切到第 2 轮 Tab（经典模式）
  useEffect(() => {
    if (council.stage === 'round_2') setRound(2);
  }, [council.stage]);

  const roundEntries: CouncilEntry[] = useMemo(
    () => council.entries.filter((e: CouncilEntry) => e.round === round),
    [council.entries, round],
  );

  useEffect(() => {
    if (!roundEntries.length) return;
    const cur = roundEntries.find((e: CouncilEntry) => e.key === activeKey);
    if (!cur) {
      const firstDone = roundEntries.find((e: CouncilEntry) => e.status === 'done');
      setActiveKey((firstDone ?? roundEntries[0]).key);
    }
  }, [roundEntries, activeKey]);

  const r1Entries = useMemo(() => council.entries.filter((e: CouncilEntry) => e.round === 1), [council.entries]);
  const r2Entries = useMemo(() => council.entries.filter((e: CouncilEntry) => e.round === 2), [council.entries]);
  const r1Done = r1Entries.filter((e: CouncilEntry) => e.status === 'done').length;
  const r2Done = r2Entries.filter((e: CouncilEntry) => e.status === 'done').length;
  const totalP = council.participants.length || r1Entries.length;
  const participantNames = council.participants.map((p: CouncilParticipant) => p.label).join('、');
  const dur = totalSeconds(council);
  const activeEntry = roundEntries.find((e: CouncilEntry) => e.key === activeKey) ?? roundEntries[0];

  const participantIndexMap = useMemo(() => {
    const m = new Map<string, number>();
    council.participants.forEach((p: CouncilParticipant, idx: number) => m.set(p.key, idx));
    return m;
  }, [council.participants]);

  const sendAndWait = useSendAndWait();
  const [optimisticSay, setOptimisticSay] = useState<{ text: string; at: number } | null>(null);
  const onToggle = (): void => {
    userToggled.current = true;
    setOpen(!open);
  };

  useEffect(() => {
    if (!optimisticSay) return;
    const echoed = (council.messages ?? []).some(
      (m: CouncilMessage) => m.role === 'owner' && m.body.trim() === optimisticSay.text.trim(),
    );
    if (echoed) setOptimisticSay(null);
  }, [council.messages, optimisticSay]);

  const onStop = async (): Promise<void> => {
    setStopping(true);
    await sendAndWait(
      { op_id: newOpId(), kind: 'council_stop', topic_key: topicKey, payload: { council_id: council.id } },
      '已发出：停止多模型讨论',
    );
    setStopping(false);
  };

  const toggleTarget = (key: string): void => {
    setTargetKeys((prev: string[]) => (prev.includes(key) ? prev.filter((k: string) => k !== key) : [...prev, key]));
  };

  const pickReplyTarget = (key: string): void => {
    if (key && key !== 'moderator' && key !== 'owner') {
      setTargetKeys([key]);
    }
    inputRef.current?.focus();
  };

  const onSendInterject = async (): Promise<void> => {
    const clean = sayText.trim();
    if (!clean || sendingSay) return;
    setSendingSay(true);
    setOptimisticSay({ text: clean, at: Date.now() });
    const payload: Record<string, unknown> = {
      council_id: council.id,
      text: clean,
      ...(targetKeys.length ? { target_keys: targetKeys } : {}),
    };
    const status = await sendAndWait(
      { op_id: newOpId(), kind: 'council_say', topic_key: topicKey, payload },
      '已发出讨论室插话',
    );
    setSendingSay(false);
    if (status === 'done') {
      setSayText('');
      setTargetKeys([]);
    } else {
      setOptimisticSay(null);
    }
  };

  const onDecide = async (): Promise<void> => {
    if (deciding) return;
    setDeciding(true);
    const note = sayText.trim();
    const payload: Record<string, unknown> = {
      council_id: council.id,
      ...(note ? { text: note } : {}),
    };
    const status = await sendAndWait(
      { op_id: newOpId(), kind: 'council_decide', topic_key: topicKey, payload },
      '已请主模型汇总决断',
    );
    setDeciding(false);
    if (status === 'done' && note) {
      setSayText('');
    }
  };

  const statusText: string = isChatroom
    ? council.status === 'running'
      ? council.stage === 'framing'
        ? '讨论室 · 主持人正在拆解议题'
        : council.stage === 'opening'
          ? '讨论室 · 各模型盲态独立立论中'
          : council.stage === 'interject_reply'
            ? '讨论室 · 受邀模型正在回应你的插话'
            : council.stage === 'tiebreaker'
              ? '讨论室 · 仲裁模型正在兜底裁决'
              : '讨论室 · 短气泡交叉交锋中'
      : council.status === 'awaiting_owner'
        ? '讨论室 · 等你插话追问或请主模型决断'
        : council.status === 'synthesizing'
          ? '讨论室 · 主模型正在收敛决断'
          : council.status === 'done'
            ? '讨论聊天室已决断完成'
            : council.status === 'stopped'
              ? '讨论聊天室已停止'
              : '讨论聊天室未能完成'
    : council.status === 'running'
      ? council.stage === 'briefing'
        ? '主模型正在收集话题与代码背景'
        : council.stage === 'round_2'
          ? '第 2 轮交叉互评中'
          : '第 1 轮独立评审中'
      : council.status === 'synthesizing'
        ? '主模型正在汇总定稿'
        : council.status === 'done'
          ? '多模型讨论做完了'
          : council.status === 'stopped'
            ? '多模型讨论已停止'
            : '多模型讨论未能完成';

  // Classic stepper classes
  const hasBriefStage: boolean = council.stage === 'briefing' || !!council.brief;
  const briefStepClass: string = council.stage === 'briefing' ? 'active' : council.brief ? 'done' : '';
  const r1StepClass: string =
    council.stage === 'briefing'
      ? ''
      : council.stage === 'round_1'
        ? 'active'
        : 'done';
  const r2StepClass =
    council.stage === 'round_2'
      ? 'active'
      : council.stage === 'synthesizing' || council.stage === 'done'
        ? 'done'
        : '';
  const synthStepClass =
    council.stage === 'synthesizing' ? 'active' : council.stage === 'done' ? 'done' : '';

  // Chatroom 5-step stepper classes
  const stepRank: number =
    council.stage === 'framing'
      ? 1
      : council.stage === 'opening'
        ? 2
        : council.stage === 'debate'
          ? 3
          : council.stage === 'tiebreaker'
            ? (council.rounds >= 2 ? 3 : 2)
            : council.stage === 'awaiting_owner' || council.stage === 'interject_reply'
            ? 4
            : council.stage === 'synthesizing'
              ? 5
              : council.stage === 'done'
                ? 6
                : 0;

  const stepCls = (n: number): string => (stepRank > n ? 'done' : stepRank === n ? 'active' : '');

  const renderEntry = (entry: CouncilEntry, showHeader: boolean): React.ReactNode => {
    const part = council.participants.find((p: CouncilParticipant) => p.key === entry.key);
    const roundWord = entry.round === 1 ? '第 1 轮独立评审' : '第 2 轮交叉互评';
    return (
      <div key={`${entry.round}-${entry.key}`}>
        {showHeader ? (
          <div className="mc-entry-hd">
            <b>{entry.label}</b>
            {part?.harness_title ? <span>{part.harness_title}</span> : null}
            <span>· {roundWord}</span>
            {entry.seconds ? <span>· {fmtDur(entry.seconds)}</span> : null}
          </div>
        ) : null}
        {entry.status === 'done' && entry.body ? (
          <Md body={entry.body} dim={false} />
        ) : entry.status === 'running' ? (
          <div className="mc-empty">
            <Loader2 className="mc-spin" style={{ width: 14, height: 14, color: 'var(--a1)' }} />
            <span>{entry.label} 正在思考并审阅上下文…</span>
          </div>
        ) : entry.status === 'pending' ? (
          <div className="mc-empty">
            <span>等待第 1 轮全部完成后开始互评…</span>
          </div>
        ) : (
          <div className="mc-empty">
            <AlertTriangle style={{ width: 14, height: 14, color: 'var(--wait)' }} />
            <span>{entry.error || '本轮未返回结果'}</span>
          </div>
        )}
      </div>
    );
  };

  const renderChatBubble = (msg: CouncilMessage): React.ReactNode => {
    const isMod = msg.role === 'moderator';
    const isOwner = msg.role === 'owner';
    const pIdx = participantIndexMap.get(msg.speaker_key) ?? 0;
    const avatarCls = isMod ? 'mod' : isOwner ? 'own' : speakerTone(msg.harness, pIdx);
    const stageBadge =
      msg.stage === 'framing'
        ? '主持拆题'
        : msg.stage === 'opening'
          ? '首轮立论'
          : msg.stage === 'debate'
            ? '交叉交锋'
            : msg.stage === 'interject_reply'
              ? '追问回应'
              : msg.stage === 'tiebreaker'
                ? '仲裁兜底'
                : '';
    const canReplyTo =
      !isMod && !isOwner && msg.status === 'done' && (council.status === 'awaiting_owner' || council.status === 'running');

    return (
      <div
        key={msg.id}
        className={`mc-bubble role-${msg.role} st-${msg.status}${isOwner ? ' is-owner' : ''}`}
        data-testid="council-bubble"
      >
        <div className={`mc-b-avatar ${avatarCls}`} aria-hidden="true">
          {isMod ? <Sparkles /> : isOwner ? <User /> : speakerInitials(msg.speaker_label)}
        </div>
        <div className="mc-b-main">
          <div className="mc-b-head">
            <b className="mc-b-name">
              {isMod ? `主持人 · ${msg.speaker_label || '主模型'}` : isOwner ? msg.speaker_label || '你' : msg.speaker_label}
            </b>
            {stageBadge ? <span className="mc-b-tag">{stageBadge}</span> : null}
            {msg.reply_to ? <span className="mc-b-reply">↪ 回应 {msg.reply_to}</span> : null}
            {msg.seconds ? <span className="mc-b-sec">{fmtDur(msg.seconds)}</span> : null}
            {canReplyTo ? (
              <button
                type="button"
                className="mc-b-act"
                onClick={() => pickReplyTarget(msg.speaker_key)}
                title={`点名追问 ${msg.speaker_label}`}
              >
                <CornerUpLeft />
                点名追问
              </button>
            ) : null}
          </div>
          <div className="mc-b-content">
            {msg.status === 'done' && msg.body ? (
              <Md body={msg.body} dim={false} />
            ) : msg.status === 'running' ? (
              <div className="mc-b-thinking">
                <Loader2 className="mc-spin" />
                <span>{msg.speaker_label} 正在只读核查上下文并组织观点…</span>
              </div>
            ) : (
              <div className="mc-b-thinking warn">
                <AlertTriangle />
                <span>{msg.error || '本轮未返回结果'}</span>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  };

  const chatMessages: CouncilMessage[] = council.messages ?? [];
  const agenda = council.agenda;
  const canInteract: boolean = isChatroom && (council.status === 'awaiting_owner' || council.status === 'running');

  return (
    <div
      className={`mc-card${open ? ' open' : ''}${live ? ' is-live' : ''}${council.status === 'awaiting_owner' ? ' is-waiting' : ''}`}
      data-council={council.id}
      data-testid="council-card"
    >
      <div className="mc-card-bar">
        <button type="button" className="mc-card-toggle" onClick={onToggle} aria-expanded={open}>
          {open ? <ChevronDown /> : <ChevronRight />}
          {isChatroom ? <MessageSquare className="mc-spark" /> : <Sparkles className="mc-spark" />}
          <span className="mc-card-summary">
            <b>{statusText}</b>
            {agenda?.title ? ` · ${agenda.title}` : ''}
            {!isChatroom ? ` · ${council.rounds} 轮` : ''}
            {!isChatroom && ANGLE_LABEL[council.angle] ? ` · ${ANGLE_LABEL[council.angle]}` : ''}
            {participantNames ? ` · ${participantNames}` : ''}
            {dur ? `（${fmtDur(dur)}）` : ''}
          </span>
          <span className="mc-card-expand">{open ? '收起' : isChatroom ? '展开讨论聊天室' : '展开原始讨论'}</span>
        </button>
        {live && (council.status === 'running' || council.status === 'awaiting_owner') ? (
          <ConfirmButton
            className="btn sm"
            confirm="确认停止"
            onConfirm={() => void onStop()}
            disabled={stopping}
            title="停止本场多模型讨论。停了不可恢复，需再点一次确认"
          >
            <Square style={{ width: 11, height: 11 }} />
            {stopping ? '停止中…' : '停止'}
          </ConfirmButton>
        ) : null}
      </div>

      {open ? (
        isChatroom ? (
          <>
            <div className="mc-stepper">
              <span className={`mc-step ${stepCls(1)}`}>
                {stepCls(1) === 'done' ? <CheckCircle2 /> : stepCls(1) === 'active' ? <Loader2 className="mc-spin" /> : null}
                ① 主持拆题
              </span>
              <span className="mc-arrow">→</span>
              <span className={`mc-step ${stepCls(2)}`}>
                {stepCls(2) === 'done' ? <CheckCircle2 /> : stepCls(2) === 'active' ? <Loader2 className="mc-spin" /> : null}
                ② 盲态立论 {r1Done}/{totalP}
              </span>
              {council.rounds >= 2 ? (
                <>
                  <span className="mc-arrow">→</span>
                  <span className={`mc-step ${stepCls(3)}`}>
                    {stepCls(3) === 'done' ? <CheckCircle2 /> : stepCls(3) === 'active' ? <Loader2 className="mc-spin" /> : null}
                    ③ 气泡交锋 {r2Done}/{totalP}
                  </span>
                </>
              ) : null}
              <span className="mc-arrow">→</span>
              <span className={`mc-step ${stepCls(4)}`}>
                {stepCls(4) === 'done' ? <CheckCircle2 /> : stepCls(4) === 'active' ? <MessageSquare /> : null}
                ④ 随时插话
              </span>
              <span className="mc-arrow">→</span>
              <span className={`mc-step ${stepCls(5)}`}>
                {stepCls(5) === 'done' ? <CheckCircle2 /> : stepCls(5) === 'active' ? <Loader2 className="mc-spin" /> : null}
                ⑤ 主模型决断
              </span>
              {council.brief ? (
                <button
                  type="button"
                  className={`mc-pill-btn mc-brief-right${showBrief ? ' on' : ''}`}
                  onClick={() => setShowBrief(!showBrief)}
                >
                  {showBrief ? '返回对话流' : '背景事实包'}
                </button>
              ) : null}
            </div>

            {showBrief && council.brief ? (
              <div className="mc-body">
                <div className="mc-entry-hd">
                  <b>评审背景事实包</b>
                  <span>· 已同步提供给所有受邀模型</span>
                </div>
                <Md body={council.brief} dim={false} />
              </div>
            ) : (
              <div className="mc-stream">
                {agenda && agenda.focus_points.length > 0 ? (
                  <div className="mc-agenda-box">
                    <div className="mc-agenda-title">本场核心讨论点</div>
                    <div className="mc-agenda-pts">
                      {agenda.focus_points.map((pt: string, idx: number) => (
                        <span key={idx} className="mc-agenda-pt">
                          <b>{idx + 1}.</b> {pt}
                        </span>
                      ))}
                    </div>
                  </div>
                ) : null}

                {chatMessages.length > 0 ? (
                  chatMessages.map((m: CouncilMessage) => renderChatBubble(m))
                ) : (
                  <div className="mc-empty">
                    <Loader2 className="mc-spin" style={{ width: 14, height: 14, color: 'var(--a1)' }} />
                    <span>主持人正在只读查看工作区背景并拆解讨论议题…</span>
                  </div>
                )}

                {optimisticSay ? (
                  <div className="mc-chat-msg is-owner" style={{ opacity: 0.78 }} data-testid="council-optimistic-say">
                    <div className="mc-chat-head">
                      <span className="mc-chat-av"><User /></span>
                      <b>你</b>
                      <span className="short">发送中…</span>
                    </div>
                    <div className="mc-chat-body"><Md body={optimisticSay.text} dim={false} /></div>
                  </div>
                ) : null}
                {council.error ? <div className="mc-err">{council.error}</div> : null}
                <div ref={streamEndRef} />
              </div>
            )}

            {canInteract ? (
              <div className="mc-chat-foot" data-testid="council-interject-bar">
                <div className="mc-target-bar">
                  <span className="mc-target-lbl">插话对象：</span>
                  <button
                    type="button"
                    className={`mc-target-pill${targetKeys.length === 0 ? ' on' : ''}`}
                    onClick={() => setTargetKeys([])}
                  >
                    全体受邀模型
                  </button>
                  {council.participants.map((p: CouncilParticipant) => {
                    const picked = targetKeys.includes(p.key);
                    return (
                      <button
                        type="button"
                        key={p.key}
                        className={`mc-target-pill${picked ? ' on' : ''}`}
                        onClick={() => toggleTarget(p.key)}
                      >
                        @{p.label}
                      </button>
                    );
                  })}
                </div>
                <div className="mc-input-row">
                  <textarea
                    ref={inputRef}
                    className="mc-chat-input"
                    rows={1}
                    value={sayText}
                    onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setSayText(e.target.value)}
                    onKeyDown={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
                      if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault();
                        void onSendInterject();
                      }
                    }}
                    placeholder={
                      targetKeys.length > 0
                        ? '输入追问内容（Enter 发送给点名模型，Shift+Enter 换行）…'
                        : '随时插话补充约束或追问分歧（Enter 发送插话，也可在右侧直接请主模型决断）…'
                    }
                  />
                  <button
                    type="button"
                    className="btn sm"
                    disabled={!sayText.trim() || sendingSay}
                    onClick={() => void onSendInterject()}
                    title="把你的追问发进讨论聊天室，让受邀模型接着回应"
                  >
                    <Send style={{ width: 12, height: 12 }} />
                    {sendingSay ? '发送中…' : '发送插话'}
                  </button>
                  <button
                    type="button"
                    className="btn sm pri"
                    disabled={deciding}
                    onClick={() => void onDecide()}
                    title="结束自由交锋，请当前话题主模型综合所有观点与你的插话给出最终决断"
                    data-testid="council-decide-btn"
                  >
                    <Gavel style={{ width: 12, height: 12 }} />
                    {deciding ? '提交中…' : '请主模型决断'}
                  </button>
                </div>
              </div>
            ) : null}
          </>
        ) : (
          <>
            <div className="mc-stepper">
              {hasBriefStage ? (
                <>
                  <span className={`mc-step ${briefStepClass}`}>
                    {briefStepClass === 'done' ? <CheckCircle2 /> : <Loader2 className="mc-spin" />}
                    ⓪ 背景收集
                  </span>
                  <span className="mc-arrow">→</span>
                </>
              ) : null}
              <span className={`mc-step ${r1StepClass}`}>
                {r1StepClass === 'done' ? <CheckCircle2 /> : r1StepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
                ① 独立评审 {r1Done}/{totalP}
              </span>
              {council.rounds >= 2 ? (
                <>
                  <span className="mc-arrow">→</span>
                  <span className={`mc-step ${r2StepClass}`}>
                    {r2StepClass === 'done' ? <CheckCircle2 /> : r2StepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
                    ② 交叉互评 {r2Done}/{totalP}
                  </span>
                </>
              ) : null}
              <span className="mc-arrow">→</span>
              <span className={`mc-step ${synthStepClass}`}>
                {synthStepClass === 'done' ? <CheckCircle2 /> : synthStepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
                {council.rounds >= 2 ? '③' : '②'} 主模型汇总
              </span>
            </div>

            <div className="mc-toolbar">
              <div className="mc-tabs" role="tablist" aria-label="受邀模型发言">
                {roundEntries.map((entry: CouncilEntry) => (
                  <button
                    type="button"
                    role="tab"
                    key={entry.key}
                    aria-selected={!compare && activeEntry?.key === entry.key}
                    className={`mc-tab st-${entry.status}${!compare && activeEntry?.key === entry.key ? ' on' : ''}`}
                    onClick={() => {
                      setCompare(false);
                      setShowBrief(false);
                      setActiveKey(entry.key);
                    }}
                  >
                    {statusIcon(entry.status)}
                    <span>{entry.label}</span>
                    {entry.status === 'done' && entry.seconds ? (
                      <span className="mc-tab-sec">{fmtDur(entry.seconds)}</span>
                    ) : entry.status === 'running' ? (
                      <span className="mc-tab-sec">思考中</span>
                    ) : entry.status === 'failed' ? (
                      <span className="mc-tab-sec">出错</span>
                    ) : entry.status === 'skipped' ? (
                      <span className="mc-tab-sec">已跳过</span>
                    ) : null}
                  </button>
                ))}
              </div>
              <div className="mc-controls">
                {council.brief ? (
                  <button
                    type="button"
                    className={`mc-pill-btn${showBrief ? ' on' : ''}`}
                    style={showBrief ? { borderColor: 'var(--a1)', color: 'var(--a1)' } : undefined}
                    onClick={() => {
                      setShowBrief(!showBrief);
                      if (!showBrief) setCompare(false);
                    }}
                    title="查看分发给各受邀模型的背景事实包"
                  >
                    背景事实包
                  </button>
                ) : null}
                {council.rounds >= 2 ? (
                  <div className="mc-seg" role="group" aria-label="轮次切换">
                    <button type="button" className={round === 1 ? 'on' : undefined} onClick={() => { setShowBrief(false); setRound(1); }}>第 1 轮</button>
                    <button type="button" className={round === 2 ? 'on' : undefined} onClick={() => { setShowBrief(false); setRound(2); }}>第 2 轮</button>
                  </div>
                ) : null}
                {desktop && roundEntries.length >= 2 ? (
                  <button
                    type="button"
                    className={`mc-pill-btn${compare ? ' on' : ''}`}
                    style={compare ? { borderColor: 'var(--a1)', color: 'var(--a1)' } : undefined}
                    onClick={() => {
                      const next = !compare;
                      setCompare(next);
                      if (next) setShowBrief(false);
                    }}
                    title="并排对比各模型同一轮的观点"
                  >
                    <Columns2 style={{ width: 12, height: 12 }} />
                    并排对比
                  </button>
                ) : null}
              </div>
            </div>

            {council.error ? (
              <div className="mc-body"><div className="mc-err">{council.error}</div></div>
            ) : council.stage === 'briefing' ? (
              <div className="mc-body">
                <div className="mc-empty">
                  <Loader2 className="mc-spin" style={{ width: 14, height: 14, color: 'var(--a1)' }} />
                  <span>主模型正在只读检索工作区关键代码与话题产物，生成统一的评审背景事实包…</span>
                </div>
                {council.brief ? <Md body={council.brief} dim={false} /> : null}
              </div>
            ) : showBrief && council.brief ? (
              <div className="mc-body">
                <div className="mc-entry-hd">
                  <b>评审背景事实包</b>
                  <span>· 已同步提供给所有受邀模型</span>
                </div>
                <Md body={council.brief} dim={false} />
              </div>
            ) : compare && desktop && roundEntries.length >= 2 ? (
              <div className="mc-compare">
                {roundEntries.map((entry: CouncilEntry) => (
                  <div className="mc-col" key={entry.key}>
                    {renderEntry(entry, true)}
                  </div>
                ))}
              </div>
            ) : activeEntry ? (
              <div className="mc-body">
                {renderEntry(activeEntry, true)}
              </div>
            ) : null}
          </>
        )
      ) : null}
    </div>
  );
};
