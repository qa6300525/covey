/**
 * 菜单（Base UI Menu）：行尾“⋯”、右键菜单、收进去的次要操作都用它，不再手写定位和 Esc。
 *
 *   <Menu>
 *     <MenuTrigger render={<IconButton label="更多"><MoreHorizontal /></IconButton>} />
 *     <MenuContent align="end">
 *       <MenuItem onClick={copy}>复制</MenuItem>
 *       <MenuSeparator />
 *       <MenuItem tone="danger" onClick={stop}>停止这个话题</MenuItem>
 *     </MenuContent>
 *   </Menu>
 *
 * 方向键在项之间走、字母键跳到开头相同的项、Esc 关、关了焦点回触发钮，都由 Base UI 管。手机上每项 44px 高。
 */
import * as React from 'react';
import { Menu as BaseMenu } from '@base-ui/react/menu';
import { Check } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { floatingPopup } from './popover';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

/**
 * 默认不做模态（Base UI 的 Menu 默认是模态）：模态时开着菜单会铺一层透明全屏罩，点菜单外面的第一下只关菜单，
 * 点顶部工作标签、侧栏话题都像“点了没反应”。这里的菜单都是行尾“⋯”这类轻菜单，点外面就关、这一下照常生效。
 */
export function Menu({ modal = false, ...props }: React.ComponentProps<typeof BaseMenu.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return <BaseMenu.Root {...props} modal={modal} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />;
}

export const MenuTrigger = BaseMenu.Trigger;
export const MenuGroup = BaseMenu.Group;
export const MenuRadioGroup = BaseMenu.RadioGroup;

export type MenuContentProps = WithClassName<React.ComponentProps<typeof BaseMenu.Popup>> &
  Pick<React.ComponentProps<typeof BaseMenu.Positioner>, 'side' | 'align' | 'sideOffset' | 'alignOffset' | 'anchor' | 'positionMethod'>;

export function MenuContent({
  className,
  side = 'bottom',
  align = 'start',
  sideOffset = 6,
  alignOffset,
  anchor,
  positionMethod,
  ...props
}: MenuContentProps): React.ReactElement {
  return (
    <BaseMenu.Portal container={cvContainer}>
      <BaseMenu.Positioner
        side={side}
        align={align}
        sideOffset={sideOffset}
        alignOffset={alignOffset}
        anchor={anchor}
        positionMethod={positionMethod}
        collisionPadding={8}
        className="z-(--z-popover) outline-none"
      >
        <BaseMenu.Popup data-slot="menu" className={cn(floatingPopup, 'min-w-40 max-w-[calc(100vw-16px)] p-1', className, 'relative inset-auto')} {...props} />
      </BaseMenu.Positioner>
    </BaseMenu.Portal>
  );
}

const itemClass = cn(
  'flex min-h-8 w-full cursor-default select-none items-center gap-2 rounded-chip px-2.5 text-left text-[14px] text-ink outline-none',
  'data-highlighted:bg-hover data-disabled:pointer-events-none data-disabled:opacity-50',
  'pointer-coarse:min-h-(--hit) [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-ink-3',
);

export type MenuItemProps = WithClassName<React.ComponentProps<typeof BaseMenu.Item>> & {
  /** danger：删除、停止这类撤不回的操作，字是危险红 */
  tone?: 'default' | 'danger';
  /** 行尾的快捷键或补充说明，灰字小号 */
  hint?: React.ReactNode;
};

export function MenuItem({ className, tone = 'default', hint, children, ...props }: MenuItemProps): React.ReactElement {
  return (
    <BaseMenu.Item className={cn(itemClass, tone === 'danger' && 'text-err-ink [&_svg]:text-err-ink', className)} {...props}>
      {children}
      {hint ? <span className="ml-auto pl-4 text-[12px] text-ink-3">{hint}</span> : null}
    </BaseMenu.Item>
  );
}

export function MenuCheckboxItem({ className, children, ...props }: WithClassName<React.ComponentProps<typeof BaseMenu.CheckboxItem>>): React.ReactElement {
  return (
    <BaseMenu.CheckboxItem className={cn(itemClass, 'pr-8', className)} {...props}>
      {children}
      <BaseMenu.CheckboxItemIndicator className="ml-auto flex">
        <Check className="text-brand-ink" />
      </BaseMenu.CheckboxItemIndicator>
    </BaseMenu.CheckboxItem>
  );
}

export function MenuRadioItem({ className, children, ...props }: WithClassName<React.ComponentProps<typeof BaseMenu.RadioItem>>): React.ReactElement {
  return (
    <BaseMenu.RadioItem className={cn(itemClass, className)} {...props}>
      {children}
      <BaseMenu.RadioItemIndicator className="ml-auto flex">
        <Check className="text-brand-ink" />
      </BaseMenu.RadioItemIndicator>
    </BaseMenu.RadioItem>
  );
}

export function MenuLabel({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseMenu.GroupLabel>>): React.ReactElement {
  return <BaseMenu.GroupLabel className={cn('px-2.5 pb-1 pt-2 text-[12px] text-ink-3', className)} {...props} />;
}

export function MenuSeparator({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseMenu.Separator>>): React.ReactElement {
  return <BaseMenu.Separator className={cn('mx-2 my-1 h-px bg-line', className)} {...props} />;
}
