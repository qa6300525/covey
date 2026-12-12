/**
 * 产物页内预览的 4 类暖石亮暗渲染器与共享子组件：
 * 1. Markdown：>128 KiB 默认虚拟源码视图 + 按需「按 Markdown 渲染」（cacheable=false 不占 Md 全局 LRU）+ 折叠目录与划词引用；
 * 2. Patch / Diff：Unified Diff 左侧变更文件树（+N -M）+ 右侧虚拟滚动双列行号红绿高亮与「逐行 Diff / 纯文本」切换；
 * 3. Log / JSON / 代码 / SVG 源码：虚拟滚动行列表（换行态按 500 行分块 content-visibility: auto）、Log「只看 ERROR」换 key 秒切、JSON 5000 行展开上限与超深嵌套提示、SVG 严格只按源码展示；
 * 4. 图片（受鉴权 /api/images/:id?v=full 缩放看图器）与二进制下载/离线/超时/超限/目录/丢失/拒绝降级卡（支持局部错误降级按纯文本查看）。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer, type Virtualizer } from '@tanstack/react-virtual';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  FileCode2,
  FileText,
  FileX2,
  Filter,
  FolderOpen,
  ListTree,
  Loader2,
  Lock,
  Quote,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  WifiOff,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { toast } from 'sonner';
import type {
  ArtifactFetchFile,
  ArtifactFetchImage,
  ArtifactFetchText,
} from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { observeRectShown, shown } from '@client/src/lib/virtualHidden';
import { fileSize } from './artifactList';
import {
  JSON_CHILDREN_PAGE,
  JSON_EXPAND_ALL_MAX_ROWS,
  buildArtifactQuoteSnippet,
  describeArtifactFallback,
  filterErrorLogLines,
  formatArtifactSliceInfo,
  highlightLangForExt,
  parseUnifiedDiff,
  planJsonExpandAll,
  utf8ByteLength,
  type ArtifactErrorKind,
  type ArtifactMarkdownHeading,
  type ArtifactTocResult,
  type DiffFile,
  type DiffLine,
  type JsonParseOutcome,
  type LogLine,
  type ParsedDiff,
  type ParsedLogLines,
} from './artifactModel';
import { ArtifactFileIcon } from './ArtifactIcon';
import { Md } from './Md';
import { NoteExcerptCtx } from './noteExcerptCtx';
import { clampSelectionCoords } from './noteModel';
import { dispatchNoteComposerInsert } from './noteStore';
import { scrollBehavior } from './scrollMotion';
import { ZoomStage, type ZoomHandle } from './ZoomStage';

const VIRTUAL_LINE_MIN = 200;
const LINE_HEIGHT_PX = 20;
const DIFF_HEADER_PX = 34;
const DIFF_SPACER_PX = 12;
const WRAP_CHUNK_LINES = 500;
const WRAP_INITIAL_ROWS = 5000;
const HIGHLIGHT_MAX_CHARS = 120_000;
const HIGHLIGHT_MAX_LINES = 3000;

/* ---------- 0. 虚拟滚动与换行分块共享行列表（供纯文本 / 日志 / JSON 源码复用） ---------- */

function measureScrollMargin(box: HTMLElement | null, scroller: HTMLElement | null): number {
  if (!box || !scroller || !shown(scroller)) return 0;
  return Math.max(0, Math.round(box.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop));
}

function VirtualFixedLines<T>({
  items,
  scrollRef,
  className,
  keyOf,
  renderRow,
}: {
  items: readonly T[];
  scrollRef: React.RefObject<HTMLDivElement | null>;
  className: string;
  keyOf: (item: T, index: number) => string | number;
  renderRow: (item: T, index: number) => React.ReactNode;
}): React.ReactElement {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [margin, setMargin] = useState<number>(0);

  useLayoutEffect(() => {
    const m: number = measureScrollMargin(boxRef.current, scrollRef.current);
    setMargin((cur: number) => (Math.abs(cur - m) < 1 ? cur : m));
  }, [items.length, scrollRef]);

  const v = useVirtualizer<HTMLDivElement, Element>({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => LINE_HEIGHT_PX,
    getItemKey: (i: number) => keyOf(items[i], i),
    overscan: 24,
    scrollMargin: margin,
    initialRect: { width: 0, height: typeof window === 'undefined' ? 800 : window.innerHeight },
    observeElementRect: observeRectShown,
  });

  const vis = v.getVirtualItems();
  const top: number = vis.length ? vis[0].start - margin : 0;

  return (
    <div
      ref={boxRef}
      className={`${className} ad-vlist`}
      style={{ height: v.getTotalSize() + 16 }}
    >
      <div className="ad-vlist-win" style={{ transform: `translateY(${top}px)` }}>
        {vis.map((vi) => (
          <React.Fragment key={vi.key}>{renderRow(items[vi.index], vi.index)}</React.Fragment>
        ))}
      </div>
    </div>
  );
}

function WrappedChunkedLines<T>({
  items,
  className,
  keyOf,
  renderRow,
}: {
  items: readonly T[];
  className: string;
  keyOf: (item: T, index: number) => string | number;
  renderRow: (item: T, index: number) => React.ReactNode;
}): React.ReactElement {
  const [limit, setLimit] = useState<number>(WRAP_INITIAL_ROWS);

  useEffect(() => {
    setLimit(WRAP_INITIAL_ROWS);
  }, [items]);

  const shownCount: number = Math.min(items.length, limit);
  const remaining: number = items.length - shownCount;
  const chunks = useMemo(() => {
    const out: { start: number; rows: readonly T[] }[] = [];
    for (let start = 0; start < shownCount; start += WRAP_CHUNK_LINES) {
      out.push({ start, rows: items.slice(start, Math.min(start + WRAP_CHUNK_LINES, shownCount)) });
    }
    return out;
  }, [items, shownCount]);

  return (
    <div className={`${className} is-wrap`}>
      {chunks.map((chunk) => (
        <div
          key={chunk.start}
          className="ad-code-chunk"
          style={{ containIntrinsicSize: `auto ${chunk.rows.length * LINE_HEIGHT_PX}px` }}
        >
          {chunk.rows.map((item: T, offset: number) => {
            const idx: number = chunk.start + offset;
            return <React.Fragment key={keyOf(item, idx)}>{renderRow(item, idx)}</React.Fragment>;
          })}
        </div>
      ))}
      {remaining > 0 ? (
        <div className="ad-load-more" data-testid="artifact-wrap-load-more">
          <span>当前已显示前 {shownCount} 行（共 {items.length} 行，剩余 {remaining} 行）</span>
          <button
            type="button"
            className="btn sm"
            onClick={() => setLimit((n: number) => n + WRAP_INITIAL_ROWS)}
          >
            继续显示下 {Math.min(WRAP_INITIAL_ROWS, remaining)} 行
          </button>
          <button
            type="button"
            className="btn sm"
            onClick={() => setLimit(items.length)}
          >
            显示全部
          </button>
        </div>
      ) : null}
    </div>
  );
}

