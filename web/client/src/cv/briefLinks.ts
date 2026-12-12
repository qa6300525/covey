/* 简报里“话题和话题之间的联系”（T971，用户 11-29 选的：行内标因果 + 点话题看上下游 + 可切换的竖向脉络）。
 * 只从简报的数据（briefData.ts briefOf：检查表条目的 needs、反查的 rev、话题交付哪些条目 deliver、话题挂在哪些动作 byTopic）现算，
 * 不碰页面。页面上一律写条目名、动作名和 T 号，不露 c6、a1 这类编号。单测在 scripts/brief-one.test.mjs。 */
import type { ChecklistItem, SnapshotTopic } from '@shared/api.interface';
import { ACT_WORD, ITEM_WORD, edgeOn, isDoing, itemKind, itemName, itemTitled, topicRefs, type ActState, type ActionView, type Brief, type GEdge, type ItemKind, type Trace } from './briefData';
import { byId, cut, isMet } from './progressData';

const uniq = <T>(list: readonly T[]): T[] => [...new Set(list)];

/** 一个条目的直接前置（检查表里有的、不是它自己） */
const needsOf = (b: Brief, id: string): string[] => (b.ctx.items.get(id)?.needs ?? []).filter((n: string) => b.ctx.items.has(n) && n !== id);
/** 一个条目直接解锁的（谁的前置里有它） */
const unlocksOf = (b: Brief, id: string): string[] => b.ctx.rev.get(id) ?? [];
const met = (b: Brief, id: string): boolean => isMet(b.ctx.items.get(id)?.state);
/** 「条目名」：界面上提到条目都用它，太长截断 */
export const quoteItem = (b: Brief, id: string, n = 14): string => {
  const it: ChecklistItem | undefined = b.ctx.items.get(id);
  return `「${cut(it ? itemName(it) : '另一项', n)}」`;
};

/** 从 start 一路走 next 能到的，不含 skip（成环不死循环） */
function closure(start: readonly string[], next: (c: string) => readonly string[], skip: ReadonlySet<string>): Set<string> {
  const seen = new Set<string>();
  const todo: string[] = [...start];
  while (todo.length) {
    const c = todo.pop() as string;
    for (const x of next(c)) {
      if (!seen.has(x) && !skip.has(x)) {
        seen.add(x);
        todo.push(x);
      }
    }
  }
  return seen;
}

/* ---- 行内的一句灰字：前置齐没齐、挡住后面几项 ---- */
/** 一组条目（一行对应的：一个条目、一个话题交付的、一个动作里的）和组外的先后关系，一句人话；没有先后关系的返回空串。
 *  doing：这一行已经在做了（在跑的话题），前置没齐时不说“完成后可开始”，说“前置还没满足”。
 *  这组都满足了不再说（做完的不用提醒解锁了谁）。 */
export function hintOf(b: Brief, ids: readonly string[], doing = false): string {
  const self = new Set<string>(ids.filter((id: string) => b.ctx.items.has(id)));
  if (!self.size || [...self].every((id: string) => met(b, id))) return '';
  const ups: string[] = uniq([...self].flatMap((id: string) => needsOf(b, id))).filter((x: string) => !self.has(x)).sort(byId);
  const downs: string[] = uniq([...self].flatMap((id: string) => unlocksOf(b, id))).filter((x: string) => !self.has(x)).sort(byId);
  const parts: string[] = [];
  if (ups.length) {
    const wait: string[] = ups.filter((x: string) => !met(b, x));
    const more: string = wait.length > 1 ? ` 等 ${wait.length} 项` : '';
    parts.push(!wait.length ? '前置已齐' : doing ? `前置${quoteItem(b, wait[0])}${more}未满足` : `等待${quoteItem(b, wait[0])}${more}做完`);
  }
  const blocked: string[] = downs.filter((x: string) => !met(b, x));
  if (blocked.length) parts.push(blocked.length === 1 ? `做完将解锁${quoteItem(b, blocked[0])}` : `挡住后面 ${blocked.length} 项`);
  return parts.join(' · ');
}
/** 一个话题那一行的灰字：它交付的条目和别的条目的先后关系 */
export const topicHint = (b: Brief, key: string, doing = false): string => hintOf(b, b.deliver.get(key) ?? [], doing);
/** 一个动作那一行的灰字：动作里的条目和动作外的先后关系 */
export const actionHint = (b: Brief, v: ActionView): string => hintOf(b, v.action.items);

