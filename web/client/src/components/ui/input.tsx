/**
 * 输入框（Base UI Input）与开关（Base UI Switch）。
 *
 * - Input：柔灰槽底、10px 圆角、无硬边框，聚焦时一圈焦点蓝。电脑 32px 高、14px 字；手机 44px 高、16px 字（iOS 对 16px
 *   以下的输入框一聚焦就整页放大）。占位字过 4.5:1。search 变体左边带放大镜。
 *     <Input value={q} onValueChange={setQ} placeholder="搜话题" variant="search" />
 * - Switch：克制的开关，开是电光蓝、关是柔灰，滑块不回弹；电脑 32×20，手机热区补到 44px。
 *     <Switch checked={on} onCheckedChange={setOn} aria-label="开机自动启动" />
 */
import * as React from 'react';
import { Input as BaseInput } from '@base-ui/react/input';
import { Switch as BaseSwitch } from '@base-ui/react/switch';
import { Search } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import './ui.css';

export type InputProps = WithClassName<React.ComponentProps<typeof BaseInput>> & {
  /** search：左边放大镜，给搜索框用 */
  variant?: 'default' | 'search';
};

const fieldClass = cn(
  'h-(--ui-ctl-md) w-full min-w-0 rounded-ctl border-0 bg-field px-3 text-[14px] text-ink outline-none',
  'shadow-[inset_0_0_0_1px_transparent] transition-[box-shadow,background-color] duration-(--ui-dur-color) ease-ui',
  'placeholder:text-placeholder hover:bg-hover-2',
  'focus-visible:bg-surface focus-visible:shadow-[inset_0_0_0_1px_var(--ui-ring),0_0_0_3px_var(--ui-brand-tint)]',
  'data-disabled:pointer-events-none data-disabled:opacity-50 data-invalid:shadow-[inset_0_0_0_1px_var(--ui-err)]',
  'pointer-coarse:h-(--hit) pointer-coarse:text-[16px]',
);

export function Input({ className, variant = 'default', ...props }: InputProps): React.ReactElement {
  if (variant === 'search') {
    return (
      <span className={cn('relative flex min-w-0 items-center', className)}>
        <Search aria-hidden="true" className="pointer-events-none absolute left-3 size-4 text-ink-3" />
        <BaseInput data-slot="input" type="search" className={cn(fieldClass, 'pl-9')} {...props} />
      </span>
    );
  }
  return <BaseInput data-slot="input" className={cn(fieldClass, className)} {...props} />;
}

export function Switch({ className, ...props }: WithClassName<React.ComponentProps<typeof BaseSwitch.Root>>): React.ReactElement {
  return (
    <BaseSwitch.Root
      data-slot="switch"
      className={cn(
        'ui-focus ui-hit relative inline-flex h-5 w-8 shrink-0 cursor-pointer items-center rounded-full border-0 bg-line-strong p-0.5',
        'transition-colors duration-(--ui-dur-color) ease-ui data-checked:bg-brand',
        'data-disabled:pointer-events-none data-disabled:opacity-50',
        className,
      )}
      {...props}
    >
      <BaseSwitch.Thumb
        className={cn(
          'block size-4 rounded-full bg-brand-fg shadow-btn',
          'transition-transform duration-(--ui-dur-size) ease-ui data-checked:translate-x-3 motion-reduce:transition-none',
        )}
      />
    </BaseSwitch.Root>
  );
}
