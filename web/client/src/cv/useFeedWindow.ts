import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { TurnView, TurnsResponse } from '@shared/api.interface';
import type { QueryClient } from '@tanstack/react-query';
import type { Location } from 'react-router-dom';
import { toast } from 'sonner';
import { ROOM_PAGE, ROOM_PAGE_PHONE, TURNS_PAGE, TURNS_PAGE_PHONE } from '@client/src/api/workbench';
import { loadOlderRoom, loadOlderTurns, turnsKey, type OlderLoadStatus, type RoomQuerySpec } from '@client/src/hooks/use-workbench';
import { getFeedWin, getScroll, setFeedWin } from '@client/src/lib/conv-store';
import { usePaneNavigate } from './PaneContext';
import * as F from './scrollFollow';
import { nextWin } from './feedWindow';
import * as U from './unread';
import { resolveRoomSeqTarget, type RoomTurn } from './room';
import {
  AUTO_CHAIN_MAX,
  AUTO_LOAD_TOP_PX,
  canFetchTopicForLocate,
  computeFeedStart,
  isLocateTerminal,
  locateAction,
  shouldAutoLoadOlder,
  shouldStopTopicLocateFetch,
  stripOneShotSearchParams,
  trimStartByHeight,
  trimWait,
  willWindowExpandStart,
  type LocateAction,
} from './topicSlot';
import type { Group } from './collab';


/** 末屏窗口化：首帧轻绘少量组，下一帧桌面扩到 24 组（手机保持 8 组轻量），往上滚近顶部自动续载并锚定阅读位置。
 *  ?seq=、协作定位、刻度栏、未读分界线要的那一组不在窗口里时照旧展开到它 */
export const FEED_WINDOW = 24;
export const FEED_WINDOW_PHONE = 8;
/** 手机打开时第一帧只画最后这么多组（加问题面板、输入框），下一帧再扩到 FEED_WINDOW_PHONE */
const FEED_WINDOW_PHONE_FIRST = 4;
/** 电脑第一帧画最后这么多组，下一帧扩到 FEED_WINDOW */
const FEED_WINDOW_FIRST = 8;
const FEED_STEP = 100;
/** 手机上往上续一次多画几组：一次画 40 组（不再有 content-visibility 跳过屏外的）在甩动中要卡几百毫秒，分小步画 */
const FEED_STEP_PHONE = 16;
/** 回到最底部、手指离开、滚动停稳超过该时长（ms）后收窄扩大的滑窗，释放视口外历史 DOM；收到哪按留下的像素定（topicSlot.ts trimStartByHeight） */
const TRIM_IDLE_MS = 1500;
const TRIM_MARGIN_DESKTOP = 16;
const TRIM_MARGIN_PHONE = 8;

export interface TrimWindowInput {
  paneActive: boolean;
  hold: boolean;
  loaded: boolean;
  restored: boolean;
  fetchingOlder: boolean;
  hasPendingJump: boolean;
  follow: boolean;
  homing: boolean;
  distanceToBottom: number;
  groupsLen: number;
  start: number;
  baseWin: number;
  trimAbove: number;
  lineIdx: number;
}

/** 回底裁剪的前置判断（只看组数，不碰 DOM）：用户稳定停在最底部、无在途拉取/跳转、挂起组数显著高于基线且不裁掉未读分界线时返回 true；
 *  真裁到哪还要量过像素（trimStartByHeight），留不够高就不裁 */
export function shouldTrimFeedWindow(p: TrimWindowInput): boolean {
  if (!p.paneActive || p.hold || !p.loaded || !p.restored) return false;
  if (p.fetchingOlder || p.hasPendingJump) return false;
  if (!p.follow || p.homing || p.distanceToBottom >= F.NEAR_BOTTOM) return false;
  if (p.groupsLen <= p.baseWin) return false;
  if (p.groupsLen - p.start <= p.trimAbove) return false;
  const nextStart: number = computeFeedStart(p.groupsLen, p.baseWin, p.lineIdx);
  return nextStart > p.start;
}
export { AUTO_CHAIN_MAX, AUTO_LOAD_TOP_PX, shouldAutoLoadOlder };
/** 一组的稳定 key（分组每次重算都是新对象，按它找回上一次的同一组）：有原话按第一句原话，回答出来以后不换（和 feedRows 对话块的 key 一致） */
export const groupKey = (g: Group): string => (g.owner.length ? `o:${g.owner[0].key}` : (g.agent?.key ?? ''));

