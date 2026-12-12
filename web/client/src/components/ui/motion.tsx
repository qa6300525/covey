/**
 * 规格书第三节的五项动效原语（配方照 beautifului，MIT）。规矩：一个区域同时最多一个动效；报告状态的动效不回弹、行高不跳；
 * 不做滚动淡入和循环演示；“减弱动效”打开时一律直接到位（ui.css 里的降级，加上这里 JS 里的判断）。
 *
 * 1. GlideMenu：一块柔灰底随悬停、键盘焦点在行间滑移（侧栏导航、提问卡选项）。行上标 data-glide-row。
 * 2. Fold + Stagger + useAutoFold：过程卡、任务行的平滑折叠，左侧竖线随内容展开，步骤逐条错开上浮；跑完约 2.6 秒自动收成
 *    一行，用户手动点过就听用户的。
 * 3. SlideSwap + Odometer：提问卡翻题时题干竖着滑、卡片高度平滑过渡，左下角页码一位一位滚动。
 * 4. 状态圆徽标轻弹出与出错重试转圈：在 badge.tsx 的 StatusBadge。
 * 5. switchTheme：切深浅色那一下所有过渡停一帧，整页一次换完，不再几百个节点各自慢慢变色。
 */
import * as React from 'react';
import { cn } from './cn';
import { AUTO_FOLD_MS, glideOffset, odometerParts, prefersReducedMotion, slideDirection } from './logic';
import './ui.css';

export { AUTO_FOLD_MS, prefersReducedMotion, switchTheme, THEME_SWITCHING } from './logic';

// ── 1 · GlideMenu ──────────────────────────────────────────────

export interface GlideMenuProps extends React.ComponentProps<'div'> {
  /** 底块额外的类名（比如换成 bg-hover-2） */
  markClassName?: string;
}

interface GlideBox {
  y: number;
  h: number;
  on: boolean;
  jump: boolean;
}

/** 行上的柔灰底只画一块，悬停、键盘焦点到哪一行它滑到哪一行（220ms 减速曲线）；移出整组时淡出，再进来时直接出现在那一行 */
export function GlideMenu({ className, markClassName, children, onPointerOver, onPointerLeave, onFocus, onBlur, ...props }: GlideMenuProps): React.ReactElement {
  const box = React.useRef<HTMLDivElement | null>(null);
  const [mark, setMark] = React.useState<GlideBox>({ y: 0, h: 0, on: false, jump: true });
  // 底块现在停在哪一行：pointerover 在行里每跨过一个子元素（图标、标题、徽标）都会冒上来一次，同一行不再量位置、不再重画
  const atRow = React.useRef<HTMLElement | null>(null);
  const moveTo = (target: EventTarget | null): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !(target instanceof Element)) return;
    const row: HTMLElement | null = target.closest<HTMLElement>('[data-glide-row]');
    if (!row || row === atRow.current || !el.contains(row) || row.matches('[data-disabled],[aria-disabled="true"]')) return;
    atRow.current = row;
    const top: number = glideOffset(row.getBoundingClientRect().top, el.getBoundingClientRect().top, el.scrollTop);
    const h: number = row.offsetHeight;
    setMark((was) => (was.on && was.y === top && was.h === h ? was : { y: top, h, on: true, jump: !was.on }));
  };
  const isKeyboardFocused = (node: EventTarget | null): boolean => {
    if (!(node instanceof Element)) return false;
    try {
      return node.matches(':focus-visible');
    } catch {
      return false;
    }
  };
  const hide = (): void => {
    atRow.current = null;
    setMark((was) => (was.on ? { ...was, on: false } : was));
  };
  // 外面重画过（行可能换了顺序、高度）：下一次悬停照常重新量
  React.useEffect(() => {
    atRow.current = null;
  }, [children]);
  React.useEffect(() => {
    if (!mark.jump || !mark.on) return undefined;
    // 第一次出现那一帧不带滑动，下一帧起再滑
    const id: number = requestAnimationFrame(() => setMark((was) => ({ ...was, jump: false })));
    return () => cancelAnimationFrame(id);
  }, [mark.jump, mark.on]);
  return (
    <div
      ref={box}
      className={cn('ui-glide', className)}
      onPointerOver={(e) => {
        moveTo(e.target);
        onPointerOver?.(e);
      }}
      onPointerLeave={(e) => {
        const ae: Element | null = typeof document !== 'undefined' ? document.activeElement : null;
        // 仅在键盘焦点停在容器内时保留高亮；鼠标点击留下的焦点在移出指针时立即收起，避免滑动底块粘在途经行上
        if (!ae || !box.current?.contains(ae) || !isKeyboardFocused(ae)) hide();
        onPointerLeave?.(e);
      }}
      onFocus={(e) => {
        if (isKeyboardFocused(e.target)) moveTo(e.target);
        onFocus?.(e);
      }}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node | null)) hide();
        onBlur?.(e);
      }}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn('ui-glide-mark', markClassName)}
        data-on={mark.on ? '' : undefined}
        data-jump={mark.jump ? '' : undefined}
        style={{ '--glide-y': `${mark.y}px`, '--glide-h': `${mark.h}px` } as React.CSSProperties}
      />
      {children}
    </div>
  );
}

