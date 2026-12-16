import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Copy, Maximize2, X } from 'lucide-react';
import { toast } from 'sonner';
import { observeResize } from './feedWindow';
import './table.css';

export interface TableSize {
  rows: number;
  cols: number;
}

interface TableCellLike {
  innerText?: string;
  textContent?: string | null;
  colSpan?: number;
}

interface TableRowLike {
  cells: ArrayLike<TableCellLike>;
}

interface TableSectionLike {
  rows: ArrayLike<TableRowLike>;
}

export interface TableLike {
  tHead?: TableSectionLike | null;
  tBodies?: ArrayLike<TableSectionLike>;
  rows: ArrayLike<TableRowLike>;
}

/** 二维字符串数组格式化为制表符分隔文本（TSV）：单元格内换行与制表符压成单个空格，贴进飞书文档/Excel 列对齐 */
export function formatTableTsv(rows: readonly (readonly string[])[]): string {
  if (!rows.length) return '';
  return rows
    .map((row: readonly string[]) =>
      row
        .map((cell: string) => String(cell ?? '').replace(/[\t\r\n]+/gu, ' ').replace(/\s{2,}/gu, ' ').trim())
        .join('\t'),
    )
    .join('\n');
}

/** 从 DOM 表格提取 TSV 文本 */
export function extractTableTsv(table: TableLike | null | undefined): string {
  if (!table) return '';
  const matrix: string[][] = Array.from(table.rows).map((row: TableRowLike) =>
    Array.from(row.cells).map((cell: TableCellLike) => cell.innerText || cell.textContent || ''),
  );
  return formatTableTsv(matrix);
}

function rowCols(row: TableRowLike | undefined): number {
  if (!row) return 0;
  let total = 0;
  for (const cell of Array.from(row.cells)) {
    total += Math.max(1, Number(cell.colSpan) || 1);
  }
  return total;
}

/** 测量表格的数据行数与列数（有 tbody 时按数据行统计；无 tbody 时按总行统计） */
export function measureTableSize(table: TableLike | null | undefined): TableSize | null {
  if (!table) return null;
  const allRows: TableRowLike[] = Array.from(table.rows);
  if (!allRows.length) return null;
  const bodies: TableSectionLike[] = table.tBodies ? Array.from(table.tBodies) : [];
  let dataRows = 0;
  for (const b of bodies) dataRows += b.rows.length;
  const rows: number = bodies.length > 0 ? dataRows : allRows.length;
  const headRows: TableRowLike[] = table.tHead ? Array.from(table.tHead.rows) : [];
  let cols = 0;
  for (const r of headRows.length ? headRows : allRows) {
    cols = Math.max(cols, rowCols(r));
  }
  if (!cols) {
    for (const r of allRows) cols = Math.max(cols, rowCols(r));
  }
  return rows > 0 || cols > 0 ? { rows, cols } : null;
}

/** 表格顶栏左侧行列计数文案 */
export function formatTableMeta(size: TableSize | null): string {
  if (!size) return '表格';
  return `${size.rows} 行 × ${size.cols} 列`;
}

async function writeClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 某些非 HTTPS 或受限场景下回退 execCommand
  }
  try {
    const ta: HTMLTextAreaElement = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'true');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    ta.style.pointerEvents = 'none';
    document.body.appendChild(ta);
    ta.select();
    const ok: boolean = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

/** 回答里的 Markdown 表格（covey docs/ui.md 2.5 / T292 / W50 UI-A3）：
 * - 独立顶栏显示行列计数 + 一键 TSV 复制（直贴飞书/Excel 对齐列）+ 全屏放大，不压盖表头；
 * - 横向滚动框保留左右缘渐隐与 T292 `<br>` / 行内代码断行，首列保护最小宽度 4.5em。 */
