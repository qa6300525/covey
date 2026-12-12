/**
 * 图片发送前裁切、画框、箭头、涂鸦、马赛克与文字标注的纯逻辑层（不依赖 React，单测可直接导入验证）。
 */

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Point {
  x: number;
  y: number;
}

export type AnnotateTool = 'crop' | 'rect' | 'arrow' | 'pen' | 'mosaic' | 'text';
export type ResizeHandle = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

export type Annotation =
  | { id: string; tool: 'rect'; rect: Rect; color: string; size: number }
  | { id: string; tool: 'arrow'; from: Point; to: Point; color: string; size: number }
  | { id: string; tool: 'pen'; points: Point[]; color: string; size: number }
  | { id: string; tool: 'mosaic'; rect: Rect; block: number }
  | { id: string; tool: 'text'; at: Point; text: string; color: string; size: number };

export const ANNOTATE_COLORS = ['#ef4444', '#f59e0b', '#22c55e', '#2563eb', '#111318', '#ffffff'] as const;
export const ANNOTATE_SIZES = [2, 4, 7] as const;

export function normalizeRect(x1: number, y1: number, x2: number, y2: number): Rect {
  const x = Math.min(x1, x2);
  const y = Math.min(y1, y2);
  return { x, y, w: Math.abs(x2 - x1), h: Math.abs(y2 - y1) };
}

export function clampRect(r: Rect, maxW: number, maxH: number, minSide = 8): Rect {
  const safeMaxW = Math.max(1, Math.round(maxW));
  const safeMaxH = Math.max(1, Math.round(maxH));
  const minW = Math.min(minSide, safeMaxW);
  const minH = Math.min(minSide, safeMaxH);
  const w = Math.max(minW, Math.min(Math.round(r.w), safeMaxW));
  const h = Math.max(minH, Math.min(Math.round(r.h), safeMaxH));
  const x = Math.max(0, Math.min(Math.round(r.x), Math.max(0, safeMaxW - w)));
  const y = Math.max(0, Math.min(Math.round(r.y), Math.max(0, safeMaxH - h)));
  return { x, y, w, h };
}

/** 按容器可用宽高计算画布等比缩放尺寸（不放大超原图，避免竖图溢出或坐标系错位） */
export function fitCanvasBox(imgW: number, imgH: number, stageW: number, stageH: number): { w: number; h: number } {
  if (imgW <= 0 || imgH <= 0) return { w: 0, h: 0 };
  if (stageW <= 0 || stageH <= 0) return { w: imgW, h: imgH };
  const scale = Math.min(1, stageW / imgW, stageH / imgH);
  return {
    w: Math.max(1, Math.floor(imgW * scale)),
    h: Math.max(1, Math.floor(imgH * scale)),
  };
}

export function isFullCrop(r: Rect, imgW: number, imgH: number): boolean {
  return r.x === 0 && r.y === 0 && r.w === imgW && r.h === imgH;
}

export function moveRect(r: Rect, dx: number, dy: number, maxW: number, maxH: number): Rect {
  const x = Math.max(0, Math.min(Math.round(r.x + dx), Math.max(0, maxW - r.w)));
  const y = Math.max(0, Math.min(Math.round(r.y + dy), Math.max(0, maxH - r.h)));
  return { x, y, w: r.w, h: r.h };
}

export function resizeRect(r: Rect, handle: ResizeHandle, dx: number, dy: number, maxW: number, maxH: number, minSide = 16): Rect {
  let left = r.x;
  let right = r.x + r.w;
  let top = r.y;
  let bottom = r.y + r.h;

  if (handle.includes('w')) left = Math.max(0, Math.min(right - minSide, left + dx));
  if (handle.includes('e')) right = Math.min(maxW, Math.max(left + minSide, right + dx));
  if (handle.includes('n')) top = Math.max(0, Math.min(bottom - minSide, top + dy));
  if (handle.includes('s')) bottom = Math.min(maxH, Math.max(top + minSide, bottom + dy));

  return {
    x: Math.round(left),
    y: Math.round(top),
    w: Math.round(right - left),
    h: Math.round(bottom - top),
  };
}

export function hitHandle(r: Rect, px: number, py: number, tol = 10): ResizeHandle | null {
  const cx = r.x + r.w / 2;
  const cy = r.y + r.h / 2;
  const points: [ResizeHandle, number, number][] = [
    ['nw', r.x, r.y],
    ['n', cx, r.y],
    ['ne', r.x + r.w, r.y],
    ['e', r.x + r.w, cy],
    ['se', r.x + r.w, r.y + r.h],
    ['s', cx, r.y + r.h],
    ['sw', r.x, r.y + r.h],
    ['w', r.x, cy],
  ];
  for (const [name, hx, hy] of points) {
    if (Math.abs(px - hx) <= tol && Math.abs(py - hy) <= tol) return name;
  }
  return null;
}

export function pointInRect(r: Rect, px: number, py: number): boolean {
  return px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h;
}

export function formatAnnotatedName(now: Date = new Date(), ext: 'png' | 'jpg' = 'png'): string {
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `标注图-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.${ext}`;
}

