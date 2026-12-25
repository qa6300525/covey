import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowDown, Paperclip, RotateCw, X } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, CouncilView, OutboxView, QueuedInputView, SayFile, SnapshotResponse, SnapshotTopic, SubagentCard, TurnView } from '@shared/api.interface';
import { useQueryClient } from '@tanstack/react-query';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { loadOlderRoom, newOpId, postOutboxQuiet, SNAPSHOT_KEY, turnsKey, useRoomTurns, useSendOutbox, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { useTurnStream } from '@client/src/hooks/use-turn-stream';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { addPending, getDraft, keepLocalImages, localImagesOf, markSeenSent, patchPending, removePending, setDraft, usePending, type LocalImage, type Pending, type PendingFile } from '@client/src/lib/conv-store';
import { ageMs, errorText } from '@client/src/lib/workbench-format';
import type { LaunchBox } from './launch';
import { Composer, type ComposerHandle } from './Composer';
import {
  canUpArrowRecall,
  decideDoubleEscAction,
  ESC_DOUBLE_WINDOW_MS,
  mergeQueuedInputs,
  mergeRecallIntoDraft,
  type DoubleEscAction,
} from './composerText';
import { ConfigBar } from './ConfigBar';
import { syncTopicStatusIndex } from './AnswerFoot';
import {
  computeFeedWindow,
  computeMountedIndices,
  expandedReplyStore,
  isScrollbarPointerDown,
  observeResize,
  replyExpandKey,
  shouldReleaseAnchorOnScroll,
  type FeedWindowResult,
} from './feedWindow';
import { Md } from './Md';
import { QuestionPanel, useQuestionForm } from './Question';
import { QuestionAsideBanner, QuestionYieldBar } from './QuestionYieldBar';
import { ctxLimitOk, fmtWindow, harnessName, hhmm, isRunning, isWaiting, pref, setPref, staleWords, toneOf } from './lib';
import { FailBox, stopWords } from './Timeline';
import { bubbleWords, opLine, opWords, plainReceipt } from './opWords';
import { sendOp, useTrackedOp, type OpResult } from './sendOp';
import { Hx, useTick } from './ui';
import { ChatRound } from './chatTurn';
import { LiveStageBar } from './LiveStageBar';
import { openSwitch } from './switchOpen';
import { saidLabel, shownText, stopPressing } from './topicText';
import { JumpRail } from './JumpRail';
import { oneLine, type Mark } from './jumpMarks';
import { SentImages, withoutImageLine } from './TurnImages';
import { localImage } from './attachments';
import './images.css';
import { buildRoom, keepRows, namesSig, onlyLead, roomQuestion, type RoomTurn } from './room';
import { AskBand, ProjectEvent, QuestionRow, SelectionQuote, toQuestion } from './RoomBits';
import { RoomRound } from './RoomRound';
import { CollabBlock, CollabReceipt } from './CollabBits';
import { CouncilCard } from './CouncilCard';
import { SubagentCards } from './SubagentCards';
import { QueuedTray } from './QueuedTray';
import { liveSubagents, onlySubagents } from './subagentWords';
import { turnsUseOf } from './pollPlan';
import { groupTurns, receiptOf, roomCollabs, topicRows, type Group, type QuoteRef } from './collab';
import { useCollaboratorRoute } from './useCollaboratorRoute';
import { useEditResend } from './useEditResend';
import { useScrollFollow } from './useScrollFollow';
import { useStopController } from './useStopController';

/** 没有协作时用同一个空数组（免得每次重算对话的分组） */
const NO_COLLABS: CollabView[] = [];
const NO_ROWS: RoomTurn[] = [];
const EMPTY_QUEUE_OVERRIDES: Readonly<Record<string, string>> = {};
/** 检测是否有弹窗/菜单/大图/标注/放大输入等阻断浮层，避免双击 Esc 或空框 ↑ 穿透误触发 */
function hasRecallBlockingOverlay(): boolean {
  if (typeof document === 'undefined') return false;
  return Boolean(
    document.querySelector(
      '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [data-testid="mention-list"], [data-testid="model-mention-list"], .cp-slash, .lbx, .composer.big, .cfg-pop',
    ),
  );
}
/** 整条消息块容器：挂载时注册进全站共享的单例 ResizeObserver 记录真实高度；被 UP-13 保活且暂在滑窗外时以零高度隐藏且不卸载 React 状态 */
const FeedWindowItem: React.FC<{
  itemKey: string;
  outside: boolean;
  onMeasure: (key: string, height: number) => void;
  children: React.ReactNode;
}> = React.memo(function FeedWindowItem({ itemKey, outside, onMeasure, children }) {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el: HTMLDivElement | null = ref.current;
    if (!el || outside) return undefined;
    const record = (): void => {
      const h: number = el.getBoundingClientRect().height;
      if (h > 0) onMeasure(itemKey, h);
    };
    record();
    return observeResize(el, record);
  }, [itemKey, outside, onMeasure]);
  return (
    <div
      ref={ref}
      className="fw-item"
      data-fw-key={itemKey}
      data-fw-pinned={outside ? '1' : undefined}
      aria-hidden={outside || undefined}
      style={outside ? { display: 'none' } : undefined}
    >
      {children}
    </div>
  );
});

/** 一轮的记号：先用你说的那句（回答来了它也不变），没有再用回答 */
const groupKey = (g: Group): string => g.owner[0]?.key ?? g.agent?.key ?? '';
/** 两组依赖逐项相同 */
const sameDeps = (a: readonly unknown[], b: readonly unknown[]): boolean => a.length === b.length && a.every((x: unknown, i: number) => x === b[i]);

/** 一轮开始的时刻（秒）：会议和子 Agent 按它挂到对应的轮次 */
const groupTime = (g: Group): number =>
  g.owner[0]?.started_at ?? g.agent?.started_at ?? g.agent?.ended_at ?? 0;

/** 认回显时容的钟差：Covey 记下你那一行的时刻和本页发出的时刻不是一台机器的钟 */
const ECHO_SKEW_MS = 120_000;

