// 主目录 AGENTS.md 文档块（HomeDoc.tsx）的纯函数：Markdown 切成块、编辑后按块拼回（没动的块一个字节不变，改了的才按编辑器的写法重写）、
// 标准段和「自己的约定」分开、冲突时比对和「在磁盘版基础上合并」、按行对比。
// 编辑器把整份文件重新写一遍会改掉用户原来的写法（列表间的空行、转义、结尾换行），所以没碰过的块原样保留，只有改过的块才用
// 编辑器的 Markdown。不碰 DOM、不引 TipTap：测试直接导入（scripts/workspace.test.mjs），切块要的词法记号由调用方给（marked 的 lexer）。

/* ---------- 切块 ---------- */
/** marked 的一个顶层记号：type 和原文 raw（几个记号的 raw 首尾相接就是全文） */
export interface MdToken { type: string; raw: string }
/** 一块：原文（去掉结尾的换行）、它后面到下一块之间的空白、编辑器认不认（html、表格这类原样当源码块） */
export interface MdBlock { raw: string; sep: string; kind: 'md' | 'raw' }
export interface MdSplit { lead: string; blocks: MdBlock[] }
/** 编辑器画不回原样的块：html（含 <!-- --> 注释）、表格、链接定义，原样当一块等宽的源码 */
const RAW_TYPES: ReadonlySet<string> = new Set(['html', 'table', 'def']);
/** 按顶层记号切块；拼回去和原文不一样（如 \r\n 被词法统一掉了）返回 null，调用方整份当一块改 */
export function splitBlocks(tokens: readonly MdToken[], text: string): MdSplit | null {
  let lead = '';
  const blocks: MdBlock[] = [];
  const pad = (s: string): void => {
    if (blocks.length) blocks[blocks.length - 1].sep += s;
    else lead += s;
  };
  for (const t of tokens) {
    const raw: string = t.raw ?? '';
    if (t.type === 'space' || !raw.trim()) {
      pad(raw);
      continue;
    }
    const body: string = raw.replace(/\s+$/u, '');
    blocks.push({ raw: body, sep: raw.slice(body.length), kind: RAW_TYPES.has(t.type) ? 'raw' : 'md' });
  }
  return lead + blocks.map((b: MdBlock) => b.raw + b.sep).join('') === text ? { lead, blocks } : null;
}
/** 没有词法记号时的粗切（冲突合并、测试用）：代码块外按空行切 */
export function roughBlocks(text: string): string[] {
  const out: string[] = [];
  let cur: string[] = [];
  let fence = false;
  for (const line of text.replace(/\r\n?/gu, '\n').split('\n')) {
    if (/^\s*(```|~~~)/u.test(line)) fence = !fence;
    if (!fence && !line.trim()) {
      if (cur.length) out.push(cur.join('\n'));
      cur = [];
      continue;
    }
    cur.push(line);
  }
  if (cur.length) out.push(cur.join('\n'));
  return out;
}

/* ---------- 拼回 ---------- */
/** 编辑器里连着的一组顶层节点：来自第几块（新加的是 null）和这一组按编辑器写法的 Markdown */
export interface Piece { blk: number | null; md: string }
/** 编辑后的全文：一组的 Markdown 和载入时那块一样（canon[blk]）就用原文，改过的、新加的按编辑器的写法；前后两块原来就挨着时
 *  中间的空白照原文，别的空一行。第一块前的空白照旧，结尾是原文最后一块的就照原文的结尾，不然一个换行；全删了是空串 */
export function assemble(split: MdSplit, pieces: readonly Piece[], canon: readonly string[]): string {
  const live: Piece[] = pieces.filter((p: Piece) => p.md.trim() || (p.blk !== null && split.blocks[p.blk]?.kind === 'raw' && p.md));
  if (!live.length) return '';
  const used = new Set<number>();
  let out: string = split.lead;
  let prev: { same: boolean; blk: number | null } | null = null;
  for (const p of live) {
    const same: boolean = p.blk !== null && !used.has(p.blk) && p.blk < split.blocks.length && p.md === canon[p.blk];
    if (same && p.blk !== null) used.add(p.blk);
    const text: string = same && p.blk !== null ? split.blocks[p.blk].raw : p.md.replace(/\s+$/u, '').replace(/^\n+/u, '');
    // 原来就挨着的两块（改没改都算）：中间的空白照原文；别的空一行
    if (prev) out += prev.blk !== null && p.blk === prev.blk + 1 && split.blocks[prev.blk] ? split.blocks[prev.blk].sep : '\n\n';
    out += text;
    prev = { same, blk: p.blk };
  }
  const last: number | null = prev?.blk ?? null;
  out += last !== null && last === split.blocks.length - 1 ? split.blocks[last].sep : '\n';
  return out;
}

/** 编辑器写 Markdown 时多加的转义去掉：词中间的下划线（app_id、COVEY_HOME）不会变成斜体，不用写成 app\_id；代码里的不动 */
export function lessEscapes(md: string): string {
  let fence = false;
  return md.split('\n').map((line: string) => {
    if (/^\s*(```|~~~)/u.test(line)) fence = !fence;
    if (fence) return line;
    return line.split(/(`[^`]*`)/u).map((part: string) => (part.startsWith('`') ? part : part.replace(/(?<=[\p{L}\p{N}])\\_(?=[\p{L}\p{N}])/gu, '_'))).join('');
  }).join('\n');
}

