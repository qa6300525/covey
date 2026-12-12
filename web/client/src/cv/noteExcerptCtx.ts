/**
 * 对话正文摘录上下文：供 Md.tsx（段落/标题）、MdTable.tsx（表格）与 AnswerFoot.tsx（整轮）无闭包耦合地读取，
 * 避免破坏 Md.tsx 的模块级 LRU 渲染缓存。
 */
import React from 'react';

export interface NoteExcerptRequest {
  text: string;
  /** DOM 展示轮次号（负责人房间为重编后的 displaySeq） */
  seq?: number;
  /** 原话题真实轮次号（优先取 data-orig-seq，避免负责人房间重编导致回跳错位） */
  origSeq?: number;
  topicKey?: string;
  heading?: string;
  kind: 'selection' | 'paragraph' | 'table';
}

export interface NoteExcerptContextValue {
  onExcerpt: (req: NoteExcerptRequest) => void;
}

export const NoteExcerptCtx = React.createContext<NoteExcerptContextValue | null>(null);

/** 从正文内任意元素向上读取所属轮次的 seq、origSeq 与 topicKey，并尽量找同段前方的最近标题作为 §锚点名 */
export function extractTurnContextFromElement(el: Element | null): {
  seq?: number;
  origSeq?: number;
  topicKey?: string;
  heading?: string;
} {
  if (!el) return {};
  const turnHost: Element | null = el.closest('[data-seq]');
  const rawSeq: string = turnHost?.getAttribute('data-seq') ?? '';
  const seqNum: number = Number(rawSeq);
  const seq: number | undefined = Number.isFinite(seqNum) && seqNum > 0 ? seqNum : undefined;
  const rawOrigSeq: string = turnHost?.getAttribute('data-orig-seq') ?? '';
  const origSeqNum: number = Number(rawOrigSeq);
  const origSeq: number | undefined = Number.isFinite(origSeqNum) && origSeqNum > 0 ? origSeqNum : seq;
  const topicKey: string | undefined = turnHost?.getAttribute('data-topic-key') || undefined;

  let heading: string | undefined;
  if (/^H[1-6]$/u.test(el.tagName)) {
    heading = cleanNodeText(el);
  } else {
    const prose: Element | null = el.closest('.prose');
    if (prose) {
      let cur: Element | null = el;
      while (cur && cur.parentElement && cur.parentElement !== prose) {
        cur = cur.parentElement;
      }
      let prev: Element | null = cur?.previousElementSibling ?? null;
      while (prev) {
        if (/^H[1-6]$/u.test(prev.tagName)) {
          heading = cleanNodeText(prev);
          break;
        }
        prev = prev.previousElementSibling;
      }
    }
  }
  return { ...(seq ? { seq } : {}), ...(origSeq ? { origSeq } : {}), ...(topicKey ? { topicKey } : {}), ...(heading ? { heading } : {}) };
}

/** 提取元素纯文本，跳过摘录按钮自身（data-note-ui="1"） */
export function cleanNodeText(el: Element): string {
  const clone = el.cloneNode(true) as Element;
  clone.querySelectorAll('[data-note-ui="1"]').forEach((n: Element) => n.remove());
  return (clone.textContent ?? '').replace(/\s+/gu, ' ').trim();
}

const SELECTION_BLOCK_TAGS = new Set([
  'P', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'LI',
  'BLOCKQUOTE', 'PRE', 'TR', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER',
]);

/** 从克隆出的选区片段中抽取干净正文：跳过 data-note-ui 按钮节点并保留跨段换行 */
function textFromClonedFragment(root: DocumentFragment): string {
  root.querySelectorAll('[data-note-ui="1"]').forEach((n: Element) => n.remove());
  const chunks: string[] = [];
  const walk = (node: Node): void => {
    if (node.nodeType === 3) {
      chunks.push(node.nodeValue ?? '');
      return;
    }
    if (node.nodeType !== 1) {
      node.childNodes.forEach(walk);
      return;
    }
    const el = node as Element;
    if (el.getAttribute('data-note-ui') === '1') return;
    if (el.tagName === 'BR') {
      chunks.push('\n');
      return;
    }
    const isBlock: boolean = SELECTION_BLOCK_TAGS.has(el.tagName);
    if (isBlock && chunks.length > 0 && !chunks[chunks.length - 1].endsWith('\n')) {
      chunks.push('\n');
    }
    el.childNodes.forEach(walk);
    if (isBlock && chunks.length > 0 && !chunks[chunks.length - 1].endsWith('\n')) {
      chunks.push('\n');
    }
  };
  walk(root);
  return chunks.join('').replace(/\n{3,}/gu, '\n\n').trim();
}

/** 从浏览器 Selection 提取不含界面按钮字样（[data-note-ui="1"]）的选区文本 */
export function extractSelectionText(sel: Selection | null): string {
  if (!sel || sel.isCollapsed || !sel.rangeCount) return '';
  try {
    const range: Range = sel.getRangeAt(0);
    if (typeof range?.cloneContents === 'function') {
      const frag: DocumentFragment = range.cloneContents();
      if (frag && typeof frag.querySelectorAll === 'function') {
        return textFromClonedFragment(frag);
      }
    }
  } catch {
    /* 兜底回退原生选区文本 */
  }
  return sel.toString().trim();
}
