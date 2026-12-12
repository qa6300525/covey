interface MdastNode {
  type: string;
  value?: string;
  children?: MdastNode[];
}

export const BR_HTML_RE = /^<br\s*\/?>$/iu;

const BLOCK_CONTAINERS: ReadonlySet<string> = new Set([
  'root',
  'blockquote',
  'listItem',
]);

/**
 * 仅将纯 `<br>` / `<br/>` / `<br />`（不含任何属性）的 HTML 节点转成 mdast `break`。
 * 其他原始 HTML（如 `<b>`、`<script>`、`<br onclick="...">`）原样保留，由 react-markdown 转义为文本。
 */
export function transformHtmlBr(tree: MdastNode): void {
  if (!tree || !Array.isArray(tree.children)) return;
  for (let i = 0; i < tree.children.length; i += 1) {
    const child = tree.children[i];
    if (
      child.type === 'html' &&
      typeof child.value === 'string' &&
      BR_HTML_RE.test(child.value.trim())
    ) {
      tree.children[i] = BLOCK_CONTAINERS.has(tree.type)
        ? { type: 'paragraph', children: [{ type: 'break' }] }
        : { type: 'break' };
      continue;
    }
    transformHtmlBr(child);
  }
}

export function remarkHtmlBr() {
  return (tree: MdastNode): void => {
    transformHtmlBr(tree);
  };
}
