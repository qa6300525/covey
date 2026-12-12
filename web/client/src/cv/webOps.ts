/** 这个 Covey 认不认某个网页操作（数据约定 v34 的 settings.ops；T1171 从 v34.ts 拆出，纯函数，单测在 scripts/v34.test.mjs）。 */

/** 这个 Covey 认这个操作吗（v34 settings.ops）；旧 Covey 不推 ops，新按钮一律不画，照旧只读 */
export const canDo = (ops: readonly string[] | null | undefined, kind: string): boolean => Array.isArray(ops) && ops.includes(kind);
