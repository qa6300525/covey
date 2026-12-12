import React, { useEffect } from 'react';
import type { SayDelivery } from '@shared/api.interface';
import { enterAction, lineBreak, listEnter, listIndent, type TextEdit } from './composerText';
import type { ComposerRoute } from './Composer';
import { usePaneFocused } from './PaneContext';

/**
 * 输入框的按键：Enter 发送、⌘/Ctrl+Enter 按需排到下一轮、Shift+Enter 换行，列表里续下一项、Tab 缩进；
 * 放大时 Esc 收回。
 */
export function useComposerKeys({ big, setBig, route, sendOnEnter, modQueue = false, submit, caret, change, fromShown, onUpArrowRecall }: {
  big: boolean;
  setBig: (v: boolean) => void;
  route?: ComposerRoute | null;
  sendOnEnter: boolean;
  modQueue?: boolean;
  submit: (delivery?: SayDelivery) => void;
  caret: React.MutableRefObject<{ start: number; end: number } | null>;
  change: (v: string) => void;
  fromShown: (v: string) => string;
  /** 空输入框且无浮层时按 ↑ 拉回最新失败/排队/刚停的用户消息 */
  onUpArrowRecall?: () => boolean;
}): (e: React.KeyboardEvent<HTMLTextAreaElement>) => void {
  const paneFocused: boolean = usePaneFocused();
  // 放大时 Esc 收回：仅当前聚焦窗格生效，避免影响其他分屏窗格
  useEffect(() => {
    if (!big || !paneFocused) return undefined;
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) setBig(false);
    };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [big, paneFocused, setBig]);
  const apply = (r: TextEdit | null, e: React.KeyboardEvent): boolean => {
    if (!r) return false;
    e.preventDefault();
    caret.current = { start: r.start, end: r.end };
    change(fromShown(r.value));
    return true;
  };
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (route?.keys && route.keys(e)) return;
    const el: HTMLTextAreaElement = e.currentTarget;
    if (
      e.key === 'ArrowUp'
      && paneFocused
      && !big
      && !e.shiftKey
      && !e.ctrlKey
      && !e.metaKey
      && !e.altKey
      && !el.value.trim()
      && onUpArrowRecall?.()
    ) {
      e.preventDefault();
      return;
    }
    if (e.key === 'Tab' && !e.altKey && !e.metaKey && !e.ctrlKey) {
      apply(listIndent(el.value, el.selectionStart, el.selectionEnd, e.shiftKey), e);
      return;
    }
    const act = enterAction({ key: e.key, shiftKey: e.shiftKey, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey, keyCode: e.keyCode }, sendOnEnter, modQueue);
    if (act === 'send' || act === 'queue') {
      e.preventDefault();
      submit(act === 'queue' ? 'queue' : 'steer');
      return;
    }
    if (act !== 'break') return;
    // 换行：列表项里续下一项；Ctrl / ⌘ / Alt + Enter 浏览器自己不换，替它换；Enter、Shift+Enter 交给浏览器
    if (apply(listEnter(el.value, el.selectionStart, el.selectionEnd), e)) return;
    if (e.ctrlKey || e.metaKey || e.altKey) apply(lineBreak(el.value, el.selectionStart, el.selectionEnd), e);
  };
  return onKeyDown;
}
