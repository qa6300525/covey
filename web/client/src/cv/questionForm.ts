import type { QuestionItem, QuestionView, SayFile } from '@shared/api.interface';
import { opWords } from './opWords';

/** 支持问题卡附件的最低后端数据约定版本 */
export const ANSWER_FILES_CONTRACT = 100;

/** 当前连接的 Covey 是否支持问题卡内上传与提交附件 */
export function questionAttachmentsSupported(webContract: number | null | undefined): boolean {
  return typeof webContract === 'number' && webContract >= ANSWER_FILES_CONTRACT;
}

/** 问题卡草稿附件槽键：按话题与题卡 token 隔离，整卡共享同一份附件列表 */
export function questionAttKey(topicKey: string, token: string): string {
  const tk: string = topicKey.trim();
  const tok: string = token.trim();
  return tk && tok ? `q:${tk}:${tok}` : '';
}

/** 一道题的回答：选项原文（多选是列表）、自己写的字，或 {skip: true}（不回答此题） */
export type AnswerValue = string | string[] | { skip: true };

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
export interface QuestionChoice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}

export const NONE_CHOICE: QuestionChoice = { picked: [], typed: '', skip: false, other: false };

/** 问题卡提交时可携带的附件（新上传文件与历史复用图片） */
export interface AnswerMedia {
  files?: readonly SayFile[];
  reuseImages?: readonly string[];
}

export const isFreeQuestion = (q: QuestionItem): boolean => q.options.length === 0;

export function hasAnswerMedia(media?: AnswerMedia): boolean {
  return Boolean((media?.files && media.files.length > 0) || (media?.reuseImages && media.reuseImages.length > 0));
}

/** 将已上传文件与复用图片拼成与后端一致的附件摘要（如“附件：图片 1 张、文件 2 个”） */
export function attachmentSummaryLine(
  files?: readonly Pick<SayFile, 'mime'>[],
  reuseImages?: readonly string[],
): string {
  let images = reuseImages?.length ?? 0;
  let docs = 0;
  for (const f of files ?? []) {
    if ((f.mime || '').startsWith('image/')) images += 1;
    else docs += 1;
  }
  const parts: string[] = [];
  if (images > 0) parts.push(`图片 ${images} 张`);
  if (docs > 0) parts.push(`文件 ${docs} 个`);
  return parts.length ? `附件：${parts.join('、')}` : '';
}

/** 判断一道题是否已作答；单题模式下若卡内自由输入框未展开则认补充说明，展开时仅认输入框内容或纯附件 */
export function isQuestionItemAnswered(
  q: QuestionItem,
  c: QuestionChoice,
  opts: { single?: boolean; text?: string; hasMedia?: boolean } = {},
): boolean {
  if (c.skip || c.picked.length > 0) return true;
  if (c.typed.trim().length > 0) return true;
  if (opts.single) {
    const singleEditorOpen: boolean = !c.skip && (isFreeQuestion(q) || c.other);
    if (!singleEditorOpen && (opts.text ?? '').trim().length > 0) return true;
    if (opts.hasMedia) return true;
  }
  return false;
}

/** 切换某道题的“都不合适，自己写”态：单题切入时将已有补充说明迁入自由输入框并清空隐藏说明 */
export function nextWriteOwnState(
  items: readonly QuestionItem[],
  choices: Record<string, QuestionChoice>,
  note: string,
  q: QuestionItem,
): { choices: Record<string, QuestionChoice>; note: string } {
  const prev: QuestionChoice = choices[q.id] ?? NONE_CHOICE;
  if (prev.other) {
    return { choices: { ...choices, [q.id]: NONE_CHOICE }, note };
  }
  if (items.length === 1 && note.length > 0) {
    return {
      choices: { ...choices, [q.id]: { ...NONE_CHOICE, other: true, typed: note.trim() ? note : '' } },
      note: '',
    };
  }
  return { choices: { ...choices, [q.id]: { ...NONE_CHOICE, other: true } }, note };
}

/** 判断整张问题卡当前能否提交回答 */
export function isQuestionFormComplete(
  items: readonly QuestionItem[],
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  opts: { hasMedia?: boolean; attsReady?: boolean } = {},
): boolean {
  if (!items.length) return false;
  if (opts.attsReady === false) return false;
  const trimmedNote: string = note.trim();
  const hasMedia = Boolean(opts.hasMedia);
  if (items.length === 1) {
    return isQuestionItemAnswered(items[0], choiceOf(items[0]), {
      single: true,
      text: trimmedNote,
      hasMedia,
    });
  }
  const missing: number = items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choiceOf(q))).length;
  return missing === 0 || trimmedNote.length > 0;
}

/** 多题场景下“跳过题目，只发补充说明”是否可直接提交（写了补充说明或附带已完成附件均可） */
export function canSubmitSkipAll(
  note: string,
  opts: { hasMedia?: boolean; attsReady?: boolean } = {},
): boolean {
  if (opts.attsReady === false) return false;
  return note.trim().length > 0 || Boolean(opts.hasMedia);
}

