import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import renderMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { remarkHtmlBr } from '@client/src/components/ui/markdown-br';
import { Link } from 'react-router-dom';
import { BookmarkPlus } from 'lucide-react';
import { Lru } from '@client/src/lib/lru';
import { useTopicIndexStore, type TopicIndex } from '@client/src/lib/topicIndex';
import { MdTable } from './MdTable';
import { CodeBlock, MdStreamingCtx, RichBody } from './RichBody';
import { hasRich, richBlocks, type RichBlock } from './richBlocks';
import { prepareCjkMarkdown, stripSentinelFromMdast } from './markdownCjk';
import { cleanNodeText, extractTurnContextFromElement, NoteExcerptCtx } from './noteExcerptCtx';
import { decodeCoveyTopicHref } from './artifactModel';

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}
const SKIP: readonly string[] = ['code', 'inlineCode', 'link', 'linkReference', 'definition', 'html'];
const T_NUMBER = /\bT(\d{1,6})\b/gu;
const SCHEME = 'covey-topic:';

/** 把正文里的 T12 变成指向那个话题的链接（快照里查得到的才变；代码块不转） */
function linkify(node: MdNode, byNumber: ReadonlyMap<number, string>): void {
  if (!node.children || SKIP.includes(node.type)) return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type !== 'text' || !child.value) {
      linkify(child, byNumber);
      out.push(child);
      continue;
    }
    const text: string = child.value;
    let last = 0;
    for (const m of text.matchAll(T_NUMBER)) {
      const key: string | undefined = byNumber.get(Number(m[1]));
      if (!key || m.index === undefined) continue;
      if (m.index > last) out.push({ type: 'text', value: text.slice(last, m.index) });
      out.push({ type: 'link', url: `${SCHEME}${encodeURIComponent(key)}`, children: [{ type: 'text', value: m[0] }] });
      last = m.index + m[0].length;
    }
    if (last === 0) out.push(child);
    else if (last < text.length) out.push({ type: 'text', value: text.slice(last) });
  }
  node.children = out;
}

/** 你说的话（T616）：单个换行保留成换行（Markdown 本来把它并进一段），代码里的不动 */
function softBreaks(node: MdNode): void {
  if (!node.children || node.type === 'code' || node.type === 'inlineCode') return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type === 'text' && child.value?.includes('\n')) {
      child.value.split(/\r?\n/u).forEach((part: string, i: number) => {
        if (i) out.push({ type: 'break' });
        if (part) out.push({ type: 'text', value: part });
      });
      continue;
    }
    softBreaks(child);
    out.push(child);
  }
  node.children = out;
}

const urlTransform = (url: string): string => (url.startsWith(SCHEME) ? url : defaultUrlTransform(url));

const EXCERPT_BLOCK_SELECTOR = '.mdans:not(.mdsaid) .prose p, .mdans:not(.mdsaid) .prose h1, .mdans:not(.mdsaid) .prose h2, .mdans:not(.mdsaid) .prose h3, .mdans:not(.mdsaid) .prose h4';
const EXCERPT_EXCLUDE_SELECTOR = 'pre, table, .a-qa, [data-note-ui="1"]';
const EXCERPT_BTN_WIDTH = 64;
const EXCERPT_BTN_HEIGHT = 24;
const EXCERPT_GAP = 8;
const EXCERPT_EDGE_MARGIN = 8;
const STREAM_THROTTLE_MS = 120;
const REF_DEF_RE = /^\s{0,3}\[[^\]\n]+\]:\s+\S/mu;

export interface ExcerptRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface ExcerptPlacementInput {
  blockRect: ExcerptRect;
  feedRect: ExcerptRect;
  feedClientWidth: number;
  wrapRect: ExcerptRect;
  textRects: readonly ExcerptRect[];
  isMobile?: boolean;
  buttonWidth?: number;
  buttonHeight?: number;
  gap?: number;
  edgeMargin?: number;
}

export interface ExcerptPlacement {
  top: number;
  left: number;
  vpLeft: number;
  vpTop: number;
  vpRight: number;
  vpBottom: number;
}

