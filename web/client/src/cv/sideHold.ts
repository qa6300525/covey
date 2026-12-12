/** 侧栏在鼠标底下不挪（T779）：鼠标在侧栏里动着时，侧栏画鼠标进来那一刻的快照，同步来的新先后、新分组先不画；
 *  鼠标移出侧栏，或停着不动 IDLE_MS，再换成最新的。快照每秒取一次，话题开始做、做完、来了问题都会让下面整列挪一行，
 *  正要点的那行就从鼠标底下滑走了。只认鼠标和触控笔：手指没有悬停，手机抽屉照常跟着同步。 */
import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';

/** 鼠标停着不动多久就换成最新的：停着多半是在看别处，不是正要点 */
const IDLE_MS = 5000;

const pointing = (e: { pointerType?: string }): boolean => e.pointerType === undefined || e.pointerType === 'mouse' || e.pointerType === 'pen';

interface Held<T> {
  /** 该画的那份：拿着时是鼠标进来那刻的，否则是最新的 */
  view: T;
  /** 当前指针是否正停在侧栏冻结窗口内（供侧栏暂留刚离开的静默话题，与快照冻结遵守同一原则） */
  isHolding: () => boolean;
  /** 挂在侧栏最外层 */
  bind: {
    onPointerEnter: (e: React.PointerEvent) => void;
    onPointerMove: (e: React.PointerEvent) => void;
    onPointerDown: (e: React.PointerEvent) => void;
    onPointerLeave: (e: React.PointerEvent) => void;
    onWheel: () => void;
    onDragOver: () => void;
  };
}

export interface HoldController<T> {
  /** 返回本次渲染应展示的快照，并同步记录最新 live 引用 */
  read: (live: T) => T;
  /** 指针悬停/移动/按下/滚轮/拖过：进入或保持冻结态，不触发 setState */
  touch: () => void;
  /** 指针移出或静止超时：解除冻结；快照真变化时回调 onFlush，离开冻结态时回调 onRelease */
  release: () => void;
  /** 当前是否处于悬停冻结态 */
  isHolding: () => boolean;
}

/** 侧栏悬停冻结状态机：将冻结态留在 ref 中，仅当冻结期间快照确实变化并在释放时才触发一次重渲染 */
export function createHoldController<T>(onFlush: () => void, onRelease?: () => void): HoldController<T> {
  let holding = false;
  let frozen: { v: T } | null = null;
  let latest: T | undefined;
  let hasLatest = false;

  return {
    read(live: T): T {
      latest = live;
      hasLatest = true;
      if (!holding) return live;
      if (frozen === null && live != null) frozen = { v: live };
      return frozen ? frozen.v : live;
    },
    touch(): void {
      if (!holding) {
        holding = true;
        frozen = hasLatest && latest != null ? { v: latest as T } : null;
      }
    },
    release(): void {
      if (!holding) return;
      const prev: { v: T } | null = frozen;
      holding = false;
      frozen = null;
      if (prev !== null && hasLatest && !Object.is(prev.v, latest)) {
        onFlush();
      }
      onRelease?.();
    },
    isHolding(): boolean {
      return holding;
    },
  };
}

export function useHeld<T>(live: T, onRelease?: () => void): Held<T> {
  const [, setRev] = useState<number>(0);
  const onReleaseRef = useRef<(() => void) | undefined>(onRelease);
  onReleaseRef.current = onRelease;
  const ctrlRef = useRef<HoldController<T> | null>(null);
  if (!ctrlRef.current) {
    ctrlRef.current = createHoldController<T>(
      () => setRev((n: number) => n + 1),
      () => onReleaseRef.current?.(),
    );
  }
  const view: T = ctrlRef.current.read(live);
  const timer = useRef<number>(0);
  const release = useCallback((): void => {
    window.clearTimeout(timer.current);
    timer.current = 0;
    ctrlRef.current?.release();
  }, []);
  const touch = useCallback((): void => {
    ctrlRef.current?.touch();
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(release, IDLE_MS);
  }, [release]);
  const onPointer = useCallback((e: React.PointerEvent): void => {
    if (pointing(e)) touch();
  }, [touch]);
  const onLeave = useCallback((e: React.PointerEvent): void => {
    if (pointing(e)) release();
  }, [release]);
  const isHolding = useCallback((): boolean => ctrlRef.current?.isHolding() ?? false, []);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return {
    view,
    isHolding,
    bind: {
      onPointerEnter: onPointer,
      onPointerMove: onPointer,
      onPointerDown: onPointer,
      onPointerLeave: onLeave,
      onWheel: touch,
      onDragOver: touch,
    },
  };
}