/* ---- 上下游抽屉：上游前置 → 当前交付 → 下游解锁 ---- */
export type Focus = { topic: string } | { item: string };
export interface FlowItem {
  id: string;
  name: string;
  kind: ItemKind;
  /** 满足、没满足、等你、卡住、不做了 */
  word: string;
  /** 交付、参与它的话题（网页上找得到的） */
  topics: SnapshotTopic[];
  /** 还没满足时的缺口（负责人写的） */
  gap: string;
  /** 完整的完成标准；titled 为假时名字是从它截出来的，界面另起一行给全文 */
  criterion: string;
  titled: boolean;
}
export interface Flow {
  /** 看的是哪个话题；看条目时空 */
  topic?: SnapshotTopic;
  /** 看的是哪个条目；看话题时空 */
  item?: FlowItem;
  /** 当前交付：话题交付的条目，或者条目自己 */
  self: FlowItem[];
  up: FlowItem[];
  /** 再往前还有几项（前置的前置） */
  upMore: number;
  down: FlowItem[];
  /** 再往后还有几项 */
  downMore: number;
  /** 挂在哪些动作上：动作名和状态词 */
  acts: { title: string; word: string; state: ActState }[];
}

/** 负责人写的话里偶尔带条目编号（c3）：换成「条目名」，界面上不露编号 */
const withNames = (b: Brief, text: string): string =>
  text.replace(/\bc\d+\b/gu, (m: string) => { const x = b.ctx.items.get(m); return x ? `「${itemName(x)}」` : m; });

export function flowItem(b: Brief, id: string): FlowItem {
  const it = b.ctx.items.get(id) as ChecklistItem;
  const kind: ItemKind = itemKind(it);
  const topics: SnapshotTopic[] = uniq(topicRefs(it).map(b.ctx.keyOf)).map((k: string) => b.ctx.topics.get(k)).filter((t): t is SnapshotTopic => !!t);
  return { id, name: itemName(it), kind, word: ITEM_WORD[kind], topics, gap: isMet(it.state) ? '' : withNames(b, (it.gap ?? '').trim()), criterion: (it.criterion || '').trim(), titled: itemTitled(it) };
}

export function flowOf(b: Brief, focus: Focus): Flow {
  const isTopic: boolean = 'topic' in focus;
  const selfIds: string[] = isTopic ? (b.deliver.get((focus as { topic: string }).topic) ?? []).filter((c: string) => b.ctx.items.has(c))
    : b.ctx.items.has((focus as { item: string }).item) ? [(focus as { item: string }).item] : [];
  const self = new Set<string>(selfIds);
  const up: string[] = uniq(selfIds.flatMap((c: string) => needsOf(b, c))).filter((x: string) => !self.has(x)).sort(byId);
  const down: string[] = uniq(selfIds.flatMap((c: string) => unlocksOf(b, c))).filter((x: string) => !self.has(x)).sort(byId);
  const upAll: Set<string> = closure(selfIds, (c: string) => needsOf(b, c), self);
  const downAll: Set<string> = closure(selfIds, (c: string) => unlocksOf(b, c), self);
  const actViews: ActionView[] = isTopic
    ? uniq([...(b.byTopic.get((focus as { topic: string }).topic) ?? []), ...b.actions.filter((v: ActionView) => v.action.items.some((c: string) => self.has(c)))])
    : b.actions.filter((v: ActionView) => v.action.items.some((c: string) => self.has(c)));
  return {
    topic: isTopic ? b.ctx.topics.get((focus as { topic: string }).topic) : undefined,
    item: !isTopic && selfIds.length ? flowItem(b, selfIds[0]) : undefined,
    self: selfIds.sort(byId).map((c: string) => flowItem(b, c)),
    up: up.map((c: string) => flowItem(b, c)),
    upMore: Math.max(0, upAll.size - up.length),
    down: down.map((c: string) => flowItem(b, c)),
    downMore: Math.max(0, downAll.size - down.length),
    acts: actViews.sort((x: ActionView, y: ActionView) => x.n - y.n).map((v: ActionView) => ({ title: v.action.title, word: ACT_WORD[v.state], state: v.state })),
  };
}

