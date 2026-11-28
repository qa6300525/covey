import React, { useMemo, useRef, useState } from 'react';
import { Check, Copy, FileText } from 'lucide-react';
import { defaultUrlTransform } from 'react-markdown';
import { Link } from 'react-router-dom';
import { Markdown } from '@/components/ui/markdown';
import type { SnapshotTopic } from '@shared/api.interface';
import { useTopicByNumber } from '@client/src/hooks/use-workbench';
import { openFilePreview, parseLocalHref, parseLocalTextPath, type FileTarget } from './filePreview';
import { useHighlight } from './highlight';
import { MdTable } from './MdTable';

/** 代码块一键复制 + 语言标签（Codex 风格） */
const MdPre: React.FC<React.HTMLAttributes<HTMLPreElement>> = ({ children, ...rest }) => {
  const preRef = useRef<HTMLPreElement | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  let lang = '';
  if (React.isValidElement(children)) {
    const cls: string = String((children.props as { className?: string })?.className ?? '');
    const m = cls.match(/language-([\w+-]+)/u);
    if (m) lang = m[1];
  }
  const onCopy = (): void => {
    const raw: string = preRef.current?.innerText ?? '';
    if (!raw) return;
    navigator.clipboard?.writeText(raw).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    }).catch(() => {});
  };
  return (
    <div className="md-pre-wrap">
      <div className="md-pre-bar">
        {lang ? <span className="md-pre-lang">{lang}</span> : <span />}
        <button type="button" className={`md-pre-copy${copied ? ' ok' : ''}`} onClick={onCopy} aria-label="复制代码">
          {copied ? <Check /> : <Copy />}
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
      <pre ref={preRef} {...rest}>{children}</pre>
    </div>
  );
};

/** 带语言标注的代码块按语言着色；认不出的语言照原样显示 */
const HlCode: React.FC<{ className: string; code: string }> = ({ className, code }) => {
  const lang: string = className.match(/language-([\w+-]+)/u)?.[1].toLowerCase() ?? '';
  const html: string | null = useHighlight(code, lang);
  if (html === null) return <code className={className}>{code}</code>;
  return <code className={`${className} hljs`} dangerouslySetInnerHTML={{ __html: html }} />;
};

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}
const SKIP: readonly string[] = ['code', 'inlineCode', 'link', 'linkReference', 'definition', 'html'];
const T_NUMBER = /\bT(\d{1,6})\b/gu;
const LOCAL_PATH = /(?:\/Users\/|\/tmp\/|\/private\/tmp\/)[^\s"'`<>()[\]{}，。；：、！？]+/gu;
const SCHEME = 'covey-topic:';

/** 把正文里的 T12 和裸本地路径（/Users/...）变成可点击链接（代码块不转） */
function linkify(node: MdNode, byNumber: Map<number, SnapshotTopic>): void {
  if (!node.children || SKIP.includes(node.type)) return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type !== 'text' || !child.value) {
      linkify(child, byNumber);
      out.push(child);
      continue;
    }
    const text: string = child.value;
    const hits: { index: number; len: number; url: string; label: string }[] = [];
    for (const m of text.matchAll(T_NUMBER)) {
      const t: SnapshotTopic | undefined = byNumber.get(Number(m[1]));
      if (!t || m.index === undefined) continue;
      hits.push({ index: m.index, len: m[0].length, url: `${SCHEME}${encodeURIComponent(t.key)}`, label: m[0] });
    }
    for (const m of text.matchAll(LOCAL_PATH)) {
      if (m.index === undefined) continue;
      const raw: string = m[0].replace(/[.,;:!?)]+$/u, '');
      if (raw.split('/').length < 4) continue;
      hits.push({ index: m.index, len: raw.length, url: raw, label: raw });
    }
    if (!hits.length) {
      out.push(child);
      continue;
    }
    hits.sort((a, b) => a.index - b.index || b.len - a.len);
    let last = 0;
    for (const h of hits) {
      if (h.index < last) continue;
      if (h.index > last) out.push({ type: 'text', value: text.slice(last, h.index) });
      out.push({ type: 'link', url: h.url, children: [{ type: 'text', value: h.label }] });
      last = h.index + h.len;
    }
    if (last < text.length) out.push({ type: 'text', value: text.slice(last) });
  }
  node.children = out;
}

