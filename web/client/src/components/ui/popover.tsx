/**
 * 弹出框（Base UI Popover）：点一下在旁边浮出一块，Esc、点外面、焦点离开都会关，关了焦点回到触发按钮。
 *
 *   <Popover>
 *     <PopoverTrigger render={<Button variant="quiet">筛选</Button>} />
 *     <PopoverContent side="bottom" align="start">…</PopoverContent>
 *   </Popover>
 *
 * Portal 挂在 .cv 里、所在页失活自动关（portal.ts）。浮层的位置、翻边、贴边由 Base UI 算，不再手写定位。
 */
import * as React from 'react';
import { Popover as BasePopover } from '@base-ui/react/popover';
import { cn, type WithClassName } from './cn';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

export function Popover(props: React.ComponentProps<typeof BasePopover.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return <BasePopover.Root {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />;
}

export const PopoverTrigger = BasePopover.Trigger;
export const PopoverClose = BasePopover.Close;

/**
 * 浮层统一的外观：白卡（深色是提亮一档的石墨卡）、浮层阴影、14px 正文，进出淡入加 0.98 微缩。
 * 通过 @layer utilities 的 relative inset-auto 锁定在 Base UI Positioner 的正常文档流内，
 * 防止调用方附带的旧样式类（position: absolute/fixed 或 top/right/bottom/left）把弹窗拉出文档流导致 Positioner 塌缩。
 */
export const floatingPopup = cn(
  'relative inset-auto origin-(--transform-origin) rounded-card bg-surface text-ink shadow-overlay outline-none',
  'text-[14px] leading-(--ui-lh-body)',
  'transition-[opacity,scale] duration-(--ui-dur-color) ease-ui',
  'data-starting-style:scale-[0.98] data-starting-style:opacity-0 data-ending-style:scale-[0.98] data-ending-style:opacity-0 data-ending-style:pointer-events-none',
  'motion-reduce:transition-none',
);

export type PopoverContentProps = WithClassName<React.ComponentProps<typeof BasePopover.Popup>> &
  Pick<React.ComponentProps<typeof BasePopover.Positioner>, 'side' | 'align' | 'sideOffset' | 'alignOffset' | 'anchor'> & {
    /** 标题（读屏读它；不要可以不传） */
    title?: React.ReactNode;
  };

export function PopoverContent({
  className,
  side = 'bottom',
  align = 'center',
  sideOffset = 6,
  alignOffset,
  anchor,
  title,
  children,
  ...props
}: PopoverContentProps): React.ReactElement {
  return (
    <BasePopover.Portal container={cvContainer}>
      <BasePopover.Positioner side={side} align={align} sideOffset={sideOffset} alignOffset={alignOffset} anchor={anchor} collisionPadding={8} className="z-(--z-popover) outline-none">
        <BasePopover.Popup data-slot="popover" className={cn(floatingPopup, 'max-w-[calc(100vw-16px)] p-3', className, 'relative inset-auto')} {...props}>
          {title ? <BasePopover.Title className="mb-2 text-[14px] font-semibold text-ink">{title}</BasePopover.Title> : null}
          {children}
        </BasePopover.Popup>
      </BasePopover.Positioner>
    </BasePopover.Portal>
  );
}