/** 两个视口矩形是否相交（pad > 0 时预留像素安全间隙） */
export function rectsIntersect(a: ExcerptRect, b: ExcerptRect, pad = 0): boolean {
  return a.left - pad < b.right && a.right + pad > b.left && a.top - pad < b.bottom && a.bottom + pad > b.top;
}

/**
 * 计算段旁摘录浮钮位置：只在段落外侧确有独立空白、且与正文所有字符矩形零相交时返回坐标；
 * 手机或窄栏（外侧空余放不下整颗按钮）一律返回 null，改由划词工具条与消息尾栏“更多”承接。
 */
export function computeExcerptFloatPlacement(input: ExcerptPlacementInput): ExcerptPlacement | null {
  if (input.isMobile) return null;
  const btnW: number = Math.max(24, Math.ceil(input.buttonWidth ?? EXCERPT_BTN_WIDTH));
  const btnH: number = Math.max(24, Math.ceil(input.buttonHeight ?? EXCERPT_BTN_HEIGHT));
  const gap: number = input.gap ?? EXCERPT_GAP;
  const edge: number = input.edgeMargin ?? EXCERPT_EDGE_MARGIN;
  const { blockRect, feedRect, wrapRect } = input;

  if (blockRect.width <= 0 || blockRect.height <= 0) return null;
  if (blockRect.bottom <= feedRect.top || blockRect.top >= feedRect.bottom) return null;
  if (feedRect.bottom - feedRect.top < btnH + 8) return null;

  // 严格放在段落右缘之外，并守住滚动条内侧的可视右边界，绝不向段落内部回缩
  const usableRight: number = feedRect.left + input.feedClientWidth - edge;
  const vpLeft: number = Math.ceil(blockRect.right + gap);
  const vpRight: number = vpLeft + btnW;
  if (vpRight > usableRight) return null;

  const vpTop: number = Math.max(
    Math.round(feedRect.top + 4),
    Math.min(Math.round(feedRect.bottom - btnH - 4), Math.round(blockRect.top)),
  );
  const vpBottom: number = vpTop + btnH;
  const candidate: ExcerptRect = {
    left: vpLeft,
    top: vpTop,
    right: vpRight,
    bottom: vpBottom,
    width: btnW,
    height: btnH,
  };

  if (rectsIntersect(candidate, blockRect, 0)) return null;
  for (const tr of input.textRects) {
    if (tr.width <= 0 || tr.height <= 0) continue;
    if (rectsIntersect(candidate, tr, 1)) return null;
  }

  return {
    top: Math.round(vpTop - wrapRect.top),
    left: Math.round(vpLeft - wrapRect.left),
    vpLeft,
    vpTop,
    vpRight,
    vpBottom,
  };
}

function toRect(r: DOMRect | DOMRectReadOnly): ExcerptRect {
  return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
}

function collectBlockTextRects(blk: HTMLElement): ExcerptRect[] {
  const rects: ExcerptRect[] = [];
  const doc: Document | null = blk.ownerDocument;
  if (!doc) return rects;
  const walker = doc.createTreeWalker(blk, NodeFilter.SHOW_TEXT);
  let node: Node | null;
  while ((node = walker.nextNode())) {
    const raw: string = node.textContent ?? '';
    if (!raw.trim()) continue;
    const range: Range = doc.createRange();
    range.selectNodeContents(node);
    const list: DOMRectList = range.getClientRects();
    for (let i = 0; i < list.length; i += 1) {
      const cr = list[i];
      if (cr && cr.width > 0 && cr.height > 0) rects.push(toRect(cr));
    }
  }
  return rects;
}

function resolveExcerptBlock(target: EventTarget | null, root: HTMLElement): HTMLElement | null {
  if (!(target instanceof Element)) return null;
  if (target.closest(EXCERPT_EXCLUDE_SELECTOR)) return null;
  const blk: HTMLElement | null = target.closest<HTMLElement>(EXCERPT_BLOCK_SELECTOR);
  if (!blk || !root.contains(blk)) return null;
  if (blk.closest(EXCERPT_EXCLUDE_SELECTOR)) return null;
  return blk;
}

