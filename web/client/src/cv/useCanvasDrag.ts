import React, { useCallback, useState } from 'react';
import { toast } from 'sonner';
import type { Editor } from '@tiptap/react';
import type { Transaction } from '@tiptap/pm/state';
import type { MemoryEditPayloadV43 } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import type { OpResult } from './sendOp';
import { undoOp } from './memoryCenter';
import * as V from './memoryCanvas';
import { findItem, findSection, type Found } from './canvasKeys';
import { itemNode } from './canvasItem';
import { REFRESH, itemFrom, secFrom, type SecAttrs, sys } from './canvasBase';
import { failWords, SENT_STALE_MS } from './useCanvasSave';
import { scrollBehavior } from './scrollMotion';
import { mountedEditorView } from './editorView';


export interface Menu {
  id: string;
  x: number;
  y: number;
  /** 打开的是二级菜单（挪到别的专项…） */
  sub?: boolean;
}

/**
 * 记忆画布里把一条挪走（从 MemoryCanvas.tsx 搬出来，T1171）：拖行首把手和「挪到…」菜单换一节（必带 ↔ 按需 ↔ 专项），
 * 挪到画布外（提到全局、挪到别的专项、挪进专项）单独存一处、给一个能撤销的提示；挪完闪一下那一条。
 */