export const MdTable: React.FC<{ children?: React.ReactNode }> = React.memo(function MdTable({ children }) {
  const box = useRef<HTMLDivElement>(null);
  const tableRef = useRef<HTMLTableElement>(null);
  const [edge, setEdge] = useState<{ l: boolean; r: boolean }>({ l: false, r: false });
  const [size, setSize] = useState<TableSize | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const [open, setOpen] = useState<boolean>(false);
  const copyTimer = useRef<number>(0);
  const scrollRaf = useRef<number>(0);

  const measure = useCallback((): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const l: boolean = el.scrollLeft > 2;
    const r: boolean = el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
    setEdge((x) => (x.l === l && x.r === r ? x : { l, r }));
  }, []);

  const onTableScroll = useCallback((): void => {
    if (scrollRaf.current) return;
    scrollRaf.current = window.requestAnimationFrame(() => {
      scrollRaf.current = 0;
      measure();
    });
  }, [measure]);

  const syncSize = useCallback((): void => {
    const next: TableSize | null = measureTableSize(tableRef.current);
    setSize((prev: TableSize | null) =>
      prev && next && prev.rows === next.rows && prev.cols === next.cols ? prev : next,
    );
  }, []);

  useEffect(() => {
    measure();
    syncSize();
    const el: HTMLDivElement | null = box.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const onResize = (): void => {
      measure();
      syncSize();
    };
    const offEl = observeResize(el, onResize);
    const offChild = el.firstElementChild ? observeResize(el.firstElementChild, onResize) : null;
    return () => {
      offEl();
      offChild?.();
    };
  }, [measure, syncSize, children]);

  useEffect(() => () => {
    if (copyTimer.current) window.clearTimeout(copyTimer.current);
    if (scrollRaf.current) window.cancelAnimationFrame(scrollRaf.current);
  }, []);

  const handleCopy = (e: React.MouseEvent): void => {
    e.stopPropagation();
    const tsv: string = extractTableTsv(tableRef.current);
    if (!tsv) return;
    void writeClipboard(tsv).then((ok: boolean) => {
      if (ok) {
        setCopied(true);
        if (copyTimer.current) window.clearTimeout(copyTimer.current);
        copyTimer.current = window.setTimeout(() => setCopied(false), 1600);
      } else {
        toast.error('复制表格失败');
      }
    });
  };

  return (
    <div className="mdt">
      <div className="mdt-bar" data-testid="md-table-bar">
        <span className="mdt-meta" data-testid="md-table-count">{formatTableMeta(size)}</span>
        <span className="mdt-acts">
          <button
            type="button"
            className={`mdt-btn mdt-copy${copied ? ' ok' : ''}`}
            data-testid="md-table-copy"
            onClick={handleCopy}
            title="复制为制表符分隔文本（TSV），可直接粘贴到飞书表格或 Excel"
            aria-label="复制表格（TSV）"
          >
            {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
            <span>{copied ? '已复制' : '复制 TSV'}</span>
          </button>
          <button
            type="button"
            className="mdt-btn mdt-zoom"
            data-testid="md-table-zoom"
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              setOpen(true);
            }}
            title="放大看完整表格"
            aria-label="放大看完整表格"
          >
            <Maximize2 aria-hidden="true" />
            <span>放大</span>
          </button>
        </span>
      </div>
      <div className={`mdt-wrap${edge.l ? ' l' : ''}${edge.r ? ' r' : ''}`}>
        <div className="mdt-scroll" ref={box} onScroll={onTableScroll}>
          <table ref={tableRef}>{children}</table>
        </div>
      </div>
      {open ? <TableModal size={size} onClose={() => setOpen(false)}>{children}</TableModal> : null}
    </div>
  );
});

/** 放大：全屏弹层，表格可以横向、纵向滚；Esc、关闭按钮、点遮罩都能关。挂在 .cv 里，夜航的颜色照用 */
const TableModal: React.FC<{ children?: React.ReactNode; size: TableSize | null; onClose: () => void }> = ({ children, size, onClose }) => {
  const closeRef = useRef<HTMLButtonElement>(null);
  const modalTableRef = useRef<HTMLTableElement>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const copyTimer = useRef<number>(0);

  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', key, true);
    const overflow: string = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeRef.current?.focus();
    return () => {
      window.removeEventListener('keydown', key, true);
      document.body.style.overflow = overflow;
      if (copyTimer.current) window.clearTimeout(copyTimer.current);
    };
  }, [onClose]);

  const handleCopy = (e: React.MouseEvent): void => {
    e.stopPropagation();
    const tsv: string = extractTableTsv(modalTableRef.current);
    if (!tsv) return;
    void writeClipboard(tsv).then((ok: boolean) => {
      if (ok) {
        setCopied(true);
        if (copyTimer.current) window.clearTimeout(copyTimer.current);
        copyTimer.current = window.setTimeout(() => setCopied(false), 1600);
      } else {
        toast.error('复制表格失败');
      }
    });
  };

  const host: Element = document.querySelector('.cv') ?? document.body;
  return createPortal(
    // React 的事件会顺着组件树冒泡到这一轮的行上（点了会收起这一轮）：弹层里的点击一律到此为止
    <div className="mdt-modal" role="dialog" aria-modal="true" aria-label="完整表格" onClick={(e: React.MouseEvent) => { e.stopPropagation(); onClose(); }}>
      <div className="mdt-panel" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div className="mdt-head">
          <span>完整表格{size ? ` · ${formatTableMeta(size)}` : ''}</span>
          <span className="mdt-hint">可以横向、纵向滚动 · Esc 关闭</span>
          <span className="mdt-head-acts">
            <button
              type="button"
              className={`mdt-btn mdt-copy${copied ? ' ok' : ''}`}
              onClick={handleCopy}
              title="复制为制表符分隔文本（TSV）"
              aria-label="复制表格（TSV）"
            >
              {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
              <span>{copied ? '已复制' : '复制 TSV'}</span>
            </button>
            <button type="button" ref={closeRef} className="mdt-close" onClick={(e: React.MouseEvent) => { e.stopPropagation(); onClose(); }} title="关闭（Esc）" aria-label="关闭">
              <X />
            </button>
          </span>
        </div>
        <div className="mdt-body">
          <table ref={modalTableRef}>{children}</table>
        </div>
      </div>
    </div>,
    host,
  );
};
