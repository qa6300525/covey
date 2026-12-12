/**
 * 中文 Markdown 兼容、排版与往返辅助（纯函数，无 DOM 依赖）：
 * 1. 共用围栏代码块与行内代码切分，支持嵌套列表与引用块内缩进围栏；
 * 2. 清理富文本序列化产出的多余词中下划线转义与实体，单遍替换保护字面实体、HTML 标签与块首 >；
 * 3. 在 O(n) 线性时间内修复 CommonMark 边界规则下，中文/中文标点紧邻强调（**、*、~~）的失效问题，不误伤算式与英文标识符；
 * 4. 全量递归清理 mdast 与 TipTap JSON（含表格 attrs.raw、图片 alt、代码块、HTML 块）中的哨兵字符；
 * 5. 提供防代码/diff/YAML/shell/日志误判的纯文本 Markdown 识别与简易表格预览解析。
 */

export interface CjkPrepared {
  text: string;
  sentinel: string;
}

export interface MdastLike {
  type: string;
  value?: string;
  alt?: string;
  title?: string;
  children?: MdastLike[];
}

export interface ParsedTablePreview {
  headers: string[];
  rows: string[][];
}

export interface FenceState {
  char: '`' | '~';
  len: number;
  indent: number;
  quoteDepth: number;
}

/** 超过该长度的极端粘贴/超长文本跳过中文强调边界修补，保证主线程耗时恒定在毫秒级 */
export const MAX_CJK_FIX_CHARS = 120_000;
const MAX_SEGMENT_RUNS = 8_000;
const MAX_PASTE_MD_CHARS = 50_000;
const MAX_PASTE_SCAN_LINES = 200;

const SPACE_RE = /\s/u;
const PUNCT_RE = /[\p{P}\p{S}]/u;
const CJK_CHAR_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
const CJK_PUNCT_RE = /[\u3000-\u303F\uFF00-\uFFEF\u2018-\u201F\u2026\u2014\u2013\u00B7]/u;

const isSpace = (ch: string): boolean => !ch || SPACE_RE.test(ch);
const isPunct = (ch: string): boolean => Boolean(ch) && PUNCT_RE.test(ch);
const isWord = (ch: string): boolean => Boolean(ch) && !SPACE_RE.test(ch) && !PUNCT_RE.test(ch);
const isCjkChar = (ch: string): boolean => Boolean(ch) && CJK_CHAR_RE.test(ch);
const isCjkPunct = (ch: string): boolean => Boolean(ch) && CJK_PUNCT_RE.test(ch);

/**
 * 富文本实时输入规则正则（供 RichText 的 CjkMarkdownInput 与行为单测共用）：
 * - 仅在紧贴中文字符或中文标点时触发，不放宽下划线（__ / _ 留给 StarterKit 标准空白边界规则，避免误伤 在__init__、删掉_tmp_）；
 * - 单星号斜体要求内容以中文引号/书名号/反引号起头，避免 面积=长*宽* 误变斜体。
 */