/* ---- 竖向脉络：有先后关系的条目按深度从上往下一层一层排，没有先后关系的按动作归组放在下面 ---- */
interface FlowLayer {
  /** 第几层（0 是最上面：没有前置的） */
  depth: number;
  ids: string[];
}
interface FlowGroup {
  /** 动作名；没挂动作的是“没挂动作” */
  title: string;
  ids: string[];
}
interface FlowMap {
  layers: FlowLayer[];
  edges: GEdge[];
  /** 没有先后关系的条目，按动作归组 */
  loose: FlowGroup[];
  /** 有没有先后关系：一条都没有时只按动作分组列，并说一句 */
  linked: boolean;
}

export function flowMap(b: Brief): FlowMap {
  const ids: string[] = [...b.ctx.items.keys()];
  const edges: GEdge[] = [];
  for (const c of ids) for (const n of needsOf(b, c)) edges.push({ from: n, to: c });
  const linked = new Set<string>(edges.flatMap((e: GEdge) => [e.from, e.to]));
  // 深度：最长的前置链。正在算的又被走到就是成环，当 0，不再往下走（同 briefData.ts graphOf）
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const dep = (c: string): number => {
    const known: number | undefined = depth.get(c);
    if (known !== undefined) return known;
    if (visiting.has(c)) return 0;
    visiting.add(c);
    const d: number = Math.max(0, ...needsOf(b, c).map((n: string) => dep(n) + 1));
    visiting.delete(c);
    depth.set(c, d);
    return d;
  };
  // 同一层里按所在动作的先后、再按条目先后排；动作外的排后面
  const actOf = (c: string): number => b.actions.find((v: ActionView) => v.action.items.includes(c))?.n ?? Number.MAX_SAFE_INTEGER;
  const order = (x: string, y: string): number => actOf(x) - actOf(y) || byId(x, y);
  const byDepth = new Map<number, string[]>();
  for (const c of ids.filter((x: string) => linked.has(x))) {
    const d: number = dep(c);
    byDepth.set(d, [...(byDepth.get(d) ?? []), c]);
  }
  const layers: FlowLayer[] = [...byDepth.entries()].sort(([x], [y]) => x - y).map(([d, cs]) => ({ depth: d, ids: cs.sort(order) }));
  const rest: string[] = ids.filter((x: string) => !linked.has(x));
  const loose: FlowGroup[] = [];
  for (const v of b.actions) {
    const cs: string[] = rest.filter((c: string) => v.action.items.includes(c) && !loose.some((g: FlowGroup) => g.ids.includes(c))).sort(byId);
    if (cs.length) loose.push({ title: v.action.title, ids: cs });
  }
  const left: string[] = rest.filter((c: string) => !loose.some((g: FlowGroup) => g.ids.includes(c))).sort(byId);
  if (left.length) loose.push({ title: '没挂动作', ids: left });
  return { layers, edges, loose, linked: edges.length > 0 };
}

