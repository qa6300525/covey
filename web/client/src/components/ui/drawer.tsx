/**
 * 抽屉（Base UI Drawer）：电脑上从右边滑出的侧面板（side="right"），手机上从底部升起的抽屉（side="bottom"，即 Sheet）。
 * 跟手拖着关（向右或向下甩）、Esc 关、点遮罩关，打开时焦点关在里面，关了回到打开它的按钮。
 *
 *   <Drawer open={open} onOpenChange={setOpen} side={desktop ? 'right' : 'bottom'}>
 *     <DrawerContent title="进度与产物">…</DrawerContent>
 *   </Drawer>
 *
 * 所在页失活（保活池把页藏起来、切走路由）时当场关上并卸掉遮罩，告诉调用方复位（portal.ts）：以前进度抽屉切走以后
 * 遮罩还锁在全屏最上层、挡住所有点击，就是少了这一条。
 */
import * as React from 'react';
import { Drawer as BaseDrawer } from '@base-ui/react/drawer';
import { X } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { IconButton } from './button';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

export type DrawerSide = 'right' | 'bottom';

const SideContext = React.createContext<DrawerSide>('bottom');

export type DrawerProps = React.ComponentProps<typeof BaseDrawer.Root> & {
  /** 从哪边出来：right 电脑侧面板，bottom 手机底部抽屉（默认） */
  side?: DrawerSide;
};

export function Drawer({ side = 'bottom', ...props }: DrawerProps): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <SideContext.Provider value={side}>
      <BaseDrawer.Root swipeDirection={side === 'right' ? 'right' : 'down'} {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />
    </SideContext.Provider>
  );
}

export const DrawerTrigger = BaseDrawer.Trigger;
export const DrawerClose = BaseDrawer.Close;

export type DrawerContentProps = WithClassName<React.ComponentProps<typeof BaseDrawer.Popup>> & {
  /** 抽屉的标题，读屏读它；要自己画头部就不传，另放 DrawerTitle */
  title?: React.ReactNode;
  /** 头部右侧的关闭叉（手机底部抽屉默认没有，靠下滑和遮罩关） */
  closable?: boolean;
  /** 去掉默认内边距与外层滚动，由调用方自绘粘性顶栏与内容区 */
  noPadding?: boolean;
};

export function DrawerContent({ className, title, closable, noPadding = false, children, ...props }: DrawerContentProps): React.ReactElement {
  const side: DrawerSide = React.useContext(SideContext);
  const showClose: boolean = closable ?? side === 'right';
  return (
    <BaseDrawer.Portal container={cvContainer}>
      <BaseDrawer.Backdrop className="ui-drawer-backdrop" />
      <BaseDrawer.Viewport className="ui-drawer-viewport" data-side={side}>
        <BaseDrawer.Popup data-slot="drawer" data-side={side} aria-modal="true" className={cn('ui-drawer', className)} {...props}>
          {side === 'bottom' ? <div className="ui-drawer-grip" aria-hidden="true" /> : null}
          {title || showClose ? (
            <div className="flex min-h-12 shrink-0 items-center gap-2 px-4 pt-2">
              {title ? <BaseDrawer.Title className="min-w-0 flex-1 truncate text-[16px] font-semibold text-ink">{title}</BaseDrawer.Title> : <span className="flex-1" />}
              {showClose ? (
                <BaseDrawer.Close
                  render={
                    <IconButton label="关闭" size="sm">
                      <X />
                    </IconButton>
                  }
                />
              ) : null}
            </div>
          ) : null}
          <BaseDrawer.Content
            className={cn(
              'min-h-0 flex-1',
              noPadding
                ? 'flex flex-col overflow-hidden p-0'
                : 'overflow-y-auto overscroll-contain px-4 pb-4 text-[14px] leading-(--ui-lh-body)',
            )}
          >
            {children}
          </BaseDrawer.Content>
        </BaseDrawer.Popup>
      </BaseDrawer.Viewport>
    </BaseDrawer.Portal>
  );
}

export const DrawerTitle = BaseDrawer.Title;
export const DrawerDescription = BaseDrawer.Description;

/** 手机底部抽屉的叫法：同一个组件，side 定成 bottom */
export function Sheet(props: Omit<DrawerProps, 'side'>): React.ReactElement {
  return <Drawer {...props} side="bottom" />;
}
export const SheetContent = DrawerContent;
