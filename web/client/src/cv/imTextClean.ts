/**
 * 聊天预览文本清洗与正文围栏代码块拆分纯逻辑（零 React/DOM 依赖）：
 * - 剥离会话列表预览、搜索摘要、审批/卡片标题里残留的成对 Markdown 符号与异常占位豆腐块字符；
 * - 提取内联表情标签片段，供预览行把已知表情渲染为小图标；
 * - 拆分普通消息正文中的围栏代码块，避免整段正文走 Markdown 解析误伤 @提及 和原样文本。
 */

/** 不可见控制字符或常见的异常缺字占位块（U+25AF ▯、U+FFFD 、私用区码位） */
const TOFU_CHAR_RE = /[\u25AF\u25A1\uFFFD\uE000-\uF8FF]/gu;
const CONTROL_CHAR_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/gu;
const HEADING_PREFIX_RE = /(?:^|\n)\s{0,3}#{1,6}\s+/gu;
const BOLD_STAR_RE = /\*\*([^\n*](?:[^\n]*?[^\n*])?)\*\*/gu;
const BOLD_UNDER_RE = /(?<![A-Za-z0-9_])__([^\n_](?:[^\n]*?[^\n_])?)__(?![A-Za-z0-9_])/gu;
const STRIKE_RE = /~~([^\n~](?:[^\n]*?[^\n~])?)~~/gu;
const INLINE_CODE_RE = /`([^`\n]+)`/gu;
const MD_LINK_RE = /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/gu;
const ORPHAN_BOLD_RE = /\*\*/gu;
const INLINE_EMOTION_TAG_RE = /\[([^\[\]\n]{1,20})\]/gu;

export type ImPreviewToken =
  | { kind: 'text'; text: string }
  | { kind: 'emotion'; label: string; raw: string };

/**
 * 清洗单行或短文本预览：
 * - 剥离 Markdown 粗体、删除线、行内代码反引号、标题井号与行内链接包装；
 * - 移除 `▯` / `` / 私用区豆腐块占位字符；
 * - 压缩多余空白为单个空格，便于列表预览、搜索摘要和卡片标题整洁展示。
 */
export function cleanImPreviewText(raw: string): string {
  if (!raw) return '';
  let s = raw
    .replace(CONTROL_CHAR_RE, '')
    .replace(TOFU_CHAR_RE, '')
    .replace(MD_LINK_RE, '$1')
    .replace(HEADING_PREFIX_RE, ' ');
  // 跑两遍剥除嵌套粗体/删除线/行内代码
  for (let i = 0; i < 2; i += 1) {
    s = s
      .replace(BOLD_STAR_RE, '$1')
      .replace(BOLD_UNDER_RE, '$1')
      .replace(STRIKE_RE, '$1')
      .replace(INLINE_CODE_RE, '$1');
  }
  s = s.replace(ORPHAN_BOLD_RE, '');
  // 清除孤立成对反引号残留
  if (s.includes('`')) s = s.replace(/`/gu, '');
  return s.replace(/\s+/gu, ' ').trim();
}

/**
 * 将清洗后的预览文本按 `[标签]` 切分为文本与候选表情标签片段：
 * 仅当 `resolveEmotion(label)` 命中已知表情键时返回 `emotion` 片段，其余保持纯文本（避免把 `[图片]`、`[审批]` 误当表情）。
 */
export function splitPreviewEmotionTokens(
  raw: string,
  hasEmotion: (label: string) => boolean,
): ImPreviewToken[] {
  const cleaned = cleanImPreviewText(raw);
  if (!cleaned) return [];
  const out: ImPreviewToken[] = [];
  let last = 0;
  for (const m of cleaned.matchAll(INLINE_EMOTION_TAG_RE)) {
    if (m.index === undefined) continue;
    const label = m[1].trim();
    if (!label || !hasEmotion(label)) continue;
    if (m.index > last) {
      out.push({ kind: 'text', text: cleaned.slice(last, m.index) });
    }
    out.push({ kind: 'emotion', label, raw: m[0] });
    last = m.index + m[0].length;
  }
  if (last < cleaned.length) {
    out.push({ kind: 'text', text: cleaned.slice(last) });
  }
  return out;
}

export type ImMessageBodyChunk =
  | { kind: 'text'; text: string }
  | { kind: 'code'; language: string; code: string };

const FENCED_CODE_RE = /(?:^|\n)[ \t]*```([A-Za-z0-9_+#.-]{0,32})[ \t]*\r?\n([\s\S]*?)\r?\n[ \t]*```[ \t]*(?=\r?\n|$)/gu;

/**
 * 从普通聊天消息正文中拆分围栏代码块（```lang ... ```）：
 * - 非代码段保持原文不变，继续走 @提及 与链接安全切分；
 * - 未闭合围栏保持纯文本不强行截断。
 */
export function splitFencedCodeChunks(text: string): ImMessageBodyChunk[] {
  if (!text || !text.includes('```')) {
    return text ? [{ kind: 'text', text }] : [];
  }
  const out: ImMessageBodyChunk[] = [];
  let last = 0;
  for (const m of text.matchAll(FENCED_CODE_RE)) {
    if (m.index === undefined) continue;
    const full = m[0];
    const hasLeadingNl = full.startsWith('\n');
    const codeStart = hasLeadingNl ? m.index + 1 : m.index;
    if (codeStart > last) {
      const before = text.slice(last, codeStart).replace(/\n$/u, '');
      if (before) out.push({ kind: 'text', text: before });
    }
    out.push({
      kind: 'code',
      language: (m[1] ?? '').trim().toLowerCase(),
      code: m[2] ?? '',
    });
    last = m.index + full.length;
    if (text[last] === '\r') last += 1;
    if (text[last] === '\n') last += 1;
  }
  if (last === 0) return [{ kind: 'text', text }];
  if (last < text.length) {
    const tail = text.slice(last);
    if (tail) out.push({ kind: 'text', text: tail });
  }
  return out;
}
