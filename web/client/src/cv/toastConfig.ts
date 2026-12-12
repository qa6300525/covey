/** 通知条偏移与旧版提示条纯配置（供 sonner.tsx、staleReload.ts 与单测共用） */
import type { ToasterProps } from 'sonner';

/** 手机顶部通知条偏移：贴近顶部安全区浮在只读顶栏上，避免向下遮挡详情页顶部开关（top 76–100px）与更多按钮 */
export const MOBILE_TOAST_TOP_OFFSET = 'calc(var(--sa-t) + 8px)';

export const STALE_TOAST_ID = 'covey-web-stale';

/** 答题失败提示条改放顶部居中，避免压住底部问题卡的提交回答按钮 */
export const ANSWER_FAILURE_TOAST_OPTIONS = {
  position: 'top-center' as const,
} as const;

/** 计算桌面/手机默认通知条位置与偏移 */
export function resolveToasterOffsets(desktop: boolean): {
  position: NonNullable<ToasterProps['position']>;
  offset: NonNullable<ToasterProps['offset']>;
  mobileOffset: NonNullable<ToasterProps['mobileOffset']>;
} {
  return {
    position: desktop ? 'bottom-center' : 'top-center',
    offset: desktop ? { top: 64, bottom: 136 } : { top: MOBILE_TOAST_TOP_OFFSET },
    mobileOffset: { top: MOBILE_TOAST_TOP_OFFSET, left: 12, right: 12 },
  };
}

/** 构造旧版页面提示条配置：可立即刷新，也提供「稍后」与关闭按钮，不长期挡屏 */
export function buildStaleToastOptions(onReload: () => void, onDismiss: () => void) {
  return {
    id: STALE_TOAST_ID,
    description: '这一页还是旧的：切到别处再回来会自动换成新版，草稿不丢',
    duration: Infinity,
    closeButton: true,
    action: { label: '现在刷新', onClick: onReload },
    cancel: { label: '稍后', onClick: onDismiss },
  };
}
