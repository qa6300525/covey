/* 长列表只画看得见的那一段（T1081，@tanstack/react-virtual）：话题列表 959 行、长对话几百轮、大厅几百条，以前一次全画出来，
 * 手机上进大厅一次 10 秒以上的长任务。这里包一层，业务组件只认 VirtualRows：
 * - 列表在一个已有的滚动区里（scroller），上面可以有别的东西（搜索框、总览卡）：按列表在滚动区里的位置算 scrollMargin；
 * - 每行自己挂 measure（ref）和 data-index，量真实高度（动态高度）；行仍是同一个父元素下的兄弟，`.row + .row` 这类样式照旧；
 * - 少于 min 行不虚拟化（小列表直接画，省得多一层）。
 * 换成别的实现（或退回全画）只改这个文件。 */
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useVirtualizer, type Virtualizer } from '@tanstack/react-virtual';
import { measureShown, observeRectShown, shown } from './virtualHidden';

export interface RowProps {
  /** 挂到行的根元素上：量高度 */
  ref: (el: Element | null) => void;
  'data-index': number;
}

/** 列表顶在滚动区内容里的位置（和滚动区滚到哪无关） */
function offsetIn(el: HTMLElement, scroller: HTMLElement): number {
  return el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
}

export function VirtualRows<T>({
  items, scroller, estimate, keyOf, row, min = 40, overscan = 8, gap = 0, className, style, onVirtualizer,
}: {
  items: readonly T[];
  scroller: React.RefObject<HTMLElement | null>;
  estimate: (item: T, i: number) => number;
  keyOf: (item: T, i: number) => string;
  /** 画一行：虚拟化时 p 是要挂在行根元素上的 ref 和 data-index；不虚拟化时 p 是 null */
  row: (item: T, i: number, p: RowProps | null) => React.ReactNode;
  min?: number;
  overscan?: number;
  gap?: number;
  className?: string;
  style?: React.CSSProperties;
  /** 外面要跳到某一行时拿虚拟器（scrollToIndex） */
  onVirtualizer?: (v: Virtualizer<HTMLElement, Element> | null) => void;
}): React.ReactElement {
  const on: boolean = items.length >= min;
  if (!on) {
    return (
      <div className={className} style={style}>
        {items.map((it: T, i: number) => <React.Fragment key={keyOf(it, i)}>{row(it, i, null)}</React.Fragment>)}
      </div>
    );
  }
  return <Virtual items={items} scroller={scroller} estimate={estimate} keyOf={keyOf} row={row} overscan={overscan} gap={gap} className={className} style={style} onVirtualizer={onVirtualizer} />;
}