/**
 * 容器级委托单共享段落/标题摘录浮标：仅在桌面宽栏外侧留白足够、且与正文字符框零相交时定位展示，
 * 悬停移入移出不改正文文档流与换行；窄栏与手机由划词工具条和消息末尾“更多”承接，同时保留键盘入口。
 */
export const ExcerptFloat: React.FC<{
  containerRef: React.RefObject<HTMLDivElement | null>;
}> = React.memo(function ExcerptFloat({ containerRef }) {
  const ctx = useContext(NoteExcerptCtx);
  const [active, setActive] = useState<{
    el: HTMLElement;
    isHeading: boolean;
    top: number;
    left: number;
    vpLeft: number;
    vpTop: number;
    vpRight: number;
    vpBottom: number;
    armed: boolean;
  } | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const activeRef = useRef(active);
  const lastTargetRef = useRef<EventTarget | null>(null);
  activeRef.current = active;

  const positionBlock = useCallback((blk: HTMLElement, armed: boolean): void => {
    const feed: HTMLDivElement | null = containerRef.current;
    const wrap: HTMLElement | null = feed?.parentElement ?? null;
    if (!feed || !wrap || !blk.isConnected) {
      setActive(null);
      return;
    }
    const isMobile: boolean = Boolean(wrap.closest('.cv.m'));
    if (isMobile) {
      setActive(null);
      return;
    }
    const measuredW: number = btnRef.current?.offsetWidth ? Math.max(EXCERPT_BTN_WIDTH, Math.ceil(btnRef.current.offsetWidth)) : EXCERPT_BTN_WIDTH;
    const measuredH: number = btnRef.current?.offsetHeight ? Math.max(EXCERPT_BTN_HEIGHT, Math.ceil(btnRef.current.offsetHeight)) : EXCERPT_BTN_HEIGHT;
    const blockRect: ExcerptRect = toRect(blk.getBoundingClientRect());
    const feedRect: ExcerptRect = toRect(feed.getBoundingClientRect());
    const usableRight: number = feedRect.left + feed.clientWidth - EXCERPT_EDGE_MARGIN;
    // 先判右侧独立留白和段落可视性，窄栏直接退出，免去逐字 Range 遍历
    if (
      blockRect.width <= 0
      || blockRect.height <= 0
      || blockRect.bottom <= feedRect.top
      || blockRect.top >= feedRect.bottom
      || Math.ceil(blockRect.right + EXCERPT_GAP) + measuredW > usableRight
    ) {
      setActive(null);
      return;
    }
    const placed: ExcerptPlacement | null = computeExcerptFloatPlacement({
      blockRect,
      feedRect,
      feedClientWidth: feed.clientWidth,
      wrapRect: toRect(wrap.getBoundingClientRect()),
      textRects: collectBlockTextRects(blk),
      isMobile: false,
      buttonWidth: measuredW,
      buttonHeight: measuredH,
    });
    if (!placed) {
      setActive(null);
      return;
    }
    const isHeading: boolean = blk.tagName !== 'P';
    setActive({ el: blk, isHeading, ...placed, armed });
  }, [containerRef]);

  // 渲染后用按钮实测矩形再验一遍边界与文字零相交，防不同字体或缩放下按钮偏宽
  useEffect(() => {
    if (!active || !btnRef.current) return;
    const feed: HTMLDivElement | null = containerRef.current;
    const wrap: HTMLElement | null = feed?.parentElement ?? null;
    if (!feed || !wrap || !active.el.isConnected) {
      setActive(null);
      return;
    }
    const br: DOMRect = btnRef.current.getBoundingClientRect();
    const fr: DOMRect = feed.getBoundingClientRect();
    const usableRight: number = fr.left + feed.clientWidth - EXCERPT_EDGE_MARGIN;
    const btnBox: ExcerptRect = toRect(br);
    const blkBox: ExcerptRect = toRect(active.el.getBoundingClientRect());
    const textRects: ExcerptRect[] = collectBlockTextRects(active.el);
    const overlaps: boolean = rectsIntersect(btnBox, blkBox, 0)
      || textRects.some((tr: ExcerptRect) => rectsIntersect(btnBox, tr, 1));
    if (br.right > usableRight + 1 || overlaps) {
      setActive(null);
    }
  }, [active, containerRef]);

  useEffect(() => {
    if (!ctx) {
      setActive(null);
      return undefined;
    }
    const feed: HTMLDivElement | null = containerRef.current;
    const wrap: HTMLElement | null = feed?.parentElement ?? null;
    if (!feed || !wrap) return undefined;

    const inBridgeCorridor = (clientX: number, clientY: number): boolean => {
      const cur = activeRef.current;
      if (!cur || !cur.el.isConnected) return false;
      const blkRect: DOMRect = cur.el.getBoundingClientRect();
      const top: number = Math.min(blkRect.top, cur.vpTop) - 6;
      const bottom: number = Math.max(blkRect.bottom, cur.vpBottom) + 6;
      const left: number = blkRect.left;
      const right: number = cur.vpRight + 8;
      return clientX >= left && clientX <= right && clientY >= top && clientY <= bottom;
    };

    const onPointerMove = (e: PointerEvent): void => {
      if (e.pointerType === 'touch') return;
      if (e.target instanceof Element && e.target.closest('[data-note-ui="1"]')) return;
      if (e.target === lastTargetRef.current) {
        const cur = activeRef.current;
        if (cur && !cur.armed && !resolveExcerptBlock(e.target, feed) && !inBridgeCorridor(e.clientX, e.clientY)) {
          setActive(null);
        }
        return;
      }
      lastTargetRef.current = e.target;
      const blk: HTMLElement | null = resolveExcerptBlock(e.target, feed);
      if (!blk) {
        const cur = activeRef.current;
        if (cur && !cur.armed && !inBridgeCorridor(e.clientX, e.clientY)) setActive(null);
        return;
      }
      if (blk === activeRef.current?.el) return;
      positionBlock(blk, false);
    };

    const onFocusIn = (e: FocusEvent): void => {
      if (e.target instanceof Element && e.target.closest('[data-note-ui="1"]')) return;
      const blk: HTMLElement | null = resolveExcerptBlock(e.target, feed);
      if (!blk) return;
      positionBlock(blk, true);
    };

    const onFocusOut = (e: FocusEvent): void => {
      const cur = activeRef.current;
      if (!cur) return;
      const next = e.relatedTarget;
      // 焦点仍在当前段落内或移到摘录按钮自身时保留，切到段落外其他元素时立即清激活态
      if (next instanceof Node && (cur.el.contains(next) || (btnRef.current !== null && btnRef.current.contains(next)))) {
        return;
      }
      setActive(null);
    };

    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || !activeRef.current) return;
      setActive(null);
    };

    const onLeave = (): void => {
      lastTargetRef.current = null;
      if (activeRef.current && !activeRef.current.armed) setActive(null);
    };

    const onViewportChange = (): void => {
      lastTargetRef.current = null;
      if (activeRef.current) setActive(null);
    };

    let roMounted = false;
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => {
          if (!roMounted) {
            roMounted = true;
            return;
          }
          onViewportChange();
        });
    ro?.observe(feed);
    ro?.observe(wrap);

    feed.addEventListener('pointermove', onPointerMove, { passive: true });
    feed.addEventListener('focusin', onFocusIn);
    feed.addEventListener('scroll', onViewportChange, { passive: true });
    wrap.addEventListener('focusout', onFocusOut);
    wrap.addEventListener('keydown', onKeyDown);
    wrap.addEventListener('pointerleave', onLeave);
    window.addEventListener('resize', onViewportChange);
    return () => {
      ro?.disconnect();
      feed.removeEventListener('pointermove', onPointerMove);
      feed.removeEventListener('focusin', onFocusIn);
      feed.removeEventListener('scroll', onViewportChange);
      wrap.removeEventListener('focusout', onFocusOut);
      wrap.removeEventListener('keydown', onKeyDown);
      wrap.removeEventListener('pointerleave', onLeave);
      window.removeEventListener('resize', onViewportChange);
    };
  }, [ctx, containerRef, positionBlock]);

  if (!ctx || !active) return null;

  const handleExcerpt = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.preventDefault();
    e.stopPropagation();
    const el: HTMLElement = active.el;
    if (!el.isConnected || el.closest('.mdsaid')) {
      setActive(null);
      return;
    }
    const text: string = cleanNodeText(el);
    if (!text) {
      setActive(null);
      return;
    }
    const meta = extractTurnContextFromElement(el);
    ctx.onExcerpt({
      text,
      ...meta,
      kind: 'paragraph',
    });
    setActive(null);
  };

  return (
    <button
      ref={btnRef}
      type="button"
      className="ex-act ex-float short"
      data-note-ui="1"
      data-testid={active.isHeading ? 'md-heading-excerpt' : 'md-para-excerpt'}
      aria-label={active.isHeading ? '摘录此节标题到笔记' : '摘录此段到笔记'}
      title="记入笔记"
      style={{
        top: active.top,
        left: active.left,
      }}
      onClick={handleExcerpt}
    >
      <BookmarkPlus strokeWidth={1.6} aria-hidden="true" />
      <span className="ex-act-lbl" data-label="摘录" aria-hidden="true" />
    </button>
  );
});

