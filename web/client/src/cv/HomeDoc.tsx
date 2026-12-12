import React, { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { GripVertical, History, Lock, Plus } from 'lucide-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import { Extension, Node as TNode, type JSONContent } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { NodeSelection } from '@tiptap/pm/state';
import type { Node as PMNode } from '@tiptap/pm/model';
import type { HomeFiles, HomeFilesResponse, MemoryReviewItem, SettingsHomePage, SettingsOp, HomeFileSavePayload } from '@shared/api.interface';
import { fetchHomeFiles } from '@client/src/api/workbench';
import { HOME_FILES_KEY } from '@client/src/hooks/use-workbench';
import { Md } from './Md';
import type { Ctx } from './MemoryCenter.tsx';
import * as H from './homeDoc';
import { mountedEditorView } from './editorView';
import * as W from './workspace';
import { homeOp, failWords } from './homeOps';
import { SideBySide, HistoryPanel } from './HomeHistory';
import './editor-base.css';
import { EnvCard } from './EnvCard';

/* 工作空间里「主目录的 AGENTS.md」一块（B2，DESIGN 3.3）：顶上是 AGENTS.md 建议（待审核 type env），下面是整份文件的文档块编辑器。
   编辑器复用记忆画布的 TipTap 栈（StarterKit + Markdown）：标题、段落、列表、行内代码、代码块，悬停时左边出把手拖动整块，回车新起一块，
   停笔约 1.5 秒或失焦自动保存（⌘S 立即存）。没碰过的块原样写回（homeDoc.ts assemble），html 注释、表格这类原样当一块等宽源码。
   有标准段（标记恰好一对）时标准段折成一张带锁的虚线卡（只读「展开看」），下面只改「自己的约定」、只发 own，标记坏不了；没有标准段的
   接管主目录整份可改、发 text。每次保存带打开时的 sha（home_file_save 的 base_sha），终端里改过就不写：三选一（看对比 / 改用磁盘上的版本 /
   在磁盘版基础上合并）。「历史」列最近 30 份快照，按需读全文对比（home_snapshot_peek，v55），「换回这一版」走 home_file_restore。 */

const SAVE_MS = 1500;
const MAX_BYTES = 64 * 1024;
const POLL_MS = 10000;

/** 主目录文件条目：工作空间开着时每 10 秒取一次（终端里改了、网页别处写了都看得到）；Covey 只在内容哈希变了才推 */
export function useHomeFilesLive(on: boolean) {
  return useQuery<HomeFilesResponse | null>({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, enabled: on, refetchInterval: POLL_MS, staleTime: 2000, retry: 1 });
}

/* ---------- 编辑器零件：块的来处（blk）和原样的源码块 ---------- */
const TOP_TYPES = ['paragraph', 'heading', 'bulletList', 'orderedList', 'taskList', 'codeBlock', 'blockquote', 'horizontalRule', 'mdRaw'];
/** 顶层每个节点记着它来自原文第几块（拆开、回车新起的跟着上一块；粘贴、新加的是 null）：拼回时没动的块用原文 */
const BlkAttr = Extension.create({
  name: 'homeDocBlk',
  addGlobalAttributes() {
    return [{ types: TOP_TYPES, attributes: { blk: { default: null, rendered: false, keepOnSplit: true } } }];
  },
});
/** 编辑器画不回原样的块（html 注释、表格、链接定义）：等宽的源码，原样改原样写 */
const MdRaw = TNode.create({
  name: 'mdRaw',
  group: 'block',
  content: 'text*',
  marks: '',
  code: true,
  defining: true,
  parseHTML() {
    return [{ tag: 'pre[data-md-raw]', preserveWhitespace: 'full' }];
  },
  renderHTML() {
    return ['pre', { 'data-md-raw': '', class: 'ws-raw', title: '原样保存的 Markdown 源码（表格、html 注释这类）' }, 0];
  },
  renderMarkdown: (node: JSONContent) => (node.content ?? []).map((c: JSONContent) => c.text ?? '').join(''),
});

interface Loaded { split: H.MdSplit; canon: string[] }
interface DocHandle {
  /** 编辑器里现在的全文（没动的块原样） */
  text: () => string;
  /** 换成这份字（不算改动） */
  load: (text: string) => void;
  /** 在末尾接几块 Markdown（「在磁盘版基础上合并」），算改动 */
  append: (md: string) => void;
  /** 末尾新起一节（## ） */
  addSection: () => void;
}

/** 文档块编辑器：value 只在 load 时进来；改了 onChange（全文），失焦 onBlur */
const DocEditor = forwardRef<DocHandle, { placeholder: string; editable: boolean; onChange: (text: string) => void; onBlur: () => void; onSave: () => void }>(
  ({ placeholder, editable, onChange, onBlur, onSave }, ref) => {
    const cb = useRef({ onChange, onBlur, onSave });
    cb.current = { onChange, onBlur, onSave };
    const loaded = useRef<Loaded | null>(null);
    const box = useRef<HTMLDivElement | null>(null);
    const [grip, setGrip] = useState<{ top: number; el: HTMLElement } | null>(null);
    const editor: Editor | null = useEditor({
      extensions: [
        StarterKit.configure({ link: false, underline: false }),
        TaskList,
        TaskItem.configure({ nested: true }),
        Markdown.configure({ indentation: { style: 'space', size: 2 } }),
        Placeholder.configure({ placeholder }),
        BlkAttr,
        MdRaw,
      ],
      editable,
      immediatelyRender: true,
      shouldRerenderOnTransaction: false,
      injectCSS: false, // 基础样式在 editor-base.css（base 层）：tiptap 自己插的那段没进层，会压过 .cv .ws-pm 的折行
      editorProps: {
        attributes: { class: 'ws-pm', 'aria-label': 'AGENTS.md', role: 'textbox', 'aria-multiline': 'true', spellcheck: 'false', 'data-testid': 'home-doc-editor' },
        handleKeyDown: (_v, e: KeyboardEvent): boolean => {
          if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
            e.preventDefault();
            cb.current.onSave();
            return true;
          }
          return false;
        },
      },
      onUpdate: ({ editor: ed }: { editor: Editor }) => {
        if (ed.isDestroyed) return;
        const view = mountedEditorView(ed);
        if (!view?.composing) cb.current.onChange(current(ed));
      },
      onBlur: () => cb.current.onBlur(),
    });
    useEffect(() => {
      editor?.setEditable(editable);
    }, [editor, editable]);
    /** 顶层节点按来处分组，每组按编辑器的写法出 Markdown（源码块原样） */
    const pieces = (ed: Editor): H.Piece[] => {
      const mm = ed.markdown;
      const out: H.Piece[] = [];
      let group: PMNode[] = [];
      let key = '';
      const flush = (): void => {
        if (!group.length) return;
        const raw: boolean = group[0].type.name === 'mdRaw';
        const md: string = raw ? group.map((n: PMNode) => n.textContent).join('\n')
          : mm ? H.lessEscapes(mm.serialize({ type: 'doc', content: group.map((n: PMNode) => n.toJSON() as JSONContent) })) : group.map((n: PMNode) => n.textContent).join('\n\n');
        const blk: unknown = group[0].attrs.blk;
        out.push({ blk: typeof blk === 'number' ? blk : null, md });
        group = [];
      };
      ed.state.doc.forEach((n: PMNode) => {
        const k = `${String(n.attrs.blk ?? 'new')}:${n.type.name === 'mdRaw' ? 'raw' : 'md'}`;
        if (k !== key || n.type.name === 'mdRaw' || n.attrs.blk === null || n.attrs.blk === undefined) flush();
        key = k;
        group.push(n);
      });
      flush();
      return out;
    };
    const current = (ed: Editor): string => {
      const l: Loaded | null = loaded.current;
      if (!l) return '';
      return H.assemble(l.split, pieces(ed), l.canon);
    };
    const load = useCallback((text: string): void => {
      if (!editor) return;
      const mm = editor.markdown;
      const lex = (s: string): H.MdToken[] => (mm ? (mm.instance.lexer(s) as unknown as H.MdToken[]) : H.roughBlocks(s).map((raw: string) => ({ type: 'paragraph', raw: `${raw}\n\n` })));
      let src: string = text;
      let split: H.MdSplit | null = H.splitBlocks(lex(src), src);
      if (!split) {
        src = text.replace(/\r\n?/gu, '\n');
        split = H.splitBlocks(lex(src), src) ?? { lead: '', blocks: src.trim() ? [{ raw: src.replace(/\s+$/u, ''), sep: '\n', kind: 'raw' }] : [] };
      }
      const content: JSONContent[] = [];
      split.blocks.forEach((b: H.MdBlock, i: number) => {
        const raw = (): void => {
          content.push({ type: 'mdRaw', attrs: { blk: i }, content: b.raw ? [{ type: 'text', text: b.raw }] : [] });
        };
        if (b.kind === 'raw' || !mm) return raw();
        try {
          const nodes: JSONContent[] = mm.parse(b.raw).content ?? [];
          if (!nodes.length || nodes.some((n: JSONContent) => !TOP_TYPES.includes(n.type ?? ''))) return raw();
          for (const n of nodes) content.push({ ...n, attrs: { ...(n.attrs ?? {}), blk: i } });
        } catch {
          raw();
        }
        return undefined;
      });
      try {
        editor.commands.setContent({ type: 'doc', content: content.length ? content : [{ type: 'paragraph' }] }, { emitUpdate: false });
      } catch {
        // 有的块编辑器建不出来：整份当一块源码
        editor.commands.setContent({ type: 'doc', content: [{ type: 'mdRaw', attrs: { blk: 0 }, content: src ? [{ type: 'text', text: src.replace(/\s+$/u, '') }] : [] }] }, { emitUpdate: false });
        split = { lead: '', blocks: [{ raw: src.replace(/\s+$/u, ''), sep: src.slice(src.replace(/\s+$/u, '').length), kind: 'raw' }] };
      }
      // 载入时每块按编辑器的写法是什么样（canon）：之后一样就算没动
      const canon: string[] = split.blocks.map((b: H.MdBlock) => b.raw);
      for (const p of pieces(editor)) if (p.blk !== null) canon[p.blk] = p.md;
      loaded.current = { split, canon };
      editor.commands.setTextSelection(0);
    }, [editor]);
    useImperativeHandle(ref, () => ({
      text: () => (editor ? current(editor) : ''),
      load,
      append: (md: string) => {
        if (!editor) return;
        const mm = editor.markdown;
        const nodes: JSONContent[] = mm ? (mm.parse(md).content ?? []) : [{ type: 'paragraph', content: [{ type: 'text', text: md }] }];
        editor.chain().insertContentAt(editor.state.doc.content.size, nodes.map((n: JSONContent) => ({ ...n, attrs: { ...(n.attrs ?? {}), blk: null } }))).run();
      },
      addSection: () => {
        if (!editor) return;
        const end: number = editor.state.doc.content.size;
        editor.chain().insertContentAt(end, { type: 'heading', attrs: { level: 2, blk: null }, content: [{ type: 'text', text: '新的一节' }] }).run();
        const at: number = editor.state.doc.content.size - 1;
        editor.chain().focus().setTextSelection({ from: at - '新的一节'.length, to: at }).run();
      },
    }), [editor, load]);

    /* ---- 左边的把手：悬停哪块就停在哪块左边，拖它挪整块（手机上没有） ---- */
    const topOf = (t: EventTarget | null): HTMLElement | null => {
      const root: HTMLElement | undefined = mountedEditorView(editor)?.dom;
      let el: HTMLElement | null = t instanceof HTMLElement ? t : null;
      while (el && root && el.parentElement !== root) el = el.parentElement;
      return el && root && el.parentElement === root ? el : null;
    };
    const onMove = (e: React.MouseEvent): void => {
      if (!editable || (e.target as HTMLElement).closest?.('.ws-grip')) return;
      const el: HTMLElement | null = topOf(e.target);
      const b: HTMLDivElement | null = box.current;
      if (!el || !b) return;
      if (grip?.el === el) return;
      setGrip({ top: el.getBoundingClientRect().top - b.getBoundingClientRect().top, el });
    };
    const onDragStart = (e: React.DragEvent): void => {
      const view = mountedEditorView(editor);
      if (!view || !grip) return;
      let pos: number;
      try {
        pos = view.posAtDOM(grip.el, 0);
      } catch {
        return;
      }
      const $p = view.state.doc.resolve(Math.min(pos, view.state.doc.content.size));
      const start: number = $p.depth >= 1 ? $p.before(1) : pos;
      const node: PMNode | null = view.state.doc.nodeAt(start);
      if (!node) return;
      const sel = NodeSelection.create(view.state.doc, start);
      view.dispatch(view.state.tr.setSelection(sel));
      const slice = sel.content();
      const { dom, text } = view.serializeForClipboard(slice);
      e.dataTransfer.clearData();
      e.dataTransfer.setData('text/html', dom.innerHTML);
      e.dataTransfer.setData('text/plain', text);
      e.dataTransfer.effectAllowed = 'copyMove';
      e.dataTransfer.setDragImage(grip.el, 0, 0);
      view.dragging = { slice, move: true };
    };
    return (
      <div className="ws-ed" ref={box} onMouseMove={onMove} onMouseLeave={() => setGrip(null)}>
        {grip && editable ? (
          <span className="ws-grip" style={{ top: grip.top }} draggable onDragStart={onDragStart} onDragEnd={() => setGrip(null)} title="拖动整块" aria-hidden="true">
            <GripVertical />
          </span>
        ) : null}
        <EditorContent editor={editor} />
      </div>
    );
  },
);
DocEditor.displayName = 'DocEditor';

