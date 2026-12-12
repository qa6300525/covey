/**
 * 原生可排序筛选排查对比表（v90，零 iframe、零模型代码）：
 * - 支持实时关键词搜索、分类筛选胶囊、点击表头升/降序排序、数字阈值高亮与多段堆叠构成条；
 * - 手机窄屏自动收起标注 hide_mobile 的宽列保核心列可读，点击任意行可在外壳底部查看根因并一键摘录/追问。
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, Search, X } from 'lucide-react';
import type {
  NativeKvItem,
  NativeTableBarSeg,
  NativeTableColumn,
  NativeTableRow,
  NativeTableView as TableViewData,
} from '@shared/api.interface';
import type { NativeCanvasSelection } from './NativeFlowView';
import { capCanvasMeta, formatCanvasNumber, hasSelectionInside } from './canvasDoc';

export interface NativeTableViewProps {
  view: TableViewData;
  selectedId: string | null;
  onSelect: (item: NativeCanvasSelection | null) => void;
}

const TABLE_COLLATOR = new Intl.Collator('zh-CN', { numeric: true });

function barTotal(val: unknown): number {
  if (!Array.isArray(val)) return 0;
  let sum = 0;
  for (const seg of val as NativeTableBarSeg[]) {
    if (typeof seg.value === 'number' && Number.isFinite(seg.value)) sum += seg.value;
  }
  return sum;
}

function rowSearchText(row: NativeTableRow, columns: NativeTableColumn[]): string {
  const parts: string[] = [];
  for (const col of columns) {
    const val = row.cells[col.key];
    if (typeof val === 'string') parts.push(val);
    else if (typeof val === 'number') parts.push(String(val));
    else if (Array.isArray(val)) {
      for (const seg of val) parts.push(seg.label);
    }
  }
  if (row.detail) parts.push(row.detail);
  return parts.join(' ').toLowerCase();
}

function summarizeRow(row: NativeTableRow, columns: NativeTableColumn[]): { label: string; detail: string; meta: NativeKvItem[] } {
  const firstCol = columns[0];
  const firstVal = firstCol ? row.cells[firstCol.key] : undefined;
  const label =
    typeof firstVal === 'number'
      ? `${formatCanvasNumber(firstVal)}${firstCol?.unit ? ` ${firstCol.unit}` : ''}`
      : typeof firstVal === 'string' && firstVal
        ? firstVal
        : Array.isArray(firstVal) && firstVal.length
          ? `${firstCol?.label || '合计'} ${formatCanvasNumber(barTotal(firstVal))}`
          : row.id;
  const meta: NativeKvItem[] = [];
  if (row.meta?.length) {
    for (const m of row.meta) meta.push(m);
  }
  const kvParts: string[] = [];
  for (const col of columns.slice(1)) {
    const val = row.cells[col.key];
    if (val === undefined) continue;
    if (typeof val === 'number') {
      const shown = `${formatCanvasNumber(val)}${col.unit ? ` ${col.unit}` : ''}`;
      meta.push({ k: col.label, v: shown });
      kvParts.push(`${col.label} ${shown}`);
    } else if (typeof val === 'string' && val) {
      meta.push({ k: col.label, v: val });
      kvParts.push(`${col.label} ${val}`);
    } else if (Array.isArray(val) && val.length) {
      const segText = val.map((seg: NativeTableBarSeg) => `${seg.label} ${formatCanvasNumber(seg.value)}`).join(' / ');
      kvParts.push(`${col.label}（${segText}）`);
    }
  }
  const detail = [row.detail, kvParts.join(' · ')].filter(Boolean).join(' — ');
  return { label, detail, meta: capCanvasMeta(meta) };
}

export const NativeTableView: React.FC<NativeTableViewProps> = ({ view, selectedId, onSelect }) => {
  const [query, setQuery] = useState<string>('');
  const [filterVal, setFilterVal] = useState<string>('');
  const [sortCol, setSortCol] = useState<string>(view.default_sort?.col || '');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(view.default_sort?.dir || 'desc');

  // 切换多视图 tab 时同步默认排序与筛选重置
  useEffect(() => {
    setSortCol(view.default_sort?.col || '');
    setSortDir(view.default_sort?.dir || 'desc');
    setFilterVal('');
    setQuery('');
  }, [view]);

  const filterColumn: NativeTableColumn | undefined = useMemo(() => {
    if (view.filter_col) return view.columns.find((c: NativeTableColumn) => c.key === view.filter_col);
    return view.columns.find((c: NativeTableColumn) => c.type === 'badge');
  }, [view.columns, view.filter_col]);

  const filterChoices: string[] = useMemo(() => {
    if (!filterColumn) return [];
    const seen = new Set<string>();
    for (const r of view.rows) {
      const v = r.cells[filterColumn.key];
      if (typeof v === 'string' && v.trim()) seen.add(v.trim());
    }
    const list = Array.from(seen);
    return list.length >= 2 && list.length <= 8 ? list : [];
  }, [filterColumn, view.rows]);

  // 每条 bar 列按全表最大值统一比例尺
  const barMaxByCol: Map<string, number> = useMemo(() => {
    const map = new Map<string, number>();
    for (const col of view.columns) {
      if (col.type !== 'bar') continue;
      let maxVal = 0;
      for (const r of view.rows) {
        maxVal = Math.max(maxVal, barTotal(r.cells[col.key]));
      }
      map.set(col.key, maxVal || 1);
    }
    return map;
  }, [view.columns, view.rows]);

  const visibleRows: NativeTableRow[] = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = view.rows.filter((r: NativeTableRow) => {
      if (filterVal && filterColumn && String(r.cells[filterColumn.key] ?? '') !== filterVal) return false;
      if (q && !rowSearchText(r, view.columns).includes(q)) return false;
      return true;
    });
    if (sortCol) {
      const col = view.columns.find((c: NativeTableColumn) => c.key === sortCol);
      if (col) {
        const dir = sortDir === 'asc' ? 1 : -1;
        list = [...list].sort((a: NativeTableRow, b: NativeTableRow) => {
          const av = a.cells[col.key];
          const bv = b.cells[col.key];
          const aMissing = av === undefined || av === '' || (col.type === 'bar' && (!Array.isArray(av) || !av.length));
          const bMissing = bv === undefined || bv === '' || (col.type === 'bar' && (!Array.isArray(bv) || !bv.length));
          if (aMissing && bMissing) return 0;
          if (aMissing) return 1;
          if (bMissing) return -1;
          if (col.type === 'number') {
            return (Number(av) - Number(bv)) * dir;
          }
          if (col.type === 'bar') {
            return (barTotal(av) - barTotal(bv)) * dir;
          }
          return TABLE_COLLATOR.compare(String(av), String(bv)) * dir;
        });
      }
    }
    return list;
  }, [view.rows, view.columns, query, filterVal, filterColumn, sortCol, sortDir]);

  const handleSort = (col: NativeTableColumn): void => {
    if (!col.sortable) return;
    if (sortCol === col.key) {
      setSortDir((d: 'asc' | 'desc') => (d === 'desc' ? 'asc' : 'desc'));
    } else {
      setSortCol(col.key);
      setSortDir(col.type === 'number' || col.type === 'bar' ? 'desc' : 'asc');
    }
  };

  const handleRowSelect = (row: NativeTableRow): void => {
    if (selectedId === row.id) {
      onSelect(null);
      return;
    }
    const summary = summarizeRow(row, view.columns);
    onSelect({ id: row.id, ...summary });
  };

  return (
    <div className="cv-tbl" data-testid="native-table-view">
      <div className="cv-tbl-bar">
        <div className="cv-tbl-search">
          <Search strokeWidth={1.6} aria-hidden="true" />
          <input
            type="text"
            value={query}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
            placeholder="筛选关键词…"
            aria-label="筛选表格行"
            data-testid="native-table-search"
          />
          {query ? (
            <button
              type="button"
              className="cv-tbl-search-clr"
              aria-label="清空搜索"
              onClick={() => setQuery('')}
            >
              <X strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>
        {filterChoices.length ? (
          <div className="cv-tbl-flts" role="group" aria-label={`按${filterColumn?.label || '分类'}筛选`}>
            <button
              type="button"
              className={`cv-tbl-flt-pill${filterVal === '' ? ' on' : ''}`}
              onClick={() => setFilterVal('')}
            >
              全部 ({view.rows.length})
            </button>
            {filterChoices.map((choice: string) => (
              <button
                key={choice}
                type="button"
                className={`cv-tbl-flt-pill${filterVal === choice ? ' on' : ''}`}
                onClick={() => setFilterVal((cur: string) => (cur === choice ? '' : choice))}
              >
                {choice}
              </button>
            ))}
          </div>
        ) : null}
        {view.bar_legend?.length ? (
          <div className="cv-tbl-legend">
            {view.bar_legend.map((item, idx: number) => (
              <span key={`${item.label}-${idx}`} className="cv-tbl-legend-item">
                <i className={`cv-tbl-dot tone-${item.tone}`} aria-hidden="true" />
                <span>{item.label}</span>
              </span>
            ))}
          </div>
        ) : null}
      </div>

      <div className="cv-tbl-wrap" data-hscroll="1">
        <table className="cv-tbl-grid">
          <thead>
            <tr>
              {view.columns.map((col: NativeTableColumn) => {
                const isSorted: boolean = sortCol === col.key;
                const ariaSort = isSorted ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none';
                return (
                  <th
                    key={col.key}
                    aria-sort={col.sortable ? ariaSort : undefined}
                    className={`align-${col.align}${col.hide_mobile ? ' hide-m' : ''}`}
                  >
                    {col.sortable ? (
                      <button
                        type="button"
                        className={`cv-tbl-sort${isSorted ? ' on' : ''}`}
                        data-testid={`native-table-sort-${col.key}`}
                        onClick={() => handleSort(col)}
                      >
                        <span>{col.label}</span>
                        {isSorted ? (
                          sortDir === 'asc' ? (
                            <ArrowUp strokeWidth={1.7} aria-hidden="true" />
                          ) : (
                            <ArrowDown strokeWidth={1.7} aria-hidden="true" />
                          )
                        ) : (
                          <ArrowUpDown strokeWidth={1.5} aria-hidden="true" />
                        )}
                      </button>
                    ) : (
                      <span>{col.label}</span>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visibleRows.length ? (
              visibleRows.map((row: NativeTableRow) => {
                const isSel: boolean = selectedId === row.id;
                return (
                  <tr
                    key={row.id}
                    tabIndex={0}
                    data-testid={`native-table-row-${row.id}`}
                    className={`${row.tone ? `row-tone-${row.tone} ` : ''}${isSel ? 'is-selected' : ''}`}
                    onClick={(e: React.MouseEvent<HTMLTableRowElement>) => {
                      if (hasSelectionInside(e.currentTarget)) return;
                      handleRowSelect(row);
                    }}
                    onKeyDown={(e: React.KeyboardEvent) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleRowSelect(row);
                      }
                    }}
                  >
                    {view.columns.map((col: NativeTableColumn) => {
                      const val = row.cells[col.key];
                      const cls = `align-${col.align}${col.hide_mobile ? ' hide-m' : ''}`;
                      if (col.type === 'number' && typeof val === 'number') {
                        const toneCls =
                          col.red_above !== undefined && val >= col.red_above
                            ? ' num-red'
                            : col.warn_above !== undefined && val >= col.warn_above
                              ? ' num-warn'
                              : '';
                        return (
                          <td key={col.key} className={`${cls} is-num${toneCls}`}>
                            {formatCanvasNumber(val)}
                            {col.unit ? <span className="cv-tbl-unit">{col.unit}</span> : null}
                          </td>
                        );
                      }
                      if (col.type === 'badge' && typeof val === 'string') {
                        return (
                          <td key={col.key} className={cls}>
                            <span className={`cv-tbl-badge tone-${row.tone || 'neutral'}`}>{val}</span>
                          </td>
                        );
                      }
                      if (col.type === 'bar' && Array.isArray(val)) {
                        const maxVal = barMaxByCol.get(col.key) || 1;
                        const total = barTotal(val);
                        const titleText = val
                          .map((seg: NativeTableBarSeg) => `${seg.label || '项'}：${formatCanvasNumber(seg.value)}`)
                          .join(' · ');
                        return (
                          <td key={col.key} className={`${cls} is-bar`}>
                            <div className="cv-tbl-stack" title={titleText}>
                              <div className="cv-tbl-stack-track">
                                {val.map((seg: NativeTableBarSeg, sIdx: number) => {
                                  const pct = Math.max(0, Math.min(100, (seg.value / maxVal) * 100));
                                  return (
                                    <span
                                      key={`${seg.label}-${sIdx}`}
                                      className={`cv-tbl-seg tone-${seg.tone}`}
                                      style={{ width: `${pct.toFixed(1)}%` }}
                                    />
                                  );
                                })}
                              </div>
                              <span className="cv-tbl-stack-sum">{formatCanvasNumber(total)}</span>
                            </div>
                          </td>
                        );
                      }
                      return (
                        <td key={col.key} className={cls}>
                          {val !== undefined ? String(val) : '—'}
                        </td>
                      );
                    })}
                  </tr>
                );
              })
            ) : (
              <tr>
                <td colSpan={view.columns.length} className="cv-tbl-empty">
                  <span>没有匹配的条目</span>
                  <button
                    type="button"
                    className="cv-canvas-btn"
                    onClick={() => {
                      setQuery('');
                      setFilterVal('');
                    }}
                  >
                    清空筛选
                  </button>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
