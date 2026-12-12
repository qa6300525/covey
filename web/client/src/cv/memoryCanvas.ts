/**
 * 记忆画布（T1000，方案 A：文档块式）的纯函数：设置里「记忆 → 规矩与资料」整页是一篇能直接改的文档，按作用域分节
 * （全局 · 每一轮都带、全局 · 相关时才带、各专项的你定的规矩 / 负责人记的 / 专项资料、话题的规矩和资料），每条一行、标题正文合一。
 * 这里只管数据：分节（buildCanvas）、一条怎么显示（displayText：标题没被正文开头说到时合成“标题：正文”，一个字不丢）、
 * 画布和服务端基线比出最小改动（diff → memory_edit batch 的 ops）、粘贴多行拆条（splitPaste）、后台新快照怎么并进来不盖掉
 * 正在打的字（mergePlan）、旧 Covey 没有 batch 时一条条发（serialOps）。不碰 DOM、不引 TipTap：单测 scripts/memory-canvas.test.mjs。
 * B3 起画布按页面范围画（CanvasScope）：设置里的「记忆」只画全局和话题，专项页的「记忆」页签只画那个专项；挪到画布外的去处见 awayPlan。
 * 编辑器（TipTap 节点、键位、拖拽）在 MemoryCanvas.tsx。
 */
import type { MemoryBatchOp, MemoryEditPayloadV43, MemoryEntry, MemoryIndex } from '@shared/api.interface';
import type { Pool } from './memoryCenter';
import { type Place, mmdd, byOld } from './memoryShared';

export type CanvasKind = 'rule' | 'note';
/** 去处的键：global、p:<专项>、t:<话题> */
export const placeKey = (p: Place | null | undefined): string =>
  !p ? '' : p.scope === 'global' ? 'global' : p.scope === 'project' ? `p:${p.project_key ?? ''}` : `t:${p.topic_key ?? ''}`;
const placeOfEntry = (e: Pick<MemoryEntry, 'scope' | 'project_key' | 'topic_key'>): Place =>
  e.scope === 'global' ? { scope: 'global' } : e.scope === 'project' ? { scope: 'project', project_key: e.project_key ?? '' } : { scope: 'topic', topic_key: e.topic_key ?? '' };
export const placeFromKey = (k: string): Place | null =>
  k === 'global' ? { scope: 'global' } : k.startsWith('p:') && k.length > 2 ? { scope: 'project', project_key: k.slice(2) } : k.startsWith('t:') && k.length > 2 ? { scope: 'topic', topic_key: k.slice(2) } : null;

/* ---------- 字 ---------- */
/** 和 Covey 的 memstore.clean 一样：连着的空白（换行也算）并成一个空格、去掉首尾 */
export const clean = (s: string | null | undefined): string => String(s ?? '').replace(/\s+/gu, ' ').trim();
/** 字数（按字符，和 Covey 一样） */
export const chars = (s: string): number => Array.from(s).length;
const TEXT_MAX = 200;
export const limitOf = (idx: Pick<MemoryIndex, 'limits'> | null | undefined): number => idx?.limits?.text ?? TEXT_MAX;
/** 一批最多几处（memory:index limits.batch）；0 是旧 Covey：没有 batch，一条条发 */
export const batchMax = (idx: Pick<MemoryIndex, 'limits'> | null | undefined): number => {
  const n: unknown = (idx?.limits as { batch?: unknown } | undefined)?.batch;
  return typeof n === 'number' && Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
};

const TRAIL = /[，,、：:。！？?；;\s]+$/u;
const norm = (s: string): string => s.replace(/[\s\p{P}\p{S}]/gu, '').toLowerCase();
/** a 的字按顺序都在 b 里（可以隔着别的字） */
const subsequence = (a: string, b: string): boolean => {
  let i = 0;
  for (const ch of b) if (i < a.length && ch === a[i]) i += 1;
  return i >= a.length;
};
/** 标题被正文说到了没有：标题（去掉末尾省略号和标点）的字按顺序都在正文里（不看空白和标点；“改完先跑测试”之于“改完代码先跑相关测试”），
 *  或标题是空的。说到了就只显示正文；没说到的（标题多了正文没有的字）才合成“标题：正文” */
export function titleCovered(title: string, text: string): boolean {
  const t: string = clean(title).replace(/(?:…|\.{3})$/u, '').replace(TRAIL, '');
  if (!t) return true;
  const x: string = clean(text);
  if (x.includes(t)) return true;
  const nt: string = norm(t);
  return !nt || subsequence(Array.from(nt).join(''), norm(x));
}
/** 画布上一条的字：标题正文合一。标题是正文开头截出来的（或正文里有）就只写正文；老条目的标题说了正文没说的，合成“标题：正文” */
export function displayText(e: Pick<MemoryEntry, 'title' | 'text'>): string {
  const text: string = clean(e.text);
  if (titleCovered(e.title, text)) return text;
  const t: string = clean(e.title).replace(/(?:…|\.{3})$/u, '').replace(TRAIL, '');
  return text ? `${t}：${text}` : t;
}

/** Covey memstore.auto_title 的同一套：答过的题取问句，否则第一句（短于 8 个字再带下一句），最多 40 字（旧 Covey 一条条发时带上） */
export function autoTitle(text: string): string {
  let s: string = clean(text);
  if (s.startsWith('主人答：')) s = s.slice('主人答：'.length).split('→', 1)[0];
  let head: string = s;
  const re = /[。！？?；\n]/gu;
  let m: RegExpExecArray | null;
  let found = false;
  while ((m = re.exec(s))) {
    head = s.slice(0, m.index + (m[0] === '？' || m[0] === '?' ? 1 : 0)).trim();
    if (chars(head.replace(/[，,、：: 。！？?；]+$/u, '')) >= 8) {
      found = true;
      break;
    }
  }
  if (!found) head = s;
  head = (head.trim() || s).replace(/[，,、：: ]+$/u, '');
  return chars(head) <= 40 ? head : `${Array.from(head).slice(0, 39).join('')}…`;
}

