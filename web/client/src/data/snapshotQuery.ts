/* 快照请求带什么参数（T1081 二期，契约 K1、K1b、K7）：纯函数，单测在 scripts/snapshot-merge.test.mjs（强制防脱节：一期 compact=1 没接通过）。
 * - pinc=1：页面会并专项增量；compact=1：专项不带 memory、library 正文（进专项页另取 /api/projects/:key），只带条数；
 * - 增量（带 since）时再带 rev（上一份的 data_rev，空串也带：没变时只回 unchanged）、khash、qhash（话题 key 集合和开着的问题的哈希，
 *   没变时服务端不再带 keys、questions 两大块）。旧服务端不认这些参数，照旧回整份。 */
export interface SnapshotAsk {
  rev?: string | null;
  khash?: string | null;
  qhash?: string | null;
}

export function snapshotQuery(since: string | null, o: SnapshotAsk = {}): Record<string, string | number> {
  const p: Record<string, string | number> = { pinc: 1, compact: 1 };
  if (!since) return p;
  p.since = since;
  p.rev = o.rev ?? '';
  p.khash = o.khash ?? '';
  p.qhash = o.qhash ?? '';
  return p;
}
