import React, { useCallback, useRef } from 'react';
import type { Editor } from '@tiptap/react';
import type { Node as PMNode } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';
import type { MemoryEntry } from '@shared/api.interface';
import type { Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { findItem, findSection, type Found } from './canvasKeys';
import { itemNode } from './canvasItem';
import { REFRESH, itemFrom, metaOf, secFrom, type ItemMeta, type SecAttrs, sys } from './canvasBase';
import { mountedEditorView } from './editorView';


/**
 * 记忆画布并快照（从 MemoryCanvas.tsx 搬出来，T1171）：后台新学的、别处改的按 mergePlan 并进来，不盖掉正在打的字，撞了就标出来。
 */
export function useCanvasMerge({ edRef, poolRef, server, outbox, baseline, parked, away, allItems, ensureSection, report, sigOf }: {
  edRef: React.MutableRefObject<Editor | null>;
  poolRef: React.MutableRefObject<Pool>;
  server: React.MutableRefObject<Map<string, MemoryEntry>>;
  outbox: React.MutableRefObject<Map<string, { sent: V.Sent; key: string; code: string }>>;
  baseline: React.MutableRefObject<Map<string, V.CanvasItem>>;
  parked: React.MutableRefObject<Map<string, V.CanvasItem[]>>;
  away: React.MutableRefObject<Set<string>>;
  allItems: () => { it: V.CanvasItem; sid: string }[];
  ensureSection: (tr: Transaction, sid: string, name?: string) => boolean;
  report: () => void;
  sigOf: (g: string) => string;
}) {
  /* ---------- 并快照 ---------- */
  const merge = useCallback((): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const p: Pool = poolRef.current;
    server.current = new Map(p.entries.map((e) => [e.key, e]));
    const items = allItems();
    // 存出去还没认回来、期间又删掉的行：服务端那条认出来就记进基线（不在页面上，下一次存就删掉它）
    const here = new Set<string>(items.map((x) => x.it.id));
    for (const id of [...outbox.current.keys()]) if (here.has(id) && !items.find((x) => x.it.id === id)?.it.sent) outbox.current.delete(id);
    const ghosts = [...outbox.current.entries()].filter(([id]) => !here.has(id));
    if (ghosts.length) {
      const onPage = new Set<string>(items.map((x) => x.it.key).filter(Boolean));
      const g = V.ghostPlan(ghosts.map(([, o]) => o), p.entries, onPage, p);
      for (const k of g.drop) baseline.current.delete(k);
      for (const it of g.set) baseline.current.set(it.key, it);
      for (const i of g.done) outbox.current.delete(ghosts[i][0]);
    }
    // 挪到画布外的：快照里已经没有了就不用再挡；还在（回音还没到）的不放回来
    for (const k of [...away.current]) if (!server.current.has(k)) away.current.delete(k);
    const patches: V.Patch[] = V.mergePlan(items.map((x) => x.it), baseline.current, p.entries, p).filter((pt) => pt.t !== 'insert' || !away.current.has(pt.item.key));
    const tr: Transaction = sys(ed);
    const composing: string = view.composing ? ((ed.state.selection.$head.parent.attrs.it as ItemMeta | null)?.id ?? '') : '';
    const schema = ed.schema;
    const setParked = (id: string, f: (it: V.CanvasItem) => V.CanvasItem | null): boolean => {
      for (const [sid, list] of parked.current) {
        const i: number = list.findIndex((x) => x.id === id);
        if (i < 0) continue;
        const next: V.CanvasItem | null = f(list[i]);
        const copy = [...list];
        if (next) copy[i] = next;
        else copy.splice(i, 1);
        parked.current.set(sid, copy);
        return true;
      }
      return false;
    };
    const putEnd = (sid: string, it: V.CanvasItem): void => {
      if (!ensureSection(tr, sid)) return;
      const f = findSection(tr.doc, sid);
      if (!f) return;
      const a: SecAttrs = secFrom(f.node);
      if (!a.open || !a.gopen) parked.current.set(sid, [...(parked.current.get(sid) ?? []), it]);
      else tr.insert(f.pos + 1 + f.node.content.size, itemNode(schema, it));
    };
    for (const pt of patches) {
      if (pt.t === 'insert') {
        putEnd(pt.section, pt.item);
        baseline.current.set(pt.item.key, pt.item);
        continue;
      }
      if (pt.id === composing && (pt.t === 'update' || pt.t === 'drop' || pt.t === 'remove')) continue; // 组字中：等打完再并
      const f: Found | null = findItem(tr.doc, pt.id);
      const cur: V.CanvasItem | null = f ? itemFrom(f.node) : (() => {
        for (const list of parked.current.values()) for (const x of list) if (x.id === pt.id) return x;
        return null;
      })();
      if (!cur) continue;
      if (pt.t === 'update') {
        baseline.current.set(pt.item.key, pt.item);
        if (f && f.sec.sid !== pt.section) {
          tr.delete(f.pos, f.pos + f.node.nodeSize);
          putEnd(pt.section, pt.item);
        } else if (f) {
          tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(schema, pt.item));
        } else if (!setParked(pt.id, () => pt.item)) putEnd(pt.section, pt.item);
      } else if (pt.t === 'remove' || pt.t === 'drop') {
        if (cur.key) baseline.current.delete(cur.key);
        if (f) tr.delete(f.pos, f.pos + f.node.nodeSize);
        else setParked(pt.id, () => null);
      } else if (pt.t === 'bind') {
        if (cur.key && cur.key !== pt.item.key) baseline.current.delete(cur.key);
        baseline.current.set(pt.item.key, { ...pt.item, text: pt.item.base });
        const next: V.CanvasItem = { ...pt.item, text: cur.text };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(next) });
        else setParked(pt.id, () => next);
      } else if (pt.t === 'conflict') {
        const next: V.CanvasItem = { ...cur, conflict: pt.kind, theirs: pt.theirs };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(next) });
        else setParked(pt.id, () => next);
      } else if (pt.t === 'unbind') {
        if (cur.key) baseline.current.delete(cur.key);
        const blank: V.CanvasItem = { ...V.blankItem({ kind: cur.kind, place: cur.place }), id: cur.id, text: cur.text };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(blank) });
        else setParked(pt.id, () => blank);
      }
    }
    const onPage = new Set<string>(allItems().map((x) => x.it.key).filter(Boolean));
    for (const k of V.goneKeys(baseline.current, p.entries)) if (!onPage.has(k)) baseline.current.delete(k);
    // 组的已收起、条数变了：那一组的节重画
    tr.doc.forEach((n: PMNode, off: number) => {
      const a: SecAttrs = secFrom(n);
      const sig: string = sigOf(a.group);
      if (sig !== a.sig) tr.setNodeMarkup(off, undefined, { ...a, sig });
    });
    if (tr.docChanged || patches.length) view.dispatch(tr.setMeta(REFRESH, true));
    report();
  }, [allItems, ensureSection, report, sigOf]);
  const mergeRef = useRef(merge);
  mergeRef.current = merge;
  return { merge, mergeRef };
}
