/**
 * 富文本编辑器 Markdown 粘贴清洗、插入与「改为纯文本」撤销分组隔离核心：
 * - 粘贴前按当前 ProseMirror Schema 清洗 @tiptap/markdown 产出的 JSON 节点，
 *   规范化重复或互斥 mark、补齐空容器、包裹顶层裸行内节点，避免 TipTap 3 insertContentAt 的 node.check() 抛错；
 * - 粘贴前通过 closeHistory 切断与 500ms 内刚键入内容的撤销分组，确认文档实际变化后才消费粘贴；
 * - 点击「改为纯文本」时 undo 只撤回本次粘贴、不连带删掉粘贴前刚打的字，且回填纯文本前再次切断分组保证后续撤销同样隔离。
 */
import type { JSONContent } from '@tiptap/core';
import { closeHistory } from '@tiptap/pm/history';
import { Fragment, Mark, type Node as PmNode, type NodeType, type Schema } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';

export interface PasteEditorLike {
  readonly isEmpty: boolean;
  readonly isDestroyed?: boolean;
  readonly isMounted?: boolean;
  readonly state: { readonly doc: PmNode; readonly tr: Transaction; readonly schema?: Schema };
  readonly view: { dispatch: (tr: Transaction) => void };
  readonly commands: {
    setContent: (content: JSONContent) => unknown;
    insertContent: (content: JSONContent | JSONContent[]) => unknown;
    focus: (position?: 'end') => unknown;
    undo: () => unknown;
  };
}

export interface MarkdownPasteSnapshot {
  wasEmptyBefore: boolean;
  pastedDoc: PmNode;
  plain: string;
}

/** 按 ProseMirror Schema 规范化节点上的 mark 集合：去重、按 Schema 顺序排序并过滤当前父节点不支持或互斥的 mark */
function normalizeMarks(
  rawMarks: JSONContent['marks'],
  schema: Schema,
  parentType: NodeType,
): readonly Mark[] {
  if (!Array.isArray(rawMarks) || !rawMarks.length) return Mark.none;
  let set: readonly Mark[] = Mark.none;
  for (const item of rawMarks) {
    if (!item || typeof item.type !== 'string' || !schema.marks[item.type]) continue;
    try {
      const mark: Mark = schema.markFromJSON(item);
      if (!parentType.allowsMarkType(mark.type)) continue;
      set = mark.addToSet(set);
    } catch {
      // 丢弃属性不合法的异常 mark，保留文本本身
    }
  }
  return set;
}

interface SanitizeState {
  dropped: boolean;
}

/** 提取子树中的合法行内节点，防止异常嵌套块节点落进段落或标题内部 */
function collectInlines(node: PmNode, parentType: NodeType, out: PmNode[], state: SanitizeState): void {
  if (node.isInline) {
    if (!parentType.contentMatch.matchType(node.type)) {
      if (node.textContent || node.isLeaf) state.dropped = true;
      return;
    }
    let marks: readonly Mark[] = Mark.none;
    for (const m of node.marks) {
      if (parentType.allowsMarkType(m.type)) marks = m.addToSet(marks);
    }
    out.push(node.mark(marks));
    return;
  }
  node.forEach((child: PmNode) => collectInlines(child, parentType, out, state));
}

/** 构造已通过 ProseMirror node.check() 校验的节点；attrs 异常时退回默认属性 */
function createCheckedNode(
  nodeType: NodeType,
  attrs: Record<string, unknown> | null | undefined,
  content: Fragment | null,
  marks: readonly Mark[],
): PmNode | null {
  const attempts: Array<Record<string, unknown> | null> = attrs ? [attrs, null] : [null];
  for (const candAttrs of attempts) {
    try {
      const created: PmNode | null = nodeType.createAndFill(candAttrs, content, marks);
      if (!created) continue;
      created.check();
      return created;
    } catch {
      // 尝试回退默认属性
    }
  }
  return null;
}

