import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { Link, Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Check, ChevronDown, ChevronRight, Plus, Search, X } from 'lucide-react';
import { MemoryCanvas, type CanvasHandle, type SaveState } from './MemoryCanvas.tsx';
import type {
  MemoryEditPayloadV43,
  MemoryEntry,
  MemoryGlobalData,
  MemoryIndex,
  MemoryLogItem,
  MemoryProjectData,
  MemoryReviewItem,
  MemoryReviewPath,
  MemoryTopicsData,
  SnapshotProject,
} from '@shared/api.interface';
import { MEMORY_KEY, newOpId, useMemoryIndex, useMemoryKeys, useMemoryMode, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { pref, setPref } from './lib';
import { RoleAvatar } from './RoleAvatar';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import * as PD from './pathsDevices';
import { isMacPlatform } from './workTabs';
import {
  DECISIONS_SHOWN,
  INDEX_SHOWN,
  PATH_LABEL,
  acceptOp,
  acceptPathOp,
  charCount,
  codeScope,
  decisionHit,
  groupLine,
  indexTitle,
  keepInMemoryOp,
  keepOp,
  keysOnDemand,
  keysToLoad,
  locate,
  logLine,
  parseLink,
  pathFacts,
  pathNoteEditable,
  pathOf,
  poolOf,
  projectKeyOf,
  projectMemoryHref,
  projectRows,
  rejectOp,
  restoreOp,
  reviewLine,
  reviewSplit,
  reviewTag,
  rowCounts,
  scopeOfEntry,
  isWorkspaceReview,
  searchMemory,
  splitHits,
  titleScope,
  titleShown,
  todoPending,
  undoOp,
  updatedOf,
  voidOp,
  type Located,
  type Pool,
  type ProjectRow,
  type ReviewGroup,
  type SearchHit,
} from './memoryCenter';
import { mmdd } from './memoryShared';
import { displayText } from './memoryCanvas';
import './memorycenter.css';
import { Counter } from './ui';

/* 记忆（数据约定 v45），设置左侧目录里「工作空间」下面的一类（/settings/memory），由 Settings.tsx 把 MemoryPane 嵌在右边，不另画页头。
   页上从上到下：一句说明（这台机器的环境在「工作空间」的 AGENTS.md，专项的记忆在专项页）、搜索框、「＋ 记一条」和保存状态条、待审核块（有才画：
   规矩和授权的建议；常用路径建议和 AGENTS.md 建议在「工作空间」，这里只写一句“另有 N 条在工作空间”）、记忆画布（MemoryCanvas.tsx，scope='global'：
   全局和话题两组摊开成一篇能直接改的文档）、「专项记忆」索引（一个专项一行，点了去专项页的「记忆」页签 /projects/<专项>/memory）、页底「记录」。
   侧栏只轮询小键 memory:index（两项各自的待审核数挂在目录和「设置」入口上）；这页按 index.revs 取 memory:global、memory:topics、有记忆的专项
   memory:p:<专项>（搜索要搜全部）。?scope=p:<专项>、?code=<专项里的短码> 带着参数去专项页；/settings/memory/review 滚到待审核块，
   /settings/memory/log 或 ?view=log 是「记录」。以前的 /memory、/memory/<页签> 由 MemoryMoved 带着参数跳过来，「路径与设备」的旧地址
   （/settings/memory/paths 这些）去「工作空间」（pathsDevices.ts memoryMoved、movedTo）。没收到 memory:index（旧 Covey 只推 v37 的 memory）时
   设置页照旧画原来的主记忆页（MainMemory）。 */

/* ---------- 发一条 memory_edit ---------- */
export interface Receipt {
  phase: 'sending' | 'done' | 'failed';
  message: string;
}
function useMemoryOp(): (payload: MemoryEditPayloadV43) => Promise<OpResult> {
  const qc = useQueryClient();
  return useCallback(async (payload: MemoryEditPayloadV43): Promise<OpResult> => {
    // 回执后跟踪器重取 ['memory', …] 下所有开着的查询（index 和各数据键）；等取回来再返回，页面上已经是新的
    const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'memory_edit', payload: payload as unknown as Record<string, unknown> }, qc);
    if (r.settled) await r.settled;
    return r;
  }, [qc]);
}
const failWords = (r: OpResult): string => (r.phase === 'done' ? '' : opWords(r.phase === 'timeout' ? 'timeout' : r.phase, r.message));

/** 页面里共用的：池子、发操作、回执 */
export interface Ctx {
  pool: Pool;
  index: MemoryIndex;
  receipts: Record<string, Receipt>;
  run: (id: string, payload: MemoryEditPayloadV43, notice?: string) => Promise<boolean>;
  focus: string;
}

/* ---------- 零件 ---------- */

export const ReceiptLine: React.FC<{ r?: Receipt }> = ({ r }) => {
  if (!r) return null;
  if (r.phase === 'sending') return <div className="mc-rc">发送中…</div>;
  return <div className={`mc-rc${r.phase === 'failed' ? ' bad' : ''}`} role={r.phase === 'failed' ? 'alert' : 'status'}>{r.message}</div>;
};

