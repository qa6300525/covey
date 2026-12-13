import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowUpRight, Check, Crop, Grid2x2, RotateCcw, Square, Undo2, X } from 'lucide-react';
import { UPLOAD_MAX_BYTES } from '@shared/api.interface';
import { toast } from 'sonner';
import { annotatedFileName, clampCropRect, fitAnnotatorBox, type CropRect } from './composerText';
import { ThemeLayer } from './ThemeLayer';
import './imageAnnotator.css';

export type AnnotatorTool = 'rect' | 'arrow' | 'mosaic' | 'crop';

interface Point {
  x: number;
  y: number;
}

type Op =
  | { kind: 'rect'; x: number; y: number; w: number; h: number; color: string; width: number }
  | { kind: 'arrow'; from: Point; to: Point; color: string; width: number }
  | { kind: 'mosaic'; x: number; y: number; w: number; h: number; block: number };

const COLORS: readonly string[] = ['#ef4444', '#f59e0b', '#22c55e', '#3b82f6', '#a855f7', '#ffffff'];
const WIDTHS: readonly { label: string; px: number }[] = [
  { label: '细', px: 3 },
  { label: '中', px: 6 },
  { label: '粗', px: 10 },
];

export interface ImageAnnotatorProps {
  file: File;
  name: string;
  onSave: (file: File) => void;
  onClose: () => void;
}

function drawArrow(ctx: CanvasRenderingContext2D, from: Point, to: Point, color: string, width: number): void {
  const dx: number = to.x - from.x;
  const dy: number = to.y - from.y;
  const dist: number = Math.hypot(dx, dy);
  if (dist < 4) return;
  const headLen: number = Math.min(dist * 0.45, Math.max(14, width * 4));
  const angle: number = Math.atan2(dy, dx);
  const spread = Math.PI / 6;
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.beginPath();
  ctx.moveTo(from.x, from.y);
  ctx.lineTo(to.x - Math.cos(angle) * headLen * 0.7, to.y - Math.sin(angle) * headLen * 0.7);
  ctx.stroke();

  ctx.beginPath();
  ctx.moveTo(to.x, to.y);
  ctx.lineTo(to.x - headLen * Math.cos(angle - spread), to.y - headLen * Math.sin(angle - spread));
  ctx.lineTo(to.x - headLen * Math.cos(angle + spread), to.y - headLen * Math.sin(angle + spread));
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function drawMosaic(
  ctx: CanvasRenderingContext2D,
  srcData: ImageData | null,
  imgW: number,
  imgH: number,
  rect: { x: number; y: number; w: number; h: number; block: number },
  offsetX = 0,
  offsetY = 0,
): void {
  const x0: number = Math.max(0, Math.floor(rect.x));
  const y0: number = Math.max(0, Math.floor(rect.y));
  const x1: number = Math.min(imgW, Math.ceil(rect.x + rect.w));
  const y1: number = Math.min(imgH, Math.ceil(rect.y + rect.h));
  if (x1 <= x0 || y1 <= y0) return;
  const step: number = Math.max(8, Math.round(rect.block));
  ctx.save();
  for (let by = y0; by < y1; by += step) {
    const bh: number = Math.min(step, y1 - by);
    for (let bx = x0; bx < x1; bx += step) {
      const bw: number = Math.min(step, x1 - bx);
      if (srcData) {
        const sx: number = Math.min(imgW - 1, Math.floor(bx + bw / 2));
        const sy: number = Math.min(imgH - 1, Math.floor(by + bh / 2));
        const idx: number = (sy * imgW + sx) * 4;
        const r: number = srcData.data[idx];
        const g: number = srcData.data[idx + 1];
        const b: number = srcData.data[idx + 2];
        const a: number = srcData.data[idx + 3] / 255;
        ctx.fillStyle = `rgba(${r},${g},${b},${a})`;
      } else {
        ctx.fillStyle = (Math.floor(bx / step) + Math.floor(by / step)) % 2 === 0 ? '#555' : '#888';
      }
      ctx.fillRect(bx - offsetX, by - offsetY, bw, bh);
    }
  }
  ctx.restore();
}

function drawOps(
  ctx: CanvasRenderingContext2D,
  ops: readonly Op[],
  srcData: ImageData | null,
  imgW: number,
  imgH: number,
  offsetX = 0,
  offsetY = 0,
): void {
  for (const op of ops) {
    if (op.kind === 'rect') {
      ctx.save();
      ctx.strokeStyle = op.color;
      ctx.lineWidth = op.width;
      ctx.lineJoin = 'round';
      ctx.strokeRect(op.x - offsetX, op.y - offsetY, op.w, op.h);
      ctx.restore();
    } else if (op.kind === 'arrow') {
      drawArrow(
        ctx,
        { x: op.from.x - offsetX, y: op.from.y - offsetY },
        { x: op.to.x - offsetX, y: op.to.y - offsetY },
        op.color,
        op.width,
      );
    } else if (op.kind === 'mosaic') {
      drawMosaic(ctx, srcData, imgW, imgH, op, offsetX, offsetY);
    }
  }
}

function canvasToBlob(canvas: HTMLCanvasElement, mime: string, quality?: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b), mime, quality));
}

