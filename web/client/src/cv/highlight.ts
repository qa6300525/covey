import { useEffect, useState } from 'react';
import type { HLJSApi } from 'highlight.js';

// highlight.js 的常用语言包约 40 种，按需加载，不进首屏包
let hljs: HLJSApi | null = null;
let loading: Promise<HLJSApi> | null = null;

function loadHljs(): Promise<HLJSApi> {
  loading ??= import('highlight.js/lib/common').then((m) => (hljs = m.default));
  return loading;
}

function render(api: HLJSApi, code: string, lang: string): string | null {
  return api.getLanguage(lang) ? api.highlight(code, { language: lang, ignoreIllegals: true }).value : null;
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
