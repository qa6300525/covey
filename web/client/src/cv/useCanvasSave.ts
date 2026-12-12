import React, { useCallback, useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { Editor } from '@tiptap/react';
import type { MemoryEditPayloadV43, MemoryEntry } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import * as V from './memoryCanvas';
import { REFRESH } from './canvasBase';
import { mountedEditorView } from './editorView';
import type { SaveState } from './MemoryCanvas.tsx';


const AUTOSAVE_MS = 1200;
const SAVED_MS = 5000;
export const SENT_STALE_MS = 60_000;
export const failWords = (r: OpResult): string => opWords(r.phase === 'timeout' ? 'timeout' : r.phase, r.message);

/**
 * 记忆画布的存（从 MemoryCanvas.tsx 搬出来，T1171）：状态条上的那一句，停笔约 1.2 秒或失焦自动存、⌘S 立即存，
 * 一次存成一个 memory_edit batch（旧 Covey 一条条发），存出去的行打上标记；很久没回音的不再等；离开页面、卸掉画布前没存的照样发出去。
 */
export function useCanvasSave({ edRef, baseline, server, max, onState, hidden, allItems, diffNow, patchItems }: {
  edRef: React.MutableRefObject<Editor | null>;
  baseline: React.MutableRefObject<Map<string, V.CanvasItem>>;
  server: React.MutableRefObject<Map<string, MemoryEntry>>;
  max: number;
  onState: (s: SaveState) => void;
  hidden: boolean;
  allItems: () => { it: V.CanvasItem; sid: string }[];
  diffNow: () => V.Diff;
  patchItems: (f: (it: V.CanvasItem, sid: string) => V.CanvasItem | null) => void;
}) {
  const qc = useQueryClient();
  const inflight = useRef<{ op: string; again: boolean } | null>(null);
  const last = useRef<{ tokens: string[]; at: number; message: string } | null>(null);
  const failed = useRef<string>('');
  const timer = useRef<number>(0);
  const savedTimer = useRef<number>(0);
  const lastOps = useRef<MemoryEditPayloadV43 | null>(null);
  /** 存出去、还没认回来的行（item id → 那一次存的样子）：期间在页面上删掉了，认回来时照样删（ghostPlan） */
  const outbox = useRef<Map<string, { sent: V.Sent; key: string; code: string }>>(new Map());
  const reported = useRef<string>('');

  /* ---------- 状态条 ---------- */
  const report = useCallback((): void => {
    const d: V.Diff = diffNow();
    lastOps.current = d.ops.length ? V.batchOp(V.take(d, max || V.BIG_DELETE * 10).ops) : null;
    const saving: boolean = !!inflight.current;
    const recent = last.current && Date.now() - last.current.at < SAVED_MS ? last.current : null;
    let s: SaveState;
    if (saving) s = { phase: 'saving', text: '保存中…', changed: d.changed, canSave: false, canUndo: false };
    else if (failed.current && d.changed) s = { phase: 'failed', text: `没存上：${failed.current}`, changed: d.changed, canSave: d.ops.length > 0, canUndo: false };
    else if (d.changed) {
      const why: string = d.blocked.length ? ` · ${V.BLOCK_WORDS[d.blocked[0].why]}` : '';
      s = { phase: 'dirty', text: `${V.unsavedWords(d)}${why}`, changed: d.changed, canSave: d.ops.length > 0, canUndo: false };
    } else if (recent) s = { phase: 'saved', text: recent.message || '已保存', changed: 0, canSave: false, canUndo: true };
    else s = { phase: 'idle', text: '', changed: 0, canSave: false, canUndo: false };
    const sig: string = JSON.stringify(s);
    if (sig === reported.current) return;
    reported.current = sig;
    onState(s);
  }, [diffNow, max, onState]);
  const refresh = useCallback((): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (ed && view) view.dispatch(ed.state.tr.setMeta(REFRESH, true).setMeta('addToHistory', false));
    report();
  }, [report]);

  /* ---------- 存 ---------- */
  const markSent = useCallback((ids: string[], ops: V.Diff['ops'], op: string): void => {
    const byId = new Map<string, number>(ids.map((id, i) => [id, i]));
    const stamp = (it: V.CanvasItem): V.CanvasItem | null => {
      const i: number | undefined = byId.get(it.id);
      if (i === undefined) return null;
      const sent: V.Sent = { op, action: ops[i].action, text: V.clean(it.text), kind: it.kind, place: V.placeKey(it.place), at: Date.now() };
      outbox.current.set(it.id, { sent, key: it.key, code: it.code });
      return { ...it, sent };
    };
    patchItems(stamp);
    ops.forEach((o, i) => {
      if (o.action !== 'void' || !o.key) return;
      const b: V.CanvasItem | undefined = baseline.current.get(o.key);
      if (b && b.id === ids[i]) baseline.current.set(o.key, { ...b, sent: { op, action: 'void', text: '', kind: b.kind, place: b.bplace, at: Date.now() } });
    });
  }, [patchItems]);
  const clearSent = useCallback((op: string | null): void => {
    for (const [id, o] of outbox.current) if (!op || o.sent.op === op) outbox.current.delete(id);
    patchItems((it) => (it.sent && (!op || it.sent.op === op) ? { ...it, sent: undefined } : null));
    for (const [k, b] of baseline.current) if (b.sent && (!op || b.sent.op === op)) baseline.current.set(k, { ...b, sent: undefined });
  }, [patchItems]);
  const post = useCallback(async (payload: MemoryEditPayloadV43, op: string): Promise<OpResult> => {
    const r: OpResult = await sendOp({ op_id: op, kind: 'memory_edit', payload: payload as unknown as Record<string, unknown> }, qc);
    if (r.settled) await r.settled;
    return r;
  }, [qc]);
  const markCode = useCallback((message: string): void => {
    const code: string = V.codeInWords(message);
    if (!code) return;
    patchItems((it) => (it.code === code && !it.conflict ? { ...it, conflict: 'changed', theirs: server.current.get(it.key) ? V.displayText(server.current.get(it.key) as MemoryEntry) : '' } : null));
  }, [patchItems]);

  const save = useCallback(async (manual: boolean): Promise<void> => {
    window.clearTimeout(timer.current);
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    if (inflight.current) {
      inflight.current.again = true;
      return;
    }
    if (view.composing) return;
    const d: V.Diff = diffNow();
    if (!d.ops.length) return report();
    if (!manual && d.voids >= V.BIG_DELETE) return report();
    const { ops, ids } = V.take(d, max || d.ops.length);
    const op: string = newOpId();
    inflight.current = { op, again: false };
    failed.current = '';
    markSent(ids, ops, op);
    report();
    let ok = true;
    let message = '';
    const tokens: string[] = [];
    if (max) {
      const r: OpResult = await post(V.batchOp(ops), op);
      ok = r.phase === 'done';
      message = ok ? r.message : failWords(r);
      if (ok) tokens.push(V.tokenOf(op));
      else if (r.phase === 'failed') markCode(r.message);
      if (r.phase === 'timeout') ok = true; // 还在发件箱里：等快照里见到回音（见到了就绑上），不重发
    } else {
      // 旧 Covey 没有 batch：一处一处发，哪一处没成就停下
      // compat(记忆画布逐条发，L7)：旧 Covey 的 memory:index 没带 limits.batch 时一条条发 memory_edit（serialOps）；retire when 在用的 Covey 的 memory:index 都带 limits.batch（版本握手），再预告一个版本后删
      for (const p of V.serialOps(ops)) {
        const sub: string = newOpId();
        const r: OpResult = await post(p, sub);
        if (r.phase !== 'done') {
          ok = false;
          message = failWords(r);
          break;
        }
        tokens.push(V.tokenOf(sub));
        message = r.message;
      }
      clearSent(op); // 一条条发的没有一个撤销码对得上：等快照按字并回来
    }
    if (ok) {
      if (tokens.length) {
        last.current = { tokens, at: Date.now(), message: message.startsWith('已') ? message : '已保存' };
        window.clearTimeout(savedTimer.current);
        savedTimer.current = window.setTimeout(() => report(), SAVED_MS + 50);
      }
    } else {
      clearSent(op);
      failed.current = message;
    }
    const again: boolean = inflight.current?.again ?? false;
    inflight.current = null;
    report();
    if (again || (ok && diffNow().ops.length)) timer.current = window.setTimeout(() => void save(false), 300);
  }, [clearSent, diffNow, markCode, markSent, max, post, report]);
  const schedule = useCallback((): void => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(false), AUTOSAVE_MS);
  }, [save]);
  const saveRef = useRef(save);
  saveRef.current = save;

  // 存出去很久没见到回音的：不再等（之后照常比改动；改的带着旧版本发出去会被 Covey 拦下，标成冲突）
  useEffect(() => {
    const t = window.setInterval(() => {
      const old: number = Date.now() - SENT_STALE_MS;
      let stale = false;
      for (const { it } of allItems()) if (it.sent && it.sent.at < old) stale = true;
      for (const b of baseline.current.values()) if (b.sent && b.sent.at < old) stale = true;
      for (const [id, o] of outbox.current) if (o.sent.at < old) outbox.current.delete(id);
      if (stale && !inflight.current) {
        patchItems((it) => (it.sent && it.sent.at < old ? { ...it, sent: undefined } : null));
        for (const [k, b] of baseline.current) if (b.sent && b.sent.at < old) baseline.current.set(k, { ...b, sent: undefined });
        refresh();
      }
    }, 15_000);
    return () => window.clearInterval(t);
  }, [allItems, patchItems, refresh]);
  // ⌘S / Ctrl+S 立即存；离开页面前有没存的：浏览器先问一句，同时把能存的发出去
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 's' && !hidden) {
        e.preventDefault();
        void saveRef.current(true);
      }
    };
    const leave = (e: BeforeUnloadEvent): void => {
      if (!lastOps.current && !inflight.current) return;
      void saveRef.current(true);
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('keydown', key);
    window.addEventListener('beforeunload', leave);
    return () => {
      window.removeEventListener('keydown', key);
      window.removeEventListener('beforeunload', leave);
    };
  }, [hidden]);
  // 切到设置的别的分类（卸掉画布）前：没存的照样发出去
  useEffect(() => () => {
    window.clearTimeout(timer.current);
    window.clearTimeout(savedTimer.current);
    const p: MemoryEditPayloadV43 | null = lastOps.current;
    if (p && !inflight.current) {
      if (max) void sendOp({ op_id: newOpId(), kind: 'memory_edit', payload: p as unknown as Record<string, unknown> }, qc);
      else for (const s of V.serialOps(p.ops ?? [])) void sendOp({ op_id: newOpId(), kind: 'memory_edit', payload: s as unknown as Record<string, unknown> }, qc);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    report();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return { report, refresh, post, save, schedule, saveRef, inflight, last, failed, timer, outbox };
}
