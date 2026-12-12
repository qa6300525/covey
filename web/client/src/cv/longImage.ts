/**
 * 纯前端离屏高清 Canvas 对话长图渲染器（2x DPR，零第三方依赖，不受 CORS/iframe 样式污染）。
 * 采用原生对话复刻风（暖石纸感浅/深色外底托 + 轻纸卡主体、柔和淡蓝微尖角提问气泡与细蓝边/引用竖线、
 * 暖石圆角回答头横条与 6px 圆角彩色 T 号徽标、正文加粗与浅底蓝字行内代码胶囊、列表悬挂缩进与自然列宽表格）。
 * 支持本地敏感信息自动脱敏与手动点击区块涂红：敏感原文与涂红块绝不写入 Canvas 文本/图像像素，而是直接覆盖斜纹遮挡层。
 * 严格按 iOS Safari 单张画布像素面积上限截断，避免长对话导出空白图或 toBlob 返回 null。
 */
import { ownerShareText, type ShareDocumentInput } from '@shared/shareHtml';
import {
  REDACT_BLOCK_TOKEN,
  REDACT_INLINE_TOKEN,
  agentBlockId,
  applyShareRedaction,
  imageBlockId,
  ownerBlockId,
  parseShareMarkdownBlocks,
  splitSensitiveSegments,
  type LongImageBlockRect,
  type SensitiveSegment,
} from './shareRedact';

export interface LongImageRedactOptions {
  auto?: boolean;
  redactedBlocks?: ReadonlySet<string>;
  restoredHitIds?: ReadonlySet<string>;
}

export interface LongImageOptions {
  width?: number;
  theme?: 'light' | 'dark';
  redact?: LongImageRedactOptions;
}

export interface LongImageResult {
  blob: Blob;
  width: number;
  height: number;
  blocks: LongImageBlockRect[];
  /** 画满了，后面的记录没画上（图底也写了一行“内容较长已截断”） */
  truncated: boolean;
  /** 整条画完的记录数 */
  turnsDone: number;
  /** 动了笔的记录数：比 turnsDone 多 1 就是有一条只画了一半 */
  turnsStarted: number;
}

interface Palette {
  /** 外底托色 */
  outerBg: string;
  /** 内层轻纸卡底色 */
  cardBg: string;
  /** 轻纸卡外描边 */
  cardBd: string;
  line: string;
  t1: string;
  t2: string;
  t3: string;
  /** 比 t3 再淡一档：回答头的时间、页脚辅助信息 */
  t4: string;
  brand: string;
  bubbleBg: string;
  bubbleBd: string;
  bubbleQuoteText: string;
  bubbleQuoteBar: string;
  whoBarBg: string;
  whoBarBd: string;
  inlineCodeBg: string;
  inlineCodeBd: string;
  inlineCodeText: string;
  codeBg: string;
  tableHeadBg: string;
  bullet: string;
  redactBg: string;
  redactBd: string;
  redactHatch: string;
  redactFg: string;
}

const LIGHT: Palette = {
  outerBg: '#F3F1EB',
  cardBg: '#FFFFFF',
  cardBd: 'rgba(28, 27, 24, 0.09)',
  line: 'rgba(28, 27, 24, 0.09)',
  t1: '#1C1B18',
  t2: '#4A4740',
  t3: '#5B574E',
  t4: '#7E786D',
  brand: '#1F54C7',
  bubbleBg: '#E4EEFB',
  bubbleBd: 'rgba(31, 84, 199, 0.16)',
  bubbleQuoteText: '#4D6280',
  bubbleQuoteBar: 'rgba(31, 84, 199, 0.45)',
  whoBarBg: '#F4F2ED',
  whoBarBd: 'rgba(28, 27, 24, 0.08)',
  inlineCodeBg: '#EFECE4',
  inlineCodeBd: 'rgba(28, 27, 24, 0.06)',
  inlineCodeText: '#1F54C7',
  codeBg: '#F6F4EE',
  tableHeadBg: '#F5F3EC',
  bullet: '#767066',
  redactBg: '#F3E8E6',
  redactBd: '#D9B8B4',
  redactHatch: '#B82626',
  redactFg: '#8E2323',
};

const DARK: Palette = {
  outerBg: '#131210',
  cardBg: '#1C1B18',
  cardBd: 'rgba(245, 240, 230, 0.10)',
  line: 'rgba(245, 240, 230, 0.10)',
  t1: '#EFECE6',
  t2: '#B8B3A8',
  t3: '#A6A094',
  t4: '#8B8579',
  brand: '#68A2FF',
  bubbleBg: '#1D2A40',
  bubbleBd: 'rgba(104, 162, 255, 0.22)',
  bubbleQuoteText: '#9BB2D4',
  bubbleQuoteBar: 'rgba(104, 162, 255, 0.55)',
  whoBarBg: '#25231F',
  whoBarBd: 'rgba(245, 240, 230, 0.09)',
  inlineCodeBg: '#272521',
  inlineCodeBd: 'rgba(245, 240, 230, 0.09)',
  inlineCodeText: '#7AB0FF',
  codeBg: '#161513',
  tableHeadBg: '#24221E',
  bullet: '#8E887C',
  redactBg: '#2B1B1B',
  redactBd: '#5D3636',
  redactHatch: '#F47276',
  redactFg: '#F3B4B6',
};

const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif';
const MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", "DejaVu Sans Mono", "Noto Sans CJK SC", monospace';

export const MAX_CANVAS_HEIGHT = 14000;
/** 单边物理像素上限，兼容移动浏览器纹理尺寸限制 */
export const MAX_CANVAS_DIM = 16000;
/** iOS Safari 单张画布像素面积硬上限为 16,777,216（4096×4096），留余量控制在 16,000,000 以内 */
export const MAX_CANVAS_PIXELS = 16_000_000;
const FOOTER_RESERVE = 88;
const FRAMED_FOOTER_BAND = 36;
const INLINE_MASK_W = 46;
const CLOSING_PUNCT_RE = /^[，。、：；！？）」】》”’,.!?;:)\]]$/u;

export interface LongImageCanvasBudget {
  width: number;
  dpr: number;
  maxLogicalHeight: number;
  maxPhysicalWidth: number;
  maxPhysicalHeight: number;
}

/** 按宽度和设备倍率计算不突破 iOS 画布面积与单边上限的最大逻辑高度 */
export function longImageCanvasBudget(width: number, dpr = 2): LongImageCanvasBudget {
  const w = Math.max(360, Math.min(960, Math.round(width)));
  const scale = Math.max(1, dpr);
  const byArea = Math.floor(MAX_CANVAS_PIXELS / (w * scale * scale));
  const byDim = Math.floor(MAX_CANVAS_DIM / scale);
  const maxLogicalHeight = Math.max(400, Math.min(MAX_CANVAS_HEIGHT, byArea, byDim));
  return {
    width: w,
    dpr: scale,
    maxLogicalHeight,
    maxPhysicalWidth: w * scale,
    maxPhysicalHeight: maxLogicalHeight * scale,
  };
}

/* ---------- 行内富文本解析与防断词折行（支持 **加粗**、*斜体*、`行内代码`、[[已脱敏]]） ---------- */

type InlineRun =
  | { kind: 'text'; text: string; bold: boolean; italic: boolean }
  | { kind: 'code'; text: string }
  | { kind: 'masked' };

interface RichPiece {
  kind: 'text' | 'code' | 'masked';
  text: string;
  bold: boolean;
  italic: boolean;
  width: number;
  leadGap?: number;
  trailGap?: number;
}

interface WrappedRichLine {
  pieces: RichPiece[];
  width: number;
}

interface RichTextStyle {
  regularFont: string;
  boldFont: string;
  italicFont: string;
  boldItalicFont: string;
  codeFont: string;
  codePadX: number;
  codeGapX: number;
  lineH: number;
}

function textFontOf(style: RichTextStyle, bold: boolean, italic: boolean): string {
  if (bold && italic) return style.boldItalicFont;
  if (bold) return style.boldFont;
  if (italic) return style.italicFont;
  return style.regularFont;
}

/** 在行内代码（反引号）之外查找闭合定界符，避免把代码里的 * 或 _ 误当成外层加粗/斜体结束 */
function findCloseOutsideCode(
  s: string,
  from: number,
  delim: string,
  accept?: (pos: number) => boolean,
): number {
  let j = from;
  while (j < s.length) {
    if (s[j] === '`') {
      const codeEnd = s.indexOf('`', j + 1);
      if (codeEnd > j) {
        j = codeEnd + 1;
        continue;
      }
    }
    if (s.startsWith(delim, j)) {
      const isDoubledSingle = delim.length === 1 && (s[j + 1] === delim || s[j - 1] === delim);
      if (!isDoubledSingle && (!accept || accept(j))) return j;
      j += 1;
      continue;
    }
    j += 1;
  }
  return -1;
}

