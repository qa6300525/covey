import React from 'react';
import { cn } from '@client/src/lib/utils';
import {
  CircleAlertIcon,
  CircleCheckIcon,
  CircleXIcon,
  InfoIcon,
  Loader2Icon,
  XIcon,
} from 'lucide-react';
import { Toaster as Sonner, type ToasterProps } from 'sonner';
import { useUi } from '@client/src/cv/store';
import { resolveToasterOffsets } from '@client/src/cv/toastConfig';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import './toast.css';

/**
 * 工作台统一通知条（挂在 .cv 主题子树内）：
 * - 显式订阅 store.ts 的浅/深色并传给 Sonner，避免缺少 Provider 时退回默认深色；
 * - 桌面端悬于输入框上方居中（留出底距不压输入框顶边），手机端让出顶栏并保持操作按钮 >= 44px；
 * - 显式传 dir：Sonner 缺省 dir 时每次重画都 getComputedStyle(<html>) 读书写方向，切页那一刻样式正脏，等于整页强制同步重算一遍样式；
 * - memo：外壳每次换路由都重画，通知条的入参没变就不跟着重画。
 */
const Toaster = React.memo(function Toaster({ className, style, icons, theme, position, offset, mobileOffset, ...props }: ToasterProps) {
  const ui = useUi();
  const desktop: boolean = useIsDesktop();
  const defaults = resolveToasterOffsets(desktop);
  const resolvedTheme: ToasterProps['theme'] = theme ?? (ui.light ? 'light' : 'dark');
  const resolvedPosition: ToasterProps['position'] = position ?? defaults.position;
  const resolvedOffset: ToasterProps['offset'] = offset ?? defaults.offset;
  const resolvedMobileOffset: ToasterProps['mobileOffset'] = mobileOffset ?? defaults.mobileOffset;

  return (
    <Sonner
      dir="ltr"
      theme={resolvedTheme}
      className={cn('toaster cv-toaster group', className)}
      position={resolvedPosition}
      offset={resolvedOffset}
      mobileOffset={resolvedMobileOffset}
      icons={{
        success: <CircleCheckIcon className="size-4" style={{ color: 'var(--done)' }} />,
        info: <InfoIcon className="size-4" style={{ color: 'var(--a1)' }} />,
        warning: <CircleAlertIcon className="size-4" style={{ color: 'var(--wait)' }} />,
        error: <CircleXIcon className="size-4" style={{ color: 'var(--fail)' }} />,
        close: <XIcon className="size-4" style={{ color: 'var(--t3)' }} />,
        loading: <Loader2Icon className="size-4 animate-spin" style={{ color: 'var(--a1)' }} />,
        ...icons,
      }}
      style={
        {
          '--normal-bg': 'var(--surface)',
          '--normal-text': 'var(--ink)',
          '--normal-border': 'var(--hairline-strong)',
          '--border-radius': 'var(--r-lg)',
          ...style,
        } as React.CSSProperties
      }
      {...props}
    />
  );
});

export { Toaster };