export function annotatedFileName(filename: string | undefined, ext: 'png' | 'jpg', now: Date = new Date()): string {
  if (filename && /\.(png|jpe?g|webp|gif|bmp)$/iu.test(filename)) {
    return filename.replace(/\.[^.]+$/u, `.${ext}`);
  }
  return formatAnnotatedName(now, ext);
}

export interface MosaicCell {
  x: number;
  y: number;
  w: number;
  h: number;
  sampleX: number;
  sampleY: number;
}

/** 计算马赛克区域网格，供 Canvas 读取像素均色后不可逆覆盖 */
export function mosaicCells(rect: Rect, block = 12, maxW = Infinity, maxH = Infinity): MosaicCell[] {
  const step = Math.max(6, Math.round(block));
  const x0 = Math.max(0, Math.floor(rect.x));
  const y0 = Math.max(0, Math.floor(rect.y));
  const x1 = Math.min(maxW, Math.ceil(rect.x + rect.w));
  const y1 = Math.min(maxH, Math.ceil(rect.y + rect.h));
  const out: MosaicCell[] = [];
  for (let y = y0; y < y1; y += step) {
    for (let x = x0; x < x1; x += step) {
      const w = Math.min(step, x1 - x);
      const h = Math.min(step, y1 - y);
      out.push({
        x,
        y,
        w,
        h,
        sampleX: Math.min(x1 - 1, x + Math.floor(w / 2)),
        sampleY: Math.min(y1 - 1, y + Math.floor(h / 2)),
      });
    }
  }
  return out;
}

/** 在给定 Canvas 2D 上下文上绘制一条标注（坐标系为原图自然像素，可用 offsetX/offsetY 裁切偏移） */
export function drawAnnotation(
  ctx: CanvasRenderingContext2D,
  ann: Annotation,
  sourcePixels: ImageData | null,
  offsetX = 0,
  offsetY = 0,
): void {
  ctx.save();
  if (ann.tool === 'mosaic') {
    const cells = mosaicCells(ann.rect, ann.block, sourcePixels ? sourcePixels.width : Infinity, sourcePixels ? sourcePixels.height : Infinity);
    for (const c of cells) {
      if (sourcePixels) {
        const idx = (c.sampleY * sourcePixels.width + c.sampleX) * 4;
        const r = sourcePixels.data[idx] ?? 120;
        const g = sourcePixels.data[idx + 1] ?? 120;
        const b = sourcePixels.data[idx + 2] ?? 120;
        ctx.fillStyle = `rgb(${r},${g},${b})`;
      } else {
        ctx.fillStyle = '#888888';
      }
      ctx.fillRect(c.x - offsetX, c.y - offsetY, c.w, c.h);
    }
    ctx.restore();
    return;
  }

  ctx.strokeStyle = ann.color;
  ctx.fillStyle = ann.color;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';

  if (ann.tool === 'rect') {
    ctx.lineWidth = ann.size;
    ctx.strokeRect(ann.rect.x - offsetX, ann.rect.y - offsetY, ann.rect.w, ann.rect.h);
  } else if (ann.tool === 'arrow') {
    const x1 = ann.from.x - offsetX;
    const y1 = ann.from.y - offsetY;
    const x2 = ann.to.x - offsetX;
    const y2 = ann.to.y - offsetY;
    const angle = Math.atan2(y2 - y1, x2 - x1);
    const headLen = Math.max(12, ann.size * 4);
    ctx.lineWidth = ann.size;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - headLen * Math.cos(angle - Math.PI / 6), y2 - headLen * Math.sin(angle - Math.PI / 6));
    ctx.lineTo(x2 - headLen * Math.cos(angle + Math.PI / 6), y2 - headLen * Math.sin(angle + Math.PI / 6));
    ctx.closePath();
    ctx.fill();
  } else if (ann.tool === 'pen') {
    if (ann.points.length >= 2) {
      ctx.lineWidth = ann.size;
      ctx.beginPath();
      ctx.moveTo(ann.points[0].x - offsetX, ann.points[0].y - offsetY);
      for (let i = 1; i < ann.points.length; i += 1) {
        ctx.lineTo(ann.points[i].x - offsetX, ann.points[i].y - offsetY);
      }
      ctx.stroke();
    }
  } else if (ann.tool === 'text') {
    const fontSize = Math.max(16, ann.size * 5 + 10);
    ctx.font = `600 ${fontSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", sans-serif`;
    ctx.textBaseline = 'top';
    const lines = ann.text.split('\n');
    const lh = Math.round(fontSize * 1.3);
    lines.forEach((line, idx) => {
      const tx = ann.at.x - offsetX;
      const ty = ann.at.y - offsetY + idx * lh;
      ctx.lineWidth = 3;
      ctx.strokeStyle = ann.color === '#ffffff' ? 'rgba(17,19,24,0.75)' : 'rgba(255,255,255,0.85)';
      ctx.strokeText(line, tx, ty);
      ctx.fillText(line, tx, ty);
    });
  }
  ctx.restore();
}