/** 剥离行内 Markdown 链接外壳只留可见文字，跳过行内代码与脱敏记号 */
function stripMarkdownLinksSafe(src: string): string {
  let out = '';
  let i = 0;
  while (i < src.length) {
    if (src[i] === '`') {
      const close = src.indexOf('`', i + 1);
      if (close > i + 1) {
        out += src.slice(i, close + 1);
        i = close + 1;
        continue;
      }
    }
    if (src[i] === '[' && src[i + 1] !== '[') {
      let j = i + 1;
      let depth = 1;
      let ok = true;
      while (j < src.length && depth > 0) {
        if (src[j] === '\n') {
          ok = false;
          break;
        }
        if (src[j] === '[') depth += 1;
        else if (src[j] === ']') depth -= 1;
        j += 1;
      }
      if (ok && depth === 0 && src[j] === '(') {
        const label = src.slice(i + 1, j - 1);
        let k = j + 1;
        let pDepth = 1;
        while (k < src.length && pDepth > 0) {
          if (/\s/u.test(src[k])) break;
          if (src[k] === '(') pDepth += 1;
          else if (src[k] === ')') pDepth -= 1;
          k += 1;
        }
        if (pDepth === 0 && k > j + 2) {
          out += label;
          i = k;
          continue;
        }
      }
    }
    out += src[i];
    i += 1;
  }
  return out;
}

function pushTextWithMask(
  out: InlineRun[],
  text: string,
  bold: boolean,
  italic: boolean,
  autoRedact: boolean,
): void {
  if (!text) return;
  const segs: SensitiveSegment[] = splitSensitiveSegments(text, autoRedact);
  for (const s of segs) {
    if (s.kind === 'masked') out.push({ kind: 'masked' });
    else if (s.text) out.push({ kind: 'text', text: s.text, bold, italic });
  }
}

/** 将一行 Markdown 拆成普通字、加粗/斜体字、行内代码胶囊与脱敏胶囊 */
function parseInlineRuns(raw: string, autoRedact: boolean, baseBold = false): InlineRun[] {
  const src = stripMarkdownLinksSafe(String(raw ?? ''));
  const out: InlineRun[] = [];
  const isIdent = (ch: string | undefined): boolean => Boolean(ch) && /[A-Za-z0-9_]/u.test(ch);

  const walk = (s: string, bold: boolean, italic: boolean): void => {
    let i = 0;
    let buf = '';
    const flushBuf = (): void => {
      if (buf) {
        pushTextWithMask(out, buf, bold, italic, autoRedact);
        buf = '';
      }
    };
    while (i < s.length) {
      if (s.startsWith(REDACT_INLINE_TOKEN, i)) {
        flushBuf();
        out.push({ kind: 'masked' });
        i += REDACT_INLINE_TOKEN.length;
        continue;
      }
      if (s[i] === '`') {
        const close = s.indexOf('`', i + 1);
        if (close > i + 1) {
          flushBuf();
          const inner = s.slice(i + 1, close);
          if (inner.includes(REDACT_INLINE_TOKEN)) pushTextWithMask(out, inner, false, false, autoRedact);
          else out.push({ kind: 'code', text: inner });
          i = close + 1;
          continue;
        }
      }
      if (s[i] === '*' && s[i + 1] === '*' && s[i + 2] === '*' && !/\s/u.test(s[i + 3] ?? '')) {
        const close = findCloseOutsideCode(s, i + 3, '***', (pos) => pos > i + 3 && !/\s/u.test(s[pos - 1] ?? ''));
        if (close > i + 3) {
          flushBuf();
          walk(s.slice(i + 3, close), true, true);
          i = close + 3;
          continue;
        }
      }
      if (s[i] === '*' && s[i + 1] === '*' && !/\s/u.test(s[i + 2] ?? '')) {
        const close = findCloseOutsideCode(s, i + 2, '**', (pos) => pos > i + 2 && !/\s/u.test(s[pos - 1] ?? ''));
        if (close > i + 2) {
          flushBuf();
          walk(s.slice(i + 2, close), true, italic);
          i = close + 2;
          continue;
        }
      }
      if (s[i] === '_' && s[i + 1] === '_' && !isIdent(s[i - 1]) && !/\s/u.test(s[i + 2] ?? '')) {
        const close = findCloseOutsideCode(
          s,
          i + 2,
          '__',
          (pos) => pos > i + 2 && !/\s/u.test(s[pos - 1] ?? '') && !isIdent(s[pos + 2]),
        );
        if (close > i + 2) {
          flushBuf();
          walk(s.slice(i + 2, close), true, italic);
          i = close + 2;
          continue;
        }
      }
      if (s[i] === '~' && s[i + 1] === '~') {
        const close = findCloseOutsideCode(s, i + 2, '~~');
        if (close > i + 2) {
          flushBuf();
          walk(s.slice(i + 2, close), bold, italic);
          i = close + 2;
          continue;
        }
      }
      if (s[i] === '*' && s[i + 1] !== '*' && !isIdent(s[i - 1]) && !/\s/u.test(s[i + 1] ?? '') && (i === 0 || s[i - 1] !== '*')) {
        const close = findCloseOutsideCode(
          s,
          i + 1,
          '*',
          (pos) => pos > i + 1 && !/\s/u.test(s[pos - 1] ?? '') && !isIdent(s[pos + 1]),
        );
        if (close > i + 1) {
          flushBuf();
          walk(s.slice(i + 1, close), bold, true);
          i = close + 1;
          continue;
        }
      }
      if (s[i] === '_' && s[i + 1] !== '_' && !isIdent(s[i - 1]) && !/\s/u.test(s[i + 1] ?? '')) {
        const close = findCloseOutsideCode(
          s,
          i + 1,
          '_',
          (pos) => pos > i + 1 && !/\s/u.test(s[pos - 1] ?? '') && !isIdent(s[pos + 1]),
        );
        if (close > i + 1) {
          flushBuf();
          walk(s.slice(i + 1, close), bold, true);
          i = close + 1;
          continue;
        }
      }
      buf += s[i];
      i += 1;
    }
    flushBuf();
  };

  walk(src, baseBold, false);
  return out;
}

/** 按拉丁词元与收尾标点附着拆分，避免英文词腰斩和中文标点掉到行首 */
function tokenizeTextForWrap(text: string): string[] {
  const rawTokens: string[] = [];
  const chars = Array.from(text);
  let i = 0;
  while (i < chars.length) {
    const ch = chars[i];
    if (/[A-Za-z0-9_]/u.test(ch)) {
      let tok = ch;
      i += 1;
      while (i < chars.length && /[A-Za-z0-9_./:+-]/u.test(chars[i])) {
        tok += chars[i];
        i += 1;
      }
      rawTokens.push(tok);
    } else if (ch === ' ') {
      let sp = ch;
      i += 1;
      while (i < chars.length && chars[i] === ' ') {
        sp += chars[i];
        i += 1;
      }
      rawTokens.push(sp);
    } else {
      rawTokens.push(ch);
      i += 1;
    }
  }
  const merged: string[] = [];
  for (const tok of rawTokens) {
    if (merged.length > 0 && CLOSING_PUNCT_RE.test(tok) && !/^\s+$/u.test(merged[merged.length - 1])) {
      merged[merged.length - 1] += tok;
    } else {
      merged.push(tok);
    }
  }
  return merged;
}

