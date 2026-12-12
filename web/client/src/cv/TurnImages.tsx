import React, { useCallback, useContext, useEffect, useRef, useState } from 'react';
import { BookmarkPlus, ChevronLeft, ChevronRight, Download, ExternalLink, ImageOff, RotateCw, X, ZoomIn, ZoomOut } from 'lucide-react';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { peerUrlForImage } from '@client/src/api/peer';
import { peerHeader } from '@client/src/api/workbench';
import type { TurnImage } from '@shared/api.interface';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { isDialogCoveredByHigherModal } from './avatarPicker';
import { RETRY_MS, createImagePool, gotOf, notLoaded, retryAfterMs, type Got, type ImageFetchResult, type ImageLease } from './imageGot';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import { singleSentImageSpec, stripSentImageLine, ULTRA_WIDE_IMAGE_RATIO } from './recallState';
import { extractTurnContextFromElement, NoteExcerptCtx } from './noteExcerptCtx';
import './lightbox.css';

/** 一轮带的图片（Covey 数据约定 v19）：用户发的图（sent）、任务用 show_images 推给用户的图（shown）。
 *  图片只走本应用的 /api/images/:id（要登录、只有用户），页面拿不到本机路径，也没有公开直链。
 *  /api 每个请求都要带 CSRF 头，<img src> 带不上（现网 403），所以和别的接口一样用 axios 取成 blob，再给 <img> 一个 blob: 地址。 */
type Size = 'thumb' | 'full';

/** 一张要画的图：Covey 推来的按 id 取；刚发出、Covey 的图还没到的带本页的地址 src（T933），直接画 */
export type DrawnImage = TurnImage & { src?: string };
const KEPT = 300;
const MAX_CONCURRENT = 4;
const AVATAR_KEPT = 800;
const AVATAR_MAX_CONCURRENT = 6;

const FULL_WAIT_S = 5;
const FULL_FALLBACK_RETRIES = 2;
const FULL_FALLBACK_RETRY_MS = 2000;

const fetchImageBlob = (id: string, v: Size): Promise<ImageFetchResult> => {
  const peerUrl = peerUrlForImage(id);
  return axiosForBackend({
    url: `/api/images/${encodeURIComponent(id)}`,
    method: 'GET',
    params: v === 'full' ? { v, wait: FULL_WAIT_S } : { v },
    ...(peerUrl ? { headers: peerHeader(peerUrl) } : {}),
    responseType: 'blob',
  })
    .then((res: { data: unknown; headers?: Record<string, unknown> }): ImageFetchResult => {
      const variant = String(res.headers?.['x-image-variant'] ?? res.headers?.['X-Image-Variant'] ?? '').toLowerCase();
      return {
        got: { url: URL.createObjectURL(res.data as Blob) },
        ...(v === 'full' && variant === 'thumb' ? { fallbackThumb: true } : {}),
      };
    })
    .catch((err: { response?: { status?: number; headers?: Record<string, unknown> } }): ImageFetchResult => {
      const status = err?.response?.status;
      const got = gotOf(status);
      const wait = status === 429 || status === 503 ? retryAfterMs(err?.response?.headers, 0) : 0;
      return wait > 0 ? { got, retryAfterMs: wait } : { got };
    });
};

const pool = createImagePool<[string, Size]>({
  limit: KEPT,
  maxConcurrent: MAX_CONCURRENT,
  fetchImage: fetchImageBlob,
  revoke: (url: string): void => URL.revokeObjectURL(url),
});

/** 聊天头像专用缓存池（800 槽 / 6 并发），与大图池隔离以免首屏列表头像被大图挤出 */
const avatarPool = createImagePool<[string, Size]>({
  limit: AVATAR_KEPT,
  maxConcurrent: AVATAR_MAX_CONCURRENT,
  fetchImage: fetchImageBlob,
  revoke: (url: string): void => URL.revokeObjectURL(url),
});

