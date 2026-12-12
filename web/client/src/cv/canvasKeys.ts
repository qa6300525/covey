/** 记忆画布的键位、粘贴、拖动和不许增删分节的插件，以及在文档里找条目、分节的小工具（canvasBase.ts 讲总的结构）。 */
import { Extension } from '@tiptap/core';
import { Fragment, type Node as PMNode, type Schema } from '@tiptap/pm/model';
import { NodeSelection, Plugin, PluginKey, Selection, TextSelection, type EditorState, type Transaction } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView } from '@tiptap/pm/view';
import * as V from './memoryCanvas';
import { type CanvasBus, SYS, REFRESH, type ItemMeta, type SecAttrs, metaOf, itemFrom, secFrom } from './canvasBase';
import { mountedEditorView } from './editorView';

/* ---------- 读文档 ---------- */
export interface Found {
  pos: number;
  node: PMNode;
  sec: SecAttrs;
  secPos: number;
}

export function eachItem(doc: PMNode, f: (x: Found) => boolean | void): void {
  let stop = false;
  doc.forEach((sec: PMNode, off: number) => {
    if (stop || sec.type.name !== 'memSection') return;
    sec.forEach((it: PMNode, o: number) => {
      if (stop) return;
      if (f({ pos: off + 1 + o, node: it, sec: secFrom(sec), secPos: off }) === true) stop = true;
    });
  });
}

export function findItem(doc: PMNode, id: string): Found | null {
  let hit: Found | null = null;
  eachItem(doc, (x: Found) => {
    if ((x.node.attrs.it as ItemMeta | null)?.id === id) {
      hit = x;
      return true;
    }
    return false;
  });
  return hit;
}

export function findSection(doc: PMNode, sid: string): { pos: number; node: PMNode } | null {
  let hit: { pos: number; node: PMNode } | null = null;
  doc.forEach((sec: PMNode, off: number) => {
    if (!hit && sec.type.name === 'memSection' && secFrom(sec).sid === sid) hit = { pos: off, node: sec };
  });
  return hit;
}

const sidsOf = (doc: PMNode): string => {
  const out: string[] = [];
  doc.forEach((s: PMNode) => out.push(String(s.attrs.sid)));
  return out.join('|');
};

/** 这一节在模型里的样子（放进来的条目跟着它的类别和去处） */
const secModel = (a: SecAttrs): Pick<V.CanvasSection, 'kind' | 'place' | 'said'> => ({ kind: a.kind, place: a.place, said: a.said });

/* ---------- 删、回车、退格、粘贴 ---------- */
/** 选中跨了几条：整条选中的整条删，只选了一截的删那一截；不跨条合并，不删分节。没跨条返回 null（交给 ProseMirror 自己删） */
function deleteItems(state: EditorState, tr: Transaction = state.tr): Transaction | null {
  const { from, to } = state.selection;
  if (from === to) return null;
  const hit: Found[] = [];
  eachItem(state.doc, (x: Found) => {
    const s: number = x.pos + 1;
    const e: number = x.pos + 1 + x.node.content.size;
    if (e >= from && s <= to) hit.push(x);
  });
  if (hit.length < 2 && !(state.selection instanceof NodeSelection)) return null;
  for (const x of [...hit].reverse()) {
    const s: number = x.pos + 1;
    const e: number = s + x.node.content.size;
    if (from <= s && to >= e) tr.delete(x.pos, x.pos + x.node.nodeSize);
    else tr.delete(Math.max(from, s), Math.min(to, e));
  }
  const at: number = tr.mapping.map(from, -1);
  tr.setSelection(Selection.near(tr.doc.resolve(Math.min(at, tr.doc.content.size)), -1));
  return tr.scrollIntoView();
}

const blankMeta = (sec: SecAttrs, near: PMNode | null): ItemMeta => metaOf(V.blankItem(secModel(sec), near?.attrs.it ? { place: (near.attrs.it as ItemMeta).place } : null));

