import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';
import type { TurnView } from '@shared/api.interface';
import { observeResize } from './feedWindow';
import * as F from './scrollFollow';

/** 离开一个对话时它滚到了哪：最上面那条看得见的消息（seq）和它离滚动区顶边多远。贴着底（在跟随）的不记，回来照样到最新 */
interface ScrollMark {
  topic: string;
  seq: number;
  offset: number;
}
/** 按历史记录的那一条（location.key）记：后退回到同一条才找得到；新点进来的是新的一条，到最新 */
const marks = new Map<string, ScrollMark>();
const MARKS_MAX = 60;

function saveMark(key: string, mark: ScrollMark | null): void {
  marks.delete(key);
  if (!mark) return;
  if (marks.size >= MARKS_MAX) {
    const oldest: string | undefined = marks.keys().next().value;
    if (oldest !== undefined) marks.delete(oldest);
  }
  marks.set(key, mark);
}

/** 滚动区里最上面那条看得见的消息 */
function topVisible(el: HTMLElement): { seq: number; offset: number } | null {
  const top: number = el.getBoundingClientRect().top;
  for (const node of el.querySelectorAll<HTMLElement>('[data-seq]')) {
    const seq: number = Number(node.dataset.seq);
    if (!Number.isFinite(seq) || seq <= 0) continue;
    const r: DOMRect = node.getBoundingClientRect();
    if (r.bottom > top + 1) return { seq, offset: r.top - top };
  }
  return null;
}

export interface UseScrollFollowParams {
  topicKey: string;
  loaded: boolean;
  hasFatalError: boolean;
  signal: string;
  turns: TurnView[];
  onUserScroll?: (down: boolean) => void;
  onScrollSideEffect?: () => void;
}