/** 一张图的 blob: 地址、“再试一次”和解码出错时清缓存重拉；`on` 为 false 时先不取（还没滚到眼前）。
 *  挂载期间持有绑定具体缓存条目的租约句柄，绝不被容量上限或同 key 破图失效误伤；卸载后归还对应条目引用。
 *  缓存池里已经取到的图（进二级页再回来、窗口挪动后重挂）第一帧就画，不等滚到眼前、不先空一格。 */
function useImage(
  id: string | undefined,
  v: Size,
  on = true,
  targetPool: typeof pool = pool,
): [Got | null, () => void, () => void] {
  const hit: Got | null = id ? targetPool.peek(`${id}:${v}`) : null;
  const active: boolean = on || hit !== null;
  const [got, setGot] = useState<Got | null>(hit);
  const [round, setRound] = useState<number>(0);
  const curUrlRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!id || !active) {
      curUrlRef.current = undefined;
      return undefined;
    }
    const key = `${id}:${v}`;
    let live = true;
    let lease: ImageLease | null = null;
    let tries = 0;
    let fallbackTries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const drop = (): void => {
      if (!lease) return;
      const cur: ImageLease = lease;
      lease = null;
      cur.release();
    };
    const cached: Got | null = targetPool.peek(key);
    curUrlRef.current = cached && typeof cached === 'object' ? cached.url : undefined;
    setGot(cached);
    const go = (): void => {
      const prevLease = lease;
      const nextLease: ImageLease = targetPool.acquire(key, id, v);
      lease = nextLease;
      void nextLease.promise.then((res: ImageFetchResult) => {
        if (!live || lease !== nextLease) {
          nextLease.release();
          return;
        }
        prevLease?.release();
        curUrlRef.current = typeof res.got === 'object' ? res.got.url : undefined;
        setGot(res.got);
        if (notLoaded(res.got)) {
          drop();
          if (tries < RETRY_MS.length) {
            const wait = res.retryAfterMs ?? RETRY_MS[tries];
            tries += 1;
            timer = setTimeout(go, wait);
          }
        } else if (res.fallbackThumb && fallbackTries < FULL_FALLBACK_RETRIES) {
          fallbackTries += 1;
          timer = setTimeout(go, FULL_FALLBACK_RETRY_MS);
        }
      });
    };
    go();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
      drop();
    };
  }, [id, v, active, round, targetPool]);
  const again = useCallback((): void => setRound((r: number) => r + 1), []);
  const onBroken = useCallback((): void => {
    if (!id) return;
    targetPool.invalidate(`${id}:${v}`, curUrlRef.current);
    setRound((r: number) => r + 1);
  }, [id, v, targetPool]);
  return [id ? (got ?? hit) : 'gone', again, onBroken];
}


/** 元素进入视口附近才为 true（缩略图不一次全取） */
function useNear<T extends Element>(): [React.RefObject<T>, boolean] {
  const ref = useRef<T>(null);
  const [near, setNear] = useState<boolean>(false);
  useEffect(() => {
    const el: T | null = ref.current;
    if (!el || near) return undefined;
    if (typeof IntersectionObserver === 'undefined') {
      setNear(true);
      return undefined;
    }
    const seen = new IntersectionObserver((rows: IntersectionObserverEntry[]) => {
      if (rows.some((r: IntersectionObserverEntry) => r.isIntersecting)) setNear(true);
    }, { rootMargin: '600px 0px' });
    seen.observe(el);
    return () => seen.disconnect();
  }, [near]);
  return [ref, near];
}

/** “附件：图片 N 张”那一行：N 张图都画在下面时就不再写；有文件、下载失败或图没传上来的照留 */
export function withoutImageLine(text: string, images?: TurnImage[]): string {
  return stripSentImageLine(text, images);
}

/** 真过期了（Covey 说 gone，或网页回 410）才画“已过期” */
const Gone: React.FC = () => (
  <span className="ti-gone"><ImageOff />已过期</span>
);

