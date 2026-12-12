/**
 * 悬停提示（Base UI Tooltip）：替代原生 title，鼠标停一会儿或键盘聚焦时出，读屏读得到，深浅色一致。
 * 只放补充说明（图标钮叫什么、快捷键），要点的东西放进 Popover；触屏没有悬停，提示里的字不能是唯一的入口。
 *
 *   <Tooltip content="复制这一轮">
 *     <IconButton label="复制"><Copy /></IconButton>
 *   </Tooltip>
 *
 * 一组相邻的提示包一层 TooltipProvider：从一个移到下一个时不再等待，直接换。
 */
import * as React from 'react';
import { Tooltip as BaseTooltip } from '@base-ui/react/tooltip';
import { cn } from './cn';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

export function TooltipProvider({ delay = 500, ...props }: React.ComponentProps<typeof BaseTooltip.Provider>): React.ReactElement {
  return <BaseTooltip.Provider delay={delay} {...props} />;
}

export interface TooltipProps {
  /** 提示的字；空就只渲染 children */
  content: React.ReactNode;
  /** 触发它的元素（一个能拿到焦点的元素，按钮最好） */
  children: React.ReactElement;
  side?: React.ComponentProps<typeof BaseTooltip.Positioner>['side'];
  align?: React.ComponentProps<typeof BaseTooltip.Positioner>['align'];
  className?: string;
}

export function Tooltip({ content, children, side = 'top', align = 'center', className }: TooltipProps): React.ReactElement {
  const pane = usePaneClose<BaseTooltip.Root.ChangeEventDetails, BaseTooltip.Root.Actions>({});
  if (content === null || content === undefined || content === '') return children;
  return (
    <BaseTooltip.Root onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef}>
      <BaseTooltip.Trigger render={children} />
      <BaseTooltip.Portal container={cvContainer}>
        <BaseTooltip.Positioner side={side} align={align} sideOffset={6} collisionPadding={8} className="z-(--z-tooltip)">
          <BaseTooltip.Popup
            data-slot="tooltip"
            className={cn(
              'max-w-72 origin-(--transform-origin) rounded-chip bg-pri px-2 py-1 text-[12px] leading-[18px] text-pri-fg shadow-raised',
              'transition-[opacity,scale] duration-(--ui-dur-color) ease-ui',
              'data-starting-style:scale-[0.98] data-starting-style:opacity-0 data-ending-style:opacity-0 data-instant:duration-0',
              'motion-reduce:transition-none',
              className,
              'relative inset-auto',
            )}
          >
            {content}
          </BaseTooltip.Popup>
        </BaseTooltip.Positioner>
      </BaseTooltip.Portal>
    </BaseTooltip.Root>
  );
}
