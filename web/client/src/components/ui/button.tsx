/**
 * 按钮与图标按钮（Base UI Button，配方照 coss ui 与 beautifului 的胶囊按钮）。
 *
 * - 变体：brand 电光蓝主钮（一屏最多一个）、solid 墨色实心钮、secondary 白底细环、ghost 柔灰底、quiet 透明（工具栏、行尾操作）、
 *   danger 危险操作。颜色全读方案 A v2 令牌，深浅色自动换。
 * - 尺寸：电脑上 sm 28px、md 32px、lg 36px；手机（粗指针）一律补到 44px 高，图标钮补到 44×44。
 * - 按下轻缩 0.96，减弱动效时不缩；键盘焦点环只给键盘。
 */
import * as React from 'react';
import { Button as BaseButton } from '@base-ui/react/button';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn, type WithClassName } from './cn';
import './ui.css';

export const buttonVariants = cva(
  [
    'ui-focus inline-flex shrink-0 cursor-pointer select-none items-center justify-center gap-1.5 whitespace-nowrap',
    'rounded-full border-0 font-medium leading-none',
    'transition-[background-color,color,box-shadow,transform,opacity] duration-(--ui-dur-color) ease-ui',
    'active:scale-[0.96] active:opacity-100 motion-reduce:active:scale-100',
    'data-disabled:pointer-events-none data-disabled:opacity-50',
    '[&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0',
  ].join(' '),
  {
    variants: {
      variant: {
        brand: 'bg-brand text-brand-fg shadow-filled hover:bg-brand-hover',
        solid: 'bg-pri text-pri-fg shadow-filled hover:opacity-90',
        secondary: 'bg-surface text-ink shadow-btn hover:bg-inset data-popup-open:bg-hover',
        ghost: 'bg-hover-2 text-ink hover:bg-line-strong data-popup-open:bg-line-strong',
        quiet: 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink data-popup-open:bg-hover data-popup-open:text-ink',
        danger: 'bg-danger text-danger-fg shadow-filled hover:opacity-90',
      },
      size: {
        sm: 'h-(--ui-ctl-sm) px-3 text-[12px] pointer-coarse:h-(--hit) pointer-coarse:px-4 pointer-coarse:text-[14px]',
        md: 'h-(--ui-ctl-md) px-4 text-[14px] pointer-coarse:h-(--hit)',
        lg: 'h-(--ui-ctl-lg) px-5 text-[14px] pointer-coarse:h-(--hit)',
      },
    },
    defaultVariants: { variant: 'secondary', size: 'md' },
  },
);

export type ButtonProps = WithClassName<React.ComponentProps<typeof BaseButton>> & VariantProps<typeof buttonVariants>;

export function Button({ className, variant, size, ...props }: ButtonProps): React.ReactElement {
  return <BaseButton data-slot="button" className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}

export const iconButtonVariants = cva(
  [
    'ui-focus ui-hit inline-flex shrink-0 cursor-pointer select-none items-center justify-center rounded-ctl border-0',
    'transition-[background-color,color,transform] duration-(--ui-dur-color) ease-ui',
    'active:scale-[0.96] active:opacity-100 motion-reduce:active:scale-100',
    'data-disabled:pointer-events-none data-disabled:opacity-50',
    '[&_svg]:pointer-events-none [&_svg]:shrink-0',
  ].join(' '),
  {
    variants: {
      variant: {
        quiet: 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink data-popup-open:bg-hover data-popup-open:text-ink',
        ghost: 'bg-hover-2 text-ink hover:bg-line-strong',
        secondary: 'bg-surface text-ink shadow-btn hover:bg-inset',
      },
      size: {
        sm: 'size-(--ui-ctl-sm) [&_svg]:size-4',
        md: 'size-(--ui-ctl-md) [&_svg]:size-4',
        lg: 'size-(--ui-ctl-lg) [&_svg]:size-5',
      },
    },
    defaultVariants: { variant: 'quiet', size: 'md' },
  },
);

export type IconButtonProps = WithClassName<Omit<React.ComponentProps<typeof BaseButton>, 'aria-label'>> &
  VariantProps<typeof iconButtonVariants> & {
    /** 图标钮没有字，读屏靠它：必填。要悬停提示就在外面套 Tooltip（不用原生 title） */
    label: string;
  };

/** 只有图标的按钮：看上去 28/32/36px，手机上手指能点的范围补到 44×44（ui-hit），读屏读 label */
export function IconButton({ className, variant, size, label, ...props }: IconButtonProps): React.ReactElement {
  return (
    <BaseButton
      data-slot="icon-button"
      aria-label={label}
      className={cn(iconButtonVariants({ variant, size }), className)}
      {...props}
    />
  );
}