export const CJK_INPUT_PATTERNS = {
  bold: /(?<=[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\u3000-\u303F\uFF00-\uFFEF\u2018-\u201F])(\*\*(?!\s)([^*]+?(?<!\s))\*\*)$/u,
  italic: /(?<=[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\u3000-\u303F\uFF00-\uFFEF\u2018-\u201F])(\*(?=[“‘《「『【`])([^*]+?(?<!\s))\*)$/u,
  strike: /(?<=[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\u3000-\u303F\uFF00-\uFFEF\u2018-\u201F])(~~(?!\s)([^~]+?(?<!\s))~~)$/u,
} as const;

/** 推进一行围栏代码块状态：支持嵌套列表（4+ 空格）与引用块内的缩进围栏，同时排除含反引号的行内三反引号 */
export function stepFenceLine(line: string, state: FenceState | null): { next: FenceState | null; inside: boolean } {
  if (!state) {
    const m: RegExpExecArray | null = /^([ \t]*(?:>[ \t]*)*)(`{3,}|~{3,})(.*)$/u.exec(line);
    if (!m) return { next: null, inside: false };
    const prefix: string = m[1];
    const mark: string = m[2];
    const info: string = m[3];
    const ch = mark[0] as '`' | '~';
    if (ch === '`' && info.includes('`')) return { next: null, inside: false };
    const quoteDepth: number = (prefix.match(/>/gu) ?? []).length;
    const tailSpaces: string = prefix.includes('>') ? prefix.slice(prefix.lastIndexOf('>') + 1) : prefix;
    const indent: number = tailSpaces.replace(/\t/gu, '    ').length;
    return { next: { char: ch, len: mark.length, indent, quoteDepth }, inside: true };
  }
  const closeM: RegExpExecArray | null = /^([ \t]*(?:>[ \t]*)*)(`{3,}|~{3,})[ \t]*$/u.exec(line);
  if (closeM) {
    const prefix: string = closeM[1];
    const mark: string = closeM[2];
    const quoteDepth: number = (prefix.match(/>/gu) ?? []).length;
    const tailSpaces: string = prefix.includes('>') ? prefix.slice(prefix.lastIndexOf('>') + 1) : prefix;
    const indent: number = tailSpaces.replace(/\t/gu, '    ').length;
    if (
      mark[0] === state.char
      && mark.length >= state.len
      && quoteDepth === state.quoteDepth
      && indent <= state.indent + 3
    ) {
      return { next: null, inside: true };
    }
  }
  return { next: state, inside: true };
}

/** 扫描从 start 起的行内代码反引号片段；未闭合返回连续反引号结束位置且 closed=false */
export function scanInlineCodeSpan(str: string, start: number): { end: number; closed: boolean } {
  const n: number = str.length;
  let j: number = start;
  while (j < n && str[j] === '`') j += 1;
  const tickLen: number = j - start;
  let k: number = j;
  while (k < n) {
    if (str[k] === '`') {
      let m: number = k;
      while (m < n && str[m] === '`') m += 1;
      if (m - k === tickLen) return { end: m, closed: true };
      k = m;
    } else {
      k += 1;
    }
  }
  return { end: j, closed: false };
}

const BLOCK_PREFIX_RE = /^(?:[ \t]*(?:>(?:[ \t]+|$)|(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?))*[ \t]*/u;
const HTML_ENTITY_AFTER_AMP_RE = /^(?:[A-Za-z][A-Za-z0-9]{1,31}|#\d{1,7}|#x[0-9a-fA-F]{1,6});/u;
const HTML_OPEN_AFTER_LT_RE = /^[A-Za-z/!?]/u;
const HTML_TAG_OR_AUTOLINK_RE =
  /^&lt;(?:\/?[A-Za-z][A-Za-z0-9-]*(?:(?:\s(?:[^&\n<>]|&(?!gt;|lt;))*)?\/?(?:&gt;|>))|![A-Z][^\n<>]*(?:&gt;|>)|[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*?(?:&gt;|>)|[^\s<>@]+@[^\s<>@]+(?:&gt;|>))/u;

/**
 * 清理编辑器序列化出的 Markdown（发出去、存草稿都用这份）：
 * - 围栏代码块（含嵌套列表与引用内缩进围栏）与行内代码原样保留；
 * - 合并多余空行、去尾部空行、清理词中多余下划线转义；
 * - 单遍反解非代码区的 HTML 实体：保护块首/列表项首 &gt;（防误变引用块）、保护后接实体名的 &amp;（防改写字面 &lt;/&copy;/&#60;）、
 *   保护形如 HTML 标签/自动链接的 &lt;...&gt;（允许属性含 &amp;），并对紧跟字母或 /!? 的 &lt; 保留转义（防段首不完整 HTML 吞后续段落）。
 */
export function tidyMarkdown(md: string): string {
  const cleanPlainChunk = (chunk: string, lineStart: boolean): string => {
    const s: string = chunk.replace(/(?<=[\p{L}\p{N}])\\_(?=[\p{L}\p{N}])/gu, '_');
    let protectedBlockGtOffset = -1;
    if (lineStart) {
      const prefix: string = BLOCK_PREFIX_RE.exec(s)?.[0] ?? '';
      if (s.startsWith('&gt;', prefix.length)) {
        protectedBlockGtOffset = prefix.length;
      }
    }
    const protectedLtOffsets = new Set<number>();
    const protectedGtOffsets = new Set<number>();
    if (protectedBlockGtOffset >= 0) protectedGtOffsets.add(protectedBlockGtOffset);

    const hasGt: boolean = s.includes('&gt;') || s.includes('>');
    if (hasGt) {
      let searchAt = 0;
      const lastCommentClose: number = Math.max(s.lastIndexOf('--&gt;'), s.lastIndexOf('-->'));
      const lastPiClose: number = Math.max(s.lastIndexOf('?&gt;'), s.lastIndexOf('?>'));
      while (searchAt < s.length) {
        const ltIdx: number = s.indexOf('&lt;', searchAt);
        if (ltIdx < 0) break;
        if (s.startsWith('&lt;!--', ltIdx) && ltIdx < lastCommentClose) {
          const endEnt: number = s.indexOf('--&gt;', ltIdx + 7);
          const endRaw: number = s.indexOf('-->', ltIdx + 7);
          const endAt: number = endEnt >= 0 && (endRaw < 0 || endEnt < endRaw) ? endEnt : endRaw;
          if (endAt >= 0) {
            protectedLtOffsets.add(ltIdx);
            if (endAt === endEnt) {
              protectedGtOffsets.add(endAt + 2);
              searchAt = endAt + 6;
            } else {
              searchAt = endAt + 3;
            }
            continue;
          }
        }
        if (s.startsWith('&lt;?', ltIdx) && ltIdx < lastPiClose) {
          const endEnt: number = s.indexOf('?&gt;', ltIdx + 5);
          const endRaw: number = s.indexOf('?>', ltIdx + 5);
          const endAt: number = endEnt >= 0 && (endRaw < 0 || endEnt < endRaw) ? endEnt : endRaw;
          if (endAt >= 0) {
            protectedLtOffsets.add(ltIdx);
            if (endAt === endEnt) {
              protectedGtOffsets.add(endAt + 1);
              searchAt = endAt + 5;
            } else {
              searchAt = endAt + 2;
            }
            continue;
          }
        }
        const m: RegExpExecArray | null = HTML_TAG_OR_AUTOLINK_RE.exec(s.slice(ltIdx));
        if (m) {
          protectedLtOffsets.add(ltIdx);
          if (m[0].endsWith('&gt;')) {
            protectedGtOffsets.add(ltIdx + m[0].length - 4);
          }
          searchAt = ltIdx + m[0].length;
        } else {
          searchAt = ltIdx + 4;
        }
      }
    }

    return s.replace(/&(amp|lt|gt);/gu, (match: string, name: string, offset: number, full: string): string => {
      if (name === 'gt') {
        return protectedGtOffsets.has(offset) ? match : '>';
      }
      if (name === 'lt') {
        const after: string = full.slice(offset + match.length);
        return protectedLtOffsets.has(offset) || HTML_OPEN_AFTER_LT_RE.test(after) ? match : '<';
      }
      const after: string = full.slice(offset + match.length);
      return HTML_ENTITY_AFTER_AMP_RE.test(after) ? match : '&';
    });
  };

  const cleanLine = (raw: string): string => {
    let out = '';
    let i = 0;
    let atLineStart = true;
    const n: number = raw.length;
    while (i < n) {
      const tick: number = raw.indexOf('`', i);
      if (tick < 0) {
        out += cleanPlainChunk(raw.slice(i), atLineStart);
        break;
      }
      if (tick > i) {
        out += cleanPlainChunk(raw.slice(i, tick), atLineStart);
        atLineStart = false;
      }
      const span = scanInlineCodeSpan(raw, tick);
      if (span.closed) {
        out += raw.slice(tick, span.end);
      } else {
        out += cleanPlainChunk(raw.slice(tick, span.end), atLineStart);
      }
      i = span.end;
      atLineStart = false;
    }
    return out;
  };

  const out: string[] = [];
  let fence: FenceState | null = null;
  let blank = 0;
  for (const raw of md.split('\n')) {
    const stepped = stepFenceLine(raw, fence);
    fence = stepped.next;
    if (stepped.inside) {
      out.push(raw);
      blank = 0;
      continue;
    }
    const line: string = cleanLine(raw);
    if (!line.trim()) {
      blank += 1;
      if (blank > 1) continue;
    } else {
      blank = 0;
    }
    out.push(line);
  }
  return out.join('\n').replace(/\s+$/u, '');
}

/** 挑一个原文里没出现过的私用区哨兵字符，避免和用户正文冲突 */
function pickSentinel(source: string): string {
  for (let cp = 0xe000; cp <= 0xe0ff; cp += 1) {
    const ch: string = String.fromCodePoint(cp);
    if (!source.includes(ch)) return ch;
  }
  return '\uE000';
}

interface DelimRun {
  ch: '*' | '~';
  start: number;
  end: number;
  origLen: number;
  rem: number;
  para: number;
  before: string;
  after: string;
  canOpen: boolean;
  canClose: boolean;
  needOpenFix: boolean;
  needCloseFix: boolean;
}

/** 扫描一段非代码块 Markdown，跳过转义、行内代码、HTML/自动链接与链接目标地址，收集可参与强调配对的定界符 */
function collectRuns(seg: string): DelimRun[] {
  const runs: DelimRun[] = [];
  const n: number = seg.length;
  let i = 0;
  let para = 0;
  while (i < n) {
    const c: string = seg[i];
    if (c === '\n') {
      let j: number = i + 1;
      while (j < n && (seg[j] === ' ' || seg[j] === '\t')) j += 1;
      if (j < n && seg[j] === '\n') {
        para += 1;
      }
      i += 1;
      continue;
    }
    if (c === '\\') {
      i += 2;
      continue;
    }
    // 行内代码（匹配相同数量的反引号）：内部跳过，外缘反引号仍作为相邻标点被前后的定界符看见
    if (c === '`') {
      const span = scanInlineCodeSpan(seg, i);
      i = span.end;
      continue;
    }
    // 跳过自动链接与 HTML 标签，避免误伤属性或 URL 里的 * / ~
    if (c === '<') {
      const rest: string = seg.slice(i);
      const autoM: RegExpExecArray | null = /^<(?:[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*|\/?[A-Za-z][A-Za-z0-9-]*(?:\s[^>\n]*)?\/?|!--[\s\S]*?--)>/u.exec(rest);
      if (autoM) {
        i += autoM[0].length;
        continue;
      }
    }
    // 跳过 Markdown 链接目标 `](...)`，保留前面的链接文字 `[...]` 正常参与强调配对
    if (c === ']' && i + 1 < n && seg[i + 1] === '(') {
      let depth = 1;
      let j: number = i + 2;
      while (j < n && depth > 0 && seg[j] !== '\n') {
        if (seg[j] === '\\') {
          j += 2;
          continue;
        }
        if (seg[j] === '(') depth += 1;
        else if (seg[j] === ')') depth -= 1;
        j += 1;
      }
      if (depth === 0) {
        i = j;
        continue;
      }
    }
    if (c === '*' || c === '~') {
      let j: number = i;
      while (j < n && seg[j] === c) j += 1;
      const len: number = j - i;
      // GFM 删除线只修复成对的 ~~（不碰单 ~，避免影响 ~10ms ~20ms 等约数）
      if (c === '*' || len === 2) {
        const before: string = i > 0 ? seg[i - 1] : '';
        const after: string = j < n ? seg[j] : '';
        const canOpen: boolean = !isSpace(after);
        const canClose: boolean = !isSpace(before);
        if (canOpen || canClose) {
          const singleStar: boolean = c === '*' && len === 1;
          const openBoundaryCjk: boolean = isCjkChar(before) || isCjkPunct(after);
          const closeBoundaryCjk: boolean = isCjkChar(after) || isCjkPunct(before);
          const openInnerOk: boolean = singleStar ? (isCjkPunct(after) || after === '`') : isPunct(after);
          const closeInnerOk: boolean = singleStar ? (isCjkPunct(before) || before === '`') : isPunct(before);
          runs.push({
            ch: c,
            start: i,
            end: j,
            origLen: len,
            rem: len,
            para,
            before,
            after,
            canOpen,
            canClose,
            needOpenFix: canOpen && openInnerOk && isWord(before) && openBoundaryCjk,
            needCloseFix: canClose && closeInnerOk && isWord(after) && closeBoundaryCjk,
          });
        }
      }
      i = j;
      continue;
    }
    i += 1;
  }
  return runs;
}

const bucketOf = (ch: '*' | '~', origLen: number, canOpen: boolean): number =>
  (ch === '*' ? 0 : 6) + (origLen % 3) * 2 + (canOpen ? 1 : 0);

/** 在单段非代码块文本里线性 O(n) 配对强调定界符，仅对真正被中文标点阻断的成对边界插哨兵 */
function patchSegment(seg: string, sentinel: string): string {
  const runs: DelimRun[] = collectRuns(seg);
  if (runs.length < 2 || runs.length > MAX_SEGMENT_RUNS) return seg;

  const insertAfter = new Set<number>();
  const insertBefore = new Set<number>();
  const stack: DelimRun[] = [];
  const openersBottom: number[] = new Array<number>(12).fill(-1);
  let currentPara = -1;

  for (const r of runs) {
    if (r.para !== currentPara) {
      stack.length = 0;
      openersBottom.fill(-1);
      currentPara = r.para;
    }
    if (r.canClose) {
      let matchedAny = false;
      while (r.rem > 0) {
        const b: number = bucketOf(r.ch, r.origLen, r.canOpen);
        const bottom: number = openersBottom[b];
        let foundIdx = -1;
        for (let s = stack.length - 1; s > bottom; s -= 1) {
          const o: DelimRun = stack[s];
          if (o.ch !== r.ch || o.rem <= 0) continue;
          if (o.para !== r.para) break;
          // 遵守 CommonMark 三倍数规则，防止内层 * 误合外层 **
          if ((o.canClose || r.canOpen) && (o.origLen + r.origLen) % 3 === 0 && (o.origLen % 3 !== 0 || r.origLen % 3 !== 0)) {
            continue;
          }
          if (r.start <= o.end) continue;
          foundIdx = s;
          break;
        }
        if (foundIdx < 0) {
          openersBottom[b] = stack.length - 1;
          break;
        }
        const o: DelimRun = stack[foundIdx];
        const use: number = o.ch === '~' ? 2 : (o.rem >= 2 && r.rem >= 2 ? 2 : 1);
        o.rem -= use;
        r.rem -= use;
        matchedAny = true;
        // 单星号紧贴圆括号且外侧都是词（如 单价*（1+税率）*数量）按乘法公式保留，不插哨兵转斜体
        const looksLikeParenMultiply: boolean = o.ch === '*'
          && use === 1
          && (o.after === '(' || o.after === '（')
          && (r.before === ')' || r.before === '）')
          && isWord(o.before)
          && isWord(r.after);
        if (!looksLikeParenMultiply) {
          if (o.needOpenFix) insertAfter.add(o.end);
          if (r.needCloseFix) insertBefore.add(r.start);
        }
        stack.splice(foundIdx + 1);
        if (o.rem === 0) stack.splice(foundIdx, 1);
        const topIdx: number = stack.length - 1;
        for (let k = 0; k < openersBottom.length; k += 1) {
          if (openersBottom[k] > topIdx) openersBottom[k] = topIdx;
        }
      }
      if (matchedAny && r.rem === 0) continue;
    }
    if (r.canOpen && r.rem > 0) {
      stack.push(r);
    }
  }

  if (!insertAfter.size && !insertBefore.size) return seg;
  const positions: number[] = Array.from(new Set([...insertAfter, ...insertBefore])).sort((a: number, b: number) => a - b);
  let out = '';
  let last = 0;
  for (const pos of positions) {
    out += seg.slice(last, pos) + sentinel;
    last = pos;
  }
  return out + seg.slice(last);
}

const LIST_ITEM_LINE_RE = /^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+/u;
const INDENTED_CODE_LINE_RE = /^(?: {4}|\t)/u;
const HTML_BLOCK_OPEN_RE = /^ {0,3}(?:<!--|<\/?(?:pre|script|style|textarea|div|table|section|article|aside|details|summary|figure|figcaption|header|footer|nav|main|blockquote|ul|ol|li|hr|p|h[1-6])(?:\s|>|\/|$))/iu;

/**
 * 为 Markdown 正文补齐中文/中文标点紧邻强调时的边界：
 * 跳过围栏代码块（含嵌套列表内缩进围栏）、4 空格缩进代码块、HTML 块与行内代码，
 * 只在成对受阻的 ** / * / ~~ 边界内侧插入可回收哨兵，解析后由 AST 全字段清理。
 */
export function prepareCjkMarkdown(md: string): CjkPrepared {
  if (!md || md.length > MAX_CJK_FIX_CHARS || (!md.includes('*') && !md.includes('~~'))) {
    return { text: md, sentinel: '' };
  }
  const sentinel: string = pickSentinel(md);
  const lines: string[] = md.split('\n');
  const outParts: string[] = [];
  let buf: string[] = [];
  let fence: FenceState | null = null;
  let prevBlank = true;
  let inListContext = false;
  let inIndentedCode = false;
  let inHtmlComment = false;

  const flushBuf = (): void => {
    if (!buf.length) return;
    outParts.push(patchSegment(buf.join('\n'), sentinel));
    buf = [];
  };

  for (const line of lines) {
    if (inHtmlComment) {
      outParts.push(line);
      if (line.includes('-->')) inHtmlComment = false;
      prevBlank = false;
      continue;
    }
    const stepped = stepFenceLine(line, fence);
    fence = stepped.next;
    if (stepped.inside) {
      flushBuf();
      outParts.push(line);
      prevBlank = false;
      inIndentedCode = false;
      continue;
    }
    const blank: boolean = !line.trim();
    if (blank) {
      if (inIndentedCode) {
        outParts.push(line);
      } else {
        buf.push(line);
      }
      prevBlank = true;
      continue;
    }
    if (inIndentedCode) {
      if (INDENTED_CODE_LINE_RE.test(line)) {
        outParts.push(line);
        prevBlank = false;
        continue;
      }
      inIndentedCode = false;
    }
    if (prevBlank && !inListContext && INDENTED_CODE_LINE_RE.test(line)) {
      flushBuf();
      inIndentedCode = true;
      outParts.push(line);
      prevBlank = false;
      continue;
    }
    if (/^ {0,3}<!--/u.test(line)) {
      flushBuf();
      outParts.push(line);
      if (!line.includes('-->')) inHtmlComment = true;
      prevBlank = false;
      continue;
    }
    if (prevBlank && HTML_BLOCK_OPEN_RE.test(line) && !/^\s*<[^>]+\/>/u.test(line)) {
      // 单行原生块级 HTML 原样透传不插哨兵，避免 HTML 节点带哨兵
      if (/^ {0,3}<\/?(?:div|table|section|article|aside|details|summary|figure|figcaption|header|footer|nav|main|hr)\b/iu.test(line)) {
        flushBuf();
        outParts.push(line);
        prevBlank = false;
        continue;
      }
    }
    if (LIST_ITEM_LINE_RE.test(line)) {
      inListContext = true;
    } else if (prevBlank && !INDENTED_CODE_LINE_RE.test(line)) {
      inListContext = false;
    }
    buf.push(line);
    prevBlank = false;
  }
  flushBuf();

  const text: string = outParts.join('\n');
  return text.includes(sentinel) ? { text, sentinel } : { text: md, sentinel: '' };
}

/** 从 remark/mdast 语法树的所有节点与字符串属性（含 text、code、inlineCode、image.alt/title、link.title、html）彻底清除哨兵字符 */
export function stripSentinelFromMdast(node: MdastLike, sentinel: string): void {
  if (!sentinel || !node || typeof node !== 'object') return;
  const rec = node as unknown as Record<string, unknown>;
  for (const key of Object.keys(rec)) {
    if (key === 'type' || key === 'children') continue;
    const val: unknown = rec[key];
    if (typeof val === 'string' && val.includes(sentinel)) {
      rec[key] = val.split(sentinel).join('');
    }
  }
  if (!Array.isArray(node.children)) return;
  const out: MdastLike[] = [];
  for (const child of node.children) {
    if (child.type === 'text' && typeof child.value === 'string') {
      const cleaned: string = child.value.includes(sentinel) ? child.value.split(sentinel).join('') : child.value;
      if (cleaned) {
        child.value = cleaned;
        out.push(child);
      }
      continue;
    }
    stripSentinelFromMdast(child, sentinel);
    out.push(child);
  }
  node.children = out;
}

function cleanSentinelValue(val: unknown, sentinel: string): unknown {
  if (typeof val === 'string') {
    return val.includes(sentinel) ? val.split(sentinel).join('') : val;
  }
  if (Array.isArray(val)) {
    let changed = false;
    const next: unknown[] = val.map((item: unknown) => {
      const cleaned: unknown = cleanSentinelValue(item, sentinel);
      if (cleaned !== item) changed = true;
      return cleaned;
    });
    return changed ? next : val;
  }
  if (val && typeof val === 'object') {
    const rec = val as Record<string, unknown>;
    let changed = false;
    const next: Record<string, unknown> = {};
    for (const key of Object.keys(rec)) {
      const orig: unknown = rec[key];
      const cleaned: unknown = cleanSentinelValue(orig, sentinel);
      if (cleaned !== orig) changed = true;
      next[key] = cleaned;
    }
    return changed ? next : val;
  }
  return val;
}

/** 从 TipTap JSON 文档里全量清除所有哨兵字符（覆盖 text、attrs 如 markdownTable.attrs.raw、marks 等），并过滤空文本节点 */
export function stripSentinelFromTiptapDoc<T>(doc: T, sentinel: string): T {
  if (!sentinel || !doc || typeof doc !== 'object') return doc;
  const walk = (node: Record<string, unknown>): Record<string, unknown> | null => {
    if (node.type === 'text' && typeof node.text === 'string') {
      const cleaned: string = node.text.includes(sentinel) ? node.text.split(sentinel).join('') : node.text;
      if (!cleaned) return null;
      const cleanedMarks: unknown = node.marks !== undefined ? cleanSentinelValue(node.marks, sentinel) : undefined;
      if (cleaned === node.text && cleanedMarks === node.marks) return node;
      return {
        ...node,
        text: cleaned,
        ...(cleanedMarks !== undefined ? { marks: cleanedMarks } : {}),
      };
    }
    let changed = false;
    const out: Record<string, unknown> = { ...node };
    if (node.attrs !== undefined) {
      const cleanedAttrs: unknown = cleanSentinelValue(node.attrs, sentinel);
      if (cleanedAttrs !== node.attrs) {
        out.attrs = cleanedAttrs;
        changed = true;
      }
    }
    if (node.marks !== undefined) {
      const cleanedMarks: unknown = cleanSentinelValue(node.marks, sentinel);
      if (cleanedMarks !== node.marks) {
        out.marks = cleanedMarks;
        changed = true;
      }
    }
    if (Array.isArray(node.content)) {
      const next: unknown[] = [];
      let contentChanged = false;
      for (const child of node.content) {
        if (child && typeof child === 'object') {
          const cleaned = walk(child as Record<string, unknown>);
          if (!cleaned) {
            contentChanged = true;
          } else {
            if (cleaned !== child) contentChanged = true;
            next.push(cleaned);
          }
        } else {
          next.push(child);
        }
      }
      if (contentChanged) {
        out.content = next;
        changed = true;
      }
    }
    return changed ? out : node;
  };
  return (walk(doc as Record<string, unknown>) ?? doc) as T;
}

const TABLE_SEP_LINE_RE = /^ {0,3}\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/u;
const SHELL_STRONG_CMD_RE = /^(?:export|unset|alias|source|cd|ls|cp|mv|rm|mkdir|chmod|chown|echo|printf|grep|rg|sed|awk|curl|wget|git|npm|npx|pnpm|yarn|node|python3?|pip3?|uv|pytest|cmake|cargo|docker|kubectl|helm|ssh|scp|rsync|sudo|bash|sh|zsh|systemctl|launchctl|brew|apt|yum)\b/u;
const SHELL_GO_CMD_RE = /^go\s+(?:build|test|run|mod|get|fmt|vet|install|env|version|work|doc|clean|generate|list)\b/u;
const SHELL_MAKE_CMD_RE = /^make(?:\s+(?:-[A-Za-z]|[A-Za-z_][A-Za-z0-9_]*=|(?:all|build|test|clean|install|check|dist|release|lint|fmt)(?:\s|$)))/u;
const SHELL_AMBIGUOUS_CMD_RE = /^(?:set|find|cat|env)\s+(?:-[A-Za-z]|\/|\.\.?\/|\$)/u;
const SHELL_CLI_ARG_RE = /^[a-z][\w./-]*(?:\s+(?:--?[A-Za-z0-9][\w=-]*|[A-Za-z0-9_./:@=-]+))+/u;
const LOG_PREFIX_RE = /^(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+(?:\[?(?:DEBUG|INFO|WARN|WARNING|ERROR|FATAL|TRACE)\]?\b|[\w./-]+:)|\[(?:DEBUG|INFO|WARN|WARNING|ERROR|FATAL|TRACE)\]|(?:DEBUG|INFO|WARN|WARNING|ERROR|FATAL|TRACE)(?:\s|:))/u;
const TOP_LIST_LINE_RE = /^ {0,3}(?:[-*+]|\d{1,3}[.)]) {1,3}\S/u;
const NESTED_LIST_LINE_RE = /^ {2,8}(?:[-*+]|\d{1,3}[.)]) {1,3}\S/u;
const STRONG_INLINE_MD_RE = /\*\*(?!\s)[^*\n]+(?<!\s)\*\*|\[[^\]\n]+\]\((?:https?:\/\/|\/|covey-mention:)[^)\s]+\)/u;

function hasGfmTable(lines: readonly string[]): boolean {
  for (let i = 1; i < lines.length; i += 1) {
    const sep: string = lines[i];
    if (sep.length > 2000 || !sep.includes('-') || !sep.includes('|')) continue;
    if (!TABLE_SEP_LINE_RE.test(sep)) continue;
    const head: string = lines[i - 1];
    if (head.length <= 2000 && head.includes('|') && head.trim().replace(/\|/gu, '').trim().length > 0) {
      return true;
    }
  }
  return false;
}

function looksLikeShellLine(line: string): boolean {
  const t: string = line.trim();
  if (!t || t.startsWith('#')) return false;
  if (SHELL_STRONG_CMD_RE.test(t) || SHELL_GO_CMD_RE.test(t) || SHELL_MAKE_CMD_RE.test(t) || SHELL_AMBIGUOUS_CMD_RE.test(t)) {
    return true;
  }
  if (/^[A-Z_][A-Z0-9_]*=\S/u.test(t)) return true;
  if (/^\$ /u.test(t)) return true;
  if (SHELL_CLI_ARG_RE.test(t) && (t.includes(' --') || / -[A-Za-z]/u.test(t) || t.includes(' | ') || t.includes(' && '))) {
    return true;
  }
  return false;
}

function looksLikeHardCodeShell(sample: string, lines: readonly string[]): boolean {
  // 1. Git diff / patch
  if (/^(?:diff --git |@@ -\d|--- [a-z]\/|\+\+\+ [a-z]\/|index [0-9a-f]{7,}\.\.[0-9a-f]{7,})/mu.test(sample)) {
    return true;
  }
  const hasDiffMinus: boolean = lines.some((l: string) => /^-(?: {2,}|\t)\S/u.test(l));
  const hasDiffPlus: boolean = lines.some((l: string) => /^\+(?: {2,}|\t)\S/u.test(l));
  if (hasDiffMinus && hasDiffPlus) return true;

  // 2. Shebang 或 Javadoc / C 块注释
  if (/^#!/u.test(sample)) return true;
  if (/^\/\*\*?/u.test(sample)) return true;
  if (sample.includes('/*') && sample.includes('*/') && /^\s*\*\s+@\w+/mu.test(sample)) return true;
  return false;
}

function looksLikeSoftNonMarkdown(sample: string, lines: readonly string[]): boolean {
  // 3. YAML / 缩进配置（需顶层 key: 且有至少 2 行缩进 YAML 项或两层嵌套 key:，且不含成对粗体/Markdown 链接）
  const hasTopYamlKey: boolean = lines.some((l: string) => /^[A-Za-z_][\w.-]*:\s*$/u.test(l));
  if (hasTopYamlKey && !STRONG_INLINE_MD_RE.test(sample)) {
    let nestedYamlLines = 0;
    let hasDeepYamlKey = false;
    for (const l of lines) {
      if (/^(?: {2,}|\t)(?:-\s+(?:[A-Za-z_][\w.-]*:|["'\w])|[A-Za-z_][\w.-]*:\s*(?:\S|$))/u.test(l)) {
        nestedYamlLines += 1;
      }
      if (/^(?: {4,}|\t{2,})[A-Za-z_][\w.-]*:\s*\S/u.test(l)) {
        hasDeepYamlKey = true;
      }
    }
    if (nestedYamlLines >= 2 && (hasDeepYamlKey || lines.some((l: string) => /^(?: {2,}|\t)-\s+[A-Za-z_][\w.-]*:/u.test(l)))) {
      return true;
    }
  }

  // 4. 多行日志流（严格大写级别或带秒级时间戳+日志级别，不误伤普通首字母大写说明或更新记录）
  if (lines.length >= 2) {
    let logHits = 0;
    for (const l of lines) {
      if (LOG_PREFIX_RE.test(l.trim())) {
        logHits += 1;
        if (logHits >= 2) return true;
      }
    }
  }

  // 5. 多行 4 空格/Tab 缩进代码或堆栈（跳过紧跟列表项的 4 空格嵌套列表与列表续段）
  let deepIndented = 0;
  let inListContext = false;
  for (const l of lines) {
    if (!l.trim()) continue;
    if (TOP_LIST_LINE_RE.test(l) && !/^\s*\*\s+@\w+/u.test(l)) {
      inListContext = true;
      continue;
    }
    if (/^(?: {4,}|\t)\S/u.test(l)) {
      if (!inListContext) deepIndented += 1;
      continue;
    }
    if (!/^ {1,3}\S/u.test(l)) {
      inListContext = false;
    }
  }
  if (deepIndented >= 2) {
    return true;
  }

  return false;
}

/**
 * 判断纯文本粘贴内容是否明显包含 Markdown 结构或行内语法，决定富文本输入框是否按 Markdown 解析粘贴：
 * - 先线性排除 git diff、Javadoc、shebang，再优先识别强 Markdown 结构（围栏、表格、2–6 级标题、任务清单）；
 * - 列表上下文内的 4 空格嵌套列表与续段不被当成缩进代码误排除；
 * - 线性扫描首尾空行、表格分隔行与有限行窗口，避免超长文本卡顿。
 */
export function looksLikeMarkdown(raw: string): boolean {
  if (!raw || raw.length > MAX_PASTE_MD_CHARS) return false;
  const rawLines: string[] = raw.replace(/\r\n?/gu, '\n').split('\n');
  let startLine = 0;
  while (startLine < rawLines.length && !rawLines[startLine].trim()) startLine += 1;
  let endLine: number = rawLines.length - 1;
  while (endLine >= startLine && !rawLines[endLine].trim()) endLine -= 1;
  if (startLine > endLine) return false;
  const allLines: string[] = rawLines.slice(startLine, endLine + 1);
  const lines: string[] = allLines.length > MAX_PASTE_SCAN_LINES ? allLines.slice(0, MAX_PASTE_SCAN_LINES) : allLines;
  const sample: string = lines.join('\n');

  // 明确围栏代码块直接按 Markdown 解析
  if (/^ {0,3}(?:```|~~~)/mu.test(sample)) return true;

  // 硬排除：git diff / patch、shebang、Javadoc 块注释
  if (looksLikeHardCodeShell(sample, lines)) return false;

  // 强 Markdown 结构特征优先于 YAML / 日志 / 缩进代码启发式
  if (hasGfmTable(lines)) return true;
  if (/^ {0,3}[-*+] {1,3}\[[ xX]\] \S/mu.test(sample)) return true;
  if (/^ {0,3}#{2,6} {1,3}\S/mu.test(sample)) return true;

  // 软排除：YAML 配置、多行日志流与非列表上下文的深缩进代码
  if (looksLikeSoftNonMarkdown(sample, lines)) return false;

  // 1 级标题：排除 `# 注释\n命令行` 形态的 shell 脚本
  for (let i = 0; i < lines.length; i += 1) {
    if (/^ {0,3}# {1,3}\S/u.test(lines[i])) {
      const nextLine: string = lines[i + 1] ?? '';
      const isShellComment: boolean = Boolean(nextLine.trim()) && looksLikeShellLine(nextLine);
      if (!isShellComment) {
        const hasAnyShellCommentPair: boolean = lines.some(
          (l: string, idx: number) => /^ {0,3}# {1,3}\S/u.test(l) && idx + 1 < lines.length && looksLikeShellLine(lines[idx + 1]),
        );
        if (!hasAnyShellCommentPair) return true;
      }
    }
  }
  // 引用块
  if (/^ {0,3}> {1,3}\S/mu.test(sample)) return true;
  // 多行列表（支持顶层列表与其后 2–8 空格缩进嵌套子列表）
  if (lines.length >= 2) {
    const isTopList = (l: string): boolean => TOP_LIST_LINE_RE.test(l) && !/^\s*\*\s+@\w+/u.test(l);
    let listLines = 0;
    let inList = false;
    for (const l of lines) {
      if (isTopList(l)) {
        listLines += 1;
        inList = true;
      } else if (inList && NESTED_LIST_LINE_RE.test(l) && !/^\s*\*\s+@\w+/u.test(l)) {
        listLines += 1;
      } else if (l.trim() && !/^(?: {2,}|\t)\S/u.test(l)) {
        inList = false;
      }
    }
    if (listLines >= 2 || (listLines >= 1 && isTopList(lines[0]))) return true;
    if (lines.some((l: string) => /^ {0,3}(?:---+|\*\*\*+|___+)\s*$/u.test(l))) return true;
  }
  // 常见行内语法（跳过超长单行防止正则回溯）
  const shortEnoughLines: string = lines.filter((l: string) => l.length <= 4000).join('\n');
  if (!shortEnoughLines) return false;
  if (/\*\*(?!\s)[^*\n]+(?<!\s)\*\*/u.test(shortEnoughLines)) return true;
  if (/~~(?!\s)[^~\n]+(?<!\s)~~/u.test(shortEnoughLines)) return true;
  if (/\[[^\]\n]+\]\((?:https?:\/\/|\/|covey-mention:)[^)\s]+\)/u.test(shortEnoughLines)) return true;
  if (/`[^`\n]+`/u.test(shortEnoughLines)) return true;
  return false;
}

/** 解析简易 GFM 表格源码，供富文本编辑区里的表格节点预览渲染；原始源码单独保存在 attrs.raw 中实现无损往返 */
export function parseMarkdownTablePreview(raw: string): ParsedTablePreview | null {
  const lines: string[] = raw
    .replace(/\r\n?/gu, '\n')
    .split('\n')
    .map((l: string) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return null;
  const splitRow = (line: string): string[] => {
    const trimmed: string = line.replace(/^\|/u, '').replace(/\|$/u, '');
    return trimmed.split(/(?<!\\)\|/u).map((cell: string) => cell.replace(/\\\|/gu, '|').trim());
  };
  const sepLine: string = lines[1];
  if (!/^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$/u.test(sepLine)) return null;
  const headers: string[] = splitRow(lines[0]);
  if (!headers.length) return null;
  const rows: string[][] = lines.slice(2).map(splitRow);
  return { headers, rows };
}
