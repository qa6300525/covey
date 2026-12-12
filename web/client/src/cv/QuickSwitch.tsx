/* ⌘K 快速切换（数据约定 v68）：居中一个框，支持 @负责人 / 作用域范围胶囊即时过滤，打字秒出本地话题（含已折叠更早）、专项、页面和记忆，
 * 停笔约 0.2 秒再问服务端补对话正文和超过 30 天的归档话题。↑↓ 选、回车打开、⌘1–9 直达前 9 项、⌘回车去搜索页、Esc 关。
 * 怎么筛怎么排在 quickSwitch.ts，这里只管画和键盘。 */
import React, { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { ArrowRight, Clock, Columns2, FileText, FolderKanban, History, LayoutGrid, Search, StickyNote, X } from 'lucide-react';
import type { SearchResult, SnapshotProject } from '@shared/api.interface';
import { searchTerms } from '@shared/search';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { hoverPrefetch, useMemoryIndex, useSearchResult, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { prefetchTurns } from '@client/src/hooks/use-prefetch';
import { hoverProject, prefetchProject } from '@client/src/hooks/use-project';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { codeHref, hrefIn, KIND_WORD, kindOf } from './memoryCenter';
import { pluginsSupported } from './plugins';
import { collectWorkbenchApps, orderWorkbenchApps, useWorkbenchAppsPrefs, type WorkbenchAppItem } from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import {
  flatItems,
  keepActiveAfterExpand,
  parseAtScope,
  QUICK_SCOPED_RENDER_BATCH,
  quickSections,
  sliceVisibleSections,
  stepQuickSwitchIndex,
  type QuickItem,
  type QuickScope,
  type QuickSection,
  type VisibleQuickSection,
} from './quickSwitch';
import { getSearchIndex, searchMemoryIndexed, type IndexedProject, type SnapshotSearchIndex } from './searchIndex';
import { openQuestionKeys } from './topicSelectors';
import { Marked } from './Marked';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Dot } from './ui';
import { preloadRoute } from './pages';
import { isMacPlatform } from './workTabs';
import { focusedPaneOf, MIN_SPLIT_VIEWPORT_W, openTargetBeside, openTargetInGroup, openWorkTabPermanent, paneTargetPath, parsePaneTarget, targetToWorkTab, useSplitViewport } from './splitLayout';

/* 开关放在模块里：⌘K、侧栏的按钮、手机话题页的搜索都能叫它；支持可选初始作用域 */
let opened = false;
let initialScope: QuickScope = 'all';
const subs = new Set<() => void>();
const setOpened = (v: boolean, scope: QuickScope = 'all'): void => {
  initialScope = v ? scope : 'all';
  if (opened === v) return;
  opened = v;
  subs.forEach((f: () => void) => f());
};
export const openQuickSwitch = (scope: QuickScope = 'all'): void => setOpened(true, scope);
/** 快切弹窗当前是否打开（供顶栏工作标签快捷键避让，避免 ⌘1–9 双触发） */
export const isQuickSwitchOpen = (): boolean => opened;
const useOpened = (): boolean =>
  useSyncExternalStore(
    (cb: () => void) => {
      subs.add(cb);
      return () => subs.delete(cb);
    },
    () => opened,
  );

/** 停笔多久再问服务端 */
const DEBOUNCE_MS = 220;

const ICONS: Record<QuickItem['kind'], React.ReactNode> = {
  topic: null,
  project: <FolderKanban aria-hidden="true" />,
  app: <LayoutGrid aria-hidden="true" />,
  page: <LayoutGrid aria-hidden="true" />,
  memory: <StickyNote aria-hidden="true" />,
  turn: <FileText aria-hidden="true" />,
  archive: <History aria-hidden="true" />,
  all: <Search aria-hidden="true" />,
};

export interface ScopeChipOption {
  scope: QuickScope;
  label: string;
  avatar?: string;
}

export interface QuickSwitchSearchState {
  scope: QuickScope;
  setScope: React.Dispatch<React.SetStateAction<QuickScope>>;
  q: string;
  setQ: React.Dispatch<React.SetStateAction<string>>;
  effectiveQ: string;
  parsed: ReturnType<typeof parseAtScope>;
  scopeOptions: ScopeChipOption[];
  activeScopeOpt: ScopeChipOption | undefined;
  sections: QuickSection[];
  items: QuickItem[];
  terms: ReturnType<typeof searchTerms>;
  waiting: boolean;
  server: SearchResult | null;
  hasButler: boolean;
  projects: readonly SnapshotProject[];
  pickScope: (next: QuickScope, focusEl?: HTMLInputElement | null) => void;
  handleInputChange: (val: string, isComposing?: boolean) => void;
  reset: () => void;
}

/** ⌘K 实时过滤内核（本地索引 + @负责人作用域 + 220ms 服务端补搜） */
export function useQuickSwitchSearch(startScope: QuickScope = 'all', enabled = true): QuickSwitchSearchState {
  const [scope, setScope] = useState<QuickScope>(startScope);
  const [q, setQ] = useState<string>('');
  const [asked, setAsked] = useState<string>('');
  const { data: snap } = useSnapshot();
  const ops = useSettings().data?.data?.ops;
  const pluginsIdx = usePluginsIndex(enabled && pluginsSupported(ops), false);
  const appsPrefs = useWorkbenchAppsPrefs();
  const apps: readonly WorkbenchAppItem[] = useMemo(
    () => (pluginsSupported(ops) ? orderWorkbenchApps(collectWorkbenchApps(pluginsIdx.data?.data), appsPrefs.order) : []),
    [ops, pluginsIdx.data?.data, appsPrefs.order],
  );
  const memIdx = useMemoryIndex().data?.data;
  const [now] = useState<number>(() => Math.floor(Date.now() / 1000));
  const deferredQ: string = useDeferredValue(q);
  const deferredScope: QuickScope = useDeferredValue(scope);

  const projects: readonly SnapshotProject[] = useMemo(() => snap?.projects ?? [], [snap?.projects]);
  const topics = useMemo(() => snap?.topics ?? [], [snap?.topics]);
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const searchIndex: SnapshotSearchIndex = useMemo(
    () => getSearchIndex(topics, projects, qKeys, now),
    [topics, projects, qKeys, now],
  );
  const hasButler: boolean = Boolean(snap?.butler_key);
  const parsed = useMemo(
    () => (scope === 'all' ? parseAtScope(q, projects, hasButler, searchIndex.projects) : { scope: null, rest: q, prefix: null }),
    [scope, q, projects, hasButler, searchIndex.projects],
  );
  const effectiveQ: string = (scope === 'all' ? parsed.rest : q).trim();
  const deferredParsed = useMemo(
    () => (deferredScope === 'all' ? parseAtScope(deferredQ, projects, hasButler, searchIndex.projects) : { scope: null, rest: deferredQ, prefix: null }),
    [deferredScope, deferredQ, projects, hasButler, searchIndex.projects],
  );
  const deferredEffectiveQ: string = (deferredScope === 'all' ? deferredParsed.rest : deferredQ).trim();

  const scopeOptions: ScopeChipOption[] = useMemo(() => {
    const out: ScopeChipOption[] = [{ scope: 'all', label: '全部负责人' }];
    if (hasButler) out.push({ scope: 'butler', label: '管家', avatar: 'butler' });
    for (const ip of searchIndex.projects) {
      out.push({ scope: ip.key, label: ip.project.title, avatar: ip.project.avatar });
    }
    if (parsed.prefix !== null) {
      const pfx: string = parsed.prefix.toLowerCase();
      return out.filter((o: ScopeChipOption) => {
        if (o.scope === 'all') return !pfx;
        if (o.scope === 'butler') return '管家'.includes(pfx) || 'butler'.includes(pfx);
        const ip: IndexedProject | undefined = searchIndex.projects.find((x: IndexedProject) => x.key === o.scope);
        return ip ? ip.titleLower.includes(pfx) || ip.keyLower.includes(pfx) : false;
      }).slice(0, 8);
    }
    return out.slice(0, 8);
  }, [hasButler, searchIndex.projects, parsed.prefix]);

  const activeScopeOpt: ScopeChipOption | undefined = useMemo(() => {
    if (scope === 'all') return undefined;
    if (scope === 'butler') return { scope: 'butler', label: '管家', avatar: 'butler' };
    const p: SnapshotProject | undefined = searchIndex.projectMap.get(scope);
    return p ? { scope: p.key, label: p.title, avatar: p.avatar } : undefined;
  }, [scope, searchIndex.projectMap]);

  useEffect(() => {
    if (!enabled) {
      setAsked('');
      return undefined;
    }
    const id: number = window.setTimeout(() => setAsked(effectiveQ), DEBOUNCE_MS);
    return () => window.clearTimeout(id);
  }, [effectiveQ, enabled]);
  const { data: found, isFetching } = useSearchResult(enabled ? asked : '');
  const server: SearchResult | null = enabled && asked && asked === effectiveQ ? found ?? null : null;
  const sections: QuickSection[] = useMemo(() => {
    if (!enabled) return [];
    const mem = memIdx?.on && deferredEffectiveQ && deferredScope === 'all'
      ? searchMemoryIndexed(memIdx.titles, deferredEffectiveQ, 4, searchIndex.projectIds)
      : [];
    return quickSections({
      q: deferredScope === 'all' ? deferredQ : deferredEffectiveQ,
      scope: deferredScope,
      topics,
      projects,
      hasButler,
      server,
      now,
      index: searchIndex,
      qKeys,
      apps,
      memory: mem.map((m) => ({ code: m.code, title: m.title, kind: KIND_WORD[kindOf(m)], to: m.scope ? hrefIn(m.scope, m.code) : codeHref(m.code) })),
    });
  }, [enabled, deferredQ, deferredEffectiveQ, deferredScope, topics, projects, hasButler, memIdx, server, now, searchIndex, qKeys, apps]);
  const items: QuickItem[] = useMemo(() => flatItems(sections), [sections]);
  const terms = useMemo(() => searchTerms(deferredEffectiveQ), [deferredEffectiveQ]);

  const pickScope = (next: QuickScope, focusEl?: HTMLInputElement | null): void => {
    setScope(next);
    if (q.trimStart().startsWith('@')) setQ('');
    focusEl?.focus();
  };

  const handleInputChange = (val: string, isComposing = false): void => {
    if (scope === 'all' && !isComposing) {
      const hit = parseAtScope(val, projects, hasButler, searchIndex.projects);
      if (hit.scope) {
        setScope(hit.scope);
        setQ(hit.rest);
        return;
      }
    }
    setQ(val);
  };

  const reset = (): void => {
    setScope('all');
    setQ('');
    setAsked('');
  };

  const waiting: boolean = enabled && !!effectiveQ && (asked !== effectiveQ || (isFetching && !server));
  return {
    scope,
    setScope,
    q,
    setQ,
    effectiveQ,
    parsed,
    scopeOptions,
    activeScopeOpt,
    sections,
    items,
    terms,
    waiting,
    server,
    hasButler,
    projects,
    pickScope,
    handleInputChange,
    reset,
  };
}

interface QuickRowProps {
  it: QuickItem;
  n: number;
  selected: boolean;
  terms: ReturnType<typeof searchTerms>;
  mac: boolean;
  desktop: boolean;
  qc: QueryClient;
  onHoverIndex: (idx: number) => void;
  onGo: (it: QuickItem) => void;
  onGoSplit: (it: QuickItem) => void;
}

const QuickRow = React.memo<QuickRowProps>(function QuickRow({
  it,
  n,
  selected,
  terms,
  mac,
  desktop,
  qc,
  onHoverIndex,
  onGo,
  onGoSplit,
}) {
  const prefetch = useMemo(() => {
    if (it.kind === 'topic' && it.to.startsWith('/topics/')) return hoverPrefetch(qc, it.id.slice(2));
    if (it.kind === 'project' && it.to.startsWith('/projects/')) return hoverProject(qc, it.id.slice(2));
    return {};
  }, [qc, it.kind, it.to, it.id]);
  const canSplit: boolean = useMemo(
    () => Boolean(desktop && it.kind !== 'all' && !it.externalUrl && parsePaneTarget(it.to)),
    [desktop, it.kind, it.externalUrl, it.to],
  );
  return (
    <div
      id={`qs-${n}`}
      data-i={n}
      role="option"
      aria-selected={selected}
      className={`qs-row${selected ? ' on' : ''}${it.kind === 'all' ? ' all' : ''}`}
      onMouseMove={() => { if (!selected) onHoverIndex(n); }}
      onClick={() => onGo(it)}
      data-testid={`qs-${it.kind}`}
      {...prefetch}
    >
      <span className="qs-ic">
        {it.number ? <TopicBadge number={it.number} /> : it.kind === 'app' && it.icon ? <WorkbenchIcon name={it.icon} /> : ICONS[it.kind]}
      </span>
      <span className="qs-t">
        <b><Marked text={it.title} terms={terms} /></b>
        {it.sub ? <em><Marked text={it.sub} terms={terms} /></em> : null}
      </span>
      <span className="qs-m">
        {it.tone ? <Dot tone={it.tone} /> : null}
        {it.meta}
        {it.fetch ? <span className="qs-fetch">取回</span> : null}
        {n < 9 && it.kind !== 'all' ? <kbd className="qs-num">{mac ? `⌘${n + 1}` : `Ctrl+${n + 1}`}</kbd> : null}
      </span>
      {canSplit ? (
        <button
          type="button"
          className="qs-split-btn"
          data-testid="qs-split-btn"
          aria-label={`在旁边打开 ${it.title}`}
          title={`在旁边打开（${mac ? '⌥回车' : 'Alt+回车'}）`}
          onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
          onClick={(e: React.MouseEvent) => {
            e.preventDefault();
            e.stopPropagation();
            onGoSplit(it);
          }}
        >
          <Columns2 aria-hidden="true" />
        </button>
      ) : null}
      {selected ? <ArrowRight className="qs-go" aria-hidden="true" /> : null}
    </div>
  );
});

/** onClose(false)：去了别的页，焦点不回原处（原处多半在藏起来的页里） */
const Panel: React.FC<{ startScope: QuickScope; onClose: (restore?: boolean) => void }> = ({ startScope, onClose }) => {
  const nav = useNavigate();
  const qc = useQueryClient();
  const desktop: boolean = useIsDesktop();
  const { viewportWidth } = useSplitViewport();
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const qs = useQuickSwitchSearch(startScope, true);
  const { scope, setScope, q, effectiveQ, parsed, scopeOptions, activeScopeOpt, sections, terms, waiting, server, hasButler, projects } = qs;
  const [active, setActive] = useState<number>(0);
  const [renderLimit, setRenderLimit] = useState<number>(QUICK_SCOPED_RENDER_BATCH);
  const composing = useRef<boolean>(false);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const navMoved = useRef<boolean>(false);

  const sliced = useMemo(() => sliceVisibleSections(sections, renderLimit), [sections, renderLimit]);
  const visibleSections: readonly VisibleQuickSection[] = sliced.sections;
  const visibleItems: QuickItem[] = useMemo(() => flatItems(visibleSections), [visibleSections]);
  const pick: number = Math.min(active, Math.max(visibleItems.length - 1, 0));
  const loadMore = (): void => {
    const nextLimit: number = renderLimit + QUICK_SCOPED_RENDER_BATCH;
    setRenderLimit(nextLimit);
    setActive(keepActiveAfterExpand(sections, renderLimit, nextLimit, pick));
  };

  useEffect(() => {
    navMoved.current = false;
    setActive(0);
    setRenderLimit(QUICK_SCOPED_RENDER_BATCH);
    if (list.current) list.current.scrollTop = 0;
  }, [q, scope]);
  useEffect(() => {
    if (!navMoved.current) return;
    list.current?.querySelector<HTMLElement>(`[data-i="${pick}"]`)?.scrollIntoView({ block: 'nearest' });
  }, [pick, visibleItems.length]);

  // 键盘上下选中停顿 120ms 后接入统一预取队列，按回车时首屏数据与目标分包均已热好
  const pickedItem: QuickItem | undefined = visibleItems[pick];
  useEffect(() => {
    if (!pickedItem) return undefined;
    const id: number = window.setTimeout(() => {
      if (pickedItem.kind === 'topic' && pickedItem.to.startsWith('/topics/')) {
        prefetchTurns(qc, pickedItem.id.slice(2));
      } else if (pickedItem.kind === 'project' && pickedItem.to.startsWith('/projects/')) {
        prefetchProject(qc, pickedItem.id.slice(2));
      }
    }, 120);
    return () => window.clearTimeout(id);
  }, [pickedItem, qc]);

  const pickScope = (next: QuickScope): void => qs.pickScope(next, input.current);
  const handleInputChange = (val: string): void => qs.handleInputChange(val, composing.current);

  const go = useCallback((it: QuickItem | undefined): void => {
    if (!it) return;
    onClose(false);
    if (it.externalUrl) {
      window.open(it.externalUrl, '_blank', 'noopener,noreferrer');
      return;
    }
    preloadRoute(it.to);
    if (desktop) {
      const target = parsePaneTarget(it.to);
      if (target) {
        const wt = targetToWorkTab(target);
        if (wt) openWorkTabPermanent(wt);
        const { state: nextState } = openTargetInGroup(target);
        void nav(paneTargetPath(focusedPaneOf(nextState).target));
        return;
      }
    }
    nav(it.to);
  }, [desktop, nav, onClose]);

  const goSplit = useCallback((it: QuickItem | undefined): void => {
    if (!it || !desktop) return;
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      go(it);
      return;
    }
    const target = parsePaneTarget(it.to);
    if (!target) {
      go(it);
      return;
    }
    onClose(false);
    preloadRoute(it.to);
    const wt = targetToWorkTab(target);
    if (wt) openWorkTabPermanent(wt);
    const nextState = openTargetBeside(target);
    void nav(paneTargetPath(focusedPaneOf(nextState).target));
  }, [desktop, viewportWidth, go, nav, onClose]);

  const onDialogKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.nativeEvent.isComposing || composing.current || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      onClose();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && /^[1-9]$/u.test(e.key)) {
      e.preventDefault();
      e.stopPropagation();
      const target: QuickItem | undefined = visibleItems[Number(e.key) - 1];
      if (target && target.kind !== 'all') go(target);
    }
  };

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>): void => {
    if (e.nativeEvent.isComposing || composing.current || e.keyCode === 229) return;
    if (e.key === 'Backspace' && !q && scope !== 'all') {
      e.preventDefault();
      setScope('all');
      return;
    }
    if (e.key === 'Tab' && parsed.prefix !== null) {
      const cand: ScopeChipOption | undefined = scopeOptions.find((o: ScopeChipOption) => o.scope !== 'all');
      if (cand) {
        e.preventDefault();
        pickScope(cand.scope);
        return;
      }
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      navMoved.current = true;
      const step = stepQuickSwitchIndex(sections, renderLimit, pick, e.key === 'ArrowDown' ? 1 : -1);
      if (step.renderLimit !== renderLimit) setRenderLimit(step.renderLimit);
      setActive(step.active);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== 'Enter') return;
    e.preventDefault();
    if (parsed.prefix !== null) {
      const cand: ScopeChipOption | undefined = scopeOptions.find((o: ScopeChipOption) => o.scope !== 'all');
      if (cand) pickScope(cand.scope);
      return;
    }
    if ((e.metaKey || e.ctrlKey) && effectiveQ) {
      onClose(false);
      nav(`/search?q=${encodeURIComponent(effectiveQ)}`);
      return;
    }
    if (desktop && e.altKey && !e.metaKey && !e.ctrlKey && !e.shiftKey) {
      goSplit(visibleItems[pick]);
      return;
    }
    go(visibleItems[pick]);
  };
  let i = -1;
  return (
    <div className="qs-inner" onKeyDown={onDialogKey}>
      <label className="qs-in">
        <Search aria-hidden="true" />
        {activeScopeOpt ? (
          <span className="qs-chip" data-testid="qs-scope-chip">
            {activeScopeOpt.avatar ? <RoleAvatar name={activeScopeOpt.avatar} size={14} /> : null}
            <span className="qs-chip-t">{activeScopeOpt.label}</span>
            <button
              type="button"
              className="qs-chip-x"
              aria-label="清除负责人范围"
              onClick={(e: React.MouseEvent) => {
                e.preventDefault();
                setScope('all');
                input.current?.focus();
              }}
            >
              <X aria-hidden="true" />
            </button>
          </span>
        ) : null}
        <input
          ref={input}
          autoFocus
          value={q}
          placeholder={activeScopeOpt ? (activeScopeOpt.scope === 'butler' ? '搜管家话题、T 号或正文…' : '搜本组话题、T 号或正文…') : '搜话题、专项、T 号或输入 @负责人'}
          aria-label="快速切换"
          role="combobox"
          aria-expanded="true"
          aria-controls="qs-list"
          aria-activedescendant={visibleItems.length ? `qs-${pick}` : undefined}
          onCompositionStart={() => { composing.current = true; }}
          onCompositionEnd={(e: React.CompositionEvent<HTMLInputElement>) => {
            composing.current = false;
            handleInputChange(e.currentTarget.value);
          }}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => handleInputChange(e.target.value)}
          onKeyDown={onKey}
        />
        <kbd>Esc</kbd>
      </label>
      {hasButler || projects.length > 0 ? (
        <div className="qs-scopes" role="group" aria-label="负责人范围筛选" data-testid="qs-scopes">
          <div className="qs-scopes-list">
            {scopeOptions.length > 0 ? scopeOptions.map((opt: ScopeChipOption) => {
              const on: boolean = scope === opt.scope;
              return (
                <button
                  key={opt.scope}
                  type="button"
                  className={`qs-scope-btn${on ? ' on' : ''}`}
                  aria-pressed={on}
                  data-testid={`qs-scope-${opt.scope === 'all' ? 'all' : opt.scope === 'butler' ? 'butler' : 'project'}`}
                  onClick={() => pickScope(opt.scope)}
                >
                  {opt.avatar ? <RoleAvatar name={opt.avatar} size={14} /> : null}
                  <span>{opt.label}</span>
                </button>
              );
            }) : (
              <span className="qs-scopes-none" data-testid="qs-scope-nomatch">没有匹配的负责人 “@{parsed.prefix}”</span>
            )}
          </div>
        </div>
      ) : null}
      <div
        className="qs-list"
        id="qs-list"
        role="listbox"
        ref={list}
        aria-label="结果"
        onScroll={(e: React.UIEvent<HTMLDivElement>) => {
          if (!sliced.hasMore) return;
          const el: HTMLDivElement = e.currentTarget;
          if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) loadMore();
        }}
      >
        {visibleSections.map((s: VisibleQuickSection) => (
          <div key={s.key} className="qs-sec" role="group" aria-label={s.label || '全部结果'}>
            {s.label ? (
              <div className="qs-h">
                <span>{s.label}</span>
                {s.hint ? <span className="qs-h-hint">{s.hint}</span> : null}
              </div>
            ) : null}
            {s.items.map((it: QuickItem) => {
              i += 1;
              const n: number = i;
              return (
                <QuickRow
                  key={it.id}
                  it={it}
                  n={n}
                  selected={n === pick}
                  terms={terms}
                  mac={mac}
                  desktop={desktop}
                  qc={qc}
                  onHoverIndex={setActive}
                  onGo={go}
                  onGoSplit={goSplit}
                />
              );
            })}
            {s.hiddenCount > 0 ? (
              <button
                type="button"
                className="qs-load-more"
                data-testid="qs-load-more"
                onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
                onClick={() => {
                  loadMore();
                  input.current?.focus();
                }}
              >
                继续显示更多（还有 {s.hiddenCount} 条）
              </button>
            ) : null}
          </div>
        ))}
        {effectiveQ && !visibleItems.some((x: QuickItem) => x.kind !== 'all') && !waiting ? <p className="qs-empty">没有找到。试试别的词，或按 {mac ? '⌘回车' : 'Ctrl+回车'} 去搜索页。</p> : null}
        {!effectiveQ && scope !== 'all' && !visibleItems.length ? <p className="qs-empty" data-testid="qs-scope-empty">当前范围里还没有本地话题，输入关键词可穿透历史归档。</p> : null}
      </div>
      <div className="qs-foot">
        <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
        <span><kbd>回车</kbd> 打开</span>
        {desktop ? <span><kbd>{mac ? '⌥' : 'Alt'}</kbd><kbd>回车</kbd> 旁边打开</span> : null}
        <span><kbd>{mac ? '⌘' : 'Ctrl'}</kbd><kbd>1–9</kbd> 直达</span>
        <span><kbd>{mac ? '⌘' : 'Ctrl'}</kbd><kbd>回车</kbd> 全部结果</span>
        {/* “@ 切换范围”和其它按键提示放在底栏：放在胶囊那一行右端时，横向滚动的最后一个胶囊被裁在它旁边，像被它盖住了半截 */}
        {hasButler || projects.length > 0 ? <span data-testid="qs-scope-tip"><kbd>@</kbd> 切换范围</span> : null}
        <span className="qs-state" aria-live="polite">{waiting ? <><Clock aria-hidden="true" />在搜对话与归档…</> : server?.more ? '对话只列了最近的会话' : ''}</span>
      </div>
    </div>
  );
};

