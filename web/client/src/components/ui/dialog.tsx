/**
 * 对话框（Base UI Dialog）：要用户停下来看一眼、确认一下的事。打开时焦点关在框里（Tab 只在框里转）、背后不能点、Esc 关，
 * 关了焦点回到打开它的按钮。
 *
 *   <Dialog open={open} onOpenChange={setOpen}>
 *     <DialogContent title="删除这条记忆？" description="删了就找不回来。">
 *       <DialogFooter>
 *         <DialogClose render={<Button variant="secondary">取消</Button>} />
 *         <Button variant="danger" onClick={remove}>删除</Button>
 *       </DialogFooter>
 *     </DialogContent>
 *   </Dialog>
 *
 * 手机上要从底部滑出的用 Drawer（drawer.tsx）。所在页失活自动关（portal.ts）。
 */
import * as React from 'react';
import { Dialog as BaseDialog } from '@base-ui/react/dialog';
import { X } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { IconButton } from './button';
import { cvContainer, usePaneClose } from './portal';
import './ui.css';

export function Dialog(props: React.ComponentProps<typeof BaseDialog.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return <BaseDialog.Root {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />;
}

export const DialogTrigger = BaseDialog.Trigger;
export const DialogClose = BaseDialog.Close;
export const DialogTitle = BaseDialog.Title;
export const DialogDescription = BaseDialog.Description;

type DialogSize = 'sm' | 'md' | 'lg' | 'xl' | 'full';

const Z_CLASS = {
  modal: 'z-(--z-modal)',
  viewer: 'z-(--z-viewer)',
  command: 'z-(--z-command)',
  annotator: 'z-(--z-annotator)',
} as const;

export type DialogContentProps = WithClassName<React.ComponentProps<typeof BaseDialog.Popup>> & {
  /** 标题：写具体的动作和对象（“删除这条记忆？”），读屏也读它；自定义头部时可配合 hideHeader 只给读屏 */
  title: React.ReactNode;
  /** 标题下面一句影响说明 */
  description?: React.ReactNode;
  /** 右上角的关闭叉，默认有 */
  closable?: boolean;
  /** 尺寸档位：默认 md (480px) */
  size?: DialogSize;
  /** 位置：默认居中，命令面板传 top */
  position?: 'center' | 'top';
  /** 层级：默认 modal，大图/大表传 viewer，命令面板传 command */
  zLayer?: keyof typeof Z_CLASS;
  /** 隐藏默认头部，由调用方自绘头部（仍保留读屏标题） */
  hideHeader?: boolean;
  /** 去掉默认内边距与外层滚动，由内容区自己分栏滚动 */
  noPadding?: boolean;
  backdropClassName?: string;
};

export function DialogContent({
  className,
  backdropClassName,
  title,
  description,
  closable = true,
  size = 'md',
  position = 'center',
  zLayer = 'modal',
  hideHeader = false,
  noPadding = false,
  children,
  ...props
}: DialogContentProps): React.ReactElement {
  const zClass = Z_CLASS[zLayer];
  return (
    <BaseDialog.Portal container={cvContainer}>
      <BaseDialog.Backdrop
        className={cn(
          'ui-dialog-backdrop fixed inset-0 bg-(--ui-scrim) transition-opacity duration-(--ui-dur-size) ease-ui',
          zClass,
          'data-starting-style:opacity-0 data-ending-style:opacity-0 data-ending-style:pointer-events-none motion-reduce:transition-none',
          backdropClassName,
        )}
      />
      <BaseDialog.Popup
        data-slot="dialog"
        data-pos={position}
        data-size={size}
        data-pad={noPadding ? 'none' : 'default'}
        aria-modal="true"
        className={cn('ui-dialog', zClass, 'data-ending-style:pointer-events-none', className)}
        {...props}
      >
        {hideHeader ? (
          <BaseDialog.Title className="sr-only">{title}</BaseDialog.Title>
        ) : (
          <div className={noPadding ? 'flex shrink-0 items-start gap-3 border-b border-line px-5 pt-5 pb-3' : 'flex items-start gap-3'}>
            <div className="min-w-0 flex-1">
              <BaseDialog.Title className="text-[16px] font-semibold leading-6 text-ink">{title}</BaseDialog.Title>
              {description ? <BaseDialog.Description className="mt-1 text-[14px] text-ink-2">{description}</BaseDialog.Description> : null}
            </div>
            {closable ? (
              <BaseDialog.Close
                render={
                  <IconButton label="关闭" size="sm" className="-mr-1 -mt-1">
                    <X />
                  </IconButton>
                }
              />
            ) : null}
          </div>
        )}
        {hideHeader ? (
          children
        ) : children ? (
          noPadding ? (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{children}</div>
          ) : (
            <div className="mt-4">{children}</div>
          )
        ) : null}
      </BaseDialog.Popup>
    </BaseDialog.Portal>
  );
}

export type DialogFullscreenProps = WithClassName<React.ComponentProps<typeof BaseDialog.Popup>> & {
  /** 读屏标题（屏幕外保留，不占灯箱网格或弹性轨道） */
  title: React.ReactNode;
  /** 层级：普通全屏弹层用 modal，看图灯箱用 viewer (70)，图片标注用 annotator (80) */
  zLayer?: 'modal' | 'viewer' | 'annotator';
  backdropClassName?: string;
};

/** 全屏无框对话框内容（看图灯箱、头像放大、图片标注、手机整屏选页用）：不注入卡片工具类，保留业务样式表的全屏定位与网格布局 */
export function DialogFullscreenContent({
  className,
  backdropClassName,
  title,
  zLayer = 'viewer',
  children,
  ...props
}: DialogFullscreenProps): React.ReactElement {
  const zClass = Z_CLASS[zLayer];
  return (
    <BaseDialog.Portal container={cvContainer}>
      <BaseDialog.Backdrop
        className={cn('ui-dialog-backdrop fixed inset-0 data-ending-style:pointer-events-none', zClass, backdropClassName)}
      />
      <BaseDialog.Popup
        data-slot="dialog-fullscreen"
        aria-modal="true"
        className={cn('data-ending-style:pointer-events-none', className)}
        {...props}
      >
        <BaseDialog.Title className="sr-only">{title}</BaseDialog.Title>
        {children}
      </BaseDialog.Popup>
    </BaseDialog.Portal>
  );
}

/** 底部按钮行：右对齐，主钮放最右；手机上竖排、主钮在上（coss 的手机规则） */
export function DialogFooter({ className, ...props }: React.ComponentProps<'div'>): React.ReactElement {
  return <div className={cn('mt-5 flex flex-row justify-end gap-2 pointer-coarse:flex-col-reverse pointer-coarse:[&>*]:w-full', className)} {...props} />;
}
