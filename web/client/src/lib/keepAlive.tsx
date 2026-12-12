/* 一级页与多窗格保活池：常来回切的一级页与工作标签挂上一次以后，切走或切分屏时不卸载，只藏起来或原地挪进 Grid 槽位。
 *
 * - 藏起来通过 display:none + inert 彻底移出布局流与无障碍命中树，避免隐藏壳位移或被误命中；
 * - 冻结挡板（FreezeGate）：藏着时外面怎么重画都不往里传；里面的取数和计时看 usePaneActive() / usePaneTier()，藏着时停，非聚焦可见时降频；
 * - 两帧解冻：露出来那一帧只换 class，下一帧（rAF + startTransition）才放开数据；
 * - 露出来那一帧把重播的入场动画直接放到终点（display:none 再露出，浏览器会把 CSS 动画从头再播）；
 * - 多窗格模式（visibleSlots）：所有可见静态/动态槽位保持为同一平铺容器的直接子节点，各窗格分组只靠行内绝对定位摆位置；
 *   劈分、合拢、标签跨组挪动、切焦与临时最大化都只改位置和显隐，不换父节点、零卸载，不丢滚动位与草稿。 */
import React, { createContext, startTransition, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { UNSAFE_LocationContext, type Location, type NavigateOptions, type NavigationType, type To } from 'react-router-dom';
import { PaneContext, type PaneContextValue } from '@client/src/cv/PaneContext';
import type { PaneCorner, PaneTarget } from '@client/src/cv/splitLayout';
import { finishReplayedAnimations } from './revealAnimations';

/** 窗格三级活跃度：聚焦全速、可见非聚焦降频静默、隐藏冻结停轮询 */
export type PaneTier = 'focused' | 'visible' | 'hidden';

const PaneActiveContext = createContext<boolean>(true);
const PaneTierContext = createContext<PaneTier>('focused');
const NOOP_UNSUB = (): void => undefined;

/** 这一页的数据现在是不是放开着（保活池里藏着、或刚露出来还没解冻的是 false）：取数、计时据它停 */
export const usePaneActive = (): boolean => useContext(PaneActiveContext);

/** 窗格三级活跃状态（focused / visible / hidden）：用于分屏轮询控量与静默策略 */
export const usePaneTier = (): PaneTier => useContext(PaneTierContext);

/** 冻结外部 store 订阅：保活页隐藏时退订并沿用最后一次可见快照，重新可见时恢复订阅并读取最新值 */
export function useFrozenExternalStore<T>(
  subscribe: (onStoreChange: () => void) => () => void,
  getSnapshot: () => T,
  getServerSnapshot?: () => T,
): T {
  const active: boolean = usePaneActive();
  const frozenRef = useRef<{ ready: boolean; value: T }>({ ready: false, value: undefined as unknown as T });
  const gatedSubscribe = useCallback(
    (cb: () => void) => (active ? subscribe(cb) : NOOP_UNSUB),
    [active, subscribe],
  );
  const gatedSnapshot = useCallback((): T => {
    if (active || !frozenRef.current.ready) {
      const next: T = getSnapshot();
      frozenRef.current = { ready: true, value: next };
      return next;
    }
    return frozenRef.current.value;
  }, [active, getSnapshot]);
  return useSyncExternalStore(gatedSubscribe, gatedSnapshot, getServerSnapshot ?? gatedSnapshot);
}

export interface KeepSpec {
  /** 池里的名字（路径） */
  path: string;
  /** 这个路径是不是这一页 */
  match: (pathname: string) => boolean;
  render: () => React.ReactNode;
}

export interface VisiblePaneSlot {
  /** 对应静态 path（如 '/' / '/butler'）或动态槽位（'dyn:topic:<key>' / 'dyn:project:<key>' / 'dyn:browser:<key>'）：
   *  槽位跟着标签走而不是跟着分组走，标签换组时同一份 DOM 原地挪过去 */
  slotKey: string;
  paneId: string;
  paneIndex: number;
  inSplit: boolean;
  focused: boolean;
  corner: PaneCorner;
  flashSeq?: number;
  location: Location;
  how: NavigationType;
  style?: React.CSSProperties;
  overlay?: React.ReactNode;
  onFocus?: () => void;
  navigateInPane?: (to: To | number, options?: NavigateOptions) => void;
  openInSplit?: (target: PaneTarget) => boolean;
}

/** 冻结挡板的比较：没放开（open=false）时一律当没变，父组件重画不往里传（纯函数，单测在 scripts/sensitivity.test.mjs） */
export const frozen = (_prev: { open: boolean }, next: { open: boolean }): boolean => !next.open;

const FreezeGate = React.memo(function FreezeGate({ children }: { open: boolean; children: React.ReactNode }) {
  return <>{children}</>;
}, frozen);

/** 池里的一页：active 时露出来（第 0 帧只换 class），下一帧放开数据；藏起来当帧同步关闸 */
const Pane = React.memo(function Pane({
  active,
  focused,
  slot,
  slotKey,
  location,
  how,
  render,
}: {
  active: boolean;
  focused: boolean;
  slot?: VisiblePaneSlot;
  slotKey: string;
  location: Location;
  how: NavigationType;
  render: (slotKey: string) => React.ReactNode;
}) {
  const locKey: string = `${location.pathname}${location.search}${location.hash}`;
  const [liveState, setLive] = useState<boolean>(active);
  const lastLiveLocRef = useRef<string | null>(active ? locKey : null);
  const urgentUnfreeze: boolean = active && !liveState && lastLiveLocRef.current !== null && lastLiveLocRef.current !== locKey;
  if (active && !liveState && lastLiveLocRef.current !== null && lastLiveLocRef.current !== locKey) {
    setLive(true);
  }
  const live: boolean = active && (liveState || urgentUnfreeze);
  if (live) lastLiveLocRef.current = locKey;
  const paneRootRef = useRef<HTMLDivElement | null>(null);
  const wasActiveRef = useRef<boolean>(active);
  useLayoutEffect(() => {
    const was: boolean = wasActiveRef.current;
    wasActiveRef.current = active;
    const root: HTMLDivElement | null = paneRootRef.current;
    // 藏着再露出来（不是第一次挂上）：重播的入场动画放到终点
    if (active && !was && root && typeof root.getAnimations === 'function') finishReplayedAnimations(root);
  }, [active]);
  useLayoutEffect(() => {
    if (!active) {
      setLive(false);
      return undefined;
    }
    if (liveState) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setLive(true)));
    return () => window.cancelAnimationFrame(id);
  }, [active, liveState]);

  const ctx = useMemo(() => ({ location, navigationType: how }), [location, how]);
  const tier: PaneTier = !live ? 'hidden' : focused ? 'focused' : 'visible';
  const paneId: string = slot?.paneId ?? 'main';
  const paneIndex: number = slot?.paneIndex ?? 1;
  const inSplit: boolean = Boolean(slot?.inSplit);
  const corner: PaneCorner = slot?.corner ?? 'bottom-right';
  const navigateInPane = slot?.navigateInPane;
  const openInSplit = slot?.openInSplit;

  const paneCtx = useMemo<PaneContextValue>(
    () => ({
      paneId,
      paneIndex,
      inSplit,
      isFocused: active && focused,
      isVisible: active,
      corner,
      paneRootRef,
      navigateInPane,
      openInSplit,
    }),
    [paneId, paneIndex, inSplit, active, focused, corner, navigateInPane, openInSplit],
  );

  return (
    <div
      ref={paneRootRef}
      className={active ? 'kp' : 'kp kp-off'}
      data-sp={slot?.inSplit ? '1' : undefined}
      data-pane-id={slot?.paneId}
      data-pane-index={slot ? String(slot.paneIndex) : undefined}
      data-corner={slot ? slot.corner : undefined}
      data-pane-focused={slot?.inSplit && slot.focused ? '1' : undefined}
      data-pane-flash={slot?.flashSeq ? String(slot.flashSeq) : undefined}
      style={active ? slot?.style : undefined}
      aria-hidden={active ? undefined : true}
      inert={!active || undefined}
      onPointerDownCapture={slot?.onFocus}
    >
      <div className="kp-body">
        <PaneTierContext.Provider value={tier}>
          <PaneActiveContext.Provider value={live}>
            <FreezeGate open={live}>
              <PaneContext.Provider value={paneCtx}>
                <UNSAFE_LocationContext.Provider value={ctx}>{render(slotKey)}</UNSAFE_LocationContext.Provider>
              </PaneContext.Provider>
            </FreezeGate>
          </PaneActiveContext.Provider>
        </PaneTierContext.Provider>
      </div>
      {active && slot?.overlay ? <PaneContext.Provider value={paneCtx}>{slot.overlay}</PaneContext.Provider> : null}
    </div>
  );
});