function mediaPayloadFields(media?: AnswerMedia): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (media?.files?.length) out.files = [...media.files];
  if (media?.reuseImages?.length) out.reuse_images = [...media.reuseImages];
  return out;
}

function choiceAnswerValue(q: QuestionItem, c: QuestionChoice): AnswerValue {
  if (c.skip) return { skip: true };
  if (!c.picked.length) return c.typed.trim();
  return q.multiple ? c.picked : c.picked[0];
}

/**
 * 构造“提交回答”的 outbox answer 载荷：
 * - 单题纯附件提交时 answers 传 {}（绝不写空串），由后端按单题附件作答处理；
 * - 单题自由作答或“都不合适，自己写”时，文字写入 answers[q.id]，补充说明置空；
 * - 单题已选选项或勾选不回答时，补充说明走 note；
 * - 多题写了补充说明且全部题目均跳过时，传 skip: true 与 answers: {}。
 */
export function buildAnswerSubmitPayload(
  question: QuestionView,
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  const items: QuestionItem[] = question.questions;
  const trimmedNote: string = note.trim();
  const mediaPart = mediaPayloadFields(media);
  const single: boolean = items.length === 1;

  if (single) {
    const q: QuestionItem = items[0];
    const c: QuestionChoice = choiceOf(q);
    if (!c.skip && !c.picked.length) {
      const singleEditorOpen: boolean = isFreeQuestion(q) || c.other;
      const written: string = c.typed.trim() || (singleEditorOpen ? '' : trimmedNote);
      const answers: Record<string, AnswerValue> = written ? { [q.id]: written } : {};
      return { token: question.token, answers, note: '', ...mediaPart };
    }
    return {
      token: question.token,
      answers: { [q.id]: choiceAnswerValue(q, c) },
      note: trimmedNote,
      ...mediaPart,
    };
  }

  const answers: Record<string, AnswerValue> = {};
  for (const q of items) {
    const c: QuestionChoice = choiceOf(q);
    answers[q.id] = isQuestionItemAnswered(q, c) ? choiceAnswerValue(q, c) : { skip: true };
  }
  const allSkipped: boolean = items.every((q: QuestionItem) => {
    const v: AnswerValue = answers[q.id];
    return typeof v === 'object' && !Array.isArray(v) && v.skip === true;
  });
  if (allSkipped && (trimmedNote.length > 0 || hasAnswerMedia(media))) {
    return { token: question.token, skip: true, answers: {}, note: trimmedNote, ...mediaPart };
  }
  return { token: question.token, answers, note: trimmedNote, ...mediaPart };
}

/** 构造“跳过全部题目，只发补充说明 / 附件”的 outbox answer 载荷（answers 传 {}） */
export function buildSkipAllPayload(
  question: QuestionView,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  return {
    token: question.token,
    skip: true,
    answers: {},
    note: note.trim(),
    ...mediaPayloadFields(media),
  };
}

/** 构造一键“交给你定”的 outbox answer 载荷（可携带可选补充说明与附件） */
export function buildDelegatePayload(
  question: QuestionView,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  return {
    token: question.token,
    delegate: true,
    note: note.trim(),
    ...mediaPayloadFields(media),
  };
}

export interface QuestionEditorKeyEvent {
  key: string;
  shiftKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
}

/**
 * 卡内输入框 Enter 键分发：
 * - 输入法组字期间（isComposing / keyCode 229）绝不误提交；
 * - 手机或触控端按 Enter 一律换行，由按钮提交；
 * - 桌面端 ⌘/Ctrl+Enter 随时提交，Shift+Enter 换行；
 * - 桌面端未放大且单行时 Enter 提交，多行或放大态 Enter 换行。
 */
export function questionEditorEnterAction(
  e: QuestionEditorKeyEvent,
  opts: { desktop: boolean; expanded: boolean; multiLine: boolean },
): 'submit' | 'break' | null {
  if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return null;
  if (!opts.desktop) return 'break';
  const modOnly: boolean = (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey;
  if (modOnly) return 'submit';
  const plain: boolean = !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey;
  if (plain && !opts.expanded && !opts.multiLine) return 'submit';
  return 'break';
}

/** 问题卡“已发出，等 Covey 处理…”状态行：等待超过 3 秒后逐秒显示已等时长 */
export function formatAnswerWaitLine(elapsedSec: number): string {
  const sec: number = Number.isFinite(elapsedSec) ? Math.floor(elapsedSec) : 0;
  if (sec <= 3) return opWords('waiting');
  if (sec < 60) return `${opWords('waiting')}（已等 ${sec} 秒）`;
  if (sec < 3600) {
    const min: number = Math.floor(sec / 60);
    const rem: number = sec % 60;
    return rem > 0
      ? `${opWords('waiting')}（已等 ${min} 分 ${rem} 秒）`
      : `${opWords('waiting')}（已等 ${min} 分钟）`;
  }
  const hr: number = Math.floor(sec / 3600);
  const remMin: number = Math.floor((sec % 3600) / 60);
  return remMin > 0
    ? `${opWords('waiting')}（已等 ${hr} 小时 ${remMin} 分钟）`
    : `${opWords('waiting')}（已等 ${hr} 小时）`;
}