// ── 2 · Fold、Stagger、useAutoFold ─────────────────────────────

export interface FoldProps extends React.ComponentProps<'div'> {
  open: boolean;
  /** 左侧 1px 竖线串起里面的步骤（过程卡） */
  rail?: boolean;
}

/** 高度 0 ↔ 内容高度的平滑折叠（grid 行 0fr → 1fr，360ms）；内容一直挂着，收起时读屏和 Tab 都跳过它 */
export function Fold({ open, rail, className, children, ...props }: FoldProps): React.ReactElement {
  return (
    <div className="ui-fold" data-open={open ? '' : undefined} {...(open ? {} : { inert: true, 'aria-hidden': true })}>
      <div className="ui-fold-inner">
        <div className={cn(rail && 'ui-fold-rail', className)} {...props}>
          {children}
        </div>
      </div>
    </div>
  );
}

/** 子项逐条错开 100ms 轻柔上浮 8px：只在挂上来那一刻动一次（新出现的步骤），不随滚动重放 */
export function Stagger({ className, children, ...props }: React.ComponentProps<'div'>): React.ReactElement {
  return (
    <div className={cn('ui-stagger', className)} {...props}>
      {React.Children.map(children, (child, i) =>
        React.isValidElement<{ style?: React.CSSProperties }>(child)
          ? React.cloneElement(child, { style: { ...child.props.style, '--i': i } as React.CSSProperties })
          : child,
      )}
    </div>
  );
}

/**
 * 过程卡的开合：在跑时展开，跑完 AUTO_FOLD_MS 以后自动收成一行；用户自己点过一次（toggle）就锁成手动，之后只听用户的。
 * 返回 open 和 toggle。
 */
export function useAutoFold(running: boolean): { open: boolean; toggle: () => void; manual: boolean } {
  const [open, setOpen] = React.useState<boolean>(running);
  const [manual, setManual] = React.useState<boolean>(false);
  React.useEffect(() => {
    if (manual) return undefined;
    if (running) {
      setOpen(true);
      return undefined;
    }
    const id: ReturnType<typeof setTimeout> = setTimeout(() => setOpen(false), AUTO_FOLD_MS);
    return () => clearTimeout(id);
  }, [running, manual]);
  const toggle = React.useCallback((): void => {
    setManual(true);
    setOpen((was) => !was);
  }, []);
  return { open, toggle, manual };
}

// ── 3 · SlideSwap、Odometer ────────────────────────────────────

export interface SlideSwapProps {
  /** 第几题：变了就把旧的一页竖着滑走、新的一页滑进来；变大往上滑，变小往下滑 */
  index: number;
  children: React.ReactNode;
  className?: string;
}

