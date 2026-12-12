/* 双版本回复展示解析与历史飞书灰字尾注清理（数据约定 v97）：
 * - 桌面默认展示完整原稿（body），手机窄屏默认展示大白话简版（plain_body），按单条记住手动切换；
 * - 上线前的历史老消息 body 末尾可能残留飞书专用的 <font color='grey'>…raw-reply.md…</font> 尾注，
 *   渲染与复制时干净剥除，同时严格跟踪围栏代码块并避开缩进代码与行内代码，绝不误伤代码示例里的 <font>。
 * 纯函数，无 DOM/React 依赖，可直接由 Node 单测加载。 */
import type { TurnView } from '@shared/api.interface';

export type ReplyVariantMode = 'full' | 'plain';

export interface ResolvedReplyVariant {
  /** 该条回复是否同时具备不同的完整原稿与大白话简版（无 plain_body 时为 false，不渲染切换入口） */
  hasDual: boolean;
  /** 当前展示版本 */
  mode: ReplyVariantMode;
  /** 剥除历史灰字尾注后的完整原稿 */
  fullBody: string;
  /** 剥除历史灰字尾注后的大白话简版（无则为空串） */
  plainBody: string;
  /** 当前展示与复制对应的正文 */
  activeBody: string;
  /** 一键切换按钮上的动作词 */
  switchLabel: string;
  /** 当前版本轻提示词 */
  modeLabel: string;
  /** 复制按钮的无障碍与提示文案 */
  copyLabel: string;
}

const HAS_FONT_CLOSE_RE = /<\/font>/iu;
const FENCE_OPEN_RE = /^( {0,3})(`{3,}|~{3,})(.*)$/u;
const GREY_FONT_SEG =
  `<font\\s+color\\s*=\\s*(?:'gr(?:e|a)y'|"gr(?:e|a)y")\\s*>(?:(?!<\\/?font\\b)[^\\n])*<\\/font>`;
const LEGACY_GREY_TAIL_LINE_RE = new RegExp(
  `^ {0,3}${GREY_FONT_SEG}(?:[ \\t]*(?:\\[[^\\]\\n]+\\]\\([^)\\n]+\\)[ \\t]*)?${GREY_FONT_SEG})*[ \\t]*$`,
  'iu',
);
const LEGACY_GREY_TAIL_MARKER_RE = /raw-reply|原始技术稿|完整原稿/iu;

/** 逐行标记哪些行处于围栏代码块（含开启/闭合行与未闭合围栏内部），遵循 CommonMark 规则 */
function fencedLineFlags(lines: readonly string[]): boolean[] {
  const flags: boolean[] = new Array<boolean>(lines.length).fill(false);
  let openChar = '';
  let openLen = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];
    if (!openChar) {
      const m: RegExpExecArray | null = FENCE_OPEN_RE.exec(line);
      if (m && !(m[2][0] === '`' && m[3].includes('`'))) {
        openChar = m[2][0];
        openLen = m[2].length;
        flags[i] = true;
      }
      continue;
    }
    flags[i] = true;
    const trimmed: string = line.replace(/^ {0,3}/u, '').replace(/[ \t]+$/u, '');
    if (trimmed.length >= openLen && trimmed[0] === openChar && trimmed.split('').every((c: string) => c === openChar)) {
      openChar = '';
      openLen = 0;
    }
  }
  return flags;
}

/** 剥除历史老消息末尾残留的飞书灰字尾注（如 <font color='grey'>…raw-reply.md…</font>）；
 *  只清文末独立灰字行及紧邻的分隔空行，围栏代码块、缩进代码块、行内代码和正文中间内容一律不动。 */
export function stripLegacyGreyNote(text: string | null | undefined): string {
  const raw: string = text ?? '';
  if (!raw || !HAS_FONT_CLOSE_RE.test(raw)) return raw;

  const lines: string[] = raw.replace(/\r\n?/gu, '\n').split('\n');
  const inFence: boolean[] = fencedLineFlags(lines);

  let end: number = lines.length - 1;
  while (end >= 0 && !lines[end].trim()) end -= 1;

  let stripped = false;
  while (
    end >= 0
    && !inFence[end]
    && LEGACY_GREY_TAIL_LINE_RE.test(lines[end])
    && LEGACY_GREY_TAIL_MARKER_RE.test(lines[end])
  ) {
    stripped = true;
    end -= 1;
    while (end >= 0 && !lines[end].trim()) end -= 1;
  }

  if (!stripped) return raw;
  return end < 0 ? '' : lines.slice(0, end + 1).join('\n');
}

/** 不同设备宽度的默认版本：电脑看完整原稿，手机窄屏看大白话简版 */
export function defaultReplyVariant(desktop: boolean): ReplyVariantMode {
  return desktop ? 'full' : 'plain';
}

/** 单条消息在 FoldScope 里的记忆键 */
export function replyVariantFoldKey(turn: Pick<TurnView, 'key' | 'seq'>): string {
  return `rv|${turn.key || turn.seq}`;
}

/** 解析一条回复当前应展示的正文、版本状态与按钮文案 */
export function resolveReplyVariant(
  turn: Pick<TurnView, 'body' | 'plain_body'>,
  desktop: boolean,
  storedPlain?: boolean,
): ResolvedReplyVariant {
  const fullBody: string = stripLegacyGreyNote(turn.body);
  const plainBody: string = stripLegacyGreyNote(turn.plain_body);
  const fullTrimmed: string = fullBody.trim();
  const plainTrimmed: string = plainBody.trim();
  const hasDual: boolean = Boolean(fullTrimmed && plainTrimmed && fullTrimmed !== plainTrimmed);
  const showPlain: boolean = hasDual ? (storedPlain ?? !desktop) : false;
  const mode: ReplyVariantMode = showPlain ? 'plain' : 'full';
  const activeBody: string = showPlain ? plainBody : (fullBody || plainBody);

  return {
    hasDual,
    mode,
    fullBody,
    plainBody,
    activeBody,
    switchLabel: showPlain ? '看原稿' : '看简版',
    modeLabel: showPlain ? '简版' : '原稿',
    copyLabel: hasDual ? (showPlain ? '复制简版' : '复制原稿') : '复制这条回答',
  };
}