/** 回车：在这一节新起一条（行首回车在上面插一条空的，字留在原来那条）；选中了一截先删掉 */
export function enter(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  let tr: Transaction = state.tr;
  if (!state.selection.empty) tr = deleteItems(state, tr) ?? tr.deleteSelection();
  const $f = tr.selection.$from;
  if ($f.parent.type.name !== 'memItem') return true;
  const sec: SecAttrs = secFrom($f.node(-1));
  const item: PMNode = $f.parent;
  const schema: Schema = state.schema;
  if ($f.parentOffset === 0 && item.content.size > 0) {
    tr.insert($f.before(), schema.nodes.memItem.create({ it: blankMeta(sec, item) }));
  } else {
    const pos: number = $f.pos;
    tr.split(pos, 1, [{ type: schema.nodes.memItem, attrs: { it: blankMeta(sec, item) } }]);
    tr.setSelection(TextSelection.create(tr.doc, pos + 2));
  }
  dispatch?.(tr.scrollIntoView());
  return true;
}

/** 退格：跨条选中一次删掉；空行删掉、回到上一条末尾；行首并进同一节的上一条（一节的第一条行首什么也不做） */
export function backspace(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  const multi: Transaction | null = deleteItems(state);
  if (multi) {
    dispatch?.(multi);
    return true;
  }
  const sel = state.selection;
  if (!sel.empty) return false;
  const $f = sel.$from;
  if ($f.parent.type.name !== 'memItem' || $f.parentOffset !== 0) return false;
  const tr: Transaction = state.tr;
  if ($f.parent.content.size === 0) {
    const before: number = $f.before();
    tr.delete(before, $f.after());
    const back: Selection | null = Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), -1, true);
    const fwd: Selection | null = back ? null : Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), 1, true);
    if (back || fwd) tr.setSelection((back ?? fwd) as Selection);
    dispatch?.(tr.scrollIntoView());
    return true;
  }
  if ($f.index(-1) > 0) {
    dispatch?.(tr.join($f.before()).scrollIntoView());
    return true;
  }
  return true;
}

/** Delete：跨条选中一次删掉；空行删掉、到下一条开头；行尾并进同一节的下一条（一节最后一条行尾什么也不做） */
export function forwardDelete(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  const multi: Transaction | null = deleteItems(state);
  if (multi) {
    dispatch?.(multi);
    return true;
  }
  const sel = state.selection;
  if (!sel.empty) return false;
  const $f = sel.$from;
  if ($f.parent.type.name !== 'memItem' || $f.parentOffset !== $f.parent.content.size) return false;
  const tr: Transaction = state.tr;
  if ($f.parent.content.size === 0) {
    const before: number = $f.before();
    tr.delete(before, $f.after());
    const fwd: Selection | null = Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), 1, true)
      ?? Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), -1, true);
    if (fwd) tr.setSelection(fwd);
    dispatch?.(tr.scrollIntoView());
    return true;
  }
  if ($f.index(-1) < $f.node(-1).childCount - 1) {
    dispatch?.(tr.join($f.after()).scrollIntoView());
    return true;
  }
  return true;
}

/** 粘贴：只认纯文字；多行拆成几条（去掉列表符号），接在光标这一条后面；不在任何一条里时不贴 */
export function paste(state: EditorState, text: string, dispatch?: (tr: Transaction) => void): boolean {
  const lines: string[] = V.splitPaste(text);
  if (!lines.length) return true;
  let tr: Transaction = state.tr;
  if (!state.selection.empty) tr = deleteItems(state, tr) ?? tr.deleteSelection();
  const $f = tr.selection.$from;
  if ($f.parent.type.name !== 'memItem') return true;
  const item: PMNode = $f.parent;
  const sec: SecAttrs = secFrom($f.node(-1));
  const before: string = item.textBetween(0, $f.parentOffset);
  const after: string = item.textBetween($f.parentOffset, item.content.size);
  const { first, rest } = V.pasteInto(before, after, lines);
  const schema: Schema = state.schema;
  const start: number = $f.start();
  tr.replaceWith(start, start + item.content.size, first ? schema.text(first) : Fragment.empty);
  let at: number = start + Array.from(first).length;
  if (rest.length) {
    let pos: number = start + (first ? first.length : 0) + 1;
    for (const line of rest) {
      const node: PMNode = schema.nodes.memItem.create({ it: blankMeta(sec, item) }, line ? schema.text(line) : Fragment.empty);
      tr.insert(pos, node);
      pos += node.nodeSize;
    }
    at = pos - 1 - after.length;
  } else at = start + before.length + lines[0].length;
  tr.setSelection(TextSelection.create(tr.doc, Math.max(0, Math.min(at, tr.doc.content.size))));
  dispatch?.(tr.scrollIntoView());
  return true;
}