/* ---------- 一条 ---------- */
/** 画布上的一条（编辑器里 memItem 节点的属性加它的字）。key 是条目 ref，新写的一行是空串；base、bkind、bplace、rev 是绑定时
 *  服务端的样子（比出改动用）；sent 是上一次存出去、还没在新快照里见到的样子（期间不重发） */
export interface CanvasItem {
  id: string;
  key: string;
  code: string;
  rev: string;
  base: string;
  bkind: CanvasKind | '';
  bplace: string;
  said: 'owner' | 'summary';
  by: string;
  kind: CanvasKind;
  place: Place;
  text: string;
  /** 拖进「你定的规矩」或点了「确认是你定的」：存时顺带确认 */
  confirm?: boolean;
  topicNumber?: number;
  overCap?: boolean;
  why?: string;
  quote?: string;
  at?: number;
  originTopic?: string;
  originNumber?: number;
  /** 和后台的改动撞了：别处改过（theirs 是现在的字）或已经不在了（gone） */
  conflict?: '' | 'changed' | 'gone';
  theirs?: string;
  sent?: Sent;
}
export interface Sent {
  op: string;
  text: string;
  kind: CanvasKind;
  place: string;
  action: MemoryBatchOp['action'];
  at: number;
}
let seq = 0;
/** 新写的一行的本地 id */
const newId = (): string => `n${Date.now().toString(36)}${(seq++).toString(36)}${Math.random().toString(36).slice(2, 6)}`;
export function itemOf(e: MemoryEntry, pool: Pick<Pool, 'topics'>): CanvasItem {
  const text: string = displayText(e);
  const place: Place = placeOfEntry(e);
  const kind: CanvasKind = e.kind === 'note' ? 'note' : 'rule';
  const tn: number | undefined = e.topic_number ?? (e.topic_key ? pool.topics[e.topic_key]?.number : undefined);
  return {
    id: `e:${e.key}`, key: e.key, code: e.code, rev: e.rev, base: text, bkind: kind, bplace: placeKey(place), said: e.said === 'owner' ? 'owner' : 'summary',
    by: e.by, kind, place, text,
    ...(typeof tn === 'number' && tn > 0 ? { topicNumber: tn } : {}),
    ...(e.over_cap ? { overCap: true } : {}),
    ...(e.why ? { why: e.why } : {}),
    ...(e.origin?.quote ? { quote: e.origin.quote } : {}),
    ...(typeof e.origin?.at === 'number' ? { at: e.origin.at } : {}),
    ...(e.origin?.topic_key ? { originTopic: e.origin.topic_key } : e.scope === 'topic' && e.topic_key ? { originTopic: e.topic_key } : {}),
    ...(typeof e.origin?.topic_number === 'number' ? { originNumber: e.origin.topic_number } : typeof tn === 'number' && tn > 0 && e.scope === 'topic' ? { originNumber: tn } : {}),
  };
}
/** 一条新写的空行，放在 sec 里（话题一节没有自己的去处：跟着 near 那一条的话题） */
export function blankItem(sec: Pick<CanvasSection, 'kind' | 'place'>, near?: Pick<CanvasItem, 'place'> | null): CanvasItem {
  const place: Place = sec.place ?? near?.place ?? { scope: 'global' };
  return { id: newId(), key: '', code: '', rev: '', base: '', bkind: '', bplace: '', said: 'owner', by: 'web', kind: sec.kind, place, text: '' };
}

/** 一条的标签：只给不是你定的（负责人记的、自动学的……），你定的干干净净；话题一节写 T 号；超出名额写“只带标题” */
const OTHER_WORD: Record<string, string> = { lead: '负责人记的', butler: '管家记的', learn: '自动学的', import: '导入的', bridge: 'Covey 记的' };
export function tagsOf(it: Pick<CanvasItem, 'said' | 'by' | 'place' | 'topicNumber' | 'overCap'>, sec?: Pick<CanvasSection, 'said'>): string[] {
  const out: string[] = [];
  if (it.said !== 'owner' && sec?.said !== 'summary') out.push(OTHER_WORD[it.by] ?? '它总结的');
  if (it.place.scope === 'topic' && it.topicNumber) out.push(`T${it.topicNumber}`);
  if (it.overCap) out.push('只带标题');
  return out;
}

/** 出处一行：T918 · 11-28（链到话题）；没有话题只写日期 */
export function fromLine(it: Pick<CanvasItem, 'originNumber' | 'at'>): string {
  return [it.originNumber ? `T${it.originNumber}` : '', it.at ? mmdd(it.at) : ''].filter(Boolean).join(' · ');
}
/** 原话和正文说的不是一回事才另给（正文里已经有原话就不重复） */
export const quoteShown = (it: Pick<CanvasItem, 'quote' | 'text'>): string => {
  const q: string = clean(it.quote);
  return q && !clean(it.text).includes(q.replace(/[。，,.\s]+$/u, '')) ? q : '';
};

