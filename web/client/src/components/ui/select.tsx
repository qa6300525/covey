/**
 * 下拉选择（Base UI Select）：替代原生 <select>，深浅色一致，选中项打勾，键盘上下选、回车定、Esc 关。
 *
 *   <Select value={model} onValueChange={setModel} items={MODELS}>
 *     <SelectTrigger placeholder="选模型" />
 *     <SelectContent>
 *       {MODELS.map((m) => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
 *     </SelectContent>
 *   </Select>
 *
 * items 传给 Root 以后，触发钮上显示的是选中项的 label 而不是 value。浮层按触发钮的宽度对齐，不盖住触发钮
 * （alignItemWithTrigger 关掉：它会往页面里插一段没进层的 <style>，这里再用 CSPProvider 兜一层，隐藏滚动条的两条规则在 ui.css）。
 */
import * as React from 'react';
import { Select as BaseSelect } from '@base-ui/react/select';
import { CSPProvider } from '@base-ui/react/csp-provider';
import { Check, ChevronDown } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { floatingPopup } from './popover';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

export function Select<Value, Multiple extends boolean | undefined = false>({ modal = false, ...props }: BaseSelect.Root.Props<Value, Multiple>): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <CSPProvider disableStyleElements>
      <BaseSelect.Root<Value, Multiple> modal={modal} {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />
    </CSPProvider>
  );
}

export type SelectTriggerProps = WithClassName<React.ComponentProps<typeof BaseSelect.Trigger>> & {
  /** 还没选时显示的灰字 */
  placeholder?: React.ReactNode;
};

/** 触发钮：柔灰槽底、10px 圆角，电脑 32px 高、手机 44px 且字号 16px（iOS 聚焦不放大） */
export function SelectTrigger({ className, placeholder, ...props }: SelectTriggerProps): React.ReactElement {
  return (
    <BaseSelect.Trigger
      data-slot="select-trigger"
      className={cn(
        'ui-focus inline-flex h-(--ui-ctl-md) min-w-32 cursor-pointer select-none items-center justify-between gap-2 rounded-ctl bg-field px-3',
        'text-left text-[14px] text-ink transition-colors duration-(--ui-dur-color) hover:bg-hover-2',
        'data-popup-open:bg-hover-2 data-disabled:pointer-events-none data-disabled:opacity-50',
        'pointer-coarse:h-(--hit) pointer-coarse:text-[16px]',
        className,
      )}
      {...props}
    >
      <BaseSelect.Value className="min-w-0 truncate data-placeholder:text-placeholder" placeholder={placeholder} />
      <BaseSelect.Icon className="flex shrink-0 text-ink-3">
        <ChevronDown className="size-4" />
      </BaseSelect.Icon>
    </BaseSelect.Trigger>
  );
}

export type SelectContentProps = WithClassName<React.ComponentProps<typeof BaseSelect.Popup>> &
  Pick<React.ComponentProps<typeof BaseSelect.Positioner>, 'side' | 'align' | 'sideOffset'>;

export function SelectContent({ className, side = 'bottom', align = 'start', sideOffset = 6, children, ...props }: SelectContentProps): React.ReactElement {
  return (
    <BaseSelect.Portal container={cvContainer}>
      <BaseSelect.Positioner side={side} align={align} sideOffset={sideOffset} collisionPadding={8} alignItemWithTrigger={false} className="z-(--z-popover) outline-none">
        <BaseSelect.Popup data-slot="select" className={cn(floatingPopup, 'min-w-(--anchor-width) max-w-[calc(100vw-16px)] p-1', className, 'relative inset-auto')} {...props}>
          <BaseSelect.List className="max-h-(--available-height) overflow-y-auto overscroll-contain">{children}</BaseSelect.List>
        </BaseSelect.Popup>
      </BaseSelect.Positioner>
    </BaseSelect.Portal>
  );
}

export function SelectItem({ className, children, ...props }: WithClassName<React.ComponentProps<typeof BaseSelect.Item>>): React.ReactElement {
  return (
    <BaseSelect.Item
      className={cn(
        'flex min-h-8 cursor-default select-none items-center gap-2 rounded-chip px-2.5 text-[14px] text-ink outline-none',
        'data-highlighted:bg-hover data-disabled:pointer-events-none data-disabled:opacity-50 pointer-coarse:min-h-(--hit)',
        className,
      )}
      {...props}
    >
      <BaseSelect.ItemText className="min-w-0 flex-1 truncate">{children}</BaseSelect.ItemText>
      <BaseSelect.ItemIndicator className="flex shrink-0">
        <Check className="size-4 text-brand-ink" />
      </BaseSelect.ItemIndicator>
    </BaseSelect.Item>
  );
}
