import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowDown, Paperclip } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, CouncilView, OutboxView, QueuedInputView, SayFile, SnapshotTopic, SubagentCard, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, postOutboxQuiet, useRoomTurns, useSendOutbox, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { getDraft, markSeenSent, removePending, usePending, type Pending } from '@client/src/lib/conv-store';
import { ageMs, errorText } from '@client/src/lib/workbench-format';
import type { LaunchBox } from './launch';
import { Composer, type ComposerHandle } from './Composer';
import { ConfigBar } from './ConfigBar';
import { Md } from './Md';
import { composerWords, QuestionPanel, useQuestionForm } from './Question';
import { ctxLimitOk, fmtWindow, harnessName, hhmm, isRunning, isWaiting, pref, setPref, toneOf } from './lib';
import { FailBox, stopWords } from './Timeline';
import { opLine, opWords } from './opWords';
import { Hx } from './ui';
import { AgentTurn, ChatRound, OwnerBubble } from './chatTurn';
import { saidLabel, shownText, stopPressing } from './topicText';
import { JumpRail } from './JumpRail';
import { oneLine, type Mark } from './jumpMarks';
import { withoutImageLine } from './TurnImages';
import './images.css';
import { buildRoom, onlyLead, speaker, type RoomTurn } from './room';
import { ProjectEvent, QuestionRow, RelayTurn, RoleAvatar, RouteWho, SelectionQuote } from './RoomBits';
import { CollabBlock, CollabReceipt } from './CollabBits';
import { CouncilCard } from './CouncilCard';
import { SubagentCards } from './SubagentCards';
import { QueuedTray } from './QueuedTray';
import { groupTurns, receiptOf, roomCollabs, topicRows, type Group } from './collab';
import { useCollaboratorRoute } from './useCollaboratorRoute';
import { useEditResend } from './useEditResend';
import { useScrollFollow } from './useScrollFollow';
import { useStopController } from './useStopController';

/** 没有协作时用同一个空数组（免得每次重算对话的分组） */
const NO_COLLABS: CollabView[] = [];
/** 手机端首屏只先渲染最近若干轮，避免切入大厅或长话题时同步解析上百条 Markdown 卡顿 */
const MOBILE_INIT_GROUPS = 14;
const MOBILE_MORE_STEP = 25;

/** 一轮开始的时刻（秒）：会议和子 Agent 按它挂到对应的轮次 */
const groupTime = (g: Group): number =>
  g.owner[0]?.started_at ?? g.agent?.started_at ?? g.agent?.ended_at ?? 0;

