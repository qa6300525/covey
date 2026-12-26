/**
 * W52 FEAT-054: T 号识别、编码与路由解析纯函数模块（零 React / DOM 依赖，可供 Node 单测直接导入）。
 *
 * 严格排除：
 * - ISO 时间戳（如 2026-12-27T01:32:27）
 * - T0 / 前导零（T01）
 * - 标识符片段（T12_foo / fooT12 / T12a / T1234567）
 * - 路径片段（/T12 / foo-T12）
 */
import type { TopicByNumberFound } from '@shared/api.interface';

export const MAX_TOPIC_NUMBER = 999999;

export const TOPIC_NUM_RE = /(?<![A-Za-z0-9_/-])T([1-9]\d{0,5})(?![A-Za-z0-9_])/gu;
export const HAS_TOPIC_NUM_RE = /(?<![A-Za-z0-9_/-])T([1-9]\d{0,5})(?![A-Za-z0-9_])/u;
export const INLINE_CODE_TOPIC_RE = /^\s*T([1-9]\d{0,5})\s*$/u;
export const TOPIC_NUM_PARAM_RE = /^T?([1-9]\d{0,5})$/iu;

export const COVEY_TOPIC_SCHEME = 'covey-topic:';
export const COVEY_TOPIC_NUM_SCHEME = 'covey-topic-num:';
export const COVEY_TOPIC_CODE_SCHEME = 'covey-topic-code:';

export type TopicTextPart =
  | { kind: 'text'; value: string }
  | { kind: 'topic'; number: number; label: string };

/** 将纯文本切分为普通文本与可点击 T 号片段。无命中时直接返回单元素文本数组。 */
export function splitTopicText(text: string): TopicTextPart[] {
  if (!text) return [];
  if (!HAS_TOPIC_NUM_RE.test(text)) return [{ kind: 'text', value: text }];
  const out: TopicTextPart[] = [];
  let last = 0;
  for (const m of text.matchAll(TOPIC_NUM_RE)) {
    if (m.index === undefined) continue;
    const num = Number(m[1]);
    if (!Number.isInteger(num) || num < 1 || num > MAX_TOPIC_NUMBER) continue;
    if (m.index > last) {
      out.push({ kind: 'text', value: text.slice(last, m.index) });
    }
    out.push({ kind: 'topic', number: num, label: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) {
    out.push({ kind: 'text', value: text.slice(last) });
  }
  return out;
}

/** 仅当行内代码是纯 `T123` 时返回话题号，否则返回 null（绝不误触代码片段或文件路径）。 */
export function matchInlineCodeTopic(raw: string): number | null {
  if (!raw) return null;
  const m = INLINE_CODE_TOPIC_RE.exec(raw);
  if (!m) return null;
  const num = Number(m[1]);
  return Number.isInteger(num) && num >= 1 && num <= MAX_TOPIC_NUMBER ? num : null;
}

/** 构造 T 号胶囊目标路由：已知 key 直跳 /topics/:key，否则走 /t/:number 动态反查。 */
export function topicChipHref(number: number, knownKey?: string | null): string {
  const cleanKey = typeof knownKey === 'string' ? knownKey.trim() : '';
  if (cleanKey) return `/topics/${encodeURIComponent(cleanKey)}`;
  const n = Math.trunc(number);
  return n >= 1 && n <= MAX_TOPIC_NUMBER ? `/t/${n}` : '/board';
}

/** 解析路由参数 `/t/:number`（同时兼容 `/t/123` 与 `/t/T123`）。非法值返回 null。 */
export function parseTopicNumberParam(raw: string | undefined | null): number | null {
  const s = String(raw ?? '').trim();
  const m = TOPIC_NUM_PARAM_RE.exec(s);
  if (!m) return null;
  const num = Number(m[1]);
  return Number.isInteger(num) && num >= 1 && num <= MAX_TOPIC_NUMBER ? num : null;
}

/** 将服务端 `/api/topics/by-number/:number` 命中结果映射为站内目标路由。 */
export function resolvedTopicPath(res: Pick<TopicByNumberFound, 'key' | 'kind' | 'project_key'>): string {
  if (res.kind === 'butler') return '/butler';
  if (res.kind === 'lead' && res.project_key) {
    return `/projects/${encodeURIComponent(res.project_key)}`;
  }
  return `/topics/${encodeURIComponent(res.key)}`;
}

/** 放行三种站内 T 号自定义协议（供 react-markdown urlTransform 使用）。 */
export function isCoveyTopicScheme(url: string): boolean {
  return (
    url.startsWith(COVEY_TOPIC_SCHEME) ||
    url.startsWith(COVEY_TOPIC_NUM_SCHEME) ||
    url.startsWith(COVEY_TOPIC_CODE_SCHEME)
  );
}

/** 解码 `covey-topic-num:<n>` 或 `covey-topic-code:<n>` 中的话题号。 */
export function decodeCoveyTopicNumHref(href: string): { number: number; code: boolean } | null {
  if (href.startsWith(COVEY_TOPIC_CODE_SCHEME)) {
    const num = parseTopicNumberParam(decodeURIComponent(href.slice(COVEY_TOPIC_CODE_SCHEME.length)));
    return num ? { number: num, code: true } : null;
  }
  if (href.startsWith(COVEY_TOPIC_NUM_SCHEME)) {
    const num = parseTopicNumberParam(decodeURIComponent(href.slice(COVEY_TOPIC_NUM_SCHEME.length)));
    return num ? { number: num, code: false } : null;
  }
  return null;
}

/** 从显示文本（如 "T12"）提取正整数话题号。 */
export function parseTopicLabelNumber(label: string): number | null {
  const m = /^\s*T([1-9]\d{0,5})\s*$/u.exec(label);
  if (!m) return null;
  const n = Number(m[1]);
  return Number.isInteger(n) && n >= 1 && n <= MAX_TOPIC_NUMBER ? n : null;
}
