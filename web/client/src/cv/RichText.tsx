import React, { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef } from 'react';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import { Extension, InputRule, Node, markInputRule, type JSONContent } from '@tiptap/core';
import type { DOMOutputSpec, Node as PmNode } from '@tiptap/pm/model';
import { TextSelection } from '@tiptap/pm/state';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { toast } from 'sonner';
import type { SayDelivery } from '@shared/api.interface';
import { enterAction } from './composerText';
import {
  CJK_INPUT_PATTERNS,
  looksLikeMarkdown,
  parseMarkdownTablePreview,
  prepareCjkMarkdown,
  stripSentinelFromTiptapDoc,
  tidyMarkdown,
} from './markdownCjk';
import { applyMarkdownPaste, revertMarkdownPasteToPlain, sanitizeTiptapDoc } from './richPaste';
import { mentionAt, OBJ, type MentionTrigger } from './room';
import { Mention } from './MentionNode';
import type { MentionAttrs } from './mention';
import { isMentionListInteracting } from './mentionEnv';
import { mountedEditorView } from './editorView';
import './editor-base.css';

export { tidyMarkdown };

/** 输入框的编辑区要给外面的：聚焦、拿到会滚动的那层（量高度用） */
export interface EditHandle {
  focus: () => void;
  box: () => HTMLElement | null;
  /** 在末尾插几个字（和打字一样触发 onChange） */
  insert: (s: string) => void;
  /** 插一枚 @ 胶囊：给了 range（正在打的“@查询词”）就换掉它，没给就插在光标处（没点过输入框时在末尾） */
  mention: (attrs: MentionAttrs, range?: Trigger) => void;
  /** 马上把编辑器里的字转成 Markdown 交出去（发送前要最新的一份）；返回这份 */
  flush?: () => string;
  /** 同步清空编辑器内容并取消待执行的节流序列化（发送后走显式命令，不靠 value 回弹反推） */
  clear: () => void;
  /** 外部填入或替换整段 Markdown，取消待执行的节流序列化 */
  setValue: (md: string) => void;
}

/** 打字时最多多久把整篇转一次 Markdown（T1081：以前每个按键都 getMarkdown 整篇序列化）；空和非空切换时马上转（发送钮马上能点） */
const SERIALIZE_MS = 150;

/** 光标前正在打的 @ / ＠：查询词、触发片段在文档里的位置，以及是否处于输入法组字态 */
export type Trigger = MentionTrigger;

/** 光标前这个段落里正在打的 @ / ＠；胶囊不算字母数字，组字态下命中 @ / ＠ 仍透出并标 composing=true */
function triggerOf(ed: Editor, ignoreComposing = false): Trigger | null {
  const { state, view } = ed;
  const sel = state.selection;
  if (!sel.empty) return null;
  const $from = sel.$from;
  if (!$from.parent.isTextblock) return null;
  let before = '';
  $from.parent.forEach((child, offset) => {
    if (offset >= $from.parentOffset) return;
    before += child.isText ? (child.text ?? '').slice(0, $from.parentOffset - offset) : OBJ;
  });
  const m = mentionAt(before, before.length);
  if (!m) return null;
  const from: number = $from.pos - (before.length - m.start);
  const composing: boolean = !ignoreComposing && view.composing;
  return composing ? { query: m.query, from, to: $from.pos, composing: true } : { query: m.query, from, to: $from.pos };
}

/** 换行键（Shift / Ctrl / ⌘ / Alt + Enter）转成的普通 Enter：自己的 handleKeyDown 认出它就放过，交给编辑器的键位 */
const replayed = new WeakSet<KeyboardEvent>();

/** 允许行内代码与加粗、斜体、删除线、链接共存（只排斥重复 code），匹配 Markdown 语义并避免非空粘贴 node.check() 抛错 */
export const RichStarterKit = StarterKit.extend({
  addExtensions() {
    return (this.parent?.() ?? []).map((ext) => (ext.name === 'code' ? ext.extend({ excludes: 'code' }) : ext));
  },
});