interface Pane {
  index: number;
  node: React.ReactNode;
  dir: 'up' | 'down';
}

/** 翻题竖滑：旧题往上滑出、新题从下面滑进（360ms 柔和减速），仅切题过渡期间锁定高度，静止后释放高度与裁切避免遮挡动态内容 */
export function SlideSwap({ index, children, className }: SlideSwapProps): React.ReactElement {
  const current = React.useRef<HTMLDivElement | null>(null);
  const last = React.useRef<{ index: number; node: React.ReactNode }>({ index, node: children });
  const prevHeight = React.useRef<number | null>(null);
  const [seen, setSeen] = React.useState<number>(index);
  const [leaving, setLeaving] = React.useState<Pane | null>(null);
  const [height, setHeight] = React.useState<number | null>(null);
  if (seen !== index) {
    // 上一次画的那页留下来做离场；减弱动效时直接换
    const reduce: boolean = prefersReducedMotion();
    setSeen(index);
    setLeaving(reduce ? null : { ...last.current, dir: slideDirection(seen, index) });
    if (!reduce && prevHeight.current !== null) setHeight(prevHeight.current);
  }
  React.useLayoutEffect(() => {
    last.current = { index, node: children };
    const el: HTMLDivElement | null = current.current;
    if (el && !leaving) prevHeight.current = el.offsetHeight;
  });
  React.useLayoutEffect(() => {
    if (!leaving) {
      setHeight(null);
      return undefined;
    }
    const el: HTMLDivElement | null = current.current;
    if (!el) return undefined;
    const raf: number = window.requestAnimationFrame(() => {
      if (current.current) setHeight(current.current.offsetHeight);
    });
    if (typeof ResizeObserver === 'undefined') return () => window.cancelAnimationFrame(raf);
    const watch = new ResizeObserver(() => setHeight(el.offsetHeight));
    watch.observe(el);
    return () => {
      window.cancelAnimationFrame(raf);
      watch.disconnect();
    };
  }, [index, leaving]);
  React.useEffect(() => {
    if (!leaving) return undefined;
    const id: ReturnType<typeof setTimeout> = setTimeout(() => {
      setLeaving(null);
      setHeight(null);
    }, 400);
    return () => clearTimeout(id);
  }, [leaving]);
  const animating: boolean = Boolean(leaving);
  return (
    <div
      className={cn('ui-slide', className)}
      data-animating={animating ? '1' : undefined}
      style={animating && height !== null ? { height } : undefined}
    >
      {leaving ? (
        <div key={`leave-${leaving.index}`} className="ui-slide-pane" data-leave={leaving.dir} aria-hidden="true" inert>
          {leaving.node}
        </div>
      ) : null}
      <div key={`pane-${index}`} ref={current} className="ui-slide-pane" data-enter={leaving ? leaving.dir : undefined}>
        {children}
      </div>
    </div>
  );
}

/** 里程表数字：每一位是一条 0–9 的竖条，值变了竖条滚到新数字（1/3 → 2/3 的“1”滚成“2”）；非数字原样显示 */
export function Odometer({ value, className }: { value: number | string; className?: string }): React.ReactElement {
  const text: string = String(value);
  return (
    <span className={cn('ui-odometer', className)} aria-label={text} role="img">
      {odometerParts(value).map((part, i) =>
        'digit' in part ? (
          <span key={`${text.length}-${i}`} className="ui-odometer-digit" aria-hidden="true">
            <span className="ui-odometer-strip" style={{ '--d': part.digit } as React.CSSProperties}>
              {DIGITS.map((d) => (
                <span key={d}>{d}</span>
              ))}
            </span>
          </span>
        ) : (
          <span key={`${text.length}-${i}`} aria-hidden="true">
            {part.text}
          </span>
        ),
      )}
    </span>
  );
}
const DIGITS: readonly string[] = ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9'];
