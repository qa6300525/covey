import React, { useCallback, useMemo, useRef } from 'react';
import { toast } from 'sonner';
import { useEditor, type Editor } from '@tiptap/react';
import { Dropcursor, UndoRedo } from '@tiptap/extensions';
import type { MemoryEntry } from '@shared/api.interface';
import type { Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { CanvasKeys } from './canvasKeys';
import { MemDoc, MemSection, MemText, docJSON } from './canvasSection';
import { MemItem } from './canvasItem';
import { SYS, type CanvasBus } from './canvasBase';
import { mountedEditorView } from './editorView';
import './editor-base.css';


/**
 * 记忆画布的编辑器（从 MemoryCanvas.tsx 搬出来，T1171）：第一次画时照数据生成文档、记下基线和收着的节，
 * 之后的改动交给自动存；组字（中文输入法）结束后再算要不要存。
 */
export function useCanvasEditor({ groups, pool, baseline, parked, server, sigOf, bus, edRef, report, schedule, saveRef, failed, timer }: {
  groups: V.CanvasGroup[];
  pool: Pool;
  baseline: React.MutableRefObject<Map<string, V.CanvasItem>>;
  parked: React.MutableRefObject<Map<string, V.CanvasItem[]>>;
  server: React.MutableRefObject<Map<string, MemoryEntry>>;
  sigOf: (g: string) => string;
  bus: React.MutableRefObject<CanvasBus>;
  edRef: React.MutableRefObject<Editor | null>;
  report: () => void;
  schedule: () => void;
  saveRef: React.MutableRefObject<(manual: boolean) => Promise<void>>;
  failed: React.MutableRefObject<string>;
  timer: React.MutableRefObject<number>;
}): Editor | null {
  /* ---------- 编辑器 ---------- */
  const initial = useMemo(() => {
    const open = (g: V.CanvasGroup, s: V.CanvasSection) => ({ g: g.open, s: s.open });
    for (const g of groups) {
      for (const s of g.sections) {
        for (const it of s.items) baseline.current.set(it.key, it);
        if (!(g.open && s.open)) parked.current.set(s.id, s.items);
      }
    }
    server.current = new Map(pool.entries.map((e) => [e.key, e]));
    return docJSON(groups, open, sigOf);
    // 只在第一次画：之后的变化都按 mergePlan 并进来
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const refuseDrop = useCallback((why: string) => toast(why), []);
  const reportRef = useRef<() => void>(report);
  reportRef.current = report;
  const scheduleRef = useRef<() => void>(schedule);
  scheduleRef.current = schedule;
  const editor: Editor | null = useEditor({
    extensions: [
      MemDoc, MemText, MemSection.configure({ bus }), MemItem.configure({ bus }), CanvasKeys.configure({ bus, refuseDrop }),
      UndoRedo.configure({ depth: 200 }), Dropcursor.configure({ class: 'mcv-drop', width: 2 }),
    ],
    content: initial,
    immediatelyRender: true,
    shouldRerenderOnTransaction: false,
    injectCSS: false, // 基础样式在 editor-base.css（base 层），不让 tiptap 往 head 里插一段没进层的
    editorProps: {
      attributes: { class: 'mcv-doc', 'aria-label': '规矩与资料', spellcheck: 'false', 'data-testid': 'memory-canvas' },
      // 组字（中文输入法）结束后再算要不要存：走 ProseMirror 原生 DOM 事件钩子，不提前访问未挂载视图
      handleDOMEvents: {
        compositionend: () => {
          reportRef.current();
          scheduleRef.current();
          return false;
        },
      },
    },
    onUpdate: ({ transaction }) => {
      if (transaction.getMeta(SYS)) return;
      failed.current = '';
      reportRef.current();
      const view = mountedEditorView(edRef.current);
      if (!view?.composing) scheduleRef.current();
    },
    onBlur: () => {
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => void saveRef.current(false), 150);
    },
  });
  edRef.current = editor;
  return editor;
}
