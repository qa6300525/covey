import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { EditorContent, type Editor } from '@tiptap/react';
import type { Node as PMNode } from '@tiptap/pm/model';
import { TextSelection, type Transaction } from '@tiptap/pm/state';
import type { MemoryEntry, MemoryIndex } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import type { OpResult } from './sendOp';
import { restoreOp, undoOp, type Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { eachItem, findItem, findSection, type Found } from './canvasKeys';
import { itemNode } from './canvasItem';
import { itemFrom, metaOf, secFrom, type CanvasBus, type ItemMeta, type SecAttrs, sys } from './canvasBase';
import './memorycanvas.css';

/* 记忆画布（T1000，方案 A）：设置里「记忆 → 规矩与资料」整页是一篇文档（B3 起按页面范围画：设置里 scope='global' 画全局和话题，
   专项页「记忆」页签 scope='p:<专项>' 只画那个专项；挪到画布外的去处单独存一处、从画布上拿掉、给一个能撤销的提示）。点哪改哪、回车新加、退格删空、跨条选删、粘贴拆条、拖把手换节
   （必带 ↔ 按需 ↔ 专项）、⌘Z；停笔约 1.2 秒或失焦自动存（组字中、超字数的不存），⌘S 立即存，一次存成一个 memory_edit batch
   （Covey 先全量校验、逐条乐观锁，一处不行整批不存；整批一个撤销码）。后台新学的、别处改的并进来不盖掉正在打的字，撞了就标出来让你选。
   纯函数在 memoryCanvas.ts，编辑器零件在 canvasBase.ts、canvasItem.ts、canvasSection.ts、canvasKeys.ts。 */

type SavePhase = 'idle' | 'dirty' | 'saving' | 'saved' | 'failed';
export interface SaveState {
  phase: SavePhase;
  /** 状态条上的一句 */
  text: string;
  changed: number;
  /** 能点「保存」（有能发的改动） */
  canSave: boolean;
  /** 能点「撤销」（刚存的那一批） */
  canUndo: boolean;
}
export interface CanvasHandle {
  /** 滚到短码那一条并短暂高亮（收着的节、组先打开）；不在画布上返回 false */
  reveal: (code: string) => boolean;
  /** 在这一组（global、p:<专项>、topics）或这一节末尾新起一行，光标落过去 */
  addLine: (where?: string) => void;
  openGroup: (key: string) => void;
  save: () => void;
  revert: () => void;
  undo: () => void;
}
interface Props {
  pool: Pool;
  /** 有的记忆键新版本还在路上、pool 里是上一版：先不并（不然刚记的会被当成别处删了） */
  stale?: boolean;
  index: MemoryIndex;
  order: string[];
  updated: Record<string, number>;
  /** 搜索时画布藏起来（不卸掉：没存的字和 ⌘Z 都还在） */
  hidden: boolean;
  onState: (s: SaveState) => void;
  /** 画哪些（B3）：global 设置里的「记忆」、p:<专项> 专项页的「记忆」页签；不给是旧的全部摊开 */
  scope?: V.CanvasScope;
  /** 「挪到别的专项…」「挪进专项…」还能挪去的专项（快照里的，还没有记忆的也算）：index.scopes 里没有的补上 */
  projects?: { key: string; title: string }[];
}
const ruleSid = (where: string): string => (where === 'global' ? 'g:rule' : where === 'topics' ? 't:rule' : where.startsWith('p:') && where.split(':').length === 2 ? `${where}:rule` : where);

import { failWords, useCanvasSave } from './useCanvasSave';
import { useCanvasSections } from './useCanvasSections';
import { mountedEditorView } from './editorView';
import { useCanvasMerge } from './useCanvasMerge';
import { useCanvasDrag } from './useCanvasDrag';
import { useCanvasEditor } from './useCanvasEditor';
import { CanvasMoveMenu } from './CanvasMoveMenu';

export const MemoryCanvas = forwardRef<CanvasHandle, Props>(({ pool: whole, stale = false, index, order, updated, hidden, onState, scope = 'all', projects }, ref) => {
  const navigate = useNavigate();
  const limit: number = V.limitOf(index);
  const max: number = V.batchMax(index);
  const [extra, setExtra] = useState<Record<string, string>>({});
  // 画布只看这个范围的条目：并快照、比改动都按它（范围外的条目既不画，也不会被当成在页面上删掉了）
  const pool: Pool = useMemo(() => V.scopePool(whole, scope), [whole, scope]);
  const groups: V.CanvasGroup[] = useMemo(() => V.buildCanvas(pool, order, updated, extra, scope), [pool, order, updated, extra, scope]);
  const groupsRef = useRef<V.CanvasGroup[]>(groups);
  groupsRef.current = groups;
  const poolRef = useRef<Pool>(pool);
  poolRef.current = pool;
  const baseline = useRef<Map<string, V.CanvasItem>>(new Map());
  const parked = useRef<Map<string, V.CanvasItem[]>>(new Map());
  const server = useRef<Map<string, MemoryEntry>>(new Map());
  const edRef = useRef<Editor | null>(null);
  /** 挪到画布外、还没在快照里见到它离开的条目 key：期间的快照里它还在，不放回来 */
  const away = useRef<Set<string>>(new Set());

  /* ---------- 页面交给编辑器的 ---------- */
  const sigOf = useCallback((g: string): string => {
    const grp: V.CanvasGroup | undefined = groupsRef.current.find((x) => x.key === g);
    return grp ? JSON.stringify([grp.shelf.map((e) => e.key + e.rev), V.groupCount(grp), grp.title]) : '';
  }, []);
  const bus = useRef<CanvasBus>({
    limit, baseline: baseline.current, parked: parked.current,
    shelf: () => [], groupCount: () => 0, act: () => undefined, section: () => undefined, restore: () => undefined, navigate: () => undefined,
  });

  /* ---------- 读画布：文档里的、收着的节里的 ---------- */
  const allItems = useCallback((): { it: V.CanvasItem; sid: string }[] => {
    const ed: Editor | null = edRef.current;
    const out: { it: V.CanvasItem; sid: string }[] = [];
    if (ed) eachItem(ed.state.doc, (x: Found) => void out.push({ it: itemFrom(x.node), sid: x.sec.sid }));
    for (const [sid, items] of parked.current) for (const it of items) out.push({ it, sid });
    return out;
  }, []);
  const diffNow = useCallback((): V.Diff => V.diff(allItems().map((x) => x.it), baseline.current, limit), [allItems, limit]);

  /* ---------- 改属性（存出去的标记、冲突）：不进 ⌘Z ---------- */
  const patchItems = useCallback((f: (it: V.CanvasItem, sid: string) => V.CanvasItem | null): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const tr: Transaction = sys(ed);
    eachItem(ed.state.doc, (x: Found) => {
      const it: V.CanvasItem = itemFrom(x.node);
      const next: V.CanvasItem | null = f(it, x.sec.sid);
      if (next) tr.setNodeMarkup(x.pos, undefined, { it: metaOf(next) });
    });
    for (const [sid, items] of parked.current) parked.current.set(sid, items.map((it) => f(it, sid) ?? it));
    if (tr.docChanged) view.dispatch(tr);
  }, []);

  const { report, refresh, post, schedule, saveRef, last, failed, timer, outbox } = useCanvasSave({
    edRef, baseline, server, max, onState, hidden, allItems, diffNow, patchItems,
  });
  const { ensureSection, setOpen, toggleGroup } = useCanvasSections({ edRef, groupsRef, poolRef, parked, order, updated, extra, setExtra, scope, sigOf });
  const { merge, mergeRef } = useCanvasMerge({ edRef, poolRef, server, outbox, baseline, parked, away, allItems, ensureSection, report, sigOf });
  const { menu, setMenu, flash, moveTo } = useCanvasDrag({ edRef, baseline, parked, away, limit, max, post, report, ensureSection, setOpen, mergeRef });

  const act = useCallback((id: string, what: string, el: HTMLElement): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const f: Found | null = findItem(ed.state.doc, id);
    if (!f) return;
    const it: V.CanvasItem = itemFrom(f.node);
    if (what === 'del') {
      view.dispatch(ed.state.tr.delete(f.pos, f.pos + f.node.nodeSize));
      return;
    }
    if (what === 'move') {
      const r: DOMRect = el.getBoundingClientRect();
      setMenu({ id, x: r.left, y: r.bottom + 4 });
      return;
    }
    if (what === 'confirm') {
      view.dispatch(ed.state.tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...it, confirm: true }) }));
      return;
    }
    const e: MemoryEntry | undefined = server.current.get(it.key);
    const tr: Transaction = sys(ed);
    if (what === 'mine' && e) {
      // 用我的：基线换成那边现在的样子，字留着，存的时候带新的版本覆盖过去
      const fresh: V.CanvasItem = V.itemOf(e, poolRef.current);
      baseline.current.set(it.key, fresh);
      tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...it, rev: fresh.rev, conflict: undefined, theirs: undefined }) });
    } else if (what === 'theirs' && e) {
      const fresh: V.CanvasItem = { ...V.itemOf(e, poolRef.current), id: it.id };
      baseline.current.set(it.key, fresh);
      tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(ed.schema, fresh));
    } else if (what === 'keepnew') {
      baseline.current.delete(it.key);
      tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...V.blankItem({ kind: it.kind, place: it.place }), id: it.id, text: it.text }) });
    } else if (what === 'drop') {
      baseline.current.delete(it.key);
      tr.delete(f.pos, f.pos + f.node.nodeSize);
    } else return;
    view.dispatch(tr);
    report();
    schedule();
  }, [report, schedule]);
  const addLine = useCallback((where = 'global'): void => {
    const ed: Editor | null = edRef.current;
    const view = mountedEditorView(ed);
    if (!ed || !view) return;
    const sid: string = ruleSid(where);
    const pre: Transaction = sys(ed);
    if (!ensureSection(pre, sid)) return;
    setOpen(pre, sid, { s: true, g: true });
    if (pre.docChanged) view.dispatch(pre);
    const sec = findSection(ed.state.doc, sid);
    if (!sec) return;
    const a: SecAttrs = secFrom(sec.node);
    const lastItem: PMNode | null = sec.node.lastChild;
    if (a.place === null && !lastItem) {
      toast('话题一节还没有条目：在话题里说一句“以后……”就会记进来');
      return;
    }
    const end: number = sec.pos + 1 + sec.node.content.size;
    const tr: Transaction = ed.state.tr;
    if (lastItem && !lastItem.content.size && !(lastItem.attrs.it as ItemMeta | null)?.key) {
      tr.setSelection(TextSelection.create(tr.doc, end - 1));
    } else {
      const near: V.CanvasItem | null = lastItem ? itemFrom(lastItem) : null;
      tr.insert(end, itemNode(ed.schema, V.blankItem({ kind: a.kind, place: a.place }, near)));
      tr.setSelection(TextSelection.create(tr.doc, end + 1));
    }
    view.dispatch(tr.scrollIntoView());
    view.focus();
  }, [ensureSection, setOpen]);
  const restore = useCallback((key: string, el: HTMLElement): void => {
    const e: MemoryEntry | undefined = server.current.get(key) ?? poolRef.current.entries.find((x) => x.key === key);
    if (!e) return;
    (el as HTMLButtonElement).disabled = true;
    void post(restoreOp(e), newOpId()).then((r: OpResult) => {
      if (r.phase === 'done') toast.success(r.message || '已放回');
      else {
        (el as HTMLButtonElement).disabled = false;
        toast.error(`没放回：${failWords(r)}`);
      }
    });
  }, [post]);
  bus.current = {
    limit, baseline: baseline.current, parked: parked.current,
    shelf: (g: string) => groupsRef.current.find((x) => x.key === g)?.shelf ?? [],
    groupCount: (g: string) => {
      const grp = groupsRef.current.find((x) => x.key === g);
      return grp ? V.groupCount(grp) : 0;
    },
    act,
    section: (sid: string, what: 'toggle' | 'add' | 'group') => {
      const ed: Editor | null = edRef.current;
      const view = mountedEditorView(ed);
      if (!ed || !view) return;
      if (what === 'group') {
        const f = findSection(ed.state.doc, sid);
        if (f) toggleGroup(secFrom(f.node).group);
        return;
      }
      if (what === 'add') return addLine(sid);
      const tr: Transaction = sys(ed);
      const f = findSection(ed.state.doc, sid);
      if (!f) return;
      setOpen(tr, sid, { s: !secFrom(f.node).open });
      view.dispatch(tr);
    },
    restore,
    navigate: (to: string) => navigate(to),
  };

  /* ---------- 编辑器 ---------- */
  const editor: Editor | null = useCanvasEditor({ groups, pool, baseline, parked, server, sigOf, bus, edRef, report, schedule, saveRef, failed, timer });
  // 新快照：并进来（第一次画已经是它了）
  // 页面每画一次 pool 都是新的：按条目和名字的签名判断有没有变
  const poolSig: string = useMemo(() => JSON.stringify([pool.entries.map((e) => `${e.key}:${e.rev}:${e.status}`), pool.projects, Object.keys(pool.topics).length]), [pool]);
  const firstSig = useRef<string>(poolSig);
  useEffect(() => {
    if (stale || poolSig === firstSig.current) return;
    firstSig.current = poolSig;
    merge();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poolSig, stale]);

  /* ---------- 对外 ---------- */
  useImperativeHandle(ref, () => ({
    reveal: (code: string): boolean => {
      const ed: Editor | null = edRef.current;
      const view = mountedEditorView(ed);
      if (!ed || !view || !code) return false;
      const c: string = code.toUpperCase();
      let id = '';
      eachItem(ed.state.doc, (x: Found) => {
        const m = x.node.attrs.it as ItemMeta | null;
        if (m?.code.toUpperCase() === c) {
          id = m.id;
          return true;
        }
        return false;
      });
      if (!id) {
        for (const [sid, list] of parked.current) {
          const hit: V.CanvasItem | undefined = list.find((x) => x.code.toUpperCase() === c);
          if (!hit) continue;
          const tr: Transaction = sys(ed);
          setOpen(tr, sid, { s: true, g: true });
          view.dispatch(tr);
          id = hit.id;
          break;
        }
      }
      if (!id) return false;
      flash(id);
      return true;
    },
    addLine,
    openGroup: (key: string) => toggleGroup(key, true),
    save: () => void saveRef.current(true),
    revert: () => {
      // 还原成 Covey 现在的样子：一步（⌘Z 能把你改的找回来）
      const ed: Editor | null = edRef.current;
      const view = mountedEditorView(ed);
      if (!ed || !view) return;
      const tr: Transaction = ed.state.tr;
      const keep = new Set<string>();
      const dirty: { id: string; it: V.CanvasItem }[] = [];
      eachItem(ed.state.doc, (x: Found) => {
        const it: V.CanvasItem = itemFrom(x.node);
        if (it.key) keep.add(it.key);
        if (!it.sent && V.dirtyOf(it, it.key ? baseline.current.get(it.key) : undefined)) dirty.push({ id: it.id, it });
      });
      for (const { id, it } of dirty) {
        const f: Found | null = findItem(tr.doc, id);
        if (!f) continue;
        const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
        if (!b) {
          if (V.clean(it.text) || !it.key) tr.delete(f.pos, f.pos + f.node.nodeSize);
          continue;
        }
        const back: V.CanvasItem = { ...b, id: it.id, text: b.base, kind: b.bkind || it.kind, place: V.placeFromKey(b.bplace) ?? it.place, confirm: undefined, conflict: undefined, theirs: undefined };
        const sid: string = V.sectionOf({ scope: back.place.scope, project_key: back.place.project_key, kind: back.kind, said: back.said });
        if (f.sec.sid === sid) tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(ed.schema, back));
        else {
          tr.delete(f.pos, f.pos + f.node.nodeSize);
          const s = findSection(tr.doc, sid);
          if (s) tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, back));
        }
      }
      for (const [k, b] of baseline.current) {
        if (keep.has(k) || b.sent || [...parked.current.values()].some((l) => l.some((x) => x.key === k))) continue;
        const back: V.CanvasItem = { ...b, text: b.base };
        const sid: string = V.sectionOf({ scope: back.place.scope, project_key: back.place.project_key, kind: back.bkind || back.kind, said: back.said });
        const s = findSection(tr.doc, sid);
        if (s && secFrom(s.node).open && secFrom(s.node).gopen) tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, back));
      }
      for (const [sid, list] of parked.current) {
        parked.current.set(sid, list.flatMap((it) => {
          const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
          if (!b) return V.clean(it.text) ? [] : [it];
          return [{ ...it, text: b.base, kind: b.bkind || it.kind, confirm: undefined, conflict: undefined, theirs: undefined }];
        }));
      }
      failed.current = '';
      if (tr.docChanged) view.dispatch(tr);
      report();
    },
    undo: () => {
      const l = last.current;
      if (!l) return;
      last.current = null;
      onState({ phase: 'saving', text: '撤销中…', changed: 0, canSave: false, canUndo: false });
      void (async () => {
        let message = '';
        for (const t of [...l.tokens].reverse()) {
          const r: OpResult = await post(undoOp(t), newOpId());
          if (r.phase !== 'done') {
            toast.error(`没撤销成：${failWords(r)}`);
            break;
          }
          message = r.message;
        }
        if (message) toast.success(message);
        report();
      })();
    },
  }), [addLine, flash, onState, post, report, setOpen, toggleGroup]);

  return (
    <div className={`mcv${hidden ? ' hide' : ''}`} data-testid="memory-canvas-box">
      <EditorContent editor={editor} />
      <CanvasMoveMenu menu={menu} setMenu={setMenu} editor={editor} groups={groups} index={index} projects={projects} pool={pool} scope={scope} moveTo={moveTo} />
    </div>
  );
});
MemoryCanvas.displayName = 'MemoryCanvas';
