/**
 * 页签（Base UI Tabs）与分段选择（Segmented，Base UI ToggleGroup）。
 *
 * - Tabs：一块区域里切几页内容（笔记 / 进度与产物）。选中项下面一条 2px 细线滑过去，方向键切换。
 *     <Tabs value={tab} onValueChange={setTab}>
 *       <TabsList><Tab value="notes">笔记</Tab><Tab value="progress">进度与产物</Tab></TabsList>
 *       <TabsPanel value="notes">…</TabsPanel>
 *     </Tabs>
 * - Segmented：同一份内容换个看法（全部 / 等你 / 在做），没有各自的面板。柔灰槽里一块白底滑块跟着选中项滑。
 *     <Segmented value={filter} onValueChange={setFilter} items={[{ value: 'all', label: '全部' }, …]} />
 *
 * 两样在手机上每项都补到 44px 高；滑动在“减弱动效”下直接跳到位。
 */
import * as React from 'react';
import { Tabs as BaseTabs } from '@base-ui/react/tabs';
import { ToggleGroup } from '@base-ui/react/toggle-group';
import { Toggle } from '@base-ui/react/toggle';
import { cn, type WithClassName } from './cn';
import { segmentedPick } from './logic';
import './ui.css';

export function Tabs({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseTabs.Root>>): React.ReactElement {
  return <BaseTabs.Root className={cn('flex min-w-0 flex-col', className)} {...props} />;
}

export function TabsList({ className, children, ...props }: WithClassName<React.ComponentProps<typeof BaseTabs.List>>): React.ReactElement {
  return (
    <BaseTabs.List className={cn('relative z-0 flex min-w-0 items-center gap-1 border-b border-line', className)} {...props}>
      {children}
      <BaseTabs.Indicator
        className={cn(
          'absolute bottom-[-1px] left-0 h-0.5 w-(--active-tab-width) translate-x-(--active-tab-left) rounded-full bg-ink',
          'transition-[translate,width] duration-(--ui-dur-size) ease-ui motion-reduce:transition-none',
        )}
      />
    </BaseTabs.List>
  );
}

export function Tab({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseTabs.Tab>>): React.ReactElement {
  return (
    <BaseTabs.Tab
      className={cn(
        'ui-focus flex h-(--ui-ctl-lg) cursor-pointer select-none items-center gap-1.5 whitespace-nowrap border-0 bg-transparent px-2',
        'text-[14px] font-medium text-ink-3 transition-colors duration-(--ui-dur-color) hover:text-ink-2',
        'data-active:text-ink data-disabled:pointer-events-none data-disabled:opacity-50 pointer-coarse:h-(--hit)',
        '[&_svg]:size-4',
        className,
      )}
      {...props}
    />
  );
}

export function TabsPanel({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseTabs.Panel>>): React.ReactElement {
  return <BaseTabs.Panel className={cn('min-h-0 outline-none', className)} {...props} />;
}

export interface SegmentedItem<V extends string> {
  value: V;
  label: React.ReactNode;
  disabled?: boolean;
}

export interface SegmentedProps<V extends string>
  extends Omit<React.ComponentProps<typeof ToggleGroup>, 'value' | 'defaultValue' | 'onValueChange' | 'className' | 'children' | 'multiple'> {
  value: V;
  onValueChange: (value: V) => void;
  items: readonly SegmentedItem<V>[];
  /** 读屏读的名字（这一组在选什么） */
  label: string;
  size?: 'sm' | 'md';
  className?: string;
}

/** 分段选择：总有一项选中（再点选中的那项不会取消），白底滑块随选中项滑移 */
export function Segmented<V extends string>({ value, onValueChange, items, label, size = 'md', className, ...props }: SegmentedProps<V>): React.ReactElement {
  const box = React.useRef<HTMLDivElement | null>(null);
  const [thumb, setThumb] = React.useState<{ left: number; width: number } | null>(null);
  React.useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    // 字体晚到、容器变宽时选中项的位置会变：跟着量
    const measure = (): void => {
      const on: HTMLElement | null = el.querySelector<HTMLElement>('[data-pressed]');
      setThumb(on ? { left: on.offsetLeft, width: on.offsetWidth } : null);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [value, items]);
  return (
    <ToggleGroup
      {...props}
      ref={box}
      aria-label={label}
      value={[value]}
      onValueChange={(next: string[]) => {
        const picked: string | null = segmentedPick(next, value);
        if (picked !== null) onValueChange(picked as V);
      }}
      className={cn('relative isolate inline-flex min-w-0 items-center rounded-ctl bg-field p-0.5', className)}
    >
      {thumb ? (
        <span
          aria-hidden="true"
          className="absolute inset-y-0.5 left-0 -z-10 rounded-[8px] bg-surface shadow-btn transition-[translate,width] duration-(--ui-dur-size) ease-ui motion-reduce:transition-none"
          style={{ width: thumb.width, translate: `${thumb.left}px 0` }}
        />
      ) : null}
      {items.map((item) => (
        <Toggle
          key={item.value}
          value={item.value}
          disabled={item.disabled}
          className={cn(
            'ui-focus flex cursor-pointer select-none items-center justify-center whitespace-nowrap rounded-[8px] border-0 bg-transparent font-medium text-ink-2',
            'transition-colors duration-(--ui-dur-color) hover:text-ink data-pressed:text-ink data-disabled:pointer-events-none data-disabled:opacity-50',
            size === 'sm' ? 'h-6 px-2.5 text-[12px]' : 'h-7 px-3 text-[14px]',
            'pointer-coarse:h-(--hit) pointer-coarse:px-4',
          )}
        >
          {item.label}
        </Toggle>
      ))}
    </ToggleGroup>
  );
}
