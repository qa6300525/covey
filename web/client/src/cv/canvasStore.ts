/**
 * 画布文档签元信息缓存与统一打开导航（复用顶部文档签与右侧分屏体系，对齐 artifactStore.ts）。
 */
import { useSyncExternalStore } from 'react';
import type { NavigateFunction } from 'react-router-dom';
import type { TurnCanvas } from '@shared/api.interface';
import { subscribeDocCacheClear } from './docCache';
import { canvasDocKey, canvasDocPath } from './docRoute';
import {
  focusedPaneOf,
  MIN_SPLIT_VIEWPORT_W,
  openTargetBeside,
  openTargetInGroup,
  openWorkTabPermanent,
  paneTargetPath,
  type PaneTarget,
} from './splitLayout';

export interface CanvasDocMeta {
  caption: string;
  canvas: TurnCanvas;
  states?: readonly [string, string][];
  pick?: number;
  seq?: number;
  origSeq?: number;
}

const MAX_META = 48;
const metaMap = new Map<string, CanvasDocMeta>();
const listeners = new Set<() => void>();

function emit(): void {
  listeners.forEach((fn: () => void) => fn());
}

subscribeDocCacheClear(() => {
  metaMap.clear();
  emit();
});

function sameStates(a?: readonly [string, string][], b?: readonly [string, string][]): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i][0] !== b[i][0] || a[i][1] !== b[i][1]) return false;
  }
  return true;
}

export function registerCanvasMeta(docKey: string, meta: CanvasDocMeta): void {
  if (!docKey) return;
  const prev = metaMap.get(docKey);
  if (
    prev
    && prev.caption === meta.caption
    && prev.canvas.id === meta.canvas.id
    && prev.canvas.html === meta.canvas.html
    && prev.pick === meta.pick
    && prev.seq === meta.seq
    && prev.origSeq === meta.origSeq
    && sameStates(prev.states, meta.states)
  ) {
    return;
  }
  if (prev) metaMap.delete(docKey);
  metaMap.set(docKey, meta);
  while (metaMap.size > MAX_META) {
    const oldest = metaMap.keys().next().value;
    if (oldest === undefined) break;
    metaMap.delete(oldest);
  }
  emit();
}

export function getCanvasMeta(docKey: string): CanvasDocMeta | undefined {
  return docKey ? metaMap.get(docKey) : undefined;
}

export function useCanvasMeta(docKey: string | undefined): CanvasDocMeta | undefined {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => (docKey ? metaMap.get(docKey) : undefined),
    () => undefined,
  );
}

/** 一键在右侧分屏或顶部文档签打开交互画布，手机端直接进入独立画布页 */
export function openCanvasInSplit(opts: {
  topicKey: string;
  turnKey: string;
  canvasIdx: number;
  caption: string;
  canvas: TurnCanvas;
  states?: readonly [string, string][];
  pick?: number;
  seq?: number;
  origSeq?: number;
  desktop: boolean;
  viewportWidth?: number;
  navigate: NavigateFunction;
}): string | null {
  if (!opts.topicKey || !opts.turnKey) return null;
  const docKey: string = canvasDocKey(opts.topicKey, opts.turnKey, opts.canvasIdx);
  const path: string = canvasDocPath(opts.topicKey, opts.turnKey, opts.canvasIdx);
  const title: string = opts.caption.trim() || opts.canvas.caption || '图解';
  registerCanvasMeta(docKey, {
    caption: title,
    canvas: opts.canvas,
    states: opts.states,
    pick: opts.pick,
    seq: opts.seq,
    origSeq: opts.origSeq,
  });
  if (!opts.desktop) {
    void opts.navigate(path);
    return path;
  }
  const target: PaneTarget = { kind: 'doc', key: docKey };
  openWorkTabPermanent({ type: 'doc', key: docKey, title });
  const vw: number = opts.viewportWidth ?? (typeof window !== 'undefined' ? window.innerWidth : 1440);
  if (vw > 0 && vw < MIN_SPLIT_VIEWPORT_W) {
    const res = openTargetInGroup(target);
    void opts.navigate(paneTargetPath(focusedPaneOf(res.state).target));
    return path;
  }
  const next = openTargetBeside(target);
  void opts.navigate(paneTargetPath(focusedPaneOf(next).target));
  return path;
}

/** 全幅画布签内一键与所属话题左右分屏（左原话题、右当前画布） */
export function openCanvasBesideTopic(opts: {
  topicKey: string;
  turnKey: string;
  canvasIdx: number;
  title?: string;
  viewportWidth?: number;
  navigate: NavigateFunction;
}): void {
  const docKey: string = canvasDocKey(opts.topicKey, opts.turnKey, opts.canvasIdx);
  const vw: number = opts.viewportWidth ?? (typeof window !== 'undefined' ? window.innerWidth : 1440);
  if (vw > 0 && vw < MIN_SPLIT_VIEWPORT_W) return;
  openWorkTabPermanent({ type: 'topic', key: opts.topicKey });
  openWorkTabPermanent({ type: 'doc', key: docKey, ...(opts.title ? { title: opts.title } : {}) });
  openTargetInGroup({ kind: 'topic', key: opts.topicKey });
  const next = openTargetBeside({ kind: 'doc', key: docKey });
  void opts.navigate(paneTargetPath(focusedPaneOf(next).target));
}
