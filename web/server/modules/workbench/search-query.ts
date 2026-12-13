/**
 * 网页搜索词归一化（与 covey/app/butler_search.py 对齐）：
 * - 飞书文档/云盘链接提取 token（自动忽略域名前缀与查询参数）
 * - 本地文件路径保留全路径，并提取末尾两段（dir/file）用于换前缀回退匹配
 * - 普通词转小写去首尾引号空白
 */

const DOC_LINK_RE = /\/(?:wiki|docx|docs|doc|sheets|sheet|base|bitable|file|slides|mindnotes|minutes|drive\/folder)\/([A-Za-z0-9]{8,})/iu;
const STRIP_EDGE_RE = /^[<>"'`“”‘’\s]+|[<>"'`“”‘’\s]+$/gu;

export interface ParsedSearchQuery {
  raw: string;
  kind: 'token' | 'path' | 'keyword';
  /** 主匹配词（小写） */
  needle: string;
  /** 路径换前缀回退词（最后两段，小写；非多段路径时为空串） */
  tail: string;
}

export function parseSearchQuery(raw: string): ParsedSearchQuery | null {
  const cleaned: string = String(raw || '').trim().replace(STRIP_EDGE_RE, '');
  if (!cleaned) return null;
  const link: RegExpExecArray | null = DOC_LINK_RE.exec(cleaned);
  if (link) {
    return { raw: cleaned, kind: 'token', needle: link[1].toLowerCase(), tail: '' };
  }
  if (cleaned.includes('/') && !/\s/u.test(cleaned)) {
    const whole: string = cleaned.replace(/\/+$/u, '');
    const parts: string[] = whole.split('/').filter(Boolean);
    const tail: string = parts.length >= 3 ? parts.slice(-2).join('/').toLowerCase() : '';
    return { raw: cleaned, kind: 'path', needle: whole.toLowerCase(), tail };
  }
  return { raw: cleaned, kind: 'keyword', needle: cleaned.toLowerCase(), tail: '' };
}