/** 原生 Canvas 2D 图片标注弹窗（懒加载、零第三方依赖：框选/箭头/马赛克/裁切） */
const ImageAnnotator: React.FC<ImageAnnotatorProps> = ({ file, name, onSave, onClose }) => {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const srcDataRef = useRef<ImageData | null>(null);

  const [imgSize, setImgSize] = useState<{ w: number; h: number } | null>(null);
  const [stageSize, setStageSize] = useState<{ w: number; h: number }>({ w: 640, h: 480 });
  const [loadErr, setLoadErr] = useState<string>('');
  const [tool, setTool] = useState<AnnotatorTool>('rect');
  const [color, setColor] = useState<string>(COLORS[0]);
  const [strokeWidth, setStrokeWidth] = useState<number>(WIDTHS[1].px);
  const [ops, setOps] = useState<Op[]>([]);
  const [crop, setCrop] = useState<CropRect | null>(null);
  const [draftOp, setDraftOp] = useState<Op | null>(null);
  const [draftCrop, setDraftCrop] = useState<CropRect | null>(null);
  const [saving, setSaving] = useState<boolean>(false);

  const dragStartRef = useRef<Point | null>(null);

  useEffect(() => {
    const url: string = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const w: number = img.naturalWidth || img.width || 1;
      const h: number = img.naturalHeight || img.height || 1;
      imgRef.current = img;
      try {
        const tmp = document.createElement('canvas');
        tmp.width = w;
        tmp.height = h;
        const tctx = tmp.getContext('2d');
        if (tctx) {
          tctx.drawImage(img, 0, 0, w, h);
          srcDataRef.current = tctx.getImageData(0, 0, w, h);
        }
      } catch {
        srcDataRef.current = null;
      }
      setImgSize({ w, h });
      setLoadErr('');
    };
    img.onerror = () => {
      setLoadErr('图片无法读取，无法标注');
    };
    img.src = url;
    return () => {
      URL.revokeObjectURL(url);
    };
  }, [file]);

  useEffect(() => {
    const el: HTMLDivElement | null = stageRef.current;
    if (!el) return undefined;
    const measure = (): void => {
      const r: DOMRect = el.getBoundingClientRect();
      setStageSize({ w: Math.max(120, Math.floor(r.width - 32)), h: Math.max(120, Math.floor(r.height - 32)) });
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const box = imgSize ? fitAnnotatorBox(imgSize.w, imgSize.h, stageSize.w, stageSize.h) : { width: 320, height: 240, scale: 1 };
  const activeCrop: CropRect | null = draftCrop ?? crop;

  useEffect(() => {
    const canvas: HTMLCanvasElement | null = canvasRef.current;
    const img: HTMLImageElement | null = imgRef.current;
    if (!canvas || !img || !imgSize) return;
    canvas.width = imgSize.w;
    canvas.height = imgSize.h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.clearRect(0, 0, imgSize.w, imgSize.h);
    ctx.drawImage(img, 0, 0, imgSize.w, imgSize.h);
    const allOps: Op[] = draftOp ? [...ops, draftOp] : ops;
    drawOps(ctx, allOps, srcDataRef.current, imgSize.w, imgSize.h);

    if (activeCrop) {
      const c: CropRect = clampCropRect(activeCrop, imgSize.w, imgSize.h);
      ctx.save();
      ctx.fillStyle = 'rgba(0, 0, 0, 0.52)';
      ctx.beginPath();
      ctx.rect(0, 0, imgSize.w, imgSize.h);
      ctx.rect(c.x, c.y, c.w, c.h);
      ctx.fill('evenodd');

      const lineW: number = Math.max(2, Math.round(2 / Math.max(0.15, box.scale)));
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = lineW;
      ctx.strokeRect(c.x, c.y, c.w, c.h);

      const handle: number = Math.max(8, Math.round(9 / Math.max(0.15, box.scale)));
      ctx.fillStyle = '#ffffff';
      const corners: [number, number][] = [
        [c.x, c.y],
        [c.x + c.w, c.y],
        [c.x, c.y + c.h],
        [c.x + c.w, c.y + c.h],
      ];
      for (const [cx, cy] of corners) {
        ctx.fillRect(cx - handle / 2, cy - handle / 2, handle, handle);
      }
      ctx.restore();
    }
  }, [imgSize, ops, draftOp, activeCrop, box.scale]);

  const toImagePoint = (e: React.PointerEvent<HTMLCanvasElement>): Point | null => {
    const canvas: HTMLCanvasElement | null = canvasRef.current;
    if (!canvas || !imgSize) return null;
    const r: DOMRect = canvas.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const x: number = Math.max(0, Math.min(imgSize.w, ((e.clientX - r.left) * imgSize.w) / r.width));
    const y: number = Math.max(0, Math.min(imgSize.h, ((e.clientY - r.top) * imgSize.h) / r.height));
    return { x, y };
  };

  const scaledStroke = (): number => Math.max(2, Math.round(strokeWidth / Math.max(0.25, box.scale)));
  const scaledMosaicBlock = (): number => Math.max(10, Math.round(14 / Math.max(0.25, box.scale)));

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const pt: Point | null = toImagePoint(e);
    if (!pt) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStartRef.current = pt;
    if (tool === 'crop') {
      setDraftCrop({ x: pt.x, y: pt.y, w: 1, h: 1 });
    } else if (tool === 'rect') {
      setDraftOp({ kind: 'rect', x: pt.x, y: pt.y, w: 0, h: 0, color, width: scaledStroke() });
    } else if (tool === 'arrow') {
      setDraftOp({ kind: 'arrow', from: pt, to: pt, color, width: scaledStroke() });
    } else if (tool === 'mosaic') {
      setDraftOp({ kind: 'mosaic', x: pt.x, y: pt.y, w: 0, h: 0, block: scaledMosaicBlock() });
    }
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const start: Point | null = dragStartRef.current;
    if (!start) return;
    const pt: Point | null = toImagePoint(e);
    if (!pt) return;
    const x: number = Math.min(start.x, pt.x);
    const y: number = Math.min(start.y, pt.y);
    const w: number = Math.abs(pt.x - start.x);
    const h: number = Math.abs(pt.y - start.y);
    if (tool === 'crop') {
      setDraftCrop({ x, y, w, h });
    } else if (tool === 'rect') {
      setDraftOp({ kind: 'rect', x, y, w, h, color, width: scaledStroke() });
    } else if (tool === 'arrow') {
      setDraftOp({ kind: 'arrow', from: start, to: pt, color, width: scaledStroke() });
    } else if (tool === 'mosaic') {
      setDraftOp({ kind: 'mosaic', x, y, w, h, block: scaledMosaicBlock() });
    }
  };

  const finishPointer = (): void => {
    const start: Point | null = dragStartRef.current;
    if (!start || !imgSize) return;
    dragStartRef.current = null;
    if (tool === 'crop') {
      if (draftCrop && draftCrop.w >= 16 && draftCrop.h >= 16) {
        setCrop(clampCropRect(draftCrop, imgSize.w, imgSize.h));
      }
      setDraftCrop(null);
      return;
    }
    if (draftOp) {
      const meaningful: boolean =
        draftOp.kind === 'arrow'
          ? Math.hypot(draftOp.to.x - draftOp.from.x, draftOp.to.y - draftOp.from.y) >= 8
          : draftOp.w >= 6 && draftOp.h >= 6;
      if (meaningful) setOps((prev) => [...prev, draftOp]);
      setDraftOp(null);
    }
  };

  const undo = useCallback((): void => {
    setOps((prev) => {
      if (prev.length) return prev.slice(0, -1);
      setCrop(null);
      return prev;
    });
  }, []);

  const resetAll = (): void => {
    setOps([]);
    setCrop(null);
    setDraftOp(null);
    setDraftCrop(null);
  };

  const save = useCallback(async (): Promise<void> => {
    const img: HTMLImageElement | null = imgRef.current;
    if (!img || !imgSize || saving) return;
    setSaving(true);
    try {
      const region: CropRect = crop
        ? clampCropRect(crop, imgSize.w, imgSize.h)
        : { x: 0, y: 0, w: imgSize.w, h: imgSize.h };
      const out = document.createElement('canvas');
      out.width = region.w;
      out.height = region.h;
      const ctx = out.getContext('2d');
      if (!ctx) {
        toast.error('浏览器不支持导出画布');
        return;
      }
      ctx.drawImage(img, region.x, region.y, region.w, region.h, 0, 0, region.w, region.h);
      drawOps(ctx, ops, srcDataRef.current, imgSize.w, imgSize.h, region.x, region.y);

      let mime = 'image/png';
      let blob: Blob | null = await canvasToBlob(out, 'image/png');
      if (!blob || blob.size > UPLOAD_MAX_BYTES) {
        mime = 'image/jpeg';
        blob = await canvasToBlob(out, 'image/jpeg', 0.9);
      }
      if (!blob || blob.size > UPLOAD_MAX_BYTES) {
        mime = 'image/jpeg';
        blob = await canvasToBlob(out, 'image/jpeg', 0.78);
      }
      if (!blob || blob.size > UPLOAD_MAX_BYTES) {
        toast.error('标注后的图片超过大小限制，已保留原图');
        return;
      }
      const nextFile = new File([blob], annotatedFileName(name, mime), { type: mime });
      onSave(nextFile);
    } finally {
      setSaving(false);
    }
  }, [imgSize, saving, crop, ops, name, onSave]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.isComposing) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        e.stopPropagation();
        undo();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [onClose, undo]);

  const hasChanges: boolean = ops.length > 0 || crop !== null;
  const showStrokeControls: boolean = tool === 'rect' || tool === 'arrow';

  return createPortal(
    <ThemeLayer>
      <div className="ia-wrap" role="dialog" aria-modal="true" aria-label="图片标注" data-testid="image-annotator">
        <div className="ia-top">
          <span className="ia-title">标注图片 · {name}</span>
          <button type="button" className="ia-act" onClick={undo} disabled={!hasChanges} title="撤销上一步（⌘/Ctrl+Z）">
            <Undo2 /> 撤销
          </button>
          <button type="button" className="ia-act" onClick={resetAll} disabled={!hasChanges} title="清空标注并复原整图">
            <RotateCcw /> 重置
          </button>
          <button type="button" className="ia-act" onClick={onClose} title="取消（Esc）">
            <X /> 取消
          </button>
          <button type="button" className="ia-act pri" onClick={() => void save()} disabled={!imgSize || saving} data-testid="annotator-save">
            <Check /> {saving ? '导出中…' : '应用标注'}
          </button>
        </div>

        <div className="ia-stage" ref={stageRef}>
          {loadErr ? (
            <div className="ia-err">{loadErr}</div>
          ) : imgSize ? (
            <div className="ia-frame" style={{ width: box.width, height: box.height }}>
              <canvas
                ref={canvasRef}
                className="ia-canvas"
                data-testid="annotator-canvas"
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={finishPointer}
                onPointerCancel={finishPointer}
              />
            </div>
          ) : (
            <div className="t3">载入原图…</div>
          )}
        </div>

        <div className="ia-bar">
          <div className="ia-group" role="group" aria-label="标注工具">
            <button type="button" className={`ia-tool${tool === 'rect' ? ' on' : ''}`} onClick={() => setTool('rect')} data-testid="ia-tool-rect">
              <Square /> 框选
            </button>
            <button type="button" className={`ia-tool${tool === 'arrow' ? ' on' : ''}`} onClick={() => setTool('arrow')} data-testid="ia-tool-arrow">
              <ArrowUpRight /> 箭头
            </button>
            <button type="button" className={`ia-tool${tool === 'mosaic' ? ' on' : ''}`} onClick={() => setTool('mosaic')} data-testid="ia-tool-mosaic">
              <Grid2x2 /> 马赛克
            </button>
            <button type="button" className={`ia-tool${tool === 'crop' ? ' on' : ''}`} onClick={() => setTool('crop')} data-testid="ia-tool-crop">
              <Crop /> 裁切
            </button>
          </div>

          {showStrokeControls ? (
            <>
              <div className="ia-group" role="group" aria-label="颜色">
                {COLORS.map((c: string) => (
                  <button
                    key={c}
                    type="button"
                    className={`ia-swatch${color === c ? ' on' : ''}`}
                    onClick={() => setColor(c)}
                    aria-label={`颜色 ${c}`}
                  >
                    <span style={{ background: c }} />
                  </button>
                ))}
              </div>
              <div className="ia-group" role="group" aria-label="粗细">
                {WIDTHS.map((w) => (
                  <button
                    key={w.px}
                    type="button"
                    className={`ia-size${strokeWidth === w.px ? ' on' : ''}`}
                    onClick={() => setStrokeWidth(w.px)}
                  >
                    {w.label}
                  </button>
                ))}
              </div>
            </>
          ) : null}
        </div>
      </div>
    </ThemeLayer>,
    document.body,
  );
};

export default ImageAnnotator;