/* ---------- 整块 ---------- */
interface Saved { sha: string; text: string }
interface Conflict { disk: string; sha: string; web: string; at: number }

export const HomeDocBlock: React.FC<{ home: SettingsHomePage; envRows: MemoryReviewItem[]; ctx: Ctx | null; suggestOpen?: boolean }> = ({ home, envRows, ctx, suggestOpen = false }) => {
  const qc = useQueryClient();
  const q = useHomeFilesLive(true);
  const files: HomeFiles | null = q.data?.data ?? null;
  const agents = files?.agents ?? null;
  const ed = useRef<DocHandle | null>(null);
  // 有标准段：只改「自己的约定」（own）；没有：整份（text）
  const parts: H.RulesPart | null = useMemo(() => (agents?.text ? H.rulesPart(agents.text) : null), [agents?.text]);
  const ownMode: boolean = !!parts && agents?.own !== null && agents?.own !== undefined;
  const partOf = useCallback((a: HomeFiles['agents'] | null | undefined): string => {
    if (!a) return '';
    const p: H.RulesPart | null = a.text ? H.rulesPart(a.text) : null;
    return p && a.own !== null && a.own !== undefined ? a.own : a.text;
  }, []);
  const [saved, setSaved] = useState<Saved | null>(null);
  const [phase, setPhase] = useState<H.DocPhase>('idle');
  const [error, setError] = useState<string>('');
  const [claude, setClaude] = useState<string>(home.agents?.claude ?? '');
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [showDiff, setShowDiff] = useState<boolean>(false);
  const [held, setHeld] = useState<string>(''); // 「在磁盘版基础上合并」之后：不自动存，等你看一眼点「保存」
  const [hist, setHist] = useState<boolean>(false);
  const [rulesOpen, setRulesOpen] = useState<boolean>(false);
  const [envOpen, setEnvOpen] = useState<boolean>(suggestOpen);
  const [notice, setNotice] = useState<string>('');
  useEffect(() => {
    if (suggestOpen) setEnvOpen(true);
  }, [suggestOpen]);
  const timer = useRef<number>(0);
  const busyRef = useRef<boolean>(false);
  const again = useRef<boolean>(false);
  const st = useRef({ phase, saved, conflict, held });
  st.current = { phase, saved, conflict, held };
  const editable: boolean = home.can.edit && !agents?.error && !!files;

  // 第一次拿到文件、或磁盘上变了而网页没有没存的改动（终端里改的、建议写进去的、换回的）：在首帧绘制前同步载入正文，避免编辑器高度从最小高度骤增推动下方区块
  const diskSha: string = agents?.sha ?? '';
  useLayoutEffect(() => {
    if (!files) return;
    const s = st.current;
    if (s.saved && s.saved.sha === diskSha) return;
    if (s.saved && (s.phase === 'dirty' || s.phase === 'saving' || s.phase === 'conflict' || s.held)) return;
    const text: string = partOf(agents);
    ed.current?.load(text);
    setSaved({ sha: diskSha, text: ed.current?.text() ?? text });
    setPhase((p: H.DocPhase) => (p === 'failed' ? 'idle' : p));
    setClaude(home.agents?.claude ?? '');
  }, [files, diskSha, agents, partOf, home.agents?.claude]);

  const save = useCallback(async (force = false): Promise<void> => {
    window.clearTimeout(timer.current);
    const s = st.current;
    if (!ed.current || !s.saved || s.conflict || (s.held && !force)) return;
    if (busyRef.current) {
      again.current = true;
      return;
    }
    const text: string = ed.current.text();
    if (text === s.saved.text) {
      setPhase('saved');
      return;
    }
    if (new TextEncoder().encode(text).length > MAX_BYTES) {
      setError('超过 64 KB，没有保存');
      setPhase('failed');
      return;
    }
    busyRef.current = true;
    setPhase('saving');
    const payload: Record<string, unknown> = { what: 'home_file_save', file: 'AGENTS.md', base_sha: s.saved.sha, ...(ownMode ? { own: text } : { text }) } satisfies SettingsOp<'home_file_save', HomeFileSavePayload>;
    const { r, files: got, op } = await homeOp(qc, payload);
    busyRef.current = false;
    const res = got?.result && got.result.op === op ? got.result : null;
    if (r.phase === 'done') {
      setSaved({ sha: res?.sha || got?.agents?.sha || s.saved.sha, text });
      setClaude(res?.claude || claude);
      setHeld('');
      setError('');
      setPhase(ed.current.text() === text ? 'saved' : 'dirty');
    } else if (res?.conflict || /终端里有人改过/u.test(r.message)) {
      setConflict({ disk: partOf(got?.agents), sha: got?.agents?.sha ?? res?.sha ?? '', web: text, at: Date.now() / 1000 });
      setShowDiff(false);
      setPhase('conflict');
    } else {
      setError(failWords(r));
      setPhase('failed');
    }
    if (again.current) {
      again.current = false;
      if (ed.current.text() !== text) timer.current = window.setTimeout(() => void save(), 300);
    }
  }, [qc, ownMode, partOf, claude]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const onChange = useCallback((text: string): void => {
    const s = st.current;
    if (!s.saved || s.conflict) return;
    const dirty: boolean = text !== s.saved.text;
    setPhase((p: H.DocPhase) => (p === 'saving' ? p : dirty ? 'dirty' : 'saved'));
    window.clearTimeout(timer.current);
    if (dirty && !s.held) timer.current = window.setTimeout(() => void save(), SAVE_MS);
  }, [save]);
  const onBlur = useCallback((): void => {
    if (st.current.phase === 'dirty' && !st.current.held) void save();
  }, [save]);

  /* 冲突三选一 */
  const takeDisk = async (): Promise<void> => {
    const c: Conflict | null = st.current.conflict;
    if (!c) return;
    let copied = false;
    try {
      await navigator.clipboard.writeText(c.web);
      copied = true;
    } catch {
      copied = false;
    }
    ed.current?.load(c.disk);
    setSaved({ sha: c.sha, text: ed.current?.text() ?? c.disk });
    setConflict(null);
    setPhase('saved');
    setNotice(copied ? '已换成磁盘上的版本；你在网页上的改动复制到了剪贴板' : '已换成磁盘上的版本（剪贴板不可用，网页上的改动没复制上）');
  };
  const goOn = (): void => {
    const c: Conflict | null = st.current.conflict;
    const s = st.current;
    if (!c || !s.saved) return;
    const m = H.mergeAppend(s.saved.text, c.web, c.disk);
    ed.current?.load(c.disk);
    const fresh: string = m.added ? m.text.slice(c.disk.replace(/\s+$/u, '').length).trim() : '';
    setSaved({ sha: c.sha, text: ed.current?.text() ?? c.disk });
    setConflict(null);
    if (fresh) {
      ed.current?.append(fresh);
      setHeld(`已把你在网页上新增或修改的 ${m.added} 块接在磁盘版末尾，确认后再保存`);
      setPhase('dirty');
    } else {
      setPhase('saved');
      setNotice('磁盘版已包含你的改动，不需要合并');
    }
  };

  const rulesV: number = home.agents?.rules?.version ?? parts?.version ?? 0;
  const latest: number | undefined = home.agents?.rules?.latest;
  const words: string = phase === 'idle' ? (saved ? H.phaseWords('saved', { claude }) : '') : H.phaseWords(phase, { claude, error });
  const sizeKb: string = home.agents ? `${(home.agents.size / 1024).toFixed(1)} KB` : '';
  const docBusy: string = phase === 'dirty' || phase === 'saving' || phase === 'conflict' ? 'AGENTS.md 还没保存完，请稍等' : '';
  return (
    <section className="pd-sec ws-sec" id="ws-agents" aria-label="主目录的 AGENTS.md" data-testid="home-doc">
      <div className="pd-h">
        <h3 className="pd-t">主目录的 AGENTS.md</h3>
        <span className={`ws-save ${phase}`} data-testid="home-doc-state"><i aria-hidden="true" />{words}</span>
        {saved && phase !== 'conflict' ? <span className="ws-faint">对之后新开的话题生效</span> : null}
        <button type="button" className={`st-link ws-end${hist ? ' on' : ''}`} onClick={() => setHist(!hist)} data-testid="home-doc-history"><History aria-hidden="true" />历史</button>
      </div>
      <p className="ws-sub">每个话题开工前都会先读这份文件，用来记这台机器的目录、工具和仓库入口。点正文直接改，会自动保存。</p>
      {envRows.length && ctx ? (
        <div className="ws-envs" id="ws-suggest-env" data-testid="workspace-review">
          <div className="mc-rv-strip" data-testid="workspace-review-env-strip">
            <div className="mc-rv-strip-l">
              <span>有 {envRows.length} 条待确认环境建议</span>
            </div>
            <div className="mc-rv-strip-r">
              <button
                type="button"
                className="btn sm"
                aria-expanded={envOpen}
                onClick={() => setEnvOpen((v: boolean) => !v)}
                data-testid="workspace-review-env-toggle"
              >
                {envOpen ? '收起' : '查看并处理'}
              </button>
            </div>
          </div>
          {envOpen ? (
            <ul className="mc-list">
              {envRows.map((r: MemoryReviewItem) => <EnvCard key={r.key} r={r} ctx={ctx} home={home} agents={agents} busy={docBusy} />)}
            </ul>
          ) : null}
        </div>
      ) : null}
      {hist ? (
        <HistoryPanel file="AGENTS.md" files={files} now={agents?.text ?? ''} sha={diskSha} blocked={docBusy}
          onClose={() => setHist(false)} onRestored={() => setNotice('已换回，之前的内容已存为快照')} />
      ) : null}
      {conflict ? (
        <div className="ws-conflict" role="alert" data-testid="home-doc-conflict">
          <p><b>这份文件在终端里被改过</b>（{W.whenWord(home.agents?.mtime || conflict.at)}）。网页上的改动没有写进文件，仍保留在下面。</p>
          <div className="ws-acts">
            <button type="button" className="btn sm" onClick={() => setShowDiff(!showDiff)} data-testid="home-doc-conflict-diff">{showDiff ? '收起对比' : '看对比'}</button>
            <button type="button" className="btn sm" onClick={() => void takeDisk()} data-testid="home-doc-conflict-disk">改用磁盘上的版本</button>
            <button type="button" className="btn sm pri" onClick={goOn} data-testid="home-doc-conflict-merge">在磁盘版基础上合并</button>
          </div>
          {showDiff ? <SideBySide left={conflict.disk} right={conflict.web} leftTitle="磁盘上的版本（终端里改的）" rightTitle="网页上的版本（你改的）" /> : null}
        </div>
      ) : null}
      {held ? (
        <div className="ws-held" data-testid="home-doc-held">
          <span>{held}</span>
          <button type="button" className="btn sm pri" onClick={() => void save(true)} data-testid="home-doc-held-save">保存</button>
        </div>
      ) : null}
      {notice ? <div className="st-rc" role="status">{notice}<button type="button" className="st-link" onClick={() => setNotice('')}>知道了</button></div> : null}
      <div className={`ws-doc${editable ? '' : ' ro'}`}>
        {ownMode && parts ? (
          <>
            <div className="ws-std-slim" data-testid="home-doc-rules">
              <span className="ws-std-slim-t">
                <Lock aria-hidden="true" />
                <span>Covey 标准段 · 第 {rulesV} 版（随升级自动维护{latest && latest > rulesV ? `，第 ${latest} 版将在下次启动更新` : ''}）</span>
              </span>
              <span className="ws-faint">{H.headsLine(parts.heads)} · 自己的约定 · Covey 升级时保留</span>
              <button type="button" className="st-link" aria-expanded={rulesOpen} onClick={() => setRulesOpen(!rulesOpen)}>
                {rulesOpen ? '收起标准段' : '查看标准段'}
              </button>
            </div>
            {rulesOpen ? (
              <div className="ws-std-drawer">
                <Md body={parts.rules.replace(/^<!--[^\n]*-->\n?/gmu, '')} />
              </div>
            ) : null}
          </>
        ) : null}
        {agents?.error ? <p className="ws-hint">AGENTS.md {agents.error}</p> : null}
        {!files && q.isLoading ? <p className="ws-hint">读取 AGENTS.md…</p> : null}
        {!files && !q.isLoading ? <p className="ws-hint">这个版本的 Covey 还没同步主目录文件，暂时看不了 AGENTS.md</p> : null}
        <DocEditor ref={ed} editable={editable && !conflict} placeholder={home.agents ? '' : '还没有 AGENTS.md。在这里写下这台机器的目录约定和工作规则，会自动保存'}
          onChange={onChange} onBlur={onBlur} onSave={() => void save(true)} />
        <div className="ws-docfoot">
          {editable ? <button type="button" className="st-link" onClick={() => ed.current?.addSection()}><Plus aria-hidden="true" />添加一节</button> : null}
          {phase === 'dirty' && !held ? <button type="button" className="st-link" onClick={() => void save(true)}>立即保存</button> : null}
          {phase === 'failed' ? <button type="button" className="st-link" onClick={() => void save(true)}>重试</button> : null}
          <span className="mono ws-end">{[sizeKb, ownMode ? '' : home.kind === 'adopted' ? '整份由你维护' : ''].filter(Boolean).join(' · ')}</span>
        </div>
      </div>
    </section>
  );
};