// 组件表放在模块里、引用不变：每秒的快照重画时，表格、代码块不被当成新组件卸载重建（打开的放大弹层、点开的折叠、高亮都留着）
const COMPONENTS = {
  img: ({ alt, ...props }: React.ImgHTMLAttributes<HTMLImageElement>) => <img alt={alt ?? ''} {...props} />,
  // 宽表格：横向滚动框、右缘渐隐、放大弹层、复制、摘录
  table: MdTable,
  // 代码块：语言标签、复制、diff 按行着色、按需高亮
  pre: CodeBlock,
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
    if (href?.startsWith(SCHEME)) {
      const key: string | null = decodeCoveyTopicHref(href);
      if (!key) return <span>{children}</span>;
      // 真实的路由地址：能新标签打开、能复制链接；普通点击由路由接管
      return <Link to={`/topics/${encodeURIComponent(key)}`}>{children}</Link>;
    }
    return (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    );
  },
} as const;

// 外层已处于 <a> 容器内时，禁止内部再输出嵌套 <a>
const COMPONENTS_IN_LINK = {
  ...COMPONENTS,
  a: ({ children }: { children?: React.ReactNode }) => <span>{children}</span>,
} as const;

/**
 * 流式 Markdown 稳定块切分：把已闭合的前序块（不在围栏代码块或 <details> 内且后接非缩进块）拆进 stable，
 * 末尾仍在生长的段留在 tail。含引用链接定义时保守不拆块，确保解析语义完整一致。
 */
