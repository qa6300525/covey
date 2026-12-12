/**
 * 折叠（Base UI Collapsible）：一块内容收起、展开，高度平滑过渡，收起后内容卸掉不占地方。
 *
 *   <Collapsible>
 *     <CollapsibleTrigger>用了 3 个工具 · 42 秒</CollapsibleTrigger>
 *     <CollapsiblePanel>…</CollapsiblePanel>
 *   </Collapsible>
 *
 * 触发钮自带一个朝右的小箭头，展开时转到朝下。要“内容一直挂着、只把高度收到 0”的（过程卡、任务行）用 motion.tsx 的 Fold。
 * 所在页失活时不收起：折叠是页面自己的状态，回来还是原样。
 */
import * as React from 'react';
import { Collapsible as BaseCollapsible } from '@base-ui/react/collapsible';
import { ChevronRight } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import './ui.css';

export const Collapsible = BaseCollapsible.Root;

export function CollapsibleTrigger({ className, children, ...props }: WithClassName<React.ComponentProps<typeof BaseCollapsible.Trigger>>): React.ReactElement {
  return (
    <BaseCollapsible.Trigger
      className={cn(
        'group ui-focus inline-flex min-h-7 cursor-pointer select-none items-center gap-1 rounded-chip border-0 bg-transparent px-1 text-[12px] text-ink-3',
        'transition-colors duration-(--ui-dur-color) hover:text-ink-2 data-panel-open:text-ink-2 pointer-coarse:min-h-(--hit)',
        className,
      )}
      {...props}
    >
      <ChevronRight
        aria-hidden="true"
        className="size-3.5 shrink-0 transition-transform duration-(--ui-dur-color) ease-ui group-data-panel-open:rotate-90 motion-reduce:transition-none"
      />
      {children}
    </BaseCollapsible.Trigger>
  );
}

export function CollapsiblePanel({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseCollapsible.Panel>>): React.ReactElement {
  return (
    <BaseCollapsible.Panel
      className={cn(
        'h-(--collapsible-panel-height) overflow-hidden transition-[height] duration-(--ui-dur-fold) ease-ui',
        'data-starting-style:h-0 data-ending-style:h-0 motion-reduce:transition-none',
        className,
      )}
      {...props}
    />
  );
}