/** 包装 Markdown 扩展：所有入口（初始化、外部受控同步、setValue、粘贴解析）统一先补齐中文标点紧邻强调边界，清零哨兵并按 Schema 清洗 */
export const CjkMarkdown = Markdown.extend({
  onBeforeCreate(props) {
    const raw: string | null = typeof this.editor.options.content === 'string' && this.editor.options.contentType === 'markdown'
      ? this.editor.options.content
      : null;
    const prep = raw ? prepareCjkMarkdown(raw) : null;
    if (prep?.sentinel) this.editor.options.content = prep.text;
    this.parent?.(props);
    if (this.editor.options.content && typeof this.editor.options.content === 'object') {
      const cleaned = prep?.sentinel
        ? stripSentinelFromTiptapDoc(this.editor.options.content, prep.sentinel)
        : this.editor.options.content;
      this.editor.options.content = this.editor.schema
        ? sanitizeTiptapDoc(cleaned as JSONContent, this.editor.schema)
        : cleaned;
    }
    const mgr = this.editor.markdown;
    if (mgr) {
      const origParse = mgr.parse.bind(mgr);
      mgr.parse = (md: string) => {
        const p = prepareCjkMarkdown(md);
        const rawDoc = origParse(p.text);
        const stripped = p.sentinel ? stripSentinelFromTiptapDoc(rawDoc, p.sentinel) : rawDoc;
        return this.editor.schema ? sanitizeTiptapDoc(stripped, this.editor.schema) : stripped;
      };
    }
  },
});

/** 补齐紧贴中文或中文标点时的实时 Markdown 输入规则，以及无序列表内输入 `[ ] ` / `[x] ` 自动转为勾选清单 */
export const CjkMarkdownInput = Extension.create({
  name: 'cjkMarkdownInput',
  priority: 120,
  addInputRules() {
    const rules: InputRule[] = [];
    const { bold, italic, strike } = this.editor.schema.marks;
    if (bold) {
      rules.push(markInputRule({ find: CJK_INPUT_PATTERNS.bold, type: bold }));
    }
    if (italic) {
      rules.push(markInputRule({ find: CJK_INPUT_PATTERNS.italic, type: italic }));
    }
    if (strike) {
      rules.push(markInputRule({ find: CJK_INPUT_PATTERNS.strike, type: strike }));
    }
    rules.push(
      new InputRule({
        find: /^\[([ xX])\]\s$/u,
        handler: ({ state, range, match }) => {
          const { tr } = state;
          const { taskList: taskListType, taskItem: taskItemType } = state.schema.nodes;
          if (!taskListType || !taskItemType) return null;
          // 在 tr.doc（已包含刚键入空格）上解析当前位置，避免碰旧 view.state 触发选区越界
          const $pos = tr.doc.resolve(range.from);
          let itemDepth = -1;
          for (let d = $pos.depth; d > 0; d -= 1) {
            const name: string = $pos.node(d).type.name;
            if (name === 'taskItem' || name === 'taskList') return null;
            if (name === 'listItem') {
              if (d > 1 && $pos.node(d - 1).type.name === 'bulletList') itemDepth = d;
              break;
            }
          }
          if (itemDepth < 0) return null;
          const bulletDepth: number = itemDepth - 1;
          const bulletPos: number = $pos.before(bulletDepth);
          const itemIdx: number = $pos.index(bulletDepth);
          const checked: boolean = match[1].toLowerCase() === 'x';
          tr.delete(range.from, range.to);
          const bulletNode: PmNode | null = tr.doc.nodeAt(bulletPos);
          if (!bulletNode || bulletNode.type.name !== 'bulletList') return null;
          const beforeItems: PmNode[] = [];
          const afterItems: PmNode[] = [];
          let targetItem: PmNode | null = null;
          bulletNode.forEach((child: PmNode, _offset: number, idx: number) => {
            if (idx < itemIdx) beforeItems.push(child);
            else if (idx === itemIdx) targetItem = child;
            else afterItems.push(child);
          });
          if (!targetItem) return null;
          const replacement: PmNode[] = [];
          let beforeSize = 0;
          if (beforeItems.length) {
            const prevList: PmNode = bulletNode.type.create(bulletNode.attrs, beforeItems);
            beforeSize = prevList.nodeSize;
            replacement.push(prevList);
          }
          const taskItem: PmNode = taskItemType.create({ checked }, (targetItem as PmNode).content);
          replacement.push(taskListType.create(null, taskItem));
          if (afterItems.length) {
            replacement.push(bulletNode.type.create(bulletNode.attrs, afterItems));
          }
          tr.replaceWith(bulletPos, bulletPos + bulletNode.nodeSize, replacement);
          // 光标落在新 taskItem 的首段开头：bulletPos + beforeSize + taskList(1) + taskItem(1) + paragraph(1)
          const cursorPos: number = Math.min(bulletPos + beforeSize + 3, tr.doc.content.size);
          tr.setSelection(TextSelection.near(tr.doc.resolve(cursorPos)));
        },
      }),
    );
    return rules;
  },
});