function CodeLineList<T>({
  items,
  wrap,
  scrollRef,
  className,
  keyOf,
  renderRow,
}: {
  items: readonly T[];
  wrap: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  className: string;
  keyOf: (item: T, index: number) => string | number;
  renderRow: (item: T, index: number) => React.ReactNode;
}): React.ReactElement {
  if (wrap) {
    return (
      <WrappedChunkedLines
        items={items}
        className={className}
        keyOf={keyOf}
        renderRow={renderRow}
      />
    );
  }
  if (items.length >= VIRTUAL_LINE_MIN) {
    return (
      <VirtualFixedLines
        items={items}
        scrollRef={scrollRef}
        className={className}
        keyOf={keyOf}
        renderRow={renderRow}
      />
    );
  }
  return (
    <div className={className}>
      {items.map((item: T, i: number) => (
        <React.Fragment key={keyOf(item, i)}>{renderRow(item, i)}</React.Fragment>
      ))}
    </div>
  );
}

/* ---------- 0.5 共享 >512 KiB 琥珀色截断条 ---------- */

export const ArtifactTruncationBar: React.FC<{
  result: ArtifactFetchText;
  sliceLoading: boolean;
  downloading: boolean;
  onSelectSlice: (slice: 'head' | 'tail') => void;
  onDownloadFull: () => void;
}> = React.memo(function ArtifactTruncationBar({ result, sliceLoading, downloading, onSelectSlice, onDownloadFull }) {
  if (!result.truncated) return null;
  const info = formatArtifactSliceInfo(result);
  return (
    <div className="ad-trunc-bar" role="status" data-testid="artifact-truncation-bar">
      <div className="ad-trunc-l">
        <AlertTriangle className="ad-trunc-ic" strokeWidth={1.7} aria-hidden="true" />
        <span className="ad-trunc-tx">{info.headline}</span>
      </div>
      <div className="ad-trunc-r">
        <div className="ad-seg" role="tablist" aria-label="切换查看区间">
          <button
            type="button"
            role="tab"
            aria-selected={result.slice === 'head'}
            className={`ad-seg-btn short${result.slice === 'head' ? ' is-on' : ''}`}
            disabled={sliceLoading}
            data-testid="artifact-slice-head"
            onClick={() => onSelectSlice('head')}
          >
            开头片段
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={result.slice === 'tail'}
            className={`ad-seg-btn short${result.slice === 'tail' ? ' is-on' : ''}`}
            disabled={sliceLoading}
            data-testid="artifact-slice-tail"
            onClick={() => onSelectSlice('tail')}
          >
            末尾片段
          </button>
        </div>
        <button
          type="button"
          className="ad-act-btn short"
          disabled={downloading}
          data-testid="artifact-download-full"
          onClick={onDownloadFull}
        >
          {downloading ? <Loader2 className="spin" aria-hidden="true" /> : <Download strokeWidth={1.6} aria-hidden="true" />}
          <span>{downloading ? '准备下载…' : '下载完整文件'}</span>
        </button>
      </div>
    </div>
  );
});

/* ---------- 1. Markdown 暖石阅读器 + 大文档源码降载 + 折叠目录 + 划词引用 ---------- */