/* ---------- 分节 ---------- */
export interface CanvasSection {
  /** g:rule、g:note、p:<专项>:rule、p:<专项>:lead、p:<专项>:note、t:rule、t:note */
  id: string;
  group: string;
  kind: CanvasKind;
  /** 这一节的去处；话题一节是 null（每条是它自己的话题） */
  place: Place | null;
  /** owner：你定的（别人记的拖进来就确认成你定的）；summary：只放别人记的；'' 都行 */
  said: '' | 'owner' | 'summary';
  title: string;
  hint: string;
  /** 默认展开（负责人记的条数多时默认收着） */
  open: boolean;
  items: CanvasItem[];
}
export interface CanvasGroup {
  /** global、p:<专项>、topics */
  key: string;
  kind: 'global' | 'project' | 'topics';
  name: string;
  title: string;
  /** 默认展开：全局一直开；专项前两个最近活跃的；话题收着 */
  open: boolean;
  sections: CanvasSection[];
  /** 已收起（归档、作废的规矩和资料），能放回 */
  shelf: MemoryEntry[];
}
const live = (e: MemoryEntry): boolean => e.status === 'active' && (e.kind === 'rule' || e.kind === 'note');
const shelved = (e: MemoryEntry): boolean => (e.kind === 'rule' || e.kind === 'note') && (e.status === 'archived' || e.status === 'void');
/** 能画进画布的：在用的规矩和资料（决定只在搜索里出现） */
const onCanvas = live;
const LEAD_OPEN = 6;
/** 手机外壳（< 768px，同 Shell 的 .cv.m）：拖不动条目，「负责人记的」那一节不写“可拖入”；专项页的记忆在上面另有一块「待你确认」逐条确认（ProjectMemory.tsx） */
const phoneNow = (): boolean => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 767px)').matches;
/** 「负责人记的」那一节标题旁的小字：电脑拖进「你定的规矩」就确认；手机拖不动，专项页（only）上面有「待你确认」，别处点开一条用「确认是你定的」 */
export function leadHint(phone: boolean, only: boolean): string {
  if (!phone) return '可拖入「你定的规矩」确认';
  return only ? '' : '点开一条可确认是你定的';
}

export function sec(id: string, group: string, kind: CanvasKind, place: Place | null, said: CanvasSection['said'], title: string, hint: string, rows: MemoryEntry[], pool: Pick<Pool, 'topics'>, open = true): CanvasSection {
  return { id, group, kind, place, said, title, hint, open, items: rows.sort(byOld).map((e) => itemOf(e, pool)) };
}
/** 一节的标题加条数（数的是有字的行） */
export const sectionTitle = (s: Pick<CanvasSection, 'title'>, n: number): string => `${s.title} · ${n} 条`;

/** 专项页手机上「待你确认」那几条：这个专项在用的、负责人记的（不是你定的）规矩，去掉这台设备上点过「忽略」的；按记下的先后 */
export function pendingConfirm(entries: readonly MemoryEntry[], project: string, ignored: ReadonlySet<string>): MemoryEntry[] {
  return entries.filter((e) => e.scope === 'project' && e.project_key === project && live(e) && e.kind === 'rule' && e.said !== 'owner' && !ignored.has(e.key));
}

/* ---------- 画布按页面范围画（B3） ---------- */
/** 画布画哪些：all 全部（旧的一页式）；global 设置里的「记忆」，只画全局两节和底部的话题组；p:<专项> 专项页的「记忆」页签，只画这个专项 */
export type CanvasScope = 'all' | 'global' | `p:${string}`;
/** 一条在不在这个范围的画布上（决定不画，但同一范围的决定也算在内，搜索和只读的「决定」一节用） */
export function inScope(e: Pick<MemoryEntry, 'scope' | 'project_key'>, scope: CanvasScope = 'all'): boolean {
  if (scope === 'all') return true;
  if (scope === 'global') return e.scope === 'global' || e.scope === 'topic';
  return e.scope === 'project' && `p:${e.project_key ?? ''}` === scope;
}
/** 画布用的池子：只留这个范围的条目（并快照、比改动都只看它们，范围外的条目不会被当成“在页面上删掉了”）；专项名、话题名照旧全带 */
export const scopePool = (pool: Pool, scope: CanvasScope = 'all'): Pool => (scope === 'all' ? pool : { ...pool, entries: pool.entries.filter((e) => inScope(e, scope)) });
/** 节 id 的类别和去处：g:rule → 全局规矩；p:<专项>:note → 那个专项的资料；话题一节没有自己的去处（null） */
export function sectionPlace(sid: string): { kind: CanvasKind; place: Place | null } {
  const kind: CanvasKind = sid.endsWith(':note') ? 'note' : 'rule';
  if (sid.startsWith('g:')) return { kind, place: { scope: 'global' } };
  if (sid.startsWith('p:')) return { kind, place: { scope: 'project', project_key: sid.slice(2, sid.lastIndexOf(':')) } };
  return { kind, place: null };
}

/**
 * 分节：全局（每一轮都带、相关时才带）→ 各专项（按最近活跃排，前两个展开；你定的规矩、负责人记的、专项资料）→ 话题（收着；规矩、资料）。
 * order 是 index.scopes 里专项 id 的顺序，updated 是专项最近活跃时刻；没有在用规矩和资料的专项不画（要记进去用「挪到…」）。
 * extra 是这一页里刚挪进去、还没有条目的专项（id → 名字），照样画出它的一组。
 * scope（B3）：global 只画全局两节和话题组（不画各专项）；p:<专项> 只画这个专项（没有条目也画，组头不画：专项页标题栏已经写了是哪个专项）。
 */