/** 保留 GFM 表格块：富文本编辑区展示清爽表格预览，切回源码或发送时原样输出原始 Markdown 表格，避免被清空 */
export const MarkdownTable = Node.create({
  name: 'markdownTable',
  group: 'block',
  atom: true,
  selectable: true,
  draggable: false,
  addAttributes() {
    return { raw: { default: '' } };
  },
  parseHTML() {
    return [{
      tag: 'div[data-md-table]',
      getAttrs: (el: HTMLElement | string) => (typeof el === 'string' ? false : { raw: el.getAttribute('data-md-table') ?? '' }),
    }];
  },
  renderHTML({ node }): DOMOutputSpec {
    const raw: string = String(node.attrs.raw ?? '');
    const parsed = parseMarkdownTablePreview(raw);
    if (!parsed) {
      return ['div', { class: 'cp-mdtbl', 'data-md-table': raw }, ['pre', ['code', raw]]];
    }
    const headCells: DOMOutputSpec[] = parsed.headers.map((h: string): DOMOutputSpec => ['th', {}, h]);
    const bodyRows: DOMOutputSpec[] = parsed.rows.map((row: string[]): DOMOutputSpec => [
      'tr',
      {},
      ...parsed.headers.map((_: string, idx: number): DOMOutputSpec => ['td', {}, row[idx] ?? '']),
    ]);
    return [
      'div',
      { class: 'cp-mdtbl', 'data-md-table': raw },
      [
        'table',
        {},
        ['thead', {}, ['tr', {}, ...headCells]],
        ...(bodyRows.length ? [['tbody', {}, ...bodyRows] as DOMOutputSpec] : []),
      ],
    ];
  },
  renderText({ node }) {
    return String(node.attrs.raw ?? '');
  },
  markdownTokenName: 'table',
  parseMarkdown: (token) => ({ type: 'markdownTable', attrs: { raw: String(token.raw ?? '').trim() } }),
  renderMarkdown: (node) => String(node.attrs?.raw ?? ''),
});

/**
 * 边写边渲染的输入框（T616，所见即所得）：写 Markdown 就直接变样子——行首“- ”“1. ”“[ ] ”成列表、“# ”成标题、“> ”成引用、
 * “```”成代码块、**粗体**、`代码`；Tab / Shift+Tab 缩进列表项。
 * Enter 按 composerText.ts 的 enterAction（T761，和飞书一样）：收着时 Enter 发送，Shift / Ctrl / ⌘ / Alt + Enter 换行；放大后、手机上都换行。
 * 换行一律是另起一段（列表里是下一项，空项再按一次结束列表），不用段内的软换行：软换行后面打的“* ”不在段首，不变列表。
 * 对外仍是 Markdown 文字：value 进、onChange 出，发出去的就是这段文字。粘贴或拖进来的文件交给 onFiles（附件），不进正文。
 */
