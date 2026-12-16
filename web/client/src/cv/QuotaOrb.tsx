import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { ChevronDown, ChevronUp, Eye, EyeOff, Gauge, Menu, Pencil, Plus, RotateCw, SlidersHorizontal, Trash2, X } from 'lucide-react';
import type { ResourceQuota, ResourceQuotaCatalogItem } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useUsage } from '@client/src/hooks/use-workbench';
import { useOutboxOp } from './sendOp';
import { useTick } from './ui';
import {
  collectedAtWords,
  computeOrbSummary,
  formatRemainingPct,
  getQuotaPrefsVersion,
  moveQuotaOrder,
  normWindowLabel,
  quotaAccent,
  quotaStatusBadge,
  readOrbPos,
  readQuotaHidden,
  readQuotaOrder,
  removedCatalogItems,
  resetCountdownWords,
  resolveQuotaCatalog,
  sortQuotaResources,
  subscribeQuotaPrefs,
  writeOrbPos,
  writeQuotaHidden,
  writeQuotaOrder,
  type OrbPos,
} from './quotaData';
import './quota-orb.css';

function useQuotaPrefs(): { hidden: string[]; order: string[] } {
  const version = useSyncExternalStore(subscribeQuotaPrefs, getQuotaPrefsVersion, getQuotaPrefsVersion);
  return useMemo(() => {
    void version;
    return { hidden: readQuotaHidden(), order: readQuotaOrder() };
  }, [version]);
}