export function buildCanvas(pool: Pool, order: string[] = [], updated: Record<string, number> = {}, extra: Record<string, string> = {}, scope: CanvasScope = 'all'): CanvasGroup[] {
  const out: CanvasGroup[] = [];
  const only: string = scope.startsWith('p:') ? scope.slice(2) : '';
  if (!only) {
    const g: MemoryEntry[] = pool.entries.filter((e) => e.scope === 'global');
    out.push({
      key: 'global', kind: 'global', name: '全局', title: '全局', open: true, shelf: g.filter(shelved),
      sections: [
        sec('g:rule', 'global', 'rule', { scope: 'global' }, '', '全局 · 长期规矩', '', g.filter((e) => live(e) && e.kind === 'rule'), pool),
        sec('g:note', 'global', 'note', { scope: 'global' }, '', '全局 · 工作资料', '管家按需带入', g.filter((e) => live(e) && e.kind === 'note'), pool),
      ],
    });
  }
  const ids: string[] = only ? [only] : scope === 'global' ? [] : [...order];
  if (scope === 'all') {
    for (const e of pool.entries) if (e.scope === 'project' && e.project_key && !ids.includes(e.project_key)) ids.push(e.project_key);
    for (const id of Object.keys(extra)) if (!ids.includes(id)) ids.push(id);
  }
  const pos = new Map<string, number>(ids.map((id, i) => [id, i]));
  const ranked: string[] = [...ids].sort((a, b) => (updated[b] ?? -1) - (updated[a] ?? -1) || (pos.get(a) ?? 0) - (pos.get(b) ?? 0));
  let opened = 0;
  for (const id of ranked) {
    const mine: MemoryEntry[] = pool.entries.filter((e) => e.scope === 'project' && e.project_key === id);
    const rules: MemoryEntry[] = mine.filter((e) => live(e) && e.kind === 'rule');
    const notes: MemoryEntry[] = mine.filter((e) => live(e) && e.kind === 'note');
    if (!rules.length && !notes.length && !(id in extra) && !only) continue;
    const owner: MemoryEntry[] = rules.filter((e) => e.said === 'owner');
    const others: MemoryEntry[] = rules.filter((e) => e.said !== 'owner');
    const place: Place = { scope: 'project', project_key: id };
    const key = `p:${id}`;
    const name: string = pool.projects[id] || extra[id] || '专项';
    const sections: CanvasSection[] = [sec(`${key}:rule`, key, 'rule', place, 'owner', '你定的规矩', '仅本专项生效', owner, pool)];
    if (others.length) sections.push(sec(`${key}:lead`, key, 'rule', place, 'summary', '负责人记的', leadHint(phoneNow(), !!only), others, pool, others.length <= LEAD_OPEN));
    sections.push(sec(`${key}:note`, key, 'note', place, '', '专项资料', '按需带入', notes, pool));
    out.push({ key, kind: 'project', name, title: only ? '' : `专项「${name}」`, open: only ? true : opened < 2, sections, shelf: mine.filter(shelved) });
    opened += 1;
  }
  if (only) return out;
  const t: MemoryEntry[] = pool.entries.filter((e) => e.scope === 'topic');
  const trules: MemoryEntry[] = t.filter((e) => live(e) && e.kind === 'rule');
  const tnotes: MemoryEntry[] = t.filter((e) => live(e) && e.kind === 'note');
  if (trules.length || tnotes.length) {
    const sections: CanvasSection[] = [sec('t:rule', 'topics', 'rule', null, '', '话题的规矩', '仅对应话题生效', trules, pool)];
    if (tnotes.length) sections.push(sec('t:note', 'topics', 'note', null, '', '话题的资料', '', tnotes, pool));
    out.push({ key: 'topics', kind: 'topics', name: '话题', title: '话题', open: false, sections, shelf: t.filter(shelved) });
  }
  return out;
}
/** 一组的条数（各节有字的行） */
export const groupCount = (g: Pick<CanvasGroup, 'sections'>): number => g.sections.reduce((n, s) => n + s.items.filter((i) => clean(i.text)).length, 0);
/** 一条该在哪一节（服务端的样子）：全局分规矩、资料；专项分你定的、负责人记的、资料；话题分规矩、资料 */
export function sectionOf(e: Pick<MemoryEntry, 'scope' | 'project_key' | 'kind' | 'said'>): string {
  if (e.scope === 'global') return e.kind === 'note' ? 'g:note' : 'g:rule';
  if (e.scope === 'topic') return e.kind === 'note' ? 't:note' : 't:rule';
  const key = `p:${e.project_key ?? ''}`;
  return e.kind === 'note' ? `${key}:note` : e.said === 'owner' ? `${key}:rule` : `${key}:lead`;
}
/** 一条放进一节以后它的类别、去处和要不要确认（拖拽、挪到…之后由编辑器调用）：别人记的拖进「你定的规矩」算确认，拖进「负责人记的」
 *  不算，别的节里照旧（点过「确认是你定的」的还算）；话题一节没有自己的去处时用 near 那一条的话题 */
export function settleIn(it: CanvasItem, s: Pick<CanvasSection, 'kind' | 'place' | 'said'>, near?: Pick<CanvasItem, 'place'> | null): CanvasItem {
  const place: Place = s.place ?? (it.place.scope === 'topic' ? it.place : near?.place ?? it.place);
  const confirm: boolean = it.said === 'owner' ? false : s.said === 'owner' ? true : s.said === 'summary' ? false : !!it.confirm;
  return { ...it, kind: s.kind, place, confirm: confirm || undefined };
}

/* ---------- 比出改动 ---------- */
export interface Diff {
  /** 要发的 ops，和每一处是哪一条（item id；删掉整行的是基线的 id） */
  ops: MemoryBatchOp[];
  ids: string[];
  /** 改了没存的处数（含暂时存不了的） */
  changed: number;
  /** 暂时存不了的：超字数、和别处撞了、上一次存的还在等 */
  blocked: { id: string; why: 'over' | 'conflict' | 'waiting' }[];
  /** 要删的条数（多了就不自动存，等你点「保存」） */
  voids: number;
}
export const dirtyOf = (it: CanvasItem, b: CanvasItem | undefined): boolean => {
  const t: string = clean(it.text);
  if (!it.key) return !!t;
  if (!b) return true;
  if (!t) return true;
  return t !== clean(b.base) || it.kind !== b.bkind || placeKey(it.place) !== b.bplace || (!!it.confirm && b.said !== 'owner');
};
const sameSent = (it: CanvasItem): boolean => !!it.sent && clean(it.text) === it.sent.text && it.kind === it.sent.kind && placeKey(it.place) === it.sent.place;
const placeFields = (p: Place): Pick<MemoryBatchOp, 'scope' | 'project_key' | 'topic_key'> =>
  ({ scope: p.scope, ...(p.scope === 'project' ? { project_key: p.project_key } : {}), ...(p.scope === 'topic' ? { topic_key: p.topic_key } : {}) });