export function splitStableMarkdownBlocks(body: string): { stable: string[]; tail: string } {
  if (!body || REF_DEF_RE.test(body)) return { stable: [], tail: body };
  const lines: string[] = body.split('\n');
  const stable: string[] = [];
  let cur: string[] = [];
  let fenceChar = '';
  let fenceLen = 0;
  let detailsDepth = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];
    if (fenceChar) {
      cur.push(line);
      const closeMatch: RegExpMatchArray | null = line.match(/^\s{0,3}(`{3,}|~{3,})\s*$/u);
      if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }

    const openFence: RegExpMatchArray | null = line.match(/^\s{0,3}(`{3,}|~{3,})/u);
    if (openFence) {
      fenceChar = openFence[1][0];
      fenceLen = openFence[1].length;
      cur.push(line);
      continue;
    }

    if (/<details\b/iu.test(line)) detailsDepth += 1;
    if (/<\/details>/iu.test(line)) detailsDepth = Math.max(0, detailsDepth - 1);

    if (detailsDepth === 0 && /^\s*$/u.test(line)) {
      if (!cur.some((l: string) => l.trim().length > 0)) {
        cur.push(line);
        continue;
      }
      let nextIdx = i + 1;
      while (nextIdx < lines.length && /^\s*$/u.test(lines[nextIdx])) nextIdx += 1;
      if (nextIdx < lines.length && !/^(?: {2,}|\t)/u.test(lines[nextIdx])) {
        const chunk: string = cur.join('\n').trim();
        if (chunk) stable.push(chunk);
        cur = [];
        i = nextIdx - 1;
        continue;
      }
    }
    cur.push(line);
  }

  let tail: string = cur.join('\n');
  if (!tail.trim() && stable.length > 0) {
    const last: string = stable.pop() as string;
    tail = tail ? `${last}\n${tail}` : last;
  }
  return { stable, tail };
}

