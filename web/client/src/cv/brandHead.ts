// 运行时浏览器标签图标与标题守卫：对抗妙搭 client-toolkit 的 useAppInfo() 异步把 link[rel~='icon'] 与 document.title 覆写为平台旧信息。
import { APP_FULL_NAME } from '../../../shared/brand';

export interface FaviconSpec {
  rel: 'icon';
  type: string;
  href: string;
  sizes?: string;
}

/** 归一化静态资源路径前缀：根路径 "/" 或空返回 ""，子路径 "/app/<id>/" 返回 "/app/<id>" */
export function normalizeFaviconBase(basePath?: string | null): string {
  if (typeof basePath !== 'string') return '';
  const trimmed = basePath.trim().replace(/\/+$/u, '');
  if (!trimmed || !trimmed.startsWith('/')) return '';
  return trimmed;
}

/** 生成 Covey 浏览器标签图标列表（与 Mac Dock / PWA 同源） */
export function coveyFaviconSpecs(basePath?: string | null): FaviconSpec[] {
  const base = normalizeFaviconBase(basePath);
  return [
    { rel: 'icon', type: 'image/svg+xml', href: `${base}/favicon.svg` },
    { rel: 'icon', type: 'image/png', sizes: '192x192', href: `${base}/icon-192.png` },
  ];
}

interface MinimalLink {
  getAttribute(name: string): string | null;
  setAttribute(name: string, value: string): void;
  remove(): void;
}

interface MinimalHead {
  querySelectorAll(selector: string): Iterable<MinimalLink>;
  appendChild(node: MinimalLink): unknown;
}

interface MinimalDocument {
  head: MinimalHead | null;
  title: string;
  createElement(tag: 'link'): MinimalLink;
}

/** 幂等同步 <head> 中的 link[rel~='icon']：完全一致时不触碰 DOM，被改写或缺失时还原为 Covey 图标 */
export function syncCoveyFavicons(doc: MinimalDocument, basePath?: string | null): boolean {
  const head = doc.head;
  if (!head) return false;
  const specs = coveyFaviconSpecs(basePath);
  const existing = Array.from(head.querySelectorAll("link[rel~='icon']"));
  const matches =
    existing.length === specs.length &&
    specs.every((spec, idx) => {
      const el = existing[idx];
      return (
        el.getAttribute('rel') === spec.rel &&
        el.getAttribute('type') === spec.type &&
        el.getAttribute('href') === spec.href &&
        (el.getAttribute('sizes') ?? '') === (spec.sizes ?? '')
      );
    });
  if (matches) return false;

  for (const el of existing) {
    el.remove();
  }
  for (const spec of specs) {
    const link = doc.createElement('link');
    link.setAttribute('rel', spec.rel);
    link.setAttribute('type', spec.type);
    if (spec.sizes) link.setAttribute('sizes', spec.sizes);
    link.setAttribute('href', spec.href);
    head.appendChild(link);
  }
  return true;
}

let expectedDocTitle = APP_FULL_NAME;

/** 记录并设置当前页面的期望标题，防止妙搭 useAppInfo 异步回写旧应用名 */
export function setCoveyDocTitle(title: string): void {
  expectedDocTitle = title || APP_FULL_NAME;
  if (typeof document !== 'undefined' && document.title !== expectedDocTitle) {
    document.title = expectedDocTitle;
  }
}

/** 在妙搭端启动时安装守卫：首屏立即同步 favicon，并持续拦截 useAppInfo 对 favicon/title 的覆写 */
export function installCoveyBrandHeadGuard(basePath?: string | null): () => void {
  if (typeof document === 'undefined' || !document.head) return () => {};

  let syncing = false;
  const enforce = (): void => {
    if (syncing) return;
    syncing = true;
    try {
      syncCoveyFavicons(document as unknown as MinimalDocument, basePath);
      if (document.title !== expectedDocTitle) {
        document.title = expectedDocTitle;
      }
    } finally {
      syncing = false;
    }
  };

  enforce();

  let observer: MutationObserver | null = null;
  if (typeof MutationObserver !== 'undefined') {
    observer = new MutationObserver(() => {
      enforce();
    });
    observer.observe(document.head, {
      childList: true,
      subtree: true,
      attributes: true,
      characterData: true,
      attributeFilter: ['href', 'rel', 'type', 'sizes'],
    });
  }

  const onMetaChanged = (): void => {
    queueMicrotask(enforce);
  };
  if (typeof window !== 'undefined') {
    window.addEventListener('MiaoDaMetaInfoChanged', onMetaChanged);
  }

  return () => {
    observer?.disconnect();
    if (typeof window !== 'undefined') {
      window.removeEventListener('MiaoDaMetaInfoChanged', onMetaChanged);
    }
  };
}