/** 刚发出的一句话：状态按 outbox 行走（发送中 → 已发出，等 Covey → 已执行 / 没办成：原因，opWords.ts），没办成的可以关掉 */
const PendingBubble: React.FC<{ p: Pending; row: OutboxView | undefined; onClose: () => void }> = ({ p, row, onClose }) => {
  const failed: boolean = p.phase === 'failed' || row?.state === 'failed';
  const text: string = p.phase === 'failed'
    ? opWords('unsent', p.error)
    : row?.state === 'failed' ? opWords('failed', row.message)
      : row?.state === 'done' ? opWords('done') : p.phase === 'sent' ? opWords('waiting') : opWords('sending');
  return (
    <div className="um" style={{ opacity: failed ? 1 : 0.8 }}>
      <div className="um-tx">
        {p.text ? <Md body={p.text} said /> : null}
        {p.files?.length ? (
          <div className="um-files">
            {p.files.map((f: { name: string; mime: string }, i: number) => (
              <span className="um-file" key={`${i}-${f.name}`}>
                <Paperclip /> {f.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <span className="tm" role={failed ? 'alert' : undefined} style={failed ? { color: 'var(--fail)' } : undefined}>
        {text}
        {failed ? (
          <button type="button" aria-label="关闭" onClick={onClose} style={{ marginLeft: 6, background: 'none', border: 0, cursor: 'pointer', color: 'inherit' }}>×</button>
        ) : null}
      </span>
    </div>
  );
};

/** 聊天样式（管家、负责人）的刻度：你说的每一句；卡片正文是紧跟着的那条回答 */
function chatMarks(groups: Group[]): Mark[] {
  const out: Mark[] = [];
  for (const g of groups) {
    const reply: string = g.agent && g.agent.role !== 'event' ? oneLine(g.agent.body, 160) : '';
    for (const o of g.owner) {
      const said: string = oneLine(withoutImageLine(shownText(o), o.images), 90);
      const by: boolean = !!(o.by && o.by !== 'owner') || !!o.via;
      out.push({
        seq: o.seq,
        title: said || (o.images?.length ? '（图片）' : '（空）'),
        body: reply,
        meta: `${by ? `${saidLabel(o, !!o.answers?.length)} · ` : ''}${hhmm(o.started_at)}`,
        quiet: by,
      });
    }
  }
  return out;
}

/** 一个对话：话题、负责人、管家共用，都是聊天样式（T623：话题页不再有“第 N 轮”的行）。mode=topic 时回答的人是话题的 Harness，没做完的一轮带原因和按钮。 */
export const Conversation: React.FC<{
  topicKey: string;
  mode: 'topic' | 'chat';
  who?: string;
  placeholder: string;
  butler?: boolean;
  head?: React.ReactNode;
  /** 滚动区最上面的内容（手机话题页的总览） */
  lead?: React.ReactNode;
  /** 输入框下面那行小字；不给就是上下文 */
  extra?: React.ReactNode;
  /** 话题页：输入框下沿的配置栏（换配置，v20） */
  config?: React.ReactNode;
  /** 主人自己往下滚（true）或滚回顶上（false）：话题页拿它收起、展开总览。程序滚动（打开时定位、新内容贴底）不算 */
  onUserScroll?: (down: boolean) => void;
  /** 大厅：输入框可以切到“开新话题” */
  launch?: LaunchBox | null;
  /** 大厅（T624）：管家、负责人和发到私聊的话题结论一条时间线；给 lead 时只看和这位负责人有关的部分，说的话都交给它 */
  room?: { lead?: { key: string; project: string } };
}> = ({ topicKey, mode, who = '', placeholder, butler = false, head, lead, extra, config, onUserScroll, launch, room }) => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const tq = useTurns(topicKey);
  const rq = useRoomTurns(!!room);
  const roomTurns: RoomTurn[] = useMemo(() => {
    if (!room || !rq.data) return [];
    const butlerId: string | null = rq.data.butler_key ?? snap?.butler_key ?? null;
    const all: RoomTurn[] = roomCollabs(buildRoom({ turns: rq.data.turns, outbox: rq.data.outbox, snap, butler: butlerId }), rq.data.collabs ?? NO_COLLABS, snap, butlerId);
    return room.lead ? onlyLead(all, room.lead.key, room.lead.project, snap, rq.data.butler_key ?? null) : all;
  }, [room, rq.data, snap]);
  const collabs: CollabView[] = (room ? rq.data?.collabs : tq.data?.collabs) ?? NO_COLLABS;
  const collabMap = useMemo(() => new Map<string, CollabView>(collabs.map((c: CollabView) => [c.key, c])), [collabs]);
  const butlerKey: string | null = rq.data?.butler_key ?? snap?.butler_key ?? null;
  const roomQuestion = butler && !room?.lead
    ? (tq.data?.question ?? snap?.questions.find((x) => x.topic_key === topicKey) ?? null)
    : null;
  const data = room ? (rq.data ? { ...(tq.data ?? {}), turns: roomTurns as TurnView[], question: roomQuestion, outbox: rq.data.outbox } : undefined) : tq.data;
  const isPlaceholderData: boolean = room ? !rq.data : tq.isPlaceholderData;
  const isError: boolean = room ? rq.isError : tq.isError;
  const error: Error | null = room ? rq.error : tq.error;
  const refetch = room ? rq.refetch : tq.refetch;
  const pending: Pending[] = usePending(topicKey);
  const [liveMode, setLiveModeState] = useState<'queue' | 'steer'>(() => (pref('composer.liveMode', 'queue') === 'steer' ? 'steer' : 'queue'));
  const setLiveMode = (m: 'queue' | 'steer'): void => {
    setPref('composer.liveMode', m);
    setLiveModeState(m);
  };
  const sendQueue = useSendOutbox();
  const [optQueue, setOptQueue] = useState<QueuedInputView[]>([]);
  useEffect(() => {
    setOptQueue([]);
  }, [topicKey]);
  const onQueueEnqueue = useCallback(
    (rawText: string, files: SayFile[]): void => {
      const trimmed = rawText.trim();
      if (!trimmed && !files.length) return;
      const opId = newOpId();
      const itemId = `q-${opId}`;
      const nowSec = Date.now() / 1000;
      const preview = trimmed || files.map((f) => `[附件] ${f.name}`).join(' ');
      setOptQueue((prev) => [...prev, { id: itemId, text: preview, created_at: nowSec, updated_at: nowSec }]);
      sendQueue.mutate(
        {
          op_id: opId,
          kind: 'say',
          topic_key: topicKey,
          payload: { text: trimmed, ...(files.length ? { files } : {}), queue: true },
        },
        {
          onError: (e: Error) => {
            setOptQueue((prev) => prev.filter((q) => q.id !== itemId));
            toast.error(opWords('unsent', errorText(e)));
          },
        },
      );
    },
    [topicKey, sendQueue],
  );

  const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey) ?? (tq.data?.topic as SnapshotTopic | undefined);
  const serverQueued: QueuedInputView[] = useMemo(() => topic?.queued_inputs ?? [], [topic?.queued_inputs]);
  // 服务端快照已包含该条排队消息（或已出队且超过 15 秒）后清掉本地乐观条目
  useEffect(() => {
    if (!optQueue.length) return;
    const serverIds = new Set(serverQueued.map((q) => q.id));
    const nowSec = Date.now() / 1000;
    const next = optQueue.filter((q) => !serverIds.has(q.id) && nowSec - q.created_at < 15);
    if (next.length !== optQueue.length) setOptQueue(next);
  }, [optQueue, serverQueued]);
  const turns: TurnView[] = useMemo(() => (isPlaceholderData ? [] : (data?.turns ?? [])), [data, isPlaceholderData]);
  const outbox: OutboxView[] = data?.outbox ?? [];
  const maxSeq: number = turns.length ? turns[turns.length - 1].seq : 0;
  const running: boolean = turns.some((t: TurnView) => t.status === 'running') || (!!topic && isRunning(topic));
  const question = data?.question ?? null;
  const loaded: boolean = !isPlaceholderData;
  const [dismissedOps, setDismissedOps] = useState<string[]>([]);
  const [draft, setDraftState] = useState<{ key: string; text: string }>(() => ({ key: topicKey, text: getDraft(topicKey) }));
  const text: string = draft.key === topicKey ? draft.text : getDraft(topicKey);
  const setText = (v: string): void => setDraftState({ key: topicKey, text: v });
  const input = useRef<ComposerHandle>(null);
  const form = useQuestionForm(topicKey, question, outbox, butler);

  useEffect(() => {
    if (butler || !topic?.unseen || topic.kind !== 'topic') return;
    if (!markSeenSent(topicKey)) return;
    postOutboxQuiet({ op_id: newOpId(), kind: 'seen', topic_key: topicKey, payload: {} });
  }, [butler, topic?.unseen, topic?.kind, topicKey]);

  useEffect(() => {
    if (!pending.length || !loaded) return;
    const gone: string[] = [];
    for (const p of pending) {
      const echoed: boolean = turns.some((t: TurnView) => t.role === 'owner' && t.seq > p.baseSeq
        && (p.files?.length ? t.body.trim().startsWith(p.text.trim()) : t.body.trim() === p.text.trim()));
      const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
      const landed: boolean = !!room && turns.some((t: TurnView) => t.key === `ob-${p.id}`);
      if (echoed || landed || (row?.state === 'done' && (ageMs(p.at) ?? 0) > 20000)) gone.push(p.id);
    }
    if (gone.length) removePending(topicKey, gone);
  }, [pending, turns, outbox, loaded, topicKey, room]);

  const rows: TurnView[] = useMemo(() => (room ? turns : topicRows(turns, collabs, topicKey)), [room, turns, collabs, topicKey]);
  const groups: Group[] = useMemo(() => groupTurns(rows), [rows]);
  const [mobileLimit, setMobileLimit] = useState<number>(MOBILE_INIT_GROUPS);
  useEffect(() => {
    setMobileLimit(MOBILE_INIT_GROUPS);
  }, [topicKey]);
  const marks: Mark[] = useMemo(() => (desktop && loaded ? chatMarks(groups) : []), [desktop, loaded, groups]);
  const lastAgentSeq: number | null = [...groups].reverse().find((g: Group) => g.agent && g.agent.role !== 'event')?.agent?.seq ?? null;
  const topicWho: string = harnessName(topic?.harness ?? '') || 'Covey';
  const topicAvatar: React.ReactNode = useMemo(() => <Hx harness={topic?.harness ?? ''} />, [topic?.harness]);

  const asking = question && question.state === 'open' ? question : null;
  const answering: boolean = !butler && !!asking && asking.questions.length > 0 && !form.locked;

  const councils: CouncilView[] = useMemo(() => topic?.councils ?? [], [topic?.councils]);
  const { groupCouncils, unmatchedCouncils } = useMemo(() => {
    const byGroup = new Map<number, CouncilView[]>();
    const tail: CouncilView[] = [];
    if (mode !== 'topic' || !councils.length) return { groupCouncils: byGroup, unmatchedCouncils: tail };
    const pushTo = (idx: number, c: CouncilView): void => {
      const list = byGroup.get(idx);
      if (list) list.push(c);
      else byGroup.set(idx, [c]);
    };
    for (const c of councils) {
      let target = -1;
      if (c.message_id) {
        target = groups.findIndex((g) => g.owner.some((o) => o.message_id === c.message_id));
      }
      if (target < 0 && c.synth_job_id) {
        target = groups.findIndex((g) => g.agent?.job_id === c.synth_job_id);
      }
      if (target < 0 && c.prompt) {
        const want = c.prompt.trim();
        for (let i = groups.length - 1; i >= 0; i -= 1) {
          if (groups[i].owner.some((o) => o.body.trim() === want)) {
            target = i;
            break;
          }
        }
      }
      if (target < 0 && c.status !== 'running' && c.status !== 'synthesizing' && c.created_at && groups.length) {
        for (let i = groups.length - 1; i >= 0; i -= 1) {
          const t = groupTime(groups[i]);
          if (t && t <= c.created_at + 120) {
            target = i;
            break;
          }
        }
        if (target < 0) target = 0;
      }
      if (target >= 0) pushTo(target, c);
      else tail.push(c);
    }
    return { groupCouncils: byGroup, unmatchedCouncils: tail };
  }, [mode, councils, groups]);
  // 子 Agent 挂在派出它的那一轮（开始时刻之前最近的一轮）下面，跟着对话往上走；对不上轮次的仍放在对话最下面
  const subagents: SubagentCard[] = useMemo(() => topic?.subagents ?? [], [topic?.subagents]);
  const { groupSubagents, unmatchedSubagents } = useMemo(() => {
    const byGroup = new Map<number, SubagentCard[]>();
    const tail: SubagentCard[] = [];
    if (mode !== 'topic') return { groupSubagents: byGroup, unmatchedSubagents: tail };
    for (const s of subagents) {
      let target = -1;
      for (let i = groups.length - 1; s.started_at && i >= 0; i -= 1) {
        const t = groupTime(groups[i]);
        if (t && t <= s.started_at) {
          target = i;
          break;
        }
      }
      if (target < 0) tail.push(s);
      else byGroup.set(target, [...(byGroup.get(target) ?? []), s]);
    }
    return { groupSubagents: byGroup, unmatchedSubagents: tail };
  }, [mode, subagents, groups]);
  const councilSignal: string = councils.map((c: CouncilView) => `${c.id}:${c.status}:${c.updated_at ?? 0}`).join(',');
  const subagentSignal: string = subagents.map((s) => `${s.thread_id}:${s.status}:${s.step_count}:${s.conclusion.length}`).join(',');
  const clearSelRef = useRef<() => void>(() => {});
  const signal = `${turns.length}:${turns[turns.length - 1]?.body.length ?? 0}:${turns[turns.length - 1]?.steps?.length ?? 0}:${pending.length}:${outbox[0]?.seq ?? 0}:${question?.token ?? ''}:${question?.state ?? ''}:${running}:${councilSignal}:${subagentSignal}`;
  const {
    box,
    latest,
    hl,
    onScroll,
    onWheel,
    onTouchStart,
    onTouchMove,
    onKeyDown,
    onPointerDown,
    toLatest,
    followOnSend,
    jumpToSeq,
    wantSeq,
    unfollowAndSync,
  } = useScrollFollow({
    topicKey,
    loaded,
    hasFatalError: isError && !data,
    signal,
    turns,
    onUserScroll,
    onScrollSideEffect: () => clearSelRef.current(),
  });
  const jumpGroup = useMemo(() => desktop || wantSeq === null ? -1 : groups.findIndex(
    (g) => g.agent?.seq === wantSeq || g.owner.some((o) => o.seq === wantSeq),
  ), [desktop, groups, wantSeq]);
  const historyStart = desktop ? 0 : Math.max(0, groups.length - mobileLimit);
  const hiddenGroups = jumpGroup < 0 ? historyStart : Math.min(jumpGroup, historyStart);
  const visibleGroups = hiddenGroups ? groups.slice(hiddenGroups) : groups;
  const prevPendingCount = useRef<number>(pending.length);
  const prevFormLocked = useRef<boolean>(form.locked);
  useLayoutEffect(() => {
    const prevP: number = prevPendingCount.current;
    const prevL: boolean = prevFormLocked.current;
    prevPendingCount.current = pending.length;
    prevFormLocked.current = form.locked;
    if (pending.length > prevP || (!prevL && form.locked)) followOnSend();
  }, [pending.length, form.locked, followOnSend]);
  useEffect(() => {
    prevPendingCount.current = pending.length;
    prevFormLocked.current = form.locked;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [topicKey]);

  const {
    route,
    onText,
    sel,
    clearSel,
    putQuote,
    quoteOf,
    replyCollab,
    focusCollab,
    onMouseUp,
  } = useCollaboratorRoute({
    topicKey,
    mode,
    butler,
    answering,
    running,
    liveMode,
    onQueueEnqueue: mode === 'topic' && !butler ? onQueueEnqueue : undefined,
    maxSeq,
    text,
    setText,
    inputRef: input,
    boxRef: box,
    room,
    roomTurns,
    groups,
    loaded,
    snap,
    topic,
    butlerKey,
    collabs,
    collabMap,
    onUnfollow: unfollowAndSync,
  });
  clearSelRef.current = () => { if (sel) clearSel(); };

  const { stopPending, stop } = useStopController(topicKey, running, outbox);
  const { canEditResend, handleEditResend } = useEditResend(
    topicKey,
    mode === 'topic' && !butler && !room && !running && topic?.kind === 'topic',
  );
  const onEditTurn = useCallback((seq: number, nextText: string): void => {
    void handleEditResend(seq, nextText);
  }, [handleEditResend]);

  const turnTopic = (key: string): SnapshotTopic | undefined => snap?.topics.find((x: SnapshotTopic) => x.key === key);
  const roomLast: Map<string, string> = useMemo(() => {
    const m = new Map<string, string>();
    if (room) for (const t of roomTurns) if (t.role !== 'owner' && t.role !== 'event' && !t.synth && t.topic_key) m.set(t.topic_key, t.key);
    return m;
  }, [room, roomTurns]);
  const busyTopic = (key: string): boolean => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    return !!t && (isRunning(t) || isWaiting(t));
  };

  const leadBusy: boolean = (!!topic && (isRunning(topic) || toneOf(topic) === 'queued'))
    || roomTurns.some((t: RoomTurn) => t.topic_key === topicKey && t.status === 'running');
  const ownConfig: React.ReactNode = mode === 'topic' && !butler && (topic?.kind === 'topic' || topic?.kind === 'lead')
    ? <ConfigBar topic={topic} workspace={data?.topic.workspace ?? ''} busy={running || toneOf(topic) === 'queued'} onStop={running ? stop : undefined} stopping={stopPending} />
    : room?.lead && !butler && topic?.kind === 'lead'
      ? <ConfigBar topic={topic} workspace={tq.data?.topic.workspace ?? ''} busy={leadBusy} onStop={leadBusy ? stop : undefined} stopping={stopPending} />
      : undefined;

  const nav = useNavigate();
  const leadSwitch = (key: string): (() => void) | undefined => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (room?.lead || t?.kind !== 'lead' || !t.project_key) return undefined;
    const to: string = `/projects/${encodeURIComponent(t.project_key)}?switch=1`;
    return () => { void nav(to); };
  };

  if (isError && !data) {
    return (
      <div className="conv" style={{ placeItems: 'center', display: 'grid', textAlign: 'center' }}>
        <div>
          <p style={{ color: 'var(--fail)' }}>{errorText(error)}</p>
          <button type="button" className="btn" onClick={() => refetch()}>重试</button>
        </div>
      </div>
    );
  }

  const latestTurnMs: number = turns.reduce((best: number, t: TurnView) => {
    const endMs: number = t.ended_at ? t.ended_at * 1000 : 0;
    const startMs: number = t.started_at ? t.started_at * 1000 : 0;
    const okEnd: number = t.status !== 'failed' && t.status !== 'stopped' ? Math.max(endMs, startMs) : 0;
    return Math.max(best, okEnd);
  }, 0);
  const seenOpLines = new Set<string>();
  const recentOps: OutboxView[] = outbox
    .filter((o: OutboxView) => o.kind !== 'say' && o.kind !== 'seen')
    .filter((o: OutboxView) => !dismissedOps.includes(o.op_id))
    .filter((o: OutboxView) => {
      const age: number = ageMs(o.created_at) ?? 0;
      if (o.state === 'new') return true;
      const opMs: number = Date.parse(o.created_at || '') || 0;
      if (opMs && latestTurnMs > opMs + 1000) return false;
      if (o.state === 'done') return age < 30000;
      if (o.state === 'failed') return age < 2 * 60000;
      return false;
    })
    .filter((o: OutboxView) => {
      const line: string = opLine(o);
      if (seenOpLines.has(line)) return false;
      seenOpLines.add(line);
      return true;
    })
    .slice(0, 2);

  const waiting: boolean = !!asking || (!!topic && isWaiting(topic));
  const words = composerWords(form, text);
  const answerFromComposer = (value: string): boolean => {
    if (form.complete(value)) {
      form.submit(value);
      return true;
    }
    form.nudge();
    window.requestAnimationFrame(() => {
      const panel: HTMLElement | null = document.getElementById('a-question');
      (panel?.querySelector<HTMLElement>('[data-missing="1"]') ?? panel)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
    if (form.missing) toast.message(`还差 ${form.missing} 题没答：答完，或写一句补充说明再提交`);
    return false;
  };

  return (
    <div className="conv">
      {head}
      <div className="feedwrap">
        <div
          className="feed"
          ref={box}
          onScroll={onScroll}
          onWheel={onWheel}
          onTouchStart={onTouchStart}
          onTouchMove={onTouchMove}
          onKeyDown={onKeyDown}
          onPointerDown={onPointerDown}
          onMouseUp={room ? onMouseUp : undefined}
          data-testid="turns"
        >
          <div className="col">
            {!loaded && !turns.length ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>载入对话…</p> : null}
            {loaded && !turns.length && !pending.length ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>还没有对话。</p> : null}
            {lead}
            {hiddenGroups > 0 ? (
              <div style={{ display: 'flex', justifyContent: 'center', margin: '6px 0 12px' }}>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => setMobileLimit(groups.length - hiddenGroups + MOBILE_MORE_STEP)}
                >
                  展开更早对话（还有 {hiddenGroups} 轮）
                </button>
              </div>
            ) : null}
            {visibleGroups.map((g: Group, idx: number) => {
              const gi: number = hiddenGroups + idx;
              const rt = g.agent as RoomTurn | null;
              if (rt?.synth === 'collab') {
                return <CollabBlock key={rt.key} c={collabMap.get(rt.ref ?? '')} seq={rt.seq} snap={snap} butler={butlerKey} focus={focusCollab === rt.ref} onQuote={putQuote} />;
              }
              if (rt?.synth === 'receipt') {
                const c: CollabView | undefined = collabMap.get(rt.ref ?? '');
                return (
                  <CollabReceipt key={rt.key} r={receiptOf(rt, c, topicKey, snap, butlerKey)} rows={rt.rows ?? []} c={c} snap={snap} butler={butlerKey} onReply={() => replyCollab(rt, c)} />
                );
              }
              if (room && rt?.synth === 'project') return <ProjectEvent key={rt.key} t={rt} />;
              if (room && rt?.synth === 'question') return <QuestionRow key={rt.key} t={rt} topic={turnTopic(rt.topic_key)} butler={rt.topic_key === butlerKey} />;
              if (g.agent && g.agent.role === 'event') {
                return (
                  <div className="mem" key={g.agent.key} data-seq={g.agent.seq} style={{ justifyContent: 'center', margin: '8px 0' }}>
                    <span>{g.agent.body}</span>
                    <span className="t3">{hhmm(g.agent.started_at ?? g.agent.ended_at)}</span>
                  </div>
                );
              }
              return (
                <React.Fragment key={g.agent?.key ?? `o${gi}`}>
                  {mode === 'topic' ? (
                    <ChatRound
                      owner={g.owner}
                      agent={g.agent}
                      between={(() => {
                        const hits = groupCouncils.get(gi);
                        if (!hits || !hits.length) return undefined;
                        return (
                          <div className="mc-inline-slot">
                            {hits.map((c: CouncilView) => (
                              <CouncilCard key={c.id} council={c} topicKey={topicKey} />
                            ))}
                          </div>
                        );
                      })()}
                      after={(() => {
                        const hits = groupSubagents.get(gi);
                        if (!hits) return undefined;
                        return (
                          <SubagentCards
                            key={`sa-${g.owner[0]?.key ?? g.agent?.key ?? gi}`}
                            topicKey={topicKey}
                            subagents={hits}
                            parentRunning={running && gi === groups.length - 1}
                          />
                        );
                      })()}
                      hl={hl}
                      who={topicWho}
                      avatar={topicAvatar}
                      fail={g.agent && g.agent.status === 'failed' ? (
                        <FailBox
                          failure={g.agent.failure}
                          turn={g.agent}
                          topicKey={topicKey}
                          actionable={g.agent.seq === lastAgentSeq && !running && !asking}
                          pressing={!topic || stopPressing(topic)}
                          canSwitch={topic?.kind === 'topic'}
                        />
                      ) : undefined}
                      hideBody={!!g.agent && stopWords(g.agent)}
                      topicKey={topicKey}
                      onEditResend={canEditResend ? onEditTurn : undefined}
                      maxSeq={maxSeq}
                    />
                  ) : room && rt && g.agent && speaker(rt, snap, butlerKey).kind === 'topic' ? (
                    <RelayTurn t={rt} topic={turnTopic(rt.topic_key)} hl={hl === rt.seq} onQuote={() => quoteOf(rt)} />
                  ) : room ? (
                    <>
                      {g.owner.map((o: TurnView) => (
                        <OwnerBubble key={o.key} o={o} answers={g.agent?.answers} hl={hl === o.seq} route={(o as RoomTurn).route ? <RouteWho t={o as RoomTurn} snap={snap} butler={butlerKey} /> : undefined} />
                      ))}
                      {g.agent && rt ? (
                        <AgentTurn
                          turn={g.agent}
                          hl={hl === g.agent.seq}
                          who={speaker(rt, snap, butlerKey).name}
                          avatar={<RoleAvatar who={speaker(rt, snap, butlerKey)} />}
                          onQuote={() => quoteOf(rt)}
                          roomKey={rt.key}
                          hideBody={stopWords(g.agent)}
                          fail={g.agent.status === 'failed' && g.agent.failure ? (
                            <FailBox
                              failure={g.agent.failure}
                              turn={{ key: g.agent.key, job_id: g.agent.job_id }}
                              topicKey={rt.topic_key}
                              actionable={roomLast.get(rt.topic_key) === rt.key && !busyTopic(rt.topic_key)}
                              pressing={false}
                              canSwitch={false}
                              onSwitch={leadSwitch(rt.topic_key)}
                            />
                          ) : undefined}
                        />
                      ) : null}
                    </>
                  ) : (
                    <ChatRound owner={g.owner} agent={g.agent} hl={hl} who={who} />
                  )}
                </React.Fragment>
              );
            })}
            {unmatchedCouncils.map((c: CouncilView) => (
              <CouncilCard key={c.id} council={c} topicKey={topicKey} />
            ))}
            {pending.map((p: Pending) => (
              <PendingBubble key={p.id} p={p} row={outbox.find((o: OutboxView) => o.op_id === p.id)} onClose={() => removePending(topicKey, [p.id])} />
            ))}
            {recentOps.map((o: OutboxView) => (
              <div className="mem" key={o.op_id} role={o.state === 'failed' ? 'alert' : undefined} style={{ justifyContent: 'center', color: o.state === 'failed' ? 'var(--fail)' : undefined }}>
                <span>{opLine(o)}</span>
                {o.state !== 'new' ? (
                  <button
                    type="button"
                    className="a-x"
                    aria-label="关闭提示"
                    title="关闭提示"
                    style={{ marginLeft: 8, fontSize: 12 }}
                    onClick={() => setDismissedOps((prev: string[]) => (prev.includes(o.op_id) ? prev : [...prev, o.op_id]))}
                  >
                    ×
                  </button>
                ) : null}
              </div>
            ))}
            {mode !== 'topic' && !asking && !running && !butler && !turns[turns.length - 1]?.failure && ((!!topic && toneOf(topic) === 'stopped') || turns[turns.length - 1]?.status === 'failed') ? (
              <p className="t3" role="note" style={{ fontSize: 12, textAlign: 'center', margin: '10px 0' }}>这一轮没有做完。在下面写一句话，会开始下一轮。</p>
            ) : null}
            {unmatchedSubagents.length ? (
              <SubagentCards key="sa-tail" topicKey={topicKey} subagents={unmatchedSubagents} parentRunning={running} />
            ) : null}
            {question ? (
              <div id="a-question">
                <QuestionPanel key={question.token} form={form} text={butler ? '' : text} onWrite={() => input.current?.focus()} butler={butler} />
              </div>
            ) : null}
          </div>
        </div>
        {marks.length > 1 ? (
          <JumpRail marks={marks} feed={box} onJump={jumpToSeq} />
        ) : null}
        {sel ? <SelectionQuote at={{ x: sel.x, y: sel.y }} onClick={() => quoteOf(sel.turn, sel.text)} /> : null}
        {latest ? (
          <button type="button" className="btn sm to-latest" onClick={toLatest} data-testid="to-latest">
            <ArrowDown /> 回到最新
          </button>
        ) : null}
      </div>
      <Composer
        key={topicKey}
        topicKey={topicKey}
        maxSeq={maxSeq}
        value={text}
        onValue={onText}
        inputRef={input}
        placeholder={
          answering
            ? words.placeholder
            : waiting && !butler
              ? '写你的回答'
              : mode === 'topic' && running && !butler && liveMode === 'queue'
                ? (desktop ? '输入下一轮要做的事，回车加入队列，本轮结束后自动执行' : '加入队列…')
                : placeholder
        }
        hint={answering ? words.hint : undefined}
        onSubmit={answering ? answerFromComposer : undefined}
        canSubmit={answering ? form.complete(text) : undefined}
        launch={launch}
        route={route}
        liveMode={mode === 'topic' && running && !answering && !butler ? { mode: liveMode, setMode: setLiveMode } : undefined}
        queuedSlot={
          mode === 'topic' && !butler ? (
            <QueuedTray
              topicKey={topicKey}
              items={serverQueued}
              running={running}
              optimisticItems={optQueue}
              onOptimisticRemove={(id: string) => setOptQueue((prev) => prev.filter((q) => q.id !== id))}
            />
          ) : null
        }
        onQueueEnqueue={mode === 'topic' && !butler ? onQueueEnqueue : undefined}
        onSent={followOnSend}
        harness={topic?.harness}
        config={config ?? ownConfig}
        sendLabel={answering ? '提交回答' : '发送'}
        onStop={running && !butler ? stop : undefined}
        stopping={running && !butler && stopPending}
        extra={extra !== undefined ? extra : topic?.context ? (ctxLimitOk(topic.context) ? `上下文 ${Math.round(topic.context.used / 1000)}K / ${fmtWindow(topic.context.limit)}` : `上下文 ${Math.round(topic.context.used / 1000)}K`) : undefined}
      />
    </div>
  );
};
