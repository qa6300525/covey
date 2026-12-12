/* 结构上没变的对象沿用上一次的（T1081）：大厅每次重算都给每一轮新建一个对象（{ ...turn, room_at }），memo 的行组件因此每 2 秒全部重画。
 * 按 key 找上一次的同一项，浅比较各字段都一样（=== ）就沿用它。纯函数，单测在 scripts/feed-page.test.mjs。 */

/** 有限深度的相等：depth 层以内数组逐项、普通对象逐字段比，再往下只认 ===（大厅每轮新建的 targets、routeView 这类小数组小对象） */
export function equalTo(a: unknown, b: unknown, depth: number): boolean {
  if (a === b) return true;
  if (depth <= 0 || !a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) if (!equalTo(a[i], b[i], depth - 1)) return false;
    return true;
  }
  if (Array.isArray(b) || Object.getPrototypeOf(a) !== Object.prototype || Object.getPrototypeOf(b) !== Object.prototype) return false;
  const ka: string[] = Object.keys(a);
  if (ka.length !== Object.keys(b).length) return false;
  const ra = a as Record<string, unknown>;
  const rb = b as Record<string, unknown>;
  for (const k of ka) if (!Object.prototype.hasOwnProperty.call(b, k) || !equalTo(ra[k], rb[k], depth - 1)) return false;
  return true;
}

/** 两个对象的自有字段逐个 === */
export function shallowEqual(a: object, b: object): boolean {
  if (a === b) return true;
  const ka: string[] = Object.keys(a);
  const kb: string[] = Object.keys(b);
  if (ka.length !== kb.length) return false;
  const ra = a as Record<string, unknown>;
  const rb = b as Record<string, unknown>;
  for (const k of ka) if (!Object.prototype.hasOwnProperty.call(b, k) || ra[k] !== rb[k]) return false;
  return true;
}

/** next 里每一项：上一次（prev）有同 key 且相等（depth 层，默认 1 层就是浅相等）的就换成上一次的那个对象；整份都一样时返回 prev 本身 */
export function stableList<T extends object>(prev: readonly T[] | null | undefined, next: T[], keyOf: (x: T) => string, depth = 1): T[] {
  if (!prev || !prev.length) return next;
  const old = new Map<string, T>();
  for (const x of prev) old.set(keyOf(x), x);
  let same: boolean = prev.length === next.length;
  const out: T[] = next.map((x: T, i: number) => {
    const was: T | undefined = old.get(keyOf(x));
    const keep: T = was && equalTo(was, x, depth) ? was : x;
    if (same && keep !== prev[i]) same = false;
    return keep;
  });
  return same ? (prev as T[]) : out;
}
