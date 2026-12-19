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

/** 仅点击历史消息的折叠/展开控件时才在 1s 内交由 clickedResize 停止贴底；点击空白/复制/输入或视口变化不误杀 */
const FOLD_TOGGLE_SELECTOR = '.fold, .pt-tools-h, .pt-trow, .pt-think-h, .pt-think-prev, .rf-toggle, .afiles-h, .wf-row, summary';
const OWN_SCROLL_TOKEN_MS = 140;

type HeldAnchor =
  | { kind: 'seq'; seq: number; offset: number }
  | { kind: 'el'; el: Element; offset: number };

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
  /** 已对某个待答长问题卡执行过首屏顶对齐的 token，避免用户下滑作答后被再次拉回顶部 */
  const landedQuestionToken = useRef<string | null>(null);
  const [hl, setHl] = useState<number | null>(null);
  const clickAt = useRef<number>(0);
  const userAt = useRef<number>(0);
  const ownUntilRef = useRef<number>(0);
  const lastHeightRef = useRef<number>(0);
  const lastClientHRef = useRef<number>(0);
  const touchY = useRef<number | null>(null);
  const questionElRef = useRef<HTMLElement | null>(null);
  const scrollRafRef = useRef<number>(0);
  const hlTimerRef = useRef<number>(0);

  // 后退回来的（POP）：找这一条历史上次离开时记的位置；新点进来的没有
  const [back] = useState<ScrollMark | null>(() => {
    const m: ScrollMark | undefined = navType === 'POP' ? marks.get(location.key) : undefined;
    return m && m.topic === topicKey ? m : null;
  });
  /** 回到了记着的位置（这时链接里带的 turn/seq 不再跳一遍） */
  const cameBack = useRef<boolean>(false);
  /** 要回去的那条消息还没画出来（手机上只先画最近十几轮）：先让对话把它展开 */
  const [restoreSeq, setRestoreSeq] = useState<number | null>(null);
  const [jump, setJump] = useState<{ seq: number; id: number; at: string } | null>(null);
  const doneFor = useRef<string>('');

  // 话题切换时重置恢复态，避免同实例切话题复用旧 restored=true
  const prevTopicRef = useRef<string>(topicKey);
  if (prevTopicRef.current !== topicKey) {
    prevTopicRef.current = topicKey;
    restored.current = false;
    landedQuestionToken.current = null;
    cameBack.current = false;
    doneFor.current = '';
    clickAt.current = 0;
    ownUntilRef.current = 0;
    lastHeightRef.current = 0;
    lastClientHRef.current = 0;
  }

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

  const metrics = (el: HTMLElement): F.Metrics => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });

  /** 待答问题卡高度接近或超过滚动视口时首屏对齐问题卡顶部锚点并保留安全顶距；短问题卡返回 false 沿用滚底 */
  const landOnTallQuestion = useCallback((el: HTMLElement): boolean => {
    const panel: HTMLElement | null = el.querySelector<HTMLElement>('[data-question-anchor="1"]');
    if (!panel) return false;
    const token: string = panel.dataset.questionToken || '__open__';
    if (landedQuestionToken.current === token) return false;
    const panelRect: DOMRect = panel.getBoundingClientRect();
    const elRect: DOMRect = el.getBoundingClientRect();
    const target: number | null = F.tallQuestionLandingTop({
      panelTop: panelRect.top - elRect.top + el.scrollTop,
      panelHeight: panelRect.height,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    });
    if (target === null) return false;
    el.scrollTop = target;
    ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
    lastHeightRef.current = el.scrollHeight;
    lastClientHRef.current = el.clientHeight;
    fs.current = F.start(false, el.scrollTop);
    if (el.scrollTop > 0) fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    landedQuestionToken.current = token;
    return true;
  }, []);

  const pull = useCallback((): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current || !fs.current.follow) return;
    if (landOnTallQuestion(el)) return;
    const before: number = el.scrollTop;
    const targetTop: number = Math.max(0, el.scrollHeight - el.clientHeight);
    if (Math.abs(before - targetTop) > 1) {
      el.scrollTop = el.scrollHeight;
      ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
    }
    lastHeightRef.current = el.scrollHeight;
    lastClientHRef.current = el.clientHeight;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
  }, [landOnTallQuestion]);

  const syncLatest = useCallback((): void => {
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
  }, []);

  const unfollowAndSync = useCallback((): void => {
    const el: HTMLDivElement | null = box.current;
    fs.current = F.unfollow(fs.current);
    if (el) {
      fs.current = { ...fs.current, lastTop: el.scrollTop, ownTop: el.scrollTop };
      ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
      lastHeightRef.current = el.scrollHeight;
      lastClientHRef.current = el.clientHeight;
    }
    syncLatest();
  }, [syncLatest]);

  // 进入对话停在最新一轮；后退回来的回到离开时的位置；链接带 ?seq=/?turn= 时跳过首帧拉底，避免先跳底部空白 spacer 再回跳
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
        ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
        lastHeightRef.current = el.scrollHeight;
        lastClientHRef.current = el.clientHeight;
        fs.current = F.restored(el.scrollTop, metrics(el));
        syncLatest();
        return;
      }
    }
    if (wantSeq !== null) {
      restored.current = true;
      lastHeightRef.current = el.scrollHeight;
      lastClientHRef.current = el.clientHeight;
      fs.current = F.start(false, el.scrollTop);
      syncLatest();
      return;
    }
    restored.current = true;
    if (landOnTallQuestion(el)) {
      syncLatest();
      return;
    }
    el.scrollTop = el.scrollHeight;
    ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
    lastHeightRef.current = el.scrollHeight;
    lastClientHRef.current = el.clientHeight;
    fs.current = F.start(true, el.scrollTop);
    if (el.scrollTop > 0) fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, topicKey, restoreSeq, wantSeq]);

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
    window.clearTimeout(hlTimerRef.current);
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
    lastHeightRef.current = el.scrollHeight;
    lastClientHRef.current = el.clientHeight;
    const onResize = (): void => {
      const clientChanged: boolean = lastClientHRef.current > 0 && Math.abs(el.clientHeight - lastClientHRef.current) > 1;
      lastClientHRef.current = el.clientHeight;
      lastHeightRef.current = el.scrollHeight;
      if (!clientChanged && Date.now() - clickAt.current < 1000) fs.current = F.clickedResize(fs.current, metrics(el));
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

  // URL ?seq= / ?turn= 或 JumpRail 跳转：在 useLayoutEffect 同步落位，绘制前到位零白屏过冲
  useLayoutEffect(() => {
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
    window.clearTimeout(hlTimerRef.current);
    hlTimerRef.current = window.setTimeout(() => setHl(null), 3000);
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
    ownUntilRef.current = 0;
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
  const onPointerDown = (e?: React.PointerEvent): void => {
    touched();
    const target = e?.target instanceof Element ? e.target : null;
    if (e?.target === box.current) {
      // 直接点在滚动容器上（常见为拖原生滚动条）：立刻清除程序滚动令牌
      ownUntilRef.current = 0;
    }
    if (target && target.closest(FOLD_TOGGLE_SELECTOR) && !target.closest('[data-live="1"]')) {
      clickAt.current = Date.now();
    }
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
        const m = metrics(curEl);
        const ownActive: boolean = Date.now() <= ownUntilRef.current;
        const shrink: number = lastHeightRef.current > 0 ? lastHeightRef.current - m.height : 0;
        const heightShrunk: boolean =
          shrink > 1 &&
          fs.current.follow &&
          m.top < fs.current.lastTop &&
          (Math.abs((fs.current.lastTop - m.top) - shrink) <= 4 || F.distance(m) <= 2);
        lastHeightRef.current = m.height;
        lastClientHRef.current = m.client;
        apply(F.scrolled(fs.current, m, Date.now() - userAt.current < 800, { ownActive, heightShrunk }));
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
  }, [pull, syncLatest]);
  // 换窗/补更早轮次/过程区自动折叠前记下眼前锚点，提交后把同一视觉行放回原处。
  // 这次滚动是程序的（ownTop + 短期令牌），不改跟随，也不收起话题页的总览。
  const held = useRef<HeldAnchor | null>(null);
  const holdPlace = useCallback((anchor?: Element | { seq: number; offset: number } | null): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) {
      held.current = null;
      return;
    }
    if (anchor && typeof anchor === 'object' && 'seq' in anchor && 'offset' in anchor) {
      held.current = { kind: 'seq', seq: anchor.seq, offset: anchor.offset };
      return;
    }
    if (anchor instanceof Element && anchor.isConnected && el.contains(anchor)) {
      held.current = { kind: 'el', el: anchor, offset: anchor.getBoundingClientRect().top - el.getBoundingClientRect().top };
      return;
    }
    const top = topVisible(el);
    held.current = top ? { kind: 'seq', ...top } : null;
  }, []);
  const restorePlace = useCallback((): boolean => {
    const el: HTMLDivElement | null = box.current;
    const h = held.current;
    held.current = null;
    if (!el || !h) return false;
    const node: Element | null =
      h.kind === 'el'
        ? (h.el.isConnected && el.contains(h.el) ? h.el : null)
        : el.querySelector(`[data-seq="${h.seq}"]`);
    if (!node) return false;
    const before: number = el.scrollTop;
    const delta: number = node.getBoundingClientRect().top - el.getBoundingClientRect().top - h.offset;
    if (Math.abs(delta) < 0.5) return false;
    el.scrollTop = Math.max(0, before + delta);
    ownUntilRef.current = Date.now() + OWN_SCROLL_TOKEN_MS;
    lastHeightRef.current = el.scrollHeight;
    lastClientHRef.current = el.clientHeight;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
    syncLatest();
    return true;
  }, [syncLatest]);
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
    pull,
  };
}