export const ArtifactMarkdownView: React.FC<{
  text: string;
  name: string;
  link?: string;
  topicKey: string;
  topicReadOnly: boolean;
  toc: ArtifactTocResult;
  tocOpen: boolean;
  onCloseToc: () => void;
  largeMarkdown: boolean;
  renderAsRaw: boolean;
  wrap: boolean;
  onSetRenderAsRaw: (raw: boolean) => void;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onScrollPosition?: (scrollTop: number) => void;
}> = React.memo(function ArtifactMarkdownView({
  text,
  name,
  link,
  topicKey,
  topicReadOnly,
  toc,
  tocOpen,
  onCloseToc,
  largeMarkdown,
  renderAsRaw,
  wrap,
  onSetRenderAsRaw,
  scrollRef,
  onScrollPosition,
}) {
  const headings: ArtifactMarkdownHeading[] = toc.headings;
  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [sel, setSel] = useState<{ text: string; x: number; y: number } | null>(null);
  const byteSize: number = useMemo(() => (largeMarkdown ? utf8ByteLength(text) : 0), [largeMarkdown, text]);

  useEffect(() => {
    setSel(null);
    setActiveIdx(0);
  }, [text, renderAsRaw]);

  // 划词监听：允许一键「引用到当前话题输入框」或「复制」
  useEffect(() => {
    if (!text || renderAsRaw) {
      setSel(null);
      return undefined;
    }
    const updateSel = (): void => {
      const root: HTMLDivElement | null = scrollRef.current;
      if (!root) return;
      const selection: Selection | null = window.getSelection();
      if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
        setSel(null);
        return;
      }
      const range: Range = selection.getRangeAt(0);
      if (!root.contains(range.commonAncestorContainer)) {
        setSel(null);
        return;
      }
      const picked: string = selection.toString().trim();
      if (!picked) {
        setSel(null);
        return;
      }
      const rect: DOMRect = range.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) {
        setSel(null);
        return;
      }
      const pt = clampSelectionCoords(
        rect,
        { width: window.innerWidth, height: window.innerHeight, top: scrollRef.current?.getBoundingClientRect().top ?? 0 },
        240,
      );
      setSel({ text: picked, x: pt.x, y: pt.y });
    };
    const clearOutside = (e: PointerEvent): void => {
      const target = e.target as Element | null;
      if (target?.closest('[data-testid="artifact-selection-bar"]')) return;
      if (scrollRef.current?.contains(target)) return;
      setSel(null);
    };
    document.addEventListener('mouseup', updateSel);
    document.addEventListener('touchend', updateSel);
    document.addEventListener('keyup', updateSel);
    document.addEventListener('pointerdown', clearOutside, true);
    return () => {
      document.removeEventListener('mouseup', updateSel);
      document.removeEventListener('touchend', updateSel);
      document.removeEventListener('keyup', updateSel);
      document.removeEventListener('pointerdown', clearOutside, true);
    };
  }, [text, renderAsRaw, scrollRef]);

  const jumpHeading = useCallback((h: ArtifactMarkdownHeading, collapseAfter: boolean): void => {
    const root: HTMLDivElement | null = scrollRef.current;
    if (!root) return;
    const nodes: NodeListOf<HTMLElement> = root.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, h6');
    const el: HTMLElement | undefined = nodes[h.index];
    if (!el) return;
    setActiveIdx(h.index);
    el.scrollIntoView({ behavior: scrollBehavior(), block: 'start' });
    if (collapseAfter) onCloseToc();
  }, [scrollRef, onCloseToc]);

  const handleQuote = (): void => {
    if (!sel || !topicKey || topicReadOnly) return;
    const snippet: string = buildArtifactQuoteSnippet({ name, text: sel.text, link });
    if (!snippet) return;
    dispatchNoteComposerInsert(topicKey, snippet);
    window.getSelection()?.removeAllRanges();
    setSel(null);
    toast.success('已引用到当前话题输入框');
  };

  const handleCopySel = (): void => {
    if (!sel) return;
    void copyText(sel.text, { readonly: true }).then((ok: boolean) => {
      if (ok) toast.success('已复制选中内容');
      else toast.error('没复制上，请手动复制');
    });
    window.getSelection()?.removeAllRanges();
    setSel(null);
  };

  if (renderAsRaw) {
    return (
      <div className="ad-md-raw-wrap" data-testid="artifact-renderer-md" data-md-mode="raw">
        <div className="ad-sub-note is-action" data-testid="artifact-md-large-banner" data-preview-stay="1">
          <FileCode2 strokeWidth={1.6} aria-hidden="true" />
          <span>
            这份 Markdown 较大（{fileSize(byteSize)}），为避免卡顿已默认按源码虚拟滚动展示。
          </span>
          <button
            type="button"
            className="btn sm"
            data-testid="artifact-md-force-render"
            onClick={() => onSetRenderAsRaw(false)}
          >
            按 Markdown 渲染
          </button>
        </div>
        <div
          ref={scrollRef}
          className="ad-code-scroll"
          onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
        >
          <PlainNumberedLines text={text} wrap={wrap} scrollRef={scrollRef} />
        </div>
      </div>
    );
  }

  const hasToc: boolean = headings.length > 0;

  return (
    <div className={`ad-md-layout${hasToc && tocOpen ? ' has-toc' : ''}`} data-testid="artifact-renderer-md" data-md-mode="rich">
      {hasToc && tocOpen ? (
        <aside className="ad-md-toc" aria-label="文档目录" data-testid="artifact-md-toc">
          <div className="ad-md-toc-hd">
            <ListTree strokeWidth={1.6} aria-hidden="true" />
            <span>
              {toc.truncated ? `目录（前 ${headings.length} / 共 ${toc.total}）` : `目录（${toc.total}）`}
            </span>
          </div>
          <nav className="ad-md-toc-list">
            {headings.map((h: ArtifactMarkdownHeading) => (
              <button
                key={h.index}
                type="button"
                className={`ad-md-toc-item lv-${Math.min(6, Math.max(1, h.level))}${activeIdx === h.index ? ' is-on' : ''}`}
                title={h.text}
                onClick={() => jumpHeading(h, false)}
              >
                {h.text}
              </button>
            ))}
          </nav>
        </aside>
      ) : null}

      <div
        ref={scrollRef}
        className="ad-md-scroll"
        onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
      >
        {largeMarkdown ? (
          <div className="ad-md-rich-bar" data-preview-stay="1">
            <span>正在渲染大文档（{fileSize(byteSize)}），滚动如感卡顿可随时切回高速源码视图</span>
            <button
              type="button"
              className="btn sm"
              data-testid="artifact-md-back-raw"
              onClick={() => onSetRenderAsRaw(true)}
            >
              切回源码
            </button>
          </div>
        ) : null}
        <article className="ad-md-article">
          <NoteExcerptCtx.Provider value={null}>
            <Md body={text} dim={false} cacheable={false} />
          </NoteExcerptCtx.Provider>
        </article>
      </div>

      {sel ? (
        <div
          className="sel-bar ad-selbar"
          role="toolbar"
          aria-label="划词操作"
          data-testid="artifact-selection-bar"
          style={{ left: sel.x, top: sel.y }}
          onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
        >
          {topicKey && !topicReadOnly ? (
            <button
              type="button"
              className="sel-bar-btn"
              data-testid="artifact-quote-btn"
              onClick={handleQuote}
            >
              <Quote strokeWidth={1.6} aria-hidden="true" />
              <span>引用到输入框</span>
            </button>
          ) : null}
          <button
            type="button"
            className="sel-bar-btn"
            data-testid="artifact-sel-copy-btn"
            onClick={handleCopySel}
          >
            <Copy strokeWidth={1.6} aria-hidden="true" />
            <span>复制</span>
          </button>
        </div>
      ) : null}
    </div>
  );
});

/* ---------- 2. Unified Diff / Patch 虚拟滚动渲染器 ---------- */

function splitFilePath(fullPath: string): { base: string; dir: string } {
  const idx: number = fullPath.lastIndexOf('/');
  if (idx < 0) return { base: fullPath, dir: '' };
  return { base: fullPath.slice(idx + 1), dir: fullPath.slice(0, idx) };
}

function diffStatusBadge(status: DiffFile['status']): string {
  switch (status) {
    case 'added':
      return 'A';
    case 'deleted':
      return 'D';
    case 'renamed':
      return 'R';
    case 'binary':
      return 'B';
    default:
      return 'M';
  }
}

type DiffFlatRow =
  | { kind: 'header'; id: string; file: DiffFile }
  | { kind: 'line'; id: string; fileId: string; line: DiffLine }
  | { kind: 'spacer'; id: string };

function flattenDiffRows(files: readonly DiffFile[]): {
  rows: DiffFlatRow[];
  fileRowIndex: Map<string, number>;
} {
  const rows: DiffFlatRow[] = [];
  const fileRowIndex = new Map<string, number>();
  for (let fi = 0; fi < files.length; fi += 1) {
    const f: DiffFile = files[fi];
    fileRowIndex.set(f.id, rows.length);
    rows.push({ kind: 'header', id: `h:${f.id}`, file: f });
    for (let li = 0; li < f.lines.length; li += 1) {
      rows.push({ kind: 'line', id: `l:${f.id}:${li}`, fileId: f.id, line: f.lines[li] });
    }
    if (fi < files.length - 1) {
      rows.push({ kind: 'spacer', id: `s:${f.id}` });
    }
  }
  return { rows, fileRowIndex };
}