/** 对话流滚动跟随、尺寸变化贴底、URL/刻度跳转与「回到最新」状态管理 */
export function useScrollFollow({
  topicKey,
  loaded,
  hasFatalError,
  signal,
  turns,
  onUserScroll,
  onScrollSideEffect,
}: UseScrollFollowParams) {
  const location = useLocation();
  const navType = useNavigationType();
  const box = useRef<HTMLDivElement>(null);
  const fs = useRef<F.Follow>(F.start(true));
  // 滑窗在下一帧读取同一次滚动的跟随决定，手动往上看时即使离底很近也不重置。
  const isFollowing = useCallback(() => fs.current.follow, []);
  const [latest, setLatest] = useState<boolean>(false);
  // 问题卡露在可视区里时不画「回到最新」，避免窄屏下悬浮按钮盖住问题卡上沿
  const [askSeen, setAskSeen] = useState<boolean>(false);
  const restored = useRef<boolean>(false);
  const [hl, setHl] = useState<number | null>(null);
  const clickAt = useRef<number>(0);
  const userAt = useRef<number>(0);
  const touchY = useRef<number | null>(null);
  const questionElRef = useRef<HTMLElement | null>(null);
  const scrollRafRef = useRef<number>(0);

  const metrics = (el: HTMLElement): F.Metrics => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });

  const pull = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current || !fs.current.follow) return;
    const before: number = el.scrollTop;
    const targetTop: number = Math.max(0, el.scrollHeight - el.clientHeight);
    if (Math.abs(before - targetTop) > 1) {
      el.scrollTop = el.scrollHeight;
    }
    fs.current = F.pulled(fs.current, before, targetTop);
  };

  const syncLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const m = metrics(el);
    setLatest(F.showLatest(fs.current, m));
    let panel: HTMLElement | null = questionElRef.current;
    if (!panel || !panel.isConnected) {
      panel = el.querySelector<HTMLElement>('#a-question');
      questionElRef.current = panel;
    }
    setAskSeen(F.questionInView(panel ? panel.getBoundingClientRect() : null, el.getBoundingClientRect()));
  };

  const unfollowAndSync = (): void => {
    fs.current = F.unfollow(fs.current);
    syncLatest();
  };

  // 后退回来的（POP）：找这一条历史上次离开时记的位置；新点进来的没有
  const [back] = useState<ScrollMark | null>(() => {
    const m: ScrollMark | undefined = navType === 'POP' ? marks.get(location.key) : undefined;
    return m && m.topic === topicKey ? m : null;
  });
  /** 回到了记着的位置（这时链接里带的 turn/seq 不再跳一遍） */
  const cameBack = useRef<boolean>(false);
  /** 要回去的那条消息还没画出来（手机上只先画最近十几轮）：先让对话把它展开 */
  const [restoreSeq, setRestoreSeq] = useState<number | null>(null);

  // 进入对话停在最新一轮；后退回来的回到离开时的位置（链接带 turn/seq 的另由下面的跳转处理）
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !loaded || restored.current) return;
    if (back) {
      const target: Element | null = el.querySelector(`[data-seq="${back.seq}"]`);
      if (!target && restoreSeq === null) {
        setRestoreSeq(back.seq);
        return;
      }
      if (target) {
        restored.current = true;
        cameBack.current = true;
        el.scrollTop += target.getBoundingClientRect().top - el.getBoundingClientRect().top - back.offset;
        fs.current = F.restored(el.scrollTop, metrics(el));
        syncLatest();
        return;
      }
    }
    restored.current = true;
    el.scrollTop = el.scrollHeight;
    fs.current = F.start(true, el.scrollTop);
    if (el.scrollTop > 0) fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, topicKey, restoreSeq]);

  // 记下滚到了哪：滚动停下来时记一次，离开这一页时再记一次。记在当时那一条历史上
  const locKey = useRef<string>(location.key);
  locKey.current = location.key;
  const markTimer = useRef<number>(0);
  const remember = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current) return;
    const at = fs.current.follow ? null : topVisible(el);
    saveMark(locKey.current, at ? { topic: topicKey, ...at } : null);
  };
  useLayoutEffect(() => () => {
    window.clearTimeout(markTimer.current);
    if (scrollRafRef.current) {
      window.cancelAnimationFrame(scrollRafRef.current);
      scrollRafRef.current = 0;
    }
    remember();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useLayoutEffect(() => {
    questionElRef.current = null;
    pull();
    syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signal]);

  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const onResize = (): void => {
      if (Date.now() - clickAt.current < 1000) fs.current = F.clickedResize(fs.current, metrics(el));
      else pull();
      syncLatest();
    };
    const offEl = observeResize(el, onResize);
    const col: Element | null = el.firstElementChild;
    // scrollHeight 包括列的内边距，跟随时也要感知内容区以外的高度变化。
    const offCol = col ? observeResize(col, onResize, { box: 'border-box' }) : null;
    return () => {
      offEl();
      offCol?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, hasFatalError]);

  const [jump, setJump] = useState<{ seq: number; id: number; at: string } | null>(null);
  const jumpNow: boolean = !!jump && jump.at === location.key;
  const wantSeq: number | null = (() => {
    if (jump && jumpNow) return jump.seq;
    const params = new URLSearchParams(location.search);
    const turnKey: string | null = params.get('turn');
    if (turnKey) {
      const hit: TurnView | undefined = turns.find((t: TurnView) => t.key === turnKey);
      if (hit) return hit.seq;
    }
    const v: string | null = params.get('seq');
    return v && Number.isFinite(Number(v)) ? Number(v) : null;
  })();
  const doneFor = useRef<string>('');
  useEffect(() => {
    if (wantSeq === null || !loaded) return;
    const id = `${location.key}:${wantSeq}:${jumpNow ? jump?.id : ''}`;
    if (doneFor.current === id) return;
    // 后退回来、已经回到离开时的位置：链接里带的 turn/seq 是上次跳过的，不再跳一遍（点刻度的照常）
    if (cameBack.current && !jumpNow && !doneFor.current) {
      doneFor.current = id;
      return;
    }
    const el: Element | null | undefined = box.current?.querySelector(`[data-seq="${wantSeq}"]`);
    if (!el) return;
    doneFor.current = id;
    const feed: Element | null | undefined = box.current;
    const tall: boolean = !!feed && el.getBoundingClientRect().height > feed.clientHeight / 2;
    el.scrollIntoView({ block: tall ? 'start' : 'center' });
    unfollowAndSync();
    setHl(wantSeq);
    const t: number = window.setTimeout(() => setHl(null), 3000);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantSeq, loaded, turns, location.key, jump]);

  const apply = (st: F.Step): void => {
    fs.current = st.s;
    if (st.overview && onUserScroll) onUserScroll(st.overview === 'compact');
    syncLatest();
  };
  const touched = (): void => {
    userAt.current = Date.now();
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
    touchY.current = e.touches[0]?.clientY ?? null;
  };
  const onTouchMove = (e: React.TouchEvent): void => {
    const y: number | undefined = e.touches[0]?.clientY;
    const dir = F.touchDir(touchY.current, y);
    if (!dir || y === undefined) return touched();
    touchY.current = y;
    towards(dir);
  };
  const onKeyDown = (e: React.KeyboardEvent): void => {
    const t = e.target as HTMLElement;
    if (t.closest('input, textarea, select, [contenteditable="true"]')) return;
    const dir = F.keyDir(e.key, e.shiftKey);
    if (dir) towards(dir);
    else touched();
  };
  const onPointerDown = (): void => {
    touched();
    clickAt.current = Date.now();
  };
  const onScroll = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    onScrollSideEffect?.();
    if (!scrollRafRef.current) {
      scrollRafRef.current = window.requestAnimationFrame(() => {
        scrollRafRef.current = 0;
        const curEl: HTMLDivElement | null = box.current;
        if (!curEl) return;
        apply(F.scrolled(fs.current, metrics(curEl), Date.now() - userAt.current < 800));
      });
    }
    window.clearTimeout(markTimer.current);
    markTimer.current = window.setTimeout(remember, 200);
  };
  const toLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    fs.current = F.home(fs.current);
    setLatest(false);
    const reduce: boolean = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollTo({ top: el.scrollHeight, behavior: reduce ? 'auto' : 'smooth' });
  };
  /** 用户刚发出新消息：立即清掉刚点过对话区的误判窗口、恢复自动跟随并贴到最底 */
  const followOnSend = useCallback((): void => {
    clickAt.current = 0;
    userAt.current = 0;
    fs.current = F.sent(fs.current);
    setLatest(false);
    pull();
    window.requestAnimationFrame(() => {
      pull();
      syncLatest();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 往上补更早的轮次（Conversation.tsx）：补之前记下眼前最上面那条，补完把它放回原处。
  // 这次滚动是程序的（ownTop），不改跟随，也不收起话题页的总览。浏览器自己做了滚动锚定时差值是 0，不会挪两次
  const held = useRef<{ seq: number; offset: number } | null>(null);
  const holdPlace = useCallback((): void => {
    const el: HTMLDivElement | null = box.current;
    held.current = el ? topVisible(el) : null;
  }, []);
  const restorePlace = useCallback((): void => {
    const el: HTMLDivElement | null = box.current;
    const h = held.current;
    held.current = null;
    if (!el || !h) return;
    const node: Element | null = el.querySelector(`[data-seq="${h.seq}"]`);
    if (!node) return;
    const before: number = el.scrollTop;
    el.scrollTop += node.getBoundingClientRect().top - el.getBoundingClientRect().top - h.offset;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
  }, []);
  const jumpToSeq = useCallback((seq: number): void => {
    setJump((j) => ({ seq, id: (j?.id ?? 0) + 1, at: locKey.current }));
  }, []);

  return {
    box,
    isFollowing,
    latest,
    askSeen,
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
    /** 要让对话画出来的那一条：链接或刻度指着的，或后退回来要回去的 */
    revealSeq: wantSeq ?? restoreSeq,
    unfollowAndSync,
    holdPlace,
    restorePlace,
  };
}
