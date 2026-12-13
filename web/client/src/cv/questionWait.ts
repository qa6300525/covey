/**
 * UP-14（纯前端）+ UI-B1（问题卡全面升级与零 SQL 跨节点附图）纯逻辑模块：
 * - UP-14：formatQuestionPending（标题栏已等时长）、formatAnswerWaitLine（提交等待超 3 秒逐秒计时）。
 * - UI-B1：多题步进与 180ms 自动跳下题（输入中禁跳）、零 SQL 附图键与 T246 跨节点路由解析、
 *   纯附图提交载荷构造、幂等草稿指纹（同键重试不重复落附件）、提交失败回弹与快捷键判定。
 */
import type { AnswerPayload, QuestionItem, QuestionView, SayFile } from '@shared/api.interface';
import { opWords } from './opWords';

export const ANSWER_WAIT_SHOW_AFTER_SEC = 3;
export const AUTO_ADVANCE_DELAY_MS = 180;
export const FAILURE_REOPEN_TIMEOUT_MS = 3000;

export function formatQuestionPending(askedAtSec: number | null | undefined, nowSec: number): string {
  if (askedAtSec === null || askedAtSec === undefined || !Number.isFinite(askedAtSec) || askedAtSec <= 0) return '';
  if (!Number.isFinite(nowSec)) return '';
  const elapsed: number = Math.max(0, Math.floor(nowSec - askedAtSec));
  if (elapsed < 60) return '已等不到 1 分钟';
  if (elapsed < 3600) return `已等 ${Math.floor(elapsed / 60)} 分钟`;
  if (elapsed < 86400) {
    const h: number = Math.floor(elapsed / 3600);
    const m: number = Math.floor((elapsed % 3600) / 60);
    return m > 0 ? `已等 ${h} 小时 ${m} 分` : `已等 ${h} 小时`;
  }
  const d: number = Math.floor(elapsed / 86400);
  const h: number = Math.floor((elapsed % 86400) / 3600);
  return h > 0 ? `已等 ${d} 天 ${h} 小时` : `已等 ${d} 天`;
}

export function formatAnswerWaitLine(elapsedSec: number): string {
  const sec: number = Number.isFinite(elapsedSec) ? Math.max(0, Math.floor(elapsedSec)) : 0;
  if (sec <= ANSWER_WAIT_SHOW_AFTER_SEC) return opWords('waiting');
  if (sec < 60) return `${opWords('waiting')}（已等 ${sec} 秒）`;
  const min: number = Math.floor(sec / 60);
  const rem: number = sec % 60;
  return rem > 0
    ? `${opWords('waiting')}（已等 ${min} 分 ${rem} 秒）`
    : `${opWords('waiting')}（已等 ${min} 分钟）`;
}

/** 一道题的回答：选项原文（多选是列表）、自己写的字，或 {skip: true}（不回答此题，Covey v20） */
export type AnswerValue = string | string[] | { skip: true };

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
export interface QuestionChoice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}

export const NONE_CHOICE: QuestionChoice = { picked: [], typed: '', skip: false, other: false };

export const isFreeQuestion = (q: QuestionItem): boolean => q.options.length === 0;

/** 问题卡附件上传目标节点解析（T246）：优先读运行期 topic→peer 映射，缺失时兜底 topic.node，主节点返回 undefined */
export function resolveQuestionUploadPeer(
  topicKey: string,
  topicNode?: string | null,
  lookupPeer?: (key: string) => string | undefined,
): string | undefined {
  const key: string = topicKey.trim();
  const mapped: string | undefined = key && lookupPeer ? lookupPeer(key) : undefined;
  if (mapped && mapped.trim()) return mapped.trim();
  const node: string = (topicNode ?? '').trim();
  if (!node) return undefined;
  return node.startsWith('node:') ? node : `node:${node}`;
}