export interface HlTarget {
  seq: number;
  topicKey?: string;
}

/** 高亮判定：大厅/负责人页混排多说话人时同时校验 topic_key，单话题页按 seq 匹配 */
export function isHlMatch(hl: HlTarget | null, turn: { seq: number; topic_key?: string }): boolean {
  if (!hl || hl.seq !== turn.seq) return false;
  return !hl.topicKey || turn.topic_key === hl.topicKey;
}

/**
 * 每组在滚动内容里的上沿（像素），按组里各轮画出来的块（data-seq，再对 data-topic-key）找；折进动态组、
 * 没单独画出来的组是 null。只在回底裁剪那一下量一次
 */
function groupTops(root: HTMLElement, groups: readonly Group[], topicKey: string): (number | null)[] {
  const base: number = root.getBoundingClientRect().top - root.scrollTop;
  const at = new Map<string, number>();
  for (const el of root.querySelectorAll<HTMLElement>('[data-seq]')) {
    const key = `${el.dataset.topicKey ?? ''}:${el.dataset.seq ?? ''}`;
    const r: DOMRect = el.getBoundingClientRect();
    // 没排版的（藏起来的）量出来是 0×0，位置不可信，跳过
    if (at.has(key) || (r.width === 0 && r.height === 0)) continue;
    at.set(key, r.top - base);
  }
  return groups.map((g: Group): number | null => {
    let top: number | null = null;
    for (const t of g.agent ? [...g.owner, g.agent] : g.owner) {
      const y: number | undefined = at.get(`${t.topic_key || topicKey}:${t.seq}`) ?? at.get(`:${t.seq}`);
      if (y !== undefined && (top === null || y < top)) top = y;
    }
    return top;
  });
}

function findSeqElement(root: HTMLElement | null, seq: number, topicKey: string | null): Element | null {
  if (!root) return null;
  if (!topicKey) return root.querySelector(`[data-seq="${seq}"]`);
  for (const node of root.querySelectorAll(`[data-seq="${seq}"]`)) {
    if (node.getAttribute('data-topic-key') === topicKey) return node;
  }
  return null;
}

/**
 * 对话的末屏窗口：首帧轻绘下一帧扩窗、滚近顶部约 280px 自动续载更早对话并稳稳锚定阅读位置，
 * 以及按 ?seq=、?turn=、刻度栏、?collab= 定位到那一轮（不在窗口里就先把窗口放到它）。
 */