function wrapRichParagraph(
  ctx: CanvasRenderingContext2D,
  raw: string,
  maxWidth: number,
  style: RichTextStyle,
  autoRedact: boolean,
  baseBold = false,
): WrappedRichLine[] {
  const out: WrappedRichLine[] = [];
  for (const para of String(raw || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!para) {
      out.push({ pieces: [], width: 0 });
      continue;
    }
    const runs = parseInlineRuns(para, autoRedact, baseBold);
    let linePieces: RichPiece[] = [];
    let lineW = 0;

    const flushLine = (): void => {
      let finalW = lineW;
      const last = linePieces[linePieces.length - 1];
      if (last?.kind === 'code' && last.trailGap) {
        finalW -= last.trailGap;
        last.trailGap = 0;
      }
      out.push({ pieces: linePieces, width: finalW });
      linePieces = [];
      lineW = 0;
    };

    const appendTextPiece = (txt: string, bold: boolean, italic: boolean, w: number): void => {
      const prev = linePieces[linePieces.length - 1];
      if (prev && prev.kind === 'text' && prev.bold === bold && prev.italic === italic) {
        prev.text += txt;
        ctx.font = textFontOf(style, bold, italic);
        const newW = ctx.measureText(prev.text).width;
        lineW += newW - prev.width;
        prev.width = newW;
      } else {
        linePieces.push({ kind: 'text', text: txt, bold, italic, width: w });
        lineW += w;
      }
    };

    for (const run of runs) {
      if (run.kind === 'masked') {
        const mw = Math.min(INLINE_MASK_W, Math.max(18, maxWidth));
        if (lineW > 0 && lineW + mw > maxWidth) flushLine();
        linePieces.push({ kind: 'masked', text: '', bold: false, italic: false, width: mw });
        lineW += mw;
        continue;
      }

      if (run.kind === 'code') {
        ctx.font = style.codeFont;
        const pillW = ctx.measureText(run.text).width + style.codePadX * 2;
        if (pillW <= maxWidth) {
          const leadGap = linePieces.length > 0 ? style.codeGapX : 0;
          if (lineW > 0 && lineW + leadGap + pillW > maxWidth) flushLine();
          const actualLead = linePieces.length > 0 ? style.codeGapX : 0;
          linePieces.push({
            kind: 'code',
            text: run.text,
            bold: false,
            italic: false,
            width: pillW,
            leadGap: actualLead,
            trailGap: style.codeGapX,
          });
          lineW += actualLead + pillW + style.codeGapX;
        } else {
          let chunk = '';
          const flushCodeChunk = (): void => {
            if (!chunk) return;
            ctx.font = style.codeFont;
            const cw = ctx.measureText(chunk).width + style.codePadX * 2;
            const actualLead = linePieces.length > 0 ? style.codeGapX : 0;
            linePieces.push({
              kind: 'code',
              text: chunk,
              bold: false,
              italic: false,
              width: cw,
              leadGap: actualLead,
              trailGap: style.codeGapX,
            });
            lineW += actualLead + cw + style.codeGapX;
            chunk = '';
          };
          for (const ch of Array.from(run.text)) {
            const next = chunk + ch;
            const nw = ctx.measureText(next).width + style.codePadX * 2;
            const lead = linePieces.length > 0 ? style.codeGapX : 0;
            if (lineW + lead + nw > maxWidth && (chunk || linePieces.length > 0)) {
              flushCodeChunk();
              flushLine();
              chunk = ch;
            } else {
              chunk = next;
            }
          }
          flushCodeChunk();
        }
        continue;
      }

      ctx.font = textFontOf(style, run.bold, run.italic);
      for (const tok of tokenizeTextForWrap(run.text)) {
        if (lineW === 0 && /^\s+$/u.test(tok)) continue;
        // 紧跟代码胶囊后的单个空格由胶囊外距承接，避免中英文混排出现过宽空洞
        if (tok === ' ' && linePieces[linePieces.length - 1]?.kind === 'code') continue;
        const tw = ctx.measureText(tok).width;
        if (lineW + tw <= maxWidth) {
          appendTextPiece(tok, run.bold, run.italic, tw);
          continue;
        }
        if (tw <= maxWidth && lineW > 0) {
          flushLine();
          if (/^\s+$/u.test(tok)) continue;
          appendTextPiece(tok, run.bold, run.italic, tw);
          continue;
        }
        let cur = '';
        for (const ch of Array.from(tok)) {
          const next = cur + ch;
          const nw = ctx.measureText(next).width;
          if (lineW + nw > maxWidth && (cur || linePieces.length > 0)) {
            if (cur) appendTextPiece(cur, run.bold, run.italic, ctx.measureText(cur).width);
            flushLine();
            cur = ch;
          } else {
            cur = next;
          }
        }
        if (cur) appendTextPiece(cur, run.bold, run.italic, ctx.measureText(cur).width);
      }
    }
    if (linePieces.length > 0) flushLine();
  }
  return out;
}

function wrapPlainSegmented(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  font: string,
  autoRedact: boolean,
): WrappedRichLine[] {
  const out: WrappedRichLine[] = [];
  ctx.font = font;
  for (const para of String(text || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!para) {
      out.push({ pieces: [], width: 0 });
      continue;
    }
    const segs: SensitiveSegment[] = splitSensitiveSegments(para, autoRedact);
    let linePieces: RichPiece[] = [];
    let lineW = 0;

    const flushLine = (): void => {
      out.push({ pieces: linePieces, width: lineW });
      linePieces = [];
      lineW = 0;
    };

    const appendText = (txt: string, w: number): void => {
      const prev = linePieces[linePieces.length - 1];
      if (prev && prev.kind === 'text') {
        prev.text += txt;
        const newW = ctx.measureText(prev.text).width;
        lineW += newW - prev.width;
        prev.width = newW;
      } else {
        linePieces.push({ kind: 'text', text: txt, bold: false, italic: false, width: w });
        lineW += w;
      }
    };

    for (const seg of segs) {
      if (seg.kind === 'masked') {
        const mw = Math.min(INLINE_MASK_W, Math.max(28, maxWidth));
        if (lineW > 0 && lineW + mw > maxWidth) flushLine();
        linePieces.push({ kind: 'masked', text: '', bold: false, italic: false, width: mw });
        lineW += mw;
        continue;
      }
      for (const tok of tokenizeTextForWrap(seg.text)) {
        if (lineW === 0 && /^\s+$/u.test(tok)) continue;
        const tw = ctx.measureText(tok).width;
        if (lineW + tw <= maxWidth) {
          appendText(tok, tw);
        } else if (tw <= maxWidth && lineW > 0) {
          flushLine();
          if (/^\s+$/u.test(tok)) continue;
          appendText(tok, tw);
        } else {
          let cur = '';
          for (const ch of Array.from(tok)) {
            const next = cur + ch;
            const nw = ctx.measureText(next).width;
            if (lineW + nw > maxWidth && (cur || linePieces.length > 0)) {
              if (cur) appendText(cur, ctx.measureText(cur).width);
              flushLine();
              cur = ch;
            } else {
              cur = next;
            }
          }
          if (cur) appendText(cur, ctx.measureText(cur).width);
        }
      }
    }
    if (linePieces.length > 0) flushLine();
  }
  return out;
}

/** 代码块折行：保留缩进并优先按空白边界换行，避免命令参数在窄屏从词中劈断 */
function wrapCodeLines(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  font: string,
): WrappedRichLine[] {
  const out: WrappedRichLine[] = [];
  ctx.font = font;
  for (const para of String(text || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!para) {
      out.push({ pieces: [], width: 0 });
      continue;
    }
    const segs = splitSensitiveSegments(para, false);
    let linePieces: RichPiece[] = [];
    let lineW = 0;

    const flushLine = (): void => {
      out.push({ pieces: linePieces, width: lineW });
      linePieces = [];
      lineW = 0;
    };

    const appendText = (txt: string, w: number): void => {
      const prev = linePieces[linePieces.length - 1];
      if (prev && prev.kind === 'text') {
        prev.text += txt;
        const newW = ctx.measureText(prev.text).width;
        lineW += newW - prev.width;
        prev.width = newW;
      } else {
        linePieces.push({ kind: 'text', text: txt, bold: false, italic: false, width: w });
        lineW += w;
      }
    };

    for (const seg of segs) {
      if (seg.kind === 'masked') {
        const mw = Math.min(INLINE_MASK_W, Math.max(28, maxWidth));
        if (lineW > 0 && lineW + mw > maxWidth) flushLine();
        linePieces.push({ kind: 'masked', text: '', bold: false, italic: false, width: mw });
        lineW += mw;
        continue;
      }
      const parts = seg.text.match(/\s+|\S+/gu) ?? [seg.text];
      for (const part of parts) {
        const pw = ctx.measureText(part).width;
        if (lineW + pw <= maxWidth) {
          appendText(part, pw);
          continue;
        }
        if (pw <= maxWidth && lineW > 0) {
          flushLine();
          if (/^\s+$/u.test(part)) continue;
          appendText(part, pw);
          continue;
        }
        let cur = '';
        for (const ch of Array.from(part)) {
          const next = cur + ch;
          const nw = ctx.measureText(next).width;
          if (lineW + nw > maxWidth && (cur || linePieces.length > 0)) {
            if (cur) appendText(cur, ctx.measureText(cur).width);
            flushLine();
            cur = ch;
          } else {
            cur = next;
          }
        }
        if (cur) appendText(cur, ctx.measureText(cur).width);
      }
    }
    if (linePieces.length > 0) flushLine();
  }
  return out;
}

function loadHtmlImage(src: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function drawRoundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

/** 四角独立圆角矩形（用于与网页对话区一致的微尖角提问气泡） */
function drawAsymRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  radii: readonly [number, number, number, number],
): void {
  const maxR = Math.min(w / 2, h / 2);
  const tl = Math.min(radii[0], maxR);
  const tr = Math.min(radii[1], maxR);
  const br = Math.min(radii[2], maxR);
  const bl = Math.min(radii[3], maxR);
  ctx.beginPath();
  ctx.moveTo(x + tl, y);
  ctx.lineTo(x + w - tr, y);
  ctx.arcTo(x + w, y, x + w, y + tr, tr);
  ctx.lineTo(x + w, y + h - br);
  ctx.arcTo(x + w, y + h, x + w - br, y + h, br);
  ctx.lineTo(x + bl, y + h);
  ctx.arcTo(x, y + h, x, y + h - bl, bl);
  ctx.lineTo(x, y + tl);
  ctx.arcTo(x, y, x + tl, y, tl);
  ctx.closePath();
}

