/**
 * 网页的版本：认出没刷新的旧页面。
 *
 * 构建时往页面里写一个 `<meta name="covey-web-build" content="<构建时刻，毫秒>">`（vite.config.ts、vite.selfhost.config.ts）。
 * 服务端读它自己带的那份 index.html 得到同一个数，快照和发件的响应都带在 `X-Covey-Web-Build` 头里；页面拿自己页面里的数和它比，
 * 服务端的更新，就是发版之前打开、一直没刷新的旧页面（飞书里的「工作台」标签能开一整天）。旧页面照它那一版的规则算话交给谁，
 * 修过的串台会在它上面再出现：所以页面认出来就换新（切走时自动刷新），旧页面发来的话服务端也拦下、说清楚。
 *
 * 纯函数，页面和服务端共用；没有这个标记的页面（开发环境、加这个标记之前的构建）都当 0，不比。
 */
export const WEB_BUILD_META = 'covey-web-build';
/**
 * v92：构建这一版网页的核心提交（web_rev）。部署脚本在构建前把它写进 shared/build-meta.json（WEB_REV_FILE，不进仓库），构建插件照它
 * 往页面里再写一个 `<meta name="covey-web-rev" content="<提交号>">`；服务端从同一份 index.html 读出来，在 /sync 的应答里告诉 Covey，
 * Covey 拿它和自己跑的核心比，认出 Bridge 升了、网页没跟上（core/delivery_pipeline.py）。没有这个文件的构建（开发环境、本地构建）不写。
 */
export const WEB_REV_META = 'covey-web-rev';
export const WEB_REV_FILE = 'shared/build-meta.json';
export const WEB_BUILD_HEADER = 'X-Covey-Web-Build';
/** 旧页面发来的话被拦下时写给用户的 */
export const STALE_WORDS = '网页已经发了新版本，这一页还是旧的：这句没有发出，刷新页面后再发一次';

const BUILD_RE = /^\d{10,16}$/u;

/** 头、字段或 meta 里的构建时刻：毫秒数（数字或数字串），别的都是 0 */
export function buildOf(v: unknown): number {
  const s: unknown = Array.isArray(v) ? v[0] : v;
  if (typeof s === 'number') return Number.isSafeInteger(s) && s > 0 ? s : 0;
  if (typeof s !== 'string' || !BUILD_RE.test(s.trim())) return 0;
  return Number(s.trim());
}

/** 页面里写的构建时刻：找 name 是 covey-web-build 的 meta（压缩过的 HTML 可以不带引号、属性先后不论），读它的 content */
export function buildOfHtml(html: string): number {
  for (const m of html.matchAll(/<meta\b[^>]*>/giu)) {
    const tag: string = m[0];
    if (!new RegExp(`\\bname\\s*=\\s*["']?${WEB_BUILD_META}["'\\s/>]`, 'iu').test(tag)) continue;
    const c: RegExpExecArray | null = /\bcontent\s*=\s*["']?(\d{10,16})(?=["'\s/>])/iu.exec(tag);
    return c ? buildOf(c[1]) : 0;
  }
  return 0;
}

/** 这一页比服务端带的旧：两边都认得、服务端的更新。服务端的旧（发版时新旧实例并存一会儿）不算 */
export const behind = (page: number, served: number): boolean => page > 0 && served > page;

/** 发件时服务端看页面带来的构建时刻（请求头）：比自己带的旧就拦，返回写给用户的原因；不拦是空串 */
export const staleRefusal = (header: unknown, served: number): string => (behind(buildOf(header), served) ? STALE_WORDS : '');

const REV_RE = /^[0-9a-f]{7,40}$/u;

/** 提交号：7 到 40 位十六进制（大写转小写），别的都是空串 */
export function revOf(v: unknown): string {
  const s: string = typeof v === 'string' ? v.trim().toLowerCase() : '';
  return REV_RE.test(s) ? s : '';
}

/** 页面里写的构建提交：找 name 是 covey-web-rev 的 meta，读它的 content；没有就是空串 */
export function revOfHtml(html: string): string {
  for (const m of html.matchAll(/<meta\b[^>]*>/giu)) {
    const tag: string = m[0];
    if (!new RegExp(`\\bname\\s*=\\s*["']?${WEB_REV_META}["'\\s/>]`, 'iu').test(tag)) continue;
    const c: RegExpExecArray | null = /\bcontent\s*=\s*["']?([0-9a-fA-F]{7,40})(?=["'\s/>])/iu.exec(tag);
    return c ? revOf(c[1]) : '';
  }
  return '';
}