/* ---------- 搜索结果里的一条（决定、已收起的规矩和资料；在用的规矩和资料点了去画布里那一条） ---------- */
const EntryRow: React.FC<{ e: MemoryEntry; ctx: Ctx; meta?: string; shelf?: boolean }> = ({ e, ctx, meta, shelf }) => {
  const [open, setOpen] = useState<boolean>(ctx.focus === e.code);
  const decision: boolean = e.kind === 'decision';
  const r: Receipt | undefined = ctx.receipts[e.key];
  const busy: boolean = r?.phase === 'sending';
  useEffect(() => {
    if (ctx.focus === e.code) {
      setOpen(true);
      window.requestAnimationFrame(() => document.getElementById(`mc-${e.code}`)?.scrollIntoView({ block: 'center' }));
    }
  }, [ctx.focus, e.code]);
  const quote: string = e.origin?.quote ?? '';
  const showQuote: boolean = !!quote && !e.text.includes(quote.replace(/[。，,.\s]+$/u, ''));
  const from: string = [e.origin?.topic_number ?? e.topic_number ? `T${e.origin?.topic_number ?? e.topic_number}` : '', e.origin?.at ? mmdd(e.origin.at) : ''].filter(Boolean).join(' · ');
  return (
    <li className={`mc-row${ctx.focus === e.code ? ' hit' : ''}${shelf ? ' shelf' : ''}`} id={`mc-${e.code}`}>
      <button type="button" className="mc-main" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="mc-t1"><span className="mc-title wrap">{decision ? meta : displayText(e)}</span></span>
        {meta && !decision ? <span className="mc-meta">{meta}</span> : null}
      </button>
      {open ? (
        <div className="mc-body">
          {decision ? <p className="mc-text">{e.text || e.title}</p> : null}
          {e.why ? <p className="mc-sub">为什么：{e.why}</p> : null}
          {showQuote ? <p className="mc-sub">你的原话：“{quote}”</p> : null}
          {from || e.origin?.topic_key ? (
            <p className="mc-sub">
              出处：{e.origin?.topic_key ? <Link to={`/topics/${encodeURIComponent(e.origin.topic_key)}`}>{from || '话题'}</Link> : from}
            </p>
          ) : null}
          <div className="mc-acts">
            {shelf ? <button type="button" className="mc-act" disabled={busy} onClick={() => void ctx.run(e.key, restoreOp(e), '已放回')}>放回</button> : null}
            {decision ? <button type="button" className="mc-act danger" disabled={busy} onClick={() => void ctx.run(e.key, voidOp(e), '已作废这条决定')}>作废</button> : null}
          </div>
        </div>
      ) : null}
      <ReceiptLine r={r} />
    </li>
  );
};

/** 搜索结果的一行（记忆中心和专项页「记忆」共用）：决定和收起的画成条目行，在用的点了回到画布上那一条（locate），不向界面暴露内部短码 */
export const hitRowOf = (ctx: Ctx, locate: (h: SearchHit) => void, _withCode: boolean) => (h: SearchHit): React.ReactNode => {
  if (h.entry && (h.entry.kind === 'decision' || h.entry.status !== 'active')) {
    return <EntryRow key={h.key} e={h.entry} ctx={ctx} meta={h.line} shelf={h.entry.kind !== 'decision'} />;
  }
  return (
    <li key={h.key} className="mc-row">
      <button type="button" className="mc-main" onClick={() => locate(h)} data-testid="memory-hit">
        <span className="mc-t1"><span className="mc-title wrap">{h.entry ? displayText(h.entry) : h.title}</span></span>
        <span className="mc-meta">{h.line}</span>
      </button>
    </li>
  );
};

/* ---------- 待审核 ---------- */
/** 整理记忆给常用路径的一条建议（T994）：哪一种、名字、路径、类型 · 在哪 · 几个话题用过，建议的用途（记进来、补用途两种能先改），
 *  「采纳」「不要」；采纳后的页面提示里能撤销 */
const PathReviewCard: React.FC<{ r: MemoryReviewItem; p: MemoryReviewPath; ctx: Ctx; here?: boolean }> = ({ r, p, ctx, here }) => {
  const rc: Receipt | undefined = ctx.receipts[r.key];
  const busy: boolean = rc?.phase === 'sending';
  const [note, setNote] = useState<string>(p.note ?? '');
  const editable: boolean = pathNoteEditable(p);
  return (
    <li className="mc-rv" data-testid="memory-review-path">
      <div className="mc-t1">
        <span className="mc-off short">{PATH_LABEL[p.op]}</span>
        <span className="mc-title wrap">{p.name}</span>
      </div>
      <div className="mc-meta wrap">{reviewLine(r)}</div>
      <p className="mc-text mono wrap">{p.path}</p>
      <span className="mc-sub">{pathFacts(p)}</span>
      {editable ? (
        <label className="mc-field">
          <input value={note} maxLength={220} placeholder="一句话用途（可不写）" aria-label="用途" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNote(e.target.value)} />
          <Counter n={charCount(note.trim())} max={200} />
        </label>
      ) : p.note ? <p className="mc-sub">用途：{p.note}</p> : null}
      <div className="mc-rv-acts">
        <button type="button" className="mc-btn pri" disabled={busy || charCount(note.trim()) > 200} onClick={() => void ctx.run(r.key, acceptPathOp(r, editable ? note : ''), '已采纳')}>采纳</button>
        <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, rejectOp(r), '已不要')}>不要</button>
        {here ? null : <Link className="mc-link" to={PD.pathHref(p.name)}>去工作空间</Link>}
      </div>
      <ReceiptLine r={rc} />
    </li>
  );
};

/** 待审核的一条。here：画在「工作空间」页上（常用路径建议不再给「去工作空间」） */
export const ReviewCard: React.FC<{ r: MemoryReviewItem; ctx: Ctx; here?: boolean }> = ({ r, ctx, here }) => {
  const p: MemoryReviewPath | null = pathOf(r);
  if (p) return <PathReviewCard r={r} p={p} ctx={ctx} here={here} />;
  return <PlainReviewCard r={r} ctx={ctx} />;
};