/** 选中（悬停或点选）一个条目时要亮的整条主线：它自己、一路往前的前置、一路往后被它解锁的 */
export function chainOf(b: Brief, id: string): Trace {
  const self = new Set<string>([id]);
  return {
    self,
    up: closure([id], (c: string) => needsOf(b, c), self),
    down: closure([id], (c: string) => unlocksOf(b, c), self),
    acts: [],
  };
}
/** 主线上的条目（亮着的） */
export const onChain = (t: Trace, id: string): boolean => t.self.has(id) || t.up.has(id) || t.down.has(id);
/** 主线上的连线（亮着的）：同任务图 edgeOn */
export const edgeOnChain = (t: Trace, e: GEdge): boolean => edgeOn(t, e);

/* ---- 脉络 D 前沿优先 + 全景 B（用户 11-29 定，算法照 T1003 样张）：只读简报数据，界面在 BriefFlow.tsx ---- */
const allEdges = (b: Brief): GEdge[] => [...b.ctx.items.keys()].flatMap((c: string) => needsOf(b, c).map((n: string) => ({ from: n, to: c })));

/** 传递约简：去掉 a→c 以后从 a 还能走到 c，这条线就是多余的，不画 */
export function reducedEdges(b: Brief): GEdge[] {
  const edges: GEdge[] = allEdges(b);
  const reach = (a: string, c: string, skip: GEdge): boolean => {
    const todo: string[] = unlocksOf(b, a).filter((x: string) => !(a === skip.from && x === skip.to));
    const seen = new Set<string>();
    while (todo.length) {
      const x = todo.pop() as string;
      if (x === c) return true;
      if (seen.has(x)) continue;
      seen.add(x);
      todo.push(...unlocksOf(b, x));
    }
    return false;
  };
  return edges.filter((e: GEdge) => !reach(e.from, e.to, e));
}

/** 没做完的条目分三类：前沿（前置都满足了，能动或卡着）、接下来（没满足的前置全在前沿里）、再往后（其余） */
export interface Frontier {
  front: string[];
  next: string[];
  later: string[];
}
export function frontierOf(b: Brief): Frontier {
  const undone: string[] = [...b.ctx.items.keys()].filter((c: string) => !met(b, c)).sort(byId);
  const open = (c: string): string[] => needsOf(b, c).filter((n: string) => !met(b, n));
  const front: string[] = undone.filter((c: string) => !open(c).length);
  const fs = new Set<string>(front);
  const next: string[] = undone.filter((c: string) => !fs.has(c) && open(c).every((n: string) => fs.has(n)));
  const ns = new Set<string>(next);
  return { front, next, later: undone.filter((c: string) => !fs.has(c) && !ns.has(c)) };
}

/** 一个条目现在怎样：卡住 → 等你 → 在跑（挂的话题里有在跑的）→ 在等前置 → 待核对（挂过话题、话题都结束了）→ 可以开始（还没话题）；做完、不做了 */
export type ItemState = 'stop' | 'wait' | 'run' | 'later' | 'check' | 'ready' | 'done' | 'gone';
export const STATE_WORD: Record<ItemState, string> = { stop: '卡住', wait: '等你', run: '在做', later: '等待前置', check: '待核对', ready: '可开始', done: '做完', gone: '不做了' };
/** 前沿卡片的先后：等你、卡住、在跑、待核对、可以开始 */
export const STATE_RANK: Record<ItemState, number> = { wait: 0, stop: 1, run: 2, check: 3, ready: 4, later: 5, done: 6, gone: 7 };
export function itemState(b: Brief, id: string): ItemState {
  const it = b.ctx.items.get(id) as ChecklistItem;
  const kind: ItemKind = itemKind(it);
  if (kind === 'done' || kind === 'gone' || kind === 'stop' || kind === 'wait') return kind;
  const ts: SnapshotTopic[] = flowItem(b, id).topics;
  if (ts.some(isDoing)) return 'run';
  if (needsOf(b, id).some((n: string) => !met(b, n))) return 'later';
  return ts.length ? 'check' : 'ready';
}