/** 你说的话（T616）：单个换行保留成换行（Markdown 本来把它并进一段），代码里的不动 */
function softBreaks(node: MdNode): void {
  if (!node.children || node.type === 'code' || node.type === 'inlineCode') return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type === 'text' && child.value?.includes('\n')) {
      child.value.split(/\r?\n/u).forEach((part: string, i: number) => {
        if (i) out.push({ type: 'break' });
        if (part) out.push({ type: 'text', value: part });
      });
      continue;
    }
    softBreaks(child);
    out.push(child);
  }
  node.children = out;
}

/** said：你说的话（气泡、时间线里你说的那行、输入框的预览），换行照写的保留，字号和留白收紧 */
const MdInner: React.FC<{ body: string; dim?: boolean; said?: boolean }> = ({ body, dim, said }) => {
  const byNumber = useTopicByNumber();
  const plugin = useMemo(
    () => () => (tree: MdNode) => {
      linkify(tree, byNumber);
      if (said) softBreaks(tree);
    },
    [byNumber, said],
  );
  return (
    <div className={said ? 'mdans mdsaid' : 'mdans'} style={dim ? { opacity: 0.75 } : undefined}>
      <Markdown
        className="break-words"
        remarkPlugins={[plugin]}
        urlTransform={(url: string) => {
          if (
            url.startsWith(SCHEME) ||
            /^file:\/\//iu.test(url) ||
            url.startsWith('/Users/') ||
            url.startsWith('/tmp/') ||
            url.startsWith('/private/tmp/') ||
            url.startsWith('~/')
          ) {
            return url;
          }
          return defaultUrlTransform(url);
        }}
        components={{
          // 宽表格：横向滚动框、右缘渐隐、放大弹层。直接给组件本身：包一层箭头函数的话每次重绘都是新组件，
          // 表格会被卸载重建，打开的放大弹层也跟着没了
          table: MdTable,
          pre: MdPre,
          code: ({ className, children, ...rest }: React.HTMLAttributes<HTMLElement>) => {
            const raw: string = typeof children === 'string' ? children : Array.isArray(children) && children.every((c) => typeof c === 'string') ? children.join('') : '';
            const isBlock: boolean = !!className && /language-/u.test(className);
            if (isBlock && raw) return <HlCode className={className as string} code={raw} />;
            const target: FileTarget | null = !isBlock && raw ? parseLocalTextPath(raw) : null;
            if (target) {
              return (
                <button
                  type="button"
                  className="md-code-file"
                  title={`点击预览：${target.path}`}
                  onClick={() => openFilePreview(target)}
                >
                  <FileText />
                  <span>{raw}</span>
                </button>
              );
            }
            return <code className={className} {...rest}>{children}</code>;
          },
          a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
            if (href?.startsWith(SCHEME)) {
              const key: string = decodeURIComponent(href.slice(SCHEME.length));
              // 真实的路由地址：能新标签打开、能复制链接；普通点击由路由接管
              return <Link to={`/topics/${encodeURIComponent(key)}`}>{children}</Link>;
            }
            const local: FileTarget | null = parseLocalHref(href);
            if (local) {
              const label: string = typeof children === 'string' ? children : '';
              return (
                <button
                  type="button"
                  className="md-file-link"
                  title={`点击预览：${local.path}${local.lineStart ? ` (L${local.lineStart})` : ''}`}
                  onClick={() => openFilePreview({ ...local, label: label || undefined })}
                >
                  <FileText />
                  <span>{children}</span>
                </button>
              );
            }
            return (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            );
          },
        }}
      >
        {body}
      </Markdown>
    </div>
  );
};
export const Md = React.memo(MdInner);
