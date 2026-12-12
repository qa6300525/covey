/**
 * 聊天图片发前轻量预处理（仅在浏览器端调用）：
 * - 静态大图（PNG / JPEG / WebP）长边缩放到 <= 2560 px，同时经 Canvas 重绘去掉 EXIF 方向与位置信息；
 * - GIF 动图、SVG 与非图片文件原样返回，避免破坏动图帧或把矢量图强转位图；
 * - 解码失败或环境不支持 Canvas 时安全回落到原文件，绝不阻塞发图。
 */
import { UPLOAD_MAX_BYTES } from '@shared/api.interface';

const MAX_LONG_EDGE = 2560;
const PNG_KEEP_MAX_PIXELS = 2_000_000;

function loadImageSize(file: File): Promise<{ width: number; height: number; draw: (ctx: CanvasRenderingContext2D, w: number, h: number) => void; close: () => void } | null> {
  if (typeof window === 'undefined' || typeof document === 'undefined') return Promise.resolve(null);
  return new Promise((resolve) => {
    const url: string = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const width: number = img.naturalWidth || img.width;
      const height: number = img.naturalHeight || img.height;
      if (!width || !height) {
        URL.revokeObjectURL(url);
        resolve(null);
        return;
      }
      resolve({
        width,
        height,
        draw: (ctx, w, h) => ctx.drawImage(img, 0, 0, w, h),
        close: () => URL.revokeObjectURL(url),
      });
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(null);
    };
    img.src = url;
  });
}

function canvasToBlob(canvas: HTMLCanvasElement, mime: string, quality?: number): Promise<Blob | null> {
  return new Promise((resolve) => {
    canvas.toBlob((b) => resolve(b), mime, quality);
  });
}

function renameWithExt(name: string, mime: string): string {
  const ext: string = mime === 'image/png' ? 'png' : 'jpg';
  const clean: string = name.trim() || `image.${ext}`;
  const dot: number = clean.lastIndexOf('.');
  if (dot <= 0) return `${clean}.${ext}`;
  const curExt: string = clean.slice(dot + 1).toLowerCase();
  if ((mime === 'image/png' && curExt === 'png') || (mime === 'image/jpeg' && (curExt === 'jpg' || curExt === 'jpeg'))) {
    return clean;
  }
  return `${clean.slice(0, dot)}.${ext}`;
}

export async function prepareImImageFile(file: File): Promise<File> {
  const mime: string = (file.type || '').toLowerCase();
  if (!mime.startsWith('image/') || mime === 'image/gif' || mime === 'image/svg+xml') {
    return file;
  }
  const loaded = await loadImageSize(file);
  if (!loaded) return file;
  try {
    const longEdge: number = Math.max(loaded.width, loaded.height);
    const scale: number = longEdge > MAX_LONG_EDGE ? MAX_LONG_EDGE / longEdge : 1;
    const w: number = Math.max(1, Math.round(loaded.width * scale));
    const h: number = Math.max(1, Math.round(loaded.height * scale));
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return file;
    loaded.draw(ctx, w, h);

    const keepPng: boolean = mime === 'image/png' && w * h <= PNG_KEEP_MAX_PIXELS;
    const targetMime: string = keepPng ? 'image/png' : 'image/jpeg';
    let blob: Blob | null = await canvasToBlob(canvas, targetMime, keepPng ? undefined : 0.88);
    if (blob && blob.size > UPLOAD_MAX_BYTES) {
      blob = await canvasToBlob(canvas, 'image/jpeg', 0.78);
    }
    if (!blob || !blob.size) return file;
    const finalMime: string = blob.type || targetMime;
    return new File([blob], renameWithExt(file.name, finalMime), {
      type: finalMime,
      lastModified: file.lastModified,
    });
  } catch {
    return file;
  } finally {
    loaded.close();
  }
}

export async function prepareImFiles(list: FileList | File[]): Promise<File[]> {
  const files: File[] = Array.from(list);
  return Promise.all(files.map((f: File) => prepareImImageFile(f)));
}