/** 前沿卡片上的一句灰字：前置 n 项已齐 / 在等「X」等 n 项 / 没有前置，加上 做完解锁「Y」/ 挡住后面 n 项。只写条目名，不露编号 */
export function relLine(b: Brief, id: string): string {
  const ups: string[] = needsOf(b, id);
  const wait: string[] = ups.filter((n: string) => !met(b, n));
  const downs: string[] = unlocksOf(b, id).filter((n: string) => !met(b, n));
  const parts: string[] = [ups.length ? (wait.length ? `在等${quoteItem(b, wait[0], 12)}${wait.length > 1 ? ` 等 ${wait.length} 项` : ''}` : `前置 ${ups.length} 项已齐`) : '没有前置'];
  if (downs.length) parts.push(downs.length === 1 ? `做完解锁${quoteItem(b, downs[0], 12)}` : `挡住后面 ${downs.length} 项`);
  return parts.join(' · ');
}

/** 一个条目在先后关系里的深度（最长的前置链；成环处当 0） */
function depthsOf(b: Brief): Map<string, number> {
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const dep = (c: string): number => {
    const known: number | undefined = depth.get(c);
    if (known !== undefined) return known;
    if (visiting.has(c)) return 0;
    visiting.add(c);
    const d: number = Math.max(0, ...needsOf(b, c).map((n: string) => dep(n) + 1));
    visiting.delete(c);
    depth.set(c, d);
    return d;
  };
  for (const c of b.ctx.items.keys()) dep(c);
  return depth;
}

/** 做完（含不做了）的条目按完成先后：有 done_at 的按它，没有的按深度、再按条目先后 */
export function doneOrder(b: Brief): string[] {
  const depth: Map<string, number> = depthsOf(b);
  const at = (c: string): number => b.ctx.items.get(c)?.done_at || 0;
  return [...b.ctx.items.keys()].filter((c: string) => met(b, c))
    .sort((x: string, y: string) => (at(x) && at(y) ? at(x) - at(y) : 0) || (depth.get(x) ?? 0) - (depth.get(y) ?? 0) || byId(x, y));
}

/** 全景用：约简后的图里，“只有一个前置、前置也只解锁它”的条目并成一段（同一行用 → 连接），段按深度分行；没有先后关系的单列 */
export interface ChainMap {
  /** 每行若干段，每段若干条目（先后连着） */
  rows: string[][][];
  /** 要画的线：约简后、不在同一段里的 */
  edges: GEdge[];
  /** 约简掉了几条（能由别的路推出的） */
  removed: number;
  /** 没有先后关系的：没做完的在前 */
  loose: string[];
}
export function chainSegments(b: Brief): ChainMap {
  const edges: GEdge[] = reducedEdges(b);
  const ins = (c: string): string[] => edges.filter((e: GEdge) => e.to === c).map((e: GEdge) => e.from);
  const outs = (c: string): string[] => edges.filter((e: GEdge) => e.from === c).map((e: GEdge) => e.to);
  const linked = new Set<string>(edges.flatMap((e: GEdge) => [e.from, e.to]));
  const depth: Map<string, number> = depthsOf(b);
  const actOf = (c: string): number => b.actions.find((v: ActionView) => v.action.items.includes(c))?.n ?? Number.MAX_SAFE_INTEGER;
  const order: string[] = [...linked].sort((x: string, y: string) => (depth.get(x) ?? 0) - (depth.get(y) ?? 0) || actOf(x) - actOf(y) || byId(x, y));
  const taken = new Set<string>();
  const segs: { ids: string[]; layer: number }[] = [];
  for (const c of order) {
    if (taken.has(c)) continue;
    const ids: string[] = [c];
    taken.add(c);
    let cur: string = c;
    for (;;) {
      const s: string[] = outs(cur);
      if (s.length !== 1 || ins(s[0]).length !== 1 || taken.has(s[0])) break;
      cur = s[0];
      ids.push(cur);
      taken.add(cur);
    }
    segs.push({ ids, layer: depth.get(c) ?? 0 });
  }
  const byLayer = new Map<number, string[][]>();
  for (const sg of segs) byLayer.set(sg.layer, [...(byLayer.get(sg.layer) ?? []), sg.ids]);
  const segOf = new Map<string, number>();
  segs.forEach((sg, i: number) => sg.ids.forEach((c: string) => segOf.set(c, i)));
  return {
    rows: [...byLayer.entries()].sort(([x], [y]) => x - y).map(([, ss]) => ss),
    edges: edges.filter((e: GEdge) => segOf.get(e.from) !== segOf.get(e.to)),
    removed: allEdges(b).length - edges.length,
    loose: [...b.ctx.items.keys()].filter((c: string) => !linked.has(c))
      .sort((x: string, y: string) => Number(met(b, x)) - Number(met(b, y)) || actOf(x) - actOf(y) || byId(x, y)),
  };
}

