/* 双版本回复切换 Hook 与轻切换条：
 * - 按单条消息经 FoldScope 记忆切换状态，未手动切过时随桌面/手机默认自动对齐；
 * - 点击切换前通知对话区取消自动滚底，并在提交后同帧按切换条相对滚动区顶缘的位移补齐 scrollTop，避免页面跳动。 */
import React, { useCallback, useLayoutEffect, useMemo, useRef } from 'react';
import { ArrowLeftRight } from 'lucide-react';
import type { TurnView } from '@shared/api.interface';
import { useFold } from './foldMemory';
import {
  replyVariantFoldKey,
  resolveReplyVariant,
  type ReplyVariantMode,
  type ResolvedReplyVariant,
} from './replyVariant';
import './reply-variant.css';

export interface ReplyVariantState extends ResolvedReplyVariant {
  /** 供 AnswerFoot 复制当前正在查看的版本 */
  copySpec: { text: string; label: string };
  /** 写入本条消息的手动切换选择（true = 简版，false = 完整原稿） */
  setShowPlain: (next: boolean) => void;
}

export function useReplyVariant(
  turn: Pick<TurnView, 'key' | 'seq' | 'body' | 'plain_body'>,
  desktop: boolean,
): ReplyVariantState {
  const { body, plain_body } = turn;
  const [showPlain, setShowPlain] = useFold(replyVariantFoldKey(turn), !desktop);
  const resolved: ResolvedReplyVariant = useMemo(
    () => resolveReplyVariant({ body, plain_body }, desktop, showPlain),
    [body, plain_body, desktop, showPlain],
  );
  const copySpec = useMemo(
    () => ({ text: resolved.activeBody, label: resolved.copyLabel }),
    [resolved.activeBody, resolved.copyLabel],
  );
  return { ...resolved, copySpec, setShowPlain };
}

export const ReplyVariantBar: React.FC<{
  mode: ReplyVariantMode;
  modeLabel: string;
  switchLabel: string;
  onSwitch: (nextPlain: boolean) => void;
}> = React.memo(function ReplyVariantBar({ mode, modeLabel, switchLabel, onSwitch }) {
  const barRef = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<{ feed: HTMLElement; offsetTop: number } | null>(null);

  useLayoutEffect(() => {
    const snap = anchorRef.current;
    anchorRef.current = null;
    const bar: HTMLDivElement | null = barRef.current;
    if (!snap || !bar || !snap.feed.isConnected) return;
    const nextTop: number = bar.getBoundingClientRect().top - snap.feed.getBoundingClientRect().top;
    const delta: number = nextTop - snap.offsetTop;
    if (Math.abs(delta) >= 0.5) {
      snap.feed.scrollTop += delta;
    }
  }, [mode]);

  const handleClick = useCallback((e: React.MouseEvent<HTMLButtonElement>): void => {
    const bar: HTMLDivElement | null = barRef.current;
    const feed: HTMLElement | null = bar?.closest<HTMLElement>('.feed') ?? null;
    if (bar && feed) {
      anchorRef.current = {
        feed,
        offsetTop: bar.getBoundingClientRect().top - feed.getBoundingClientRect().top,
      };
    }
    e.currentTarget.dispatchEvent(new CustomEvent('covey:feed-unfollow', { bubbles: true }));
    onSwitch(mode !== 'plain');
  }, [mode, onSwitch]);

  const isPlain: boolean = mode === 'plain';
  return (
    <div
      ref={barRef}
      className={`rv-bar ${isPlain ? 'is-plain' : 'is-full'}`}
      data-testid="reply-variant-bar"
      data-variant={mode}
    >
      <span className="rv-label">
        {isPlain ? <span className="rv-dot" aria-hidden="true" /> : null}
        <span>{modeLabel}</span>
      </span>
      <button
        type="button"
        className="rv-toggle short"
        data-testid="reply-variant-toggle"
        aria-label={isPlain ? '切换到原稿' : '切换到简版'}
        title={isPlain ? '切换到原稿' : '切换到简版'}
        onClick={handleClick}
      >
        <span className="rv-toggle-in">
          <ArrowLeftRight aria-hidden="true" />
          <span>{switchLabel}</span>
        </span>
      </button>
    </div>
  );
});
