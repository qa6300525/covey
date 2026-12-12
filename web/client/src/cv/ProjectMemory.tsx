import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';
import { Plus, Search } from 'lucide-react';
import type { MemoryEntry, MemoryGlobalData, MemoryIndex, MemoryProjectData, SnapshotProject } from '@shared/api.interface';
import { useMemoryIndex, useMemoryKeys, useMemoryMode, useSnapshot } from '@client/src/hooks/use-workbench';
import { MemoryCanvas, type CanvasHandle, type SaveState } from './MemoryCanvas.tsx';
import { ReviewBlock, SaveBar, useMemoryActions, type Ctx, hitRowOf } from './MemoryCenter.tsx';
import { decisionsOf, decisionWords, poolOf, projectMemoryLoading, reviewOf, searchMemory, splitHits, type KeyRev, type Pool, type SearchHit } from './memoryCenter';
import { mmdd } from './memoryShared';
import { batchOp, displayText, inScope, pendingConfirm, type CanvasScope } from './memoryCanvas';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { pref, setPref } from './lib';
import './memorycenter.css';
import './m/project-brief.css';

/* 专项页的「记忆」页签（B3，/projects/<专项>/memory）：页首一句说明、搜索框（只搜这个专项）、「＋ 记一条」和保存状态、这个专项的待审核
   （memory:global 的 review 里建议去处是它的）、只画这个专项的记忆画布（MemoryCanvas scope='p:<专项>'：你定的规矩、负责人记的、专项资料；
   提到全局、挪到别的专项从画布上拿掉并给能撤销的提示），最下面一节只读的「决定」（问题卡上答过的，要改就再问一次）。?code= 滚到那一条并高亮。
   数据：memory:index（侧栏本来就在轮询）、memory:p:<专项>、memory:global（待审核要它）。没收到 memory:index（旧 Covey）时说一句去设置里看。 */

const DECISIONS_FIRST = 8;

/** 手机上「待你确认」：负责人记下的规矩一条一行，每条两颗 44px 的按钮——「确认入规矩」（发 confirm，之后就是你定的规矩）、
 *  「忽略」（只在这台设备上不再列出来，规矩照旧按负责人记的用）。手机上拖不动画布里的条目，以前只有一句“可拖入「你定的规矩」确认” */
const IGNORED = (project: string): string => `pm.ignored.${project}`;
const PhonePending: React.FC<{ project: string; entries: MemoryEntry[]; run: Ctx['run'] }> = ({ project, entries, run }) => {
  const [ignored, setIgnored] = useState<Set<string>>(() => {
    try {
      const v: unknown = JSON.parse(pref(IGNORED(project), '[]'));
      return new Set<string>(Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);
    } catch {
      return new Set<string>();
    }
  });
  const [busy, setBusy] = useState<string>('');
  const rows: MemoryEntry[] = pendingConfirm(entries, project, ignored);
  if (!rows.length) return null;
  const ignore = (key: string): void => {
    const next = new Set<string>(ignored);
    next.add(key);
    setIgnored(next);
    setPref(IGNORED(project), JSON.stringify([...next]));
  };
  const take = (e: MemoryEntry): void => {
    setBusy(e.key);
    void run(e.key, batchOp([{ action: 'confirm', key: e.key, base: e.rev }]), '已确认入规矩').finally(() => setBusy(''));
  };
  return (
    <section className="pm-pend" data-testid="project-memory-pending">
      <h3>待你确认 · {rows.length} 条<small>负责人记下的规矩，确认后就是你定的</small></h3>
      {rows.map((e: MemoryEntry) => (
        <div key={e.key} className="pm-prow">
          <p>{displayText(e)}</p>
          {e.why ? <small>为什么：{e.why}</small> : null}
          <div className="pm-pacts">
            <button type="button" className="btn pri" disabled={busy === e.key} onClick={() => take(e)}>确认入规矩</button>
            <button type="button" className="btn" disabled={busy === e.key} onClick={() => ignore(e.key)}>忽略</button>
          </div>
        </div>
      ))}
    </section>
  );
};