export function useCanvasDrag({ edRef, baseline, parked, away, limit, max, post, report, ensureSection, setOpen, mergeRef }: {
  edRef: React.MutableRefObject<Editor | null>;
  baseline: React.MutableRefObject<Map<string, V.CanvasItem>>;
  parked: React.MutableRefObject<Map<string, V.CanvasItem[]>>;
  away: React.MutableRefObject<Set<string>>;
  limit: number;
  max: number;
  post: (payload: MemoryEditPayloadV43, op: string) => Promise<OpResult>;
  report: () => void;
  ensureSection: (tr: Transaction, sid: string, name?: string) => boolean;
  setOpen: (tr: Transaction, sid: string, open: { s?: boolean; g?: boolean }) => void;
  mergeRef: React.MutableRefObject<() => void>;
}) {
  const [menu, setMenu] = useState<Menu | null>(null);
  /* ---------- 一条上的操作 ---------- */
  const flash = useCallback((id: string): void => {
    const ed: Editor | null = edRef.current;
    if (!mountedEditorView(ed)) return;
    window.requestAnimationFrame(() => {
      const liveEd: Editor | null = edRef.current;
      const view = mountedEditorView(liveEd);
      if (!liveEd || !view) return;
      const f: Found | null = findItem(liveEd.state.doc, id);
      const dom = f ? (view.nodeDOM(f.pos) as HTMLElement | null) : null;
      if (!dom) return;
      dom.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
      dom.classList.add('flash');
      window.setTimeout(() => dom.classList.remove('flash'), 2200);
    });
  }, []);
  /** 放回一节末尾（收着的节放进 parked）：挪走没成时用 */
  const putBack = useCallback((sid: string, it: V.CanvasItem): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const tr: Transaction = sys(ed);
    const s = findSection(tr.doc, sid);
    if (!s) return;
    const a: SecAttrs = secFrom(s.node);
    if (!a.open || !a.gopen) parked.current.set(sid, [...(parked.current.get(sid) ?? []), it]);
    else tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, it));
    view.dispatch(tr.setMeta(REFRESH, true));
  }, []);
  /** 挪到画布外（提到全局、挪到别的专项、挪进专项）：这一处单独存（和画布上别的改动分开），先从画布上拿掉；存成了给一个能撤销的提示，
   *  没成就放回原来那一节 */
  const awayMove = useCallback(async (id: string, dest: V.Dest): Promise<void> => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const f: Found | null = findItem(ed.state.doc, id);
    if (!f) return;
    const it: V.CanvasItem = itemFrom(f.node);
    const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
    const d: V.Diff = V.awayPlan(it, b, dest, limit);
    if (d.blocked.length) {
      toast(V.BLOCK_WORDS[d.blocked[0].why]);
      return;
    }
    const sid: string = f.sec.sid;
    view.dispatch(sys(ed).delete(f.pos, f.pos + f.node.nodeSize).setMeta(REFRESH, true));
    if (it.key) {
      baseline.current.delete(it.key);
      away.current.add(it.key);
    }
    report();
    if (!d.ops.length) return; // 还没写字的空行：拿掉就完
    const where: string = V.awayWord(dest);
    const tokens: string[] = [];
    let phase: OpResult['phase'] = 'done';
    let message = '';
    if (max) {
      const op: string = newOpId();
      const r: OpResult = await post(V.batchOp(d.ops), op);
      phase = r.phase;
      message = failWords(r);
      if (r.phase === 'done') tokens.push(V.tokenOf(op));
    } else {
      // compat(记忆画布逐条发，L7)：旧 Covey 的 memory:index 没带 limits.batch 时一条条发 memory_edit（serialOps）；retire when 在用的 Covey 的 memory:index 都带 limits.batch（版本握手），再预告一个版本后删
      for (const p of V.serialOps(d.ops)) {
        const sub: string = newOpId();
        const r: OpResult = await post(p, sub);
        if (r.phase !== 'done') {
          phase = r.phase;
          message = failWords(r);
          break;
        }
        tokens.push(V.tokenOf(sub));
      }
    }
    if (phase === 'timeout') {
      // 还在发件箱里：先不放回；一分钟后还没见它离开就不再挡（那时快照里还有它就照常并回来）
      toast(message);
      window.setTimeout(() => {
        if (it.key) away.current.delete(it.key);
        mergeRef.current();
      }, SENT_STALE_MS);
      return;
    }
    if (phase !== 'done') {
      if (it.key) {
        away.current.delete(it.key);
        if (b) baseline.current.set(it.key, b);
      }
      putBack(sid, it);
      report();
      toast.error(`没挪成：${message}`);
      return;
    }
    const undo = (): void => {
      if (it.key) away.current.delete(it.key);
      void (async () => {
        for (const t of [...tokens].reverse()) {
          const r: OpResult = await post(undoOp(t), newOpId());
          if (r.phase !== 'done') {
            toast.error(`没撤销成：${failWords(r)}`);
            return;
          }
        }
        toast.success('已撤销，放回原处了');
      })();
    };
    toast.success(`已挪到${where}`, tokens.length ? { action: { label: '撤销', onClick: undo }, duration: 8000 } : undefined);
  }, [limit, max, post, putBack, report]);
  const moveTo = useCallback((id: string, dest: V.Dest): void => {
    if (dest.away) {
      void awayMove(id, dest);
      return;
    }
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const pre: Transaction = sys(ed);
    const name: string = /专项「(.+?)」/u.exec(dest.label)?.[1] ?? '';
    ensureSection(pre, dest.section, name);
    setOpen(pre, dest.section, { s: true, g: true });
    if (pre.docChanged) view.dispatch(pre);
    const f: Found | null = findItem(ed.state.doc, id);
    const target = findSection(ed.state.doc, dest.section);
    if (!f || !target) return;
    if (f.sec.sid === dest.section && (!dest.place || V.placeKey(dest.place) === V.placeKey(itemFrom(f.node).place))) return;
    const it: V.CanvasItem = { ...itemFrom(f.node), ...(dest.place ? { place: dest.place } : {}) };
    const tr: Transaction = ed.state.tr;
    tr.delete(f.pos, f.pos + f.node.nodeSize);
    const t2 = findSection(tr.doc, dest.section);
    if (!t2) return;
    tr.insert(t2.pos + 1 + t2.node.content.size, itemNode(ed.schema, it));
    view.dispatch(tr);
    flash(id);
  }, [awayMove, ensureSection, flash, setOpen]);
  return { menu, setMenu, flash, moveTo };
}