/** 将子节点列表按目标容器的 ContentMatch 规则对齐：包裹裸行内节点、补齐必需前导/尾部块（如空引用与空列表项） */
function fitChildrenToContainer(nodeType: NodeType, children: PmNode[], schema: Schema, state: SanitizeState): PmNode[] {
  if (nodeType.isTextblock) {
    if (nodeType.spec.code) {
      const text: string = children.map((c: PmNode) => c.textContent).join('');
      return text ? [schema.text(text)] : [];
    }
    const inlines: PmNode[] = [];
    for (const child of children) collectInlines(child, nodeType, inlines, state);
    return inlines;
  }

  const paraType: NodeType | undefined = schema.nodes.paragraph;
  const normalized: PmNode[] = [];
  let inlineRun: PmNode[] = [];
  const flushInlineRun = (): void => {
    if (!inlineRun.length) return;
    if (paraType) {
      const inlines: PmNode[] = [];
      for (const n of inlineRun) collectInlines(n, paraType, inlines, state);
      const wrapped: PmNode | null = createCheckedNode(paraType, null, Fragment.from(inlines), Mark.none);
      if (wrapped) normalized.push(wrapped);
      else if (inlines.some((n: PmNode) => Boolean(n.textContent) || n.isLeaf)) state.dropped = true;
    } else if (inlineRun.some((n: PmNode) => Boolean(n.textContent) || n.isLeaf)) {
      state.dropped = true;
    }
    inlineRun = [];
  };
  for (const child of children) {
    if (child.isInline) {
      inlineRun.push(child);
    } else {
      flushInlineRun();
      normalized.push(child);
    }
  }
  flushInlineRun();

  let match = nodeType.contentMatch;
  const accepted: PmNode[] = [];
  const tryPush = (candidate: PmNode): boolean => {
    const next = match.matchType(candidate.type);
    if (next) {
      match = next;
      accepted.push(candidate);
      return true;
    }
    const fill: Fragment | null = match.fillBefore(Fragment.from(candidate));
    if (fill) {
      const afterFill = match.matchFragment(fill);
      const afterCand = afterFill?.matchType(candidate.type);
      if (afterCand) {
        fill.forEach((n: PmNode) => accepted.push(n));
        accepted.push(candidate);
        match = afterCand;
        return true;
      }
    }
    return false;
  };

  for (const child of normalized) {
    if (tryPush(child)) continue;
    const fallbackType: NodeType | null = match.defaultType;
    if (fallbackType && !fallbackType.isLeaf && fallbackType !== child.type) {
      const wrapped: PmNode | null = createCheckedNode(fallbackType, null, Fragment.from(child), Mark.none);
      if (wrapped && tryPush(wrapped)) continue;
    }
    const text: string = child.textContent;
    if (text && paraType) {
      const para: PmNode | null = createCheckedNode(paraType, null, Fragment.from(schema.text(text)), Mark.none);
      if (para && tryPush(para)) continue;
    }
    if (text || child.isLeaf) {
      state.dropped = true;
    }
  }

  if (!match.validEnd) {
    const tail: Fragment | null = match.fillBefore(Fragment.empty, true);
    if (tail) tail.forEach((n: PmNode) => accepted.push(n));
  }
  return accepted;
}

/** 递归将 JSONContent 子树清洗成符合指定 Schema 的 ProseMirror 节点列表 */
function sanitizeChildren(
  rawChildren: JSONContent['content'],
  schema: Schema,
  parentType: NodeType,
  state: SanitizeState,
): PmNode[] {
  if (!Array.isArray(rawChildren) || !rawChildren.length) return [];
  const markParent: NodeType = parentType.inlineContent ? parentType : (schema.nodes.paragraph ?? parentType);
  const out: PmNode[] = [];

  for (const child of rawChildren) {
    if (!child || typeof child !== 'object') continue;
    if (child.type === 'text') {
      if (typeof child.text !== 'string' || !child.text) continue;
      const marks: readonly Mark[] = normalizeMarks(child.marks, schema, markParent);
      out.push(schema.text(child.text, marks));
      continue;
    }
    const nodeType: NodeType | undefined = typeof child.type === 'string' ? schema.nodes[child.type] : undefined;
    if (!nodeType) {
      if (Array.isArray(child.content) && child.content.length) {
        out.push(...sanitizeChildren(child.content, schema, parentType, state));
      }
      continue;
    }
    const effectiveMarkParent: NodeType = nodeType.isInline ? markParent : parentType;
    const marks: readonly Mark[] = normalizeMarks(child.marks, schema, effectiveMarkParent);
    if (nodeType.isLeaf) {
      const leaf: PmNode | null = createCheckedNode(nodeType, child.attrs, null, marks);
      if (leaf) out.push(leaf);
      else state.dropped = true;
      continue;
    }
    const innerRaw: PmNode[] = sanitizeChildren(child.content, schema, nodeType, state);
    const fitted: PmNode[] = fitChildrenToContainer(nodeType, innerRaw, schema, state);
    const container: PmNode | null = createCheckedNode(nodeType, child.attrs, Fragment.from(fitted), marks);
    if (container) {
      out.push(container);
    } else {
      state.dropped = true;
    }
  }
  return out;
}