const DiffRowView: React.FC<{ row: DiffFlatRow }> = React.memo(function DiffRowView({ row }) {
  if (row.kind === 'spacer') {
    return <div className="ad-diff-spacer" aria-hidden="true" />;
  }
  if (row.kind === 'header') {
    const f: DiffFile = row.file;
    const label: string = f.oldPath ? `${f.oldPath} → ${f.path}` : f.path;
    return (
      <div className="ad-diff-fhd ad-diff-fhd-row" data-diff-file={f.path}>
        <span className={`ad-diff-st is-${f.status}`}>{diffStatusBadge(f.status)}</span>
        <span className="ad-diff-fpath" title={label}>{label}</span>
        <span className="ad-diff-stat">
          <span className="is-add">+{f.added}</span>
          <span className="is-del">-{f.deleted}</span>
        </span>
      </div>
    );
  }
  const line: DiffLine = row.line;
  return (
    <div className={`ad-dl-row is-${line.kind}`}>
      <span className="ad-dl-num">{line.oldNum ?? ''}</span>
      <span className="ad-dl-num">{line.newNum ?? ''}</span>
      <span className="ad-dl-sign">
        {line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ''}
      </span>
      <span className="ad-dl-code">{line.text || '\u00a0'}</span>
    </div>
  );
});

const VirtualizedDiffBody: React.FC<{
  rows: readonly DiffFlatRow[];
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onVirtualizer: (v: Virtualizer<HTMLDivElement, Element> | null) => void;
}> = React.memo(function VirtualizedDiffBody({ rows, scrollRef, onVirtualizer }) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [margin, setMargin] = useState<number>(0);

  useLayoutEffect(() => {
    const m: number = measureScrollMargin(boxRef.current, scrollRef.current);
    setMargin((cur: number) => (Math.abs(cur - m) < 1 ? cur : m));
  }, [rows.length, scrollRef]);

  const v = useVirtualizer<HTMLDivElement, Element>({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (i: number) => {
      const k = rows[i]?.kind;
      return k === 'header' ? DIFF_HEADER_PX : k === 'spacer' ? DIFF_SPACER_PX : LINE_HEIGHT_PX;
    },
    getItemKey: (i: number) => rows[i].id,
    overscan: 24,
    scrollMargin: margin,
    initialRect: { width: 0, height: typeof window === 'undefined' ? 800 : window.innerHeight },
    observeElementRect: observeRectShown,
  });

  useLayoutEffect(() => {
    onVirtualizer(v);
    return () => onVirtualizer(null);
  }, [v, onVirtualizer]);

  const vis = v.getVirtualItems();
  const top: number = vis.length ? vis[0].start - margin : 0;

  return (
    <div ref={boxRef} className="ad-diff-vlist" style={{ height: v.getTotalSize() }}>
      <div className="ad-vlist-win ad-diff-vwin" style={{ transform: `translateY(${top}px)` }}>
        {vis.map((vi) => (
          <DiffRowView key={vi.key} row={rows[vi.index]} />
        ))}
      </div>
    </div>
  );
});