/** 供悬浮球浮窗和用量页共用的资源额度卡片集与底栏（支持原地管理：删除、重新添加、改名称与连接参数） */
export const QuotaCardsContent: React.FC<{
  resources: ResourceQuota[];
  catalog?: ResourceQuotaCatalogItem[];
  reload: () => void;
  layout?: 'stack' | 'grid';
  managing?: boolean;
}> = ({ resources, catalog, reload, layout = 'stack', managing = false }) => {
  const op = useOutboxOp();
  const nowSec = useTick(30_000);
  const nowMs = nowSec * 1000;
  const { hidden, order } = useQuotaPrefs();
  const [hiddenOpen, setHiddenOpen] = useState<boolean>(false);
  const [dragId, setDragId] = useState<string>('');
  const [overId, setOverId] = useState<string>('');
  const [editingId, setEditingId] = useState<string>('');
  const [confirmDelId, setConfirmDelId] = useState<string>('');
  const [draftName, setDraftName] = useState<string>('');
  const [draftFields, setDraftFields] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!managing) {
      setEditingId('');
      setConfirmDelId('');
    }
  }, [managing]);

  const catalogMap = useMemo(() => resolveQuotaCatalog(resources, catalog), [resources, catalog]);
  const removedItems = useMemo(() => removedCatalogItems(catalog), [catalog]);
  const ordered = useMemo(() => sortQuotaResources(resources, order), [resources, order]);
  const shown = useMemo(
    () => (managing ? ordered : ordered.filter((r) => !hidden.includes(r.id))),
    [ordered, hidden, managing],
  );
  const off = useMemo(() => ordered.filter((r) => hidden.includes(r.id)), [ordered, hidden]);

  const hideOne = (id: string): void => {
    writeQuotaHidden([...hidden, id]);
  };

  const restoreHiddenOne = (id: string): void => {
    const nextHidden = hidden.filter((x) => x !== id);
    writeQuotaHidden(nextHidden);
    void op.run({ op_id: newOpId(), kind: 'quota_refresh', payload: { skip: nextHidden } }).then((res) => {
      if (res.phase === 'done') reload();
    });
  };

  const beginEdit = (resource: ResourceQuota): void => {
    const meta = catalogMap.get(resource.id);
    setConfirmDelId('');
    setEditingId(resource.id);
    setDraftName(meta?.name ?? resource.name);
    const nextFields: Record<string, string> = {};
    for (const f of meta?.fields ?? []) {
      nextFields[f.key] = f.value ?? '';
    }
    setDraftFields(nextFields);
  };

  const saveEdit = async (id: string): Promise<void> => {
    const res = await op.run({
      op_id: newOpId(),
      kind: 'quota_config',
      payload: {
        action: 'update',
        id,
        name: draftName.trim(),
        fields: draftFields,
      },
    });
    if (res.phase === 'done') {
      setEditingId('');
      reload();
    }
  };

  const removeResourcePermanently = async (id: string): Promise<void> => {
    const res = await op.run({
      op_id: newOpId(),
      kind: 'quota_config',
      payload: { action: 'remove', id },
    });
    if (res.phase === 'done') {
      setConfirmDelId('');
      if (editingId === id) setEditingId('');
      if (hidden.includes(id)) writeQuotaHidden(hidden.filter((x) => x !== id));
      reload();
    }
  };

  const restoreRemovedResource = async (id: string): Promise<void> => {
    if (hidden.includes(id)) writeQuotaHidden(hidden.filter((x) => x !== id));
    const res = await op.run({
      op_id: newOpId(),
      kind: 'quota_config',
      payload: { action: 'restore', id },
    });
    if (res.phase === 'done') reload();
  };

  const refresh = async (): Promise<void> => {
    const res = await op.run({ op_id: newOpId(), kind: 'quota_refresh', payload: { skip: hidden } });
    if (res.phase === 'done') reload();
  };

  const onDropCard = (targetId: string): void => {
    if (dragId && targetId && dragId !== targetId) {
      const nextIds = moveQuotaOrder(
        ordered.map((r) => r.id),
        dragId,
        targetId,
      );
      writeQuotaOrder(nextIds);
    }
    setDragId('');
    setOverId('');
  };

  return (
    <>
      <div className={layout === 'grid' ? 'qo-grid-page' : 'qo-scroll'}>
        {shown.length === 0 ? (
          <div className="qo-card">
            <span className="qo-reset">
              {resources.length === 0
                ? managing && removedItems.length > 0
                  ? '当前没有启用的监控项，可在下方点「+」重新添加。'
                  : '尚未读取到额度快照，点下方「刷新额度」立即采集。'
                : '全部资源均已临时隐藏，可在下方展开恢复显示。'}
            </span>
          </div>
        ) : (
          shown.map((resource) => {
            const accent = quotaAccent(resource.id, resource.name);
            const badge = quotaStatusBadge(resource);
            const stamp = collectedAtWords(resource.updatedAt, resource.stale, nowMs);
            const meta = catalogMap.get(resource.id);
            const isEditing = managing && editingId === resource.id;
            const isConfirmingDel = managing && confirmDelId === resource.id;
            const isTempHidden = hidden.includes(resource.id);

            return (
              <article
                key={resource.id}
                className={`qo-card${overId === resource.id && dragId !== resource.id ? ' drag-over' : ''}`}
                draggable={!isEditing}
                onDragStart={(e) => {
                  if (isEditing) return;
                  setDragId(resource.id);
                  e.dataTransfer.effectAllowed = 'move';
                  try {
                    e.dataTransfer.setData('text/plain', resource.id);
                  } catch {
                    // ignore
                  }
                }}
                onDragOver={(e) => {
                  if (!dragId || dragId === resource.id) return;
                  e.preventDefault();
                  if (overId !== resource.id) setOverId(resource.id);
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  onDropCard(resource.id);
                }}
                onDragEnd={() => {
                  setDragId('');
                  setOverId('');
                }}
              >
                <div className="qo-card-hd">
                  <span className="qo-bar-pill" style={{ background: accent }} aria-hidden="true" />
                  <h3 className="qo-card-title">
                    {resource.name}
                    {managing && isTempHidden ? <span className="qo-status"> · 已隐藏</span> : null}
                  </h3>
                  <span className={`qo-status${badge.warn ? ' warn' : ''}`}>{badge.text}</span>
                  {managing ? (
                    isConfirmingDel ? (
                      <span className="qo-confirm-del">
                        <button
                          type="button"
                          className="qo-del-yes"
                          disabled={op.busy}
                          onClick={() => void removeResourcePermanently(resource.id)}
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          className="qo-del-no"
                          disabled={op.busy}
                          onClick={() => setConfirmDelId('')}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="qo-icon-btn"
                          onClick={() => (isEditing ? setEditingId('') : beginEdit(resource))}
                          title="编辑名称与连接参数"
                          aria-label={`编辑 ${resource.name}`}
                        >
                          <Pencil />
                        </button>
                        <button
                          type="button"
                          className="qo-icon-btn danger"
                          onClick={() => {
                            setEditingId('');
                            setConfirmDelId(resource.id);
                          }}
                          title="永久删除此监控项（不再采集）"
                          aria-label={`删除 ${resource.name}`}
                        >
                          <Trash2 />
                        </button>
                      </>
                    )
                  ) : (
                    <>
                      <button
                        type="button"
                        className="qo-icon-btn"
                        onClick={() => hideOne(resource.id)}
                        title="临时隐藏（收进下方已隐藏列表）"
                        aria-label={`隐藏 ${resource.name}`}
                      >
                        <EyeOff />
                      </button>
                      <span className="qo-icon-btn grip" title="上下拖动调整卡片顺序" aria-hidden="true">
                        <Menu />
                      </span>
                    </>
                  )}
                </div>

                {isEditing ? (
                  <form
                    className="qo-edit-form"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void saveEdit(resource.id);
                    }}
                  >
                    <div className="qo-field">
                      <label htmlFor={`qo-name-${resource.id}`}>
                        显示名称（默认：{meta?.defaultName ?? resource.name}）
                      </label>
                      <input
                        id={`qo-name-${resource.id}`}
                        type="text"
                        maxLength={32}
                        value={draftName}
                        placeholder={meta?.defaultName ?? resource.name}
                        onChange={(e) => setDraftName(e.target.value)}
                      />
                    </div>
                    {(meta?.fields ?? []).map((f) => (
                      <div key={f.key} className="qo-field">
                        <label htmlFor={`qo-f-${resource.id}-${f.key}`}>{f.label}</label>
                        <input
                          id={`qo-f-${resource.id}-${f.key}`}
                          type="text"
                          maxLength={260}
                          value={draftFields[f.key] ?? ''}
                          placeholder={f.placeholder ?? ''}
                          onChange={(e) => setDraftFields((prev) => ({ ...prev, [f.key]: e.target.value }))}
                        />
                      </div>
                    ))}
                    <div className="qo-edit-actions">
                      <button type="button" className="qo-btn-cancel" onClick={() => setEditingId('')} disabled={op.busy}>
                        取消
                      </button>
                      <button type="submit" className="qo-btn-save" disabled={op.busy}>
                        {op.busy ? '正在保存…' : '保存'}
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    {resource.windows.map((w) => {
                      const pct =
                        w.remainingPct !== null && Number.isFinite(w.remainingPct)
                          ? Math.max(0, Math.min(100, w.remainingPct))
                          : null;
                      const resetLine = resetCountdownWords(w.resetsAt, nowMs);
                      return (
                        <div key={w.id} className="qo-win">
                          <div className="qo-win-top">
                            <span className="qo-win-label">{normWindowLabel(w.label)}</span>
                            <span className="qo-win-pct">
                              {pct === null ? (
                                <small>额度未知</small>
                              ) : (
                                <>
                                  {formatRemainingPct(pct)}
                                  <small>剩余</small>
                                </>
                              )}
                            </span>
                          </div>
                          {pct !== null ? (
                            <div className="qo-track" aria-hidden="true">
                              <i className="qo-fill" style={{ width: `${pct}%`, background: accent }} />
                            </div>
                          ) : null}
                          {resetLine ? <span className="qo-reset">{resetLine}</span> : null}
                        </div>
                      );
                    })}

                    {resource.balances.map((b) => (
                      <div key={b.label} className="qo-balance">
                        <span className="qo-win-label">{b.label}</span>
                        <span className="qo-balance-val">{b.remaining.toLocaleString('zh-CN')}</span>
                      </div>
                    ))}

                    {stamp ? <span className="qo-stamp">{stamp}</span> : null}
                  </>
                )}
              </article>
            );
          })
        )}

        {managing && removedItems.length > 0 ? (
          <div className="qo-add-box">
            <span className="qo-add-title">已删除的监控源（点击重新添加）</span>
            <div className="qo-hidden-list">
              {removedItems.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="qo-hidden-chip"
                  disabled={op.busy}
                  onClick={() => void restoreRemovedResource(item.id)}
                >
                  <Plus style={{ width: 12, height: 12 }} />
                  <span>{item.name}</span>
                </button>
              ))}
            </div>
          </div>
        ) : null}
      </div>

      <div className="qo-ft">
        <div className="qo-ft-row">
          <button type="button" className="qo-refresh-btn" onClick={() => void refresh()} disabled={op.busy}>
            <RotateCw className={op.busy ? 'qo-spin' : undefined} />
            <span>{op.busy ? '正在处理…' : '刷新额度'}</span>
          </button>
          {!managing && off.length > 0 ? (
            <button
              type="button"
              className="qo-hidden-toggle"
              onClick={() => setHiddenOpen(!hiddenOpen)}
              aria-expanded={hiddenOpen}
            >
              <span>已隐藏 {off.length} 项</span>
              {hiddenOpen ? <ChevronUp /> : <ChevronDown />}
            </button>
          ) : null}
        </div>
        {!managing && hiddenOpen && off.length > 0 ? (
          <div className="qo-hidden-list">
            {off.map((r) => (
              <button
                key={r.id}
                type="button"
                className="qo-hidden-chip"
                onClick={() => restoreHiddenOne(r.id)}
                title="恢复显示并刷新"
              >
                <Eye style={{ width: 12, height: 12 }} />
                <span>{r.name}</span>
              </button>
            ))}
          </div>
        ) : null}
        {op.line ? <p className="qo-ft-note" role="status">{op.line}</p> : null}
        <p className="qo-ft-note">每小时自动更新，手动刷新后重新计时。</p>
      </div>
    </>
  );
};

