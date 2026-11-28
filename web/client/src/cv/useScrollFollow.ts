import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import type { TurnView } from '@shared/api.interface';
import { getScroll, setScroll } from '@client/src/lib/conv-store';
import * as F from './scrollFollow';

export interface UseScrollFollowParams {
  topicKey: string;
  mode: 'topic' | 'chat';
  desktop: boolean;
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
  mode,
  desktop,
  loaded,
  hasFatalError,
  signal,
  turns,
  onUserScroll,
  onScrollSideEffect,
}: UseScrollFollowParams) {
  const location = useLocation();
  const box = useRef<HTMLDivElement>(null);
  const fs = useRef<F.Follow>(F.start(true));
  const [latest, setLatest] = useState<boolean>(false);
  const restored = useRef<boolean>(false);
  const [hl, setHl] = useState<number | null>(null);
  const clickAt = useRef<number>(0);
  const userAt = useRef<number>(0);
  const touchY = useRef<number | null>(null);

  const metrics = (el: HTMLElement): F.Metrics => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });

  const pull = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current || !fs.current.follow) return;
    const before: number = el.scrollTop;
    el.scrollTop = el.scrollHeight;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
  };

  const syncLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (el) setLatest(F.showLatest(fs.current, metrics(el)));
  };

  const unfollowAndSync = (): void => {
    fs.current = F.unfollow(fs.current);
    syncLatest();
  };

  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !loaded || restored.current) return;
    restored.current = true;
    const s = getScroll(topicKey);
    if (s && !s.bottom) {
      el.scrollTop = s.top;
      fs.current = F.start(false, el.scrollTop);
    } else if (mode === 'topic' && !desktop) {
      el.scrollTop = 0;
      fs.current = F.start(el.scrollHeight - el.clientHeight < F.NEAR_BOTTOM, 0);
    } else {
      el.scrollTop = el.scrollHeight;
      fs.current = F.start(true, el.scrollTop);
    }
    if (el.scrollTop > 0) fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, topicKey]);

  useLayoutEffect(() => {
    pull();
    syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signal]);

  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      if (Date.now() - clickAt.current < 1000) fs.current = F.clickedResize(fs.current, metrics(el));
      else pull();
      syncLatest();
    });
    ro.observe(el);
    const col: Element | null = el.firstElementChild;
    if (col) ro.observe(col);
    return () => ro.disconnect();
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
    if (touchY.current === null || y === undefined) return touched();
    if (Math.abs(y - touchY.current) > 4) towards(y > touchY.current ? 'up' : 'down');
    touchY.current = y;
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
    apply(F.scrolled(fs.current, metrics(el), Date.now() - userAt.current < 800));
    const bottom: boolean = F.distance(metrics(el)) < F.NEAR_BOTTOM;
    setScroll(topicKey, { top: el.scrollTop, bottom });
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
    const el: HTMLDivElement | null = box.current;
    if (el) setScroll(topicKey, { top: el.scrollTop, bottom: true });
    window.requestAnimationFrame(() => {
      pull();
      syncLatest();
      const cur: HTMLDivElement | null = box.current;
      if (cur) setScroll(topicKey, { top: cur.scrollTop, bottom: true });
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [topicKey]);
  const jumpToSeq = (seq: number): void => {
    setJump((j) => ({ seq, id: (j?.id ?? 0) + 1, at: location.key }));
  };

  return {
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
    unfollowAndSync,
  };
}