/* ---------- 插件 ---------- */
const CANVAS_KEY = new PluginKey('memoryCanvas');

/** 光标所在、改过没存、超字数、空着的那一条，各给一个 class（行尾的计数、左边的标记、操作行靠它） */
function decorations(state: EditorState, bus: CanvasBus): DecorationSet {
  const out: Decoration[] = [];
  const head: number = state.selection.$head.pos;
  eachItem(state.doc, (x: Found) => {
    const meta = x.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    const it: V.CanvasItem = itemFrom(x.node);
    const cls: string[] = [];
    if (head > x.pos && head < x.pos + x.node.nodeSize) cls.push('cur');
    if (!x.node.content.size) cls.push('is-empty');
    const dirty: boolean = !meta.sent && V.dirtyOf(it, meta.key ? bus.baseline.get(meta.key) : undefined);
    if (meta.sent) cls.push('is-sent');
    else if (dirty) cls.push('is-dirty');
    if (dirty && V.chars(V.clean(it.text)) > bus.limit) cls.push('is-over');
    if (cls.length) out.push(Decoration.node(x.pos, x.pos + x.node.nodeSize, { class: cls.join(' ') }));
  });
  return DecorationSet.create(state.doc, out);
}

/** 画布的键位、粘贴、拖放和两道保护 */
export const CanvasKeys = Extension.create<{ bus: { current: CanvasBus } | null; refuseDrop: (why: string) => void }>({
  name: 'memoryCanvasKeys',
  addOptions() {
    return { bus: null, refuseDrop: () => undefined };
  },
  addKeyboardShortcuts() {
    const run = (f: (s: EditorState, d?: (tr: Transaction) => void) => boolean) => (): boolean => {
      const view: EditorView | null = mountedEditorView(this.editor);
      if (!view || view.composing) return false;
      return f(view.state, view.dispatch);
    };
    return {
      Enter: run(enter),
      'Shift-Enter': run(enter),
      'Mod-Enter': run(enter),
      Backspace: run(backspace),
      Delete: run(forwardDelete),
      'Mod-Backspace': run((s, d) => (deleteItems(s) ? backspace(s, d) : false)),
    };
  },
  addProseMirrorPlugins() {
    const bus = this.options.bus as { current: CanvasBus };
    const refuse = this.options.refuseDrop;
    return [
      new Plugin({
        key: CANVAS_KEY,
        // 分节由 Covey 的数据定：用户的编辑不增删、不合并分节
        filterTransaction: (tr: Transaction, state: EditorState): boolean =>
          !tr.docChanged || !!tr.getMeta(SYS) || !!tr.getMeta('appendedTransaction') || sidsOf(tr.doc) === sidsOf(state.doc),
        // 放进哪一节就跟着那一节的类别和去处；复制、拆开出来的同 id 的行算新写的一条；收着的节里进了条目就打开它
        appendTransaction: (trs: readonly Transaction[], _old: EditorState, state: EditorState): Transaction | null => {
          if (!trs.some((t: Transaction) => t.docChanged)) return null;
          const tr: Transaction = state.tr;
          const seen = new Set<string>();
          let prev: PMNode | null = null;
          let prevSec = '';
          eachItem(state.doc, (x: Found) => {
            if (x.sec.sid !== prevSec) {
              prev = null;
              prevSec = x.sec.sid;
            }
            let meta = x.node.attrs.it as ItemMeta | null;
            if (!meta || seen.has(meta.id)) meta = blankMeta(x.sec, prev);
            seen.add(meta.id);
            let next: V.CanvasItem = { ...meta, text: '' };
            const near: V.CanvasItem | null = prev && (prev as PMNode).attrs.it ? { ...((prev as PMNode).attrs.it as ItemMeta), text: '' } : null;
            next = V.settleIn(next, secModel(x.sec), near);
            const want: ItemMeta = metaOf(next);
            if (JSON.stringify(want) !== JSON.stringify(x.node.attrs.it)) tr.setNodeMarkup(x.pos, undefined, { it: want });
            prev = x.node;
          });
          state.doc.forEach((sec: PMNode, off: number) => {
            const a: SecAttrs = secFrom(sec);
            if (sec.childCount && (!a.open || !a.gopen)) tr.setNodeMarkup(off, undefined, { ...a, open: true, gopen: true });
          });
          if (!tr.docChanged) return null;
          return tr.setMeta('addToHistory', trs.every((t: Transaction) => t.getMeta('addToHistory') !== false && !t.getMeta(SYS)));
        },
        state: {
          init: (_c, state: EditorState): DecorationSet => decorations(state, bus.current),
          apply: (tr: Transaction, old: DecorationSet, _o: EditorState, state: EditorState): DecorationSet =>
            tr.docChanged || tr.selectionSet || tr.getMeta(REFRESH) || tr.getMeta(SYS) ? decorations(state, bus.current) : old,
        },
        props: {
          decorations: (state: EditorState): DecorationSet | undefined => CANVAS_KEY.getState(state) as DecorationSet | undefined,
          handlePaste: (view: EditorView, event: ClipboardEvent): boolean => {
            const text: string = event.clipboardData?.getData('text/plain') ?? '';
            event.preventDefault();
            return paste(view.state, text, view.dispatch);
          },
          handleTextInput: (view: EditorView, from: number, to: number, text: string): boolean => {
            if (from === to) return false;
            const tr: Transaction | null = deleteItems(view.state);
            if (!tr) return false;
            if (tr.selection.$from.parent.type.name === 'memItem') tr.insertText(text);
            view.dispatch(tr);
            return true;
          },
          clipboardTextSerializer: (slice): string => {
            const lines: string[] = [];
            slice.content.descendants((n: PMNode) => {
              if (n.type.name === 'memItem') {
                lines.push(n.textContent);
                return false;
              }
              return true;
            });
            return lines.length ? lines.join('\n') : slice.content.textBetween(0, slice.content.size, '\n');
          },
          handleDrop: (view: EditorView, event: DragEvent, slice, moved: boolean): boolean => {
            if (!moved) return true; // 外面拖进来的不收（要贴就粘贴）
            const dragged: PMNode | null = slice.content.firstChild;
            if (!dragged || dragged.type.name !== 'memItem' || slice.content.childCount !== 1) return true;
            const at = view.posAtCoords({ left: event.clientX, top: event.clientY });
            if (!at) return true;
            const $p = view.state.doc.resolve(at.pos);
            let sec: PMNode | null = null;
            for (let d = $p.depth; d >= 0; d -= 1) if ($p.node(d).type.name === 'memSection') sec = $p.node(d);
            if (!sec) return true;
            const a: SecAttrs = secFrom(sec);
            const meta = dragged.attrs.it as ItemMeta | null;
            if (a.said === 'summary' && meta?.said === 'owner') {
              refuse('「负责人记的」仅存放负责人记录的条目，请用「挪到…」调整范围');
              return true;
            }
            if (a.place === null && !sec.childCount && meta?.place.scope !== 'topic') {
              refuse('请先在目标话题下有一条记忆，或通过「挪到…」选择话题');
              return true;
            }
            if (!a.open || !a.gopen) {
              refuse('请先展开该分组再拖入，或使用「挪到…」');
              return true;
            }
            return false;
          },
          handleDOMEvents: {
            // 只拖行首的把手（选中的几个字不拖）
            dragstart: (_v: EditorView, e: DragEvent): boolean => {
              if (!(e.target as HTMLElement | null)?.closest?.('[data-drag]')) {
                e.preventDefault();
                return true;
              }
              return false;
            },
            cut: (view: EditorView, e: ClipboardEvent): boolean => {
              const tr: Transaction | null = deleteItems(view.state);
              if (!tr) return false;
              const lines: string[] = [];
              const { from, to } = view.state.selection;
              eachItem(view.state.doc, (x: Found) => {
                const s: number = x.pos + 1;
                const end: number = s + x.node.content.size;
                if (end >= from && s <= to) lines.push(x.node.textBetween(Math.max(from, s) - s, Math.min(to, end) - s));
              });
              e.clipboardData?.setData('text/plain', lines.join('\n'));
              e.preventDefault();
              view.dispatch(tr);
              return true;
            },
          },
        },
      }),
    ];
  },
});
