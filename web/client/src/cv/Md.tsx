import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, FileText } from 'lucide-react';
import { defaultUrlTransform, type Components } from 'react-markdown';
import { Markdown } from '@/components/ui/markdown';
import { useTopicKeyByNumber } from '@client/src/hooks/use-workbench';
import { openFilePreview, parseLocalHref, parseLocalTextPath, type FileTarget } from './filePreview';
import { useHighlight } from './highlight';
import { MdTable } from './MdTable';
import { TopicChip } from './TopicChip';
import {
  COVEY_TOPIC_CODE_SCHEME,
  COVEY_TOPIC_NUM_SCHEME,
  COVEY_TOPIC_SCHEME,
  decodeCoveyTopicNumHref,
  isCoveyTopicScheme,
  matchInlineCodeTopic,
  parseTopicLabelNumber,
  TOPIC_NUM_RE,
} from './topicRef';

/** 流式尾块节流间隔（ms）：仅对尚未闭合的最后一块节流，已闭合的历史块零重绘 */
export const STREAM_THROTTLE_MS = 120;

const MdStreamingCtx = createContext<boolean>(false);

const REF_DEF_RE = /^\s{0,3}\[[^\]\n]+\]:\s+\S/mu;
const FENCE_OPEN_RE = /^\s{0,3}(`{3,}|~{3,})/u;
const FENCE_CLOSE_RE = /^\s{0,3}(`{3,}|~{3,})\s*$/u;
const BLANK_RE = /^\s*$/u;
const INDENT_CONT_RE = /^(?: {2,}|\t)/u;
const DETAILS_OPEN_RE = /<details\b/giu;
const DETAILS_CLOSE_RE = /<\/details>/giu;

/**
 * 将流式 Markdown 切分为「已闭合稳定块（stable）」与「仍在增长的尾块（tail）」：
 * - 引用链接定义（[ref]: url）出现时保守退化不拆块，避免破坏跨段引用；
 * - 围栏代码块（``` / ~~~）与 <details> 块内绝不在空行切分；
 * - 下一非空行带缩进续行（多段列表项）时不切断；
 * - 表格块内部无空行，天然整块进入 stable，配合 Markdown 内置 remarkHtmlBr 严保 T292 表格断行。
 */
export function splitStableMarkdownBlocks(body: string): { stable: string[]; tail: string } {
  if (!body || REF_DEF_RE.test(body)) {
    return { stable: [], tail: body };
  }
  const lines: string[] = body.split(/\r?\n/u);
  const stable: string[] = [];
  let cur: string[] = [];
  let hasNonBlank = false;
  let fenceChar = '';
  let fenceLen = 0;
  let detailsDepth = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];

    if (fenceChar) {
      cur.push(line);
      const closeMatch = FENCE_CLOSE_RE.exec(line);
      if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }

    const openMatch = FENCE_OPEN_RE.exec(line);
    if (openMatch) {
      fenceChar = openMatch[1][0];
      fenceLen = openMatch[1].length;
      cur.push(line);
      hasNonBlank = true;
      continue;
    }

    const opens: number = line.match(DETAILS_OPEN_RE)?.length ?? 0;
    const closes: number = line.match(DETAILS_CLOSE_RE)?.length ?? 0;
    if (opens || closes) {
      detailsDepth = Math.max(0, detailsDepth + opens - closes);
    }

    if (detailsDepth === 0 && BLANK_RE.test(line)) {
      if (hasNonBlank) {
        let nextIdx: number = i + 1;
        while (nextIdx < lines.length && BLANK_RE.test(lines[nextIdx])) nextIdx += 1;
        if (nextIdx < lines.length && !INDENT_CONT_RE.test(lines[nextIdx])) {
          const block: string = cur.join('\n').trim();
          if (block) stable.push(block);
          cur = [];
          hasNonBlank = false;
          i = nextIdx - 1;
          continue;
        }
      }
      cur.push(line);
      continue;
    }

    if (!BLANK_RE.test(line)) hasNonBlank = true;
    cur.push(line);
  }

  let tail: string = cur.join('\n');
  if (!tail.trim() && stable.length > 0) {
    tail = stable.pop() ?? '';
  }
  return { stable, tail };
}

