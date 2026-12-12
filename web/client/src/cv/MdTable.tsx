import React, { useCallback, useContext, useRef, useState } from 'react';
import { BookmarkPlus, Maximize2, X } from 'lucide-react';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { HScroll } from './m/HScroll';
import { CopyButton } from './RichBody';
import { extractTurnContextFromElement, NoteExcerptCtx } from './noteExcerptCtx';
import { tableRowsToMarkdown } from './noteModel';
import './table.css';

/** 表格的字：一行一行、格子之间一个制表符（贴进飞书表格、Excel 列对得上），格子里的换行和制表符换成空格 */
function tableText(table: HTMLTableElement | null | undefined): string {
  if (!table) return '';
  return Array.from(table.rows)
    .map((row: HTMLTableRowElement) =>
      Array.from(row.cells)
        .map((cell: HTMLTableCellElement) => (cell.innerText || cell.textContent || '').replace(/[\t\r\n]+/gu, ' ').trim())
        .join('\t'),
    )
    .join('\n');
}

function tableMarkdown(table: HTMLTableElement | null | undefined): string {
  if (!table) return '';
  const rows: string[][] = Array.from(table.rows).map((row: HTMLTableRowElement) =>
    Array.from(row.cells).map((cell: HTMLTableCellElement) => (cell.innerText || cell.textContent || '').trim()),
  );
  return tableRowsToMarkdown(rows);
}

/** 回答里的 Markdown 表格：双端统一使用 HScroll 透明遮罩渐隐，避免盖住表头或在浅/深卡片底色上露接缝；
 *  顶部轻工具条提供复制、摘录到笔记与全屏放大看完整表格。 */
export const MdTable: React.FC<{ children?: React.ReactNode }> = React.memo(function MdTable({ children }) {
  const excerptCtx = useContext(NoteExcerptCtx);
  const tableRef = useRef<HTMLTableElement>(null);
  const [open, setOpen] = useState<boolean>(false);
  const closeModal = useCallback((): void => setOpen(false), []);

  const handleExcerptTable = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    const tbl = tableRef.current;
    if (!excerptCtx || !tbl || tbl.closest('.mdsaid')) return;
    const md: string = tableMarkdown(tbl);
    if (!md) return;
    const meta = extractTurnContextFromElement(tbl);
    excerptCtx.onExcerpt({ text: md, ...meta, kind: 'table' });
  };

  return (
    <div className="mdt">
      <div className="mdt-bar" data-note-ui="1">
        <CopyButton className="mdt-copy" label="复制表格" text={() => tableText(tableRef.current)} />
        {excerptCtx ? (
          <button
            type="button"
            className="mdt-excerpt"
            data-note-ui="1"
            data-testid="md-table-excerpt"
            onClick={handleExcerptTable}
            title="摘录此表格到笔记"
            aria-label="摘录此表格到笔记"
          >
            <BookmarkPlus strokeWidth={1.6} aria-hidden="true" />
            <span>摘录</span>
          </button>
        ) : null}
        <button
          type="button"
          className="mdt-zoom"
          onClick={(e: React.MouseEvent) => {
            e.stopPropagation();
            setOpen(true);
          }}
          title="放大看完整表格"
          aria-label="放大看完整表格"
        >
          <Maximize2 />
          <span>放大</span>
        </button>
      </div>
      <HScroll className="mdt-scroll" label="表格">
        <table ref={tableRef}>{children}</table>
      </HScroll>
      {open ? <TableModal onClose={closeModal}>{children}</TableModal> : null}
    </div>
  );
});

/** 放大：Base UI 全屏 Dialog，表格可横纵滚动；Esc、关闭按钮、点遮罩与切页都能自动关 */
const TableModal: React.FC<{ children?: React.ReactNode; onClose: () => void }> = ({ children, onClose }) => {
  const modalTable = useRef<HTMLTableElement>(null);

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
        <DialogFullscreenContent
          title="完整表格"
          zLayer="viewer"
          className="mdt-panel"
          backdropClassName="mdt-modal-scrim"
          aria-label="完整表格"
          onClick={(e: React.MouseEvent) => e.stopPropagation()}
        >
          <div className="mdt-head">
            <span>完整表格</span>
            <span className="mdt-hint">Esc 关闭</span>
            <span className="mdt-head-acts">
              <CopyButton className="mdt-copy" label="复制表格" text={() => tableText(modalTable.current)} />
              <button
                type="button"
                className="mdt-close"
                onClick={(e: React.MouseEvent) => {
                  e.stopPropagation();
                  onClose();
                }}
                title="关闭（Esc）"
                aria-label="关闭"
              >
                <X />
              </button>
            </span>
          </div>
          <div className="mdt-body">
            <HScroll className="mdt-mscroll" label="完整表格">
              <table ref={modalTable}>{children}</table>
            </HScroll>
          </div>
        </DialogFullscreenContent>
      </Dialog>
    </>
  );
};
