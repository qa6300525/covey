/**
 * W50 UI-A4：⌘K 0ms 本地快照命令面板。
 * - 挂载入口与 Props 保持与 Shell.tsx 完全兼容（不改动 Shell.tsx）；
 * - 0ms 基于本地 snapshot 过滤话题、专项、@负责人作用域与 T246 远端节点话题；
 * - ⌘1–9 仅在面板打开时（或 PWA 独立窗口）拦截，面板关闭卸载后绝不抢占 Chrome 切标签快捷键；
 * - 保留现网 Search.tsx（SearchPanel / `/search`）完整全文与语义搜索入口。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft,
  ArrowRight,
  FileText,
  FolderKanban,
  LayoutGrid,
  Search,
  Server,
  Sparkles,
  X,
} from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { prefetchProjectRoom, prefetchTurns, usePeers, useSearch, useSnapshot } from '@client/src/hooks/use-workbench';
import { SearchPanel } from './Search';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { setMenu } from './store';
import { Dot } from './ui';
import {
  buildQuickSections,
  buildScopeOptions,
  flatQuickItems,
  getSearchIndex,
  isMacPlatform,
  isStandalonePwa,
  moveQuickIndex,
  parseAtScope,
  parseSearchTerms,
  shouldInterceptDigitShortcut,
  type QuickItem,
  type QuickScope,
  type QuickSection,
  type ScopeChipOption,
} from './searchIndex';
import './search.css';

const SERVER_DEBOUNCE_MS = 220;

const MarkedText: React.FC<{ text: string; terms: readonly string[] }> = ({ text, terms }) => {
  if (!text || !terms.length) return <>{text}</>;
  const lower: string = text.toLowerCase();
  let bestAt = -1;
  let bestLen = 0;
  for (const t of terms) {
    if (!t) continue;
    const i: number = lower.indexOf(t);
    if (i >= 0 && (bestAt < 0 || i < bestAt)) {
      bestAt = i;
      bestLen = t.length;
    }
  }
  if (bestAt < 0 || bestLen <= 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, bestAt)}
      <mark className="a-hit">{text.slice(bestAt, bestAt + bestLen)}</mark>
      {text.slice(bestAt + bestLen)}
    </>
  );
};

const ItemLeadIcon: React.FC<{ item: QuickItem }> = ({ item }) => {
  if (item.kind === 'topic') {
    return <TopicBadge number={item.number} />;
  }
  if (item.kind === 'project') {
    return (
      <span className="qs-ico qs-ico-proj" aria-hidden="true">
        {item.avatar ? <RoleAvatar name={item.avatar} size={22} /> : <FolderKanban />}
      </span>
    );
  }
  if (item.kind === 'server') {
    return item.number ? (
      <TopicBadge number={item.number} />
    ) : (
      <span className="qs-ico" aria-hidden="true"><FileText /></span>
    );
  }
  if (item.kind === 'all') {
    return <span className="qs-ico qs-ico-sem" aria-hidden="true"><Sparkles /></span>;
  }
  if (item.avatar) {
    return (
      <span className="qs-ico qs-ico-proj" aria-hidden="true">
        <RoleAvatar name={item.avatar} size={22} />
      </span>
    );
  }
  return <span className="qs-ico" aria-hidden="true"><LayoutGrid /></span>;
};

const SearchDialog: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const composingRef = useRef<boolean>(false);

  const desktop: boolean = useIsDesktop();
  const isMac: boolean = useMemo(() => isMacPlatform(), []);
  const modKey: string = isMac ? '⌘' : 'Ctrl+';

  const [mode, setMode] = useState<'quick' | 'full'>('quick');
  const [rawInput, setRawInput] = useState<string>('');
  const [lockedScope, setLockedScope] = useState<QuickScope>('all');
  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [serverTerm, setServerTerm] = useState<string>('');

  const { data: snap } = useSnapshot();
  const peers = usePeers();
  const navigate = useNavigate();
  const qc = useQueryClient();

  const index = useMemo(
    () => getSearchIndex(snap?.topics ?? [], snap?.projects ?? [], snap?.questions ?? [], peers),
    [snap?.topics, snap?.projects, snap?.questions, peers],
  );

  // 支持输入 `@负责人 词` 自动解析作用域
  const parsedAt = useMemo(
    () => (lockedScope === 'all' ? parseAtScope(rawInput, index) : { scope: null, rest: rawInput, prefix: null }),
    [lockedScope, rawInput, index],
  );

  const activeScope: QuickScope = lockedScope !== 'all' ? lockedScope : (parsedAt.scope ?? 'all');
  const effectiveQuery: string = lockedScope !== 'all' ? rawInput : parsedAt.rest;
  const trimmedQuery: string = effectiveQuery.trim();
  const isTypingAtScope: boolean = lockedScope === 'all' && parsedAt.prefix !== null;

  const scopeOptions: ScopeChipOption[] = useMemo(
    () => buildScopeOptions(index, isTypingAtScope ? parsedAt.prefix : null),
    [index, isTypingAtScope, parsedAt.prefix],
  );

  const activeScopeMeta: ScopeChipOption | undefined = useMemo(() => {
    if (activeScope === 'all') return undefined;
    if (activeScope === 'butler') return { scope: 'butler', label: '管家', avatar: 'butler' };
    const p = index.projectMap.get(activeScope);
    return p ? { scope: p.key, label: p.title, avatar: p.avatar } : undefined;
  }, [activeScope, index.projectMap]);

  // 停笔 220ms 后静默叠加服务端正文/产物检索（不阻塞本地 0ms 结果）
  useEffect(() => {
    if (mode !== 'quick' || isTypingAtScope || !trimmedQuery) {
      setServerTerm('');
      return undefined;
    }
    const id: number = window.setTimeout(() => setServerTerm(trimmedQuery), SERVER_DEBOUNCE_MS);
    return () => window.clearTimeout(id);
  }, [mode, isTypingAtScope, trimmedQuery]);

  const { data: serverHits, isFetching: serverFetching } = useSearch(serverTerm);

  const sections: QuickSection[] = useMemo(
    () => buildQuickSections({
      index,
      query: isTypingAtScope ? '' : effectiveQuery,
      scope: activeScope,
      serverHits: serverTerm && serverTerm === trimmedQuery ? (serverHits ?? []) : [],
    }),
    [index, isTypingAtScope, effectiveQuery, activeScope, serverTerm, trimmedQuery, serverHits],
  );

  const items: QuickItem[] = useMemo(() => flatQuickItems(sections), [sections]);
  const safeActiveIdx: number = items.length ? Math.min(activeIdx, items.length - 1) : 0;

  const highlightTerms: string[] = useMemo(
    () => parseSearchTerms(trimmedQuery).filter((t) => !t.code).map((t) => t.text),
    [trimmedQuery],
  );

  // 打开顶层原生 <dialog> 并在卸载时清理
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return undefined;
    if (!dialog.open) dialog.showModal();
    return () => {
      if (dialog.open) dialog.close();
    };
  }, []);

  useEffect(() => {
    if (mode === 'quick') {
      inputRef.current?.focus();
    }
  }, [mode]);

  useEffect(() => {
    setActiveIdx(0);
  }, [rawInput, lockedScope, mode]);

  // 高亮项滚入可见区域并预取对话数据
  useEffect(() => {
    if (mode !== 'quick' || !items.length) return;
    const item = items[safeActiveIdx];
    if (item?.topicKey) prefetchTurns(qc, item.topicKey);
    const el = listRef.current?.querySelector<HTMLElement>(`[data-qs-idx="${safeActiveIdx}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [mode, items, safeActiveIdx, qc]);

  const close = useCallback((): void => {
    const dialog = dialogRef.current;
    if (dialog?.open) dialog.close();
    onClose();
  }, [onClose]);

  const openFullSearch = useCallback((): void => {
    setMode('full');
  }, []);

  const activateItem = useCallback((item: QuickItem | undefined): void => {
    if (!item) return;
    if (item.openFullSearch) {
      openFullSearch();
      return;
    }
    close();
    setMenu(false);
    navigate(item.to);
  }, [close, navigate, openFullSearch]);

  const selectScope = useCallback((next: QuickScope): void => {
    setLockedScope(next);
    if (lockedScope === 'all' && rawInput.trimStart().startsWith('@')) {
      setRawInput(parsedAt.rest);
    }
    setActiveIdx(0);
    inputRef.current?.focus();
  }, [lockedScope, rawInput, parsedAt.rest]);

  // ⌘1–9 与 ⌘Enter 全局拦截：仅在命令面板挂载且处于 quick 模式时生效，卸载立即解绑
  useEffect(() => {
    if (mode !== 'quick') return undefined;
    const onKeyDown = (e: KeyboardEvent): void => {
      const composing: boolean = composingRef.current || e.isComposing || e.keyCode === 229;
      if (composing) return;

      const digit: number | null = shouldInterceptDigitShortcut({
        dialogOpen: true,
        standalone: isStandalonePwa(),
        metaKey: e.metaKey,
        ctrlKey: e.ctrlKey,
        altKey: e.altKey,
        shiftKey: e.shiftKey,
        key: e.key,
        code: e.code,
        isComposing: composing,
      });
      if (digit !== null) {
        e.preventDefault();
        e.stopPropagation();
        const target: QuickItem | undefined = items[digit - 1];
        if (target) activateItem(target);
        return;
      }

      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault();
        e.stopPropagation();
        openFullSearch();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [mode, items, activateItem, openFullSearch]);

  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>): void => {
    const composing: boolean = composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229;
    if (composing) {
      if (e.key === 'Enter' || e.key === 'Escape') e.preventDefault();
      return;
    }

    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIdx((cur: number) => moveQuickIndex(cur, 1, items.length));
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIdx((cur: number) => moveQuickIndex(cur, -1, items.length));
      return;
    }
    if (e.key === 'Tab' && isTypingAtScope && scopeOptions.length) {
      e.preventDefault();
      selectScope(scopeOptions[0].scope);
      return;
    }
    if (e.key === 'Backspace' && !rawInput && lockedScope !== 'all') {
      e.preventDefault();
      setLockedScope('all');
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      if (isTypingAtScope && scopeOptions.length) {
        selectScope(scopeOptions[0].scope);
        return;
      }
      if (e.metaKey || e.ctrlKey) {
        openFullSearch();
        return;
      }
      activateItem(items[safeActiveIdx]);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      close();
    }
  };

  let flatCursor = 0;

  return (
    <dialog
      ref={dialogRef}
      className={`search-dialog${mode === 'quick' ? ' qs-dialog' : ''}`}
      aria-label={mode === 'quick' ? '命令面板' : '搜索'}
      data-testid={mode === 'quick' ? 'command-palette' : 'full-search-dialog'}
      onCancel={(e) => {
        e.preventDefault();
        if (composingRef.current) return;
        close();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      {mode === 'full' ? (
        <div className="qs-full-wrap">
          <div className="qs-full-bar">
            <button
              type="button"
              className="qs-back-btn"
              onClick={() => setMode('quick')}
            >
              <ArrowLeft aria-hidden="true" />
              <span>返回 ⌘K 快速切换</span>
            </button>
            <span className="qs-full-tip">完整全文与语义检索</span>
          </div>
          <SearchPanel initialTerm={trimmedQuery} onClose={close} />
        </div>
      ) : (
        <div className="qs-panel">
          <div className="qs-input-row">
            <Search className="qs-search-ico" aria-hidden="true" />
            {activeScopeMeta ? (
              <span className="short qs-scope" data-testid="qs-active-scope">
                {activeScopeMeta.avatar ? <RoleAvatar name={activeScopeMeta.avatar} size={16} /> : null}
                <span>@{activeScopeMeta.label}</span>
                <button
                  type="button"
                  className="qs-scope-x"
                  aria-label="清除负责人范围"
                  onClick={() => {
                    setLockedScope('all');
                    if (rawInput.trimStart().startsWith('@')) setRawInput(parsedAt.rest);
                    inputRef.current?.focus();
                  }}
                >
                  <X aria-hidden="true" />
                </button>
              </span>
            ) : null}
            <input
              ref={inputRef}
              type="search"
              className="qs-input"
              aria-label="搜话题、专项、T 号或输入 @负责人"
              placeholder={
                activeScopeMeta
                  ? `在 @${activeScopeMeta.label} 中过滤话题…`
                  : desktop
                    ? '搜话题、专项、T 号或输入 @负责人'
                    : '搜话题、T 号或 @负责人'
              }
              value={rawInput}
              enterKeyHint="go"
              onChange={(e) => setRawInput(e.target.value)}
              onCompositionStart={() => { composingRef.current = true; }}
              onCompositionEnd={(e) => {
                composingRef.current = false;
                setRawInput(e.currentTarget.value);
              }}
              onKeyDown={handleInputKeyDown}
            />
            {rawInput ? (
              <button
                type="button"
                className="qs-icon-btn"
                aria-label="清空输入"
                onClick={() => {
                  setRawInput('');
                  inputRef.current?.focus();
                }}
              >
                <X aria-hidden="true" />
              </button>
            ) : null}
            <button
              type="button"
              className="qs-mode-btn"
              title="切换到完整全文与语义搜索（⌘回车）"
              data-testid="qs-open-full-search"
              onClick={openFullSearch}
            >
              <Sparkles aria-hidden="true" />
              <span>{desktop ? '语义搜索' : '语义'}</span>
            </button>
            {desktop ? (
              <button type="button" className="qs-esc" aria-label="关闭命令面板" onClick={close}>
                Esc
              </button>
            ) : (
              <button type="button" className="qs-icon-btn" aria-label="关闭命令面板" onClick={close}>
                <X aria-hidden="true" />
              </button>
            )}
          </div>

          {scopeOptions.length > 1 || isTypingAtScope ? (
            <div className="qs-scopes" role="listbox" aria-label="按负责人筛选">
              {scopeOptions.length ? scopeOptions.map((opt: ScopeChipOption, idx: number) => {
                const selected: boolean = activeScope === opt.scope;
                const atMatch: boolean = isTypingAtScope && idx === 0;
                return (
                  <button
                    key={opt.scope}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    className={`qs-chip${selected ? ' on' : ''}${atMatch ? ' hit' : ''}`}
                    onClick={() => selectScope(opt.scope)}
                  >
                    {opt.avatar ? <RoleAvatar name={opt.avatar} size={16} /> : null}
                    <span>{opt.label}</span>
                    {opt.closed ? <em className="qs-chip-dim">已收起</em> : null}
                  </button>
                );
              }) : (
                <span className="qs-scope-empty">没有匹配的负责人或专项</span>
              )}
            </div>
          ) : null}

          <div ref={listRef} className="qs-list" role="listbox" aria-label="命令面板结果">
            {sections.map((sec: QuickSection) => (
              <div key={sec.key} className="qs-sec">
                {sec.label ? (
                  <div className="qs-sec-h">
                    <span>{sec.label}</span>
                    {sec.hint ? <em>{sec.hint}</em> : null}
                  </div>
                ) : null}
                {sec.items.map((item: QuickItem) => {
                  const idx = flatCursor;
                  flatCursor += 1;
                  const active: boolean = idx === safeActiveIdx;
                  const shortcutNum: number | null = desktop && idx < 9 ? idx + 1 : null;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="option"
                      aria-selected={active}
                      data-qs-idx={idx}
                      data-qs-kind={item.kind}
                      className={`qs-row${active ? ' on' : ''}${item.archived ? ' dim' : ''}`}
                      onMouseEnter={() => {
                        setActiveIdx(idx);
                        if (item.topicKey) prefetchTurns(qc, item.topicKey);
                        else if (item.kind === 'project' && item.to.startsWith('/projects/')) {
                          prefetchProjectRoom(qc, decodeURIComponent(item.to.slice('/projects/'.length)));
                        }
                      }}
                      onClick={() => activateItem(item)}
                    >
                      <ItemLeadIcon item={item} />
                      <span className="qs-body">
                        <span className="qs-title-line">
                          <span className="qs-title">
                            <MarkedText text={item.title} terms={highlightTerms} />
                          </span>
                          {item.nodeLabel ? (
                            <span className="qs-peer" data-testid="qs-peer-badge" title={`运行节点：${item.nodeLabel}`}>
                              <Server aria-hidden="true" />
                              <span>{item.nodeLabel}</span>
                            </span>
                          ) : null}
                          {item.kind === 'project' && item.lane === 'main' ? (
                            <span className="qs-lane-main">主线</span>
                          ) : null}
                        </span>
                        {item.sub ? (
                          <span className="qs-sub">
                            <MarkedText text={item.sub} terms={highlightTerms} />
                          </span>
                        ) : null}
                      </span>
                      <span className="qs-right">
                        {item.meta ? (
                          <span className="qs-meta">
                            {item.tone ? <Dot tone={item.tone} /> : null}
                            <span>{item.meta}</span>
                          </span>
                        ) : null}
                        {shortcutNum !== null ? (
                          <kbd className="qs-kbd" aria-hidden="true">{`${modKey}${shortcutNum}`}</kbd>
                        ) : null}
                        {active && desktop ? <ArrowRight className="qs-go" aria-hidden="true" /> : null}
                      </span>
                    </button>
                  );
                })}
              </div>
            ))}
            {trimmedQuery && !isTypingAtScope && serverFetching ? (
              <div className="qs-fetching" role="status">正在补齐服务端正文与产物匹配…</div>
            ) : null}
          </div>

          {desktop ? (
            <div className="qs-foot" aria-hidden="true">
              <span><kbd>↑↓</kbd> 选择</span>
              <span><kbd>回车</kbd> 打开</span>
              <span><kbd>{modKey}1–9</kbd> 直达</span>
              <span><kbd>{modKey}回车</kbd> 语义搜索</span>
              <span><kbd>@</kbd> 切换负责人</span>
            </div>
          ) : null}
        </div>
      )}
    </dialog>
  );
};

export default SearchDialog;