/* ---------- 标准段（Covey 新建的主目录，或接管后加过的） ---------- */
const RULES_BEGIN = '<!-- covey-home-rules:begin';
const RULES_END = '<!-- covey-home-rules:end -->';
export interface RulesPart {
  /** 开始标记前面的内容（网页不改） */
  prefix: string;
  /** 两个标记连同中间（只读） */
  rules: string;
  /** 结束标记后面「自己的约定」（照 Covey home_files.own_of：结束标记下一行起原样） */
  own: string;
  version: number;
  /** 标准段里的节标题（## 开头的几行） */
  heads: string[];
}
/** 标记恰好一对（照 Covey core/home.py rules_span）时拆开；否则 null（整份可改） */
export function rulesPart(text: string): RulesPart | null {
  const lines: string[] = text.split(/(?<=\n)/u);
  const begins: number[] = [];
  const ends: number[] = [];
  lines.forEach((l: string, i: number) => {
    if (l.trimStart().startsWith(RULES_BEGIN)) begins.push(i);
    if (l.trim() === RULES_END) ends.push(i);
  });
  if (begins.length !== 1 || ends.length !== 1 || begins[0] > ends[0]) return null;
  const [b, e] = [begins[0], ends[0]];
  const mark: RegExpMatchArray | null = lines[b].trimStart().match(/^<!-- covey-home-rules:begin(?: v(\d{1,6}))?/u);
  const heads: string[] = lines.slice(b + 1, e).filter((l: string) => /^##\s/u.test(l)).map((l: string) => l.replace(/^##\s+/u, '').trim());
  return {
    prefix: lines.slice(0, b).join(''),
    rules: lines.slice(b, e + 1).join(''),
    own: lines.slice(e + 1).join(''),
    version: mark?.[1] ? Number(mark[1]) : 0,
    heads,
  };
}
/** 标准段卡片下面那一行：7 节：开工先查常用路径 · 产物放哪 · … */
export const headsLine = (heads: string[]): string => (heads.length ? `共 ${heads.length} 节：${heads.join(' · ')}` : '');

/* ---------- 冲突 ---------- */
const norm = (s: string): string => s.replace(/\s+$/gmu, '').trim();
/** 「在磁盘版基础上合并」：网页上新加或改过的块（打开时的版本里没有的）按顺序追加到磁盘版末尾；没有就是磁盘版本身 */
export function mergeAppend(base: string, web: string, disk: string): { text: string; added: number } {
  const had = new Set<string>([...roughBlocks(base), ...roughBlocks(disk)].map(norm));
  const fresh: string[] = roughBlocks(web).filter((b: string) => b.trim() && !had.has(norm(b)));
  if (!fresh.length) return { text: disk, added: 0 };
  return { text: `${disk.replace(/\s+$/u, '')}${disk.trim() ? '\n\n' : ''}${fresh.join('\n\n')}\n`, added: fresh.length };
}

/* ---------- 按行对比 ---------- */
interface DiffLine { op: '=' | '+' | '-'; text: string }
const CELLS = 4_000_000;
/** a → b 的逐行对比（最长公共子序列；先去掉首尾相同的行，太大时中间整段算删了再加） */
export function lineDiff(a: string, b: string): DiffLine[] {
  const A: string[] = a ? a.replace(/\n$/u, '').split('\n') : [];
  const B: string[] = b ? b.replace(/\n$/u, '').split('\n') : [];
  let s = 0;
  while (s < A.length && s < B.length && A[s] === B[s]) s += 1;
  let e = 0;
  while (e < A.length - s && e < B.length - s && A[A.length - 1 - e] === B[B.length - 1 - e]) e += 1;
  const a2: string[] = A.slice(s, A.length - e);
  const b2: string[] = B.slice(s, B.length - e);
  const head: DiffLine[] = A.slice(0, s).map((t: string) => ({ op: '=', text: t }));
  const tail: DiffLine[] = A.slice(A.length - e).map((t: string) => ({ op: '=', text: t }));
  const n: number = a2.length;
  const m: number = b2.length;
  if (n * m > CELLS) return [...head, ...a2.map((t: string): DiffLine => ({ op: '-', text: t })), ...b2.map((t: string): DiffLine => ({ op: '+', text: t })), ...tail];
  const w: number = m + 1;
  const L = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) L[i * w + j] = a2[i] === b2[j] ? L[(i + 1) * w + j + 1] + 1 : Math.max(L[(i + 1) * w + j], L[i * w + j + 1]);
  }
  const mid: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a2[i] === b2[j]) {
      mid.push({ op: '=', text: a2[i] });
      i += 1;
      j += 1;
    } else if (L[(i + 1) * w + j] >= L[i * w + j + 1]) {
      mid.push({ op: '-', text: a2[i] });
      i += 1;
    } else {
      mid.push({ op: '+', text: b2[j] });
      j += 1;
    }
  }
  while (i < n) mid.push({ op: '-', text: a2[i++] });
  while (j < m) mid.push({ op: '+', text: b2[j++] });
  return [...head, ...mid, ...tail];
}
export const diffStat = (d: readonly DiffLine[]): { added: number; removed: number } =>
  ({ added: d.filter((x: DiffLine) => x.op === '+').length, removed: d.filter((x: DiffLine) => x.op === '-').length });