const Tile: React.FC<{ img: DrawnImage; cls: string; style?: React.CSSProperties; onOpen: () => void; more?: number; onMeasure?: (w: number, h: number) => void }> = ({ img, cls, style, onOpen, more, onMeasure }) => {
  const [ref, near] = useNear<HTMLButtonElement>();
  const [fetched, again, onBroken] = useImage(img.gone || img.src ? undefined : img.id, 'thumb', near && !img.src);
  const got: Got | null = img.src ? { url: img.src } : fetched;
  const gone: boolean = got === 'gone';
  const loading: boolean = !gone && !notLoaded(got) && !(got && typeof got === 'object');
  const open = (): void => {
    if (notLoaded(got)) again(); // 小图没取到：点开大图的同时小图也再取一次
    onOpen();
  };
  return (
    <button ref={ref} type="button" className={`ti ${cls}${gone ? ' gone' : ''}${loading ? ' is-loading' : ''}`} style={style} onClick={open} aria-label={gone ? '图片已过期' : img.note || '看大图'}
      title={gone ? '网页上只留 90 天，飞书里还能看' : notLoaded(got) ? '没加载出来，点开再试' : undefined}>
      {gone ? <Gone /> : notLoaded(got) ? (
        <span className="ti-gone"><ImageOff />没加载出来</span>
      ) : got && typeof got === 'object' ? (
        <img
          src={got.url}
          alt={img.note || ''}
          decoding="async"
          draggable={false}
          onLoad={onMeasure ? (e: React.SyntheticEvent<HTMLImageElement>) => {
            const el = e.currentTarget;
            if (el.naturalWidth && el.naturalHeight) onMeasure(el.naturalWidth, el.naturalHeight);
          } : undefined}
          onError={img.src ? undefined : onBroken}
        />
      ) : null}
      {more ? <span className="ti-more">+{more}</span> : null}
    </button>
  );
};

/** 复用历史图片的附件缩略图：走同一套受鉴权的 /api/images/:id 缓存池 */
export const ReuseThumbImg: React.FC<{ id: string; className?: string }> = ({ id, className = 'cp-thumb' }) => {
  const [got, , onBroken] = useImage(id, 'thumb', Boolean(id));
  if (got && typeof got === 'object') {
    return <img src={got.url} alt="" className={className} decoding="async" draggable={false} onError={onBroken} />;
  }
  return <span className="cp-ficon" aria-hidden="true"><ImageOff /></span>;
};

/** 一张受鉴权头像图片的 blob: 地址（走独立 800 槽 / 6 并发头像池，与大图隔离）和破图重拉 */
export function useShownImageUrl(id: string | undefined): [string | null, () => void] {
  const [got, , onBroken] = useImage(id, 'thumb', Boolean(id), avatarPool);
  return [got && typeof got === 'object' ? got.url : null, onBroken];
}