/** 按当前 Schema 清洗 @tiptap/markdown 解析出的整篇 JSON 文档，同时返回是否因节点校验失败发生静默丢节点 */
export function sanitizeTiptapDocWithReport(doc: JSONContent, schema: Schema): { doc: JSONContent; dropped: boolean } {
  const rawChildren: JSONContent['content'] = Array.isArray(doc.content) ? doc.content : [];
  if (!rawChildren.length) return { doc: { type: 'doc', content: [] }, dropped: false };
  const state: SanitizeState = { dropped: false };
  const topType: NodeType = schema.topNodeType;
  const sanitized: PmNode[] = sanitizeChildren(rawChildren, schema, topType, state);
  if (!sanitized.length) return { doc: { type: 'doc', content: [] }, dropped: state.dropped };
  const fitted: PmNode[] = fitChildrenToContainer(topType, sanitized, schema, state);
  if (!fitted.length) return { doc: { type: 'doc', content: [] }, dropped: state.dropped };
  const checkedDoc: PmNode | null = createCheckedNode(topType, null, Fragment.from(fitted), Mark.none);
  if (!checkedDoc) return { doc: { type: 'doc', content: [] }, dropped: true };
  return { doc: checkedDoc.toJSON() as JSONContent, dropped: state.dropped };
}

/** 按当前 Schema 清洗 @tiptap/markdown 解析出的整篇 JSON 文档，保证每个块都能通过 node.check() */
export function sanitizeTiptapDoc(doc: JSONContent, schema: Schema): JSONContent {
  return sanitizeTiptapDocWithReport(doc, schema).doc;
}

/** 按 Markdown 解析结果粘贴进编辑器；先按 Schema 清洗并切断历史分组，若有节点被丢弃或文档未变则返回 null 整体回退纯文本粘贴 */
export function applyMarkdownPaste(
  ed: PasteEditorLike,
  parsed: JSONContent,
  plain: string,
): MarkdownPasteSnapshot | null {
  if (ed.isDestroyed || ed.isMounted === false) return null;
  const schema: Schema | undefined = ed.state.schema ?? ed.state.doc.type.schema;
  const sanitized = schema ? sanitizeTiptapDocWithReport(parsed, schema) : { doc: parsed, dropped: false };
  if (sanitized.dropped) return null;
  const cleanDoc: JSONContent = sanitized.doc;
  const blocks: JSONContent[] = Array.isArray(cleanDoc.content) ? cleanDoc.content : [];
  if (!blocks.length) return null;

  const beforeDoc: PmNode = ed.state.doc;
  const wasEmptyBefore: boolean = ed.isEmpty;
  try {
    if (wasEmptyBefore) {
      ed.view.dispatch(closeHistory(ed.state.tr));
      const ok: unknown = ed.commands.setContent(cleanDoc);
      if (ok === false || ed.state.doc === beforeDoc) return null;
      ed.commands.focus('end');
    } else {
      ed.view.dispatch(closeHistory(ed.state.tr));
      const payload: JSONContent | JSONContent[] =
        blocks.length === 1 && blocks[0]?.type === 'paragraph' && Array.isArray(blocks[0].content) && blocks[0].content.length > 0
          ? blocks[0].content
          : blocks;
      const ok: unknown = ed.commands.insertContent(payload);
      if (ok === false || ed.state.doc === beforeDoc) return null;
    }
  } catch {
    // 写入异常时返回 null，由调用方放行原生纯文本粘贴，绝不静默吞掉用户粘贴
    return null;
  }
  return { wasEmptyBefore, pastedDoc: ed.state.doc, plain };
}

/** 将刚刚按 Markdown 粘贴的那一步还原为纯文本；若用户已继续编辑则不动文档并返回 'edited' */
export function revertMarkdownPasteToPlain(
  ed: PasteEditorLike,
  snap: MarkdownPasteSnapshot,
): 'reverted' | 'edited' {
  if (ed.isDestroyed || ed.isMounted === false) return 'edited';
  if (ed.state.doc !== snap.pastedDoc) return 'edited';
  const plainParas: JSONContent[] = snap.plain.replace(/\r\n?/gu, '\n').split('\n').map((line: string) => ({
    type: 'paragraph',
    ...(line ? { content: [{ type: 'text', text: line }] } : {}),
  }));
  if (snap.wasEmptyBefore) {
    ed.view.dispatch(closeHistory(ed.state.tr));
    ed.commands.setContent({ type: 'doc', content: plainParas });
    ed.commands.focus('end');
  } else {
    ed.commands.undo();
    ed.view.dispatch(closeHistory(ed.state.tr));
    if (plainParas.length === 1 && plainParas[0].content) {
      ed.commands.insertContent(plainParas[0].content);
    } else {
      ed.commands.insertContent(plainParas);
    }
  }
  return 'reverted';
}
