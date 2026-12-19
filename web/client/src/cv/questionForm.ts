/**
 * W51 FEAT-028：纯网页版问题卡键盘提速、鼠标/键盘焦点区分、按推荐一键提交与弹层 Esc 门控纯逻辑模块。
 * - 与既有 questionWait.ts（UI-B1 / UP-14）互补，不破坏其任何导出；
 * - 严格门控中文 IME（isComposing / keyCode 229 / composing）、输入框焦点与弹层/模态框；
 * - 按推荐一键提交严格要求后端显式下发 must_owner === false 且非幕僚长 question.steward 题。
 */
import type { AnswerPayload, QuestionItem, QuestionOption, QuestionView, SayFile } from '@shared/api.interface';
import {
  buildAnswerSubmitPayload,
  isQuestionItemAnswered,
  NONE_CHOICE,
  type QuestionChoice,
} from './questionWait';

export const RECOMMENDED_RE = /[（(]?推荐[）)]?/u;

export const isRecommendedLabel = (label: string): boolean => RECOMMENDED_RE.test(label);

/**
 * 返回一道题可用于“其余按推荐提交”的推荐选项：
 * - 严格要求后端显式标出 must_owner === false（排除一档高危、审批元数据、owner_asked、敏感题、幕僚长题及旧版未下发标记的后端）；
 * - 单选必须恰好有 1 个推荐项；多选需至少有 1 个推荐项；自由回答题返回空。
 */
export function recommendedOptionsOf(q: QuestionItem): QuestionOption[] {
  if (q.must_owner !== false || !q.options.length) return [];
  const marked: QuestionOption[] = q.options.filter((o: QuestionOption) => isRecommendedLabel(o.label));
  if (!marked.length) return [];
  if (q.multiple) return marked;
  return marked.length === 1 ? marked : [];
}

export interface RemainingRecommendState {
  /** 多题且存在至少 1 道未答题，且非幕僚长题、全部未答题均非 must_owner 且有明确推荐项 */
  eligible: boolean;
  /** 将被按推荐自动填入的未答题数 */
  count: number;
  /** 是否因存在未答的一档高危 / owner_asked / 幕僚长 / 未标安全题而被阻止 */
  blockedByMustOwner: boolean;
}

/** 计算多题卡「其余按推荐提交」资格与剩余题数 */
export function remainingRecommendState(
  items: readonly QuestionItem[],
  choiceOf: (q: QuestionItem) => QuestionChoice,
  opts: { steward?: boolean } = {},
): RemainingRecommendState {
  if (items.length <= 1) return { eligible: false, count: 0, blockedByMustOwner: false };
  const unanswered: QuestionItem[] = items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choiceOf(q)));
  if (!unanswered.length) return { eligible: false, count: 0, blockedByMustOwner: false };
  if (opts.steward) {
    return { eligible: false, count: unanswered.length, blockedByMustOwner: true };
  }
  const blockedByMustOwner: boolean = unanswered.some((q: QuestionItem) => q.must_owner !== false);
  const eligible: boolean = !blockedByMustOwner && unanswered.every((q: QuestionItem) => recommendedOptionsOf(q).length > 0);
  return { eligible, count: unanswered.length, blockedByMustOwner };
}

/** 构造多题卡「其余按推荐提交」的 outbox answer 载荷：保留已答题目，其余安全未答题按推荐项填入；不满足资格时返回 null */
export function buildRestRecommendedPayload(
  question: Pick<QuestionView, 'token' | 'questions' | 'steward'>,
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  files: readonly SayFile[] = [],
): AnswerPayload | null {
  const state: RemainingRecommendState = remainingRecommendState(question.questions, choiceOf, {
    steward: Boolean(question.steward),
  });
  if (!state.eligible) return null;
  const filledChoice = (q: QuestionItem): QuestionChoice => {
    const cur: QuestionChoice = choiceOf(q);
    if (isQuestionItemAnswered(q, cur)) return cur;
    const rec: QuestionOption[] = recommendedOptionsOf(q);
    return { ...NONE_CHOICE, picked: rec.map((o: QuestionOption) => o.label) };
  };
  return buildAnswerSubmitPayload(question, filledChoice, note, files);
}

export interface QuestionHotkeyEvent {
  key: string;
  shiftKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
  defaultPrevented?: boolean;
}

