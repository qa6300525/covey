/**
 * 智能 UI 的 ui 块（covey docs/ui.md 2.6，`covey ui`）：回答里 ```ui 围栏的 JSON 组件树。
 * 和 Bridge 的 covey/core/ui_spec.py 一条对一条：同样的校验（上限、组件、输入）、同样的表达式和数字写法，两边都读
 * covey tests/fixtures/ui/ 的样例。表达式没有成员访问、赋值和自定义函数；算不出来（没有这个名字、除以 0、不是有限数）是 null，
 * 显示成 MISSING，不让整块失败。纯函数、不依赖别的模块：node 测试直接转译这个文件。
 */

export const MISSING = '—';
export const LIMITS = { bytes: 24576, nodes: 120, depth: 8, inputs: 20, rows: 200, series: 6, points: 100, slices: 12, kv: 50, expr: 500, text: 4000, power: 1000, digits: 12 };
const CONTAINERS = ['stack', 'grid', 'card'];
const CONTENT = ['heading', 'text', 'markdown', 'metric', 'key_value', 'table', 'progress', 'callout', 'chart'];
export const INPUTS = ['segmented', 'select', 'slider', 'switch'];
const TYPES = [...CONTAINERS, ...CONTENT, ...INPUTS, 'button'];
export const CHARTS = ['bar', 'line', 'pie'];
const ID = /^[A-Za-z_][A-Za-z0-9_]{0,31}$/u;
const TEMPLATE = /\{\{(.+?)\}\}/gu;

export type Value = number | string | boolean;
export type Names = Record<string, Value>;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type UiNode = Record<string, any>;
export interface UiSpec {
  title: string;
  summary: string;
  constants: Names;
  root: UiNode;
}

class ExprError extends Error {}
export class SpecError extends Error {}

