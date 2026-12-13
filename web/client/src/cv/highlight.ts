import { useEffect, useState } from 'react';
import type { HLJSApi } from 'highlight.js';

// highlight.js 的常用语言包约 40 种，按需加载，不进首屏包
let hljs: HLJSApi | null = null;
let loading: Promise<HLJSApi> | null = null;

function loadHljs(): Promise<HLJSApi> {
  loading ??= import('highlight.js/lib/common').then((m) => (hljs = m.default));
  return loading;
}

/** 高亮结果按「语言 + 代码」记着：同一段代码重画、切回这个话题时不再算一遍。太长的不记（文件预览的整份文件） */
const CACHE_MAX = 300;
const CACHE_CODE_MAX = 20000;
const cache = new Map<string, string | null>();

function render(api: HLJSApi, code: string, lang: string): string | null {
  const key: string = `${lang}\u0000${code}`;
  if (cache.has(key)) return cache.get(key) ?? null;
  const html: string | null = api.getLanguage(lang) ? api.highlight(code, { language: lang, ignoreIllegals: true }).value : null;
  if (code.length <= CACHE_CODE_MAX) {
    if (cache.size >= CACHE_MAX) {
      const oldest: string | undefined = cache.keys().next().value;
      if (oldest !== undefined) cache.delete(oldest);
    }
    cache.set(key, html);
  }
  return html;
}

/** 返回高亮后的 HTML（已转义）；语言不认识或还没加载完时返回 null，调用方照常显示原文 */
export function useHighlight(code: string, lang: string): string | null {
  const [html, setHtml] = useState<string | null>(() => (hljs && lang ? render(hljs, code, lang) : null));
  useEffect(() => {
    if (!lang) {
      setHtml(null);
      return undefined;
    }
    let live = true;
    void loadHljs().then((api: HLJSApi) => {
      if (live) setHtml(render(api, code, lang));
    });
    return () => {
      live = false;
    };
  }, [code, lang]);
  return html;
}

/** 把高亮 HTML 按行切开，跨行的 span 在行尾闭合、下一行重新打开，保证每行都是完整的 HTML */
export function splitHighlightedLines(html: string): string[] {
  const open: string[] = [];
  return html.split('\n').map((raw: string) => {
    const line: string = open.join('') + raw;
    for (const m of raw.matchAll(/<span[^>]*>|<\/span>/gu)) {
      if (m[0] === '</span>') open.pop();
      else open.push(m[0]);
    }
    return line + '</span>'.repeat(open.length);
  });
}