/** 只读的「决定」一节：每条一行字，点开看出处和短码；多的收成“再看 N 条” */
const Decisions: React.FC<{ rows: MemoryEntry[]; focus: string }> = ({ rows, focus }) => {
  const [open, setOpen] = useState<boolean>(true);
  const [all, setAll] = useState<boolean>(false);
  const [one, setOne] = useState<string>('');
  const at: number = focus ? rows.findIndex((e) => e.code.toLowerCase() === focus.toLowerCase()) : -1;
  useEffect(() => {
    if (at < 0) return;
    setOpen(true);
    if (at >= DECISIONS_FIRST) setAll(true);
    setOne(rows[at].key);
  }, [at, rows]);
  if (!rows.length) return null;
  const shown: MemoryEntry[] = all ? rows : rows.slice(0, DECISIONS_FIRST);
  return (
    <section className="pm-dec" data-testid="project-decisions">
      <button type="button" className="mcv-sh" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={`mcv-chev${open ? ' open' : ''}`} aria-hidden="true" />
        <span className="mcv-st">决定 · {rows.length} 条</span>
        <span className="mcv-hint">你在问题卡上答的，负责人照着做；要改就再问一次</span>
      </button>
      {open ? (
        <ul className="pm-dlist">
          {shown.map((e: MemoryEntry) => {
            const on: boolean = one === e.key;
            const from: string = [e.origin?.topic_number ? `T${e.origin.topic_number}` : '', e.origin?.at ? mmdd(e.origin.at) : ''].filter(Boolean).join(' · ');
            return (
              <li key={e.key} id={`pm-d-${e.code}`} className={`pm-drow${focus && e.code.toLowerCase() === focus.toLowerCase() ? ' hit' : ''}`}>
                <button type="button" className="pm-dt" aria-expanded={on} onClick={() => setOne(on ? '' : e.key)}>
                  {decisionWords(e)}
                  {e.status === 'done' ? <span className="mc-off short">办完了</span> : null}
                </button>
                {on ? (
                  <p className="pm-dsub">
                    {e.why ? <>为什么：{e.why} · </> : null}
                    出处：{e.origin?.topic_key ? <Link to={`/topics/${encodeURIComponent(e.origin.topic_key)}`}>{from || '话题'}</Link> : from || '问题卡'}
                  </p>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {open && rows.length > shown.length ? (
        <button type="button" className="mc-link mc-more" onClick={() => setAll(true)}>再看 {rows.length - shown.length} 条</button>
      ) : null}
    </section>
  );
};

const Body: React.FC<{ p: SnapshotProject; index: MemoryIndex }> = ({ p, index }) => {
  const scope: CanvasScope = `p:${p.key}`;
  const [sp] = useSearchParams();
  const snap = useSnapshot();
  const pkey: string = `memory:p:${p.key}`;
  const keys: KeyRev[] = useMemo(() => {
    const out: KeyRev[] = [];
    if (index.revs['memory:global']) out.push({ key: 'memory:global', rev: index.revs['memory:global'] });
    if (index.revs[pkey]) out.push({ key: pkey, rev: index.revs[pkey] });
    return out;
  }, [index.revs, pkey]);
  const got = useMemoryKeys(keys);
  const pool: Pool = useMemo(() => {
    const base: Pool = poolOf(got.data['memory:global'] as MemoryGlobalData | undefined, undefined, [got.data[pkey] as MemoryProjectData | undefined]);
    return { ...base, projects: { ...base.projects, [p.key]: base.projects[p.key] || p.title } };
  }, [got.data, pkey, p.key, p.title]);
  const mine: MemoryEntry[] = useMemo(() => pool.entries.filter((e) => inScope(e, scope)), [pool, scope]);
  const review = useMemo(() => reviewOf(pool.review, scope), [pool.review, scope]);
  const decisions: MemoryEntry[] = useMemo(() => decisionsOf(mine), [mine]);
  const others = useMemo(() => (snap.data?.projects ?? []).filter((x: SnapshotProject) => x.key !== p.key).map((x: SnapshotProject) => ({ key: x.key, title: x.title })), [snap.data, p.key]);
  const order: string[] = useMemo(() => [p.key], [p.key]);
  const updated: Record<string, number> = useMemo(() => ({}), []);
  const { receipts, run, notice } = useMemoryActions(pool);
  const canvas = useRef<CanvasHandle | null>(null);
  const [query, setQuery] = useState<string>('');
  const [saveState, setSaveState] = useState<SaveState>({ phase: 'idle', text: '', changed: 0, canSave: false, canUndo: false });
  const onState = useCallback((s: SaveState) => setSaveState(s), []);
  const loadingNow: boolean = projectMemoryLoading({
    revs: index.revs,
    projectKey: p.key,
    loaded: got.data,
    fetching: got.loading,
    mineCount: mine.length,
    reviewCount: review.length,
  });
  const [primed, setPrimed] = useState<boolean>(!loadingNow);
  useEffect(() => {
    if (!loadingNow) setPrimed(true);
  }, [loadingNow]);
  // 仅首帧等待当前专项键与全局待审核键到位，渲染后锁定避免后台增量刷新卸载编辑中的画布
  const loading: boolean = !primed && loadingNow;
  const code: string = (sp.get('code') ?? '').trim().slice(0, 32);
  const target: MemoryEntry | undefined = code ? mine.find((e) => e.code.toLowerCase() === code.toLowerCase()) : undefined;
  const ctx: Ctx = { pool, index, receipts, run, focus: '' };

  // ?code=：规矩、资料滚到画布上那一条并高亮，决定滚到「决定」一节里那一条（数据到了才滚，每个链接只滚一次）
  const scrolled = useRef<string>('');
  useEffect(() => {
    if (loading || !code || scrolled.current === code || !target) return;
    if (target.kind === 'decision') {
      window.requestAnimationFrame(() => {
        const el: HTMLElement | null = document.getElementById(`pm-d-${target.code}`);
        if (!el) return;
        scrolled.current = code;
        el.scrollIntoView({ block: 'center' });
      });
      return;
    }
    if (canvas.current?.reveal(code)) scrolled.current = code;
  }, [code, target, loading, pool]);

  const q: string = query.trim();
  const hits: SearchHit[] = useMemo(() => (q ? searchMemory({ ...pool, entries: mine }, null, q) : []), [pool, mine, q]);
  const { main, decisions: dhits } = useMemo(() => splitHits(hits), [hits]);
  const locateHit = (h: SearchHit): void => {
    setQuery('');
    window.requestAnimationFrame(() => {
      if (!canvas.current?.reveal(h.code)) toast('这一条不在画布上（可能刚收起或删掉了）');
    });
  };
  const hitRow = hitRowOf(ctx, locateHit, false);
  const desktop: boolean = useIsDesktop();
  const empty: boolean = !mine.some((e) => e.status === 'active') && !review.length;

  if (loading) {
    return (
      <div className="mc pm" data-testid="project-memory">
        <div className="mc-skel" aria-busy="true" aria-label="正在读取记忆">
          <p className="mc-empty">读取中…</p>
        </div>
      </div>
    );
  }

  return (
    <div className="mc pm" data-testid="project-memory">
      <p className="mc-intro">
        只管这个专项：负责人和这个专项的话题开工时带上，管家派活时也挑给它们。全局的偏好和授权在<Link to="/settings/memory">「设置 → 记忆」</Link>，这台机器的环境写在主目录的 AGENTS.md。
      </p>
      <div className="mc-top">
        <label className="mc-search">
          <Search aria-hidden="true" />
          <input type="search" value={query} placeholder="搜这个专项的记忆" aria-label="搜这个专项的记忆" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)} />
        </label>
        <button type="button" className="mc-btn" onClick={() => { setQuery(''); window.requestAnimationFrame(() => canvas.current?.addLine(scope)); }} data-testid="memory-new"><Plus />记一条</button>
        <SaveBar s={saveState} canvas={canvas} />
      </div>
      {notice}
      {q ? (
        <section className="mc-results" data-testid="memory-results">
          {main.length ? <ul className="mc-list" data-testid="memory-hits">{main.map(hitRow)}</ul> : null}
          {dhits.length ? <h3 className="mc-h mc-rh">上次你答过 · {dhits.length}</h3> : null}
          {dhits.length ? <ul className="mc-list">{dhits.map(hitRow)}</ul> : null}
          {!hits.length ? <p className="mc-empty">这个专项里没有搜到“{q}”</p> : null}
        </section>
      ) : <ReviewBlock rows={review} ctx={ctx} />}
      {!q && !desktop ? <PhonePending project={p.key} entries={mine} run={run} /> : null}
      <MemoryCanvas ref={canvas} pool={pool} stale={got.stale} index={index} order={order} updated={updated} hidden={!!q} onState={onState}
        scope={scope} projects={others} />
      {!q ? <Decisions rows={decisions} focus={target?.kind === 'decision' ? code : ''} /> : null}
      {!q && empty ? <p className="mc-empty">这个专项还没有记忆。在负责人或这个专项的话题里说“以后……”“记住……”，或直接在上面一节里写。</p> : null}
    </div>
  );
};

/** 专项页的「记忆」页签 */
export const ProjectMemory: React.FC<{ p: SnapshotProject }> = ({ p }) => {
  // compat(v37 旧记忆页，L1)：Covey 没推 memory:index 时退回旧键 memory、画旧的设置页「记忆」MainMemory；retire when 在用的 Covey 都报到数据约定 ≥ v43（docs/compat.md 版本握手），再预告一个版本后删
  const { mode, index } = useMemoryMode();
  const idx = useMemoryIndex();
  return (
    <div className="pm-scroll">
      {mode === 'v43' && index ? <Body key={p.key} p={p} index={index} /> : (
        <div className="mc pm">
          {mode === 'loading' || idx.isLoading ? (
            <div className="mc-skel" aria-busy="true" aria-label="正在读取记忆">
              <p className="mc-empty">读取中…</p>
            </div>
          ) : mode === 'v37' ? (
            <p className="mc-empty">这个版本的 Covey 还不能按专项看记忆，去<Link to="/settings/memory">「设置 → 记忆」</Link>看。</p>
          ) : <p className="mc-empty">记忆没开，或者 Covey 还没推送记忆。</p>}
        </div>
      )}
    </div>
  );
};
export default ProjectMemory;
