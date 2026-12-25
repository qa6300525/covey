import React, { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef } from 'react';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { mentionAt, OBJ } from './room';
import { Mention } from './MentionNode';
import type { MentionAttrs } from './mention';
import { isTouchOnly, slashAt, type SlashTrigger } from './composerText';

/** 空段落在 Markdown 里是一串空行：代码块外连着的空行并成一个，结尾的空行去掉（发出去、存草稿都用这份） */
export function tidyMarkdown(md: string): string {
  const out: string[] = [];
  let fence = false;
  let blank = 0;
  for (const line of md.split('\n')) {
    if (/^\s*(```|~~~)/u.test(line)) fence = !fence;
    if (!fence && !line.trim()) {
      blank += 1;
      if (blank > 1) continue;
    } else blank = 0;
    out.push(line);
  }
  return out.join('\n').replace(/\s+$/u, '');
}

/** 输入框的编辑区要给外面的：聚焦、拿到会滚动的那层（量高度用） */
export interface EditHandle {
  focus: () => void;
  box: () => HTMLElement | null;
  /** 在末尾插几个字（和打字一样触发 onChange） */
  insert: (s: string) => void;
  /** 插一枚 @ 胶囊：给了 range（正在打的“@查询词”）就换掉它，没给就插在光标处（没点过输入框时在末尾） */
  mention: (attrs: MentionAttrs, range?: Trigger) => void;
  /** 用纯文本替换指定位置区间（用于 /命令、$skill 补全插入） */
  replaceRange: (from: number, to: number, text: string) => void;
}

/** 光标前正在打的 @：@ 后面的字，和“@查询词”在文档里的位置 */
export interface Trigger {
  query: string;
  from: number;
  to: number;
}

/** 光标前这个段落里正在打的 @；胶囊不算字母数字，组字（IME）时不算 */
export function triggerOf(ed: Editor): Trigger | null {
  const { state, view } = ed;
  const sel = state.selection;
  if (!sel.empty || view.composing) return null;
  const $from = sel.$from;
  if (!$from.parent.isTextblock) return null;
  let before = '';
  $from.parent.forEach((child, offset) => {
    if (offset >= $from.parentOffset) return;
    before += child.isText ? (child.text ?? '').slice(0, $from.parentOffset - offset) : OBJ;
  });
  const m = mentionAt(before, before.length);
  return m ? { query: m.query, from: $from.pos - (before.length - m.start), to: $from.pos } : null;
}

/** 光标前这个段落里正在打的 /命令 或 $skill */
export function slashTriggerOf(ed: Editor): SlashTrigger | null {
  const { state, view } = ed;
  const sel = state.selection;
  if (!sel.empty || view.composing) return null;
  const $from = sel.$from;
  if (!$from.parent.isTextblock) return null;
  let before = '';
  $from.parent.forEach((child, offset) => {
    if (offset >= $from.parentOffset) return;
    before += child.isText ? (child.text ?? '').slice(0, $from.parentOffset - offset) : OBJ;
  });
  const s: SlashTrigger | null = slashAt(before, before.length);
  return s ? { ...s, from: $from.pos - (before.length - s.from), to: $from.pos } : null;
}

/**
 * 边写边渲染的输入框（T616，所见即所得）：写 Markdown 就直接变样子——行首“- ”“1. ”“[ ] ”成列表、“# ”成标题、“> ”成引用、
 * “```”成代码块、**粗体**、`代码`；Enter 换段（列表里是下一项，空项再按一次结束列表），Shift+Enter 段内换行，Tab / Shift+Tab 缩进列表项。
 * 对外仍是 Markdown 文字：value 进、onChange 出，发出去的就是这段文字。粘贴或拖进来的文件交给 onFiles（附件），不进正文。
 */
export const RichText = forwardRef<
  EditHandle,
  {
    value: string;
    onChange: (md: string) => void;
    placeholder: string;
    /** ⌘/Ctrl+Enter */
    onSubmit: () => void;
    onFiles: (files: File[]) => void;
    className?: string;
    /** 大厅（T624）：按键先给它（@ 候选的上下键、回车、Esc），返回 true 就不再往下走 */
    onKey?: (e: KeyboardEvent) => boolean;
    /** 光标前正在打 @ 时给出查询词和位置，不在打（或在组字）就是 null（@ 候选跟着它） */
    onTrigger?: (t: Trigger | null) => void;
    /** 光标前正在打 / 或 $ 时给出命令/Skill 补全触发区间 */
    onSlashTrigger?: (t: SlashTrigger | null) => void;
    /** 内容高度变化时立即通知外层重算输入框高度（含末尾空换行等 Markdown 未变的情况） */
    onLayout?: () => void;
  }
>(({ value, onChange, placeholder, onSubmit, onFiles, className, onKey, onTrigger, onSlashTrigger, onLayout }, ref) => {
  const last = useRef<string>(value);
  const box = useRef<HTMLDivElement | null>(null);
  // 编辑器只建一次：回调走 ref，拿到的总是最新的
  const cb = useRef({ onChange, onSubmit, onFiles, onKey, onTrigger, onSlashTrigger, onLayout });
  cb.current = { onChange, onSubmit, onFiles, onKey, onTrigger, onSlashTrigger, onLayout };
  const edRef = useRef<Editor | null>(null);
  // 占位字也走 ref：TipTap 的 extension.options 每次读都是一份新拷贝，改它不会进插件（T952：题后到时输入框还写着旧的占位）
  const hint = useRef<string>(placeholder);
  hint.current = placeholder;
  const focused = useRef<boolean>(false);
  const trig = (ed: Editor | null): void => {
    if (ed && !ed.isDestroyed) {
      cb.current.onTrigger?.(triggerOf(ed));
      cb.current.onSlashTrigger?.(slashTriggerOf(ed));
    }
  };
  const editor: Editor | null = useEditor({
    extensions: [
      StarterKit.configure({ link: false, underline: false }),
      TaskList,
      TaskItem.configure({ nested: true }),
      Markdown.configure({ indentation: { style: 'space', size: 2 } }),
      Placeholder.configure({ placeholder: () => hint.current }),
      Mention,
    ],
    content: value,
    contentType: 'markdown',
    // 懒加载期间 React 可能延后挂载，提前创建的实例会被编辑器自行释放。
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    editorProps: {
      attributes: { class: 'cp-rich prose max-w-none', 'aria-label': placeholder, 'aria-multiline': 'true', role: 'textbox', spellcheck: 'false' },
      handleDOMEvents: {
        // 组字结束（中文输入法）后再看一次要不要弹候选：组字中不弹、不碰输入
        compositionend: () => {
          window.setTimeout(() => trig(edRef.current), 0);
          return false;
        },
        focus: () => {
          focused.current = true;
          return false;
        },
      },
      handleKeyDown: (_view, e: KeyboardEvent): boolean => {
        const composing: boolean = e.isComposing || e.keyCode === 229;
        if (composing) return false;
        if (cb.current.onKey?.(e)) return true;
        if (e.key === 'Enter') {
          const ed: Editor | null = edRef.current;
          // ⌘/Ctrl+Enter 换行（列表里续下一项，代码块里插换行，标题里另起正文）
          if (e.metaKey || e.ctrlKey) {
            e.preventDefault();
            if (ed) {
              if (ed.isActive('codeBlock')) ed.commands.newlineInCode();
              else if (ed.isActive('taskItem')) ed.commands.splitListItem('taskItem');
              else if (ed.isActive('listItem')) ed.commands.splitListItem('listItem');
              else if (ed.isActive('heading')) ed.chain().splitBlock().setParagraph().run();
              else ed.commands.splitBlock();
              cb.current.onLayout?.();
              window.requestAnimationFrame(() => {
                cb.current.onLayout?.();
                ed.commands.scrollIntoView();
              });
            }
            return true;
          }
          // Shift+Enter 也保持换行；标题里另起一段正文
          if (e.shiftKey) {
            if (ed?.isActive('heading')) {
              e.preventDefault();
              ed.chain().splitBlock().setParagraph().run();
              cb.current.onLayout?.();
              window.requestAnimationFrame(() => {
                cb.current.onLayout?.();
                ed.commands.scrollIntoView();
              });
              return true;
            }
            window.requestAnimationFrame(() => {
              cb.current.onLayout?.();
              ed?.commands.scrollIntoView();
            });
            return false;
          }
          // 桌面端普通 Enter 直接发送；纯触屏软键盘保持换行
          if (!e.altKey && !isTouchOnly()) {
            e.preventDefault();
            cb.current.onSubmit();
            return true;
          }
        }
        return false;
      },
      handlePaste: (_view, e: ClipboardEvent): boolean => {
        const files: File[] = Array.from(e.clipboardData?.files ?? []);
        if (!files.length) return false;
        e.preventDefault();
        cb.current.onFiles(files);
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
      const md: string = ed.isEmpty ? '' : tidyMarkdown(ed.getMarkdown());
      last.current = md;
      cb.current.onChange(md);
      cb.current.onLayout?.();
      trig(ed);
    },
    onSelectionUpdate: ({ editor: ed }: { editor: Editor }) => trig(ed),
    onBlur: () => {
      cb.current.onTrigger?.(null);
      cb.current.onSlashTrigger?.(null);
    },
  });
  edRef.current = editor;
  // 监听编辑区实际像素高度变化（换行、自动折行、粘贴、侧栏拖宽等），零帧延迟撑开输入框
  useEffect(() => {
    if (!editor || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => cb.current.onLayout?.());
    const observe = () => {
      ro.disconnect();
      if (!editor.isDestroyed) ro.observe(editor.view.dom);
    };
    // WebKit 软键盘切换布局期间，编辑器对象仍在，视图可能已卸载。
    editor.on('mount', observe);
    observe();
    return () => { editor.off('mount', observe); ro.disconnect(); };
  }, [editor]);
  // 外面换了字（发出后清空、换对话、“先问一句”清掉）：整段换掉，不触发 onChange。
  // 用 useLayoutEffect 早于父组件 Composer 的测高 layout effect 执行，避免发完长消息清空后高度滞留半屏。
  useLayoutEffect(() => {
    if (!editor || value === last.current) return;
    last.current = value;
    editor.commands.setContent(value, { contentType: 'markdown', emitUpdate: false });
  }, [editor, value]);
  useEffect(() => {
    if (!editor) return undefined;
    const refresh = () => {
      if (editor.isDestroyed) return;
      editor.view.dom.setAttribute('aria-label', placeholder);
      editor.view.dispatch(editor.state.tr); // 让占位字重画
    };
    editor.on('mount', refresh);
    refresh();
    return () => { editor.off('mount', refresh); };
  }, [editor, placeholder]);
  // 实例就绪后再通知 Composer 接管焦点，避免提前消耗轻量输入框的待办操作。
  useImperativeHandle(editor ? ref : null, () => ({
    focus: () => editor?.commands.focus('end'),
    box: () => box.current,
    // 在末尾插几个字，和打字一样走 onUpdate（“请人一起看”打一个 @）
    insert: (s: string) => {
      editor?.chain().focus('end').insertContent(s).run();
    },
    mention: (attrs: MentionAttrs, range?: Trigger) => {
      if (!editor) return;
      const content = [{ type: 'mention', attrs: { ...attrs, avatar: attrs.avatar ?? '' } }, { type: 'text', text: ' ' }];
      if (range) editor.chain().focus().insertContentAt({ from: range.from, to: range.to }, content).run();
      else if (focused.current) editor.chain().focus().insertContent(content).run();
      else editor.chain().focus('end').insertContent(content).run();
    },
    replaceRange: (from: number, to: number, text: string) => {
      editor?.chain().focus().insertContentAt({ from, to }, text).run();
    },
  }), [editor]);
  // 从轻量输入框直接带入长草稿时，父层测高可能早于编辑器就绪。
  // 句柄安装后先量一次，避免首次 ResizeObserver 通知里再改变上层对话区高度。
  useLayoutEffect(() => {
    if (editor && last.current) cb.current.onLayout?.();
  }, [editor]);
  return (
    <div ref={box} className={`cp-richbox${className ? ` ${className}` : ''}`} onClick={(e: React.MouseEvent) => e.target === box.current && editor?.commands.focus('end')}>
      <EditorContent editor={editor} />
    </div>
  );
});
RichText.displayName = 'RichText';
