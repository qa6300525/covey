/**
 * 通用 im_chat 聊天客户端状态与轮询 Hook：
 * - 会话列表加载、全部/未读/@我/私聊/群聊筛选、带 since_rev 轻刷与分页加载，辅以按 (account_id, appKey) 隔离的轻量 IndexedDB 热缓存；
 * - 活跃期挂载 /api/plugins/dirty?wait=15 长轮询压低收新消息延迟，内存吃紧或旧服务端自动回退 10 秒轮询，切走或后台立即 0 QPS；
 * - 置顶会话、文件夹行；头像按批经 im_avatars 换成网页图片，换不到的画首字；
 * - 0 ms 本地快照与缓存正文秒搜，120 ms 插件本地索引快搜、350 ms 远端聚合检索人/群与聊天记录（旧插件或旧 Bridge 自动回落双接口）；
 * - 点击未聊联系人调 im_open_dm 进空白私聊草稿，绝不静默发空消息；
 * - 群成员列表按群内存缓存 5 分钟，输 @ 零请求本地过滤；
 * - 发信/引用回复按气泡队列化支持连发（不锁输入框），回执携带 message/chat_summary 时原地认领免发后补拉，严守 SENT/NOT_SENT/UNCERTAIN 三态。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type {
  ImAssistPayload,
  PluginImForwardMode,
  PluginImMention,
  PluginImSendFormat,
  PluginImSendResult,
  PluginIndexResponse,
  PluginOpPayload,
  PluginWorkbenchBadge,
  PluginWorkbenchRpcResult,
  SayFile,
} from '@shared/api.interface';
import {
  downloadUploadFile,
  fetchOutboxStatus,
  fetchPluginsDirty,
  getServerDegraded,
  postOutbox,
} from '@client/src/api/workbench';
import { PLUGINS_INDEX_KEY } from '@client/src/hooks/use-plugins';
import { newOpId, useWebContract } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import {
  badgeOptimisticFloors,
  confirmBadgeOptimisticOp,
  patchWorkbenchEntryBadge,
  registerBadgeOptimisticDelta,
  rollbackBadgeOptimisticOp,
  type WorkbenchAppItem,
} from './workbenchApps';
import {
  applyLocalMarkReadToList,
  applyMessageEdited,
  applyMessageRecalled,
  applyReadStatesToMessages,
  applySentChatSummary,
  buildForwardTargetFromContact,
  buildImMediaPayload,
  buildSearchFilterPayload,
  clearImChatCache,
  collectMessageEmojiKeys,
  computeImPollIntervals,
  computeImTabCounts,
  createClientMsgId,
  createImMediaScheduler,
  createImPrefetchBudget,
  createImRefreshCoalescer,
  dedupeChatResourceItems,
  DEFAULT_IM_CHAT_SEARCH_FILTERS,
  extractBareUrlsFromMessages,
  filterChatsLocal,
  filterLocalChatMessages,
  filterVisibleThreadActivity,
  finalizeSentMessage,
  formatImWriteError,
  hasActiveSearchFilters,
  hydrateImEmojiMapFromIdb,
  hydrateImListFromIdb,
  hydrateImMediaMapFromIdb,
  hydrateImThreadFromIdb,
  hydrateImTopicsFromIdb,
  IM_DIRTY_DEBOUNCE_MS,
  IM_EDIT_TEXT_MAX_BYTES,
  IM_EMOJI_KEYS_MAX,
  IM_FORWARD_COMMENT_MAX_CHARS,
  IM_FORWARD_MSGS_MAX,
  IM_FORWARD_TARGETS_MAX,
  IM_IDLE_PREFETCH_LIMIT,
  IM_MEDIA_PRIO,
  IM_MUTED_DIRTY_MERGE_MS,
  IM_READ_STATE_MSGS_MAX,
  IM_SEARCH_PLUGIN_DEBOUNCE_MS,
  IM_SEARCH_REMOTE_DEBOUNCE_MS,
  imAttachmentSummaryText,
  imCacheScope,
  imChatMemory,
  imListView,
  loadImLastChatId,
  mediaKey,
  isMemberCacheFresh,
  mergeIncrementalRefresh,
  mergeMarkReadSource,
  mergeMessages,
  mergeTopicThreads,
  parseImAvatarsResult,
  parseImAssistResult,
  parseImChatInfoResult,
  parseImChatResourcesResult,
  parseImChatsResult,
  parseImChatsSearchResult,
  parseImChatStateResult,
  parseImContactsResult,
  parseImEditResult,
  parseImEmojiCatalogResult,
  parseImEmojisResult,
  parseImLinkPreviewResult,
  parseImMarkReadResult,
  parseImMediaFileResult,
  parseImMediaResult,
  parseImMembersResult,
  parseImMergeForwardResult,
  parseImMessagesResult,
  parseImOpenDmResult,
  parseImReadStateResult,
  parseImRecallResult,
  parseImSearchResult,
  parseImSendResult,
  parseImThreadMessagesResult,
  parseImThreadsResult,
  parseImUserProfileResult,
  persistImEmojiMapToIdb,
  persistImListToIdb,
  persistImMediaMapToIdb,
  persistImThreadToIdb,
  persistImTopicsToIdb,
  pickImPrefetchCandidates,
  previewRepliesToMessages,
  pruneUnusedMentions,
  resolveOptimisticSelfSender,
  saveImLastChatId,
  searchLocalCachedMessages,
  searchLocalChatMessages,
  searchLocalSnapshot,
  seedInlineMediaFromChats,
  seedInlineMediaFromMessages,
  selectReadStatePollIds,
  supportsImMediaVariant,
  threadActivityDismissKey,
  utf8ByteLength,
  type ImAssistParsed,
  type ImAttachment,
  type ImChatFilter,
  type ImChatInfo,
  type ImChatResourceItem,
  type ImChatResourceKind,
  type ImChatSearchFilters,
  type ImChatsSummary,
  type ImChatSummary,
  type ImContact,
  type ImEmojiCatalogGroup,
  type ImFolder,
  type ImListCache,
  type ImMediaFile,
  type ImMediaImage,
  type ImMediaPriority,
  type ImMediaVariant,
  type ImMember,
  type ImMessage,
  type ImOpenDmDraft,
  type ImReadUser,
  type ImReplyRef,
  type ImRpcErrorInfo,
  type ImSearchMessageHit,
  type ImSummaryCard,
  type ImSystemNotice,
  type ImThreadActivity,
  type ImThreadPreviewReply,
  type ImThreadSummary,
  type ImUserProfile,
} from './imChat';
import { cancelQueuedImPrefetches, invalidateImBlob } from './imMediaBlob';

export interface ImOpenThreadTarget {
  chatId: string;
  threadId: string;
  rootMsgId: string;
  topicTitle: string;
  rootMessage: ImMessage;
  replyCount: number;
  isNormalGroupThread: boolean;
}

interface CachedMembers {
  members: ImMember[];
  total?: number;
  humanCount?: number;
  botCount?: number;
  truncated: boolean;
  truncatedNotice: string;
  fetchedAt: number;
}

export interface UseImChatState {
  chats: ImChatSummary[];
  visibleChats: ImChatSummary[];
  /** 列表里的文件夹行（只在“全部”里出现），各自记着排在哪个会话后面 */
  folders: ImFolder[];
  /** 置顶的会话（按置顶顺序） */
  pinned: ImChatSummary[];
  /** 置顶总数（插件给 pinned_total 时以它为准，未给按 pinned.length） */
  pinnedTotal: number;
  /** 正在看哪个文件夹里面；null 是在主列表 */
  openFolder: ImFolder | null;
  enterFolder: (folder: ImFolder) => void;
  leaveFolder: () => void;
  /** 当前缓存隔离键，供头像组件按具体 key 细粒度订阅（避免单张头像到达引起整树重渲染） */
  cacheScope: string;
  chatsLoading: boolean;
  chatsHasMore: boolean;
  chatsError: string;
  filter: ImChatFilter;
  setFilter: (next: ImChatFilter) => void;
  searchQuery: string;
  setSearchQuery: (q: string) => void;
  triggerRemoteSearch: () => void;
  clearSearch: () => void;
  searchLoading: boolean;
  /** 0 ms 本地优先命中的会话（横跨主列表、置顶与已缓存视图） */
  localSearchChats: ImChatSummary[];
  searchContacts: ImContact[];
  searchChats: ImChatSummary[];
  /** 消息正文搜索命中片段（0 ms 本地缓存线程 + 远端 im_search 合并去重） */
  searchMessages: ImSearchMessageHit[];
  searchIndexNotice: string;
  /** 当前会话内搜索状态（调用 im_search(chat_id) + 当前已加载消息 0 ms 互补） */
  chatSearchQuery: string;
  setChatSearchQuery: (q: string) => void;
  triggerChatSearch: () => void;
  clearChatSearch: () => void;
  chatSearchLoading: boolean;
  chatSearchResults: ImSearchMessageHit[];
  chatSearchError: string;
  chatSearchIndexNotice: string;
  selectedChatId: string;
  selectedChat: ImChatSummary | null;
  draftDm: ImOpenDmDraft | null;
  selectChat: (chatId: string, chatHint?: ImChatSummary, opts?: { silentRestore?: boolean }) => void;
  /** 用户在刷新恢复的会话内交互时解除静默守卫并按规矩本地消红点 */
  acknowledgeActiveChatRead: () => void;
  /** 桌面端悬停预取单个会话最新一页（并发 1、遇前台让路、受 10 分钟 20 会话预算约束） */
  prefetchChat: (chatId: string, chatType?: ImChatSummary['chatType']) => void;
  openContactDm: (contact: ImContact) => Promise<void>;
  clearSelection: () => void;
  messages: ImMessage[];
  /** 比当前主时间线最新消息更新、且只在话题内显示的回复提示（最新页或增量刷新整体替换，切会话清空） */
  threadActivity: ImThreadActivity[];
  messagesLoading: boolean;
  loadingOlder: boolean;
  messagesHasMore: boolean;
  messagesError: string;
  /** 处于历史锚点上下文视图（搜索定位到较早消息且下方仍有更新消息） */
  anchorMode: boolean;
  anchorMsgId: string;
  anchorSeq: number;
  newSinceAnchor: number;
  openMessageContext: (chatId: string, opts: { pos?: number; msgId: string; chatHint?: ImChatSummary }) => Promise<void>;
  jumpToLatest: () => Promise<void>;
  loadOlderMessages: () => Promise<void>;
  refreshActiveChat: () => Promise<void>;
  refreshChatList: () => Promise<void>;
  members: ImMember[];
  membersTotal?: number;
  membersHumanCount?: number;
  membersBotCount?: number;
  membersLoading: boolean;
  membersTruncated: boolean;
  membersTruncatedNotice: string;
  ensureMembersLoaded: (chatId: string, opts?: { silent?: boolean }) => Promise<void>;
  /** 按需为视口可见项（如 @ 选人弹窗可见成员）请求头像 */
  requestAvatars: (keys: readonly string[], opts?: { priority?: boolean }) => void;
  /** 按需批量请求官方小表情图片（去重，每批最多 64 个，命中前端内存缓存不重复拉） */
  requestEmojis: (keys: readonly string[]) => void;
  /** 拉取合并转发消息详情（受 merge_forward_detail 能力位控制，支持递归嵌套） */
  fetchMergeForward: (chatId: string, msgId: string, opts?: { force?: boolean }) => Promise<{
    title: string;
    messages: ImMessage[];
    truncated: boolean;
    depthLimited: boolean;
    error: ImRpcErrorInfo | null;
  }>;
  /** 查询单条本人消息的已读/未读成员列表（受 message_read_state 能力位控制，严守只读） */
  fetchReadStateDetail: (chatId: string, msgId: string, cursor?: string) => Promise<{
    readUsers: ImReadUser[];
    unreadUsers: ImReadUser[];
    hasReadUsers: boolean;
    hasUnreadUsers: boolean;
    nextCursor: string;
    hasMore: boolean;
    truncated: boolean;
    error: ImRpcErrorInfo | null;
  }>;
  /** 独立搜索转发目标会话（不干扰左侧主搜索框状态） */
  searchForwardTargets: (query: string) => Promise<ImChatSummary[]>;
  /** 单条或合并转发消息至 1–10 个目标会话（严守 SENT/NOT_SENT/UNCERTAIN 三态，绝不自动重试） */
  forwardMessages: (opts: {
    chatId: string;
    msgIds: readonly string[];
    targetChatIds: readonly string[];
    mode: PluginImForwardMode;
    comment?: string;
  }) => Promise<{
    outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
    sentCount?: number;
    failedCount?: number;
    errorText: string;
    errorCode: string;
  }>;
  /** 撤回自己发出的消息（严守仅本人消息，uncertain 明确提示去原会话核对不重试） */
  recallMessage: (chatId: string, msg: ImMessage) => Promise<{
    ok: boolean;
    uncertain: boolean;
    errorText: string;
    errorCode: string;
  }>;
  /** 编辑自己发出的消息正文（非空 <= 12 KB，保留 @ 提及，uncertain 明确提示不重试） */
  editMessage: (
    chatId: string,
    msg: ImMessage,
    nextText: string,
    mentions?: readonly PluginImMention[],
    format?: PluginImSendFormat,
  ) => Promise<{
    ok: boolean;
    uncertain: boolean;
    errorText: string;
    errorCode: string;
  }>;
  /** 会话内搜索是否正在或已合并平台远端历史结果 */
  chatSearchRemoteIncluded: boolean;
  /** 会话内搜索多维筛选条件（发言人 / 时间 / 附件类型） */
  chatSearchFilters: ImChatSearchFilters;
  setChatSearchFilters: (next: ImChatSearchFilters | ((prev: ImChatSearchFilters) => ImChatSearchFilters)) => void;
  /** 按类分页加载会话资源（file / media / doc / link），走 im_chat_resources 只读通道 */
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
  /** 消息页/话题页返回的动态撤回与编辑时限秒数（0 表示不限时，undefined 表示未下发） */
  recallWindowSeconds?: number;
  editWindowSeconds?: number;
  replyTo: ImReplyRef | null;
  setReplyTo: (ref: ImReplyRef | null) => void;
  replyInThread: boolean;
  setReplyInThread: (v: boolean) => void;
  sending: boolean;
  sendingCount: number;
  sendMessage: (
    text: string,
    mentions: readonly PluginImMention[],
    files?: readonly SayFile[],
    format?: PluginImSendFormat,
  ) => Promise<{
    outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
    keepDraft: boolean;
  }>;
  retryFailedMessage: (msgId: string) => Promise<void>;
  dismissLocalMessage: (msgId: string) => void;
  permError: ImRpcErrorInfo | null;
  dismissPermError: () => void;
  rateLimitNote: string;
  loadMoreChats: () => Promise<void>;
  /** 换一张聊天图片的网页图片编号；支持按视口优先级排队、切群取消与灯箱原图 variant */
  fetchMedia: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    opts?: { variant?: ImMediaVariant; staleImageId?: string; priority?: ImMediaPriority; force?: boolean; pinned?: boolean },
  ) => Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }>;
  /** 图片滚入视口时原地提升队列优先级 */
  bumpMediaPriority: (
    chatId: string,
    msgId: string,
    resourceKey: string,
    priority: ImMediaPriority,
    variant?: ImMediaVariant,
  ) => void;
  /** 410/404 时清除失效图片映射与 blob 缓存并自动回退重拉一次（防死循环） */
  recoverExpiredMedia: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    badImageId: string,
    variant?: ImMediaVariant,
    opts?: { bypassGuard?: boolean },
  ) => Promise<{ image?: ImMediaImage; reason?: string; skipped?: boolean }>;
  /** 下载聊天里的普通文件（走 im_media kind='file' + /api/uploads/:id/download） */
  downloadMediaFile: (chatId: string, msgId: string, att: { resourceKey?: string; name?: string }) => Promise<{ ok: boolean; reason?: string }>;
  /** 话题群卡片流模式与操作 */
  isTopicMode: boolean;
  topicThreads: ImThreadSummary[];
  topicSystemNotices: ImSystemNotice[];
  topicsLoading: boolean;
  topicsLoadingOlder: boolean;
  topicsHasMore: boolean;
  topicsError: string;
  loadOlderTopics: () => Promise<void>;
  createTopic: (
    topicTitle: string,
    text: string,
    mentions: readonly PluginImMention[],
    files?: readonly SayFile[],
    format?: PluginImSendFormat,
  ) => Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }>;
  retryFailedTopic: (threadId: string) => Promise<void>;
  dismissLocalTopic: (threadId: string) => void;
  /** 统一话题详情抽屉（话题群与普通群话题串共用） */
  drawerThread: ImOpenThreadTarget | null;
  drawerMessages: ImMessage[];
  drawerReplyCount: number;
  drawerLoading: boolean;
  drawerLoadingOlder: boolean;
  drawerHasMore: boolean;
  drawerError: string;
  drawerSending: boolean;
  openTopicDrawer: (target: ImOpenThreadTarget, previewReplies?: readonly ImThreadPreviewReply[]) => void;
  closeTopicDrawer: () => void;
  loadOlderDrawerMessages: () => Promise<void>;
  refreshDrawer: () => Promise<void>;
  sendDrawerReply: (
    text: string,
    mentions: readonly PluginImMention[],
    files?: readonly SayFile[],
    syncToChat?: boolean,
    format?: PluginImSendFormat,
  ) => Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }>;
  retryFailedDrawerMessage: (msgId: string) => Promise<void>;
  dismissLocalDrawerMessage: (msgId: string) => void;
  /** 纯本地即时消红点与未读软留存 */
  unreadChatsCount: number;
  mentionChatsCount: number;
  setReadingAtBottom: (atBottom: boolean) => void;
  /** 进入会话前锁存的本地已读水位与未读 @我 位置（绝不上报远端已读） */
  entryReadPos: number;
  entryAtMePos: number;
  entryUnreadCount: number;
  clearEntryMarkers: () => void;
  /** 历史锚点视图下向下续载更新消息 */
  loadingNewer: boolean;
  loadNewerMessages: () => Promise<void>;
  /** 链接自动标题与预览卡映射（仅懒拉当前可见会话裸链，10 分钟 TTL 缓存） */
  linkPreviews: ReadonlyMap<string, ImSummaryCard>;
  /** 输入栏官方小表情目录 */
  emojiCatalog: ImEmojiCatalogGroup[];
  emojiCatalogLoading: boolean;
  emojiCatalogError: string;
  ensureEmojiCatalogLoaded: (opts?: { force?: boolean }) => Promise<void>;
  /** 拉取可内联播放的语音/视频文件元信息与视频封面 */
  resolvePlayableMedia: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    kind: 'audio' | 'media',
  ) => Promise<{ file?: ImMediaFile; reason?: string }>;
  fetchVideoCover: (chatId: string, msgId: string, coverKey: string) => Promise<{ image?: ImMediaImage; reason?: string }>;
  /** 当前群聊详情与公告（im_chat_info） */
  chatInfo: ImChatInfo | null;
  /** 点击头像按需查询成员资料卡（im_user_profile，5 分钟缓存 + 单飞去重） */
  fetchUserProfile: (userId: string, chatId?: string) => Promise<{ profile: ImUserProfile | null; error: string }>;
  /** 左栏会话置顶与免打扰（im_set_pin / im_set_mute，严禁自动重试与标未读） */
  chatStateBusy: boolean;
  setChatPin: (chat: ImChatSummary, pinned: boolean) => Promise<{ ok: boolean; uncertain: boolean; errorText: string }>;
  setChatMute: (chat: ImChatSummary, muted: boolean) => Promise<{ ok: boolean; uncertain: boolean; errorText: string }>;
  /** 宿主通用只读 AI 摘要与帮拟回复（im_assist，支持取消，绝不自动发消息） */
  canAiAssist: boolean;
  runImAssist: (payload: ImAssistPayload, signal?: AbortSignal) => Promise<ImAssistParsed>;
}

/** 同时最多几张聊天图片在取：提升至 4 并发以缩短多图群冷图排队等待 */
const MEDIA_CONCURRENCY = 4;
/** 一批最多换几个头像（和 Bridge 的 IM_AVATAR_KEYS_MAX 一致），支持 2 并发按优先级拉取 */
const AVATAR_BATCH = 20;
const AVATAR_CONCURRENCY = 2;
const AVATAR_GATHER_MS = 120;
const EMOJI_BATCH = IM_EMOJI_KEYS_MAX;
const EMOJI_CONCURRENCY = 2;
const EMOJI_GATHER_MS = 100;
const READ_STATE_POLL_DEBOUNCE_MS = 450;
const READ_STATE_POLL_MIN_GAP_MS = 8_000;
const CHAT_SEARCH_REMOTE_DEBOUNCE_MS = 420;
const IDB_HYDRATE_TIMEOUT_MS = 150;
const MEDIA_MAP_PERSIST_MS = 500;
const DIRTY_LONG_POLL_WAIT_S = 15;
const DIRTY_FALLBACK_RETRY_MS = 10_000;
const DIRTY_NEXT_TICK_MS = 150;

