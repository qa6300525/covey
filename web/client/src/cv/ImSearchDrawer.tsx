/**
 * 当前会话内 5 页签搜索与群资源抽屉（消息 + 文件 / 媒体 / 文档 / 链接）：
 * - 「消息」页签按 search_filters 能力位提供发言人、时间、附件类型内联筛选芯片，有筛选时允许关键词为空；
 * - 4 个资源页签按 chat_resources 能力位调用 im_chat_resources 分页加载、跨页去重并支持点击回跳原消息；
 * - 媒体页签按时间分段呈现 3 列等比网格，复用统一图片限流队列拉取缩略图；
 * - 桌面点击命中保持抽屉打开便于连续翻找，窄屏自动收起抽屉。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Calendar,
  Check,
  ChevronDown,
  ExternalLink,
  File,
  FileSpreadsheet,
  FileText,
  Film,
  FolderOpen,
  Image as ImageIcon,
  Link2,
  Loader2,
  LocateFixed,
  Paperclip,
  Play,
  RotateCcw,
  Search,
  User,
  X,
} from 'lucide-react';
import {
  PLUGIN_IM_SEARCH_SENDERS_MAX,
  type PluginImAttachmentType,
} from '@shared/api.interface';
import { shortWhen } from './format';
import {
  avatarToneIndex,
  buildSearchFilterPayload,
  chatResourceStableKey,
  dedupeChatResourceItems,
  DEFAULT_IM_CHAT_SEARCH_FILTERS,
  formatAttachmentSize,
  groupMediaResourcesByPeriod,
  hasActiveSearchFilters,
  highlightQuerySegments,
  imChatMemory,
  IM_MEDIA_PRIO,
  type ImAttachment,
  type ImChatResourceItem,
  type ImChatResourceKind,
  type ImChatSearchFilters,
  type ImChatSummary,
  type ImMediaImage,
  type ImMediaPriority,
  type ImMediaVariant,
  type ImMember,
  type ImSearchMessageHit,
  type ImSearchTimePreset,
} from './imChat';
import { useImImageBlob } from './imMediaBlob';
import { cleanImPreviewText } from './imTextClean';

export type ImSearchDrawerTab = 'messages' | ImChatResourceKind;

interface ResourceTabState {
  items: ImChatResourceItem[];
  hasMore: boolean;
  nextCursor: string;
  truncated: boolean;
  loading: boolean;
  loadingMore: boolean;
  errorText: string;
  errorCode: string;
  loaded: boolean;
  query: string;
  filters: ImChatSearchFilters;
}

const EMPTY_RESOURCE_STATE = (): ResourceTabState => ({
  items: [],
  hasMore: false,
  nextCursor: '',
  truncated: false,
  loading: false,
  loadingMore: false,
  errorText: '',
  errorCode: '',
  loaded: false,
  query: '',
  filters: { ...DEFAULT_IM_CHAT_SEARCH_FILTERS },
});

const RESOURCE_TABS: ReadonlyArray<{ id: ImSearchDrawerTab; label: string }> = [
  { id: 'messages', label: '消息' },
  { id: 'file', label: '文件' },
  { id: 'media', label: '媒体' },
  { id: 'doc', label: '文档' },
  { id: 'link', label: '链接' },
];

const TIME_PRESETS: ReadonlyArray<{ id: ImSearchTimePreset; label: string }> = [
  { id: 'any', label: '不限时间' },
  { id: 'day', label: '近 24 小时' },
  { id: 'week', label: '近 7 天' },
  { id: 'month', label: '近 30 天' },
  { id: 'three_months', label: '近 3 个月' },
  { id: 'custom', label: '自定义日期' },
];

const ATTACHMENT_OPTIONS: ReadonlyArray<{ id: PluginImAttachmentType; label: string }> = [
  { id: 'file', label: '文件' },
  { id: 'image', label: '图片' },
  { id: 'video', label: '视频' },
  { id: 'audio', label: '语音' },
  { id: 'doc', label: '文档' },
  { id: 'link', label: '链接' },
];

function timePresetLabel(f: ImChatSearchFilters): string {
  if (f.timePreset === 'custom') {
    if (f.customFromDate && f.customToDate) return `${f.customFromDate} ~ ${f.customToDate}`;
    if (f.customFromDate) return `${f.customFromDate} 起`;
    if (f.customToDate) return `至 ${f.customToDate}`;
    return '时间';
  }
  const hit = TIME_PRESETS.find((p) => p.id === f.timePreset);
  return f.timePreset === 'any' ? '时间' : (hit?.label ?? '时间');
}

function listWhen(ts: number | string): string {
  if (typeof ts === 'number' && ts > 0) return shortWhen(ts > 1e12 ? Math.floor(ts / 1000) : ts);
  if (typeof ts === 'string' && ts.trim()) {
    const n = Number(ts);
    if (Number.isFinite(n) && n > 0) return shortWhen(n > 1e12 ? Math.floor(n / 1000) : n);
    const ms = Date.parse(ts);
    if (Number.isFinite(ms)) return shortWhen(Math.floor(ms / 1000));
  }
  return '';
}

const HighlightInline: React.FC<{ text: string; query: string }> = ({ text, query }) => {
  const segs = useMemo(() => highlightQuerySegments(text, query), [text, query]);
  return (
    <>
      {segs.map((s, idx) =>
        s.hit ? (
          <mark key={idx} className="im-hl">{s.text}</mark>
        ) : (
          <React.Fragment key={idx}>{s.text}</React.Fragment>
        ),
      )}
    </>
  );
};

const DrawerMiniAvatar: React.FC<{
  scope: string;
  avatarKey: string;
  fallback: string;
  tone: number;
}> = ({ scope, avatarKey, fallback, tone }) => {
  const avatarImageId: string | undefined = avatarKey ? imChatMemory.avatar(scope, avatarKey) : undefined;
  const { url } = useImImageBlob(avatarImageId, 'thumb');
  return (
    <span className={`im-av is-sm tone-${tone}`} aria-hidden="true">
      {url ? <img src={url} alt="" /> : <span>{fallback || '?'}</span>}
    </span>
  );
};

const ResourceMediaTile: React.FC<{
  chatId: string;
  item: ImChatResourceItem;
  canSeeImages: boolean;
  fetchMedia: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    opts?: { variant?: ImMediaVariant; priority?: ImMediaPriority },
  ) => Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }>;
  onJump: (item: ImChatResourceItem) => void;
}> = React.memo(function ResourceMediaTile({
  chatId,
  item,
  canSeeImages,
  fetchMedia,
  onJump,
}) {
  const mediaKeyStr: string = item.thumbKey || item.resourceKey;
  const isVideo: boolean = item.kind === 'video';
  const [imageId, setImageId] = useState<string>('');
  const requestedRef = useRef<boolean>(false);

  useEffect(() => {
    requestedRef.current = false;
    setImageId('');
  }, [chatId, item.msgId, mediaKeyStr]);

  useEffect(() => {
    if (!canSeeImages || !mediaKeyStr || requestedRef.current) return undefined;
    requestedRef.current = true;
    let cancelled = false;
    const att: ImAttachment = {
      kind: 'image',
      name: item.title,
      summary: item.title,
      resourceKey: mediaKeyStr,
    };
    void fetchMedia(chatId, item.msgId, att, { variant: 'thumb', priority: IM_MEDIA_PRIO.NEAR }).then((res) => {
      if (cancelled) return;
      if (res.image?.id) setImageId(res.image.id);
      else requestedRef.current = false;
    });
    return () => {
      cancelled = true;
    };
  }, [canSeeImages, chatId, fetchMedia, item.msgId, item.title, mediaKeyStr]);

  const { url: blobUrl } = useImImageBlob(imageId || undefined, 'thumb');

  return (
    <button
      type="button"
      className="im-res-media-tile"
      data-testid={`im-res-media-${item.msgId}`}
      title={`${item.title}${item.senderName ? ` · ${item.senderName}` : ''}（点击定位原消息）`}
      onClick={() => onJump(item)}
    >
      {blobUrl ? (
        <img src={blobUrl} alt={item.title} loading="lazy" />
      ) : (
        <span className="im-res-media-ph" aria-hidden="true">
          {isVideo ? <Film /> : <ImageIcon />}
        </span>
      )}
      {isVideo ? (
        <span className="im-res-media-play" aria-hidden="true">
          <Play />
        </span>
      ) : null}
      <span className="im-res-media-loc" aria-hidden="true">
        <LocateFixed />
      </span>
    </button>
  );
});

function docTypeBadge(docType: string): { label: string; kind: 'sheet' | 'doc' | 'link' } {
  const low = docType.toLowerCase();
  if (low.includes('sheet') || low.includes('bitable') || low.includes('base') || low.includes('表格')) {
    return { label: docType.includes('多维') || low.includes('bitable') ? '多维表' : '表格', kind: 'sheet' };
  }
  if (low.includes('wiki') || low.includes('知识')) return { label: '知识库', kind: 'doc' };
  if (low.includes('slide') || low.includes('幻灯')) return { label: '演示', kind: 'doc' };
  if (low.includes('mind') || low.includes('思维')) return { label: '思维笔记', kind: 'doc' };
  if (docType) return { label: '云文档', kind: 'doc' };
  return { label: '文档', kind: 'doc' };
}

export interface ImSearchDrawerProps {
  chatId: string;
  chatTitle: string;
  selectedChat: ImChatSummary | null;
  cacheScope: string;
  desktop: boolean;
  singlePane: boolean;
  drawerOverlay: boolean;
  canSearchRemoteMessages: boolean;
  canSearchFilters: boolean;
  canChatResources: boolean;
  canSeeImages: boolean;
  chatSearchQuery: string;
  setChatSearchQuery: (q: string) => void;
  clearChatSearch: () => void;
  triggerChatSearch: () => void;
  chatSearchFilters: ImChatSearchFilters;
  setChatSearchFilters: (next: ImChatSearchFilters | ((prev: ImChatSearchFilters) => ImChatSearchFilters)) => void;
  chatSearchLoading: boolean;
  chatSearchResults: readonly ImSearchMessageHit[];
  chatSearchError: string;
  chatSearchIndexNotice: string;
  chatSearchRemoteIncluded: boolean;
  members: readonly ImMember[];
  membersLoading: boolean;
  ensureMembersLoaded: (chatId: string, opts?: { silent?: boolean }) => Promise<void>;
  fetchChatResources: (opts: {
    chatId: string;
    kind: ImChatResourceKind;
    query?: string;
    filters?: ImChatSearchFilters;
    cursor?: string;
    limit?: number;
  }) => Promise<{
    items: ImChatResourceItem[];
    hasMore: boolean;
    nextCursor: string;
    truncated: boolean;
    errorText: string;
    errorCode: string;
  }>;
  fetchMedia: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    opts?: { variant?: ImMediaVariant; priority?: ImMediaPriority },
  ) => Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }>;
  onJumpHit: (opts: { pos?: number; msgId: string; threadId?: string }) => void;
  onClose: () => void;
  inputRef: React.RefObject<HTMLInputElement | null>;
}

export const ImSearchDrawer: React.FC<ImSearchDrawerProps> = ({
  chatId,
  chatTitle,
  selectedChat,
  cacheScope,
  desktop,
  singlePane,
  drawerOverlay,
  canSearchRemoteMessages,
  canSearchFilters,
  canChatResources,
  canSeeImages,
  chatSearchQuery,
  setChatSearchQuery,
  clearChatSearch,
  triggerChatSearch,
  chatSearchFilters,
  setChatSearchFilters,
  chatSearchLoading,
  chatSearchResults,
  chatSearchError,
  chatSearchIndexNotice,
  chatSearchRemoteIncluded,
  members,
  membersLoading,
  ensureMembersLoaded,
  fetchChatResources,
  fetchMedia,
  onJumpHit,
  onClose,
  inputRef,
}) => {
  const [activeTab, setActiveTab] = useState<ImSearchDrawerTab>('messages');
  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [openFilter, setOpenFilter] = useState<'senders' | 'time' | 'attachment' | null>(null);
  const [senderPickQuery, setSenderPickQuery] = useState<string>('');
  const [resStates, setResStates] = useState<Record<ImChatResourceKind, ResourceTabState>>(() => ({
    file: EMPTY_RESOURCE_STATE(),
    media: EMPTY_RESOURCE_STATE(),
    doc: EMPTY_RESOURCE_STATE(),
    link: EMPTY_RESOURCE_STATE(),
  }));

  const composingRef = useRef<boolean>(false);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const loadMoreRef = useRef<HTMLButtonElement | null>(null);
  const resReqSeqRef = useRef<Record<ImChatResourceKind, number>>({ file: 0, media: 0, doc: 0, link: 0 });

  // 切会话复位页签与 4 类资源缓存
  useEffect(() => {
    setActiveTab('messages');
    setOpenFilter(null);
    setSenderPickQuery('');
    setActiveIdx(0);
    resReqSeqRef.current = { file: 0, media: 0, doc: 0, link: 0 };
    setResStates({
      file: EMPTY_RESOURCE_STATE(),
      media: EMPTY_RESOURCE_STATE(),
      doc: EMPTY_RESOURCE_STATE(),
      link: EMPTY_RESOURCE_STATE(),
    });
  }, [chatId]);

  useEffect(() => {
    setActiveIdx(0);
  }, [chatSearchQuery, chatSearchResults.length]);

  useEffect(() => {
    const body = bodyRef.current;
    if (!body || activeTab !== 'messages') return;
    const activeEl = body.querySelector<HTMLElement>(`[data-chat-hit-idx="${activeIdx}"]`);
    if (activeEl && typeof activeEl.scrollIntoView === 'function') {
      activeEl.scrollIntoView({ block: 'nearest' });
    }
  }, [activeIdx, activeTab]);

  // 当前页签关联的筛选与输入词
  const curResState: ResourceTabState | null = activeTab === 'messages' ? null : resStates[activeTab];
  const curQuery: string = activeTab === 'messages' ? chatSearchQuery : (curResState?.query ?? '');
  const curFilters: ImChatSearchFilters = activeTab === 'messages' ? chatSearchFilters : (curResState?.filters ?? DEFAULT_IM_CHAT_SEARCH_FILTERS);

  const updateCurFilters = useCallback(
    (updater: (prev: ImChatSearchFilters) => ImChatSearchFilters): void => {
      if (activeTab === 'messages') {
        setChatSearchFilters(updater);
        return;
      }
      const kind: ImChatResourceKind = activeTab;
      setResStates((prev) => ({
        ...prev,
        [kind]: { ...prev[kind], filters: updater(prev[kind].filters), loaded: false },
      }));
    },
    [activeTab, setChatSearchFilters],
  );

  const updateCurQuery = useCallback(
    (next: string): void => {
      if (activeTab === 'messages') {
        setChatSearchQuery(next);
        return;
      }
      const kind: ImChatResourceKind = activeTab;
      setResStates((prev) => ({
        ...prev,
        [kind]: { ...prev[kind], query: next, loaded: false },
      }));
    },
    [activeTab, setChatSearchQuery],
  );

  const loadResourcePage = useCallback(
    async (kind: ImChatResourceKind, opts: { append?: boolean; query?: string; filters?: ImChatSearchFilters; cursor?: string } = {}): Promise<void> => {
      if (!chatId || !canChatResources) return;
      const append = Boolean(opts.append);
      const seq = (resReqSeqRef.current[kind] || 0) + 1;
      resReqSeqRef.current[kind] = seq;
      setResStates((prev) => ({
        ...prev,
        [kind]: {
          ...prev[kind],
          ...(append ? { loadingMore: true } : { loading: true, items: [], nextCursor: '', hasMore: false, truncated: false }),
          errorText: '',
          errorCode: '',
        },
      }));
      const res = await fetchChatResources({
        chatId,
        kind,
        query: opts.query,
        filters: opts.filters,
        cursor: append ? opts.cursor : undefined,
        limit: 30,
      });
      if (resReqSeqRef.current[kind] !== seq) return;
      setResStates((prev) => {
        const cur = prev[kind];
        if (append && res.errorText) {
          const expired: boolean =
            res.errorCode === 'cursor_expired'
            || res.errorCode === 'invalid_cursor'
            || res.errorCode === 'expired_cursor'
            || res.errorText.includes('过期');
          return {
            ...prev,
            [kind]: {
              ...cur,
              hasMore: expired ? false : cur.hasMore,
              nextCursor: expired ? '' : cur.nextCursor,
              loading: false,
              loadingMore: false,
              errorText: res.errorText,
              errorCode: res.errorCode,
            },
          };
        }
        return {
          ...prev,
          [kind]: {
            ...cur,
            items: append ? dedupeChatResourceItems(cur.items, res.items) : res.items,
            hasMore: res.hasMore,
            nextCursor: res.nextCursor,
            truncated: res.truncated,
            loading: false,
            loadingMore: false,
            errorText: res.errorText,
            errorCode: res.errorCode,
            loaded: !res.errorText,
          },
        };
      });
    },
    [canChatResources, chatId, fetchChatResources],
  );

  // 切到资源页签或筛选/搜索词变化时按需拉取第一页（带防抖）
  useEffect(() => {
    if (activeTab === 'messages' || !canChatResources || !chatId) return undefined;
    const kind: ImChatResourceKind = activeTab;
    const st = resStates[kind];
    if (st.loaded || st.loading) return undefined;
    const valid = buildSearchFilterPayload(st.filters, { allowAttachmentTypes: false });
    if (!valid.ok) {
      setResStates((prev) => ({
        ...prev,
        [kind]: { ...prev[kind], errorText: valid.error || '筛选条件无效', errorCode: 'invalid_filter' },
      }));
      return undefined;
    }
    const delay = st.query.trim() ? 220 : 0;
    const timer = window.setTimeout(() => {
      void loadResourcePage(kind, { append: false, query: st.query, filters: st.filters });
    }, delay);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, canChatResources, chatId, curResState?.query, curResState?.filters, curResState?.loaded]);

  // 滚到底部自动续载资源页签（出错或无下一页时自动暂停防死循环）
  useEffect(() => {
    if (activeTab === 'messages' || !curResState || !curResState.hasMore || !curResState.nextCursor) return undefined;
    if (curResState.loading || curResState.loadingMore || curResState.errorText) return undefined;
    const el = loadMoreRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') return undefined;
    const kind: ImChatResourceKind = activeTab;
    const obs = new IntersectionObserver(
      (entries) => {
        if (entries.some((en) => en.isIntersecting)) {
          void loadResourcePage(kind, {
            append: true,
            query: curResState.query,
            filters: curResState.filters,
            cursor: curResState.nextCursor,
          });
        }
      },
      { root: bodyRef.current, rootMargin: '180px 0px' },
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, [activeTab, curResState, loadResourcePage]);

  // 打开「发言人」筛选面板时按需加载群成员
  useEffect(() => {
    if (openFilter === 'senders' && chatId && selectedChat?.chatType !== 'dm') {
      void ensureMembersLoaded(chatId, { silent: true });
    }
  }, [chatId, ensureMembersLoaded, openFilter, selectedChat?.chatType]);

  const senderCandidates = useMemo<Array<{ id: string; name: string; subtitle?: string }>>(() => {
    const out: Array<{ id: string; name: string; subtitle?: string }> = [];
    const seen = new Set<string>();
    for (const m of members) {
      if (!m.id || seen.has(m.id)) continue;
      seen.add(m.id);
      out.push({ id: m.id, name: m.name, subtitle: m.subtitle });
    }
    if (!out.length && selectedChat?.chatType === 'dm' && selectedChat.peerId) {
      out.push({ id: selectedChat.peerId, name: selectedChat.title, subtitle: selectedChat.subtitle });
    }
    const kw = senderPickQuery.trim().toLowerCase();
    if (!kw) return out.slice(0, 60);
    return out.filter((m) => m.name.toLowerCase().includes(kw) || (m.subtitle ?? '').toLowerCase().includes(kw)).slice(0, 60);
  }, [members, selectedChat, senderPickQuery]);

  const memberNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const m of members) map.set(m.id, m.name);
    if (selectedChat?.peerId) map.set(selectedChat.peerId, selectedChat.title);
    return map;
  }, [members, selectedChat]);

  const filterValidation = useMemo(
    () => buildSearchFilterPayload(curFilters, { allowAttachmentTypes: activeTab === 'messages' }),
    [activeTab, curFilters],
  );

  const showFilterBar: boolean =
    (activeTab === 'messages' && canSearchFilters)
    || (activeTab !== 'messages' && canChatResources);

  const activeFiltersOn: boolean = hasActiveSearchFilters(curFilters);
  const visibleTabs = canChatResources ? RESOURCE_TABS : RESOURCE_TABS.slice(0, 1);

  const placeholderForTab: string =
    activeTab === 'messages'
      ? `搜索「${chatTitle}」中的消息…`
      : activeTab === 'file'
        ? '按文件名筛选群文件…'
        : activeTab === 'doc'
          ? '按标题筛选群文档…'
          : activeTab === 'link'
            ? '按标题或链接筛选…'
            : '浏览群图片与视频…';

  const jumpFromResource = useCallback(
    (item: ImChatResourceItem): void => {
      onJumpHit({ msgId: item.msgId });
      if (singlePane) onClose();
    },
    [onClose, onJumpHit, singlePane],
  );

  const mediaGroups = useMemo(
    () => (activeTab === 'media' && curResState ? groupMediaResourcesByPeriod(curResState.items) : []),
    [activeTab, curResState],
  );

  const senderChipText: string = curFilters.senderIds.length === 0
    ? '发言人'
    : curFilters.senderIds.length === 1
      ? memberNameMap.get(curFilters.senderIds[0]) || '已选 1 人'
      : `发言人 (${curFilters.senderIds.length})`;

  const attChipText: string = curFilters.attachmentTypes.length === 0
    ? '附件类型'
    : curFilters.attachmentTypes.length === 1
      ? ATTACHMENT_OPTIONS.find((a) => a.id === curFilters.attachmentTypes[0])?.label || '已选 1 项'
      : `附件 (${curFilters.attachmentTypes.length})`;

  const messageSearchReady: boolean = Boolean(
    chatSearchQuery.trim() || (canSearchFilters && hasActiveSearchFilters(chatSearchFilters)),
  );

  return (
    <aside
      className={`im-topic-drawer im-search-drawer${singlePane ? ' is-full' : drawerOverlay ? ' is-overlay' : ''}`}
      aria-label="搜索会话内容"
      data-testid="im-chat-search-drawer"
    >
      <header className="im-drawer-hdr">
        <div className="im-drawer-hdr-l">
          {singlePane ? (
            <button
              type="button"
              className={desktop ? 'im-ico-btn' : 'im-m-ico'}
              aria-label="返回会话"
              data-testid="im-chat-search-back"
              onClick={onClose}
            >
              <ArrowLeft aria-hidden="true" />
            </button>
          ) : null}
          <h3 className="im-drawer-title">搜索会话内容</h3>
        </div>
        <div className="im-drawer-hdr-r">
          {!singlePane ? (
            <button
              type="button"
              className="im-ico-btn"
              aria-label="关闭搜索会话内容"
              data-testid="im-chat-search-close"
              onClick={onClose}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </header>

      {visibleTabs.length > 1 ? (
        <div className="im-search-tabs" role="tablist" aria-label="会话搜索分类" data-testid="im-search-tabs">
          {visibleTabs.map((tb) => {
            const on = activeTab === tb.id;
            return (
              <button
                key={tb.id}
                type="button"
                role="tab"
                aria-selected={on}
                className={`im-search-tab short${on ? ' is-on' : ''}`}
                data-testid={`im-search-tab-${tb.id}`}
                onClick={() => {
                  setActiveTab(tb.id);
                  setOpenFilter(null);
                }}
              >
                {tb.label}
              </button>
            );
          })}
        </div>
      ) : null}

      {activeTab !== 'media' ? (
        <div className="im-chat-search-bar">
          <div className="im-search-box">
            <Search className="im-search-ic" aria-hidden="true" />
            <input
              ref={inputRef}
              type="search"
              className="im-search-input"
              value={curQuery}
              placeholder={placeholderForTab}
              aria-label="搜索当前会话内容"
              data-testid="im-chat-search-input"
              onCompositionStart={() => { composingRef.current = true; }}
              onCompositionEnd={() => { composingRef.current = false; }}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => updateCurQuery(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) return;
                if (activeTab === 'messages') {
                  if (e.key === 'ArrowDown' && chatSearchResults.length > 0) {
                    e.preventDefault();
                    setActiveIdx((i: number) => (i + 1) % chatSearchResults.length);
                    return;
                  }
                  if (e.key === 'ArrowUp' && chatSearchResults.length > 0) {
                    e.preventDefault();
                    setActiveIdx((i: number) => (i - 1 + chatSearchResults.length) % chatSearchResults.length);
                    return;
                  }
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    const hit = chatSearchResults[Math.min(activeIdx, chatSearchResults.length - 1)];
                    if (hit && !chatSearchLoading) {
                      onJumpHit({ pos: hit.pos, msgId: hit.msgId, ...(hit.threadId ? { threadId: hit.threadId } : {}) });
                      if (singlePane) onClose();
                    } else {
                      triggerChatSearch();
                    }
                    return;
                  }
                }
                if (e.key === 'Escape') {
                  e.preventDefault();
                  if (openFilter) setOpenFilter(null);
                  else if (curQuery) {
                    if (activeTab === 'messages') clearChatSearch();
                    else updateCurQuery('');
                  } else onClose();
                }
              }}
            />
            {curQuery ? (
              <button
                type="button"
                className="im-search-clear"
                aria-label="清空搜索词"
                onClick={() => (activeTab === 'messages' ? clearChatSearch() : updateCurQuery(''))}
              >
                <X aria-hidden="true" />
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {showFilterBar ? (
        <div className="im-search-filters" data-testid="im-search-filters">
          <div className="im-search-filter-chips">
            <button
              type="button"
              className={`im-filter-chip short${curFilters.senderIds.length ? ' is-active' : ''}${openFilter === 'senders' ? ' is-open' : ''}`}
              aria-expanded={openFilter === 'senders'}
              data-testid="im-filter-chip-senders"
              onClick={() => setOpenFilter((v) => (v === 'senders' ? null : 'senders'))}
            >
              <User aria-hidden="true" />
              <span>{senderChipText}</span>
              <ChevronDown aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`im-filter-chip short${curFilters.timePreset !== 'any' ? ' is-active' : ''}${openFilter === 'time' ? ' is-open' : ''}`}
              aria-expanded={openFilter === 'time'}
              data-testid="im-filter-chip-time"
              onClick={() => setOpenFilter((v) => (v === 'time' ? null : 'time'))}
            >
              <Calendar aria-hidden="true" />
              <span>{timePresetLabel(curFilters)}</span>
              <ChevronDown aria-hidden="true" />
            </button>
            {activeTab === 'messages' ? (
              <button
                type="button"
                className={`im-filter-chip short${curFilters.attachmentTypes.length ? ' is-active' : ''}${openFilter === 'attachment' ? ' is-open' : ''}`}
                aria-expanded={openFilter === 'attachment'}
                data-testid="im-filter-chip-attachment"
                onClick={() => setOpenFilter((v) => (v === 'attachment' ? null : 'attachment'))}
              >
                <Paperclip aria-hidden="true" />
                <span>{attChipText}</span>
                <ChevronDown aria-hidden="true" />
              </button>
            ) : null}
            {activeFiltersOn ? (
              <button
                type="button"
                className="im-filter-clear short"
                data-testid="im-filter-clear"
                onClick={() => {
                  updateCurFilters(() => ({ ...DEFAULT_IM_CHAT_SEARCH_FILTERS }));
                  setOpenFilter(null);
                }}
              >
                清除筛选
              </button>
            ) : null}
          </div>

          {openFilter === 'senders' ? (
            <div className="im-filter-panel" data-testid="im-filter-panel-senders">
              <div className="im-filter-panel-search">
                <Search aria-hidden="true" />
                <input
                  type="search"
                  value={senderPickQuery}
                  placeholder="筛选发言人（最多 10 人）"
                  aria-label="筛选发言人"
                  onChange={(e) => setSenderPickQuery(e.target.value)}
                />
              </div>
              <div className="im-filter-sender-list">
                {membersLoading && !senderCandidates.length ? (
                  <p className="im-filter-empty">正在读取成员列表…</p>
                ) : senderCandidates.length === 0 ? (
                  <p className="im-filter-empty">没有找到匹配成员</p>
                ) : (
                  senderCandidates.map((m) => {
                    const checked = curFilters.senderIds.includes(m.id);
                    const disabled = !checked && curFilters.senderIds.length >= PLUGIN_IM_SEARCH_SENDERS_MAX;
                    return (
                      <button
                        key={m.id}
                        type="button"
                        className={`im-filter-opt${checked ? ' is-on' : ''}`}
                        disabled={disabled}
                        onClick={() => {
                          updateCurFilters((prev) => ({
                            ...prev,
                            senderIds: checked
                              ? prev.senderIds.filter((id) => id !== m.id)
                              : [...prev.senderIds, m.id].slice(0, PLUGIN_IM_SEARCH_SENDERS_MAX),
                          }));
                        }}
                      >
                        <span className={`im-chk-box${checked ? ' is-on' : ''}`} aria-hidden="true">
                          {checked ? <Check /> : null}
                        </span>
                        <span className="im-filter-opt-name">{m.name}</span>
                        {m.subtitle ? <span className="im-filter-opt-sub">{m.subtitle}</span> : null}
                      </button>
                    );
                  })
                )}
              </div>
            </div>
          ) : null}

          {openFilter === 'time' ? (
            <div className="im-filter-panel" data-testid="im-filter-panel-time">
              <div className="im-filter-time-grid">
                {TIME_PRESETS.map((p) => {
                  const on = curFilters.timePreset === p.id;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      className={`im-filter-pill short${on ? ' is-on' : ''}`}
                      data-testid={`im-filter-time-${p.id}`}
                      onClick={() => {
                        updateCurFilters((prev) => ({ ...prev, timePreset: p.id }));
                        if (p.id !== 'custom') setOpenFilter(null);
                      }}
                    >
                      {p.label}
                    </button>
                  );
                })}
              </div>
              {curFilters.timePreset === 'custom' ? (
                <div className="im-filter-date-row">
                  <label className="im-filter-date-field">
                    <span>开始</span>
                    <input
                      type="date"
                      value={curFilters.customFromDate}
                      onChange={(e) => updateCurFilters((prev) => ({ ...prev, customFromDate: e.target.value }))}
                    />
                  </label>
                  <label className="im-filter-date-field">
                    <span>结束</span>
                    <input
                      type="date"
                      value={curFilters.customToDate}
                      onChange={(e) => updateCurFilters((prev) => ({ ...prev, customToDate: e.target.value }))}
                    />
                  </label>
                </div>
              ) : null}
              {!filterValidation.ok && filterValidation.error ? (
                <p className="im-filter-err" role="alert">{filterValidation.error}</p>
              ) : null}
            </div>
          ) : null}

          {openFilter === 'attachment' && activeTab === 'messages' ? (
            <div className="im-filter-panel" data-testid="im-filter-panel-attachment">
              <div className="im-filter-time-grid">
                {ATTACHMENT_OPTIONS.map((opt) => {
                  const on = curFilters.attachmentTypes.includes(opt.id);
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      className={`im-filter-pill short${on ? ' is-on' : ''}`}
                      data-testid={`im-filter-att-${opt.id}`}
                      onClick={() => {
                        updateCurFilters((prev) => ({
                          ...prev,
                          attachmentTypes: on
                            ? prev.attachmentTypes.filter((x) => x !== opt.id)
                            : [...prev.attachmentTypes, opt.id],
                        }));
                      }}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      <div ref={bodyRef} className="im-chat-search-body" data-testid="im-chat-search-results">
        {activeTab === 'messages' ? (
          !messageSearchReady ? (
            <div className="im-chat-search-empty">
              <Search aria-hidden="true" />
              <p>输入关键词{canSearchFilters ? '或选择上方筛选条件' : ''}查找当前会话里的消息</p>
              <span>点击匹配结果可直接定位到对应上下文</span>
            </div>
          ) : (
            <>
              <div className="im-sec-label">
                <span>
                  匹配消息
                  {canSearchRemoteMessages ? (
                    <span className="im-search-scope-note" data-testid="im-chat-search-scope">
                      {chatSearchLoading
                        ? ' · 检索本地与远端历史'
                        : chatSearchRemoteIncluded
                          ? ' · 含远端历史'
                          : ' · 支持远端历史'}
                    </span>
                  ) : null}
                </span>
                <span className="im-sec-cnt short">
                  {chatSearchLoading ? '搜索中…' : `${chatSearchResults.length} 条`}
                </span>
              </div>
              {chatSearchError ? (
                <p className="im-list-hint" role="status">{chatSearchError}</p>
              ) : null}
              {chatSearchResults.length > 0 ? (
                <div className="im-chat-search-list">
                  {chatSearchResults.map((hit: ImSearchMessageHit, idx: number) => {
                    const hitWhen: string = listWhen(hit.createdAt);
                    return (
                      <button
                        key={`${hit.chatId}:${hit.msgId}`}
                        type="button"
                        className={`im-chat-search-hit${activeIdx === idx ? ' is-nav-active' : ''}`}
                        data-testid={`im-chat-search-hit-${hit.msgId}`}
                        data-chat-hit-idx={idx}
                        onMouseEnter={() => setActiveIdx(idx)}
                        onClick={() => {
                          onJumpHit({
                            pos: hit.pos,
                            msgId: hit.msgId,
                            ...(hit.threadId ? { threadId: hit.threadId } : {}),
                          });
                          if (singlePane) onClose();
                        }}
                      >
                        <DrawerMiniAvatar
                          scope={cacheScope}
                          avatarKey={hit.chatAvatarKey}
                          fallback={Array.from(hit.senderName || chatTitle || '?')[0] ?? '?'}
                          tone={avatarToneIndex(hit.senderName || hit.msgId)}
                        />
                        <div className="im-chat-search-hit-meta">
                          <div className="im-chat-search-hit-top">
                            <span className="im-chat-search-hit-who">{hit.senderName || '成员'}</span>
                            <span className="im-hit-top-r">
                              {hit.matchSource ? (
                                <span
                                  className={`im-src-chip short${hit.matchSource === 'remote' ? ' is-remote' : ''}`}
                                  data-testid="im-chat-search-hit-source"
                                >
                                  {hit.matchSource === 'remote' ? '远端' : '本地'}
                                </span>
                              ) : null}
                              {hitWhen ? <span className="im-time-tag short">{hitWhen}</span> : null}
                            </span>
                          </div>
                          <div className="im-chat-search-hit-snip">
                            <HighlightInline text={cleanImPreviewText(hit.snippet)} query={chatSearchQuery} />
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
              ) : !chatSearchLoading ? (
                <div className="im-chat-search-empty">
                  <p>
                    {chatSearchQuery.trim()
                      ? `没有找到包含「${chatSearchQuery.trim()}」的消息`
                      : '当前筛选条件下没有匹配的消息'}
                  </p>
                  <span>试试换个更短的词，或调整上方筛选条件</span>
                </div>
              ) : null}
              {chatSearchIndexNotice ? (
                <p className="im-index-note">{chatSearchIndexNotice}</p>
              ) : null}
            </>
          )
        ) : curResState ? (
          <div className="im-res-pane" data-testid={`im-res-pane-${activeTab}`}>
            {curResState.loading && !curResState.items.length ? (
              <div className="im-chat-search-empty">
                <Loader2 className="im-spin" aria-hidden="true" />
                <p>正在加载会话资源…</p>
              </div>
            ) : curResState.errorText && !curResState.items.length ? (
              <div className="im-chat-search-empty" role="alert">
                <p>{curResState.errorText}</p>
                <button
                  type="button"
                  className="im-res-retry-btn"
                  onClick={() => void loadResourcePage(activeTab, { append: false, query: curResState.query, filters: curResState.filters })}
                >
                  <RotateCcw aria-hidden="true" />
                  <span>重试</span>
                </button>
              </div>
            ) : curResState.items.length === 0 ? (
              <div className="im-chat-search-empty">
                <FolderOpen aria-hidden="true" />
                <p>
                  {curResState.query.trim() || activeFiltersOn
                    ? '当前筛选条件下没有找到对应内容'
                    : `这个会话里还没有${RESOURCE_TABS.find((t) => t.id === activeTab)?.label ?? '相关'}内容`}
                </p>
                {curResState.query.trim() || activeFiltersOn ? (
                  <button
                    type="button"
                    className="im-res-retry-btn"
                    onClick={() => {
                      updateCurQuery('');
                      updateCurFilters(() => ({ ...DEFAULT_IM_CHAT_SEARCH_FILTERS }));
                    }}
                  >
                    清除条件
                  </button>
                ) : null}
              </div>
            ) : (
              <>
                {activeTab === 'media' ? (
                  <div className="im-res-media-groups" data-testid="im-res-media-grid">
                    {mediaGroups.map((grp) => (
                      <div key={grp.key} className="im-res-media-grp">
                        <div className="im-res-media-lbl">{grp.label}</div>
                        <div className="im-res-media-grid">
                          {grp.items.map((item) => (
                            <ResourceMediaTile
                              key={chatResourceStableKey(item)}
                              chatId={chatId}
                              item={item}
                              canSeeImages={canSeeImages}
                              fetchMedia={fetchMedia}
                              onJump={jumpFromResource}
                            />
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="im-res-list" data-testid={`im-res-list-${activeTab}`}>
                    {curResState.items.map((item: ImChatResourceItem) => {
                      const when = listWhen(item.createdAt);
                      const docMeta = activeTab === 'doc' ? docTypeBadge(item.docType) : null;
                      return (
                        <div
                          key={chatResourceStableKey(item)}
                          className="im-res-row"
                          data-testid={`im-res-item-${item.msgId}`}
                        >
                          <span className={`im-res-ic is-${activeTab}`} aria-hidden="true">
                            {activeTab === 'file' ? (
                              <File />
                            ) : activeTab === 'doc' ? (
                              docMeta?.kind === 'sheet' ? <FileSpreadsheet /> : <FileText />
                            ) : (
                              <Link2 />
                            )}
                          </span>
                          <div className="im-res-meta">
                            <div className="im-res-title-line">
                              <span className="im-res-title" title={item.title}>
                                <HighlightInline text={item.title} query={curResState.query} />
                              </span>
                              {docMeta ? <span className="im-res-tag short">{docMeta.label}</span> : null}
                            </div>
                            {activeTab === 'link' && item.url ? (
                              <div className="im-res-url" title={item.url}>{item.url}</div>
                            ) : null}
                            <div className="im-res-sub">
                              {item.senderName ? <span>{item.senderName}</span> : null}
                              {item.sizeBytes ? <span>{formatAttachmentSize(item.sizeBytes)}</span> : null}
                              {when ? <span className="short">{when}</span> : null}
                            </div>
                          </div>
                          <div className="im-res-acts">
                            {item.url ? (
                              <a
                                className="im-res-act-btn"
                                href={item.url}
                                target="_blank"
                                rel="noreferrer"
                                aria-label="打开链接"
                                title="在新标签页打开"
                              >
                                <ExternalLink aria-hidden="true" />
                              </a>
                            ) : null}
                            <button
                              type="button"
                              className="im-res-act-btn"
                              aria-label="定位到原消息"
                              title="定位到原消息"
                              data-testid={`im-res-jump-${item.msgId}`}
                              onClick={() => jumpFromResource(item)}
                            >
                              <LocateFixed aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {curResState.truncated ? (
                  <p className="im-index-note" data-testid="im-res-truncated">这一页有部分较长内容未完全列出，可缩小筛选范围继续查找。</p>
                ) : null}

                {curResState.errorText ? (
                  <div className="im-res-more-err" role="alert">
                    <span>{curResState.errorText}</span>
                    {(() => {
                      const expired: boolean =
                        curResState.errorCode === 'cursor_expired'
                        || curResState.errorCode === 'invalid_cursor'
                        || curResState.errorCode === 'expired_cursor'
                        || curResState.errorText.includes('过期');
                      return (
                        <button
                          type="button"
                          className="im-res-retry-btn"
                          onClick={() =>
                            void loadResourcePage(activeTab, {
                              append: !expired && Boolean(curResState.nextCursor),
                              query: curResState.query,
                              filters: curResState.filters,
                              cursor: expired ? undefined : curResState.nextCursor,
                            })
                          }
                        >
                          {expired ? '回到开头重试' : '重试加载'}
                        </button>
                      );
                    })()}
                  </div>
                ) : curResState.hasMore && curResState.nextCursor ? (
                  <div className="im-res-more-wrap">
                    <button
                      ref={loadMoreRef}
                      type="button"
                      className="im-older-btn"
                      disabled={curResState.loadingMore}
                      data-testid="im-res-load-more"
                      onClick={() =>
                        void loadResourcePage(activeTab, {
                          append: true,
                          query: curResState.query,
                          filters: curResState.filters,
                          cursor: curResState.nextCursor,
                        })
                      }
                    >
                      {curResState.loadingMore ? '正在加载更多…' : '加载更多'}
                    </button>
                  </div>
                ) : null}
              </>
            )}
          </div>
        ) : null}
      </div>
    </aside>
  );
};