/**
 * 画布和基线比出最小改动：items 是画布上现在的每一行（收着的节里的也算），baseline 是绑定时的样子（key → 那一刻的一行）。
 * 新写的有字的一行 add；有 key 的：字清空了 void，换了一节（去处变了）move（顺带新的类别、字、确认），同一处字或类别变了 edit，
 * 只是确认 confirm；基线里有、画布上没有了的 void。改回原样（或 ⌘Z 撤回）就没有改动；空行不发。
 * 超过 limit 字的、和别处撞了的、上一次存出去还没见到回音又改了的先不发（blocked），别的照发。先删、再改和挪、最后记新的
 * （新写的一句和刚删的一句一样时不会被当成重复）。
 */
export function diff(items: CanvasItem[], baseline: Map<string, CanvasItem>, limit = TEXT_MAX): Diff {
  const voids: MemoryBatchOp[] = [];
  const vids: string[] = [];
  const mid: MemoryBatchOp[] = [];
  const mids: string[] = [];
  const adds: MemoryBatchOp[] = [];
  const aids: string[] = [];
  const blocked: Diff['blocked'] = [];
  let changed = 0;
  const seen = new Set<string>();
  for (const it of items) {
    if (it.key) seen.add(it.key);
    const b: CanvasItem | undefined = it.key ? baseline.get(it.key) : undefined;
    if (it.sent) {
      if (sameSent(it)) continue;
      changed += 1;
      blocked.push({ id: it.id, why: 'waiting' });
      continue;
    }
    if (!dirtyOf(it, b)) continue;
    changed += 1;
    const t: string = clean(it.text);
    if (it.conflict) {
      blocked.push({ id: it.id, why: 'conflict' });
      continue;
    }
    if (t && chars(t) > limit) {
      blocked.push({ id: it.id, why: 'over' });
      continue;
    }
    if (!it.key || !b) {
      adds.push({ action: 'add', kind: it.kind, ...placeFields(it.place), text: t });
      aids.push(it.id);
      continue;
    }
    if (!t) {
      voids.push({ action: 'void', key: it.key, base: b.rev });
      vids.push(it.id);
      continue;
    }
    const text: boolean = t !== clean(b.base);
    const kind: boolean = it.kind !== b.bkind;
    const confirm: boolean = !!it.confirm && b.said !== 'owner';
    if (placeKey(it.place) !== b.bplace) {
      mid.push({ action: 'move', key: it.key, base: b.rev, ...placeFields(it.place), ...(kind ? { kind: it.kind } : {}), ...(text ? { text: t } : {}), ...(confirm ? { confirm: true } : {}) });
    } else if (text || kind) {
      mid.push({ action: 'edit', key: it.key, base: b.rev, ...(text ? { text: t } : {}), ...(kind ? { kind: it.kind } : {}), ...(confirm ? { confirm: true } : {}) });
    } else {
      mid.push({ action: 'confirm', key: it.key, base: b.rev });
    }
    mids.push(it.id);
  }
  for (const [key, b] of baseline) {
    if (seen.has(key)) continue;
    changed += 1;
    if (b.sent) continue; // 删掉的那一次已经存出去了，等回音
    voids.push({ action: 'void', key, base: b.rev });
    vids.push(b.id);
  }
  return { ops: [...voids, ...mid, ...adds], ids: [...vids, ...mids, ...aids], changed, blocked, voids: voids.length };
}
/** 一次最多 max 处：多的留到下一批 */
export const take = (d: Pick<Diff, 'ops' | 'ids'>, max: number): { ops: MemoryBatchOp[]; ids: string[] } => ({ ops: d.ops.slice(0, max), ids: d.ids.slice(0, max) });
/** 一次要删这么多条就不自动存，等你点「保存」（⌘A 退格这类手滑） */
export const BIG_DELETE = 10;
/** 改动的说法：未保存 N 处 */
export const unsavedWords = (d: Pick<Diff, 'changed' | 'voids'>): string => (d.voids >= BIG_DELETE ? `要删 ${d.voids} 条，点「保存」才删` : `未保存 ${d.changed} 处`);
export const BLOCK_WORDS: Record<Diff['blocked'][number]['why'], string> = {
  over: '超出字数上限，缩短后保存', conflict: '与其他修改冲突，请选择保留版本', waiting: '等待上一批保存完成',
};

/** batch 的 payload */
export const batchOp = (ops: MemoryBatchOp[]): MemoryEditPayloadV43 => ({ v: 43, action: 'batch', keys: [], ops });
/** 撤销码：Covey 把网页那一次操作的 id 变成 w-<id>（app/web/web_memory.py token_of，最多 64 位） */
export const tokenOf = (opId: string): string => (opId ? `w-${opId.replace(/[^0-9A-Za-z_-]/gu, '')}`.slice(0, 64) : '');
/** Covey 说这一批没存时点名的那一条：话里最后的（短码） */
export const codeInWords = (message: string): string => /（([RDN][0-9A-HJKMNP-TV-Z]{4,6})）[^（]*$/u.exec(message)?.[1] ?? '';