/** 连通子图与 ALAP 阶段列（全部依赖图用）：把直接前置贴到下游紧邻的左一列，消灭跨列长弧；
 *  活跃子图（含未完成项）排最前，已全部做完的历史独立子图归入 done 默认折叠收起。 */
export interface FlowComponent {
  key: string;
  active: boolean;
  nodes: string[];
  columns: string[][];
  edges: GEdge[];
}
export interface FlowGraph {
  active: FlowComponent[];
  done: FlowComponent[];
  doneItemCount: number;
  looseActive: string[];
  looseDone: string[];
  removed: number;
}
export function flowComponents(b: Brief): FlowGraph {
  const edges: GEdge[] = reducedEdges(b);
  const linked = new Set<string>(edges.flatMap((e: GEdge) => [e.from, e.to]));
  const actOf = (c: string): number => b.actions.find((v: ActionView) => v.action.items.includes(c))?.n ?? Number.MAX_SAFE_INTEGER;
  const nodeSort = (x: string, y: string): number =>
    Number(met(b, x)) - Number(met(b, y)) || STATE_RANK[itemState(b, x)] - STATE_RANK[itemState(b, y)] || actOf(x) - actOf(y) || byId(x, y);

  // 无向邻接表分弱连通分量
  const adj = new Map<string, string[]>();
  for (const id of linked) adj.set(id, []);
  for (const e of edges) {
    adj.get(e.from)?.push(e.to);
    adj.get(e.to)?.push(e.from);
  }
  const seen = new Set<string>();
  const comps: FlowComponent[] = [];
  for (const seed of [...linked].sort(byId)) {
    if (seen.has(seed)) continue;
    const compNodes: string[] = [];
    const stack: string[] = [seed];
    seen.add(seed);
    while (stack.length) {
      const cur = stack.pop() as string;
      compNodes.push(cur);
      for (const nxt of adj.get(cur) ?? []) {
        if (!seen.has(nxt)) {
          seen.add(nxt);
          stack.push(nxt);
        }
      }
    }
    const compSet = new Set<string>(compNodes);
    const compEdges: GEdge[] = edges.filter((e: GEdge) => compSet.has(e.from) && compSet.has(e.to));
    const ins = new Map<string, string[]>();
    const outs = new Map<string, string[]>();
    for (const id of compNodes) {
      ins.set(id, []);
      outs.set(id, []);
    }
    for (const e of compEdges) {
      outs.get(e.from)?.push(e.to);
      ins.get(e.to)?.push(e.from);
    }
    // 1. ASAP（最长入链）
    const asap = new Map<string, number>();
    const visA = new Set<string>();
    const calcAsap = (id: string): number => {
      const known: number | undefined = asap.get(id);
      if (known !== undefined) return known;
      if (visA.has(id)) return 0;
      visA.add(id);
      const parents: string[] = ins.get(id) ?? [];
      const d: number = parents.length ? Math.max(...parents.map((p: string) => calcAsap(p) + 1)) : 0;
      visA.delete(id);
      asap.set(id, d);
      return d;
    };
    let maxCol = 0;
    for (const id of compNodes) maxCol = Math.max(maxCol, calcAsap(id));

    // 2. ALAP（靠右对齐到下游紧邻列，把汇聚前置集中到目标节点左一列）
    const alap = new Map<string, number>();
    const visB = new Set<string>();
    const calcAlap = (id: string): number => {
      const known: number | undefined = alap.get(id);
      if (known !== undefined) return known;
      if (visB.has(id)) return asap.get(id) ?? 0;
      visB.add(id);
      const children: string[] = outs.get(id) ?? [];
      const d: number = children.length
        ? Math.max(asap.get(id) ?? 0, Math.min(...children.map((ch: string) => calcAlap(ch) - 1)))
        : maxCol;
      visB.delete(id);
      alap.set(id, d);
      return d;
    };
    for (const id of compNodes) calcAlap(id);

    const byCol = new Map<number, string[]>();
    for (const id of compNodes) {
      const c: number = alap.get(id) ?? 0;
      byCol.set(c, [...(byCol.get(c) ?? []), id]);
    }
    // 逐列按活跃优先 + 上游重心顺序排开：把从左一列延续过来的主链拉成笔直水平脊线，减少折返交叉
    const rowPos = new Map<string, number>();
    const columns: string[][] = [...byCol.entries()]
      .sort(([a], [z]) => a - z)
      .map(([, ids]) => {
        const bary = (id: string): number => {
          const ps: string[] = (ins.get(id) ?? []).filter((p: string) => rowPos.has(p));
          if (!ps.length) return Number.POSITIVE_INFINITY;
          return ps.reduce((sum: number, p: string) => sum + (rowPos.get(p) ?? 0), 0) / ps.length;
        };
        const sorted: string[] = [...ids].sort((x: string, y: string) => {
          const metDiff: number = Number(met(b, x)) - Number(met(b, y));
          if (metDiff) return metDiff;
          const bx: number = bary(x);
          const by: number = bary(y);
          if (bx !== by) return bx - by;
          return nodeSort(x, y);
        });
        sorted.forEach((id: string, idx: number) => rowPos.set(id, idx));
        return sorted;
      });
    const sortedNodes: string[] = [...compNodes].sort(nodeSort);
    comps.push({
      key: sortedNodes[0] ?? seed,
      active: compNodes.some((id: string) => !met(b, id)),
      nodes: sortedNodes,
      columns,
      edges: compEdges,
    });
  }

  const urgency = (comp: FlowComponent): number => {
    const open = comp.nodes.filter((id: string) => !met(b, id));
    return open.length ? Math.min(...open.map((id: string) => STATE_RANK[itemState(b, id)])) : 99;
  };
  const firstAct = (comp: FlowComponent): number => Math.min(...comp.nodes.map(actOf));
  const compSort = (a: FlowComponent, z: FlowComponent): number =>
    urgency(a) - urgency(z) || firstAct(a) - firstAct(z) || z.nodes.length - a.nodes.length || byId(a.key, z.key);

  const active: FlowComponent[] = comps.filter((c: FlowComponent) => c.active).sort(compSort);
  const done: FlowComponent[] = comps.filter((c: FlowComponent) => !c.active).sort(compSort);
  const looseAll: string[] = [...b.ctx.items.keys()].filter((c: string) => !linked.has(c)).sort(nodeSort);
  return {
    active,
    done,
    doneItemCount: done.reduce((sum: number, c: FlowComponent) => sum + c.nodes.length, 0),
    looseActive: looseAll.filter((id: string) => !met(b, id)),
    looseDone: looseAll.filter((id: string) => met(b, id)),
    removed: allEdges(b).length - edges.length,
  };
}
