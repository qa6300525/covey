/**
 * 笔记锚点回跳：点击笔记内「↩ 第 N 轮 · §要点」时，在当前窗格的对话流里定位 [data-seq="N"]
 * 并匹配最贴近的原文段落/标题/表格块，平滑滚到段首上方留白 16px，同时施加 1.2s 轻高亮闪环。
 */
import { scrollBehavior } from './scrollMotion';
import type { NoteAnchorInfo } from './noteModel';

export const ANCHOR_TOP_GAP_PX = 16;
export const ANCHOR_FLASH_MS = 1200;

const flashTimers = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>();

export function normalizeMatchText(raw: string): string {
  return raw
    .replace(/\s+/gu, ' ')
    .replace(/[“”"'`*_~#>|]/gu, '')
    .trim()
    .toLowerCase();
}

/** 在给定候选段落文本列表里找出最匹配 snippet 的下标（纯函数，供组件与单测共用） */
export function matchSnippetIndex(candidates: readonly string[], snippet: string): number {
  const needle: string = normalizeMatchText(snippet);
  if (!needle || candidates.length === 0) return -1;
  const normalized: string[] = candidates.map(normalizeMatchText);

  // 1. 完整子串精确命中
  const exactIdx: number = normalized.findIndex((text: string) => text.includes(needle));
  if (exactIdx >= 0) return exactIdx;

  // 2. 前缀 14 字命中（应对摘要末尾省略号或长段截断）
  const prefix: string = Array.from(needle.replace(/…+$/u, '')).slice(0, 14).join('');
  if (prefix.length >= 4) {
    const prefIdx: number = normalized.findIndex((text: string) => text.includes(prefix));
    if (prefIdx >= 0) return prefIdx;
  }

  // 3. 反向包含（摘录略长于单个段落时，找包含最多重合片段的块）
  let bestIdx = -1;
  let bestScore = 0;
  for (let i = 0; i < normalized.length; i += 1) {
    const text: string = normalized[i];
    if (text.length < 4) continue;
    if (needle.includes(text) && text.length > bestScore) {
      bestScore = text.length;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function triggerFlashRing(el: HTMLElement): void {
  const prev = flashTimers.get(el);
  if (prev !== undefined) clearTimeout(prev);
  el.classList.remove('note-jump-ring');
  // 强制重排以重新播放同一元素的 1.2s 闪环动画
  void el.offsetWidth;
  el.classList.add('note-jump-ring');
  const timer = setTimeout(() => {
    el.classList.remove('note-jump-ring');
    flashTimers.delete(el);
  }, ANCHOR_FLASH_MS);
  flashTimers.set(el, timer);
}

/**
 * 在指定窗格容器内执行锚点回跳：
 * - 返回 'jumped' 表示已滚动并高亮；
 * - 返回 'not_found' 表示该轮尚未载入或属于别的话题。
 */
export function jumpToNoteAnchor(
  root: ParentNode | null | undefined,
  anchor: Pick<NoteAnchorInfo, 'seq' | 'snippet' | 'topicKey'>,
): 'jumped' | 'not_found' {
  const scope: ParentNode | null = root ?? (typeof document !== 'undefined' ? document : null);
  if (!scope || !anchor.seq) return 'not_found';

  const seqSel = `[data-seq="${anchor.seq}"]`;
  const turnEl: HTMLElement | null =
    scope.querySelector<HTMLElement>(`.msg${seqSel}`)
    ?? scope.querySelector<HTMLElement>(seqSel);
  if (!turnEl) return 'not_found';

  let targetEl: HTMLElement = turnEl;
  const mdRoot: HTMLElement | null = turnEl.querySelector<HTMLElement>('.mdans');
  if (mdRoot && anchor.snippet.trim()) {
    const blocks: HTMLElement[] = Array.from(
      mdRoot.querySelectorAll<HTMLElement>('p, h1, h2, h3, h4, li, blockquote, .mdt, pre'),
    );
    const texts: string[] = blocks.map((b: HTMLElement) => {
      const clone = b.cloneNode(true) as HTMLElement;
      clone.querySelectorAll('[data-note-ui="1"]').forEach((n: Element) => n.remove());
      return clone.textContent ?? '';
    });
    const idx: number = matchSnippetIndex(texts, anchor.snippet);
    if (idx >= 0) targetEl = blocks[idx];
  }

  const feed: HTMLElement | null = turnEl.closest<HTMLElement>('.feed');
  if (feed) {
    const feedRect: DOMRect = feed.getBoundingClientRect();
    const targetRect: DOMRect = targetEl.getBoundingClientRect();
    const nextTop: number = Math.max(0, feed.scrollTop + (targetRect.top - feedRect.top) - ANCHOR_TOP_GAP_PX);
    feed.scrollTo({ top: nextTop, behavior: scrollBehavior() });
  } else {
    targetEl.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
  }

  triggerFlashRing(targetEl);
  return 'jumped';
}
