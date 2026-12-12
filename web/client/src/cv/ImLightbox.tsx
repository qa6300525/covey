/**
 * 聊天区原图灯箱（零改动复用 ZoomStage、lightbox.css 与 useBackgroundInert）：
 * - 切到某张图时按 variant='full' 取原图，原图未到前先展示已缓存的缩略图；
 * - 遇 410/404 自动触发一次映射清理与重拉回退；
 * - 支持复制图片到剪贴板、一键定位回原消息、缩放、旋转、下载与左右切换。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Crosshair,
  Download,
  ImageOff,
  RotateCw,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { useBackgroundInert } from './bgInert';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { portalRoot } from './useFloatingPop';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import { lightboxDownloadName } from './TurnImages';
import { IM_BLOB_PRIO, prefetchImBlob, useImImageBlob } from './imMediaBlob';
import './lightbox.css';

export interface ImLightboxItem {
  msgId: string;
  resourceKey: string;
  name: string;
  thumbId?: string;
  fullId?: string;
  fullError?: string;
  width?: number;
  height?: number;
}

export interface ImLightboxProps {
  items: readonly ImLightboxItem[];
  at: number;
  onAt: (nextIdx: number) => void;
  onClose: () => void;
  onLocateMessage?: (msgId: string) => void;
  onExpireImage?: (item: ImLightboxItem, badImageId: string, variant: 'thumb' | 'full') => Promise<boolean>;
  onRetryFull?: (item: ImLightboxItem) => void;
}

async function copyBlobUrlAsImage(url: string): Promise<boolean> {
  if (typeof navigator === 'undefined' || !navigator.clipboard || typeof navigator.clipboard.write !== 'function') {
    return false;
  }
  const ClipboardItemCtor = (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem;
  if (!ClipboardItemCtor) return false;
  try {
    const resp = await fetch(url);
    const rawBlob = await resp.blob();
    if (rawBlob.type === 'image/png') {
      await navigator.clipboard.write([new ClipboardItemCtor({ 'image/png': rawBlob })]);
      return true;
    }
    // 浏览器剪贴板写入普遍优先支持 image/png，非 PNG 经离屏画布转码
    const bitmap = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = reject;
      img.src = url;
    });
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, bitmap.naturalWidth || bitmap.width);
    canvas.height = Math.max(1, bitmap.naturalHeight || bitmap.height);
    const ctx = canvas.getContext('2d');
    if (!ctx) return false;
    ctx.drawImage(bitmap, 0, 0);
    const pngBlob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'));
    if (!pngBlob) return false;
    await navigator.clipboard.write([new ClipboardItemCtor({ 'image/png': pngBlob })]);
    return true;
  } catch {
    return false;
  }
}

const ImLightboxThumb: React.FC<{
  item: ImLightboxItem;
  active: boolean;
  onPick: () => void;
}> = React.memo(({ item, active, onPick }) => {
  const thumb = useImImageBlob(item.thumbId || item.fullId, 'thumb', 0, {
    priority: IM_BLOB_PRIO.LIST,
    intent: 'poll',
  });
  return (
    <button
      type="button"
      className={active ? 'on' : undefined}
      onClick={onPick}
      onMouseEnter={() => {
        // 悬停灯箱底栏缩略图时以低优带 wait 预取原图
        const targetId = item.fullId || item.thumbId;
        if (!active && targetId) prefetchImBlob(targetId, 'full', { mode: 'hover' });
      }}
      aria-label={item.name || '预览图'}
    >
      {thumb.url ? <img src={thumb.url} alt="" /> : <span className="lbx-thumb-skel" />}
    </button>
  );
});

export const ImLightbox: React.FC<ImLightboxProps> = ({
  items,
  at,
  onAt,
  onClose,
  onLocateMessage,
  onExpireImage,
  onRetryFull,
}) => {
  const paneActive: boolean = usePaneActive();
  useBackgroundInert(paneActive);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  useEffect(() => {
    if (!paneActive) onCloseRef.current();
  }, [paneActive]);
  const safeAt = Math.max(0, Math.min(items.length - 1, at));
  const cur: ImLightboxItem | undefined = items[safeAt];
  const zoomRef = useRef<ZoomHandle | null>(null);
  const [rot, setRot] = useState(0);
  const [scale, setScale] = useState(1);
  const [copyState, setCopyState] = useState<'idle' | 'ok' | 'err'>('idle');
  const [reloadNonce, setReloadNonce] = useState(0);
  const expiredFiredRef = useRef<Set<string>>(new Set());

  const fullBlob = useImImageBlob(cur?.fullId, 'full', reloadNonce, {
    priority: IM_BLOB_PRIO.LIGHTBOX,
    intent: 'user',
  });
  const thumbBlob = useImImageBlob(cur?.thumbId, 'thumb', reloadNonce, {
    priority: IM_BLOB_PRIO.LIGHTBOX,
    intent: 'user',
  });

  // 灯箱空闲低优预取相邻两张原图（带 X-Covey-Intent: prefetch 且不带长 wait，绝不抢占原图等待通道）
  useEffect(() => {
    if (!paneActive || items.length <= 1) return undefined;
    const neighbors = [items[safeAt + 1], items[safeAt - 1]].filter((x): x is ImLightboxItem => Boolean(x));
    if (!neighbors.length) return undefined;
    const run = (): void => {
      for (const n of neighbors) {
        const targetId = n.fullId || n.thumbId;
        if (targetId) prefetchImBlob(targetId, 'full', { mode: 'idle' });
      }
    };
    const w = window as unknown as {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof w.requestIdleCallback === 'function') {
      const id = w.requestIdleCallback(run, { timeout: 900 });
      return () => w.cancelIdleCallback?.(id);
    }
    const t = window.setTimeout(run, 300);
    return () => window.clearTimeout(t);
  }, [items, paneActive, safeAt]);
  const fullInputKey = `${cur?.fullId ?? ''}:${reloadNonce}`;
  const thumbInputKey = `${cur?.thumbId ?? ''}:${reloadNonce}`;
  const prevFullInputKeyRef = useRef<string>(fullInputKey);
  const prevThumbInputKeyRef = useRef<string>(thumbInputKey);
  const fullInputChanged: boolean = prevFullInputKeyRef.current !== fullInputKey;
  const thumbInputChanged: boolean = prevThumbInputKeyRef.current !== thumbInputKey;
  const effectiveFullStatus = fullInputChanged ? (cur?.fullId ? 'loading' : 'idle') : fullBlob.status;
  const effectiveThumbStatus = thumbInputChanged ? (cur?.thumbId ? 'loading' : 'idle') : thumbBlob.status;
  const effectiveFullUrl = fullInputChanged ? null : fullBlob.url;
  const effectiveThumbUrl = thumbInputChanged ? null : thumbBlob.url;
  useEffect(() => {
    prevFullInputKeyRef.current = fullInputKey;
    prevThumbInputKeyRef.current = thumbInputKey;
  }, [fullInputKey, thumbInputKey]);

  const activeUrl = effectiveFullUrl || effectiveThumbUrl;
  const activeVariant: 'full' | 'thumb' = effectiveFullUrl && !fullBlob.fallbackThumb ? 'full' : 'thumb';
  const isWaitingFull = Boolean(
    (!cur?.fullId && !cur?.fullError)
    || (effectiveFullStatus === 'loading' && !effectiveFullUrl)
    || (!fullInputChanged && fullBlob.fallbackThumb),
  );

  // 410/404 自动回退重拉一次（切换图片编号或 reloadNonce 首帧不误吃旧 ID 的 expired 状态）
  useEffect(() => {
    if (!cur || !onExpireImage) return;
    if (cur.fullId && effectiveFullStatus === 'expired') {
      const k = `full:${cur.msgId}:${cur.resourceKey}:${cur.fullId}`;
      if (!expiredFiredRef.current.has(k)) {
        expiredFiredRef.current.add(k);
        void onExpireImage(cur, cur.fullId, 'full').then((ok) => {
          if (ok) setReloadNonce((n) => n + 1);
        });
      }
    } else if (!cur.fullId && cur.thumbId && effectiveThumbStatus === 'expired') {
      const k = `thumb:${cur.msgId}:${cur.resourceKey}:${cur.thumbId}`;
      if (!expiredFiredRef.current.has(k)) {
        expiredFiredRef.current.add(k);
        void onExpireImage(cur, cur.thumbId, 'thumb').then((ok) => {
          if (ok) setReloadNonce((n) => n + 1);
        });
      }
    }
  }, [cur, effectiveFullStatus, effectiveThumbStatus, onExpireImage]);

  useEffect(() => {
    setRot(0);
    setScale(1);
    setCopyState('idle');
  }, [safeAt]);

  const step = useCallback(
    (d: -1 | 1) => {
      if (items.length <= 1) return;
      onAt((safeAt + d + items.length) % items.length);
    },
    [items.length, onAt, safeAt],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        step(-1);
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        step(1);
      } else if (e.key === '+' || e.key === '=') {
        zoomRef.current?.zoomBy(1.25);
      } else if (e.key === '-') {
        zoomRef.current?.zoomBy(0.8);
      } else if (e.key === '0') {
        zoomRef.current?.reset();
      } else if (e.key === 'r' || e.key === 'R') {
        setRot((v) => (v + 90) % 360);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, step]);

  const handleCopyImage = useCallback(async () => {
    if (!activeUrl) return;
    const ok = await copyBlobUrlAsImage(activeUrl);
    setCopyState(ok ? 'ok' : 'err');
    window.setTimeout(() => setCopyState('idle'), 2000);
  }, [activeUrl]);

  const handleDownload = useCallback(() => {
    if (!activeUrl || !cur) return;
    const a = document.createElement('a');
    a.href = activeUrl;
    a.download = lightboxDownloadName({
      id: cur.fullId || cur.thumbId || 'image',
      note: cur.name || 'image.png',
    });
    document.body.appendChild(a);
    a.click();
    a.remove();
  }, [activeUrl, cur]);

  const handleLocate = useCallback(() => {
    if (!cur?.msgId || !onLocateMessage) return;
    onClose();
    onLocateMessage(cur.msgId);
  }, [cur, onClose, onLocateMessage]);

  if (!cur) return null;

  const isFailed =
    !activeUrl
    && (Boolean(cur.fullError)
      || (cur.fullId && (effectiveFullStatus === 'error' || effectiveFullStatus === 'expired'))
      || (!cur.fullId && cur.thumbId && (effectiveThumbStatus === 'error' || effectiveThumbStatus === 'expired')));

  const node = (
    <div
      className={`lbx${items.length > 1 ? ' has-strip' : ''}`}
      role="dialog"
      aria-modal="true"
      aria-label="原图预览"
      data-testid="im-lightbox"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="lbx-top" onClick={(e) => e.stopPropagation()}>
        <span className="lbx-n">{items.length > 1 ? `${safeAt + 1} / ${items.length}` : ''}</span>
        <span className="lbx-note">
          {cur.name || '图片'}
          {activeVariant === 'thumb' && isWaitingFull ? ' · 正在取原图…' : ''}
        </span>
        <button
          type="button"
          className="lbx-btn"
          aria-label="复制图片"
          title={copyState === 'ok' ? '已复制到剪贴板' : copyState === 'err' ? '当前浏览器不允许直接复制图片' : '复制图片'}
          data-testid="im-lightbox-copy"
          disabled={!activeUrl}
          onClick={() => void handleCopyImage()}
        >
          {copyState === 'ok' ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        </button>
        {onLocateMessage && cur.msgId ? (
          <button
            type="button"
            className="lbx-btn"
            aria-label="定位原消息"
            title="定位原消息"
            data-testid="im-lightbox-locate"
            onClick={handleLocate}
          >
            <Crosshair aria-hidden="true" />
          </button>
        ) : null}
        <button
          type="button"
          className="lbx-btn"
          aria-label="下载图片"
          title="下载图片"
          disabled={!activeUrl}
          onClick={handleDownload}
        >
          <Download aria-hidden="true" />
        </button>
        <button type="button" className="lbx-btn" aria-label="关闭预览" title="关闭 (Esc)" onClick={onClose}>
          <X aria-hidden="true" />
        </button>
      </div>

      {activeUrl ? (
        <ZoomStage
          ref={zoomRef}
          src={activeUrl}
          alt={cur.name || '聊天图片'}
          resetKey={`${cur.msgId}:${cur.resourceKey}:${safeAt}`}
          rotation={rot}
          onBackdrop={onClose}
          onSwipe={items.length > 1 ? step : undefined}
          onScaleChange={setScale}
        />
      ) : (
        <div className="lbx-stage" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
          {isFailed ? (
            <div className="lbx-gone" data-testid="im-lightbox-error">
              <ImageOff aria-hidden="true" />
              <span>{cur.fullError || '原图未取到'}</span>
              <button
                type="button"
                className="lbx-again"
                onClick={() => {
                  if ((!cur.fullId || cur.fullError) && onRetryFull) onRetryFull(cur);
                  setReloadNonce((n) => n + 1);
                }}
              >
                重新加载
              </button>
            </div>
          ) : (
            <div className="lbx-gone">
              <span>正在加载原图…</span>
            </div>
          )}
        </div>
      )}

      {items.length > 1 ? (
        <>
          <button type="button" className="lbx-nav l" aria-label="上一张" onClick={() => step(-1)}>
            <ChevronLeft aria-hidden="true" />
          </button>
          <button type="button" className="lbx-nav r" aria-label="下一张" onClick={() => step(1)}>
            <ChevronRight aria-hidden="true" />
          </button>
        </>
      ) : null}

      <div className="lbx-foot" onClick={(e) => e.stopPropagation()}>
        <div className="lbx-tools">
          <button
            type="button"
            className="lbx-btn"
            aria-label="缩小"
            title="缩小 (-)"
            onClick={() => zoomRef.current?.zoomBy(0.8)}
          >
            <ZoomOut aria-hidden="true" />
          </button>
          <button
            type="button"
            className="lbx-btn lbx-btn-txt"
            aria-label="重置缩放"
            title="重置缩放 (0)"
            onClick={() => zoomRef.current?.reset()}
          >
            {Math.round(scale * 100)}%
          </button>
          <button
            type="button"
            className="lbx-btn"
            aria-label="放大"
            title="放大 (+)"
            onClick={() => zoomRef.current?.zoomBy(1.25)}
          >
            <ZoomIn aria-hidden="true" />
          </button>
          <button
            type="button"
            className="lbx-btn"
            aria-label="旋转"
            title="顺时针旋转 90° (R)"
            onClick={() => setRot((v) => (v + 90) % 360)}
          >
            <RotateCw aria-hidden="true" />
          </button>
        </div>

        {items.length > 1 ? (
          <div className="lbx-strip">
            {items.map((item, idx) => (
              <ImLightboxThumb
                key={`${item.msgId}:${item.resourceKey}:${idx}`}
                item={item}
                active={idx === safeAt}
                onPick={() => onAt(idx)}
              />
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );

  if (!paneActive) return null;
  const root = portalRoot();
  return root ? createPortal(node, root) : node;
};
