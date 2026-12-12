/* 快照是不是精简版（compact=1，T1081 二期）：专项的 memory、library 没下发，进专项页另取 /api/projects/:key。
 * 可订阅（T1089 验收的回归 A）：以前是 use-workbench.ts 里的模块变量，专项页读它不会因为它变了而重画。冷启直接落在专项页、
 * 首份线上快照和本地缓存一样（react-query 沿用旧对象，页面不重画）时，右栏的记忆和文件一直空着。
 * 现在置位时通知订阅的组件（hooks/use-workbench.ts 的 useCompactSnap）；本地缓存的快照本身就是精简版时，入口读缓存那一刻就置位。
 * 只会从 false 变 true：同一个服务端不会先给精简版再给完整版。纯函数，单测在 scripts/sensitivity.test.mjs */
let compact = false;
const subs = new Set<() => void>();

export const isCompactSnap = (): boolean => compact;

/** 快照是精简版：第一次置位时通知订阅的组件，之后再调不通知 */
export function markCompactSnap(): void {
  if (compact) return;
  compact = true;
  for (const f of [...subs]) f();
}

export function subscribeCompactSnap(f: () => void): () => void {
  subs.add(f);
  return () => {
    subs.delete(f);
  };
}
