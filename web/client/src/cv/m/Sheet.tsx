/** 手机底部弹层（基于 Base UI Drawer 封装）：全站从底部升起的面板共用。
 *
 * - 挂在 .cv 下（cvContainer），读得到主题令牌；所在保活页失活（usePaneClose）或路由 pathname 变化时自动关；
 * - 支持下滑跟手关、点遮罩关、Esc 关（closeOnEscape={false} 时按 Esc 拦截取消，如精读笔记边看边写）；
 * - 关闭时仅在焦点仍滞留抽屉内或退回 body 时才还原焦点，不抢走动作显式移到输入框的焦点；
 * - 兼容 done（顶栏取消/标题/完成）与 foot（贴左主钮+取消，避开右下宿主浮标）两种布局。
 */
import React, { useRef } from 'react';
import { Drawer as BaseDrawer } from '@base-ui/react/drawer';
import { cvContainer, RouteCloseGuard, usePaneClose } from '@/components/ui/portal';
import { isDialogCoveredByHigherModal } from '../avatarPicker';
import '@/components/ui/ui.css';

interface Act {
  label?: string;
  onClick: () => void;
  disabled?: boolean;
}

export const Sheet: React.FC<{
  open: boolean;
  onClose: () => void;
  /** 标题：顶栏中间那一行；没有顶栏时读屏用它 */
  title?: React.ReactNode;
  /** 顶栏右上的「完成」（主确认放这里时给） */
  done?: Act;
  /** 底部一行：主按钮贴左，「取消」紧跟在右边 */
  foot?: { primary: Act; cancel?: string };
  className?: string;
  scrimClassName?: string;
  /** 按 Esc 关不关，默认关；精读笔记这类写着东西的抽屉传 false */
  closeOnEscape?: boolean;
  /** 路由 pathname 改变时是否自动关闭，默认 true */
  closeOnRouteChange?: boolean;
  children: React.ReactNode;
}> = ({
  open,
  onClose,
  title,
  done,
  foot,
  className,
  scrimClassName,
  closeOnEscape = true,
  closeOnRouteChange = true,
  children,
}) => {
  const popupRef = useRef<HTMLDivElement | null>(null);
  const pane = usePaneClose<BaseDrawer.Root.ChangeEventDetails, BaseDrawer.Root.Actions>({
    open,
    onOpenChange: (next, details) => {
      if (next) return;
      if (details.reason === 'escape-key' && (!closeOnEscape || isDialogCoveredByHigherModal(popupRef.current))) {
        details.cancel();
        return;
      }
      onClose();
    },
  });

  const handleFinalFocus = (): boolean => {
    if (typeof document === 'undefined') return false;
    const active: Element | null = document.activeElement;
    const sheetEl: HTMLDivElement | null = popupRef.current;
    const shouldRestore: boolean = !active || active === document.body || Boolean(sheetEl && sheetEl.contains(active));
    return shouldRestore;
  };

  return (
    <>
      {closeOnRouteChange ? <RouteCloseGuard open={open} onClose={onClose} /> : null}
      <BaseDrawer.Root
        open={open}
        swipeDirection="down"
        onOpenChange={pane.onOpenChange}
        actionsRef={pane.actionsRef}
      >
        <BaseDrawer.Portal container={cvContainer}>
          <BaseDrawer.Backdrop className={`ui-drawer-backdrop m-scrim${scrimClassName ? ` ${scrimClassName}` : ''}`} />
          <BaseDrawer.Viewport className="ui-drawer-viewport" data-side="bottom">
            <BaseDrawer.Popup
              ref={popupRef}
              data-slot="drawer"
              data-side="bottom"
              aria-modal="true"
              className={`ui-drawer m-sheet${className ? ` ${className}` : ''}`}
              finalFocus={handleFinalFocus}
            >
              <div className="m-sheet-grip" aria-hidden="true">
                <span className="ui-drawer-grip" />
              </div>
              {done ? (
                <div className="m-sheet-bar">
                  <button type="button" className="m-sheet-x" onClick={onClose}>取消</button>
                  <BaseDrawer.Title render={<h2 />}>{title}</BaseDrawer.Title>
                  <button type="button" className="m-sheet-done" onClick={done.onClick} disabled={done.disabled}>
                    {done.label ?? '确定'}
                  </button>
                </div>
              ) : title ? (
                <BaseDrawer.Title className="m-sheet-title" render={<h2 />}>{title}</BaseDrawer.Title>
              ) : (
                <BaseDrawer.Title className="sr-only">操作面板</BaseDrawer.Title>
              )}
              <BaseDrawer.Content className="m-sheet-body">{children}</BaseDrawer.Content>
              {foot ? (
                <div className="m-sheet-foot">
                  <button
                    type="button"
                    className="btn pri"
                    onClick={foot.primary.onClick}
                    disabled={foot.primary.disabled}
                  >
                    {foot.primary.label ?? '确定'}
                  </button>
                  <button type="button" className="btn" onClick={onClose}>{foot.cancel ?? '取消'}</button>
                </div>
              ) : null}
            </BaseDrawer.Popup>
          </BaseDrawer.Viewport>
        </BaseDrawer.Portal>
      </BaseDrawer.Root>
    </>
  );
};
