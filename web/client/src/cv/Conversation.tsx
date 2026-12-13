import React, { Suspense, createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { usePaneFocused, usePaneNavigate, usePaneRootRef } from './PaneContext';
import { ArrowDown, MessagesSquare } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, OutboxView, QuestionView, RoomRoleFilter, RoomScopeKind, SayFile, SnapshotProject, SnapshotTopic, StopPayload, TurnView } from '@shared/api.interface';
import { UPLOAD_MAX_FILES } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useQueryClient } from '@tanstack/react-query';
import { isRoomFetched, newOpId, useRoomTurns, useSettings, useSnapshot, useSnapshotLive, useTurns, useWebContract, useWebOps, type RoomQuerySpec } from '@client/src/hooks/use-workbench';
import { stableList } from '@client/src/lib/stable';
import { hasOlder, roomFloorOf, withTurnsConfig } from '../data/feedPage';
import { isOverlayPhase, pendingOps, type PendingOp } from '../data/pendingOps';
import { seenToken } from '../data/topicSeen';
import { attachQueueDropRecall, httpStatusOf, sendOp, sendQuiet, useSendOutbox, useTopicOverlayOps, type OpResult } from './sendOp';
import { addPending, dismissFailedSay, getDraft, getLocalImages, getPending, markSeenSent, patchPending, prepareRetryPending, removePending, setDraft, useFailedSays, type Pending, type PendingFile } from '@client/src/lib/conv-store';
import { failFix, failedSayIndex, failedTurnsOf, type FailFix, type FailedSay } from './failedSay';
import { SayFail } from './SayFail';
import { openSwitch } from './switchOpen';
import { afterSend } from '@client/src/lib/idle';
import { ageMs, dateDividerLabel, dayKey, errorText, loadErrorText } from './format';
import { byMember, starterWords, topicAllows } from './groups';
import { Dot, useTick } from './ui';
import type { LaunchBox } from './launch';
import { Composer, type ComposerHandle } from './Composer';
import { queueEnterHint } from './composerText';
import { ConfigBar } from './ConfigBar';
import { CouncilCard } from './CouncilCard';
import { CouncilLauncherModal, familyOfModel, type SortedCouncilModel } from './CouncilPicker';
import { useQuestionForm } from './Question';
import { QuestionAsideBanner, QuestionYieldBar } from './QuestionInput';
import { questionAttachmentsSupported, questionAttKey } from './questionForm';
import { ctxLimitOk, harnessTitle, queuedWords, steerQueues } from './lib';
import {
  isFailedTurn,
  isLeadTopic,
  isManualStoppedTurn,
  isOpenQuestion,
  isOrdinaryTopic,
  isOutboxDone,
  isOutboxFailed,
  isRunningTurn,
  openQuestionKeys,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import {
  filterOwnOutbox,
  liveOwnTurns,
  mergeRoomOutbox,
  ownAskFollowed,
  ownTurnsNeeded,
  resolveRoomRuntimeState,
  selectOwnRuntime,
  type ConversationRoomKind,
} from './convState';
import { FailBox, stopWords } from './Timeline';
import { opLine, opWords } from './opWords';
import { AgentTurn, ChatRound, OwnerBubble } from './chatTurn';
import { localImage, restoreDraftAttachments } from './attachments';
import {
  advanceDoubleEsc,
  buildLocalImageSrcById,
  buildResendPlan,
  decideQueuedRecallOutcome,
  decideStopAndRecallOutcome,
  ESC_DOUBLE_WINDOW_MS,
  extractRecallFromOwners,
  extractRecallFromRound,
  isRecallDomBlocked,
  mergeRecallIntoDraft,
  pickUpArrowRecall,
  planRestoreAttachmentsFeedback,
  restorePendingDraftText,
  type RecallDraft,
} from './recallState';
import { askBand } from './topicText';
import { JumpRail } from './JumpRail';
import { type Mark } from './jumpMarks';
import * as U from './unread';
import './images.css';
import './unread.css';
import './conversation-c.css';
import './m/conversation.css';
import { replyRefs, type ReplyRef } from './replyRef';
import { activityReplyLabel, buildRoom, filterActivityRows, handoverGoes, onlyLead, roomQuestion, speaker, type HandoverGo, type RoomTurn, type Speaker } from './room';
import { RoleAvatar, RouteWho, toQuestion } from './RoomBits';
import { SelectionToolbar } from './SelectionToolbar';
import { NoteExcerptCtx, type NoteExcerptRequest } from './noteExcerptCtx';
import { appendToDraftMarkdown } from './noteModel';
import { copyText } from '@client/src/lib/clipboard';
import { answeredElsewhere, olderBannerState, pickQuestion } from './topicSlot';
import { groupTurns, knownKey, mentionInfo, roomCollabs, topicRows, type Group, type MentionInfo, type QuoteRef } from './collab';
import { UnreadLine, LivePill, ContextMeter, PendingList, QuestionSlot, chatMarks, usePageVisible } from './ConvBits';
import { QueuedBubbles } from './QueuedBubbles';
import { canDo } from './webOps';
import { buildFeedRows, keepClusterKeys, rowHasTurnKey, rowMatchesTarget, type ActRowItem, type FeedRow } from './feedRows';
import { FoldContext, foldScope, type FoldScope } from './foldMemory';
import { ActCluster, ActRow } from './ActRow';
import { artifactRefKey } from './docRoute';
import { registerArtifactMeta } from './docCache';

import { useFeedScroll } from './useFeedScroll';
import { shouldShowAskJump, shouldShowLivePill } from './scrollFollow';
import { FeedAnchor } from './FeedAnchor';
import { groupKey, isHlMatch, useFeedWindow, type HlTarget } from './useFeedWindow';
import { useConvRoute } from './useConvRoute';
import { useConvStop } from './useConvStop';
import { TurnActionsCtx, syncTopicStatusIndex } from './AnswerFoot';
import { ExcerptFloat } from './Md';
import { pairTopicWakeTriggers } from './autoWake';
import type { ShareRound, ShareSpeaker } from './shareFormat';

const ShareModalLazy = React.lazy(() => import('./ShareModal').then((m) => ({ default: m.ShareModal })));
const ForwardLeadModalLazy = React.lazy(() => import('./ForwardLeadModal').then((m) => ({ default: m.ForwardLeadModal })));
/** hold 时画的行（空） */
const NO_ROWS: FeedRow[] = [];
/** 对象的短编号（元素缓存的签名里认“是不是同一个对象”） */
const oids = new WeakMap<object, number>();
let oidNext = 1;
function oid(o: object | null | undefined): number {
  if (!o) return 0;
  let n: number | undefined = oids.get(o);
  if (!n) {
    n = oidNext;
    oidNext += 1;
    oids.set(o, n);
  }
  return n;
}

/** 没有协作时用同一个空数组（免得每次重算对话的分组） */
const NO_COLLABS: CollabView[] = [];
/** 没有失败发言时用同一个空表 */
const NO_FAIL_ELS: ReadonlyMap<string, React.ReactNode> = new Map<string, React.ReactNode>();

/** 只读对话底部停止能力上下文（供允许受控停止的外部直答话题使用） */
export interface ReadonlyStopContext {
  stoppable: boolean;
  stopping: boolean;
  stopLabel: string;
  stopTitle: string;
  onStop: () => void;
}

const ReadonlyStopCtx = createContext<ReadonlyStopContext | null>(null);
export const useReadonlyStop = (): ReadonlyStopContext | null => useContext(ReadonlyStopCtx);

/** 一个对话：话题、负责人、管家共用，一条线三种行（对话块、动作行、动态组）。 */
export const Conversation: React.FC<{
  topicKey: string;
  mode: 'topic' | 'chat';
  who?: string;
  placeholder: string;
  butler?: boolean;
  head?: React.ReactNode;
  /** 滚动区最上面的内容（手机话题页的总览） */
  lead?: React.ReactNode;
  /** 滚动区最下面的内容（手机与窄屏话题记忆，异步加载完成时不推动上方消息） */
  tail?: React.ReactNode;
  /** 输入框上方常驻紧凑区（话题页自动拉起 / 后台守候条），不进滚动流、不与 .feed-dock 重叠 */
  composerLead?: React.ReactNode;
  /** 输入框下面那行小字；不给就是上下文 */
  extra?: React.ReactNode;
  /** 话题页：输入框下沿的配置栏（换配置） */
  config?: React.ReactNode;
  /** 用户自己往下滚（true）或滚回顶上（false）：话题页拿它收起、展开总览。程序滚动不算 */
  onUserScroll?: (down: boolean) => void;
  /** 大厅：输入框可以切到“开新话题” */
  launch?: LaunchBox | null;
  /** 房间视图配置（v83 三路分房：butler 纯管家 / lead 专项负责人 / activity 全部动态） */
  room?: {
    scope?: RoomScopeKind;
    lead?: { key: string; project: string };
    role?: RoomRoleFilter;
    memberKey?: string | null;
    unreadOnly?: boolean;
    onMarkAllReadRef?: React.MutableRefObject<((cb?: Pick<U.RoomReadSyncDeps, 'onSuccess' | 'onError'>) => void) | null>;
    onUnreadCount?: (n: number) => void;
  };
  /** 第 0 帧先只画问题卡和输入框：对话和总览先不画，打开时的滚动定位也等它放开再做 */
  hold?: boolean;
  /** 网页上只能看的话题（群里或外部直答话题，ops 里没有 say）：不画输入框，画这一块（内部可通过 useReadonlyStop 接收受控停止动作） */
  readonly?: React.ReactNode;
  /** 手机页头 ⋯ 菜单触发「请人一起看」：每次递增在输入框末尾补 @ 拉起成员候选 */
  inviteSignal?: number;
  /** 手机端无换配置栏（管家页等）时的可点短模型标签与跳转目标 */
  mobileModelLabel?: string;
  mobileModelTo?: string;
  /** 旁栏精读笔记摘录回调（划词「记入笔记」/ 段落与表格摘录 / 整轮摘录统一走这里） */
  onNoteExcerpt?: (req: NoteExcerptRequest) => void;
  /** 笔记栏「填入输入框」信号：每次递增把 Markdown 追加到当前话题输入框并聚焦（不关笔记栏），带 topicKey 防切话题重放 */
  composerAppendSignal?: { id: number; topicKey?: string; text: string } | null;
  /** 房间或过滤态暂无消息时的可操作空态 */
  empty?: React.ReactNode;
}> = ({ topicKey, mode, who = '', placeholder, butler = false, head, lead, tail, composerLead, empty, extra, config, onUserScroll, launch, room, hold = false, readonly, inviteSignal = 0, mobileModelLabel, mobileModelTo, onNoteExcerpt, composerAppendSignal }) => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const roomProject: string | null = room?.lead?.project ?? null;
  const roomScope: RoomScopeKind | null = room ? (room.scope ?? (room.lead ? 'lead' : 'butler')) : null;
  const isActivityRoom: boolean = roomScope === 'activity';
  const isPureButlerRoom: boolean = roomScope === 'butler';
  const roomSpec: RoomQuerySpec | undefined = useMemo(
    () => (roomScope ? { scope: roomScope, project: roomProject, role: room?.role, unreadOnly: room?.unreadOnly } : undefined),
    [roomScope, roomProject, room?.role, room?.unreadOnly],
  );
  // 首帧无通知预填轻量话题状态索引，effect 统一派发给已挂载的附带条 chip（TurnAttachments 零快照订阅）
  syncTopicStatusIndex(snap?.topics, false);
  useEffect(() => {
    syncTopicStatusIndex(snap?.topics, true);
  }, [snap?.topics]);
  const topicOverlayOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  // 本页正在交的回答（含“不处理”和撤销）：交卷期间快照叠加已经把这道题去掉，问题卡和自身轮次都还要接着跟
  const answeringTokens: string[] = useMemo(
    () => topicOverlayOps.flatMap((op: PendingOp) => (op.intent.type === 'answer' ? [op.intent.token] : [])),
    [topicOverlayOps],
  );
  // 快照里这个会话开着的题
  const snapOpen: QuestionView[] = useMemo(
    () => (snap?.questions ?? []).filter((q: QuestionView) => q.topic_key === topicKey && isOpenQuestion(q)),
    [snap?.questions, topicKey],
  );
  const [ownFollowing, setOwnFollowing] = useState<boolean>(false);
  const [leadProbed, setLeadProbed] = useState<boolean>(false);
  // 纯管家与全部动态不双发 /turns；负责人只在有题等你、本页在交回答、或本次拉到的轮次里还有这道题时拉自己的轮次（convState.ownTurnsNeeded）
  const needOwnTurns: boolean = ownTurnsNeeded({
    room: !!room,
    lead: !!room?.lead,
    answering: answeringTokens.length > 0,
    snapAsks: snapOpen.length > 0,
    following: ownFollowing,
  });
  // 负责人页挂载时先拉一次：点过“不处理”还能撤销的题快照里没有，只有拉了才知道（拉到之前缓存里那份不用）
  const tq = useTurns(topicKey, needOwnTurns || (!!room?.lead && !leadProbed));
  // 本次拉到的负责人轮次里还有这道题：操作收敛、快照去掉题的同一帧照样用，并从下一帧起接着拉，直到拉到的确认题没了（convState.ownAskFollowed）
  const followNow: boolean = !!room?.lead && ownAskFollowed(tq);
  useEffect(() => {
    setOwnFollowing(followNow);
  }, [followNow]);
  useEffect(() => {
    if (tq.isFetchedAfterMount) setLeadProbed(true);
  }, [tq.isFetchedAfterMount]);
  // 不拉取时缓存里那份是冻住的旧数据（飞书上答完的题、跑完的轮次、清空了的排队），下面只认 ownData
  const { data: ownData, ready: ownReady } = liveOwnTurns(needOwnTurns || followNow, tq);
  const rq = useRoomTurns(
    !!room,
    roomProject,
    room ? (room.lead?.key ?? (isActivityRoom ? 'activity' : topicKey)) : null,
    roomScope ? { scope: roomScope, role: room?.role, unreadOnly: room?.unreadOnly } : undefined,
  );
  const roomReadKey: string | null = roomScope ? U.roomReadKeyOf(roomScope, roomProject) : null;
  const serverReadMark: U.ReadMark | null = useMemo(
    () => (roomReadKey ? U.mergeReadMark(snap?.room_reads?.[roomReadKey], rq.data?.room_read ?? null) : null),
    [roomReadKey, snap?.room_reads, rq.data?.room_read],
  );
  const prevRoom = useRef<RoomTurn[] | null>(null);
  const { roomTurns, unfilteredRoomLatest } = useMemo<{ roomTurns: RoomTurn[]; unfilteredRoomLatest: U.ReadMark | null }>(() => {
    if (!room || !rq.data) return { roomTurns: [], unfilteredRoomLatest: null };
    const butlerId: string | null = rq.data.butler_key ?? snap?.butler_key ?? null;
    const all: RoomTurn[] = roomCollabs(
      buildRoom({
        turns: rq.data.turns,
        outbox: rq.data.outbox,
        snap,
        butler: butlerId,
        wakes: !!room.lead,
        hasOlder: hasOlder(rq.data),
        floor: roomFloorOf(rq.data),
      }),
      rq.data.collabs ?? NO_COLLABS,
      snap,
      butlerId,
    );
    const unfilteredLatest: U.ReadMark | null = U.latestMark(all);
    let out: RoomTurn[];
    if (room.lead) {
      out = onlyLead(all, room.lead.key, room.lead.project, snap, rq.data.butler_key ?? null);
    } else if (isActivityRoom) {
      const effectiveActivityMark: U.ReadMark | null = U.mergeReadMark(U.loadRoomMark('activity'), serverReadMark);
      out = filterActivityRows(all, {
        role: room.role,
        memberKey: room.memberKey,
        butlerKey: butlerId,
        snap,
        unreadOnly: room.unreadOnly,
        activityMark: effectiveActivityMark,
        homeReads: snap?.room_reads ?? null,
      });
    } else {
      // 纯管家页优先信任后端 v83 写入的 feed_scopes（冻结历史归属不漂移），老数据回退当前独立话题集合
      const looseKeys = new Set<string>(
        (snap?.topics ?? []).filter((t: SnapshotTopic) => t.kind === 'topic' && !t.project_key && !t.chat && t.key !== butlerId).map((t: SnapshotTopic) => t.key),
      );
      out = all
        .filter((r: RoomTurn) => {
          if (r.synth === 'project') return false;
          if (r.topic_key === butlerId || r.home_room === 'butler') return true;
          if (r.synth === 'sent') return Boolean(r.ref && (r.ref === butlerId || looseKeys.has(r.ref)));
          if (r.synth === 'question') return r.topic_key === butlerId || looseKeys.has(r.topic_key);
          if (Array.isArray(r.feed_scopes)) return r.feed_scopes.includes('butler');
          return looseKeys.has(r.topic_key);
        })
        .map((r: RoomTurn, i: number) => ({ ...r, seq: i + 1 }));
    }
    const st: RoomTurn[] = stableList(prevRoom.current, out, (t: RoomTurn) => t.key, 3);
    prevRoom.current = st;
    return { roomTurns: st, unfilteredRoomLatest: unfilteredLatest };
  }, [room, rq.data, snap, isActivityRoom, serverReadMark]);
  const collabs: CollabView[] = (room ? rq.data?.collabs : ownData?.collabs) ?? NO_COLLABS;
  const collabMap = useMemo(() => new Map<string, CollabView>(collabs.map((c: CollabView) => [c.key, c])), [collabs]);
  const butlerKey: string | null = rq.data?.butler_key ?? snap?.butler_key ?? null;
  const roomAsk = room ? roomQuestion(!!room.lead, ownData, rq.data?.outbox ?? []) : null;
  const mergedOutbox: OutboxView[] = useMemo(
    () => (room ? (room.lead || isPureButlerRoom ? mergeRoomOutbox(ownData?.outbox, rq.data?.outbox) : (rq.data?.outbox ?? [])) : (ownData?.outbox ?? [])),
    [room, isPureButlerRoom, ownData?.outbox, rq.data?.outbox],
  );
  const data = room ? (rq.data ? { ...(ownData ?? {}), turns: roomTurns as TurnView[], question: roomAsk?.question ?? null, outbox: mergedOutbox } : undefined) : ownData;
  useEffect(() => {
    const list: TurnView[] | undefined = data?.turns;
    if (!list?.length) return;
    for (const t of list) {
      if (!t.artifacts?.length || t.job_id === null || t.job_id === undefined) continue;
      const tk: string = t.topic_key || topicKey;
      const jid: string = String(t.job_id);
      if (!tk || !jid) continue;
      for (const a of t.artifacts) {
        const refKey: string = artifactRefKey(a);
        if (!refKey) continue;
        registerArtifactMeta(tk, jid, refKey, {
          name: a.name,
          ...(a.size !== undefined ? { size: a.size } : {}),
          ...(a.link ? { link: a.link } : {}),
        });
      }
    }
  }, [data?.turns, topicKey]);
  const isPlaceholderData: boolean = room ? !rq.data : tq.isPlaceholderData;
  const isError: boolean = room ? rq.isError : tq.isError;
  const error: Error | null = room ? rq.error : tq.error;
  const refetch = room ? rq.refetch : tq.refetch;
  const location = useLocation();
  const [hl, setHl] = useState<HlTarget | null>(null);
  const [shareKey, setShareKey] = useState<string | null>(null);
  const [forwardKey, setForwardKey] = useState<string | null>(null);
  const [queueEditing, setQueueEditing] = useState<boolean>(false);
  const [escArmed, setEscArmed] = useState<boolean>(false);
  const escLastRef = useRef<number>(0);
  const escTimerRef = useRef<number>(0);
  const lastStoppedJobIdRef = useRef<string>('');
  const pendingComposerTaskRef = useRef<(() => void) | null>(null);
  const mountedRef = useRef<boolean>(true);
  const topicKeyRef = useRef<string>(topicKey);
  topicKeyRef.current = topicKey;
  const recallingQueueJobsRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  useEffect(() => {
    setShareKey(null);
    setForwardKey(null);
    setQueueEditing(false);
    setEscArmed(false);
    escLastRef.current = 0;
    lastStoppedJobIdRef.current = '';
    pendingComposerTaskRef.current = null;
    recallingQueueJobsRef.current.clear();
    if (escTimerRef.current) {
      window.clearTimeout(escTimerRef.current);
      escTimerRef.current = 0;
    }
  }, [topicKey]);
  const turnActions = useMemo(() => ({
    onShare: (k: string) => setShareKey(k),
    onForward: (k: string) => setForwardKey(k),
  }), []);
  const qc = useQueryClient();
  const sendOutbox = useSendOutbox();
  const elCache = useRef<Map<string, React.ReactElement>>(new Map());
  const quoteFns = useRef<WeakMap<RoomTurn, () => void>>(new WeakMap());
  const replyActions = useRef<WeakMap<RoomTurn, { label: string; onClick: () => void }>>(new WeakMap());
  const editResendFns = useRef<Map<string, { recall: RecallDraft; fn: () => void }>>(new Map());
  const actRef = useRef<{
    quoteOf: (t: RoomTurn) => void;
    putQuote: (q: QuoteRef) => void;
    replyCollab: (t: RoomTurn, c: CollabView | undefined) => void;
    fillRecall: (draft: RecallDraft) => void;
  }>({
    quoteOf: () => undefined,
    putQuote: () => undefined,
    replyCollab: () => undefined,
    fillRecall: () => undefined,
  });

  // 精简快照里归档话题没有 config：退回轮次接口回的；复用 topicMap O(1) 查找避免线性扫描全量话题
  const topicMap: Map<string, SnapshotTopic> = useMemo(() => new Map<string, SnapshotTopic>((snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t])), [snap?.topics]);
  const snapTopic: SnapshotTopic | undefined = topicMap.get(topicKey);
  const fullTopic = ownData?.topic;
  const topic: SnapshotTopic | undefined = useMemo(
    () => withTurnsConfig(snapTopic, fullTopic) ?? (fullTopic as SnapshotTopic | undefined),
    [snapTopic, fullTopic],
  );
  const turns: TurnView[] = useMemo(() => (isPlaceholderData ? [] : (data?.turns ?? [])), [data, isPlaceholderData]);
  const outbox: OutboxView[] = data?.outbox ?? [];
  const ownOutbox: OutboxView[] = useMemo(() => filterOwnOutbox(outbox, topicKey), [outbox, topicKey]);
  const maxSeq: number = turns.length ? turns[turns.length - 1].seq : 0;
  // 失败的发言（本页记着的和发件箱里被拒的）：历史里有残留行的在原位画成未发送，删掉的整行藏起来（cv/failedSay.ts）
  const failedLocal: readonly Pending[] = useFailedSays();
  const failIdx: ReadonlyMap<string, FailedSay> = useMemo(() => failedSayIndex(outbox, failedLocal), [outbox, failedLocal]);
  const failedTurns: ReadonlyMap<string, FailedSay> = useMemo(() => failedTurnsOf(turns, failIdx), [turns, failIdx]);
  const roomKind: ConversationRoomKind = !room ? 'topic' : room.lead ? 'lead' : 'butler';
  // 三类房间统一只认本会话主角自己的真实轮次和排队：在拉的自身轮次就绪时以它为准，负责人、纯管家没在拉时用房间里自己的轮次和快照里的排队，全部动态页无单一主角运行态
  const roomFetched: boolean = !!rq.data && (rq.isFetchedAfterMount || isRoomFetched(roomSpec ?? null));
  const { ownTurnsReady, ownTurns, queuedJobs, queuedTotal } = useMemo(
    () => selectOwnRuntime({ kind: roomKind, activity: isActivityRoom, own: { data: ownData, ready: ownReady }, turns, roomTurns, roomFetched, topicKey, topic }),
    [roomKind, isActivityRoom, ownData, ownReady, turns, roomTurns, roomFetched, topicKey, topic],
  );
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const topicView = topic ? selectTopicView(topic, { qKeys, live: snapLive }) : null;
  const { running, ownHasRunningTurn, queuedNow, stoppable, readonlyStoppable, liveJobId, stopIdleTitle } = useMemo(
    () => (isActivityRoom
      ? { running: false, ownHasRunningTurn: false, queuedNow: false, stoppable: false, readonlyStoppable: false, liveJobId: '', stopIdleTitle: '停止当前任务' }
      : resolveRoomRuntimeState({
          kind: roomKind,
          topicKey,
          ownTurnsReady,
          ownTurns,
          roomTurns: room ? roomTurns : undefined,
          topic,
          qKeys,
          snapLive,
          readonly: Boolean(readonly),
          allowReadonlyStop: Boolean(topic?.outside && topicAllows(topic, 'stop')),
          canStop: topicAllows(topic, 'stop'),
        })),
    [isActivityRoom, roomKind, topicKey, ownTurnsReady, ownTurns, room, roomTurns, topic, qKeys, snapLive, readonly],
  );
  const snapAsk: QuestionView | null = mode === 'topic' && !butler ? (snapOpen[0] ?? null) : null;
  // 飞书上答完了、快照先到而轮次接口那份还没跟上：不把旧题挂出来让人再选一次（topicSlot.answeredElsewhere）
  const turnsStale: boolean = answeredElsewhere(data?.question, {
    snapLive,
    fetching: tq.isFetching,
    snapTopicVer: snapTopic?.ver,
    turnsTopicVer: ownData?.topic?.ver,
    snapOpen,
    answering: answeringTokens,
  });
  const question: QuestionView | null = pickQuestion({ hold, turnsReady: !!data && !isPlaceholderData, turnsStale, fromTurns: data?.question, fromSnap: snapAsk });
  const loaded: boolean = !isPlaceholderData;
  const dataReady: boolean = !isPlaceholderData && (room ? rq.data !== undefined : ownData !== undefined);
  const hasExplicitTarget: boolean = useMemo(() => {
    const params = new URLSearchParams(location.search);
    return params.has('seq') || params.has('turn') || params.has('collab');
  }, [location.search]);
  const input = useRef<ComposerHandle>(null);
  const [councilOpen, setCouncilOpen] = useState<boolean>(false);
  const settingsData = useSettings().data?.data;
  const canCouncil: boolean = !room && !readonly && Boolean(settingsData?.ops?.includes('council')) && Boolean(topic && topic.kind === 'topic');
  const councilModels: SortedCouncilModel[] = useMemo(
    () => (settingsData?.launch?.models ?? []).map((item) => ({ item, family: familyOfModel(item) })),
    [settingsData?.launch?.models],
  );
  const councilCfg = settingsData && typeof settingsData.config === 'object' && settingsData.config && 'council' in settingsData.config
    ? settingsData.config.council
    : undefined;
  const topicCouncils = topic?.councils ?? [];
  const form = useQuestionForm(topicKey, butler || isActivityRoom ? null : question, roomAsk ? roomAsk.ops : outbox);
  // 纯管家页解绑历史枷锁，与负责人/普通话题一致展示独立排队气泡；仅全部动态多路聚合页不展示单会话排队
  const showQueuedBubbles: boolean = !isActivityRoom;

  const homeReadCtx: U.HomeReadContext = useMemo(
    () => ({ butlerKey, projects: snap?.projects, topics: snap?.topics }),
    [butlerKey, snap?.projects, snap?.topics],
  );
  const markAllReadFloorAt: number | undefined = useMemo(
    () => (isActivityRoom ? U.maxSnapRoomAt(snap, unfilteredRoomLatest?.at ?? 0) : undefined),
    [isActivityRoom, snap, unfilteredRoomLatest?.at],
  );
  const suspendAutoRead: boolean = Boolean(isActivityRoom && (room?.unreadOnly || room?.memberKey));
  const { box, restored, askSeen, liveCardSeen, hall, anchor, paneActive, fs, scrollCause, quietFor, steady, syncLatest, unread, lineKey, stage, onScroll: scrolled, onWheel, onTouchStart, onTouchMove, onTouchEnd, onKeyDown, onPointerDown, toUnread, toLatest, markAllRead } = useFeedScroll({
    topicKey, mode, desktop, hold, loaded, dataReady, hasExplicitTarget, turns, question, running, queuedCount: showQueuedBubbles ? queuedJobs.length : 0, room, butler, roomTurns, rq, errorNoData: isError && !data, onUserScroll, roomReadKey, serverReadMark, homeReads: snap?.room_reads ?? null, homeReadCtx, suspendAutoRead, latestMarkOverride: isActivityRoom ? unfilteredRoomLatest : undefined, markAllReadFloorAt,
  });
  useEffect(() => {
    if (!room?.onMarkAllReadRef) return undefined;
    room.onMarkAllReadRef.current = markAllRead;
    return () => {
      if (room.onMarkAllReadRef) room.onMarkAllReadRef.current = null;
    };
  }, [room?.onMarkAllReadRef, markAllRead]);
  useEffect(() => {
    if (room?.onUnreadCount) room.onUnreadCount(unread.n);
  }, [room?.onUnreadCount, unread.n]);
  const pageVisible: boolean = usePageVisible();
  const paneFocused: boolean = usePaneFocused();
  const paneFocusedRef = useRef<boolean>(paneFocused);
  paneFocusedRef.current = paneFocused;
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const paneRoot = usePaneRootRef();
  const seenSig: string = topic ? seenToken(topic) : '';
  const topicUnread: boolean = Boolean(topicView?.unreadResult);
  useEffect(() => {
    if (butler || !paneActive || !pageVisible || !topicUnread || !paneFocused || !topic || topic.kind !== 'topic' || !topicAllows(topic, 'seen')) return;
    if (!markSeenSent(topicKey, seenSig)) return;
    sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: topicKey, payload: {} });
  }, [butler, paneActive, paneFocused, pageVisible, topicUnread, topic, seenSig, topicKey, qc]);

  // 分组：你说的几句 + 回答（cv/collab.ts groupTurns）
  const rows: TurnView[] = useMemo(() => {
    const kept: TurnView[] = [...failedTurns.values()].some((f: FailedSay) => f.dismissed)
      ? turns.filter((t: TurnView) => !failedTurns.get(t.key)?.dismissed)
      : turns;
    return room ? kept : topicRows(kept, collabs, topicKey);
  }, [room, turns, failedTurns, collabs, topicKey]);
  const prevGroups = useRef<Group[] | null>(null);
  const groups: Group[] = useMemo(() => {
    const st: Group[] = stableList(prevGroups.current, groupTurns(rows), groupKey, 2);
    prevGroups.current = st;
    return st;
  }, [rows]);
  const replyMap: Map<string, ReplyRef> = useMemo(
    () => replyRefs(groups, room ? (t: TurnView) => t.topic_key ?? '' : () => topicKey),
    [groups, room, topicKey],
  );
  const older: boolean = room ? hasOlder(rq.data) : hasOlder(ownData);
  const { shown, canEarlier, olderSeen, retryOlder, fetchingOlder, olderError, autoCapped, setJump, focusCollab, pendingTarget, onFeedScroll } = useFeedWindow({
    topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, roomSpec, older, qc, box, fs, scrollCause, quietFor, restored, hold, loaded, paneActive, turns, location, syncLatest, setHl,
  });
  // 条目三层收拢与动态组自动合并：对话块 / 动作行 / 动态组
  // 动态组沿用上一次的 key（feedRows.keepClusterKeys）：窗口起点后挪、并组边界前后挪时整组不重挂、不折起
  const prevFeedRows = useRef<FeedRow[] | null>(null);
  const feedRows: FeedRow[] = useMemo(() => {
    const kept: FeedRow[] = keepClusterKeys(prevFeedRows.current, buildFeedRows(shown, { mode, room, topicKey, butlerKey, snap, collabs: collabMap, replyMap }));
    prevFeedRows.current = kept;
    return kept;
  }, [shown, mode, room, topicKey, butlerKey, snap, collabMap, replyMap]);
  const topicWakePaired = useMemo(
    () => (mode === 'topic'
      ? pairTopicWakeTriggers(feedRows, {
          isHighlighted: (r: ActRowItem) => rowMatchesTarget(r, hl, focusCollab),
          unreadLineKey: lineKey,
        })
      : null),
    [mode, feedRows, hl, focusCollab, lineKey],
  );
  // 你点开、收起的动态组、单条动态、执行过程、产物明细按页记住（cv/foldMemory.ts）：重挂、进二级页再回来都照旧
  const foldPage: string = `${isActivityRoom ? 'activity' : roomKind}:${topicKey}`;
  const fold: FoldScope = useMemo(() => foldScope(foldPage), [foldPage]);
  const lastOwnerKey: string | null = useMemo(() => {
    for (let i = feedRows.length - 1; i >= 0; i -= 1) {
      const r: FeedRow = feedRows[i];
      if (r.kind === 'dialog' && r.group.owner.length > 0) {
        return r.group.owner[r.group.owner.length - 1].key;
      }
    }
    return null;
  }, [feedRows]);
  const marks: Mark[] = useMemo(() => (desktop && loaded ? chatMarks(groups) : []), [desktop, loaded, groups]);

  const lastAgentSeq: number | null = [...groups].reverse().find((g: Group) => g.agent && g.agent.role !== 'event')?.agent?.seq ?? null;
  const topicWho: string = harnessTitle(topic) || 'Covey';
  const topicIsButler: boolean = topic?.kind === 'butler';
  const topicIsLead: boolean = isLeadTopic(topic);
  const topicNumber: number | null = topic?.number ?? null;
  const topicLeadAvatar: string | undefined = topicIsLead
    ? snap?.projects.find((p: SnapshotProject) => p.key === topic?.project_key)?.avatar
    : undefined;
  const topicFace = useMemo<{ kind: 'butler' | 'lead' | 'topic'; avatar?: string; number?: number | null }>(
    () => (topicIsButler
      ? { kind: 'butler' }
      : topicIsLead
        ? { kind: 'lead', avatar: topicLeadAvatar }
        : { kind: 'topic', number: topicNumber }),
    [topicIsButler, topicIsLead, topicLeadAvatar, topicNumber],
  );

  // 有题在等时由上方问题卡内直接作答，底栏退让成轻条（点“先聊别的”才恢复底栏按独立消息发）
  const asking = question && isOpenQuestion(question) ? question : null;
  const answering: boolean = !readonly && !butler && !!asking && asking.questions.length > 0 && !form.locked;
  const [chatAsideToken, setChatAsideToken] = useState<string>('');
  const [questionFolded, setQuestionFolded] = useState<boolean>(false);
  const askingToken: string = asking?.token ?? '';
  useEffect(() => {
    setQuestionFolded(false);
  }, [askingToken]);
  const chatAside: boolean = Boolean(askingToken && chatAsideToken === askingToken);
  const showQuestionYield: boolean = answering && !chatAside && !questionFolded;
  const yieldStateRef = useRef<{ active: boolean; token: string }>({ active: showQuestionYield, token: askingToken });
  yieldStateRef.current = { active: showQuestionYield, token: askingToken };
  const openComposerAndRun = useCallback((task: () => void): void => {
    if (yieldStateRef.current.active && yieldStateRef.current.token) {
      pendingComposerTaskRef.current = task;
      setChatAsideToken(yieldStateRef.current.token);
      return;
    }
    task();
  }, []);
  const canAttachQuestion: boolean = questionAttachmentsSupported(webContract) && !readonly;
  const waiting: boolean = !!asking || Boolean(topicView?.waiting);
  const { stop: rawStop, stopping, stopLabel, stopTitle } = useConvStop({ topicKey, room, turns: ownTurns, running: stoppable || readonlyStoppable, outbox: ownOutbox, topic, targetJobId: liveJobId });
  // 正在停掉当前轮时立即剥离旧 target_job_id，防止随后发出的补充撞上已结束任务报红字；纯管家页同样支持精确补充
  const steerTargetJobId: string = !isActivityRoom && !answering && !stopping && !(waiting && !isLeadTopic(topic)) && !steerQueues(topic, running)
    ? liveJobId
    : '';
  const { route, onText, putQuote, quoteOf, sel, setSel, replyCollab, onMouseUp, askSelection, canQueue: routeCanQueue, isMentionOpen, activityTargetLabel } = useConvRoute({
    room, topicKey, mode, butler, topic, answering: showQuestionYield, onRequestComposer: openComposerAndRun, snap, butlerKey, collabs, collabMap, maxSeq, input, roomTurns, targetJobId: steerTargetJobId, paneActive, fold,
  });
  const routeOpsRef = useRef({ askSelection, quoteOf, putQuote, replyCollab, onText });
  routeOpsRef.current = { askSelection, quoteOf, putQuote, replyCollab, onText };
  useEffect(() => {
    if (showQuestionYield || readonly) return;
    const task = pendingComposerTaskRef.current;
    if (!task) return;
    pendingComposerTaskRef.current = null;
    task();
  }, [showQuestionYield, readonly]);
  const onScroll = (): void => {
    if (!box.current) return;
    if (sel) setSel(null);
    scrolled();
    onFeedScroll();
  };
  useEffect(() => {
    if (!sel) return undefined;
    let selBarPressed = false;
    let pressTimer: number | null = null;
    const clearPressTimer = (): void => {
      if (pressTimer !== null) {
        window.clearTimeout(pressTimer);
        pressTimer = null;
      }
    };
    const onBarPointerDown = (e: PointerEvent): void => {
      const target = e.target as Element | null;
      if (!target?.closest?.('[data-testid="selection-toolbar"]')) return;
      selBarPressed = true;
      clearPressTimer();
      pressTimer = window.setTimeout(() => {
        selBarPressed = false;
        pressTimer = null;
      }, 400);
    };
    const onBarPointerRelease = (): void => {
      if (!selBarPressed) return;
      clearPressTimer();
      pressTimer = window.setTimeout(() => {
        selBarPressed = false;
        pressTimer = null;
      }, 0);
    };
    const hideSel = (): void => setSel(null);
    const onSelChange = (): void => {
      // 移动端轻点划词条按钮期间暂缓卸载，避免 iOS 先清选区抢在 click 前销毁按钮
      if (selBarPressed) return;
      const s: Selection | null = window.getSelection();
      if (!s || s.isCollapsed || !s.rangeCount) {
        setSel(null);
        return;
      }
      const root: HTMLDivElement | null = box.current;
      if (root && !root.contains(s.getRangeAt(0).commonAncestorContainer)) {
        setSel(null);
      }
    };
    const onEsc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setSel(null);
    };
    window.addEventListener('resize', hideSel);
    window.addEventListener('blur', hideSel);
    document.addEventListener('pointerdown', onBarPointerDown, true);
    document.addEventListener('pointerup', onBarPointerRelease, true);
    document.addEventListener('pointercancel', onBarPointerRelease, true);
    document.addEventListener('selectionchange', onSelChange);
    document.addEventListener('keydown', onEsc);
    return () => {
      clearPressTimer();
      window.removeEventListener('resize', hideSel);
      window.removeEventListener('blur', hideSel);
      document.removeEventListener('pointerdown', onBarPointerDown, true);
      document.removeEventListener('pointerup', onBarPointerRelease, true);
      document.removeEventListener('pointercancel', onBarPointerRelease, true);
      document.removeEventListener('selectionchange', onSelChange);
      document.removeEventListener('keydown', onEsc);
    };
  }, [sel, setSel]);
  const turnTopic = (key: string): SnapshotTopic | undefined => topicMap.get(key);
  /** 失败的这句往哪儿修：发给谁就修谁的配置（管家去设置 → 模型，负责人和话题就地换配置） */
  const failFixOf = (p: Pending, reason: string): FailFix | null => {
    const target: string = (p.targetTopicKey || topicKey).trim();
    return failFix(reason, target, { butlerKey, topic: turnTopic(target) ?? (target === topicKey ? topic : undefined) });
  };
  // 历史残留行原位那块“未发送”：动作在点下去时再取最新的（是否在跑、能否排队都会变），元素只随失败本身变
  const failActRef = useRef<{ resend: (p: Pending) => void; restore: (p: Pending) => void; fix: (f: FailFix) => void }>({
    resend: () => undefined,
    restore: () => undefined,
    fix: () => undefined,
  });
  const ownerFailEls: ReadonlyMap<string, React.ReactNode> = useMemo(() => {
    if (!failedTurns.size) return NO_FAIL_ELS;
    const out = new Map<string, React.ReactNode>();
    for (const [key, f] of failedTurns) {
      if (f.dismissed) continue;
      const fix: FailFix | null = failFixOf(f.pending, f.reason);
      const p: Pending = f.pending;
      const hasBody: boolean = Boolean(restorePendingDraftText(p).trim() || p.files?.length || p.reuseImages?.length);
      out.set(key, (
        <SayFail
          reason={f.reason}
          fix={fix}
          onFix={fix ? () => failActRef.current.fix(fix) : undefined}
          onResend={readonly || !hasBody ? undefined : () => failActRef.current.resend(p)}
          onRestore={readonly || !hasBody ? undefined : () => failActRef.current.restore(p)}
          onDelete={() => dismissFailedSay(topicKey, f.pending)}
        />
      ));
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [failedTurns, readonly, topicKey, butlerKey, snap?.topics, topic]);
  const roomLast: Map<string, string> = useMemo(() => {
    const m = new Map<string, string>();
    if (room) for (const t of roomTurns) if (t.role !== 'owner' && t.role !== 'event' && !t.synth && t.topic_key) m.set(t.topic_key, t.key);
    return m;
  }, [room, roomTurns]);
  const busyTopic = (key: string): boolean => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (!t) return false;
    const tv = selectTopicView(t, { qKeys });
    return tv.doing || tv.stuck || tv.waiting;
  };

  const now: number = useTick(60000);
  const stop = async (): Promise<OpResult | null> => {
    const targetJob: string = liveJobId;
    const originTopic: string = topicKey;
    const res: OpResult | null = await rawStop();
    if (res?.phase === 'done' && targetJob && mountedRef.current && topicKeyRef.current === originTopic) {
      lastStoppedJobIdRef.current = targetJob;
    }
    return res;
  };
  const isRecallBlocked = (eventTarget?: EventTarget | null): boolean => {
    if (isMentionOpen() || queueEditing || Boolean(shareKey) || Boolean(forwardKey) || Boolean(sel)) return true;
    return isRecallDomBlocked(paneRoot.current, eventTarget);
  };
  /** 把原文放回输入框；返回失败气泡收掉了没有（附件放不回去时留着气泡） */
  const fillRecallToComposer = (draft: RecallDraft, opts: { warnFiles?: boolean } = {}): boolean => {
    if (readonly) return false;
    const cur: string = getDraft(topicKey);
    const merged: string = mergeRecallIntoDraft(cur, draft.text);
    if (merged !== cur) {
      if (input.current) input.current.setValue(merged);
      else setDraft(topicKey, merged);
      onText(merged);
    }
    const localSrcById: Record<string, string> = buildLocalImageSrcById(draft.ownerImageMaps, getLocalImages);
    let keepFailedBubble = false;
    if (draft.files?.length || draft.reuseImages?.length) {
      const restoreRes = restoreDraftAttachments(topicKey, {
        files: draft.files,
        reuseImages: draft.reuseImages,
        localSrcById,
      });
      const feedback = planRestoreAttachmentsFeedback(restoreRes, {
        maxFiles: UPLOAD_MAX_FILES,
        source: draft.source,
      });
      keepFailedBubble = feedback.keepFailedBubble;
      if (feedback.limitNotice) {
        toast.warning(feedback.limitNotice);
      }
    }
    if (draft.source === 'failed' && draft.pendingId && !keepFailedBubble) {
      removePending(topicKey, [draft.pendingId]);
    }
    if (opts.warnFiles && draft.hadFiles) {
      toast.message(
        draft.text || draft.reuseImages?.length
          ? '已放回原消息；原文件附件需重新添加'
          : '原消息含文件附件，需重新添加',
      );
    }
    openComposerAndRun(() => {
      if (merged !== cur) routeOpsRef.current.onText(merged);
      window.requestAnimationFrame(() => input.current?.focus());
    });
    return !keepFailedBubble;
  };
  const stopAndRecall = (): void => {
    if (readonly || isActivityRoom || answering || !running || stopping) return;
    const originTopic: string = topicKey;
    const recalled: RecallDraft | null = extractRecallFromRound(ownTurns, topicKey, liveJobId, getPending(topicKey));
    void stop().then((res: OpResult | null) => {
      if (!res || !mountedRef.current || topicKeyRef.current !== originTopic) return;
      const decision = decideStopAndRecallOutcome(res.phase, recalled);
      if (decision.shouldRestore && recalled) {
        fillRecallToComposer(recalled);
      }
      if (decision.notice) {
        toast.message(decision.notice);
      }
    });
  };
  const recallRef = useRef<{ isBlocked: (t?: EventTarget | null) => boolean; stopAndRecall: () => void }>({
    isBlocked: isRecallBlocked,
    stopAndRecall,
  });
  recallRef.current = { isBlocked: isRecallBlocked, stopAndRecall };
  useEffect(() => {
    if (desktop && paneFocused && paneActive && running && !stopping && !readonly && !isActivityRoom && !answering) return undefined;
    escLastRef.current = 0;
    setEscArmed(false);
    if (escTimerRef.current) {
      window.clearTimeout(escTimerRef.current);
      escTimerRef.current = 0;
    }
    return undefined;
  }, [desktop, paneFocused, paneActive, running, stopping, readonly, isActivityRoom, answering]);
  useEffect(() => {
    const canDoubleEsc: boolean = desktop && paneFocused && paneActive && running && !stopping && !readonly && !isActivityRoom && !answering;
    if (!canDoubleEsc) return undefined;
    const onWinKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.repeat || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.defaultPrevented) return;
      if (e.isComposing || e.keyCode === 229) return;
      const blocked: boolean = recallRef.current.isBlocked(e.target);
      const res = advanceDoubleEsc(escLastRef.current, Date.now(), { paneFocused, active: true, blocked });
      escLastRef.current = res.nextLastAt;
      if (res.action === 'ignore') {
        setEscArmed(false);
        return;
      }
      if (res.action === 'arm') {
        setEscArmed(true);
        if (escTimerRef.current) window.clearTimeout(escTimerRef.current);
        escTimerRef.current = window.setTimeout(() => {
          escTimerRef.current = 0;
          if (Date.now() - escLastRef.current >= ESC_DOUBLE_WINDOW_MS) {
            escLastRef.current = 0;
            setEscArmed(false);
          }
        }, ESC_DOUBLE_WINDOW_MS + 40);
        return;
      }
      e.preventDefault();
      if (escTimerRef.current) {
        window.clearTimeout(escTimerRef.current);
        escTimerRef.current = 0;
      }
      setEscArmed(false);
      recallRef.current.stopAndRecall();
    };
    window.addEventListener('keydown', onWinKeyDown);
    return () => {
      window.removeEventListener('keydown', onWinKeyDown);
    };
  }, [desktop, paneFocused, paneActive, running, stopping, readonly, isActivityRoom, answering]);
  const leadBusy: boolean = running || queuedNow;
  const ownConfig: React.ReactNode = mode === 'topic' && !butler && (topic?.kind === 'topic' || isLeadTopic(topic))
    ? <ConfigBar topic={topic} workspace={data?.topic?.workspace ?? ''} busy={running || queuedNow} onStop={stoppable ? stop : undefined} stopping={stopping} stopLabel={stopLabel} />
    : room?.lead && !butler && isLeadTopic(topic)
      ? <ConfigBar topic={topic} workspace={ownData?.topic?.workspace ?? ''} busy={leadBusy} onStop={stoppable ? stop : undefined} stopping={stopping} stopLabel={stopLabel} />
      : undefined;
  const nav = usePaneNavigate();
  const leadSwitch = (key: string): (() => void) | undefined => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (room?.lead || !isLeadTopic(t) || !t?.project_key) return undefined;
    const to: string = `/projects/${encodeURIComponent(t.project_key)}/chat?switch=1`;
    return () => { void nav(to); };
  };

  const shareData = useMemo(() => {
    if (!shareKey && !forwardKey) return null;
    const allRounds: ShareRound[] = [];
    for (const g of groups) {
      const rt = g.agent as RoomTurn | null;
      if (rt?.synth || g.agent?.role === 'event') continue;
      if (!g.owner.length && !g.agent) continue;
      const sp: Speaker | null = mode !== 'topic' && room && rt ? speaker(rt, snap, butlerKey) : null;
      const roundWho: string = mode === 'topic' ? topicWho : sp ? sp.name : (who || 'Covey');
      const key: string = g.agent?.key ?? g.owner[0]?.key ?? '';
      const seq: number = g.agent?.seq ?? g.owner[0]?.seq ?? 0;
      // 分享里回答头写短名：负责人、管家，话题保留彩色 T 号徽标；单话题页复用 topicFace 但标记不在左栏选轮次列表重复显示
      const shareSpeaker: ShareSpeaker | undefined = mode === 'topic'
        ? topic?.kind === 'butler'
          ? { kind: 'butler', name: '管家', avatar: 'butler', sameInPicker: true }
          : isLeadTopic(topic)
            ? { kind: 'lead', name: '负责人', ...(topicFace.avatar ? { avatar: topicFace.avatar } : {}), sameInPicker: true }
            : topicFace.number
              ? { kind: 'topic', name: topicWho, number: topicFace.number, sameInPicker: true }
              : undefined
        : !sp
          ? undefined
          : isOrdinaryTopic(sp)
            ? { kind: 'topic', name: sp.title || sp.name, number: sp.number ?? null }
            : isLeadTopic(sp)
              ? { kind: 'lead', name: '负责人', ...(sp.avatar ? { avatar: sp.avatar } : {}) }
              : { kind: 'butler', name: '管家', avatar: 'butler' };
      if (key) allRounds.push({ key, seq, who: roundWho, owner: g.owner, agent: g.agent, ...(shareSpeaker ? { speaker: shareSpeaker } : {}) });
    }
    const findRound = (k: string | null): ShareRound | null =>
      k ? (allRounds.find((r) => r.key === k || r.agent?.key === k || r.owner.some((o) => o.key === k)) ?? null) : null;
    const leadProj = room?.lead ? snap?.projects.find((p: SnapshotProject) => p.key === room.lead?.project) : undefined;
    const title: string = mode === 'topic'
      ? (topic?.title || (topic?.number ? `T${topic.number}` : ''))
      : leadProj
        ? leadProj.title
        : isActivityRoom
          ? '全部动态'
          : '管家';
    const subtitle: string = mode === 'topic'
      ? [topic?.number ? `T${topic.number}` : '', topicWho].filter(Boolean).join(' · ')
      : leadProj
        ? '专项负责人对话'
        : isActivityRoom
          ? 'Covey 全部动态'
          : '管家对话';
    return {
      allRounds,
      title,
      subtitle,
      shareRound: findRound(shareKey),
      forwardRound: findRound(forwardKey),
    };
  }, [shareKey, forwardKey, groups, mode, topicWho, topicFace, room, snap, butlerKey, who, topic]);

  const askEl = useRef<HTMLDivElement>(null);
  const askMounted: boolean = !!question && (hold || (!!data && !isPlaceholderData));
  const [leadAskVisible, setLeadAskVisible] = useState<boolean>(true);
  const leadAskKey: string = room?.lead && asking ? `${topicKey}:${asking.token}` : '';
  useEffect(() => {
    setLeadAskVisible(true);
  }, [leadAskKey]);
  useEffect(() => {
    if (!room?.lead || !askMounted || hold || !paneActive) {
      setLeadAskVisible(true);
      return undefined;
    }
    const root: HTMLDivElement | null = box.current;
    const target: HTMLDivElement | null = askEl.current;
    if (!root || !target || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver(
      (entries: IntersectionObserverEntry[]) => {
        const entry: IntersectionObserverEntry | undefined = entries[entries.length - 1];
        if (!entry || root.clientHeight <= 0 || root.closest('.kp-off')) return;
        setLeadAskVisible(entry.isIntersecting);
      },
      { root, threshold: 0 },
    );
    io.observe(target);
    return () => io.disconnect();
  }, [room?.lead, askMounted, hold, paneActive, leadAskKey]);

  const prevInviteRef = useRef<number>(inviteSignal);
  useEffect(() => {
    if (inviteSignal <= prevInviteRef.current || readonly) return;
    prevInviteRef.current = inviteSignal;
    openComposerAndRun(() => {
      const curText: string = getDraft(topicKey);
      input.current?.insert(curText && !/\s$/u.test(curText) ? ' @' : '@');
    });
  }, [inviteSignal, readonly, topicKey, openComposerAndRun]);

  const prevAppendIdRef = useRef<number>(0);
  useEffect(() => {
    if (!composerAppendSignal || composerAppendSignal.id <= prevAppendIdRef.current || readonly) return;
    if (composerAppendSignal.topicKey && composerAppendSignal.topicKey !== topicKey) return;
    prevAppendIdRef.current = composerAppendSignal.id;
    const appendText: string = composerAppendSignal.text;
    openComposerAndRun(() => {
      const curText: string = getDraft(topicKey);
      const merged: string = appendToDraftMarkdown(curText, appendText);
      if (input.current) input.current.setValue(merged);
      else setDraft(topicKey, merged);
      routeOpsRef.current.onText(merged);
      window.requestAnimationFrame(() => input.current?.focus());
    });
  }, [composerAppendSignal, readonly, topicKey, openComposerAndRun]);

  const noteExcerptCtxValue = useMemo(
    () => (onNoteExcerpt ? { onExcerpt: onNoteExcerpt } : null),
    [onNoteExcerpt],
  );

  const [questionExpandSignal, setQuestionExpandSignal] = useState<number>(0);
  const stableQuote = useCallback((t: RoomTurn): void => actRef.current.quoteOf(t), []);
  const stablePutQuote = useCallback((q: QuoteRef): void => actRef.current.putQuote(q), []);
  const stableReplyCollab = useCallback((t: RoomTurn, c: CollabView | undefined): void => actRef.current.replyCollab(t, c), []);
  const stableScrollToQuestion = useCallback((): void => {
    toQuestion(paneRoot.current);
  }, [paneRoot]);
  const stableAnswerHere = useCallback((): void => {
    setChatAsideToken('');
    setQuestionExpandSignal((n: number) => n + 1);
  }, []);
  const stableQuestionSubmitted = useCallback((): void => {
    setChatAsideToken('');
  }, []);
  const locationKeyRef = useRef<string>(location.key);
  locationKeyRef.current = location.key;
  const stableJump = useCallback((seq: number, tk?: string): void => {
    setJump((j) => ({ seq, topicKey: tk, id: (j?.id ?? 0) + 1, at: locationKeyRef.current }));
  }, [setJump]);
  const questionSourceTopic = useMemo(() => {
    const srcKey: string = asking?.source_topic_key && asking.source_topic_key !== topicKey ? asking.source_topic_key : '';
    if (!srcKey) return null;
    const t: SnapshotTopic | undefined = topicMap.get(srcKey);
    return {
      key: srcKey,
      number: t?.number && t.number > 0 ? t.number : null,
      title: t?.title ?? '',
      canOpen: Boolean(t),
    };
  }, [asking?.source_topic_key, topicKey, topicMap]);
  const questionSourceTurn = useMemo(() => {
    if (!asking) return null;
    for (let i = feedRows.length - 1; i >= 0; i -= 1) {
      const r: FeedRow = feedRows[i];
      if (r.kind === 'dialog' && r.questionContextFor?.includes(asking.token) && r.group.agent) {
        return r.group.agent as RoomTurn;
      }
    }
    return null;
  }, [asking, feedRows]);
  const stableJumpToQuestionSource = useMemo(
    () => (questionSourceTurn ? () => stableJump(questionSourceTurn.seq, questionSourceTurn.topic_key) : null),
    [questionSourceTurn, stableJump],
  );
  const prevRecentOpsRef = useRef<OutboxView[]>([]);
  const recentOps: OutboxView[] = useMemo(() => {
    const next: OutboxView[] = ownOutbox
      .filter((o: OutboxView) => o.kind !== 'say' && o.kind !== 'seen' && o.kind !== 'settings' && o.kind !== 'steps_fetch' && o.kind !== 'share_doc' && o.kind !== 'queue_edit' && o.kind !== 'note_op' && o.kind !== 'artifact_fetch' && o.kind !== 'browser_op')
      .filter((o: OutboxView) => !(o.kind === 'answer' && o.payload?.aside !== true && o.payload?.restore !== true && o.payload?.hold_auto !== true && o.payload?.stop_auto !== true && o.payload?.override_auto !== true))
      .filter((o: OutboxView) => (isOutboxDone(o) ? (ageMs(o.created_at) ?? 0) < 60000 : isOutboxFailed(o) ? (ageMs(o.created_at) ?? 0) < 30 * 60000 : true))
      .slice(0, 3);
    const prev: OutboxView[] = prevRecentOpsRef.current;
    if (
      prev.length === next.length
      && prev.every((o: OutboxView, i: number) => o.op_id === next[i].op_id && o.state === next[i].state && o.message === next[i].message)
    ) {
      return prev;
    }
    prevRecentOpsRef.current = next;
    return next;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ownOutbox, now]);

  if (isError && !data) {
    return (
      <div className="conv conv-err">
        <div>
          <p className="conv-err-t">这个话题的对话没读到：{loadErrorText(error)}。</p>
          <p className="conv-err-sub">话题本身照常在 Covey 里，点“重试”再读一次。</p>
          <button type="button" className="btn" onClick={() => refetch()}>重试</button>
        </div>
      </div>
    );
  }
  const queued: { placeholder: string; hint: string } | null = !waiting && steerQueues(topic, running) ? queuedWords(topicWho, desktop) : null;
  const asideQueueChat: boolean = Boolean(
    answering && !isLeadTopic(topic) && (webContract ?? 0) >= 72 && !isActivityRoom && routeCanQueue,
  );
  const canQueueSend: boolean = (
    ((webContract ?? 0) >= 72 || queuedJobs.length > 0) && !readonly && !answering && !(waiting && !isLeadTopic(topic))
    && !isActivityRoom && routeCanQueue
  ) || asideQueueChat;
  const autoQueue: boolean = (
    !readonly && !answering && !(waiting && !isLeadTopic(topic))
    && !isActivityRoom && routeCanQueue && steerQueues(topic, running)
  ) || asideQueueChat;
  const canQueueDelivery: boolean = canQueueSend && (running || stopping || queuedNow || queuedJobs.length > 0);
  const effectiveQueueDelivery: boolean = canQueueDelivery || asideQueueChat;
  const canQueueAction: boolean = canQueueSend && running && !stopping && !autoQueue;
  const steerOnSend: boolean = !readonly && !isActivityRoom && running && !stopping && !autoQueue && !answering && !(waiting && !isLeadTopic(topic)) && routeCanQueue;
  const queueBubbleOn: boolean = showQueuedBubbles && (effectiveQueueDelivery || autoQueue || queuedNow || queuedJobs.length > 0);
  const canEditQueue: boolean = !readonly && topicAllows(topic, 'say') && canDo(webOps, 'queue_edit');
  const canStopAndRecall: boolean = running && !stopping && !readonly && !isActivityRoom && !answering
    && Boolean(extractRecallFromRound(ownTurns, topicKey, liveJobId, getPending(topicKey)));
  const copyQueuedToComposer = (text: string): void => {
    openComposerAndRun(() => {
      if (input.current) input.current.setValue(text);
      else setDraft(topicKey, text);
      routeOpsRef.current.onText(text);
      window.requestAnimationFrame(() => input.current?.focus());
    });
  };
  const restorePendingToComposer = (p: Pending): boolean => {
    if (p.kind === 'answer' && asking && p.answerToken === asking.token) {
      const recalledText: string = restorePendingDraftText(p);
      if (recalledText) form.restoreDraft(recalledText);
      let keepFailedBubble = false;
      if (canAttachQuestion && (p.files?.length || p.reuseImages?.length)) {
        const restoreRes = restoreDraftAttachments(questionAttKey(topicKey, asking.token), {
          files: p.files,
          reuseImages: p.reuseImages,
        });
        const feedback = planRestoreAttachmentsFeedback(restoreRes, {
          maxFiles: UPLOAD_MAX_FILES,
          source: 'failed',
        });
        keepFailedBubble = feedback.keepFailedBubble;
        if (feedback.limitNotice) toast.warning(feedback.limitNotice);
      }
      if (!keepFailedBubble) removePending(topicKey, [p.id]);
      setChatAsideToken('');
      setQuestionExpandSignal((n: number) => n + 1);
      return !keepFailedBubble;
    }
    return fillRecallToComposer({
      source: 'failed',
      text: restorePendingDraftText(p),
      ...(p.files?.length ? { files: p.files } : {}),
      ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
      pendingId: p.id,
    });
  };
  const canRetryAnswer = (p: Pending): boolean =>
    p.kind === 'answer' && !!p.answerPayload && !!question && question.token === p.answerToken && isOpenQuestion(question);
  const resendPlanOf = (p: Pending) => buildResendPlan(
    p.kind === 'answer' ? { ...p, text: restorePendingDraftText(p) } : p,
    {
      viewTopicKey: topicKey,
      inRoom: !!room,
      roomLead: !!(room?.lead || isPureButlerRoom),
      running,
      stopping,
      queuedNow,
      queuedJobsCount: queuedJobs.length,
      canQueueSend,
    },
  );
  const canResendPending = (p: Pending): boolean => canRetryAnswer(p) || Boolean(resendPlanOf(p));
  const canRestorePending = (p: Pending): boolean =>
    p.kind !== 'answer' || restorePendingDraftText(p).length > 0 || Boolean(p.files?.length || p.reuseImages?.length);
  const resendLabelFor = (p: Pending): string =>
    canRetryAnswer(p) ? '重新提交' : (resendPlanOf(p)?.mode === 'steer' ? '作为补充再发' : '按新一轮发送');
  /** 重发失败的这句；网络报错未确认时沿用原 op_id 防重复执行，明确被服务端拒收时才换新 op_id；返回真的发出去了没有 */
  const resendPendingAsNew = (p: Pending): boolean => {
    if (readonly) return false;
    const curOp: PendingOp | undefined = pendingOps.get(p.id);
    const existingRow: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
    if (existingRow && !isOutboxDone(existingRow) && !isOutboxFailed(existingRow)) {
      pendingOps.apply(p.id, 'queued');
      if (curOp?.error) pendingOps.patch(p.id, { error: undefined, settled: false });
      return true;
    }
    if (isOutboxDone(existingRow)) {
      pendingOps.apply(p.id, 'done', { message: existingRow?.message ?? '' });
      return true;
    }
    const isServerRejected: boolean = Boolean(p.rejected || curOp?.phase === 'failed' || isOutboxFailed(existingRow));
    if (canRetryAnswer(p) && p.answerPayload) {
      const target: string = (p.targetTopicKey || topicKey).trim();
      const id: string = isServerRejected ? newOpId() : p.id;
      if (isServerRejected) removePending(topicKey, [p.id]);
      else prepareRetryPending(id);
      sendOutbox.mutate({ op_id: id, kind: 'answer', topic_key: target, payload: { ...p.answerPayload } });
      return true;
    }
    const plan = resendPlanOf(p);
    if (!plan) {
      removePending(topicKey, [p.id]);
      return false;
    }
    const id: string = isServerRejected ? newOpId() : p.id;
    const at: number = Date.now();
    const base: number = maxSeq;
    const shown: PendingFile[] = plan.files.map((f: SayFile) => {
      const prev = p.files?.find((pf: PendingFile) => pf.id === f.id);
      const img = f.mime.startsWith('image/')
        ? (prev?.src ? { src: prev.src, w: prev.w, h: prev.h } : localImage(f.id) ?? {})
        : {};
      return { id: f.id, name: f.name, mime: f.mime, size: f.size, ...img };
    });
    if (isServerRejected) removePending(topicKey, [p.id]);
    else prepareRetryPending(id);
    sendOutbox.mutate(
      { op_id: id, kind: 'say', topic_key: plan.targetTopicKey, payload: { ...plan.payload } },
      {
        onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }),
        onError: (e: Error) => {
          if (httpStatusOf(e) === 409) return;
          patchPending(topicKey, id, { phase: 'failed', error: errorText(e) });
        },
      },
    );
    afterSend(() => addPending(
      topicKey,
      {
        id,
        text: plan.payload.text,
        at,
        baseSeq: base,
        phase: 'sending',
        targetTopicKey: plan.targetTopicKey,
        room: plan.room,
        ...(plan.targetRoom ? { targetRoom: plan.targetRoom } : {}),
        ...(plan.fromActivity ? { fromActivity: true } : {}),
        ...(plan.to?.length ? { to: plan.to } : {}),
        ...(plan.integrator ? { integrator: plan.integrator } : {}),
        ...(plan.quote ? { quote: plan.quote } : {}),
        ...(plan.rawText ? { rawText: plan.rawText } : {}),
        ...(plan.delivery === 'queue' ? { delivery: 'queue' } : {}),
        ...(shown.length ? { files: shown } : {}),
        ...(plan.reuseImages.length ? { reuseImages: plan.reuseImages } : {}),
      },
      plan.targetTopicKey,
      plan.room,
    ));
    return true;
  };
  const runFailFix = (fix: FailFix): void => {
    // 换配置面板就在这一页（话题页、负责人页的配置栏）时直接展开；不在就带 ?switch=1 过去，到了自动展开
    if (fix.kind === 'switch' && openSwitch(fix.topicKey, 'model')) return;
    void nav(fix.to);
  };
  // 残留行只在发件箱里认得出来（别的设备发的）时，本页没有它的记录：真的重发了、放回去了，才补记一个删掉的记号，免得一直红着
  const thenDismiss = (p: Pending, act: (p: Pending) => boolean): void => {
    const local: boolean = !!pendingOps.get(p.id);
    if (act(p) && !local) dismissFailedSay(topicKey, p);
  };
  failActRef.current = {
    resend: (p: Pending) => thenDismiss(p, resendPendingAsNew),
    restore: (p: Pending) => thenDismiss(p, restorePendingToComposer),
    fix: runFailFix,
  };
  const handleUpArrowRecall = (): boolean => {
    if (readonly || isActivityRoom || answering || isRecallBlocked()) return false;
    const canWithdrawQueued: boolean = topicAllows(topic, 'stop');
    const droppingJobIds = new Set<string>(recallingQueueJobsRef.current);
    for (const op of topicOverlayOps) {
      if (op.intent.type === 'queue_drop' && isOverlayPhase(op.phase)) {
        droppingJobIds.add(op.intent.jobId);
      }
    }
    const hit: RecallDraft | null = pickUpArrowRecall({
      draft: getDraft(topicKey),
      paneFocused,
      blocked: false,
      pending: getPending(topicKey),
      outbox,
      queuedJobs,
      turns: ownTurns,
      topicKey,
      lastStoppedJobId: lastStoppedJobIdRef.current,
      canWithdrawQueued,
      droppingJobIds,
    });
    if (!hit) return false;
    if (hit.source === 'queued' && hit.jobId) {
      if (!canWithdrawQueued || recallingQueueJobsRef.current.has(hit.jobId)) return false;
      const originTopic: string = topicKey;
      const jobId: string = hit.jobId;
      const opId: string = newOpId();
      recallingQueueJobsRef.current.add(jobId);
      const req = sendOp(
        {
          op_id: opId,
          kind: 'stop',
          topic_key: originTopic,
          payload: { job_id: jobId, ...(room?.lead || isPureButlerRoom ? { room: true } : {}) } satisfies StopPayload,
        },
        qc,
      );
      attachQueueDropRecall(opId, hit.text);
      void req.then((r: OpResult) => {
        recallingQueueJobsRef.current.delete(jobId);
        const decision = decideQueuedRecallOutcome(r.phase, r.message);
        if (decision.shouldFill) {
          // 无论当前是否仍在原话题，done 时已由 sendOp 订阅统一将原文幂等写入原话题草稿并落盘
          if (mountedRef.current && topicKeyRef.current === originTopic) {
            const latestDraft: string = getDraft(originTopic);
            if (input.current) input.current.setValue(latestDraft);
            onText(latestDraft);
            if (paneFocusedRef.current && paneActiveRef.current) {
              window.requestAnimationFrame(() => input.current?.focus());
            }
          }
          return;
        }
        if (!mountedRef.current || topicKeyRef.current !== originTopic) return;
        if (decision.toastKind === 'error' && decision.notice) {
          toast.error(opWords('unsent', decision.notice));
        } else if (decision.toastKind === 'message' && decision.notice) {
          toast.message(decision.notice);
        }
      });
      return true;
    }
    fillRecallToComposer(hit, { warnFiles: hit.source === 'stopped' });
    return true;
  };

  // 行组件缓存：头像、失败块、交给谁、引用回调按内容缓存成同一个对象，没变的行不重画
  const els = elCache.current;
  const keep = (sig: string, make: () => React.ReactElement): React.ReactElement => {
    let e: React.ReactElement | undefined = els.get(sig);
    if (!e) {
      if (els.size > 4000) els.clear();
      e = make();
      els.set(sig, e);
    }
    return e;
  };
  const faceEl = (f: { kind: 'butler' | 'lead' | 'topic'; avatar?: string; number?: number | null }): React.ReactElement =>
    keep(`av|${f.kind}|${f.avatar ?? ''}|${f.number ?? ''}`, () => <RoleAvatar who={{ kind: f.kind, avatar: f.avatar, number: f.number }} zoom />);
  const quoteFn = (rt: RoomTurn): (() => void) => {
    let f: (() => void) | undefined = quoteFns.current.get(rt);
    if (!f) {
      f = () => actRef.current.quoteOf(rt);
      quoteFns.current.set(rt, f);
    }
    return f;
  };
  const replyActionOf = (rt: RoomTurn, label: string): { label: string; onClick: () => void } => {
    const prev = replyActions.current.get(rt);
    if (prev && prev.label === label) return prev;
    const next = { label, onClick: quoteFn(rt) };
    replyActions.current.set(rt, next);
    return next;
  };
  const editResendFn = (key: string, recall: RecallDraft | null): (() => void) | undefined => {
    if (!recall) return undefined;
    const hit = editResendFns.current.get(key);
    if (hit) {
      hit.recall = recall;
      return hit.fn;
    }
    if (editResendFns.current.size > 1000) editResendFns.current.clear();
    const entry = {
      recall,
      fn: () => actRef.current.fillRecall(entry.recall),
    };
    editResendFns.current.set(key, entry);
    return entry.fn;
  };
  actRef.current = {
    quoteOf: (t: RoomTurn) => openComposerAndRun(() => routeOpsRef.current.quoteOf(t)),
    putQuote: (q: QuoteRef) => openComposerAndRun(() => routeOpsRef.current.putQuote(q)),
    replyCollab: (t: RoomTurn, c: CollabView | undefined) => openComposerAndRun(() => routeOpsRef.current.replyCollab(t, c)),
    fillRecall: (draft: RecallDraft) => {
      fillRecallToComposer(draft, { warnFiles: true });
    },
  };
  const routeEl = (o: RoomTurn): React.ReactNode => {
    if (!o.route) return undefined;
    const v = o.routeView;
    const keys: string[] = v ? [...(v.integrator ? [v.integrator] : []), ...(v.helpers ?? []), ...v.to] : [];
    const sig: string = keys.map((k: string) => {
      const i: MentionInfo = mentionInfo(k, snap, butlerKey);
      return `${k}:${knownKey(k, snap, butlerKey) ? 1 : 0}:${i.kind}:${i.label}:${i.avatar ?? ''}:${i.number ?? ''}`;
    }).join(',');
    return keep(`rt|${oid(o)}|${butlerKey ?? ''}|${sig}`, () => <RouteWho t={o} snap={snap} butler={butlerKey} />);
  };

  const showAskJump: boolean = shouldShowAskJump({
    isLeadRoom: !!room?.lead,
    hasAsking: !!asking,
    hold,
    mounted: askMounted,
    questionVisible: typeof IntersectionObserver === 'undefined' ? askSeen : leadAskVisible,
  });

  const sceneCls: string = room ? ' conv-room' : mode === 'topic' ? ' conv-topic' : '';
  const askingLeadKey: string | null = asking && room?.lead ? room.lead.key : null;

  const olderBanner = olderBannerState({ loaded, canEarlier, hold, fetchingOlder, olderError, autoCapped, seen: olderSeen });
  const livePill: boolean = Boolean(!queueEditing && running && topic && !isActivityRoom
    && shouldShowLivePill({ hasRunningTurn: ownHasRunningTurn, stage, liveCardVisible: liveCardSeen }));
  const showScrollJump: boolean = !askSeen && !queueEditing && (stage === 'unread' || stage === 'latest');
  const showBottomDock: boolean = showScrollJump || livePill;

  return (
    <TurnActionsCtx.Provider value={turnActions}>
    <NoteExcerptCtx.Provider value={noteExcerptCtxValue}>
    <FoldContext.Provider value={fold}>
    <div className={`conv${sceneCls}`}>
      {head}
      <div className="feedwrap">
      <div
        className={`feed${loaded ? '' : ' wait'}${queueEditing ? ' qedit' : ''}`}
        ref={box}
        onScroll={onScroll}
        onWheel={onWheel}
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={(e: React.TouchEvent<HTMLDivElement>) => {
          onTouchEnd(e);
          if (room || mode === 'topic') onMouseUp(box.current);
        }}
        onTouchCancel={onTouchEnd}
        onKeyDown={onKeyDown}
        onKeyUp={room || mode === 'topic' ? (e: React.KeyboardEvent<HTMLDivElement>) => {
          if (e.key === 'Escape') return;
          onMouseUp(box.current);
        } : undefined}
        onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => {
          if (sel && !(e.target instanceof Element && e.target.closest('[data-testid="selection-toolbar"]'))) {
            setSel(null);
          }
          onPointerDown(e);
        }}
        onMouseUp={room || mode === 'topic' ? () => onMouseUp(box.current) : undefined}
        data-testid="turns"
      >
        <div className="col">
          <FeedAnchor box={box} fs={fs} steady={steady} rows={feedRows} />
          {!hold && (loaded || (mode === 'topic' && !desktop)) ? lead : null}
          {!loaded && !turns.length ? <p className="t3 feed-wait">载入对话…</p> : null}
          {loaded && !hold && !turns.length && !question && empty ? empty : null}
          {olderBanner === 'loading' ? (
            <div className="feed-older feed-older-loading" role="status" data-testid="feed-older-loading">
              <span>正在载入更早的对话…</span>
            </div>
          ) : olderBanner === 'error' ? (
            <div className="feed-older feed-older-err" role="alert" data-testid="feed-older-error">
              <span>更早的对话没载入</span>
              <button type="button" className="feed-older-retry" onClick={retryOlder}>重试</button>
            </div>
          ) : olderBanner === 'end' ? (
            <div className="feed-older feed-older-end" data-testid="feed-older-end">
              <span>已经是最早的对话</span>
            </div>
          ) : olderBanner !== 'hidden' ? (
            <div className="feed-older">
              <button type="button" className="daysep feed-older-btn" onClick={retryOlder} data-testid="feed-older-btn">
                {olderBanner === 'more-capped' ? '继续载入更早的对话' : '载入更早的对话'}
              </button>
            </div>
          ) : null}
          {(hold ? NO_ROWS : feedRows).map((row: FeedRow, ri: number, list: FeedRow[]) => {
            if (topicWakePaired?.skipKeys.has(row.key)) return null;
            const ts: number | null = row.at;
            const curDay: string = ts ? dayKey(ts) : '';
            let prevTs: number | null = null;
            for (let pi = ri - 1; pi >= 0; pi -= 1) {
              if (!topicWakePaired?.skipKeys.has(list[pi].key)) {
                prevTs = list[pi].at;
                break;
              }
            }
            const prevDay: string = prevTs ? dayKey(prevTs) : '';
            const showDateSep: boolean = !!curDay && ((prevTs !== null && curDay !== prevDay) || (prevTs === null && curDay !== dayKey(now)));
            const daySep: React.ReactNode = showDateSep && ts ? (
              <div className="daysep" role="separator" data-testid="conv-daysep">{dateDividerLabel(ts, now)}</div>
            ) : null;
            const line: React.ReactNode = (lineKey && rowHasTurnKey(row, lineKey)) || topicWakePaired?.transferredLineDialogKey === row.key ? <UnreadLine /> : null;

            // 分支 1：单条动作行
            if (row.kind === 'act') {
              const actHomeRead: boolean = isActivityRoom && U.isHomeRead(row.turn, snap?.room_reads ?? null, 'activity', homeReadCtx);
              return (
                <React.Fragment key={row.key}>
                  {daySep}
                  {line}
                  <ActRow
                    item={row}
                    now={now}
                    hl={rowMatchesTarget(row, hl, focusCollab)}
                    snap={snap}
                    topicMap={topicMap}
                    butlerKey={butlerKey}
                    topicKey={topicKey}
                    collabMap={collabMap}
                    focusCollab={focusCollab}
                    onQuote={room ? stableQuote : undefined}
                    onPutQuote={stablePutQuote}
                    onReplyCollab={stableReplyCollab}
                    onAnswerHere={askingLeadKey ? stableAnswerHere : undefined}
                    askingLeadKey={askingLeadKey}
                    homeRead={actHomeRead}
                    showReplyAction={isActivityRoom}
                  />
                </React.Fragment>
              );
            }

            // 分支 2：动态组（相邻 >=2 条非对话动态自动并组，点开原地展开）
            if (row.kind === 'cluster') {
              return (
                <React.Fragment key={row.key}>
                  {daySep}
                  {line}
                  <ActCluster
                    cluster={row}
                    now={now}
                    hl={hl}
                    pendingTarget={pendingTarget}
                    focusCollab={focusCollab}
                    snap={snap}
                    topicMap={topicMap}
                    butlerKey={butlerKey}
                    topicKey={topicKey}
                    collabMap={collabMap}
                    onQuote={room ? stableQuote : undefined}
                    onPutQuote={stablePutQuote}
                    onReplyCollab={stableReplyCollab}
                    onAnswerHere={askingLeadKey ? stableAnswerHere : undefined}
                    askingLeadKey={askingLeadKey}
                    isActivityRoom={isActivityRoom}
                    homeReads={snap?.room_reads ?? null}
                    homeReadCtx={homeReadCtx}
                  />
                </React.Fragment>
              );
            }

            // 分支 3：一级对话块（用户原话、回你的回答、本房间主角自醒汇报）
            const g: Group = row.group;
            const rt = g.agent as RoomTurn | null;
            const topicStoppedRecall: RecallDraft | null = !readonly && mode === 'topic' && isManualStoppedTurn(g.agent?.status)
              ? extractRecallFromOwners(g.owner)
              : null;
            const plainStoppedRecall: RecallDraft | null = !readonly && !room && mode !== 'topic' && isManualStoppedTurn(g.agent?.status)
              ? extractRecallFromOwners(g.owner)
              : null;
            return (
              <React.Fragment key={row.key}>
                {daySep}
                {mode === 'topic' ? (
                  <ChatRound
                    owner={g.owner}
                    agent={g.agent}
                    readOnly={Boolean(readonly)}
                    hl={hl?.seq ?? null}
                    who={topicWho}
                    avatar={faceEl(topicFace)}
                    fail={g.agent && isFailedTurn(g.agent.status) ? (() => {
                      const ag: TurnView = g.agent;
                      const actionable: boolean = ag.seq === lastAgentSeq && !running && !asking && topicAllows(topic, 'recover');
                      const pressing: boolean = !topic || selectStopPressing(topic);
                      const canSwitch: boolean = topic?.kind === 'topic' && topicAllows(topic, 'switch');
                      const isButlerTopic: boolean = topic?.kind === 'butler';
                      return keep(`tf|${oid(ag)}|${topicKey}|${actionable ? 1 : 0}|${pressing ? 1 : 0}|${canSwitch ? 1 : 0}|${isButlerTopic ? 1 : 0}`, () => (
                        <FailBox failure={ag.failure} turn={ag} topicKey={topicKey} actionable={actionable} pressing={pressing} canSwitch={canSwitch} isButler={isButlerTopic} />
                      ));
                    })() : undefined}
                    hideBody={!!g.agent && stopWords(g.agent)}
                    onEditResend={editResendFn(row.key, topicStoppedRecall)}
                    topicKey={topicKey}
                    liveTopic={g.agent && isRunningTurn(g.agent) ? topic : undefined}
                    replyRef={g.agent ? replyMap.get(g.agent.key) : undefined}
                    autoReport={row.autoReport}
                    wakeTrigger={topicWakePaired?.triggerByDialogKey.get(row.key)}
                    opNotes={recentOps.length ? recentOps : undefined}
                    lastOwnerKey={lastOwnerKey}
                    ownerFails={g.owner.some((o: TurnView) => ownerFailEls.has(o.key)) ? ownerFailEls : undefined}
                  />
                ) : room ? (
                  <>
                    {g.owner.map((o: TurnView) => (
                      <OwnerBubble
                        key={o.key}
                        o={o}
                        answers={g.agent?.answers}
                        hl={isHlMatch(hl, o)}
                        route={routeEl(o as RoomTurn)}
                        opNotes={recentOps.length && o.key === lastOwnerKey ? recentOps : undefined}
                        fail={ownerFailEls.get(o.key)}
                      />
                    ))}
                    {line}
                    {g.agent && rt ? (() => {
                      const ag: TurnView = g.agent;
                      const sp: Speaker = speaker(rt, snap, butlerKey);
                      const failed: boolean = isFailedTurn(ag.status);
                      const actionable: boolean = failed && roomLast.get(rt.topic_key) === rt.key && !busyTopic(rt.topic_key);
                      const sw: string = failed && !room?.lead && isLeadTopic(turnTopic(rt.topic_key)) ? (turnTopic(rt.topic_key)?.project_key ?? '') : '';
                      const sameRoomTopic: boolean = !rt.topic_key || rt.topic_key === topicKey || (!room.lead && !isActivityRoom && rt.topic_key === butlerKey);
                      const roomStoppedRecall: RecallDraft | null = !readonly && sameRoomTopic && isManualStoppedTurn(ag.status)
                        ? extractRecallFromOwners(g.owner)
                        : null;
                      const turnHomeRead: boolean = isActivityRoom && U.isHomeRead(rt, snap?.room_reads ?? null, 'activity', homeReadCtx);
                      const replyLabel: string = activityReplyLabel(sp);
                      const butlerLeadGoes: HandoverGo[] = isPureButlerRoom && rt.topic_key === butlerKey && ag.handed?.length
                        ? handoverGoes(ag, snap).filter((go: HandoverGo) => go.key.startsWith('lead:'))
                        : [];
                      const handoverCard: React.ReactNode = butlerLeadGoes.length
                        ? keep(
                            `ho|${oid(ag)}|${butlerLeadGoes.map((go: HandoverGo) => `${go.key}:${go.to}:${go.text}`).join(',')}`,
                            () => (
                              <div className="butler-ho-card" data-testid="butler-handover-card">
                                <span className="butler-ho-label short">已转交</span>
                                {butlerLeadGoes.map((go: HandoverGo) => (
                                  <Link key={go.key} to={`${go.to}/chat`} className="butler-ho-link">
                                    <span>{go.text} 负责人</span>
                                    <span className="butler-ho-go short">前往专项 ›</span>
                                  </Link>
                                ))}
                              </div>
                            ),
                          )
                        : undefined;
                      return (
                        <AgentTurn
                          turn={ag}
                          readOnly={Boolean(readonly)}
                          hl={isHlMatch(hl, rt)}
                          who={sp.kind === 'topic' && sp.title ? sp.title : sp.name}
                          avatar={faceEl(sp)}
                          onQuote={quoteFn(rt)}
                          onEditResend={editResendFn(rt.key, roomStoppedRecall)}
                          roomKey={rt.key}
                          brief
                          replyRef={replyMap.get(ag.key)}
                          liveTopic={isRunningTurn(ag) ? turnTopic(rt.topic_key) : undefined}
                          autoReport={row.autoReport}
                          hideBody={stopWords(ag)}
                          homeRead={turnHomeRead}
                          replyAction={isActivityRoom ? replyActionOf(rt, replyLabel) : undefined}
                          handoverCard={handoverCard}
                          topicHref={sp.kind === 'topic' && rt.topic_key ? `/topics/${encodeURIComponent(rt.topic_key)}` : undefined}
                          topicLinkLabel={sp.kind === 'topic' ? (sp.number ? `打开 T${sp.number} ›` : '打开话题 ›') : undefined}
                          questionContextAttr={row.questionContextFor?.length ? row.questionContextFor.join(',') : undefined}
                          fail={failed ? (() => {
                            const isButlerTurn: boolean = rt.topic_key === butlerKey || turnTopic(rt.topic_key)?.kind === 'butler';
                            return keep(`rf|${oid(ag)}|${rt.topic_key}|${actionable ? 1 : 0}|${sw}|${isButlerTurn ? 1 : 0}`, () => (
                              <FailBox
                                failure={ag.failure}
                                turn={{ key: ag.key, job_id: ag.job_id }}
                                topicKey={rt.topic_key}
                                actionable={actionable}
                                pressing={false}
                                canSwitch={false}
                                isButler={isButlerTurn}
                                onSwitch={leadSwitch(rt.topic_key)}
                              />
                            ));
                          })() : undefined}
                        />
                      );
                    })() : null}
                  </>
                ) : (
                  <ChatRound
                    owner={g.owner}
                    agent={g.agent}
                    readOnly={Boolean(readonly)}
                    hl={hl?.seq ?? null}
                    who={who}
                    onEditResend={editResendFn(row.key, plainStoppedRecall)}
                    autoReport={row.autoReport}
                    opNotes={recentOps.length ? recentOps : undefined}
                    lastOwnerKey={lastOwnerKey}
                  />
                )}
              </React.Fragment>
            );
          })}
          {topicCouncils.length > 0 ? (
            <div className="mc-list" data-testid="topic-councils">
              {topicCouncils.map((c) => (
                <CouncilCard
                  key={c.id}
                  council={c}
                  topicKey={topicKey}
                />
              ))}
            </div>
          ) : null}
          {question && (hold || (!!data && !isPlaceholderData)) ? (
            <div data-question-anchor="1" ref={askEl} className={readonly ? 'q-ro' : undefined} aria-disabled={readonly ? true : undefined} style={hold ? { visibility: 'hidden' } : undefined}>
              <QuestionSlot topicKey={topicKey} form={form} canAttach={canAttachQuestion} onSubmitted={stableQuestionSubmitted} onFoldChange={setQuestionFolded} readonly={!!readonly} sourceTopic={questionSourceTopic} onJumpToSource={stableJumpToQuestionSource} expandSignal={questionExpandSignal} onExpanded={stableScrollToQuestion} />
            </div>
          ) : null}
          <PendingList topicKey={topicKey} turns={turns} outbox={outbox} loaded={loaded} room={!!room} hasCustomEmpty={Boolean(empty)} queueBubbleOn={queueBubbleOn} queuedJobs={queuedJobs} topicRunning={running || Boolean(topicView?.doing)} openQuestionToken={askingToken} onResend={readonly ? undefined : resendPendingAsNew} canResendFor={readonly ? undefined : canResendPending} resendLabelFor={readonly ? undefined : resendLabelFor} onRestore={readonly ? undefined : restorePendingToComposer} canRestoreFor={readonly ? undefined : canRestorePending} fixFor={failFixOf} onFix={runFailFix} />
          {showQueuedBubbles && dataReady ? (
            <QueuedBubbles
              topicKey={topicKey}
              jobs={queuedJobs}
              total={queuedTotal}
              outbox={outbox}
              queueBubbleOn={queueBubbleOn}
              roomLead={!!(room?.lead || isPureButlerRoom)}
              turns={turns}
              canWithdraw={!readonly && topicAllows(topic, 'stop')}
              canEdit={canEditQueue}
              onCopyToComposer={readonly ? undefined : copyQueuedToComposer}
              onEditingChange={setQueueEditing}
              onResendPending={readonly ? undefined : resendPendingAsNew}
              onRestorePending={readonly ? undefined : restorePendingToComposer}
            />
          ) : null}
          {recentOps.length > 0 && !lastOwnerKey ? (
            <div className="um-ops um-ops-lone" data-testid="owner-op-notes">
              {recentOps.map((o: OutboxView) => (
                <span key={o.op_id} className={`um-op${isOutboxFailed(o) ? ' bad' : ''}`} role={isOutboxFailed(o) ? 'alert' : undefined}>
                  {opLine(o)}
                </span>
              ))}
            </div>
          ) : null}
          {!hold && dataReady ? tail : null}
        </div>
      </div>
      {showAskJump && asking ? (
        <div className="ask-jump-wrap" role="region" aria-label="待答问题快捷跳转">
          <button
            type="button"
            className="ask-jump"
            onClick={stableAnswerHere}
            data-testid="lead-ask-jump"
          >
            <Dot tone="waiting" />
            <span className="ask-jump-l">等你</span>
            <span className="ask-jump-q">{askBand(asking).head}</span>
            <span className="ask-jump-go">去回答 ›</span>
          </button>
        </div>
      ) : null}
      {marks.length > 1 ? (
        <JumpRail marks={marks} feed={box} onJump={stableJump} />
      ) : null}
      <ExcerptFloat containerRef={box} />
      {sel ? (
        <SelectionToolbar
          selection={sel}
          onAsk={!readonly ? () => {
            const target = sel;
            const fallback: string = topicWho;
            setSel(null);
            window.getSelection?.()?.removeAllRanges();
            openComposerAndRun(() => routeOpsRef.current.askSelection(target, fallback));
          } : undefined}
          onNote={onNoteExcerpt ? () => {
            onNoteExcerpt({
              text: sel.text,
              seq: sel.seq,
              origSeq: sel.origSeq ?? sel.seq,
              topicKey: sel.topicKey || topicKey,
              heading: sel.heading,
              kind: 'selection',
            });
            setSel(null);
            window.getSelection?.()?.removeAllRanges();
          } : undefined}
          onCopy={() => {
            const text: string = sel.text;
            setSel(null);
            window.getSelection?.()?.removeAllRanges();
            void copyText(text, { readonly: true }).then((ok: boolean) => {
              if (ok) toast.success('已复制选中内容');
              else toast.error('没复制上，请手动复制');
            });
          }}
        />
      ) : null}
      {/* 底部统一悬浮容器：绝对定位于对话区底边，不占文档流（显隐不改滚动区高度）；外层透传滚轮和点击，内部交互按钮与运行胶囊垂直排布、绝不重叠 */}
      {showBottomDock ? (
        <div className="feed-dock" data-testid="feed-bottom-dock">
          {askSeen || queueEditing ? null : stage === 'unread' ? (
            <button type="button" className="btn sm to-latest to-unread" onClick={toUnread} data-testid="to-unread">
              <span className="to-latest-in short"><ArrowDown /> {U.unreadWords(unread.n)}</span>
            </button>
          ) : stage === 'latest' ? (
            <button type="button" className="btn sm to-latest" onClick={toLatest} data-testid="to-latest">
              <span className="to-latest-in short"><ArrowDown /> {showQueuedBubbles && queuedJobs.length > 0 ? `回到最新 · ${queuedTotal && queuedTotal > queuedJobs.length ? queuedTotal : queuedJobs.length} 条排队` : '回到最新'}</span>
            </button>
          ) : null}
          {livePill && topic ? <LivePill topic={topic} /> : null}
        </div>
      ) : null}
      </div>
      {topic && byMember(topic) && !readonly ? (
        <div className="g-member-note" role="note" data-testid="group-member-note">
          <span>该群话题由 {starterWords(topic).replace(/发起$/u, '')} 发起，网页发出的回复与操作会同步到群聊</span>
        </div>
      ) : null}
      {composerLead}
      <ReadonlyStopCtx.Provider
        value={{
          stoppable: readonlyStoppable,
          stopping,
          stopLabel,
          stopTitle: stopTitle || stopIdleTitle,
          onStop: () => { void stop(); },
        }}
      >
        {!readonly && showQuestionYield ? (
          <QuestionYieldBar
            count={asking?.questions.length ?? 1}
            onSwitchChat={() => {
              openComposerAndRun(() => window.requestAnimationFrame(() => input.current?.focus()));
            }}
          />
        ) : (
          <>
            {!readonly && answering && chatAside ? (
              <QuestionAsideBanner
                queued={asideQueueChat}
                onBack={stableAnswerHere}
              />
            ) : null}
            {readonly ?? <Composer
              key={topicKey}
              topicKey={topicKey}
              maxSeq={maxSeq}
              onValue={onText}
              inputRef={input}
              placeholder={asideQueueChat ? '先聊别的（将排在问题卡后面）' : waiting && !butler && !isLeadTopic(topic) ? '写你的回答' : queued ? queued.placeholder : isActivityRoom && activityTargetLabel ? (desktop ? `发消息给 @${activityTargetLabel}，输入 @ 切换对象或发起协作…` : `发消息给 @${activityTargetLabel}…`) : placeholder}
              hint={queued?.hint ?? (canQueueAction && desktop ? queueEnterHint() : undefined)}
              launch={launch}
              route={route}
              config={hold ? null : (config ?? ownConfig)}
              mobileModelLabel={mobileModelLabel}
              mobileModelTo={mobileModelTo}
              sendLabel="发送"
              onStop={stoppable ? stop : undefined}
              stopping={stopping}
              stopLabel={stopLabel}
              stopTitle={stopTitle}
              stopIdleTitle={stopIdleTitle}
              onStopAndRecall={canStopAndRecall ? stopAndRecall : undefined}
              canStopAndRecall={canStopAndRecall}
              onUpArrowRecall={readonly || isActivityRoom ? undefined : handleUpArrowRecall}
              escArmed={escArmed}
              queueSend={canQueueSend}
              queueDelivery={effectiveQueueDelivery}
              queueAction={canQueueAction}
              autoQueue={autoQueue}
              steerOnSend={steerOnSend}
              targetJobId={steerTargetJobId}
              extra={
                extra !== undefined ? extra : (
                  <>
                    {canCouncil ? (
                      <button
                        type="button"
                        className="mc-trigger"
                        title="发起多模型讨论室"
                        aria-label="多模型讨论室"
                        onClick={() => setCouncilOpen(true)}
                      >
                        <MessagesSquare style={{ width: 14, height: 14 }} />
                        <span>讨论室</span>
                      </button>
                    ) : null}
                    {topic?.context && !topic.session ? <ContextMeter used={topic.context.used} limit={ctxLimitOk(topic.context) ? topic.context.limit : 0} /> : null}
                  </>
                )
              }
            />}
          </>
        )}
      </ReadonlyStopCtx.Provider>
      {canCouncil ? (
        <CouncilLauncherModal
          open={councilOpen}
          onClose={() => setCouncilOpen(false)}
          topicKey={topicKey}
          maxSeq={maxSeq}
          models={councilModels}
          currentModelKey={topic?.config?.model ?? ''}
          defaults={councilCfg}
        />
      ) : null}
      {shareKey && shareData?.shareRound ? (
        <Suspense fallback={null}>
          <ShareModalLazy
            topicKey={topicKey}
            topicTitle={shareData.title}
            subtitle={shareData.subtitle}
            allRounds={shareData.allRounds}
            initialRoundKey={shareData.shareRound.key}
            onClose={() => setShareKey(null)}
          />
        </Suspense>
      ) : null}
      {forwardKey && shareData?.forwardRound ? (
        <Suspense fallback={null}>
          <ForwardLeadModalLazy
            sourceTitle={shareData.title}
            round={shareData.forwardRound}
            onClose={() => setForwardKey(null)}
          />
        </Suspense>
      ) : null}
    </div>
    </FoldContext.Provider>
    </NoteExcerptCtx.Provider>
    </TurnActionsCtx.Provider>
  );
};