/** 问题卡草稿附件槽键：按话题、题卡 token 与目标节点隔离，避免多题卡或跨节点串台 */
export function questionAttKey(topicKey: string, token: string, peerUrl?: string): string {
  const tk: string = topicKey.trim();
  const tok: string = token.trim();
  if (!tk || !tok) return '';
  const base = `q:${tk}:${tok}`;
  return peerUrl && peerUrl.trim() ? `${base}::${peerUrl.trim()}` : base;
}

/** 判断一道题是否已处理：单题模式下也认卡内补充字或纯附件 */
export function isQuestionItemAnswered(
  q: QuestionItem,
  c: QuestionChoice,
  opts: { single?: boolean; text?: string; hasFiles?: boolean } = {},
): boolean {
  if (c.skip || c.picked.length > 0) return true;
  if (c.typed.trim().length > 0) return true;
  if (opts.single) {
    if ((opts.text ?? '').trim().length > 0) return true;
    if (opts.hasFiles) return true;
  }
  return false;
}

/** 判断整张问题卡当前能否提交回答（附件上传中或有失败项时不可提交） */
export function isQuestionFormComplete(
  items: readonly QuestionItem[],
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  opts: { hasFiles?: boolean; attsReady?: boolean } = {},
): boolean {
  if (!items.length) return false;
  if (opts.attsReady === false) return false;
  const trimmedNote: string = note.trim();
  const hasFiles = Boolean(opts.hasFiles);
  if (items.length === 1) {
    return isQuestionItemAnswered(items[0], choiceOf(items[0]), {
      single: true,
      text: trimmedNote,
      hasFiles,
    });
  }
  const missing: number = items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choiceOf(q))).length;
  return missing === 0 || trimmedNote.length > 0 || hasFiles;
}

/** 多题场景“跳过全部，只发补充说明/附件”是否可提交 */
export function canSubmitSkipAll(
  note: string,
  opts: { hasFiles?: boolean; attsReady?: boolean } = {},
): boolean {
  if (opts.attsReady === false) return false;
  return note.trim().length > 0 || Boolean(opts.hasFiles);
}

function choiceAnswerValue(q: QuestionItem, c: QuestionChoice): AnswerValue {
  if (c.skip) return { skip: true };
  if (!c.picked.length) return c.typed.trim();
  return q.multiple ? c.picked : c.picked[0];
}

/**
 * 构造“提交回答”的 outbox answer 载荷（零 SQL 复用 files 字段）：
 * - 单题纯附图无字提交时 answers 传 {}（不写空串），由后端按单题附件作答落 incoming_media；
 * - 单题“都不合适，自己写”或自由题把文字写入 answers[q.id]，避免与补充说明重复；
 * - 多题写了补充说明或附带附件时，未处理题显式记为 { skip: true }。
 */
export function buildAnswerSubmitPayload(
  question: Pick<QuestionView, 'token' | 'questions'>,
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  files: readonly SayFile[] = [],
): AnswerPayload {
  const items: readonly QuestionItem[] = question.questions;
  const trimmedNote: string = note.trim();
  const filePart: { files?: SayFile[] } = files.length ? { files: [...files] } : {};

  if (items.length === 1) {
    const q: QuestionItem = items[0];
    const c: QuestionChoice = choiceOf(q);
    if (!c.skip && !c.picked.length) {
      const written: string = c.typed.trim() || trimmedNote;
      const answers: Record<string, AnswerValue> = written ? { [q.id]: written } : {};
      return { token: question.token, answers, note: '', ...filePart };
    }
    return {
      token: question.token,
      answers: { [q.id]: choiceAnswerValue(q, c) },
      note: trimmedNote,
      ...filePart,
    };
  }

  const answers: Record<string, AnswerValue> = {};
  for (const q of items) {
    const c: QuestionChoice = choiceOf(q);
    answers[q.id] = isQuestionItemAnswered(q, c) ? choiceAnswerValue(q, c) : { skip: true };
  }
  return { token: question.token, answers, note: trimmedNote, ...filePart };
}