// compat(记忆画布逐条发，L7)：旧 Covey 的 memory:index 没带 limits.batch 时一条条发 memory_edit（serialOps）；retire when 在用的 Covey 的 memory:index 都带 limits.batch（版本握手），再预告一个版本后删
/** 旧 Covey（没有 batch）：一处一处发同样的改动（挪动带新字、新类别时先改再挪；确认旧 Covey 不认，略过） */
export function serialOps(ops: MemoryBatchOp[]): MemoryEditPayloadV43[] {
  const out: MemoryEditPayloadV43[] = [];
  const pf = (o: MemoryBatchOp): Partial<MemoryEditPayloadV43> =>
    ({ scope: o.scope, ...(o.project_key ? { project_key: o.project_key } : {}), ...(o.topic_key ? { topic_key: o.topic_key } : {}) });
  for (const o of ops) {
    if (o.action === 'add') out.push({ v: 43, action: 'add', keys: [], kind: o.kind, ...pf(o), text: o.text, title: autoTitle(o.text ?? '') });
    else if (o.action === 'void') out.push({ v: 43, action: 'void', keys: [o.key ?? ''], base: o.base });
    else if (o.action === 'edit') out.push({ v: 43, action: 'edit', keys: [o.key ?? ''], base: o.base, ...(o.kind ? { kind: o.kind } : {}), ...(o.text ? { text: o.text, title: autoTitle(o.text) } : {}) });
    else if (o.action === 'move') {
      const changes: boolean = !!o.text || !!o.kind;
      if (changes) out.push({ v: 43, action: 'edit', keys: [o.key ?? ''], base: o.base, ...(o.kind ? { kind: o.kind } : {}), ...(o.text ? { text: o.text, title: autoTitle(o.text) } : {}) });
      out.push({ v: 43, action: 'move', keys: [o.key ?? ''], ...pf(o), ...(changes ? {} : { base: o.base }) });
    }
  }
  return out;
}

/* ---------- 粘贴 ---------- */
const BULLET = /^\s*(?:[-*+•·●▪◦‣–—]\s+(?:\[[ xX]\]\s+)?|\d{1,3}[.)．]\s+|\d{1,3}[、）]\s*|[（(]\d{1,3}[)）]\s*|[a-zA-Z][.)]\s+|>\s+)/u;
/** 粘贴的多行拆成几条：去掉行首的列表符号（- * • 1. 1、（1） a. > 这些）和空行；只有一行时原样（不去符号） */
export function splitPaste(text: string): string[] {
  const lines: string[] = String(text ?? '').replace(/\r\n?/gu, '\n').split('\n');
  const kept: string[] = lines.map((l) => l.replace(/\t/gu, ' ')).filter((l) => l.trim());
  if (kept.length <= 1) return kept.map((l) => l.replace(/\s+/gu, ' ').trim());
  return kept.map((l) => l.replace(BULLET, '').replace(/\s+/gu, ' ').trim()).filter(Boolean);
}
/** 粘贴进一条：光标前的字 + 第一行，中间几行各成一条，最后一行 + 光标后的字；返回第一条的新字和后面各条的字 */
export function pasteInto(before: string, after: string, lines: string[]): { first: string; rest: string[] } {
  if (!lines.length) return { first: before + after, rest: [] };
  if (lines.length === 1) return { first: before + lines[0] + after, rest: [] };
  const rest: string[] = lines.slice(1);
  rest[rest.length - 1] = rest[rest.length - 1] + after;
  return { first: before + lines[0], rest };
}

/* ---------- 后台的新快照并进来 ---------- */
export type Patch =
  /** 没改过的一条，服务端变了：照服务端的刷新（section 变了就挪到那一节末尾） */
  | { t: 'update'; id: string; item: CanvasItem; section: string }
  /** 没改过的一条，服务端已经没有了（删了、收起了、挪走了）：去掉 */
  | { t: 'remove'; id: string }
  /** 服务端多出来的（后台刚学进来的、别处记的、撤销放回的）：接在那一节末尾 */
  | { t: 'insert'; section: string; item: CanvasItem }
  /** 自己存出去的那一条见到了回音：换成服务端的 key、rev、基线，字不动（之后又打的字照样算改动） */
  | { t: 'bind'; id: string; item: CanvasItem }
  /** 改过没存的一条，服务端也变了（或没了）：标出来让你选 */
  | { t: 'conflict'; id: string; kind: 'changed' | 'gone'; theirs: string }
  /** 自己新写的那一条，服务端说已经有一样的了（并进了已有的那条）：去掉这一行 */
  | { t: 'drop'; id: string }
  /** 清空了字的那一行删掉了（存完了）：这一行变回新写的空行（之后打的字算新记一条） */
  | { t: 'unbind'; id: string };
const contentOf = (e: MemoryEntry): { text: string; kind: CanvasKind; place: string } => ({ text: clean(displayText(e)), kind: e.kind === 'note' ? 'note' : 'rule', place: placeKey(placeOfEntry(e)) });
const matches = (e: MemoryEntry, s: { text: string; kind: CanvasKind; place: string }): boolean => {
  const c = contentOf(e);
  return c.text === s.text && c.kind === s.kind && c.place === s.place;
};
/** 服务端的条目，绑到画布上的这一行：key、rev、基线都换成服务端的，字和现在的去处、类别不动 */
function rebound(it: CanvasItem, e: MemoryEntry, pool: Pick<Pool, 'topics'>): CanvasItem {
  const fresh: CanvasItem = itemOf(e, pool);
  const { sent: _sent, conflict: _c, theirs: _t, confirm: _cf, ...rest } = it;
  return { ...rest, key: fresh.key, code: fresh.code, rev: fresh.rev, base: fresh.base, bkind: fresh.bkind, bplace: fresh.bplace, said: fresh.said, by: fresh.by,
    topicNumber: fresh.topicNumber, overCap: fresh.overCap, why: fresh.why, quote: fresh.quote, at: fresh.at, originTopic: fresh.originTopic, originNumber: fresh.originNumber };
}