/** 全局资源额度悬浮球：平时微缩展示最低剩余百分比，鼠标放上去立即展开完整浮窗，支持原地管理删除与编辑参数 */
export const QuotaOrb: React.FC = () => {
  const desktop = useIsDesktop();
  const { data: usage, refetch } = useUsage();
  const { hidden, order } = useQuotaPrefs();
  const [hovered, setHovered] = useState<boolean>(false);
  const [pinned, setPinned] = useState<boolean>(false);
  const [managing, setManaging] = useState<boolean>(false);
  const [pos, setPos] = useState<OrbPos>(readOrbPos);
  const [dragging, setDragging] = useState<boolean>(false);
  const anchorRef = useRef<HTMLDivElement>(null);
  const closeTimerRef = useRef<number | undefined>(undefined);
  const movedRef = useRef<boolean>(false);

  const resources = usage?.resourceQuota;
  const catalog = usage?.resourceQuotaCatalog;
  const open = hovered || pinned || managing;

  const shown = useMemo(() => {
    if (!resources) return [];
    return sortQuotaResources(resources, order).filter((r) => !hidden.includes(r.id));
  }, [resources, order, hidden]);

  const summary = useMemo(() => computeOrbSummary(shown), [shown]);

  const clearCloseTimer = useCallback((): void => {
    if (closeTimerRef.current !== undefined) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = undefined;
    }
  }, []);

  const scheduleClose = useCallback((): void => {
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      setHovered(false);
    }, 180);
  }, [clearCloseTimer]);

  useEffect(() => () => clearCloseTimer(), [clearCloseTimer]);

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (anchorRef.current && !anchorRef.current.contains(e.target as Node)) {
        setPinned(false);
        setHovered(false);
        setManaging(false);
      }
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        setPinned(false);
        setHovered(false);
        setManaging(false);
      }
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (resources === undefined) return null;

  const onOrbPointerDown = (e: React.PointerEvent<HTMLButtonElement>): void => {
    if (e.button !== 0) return;
    const startX = e.clientX;
    const startY = e.clientY;
    const initTop = pos.top;
    movedRef.current = false;
    let dragStarted = false;
    let raf = 0;
    let latestTop = initTop;
    let latestSide: 'left' | 'right' = pos.side;

    const applyDomPos = (): void => {
      raf = 0;
      const el = anchorRef.current;
      if (!el) return;
      el.style.top = `${latestTop}px`;
      if (latestSide === 'left') {
        el.style.left = `${desktop ? 14 : 10}px`;
        el.style.right = '';
      } else {
        el.style.right = `${desktop ? 16 : 10}px`;
        el.style.left = '';
      }
    };

    const onMove = (ev: PointerEvent): void => {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (!movedRef.current && Math.hypot(dx, dy) < 6) return;
      movedRef.current = true;
      if (!dragStarted) {
        dragStarted = true;
        setDragging(true);
        setHovered(false);
      }
      const vh = window.innerHeight || 800;
      const vw = window.innerWidth || 1200;
      latestTop = Math.max(12, Math.min(vh - 60, initTop + dy));
      latestSide = ev.clientX < vw / 2 ? 'left' : 'right';
      if (!raf) raf = window.requestAnimationFrame(applyDomPos);
    };

    const onUp = (ev: PointerEvent): void => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      if (raf) {
        window.cancelAnimationFrame(raf);
        raf = 0;
      }
      if (movedRef.current) {
        const vh = window.innerHeight || 800;
        const vw = window.innerWidth || 1200;
        const finalPos: OrbPos = {
          side: ev.clientX < vw / 2 ? 'left' : 'right',
          top: Math.max(12, Math.min(vh - 60, initTop + (ev.clientY - startY))),
        };
        setPos(finalPos);
        writeOrbPos(finalPos);
        window.setTimeout(() => setDragging(false), 30);
      } else {
        setDragging(false);
      }
    };

    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  };

  const onOrbClick = (): void => {
    if (movedRef.current) {
      movedRef.current = false;
      return;
    }
    if (managing) {
      setManaging(false);
      setPinned(false);
      return;
    }
    setPinned((p) => !p);
  };

  const toggleManage = (): void => {
    const next = !managing;
    setManaging(next);
    if (next) setPinned(true);
  };

  const vh = typeof window !== 'undefined' ? window.innerHeight || 800 : 800;
  const openUpward = pos.top > vh * 0.56;
  const radius = 14.5;
  const circumference = 2 * Math.PI * radius;
  const dashOffset =
    summary.minPct === null ? circumference * 0.72 : circumference * (1 - Math.max(0.04, summary.minPct / 100));

  return (
    <div
      ref={anchorRef}
      className="qo-anchor"
      style={{
        top: pos.top,
        ...(pos.side === 'left' ? { left: desktop ? 14 : 10 } : { right: desktop ? 16 : 10 }),
      }}
      onMouseEnter={() => {
        if (!desktop || dragging) return;
        clearCloseTimer();
        setHovered(true);
      }}
      onMouseLeave={() => {
        if (!desktop || managing) return;
        scheduleClose();
      }}
    >
      <button
        type="button"
        className={`qo-orb${open ? ' open' : ''}${dragging ? ' dragging' : ''}`}
        onPointerDown={onOrbPointerDown}
        onClick={onOrbClick}
        aria-label={summary.headline}
        aria-expanded={open}
        title={open ? undefined : `${summary.headline}（悬停展开 · 按住可拖动位置）`}
      >
        <svg className="qo-ring" viewBox="0 0 34 34" aria-hidden="true">
          <circle className="qo-ring-bg" cx="17" cy="17" r={radius} />
          <circle
            className={`qo-ring-fg ${summary.tone}`}
            cx="17"
            cy="17"
            r={radius}
            strokeDasharray={circumference}
            strokeDashoffset={dashOffset}
          />
        </svg>
        {summary.minPct !== null ? (
          <span className="qo-orb-val">
            {summary.minPct}
            <small>%</small>
          </span>
        ) : (
          <Gauge style={{ width: 15, height: 15 }} />
        )}
        {summary.hasIssue ? <span className="qo-orb-dot" aria-hidden="true" /> : null}
      </button>

      {open && !dragging ? (
        <div className={`qo-pop-wrap side-${pos.side}${openUpward ? ' up' : ''}`}>
          <div className="qo-caret" aria-hidden="true" />
          <section className="qo-pop" role="dialog" aria-labelledby="quota-orb-title">
            <div className="qo-hd">
              <div>
                <h2 id="quota-orb-title">资源额度</h2>
                <p className="qo-sub">每小时更新 · 各资源独立计量</p>
              </div>
              <div className="qo-hd-actions">
                <button
                  type="button"
                  className={`qo-manage-btn${managing ? ' on' : ''}`}
                  onClick={toggleManage}
                  title={managing ? '退出管理模式' : '删除无用资源或修改连接配置'}
                >
                  <SlidersHorizontal />
                  <span>{managing ? '收起管理' : '管理'}</span>
                </button>
                {pinned || managing || !desktop ? (
                  <button
                    type="button"
                    className="qo-close"
                    onClick={() => {
                      setManaging(false);
                      setPinned(false);
                      setHovered(false);
                    }}
                    aria-label="收起资源额度浮窗"
                    title="收起"
                  >
                    <X style={{ width: 15, height: 15 }} />
                  </button>
                ) : null}
              </div>
            </div>
            <QuotaCardsContent
              resources={resources}
              catalog={catalog}
              managing={managing}
              reload={() => {
                void refetch();
              }}
            />
          </section>
        </div>
      ) : null}
    </div>
  );
};