/** 构造“跳过全部题目，只发补充说明/附件”的 outbox answer 载荷 */
export function buildSkipAllPayload(
  question: Pick<QuestionView, 'token'>,
  note: string,
  files: readonly SayFile[] = [],
): AnswerPayload {
  const filePart: { files?: SayFile[] } = files.length ? { files: [...files] } : {};
  return { token: question.token, skip: true, note: note.trim(), ...filePart };
}

/** 计算稳定草稿指纹：未发出的失败重试若指纹未变则复用原 op_id，保证后端幂等去重；改过草稿或附件后换新 op_id */
export function answerDraftSignature(kind: string, payload: Record<string, unknown>): string {
  const stable = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(stable);
    if (v && typeof v === 'object') {
      const out: Record<string, unknown> = {};
      for (const k of Object.keys(v as Record<string, unknown>).sort()) {
        out[k] = stable((v as Record<string, unknown>)[k]);
      }
      return out;
    }
    return v;
  };
  return `${kind}:${JSON.stringify(stable(payload))}`;
}

/** 在多题步进模式下找下一道未答题目索引（先往后找，再回绕往前找），全部已答返回 -1 */
export function nextUnansweredStep(
  items: readonly QuestionItem[],
  currentIndex: number,
  isAnswered: (q: QuestionItem) => boolean,
): number {
  const n: number = items.length;
  if (n <= 1) return -1;
  for (let offset = 1; offset < n; offset += 1) {
    const idx: number = (currentIndex + offset) % n;
    if (!isAnswered(items[idx])) return idx;
  }
  return -1;
}

/** 判定点击选项后是否应触发 180ms 自动跳下一题（用户正在输入或已展开全部或多选/取消选中时严禁自动跳） */
export function shouldAutoAdvanceStep(opts: {
  multiQ: boolean;
  showAll: boolean;
  multiple?: boolean;
  selectedNow: boolean;
  isTyping: boolean;
  nextIndex: number;
}): boolean {
  if (!opts.multiQ || opts.showAll) return false;
  if (opts.multiple) return false;
  if (!opts.selectedNow) return false;
  if (opts.isTyping) return false;
  return opts.nextIndex >= 0;
}

/** 卡内编辑器回车行为：保护中文输入法组字；手机纯触屏回车只换行；桌面单行 Enter 提交、多行或放大态 ⌘/Ctrl+Enter 提交 */
export function questionEditorEnterAction(opts: {
  desktop: boolean;
  touchOnly: boolean;
  expanded: boolean;
  value: string;
  key: string;
  shiftKey: boolean;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
}): 'submit' | 'newline' | 'none' {
  if (opts.key !== 'Enter') return 'none';
  if (opts.isComposing || opts.keyCode === 229) return 'none';
  if (opts.altKey) return 'none';
  if (opts.metaKey || opts.ctrlKey) {
    return opts.desktop && !opts.touchOnly ? 'submit' : 'newline';
  }
  if (opts.shiftKey) return 'newline';
  if (!opts.desktop || opts.touchOnly) return 'newline';
  if (opts.expanded || opts.value.includes('\n')) return 'newline';
  return 'submit';
}

/** 附件摘要文案（用于乐观收起条和离线/纯文件降级展示） */
export function attachmentSummaryText(files: readonly Pick<SayFile, 'mime' | 'name'>[]): string {
  let images = 0;
  const docs: string[] = [];
  for (const f of files) {
    if ((f.mime || '').startsWith('image/')) images += 1;
    else docs.push(f.name || '文件');
  }
  const parts: string[] = [];
  if (images > 0) parts.push(`图片 ${images} 张`);
  if (docs.length > 0) {
    const names: string = docs.slice(0, 2).join('、') + (docs.length > 2 ? ' 等' : '');
    parts.push(`文件 ${docs.length} 个（${names}）`);
  }
  return parts.length ? `附件：${parts.join('、')}` : '';
}

/** 判断 HTTP 409 Conflict（同幂等键已到达服务端） */
export function isConflictError(err: unknown): boolean {
  const status: number | undefined = (err as { response?: { status?: number } })?.response?.status;
  return status === 409;
}
