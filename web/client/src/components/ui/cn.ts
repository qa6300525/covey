/**
 * components/ui 拼类名用的 cn：clsx 拼起来，tailwind-merge 去掉被后面覆盖的同类工具类。
 *
 * 方案 A v2 的令牌名（bg-surface、shadow-card、rounded-ctl…，接在 tailwind-theme.css 的 @theme inline 里）tailwind-merge 不认识，
 * 不登记的话它分不清 shadow-card 和 shadow-raised 是同一类，调用方传进来的覆盖不掉组件自带的那个。这里把它们登记上。
 */
import { clsx, type ClassValue } from 'clsx';
import { extendTailwindMerge } from 'tailwind-merge';

const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      color: [
        'page', 'canvas', 'surface', 'inset', 'field', 'hover', 'hover-2', 'line', 'line-strong', 'ink', 'ink-2', 'ink-3',
        'placeholder', 'brand', 'brand-hover', 'brand-fg', 'brand-tint', 'brand-ink', 'owner-bg', 'owner-line', 'pri', 'pri-fg', 'danger', 'danger-fg',
        'ok', 'ok-ink', 'ok-tint', 'warn', 'warn-ink', 'warn-tint', 'err', 'err-ink', 'err-tint',
      ],
      shadow: ['hairline', 'btn', 'card', 'raised', 'overlay', 'filled'],
      radius: ['chip', 'ctl', 'card', 'capsule'],
      ease: ['ui', 'ui-slide'],
    },
  },
});

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** 组件对外的 className 只收字符串（Base UI 也收按状态返回类名的函数，组件内部要先合并默认类，不往外放这条路） */
export type WithClassName<P> = Omit<P, 'className'> & { className?: string };