export interface KeepDynamicSpec {
  /** 返回要保活的动态槽位 key（如 topic:<key> / project:<key>）；null 表示不进动态保活池 */
  slot: (pathname: string) => string | null;
  /** 最多保活几个动态标签（LRU） */
  max: number;
  /** 仍打开的标签集合（兼容旧调用方：提供时剔除集合外的非活跃槽） */
  keepKeys?: ReadonlySet<string>;
  /** 显式关闭或失效清理的淘汰批次（只逐出主动关闭的槽位，预览签替换交由 LRU 自然保留） */
  evict?: { seq: number; ids: readonly string[] };
  render: (slotKey: string) => React.ReactNode;
}

export interface KeepStageProps {
  className: string;
  style?: React.CSSProperties;
  stageRef?: React.RefObject<HTMLDivElement | null>;
  tabs?: React.ReactNode;
  extras?: React.ReactNode;
  onDragOver?: React.DragEventHandler<HTMLDivElement>;
  onDragLeave?: React.DragEventHandler<HTMLDivElement>;
  onDrop?: React.DragEventHandler<HTMLDivElement>;
}

/**
 * 保活池：
 * - 单路由模式（未传 visibleSlots）：按 location 命中静态池或动态 LRU 槽位，其余藏起冻结；
 * - 多窗格模式（传 visibleSlots）：可同时露出 1..4 个窗格分组各自的当前槽位，共享平铺容器零卸载切换。
 */