export interface QuestionHotkeyState {
  active: boolean;
  editable: boolean;
  modalOpen: boolean;
  interactiveFocused: boolean;
  composing?: boolean;
  totalQ: number;
  stepIdx: number;
  showAll: boolean;
  currentOptionCount: number;
  currentSkipped: boolean;
}

export type QuestionHotkeyAction =
  | { kind: 'pick'; optionIndex: number }
  | { kind: 'next' }
  | { kind: 'submit' }
  | { kind: 'skip'; advance: boolean };

export const CARD_INTERACTIVE_SELECTOR =
  'a[href], button, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="switch"], [role="checkbox"], [role="radio"]';

export const OPEN_POPOVER_SELECTOR =
  'dialog[open], .q-more-pop, .q-more-confirm, .cfg-pop, .cv-q-lb, .sf-theme-pop, [data-cv-picker-pop], [role="dialog"], [role="alertdialog"], [role="menu"]';

export interface PointerFocusNode {
  closest?: (selector: string) => PointerFocusNode | null;
  contains?: (other: unknown) => boolean;
}

export interface CardPointerFocusTracker {
  markPointerTarget: (target: unknown) => void;
  onFocusIn: (target: unknown) => void;
  onFocusOut: (target: unknown, relatedTarget: unknown) => void;
  clear: () => void;
  isInteractiveKeyboardFocus: (activeEl: PointerFocusNode | null, cardEl: PointerFocusNode | null) => boolean;
}

/**
 * 追踪问题卡内按钮的焦点来源（不用 :focus-visible，Chromium 下鼠标点过的按钮一按键也会命中）：
 * - pointerdown 命中卡内按钮时记为鼠标焦点，按 Enter 继续走快捷键（下一题或提交）；
 * - 按 Tab、焦点移到别处或程序聚焦别的按钮时清掉标记，键盘 Tab 过去的焦点按 Enter 交还原生点击；
 * - 切走窗口或标签页时 focusout 没有 relatedTarget，不算移走，切回来按 Enter 照常走快捷键。
 */
export function createCardPointerFocusTracker(): CardPointerFocusTracker {
  let marked: PointerFocusNode | null = null;
  const asNode = (v: unknown): PointerFocusNode | null =>
    v && typeof v === 'object' ? (v as PointerFocusNode) : null;
  const contains = (parent: PointerFocusNode | null, child: unknown): boolean => {
    if (!parent || !child) return false;
    if (parent === child) return true;
    return typeof parent.contains === 'function' ? parent.contains(child) : false;
  };
  return {
    markPointerTarget(target: unknown): void {
      const node = asNode(target);
      marked = node && typeof node.closest === 'function' ? node.closest(CARD_INTERACTIVE_SELECTOR) : null;
    },
    onFocusIn(target: unknown): void {
      if (!marked) return;
      if (!contains(marked, target)) marked = null;
    },
    onFocusOut(target: unknown, relatedTarget: unknown): void {
      if (!marked) return;
      if (relatedTarget && contains(marked, target) && !contains(marked, relatedTarget)) marked = null;
    },
    clear(): void {
      marked = null;
    },
    isInteractiveKeyboardFocus(activeEl: PointerFocusNode | null, cardEl: PointerFocusNode | null): boolean {
      const activeInteractive: PointerFocusNode | null =
        activeEl && typeof activeEl.closest === 'function' ? activeEl.closest(CARD_INTERACTIVE_SELECTOR) : null;
      if (!activeInteractive) return false;
      const fromCardPointer: boolean = Boolean(
        marked
        && activeInteractive === marked
        && contains(cardEl, activeInteractive),
      );
      return !fromCardPointer;
    },
  };
}

/**
 * 网页问题卡无修饰键快捷键分发（仅桌面端且焦点不在输入框/文本域/可编辑区与弹窗/弹层内时生效）：
 * - 1~9：选中当前题对应选项；
 * - Enter：多题逐题模式非末题切下一题，否则提交回答（键盘 Tab 聚焦交互控件时不劫持，鼠标点选留下的卡内焦点照常走快捷键）；
 * - Esc：跳过当前题（多题逐题非末题自动切下一题）。
 */