/** 左右两栏：一行一对，删的只在左边、加的只在右边，连着的删和加并排成“改” */
export interface SideRow { l: string | null; r: string | null; kind: 'same' | 'del' | 'add' | 'mod' }
export function sideBySide(left: string, right: string): SideRow[] {
  const d: DiffLine[] = lineDiff(left, right);
  const out: SideRow[] = [];
  for (let k = 0; k < d.length;) {
    if (d[k].op === '=') {
      out.push({ l: d[k].text, r: d[k].text, kind: 'same' });
      k += 1;
      continue;
    }
    const del: string[] = [];
    const add: string[] = [];
    while (k < d.length && d[k].op === '-') del.push(d[k++].text);
    while (k < d.length && d[k].op === '+') add.push(d[k++].text);
    for (let x = 0; x < Math.max(del.length, add.length); x += 1) {
      const l: string | null = del[x] ?? null;
      const r: string | null = add[x] ?? null;
      out.push({ l, r, kind: l !== null && r !== null ? 'mod' : l !== null ? 'del' : 'add' });
    }
  }
  return out;
}
/** 只留改动附近的几行（上下各 ctx 行），其余并成“… 没变的 N 行” */
export function hunks(d: readonly DiffLine[], ctx = 3): (DiffLine | { op: 'skip'; n: number })[] {
  const keep: boolean[] = d.map(() => false);
  d.forEach((x: DiffLine, i: number) => {
    if (x.op === '=') return;
    for (let k = Math.max(0, i - ctx); k <= Math.min(d.length - 1, i + ctx); k += 1) keep[k] = true;
  });
  const out: (DiffLine | { op: 'skip'; n: number })[] = [];
  let skip = 0;
  d.forEach((x: DiffLine, i: number) => {
    if (keep[i]) {
      if (skip) out.push({ op: 'skip', n: skip });
      skip = 0;
      out.push(x);
    } else skip += 1;
  });
  if (skip) out.push({ op: 'skip', n: skip });
  return out;
}

/* ---------- 保存状态那一行 ---------- */
export type DocPhase = 'idle' | 'dirty' | 'saving' | 'saved' | 'failed' | 'conflict';
const CLAUDE_WORDS: Record<string, string> = {
  same: '已同步 CLAUDE.md',
  symlink: 'CLAUDE.md 是指向它的软链接',
  differs: 'CLAUDE.md 和 AGENTS.md 内容不同，没有同步',
  absent: '',
};
export const claudeWords = (c: string | null | undefined): string => CLAUDE_WORDS[c ?? ''] ?? '';
export function phaseWords(p: DocPhase, o: { claude?: string; error?: string }): string {
  switch (p) {
    case 'dirty': return '未保存';
    case 'saving': return '保存中…';
    case 'failed': return `没存上：${o.error || '稍后再试'}`;
    case 'conflict': return '终端里改过这份文件，网页上的改动没有写入';
    default: return ['已保存', claudeWords(o.claude)].filter(Boolean).join(' · ');
  }
}