export function KeepAlivePool({
  specs,
  dynamic,
  location,
  how,
  fallback,
  visibleSlots,
  stage,
}: {
  specs: readonly KeepSpec[];
  dynamic?: KeepDynamicSpec;
  location: Location;
  how: NavigationType;
  fallback: React.ReactNode;
  visibleSlots?: readonly VisiblePaneSlot[];
  stage?: KeepStageProps;
}): React.ReactElement {
  // 每一页最后一次露着时的位置：池里有它就是去过。藏着的页拿到的位置对象不变，memo 挡住重画
  const [seen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());
  const [dynSeen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());
  const [pendingEvict] = useState<Set<string>>(() => new Set());
  const lastEvictSeqRef = useRef<number>(0);

  const visMap = new Map<string, VisiblePaneSlot>();
  if (visibleSlots) {
    for (const v of visibleSlots) visMap.set(v.slotKey, v);
  }

  let hasVisibleMatch = false;

  if (visibleSlots) {
    for (const s of specs) {
      const v: VisiblePaneSlot | undefined = visMap.get(s.path);
      if (!v) continue;
      hasVisibleMatch = true;
      const was = seen.get(s.path);
      if (!was || was.location !== v.location || was.how !== v.how) seen.set(s.path, { location: v.location, how: v.how });
    }
    if (dynamic) {
      const activeDynKeys = new Set<string>();
      for (const v of visibleSlots) {
        if (!v.slotKey.startsWith('dyn:')) continue;
        const dynKey: string = v.slotKey.slice(4);
        activeDynKeys.add(dynKey);
        hasVisibleMatch = true;
        const was = dynSeen.get(dynKey);
        if (was) dynSeen.delete(dynKey);
        dynSeen.set(dynKey, was && was.location === v.location && was.how === v.how ? was : { location: v.location, how: v.how });
      }
      if (dynamic.evict && dynamic.evict.seq !== lastEvictSeqRef.current) {
        lastEvictSeqRef.current = dynamic.evict.seq;
        for (const id of dynamic.evict.ids) {
          if (activeDynKeys.has(id)) {
            // 关闭当前激活签时 evict 可能早于路由跳转一帧到达，先记待回收，离开活跃集即刻释放
            pendingEvict.add(id);
          } else {
            dynSeen.delete(id);
            pendingEvict.delete(id);
          }
        }
      }
      if (pendingEvict.size > 0) {
        for (const id of [...pendingEvict]) {
          if (!activeDynKeys.has(id)) {
            dynSeen.delete(id);
            pendingEvict.delete(id);
          }
        }
      }
      if (dynamic.keepKeys) {
        for (const k of [...dynSeen.keys()]) {
          if (!activeDynKeys.has(k) && !dynamic.keepKeys.has(k)) dynSeen.delete(k);
        }
      }
      const limit: number = Math.max(1, dynamic.max, activeDynKeys.size);
      while (dynSeen.size > limit) {
        const oldest: string | undefined = [...dynSeen.keys()].find((k: string) => !activeDynKeys.has(k));
        if (!oldest) break;
        dynSeen.delete(oldest);
      }
    }
  } else {
    const active: KeepSpec | undefined = specs.find((s: KeepSpec) => s.match(location.pathname));
    const activeDyn: string | null = active || !dynamic ? null : dynamic.slot(location.pathname);
    hasVisibleMatch = Boolean(active || activeDyn);
    if (active) {
      const was = seen.get(active.path);
      if (!was || was.location !== location || was.how !== how) seen.set(active.path, { location, how });
      visMap.set(active.path, {
        slotKey: active.path,
        paneId: 'main',
        paneIndex: 1,
        inSplit: false,
        focused: true,
        corner: 'bottom-right',
        location,
        how,
      });
    }
    if (dynamic) {
      if (dynamic.evict && dynamic.evict.seq !== lastEvictSeqRef.current) {
        lastEvictSeqRef.current = dynamic.evict.seq;
        for (const id of dynamic.evict.ids) {
          if (id === activeDyn) {
            pendingEvict.add(id);
          } else {
            dynSeen.delete(id);
            pendingEvict.delete(id);
          }
        }
      }
      if (pendingEvict.size > 0) {
        for (const id of [...pendingEvict]) {
          if (id !== activeDyn) {
            dynSeen.delete(id);
            pendingEvict.delete(id);
          }
        }
      }
      if (dynamic.keepKeys) {
        for (const k of [...dynSeen.keys()]) {
          if (k !== activeDyn && !dynamic.keepKeys.has(k)) dynSeen.delete(k);
        }
      }
      if (activeDyn) {
        const was = dynSeen.get(activeDyn);
        if (was) dynSeen.delete(activeDyn);
        dynSeen.set(activeDyn, was && was.location === location && was.how === how ? was : { location, how });
        while (dynSeen.size > Math.max(1, dynamic.max)) {
          const oldest: string | undefined = dynSeen.keys().next().value;
          if (!oldest || oldest === activeDyn) break;
          dynSeen.delete(oldest);
        }
        visMap.set(`dyn:${activeDyn}`, {
          slotKey: `dyn:${activeDyn}`,
          paneId: 'main',
          paneIndex: 1,
          inSplit: false,
          focused: true,
          corner: 'bottom-right',
          location,
          how,
        });
      }
    }
  }

  const content = (
    <>
      {stage?.tabs ?? null}
      {specs.map((s: KeepSpec) => {
        const at = seen.get(s.path);
        if (!at) return null;
        const slot: VisiblePaneSlot | undefined = visMap.get(s.path);
        return (
          <Pane
            key={s.path}
            active={Boolean(slot)}
            focused={slot?.focused ?? false}
            slot={slot}
            slotKey={s.path}
            location={at.location}
            how={at.how}
            render={s.render}
          />
        );
      })}
      {dynamic
        ? [...dynSeen.entries()].map(([slotKey, at]) => {
            const slot: VisiblePaneSlot | undefined = visMap.get(`dyn:${slotKey}`);
            return (
              <Pane
                key={`dyn:${slotKey}`}
                active={Boolean(slot)}
                focused={slot?.focused ?? false}
                slot={slot}
                slotKey={slotKey}
                location={at.location}
                how={at.how}
                render={dynamic.render}
              />
            );
          })
        : null}
      {hasVisibleMatch ? null : fallback}
      {stage?.extras ?? null}
    </>
  );

  if (stage) {
    return (
      <div
        ref={stage.stageRef}
        className={stage.className}
        style={stage.style}
        data-testid="split-stage"
        onDragOver={stage.onDragOver}
        onDragLeave={stage.onDragLeave}
        onDrop={stage.onDrop}
      >
        {content}
      </div>
    );
  }
  return content;
}
