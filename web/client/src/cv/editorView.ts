import type { Editor } from '@tiptap/react';
import type { EditorView } from '@tiptap/pm/view';

export type GuardedEditor = Pick<Editor, 'isDestroyed' | 'view'> & { isMounted?: boolean };

/**
 * 安全读取 TipTap v3 的 ProseMirror EditorView：
 * TipTap v3 在尚未挂载（editorView 尚未创建）或已销毁时访问 editor.view.dom / nodeDOM / focus 等属性会经由 Proxy 抛错。
 * 统一校验 isDestroyed（底层检查 editorView && !editorView.isDestroyed）与可选 isMounted，避免异常击穿整页。
 */
export function mountedEditorView(ed: GuardedEditor | null | undefined): EditorView | null {
  if (!ed || ed.isDestroyed || ed.isMounted === false) return null;
  try {
    return ed.view;
  } catch {
    return null;
  }
}