export const ArtifactDiffView: React.FC<{
  text: string;
  mode: 'diff' | 'raw';
  treeOpen: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onScrollPosition?: (scrollTop: number) => void;
}> = React.memo(function ArtifactDiffView({ text, mode, treeOpen, scrollRef, onScrollPosition }) {
  const parsed: ParsedDiff = useMemo(() => parseUnifiedDiff(text), [text]);
  const { rows: flatRows, fileRowIndex } = useMemo(() => flattenDiffRows(parsed.files), [parsed.files]);
  const [activeFileId, setActiveFileId] = useState<string>('');
  const virtRef = useRef<Virtualizer<HTMLDivElement, Element> | null>(null);
  const fileElRefs = useRef<Map<string, HTMLElement>>(new Map());
  const useVirtual: boolean = flatRows.length >= VIRTUAL_LINE_MIN;

  useEffect(() => {
    setActiveFileId(parsed.files[0]?.id ?? '');
  }, [parsed]);

  const handleVirtualizer = useCallback((v: Virtualizer<HTMLDivElement, Element> | null): void => {
    virtRef.current = v;
  }, []);

  const jumpFile = useCallback((id: string): void => {
    setActiveFileId(id);
    if (useVirtual) {
      const idx: number | undefined = fileRowIndex.get(id);
      if (idx !== undefined && virtRef.current) {
        virtRef.current.scrollToIndex(idx, { align: 'start' });
      }
      return;
    }
    const el: HTMLElement | undefined = fileElRefs.current.get(id);
    el?.scrollIntoView({ behavior: scrollBehavior(), block: 'start' });
  }, [useVirtual, fileRowIndex]);

  if (mode === 'raw' || parsed.files.length === 0) {
    return (
      <div
        ref={scrollRef}
        className="ad-code-scroll"
        data-testid={mode === 'raw' ? 'artifact-renderer-diff-raw' : 'artifact-renderer-diff'}
        onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
      >
        <PlainNumberedLines text={text} wrap={false} scrollRef={scrollRef} />
      </div>
    );
  }

  return (
    <div className={`ad-diff-layout${treeOpen ? ' has-tree' : ''}`} data-testid="artifact-renderer-diff">
      {treeOpen ? (
        <aside className="ad-diff-tree" aria-label="变更文件树" data-testid="artifact-diff-tree">
          <div className="ad-diff-tree-hd">
            <span className="ad-diff-tree-ttl short">{parsed.files.length} 个文件</span>
            <span className="ad-diff-stat">
              <span className="is-add">+{parsed.totalAdded}</span>
              <span className="is-del">-{parsed.totalDeleted}</span>
            </span>
          </div>
          <ul className="ad-diff-tree-ul">
            {parsed.files.map((f: DiffFile) => {
              const { base, dir } = splitFilePath(f.path);
              return (
                <li key={f.id}>
                  <button
                    type="button"
                    className={`ad-diff-tree-item${activeFileId === f.id ? ' is-on' : ''}`}
                    title={f.path}
                    onClick={() => jumpFile(f.id)}
                  >
                    <span className={`ad-diff-st is-${f.status}`}>{diffStatusBadge(f.status)}</span>
                    <span className="ad-diff-name-col">
                      <span className="ad-diff-base">{base}</span>
                      {dir ? <span className="ad-diff-dir">{dir}</span> : null}
                    </span>
                    <span className="ad-diff-stat">
                      {f.added > 0 ? <span className="is-add">+{f.added}</span> : null}
                      {f.deleted > 0 ? <span className="is-del">-{f.deleted}</span> : null}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </aside>
      ) : null}

      <div
        ref={scrollRef}
        className="ad-diff-main"
        onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
      >
        {parsed.preamble.length > 0 ? (
          <details className="ad-diff-preamble">
            <summary>补丁说明（{parsed.preamble.length} 行）</summary>
            <pre className="ad-diff-preamble-body">{parsed.preamble.join('\n')}</pre>
          </details>
        ) : null}

        {useVirtual ? (
          <VirtualizedDiffBody
            rows={flatRows}
            scrollRef={scrollRef}
            onVirtualizer={handleVirtualizer}
          />
        ) : (
          parsed.files.map((f: DiffFile) => (
            <section
              key={f.id}
              ref={(el: HTMLElement | null) => {
                if (el) fileElRefs.current.set(f.id, el);
                else fileElRefs.current.delete(f.id);
              }}
              className="ad-diff-file"
              data-diff-file={f.path}
            >
              <div className="ad-diff-fhd">
                <span className={`ad-diff-st is-${f.status}`}>{diffStatusBadge(f.status)}</span>
                <span className="ad-diff-fpath" title={f.oldPath ? `${f.oldPath} → ${f.path}` : f.path}>
                  {f.oldPath ? `${f.oldPath} → ${f.path}` : f.path}
                </span>
                <span className="ad-diff-stat">
                  <span className="is-add">+{f.added}</span>
                  <span className="is-del">-{f.deleted}</span>
                </span>
              </div>
              <div className="ad-diff-body">
                <div className="ad-diff-rows">
                  {f.lines.map((line: DiffLine, idx: number) => (
                    <div key={idx} className={`ad-dl-row is-${line.kind}`}>
                      <span className="ad-dl-num">{line.oldNum ?? ''}</span>
                      <span className="ad-dl-num">{line.newNum ?? ''}</span>
                      <span className="ad-dl-sign">
                        {line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ''}
                      </span>
                      <span className="ad-dl-code">{line.text || '\u00a0'}</span>
                    </div>
                  ))}
                </div>
              </div>
            </section>
          ))
        )}
      </div>
    </div>
  );
});

/* ---------- 3. Log / JSON / 代码 / SVG 源码渲染器 ---------- */

interface HastNode {
  type: string;
  value?: string;
  tagName?: string;
  properties?: { className?: string[] | string };
  children?: HastNode[];
}
interface Low {
  registered: (lang: string) => boolean;
  highlight: (lang: string, code: string) => HastNode;
}

let lowPromise: Promise<Low> | null = null;
const loadLowlight = (): Promise<Low> => {
  lowPromise ??= import('lowlight').then((m) => m.createLowlight(m.common) as unknown as Low);
  return lowPromise;
};

function renderHast(node: HastNode, key: React.Key): React.ReactNode {
  if (node.type === 'text') return node.value ?? '';
  const kids: React.ReactNode[] = (node.children ?? []).map((c: HastNode, i: number) => renderHast(c, i));
  if (node.type !== 'element') return <React.Fragment key={key}>{kids}</React.Fragment>;
  const cls = node.properties?.className;
  return (
    <span key={key} className={Array.isArray(cls) ? cls.join(' ') : cls}>
      {kids}
    </span>
  );
}

/** 纯行号代码/文本列表（不换行走虚拟滚动、换行按 500 行分块 content-visibility: auto） */
export const PlainNumberedLines: React.FC<{
  text: string;
  wrap: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
}> = React.memo(function PlainNumberedLines({ text, wrap, scrollRef }) {
  const lines: string[] = useMemo(() => {
    if (!text) return [];
    const arr: string[] = text.replace(/\r\n/gu, '\n').split('\n');
    if (arr.length > 1 && arr[arr.length - 1] === '') arr.pop();
    return arr;
  }, [text]);

  const keyOf = useCallback((_line: string, i: number) => i, []);
  const renderRow = useCallback((line: string, i: number) => (
    <div className="ad-cl">
      <span className="ad-cl-n">{i + 1}</span>
      <span className="ad-cl-t">{line || '\u00a0'}</span>
    </div>
  ), []);

  return (
    <CodeLineList
      items={lines}
      wrap={wrap}
      scrollRef={scrollRef}
      className="ad-code-lines"
      keyOf={keyOf}
      renderRow={renderRow}
    />
  );
});

/** 语法高亮代码块（≤ 120 KiB 且 ≤ 3000 行按需异步加载 lowlight，超大或多行回退虚拟滚动纯文本） */
const HighlightedCodeBlock: React.FC<{
  text: string;
  lang: string;
  wrap: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
}> = React.memo(function HighlightedCodeBlock({ text, lang, wrap, scrollRef }) {
  const lineCount: number = useMemo(() => {
    if (!text) return 0;
    const arr: string[] = text.replace(/\r\n/gu, '\n').split('\n');
    return arr.length > 1 && arr[arr.length - 1] === '' ? arr.length - 1 : arr.length;
  }, [text]);

  const canHighlight: boolean = Boolean(
    lang
    && text.length > 0
    && text.length <= HIGHLIGHT_MAX_CHARS
    && lineCount <= HIGHLIGHT_MAX_LINES,
  );
  const [tree, setTree] = useState<HastNode | null>(null);

  useEffect(() => {
    setTree(null);
    if (!canHighlight) return undefined;
    let alive = true;
    loadLowlight()
      .then((low: Low) => {
        if (!alive || !low.registered(lang)) return;
        setTree(low.highlight(lang, text));
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [text, lang, canHighlight]);

  const rendered: React.ReactNode = useMemo(() => (tree ? renderHast(tree, 'root') : null), [tree]);

  if (!canHighlight || !rendered) {
    return <PlainNumberedLines text={text} wrap={wrap} scrollRef={scrollRef} />;
  }

  return (
    <div className={`ad-hl-wrap mdk${wrap ? ' is-wrap' : ''}`}>
      <div className="ad-hl-gutter" aria-hidden="true">
        {Array.from({ length: lineCount }, (_, i: number) => (
          <span key={i}>{i + 1}</span>
        ))}
      </div>
      <pre className="ad-hl-pre">
        <code className="hljs">{rendered}</code>
      </pre>
    </div>
  );
});

/* ---------- 3A. Log 渲染器（虚拟滚动 + 独立 key 秒切只看 ERROR） ---------- */

export const ArtifactLogView: React.FC<{
  parsed: ParsedLogLines;
  truncated: boolean;
  slice: 'full' | 'head' | 'tail';
  errorOnly: boolean;
  wrap: boolean;
  onShowAll: () => void;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onScrollPosition?: (scrollTop: number) => void;
}> = React.memo(function ArtifactLogView({
  parsed,
  truncated,
  slice,
  errorOnly,
  wrap,
  onShowAll,
  scrollRef,
  onScrollPosition,
}) {
  const shownLines: LogLine[] = useMemo(
    () => (errorOnly ? filterErrorLogLines(parsed.lines) : parsed.lines),
    [errorOnly, parsed.lines],
  );

  const keyOf = useCallback((row: LogLine) => row.num, []);
  const renderRow = useCallback((row: LogLine) => (
    <div className={`ad-cl is-log-${row.level}`}>
      <span className="ad-cl-n">{row.num}</span>
      <span className="ad-cl-t">{row.text || '\u00a0'}</span>
    </div>
  ), []);

  const sliceLineNote: string = truncated && slice === 'tail'
    ? parsed.droppedLeadingPartial
      ? '当前展示末尾片段（已略去开头残缺半行），左侧行号为当前片段内的行序。'
      : '当前展示末尾片段，左侧行号为当前片段内的行序。'
    : truncated && slice === 'head'
      ? '当前展示开头片段，左侧行号为当前片段内的行序。'
      : '';

  return (
    <div
      ref={scrollRef}
      className="ad-code-scroll"
      data-testid="artifact-renderer-log"
      onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
    >
      {sliceLineNote ? (
        <div className="ad-sub-note" data-testid="artifact-log-slice-note">{sliceLineNote}</div>
      ) : null}
      {errorOnly && shownLines.length === 0 ? (
        <div className="ad-empty-inline" data-testid="log-no-error">
          <Filter strokeWidth={1.6} aria-hidden="true" />
          <span>当前展示片段（共 {parsed.lines.length} 行）未发现 ERROR 日志</span>
          <button type="button" className="btn sm" onClick={onShowAll}>
            显示全部
          </button>
        </div>
      ) : (
        <CodeLineList
          key={errorOnly ? 'err' : 'all'}
          items={shownLines}
          wrap={wrap}
          scrollRef={scrollRef}
          className="ad-code-lines ad-log-lines"
          keyOf={keyOf}
          renderRow={renderRow}
        />
      )}
    </div>
  );
});

/* ---------- 3B. JSON 格式化折叠树（5000 行全部展开预算上限 + 超深嵌套区分提示） ---------- */

const JsonNodeRow: React.FC<{
  path: string;
  label?: string;
  value: unknown;
  depth: number;
  expandGen: { mode: 'default' | 'all' | 'none'; seq: number };
  expandedPaths: ReadonlySet<string> | null;
}> = React.memo(function JsonNodeRow({ path, label, value, depth, expandGen, expandedPaths }) {
  const isArr: boolean = Array.isArray(value);
  const isObj: boolean = value !== null && typeof value === 'object' && !isArr;
  const isBranch: boolean = isArr || isObj;
  const entries: [string, unknown][] = useMemo(() => {
    if (isArr) return (value as unknown[]).map((v: unknown, i: number): [string, unknown] => [String(i), v]);
    if (isObj) return Object.entries(value as Record<string, unknown>);
    return [];
  }, [isArr, isObj, value]);

  const defaultOpen: boolean = depth < 2 && entries.length <= 80;
  const [open, setOpen] = useState<boolean>(defaultOpen);
  const [limit, setLimit] = useState<number>(JSON_CHILDREN_PAGE);

  useEffect(() => {
    if (expandGen.seq === 0) return;
    if (expandGen.mode === 'all') {
      setOpen(expandedPaths ? expandedPaths.has(path) : true);
    } else if (expandGen.mode === 'none') {
      setOpen(depth === 0);
    }
  }, [expandGen, depth, path, expandedPaths]);

  if (!isBranch) {
    let valNode: React.ReactNode;
    if (typeof value === 'string') {
      valNode = <span className="ad-jv-str">{JSON.stringify(value)}</span>;
    } else if (typeof value === 'number') {
      valNode = <span className="ad-jv-num">{String(value)}</span>;
    } else if (typeof value === 'boolean') {
      valNode = <span className="ad-jv-bool">{String(value)}</span>;
    } else {
      valNode = <span className="ad-jv-null">null</span>;
    }
    return (
      <div className="ad-jn-leaf" style={{ paddingLeft: depth * 16 + 18 }}>
        {label !== undefined ? (
          <>
            <span className="ad-jk">{JSON.stringify(label)}</span>
            <span className="ad-jp">: </span>
          </>
        ) : null}
        {valNode}
      </div>
    );
  }

  const openBrace: string = isArr ? '[' : '{';
  const closeBrace: string = isArr ? ']' : '}';
  const empty: boolean = entries.length === 0;
  const visibleEntries: [string, unknown][] = entries.slice(0, limit);
  const hiddenCount: number = entries.length - visibleEntries.length;

  return (
    <div className="ad-jn-branch">
      <button
        type="button"
        className="ad-jn-toggle"
        style={{ paddingLeft: depth * 16 }}
        aria-expanded={!empty && open}
        disabled={empty}
        onClick={() => setOpen((v: boolean) => !v)}
      >
        <span className="ad-jn-chev" aria-hidden="true">
          {empty ? null : open ? <ChevronDown /> : <ChevronRight />}
        </span>
        {label !== undefined ? (
          <>
            <span className="ad-jk">{JSON.stringify(label)}</span>
            <span className="ad-jp">: </span>
          </>
        ) : null}
        <span className="ad-jp">{openBrace}</span>
        {empty ? (
          <span className="ad-jp">{closeBrace}</span>
        ) : !open ? (
          <>
            <span className="ad-jn-sum">{isArr ? `${entries.length} 项` : `${entries.length} 个字段`}</span>
            <span className="ad-jp">{closeBrace}</span>
          </>
        ) : null}
      </button>
      {!empty && open ? (
        <div className="ad-jn-kids">
          {visibleEntries.map(([k, v]: [string, unknown]) => (
            <JsonNodeRow
              key={k}
              path={`${path}.${k}`}
              label={isArr ? undefined : k}
              value={v}
              depth={depth + 1}
              expandGen={expandGen}
              expandedPaths={expandedPaths}
            />
          ))}
          {hiddenCount > 0 ? (
            <button
              type="button"
              className="ad-jn-more"
              style={{ paddingLeft: (depth + 1) * 16 + 18 }}
              onClick={() => setLimit((n: number) => n + JSON_CHILDREN_PAGE)}
            >
              展开其余 {hiddenCount} 项
            </button>
          ) : null}
          <div className="ad-jn-close" style={{ paddingLeft: depth * 16 + 18 }}>
            <span className="ad-jp">{closeBrace}</span>
          </div>
        </div>
      ) : null}
    </div>
  );
});

export const ArtifactJsonView: React.FC<{
  text: string;
  parsed: JsonParseOutcome;
  mode: 'tree' | 'raw';
  wrap: boolean;
  expandGen: { mode: 'default' | 'all' | 'none'; seq: number };
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onScrollPosition?: (scrollTop: number) => void;
}> = React.memo(function ArtifactJsonView({ text, parsed, mode, wrap, expandGen, scrollRef, onScrollPosition }) {
  const expandPlan = useMemo(() => {
    if (!parsed.ok || mode !== 'tree' || expandGen.mode !== 'all') return null;
    return planJsonExpandAll(parsed.value, JSON_EXPAND_ALL_MAX_ROWS, JSON_CHILDREN_PAGE);
  }, [parsed, mode, expandGen.mode]);

  if (parsed.ok === false) {
    const note: string = parsed.reason === 'truncated'
      ? '文件已截断，按源码逐行展示'
      : parsed.reason === 'jsonl'
        ? 'JSONL 逐行记录格式，按源码展示'
        : parsed.reason === 'too_deep'
          ? 'JSON 嵌套层级过深，无法展开结构树，已按源码展示'
          : '内容不是完整 JSON，按源码展示';
    return (
      <div
        ref={scrollRef}
        className="ad-code-scroll"
        data-testid="artifact-renderer-json"
        onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
      >
        <div className="ad-sub-note">{note}</div>
        <HighlightedCodeBlock text={text} lang="json" wrap={wrap} scrollRef={scrollRef} />
      </div>
    );
  }

  if (mode === 'raw') {
    return (
      <div
        ref={scrollRef}
        className="ad-code-scroll"
        data-testid="artifact-renderer-json-raw"
        onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
      >
        <HighlightedCodeBlock text={parsed.formatted} lang="json" wrap={wrap} scrollRef={scrollRef} />
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      className="ad-json-scroll"
      data-testid="artifact-renderer-json"
      onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
    >
      {expandPlan?.truncated ? (
        <div className="ad-sub-note" data-testid="artifact-json-expand-capped">
          节点较多，全部展开已按前 {JSON_EXPAND_ALL_MAX_ROWS} 行上限截停，其余分支可手动点击展开。
        </div>
      ) : null}
      <div className="ad-json-tree">
        <JsonNodeRow
          path="root"
          value={parsed.value}
          depth={0}
          expandGen={expandGen}
          expandedPaths={expandPlan?.expandedPaths ?? null}
        />
      </div>
    </div>
  );
});

/* ---------- 3C. 代码 / SVG 源码 / 纯文本 ---------- */

export const ArtifactSourceView: React.FC<{
  text: string;
  name: string;
  ext: string;
  isSvg: boolean;
  wrap: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onScrollPosition?: (scrollTop: number) => void;
}> = React.memo(function ArtifactSourceView({ text, name, ext, isSvg, wrap, scrollRef, onScrollPosition }) {
  const lang: string = isSvg ? 'xml' : highlightLangForExt(ext, name);
  return (
    <div
      ref={scrollRef}
      className="ad-code-scroll"
      data-testid={isSvg ? 'artifact-renderer-svg-source' : 'artifact-renderer-code'}
      onScroll={(e: React.UIEvent<HTMLDivElement>) => onScrollPosition?.(e.currentTarget.scrollTop)}
    >
      {isSvg ? (
        <div className="ad-sub-note is-safe" data-testid="artifact-svg-safe-banner">
          <ShieldAlert strokeWidth={1.6} aria-hidden="true" />
          <span>SVG 文件只按源码安全展示，不会渲染成图片或执行内联脚本。</span>
        </div>
      ) : null}
      <HighlightedCodeBlock text={text} lang={lang} wrap={wrap} scrollRef={scrollRef} />
    </div>
  );
});

/* ---------- 4. 图片查看器（受鉴权 /api/images/:id?v=full + ZoomStage 缩放） ---------- */

export const ArtifactImageView: React.FC<{
  image: ArtifactFetchImage;
  link?: string;
}> = React.memo(function ArtifactImageView({ image, link }) {
  // 纵深防线：即使异常后端给 .svg 返回了 image，前端也绝不放进 <img>
  const looksSvg: boolean = image.ext.toLowerCase() === '.svg' || /svg/iu.test(image.mime);
  const [blobUrl, setBlobUrl] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(!looksSvg);
  const [failed, setFailed] = useState<boolean>(false);
  const [attempt, setAttempt] = useState<number>(0);
  const zoomRef = useRef<ZoomHandle>(null);

  useEffect(() => {
    if (looksSvg || !image.image_id) {
      setBlobUrl('');
      setLoading(false);
      return undefined;
    }
    let alive = true;
    let createdUrl = '';
    setLoading(true);
    setFailed(false);
    axiosForBackend({
      url: `/api/images/${encodeURIComponent(image.image_id)}`,
      method: 'GET',
      params: { v: 'full' },
      responseType: 'blob',
    })
      .then((res: { data: unknown }) => {
        if (!alive) return;
        createdUrl = URL.createObjectURL(res.data as Blob);
        setBlobUrl(createdUrl);
        setLoading(false);
      })
      .catch(() => {
        if (!alive) return;
        setFailed(true);
        setLoading(false);
      });
    return () => {
      alive = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [image.image_id, looksSvg, attempt]);

  if (looksSvg) {
    return (
      <ArtifactFallbackView
        kind="denied"
        message="出于安全限制，SVG 不作为图片渲染，请改用源码查看或去飞书云空间打开。"
        name={image.name}
        size={image.size}
        link={link}
      />
    );
  }

  const handleSaveImg = (): void => {
    if (!blobUrl) return;
    const a: HTMLAnchorElement = document.createElement('a');
    a.href = blobUrl;
    a.download = image.name || 'image.webp';
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  return (
    <div className="ad-img-wrap" data-testid="artifact-renderer-image">
      <div className="ad-img-bar">
        <span className="ad-img-meta">
          {image.w > 0 && image.h > 0 ? `${image.w} × ${image.h}` : ''}
          {image.size !== undefined ? `${image.w > 0 && image.h > 0 ? ' · ' : ''}${fileSize(image.size)}` : ''}
        </span>
        <div className="ad-img-ctrls">
          <button
            type="button"
            className="ad-ic-btn"
            aria-label="缩小"
            title="缩小"
            disabled={!blobUrl}
            onClick={() => zoomRef.current?.zoomBy(1 / 1.4)}
          >
            <ZoomOut strokeWidth={1.6} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="ad-act-btn short"
            title="适应画布"
            disabled={!blobUrl}
            onClick={() => zoomRef.current?.reset()}
          >
            <RotateCcw strokeWidth={1.6} aria-hidden="true" />
            <span>适应</span>
          </button>
          <button
            type="button"
            className="ad-ic-btn"
            aria-label="放大"
            title="放大"
            disabled={!blobUrl}
            onClick={() => zoomRef.current?.zoomBy(1.4)}
          >
            <ZoomIn strokeWidth={1.6} aria-hidden="true" />
          </button>
          {blobUrl ? (
            <button type="button" className="ad-act-btn short" onClick={handleSaveImg}>
              <Download strokeWidth={1.6} aria-hidden="true" />
              <span>保存图片</span>
            </button>
          ) : null}
        </div>
      </div>

      <div className="ad-img-stage">
        {loading ? (
          <div className="ad-center-msg">
            <Loader2 className="spin" aria-hidden="true" />
            <span>正在加载图片…</span>
          </div>
        ) : failed || !blobUrl ? (
          <div className="ad-center-msg">
            <AlertTriangle aria-hidden="true" />
            <span>图片没加载出来</span>
            <button type="button" className="btn sm" onClick={() => setAttempt((n: number) => n + 1)}>
              再试一次
            </button>
          </div>
        ) : (
          <ZoomStage
            ref={zoomRef}
            src={blobUrl}
            alt={image.name}
            resetKey={`${image.image_id}:${attempt}`}
            onBackdrop={() => undefined}
          />
        )}
      </div>
    </div>
  );
});

/* ---------- 4B. 二进制文件下载卡（kind === 'file'） ---------- */

export const ArtifactBinaryView: React.FC<{
  file: ArtifactFetchFile;
  link?: string;
  downloading: boolean;
  onDownload: () => void;
}> = React.memo(function ArtifactBinaryView({ file, link, downloading, onDownload }) {
  return (
    <div className="ad-card-stage" data-testid="artifact-renderer-file">
      <div className="ad-state-box">
        <div className="ad-state-head">
          <ArtifactFileIcon name={file.name} ext={file.ext} className="ad-state-ic" />
          <div className="ad-state-titles">
            <div className="ad-state-title">{file.name || '二进制文件'}</div>
            <div className="ad-state-meta">
              {file.size !== undefined ? fileSize(file.size) : ''}
              {file.mime ? `${file.size !== undefined ? ' · ' : ''}${file.mime}` : ''}
            </div>
          </div>
        </div>
        <p className="ad-state-desc">这类二进制文件不支持直接阅读，可以直接下载到本机，或前往飞书云空间查看。</p>
        <div className="ad-state-acts">
          <button
            type="button"
            className="btn sm pri"
            disabled={downloading}
            data-testid="artifact-binary-download"
            onClick={onDownload}
          >
            {downloading ? <Loader2 className="spin" aria-hidden="true" /> : <Download strokeWidth={1.6} aria-hidden="true" />}
            <span>{downloading ? '正在下载…' : '下载文件'}</span>
          </button>
          {link ? (
            <a className="btn sm" href={link} target="_blank" rel="noreferrer" data-testid="artifact-feishu-open">
              <ExternalLink strokeWidth={1.6} aria-hidden="true" />
              <span>在飞书云空间打开</span>
            </a>
          ) : null}
        </div>
      </div>
    </div>
  );
});

/* ---------- 4C. 降级原因卡（离线 / 15s 超时 / 超 20 MB / 目录 / 丢失 / 拒绝 / 渲染异常降级） ---------- */

const FallbackIcon: React.FC<{ kind: ArtifactErrorKind }> = ({ kind }) => {
  switch (kind) {
    case 'offline':
      return <WifiOff className="ad-state-ic is-warn" strokeWidth={1.6} aria-hidden="true" />;
    case 'timeout':
      return <Clock className="ad-state-ic is-warn" strokeWidth={1.6} aria-hidden="true" />;
    case 'is_dir':
      return <FolderOpen className="ad-state-ic" strokeWidth={1.6} aria-hidden="true" />;
    case 'not_found':
      return <FileX2 className="ad-state-ic is-warn" strokeWidth={1.6} aria-hidden="true" />;
    case 'denied':
      return <Lock className="ad-state-ic is-err" strokeWidth={1.6} aria-hidden="true" />;
    default:
      return <AlertTriangle className="ad-state-ic is-warn" strokeWidth={1.6} aria-hidden="true" />;
  }
};

export const ArtifactFallbackView: React.FC<{
  kind: ArtifactErrorKind;
  title?: string;
  message?: string;
  name?: string;
  size?: number;
  link?: string;
  loading?: boolean;
  onRetry?: () => void;
  onViewPlainText?: () => void;
}> = React.memo(function ArtifactFallbackView({
  kind,
  title,
  message,
  name,
  size,
  link,
  loading = false,
  onRetry,
  onViewPlainText,
}) {
  const copy = describeArtifactFallback(kind, message);
  const showRetry: boolean = Boolean(copy.canRetry && onRetry);
  const hasPrimary: boolean = Boolean(onViewPlainText || showRetry);
  return (
    <div className="ad-card-stage" data-testid="artifact-fallback-card" data-fallback-kind={kind}>
      <div className="ad-state-box">
        <div className="ad-state-head">
          <FallbackIcon kind={kind} />
          <div className="ad-state-titles">
            <div className="ad-state-title">{title || copy.title}</div>
            {name || size !== undefined ? (
              <div className="ad-state-meta">
                {name || ''}
                {size !== undefined ? `${name ? ' · ' : ''}${fileSize(size)}` : ''}
              </div>
            ) : null}
          </div>
        </div>
        <p className="ad-state-desc">{copy.detail}</p>
        <div className="ad-state-acts">
          {onViewPlainText ? (
            <button
              type="button"
              className="btn sm pri"
              data-testid="artifact-view-plaintext-btn"
              onClick={onViewPlainText}
            >
              <FileText strokeWidth={1.6} aria-hidden="true" />
              <span>按纯文本查看</span>
            </button>
          ) : null}
          {showRetry ? (
            <button
              type="button"
              className={`btn sm${onViewPlainText ? '' : ' pri'}`}
              disabled={loading}
              data-testid="artifact-retry-btn"
              onClick={onRetry}
            >
              <RefreshCw className={loading ? 'spin' : undefined} strokeWidth={1.6} aria-hidden="true" />
              <span>{loading ? '正在拉取…' : kind === 'offline' ? '重试连接' : '重新拉取'}</span>
            </button>
          ) : null}
          {link ? (
            <a
              className={`btn sm${!hasPrimary ? ' pri' : ''}`}
              href={link}
              target="_blank"
              rel="noreferrer"
              data-testid="artifact-fallback-feishu"
            >
              <ExternalLink strokeWidth={1.6} aria-hidden="true" />
              <span>在飞书云空间打开</span>
            </a>
          ) : null}
        </div>
      </div>
    </div>
  );
});