/** 刚发出的一句话：订阅 trackOp + outbox 行（v63 S3：超时或等待 ≥15s 露出重试/放回入口，绝不永卡等待态） */
const PendingBubble: React.FC<{ p: Pending; row: OutboxView | undefined; onClose: () => void; onRetry?: () => void; onPutBack?: () => void }> = ({ p, row, onClose, onRetry, onPutBack }) => {
  const tracked = useTrackedOp(p.id);
  const bw = bubbleWords(p, row, tracked);
  const doneOrFailed: boolean = bw.tone === 'ok' || bw.tone === 'bad';
  const nowSec: number = useTick(doneOrFailed ? 0 : 1000);
  const waitSec: number = Math.max(0, Math.floor(nowSec - p.at / 1000));
  const timedOut: boolean = tracked?.phase === 'timeout';
  const slowWait: boolean = !doneOrFailed && waitSec >= 15;
  const failed: boolean = bw.tone === 'bad';
  const showActions: boolean = failed || timedOut || slowWait;
  const text: string = timedOut && !doneOrFailed
    ? opWords('timeout')
    : slowWait
      ? `已发出 ${waitSec}s，Bridge 正在处理…`
      : bw.text;
  const imgs: LocalImage[] = localImagesOf(p.files);
  return (
    <div className={`um${imgs.length ? ' has-img' : ''}`} style={{ opacity: failed || showActions ? 1 : 0.8 }} data-testid="pending-bubble">
      <div className="um-tx">
        {p.text ? <Md body={p.text} said /> : null}
        {p.files?.some((f: PendingFile) => !f.src) ? (
          <div className="um-files">
            {p.files.filter((f: PendingFile) => !f.src).map((f: PendingFile, i: number) => (
              <span className="um-file" key={`${i}-${f.name}`}>
                <Paperclip /> {f.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <span
        className="tm"
        role={failed ? 'alert' : undefined}
        title={bw.title || undefined}
        style={failed ? { color: 'var(--fail)' } : (timedOut || slowWait) ? { color: 'var(--warn)' } : undefined}
      >
        {text}
      </span>
      {imgs.length ? <SentImages images={imgs} /> : null}
      {showActions ? (
        <span className="um-acts" data-testid="pending-bubble-actions">
          {onRetry ? <button type="button" className="btn sm" onClick={onRetry}><RotateCw /> 重发</button> : null}
          {onPutBack ? <button type="button" className="btn sm" onClick={onPutBack}>放回输入框</button> : null}
          <button type="button" className="um-x" aria-label="关闭" title="关闭" onClick={onClose}><X /></button>
        </span>
      ) : null}
    </div>
  );
};

/** v63 0ms 乐观助手占位卡：发话瞬间在后端建轮前立即展示「已送达」阶段进度条与秒表 */
const OptimisticAssistantCard: React.FC<{
  who: string;
  avatar?: React.ReactNode;
  sinceMs: number;
  modelName?: string;
  connectionLost: boolean;
  onReconnect?: () => void;
}> = ({ who, avatar, sinceMs, modelName, connectionLost, onReconnect }) => {
  const nowSec: number = useTick(connectionLost ? 0 : 1000);
  const elapsedSec: number = Math.max(0, nowSec - sinceMs / 1000);
  return (
    <div className="msg" data-testid="optimistic-assistant-card">
      <div className="who">
        {avatar ?? <span className="avc">{(who || 'A').slice(0, 1)}</span>}
        <b>{who || '助手'}</b>
        <span>{hhmm(sinceMs / 1000)}</span>
      </div>
      <LiveStageBar
        stage={{ code: 'submitted', since: sinceMs / 1000 }}
        elapsedSec={elapsedSec}
        nowSec={nowSec}
        modelName={modelName}
        connectionLost={connectionLost}
        onReconnect={onReconnect}
      />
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
  feedHeader?: React.ReactNode;
  leadDraftRef?: React.Ref<(draft: string) => string>;
  feedOverlay?: React.ReactNode;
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
}> = ({ topicKey, mode, who = '', placeholder, butler = false, head, feedHeader, leadDraftRef, feedOverlay, extra, config, onUserScroll, launch, room }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const pending: Pending[] = usePending(topicKey);
  const liveSyncedAt: string | null = useSyncedAt();
  const [browserOnline, setBrowserOnline] = useState<boolean>(() => (typeof navigator === 'undefined' ? true : navigator.onLine !== false));
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const onOnline = (): void => setBrowserOnline(true);
    const onOffline = (): void => setBrowserOnline(false);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    return () => {
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
    };
  }, []);
  // AnswerFoot 脱离 useSnapshot 后，由 Conversation 统一同步轻量话题状态索引（渲染期预填 + effect 派发）
  syncTopicStatusIndex(snap?.topics, false);
  useEffect(() => {
    syncTopicStatusIndex(snap?.topics, true);
  }, [snap?.topics]);
  const turnsUse = turnsUseOf(room, butler);
  const snapTopicPre: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey);
  const streamActive: boolean = !room && turnsUse === 'full' && (
    Boolean(snapTopicPre && (snapTopicPre.state === '在做' || snapTopicPre.tone === 'running'))
    || pending.some((p: Pending) => p.phase !== 'failed')
  );
  const streamState = useTurnStream(topicKey, streamActive);
  // 大厅、专项页的对话走 /api/room；话题这一路只有管家要（它点了“不处理”的题只在这一路有），负责人的不取（T86 体检第 10 条）
  const tq = useTurns(topicKey, turnsUse, { sseConnected: streamState.sseConnected, sseDegraded: streamState.sseDegraded });
  // 专项页的负责人对话取这个专项自己的那份（T1144）：以前和大厅共用最近 40 条再筛，专项安静一阵，最近 40 条里没有它的就只剩一行
  const roomProject: string | null = room?.lead?.project ?? null;
  const rq = useRoomTurns(!!room, roomProject);
  const inRoom: boolean = !!room;
  const leadKey: string = room?.lead?.key ?? '';
  const leadProject: string = room?.lead?.project ?? '';
  // 时间线每次都是重排出来的新对象：内容没变的行换回上一次的那个（keepRows），整条没变就还是上一次的数组，
  // 快照每秒刷新时下面的分组和每一轮都不用重画
  const keptRoom = useRef<RoomTurn[]>(NO_ROWS);
  const roomTurns: RoomTurn[] = useMemo(() => {
    if (!inRoom || !rq.data) return NO_ROWS;
    const butlerId: string | null = rq.data.butler_key ?? snap?.butler_key ?? null;
    const all: RoomTurn[] = roomCollabs(buildRoom({ turns: rq.data.turns, outbox: rq.data.outbox, snap, butler: butlerId }), rq.data.collabs ?? NO_COLLABS, snap, butlerId);
    const next: RoomTurn[] = leadKey ? onlyLead(all, leadKey, leadProject, snap, rq.data.butler_key ?? null) : all;
    keptRoom.current = keepRows(keptRoom.current, next);
    return keptRoom.current;
  }, [inRoom, leadKey, leadProject, rq.data, snap]);
  // 名字、头像、去向用的快照：只在这些变了时才换（状态、进度每秒在变，不跟）
  const sig: string = useMemo(() => namesSig(snap), [snap]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const names = useMemo(() => snap, [sig]);
  const topicByKey = useMemo(() => new Map<string, SnapshotTopic>((snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t])), [snap]);
  const nameByKey = useMemo(() => new Map<string, SnapshotTopic>((names?.topics ?? []).map((t: SnapshotTopic) => [t.key, t])), [names]);
  const collabs: CollabView[] = (room ? rq.data?.collabs : tq.data?.collabs) ?? NO_COLLABS;
  const collabMap = useMemo(() => new Map<string, CollabView>(collabs.map((c: CollabView) => [c.key, c])), [collabs]);
  const butlerKey: string | null = rq.data?.butler_key ?? snap?.butler_key ?? null;
  // 管家的题：开着的看快照（快照一直在拉，话题这一路在大厅里 30 秒才取一次，会旧）；点了“不处理”、还能撤销的只在话题这一路有
  const snapAsk = snap?.questions.find((x) => x.topic_key === topicKey) ?? null;
  const butlerAsk = butler && !room?.lead
    ? (room ? (snapAsk ?? (tq.data?.question?.restorable ? tq.data.question : null)) : (tq.data?.question ?? snapAsk))
    : null;
  // 专项页的负责人对话：负责人自己在等你的题照话题页画（T952，以前一律没有，只有从看板点进负责人才看得到）
  const roomAsk = room ? roomQuestion(!!room.lead, tq.data, rq.data?.outbox ?? []) : null;
  const leadAsk = room?.lead ? (snapAsk ?? (roomAsk?.question?.restorable ? roomAsk.question : null)) : null;
  const data = room ? (rq.data ? { ...(tq.data ?? {}), turns: roomTurns as TurnView[], question: room.lead ? leadAsk : butlerAsk, outbox: rq.data.outbox } : undefined) : tq.data;
  const isPlaceholderData: boolean = room ? !rq.data : tq.isPlaceholderData;
  const isError: boolean = room ? rq.isError : tq.isError;
  const error: Error | null = room ? rq.error : tq.error;
  const refetch = room ? rq.refetch : tq.refetch;
  const effectiveSyncedAt: string | null = liveSyncedAt ?? snap?.synced_at ?? null;
  const bridgeStale: boolean = Boolean(effectiveSyncedAt && staleWords(effectiveSyncedAt, Date.now()));
  const connectionLost: boolean = !browserOnline || bridgeStale || (isError && Boolean(data));
  const [waitActionBusy, setWaitActionBusy] = useState<boolean>(false);
  const handleReconnect = useCallback((): void => {
    void refetch();
    void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' });
  }, [refetch, qc]);
  const handleStopAndRetry = useCallback((jobId?: string | null): void => {
    if (!topicKey || waitActionBusy) return;
    setWaitActionBusy(true);
    const tip = toast.loading('正在停止当前轮并保留原话重试…');
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp(
          {
            op_id: newOpId(),
            kind: 'stop_and_retry',
            topic_key: topicKey,
            payload: { ...(jobId ? { job_id: jobId } : {}), resend_prompt: true },
          },
          qc,
        );
        if (r.phase === 'done') toast.success(plainReceipt(r.message) || '已停止并重新提交本轮', { id: tip });
        else if (r.phase === 'timeout') toast.message(opWords(r.phase, r.message), { id: tip });
        else toast.error(opWords(r.phase, r.message), { id: tip });
      } finally {
        setWaitActionBusy(false);
      }
    })();
  }, [topicKey, waitActionBusy, qc]);
  const handleOpenSwitch = useCallback((): void => {
    if (!openSwitch(topicKey)) {
      toast.message('当前话题暂不支持在此处切换模型，请在底部配置栏或飞书卡片操作');
    }
  }, [topicKey]);
  const handleDiagnose = useCallback((): void => {
    if (!topicKey || waitActionBusy) return;
    setWaitActionBusy(true);
    const tip = toast.loading('正在做只读运行诊断…');
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp(
          { op_id: newOpId(), kind: 'stuck_look', topic_key: topicKey, payload: { mode: 'topic' } },
          qc,
        );
        if (r.phase === 'done') {
          let verdict = plainReceipt(r.message);
          try {
            const parsed = JSON.parse(r.message) as { verdict?: string };
            if (parsed?.verdict) verdict = parsed.verdict;
          } catch {
            // 纯文本回执直接展示
          }
          toast.success(verdict || '诊断完成', { id: tip });
        } else if (r.phase === 'timeout') {
          toast.message(opWords(r.phase, r.message), { id: tip });
        } else {
          toast.error(opWords(r.phase, r.message), { id: tip });
        }
      } finally {
        setWaitActionBusy(false);
      }
    })();
  }, [topicKey, waitActionBusy, qc]);
  const [liveMode, setLiveModeState] = useState<'queue' | 'steer'>(() => (pref('composer.liveMode', 'queue') === 'steer' ? 'steer' : 'queue'));
  const setLiveMode = (m: 'queue' | 'steer'): void => {
    setPref('composer.liveMode', m);
    setLiveModeState(m);
  };
  const sendQueue = useSendOutbox();
  /** 重发失败的那句用的（和排队那一路分开，各自的结果互不覆盖） */
  const resend = useSendOutbox();
  const [optQueue, setOptQueue] = useState<QueuedInputView[]>([]);
  const [queueHiddenIds, setQueueHiddenIds] = useState<Set<string>>(() => new Set());
  const [queueEditing, setQueueEditing] = useState<boolean>(false);
  const recallingQueueRef = useRef<Set<string>>(new Set());
  const [escArmed, setEscArmed] = useState<{ action: Exclude<DoubleEscAction, 'none'>; at: number } | null>(null);
  const escTimerRef = useRef<number | null>(null);
  useEffect(() => {
    setOptQueue([]);
    setQueueHiddenIds(new Set());
    setQueueEditing(false);
    recallingQueueRef.current = new Set();
    setEscArmed(null);
    if (escTimerRef.current !== null) {
      window.clearTimeout(escTimerRef.current);
      escTimerRef.current = null;
    }
  }, [topicKey]);
  /** 这个话题现在最大的 seq（下面算出来后写进来）：排队没发出去时补一个气泡要用 */
  const maxSeqRef = useRef<number>(0);
  const onQueueEnqueue = useCallback(
    (rawText: string, files: SayFile[]): void => {
      const trimmed = rawText.trim();
      if (!trimmed && !files.length) return;
      const opId = newOpId();
      const itemId = `q-${opId}`;
      const nowSec = Date.now() / 1000;
      const preview = trimmed || files.map((f) => `[附件] ${f.name}`).join(' ');
      setOptQueue((prev) => [...prev, { id: itemId, text: preview, created_at: nowSec, updated_at: nowSec }]);
      const payload: Record<string, unknown> = { text: trimmed, ...(files.length ? { files } : {}), queue: true };
      sendQueue.mutate(
        { op_id: opId, kind: 'say', topic_key: topicKey, payload },
        {
          onError: (e: Error) => {
            // 没进队列：从队列栏拿掉，在对话里留一个“没发出去”的气泡，能重发、能把字放回输入框（以前只弹一句提示，字就丢了）
            setOptQueue((prev) => prev.filter((q) => q.id !== itemId));
            const shown: PendingFile[] = files.map((f: SayFile) => ({ name: f.name, mime: f.mime, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
            addPending(topicKey, {
              id: opId, text: trimmed, at: Date.now(), baseSeq: maxSeqRef.current, phase: 'failed', error: errorText(e), ...(shown.length ? { files: shown } : {}),
              retry: { kind: 'say', topic_key: topicKey, payload }, draft: rawText,
            });
          },
        },
      );
    },
    [topicKey, sendQueue],
  );

  const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey) ?? (tq.data?.topic as SnapshotTopic | undefined);
  const serverQueued: QueuedInputView[] = useMemo(() => topic?.queued_inputs ?? [], [topic?.queued_inputs]);
  const unconsumedQueued: QueuedInputView[] = useMemo(
    () => (mode === 'topic' && !butler ? mergeQueuedInputs(serverQueued, optQueue, queueHiddenIds, EMPTY_QUEUE_OVERRIDES) : []),
    [mode, butler, serverQueued, optQueue, queueHiddenIds],
  );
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
  maxSeqRef.current = maxSeq;
  const turnRunning: boolean = turns.some((t: TurnView) => t.status === 'running');
  const running: boolean = turnRunning || (!!topic && isRunning(topic));
  // 只有子 Agent 在做（v37）：主模型这一轮已结束、还没接手。这时没有“插入本轮”，新发的话排队，等子 Agent 交回、主模型看完再发
  const subOnly: boolean = running && onlySubagents(topic, turnRunning);
  const subLive: number = liveSubagents(topic);
  const mainRunning: boolean = running && !subOnly;
  const question = data?.question ?? null;
  const loaded: boolean = !isPlaceholderData;
  const [dismissedOps, setDismissedOps] = useState<string[]>([]);
  // T379：草稿状态完全下沉至 Composer 内部，Conversation 只保留 ref 同步，打字零整树重绘
  const draftRef = useRef<{ key: string; text: string }>({ key: topicKey, text: getDraft(topicKey) });
  if (draftRef.current.key !== topicKey) {
    draftRef.current = { key: topicKey, text: getDraft(topicKey) };
  }
  const getText = useCallback((): string => draftRef.current.text, []);
  const setText = useCallback((v: string): void => {
    draftRef.current = { key: topicKey, text: v };
  }, [topicKey]);
  const getMaxSeq = useCallback((): number => maxSeqRef.current, []);
  const input = useRef<ComposerHandle>(null);
  const form = useQuestionForm(topicKey, question, roomAsk ? roomAsk.ops : outbox, butler);

  const detailTopic: SnapshotTopic | undefined =
    loaded && tq.data?.topic?.key === topicKey ? (tq.data.topic as SnapshotTopic) : undefined;
  const detailKind = detailTopic?.kind;
  const detailUnseen = detailTopic?.unseen;
  const detailTone = detailTopic?.tone;
  const detailUpdatedAt: number = detailTopic?.updated_at ?? 0;

  useEffect(() => {
    if (butler || detailKind !== 'topic' || (!detailUnseen && detailTone !== 'result')) return;
    const seenAt: number = detailUpdatedAt;
    if (!markSeenSent(topicKey, seenAt)) return;
    qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (prev) =>
      prev
        ? {
            ...prev,
            topics: prev.topics.map((t: SnapshotTopic) =>
              t.key === topicKey && t.updated_at <= seenAt
                ? { ...t, unseen: false, ...(t.tone === 'result' ? { tone: 'done' } : {}) }
                : t,
            ),
          }
        : prev,
    );
    postOutboxQuiet({
      op_id: newOpId(),
      kind: 'seen',
      topic_key: topicKey,
      payload: seenAt > 0 ? { seen_at: seenAt } : {},
    });
  }, [butler, detailKind, detailUnseen, detailTone, detailUpdatedAt, topicKey, qc]);

  const findEchoedOwner = useCallback((p: Pending): TurnView | undefined => (
    turns.find((t: TurnView) => t.role === 'owner'
      && (t.seq > p.baseSeq
        || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS)
        || (t.seq >= p.baseSeq - 8 && (t.started_at ?? 0) * 1000 >= p.at - 5_000))
      && (p.files?.length ? t.body.trim().startsWith(p.text.trim()) : t.body.trim() === p.text.trim()))
  ), [turns]);

  // 同步过滤已在 turns 中回显的 pending，消除“真实气泡 + 乐观气泡”同屏 1 帧双显跳动
  const visiblePending: Pending[] = useMemo(() => {
    if (!pending.length || !loaded) return pending;
    return pending.filter((p: Pending) => {
      if (findEchoedOwner(p)) return false;
      if (room && turns.some((t: TurnView) => t.key === `ob-${p.id}`)) return false;
      return true;
    });
  }, [pending, loaded, findEchoedOwner, room, turns]);

  useEffect(() => {
    if (!pending.length || !loaded) return;
    const gone: string[] = [];
    for (const p of pending) {
      // 补充进在跑的任务时，你那一行排在在跑那一轮前面、占了它原来的 seq（它挪到下一个）：同 seq 的，写下的时刻在发出之后（容两分钟钟差）也算回来了
      const back: TurnView | undefined = findEchoedOwner(p);
      const echoed: boolean = !!back;
      // 你那一行回来了、Covey 的图还没到：那一行先接着画这里的本地图（T933），不退回“附件：图片 N 张”
      if (back && !back.images?.length) keepLocalImages(back.key, localImagesOf(p.files));
      const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
      const landed: boolean = !!room && turns.some((t: TurnView) => t.key === `ob-${p.id}`);
      if (echoed || landed || (row?.state === 'done' && (ageMs(p.at) ?? 0) > 20000)) gone.push(p.id);
    }
    if (gone.length) removePending(topicKey, gone);
  }, [pending, turns, outbox, loaded, topicKey, room, findEchoedOwner]);

  const keptRows = useRef<RoomTurn[]>(NO_ROWS);
  const rows: TurnView[] = useMemo(() => {
    if (inRoom) return turns;
    // 话题页同理：有一轮在跑时轮次每 0.6 秒刷新一次，没变的轮次保持原来的对象
    keptRows.current = keepRows(keptRows.current, topicRows(turns, collabs, topicKey));
    return keptRows.current;
  }, [inRoom, turns, collabs, topicKey]);
  const groups: Group[] = useMemo(() => groupTurns(rows), [rows]);
  const groupKeys: string[] = useMemo(() => groups.map((g: Group, i: number) => groupKey(g) || `o${i}`), [groups]);
  // W50 UI-B5 滑窗状态：按整条消息块管理真实高度表、视口、锚点与 UP-13 展开保活
  const heightsRef = useRef<Map<string, number>>(new Map());
  const heightsTopicRef = useRef<string>(topicKey);
  if (heightsTopicRef.current !== topicKey) {
    heightsTopicRef.current = topicKey;
    heightsRef.current = new Map<string, number>();
  }
  const onMeasureItem = useCallback((key: string, height: number): void => {
    heightsRef.current.set(key, height);
  }, []);
  const [feedViewportH, setFeedViewportH] = useState<number>(0);
  const [feedScrollTop, setFeedScrollTop] = useState<number>(0);
  const [followBottom, setFollowBottom] = useState<boolean>(true);
  const [jumpAnchorGroup, setJumpAnchorGroup] = useState<number | null>(null);
  const [jumpTick, setJumpTick] = useState<number>(0);
  const [expandedVersion, setExpandedVersion] = useState<number>(0);
  const lastClearedRevealRef = useRef<number | null>(null);
  const anchorLandedRef = useRef<boolean>(false);
  const anchorScrollTopRef = useRef<number | null>(null);
  const scrollbarDragRef = useRef<boolean>(false);
  useEffect(() => {
    setFeedScrollTop(0);
    setFollowBottom(true);
    setJumpAnchorGroup(null);
    setJumpTick(0);
    lastClearedRevealRef.current = null;
    anchorLandedRef.current = false;
    anchorScrollTopRef.current = null;
    scrollbarDragRef.current = false;
  }, [topicKey]);
  const baseMarks: Mark[] = useMemo(() => (desktop && loaded ? chatMarks(groups) : []), [desktop, loaded, groups]);
  const lastAgentSeq: number | null = [...groups].reverse().find((g: Group) => g.agent && g.agent.role !== 'event')?.agent?.seq ?? null;
  const topicWho: string = harnessName(topic?.harness ?? '') || 'Covey';
  const topicAvatar: React.ReactNode = useMemo(() => <Hx harness={topic?.harness ?? ''} />, [topic?.harness]);

  const asking = question && question.state === 'open' ? question : null;
  const activeAskToken: string = asking?.token ?? '';
  const [questionFolded, setQuestionFolded] = useState<boolean>(false);
  const [yieldChattingToken, setYieldChattingToken] = useState<string>('');
  const [expandQuestionSig, setExpandQuestionSig] = useState<number>(0);
  useEffect(() => {
    setQuestionFolded(false);
    setYieldChattingToken('');
  }, [topicKey, activeAskToken]);
  const hasOpenQuestion: boolean = !butler && !!asking && asking.questions.length > 0 && !form.locked;
  const yieldChatting: boolean = Boolean(activeAskToken && yieldChattingToken === activeAskToken);
  const yieldBottom: boolean = hasOpenQuestion && !questionFolded && !yieldChatting;
  const jumpToQuestion = useCallback((): void => {
    setYieldChattingToken('');
    setExpandQuestionSig((n: number) => n + 1);
    window.requestAnimationFrame(() => {
      document.getElementById('a-question')?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
  }, []);
  // UI-B1：问题卡作答已收归卡内原生输入，底栏只在点“先聊别的”或题卡收折/答完后显示 Composer，不再劫持底栏提交
  const answering = false;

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
  const councilSignal: string = councils.map((c: CouncilView) => `${c.id}:${c.status}:${c.stage}:${c.messages?.length ?? 0}:${c.updated_at ?? 0}`).join(',');
  const subagentSignal: string = subagents.map((s) => `${s.thread_id}:${s.status}:${s.step_count}:${s.conclusion.length}`).join(',');
  const clearSelRef = useRef<() => void>(() => {});
  const runningTurnsSig: string = turns
    .filter((t: TurnView) => t.status === 'running')
    .map((t: TurnView) => {
      const lastEv = t.live_events?.[t.live_events.length - 1];
      const lastStep = t.steps?.[t.steps.length - 1];
      const stageCode: string = typeof t.live_stage === 'string' ? t.live_stage : (t.live_stage?.code ?? '');
      return `${t.seq}:${t.body.length}:${t.steps?.length ?? 0}:${lastStep?.status ?? ''}:${lastStep?.label?.length ?? 0}:${t.live_events?.length ?? 0}:${lastEv?.text?.length ?? 0}:${stageCode}:${t.reasoning_chars ?? 0}:${t.live_seq ?? 0}`;
    })
    .join('|');
  // 乐观助手卡直挂到真实 running agent turn 现身，不再被 /snapshot 抢先翻红 mainRunning 提前卸掉造成二次闪烁
  const hasOptimisticCard: boolean = mode === 'topic' && !turnRunning && pending.some((p: Pending) => p.phase !== 'failed');
  const signal = `${turns.length}:${turns[turns.length - 1]?.seq ?? 0}:${turns[turns.length - 1]?.status ?? ''}:${turns[turns.length - 1]?.body.length ?? 0}:${turns[turns.length - 1]?.steps?.length ?? 0}:${runningTurnsSig}:${visiblePending.length}:${hasOptimisticCard ? 1 : 0}:${outbox[0]?.seq ?? 0}:${question?.token ?? ''}:${question?.state ?? ''}:${running}:${councilSignal}:${subagentSignal}`;
  const {
    box,
    isFollowing,
    latest,
    askSeen,
    hl,
    onScroll,
    onWheel: onFollowWheel,
    onTouchStart,
    onTouchMove,
    onKeyDown,
    onPointerDown,
    toLatest,
    followOnSend,
    jumpToSeq,
    revealSeq,
    unfollowAndSync,
    holdPlace,
    restorePlace,
    pull,
  } = useScrollFollow({
    topicKey,
    loaded,
    hasFatalError: isError && !data,
    signal,
    turns,
    onUserScroll,
    onScrollSideEffect: () => clearSelRef.current(),
  });
  const lastVisibleRef = useRef<{ seq: number; groupIdx: number; offset: number } | null>(null);
  const breakpointAnchorRef = useRef<number | null>(null);
  const prevDesktopRef = useRef<boolean>(desktop);
  if (prevDesktopRef.current !== desktop) {
    prevDesktopRef.current = desktop;
    // 跨 1024px 断点：先锁定阅读锚点并清掉旧断点高度表，再让滑窗以锚点为中心挂载，避免历史消息卸载与大跳位
    heightsRef.current.clear();
    if (!isFollowing()) {
      const el: HTMLDivElement | null = box.current;
      let vis = lastVisibleRef.current;
      if (!vis && el) {
        const feedTop: number = el.getBoundingClientRect().top;
        for (const node of el.querySelectorAll<HTMLElement>('[data-seq]')) {
          const seq: number = Number(node.dataset.seq);
          if (!Number.isFinite(seq) || seq <= 0) continue;
          const r: DOMRect = node.getBoundingClientRect();
          if (r.bottom > feedTop + 1) {
            const gIdx: number = groups.findIndex((g: Group) => g.agent?.seq === seq || g.owner.some((o) => o.seq === seq));
            if (gIdx >= 0) {
              vis = { seq, groupIdx: gIdx, offset: r.top - feedTop };
              break;
            }
          }
        }
      }
      if (vis) {
        holdPlace({ seq: vis.seq, offset: vis.offset });
        breakpointAnchorRef.current = vis.groupIdx;
      } else {
        holdPlace();
      }
    }
  }
  const jumpGroup = useMemo(() => revealSeq === null ? -1 : groups.findIndex(
    (g) => g.agent?.seq === revealSeq || g.owner.some((o) => o.seq === revealSeq),
  ), [groups, revealSeq]);
  const effectiveAnchor: number | null =
    revealSeq !== null && jumpGroup >= 0 && revealSeq !== lastClearedRevealRef.current
      ? jumpGroup
      : (jumpAnchorGroup ?? breakpointAnchorRef.current);
  const windowResult: FeedWindowResult = useMemo(
    () => computeFeedWindow({
      keys: groupKeys,
      heights: heightsRef.current,
      scrollTop: feedScrollTop,
      viewportHeight: feedViewportH,
      desktop,
      followBottom: followBottom && effectiveAnchor === null,
      anchorIndex: effectiveAnchor,
    }),
    [groupKeys, feedScrollTop, feedViewportH, desktop, followBottom, effectiveAnchor],
  );
  const windowResultRef = useRef<FeedWindowResult>(windowResult);
  windowResultRef.current = windowResult;
  const followBottomRef = useRef<boolean>(followBottom);
  followBottomRef.current = followBottom;
  const groupKeysRef = useRef<string[]>(groupKeys);
  groupKeysRef.current = groupKeys;
  const desktopRef = useRef<boolean>(desktop);
  desktopRef.current = desktop;
  const revealSeqRef = useRef<number | null>(revealSeq);
  revealSeqRef.current = revealSeq;
  const effectiveAnchorRef = useRef<number | null>(effectiveAnchor);
  effectiveAnchorRef.current = effectiveAnchor;

  // URL ?seq= / ?turn=、浏览器后退恢复或 JumpRail 定位生效时：关闭 followBottom，并在 scrollIntoView 落位后同步锚点 scrollTop
  useEffect(() => {
    if (effectiveAnchor === null || !loaded) {
      anchorLandedRef.current = false;
      anchorScrollTopRef.current = null;
      return;
    }
    setFollowBottom(false);
    const el: HTMLDivElement | null = box.current;
    if (el) {
      anchorLandedRef.current = true;
      anchorScrollTopRef.current = el.scrollTop;
      setFeedScrollTop(el.scrollTop);
    }
  }, [effectiveAnchor, revealSeq, loaded, jumpTick, box]);

  // 滑窗区间 [start, end) 移动时刷新 marks 数组引用，令 A3 JumpRail 重建当前挂载窗口的 [data-seq] 二分位置表
  const marks: Mark[] = useMemo(
    () => (baseMarks.length > 1 ? [...baseMarks] : baseMarks),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [baseMarks, windowResult.start, windowResult.end],
  );

  // 订阅 chatTurn 中 mobile-reply-fold-toggle 写入的 expandedReplyStore，单一真源更新跨滑窗保活索引
  useEffect(() => expandedReplyStore.subscribe(() => setExpandedVersion((v: number) => v + 1)), []);

  // 手机端已展开的 UP-13 长回复跨滑窗保活（桌面端不折叠且有 JumpRail，不参与保活）
  const pinnedIndices: number[] = useMemo(() => {
    if (desktop) return [];
    const set: ReadonlySet<string> = expandedReplyStore.expandedIdsOf(topicKey);
    if (!set.size) return [];
    const out: number[] = [];
    for (let i = 0; i < groups.length; i += 1) {
      const agKey: string = groups[i].agent ? replyExpandKey(groups[i].agent!) : '';
      if ((agKey && set.has(agKey)) || set.has(groupKeys[i])) out.push(i);
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [desktop, topicKey, groups, groupKeys, expandedVersion]);

  const mountedIndices: number[] = useMemo(
    () => computeMountedIndices(windowResult.start, windowResult.end, pinnedIndices),
    [windowResult.start, windowResult.end, pinnedIndices],
  );

  // 共享单例 ResizeObserver 跟踪滚动容器高度
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    const syncH = (): void => {
      const h: number = el.clientHeight;
      if (h > 0) {
        setFeedViewportH((cur: number) => {
          if (cur === h) return cur;
          if (cur > 0 && !isFollowing()) holdPlace();
          return h;
        });
      }
    };
    syncH();
    return observeResize(el, syncH);
  }, [box, loaded, topicKey, holdPlace, isFollowing]);

  // 仅当滚动跨过当前滑窗边界或需释放跳转锚点时才触发 React 更新，窗口内滚动零重渲染
  const winRafRef = useRef<number>(0);
  const clearJumpAnchor = useCallback((): void => {
    // 普通拖动由滚动帧统一换窗并保留阅读位置，别让每个 touchmove 提前换一次。
    if (effectiveAnchorRef.current === null) return;
    if (!isFollowing()) holdPlace();
    lastClearedRevealRef.current = revealSeqRef.current;
    anchorLandedRef.current = false;
    anchorScrollTopRef.current = null;
    breakpointAnchorRef.current = null;
    setJumpAnchorGroup(null);
    const el: HTMLDivElement | null = box.current;
    if (el) setFeedScrollTop(el.scrollTop);
  }, [box, holdPlace, isFollowing]);
  const syncWindowFromScroll = useCallback((): void => {
    winRafRef.current = 0;
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const top: number = el.scrollTop;
    const client: number = el.clientHeight;
    const nextFollow: boolean = isFollowing();
    if (!nextFollow) {
      const feedTop: number = el.getBoundingClientRect().top;
      for (const node of el.querySelectorAll<HTMLElement>('[data-seq]')) {
        const seq: number = Number(node.dataset.seq);
        if (!Number.isFinite(seq) || seq <= 0) continue;
        const r: DOMRect = node.getBoundingClientRect();
        if (r.bottom > feedTop + 1) {
          const itemKey: string | undefined = node.closest<HTMLElement>('.fw-item')?.dataset.fwKey;
          const gIdx: number = itemKey ? groupKeysRef.current.indexOf(itemKey) : -1;
          if (gIdx >= 0) {
            lastVisibleRef.current = { seq, groupIdx: gIdx, offset: r.top - feedTop };
            break;
          }
        }
      }
    } else {
      lastVisibleRef.current = null;
    }
    const cur: FeedWindowResult = windowResultRef.current;
    const candidate: FeedWindowResult = computeFeedWindow({
      keys: groupKeysRef.current,
      heights: heightsRef.current,
      scrollTop: top,
      viewportHeight: client,
      desktop: desktopRef.current,
      followBottom: nextFollow,
      anchorIndex: null,
    });
    const releaseAnchor: boolean = shouldReleaseAnchorOnScroll({
      anchorIndex: effectiveAnchorRef.current,
      anchorLanded: anchorLandedRef.current,
      candidateStart: candidate.start,
      candidateEnd: candidate.end,
      scrollTop: top,
      anchorScrollTop: anchorScrollTopRef.current,
      scrollbarDragging: scrollbarDragRef.current,
    });
    if (releaseAnchor) {
      lastClearedRevealRef.current = revealSeqRef.current;
      anchorLandedRef.current = false;
      anchorScrollTopRef.current = null;
      breakpointAnchorRef.current = null;
      setJumpAnchorGroup(null);
    }
    if (
      releaseAnchor ||
      candidate.start !== cur.start ||
      candidate.end !== cur.end ||
      candidate.windowed !== cur.windowed ||
      nextFollow !== followBottomRef.current
    ) {
      if (!nextFollow && !releaseAnchor && (candidate.start !== cur.start || candidate.end !== cur.end)) holdPlace();
      setFollowBottom(nextFollow);
      setFeedScrollTop(top);
    }
  }, [box, holdPlace, isFollowing]);

  useEffect(() => {
    const endDrag = (): void => {
      scrollbarDragRef.current = false;
    };
    window.addEventListener('pointerup', endDrag, { passive: true });
    window.addEventListener('pointercancel', endDrag, { passive: true });
    return () => {
      window.removeEventListener('pointerup', endDrag);
      window.removeEventListener('pointercancel', endDrag);
      if (winRafRef.current) {
        window.cancelAnimationFrame(winRafRef.current);
        winRafRef.current = 0;
      }
    };
  }, []);

  const onFeedScroll = useCallback((): void => {
    onScroll();
    if (!winRafRef.current) {
      winRafRef.current = window.requestAnimationFrame(syncWindowFromScroll);
    }
  }, [onScroll, syncWindowFromScroll]);

  const onFeedPointerDown = useCallback((e: React.PointerEvent<HTMLDivElement>): void => {
    onPointerDown(e);
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const rect: DOMRect = el.getBoundingClientRect();
    if (isScrollbarPointerDown({
      targetIsContainer: e.target === el,
      clientX: e.clientX,
      rectLeft: rect.left,
      rectRight: rect.right,
      clientWidth: el.clientWidth,
      offsetWidth: el.offsetWidth,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    })) {
      scrollbarDragRef.current = true;
      clearJumpAnchor();
    }
  }, [onPointerDown, box, clearJumpAnchor]);

  const onWheel = useCallback((e: React.WheelEvent): void => {
    clearJumpAnchor();
    onFollowWheel(e);
  }, [clearJumpAnchor, onFollowWheel]);

  const onFeedTouchMove = useCallback((e: React.TouchEvent): void => {
    clearJumpAnchor();
    onTouchMove(e);
  }, [clearJumpAnchor, onTouchMove]);

  const onFeedKeyDown = useCallback((e: React.KeyboardEvent): void => {
    clearJumpAnchor();
    onKeyDown(e);
  }, [clearJumpAnchor, onKeyDown]);

  const onJumpMark = useCallback((seq: number): void => {
    const idx: number = groups.findIndex((g: Group) => g.agent?.seq === seq || g.owner.some((o) => o.seq === seq));
    if (idx >= 0) {
      if (winRafRef.current) {
        window.cancelAnimationFrame(winRafRef.current);
        winRafRef.current = 0;
      }
      anchorLandedRef.current = false;
      anchorScrollTopRef.current = null;
      scrollbarDragRef.current = false;
      lastClearedRevealRef.current = null;
      setFollowBottom(false);
      setJumpAnchorGroup(idx);
      setJumpTick((n: number) => n + 1);
    }
    jumpToSeq(seq);
  }, [groups, jumpToSeq]);

  const onFollowOnSend = useCallback((): void => {
    lastClearedRevealRef.current = revealSeq;
    setJumpAnchorGroup(null);
    setFollowBottom(true);
    followOnSend();
  }, [revealSeq, followOnSend]);

  const onToLatest = (): void => {
    // 末条还没挂载时，平滑滚过的会是空白占位块。和发送消息一样，换窗后立即贴底。
    if (windowResult.bottomSpacerPx > 0) return onFollowOnSend();
    lastClearedRevealRef.current = revealSeq;
    setJumpAnchorGroup(null);
    setFollowBottom(true);
    toLatest();
  };

  const olderRoom: boolean = !!room && rq.data?.has_more === true;
  const [fetchingOlder, setFetchingOlder] = useState<boolean>(false);
  /** 往上补更早的大厅/专项分页：滑窗已到最顶部且服务端还有更早批次时拉取 */
  const loadEarlier = (): void => {
    if (windowResult.start > 0) {
      holdPlace();
      clearJumpAnchor();
      setFollowBottom(false);
      const targetStart: number = Math.max(0, windowResult.start - 15);
      setJumpAnchorGroup(targetStart);
      return;
    }
    if (!olderRoom || fetchingOlder) return;
    setFetchingOlder(true);
    holdPlace();
    void loadOlderRoom(qc, roomProject)
      .finally(() => {
        setFetchingOlder(false);
      });
  };
  const loadEarlierRef = useRef(loadEarlier);
  loadEarlierRef.current = loadEarlier;
  const handleBeforeAutoFold = useCallback((anchorEl?: Element | null): void => {
    if (!isFollowing()) holdPlace(anchorEl ?? undefined);
  }, [isFollowing, holdPlace]);
  const handleAfterAutoFold = useCallback((): void => {
    if (isFollowing()) {
      pull();
      return;
    }
    if (restorePlace()) {
      const el: HTMLDivElement | null = box.current;
      if (el) setFeedScrollTop(Math.max(0, el.scrollTop));
    }
  }, [isFollowing, pull, restorePlace, box]);

  useLayoutEffect(() => {
    const adjusted: boolean = restorePlace();
    const el: HTMLDivElement | null = box.current;
    if (breakpointAnchorRef.current !== null) {
      breakpointAnchorRef.current = null;
      if (el && !isFollowing()) {
        holdPlace();
        setFeedScrollTop(Math.max(0, el.scrollTop));
      } else if (isFollowing()) {
        pull();
      }
    } else if (adjusted && el && !isFollowing()) {
      setFeedScrollTop(Math.max(0, el.scrollTop));
    }
  }, [windowResult.start, windowResult.end, windowResult.topSpacerPx, groups.length, desktop, holdPlace, restorePlace, pull, isFollowing, box]);
  // 滚到顶附近自动补服务端更早分页（大厅/专项页 room 模式）
  const earlier = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const mark: HTMLDivElement | null = earlier.current;
    const root: HTMLDivElement | null = box.current;
    if (!mark || !root || !loaded || windowResult.start > 0 || !olderRoom || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver((hits: IntersectionObserverEntry[]) => {
      if (hits.some((h: IntersectionObserverEntry) => h.isIntersecting)) loadEarlierRef.current();
    }, { root, rootMargin: '240px 0px 0px 0px' });
    io.observe(mark);
    return () => io.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, windowResult.start, olderRoom, topicKey]);
  const prevPendingCount = useRef<number>(pending.length);
  const prevFormLocked = useRef<boolean>(form.locked);
  useLayoutEffect(() => {
    const prevP: number = prevPendingCount.current;
    const prevL: boolean = prevFormLocked.current;
    prevPendingCount.current = pending.length;
    prevFormLocked.current = form.locked;
    if (pending.length > prevP || (!prevL && form.locked)) onFollowOnSend();
  }, [pending.length, form.locked, onFollowOnSend]);
  useEffect(() => {
    prevPendingCount.current = pending.length;
    prevFormLocked.current = form.locked;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [topicKey]);

  const {
    route,
    hasQuote,
    councilModal,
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
    getText,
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
    onFollowBottom: onFollowOnSend,
  });
  React.useImperativeHandle(leadDraftRef, () => (draft: string) => {
    const composer = input.current;
    if (!leadKey || leadKey !== topicKey || !composer?.setText || !loaded) return '负责人对话尚未就绪，请稍后重试。';
    if (hasOpenQuestion) return '负责人正在等回答，请先处理问题。可先复制下面的指令。';
    if (composer.occupied || hasQuote) return '对话中已有草稿、附件或引用，已保留。可先复制下面的指令。';
    composer.setText(draft);
    if (desktop) requestAnimationFrame(() => input.current?.focus());
    return '';
  });
  clearSelRef.current = () => { if (sel) clearSel(); };

  const leadBusy: boolean = (!!topic && (isRunning(topic) || toneOf(topic) === 'queued'))
    || roomTurns.some((t: RoomTurn) => t.topic_key === topicKey && t.status === 'running');
  const { stopping, stop } = useStopController(topicKey, running || Boolean(room?.lead && leadBusy), outbox, topic, turns, room);
  const onTextRef = useRef(onText);
  onTextRef.current = onText;

  const recallToComposer = useCallback(
    (recalled: string): void => {
      if (activeAskToken) setYieldChattingToken(activeAskToken);
      const next: string = mergeRecallIntoDraft(getText(), recalled);
      setDraft(topicKey, next);
      input.current?.setText?.(next);
      onTextRef.current(next);
      window.requestAnimationFrame(() => input.current?.focus());
    },
    [activeAskToken, topicKey, getText],
  );

  const recallLatestQueued = useCallback((): boolean => {
    if (mode !== 'topic' || butler || !unconsumedQueued.length) return false;
    const target: QueuedInputView = unconsumedQueued[unconsumedQueued.length - 1];
    if (recallingQueueRef.current.has(target.id)) return false;
    recallingQueueRef.current.add(target.id);
    setQueueHiddenIds((prev) => new Set([...prev, target.id]));
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp({
          op_id: newOpId(),
          kind: 'queue_remove',
          topic_key: topicKey,
          payload: { item_id: target.id },
        }, qc);
        if (r.phase !== 'done') {
          setQueueHiddenIds((prev) => {
            const next = new Set(prev);
            next.delete(target.id);
            return next;
          });
          toast.error(opWords(r.phase, r.message));
          return;
        }
        setOptQueue((prev) => prev.filter((q) => q.id !== target.id));
        recallToComposer(target.text);
        toast.message('已撤回排队消息并放回输入框');
      } finally {
        recallingQueueRef.current.delete(target.id);
      }
    })();
    return true;
  }, [mode, butler, unconsumedQueued, topicKey, recallToComposer, qc]);

  const onUpArrowRecall = useCallback((): boolean => {
    if (mode !== 'topic' || butler) return false;
    const ok: boolean = canUpArrowRecall({
      text: getText(),
      hasAttachments: false,
      hasBlockedOverlay: queueEditing || hasRecallBlockingOverlay(),
      unconsumedQueuedCount: unconsumedQueued.length,
    });
    if (!ok) return false;
    return recallLatestQueued();
  }, [mode, butler, queueEditing, unconsumedQueued.length, recallLatestQueued, getText]);

  const stopRef = useRef(stop);
  stopRef.current = stop;
  const recallLatestRef = useRef(recallLatestQueued);
  recallLatestRef.current = recallLatestQueued;
  const escArmedRef = useRef(escArmed);
  escArmedRef.current = escArmed;

  useEffect(() => {
    if (mode !== 'topic' || butler) return undefined;
    const clearArm = (): void => {
      if (escTimerRef.current !== null) {
        window.clearTimeout(escTimerRef.current);
        escTimerRef.current = null;
      }
      setEscArmed(null);
    };
    const onWinKey = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.isComposing || e.repeat || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      const inRich: boolean = e.target instanceof Element && Boolean(e.target.closest('.cp-rich'));
      if (e.defaultPrevented && !inRich) return;
      const action: DoubleEscAction = decideDoubleEscAction({
        running,
        stopping,
        unconsumedQueuedCount: unconsumedQueued.length,
        hasBlockedOverlay: queueEditing || hasRecallBlockingOverlay(),
      });
      if (action === 'none') {
        clearArm();
        return;
      }
      const cur = escArmedRef.current;
      const now: number = Date.now();
      if (cur && cur.action === action && now - cur.at <= ESC_DOUBLE_WINDOW_MS) {
        e.preventDefault();
        clearArm();
        if (action === 'recall_queued') {
          recallLatestRef.current();
        } else if (action === 'stop_only') {
          stopRef.current();
        }
        return;
      }
      if (escTimerRef.current !== null) window.clearTimeout(escTimerRef.current);
      setEscArmed({ action, at: now });
      escTimerRef.current = window.setTimeout(() => {
        escTimerRef.current = null;
        setEscArmed(null);
      }, ESC_DOUBLE_WINDOW_MS + 40);
    };
    window.addEventListener('keydown', onWinKey);
    return () => {
      window.removeEventListener('keydown', onWinKey);
      if (escTimerRef.current !== null) {
        window.clearTimeout(escTimerRef.current);
        escTimerRef.current = null;
      }
    };
  }, [mode, butler, running, stopping, unconsumedQueued.length, queueEditing]);

  const escHint: string | undefined = escArmed?.action === 'recall_queued'
    ? '再按一次 Esc 撤回最近一条排队消息'
    : escArmed?.action === 'stop_only'
      ? '再按一次 Esc 停止当前轮'
      : undefined;
  const { canEditResend, handleEditResend } = useEditResend(
    topicKey,
    mode === 'topic' && !butler && !room && !running && topic?.kind === 'topic',
  );
  const onEditTurn = useCallback((seq: number, nextText: string): void => {
    void handleEditResend(seq, nextText);
  }, [handleEditResend]);

  // 挂在某一轮上的会议卡、子 Agent 卡和停住原因：每次重画都新造的话，那一轮的“没变不重画”就失效了。
  // 按轮记着上一次的节点，依赖逐项没变就原样用
  const slots = useRef<Map<string, { deps: readonly unknown[]; node: React.ReactNode }>>(new Map());
  const slotTopic = useRef<string>(topicKey);
  if (slotTopic.current !== topicKey) {
    slotTopic.current = topicKey;
    slots.current = new Map();
  }
  const slot = (key: string, deps: readonly unknown[], make: () => React.ReactNode): React.ReactNode => {
    const hit = slots.current.get(key);
    if (hit && sameDeps(hit.deps, deps)) return hit.node;
    const node: React.ReactNode = make();
    slots.current.set(key, { deps, node });
    return node;
  };

  const turnTopic = (key: string): SnapshotTopic | undefined => topicByKey.get(key);
  const roomLast: Map<string, string> = useMemo(() => {
    const m = new Map<string, string>();
    if (inRoom) for (const t of roomTurns) if (t.role !== 'owner' && t.role !== 'event' && !t.synth && t.topic_key) m.set(t.topic_key, t.key);
    return m;
  }, [inRoom, roomTurns]);
  const busyTopic = (key: string): boolean => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    return !!t && (isRunning(t) || isWaiting(t));
  };

  const ownConfig: React.ReactNode = mode === 'topic' && !butler && (topic?.kind === 'topic' || topic?.kind === 'lead')
    ? <ConfigBar topic={topic} project={snap?.projects.find((p) => p.key === topic.project_key)} workspace={data?.topic.workspace ?? ''} busy={running || toneOf(topic) === 'queued'} onStop={running ? stop : undefined} stopping={stopping} />
    : room?.lead && !butler && topic?.kind === 'lead'
      ? <ConfigBar topic={topic} project={snap?.projects.find((p) => p.key === leadProject)} workspace={tq.data?.topic.workspace ?? ''} busy={leadBusy} onStop={leadBusy ? stop : undefined} stopping={stopping} />
      : butler && !room?.lead && topic?.kind === 'butler' && topic.config
        ? <ConfigBar topic={topic} workspace={topic.config.workspace ?? ''} busy={running || toneOf(topic) === 'queued'} />
        : undefined;

  const nav = useNavigate();
  const leadSwitch = (key: string): string | undefined => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (room?.lead || t?.kind !== 'lead' || !t.project_key) return undefined;
    return `/projects/${encodeURIComponent(t.project_key)}?switch=1`;
  };
  const goSwitch = useCallback((to: string): void => { void nav(to); }, [nav]);
  // 引用：每次重画都是新函数，包一层不变的再往下传（不然每一轮都跟着重画）
  const quoteOfRef = useRef(quoteOf);
  quoteOfRef.current = quoteOf;
  const quoteRow = useCallback((t: RoomTurn): void => {
    if (activeAskToken) setYieldChattingToken(activeAskToken);
    quoteOfRef.current(t);
  }, [activeAskToken]);
  const putQuoteRef = useRef(putQuote);
  putQuoteRef.current = putQuote;
  const quotePut = useCallback((q: QuoteRef): void => {
    if (activeAskToken) setYieldChattingToken(activeAskToken);
    putQuoteRef.current(q);
  }, [activeAskToken]);

  /** 没发出去或没办成的那句，照原样再发一次。
   * 请求本身没成功的（没发出去）用原来的发件号：它其实到了服务器的话会回“已经发过了”，不会变成两句；
   * Covey 回了没办成的，那一条已经有结果，换一个新号发 */
  const retryPending = (p: Pending, row: OutboxView | undefined): void => {
    if (!p.retry) return;
    const renew: boolean = row?.state === 'failed';
    const id: string = renew ? newOpId() : p.id;
    if (renew) {
      removePending(topicKey, [p.id]);
      addPending(topicKey, { ...p, id, at: Date.now(), baseSeq: maxSeq, phase: 'sending', error: undefined });
    } else {
      patchPending(topicKey, id, { phase: 'sending', error: undefined, at: Date.now() });
    }
    resend.mutateAsync({ op_id: id, ...p.retry })
      .then(() => patchPending(topicKey, id, { phase: 'sent' }))
      .catch((e: unknown) => {
        const already: boolean = (e as { response?: { status?: number } })?.response?.status === 409;
        patchPending(topicKey, id, already ? { phase: 'sent' } : { phase: 'failed', error: errorText(e) });
      });
    followOnSend();
  };
  /** 把那句的字放回输入框（已有草稿就接在后面），气泡拿掉；附件放不回去，说一声 */
  const putBackPending = (p: Pending): void => {
    if (activeAskToken) setYieldChattingToken(activeAskToken);
    const back: string = p.draft ?? p.text;
    const curText: string = getText();
    const next: string = curText.trim() ? `${curText.replace(/\s+$/u, '')}\n\n${back}` : back;
    setDraft(topicKey, next);
    input.current?.setText?.(next);
    onText(next);
    removePending(topicKey, [p.id]);
    if (p.files?.length) toast.message('文字放回输入框了，附件要重新添加');
    window.requestAnimationFrame(() => input.current?.focus());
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
  const pendingIds = new Set<string>(pending.map((p: Pending) => p.id));
  const seenOpLines = new Set<string>();
  const recentOps: OutboxView[] = outbox
    .filter((o: OutboxView) => o.kind !== 'seen' && o.kind !== 'stuck_look' && (o.kind !== 'say' || (o.state === 'new' && !pendingIds.has(o.op_id))))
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

  return (
    <div className="conv">
      {head}
      {isError && data ? (
        <div className="conv-errbar" role="status" data-testid="turns-error-banner">
          <span>实时刷新暂连不上服务（{errorText(error)}），正在退避重试</span>
          <button type="button" className="btn sm" onClick={handleReconnect}>立即重试</button>
        </div>
      ) : null}
      {room?.lead && asking ? <AskBand q={asking} /> : null}
      <div className={feedOverlay ? 'feedwrap pg-covered' : 'feedwrap'}>
        {feedHeader}
        <div
          className="feed"
          ref={box}
          onScroll={onFeedScroll}
          onWheel={onWheel}
          onTouchStart={onTouchStart}
          onTouchMove={onFeedTouchMove}
          onKeyDown={onFeedKeyDown}
          onPointerDown={onFeedPointerDown}
          onMouseUp={room ? onMouseUp : undefined}
          data-testid="turns"
          data-fw-start={windowResult.start}
          data-fw-end={windowResult.end}
          data-fw-total={groups.length}
        >
          <div className="col">
            {!loaded && !turns.length ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>载入对话…</p> : null}
            {loaded && !turns.length && !pending.length ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>还没有对话。</p> : null}
            {windowResult.start === 0 && olderRoom ? (
              <div ref={earlier} style={{ display: 'flex', justifyContent: 'center', margin: '6px 0 12px' }}>
                <button type="button" className="btn sm" disabled={fetchingOlder} onClick={loadEarlier}>
                  {fetchingOlder ? '载入更早对话…' : '展开更早对话'}
                </button>
              </div>
            ) : null}
            {windowResult.topSpacerPx > 0 ? (
              <div key="__fw_top" className="fw-spacer" data-testid="fw-top-spacer" aria-hidden="true" style={{ height: windowResult.topSpacerPx }} />
            ) : null}
            {mountedIndices.map((gi: number) => {
              const g: Group = groups[gi];
              const outside: boolean = gi < windowResult.start || gi >= windowResult.end;
              const rt = g.agent as RoomTurn | null;
              const itemKey: string = groupKeys[gi];
              let node: React.ReactNode;
              if (rt?.synth === 'collab') {
                node = <CollabBlock c={collabMap.get(rt.ref ?? '')} seq={rt.seq} snap={names} butler={butlerKey} focus={focusCollab === rt.ref} onQuote={quotePut} />;
              } else if (rt?.synth === 'receipt') {
                const c: CollabView | undefined = collabMap.get(rt.ref ?? '');
                node = (
                  <CollabReceipt r={receiptOf(rt, c, topicKey, names, butlerKey)} rows={rt.rows ?? []} c={c} snap={names} butler={butlerKey} onReply={() => replyCollab(rt, c)} />
                );
              } else if (room && rt?.synth === 'project') {
                node = <ProjectEvent t={rt} />;
              } else if (room && rt?.synth === 'question') {
                // 负责人自己的题就在这页底下（T952）：去答滚过去
                const here: boolean = !!asking && rt.topic_key === room.lead?.key;
                const matchedQ = (snap ?? names)?.questions.find((q) => `q-${q.token}` === rt.key);
                node = <QuestionRow t={rt} topic={nameByKey.get(rt.topic_key)} butler={rt.topic_key === butlerKey} onAnswer={here ? jumpToQuestion : undefined} question={matchedQ} snap={snap ?? names} />;
              } else if (g.agent && g.agent.role === 'event') {
                node = (
                  <div className="mem" data-seq={g.agent.seq} style={{ justifyContent: 'center', margin: '8px 0' }}>
                    <span>{g.agent.body}</span>
                    <span className="t3">{hhmm(g.agent.started_at ?? g.agent.ended_at)}</span>
                  </div>
                );
              } else {
                const gk: string = g.owner[0]?.key ?? g.agent?.key ?? `o${gi}`;
                const councilHits: CouncilView[] | undefined = groupCouncils.get(gi);
                const subHits: SubagentCard[] | undefined = groupSubagents.get(gi);
                const parentRunning: boolean = mainRunning && gi === groups.length - 1;
                const failAgent: TurnView | null = g.agent && g.agent.status === 'failed' ? g.agent : null;
                const actionable: boolean = !!failAgent && failAgent.seq === lastAgentSeq && !running && !asking;
                const pressing: boolean = !topic || stopPressing(topic);
                const canSwitch: boolean = topic?.kind === 'topic';
                node = mode === 'topic' ? (
                  <ChatRound
                    owner={g.owner}
                    agent={g.agent}
                    between={councilHits?.length ? slot(`c:${gk}`, [topicKey, ...councilHits], () => (
                      <div className="mc-inline-slot">
                        {councilHits.map((c: CouncilView) => (
                          <CouncilCard key={c.id} council={c} topicKey={topicKey} />
                        ))}
                      </div>
                    )) : undefined}
                    after={subHits ? slot(`s:${gk}`, [topicKey, parentRunning, ...subHits], () => (
                      <SubagentCards
                        key={`sa-${gk}`}
                        topicKey={topicKey}
                        subagents={subHits}
                        parentRunning={parentRunning}
                      />
                    )) : undefined}
                    hl={hl}
                    who={topicWho}
                    avatar={topicAvatar}
                    fail={failAgent ? slot(`f:${gk}`, [topicKey, failAgent, actionable, pressing, canSwitch], () => (
                      <FailBox
                        failure={failAgent.failure}
                        turn={failAgent}
                        topicKey={topicKey}
                        actionable={actionable}
                        pressing={pressing}
                        canSwitch={canSwitch}
                      />
                    )) : undefined}
                    hideBody={!!g.agent && stopWords(g.agent)}
                    topicKey={topicKey}
                    onEditResend={canEditResend ? onEditTurn : undefined}
                    getMaxSeq={getMaxSeq}
                    liveTopic={g.agent?.status === 'running' ? topic : undefined}
                    connectionLost={g.agent?.status === 'running' ? connectionLost : false}
                    sseMode={g.agent?.status === 'running' ? streamState.mode : undefined}
                    onReconnect={handleReconnect}
                    onStopAndRetry={g.agent?.status === 'running' ? () => handleStopAndRetry(g.agent?.job_id) : undefined}
                    onStopAndSwitch={g.agent?.status === 'running' && canSwitch ? handleOpenSwitch : undefined}
                    onDiagnose={g.agent?.status === 'running' ? handleDiagnose : undefined}
                    busyAction={waitActionBusy}
                    onDomGrow={pull}
                    onBeforeAutoFold={handleBeforeAutoFold}
                    onAfterAutoFold={handleAfterAutoFold}
                  />
                ) : room ? (
                  <RoomRound
                    owner={g.owner}
                    agent={rt}
                    hl={hl}
                    names={names}
                    butlerKey={butlerKey}
                    topic={rt ? nameByKey.get(rt.topic_key) : undefined}
                    liveTopic={rt?.status === 'running' ? topicByKey.get(rt.topic_key) : undefined}
                    actionable={!!rt && rt.status === 'failed' && roomLast.get(rt.topic_key) === rt.key && !busyTopic(rt.topic_key)}
                    onQuote={quoteRow}
                    switchTo={rt && rt.status === 'failed' ? leadSwitch(rt.topic_key) : undefined}
                    onSwitch={goSwitch}
                  />
                ) : (
                  <ChatRound owner={g.owner} agent={g.agent} hl={hl} who={who} topicKey={topicKey} />
                );
              }
              return (
                <FeedWindowItem key={itemKey} itemKey={itemKey} outside={outside} onMeasure={onMeasureItem}>
                  {node}
                </FeedWindowItem>
              );
            })}
            {windowResult.bottomSpacerPx > 0 ? (
              <div key="__fw_bottom" className="fw-spacer" data-testid="fw-bottom-spacer" aria-hidden="true" style={{ height: windowResult.bottomSpacerPx }} />
            ) : null}
            {unmatchedCouncils.map((c: CouncilView) => (
              <CouncilCard key={c.id} council={c} topicKey={topicKey} />
            ))}
            {visiblePending.map((p: Pending) => {
              const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
              return (
                <PendingBubble
                  key={p.id}
                  p={p}
                  row={row}
                  onClose={() => removePending(topicKey, [p.id])}
                  onRetry={p.retry ? () => retryPending(p, row) : undefined}
                  onPutBack={p.retry ? () => putBackPending(p) : undefined}
                />
              );
            })}
            {hasOptimisticCard ? (
              <OptimisticAssistantCard
                who={topicWho}
                avatar={topicAvatar}
                sinceMs={pending.find((p: Pending) => p.phase !== 'failed')?.at ?? Date.now()}
                modelName={topic?.model_name || topic?.model}
                connectionLost={connectionLost}
                onReconnect={handleReconnect}
              />
            ) : null}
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
              <SubagentCards key="sa-tail" topicKey={topicKey} subagents={unmatchedSubagents} parentRunning={mainRunning} />
            ) : null}
            {question ? (
              <div id="a-question">
                <QuestionPanel
                  key={question.token}
                  form={form}
                  topicKey={topicKey}
                  topicNode={topic?.node}
                  butler={butler}
                  onFoldChange={setQuestionFolded}
                  expandSignal={expandQuestionSig}
                />
              </div>
            ) : null}
          </div>
        </div>
        {marks.length > 1 ? (
          <JumpRail marks={marks} feed={box} onJump={onJumpMark} />
        ) : null}
        {sel ? <SelectionQuote at={{ x: sel.x, y: sel.y }} onClick={() => quoteOf(sel.turn, sel.text)} /> : null}
        {latest && !askSeen ? (
          <button type="button" className="btn sm to-latest" onClick={onToLatest} data-testid="to-latest">
            <ArrowDown /> 回到最新
          </button>
        ) : null}
        {feedOverlay ? <div className="pg-layer">{feedOverlay}</div> : null}
      </div>
      {councilModal}
      {yieldBottom && asking ? (
        <QuestionYieldBar
          count={asking.questions.length}
          showJump={!askSeen}
          onJump={jumpToQuestion}
          onSwitchChat={() => {
            if (activeAskToken) setYieldChattingToken(activeAskToken);
            window.requestAnimationFrame(() => input.current?.focus());
          }}
        />
      ) : (
        <>
          {hasOpenQuestion && yieldChatting ? (
            <QuestionAsideBanner queued={mode === 'topic' && !butler} onBack={jumpToQuestion} />
          ) : null}
          <Composer
            key={topicKey}
            topicKey={topicKey}
            maxSeq={maxSeq}
            onValue={onText}
            inputRef={input}
            placeholder={
              waiting && !butler && topic?.kind !== 'lead' ? '写你的回答或补充'
                : mode === 'topic' && subOnly && !butler
                  ? (desktop ? '子 Agent 还在做：回车加入队列，等它交回、主模型看完再发' : '加入队列，子 Agent 交回后再发…')
                  : mode === 'topic' && running && !butler && liveMode === 'queue'
                    ? (desktop ? '输入下一轮要做的事，回车加入队列，本轮结束后自动执行' : '加入队列…')
                    : placeholder
            }
            launch={launch}
            route={route}
            liveMode={mode === 'topic' && running && !butler
              ? (subOnly ? { mode: 'queue', setMode: setLiveMode, queueOnly: true } : { mode: liveMode, setMode: setLiveMode })
              : undefined}
            queuedSlot={
              mode === 'topic' && !butler ? (
                <QueuedTray
                  topicKey={topicKey}
                  items={serverQueued}
                  running={mainRunning}
                  afterSubagents={subOnly}
                  optimisticItems={optQueue}
                  onOptimisticRemove={(id: string) => setOptQueue((prev) => prev.filter((q) => q.id !== id))}
                  externalHiddenIds={queueHiddenIds}
                  onRecallToComposer={recallToComposer}
                  onEditingChange={setQueueEditing}
                />
              ) : null
            }
            onQueueEnqueue={mode === 'topic' && !butler ? onQueueEnqueue : undefined}
            onUpArrowRecall={mode === 'topic' && !butler ? onUpArrowRecall : undefined}
            escHint={escHint}
            onSent={onFollowOnSend}
            harness={topic?.harness}
            config={config ?? ownConfig}
            sendLabel="发送"
            onStop={running ? stop : undefined}
            stopping={running && stopping}
            stopTitle={subOnly && subLive ? `停止 ${subLive} 个子 Agent` : undefined}
            extra={extra !== undefined ? extra : topic?.context && !topic.session ? (ctxLimitOk(topic.context) ? `上下文 ${Math.round(topic.context.used / 1000)}K / ${fmtWindow(topic.context.limit)}` : `上下文 ${Math.round(topic.context.used / 1000)}K`) : undefined}
          />
        </>
      )}
    </div>
  );
};