export function useFeedWindow({ topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, roomSpec, older, qc, box, fs, scrollCause, quietFor, restored, hold, loaded, paneActive, turns, location, syncLatest, setHl }: {
  topicKey: string;
  desktop: boolean;
  groups: Group[];
  hall: boolean;
  anchor: U.ReadMark | null;
  roomTurns: RoomTurn[];
  room: { lead?: { key: string; project: string } } | undefined;
  roomProject: string | null;
  roomSpec?: RoomQuerySpec;
  /** 服务端说还有更早的（K2/K3 的 has_more） */
  older: boolean;
  qc: QueryClient;
  box: React.RefObject<HTMLDivElement>;
  fs: React.MutableRefObject<F.Follow>;
  /** 最近一次滚动是谁滚的（useFeedScroll 记）：只有你滚的才把自动续载计数清零 */
  scrollCause: React.MutableRefObject<F.Cause>;
  /** 离你最后一次动手或滚动过了多少毫秒，手指按着是 0（useFeedScroll）：回底裁剪要等停稳 */
  quietFor: () => number;
  restored: React.MutableRefObject<boolean>;
  hold: boolean;
  loaded: boolean;
  paneActive: boolean;
  turns: TurnView[];
  location: Location;
  syncLatest: () => void;
  setHl: (target: HlTarget | null) => void;
}) {
  // -- 末屏窗口化：首帧轻绘，下一帧扩窗到电脑 24 组 / 手机 8 组，往上滚近顶部自动续载并锚定阅读位置 ----------------------
  const saved: number | undefined = getFeedWin(topicKey);
  // 上次读到一半离开（手机进二级页再回来整页重挂）：第一帧就按整窗画。先画少几组的话，按上次记的滚动位置落下去
  // 内容不够高会先夹到底露出最新几条，下一帧扩窗后再跳回原处；够高也会停偏几组
  const [win, setWinState] = useState<number>(() => {
    if (saved !== undefined) return saved;
    const resumeMid: boolean = getScroll(topicKey)?.bottom === false;
    if (desktop) return resumeMid ? FEED_WINDOW : FEED_WINDOW_FIRST;
    return resumeMid ? FEED_WINDOW_PHONE : FEED_WINDOW_PHONE_FIRST;
  });
  const setWin = (f: number | ((w: number) => number)): void => setWinState((w: number) => {
    const n: number = typeof f === 'function' ? f(w) : f;
    setFeedWin(topicKey, n);
    return n;
  });
  // 大厅第一次进来停在未读分界线上：分界线所在的那组要在窗口里
  const lineIdx: number = hall && anchor ? groups.findIndex((g: Group) => g.agent?.key === (roomTurns[U.lineBefore(roomTurns, anchor)]?.key ?? '')) : -1;
  // 你翻在上面看历史时新来了几组：窗口跟着变大，起点不动（不然最上面那组被卸掉，眼前的内容往上跳；首屏异步数据到达 prev===0 不算新消息）。
  // 在这次渲染里就补上：放到提交以后的 effect 里补，中间那次提交已经把最上面几组卸掉了，补回来是新挂的，图重取、展开态复位、锚点丢
  const [lenWas, setLenWas] = useState<number>(groups.length);
  if (lenWas !== groups.length) {
    setLenWas(groups.length);
    const grown: number = nextWin(win, { t: 'groups', lenWas, len: groups.length, follow: fs.current.follow, lineIdx });
    if (grown !== win) setWin(grown);
  }
  const start: number = computeFeedStart(groups.length, win, lineIdx);
  const shown: Group[] = useMemo(() => (start ? groups.slice(start) : groups), [groups, start]);
  const canEarlier: boolean = start > 0 || older;
  // 这一屏里出现过续载条（还有更早的能载）：载到最早一轮时顶上留一条同样高的「已经是最早的对话」，不让下面整段往上跳
  // （topicSlot.ts olderBannerState）
  const olderSeenRef = useRef<{ key: string; seen: boolean }>({ key: topicKey, seen: false });
  if (olderSeenRef.current.key !== topicKey) olderSeenRef.current = { key: topicKey, seen: false };
  if (loaded && !hold && canEarlier) olderSeenRef.current.seen = true;
  /** 往上挂一段时记下离底部多远：挂上之前不再自动续载；跟随时挂上以后贴回底部（没跟随时阅读位置由 FeedAnchor 稳住） */
  const grow = useRef<number | null>(null);
  const growTimer = useRef<number>(0);
  const winRef = useRef<number>(win);
  winRef.current = win;
  const lineIdxRef = useRef<number>(lineIdx);
  lineIdxRef.current = lineIdx;
  const startRef = useRef<number>(start);
  startRef.current = start;
  const groupsLenRef = useRef<number>(groups.length);
  groupsLenRef.current = groups.length;
  const groupsRef = useRef<Group[]>(groups);
  groupsRef.current = groups;
  const canEarlierRef = useRef<boolean>(canEarlier);
  canEarlierRef.current = canEarlier;
  const [fetchingOlder, setFetchingOlder] = useState<boolean>(false);
  const [olderError, setOlderError] = useState<boolean>(false);
  const [autoCapped, setAutoCapped] = useState<boolean>(false);
  const fetchingOlderRef = useRef<boolean>(false);
  const olderErrorRef = useRef<boolean>(false);
  const autoChainRef = useRef<number>(0);
  const trimTimerRef = useRef<number>(0);
  const trimStickRef = useRef<boolean>(false);
  const baseWin: number = desktop ? FEED_WINDOW : FEED_WINDOW_PHONE;
  const trimAbove: number = baseWin + (desktop ? TRIM_MARGIN_DESKTOP : TRIM_MARGIN_PHONE);

  const cancelTrim = useCallback((): void => {
    if (trimTimerRef.current) {
      window.clearTimeout(trimTimerRef.current);
      trimTimerRef.current = 0;
    }
  }, []);

  const clearGrow = useCallback((): void => {
    grow.current = null;
    if (growTimer.current) {
      window.clearTimeout(growTimer.current);
      growTimer.current = 0;
    }
  }, []);

  const armGrow = useCallback((dist: number, withSafetyTimeout = true): void => {
    grow.current = dist;
    if (growTimer.current) {
      window.clearTimeout(growTimer.current);
      growTimer.current = 0;
    }
    if (withSafetyTimeout) {
      growTimer.current = window.setTimeout(() => {
        growTimer.current = 0;
        if (!fetchingOlderRef.current) grow.current = null;
      }, 600);
    }
  }, []);

  useEffect(() => () => {
    clearGrow();
    cancelTrim();
  }, [clearGrow, cancelTrim]);

  useEffect(() => {
    setOlderError(false);
    olderErrorRef.current = false;
    setAutoCapped(false);
    autoChainRef.current = 0;
    clearGrow();
    cancelTrim();
  }, [topicKey, clearGrow, cancelTrim]);

  // 第一帧轻绘，画完下一帧桌面扩到 24 组、手机扩到 8 组（记过窗口的话题照记下的画）；
  // 只有扩窗后起始下标真会往前推才记录离底距离，避免未读分界线钉住 start 时残留用不掉的 grow 锁死自动续载
  useEffect(() => {
    if (saved !== undefined) return undefined;
    const id: number = window.requestAnimationFrame(() => {
      const el: HTMLDivElement | null = box.current;
      const target: number = desktop ? FEED_WINDOW : FEED_WINDOW_PHONE;
      if (
        el
        && el.scrollHeight > 0
        && !el.closest('.kp-off')
        && willWindowExpandStart(groupsLenRef.current, winRef.current, target, lineIdxRef.current)
      ) {
        armGrow(el.scrollHeight - el.scrollTop);
      }
      setWinState((w: number) => nextWin(w, { t: 'expand', target }));
    });
    return () => window.cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const earlier = (manual = false): void => {
    const el: HTMLDivElement | null = box.current;
    const step: number = desktop ? FEED_STEP : FEED_STEP_PHONE;
    if (manual) {
      olderErrorRef.current = false;
      setOlderError(false);
      autoChainRef.current = 0;
      setAutoCapped(false);
    }
    if (start > 0) {
      // 内容马上在上面长出来：记下离底多远，画完放回去；窗口至少要越过现在的起点（未读分界线钉住的起点也算）
      if (el) armGrow(el.scrollHeight - el.scrollTop);
      if (!manual) autoChainRef.current += 1;
      setWin((w: number) => nextWin(w, { t: 'earlier', len: groupsLenRef.current, start, step }));
      return;
    }
    if (!older || fetchingOlderRef.current) return;
    fetchingOlderRef.current = true;
    setFetchingOlder(true);
    olderErrorRef.current = false;
    setOlderError(false);
    if (!manual) autoChainRef.current += 1;
    // 在异步请求发出去之前先记离底距离，用户等待期间若继续滚由 onFeedScroll 实时刷新，确保回填当帧即稳稳锚定
    if (el) armGrow(el.scrollHeight - el.scrollTop, false);
    const req: Promise<OlderLoadStatus> = room
      ? loadOlderRoom(qc, roomSpec ?? roomProject, undefined, { limit: desktop ? ROOM_PAGE : ROOM_PAGE_PHONE })
      : loadOlderTurns(qc, topicKey, undefined, { limit: desktop ? TURNS_PAGE : TURNS_PAGE_PHONE });
    void req.then((status: OlderLoadStatus) => {
      if (status === 'error') {
        olderErrorRef.current = true;
        setOlderError(true);
        clearGrow();
        return;
      }
      if (status === 'loaded') {
        const e: HTMLDivElement | null = box.current;
        if (e) armGrow(e.scrollHeight - e.scrollTop);
        setWin((w: number) => nextWin(w, { t: 'earlier', len: groupsLenRef.current, start: startRef.current, step }));
      }
    }).finally(() => {
      fetchingOlderRef.current = false;
      setFetchingOlder(false);
      // 没长出来（取空了、失败了）就别留着，免得以后哪次重排时拽一下
      if (grow.current !== null) {
        armGrow(grow.current, true);
      }
    });
  };
  const retryOlder = (): void => earlier(true);
  const firstShown: string = shown[0] ? groupKey(shown[0]) : '';
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    if (trimStickRef.current) {
      trimStickRef.current = false;
      el.scrollTop = el.scrollHeight;
      fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
      return;
    }
    if (grow.current === null) return;
    // 跟随时锚到底；没跟随时阅读位置已经在这次提交里稳住了：浏览器自己的滚动锚定，加上 FeedAnchor 补齐它没补的那点。
    // 不再按扩窗前量的离底距离把 scrollTop 写回去：从量到画完之间你的惯性还在走、在跑的一轮也可能把下面撑高，
    // 照旧值写回去会把这段路程抹掉，内容往回跳一截（甩动中扩窗实测倒退 117px）
    if (fs.current.follow) {
      el.scrollTop = el.scrollHeight;
      fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    }
    clearGrow();
  }, [firstShown, clearGrow]);

  // 刻度导航（JumpRail）点的跳转：和链接里的 ?seq= 走同一条路（展开那一轮、滚过去、闪一下），不改地址；换了地址就以地址为准
  const [jump, setJump] = useState<{ seq: number; topicKey?: string; id: number; at: string } | null>(null);
  const jumpNow: boolean = !!jump && jump.at === location.key;
  const wantTarget: { seq: number; topicKey?: string; raw: boolean } | null = (() => {
    if (jump && jumpNow) return { seq: jump.seq, topicKey: jump.topicKey || (room ? topicKey : undefined), raw: false };
    const params = new URLSearchParams(location.search);
    const turnKey: string | null = params.get('turn');
    if (turnKey) {
      const hit: TurnView | undefined = turns.find((t: TurnView) => t.key === turnKey);
      if (hit) return { seq: hit.seq, topicKey: room ? (hit.topic_key || topicKey) : undefined, raw: false };
    }
    const v: string | null = params.get('seq');
    if (v && Number.isFinite(Number(v))) {
      return { seq: Number(v), topicKey: room ? topicKey : undefined, raw: !!room };
    }
    return null;
  })();
  const wantSeq: number | null = wantTarget?.seq ?? null;
  const wantTopicKey: string | null = wantTarget?.topicKey ?? null;
  const wantRawRoomSeq: boolean = !!wantTarget?.raw;
  const seqId: string = wantSeq !== null ? `${location.key}:${wantTopicKey ?? ''}:${wantSeq}:${jumpNow ? jump?.id : ''}` : '';
  const fetchTopicKey: string = wantTopicKey ?? topicKey;
  const resolved = wantSeq !== null && wantRawRoomSeq ? resolveRoomSeqTarget(roomTurns, fetchTopicKey, wantSeq) : null;
  const targetSeq: number | null = wantSeq !== null ? (resolved ? resolved.displaySeq : wantSeq) : null;
  const [doneSeqId, setDoneSeqId] = useState<string>('');
  const pendingTarget: HlTarget | null = wantSeq !== null && !hold && loaded && targetSeq !== null && doneSeqId !== seqId
    ? { seq: targetSeq, topicKey: wantTopicKey ?? undefined }
    : null;
  const doneFor = useRef<string>('');
  const roomFetchedFor = useRef<string>('');
  const topicLocateStoppedFor = useRef<string>('');
  const locateFetchingFor = useRef<string>('');
  const [locateFetchTick, setLocateFetchTick] = useState<number>(0);
  const hlTimer = useRef<number | null>(null);
  const paneNav = usePaneNavigate();
  const paneNavRef = useRef(paneNav);
  paneNavRef.current = paneNav;
  const hasPendingJumpRef = useRef<boolean>(false);
  hasPendingJumpRef.current = wantSeq !== null && doneFor.current !== seqId;

  const earlierRef = useRef<(manual?: boolean) => void>(earlier);
  earlierRef.current = earlier;
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const checkAutoLoadRef = useRef<() => void>(() => undefined);
  checkAutoLoadRef.current = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !paneActiveRef.current || el.closest('.kp-off')) return;
    if (grow.current !== null) return;
    const canRun: boolean = shouldAutoLoadOlder({
      paneActive: paneActiveRef.current,
      hold,
      loaded,
      restored: restored.current,
      canEarlier: canEarlierRef.current,
      fetchingOlder: fetchingOlderRef.current,
      olderError: olderErrorRef.current,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
      autoChain: autoChainRef.current,
      hasPendingJump: hasPendingJumpRef.current,
    });
    if (canRun) {
      earlierRef.current(false);
    } else if (
      paneActiveRef.current && !hold && loaded && restored.current && canEarlierRef.current
      && !fetchingOlderRef.current && !olderErrorRef.current && !hasPendingJumpRef.current
      && el.clientHeight > 0 && el.scrollTop <= AUTO_LOAD_TOP_PX && autoChainRef.current >= AUTO_CHAIN_MAX
    ) {
      setAutoCapped(true);
    }
  };

  const quietForRef = useRef<() => number>(quietFor);
  quietForRef.current = quietFor;
  const scheduleTrimCheckRef = useRef<() => void>(() => undefined);
  scheduleTrimCheckRef.current = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const dist: number = F.distance({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });
    const canTrim: boolean = shouldTrimFeedWindow({
      paneActive: paneActiveRef.current,
      hold,
      loaded,
      restored: restored.current,
      fetchingOlder: fetchingOlderRef.current,
      hasPendingJump: hasPendingJumpRef.current,
      follow: fs.current.follow,
      homing: fs.current.homing,
      distanceToBottom: dist,
      groupsLen: groupsLenRef.current,
      start: startRef.current,
      baseWin,
      trimAbove,
      lineIdx: lineIdxRef.current,
    });
    if (!canTrim) {
      cancelTrim();
      return;
    }
    if (trimTimerRef.current) return;
    const fire = (): void => {
      trimTimerRef.current = 0;
      const curEl: HTMLDivElement | null = box.current;
      if (!curEl || !paneActiveRef.current || curEl.closest('.kp-off')) return;
      // 计时从第一次滚动算起；你还按着或刚滚过就顺延到停稳满 TRIM_IDLE_MS
      const wait: number = trimWait(quietForRef.current(), TRIM_IDLE_MS);
      if (wait > 0) {
        trimTimerRef.current = window.setTimeout(fire, wait);
        return;
      }
      const curDist: number = F.distance({ top: curEl.scrollTop, height: curEl.scrollHeight, client: curEl.clientHeight });
      if (!shouldTrimFeedWindow({
        paneActive: paneActiveRef.current,
        hold,
        loaded,
        restored: restored.current,
        fetchingOlder: fetchingOlderRef.current,
        hasPendingJump: hasPendingJumpRef.current,
        follow: fs.current.follow,
        homing: fs.current.homing,
        distanceToBottom: curDist,
        groupsLen: groupsLenRef.current,
        start: startRef.current,
        baseWin,
        trimAbove,
        lineIdx: lineIdxRef.current,
      })) return;
      // 按组数裁回基线可能裁得比续载区还矮（几十条动态折成一行），下一帧又自动扩回去：量过每组的上沿，留够高度才裁
      const next: number | null = trimStartByHeight({
        start: startRef.current,
        baseStart: computeFeedStart(groupsLenRef.current, baseWin, lineIdxRef.current),
        tops: groupTops(curEl, groupsRef.current, topicKey),
        height: curEl.scrollHeight,
        client: curEl.clientHeight,
      });
      if (next === null) return;
      trimStickRef.current = true;
      setWin((w: number) => nextWin(w, { t: 'trim', len: groupsLenRef.current, start: next }));
    };
    trimTimerRef.current = window.setTimeout(fire, TRIM_IDLE_MS);
  };

  // 由 .feed 的 JSX onScroll 直接触发：首次取数失败点重试重挂 .feed 时自动跟随新节点，绝不丢滚动监听
  const onFeedScroll = useCallback((): void => {
    const root: HTMLDivElement | null = box.current;
    if (!root || !paneActiveRef.current || root.closest('.kp-off')) return;
    if (fetchingOlderRef.current) {
      cancelTrim();
      grow.current = root.scrollHeight - root.scrollTop;
      return;
    }
    if (root.scrollTop > AUTO_LOAD_TOP_PX) {
      // 只有你滚离了顶部才把续载计数清零：扩窗锚定、回底裁剪这些程序自己的滚动不算，不然 AUTO_CHAIN_MAX 护栏永远拦不住自己和自己来回拉
      if (autoChainRef.current > 0 && scrollCause.current === 'user') {
        autoChainRef.current = 0;
        setAutoCapped(false);
      }
      scheduleTrimCheckRef.current();
      return;
    }
    cancelTrim();
    checkAutoLoadRef.current();
  }, [box, cancelTrim, scrollCause]);

  // 内容撑不满一屏或一页回填后仍处于顶部触发区时，下一帧自动补续（受 AUTO_CHAIN_MAX 护栏保护）
  useEffect(() => {
    if (hold || !loaded || !canEarlier || fetchingOlder || olderError || !paneActive) return undefined;
    const id: number = window.requestAnimationFrame(() => checkAutoLoadRef.current());
    return () => window.cancelAnimationFrame(id);
  }, [hold, loaded, canEarlier, fetchingOlder, olderError, firstShown, groups.length, paneActive, doneSeqId]);
  useEffect(() => () => {
    if (hlTimer.current !== null) window.clearTimeout(hlTimer.current);
  }, []);
  useLayoutEffect(() => {
    // 第 0 帧只画问题卡（hold）时对话还没画：先不定位，也不记成定位过；hold 在依赖里，放开那一下再来
    if (wantSeq === null || hold || !loaded) return;
    const id: string = seqId;
    if (doneFor.current === id) return;
    const el: Element | null = targetSeq !== null ? findSeqElement(box.current, targetSeq, wantTopicKey) : null;
    // 不在画出来的那一段（末屏窗口化）：在更早的组里就把窗口放到它；还没取到就往前取到它，取到了再来
    const matchTurn = (t: TurnView): boolean => t.seq === targetSeq && (!wantTopicKey || t.topic_key === wantTopicKey);
    const gi: number = el || targetSeq === null ? -1 : groups.findIndex((g: Group) => g.owner.some(matchTurn) || (!!g.agent && matchTurn(g.agent)));
    const canFetchRoom: boolean = !!room && wantRawRoomSeq && older && !!roomTurns.length && roomFetchedFor.current !== id
      && !resolved?.loaded;
    const canFetchTopic: boolean = canFetchTopicForLocate({
      room: !!room,
      older,
      earliestSeq: turns.length ? turns[0].seq : null,
      wantSeq,
      fetchingFor: locateFetchingFor.current,
      stoppedFor: topicLocateStoppedFor.current,
      seqId: id,
    });
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: canFetchTopic || canFetchRoom });
    if (act === 'expand') {
      setWin((w: number) => nextWin(w, { t: 'locate', len: groups.length, gi }));
      return;
    }
    // 取到以后 turns/roomTurns 变了，这个 effect 再跑一次：那时它在更早的组里，按上一行把窗口放到它
    if (act === 'fetch') {
      if (locateFetchingFor.current === id) return;
      locateFetchingFor.current = id;
      const earliestBefore: number | null = turns.length ? turns[0].seq : null;
      const req: Promise<OlderLoadStatus> = room
        ? (() => {
            roomFetchedFor.current = id;
            return loadOlderRoom(qc, roomSpec ?? roomProject, { topicKey: fetchTopicKey, seq: resolved?.fetchSeq ?? wantSeq });
          })()
        : loadOlderTurns(qc, topicKey, wantSeq);
      void req
        .then((status: OlderLoadStatus) => {
          if (room) return;
          const curTurns: TurnView[] | undefined = qc.getQueryData<TurnsResponse>(turnsKey(topicKey))?.turns;
          const earliestAfter: number | null = curTurns?.length ? curTurns[0].seq : earliestBefore;
          if (shouldStopTopicLocateFetch(status, earliestBefore, earliestAfter)) {
            topicLocateStoppedFor.current = id;
            if (status === 'error') toast.message('那一轮历史记录暂未取到，可稍后再试');
          }
        })
        .finally(() => {
          if (locateFetchingFor.current === id) locateFetchingFor.current = '';
          setLocateFetchTick((n: number) => n + 1);
        });
      return;
    }
    if (act === 'none') {
      // 补拉还在路上时先等请求落定；确认找不到目标后立即记完成、放行顶部自动续载并清掉一次性深链参数
      if (locateFetchingFor.current === id) return;
      doneFor.current = id;
      hasPendingJumpRef.current = false;
      setDoneSeqId(id);
      const cleanUrl: string | null = stripOneShotSearchParams(location, ['seq', 'turn']);
      if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
      return;
    }
    if (!isLocateTerminal(act) || !el || targetSeq === null) return;
    doneFor.current = id;
    hasPendingJumpRef.current = false;
    setDoneSeqId(id);
    // 长的一轮居中会把开头滚出去（看着像被上面的概览卡盖住）：比半屏高就从开头露出来
    const feed: Element | null | undefined = box.current;
    const tall: boolean = !!feed && el.getBoundingClientRect().height > feed.clientHeight / 2;
    el.scrollIntoView({ block: tall ? 'start' : 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    setHl({ seq: targetSeq, topicKey: wantTopicKey ?? undefined });
    if (hlTimer.current !== null) window.clearTimeout(hlTimer.current);
    hlTimer.current = window.setTimeout(() => {
      hlTimer.current = null;
      setHl(null);
    }, 3000);
    const cleanUrl: string | null = stripOneShotSearchParams(location, ['seq', 'turn']);
    if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantSeq, targetSeq, loaded, turns, roomTurns, location.key, jump, start, hold, seqId, locateFetchTick]);

  // 链接里的 ?collab=：滚到那次协作的往返（或回执），先展开所在动态组与协作块，消费后静默清掉参数并保留本地高亮态
  const urlCollab: string | null = new URLSearchParams(location.search).get('collab');
  const [consumedCollab, setConsumedCollab] = useState<string | null>(null);
  useEffect(() => {
    setConsumedCollab(null);
  }, [topicKey]);
  const focusCollab: string | null = urlCollab ?? consumedCollab;
  const collabFor = useRef<string>('');
  useLayoutEffect(() => {
    // 同 ?seq=：hold 那一帧不定位、不记成定位过，hold 在依赖里
    if (!urlCollab || hold || !loaded) return;
    const id = `${location.key}:${urlCollab}`;
    if (collabFor.current === id) return;
    const el: Element | null | undefined = box.current?.querySelector(`[data-collab="${CSS.escape(urlCollab)}"]`);
    const gi: number = el ? -1 : groups.findIndex((g: Group) => (g.agent as RoomTurn | null)?.ref === urlCollab);
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: false });
    if (act === 'expand') {
      setWin((w: number) => nextWin(w, { t: 'locate', len: groups.length, gi }));
      return;
    }
    if (act === 'none') {
      collabFor.current = id;
      const cleanUrl: string | null = stripOneShotSearchParams(location, ['collab']);
      if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
      return;
    }
    if (act !== 'scroll' || !el) return;
    collabFor.current = id;
    setConsumedCollab(urlCollab);
    el.scrollIntoView({ block: 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    const cleanUrl: string | null = stripOneShotSearchParams(location, ['collab']);
    if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlCollab, loaded, groups, location.key, start, hold]);
  return { start, shown, canEarlier, olderSeen: olderSeenRef.current.seen, retryOlder, fetchingOlder, olderError, autoCapped, setJump, focusCollab, pendingTarget, onFeedScroll };
}