/** 像素级斜纹涂红块：直接覆盖整块区域，不渲染底层原文或原图 */
function drawRedactedBlockCanvas(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  pal: Palette,
): void {
  ctx.save();
  drawRoundedRect(ctx, x, y, w, h, 8);
  ctx.fillStyle = pal.redactBg;
  ctx.fill();
  ctx.clip();
  ctx.strokeStyle = pal.redactHatch;
  ctx.globalAlpha = 0.16;
  ctx.lineWidth = 1.5;
  for (let dx = -h; dx < w + h; dx += 10) {
    ctx.beginPath();
    ctx.moveTo(x + dx, y);
    ctx.lineTo(x + dx + h, y + h);
    ctx.stroke();
  }
  ctx.restore();

  ctx.save();
  drawRoundedRect(ctx, x, y, w, h, 8);
  ctx.strokeStyle = pal.redactBd;
  ctx.lineWidth = 1;
  ctx.stroke();
  if (w >= 64 && h >= 18) {
    ctx.fillStyle = pal.redactFg;
    ctx.font = `500 11px ${SANS}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(w >= 160 ? '已隐私涂红 · 点击可复原' : '已涂红', x + w / 2, y + h / 2);
  }
  ctx.restore();
}

/** 像素级行内斜纹脱敏胶囊：敏感字段绝不进入 fillText */
function drawRedactedInlineCanvas(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  pal: Palette,
): void {
  const pillH = Math.max(14, Math.min(h - 2, 18));
  const pillY = y + Math.max(0, Math.round((h - pillH) / 2) - 1);
  ctx.save();
  drawRoundedRect(ctx, x + 1, pillY, Math.max(16, w - 2), pillH, 4);
  ctx.fillStyle = pal.redactBg;
  ctx.fill();
  ctx.clip();
  ctx.strokeStyle = pal.redactHatch;
  ctx.globalAlpha = 0.22;
  ctx.lineWidth = 1.2;
  for (let dx = -pillH; dx < w + pillH; dx += 6) {
    ctx.beginPath();
    ctx.moveTo(x + dx, pillY);
    ctx.lineTo(x + dx + pillH, pillY + pillH);
    ctx.stroke();
  }
  ctx.restore();

  ctx.save();
  drawRoundedRect(ctx, x + 1, pillY, Math.max(16, w - 2), pillH, 4);
  ctx.strokeStyle = pal.redactBd;
  ctx.lineWidth = 0.8;
  ctx.stroke();
  ctx.fillStyle = pal.redactFg;
  ctx.font = `500 10px ${SANS}`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText('已脱敏', x + w / 2, pillY + pillH / 2 + 0.5);
  ctx.restore();
}

function paintRichLine(
  ctx: CanvasRenderingContext2D,
  line: WrappedRichLine,
  x: number,
  y: number,
  textColor: string,
  style: RichTextStyle,
  pal: Palette,
): void {
  let curX = x;
  const centerY = y + style.lineH / 2;
  for (const p of line.pieces) {
    if (p.kind === 'masked') {
      drawRedactedInlineCanvas(ctx, curX, y, p.width, style.lineH, pal);
      curX += p.width;
    } else if (p.kind === 'code') {
      const lead = p.leadGap ?? 0;
      const trail = p.trailGap ?? 0;
      const px = curX + lead;
      const pillH = Math.max(16, style.lineH - 5);
      const pillY = centerY - pillH / 2 - 0.5;
      ctx.save();
      drawRoundedRect(ctx, px, pillY, p.width, pillH, 4.5);
      ctx.fillStyle = pal.inlineCodeBg;
      ctx.fill();
      ctx.strokeStyle = pal.inlineCodeBd;
      ctx.lineWidth = 0.75;
      ctx.stroke();
      ctx.font = style.codeFont;
      ctx.fillStyle = pal.inlineCodeText;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(p.text, px + style.codePadX, centerY - 0.5);
      ctx.restore();
      curX += lead + p.width + trail;
    } else {
      ctx.font = textFontOf(style, p.bold, p.italic);
      ctx.fillStyle = textColor;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(p.text, curX, centerY);
      curX += p.width;
    }
  }
}

function paintPlainLine(
  ctx: CanvasRenderingContext2D,
  line: WrappedRichLine,
  x: number,
  y: number,
  lineH: number,
  textColor: string,
  font: string,
  pal: Palette,
): void {
  let curX = x;
  const centerY = y + lineH / 2;
  for (const p of line.pieces) {
    if (p.kind === 'masked') {
      drawRedactedInlineCanvas(ctx, curX, y, p.width, lineH, pal);
      curX += p.width;
    } else {
      ctx.font = font;
      ctx.fillStyle = textColor;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(p.text, curX, centerY);
      curX += p.width;
    }
  }
}

/** 单行含脱敏胶囊的截断排版（用于回答头名字栏，超宽补省略号且绝不劈断 [[已脱敏]] 标记） */
function fitSingleLineSegmented(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  font: string,
): WrappedRichLine {
  ctx.font = font;
  const flat: string = String(text || '').replace(/\s+/gu, ' ').trim();
  const segs: SensitiveSegment[] = splitSensitiveSegments(flat, false);
  const full: RichPiece[] = [];
  let totalW = 0;
  for (const seg of segs) {
    if (seg.kind === 'masked') {
      const mw: number = Math.min(INLINE_MASK_W, Math.max(28, maxWidth));
      full.push({ kind: 'masked', text: '', bold: false, italic: false, width: mw });
      totalW += mw;
    } else if (seg.text) {
      const tw: number = ctx.measureText(seg.text).width;
      full.push({ kind: 'text', text: seg.text, bold: false, italic: false, width: tw });
      totalW += tw;
    }
  }
  if (totalW <= maxWidth) return { pieces: full, width: totalW };

  const ellW: number = ctx.measureText('…').width;
  const limit: number = Math.max(0, maxWidth - ellW);
  const pieces: RichPiece[] = [];
  let width = 0;
  for (const p of full) {
    if (width + p.width <= limit) {
      pieces.push(p);
      width += p.width;
      continue;
    }
    if (p.kind === 'text') {
      let cur = '';
      for (const ch of Array.from(p.text)) {
        const next: string = cur + ch;
        if (width + ctx.measureText(next).width > limit) break;
        cur = next;
      }
      if (cur) {
        const cw: number = ctx.measureText(cur).width;
        pieces.push({ kind: 'text', text: cur, bold: false, italic: false, width: cw });
        width += cw;
      }
    }
    break;
  }
  const last = pieces[pieces.length - 1];
  if (last && last.kind === 'text') {
    last.text += '…';
    const nw: number = ctx.measureText(last.text).width;
    width += nw - last.width;
    last.width = nw;
  } else {
    pieces.push({ kind: 'text', text: '…', bold: false, italic: false, width: ellW });
    width += ellW;
  }
  return { pieces, width };
}

function splitRawTableCells(line: string): string[] {
  return line.trim().replace(/^\|/u, '').replace(/\|$/u, '').split('|').map((c) => c.trim());
}

/** 根据各列自然单行宽计算表格列宽：每列先拿约 3 个字的保底宽，再按剩余需求分配，防超长列把短列挤成一团 */
function computeTableColWidths(
  ctx: CanvasRenderingContext2D,
  rawRows: string[][],
  cols: number,
  contentW: number,
  cellPadX: number,
  tableStyle: RichTextStyle,
  headStyle: RichTextStyle,
): number[] {
  if (cols <= 1) return [contentW];
  const emptyMin = Math.min(contentW / cols, cellPadX * 2 + 16);
  const natural = new Array<number>(cols).fill(emptyMin);
  rawRows.forEach((row, ri) => {
    const st = ri === 0 ? headStyle : tableStyle;
    for (let ci = 0; ci < cols; ci += 1) {
      const lines = wrapRichParagraph(ctx, row[ci] ?? '', 10000, st, false, ri === 0);
      const w = lines.reduce((m, l) => Math.max(m, l.width), 0) + cellPadX * 2 + 4;
      natural[ci] = Math.max(natural[ci], w);
    }
  });
  const sum = natural.reduce((a, b) => a + b, 0);
  if (sum <= contentW) {
    const extra = contentW - sum;
    return natural.map((w) => w + (extra * w) / sum);
  }
  const equalW = contentW / cols;
  // 每列保底约 3 个字宽（窄屏 38px + 左右内边距，宽屏 44px + 左右内边距），不超等分宽
  const floorW = Math.min(equalW, cellPadX * 2 + (cellPadX <= 8 ? 38 : 44));
  const widths = natural.map((w) => Math.min(floorW, Math.max(emptyMin, w)));
  let rem = contentW - widths.reduce((a, b) => a + b, 0);
  const weightCap = equalW * 2;
  for (let pass = 0; pass < cols + 2 && rem > 0.5; pass += 1) {
    let wSum = 0;
    const weights = new Array<number>(cols).fill(0);
    for (let ci = 0; ci < cols; ci += 1) {
      const need = Math.max(0, natural[ci] - widths[ci]);
      if (need > 0.5) {
        weights[ci] = Math.min(need, weightCap);
        wSum += weights[ci];
      }
    }
    if (wSum <= 0) break;
    let used = 0;
    for (let ci = 0; ci < cols; ci += 1) {
      if (weights[ci] <= 0) continue;
      const need = Math.max(0, natural[ci] - widths[ci]);
      const add = Math.min(need, (rem * weights[ci]) / wSum);
      widths[ci] += add;
      used += add;
    }
    if (used <= 0.1) break;
    rem -= used;
  }
  if (rem > 0.01) {
    let widest = 0;
    for (let ci = 1; ci < cols; ci += 1) {
      if (natural[ci] > natural[widest]) widest = ci;
    }
    widths[widest] += rem;
  }
  return widths;
}

/** 绘制与网页对话区一致的 6px 圆角彩色 T 号徽标 */
function drawTopicBadge(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  badge: string,
  hue: string,
): number {
  const height = 22;
  ctx.save();
  ctx.font = `600 12px ${SANS}`;
  const tagW = Math.max(height, Math.ceil(ctx.measureText(badge).width) + 14);
  drawRoundedRect(ctx, x, y, tagW, height, 6);
  ctx.fillStyle = hue;
  ctx.fill();
  ctx.fillStyle = '#FFFFFF';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(badge, x + tagW / 2, y + height / 2 + 0.5);
  ctx.restore();
  return tagW;
}

function releaseCanvas(canvas: HTMLCanvasElement): void {
  canvas.width = 0;
  canvas.height = 0;
}

function canvasToPng(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise<Blob | null>((resolve) => {
    try {
      canvas.toBlob((blob) => resolve(blob), 'image/png');
    } catch {
      resolve(null);
    }
  });
}

/** 渲染高清对话长图并返回全部可点击涂红区块的逻辑坐标表 */
export async function renderLongImageWithLayout(
  doc: ShareDocumentInput,
  opts: LongImageOptions = {},
): Promise<LongImageResult> {
  const pal = (opts.theme ?? doc.theme ?? 'light') === 'dark' ? DARK : LIGHT;
  const reqWidth = Math.max(360, Math.min(960, Math.round(opts.width ?? 740)));
  const autoRedact = Boolean(opts.redact?.auto);
  const redactedBlocks: ReadonlySet<string> = opts.redact?.redactedBlocks ?? new Set<string>();
  const restoredHitIds: ReadonlySet<string> | undefined = opts.redact?.restoredHitIds;

  // 与只读网页导出共用同一套去格式投影+跨行+单条还原脱敏结果，再交由 Canvas 绘制（手动涂红块保持原高度占位以便点选复原）
  const viewDoc: ShareDocumentInput = autoRedact
    ? applyShareRedaction(doc, {
        autoRedact: true,
        redactedBlockIds: new Set<string>(),
        restoredHitIds,
        keepRedactedImages: true,
      }).doc
    : doc;

  // 预加载内嵌图片（已手动涂红的图片跳过加载）和回答头的头像图
  const imgMap = new Map<string, HTMLImageElement>();
  for (let ti = 0; ti < viewDoc.turns.length; ti += 1) {
    const t = viewDoc.turns[ti];
    if (t.avatar && !imgMap.has(t.avatar)) {
      const face = await loadHtmlImage(t.avatar);
      if (face) imgMap.set(t.avatar, face);
    }
    const imgs = t.images ?? [];
    for (let ii = 0; ii < imgs.length; ii += 1) {
      if (redactedBlocks.has(imageBlockId(t, ii, ti))) continue;
      const im = imgs[ii];
      if (!imgMap.has(im.dataUrl)) {
        const loaded = await loadHtmlImage(im.dataUrl);
        if (loaded) imgMap.set(im.dataUrl, loaded);
      }
    }
  }

  const measureCanvas = document.createElement('canvas');
  measureCanvas.width = 16;
  measureCanvas.height = 16;
  const mctx = measureCanvas.getContext('2d');
  if (!mctx) {
    releaseCanvas(measureCanvas);
    imgMap.clear();
    throw new Error('画布初始化失败');
  }

  try {
    const paintAtDpr = async (dpr: number): Promise<LongImageResult | null> => {
      const budget = longImageCanvasBudget(reqWidth, dpr);
      const width = budget.width;
      const isNarrow = width <= 480;
      const outerPad = isNarrow ? 10 : 14;
      const padX = outerPad + (isNarrow ? 16 : 24);
      const contentW = width - padX * 2;
      const limitY = budget.maxLogicalHeight - FOOTER_RESERVE - outerPad;

      const bodyStyle: RichTextStyle = {
        regularFont: `400 15px ${SANS}`,
        boldFont: `600 15px ${SANS}`,
        italicFont: `italic 400 15px ${SANS}`,
        boldItalicFont: `italic 600 15px ${SANS}`,
        codeFont: `400 13px ${MONO}`,
        codePadX: 5.5,
        codeGapX: 3,
        lineH: 25,
      };
      const quoteStyle: RichTextStyle = {
        regularFont: `400 14px ${SANS}`,
        boldFont: `600 14px ${SANS}`,
        italicFont: `italic 400 14px ${SANS}`,
        boldItalicFont: `italic 600 14px ${SANS}`,
        codeFont: `400 12px ${MONO}`,
        codePadX: 4,
        codeGapX: 2.5,
        lineH: 22,
      };
      const tableBodyStyle: RichTextStyle = {
        regularFont: `400 ${isNarrow ? 12 : 13}px ${SANS}`,
        boldFont: `600 ${isNarrow ? 12 : 13}px ${SANS}`,
        italicFont: `italic 400 ${isNarrow ? 12 : 13}px ${SANS}`,
        boldItalicFont: `italic 600 ${isNarrow ? 12 : 13}px ${SANS}`,
        codeFont: `400 ${isNarrow ? 11 : 11.5}px ${MONO}`,
        codePadX: isNarrow ? 3.5 : 4,
        codeGapX: isNarrow ? 1.5 : 2,
        lineH: isNarrow ? 19 : 21,
      };
      const tableHeadStyle: RichTextStyle = {
        ...tableBodyStyle,
        regularFont: `600 ${isNarrow ? 12 : 13}px ${SANS}`,
        boldFont: `600 ${isNarrow ? 12 : 13}px ${SANS}`,
        italicFont: `italic 600 ${isNarrow ? 12 : 13}px ${SANS}`,
        boldItalicFont: `italic 600 ${isNarrow ? 12 : 13}px ${SANS}`,
      };

      const drawPass = (
        ctx: CanvasRenderingContext2D,
        dryRun: boolean,
        totalH: number,
        recordedBlocks?: LongImageBlockRect[],
      ): { height: number; truncated: boolean; done: number; started: number } => {
        let y = outerPad;
        let done = 0;
        let started = 0;
        let prevDrawnRole: 'owner' | 'agent' | null = null;

        if (!dryRun) {
          ctx.fillStyle = pal.outerBg;
          ctx.fillRect(0, 0, width, totalH);
          ctx.save();
          const sheetH = Math.max(120, totalH - outerPad - FRAMED_FOOTER_BAND);
          drawRoundedRect(ctx, outerPad + 0.5, outerPad + 0.5, width - outerPad * 2 - 1, sheetH - 1, 14);
          ctx.fillStyle = pal.cardBg;
          ctx.fill();
          ctx.strokeStyle = pal.cardBd;
          ctx.lineWidth = 1;
          ctx.stroke();
          ctx.restore();
        }

        // Header：标题与时间段/轮次副标题，记录条数收进页脚右侧不重复
        y += isNarrow ? 22 : 28;
        const titleFont = `600 ${isNarrow ? 18 : 19}px ${SANS}`;
        const titleLines = wrapPlainSegmented(ctx, viewDoc.title || 'Covey 对话分享', contentW, titleFont, false);
        for (const line of titleLines) {
          if (!dryRun) paintPlainLine(ctx, line, padX, y, 26, pal.t1, titleFont, pal);
          y += 27;
        }
        const metaText = viewDoc.subtitle || `共 ${viewDoc.turns.length} 条记录`;
        y += 5;
        const metaFont = `400 12.5px ${SANS}`;
        const metaLines = wrapPlainSegmented(ctx, metaText, contentW, metaFont, false);
        for (const ml of metaLines) {
          if (!dryRun) paintPlainLine(ctx, ml, padX, y, 18, pal.t3, metaFont, pal);
          y += 18;
        }
        y += 14;
        if (!dryRun) {
          ctx.fillStyle = pal.line;
          ctx.fillRect(padX, y, contentW, 1);
        }
        y += 24;

        // Turns
        let truncated = false;
        for (let ti = 0; ti < viewDoc.turns.length; ti += 1) {
          const turn = viewDoc.turns[ti];
          if (y > limitY - 40) {
            truncated = true;
            break;
          }
          // 字和图都没有（图没拉到）的记录不画；它照样占一个下标，涂红编号和网页、飞书文档对得上
          if (!turn.body.trim() && !(turn.images ?? []).length) {
            done = ti + 1;
            continue;
          }

          if (turn.role === 'owner') {
            // 提问对齐对话区柔和淡蓝微尖角气泡（带细蓝边、不写“我 · 时间”、引用加细蓝竖线）；新一轮提问前拉开轮次间距
            if (prevDrawnRole === 'agent') y += 20;
            else if (prevDrawnRole === 'owner') y -= 10;
            if (y > limitY - 40) {
              truncated = true;
              break;
            }
            const ownerBid = ownerBlockId(turn, ti);
            const ownerRedacted = redactedBlocks.has(ownerBid) || turn.body.trim() === REDACT_BLOCK_TOKEN;
            const said = ownerRedacted ? { quote: '', text: '' } : ownerShareText(turn.body);
            const bubbleMaxW = Math.round(contentW * (isNarrow ? 0.88 : 0.84));
            const innerPadX = isNarrow ? 15 : 18;
            const innerPadY = 13;
            const innerW = bubbleMaxW - innerPadX * 2;
            const quoteIndent = 10;
            const bodyFont = `400 15px ${SANS}`;
            const quoteFont = `400 13px ${SANS}`;
            const quoteLines = said.quote
              ? wrapPlainSegmented(ctx, `引用「${said.quote}」`, innerW - quoteIndent, quoteFont, false)
              : [];
            const quoteH = quoteLines.length ? quoteLines.length * 19 + 8 : 0;
            const allBodyLines = said.text ? wrapPlainSegmented(ctx, said.text, innerW, bodyFont, false) : [];
            const maxBodyLines = Math.max(0, Math.floor((limitY - y - innerPadY * 2 - quoteH) / 24));
            let bodyLines = allBodyLines;
            if (allBodyLines.length > maxBodyLines) {
              if (maxBodyLines < 1) {
                truncated = true;
                break;
              }
              bodyLines = allBodyLines.slice(0, maxBodyLines);
              truncated = true;
            }
            started = ti + 1;

            let maxLineW = ownerRedacted ? Math.min(innerW, 180) : 24;
            for (const l of quoteLines) maxLineW = Math.max(maxLineW, l.width + quoteIndent);
            for (const l of bodyLines) maxLineW = Math.max(maxLineW, l.width);
            const bubbleW = Math.min(bubbleMaxW, Math.ceil(maxLineW + innerPadX * 2 + 2));
            const imgItems: { bid: string; img: HTMLImageElement | null; w: number; h: number; redacted: boolean }[] = [];
            const bodyH = ownerRedacted ? 36 : bodyLines.length * 24;
            const hasBody = ownerRedacted || bodyLines.length > 0 || quoteLines.length > 0;
            let usedH = innerPadY * 2 + quoteH + bodyH;
            if (!truncated) {
              const rawImgs = turn.images ?? [];
              for (let ii = 0; ii < rawImgs.length; ii += 1) {
                const im = rawImgs[ii];
                const bid = imageBlockId(turn, ii, ti);
                const imRedacted = redactedBlocks.has(bid);
                const el = imRedacted ? null : (imgMap.get(im.dataUrl) ?? null);
                if (!imRedacted && !el) continue;
                const iw = el
                  ? Math.round(el.naturalWidth * Math.min(1, innerW / Math.max(1, el.naturalWidth), 320 / Math.max(1, el.naturalHeight)))
                  : Math.min(innerW, 220);
                const ih = el
                  ? Math.round(el.naturalHeight * Math.min(1, innerW / Math.max(1, el.naturalWidth), 320 / Math.max(1, el.naturalHeight)))
                  : 88;
                const addH = (imgItems.length === 0 && !hasBody ? 0 : 8) + ih;
                if (y + usedH + addH > limitY) {
                  truncated = true;
                  break;
                }
                imgItems.push({ bid, img: el, w: iw, h: ih, redacted: imRedacted });
                usedH += addH;
              }
            }
            const finalBubbleW = imgItems.length ? Math.max(bubbleW, ...imgItems.map((x) => x.w + innerPadX * 2)) : bubbleW;
            const bubbleH = usedH;
            const bx = width - padX - finalBubbleW;

            if (!dryRun) {
              ctx.save();
              drawAsymRoundedRect(ctx, bx, y, finalBubbleW, bubbleH, [14, 14, 5, 14]);
              ctx.fillStyle = pal.bubbleBg;
              ctx.fill();
              drawAsymRoundedRect(ctx, bx + 0.5, y + 0.5, finalBubbleW - 1, bubbleH - 1, [13.5, 13.5, 4.5, 13.5]);
              ctx.strokeStyle = pal.bubbleBd;
              ctx.lineWidth = 1;
              ctx.stroke();
              ctx.restore();

              let by = y + innerPadY;
              if (quoteLines.length) {
                const qTextH = quoteLines.length * 19;
                ctx.save();
                drawRoundedRect(ctx, bx + innerPadX, by + 2.5, 2.5, Math.max(12, qTextH - 5), 1.25);
                ctx.fillStyle = pal.bubbleQuoteBar;
                ctx.fill();
                ctx.restore();
                for (const l of quoteLines) {
                  paintPlainLine(ctx, l, bx + innerPadX + quoteIndent, by, 19, pal.bubbleQuoteText, quoteFont, pal);
                  by += 19;
                }
                by += 8;
              }
              if (ownerRedacted || bodyLines.length) {
                if (ownerRedacted) {
                  drawRedactedBlockCanvas(ctx, bx + innerPadX, by, finalBubbleW - innerPadX * 2, bodyH, pal);
                } else {
                  let ty = by;
                  for (const l of bodyLines) {
                    paintPlainLine(ctx, l, bx + innerPadX, ty, 24, pal.t1, bodyFont, pal);
                    ty += 24;
                  }
                }
              }
              if (hasBody) {
                // 涂红的是整句提问（连引用那行）：点气泡里字的那块就行
                recordedBlocks?.push({
                  id: ownerBid,
                  turnIndex: ti,
                  kind: 'owner',
                  label: '提问正文',
                  x: bx + innerPadX,
                  y: y + innerPadY,
                  w: finalBubbleW - innerPadX * 2,
                  h: Math.max(24, quoteH + bodyH),
                  redacted: ownerRedacted,
                });
              }
              by += bodyH;
              imgItems.forEach((ih, k) => {
                if (k > 0 || hasBody) by += 8;
                if (ih.redacted || !ih.img) {
                  drawRedactedBlockCanvas(ctx, bx + innerPadX, by, ih.w, ih.h, pal);
                } else {
                  ctx.drawImage(ih.img, bx + innerPadX, by, ih.w, ih.h);
                }
                recordedBlocks?.push({
                  id: ih.bid,
                  turnIndex: ti,
                  kind: 'image',
                  label: '附图',
                  x: bx + innerPadX,
                  y: by,
                  w: ih.w,
                  h: ih.h,
                  redacted: ih.redacted,
                });
                by += ih.h;
              });
            }
            y += bubbleH + 20;
            prevDrawnRole = 'owner';
            if (truncated) break;
            done = ti + 1;
            continue;
          }

          // 回答平铺：暖石圆角回答头横条（彩色 6px 圆角 T 号徽标、圆头像图或名字首字）+ 短名 + 淡一档的时间
          const who = turn.who || 'Covey';
          started = ti + 1;
          const headBarH = 34;
          if (!dryRun) {
            const headCenterY = y + headBarH / 2;
            ctx.save();
            drawRoundedRect(ctx, padX + 0.5, y + 0.5, contentW - 1, headBarH - 1, 8);
            ctx.fillStyle = pal.whoBarBg;
            ctx.fill();
            ctx.strokeStyle = pal.whoBarBd;
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.restore();

            const headX = padX + 10;
            const badgeTop = Math.round(headCenterY - 11);
            const face = turn.avatar ? imgMap.get(turn.avatar) : undefined;
            let nameX = headX + 30;
            if (face) {
              ctx.save();
              drawRoundedRect(ctx, headX, badgeTop, 22, 22, 11);
              ctx.clip();
              ctx.drawImage(face, headX, badgeTop, 22, 22);
              ctx.restore();
            } else if (turn.badge) {
              const tagW = drawTopicBadge(ctx, headX, badgeTop, turn.badge, turn.hue || pal.brand);
              nameX = headX + tagW + 9;
            } else {
              drawRoundedRect(ctx, headX, badgeTop, 22, 22, 11);
              ctx.fillStyle = pal.brand;
              ctx.fill();
              ctx.font = `600 11px ${SANS}`;
              ctx.fillStyle = '#FFFFFF';
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              const initial = Array.from(who.split(REDACT_INLINE_TOKEN).join('').trim())[0] ?? 'C';
              ctx.fillText(initial, headX + 11, badgeTop + 11);
            }
            const whoFont = `600 14px ${SANS}`;
            const timeFont = `400 12px ${SANS}`;
            let timeReserve = 0;
            if (turn.time) {
              ctx.font = timeFont;
              timeReserve = Math.min(120, Math.ceil(ctx.measureText(turn.time).width) + 12);
            }
            const nameMax = Math.max(40, padX + contentW - 10 - nameX - Math.max(72, timeReserve));
            const whoLine = fitSingleLineSegmented(ctx, who, nameMax, whoFont);
            paintPlainLine(ctx, whoLine, nameX, y, headBarH, pal.t1, whoFont, pal);
            if (turn.time) {
              ctx.textAlign = 'left';
              ctx.textBaseline = 'middle';
              ctx.font = timeFont;
              ctx.fillStyle = pal.t4;
              ctx.fillText(turn.time, nameX + 8 + whoLine.width, headCenterY + 1);
            }
          }
          y += headBarH + 12;

          const blocks = parseShareMarkdownBlocks(turn.body);
          for (let bi = 0; bi < blocks.length; bi += 1) {
            const b = blocks[bi];
            const bid = agentBlockId(turn, bi, ti);
            const isBlockRedacted = redactedBlocks.has(bid) || b.rawLines.join('\n').trim() === REDACT_BLOCK_TOKEN;
            if (y > limitY - 24) {
              truncated = true;
              break;
            }
            const startY = y;
            if (b.kind === 'heading') {
              const fs = (b.level ?? 2) <= 2 ? 16 : 15;
              const hStyle: RichTextStyle = {
                regularFont: `600 ${fs}px ${SANS}`,
                boldFont: `600 ${fs}px ${SANS}`,
                italicFont: `italic 600 ${fs}px ${SANS}`,
                boldItalicFont: `italic 600 ${fs}px ${SANS}`,
                codeFont: `500 ${fs - 2}px ${MONO}`,
                codePadX: 4,
                codeGapX: 2.5,
                lineH: fs + 8,
              };
              const rawTitle = b.rawLines.map((l) => l.replace(/^#{1,6}\s+/u, '').trim()).join(' ');
              const wrapped = wrapRichParagraph(ctx, rawTitle, contentW, hStyle, false, true);
              y += 4;
              const blockTop = y;
              const shownLines: WrappedRichLine[] = [];
              for (const l of wrapped) {
                if (y + hStyle.lineH > limitY) {
                  truncated = true;
                  break;
                }
                shownLines.push(l);
                y += hStyle.lineH;
              }
              const blockH = Math.max(hStyle.lineH, y - blockTop);
              if (!dryRun && shownLines.length) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, blockTop, contentW, blockH, pal);
                } else {
                  let hy = blockTop;
                  for (const l of shownLines) {
                    paintRichLine(ctx, l, padX, hy, pal.t1, hStyle, pal);
                    hy += hStyle.lineH;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'heading', label: '标题', x: padX, y: blockTop, w: contentW, h: blockH, redacted: isBlockRedacted });
              }
              if (truncated) break;
              y += 6;
            } else if (b.kind === 'code') {
              const font = `400 12.5px ${MONO}`;
              const codePadX = 14;
              const codePadY = 11;
              const codeLineH = 19;
              const wrapped = b.lines.flatMap((l) => wrapCodeLines(ctx, l, contentW - codePadX * 2, font));
              const maxCodeLines = Math.floor((limitY - y - codePadY * 2) / codeLineH);
              if (maxCodeLines < 1) {
                truncated = true;
                break;
              }
              const shown = wrapped.length > maxCodeLines ? wrapped.slice(0, maxCodeLines) : wrapped;
              if (shown.length < wrapped.length) truncated = true;
              const boxH = Math.max(38, shown.length * codeLineH + codePadY * 2);
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, boxH, pal);
                } else {
                  drawRoundedRect(ctx, padX, y, contentW, boxH, 8);
                  ctx.fillStyle = pal.codeBg;
                  ctx.fill();
                  drawRoundedRect(ctx, padX + 0.5, y + 0.5, contentW - 1, boxH - 1, 7.5);
                  ctx.strokeStyle = pal.line;
                  ctx.lineWidth = 1;
                  ctx.stroke();
                  let cy = y + codePadY;
                  for (const l of shown) {
                    paintPlainLine(ctx, l, padX + codePadX, cy, codeLineH, pal.t1, font, pal);
                    cy += codeLineH;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'code', label: '代码块', x: padX, y, w: contentW, h: boxH, redacted: isBlockRedacted });
              }
              y += boxH + 12;
              if (truncated) break;
            } else if (b.kind === 'table' && b.rows?.length) {
              const rawTableRows: string[][] = b.rawLines
                .filter((_, idx) => idx !== 1)
                .map((l) => splitRawTableCells(l));
              const cols = Math.max(1, ...rawTableRows.map((r) => r.length));
              const cellPadX = isNarrow ? 7 : 12;
              const cellPadY = isNarrow ? 7 : 8;
              const colWidths = computeTableColWidths(ctx, rawTableRows, cols, contentW, cellPadX, tableBodyStyle, tableHeadStyle);
              const colOffsets: number[] = [];
              let accX = 0;
              for (const cw of colWidths) {
                colOffsets.push(accX);
                accX += cw;
              }
              const rowLayouts = rawTableRows.map((row, ri) => {
                const st = ri === 0 ? tableHeadStyle : tableBodyStyle;
                const cellLines = Array.from({ length: cols }, (_, ci) =>
                  wrapRichParagraph(ctx, row[ci] ?? '', Math.max(12, colWidths[ci] - cellPadX * 2), st, false, ri === 0),
                );
                const maxLines = Math.max(1, ...cellLines.map((cl) => cl.length));
                return { cellLines, style: st, h: maxLines * st.lineH + cellPadY * 2 };
              });
              const shownRows: typeof rowLayouts = [];
              let tableH = 0;
              for (const rl of rowLayouts) {
                if (y + tableH + rl.h > limitY) {
                  truncated = true;
                  break;
                }
                shownRows.push(rl);
                tableH += rl.h;
              }
              if (!shownRows.length) {
                truncated = true;
                break;
              }
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, tableH, pal);
                } else {
                  ctx.save();
                  drawRoundedRect(ctx, padX, y, contentW, tableH, 8);
                  ctx.clip();
                  let ry = y;
                  shownRows.forEach((rl, ri) => {
                    if (ri === 0) {
                      ctx.fillStyle = pal.tableHeadBg;
                      ctx.fillRect(padX, ry, contentW, rl.h);
                    }
                    if (ri > 0) {
                      ctx.fillStyle = pal.line;
                      ctx.fillRect(padX, ry, contentW, 1);
                    }
                    const color = ri === 0 ? pal.t2 : pal.t1;
                    rl.cellLines.forEach((cl, ci) => {
                      const colX = padX + colOffsets[ci];
                      ctx.save();
                      drawRoundedRect(ctx, colX, ry, colWidths[ci], rl.h, 0);
                      ctx.clip();
                      let ly = ry + cellPadY;
                      for (const line of cl) {
                        paintRichLine(ctx, line, colX + cellPadX, ly, color, rl.style, pal);
                        ly += rl.style.lineH;
                      }
                      ctx.restore();
                    });
                    ry += rl.h;
                  });
                  ctx.restore();
                  drawRoundedRect(ctx, padX + 0.5, y + 0.5, contentW - 1, tableH - 1, 7.5);
                  ctx.strokeStyle = pal.line;
                  ctx.lineWidth = 1;
                  ctx.stroke();
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'table', label: '表格', x: padX, y, w: contentW, h: tableH, redacted: isBlockRedacted });
              }
              y += tableH + 12;
              if (truncated) break;
            } else if (b.kind === 'quote') {
              const rawQLines = b.rawLines.map((l) => l.trim().replace(/^>\s?/u, ''));
              const wrapped = rawQLines.flatMap((l) => wrapRichParagraph(ctx, l, contentW - 18, quoteStyle, false));
              const maxQuoteLines = Math.floor((limitY - y - 4) / quoteStyle.lineH);
              if (maxQuoteLines < 1) {
                truncated = true;
                break;
              }
              const shown = wrapped.length > maxQuoteLines ? wrapped.slice(0, maxQuoteLines) : wrapped;
              if (shown.length < wrapped.length) truncated = true;
              const qH = Math.max(26, shown.length * quoteStyle.lineH + 4);
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, qH, pal);
                } else {
                  ctx.fillStyle = pal.brand;
                  drawRoundedRect(ctx, padX, y + 2, 2.5, qH - 4, 1.25);
                  ctx.fill();
                  let qy = y + 2;
                  for (const l of shown) {
                    paintRichLine(ctx, l, padX + 12, qy, pal.t2, quoteStyle, pal);
                    qy += quoteStyle.lineH;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'quote', label: '引用', x: padX, y, w: contentW, h: qH, redacted: isBlockRedacted });
              }
              y += qH + 10;
              if (truncated) break;
            } else if (b.kind === 'list') {
              // 列表悬挂缩进 + 行内富文本 + 条目间 7px 呼吸间距
              interface ListItemLayout {
                indentPx: number;
                gutterW: number;
                marker: string | null;
                lines: WrappedRichLine[];
                yTop: number;
              }
              const items: ListItemLayout[] = [];
              const numFont = `500 14px ${SANS}`;
              // 同一列表块内的有序条目共用统一编号槽宽，避免 9. 到 10. 时正文左边缘右跳
              ctx.font = numFont;
              let olGutterW = 22;
              for (const rawLine of b.rawLines) {
                const m = /^(\s*)(\d+\.)\s+/u.exec(rawLine);
                if (m) olGutterW = Math.max(olGutterW, Math.ceil(ctx.measureText(m[2]).width) + 8);
              }
              for (const rawLine of b.rawLines) {
                const olMatch = /^(\s*)(\d+\.)\s+(.*)$/u.exec(rawLine);
                const ulMatch = !olMatch ? /^(\s*)[-*+]\s+(.*)$/u.exec(rawLine) : null;
                let indentPx = 0;
                let gutterW = 16;
                let marker: string | null = null;
                let bodyText = rawLine;
                if (olMatch) {
                  indentPx = Math.min(2, Math.floor(olMatch[1].length / 2)) * 16;
                  marker = olMatch[2];
                  gutterW = olGutterW;
                  bodyText = olMatch[3];
                } else if (ulMatch) {
                  indentPx = Math.min(2, Math.floor(ulMatch[1].length / 2)) * 16;
                  marker = null;
                  gutterW = 16;
                  bodyText = ulMatch[2];
                }
                const itemMaxW = Math.max(80, contentW - indentPx - gutterW);
                const wrappedLines = wrapRichParagraph(ctx, bodyText, itemMaxW, bodyStyle, false);
                const shownLines: WrappedRichLine[] = [];
                if (items.length > 0 && y + 7 < limitY) y += 7;
                const itemTop = y;
                for (const wl of wrappedLines) {
                  if (y + bodyStyle.lineH > limitY) {
                    truncated = true;
                    break;
                  }
                  shownLines.push(wl);
                  y += bodyStyle.lineH;
                }
                if (shownLines.length) items.push({ indentPx, gutterW, marker, lines: shownLines, yTop: itemTop });
                if (truncated) break;
              }
              const blockH = Math.max(26, y - startY);
              if (!dryRun && items.length) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, startY, contentW, blockH, pal);
                } else {
                  for (const it of items) {
                    const baseX = padX + it.indentPx;
                    if (it.marker === null) {
                      // 用 drawRoundedRect 画圆点，兼容全部精简 Canvas 2D 上下文
                      ctx.save();
                      ctx.fillStyle = pal.bullet;
                      drawRoundedRect(ctx, baseX + 3.2, it.yTop + bodyStyle.lineH / 2 - 2.3, 4.6, 4.6, 2.3);
                      ctx.fill();
                      ctx.restore();
                    } else {
                      ctx.save();
                      ctx.font = numFont;
                      ctx.fillStyle = pal.t3;
                      ctx.textAlign = 'left';
                      ctx.textBaseline = 'middle';
                      ctx.fillText(it.marker, baseX, it.yTop + bodyStyle.lineH / 2);
                      ctx.restore();
                    }
                    let ly = it.yTop;
                    for (const wl of it.lines) {
                      paintRichLine(ctx, wl, baseX + it.gutterW, ly, pal.t1, bodyStyle, pal);
                      ly += bodyStyle.lineH;
                    }
                  }
                }
                recordedBlocks?.push({
                  id: bid,
                  turnIndex: ti,
                  kind: 'list',
                  label: '列表',
                  x: padX,
                  y: startY,
                  w: contentW,
                  h: blockH,
                  redacted: isBlockRedacted,
                });
              }
              if (truncated) break;
              y += 12;
            } else {
              const wrapped = b.rawLines.flatMap((l) => wrapRichParagraph(ctx, l, contentW, bodyStyle, false));
              const shown: WrappedRichLine[] = [];
              for (const l of wrapped) {
                if (y + bodyStyle.lineH > limitY) {
                  truncated = true;
                  break;
                }
                shown.push(l);
                y += bodyStyle.lineH;
              }
              const blockH = Math.max(26, y - startY);
              if (!dryRun && shown.length) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, startY, contentW, blockH, pal);
                } else {
                  let py = startY;
                  for (const l of shown) {
                    paintRichLine(ctx, l, padX, py, pal.t1, bodyStyle, pal);
                    py += bodyStyle.lineH;
                  }
                }
                recordedBlocks?.push({
                  id: bid,
                  turnIndex: ti,
                  kind: 'paragraph',
                  label: '段落',
                  x: padX,
                  y: startY,
                  w: contentW,
                  h: blockH,
                  redacted: isBlockRedacted,
                });
              }
              if (truncated) break;
              y += 10;
            }
          }
          if (truncated) break;

          const rawImgs = turn.images ?? [];
          for (let ii = 0; ii < rawImgs.length; ii += 1) {
            const im = rawImgs[ii];
            const bid = imageBlockId(turn, ii, ti);
            const imRedacted = redactedBlocks.has(bid);
            const el = imRedacted ? null : (imgMap.get(im.dataUrl) ?? null);
            if (!imRedacted && !el) continue;
            const scale = el ? Math.min(1, contentW / Math.max(1, el.naturalWidth), 420 / Math.max(1, el.naturalHeight)) : 1;
            const iw = el ? Math.round(el.naturalWidth * scale) : Math.min(contentW, 320);
            const ih = el ? Math.round(el.naturalHeight * scale) : 110;
            if (y + ih + 10 > limitY) {
              truncated = true;
              break;
            }
            if (!dryRun) {
              if (imRedacted || !el) {
                drawRedactedBlockCanvas(ctx, padX, y, iw, ih, pal);
              } else {
                ctx.drawImage(el, padX, y, iw, ih);
              }
              recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'image', label: '附图', x: padX, y, w: iw, h: ih, redacted: imRedacted });
            }
            y += ih + 10;
          }
          if (truncated) break;
          y += 12;
          prevDrawnRole = 'agent';
          done = ti + 1;
        }

        if (truncated) {
          ctx.font = `400 12px ${SANS}`;
          if (!dryRun) {
            ctx.fillStyle = pal.t3;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'top';
            ctx.fillText('… 内容较长已截断，完整内容请改用「飞书文档」或「网页分享」', padX, y);
          }
          y += 24;
        }

        // Footer：落在轻纸卡外底托上，克制呈现品牌与记录总数，避免卡底边+分割线双层叠线
        y += 14;
        const footCy = y + FRAMED_FOOTER_BAND / 2;
        if (!dryRun) {
          ctx.save();
          const fLeft = outerPad + 8;
          const fRight = width - outerPad - 8;
          ctx.fillStyle = pal.brand;
          drawRoundedRect(ctx, fLeft + 0.5, footCy - 3.5, 7, 7, 3.5);
          ctx.fill();
          ctx.font = `600 12px ${SANS}`;
          ctx.fillStyle = pal.t2;
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText('Covey', fLeft + 13, footCy);
          const brandW = ctx.measureText('Covey').width;
          ctx.font = `400 12px ${SANS}`;
          ctx.fillStyle = pal.t4;
          ctx.fillText('· 工作台对话分享', fLeft + 18 + brandW, footCy);

          ctx.textAlign = 'right';
          ctx.fillStyle = pal.t4;
          ctx.fillText(`共 ${viewDoc.turns.length} 条记录`, fRight, footCy);
          ctx.restore();
        }
        y += FRAMED_FOOTER_BAND;
        return { height: Math.min(budget.maxLogicalHeight, Math.max(200, Math.ceil(y))), truncated, done, started: Math.max(done, started) };
      };

      const totalH = drawPass(mctx, true, 0).height;
      const canvas = document.createElement('canvas');
      try {
        canvas.width = width * dpr;
        canvas.height = totalH * dpr;
        const ctx = canvas.getContext('2d');
        if (!ctx) return null;
        ctx.scale(dpr, dpr);
        const blocks: LongImageBlockRect[] = [];
        const drawn = drawPass(ctx, false, totalH, blocks);
        const blob = await canvasToPng(canvas);
        if (!blob) return null;
        return { blob, width, height: totalH, blocks, truncated: drawn.truncated, turnsDone: drawn.done, turnsStarted: drawn.started };
      } finally {
        releaseCanvas(canvas);
      }
    };

    // 先按 2x 高清渲染；移动端内存紧张导致导出失败时自动降级 1x 兜底
    const hi = await paintAtDpr(2);
    if (hi) return hi;
    const lo = await paintAtDpr(1);
    if (lo) return lo;
    throw new Error('长图生成失败，请减少勾选轮次或改用飞书文档/网页分享');
  } finally {
    releaseCanvas(measureCanvas);
    imgMap.clear();
  }
}

export async function renderLongImage(doc: ShareDocumentInput, opts: LongImageOptions = {}): Promise<Blob> {
  const res = await renderLongImageWithLayout(doc, opts);
  return res.blob;
}