/** 生成灯箱原图下载文件名（清洗非法路径字符，缺说明时按短编号兜底） */
export function lightboxDownloadName(img: DrawnImage): string {
  const raw: string = (img.note || '').trim().replace(/[\\/:*?"<>|\s]+/gu, '_').replace(/^_+|_+$/gu, '');
  const stem: string = raw && raw !== '图片' && raw !== '[图片]'
    ? raw.slice(0, 64)
    : `image-${(img.id || 'photo').slice(0, 8)}`;
  return /\.(?:png|jpe?g|webp|gif|bmp|avif)$/iu.test(stem) ? stem : `${stem}.png`;
}

export interface SentImageFixedBox {
  width: number;
  height: number;
  wide?: boolean;
  contain?: boolean;
}

/** 用户消息里的图（sent），用户 11-20 选的方案 A：一张按原比例（常规横图最宽 360、竖图最宽 200；超宽横图最宽 420 且完整 contain 展示防裁白）；2、4 张两列方块；
 *  其余三列方块，超过 6 张第 6 格写 +N，点开都能翻到；支持传入 onOpen 接入外部多图相册灯箱，或传入 fixedBox 用确定像素盒消除 fit-content 容器留白与加载前塌陷 */
export const SentImages: React.FC<{
  images: DrawnImage[];
  onOpen?: (index: number) => void;
  fixedBox?: SentImageFixedBox;
  onNaturalMeasure?: (w: number, h: number) => void;
}> = ({ images, onOpen, fixedBox, onNaturalMeasure }) => {
  const [at, setAt] = useState<number | null>(null);
  const [naturalWide, setNaturalWide] = useState<boolean>(false);
  const firstKey: string = images.length === 1 ? `${images[0].id}:${images[0].src ?? ''}` : '';
  useEffect(() => {
    setNaturalWide(false);
  }, [firstKey]);
  const openIdx = (idx: number): void => {
    if (onOpen) {
      onOpen(idx);
      return;
    }
    setAt(idx);
  };
  let body: React.ReactNode;
  if (images.length === 1) {
    const one: DrawnImage = images[0];
    if (fixedBox) {
      const boxCls: string = [
        'one',
        'is-fixed',
        fixedBox.wide || naturalWide ? 'wide' : '',
        fixedBox.contain ? 'is-contain' : '',
      ].filter(Boolean).join(' ');
      body = (
        <div className="tis tis-a">
          <Tile
            img={one}
            cls={boxCls}
            style={{
              width: `${fixedBox.width}px`,
              aspectRatio: `${fixedBox.width} / ${fixedBox.height}`,
            }}
            onMeasure={(w: number, h: number) => {
              if (w / h > ULTRA_WIDE_IMAGE_RATIO) setNaturalWide(true);
              onNaturalMeasure?.(w, h);
            }}
            onOpen={() => openIdx(0)}
          />
        </div>
      );
    } else {
      const spec = singleSentImageSpec(one, naturalWide);
      body = (
        <div className="tis tis-a">
          <Tile
            img={one}
            cls={spec.wide ? 'one wide' : 'one'}
            style={{
              ...(spec.aspectRatio ? { aspectRatio: spec.aspectRatio } : {}),
              width: spec.width,
            }}
            onMeasure={(w: number, h: number) => {
              if (w / h > ULTRA_WIDE_IMAGE_RATIO) setNaturalWide(true);
              onNaturalMeasure?.(w, h);
            }}
            onOpen={() => openIdx(0)}
          />
        </div>
      );
    }
  } else {
    const shown: DrawnImage[] = images.slice(0, 6);
    body = (
      <div className={`tis tis-a grid${images.length === 2 || images.length === 4 ? ' two' : ''}`}>
        {shown.map((img: DrawnImage, i: number) => (
          <Tile key={`${img.id}-${i}`} img={img} cls="sq" onOpen={() => openIdx(i)} more={i === shown.length - 1 && images.length > 6 ? images.length - 6 : 0} />
        ))}
      </div>
    );
  }
  return (
    <>
      {body}
      {!onOpen && at !== null ? <Lightbox images={images} at={at} onAt={setAt} onClose={() => setAt(null)} /> : null}
    </>
  );
};

/** 任务推来的一张图：高 200，宽按比例（比例夹在 0.75–2.4，二维码、竖截图都不裁太多） */
const figSize = (img: TurnImage): React.CSSProperties => {
  const r: number = img.w && img.h ? Math.min(Math.max(img.w / img.h, 0.75), 2.4) : 4 / 3;
  return { width: `${Math.round(200 * r)}px`, ['--r' as string]: String(r) } as React.CSSProperties;
};

/** 任务推给用户看的图（shown）：每张带它的一句说明，排在回答下面 */
export const ShownImages: React.FC<{ images: TurnImage[] }> = ({ images }) => {
  const [at, setAt] = useState<number | null>(null);
  return (
    <>
      <div className="tis-shown">
        {images.map((img: TurnImage, i: number) => (
          <figure key={`${img.id}-${i}`} className="tis-fig">
            <Tile img={img} cls="fig" style={figSize(img)} onOpen={() => setAt(i)} />
            {img.note ? <figcaption>{img.note}</figcaption> : null}
          </figure>
        ))}
      </div>
      {at !== null ? <Lightbox images={images} at={at} onAt={setAt} onClose={() => setAt(null)} /> : null}
    </>
  );
};

/** 回答里的图解（富文本块 figure，Covey 数据约定 v65）：无 v89 交互画布源码的旧轮次或脚本回落态照此画静态 PNG。
 *  套暖石轻框并在深色主题下柔和压低白底刺眼感；多档时分段切换，支持摘录图注进笔记与点图看大图。 */
export const FigureImages: React.FC<{ caption: string; states: readonly [string, string][]; pick: number; fallbackNotice?: string }> = ({ caption, states, pick, fallbackNotice }) => {
  const excerptCtx = useContext(NoteExcerptCtx);
  const kept: number[] = states.map((_: [string, string], i: number) => i).filter((i: number) => states[i][1].startsWith('img:'));
  const shown: DrawnImage[] = kept.map((i: number): DrawnImage => {
    const [label, picture] = states[i];
    return { id: picture.slice(4), note: label ? `${label} · ${caption}` : caption };
  });
  const labels: string[] = kept.map((i: number) => states[i][0]);
  const [chosen, setAt] = useState<number>(Math.max(0, kept.indexOf(pick)));
  const [open, setOpen] = useState<number | null>(null);
  const figRef = useRef<HTMLElement>(null);
  const [ref, near] = useNear<HTMLButtonElement>();
  const at: number = Math.min(chosen, Math.max(0, shown.length - 1)); // 快照里少了几档时不越界
  const img: DrawnImage | undefined = shown[at];
  const [got, again, onBroken] = useImage(img?.id, 'full', near && !!img);
  if (!img) return <p className="mdf-cap">{caption}</p>;
  return (
    <figure ref={figRef} className="mdf mdf-legacy" data-testid="legacy-figure">
      <div className="mdf-legacy-hd">
        <figcaption className="mdf-legacy-cap" title={caption}>{caption}</figcaption>
        {excerptCtx ? (
          <button
            type="button"
            className="cv-canvas-btn"
            data-note-ui="1"
            title="摘录图解说明到笔记"
            onClick={() => {
              const meta = extractTurnContextFromElement(figRef.current);
              excerptCtx.onExcerpt({ text: `【图解】${caption}`, ...meta, heading: caption, kind: 'paragraph' });
            }}
          >
            <BookmarkPlus aria-hidden="true" />
            <span>摘录</span>
          </button>
        ) : null}
      </div>
      <div className="mdf-legacy-body">
        {shown.length > 1 ? (
          <div className="mdf-seg" role="tablist" aria-label="切换图解">
            {labels.map((label: string, i: number) => (
              <button key={i} type="button" role="tab" aria-selected={i === at} className={i === at ? 'on' : undefined} onClick={() => setAt(i)}>
                {label}
              </button>
            ))}
          </div>
        ) : null}
        <button ref={ref} type="button" className="mdf-img" onClick={() => { if (notLoaded(got)) again(); setOpen(at); }}
          aria-label={`看大图：${img.note}`} title={notLoaded(got) ? '没加载出来，点开再试' : undefined}>
          {got === 'gone' ? <Gone /> : notLoaded(got) ? (
            <span className="ti-gone"><ImageOff />没加载出来</span>
          ) : got && typeof got === 'object' ? (
            <img src={got.url} alt={caption} decoding="async" draggable={false} onError={onBroken} />
          ) : <span className="mdf-wait" />}
        </button>
      </div>
      {fallbackNotice ? <div className="cv-canvas-note">{fallbackNotice}</div> : null}
      {open !== null ? (
        <Lightbox images={shown} at={Math.min(open, shown.length - 1)} onAt={(i: number) => { setOpen(i); setAt(i); }} onClose={() => setOpen(null)} />
      ) : null}
    </figure>
  );
};

/** 看大图：全屏遮罩，左右切换（← → 键、两侧按钮、下方缩略条、手机上左右滑），Esc 或点空白处关；
 *  能放大/缩小/旋转 90°/1:1 重置/一键下载原图（ZoomStage）：手机双指捏合、双击，电脑双击、滚轮，底部工具栏，键盘 + - 0 R；放大后拖着看 */
export const Lightbox: React.FC<{
  images: DrawnImage[];
  at: number;
  onAt: (i: number) => void;
  onClose: () => void;
}> = ({ images, at, onAt, onClose }) => {
  const safeAt: number = images.length ? Math.max(0, Math.min(at, images.length - 1)) : 0;
  const img: DrawnImage | undefined = images[safeAt];
  const n: number = images.length;
  const dialogRef = useRef<HTMLDivElement>(null);
  const [fetched, again] = useImage(img && !img.gone && !img.src && img.id ? img.id : undefined, 'full', Boolean(img && !img.src && img.id));
  const [thumbFallback] = useImage(img && !img.gone && !img.src && img.id ? img.id : undefined, 'thumb', Boolean(img && !img.src && img.id && !fetched));
  const got: Got | null = !img
    ? 'gone'
    : img.src
      ? { url: img.src }
      : !img.id
        ? null
        : (fetched ?? (thumbFallback && typeof thumbFallback === 'object' ? thumbFallback : null));
  const gone: boolean = got === 'gone';
  const zoom = useRef<ZoomHandle>(null);
  const stripRef = useRef<HTMLDivElement>(null);
  const [big, setBig] = useState<boolean>(false);
  const [scale, setScale] = useState<number>(1);
  const [rotation, setRotation] = useState<number>(0);
  const go = useCallback((d: number) => {
    if (n <= 1) return;
    onAt((safeAt + d + n) % n);
  }, [safeAt, n, onAt]);
  const resetView = useCallback((): void => {
    zoom.current?.reset();
    setRotation(0);
  }, []);
  const rotateCw = useCallback((): void => {
    setRotation((r: number) => (r + 90) % 360);
  }, []);
  useEffect(() => {
    setBig(false);
    setScale(1);
    setRotation(0);
  }, [safeAt, img?.id]);
  useEffect(() => {
    if (n <= 1) return;
    stripRef.current?.querySelector<HTMLElement>('button.on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [safeAt, n]);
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
        go(-1);
      } else if (e.key === 'ArrowRight' && n > 1) {
        e.preventDefault();
        e.stopPropagation();
        go(1);
      } else if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoom.current?.zoomBy(1.5);
      } else if (e.key === '-' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoom.current?.zoomBy(1 / 1.5);
      } else if (e.key === '0' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        resetView();
      } else if ((e.key === 'r' || e.key === 'R') && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        rotateCw();
      }
    };
    window.addEventListener('keydown', key, true);
    return () => window.removeEventListener('keydown', key, true);
  }, [go, n, onClose, resetView, rotateCw]);
  if (!img) return null;
  const hasBlob = Boolean(got && typeof got === 'object');
  const blobUrl = got && typeof got === 'object' ? got.url : '';
  const downloadName = lightboxDownloadName(img);
  const canReset = big || rotation !== 0;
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
          className={n > 1 ? 'lbx has-strip' : 'lbx'}
          aria-label="看大图"
          data-testid="image-lightbox"
          onClick={() => { if (!big) onClose(); }}
        >
      <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <span className="lbx-n" data-testid="lbx-counter">{n > 1 ? `${safeAt + 1} / ${n}` : ''}</span>
        <span className="lbx-note">{img.note || (img.w && img.h ? `${img.w} × ${img.h}` : '')}</span>
        {hasBlob ? (
          <a className="lbx-btn" href={blobUrl} target="_blank" rel="noreferrer" title="新标签页打开" aria-label="新标签页打开">
            <ExternalLink />
          </a>
        ) : null}
        <button type="button" className="lbx-btn" onClick={onClose} title="关闭（Esc）" aria-label="关闭">
          <X />
        </button>
      </div>
      {hasBlob ? (
        <ZoomStage
          ref={zoom}
          src={blobUrl}
          alt={img.note || ''}
          resetKey={`${img.id}-${safeAt}`}
          rotation={rotation}
          onBackdrop={onClose}
          onSwipe={n > 1 ? go : undefined}
          onZoomed={setBig}
          onScaleChange={setScale}
        />
      ) : (
        <div className="lbx-stage">
          {gone ? (
            <span className="lbx-gone" onClick={(e: React.MouseEvent) => e.stopPropagation()}><ImageOff />这张图已过期，网页上只留 90 天；原应用里还能看</span>
          ) : notLoaded(got) ? (
            <span className="lbx-gone" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
              <ImageOff />{got === 'missing' ? '网页上暂时没有这张图，原应用里能看' : '没加载出来，可能是网络慢'}
              <button type="button" className="lbx-again" onClick={again}><RotateCw />再试一次</button>
            </span>
          ) : (
            <span className="lbx-gone">加载中…</span>
          )}
        </div>
      )}
      {n > 1 ? (
        <>
          <button type="button" className="lbx-nav l" data-testid="lbx-prev" onClick={(e: React.MouseEvent) => { e.stopPropagation(); go(-1); }} aria-label="上一张"><ChevronLeft /></button>
          <button type="button" className="lbx-nav r" data-testid="lbx-next" onClick={(e: React.MouseEvent) => { e.stopPropagation(); go(1); }} aria-label="下一张"><ChevronRight /></button>
        </>
      ) : null}
      <div className="lbx-foot" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        {hasBlob ? (
          <div className="lbx-tools" role="toolbar" aria-label="图片操作" data-testid="lbx-tools">
            <button
              type="button"
              className="lbx-btn"
              data-testid="lbx-zoom-out"
              disabled={scale <= 1.01}
              onClick={() => zoom.current?.zoomBy(1 / 1.5)}
              title="缩小（-）"
              aria-label="缩小"
            >
              <ZoomOut />
            </button>
            <button
              type="button"
              className="lbx-btn"
              data-testid="lbx-zoom-in"
              disabled={scale >= 4.95}
              onClick={() => zoom.current?.zoomBy(1.5)}
              title="放大（+）"
              aria-label="放大"
            >
              <ZoomIn />
            </button>
            <button
              type="button"
              className="lbx-btn lbx-btn-txt"
              data-testid="lbx-reset"
              disabled={!canReset}
              onClick={resetView}
              title="重置为 1:1（0）"
              aria-label="重置 1:1"
            >
              1:1
            </button>
            <button
              type="button"
              className="lbx-btn"
              data-testid="lbx-rotate"
              onClick={rotateCw}
              title="顺时针旋转 90°（R）"
              aria-label="旋转 90 度"
            >
              <RotateCw />
            </button>
            <a
              className="lbx-btn"
              data-testid="lbx-download"
              href={blobUrl}
              download={downloadName}
              title="下载原图"
              aria-label="下载原图"
            >
              <Download />
            </a>
          </div>
        ) : null}
        {n > 1 ? (
          <div ref={stripRef} className="lbx-strip">
            {images.map((x: DrawnImage, i: number) => (
              <button type="button" key={`${x.id || 'wait'}-${i}`} className={i === safeAt ? 'on' : ''} onClick={() => onAt(i)} aria-label={`第 ${i + 1} 张`}>
                <StripThumb img={x} active={Math.abs(i - safeAt) <= 6} />
              </button>
            ))}
          </div>
        ) : null}
      </div>
        </DialogFullscreenContent>
      </Dialog>
    </>
  );
};

const StripThumb: React.FC<{ img: DrawnImage; active: boolean }> = ({ img, active }) => {
  const hasId: boolean = Boolean(img.id);
  const [fetched, , onBroken] = useImage(img.gone || img.src || !hasId ? undefined : img.id, 'thumb', active && !img.src && hasId);
  const got: Got | null = img.src ? { url: img.src } : !hasId ? null : fetched;
  if (got && typeof got === 'object') {
    return <img src={got.url} alt="" draggable={false} onError={img.src ? undefined : onBroken} />;
  }
  const failed: boolean = Boolean(img.gone) || (hasId && (got === 'gone' || notLoaded(got)));
  if (failed) {
    return <ImageOff aria-hidden="true" />;
  }
  return <span className="lbx-thumb-skel" data-testid="lbx-thumb-skel" aria-hidden="true" />;
};