function useThrottledStreamText(value: string, active: boolean, delayMs: number): string {
  const [shown, setShown] = useState<string>(value);
  const lastAtRef = useRef<number>(0);
  const timerRef = useRef<number>(0);

  useEffect(() => {
    if (!active) {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current);
        timerRef.current = 0;
      }
      lastAtRef.current = 0;
      setShown(value);
      return undefined;
    }
    const now: number = Date.now();
    const elapsed: number = now - lastAtRef.current;
    if (lastAtRef.current === 0 || elapsed >= delayMs) {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current);
        timerRef.current = 0;
      }
      lastAtRef.current = now;
      setShown(value);
      return undefined;
    }
    if (timerRef.current) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = 0;
      lastAtRef.current = Date.now();
      setShown(value);
    }, delayMs - elapsed);
    return undefined;
  }, [value, active, delayMs]);

  useEffect(() => () => {
    if (timerRef.current) {
      window.clearTimeout(timerRef.current);
      timerRef.current = 0;
    }
  }, []);

  return active ? shown : value;
}

/** 正文里有没有像 T12 这样的编号（没有就和编号表无关：表换了也不用重画、缓存也不用分版本） */
const HAS_T = /\bT\d{1,6}\b/u;

/**
 * 渲染结果按正文缓存（T1081）：react-markdown 自己不缓存，以前同一段话每次重画（快照一变、回到大厅重新挂上）都要整段重新解析、
 * 跑 remark-gfm 和插件、再转成 React 元素。现在同一段正文（同样的“你说的”画法、同一张编号表）只解析一次，之后直接拿上次的元素；
 * 元素是不可变的描述，可以在几处、几次挂载里复用。最多留 MD_CACHE 段。
 */
export const MD_CACHE = 400;
interface Cached {
  /** 编号表的签名（正文里没有 T 号时是空串：和表无关） */
  sig: string;
  node: React.ReactNode;
}
const cache = new Lru<string, Cached>(MD_CACHE);

function renderText(
  text: string,
  said: boolean,
  idx: TopicIndex | null,
  cacheable = true,
  breaks = false,
  inLink = false,
  disableTopicLinks = false,
): React.ReactNode {
  const sig: string = idx ? idx.sig : '';
  const k = `${said ? 's' : breaks ? 'b' : 'a'}${inLink ? 'L' : ''}${disableTopicLinks ? 'N' : ''}${text}`;
  if (cacheable) {
    const hit: Cached | undefined = cache.get(k);
    if (hit && hit.sig === sig) return hit.node;
  }
  const byNumber: ReadonlyMap<number, string> =
    !disableTopicLinks && !inLink && idx ? idx.byNumber : new Map<number, string>();
  const prepared = prepareCjkMarkdown(text);
  const plugin = () => (tree: MdNode) => {
    if (prepared.sentinel) stripSentinelFromMdast(tree, prepared.sentinel);
    if (byNumber.size) linkify(tree, byNumber);
    if (said || breaks) softBreaks(tree);
  };
  const node: React.ReactNode = (
    <div className="prose max-w-none dark:prose-invert wrap-anywhere">
      {renderMarkdown({
        children: prepared.text,
        remarkPlugins: [remarkGfm, remarkHtmlBr, plugin],
        urlTransform,
        components: inLink ? COMPONENTS_IN_LINK : COMPONENTS,
      })}
    </div>
  );
  if (cacheable) cache.set(k, { sig, node });
  return node;
}