const PlainReviewCard: React.FC<{ r: MemoryReviewItem; ctx: Ctx }> = ({ r, ctx }) => {
  const rc: Receipt | undefined = ctx.receipts[r.key];
  const busy: boolean = rc?.phase === 'sending';
  const left: MemoryEntry | undefined = r.conflict_with ? ctx.pool.entries.find((e: MemoryEntry) => e.key === r.conflict_with) : undefined;
  const line: string = reviewLine(r, ctx.pool);
  const from: string = r.from?.topic_number ? `T${r.from.topic_number}` : '';
  const source = from ? (
    <span className="mc-sub">出处：{r.from?.topic_key ? <Link to={`/topics/${encodeURIComponent(r.from.topic_key)}`}>{from}</Link> : from}</span>
  ) : null;
  const tag = reviewTag(r);
  const tagEl = tag ? <span className={`mc-rtag ${tag.tone}`} data-testid="memory-review-tag">{tag.word}</span> : null;
  if (r.type === 'conflict') {
    return (
      <li className="mc-rv">
        <div className="mc-t1">{tagEl}<span className="mc-title wrap">{r.title}</span></div>
        <div className="mc-meta wrap">{line}</div>
        <div className="mc-pair">
          <div><span className="mc-sub">已有的</span><b>{left?.title ?? r.conflict_with}</b><p>{left?.text ?? ''}</p></div>
          <div><span className="mc-sub">新来的</span><b>{r.title}</b><p>{r.text}</p></div>
        </div>
        {source}
        <div className="mc-rv-acts">
          <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepOp('keep_left', r))}>留已有的</button>
          <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepOp('keep_right', r))}>换成新的</button>
          <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepOp('keep_both', r))}>都留</button>
        </div>
        <ReceiptLine r={rc} />
      </li>
    );
  }
  return (
    <li className="mc-rv">
      <div className="mc-t1">{tagEl}<span className="mc-title wrap">{titleShown(r) ? r.title : r.text}</span></div>
      <div className="mc-meta wrap">{line}</div>
      {titleShown(r) && r.text ? <p className="mc-text">{r.text}</p> : null}
      {r.quote ? <p className="mc-sub">你的原话：“{r.quote}”</p> : null}
      {r.items?.length ? (
        <ul className="mc-tidy">{r.items.map((e: MemoryEntry) => <li key={e.key}>{e.title}</li>)}</ul>
      ) : null}
      {source}
      <div className="mc-rv-acts">
        {r.type === 'env' ? (
          <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepInMemoryOp(r), '已记进记忆')}>改记进记忆</button>
        ) : (
          <button type="button" className="mc-btn pri" disabled={busy} onClick={() => void ctx.run(r.key, acceptOp(r), '已采纳')}>采纳</button>
        )}
        <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, rejectOp(r), '已不要')}>不要</button>
      </div>
      <ReceiptLine r={rc} />
    </li>
  );
};

/** 迁移项的一个专项组：组头一行，点开逐条处理；组里不放一键批量（90 条负责人约束，闭着眼点不得） */
const MigrateGroup: React.FC<{ g: ReviewGroup; ctx: Ctx }> = ({ g, ctx }) => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <section className="mc-grp" data-testid="memory-migrate-group">
      <button type="button" className="mc-grp-h" aria-expanded={open} onClick={() => setOpen(!open)}>
        <ChevronRight aria-hidden="true" className={open ? 'open' : ''} />
        <span>{groupLine(g)}</span>
        <span className="mc-sub">{open ? '收起' : '逐条看'}</span>
      </button>
      {open ? <ul className="mc-list">{g.rows.map((r: MemoryReviewItem) => <ReviewCard key={r.key} r={r} ctx={ctx} />)}</ul> : null}
    </section>
  );
};

/** 待审核块：默认折叠为顶部轻提示条，不抢占首屏在用记忆视图；点击展开逐条处理，访问 /settings/memory/review 时自动展开 */
export const ReviewBlock: React.FC<{ rows: MemoryReviewItem[]; ctx: Ctx; elsewhere?: number; defaultOpen?: boolean }> = ({ rows: all, ctx, elsewhere = 0, defaultOpen = false }) => {
  const { todo, groups } = useMemo(() => reviewSplit(all, ctx.pool), [all, ctx.pool]);
  const [open, setOpen] = useState<boolean>(defaultOpen);
  useEffect(() => {
    if (defaultOpen) setOpen(true);
  }, [defaultOpen]);
  const totalHere: number = todo.length + groups.reduce((s: number, g: ReviewGroup) => s + g.rows.length, 0);
  if (!totalHere && !elsewhere) return null;
  return (
    <section className="mc-review" id="mc-review" data-testid="memory-review">
      <div className="mc-rv-strip" data-testid="memory-review-strip">
        <div className="mc-rv-strip-l">
          <span>{totalHere ? `有 ${totalHere} 条待确认记忆建议` : `另有 ${elsewhere} 条路径或环境建议待确认`}</span>
          {totalHere && elsewhere ? (
            <Link className="mc-link" to={PD.atHref('suggest')} data-testid="memory-review-elsewhere">另有 {elsewhere} 条在工作空间 ›</Link>
          ) : !totalHere && elsewhere ? (
            <Link className="mc-link" to={PD.atHref('suggest')} data-testid="memory-review-elsewhere">去工作空间处理 ›</Link>
          ) : null}
        </div>
        {totalHere ? (
          <div className="mc-rv-strip-r">
            <button type="button" className="btn sm" aria-expanded={open} onClick={() => setOpen((v: boolean) => !v)} data-testid="memory-review-toggle">
              {open ? '收起建议' : '展开逐条处理'}
            </button>
          </div>
        ) : null}
      </div>
      {open && totalHere ? (
        <>
          {todo.length ? <ul className="mc-list">{todo.map((r: MemoryReviewItem) => <ReviewCard key={r.key} r={r} ctx={ctx} />)}</ul> : null}
          {groups.length ? <div className="mc-grps" aria-label="迁移时带过来的">{groups.map((g: ReviewGroup) => <MigrateGroup key={g.key} g={g} ctx={ctx} />)}</div> : null}
        </>
      ) : null}
    </section>
  );
};