/**
 * 新快照怎么并进画布（不盖掉正在打的字）：items 是画布上现在的每一行，baseline 是基线，server 是新快照里所有条目。
 * 没改过的条目跟着服务端走（刷新、去掉、挪节）；改过没存的，服务端没动就留着，服务端也动了就标成冲突（除非服务端的字和你的一样）；
 * 自己存出去的（sent）见到回音就绑上（新记的按 去处 + 类别 + 字 找，挪走的按短码找；服务端说已有一样的就去掉这一行）；
 * 服务端多出来的接在那一节末尾。
 */
export function mergePlan(items: CanvasItem[], baseline: Map<string, CanvasItem>, server: MemoryEntry[], pool: Pick<Pool, 'topics'>): Patch[] {
  const out: Patch[] = [];
  const S = new Map<string, MemoryEntry>(server.filter(onCanvas).map((e) => [e.key, e]));
  const taken = new Set<string>();
  for (const it of items) if (it.key && S.has(it.key) && !(it.sent && it.sent.action === 'move')) taken.add(it.key);
  const byCode = new Map<string, MemoryEntry>();
  for (const e of S.values()) if (e.code) byCode.set(e.code, e);
  const claim = (pred: (e: MemoryEntry) => boolean): MemoryEntry | undefined => {
    for (const e of S.values()) {
      if (!taken.has(e.key) && pred(e)) {
        taken.add(e.key);
        return e;
      }
    }
    return undefined;
  };
  for (const it of items) {
    const b: CanvasItem | undefined = it.key ? baseline.get(it.key) : undefined;
    if (it.sent) {
      const sent = it.sent;
      if (sent.action === 'add') {
        const e: MemoryEntry | undefined = claim((x) => matches(x, sent));
        if (e) out.push({ t: 'bind', id: it.id, item: rebound(it, e, pool) });
        else if ([...S.values()].some((x) => matches(x, sent))) out.push({ t: 'drop', id: it.id });
        continue;
      }
      if (sent.action === 'void') {
        if (!S.has(it.key)) out.push({ t: 'unbind', id: it.id });
        continue;
      }
      if (sent.action === 'move') {
        const e: MemoryEntry | undefined = it.code ? byCode.get(it.code) : undefined;
        if (e && e.key !== it.key && !taken.has(e.key)) {
          taken.add(e.key);
          out.push({ t: 'bind', id: it.id, item: rebound(it, e, pool) });
        } else if (e && e.key === it.key && e.rev !== it.rev) {
          out.push({ t: 'bind', id: it.id, item: rebound(it, e, pool) });
        }
        continue;
      }
      const e: MemoryEntry | undefined = S.get(it.key);
      if (e && e.rev !== it.rev && matches(e, sent)) out.push({ t: 'bind', id: it.id, item: rebound(it, e, pool) });
      continue;
    }
    if (!it.key) continue;
    const e: MemoryEntry | undefined = S.get(it.key);
    const dirty: boolean = dirtyOf(it, b);
    if (!e) {
      if (!dirty) out.push({ t: 'remove', id: it.id });
      else if (it.conflict !== 'gone') out.push({ t: 'conflict', id: it.id, kind: 'gone', theirs: '' });
      continue;
    }
    if (b && e.rev === b.rev) continue;
    if (!dirty) {
      const fresh: CanvasItem = { ...itemOf(e, pool), id: it.id };
      out.push({ t: 'update', id: it.id, item: fresh, section: sectionOf(e) });
    } else if (matches(e, { text: clean(it.text), kind: it.kind, place: placeKey(it.place) })) {
      out.push({ t: 'bind', id: it.id, item: rebound(it, e, pool) });
    } else if (it.conflict !== 'changed' || it.theirs !== displayText(e)) {
      out.push({ t: 'conflict', id: it.id, kind: 'changed', theirs: displayText(e) });
    }
  }
  const onPage = new Set<string>(items.map((it) => it.key).filter(Boolean));
  for (const e of S.values()) {
    if (taken.has(e.key) || onPage.has(e.key)) continue;
    const b: CanvasItem | undefined = baseline.get(e.key);
    if (b && b.rev === e.rev) continue; // 你在这一页删掉的，还没存：不放回来
    out.push({ t: 'insert', section: sectionOf(e), item: itemOf(e, pool) });
  }
  return out;
}
/** 存出去还没认回来、又在页面上删掉了的行（ghosts：那一次存的样子、它当时的 key 和短码）：服务端那条认出来以后记进基线，
 *  它不在页面上，下一次存就把它删掉；别处改过的不算（照常放回来）。返回要记进基线的条目和要从基线拿掉的旧 key */
export function ghostPlan(ghosts: { sent: Sent; key: string; code: string }[], server: MemoryEntry[], onPage: Set<string>, pool: Pick<Pool, 'topics'>): { set: CanvasItem[]; drop: string[]; done: number[] } {
  const S: MemoryEntry[] = server.filter(onCanvas);
  const set: CanvasItem[] = [];
  const drop: string[] = [];
  const done: number[] = [];
  const used = new Set<string>();
  ghosts.forEach((g, i) => {
    let e: MemoryEntry | undefined;
    if (g.sent.action === 'add') e = S.find((x) => !onPage.has(x.key) && !used.has(x.key) && matches(x, g.sent));
    else if (g.sent.action === 'move') e = S.find((x) => x.code === g.code && x.key !== g.key && !onPage.has(x.key) && !used.has(x.key));
    else e = S.find((x) => x.key === g.key && matches(x, g.sent));
    if (!e) return;
    used.add(e.key);
    if (g.key && g.key !== e.key) drop.push(g.key);
    set.push(itemOf(e, pool));
    done.push(i);
  });
  return { set, drop, done };
}

/** 基线里还有、服务端已经没有（或不在画布上）了的 key：删掉的那一行存完了，或别处删了 */
export const goneKeys = (baseline: Map<string, CanvasItem>, server: MemoryEntry[]): string[] => {
  const S = new Set<string>(server.filter(onCanvas).map((e) => e.key));
  return [...baseline.keys()].filter((k) => !S.has(k));
};