export const RichText = forwardRef<
  EditHandle,
  {
    value: string;
    onChange: (md: string) => void;
    placeholder: string;
    /** Enter 或 ⌘/Ctrl+Enter 发送 */
    onSubmit: (delivery?: SayDelivery) => void;
    /** 收着时 true：Enter 发送；放大后、手机上 false：Enter 换行 */
    sendOnEnter: boolean;
    /** 允许 ⌘/Ctrl+Enter 排到下一轮发送 */
    modQueue?: boolean;
    onFiles: (files: File[]) => void;
    className?: string;
    /** 大厅（T624）：按键先给它（@ 候选的上下键、回车、Esc），返回 true 就不再往下走 */
    onKey?: (e: KeyboardEvent) => boolean;
    /** 光标前正在打 @ 时给出查询词和位置，不在打（或在组字）就是 null（@ 候选跟着它） */
    onTrigger?: (t: Trigger | null) => void;
    /** 先藏着：外面的文本框还顶着，编辑器挂好（onShown）才换过来 */
    hidden?: boolean;
    /** 编辑器建好、挂进页面了 */
    onShown?: () => void;
  }
>(({ value, onChange, placeholder, onSubmit, sendOnEnter, modQueue = false, onFiles, className, onKey, onTrigger, hidden, onShown }, ref) => {
  const last = useRef<string>(value);
  const box = useRef<HTMLDivElement | null>(null);
  // 编辑器只建一次：回调走 ref，拿到的总是最新的
  const cb = useRef({ onChange, onSubmit, sendOnEnter, modQueue, onFiles, onKey, onTrigger, onShown });
  cb.current = { onChange, onSubmit, sendOnEnter, modQueue, onFiles, onKey, onTrigger, onShown };
  const edRef = useRef<Editor | null>(null);
  // 占位字也走 ref：TipTap 的 extension.options 每次读都是一份新拷贝，改它不会进插件（T952：题后到时输入框还写着旧的占位）
  const hint = useRef<string>(placeholder);
  hint.current = placeholder;
  const focused = useRef<boolean>(false);
  /** 最近一次按 Cmd/Ctrl+Shift+V 的截止时间戳：命中时跳过 Markdown 解析，按纯文本粘贴 */
  const plainPasteUntil = useRef<number>(0);
  const compTimers = useRef<number[]>([]);
  const clearCompTimers = (): void => {
    for (const id of compTimers.current) window.clearTimeout(id);
    compTimers.current = [];
  };
  const trig = (ed: Editor | null, ignoreComposing = false): void => {
    if (ed && !ed.isDestroyed) cb.current.onTrigger?.(triggerOf(ed, ignoreComposing));
  };
  // 转 Markdown 按节拍做（SERIALIZE_MS），空和非空切换时、失焦、发送前、卸下时马上做
  const timer = useRef<number>(0);
  const wasEmpty = useRef<boolean>(!value);
  const cancelTimer = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
  };
  const serialize = (ed: Editor | null): string => {
    cancelTimer();
    if (!ed || ed.isDestroyed) return last.current;
    const md: string = ed.isEmpty ? '' : tidyMarkdown(ed.getMarkdown());
    wasEmpty.current = !md;
    if (md !== last.current) {
      last.current = md;
      cb.current.onChange(md);
    }
    return md;
  };
  const editor: Editor | null = useEditor({
    extensions: [
      RichStarterKit.configure({ link: { openOnClick: false, autolink: false, linkOnPaste: false }, underline: false }),
      TaskList,
      TaskItem.configure({ nested: true }),
      CjkMarkdownInput,
      MarkdownTable,
      CjkMarkdown.configure({ indentation: { style: 'space', size: 2 } }),
      Placeholder.configure({ placeholder: () => hint.current }),
      Mention,
    ],
    content: value,
    contentType: 'markdown',
    // 挂上以后才建（T1253）：渲染时就建的话，useEditor 在 1ms 后把“还没挂上”的编辑器销毁，按需加载、Suspense 显出来这一轮渲染被切片时
    // 正好赶上，后面再碰它就报 view 不可用、commands 读不到，整块退回文本框，第一次点进来的焦点和打的字都丢了
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    injectCSS: false, // 基础样式在 editor-base.css（base 层）：tiptap 自己插的那段没进层，会压过 .cv .cp-rich 的折行和空白
    editorProps: {
      attributes: { class: 'cp-rich prose max-w-none', 'aria-label': placeholder, 'aria-multiline': 'true', role: 'textbox', spellcheck: 'false' },
      handleDOMEvents: {
        // 组字结束（中文输入法）后立即并延迟复查一次候选，避开 WebKit 下 ProseMirror 延迟清理 view.composing 的空窗
        compositionend: () => {
          clearCompTimers();
          trig(edRef.current, true);
          compTimers.current.push(
            window.setTimeout(() => trig(edRef.current, true), 0),
            window.setTimeout(() => trig(edRef.current, true), 60),
          );
          return false;
        },
        focus: () => {
          focused.current = true;
          return false;
        },
        blur: () => {
          serialize(edRef.current);
          return false;
        },
      },
      handleKeyDown: (view, e: KeyboardEvent): boolean => {
        if (replayed.has(e)) return false;
        if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'v') {
          plainPasteUntil.current = Date.now() + 500;
        }
        if (!e.isComposing && e.keyCode !== 229 && cb.current.onKey?.(e)) return true;
        const act = enterAction(e, cb.current.sendOnEnter, cb.current.modQueue);
        if (act === 'send' || act === 'queue') {
          e.preventDefault();
          cb.current.onSubmit(act === 'queue' ? 'queue' : 'steer');
          return true;
        }
        if (act === 'break' && (e.shiftKey || e.ctrlKey || e.metaKey || e.altKey)) {
          // 带修饰键的换行当成普通的 Enter 交给编辑器的键位（换段、续列表、结束空项、代码块里换行、``` 回车成代码块），
          // 不走 HardBreak 的 Shift/Mod+Enter 软换行。标题里也一样：末尾换行是另起一段正文（T616 21:26）
          e.preventDefault();
          const plain = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true });
          replayed.add(plain);
          if (!view.someProp('handleKeyDown', (f) => f(view, plain))) edRef.current?.commands.splitBlock();
          return true;
        }
        return false;
      },
      handlePaste: (view, e: ClipboardEvent): boolean => {
        const files: File[] = Array.from(e.clipboardData?.files ?? []);
        if (files.length) {
          e.preventDefault();
          cb.current.onFiles(files);
          return true;
        }
        const shiftPaste: boolean = Boolean((view as unknown as { input?: { shiftKey?: boolean } }).input?.shiftKey)
          || Date.now() <= plainPasteUntil.current;
        plainPasteUntil.current = 0;
        if (shiftPaste) return false;
        const html: string = e.clipboardData?.getData('text/html') ?? '';
        const plain: string = e.clipboardData?.getData('text/plain') ?? '';
        const ed: Editor | null = edRef.current;
        if (html || !plain || !ed || ed.isDestroyed || !ed.markdown || ed.isActive('codeBlock') || !looksLikeMarkdown(plain)) {
          return false;
        }
        let parsed: JSONContent;
        try {
          parsed = ed.markdown.parse(plain);
        } catch {
          // Markdown 解析异常时放行原生纯文本粘贴
          return false;
        }
        const pasteSnap = applyMarkdownPaste(ed, parsed, plain);
        if (!pasteSnap) return false;
        e.preventDefault();
        toast.message('已按 Markdown 格式粘贴', {
          duration: 4500,
          action: {
            label: '改为纯文本',
            onClick: () => {
              const curEd: Editor | null = edRef.current;
              if (!curEd || curEd.isDestroyed) return;
              if (revertMarkdownPasteToPlain(curEd, pasteSnap) === 'edited') {
                toast.message('内容已继续编辑，可用撤销键退回或按 ⌘⇧V 纯文本粘贴');
              }
            },
          },
        });
        return true;
      },
      handleDrop: (_view, e: DragEvent): boolean => {
        const files: File[] = Array.from(e.dataTransfer?.files ?? []);
        if (!files.length) return false;
        e.preventDefault();
        cb.current.onFiles(files);
        return true;
      },
    },
    onUpdate: ({ editor: ed }: { editor: Editor }) => {
      trig(ed);
      // clear() 同步清空时会触发一次更新通知以重绘占位和选区，此时不重新排定时器也不回写
      if (ed.isEmpty && wasEmpty.current && last.current === '') {
        cancelTimer();
        return;
      }
      if (ed.isEmpty !== wasEmpty.current) {
        serialize(ed);
        return;
      }
      if (!timer.current) timer.current = window.setTimeout(() => serialize(edRef.current), SERIALIZE_MS);
    },
    onSelectionUpdate: ({ editor: ed }: { editor: Editor }) => trig(ed),
    onBlur: ({ event }) => {
      const next: EventTarget | null = event.relatedTarget;
      if (next instanceof Element && next.closest('[data-testid="mention-list"]')) return;
      if (isMentionListInteracting()) return;
      cb.current.onTrigger?.(null);
    },
  });
  edRef.current = editor;
  const live = (): Editor | null => (editor && !editor.isDestroyed ? editor : null);
  // 编辑器建好、挂进页面了：告诉外面可以换过来了
  useEffect(() => {
    if (editor && !editor.isDestroyed) cb.current.onShown?.();
  }, [editor]);
  // 卸下（换话题、换成文本框）前把最后几个字交出去
  useEffect(() => () => {
    clearCompTimers();
    if (timer.current) serialize(edRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 外部传入的新内容同步进编辑器（发送后清空和外部填入优先走 clear/setValue 命令，此处兜底换对话等受控变化）
  useLayoutEffect(() => {
    if (!editor || editor.isDestroyed || value === last.current) return;
    cancelTimer();
    last.current = value;
    wasEmpty.current = !value;
    editor.commands.setContent(value, { contentType: 'markdown', emitUpdate: false });
  }, [editor, value]);
  useEffect(() => {
    const view = mountedEditorView(editor);
    if (!editor || !view) return;
    view.dom.setAttribute('aria-label', placeholder);
    view.dispatch(editor.state.tr); // 让占位字重画
  }, [editor, placeholder]);
  useImperativeHandle(ref, () => ({
    flush: () => serialize(editor),
    clear: () => {
      cancelTimer();
      last.current = '';
      wasEmpty.current = true;
      const ed: Editor | null = live();
      if (ed) ed.commands.clearContent(true);
      cancelTimer();
      cb.current.onTrigger?.(null);
    },
    setValue: (md: string) => {
      cancelTimer();
      last.current = md;
      wasEmpty.current = !md;
      const ed: Editor | null = live();
      if (ed) {
        if (md) ed.commands.setContent(md, { contentType: 'markdown', emitUpdate: false });
        else ed.commands.clearContent(true);
      }
      cancelTimer();
      cb.current.onTrigger?.(null);
    },
    focus: () => {
      live()?.commands.focus('end');
    },
    box: () => box.current,
    // 在末尾插几个字，和打字一样走 onUpdate（“请人一起看”打一个 @）
    insert: (s: string) => {
      const ed: Editor | null = live();
      if (!ed) return;
      ed.chain().focus('end').insertContent(s).run();
      window.requestAnimationFrame(() => {
        const cur: Editor | null = live();
        if (!cur) return;
        cur.commands.focus('end');
        trig(cur, true);
      });
    },
    mention: (attrs: MentionAttrs, range?: Trigger) => {
      const ed: Editor | null = live();
      if (!ed) return;
      const content = [{ type: 'mention', attrs: { ...attrs, avatar: attrs.avatar ?? '' } }, { type: 'text', text: ' ' }];
      if (range) ed.chain().focus().insertContentAt({ from: range.from, to: range.to }, content).run();
      else if (focused.current) ed.chain().focus().insertContent(content).run();
      else ed.chain().focus('end').insertContent(content).run();
    },
  }), [editor]);
  return (
    <div ref={box} className={`cp-richbox${className ? ` ${className}` : ''}`} style={hidden ? { display: 'none' } : undefined} onClick={(e: React.MouseEvent) => e.target === box.current && live()?.commands.focus('end')}>
      <EditorContent editor={editor} />
    </div>
  );
});
RichText.displayName = 'RichText';
