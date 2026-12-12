/**
 * 桌面端窗格分组的壳层组件（窗格分组状态机在 splitLayout.ts）：
 * - startSplitPointerDrag：统一指针拖拽停靠会话（支持跨窗格标签栏插入线、四周 28% 边缘劈分与单签防假蓝框）
 * - SplitSashes：按二叉树几何画每次劈分的 1px 发丝线 + 8px 透明拖拽热区（拖动走 followPointer 防丢收尾，直接写舞台 CSS 变量零重绘）+ 双击复位 50/50
 * - SplitDropOverlay：拖拽落位预览，和松手走同一份判断（不能放的地方绝不亮框）
 * - SplitDragGhost：跟随光标的轻拖影标签（单签自拖到边缘时附轻提示）
 */
import React, { useMemo } from 'react';
import { createPortal } from 'react-dom';
import { toast } from 'sonner';
import { followPointer } from '@client/src/lib/pointerSession';
import { portalRoot } from './useFloatingPop';
import {
  MIN_PANE_H,
  MIN_PANE_W,
  clampSplitRatio,
  dragHoverAt,
  dropOnPaneGroup,
  dropOnTabBar,
  evictedTabsBetween,
  focusedPaneOf,
  formatEvictedToast,
  getPaneLayout,
  paneGeometry,
  paneTargetPath,
  resetSplitRatio,
  setSplitDrag,
  setSplitRatio,
  splitRatioVar,
  useSplitDrag,
  type DropPlan,
  type EdgeZone,
  type EvictedNameSource,
  type PaneLayoutStateV2,
  type PaneNode,
  type PaneTarget,
  type SashGeometry,
  type SplitDragSession,
  type TabInsertTarget,
} from './splitLayout';

export function notifyEvictedTabs(
  before: PaneLayoutStateV2,
  after: PaneLayoutStateV2,
  snap?: EvictedNameSource | null,
): void {
  const msg: string | null = formatEvictedToast(evictedTabsBetween(before, after), snap);
  if (msg) toast.info(msg);
}

/** 启动一次标签 / 侧栏指针拖拽停靠会话：先判标签栏插入线，再判窗格 28% 边缘与中央，松手照同一份判断落下 */
export function startSplitPointerDrag(opts: {
  target: PaneTarget;
  label: string;
  startX: number;
  startY: number;
  getSnap?: () => EvictedNameSource | null | undefined;
  onCommitState?: (next: PaneLayoutStateV2) => void;
  onCommitUrl?: (url: string) => void;
}): {
  move: (clientX: number, clientY: number) => void;
  finish: (cancelled?: boolean) => boolean;
} {
  let lastPane: { groupId: string; zone: NonNullable<SplitDragSession['hoverZone']>; plan: DropPlan } | null = null;
  let lastInsert: TabInsertTarget | null = null;

  const move = (clientX: number, clientY: number): void => {
    const hover = dragHoverAt(opts.target, clientX, clientY);
    lastInsert = hover.tabInsert;
    lastPane = !hover.tabInsert && hover.hoverGroupId && hover.hoverZone && hover.plan
      ? { groupId: hover.hoverGroupId, zone: hover.hoverZone, plan: hover.plan }
      : null;
    setSplitDrag({ target: opts.target, label: opts.label, ...hover, clientX, clientY });
  };

  const commitNav = (before: PaneLayoutStateV2, next: PaneLayoutStateV2): void => {
    notifyEvictedTabs(before, next, opts.getSnap?.());
    if (opts.onCommitState) {
      opts.onCommitState(next);
    } else if (opts.onCommitUrl) {
      const prevUrl: string = paneTargetPath(focusedPaneOf(before).target);
      const nextUrl: string = paneTargetPath(focusedPaneOf(next).target);
      if (nextUrl !== prevUrl) opts.onCommitUrl(nextUrl);
    }
  };

  const finish = (cancelled = false): boolean => {
    setSplitDrag(null);
    if (cancelled) return false;
    if (lastInsert) {
      const before = getPaneLayout();
      const next = dropOnTabBar(opts.target, lastInsert.groupId, lastInsert.index);
      commitNav(before, next);
      return true;
    }
    if (!lastPane) return false;
    const before = getPaneLayout();
    const next = dropOnPaneGroup(opts.target, lastPane.groupId, lastPane.zone);
    commitNav(before, next);
    return true;
  };

  return { move, finish };
}

/* ---------- 1. 1px 发丝线 + 8px 拖拽热区（每次劈分一条） ---------- */

const SASH_STEP = 0.02;

