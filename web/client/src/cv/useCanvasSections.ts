import React, { useCallback } from 'react';
import type { Editor } from '@tiptap/react';
import { Fragment, type Node as PMNode } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';
import type { Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { findSection } from './canvasKeys';
import { itemNode } from './canvasItem';
import { itemFrom, secFrom, type SecAttrs, sys } from './canvasBase';
import { mountedEditorView } from './editorView';


const groupOfSid = (sid: string): string => (sid.startsWith('g:') ? 'global' : sid.startsWith('t:') ? 'topics' : sid.slice(0, sid.lastIndexOf(':')));

/**
 * 记忆画布里节和组的开合（从 MemoryCanvas.tsx 搬出来，T1171）：收起的节把条目挪进 parked、打开时放回；文档里还没有的节照数据补上。
 */
export function useCanvasSections({ edRef, groupsRef, poolRef, parked, order, updated, extra, setExtra, scope, sigOf }: {
  edRef: React.MutableRefObject<Editor | null>;
  groupsRef: React.MutableRefObject<V.CanvasGroup[]>;
  poolRef: React.MutableRefObject<Pool>;
  parked: React.MutableRefObject<Map<string, V.CanvasItem[]>>;
  order: string[];
  updated: Record<string, number>;
  extra: Record<string, string>;
  setExtra: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  scope: V.CanvasScope;
  sigOf: (g: string) => string;
}) {
  /* ---------- 节和组的开合 ---------- */
  const sectionModel = useCallback((sid: string): { g: V.CanvasGroup; s: V.CanvasSection; i: number } | null => {
    for (const g of groupsRef.current) {
      const i: number = g.sections.findIndex((s) => s.id === sid);
      if (i >= 0) return { g, s: g.sections[i], i };
    }
    return null;
  }, []);
  /** 文档里还没有这一节（刚有了条目的专项、话题的资料）：照数据补上这一节（和它的组） */
  const ensureSection = useCallback((tr: Transaction, sid: string, name = ''): boolean => {
    if (findSection(tr.doc, sid)) return true;
    let m = sectionModel(sid);
    if (!m && sid.startsWith('p:') && scope === 'all') {
      const pid: string = groupOfSid(sid).slice(2);
      const gs: V.CanvasGroup[] = V.buildCanvas(poolRef.current, order, updated, { ...extra, [pid]: name || poolRef.current.projects[pid] || '专项' });
      const g: V.CanvasGroup | undefined = gs.find((x) => x.key === `p:${pid}`);
      const i: number = g ? g.sections.findIndex((s) => s.id === sid) : -1;
      if (g && i >= 0) m = { g, s: g.sections[i], i };
      if (!poolRef.current.projects[pid]) setExtra((x) => ({ ...x, [pid]: name || '专项' }));
    }
    if (!m) return false;
    const { g } = m;
    const schema = tr.doc.type.schema;
    // 插在这一组里排在它前面、文档里已经有的最后一节后面；组不在就插在最后一个专项组后面（话题组在最后）
    let at = -1;
    for (let k = m.i - 1; k >= 0 && at < 0; k -= 1) {
      const f = findSection(tr.doc, g.sections[k].id);
      if (f) at = f.pos + f.node.nodeSize;
    }
    const make = (s: V.CanvasSection, first: boolean, lastOne: boolean): PMNode =>
      schema.nodes.memSection.create({ sid: s.id, group: g.key, gkind: g.kind, kind: s.kind, place: s.place, said: s.said, title: s.title, hint: s.hint, open: true, gopen: true,
        ghead: first ? g.title : '', last: lastOne, sig: sigOf(g.key) } satisfies SecAttrs, Fragment.empty);
    if (at >= 0) {
      tr.insert(at, make(m.s, false, true));
    } else {
      let end = 0;
      tr.doc.forEach((n: PMNode, off: number) => {
        const a: SecAttrs = secFrom(n);
        if (a.gkind !== 'topics' || g.kind === 'topics') end = off + n.nodeSize;
      });
      const nodes: PMNode[] = g.sections.map((s, k) => make(s, k === 0, k === g.sections.length - 1));
      tr.insert(end, nodes);
    }
    // 组里谁是第一节、最后一节重新标一遍
    const seen = new Map<string, number[]>();
    tr.doc.forEach((n: PMNode, off: number) => seen.set(secFrom(n).group, [...(seen.get(secFrom(n).group) ?? []), off]));
    for (const [grp, list] of seen) {
      list.forEach((off: number, k: number) => {
        const n: PMNode | null = tr.doc.nodeAt(off);
        if (!n) return;
        const a: SecAttrs = secFrom(n);
        const gt: string = groupsRef.current.find((x) => x.key === grp)?.title ?? (k === 0 ? a.ghead : '');
        const want = { ...a, ghead: k === 0 ? (a.ghead || gt) : '', last: k === list.length - 1 };
        if (want.ghead !== a.ghead || want.last !== a.last) tr.setNodeMarkup(off, undefined, want);
      });
    }
    return true;
  }, [extra, order, scope, sectionModel, sigOf, updated]);
  const setOpen = useCallback((tr: Transaction, sid: string, open: { s?: boolean; g?: boolean }): void => {
    const f = findSection(tr.doc, sid);
    if (!f) return;
    const a: SecAttrs = secFrom(f.node);
    const nextS: boolean = open.s ?? a.open;
    const nextG: boolean = open.g ?? a.gopen;
    const shown: boolean = a.open && a.gopen;
    const show: boolean = nextS && nextG;
    if (shown && !show) {
      const items: V.CanvasItem[] = [];
      f.node.forEach((n: PMNode) => void items.push(itemFrom(n)));
      parked.current.set(sid, [...items, ...(parked.current.get(sid) ?? [])]);
      tr.replaceWith(f.pos + 1, f.pos + 1 + f.node.content.size, Fragment.empty);
    } else if (!shown && show) {
      const items: V.CanvasItem[] = parked.current.get(sid) ?? [];
      parked.current.delete(sid);
      if (items.length) tr.insert(f.pos + 1 + f.node.content.size, items.map((it) => itemNode(tr.doc.type.schema, it)));
    }
    const g = findSection(tr.doc, sid);
    if (g) tr.setNodeMarkup(g.pos, undefined, { ...secFrom(g.node), open: nextS, gopen: nextG });
  }, []);
  const toggleGroup = useCallback((key: string, open?: boolean): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const tr: Transaction = sys(ed);
    const sids: string[] = [];
    let now = true;
    ed.state.doc.forEach((n: PMNode) => {
      const a: SecAttrs = secFrom(n);
      if (a.group === key) {
        sids.push(a.sid);
        now = a.gopen;
      }
    });
    const want: boolean = open ?? !now;
    if (want === now && open !== undefined) return;
    for (const sid of sids) setOpen(tr, sid, { g: want });
    view.dispatch(tr);
  }, [setOpen]);
  return { ensureSection, setOpen, toggleGroup };
}