function Virtual<T>({
  items, scroller, estimate, keyOf, row, overscan, gap, className, style, onVirtualizer,
}: {
  items: readonly T[];
  scroller: React.RefObject<HTMLElement | null>;
  estimate: (item: T, i: number) => number;
  keyOf: (item: T, i: number) => string;
  row: (item: T, i: number, p: RowProps | null) => React.ReactNode;
  overscan: number;
  gap: number;
  className?: string;
  style?: React.CSSProperties;
  onVirtualizer?: (v: Virtualizer<HTMLElement, Element> | null) => void;
}): React.ReactElement {
  const box = useRef<HTMLDivElement>(null);
  const [margin, setMargin] = useState<number>(0);
  const v = useVirtualizer<HTMLElement, Element>({
    count: items.length,
    getScrollElement: () => scroller.current,
    estimateSize: (i: number) => estimate(items[i], i),
    getItemKey: (i: number) => keyOf(items[i], i),
    overscan,
    gap,
    scrollMargin: margin,
    initialRect: { width: 0, height: typeof window === 'undefined' ? 800 : window.innerHeight },
    // 保活池藏起来的页里不量尺寸（virtualHidden.ts）：量出来全是 0，虚拟器会连着几十轮重画，手机上 React #185 白屏
    measureElement: measureShown,
    observeElementRect: observeRectShown,
  });
  // 列表在滚动区里的位置（scrollMargin）：挂上后父元素的 ref 就位时在 passive effect 里量一次并挂 ResizeObserver + 直接子元素 MutationObserver，
  // 列表项数变化时再复核；滚动重渲染不再跑无依赖 useLayoutEffect 反复强测布局。
  const ro = useRef<ResizeObserver | null>(null);
  const mo = useRef<MutationObserver | null>(null);
  const roRaf = useRef<number>(0);
  const scheduleMeasure = (): void => {
    if (roRaf.current) return;
    roRaf.current = window.requestAnimationFrame(() => {
      roRaf.current = 0;
      const b: HTMLDivElement | null = box.current;
      const s: HTMLElement | null = scroller.current;
      if (!b || !s || !shown(s)) return;
      const n: number = Math.round(offsetIn(b, s));
      setMargin((cur: number) => (Math.abs(cur - n) < 1 ? cur : n));
    });
  };
  const watch = (): void => {
    const el: HTMLDivElement | null = box.current;
    const sc: HTMLElement | null = scroller.current;
    // 藏着（保活池 display:none）时量出来是 0，不当真：露出来时下面的尺寸监听会再量
    if (!el || !sc || !shown(sc)) return;
    const m: number = Math.round(offsetIn(el, sc));
    setMargin((cur: number) => (Math.abs(cur - m) < 1 ? cur : m));
    if (typeof ResizeObserver !== 'undefined') {
      if (!ro.current) {
        ro.current = new ResizeObserver(scheduleMeasure);
        ro.current.observe(sc);
      }
      // 已经在看的元素再 observe 不重复；新出现的一组（如群聊一节、包一层 section 的头部折叠）也挂上
      for (const c of Array.from(sc.children)) ro.current.observe(c);
      if (el.parentElement && el.parentElement !== sc) ro.current.observe(el.parentElement);
    }
    if (typeof MutationObserver !== 'undefined' && !mo.current) {
      mo.current = new MutationObserver(() => {
        if (ro.current && scroller.current) {
          for (const c of Array.from(scroller.current.children)) ro.current.observe(c);
        }
        scheduleMeasure();
      });
      mo.current.observe(sc, { childList: true });
    }
  };
  useLayoutEffect(() => {
    watch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items.length]);
  useEffect(watch, []);
  useEffect(() => () => {
    if (roRaf.current) {
      window.cancelAnimationFrame(roRaf.current);
      roRaf.current = 0;
    }
    ro.current?.disconnect();
    ro.current = null;
    mo.current?.disconnect();
    mo.current = null;
  }, []);
  useLayoutEffect(() => {
    onVirtualizer?.(v);
    return () => onVirtualizer?.(null);
  }, [v, onVirtualizer]);
  // 每行的 ref 和序号按序号留着同一个对象：虚拟器自己重画（量到新高度、滚动）时行的属性不变，React.memo 的行跳过重画，
  // 行里的 Link 不换 ref、不重新量。以前每次都是新对象，看得见的每一行每次提交都重挂一次 ref、再量一次
  const rowProps = useRef<Map<number, RowProps>>(new Map());
  const vis = v.getVirtualItems();
  const top: number = vis.length ? vis[0].start - margin : 0;
  return (
    <div ref={box} className={className} style={{ ...style, height: v.getTotalSize(), position: 'relative' }}>
      <div style={{ position: 'absolute', top: 0, left: 0, right: 0, transform: `translateY(${top}px)`, display: 'flex', flexDirection: 'column', ...(gap ? { gap } : undefined) }}>
        {vis.map((vi) => {
          let p: RowProps | undefined = rowProps.current.get(vi.index);
          if (!p) rowProps.current.set(vi.index, (p = { ref: v.measureElement, 'data-index': vi.index }));
          return <React.Fragment key={vi.key}>{row(items[vi.index], vi.index, p)}</React.Fragment>;
        })}
      </div>
    </div>
  );
}
