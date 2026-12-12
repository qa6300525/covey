/**
 * 粘贴或上传图片后的发送前标注弹层：
 * - 默认选中整图并处于画框模式，切到裁切可按 8 方向句柄调节与拖动选区
 * - 支持裁切、画框、箭头、涂鸦、像素马赛克打码与文字标注
 * - 支持 Ctrl/⌘+Z 撤销、重置、Esc 取消、Enter 保存标注并替换附件
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowUpRight, Check, Crop, Grid3x3, Pencil, RotateCcw, Square, Type, Undo2, X } from 'lucide-react';
import { UPLOAD_MAX_BYTES } from '@shared/api.interface';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import {
  ANNOTATE_COLORS,
  ANNOTATE_SIZES,
  annotatedFileName,
  clampRect,
  drawAnnotation,
  fitCanvasBox,
  hitHandle,
  isFullCrop,
  moveRect,
  normalizeRect,
  pointInRect,
  resizeRect,
  type AnnotateTool,
  type Annotation,
  type Point,
  type Rect,
  type ResizeHandle,
} from './imageAnnotator';
import './imageAnnotator.css';

export interface ImageAnnotatorProps {
  imageUrl: string;
  filename?: string;
  onConfirm: (file: File) => void;
  onCancel: () => void;
}

interface TextDraft {
  id: string;
  at: Point;
  value: string;
}

const HANDLE_CURSORS: Record<ResizeHandle, string> = {
  nw: 'nwse-resize',
  se: 'nwse-resize',
  ne: 'nesw-resize',
  sw: 'nesw-resize',
  n: 'ns-resize',
  s: 'ns-resize',
  e: 'ew-resize',
  w: 'ew-resize',
};

const INTERACTIVE_TAGS = new Set(['BUTTON', 'INPUT', 'TEXTAREA', 'SELECT', 'A']);

function exportCanvasBlob(canvas: HTMLCanvasElement, mime: 'image/png' | 'image/jpeg', quality?: number): Promise<Blob | null> {
  return new Promise((resolve) => {
    try {
      canvas.toBlob((b) => resolve(b), mime, quality);
    } catch {
      resolve(null);
    }
  });
}

export const ImageAnnotator: React.FC<ImageAnnotatorProps> = ({
  imageUrl,
  filename,
  onConfirm,
  onCancel,
}) => {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const [stageEl, setStageEl] = useState<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const textInputRef = useRef<HTMLInputElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const pixelsRef = useRef<ImageData | null>(null);
  const textDraftRef = useRef<TextDraft | null>(null);
  const composingRef = useRef<boolean>(false);

  const [imgSize, setImgSize] = useState<{ w: number; h: number } | null>(null);
  const [stageSize, setStageSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [loadError, setLoadError] = useState<string>('');
  const [exportError, setExportError] = useState<string>('');
  const [crop, setCrop] = useState<Rect | null>(null);
  const [tool, setTool] = useState<AnnotateTool>('rect');
  const [color, setColor] = useState<string>(ANNOTATE_COLORS[0]);
  const [size, setSize] = useState<number>(ANNOTATE_SIZES[1]);
  const [annotations, setAnnotations] = useState<Annotation[]>([]);
  const [draftAnn, setDraftAnn] = useState<Annotation | null>(null);
  const [textDraft, setTextDraft] = useState<TextDraft | null>(null);
  const [cursor, setCursor] = useState<string>('crosshair');
  const [exporting, setExporting] = useState<boolean>(false);

  const dragRef = useRef<{
    mode: 'new-crop' | 'move-crop' | 'resize-crop' | 'draw';
    start: Point;
    startRect?: Rect;
    handle?: ResizeHandle;
    annId?: string;
  } | null>(null);

  const updateTextDraft = useCallback((next: TextDraft | null): void => {
    textDraftRef.current = next;
    setTextDraft(next);
  }, []);

  const restoreDialogFocus = useCallback((): void => {
    requestAnimationFrame(() => {
      dialogRef.current?.focus({ preventScroll: true });
    });
  }, []);

  // 实时跟踪画布舞台尺寸，确保竖图或窄屏工具栏折行时不裁切、不偏移
  useEffect(() => {
    if (!stageEl) return undefined;
    const measure = (): void => {
      const w = stageEl.clientWidth;
      const h = stageEl.clientHeight;
      setStageSize((cur) => (cur.w === w && cur.h === h ? cur : { w, h }));
    };
    measure();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    ro?.observe(stageEl);
    window.addEventListener('resize', measure);
    return () => {
      ro?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [stageEl]);

  // 加载底图并缓存原始像素（马赛克采样用），默认整图 + 画框模式
  useEffect(() => {
    let alive = true;
    setLoadError('');
    setExportError('');
    setImgSize(null);
    setCrop(null);
    setAnnotations([]);
    setDraftAnn(null);
    updateTextDraft(null);
    setTool('rect');
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (!alive) return;
      imgRef.current = img;
      const w = img.naturalWidth || img.width;
      const h = img.naturalHeight || img.height;
      setImgSize({ w, h });
      const off = document.createElement('canvas');
      off.width = w;
      off.height = h;
      const octx = off.getContext('2d');
      if (octx) {
        octx.drawImage(img, 0, 0, w, h);
        try {
          pixelsRef.current = octx.getImageData(0, 0, w, h);
        } catch {
          pixelsRef.current = null;
        }
      }
      setCrop({ x: 0, y: 0, w, h });
    };
    img.onerror = () => {
      if (!alive) return;
      imgRef.current = null;
      pixelsRef.current = null;
      setLoadError('无法加载这张图片，请取消后重新粘贴或上传');
    };
    img.src = imageUrl;
    return () => {
      alive = false;
    };
  }, [imageUrl, updateTextDraft]);

  const cropped = Boolean(crop && imgSize && !isFullCrop(crop, imgSize.w, imgSize.h));
  const fitted = imgSize ? fitCanvasBox(imgSize.w, imgSize.h, stageSize.w, stageSize.h) : null;

  // 绘制画布：底图 + 所有标注 + 仅在裁切模式或已裁切子区域时叠加选区暗幕与边框
  useEffect(() => {
    const canvas = canvasRef.current;
    const img = imgRef.current;
    if (!canvas || !img || !imgSize) return;
    canvas.width = imgSize.w;
    canvas.height = imgSize.h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.clearRect(0, 0, imgSize.w, imgSize.h);
    ctx.drawImage(img, 0, 0, imgSize.w, imgSize.h);

    const allAnns = draftAnn ? [...annotations, draftAnn] : annotations;
    for (const ann of allAnns) {
      drawAnnotation(ctx, ann, pixelsRef.current);
    }

    if (crop && (tool === 'crop' || cropped)) {
      ctx.save();
      if (cropped) {
        ctx.fillStyle = 'rgba(0, 0, 0, 0.52)';
        ctx.beginPath();
        ctx.rect(0, 0, imgSize.w, imgSize.h);
        ctx.rect(crop.x, crop.y, crop.w, crop.h);
        ctx.fill('evenodd');
      }

      const displayW = fitted?.w || canvas.clientWidth || imgSize.w;
      const scale = Math.max(1, imgSize.w / displayW);
      ctx.strokeStyle = '#60a5fa';
      ctx.lineWidth = Math.max(1.5, 2 * scale);
      ctx.strokeRect(crop.x, crop.y, crop.w, crop.h);

      if (tool === 'crop') {
        const hr = Math.max(4, 5 * scale);
        const clampX = (v: number): number => Math.max(hr, Math.min(imgSize.w - hr, v));
        const clampY = (v: number): number => Math.max(hr, Math.min(imgSize.h - hr, v));
        const handles: [number, number][] = [
          [clampX(crop.x), clampY(crop.y)],
          [clampX(crop.x + crop.w / 2), clampY(crop.y)],
          [clampX(crop.x + crop.w), clampY(crop.y)],
          [clampX(crop.x + crop.w), clampY(crop.y + crop.h / 2)],
          [clampX(crop.x + crop.w), clampY(crop.y + crop.h)],
          [clampX(crop.x + crop.w / 2), clampY(crop.y + crop.h)],
          [clampX(crop.x), clampY(crop.y + crop.h)],
          [clampX(crop.x), clampY(crop.y + crop.h / 2)],
        ];
        ctx.fillStyle = '#ffffff';
        ctx.strokeStyle = '#2563eb';
        ctx.lineWidth = Math.max(1, 1.5 * scale);
        for (const [hx, hy] of handles) {
          ctx.fillRect(hx - hr, hy - hr, hr * 2, hr * 2);
          ctx.strokeRect(hx - hr, hy - hr, hr * 2, hr * 2);
        }
      }
      ctx.restore();
    }
  }, [imgSize, fitted, crop, cropped, tool, annotations, draftAnn]);

  const toImagePoint = (e: React.PointerEvent<HTMLCanvasElement>): Point => {
    const canvas = canvasRef.current;
    if (!canvas || !imgSize) return { x: 0, y: 0 };
    const box = canvas.getBoundingClientRect();
    const scaleX = imgSize.w / Math.max(1, box.width);
    const scaleY = imgSize.h / Math.max(1, box.height);
    return {
      x: Math.max(0, Math.min(imgSize.w, (e.clientX - box.left) * scaleX)),
      y: Math.max(0, Math.min(imgSize.h, (e.clientY - box.top) * scaleY)),
    };
  };

  // 通过 draftId 幂等提交文字草稿，防止 pointerdown 与 blur 竞争导致重复提交或误清新建输入框
  const commitTextDraft = useCallback((expectedId?: string): void => {
    const cur = textDraftRef.current;
    if (!cur) return;
    if (expectedId && cur.id !== expectedId) return;
    textDraftRef.current = null;
    setTextDraft(null);
    const clean = cur.value.trim();
    if (clean) {
      setAnnotations((prev) => [
        ...prev,
        { id: `t-${Date.now()}-${Math.random().toString(36).slice(2, 5)}`, tool: 'text', at: cur.at, text: clean, color, size },
      ]);
    }
  }, [color, size]);

  const handleConfirm = useCallback(async (): Promise<void> => {
    if (exporting || !imgRef.current || !imgSize) return;
    setExporting(true);
    setExportError('');
    try {
      const activeCrop = crop ? clampRect(crop, imgSize.w, imgSize.h) : { x: 0, y: 0, w: imgSize.w, h: imgSize.h };
      const curText = textDraftRef.current;
      const finalAnns = curText && curText.value.trim()
        ? [...annotations, { id: `t-${Date.now()}`, tool: 'text' as const, at: curText.at, text: curText.value.trim(), color, size }]
        : annotations;
      const out = document.createElement('canvas');
      out.width = activeCrop.w;
      out.height = activeCrop.h;
      const ctx = out.getContext('2d');
      if (!ctx) {
        setExportError('浏览器画布初始化失败，原图已保留，请重试或缩小裁切区域');
        return;
      }
      ctx.drawImage(
        imgRef.current,
        activeCrop.x,
        activeCrop.y,
        activeCrop.w,
        activeCrop.h,
        0,
        0,
        activeCrop.w,
        activeCrop.h,
      );
      for (const ann of finalAnns) {
        drawAnnotation(ctx, ann, pixelsRef.current, activeCrop.x, activeCrop.y);
      }
      let blob = await exportCanvasBlob(out, 'image/png');
      let ext: 'png' | 'jpg' = 'png';
      let mime: 'image/png' | 'image/jpeg' = 'image/png';
      // 手机拍照高分辨率大图转 PNG 容易超过 20 MB，自动回退 JPEG 压缩避免丢图
      if (blob && blob.size > UPLOAD_MAX_BYTES) {
        for (const q of [0.9, 0.78]) {
          const jpg = await exportCanvasBlob(out, 'image/jpeg', q);
          if (jpg && jpg.size <= UPLOAD_MAX_BYTES) {
            blob = jpg;
            ext = 'jpg';
            mime = 'image/jpeg';
            break;
          }
        }
      }
      if (!blob) {
        setExportError('导出标注图片失败（图片分辨率可能超出浏览器限制），原图已保留，可裁切后再试');
        return;
      }
      if (blob.size > UPLOAD_MAX_BYTES) {
        setExportError(`导出图片仍超过 ${UPLOAD_MAX_BYTES / 1024 / 1024} MB 上限，原图已保留，请先裁切缩小后再保存`);
        return;
      }
      const name = annotatedFileName(filename, ext);
      onConfirm(new File([blob], name, { type: mime }));
    } catch {
      setExportError('导出标注图片时发生异常，原图已保留，请重试或取消');
    } finally {
      setExporting(false);
    }
  }, [exporting, imgSize, crop, annotations, color, size, filename, onConfirm]);

  // 捕获阶段处理键盘事件，防止 Esc 穿透到底层放大输入框，且仅在非交互元素聚焦时响应用 Enter 保存
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229 || composingRef.current) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        if (textDraftRef.current) {
          updateTextDraft(null);
          restoreDialogFocus();
          return;
        }
        onCancel();
      } else if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'z') {
        if (textDraftRef.current) return;
        e.preventDefault();
        e.stopPropagation();
        setAnnotations((prev) => prev.slice(0, -1));
      } else if (e.key === 'Enter' && !textDraftRef.current) {
        const activeTag = document.activeElement?.tagName ?? '';
        if (INTERACTIVE_TAGS.has(activeTag)) return;
        e.preventDefault();
        e.stopPropagation();
        void handleConfirm();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [onCancel, handleConfirm, updateTextDraft, restoreDialogFocus]);

  useEffect(() => {
    if (textDraft) textInputRef.current?.focus();
  }, [textDraft?.id]);

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    if (!imgSize) return;
    setExportError('');
    if (textDraftRef.current) commitTextDraft(textDraftRef.current.id);
    const pt = toImagePoint(e);

    if (tool === 'text') {
      e.preventDefault();
      updateTextDraft({ id: `td-${Date.now()}-${Math.random().toString(36).slice(2, 5)}`, at: pt, value: '' });
      return;
    }

    e.currentTarget.setPointerCapture(e.pointerId);

    const canvas = canvasRef.current;
    const scale = canvas && canvas.clientWidth ? imgSize.w / canvas.clientWidth : 1;
    const tol = Math.max(10, 12 * scale);

    if (tool === 'crop') {
      if (crop) {
        const h = hitHandle(crop, pt.x, pt.y, tol);
        if (h) {
          dragRef.current = { mode: 'resize-crop', start: pt, startRect: crop, handle: h };
          return;
        }
        if (pointInRect(crop, pt.x, pt.y) && cropped) {
          dragRef.current = { mode: 'move-crop', start: pt, startRect: crop };
          return;
        }
      }
      dragRef.current = { mode: 'new-crop', start: pt };
      setCrop({ x: Math.round(pt.x), y: Math.round(pt.y), w: 1, h: 1 });
      return;
    }

    const id = `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    dragRef.current = { mode: 'draw', start: pt, annId: id };
    if (tool === 'rect') {
      setDraftAnn({ id, tool: 'rect', rect: { x: pt.x, y: pt.y, w: 0, h: 0 }, color, size });
    } else if (tool === 'arrow') {
      setDraftAnn({ id, tool: 'arrow', from: pt, to: pt, color, size });
    } else if (tool === 'pen') {
      setDraftAnn({ id, tool: 'pen', points: [pt], color, size });
    } else if (tool === 'mosaic') {
      setDraftAnn({ id, tool: 'mosaic', rect: { x: pt.x, y: pt.y, w: 0, h: 0 }, block: Math.max(10, Math.round(12 * scale)) });
    }
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    if (!imgSize) return;
    const pt = toImagePoint(e);
    const d = dragRef.current;
    if (!d) {
      if (tool === 'crop' && crop) {
        const canvas = canvasRef.current;
        const scale = canvas && canvas.clientWidth ? imgSize.w / canvas.clientWidth : 1;
        const h = hitHandle(crop, pt.x, pt.y, Math.max(10, 12 * scale));
        if (h) setCursor(HANDLE_CURSORS[h]);
        else if (pointInRect(crop, pt.x, pt.y) && cropped) setCursor('move');
        else setCursor('crosshair');
      } else {
        setCursor(tool === 'text' ? 'text' : 'crosshair');
      }
      return;
    }

    const dx = pt.x - d.start.x;
    const dy = pt.y - d.start.y;
    if (d.mode === 'new-crop') {
      setCrop(clampRect(normalizeRect(d.start.x, d.start.y, pt.x, pt.y), imgSize.w, imgSize.h, 8));
    } else if (d.mode === 'move-crop' && d.startRect) {
      setCrop(moveRect(d.startRect, dx, dy, imgSize.w, imgSize.h));
    } else if (d.mode === 'resize-crop' && d.startRect && d.handle) {
      setCrop(resizeRect(d.startRect, d.handle, dx, dy, imgSize.w, imgSize.h));
    } else if (d.mode === 'draw' && draftAnn) {
      if (draftAnn.tool === 'rect') {
        setDraftAnn({ ...draftAnn, rect: normalizeRect(d.start.x, d.start.y, pt.x, pt.y) });
      } else if (draftAnn.tool === 'mosaic') {
        setDraftAnn({ ...draftAnn, rect: normalizeRect(d.start.x, d.start.y, pt.x, pt.y) });
      } else if (draftAnn.tool === 'arrow') {
        setDraftAnn({ ...draftAnn, to: pt });
      } else if (draftAnn.tool === 'pen') {
        setDraftAnn({ ...draftAnn, points: [...draftAnn.points, pt] });
      }
    }
  };

  const onPointerUp = (): void => {
    const d = dragRef.current;
    dragRef.current = null;
    if (d?.mode === 'new-crop' && imgSize && crop && (crop.w < 8 || crop.h < 8)) {
      setCrop({ x: 0, y: 0, w: imgSize.w, h: imgSize.h });
      return;
    }
    if (d?.mode === 'draw' && draftAnn) {
      const keep =
        draftAnn.tool === 'pen'
          ? draftAnn.points.length >= 2
          : draftAnn.tool === 'arrow'
            ? Math.hypot(draftAnn.to.x - draftAnn.from.x, draftAnn.to.y - draftAnn.from.y) >= 6
            : draftAnn.tool === 'rect' || draftAnn.tool === 'mosaic'
              ? draftAnn.rect.w >= 4 && draftAnn.rect.h >= 4
              : true;
      if (keep) setAnnotations((prev) => [...prev, draftAnn]);
      setDraftAnn(null);
    }
  };

  const onPointerCancel = (): void => {
    const d = dragRef.current;
    dragRef.current = null;
    setDraftAnn(null);
    if (d?.mode === 'new-crop' && imgSize && crop && (crop.w < 8 || crop.h < 8)) {
      setCrop({ x: 0, y: 0, w: imgSize.w, h: imgSize.h });
    }
  };

  // 计算文字输入框的相对百分比位置，贴近右/下边缘时反向锚定避免被容器裁切
  const textPosStyle: React.CSSProperties | undefined = (() => {
    if (!textDraft || !imgSize) return undefined;
    const pctX = (textDraft.at.x / imgSize.w) * 100;
    const pctY = (textDraft.at.y / imgSize.h) * 100;
    const tx = pctX > 70 ? '-100%' : '0%';
    const ty = pctY > 82 ? '-100%' : '0%';
    return {
      left: `${pctX}%`,
      top: `${pctY}%`,
      transform: `translate(${tx}, ${ty})`,
      color,
    };
  })();

  const tools: { id: AnnotateTool; label: string; title: string; icon: React.ReactNode }[] = [
    { id: 'crop', label: '裁切', title: '裁切图片区域', icon: <Crop /> },
    { id: 'rect', label: '画框', title: '矩形框', icon: <Square /> },
    { id: 'arrow', label: '箭头', title: '箭头', icon: <ArrowUpRight /> },
    { id: 'pen', label: '涂鸦', title: '自由画笔', icon: <Pencil /> },
    { id: 'mosaic', label: '马赛克', title: '马赛克打码', icon: <Grid3x3 /> },
    { id: 'text', label: '文字', title: '添加文字标注', icon: <Type /> },
  ];

  const showStyleRow = tool === 'rect' || tool === 'arrow' || tool === 'pen' || tool === 'text';

  return (
    <>
      <RouteCloseGuard open onClose={onCancel} />
      <Dialog
        open
        disablePointerDismissal
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key' && (textDraftRef.current || composingRef.current)) {
            details.cancel();
            if (textDraftRef.current && !composingRef.current) {
              updateTextDraft(null);
              restoreDialogFocus();
            }
            return;
          }
          onCancel();
        }}
      >
        <DialogFullscreenContent
          ref={dialogRef}
          initialFocus={dialogRef}
          title="图片标注"
          zLayer="annotator"
          className="ia-mask"
          aria-label="图片标注"
          data-testid="image-annotator"
        >
          <div className="ia-stage" ref={setStageEl}>
        {loadError ? (
          <div className="ia-err" role="alert">{loadError}</div>
        ) : (
          <div
            className="ia-canvas-wrap"
            style={fitted ? { width: fitted.w, height: fitted.h } : undefined}
          >
            <canvas
              ref={canvasRef}
              className="ia-canvas"
              style={{ cursor }}
              onMouseDown={(e) => {
                if (tool === 'text') e.preventDefault();
              }}
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={onPointerUp}
              onPointerCancel={onPointerCancel}
            />
            {crop && imgSize ? (
              <div className="ia-dims">
                {crop.w} × {crop.h}
              </div>
            ) : null}
            {textDraft && textPosStyle ? (
              <input
                key={textDraft.id}
                ref={textInputRef}
                type="text"
                className="ia-text-in"
                style={textPosStyle}
                autoFocus
                value={textDraft.value}
                placeholder="输入文字，回车确认"
                onCompositionStart={() => { composingRef.current = true; }}
                onCompositionEnd={() => { composingRef.current = false; }}
                onChange={(e) => updateTextDraft({ ...textDraft, value: e.target.value })}
                onKeyDown={(e) => {
                  const native = e.nativeEvent as KeyboardEvent;
                  if (native.isComposing || native.keyCode === 229 || composingRef.current) return;
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    e.stopPropagation();
                    commitTextDraft(textDraft.id);
                    restoreDialogFocus();
                  } else if (e.key === 'Escape') {
                    e.preventDefault();
                    e.stopPropagation();
                    updateTextDraft(null);
                    restoreDialogFocus();
                  }
                }}
                onBlur={() => commitTextDraft(textDraft.id)}
              />
            ) : null}
          </div>
        )}
      </div>

      <div className="ia-dock">
        {exportError ? (
          <div className="ia-err ia-err-inline" role="alert">{exportError}</div>
        ) : null}

        {showStyleRow ? (
          <div className="ia-subbar">
            <div className="ia-colors">
              {ANNOTATE_COLORS.map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`ia-swatch${color === c ? ' on' : ''}`}
                  aria-label={`颜色 ${c}`}
                  aria-pressed={color === c}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setColor(c)}
                >
                  <i style={{ background: c }} />
                </button>
              ))}
            </div>
            <span className="ia-sep" />
            <div className="ia-sizes">
              {ANNOTATE_SIZES.map((s) => (
                <button
                  key={s}
                  type="button"
                  className={`ia-sz${size === s ? ' on' : ''}`}
                  aria-label={`粗细 ${s}`}
                  aria-pressed={size === s}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setSize(s)}
                >
                  <i style={{ width: s + 4, height: s + 4 }} />
                </button>
              ))}
            </div>
          </div>
        ) : null}

        <div className="ia-bar">
          {tools.map((t) => (
            <button
              key={t.id}
              type="button"
              className={`ia-btn${tool === t.id ? ' on' : ''}`}
              onClick={() => setTool(t.id)}
              title={t.title}
              aria-label={t.label}
              aria-pressed={tool === t.id}
            >
              {t.icon}
              <span>{t.label}</span>
            </button>
          ))}
          <span className="ia-sep" />
          <button
            type="button"
            className="ia-btn"
            disabled={!annotations.length}
            onClick={() => setAnnotations((prev) => prev.slice(0, -1))}
            title="撤销（⌘/Ctrl+Z）"
            aria-label="撤销"
          >
            <Undo2 />
          </button>
          <button
            type="button"
            className="ia-btn"
            disabled={!imgSize || (!annotations.length && !cropped)}
            onClick={() => {
              setAnnotations([]);
              if (imgSize) setCrop({ x: 0, y: 0, w: imgSize.w, h: imgSize.h });
            }}
            title="重置裁切并清空标注"
            aria-label="重置"
          >
            <RotateCcw />
          </button>
          <span className="ia-sep" />
          <button type="button" className="ia-btn" onClick={onCancel} title="取消（Esc）" aria-label="取消">
            <X />
            <span>取消</span>
          </button>
          <button
            type="button"
            className="ia-btn pri"
            disabled={exporting || !imgSize}
            onClick={() => void handleConfirm()}
            title="保存标注并更新附件（Enter）"
          >
            <Check />
            <span>{exporting ? '处理中…' : '保存标注'}</span>
          </button>
        </div>
      </div>
        </DialogFullscreenContent>
      </Dialog>
    </>
  );
};