export const SplitSashes: React.FC<{
  root: PaneNode;
  stageRef: React.RefObject<HTMLDivElement | null>;
}> = ({ root, stageRef }) => {
  const sashes: SashGeometry[] = useMemo(() => paneGeometry(root).sashes, [root]);
  if (!sashes.length) return null;

  /** 这次劈分在舞台上占的像素框（拖动、键盘微调都按它换算比例） */
  const boxPx = (sash: SashGeometry): { left: number; top: number; width: number; height: number } | null => {
    const rect: DOMRect | undefined = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return {
      left: rect.left + sash.box.x * rect.width,
      top: rect.top + sash.box.y * rect.height,
      width: sash.box.w * rect.width,
      height: sash.box.h * rect.height,
    };
  };

  const beginDrag = (sash: SashGeometry, e: React.PointerEvent<HTMLDivElement>): void => {
    if (e.button !== 0) return;
    const stage: HTMLDivElement | null = stageRef.current;
    const box = boxPx(sash);
    if (!stage || !box) return;
    e.preventDefault();
    e.stopPropagation();
    const targetEl: HTMLDivElement = e.currentTarget;
    stage.dataset.resizing = '1';
    let next: number = sash.ratio;
    const applyMove = (clientX: number, clientY: number): void => {
      next = sash.dir === 'row'
        ? clampSplitRatio((clientX - box.left) / box.width, box.width, MIN_PANE_W)
        : clampSplitRatio((clientY - box.top) / box.height, box.height, MIN_PANE_H);
      stage.style.setProperty(splitRatioVar(sash.id), String(next));
    };

    // 拖分隔条期间窗格不接指针（data-resizing）：收尾没收到就一直点不动窗格，所以交给 followPointer 保证收尾
    const onEnd = (): void => {
      delete stage.dataset.resizing;
      setSplitRatio(sash.id, next);
    };

    const pointer = followPointer(e.nativeEvent, {
      move: (ev: PointerEvent): void => applyMove(ev.clientX, ev.clientY),
      end: onEnd,
    });
    pointer.capture(targetEl);
  };

  const onKeyNudge = (sash: SashGeometry, e: React.KeyboardEvent<HTMLDivElement>): void => {
    const back: boolean = sash.dir === 'row' ? e.key === 'ArrowLeft' : e.key === 'ArrowUp';
    const fwd: boolean = sash.dir === 'row' ? e.key === 'ArrowRight' : e.key === 'ArrowDown';
    if (!back && !fwd) return;
    e.preventDefault();
    const box = boxPx(sash);
    const span: number = box ? (sash.dir === 'row' ? box.width : box.height) : 1200;
    setSplitRatio(sash.id, clampSplitRatio(sash.ratio + (back ? -SASH_STEP : SASH_STEP), span, sash.dir === 'row' ? MIN_PANE_W : MIN_PANE_H));
  };

  return (
    <>
      {sashes.map((sash: SashGeometry) => (
        <div
          key={sash.id}
          className={`sp-div ${sash.dir === 'row' ? 'sp-div-v' : 'sp-div-h'}`}
          role="separator"
          aria-orientation={sash.dir === 'row' ? 'vertical' : 'horizontal'}
          aria-label={sash.dir === 'row' ? '拖动调整左右窗格宽度，双击恢复均分' : '拖动调整上下窗格高度，双击恢复均分'}
          data-testid={`split-sash-${sash.id}`}
          tabIndex={0}
          style={sash.dir === 'row'
            ? { left: sash.css.left, top: sash.css.top, height: sash.css.height, bottom: 'auto' }
            : { left: sash.css.left, top: sash.css.top, width: sash.css.width, right: 'auto' }}
          onPointerDown={(e) => beginDrag(sash, e)}
          onDoubleClick={(e: React.MouseEvent) => {
            e.preventDefault();
            e.stopPropagation();
            resetSplitRatio(sash.id);
          }}
          onKeyDown={(e) => onKeyNudge(sash, e)}
        >
          <span className="sp-div-grip" aria-hidden="true" />
        </div>
      ))}
    </>
  );
};

/* ---------- 2. 边缘拖拽停靠预览层 + 轻随光标标签 ---------- */

const ZONE_WORD: Record<EdgeZone, string> = {
  left: '拆到左侧',
  right: '拆到右侧',
  top: '拆到上方',
  bottom: '拆到下方',
};

/** 只在松手真的会发生什么时亮框：单签拖到自己边缘、拖回自己中央都不亮 */
export const SplitDropOverlay: React.FC<{ paneId: string }> = ({ paneId }) => {
  const drag: SplitDragSession | null = useSplitDrag();
  if (!drag || drag.tabInsert || drag.hoverGroupId !== paneId || !drag.plan) return null;
  const zone: string = drag.plan.kind === 'split' ? drag.plan.zone : 'center';
  const label: string = drag.plan.kind === 'split' ? ZONE_WORD[drag.plan.zone] : '移入此窗格';
  return (
    <div className={`sp-drop zone-${zone}`} data-testid={`split-drop-${paneId}`} aria-hidden="true">
      <div className="sp-drop-box">
        <span className="sp-drop-lbl">{label}</span>
      </div>
    </div>
  );
};

export const SplitDragGhost: React.FC = () => {
  const drag: SplitDragSession | null = useSplitDrag();
  if (!drag || typeof document === 'undefined' || typeof window === 'undefined') return null;
  const x: number = Math.max(8, Math.min(window.innerWidth - 220, Math.round(drag.clientX + 14)));
  const y: number = Math.max(8, Math.min(window.innerHeight - 40, Math.round(drag.clientY + 14)));
  return createPortal(
    <div
      className="sp-drag-ghost"
      data-testid="split-drag-ghost"
      style={{ transform: `translate3d(${x}px, ${y}px, 0)` }}
      aria-hidden="true"
    >
      <span>{drag.label}</span>
      {drag.blockedSingle ? <span className="sp-drag-hint">· 只有这一张，不能再拆</span> : null}
    </div>,
    portalRoot(),
  );
};
