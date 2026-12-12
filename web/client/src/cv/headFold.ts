/**
 * 电脑话题页头里会被收进「⋯」的次要操作：宽度分档只写在 desktop-v3.css 的容器查询里一处，
 * 「⋯」打开时用 foldedIn 读页头上带 data-fold 的元素此刻画没画出来，两边不会对不上。
 */

/** 按先收起的在前：在飞书打开、在专项里看、置顶、上下文用量、进度与产物 */
export const HEAD_FOLDS = ['chat', 'proj', 'pin', 'sess', 'drawer'] as const;
export type HeadFold = (typeof HEAD_FOLDS)[number];

const isFold = (v: string | undefined): v is HeadFold => (HEAD_FOLDS as readonly string[]).includes(v ?? '');

/** 页头里此刻没画出来（被容器查询收起）的次要操作 */
export function foldedIn(box: ParentNode | null | undefined): ReadonlySet<HeadFold> {
  const out = new Set<HeadFold>();
  if (!box) return out;
  for (const el of Array.from(box.querySelectorAll<HTMLElement>('[data-fold]'))) {
    const key: string | undefined = el.dataset.fold;
    if (isFold(key) && el.getClientRects().length === 0) out.add(key);
  }
  return out;
}

/**
 * 「⋯」开着时主区宽度变了（拉窗口、浏览器缩放；拖笔记栏要先按下鼠标，菜单已经收起），页头放回或收起几颗：
 * 跟着重读 foldedIn，菜单列表不停在打开那一刻。
 * 看的是页头右侧那一组（box）：有颗按钮放回或收起，它的宽度就变；收起的集合没变不回调，菜单不跟着每帧重画。返回停止观察。
 */
export function watchFolds(box: Element | null | undefined, onChange: (next: ReadonlySet<HeadFold>) => void): () => void {
  if (!box || typeof ResizeObserver === 'undefined') return () => undefined;
  const sig = (set: ReadonlySet<HeadFold>): string => HEAD_FOLDS.filter((k: HeadFold) => set.has(k)).join(',');
  let last: string = sig(foldedIn(box));
  const ro = new ResizeObserver(() => {
    const next: ReadonlySet<HeadFold> = foldedIn(box);
    const now: string = sig(next);
    if (now === last) return;
    last = now;
    onChange(next);
  });
  ro.observe(box);
  return () => ro.disconnect();
}
