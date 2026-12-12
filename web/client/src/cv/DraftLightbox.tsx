/** 输入框草稿里的附件图点开看大图（基于 Base UI Dialog 全屏灯箱）。 */
import React, { useEffect, useRef, useState } from 'react';
import { ExternalLink, X, ZoomIn, ZoomOut } from 'lucide-react';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { blobOf, type Attachment } from './attachments';
import { isDialogCoveredByHigherModal } from './avatarPicker';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import './lightbox.css';

/** 草稿附件里的图点开看大图：有原文件就看原图，刷新过页面只剩小图；Esc、点空白处关，左右键（手机左右滑）换一张；能捏合、双击放大（ZoomStage） */
export const DraftLightbox: React.FC<{ items: Attachment[]; at: number; onAt: (i: number) => void; onClose: () => void }> = ({ items, at, onAt, onClose }) => {
  const a: Attachment = items[at];
  const n: number = items.length;
  const dialogRef = useRef<HTMLDivElement>(null);
  const [url, setUrl] = useState<string>('');
  const zoom = useRef<ZoomHandle>(null);
  const [big, setBig] = useState<boolean>(false);
  useEffect(() => setBig(false), [at]);
  useEffect(() => {
    const f: File | undefined = blobOf(a.key);
    if (!f) {
      setUrl(a.thumb ?? '');
      return undefined;
    }
    const u: string = URL.createObjectURL(f);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [a.key, a.thumb]);
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if (e.defaultPrevented || isDialogCoveredByHigherModal(dialogRef.current)) return;
      if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (e.key === 'ArrowLeft' && n > 1) {
        e.preventDefault();
        e.stopPropagation();
        onAt((at - 1 + n) % n);
      } else if (e.key === 'ArrowRight' && n > 1) {
        e.preventDefault();
        e.stopPropagation();
        onAt((at + 1) % n);
      } else if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoom.current?.zoomBy(1.5);
      } else if (e.key === '-' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoom.current?.zoomBy(1 / 1.5);
      } else if (e.key === '0' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoom.current?.reset();
      }
    };
    window.addEventListener('keydown', key, true);
    return () => window.removeEventListener('keydown', key, true);
  }, [at, n, onAt, onClose]);
  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog
        open
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key' && isDialogCoveredByHigherModal(dialogRef.current)) {
            details.cancel();
            return;
          }
          onClose();
        }}
      >
        <DialogFullscreenContent
          ref={dialogRef}
          initialFocus={dialogRef}
          title="看大图"
          zLayer="viewer"
          className="lbx"
          aria-label="看大图"
          data-testid="draft-lightbox"
          onClick={() => { if (!big) onClose(); }}
        >
          <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
            <span className="lbx-n">{n > 1 ? `${at + 1} / ${n}` : ''}</span>
            <span className="lbx-note">{a.name}{blobOf(a.key) ? '' : '（刷新过页面，只剩小图）'}</span>
            {url ? (
              <button type="button" className="lbx-btn" onClick={() => zoom.current?.toggle()} title={big ? '回原样（双击图片也行）' : '放大（双指捏合、双击图片也行）'} aria-label={big ? '回原样' : '放大'}>
                {big ? <ZoomOut /> : <ZoomIn />}
              </button>
            ) : null}
            {url && blobOf(a.key) ? (
              <a className="lbx-btn" href={url} target="_blank" rel="noreferrer" title="新标签页打开" aria-label="新标签页打开"><ExternalLink /></a>
            ) : null}
            <button type="button" className="lbx-btn" onClick={onClose} title="关闭（Esc）" aria-label="关闭"><X /></button>
          </div>
          {url ? (
            <ZoomStage ref={zoom} src={url} alt={a.name} resetKey={`${a.key}-${at}`} onBackdrop={onClose} onSwipe={n > 1 ? (d: -1 | 1) => onAt((at + d + n) % n) : undefined} onZoomed={setBig} />
          ) : (
            <div className="lbx-stage"><span className="lbx-gone">没有预览</span></div>
          )}
        </DialogFullscreenContent>
      </Dialog>
    </>
  );
};