type Token = ['num', number] | ['str', string] | ['bool', boolean] | ['name', string] | ['op', string] | ['end', null];
const TOKEN =
  /\s*(?:(\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+)?)|('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|([A-Za-z_][A-Za-z0-9_]*)|(\|\||&&|==|!=|<=|>=|[-+*/%<>!?:(),]))/y;

function tokens(text: string): Token[] {
  const out: Token[] = [];
  let at = 0;
  while (at < text.length) {
    if (!text.slice(at).trim()) break;
    TOKEN.lastIndex = at;
    const m = TOKEN.exec(text);
    if (!m) throw new ExprError(`看不懂第 ${at + 1} 个字符`);
    if (m[1] !== undefined) out.push(['num', Number(m[1])]);
    else if (m[2] !== undefined) out.push(['str', m[2].slice(1, -1).replace(/\\(.)/gu, '$1')]);
    else if (m[3] !== undefined) out.push(m[3] === 'true' || m[3] === 'false' ? ['bool', m[3] === 'true'] : ['name', m[3]]);
    else out.push(['op', m[4]]);
    at = TOKEN.lastIndex;
  }
  return out;
}

/** 四舍五入时一半远离零（和 Bridge 的 _round 一样），-0 统一成 0 */
function roundAway(x: number, digits = 0): number {
  const d: number = Math.trunc(digits);
  if (Math.abs(d) > LIMITS.digits) throw new ExprError(`小数位数不能超过 ${LIMITS.digits}`);
  if (d >= 0 && Math.abs(x) >= 1e16) return x;
  const scale = 10 ** d;
  const r = Math.floor(Math.abs(x) * scale + 0.5) / scale;
  if (r === 0) return 0;
  return x < 0 ? -r : r;
}

function nums(...values: Value[]): number[] {
  for (const v of values) if (typeof v !== 'number') throw new ExprError('要数字');
  return values as number[];
}

function decimals(x: number, digits: number): string {
  const d: number = Math.trunc(digits);
  if (d < 0 || d > LIMITS.digits) throw new ExprError(`fixed 的小数位数要在 0 到 ${LIMITS.digits} 之间`);
  if (Math.abs(x) >= 1e21) return show(x);
  return (x === 0 ? 0 : x).toFixed(d);
}

const FUNCTIONS: Record<string, (...a: Value[]) => Value> = {
  round: (x, d = 0) => roundAway(...(nums(x, d) as [number, number])),
  fixed: (x, d = 0) => {
    const [a, b] = nums(x, d);
    return decimals(roundAway(a, b), b);
  },
  floor: (x) => Math.floor(nums(x)[0]),
  ceil: (x) => Math.ceil(nums(x)[0]),
  abs: (x) => Math.abs(nums(x)[0]),
  min: (...xs) => {
    if (!xs.length) throw new ExprError('min 要参数');
    return Math.min(...nums(...xs));
  },
  max: (...xs) => {
    if (!xs.length) throw new ExprError('max 要参数');
    return Math.max(...nums(...xs));
  },
  clamp: (x, lo, hi) => {
    const [a, b, c] = nums(x, lo, hi);
    return Math.min(Math.max(a, b), c);
  },
  pow: (a, b) => {
    const [x, y] = nums(a, b);
    if (Math.abs(y) > LIMITS.power) throw new ExprError(`pow 的指数不能超过 ${LIMITS.power}`);
    return Math.pow(x, y);
  },
  sqrt: (x) => {
    const [a] = nums(x);
    if (a < 0) throw new ExprError('sqrt 用错了');
    return Math.sqrt(a);
  },
  log: (x) => logOf(Math.log, x),
  log2: (x) => logOf(Math.log2, x),
  log10: (x) => logOf(Math.log10, x),
};
const ARITY: Record<string, [number, number]> = {
  round: [1, 2], fixed: [1, 2], floor: [1, 1], ceil: [1, 1], abs: [1, 1], min: [1, 99], max: [1, 99], clamp: [3, 3],
  pow: [2, 2], sqrt: [1, 1], log: [1, 1], log2: [1, 1], log10: [1, 1],
};

function logOf(f: (n: number) => number, x: Value): number {
  const [a] = nums(x);
  if (a <= 0) throw new ExprError('log 用错了');
  return f(a);
}

type Tree = ['lit', Value] | ['name', string] | ['call', string, Tree[]] | ['un', string, Tree] | ['bin', string, Tree, Tree] | ['if', Tree, Tree, Tree];
const LEVELS: string[][] = [['||'], ['&&'], ['==', '!='], ['<', '<=', '>', '>='], ['+', '-'], ['*', '/', '%']];

class Parser {
  at = 0;
  depth = 0;
  private toks: Token[];
  constructor(toks: Token[]) {
    this.toks = toks;
  }
  peek(): Token {
    return this.toks[this.at] ?? ['end', null];
  }
  isOp(op: string): boolean {
    const t = this.peek();
    return t[0] === 'op' && t[1] === op;
  }
  take(op?: string): Token {
    if (op !== undefined && !this.isOp(op)) throw new ExprError(`这里要 ${op}`);
    const t = this.peek();
    this.at += 1;
    return t;
  }
  whole(): Tree {
    const t = this.expr();
    if (this.peek()[0] !== 'end') throw new ExprError('多了东西');
    return t;
  }
  expr(): Tree {
    this.depth += 1;
    if (this.depth > 30) throw new ExprError('嵌套太深');
    let t = this.binary(0);
    if (this.isOp('?')) {
      this.take();
      const yes = this.expr();
      this.take(':');
      t = ['if', t, yes, this.expr()];
    }
    this.depth -= 1;
    return t;
  }
  binary(level: number): Tree {
    if (level === LEVELS.length) return this.unary();
    let left = this.binary(level + 1);
    for (;;) {
      const t = this.peek();
      if (t[0] !== 'op' || !LEVELS[level].includes(t[1])) return left;
      this.take();
      left = ['bin', t[1], left, this.binary(level + 1)];
    }
  }
  unary(): Tree {
    if (this.isOp('-') || this.isOp('!')) {
      const op = this.take()[1] as string;
      return ['un', op, this.unary()];
    }
    return this.primary();
  }
  primary(): Tree {
    const [kind, value] = this.take();
    if (kind === 'num' || kind === 'str' || kind === 'bool') return ['lit', value as Value];
    if (kind === 'name') {
      if (!this.isOp('(')) return ['name', value as string];
      this.take();
      const args: Tree[] = [];
      while (!this.isOp(')')) {
        args.push(this.expr());
        if (this.isOp(',')) this.take();
        else if (!this.isOp(')')) throw new ExprError('参数之间要逗号');
      }
      this.take(')');
      if (!(value as string in FUNCTIONS)) throw new ExprError(`没有函数 ${value}`);
      return ['call', value as string, args];
    }
    if (kind === 'op' && value === '(') {
      const inner = this.expr();
      this.take(')');
      return inner;
    }
    throw new ExprError('缺东西');
  }
}

export function truthy(v: Value | null | undefined): boolean {
  return !(v === 0 || v === '' || v === false || v === null || v === undefined);
}

const kindOf = (v: Value): string => (typeof v === 'boolean' ? 'bool' : typeof v === 'number' ? 'number' : 'string');

function run(t: Tree, names: Names): Value {
  switch (t[0]) {
    case 'lit':
      return t[1];
    case 'name':
      if (!Object.prototype.hasOwnProperty.call(names, t[1])) throw new ExprError(`没有 ${t[1]}`);
      return names[t[1]];
    case 'if':
      return run(truthy(run(t[1], names)) ? t[2] : t[3], names);
    case 'un': {
      const v = run(t[2], names);
      return t[1] === '!' ? !truthy(v) : -nums(v)[0];
    }
    case 'call': {
      const [lo, hi] = ARITY[t[1]];
      if (t[2].length < lo || t[2].length > hi) throw new ExprError(`${t[1]} 用错了`);
      return FUNCTIONS[t[1]](...t[2].map((a: Tree) => run(a, names)));
    }
    default: {
      const op = t[1];
      const left = run(t[2], names);
      if (op === '||') return truthy(left) || truthy(run(t[3], names));
      if (op === '&&') return truthy(left) && truthy(run(t[3], names));
      const right = run(t[3], names);
      if (op === '==' || op === '!=') {
        const same = kindOf(left) === kindOf(right) && left === right;
        return op === '==' ? same : !same;
      }
      if (op === '+' && (typeof left === 'string' || typeof right === 'string')) return show(left) + show(right);
      if (['<', '<=', '>', '>='].includes(op)) {
        if (kindOf(left) !== kindOf(right) || kindOf(left) === 'bool') throw new ExprError('比较两边要同是数字或同是文字');
        const l = left as number | string;
        const r = right as number | string;
        return op === '<' ? l < r : op === '<=' ? l <= r : op === '>' ? l > r : l >= r;
      }
      const [a, b] = nums(left, right);
      if ((op === '/' || op === '%') && b === 0) throw new ExprError('除以 0');
      return op === '+' ? a + b : op === '-' ? a - b : op === '*' ? a * b : op === '/' ? a / b : a % b;
    }
  }
}

function tree(text: unknown): Tree {
  if (typeof text !== 'string' || !text.trim()) throw new ExprError('表达式要是非空字符串');
  if (text.length > LIMITS.expr) throw new ExprError(`表达式超过 ${LIMITS.expr} 个字符`);
  return new Parser(tokens(text)).whole();
}

/** 表达式在 names 下的值；算不出来是 null */
export function evaluate(text: unknown, names: Names): Value | null {
  try {
    const v = run(tree(text), names);
    return typeof v === 'number' && !Number.isFinite(v) ? null : v;
  } catch {
    return null;
  }
}

function namesIn(t: Tree, found: Set<string>): Set<string> {
  if (t[0] === 'name') found.add(t[1]);
  else if (t[0] === 'call') t[2].forEach((a: Tree) => namesIn(a, found));
  else if (t[0] === 'un') namesIn(t[2], found);
  else if (t[0] === 'bin') {
    namesIn(t[2], found);
    namesIn(t[3], found);
  } else if (t[0] === 'if') [t[1], t[2], t[3]].forEach((a: Tree) => namesIn(a, found));
  return found;
}

/** 表达式读不了的原因（写法错、名字不认识）；读得了是空串 */
export function checkExpr(text: unknown, names: Set<string>): string {
  let t: Tree;
  try {
    t = tree(text);
  } catch (e) {
    return (e as Error).message;
  }
  const unknown: string[] = [...namesIn(t, new Set())].filter((n: string) => !names.has(n)).sort();
  return unknown.length ? `没有 ${unknown[0]}（只能用输入的 id 和 constants）` : '';
}

/** 值写成字：整数不带小数点，其余最多 6 位小数，1e21 起写成 1e+21；真假写“是 / 否”；null 是 MISSING */
export function show(v: Value | null | undefined): string {
  if (v === null || v === undefined) return MISSING;
  if (typeof v === 'boolean') return v ? '是' : '否';
  if (typeof v === 'number') {
    if (Math.abs(v) >= 1e21) return String(v);
    if (Number.isInteger(v)) return String(v === 0 ? 0 : v);
    const out: string = decimals(v, 6).replace(/0+$/u, '').replace(/\.$/u, '');
    return out === '-0' ? '0' : out;
  }
  return v;
}

/** 字里的每个 {{ 表达式 }} 换成它的值 */
export function fill(text: unknown, names: Names): string {
  return String(text ?? '').replace(TEMPLATE, (_: string, inner: string) => show(evaluate(inner.trim(), names)));
}

/* ---------- 规格 ---------- */

function options(node: UiNode, path: string): { label: string; value: Value }[] {
  const raw = node.options;
  if (!Array.isArray(raw) || raw.length < 2 || raw.length > 50) throw new SpecError(`${path}.options 要 2 到 50 个选项`);
  const out = raw.map((o: unknown, n: number) => {
    const value = o !== null && typeof o === 'object' ? (o as UiNode).value : o;
    const label = o !== null && typeof o === 'object' ? ((o as UiNode).label ?? value) : o;
    if (typeof value === 'boolean' || !['number', 'string'].includes(typeof value) || !String(label).trim()) {
      throw new SpecError(`${path}.options[${n}] 要数字或文字`);
    }
    return { label: typeof label === 'string' ? label : show(label as Value), value: value as Value };
  });
  if (new Set(out.map((o: { value: Value }) => JSON.stringify(o.value))).size !== out.length) throw new SpecError(`${path}.options 有重复的值`);
  return out;
}

const isNum = (v: unknown): v is number => typeof v === 'number';

function input(node: UiNode, path: string): void {
  const kind: string = node.type;
  if (kind === 'segmented' || kind === 'select') {
    node.options = options(node, path);
    const values: Value[] = node.options.map((o: { value: Value }) => o.value);
    node.default = node.default ?? values[0];
    if (!values.some((v: Value) => kindOf(v) === kindOf(node.default) && v === node.default)) throw new SpecError(`${path}.default 不在 options 里`);
  } else if (kind === 'slider') {
    for (const key of ['min', 'max']) if (!isNum(node[key])) throw new SpecError(`${path}.${key} 要数字`);
    const step = node.step ?? 1;
    if (!isNum(step) || step <= 0) throw new SpecError(`${path}.step 要正数`);
    node.step = step;
    const dflt = node.default ?? node.min ?? 0;
    if (!isNum(dflt)) throw new SpecError(`${path}.default 要数字`);
    if (!(node.min <= dflt && dflt <= node.max)) throw new SpecError(`${path}.default 要在 min 和 max 之间`);
    node.default = dflt;
  } else node.default = Boolean(node.default ?? false);
}

function walk(node: unknown, path: string, depth: number, seen: { nodes: number; ids: Set<string> }): void {
  if (node === null || typeof node !== 'object' || Array.isArray(node) || typeof (node as UiNode).type !== 'string') {
    throw new SpecError(`${path} 要是带 type 的对象`);
  }
  const n = node as UiNode;
  const kind: string = n.type;
  if (!TYPES.includes(kind)) throw new SpecError(`${path}.type 没有 ${kind}（能用：${TYPES.join('、')}）`);
  if (depth > LIMITS.depth) throw new SpecError(`${path} 嵌套超过 ${LIMITS.depth} 层`);
  seen.nodes += 1;
  if (seen.nodes > LIMITS.nodes) throw new SpecError(`组件超过 ${LIMITS.nodes} 个`);
  if (INPUTS.includes(kind)) {
    const id = n.id;
    if (typeof id !== 'string' || !ID.test(id) || id in FUNCTIONS || id === 'true' || id === 'false') throw new SpecError(`${path}.id 要是英文字母开头的名字`);
    if (seen.ids.has(id)) throw new SpecError(`${path}.id ${id} 重复了`);
    seen.ids.add(id);
    if (seen.ids.size > LIMITS.inputs) throw new SpecError(`输入超过 ${LIMITS.inputs} 个`);
    input(n, path);
  }
  if (CONTAINERS.includes(kind)) {
    if (!Array.isArray(n.children) || !n.children.length) throw new SpecError(`${path}.children 要是非空列表`);
    if (kind === 'grid') {
      const columns = n.columns ?? 2;
      if (![1, 2, 3, 4].includes(columns)) throw new SpecError(`${path}.columns 只能是 1 到 4`);
      n.columns = columns;
    }
    n.children.forEach((c: unknown, k: number) => walk(c, `${path}.children[${k}]`, depth + 1, seen));
  } else if (kind === 'table') {
    if (!Array.isArray(n.columns) || !n.columns.length || !Array.isArray(n.rows)) throw new SpecError(`${path} 要有 columns 和 rows`);
    if (n.rows.length > LIMITS.rows) throw new SpecError(`${path}.rows 超过 ${LIMITS.rows} 行`);
    if (n.rows.some((r: unknown) => !Array.isArray(r))) throw new SpecError(`${path}.rows 每行要是列表`);
  } else if (kind === 'chart') {
    if (!CHARTS.includes(n.kind)) throw new SpecError(`${path}.kind 只能是 ${CHARTS.join('、')}`);
    if (!Array.isArray(n.series) || n.series.length < 1 || n.series.length > LIMITS.series) throw new SpecError(`${path}.series 要 1 到 ${LIMITS.series} 组`);
    if (!Array.isArray(n.labels) || !n.labels.length) throw new SpecError(`${path}.labels 要是非空列表`);
    const cap: number = n.kind === 'pie' ? LIMITS.slices : LIMITS.points;
    if (n.labels.length > cap) throw new SpecError(`${path}.labels 超过 ${cap} 个`);
    n.series.forEach((s: UiNode, k: number) => {
      if (s === null || typeof s !== 'object' || !Array.isArray(s.values) || s.values.length !== n.labels.length) {
        throw new SpecError(`${path}.series[${k}].values 要和 labels 一样长`);
      }
      if (s.values.some((v: unknown) => typeof v === 'boolean' || (v !== null && !['number', 'string'].includes(typeof v)))) {
        throw new SpecError(`${path}.series[${k}].values 每项要是数字、表达式或空`);
      }
    });
  } else if (kind === 'key_value') {
    if (!Array.isArray(n.items) || n.items.length < 1 || n.items.length > LIMITS.kv ||
      n.items.some((it: unknown) => it === null || typeof it !== 'object' || Array.isArray(it))) {
      throw new SpecError(`${path}.items 要 1 到 ${LIMITS.kv} 个对象`);
    }
  } else if (kind === 'progress') {
    const top = n.max ?? 1;
    if (!isNum(top) || top <= 0) throw new SpecError(`${path}.max 要正数`);
  } else if (kind === 'button') {
    const url = String(n.url ?? '');
    if (n.action !== 'open' || !url.startsWith('https://') || url.length <= 8 || /\s/u.test(url)) {
      throw new SpecError(`${path} 现在只能是 action=open、url 以 https:// 开头的按钮`);
    }
  }
  for (const key of ['text', 'label', 'title', 'summary']) {
    if (key in n && ((!['string', 'number'].includes(typeof n[key])) || String(n[key]).length > LIMITS.text)) {
      throw new SpecError(`${path}.${key} 要是不超过 ${LIMITS.text} 个字的文字`);
    }
  }
}

function exprs(node: UiNode, path: string): [string, unknown][] {
  const found: [string, unknown][] = [];
  for (const key of ['expr', 'visible_if', 'tone_expr']) if (key in node) found.push([`${path}.${key}`, node[key]]);
  for (const key of ['text', 'label', 'title', 'suffix', 'prefix']) {
    if (typeof node[key] === 'string') for (const m of node[key].matchAll(TEMPLATE)) found.push([`${path}.${key}`, m[1].trim()]);
  }
  (node.items ?? []).forEach((it: UiNode, k: number) => {
    if (it && typeof it === 'object' && 'expr' in it) found.push([`${path}.items[${k}].expr`, it.expr]);
  });
  (node.series ?? []).forEach((s: UiNode, k: number) =>
    (s.values ?? []).forEach((v: unknown, i: number) => {
      if (typeof v === 'string') found.push([`${path}.series[${k}].values[${i}]`, v]);
    }),
  );
  (node.rows ?? []).forEach((row: unknown[], k: number) =>
    row.forEach((cell: unknown) => {
      if (typeof cell === 'string') for (const m of cell.matchAll(TEMPLATE)) found.push([`${path}.rows[${k}]`, m[1].trim()]);
    }),
  );
  (node.children ?? []).forEach((c: UiNode, k: number) => found.push(...exprs(c, `${path}.children[${k}]`)));
  return found;
}

/** ```ui 块正文的规格（标题、说明、常量、根）：校验过、输入补好了选项和默认值；不对就抛 SpecError 说哪里不对 */
export function parseUi(text: string): UiSpec {
  if (new TextEncoder().encode(text).length > LIMITS.bytes) throw new SpecError(`超过 ${LIMITS.bytes / 1024} KB`);
  let spec: unknown;
  try {
    spec = JSON.parse(text);
  } catch (e) {
    throw new SpecError(`不是合法的 JSON：${(e as Error).message}`);
  }
  if (spec === null || typeof spec !== 'object' || Array.isArray(spec)) throw new SpecError('要是一个 JSON 对象');
  const s = spec as UiNode;
  if (typeof s.title !== 'string' || !s.title.trim() || s.title.length > 80) throw new SpecError('title 要是 1 到 80 个字的文字');
  const constants = s.constants ?? {};
  if (constants === null || typeof constants !== 'object' || Array.isArray(constants) || Object.keys(constants).length > 50 ||
    Object.entries(constants).some(([k, v]: [string, unknown]) => !ID.test(k) || typeof v === 'boolean' || !['number', 'string'].includes(typeof v))) {
    throw new SpecError('constants 要是不超过 50 个“名字: 数字或文字”');
  }
  if ('summary' in s && typeof s.summary !== 'string') throw new SpecError('summary 要是文字');
  const seen = { nodes: 0, ids: new Set<string>() };
  walk(s.root, 'root', 1, seen);
  const clash: string[] = [...seen.ids].filter((id: string) => id in constants).sort();
  if (clash.length) throw new SpecError(`输入的 id 和 constants 重名：${clash.join('、')}`);
  const names = new Set<string>([...seen.ids, ...Object.keys(constants)]);
  for (const [path, expr] of exprs(s.root, 'root')) {
    const why: string = checkExpr(expr, names);
    if (why) throw new SpecError(`${path}：${why}`);
  }
  return { title: s.title.trim(), summary: String(s.summary ?? '').trim(), constants: constants as Names, root: s.root };
}

export function inputsOf(node: UiNode): UiNode[] {
  const found: UiNode[] = INPUTS.includes(node.type) ? [node] : [];
  for (const c of node.children ?? []) found.push(...inputsOf(c));
  return found;
}

export function defaults(spec: UiSpec): Names {
  return Object.fromEntries(inputsOf(spec.root).map((n: UiNode) => [n.id, n.default]));
}

/** 表达式读的名字：常量、每个输入的默认值，再用 values（输入现在的值）盖上去 */
export function namesOf(spec: UiSpec, values: Names = {}): Names {
  const current: Names = defaults(spec);
  for (const [k, v] of Object.entries(values)) if (k in current) current[k] = v;
  return { ...spec.constants, ...current };
}

/** 每个指标和 key_value 项的“标签：值”，按顺序（和 Bridge 的 metric_lines 一样） */
export function metricLines(spec: UiSpec, values: Names = {}): string[] {
  const names: Names = namesOf(spec, values);
  const out: string[] = [];
  const visit = (node: UiNode): void => {
    if (node.visible_if !== undefined && !truthy(evaluate(node.visible_if, names))) return;
    if (node.type === 'metric') {
      const v = 'expr' in node ? evaluate(node.expr, names) : node.value;
      out.push(`${fill(node.label ?? '', names)}：${fill(node.prefix ?? '', names)}${show(v)}${fill(node.suffix ?? '', names)}`);
    } else if (node.type === 'key_value') {
      for (const it of node.items ?? []) out.push(`${fill(it.label ?? '', names)}：${show('expr' in it ? evaluate(it.expr, names) : it.value)}`);
    }
    for (const c of node.children ?? []) visit(c);
  };
  visit(spec.root);
  return out;
}
