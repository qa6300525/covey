// v68：搜索词怎么拆、一个词算不算中（docs/web.md 数据约定 v68）。服务端 /api/search 照它拼查询，页面 ⌘K 照它在本地秒搜，
// 两边说法一样：空格分开的几个词都要中（大小写不分）；T514、#514 只认话题号（正文里照字面找“t514”）；纯数字 514 既认话题号也照字面找。
// 纯函数，单测在 scripts/search.test.mjs。

/** 一次最多认几个词、一个词最多几个字、整句最多几个字（多的不认，页面上照说） */
export const SEARCH_TERMS_MOST = 6;
export const SEARCH_TERM_CHARS = 64;
export const SEARCH_QUERY_CHARS = 200;

export interface SearchTerm {
  /** 小写后的字（T514、#514 都是 t514） */
  text: string;
  /** 能当话题号时的号：T514、#514、纯数字 514 都是 514；别的是 null */
  number: number | null;
  /** 写成 T 号（T514、#514）：话题级只认号，不按标题字面算 */
  code: boolean;
}

const CODE_RE = /^[t#](\d{1,6})$/u;
const DIGITS_RE = /^\d{1,6}$/u;

/** 拆一句搜索词：NFKC（全角数字、字母变半角）、小写、按空白分开、去重；“T 514”这样号和 T 分开写的并成 t514 */
export function searchTerms(q: string): SearchTerm[] {
  const line: string = Array.from(String(q ?? '').normalize('NFKC').toLowerCase()).slice(0, SEARCH_QUERY_CHARS).join('');
  const words: string[] = line.replace(/(^|\s)([t#])\s+(\d{1,6})(?=\s|$)/gu, '$1$2$3').split(/\s+/u).filter(Boolean);
  const out: SearchTerm[] = [];
  const seen = new Set<string>();
  for (const raw of words) {
    const word: string = Array.from(raw).slice(0, SEARCH_TERM_CHARS).join('');
    const code: RegExpExecArray | null = CODE_RE.exec(word);
    const text: string = code ? `t${code[1]}` : word;
    if (seen.has(text)) continue;
    seen.add(text);
    const n: number | null = code ? Number(code[1]) : DIGITS_RE.test(word) ? Number(word) : null;
    out.push({ text, number: n !== null && n > 0 ? n : null, code: !!code });
    if (out.length >= SEARCH_TERMS_MOST) break;
  }
  return out;
}

/** 话题级算中：每个词都要中号（T 号、纯数字）或这段字（标题、要点、专项名……，调用方已小写） */
export function termsHitTopic(terms: readonly SearchTerm[], number: number | null, hay: string): boolean {
  if (!terms.length) return false;
  return terms.every((t: SearchTerm) => (t.number !== null && number === t.number) || (!t.code && hay.includes(t.text)));
}

/** 一段字里每个词命中的位置，拆成 [字, 是否命中]：页面高亮用，几个词各自都标出来，重叠的并起来 */
export function markParts(text: string, terms: readonly SearchTerm[]): Array<[string, boolean]> {
  const low: string = text.toLowerCase();
  const on: boolean[] = new Array<boolean>(text.length).fill(false);
  for (const t of terms) {
    if (!t.text) continue;
    for (let i = low.indexOf(t.text); i >= 0; i = low.indexOf(t.text, i + t.text.length)) on.fill(true, i, i + t.text.length);
  }
  const out: Array<[string, boolean]> = [];
  let start = 0;
  for (let i = 1; i <= text.length; i += 1) {
    if (i === text.length || on[i] !== on[start]) {
      out.push([text.slice(start, i), on[start] ?? false]);
      start = i;
    }
  }
  return out.filter(([s]) => s.length > 0);
}
