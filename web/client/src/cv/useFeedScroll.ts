import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { QuestionView, TurnView } from '@shared/api.interface';
import { perFrame } from '@client/src/lib/idle';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { usePaneFocused } from './PaneContext';
import { flushScroll, getScroll, setScroll } from '@client/src/lib/conv-store';
import { flushRoomReadKeepalive, putRoomRead } from '@client/src/api/workbench';
import * as F from './scrollFollow';
import * as U from './unread';

U.registerRoomReadTransport({ send: putRoomRead, sendKeepalive: flushRoomReadKeepalive });
import type { RoomTurn } from './room';
import { usePageVisible } from './ConvBits';


/** 跳到分界线时，它离滚动区上沿留多少（像素） */
const UNREAD_TOP = 48;

/**
 * 对话的滚动区（从 Conversation.tsx 搬出来，T1171）：跟随到底和总览收起（scrollFollow.ts）、打开时的定位、「回到最新」、
 * 大厅的未读位置和分界线（unread.ts），以及哪些滚动算你自己滚的（滚轮、触摸、按键、按下滚动条）。
 */
export function useFeedScroll({ topicKey, mode, desktop, hold, loaded, dataReady = loaded, hasExplicitTarget = false, turns, question, running, queuedCount = 0, room, butler, roomTurns, rq, errorNoData, onUserScroll, roomReadKey, serverReadMark, homeReads, homeReadCtx, suspendAutoRead = false, latestMarkOverride, markAllReadFloorAt }: {
  topicKey: string;
  mode: 'topic' | 'chat';
  desktop: boolean;
  hold: boolean;
  loaded: boolean;
  /** 真实轮次/大厅数据已经到位（区别于首帧 data===undefined 时 isPlaceholderData 为 false），避免在空容器上提前标记 restored */
  dataReady?: boolean;
  /** 地址里带显式定位参数（?seq= / ?turn= / ?collab=）时让位于目标定位，不强行贴底或覆写位置 */
  hasExplicitTarget?: boolean;
  turns: TurnView[];
  question: QuestionView | null;
  running: boolean;
  queuedCount?: number;
  room: { scope?: 'butler' | 'lead' | 'activity'; lead?: { key: string; project: string } } | undefined;
  butler: boolean;
  roomTurns: RoomTurn[];
  rq: { data?: { room_read?: U.ReadMark | null }; isFetchedAfterMount: boolean };
  /** 取数出错、手上又没有数据（这时画的是“重试”，滚动区不在） */
  errorNoData: boolean;
  onUserScroll?: (down: boolean) => void;
  /** v83 跨端分房已读键（butler | lead:<project> | activity）；传空时按旧逻辑推导 */
  roomReadKey?: string | null;
  /** 服务端已读水位（snapshot.room_reads[roomReadKey] 与 GET /api/room.room_read 合并值） */
  serverReadMark?: U.ReadMark | null;
  /** 各房间最新已读水位（用于全部动态扣除原房已读） */
  homeReads?: Readonly<Record<string, U.ReadMark>> | null;
  /** 原房归属解析上下文（把 topic:* 与无 home_room 旧行映射到 butler / lead:<pid>） */
  homeReadCtx?: U.HomeReadContext | null;
  /** 过滤视图（如只看未读或按成员筛选）下暂停滚底自动推进全局已读水位，避免未读列表瞬间被清空 */
  suspendAutoRead?: boolean;
  /** 过滤视图点击「全部标已读」时用于推进水位的全量最新标记 */
  latestMarkOverride?: U.ReadMark | null;
  /** 显式标全已读时的下界时间戳（秒，防成员筛选或客户端时钟慢导致残余未读） */
  markAllReadFloorAt?: number;
}) {
  const qc = useQueryClient();
  const box = useRef<HTMLDivElement>(null);
  // 跟随到底和总览收起的状态（scrollFollow.ts）；latest：要不要显示「回到最新」
  const fs = useRef<F.Follow>(F.start(true));
  /** 最近一次滚动事件是谁滚的（F.scrolled 认出来的），末屏窗口据此决定要不要把自动续载计数清零 */
  const scrollCause = useRef<F.Cause>('other');
  const [latest, setLatest] = useState<boolean>(false);
  // 问题卡露在可视区里时「回到最新」不画（scrollFollow.ts questionInView）：窄屏话题页按钮会压住问题卡上沿
  const [askSeen, setAskSeen] = useState<boolean>(false);
  // 运行中过程卡还在可视区里时不重复弹底部运行提示胶囊，避免挤压滚动区截断过程卡底边
  const [liveCardSeen, setLiveCardSeen] = useState<boolean>(true);
  const restored = useRef<boolean>(false);
  const restoredKey = useRef<string>(topicKey);
  /** 恢复历史阅读位置时，若内容（Markdown/图片/末屏窗口）还在撑高，记住目标 scrollTop 等容器够高后落到位 */
  const pendingTop = useRef<number | null>(null);
  const userAt = useRef<number>(0);
  /** 手指按在滚动区上 */
  const touching = useRef<boolean>(false);
  /** 最近一次不是程序自己滚的滚动事件（你滚的、惯性、被夹回）的时间 */
  const movedAt = useRef<number>(0);
  if (restoredKey.current !== topicKey) {
    restoredKey.current = topicKey;
    restored.current = false;
    pendingTop.current = null;
    userAt.current = 0;
  }
  // 跨端分房未读引擎（v83）：覆盖纯管家（butler）、专项负责人（lead:<pid>）与全部动态（activity）
  const activeReadKey: string | null = roomReadKey !== undefined
    ? roomReadKey
    : room?.scope
      ? U.roomReadKeyOf(room.scope, room.lead?.project ?? null)
      : room?.lead?.project
        ? U.roomReadKeyOf('lead', room.lead.project)
        : (room && butler ? 'butler' : null);
  const hall: boolean = Boolean(activeReadKey);
  const effectiveServerMark: U.ReadMark | null = useMemo(
    () => U.mergeReadMark(serverReadMark, rq.data?.room_read ?? null),
    [serverReadMark, rq.data?.room_read],
  );
  const unreadOpts: U.UnreadOptions | undefined = useMemo(
    () => (activeReadKey === 'activity' && homeReads
      ? { homeReads, currentRoomKey: activeReadKey, homeCtx: homeReadCtx ?? null }
      : undefined),
    [activeReadKey, homeReads, homeReadCtx],
  );
  const [read, setRead] = useState<U.ReadMark | null>(() => (
    activeReadKey ? U.mergeReadMark(U.loadRoomMark(activeReadKey), effectiveServerMark) : null
  ));
  const [anchor, setAnchor] = useState<U.ReadMark | null>(read);
  const [lineBelow, setLineBelow] = useState<boolean>(false);
  const readRef = useRef<U.ReadMark | null>(read);
  readRef.current = read;
  const readKeyRef = useRef<string | null>(activeReadKey);
  useEffect(() => {
    if (readKeyRef.current === activeReadKey) return;
    readKeyRef.current = activeReadKey;
    const init: U.ReadMark | null = activeReadKey
      ? U.mergeReadMark(U.loadRoomMark(activeReadKey), effectiveServerMark)
      : null;
    readRef.current = init;
    setRead(init);
    setAnchor(init);
  }, [activeReadKey, effectiveServerMark]);
  // 跨端水位同步：另一台设备把当前房间读到更前面时，单调推进本地水位（不发回冗余 PUT）
  useEffect(() => {
    if (!activeReadKey || !effectiveServerMark) return;
    const merged: U.ReadMark | null = U.mergeReadMark(readRef.current, effectiveServerMark);
    if (!merged || U.sameMark(merged, readRef.current)) return;
    readRef.current = merged;
    setRead(merged);
    U.saveRoomMark(activeReadKey, merged);
    setAnchor((cur: U.ReadMark | null) => {
      if (!cur) return merged;
      return merged.at > cur.at ? merged : cur;
    });
  }, [activeReadKey, effectiveServerMark]);
  // 保活池里藏起来或分屏非聚焦态都不推进读游标，切回聚焦后按“离开一阵再回来”画分界线
  const paneActive: boolean = usePaneActive();
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const paneFocused: boolean = usePaneFocused();
  const visible: boolean = F.shouldAdvanceReadCursor({
    pageVisible: usePageVisible(),
    paneActive,
    paneFocused,
  });
  const isLayoutReady = (el: HTMLElement): boolean => el.clientHeight > 0 && !el.closest('.kp-off');
  const setOwnTop = (el: HTMLElement, target: number, follow: boolean): void => {
    el.scrollTop = target;
    fs.current = { ...F.start(follow, el.scrollTop), ownTop: el.scrollTop > 0 ? el.scrollTop : null };
  };

  // 打开会话时的首次定位：等真实数据到位且容器可见再落位（保留显式 ?seq/?turn/?collab 优先）；
  // 有历史非底位置就恢复原位，否则（首次打开或上次停在底端）直达最新底部
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !loaded || !dataReady || restored.current || hold || !paneActive || !isLayoutReady(el)) return;
    restored.current = true;
    if (hasExplicitTarget) {
      pendingTop.current = null;
      fs.current = F.start(false, el.scrollTop);
      return;
    }
    const s = getScroll(topicKey);
    if (s && !s.bottom) {
      const maxTop: number = Math.max(0, el.scrollHeight - el.clientHeight);
      setOwnTop(el, Math.min(s.top, maxTop), false);
      pendingTop.current = maxTop >= s.top - 4 ? null : s.top;
    } else {
      pendingTop.current = null;
      setOwnTop(el, el.scrollHeight, true);
      landOnUnread(el);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, dataReady, topicKey, hold, paneActive, hasExplicitTarget]);

  // KeepAlivePool 切走隐藏前保存当前阅读位置，切回激活后核验并恢复（防 content-visibility/display 隐藏重置 scrollTop 或切走期间有新消息未贴底）
  const activeBefore = useRef<boolean>(paneActive);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    const prev: boolean = activeBefore.current;
    activeBefore.current = paneActive;
    if (prev === paneActive) return undefined;
    if (!paneActive) {
      if (el && restored.current && el.clientHeight > 0) {
        const bottom: boolean = fs.current.follow || F.distance(metrics(el)) < F.NEAR_BOTTOM;
        setScroll(topicKey, { top: el.scrollTop, bottom }, true);
      } else {
        flushScroll();
      }
      return undefined;
    }
    if (!el || !restored.current || hasExplicitTarget) return undefined;
    const restoreOnReveal = (): void => {
      const curEl: HTMLDivElement | null = box.current;
      if (!curEl || !isLayoutReady(curEl)) return;
      const saved = getScroll(topicKey);
      if (saved && !saved.bottom) {
        const maxTop: number = Math.max(0, curEl.scrollHeight - curEl.clientHeight);
        const want: number = Math.min(saved.top, maxTop);
        if (Math.abs(curEl.scrollTop - want) > 2) setOwnTop(curEl, want, false);
        pendingTop.current = maxTop >= saved.top - 4 ? null : saved.top;
      } else if (!saved || saved.bottom || fs.current.follow) {
        setOwnTop(curEl, curEl.scrollHeight, true);
      }
      syncLatest();
    };
    restoreOnReveal();
    const raf: number = window.requestAnimationFrame(restoreOnReveal);
    return () => window.cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paneActive, topicKey, hasExplicitTarget]);

  // 卸载时落盘滚动位置，确保超出保活池上限卸下再重开或刷新页面仍回到离开位置
  useEffect(() => () => {
    const el: HTMLDivElement | null = box.current;
    if (el && restored.current && el.clientHeight > 0 && !el.closest('.kp-off')) {
      const bottom: boolean = fs.current.follow || F.distance(metrics(el)) < F.NEAR_BOTTOM;
      setScroll(topicKey, { top: el.scrollTop, bottom }, true);
    } else {
      flushScroll();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [topicKey]);

  // 刚发出的气泡在 PendingList 里，它一长高 ResizeObserver 就会贴底，这里不用再看它
  const lastTurn = turns[turns.length - 1];
  const signal = `${turns.length}:${lastTurn?.body.length ?? 0}:${lastTurn?.total_steps ?? lastTurn?.steps?.length ?? 0}:${question?.token ?? ''}:${question?.state ?? ''}:${running}:${queuedCount}`;
  /** 离你最后一次动手（触摸、滚轮、按键、按下）或非程序的滚动过了多少毫秒；手指按着算 0 */
  const quietFor = (): number => (touching.current ? 0 : Date.now() - Math.max(userAt.current, movedAt.current));
  /** 对话区重画时要不要稳住你正在看的位置（FeedAnchor）：落好位、没在跟随贴底、没在回到最新途中、没在等历史位置撑开 */
  const steady = (): boolean => restored.current && paneActiveRef.current && !fs.current.follow && !fs.current.homing && pendingTop.current === null;
  const settleTimer = useRef<number>(0);
  useEffect(() => () => window.clearTimeout(settleTimer.current), []);
  // 跟随时贴底：程序自己的滚动记进 ownTop，不当成你往下滚；分屏非聚焦格停在底部时也继续跟随新输出（读游标和已读仍仅归聚焦格）。
  // 你手指按着或惯性还在走时不贴（scrollFollow.ts followPull），停稳了再贴
  const pull = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !isLayoutReady(el)) return;
    const act = F.followPull({
      restored: restored.current,
      follow: fs.current.follow,
      paneActive: paneActiveRef.current,
      quiet: quietFor(),
    });
    if (act === 'skip') return;
    if (act === 'later') {
      if (!settleTimer.current) {
        settleTimer.current = window.setTimeout(() => {
          settleTimer.current = 0;
          pullRef.current();
          syncRef.current();
        }, F.SETTLE_MS);
      }
      return;
    }
    const before: number = el.scrollTop;
    el.scrollTop = el.scrollHeight;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
  };
  const pullRef = useRef<() => void>(pull);
  pullRef.current = pull;
  const metrics = (el: HTMLElement): F.Metrics => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });
  const hasIO: boolean = typeof IntersectionObserver !== 'undefined';
  const syncLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    setLatest(F.showLatest(fs.current, metrics(el)));
    if (hasIO) return;
    const panel: HTMLElement | null = el.querySelector<HTMLElement>('[data-question-anchor="1"]');
    setAskSeen(F.questionInView(panel ? panel.getBoundingClientRect() : null, el.getBoundingClientRect()));
    const liveCard: HTMLElement | null = el.querySelector<HTMLElement>('[data-testid="live-process-card"]');
    setLiveCardSeen(F.liveCardInView(liveCard ? liveCard.getBoundingClientRect() : null, el.getBoundingClientRect()));
    if (hall) {
      // 分界线（第一条未读）还在可视区下面：浮动按钮写“↓ N 条未读”，点了滚过去
      const ln: Element | null = el.querySelector('[data-unread-line]');
      setLineBelow(!!ln && ln.getBoundingClientRect().top > el.getBoundingClientRect().bottom - 8);
    }
  };
  // 滚动、触摸移动时按帧合并：浏览器支持 IntersectionObserver 时这里只算 showLatest，零 DOM 强测
  const syncRef = useRef<() => void>(syncLatest);
  syncRef.current = syncLatest;
  const syncLater = useMemo(() => perFrame(() => syncRef.current()), []);
  useEffect(() => () => syncLater.cancel(), [syncLater]);
  /** 分界线在滚动区里的位置（scrollTop 的坐标）；没有线是 null */
  const linePos = (el: HTMLElement): number | null => {
    const ln: Element | null = el.querySelector('[data-unread-line]');
    return ln ? ln.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop : null;
  };
  /** 打开大厅时未读攒得比一屏还多：停在分界线上（不贴底、不算读过），不然落在最后一屏，前面的没读就被当成读完了 */
  const landOnUnread = (el: HTMLElement): boolean => {
    if (!hall) return false;
    const at: number | null = linePos(el);
    if (at === null || el.scrollHeight - at <= el.clientHeight) return false;
    el.scrollTop = Math.max(0, at - UNREAD_TOP);
    fs.current = { ...F.start(false, el.scrollTop), ownTop: el.scrollTop };
    return true;
  };
  useLayoutEffect(() => {
    pull();
    syncLater();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signal]);

  // -- 跨端分房已读水位（cv/unread.ts） -------------------------------------------------------------------
  const unread: U.Unread = useMemo(
    () => (hall ? U.unreadOf(roomTurns, read, unreadOpts) : { first: -1, n: 0 }),
    [hall, roomTurns, read, unreadOpts],
  );
  const commitRead = useCallback((m: U.ReadMark | null, immediate = false, syncCallbacks?: Pick<U.RoomReadSyncDeps, 'onSuccess' | 'onError'>): void => {
    if (!activeReadKey || !m) return;
    const next: U.ReadMark | null = U.advance(readRef.current, m);
    if (!next) return;
    const changed: boolean = !U.sameMark(next, readRef.current);
    const serverBehind: boolean = !effectiveServerMark || next.at > effectiveServerMark.at || (next.at === effectiveServerMark.at && !!next.key && !effectiveServerMark.key);
    if (!changed && !serverBehind && !immediate) return;
    if (changed) {
      readRef.current = next;
      setRead(next);
      U.saveRoomMark(activeReadKey, next);
    }
    const rem: number = U.unreadOf(roomTurns, next, unreadOpts).n;
    U.applyOptimisticRoomRead(qc, activeReadKey, next, rem);
    U.scheduleRoomReadSync(activeReadKey, next, { immediate, ...syncCallbacks });
  }, [activeReadKey, effectiveServerMark, qc, roomTurns, unreadOpts]);
  const markAllRead = useCallback((syncCallbacks?: Pick<U.RoomReadSyncDeps, 'onSuccess' | 'onError'>): void => {
    if (!activeReadKey) return;
    const last: U.ReadMark | null = U.mergeReadMark(U.latestMark(roomTurns), latestMarkOverride ?? null);
    const floorAt: number = typeof markAllReadFloorAt === 'number' && Number.isFinite(markAllReadFloorAt) && markAllReadFloorAt > 0
      ? markAllReadFloorAt
      : 0;
    const target: U.ReadMark | null = floorAt > (last?.at ?? 0)
      ? { key: '', at: floorAt }
      : last;
    if (!target) {
      syncCallbacks?.onSuccess?.();
      return;
    }
    commitRead(target, true, syncCallbacks);
    setAnchor(U.advance(readRef.current, target));
  }, [activeReadKey, commitRead, latestMarkOverride, markAllReadFloorAt, roomTurns]);
  // 在看着、滚在底部：读到最新（第一次来无服务端/本地水位时直接记到最新，不画假分界线并建初始水位）；过滤态暂停自动推进
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!hall || suspendAutoRead || !rq.data || !el || !restored.current || !visible) return;
    const last: U.ReadMark | null = U.latestMark(roomTurns);
    if (last && (!readRef.current || !F.showLatest(fs.current, metrics(el)))) commitRead(last);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hall, suspendAutoRead, rq.data, roomTurns, latest, visible, commitRead]);
  // 离开一阵（切走标签页）再回来：这期间来的第一条未读前画分界线。回来后几秒内数据才取到，所以回来后 15 秒内认
  const wasHidden = useRef<boolean>(false);
  const hiddenMark = useRef<U.ReadMark | null>(null);
  const back = useRef<{ mark: U.ReadMark | null; at: number } | null>(null);
  useEffect(() => {
    if (!hall) return;
    if (!visible) {
      wasHidden.current = true;
      hiddenMark.current = readRef.current;
    } else if (wasHidden.current) {
      wasHidden.current = false;
      back.current = { mark: hiddenMark.current, at: Date.now() };
    }
  }, [hall, visible]);
  useEffect(() => {
    const b = back.current;
    if (!hall || !b || Date.now() - b.at > 15000 || !visible) return;
    if (U.unreadOf(roomTurns, b.mark, unreadOpts).n > 0) {
      back.current = null;
      setAnchor(b.mark);
    }
  }, [hall, roomTurns, visible, unreadOpts]);
  // 你滚在上面看历史、新来了没读的：分界线挪到它们前面（已读位置没动）
  useEffect(() => {
    if (hall && latest && unread.n > 0) setAnchor((cur: U.ReadMark | null) => (U.sameMark(cur, read) ? cur : read));
  }, [hall, latest, unread.n, read]);
  // 从保活池里露出来（数据解冻）：分界线放回离开时读到的位置（同以前卸载后再进来：分界线从存下的已读位置起）
  const activeWas = useRef<boolean>(paneActive);
  useEffect(() => {
    if (hall && paneActive && !activeWas.current) setAnchor(readRef.current);
    activeWas.current = paneActive;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paneActive]);
  const lineKey: string | null = hall ? (roomTurns[U.lineBefore(roomTurns, anchor, unreadOpts)]?.key ?? null) : null;
  const stage: U.Stage = hall ? U.stageOf(latest, unread.n, lineBelow) : latest ? 'latest' : 'none';
  const hasLiveCardHint: boolean = Boolean(
    running && lastTurn && (lastTurn.steps?.length || lastTurn.progress_notes?.length || lastTurn.body?.trim()),
  );
  // 用浏览器原生 IntersectionObserver 异步监测问题卡、运行中过程卡与未读分界线可视状态，彻底消除滚动与流式期的同步布局强测
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !hasIO || !paneActive) return undefined;
    const panel: HTMLElement | null = el.querySelector<HTMLElement>('[data-question-anchor="1"]');
    const liveCard: HTMLElement | null = el.querySelector<HTMLElement>('[data-testid="live-process-card"]');
    const unreadLine: Element | null = hall ? el.querySelector('[data-unread-line]') : null;
    if (!panel) setAskSeen(false);
    if (!liveCard) setLiveCardSeen(false);
    if (!unreadLine) setLineBelow(false);
    if (!panel && !liveCard && !unreadLine) return undefined;

    const io = new IntersectionObserver(
      (entries: IntersectionObserverEntry[]) => {
        if (!isLayoutReady(el)) return;
        for (const entry of entries) {
          if (entry.target === panel) {
            setAskSeen(entry.isIntersecting);
          } else if (entry.target === liveCard) {
            setLiveCardSeen(entry.isIntersecting);
          } else if (entry.target === unreadLine) {
            const rootBottom: number = entry.rootBounds?.bottom ?? 0;
            setLineBelow(!entry.isIntersecting && entry.boundingClientRect.top > rootBottom - 8);
          }
        }
      },
      { root: el, threshold: 0 },
    );
    if (panel) io.observe(panel);
    if (liveCard) io.observe(liveCard);
    if (unreadLine) io.observe(unreadLine);
    return () => io.disconnect();
  }, [hasIO, paneActive, loaded, dataReady, hold, errorNoData, hall, lineKey, question?.token, question?.state, running, hasLiveCardHint, turns.length]);
  // 打开时（或刚取回新数据时）攒下的未读比一屏多：数据一到、你还没动，就停到分界线上
  const landed = useRef<boolean>(false);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!hall || landed.current || !rq.isFetchedAfterMount || !restored.current || !el) return;
    landed.current = true;
    if (userAt.current === 0 && fs.current.follow && landOnUnread(el)) syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hall, rq.isFetchedAfterMount, loaded]);
  // 滚动区或内容的高度变了（图片载入、Markdown 渲染、展开一轮）：跟随时贴底；历史位置尚在等高度撑开时补落到位；刚点过展开按钮就不拉
  const clickAt = useRef<number>(0);
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    let roRaf = 0;
    const ro = new ResizeObserver(() => {
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        if (!paneActive || !isLayoutReady(el)) return;
        if (pendingTop.current !== null && userAt.current === 0) {
          const maxTop: number = Math.max(0, el.scrollHeight - el.clientHeight);
          setOwnTop(el, Math.min(pendingTop.current, maxTop), false);
          if (maxTop >= pendingTop.current - 4) pendingTop.current = null;
        } else if (Date.now() - clickAt.current < 1000) {
          fs.current = F.clickedResize(fs.current, metrics(el));
        } else {
          pull();
        }
        syncLatest();
      });
    });
    const onExpandUnfollow = (): void => {
      clickAt.current = Date.now();
      pendingTop.current = null;
      fs.current = F.unfollow(fs.current);
      syncLatest();
    };
    el.addEventListener('covey:feed-unfollow', onExpandUnfollow);
    ro.observe(el);
    const col: Element | null = el.firstElementChild;
    if (col) ro.observe(col);
    return () => {
      if (roRaf) window.cancelAnimationFrame(roRaf);
      el.removeEventListener('covey:feed-unfollow', onExpandUnfollow);
      ro.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, dataReady, errorNoData, paneActive]);

  // 你的滚动：最近 800ms 里有滚轮、触摸、按键或按下（滚动条），才算你滚的；程序自己的滚动由 ownTop 认出来
  const touchY = useRef<number | null>(null);
  const apply = (st: F.Step): void => {
    fs.current = st.s;
    if (st.overview && onUserScroll) onUserScroll(st.overview === 'compact');
    syncLater();
  };
  const touched = (): void => {
    userAt.current = Date.now();
    pendingTop.current = null;
  };
  const towards = (dir: 'up' | 'down'): void => {
    const el: HTMLDivElement | null = box.current;
    touched();
    if (el) apply(F.intent(fs.current, dir, metrics(el)));
  };
  const onWheel = (e: React.WheelEvent): void => {
    if (e.deltaY < 0) towards('up');
    else if (e.deltaY > 0) towards('down');
    else touched();
  };
  const onTouchStart = (e: React.TouchEvent): void => {
    touched();
    touching.current = true;
    touchY.current = e.touches[0]?.clientY ?? null;
  };
  const onTouchMove = (e: React.TouchEvent): void => {
    // 每一下都算你在动：慢慢拖超过 800ms 后的滚动也还是你滚的，不会被当成程序或内容变化
    touched();
    const y: number | undefined = e.touches[0]?.clientY;
    if (y === undefined) return;
    if (touchY.current === null) {
      touchY.current = y;
      return;
    }
    // 位移从上次认定方向的位置累计（scrollFollow.ts touchDir），过了阈值才换起点
    const dir = F.touchDir(touchY.current, y);
    if (!dir) return;
    towards(dir);
    touchY.current = y;
  };
  const onTouchEnd = (e: React.TouchEvent): void => {
    if (e.touches.length) return;
    touching.current = false;
    touchY.current = null;
    userAt.current = Date.now();
  };
  const onKeyDown = (e: React.KeyboardEvent): void => {
    const t = e.target as HTMLElement;
    if (t.closest('input, textarea, select, [contenteditable="true"]')) return;
    const dir = F.keyDir(e.key, e.shiftKey);
    if (dir) towards(dir);
    else touched();
  };
  const onPointerDown = (e: React.PointerEvent): void => {
    touched();
    const target = e.target as HTMLElement | null;
    if (target?.closest('button, summary, details, [role="button"], a')) clickAt.current = Date.now();
  };
  const onScroll = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current || !paneActive || !isLayoutReady(el)) return;
    const st: F.Step = F.scrolled(fs.current, metrics(el), touching.current || Date.now() - userAt.current < 800);
    scrollCause.current = st.cause;
    if (st.cause !== 'own') movedAt.current = Date.now();
    apply(st);
    const bottom: boolean = fs.current.follow || F.distance(metrics(el)) < F.NEAR_BOTTOM;
    setScroll(topicKey, { top: el.scrollTop, bottom });
  };
  const toUnread = (): void => {
    const el: HTMLDivElement | null = box.current;
    const at: number | null = el ? linePos(el) : null;
    if (!el || at === null) return toLatest();
    // 滚到第一条未读，不标已读（再点“回到最新”才读到最新）
    pendingTop.current = null;
    fs.current = F.unfollow(fs.current);
    const reduce: boolean = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollTo({ top: Math.max(0, at - UNREAD_TOP), behavior: reduce ? 'auto' : 'smooth' });
  };
  const toLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    pendingTop.current = null;
    fs.current = F.home(fs.current);
    setLatest(false);
    setScroll(topicKey, { top: el.scrollHeight, bottom: true }, true);
    if (hall && !suspendAutoRead) {
      const last: U.ReadMark | null = U.latestMark(roomTurns);
      if (last) commitRead(last);
    }
    const reduce: boolean = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollTo({ top: el.scrollHeight, behavior: reduce ? 'auto' : 'smooth' });
  };
  return { box, fs, scrollCause, restored, askSeen, liveCardSeen, userAt, quietFor, steady, hall, anchor, paneActive, syncLatest, unread, lineKey, stage, onScroll, onWheel, onTouchStart, onTouchMove, onTouchEnd, onKeyDown, onPointerDown, toUnread, toLatest, markAllRead };
}