/** 挂在外壳上：⌘K / Ctrl+K 开关；由 Base UI Dialog 管焦点陷阱、Esc、遮罩与路由变更自动关闭 */
export const QuickSwitch: React.FC = () => {
  const open: boolean = useOpened();
  const restore = useRef<boolean>(true);
  useEffect(() => {
    const on = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        restore.current = true;
        setOpened(!opened, 'all');
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, []);
  const close = useCallback((again: boolean = true): void => {
    restore.current = again;
    setOpened(false);
  }, []);
  // 选中一项跳走（路由变了才关）：面板和遮罩当场消失，不在新页面上再淡出 250ms；Esc、点遮罩关照常淡出
  const [jumping, setJumping] = useState<boolean>(false);
  useEffect(() => {
    if (open) setJumping(false);
  }, [open]);
  return (
    <>
      <RouteCloseGuard
        open={open}
        onClose={() => {
          setJumping(true);
          close(false);
        }}
      />
      <Dialog open={open} onOpenChange={(next) => { if (!next) close(true); }}>
        <DialogContent
          title="快速切换"
          hideHeader
          noPadding
          position="top"
          zLayer="command"
          size="lg"
          className={jumping ? 'qs transition-none' : 'qs'}
          backdropClassName={jumping ? 'qs-scrim transition-none' : 'qs-scrim'}
          data-testid="quick-switch"
          aria-label="快速切换"
          finalFocus={() => {
            const shouldRestore: boolean = restore.current;
            restore.current = true;
            return shouldRestore;
          }}
        >
          {open ? <Panel startScope={initialScope} onClose={close} /> : null}
        </DialogContent>
      </Dialog>
    </>
  );
};
