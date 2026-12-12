/**
 * 刚发出的图片在本页会话内的本地预览缓存（上传编号 -> 原文件 / 内存缩略图）：
 * - 独立于上传接口模块，供 attachments.ts、sendOp.ts 等按需读取，不反向拉入网络上传依赖；
 * - object URL 按需生成并做 LRU 上限控制，避免长会话内存泄漏。
 */
const LOCAL_KEPT = 40;
const sentById = new Map<string, File>();
const sizes = new WeakMap<File, [number, number]>();
const localUrls = new Map<string, string>();
const thumbsById = new Map<string, string>();

export function rememberSentImage(id: string, file: File): void {
  if (!id) return;
  sentById.set(id, file);
}

export function rememberImageSize(file: File, w: number, h: number): void {
  if (w > 0 && h > 0) sizes.set(file, [w, h]);
}

export function rememberImageThumb(id: string, thumb: string): void {
  if (!id || !thumb) return;
  thumbsById.delete(id);
  thumbsById.set(id, thumb);
  if (thumbsById.size > LOCAL_KEPT) {
    const oldest: string | undefined = thumbsById.keys().next().value;
    if (oldest) thumbsById.delete(oldest);
  }
}

/** 刚发出的一张图的本地地址和尺寸：服务端图传上来之前，气泡先用它，不用等 */
export function localImage(id: string): { src: string; w?: number; h?: number } | undefined {
  const f: File | undefined = sentById.get(id);
  if (!f) {
    const thumb: string | undefined = thumbsById.get(id);
    return thumb ? { src: thumb } : undefined;
  }
  let src: string | undefined = localUrls.get(id);
  if (src) {
    localUrls.delete(id);
    localUrls.set(id, src);
  } else if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
    src = URL.createObjectURL(f);
    localUrls.set(id, src);
    if (localUrls.size > LOCAL_KEPT) {
      const [oldId, oldUrl] = localUrls.entries().next().value as [string, string];
      localUrls.delete(oldId);
      sentById.delete(oldId);
      URL.revokeObjectURL(oldUrl);
    }
  } else {
    const thumb: string | undefined = thumbsById.get(id);
    return thumb ? { src: thumb } : undefined;
  }
  const wh: [number, number] | undefined = sizes.get(f);
  return wh ? { src, w: wh[0], h: wh[1] } : { src };
}

export function sentImageFileOf(id: string): File | undefined {
  return sentById.get(id);
}