export function questionHotkeyAction(
  e: QuestionHotkeyEvent,
  state: QuestionHotkeyState,
): QuestionHotkeyAction | null {
  if (!state.active || state.totalQ <= 0) return null;
  if (e.defaultPrevented || state.composing || e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (state.editable || state.modalOpen) return null;

  if (e.key >= '1' && e.key <= '9') {
    const optionIndex: number = Number(e.key) - 1;
    if (optionIndex >= state.currentOptionCount) return null;
    return { kind: 'pick', optionIndex };
  }
  if (e.key === 'Enter') {
    if (state.interactiveFocused) return null;
    if (state.totalQ > 1 && !state.showAll && state.stepIdx < state.totalQ - 1) {
      return { kind: 'next' };
    }
    return { kind: 'submit' };
  }
  if (e.key === 'Escape') {
    const canAdvance: boolean = state.totalQ > 1 && !state.showAll && state.stepIdx < state.totalQ - 1;
    return { kind: 'skip', advance: canAdvance && !state.currentSkipped };
  }
  return null;
}

/** 判断目标节点是否处于可编辑输入态（input/textarea/select/contentEditable/role=textbox） */
export function isEditableTarget(target: unknown): boolean {
  if (!target || typeof target !== 'object') return false;
  const el = target as {
    tagName?: string;
    isContentEditable?: boolean;
    getAttribute?: (name: string) => string | null;
    closest?: (selector: string) => unknown;
  };
  const tag: string = typeof el.tagName === 'string' ? el.tagName.toUpperCase() : '';
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (el.isContentEditable) return true;
  const ce: string | null = typeof el.getAttribute === 'function' ? el.getAttribute('contenteditable') : null;
  if (ce === '' || ce === 'true' || ce === 'plaintext-only') return true;
  if (typeof el.closest === 'function') {
    return Boolean(el.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [contenteditable="plaintext-only"], [role="textbox"]'));
  }
  return false;
}

/** 判断当前页面是否打开了模态弹窗、搜索面板、换配置弹层或卡片更多菜单 */
export function isModalOrPopoverOpen(doc?: Document | null, target?: unknown): boolean {
  const t = target as { closest?: (selector: string) => unknown } | null | undefined;
  if (t && typeof t.closest === 'function') {
    if (t.closest('dialog[open], [role="dialog"], [role="alertdialog"], [role="menu"], .cfg-pop, .q-more-pop, .q-more-confirm, .cv-q-lb, .sf-theme-pop')) {
      return true;
    }
  }
  if (!doc || typeof doc.querySelectorAll !== 'function') return false;
  const nodes = Array.from(doc.querySelectorAll(OPEN_POPOVER_SELECTOR));
  return nodes.some((el: Element) => {
    if (el.closest('[hidden], [aria-hidden="true"], [data-state="closed"]')) return false;
    if (typeof el.getClientRects === 'function') return el.getClientRects().length > 0;
    return true;
  });
}

/**
 * 统一的弹层关闭监听：
 * - 外部点击关闭；
 * - 捕获阶段拦截 Esc（防 IME 误关），并调用 preventDefault + stopPropagation，绝不让同一次 Esc 外泄误触问题卡跳过。
 */
export function watchPopDismiss(opts: {
  triggerRef?: { current: Element | null };
  popRef?: { current: Element | null };
  ignoreSelector?: string;
  onClose: () => void;
  isActive?: () => boolean;
}): () => void {
  const onDown = (e: PointerEvent): void => {
    if (opts.isActive && !opts.isActive()) return;
    const target = e.target as Element | null;
    if (!target) return;
    if (opts.ignoreSelector && typeof target.closest === 'function' && target.closest(opts.ignoreSelector)) return;
    if (opts.popRef?.current && opts.popRef.current.contains(target as Node)) return;
    if (opts.triggerRef?.current && opts.triggerRef.current.contains(target as Node)) return;
    opts.onClose();
  };
  const onKey = (e: KeyboardEvent): void => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key !== 'Escape') return;
    if (opts.isActive && !opts.isActive()) return;
    e.preventDefault();
    e.stopPropagation();
    opts.onClose();
  };
  document.addEventListener('pointerdown', onDown, true);
  document.addEventListener('keydown', onKey, true);
  return () => {
    document.removeEventListener('pointerdown', onDown, true);
    document.removeEventListener('keydown', onKey, true);
  };
}