const MdBlock = React.memo(function MdBlock({
  text,
  said,
  breaks,
  inLink,
  disableTopicLinks,
  idx,
  cacheable,
}: {
  text: string;
  said: boolean;
  breaks: boolean;
  inLink: boolean;
  disableTopicLinks: boolean;
  idx: TopicIndex | null;
  cacheable: boolean;
}) {
  const blocks: RichBlock[] | null = useMemo(() => (said || !hasRich(text) ? null : richBlocks(text)), [text, said]);
  const render = useCallback(
    (md: string): React.ReactNode => renderText(md, said, idx, cacheable, breaks, inLink, disableTopicLinks),
    [said, idx, cacheable, breaks, inLink, disableTopicLinks],
  );
  return <>{blocks ? <RichBody blocks={blocks} render={render} /> : render(text)}</>;
});

/** said：你说的话（气泡、时间线里你说的那行、输入框的预览），换行照写的保留，字号和留白收紧；不认富文本块（贴进来的日志不变样）。
 * breaks：仅开启单个换行保留为换行（用于聊天结构化卡片等，不改字号、不关闭富文本块）。
 * disableTopicLinks / inLink：处于实心彩底徽章或外层 <a> 容器内时关闭 T 号自动转链，并避免输出嵌套 <a>。
 * 回答里的富文本块（提示框、折叠块、指标条）切开来画，块里的 Markdown 还是这里画；streaming 时按已闭合块缓存、末块节流且不污染全局 LRU。
 * 不订阅快照：编号表只在正文里有 T 号时才订阅，表换了（新编号的话题）才重画 */
const MdInner: React.FC<{
  body: string;
  dim?: boolean;
  said?: boolean;
  breaks?: boolean;
  disableTopicLinks?: boolean;
  inLink?: boolean;
  streaming?: boolean;
  cacheable?: boolean;
}> = ({
  body,
  dim,
  said,
  breaks = false,
  disableTopicLinks = false,
  inLink = false,
  streaming = false,
  cacheable = true,
}) => {
  const skipTopicLinks: boolean = Boolean(disableTopicLinks || inLink);
  const linked: boolean = !skipTopicLinks && HAS_T.test(body);
  const idx: TopicIndex | null = useTopicIndexStore((s: TopicIndex) => (linked ? s : null));
  const split = useMemo(
    () => (streaming && !said ? splitStableMarkdownBlocks(body) : null),
    [body, streaming, said],
  );
  const throttledTail: string = useThrottledStreamText(split ? split.tail : body, Boolean(split), STREAM_THROTTLE_MS);
  const blocks: RichBlock[] | null = useMemo(
    () => (split || said || !hasRich(body) ? null : richBlocks(body)),
    [split, body, said],
  );
  const render = useCallback(
    (text: string): React.ReactNode =>
      renderText(text, !!said, idx, cacheable, Boolean(breaks), Boolean(inLink), skipTopicLinks),
    [said, idx, cacheable, breaks, inLink, skipTopicLinks],
  );
  const content: React.ReactNode = split ? (
    <>
      {split.stable.map((chunk: string, i: number) => (
        <MdBlock
          key={i}
          text={chunk}
          said={false}
          breaks={Boolean(breaks)}
          inLink={Boolean(inLink)}
          disableTopicLinks={skipTopicLinks}
          idx={idx}
          cacheable={cacheable}
        />
      ))}
      {throttledTail ? (
        <MdStreamingCtx.Provider value={true}>
          <MdBlock
            text={throttledTail}
            said={false}
            breaks={Boolean(breaks)}
            inLink={Boolean(inLink)}
            disableTopicLinks={skipTopicLinks}
            idx={idx}
            cacheable={false}
          />
        </MdStreamingCtx.Provider>
      ) : null}
    </>
  ) : blocks ? (
    <RichBody blocks={blocks} render={render} />
  ) : (
    render(body)
  );
  return (
    <div className={said ? 'mdans mdsaid' : 'mdans'} style={dim ? { opacity: 0.75 } : undefined}>
      {said ? <NoteExcerptCtx.Provider value={null}>{content}</NoteExcerptCtx.Provider> : content}
    </div>
  );
};
export const Md = React.memo(MdInner);