function useThrottledStreamText(text: string, active: boolean, ms: number = STREAM_THROTTLE_MS): string {
  const [shown, setShown] = useState<string>(text);
  const lastAtRef = useRef<number>(0);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    if (!active) {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      setShown(text);
      return undefined;
    }
    const now: number = Date.now();
    const elapsed: number = now - lastAtRef.current;
    if (lastAtRef.current === 0 || elapsed >= ms) {
      lastAtRef.current = now;
      setShown(text);
      return undefined;
    }
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      lastAtRef.current = Date.now();
      setShown(text);
    }, Math.max(16, ms - elapsed));
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [text, active, ms]);

  return active ? shown : text;
}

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

/** 带语言标注的代码块按语言着色；流式尾块暂缓高亮，闭合后自动一次着色 */
const HlCode: React.FC<{ className: string; code: string }> = ({ className, code }) => {
  const streamingTail: boolean = useContext(MdStreamingCtx);
  const lang: string = className.match(/language-([\w+-]+)/u)?.[1].toLowerCase() ?? '';
  const html: string | null = useHighlight(streamingTail ? '' : code, streamingTail ? '' : lang);
  if (streamingTail || html === null) return <code className={className}>{code}</code>;
  return <code className={`${className} hljs`} dangerouslySetInnerHTML={{ __html: html }} />;
};

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}
const SKIP: readonly string[] = ['code', 'inlineCode', 'link', 'linkReference', 'definition', 'html'];
const LOCAL_PATH = /(?:\/Users\/|\/home\/|\/tmp\/|\/private\/tmp\/)[^\s"'`<>()[\]{}，。；：、！？]+/gu;

/** 把正文里的 T12（含未进当前快照的历史老 T 号与纯 `T12` 行内代码）和裸本地路径（/Users/...）变成可点击胶囊/链接（代码块不转） */
function linkify(node: MdNode, byNumber: ReadonlyMap<number, string>): void {
  if (!node.children || SKIP.includes(node.type)) return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type === 'inlineCode' && child.value) {
      const codeNum: number | null = matchInlineCodeTopic(child.value);
      if (codeNum !== null) {
        out.push({
          type: 'link',
          url: `${COVEY_TOPIC_CODE_SCHEME}${codeNum}`,
          children: [{ type: 'text', value: `T${codeNum}` }],
        });
        continue;
      }
      out.push(child);
      continue;
    }
    if (child.type !== 'text' || !child.value) {
      linkify(child, byNumber);
      out.push(child);
      continue;
    }
    const text: string = child.value;
    const hits: { index: number; len: number; url: string; label: string }[] = [];
    for (const m of text.matchAll(TOPIC_NUM_RE)) {
      if (m.index === undefined) continue;
      const num: number = Number(m[1]);
      const key: string | undefined = byNumber.get(num);
      const url: string = key
        ? `${COVEY_TOPIC_SCHEME}${encodeURIComponent(key)}`
        : `${COVEY_TOPIC_NUM_SCHEME}${num}`;
      hits.push({ index: m.index, len: m[0].length, url, label: m[0] });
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

/** 放行自己的话题链接和本地路径，别的照默认规则 */
const urlTransform = (url: string): string => {
  if (
    isCoveyTopicScheme(url) ||
    /^file:\/\//iu.test(url) ||
    url.startsWith('/Users/') ||
    url.startsWith('/home/') ||
    url.startsWith('/tmp/') ||
    url.startsWith('/private/tmp/') ||
    url.startsWith('~/')
  ) {
    return url;
  }
  return defaultUrlTransform(url);
};

/** 行内代码和代码块：代码块按语言着色；像本机路径的行内代码点开预览 */
const MdCode: React.FC<React.HTMLAttributes<HTMLElement> & { node?: unknown }> = ({ className, children, node: _node, ...rest }) => {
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
};

/** 链接：话题（T12 / 老 T 号 / 纯 `T12`）渲染可点击 TopicChip，本地路径点开预览，其余新标签打开 */
const MdLink: React.FC<{ href?: string; children?: React.ReactNode }> = ({ href, children }) => {
  const childText: string =
    typeof children === 'string'
      ? children
      : Array.isArray(children) && children.every((c) => typeof c === 'string')
        ? children.join('')
        : '';
  if (href?.startsWith(COVEY_TOPIC_SCHEME)) {
    const key: string = decodeURIComponent(href.slice(COVEY_TOPIC_SCHEME.length));
    const num: number = parseTopicLabelNumber(childText) ?? 0;
    return <TopicChip number={num} topicKey={key} label={childText || undefined} />;
  }
  if (href) {
    const byNum = decodeCoveyTopicNumHref(href);
    if (byNum) {
      return <TopicChip number={byNum.number} label={childText || `T${byNum.number}`} code={byNum.code} />;
    }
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
};

// 组件都写在外面、只有一份：写在渲染函数里的话每次重画都是新组件，表格、代码块会被卸载重建
// （打开的放大弹层没了、高亮重算、正在选的字被清掉）
const COMPONENTS: Components = { table: MdTable, pre: MdPre, code: MdCode, a: MdLink };

/** 单块 Markdown 渲染器（通过 React.memo 让流式渲染中的已闭合块零重解析） */
const MdBlockInner: React.FC<{
  body: string;
  byNumber: ReadonlyMap<number, string>;
  said?: boolean;
}> = ({ body, byNumber, said }) => {
  const plugins = useMemo(
    () => [
      () => (tree: MdNode) => {
        linkify(tree, byNumber);
        if (said) softBreaks(tree);
      },
    ],
    [byNumber, said],
  );
  return (
    <Markdown className="break-words" remarkPlugins={plugins} urlTransform={urlTransform} components={COMPONENTS}>
      {body}
    </Markdown>
  );
};
const MdBlock = React.memo(MdBlockInner);

/** said：你说的话（气泡、时间线里你说的那行、输入框的预览），换行照写的保留，字号和留白收紧。
 * streaming：流式输出时按闭合块拆分（MdBlock memo），仅对未闭合尾块节流解析；统一包裹树避免 0→1 块或结束态重挂。 */
const MdInner: React.FC<{ body: string; dim?: boolean; said?: boolean; streaming?: boolean; onStreamFlush?: () => void }> = ({
  body,
  dim,
  said,
  streaming = false,
  onStreamFlush,
}) => {
  // 只在话题的编号表变了时才变（不跟整份快照）：正文和它都没变，这一块就不重新解析
  const byNumber = useTopicKeyByNumber();
  const split = useMemo(
    () => (streaming && !said ? splitStableMarkdownBlocks(body) : null),
    [body, streaming, said],
  );
  const throttledTail: string = useThrottledStreamText(split ? split.tail : body, Boolean(split), STREAM_THROTTLE_MS);
  const onStreamFlushRef = useRef(onStreamFlush);
  onStreamFlushRef.current = onStreamFlush;
  useEffect(() => {
    if (streaming && !said) onStreamFlushRef.current?.();
  }, [streaming, said, throttledTail, split?.stable.length]);

  const stableBlocks: string[] = split ? split.stable : [];
  const tailBody: string = split ? throttledTail : body;
  return (
    <div className={said ? 'mdans mdsaid' : 'mdans'} style={dim ? { opacity: 0.75 } : undefined}>
      {stableBlocks.map((block: string, idx: number) => (
        <MdBlock key={`s-${idx}`} body={block} byNumber={byNumber} said={said} />
      ))}
      {tailBody ? (
        <MdStreamingCtx.Provider key="tail" value={Boolean(streaming && !said)}>
          <MdBlock body={tailBody} byNumber={byNumber} said={said} />
        </MdStreamingCtx.Provider>
      ) : null}
    </div>
  );
};
export const Md = React.memo(MdInner);