export function useImChat(app: WorkbenchAppItem, paneActive: boolean): UseImChatState {
  const qc = useQueryClient();
  const webContract: number | undefined = useWebContract();
  const webContractRef = useRef<number | undefined>(webContract);
  webContractRef.current = webContract;
  const pluginId: string = app.pluginId;
  const entryId: string = app.entryId;
  const authAccount: string = app.authAccount || '';
  const cacheScope: string = imCacheScope(authAccount, app.key);
  const dirtyHintRealtime: boolean = Boolean(app.capabilities.dirty_hint_realtime);
  const canAvatars: boolean = Boolean(app.capabilities.avatars);
  const canTopicThreads: boolean = Boolean(app.capabilities.topic_threads);
  const canLocalMarkRead: boolean = Boolean(app.capabilities.local_mark_read);
  const canMergeForwardDetail: boolean = Boolean(app.capabilities.merge_forward_detail);
  const canEmojiAssets: boolean = Boolean(app.capabilities.emoji_assets);
  const canMessageReadState: boolean = Boolean(app.capabilities.message_read_state);
  const canSearchRemoteMessages: boolean = Boolean(app.capabilities.search_remote_messages);
  const canForwardMessage: boolean = Boolean(app.capabilities.forward_message);
  const canRecallOwnMessage: boolean = Boolean(app.capabilities.recall_own_message);
  const canEditOwnMessage: boolean = Boolean(app.capabilities.edit_own_message);
  const canLinkPreview: boolean = Boolean(app.capabilities.link_preview);
  const canEmojiCatalog: boolean = Boolean(app.capabilities.emoji_catalog);
  const canChatInfo: boolean = Boolean(app.capabilities.chat_info);
  const canUserProfile: boolean = Boolean(app.capabilities.user_profile);
  const canSetChatPin: boolean = Boolean(app.capabilities.set_chat_pin);
  const canSetChatMute: boolean = Boolean(app.capabilities.set_chat_mute);
  const canSendMarkdown: boolean = Boolean(app.capabilities.send_markdown);
  const canSearchFilters: boolean = Boolean(app.capabilities.search_filters);
  const canChatResources: boolean = Boolean(app.capabilities.chat_resources);
  const canAiAssist: boolean = webContract === undefined || webContract >= 93;

  const [pageVisible, setPageVisible] = useState<boolean>(
    () => typeof document === 'undefined' || document.visibilityState === 'visible',
  );
  useEffect(() => {
    const onVis = (): void => setPageVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, []);

  const aliveRef = useRef<boolean>(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const [chats, setChats] = useState<ImChatSummary[]>(() => imChatMemory.list(cacheScope, 'all')?.chats ?? []);
  const [chatsLoading, setChatsLoading] = useState<boolean>(false);
  const [chatsNextCursor, setChatsNextCursor] = useState<string>(() => imChatMemory.list(cacheScope, 'all')?.nextCursor ?? '');
  const [chatsHasMore, setChatsHasMore] = useState<boolean>(() => imChatMemory.list(cacheScope, 'all')?.hasMore ?? false);
  const [chatsError, setChatsError] = useState<string>('');
  const [filter, setFilterState] = useState<ImChatFilter>('all');
  const [folders, setFolders] = useState<ImFolder[]>(() => imChatMemory.list(cacheScope, 'all')?.folders ?? []);
  const [pinned, setPinned] = useState<ImChatSummary[]>(() => imChatMemory.list(cacheScope, 'all')?.pinned ?? []);
  const [pinnedTotal, setPinnedTotal] = useState<number>(() => imChatMemory.list(cacheScope, 'all')?.pinnedTotal ?? 0);
  const [listSummary, setListSummary] = useState<ImChatsSummary | undefined>(
    () => imChatMemory.list(cacheScope, 'all')?.summary,
  );
  const [openFolder, setOpenFolder] = useState<ImFolder | null>(null);

  const [searchQuery, setSearchQueryState] = useState<string>('');
  const [searchLoading, setSearchLoading] = useState<boolean>(false);
  const [searchRemoteQuery, setSearchRemoteQuery] = useState<string>('');
  const [searchContacts, setSearchContacts] = useState<ImContact[]>([]);
  const [searchChats, setSearchChats] = useState<ImChatSummary[]>([]);
  const [searchRemoteMessages, setSearchRemoteMessages] = useState<ImSearchMessageHit[]>([]);
  const [searchIndexNotice, setSearchIndexNotice] = useState<string>('');

  const [chatSearchQuery, setChatSearchQueryState] = useState<string>('');
  const [chatSearchFilters, setChatSearchFilters] = useState<ImChatSearchFilters>(() => ({ ...DEFAULT_IM_CHAT_SEARCH_FILTERS }));
  const [chatSearchLoading, setChatSearchLoading] = useState<boolean>(false);
  const [chatSearchRemoteQuery, setChatSearchRemoteQuery] = useState<string>('');
  const [chatSearchRemoteChatId, setChatSearchRemoteChatId] = useState<string>('');
  const [chatSearchRemoteHits, setChatSearchRemoteHits] = useState<ImSearchMessageHit[]>([]);
  const [chatSearchError, setChatSearchError] = useState<string>('');
  const [chatSearchIndexNotice, setChatSearchIndexNotice] = useState<string>('');
  const [chatSearchRemoteIncluded, setChatSearchRemoteIncluded] = useState<boolean>(false);
  const chatSearchReqSeqRef = useRef<number>(0);
  const chatSearchStageRef = useRef<number>(0);
  const [recallWindowSeconds, setRecallWindowSeconds] = useState<number | undefined>(undefined);
  const [editWindowSeconds, setEditWindowSeconds] = useState<number | undefined>(undefined);

  const [selectedChatId, setSelectedChatId] = useState<string>('');
  const [extraSelectedChat, setExtraSelectedChat] = useState<ImChatSummary | null>(null);
  const [draftDm, setDraftDm] = useState<ImOpenDmDraft | null>(null);

  const [messages, setMessages] = useState<ImMessage[]>([]);
  const [rawThreadActivity, setRawThreadActivity] = useState<ImThreadActivity[]>([]);
  const rawThreadActivityRef = useRef<ImThreadActivity[]>(rawThreadActivity);
  rawThreadActivityRef.current = rawThreadActivity;
  const [dismissedActivityKeys, setDismissedActivityKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [messagesLoading, setMessagesLoading] = useState<boolean>(false);
  const [loadingOlder, setLoadingOlder] = useState<boolean>(false);
  const [messagesNextCursor, setMessagesNextCursor] = useState<string>('');
  const [messagesHasMore, setMessagesHasMore] = useState<boolean>(false);
  const [messagesError, setMessagesError] = useState<string>('');
  const [anchorMode, setAnchorMode] = useState<boolean>(false);
  const [anchorMsgId, setAnchorMsgId] = useState<string>('');
  const [anchorSeq, setAnchorSeq] = useState<number>(0);
  const [newSinceAnchor, setNewSinceAnchor] = useState<number>(0);
  const [loadingNewer, setLoadingNewer] = useState<boolean>(false);
  const [entryReadPos, setEntryReadPos] = useState<number>(0);
  const [entryAtMePos, setEntryAtMePos] = useState<number>(0);
  const [entryUnreadCount, setEntryUnreadCount] = useState<number>(0);
  const entryLatchedRef = useRef<{ chatId: string; latchedServer: boolean }>({ chatId: '', latchedServer: false });

  // 第二批只读增强与会话状态（按能力位渐进开启）
  const [linkPreviews, setLinkPreviews] = useState<ReadonlyMap<string, ImSummaryCard>>(() => new Map());
  const linkPreviewCacheRef = useRef<Map<string, { card: ImSummaryCard | null; savedAt: number }>>(new Map());
  const linkPreviewInFlightRef = useRef<Set<string>>(new Set());
  const linkPreviewOffRef = useRef<boolean>(false);
  const [emojiCatalog, setEmojiCatalog] = useState<ImEmojiCatalogGroup[]>([]);
  const [emojiCatalogLoading, setEmojiCatalogLoading] = useState<boolean>(false);
  const [emojiCatalogError, setEmojiCatalogError] = useState<string>('');
  const emojiCatalogLoadedScopeRef = useRef<string>('');
  const emojiCatalogOffRef = useRef<boolean>(false);
  const playableMediaCacheRef = useRef<Map<string, ImMediaFile>>(new Map());
  const [chatInfo, setChatInfo] = useState<ImChatInfo | null>(null);
  const chatInfoCacheRef = useRef<Map<string, { info: ImChatInfo | null; savedAt: number }>>(new Map());
  const chatInfoOffRef = useRef<boolean>(false);
  const userProfileCacheRef = useRef<Map<string, { profile: ImUserProfile; savedAt: number }>>(new Map());
  const userProfileInFlightRef = useRef<Map<string, Promise<{ profile: ImUserProfile | null; error: string }>>>(new Map());
  const userProfileOffRef = useRef<boolean>(false);
  const [chatStateBusy, setChatStateBusy] = useState<boolean>(false);

  const [members, setMembers] = useState<ImMember[]>([]);
  const [membersTotal, setMembersTotal] = useState<number | undefined>(undefined);
  const [membersHumanCount, setMembersHumanCount] = useState<number | undefined>(undefined);
  const [membersBotCount, setMembersBotCount] = useState<number | undefined>(undefined);
  const [membersLoading, setMembersLoading] = useState<boolean>(false);
  const [membersTruncated, setMembersTruncated] = useState<boolean>(false);
  const [membersTruncatedNotice, setMembersTruncatedNotice] = useState<string>('');

  const [replyTo, setReplyTo] = useState<ImReplyRef | null>(null);
  const [replyInThread, setReplyInThread] = useState<boolean>(false);
  const [sendingCount, setSendingCount] = useState<number>(0);
  const [dirtyLongPollOk, setDirtyLongPollOk] = useState<boolean>(false);

  const [permError, setPermError] = useState<ImRpcErrorInfo | null>(null);
  const [rateLimitNote, setRateLimitNote] = useState<string>('');

  // 话题群卡片流状态
  const [topicThreads, setTopicThreads] = useState<ImThreadSummary[]>([]);
  const [topicSystemNotices, setTopicSystemNotices] = useState<ImSystemNotice[]>([]);
  const [topicsLoading, setTopicsLoading] = useState<boolean>(false);
  const [topicsLoadingOlder, setTopicsLoadingOlder] = useState<boolean>(false);
  const [topicsNextCursor, setTopicsNextCursor] = useState<string>('');
  const [topicsHasMore, setTopicsHasMore] = useState<boolean>(false);
  const [topicsError, setTopicsError] = useState<string>('');
  const [topicThreadsUnsupported, setTopicThreadsUnsupported] = useState<boolean>(false);

  // 统一话题详情抽屉状态（话题群与普通群话题串共用）
  const [drawerThread, setDrawerThread] = useState<ImOpenThreadTarget | null>(null);
  const [drawerMessages, setDrawerMessages] = useState<ImMessage[]>([]);
  const [drawerReplyCount, setDrawerReplyCount] = useState<number>(0);
  const [drawerLoading, setDrawerLoading] = useState<boolean>(false);
  const [drawerLoadingOlder, setDrawerLoadingOlder] = useState<boolean>(false);
  const [drawerNextCursor, setDrawerNextCursor] = useState<string>('');
  const [drawerHasMore, setDrawerHasMore] = useState<boolean>(false);
  const [drawerError, setDrawerError] = useState<string>('');
  const [drawerSendingCount, setDrawerSendingCount] = useState<number>(0);

  // 纯本地消红点：未读筛选页签下软留存已点开的会话，防列表瞬间跳行；同时记下尚未被新 summary 追平的本地消红会话
  const [sessionReadIds, setSessionReadIds] = useState<Set<string>>(() => new Set());
  const [localClearedUnmutedIds, setLocalClearedUnmutedIds] = useState<Set<string>>(() => new Set());
  const [localClearedMentionIds, setLocalClearedMentionIds] = useState<Set<string>>(() => new Set());

  const chatsRevRef = useRef<string>(imChatMemory.list(cacheScope, 'all')?.rev ?? '');
  const listSummaryRef = useRef<ImChatsSummary | undefined>(listSummary);
  listSummaryRef.current = listSummary;
  const appDirtyRevRef = useRef<number>(app.dirtyRev);
  appDirtyRevRef.current = app.dirtyRev;
  const dirtyLongPollOkRef = useRef<boolean>(dirtyLongPollOk);
  dirtyLongPollOkRef.current = dirtyLongPollOk;
  const drawerHasMoreRef = useRef<boolean>(drawerHasMore);
  drawerHasMoreRef.current = drawerHasMore;
  const drawerNextCursorRef = useRef<string>(drawerNextCursor);
  drawerNextCursorRef.current = drawerNextCursor;
  const latestMsgIdRef = useRef<string>('');
  const latestThreadPosRef = useRef<number>(0);
  const drawerLatestPosRef = useRef<number>(0);
  // `messages` 现在属于哪个会话：只在它和选中会话一致时写回内存缓存
  const threadChatRef = useRef<string>('');
  const topicFeedChatRef = useRef<string>('');
  const selectedChatIdRef = useRef<string>('');
  selectedChatIdRef.current = selectedChatId;
  const drawerThreadRef = useRef<ImOpenThreadTarget | null>(null);
  drawerThreadRef.current = drawerThread;
  const chatsRef = useRef<ImChatSummary[]>(chats);
  chatsRef.current = chats;
  const pinnedRef = useRef<ImChatSummary[]>(pinned);
  pinnedRef.current = pinned;
  const filterRef = useRef<ImChatFilter>(filter);
  filterRef.current = filter;
  const atBottomRef = useRef<boolean>(true);
  const anchorModeRef = useRef<boolean>(false);
  anchorModeRef.current = anchorMode;
  const pendingAnchorRef = useRef<{ chatId: string; pos?: number; msgId: string; threadId?: string } | null>(null);
  const openTopicDrawerRef = useRef<(target: ImOpenThreadTarget, previewReplies?: readonly ImThreadPreviewReply[]) => void>(
    () => undefined,
  );
  const messagesRef = useRef<ImMessage[]>(messages);
  messagesRef.current = messages;
  const localReadFloorRef = useRef<Map<string, { readPos: number; readAtMs: number }>>(new Map());
  const topicInFlightRef = useRef<boolean>(false);
  const drawerInFlightRef = useRef<boolean>(false);
  const topicIdbPersistTimerRef = useRef<number | null>(null);
  const activeScopeRef = useRef<string>(cacheScope);
  const msgInFlightRef = useRef<boolean>(false);
  const listInFlightRef = useRef<boolean>(false);
  // 用户点出来的查询还没回来的条数：后台轮询和预取车道见到就让路，不和点击抢插件
  const userOpsRef = useRef<number>(0);
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const pageVisibleRef = useRef<boolean>(pageVisible);
  pageVisibleRef.current = pageVisible;
  const mediaSchedulerRef = useRef(createImMediaScheduler(MEDIA_CONCURRENCY));
  const mediaInflightRef = useRef<Map<string, Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }>>>(new Map());
  const mediaVariantUnsupportedRef = useRef<boolean>(false);
  const mediaRecoveryGuardRef = useRef<Map<string, number>>(new Map());
  const listRefreshCoalescerRef = useRef(createImRefreshCoalescer());
  const listRefreshTimerRef = useRef<number | null>(null);
  const listRefreshPendingAfterFlightRef = useRef<boolean>(false);
  const restoredChatNoMarkReadRef = useRef<string>('');
  const didRestoreLastChatScopeRef = useRef<string>('');
  const prefetchBudgetRef = useRef(createImPrefetchBudget());
  const prefetchStateRef = useRef<{
    running: boolean;
    hoverQueue: Array<{ chatId: string; chatType: ImChatSummary['chatType'] }>;
    idleQueue: Array<{ chatId: string; chatType: ImChatSummary['chatType'] }>;
    queuedSet: Set<string>;
    idleHandle: number | null;
    idleIsRic: boolean;
    pumpTimer: number | null;
  }>({
    running: false,
    hoverQueue: [],
    idleQueue: [],
    queuedSet: new Set(),
    idleHandle: null,
    idleIsRic: false,
    pumpTimer: null,
  });
  const pumpPrefetchRef = useRef<() => void>(() => undefined);
  const requestSilentChatListRefreshRef = useRef<(opts?: { minDelayMs?: number }) => void>(() => undefined);
  const searchReqSeqRef = useRef<number>(0);
  const searchStageRef = useRef<number>(0);
  const searchFallbackRef = useRef<boolean>(false);
  const memberCacheRef = useRef<Map<string, CachedMembers>>(new Map());
  const membersInFlightRef = useRef<Map<string, Promise<void>>>(new Map());
  const markReadInFlightPosRef = useRef<Map<string, number>>(new Map());
  const forceRefreshUnsupportedRef = useRef<boolean>(false);
  const prevDirtyRevRef = useRef<number>(app.dirtyRev);
  const dirtySinceRef = useRef<string>('');
  const dirtyUnsupportedRef = useRef<boolean>(false);
  const dirtySyncTimerRef = useRef<number | null>(null);
  const dirtyPendingChatsRef = useRef<Set<string> | 'all'>(new Set());
  const mutedDirtyTimerRef = useRef<number | null>(null);
  const knownChatsRef = useRef<Map<string, ImChatSummary>>(new Map());
  const sendQueuesRef = useRef<Map<string, Promise<void>>>(new Map());
  const resolvedDraftChatsRef = useRef<Map<string, string>>(new Map());
  const idbPersistTimerRef = useRef<number | null>(null);
  const mediaMapPersistTimerRef = useRef<number | null>(null);
  const emojiMapPersistTimerRef = useRef<number | null>(null);
  const avatarQueueRef = useRef<{
    priority: Set<string>;
    waiting: Set<string>;
    inFlightKeys: Set<string>;
    missed: Set<string>;
    timer: number | null;
    inflight: number;
    off: boolean;
  }>({
    priority: new Set(),
    waiting: new Set(),
    inFlightKeys: new Set(),
    missed: new Set(),
    timer: null,
    inflight: 0,
    off: false,
  });
  const emojiQueueRef = useRef<{
    waiting: Set<string>;
    inFlightKeys: Set<string>;
    missed: Set<string>;
    timer: number | null;
    inflight: number;
    off: boolean;
  }>({
    waiting: new Set(),
    inFlightKeys: new Set(),
    missed: new Set(),
    timer: null,
    inflight: 0,
    off: false,
  });
  const mergeForwardCacheRef = useRef<Map<string, { title: string; messages: ImMessage[]; truncated: boolean; depthLimited: boolean }>>(
    new Map(),
  );
  const readStatePollRef = useRef<{
    timer: number | null;
    inFlight: boolean;
    off: boolean;
    lastChatId: string;
    lastSig: string;
    lastAtMs: number;
  }>({
    timer: null,
    inFlight: false,
    off: false,
    lastChatId: '',
    lastSig: '',
    lastAtMs: 0,
  });

  const schedulePersistMediaMap = useCallback((): void => {
    const scopeAtCall = activeScopeRef.current;
    if (mediaMapPersistTimerRef.current !== null) window.clearTimeout(mediaMapPersistTimerRef.current);
    mediaMapPersistTimerRef.current = window.setTimeout(() => {
      mediaMapPersistTimerRef.current = null;
      const snapshot = imChatMemory.exportMediaMap(scopeAtCall);
      if (snapshot.avatars.length || snapshot.media.length) {
        void persistImMediaMapToIdb(authAccount, app.key, snapshot);
      }
    }, MEDIA_MAP_PERSIST_MS);
  }, [app.key, authAccount]);

  const schedulePersistEmojiMap = useCallback((): void => {
    const scopeAtCall = activeScopeRef.current;
    if (emojiMapPersistTimerRef.current !== null) window.clearTimeout(emojiMapPersistTimerRef.current);
    emojiMapPersistTimerRef.current = window.setTimeout(() => {
      emojiMapPersistTimerRef.current = null;
      const snapshot = imChatMemory.exportEmojiMap(scopeAtCall);
      if (snapshot.emojis.length) {
        void persistImEmojiMapToIdb(authAccount, app.key, snapshot);
      }
    }, MEDIA_MAP_PERSIST_MS);
  }, [app.key, authAccount]);

  const runPluginOp = useCallback(
    async (payload: PluginOpPayload, timeoutMs = 20_000): Promise<OpResult> => {
      return sendOp(
        {
          op_id: newOpId(),
          kind: 'plugin_op',
          payload: payload as unknown as Record<string, unknown>,
        },
        qc,
        undefined,
        () => !aliveRef.current,
        timeoutMs,
      );
    },
    [qc],
  );

  const runUserOp = useCallback(
    async (payload: PluginOpPayload, timeoutMs = 20_000): Promise<OpResult> => {
      userOpsRef.current += 1;
      try {
        return await runPluginOp(payload, timeoutMs);
      } finally {
        userOpsRef.current -= 1;
        if (userOpsRef.current <= 0) {
          queueMicrotask(() => pumpPrefetchRef.current());
        }
      }
    },
    [runPluginOp],
  );

  const handleRpcError = useCallback((err: ImRpcErrorInfo): void => {
    if (err.isPermissionOrAuth) {
      setPermError(err);
      return;
    }
    if (err.errorCode === 'rate_limited') {
      const wait: string = err.retryAfterSeconds ? `，请 ${Math.ceil(err.retryAfterSeconds)} 秒后再试` : '';
      setRateLimitNote(`${err.errorText || '请求频率受限'}${wait}`);
    }
  }, []);

  // 插件退出登录时立即清空本地内存与 IndexedDB 缓存
  useEffect(() => {
    if (app.authState === 'signed_out') {
      void clearImChatCache({ pluginId });
    }
  }, [app.authState, pluginId]);

  // 切换插件应用或插件登录账号时重置全部内存态
  useEffect(() => {
    if (activeScopeRef.current === cacheScope) return;
    activeScopeRef.current = cacheScope;
    chatsRevRef.current = '';
    latestMsgIdRef.current = '';
    threadChatRef.current = '';
    prevDirtyRevRef.current = app.dirtyRev;
    dirtySinceRef.current = '';
    forceRefreshUnsupportedRef.current = false;
    mediaVariantUnsupportedRef.current = false;
    mediaRecoveryGuardRef.current.clear();
    mediaSchedulerRef.current.cancelAll();
    mediaInflightRef.current.clear();
    cancelQueuedImPrefetches();
    linkPreviewCacheRef.current.clear();
    linkPreviewInFlightRef.current.clear();
    linkPreviewOffRef.current = false;
    setLinkPreviews(new Map());
    emojiCatalogLoadedScopeRef.current = '';
    emojiCatalogOffRef.current = false;
    setEmojiCatalog([]);
    setEmojiCatalogError('');
    playableMediaCacheRef.current.clear();
    chatInfoCacheRef.current.clear();
    chatInfoOffRef.current = false;
    setChatInfo(null);
    userProfileCacheRef.current.clear();
    userProfileInFlightRef.current.clear();
    userProfileOffRef.current = false;
    entryLatchedRef.current = { chatId: '', latchedServer: false };
    setEntryReadPos(0);
    setEntryAtMePos(0);
    setEntryUnreadCount(0);
    listRefreshCoalescerRef.current.reset();
    if (listRefreshTimerRef.current !== null) {
      window.clearTimeout(listRefreshTimerRef.current);
      listRefreshTimerRef.current = null;
    }
    listRefreshPendingAfterFlightRef.current = false;
    restoredChatNoMarkReadRef.current = '';
    didRestoreLastChatScopeRef.current = '';
    prefetchBudgetRef.current.reset();
    prefetchStateRef.current.hoverQueue = [];
    prefetchStateRef.current.idleQueue = [];
    prefetchStateRef.current.queuedSet.clear();
    if (prefetchStateRef.current.pumpTimer !== null) {
      window.clearTimeout(prefetchStateRef.current.pumpTimer);
      prefetchStateRef.current.pumpTimer = null;
    }
    searchFallbackRef.current = false;
    sendQueuesRef.current.clear();
    resolvedDraftChatsRef.current.clear();
    memberCacheRef.current.clear();
    membersInFlightRef.current.clear();
    markReadInFlightPosRef.current.clear();
    setChats([]);
    setFolders([]);
    setPinned([]);
    setPinnedTotal(0);
    setListSummary(undefined);
    setOpenFolder(null);
    avatarQueueRef.current.priority.clear();
    avatarQueueRef.current.waiting.clear();
    avatarQueueRef.current.inFlightKeys.clear();
    avatarQueueRef.current.missed.clear();
    avatarQueueRef.current.off = false;
    emojiQueueRef.current.waiting.clear();
    emojiQueueRef.current.inFlightKeys.clear();
    emojiQueueRef.current.missed.clear();
    emojiQueueRef.current.off = false;
    mergeForwardCacheRef.current.clear();
    readStatePollRef.current.off = false;
    readStatePollRef.current.lastChatId = '';
    readStatePollRef.current.lastSig = '';
    readStatePollRef.current.lastAtMs = 0;
    if (dirtySyncTimerRef.current !== null) {
      window.clearTimeout(dirtySyncTimerRef.current);
      dirtySyncTimerRef.current = null;
    }
    dirtyPendingChatsRef.current = new Set();
    if (mutedDirtyTimerRef.current !== null) {
      window.clearTimeout(mutedDirtyTimerRef.current);
      mutedDirtyTimerRef.current = null;
    }
    knownChatsRef.current.clear();
    setChatsNextCursor('');
    setChatsHasMore(false);
    setChatsError('');
    setSearchQueryState('');
    setSearchRemoteQuery('');
    setSearchContacts([]);
    setSearchChats([]);
    setSearchRemoteMessages([]);
    setSearchIndexNotice('');
    setSelectedChatId('');
    setExtraSelectedChat(null);
    setDraftDm(null);
    setMessages([]);
    setMessagesNextCursor('');
    setMessagesHasMore(false);
    setMessagesError('');
    setAnchorMode(false);
    anchorModeRef.current = false;
    setAnchorMsgId('');
    setNewSinceAnchor(0);
    pendingAnchorRef.current = null;
    setMembers([]);
    setMembersTotal(undefined);
    setMembersHumanCount(undefined);
    setMembersBotCount(undefined);
    setMembersTruncated(false);
    setMembersTruncatedNotice('');
    setReplyTo(null);
    setReplyInThread(false);
    setSendingCount(0);
    setPermError(null);
    setRateLimitNote('');
    latestThreadPosRef.current = 0;
    drawerLatestPosRef.current = 0;
    topicFeedChatRef.current = '';
    localReadFloorRef.current.clear();
    setTopicThreads([]);
    setTopicSystemNotices([]);
    setTopicsLoading(false);
    setTopicsLoadingOlder(false);
    setTopicsNextCursor('');
    setTopicsHasMore(false);
    setTopicsError('');
    setTopicThreadsUnsupported(false);
    setDrawerThread(null);
    setDrawerMessages([]);
    setDrawerReplyCount(0);
    setDrawerLoading(false);
    setDrawerLoadingOlder(false);
    setDrawerNextCursor('');
    setDrawerHasMore(false);
    setDrawerError('');
    setDrawerSendingCount(0);
    setSessionReadIds(new Set());
    setLocalClearedUnmutedIds(new Set());
    setLocalClearedMentionIds(new Set());
  }, [cacheScope, app.dirtyRev]);

  const syncSidebarBadge = useCallback(
    (opts: {
      exactTotal?: number;
      hasBadge?: boolean;
      badge?: PluginWorkbenchBadge | null;
      deltaUnmuted?: number;
      restoreDelta?: number;
      knownExactTotal?: number;
    }): number => {
      let appliedNumericDelta = 0;
      qc.setQueryData<PluginIndexResponse | null>(PLUGINS_INDEX_KEY, (prev) => {
        if (!prev?.data?.items?.length) return prev;
        let changed = false;
        const items = prev.data.items.map((item) => {
          if (item.id !== pluginId || !Array.isArray(item.workbench)) return item;
          let itemChanged = false;
          const wb = item.workbench.map((wbEntry) => {
            if (wbEntry.entry_id !== entryId) return wbEntry;
            const res = patchWorkbenchEntryBadge(wbEntry, opts);
            appliedNumericDelta = res.appliedNumericDelta;
            if (!res.changed) return wbEntry;
            itemChanged = true;
            changed = true;
            return res.entry;
          });
          return itemChanged ? { ...item, workbench: wb } : item;
        });
        if (!changed) return prev;
        return { ...prev, data: { ...prev.data, items } };
      });
      return appliedNumericDelta;
    },
    [entryId, pluginId, qc],
  );

  const markChatRead = useCallback(
    (chatId: string, chatHint?: ImChatSummary, opts: { fromClick?: boolean } = {}): void => {
      if (!chatId) return;
      const scopeAtCall: string = activeScopeRef.current;
      const storedChat: ImChatSummary | undefined =
        chatsRef.current.find((c) => c.chatId === chatId)
        ?? pinnedRef.current.find((c) => c.chatId === chatId);
      const validHint: ImChatSummary | undefined = chatHint && chatHint.chatId === chatId ? chatHint : undefined;
      const merged = mergeMarkReadSource(storedChat, validHint);
      if (!merged.hasUnread) return;

      const {
        prevUnread,
        prevUnreadAt,
        prevHint,
        prevMention,
        prevDirty,
        prevMuted,
        prevLocalReadPos,
        targetReadPos,
      } = merged;

      // 未读页签下主动点开时软留存该行，防止列表瞬间塌陷跳动
      if (opts.fromClick && filterRef.current === 'unread') {
        setSessionReadIds((prev) => {
          if (prev.has(chatId)) return prev;
          const next = new Set(prev);
          next.add(chatId);
          return next;
        });
      }

      // 仅本地即时乐观消零（列表、置顶/展开汇总、内存与热缓存、侧栏角标四处联动，绝不改原应用已读）
      if (!canLocalMarkRead) {
        // 旧插件仅清除本地脏圆点，不发 im_mark_read
        setChats((prev) => prev.map((c) => (c.chatId === chatId && c.dirty ? { ...c, dirty: false } : c)));
        setPinned((prev) => prev.map((c) => (c.chatId === chatId && c.dirty ? { ...c, dirty: false } : c)));
        return;
      }

      // 同一会话同位置或更高位置已在途时避免重复发 im_mark_read
      const inflightPos: number = markReadInFlightPosRef.current.get(chatId) ?? -1;
      const shouldSendRpc: boolean = !(inflightPos >= 0 && targetReadPos <= inflightPos);

      localReadFloorRef.current.set(chatId, { readPos: targetReadPos, readAtMs: Date.now() });

      setChats((prev) => applyLocalMarkReadToList(prev, chatId, targetReadPos));
      setPinned((prev) => applyLocalMarkReadToList(prev, chatId, targetReadPos));
      setExtraSelectedChat((prev) =>
        prev && prev.chatId === chatId
          ? {
              ...prev,
              unreadCount: 0,
              unreadAtCount: 0,
              unreadHint: 'none',
              mention: 'none',
              dirty: false,
              ...(targetReadPos > 0 ? { localReadPos: targetReadPos } : {}),
            }
          : prev,
      );
      imChatMemory.markReadInLists(scopeAtCall, chatId, targetReadPos);
      const allCached = imChatMemory.list(scopeAtCall, 'all');
      if (allCached) {
        void persistImListToIdb(authAccount, app.key, 'all', allCached);
      }

      const clearedUnmutedChat: boolean = !prevMuted && (prevUnread > 0 || prevHint !== 'none' || prevDirty);
      const clearedMentionChat: boolean = !prevMuted && prevMention !== 'none';
      if (clearedUnmutedChat) {
        setLocalClearedUnmutedIds((prev) => {
          if (prev.has(chatId)) return prev;
          const next = new Set(prev);
          next.add(chatId);
          return next;
        });
      }
      if (clearedMentionChat) {
        setLocalClearedMentionIds((prev) => {
          if (prev.has(chatId)) return prev;
          const next = new Set(prev);
          next.add(chatId);
          return next;
        });
      }

      if (!shouldSendRpc) return;

      const opId: string = newOpId();
      const deltaUnmuted: number = !prevMuted && prevUnread > 0 ? prevUnread : 0;
      const baseDirtyRev: number = appDirtyRevRef.current;
      let appliedNumericDelta = 0;
      if (deltaUnmuted > 0) {
        appliedNumericDelta = syncSidebarBadge({
          deltaUnmuted,
          knownExactTotal: listSummaryRef.current?.totalUnmutedUnread,
        });
        registerBadgeOptimisticDelta(badgeOptimisticFloors, app.key, {
          opId,
          deltaUnmuted,
          appliedNumericDelta,
          baseDirtyRev,
        });
      }

      markReadInFlightPosRef.current.set(chatId, targetReadPos);
      const payload: PluginOpPayload = {
        action: 'im_mark_read',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: chatId,
        read_pos: targetReadPos,
        read_ts: Date.now(),
      };
      void runPluginOp(payload, 10_000).then((res: OpResult) => {
        if (markReadInFlightPosRef.current.get(chatId) === targetReadPos) {
          markReadInFlightPosRef.current.delete(chatId);
        }
        if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) {
          rollbackBadgeOptimisticOp(badgeOptimisticFloors, app.key, opId);
          return;
        }
        const parsed = res.phase === 'done' ? parseImMarkReadResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
        if (parsed && parsed.ok && !parsed.error) {
          if (typeof parsed.localReadPos === 'number' && parsed.localReadPos > targetReadPos) {
            localReadFloorRef.current.set(chatId, { readPos: parsed.localReadPos, readAtMs: Date.now() });
          }
          const { otherPendingDelta } = confirmBadgeOptimisticOp(badgeOptimisticFloors, app.key, opId, {
            exactTotal: parsed.totalUnmutedUnread,
            hasBadge: parsed.hasBadge,
            badge: parsed.badge,
            baseDirtyRev: appDirtyRevRef.current,
          });
          if (parsed.hasBadge) {
            const bText = (parsed.badge?.text ?? '').trim();
            if (parsed.badge && /^\d+$/u.test(bText) && otherPendingDelta > 0) {
              syncSidebarBadge({ exactTotal: Math.max(0, Number(bText) - otherPendingDelta) });
            } else {
              syncSidebarBadge({ hasBadge: true, badge: parsed.badge ?? null });
            }
          } else if (typeof parsed.totalUnmutedUnread === 'number') {
            syncSidebarBadge({ exactTotal: Math.max(0, parsed.totalUnmutedUnread - otherPendingDelta) });
          }
          return;
        }
        if (parsed?.error?.errorCode === 'unsupported') {
          rollbackBadgeOptimisticOp(badgeOptimisticFloors, app.key, opId);
          return;
        }
        // 失败不打断阅读：仅按本会话增量温和回滚，绝不覆盖并发会话与整份插件缓存
        const restoreDelta: number = rollbackBadgeOptimisticOp(badgeOptimisticFloors, app.key, opId);
        localReadFloorRef.current.delete(chatId);
        if (clearedUnmutedChat) {
          setLocalClearedUnmutedIds((prev) => {
            if (!prev.has(chatId)) return prev;
            const next = new Set(prev);
            next.delete(chatId);
            return next;
          });
        }
        if (clearedMentionChat) {
          setLocalClearedMentionIds((prev) => {
            if (!prev.has(chatId)) return prev;
            const next = new Set(prev);
            next.delete(chatId);
            return next;
          });
        }
        const restore = (list: ImChatSummary[]): ImChatSummary[] =>
          list.map((c) =>
            c.chatId === chatId
              ? {
                  ...c,
                  unreadCount: prevUnread,
                  ...(prevUnreadAt !== undefined ? { unreadAtCount: prevUnreadAt } : {}),
                  unreadHint: prevHint,
                  mention: prevMention,
                  dirty: prevDirty,
                  ...(prevLocalReadPos > 0 ? { localReadPos: prevLocalReadPos } : {}),
                }
              : c,
          );
        setChats(restore);
        setPinned(restore);
        if (restoreDelta > 0) {
          syncSidebarBadge({ restoreDelta });
        }
      });
    },
    [app.key, authAccount, canLocalMarkRead, entryId, pluginId, runPluginOp, syncSidebarBadge],
  );

  // 列表现在看的是哪个视图：一种筛选，或者某个文件夹里面；回包回来时视图已经换了就不要
  const listView: string = imListView(filter, openFolder?.folderId ?? '');
  const viewRef = useRef<string>(listView);
  viewRef.current = listView;

  const fetchChatList = useCallback(
    async (opts: { silent?: boolean; cursor?: string; filterOverride?: ImChatFilter; forceRefresh?: boolean } = {}): Promise<void> => {
      if (opts.silent && listInFlightRef.current) return;
      if (opts.silent) listInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      const targetFilter: ImChatFilter = opts.filterOverride ?? filter;
      const folderId: string = openFolder?.folderId ?? '';
      const view: string = imListView(targetFilter, folderId);
      if (!opts.silent) {
        setChatsLoading(true);
        setChatsError('');
      }
      const cachedList = imChatMemory.list(scopeAtCall, view);
      const useForce: boolean = Boolean(opts.forceRefresh && !opts.cursor && !forceRefreshUnsupportedRef.current);
      const makePayload = (withForce: boolean): PluginOpPayload => ({
        action: 'im_chats',
        plugin_id: pluginId,
        entry_id: entryId,
        filter: folderId ? 'all' : targetFilter,
        limit: 40,
        ...(folderId ? { folder: folderId } : {}),
        ...(opts.cursor ? { cursor: opts.cursor } : {}),
        ...(withForce ? { force_refresh: true } : {}),
        ...(opts.silent && !opts.cursor && !withForce && chatsRevRef.current ? { since_rev: chatsRevRef.current } : {}),
      });
      let res: OpResult = opts.silent
        ? await runPluginOp(makePayload(useForce), 15_000)
        : await runUserOp(makePayload(useForce), 15_000);
      let parsed = res.phase === 'done' ? parseImChatsResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
      if (useForce) {
        const msg = (res.message || '').toLowerCase();
        const rejectForce: boolean =
          (res.phase === 'failed' && (msg.includes('force_refresh') || msg.includes('不合法') || msg.includes('多余') || msg.includes('不允许') || msg.includes('unsupported')))
          || parsed?.error?.errorCode === 'invalid_params'
          || parsed?.error?.errorCode === 'unsupported';
        if (rejectForce && aliveRef.current && activeScopeRef.current === scopeAtCall && viewRef.current === view) {
          forceRefreshUnsupportedRef.current = true;
          res = opts.silent
            ? await runPluginOp(makePayload(false), 15_000)
            : await runUserOp(makePayload(false), 15_000);
          parsed = res.phase === 'done' ? parseImChatsResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
        }
      }
      if (opts.silent) {
        listInFlightRef.current = false;
        if (listRefreshPendingAfterFlightRef.current) {
          listRefreshPendingAfterFlightRef.current = false;
          queueMicrotask(() => requestSilentChatListRefreshRef.current());
        }
      }
      queueMicrotask(() => pumpPrefetchRef.current());
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || viewRef.current !== view) return;
      if (!opts.silent) setChatsLoading(false);
      if (res.phase !== 'done' || !parsed) {
        if (!opts.silent) setChatsError(res.message || '暂时拉不到会话列表，稍后再试');
        return;
      }
      if (parsed.error) {
        handleRpcError(parsed.error);
        if (!opts.silent) setChatsError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      if (parsed.rev) chatsRevRef.current = parsed.rev;
      if (parsed.notModified) return;
      setChatsNextCursor(parsed.nextCursor);
      setChatsHasMore(parsed.hasMore);
      const autoReadTargets = new Map<string, ImChatSummary>();
      const queueAutoRead = (row: ImChatSummary): void => {
        const prev = autoReadTargets.get(row.chatId);
        if (!prev || row.unreadCount > prev.unreadCount || (row.lastPos ?? 0) > (prev.lastPos ?? 0)) {
          autoReadTargets.set(row.chatId, row);
        }
      };
      const applyReadFloors = (rows: ImChatSummary[]): ImChatSummary[] => {
        const now = Date.now();
        let out = rows;
        for (const [cid, floor] of localReadFloorRef.current.entries()) {
          const hit = out.find((c) => c.chatId === cid);
          if (!hit) continue;
          const serverCaughtUp = (hit.localReadPos ?? 0) >= floor.readPos && hit.unreadCount === 0 && hit.unreadHint === 'none';
          const newerArrived = (hit.lastPos ?? 0) > floor.readPos && (hit.unreadCount > 0 || hit.unreadHint !== 'none');
          if (serverCaughtUp || newerArrived) {
            if (
              newerArrived
              && selectedChatIdRef.current === cid
              && restoredChatNoMarkReadRef.current !== cid
              && paneActive
              && pageVisible
              && atBottomRef.current
              && !anchorModeRef.current
            ) {
              out = applyLocalMarkReadToList(out, cid, hit.lastPos);
              queueAutoRead(hit);
            } else if (serverCaughtUp || now - floor.readAtMs > 15_000) {
              localReadFloorRef.current.delete(cid);
            }
            continue;
          }
          if (now - floor.readAtMs <= 15_000 || ((hit.lastPos ?? 0) > 0 && (hit.lastPos ?? 0) <= floor.readPos)) {
            out = applyLocalMarkReadToList(out, cid, floor.readPos);
          }
        }
        // 当前打开且停在底部的会话收到新消息时立即自动本地消红点（查看历史锚点或刷新静默恢复未交互时不自动消）
        const activeId = selectedChatIdRef.current;
        if (
          activeId
          && restoredChatNoMarkReadRef.current !== activeId
          && canLocalMarkRead
          && paneActive
          && pageVisible
          && atBottomRef.current
          && !anchorModeRef.current
        ) {
          const activeRow = out.find((c) => c.chatId === activeId);
          if (activeRow && (activeRow.unreadCount > 0 || activeRow.unreadHint !== 'none' || activeRow.dirty)) {
            out = applyLocalMarkReadToList(out, activeId, activeRow.lastPos);
            queueAutoRead(activeRow);
          }
        }
        return out;
      };
      const rawNextChats: ImChatSummary[] = opts.cursor
        ? [
            ...(cachedList?.chats ?? []),
            ...parsed.chats.filter((c: ImChatSummary) => !cachedList?.chats.some((p: ImChatSummary) => p.chatId === c.chatId)),
          ]
        : parsed.chats;
      const nextChats: ImChatSummary[] = applyReadFloors(rawNextChats);
      // 文件夹和置顶跟着首页走；翻页只追加会话，不动它们
      const nextFolders: ImFolder[] = opts.cursor ? [...(cachedList?.folders ?? []), ...parsed.folders] : parsed.folders;
      const rawNextPinned: ImChatSummary[] = opts.cursor || parsed.pinned === null ? (cachedList?.pinned ?? []) : parsed.pinned;
      const nextPinned: ImChatSummary[] = applyReadFloors(rawNextPinned);
      if (seedInlineMediaFromChats(scopeAtCall, { chats: nextChats, pinned: nextPinned, folders: nextFolders })) {
        schedulePersistMediaMap();
      }
      const nextPinnedTotal: number =
        opts.cursor
          ? (cachedList?.pinnedTotal ?? nextPinned.length)
          : (parsed.pinnedTotal ?? (parsed.pinned !== null ? parsed.pinned.length : (cachedList?.pinnedTotal ?? nextPinned.length)));
      const nextSummary: ImChatsSummary | undefined = parsed.summary ?? cachedList?.summary ?? listSummaryRef.current;
      const nextCache = {
        chats: nextChats,
        folders: nextFolders,
        pinned: nextPinned,
        pinnedTotal: nextPinnedTotal,
        ...(nextSummary ? { summary: nextSummary } : {}),
        nextCursor: parsed.nextCursor,
        hasMore: parsed.hasMore,
        rev: parsed.rev,
      };
      imChatMemory.putList(scopeAtCall, view, nextCache);
      if (!opts.cursor && view === 'all') {
        void persistImListToIdb(authAccount, app.key, view, nextCache);
      }
      setChats(nextChats);
      setFolders(nextFolders);
      setPinned(nextPinned);
      setPinnedTotal(nextPinnedTotal);
      if (parsed.summary) {
        setListSummary(parsed.summary);
        const rawById = new Map<string, ImChatSummary>();
        for (const c of rawNextPinned) rawById.set(c.chatId, c);
        for (const c of rawNextChats) rawById.set(c.chatId, c);
        setLocalClearedUnmutedIds((prev) => {
          if (!prev.size) return prev;
          const next = new Set<string>();
          for (const cid of prev) {
            if (markReadInFlightPosRef.current.has(cid)) {
              next.add(cid);
              continue;
            }
            const rawHit = rawById.get(cid);
            if (rawHit && localReadFloorRef.current.has(cid) && (rawHit.unreadCount > 0 || rawHit.unreadHint !== 'none' || rawHit.dirty)) {
              next.add(cid);
            }
          }
          return next.size === prev.size ? prev : next;
        });
        setLocalClearedMentionIds((prev) => {
          if (!prev.size) return prev;
          const next = new Set<string>();
          for (const cid of prev) {
            if (markReadInFlightPosRef.current.has(cid)) {
              next.add(cid);
              continue;
            }
            const rawHit = rawById.get(cid);
            if (rawHit && localReadFloorRef.current.has(cid) && rawHit.mention !== 'none') {
              next.add(cid);
            }
          }
          return next.size === prev.size ? prev : next;
        });
      }
      if (autoReadTargets.size > 0) {
        for (const [cid, row] of autoReadTargets.entries()) {
          void Promise.resolve().then(() => markChatRead(cid, row));
        }
      }
    },
    [app.key, authAccount, canLocalMarkRead, entryId, filter, handleRpcError, markChatRead, openFolder, pageVisible, paneActive, pluginId, runPluginOp, runUserOp],
  );

  // 维护当前已知会话的静音状态索引，供 dirty 长轮询循环判断静音会话 2.5s 合并刷新
  useEffect(() => {
    const map = new Map<string, ImChatSummary>();
    const allCached = imChatMemory.list(cacheScope, 'all');
    for (const c of allCached?.chats ?? []) map.set(c.chatId, c);
    for (const c of allCached?.pinned ?? []) map.set(c.chatId, c);
    for (const c of chats) map.set(c.chatId, c);
    for (const c of pinned) map.set(c.chatId, c);
    knownChatsRef.current = map;
  }, [cacheScope, chats, pinned]);

  const fetchChatListRef = useRef(fetchChatList);
  fetchChatListRef.current = fetchChatList;

  // 首屏先水合 IndexedDB 中的头像/图片/表情映射与会话列表 rev，再按 rev 发增量刷新；读超 150ms 的结果晚到依然补用
  useEffect(() => {
    if (!paneActive) return undefined;
    let cancelled = false;
    const scopeAtCall = cacheScope;
    const withTimeout = <T,>(p: Promise<T | null>): Promise<{ timedOut: boolean; value: T | null }> =>
      Promise.race([
        p.then((value) => ({ timedOut: false, value })).catch(() => ({ timedOut: false, value: null })),
        new Promise<{ timedOut: boolean; value: null }>((resolve) =>
          window.setTimeout(() => resolve({ timedOut: true, value: null }), IDB_HYDRATE_TIMEOUT_MS),
        ),
      ]);
    const mediaRaw = hydrateImMediaMapFromIdb(authAccount, app.key)
      .then((map) => {
        if (cancelled || !map || !aliveRef.current || activeScopeRef.current !== scopeAtCall) return null;
        imChatMemory.hydrateMediaMap(scopeAtCall, map);
        return map;
      })
      .catch(() => null);
    const emojiRaw = hydrateImEmojiMapFromIdb(authAccount, app.key)
      .then((map) => {
        if (cancelled || !map || !aliveRef.current || activeScopeRef.current !== scopeAtCall) return null;
        imChatMemory.hydrateEmojiMap(scopeAtCall, map);
        return map;
      })
      .catch(() => null);
    const maybeRestoreLastChat = (sourceChats: readonly ImChatSummary[], sourcePinned: readonly ImChatSummary[]): void => {
      if (didRestoreLastChatScopeRef.current === scopeAtCall || selectedChatIdRef.current) return;
      const savedId = loadImLastChatId(scopeAtCall);
      didRestoreLastChatScopeRef.current = scopeAtCall;
      if (!savedId) return;
      const hint = sourcePinned.find((c) => c.chatId === savedId) ?? sourceChats.find((c) => c.chatId === savedId);
      restoredChatNoMarkReadRef.current = savedId;
      setSelectedChatId(savedId);
      if (hint) setExtraSelectedChat(hint);
      atBottomRef.current = true;
    };
    const cachedList = imChatMemory.list(scopeAtCall, listView);
    if (cachedList) {
      setChats(cachedList.chats);
      setFolders(cachedList.folders);
      setPinned(cachedList.pinned);
      setPinnedTotal(cachedList.pinnedTotal ?? cachedList.pinned.length);
      if (cachedList.summary) setListSummary(cachedList.summary);
      setChatsNextCursor(cachedList.nextCursor);
      setChatsHasMore(cachedList.hasMore);
      chatsRevRef.current = cachedList.rev;
      maybeRestoreLastChat(cachedList.chats, cachedList.pinned);
      void fetchChatListRef.current({ silent: true });
      return () => {
        cancelled = true;
      };
    }
    chatsRevRef.current = '';
    if (listView === 'all') {
      const applyIdbList = (idbList: ImListCache): boolean => {
        if (cancelled || !aliveRef.current || activeScopeRef.current !== scopeAtCall || viewRef.current !== listView) {
          return false;
        }
        if (imChatMemory.list(scopeAtCall, listView)) return false;
        imChatMemory.putList(scopeAtCall, listView, idbList);
        setChats(idbList.chats);
        setFolders(idbList.folders);
        setPinned(idbList.pinned);
        setPinnedTotal(idbList.pinnedTotal ?? idbList.pinned.length);
        if (idbList.summary) setListSummary(idbList.summary);
        setChatsNextCursor(idbList.nextCursor);
        setChatsHasMore(idbList.hasMore);
        setChatsLoading(false);
        chatsRevRef.current = idbList.rev;
        maybeRestoreLastChat(idbList.chats, idbList.pinned);
        return true;
      };
      const listRaw = hydrateImListFromIdb(authAccount, app.key, listView).catch(() => null);
      // 超过 150ms 晚到且网络列表仍未回包时，依然补用 IDB 列表实现秒出
      void listRaw.then((lateList) => {
        if (lateList) applyIdbList(lateList);
      });
      void Promise.all([withTimeout(mediaRaw), withTimeout(emojiRaw), withTimeout(listRaw)]).then(([, , listRes]) => {
        if (cancelled || !aliveRef.current || activeScopeRef.current !== scopeAtCall || viewRef.current !== listView) return;
        const alreadyLoaded = imChatMemory.list(scopeAtCall, listView);
        if (alreadyLoaded) {
          chatsRevRef.current = alreadyLoaded.rev;
          maybeRestoreLastChat(alreadyLoaded.chats, alreadyLoaded.pinned);
          void fetchChatListRef.current({ silent: true });
          return;
        }
        if (!listRes.timedOut && listRes.value && applyIdbList(listRes.value)) {
          void fetchChatListRef.current({ silent: listRes.value.chats.length > 0 });
          return;
        }
        // IDB 超时或为空：先按上次记录静默恢复会话（200ms 内走线程 IDB），同时立刻启动网络刷新
        maybeRestoreLastChat([], []);
        void fetchChatListRef.current({ silent: false });
      });
      return () => {
        cancelled = true;
      };
    }
    void fetchChatListRef.current({ silent: false });
    return () => {
      cancelled = true;
    };
  }, [paneActive, app.key, authAccount, cacheScope, listView]);

  const enterFolder = useCallback((folder: ImFolder): void => {
    setOpenFolder(folder);
    setChats(imChatMemory.list(activeScopeRef.current, imListView('all', folder.folderId))?.chats ?? []);
    setFolders([]);
    setChatsNextCursor('');
    setChatsHasMore(false);
  }, []);

  const leaveFolder = useCallback((): void => setOpenFolder(null), []);

  // 官方小表情贴图：按 64 个一批、2 并发批量拉取，命中前端内存缓存不重复请求，缺失平滑回落
  const flushEmojis = useCallback((): void => {
    const q = emojiQueueRef.current;
    q.timer = null;
    if (q.off) return;
    const takeBatch = (): string[] => {
      const batch: string[] = [];
      for (const k of Array.from(q.waiting)) {
        if (batch.length >= EMOJI_BATCH) break;
        q.waiting.delete(k);
        if (!q.inFlightKeys.has(k) && !imChatMemory.emoji(activeScopeRef.current, k)) {
          batch.push(k);
        }
      }
      return batch;
    };
    while (q.inflight < EMOJI_CONCURRENCY && !q.off && q.waiting.size > 0) {
      const batch = takeBatch();
      if (!batch.length) break;
      const scopeAtCall: string = activeScopeRef.current;
      q.inflight += 1;
      batch.forEach((k: string) => q.inFlightKeys.add(k));
      void (async () => {
        try {
          const res: OpResult = await runPluginOp(
            { action: 'im_emojis', plugin_id: pluginId, entry_id: entryId, keys: batch },
            30_000,
          );
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return;
          if (res.phase !== 'done') {
            batch.forEach((k: string) => q.missed.add(k));
            return;
          }
          const parsed = parseImEmojisResult(res.data as PluginWorkbenchRpcResult | undefined);
          if (parsed.error) {
            if (parsed.error.errorCode === 'unsupported') q.off = true;
            batch.forEach((k: string) => q.missed.add(k));
            return;
          }
          if (parsed.emojis.size > 0) {
            parsed.emojis.forEach((asset) => imChatMemory.putEmoji(scopeAtCall, asset));
            schedulePersistEmojiMap();
          }
          parsed.missing.forEach((k: string) => q.missed.add(k));
          batch.filter((k: string) => !parsed.emojis.has(k)).forEach((k: string) => q.missed.add(k));
        } finally {
          batch.forEach((k: string) => q.inFlightKeys.delete(k));
          q.inflight = Math.max(0, q.inflight - 1);
          if (q.waiting.size > 0 && !q.off && q.timer === null) {
            q.timer = window.setTimeout(() => flushEmojis(), EMOJI_GATHER_MS);
          }
        }
      })();
    }
  }, [entryId, pluginId, runPluginOp, schedulePersistEmojiMap]);

  // 头像：2 并发按优先级拉取（当前会话发件人与前 12 个会话优先），到账细粒度通知单个头像并持久化进 IndexedDB
  const flushAvatars = useCallback((): void => {
    const q = avatarQueueRef.current;
    q.timer = null;
    if (q.off) return;
    const takeBatch = (): string[] => {
      const batch: string[] = [];
      for (const k of Array.from(q.priority)) {
        if (batch.length >= AVATAR_BATCH) break;
        q.priority.delete(k);
        q.waiting.delete(k);
        if (!q.inFlightKeys.has(k) && !imChatMemory.avatar(activeScopeRef.current, k)) {
          batch.push(k);
        }
      }
      for (const k of Array.from(q.waiting)) {
        if (batch.length >= AVATAR_BATCH) break;
        q.waiting.delete(k);
        if (!q.inFlightKeys.has(k) && !imChatMemory.avatar(activeScopeRef.current, k)) {
          batch.push(k);
        }
      }
      return batch;
    };
    while (q.inflight < AVATAR_CONCURRENCY && !q.off && (q.priority.size > 0 || q.waiting.size > 0)) {
      const batch = takeBatch();
      if (!batch.length) break;
      const scopeAtCall: string = activeScopeRef.current;
      q.inflight += 1;
      batch.forEach((k: string) => q.inFlightKeys.add(k));
      void (async () => {
        try {
          const res: OpResult = await runPluginOp({ action: 'im_avatars', plugin_id: pluginId, entry_id: entryId, keys: batch }, 40_000);
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return;
          if (res.phase !== 'done') {
            batch.forEach((k: string) => q.missed.add(k));
            return;
          }
          const parsed = parseImAvatarsResult(res.data as PluginWorkbenchRpcResult | undefined);
          if (parsed.error) {
            if (parsed.error.errorCode === 'unsupported') q.off = true;
            batch.forEach((k: string) => q.missed.add(k));
            return;
          }
          parsed.avatars.forEach((id: string, key: string) => imChatMemory.putAvatar(scopeAtCall, key, id));
          batch.filter((k: string) => !parsed.avatars.has(k)).forEach((k: string) => q.missed.add(k));
          if (parsed.avatars.size) schedulePersistMediaMap();
        } finally {
          batch.forEach((k: string) => q.inFlightKeys.delete(k));
          q.inflight = Math.max(0, q.inflight - 1);
          if ((q.priority.size > 0 || q.waiting.size > 0) && !q.off && q.timer === null) {
            q.timer = window.setTimeout(() => flushAvatars(), AVATAR_GATHER_MS);
          }
        }
      })();
    }
  }, [entryId, pluginId, runPluginOp, schedulePersistMediaMap]);

  const fetchMessages = useCallback(
    async (chatId: string, mode: 'replace' | 'refresh' | 'prepend' | 'append', cursor = ''): Promise<void> => {
      if (!chatId) return;
      if (mode === 'append' && (msgInFlightRef.current || anchorModeRef.current)) return;
      if (mode === 'replace' || mode === 'refresh') {
        anchorModeRef.current = false;
        setAnchorMode(false);
        setNewSinceAnchor(0);
      }
      msgInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      if (mode === 'replace') {
        setMessagesLoading(true);
        setMessagesError('');
      } else if (mode === 'prepend') {
        setLoadingOlder(true);
      }
      const incrementalRefresh: boolean = mode === 'refresh' && Boolean(latestMsgIdRef.current);
      const payload: PluginOpPayload = {
        action: 'im_messages',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: chatId,
        limit: 30,
        ...(mode === 'prepend' && cursor ? { cursor } : {}),
        ...((mode === 'append' || incrementalRefresh) && latestMsgIdRef.current ? { after_msg_id: latestMsgIdRef.current } : {}),
      };
      const res: OpResult = mode === 'append' ? await runPluginOp(payload, 20_000) : await runUserOp(payload, 20_000);
      msgInFlightRef.current = false;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
      if (mode === 'replace') setMessagesLoading(false);
      if (mode === 'prepend') setLoadingOlder(false);
      if (res.phase !== 'done') {
        if (mode === 'replace') setMessagesError(res.message || '消息流拉取失败，请重试');
        return;
      }
      const parsed = parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        if (mode === 'replace') setMessagesError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      const seededMsg = seedInlineMediaFromMessages(scopeAtCall, chatId, parsed.messages);
      if (seededMsg.mediaSeeded) schedulePersistMediaMap();
      if (seededMsg.emojiSeeded) schedulePersistEmojiMap();
      if (parsed.latestMsgId && mode !== 'prepend' && !anchorModeRef.current) {
        latestMsgIdRef.current = parsed.latestMsgId;
      }
      if (
        (mode === 'replace' || mode === 'refresh')
        && entryLatchedRef.current.chatId === chatId
        && !entryLatchedRef.current.latchedServer
      ) {
        entryLatchedRef.current.latchedServer = true;
        if (parsed.effectiveReadPos !== undefined && parsed.effectiveReadPos > 0) {
          setEntryReadPos(parsed.effectiveReadPos);
        }
        if (parsed.atMePos !== undefined && parsed.atMePos > 0) {
          setEntryAtMePos(parsed.atMePos);
        }
        if (parsed.effectiveUnreadCount !== undefined && parsed.effectiveUnreadCount > 0) {
          setEntryUnreadCount((prev) => Math.max(prev, parsed.effectiveUnreadCount!));
        }
      }
      if (mode !== 'prepend' && parsed.threadActivity !== undefined) {
        setRawThreadActivity(parsed.threadActivity);
      }
      if (parsed.recallWindowSeconds !== undefined) setRecallWindowSeconds(parsed.recallWindowSeconds);
      if (parsed.editWindowSeconds !== undefined) setEditWindowSeconds(parsed.editWindowSeconds);
      if (mode === 'refresh') {
        // 切回缓存会话带 after_msg_id 增量刷新：无新消息保留缓存，增量新消息追加尾部，超页断档才换新页
        const cached = imChatMemory.thread(scopeAtCall, chatId);
        const merged = incrementalRefresh
          ? mergeIncrementalRefresh(cached?.messages ?? [], parsed.messages, 30)
          : mergeIncrementalRefresh(cached?.messages ?? [], parsed.messages, 0);
        if (!merged.keptOlder || !cached) {
          setMessagesNextCursor(parsed.nextCursor);
          setMessagesHasMore(parsed.hasMore);
        }
        setMessages((prev: ImMessage[]) =>
          incrementalRefresh
            ? mergeIncrementalRefresh(prev, parsed.messages, 30).messages
            : mergeIncrementalRefresh(prev, parsed.messages, 0).messages,
        );
        return;
      }
      if (mode !== 'append') {
        setMessagesNextCursor(parsed.nextCursor);
        setMessagesHasMore(parsed.hasMore);
      }
      setMessages((prev: ImMessage[]) => mergeMessages(prev, parsed.messages, mode));
    },
    [entryId, handleRpcError, pluginId, runPluginOp, runUserOp],
  );

  const openThreadByHit = useCallback(
    (chatId: string, threadId: string, anchorMsgId: string, list: readonly ImMessage[]): void => {
      const tid: string = threadId.trim();
      if (!chatId || !tid) return;
      const rootMsg: ImMessage =
        list.find((m: ImMessage) => m.threadId === tid || (anchorMsgId && m.msgId === anchorMsgId))
        ?? {
          msgId: anchorMsgId || tid,
          sender: { id: '', name: '话题', kind: 'user', isSelf: false, avatarKey: '' },
          msgType: 'text',
          text: '',
          mentions: [],
          threadId: tid,
          attachments: [],
          createdAt: '',
          deleted: false,
          openUrl: null,
        };
      openTopicDrawerRef.current(
        {
          chatId,
          threadId: tid,
          rootMsgId: rootMsg.msgId,
          topicTitle: '',
          rootMessage: rootMsg,
          replyCount: rootMsg.replyCount ?? 0,
          isNormalGroupThread: !isTopicModeRef.current,
        },
        rootMsg.threadPreview ?? [],
      );
    },
    [],
  );

  /** 按 around_pos 拉取历史消息上下文窗口（老服务不认 around_pos 时自动回落 cursor: "around:<pos>"，锚点态绝不污染最新流缓存） */
  const fetchAroundMessages = useCallback(
    async (chatId: string, aroundPos: number, targetMsgId: string, threadId?: string): Promise<void> => {
      if (!chatId || aroundPos <= 0) return;
      msgInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      threadChatRef.current = chatId;
      setMessagesLoading(true);
      setMessagesError('');
      const runWith = async (useLegacyCursor: boolean): Promise<OpResult> =>
        runUserOp(
          {
            action: 'im_messages',
            plugin_id: pluginId,
            entry_id: entryId,
            chat_id: chatId,
            limit: 30,
            ...(useLegacyCursor ? { cursor: `around:${aroundPos}` } : { around_pos: aroundPos }),
          },
          20_000,
        );
      let res: OpResult = await runWith(false);
      let parsed = res.phase === 'done' ? parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
      const needLegacyFallback: boolean =
        res.phase === 'failed'
        || parsed?.error?.errorCode === 'invalid_params'
        || parsed?.error?.errorCode === 'unsupported';
      if (needLegacyFallback && aliveRef.current && activeScopeRef.current === scopeAtCall && selectedChatIdRef.current === chatId) {
        res = await runWith(true);
        parsed = res.phase === 'done' ? parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
      }
      msgInFlightRef.current = false;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
      setMessagesLoading(false);
      if (res.phase !== 'done' || !parsed) {
        setMessagesError(res.message || '历史上下文拉取失败，请重试');
        return;
      }
      if (parsed.error) {
        handleRpcError(parsed.error);
        setMessagesError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      const seededAround = seedInlineMediaFromMessages(scopeAtCall, chatId, parsed.messages);
      if (seededAround.mediaSeeded) schedulePersistMediaMap();
      if (seededAround.emojiSeeded) schedulePersistEmojiMap();
      const inHistoryWindow: boolean = parsed.hasNewer;
      anchorModeRef.current = inHistoryWindow;
      setAnchorMode(inHistoryWindow);
      setNewSinceAnchor(0);
      if (!inHistoryWindow && parsed.latestMsgId) {
        latestMsgIdRef.current = parsed.latestMsgId;
      }
      atBottomRef.current = !inHistoryWindow;
      setMessagesNextCursor(parsed.nextCursor);
      setMessagesHasMore(parsed.hasMore);
      if (parsed.recallWindowSeconds !== undefined) setRecallWindowSeconds(parsed.recallWindowSeconds);
      if (parsed.editWindowSeconds !== undefined) setEditWindowSeconds(parsed.editWindowSeconds);
      setMessages(parsed.messages);
      if (inHistoryWindow) {
        setRawThreadActivity([]);
      } else if (parsed.threadActivity !== undefined) {
        setRawThreadActivity(parsed.threadActivity);
      }
      const resolvedAnchor: string = parsed.anchorMsgId || targetMsgId;
      setAnchorMsgId(resolvedAnchor);
      setAnchorSeq((n: number) => n + 1);
      if (threadId) {
        openThreadByHit(chatId, threadId, resolvedAnchor, parsed.messages);
      }
    },
    [entryId, handleRpcError, openThreadByHit, pluginId, runUserOp],
  );

  const selectedChat: ImChatSummary | null = useMemo(() => {
    if (!selectedChatId) return null;
    return chats.find((c: ImChatSummary) => c.chatId === selectedChatId)
      ?? pinned.find((c: ImChatSummary) => c.chatId === selectedChatId)
      ?? (extraSelectedChat?.chatId === selectedChatId ? extraSelectedChat : null);
  }, [chats, extraSelectedChat, pinned, selectedChatId]);

  const isTopicMode: boolean = Boolean(
    selectedChat && selectedChat.chatType === 'topic' && canTopicThreads && !topicThreadsUnsupported,
  );
  const isTopicModeRef = useRef<boolean>(isTopicMode);
  isTopicModeRef.current = isTopicMode;

  const threadActivity: ImThreadActivity[] = useMemo(
    () => (isTopicMode || anchorMode ? [] : filterVisibleThreadActivity(rawThreadActivity, messages, dismissedActivityKeys)),
    [anchorMode, dismissedActivityKeys, isTopicMode, messages, rawThreadActivity],
  );

  const fetchTopicThreads = useCallback(
    async (chatId: string, mode: 'replace' | 'refresh' | 'prepend' | 'append', cursor = ''): Promise<void> => {
      if (!chatId) return;
      if (mode === 'append' && topicInFlightRef.current) return;
      topicInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      if (mode === 'replace') {
        setTopicsLoading(true);
        setTopicsError('');
      } else if (mode === 'prepend') {
        setTopicsLoadingOlder(true);
      }
      const incrementalRefresh: boolean = mode === 'refresh' && latestThreadPosRef.current > 0;
      const payload: PluginOpPayload = {
        action: 'im_threads',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: chatId,
        limit: 20,
        ...(mode === 'prepend' && cursor ? { cursor } : {}),
        ...((mode === 'append' || incrementalRefresh) && latestThreadPosRef.current > 0
          ? { after_thread_pos: latestThreadPosRef.current }
          : {}),
      };
      const res: OpResult = mode === 'append' ? await runPluginOp(payload, 20_000) : await runUserOp(payload, 20_000);
      topicInFlightRef.current = false;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
      if (mode === 'replace') setTopicsLoading(false);
      if (mode === 'prepend') setTopicsLoadingOlder(false);
      if (res.phase === 'failed') {
        const msg = (res.message || '').toLowerCase();
        if (msg.includes('不合法') || msg.includes('unsupported') || msg.includes('not found') || msg.includes('im_threads')) {
          setTopicThreadsUnsupported(true);
          return;
        }
        if (mode === 'replace') setTopicsError(res.message || '话题列表拉取失败，请重试');
        return;
      }
      if (res.phase !== 'done') {
        if (mode === 'replace') setTopicsError(res.message || '话题列表拉取失败，请重试');
        return;
      }
      const parsed = parseImThreadsResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          setTopicThreadsUnsupported(true);
          return;
        }
        handleRpcError(parsed.error);
        if (mode === 'replace') setTopicsError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      const seededTopics = seedInlineMediaFromMessages(
        scopeAtCall,
        chatId,
        parsed.threads.map((t) => t.rootMessage),
      );
      if (seededTopics.mediaSeeded) schedulePersistMediaMap();
      if (seededTopics.emojiSeeded) schedulePersistEmojiMap();
      if (parsed.latestThreadPos > latestThreadPosRef.current) {
        latestThreadPosRef.current = parsed.latestThreadPos;
      }
      if (mode !== 'append' && !incrementalRefresh) {
        setTopicsNextCursor(parsed.nextCursor);
        setTopicsHasMore(parsed.hasMore);
      }
      if (mode === 'replace' || (!incrementalRefresh && mode === 'refresh') || parsed.systemNotices.length > 0) {
        setTopicSystemNotices(parsed.systemNotices);
      }
      setTopicThreads((prev: ImThreadSummary[]) => mergeTopicThreads(prev, parsed.threads, mode));
    },
    [entryId, handleRpcError, pluginId, runPluginOp, runUserOp],
  );

  const fetchDrawerMessages = useCallback(
    async (
      target: ImOpenThreadTarget,
      mode: 'replace' | 'prepend' | 'append',
      cursor = '',
    ): Promise<void> => {
      if (!target.chatId || !target.threadId) return;
      if (mode === 'append' && drawerInFlightRef.current) return;
      drawerInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      if (mode === 'replace') {
        setDrawerLoading(true);
        setDrawerError('');
      } else if (mode === 'prepend') {
        setDrawerLoadingOlder(true);
      }
      const payload: PluginOpPayload = {
        action: 'im_thread_messages',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: target.chatId,
        thread_id: target.threadId,
        ...(target.rootMsgId ? { root_msg_id: target.rootMsgId } : {}),
        limit: 30,
        ...(mode === 'prepend' && cursor ? { cursor } : {}),
        ...(mode === 'append' && drawerLatestPosRef.current > 0 ? { after_thread_pos: drawerLatestPosRef.current } : {}),
      };
      const res: OpResult = mode === 'append' ? await runPluginOp(payload, 20_000) : await runUserOp(payload, 20_000);
      drawerInFlightRef.current = false;
      if (
        !aliveRef.current
        || activeScopeRef.current !== scopeAtCall
        || drawerThreadRef.current?.threadId !== target.threadId
      ) {
        return;
      }
      if (mode === 'replace') setDrawerLoading(false);
      if (mode === 'prepend') setDrawerLoadingOlder(false);
      if (res.phase !== 'done') {
        if (mode === 'replace') setDrawerError(res.message || '话题回复拉取失败，请重试');
        return;
      }
      const parsed = parseImThreadMessagesResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        if (mode === 'replace') setDrawerError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      const seededDrawer = seedInlineMediaFromMessages(
        scopeAtCall,
        target.chatId,
        parsed.rootMessage ? [parsed.rootMessage, ...parsed.messages] : parsed.messages,
      );
      if (seededDrawer.mediaSeeded) schedulePersistMediaMap();
      if (seededDrawer.emojiSeeded) schedulePersistEmojiMap();
      if (parsed.latestThreadPos > drawerLatestPosRef.current) {
        drawerLatestPosRef.current = parsed.latestThreadPos;
      }
      if (parsed.recallWindowSeconds !== undefined) setRecallWindowSeconds(parsed.recallWindowSeconds);
      if (parsed.editWindowSeconds !== undefined) setEditWindowSeconds(parsed.editWindowSeconds);
      if (parsed.rootMessage) {
        setDrawerThread((cur) => (cur && cur.threadId === target.threadId ? { ...cur, rootMessage: parsed.rootMessage! } : cur));
      }
      if (mode !== 'append') {
        setDrawerNextCursor(parsed.nextCursor);
        setDrawerHasMore(parsed.hasMore);
      }
      setDrawerReplyCount((prev) => Math.max(prev, parsed.replyCount, parsed.messages.length));
      setDrawerMessages((prev: ImMessage[]) => {
        const next = mergeMessages(prev, parsed.messages, mode);
        imChatMemory.putThreadDetail(scopeAtCall, target.threadId, {
          threadId: target.threadId,
          rootMessage: parsed.rootMessage ?? target.rootMessage,
          messages: next,
          replyCount: Math.max(parsed.replyCount, next.length),
          nextCursor: mode !== 'append' ? parsed.nextCursor : drawerNextCursorRef.current,
          hasMore: mode !== 'append' ? parsed.hasMore : drawerHasMoreRef.current,
          latestThreadPos: Math.max(drawerLatestPosRef.current, parsed.latestThreadPos),
        });
        return next;
      });
    },
    [entryId, handleRpcError, pluginId, runPluginOp, runUserOp],
  );

  // 选中会话变化时：取消旧会话未发出 im_media 与空闲原图预取，再按话题群/普通流走内存+IndexedDB 零闪屏水合
  useEffect(() => {
    mediaSchedulerRef.current.cancelOtherChats(selectedChatId, activeScopeRef.current);
    cancelQueuedImPrefetches();
    setRawThreadActivity([]);
    setDismissedActivityKeys(new Set());
    setDrawerThread(null);
    setDrawerMessages([]);
    setDrawerReplyCount(0);
    setDrawerError('');
    setDrawerHasMore(false);
    setDrawerNextCursor('');
    drawerLatestPosRef.current = 0;

    if (!selectedChatId) {
      threadChatRef.current = '';
      topicFeedChatRef.current = '';
      latestMsgIdRef.current = '';
      latestThreadPosRef.current = 0;
      anchorModeRef.current = false;
      setAnchorMode(false);
      setAnchorMsgId('');
      setNewSinceAnchor(0);
      pendingAnchorRef.current = null;
      setMessages([]);
      setMessagesNextCursor('');
      setMessagesHasMore(false);
      setMessagesError('');
      setMembers([]);
      setMembersTotal(undefined);
      setMembersHumanCount(undefined);
      setMembersBotCount(undefined);
      setMembersTruncated(false);
      setMembersTruncatedNotice('');
      setTopicThreads([]);
      setTopicSystemNotices([]);
      setTopicsNextCursor('');
      setTopicsHasMore(false);
      setTopicsError('');
      return;
    }
    setReplyTo(null);
    setReplyInThread(false);
    // 切换会话同步还原或清空群成员缓存，避免跨群串人数与串选人框
    const cachedMem: CachedMembers | undefined = memberCacheRef.current.get(selectedChatId);
    if (cachedMem && isMemberCacheFresh(cachedMem.fetchedAt)) {
      setMembers(cachedMem.members);
      setMembersTotal(cachedMem.total);
      setMembersHumanCount(cachedMem.humanCount);
      setMembersBotCount(cachedMem.botCount);
      setMembersTruncated(cachedMem.truncated);
      setMembersTruncatedNotice(cachedMem.truncatedNotice);
    } else {
      setMembers([]);
      setMembersTotal(undefined);
      setMembersHumanCount(undefined);
      setMembersBotCount(undefined);
      setMembersTruncated(false);
      setMembersTruncatedNotice('');
    }
    const scopeAtCall = activeScopeRef.current;

    if (isTopicMode) {
      pendingAnchorRef.current = null;
      anchorModeRef.current = false;
      setAnchorMode(false);
      setAnchorMsgId('');
      setNewSinceAnchor(0);
      threadChatRef.current = '';
      topicFeedChatRef.current = selectedChatId;
      setTopicsError('');
      const cachedTopics = imChatMemory.topicFeed(scopeAtCall, selectedChatId);
      if (cachedTopics) {
        latestThreadPosRef.current = cachedTopics.latestThreadPos;
        setTopicThreads(cachedTopics.threads);
        setTopicSystemNotices(cachedTopics.systemNotices);
        setTopicsNextCursor(cachedTopics.nextCursor);
        setTopicsHasMore(cachedTopics.hasMore);
        setTopicsLoading(false);
        void fetchTopicThreads(selectedChatId, 'refresh');
        return;
      }
      latestThreadPosRef.current = 0;
      setTopicThreads([]);
      setTopicSystemNotices([]);
      setTopicsNextCursor('');
      setTopicsHasMore(false);
      const targetChat = selectedChatId;
      void hydrateImTopicsFromIdb(authAccount, app.key, targetChat).then((idbTopics) => {
        if (!idbTopics || !aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== targetChat) return;
        if (imChatMemory.topicFeed(scopeAtCall, targetChat)) return;
        imChatMemory.putTopicFeed(scopeAtCall, targetChat, idbTopics);
        latestThreadPosRef.current = idbTopics.latestThreadPos;
        setTopicThreads((prev) => (prev.length ? prev : idbTopics.threads));
        setTopicSystemNotices((prev) => (prev.length ? prev : idbTopics.systemNotices));
        setTopicsNextCursor((prev) => prev || idbTopics.nextCursor);
        setTopicsHasMore((prev) => prev || idbTopics.hasMore);
        setTopicsLoading(false);
      });
      void fetchTopicThreads(selectedChatId, 'replace');
      return;
    }

    topicFeedChatRef.current = '';
    threadChatRef.current = selectedChatId;
    setMessagesError('');

    // 搜索定位带 around_pos 跳转时直接拉取该条消息上下文，跳过最新页替换
    const pendingAnchor = pendingAnchorRef.current;
    if (pendingAnchor && pendingAnchor.chatId === selectedChatId && pendingAnchor.pos && pendingAnchor.pos > 0) {
      pendingAnchorRef.current = null;
      setMessages([]);
      setMessagesNextCursor('');
      setMessagesHasMore(false);
      void fetchAroundMessages(selectedChatId, pendingAnchor.pos, pendingAnchor.msgId, pendingAnchor.threadId);
      return;
    }

    anchorModeRef.current = false;
    setAnchorMode(false);
    setNewSinceAnchor(0);
    const cached = imChatMemory.thread(scopeAtCall, selectedChatId);
    if (cached) {
      latestMsgIdRef.current = cached.latestMsgId;
      setMessages(cached.messages);
      setMessagesNextCursor(cached.nextCursor);
      setMessagesHasMore(cached.hasMore);
      void fetchMessages(selectedChatId, 'refresh');
      return;
    }
    latestMsgIdRef.current = '';
    setMessages([]);
    setMessagesNextCursor('');
    setMessagesHasMore(false);
    const targetChat = selectedChatId;
    void hydrateImThreadFromIdb(authAccount, app.key, targetChat).then((idbThread) => {
      if (!idbThread || !aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== targetChat) return;
      if (anchorModeRef.current || imChatMemory.thread(scopeAtCall, targetChat)) return;
      imChatMemory.putThread(scopeAtCall, targetChat, idbThread);
      latestMsgIdRef.current = idbThread.latestMsgId;
      setMessages((prev) => (prev.length ? prev : idbThread.messages));
      setMessagesNextCursor((prev) => prev || idbThread.nextCursor);
      setMessagesHasMore((prev) => prev || idbThread.hasMore);
      setMessagesLoading(false);
    });
    void fetchMessages(selectedChatId, 'replace');
  }, [app.key, authAccount, selectedChatId, isTopicMode, fetchAroundMessages, fetchMessages, fetchTopicThreads]);

  // 当前话题群列表写回内存缓存与轻量 IndexedDB 热缓存
  useEffect(() => {
    const chatId: string = selectedChatIdRef.current;
    if (!chatId || topicFeedChatRef.current !== chatId) return;
    const scopeAtCall = activeScopeRef.current;
    if (!topicThreads.length && !topicSystemNotices.length && !imChatMemory.topicFeed(scopeAtCall, chatId)) return;
    const entry = {
      threads: topicThreads,
      systemNotices: topicSystemNotices,
      nextCursor: topicsNextCursor,
      hasMore: topicsHasMore,
      latestThreadPos: latestThreadPosRef.current,
    };
    imChatMemory.putTopicFeed(scopeAtCall, chatId, entry);
    if (topicThreads.some((t) => !t.localStatus)) {
      if (topicIdbPersistTimerRef.current !== null) window.clearTimeout(topicIdbPersistTimerRef.current);
      topicIdbPersistTimerRef.current = window.setTimeout(() => {
        topicIdbPersistTimerRef.current = null;
        void persistImTopicsToIdb(authAccount, app.key, chatId, entry);
      }, 300);
    }
  }, [app.key, authAccount, topicSystemNotices, topicThreads, topicsHasMore, topicsNextCursor]);

  // 当前会话的消息写回内存缓存与轻量 IndexedDB 热缓存（仅在 messages 属于选中会话且不处于历史锚点视图时写）
  useEffect(() => {
    const chatId: string = selectedChatIdRef.current;
    if (!chatId || threadChatRef.current !== chatId || anchorModeRef.current) return;
    const scopeAtCall = activeScopeRef.current;
    if (!messages.length && !imChatMemory.thread(scopeAtCall, chatId)) return;
    const entry = {
      messages,
      nextCursor: messagesNextCursor,
      hasMore: messagesHasMore,
      latestMsgId: latestMsgIdRef.current,
    };
    imChatMemory.putThread(scopeAtCall, chatId, entry);
    if (messages.some((m) => !m.localStatus)) {
      if (idbPersistTimerRef.current !== null) window.clearTimeout(idbPersistTimerRef.current);
      idbPersistTimerRef.current = window.setTimeout(() => {
        idbPersistTimerRef.current = null;
        void persistImThreadToIdb(authAccount, app.key, chatId, entry);
      }, 300);
    }
  }, [app.key, authAccount, messages, messagesHasMore, messagesNextCursor]);

  const requestEmojis = useCallback(
    (keys: readonly string[]): void => {
      if (!canEmojiAssets || !paneActive || !keys.length) return;
      const q = emojiQueueRef.current;
      if (q.off) return;
      const scopeAtCall = activeScopeRef.current;
      let added = false;
      for (const raw of keys) {
        const key: string = raw.trim();
        if (!key || key.length > 128 || q.missed.has(key) || q.inFlightKeys.has(key) || imChatMemory.emoji(scopeAtCall, key)) {
          continue;
        }
        q.waiting.add(key);
        added = true;
      }
      if (added && q.waiting.size > 0 && q.timer === null && q.inflight < EMOJI_CONCURRENCY) {
        q.timer = window.setTimeout(() => flushEmojis(), EMOJI_GATHER_MS);
      }
    },
    [canEmojiAssets, flushEmojis, paneActive],
  );

  // 自动收集当前可见消息正文 emotion 片段与表情回应 key，按批调用 im_emojis 消灭豆腐块
  useEffect(() => {
    if (!canEmojiAssets || !paneActive) return;
    const pool: ImMessage[] = [
      ...messages,
      ...drawerMessages,
      ...(drawerThread ? [drawerThread.rootMessage] : []),
      ...topicThreads.map((t: ImThreadSummary) => t.rootMessage),
    ];
    if (!pool.length) return;
    const keys: string[] = collectMessageEmojiKeys(pool);
    if (keys.length) requestEmojis(keys);
  }, [canEmojiAssets, drawerMessages, drawerThread, messages, paneActive, requestEmojis, topicThreads]);

  // 自动节流批量拉取当前会话近期本人消息的已读状态（1–50 条，只读绝不触发已读写入）
  useEffect(() => {
    const st = readStatePollRef.current;
    if (!canMessageReadState || !paneActive || !pageVisible || !selectedChatId || isTopicMode || st.off) {
      return undefined;
    }
    const ids: string[] = selectReadStatePollIds(messages, IM_READ_STATE_MSGS_MAX);
    if (!ids.length) return undefined;
    const sig: string = ids.join(',');
    const now: number = Date.now();
    if (st.lastChatId === selectedChatId && st.lastSig === sig && now - st.lastAtMs < READ_STATE_POLL_MIN_GAP_MS) {
      return undefined;
    }
    if (st.timer !== null) window.clearTimeout(st.timer);
    const chatIdAtCall: string = selectedChatId;
    const scopeAtCall: string = activeScopeRef.current;
    st.timer = window.setTimeout(() => {
      st.timer = null;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatIdAtCall) return;
      if (st.inFlight || st.off) return;
      st.inFlight = true;
      st.lastChatId = chatIdAtCall;
      st.lastSig = sig;
      st.lastAtMs = Date.now();
      void runPluginOp(
        {
          action: 'im_read_state',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatIdAtCall,
          msg_ids: ids,
        },
        15_000,
      ).then((res: OpResult) => {
        st.inFlight = false;
        if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatIdAtCall) return;
        if (res.phase !== 'done') return;
        const parsed = parseImReadStateResult(res.data as PluginWorkbenchRpcResult | undefined);
        if (parsed.error) {
          if (parsed.error.errorCode === 'unsupported') st.off = true;
          return;
        }
        if (parsed.states.length) {
          setMessages((prev: ImMessage[]) => applyReadStatesToMessages(prev, parsed.states));
        }
      });
    }, READ_STATE_POLL_DEBOUNCE_MS);
    return () => {
      if (st.timer !== null) {
        window.clearTimeout(st.timer);
        st.timer = null;
      }
    };
  }, [canMessageReadState, entryId, isTopicMode, messages, pageVisible, paneActive, pluginId, runPluginOp, selectedChatId]);

  const requestAvatars = useCallback(
    (keys: readonly string[], opts: { priority?: boolean } = {}): void => {
      if (!canAvatars || !paneActive || !keys.length) return;
      const q = avatarQueueRef.current;
      if (q.off) return;
      const scopeAtCall = activeScopeRef.current;
      let added = false;
      for (const key of keys) {
        if (!key || q.missed.has(key) || q.inFlightKeys.has(key) || imChatMemory.avatar(scopeAtCall, key)) continue;
        if (opts.priority !== false) {
          q.waiting.delete(key);
          q.priority.add(key);
        } else if (!q.priority.has(key)) {
          q.waiting.add(key);
        }
        added = true;
      }
      if (added && (q.priority.size > 0 || q.waiting.size > 0) && q.timer === null && q.inflight < AVATAR_CONCURRENCY) {
        q.timer = window.setTimeout(() => flushAvatars(), AVATAR_GATHER_MS);
      }
    },
    [canAvatars, flushAvatars, paneActive],
  );

  useEffect(() => {
    if (!canAvatars || !paneActive) return;
    const q = avatarQueueRef.current;
    if (q.off) return;
    const activeChatObj = chats.find((c) => c.chatId === selectedChatId) ?? pinned.find((c) => c.chatId === selectedChatId) ?? extraSelectedChat;
    // 群成员头像不再后台全量入队，仅在打开 @ 选人列表时按视口可见项通过 requestAvatars 按需拉取
    const priorityKeys: string[] = [
      ...(activeChatObj?.avatarKey ? [activeChatObj.avatarKey] : []),
      ...messages.map((m: ImMessage) => m.sender.avatarKey),
      ...messages.flatMap((m: ImMessage) => m.threadPreviewAvatars ?? []),
      ...topicThreads.flatMap((t: ImThreadSummary) => [
        t.rootMessage.sender.avatarKey,
        ...t.previewReplies.map((r: ImThreadPreviewReply) => r.sender.avatarKey),
      ]),
      ...(drawerThread ? [drawerThread.rootMessage.sender.avatarKey] : []),
      ...drawerMessages.map((m: ImMessage) => m.sender.avatarKey),
      ...pinned.map((c: ImChatSummary) => c.avatarKey),
      ...chats.slice(0, 12).map((c: ImChatSummary) => c.avatarKey),
      ...searchContacts.map((c: ImContact) => c.avatarKey),
      ...searchChats.map((c: ImChatSummary) => c.avatarKey),
      ...searchRemoteMessages.map((m: ImSearchMessageHit) => m.chatAvatarKey),
    ];
    const normalKeys: string[] = [
      ...chats.slice(12).map((c: ImChatSummary) => c.avatarKey),
      ...folders.map((f: ImFolder) => f.avatarKey),
    ];
    for (const key of priorityKeys) {
      if (!key || q.missed.has(key) || q.inFlightKeys.has(key) || imChatMemory.avatar(cacheScope, key)) continue;
      q.waiting.delete(key);
      q.priority.add(key);
    }
    for (const key of normalKeys) {
      if (!key || q.missed.has(key) || q.inFlightKeys.has(key) || q.priority.has(key) || imChatMemory.avatar(cacheScope, key)) continue;
      q.waiting.add(key);
    }
    if ((q.priority.size > 0 || q.waiting.size > 0) && q.timer === null && q.inflight < AVATAR_CONCURRENCY) {
      q.timer = window.setTimeout(() => flushAvatars(), AVATAR_GATHER_MS);
    }
  }, [cacheScope, canAvatars, chats, drawerMessages, drawerThread, extraSelectedChat, flushAvatars, folders, messages, paneActive, pinned, searchChats, searchContacts, searchRemoteMessages, selectedChatId, topicThreads]);

  useEffect(() => {
    const syncSelf = (list: readonly ImMessage[]): void => {
      for (let i = list.length - 1; i >= 0; i -= 1) {
        const s = list[i]?.sender;
        if (!s?.isSelf) continue;
        if (s.avatarKey || (s.name && s.name !== '我') || (s.id && s.id !== 'self')) {
          imChatMemory.putSelfProfile(cacheScope, { id: s.id, name: s.name, avatarKey: s.avatarKey });
          break;
        }
      }
    };
    syncSelf(messages);
    syncSelf(drawerMessages);
    for (let i = topicThreads.length - 1; i >= 0; i -= 1) {
      const root = topicThreads[i]?.rootMessage;
      if (root?.sender.isSelf && (root.sender.avatarKey || (root.sender.name && root.sender.name !== '我'))) {
        imChatMemory.putSelfProfile(cacheScope, {
          id: root.sender.id,
          name: root.sender.name,
          avatarKey: root.sender.avatarKey,
        });
        break;
      }
    }
  }, [cacheScope, drawerMessages, messages, topicThreads]);

  useEffect(() => () => {
    const q = avatarQueueRef.current;
    if (q.timer !== null) window.clearTimeout(q.timer);
    q.timer = null;
    const eq = emojiQueueRef.current;
    if (eq.timer !== null) window.clearTimeout(eq.timer);
    eq.timer = null;
    const rs = readStatePollRef.current;
    if (rs.timer !== null) window.clearTimeout(rs.timer);
    rs.timer = null;
    if (idbPersistTimerRef.current !== null) window.clearTimeout(idbPersistTimerRef.current);
    idbPersistTimerRef.current = null;
    if (topicIdbPersistTimerRef.current !== null) window.clearTimeout(topicIdbPersistTimerRef.current);
    topicIdbPersistTimerRef.current = null;
    if (mediaMapPersistTimerRef.current !== null) window.clearTimeout(mediaMapPersistTimerRef.current);
    mediaMapPersistTimerRef.current = null;
    if (emojiMapPersistTimerRef.current !== null) window.clearTimeout(emojiMapPersistTimerRef.current);
    emojiMapPersistTimerRef.current = null;
    if (dirtySyncTimerRef.current !== null) window.clearTimeout(dirtySyncTimerRef.current);
    dirtySyncTimerRef.current = null;
    if (mutedDirtyTimerRef.current !== null) window.clearTimeout(mutedDirtyTimerRef.current);
    mutedDirtyTimerRef.current = null;
    if (listRefreshTimerRef.current !== null) window.clearTimeout(listRefreshTimerRef.current);
    listRefreshTimerRef.current = null;
    const pf = prefetchStateRef.current;
    if (pf.pumpTimer !== null) window.clearTimeout(pf.pumpTimer);
    pf.pumpTimer = null;
    if (pf.idleHandle !== null) {
      if (pf.idleIsRic && typeof cancelIdleCallback === 'function') cancelIdleCallback(pf.idleHandle);
      else window.clearTimeout(pf.idleHandle);
      pf.idleHandle = null;
    }
    mediaSchedulerRef.current.cancelAll();
    cancelQueuedImPrefetches();
  }, []);

  const clearEntryMarkers = useCallback((): void => {
    setEntryReadPos(0);
    setEntryAtMePos(0);
    setEntryUnreadCount(0);
  }, []);

  const selectChat = useCallback(
    (chatId: string, chatHint?: ImChatSummary, opts?: { silentRestore?: boolean }): void => {
      pendingAnchorRef.current = null;
      anchorModeRef.current = false;
      setAnchorMode(false);
      setAnchorMsgId('');
      setNewSinceAnchor(0);
      setDraftDm(null);
      setRecallWindowSeconds(undefined);
      setEditWindowSeconds(undefined);
      // 进入会话前先锁存本地未读水位与未读条数（绝不上报远端已读，本地消红点后保留本轮阅读分割线）
      const matchedHint =
        chatHint
        ?? chatsRef.current.find((c) => c.chatId === chatId)
        ?? pinnedRef.current.find((c) => c.chatId === chatId);
      entryLatchedRef.current = { chatId, latchedServer: false };
      setEntryReadPos(matchedHint?.localReadPos ?? 0);
      setEntryAtMePos(0);
      setEntryUnreadCount(matchedHint?.unreadCount ?? 0);
      setSelectedChatId(chatId);
      if (chatHint) setExtraSelectedChat(chatHint);
      atBottomRef.current = true;
      if (opts?.silentRestore) {
        restoredChatNoMarkReadRef.current = chatId;
        return;
      }
      restoredChatNoMarkReadRef.current = '';
      if (chatId) saveImLastChatId(activeScopeRef.current, chatId);
      markChatRead(chatId, chatHint, { fromClick: true });
    },
    [markChatRead],
  );

  const acknowledgeActiveChatRead = useCallback((): void => {
    const cid = selectedChatIdRef.current;
    if (!cid || restoredChatNoMarkReadRef.current !== cid) return;
    restoredChatNoMarkReadRef.current = '';
    const hint = chatsRef.current.find((c) => c.chatId === cid) ?? pinnedRef.current.find((c) => c.chatId === cid);
    markChatRead(cid, hint, { fromClick: true });
  }, [markChatRead]);

  const openMessageContext = useCallback(
    async (
      chatId: string,
      opts: { pos?: number; msgId: string; threadId?: string; chatHint?: ImChatSummary },
    ): Promise<void> => {
      if (!chatId) return;
      const pos: number = typeof opts.pos === 'number' && opts.pos > 0 ? Math.floor(opts.pos) : 0;
      const msgId: string = opts.msgId || '';
      const threadId: string = opts.threadId?.trim() || '';
      if (selectedChatIdRef.current === chatId) {
        if (msgId && messagesRef.current.some((m: ImMessage) => m.msgId === msgId)) {
          setAnchorMsgId(msgId);
          setAnchorSeq((n: number) => n + 1);
          if (threadId) openThreadByHit(chatId, threadId, msgId, messagesRef.current);
          return;
        }
        if (pos > 0 && !isTopicModeRef.current) {
          await fetchAroundMessages(chatId, pos, msgId, threadId || undefined);
          return;
        }
        if (msgId) {
          setAnchorMsgId(msgId);
          setAnchorSeq((n: number) => n + 1);
        }
        if (threadId) openThreadByHit(chatId, threadId, msgId, messagesRef.current);
        return;
      }
      if (pos > 0) {
        pendingAnchorRef.current = { chatId, pos, msgId, ...(threadId ? { threadId } : {}) };
        setDraftDm(null);
        if (opts.chatHint) setExtraSelectedChat(opts.chatHint);
        atBottomRef.current = false;
        setSelectedChatId(chatId);
        return;
      }
      selectChat(chatId, opts.chatHint);
      if (msgId) {
        setAnchorMsgId(msgId);
        setAnchorSeq((n: number) => n + 1);
      }
      if (threadId) openThreadByHit(chatId, threadId, msgId, []);
    },
    [fetchAroundMessages, openThreadByHit, selectChat],
  );

  const jumpToLatest = useCallback(async (): Promise<void> => {
    const chatId: string = selectedChatIdRef.current;
    if (!chatId) return;
    pendingAnchorRef.current = null;
    anchorModeRef.current = false;
    setAnchorMode(false);
    setNewSinceAnchor(0);
    setAnchorMsgId('');
    clearEntryMarkers();
    atBottomRef.current = true;
    if (isTopicModeRef.current) {
      await fetchTopicThreads(chatId, 'refresh');
      return;
    }
    const cached = imChatMemory.thread(activeScopeRef.current, chatId);
    if (cached) {
      latestMsgIdRef.current = cached.latestMsgId;
      setMessages(cached.messages);
      setMessagesNextCursor(cached.nextCursor);
      setMessagesHasMore(cached.hasMore);
      await fetchMessages(chatId, 'refresh');
    } else {
      await fetchMessages(chatId, 'replace');
    }
    markChatRead(chatId);
  }, [clearEntryMarkers, fetchMessages, fetchTopicThreads, markChatRead]);

  /** 历史锚点视图下向下翻页续载更新消息，追平最新页时自动退出锚点态 */
  const loadNewerMessages = useCallback(async (): Promise<void> => {
    const chatId: string = selectedChatIdRef.current;
    if (!chatId || !anchorModeRef.current || msgInFlightRef.current || loadingNewer) return;
    let maxPos = 0;
    for (const m of messagesRef.current) {
      if (m.pos && m.pos > maxPos) maxPos = m.pos;
    }
    if (maxPos <= 0) {
      await jumpToLatest();
      return;
    }
    const scopeAtCall = activeScopeRef.current;
    msgInFlightRef.current = true;
    setLoadingNewer(true);
    const res: OpResult = await runUserOp(
      {
        action: 'im_messages',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: chatId,
        limit: 30,
        around_pos: maxPos + 15,
      },
      20_000,
    );
    msgInFlightRef.current = false;
    if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
    setLoadingNewer(false);
    if (res.phase !== 'done') return;
    const parsed = parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined);
    if (parsed.error) {
      handleRpcError(parsed.error);
      return;
    }
    const seeded = seedInlineMediaFromMessages(scopeAtCall, chatId, parsed.messages);
    if (seeded.mediaSeeded) schedulePersistMediaMap();
    if (seeded.emojiSeeded) schedulePersistEmojiMap();
    const stillHistory = parsed.hasNewer;
    anchorModeRef.current = stillHistory;
    setAnchorMode(stillHistory);
    if (!stillHistory) {
      setNewSinceAnchor(0);
      if (parsed.latestMsgId) latestMsgIdRef.current = parsed.latestMsgId;
    }
    if (parsed.recallWindowSeconds !== undefined) setRecallWindowSeconds(parsed.recallWindowSeconds);
    if (parsed.editWindowSeconds !== undefined) setEditWindowSeconds(parsed.editWindowSeconds);
    setMessages((prev: ImMessage[]) => mergeMessages(prev, parsed.messages, 'append'));
  }, [entryId, handleRpcError, jumpToLatest, loadingNewer, pluginId, runUserOp, schedulePersistEmojiMap, schedulePersistMediaMap]);

  const clearSelection = useCallback((): void => {
    restoredChatNoMarkReadRef.current = '';
    saveImLastChatId(activeScopeRef.current, '');
    pendingAnchorRef.current = null;
    anchorModeRef.current = false;
    setAnchorMode(false);
    setAnchorMsgId('');
    setNewSinceAnchor(0);
    setSelectedChatId('');
    setExtraSelectedChat(null);
    setDraftDm(null);
    setReplyTo(null);
    setReplyInThread(false);
    setDrawerThread(null);
    setDrawerMessages([]);
  }, []);

  const openContactDm = useCallback(
    async (contact: ImContact): Promise<void> => {
      if (contact.existingChatId) {
        const hint: ImChatSummary = {
          chatId: contact.existingChatId,
          chatType: 'dm',
          title: contact.name,
          subtitle: contact.subtitle,
          avatarFallback: contact.avatarFallback,
          avatarKey: contact.avatarKey,
          mention: 'none',
          lastSenderName: '',
          peerId: contact.contactId,
          peerKind: contact.kind,
          muted: false,
          external: contact.isExternal,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: '',
          lastTs: '',
          dirty: false,
          openUrl: null,
        };
        selectChat(contact.existingChatId, hint);
        return;
      }
      // 未聊过联系人：先进空白私聊草稿让页面立刻有反应，再调 im_open_dm 纯解析，绝不静默发空消息
      setReplyTo(null);
      setReplyInThread(false);
      setSelectedChatId('');
      setExtraSelectedChat(null);
      setDraftDm({
        chatId: '',
        draftTarget: { kind: 'contact', contact_id: contact.contactId },
        title: contact.name,
        subtitle: contact.subtitle,
        hasHistory: false,
        openUrl: null,
      });
      const res: OpResult = await runUserOp(
        {
          action: 'im_open_dm',
          plugin_id: pluginId,
          entry_id: entryId,
          contact_id: contact.contactId,
        },
        10_000,
      );
      if (!aliveRef.current) return;
      // 解析失败就停在刚才的本地私聊草稿（不自动发消息）
      if (res.phase !== 'done') return;
      const parsed = parseImOpenDmResult(res.data as PluginWorkbenchRpcResult | undefined, contact);
      if (parsed.error) {
        handleRpcError(parsed.error);
        return;
      }
      if (!parsed.draft) return;
      if (parsed.draft.chatId && parsed.draft.hasHistory) {
        selectChat(parsed.draft.chatId, {
          chatId: parsed.draft.chatId,
          chatType: 'dm',
          title: parsed.draft.title,
          subtitle: parsed.draft.subtitle,
          avatarFallback: contact.avatarFallback,
          avatarKey: contact.avatarKey,
          mention: 'none',
          lastSenderName: '',
          peerId: contact.contactId,
          peerKind: contact.kind,
          muted: false,
          external: contact.isExternal,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: '',
          lastTs: '',
          dirty: false,
          openUrl: parsed.draft.openUrl,
        });
        return;
      }
      setSelectedChatId('');
      setExtraSelectedChat(null);
      setDraftDm(parsed.draft);
    },
    [entryId, handleRpcError, pluginId, runUserOp, selectChat],
  );

  const executeLegacyDualSearch = useCallback(
    async (q: string, seq: number): Promise<void> => {
      const canContacts: boolean = app.capabilities.search_contacts !== false;
      const canChats: boolean = app.capabilities.search_chats !== false;
      const [cRes, gRes] = await Promise.all([
        canContacts
          ? runUserOp(
              {
                action: 'im_contacts_search',
                plugin_id: pluginId,
                entry_id: entryId,
                query: q,
                include_bots: true,
                limit: 20,
              },
              15_000,
            )
          : Promise.resolve<OpResult | null>(null),
        canChats
          ? runUserOp(
              {
                action: 'im_chats_search',
                plugin_id: pluginId,
                entry_id: entryId,
                query: q,
                limit: 20,
              },
              15_000,
            )
          : Promise.resolve<OpResult | null>(null),
      ]);
      if (!aliveRef.current || searchReqSeqRef.current !== seq) return;
      setSearchLoading(false);
      setSearchRemoteQuery(q);
      const notices: string[] = [];
      let nextContacts: ImContact[] = [];
      let nextChats: ImChatSummary[] = [];
      if (cRes && cRes.phase === 'done') {
        const parsedC = parseImContactsResult(cRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedC.error) handleRpcError(parsedC.error);
        else {
          nextContacts = parsedC.contacts;
          if (parsedC.indexDelayNotice) notices.push(parsedC.indexDelayNotice);
        }
      }
      if (gRes && gRes.phase === 'done') {
        const parsedG = parseImChatsSearchResult(gRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedG.error) handleRpcError(parsedG.error);
        else {
          nextChats = parsedG.chats;
          if (parsedG.indexDelayNotice) notices.push(parsedG.indexDelayNotice);
        }
      }
      setSearchContacts(nextContacts);
      setSearchChats(nextChats);
      setSearchRemoteMessages([]);
      setSearchIndexNotice(notices[0] || '');
    },
    [app.capabilities.search_chats, app.capabilities.search_contacts, entryId, handleRpcError, pluginId, runUserOp],
  );

  const executeRemoteSearch = useCallback(
    async (rawQuery: string, opts: { includeRemote?: boolean; seqOverride?: number } = {}): Promise<void> => {
      const q: string = rawQuery.trim();
      if (!q) {
        setSearchLoading(false);
        setSearchContacts([]);
        setSearchChats([]);
        setSearchRemoteMessages([]);
        setSearchIndexNotice('');
        return;
      }
      const includeRemote: boolean = opts.includeRemote !== false;
      const stageTarget: number = includeRemote ? 2 : 1;
      const seq: number = opts.seqOverride ?? (searchReqSeqRef.current + 1);
      if (opts.seqOverride === undefined) {
        searchReqSeqRef.current = seq;
        searchStageRef.current = 0;
      }
      if (includeRemote || searchStageRef.current < 1) setSearchLoading(true);
      if (searchFallbackRef.current) {
        if (!includeRemote) return;
        await executeLegacyDualSearch(q, seq);
        if (searchReqSeqRef.current === seq) searchStageRef.current = 2;
        return;
      }
      const res: OpResult = await runUserOp(
        {
          action: 'im_search',
          plugin_id: pluginId,
          entry_id: entryId,
          query: q,
          limit: 20,
          include_bots: true,
          include_remote: includeRemote,
        },
        15_000,
      );
      if (!aliveRef.current || searchReqSeqRef.current !== seq) return;
      if (searchStageRef.current >= stageTarget) return;
      if (res.phase === 'failed') {
        const msg = (res.message || '').toLowerCase();
        if (msg.includes('不合法') || msg.includes('unsupported') || msg.includes('not found') || msg.includes('im_search')) {
          searchFallbackRef.current = true;
          await executeLegacyDualSearch(q, seq);
          if (searchReqSeqRef.current === seq) searchStageRef.current = 2;
          return;
        }
        if (includeRemote) {
          setSearchLoading(false);
          setSearchRemoteQuery(q);
        }
        return;
      }
      if (res.phase !== 'done') {
        if (includeRemote) {
          setSearchLoading(false);
          setSearchRemoteQuery(q);
        }
        return;
      }
      const parsed = parseImSearchResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          searchFallbackRef.current = true;
          await executeLegacyDualSearch(q, seq);
          if (searchReqSeqRef.current === seq) searchStageRef.current = 2;
          return;
        }
        if (includeRemote) {
          setSearchLoading(false);
          setSearchRemoteQuery(q);
          handleRpcError(parsed.error);
        }
        return;
      }
      searchStageRef.current = stageTarget;
      const hasAny = parsed.contacts.length > 0 || parsed.chats.length > 0 || parsed.messages.length > 0;
      if (includeRemote || hasAny) setSearchLoading(false);
      setSearchRemoteQuery(q);
      setSearchContacts(parsed.contacts);
      setSearchChats(parsed.chats);
      setSearchRemoteMessages(parsed.messages);
      setSearchIndexNotice(parsed.indexDelayNotice);
    },
    [entryId, executeLegacyDualSearch, handleRpcError, pluginId, runUserOp],
  );

  // 搜索三段防抖：本地缓存 0 ms 同步命中 / 插件本地索引 120 ms / 远端全量 350 ms
  useEffect(() => {
    const q: string = searchQuery.trim();
    if (!q) {
      searchReqSeqRef.current += 1;
      searchStageRef.current = 0;
      setSearchLoading(false);
      setSearchRemoteQuery('');
      setSearchContacts([]);
      setSearchChats([]);
      setSearchRemoteMessages([]);
      setSearchIndexNotice('');
      return undefined;
    }
    const canRemote: boolean =
      app.capabilities.search_contacts !== false
      || app.capabilities.search_chats !== false
      || canSearchRemoteMessages;
    const seq: number = searchReqSeqRef.current + 1;
    searchReqSeqRef.current = seq;
    searchStageRef.current = 0;
    if (canRemote) setSearchLoading(true);
    const pluginTimer: number | null = !searchFallbackRef.current
      ? window.setTimeout(() => {
          void executeRemoteSearch(q, { includeRemote: false, seqOverride: seq });
        }, IM_SEARCH_PLUGIN_DEBOUNCE_MS)
      : null;
    const remoteTimer: number | null = canRemote
      ? window.setTimeout(() => {
          void executeRemoteSearch(q, { includeRemote: true, seqOverride: seq });
        }, IM_SEARCH_REMOTE_DEBOUNCE_MS)
      : null;
    return () => {
      if (pluginTimer !== null) window.clearTimeout(pluginTimer);
      if (remoteTimer !== null) window.clearTimeout(remoteTimer);
    };
  }, [app.capabilities.search_chats, app.capabilities.search_contacts, canSearchRemoteMessages, searchQuery, executeRemoteSearch]);

  const triggerRemoteSearch = useCallback((): void => {
    if (searchQuery.trim()) void executeRemoteSearch(searchQuery, { includeRemote: true });
  }, [executeRemoteSearch, searchQuery]);

  const clearSearch = useCallback((): void => {
    setSearchQueryState('');
  }, []);

  const localSearchChats: ImChatSummary[] = useMemo(() => {
    const q: string = searchQuery.trim();
    if (!q) return [];
    const allList = imChatMemory.list(cacheScope, 'all');
    return searchLocalSnapshot(q, {
      chats,
      pinned,
      extra: allList?.chats,
    });
  }, [cacheScope, chats, pinned, searchQuery]);

  const localSearchMessages: ImSearchMessageHit[] = useMemo(() => {
    const q: string = searchQuery.trim();
    if (!q) return [];
    const allList = imChatMemory.list(cacheScope, 'all');
    return searchLocalCachedMessages(q, cacheScope, [...pinned, ...chats, ...(allList?.chats ?? [])]);
  }, [cacheScope, chats, pinned, searchQuery]);

  // 仅当在线检索结果对应当前关键词时展示，避免切换关键词瞬间闪旧词结果
  const currentSearchContacts: ImContact[] = useMemo(
    () => (searchRemoteQuery === searchQuery.trim() ? searchContacts : []),
    [searchContacts, searchQuery, searchRemoteQuery],
  );
  const currentSearchChats: ImChatSummary[] = useMemo(
    () => (searchRemoteQuery === searchQuery.trim() ? searchChats : []),
    [searchChats, searchQuery, searchRemoteQuery],
  );
  const currentSearchMessages: ImSearchMessageHit[] = useMemo(() => {
    const remote = searchRemoteQuery === searchQuery.trim() ? searchRemoteMessages : [];
    if (!remote.length) return localSearchMessages;
    const seen = new Set<string>(remote.map((m) => `${m.chatId}\n${m.msgId}`));
    return [...remote, ...localSearchMessages.filter((m) => !seen.has(`${m.chatId}\n${m.msgId}`))];
  }, [localSearchMessages, searchQuery, searchRemoteMessages, searchRemoteQuery]);

  // 切换会话时重置当前会话内搜索状态与筛选条件，避免旧会话命中串到新会话
  useEffect(() => {
    chatSearchReqSeqRef.current += 1;
    chatSearchStageRef.current = 0;
    setChatSearchQueryState('');
    setChatSearchFilters({ ...DEFAULT_IM_CHAT_SEARCH_FILTERS });
    setChatSearchLoading(false);
    setChatSearchRemoteQuery('');
    setChatSearchRemoteChatId('');
    setChatSearchRemoteHits([]);
    setChatSearchError('');
    setChatSearchIndexNotice('');
    setChatSearchRemoteIncluded(false);
  }, [selectedChatId]);

  const chatSearchKeyOf = (q: string, filters: ImChatSearchFilters): string =>
    `${q}\0${filters.senderIds.join(',')}\0${filters.timePreset}\0${filters.customFromDate}\0${filters.customToDate}\0${filters.attachmentTypes.join(',')}`;

  const executeChatSearch = useCallback(
    async (
      chatId: string,
      rawQuery: string,
      filters: ImChatSearchFilters,
      opts: { includeRemote?: boolean; seqOverride?: number } = {},
    ): Promise<void> => {
      const q: string = rawQuery.trim();
      const filteredActive: boolean = canSearchFilters && hasActiveSearchFilters(filters);
      if (!chatId || (!q && !filteredActive)) {
        setChatSearchLoading(false);
        setChatSearchRemoteHits([]);
        setChatSearchError('');
        setChatSearchIndexNotice('');
        setChatSearchRemoteIncluded(false);
        return;
      }
      const filterPayload = filteredActive
        ? buildSearchFilterPayload(filters, { allowAttachmentTypes: true })
        : { ok: true as const };
      if (!filterPayload.ok) {
        setChatSearchLoading(false);
        setChatSearchError(filterPayload.error || '筛选条件无效');
        return;
      }
      const includeRemote: boolean = Boolean(
        (opts.includeRemote && canSearchRemoteMessages) || filteredActive,
      );
      const stageTarget: number = includeRemote ? 2 : 1;
      const seq: number = opts.seqOverride ?? (chatSearchReqSeqRef.current + 1);
      if (opts.seqOverride === undefined) {
        chatSearchReqSeqRef.current = seq;
        chatSearchStageRef.current = 0;
      }
      if (includeRemote || chatSearchStageRef.current < 1) setChatSearchLoading(true);
      setChatSearchError('');
      const searchSig: string = chatSearchKeyOf(q, filters);
      const res: OpResult = await runUserOp(
        {
          action: 'im_search',
          plugin_id: pluginId,
          entry_id: entryId,
          query: q,
          chat_id: chatId,
          limit: 30,
          include_bots: false,
          include_remote: includeRemote,
          ...(filterPayload.sender_ids ? { sender_ids: filterPayload.sender_ids } : {}),
          ...(filterPayload.time_from !== undefined ? { time_from: filterPayload.time_from } : {}),
          ...(filterPayload.time_to !== undefined ? { time_to: filterPayload.time_to } : {}),
          ...(filterPayload.attachment_types ? { attachment_types: filterPayload.attachment_types } : {}),
        },
        15_000,
      );
      if (!aliveRef.current || chatSearchReqSeqRef.current !== seq || selectedChatIdRef.current !== chatId) return;
      if (chatSearchStageRef.current >= stageTarget) return;
      if (res.phase !== 'done') {
        if (includeRemote || !canSearchRemoteMessages) {
          setChatSearchLoading(false);
          setChatSearchRemoteQuery(searchSig);
          setChatSearchRemoteChatId(chatId);
          setChatSearchError(res.message || '当前会话搜索失败，已显示本地匹配结果');
        }
        return;
      }
      const parsed = parseImSearchResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          setChatSearchLoading(false);
          setChatSearchRemoteQuery(searchSig);
          setChatSearchRemoteChatId(chatId);
          setChatSearchIndexNotice('当前版本仅支持在已加载消息中检索');
          setChatSearchRemoteHits([]);
          setChatSearchRemoteIncluded(false);
        } else if (includeRemote || !canSearchRemoteMessages) {
          setChatSearchLoading(false);
          setChatSearchRemoteQuery(searchSig);
          setChatSearchRemoteChatId(chatId);
          setChatSearchError(parsed.error.errorText || '会话搜索失败');
          handleRpcError(parsed.error);
        }
        return;
      }
      chatSearchStageRef.current = stageTarget;
      const filtered = parsed.messages.filter((hit: ImSearchMessageHit) => hit.chatId === chatId);
      setChatSearchRemoteQuery(searchSig);
      setChatSearchRemoteChatId(chatId);
      setChatSearchRemoteHits(filtered);
      setChatSearchIndexNotice(parsed.indexDelayNotice);
      if (includeRemote) {
        setChatSearchRemoteIncluded(true);
        setChatSearchLoading(false);
      } else if (!canSearchRemoteMessages || filtered.length > 0) {
        setChatSearchLoading(false);
      }
    },
    [canSearchFilters, canSearchRemoteMessages, entryId, handleRpcError, pluginId, runUserOp],
  );

  useEffect(() => {
    const q: string = chatSearchQuery.trim();
    const chatId: string = selectedChatId;
    const filteredActive: boolean = canSearchFilters && hasActiveSearchFilters(chatSearchFilters);
    if (!chatId || (!q && !filteredActive)) {
      chatSearchReqSeqRef.current += 1;
      chatSearchStageRef.current = 0;
      setChatSearchLoading(false);
      setChatSearchRemoteQuery('');
      setChatSearchRemoteChatId('');
      setChatSearchRemoteHits([]);
      setChatSearchError('');
      setChatSearchIndexNotice('');
      setChatSearchRemoteIncluded(false);
      return undefined;
    }
    const seq: number = chatSearchReqSeqRef.current + 1;
    chatSearchReqSeqRef.current = seq;
    chatSearchStageRef.current = 0;
    setChatSearchRemoteIncluded(false);
    setChatSearchLoading(true);
    if (filteredActive) {
      const timer: number = window.setTimeout(() => {
        void executeChatSearch(chatId, q, chatSearchFilters, { includeRemote: true, seqOverride: seq });
      }, 180);
      return () => window.clearTimeout(timer);
    }
    const localTimer: number = window.setTimeout(() => {
      void executeChatSearch(chatId, q, chatSearchFilters, { includeRemote: false, seqOverride: seq });
    }, 160);
    const remoteTimer: number | null = canSearchRemoteMessages
      ? window.setTimeout(() => {
          void executeChatSearch(chatId, q, chatSearchFilters, { includeRemote: true, seqOverride: seq });
        }, CHAT_SEARCH_REMOTE_DEBOUNCE_MS)
      : null;
    return () => {
      window.clearTimeout(localTimer);
      if (remoteTimer !== null) window.clearTimeout(remoteTimer);
    };
  }, [canSearchFilters, canSearchRemoteMessages, chatSearchFilters, chatSearchQuery, executeChatSearch, selectedChatId]);

  const triggerChatSearch = useCallback((): void => {
    const filteredActive: boolean = canSearchFilters && hasActiveSearchFilters(chatSearchFilters);
    if (selectedChatId && (chatSearchQuery.trim() || filteredActive)) {
      void executeChatSearch(selectedChatId, chatSearchQuery, chatSearchFilters, {
        includeRemote: canSearchRemoteMessages || filteredActive,
      });
    }
  }, [canSearchFilters, canSearchRemoteMessages, chatSearchFilters, chatSearchQuery, executeChatSearch, selectedChatId]);

  const clearChatSearch = useCallback((): void => {
    setChatSearchQueryState('');
  }, []);

  const localChatSearchHits: ImSearchMessageHit[] = useMemo(() => {
    const q: string = chatSearchQuery.trim();
    const filteredActive: boolean = canSearchFilters && hasActiveSearchFilters(chatSearchFilters);
    if ((!q && !filteredActive) || !selectedChatId) return [];
    const meta = selectedChat ?? {
      chatId: selectedChatId,
      title: selectedChatId,
      chatType: 'group' as const,
      avatarKey: '',
      avatarFallback: '?',
      openUrl: null,
    };
    return filteredActive
      ? filterLocalChatMessages(q, messages, chatSearchFilters, meta, 30)
      : searchLocalChatMessages(q, messages, meta, 30);
  }, [canSearchFilters, chatSearchFilters, chatSearchQuery, messages, selectedChat, selectedChatId]);

  const chatSearchResults: ImSearchMessageHit[] = useMemo(() => {
    const q: string = chatSearchQuery.trim();
    const filteredActive: boolean = canSearchFilters && hasActiveSearchFilters(chatSearchFilters);
    if ((!q && !filteredActive) || !selectedChatId) return [];
    const sig: string = chatSearchKeyOf(q, chatSearchFilters);
    const remote =
      chatSearchRemoteQuery === sig && chatSearchRemoteChatId === selectedChatId ? chatSearchRemoteHits : [];
    if (!remote.length) return localChatSearchHits;
    const seen = new Set<string>(remote.map((m) => m.msgId));
    return [...remote, ...localChatSearchHits.filter((m) => !seen.has(m.msgId))];
  }, [canSearchFilters, chatSearchFilters, chatSearchQuery, chatSearchRemoteChatId, chatSearchRemoteHits, chatSearchRemoteQuery, localChatSearchHits, selectedChatId]);

  const fetchChatResources = useCallback(
    async (opts: {
      chatId: string;
      kind: ImChatResourceKind;
      query?: string;
      filters?: ImChatSearchFilters;
      cursor?: string;
      limit?: number;
    }): Promise<{
      items: ImChatResourceItem[];
      hasMore: boolean;
      nextCursor: string;
      truncated: boolean;
      errorText: string;
      errorCode: string;
    }> => {
      if (!canChatResources) {
        return {
          items: [],
          hasMore: false,
          nextCursor: '',
          truncated: false,
          errorCode: 'unsupported',
          errorText: '当前聊天插件暂不支持按类型浏览群资源',
        };
      }
      const filterPayload = opts.filters && hasActiveSearchFilters(opts.filters)
        ? buildSearchFilterPayload(opts.filters, { allowAttachmentTypes: false })
        : { ok: true as const };
      if (!filterPayload.ok) {
        return {
          items: [],
          hasMore: false,
          nextCursor: '',
          truncated: false,
          errorCode: 'invalid_filter',
          errorText: filterPayload.error || '筛选条件无效',
        };
      }
      const q: string = (opts.query ?? '').trim();
      const res: OpResult = await runUserOp(
        {
          action: 'im_chat_resources',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: opts.chatId,
          kind: opts.kind,
          ...(q ? { query: q } : {}),
          ...(opts.cursor ? { cursor: opts.cursor } : {}),
          limit: opts.limit ?? 30,
          ...(filterPayload.sender_ids ? { sender_ids: filterPayload.sender_ids } : {}),
          ...(filterPayload.time_from !== undefined ? { time_from: filterPayload.time_from } : {}),
          ...(filterPayload.time_to !== undefined ? { time_to: filterPayload.time_to } : {}),
        },
        15_000,
      );
      if (res.phase !== 'done') {
        return {
          items: [],
          hasMore: false,
          nextCursor: '',
          truncated: false,
          errorCode: res.phase,
          errorText: res.message || '资源加载没成功，请重试',
        };
      }
      const parsed = parseImChatResourcesResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode !== 'unsupported' && parsed.error.errorCode !== 'method_not_found') {
          handleRpcError(parsed.error);
        }
        return {
          items: [],
          hasMore: false,
          nextCursor: '',
          truncated: false,
          errorCode: parsed.error.errorCode,
          errorText: parsed.error.errorText || '资源加载没成功，请重试',
        };
      }
      return {
        items: dedupeChatResourceItems([], parsed.items),
        hasMore: parsed.hasMore,
        nextCursor: parsed.nextCursor,
        truncated: parsed.truncated,
        errorCode: '',
        errorText: '',
      };
    },
    [canChatResources, entryId, handleRpcError, pluginId, runUserOp],
  );

  const ensureMembersLoaded = useCallback(
    async (chatId: string, opts: { silent?: boolean } = {}): Promise<void> => {
      if (!chatId) return;
      const cached: CachedMembers | undefined = memberCacheRef.current.get(chatId);
      if (cached && isMemberCacheFresh(cached.fetchedAt)) {
        setMembers(cached.members);
        setMembersTotal(cached.total);
        setMembersHumanCount(cached.humanCount);
        setMembersBotCount(cached.botCount);
        setMembersTruncated(cached.truncated);
        setMembersTruncatedNotice(cached.truncatedNotice);
        return;
      }
      // 按 chatId 单飞去重，杜绝同毫秒双发 im_members
      const inflight = membersInFlightRef.current.get(chatId);
      if (inflight) {
        await inflight;
        return;
      }
      const scopeAtCall = activeScopeRef.current;
      const run = (async (): Promise<void> => {
        if (!opts.silent) setMembersLoading(true);
        const payload: PluginOpPayload = {
          action: 'im_members',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          limit: 100,
        };
        const res: OpResult = opts.silent ? await runPluginOp(payload, 15_000) : await runUserOp(payload, 15_000);
        if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
        if (!opts.silent) setMembersLoading(false);
        if (res.phase !== 'done') return;
        const parsed = parseImMembersResult(res.data as PluginWorkbenchRpcResult | undefined);
        if (parsed.error) {
          if (!opts.silent) handleRpcError(parsed.error);
          return;
        }
        const entry: CachedMembers = {
          members: parsed.members,
          total: parsed.total,
          humanCount: parsed.humanCount,
          botCount: parsed.botCount,
          truncated: parsed.truncated,
          truncatedNotice: parsed.truncatedNotice,
          fetchedAt: Date.now(),
        };
        memberCacheRef.current.set(chatId, entry);
        setMembers(entry.members);
        setMembersTotal(entry.total);
        setMembersHumanCount(entry.humanCount);
        setMembersBotCount(entry.botCount);
        setMembersTruncated(entry.truncated);
        setMembersTruncatedNotice(entry.truncatedNotice);
      })().finally(() => {
        if (membersInFlightRef.current.get(chatId) === run) {
          membersInFlightRef.current.delete(chatId);
        }
      });
      membersInFlightRef.current.set(chatId, run);
      await run;
    },
    [entryId, handleRpcError, pluginId, runPluginOp, runUserOp],
  );

  // 活跃轮询节流：仅停留且页面可见时运行；切走或切后台立即停定时器（0 QPS）；长轮询健康时列表退让至 45 秒
  const pollIntervals = useMemo(
    () =>
      computeImPollIntervals({
        active: paneActive,
        visible: pageVisible,
        hasSelectedChat: Boolean(selectedChatId),
        dirtyHintRealtime: dirtyHintRealtime || dirtyLongPollOk,
        dirtyLongPollOk,
        degraded: getServerDegraded(),
      }),
    [dirtyHintRealtime, dirtyLongPollOk, pageVisible, paneActive, selectedChatId],
  );

  const dirtyHandlersRef = useRef({
    fetchChatList,
    fetchMessages,
    fetchTopicThreads,
    fetchDrawerMessages,
  });
  dirtyHandlersRef.current = {
    fetchChatList,
    fetchMessages,
    fetchTopicThreads,
    fetchDrawerMessages,
  };

  // 列表静默刷新统一节流门：任意 5 秒窗口内最多放行 2 次（首次立即、窗口内合并成一次尾刷），并处理在途重入
  const requestSilentChatListRefresh = useCallback((opts: { minDelayMs?: number } = {}): void => {
    if (!aliveRef.current || !paneActiveRef.current) return;
    if (listInFlightRef.current) {
      listRefreshPendingAfterFlightRef.current = true;
      return;
    }
    const plan = listRefreshCoalescerRef.current.request(Date.now(), opts.minDelayMs);
    if (plan.mode === 'now') {
      if (listRefreshTimerRef.current !== null) {
        window.clearTimeout(listRefreshTimerRef.current);
        listRefreshTimerRef.current = null;
      }
      void dirtyHandlersRef.current.fetchChatList({ silent: true });
      return;
    }
    if (listRefreshTimerRef.current !== null) return;
    listRefreshTimerRef.current = window.setTimeout(() => {
      listRefreshTimerRef.current = null;
      if (!aliveRef.current || !paneActiveRef.current) return;
      if (listInFlightRef.current) {
        listRefreshPendingAfterFlightRef.current = true;
        return;
      }
      listRefreshCoalescerRef.current.markFired(Date.now());
      void dirtyHandlersRef.current.fetchChatList({ silent: true });
    }, plan.delayMs);
  }, []);
  requestSilentChatListRefreshRef.current = requestSilentChatListRefresh;

  // 单一脏通知同步调度器：合并长轮询与 dirtyRev 兜底的变更信号，当前会话 250ms 响应、列表刷新走 5 秒最多两次节流
  const scheduleDirtySync = useCallback(
    (preciseChats: string[] | null): void => {
      const handlers = dirtyHandlersRef.current;
      if (preciseChats === null) {
        dirtyPendingChatsRef.current = 'all';
      } else if (preciseChats.length > 0 && dirtyPendingChatsRef.current !== 'all') {
        for (const cid of preciseChats) dirtyPendingChatsRef.current.add(cid);
      } else {
        return;
      }

      const flushPendingChats = (): void => {
        const pending = dirtyPendingChatsRef.current;
        dirtyPendingChatsRef.current = new Set();
        if (pending === 'all') {
          if (selectedChatIdRef.current) {
            if (isTopicModeRef.current) void handlers.fetchTopicThreads(selectedChatIdRef.current, 'append');
            else if (anchorModeRef.current) setNewSinceAnchor((n: number) => n + 1);
            else void handlers.fetchMessages(selectedChatIdRef.current, 'append');
          }
          if (drawerThreadRef.current) {
            void handlers.fetchDrawerMessages(drawerThreadRef.current, 'append');
          }
          if (mutedDirtyTimerRef.current !== null) {
            window.clearTimeout(mutedDirtyTimerRef.current);
            mutedDirtyTimerRef.current = null;
          }
          requestSilentChatListRefresh();
          return;
        }
        if (pending.size === 0) return;
        const list = Array.from(pending);
        if (selectedChatIdRef.current && pending.has(selectedChatIdRef.current)) {
          if (isTopicModeRef.current) void handlers.fetchTopicThreads(selectedChatIdRef.current, 'append');
          else if (anchorModeRef.current) setNewSinceAnchor((n: number) => n + 1);
          else void handlers.fetchMessages(selectedChatIdRef.current, 'append');
        }
        if (drawerThreadRef.current && pending.has(drawerThreadRef.current.chatId)) {
          void handlers.fetchDrawerMessages(drawerThreadRef.current, 'append');
        }
        const allMuted = list.every((cid) => {
          if (cid === selectedChatIdRef.current) return false;
          const known = knownChatsRef.current.get(cid);
          return Boolean(known && known.muted);
        });
        if (allMuted) {
          if (mutedDirtyTimerRef.current === null) {
            mutedDirtyTimerRef.current = window.setTimeout(() => {
              mutedDirtyTimerRef.current = null;
              requestSilentChatListRefresh({ minDelayMs: IM_MUTED_DIRTY_MERGE_MS });
            }, IM_MUTED_DIRTY_MERGE_MS);
          }
        } else {
          if (mutedDirtyTimerRef.current !== null) {
            window.clearTimeout(mutedDirtyTimerRef.current);
            mutedDirtyTimerRef.current = null;
          }
          requestSilentChatListRefresh();
        }
      };

      if (dirtySyncTimerRef.current !== null) return;
      dirtySyncTimerRef.current = window.setTimeout(() => {
        dirtySyncTimerRef.current = null;
        if (!aliveRef.current) return;
        flushPendingChats();
      }, IM_DIRTY_DEBOUNCE_MS);
    },
    [requestSilentChatListRefresh],
  );

  // 合并长轮询与 plugin:index.dirty_rev 两个变化信号来源，统一做水位去重后送入单一调度器
  const dispatchDirtySignal = useCallback(
    (entryRev: number, preciseChats: string[] | null, fromFallbackEffect: boolean): boolean => {
      if (entryRev <= 0 || entryRev <= prevDirtyRevRef.current) return false;
      prevDirtyRevRef.current = entryRev;
      if (fromFallbackEffect && (!paneActiveRef.current || !pageVisibleRef.current || dirtyLongPollOkRef.current)) {
        return false;
      }
      scheduleDirtySync(preciseChats);
      return true;
    },
    [scheduleDirtySync],
  );

  // 活跃期挂载 GET /api/plugins/dirty?wait=15 长轮询压低收新消息延迟，依赖精简不再被抽屉/筛选回调打断
  useEffect(() => {
    if (!paneActive || !pageVisible || dirtyUnsupportedRef.current) {
      setDirtyLongPollOk(false);
      return undefined;
    }
    let cancelled = false;
    let ctrl: AbortController | null = null;
    let sleepTimer: number | null = null;
    const waitMs = (ms: number): Promise<void> =>
      new Promise<void>((resolve) => {
        sleepTimer = window.setTimeout(() => {
          sleepTimer = null;
          resolve();
        }, ms);
      });
    const loop = async (): Promise<void> => {
      while (!cancelled && aliveRef.current) {
        ctrl = new AbortController();
        try {
          const sinceBefore: string = dirtySinceRef.current;
          const res = await fetchPluginsDirty(sinceBefore, DIRTY_LONG_POLL_WAIT_S, ctrl.signal);
          if (cancelled || !aliveRef.current) return;
          if (!res) {
            setDirtyLongPollOk(false);
            await waitMs(DIRTY_FALLBACK_RETRY_MS);
            continue;
          }
          const hadSince = Boolean(sinceBefore);
          dirtySinceRef.current = res.rev;
          const entryRev = res.dirty_revs[app.key] ?? 0;
          const preciseChats: string[] | null =
            res.full_refresh === true
              ? null
              : Array.isArray(res.chat_ids_by_entry?.[app.key])
                ? res.chat_ids_by_entry[app.key]
                : Array.isArray(res.chat_ids)
                  ? res.chat_ids
                  : null;
          const revAdvanced = dispatchDirtySignal(entryRev, preciseChats, false);
          const shouldRefreshIndex = res.badge_changed === true || (res.badge_changed === undefined && revAdvanced);
          if (shouldRefreshIndex) {
            void qc.invalidateQueries({ queryKey: PLUGINS_INDEX_KEY });
          }
          if (res.degraded || (hadSince && !res.waited && !res.changed)) {
            setDirtyLongPollOk(false);
            await waitMs(DIRTY_FALLBACK_RETRY_MS);
          } else {
            setDirtyLongPollOk(true);
            await waitMs(DIRTY_NEXT_TICK_MS);
          }
        } catch (err: unknown) {
          if (cancelled || !aliveRef.current) return;
          const status = (err as { response?: { status?: number } })?.response?.status;
          if (status === 404) {
            dirtyUnsupportedRef.current = true;
            setDirtyLongPollOk(false);
            return;
          }
          setDirtyLongPollOk(false);
          await waitMs(DIRTY_FALLBACK_RETRY_MS);
        }
      }
    };
    void loop();
    return () => {
      cancelled = true;
      ctrl?.abort();
      if (sleepTimer !== null) window.clearTimeout(sleepTimer);
      if (dirtySyncTimerRef.current !== null) {
        window.clearTimeout(dirtySyncTimerRef.current);
        dirtySyncTimerRef.current = null;
      }
      dirtyPendingChatsRef.current = new Set();
      if (mutedDirtyTimerRef.current !== null) {
        window.clearTimeout(mutedDirtyTimerRef.current);
        mutedDirtyTimerRef.current = null;
      }
      if (listRefreshTimerRef.current !== null) {
        window.clearTimeout(listRefreshTimerRef.current);
        listRefreshTimerRef.current = null;
      }
    };
  }, [app.key, dispatchDirtySignal, pageVisible, paneActive, qc]);

  useEffect(() => {
    if (!pollIntervals.msgMs || !selectedChatId) return undefined;
    const id: number = window.setInterval(() => {
      if (userOpsRef.current > 0) return;
      if (isTopicModeRef.current) void dirtyHandlersRef.current.fetchTopicThreads(selectedChatId, 'append');
      else if (!anchorModeRef.current) void dirtyHandlersRef.current.fetchMessages(selectedChatId, 'append');
      if (drawerThreadRef.current) void dirtyHandlersRef.current.fetchDrawerMessages(drawerThreadRef.current, 'append');
    }, pollIntervals.msgMs);
    return () => window.clearInterval(id);
  }, [pollIntervals.msgMs, selectedChatId]);

  useEffect(() => {
    if (!pollIntervals.listMs) return undefined;
    const id: number = window.setInterval(() => {
      if (userOpsRef.current > 0) return;
      requestSilentChatListRefresh();
    }, pollIntervals.listMs);
    return () => window.clearInterval(id);
  }, [pollIntervals.listMs, requestSilentChatListRefresh]);

  // plugin:index.dirty_rev 变化并入同一 dispatchDirtySignal 触发源（长轮询健康时仅推进水位不重复发 im_chats）
  useEffect(() => {
    dispatchDirtySignal(app.dirtyRev, null, true);
  }, [app.dirtyRev, dispatchDirtySignal, pageVisible, paneActive]);

  // 后台预取车道：并发 1、遇前台请求或页面隐藏自动暂停、10 分钟限 20 个会话，只写缓存绝不标已读
  const pumpPrefetch = useCallback((): void => {
    const st = prefetchStateRef.current;
    if (st.running || !aliveRef.current || !paneActiveRef.current || !pageVisibleRef.current) return;
    if (
      userOpsRef.current > 0
      || msgInFlightRef.current
      || listInFlightRef.current
      || topicInFlightRef.current
      || drawerInFlightRef.current
      || getServerDegraded() !== 'ok'
    ) {
      return;
    }
    const scopeAtCall = activeScopeRef.current;
    const takeNext = (): { chatId: string; chatType: ImChatSummary['chatType'] } | null => {
      while (st.hoverQueue.length > 0 || st.idleQueue.length > 0) {
        const item = st.hoverQueue.length > 0 ? st.hoverQueue.shift()! : st.idleQueue.shift()!;
        st.queuedSet.delete(item.chatId);
        if (!item.chatId || item.chatId === selectedChatIdRef.current) continue;
        const alreadyCached =
          item.chatType === 'topic'
            ? Boolean(imChatMemory.topicFeed(scopeAtCall, item.chatId))
            : Boolean(imChatMemory.thread(scopeAtCall, item.chatId));
        if (alreadyCached) continue;
        if (!prefetchBudgetRef.current.canRun(item.chatId)) continue;
        return item;
      }
      return null;
    };
    const next = takeNext();
    if (!next) return;
    st.running = true;
    prefetchBudgetRef.current.record(next.chatId);
    void (async () => {
      try {
        if (next.chatType === 'topic' && canTopicThreads && !topicThreadsUnsupported) {
          const res: OpResult = await runPluginOp(
            { action: 'im_threads', plugin_id: pluginId, entry_id: entryId, chat_id: next.chatId, limit: 20 },
            20_000,
          );
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || res.phase !== 'done') return;
          const parsed = parseImThreadsResult(res.data as PluginWorkbenchRpcResult | undefined);
          if (parsed.error) return;
          const seeded = seedInlineMediaFromMessages(
            scopeAtCall,
            next.chatId,
            parsed.threads.map((t) => t.rootMessage),
          );
          if (seeded.mediaSeeded) schedulePersistMediaMap();
          if (seeded.emojiSeeded) schedulePersistEmojiMap();
          if (!imChatMemory.topicFeed(scopeAtCall, next.chatId)) {
            const entry = {
              threads: parsed.threads,
              systemNotices: parsed.systemNotices,
              nextCursor: parsed.nextCursor,
              hasMore: parsed.hasMore,
              latestThreadPos: parsed.latestThreadPos,
            };
            imChatMemory.putTopicFeed(scopeAtCall, next.chatId, entry);
            void persistImTopicsToIdb(authAccount, app.key, next.chatId, entry);
          }
          return;
        }
        const res: OpResult = await runPluginOp(
          { action: 'im_messages', plugin_id: pluginId, entry_id: entryId, chat_id: next.chatId, limit: 30 },
          20_000,
        );
        if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || res.phase !== 'done') return;
        const parsed = parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined);
        if (parsed.error) return;
        const seeded = seedInlineMediaFromMessages(scopeAtCall, next.chatId, parsed.messages);
        if (seeded.mediaSeeded) schedulePersistMediaMap();
        if (seeded.emojiSeeded) schedulePersistEmojiMap();
        if (!imChatMemory.thread(scopeAtCall, next.chatId)) {
          const entry = {
            messages: parsed.messages,
            nextCursor: parsed.nextCursor,
            hasMore: parsed.hasMore,
            latestMsgId: parsed.latestMsgId,
          };
          imChatMemory.putThread(scopeAtCall, next.chatId, entry);
          void persistImThreadToIdb(authAccount, app.key, next.chatId, entry);
        }
      } finally {
        st.running = false;
        if (aliveRef.current && paneActiveRef.current && pageVisibleRef.current && (st.hoverQueue.length > 0 || st.idleQueue.length > 0)) {
          if (st.pumpTimer !== null) window.clearTimeout(st.pumpTimer);
          st.pumpTimer = window.setTimeout(() => {
            st.pumpTimer = null;
            pumpPrefetchRef.current();
          }, 80);
        }
      }
    })();
  }, [app.key, authAccount, canTopicThreads, entryId, pluginId, runPluginOp, schedulePersistEmojiMap, schedulePersistMediaMap, topicThreadsUnsupported]);
  pumpPrefetchRef.current = pumpPrefetch;

  const prefetchChat = useCallback((chatId: string, chatType: ImChatSummary['chatType'] = 'group'): void => {
    if (!chatId || !paneActiveRef.current || !pageVisibleRef.current) return;
    if (chatId === selectedChatIdRef.current) return;
    const scopeAtCall = activeScopeRef.current;
    const cached =
      chatType === 'topic'
        ? Boolean(imChatMemory.topicFeed(scopeAtCall, chatId))
        : Boolean(imChatMemory.thread(scopeAtCall, chatId));
    if (cached || !prefetchBudgetRef.current.canRun(chatId)) return;
    const st = prefetchStateRef.current;
    if (!st.queuedSet.has(chatId)) {
      st.queuedSet.add(chatId);
      st.hoverQueue.unshift({ chatId, chatType });
      if (st.hoverQueue.length > 6) {
        const dropped = st.hoverQueue.pop();
        if (dropped) st.queuedSet.delete(dropped.chatId);
      }
    }
    pumpPrefetchRef.current();
  }, []);

  // 空闲预取前 8–12 个置顶或活跃会话最新一页（隐藏或失活时清空排队）
  useEffect(() => {
    const st = prefetchStateRef.current;
    if (!paneActive || !pageVisible) {
      st.hoverQueue = [];
      st.idleQueue = [];
      st.queuedSet.clear();
      return undefined;
    }
    if (chatsLoading || (!chats.length && !pinned.length)) return undefined;
    const scopeAtCall = cacheScope;
    const enqueueIdle = (): void => {
      if (!aliveRef.current || !paneActiveRef.current || !pageVisibleRef.current || activeScopeRef.current !== scopeAtCall) return;
      const candidates = pickImPrefetchCandidates(pinnedRef.current, chatsRef.current, {
        selectedChatId: selectedChatIdRef.current,
        limit: IM_IDLE_PREFETCH_LIMIT,
        hasCached: (cid, ctype) =>
          ctype === 'topic' ? Boolean(imChatMemory.topicFeed(scopeAtCall, cid)) : Boolean(imChatMemory.thread(scopeAtCall, cid)),
      });
      for (const c of candidates) {
        if (st.queuedSet.has(c.chatId) || !prefetchBudgetRef.current.canRun(c.chatId)) continue;
        st.queuedSet.add(c.chatId);
        st.idleQueue.push(c);
      }
      pumpPrefetchRef.current();
    };
    const w = window as unknown as {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof w.requestIdleCallback === 'function') {
      st.idleIsRic = true;
      st.idleHandle = w.requestIdleCallback(enqueueIdle, { timeout: 1600 });
    } else {
      st.idleIsRic = false;
      st.idleHandle = window.setTimeout(enqueueIdle, 1200);
    }
    return () => {
      if (st.idleHandle !== null) {
        if (st.idleIsRic && typeof w.cancelIdleCallback === 'function') w.cancelIdleCallback(st.idleHandle);
        else window.clearTimeout(st.idleHandle);
        st.idleHandle = null;
      }
    };
  }, [cacheScope, chats.length, chatsLoading, pageVisible, paneActive, pinned.length]);

  const enqueueSend = useCallback(
    (
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
      replyOverride?: { replyTo: ImReplyRef | null; replyInThread: boolean },
      format?: PluginImSendFormat,
    ): Promise<{
      outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
      keepDraft: boolean;
    }> => {
      const text: string = rawText.trim();
      const sendFiles: SayFile[] = Array.isArray(rawFiles) ? rawFiles.filter(Boolean) : [];
      if (!text && !sendFiles.length) return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });
      const initialChatId: string = selectedChatId || draftDm?.chatId || '';
      if (initialChatId && restoredChatNoMarkReadRef.current === initialChatId) {
        acknowledgeActiveChatRead();
      }
      const draftContactId: string = !initialChatId ? (draftDm?.draftTarget?.contact_id ?? '') : '';
      const draftTarget = !initialChatId ? draftDm?.draftTarget : undefined;
      if (!initialChatId && !draftTarget) return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });

      const activeReply: ImReplyRef | null = replyOverride ? replyOverride.replyTo : replyTo;
      const activeReplyInThread: boolean = replyOverride ? replyOverride.replyInThread : replyInThread;
      const draftSnapshot: ImOpenDmDraft | null = draftDm;
      const scopeAtCall: string = activeScopeRef.current;
      const clientMsgId: string = createClientMsgId();
      const mentions: PluginImMention[] = pruneUnusedMentions(text, rawMentions);
      const optimisticId = `local_${clientMsgId}`;
      let cachedSelf = imChatMemory.selfProfile(scopeAtCall);
      if (!cachedSelf?.avatarKey) {
        const allThreads = imChatMemory.allThreads(scopeAtCall);
        if (allThreads) {
          for (const entry of allThreads.values()) {
            const candidate = resolveOptimisticSelfSender(entry.messages, cachedSelf);
            if (candidate.avatarKey) {
              cachedSelf = { id: candidate.id, name: candidate.name, avatarKey: candidate.avatarKey };
              imChatMemory.putSelfProfile(scopeAtCall, cachedSelf);
              break;
            }
          }
        }
      }
      const optimisticSender = resolveOptimisticSelfSender(messagesRef.current, cachedSelf);
      const optimisticAtts: ImAttachment[] = sendFiles.map((f: SayFile) => ({
        kind: f.mime.startsWith('image/') ? 'image' : 'file',
        name: f.name,
        sizeBytes: f.size,
        mime: f.mime,
        summary: f.mime.startsWith('image/') ? '[图片]' : f.name,
      }));
      const optimistic: ImMessage = {
        msgId: optimisticId,
        sender: optimisticSender,
        msgType: sendFiles.length && !text ? (optimisticAtts.every((a) => a.kind === 'image') ? 'image' : 'file') : 'text',
        text,
        mentions,
        ...(activeReply ? { replyTo: activeReply } : {}),
        threadId: '',
        attachments: optimisticAtts,
        ...(sendFiles.length ? { localFiles: [...sendFiles] } : {}),
        createdAt: Math.floor(Date.now() / 1000),
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发送中',
        ...(format === 'markdown' ? { localFormat: 'markdown' as const } : {}),
      };

      setSendingCount((n: number) => n + 1);
      if (anchorModeRef.current && initialChatId) {
        // 历史锚点视图下发消息：先退回最新消息流再挂乐观气泡，避免贴在旧历史切片尾部
        anchorModeRef.current = false;
        setAnchorMode(false);
        setNewSinceAnchor(0);
        setAnchorMsgId('');
        atBottomRef.current = true;
        const cachedLatest = imChatMemory.thread(scopeAtCall, initialChatId);
        if (cachedLatest) {
          latestMsgIdRef.current = cachedLatest.latestMsgId;
          setMessagesNextCursor(cachedLatest.nextCursor);
          setMessagesHasMore(cachedLatest.hasMore);
          setMessages([...cachedLatest.messages, optimistic]);
        } else {
          setMessages([optimistic]);
        }
      } else {
        setMessages((prev: ImMessage[]) => [...prev, optimistic]);
      }
      if (!replyOverride) {
        setReplyTo(null);
        setReplyInThread(false);
      }

      const updateBubble = (targetChat: string, updater: (m: ImMessage) => ImMessage): void => {
        if (activeScopeRef.current === scopeAtCall && (selectedChatIdRef.current === targetChat || (!targetChat && !selectedChatIdRef.current))) {
          setMessages((prev: ImMessage[]) => prev.map((m: ImMessage) => (m.msgId === optimisticId ? updater(m) : m)));
        }
        if (targetChat) {
          const cached = imChatMemory.thread(scopeAtCall, targetChat);
          if (cached && cached.messages.some((m) => m.msgId === optimisticId)) {
            imChatMemory.putThread(scopeAtCall, targetChat, {
              ...cached,
              messages: cached.messages.map((m) => (m.msgId === optimisticId ? updater(m) : m)),
            });
          }
        }
      };

      const queueKey = initialChatId || `draft:${draftContactId}`;
      const prevTask: Promise<void> = sendQueuesRef.current.get(queueKey) ?? Promise.resolve();
      let resolveOutcome!: (v: { outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }) => void;
      const resultPromise = new Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }>((resolve) => {
        resolveOutcome = resolve;
      });

      const runOne = prevTask.catch(() => undefined).then(async () => {
        try {
          const resolvedChatId = initialChatId || (draftContactId ? resolvedDraftChatsRef.current.get(draftContactId) ?? '' : '');
          const sendFormat: PluginImSendFormat | undefined = canSendMarkdown && format === 'markdown' ? 'markdown' : undefined;
          const payload: PluginOpPayload =
            activeReply && resolvedChatId
              ? {
                  action: 'im_reply',
                  plugin_id: pluginId,
                  entry_id: entryId,
                  client_msg_id: clientMsgId,
                  chat_id: resolvedChatId,
                  reply_to_msg_id: activeReply.msgId,
                  in_thread: activeReplyInThread,
                  text,
                  ...(sendFormat ? { format: sendFormat } : {}),
                  ...(mentions.length ? { mentions } : {}),
                  ...(sendFiles.length ? { files: sendFiles } : {}),
                }
              : {
                  action: 'im_send',
                  plugin_id: pluginId,
                  entry_id: entryId,
                  client_msg_id: clientMsgId,
                  ...(resolvedChatId ? { chat_id: resolvedChatId } : {}),
                  ...(!resolvedChatId && draftTarget ? { target: draftTarget } : {}),
                  text,
                  ...(sendFormat ? { format: sendFormat } : {}),
                  ...(mentions.length ? { mentions } : {}),
                  ...(sendFiles.length ? { files: sendFiles } : {}),
                };

          const res: OpResult = await runPluginOp(payload, sendFiles.length ? 95_000 : 20_000);
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) {
            resolveOutcome({ outcome: 'UNCERTAIN', keepDraft: false });
            return;
          }

          const parsed = parseImSendResult(
            res.data as PluginImSendResult | undefined,
            res.phase,
            res.message,
          );

          if (parsed.outcome === 'SENT') {
            const effectiveChatId = resolvedChatId || parsed.chatId;
            if (!resolvedChatId && parsed.chatId && draftContactId) {
              resolvedDraftChatsRef.current.set(draftContactId, parsed.chatId);
            }
            const lastReturnedId: string = parsed.msgIds?.length ? parsed.msgIds[parsed.msgIds.length - 1] : parsed.msgId;
            if (lastReturnedId && selectedChatIdRef.current === effectiveChatId) {
              latestMsgIdRef.current = lastReturnedId;
            }
            const selfHint = imChatMemory.selfProfile(scopeAtCall);
            if (parsed.message?.sender.isSelf && (parsed.message.sender.avatarKey || (parsed.message.sender.name && parsed.message.sender.name !== '我'))) {
              imChatMemory.putSelfProfile(scopeAtCall, {
                id: parsed.message.sender.id,
                name: parsed.message.sender.name,
                avatarKey: parsed.message.sender.avatarKey,
              });
            }

            updateBubble(resolvedChatId, (m: ImMessage) => finalizeSentMessage(m, parsed, selfHint));

            // 新建私聊发出首条后平滑切入正式会话
            if (!resolvedChatId && parsed.chatId && draftSnapshot) {
              const createdChat: ImChatSummary = parsed.chatSummary ?? {
                chatId: parsed.chatId,
                chatType: 'dm',
                title: draftSnapshot.title,
                subtitle: draftSnapshot.subtitle,
                avatarFallback: draftSnapshot.title ? Array.from(draftSnapshot.title)[0] ?? '?' : '?',
                avatarKey: '',
                mention: 'none',
                lastSenderName: '',
                peerId: draftSnapshot.draftTarget?.contact_id ?? '',
                peerKind: 'user',
                muted: false,
                external: false,
                unreadHint: 'none',
                unreadCount: 0,
                lastSnippet: text || imAttachmentSummaryText(sendFiles),
                lastTs: Math.floor(Date.now() / 1000),
                dirty: false,
                openUrl: draftSnapshot.openUrl,
              };
              setDraftDm(null);
              setExtraSelectedChat(createdChat);
              setSelectedChatId(parsed.chatId);
              setChats((prev: ImChatSummary[]) => applySentChatSummary(prev, createdChat));
            } else if (parsed.chatSummary) {
              const summary = parsed.chatSummary;
              setChats((prev: ImChatSummary[]) => {
                const next = applySentChatSummary(prev, summary);
                const cached = imChatMemory.list(scopeAtCall, viewRef.current);
                if (cached) {
                  const updatedCache = { ...cached, chats: next };
                  imChatMemory.putList(scopeAtCall, viewRef.current, updatedCache);
                  if (viewRef.current === 'all') void persistImListToIdb(authAccount, app.key, 'all', updatedCache);
                }
                return next;
              });
            } else {
              void fetchChatList({ silent: true });
            }

            // 回执已携带完整标准化消息时原地认领完毕，不再补拉整页消息；老插件未带 message 且含附件时回落补拉
            if (!parsed.message && sendFiles.length && effectiveChatId) {
              void fetchMessages(effectiveChatId, 'refresh');
            }
            resolveOutcome({ outcome: 'SENT', keepDraft: false });
            return;
          }

          if (parsed.error) handleRpcError(parsed.error);

          if (parsed.outcome === 'NOT_SENT') {
            updateBubble(resolvedChatId, (m: ImMessage) => ({
              ...m,
              localStatus: 'not_sent',
              retryable: parsed.retryable,
              statusNote: `未发出：${parsed.error?.errorText || '请求被拒绝'}`,
            }));
            resolveOutcome({ outcome: 'NOT_SENT', keepDraft: false });
            return;
          }

          // UNCERTAIN：严禁自动重发，保持气泡核对入口
          updateBubble(resolvedChatId, (m: ImMessage) => ({
            ...m,
            localStatus: 'uncertain',
            retryable: false,
            statusNote: parsed.error?.errorText || '不确定发出去没有，等几秒看消息有没有出现，别急着重发',
          }));
          resolveOutcome({ outcome: 'UNCERTAIN', keepDraft: false });
        } finally {
          if (aliveRef.current) {
            setSendingCount((n: number) => Math.max(0, n - 1));
          }
          if (sendQueuesRef.current.get(queueKey) === runOne) {
            sendQueuesRef.current.delete(queueKey);
          }
        }
      });

      sendQueuesRef.current.set(queueKey, runOne);
      return resultPromise;
    },
    [app.key, authAccount, canSendMarkdown, draftDm, entryId, fetchChatList, fetchMessages, handleRpcError, pluginId, replyInThread, replyTo, runPluginOp, selectedChatId],
  );

  const sendMessage = useCallback(
    (
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
      format?: PluginImSendFormat,
    ): Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }> =>
      enqueueSend(rawText, rawMentions, rawFiles, undefined, format),
    [enqueueSend],
  );

  const dismissLocalMessage = useCallback((msgId: string): void => {
    setMessages((prev: ImMessage[]) => prev.filter((m: ImMessage) => !(m.msgId === msgId && m.localStatus)));
  }, []);

  const retryFailedMessage = useCallback(
    async (msgId: string): Promise<void> => {
      const target = messages.find((m: ImMessage) => m.msgId === msgId && m.localStatus === 'not_sent');
      if (!target) return;
      setMessages((prev: ImMessage[]) => prev.filter((m: ImMessage) => m.msgId !== msgId));
      await enqueueSend(target.text, target.mentions, target.localFiles, {
        replyTo: target.replyTo ?? null,
        replyInThread: false,
      }, target.localFormat);
    },
    [enqueueSend, messages],
  );

  const downloadMediaFile = useCallback(
    async (
      chatId: string,
      msgId: string,
      att: { resourceKey?: string; name?: string },
    ): Promise<{ ok: boolean; reason?: string }> => {
      if (!att.resourceKey) return { ok: false, reason: '缺少文件标识，请到原应用查看' };
      const res: OpResult = await runUserOp(
        {
          action: 'im_media',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msgId,
          resource_key: att.resourceKey,
          kind: 'file',
        },
        65_000,
      );
      if (res.phase !== 'done') return { ok: false, reason: res.message || '文件下载失败' };
      const parsed = parseImMediaFileResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (!parsed.file) {
        if (parsed.error) handleRpcError(parsed.error);
        return { ok: false, reason: parsed.error?.errorText || '文件下载失败' };
      }
      try {
        const blob: Blob = await downloadUploadFile(parsed.file.fileId);
        const url: string = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = parsed.file.name || att.name || 'download';
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
        return { ok: true };
      } catch {
        return { ok: false, reason: '浏览器拉取文件失败，请重试' };
      }
    },
    [entryId, handleRpcError, pluginId, runUserOp],
  );

  const bumpMediaPriority = useCallback(
    (
      chatId: string,
      msgId: string,
      resourceKey: string,
      priority: ImMediaPriority,
      variant?: ImMediaVariant,
    ): void => {
      if (!resourceKey) return;
      const key = mediaKey(cacheScope, chatId, msgId, resourceKey, variant);
      mediaSchedulerRef.current.bumpPriority(key, priority);
    },
    [cacheScope],
  );

  const fetchMedia = useCallback(
    (
      chatId: string,
      msgId: string,
      att: ImAttachment,
      opts: { variant?: ImMediaVariant; staleImageId?: string; priority?: ImMediaPriority; force?: boolean; pinned?: boolean } = {},
    ): Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }> => {
      const effectiveVariant: ImMediaVariant = opts.variant ?? 'thumb';
      const staleImageId: string = opts.staleImageId?.trim() ?? '';
      const priority: ImMediaPriority =
        opts.priority ?? (effectiveVariant === 'full' ? IM_MEDIA_PRIO.LIGHTBOX : IM_MEDIA_PRIO.NEAR);
      const key: string = mediaKey(cacheScope, chatId, msgId, att.resourceKey ?? '', effectiveVariant);
      if (!opts.force) {
        const hit: ImMediaImage | undefined = imChatMemory.image(key);
        if (hit) return Promise.resolve({ image: hit });
      }
      const going = mediaInflightRef.current.get(key);
      if (going) {
        mediaSchedulerRef.current.bumpPriority(key, priority);
        return going;
      }
      const scopeAtCall = activeScopeRef.current;
      const pinned = Boolean(opts.pinned ?? effectiveVariant === 'full');
      const task = (async (): Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }> => {
        try {
          for (let attempt = 0; attempt < 2; attempt += 1) {
            if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return { cancelled: true };
            if (!pinned && selectedChatIdRef.current !== chatId) return { cancelled: true };
            const lease = await mediaSchedulerRef.current.acquire({
              key,
              chatId,
              scope: scopeAtCall,
              priority,
              pinned,
            });
            if (!lease.acquired) return { cancelled: true };
            if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || (!pinned && selectedChatIdRef.current !== chatId)) {
              lease.release();
              return { cancelled: true };
            }
            let waitSec = 0;
            let rateLimited = false;
            try {
              const sendV91 = !mediaVariantUnsupportedRef.current && supportsImMediaVariant(webContractRef.current);
              const makePayload = (allowV91: boolean): PluginOpPayload =>
                buildImMediaPayload({
                  pluginId,
                  entryId,
                  chatId,
                  msgId,
                  resourceKey: att.resourceKey ?? '',
                  kind: att.kind === 'sticker' ? 'sticker' : 'image',
                  variant: effectiveVariant,
                  ...(staleImageId ? { staleImageId } : {}),
                  contract: allowV91 ? webContractRef.current : undefined,
                  variantUnsupported: !allowV91,
                });
              let res: OpResult = await runPluginOp(makePayload(sendV91), 40_000);
              let parsed = res.phase === 'done' ? parseImMediaResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
              if (sendV91) {
                const msg = (res.message || '').toLowerCase();
                const rejectV91 =
                  (res.phase === 'failed'
                    && (msg.includes('variant')
                      || msg.includes('stale_image_id')
                      || msg.includes('不合法')
                      || msg.includes('多余')
                      || msg.includes('不允许')
                      || msg.includes('unsupported')))
                  || parsed?.error?.errorCode === 'invalid_params'
                  || parsed?.error?.errorCode === 'unsupported';
                if (rejectV91 && aliveRef.current && activeScopeRef.current === scopeAtCall) {
                  mediaVariantUnsupportedRef.current = true;
                  res = await runPluginOp(makePayload(false), 40_000);
                  parsed = res.phase === 'done' ? parseImMediaResult(res.data as PluginWorkbenchRpcResult | undefined) : null;
                }
              }
              if (res.phase !== 'done' || !parsed) return { reason: res.message || '图片没取到' };
              if (parsed.image) {
                imChatMemory.putImage(key, parsed.image);
                schedulePersistMediaMap();
                return { image: parsed.image };
              }
              waitSec = parsed.error?.retryAfterSeconds ?? 0;
              rateLimited = parsed.error?.errorCode === 'rate_limited' && waitSec > 0;
              if (attempt > 0 || !rateLimited) {
                return { reason: parsed.error?.errorText || '图片没取到' };
              }
            } finally {
              // 限流等待前立即释放并发槽位，让其他图片先拉
              lease.release();
            }
            if (rateLimited && waitSec > 0) {
              await new Promise<void>((resolve) => window.setTimeout(resolve, Math.min(waitSec, 10) * 1000));
            }
          }
          return { reason: '图片没取到' };
        } finally {
          mediaInflightRef.current.delete(key);
        }
      })();
      mediaInflightRef.current.set(key, task);
      return task;
    },
    [cacheScope, entryId, pluginId, runPluginOp, schedulePersistMediaMap],
  );

  const recoverExpiredMedia = useCallback(
    async (
      chatId: string,
      msgId: string,
      att: ImAttachment,
      badImageId: string,
      variant?: ImMediaVariant,
      opts?: { bypassGuard?: boolean },
    ): Promise<{ image?: ImMediaImage; reason?: string; skipped?: boolean }> => {
      if (!att.resourceKey || !badImageId) return { skipped: true };
      const effectiveVariant: ImMediaVariant = variant ?? 'thumb';
      const guardKey = `${cacheScope}\n${chatId}\n${msgId}\n${att.resourceKey}\n${effectiveVariant}\n${badImageId}`;
      if (!opts?.bypassGuard) {
        const now = Date.now();
        const prevAt = mediaRecoveryGuardRef.current.get(guardKey) ?? 0;
        if (now - prevAt < 10 * 60 * 1000) {
          return { skipped: true };
        }
        mediaRecoveryGuardRef.current.set(guardKey, now);
        if (mediaRecoveryGuardRef.current.size > 200) {
          const oldest = mediaRecoveryGuardRef.current.keys().next().value;
          if (oldest !== undefined) mediaRecoveryGuardRef.current.delete(oldest);
        }
      }
      const key = mediaKey(cacheScope, chatId, msgId, att.resourceKey, effectiveVariant);
      imChatMemory.deleteImage(key);
      if (effectiveVariant === 'thumb') {
        imChatMemory.deleteImage(mediaKey(cacheScope, chatId, msgId, att.resourceKey));
      }
      invalidateImBlob(badImageId);
      schedulePersistMediaMap();
      const res = await fetchMedia(chatId, msgId, att, {
        variant: effectiveVariant,
        staleImageId: badImageId,
        force: true,
        priority: effectiveVariant === 'full' ? IM_MEDIA_PRIO.LIGHTBOX : IM_MEDIA_PRIO.VIEWPORT,
        pinned: effectiveVariant === 'full',
      });
      if (res.image?.id) {
        invalidateImBlob(res.image.id);
      }
      return res;
    },
    [cacheScope, fetchMedia, schedulePersistMediaMap],
  );

  const createTopic = useCallback(
    (
      rawTitle: string,
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
      format?: PluginImSendFormat,
    ): Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }> => {
      const chatId: string = selectedChatIdRef.current;
      const topicTitle: string = rawTitle.trim().slice(0, 200);
      const text: string = rawText.trim();
      const sendFiles: SayFile[] = Array.isArray(rawFiles) ? rawFiles.filter(Boolean) : [];
      if (!chatId || (!topicTitle && !text && !sendFiles.length)) {
        return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });
      }
      const scopeAtCall: string = activeScopeRef.current;
      const clientMsgId: string = createClientMsgId();
      const mentions: PluginImMention[] = pruneUnusedMentions(text, rawMentions);
      const tempId = `local_topic_${clientMsgId}`;
      const nowSec = Math.floor(Date.now() / 1000);
      const optimisticAtts: ImAttachment[] = sendFiles.map((f: SayFile) => ({
        kind: f.mime.startsWith('image/') ? 'image' : 'file',
        name: f.name,
        sizeBytes: f.size,
        mime: f.mime,
        summary: f.mime.startsWith('image/') ? '[图片]' : f.name,
      }));
      const optimisticRoot: ImMessage = {
        msgId: `local_${clientMsgId}`,
        sender: resolveOptimisticSelfSender(messagesRef.current, imChatMemory.selfProfile(scopeAtCall)),
        msgType: sendFiles.length && !text && !topicTitle ? 'image' : 'text',
        text: text || topicTitle,
        mentions,
        threadId: tempId,
        attachments: optimisticAtts,
        ...(sendFiles.length ? { localFiles: [...sendFiles] } : {}),
        createdAt: nowSec,
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发布中',
      };
      const optimisticThread: ImThreadSummary = {
        threadId: tempId,
        threadPos: latestThreadPosRef.current + 1,
        rootMsgId: optimisticRoot.msgId,
        topicTitle,
        replyCount: 0,
        lastMsgPos: 0,
        latestReplyTs: nowSec,
        rankTs: nowSec,
        rootMessage: optimisticRoot,
        previewReplies: [],
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发布中',
        ...(sendFiles.length ? { localFiles: [...sendFiles] } : {}),
        ...(format === 'markdown' ? { localFormat: 'markdown' as const } : {}),
      };

      setSendingCount((n) => n + 1);
      setTopicThreads((prev) => [...prev, optimisticThread]);

      const updateTopicCard = (updater: (t: ImThreadSummary) => ImThreadSummary): void => {
        if (activeScopeRef.current === scopeAtCall && selectedChatIdRef.current === chatId) {
          setTopicThreads((prev) => prev.map((t) => (t.threadId === tempId ? updater(t) : t)));
        }
      };

      return (async () => {
        try {
          const sendFormat: PluginImSendFormat | undefined = canSendMarkdown && format === 'markdown' ? 'markdown' : undefined;
          const payload: PluginOpPayload = {
            action: 'im_send',
            plugin_id: pluginId,
            entry_id: entryId,
            client_msg_id: clientMsgId,
            chat_id: chatId,
            text,
            ...(sendFormat ? { format: sendFormat } : {}),
            ...(topicTitle ? { topic_title: topicTitle } : {}),
            ...(mentions.length ? { mentions } : {}),
            ...(sendFiles.length ? { files: sendFiles } : {}),
          };
          const res: OpResult = await runPluginOp(payload, sendFiles.length ? 95_000 : 20_000);
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) {
            return { outcome: 'UNCERTAIN' as const, keepDraft: false };
          }
          const parsed = parseImSendResult(res.data as PluginImSendResult | undefined, res.phase, res.message);
          if (parsed.outcome === 'SENT') {
            if (parsed.thread) {
              const echoed = parsed.thread;
              if (echoed.threadPos > latestThreadPosRef.current) latestThreadPosRef.current = echoed.threadPos;
              updateTopicCard(() => ({
                ...echoed,
                rootMessage: { ...echoed.rootMessage, sender: { ...echoed.rootMessage.sender, isSelf: true } },
              }));
            } else {
              const realThreadId = parsed.threadId || tempId;
              const realRootId = parsed.msgId || optimisticRoot.msgId;
              updateTopicCard((t) => ({
                ...t,
                threadId: realThreadId,
                rootMsgId: realRootId,
                localStatus: 'sent',
                statusNote: '已发布',
                rootMessage: parsed.message
                  ? { ...parsed.message, sender: { ...parsed.message.sender, isSelf: true }, threadId: realThreadId }
                  : { ...t.rootMessage, msgId: realRootId, threadId: realThreadId, localStatus: 'sent', statusNote: '已发布' },
              }));
            }
            if (parsed.chatSummary) {
              setChats((prev) => applySentChatSummary(prev, parsed.chatSummary!));
            } else {
              void fetchChatList({ silent: true });
            }
            return { outcome: 'SENT' as const, keepDraft: false };
          }
          if (parsed.error) handleRpcError(parsed.error);
          if (parsed.outcome === 'NOT_SENT') {
            updateTopicCard((t) => ({
              ...t,
              localStatus: 'not_sent',
              retryable: parsed.retryable,
              statusNote: `未发布：${parsed.error?.errorText || '请求被拒绝'}`,
            }));
            return { outcome: 'NOT_SENT' as const, keepDraft: false };
          }
          updateTopicCard((t) => ({
            ...t,
            localStatus: 'uncertain',
            retryable: false,
            statusNote: parsed.error?.errorText || '不确定发布成功没有，请先刷新核对',
          }));
          return { outcome: 'UNCERTAIN' as const, keepDraft: false };
        } finally {
          if (aliveRef.current) setSendingCount((n) => Math.max(0, n - 1));
        }
      })();
    },
    [canSendMarkdown, entryId, fetchChatList, handleRpcError, pluginId, runPluginOp],
  );

  const dismissLocalTopic = useCallback((threadId: string): void => {
    setTopicThreads((prev) => prev.filter((t) => !(t.threadId === threadId && t.localStatus)));
  }, []);

  const retryFailedTopic = useCallback(
    async (threadId: string): Promise<void> => {
      const target = topicThreads.find((t) => t.threadId === threadId && t.localStatus === 'not_sent');
      if (!target) return;
      setTopicThreads((prev) => prev.filter((t) => t.threadId !== threadId));
      await createTopic(target.topicTitle, target.rootMessage.text, target.rootMessage.mentions, target.localFiles, target.localFormat);
    },
    [createTopic, topicThreads],
  );

  const openTopicDrawer = useCallback(
    (target: ImOpenThreadTarget, previewReplies: readonly ImThreadPreviewReply[] = []): void => {
      const scopeAtCall: string = activeScopeRef.current;
      const matchedKeys: string[] = rawThreadActivityRef.current
        .filter((item: ImThreadActivity) => item.threadId === target.threadId || (Boolean(target.rootMsgId) && item.rootMsgId === target.rootMsgId))
        .map(threadActivityDismissKey);
      if (matchedKeys.length) {
        setDismissedActivityKeys((prev) => {
          if (matchedKeys.every((k) => prev.has(k))) return prev;
          const next = new Set(prev);
          for (const k of matchedKeys) next.add(k);
          return next;
        });
      }
      setDrawerThread(target);
      setDrawerError('');
      const cached = imChatMemory.threadDetail(scopeAtCall, target.threadId);
      if (cached) {
        drawerLatestPosRef.current = cached.latestThreadPos;
        setDrawerMessages(cached.messages);
        setDrawerReplyCount(Math.max(target.replyCount, cached.replyCount, cached.messages.length));
        setDrawerNextCursor(cached.nextCursor);
        setDrawerHasMore(cached.hasMore);
        setDrawerLoading(false);
        void fetchDrawerMessages(target, 'replace');
        return;
      }
      // 0ms 先用卡片预览回复立刻渲染，绝不白屏
      const seed = previewReplies.length ? previewRepliesToMessages(previewReplies, target.threadId) : [];
      drawerLatestPosRef.current = seed.reduce((mx, m) => Math.max(mx, m.threadPos ?? 0), 0);
      setDrawerMessages(seed);
      setDrawerReplyCount(Math.max(target.replyCount, seed.length));
      setDrawerNextCursor('');
      setDrawerHasMore(false);
      void fetchDrawerMessages(target, 'replace');
    },
    [fetchDrawerMessages],
  );
  openTopicDrawerRef.current = openTopicDrawer;

  const closeTopicDrawer = useCallback((): void => {
    setDrawerThread(null);
    setDrawerMessages([]);
    setDrawerReplyCount(0);
    setDrawerError('');
    setDrawerHasMore(false);
    setDrawerNextCursor('');
    drawerLatestPosRef.current = 0;
  }, []);

  const loadOlderDrawerMessages = useCallback(async (): Promise<void> => {
    const cur = drawerThreadRef.current;
    if (!cur || !drawerNextCursor || drawerLoadingOlder) return;
    await fetchDrawerMessages(cur, 'prepend', drawerNextCursor);
  }, [drawerLoadingOlder, drawerNextCursor, fetchDrawerMessages]);

  const refreshDrawer = useCallback(async (): Promise<void> => {
    const cur = drawerThreadRef.current;
    if (!cur) return;
    await fetchDrawerMessages(cur, 'replace');
  }, [fetchDrawerMessages]);

  const sendDrawerReply = useCallback(
    (
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
      syncToChat = false,
      format?: PluginImSendFormat,
    ): Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }> => {
      const target = drawerThreadRef.current;
      const text: string = rawText.trim();
      const sendFiles: SayFile[] = Array.isArray(rawFiles) ? rawFiles.filter(Boolean) : [];
      if (!target || (!text && !sendFiles.length)) {
        return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });
      }
      const scopeAtCall: string = activeScopeRef.current;
      const clientMsgId: string = createClientMsgId();
      const mentions: PluginImMention[] = pruneUnusedMentions(text, rawMentions);
      const optimisticId = `local_${clientMsgId}`;
      const nowSec = Math.floor(Date.now() / 1000);
      const optimisticAtts: ImAttachment[] = sendFiles.map((f: SayFile) => ({
        kind: f.mime.startsWith('image/') ? 'image' : 'file',
        name: f.name,
        sizeBytes: f.size,
        mime: f.mime,
        summary: f.mime.startsWith('image/') ? '[图片]' : f.name,
      }));
      const optimistic: ImMessage = {
        msgId: optimisticId,
        sender: resolveOptimisticSelfSender(messagesRef.current, imChatMemory.selfProfile(scopeAtCall)),
        msgType: sendFiles.length && !text ? (optimisticAtts.every((a) => a.kind === 'image') ? 'image' : 'file') : 'text',
        text,
        mentions,
        threadId: target.threadId,
        threadMsgType: 2,
        attachments: optimisticAtts,
        ...(sendFiles.length ? { localFiles: [...sendFiles] } : {}),
        createdAt: nowSec,
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发送中',
        ...(format === 'markdown' ? { localFormat: 'markdown' as const } : {}),
      };

      setDrawerSendingCount((n) => n + 1);
      setDrawerMessages((prev) => [...prev, optimistic]);

      const updateDrawerBubble = (updater: (m: ImMessage) => ImMessage): void => {
        if (activeScopeRef.current === scopeAtCall && drawerThreadRef.current?.threadId === target.threadId) {
          setDrawerMessages((prev) => prev.map((m) => (m.msgId === optimisticId ? updater(m) : m)));
        }
      };

      return (async () => {
        try {
          const sendFormat: PluginImSendFormat | undefined = canSendMarkdown && format === 'markdown' ? 'markdown' : undefined;
          const payload: PluginOpPayload = {
            action: 'im_reply',
            plugin_id: pluginId,
            entry_id: entryId,
            client_msg_id: clientMsgId,
            chat_id: target.chatId,
            reply_to_msg_id: target.rootMsgId || target.rootMessage.msgId,
            in_thread: target.isNormalGroupThread,
            thread_id: target.threadId,
            ...(target.isNormalGroupThread && syncToChat ? { sync_to_chat: true } : {}),
            text,
            ...(sendFormat ? { format: sendFormat } : {}),
            ...(mentions.length ? { mentions } : {}),
            ...(sendFiles.length ? { files: sendFiles } : {}),
          };
          const res: OpResult = await runPluginOp(payload, sendFiles.length ? 95_000 : 20_000);
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) {
            return { outcome: 'UNCERTAIN' as const, keepDraft: false };
          }
          const parsed = parseImSendResult(res.data as PluginImSendResult | undefined, res.phase, res.message);
          if (parsed.outcome === 'SENT') {
            const selfHint = imChatMemory.selfProfile(scopeAtCall);
            const finalMsg: ImMessage = finalizeSentMessage(optimistic, parsed, selfHint);
            updateDrawerBubble(() => finalMsg);
            setDrawerReplyCount((prev) => Math.max(prev + 1, parsed.replyCount ?? 0));
            // 同步更新话题群卡片上的回复数与最新 5 条预览
            setTopicThreads((prev) =>
              prev.map((t) => {
                if (t.threadId !== target.threadId) return t;
                const nextCount = Math.max(t.replyCount + 1, parsed.replyCount ?? 0);
                const newPreview: ImThreadPreviewReply = {
                  msgId: finalMsg.msgId,
                  threadPos: (t.lastMsgPos || 0) + 1,
                  sender: finalMsg.sender,
                  text: finalMsg.text || imAttachmentSummaryText(sendFiles),
                  msgType: finalMsg.msgType,
                  hasImage: sendFiles.some((f) => f.mime.startsWith('image/')),
                  createdAt: finalMsg.createdAt,
                };
                return {
                  ...t,
                  replyCount: nextCount,
                  lastMsgPos: (t.lastMsgPos || 0) + 1,
                  latestReplyTs: finalMsg.createdAt,
                  previewReplies: [...t.previewReplies.filter((r) => r.msgId !== newPreview.msgId), newPreview].slice(-5),
                };
              }),
            );
            // 同步更新普通群主气泡下方话题串回复数
            if (target.isNormalGroupThread) {
              setMessages((prev) =>
                prev.map((m) =>
                  m.msgId === target.rootMsgId || (m.threadId && m.threadId === target.threadId)
                    ? {
                        ...m,
                        threadMsgType: 1,
                        replyCount: Math.max((m.replyCount ?? 0) + 1, parsed.replyCount ?? 0),
                        latestReplyTs: finalMsg.createdAt,
                      }
                    : m,
                ),
              );
            }
            if (parsed.chatSummary) {
              setChats((prev) => applySentChatSummary(prev, parsed.chatSummary!));
            } else {
              void fetchChatList({ silent: true });
            }
            return { outcome: 'SENT' as const, keepDraft: false };
          }
          if (parsed.error) handleRpcError(parsed.error);
          if (parsed.outcome === 'NOT_SENT') {
            updateDrawerBubble((m) => ({
              ...m,
              localStatus: 'not_sent',
              retryable: parsed.retryable,
              statusNote: `未发出：${parsed.error?.errorText || '请求被拒绝'}`,
            }));
            return { outcome: 'NOT_SENT' as const, keepDraft: false };
          }
          updateDrawerBubble((m) => ({
            ...m,
            localStatus: 'uncertain',
            retryable: false,
            statusNote: parsed.error?.errorText || '不确定发出去没有，等几秒看消息有没有出现，别急着重发',
          }));
          return { outcome: 'UNCERTAIN' as const, keepDraft: false };
        } finally {
          if (aliveRef.current) setDrawerSendingCount((n) => Math.max(0, n - 1));
        }
      })();
    },
    [canSendMarkdown, entryId, fetchChatList, handleRpcError, pluginId, runPluginOp],
  );

  const dismissLocalDrawerMessage = useCallback((msgId: string): void => {
    setDrawerMessages((prev) => prev.filter((m) => !(m.msgId === msgId && m.localStatus)));
  }, []);

  const retryFailedDrawerMessage = useCallback(
    async (msgId: string): Promise<void> => {
      const target = drawerMessages.find((m) => m.msgId === msgId && m.localStatus === 'not_sent');
      if (!target) return;
      setDrawerMessages((prev) => prev.filter((m) => m.msgId !== msgId));
      await sendDrawerReply(target.text, target.mentions, target.localFiles, false, target.localFormat);
    },
    [drawerMessages, sendDrawerReply],
  );

  const visibleChats: ImChatSummary[] = useMemo(
    () => filterChatsLocal(chats, filter, searchQuery, sessionReadIds),
    [chats, filter, searchQuery, sessionReadIds],
  );

  const { unreadChatsCount, mentionChatsCount } = useMemo(() => {
    const allCached = imChatMemory.list(cacheScope, 'all');
    return computeImTabCounts({
      summary: listSummary,
      chats,
      pinned,
      allChats: allCached?.chats,
      allPinned: allCached?.pinned,
      localClearedUnmutedIds,
      localClearedMentionIds,
    });
  }, [cacheScope, chats, listSummary, localClearedMentionIds, localClearedUnmutedIds, pinned]);

  const setReadingAtBottom = useCallback((atBottom: boolean): void => {
    atBottomRef.current = atBottom;
  }, []);

  const loadOlderMessages = useCallback(async (): Promise<void> => {
    if (!selectedChatId || !messagesNextCursor || loadingOlder) return;
    await fetchMessages(selectedChatId, 'prepend', messagesNextCursor);
  }, [fetchMessages, loadingOlder, messagesNextCursor, selectedChatId]);

  const loadOlderTopics = useCallback(async (): Promise<void> => {
    if (!selectedChatId || !topicsNextCursor || topicsLoadingOlder) return;
    await fetchTopicThreads(selectedChatId, 'prepend', topicsNextCursor);
  }, [fetchTopicThreads, selectedChatId, topicsLoadingOlder, topicsNextCursor]);

  const refreshActiveChat = useCallback(async (): Promise<void> => {
    if (!selectedChatId) return;
    if (isTopicModeRef.current) await fetchTopicThreads(selectedChatId, 'replace');
    else await fetchMessages(selectedChatId, 'replace');
    if (drawerThreadRef.current) await fetchDrawerMessages(drawerThreadRef.current, 'replace');
  }, [fetchDrawerMessages, fetchMessages, fetchTopicThreads, selectedChatId]);

  const refreshChatList = useCallback(async (): Promise<void> => {
    chatsRevRef.current = '';
    setSessionReadIds(new Set());
    listRefreshCoalescerRef.current.markManual(Date.now());
    await fetchChatList({ silent: false, forceRefresh: true });
  }, [fetchChatList]);

  const loadMoreChats = useCallback(async (): Promise<void> => {
    if (!chatsNextCursor || chatsLoading) return;
    await fetchChatList({ silent: false, cursor: chatsNextCursor });
  }, [chatsLoading, chatsNextCursor, fetchChatList]);

  const fetchMergeForward = useCallback(
    async (
      chatId: string,
      msgId: string,
      opts: { force?: boolean } = {},
    ): Promise<{
      title: string;
      messages: ImMessage[];
      truncated: boolean;
      depthLimited: boolean;
      error: ImRpcErrorInfo | null;
    }> => {
      if (!canMergeForwardDetail) {
        return {
          title: '',
          messages: [],
          truncated: false,
          depthLimited: false,
          error: {
            errorCode: 'unsupported',
            errorText: '当前聊天插件暂不支持查看合并转发详情',
            missingScopes: [],
            reauthHint: '',
            isPermissionOrAuth: false,
          },
        };
      }
      const scopeAtCall: string = activeScopeRef.current;
      const cacheKey = `${scopeAtCall}\n${chatId}\n${msgId}`;
      if (!opts.force) {
        const hit = mergeForwardCacheRef.current.get(cacheKey);
        if (hit) {
          requestAvatars(hit.messages.map((m) => m.sender.avatarKey), { priority: true });
          requestEmojis(collectMessageEmojiKeys(hit.messages));
          return { ...hit, error: null };
        }
      }
      const res: OpResult = await runUserOp(
        {
          action: 'im_merge_forward',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msgId,
        },
        20_000,
      );
      if (res.phase !== 'done') {
        return {
          title: '',
          messages: [],
          truncated: false,
          depthLimited: false,
          error: {
            errorCode: res.phase === 'timeout' ? 'timeout' : 'rpc_error',
            errorText: res.message || '合并转发内容加载失败，请重试',
            missingScopes: [],
            reauthHint: '',
            isPermissionOrAuth: false,
          },
        };
      }
      const parsed = parseImMergeForwardResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        return parsed;
      }
      const seededMf = seedInlineMediaFromMessages(scopeAtCall, chatId, parsed.messages);
      if (seededMf.mediaSeeded) schedulePersistMediaMap();
      if (seededMf.emojiSeeded) schedulePersistEmojiMap();
      mergeForwardCacheRef.current.set(cacheKey, {
        title: parsed.title,
        messages: parsed.messages,
        truncated: parsed.truncated,
        depthLimited: parsed.depthLimited,
      });
      while (mergeForwardCacheRef.current.size > 40) {
        const oldest = mergeForwardCacheRef.current.keys().next().value;
        if (oldest === undefined) break;
        mergeForwardCacheRef.current.delete(oldest);
      }
      requestAvatars(parsed.messages.map((m) => m.sender.avatarKey), { priority: true });
      requestEmojis(collectMessageEmojiKeys(parsed.messages));
      return parsed;
    },
    [canMergeForwardDetail, entryId, handleRpcError, pluginId, requestAvatars, requestEmojis, runUserOp],
  );

  const fetchReadStateDetail = useCallback(
    async (
      chatId: string,
      msgId: string,
      cursor?: string,
    ): Promise<{
      readUsers: ImReadUser[];
      unreadUsers: ImReadUser[];
      hasReadUsers: boolean;
      hasUnreadUsers: boolean;
      nextCursor: string;
      hasMore: boolean;
      truncated: boolean;
      error: ImRpcErrorInfo | null;
    }> => {
      if (!canMessageReadState) {
        return {
          readUsers: [],
          unreadUsers: [],
          hasReadUsers: false,
          hasUnreadUsers: false,
          nextCursor: '',
          hasMore: false,
          truncated: false,
          error: {
            errorCode: 'unsupported',
            errorText: '当前聊天插件暂不支持查看已读成员',
            missingScopes: [],
            reauthHint: '',
            isPermissionOrAuth: false,
          },
        };
      }
      const res: OpResult = await runUserOp(
        {
          action: 'im_read_state',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          detail_msg_id: msgId,
          ...(cursor ? { cursor } : {}),
        },
        15_000,
      );
      if (res.phase !== 'done') {
        return {
          readUsers: [],
          unreadUsers: [],
          hasReadUsers: false,
          hasUnreadUsers: false,
          nextCursor: '',
          hasMore: false,
          truncated: false,
          error: {
            errorCode: res.phase === 'timeout' ? 'timeout' : 'rpc_error',
            errorText: res.message || '已读成员加载失败，请重试',
            missingScopes: [],
            reauthHint: '',
            isPermissionOrAuth: false,
          },
        };
      }
      const parsed = parseImReadStateResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
      } else {
        const avKeys = [...parsed.readUsers, ...parsed.unreadUsers]
          .slice(0, 24)
          .map((u: ImReadUser) => u.avatarKey)
          .filter(Boolean);
        if (avKeys.length) requestAvatars(avKeys, { priority: true });
      }
      return {
        readUsers: parsed.readUsers,
        unreadUsers: parsed.unreadUsers,
        hasReadUsers: parsed.hasReadUsers,
        hasUnreadUsers: parsed.hasUnreadUsers,
        nextCursor: parsed.nextCursor,
        hasMore: parsed.hasMore,
        truncated: parsed.truncated,
        error: parsed.error,
      };
    },
    [canMessageReadState, entryId, handleRpcError, pluginId, requestAvatars, runUserOp],
  );

  const searchForwardTargets = useCallback(
    async (rawQuery: string): Promise<ImChatSummary[]> => {
      const q: string = rawQuery.trim();
      if (!q) return [];
      const res: OpResult = await runUserOp(
        {
          action: 'im_search',
          plugin_id: pluginId,
          entry_id: entryId,
          query: q,
          limit: 20,
          include_bots: true,
          include_remote: true,
        },
        12_000,
      );
      if (res.phase !== 'done') return [];
      const parsed = parseImSearchResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) return [];
      const out: ImChatSummary[] = [...parsed.chats];
      const seen = new Set<string>(out.map((c) => c.chatId));
      const seenPeers = new Set<string>();
      for (const c of out) {
        if (c.chatType === 'dm') {
          if (c.peerId) seenPeers.add(c.peerId);
          if (c.peerOpenId) seenPeers.add(c.peerOpenId);
        }
      }
      for (const ct of parsed.contacts) {
        if (ct.existingChatId && seen.has(ct.existingChatId)) continue;
        if (!ct.existingChatId && ((ct.contactId && seenPeers.has(ct.contactId)) || (ct.openId && seenPeers.has(ct.openId)))) {
          continue;
        }
        const target = buildForwardTargetFromContact(ct);
        if (!target || seen.has(target.chatId)) continue;
        seen.add(target.chatId);
        if (ct.contactId) seenPeers.add(ct.contactId);
        if (ct.openId) seenPeers.add(ct.openId);
        out.push(target);
      }
      requestAvatars(out.map((c) => c.avatarKey), { priority: true });
      return out;
    },
    [entryId, pluginId, requestAvatars, runUserOp],
  );

  const forwardMessages = useCallback(
    async (opts: {
      chatId: string;
      msgIds: readonly string[];
      targetChatIds: readonly string[];
      mode: PluginImForwardMode;
      comment?: string;
    }): Promise<{
      outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
      sentCount?: number;
      failedCount?: number;
      errorText: string;
      errorCode: string;
    }> => {
      if (!canForwardMessage) {
        return {
          outcome: 'NOT_SENT',
          errorCode: 'unsupported',
          errorText: '当前聊天插件暂不支持转发消息',
        };
      }
      const msgIds: string[] = Array.from(new Set(opts.msgIds.map((id) => id.trim()).filter(Boolean))).slice(
        0,
        IM_FORWARD_MSGS_MAX,
      );
      const targetChatIds: string[] = Array.from(new Set(opts.targetChatIds.map((id) => id.trim()).filter(Boolean))).slice(
        0,
        IM_FORWARD_TARGETS_MAX,
      );
      if (!opts.chatId || !msgIds.length || !targetChatIds.length) {
        return {
          outcome: 'NOT_SENT',
          errorCode: 'invalid_args',
          errorText: '请至少选择 1 条消息和 1 个目标会话',
        };
      }
      const commentRaw: string = (opts.comment ?? '').trim();
      const comment: string = Array.from(commentRaw).slice(0, IM_FORWARD_COMMENT_MAX_CHARS).join('');
      const clientMsgId: string = createClientMsgId();
      const res: OpResult = await runUserOp(
        {
          action: 'im_forward',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: opts.chatId,
          msg_ids: msgIds,
          target_chat_ids: targetChatIds,
          mode: opts.mode,
          ...(comment ? { comment } : {}),
          client_msg_id: clientMsgId,
        },
        30_000,
      );
      const parsed = parseImSendResult(
        res.data as PluginImSendResult | undefined,
        res.phase === 'done' ? 'done' : res.phase === 'timeout' ? 'timeout' : 'failed',
        res.message,
      );
      if (parsed.error) handleRpcError(parsed.error);
      if (parsed.outcome === 'SENT') {
        if (parsed.chatSummary) {
          setChats((prev) => applySentChatSummary(prev, parsed.chatSummary as ImChatSummary));
        }
        if (targetChatIds.includes(selectedChatIdRef.current)) {
          void fetchMessages(selectedChatIdRef.current, 'append');
        }
      }
      return {
        outcome: parsed.outcome,
        ...(parsed.sentCount !== undefined ? { sentCount: parsed.sentCount } : {}),
        ...(parsed.failedCount !== undefined ? { failedCount: parsed.failedCount } : {}),
        errorCode: parsed.error?.errorCode || '',
        errorText: parsed.error
          ? formatImWriteError('forward', parsed.error.errorCode, parsed.error.errorText)
          : '',
      };
    },
    [canForwardMessage, entryId, fetchMessages, handleRpcError, pluginId, runUserOp],
  );

  const recallMessage = useCallback(
    async (
      chatId: string,
      msg: ImMessage,
    ): Promise<{ ok: boolean; uncertain: boolean; errorText: string; errorCode: string }> => {
      // 双重守卫：只允许撤回本人发出的消息，绝不对他人消息发出 RPC
      if (!canRecallOwnMessage || !msg.sender.isSelf || msg.deleted || msg.canRecall === false) {
        return {
          ok: false,
          uncertain: false,
          errorCode: 'not_own_message',
          errorText: '仅支持撤回自己发出的消息',
        };
      }
      const res: OpResult = await runUserOp(
        {
          action: 'im_recall',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msg.msgId,
        },
        20_000,
      );
      const parsed = parseImRecallResult(
        res.data as PluginWorkbenchRpcResult | undefined,
        res.phase === 'done' ? 'done' : res.phase === 'timeout' ? 'timeout' : 'failed',
        res.message,
      );
      if (parsed.ok) {
        setMessages((prev: ImMessage[]) => applyMessageRecalled(prev, msg.msgId));
        setDrawerMessages((prev: ImMessage[]) => applyMessageRecalled(prev, msg.msgId));
        return { ok: true, uncertain: false, errorCode: '', errorText: '' };
      }
      if (parsed.error && !parsed.uncertain) handleRpcError(parsed.error);
      return {
        ok: false,
        uncertain: parsed.uncertain,
        errorCode: parsed.error?.errorCode || (parsed.uncertain ? 'uncertain' : 'recall_failed'),
        errorText: parsed.error?.errorText || (parsed.uncertain ? '撤回结果不确定，请去原会话核对后再操作' : '消息未能撤回'),
      };
    },
    [canRecallOwnMessage, entryId, handleRpcError, pluginId, runUserOp],
  );

  const editMessage = useCallback(
    async (
      chatId: string,
      msg: ImMessage,
      nextText: string,
      mentions?: readonly PluginImMention[],
      format?: PluginImSendFormat,
    ): Promise<{ ok: boolean; uncertain: boolean; errorText: string; errorCode: string }> => {
      // 双重守卫：只允许编辑本人发出的消息，绝不对他人消息发出 RPC
      if (!canEditOwnMessage || !msg.sender.isSelf || msg.deleted || msg.canEdit === false) {
        return {
          ok: false,
          uncertain: false,
          errorCode: 'not_own_message',
          errorText: '仅支持编辑自己发出的消息',
        };
      }
      const trimmed: string = nextText.trim();
      if (!trimmed) {
        return { ok: false, uncertain: false, errorCode: 'empty_text', errorText: '消息正文不能为空' };
      }
      if (utf8ByteLength(trimmed) > IM_EDIT_TEXT_MAX_BYTES) {
        return { ok: false, uncertain: false, errorCode: 'too_large', errorText: '编辑后的正文超过 12 KB 上限' };
      }
      const keptMentions: PluginImMention[] = pruneUnusedMentions(trimmed, mentions ?? msg.mentions);
      const sendFormat: PluginImSendFormat | undefined = canSendMarkdown && format === 'markdown' ? 'markdown' : undefined;
      const res: OpResult = await runUserOp(
        {
          action: 'im_edit',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msg.msgId,
          text: trimmed,
          ...(sendFormat ? { format: sendFormat } : {}),
          ...(keptMentions.length ? { mentions: keptMentions } : {}),
        },
        20_000,
      );
      const parsed = parseImEditResult(
        res.data as PluginWorkbenchRpcResult | undefined,
        res.phase === 'done' ? 'done' : res.phase === 'timeout' ? 'timeout' : 'failed',
        res.message,
      );
      if (parsed.ok) {
        setMessages((prev: ImMessage[]) => applyMessageEdited(prev, msg.msgId, trimmed, keptMentions, parsed.message));
        setDrawerMessages((prev: ImMessage[]) => applyMessageEdited(prev, msg.msgId, trimmed, keptMentions, parsed.message));
        return { ok: true, uncertain: false, errorCode: '', errorText: '' };
      }
      if (parsed.error && !parsed.uncertain) handleRpcError(parsed.error);
      return {
        ok: false,
        uncertain: parsed.uncertain,
        errorCode: parsed.error?.errorCode || (parsed.uncertain ? 'uncertain' : 'edit_failed'),
        errorText: parsed.error?.errorText || (parsed.uncertain ? '编辑结果不确定，请去原会话核对后再操作' : '消息未能编辑'),
      };
    },
    [canEditOwnMessage, canSendMarkdown, entryId, handleRpcError, pluginId, runUserOp],
  );

  // 链接自动标题与预览卡：只懒拉当前可见会话与抽屉里的裸链接（最多 50 条合批，10 分钟 TTL，绝不后台扫库）
  useEffect(() => {
    if (!canLinkPreview || !paneActive || !selectedChatId || linkPreviewOffRef.current) return undefined;
    const chatIdAtCall = selectedChatId;
    const scopeAtCall = activeScopeRef.current;
    const timer = window.setTimeout(() => {
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatIdAtCall) return;
      const now = Date.now();
      const ttlMs = 10 * 60 * 1000;
      const resolved = new Set<string>();
      for (const [u, entry] of linkPreviewCacheRef.current.entries()) {
        if (now - entry.savedAt < ttlMs) resolved.add(u);
      }
      for (const u of linkPreviewInFlightRef.current) resolved.add(u);
      const pool: ImMessage[] = [
        ...messagesRef.current,
        ...(drawerThreadRef.current ? [drawerThreadRef.current.rootMessage] : []),
        ...drawerMessages,
      ];
      const items = extractBareUrlsFromMessages(pool, resolved, 50);
      if (!items.length) return;
      items.forEach((it) => linkPreviewInFlightRef.current.add(it.url));
      void runPluginOp(
        {
          action: 'im_link_preview',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatIdAtCall,
          items,
        },
        20_000,
      ).then((res: OpResult) => {
        items.forEach((it) => linkPreviewInFlightRef.current.delete(it.url));
        if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return;
        if (res.phase !== 'done') return;
        const parsed = parseImLinkPreviewResult(res.data as PluginWorkbenchRpcResult | undefined);
        if (parsed.error) {
          if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
            linkPreviewOffRef.current = true;
          }
          return;
        }
        const ts = Date.now();
        let changed = false;
        const hitUrls = new Set<string>();
        for (const p of parsed.previews) {
          hitUrls.add(p.url);
          linkPreviewCacheRef.current.set(p.url, { card: p.card, savedAt: ts });
          changed = true;
        }
        for (const mUrl of parsed.missing) {
          if (!hitUrls.has(mUrl)) linkPreviewCacheRef.current.set(mUrl, { card: null, savedAt: ts });
        }
        for (const it of items) {
          if (!hitUrls.has(it.url) && !linkPreviewCacheRef.current.has(it.url)) {
            linkPreviewCacheRef.current.set(it.url, { card: null, savedAt: ts });
          }
        }
        if (changed) {
          const next = new Map<string, ImSummaryCard>();
          for (const [u, entry] of linkPreviewCacheRef.current.entries()) {
            if (entry.card && ts - entry.savedAt < ttlMs) next.set(u, entry.card);
          }
          setLinkPreviews(next);
        }
      });
    }, 260);
    return () => window.clearTimeout(timer);
  }, [canLinkPreview, drawerMessages, entryId, messages, paneActive, pluginId, runPluginOp, selectedChatId]);

  // 官方小表情目录（im_emoji_catalog，按 scope 缓存一次，未声明能力或不支持安全降级）
  const ensureEmojiCatalogLoaded = useCallback(
    async (opts: { force?: boolean } = {}): Promise<void> => {
      if (!canEmojiCatalog || emojiCatalogOffRef.current) return;
      const scopeAtCall = activeScopeRef.current;
      if (!opts.force && emojiCatalogLoadedScopeRef.current === scopeAtCall && emojiCatalog.length > 0) return;
      setEmojiCatalogLoading(true);
      setEmojiCatalogError('');
      const res: OpResult = await runUserOp(
        { action: 'im_emoji_catalog', plugin_id: pluginId, entry_id: entryId },
        15_000,
      );
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return;
      setEmojiCatalogLoading(false);
      if (res.phase !== 'done') {
        setEmojiCatalogError(res.message || '表情目录没取到');
        return;
      }
      const parsed = parseImEmojiCatalogResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          emojiCatalogOffRef.current = true;
          setEmojiCatalog([]);
          return;
        }
        handleRpcError(parsed.error);
        setEmojiCatalogError(parsed.error.errorText || '表情目录没取到');
        return;
      }
      emojiCatalogLoadedScopeRef.current = scopeAtCall;
      setEmojiCatalog(parsed.groups);
    },
    [canEmojiCatalog, emojiCatalog.length, entryId, handleRpcError, pluginId, runUserOp],
  );

  // 拉取可内联播放的语音/视频（im_media kind='audio'|'media'）
  const resolvePlayableMedia = useCallback(
    async (
      chatId: string,
      msgId: string,
      att: ImAttachment,
      kind: 'audio' | 'media',
    ): Promise<{ file?: ImMediaFile; reason?: string }> => {
      if (!att.resourceKey) return { reason: '缺少媒体标识，请到原应用查看' };
      const cacheKey = `${activeScopeRef.current}\n${chatId}\n${msgId}\n${att.resourceKey}\n${kind}`;
      const hit = playableMediaCacheRef.current.get(cacheKey);
      if (hit) return { file: hit };
      const res: OpResult = await runUserOp(
        {
          action: 'im_media',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msgId,
          resource_key: att.resourceKey,
          kind,
        },
        65_000,
      );
      if (res.phase !== 'done') return { reason: res.message || '媒体没取到' };
      const parsed = parseImMediaFileResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (!parsed.file) {
        if (parsed.error) handleRpcError(parsed.error);
        return { reason: parsed.error?.errorText || '媒体没取到' };
      }
      playableMediaCacheRef.current.set(cacheKey, parsed.file);
      return { file: parsed.file };
    },
    [entryId, handleRpcError, pluginId, runUserOp],
  );

  const fetchVideoCover = useCallback(
    async (chatId: string, msgId: string, coverKey: string): Promise<{ image?: ImMediaImage; reason?: string }> => {
      const res = await fetchMedia(
        chatId,
        msgId,
        { kind: 'image', name: '视频封面', summary: '[封面]', resourceKey: coverKey },
        { variant: 'thumb', priority: IM_MEDIA_PRIO.VIEWPORT },
      );
      return { ...(res.image ? { image: res.image } : {}), ...(res.reason ? { reason: res.reason } : {}) };
    },
    [fetchMedia],
  );

  // 群详情与公告（im_chat_info，5 分钟缓存，仅当前打开的群聊按需拉取，绝不后台遍历）
  useEffect(() => {
    if (!canChatInfo || !paneActive || !selectedChatId || selectedChat?.chatType === 'dm' || chatInfoOffRef.current) {
      setChatInfo(null);
      return undefined;
    }
    const chatIdAtCall = selectedChatId;
    const scopeAtCall = activeScopeRef.current;
    const cached = chatInfoCacheRef.current.get(chatIdAtCall);
    if (cached && Date.now() - cached.savedAt < 5 * 60 * 1000) {
      setChatInfo(cached.info);
      return undefined;
    }
    setChatInfo(null);
    let live = true;
    void runPluginOp(
      { action: 'im_chat_info', plugin_id: pluginId, entry_id: entryId, chat_id: chatIdAtCall },
      15_000,
    ).then((res: OpResult) => {
      if (!live || !aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatIdAtCall) {
        return;
      }
      if (res.phase !== 'done') return;
      const parsed = parseImChatInfoResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          chatInfoOffRef.current = true;
        }
        return;
      }
      chatInfoCacheRef.current.set(chatIdAtCall, { info: parsed.info, savedAt: Date.now() });
      setChatInfo(parsed.info);
    });
    return () => {
      live = false;
    };
  }, [canChatInfo, entryId, paneActive, pluginId, runPluginOp, selectedChat?.chatType, selectedChatId]);

  // 点击头像按需查询成员资料卡（im_user_profile，5 分钟 TTL + 单飞去重）
  const fetchUserProfile = useCallback(
    async (userId: string, chatId?: string): Promise<{ profile: ImUserProfile | null; error: string }> => {
      const uid = userId.trim();
      if (!uid || !canUserProfile || userProfileOffRef.current) return { profile: null, error: '' };
      const cached = userProfileCacheRef.current.get(uid);
      if (cached && Date.now() - cached.savedAt < 5 * 60 * 1000) {
        return { profile: cached.profile, error: '' };
      }
      const going = userProfileInFlightRef.current.get(uid);
      if (going) return going;
      const scopeAtCall = activeScopeRef.current;
      const promise = (async (): Promise<{ profile: ImUserProfile | null; error: string }> => {
        try {
          const res: OpResult = await runUserOp(
            {
              action: 'im_user_profile',
              plugin_id: pluginId,
              entry_id: entryId,
              user_id: uid,
              ...(chatId ? { chat_id: chatId } : {}),
            },
            15_000,
          );
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return { profile: null, error: '' };
          if (res.phase !== 'done') return { profile: null, error: res.message || '成员资料没取到' };
          const parsed = parseImUserProfileResult(res.data as PluginWorkbenchRpcResult | undefined);
          if (parsed.error) {
            if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
              userProfileOffRef.current = true;
              return { profile: null, error: '' };
            }
            handleRpcError(parsed.error);
            return { profile: null, error: parsed.error.errorText || '成员资料没取到' };
          }
          if (parsed.profile) {
            userProfileCacheRef.current.set(uid, { profile: parsed.profile, savedAt: Date.now() });
          }
          return { profile: parsed.profile, error: '' };
        } finally {
          userProfileInFlightRef.current.delete(uid);
        }
      })();
      userProfileInFlightRef.current.set(uid, promise);
      return promise;
    },
    [canUserProfile, entryId, handleRpcError, pluginId, runUserOp],
  );

  // 左栏会话置顶（im_set_pin，严禁自动重试，严格按能力位控制）
  const setChatPin = useCallback(
    async (chat: ImChatSummary, nextPinned: boolean): Promise<{ ok: boolean; uncertain: boolean; errorText: string }> => {
      if (!canSetChatPin) return { ok: false, uncertain: false, errorText: '当前插件未开放置顶会话' };
      setChatStateBusy(true);
      try {
        const res: OpResult = await runUserOp(
          {
            action: 'im_set_pin',
            plugin_id: pluginId,
            entry_id: entryId,
            chat_id: chat.chatId,
            pinned: nextPinned,
          },
          15_000,
        );
        const parsed = parseImChatStateResult(
          res.data,
          res.phase === 'done' ? 'done' : res.phase === 'timeout' ? 'timeout' : res.phase === 'unsent' ? 'unsent' : 'failed',
          res.message,
        );
        if (parsed.ok) {
          const finalPinned = parsed.pinned ?? nextPinned;
          setPinned((prev) => {
            const without = prev.filter((c) => c.chatId !== chat.chatId);
            return finalPinned ? [chat, ...without] : without;
          });
          setPinnedTotal((prev) => Math.max(0, finalPinned ? prev + 1 : prev - 1));
          requestSilentChatListRefreshRef.current({ minDelayMs: 300 });
          return { ok: true, uncertain: false, errorText: '' };
        }
        if (parsed.error && !parsed.uncertain) handleRpcError(parsed.error);
        return {
          ok: false,
          uncertain: parsed.uncertain,
          errorText: parsed.error?.errorText || '置顶设置没更新成功',
        };
      } finally {
        if (aliveRef.current) setChatStateBusy(false);
      }
    },
    [canSetChatPin, entryId, handleRpcError, pluginId, runUserOp],
  );

  // 左栏会话免打扰（im_set_mute，严禁自动重试，严格按能力位控制，绝不放开标未读）
  const setChatMute = useCallback(
    async (chat: ImChatSummary, nextMuted: boolean): Promise<{ ok: boolean; uncertain: boolean; errorText: string }> => {
      if (!canSetChatMute) return { ok: false, uncertain: false, errorText: '当前插件未开放免打扰设置' };
      setChatStateBusy(true);
      try {
        const res: OpResult = await runUserOp(
          {
            action: 'im_set_mute',
            plugin_id: pluginId,
            entry_id: entryId,
            chat_id: chat.chatId,
            muted: nextMuted,
          },
          15_000,
        );
        const parsed = parseImChatStateResult(
          res.data,
          res.phase === 'done' ? 'done' : res.phase === 'timeout' ? 'timeout' : res.phase === 'unsent' ? 'unsent' : 'failed',
          res.message,
        );
        if (parsed.ok) {
          const finalMuted = parsed.muted ?? nextMuted;
          setChats((prev) => prev.map((c) => (c.chatId === chat.chatId ? { ...c, muted: finalMuted } : c)));
          setPinned((prev) => prev.map((c) => (c.chatId === chat.chatId ? { ...c, muted: finalMuted } : c)));
          setExtraSelectedChat((prev) => (prev && prev.chatId === chat.chatId ? { ...prev, muted: finalMuted } : prev));
          requestSilentChatListRefreshRef.current({ minDelayMs: 300 });
          return { ok: true, uncertain: false, errorText: '' };
        }
        if (parsed.error && !parsed.uncertain) handleRpcError(parsed.error);
        return {
          ok: false,
          uncertain: parsed.uncertain,
          errorText: parsed.error?.errorText || '免打扰设置没更新成功',
        };
      } finally {
        if (aliveRef.current) setChatStateBusy(false);
      }
    },
    [canSetChatMute, entryId, handleRpcError, pluginId, runUserOp],
  );

  // 宿主通用只读 AI 摘要与帮拟回复（直走 postOutbox + fetchOutboxStatus?wait=5，不污染全局快照与记忆）
  const runImAssist = useCallback(
    async (payload: ImAssistPayload, signal?: AbortSignal): Promise<ImAssistParsed> => {
      if (!canAiAssist) {
        return {
          ok: false,
          mode: payload.mode,
          text: '',
          truncated: false,
          errorCode: 'off',
          errorText: '当前宿主版本还不支持聊群 AI 辅助',
        };
      }
      const opId = newOpId();
      try {
        const posted = await postOutbox(
          {
            op_id: opId,
            kind: 'im_assist',
            payload: payload as unknown as Record<string, unknown>,
          },
          0,
        );
        if (signal?.aborted || !aliveRef.current) {
          return { ok: false, mode: payload.mode, text: '', truncated: false, errorCode: 'failed', errorText: '已取消' };
        }
        const targetOpId = posted.op_id || opId;
        if (posted.state === 'done' && posted.data !== undefined) {
          return parseImAssistResult(posted.data, payload.mode);
        }
        if (posted.state === 'failed') {
          return parseImAssistResult(
            posted.data ?? { ok: false, mode: payload.mode, error_code: 'failed', error_text: posted.message || '生成没成功' },
            payload.mode,
          );
        }
        const deadline = Date.now() + 65_000;
        let round = 0;
        while (Date.now() < deadline) {
          if (signal?.aborted || !aliveRef.current) {
            return { ok: false, mode: payload.mode, text: '', truncated: false, errorCode: 'failed', errorText: '已取消' };
          }
          const st = await fetchOutboxStatus(targetOpId, 5);
          if (signal?.aborted || !aliveRef.current) {
            return { ok: false, mode: payload.mode, text: '', truncated: false, errorCode: 'failed', errorText: '已取消' };
          }
          if (st.state === 'done') {
            return parseImAssistResult(st.data, payload.mode);
          }
          if (st.state === 'failed') {
            return parseImAssistResult(
              st.data ?? { ok: false, mode: payload.mode, error_code: 'failed', error_text: st.message || '生成没成功' },
              payload.mode,
            );
          }
          round += 1;
          await new Promise<void>((r) => window.setTimeout(r, round < 4 ? 250 : 600));
        }
        return {
          ok: false,
          mode: payload.mode,
          text: '',
          truncated: false,
          errorCode: 'failed',
          errorText: '等待 AI 回复超时，请稍后再试',
        };
      } catch {
        return {
          ok: false,
          mode: payload.mode,
          text: '',
          truncated: false,
          errorCode: 'failed',
          errorText: '请求没发出去，请检查网络后再试',
        };
      }
    },
    [canAiAssist],
  );

  return {
    chats,
    visibleChats,
    folders,
    pinned,
    pinnedTotal,
    openFolder,
    enterFolder,
    leaveFolder,
    cacheScope,
    chatsLoading,
    chatsHasMore,
    chatsError,
    filter,
    setFilter: (next: ImChatFilter) => {
      chatsRevRef.current = '';
      setSessionReadIds(new Set());
      setFilterState(next);
    },
    searchQuery,
    setSearchQuery: setSearchQueryState,
    triggerRemoteSearch,
    clearSearch,
    searchLoading,
    localSearchChats,
    searchContacts: currentSearchContacts,
    searchChats: currentSearchChats,
    searchMessages: currentSearchMessages,
    searchIndexNotice,
    chatSearchQuery,
    setChatSearchQuery: setChatSearchQueryState,
    triggerChatSearch,
    clearChatSearch,
    chatSearchLoading,
    chatSearchResults,
    chatSearchError,
    chatSearchIndexNotice,
    chatSearchRemoteIncluded,
    chatSearchFilters,
    setChatSearchFilters,
    fetchChatResources,
    recallWindowSeconds,
    editWindowSeconds,
    selectedChatId,
    selectedChat,
    draftDm,
    selectChat,
    acknowledgeActiveChatRead,
    prefetchChat,
    openContactDm,
    clearSelection,
    messages,
    threadActivity,
    messagesLoading,
    loadingOlder,
    messagesHasMore,
    messagesError,
    anchorMode,
    anchorMsgId,
    anchorSeq,
    newSinceAnchor,
    openMessageContext,
    jumpToLatest,
    loadOlderMessages,
    refreshActiveChat,
    refreshChatList,
    members,
    membersTotal,
    membersHumanCount,
    membersBotCount,
    membersLoading,
    membersTruncated,
    membersTruncatedNotice,
    ensureMembersLoaded,
    requestAvatars,
    requestEmojis,
    fetchMergeForward,
    fetchReadStateDetail,
    searchForwardTargets,
    forwardMessages,
    recallMessage,
    editMessage,
    replyTo,
    setReplyTo,
    replyInThread,
    setReplyInThread,
    sending: sendingCount > 0,
    sendingCount,
    sendMessage,
    retryFailedMessage,
    dismissLocalMessage,
    permError,
    dismissPermError: () => setPermError(null),
    rateLimitNote,
    loadMoreChats,
    fetchMedia,
    bumpMediaPriority,
    recoverExpiredMedia,
    downloadMediaFile,
    isTopicMode,
    topicThreads,
    topicSystemNotices,
    topicsLoading,
    topicsLoadingOlder,
    topicsHasMore,
    topicsError,
    loadOlderTopics,
    createTopic,
    retryFailedTopic,
    dismissLocalTopic,
    drawerThread,
    drawerMessages,
    drawerReplyCount,
    drawerLoading,
    drawerLoadingOlder,
    drawerHasMore,
    drawerError,
    drawerSending: drawerSendingCount > 0,
    openTopicDrawer,
    closeTopicDrawer,
    loadOlderDrawerMessages,
    refreshDrawer,
    sendDrawerReply,
    retryFailedDrawerMessage,
    dismissLocalDrawerMessage,
    unreadChatsCount,
    mentionChatsCount,
    setReadingAtBottom,
    entryReadPos,
    entryAtMePos,
    entryUnreadCount,
    clearEntryMarkers,
    loadingNewer,
    loadNewerMessages,
    linkPreviews,
    emojiCatalog,
    emojiCatalogLoading,
    emojiCatalogError,
    ensureEmojiCatalogLoaded,
    resolvePlayableMedia,
    fetchVideoCover,
    chatInfo,
    fetchUserProfile,
    chatStateBusy,
    setChatPin,
    setChatMute,
    canAiAssist,
    runImAssist,
  };
}