/* ---------- 记录 ---------- */
const at = (sec: number): string =>
  new Date(sec * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).replace(/\//gu, '-');
const LogView: React.FC<{ rows: MemoryLogItem[]; ctx: Ctx }> = ({ rows, ctx }) => {
  if (!rows.length) return <p className="mc-empty">还没有变更记录。</p>;
  return (
    <ul className="mc-list">
      {[...rows].sort((a: MemoryLogItem, b: MemoryLogItem) => b.at - a.at).map((l: MemoryLogItem, i: number) => {
        const w = logLine(l);
        const id = `undo:${l.undo_token ?? i}`;
        const rc: Receipt | undefined = ctx.receipts[id];
        return (
          <li key={`${l.at}:${i}`} className="mc-row">
            <div className="mc-line">
              <div className="mc-main static">
                <span className="mc-t1"><span className="mc-title wrap">{w.who}{w.action}{w.title ? `「${w.title}」` : ''}</span></span>
                <span className="mc-meta wrap">{[at(l.at), w.because].filter(Boolean).join(' · ')}</span>
              </div>
              {l.undo_token ? (
                <span className="mc-acts">
                  <button type="button" className="mc-act" disabled={rc?.phase === 'sending'} onClick={() => void ctx.run(id, undoOp(l.undo_token ?? ''))}>撤销</button>
                </span>
              ) : null}
            </div>
            <ReceiptLine r={rc} />
          </li>
        );
      })}
    </ul>
  );
};

/* ---------- 发操作、回执、乐观更新与一行页面提示（设置里的记忆页、专项页的记忆页签共用） ---------- */
const REVIEW_ACTIONS: ReadonlySet<string> = new Set(['accept', 'reject', 'keep_left', 'keep_right', 'keep_both']);
const ENTRY_STATUS_OPT: Readonly<Record<string, MemoryEntry['status']>> = {
  archive: 'archived',
  void: 'void',
  restore: 'active',
};

export function useMemoryActions(pool: Pool): { receipts: Record<string, Receipt>; run: Ctx['run']; notice: React.ReactNode } {
  const qc = useQueryClient();
  const send = useMemoryOp();
  const [receipts, setReceipts] = useState<Record<string, Receipt>>({});
  const [notice, setNotice] = useState<{ id: number; text: string; undo?: string } | null>(null);
  const timer = useRef<number>(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const run = useCallback(async (id: string, payload: MemoryEditPayloadV43, done?: string): Promise<boolean> => {
    setReceipts((r) => ({ ...r, [id]: { phase: 'sending', message: '' } }));
    // 前端乐观更新：采纳/拒绝/裁决待审核条或收起/作废/放回条目时立即反映在缓存，失败或超时自动回滚并提示原因
    const backups: Array<{ key: readonly unknown[]; prev: unknown }> = [];
    const targetKeys = new Set<string>(payload.keys ?? []);
    if (targetKeys.size && (REVIEW_ACTIONS.has(payload.action) || payload.action in ENTRY_STATUS_OPT)) {
      const queries = qc.getQueriesData<unknown>({ queryKey: MEMORY_KEY });
      for (const [qk, prev] of queries) {
        if (!prev || typeof prev !== 'object') continue;
        const wrapped = prev as { data?: Record<string, unknown> };
        const d = wrapped.data;
        if (!d || typeof d !== 'object') continue;
        if (REVIEW_ACTIONS.has(payload.action) && Array.isArray(d.review)) {
          const revArr = d.review as MemoryReviewItem[];
          const nextRev = revArr.filter((x: MemoryReviewItem) => !targetKeys.has(x.key));
          if (nextRev.length !== revArr.length) {
            backups.push({ key: qk, prev });
            qc.setQueryData(qk, { ...wrapped, data: { ...d, review: nextRev } });
          }
        } else if (payload.action in ENTRY_STATUS_OPT && Array.isArray(d.entries)) {
          const nextStatus: MemoryEntry['status'] = ENTRY_STATUS_OPT[payload.action];
          const entries = d.entries as MemoryEntry[];
          let touched = false;
          const nextEntries = entries.map((e: MemoryEntry) => {
            if (!targetKeys.has(e.key) || e.status === nextStatus) return e;
            touched = true;
            return { ...e, status: nextStatus };
          });
          if (touched) {
            backups.push({ key: qk, prev });
            qc.setQueryData(qk, { ...wrapped, data: { ...d, entries: nextEntries } });
          }
        }
      }
    }
    const res: OpResult = await send(payload);
    const ok: boolean = res.phase === 'done';
    const message: string = ok ? res.message || done || '已保存' : failWords(res);
    if (!ok && backups.length) {
      for (const b of backups) qc.setQueryData(b.key, b.prev);
      toast.error(message || '操作未生效，已恢复原状');
    }
    setReceipts((r) => ({ ...r, [id]: { phase: ok ? 'done' : 'failed', message } }));
    // 撤销条已经关了，回执只在别处画：撤销失败（“这条后来又改过了”）用页面提示告诉用户
    if (!ok && id.startsWith('undo:')) toast.error(`撤销失败：${message}`);
    if (ok) {
      window.setTimeout(() => setReceipts((r) => {
        if (r[id]?.phase !== 'done') return r;
        const next = { ...r };
        delete next[id];
        return next;
      }), 4000);
      if (done) {
        // 放回、作废决定这类：一行页面提示，5 秒内能撤销（撤销码从变更记录里找这一条的）
        window.clearTimeout(timer.current);
        setNotice((n) => ({ id: (n?.id ?? 0) + 1, text: message, undo: payload.keys[0] }));
        timer.current = window.setTimeout(() => setNotice(null), 5000);
      }
    }
    return ok;
  }, [qc, send]);
  const undoFor = (key: string | undefined): string => {
    if (!key) return '';
    const l: MemoryLogItem | undefined = [...pool.log].sort((a, b) => b.at - a.at).find((x: MemoryLogItem) => x.refs.includes(key) && !!x.undo_token);
    return l?.undo_token ?? '';
  };
  const noticeUndo: string = undoFor(notice?.undo);
  const el: React.ReactNode = notice ? (
    <div key={notice.id} className="mc-notice" role="status">
      <Check aria-hidden="true" /><span>{notice.text}</span>
      {noticeUndo ? <button type="button" className="mc-link" onClick={() => { setNotice(null); void run(`undo:${noticeUndo}`, undoOp(noticeUndo)); }}>撤销</button> : <span className="mc-sub">可在记录里找回</span>}
      <button type="button" className="mc-ic" aria-label="知道了" onClick={() => setNotice(null)}><X /></button>
    </div>
  ) : null;
  return { receipts, run, notice: el };
}

/* ---------- 设置里的「专项记忆」索引（B3）：画布下面一张可折叠的小块，一个专项一行，点了去专项页的「记忆」页签 ---------- */
const INDEX_PREF = 'mem.projects';
const ProjectIndex: React.FC<{
  rows: ProjectRow[];
  topics: number;
  onTopics: (() => void) | null;
  topicsLoading?: boolean;
}> = ({ rows, topics, onTopics, topicsLoading = false }) => {
  const [open, setOpenRaw] = useState<boolean>(() => pref(INDEX_PREF, '1') !== '0');
  const [all, setAll] = useState<boolean>(false);
  const setOpen = (v: boolean): void => {
    setOpenRaw(v);
    setPref(INDEX_PREF, v ? '1' : '0');
  };
  if (!rows.length && !topics) return null;
  const shown: ProjectRow[] = all ? rows : rows.slice(0, INDEX_SHOWN);
  return (
    <section className="mc-pidx" data-testid="memory-project-index">
      <button type="button" className="mc-pidx-h" aria-expanded={open} onClick={() => setOpen(!open)} data-testid="memory-project-index-toggle">
        <ChevronDown aria-hidden="true" className={open ? 'open' : ''} />
        <span className="mc-pidx-t">{indexTitle(rows)}</span>
        <span className="mc-sub mc-pidx-r">在对应专项页查看和编辑</span>
      </button>
      {open ? (
        <div className="mc-pidx-box">
          {shown.length ? (
            <ul className="mc-pidx-list">
              {shown.map((r: ProjectRow) => (
                <li key={r.id} className={r.total ? '' : 'none'}>
                  <Link to={projectMemoryHref(r.id)} className="mc-pidx-row" data-testid="memory-project-row">
                    <span className="mc-pidx-av"><RoleAvatar name={r.avatar} size={20} /></span>
                    <span className="mc-pidx-name">{r.title}</span>
                    <span className="mc-pidx-n">{rowCounts(r)}</span>
                    <span className="mc-pidx-at">{[r.at && r.total ? shortTime(r.at) : '', '打开'].filter(Boolean).join(' · ')}<ChevronRight aria-hidden="true" /></span>
                  </Link>
                </li>
              ))}
            </ul>
          ) : null}
          {rows.length > shown.length ? (
            <button type="button" className="mc-link mc-pidx-more" onClick={() => setAll(true)} data-testid="memory-project-index-more">再看 {rows.length - shown.length} 个</button>
          ) : null}
          {topics ? (
            <p className="mc-pidx-foot">
              话题记忆 {topics} 条（仅在对应话题生效，{onTopics ? <button type="button" className="mc-link" onClick={onTopics} data-testid="memory-topics-open">展开看</button> : topicsLoading ? '正在加载…' : '折叠在页面底部'}）
            </p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};

/* ---------- 整页 ---------- */
/** 顶栏下面一行轻的保存状态：未保存 N 处 · 保存 · 还原 → 保存中… → 已保存 · 撤销（5 秒） */
export const SaveBar: React.FC<{ s: SaveState; canvas: React.RefObject<CanvasHandle | null> }> = ({ s, canvas }) => {
  if (s.phase === 'idle') return <div className="mc-save idle" data-testid="memory-save-state" title={`点击文字即可修改，回车新起一条，${isMacPlatform() ? '⌘S' : 'Ctrl+S'} 立即保存`}>点击编辑 · 自动保存</div>;
  return (
    <div className={`mc-save ${s.phase}`} role={s.phase === 'failed' ? 'alert' : 'status'} data-testid="memory-save-state">
      <span className="mc-save-t">{s.text}</span>
      {s.canSave ? <button type="button" className="mc-link" onClick={() => canvas.current?.save()} data-testid="memory-save-now">{s.phase === 'failed' ? '重试' : '保存'}</button> : null}
      {s.phase === 'dirty' || s.phase === 'failed' ? <button type="button" className="mc-link" onClick={() => canvas.current?.revert()} data-testid="memory-revert">还原</button> : null}
      {s.canUndo ? <button type="button" className="mc-link" onClick={() => canvas.current?.undo()} data-testid="memory-undo-save">撤销</button> : null}
    </div>
  );
};

export const MemoryCenter: React.FC<{ index: MemoryIndex; sub?: string }> = ({ index, sub }) => {
  const [sp, setSp] = useSearchParams();
  const navigate = useNavigate();
  const snap = useSnapshot();
  const link = parseLink(sub, sp);
  const [query, setQuery] = useState<string>('');
  // 挂载只拉全局记忆，搜索/短码定位再拉全量，展开话题记忆时按需拉取话题汇总，加载过后保留避免画面闪动
  const [deepOnce, setDeepOnce] = useState<boolean>(false);
  const [topicsOnce, setTopicsOnce] = useState<boolean>(false);
  const deep: boolean = deepOnce || !!query.trim() || !!link.code;
  const withTopics: boolean = topicsOnce || link.scope === 'topics';
  useEffect(() => {
    if (deep && !deepOnce) setDeepOnce(true);
    if (withTopics && !topicsOnce) setTopicsOnce(true);
  }, [deep, deepOnce, withTopics, topicsOnce]);
  const all = useMemo(() => keysToLoad(index), [index]);
  const keys = useMemo(() => keysOnDemand(all, { search: deep, topics: withTopics, scope: link.scope }), [all, deep, withTopics, link.scope]);
  const got = useMemoryKeys(keys);
  const snapProjects = useMemo(() => (snap.data?.projects ?? []).map((p: SnapshotProject) => ({ key: p.key, title: p.title, avatar: p.avatar, updated_at: p.updated_at })), [snap.data]);
  const pool: Pool = useMemo(() => {
    const base: Pool = poolOf(
      got.data['memory:global'] as MemoryGlobalData | undefined,
      got.data['memory:topics'] as MemoryTopicsData | undefined,
      keys.filter((k) => projectKeyOf(k.key)).map((k) => got.data[k.key] as MemoryProjectData | undefined),
    );
    // 挂载阶段不拉各专项数据键，用 index.scopes 与快照里的专项标题兜底，避免待审核迁移组丢失专项名
    const projects: Record<string, string> = {};
    for (const s of index.scopes) {
      if (s.key.startsWith('p:') && s.title) projects[s.key.slice(2)] = s.title;
    }
    for (const p of snapProjects) {
      if (p.title) projects[p.key] = p.title;
    }
    return { ...base, projects: { ...projects, ...base.projects } };
  }, [got.data, keys, index.scopes, snapProjects]);
  const { receipts, run, notice } = useMemoryActions(pool);
  const [saveState, setSaveState] = useState<SaveState>({ phase: 'idle', text: '', changed: 0, canSave: false, canUndo: false });
  const canvas = useRef<CanvasHandle | null>(null);

  const order: string[] = useMemo(() => index.scopes.filter((s) => s.key.startsWith('p:')).map((s) => s.key.slice(2)), [index.scopes]);
  const updated = useMemo(() => updatedOf(snap.data?.projects as Pick<SnapshotProject, 'key' | 'updated_at'>[] | undefined), [snap.data]);
  const hit: Located | null = useMemo(() => (link.code ? locate(pool, [], link.code) : null), [pool, link.code]);
  const needGlobal: boolean = !!index.revs['memory:global'];
  const needTopics: boolean = keys.some((k) => k.key === 'memory:topics');
  const topicsLoading: boolean = needTopics && got.data['memory:topics'] === undefined;
  const primaryMissing: boolean = (needGlobal && got.data['memory:global'] === undefined)
    || topicsLoading;
  const loadingNow: boolean = (got.loading && (primaryMissing || (!pool.entries.length && !pool.review.length)))
    || (snap.isLoading && !snap.data);
  const [primed, setPrimed] = useState<boolean>(!loadingNow);
  useEffect(() => {
    if (!loadingNow) setPrimed(true);
  }, [loadingNow]);
  // 仅首帧等待核心键与快照就绪，画完后锁定避免后台新键到达卸载编辑中的记忆画布
  const loading: boolean = !primed && loadingNow;
  const known: Set<string> = useMemo(() => new Set<string>([...order, ...snapProjects.map((p) => p.key)]), [order, snapProjects]);
  // 专项的记忆在专项页里（B3）：?scope=p:<专项>、?code=<专项里的短码> 带过去（专项在快照里才去，不然留在这里当搜索结果看）
  const away: string = useMemo(() => {
    const scope: string = link.scope.startsWith('p:') ? link.scope : link.code && !(hit?.decision) ? codeScope(pool, index.titles, link.code, known) : '';
    const id: string = scope.startsWith('p:') ? scope.slice(2) : '';
    return id && snapProjects.some((p) => p.key === id) ? projectMemoryHref(id, link.code) : '';
  }, [link.scope, link.code, hit, pool, index.titles, known, snapProjects]);
  useEffect(() => {
    if (away) navigate(away, { replace: true });
  }, [away, navigate]);

  // 链接进来：?code= 是规矩或资料就滚到画布上那一条并高亮，?scope= 打开那一组并滚过去，/settings/memory/review 滚到待审核块（数据到了才滚；每个链接只滚一次）
  const scrolled = useRef<string>('');
  useEffect(() => {
    if (loading) return;
    const want: string = link.review ? 'review' : link.code && hit && !hit.decision ? `code:${link.code}` : link.scope ? `scope:${link.scope}` : '';
    if (!want || scrolled.current === want) return;
    if (want.startsWith('code:')) {
      if (canvas.current?.reveal(link.code)) scrolled.current = want;
      return;
    }
    if (want.startsWith('scope:')) canvas.current?.openGroup(link.scope);
    window.requestAnimationFrame(() => {
      const el: HTMLElement | null = document.getElementById(link.review ? 'mc-review' : `mcg-${link.scope}`);
      if (!el) return;
      scrolled.current = want;
      el.scrollIntoView({ block: 'start' });
    });
  }, [link.review, link.scope, link.code, hit, loading, pool]);

  const setView = (view: '' | 'log'): void => {
    const q = new URLSearchParams(sp);
    q.delete('code');
    if (view) q.set('view', view);
    else q.delete('view');
    setSp(q);
  };
  const clearCode = (): void => {
    const q = new URLSearchParams(sp);
    q.delete('code');
    setSp(q, { replace: true });
  };

  const ctx: Ctx = { pool, index, receipts, run, focus: hit?.decision ? hit.entry.code : '' };
  const total: number = index.counts.rule + index.counts.decision + index.counts.note;
  const q: string = query.trim();
  // 搜索结果；?code= 是决定时，当作一条展开的搜索结果
  const asDecision: SearchHit | null = !q && hit?.decision ? decisionHit(pool, link.code) : null;
  const hits: SearchHit[] = useMemo(() => (q ? searchMemory(pool, index.titles, q) : []), [pool, index.titles, q]);
  // 搜索也搜常用路径（项目名、路径尾巴、用途、所在设备），点一条去「工作空间」并标出它
  const repos = PD.reposOf(useSettings().data?.data);
  const pathHits: PD.PathHit[] = useMemo(() => (q ? PD.searchPaths(repos, q) : []), [repos, q]);
  const shown: SearchHit[] = asDecision ? [asDecision] : hits;
  // 搜索结果：常用路径在最前，再是规矩与资料，“上次你答过”的决定在最后、多的折起（T994）
  const { main: mainHits, decisions: decisionHits } = useMemo(() => splitHits(shown), [shown]);
  const [allDecisions, setAllDecisions] = useState<boolean>(false);
  useEffect(() => setAllDecisions(false), [q]);
  const decisionsShown: SearchHit[] = allDecisions || asDecision ? decisionHits : decisionHits.slice(0, DECISIONS_SHOWN);
  /** 点搜索里在用的一条规矩或资料：回到画布、滚到那一条并短暂高亮；专项里的去专项页的「记忆」页签（B3） */
  const locateHit = (h: SearchHit): void => {
    const scope: string = h.entry ? scopeOfEntry(h.entry) : titleScope(index.titles.find((r) => r[0] === h.code), known);
    if (scope.startsWith('p:')) {
      navigate(projectMemoryHref(scope.slice(2), h.code));
      return;
    }
    setQuery('');
    window.requestAnimationFrame(() => {
      if (!canvas.current?.reveal(h.code)) toast('未在当前列表找到该条目（可能已收起或删除）');
    });
  };
  const hitRow = hitRowOf(ctx, locateHit, true);
  const searching: boolean = !!q || !!asDecision;
  // 待审核：常用路径建议和 AGENTS.md 建议归「工作空间」（Covey 分了才不画，v53 起；旧 Covey 照旧画在这里），这里的数也不算它们
  const split: boolean = PD.splitsWorkspace(index.counts);
  const reviewRows: MemoryReviewItem[] = useMemo(() => (split ? pool.review.filter((r: MemoryReviewItem) => !isWorkspaceReview(r)) : pool.review), [split, pool.review]);
  const todo: number = split ? PD.memoryPending(index.counts) : todoPending(index.counts);
  const elsewhere: number = split ? PD.workspacePending(index.counts) : 0;
  const onState = useCallback((s: SaveState) => setSaveState(s), []);
  const empty: boolean = !pool.entries.some((e) => e.kind !== 'decision' && e.status === 'active' && e.scope !== 'project') && !pool.review.length;
  const rows: ProjectRow[] = useMemo(() => projectRows(index.scopes, pool, snapProjects), [index.scopes, pool, snapProjects]);
  const topicCount: number = useMemo(() => {
    const c = index.scopes.find((x) => x.key === 'topics')?.counts;
    return c ? (c.rule || 0) + (c.note || 0) : 0;
  }, [index.scopes]);
  // 未加载话题记忆时，点击展开设置 ?scope=topics 触发按需拉取并滚动到话题分组
  const openTopics = (): void => {
    const q2 = new URLSearchParams(sp);
    q2.delete('code');
    q2.set('scope', 'topics');
    setSp(q2, { replace: true });
  };
  if (away) return <div className="mc mc-embed" data-testid="memory-center"><p className="mc-empty">去专项页…</p></div>;
  if (loading) {
    return (
      <div className="mc mc-embed" data-testid="memory-center">
        <div className="mc-skel" aria-busy="true" aria-label="正在读取记忆">
          <p className="mc-empty">读取中…</p>
        </div>
      </div>
    );
  }

  return (
        <div className="mc mc-embed" data-testid="memory-center">
          <p className="mc-intro" data-testid="memory-intro">
            跨任务的个人偏好和放行授权：怎么跟你配合、哪些事不用再问。这台机器的目录、工具和工程规范写在<Link to={PD.atHref('agents')}>「工作空间」</Link>的 AGENTS.md；各专项的记忆在各自的专项页里。
          </p>
          {link.log ? (
            <>
              <div className="mc-top">
                <button type="button" className="mc-link back" onClick={() => setView('')} data-testid="memory-back">‹ 返回列表</button>
                <h3 className="mc-h grow">记录</h3>
              </div>
              <LogView rows={pool.log} ctx={ctx} />
            </>
          ) : (
            <>
              <div className="mc-top">
                <label className="mc-search">
                  <Search aria-hidden="true" />
                  <input type="search" value={query} placeholder="搜全部记忆（含各专项、话题）" aria-label="搜索记忆" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)} />
                </label>
                <button type="button" className="mc-btn" onClick={() => { setQuery(''); window.requestAnimationFrame(() => canvas.current?.addLine(link.scope || 'global')); }} data-testid="memory-new"><Plus />记一条</button>
                <SaveBar s={saveState} canvas={canvas} />
              </div>
              {notice}
              {searching ? (
                <section className="mc-results" data-testid="memory-results">
                  {asDecision ? <div className="mc-focus"><span>打开的是你答过的一条决定</span><button type="button" className="mc-link" onClick={clearCode}>回到列表</button></div> : null}
                  {pathHits.length ? (
                    <>
                      <h3 className="mc-h mc-rh">常用路径 · {pathHits.length}</h3>
                      <ul className="mc-list" data-testid="memory-path-hits">
                        {pathHits.map((h: PD.PathHit) => (
                          <li key={`path:${h.name}`} className="mc-row">
                            <Link to={PD.pathHref(h.name)} className="mc-main" data-testid="memory-path-hit">
                              <span className="mc-t1"><span className="mc-title">{h.name}</span><span className="mc-off short">去工作空间</span></span>
                              <span className="mc-meta">{h.line}</span>
                            </Link>
                          </li>
                        ))}
                      </ul>
                    </>
                  ) : null}
                  {mainHits.length && (pathHits.length || decisionHits.length) ? <h3 className="mc-h mc-rh">规矩与资料 · {mainHits.length}</h3> : null}
                  {mainHits.length ? <ul className="mc-list" data-testid="memory-hits">{mainHits.map(hitRow)}</ul> : null}
                  {decisionHits.length && (pathHits.length || mainHits.length) ? <h3 className="mc-h mc-rh">上次你答过 · {decisionHits.length}</h3> : null}
                  {decisionHits.length ? <ul className="mc-list" data-testid="memory-decision-hits">{decisionsShown.map(hitRow)}</ul> : null}
                  {decisionHits.length > decisionsShown.length ? (
                    <button type="button" className="mc-link mc-more" onClick={() => setAllDecisions(true)} data-testid="memory-decisions-more">再看 {decisionHits.length - decisionsShown.length} 条答过的</button>
                  ) : null}
                  {!shown.length && !pathHits.length ? (
                    <p className="mc-empty" role="status">{got.loading ? '正在加载各专项记忆并搜索…' : `没有搜到“${q}”`}</p>
                  ) : got.loading ? (
                    <p className="mc-sub" role="status">正在加载其余专项记忆…</p>
                  ) : null}
                </section>
              ) : <ReviewBlock rows={reviewRows} ctx={ctx} elsewhere={elsewhere} defaultOpen={link.review} />}
              <MemoryCanvas ref={canvas} pool={pool} stale={got.stale} index={index} order={order} updated={updated} hidden={searching} onState={onState}
                scope="global" projects={snapProjects} />
              {!searching && empty ? (
                <p className="mc-empty">{total ? '还没有全局的规矩或资料。' : '还没有记忆。'}在对话里说“以后……”“记住……”就会记进来，也可以直接在上面添加。</p>
              ) : null}
              {!searching ? <ProjectIndex rows={rows} topics={topicCount} onTopics={needTopics ? null : openTopics} topicsLoading={topicsLoading} /> : null}
              {!searching ? <div className="mc-foot"><button type="button" className="mc-link" onClick={() => setView('log')} data-testid="memory-log-link">记录</button>{todo ? <span className="mc-sub">待审核 {todo}</span> : null}</div> : null}
            </>
          )}
        </div>
  );
};

/** 设置页右边的「记忆」（/settings/memory、/settings/memory/<sub>，sub 是 review、log 这些）：收到 memory:index 就是一页式记忆。
 *  「路径与设备」的旧下一级（paths、repos、devices、nodes）设置页先跳去「工作空间」，不到这里；旧 Covey（只推 v37 的 memory）由设置页照旧画 MainMemory */
export const MemoryPane: React.FC<{ sub?: string }> = ({ sub }) => {
  const { mode, index } = useMemoryMode();
  const idx = useMemoryIndex();
  if (mode === 'v43' && index) return <MemoryCenter index={index} sub={sub} />;
  return (
    <div className="mc mc-embed">
      {mode === 'loading' || idx.isLoading ? (
        <div className="mc-skel" aria-busy="true" aria-label="正在读取记忆">
          <p className="mc-empty">读取中…</p>
        </div>
      ) : <p className="mc-empty">记忆功能未开启，或尚未同步数据。</p>}
    </div>
  );
};

// compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到新地址；retire when 不再有旧链接在流通（不看 Covey 版本：现版 Covey 生成的都是新地址），目前保留
/** 以前的记忆页地址 /memory、/memory/<页签>：带着全部参数（code、scope、path、device、at、view……）一步跳到设置页里的「记忆」，
 *  路径与设备的几个（paths、repos、devices、nodes）跳到「工作空间」 */
const MemoryMoved: React.FC = () => {
  const { tab } = useParams<{ tab?: string }>();
  const loc = useLocation();
  return <Navigate to={PD.withSearch(PD.memoryMoved(tab), loc.search)} replace />;
};
export default MemoryMoved;