/* ---------- 挪到… ---------- */
export interface Dest {
  /** 节 id；还没画出来的专项是 p:<专项>:rule / :note */
  section: string;
  label: string;
  /** 话题一节要挑哪个话题 */
  place?: Place;
  /** 去处不在这张画布上（B3：专项页里提到全局、挪到别的专项，设置里挪进专项）：这一处单独存，存完从画布上拿掉，给一个能撤销的提示 */
  away?: boolean;
  /** 收进二级菜单「挪到别的专项…」「挪进专项…」的一项（label 只写专项名） */
  sub?: boolean;
}
/** 二级菜单的名字：专项页里是“挪到别的专项…”，设置里是“挪进专项…” */
export const subWord = (scope: CanvasScope): string => (scope.startsWith('p:') ? '挪到别的专项…' : '挪进专项…');
/** 挪走以后提示里写的去处 */
export function awayWord(d: Pick<Dest, 'section' | 'label'>): string {
  if (d.section.startsWith('g:')) return d.section === 'g:note' ? '全局 · 工作资料' : '全局 · 长期规矩';
  return `专项「${d.label}」`;
}
/**
 * 「挪到…」的去处：全局两节、各专项（画着的和 index 里别的）的你定的规矩和专项资料、话题（近 30 天有记忆的话题，挑一个）。
 * opts.scope（B3）按页面范围给：
 * - global（设置里）：全局规矩 ↔ 资料、话题（画着的话题组）、「挪进专项…」二级菜单（一个专项一项，类别不变：规矩进你定的规矩、资料进专项资料）；
 * - p:<专项>（专项页里）：本专项你定的规矩 ↔ 专项资料、「提到全局」（类别不变）、「挪到别的专项…」二级菜单。
 * 不在这张画布上的去处带 away。opts.kind 是要挪的那一条现在的类别（缺省按规矩）。
 */
export function destinations(groups: Pick<CanvasGroup, 'key' | 'kind' | 'name' | 'sections'>[], scopes: { key: string; title: string }[], pool: Pick<Pool, 'topics' | 'projects'>,
  opts: { scope?: CanvasScope; kind?: CanvasKind } = {}): Dest[] {
  const scope: CanvasScope = opts.scope ?? 'all';
  const kind: CanvasKind = opts.kind ?? 'rule';
  if (scope !== 'all') {
    const only: string = scope.startsWith('p:') ? scope : '';
    const out: Dest[] = only
      ? [{ section: `${only}:rule`, label: '你定的规矩' }, { section: `${only}:note`, label: '专项资料' }, { section: kind === 'note' ? 'g:note' : 'g:rule', label: '提到全局', away: true }]
      : [{ section: 'g:rule', label: '全局 · 长期规矩' }, { section: 'g:note', label: '全局 · 工作资料' }];
    if (!only) out.push(...topicDests(pool));
    const seen = new Set<string>(only ? [only] : []);
    for (const s of scopes) {
      if (!s.key.startsWith('p:') || s.key.length < 3 || seen.has(s.key)) continue;
      seen.add(s.key);
      out.push({ section: `${s.key}:${kind}`, label: s.title || pool.projects[s.key.slice(2)] || '专项', away: true, sub: true });
    }
    return out;
  }
  const out: Dest[] = [{ section: 'g:rule', label: '全局 · 长期规矩' }, { section: 'g:note', label: '全局 · 工作资料' }];
  const seen = new Set<string>();
  for (const g of groups) {
    if (g.kind !== 'project') continue;
    seen.add(g.key);
    out.push({ section: `${g.key}:rule`, label: `专项「${g.name}」 · 你定的规矩` }, { section: `${g.key}:note`, label: `专项「${g.name}」 · 专项资料` });
  }
  for (const s of scopes) {
    if (!s.key.startsWith('p:') || seen.has(s.key)) continue;
    const name: string = s.title || pool.projects[s.key.slice(2)] || '专项';
    out.push({ section: `${s.key}:rule`, label: `专项「${name}」 · 你定的规矩` }, { section: `${s.key}:note`, label: `专项「${name}」 · 专项资料` });
  }
  out.push(...topicDests(pool));
  return out;
}
/** 话题的去处：近 30 天有记忆的话题（最多 12 个，新的在前），挑一个 */
function topicDests(pool: Pick<Pool, 'topics'>): Dest[] {
  const topics = Object.entries(pool.topics).sort((a, b) => (b[1].number ?? 0) - (a[1].number ?? 0)).slice(0, 12);
  return topics.map(([key, t]) => {
    const tn: string = t.number ? `T${t.number}` : '';
    const name: string = Array.from(t.title).slice(0, 16).join('');
    return { section: 't:rule', label: `话题 ${[tn, name !== tn ? name : ''].filter(Boolean).join(' ')} · 规矩`, place: { scope: 'topic', topic_key: key } };
  });
}
/**
 * 挪到不在这张画布上的去处（away）要存的那一处：这一条放进去处以后（类别、去处跟着去处走，谁定的不变）和它的基线比出 ops：
 * 有 key 的是一处 move（顺带改过的字、类别），新写还没存的是一处 add（记在去处），空行没有改动。超字数、撞了的照 diff 一样拦下（blocked）。
 */
export function awayPlan(it: CanvasItem, b: CanvasItem | undefined, dest: Pick<Dest, 'section'>, limit = TEXT_MAX): Diff {
  const { kind, place } = sectionPlace(dest.section);
  const moved: CanvasItem = settleIn(it, { kind, place: place ?? it.place, said: '' });
  return diff([moved], b && it.key ? new Map([[it.key, b]]) : new Map(), limit);
}
