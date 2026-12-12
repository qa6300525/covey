/**
 * 通用 im_chat 工作台聊天客户端（零平台硬编码、全内存态、遵守 tokens.css 与手机适配规范）：
 * - 桌面端双栏（312px 会话/搜索栏 + 消息流与富媒体输入卡），<= 639px 窄分屏与手机端统一单栏钻取并保留返回按钮；
 * - 自适应多行置顶网格（默认 2 行 + 末格展开圆钮与折叠未读汇总角标 + 底部收起条）；
 * - 0 ms 本地优先秒搜（覆盖主列表与置顶，防抖期不闪假空态，带头像、关键词高亮与 ↑↓ ↵ Esc 键盘导航）；
 * - 消息流支持居中日期分隔、同人 5 分钟消息合并、结构化卡片与摘要卡、普通消息链接识别、固定比例图片骨架、
 *   普通文件下载、引用点击定位闪动、悬停复制/引用/转管家/开新话题，以及失败重试或刷新核对；
 * - 输入框按能力位接入图片/文件上传（选图、选文件、粘贴截图、拖拽蒙层、静态图发前缩放去 EXIF）、按会话记草稿与自动撑高。
 */
import React, { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  AtSign,
  Bell,
  BellOff,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronsUp,
  ChevronUp,
  Copy,
  CornerDownRight,
  CornerUpLeft,
  Database,
  Download,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  FolderKanban,
  Forward,
  GitBranch,
  Image as ImageIcon,
  Inbox,
  ListChecks,
  Loader2,
  MessageCircle,
  MessageSquarePlus,
  MoreHorizontal,
  Paperclip,
  Pencil,
  Pin,
  PinOff,
  Plus,
  Presentation,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  SlidersHorizontal,
  Smile,
  Sparkles,
  Trash2,
  Undo2,
  Users,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { PluginImForwardMode, PluginImMention, PluginImSendFormat, SayFile, SettingsProxyPage, SnapshotProject } from '@shared/api.interface';
import { PLUGIN_IM_REACTION_USERS_MAX } from '@shared/api.interface';
import { getServerDegraded } from '@client/src/api/workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { requestTopicFetch } from './ArchiveFetch';
import { localImage, useAttachments, type Attachment } from './attachments';
import { DraftLightbox } from './DraftLightbox';
import { shortWhen } from './format';
import { ImAiDraftPanel, ImAiSummaryCard, type ImAiSummaryViewState } from './ImAssistViews';
import { ImCardView, ImSummaryCardView } from './ImCardView';
import { ImCollabStrip, ImCoveyTopicBadge } from './ImCollabStrip';
import { ImEmojiPicker } from './ImEmojiPicker';
import {
  ImEmojiImg,
  ImForwardModal,
  ImMergeForwardModal,
  ImReadRing,
  ImReadStateModal,
  ImRecallConfirmModal,
  type ImMergeForwardFrame,
} from './ImInteractions';
import { ImLightbox as Lightbox, type ImLightboxItem } from './ImLightbox';
import { ImAudioBubble, ImVideoBubble } from './ImMediaPlayers';
import {
  ImAnnouncementBar,
  ImChatContextMenu,
  ImMembersDrawer,
  ImUserProfilePopover,
  type ImChatContextMenuState,
  type ImProfileTarget,
} from './ImPeopleViews';
import {
  IM_DRAWER_WIDTH_DEFAULT,
  IM_DRAWER_WIDTH_MAX,
  IM_DRAWER_WIDTH_MIN,
  IM_DRAWER_WIDTH_STORAGE_KEY,
  IM_LIST_WIDTH_DEFAULT,
  IM_LIST_WIDTH_MAX,
  IM_LIST_WIDTH_MIN,
  IM_LIST_WIDTH_STORAGE_KEY,
  ImResizeHandle,
  clampImPaneWidth,
  loadImPaneWidth,
  saveImPaneWidth,
} from './ImResizeHandle';
import { ImSearchDrawer } from './ImSearchDrawer';
import { prepareImFiles } from './imImagePrep';
import { IM_BLOB_PRIO, prefetchImBlob, useImImageBlob, type ImBlobPriority } from './imMediaBlob';
import { cleanImPreviewText, splitFencedCodeChunks } from './imTextClean';
import { usePaneContext } from './PaneContext';
import { withQuote } from './progressData';
import { registerInlineOfflineHost, unregisterInlineOfflineHost } from './OfflineBar';
import { CodeBlock } from './RichBody';
import { MIN_SPLIT_VIEWPORT_W, paneTargetPath, type PaneTarget } from './splitLayout';
import { selectProjectStatus } from './topicSelectors';
import { canDo } from './webOps';
import { SentImages } from './TurnImages';
import type { WorkbenchAppItem } from './workbenchApps';
import {
  applyMentionPick,
  avatarToneIndex,
  buildImAssistPayload,
  canEditOwnMessage,
  canRecallOwnMessage,
  chatPreview,
  classifyBareMedia,
  collectMessagesImageRefs,
  computeActionToolbarPlacement,
  computeChatImageBox,
  computeMessageGroupFlags,
  computeMessageRenderWindow,
  computePinnedCollapse,
  computeUnreadMarkers,
  computeVisibleMemberAvatarKeys,
  dateDividerLabel,
  dedupeLinkCards,
  detectAtTrigger,
  extractChatDraftPreviews,
  extractEditableMessageText,
  filterMembersLocal,
  filterRedundantAttachments,
  findAdjacentChat,
  findNextUnreadChat,
  folderPreview,
  formatAttachmentSize,
  formatDuration,
  formatGroupMemberSummary,
  formatImBatchDraft,
  formatImMessageDraft,
  IM_EDIT_TEXT_MAX_BYTES,
  IM_FORWARD_MSGS_MAX,
  IM_MEDIA_PRIO,
  IM_MEMBER_VISIBLE_AVATARS,
  IM_RENDER_WINDOW_DEFAULT_HEIGHT,
  IM_RENDER_WINDOW_THRESHOLD,
  IM_SEARCH_CHAT_PREVIEW_LIMIT,
  imChatMemory,
  groupDisplayMessages,
  highlightQuerySegments,
  isAttachmentPlaceholder,
  isConfirmedImMessage,
  isMentionSelfOrAll,
  isTopicRootMessage,
  listWhen,
  loadImDrafts,
  loadImMessageAlign,
  loadImSendKeyMode,
  matchChatOwnerSendDrafts,
  matchChatProxyContact,
  mediaKey,
  messageDayKey,
  resolveImSendFormat,
  saveImDraft,
  saveImMessageAlign,
  saveImSendKeyMode,
  shouldImComposerSend,
  sliceSearchSection,
  splitMessageSegments,
  threadActivityDismissKey,
  utf8ByteLength,
  type ImActionToolbarPlacement,
  type ImAssistParsed,
  type ImAttachment,
  type ImCardBlock,
  type ImCardImageFit,
  type ImChatFilter,
  type ImChatSummary,
  type ImContact,
  type ImCoveyTopic,
  type ImDisplayRow,
  type ImEmojiCatalogGroup,
  type ImFolder,
  type ImGalleryPhotoRef,
  type ImMediaFile,
  type ImMediaImage,
  type ImMediaPriority,
  type ImMediaVariant,
  type ImMember,
  type ImMessage,
  type ImMessageAlign,
  type ImReaction,
  type ImReplyRef,
  type ImRichBlock,
  type ImRichSpan,
  type ImSavedDraft,
  type ImSearchMessageHit,
  type ImSendKeyMode,
  type ImSummaryCard,
  type ImSystemNotice,
  type ImThreadActivity,
  type ImThreadPreviewReply,
  type ImThreadSummary,
} from './imChat';
import { useImChat, type ImOpenThreadTarget } from './useImChat';
import './imChat.css';

const NEW_TOPIC_DRAFT_KEY = '__new_topic__';

/** 筛选页签：未读、@我 只在插件声明了对应能力时出现 */
const FILTER_TABS: readonly { key: ImChatFilter; label: string; cap?: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'unread', label: '未读', cap: 'filter_unread' },
  { key: 'mention', label: '@我', cap: 'filter_mention' },
  { key: 'dm', label: '私聊' },
  { key: 'group', label: '群聊' },
];

type SearchNavItem =
  | { kind: 'chat'; key: string; chat: ImChatSummary }
  | { kind: 'contact'; key: string; contact: ImContact }
  | { kind: 'message'; key: string; hit: ImSearchMessageHit };

const NOOP_SUB = (): (() => void) => () => undefined;

const avatarExpireHandlers = new Map<string, (avatarKey: string, badImageId: string) => void>();
const avatarExpireCooldown = new Map<string, number>();
const AVATAR_EXPIRE_COOLDOWN_MS = 10 * 60 * 1000;

/** 头像：按 (scope, avatarKey) 细粒度订阅内存头像编号，单头像到达仅重绘自身，并自动回退清理 410/404 过期映射 */
const ImAvatar: React.FC<{
  scope?: string;
  avatarKey?: string;
  imageId?: string;
  fallback: React.ReactNode;
  tone: number;
  size?: 'xs' | 'sm' | 'lg';
  extra?: string;
  priority?: ImBlobPriority;
  children?: React.ReactNode;
}> = React.memo(function ImAvatar({
  scope,
  avatarKey,
  imageId,
  fallback,
  tone,
  size,
  extra,
  priority = IM_BLOB_PRIO.LIST,
  children,
}) {
  const subscribe = useCallback(
    (onChange: () => void) => (scope && avatarKey ? imChatMemory.subscribeAvatar(scope, avatarKey, onChange) : NOOP_SUB()),
    [scope, avatarKey],
  );
  const getSnapshot = useCallback(
    () => (scope && avatarKey ? imChatMemory.avatar(scope, avatarKey) : undefined),
    [scope, avatarKey],
  );
  const subscribedId: string | undefined = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const resolvedId: string | undefined = imageId ?? subscribedId;
  const blob = useImImageBlob(resolvedId, 'thumb', 0, { priority });
  useEffect(() => {
    if (blob.status !== 'expired' || !scope || !avatarKey || !resolvedId) return;
    const coolKey = `${scope}\n${avatarKey}\n${resolvedId}`;
    const now = Date.now();
    if (now - (avatarExpireCooldown.get(coolKey) ?? 0) < AVATAR_EXPIRE_COOLDOWN_MS) return;
    avatarExpireCooldown.set(coolKey, now);
    if (avatarExpireCooldown.size > 400) {
      const oldest = avatarExpireCooldown.keys().next().value;
      if (oldest !== undefined) avatarExpireCooldown.delete(oldest);
    }
    avatarExpireHandlers.get(scope)?.(avatarKey, resolvedId);
  }, [avatarKey, blob.status, resolvedId, scope]);
  const url = blob.status === 'ok' ? blob.url : '';
  const cls: string = ['im-av', 'round', `tone-${tone}`, size, url ? 'has-img' : '', extra].filter(Boolean).join(' ');
  return (
    <span className={cls} aria-hidden="true">
      {url ? <img src={url} alt="" className="im-av-img" decoding="async" draggable={false} /> : <span>{fallback}</span>}
      {children}
    </span>
  );
});

/** 头像角上的未读：有数写数（免打扰变灰），只有“有新消息”时一个小圆点 */
const UnreadMark: React.FC<{ count: number; dot: boolean; muted: boolean; localHint?: boolean }> = ({
  count,
  dot,
  muted,
  localHint,
}) => {
  const tip: string | undefined = localHint ? '仅在工作台本地消红点，不改原应用已读' : undefined;
  if (count > 0) {
    return (
      <span className={`im-av-num short${muted ? ' is-muted' : ''}`} aria-label={`${count} 条未读`} title={tip}>
        {count > 99 ? '99+' : count}
      </span>
    );
  }
  return dot ? <i className={`im-av-dirty${muted ? ' is-muted' : ''}`} title={tip} /> : null;
};

const HighlightText: React.FC<{ text: string; query: string }> = ({ text, query }) => {
  const parts = highlightQuerySegments(text, query);
  return (
    <>
      {parts.map((p, idx) =>
        p.hit ? (
          <mark key={idx} className="im-hl">
            {p.text}
          </mark>
        ) : (
          <React.Fragment key={idx}>{p.text}</React.Fragment>
        ),
      )}
    </>
  );
};

function formatImClock(ts: number | string): string {
  if (typeof ts === 'number' && ts > 0) {
    return shortWhen(ts > 1e12 ? Math.floor(ts / 1000) : ts);
  }
  if (typeof ts === 'string' && ts.trim()) {
    const parsed: number = Date.parse(ts);
    if (Number.isFinite(parsed)) return shortWhen(Math.floor(parsed / 1000));
    return ts.trim();
  }
  return '';
}

const ATTACHMENT_WORDS: Readonly<Record<string, string>> = {
  image: '图片',
  sticker: '表情',
  file: '文件',
  audio: '语音',
  media: '视频',
  video: '视频',
  folder: '文件夹',
  merge_forward: '聊天记录',
  interactive: '卡片消息',
};

const isImageKind = (att: ImAttachment): boolean => att.kind === 'image' || att.kind === 'sticker';

/** 附件卡：支持在插件声明 media_file_read 时直接点击下载普通文件 */
const AttachmentCard: React.FC<{
  att: ImAttachment;
  note?: string;
  canDownload?: boolean;
  downloading?: boolean;
  onDownload?: () => void;
}> = ({ att, note, canDownload, downloading, onDownload }) => {
  const word: string = ATTACHMENT_WORDS[att.kind] ?? '附件';
  const rawName: string = att.name || att.summary;
  const name: string = !rawName || /^\[[^\]]*\]$/u.test(rawName.trim()) ? word : rawName;
  const sizePart = [formatAttachmentSize(att.sizeBytes), formatDuration(att.durationSec)].filter(Boolean).join(' · ');
  const meta: string = note || (downloading ? '正在下载…' : sizePart || (canDownload ? '点击下载' : '在原应用里看'));
  const inner = (
    <>
      <span className="im-att-ico" aria-hidden="true">
        {isImageKind(att) ? <ImageIcon /> : att.kind === 'file' ? <FileText /> : <Paperclip />}
      </span>
      <div className="im-att-info">
        <div className="im-att-name">{name}</div>
        <div className="im-att-sub">{meta}</div>
      </div>
      {canDownload ? (
        <span className="im-att-dl-ico" aria-hidden="true">
          {downloading ? <Loader2 className="im-spin" /> : <Download />}
        </span>
      ) : null}
    </>
  );
  if (canDownload && onDownload) {
    return (
      <button
        type="button"
        className="im-att-card is-clickable"
        data-testid="im-att-card"
        disabled={downloading}
        onClick={(e) => {
          e.stopPropagation();
          onDownload();
        }}
      >
        {inner}
      </button>
    );
  }
  return (
    <div className="im-att-card" data-testid="im-att-card">
      {inner}
    </div>
  );
};

type ImFetchMediaFn = (
  chatId: string,
  msgId: string,
  att: ImAttachment,
  opts?: { variant?: ImMediaVariant; staleImageId?: string; priority?: ImMediaPriority; force?: boolean; pinned?: boolean },
) => Promise<{ image?: ImMediaImage; reason?: string; cancelled?: boolean }>;

type ImBumpMediaPriorityFn = (
  chatId: string,
  msgId: string,
  resourceKey: string,
  priority: ImMediaPriority,
  variant?: ImMediaVariant,
) => void;

type ImRecoverMediaFn = (
  chatId: string,
  msgId: string,
  att: ImAttachment,
  badImageId: string,
  variant?: ImMediaVariant,
  opts?: { bypassGuard?: boolean },
) => Promise<{ image?: ImMediaImage; reason?: string; skipped?: boolean }>;

function makeCodeBlockNode(language: string, code: string) {
  return {
    type: 'element',
    tagName: 'pre',
    children: [
      {
        type: 'element',
        tagName: 'code',
        properties: language ? { className: [`language-${language}`] } : {},
        children: [{ type: 'text', value: code }],
      },
    ],
  };
}

/** 根据文档链接的 docType 渲染克制的细分图标（不退化成统一纸张图标，不用 emoji） */
function renderDocTypeIcon(docType?: string): React.ReactNode {
  const t = (docType ?? '').trim().toLowerCase();
  if (!t) return null;
  if (t.includes('sheet') || t.includes('excel') || t.includes('xls')) {
    return <FileSpreadsheet className="im-doc-type-ic is-sheet" aria-hidden="true" />;
  }
  if (t.includes('bitable') || t.includes('base') || t.includes('table')) {
    return <Database className="im-doc-type-ic is-bitable" aria-hidden="true" />;
  }
  if (t.includes('slide') || t.includes('ppt') || t.includes('deck')) {
    return <Presentation className="im-doc-type-ic is-slide" aria-hidden="true" />;
  }
  if (t.includes('mind') || t.includes('board')) {
    return <GitBranch className="im-doc-type-ic is-mind" aria-hidden="true" />;
  }
  if (t.includes('wiki') || t.includes('space')) {
    return <BookOpen className="im-doc-type-ic is-wiki" aria-hidden="true" />;
  }
  if (t.includes('file') || t.includes('pdf') || t.includes('zip')) {
    return <Paperclip className="im-doc-type-ic is-file" aria-hidden="true" />;
  }
  if (t.includes('doc')) {
    return <FileText className="im-doc-type-ic is-doc" aria-hidden="true" />;
  }
  return null;
}

/** 渲染普通消息正文：拆分围栏代码块交由主站 CodeBlock 高亮与复制，非代码段保留 @提及 与链接自动标题替换 */
const ImPlainMessageBody: React.FC<{
  text: string;
  mentions: readonly PluginImMention[];
  selfCtx: ImSelfContext;
  linkPreviews?: ReadonlyMap<string, ImSummaryCard>;
  isEdited?: boolean;
  clamped?: boolean;
}> = React.memo(function ImPlainMessageBody({ text, mentions, selfCtx, linkPreviews, isEdited, clamped }) {
  const chunks = useMemo(() => splitFencedCodeChunks(text), [text]);
  const hasCode = chunks.some((c) => c.kind === 'code');
  const editedEl = isEdited ? <span className="im-edited-note short" data-testid="im-edited-note">(已编辑)</span> : null;

  const renderTextSegs = (raw: string, tailEdited: boolean) => {
    const segs = splitMessageSegments(raw, mentions);
    return (
      <p className={`im-msg-text${clamped ? ' im-topic-text is-clamped' : ''}`}>
        {segs.map((seg, idx: number) => {
          if (seg.kind === 'mention') {
            return (
              <span
                key={idx}
                className={`im-at-chip${isMentionSelfOrAll(seg.text, mentions, selfCtx) ? ' is-me' : ' is-other'}`}
              >
                {seg.text}
              </span>
            );
          }
          if (seg.kind === 'url' && seg.href) {
            const preview = linkPreviews?.get(seg.href);
            const docIc = preview ? renderDocTypeIcon(preview.docType || (preview.variant === 'doc' ? 'doc' : '')) : null;
            const shownText = preview?.title || seg.text;
            return (
              <a
                key={idx}
                href={seg.href}
                title={seg.href}
                target="_blank"
                rel="noopener noreferrer"
                className={`im-msg-link${docIc ? ' has-doc-ic' : ''}`}
                data-link-titled={preview?.title ? '1' : undefined}
                onClick={(e) => e.stopPropagation()}
              >
                {docIc}
                <span>{shownText}</span>
              </a>
            );
          }
          return <React.Fragment key={idx}>{seg.text}</React.Fragment>;
        })}
        {tailEdited ? editedEl : null}
      </p>
    );
  };

  if (!hasCode) {
    return renderTextSegs(text, Boolean(isEdited));
  }

  return (
    <div className={`im-rich-blocks im-plain-code-wrap${clamped ? ' im-topic-text is-clamped' : ''}`}>
      {chunks.map((chunk, idx) => {
        const isLast = idx === chunks.length - 1;
        if (chunk.kind === 'code') {
          return (
            <div key={idx} className="im-code-wrap" data-testid="im-code-block" onClick={(e) => e.stopPropagation()}>
              <CodeBlock node={makeCodeBlockNode(chunk.language, chunk.code)} />
            </div>
          );
        }
        return <React.Fragment key={idx}>{renderTextSegs(chunk.text, Boolean(isEdited && isLast))}</React.Fragment>;
      })}
      {isEdited && chunks[chunks.length - 1]?.kind === 'code' ? editedEl : null}
    </div>
  );
});

interface CardImageDisplaySpec {
  width?: number;
  height?: number;
  fit?: ImCardImageFit;
  radius?: number | 'full';
  compact?: boolean;
  preview?: boolean;
  naturalWidth?: number;
  naturalHeight?: number;
}

/** 聊天里的一张图：优先消费内联/缓存编号，双阶段视口优先级拉取，410/404 自动清映射回退重拉一次 */
const ChatImage: React.FC<{
  cacheScope: string;
  att: ImAttachment;
  chatId: string;
  msgId: string;
  aspectRatio?: number;
  sticker?: boolean;
  inMulti?: boolean;
  cardImage?: CardImageDisplaySpec;
  fetchMedia: ImFetchMediaFn;
  bumpMediaPriority?: ImBumpMediaPriorityFn;
  recoverExpiredMedia?: ImRecoverMediaFn;
  onOpenLightbox?: (msgId: string, resourceKey: string, loaded?: ImMediaImage) => void;
}> = React.memo(function ChatImage({
  cacheScope,
  att,
  chatId,
  msgId,
  aspectRatio,
  sticker,
  inMulti,
  cardImage,
  fetchMedia,
  bumpMediaPriority,
  recoverExpiredMedia,
  onOpenLightbox,
}) {
  const latest = useRef({ att, fetchMedia, bumpMediaPriority, recoverExpiredMedia });
  latest.current = { att, fetchMedia, bumpMediaPriority, recoverExpiredMedia };
  const isSticker: boolean = Boolean(sticker || att.kind === 'sticker');
  const resourceKey: string = att.resourceKey ?? '';
  const cachedKey: string = cacheScope && chatId && msgId && resourceKey
    ? mediaKey(cacheScope, chatId, msgId, resourceKey)
    : '';
  const boxRef = useRef<HTMLDivElement>(null);
  const [loaded, setLoaded] = useState<{ key: string; image: ImMediaImage } | null>(() => {
    const hit = cachedKey ? imChatMemory.image(cachedKey) : undefined;
    if (hit) return { key: cachedKey, image: hit };
    if (att.knownImageId) {
      return { key: cachedKey, image: { id: att.knownImageId, w: att.width ?? 0, h: att.height ?? 0 } };
    }
    return null;
  });
  const [measured, setMeasured] = useState<{ key: string; w: number; h: number } | null>(null);
  const [skipInlineId, setSkipInlineId] = useState<string>('');
  const memImage = cachedKey ? (imChatMemory.image(cachedKey) ?? null) : null;
  const inlineImage: ImMediaImage | null =
    att.knownImageId && att.knownImageId !== skipInlineId
      ? { id: att.knownImageId, w: att.width ?? 0, h: att.height ?? 0 }
      : null;
  const image: ImMediaImage | null =
    (loaded && loaded.key === cachedKey ? loaded.image : null)
    ?? memImage
    ?? inlineImage;
  const [near, setNear] = useState<boolean>(() => Boolean(image));
  const [inView, setInView] = useState<boolean>(false);
  const [reason, setReason] = useState<string>('');
  const [round, setRound] = useState<number>(0);
  const [blobReloadNonce, setBlobReloadNonce] = useState<number>(0);
  const [recovering, setRecovering] = useState<boolean>(false);
  const recoveredIdRef = useRef<string>('');

  const blob = useImImageBlob(image?.id, 'thumb', blobReloadNonce, {
    priority: inView ? IM_BLOB_PRIO.VISIBLE_CHAT : IM_BLOB_PRIO.LIST,
    intent: inView ? 'user' : 'poll',
  });
  const hoverFullTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (hoverFullTimerRef.current !== null) window.clearTimeout(hoverFullTimerRef.current);
  }, []);
  const hasExplicitCardSize: boolean = Boolean(
    cardImage && (cardImage.width !== undefined || cardImage.height !== undefined),
  );
  const useCardImageView: boolean = Boolean(
    cardImage
    && (hasExplicitCardSize
      || cardImage.compact
      || cardImage.preview === false
      || cardImage.radius !== undefined
      || cardImage.fit !== undefined),
  );
  const skipHoverPrefetch: boolean = Boolean(
    isSticker
    || cardImage?.preview === false
    || (hasExplicitCardSize && (cardImage?.width ?? 65) <= 64 && (cardImage?.height ?? 65) <= 64),
  );
  const scheduleHoverFullPrefetch = useCallback((): void => {
    if (skipHoverPrefetch || !image?.id) return;
    if (hoverFullTimerRef.current !== null) window.clearTimeout(hoverFullTimerRef.current);
    hoverFullTimerRef.current = window.setTimeout(() => {
      hoverFullTimerRef.current = null;
      const fullCached =
        cacheScope && chatId && msgId && resourceKey
          ? imChatMemory.image(mediaKey(cacheScope, chatId, msgId, resourceKey, 'full'))
          : undefined;
      if (fullCached?.id) {
        prefetchImBlob(fullCached.id, 'full', { mode: 'hover' });
      } else {
        prefetchImBlob(image.id, 'full', { mode: 'hover' });
      }
    }, 180);
  }, [cacheScope, chatId, image?.id, msgId, resourceKey, skipHoverPrefetch]);
  const cancelHoverFullPrefetch = useCallback((): void => {
    if (hoverFullTimerRef.current !== null) {
      window.clearTimeout(hoverFullTimerRef.current);
      hoverFullTimerRef.current = null;
    }
  }, []);
  const blobInputKey = `${image?.id ?? ''}:${blobReloadNonce}`;
  const prevBlobInputKeyRef = useRef<string>(blobInputKey);
  const blobInputChanged: boolean = prevBlobInputKeyRef.current !== blobInputKey;
  const effectiveBlobStatus = blobInputChanged ? (image?.id ? 'loading' : 'idle') : blob.status;
  useEffect(() => {
    prevBlobInputKeyRef.current = blobInputKey;
  }, [blobInputKey]);

  // 双阶段观察：240px 近区入队、0px 进入视口立即提权
  useEffect(() => {
    if (image) return undefined;
    const el: HTMLDivElement | null = boxRef.current;
    if (!el) return undefined;
    if (typeof IntersectionObserver === 'undefined') {
      setNear(true);
      setInView(true);
      return undefined;
    }
    const nearIo = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setNear(true);
      },
      { rootMargin: '240px 0px' },
    );
    const viewIo = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setNear(true);
          setInView(true);
        }
      },
      { rootMargin: '0px' },
    );
    nearIo.observe(el);
    viewIo.observe(el);
    return () => {
      nearIo.disconnect();
      viewIo.disconnect();
    };
  }, [image]);

  useEffect(() => {
    if (inView && !image && resourceKey) {
      latest.current.bumpMediaPriority?.(chatId, msgId, resourceKey, IM_MEDIA_PRIO.VIEWPORT);
    }
  }, [chatId, image, inView, msgId, resourceKey]);

  useEffect(() => {
    if (!near || image) return undefined;
    let live = true;
    setReason('');
    const priority: ImMediaPriority = inView ? IM_MEDIA_PRIO.VIEWPORT : IM_MEDIA_PRIO.NEAR;
    void latest.current.fetchMedia(chatId, msgId, latest.current.att, { variant: 'thumb', priority }).then((res) => {
      if (!live) return;
      if (res.cancelled) return;
      if (res.image) setLoaded({ key: cachedKey, image: res.image });
      else setReason(res.reason || '图片没取到');
    });
    return () => {
      live = false;
    };
  }, [near, image, cachedKey, chatId, msgId, resourceKey, round]);

  // 410/404 自动清除过期映射并回退重发 im_media（每张图最多自动回退 1 次防循环）
  useEffect(() => {
    if (!image?.id || effectiveBlobStatus !== 'expired' || !resourceKey || recovering) return;
    if (recoveredIdRef.current === image.id) return;
    const recover = latest.current.recoverExpiredMedia;
    if (!recover) return;
    recoveredIdRef.current = image.id;
    setRecovering(true);
    setSkipInlineId(image.id);
    void recover(chatId, msgId, latest.current.att, image.id, 'thumb').then((res) => {
      setRecovering(false);
      if (res.image) {
        setLoaded({ key: cachedKey, image: res.image });
        setBlobReloadNonce((n) => n + 1);
      } else if (!res.skipped) {
        setLoaded(null);
        setReason(res.reason || '图片已过期');
      }
    });
  }, [cachedKey, chatId, effectiveBlobStatus, image?.id, msgId, recovering, resourceKey]);

  const measuredHere = measured && measured.key === cachedKey ? measured : null;
  const knownNatW: number | undefined = image?.w || att.width || cardImage?.naturalWidth || measuredHere?.w || undefined;
  const knownNatH: number | undefined = image?.h || att.height || cardImage?.naturalHeight || measuredHere?.h || undefined;
  const cardRadiusCss: string | undefined =
    cardImage?.radius === 'full'
      ? '50%'
      : cardImage?.radius !== undefined
        ? `${cardImage.radius}px`
        : undefined;

  const box = isSticker
    ? { width: 104, height: 104, wide: false, contain: false, known: true }
    : computeChatImageBox({
        w: knownNatW,
        h: knownNatH,
        aspectRatio,
        ...(cardImage?.width !== undefined ? { explicitWidth: cardImage.width } : {}),
        ...(cardImage?.height !== undefined ? { explicitHeight: cardImage.height } : {}),
        ...(cardImage?.fit ? { fit: cardImage.fit } : {}),
        ...(cardImage?.compact ? { compact: true } : {}),
      });

  if (image && !blobInputChanged && blob.url) {
    const imgNote: string | undefined = att.name && att.name !== '[图片]' && att.name !== '图片' ? att.name : undefined;
    if (isSticker) {
      return (
        <div className="im-sticker-wrap" data-testid="im-sticker">
          <button
            type="button"
            className="im-sticker-btn"
            aria-label={imgNote || '查看表情'}
            onClick={onOpenLightbox && resourceKey ? () => onOpenLightbox(msgId, resourceKey, image) : undefined}
          >
            <img src={blob.url} alt={imgNote || '表情'} className="im-sticker-img" loading="lazy" />
          </button>
        </div>
      );
    }
    const lightboxKey: string = resourceKey || (image.id ? `img:${image.id}` : '');
    if (useCardImageView) {
      const canPreview: boolean = cardImage?.preview !== false && Boolean(onOpenLightbox && lightboxKey);
      const fitCls: string =
        cardImage?.fit === 'cover'
          ? 'is-cover'
          : cardImage?.fit === 'contain'
            ? 'is-contain'
            : box.contain
              ? 'is-contain'
              : hasExplicitCardSize
                ? 'is-cover'
                : 'is-contain';
      const frameStyle: React.CSSProperties = {
        width: `${box.width}px`,
        maxWidth: '100%',
        aspectRatio: `${box.width} / ${box.height}`,
        ...(cardRadiusCss ? { borderRadius: cardRadiusCss } : {}),
      };
      const imgEl = (
        <img
          src={blob.url}
          alt={imgNote || ''}
          className={`im-card-img ${fitCls}`}
          loading="lazy"
          decoding="async"
          onLoad={
            !(image.w && image.h) && !(cardImage?.width && cardImage?.height)
              ? (e) => {
                  const nw = e.currentTarget.naturalWidth;
                  const nh = e.currentTarget.naturalHeight;
                  if (nw > 0 && nh > 0) {
                    setMeasured((prev) =>
                      prev && prev.key === cachedKey && prev.w === nw && prev.h === nh
                        ? prev
                        : { key: cachedKey, w: nw, h: nh },
                    );
                  }
                }
              : undefined
          }
        />
      );
      return (
        <div
          className="im-card-img-box"
          style={frameStyle}
          data-testid="im-card-img-box"
          onMouseEnter={canPreview ? scheduleHoverFullPrefetch : undefined}
          onMouseLeave={canPreview ? cancelHoverFullPrefetch : undefined}
        >
          {canPreview ? (
            <button
              type="button"
              className="im-card-img-btn"
              aria-label={imgNote || '查看大图'}
              onClick={(e) => {
                e.stopPropagation();
                onOpenLightbox?.(msgId, lightboxKey, image);
              }}
            >
              {imgEl}
            </button>
          ) : (
            <div className="im-card-img-frame">{imgEl}</div>
          )}
        </div>
      );
    }
    const item = {
      id: image.id,
      src: blob.url,
      w: knownNatW,
      h: knownNatH,
      kind: 'sent' as const,
      ...(imgNote ? { note: imgNote } : {}),
    };
    const fixedBox = inMulti ? undefined : box;
    return (
      <div
        className="im-chat-img-wrap"
        onMouseEnter={scheduleHoverFullPrefetch}
        onMouseLeave={cancelHoverFullPrefetch}
      >
        <SentImages images={[item]}
          fixedBox={fixedBox}
          onNaturalMeasure={
            !inMulti && !(image.w && image.h)
              ? (nw: number, nh: number) => {
                  if (nw > 0 && nh > 0) {
                    setMeasured((prev) =>
                      prev && prev.key === cachedKey && prev.w === nw && prev.h === nh
                        ? prev
                        : { key: cachedKey, w: nw, h: nh },
                    );
                  }
                }
              : undefined
          }
          onOpen={onOpenLightbox && lightboxKey ? () => onOpenLightbox(msgId, lightboxKey, image) : undefined}
        />
      </div>
    );
  }
  const showErr: string =
    reason
    || (!recovering && image && (effectiveBlobStatus === 'error' || (effectiveBlobStatus === 'expired' && recoveredIdRef.current === image.id))
      ? '图片暂未取到'
      : '');
  const isMiniCardImg: boolean = Boolean(useCardImageView && box.width <= 64 && box.height <= 64);
  return (
    <div ref={boxRef} className={isSticker ? 'im-att-img-wait is-sticker' : useCardImageView ? 'im-att-img-wait is-card-img' : 'im-att-img-wait'} data-testid="im-att-image">
      {showErr ? (
        <button
          type="button"
          className={isMiniCardImg ? 'im-att-retry is-mini' : 'im-att-retry'}
          style={
            isMiniCardImg
              ? {
                  width: `${box.width}px`,
                  height: `${box.height}px`,
                  ...(cardRadiusCss ? { borderRadius: cardRadiusCss } : {}),
                }
              : undefined
          }
          onClick={(e) => {
            e.stopPropagation();
            if (image && resourceKey && latest.current.recoverExpiredMedia) {
              recoveredIdRef.current = image.id;
              setReason('');
              setRecovering(true);
              setSkipInlineId(image.id);
              void latest.current
                .recoverExpiredMedia(chatId, msgId, latest.current.att, image.id, 'thumb', { bypassGuard: true })
                .then((res) => {
                  setRecovering(false);
                  if (res.image) {
                    setLoaded({ key: cachedKey, image: res.image });
                    setBlobReloadNonce((n) => n + 1);
                  } else {
                    setLoaded(null);
                    setReason(res.reason || '图片没取到');
                  }
                });
            } else {
              setRound((n: number) => n + 1);
            }
          }}
          title={`${showErr}，点一下再试`}
        >
          {isMiniCardImg ? <ImageIcon aria-hidden="true" /> : <AttachmentCard att={att} note={`${showErr}，点一下再试`} />}
        </button>
      ) : (
        <div
          className={
            isSticker
              ? 'im-att-img-skeleton is-sticker'
              : isMiniCardImg
                ? 'im-att-img-skeleton is-mini'
                : 'im-att-img-skeleton'
          }
          style={{
            width: `${box.width}px`,
            maxWidth: '100%',
            aspectRatio: `${box.width} / ${box.height}`,
            ...(cardRadiusCss ? { borderRadius: cardRadiusCss } : {}),
          }}
          role="status"
          aria-label="图片加载中"
        >
          <ImageIcon aria-hidden="true" />
        </div>
      )}
    </div>
  );
});

interface ImSelfContext {
  ids: ReadonlySet<string>;
  names: ReadonlySet<string>;
}

/** 渲染富文本内联 span：加粗/斜体/下划线/删除线/行内代码/文字色调、行内彩色 tag、@提及、可点超链接（支持自动标题）、官方小表情贴图 */
function renderRichSpans(
  spans: readonly ImRichSpan[],
  selfCtx?: ImSelfContext,
  cacheScope?: string,
  canEmojiAssets?: boolean,
  linkPreviews?: ReadonlyMap<string, ImSummaryCard>,
): React.ReactNode {
  return spans.map((sp: ImRichSpan, idx: number) => {
    if (sp.type === 'tag') {
      const toneCls = sp.tone ? `tone-${sp.tone}` : 'tone-default';
      return (
        <span key={idx} className={`im-card-tag short is-inline ${toneCls}${sp.solid ? ' is-solid' : ''}`} data-testid="im-rich-tag">
          {sp.text}
        </span>
      );
    }
    if (sp.type === 'at') {
      const isMe: boolean = Boolean(
        sp.isAll
        || sp.isSelf
        || sp.id === 'all'
        || (sp.id && selfCtx?.ids.has(sp.id))
        || (sp.name && selfCtx?.names.has(sp.name)),
      );
      return (
        <span key={idx} className={`im-at-chip${isMe ? ' is-me' : ' is-other'}`}>
          {sp.isAll ? '@所有人' : `@${sp.name}`}
        </span>
      );
    }
    if (sp.type === 'link') {
      const resolved = sp.href && !sp.docTitle ? linkPreviews?.get(sp.href) : undefined;
      const isBare = !sp.text || sp.text.trim() === sp.href.trim();
      const label: string = sp.docTitle || (isBare && resolved?.title ? resolved.title : sp.text) || sp.href || '';
      const docType = sp.docType || resolved?.docType || (resolved?.variant === 'doc' ? 'doc' : '');
      const docIcon = renderDocTypeIcon(docType);
      if (sp.href) {
        return (
          <a
            key={idx}
            href={sp.href}
            title={sp.href}
            target="_blank"
            rel="noopener noreferrer"
            className={`im-msg-link${docIcon ? ' has-doc-ic' : ''}`}
            data-doc-type={docType || undefined}
            onClick={(e) => e.stopPropagation()}
          >
            {docIcon}
            <span>{label}</span>
          </a>
        );
      }
      return <React.Fragment key={idx}>{docIcon}{label}</React.Fragment>;
    }
    if (sp.type === 'emotion') {
      if (canEmojiAssets && sp.key && cacheScope) {
        return (
          <ImEmojiImg
            key={idx}
            scope={cacheScope}
            emojiKey={sp.key}
            emoji={sp.emoji}
            label={sp.label}
            size="inline"
          />
        );
      }
      const tip: string = sp.label || sp.key;
      return (
        <span key={idx} className={sp.emoji ? 'im-rich-emo' : 'im-rich-emo is-txt short'} title={tip}>
          {sp.emoji || `[${tip}]`}
        </span>
      );
    }
    let node: React.ReactNode = sp.text;
    const marks = sp.marks;
    if (marks && marks.length > 0) {
      if (marks.includes('code')) node = <code className="im-rich-code">{node}</code>;
      if (marks.includes('strikethrough')) node = <s>{node}</s>;
      if (marks.includes('underline')) node = <u>{node}</u>;
      if (marks.includes('italic')) node = <em>{node}</em>;
      if (marks.includes('bold')) node = <strong>{node}</strong>;
    }
    if (sp.tone && sp.tone !== 'default') {
      return (
        <span key={idx} className={`im-rich-tone tone-${sp.tone}`} data-testid="im-rich-tone">
          {node}
        </span>
      );
    }
    return <React.Fragment key={idx}>{node}</React.Fragment>;
  });
}

/** 富文本消息块视图：保留加粗/斜体/色调/行内标签/代码/代码块/列表/引用/链接及图文原始穿插顺序 */
const ImRichBlocksView: React.FC<{
  cacheScope: string;
  blocks: readonly ImRichBlock[];
  chatId: string;
  msgId: string;
  canSeeImages: boolean;
  canEmojiAssets?: boolean;
  selfCtx?: ImSelfContext;
  linkPreviews?: ReadonlyMap<string, ImSummaryCard>;
  fetchMedia: ImFetchMediaFn;
  bumpMediaPriority?: ImBumpMediaPriorityFn;
  recoverExpiredMedia?: ImRecoverMediaFn;
  onOpenLightbox?: (msgId: string, resourceKey: string, loaded?: ImMediaImage) => void;
  clamped?: boolean;
  isEdited?: boolean;
}> = React.memo(function ImRichBlocksView({
  cacheScope,
  blocks,
  chatId,
  msgId,
  canSeeImages,
  canEmojiAssets,
  selfCtx,
  linkPreviews,
  fetchMedia,
  bumpMediaPriority,
  recoverExpiredMedia,
  onOpenLightbox,
  clamped,
  isEdited,
}) {
  return (
    <div className={`im-rich-blocks${clamped ? ' im-topic-text is-clamped' : ''}`} data-testid="im-rich-blocks">
      {blocks.map((b: ImRichBlock, idx: number) => {
        const isLastText = Boolean(isEdited && idx === blocks.length - 1 && (b.type === 'paragraph' || b.type === 'heading' || b.type === 'quote' || b.type === 'list_item'));
        const editedEl = isLastText ? (
          <span className="im-edited-note short" data-testid="im-edited-note">(已编辑)</span>
        ) : null;
        if (b.type === 'paragraph') {
          return (
            <p key={idx} className="im-rich-p">
              {renderRichSpans(b.spans, selfCtx, cacheScope, canEmojiAssets, linkPreviews)}
              {editedEl}
            </p>
          );
        }
        if (b.type === 'heading') {
          const lvl = Math.min(4, Math.max(1, b.level || 3));
          return (
            <div key={idx} className={`im-rich-h is-h${lvl}`}>
              {renderRichSpans(b.spans, selfCtx, cacheScope, canEmojiAssets, linkPreviews)}
              {editedEl}
            </div>
          );
        }
        if (b.type === 'quote') {
          return (
            <blockquote key={idx} className="im-rich-quote">
              {renderRichSpans(b.spans, selfCtx, cacheScope, canEmojiAssets, linkPreviews)}
              {editedEl}
            </blockquote>
          );
        }
        if (b.type === 'list_item') {
          return (
            <div key={idx} className="im-rich-li">
              <span className="im-rich-li-m" aria-hidden="true">{b.ordered ? `${b.index ?? 1}.` : '•'}</span>
              <span className="im-rich-li-b">
                {renderRichSpans(b.spans, selfCtx, cacheScope, canEmojiAssets, linkPreviews)}
                {editedEl}
              </span>
            </div>
          );
        }
        if (b.type === 'code_block') {
          return (
            <div key={idx} className="im-code-wrap" data-testid="im-code-block" onClick={(e) => e.stopPropagation()}>
              <CodeBlock node={makeCodeBlockNode(b.language, b.code)} />
            </div>
          );
        }
        if (b.type === 'divider') {
          return <hr key={idx} className="im-rich-hr" />;
        }
        if (b.type === 'image') {
          const att: ImAttachment = {
            kind: 'image',
            name: '图片',
            summary: '[图片]',
            resourceKey: b.resourceKey,
            ...(b.width ? { width: b.width } : {}),
            ...(b.height ? { height: b.height } : {}),
            ...(b.knownImageId ? { knownImageId: b.knownImageId } : {}),
          };
          return (
            <div key={idx} className="im-rich-img">
              {canSeeImages && chatId ? (
                <ChatImage
                  cacheScope={cacheScope}
                  att={att}
                  chatId={chatId}
                  msgId={msgId}
                  fetchMedia={fetchMedia}
                  bumpMediaPriority={bumpMediaPriority}
                  recoverExpiredMedia={recoverExpiredMedia}
                  onOpenLightbox={onOpenLightbox}
                />
              ) : (
                <AttachmentCard att={att} />
              )}
            </div>
          );
        }
        return null;
      })}
      {isEdited && blocks.length > 0 && !['paragraph', 'heading', 'quote', 'list_item'].includes(blocks[blocks.length - 1].type) ? (
        <span className="im-edited-note short" data-testid="im-edited-note">(已编辑)</span>
      ) : null}
    </div>
  );
});

/** 只读表情回应胶囊条（气泡内底部自适应半透明胶囊，直显前 5 位回应人名，原生 details 浮层展示完整名单最多 20 人，严禁点赞或写表态） */
const ImReactionsBar: React.FC<{
  reactions?: readonly ImReaction[];
  inBubble?: boolean;
  alignRight?: boolean;
  cacheScope?: string;
  canEmojiAssets?: boolean;
}> = React.memo(function ImReactionsBar({
  reactions,
  inBubble,
  alignRight,
  cacheScope,
  canEmojiAssets,
}) {
  if (!reactions || !reactions.length) return null;
  return (
    <div
      className={`im-reactions${inBubble ? ' is-in-bubble' : ''}${alignRight ? ' is-align-right' : ''}`}
      data-testid="im-reactions"
      aria-label="表情回应"
    >
      {reactions.map((r: ImReaction) => {
        const users: string[] = (r.users ?? []).slice(0, PLUGIN_IM_REACTION_USERS_MAX);
        const visibleUsers: string[] = users.slice(0, 5);
        const totalCount: number = Math.max(r.count, users.length);
        const extraCount: number = visibleUsers.length > 0 ? Math.max(0, totalCount - visibleUsers.length) : 0;
        const tip: string = users.length
          ? `${r.label || r.key}：${users.join('、')}${totalCount > users.length ? ` 等 ${totalCount} 人` : ''}`
          : `${r.label || r.key} ${r.count}`;
        const iconNode = canEmojiAssets && r.key && cacheScope ? (
          <ImEmojiImg scope={cacheScope} emojiKey={r.key} emoji={r.emoji} label={r.label} size="react" />
        ) : r.emoji ? (
          <span className="im-react-emo" aria-hidden="true">{r.emoji}</span>
        ) : (
          <span className="im-react-lbl">{r.label || r.key}</span>
        );
        return (
          <span
            key={r.key}
            className={`im-react-chip${r.isSelf ? ' is-self' : ''}${visibleUsers.length > 0 ? ' has-users' : ' short'}`}
            title={tip}
            data-testid="im-react-chip"
          >
            {iconNode}
            <i className="im-react-sep" aria-hidden="true" />
            {visibleUsers.length > 0 ? (
              <details
                className="im-react-more"
                data-testid={extraCount > 0 ? 'im-react-more' : 'im-react-detail'}
              >
                <summary className="im-react-sum" aria-label={`查看 ${r.label || r.key} 的全部 ${totalCount} 位回应成员`}>
                  <span className="im-react-names" data-testid="im-react-names">
                    {visibleUsers.join(', ')}
                  </span>
                  {extraCount > 0 ? (
                    <span className="im-react-more-sum">+{extraCount} 人</span>
                  ) : null}
                </summary>
                <div
                  className={`im-react-pop${alignRight ? ' is-right' : ''}`}
                  role="list"
                  aria-label={`${r.label || r.key} 回应成员`}
                  data-testid="im-react-pop"
                >
                  <div className="im-react-pop-hd">
                    <span className="im-react-pop-ic">{iconNode}</span>
                    <span>{r.label || r.key} · 共 {totalCount} 人</span>
                  </div>
                  <div className="im-react-pop-list">
                    {users.map((u, uIdx) => (
                      <span key={`${u}-${uIdx}`} className="im-react-pop-item" role="listitem">
                        <span className="im-react-pop-av" aria-hidden="true">{Array.from(u)[0] ?? '?'}</span>
                        <span className="im-react-pop-name">{u}</span>
                      </span>
                    ))}
                    {totalCount > users.length ? (
                      <span className="im-react-pop-rest">其余 {totalCount - users.length} 人可在原应用查看</span>
                    ) : null}
                  </div>
                </div>
              </details>
            ) : (
              <span className="im-react-num">{r.count}</span>
            )}
          </span>
        );
      })}
    </div>
  );
});

/** 会话列表单行（React.memo 隔离滚动与输入重绘，清洗预览 Markdown/豆腐块，桌面悬停预取，支持左栏右键置顶/免打扰） */
const ImChatRow: React.FC<{
  chat: ImChatSummary;
  isSelected: boolean;
  isContextTarget?: boolean;
  activeNav?: boolean;
  navIdx?: number;
  highlight?: string;
  fromSearch?: boolean;
  draftPreview?: string;
  cacheScope: string;
  canLocalMarkRead: boolean;
  onSelect: (chat: ImChatSummary, fromSearch: boolean) => void;
  onHoverNav?: (idx: number) => void;
  onPrefetch?: (chat: ImChatSummary) => void;
  onOpenContextMenu?: (chat: ImChatSummary, e: React.MouseEvent<HTMLButtonElement>) => void;
}> = React.memo(function ImChatRow({
  chat: c,
  isSelected,
  isContextTarget,
  activeNav,
  navIdx,
  highlight,
  fromSearch = false,
  draftPreview,
  cacheScope,
  canLocalMarkRead,
  onSelect,
  onHoverNav,
  onPrefetch,
  onOpenContextMenu,
}) {
  const timeText: string = listWhen(c.lastTs);
  const count: number = c.unreadHint === 'count' ? c.unreadCount : 0;
  const snip: string = cleanImPreviewText(chatPreview(c));
  const showThreadPrefix: boolean = Boolean(c.lastMessageInThread && snip && !snip.startsWith('回复话题：'));
  const cleanDraft: string = draftPreview ? cleanImPreviewText(draftPreview) : '';
  const showDraft: boolean = Boolean(!isSelected && !highlight && cleanDraft);
  return (
    <button
      type="button"
      className={`im-chat-row${isSelected ? ' on' : ''}${activeNav ? ' is-nav-active' : ''}${isContextTarget ? ' is-ctx-target' : ''}`}
      data-testid={`im-chat-row-${c.chatId}`}
      data-search-idx={navIdx}
      data-context-target={isContextTarget ? '1' : undefined}
      onMouseEnter={() => {
        if (navIdx !== undefined && onHoverNav) onHoverNav(navIdx);
        if (!fromSearch && onPrefetch) onPrefetch(c);
      }}
      onContextMenu={
        !fromSearch && onOpenContextMenu
          ? (e) => {
              e.preventDefault();
              onOpenContextMenu(c, e);
            }
          : undefined
      }
      onClick={() => onSelect(c, fromSearch)}
    >
      <ImAvatar scope={cacheScope} avatarKey={c.avatarKey} fallback={c.avatarFallback} tone={avatarToneIndex(c.chatId)}>
        <UnreadMark
          count={count}
          dot={c.dirty || c.unreadHint === 'dot'}
          muted={c.muted}
          localHint={canLocalMarkRead}
        />
      </ImAvatar>
      <div className="im-chat-meta">
        <div className="im-chat-top">
          <span className="im-chat-name">
            {highlight ? <HighlightText text={c.title} query={highlight} /> : c.title}
          </span>
          {c.chatType === 'topic' ? (
            <span className="im-mini-tag is-topic short" data-testid="im-topic-tag">
              话题
            </span>
          ) : null}
          {c.external ? <span className="im-mini-tag short">外部</span> : null}
          {c.peerKind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
          {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
        </div>
        <div className="im-chat-sub">
          <span className="im-chat-snip">
            {showDraft ? (
              <>
                <span className="im-draft-mark short" data-testid="im-draft-mark">[草稿]</span>
                {cleanDraft}
              </>
            ) : (
              <>
                {c.mention !== 'none' ? <span className="im-at-mark">{c.mention === 'all' ? '[@所有人]' : '[有人@我]'}</span> : null}
                {showThreadPrefix ? <span className="im-thread-snip-mark" data-testid="im-thread-snip-mark">回复话题：</span> : null}
                {highlight && snip ? <HighlightText text={snip} query={highlight} /> : snip}
              </>
            )}
          </span>
          {c.muted ? <BellOff className="im-mute-ic" aria-label="消息免打扰" /> : null}
        </div>
      </div>
    </button>
  );
});

/** 会话列表首次加载脉冲骨架屏 */
const ImListSkeleton: React.FC = React.memo(function ImListSkeleton() {
  return (
    <div className="im-list-skel" role="status" aria-label="正在加载会话列表" data-testid="im-list-skeleton">
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <div key={i} className="im-list-skel-row">
          <span className="im-list-skel-av" />
          <div className="im-list-skel-meta">
            <span className="im-skel-bar short" />
            <span className={`im-skel-bar${i % 2 === 0 ? ' mid' : ''}`} />
          </div>
        </div>
      ))}
    </div>
  );
});

/** 聊天消息流切会话脉冲骨架屏 */
const ImFeedSkeleton: React.FC = React.memo(function ImFeedSkeleton() {
  return (
    <div className="im-feed-skel" role="status" aria-label="正在加载消息" data-testid="im-feed-skeleton">
      {[0, 1, 2, 3, 4].map((i) => (
        <div key={i} className="im-feed-skel-row">
          <span className="im-feed-skel-av" />
          <div className="im-feed-skel-body">
            <span className="im-skel-bar short" />
            <span className={`im-feed-skel-bubble${i % 3 === 1 ? ' is-wide' : i % 3 === 2 ? ' is-short' : ''}`} />
          </div>
        </div>
      ))}
    </div>
  );
});

const ImFolderRow: React.FC<{
  folder: ImFolder;
  cacheScope: string;
  onEnter: (f: ImFolder) => void;
}> = React.memo(function ImFolderRow({ folder: f, cacheScope, onEnter }) {
  const words = folderPreview(f);
  const timeText: string = listWhen(f.lastTs);
  return (
    <button
      type="button"
      className="im-chat-row is-folder"
      data-testid={`im-folder-row-${f.folderId}`}
      onClick={() => onEnter(f)}
    >
      <ImAvatar scope={cacheScope} avatarKey={f.avatarKey} fallback={<Inbox />} tone={0} extra="is-folder">
        <UnreadMark count={f.unreadHint === 'count' ? f.unreadCount : 0} dot={f.unreadHint === 'dot'} muted />
      </ImAvatar>
      <div className="im-chat-meta">
        <div className="im-chat-top">
          <span className="im-chat-name">{f.title}</span>
          {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
        </div>
        <div className="im-chat-sub">
          <span className="im-chat-snip">
            {words.mention ? <span className="im-at-mark">{words.mention}</span> : null}
            {words.rest}
          </span>
        </div>
      </div>
    </button>
  );
});

/** 悬停栏更多菜单/手机操作条的扩展动作项（多选 / 编辑 / 撤回） */
interface ImMessageExtraAction {
  id: string;
  label: string;
  icon: React.ReactNode;
  onClick: (m: ImMessage) => void;
  danger?: boolean;
}

/** 单条消息气泡行（React.memo 隔离滚动、输入与局部操作态，消除桌面 60 帧掉帧） */
const ImMessageRow: React.FC<{
  message: ImMessage;
  merged: boolean;
  isGroupStart: boolean;
  isGroupEnd: boolean;
  isGroupChat: boolean;
  msgAlign: ImMessageAlign;
  selfCtx: ImSelfContext;
  inlineThreadReplies?: readonly ImThreadPreviewReply[];
  plainReplyCount?: number;
  firstPlainReplyMsgId?: string;
  extraActions?: readonly ImMessageExtraAction[];
  showDateDiv: boolean;
  showNewDivider?: boolean;
  linkPreviews?: ReadonlyMap<string, ImSummaryCard>;
  isActsOn: boolean;
  isFlashing: boolean;
  isDrawerActive: boolean;
  singlePane: boolean;
  cacheScope: string;
  selectedChatId: string;
  activeOpenUrl: string | null;
  openExternalLabel: string;
  canSeeImages: boolean;
  canDownloadFiles: boolean;
  canEmojiAssets: boolean;
  canMergeForwardDetail: boolean;
  canMessageReadState: boolean;
  canForwardMessage: boolean;
  canSend: boolean;
  canSendMarkdown?: boolean;
  canReply: boolean;
  selectMode: boolean;
  isSelectedForForward: boolean;
  isEditing: boolean;
  editDraft?: string;
  editMarkdown?: boolean;
  editSaving?: boolean;
  editFeedback?: { kind: 'error' | 'uncertain'; text: string } | null;
  downloadingKey: string;
  fetchMedia: ImFetchMediaFn;
  bumpMediaPriority?: ImBumpMediaPriorityFn;
  recoverExpiredMedia?: ImRecoverMediaFn;
  resolvePlayableMedia?: (
    chatId: string,
    msgId: string,
    att: ImAttachment,
    kind: 'audio' | 'media',
  ) => Promise<{ file?: ImMediaFile; reason?: string }>;
  fetchVideoCover?: (chatId: string, msgId: string, coverKey: string) => Promise<{ image?: ImMediaImage; reason?: string }>;
  onOpenProfile?: (target: ImProfileTarget) => void;
  onOpenLightbox: (msgId: string, resourceKey: string, loaded?: ImMediaImage) => void;
  onDownloadFile: (chatId: string, msgId: string, att: { resourceKey?: string; name?: string }) => void;
  onToggleActs: (msgId: string) => void;
  onToggleSelect?: (msgId: string, shiftKey?: boolean) => void;
  onJumpToMessage: (msgId: string) => void;
  onCopy: (m: ImMessage) => void;
  onReply: (m: ImMessage) => void;
  onForwardSingle?: (m: ImMessage) => void;
  onOpenForwardDetail?: (m: ImMessage) => void;
  onOpenReadDetail?: (m: ImMessage) => void;
  onEditChange?: (next: string) => void;
  onEditMarkdownChange?: (v: boolean) => void;
  onEditSave?: (m: ImMessage) => void;
  onEditCancel?: () => void;
  onOpenCoveyTopic?: (topic: ImCoveyTopic) => void;
  onToButler: (m: ImMessage) => void;
  onToNewTopic: (m: ImMessage) => void;
  onOpenThread: (m: ImMessage) => void;
  onRetryLocal: (msgId: string) => void;
  onDismissLocal: (msgId: string) => void;
  onRefresh: () => void;
}> = React.memo(function ImMessageRow({
  message: m,
  merged,
  isGroupStart,
  isGroupEnd,
  isGroupChat,
  msgAlign,
  selfCtx,
  inlineThreadReplies,
  plainReplyCount = 0,
  firstPlainReplyMsgId,
  extraActions,
  showDateDiv,
  showNewDivider,
  linkPreviews,
  isActsOn,
  isFlashing,
  isDrawerActive,
  singlePane,
  cacheScope,
  selectedChatId,
  activeOpenUrl,
  openExternalLabel,
  canSeeImages,
  canDownloadFiles,
  canEmojiAssets,
  canMergeForwardDetail,
  canMessageReadState,
  canForwardMessage,
  canSend,
  canSendMarkdown = false,
  canReply,
  selectMode,
  isSelectedForForward,
  isEditing,
  editDraft = '',
  editMarkdown = false,
  editSaving = false,
  editFeedback = null,
  downloadingKey,
  fetchMedia,
  bumpMediaPriority,
  recoverExpiredMedia,
  resolvePlayableMedia,
  fetchVideoCover,
  onOpenProfile,
  onOpenLightbox,
  onDownloadFile,
  onToggleActs,
  onToggleSelect,
  onJumpToMessage,
  onCopy,
  onReply,
  onForwardSingle,
  onOpenForwardDetail,
  onOpenReadDetail,
  onEditChange,
  onEditMarkdownChange,
  onEditSave,
  onEditCancel,
  onOpenCoveyTopic,
  onToButler,
  onToNewTopic,
  onOpenThread,
  onRetryLocal,
  onDismissLocal,
  onRefresh,
}) {
  const rowRef = useRef<HTMLElement>(null);
  const mainRef = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<HTMLDivElement>(null);
  const metaRef = useRef<HTMLDivElement>(null);
  const actsRef = useRef<HTMLDivElement>(null);
  const editTaRef = useRef<HTMLTextAreaElement>(null);
  const editComposingRef = useRef<boolean>(false);
  const hideTimerRef = useRef<number | null>(null);
  const [actsActive, setActsActive] = useState<boolean>(false);
  const [actsMoreOpen, setActsMoreOpen] = useState<boolean>(false);
  const [actsPos, setActsPos] = useState<{ placement: ImActionToolbarPlacement; left: number; top: number } | null>(null);

  useEffect(() => {
    if (!isEditing) return;
    setActsActive(false);
    setActsMoreOpen(false);
    window.requestAnimationFrame(() => {
      const ta = editTaRef.current;
      if (ta) {
        ta.focus();
        const len = ta.value.length;
        ta.setSelectionRange(len, len);
      }
    });
  }, [isEditing]);

  const hasRichCard: boolean = Boolean(!m.deleted && m.card);
  const hasSummaryCard: boolean = Boolean(!m.deleted && !m.card && m.summaryCard);
  const hasForwardCard: boolean = Boolean(hasSummaryCard && m.summaryCard?.variant === 'forward');
  const hasRichBlocks: boolean = Boolean(!m.deleted && !hasRichCard && !hasSummaryCard && m.richBlocks && m.richBlocks.length > 0);
  const isTopicRoot: boolean = Boolean(!m.deleted && isTopicRootMessage(m) && selectedChatId);
  const inlineImageKeys: Set<string> = useMemo(() => {
    const set = new Set<string>();
    if (hasRichBlocks && m.richBlocks) {
      for (const rb of m.richBlocks) {
        if (rb.type === 'image' && rb.resourceKey) set.add(rb.resourceKey);
      }
    }
    return set;
  }, [hasRichBlocks, m.richBlocks]);
  const extraLinkCards: ImSummaryCard[] = useMemo(
    () => (m.deleted ? [] : dedupeLinkCards(m.linkCards, m.summaryCard)),
    [m.deleted, m.linkCards, m.summaryCard],
  );
  const remainingAttachments: ImAttachment[] = useMemo(
    () => filterRedundantAttachments(m.attachments, hasSummaryCard ? m.summaryCard : undefined, inlineImageKeys),
    [hasSummaryCard, inlineImageKeys, m.attachments, m.summaryCard],
  );
  const imageAtts: ImAttachment[] = useMemo(
    () => remainingAttachments.filter((att: ImAttachment) => isImageKind(att) && Boolean(att.resourceKey || att.knownImageId)),
    [remainingAttachments],
  );
  const otherAtts: ImAttachment[] = useMemo(
    () => remainingAttachments.filter((att: ImAttachment) => !(isImageKind(att) && Boolean(att.resourceKey || att.knownImageId))),
    [remainingAttachments],
  );
  const when: string = formatImClock(m.createdAt);
  const localImgFiles: SayFile[] = (m.localFiles ?? []).filter((f: SayFile) => f.mime.startsWith('image/'));
  const hasVisibleText: boolean = Boolean(
    !hasSummaryCard && !hasRichBlocks && !m.deleted && !isAttachmentPlaceholder(m.text, m.attachments) && m.text,
  );
  const showBubble: boolean = !hasRichCard && (
    m.deleted
    || hasForwardCard
    || Boolean(m.replyTo)
    || hasRichBlocks
    || hasVisibleText
    || remainingAttachments.length > 0
    || localImgFiles.length > 0
  );
  const hasReactions: boolean = Boolean(!m.deleted && m.reactions && m.reactions.length > 0);
  const bareMedia = classifyBareMedia(m, {
    hasRichBlocks,
    hasVisibleText,
    hasThreadInline: isTopicRoot,
    imageAtts,
    otherAttsCount: otherAtts.length,
    localImagesCount: localImgFiles.length,
  });
  const editedOutsideBubble: boolean = Boolean(!m.deleted && m.isEdited && !showBubble);
  const mirrored: boolean = Boolean(m.sender.isSelf && !hasRichCard && msgAlign === 'between');
  const showSenderLine: boolean = Boolean(isGroupChat && isGroupStart);

  // 合并转发与常规气泡：激活悬停时执行 3 级防裁切定位，失活后延迟释放 ResizeObserver
  const measureToolbar = useCallback((): void => {
    if (singlePane) return;
    const rowEl = rowRef.current;
    const mainEl = mainRef.current;
    const anchorEl = anchorRef.current;
    const actsEl = actsRef.current;
    if (!rowEl || !mainEl || !anchorEl || !actsEl) return;
    const origin = rowEl.getBoundingClientRect();
    const mainRect = mainEl.getBoundingClientRect();
    const bubbleRect = anchorEl.getBoundingClientRect();
    if (bubbleRect.width <= 0 && bubbleRect.height <= 0) return;
    const metaRect = metaRef.current ? metaRef.current.getBoundingClientRect() : null;
    const toolbarWidth = actsEl.offsetWidth || 104;
    const toolbarHeight = actsEl.offsetHeight || 26;
    const next = computeActionToolbarPlacement({
      origin,
      main: mainRect,
      bubble: bubbleRect,
      meta: metaRect,
      toolbarWidth,
      toolbarHeight,
      mirrored,
    });
    setActsPos((prev) =>
      prev && prev.placement === next.placement && prev.left === next.left && prev.top === next.top ? prev : next,
    );
  }, [mirrored, singlePane]);

  useLayoutEffect(() => {
    if (singlePane || (!actsActive && !actsMoreOpen)) return undefined;
    measureToolbar();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => measureToolbar());
    if (mainRef.current) ro.observe(mainRef.current);
    if (anchorRef.current) ro.observe(anchorRef.current);
    if (actsRef.current) ro.observe(actsRef.current);
    const onResize = (): void => measureToolbar();
    window.addEventListener('resize', onResize, { passive: true });
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', onResize);
    };
  }, [actsActive, actsMoreOpen, measureToolbar, singlePane]);

  useEffect(() => () => {
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
  }, []);

  const onRowEnter = (): void => {
    if (singlePane) return;
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
    setActsActive(true);
  };

  const onRowLeave = (): void => {
    if (singlePane || actsMoreOpen) return;
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      setActsActive(false);
      setActsPos(null);
    }, 180);
  };

  const previewReplies: readonly ImThreadPreviewReply[] =
    inlineThreadReplies && inlineThreadReplies.length > 0
      ? inlineThreadReplies.slice(-5)
      : (m.threadPreview ?? []).slice(-5);
  const totalThreadReplies: number = Math.max(m.replyCount ?? 0, previewReplies.length);
  const hiddenThreadReplies: number = Math.max(0, totalThreadReplies - previewReplies.length);

  const renderThreadInline = (outside: boolean): React.ReactNode => {
    if (!isTopicRoot) return null;
    return (
      <div className={`im-thread-inline${outside ? ' is-outside' : ''}${isDrawerActive ? ' is-active' : ''}`}>
        <div className="im-thread-inline-hd">
          {hiddenThreadReplies > 0 && previewReplies.length > 0 ? (
            <button
              type="button"
              className="im-thread-inline-older"
              onClick={(e) => {
                e.stopPropagation();
                onOpenThread(m);
              }}
            >
              查看更早 {hiddenThreadReplies} 条回复
            </button>
          ) : null}
          <span className="im-thread-inline-rule" aria-hidden="true" />
        </div>
        {previewReplies.length > 0 ? (
          <div className="im-thread-inline-list">
            {previewReplies.map((pr: ImThreadPreviewReply) => (
              <button
                key={pr.msgId}
                type="button"
                className="im-thread-inline-item"
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenThread(m);
                }}
              >
                <ImAvatar
                  scope={cacheScope}
                  avatarKey={pr.sender.avatarKey}
                  fallback={Array.from(pr.sender.name || '?')[0] ?? '?'}
                  tone={avatarToneIndex(pr.sender.id || pr.sender.name)}
                  size="xs"
                />
                <span className="im-thread-inline-txt">
                  <span className="im-thread-inline-who">{pr.sender.name}</span>
                  <span>{pr.text || (pr.hasImage ? '[图片]' : '回复了话题')}</span>
                </span>
              </button>
            ))}
          </div>
        ) : (
          <div className="im-thread-inline-summary">
            {m.threadPreviewAvatars && m.threadPreviewAvatars.length > 0 ? (
              <span className="im-thread-avs" aria-hidden="true">
                {m.threadPreviewAvatars.slice(0, 3).map((avKey, avIdx) => (
                  <ImAvatar
                    key={`${avKey}-${avIdx}`}
                    scope={cacheScope}
                    avatarKey={avKey}
                    fallback="·"
                    tone={avatarToneIndex(avKey || String(avIdx))}
                    size="xs"
                  />
                ))}
              </span>
            ) : null}
            <span className="im-thread-label">
              {totalThreadReplies > 0 ? `${totalThreadReplies} 条话题回复` : '查看话题'}
            </span>
            {m.latestReplyTs ? (
              <span className="im-thread-ts short">{formatImClock(m.latestReplyTs)}</span>
            ) : null}
          </div>
        )}
        <button
          type="button"
          className="im-thread-inline-open"
          data-testid={`im-thread-pill-${m.msgId}`}
          onClick={(e) => {
            e.stopPropagation();
            onOpenThread(m);
          }}
        >
          <MessageCircle className="im-thread-ic" aria-hidden="true" />
          <span>回复话题</span>
          {totalThreadReplies > 0 && previewReplies.length > 0 ? (
            <span className="im-thread-inline-n short">{totalThreadReplies}</span>
          ) : null}
          <ChevronRight className="im-thread-chev" aria-hidden="true" />
        </button>
      </div>
    );
  };

  const bubbleClasses: string = [
    'im-msg-bubble',
    m.deleted ? 'is-deleted' : '',
    hasForwardCard ? 'is-forward-bubble' : '',
    bareMedia !== 'none' && !isEditing ? 'is-bare-media' : '',
    bareMedia === 'image' && !isEditing ? 'is-bare-image' : '',
    bareMedia === 'sticker' && !isEditing ? 'is-bare-sticker' : '',
    isTopicRoot ? 'has-thread-inline' : '',
    isEditing ? 'is-editing-bubble' : '',
  ].filter(Boolean).join(' ');

  const confirmed: boolean = isConfirmedImMessage(m);
  const selectable: boolean = Boolean(selectMode && !m.deleted && confirmed);
  const showReadRing: boolean = Boolean(
    canMessageReadState && m.sender.isSelf && !m.deleted && confirmed && !isEditing && m.readState,
  );
  const editBytes: number = isEditing ? utf8ByteLength(editDraft.trim()) : 0;
  const editTooLarge: boolean = editBytes > IM_EDIT_TEXT_MAX_BYTES;
  const editEmpty: boolean = !editDraft.trim();
  const longPressTimerRef = useRef<number | null>(null);
  const longPressOriginRef = useRef<{ x: number; y: number } | null>(null);

  const clearLongPress = useCallback((): void => {
    if (longPressTimerRef.current !== null) {
      window.clearTimeout(longPressTimerRef.current);
      longPressTimerRef.current = null;
    }
    longPressOriginRef.current = null;
  }, []);

  useEffect(() => clearLongPress, [clearLongPress]);

  const onRowPointerDown = useCallback(
    (e: React.PointerEvent<HTMLElement>): void => {
      if (!singlePane || selectMode || isEditing || m.deleted || !confirmed) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const target = e.target as HTMLElement | null;
      if (target?.closest('a, button, input, textarea, summary')) return;
      clearLongPress();
      longPressOriginRef.current = { x: e.clientX, y: e.clientY };
      longPressTimerRef.current = window.setTimeout(() => {
        longPressTimerRef.current = null;
        onToggleActs(m.msgId);
      }, 450);
    },
    [clearLongPress, confirmed, isEditing, m.deleted, m.msgId, onToggleActs, selectMode, singlePane],
  );

  const onRowPointerMove = useCallback(
    (e: React.PointerEvent<HTMLElement>): void => {
      const origin = longPressOriginRef.current;
      if (!origin || longPressTimerRef.current === null) return;
      if (Math.hypot(e.clientX - origin.x, e.clientY - origin.y) > 10) {
        clearLongPress();
      }
    },
    [clearLongPress],
  );

  if (m.deleted) {
    return (
      <>
        {showDateDiv ? (
          <div className="im-date-div" data-testid="im-date-div">
            <span>{dateDividerLabel(m.createdAt)}</span>
          </div>
        ) : null}
        <div
          className="im-sys-row is-recalled"
          data-testid="im-msg-recalled"
          data-msg-id={m.msgId}
          role="note"
        >
          <span className="im-sys-note">
            {m.sender.isSelf ? '你撤回了一条消息' : `${m.sender.name || '成员'} 撤回了一条消息`}
          </span>
        </div>
      </>
    );
  }

  return (
    <>
      {showDateDiv && showNewDivider ? (
        <div className="im-date-div is-new" data-testid="im-new-msg-divider">
          <span>{dateDividerLabel(m.createdAt)} · 以下为新消息</span>
        </div>
      ) : (
        <>
          {showDateDiv ? (
            <div className="im-date-div" data-testid="im-date-div">
              <span>{dateDividerLabel(m.createdAt)}</span>
            </div>
          ) : null}
          {showNewDivider ? (
            <div className="im-new-msg-div" data-testid="im-new-msg-divider">
              <span>以下为新消息</span>
            </div>
          ) : null}
        </>
      )}
      <article
        ref={rowRef}
        className={[
          'im-msg-item',
          m.sender.isSelf && !hasRichCard ? 'is-self' : '',
          hasRichCard ? 'has-card' : '',
          isGroupStart ? 'is-group-start' : '',
          isGroupEnd ? 'is-group-end' : '',
          merged ? 'is-merged' : '',
          !isGroupChat ? 'is-dm' : '',
          isActsOn || actsMoreOpen ? 'acts-on' : '',
          isFlashing ? 'is-flash' : '',
          isEditing ? 'is-editing' : '',
          selectable ? 'is-select-mode' : '',
          selectable && isSelectedForForward ? 'is-picked' : '',
        ].filter(Boolean).join(' ')}
        data-testid="im-msg-item"
        data-msg-id={m.msgId}
        data-group-start={isGroupStart ? '1' : '0'}
        data-group-end={isGroupEnd ? '1' : '0'}
        data-local-status={m.localStatus || undefined}
        onMouseEnter={selectMode || isEditing ? undefined : onRowEnter}
        onMouseLeave={selectMode || isEditing ? undefined : onRowLeave}
        onFocus={selectMode || isEditing ? undefined : onRowEnter}
        onPointerDown={onRowPointerDown}
        onPointerMove={onRowPointerMove}
        onPointerUp={clearLongPress}
        onPointerCancel={clearLongPress}
        onClick={
          selectable
            ? (e) => onToggleSelect?.(m.msgId, e.shiftKey)
            : undefined
        }
      >
        {selectable ? (
          <button
            type="button"
            className={`im-row-chk-btn${isSelectedForForward ? ' is-on' : ''}`}
            aria-label={isSelectedForForward ? '取消选择该消息' : '选择该消息'}
            aria-pressed={isSelectedForForward}
            data-testid={`im-select-chk-${m.msgId}`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleSelect?.(m.msgId, e.shiftKey);
            }}
          >
            <span className={`im-chk-box${isSelectedForForward ? ' is-on' : ''}`} aria-hidden="true">
              {isSelectedForForward ? <Check /> : null}
            </span>
          </button>
        ) : null}
        {!isGroupStart ? (
          <span className="im-msg-av-slot" aria-hidden="true" />
        ) : (
          <div className="im-msg-av-col">
            {onOpenProfile && m.sender.id ? (
              <button
                type="button"
                className="im-av-trigger"
                aria-label={`查看 ${m.sender.name} 的资料卡`}
                data-testid={`im-msg-av-btn-${m.msgId}`}
                onClick={(e) => {
                  e.stopPropagation();
                  const rect = e.currentTarget.getBoundingClientRect();
                  onOpenProfile({
                    userId: m.sender.id,
                    name: m.sender.name,
                    avatarKey: m.sender.avatarKey,
                    isBot: m.sender.kind === 'bot',
                    isSelf: m.sender.isSelf,
                    anchorRect: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom },
                  });
                }}
              >
                <ImAvatar
                  scope={cacheScope}
                  avatarKey={m.sender.avatarKey}
                  fallback={Array.from(m.sender.name)[0] ?? '?'}
                  tone={avatarToneIndex(m.sender.id || m.sender.name)}
                  size="sm"
                  priority={IM_BLOB_PRIO.VISIBLE_CHAT}
                />
              </button>
            ) : (
              <ImAvatar
                scope={cacheScope}
                avatarKey={m.sender.avatarKey}
                fallback={Array.from(m.sender.name)[0] ?? '?'}
                tone={avatarToneIndex(m.sender.id || m.sender.name)}
                size="sm"
                priority={IM_BLOB_PRIO.VISIBLE_CHAT}
              />
            )}
          </div>
        )}

        <div ref={mainRef} className="im-msg-body-wrap">
          {showSenderLine ? (
            <div ref={metaRef} className="im-msg-who">
              <span className="im-msg-sender">{m.sender.name}</span>
              {m.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
              {when ? <span className="im-time-tag im-msg-meta-time short">{when}</span> : null}
            </div>
          ) : null}

          {hasRichCard && m.card ? (
            <div ref={anchorRef} className="im-msg-anchor is-card">
              <ImCardView
                card={m.card}
                openUrl={m.openUrl || activeOpenUrl}
                openExternalLabel={openExternalLabel}
                renderImage={
                  canSeeImages && selectedChatId
                    ? (blk: Extract<ImCardBlock, { type: 'image' }>) =>
                        blk.resourceKey || blk.knownImageId ? (
                          <ChatImage
                            cacheScope={cacheScope}
                            att={{
                              kind: 'image',
                              name: blk.alt || '图片',
                              summary: blk.alt || '[图片]',
                              ...(blk.resourceKey ? { resourceKey: blk.resourceKey } : {}),
                              ...(blk.knownImageId ? { knownImageId: blk.knownImageId } : {}),
                            }}
                            chatId={selectedChatId}
                            msgId={m.msgId}
                            aspectRatio={blk.aspectRatio}
                            cardImage={{
                              ...(blk.width !== undefined ? { width: blk.width } : {}),
                              ...(blk.height !== undefined ? { height: blk.height } : {}),
                              ...(blk.fit ? { fit: blk.fit } : {}),
                              ...(blk.radius !== undefined ? { radius: blk.radius } : {}),
                              ...(blk.compact ? { compact: true } : {}),
                              ...(blk.preview !== undefined ? { preview: blk.preview } : {}),
                              ...(blk.naturalWidth !== undefined ? { naturalWidth: blk.naturalWidth } : {}),
                              ...(blk.naturalHeight !== undefined ? { naturalHeight: blk.naturalHeight } : {}),
                            }}
                            fetchMedia={fetchMedia}
                            bumpMediaPriority={bumpMediaPriority}
                            recoverExpiredMedia={recoverExpiredMedia}
                            onOpenLightbox={blk.preview === false ? undefined : onOpenLightbox}
                          />
                        ) : null
                    : undefined
                }
                renderRich={(richBlocks) => (
                  <ImRichBlocksView
                    cacheScope={cacheScope}
                    blocks={richBlocks}
                    chatId={selectedChatId}
                    msgId={m.msgId}
                    canSeeImages={canSeeImages}
                    canEmojiAssets={canEmojiAssets}
                    selfCtx={selfCtx}
                    linkPreviews={linkPreviews}
                    fetchMedia={fetchMedia}
                    bumpMediaPriority={bumpMediaPriority}
                    recoverExpiredMedia={recoverExpiredMedia}
                    onOpenLightbox={onOpenLightbox}
                  />
                )}
                renderFile={(blk: Extract<ImCardBlock, { type: 'file' }>) => {
                  const dlKey = `${m.msgId}:${blk.resourceKey ?? blk.name}`;
                  return (
                    <AttachmentCard
                      att={{
                        kind: 'file',
                        name: blk.name,
                        summary: blk.summary || blk.name,
                        sizeBytes: blk.sizeBytes,
                        resourceKey: blk.resourceKey,
                      }}
                      canDownload={Boolean(canDownloadFiles && blk.resourceKey && selectedChatId)}
                      downloading={downloadingKey === dlKey}
                      onDownload={() => {
                        if (selectedChatId && blk.resourceKey) {
                          onDownloadFile(selectedChatId, m.msgId, blk);
                        }
                      }}
                    />
                  );
                }}
              />
            </div>
          ) : null}

          {hasSummaryCard && !hasForwardCard && m.summaryCard ? (
            <div ref={!showBubble ? anchorRef : undefined} className="im-msg-anchor">
              <ImSummaryCardView card={m.summaryCard} />
            </div>
          ) : null}

          {showBubble ? (
            <div className="im-bubble-stage">
              <div ref={anchorRef} className={bubbleClasses} data-bare-media={bareMedia !== 'none' && !isEditing ? bareMedia : undefined}>
                {m.replyTo ? (
                  <button
                    type="button"
                    className="im-msg-quote"
                    data-testid="im-msg-quote"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (m.replyTo?.msgId) onJumpToMessage(m.replyTo.msgId);
                    }}
                  >
                    <span className="im-msg-quote-txt">
                      回复 {m.replyTo.senderName ? `${m.replyTo.senderName}：` : ''}
                      {cleanImPreviewText(m.replyTo.snippet) || '一条消息'}
                    </span>
                  </button>
                ) : null}

                {isEditing ? (
                  <div
                    className="im-inline-editor"
                    data-testid="im-inline-editor"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <textarea
                      ref={editTaRef}
                      className="im-inline-edit-ta"
                      rows={Math.min(6, Math.max(2, editDraft.split('\n').length))}
                      value={editDraft}
                      disabled={editSaving || editFeedback?.kind === 'uncertain'}
                      aria-label="编辑消息内容"
                      data-testid="im-inline-edit-input"
                      onCompositionStart={() => { editComposingRef.current = true; }}
                      onCompositionEnd={() => { editComposingRef.current = false; }}
                      onChange={(e) => onEditChange?.(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.nativeEvent.isComposing || editComposingRef.current || e.keyCode === 229) return;
                        if (e.key === 'Escape' && !editSaving) {
                          e.preventDefault();
                          onEditCancel?.();
                        } else if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !editSaving && !editEmpty && !editTooLarge) {
                          e.preventDefault();
                          onEditSave?.(m);
                        }
                      }}
                    />
                    {editTooLarge ? (
                      <div className="im-write-feedback is-error" role="alert">
                        <AlertTriangle aria-hidden="true" />
                        <span>正文超过 12 KB 上限，请精简后再保存</span>
                      </div>
                    ) : null}
                    {editFeedback ? (
                      <div
                        className={`im-write-feedback is-${editFeedback.kind}`}
                        role="alert"
                        data-testid={`im-edit-feedback-${editFeedback.kind}`}
                      >
                        <AlertTriangle aria-hidden="true" />
                        <span>{editFeedback.text}</span>
                      </div>
                    ) : null}
                    <div className="im-inline-edit-bar">
                      <span className="im-inline-edit-hint">
                        {canSendMarkdown ? (
                          <button
                            type="button"
                            className={`im-md-btn is-sm${editMarkdown ? ' is-active' : ''}`}
                            aria-pressed={editMarkdown}
                            aria-label="切换 Markdown 格式编辑"
                            title={editMarkdown ? 'Markdown 格式已开启（点击切回纯文本）' : '切换为 Markdown 格式发送'}
                            data-testid="im-edit-md-toggle"
                            onClick={() => onEditMarkdownChange?.(!editMarkdown)}
                          >
                            Aa
                          </button>
                        ) : null}
                        {m.mentions.length > 0 ? '保留正文中的 @ 提及 · ' : ''}
                        Esc 取消 · ⌘/Ctrl+Enter 保存
                      </span>
                      <div className="im-inline-edit-acts">
                        {editFeedback?.kind === 'uncertain' ? (
                          <>
                            <button
                              type="button"
                              className="im-dlg-cancel sm"
                              onClick={() => {
                                onRefresh();
                                onEditCancel?.();
                              }}
                            >
                              刷新核对
                            </button>
                            <button
                              type="button"
                              className="im-send-btn sm"
                              onClick={() => onEditCancel?.()}
                            >
                              关闭
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="im-dlg-cancel sm"
                              disabled={editSaving}
                              data-testid="im-edit-cancel-btn"
                              onClick={() => onEditCancel?.()}
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              className="im-send-btn sm"
                              disabled={editSaving || editEmpty || editTooLarge}
                              data-testid="im-edit-save-btn"
                              onClick={() => onEditSave?.(m)}
                            >
                              {editSaving ? '保存中…' : '保存'}
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  </div>
                ) : hasForwardCard && m.summaryCard ? (
                  <ImSummaryCardView
                    card={m.summaryCard}
                    onOpenForward={
                      canMergeForwardDetail && selectedChatId && onOpenForwardDetail
                        ? () => onOpenForwardDetail(m)
                        : undefined
                    }
                  />
                ) : hasRichBlocks && m.richBlocks ? (
                  <ImRichBlocksView
                    cacheScope={cacheScope}
                    blocks={m.richBlocks}
                    chatId={selectedChatId}
                    msgId={m.msgId}
                    canSeeImages={canSeeImages}
                    canEmojiAssets={canEmojiAssets}
                    selfCtx={selfCtx}
                    linkPreviews={linkPreviews}
                    fetchMedia={fetchMedia}
                    bumpMediaPriority={bumpMediaPriority}
                    recoverExpiredMedia={recoverExpiredMedia}
                    onOpenLightbox={onOpenLightbox}
                    isEdited={Boolean(m.isEdited)}
                  />
                ) : !hasVisibleText ? (
                  m.isEdited ? <span className="im-edited-note short" data-testid="im-edited-note">(已编辑)</span> : null
                ) : (
                  <ImPlainMessageBody
                    text={m.text}
                    mentions={m.mentions}
                    selfCtx={selfCtx}
                    linkPreviews={linkPreviews}
                    isEdited={Boolean(m.isEdited)}
                  />
                )}

                {!isEditing && m.localStatus && localImgFiles.length > 0 ? (
                  <div className={bareMedia !== 'none' ? 'im-att-list is-bare' : 'im-att-list'}>
                    <div className="im-local-imgs">
                      {localImgFiles.map((f: SayFile) => {
                        const loc = localImage(f.id);
                        return loc ? (
                          <img key={f.id} src={loc.src} alt={f.name} className="im-local-img" />
                        ) : (
                          <AttachmentCard
                            key={f.id}
                            att={{ kind: 'image', name: f.name, sizeBytes: f.size, summary: f.name }}
                          />
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                {!isEditing && remainingAttachments.length > 0 && !(m.localStatus && localImgFiles.length === m.attachments.length) ? (
                  <div className={bareMedia !== 'none' ? 'im-att-list is-bare' : 'im-att-list'}>
                    {imageAtts.length > 0 && !(m.localStatus && localImgFiles.length > 0) ? (
                      <div className={imageAtts.length > 1 ? 'im-att-imgs is-multi' : 'im-att-imgs'}>
                        {imageAtts.map((att: ImAttachment, aIdx: number) =>
                          canSeeImages && selectedChatId ? (
                            <ChatImage
                              key={`${att.resourceKey}-${aIdx}`}
                              cacheScope={cacheScope}
                              att={att}
                              chatId={selectedChatId}
                              msgId={m.msgId}
                              sticker={att.kind === 'sticker'}
                              inMulti={imageAtts.length > 1}
                              fetchMedia={fetchMedia}
                              bumpMediaPriority={bumpMediaPriority}
                              recoverExpiredMedia={recoverExpiredMedia}
                              onOpenLightbox={onOpenLightbox}
                            />
                          ) : (
                            <AttachmentCard key={`${att.resourceKey}-${aIdx}`} att={att} />
                          ),
                        )}
                      </div>
                    ) : null}
                    {otherAtts.map((att: ImAttachment, aIdx: number) => {
                      if (m.localStatus && att.kind === 'image' && localImgFiles.length > 0) return null;
                      if (att.kind === 'audio' && resolvePlayableMedia && selectedChatId) {
                        return (
                          <ImAudioBubble
                            key={`aud:${att.resourceKey ?? aIdx}`}
                            att={att}
                            chatId={selectedChatId}
                            msgId={m.msgId}
                            canPlay={canDownloadFiles}
                            resolvePlayable={resolvePlayableMedia}
                          />
                        );
                      }
                      if ((att.kind === 'media' || att.kind === 'video') && resolvePlayableMedia && selectedChatId) {
                        return (
                          <ImVideoBubble
                            key={`vid:${att.resourceKey ?? aIdx}`}
                            att={att}
                            chatId={selectedChatId}
                            msgId={m.msgId}
                            canSeeImages={canSeeImages}
                            canDownloadFiles={canDownloadFiles}
                            fetchCoverImage={fetchVideoCover}
                            resolvePlayable={resolvePlayableMedia}
                            onDownloadFile={
                              canDownloadFiles && att.resourceKey
                                ? () => onDownloadFile(selectedChatId, m.msgId, att)
                                : undefined
                            }
                          />
                        );
                      }
                      const dlKey = `${m.msgId}:${att.resourceKey ?? att.name}`;
                      const downloadable: boolean = Boolean(
                        canDownloadFiles && att.kind === 'file' && att.resourceKey && selectedChatId,
                      );
                      return (
                        <AttachmentCard
                          key={aIdx}
                          att={att}
                          canDownload={downloadable}
                          downloading={downloadingKey === dlKey}
                          onDownload={
                            downloadable
                              ? () => onDownloadFile(selectedChatId, m.msgId, att)
                              : undefined
                          }
                        />
                      );
                    })}
                  </div>
                ) : null}

                {/* 表情回应内嵌在气泡内部底部，随自己/他人气泡自适应半透明底色 */}
                {!isEditing && hasReactions ? (
                  <ImReactionsBar
                    reactions={m.reactions}
                    inBubble
                    alignRight={m.sender.isSelf && !hasRichCard && msgAlign === 'between'}
                    cacheScope={cacheScope}
                    canEmojiAssets={canEmojiAssets}
                  />
                ) : null}

                {/* 真正的话题根消息在气泡内部底部加细分割线内联预览最新回复 */}
                {!isEditing ? renderThreadInline(false) : null}
              </div>

              {/* 仅本人发出的已同步非编辑消息，右下角外侧 4px 渲染 14×14px 三态已读环 */}
              {showReadRing ? (
                <ImReadRing
                  state={m.readState}
                  isGroupChat={isGroupChat}
                  onOpenDetail={isGroupChat && onOpenReadDetail ? () => onOpenReadDetail(m) : undefined}
                />
              ) : null}

              {/* 无发送人元信息行（单聊与连续消息）时，在气泡旁单行悬停展示时间，避免 32px 窄列折成多行 */}
              {!showSenderLine && when && !isEditing ? (
                <span className="im-msg-time short" data-testid="im-msg-time">{when}</span>
              ) : null}

              {/* 手机端消息旁克制操作入口（配合长按气泡展开），避免单击正文误触弹出整排操作按钮 */}
              {singlePane && !m.deleted && confirmed && !selectMode && !isEditing ? (
                <button
                  type="button"
                  className={`im-msg-m-more${isActsOn ? ' is-open' : ''}`}
                  aria-label="消息操作"
                  aria-expanded={isActsOn}
                  data-testid={`im-msg-more-${m.msgId}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onToggleActs(m.msgId);
                  }}
                >
                  <MoreHorizontal aria-hidden="true" />
                </button>
              ) : null}
            </div>
          ) : null}

          {!showBubble && !showSenderLine && when && !isEditing ? (
            <span className="im-msg-time is-below short" data-testid="im-msg-time">{when}</span>
          ) : null}

          {(() => {
            const resolvedCards: ImSummaryCard[] = [];
            if (linkPreviews && linkPreviews.size > 0 && !m.deleted && !m.card) {
              const seen = new Set<string>();
              if (m.summaryCard?.url) seen.add(m.summaryCard.url);
              for (const lc of extraLinkCards) {
                if (lc.url) seen.add(lc.url);
              }
              if (m.richBlocks?.length) {
                for (const blk of m.richBlocks) {
                  if (!('spans' in blk) || !Array.isArray(blk.spans)) continue;
                  for (const sp of blk.spans) {
                    if (sp.type === 'link' && sp.href && !seen.has(sp.href)) {
                      const hit = linkPreviews.get(sp.href);
                      if (hit) {
                        seen.add(sp.href);
                        resolvedCards.push(hit);
                      }
                    }
                  }
                }
              } else if (m.text && m.text.includes('http')) {
                for (const seg of splitMessageSegments(m.text, m.mentions)) {
                  if (seg.kind === 'url' && seg.href && !seen.has(seg.href)) {
                    const hit = linkPreviews.get(seg.href);
                    if (hit) {
                      seen.add(seg.href);
                      resolvedCards.push(hit);
                    }
                  }
                }
              }
            }
            const mergedCards: ImSummaryCard[] = [...extraLinkCards, ...resolvedCards].slice(0, 4);
            return mergedCards.length > 0 ? (
              <div className="im-link-cards" data-testid="im-link-cards">
                {mergedCards.map((lc: ImSummaryCard, idx: number) => (
                  <ImSummaryCardView key={lc.url || `${lc.title}-${idx}`} card={lc} />
                ))}
              </div>
            ) : null;
          })()}

          {editedOutsideBubble ? (
            <span className="im-edited-note is-block short" data-testid="im-edited-note">(已编辑)</span>
          ) : null}

          {!showBubble && hasReactions ? (
            <ImReactionsBar
              reactions={m.reactions}
              alignRight={m.sender.isSelf && !hasRichCard && msgAlign === 'between'}
              cacheScope={cacheScope}
              canEmojiAssets={canEmojiAssets}
            />
          ) : null}
          {!showBubble ? renderThreadInline(true) : null}

          {!m.deleted && m.coveyTopic ? (
            <div className="im-covey-topic-row">
              <ImCoveyTopicBadge topic={m.coveyTopic} onOpen={onOpenCoveyTopic} />
            </div>
          ) : null}

          {/* 普通群普通引用回复计数（非话题根）：极简蓝字轻提示，不吞掉主时间线回复 */}
          {!m.deleted && !isTopicRoot && plainReplyCount > 0 ? (
            <button
              type="button"
              className="im-plain-reply-link"
              data-testid={`im-plain-reply-${m.msgId}`}
              onClick={(e) => {
                e.stopPropagation();
                if (firstPlainReplyMsgId) onJumpToMessage(firstPlainReplyMsgId);
                else if (selectedChatId) onOpenThread(m);
              }}
            >
              <MessageCircle aria-hidden="true" />
              <span>{plainReplyCount} 条回复</span>
            </button>
          ) : null}

          {m.localStatus ? (
            <div
              className={`im-send-state is-${m.localStatus}`}
              data-testid={`im-send-state-${m.localStatus}`}
              role={m.localStatus === 'uncertain' || m.localStatus === 'not_sent' ? 'alert' : 'status'}
            >
              {m.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
              {m.localStatus === 'uncertain' || m.localStatus === 'not_sent' ? (
                <AlertTriangle aria-hidden="true" />
              ) : null}
              <span>{m.statusNote}</span>
              {m.localStatus === 'not_sent' ? (
                <>
                  <button
                    type="button"
                    className="im-send-act"
                    onClick={(e) => {
                      e.stopPropagation();
                      onRetryLocal(m.msgId);
                    }}
                  >
                    <RotateCcw aria-hidden="true" />
                    <span>重试</span>
                  </button>
                  <button
                    type="button"
                    className="im-send-act"
                    onClick={(e) => {
                      e.stopPropagation();
                      onDismissLocal(m.msgId);
                    }}
                  >
                    <Trash2 aria-hidden="true" />
                    <span>删除</span>
                  </button>
                </>
              ) : null}
              {m.localStatus === 'uncertain' ? (
                <button
                  type="button"
                  className="im-send-act"
                  onClick={(e) => {
                    e.stopPropagation();
                    onRefresh();
                  }}
                >
                  <RefreshCw aria-hidden="true" />
                  <span>刷新核对</span>
                </button>
              ) : null}
            </div>
          ) : null}
        </div>

        {/* 紧凑 26px 悬停快捷操作栏：挂在行根按 3 级防裁切定位紧贴气泡边缘；多选或编辑态隐藏 */}
        {!m.deleted && confirmed && !selectMode && !isEditing ? (
          <div
            ref={actsRef}
            className="im-msg-acts"
            data-testid="im-msg-acts"
            data-placement={!singlePane && actsPos ? actsPos.placement : undefined}
            style={!singlePane && actsPos ? { left: `${actsPos.left}px`, top: `${actsPos.top}px`, right: 'auto' } : undefined}
          >
            {canSend && canReply && selectedChatId ? (
              <button
                type="button"
                className="im-act-link"
                data-testid="im-act-reply"
                aria-label="引用回复"
                title="引用回复"
                onClick={(e) => {
                  e.stopPropagation();
                  onReply(m);
                }}
              >
                <CornerUpLeft aria-hidden="true" />
                <span className="im-act-lbl">引用回复</span>
              </button>
            ) : null}
            {canForwardMessage && selectedChatId && onForwardSingle ? (
              <button
                type="button"
                className="im-act-link"
                data-testid="im-act-forward"
                aria-label="转发"
                title="转发"
                onClick={(e) => {
                  e.stopPropagation();
                  onForwardSingle(m);
                }}
              >
                <Forward aria-hidden="true" />
                <span className="im-act-lbl">转发</span>
              </button>
            ) : null}
            <button
              type="button"
              className="im-act-link"
              data-testid="im-act-copy"
              aria-label="复制"
              title="复制"
              onClick={(e) => {
                e.stopPropagation();
                onCopy(m);
              }}
            >
              <Copy aria-hidden="true" />
              <span className="im-act-lbl">复制</span>
            </button>
            <button
              type="button"
              className="im-act-link"
              data-testid="im-act-to-butler"
              aria-label="转给管家"
              title="转给管家"
              onClick={(e) => {
                e.stopPropagation();
                onToButler(m);
              }}
            >
              <Send aria-hidden="true" />
              <span className="im-act-lbl">转给管家</span>
            </button>
            <button
              type="button"
              className="im-act-link"
              data-testid="im-act-to-new"
              aria-label="开新话题"
              title="开新话题"
              onClick={(e) => {
                e.stopPropagation();
                onToNewTopic(m);
              }}
            >
              <MessageSquarePlus aria-hidden="true" />
              <span className="im-act-lbl">开新话题</span>
            </button>
            {extraActions && extraActions.length > 0 ? (
              singlePane ? (
                extraActions.map((act) => (
                  <button
                    key={act.id}
                    type="button"
                    className={`im-act-link${act.danger ? ' is-danger' : ''}`}
                    data-testid={`im-act-${act.id}`}
                    aria-label={act.label}
                    title={act.label}
                    onClick={(e) => {
                      e.stopPropagation();
                      act.onClick(m);
                    }}
                  >
                    {act.icon}
                    <span className="im-act-lbl">{act.label}</span>
                  </button>
                ))
              ) : (
                <div className="im-act-more-wrap">
                  <button
                    type="button"
                    className="im-act-link"
                    data-testid="im-act-more"
                    aria-label="更多操作"
                    title="更多操作"
                    aria-expanded={actsMoreOpen}
                    onClick={(e) => {
                      e.stopPropagation();
                      setActsMoreOpen((v) => !v);
                    }}
                  >
                    <MoreHorizontal aria-hidden="true" />
                    <span className="im-act-lbl">更多</span>
                  </button>
                  {actsMoreOpen ? (
                    <div className="im-act-more-menu" role="menu" data-testid="im-act-more-menu">
                      {extraActions.map((act) => (
                        <button
                          key={act.id}
                          type="button"
                          role="menuitem"
                          data-testid={`im-act-${act.id}`}
                          className={`im-act-more-item${act.danger ? ' is-danger' : ''}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setActsMoreOpen(false);
                            act.onClick(m);
                          }}
                        >
                          {act.icon}
                          <span>{act.label}</span>
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              )
            ) : null}
          </div>
        ) : null}
      </article>
    </>
  );
});

interface ImComposerHandle {
  focus: () => void;
  setText: (text: string) => void;
  openMention: () => void;
  openTopicComposer: () => void;
  addFiles: (files: FileList | File[]) => void;
}

interface ImComposerProps {
  appKey: string;
  openExternalLabel: string;
  cacheScope: string;
  draftKey: string;
  selectedChatId: string;
  activeChatTitle: string;
  draftDmTitle: string;
  activeOpenUrl: string | null;
  desktop: boolean;
  isGroupChat: boolean;
  isTopicMode: boolean;
  canSend: boolean;
  canSendText: boolean;
  canSendMarkdown: boolean;
  canSendImage: boolean;
  canSendFile: boolean;
  canMentions: boolean;
  allowMentionAll: boolean;
  canReplyInThread: boolean;
  canEmojiCatalog: boolean;
  canEmojiAssets: boolean;
  emojiCatalog: readonly ImEmojiCatalogGroup[];
  emojiCatalogLoading: boolean;
  emojiCatalogError: string;
  ensureEmojiCatalogLoaded: (opts?: { force?: boolean }) => Promise<void>;
  requestEmojis: (keys: readonly string[]) => void;
  canAiAssist: boolean;
  aiDraftOpen: boolean;
  onToggleAiDraft: () => void;
  aiDraftPanel?: React.ReactNode;
  replyTo: ImReplyRef | null;
  replyInThread: boolean;
  onSetReplyTo: (ref: ImReplyRef | null) => void;
  onSetReplyInThread: (v: boolean) => void;
  members: ImMember[];
  membersTotal?: number;
  membersLoading: boolean;
  membersTruncated: boolean;
  membersTruncatedNotice: string;
  ensureMembersLoaded: (chatId: string) => Promise<void>;
  requestAvatars: (keys: readonly string[], opts?: { priority?: boolean }) => void;
  onSendMessage: (text: string, mentions: readonly PluginImMention[], files?: readonly SayFile[], format?: PluginImSendFormat) => Promise<unknown>;
  onCreateTopic: (title: string, text: string, mentions: readonly PluginImMention[], files?: readonly SayFile[], format?: PluginImSendFormat) => Promise<unknown>;
  onDraftPreviewsChange: (previews: Map<string, string>) => void;
  sharedDraftsRef: React.MutableRefObject<Map<string, ImSavedDraft>>;
  sendKeyMode: ImSendKeyMode;
}

/** 独立输入框组件（React.memo 隔离击键状态，草稿防抖落盘 localStorage，选人框复用缓存真头像） */
const ImComposer = React.memo(
  forwardRef<ImComposerHandle, ImComposerProps>(function ImComposer(
    {
      appKey,
      openExternalLabel,
      cacheScope,
      draftKey,
      selectedChatId,
      activeChatTitle,
      draftDmTitle,
      activeOpenUrl,
      desktop,
      isGroupChat,
      isTopicMode,
      canSend,
      canSendText,
      canSendMarkdown,
      canSendImage,
      canSendFile,
      canMentions,
      allowMentionAll,
      canReplyInThread,
      canEmojiCatalog,
      canEmojiAssets,
      emojiCatalog,
      emojiCatalogLoading,
      emojiCatalogError,
      ensureEmojiCatalogLoaded,
      requestEmojis,
      canAiAssist,
      aiDraftOpen,
      onToggleAiDraft,
      aiDraftPanel,
      replyTo,
      replyInThread,
      onSetReplyTo,
      onSetReplyInThread,
      members,
      membersTotal,
      membersLoading,
      membersTruncated,
      membersTruncatedNotice,
      ensureMembersLoaded,
      requestAvatars,
      onSendMessage,
      onCreateTopic,
      onDraftPreviewsChange,
      sharedDraftsRef,
      sendKeyMode,
    },
    ref,
  ) {
    const [composerText, setComposerText] = useState<string>('');
    const [wrappedMultiLine, setWrappedMultiLine] = useState<boolean>(false);
    const [topicComposerOpen, setTopicComposerOpen] = useState<boolean>(false);
    const [topicTitle, setTopicTitle] = useState<string>('');
    const [selectedMentions, setSelectedMentions] = useState<PluginImMention[]>([]);
    const [mentionTrigger, setMentionTrigger] = useState<{ start: number; end: number; query: string } | null>(null);
    const [mentionForceOpen, setMentionForceOpen] = useState<boolean>(false);
    const [mentionIdx, setMentionIdx] = useState<number>(0);
    const [mentionScrollStart, setMentionScrollStart] = useState<number>(0);
    const [draftPreviewIdx, setDraftPreviewIdx] = useState<number | null>(null);
    const [emojiOpen, setEmojiOpen] = useState<boolean>(false);
    const [markdownMode, setMarkdownMode] = useState<boolean>(false);
    const emojiWrapRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
      if (!emojiOpen) return undefined;
      const onDown = (e: MouseEvent): void => {
        if (emojiWrapRef.current && !emojiWrapRef.current.contains(e.target as Node)) {
          setEmojiOpen(false);
        }
      };
      document.addEventListener('mousedown', onDown);
      return () => document.removeEventListener('mousedown', onDown);
    }, [emojiOpen]);

    const insertEmojiToken = useCallback(
      (token: string, keepOpen: boolean): void => {
        const ta = composerRef.current;
        const cur = composerStateRef.current.text;
        const start = ta?.selectionStart ?? cur.length;
        const end = ta?.selectionEnd ?? start;
        const nextVal = `${cur.slice(0, start)}${token}${cur.slice(end)}`;
        const nextPos = start + token.length;
        setComposerText(nextVal);
        if (!keepOpen && desktop) setEmojiOpen(false);
        window.requestAnimationFrame(() => {
          ta?.focus();
          ta?.setSelectionRange(nextPos, nextPos);
        });
      },
      [desktop],
    );

    const composerRef = useRef<HTMLTextAreaElement>(null);
    const topicTitleRef = useRef<HTMLInputElement>(null);
    const imgInputRef = useRef<HTMLInputElement>(null);
    const fileInputRef = useRef<HTMLInputElement>(null);
    const composingRef = useRef<boolean>(false);
    const draftsRef = sharedDraftsRef;
    const prevDraftKeyRef = useRef<string>('');
    const scopeRef = useRef<string>(cacheScope);
    const persistTimerRef = useRef<number | null>(null);

    const atts = useAttachments(`im:${appKey}:${draftKey}`);

    const composerStateRef = useRef<Omit<ImSavedDraft, 'updatedAt'>>({
      text: '',
      mentions: [],
      replyTo: null,
      replyInThread: false,
    });
    composerStateRef.current = {
      text: composerText,
      mentions: selectedMentions,
      replyTo,
      replyInThread,
    };

    // 加载按 (account, appKey) 隔离的持久化草稿（复用父级已加载的共享草稿表，保留抽屉草稿不丢失）
    useEffect(() => {
      scopeRef.current = cacheScope;
      const loaded = draftsRef.current.size > 0 ? draftsRef.current : loadImDrafts(cacheScope);
      draftsRef.current = loaded;
      onDraftPreviewsChange(extractChatDraftPreviews(loaded));
      if (draftKey !== 'none') {
        const cur = loaded.get(draftKey);
        if (cur) {
          setComposerText(cur.text);
          setSelectedMentions(cur.mentions);
          if (cur.replyTo) {
            onSetReplyTo(cur.replyTo);
            onSetReplyInThread(cur.replyInThread);
          }
        }
      }
    }, [cacheScope]);

    // 切会话前将旧会话草稿落盘到 localStorage，再还原新会话草稿
    useEffect(() => {
      if (persistTimerRef.current !== null) {
        window.clearTimeout(persistTimerRef.current);
        persistTimerRef.current = null;
      }
      const prevKey = prevDraftKeyRef.current;
      if (prevKey && prevKey !== 'none' && prevKey !== draftKey) {
        draftsRef.current = saveImDraft(scopeRef.current, draftsRef.current, prevKey, composerStateRef.current);
        onDraftPreviewsChange(extractChatDraftPreviews(draftsRef.current));
      }
      prevDraftKeyRef.current = draftKey;
      const restored = draftKey !== 'none' ? draftsRef.current.get(draftKey) : undefined;
      setComposerText(restored?.text ?? '');
      setSelectedMentions(restored?.mentions ?? []);
      if (restored?.replyTo) {
        onSetReplyTo(restored.replyTo);
        onSetReplyInThread(restored.replyInThread);
      }
      setMentionTrigger(null);
      setMentionForceOpen(false);
      setMentionIdx(0);
      setEmojiOpen(false);
      setTopicComposerOpen(false);
      setTopicTitle('');
    }, [draftKey]);

    // 350ms 防抖将当前输入草稿写入 localStorage（刷新页面不丢草稿，不触发左侧列表重绘）
    useEffect(() => {
      if (!draftKey || draftKey === 'none') return undefined;
      if (persistTimerRef.current !== null) window.clearTimeout(persistTimerRef.current);
      persistTimerRef.current = window.setTimeout(() => {
        persistTimerRef.current = null;
        draftsRef.current = saveImDraft(scopeRef.current, draftsRef.current, draftKey, composerStateRef.current);
      }, 350);
      return () => {
        if (persistTimerRef.current !== null) {
          window.clearTimeout(persistTimerRef.current);
          persistTimerRef.current = null;
        }
      };
    }, [composerText, draftKey, replyInThread, replyTo, selectedMentions]);

    // 关闭页面或卸载前立即落盘当前草稿
    useEffect(() => {
      const flushNow = (): void => {
        const key = prevDraftKeyRef.current;
        if (!key || key === 'none') return;
        draftsRef.current = saveImDraft(scopeRef.current, draftsRef.current, key, composerStateRef.current);
      };
      window.addEventListener('beforeunload', flushNow);
      return () => {
        window.removeEventListener('beforeunload', flushNow);
        flushNow();
      };
    }, []);

    const isComposerExpanded: boolean = Boolean(
      isTopicMode
      || atts.items.length > 0
      || selectedMentions.length > 0
      || composerText.includes('\n')
      || wrappedMultiLine,
    );

    // 桌面与手机空框默认单行紧凑，换行/超出一行或带附件自动展开；清空文本立刻收紧回单行
    useLayoutEffect(() => {
      const ta = composerRef.current;
      if (!ta) return;
      if (!composerText) {
        if (wrappedMultiLine) setWrappedMultiLine(false);
        ta.style.height = desktop && !isTopicMode ? '24px' : isTopicMode ? '40px' : '32px';
        return;
      }
      ta.style.height = 'auto';
      const sh: number = ta.scrollHeight;
      if (!isTopicMode && !wrappedMultiLine && !composerText.includes('\n') && sh > (desktop ? 34 : 44)) {
        setWrappedMultiLine(true);
      }
      const maxH: number = desktop ? 160 : 110;
      const minH: number = isComposerExpanded ? (desktop ? 44 : 40) : desktop ? 24 : 32;
      ta.style.height = `${Math.max(minH, Math.min(maxH, sh))}px`;
    }, [composerText, desktop, draftKey, isComposerExpanded, isTopicMode, topicComposerOpen, wrappedMultiLine]);

    const mentionOpen: boolean = canMentions && Boolean(mentionTrigger || mentionForceOpen);

    const filteredMembers: ImMember[] = useMemo(() => {
      if (!mentionOpen) return [];
      return filterMembersLocal(members, mentionTrigger?.query ?? '', {
        allowMentionAll,
        totalCount: membersTotal,
      });
    }, [allowMentionAll, members, membersTotal, mentionOpen, mentionTrigger?.query]);

    useEffect(() => {
      setMentionIdx(0);
      setMentionScrollStart(0);
    }, [mentionTrigger?.query, mentionOpen]);

    // 仅在打开 @ 选人框时为视口可见的约 12 名群成员按需请求头像，绝不触发全量成员头像风暴
    useEffect(() => {
      if (!mentionOpen || !filteredMembers.length) return;
      const start: number =
        mentionIdx >= mentionScrollStart && mentionIdx < mentionScrollStart + IM_MEMBER_VISIBLE_AVATARS
          ? mentionScrollStart
          : Math.max(0, mentionIdx - 2);
      const keys: string[] = computeVisibleMemberAvatarKeys(filteredMembers, start, IM_MEMBER_VISIBLE_AVATARS);
      if (keys.length) requestAvatars(keys, { priority: true });
    }, [filteredMembers, mentionIdx, mentionOpen, mentionScrollStart, requestAvatars]);

    const closeMentionPopup = useCallback((): void => {
      setMentionTrigger(null);
      setMentionForceOpen(false);
      setMentionIdx(0);
    }, []);

    const openMentionPopup = useCallback(
      (force: boolean): void => {
        if (!canMentions || !selectedChatId) return;
        void ensureMembersLoaded(selectedChatId);
        if (force) {
          const ta: HTMLTextAreaElement | null = composerRef.current;
          const pos: number = ta?.selectionStart ?? composerText.length;
          const existing = detectAtTrigger(composerText, pos);
          if (existing) {
            setMentionTrigger(existing);
            setMentionForceOpen(true);
            ta?.focus();
            return;
          }
          const prevCh: string = pos > 0 ? (composerText[pos - 1] ?? '') : '';
          const needSpace: boolean = Boolean(prevCh && /[\w.%+-]/u.test(prevCh));
          const insert: string = needSpace ? ' @' : '@';
          const nextVal = `${composerText.slice(0, pos)}${insert}${composerText.slice(pos)}`;
          const nextPos: number = pos + insert.length;
          setComposerText(nextVal);
          setMentionTrigger({ start: nextPos - 1, end: nextPos, query: '' });
          setMentionForceOpen(true);
          window.requestAnimationFrame(() => {
            ta?.focus();
            ta?.setSelectionRange(nextPos, nextPos);
          });
        }
      },
      [canMentions, composerText, ensureMembersLoaded, selectedChatId],
    );

    const pickMember = useCallback(
      (member: ImMember): void => {
        const ta: HTMLTextAreaElement | null = composerRef.current;
        const curPos: number = ta?.selectionStart ?? composerText.length;
        const trigger = mentionTrigger ?? { start: curPos, end: curPos };
        const { nextText, nextCursor, nextMentions } = applyMentionPick(
          composerText,
          trigger,
          member,
          selectedMentions,
        );
        setComposerText(nextText);
        setSelectedMentions(nextMentions);
        closeMentionPopup();
        window.requestAnimationFrame(() => {
          ta?.focus();
          ta?.setSelectionRange(nextCursor, nextCursor);
        });
      },
      [closeMentionPopup, composerText, mentionTrigger, selectedMentions],
    );

    const enqueueOutboundFiles = useCallback(
      async (incoming: FileList | File[]): Promise<void> => {
        if (!canSendImage && !canSendFile) return;
        const rawList: File[] = Array.from(incoming);
        if (!rawList.length) return;
        const prepared: File[] = await prepareImFiles(rawList);
        const accepted: File[] = [];
        const blocked: string[] = [];
        for (const f of prepared) {
          const isImg: boolean = f.type.startsWith('image/') && f.type !== 'image/svg+xml';
          if (isImg && !canSendImage && !canSendFile) {
            blocked.push(`${f.name}（当前插件不支持发图片）`);
            continue;
          }
          if (!isImg && !canSendFile) {
            blocked.push(`${f.name}（当前插件仅支持发图片）`);
            continue;
          }
          accepted.push(f);
        }
        if (blocked.length) toast.error(blocked[0]);
        if (!accepted.length) return;
        const warn: string = atts.add(accepted);
        if (warn) toast.error(warn);
      },
      [atts, canSendFile, canSendImage],
    );

    useImperativeHandle(
      ref,
      () => ({
        focus: () => composerRef.current?.focus(),
        setText: (nextText: string) => {
          if (isTopicMode && !topicComposerOpen) setTopicComposerOpen(true);
          setComposerText(nextText);
          window.requestAnimationFrame(() => {
            const ta = composerRef.current;
            if (!ta) return;
            ta.focus();
            ta.setSelectionRange(nextText.length, nextText.length);
          });
        },
        openMention: () => {
          if (isTopicMode && !topicComposerOpen) setTopicComposerOpen(true);
          window.requestAnimationFrame(() => openMentionPopup(true));
        },
        openTopicComposer: () => {
          setTopicComposerOpen(true);
          window.requestAnimationFrame(() => topicTitleRef.current?.focus());
        },
        addFiles: (files: FileList | File[]) => {
          void enqueueOutboundFiles(files);
        },
      }),
      [enqueueOutboundFiles, isTopicMode, openMentionPopup, topicComposerOpen],
    );

    const onComposerChange = (e: React.ChangeEvent<HTMLTextAreaElement>): void => {
      const val: string = e.target.value;
      const cursor: number = e.target.selectionStart ?? val.length;
      setComposerText(val);
      if (!canMentions || !selectedChatId) {
        closeMentionPopup();
        return;
      }
      const trig = detectAtTrigger(val, cursor);
      if (trig) {
        setMentionTrigger(trig);
        setMentionForceOpen(false);
        void ensureMembersLoaded(selectedChatId);
      } else {
        closeMentionPopup();
      }
    };

    const hasReadyFiles: boolean = atts.files.length > 0;
    const canSubmitNow: boolean =
      canSend
      && atts.ready
      && (
        (canSendText && Boolean(composerText.trim() || (isTopicMode && topicTitle.trim())))
        || hasReadyFiles
      );

    const handleSend = useCallback((): void => {
      if (!canSubmitNow) return;
      const text: string = canSendText ? composerText.trim() : '';
      const title: string = isTopicMode && canSendText ? topicTitle.trim() : '';
      const files: SayFile[] = [...atts.files];
      const mentions: PluginImMention[] = [...selectedMentions];
      if (!text && !title && !files.length) return;
      closeMentionPopup();
      if (persistTimerRef.current !== null) {
        window.clearTimeout(persistTimerRef.current);
        persistTimerRef.current = null;
      }
      setComposerText('');
      setSelectedMentions([]);
      atts.clear();
      if (draftKey !== 'none') {
        draftsRef.current = saveImDraft(scopeRef.current, draftsRef.current, draftKey, null);
        onDraftPreviewsChange(extractChatDraftPreviews(draftsRef.current));
      }
      const sendFormat = resolveImSendFormat(canSendMarkdown, markdownMode);
      if (isTopicMode) {
        setTopicTitle('');
        setTopicComposerOpen(false);
        void onCreateTopic(title, text, mentions, files, sendFormat);
        return;
      }
      void onSendMessage(text, mentions, files, sendFormat);
      if (desktop) composerRef.current?.focus();
    }, [atts, canSendMarkdown, canSendText, canSubmitNow, closeMentionPopup, composerText, desktop, draftKey, isTopicMode, markdownMode, onCreateTopic, onDraftPreviewsChange, onSendMessage, selectedMentions, topicTitle]);

    const onComposerKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
      if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) return;
      if (mentionOpen && filteredMembers.length > 0) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          setMentionIdx((i: number) => (i + 1) % filteredMembers.length);
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          setMentionIdx((i: number) => (i - 1 + filteredMembers.length) % filteredMembers.length);
          return;
        }
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          const picked: ImMember | undefined = filteredMembers[Math.min(mentionIdx, filteredMembers.length - 1)];
          if (picked) pickMember(picked);
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault();
          closeMentionPopup();
          return;
        }
      } else if (mentionOpen && e.key === 'Escape') {
        e.preventDefault();
        closeMentionPopup();
        return;
      }
      if (isTopicMode && e.key === 'Escape' && !composerText.trim() && !topicTitle.trim() && atts.items.length === 0) {
        e.preventDefault();
        setTopicComposerOpen(false);
        return;
      }
      if (desktop && shouldImComposerSend({
        key: e.key,
        shiftKey: e.shiftKey,
        metaKey: e.metaKey,
        ctrlKey: e.ctrlKey,
        altKey: e.altKey,
        isComposing: e.nativeEvent.isComposing || composingRef.current,
        keyCode: e.keyCode,
      }, sendKeyMode)) {
        e.preventDefault();
        void handleSend();
      }
    };

    const onComposerPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
      if (!canSendImage && !canSendFile) return;
      const files: File[] = [];
      for (const item of Array.from(e.clipboardData?.items ?? [])) {
        if (item.kind === 'file') {
          const f = item.getAsFile();
          if (f) files.push(f);
        }
      }
      if (!files.length) return;
      e.preventDefault();
      void enqueueOutboundFiles(files);
    };

    return (
      <div
        className={isTopicMode ? 'im-topic-dock' : 'im-composer-dock'}
        data-testid={isTopicMode ? 'im-topic-dock' : 'im-composer-dock'}
      >
        {!isTopicMode && aiDraftPanel ? aiDraftPanel : null}
        {!isTopicMode && replyTo ? (
          <div className="im-reply-preview" data-testid="im-reply-preview">
            <div className="im-reply-preview-txt">
              <span>回复 {replyTo.senderName}：{replyTo.snippet || '原消息'}</span>
              {canReplyInThread ? (
                <label className="im-thread-toggle">
                  <input
                    type="checkbox"
                    checked={replyInThread}
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => onSetReplyInThread(e.target.checked)}
                  />
                  <span>在话题串内回复</span>
                </label>
              ) : null}
            </div>
            <button
              type="button"
              className="im-ico-btn"
              aria-label="取消引用回复"
              onClick={() => onSetReplyTo(null)}
            >
              <X aria-hidden="true" />
            </button>
          </div>
        ) : null}

        {mentionOpen ? (
          <div
            className="im-mention-pop"
            role="listbox"
            aria-label="选择要提及的群成员"
            data-testid="im-mention-pop"
            onScroll={(e: React.UIEvent<HTMLDivElement>) => {
              const estStart: number = Math.max(0, Math.floor(e.currentTarget.scrollTop / 36) - 1);
              if (estStart !== mentionScrollStart) setMentionScrollStart(estStart);
            }}
          >
            <div className="im-mention-hd">
              <span>选择要 @ 的人</span>
              {desktop ? <span className="im-mention-kbd">↑↓ Enter</span> : null}
            </div>
            {membersLoading && !filteredMembers.length ? (
              <div className="im-mention-empty">正在读取群成员…</div>
            ) : filteredMembers.length === 0 ? (
              <div className="im-mention-empty">未匹配到群成员</div>
            ) : (
              <div className="im-mention-list">
                {filteredMembers.map((mem: ImMember, idx: number) => {
                  const subText: string = [
                    mem.alias && mem.alias !== mem.name ? mem.alias : '',
                    mem.subtitle,
                  ].filter(Boolean).join(' · ');
                  return (
                    <button
                      key={mem.id}
                      type="button"
                      role="option"
                      aria-selected={idx === mentionIdx}
                      className={`im-mention-row${idx === mentionIdx ? ' active' : ''}`}
                      data-testid={`im-mention-opt-${mem.id}`}
                      onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
                      onMouseEnter={() => setMentionIdx(idx)}
                      onClick={() => pickMember(mem)}
                    >
                      {mem.isAll ? (
                        <span className="im-mention-av is-all" aria-hidden="true">@</span>
                      ) : (
                        <ImAvatar
                          scope={cacheScope}
                          avatarKey={mem.avatarKey}
                          fallback={Array.from(mem.name)[0] ?? '?'}
                          tone={avatarToneIndex(mem.id || mem.name)}
                          size="xs"
                          extra="im-mention-real-av"
                        />
                      )}
                      <div className="im-mention-meta">
                        <span className="im-mention-name">{mem.name}</span>
                        {subText ? <span className="im-mention-sub">{subText}</span> : null}
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
            {membersTruncated ? (
              <div className="im-mention-foot" data-testid="im-members-truncated">
                {membersTruncatedNotice || '大群成员列表已截断，可输入关键词收紧范围'}
              </div>
            ) : null}
          </div>
        ) : null}

        {!canSend ? (
          <div className="im-readonly-dock" data-testid="im-readonly-dock">
            <span>{isTopicMode ? '这里只能看话题' : '这里只能看消息'}</span>
            {activeOpenUrl ? (
              <a href={activeOpenUrl} target="_blank" rel="noopener noreferrer" className="im-perm-btn">
                {openExternalLabel}
              </a>
            ) : null}
          </div>
        ) : isTopicMode && !topicComposerOpen ? (
          <button
            type="button"
            className="im-new-topic-btn"
            data-testid="im-new-topic-btn"
            onClick={() => {
              setTopicComposerOpen(true);
              window.requestAnimationFrame(() => composerRef.current?.focus());
            }}
          >
            <Plus aria-hidden="true" />
            <span>新建话题</span>
          </button>
        ) : (
          <div
            className={`im-composer-card${isTopicMode ? ' im-topic-composer' : ''}${isComposerExpanded ? ' is-expanded' : ' is-compact'}`}
            data-testid={isTopicMode ? 'im-topic-composer' : 'im-composer-card'}
            data-composer-mode={isComposerExpanded ? 'expanded' : 'compact'}
          >
            {isTopicMode ? (
              <input
                ref={topicTitleRef}
                type="text"
                className="im-topic-title-input"
                value={topicTitle}
                maxLength={200}
                disabled={!canSendText}
                placeholder="话题标题（选填）"
                aria-label="话题标题（选填）"
                data-testid="im-topic-title-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTopicTitle(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.key === 'Escape' && !topicTitle.trim() && !composerText.trim() && atts.items.length === 0) {
                    e.preventDefault();
                    setTopicComposerOpen(false);
                  } else if (e.key === 'Enter') {
                    e.preventDefault();
                    composerRef.current?.focus();
                  }
                }}
              />
            ) : null}

            {atts.items.length > 0 ? (
              <div className="im-draft-atts" data-testid="im-draft-atts">
                {atts.items.map((a: Attachment) => {
                  const imgAtts = atts.items.filter((x: Attachment) => x.image);
                  const imgIdx = a.image ? imgAtts.findIndex((x: Attachment) => x.key === a.key) : -1;
                  return (
                    <div key={a.key} className={`im-draft-att is-${a.phase}`}>
                      {a.image && a.thumb ? (
                        <button
                          type="button"
                          className="im-draft-thumb-btn"
                          aria-label={`预览图片 ${a.name}`}
                          data-testid="im-draft-thumb-btn"
                          onClick={() => {
                            if (imgIdx >= 0) setDraftPreviewIdx(imgIdx);
                          }}
                        >
                          <img src={a.thumb} alt={a.name} className="im-draft-thumb" />
                        </button>
                      ) : (
                        <span className="im-draft-ico" aria-hidden="true">
                          {a.image ? <ImageIcon /> : <FileText />}
                        </span>
                      )}
                      <div className="im-draft-info">
                        <span className="im-draft-name">{a.name}</span>
                        <span className="im-draft-meta">
                          {a.phase === 'uploading'
                            ? `上传中 ${Math.round(a.progress * 100)}%`
                            : a.phase === 'failed'
                              ? a.error || '上传失败'
                              : formatAttachmentSize(a.size)}
                        </span>
                      </div>
                      {a.phase === 'failed' ? (
                        <button
                          type="button"
                          className="im-draft-act"
                          aria-label={`重试上传 ${a.name}`}
                          onClick={() => atts.retry(a.key)}
                        >
                          <RotateCcw aria-hidden="true" />
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="im-draft-act"
                        aria-label={`移除附件 ${a.name}`}
                        onClick={() => atts.remove(a.key)}
                      >
                        <X aria-hidden="true" />
                      </button>
                    </div>
                  );
                })}
              </div>
            ) : null}

            {selectedMentions.length > 0 ? (
              <div className="im-mention-tags" data-testid="im-mention-tags">
                {selectedMentions.map((m: PluginImMention) => (
                  <span key={m.id} className="im-m-pill short">
                    <span>@{m.name}</span>
                    <button
                      type="button"
                      aria-label={`移除提及 ${m.name}`}
                      onClick={() =>
                        setSelectedMentions((prev: PluginImMention[]) =>
                          prev.filter((x: PluginImMention) => x.id !== m.id),
                        )
                      }
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            ) : null}

            <textarea
              ref={composerRef}
              className="im-composer-ta"
              rows={1}
              value={composerText}
              disabled={!canSendText}
              placeholder={
                !canSendText
                  ? '可添加图片或文件发送…'
                  : !desktop && !isComposerExpanded
                    ? isTopicMode
                      ? '发布新话题…'
                      : canSendMarkdown && markdownMode
                        ? '发送消息（Markdown）…'
                        : '发送消息…'
                    : isTopicMode
                      ? `在 ${activeChatTitle} 发布新话题… 输入 @ 选择群成员`
                      : draftDmTitle
                        ? `给 ${draftDmTitle} 发第一条私聊消息…`
                        : isGroupChat
                          ? canSendMarkdown && markdownMode
                            ? `发送给 ${activeChatTitle}（Markdown 格式）…`
                            : `发送给 ${activeChatTitle}… 输入 @ 提及成员`
                          : canSendMarkdown && markdownMode
                            ? `发送给 ${activeChatTitle}（Markdown 格式）…`
                            : `发送给 ${activeChatTitle}…`
              }
              aria-label={isTopicMode ? '输入新话题内容' : '输入消息内容'}
              data-testid="im-composer-input"
              onCompositionStart={() => { composingRef.current = true; }}
              onCompositionEnd={() => { composingRef.current = false; }}
              onChange={onComposerChange}
              onKeyDown={onComposerKeyDown}
              onPaste={onComposerPaste}
            />

            {canSendImage ? (
              <input
                ref={imgInputRef}
                type="file"
                accept="image/*"
                multiple
                className="im-hidden-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  if (e.target.files?.length) void enqueueOutboundFiles(e.target.files);
                  e.target.value = '';
                }}
              />
            ) : null}
            {canSendFile ? (
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="im-hidden-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  if (e.target.files?.length) void enqueueOutboundFiles(e.target.files);
                  e.target.value = '';
                }}
              />
            ) : null}

            <div className="im-composer-bar">
              <div className="im-composer-tools">
                {canEmojiCatalog && canSendText ? (
                  <div ref={emojiWrapRef} className="im-emoji-tool-wrap">
                    <button
                      type="button"
                      className={`${desktop ? 'im-tool-btn is-ico' : 'im-m-ico'}${emojiOpen ? ' is-active' : ''}`}
                      aria-label="选择官方小表情"
                      aria-expanded={emojiOpen}
                      title="官方小表情"
                      data-testid="im-tool-emoji"
                      onMouseEnter={() => void ensureEmojiCatalogLoaded()}
                      onClick={() => {
                        setEmojiOpen((v) => {
                          const next = !v;
                          if (next) void ensureEmojiCatalogLoaded();
                          return next;
                        });
                      }}
                    >
                      <Smile aria-hidden="true" />
                    </button>
                    {emojiOpen ? (
                      <ImEmojiPicker
                        scope={cacheScope}
                        groups={emojiCatalog}
                        loading={emojiCatalogLoading}
                        error={emojiCatalogError}
                        canEmojiAssets={canEmojiAssets}
                        onRequestEmojis={requestEmojis}
                        onRetryCatalog={() => void ensureEmojiCatalogLoaded({ force: true })}
                        onPick={(token, _item, keepOpen) => insertEmojiToken(token, keepOpen)}
                        onClose={() => setEmojiOpen(false)}
                      />
                    ) : null}
                  </div>
                ) : null}
                {canMentions ? (
                  <button
                    type="button"
                    className={desktop ? 'im-tool-btn is-ico' : 'im-m-ico'}
                    aria-label="提及群成员"
                    title="提及群成员 (@)"
                    data-testid="im-tool-mention"
                    onClick={() => openMentionPopup(true)}
                  >
                    <AtSign aria-hidden="true" />
                  </button>
                ) : null}
                {canSendImage ? (
                  <button
                    type="button"
                    className={desktop ? 'im-tool-btn is-ico' : 'im-m-ico'}
                    aria-label="发送图片"
                    title="发送图片（支持粘贴截图）"
                    data-testid="im-tool-image"
                    onClick={() => imgInputRef.current?.click()}
                  >
                    <ImageIcon aria-hidden="true" />
                  </button>
                ) : null}
                {canSendFile ? (
                  <button
                    type="button"
                    className={desktop ? 'im-tool-btn is-ico' : 'im-m-ico'}
                    aria-label="发送文件"
                    title="发送文件（单个 ≤ 20 MB）"
                    data-testid="im-tool-file"
                    onClick={() => fileInputRef.current?.click()}
                  >
                    <Paperclip aria-hidden="true" />
                  </button>
                ) : null}
                {canSendMarkdown && canSendText ? (
                  <button
                    type="button"
                    className={`${desktop ? 'im-tool-btn is-ico' : 'im-m-ico'} im-md-btn${markdownMode ? ' is-active' : ''}`}
                    aria-label="切换 Markdown 发送"
                    aria-pressed={markdownMode}
                    title={markdownMode ? 'Markdown 格式发送已开启（点击切回纯文本）' : '切换为 Markdown 格式发送（默认纯文本）'}
                    data-testid="im-md-toggle"
                    onClick={() => setMarkdownMode((v) => !v)}
                  >
                    <span className="im-md-glyph" aria-hidden="true">Aa</span>
                  </button>
                ) : null}
                {canAiAssist && canSendText && !isTopicMode && selectedChatId ? (
                  <button
                    type="button"
                    className={`${desktop ? 'im-tool-btn is-ico' : 'im-m-ico'}${aiDraftOpen ? ' is-active' : ''}`}
                    aria-label="AI 帮拟回复"
                    aria-pressed={aiDraftOpen}
                    title="AI 帮拟回复（仅回填输入框，不自动发送）"
                    data-testid="im-composer-ai-draft"
                    onClick={onToggleAiDraft}
                  >
                    <Sparkles aria-hidden="true" />
                  </button>
                ) : null}
              </div>
              <div className="im-composer-acts">
                {isTopicMode ? (
                  <button
                    type="button"
                    className="im-cancel-btn"
                    onClick={() => {
                      setTopicComposerOpen(false);
                      setTopicTitle('');
                      setComposerText('');
                      setSelectedMentions([]);
                      atts.clear();
                    }}
                  >
                    取消
                  </button>
                ) : null}
                <button
                  type="button"
                  className={`im-send-btn${!isTopicMode && desktop ? ' is-compact-send' : ''}${canSubmitNow ? ' is-ready' : ''}`}
                  disabled={!canSubmitNow}
                  aria-label={isTopicMode ? '发布话题' : '发送消息'}
                  title={
                    isTopicMode
                      ? '发布话题'
                      : sendKeyMode === 'mod_enter'
                        ? '发送消息 (⌘/Ctrl+Enter)'
                        : '发送消息 (Enter)'
                  }
                  data-testid="im-send-btn"
                  data-send-mode={isTopicMode ? 'topic' : 'message'}
                  onClick={() => handleSend()}
                >
                  <Send aria-hidden="true" />
                  {isTopicMode || !desktop ? (
                    <span>{!atts.ready ? '上传中…' : isTopicMode ? '发布话题' : '发送'}</span>
                  ) : null}
                </button>
              </div>
            </div>
          </div>
        )}
        {draftPreviewIdx !== null ? (() => {
          const previewImgs = atts.items.filter((x: Attachment) => x.image);
          return previewImgs.length > 0 ? (
            <DraftLightbox
              items={previewImgs}
              at={Math.min(draftPreviewIdx, previewImgs.length - 1)}
              onAt={setDraftPreviewIdx}
              onClose={() => setDraftPreviewIdx(null)}
            />
          ) : null;
        })() : null}
      </div>
    );
  }),
);

/** 置顶多行网格：默认 2 行，超出时末格让给展开圆钮（带折叠项未读汇总角标），展开后底部给出收起条 */
const ImPinGrid: React.FC<{
  pinned: readonly ImChatSummary[];
  pinnedTotal: number;
  selectedChatId: string;
  contextTargetChatId?: string;
  hasDraftDm: boolean;
  localMarkRead?: boolean;
  cacheScope: string;
  onSelect: (chat: ImChatSummary) => void;
  onPrefetch?: (chat: ImChatSummary) => void;
  onOpenContextMenu?: (chat: ImChatSummary, e: React.MouseEvent<HTMLButtonElement>) => void;
}> = React.memo(function ImPinGrid({
  pinned,
  pinnedTotal,
  selectedChatId,
  contextTargetChatId,
  hasDraftDm,
  localMarkRead,
  cacheScope,
  onSelect,
  onPrefetch,
  onOpenContextMenu,
}) {
  const gridRef = useRef<HTMLDivElement>(null);
  const [cols, setCols] = useState<number>(5);
  const [expanded, setExpanded] = useState<boolean>(false);

  useEffect(() => {
    const el = gridRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const update = (w: number): void => {
      if (w <= 0) return;
      const next: number = Math.max(4, Math.min(7, Math.floor((w + 4) / 56)));
      setCols(next);
    };
    update(el.clientWidth);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) update(entry.contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const plan = useMemo(
    () => computePinnedCollapse(pinned, cols, { expanded, rows: 2, pinnedTotal }),
    [cols, expanded, pinned, pinnedTotal],
  );

  return (
    <div className="im-pin-wrap">
      <div
        ref={gridRef}
        className="im-pin-shelf"
        style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
        role="list"
        aria-label="置顶"
        data-testid="im-pin-shelf"
      >
        {plan.visible.map((c: ImChatSummary) => (
          <button
            key={`pin:${c.chatId}`}
            type="button"
            role="listitem"
            className={`im-pin-item${!hasDraftDm && selectedChatId === c.chatId ? ' on' : ''}${contextTargetChatId === c.chatId ? ' is-ctx-target' : ''}`}
            title={c.alias ? `${c.title}（${c.alias}）` : c.title}
            data-testid={`im-pin-${c.chatId}`}
            data-context-target={contextTargetChatId === c.chatId ? '1' : undefined}
            onMouseEnter={onPrefetch ? () => onPrefetch(c) : undefined}
            onContextMenu={
              onOpenContextMenu
                ? (e) => {
                    e.preventDefault();
                    onOpenContextMenu(c, e);
                  }
                : undefined
            }
            onClick={() => onSelect(c)}
          >
            <ImAvatar scope={cacheScope} avatarKey={c.avatarKey} fallback={c.avatarFallback} tone={avatarToneIndex(c.chatId)}>
              <UnreadMark
                count={c.unreadHint === 'count' ? c.unreadCount : 0}
                dot={c.dirty || c.unreadHint === 'dot'}
                muted={c.muted}
                localHint={localMarkRead}
              />
            </ImAvatar>
            <span className="im-pin-name">{c.title}</span>
          </button>
        ))}

        {plan.showExpand ? (
          <button
            type="button"
            role="listitem"
            className="im-pin-item is-toggle"
            aria-label={`展开全部 ${plan.totalCount} 个置顶`}
            title={`展开全部 ${plan.totalCount} 个置顶`}
            data-testid="im-pin-toggle"
            onClick={() => setExpanded(true)}
          >
            <span className="im-av round im-pin-toggle-av" aria-hidden="true">
              <ChevronDown />
              <UnreadMark
                count={plan.hiddenUnread}
                dot={plan.hiddenHasDot}
                muted={plan.hiddenAllMuted}
                localHint={localMarkRead}
              />
            </span>
            <span className="im-pin-name">展开</span>
          </button>
        ) : null}
      </div>

      {plan.showCollapse ? (
        <button
          type="button"
          className="im-pin-collapse"
          data-testid="im-pin-collapse"
          onClick={() => setExpanded(false)}
        >
          <ChevronUp aria-hidden="true" />
          <span>收起置顶</span>
        </button>
      ) : null}
    </div>
  );
});

export const ImChatApp: React.FC<{
  app: WorkbenchAppItem;
  paneActive: boolean;
}> = ({ app, paneActive }) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { openInSplit, isFocused: paneFocused } = usePaneContext();
  const { data: snap } = useSnapshot();
  const { data: settingsRes } = useSettings();
  const im = useImChat(app, paneActive);

  const shellRef = useRef<HTMLDivElement>(null);
  const [shellWidth, setShellWidth] = useState<number>(1280);
  const [listWidth, setListWidth] = useState<number>(() =>
    loadImPaneWidth(IM_LIST_WIDTH_STORAGE_KEY, IM_LIST_WIDTH_DEFAULT, IM_LIST_WIDTH_MIN, IM_LIST_WIDTH_MAX),
  );
  const [drawerWidth, setDrawerWidth] = useState<number>(() =>
    loadImPaneWidth(IM_DRAWER_WIDTH_STORAGE_KEY, IM_DRAWER_WIDTH_DEFAULT, IM_DRAWER_WIDTH_MIN, IM_DRAWER_WIDTH_MAX),
  );
  const [resizingPane, setResizingPane] = useState<boolean>(false);

  // 监测容器实际宽度：<= 639px 切单栏钻取，640-1040px 右抽屉覆盖展示，> 1040px 右侧分栏并排
  useEffect(() => {
    const el = shellRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const sync = (w: number): void => {
      if (w > 0) setShellWidth(w);
    };
    sync(el.clientWidth);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) sync(entry.contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const narrowPane: boolean = shellWidth > 0 && shellWidth <= 639;
  const singlePane: boolean = !desktop || narrowPane;
  const drawerOverlay: boolean = desktop && !narrowPane && shellWidth > 639 && shellWidth <= 1040;

  const [expandedTopics, setExpandedTopics] = useState<Record<string, boolean>>({});
  const [drawerText, setDrawerText] = useState<string>('');
  const [drawerSyncToChat, setDrawerSyncToChat] = useState<boolean>(false);
  const [drawerMentions, setDrawerMentions] = useState<PluginImMention[]>([]);
  const [drawerMentionTrigger, setDrawerMentionTrigger] = useState<{ start: number; end: number; query: string } | null>(null);
  const [drawerMentionForceOpen, setDrawerMentionForceOpen] = useState<boolean>(false);
  const [drawerMentionIdx, setDrawerMentionIdx] = useState<number>(0);
  const [drawerPreviewIdx, setDrawerPreviewIdx] = useState<number | null>(null);
  const [actsMsgId, setActsMsgId] = useState<string>('');
  const [flashMsgId, setFlashMsgId] = useState<string>('');
  const [searchActiveIdx, setSearchActiveIdx] = useState<number>(0);
  const [searchContactsExpanded, setSearchContactsExpanded] = useState<boolean>(false);
  const [searchChatsExpanded, setSearchChatsExpanded] = useState<boolean>(false);
  const [downloadingKey, setDownloadingKey] = useState<string>('');
  const [dragActive, setDragActive] = useState<boolean>(false);
  const sharedDraftsRef = useRef<Map<string, ImSavedDraft>>(new Map());
  const sharedDraftsScopeRef = useRef<string>('');
  if (sharedDraftsScopeRef.current !== im.cacheScope) {
    sharedDraftsScopeRef.current = im.cacheScope;
    sharedDraftsRef.current = loadImDrafts(im.cacheScope);
  }
  const [draftPreviews, setDraftPreviews] = useState<Map<string, string>>(() => extractChatDraftPreviews(sharedDraftsRef.current));

  useEffect(() => {
    const scope = im.cacheScope;
    avatarExpireHandlers.set(scope, (avatarKey: string) => {
      imChatMemory.deleteAvatar(scope, avatarKey);
      imStateRef.current.requestAvatars([avatarKey], { priority: true });
    });
    return () => {
      avatarExpireHandlers.delete(scope);
    };
  }, [im.cacheScope]);
  const [showScrollBottom, setShowScrollBottom] = useState<boolean>(false);
  const [newBelowCount, setNewBelowCount] = useState<number>(0);
  const [threadActivityExpanded, setThreadActivityExpanded] = useState<boolean>(false);
  const [dismissedActivityKeys, setDismissedActivityKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [gallery, setGallery] = useState<{ chatId: string; photos: ImGalleryPhotoRef[]; at: number } | null>(null);
  const [galleryResolved, setGalleryResolved] = useState<Record<string, ImMediaImage>>({});
  const [galleryFullResolved, setGalleryFullResolved] = useState<Record<string, ImMediaImage>>({});
  const [galleryFullError, setGalleryFullError] = useState<Record<string, string>>({});
  const [msgAlign, setMsgAlign] = useState<ImMessageAlign>(() => loadImMessageAlign());
  const [sendKeyMode, setSendKeyMode] = useState<ImSendKeyMode>(() => loadImSendKeyMode());
  const [chatSettingsOpen, setChatSettingsOpen] = useState<boolean>(false);
  const [chatSearchOpen, setChatSearchOpen] = useState<boolean>(false);
  const [membersDrawerOpen, setMembersDrawerOpen] = useState<boolean>(false);
  const [profileTarget, setProfileTarget] = useState<ImProfileTarget | null>(null);
  const [chatCtxMenu, setChatCtxMenu] = useState<ImChatContextMenuState | null>(null);
  const [dismissedAnnChats, setDismissedAnnChats] = useState<ReadonlySet<string>>(() => new Set());
  const [aiSummary, setAiSummary] = useState<ImAiSummaryViewState | null>(null);
  const [drawerAiSummary, setDrawerAiSummary] = useState<ImAiSummaryViewState | null>(null);
  const [aiDraftOpen, setAiDraftOpen] = useState<boolean>(false);
  const [aiDraftLoading, setAiDraftLoading] = useState<boolean>(false);
  const [aiDraftResult, setAiDraftResult] = useState<ImAssistParsed | null>(null);
  const [aiDraftError, setAiDraftError] = useState<string>('');
  const [topJumpAbove, setTopJumpAbove] = useState<{ unreadAbove: boolean; atMeAbove: boolean }>({
    unreadAbove: false,
    atMeAbove: false,
  });
  const [topJumpDismissed, setTopJumpDismissed] = useState<boolean>(false);
  const aiSummaryAbortRef = useRef<AbortController | null>(null);
  const drawerAiAbortRef = useRef<AbortController | null>(null);
  const aiDraftAbortRef = useRef<AbortController | null>(null);
  const [mergeForwardFrame, setMergeForwardFrame] = useState<ImMergeForwardFrame | null>(null);
  const [readDetailMsg, setReadDetailMsg] = useState<ImMessage | null>(null);
  const [selectMode, setSelectMode] = useState<boolean>(false);
  const [selectedMsgIds, setSelectedMsgIds] = useState<string[]>([]);
  const [projectPickerOpen, setProjectPickerOpen] = useState<boolean>(false);
  const [forwardModal, setForwardModal] = useState<{ messages: ImMessage[]; initialMode: PluginImForwardMode } | null>(null);
  const [recallTarget, setRecallTarget] = useState<ImMessage | null>(null);
  const [editingMsgId, setEditingMsgId] = useState<string>('');
  const [editDraft, setEditDraft] = useState<string>('');
  const [editMarkdown, setEditMarkdown] = useState<boolean>(false);
  const [editSaving, setEditSaving] = useState<boolean>(false);
  const [editFeedback, setEditFeedback] = useState<{ kind: 'error' | 'uncertain'; text: string } | null>(null);
  const [drawerMarkdown, setDrawerMarkdown] = useState<boolean>(false);
  const [windowNowMs, setWindowNowMs] = useState<number>(() => Date.now());
  const [feedScrollWin, setFeedScrollWin] = useState<{ top: number; height: number }>({ top: 0, height: 720 });
  const [pinnedJumpIdx, setPinnedJumpIdx] = useState<number>(-1);
  const rowHeightsRef = useRef<Map<string, number>>(new Map());
  const scrollWinRafRef = useRef<number | null>(null);
  const pendingJumpMsgIdRef = useRef<{ msgId: string; block: 'center' | 'start' } | null>(null);

  const composerHandleRef = useRef<ImComposerHandle>(null);
  const listSearchInputRef = useRef<HTMLInputElement>(null);
  const chatSearchInputRef = useRef<HTMLInputElement>(null);
  const chatSettingsWrapRef = useRef<HTMLDivElement>(null);
  const projectPickerWrapRef = useRef<HTMLDivElement>(null);
  const drawerFeedRef = useRef<HTMLDivElement>(null);
  const drawerTaRef = useRef<HTMLTextAreaElement>(null);
  const drawerImgInputRef = useRef<HTMLInputElement>(null);
  const drawerFileInputRef = useRef<HTMLInputElement>(null);
  const drawerDraftKeyRef = useRef<string>('');
  const drawerDraftTimerRef = useRef<number | null>(null);
  const drawerDraftStateRef = useRef<{ text: string; mentions: PluginImMention[]; syncToChat: boolean }>({
    text: '',
    mentions: [],
    syncToChat: false,
  });
  drawerDraftStateRef.current = { text: drawerText, mentions: drawerMentions, syncToChat: drawerSyncToChat };
  const hoverPrefetchTimerRef = useRef<number | null>(null);
  const lastSelectAnchorRef = useRef<string>('');
  const feedRef = useRef<HTMLDivElement>(null);
  const listScrollRef = useRef<HTMLDivElement>(null);
  const chatOfflineSlotRef = useRef<HTMLDivElement>(null);
  const drawerOfflineSlotRef = useRef<HTMLDivElement>(null);
  const dragDepthRef = useRef<number>(0);
  const drawerComposingRef = useRef<boolean>(false);
  const searchComposingRef = useRef<boolean>(false);
  const prevScrollAnchorRef = useRef<{ height: number; top: number } | null>(null);
  const prevMsgCountRef = useRef<number>(0);
  const drawerScrollAnchorRef = useRef<{ height: number; top: number } | null>(null);
  const drawerPrevCountRef = useRef<number>(0);
  const drawerFocusWantedRef = useRef<boolean>(false);
  const lastHandledAnchorSeqRef = useRef<number>(0);
  const flashTimerRef = useRef<number | null>(null);
  const showScrollBottomRef = useRef<boolean>(false);
  showScrollBottomRef.current = showScrollBottom;

  const hasActivePane: boolean = Boolean(im.selectedChatId || im.draftDm);
  const isGroupChat: boolean = Boolean(im.selectedChat && im.selectedChat.chatType !== 'dm');
  const canSendText: boolean = app.capabilities.send_text !== false;
  const canSendMarkdown: boolean = Boolean(app.capabilities.send_markdown);
  const canSendImage: boolean = Boolean(app.capabilities.send_image);
  const canSendFile: boolean = Boolean(app.capabilities.send_file);
  const canSend: boolean = canSendText || canSendImage || canSendFile;
  const canReply: boolean = app.capabilities.reply !== false;
  const canReplyInThread: boolean = Boolean(app.capabilities.reply_in_thread) && isGroupChat;
  const canMentions: boolean = app.capabilities.mentions !== false && isGroupChat;
  const allowMentionAll: boolean = Boolean(app.capabilities.mention_all) && isGroupChat;
  const canSeeImages: boolean = Boolean(app.capabilities.media_read);
  const canDownloadFiles: boolean = Boolean(app.capabilities.media_file_read);
  const canLocalMarkRead: boolean = Boolean(app.capabilities.local_mark_read);
  const canMergeForwardDetail: boolean = Boolean(app.capabilities.merge_forward_detail);
  const canEmojiAssets: boolean = Boolean(app.capabilities.emoji_assets);
  const canSearchInChat: boolean = app.capabilities.search_in_chat !== false;
  const canSearchRemoteMessages: boolean = Boolean(app.capabilities.search_remote_messages);
  const canSearchFilters: boolean = Boolean(app.capabilities.search_filters);
  const canChatResources: boolean = Boolean(app.capabilities.chat_resources);
  const canMessageReadState: boolean = Boolean(app.capabilities.message_read_state);
  const canForwardMessage: boolean = Boolean(app.capabilities.forward_message);
  const canRecallOwn: boolean = Boolean(app.capabilities.recall_own_message);
  const canEditOwn: boolean = Boolean(app.capabilities.edit_own_message);
  const canOpenDm: boolean = app.capabilities.open_dm !== false;
  const canGroupMembers: boolean = app.capabilities.group_members !== false;
  const canEmojiCatalog: boolean = Boolean(app.capabilities.emoji_catalog);
  const canUserProfile: boolean = Boolean(app.capabilities.user_profile);
  const canSetChatPin: boolean = Boolean(app.capabilities.set_chat_pin);
  const canSetChatMute: boolean = Boolean(app.capabilities.set_chat_mute);
  const canChatContextMenu: boolean = canSetChatPin || canSetChatMute;
  const canOpenProfileCard: boolean = canUserProfile || (canOpenDm && isGroupChat);

  const draftKey: string = im.selectedChatId
    ? `chat:${im.selectedChatId}`
    : im.draftDm?.draftTarget?.contact_id
      ? `dm:${im.draftDm.draftTarget.contact_id}`
      : 'none';
  const drawerAtts = useAttachments(`im:${app.key}:drawer:${im.drawerThread?.threadId || 'none'}`);

  // 桌面与手机首开消息页均停在空态，不自动选中首条会话，避免未经点击就清除未读红点与抢拉消息流

  useEffect(() => {
    setActsMsgId('');
    setExpandedTopics({});
    setShowScrollBottom(false);
    setNewBelowCount(0);
    setGallery(null);
    setGalleryResolved({});
    setGalleryFullResolved({});
    setChatSettingsOpen(false);
    setChatSearchOpen(false);
    setMembersDrawerOpen(false);
    setProfileTarget(null);
    setTopJumpDismissed(false);
    setTopJumpAbove({ unreadAbove: false, atMeAbove: false });
    rowHeightsRef.current.clear();
    setPinnedJumpIdx(-1);
    setFeedScrollWin({ top: 0, height: feedRef.current?.clientHeight || 720 });
    pendingJumpMsgIdRef.current = null;
    aiSummaryAbortRef.current?.abort();
    aiSummaryAbortRef.current = null;
    setAiSummary(null);
    drawerAiAbortRef.current?.abort();
    drawerAiAbortRef.current = null;
    setDrawerAiSummary(null);
    aiDraftAbortRef.current?.abort();
    aiDraftAbortRef.current = null;
    setAiDraftOpen(false);
    setAiDraftLoading(false);
    setAiDraftResult(null);
    setAiDraftError('');
    setMergeForwardFrame(null);
    setReadDetailMsg(null);
    setSelectMode(false);
    setSelectedMsgIds([]);
    setProjectPickerOpen(false);
    lastSelectAnchorRef.current = '';
    setForwardModal(null);
    setRecallTarget(null);
    setEditingMsgId('');
    setEditDraft('');
    setEditSaving(false);
    setEditFeedback(null);
    im.setReadingAtBottom(true);
    prevMsgCountRef.current = 0;
  }, [draftKey]);

  const toggleMsgAlign = useCallback((): void => {
    setMsgAlign((cur: ImMessageAlign) => {
      const next: ImMessageAlign = cur === 'between' ? 'left' : 'between';
      saveImMessageAlign(next);
      return next;
    });
  }, []);

  const toggleSendKeyMode = useCallback((): void => {
    setSendKeyMode((cur: ImSendKeyMode) => {
      const next: ImSendKeyMode = cur === 'enter' ? 'mod_enter' : 'enter';
      saveImSendKeyMode(next);
      return next;
    });
  }, []);

  // 活跃专项清单（供多选底栏「进专项」选择器使用）
  const activeProjects: SnapshotProject[] = useMemo(() => {
    const list = snap?.projects ?? [];
    return list
      .filter((p) => {
        if (!p.key || !p.lead_topic_key) return false;
        const st = selectProjectStatus(p);
        return !st.finished && !st.cancelled && !st.folded && !st.ownerStopped;
      })
      .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
  }, [snap?.projects]);

  useEffect(() => {
    if (!projectPickerOpen) return undefined;
    const onDown = (e: MouseEvent): void => {
      if (projectPickerWrapRef.current && !projectPickerWrapRef.current.contains(e.target as Node)) {
        setProjectPickerOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setProjectPickerOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [projectPickerOpen]);

  // 桌面悬停 80ms 防抖预取会话（触屏手机不预取）
  const handlePrefetchChat = useCallback(
    (c: ImChatSummary): void => {
      if (!desktop || !c.chatId) return;
      if (hoverPrefetchTimerRef.current !== null) window.clearTimeout(hoverPrefetchTimerRef.current);
      hoverPrefetchTimerRef.current = window.setTimeout(() => {
        hoverPrefetchTimerRef.current = null;
        imStateRef.current.prefetchChat(c.chatId, c.chatType);
      }, 80);
    },
    [desktop],
  );

  useEffect(() => () => {
    if (hoverPrefetchTimerRef.current !== null) window.clearTimeout(hoverPrefetchTimerRef.current);
    if (drawerDraftTimerRef.current !== null) window.clearTimeout(drawerDraftTimerRef.current);
    aiSummaryAbortRef.current?.abort();
    drawerAiAbortRef.current?.abort();
    aiDraftAbortRef.current?.abort();
  }, []);

  // 当前可见聊天静止后，空闲低优预取最近 2 张已知编号原图（带 X-Covey-Intent: prefetch、绝不带长 wait、绝不扫后台预取会话）
  useEffect(() => {
    if (!paneActive || !canSeeImages || !im.selectedChatId || im.messagesLoading || im.isTopicMode) return undefined;
    if (getServerDegraded() !== 'ok') return undefined;
    const refs = collectMessagesImageRefs(im.messages);
    if (!refs.length) return undefined;
    const candidates: string[] = [];
    for (let i = refs.length - 1; i >= 0 && candidates.length < 2; i -= 1) {
      const p = refs[i];
      const fullHit = imChatMemory.image(mediaKey(im.cacheScope, im.selectedChatId, p.msgId, p.resourceKey, 'full'));
      const thumbHit = imChatMemory.image(mediaKey(im.cacheScope, im.selectedChatId, p.msgId, p.resourceKey));
      const id = fullHit?.id || thumbHit?.id || p.knownImageId;
      if (id && !candidates.includes(id)) candidates.push(id);
    }
    if (!candidates.length) return undefined;
    const run = (): void => {
      if (getServerDegraded() !== 'ok') return;
      for (const id of candidates) {
        prefetchImBlob(id, 'full', { mode: 'idle' });
      }
    };
    const w = window as unknown as {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof w.requestIdleCallback === 'function') {
      const h = w.requestIdleCallback(run, { timeout: 2200 });
      return () => w.cancelIdleCallback?.(h);
    }
    const t = window.setTimeout(run, 1400);
    return () => window.clearTimeout(t);
  }, [canSeeImages, im.cacheScope, im.isTopicMode, im.messages, im.messagesLoading, im.selectedChatId, paneActive]);

  // 根据当前列表顺序滚动选中会话进左栏可视区域
  const scrollChatRowIntoView = useCallback((chatId: string): void => {
    window.requestAnimationFrame(() => {
      const box = listScrollRef.current;
      if (!box || !chatId) return;
      const target =
        box.querySelector<HTMLElement>(`[data-testid="im-chat-row-${CSS.escape(chatId)}"]`)
        ?? box.querySelector<HTMLElement>(`[data-testid="im-pin-${CSS.escape(chatId)}"]`);
      target?.scrollIntoView({ block: 'nearest' });
    });
  }, []);

  // 跳到下一条未读会话（Alt+U 或已选中「未读」筛选后再点一次）
  const jumpNextUnreadChat = useCallback((): boolean => {
    const cur = imStateRef.current;
    const ordered: ImChatSummary[] = [...cur.pinned, ...cur.visibleChats];
    let hit = findNextUnreadChat(ordered, cur.selectedChatId);
    if (!hit) {
      const allCache = imChatMemory.list(cur.cacheScope, 'all');
      if (allCache) {
        hit = findNextUnreadChat([...allCache.pinned, ...allCache.chats], cur.selectedChatId);
      }
    }
    if (!hit) {
      toast('当前没有未读会话');
      return false;
    }
    cur.selectChat(hit.chatId, hit);
    scrollChatRowIntoView(hit.chatId);
    return true;
  }, [scrollChatRowIntoView]);

  // 全局搜索键盘移动时滚动跟随
  useEffect(() => {
    if (!im.searchQuery.trim()) return;
    const box = listScrollRef.current;
    if (!box) return;
    const node = box.querySelector<HTMLElement>(`[data-search-idx="${searchActiveIdx}"]`);
    node?.scrollIntoView({ block: 'nearest' });
  }, [im.searchQuery, searchActiveIdx]);

  // 动态撤回/编辑时限低开销时钟：仅当平台返回有限时限（>0 秒）且页面活跃时每 30 秒刷新一次
  useEffect(() => {
    const needTick: boolean = paneActive
      && ((im.recallWindowSeconds !== undefined && im.recallWindowSeconds > 0)
        || (im.editWindowSeconds !== undefined && im.editWindowSeconds > 0));
    if (!needTick) return undefined;
    setWindowNowMs(Date.now());
    const id = window.setInterval(() => setWindowNowMs(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, [im.editWindowSeconds, im.recallWindowSeconds, paneActive]);

  const openChatSearchDrawer = useCallback((): void => {
    if (!imStateRef.current.selectedChatId) return;
    imStateRef.current.closeTopicDrawer();
    setMembersDrawerOpen(false);
    setChatSettingsOpen(false);
    setChatSearchOpen(true);
    window.requestAnimationFrame(() => {
      chatSearchInputRef.current?.focus();
      chatSearchInputRef.current?.select();
    });
  }, []);

  const closeChatSearchDrawer = useCallback((): void => {
    setChatSearchOpen(false);
    imStateRef.current.clearChatSearch();
  }, []);

  const openMembersDrawer = useCallback((): void => {
    const cid = imStateRef.current.selectedChatId;
    if (!cid || !canGroupMembers) return;
    imStateRef.current.closeTopicDrawer();
    setChatSearchOpen(false);
    setChatSettingsOpen(false);
    setMembersDrawerOpen(true);
    void imStateRef.current.ensureMembersLoaded(cid);
  }, [canGroupMembers]);

  const closeMembersDrawer = useCallback((): void => {
    setMembersDrawerOpen(false);
  }, []);

  const handleOpenProfileFromMember = useCallback((m: ImMember, anchorEl: HTMLElement): void => {
    const rect = anchorEl.getBoundingClientRect();
    setProfileTarget({
      userId: m.id,
      name: m.name,
      avatarKey: m.avatarKey,
      isBot: m.kind === 'bot',
      anchorRect: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom },
    });
  }, []);

  const handleOpenDmFromProfile = useCallback((p: { userId: string; name: string; avatarKey?: string; isBot?: boolean }): void => {
    void imStateRef.current.openContactDm({
      contactId: p.userId,
      kind: p.isBot ? 'bot' : 'user',
      name: p.name,
      subtitle: '',
      avatarFallback: Array.from(p.name || '?')[0] ?? '?',
      avatarKey: p.avatarKey ?? '',
      existingChatId: '',
      hasChatted: false,
      isExternal: false,
      hint: '',
    });
  }, []);

  const handleTogglePinChat = useCallback(async (chat: ImChatSummary, nextPinned: boolean): Promise<void> => {
    const res = await imStateRef.current.setChatPin(chat, nextPinned);
    if (res.ok) {
      toast.success(nextPinned ? `已置顶「${chat.title}」` : `已取消置顶「${chat.title}」`);
    } else if (res.uncertain) {
      toast.warning(res.errorText || '置顶结果不确定，请去原应用核对');
    } else {
      toast.error(res.errorText || '置顶设置没更新成功');
    }
  }, []);

  const handleToggleMuteChat = useCallback(async (chat: ImChatSummary, nextMuted: boolean): Promise<void> => {
    const res = await imStateRef.current.setChatMute(chat, nextMuted);
    if (res.ok) {
      toast.success(nextMuted ? `已开启「${chat.title}」免打扰` : `已关闭「${chat.title}」免打扰`);
    } else if (res.uncertain) {
      toast.warning(res.errorText || '免打扰结果不确定，请去原应用核对');
    } else {
      toast.error(res.errorText || '免打扰设置没更新成功');
    }
  }, []);

  const runActiveChatSummary = useCallback(async (): Promise<void> => {
    const cur = imStateRef.current;
    if (!cur.selectedChatId) return;
    const pool = cur.isTopicMode ? cur.topicThreads.map((t) => t.rootMessage) : cur.messages;
    const payload = buildImAssistPayload({
      mode: 'summary',
      messages: pool,
      chatTitle: activeMetaRef.current.activeChatTitle,
      chatKind: cur.selectedChat?.chatType ?? 'group',
    });
    if (!payload) {
      toast('当前会话里还没有可整理的文字消息');
      return;
    }
    aiSummaryAbortRef.current?.abort();
    const ac = new AbortController();
    aiSummaryAbortRef.current = ac;
    setAiSummary({ status: 'loading' });
    const parsed = await cur.runImAssist(payload, ac.signal);
    if (ac.signal.aborted) return;
    if (parsed.ok) {
      setAiSummary({ status: 'ready', result: parsed });
    } else {
      setAiSummary({ status: 'error', errorText: parsed.errorText });
    }
  }, []);

  const runDrawerThreadSummary = useCallback(async (): Promise<void> => {
    const cur = imStateRef.current;
    if (!cur.drawerThread) return;
    const pool = [cur.drawerThread.rootMessage, ...cur.drawerMessages];
    const payload = buildImAssistPayload({
      mode: 'summary',
      messages: pool,
      chatTitle: cur.drawerThread.topicTitle || activeMetaRef.current.activeChatTitle,
      chatKind: 'topic',
    });
    if (!payload) {
      toast('当前话题里还没有可整理的文字消息');
      return;
    }
    drawerAiAbortRef.current?.abort();
    const ac = new AbortController();
    drawerAiAbortRef.current = ac;
    setDrawerAiSummary({ status: 'loading' });
    const parsed = await cur.runImAssist(payload, ac.signal);
    if (ac.signal.aborted) return;
    if (parsed.ok) {
      setDrawerAiSummary({ status: 'ready', result: parsed });
    } else {
      setDrawerAiSummary({ status: 'error', errorText: parsed.errorText });
    }
  }, []);

  const runAiDraftReply = useCallback(async (intent: string): Promise<void> => {
    const cur = imStateRef.current;
    if (!cur.selectedChatId) return;
    const payload = buildImAssistPayload({
      mode: 'draft',
      messages: cur.messages,
      chatTitle: activeMetaRef.current.activeChatTitle,
      chatKind: cur.selectedChat?.chatType ?? 'group',
      replyToMsgId: cur.replyTo?.msgId,
      intent,
    });
    if (!payload) {
      setAiDraftError('当前会话里还没有可供参考的文字消息');
      return;
    }
    aiDraftAbortRef.current?.abort();
    const ac = new AbortController();
    aiDraftAbortRef.current = ac;
    setAiDraftLoading(true);
    setAiDraftError('');
    const parsed = await cur.runImAssist(payload, ac.signal);
    if (ac.signal.aborted) return;
    setAiDraftLoading(false);
    if (parsed.ok) {
      setAiDraftResult(parsed);
    } else {
      setAiDraftError(parsed.errorText);
    }
  }, []);

  const handleAiDraftForMessage = useCallback((m: ImMessage): void => {
    imStateRef.current.setReplyTo({
      msgId: m.msgId,
      senderName: m.sender.name,
      snippet: (m.text || m.card?.header?.title || m.attachments[0]?.summary || '').slice(0, 60),
    });
    setAiDraftResult(null);
    setAiDraftError('');
    setAiDraftOpen(true);
  }, []);

  // 点击外部或按 Esc 关闭聊天显示设置弹层
  useEffect(() => {
    if (!chatSettingsOpen) return undefined;
    const onDown = (e: MouseEvent): void => {
      if (chatSettingsWrapRef.current && !chatSettingsWrapRef.current.contains(e.target as Node)) {
        setChatSettingsOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setChatSettingsOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [chatSettingsOpen]);

  // 聊天区快捷键（仅当前窗格聚焦且无弹窗时生效）：
  // - Cmd/Ctrl+F：已选会话开右侧群内搜索，未选会话聚焦左栏搜索；Cmd/Ctrl+Shift+F 始终聚焦左栏搜索
  // - Alt+U（判 e.code === 'KeyU' 兼容 macOS Option+U）：跳下一条未读会话
  // - Alt+↑/↓（先避让分屏纵向切焦 defaultPrevented）：切换相邻会话
  // - Esc：收起群内搜索或退出多选模式
  useEffect(() => {
    if (!paneActive || !paneFocused) return undefined;
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229) return;
      if (gallery || forwardModal || recallTarget || mergeForwardFrame || readDetailMsg) return;
      const mod = e.metaKey || e.ctrlKey;
      const low = e.key.toLowerCase();
      if (mod && !e.altKey && low === 'f') {
        if (e.shiftKey || !im.selectedChatId || !canSearchInChat) {
          e.preventDefault();
          listSearchInputRef.current?.focus();
          listSearchInputRef.current?.select();
          return;
        }
        e.preventDefault();
        openChatSearchDrawer();
        return;
      }
      if (e.altKey && !mod && !e.shiftKey && e.code === 'KeyU') {
        e.preventDefault();
        jumpNextUnreadChat();
        return;
      }
      if (e.altKey && !mod && !e.shiftKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
        if (e.defaultPrevented) return;
        const cur = imStateRef.current;
        const ordered: ImChatSummary[] = [
          ...(!cur.openFolder && cur.filter === 'all' ? cur.pinned : []),
          ...cur.visibleChats,
        ];
        const next = findAdjacentChat(ordered, cur.selectedChatId, e.key === 'ArrowDown' ? 1 : -1);
        if (next) {
          e.preventDefault();
          cur.selectChat(next.chatId, next);
          scrollChatRowIntoView(next.chatId);
        }
        return;
      }
      if (e.key === 'Escape') {
        if (chatCtxMenu) {
          e.preventDefault();
          setChatCtxMenu(null);
        } else if (profileTarget) {
          e.preventDefault();
          setProfileTarget(null);
        } else if (membersDrawerOpen) {
          e.preventDefault();
          closeMembersDrawer();
        } else if (chatSearchOpen) {
          e.preventDefault();
          closeChatSearchDrawer();
        } else if (projectPickerOpen) {
          e.preventDefault();
          setProjectPickerOpen(false);
        } else if (selectMode) {
          e.preventDefault();
          setSelectMode(false);
          setSelectedMsgIds([]);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    canSearchInChat,
    chatCtxMenu,
    chatSearchOpen,
    closeChatSearchDrawer,
    closeMembersDrawer,
    forwardModal,
    gallery,
    im.selectedChatId,
    jumpNextUnreadChat,
    membersDrawerOpen,
    mergeForwardFrame,
    openChatSearchDrawer,
    paneActive,
    paneFocused,
    profileTarget,
    projectPickerOpen,
    readDetailMsg,
    recallTarget,
    scrollChatRowIntoView,
    selectMode,
  ]);

  // 切换话题抽屉目标时保存旧抽屉草稿并恢复新抽屉独立草稿（key = drawer:<threadId>，不污染左栏 [草稿]）
  useEffect(() => {
    if (drawerDraftTimerRef.current !== null) {
      window.clearTimeout(drawerDraftTimerRef.current);
      drawerDraftTimerRef.current = null;
    }
    const prevKey = drawerDraftKeyRef.current;
    if (prevKey) {
      const prevSt = drawerDraftStateRef.current;
      sharedDraftsRef.current = saveImDraft(
        im.cacheScope,
        sharedDraftsRef.current,
        prevKey,
        prevSt.text.trim() || prevSt.mentions.length
          ? { text: prevSt.text, mentions: prevSt.mentions, replyTo: null, replyInThread: false, syncToChat: prevSt.syncToChat }
          : null,
      );
    }
    const nextKey = im.drawerThread?.threadId ? `drawer:${im.drawerThread.threadId}` : '';
    drawerDraftKeyRef.current = nextKey;
    const restored = nextKey ? sharedDraftsRef.current.get(nextKey) : undefined;
    setDrawerText(restored?.text ?? '');
    setDrawerMentions(restored?.mentions ?? []);
    setDrawerSyncToChat(Boolean(restored?.syncToChat));
    setDrawerMentionTrigger(null);
    setDrawerMentionForceOpen(false);
    setDrawerMentionIdx(0);
    setDrawerPreviewIdx(null);
    drawerPrevCountRef.current = 0;
    if (!im.drawerThread) return;
    const shouldFocus: boolean = drawerFocusWantedRef.current || (desktop && im.drawerReplyCount === 0);
    drawerFocusWantedRef.current = false;
    if (shouldFocus) {
      window.requestAnimationFrame(() => drawerTaRef.current?.focus());
    }
  }, [desktop, im.cacheScope, im.drawerReplyCount, im.drawerThread?.threadId]);

  // 抽屉草稿 350ms 防抖写入共享草稿表
  useEffect(() => {
    const dKey = drawerDraftKeyRef.current;
    if (!dKey) return undefined;
    if (drawerDraftTimerRef.current !== null) window.clearTimeout(drawerDraftTimerRef.current);
    drawerDraftTimerRef.current = window.setTimeout(() => {
      drawerDraftTimerRef.current = null;
      const st = drawerDraftStateRef.current;
      sharedDraftsRef.current = saveImDraft(
        im.cacheScope,
        sharedDraftsRef.current,
        dKey,
        st.text.trim() || st.mentions.length
          ? { text: st.text, mentions: st.mentions, replyTo: null, replyInThread: false, syncToChat: st.syncToChat }
          : null,
      );
    }, 350);
    return () => {
      if (drawerDraftTimerRef.current !== null) {
        window.clearTimeout(drawerDraftTimerRef.current);
        drawerDraftTimerRef.current = null;
      }
    };
  }, [drawerMentions, drawerSyncToChat, drawerText, im.cacheScope]);

  // 抽屉 @ 提及候选列表（复用主输入区成员缓存与过滤）
  const drawerMentionOpen: boolean = Boolean(
    im.drawerThread && canMentions && (drawerMentionTrigger || drawerMentionForceOpen),
  );
  const drawerFilteredMembers: ImMember[] = useMemo(() => {
    if (!drawerMentionOpen) return [];
    return filterMembersLocal(im.members, drawerMentionTrigger?.query ?? '', {
      allowMentionAll,
      totalCount: im.membersTotal,
    });
  }, [allowMentionAll, drawerMentionOpen, drawerMentionTrigger?.query, im.members, im.membersTotal]);

  useEffect(() => {
    setDrawerMentionIdx(0);
  }, [drawerMentionOpen, drawerMentionTrigger?.query]);

  useEffect(() => {
    if (!drawerMentionOpen || !drawerFilteredMembers.length) return;
    const keys = computeVisibleMemberAvatarKeys(drawerFilteredMembers, Math.max(0, drawerMentionIdx - 2), IM_MEMBER_VISIBLE_AVATARS);
    if (keys.length) im.requestAvatars(keys, { priority: true });
  }, [drawerFilteredMembers, drawerMentionIdx, drawerMentionOpen, im]);

  const closeDrawerMention = useCallback((): void => {
    setDrawerMentionTrigger(null);
    setDrawerMentionForceOpen(false);
    setDrawerMentionIdx(0);
  }, []);

  const openDrawerMention = useCallback((): void => {
    if (!canMentions || !im.selectedChatId) return;
    void im.ensureMembersLoaded(im.selectedChatId);
    const ta = drawerTaRef.current;
    const pos = ta?.selectionStart ?? drawerText.length;
    const existing = detectAtTrigger(drawerText, pos);
    if (existing) {
      setDrawerMentionTrigger(existing);
      setDrawerMentionForceOpen(true);
      ta?.focus();
      return;
    }
    const prevCh = pos > 0 ? (drawerText[pos - 1] ?? '') : '';
    const insert = prevCh && /[\w.%+-]/u.test(prevCh) ? ' @' : '@';
    const nextVal = `${drawerText.slice(0, pos)}${insert}${drawerText.slice(pos)}`;
    const nextPos = pos + insert.length;
    setDrawerText(nextVal);
    setDrawerMentionTrigger({ start: nextPos - 1, end: nextPos, query: '' });
    setDrawerMentionForceOpen(true);
    window.requestAnimationFrame(() => {
      ta?.focus();
      ta?.setSelectionRange(nextPos, nextPos);
    });
  }, [canMentions, drawerText, im]);

  const pickDrawerMember = useCallback(
    (member: ImMember): void => {
      const ta = drawerTaRef.current;
      const curPos = ta?.selectionStart ?? drawerText.length;
      const trigger = drawerMentionTrigger ?? { start: curPos, end: curPos };
      const { nextText, nextCursor, nextMentions } = applyMentionPick(
        drawerText,
        trigger,
        member,
        drawerMentions,
      );
      setDrawerText(nextText);
      setDrawerMentions(nextMentions);
      closeDrawerMention();
      window.requestAnimationFrame(() => {
        ta?.focus();
        ta?.setSelectionRange(nextCursor, nextCursor);
      });
    },
    [closeDrawerMention, drawerMentionTrigger, drawerMentions, drawerText],
  );

  // 抽屉回复框随行数自动撑高
  useLayoutEffect(() => {
    const ta = drawerTaRef.current;
    if (!ta) return;
    ta.style.height = 'auto';
    const maxH: number = desktop ? 112 : 92;
    ta.style.height = `${Math.max(36, Math.min(maxH, ta.scrollHeight))}px`;
  }, [drawerText, desktop, im.drawerThread?.threadId]);

  const activeFeedLen: number = im.isTopicMode ? im.topicThreads.length : im.messages.length;

  // 上拉翻页后保持阅读锚点；新消息/新话题到达且原本接近底部时自动贴底，停在上方时累计新消息浮标数
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = feedRef.current;
    if (!el) return;
    if (prevScrollAnchorRef.current) {
      const { height, top } = prevScrollAnchorRef.current;
      prevScrollAnchorRef.current = null;
      const delta: number = el.scrollHeight - height;
      if (delta > 0) el.scrollTop = top + delta;
      setFeedScrollWin({ top: el.scrollTop, height: el.clientHeight || 720 });
      prevMsgCountRef.current = activeFeedLen;
      return;
    }
    const prevCount: number = prevMsgCountRef.current;
    prevMsgCountRef.current = activeFeedLen;
    if (im.anchorMode || im.anchorSeq > lastHandledAnchorSeqRef.current) return;
    if (activeFeedLen > prevCount) {
      const nearBottom: boolean = prevCount === 0 || el.scrollHeight - el.clientHeight - el.scrollTop < 140;
      if (nearBottom) {
        el.scrollTop = el.scrollHeight;
        setFeedScrollWin({ top: el.scrollTop, height: el.clientHeight || 720 });
        // 长会话尾部行挂载并实测高度后可能撑高 scrollHeight，下一帧补齐贴底
        if (!im.isTopicMode && activeFeedLen > IM_RENDER_WINDOW_THRESHOLD) {
          window.requestAnimationFrame(() => {
            const box = feedRef.current;
            if (!box) return;
            box.scrollTop = box.scrollHeight;
            setFeedScrollWin({ top: box.scrollTop, height: box.clientHeight || 720 });
          });
        }
        setNewBelowCount(0);
        if (showScrollBottomRef.current) setShowScrollBottom(false);
      } else if (prevCount > 0) {
        setNewBelowCount((n: number) => n + (activeFeedLen - prevCount));
      }
    }
  }, [activeFeedLen, im.anchorMode, im.anchorSeq, im.isTopicMode, im.messages, im.topicThreads]);

  // 搜索定位上下文加载完成后，自动居中滚动并闪动高亮目标消息（兼容长会话滑动窗口）
  useEffect(() => {
    if (!im.anchorSeq || im.anchorSeq === lastHandledAnchorSeqRef.current) return;
    if (!im.anchorMsgId || im.messagesLoading || !im.messages.length) return;
    const targetId = im.anchorMsgId;
    const feed = feedRef.current;
    if (!feed) return;
    const nodes = feed.querySelectorAll<HTMLElement>('[data-msg-id]');
    let target: HTMLElement | null = null;
    for (const node of Array.from(nodes)) {
      if (node.dataset.msgId === targetId) {
        target = node;
        break;
      }
    }
    lastHandledAnchorSeqRef.current = im.anchorSeq;
    if (!target) {
      const idx = rowIndexByMsgIdRef.current.get(targetId);
      if (idx !== undefined) {
        const approxTop = Math.max(0, renderWinRef.current.offsetOf(idx) - Math.floor((feed.clientHeight || 600) * 0.4));
        feed.scrollTop = approxTop;
        setFeedScrollWin({ top: approxTop, height: feed.clientHeight || 720 });
        setPinnedJumpIdx(idx);
        pendingJumpMsgIdRef.current = { msgId: targetId, block: 'center' };
        return;
      }
      toast('未在当前上下文中找到目标消息，可向上翻页或回到最新');
      return;
    }
    target.scrollIntoView({ behavior: 'auto', block: 'center' });
    setFlashMsgId(targetId);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => {
      flashTimerRef.current = null;
      setFlashMsgId((cur) => (cur === targetId ? '' : cur));
    }, 1800);
  }, [im.anchorMsgId, im.anchorSeq, im.messages, im.messagesLoading]);

  useEffect(() => () => {
    if (flashTimerRef.current !== null) {
      window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = null;
    }
    if (scrollWinRafRef.current !== null) {
      window.cancelAnimationFrame(scrollWinRafRef.current);
      scrollWinRafRef.current = null;
    }
  }, []);

  // 抽屉内分页保持阅读锚点，新回复贴底
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = drawerFeedRef.current;
    if (!el || !im.drawerThread) return;
    if (drawerScrollAnchorRef.current) {
      const { height, top } = drawerScrollAnchorRef.current;
      drawerScrollAnchorRef.current = null;
      const delta: number = el.scrollHeight - height;
      if (delta > 0) el.scrollTop = top + delta;
      drawerPrevCountRef.current = im.drawerMessages.length;
      return;
    }
    const prevCount: number = drawerPrevCountRef.current;
    drawerPrevCountRef.current = im.drawerMessages.length;
    if (im.drawerMessages.length > prevCount) {
      const nearBottom: boolean = prevCount === 0 || el.scrollHeight - el.clientHeight - el.scrollTop < 140;
      if (nearBottom) el.scrollTop = el.scrollHeight;
    }
  }, [im.drawerMessages, im.drawerThread]);

  // 多图灯箱：打开同消息/同会话图片集合并按需补拉当前及相邻图片
  const imStateRef = useRef(im);
  imStateRef.current = im;

  const openLightbox = useCallback(
    (msgId: string, resourceKey: string, loaded?: ImMediaImage, source: 'main' | 'drawer' = 'main'): void => {
      const cur = imStateRef.current;
      const chatId: string = cur.selectedChatId;
      if (!chatId || !resourceKey) return;
      const poolMsgs: readonly ImMessage[] =
        source === 'drawer' && cur.drawerThread
          ? [cur.drawerThread.rootMessage, ...cur.drawerMessages]
          : cur.isTopicMode
            ? cur.topicThreads.map((t: ImThreadSummary) => t.rootMessage)
            : cur.messages;
      const photos: ImGalleryPhotoRef[] = collectMessagesImageRefs(poolMsgs);
      let idx: number = photos.findIndex((p) => p.msgId === msgId && p.resourceKey === resourceKey);
      if (idx === -1) {
        photos.unshift({ msgId, resourceKey, name: '图片' });
        idx = 0;
      }
      const seededThumb: Record<string, ImMediaImage> = {};
      const seededFull: Record<string, ImMediaImage> = {};
      for (const p of photos) {
        const key = `${p.msgId}\n${p.resourceKey}`;
        const thumbHit = imChatMemory.image(mediaKey(cur.cacheScope, chatId, p.msgId, p.resourceKey));
        if (thumbHit) seededThumb[key] = thumbHit;
        else if (p.knownImageId) seededThumb[key] = { id: p.knownImageId, w: p.width ?? 0, h: p.height ?? 0 };
        const fullHit = imChatMemory.image(mediaKey(cur.cacheScope, chatId, p.msgId, p.resourceKey, 'full'));
        if (fullHit) seededFull[key] = fullHit;
      }
      if (loaded) seededThumb[`${msgId}\n${resourceKey}`] = loaded;
      setGalleryResolved(seededThumb);
      setGalleryFullResolved(seededFull);
      setGalleryFullError({});
      setGallery({ chatId, photos, at: idx });
    },
    [],
  );

  const openDrawerLightbox = useCallback(
    (msgId: string, resourceKey: string, loaded?: ImMediaImage): void => openLightbox(msgId, resourceKey, loaded, 'drawer'),
    [openLightbox],
  );

  // 灯箱打开/翻页时以 variant: 'full' 最高优先级拉取当前张原图，相邻张先补齐缓存
  useEffect(() => {
    if (!gallery) return undefined;
    let live = true;
    const indices: number[] = [gallery.at, gallery.at - 1, gallery.at + 1].filter(
      (i) => i >= 0 && i < gallery.photos.length,
    );
    for (const i of indices) {
      const p = gallery.photos[i];
      const k = `${p.msgId}\n${p.resourceKey}`;
      const isCurrent = i === gallery.at;
      const att: ImAttachment = {
        kind: 'image',
        name: p.name || '图片',
        summary: '[图片]',
        resourceKey: p.resourceKey,
        ...(p.width ? { width: p.width } : {}),
        ...(p.height ? { height: p.height } : {}),
      };
      if (isCurrent) {
        if (!galleryFullResolved[k] && !galleryFullError[k]) {
          const fullHit = imChatMemory.image(mediaKey(im.cacheScope, gallery.chatId, p.msgId, p.resourceKey, 'full'));
          if (fullHit) {
            setGalleryFullResolved((prev) => (prev[k] ? prev : { ...prev, [k]: fullHit }));
          } else {
            void im
              .fetchMedia(gallery.chatId, p.msgId, att, {
                variant: 'full',
                priority: IM_MEDIA_PRIO.LIGHTBOX,
                pinned: true,
              })
              .then((res) => {
                if (!live || res.cancelled) return;
                if (res.image) {
                  const gotImg = res.image;
                  setGalleryFullResolved((prev) => (prev[k] ? prev : { ...prev, [k]: gotImg }));
                } else {
                  setGalleryFullError((prev) => ({ ...prev, [k]: res.reason || '原图未取到' }));
                }
              });
          }
        }
      } else if (!galleryResolved[k]) {
        const memHit = imChatMemory.image(mediaKey(im.cacheScope, gallery.chatId, p.msgId, p.resourceKey));
        if (memHit) {
          setGalleryResolved((prev) => (prev[k] ? prev : { ...prev, [k]: memHit }));
        } else {
          void im
            .fetchMedia(gallery.chatId, p.msgId, att, {
              variant: 'thumb',
              priority: IM_MEDIA_PRIO.VIEWPORT,
              pinned: true,
            })
            .then((res) => {
              if (!live || !res.image) return;
              const gotImg = res.image;
              setGalleryResolved((prev) => (prev[k] ? prev : { ...prev, [k]: gotImg }));
            });
        }
      }
    }
    return () => {
      live = false;
    };
  }, [gallery, galleryFullError, galleryFullResolved, galleryResolved, im]);

  const galleryLightboxItems: ImLightboxItem[] = useMemo(() => {
    if (!gallery) return [];
    return gallery.photos.map((p: ImGalleryPhotoRef): ImLightboxItem => {
      const k = `${p.msgId}\n${p.resourceKey}`;
      const thumbHit =
        galleryResolved[k]
        ?? imChatMemory.image(mediaKey(im.cacheScope, gallery.chatId, p.msgId, p.resourceKey))
        ?? (p.knownImageId ? { id: p.knownImageId, w: p.width ?? 0, h: p.height ?? 0 } : undefined);
      const fullHit =
        galleryFullResolved[k]
        ?? imChatMemory.image(mediaKey(im.cacheScope, gallery.chatId, p.msgId, p.resourceKey, 'full'));
      return {
        msgId: p.msgId,
        resourceKey: p.resourceKey,
        name: p.name || '图片',
        thumbId: thumbHit?.id || undefined,
        fullId: fullHit?.id || undefined,
        ...(galleryFullError[k] ? { fullError: galleryFullError[k] } : {}),
        width: fullHit?.w || thumbHit?.w || p.width,
        height: fullHit?.h || thumbHit?.h || p.height,
      };
    });
  }, [gallery, galleryFullError, galleryFullResolved, galleryResolved, im.cacheScope]);

  const handleLightboxRetryFull = useCallback((item: ImLightboxItem): void => {
    const k = `${item.msgId}\n${item.resourceKey}`;
    setGalleryFullError((prev) => {
      if (!prev[k]) return prev;
      const next = { ...prev };
      delete next[k];
      return next;
    });
  }, []);

  const handleLightboxExpire = useCallback(
    async (item: ImLightboxItem, badImageId: string, variant: 'thumb' | 'full'): Promise<boolean> => {
      if (!gallery) return false;
      const att: ImAttachment = {
        kind: 'image',
        name: item.name || '图片',
        summary: '[图片]',
        resourceKey: item.resourceKey,
      };
      const res = await imStateRef.current.recoverExpiredMedia(gallery.chatId, item.msgId, att, badImageId, variant);
      if (!res.image) return false;
      const k = `${item.msgId}\n${item.resourceKey}`;
      if (variant === 'full') {
        setGalleryFullResolved((prev) => ({ ...prev, [k]: res.image! }));
      } else {
        setGalleryResolved((prev) => ({ ...prev, [k]: res.image! }));
      }
      return true;
    },
    [gallery],
  );

  const enqueueFilesTo = useCallback(
    async (targetAtts: ReturnType<typeof useAttachments>, incoming: FileList | File[]): Promise<void> => {
      if (!canSendImage && !canSendFile) return;
      const rawList: File[] = Array.from(incoming);
      if (!rawList.length) return;
      const prepared: File[] = await prepareImFiles(rawList);
      const accepted: File[] = [];
      const blocked: string[] = [];
      for (const f of prepared) {
        const isImg: boolean = f.type.startsWith('image/') && f.type !== 'image/svg+xml';
        if (isImg && !canSendImage && !canSendFile) {
          blocked.push(`${f.name}（当前插件不支持发图片）`);
          continue;
        }
        if (!isImg && !canSendFile) {
          blocked.push(`${f.name}（当前插件仅支持发图片）`);
          continue;
        }
        accepted.push(f);
      }
      if (blocked.length) toast.error(blocked[0]);
      if (!accepted.length) return;
      const warn: string = targetAtts.add(accepted);
      if (warn) toast.error(warn);
    },
    [canSendFile, canSendImage],
  );

  const enqueueDrawerFiles = useCallback(
    async (incoming: FileList | File[]): Promise<void> => enqueueFilesTo(drawerAtts, incoming),
    [drawerAtts, enqueueFilesTo],
  );

  const canDrawerSubmitNow: boolean =
    canSend
    && canReply
    && drawerAtts.ready
    && ((canSendText && Boolean(drawerText.trim())) || drawerAtts.files.length > 0);

  const handleDrawerSend = useCallback((): void => {
    if (!canDrawerSubmitNow || !im.drawerThread) return;
    const text: string = canSendText ? drawerText.trim() : '';
    const files: SayFile[] = [...drawerAtts.files];
    const mentions: PluginImMention[] = [...drawerMentions];
    if (!text && !files.length) return;
    closeDrawerMention();
    if (drawerDraftTimerRef.current !== null) {
      window.clearTimeout(drawerDraftTimerRef.current);
      drawerDraftTimerRef.current = null;
    }
    if (drawerDraftKeyRef.current) {
      sharedDraftsRef.current = saveImDraft(im.cacheScope, sharedDraftsRef.current, drawerDraftKeyRef.current, null);
    }
    setDrawerText('');
    setDrawerMentions([]);
    drawerAtts.clear();
    void im.sendDrawerReply(text, mentions, files, drawerSyncToChat, resolveImSendFormat(canSendMarkdown, drawerMarkdown));
    if (desktop) drawerTaRef.current?.focus();
  }, [canDrawerSubmitNow, canSendMarkdown, canSendText, closeDrawerMention, desktop, drawerAtts, drawerMarkdown, drawerMentions, drawerSyncToChat, drawerText, im]);

  const openDrawerFor = useCallback(
    (target: ImOpenThreadTarget, previews: readonly ImThreadPreviewReply[] = [], focusInput = false): void => {
      setChatSearchOpen(false);
      setMembersDrawerOpen(false);
      drawerAiAbortRef.current?.abort();
      setDrawerAiSummary(null);
      drawerFocusWantedRef.current = focusInput;
      im.openTopicDrawer(target, previews);
    },
    [im],
  );

  const visibleThreadActivity: readonly ImThreadActivity[] = useMemo(() => {
    const chatId: string = im.selectedChatId;
    if (!chatId || im.threadActivity.length === 0) return [];
    return im.threadActivity.filter(
      (act: ImThreadActivity) => !dismissedActivityKeys.has(`${chatId}:${threadActivityDismissKey(act)}`),
    );
  }, [dismissedActivityKeys, im.selectedChatId, im.threadActivity]);

  useEffect(() => {
    setThreadActivityExpanded(false);
  }, [im.selectedChatId]);

  useEffect(() => {
    if (visibleThreadActivity.length <= 1) setThreadActivityExpanded(false);
  }, [visibleThreadActivity.length]);

  const handleDismissThreadActivity = useCallback((): void => {
    const chatId: string = im.selectedChatId;
    if (!chatId || visibleThreadActivity.length === 0) return;
    setDismissedActivityKeys((prev: ReadonlySet<string>) => {
      const next = new Set(prev);
      for (const act of visibleThreadActivity) {
        next.add(`${chatId}:${threadActivityDismissKey(act)}`);
      }
      return next;
    });
    setThreadActivityExpanded(false);
  }, [im.selectedChatId, visibleThreadActivity]);

  const handleOpenThreadActivity = useCallback(
    (act: ImThreadActivity): void => {
      const chatId: string = im.selectedChatId;
      if (!chatId) return;
      const existingRoot: ImMessage | undefined = im.messages.find(
        (m: ImMessage) => m.msgId === act.rootMsgId || (Boolean(act.threadId) && m.threadId === act.threadId),
      );
      const rootMessage: ImMessage = existingRoot ?? {
        msgId: act.rootMsgId || act.threadId,
        sender: { id: '', name: '话题', kind: 'user', isSelf: false, avatarKey: '' },
        msgType: 'text',
        text: '',
        mentions: [],
        threadId: act.threadId,
        attachments: [],
        createdAt: '',
        deleted: false,
        openUrl: null,
      };
      setThreadActivityExpanded(false);
      openDrawerFor(
        {
          chatId,
          threadId: act.threadId,
          rootMsgId: act.rootMsgId || rootMessage.msgId,
          topicTitle: act.rootTitle,
          rootMessage,
          replyCount: Math.max(act.replyCount, existingRoot?.replyCount ?? 0),
          isNormalGroupThread: !im.isTopicMode,
        },
        existingRoot?.threadPreview ?? [],
      );
    },
    [im.isTopicMode, im.messages, im.selectedChatId, openDrawerFor],
  );

  const showThreadActivityBar: boolean = Boolean(
    !selectMode && !im.draftDm && !im.isTopicMode && !im.anchorMode && visibleThreadActivity.length > 0,
  );

  const onPaneDragEnter = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    if (!Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setDragActive(true);
  };

  const onPaneDragOver = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    if (!Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
  };

  const onPaneDragLeave = (e: React.DragEvent<HTMLElement>): void => {
    if (!dragActive) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDragActive(false);
  };

  const onPaneDrop = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    e.preventDefault();
    dragDepthRef.current = 0;
    setDragActive(false);
    if (e.dataTransfer.files?.length) {
      composerHandleRef.current?.addFiles(e.dataTransfer.files);
    }
  };

  const unreadMarkers = useMemo(
    () =>
      computeUnreadMarkers(im.messages, {
        entryReadPos: im.entryReadPos,
        entryAtMePos: im.entryAtMePos,
        entryUnreadCount: im.entryUnreadCount,
      }),
    [im.entryAtMePos, im.entryReadPos, im.entryUnreadCount, im.messages],
  );

  const syncTopJumpVisibility = useCallback(
    (feedEl: HTMLDivElement | null): void => {
      if (!feedEl || im.isTopicMode || topJumpDismissed) {
        setTopJumpAbove((prev) => (prev.unreadAbove || prev.atMeAbove ? { unreadAbove: false, atMeAbove: false } : prev));
        return;
      }
      const feedTop = feedEl.getBoundingClientRect().top;
      const isMsgAbove = (msgId: string): boolean => {
        if (!msgId) return false;
        const win = renderWinRef.current;
        if (win.windowed) {
          const idx = rowIndexByMsgIdRef.current.get(msgId);
          if (idx !== undefined && idx < win.start) return true;
        }
        const node = feedEl.querySelector<HTMLElement>(`[data-msg-id="${CSS.escape(msgId)}"]`);
        if (!node) return false;
        return node.getBoundingClientRect().bottom < feedTop + 12;
      };
      const unreadAbove: boolean =
        unreadMarkers.firstUnreadAboveLoaded
        || (unreadMarkers.unreadCount > 0 && isMsgAbove(unreadMarkers.firstUnreadMsgId));
      const atMeAbove: boolean =
        unreadMarkers.atMeAboveLoaded
        || (unreadMarkers.atMePos > 0 && isMsgAbove(unreadMarkers.atMeMsgId));
      setTopJumpAbove((prev) =>
        prev.unreadAbove === unreadAbove && prev.atMeAbove === atMeAbove ? prev : { unreadAbove, atMeAbove },
      );
    },
    [im.isTopicMode, topJumpDismissed, unreadMarkers],
  );

  useEffect(() => {
    const raf = window.requestAnimationFrame(() => syncTopJumpVisibility(feedRef.current));
    return () => window.cancelAnimationFrame(raf);
  }, [im.messages.length, syncTopJumpVisibility]);

  const onFeedScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el: HTMLDivElement = e.currentTarget;
    const distFromBottom: number = el.scrollHeight - el.clientHeight - el.scrollTop;
    const atBottom: boolean = distFromBottom < 80;
    im.setReadingAtBottom(atBottom);
    if (atBottom && newBelowCount > 0) setNewBelowCount(0);
    const shouldShowBtn: boolean = distFromBottom > 220;
    if (shouldShowBtn !== showScrollBottomRef.current) {
      setShowScrollBottom(shouldShowBtn);
    }
    if (!im.isTopicMode && displayRowsLenRef.current > IM_RENDER_WINDOW_THRESHOLD) {
      if (scrollWinRafRef.current === null) {
        scrollWinRafRef.current = window.requestAnimationFrame(() => {
          scrollWinRafRef.current = null;
          const box = feedRef.current;
          if (!box) return;
          const nextTop = box.scrollTop;
          const nextH = box.clientHeight || 720;
          setFeedScrollWin((prev) =>
            Math.abs(prev.top - nextTop) < 36 && Math.abs(prev.height - nextH) < 24
              ? prev
              : { top: nextTop, height: nextH },
          );
        });
      }
    }
    syncTopJumpVisibility(el);
    if (im.isTopicMode) {
      if (el.scrollTop < 64 && im.topicsHasMore && !im.topicsLoadingOlder && !im.topicsLoading) {
        prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
        void im.loadOlderTopics();
      }
      return;
    }
    if (im.anchorMode && distFromBottom < 64 && !im.loadingNewer && !im.messagesLoading) {
      void im.loadNewerMessages();
    }
    if (el.scrollTop < 64 && im.messagesHasMore && !im.loadingOlder && !im.messagesLoading) {
      prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
      void im.loadOlderMessages();
    }
  };

  const onDrawerScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el: HTMLDivElement = e.currentTarget;
    if (el.scrollTop < 64 && im.drawerHasMore && !im.drawerLoadingOlder && !im.drawerLoading) {
      drawerScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
      void im.loadOlderDrawerMessages();
    }
  };

  const jumpToMessage = useCallback((msgId: string): void => {
    const feed = feedRef.current;
    if (!feed || !msgId) return;
    const nodes = feed.querySelectorAll<HTMLElement>('[data-msg-id]');
    let target: HTMLElement | null = null;
    for (const node of Array.from(nodes)) {
      if (node.dataset.msgId === msgId) {
        target = node;
        break;
      }
    }
    if (!target) {
      const idx = rowIndexByMsgIdRef.current.get(msgId);
      if (idx !== undefined) {
        const approxTop = Math.max(0, renderWinRef.current.offsetOf(idx) - Math.floor((feed.clientHeight || 600) * 0.4));
        feed.scrollTop = approxTop;
        setFeedScrollWin({ top: approxTop, height: feed.clientHeight || 720 });
        setPinnedJumpIdx(idx);
        pendingJumpMsgIdRef.current = { msgId, block: 'center' };
        return;
      }
      toast('原消息不在当前已加载记录中，可向上翻页查看');
      return;
    }
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setFlashMsgId(msgId);
    window.setTimeout(() => {
      setFlashMsgId((cur) => (cur === msgId ? '' : cur));
    }, 1500);
  }, []);

  const copyMessageText = useCallback((m: ImMessage): void => {
    const parts: string[] = [];
    if (m.card?.header?.title) parts.push(m.card.header.title);
    if (m.text.trim()) parts.push(m.text.trim());
    else if (m.summaryCard?.title) parts.push(m.summaryCard.title);
    else if (m.attachments.length) parts.push(m.attachments.map((a) => a.name || a.summary).join('\n'));
    const body = parts.join('\n').trim();
    if (!body) return;
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(body).then(
        () => toast.success('已复制消息'),
        () => toast.error('复制失败，请手动选中复制'),
      );
    }
  }, []);

  const triggerFileDownload = useCallback(
    async (chatId: string, msgId: string, att: { resourceKey?: string; name?: string }): Promise<void> => {
      const key = `${msgId}:${att.resourceKey ?? att.name ?? ''}`;
      if (downloadingKey === key) return;
      setDownloadingKey(key);
      try {
        const res = await im.downloadMediaFile(chatId, msgId, att);
        if (!res.ok) toast.error(res.reason || '文件下载失败');
      } finally {
        setDownloadingKey((cur) => (cur === key ? '' : cur));
      }
    },
    [downloadingKey, im],
  );

  const activeChatTitle: string = im.draftDm?.title || im.selectedChat?.title || app.title;
  const hasChatOwnSplit: boolean = Boolean(
    im.selectedChat && (im.selectedChat.humanCount !== undefined || im.selectedChat.botCount !== undefined),
  );
  const activeChatSubtitle: string = im.draftDm
    ? [im.draftDm.subtitle, '新私聊'].filter(Boolean).join(' · ')
    : im.selectedChat && im.selectedChat.chatType !== 'dm'
      ? formatGroupMemberSummary({
          isTopic: im.selectedChat.chatType === 'topic',
          memberCount: im.selectedChat.memberCount ?? im.membersTotal,
          humanCount: im.selectedChat.humanCount ?? im.membersHumanCount,
          botCount: im.selectedChat.botCount ?? im.membersBotCount,
          truncated: !hasChatOwnSplit && im.membersTruncated,
        })
      : im.selectedChat?.alias || '';
  const activeOpenUrl: string | null = im.draftDm?.openUrl || im.selectedChat?.openUrl || app.externalUrl;

  const activeMetaRef = useRef({ activeChatTitle, activeOpenUrl });
  activeMetaRef.current = { activeChatTitle, activeOpenUrl };

  const canUseSplitView = useCallback((): boolean => {
    return Boolean(openInSplit && typeof window !== 'undefined' && window.innerWidth >= MIN_SPLIT_VIEWPORT_W);
  }, [openInSplit]);

  const openSplitTargetOrNav = useCallback(
    (target: PaneTarget): boolean => {
      if (canUseSplitView() && openInSplit) {
        return openInSplit(target);
      }
      void navigate(paneTargetPath(target));
      return false;
    },
    [canUseSplitView, navigate, openInSplit],
  );

  // 点击消息下的直答话题徽标：先发 topic_fetch 取回外部话题数据，再在右侧新窗格分屏打开 /topics/<key>
  const handleOpenCoveyTopic = useCallback(
    (ct: ImCoveyTopic): void => {
      if (!ct.canOpen || !ct.key) return;
      if (canDo(settingsRes?.data?.ops, 'topic_fetch')) {
        void requestTopicFetch(ct.key, qc);
      }
      const existsInSnap: boolean = Boolean(snap?.topics?.some((t) => t.key === ct.key));
      const target: PaneTarget = existsInSnap
        ? { kind: 'topic', key: ct.key }
        : { kind: 'topic', key: ct.key, search: '?fetch=1&from=chat' };
      openSplitTargetOrNav(target);
    },
    [openSplitTargetOrNav, qc, settingsRes?.data?.ops, snap?.topics],
  );

  // 转给管家 / 进专项 / 开新话题：严格只预填草稿不自动发；桌面可分屏时优先右侧分屏打开保留原群
  const sendDraftToButler = useCallback(
    (quote: string): void => {
      if (!quote) return;
      const butlerKey: string | null = snap?.butler_key ?? null;
      if (butlerKey) {
        setDraft(butlerKey, withQuote(quote, getDraft(butlerKey)));
        const splitOpened = openSplitTargetOrNav({ kind: 'butler' });
        toast.success(splitOpened ? '已在右侧分屏预填至管家草稿，确认后再发送' : '已预填至管家草稿，确认后再发送');
        return;
      }
      setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
      const splitOpened = openSplitTargetOrNav({ kind: 'new' });
      toast.success(splitOpened ? '已在右侧分屏预填至新话题草稿，确认后再开始' : '已预填至新话题草稿，确认后再开始');
    },
    [openSplitTargetOrNav, snap?.butler_key],
  );

  const sendDraftToProject = useCallback(
    (project: SnapshotProject, mode: 'lead' | 'new_topic', quote: string): void => {
      if (!quote) return;
      setProjectPickerOpen(false);
      if (mode === 'lead' && project.lead_topic_key) {
        setDraft(project.lead_topic_key, withQuote(quote, getDraft(project.lead_topic_key)));
        const splitOpened = openSplitTargetOrNav({ kind: 'project', key: project.key });
        toast.success(splitOpened ? `已在右侧分屏预填至「${project.title}」负责人草稿` : `已预填至「${project.title}」负责人草稿`);
        return;
      }
      setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
      const splitOpened = openSplitTargetOrNav({ kind: 'new', search: `?project=${encodeURIComponent(project.key)}` });
      toast.success(splitOpened ? `已在右侧分屏预填至「${project.title}」新话题草稿` : `已预填至「${project.title}」新话题草稿`);
    },
    [openSplitTargetOrNav],
  );

  const prefillToButler = useCallback(
    (msg: ImMessage): void => {
      const quote: string = formatImMessageDraft({
        appTitle: app.shortTitle || app.title,
        chatTitle: activeMetaRef.current.activeChatTitle,
        senderName: msg.sender.name,
        text: msg.text || msg.card?.header?.title || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
        openUrl: msg.openUrl || activeMetaRef.current.activeOpenUrl,
      });
      sendDraftToButler(quote);
    },
    [app.shortTitle, app.title, sendDraftToButler],
  );

  const prefillToNewTopic = useCallback((msg: ImMessage): void => {
    const quote: string = formatImMessageDraft({
      appTitle: app.shortTitle || app.title,
      chatTitle: activeMetaRef.current.activeChatTitle,
      senderName: msg.sender.name,
      text: msg.text || msg.card?.header?.title || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
      openUrl: msg.openUrl || activeMetaRef.current.activeOpenUrl,
    });
    setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
    const splitOpened = openSplitTargetOrNav({ kind: 'new' });
    toast.success(splitOpened ? '已在右侧分屏预填至新话题草稿，补充后即可开始任务' : '已预填至新话题草稿，补充后即可开始任务');
  }, [app.shortTitle, app.title, openSplitTargetOrNav]);

  const handleToggleActs = useCallback((msgId: string): void => {
    setActsMsgId((cur: string) => (cur === msgId ? '' : msgId));
  }, []);

  const handleReplyMessage = useCallback((m: ImMessage): void => {
    imStateRef.current.setReplyTo({
      msgId: m.msgId,
      senderName: m.sender.name,
      snippet: (m.text || m.card?.header?.title || m.attachments[0]?.summary || '').slice(0, 60),
    });
    composerHandleRef.current?.focus();
  }, []);

  const handleOpenMessageThread = useCallback((m: ImMessage): void => {
    const chatId = imStateRef.current.selectedChatId;
    if (!chatId) return;
    openDrawerFor(
      {
        chatId,
        threadId: m.threadId || m.msgId,
        rootMsgId: m.msgId,
        topicTitle: '',
        rootMessage: m,
        replyCount: m.replyCount ?? 0,
        isNormalGroupThread: true,
      },
      [],
      false,
    );
  }, [openDrawerFor]);

  const handleRetryLocal = useCallback((msgId: string): void => {
    void imStateRef.current.retryFailedMessage(msgId);
  }, []);

  const handleDismissLocal = useCallback((msgId: string): void => {
    imStateRef.current.dismissLocalMessage(msgId);
  }, []);

  const handleRefreshActive = useCallback((): void => {
    void imStateRef.current.refreshActiveChat();
  }, []);

  const handleOpenForwardDetail = useCallback((m: ImMessage): void => {
    const chatId = imStateRef.current.selectedChatId;
    if (!chatId || !m.msgId) return;
    setMergeForwardFrame({
      chatId,
      msgId: m.msgId,
      title: m.summaryCard?.title || '聊天记录',
    });
  }, []);

  const handleOpenReadDetail = useCallback((m: ImMessage): void => {
    if (!m.sender.isSelf || m.deleted) return;
    setReadDetailMsg(m);
  }, []);

  const handleForwardSingle = useCallback((m: ImMessage): void => {
    if (!imStateRef.current.selectedChatId || m.deleted || !isConfirmedImMessage(m)) return;
    setActsMsgId('');
    setForwardModal({ messages: [m], initialMode: 'single' });
  }, []);

  const handleEnterSelectMode = useCallback((m: ImMessage): void => {
    if (m.deleted || !isConfirmedImMessage(m)) return;
    setActsMsgId('');
    setEditingMsgId('');
    setProjectPickerOpen(false);
    setSelectMode(true);
    setSelectedMsgIds([m.msgId]);
    lastSelectAnchorRef.current = m.msgId;
  }, []);

  const handleToggleSelectMsg = useCallback((msgId: string, shiftKey?: boolean): void => {
    setSelectedMsgIds((prev) => {
      if (shiftKey && lastSelectAnchorRef.current && lastSelectAnchorRef.current !== msgId) {
        const list = imStateRef.current.messages.filter((m) => !m.deleted && isConfirmedImMessage(m));
        const a = list.findIndex((m) => m.msgId === lastSelectAnchorRef.current);
        const b = list.findIndex((m) => m.msgId === msgId);
        if (a >= 0 && b >= 0) {
          const [lo, hi] = a < b ? [a, b] : [b, a];
          const next = new Set(prev);
          let capped = false;
          for (let i = lo; i <= hi; i += 1) {
            const id = list[i].msgId;
            if (!next.has(id)) {
              if (next.size >= IM_FORWARD_MSGS_MAX) {
                capped = true;
                break;
              }
              next.add(id);
            }
          }
          if (capped) toast(`单次最多选择 ${IM_FORWARD_MSGS_MAX} 条消息`);
          lastSelectAnchorRef.current = msgId;
          return Array.from(next);
        }
      }
      lastSelectAnchorRef.current = msgId;
      if (prev.includes(msgId)) return prev.filter((id) => id !== msgId);
      if (prev.length >= IM_FORWARD_MSGS_MAX) {
        toast(`单次最多选择 ${IM_FORWARD_MSGS_MAX} 条消息`);
        return prev;
      }
      return [...prev, msgId];
    });
  }, []);

  const handleStartEdit = useCallback((m: ImMessage): void => {
    if (!m.sender.isSelf || m.deleted || m.canEdit === false) return;
    setActsMsgId('');
    setEditingMsgId(m.msgId);
    setEditDraft(extractEditableMessageText(m));
    setEditMarkdown(false);
    setEditFeedback(null);
  }, []);

  const handleCancelEdit = useCallback((): void => {
    setEditingMsgId('');
    setEditDraft('');
    setEditMarkdown(false);
    setEditSaving(false);
    setEditFeedback(null);
  }, []);

  const handleSaveEdit = useCallback(async (m: ImMessage): Promise<void> => {
    const chatId = imStateRef.current.selectedChatId;
    if (!chatId || !m.sender.isSelf || m.deleted) return;
    setEditSaving(true);
    setEditFeedback(null);
    const res = await imStateRef.current.editMessage(
      chatId,
      m,
      editDraft,
      m.mentions,
      resolveImSendFormat(canSendMarkdown, editMarkdown),
    );
    setEditSaving(false);
    if (res.ok) {
      setEditingMsgId('');
      setEditDraft('');
      setEditMarkdown(false);
      setEditFeedback(null);
      toast.success('消息已编辑');
      return;
    }
    if (res.uncertain) {
      setEditFeedback({
        kind: 'uncertain',
        text: res.errorText || '编辑结果不确定，请去原会话核对后再操作',
      });
      return;
    }
    setEditFeedback({
      kind: 'error',
      text: res.errorText || '消息未能编辑',
    });
  }, [canSendMarkdown, editDraft, editMarkdown]);

  const handleStartRecall = useCallback((m: ImMessage): void => {
    if (!m.sender.isSelf || m.deleted || m.canRecall === false) return;
    setActsMsgId('');
    setRecallTarget(m);
  }, []);

  const hasExplicitEditFlags: boolean = useMemo(
    () => im.messages.some((m) => m.sender.isSelf && m.canEdit === true),
    [im.messages],
  );
  const hasExplicitRecallFlags: boolean = useMemo(
    () => im.messages.some((m) => m.sender.isSelf && m.canRecall === true),
    [im.messages],
  );
  const selectedMsgIdSet: ReadonlySet<string> = useMemo(() => new Set<string>(selectedMsgIds), [selectedMsgIds]);
  const selectedForwardMessages: ImMessage[] = useMemo(() => {
    if (!selectedMsgIds.length) return [];
    const byId = new Map<string, ImMessage>(im.messages.map((m) => [m.msgId, m]));
    return im.messages.filter((m) => selectedMsgIdSet.has(m.msgId) && byId.has(m.msgId) && !m.deleted);
  }, [im.messages, selectedMsgIdSet, selectedMsgIds.length]);

  const handleSelectChatRow = useCallback((c: ImChatSummary, fromSearch: boolean): void => {
    imStateRef.current.selectChat(c.chatId, c);
    if (fromSearch) imStateRef.current.clearSearch();
  }, []);

  const handleSelectPin = useCallback((c: ImChatSummary): void => {
    imStateRef.current.selectChat(c.chatId, c);
  }, []);

  const handleEnterFolder = useCallback((f: ImFolder): void => {
    imStateRef.current.enterFolder(f);
  }, []);

  const handleHoverSearchNav = useCallback((idx: number): void => {
    setSearchActiveIdx(idx);
  }, []);

  const isSearching: boolean = im.searchQuery.trim().length > 0;
  const mergedSearchChats: ImChatSummary[] = useMemo(() => {
    if (!isSearching) return [];
    const seen = new Set<string>(im.localSearchChats.map((c: ImChatSummary) => c.chatId));
    const extra = im.searchChats.filter((c: ImChatSummary) => !seen.has(c.chatId));
    return [...im.localSearchChats, ...extra];
  }, [im.localSearchChats, im.searchChats, isSearching]);

  const searchContactSlice = useMemo(
    () => sliceSearchSection(im.searchContacts, searchContactsExpanded, IM_SEARCH_CHAT_PREVIEW_LIMIT),
    [im.searchContacts, searchContactsExpanded],
  );
  const searchChatSlice = useMemo(
    () => sliceSearchSection(mergedSearchChats, searchChatsExpanded, IM_SEARCH_CHAT_PREVIEW_LIMIT),
    [mergedSearchChats, searchChatsExpanded],
  );

  const searchNavItems: SearchNavItem[] = useMemo(() => {
    if (!isSearching) return [];
    const items: SearchNavItem[] = [];
    for (const ct of searchContactSlice.visible) items.push({ kind: 'contact', key: `contact:${ct.contactId}`, contact: ct });
    for (const c of searchChatSlice.visible) items.push({ kind: 'chat', key: `chat:${c.chatId}`, chat: c });
    for (const hit of im.searchMessages) items.push({ kind: 'message', key: `msg:${hit.chatId}:${hit.msgId}`, hit });
    return items;
  }, [im.searchMessages, isSearching, searchChatSlice.visible, searchContactSlice.visible]);

  // 每次关键词变化重置选中行与分组折叠态，确保回车不会误开旧条目且首屏直接露出远端消息命中
  useEffect(() => {
    setSearchActiveIdx(0);
    setSearchContactsExpanded(false);
    setSearchChatsExpanded(false);
  }, [im.searchQuery]);

  const openSearchNavItem = useCallback(
    (item: SearchNavItem): void => {
      if (item.kind === 'chat') {
        im.selectChat(item.chat.chatId, item.chat);
      } else if (item.kind === 'message') {
        const hit = item.hit;
        const existing =
          im.chats.find((c: ImChatSummary) => c.chatId === hit.chatId)
          || im.pinned.find((c: ImChatSummary) => c.chatId === hit.chatId);
        const hint: ImChatSummary = existing ?? {
          chatId: hit.chatId,
          chatType: hit.chatType,
          title: hit.chatTitle,
          subtitle: '',
          avatarFallback: hit.chatAvatarFallback,
          avatarKey: hit.chatAvatarKey,
          mention: 'none',
          lastSenderName: hit.senderName,
          peerId: '',
          peerKind: '',
          muted: false,
          external: false,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: hit.snippet,
          lastTs: hit.createdAt,
          dirty: false,
          openUrl: hit.openUrl,
        };
        void im.openMessageContext(hit.chatId, {
          pos: hit.pos,
          msgId: hit.msgId,
          ...(hit.threadId ? { threadId: hit.threadId } : {}),
          chatHint: hint,
        });
      } else {
        void im.openContactDm(item.contact);
      }
      im.clearSearch();
    },
    [im],
  );

  const jumpToTopTarget = useCallback(
    (kind: 'at_me' | 'unread'): void => {
      const feed = feedRef.current;
      const targetMsgId = kind === 'at_me' ? unreadMarkers.atMeMsgId : unreadMarkers.firstUnreadMsgId;
      const targetPos = kind === 'at_me' ? unreadMarkers.atMePos : unreadMarkers.firstUnreadPos;
      if (feed && targetMsgId) {
        const node = feed.querySelector<HTMLElement>(`[data-msg-id="${CSS.escape(targetMsgId)}"]`);
        if (node) {
          node.scrollIntoView({ behavior: 'smooth', block: kind === 'at_me' ? 'center' : 'start' });
          setFlashMsgId(targetMsgId);
          if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
          flashTimerRef.current = window.setTimeout(() => {
            flashTimerRef.current = null;
            setFlashMsgId((cur) => (cur === targetMsgId ? '' : cur));
          }, 2000);
          setTopJumpDismissed(true);
          return;
        }
        const idx = rowIndexByMsgIdRef.current.get(targetMsgId);
        if (idx !== undefined) {
          const approxTop = Math.max(0, renderWinRef.current.offsetOf(idx) - (kind === 'at_me' ? Math.floor((feed.clientHeight || 600) * 0.4) : 24));
          feed.scrollTop = approxTop;
          setFeedScrollWin({ top: approxTop, height: feed.clientHeight || 720 });
          setPinnedJumpIdx(idx);
          pendingJumpMsgIdRef.current = { msgId: targetMsgId, block: kind === 'at_me' ? 'center' : 'start' };
          setTopJumpDismissed(true);
          return;
        }
      }
      if (targetPos > 0 && im.selectedChatId) {
        setTopJumpDismissed(true);
        void im.openMessageContext(im.selectedChatId, {
          pos: targetPos,
          msgId: targetMsgId,
          chatHint: im.selectedChat ?? undefined,
        });
      }
    },
    [im, unreadMarkers],
  );

  const showTopicDrawer: boolean = Boolean(im.drawerThread && hasActivePane);
  const showSearchDrawer: boolean = Boolean(chatSearchOpen && im.selectedChatId && !showTopicDrawer);
  const showMembersDrawer: boolean = Boolean(membersDrawerOpen && im.selectedChatId && isGroupChat && canGroupMembers && !showTopicDrawer && !showSearchDrawer);
  const showDrawer: boolean = showTopicDrawer || showSearchDrawer || showMembersDrawer;
  const showListPane: boolean = !singlePane || !hasActivePane;
  const showMainWrap: boolean = !singlePane || hasActivePane;
  const showChatPane: boolean = !singlePane || (hasActivePane && !showDrawer);
  const inlineOfflineTarget: 'none' | 'chat' | 'drawer' =
    !desktop && paneActive && hasActivePane
      ? showTopicDrawer && singlePane
        ? 'drawer'
        : showChatPane
          ? 'chat'
          : 'none'
      : 'none';

  useLayoutEffect(() => {
    const el: HTMLElement | null =
      inlineOfflineTarget === 'drawer'
        ? drawerOfflineSlotRef.current
        : inlineOfflineTarget === 'chat'
          ? chatOfflineSlotRef.current
          : null;
    if (el) registerInlineOfflineHost(el);
    return () => {
      if (el) unregisterInlineOfflineHost(el);
    };
  }, [inlineOfflineTarget, im.drawerThread?.threadId, im.selectedChatId]);

  const displayRows: ImDisplayRow[] = useMemo(() => groupDisplayMessages(im.messages), [im.messages]);
  const displayGroupFlags = useMemo(() => computeMessageGroupFlags(displayRows), [displayRows]);
  const displayRowsLenRef = useRef<number>(displayRows.length);
  displayRowsLenRef.current = displayRows.length;

  const rowKeyAt = (row: ImDisplayRow): string => (row.kind === 'system' ? `sys:${row.msgId}` : row.message.msgId);

  const rowIndexByMsgId = useMemo(() => {
    const map = new Map<string, number>();
    for (let i = 0; i < displayRows.length; i += 1) {
      const r = displayRows[i];
      map.set(r.kind === 'system' ? r.msgId : r.message.msgId, i);
    }
    return map;
  }, [displayRows]);
  const rowIndexByMsgIdRef = useRef<Map<string, number>>(rowIndexByMsgId);
  rowIndexByMsgIdRef.current = rowIndexByMsgId;

  const editingRowIdx: number = editingMsgId ? (rowIndexByMsgId.get(editingMsgId) ?? -1) : -1;
  const pinnedWindowIndices = useMemo<number[]>(() => {
    const out: number[] = [];
    if (pinnedJumpIdx >= 0) out.push(pinnedJumpIdx);
    if (editingRowIdx >= 0) out.push(editingRowIdx);
    return out;
  }, [editingRowIdx, pinnedJumpIdx]);

  const renderWin = useMemo(
    () =>
      computeMessageRenderWindow({
        total: displayRows.length,
        rowHeightAt: (i: number) => rowHeightsRef.current.get(rowKeyAt(displayRows[i])) ?? IM_RENDER_WINDOW_DEFAULT_HEIGHT,
        scrollTop: feedScrollWin.top,
        viewportHeight: feedScrollWin.height,
        pinnedIndices: pinnedWindowIndices,
      }),
    [displayRows, feedScrollWin.height, feedScrollWin.top, pinnedWindowIndices],
  );
  const renderWinRef = useRef(renderWin);
  renderWinRef.current = renderWin;

  // 窗口化跨屏跳转落位：目标行挂载入 DOM 后立刻精确定位并闪动高亮
  useLayoutEffect(() => {
    const pending = pendingJumpMsgIdRef.current;
    const feed = feedRef.current;
    if (!pending || !feed) return;
    const node = feed.querySelector<HTMLElement>(`[data-msg-id="${CSS.escape(pending.msgId)}"]`);
    if (!node) return;
    pendingJumpMsgIdRef.current = null;
    setPinnedJumpIdx(null);
    node.scrollIntoView({ behavior: 'auto', block: pending.block });
    setFlashMsgId(pending.msgId);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => {
      flashTimerRef.current = null;
      setFlashMsgId((cur) => (cur === pending.msgId ? '' : cur));
    }, 1800);
  }, [renderWin.start, renderWin.end]);

  // 当前会话匹配的待确认代发草稿与代答联系人（含拦下建议，严格按 open_chat_id / peer_open_id 精确对应）
  const proxyPage: SettingsProxyPage | null = useMemo(() => {
    const raw = settingsRes?.data?.proxy;
    if (!raw || typeof raw !== 'object' || !('contacts' in raw) || !Array.isArray(raw.contacts)) return null;
    return raw;
  }, [settingsRes?.data?.proxy]);

  const matchedOwnerDrafts = useMemo(
    () => matchChatOwnerSendDrafts(im.selectedChat, snap?.topics),
    [im.selectedChat, snap?.topics],
  );
  const matchedProxy = useMemo(
    () => matchChatProxyContact(im.selectedChat, proxyPage),
    [im.selectedChat, proxyPage],
  );

  // 汇总当前登录者身份，供 @我 蓝底白字胶囊与 @他人 纯蓝字区分
  const selfCtx: ImSelfContext = useMemo(() => {
    const ids = new Set<string>();
    const names = new Set<string>(['我']);
    for (const m of im.messages) {
      if (m.sender.isSelf) {
        if (m.sender.id) ids.add(m.sender.id);
        if (m.sender.name) names.add(m.sender.name);
      }
    }
    for (const m of im.drawerMessages) {
      if (m.sender.isSelf) {
        if (m.sender.id) ids.add(m.sender.id);
        if (m.sender.name) names.add(m.sender.name);
      }
    }
    return { ids, names };
  }, [im.drawerMessages, im.messages]);

  // 统计当前消息流内普通引用回复与话题根内联预览，既不吞主流回复又补齐根消息内联预览
  const { plainReplyMap, threadInlineMap } = useMemo(() => {
    const plain = new Map<string, { count: number; firstMsgId: string }>();
    const threadInline = new Map<string, ImThreadPreviewReply[]>();
    const byId = new Map<string, ImMessage>();
    for (const m of im.messages) byId.set(m.msgId, m);
    for (const m of im.messages) {
      if (m.deleted) continue;
      if (m.replyTo?.msgId) {
        const target = byId.get(m.replyTo.msgId);
        if (!target || !isTopicRootMessage(target)) {
          const cur = plain.get(m.replyTo.msgId);
          if (cur) cur.count += 1;
          else plain.set(m.replyTo.msgId, { count: 1, firstMsgId: m.msgId });
        } else {
          const list = threadInline.get(target.msgId) ?? [];
          list.push({
            msgId: m.msgId,
            threadPos: m.threadPos ?? list.length + 1,
            sender: m.sender,
            text: m.text || m.card?.header?.title || m.summaryCard?.title || m.attachments[0]?.summary || '',
            msgType: m.msgType,
            hasImage: m.attachments.some(isImageKind),
            createdAt: m.createdAt,
          });
          threadInline.set(target.msgId, list);
        }
      }
    }
    for (const m of im.messages) {
      if (m.deleted || isTopicRootMessage(m)) continue;
      const serverCnt = m.replyCount ?? 0;
      if (serverCnt > 0) {
        const cur = plain.get(m.msgId);
        if (cur) cur.count = Math.max(cur.count, serverCnt);
        else plain.set(m.msgId, { count: serverCnt, firstMsgId: '' });
      }
    }
    return { plainReplyMap: plain, threadInlineMap: threadInline };
  }, [im.messages]);

  const renderMessageRichBody = (
    m: ImMessage,
    opts: {
      clampLong?: boolean;
      expanded?: boolean;
      onToggleExpand?: () => void;
      omitTitle?: string;
      inDrawer?: boolean;
      onOpenForward?: () => void;
    } = {},
  ): React.ReactNode => {
    const hasRichCard: boolean = Boolean(!m.deleted && m.card);
    const hasSummaryCard: boolean = Boolean(!m.deleted && !m.card && m.summaryCard);
    const hasRichBlocks: boolean = Boolean(!m.deleted && !hasRichCard && !hasSummaryCard && m.richBlocks && m.richBlocks.length > 0);
    const inlineImgKeys = new Set<string>();
    if (hasRichBlocks && m.richBlocks) {
      for (const rb of m.richBlocks) {
        if (rb.type === 'image' && rb.resourceKey) inlineImgKeys.add(rb.resourceKey);
      }
    }
    const extraLinkCards: ImSummaryCard[] = m.deleted ? [] : dedupeLinkCards(m.linkCards, m.summaryCard);
    const remainingAtts: ImAttachment[] = filterRedundantAttachments(
      m.attachments,
      hasSummaryCard ? m.summaryCard : undefined,
      inlineImgKeys,
    );
    const rawText: string =
      opts.omitTitle && m.text.trim() === opts.omitTitle.trim() ? '' : m.text;
    const hideText: boolean = !rawText || isAttachmentPlaceholder(rawText, m.attachments);
    const localImgFiles: SayFile[] = (m.localFiles ?? []).filter((f: SayFile) => f.mime.startsWith('image/'));
    const isLong: boolean = Boolean(
      opts.clampLong && (!hideText || hasRichBlocks) && (rawText.length > 420 || rawText.split('\n').length > 10),
    );
    const lbOpen = opts.inDrawer ? openDrawerLightbox : openLightbox;
    return (
      <>
        {hasRichCard && m.card ? (
          <ImCardView
            card={m.card}
            openUrl={m.openUrl || activeOpenUrl}
            openExternalLabel={app.openExternalLabel}
            renderImage={
              canSeeImages && im.selectedChatId
                ? (blk: Extract<ImCardBlock, { type: 'image' }>) =>
                    blk.resourceKey || blk.knownImageId ? (
                      <ChatImage
                        cacheScope={im.cacheScope}
                        att={{
                          kind: 'image',
                          name: blk.alt || '图片',
                          summary: blk.alt || '[图片]',
                          ...(blk.resourceKey ? { resourceKey: blk.resourceKey } : {}),
                          ...(blk.knownImageId ? { knownImageId: blk.knownImageId } : {}),
                        }}
                        chatId={im.selectedChatId}
                        msgId={m.msgId}
                        aspectRatio={blk.aspectRatio}
                        cardImage={{
                          ...(blk.width !== undefined ? { width: blk.width } : {}),
                          ...(blk.height !== undefined ? { height: blk.height } : {}),
                          ...(blk.fit ? { fit: blk.fit } : {}),
                          ...(blk.radius !== undefined ? { radius: blk.radius } : {}),
                          ...(blk.compact ? { compact: true } : {}),
                          ...(blk.preview !== undefined ? { preview: blk.preview } : {}),
                          ...(blk.naturalWidth !== undefined ? { naturalWidth: blk.naturalWidth } : {}),
                          ...(blk.naturalHeight !== undefined ? { naturalHeight: blk.naturalHeight } : {}),
                        }}
                        fetchMedia={im.fetchMedia}
                        bumpMediaPriority={im.bumpMediaPriority}
                        recoverExpiredMedia={im.recoverExpiredMedia}
                        onOpenLightbox={blk.preview === false ? undefined : lbOpen}
                      />
                    ) : null
                : undefined
            }
            renderRich={(richBlocks) => (
              <ImRichBlocksView
                cacheScope={im.cacheScope}
                blocks={richBlocks}
                chatId={im.selectedChatId}
                msgId={m.msgId}
                canSeeImages={canSeeImages}
                canEmojiAssets={canEmojiAssets}
                selfCtx={selfCtx}
                linkPreviews={im.linkPreviews}
                fetchMedia={im.fetchMedia}
                bumpMediaPriority={im.bumpMediaPriority}
                recoverExpiredMedia={im.recoverExpiredMedia}
                onOpenLightbox={lbOpen}
              />
            )}
            renderFile={(blk: Extract<ImCardBlock, { type: 'file' }>) => {
              const dlKey = `${m.msgId}:${blk.resourceKey ?? blk.name}`;
              return (
                <AttachmentCard
                  att={{
                    kind: 'file',
                    name: blk.name,
                    summary: blk.summary || blk.name,
                    sizeBytes: blk.sizeBytes,
                    resourceKey: blk.resourceKey,
                  }}
                  canDownload={Boolean(canDownloadFiles && blk.resourceKey && im.selectedChatId)}
                  downloading={downloadingKey === dlKey}
                  onDownload={() => {
                    if (im.selectedChatId && blk.resourceKey) {
                      void triggerFileDownload(im.selectedChatId, m.msgId, blk);
                    }
                  }}
                />
              );
            }}
          />
        ) : null}

        {hasSummaryCard && m.summaryCard ? (
          <ImSummaryCardView
            card={m.summaryCard}
            onOpenForward={
              opts.onOpenForward
              ?? (canMergeForwardDetail && im.selectedChatId && m.summaryCard.variant === 'forward'
                ? () => handleOpenForwardDetail(m)
                : undefined)
            }
          />
        ) : null}

        {m.deleted ? (
          <p className="im-msg-text">（该消息已撤回或删除）</p>
        ) : hasRichBlocks && m.richBlocks ? (
          <>
            <ImRichBlocksView
              cacheScope={im.cacheScope}
              blocks={m.richBlocks}
              chatId={im.selectedChatId}
              msgId={m.msgId}
              canSeeImages={canSeeImages}
              canEmojiAssets={canEmojiAssets}
              selfCtx={selfCtx}
              linkPreviews={im.linkPreviews}
              fetchMedia={im.fetchMedia}
              bumpMediaPriority={im.bumpMediaPriority}
              recoverExpiredMedia={im.recoverExpiredMedia}
              onOpenLightbox={lbOpen}
              clamped={isLong && !opts.expanded}
              isEdited={Boolean(m.isEdited)}
            />
            {isLong && opts.onToggleExpand ? (
              <button
                type="button"
                className="im-topic-expand"
                onClick={(e) => {
                  e.stopPropagation();
                  opts.onToggleExpand?.();
                }}
              >
                {opts.expanded ? '收起' : '展开全文'}
              </button>
            ) : null}
          </>
        ) : !hasRichCard && !hasSummaryCard && !hideText ? (
          <>
            <ImPlainMessageBody
              text={rawText}
              mentions={m.mentions}
              selfCtx={selfCtx}
              linkPreviews={im.linkPreviews}
              isEdited={Boolean(m.isEdited)}
              clamped={isLong && !opts.expanded}
            />
            {isLong && opts.onToggleExpand ? (
              <button
                type="button"
                className="im-topic-expand"
                onClick={(e) => {
                  e.stopPropagation();
                  opts.onToggleExpand?.();
                }}
              >
                {opts.expanded ? '收起' : '展开全文'}
              </button>
            ) : null}
          </>
        ) : m.isEdited ? (
          <span className="im-edited-note is-block short" data-testid="im-edited-note">(已编辑)</span>
        ) : null}

        {m.localStatus && localImgFiles.length > 0 ? (
          <div className="im-att-list">
            <div className="im-local-imgs">
              {localImgFiles.map((f: SayFile) => {
                const loc = localImage(f.id);
                return loc ? (
                  <img key={f.id} src={loc.src} alt={f.name} className="im-local-img" />
                ) : (
                  <AttachmentCard
                    key={f.id}
                    att={{ kind: 'image', name: f.name, sizeBytes: f.size, summary: f.name }}
                  />
                );
              })}
            </div>
          </div>
        ) : null}

        {remainingAtts.length > 0 && !(m.localStatus && localImgFiles.length === m.attachments.length) ? (
          <div className="im-att-list">
            {remainingAtts.map((att: ImAttachment, aIdx: number) => {
              if (m.localStatus && att.kind === 'image' && localImgFiles.length > 0) return null;
              if (canSeeImages && (att.resourceKey || att.knownImageId) && isImageKind(att) && im.selectedChatId) {
                return (
                  <ChatImage
                    key={`${att.resourceKey || att.knownImageId}-${aIdx}`}
                    cacheScope={im.cacheScope}
                    att={att}
                    chatId={im.selectedChatId}
                    msgId={m.msgId}
                    fetchMedia={im.fetchMedia}
                    bumpMediaPriority={im.bumpMediaPriority}
                    recoverExpiredMedia={im.recoverExpiredMedia}
                    onOpenLightbox={lbOpen}
                  />
                );
              }
              if (att.kind === 'audio' && im.selectedChatId) {
                return (
                  <ImAudioBubble
                    key={`aud:${att.resourceKey ?? aIdx}`}
                    att={att}
                    chatId={im.selectedChatId}
                    msgId={m.msgId}
                    canPlay={canDownloadFiles}
                    resolvePlayable={im.resolvePlayableMedia}
                  />
                );
              }
              if ((att.kind === 'media' || att.kind === 'video') && im.selectedChatId) {
                return (
                  <ImVideoBubble
                    key={`vid:${att.resourceKey ?? aIdx}`}
                    att={att}
                    chatId={im.selectedChatId}
                    msgId={m.msgId}
                    canSeeImages={canSeeImages}
                    canDownloadFiles={canDownloadFiles}
                    fetchCoverImage={im.fetchVideoCover}
                    resolvePlayable={im.resolvePlayableMedia}
                    onDownloadFile={
                      canDownloadFiles && att.resourceKey
                        ? () => void triggerFileDownload(im.selectedChatId, m.msgId, att)
                        : undefined
                    }
                  />
                );
              }
              const dlKey = `${m.msgId}:${att.resourceKey ?? att.name}`;
              const downloadable: boolean = Boolean(
                canDownloadFiles && att.kind === 'file' && att.resourceKey && im.selectedChatId,
              );
              return (
                <AttachmentCard
                  key={aIdx}
                  att={att}
                  canDownload={downloadable}
                  downloading={downloadingKey === dlKey}
                  onDownload={
                    downloadable
                      ? () => void triggerFileDownload(im.selectedChatId, m.msgId, att)
                      : undefined
                  }
                />
              );
            })}
          </div>
        ) : null}

        {extraLinkCards.length > 0 ? (
          <div className="im-link-cards" data-testid="im-link-cards">
            {extraLinkCards.map((lc: ImSummaryCard, idx: number) => (
              <ImSummaryCardView key={lc.url || `${lc.title}-${idx}`} card={lc} />
            ))}
          </div>
        ) : null}

        {!m.deleted && m.reactions && m.reactions.length > 0 ? (
          <ImReactionsBar reactions={m.reactions} cacheScope={im.cacheScope} canEmojiAssets={canEmojiAssets} />
        ) : null}
      </>
    );
  };

  const pinnedIdSet: ReadonlySet<string> = useMemo(
    () => new Set<string>(im.pinned.map((c: ImChatSummary) => c.chatId)),
    [im.pinned],
  );

  const handleOpenRowContextMenu = useCallback(
    (c: ImChatSummary, e: React.MouseEvent<HTMLButtonElement>): void => {
      if (!canChatContextMenu) return;
      setChatCtxMenu({
        chat: c,
        isPinned: pinnedIdSet.has(c.chatId),
        x: e.clientX,
        y: e.clientY,
      });
    },
    [canChatContextMenu, pinnedIdSet],
  );

  const handleOpenPinContextMenu = useCallback(
    (c: ImChatSummary, e: React.MouseEvent<HTMLButtonElement>): void => {
      if (!canChatContextMenu) return;
      setChatCtxMenu({
        chat: c,
        isPinned: true,
        x: e.clientX,
        y: e.clientY,
      });
    },
    [canChatContextMenu],
  );

  const renderChatRow = (
    c: ImChatSummary,
    opts: { highlight?: string; activeNav?: boolean; navIdx?: number; fromSearch?: boolean } = {},
  ): React.ReactNode => (
    <ImChatRow
      key={opts.fromSearch ? `s:${c.chatId}` : c.chatId}
      chat={c}
      isSelected={!im.draftDm && im.selectedChatId === c.chatId}
      isContextTarget={chatCtxMenu?.chat.chatId === c.chatId}
      activeNav={opts.activeNav}
      navIdx={opts.navIdx}
      highlight={opts.highlight}
      fromSearch={opts.fromSearch}
      draftPreview={draftPreviews.get(c.chatId)}
      cacheScope={im.cacheScope}
      canLocalMarkRead={canLocalMarkRead}
      onSelect={handleSelectChatRow}
      onHoverNav={opts.navIdx !== undefined ? handleHoverSearchNav : undefined}
      onPrefetch={desktop && !opts.fromSearch ? handlePrefetchChat : undefined}
      onOpenContextMenu={!opts.fromSearch && canChatContextMenu ? handleOpenRowContextMenu : undefined}
    />
  );

  const renderFolderRow = (f: ImFolder): React.ReactNode => (
    <ImFolderRow key={`folder:${f.folderId}`} folder={f} cacheScope={im.cacheScope} onEnter={handleEnterFolder} />
  );

  const showFolders: boolean = !im.openFolder && im.filter === 'all';
  const foldersAt: Map<string, ImFolder[]> = useMemo(() => {
    const at = new Map<string, ImFolder[]>();
    for (const f of im.folders) at.set(f.afterChatId, [...(at.get(f.afterChatId) ?? []), f]);
    return at;
  }, [im.folders]);
  const showPinned: boolean = !im.openFolder && im.filter === 'all' && im.pinned.length > 0;
  const filterTabs = FILTER_TABS.filter((tb) => !tb.cap || app.capabilities[tb.cap]);

  const contactNavBase = 0;
  const searchChatNavBase: number = contactNavBase + searchContactSlice.visible.length;
  const messageNavBase: number = searchChatNavBase + searchChatSlice.visible.length;

  // 计算实际生效的左栏与并排抽屉宽度：始终给中间消息流保留至少 320px 阅读空间
  const minChatPaneW = 320;
  const maxAvailListW: number =
    !singlePane && shellWidth > 0
      ? Math.max(IM_LIST_WIDTH_MIN, Math.min(IM_LIST_WIDTH_MAX, shellWidth - minChatPaneW))
      : IM_LIST_WIDTH_MAX;
  const effListW: number = clampImPaneWidth(listWidth, IM_LIST_WIDTH_MIN, maxAvailListW);
  const maxAvailDrawerW: number =
    !singlePane && !drawerOverlay && shellWidth > 0
      ? Math.max(IM_DRAWER_WIDTH_MIN, Math.min(IM_DRAWER_WIDTH_MAX, shellWidth - effListW - minChatPaneW))
      : IM_DRAWER_WIDTH_MAX;
  const effDrawerW: number = clampImPaneWidth(drawerWidth, IM_DRAWER_WIDTH_MIN, maxAvailDrawerW);
  const shellStyle: React.CSSProperties = !singlePane
    ? ({
        '--im-list-w': `${effListW}px`,
        '--im-drawer-w': `${effDrawerW}px`,
      } as React.CSSProperties)
    : {};

  const drawerImageAtts: Attachment[] = useMemo(
    () => drawerAtts.items.filter((a: Attachment) => a.image && a.thumb),
    [drawerAtts.items],
  );

  const buildBatchSelectedDraft = (): string =>
    formatImBatchDraft({
      appTitle: app.shortTitle || app.title,
      chatTitle: activeChatTitle,
      messages: selectedForwardMessages,
      openUrl: activeOpenUrl,
    });

  const clearSelectModeState = (): void => {
    setSelectMode(false);
    setSelectedMsgIds([]);
    setProjectPickerOpen(false);
    lastSelectAnchorRef.current = '';
  };

  return (
    <div
      ref={shellRef}
      style={shellStyle}
      className={`im-shell${hasActivePane ? ' has-chat' : ''}${narrowPane ? ' is-narrow' : ''}`}
      data-testid="im-chat-app"
      data-msg-align={msgAlign}
      data-plugin-id={app.pluginId}
      data-entry-id={app.entryId}
      data-im-resizing={resizingPane ? '1' : undefined}
    >
      {/* 左栏：会话列表与 0 ms 本地优先搜索 */}
      {showListPane ? (
        <section className="im-list-pane" aria-label="会话列表" data-testid="im-list-pane">
          <header className="im-list-top">
            <div className="im-app-head">
              {!desktop ? (
                <button
                  type="button"
                  className="im-m-ico"
                  aria-label="返回消息大厅"
                  data-testid="im-mobile-back-lobby"
                  onClick={() => void navigate('/lobby')}
                >
                  <ArrowLeft aria-hidden="true" />
                </button>
              ) : null}
              <div className="im-app-title-wrap">
                <h1 className="im-app-title">{app.title}</h1>
              </div>
              <button
                type="button"
                className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                aria-label="刷新会话列表"
                title="刷新会话列表"
                disabled={im.chatsLoading}
                onClick={() => void im.refreshChatList()}
              >
                <RefreshCw className={im.chatsLoading ? 'im-spin' : undefined} aria-hidden="true" />
              </button>
            </div>

            <div className="im-search-box">
              <Search className="im-search-ic" aria-hidden="true" />
              <input
                ref={listSearchInputRef}
                type="search"
                className="im-search-input"
                value={im.searchQuery}
                placeholder="搜索人、群或消息"
                aria-label="搜索人、群或消息"
                data-testid="im-search-input"
                onCompositionStart={() => { searchComposingRef.current = true; }}
                onCompositionEnd={() => { searchComposingRef.current = false; }}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => im.setSearchQuery(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.nativeEvent.isComposing || searchComposingRef.current || e.keyCode === 229) return;
                  if (e.key === 'ArrowDown' && searchNavItems.length > 0) {
                    e.preventDefault();
                    setSearchActiveIdx((i: number) => (i + 1) % searchNavItems.length);
                    return;
                  }
                  if (e.key === 'ArrowUp' && searchNavItems.length > 0) {
                    e.preventDefault();
                    setSearchActiveIdx((i: number) => (i - 1 + searchNavItems.length) % searchNavItems.length);
                    return;
                  }
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    const picked = searchNavItems[Math.min(searchActiveIdx, searchNavItems.length - 1)];
                    if (picked) openSearchNavItem(picked);
                    else im.triggerRemoteSearch();
                  } else if (e.key === 'Escape' && im.searchQuery) {
                    e.preventDefault();
                    im.clearSearch();
                  }
                }}
              />
              {im.searchQuery ? (
                <button
                  type="button"
                  className="im-search-clear"
                  aria-label="清空搜索"
                  onClick={im.clearSearch}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </div>

            {!isSearching && im.openFolder ? (
              <div className="im-folder-hd" data-testid="im-folder-hd">
                <button type="button" className="im-ico-btn" aria-label="回到会话列表" data-testid="im-folder-back" onClick={im.leaveFolder}>
                  <ArrowLeft aria-hidden="true" />
                </button>
                <span className="im-folder-title">{im.openFolder.title}</span>
              </div>
            ) : !isSearching ? (
              <div className="im-seg-tabs" role="tablist" aria-label="会话筛选" data-testid="im-filter-tabs" data-hscroll="1">
                {filterTabs.map((tb) => {
                  const on: boolean = im.filter === tb.key;
                  const tabCnt: number =
                    tb.key === 'unread' ? im.unreadChatsCount : tb.key === 'mention' ? im.mentionChatsCount : 0;
                  return (
                    <button
                      key={tb.key}
                      type="button"
                      role="tab"
                      aria-selected={on}
                      className={`im-seg-btn${on ? ' on' : ''}`}
                      data-testid={`im-filter-${tb.key}`}
                      title={
                        tb.key === 'unread'
                          ? '筛选未读会话（已选中时再点一次跳下一条未读，或按 Alt+U）'
                          : undefined
                      }
                      onClick={() => {
                        if (tb.key === 'unread' && on) {
                          jumpNextUnreadChat();
                          return;
                        }
                        im.setFilter(tb.key);
                      }}
                    >
                      <span>{tb.label}</span>
                      {tabCnt > 0 ? (
                        <span
                          className="im-seg-num short"
                          title={tb.key === 'unread' ? '有未读消息的会话数（外侧红点为非静音未读条数）' : undefined}
                        >
                          {tabCnt > 99 ? '99+' : tabCnt}
                        </span>
                      ) : null}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </header>

          {im.permError && singlePane ? (
            <div className="im-perm-banner" role="alert" data-testid="im-perm-banner">
              <div className="im-perm-body">
                <ShieldAlert aria-hidden="true" />
                <span>{im.permError.reauthHint || im.permError.errorText}</span>
              </div>
              <Link to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`} className="im-perm-btn">
                去插件设置
              </Link>
            </div>
          ) : null}

          <div ref={listScrollRef} className="im-list-scroll" data-testid="im-list-scroll">
            {isSearching ? (
              <>
                <div className="im-sec-label">
                  <span>联系人（发起私聊）</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : im.searchContacts.length}</span>
                </div>
                {im.searchContacts.length > 0 ? (
                  <>
                    {searchContactSlice.visible.map((ct: ImContact, idx: number) => {
                      const navIdx: number = contactNavBase + idx;
                      return (
                        <button
                          key={ct.contactId}
                          type="button"
                          className={`im-chat-row${searchActiveIdx === navIdx ? ' is-nav-active' : ''}`}
                          data-testid={`im-contact-row-${ct.contactId}`}
                          data-search-idx={navIdx}
                          onMouseEnter={() => setSearchActiveIdx(navIdx)}
                          onClick={() => {
                            void im.openContactDm(ct);
                            im.clearSearch();
                          }}
                        >
                          <ImAvatar scope={im.cacheScope} avatarKey={ct.avatarKey} fallback={ct.avatarFallback} tone={avatarToneIndex(ct.contactId)} />
                          <div className="im-chat-meta">
                            <div className="im-chat-top">
                              <span className="im-chat-name">
                                <HighlightText text={ct.name} query={im.searchQuery} />
                              </span>
                              <span className={`im-mini-tag short${ct.hasChatted ? '' : ' is-accent'}`}>
                                {ct.hasChatted ? '已聊过' : '发起私聊'}
                              </span>
                            </div>
                            <div className="im-chat-sub">
                              <span className="im-chat-snip">
                                <HighlightText
                                  text={ct.subtitle || (ct.kind === 'bot' ? '机器人 / 应用' : '联系人')}
                                  query={im.searchQuery}
                                />
                              </span>
                            </div>
                          </div>
                        </button>
                      );
                    })}
                    {im.searchContacts.length > IM_SEARCH_CHAT_PREVIEW_LIMIT ? (
                      <button
                        type="button"
                        className="im-search-more-btn"
                        data-testid="im-search-contacts-expand"
                        onClick={() => setSearchContactsExpanded((v: boolean) => !v)}
                      >
                        {searchContactsExpanded ? (
                          <>
                            <ChevronUp aria-hidden="true" />
                            <span>收起多余联系人</span>
                          </>
                        ) : (
                          <>
                            <ChevronDown aria-hidden="true" />
                            <span>展开其余 {searchContactSlice.hiddenCount} 位联系人</span>
                          </>
                        )}
                      </button>
                    ) : null}
                  </>
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading ? '正在检索联系人…' : '没找到这个人，换个关键词或按回车再搜一次'}
                  </p>
                )}

                <div className="im-sec-label">
                  <span>群聊与会话</span>
                  <span className="im-sec-cnt short">
                    {im.searchLoading && mergedSearchChats.length === 0 ? '搜索中…' : mergedSearchChats.length}
                  </span>
                </div>
                {mergedSearchChats.length > 0 ? (
                  <>
                    {searchChatSlice.visible.map((c: ImChatSummary, idx: number) =>
                      renderChatRow(c, {
                        highlight: im.searchQuery,
                        activeNav: searchActiveIdx === searchChatNavBase + idx,
                        navIdx: searchChatNavBase + idx,
                        fromSearch: true,
                      }),
                    )}
                    {mergedSearchChats.length > IM_SEARCH_CHAT_PREVIEW_LIMIT ? (
                      <button
                        type="button"
                        className="im-search-more-btn"
                        data-testid="im-search-chats-expand"
                        onClick={() => setSearchChatsExpanded((v: boolean) => !v)}
                      >
                        {searchChatsExpanded ? (
                          <>
                            <ChevronUp aria-hidden="true" />
                            <span>收起多余会话</span>
                          </>
                        ) : (
                          <>
                            <ChevronDown aria-hidden="true" />
                            <span>展开其余 {searchChatSlice.hiddenCount} 条会话</span>
                          </>
                        )}
                      </button>
                    ) : null}
                  </>
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading
                      ? '正在检索群聊与会话…'
                      : '没有找到匹配的群聊，换个关键词或按回车再试'}
                  </p>
                )}

                <div className="im-sec-label">
                  <span>聊天记录</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : im.searchMessages.length}</span>
                </div>
                {im.searchMessages.length > 0 ? (
                  im.searchMessages.map((hit: ImSearchMessageHit, idx: number) => {
                    const navIdx: number = messageNavBase + idx;
                    const timeText: string = listWhen(hit.createdAt);
                    const cleanedSnippet: string = cleanImPreviewText(hit.snippet);
                    const preview: string = hit.senderName ? `${hit.senderName}：${cleanedSnippet}` : cleanedSnippet;
                    const knownChat =
                      im.chats.find((c: ImChatSummary) => c.chatId === hit.chatId)
                      || im.pinned.find((c: ImChatSummary) => c.chatId === hit.chatId);
                    return (
                      <button
                        key={`msg:${hit.chatId}:${hit.msgId}`}
                        type="button"
                        className={`im-chat-row${searchActiveIdx === navIdx ? ' is-nav-active' : ''}`}
                        data-testid={`im-search-msg-row-${hit.msgId}`}
                        data-search-idx={navIdx}
                        onMouseEnter={() => setSearchActiveIdx(navIdx)}
                        onClick={() => openSearchNavItem({ kind: 'message', key: `msg:${hit.chatId}:${hit.msgId}`, hit })}
                      >
                        <ImAvatar
                          scope={im.cacheScope}
                          avatarKey={knownChat?.avatarKey || hit.chatAvatarKey}
                          fallback={knownChat?.avatarFallback || hit.chatAvatarFallback}
                          tone={avatarToneIndex(hit.chatId)}
                        />
                        <div className="im-chat-meta">
                          <div className="im-chat-top">
                            <span className="im-chat-name">
                              <HighlightText text={hit.chatTitle} query={im.searchQuery} />
                            </span>
                            <span className="im-hit-top-r">
                              {hit.matchSource ? (
                                <span
                                  className={`im-src-chip short${hit.matchSource === 'remote' ? ' is-remote' : ''}`}
                                  data-testid="im-search-hit-source"
                                >
                                  {hit.matchSource === 'remote' ? '远端' : '本地'}
                                </span>
                              ) : null}
                              {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
                            </span>
                          </div>
                          <div className="im-chat-sub">
                            <span className="im-chat-snip">
                              <HighlightText text={preview} query={im.searchQuery} />
                            </span>
                          </div>
                        </div>
                      </button>
                    );
                  })
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading ? '正在检索聊天记录…' : '没有匹配的消息正文'}
                  </p>
                )}

                {im.searchIndexNotice ? (
                  <p className="im-index-note" data-testid="im-search-delay-note">
                    {im.searchIndexNotice}
                  </p>
                ) : null}

                {desktop && searchNavItems.length > 0 ? (
                  <div className="im-search-foot" aria-hidden="true">
                    ↑↓ 选择 · ↵ 打开 · Esc 关闭
                  </div>
                ) : null}
              </>
            ) : im.chatsError && !im.chats.length ? (
              <div className="im-empty-box" role="alert">
                <p>{im.chatsError}</p>
                <button type="button" className="btn sm" onClick={() => void im.refreshChatList()}>
                  重试加载
                </button>
              </div>
            ) : im.chatsLoading && !im.chats.length ? (
              <ImListSkeleton />
            ) : im.visibleChats.length === 0 && !(showFolders && im.folders.length) ? (
              <div className="im-empty-box">
                <p>
                  {im.filter === 'unread'
                    ? '当前没有未读会话'
                    : im.openFolder
                      ? '这里面还没有会话'
                      : '这里还没有会话'}
                </p>
                {im.filter === 'unread' ? (
                  <button
                    type="button"
                    className="btn sm"
                    data-testid="im-unread-back-all"
                    onClick={() => im.setFilter('all')}
                  >
                    切回全部
                  </button>
                ) : (
                  <span>可以在上方搜联系人发起私聊，或者搜群名。</span>
                )}
              </div>
            ) : (
              <>
                {showPinned ? (
                  <ImPinGrid
                    pinned={im.pinned}
                    pinnedTotal={im.pinnedTotal}
                    selectedChatId={im.selectedChatId}
                    contextTargetChatId={chatCtxMenu?.chat.chatId}
                    hasDraftDm={Boolean(im.draftDm)}
                    localMarkRead={canLocalMarkRead}
                    cacheScope={im.cacheScope}
                    onSelect={handleSelectPin}
                    onPrefetch={desktop ? handlePrefetchChat : undefined}
                    onOpenContextMenu={canChatContextMenu ? handleOpenPinContextMenu : undefined}
                  />
                ) : null}
                {showFolders ? (foldersAt.get('') ?? []).map(renderFolderRow) : null}
                {im.visibleChats.map((c: ImChatSummary) => (
                  <React.Fragment key={c.chatId}>
                    {renderChatRow(c)}
                    {showFolders ? (foldersAt.get(c.chatId) ?? []).map(renderFolderRow) : null}
                  </React.Fragment>
                ))}
                {im.chatsHasMore ? (
                  <button
                    type="button"
                    className="im-load-more-btn"
                    disabled={im.chatsLoading}
                    onClick={() => void im.loadMoreChats()}
                  >
                    {im.chatsLoading ? '加载中…' : '加载更多会话'}
                  </button>
                ) : null}
              </>
            )}
          </div>
        </section>
      ) : null}

      {showListPane && !singlePane ? (
        <ImResizeHandle
          edge="right"
          value={effListW}
          min={IM_LIST_WIDTH_MIN}
          max={maxAvailListW}
          defaultValue={IM_LIST_WIDTH_DEFAULT}
          label="拖动调整会话列表宽度（双击恢复默认）"
          testId="im-list-resize-handle"
          onDraggingChange={setResizingPane}
          onChange={setListWidth}
          onCommit={(w) => {
            setListWidth(w);
            saveImPaneWidth(IM_LIST_WIDTH_STORAGE_KEY, w);
          }}
        />
      ) : null}

      {/* 右栏：主消息/话题区 + 统一话题详情抽屉 */}
      {showMainWrap ? (
        <div className={`im-main-wrap${showDrawer ? ' has-drawer' : ''}`}>
          {showChatPane ? (
            <section
              className="im-chat-pane"
              aria-label="聊天内容"
              data-testid="im-chat-pane"
              onPointerDown={() => im.acknowledgeActiveChatRead()}
              onDragEnter={onPaneDragEnter}
              onDragOver={onPaneDragOver}
              onDragLeave={onPaneDragLeave}
              onDrop={onPaneDrop}
            >
              {dragActive && hasActivePane && (canSendImage || canSendFile) ? (
                <div className="im-drop-overlay" data-testid="im-drop-overlay">
                  <div className="im-drop-card">
                    <Paperclip aria-hidden="true" />
                    <span>松开即可添加到输入框（最多 9 个，单个 ≤ 20 MB）</span>
                  </div>
                </div>
              ) : null}

              {!hasActivePane ? (
                <div className="im-empty-pane" data-testid="im-empty-pane">
                  <span className="im-empty-pane-ico" aria-hidden="true">
                    <MessageCircle />
                  </span>
                  <p className="im-empty-pane-title">选一个会话看消息</p>
                  <p className="im-empty-pane-sub">点击左侧会话后再加载正文并清除本页未读红点</p>
                </div>
              ) : (
                <>
                  <header className="im-chat-hdr">
                    <div className="im-chat-hdr-l">
                      {singlePane ? (
                        <button
                          type="button"
                          className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                          aria-label="返回会话列表"
                          data-testid="im-mobile-back-list"
                          onClick={im.clearSelection}
                        >
                          <ArrowLeft aria-hidden="true" />
                        </button>
                      ) : null}
                      <ImAvatar
                        scope={im.cacheScope}
                        avatarKey={im.selectedChat?.avatarKey ?? ''}
                        fallback={im.selectedChat?.avatarFallback || (activeChatTitle ? Array.from(activeChatTitle)[0] : '?')}
                        tone={avatarToneIndex(im.selectedChatId || im.draftDm?.title || 'dm')}
                      />
                      <div className="im-chat-hdr-txt">
                        <h2 className="im-chat-hdr-title" data-testid="im-chat-title">{activeChatTitle}</h2>
                        {activeChatSubtitle ? (
                          isGroupChat && canGroupMembers && im.selectedChatId ? (
                            <button
                              type="button"
                              className="im-chat-hdr-sub is-btn"
                              onClick={() => (showMembersDrawer ? closeMembersDrawer() : openMembersDrawer())}
                            >
                              {activeChatSubtitle}
                            </button>
                          ) : (
                            <span className="im-chat-hdr-sub">{activeChatSubtitle}</span>
                          )
                        ) : null}
                      </div>
                    </div>
                    <div className="im-chat-hdr-r">
                      {desktop && im.selectedChatId && im.canAiAssist ? (
                        <button
                          type="button"
                          className={`im-ico-btn${aiSummary ? ' is-active' : ''}`}
                          aria-label="AI 摘要近期消息"
                          title="整理当前对话要点"
                          data-testid="im-ai-summary-btn"
                          aria-pressed={Boolean(aiSummary)}
                          onClick={() => {
                            if (aiSummary && aiSummary.status !== 'loading') setAiSummary(null);
                            else void runActiveChatSummary();
                          }}
                        >
                          <Sparkles aria-hidden="true" />
                        </button>
                      ) : null}
                      {desktop && isGroupChat && canGroupMembers && im.selectedChatId ? (
                        <button
                          type="button"
                          className={`im-ico-btn${showMembersDrawer ? ' is-active' : ''}`}
                          aria-label="群成员"
                          title="查看群成员"
                          data-testid="im-members-btn"
                          aria-pressed={showMembersDrawer}
                          onClick={() => (showMembersDrawer ? closeMembersDrawer() : openMembersDrawer())}
                        >
                          <Users aria-hidden="true" />
                        </button>
                      ) : null}
                      {im.selectedChatId && canSearchInChat ? (
                        <button
                          type="button"
                          className={`${desktop ? 'im-ico-btn' : 'im-m-ico'}${showSearchDrawer ? ' is-active' : ''}`}
                          aria-label="搜索会话内容"
                          title="搜索会话内容 (⌘F / Ctrl+F)"
                          data-testid="im-chat-search-btn"
                          aria-pressed={showSearchDrawer}
                          onClick={() => (showSearchDrawer ? closeChatSearchDrawer() : openChatSearchDrawer())}
                        >
                          <Search aria-hidden="true" />
                        </button>
                      ) : null}
                      {desktop && im.selectedChatId ? (
                        <button
                          type="button"
                          className="im-ico-btn"
                          aria-label="刷新当前会话"
                          title="刷新当前会话"
                          disabled={im.isTopicMode ? im.topicsLoading : im.messagesLoading}
                          onClick={() => void im.refreshActiveChat()}
                        >
                          <RefreshCw
                            className={(im.isTopicMode ? im.topicsLoading : im.messagesLoading) ? 'im-spin' : undefined}
                            aria-hidden="true"
                          />
                        </button>
                      ) : null}
                      <div ref={chatSettingsWrapRef} className="im-hdr-menu-wrap">
                        <button
                          type="button"
                          className={`${desktop ? 'im-ico-btn' : 'im-m-ico'}${chatSettingsOpen ? ' is-active' : ''}`}
                          aria-label={desktop ? '聊天显示设置' : '更多会话操作'}
                          title={desktop ? '聊天显示设置' : '更多会话操作'}
                          aria-expanded={chatSettingsOpen}
                          data-testid="im-chat-settings-btn"
                          onClick={() => setChatSettingsOpen((v) => !v)}
                        >
                          {desktop ? <SlidersHorizontal aria-hidden="true" /> : <MoreHorizontal aria-hidden="true" />}
                        </button>
                        {chatSettingsOpen ? (
                          <div className="im-hdr-menu" role="menu" data-testid="im-chat-settings-menu">
                            <button
                              type="button"
                              role="menuitemcheckbox"
                              aria-checked={msgAlign === 'between'}
                              className="im-hdr-menu-item"
                              data-testid="im-toggle-align-right"
                              onClick={toggleMsgAlign}
                            >
                              <span>我的消息靠右</span>
                              <span className={`im-switch-track${msgAlign === 'between' ? ' is-on' : ''}`} aria-hidden="true" />
                            </button>
                            <button
                              type="button"
                              role="menuitem"
                              className="im-hdr-menu-item"
                              data-testid="im-toggle-send-key"
                              onClick={toggleSendKeyMode}
                            >
                              <span>发送快捷键</span>
                              <span className="im-menu-val short">
                                {sendKeyMode === 'enter' ? 'Enter' : '⌘/Ctrl+Enter'}
                              </span>
                            </button>
                            {im.selectedChat && canSetChatPin ? (
                              <button
                                type="button"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                disabled={im.chatStateBusy}
                                data-testid="im-menu-toggle-pin"
                                onClick={() => {
                                  const target = im.selectedChat!;
                                  setChatSettingsOpen(false);
                                  void handleTogglePinChat(target, !pinnedIdSet.has(target.chatId));
                                }}
                              >
                                <span>{pinnedIdSet.has(im.selectedChat.chatId) ? '取消置顶' : '置顶会话'}</span>
                                {pinnedIdSet.has(im.selectedChat.chatId) ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
                              </button>
                            ) : null}
                            {im.selectedChat && canSetChatMute ? (
                              <button
                                type="button"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                disabled={im.chatStateBusy}
                                data-testid="im-menu-toggle-mute"
                                onClick={() => {
                                  const target = im.selectedChat!;
                                  setChatSettingsOpen(false);
                                  void handleToggleMuteChat(target, !target.muted);
                                }}
                              >
                                <span>{im.selectedChat.muted ? '关闭免打扰' : '开启免打扰'}</span>
                                {im.selectedChat.muted ? <Bell aria-hidden="true" /> : <BellOff aria-hidden="true" />}
                              </button>
                            ) : null}
                            {!desktop && isGroupChat && canGroupMembers && im.selectedChatId ? (
                              <button
                                type="button"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                data-testid="im-mobile-menu-members"
                                onClick={() => {
                                  setChatSettingsOpen(false);
                                  openMembersDrawer();
                                }}
                              >
                                <span>群成员</span>
                                <Users aria-hidden="true" />
                              </button>
                            ) : null}
                            {!desktop && im.selectedChatId && im.canAiAssist ? (
                              <button
                                type="button"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                data-testid="im-mobile-menu-ai-summary"
                                onClick={() => {
                                  setChatSettingsOpen(false);
                                  void runActiveChatSummary();
                                }}
                              >
                                <span>AI 摘要近期消息</span>
                                <Sparkles aria-hidden="true" />
                              </button>
                            ) : null}
                            {!desktop && im.selectedChatId ? (
                              <button
                                type="button"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                data-testid="im-mobile-menu-refresh"
                                disabled={im.isTopicMode ? im.topicsLoading : im.messagesLoading}
                                onClick={() => {
                                  setChatSettingsOpen(false);
                                  void im.refreshActiveChat();
                                }}
                              >
                                <span>刷新当前会话</span>
                                <RefreshCw
                                  className={(im.isTopicMode ? im.topicsLoading : im.messagesLoading) ? 'im-spin' : undefined}
                                  aria-hidden="true"
                                />
                              </button>
                            ) : null}
                            {!desktop && activeOpenUrl ? (
                              <a
                                href={activeOpenUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                role="menuitem"
                                className="im-hdr-menu-item"
                                data-testid="im-open-external"
                                onClick={() => setChatSettingsOpen(false)}
                              >
                                <span>{app.openExternalLabel}</span>
                                <ExternalLink aria-hidden="true" />
                              </a>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                      {desktop && activeOpenUrl ? (
                        <a
                          href={activeOpenUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="im-ico-btn"
                          aria-label={app.openExternalLabel}
                          title={app.openExternalLabel}
                          data-testid="im-open-external"
                        >
                          <ExternalLink aria-hidden="true" />
                        </a>
                      ) : null}
                    </div>
                  </header>

                  {/* 手机端详情页离线/同步条流内贴顶挂点：位于头栏与消息流之间，长会话滚动绝不压消息 */}
                  <div ref={chatOfflineSlotRef} className="im-offline-slot" data-testid="im-chat-offline-slot" />

                  {/* 流内可折叠群公告条（im_chat_info，不浮动遮挡消息流） */}
                  {isGroupChat && im.selectedChatId && im.chatInfo?.announcement && !dismissedAnnChats.has(im.selectedChatId) ? (
                    <ImAnnouncementBar
                      announcement={im.chatInfo.announcement}
                      onDismiss={() =>
                        setDismissedAnnChats((prev) => {
                          const next = new Set(prev);
                          next.add(im.selectedChatId);
                          return next;
                        })
                      }
                    />
                  ) : null}

                  {/* 流内只读 AI 摘要卡（im_assist，绝不浮动遮挡消息流） */}
                  {aiSummary && im.selectedChatId ? (
                    <ImAiSummaryCard
                      state={aiSummary}
                      onRefresh={() => void runActiveChatSummary()}
                      onCancel={() => {
                        aiSummaryAbortRef.current?.abort();
                        setAiSummary(null);
                      }}
                      onClose={() => setAiSummary(null)}
                      onSendToButler={(txt) => {
                        sendDraftToButler(`【${activeChatTitle} · AI 摘要】\n${txt}`);
                      }}
                      onOpenNewTopic={(txt) => {
                        setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(`【${activeChatTitle} · AI 摘要】\n${txt}`, getDraft(NEW_TOPIC_DRAFT_KEY)));
                        openSplitTargetOrNav({ kind: 'new' });
                        toast.success('已预填至新话题草稿，补充后即可开始任务');
                      }}
                    />
                  ) : null}

                  {/* -32008 缺权限或登录引导横幅 */}
                  {im.permError ? (
                    <div className="im-perm-banner" role="alert" data-testid="im-perm-banner">
                      <div className="im-perm-body">
                        <ShieldAlert aria-hidden="true" />
                        <div className="im-perm-text">
                          <span>{im.permError.reauthHint || im.permError.errorText}</span>
                          {im.permError.missingScopes.length > 0 ? (
                            <span className="im-perm-scopes">
                              还缺这些权限：{im.permError.missingScopes.join('、')}
                            </span>
                          ) : null}
                        </div>
                      </div>
                      <div className="im-perm-acts">
                        <Link
                          to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`}
                          className="im-perm-btn"
                          data-testid="im-perm-settings-link"
                        >
                          前往授权设置
                        </Link>
                        <button
                          type="button"
                          className="im-ico-btn"
                          aria-label="收起提示"
                          onClick={im.dismissPermError}
                        >
                          <X aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {im.rateLimitNote ? (
                    <div className="im-warn-strip" role="status">
                      <AlertTriangle aria-hidden="true" />
                      <span>{im.rateLimitNote}</span>
                    </div>
                  ) : null}

                  {im.anchorMode && !im.isTopicMode ? (
                    <div className="im-anchor-bar" role="status" data-testid="im-anchor-bar">
                      <span>正在查看历史消息上下文</span>
                      <button
                        type="button"
                        className="im-anchor-btn"
                        onClick={() => {
                          setNewBelowCount(0);
                          void im.jumpToLatest();
                        }}
                      >
                        回到最新
                      </button>
                    </div>
                  ) : null}

                  {/* 消息流 / 话题群卡片流（外包 im-feed-wrap 仅承托右下角轻量回底/新消息胶囊） */}
                  <div className="im-feed-wrap">
                  <div
                    ref={feedRef}
                    className={`im-msg-feed${im.isTopicMode ? ' is-topic' : ''}`}
                    data-testid="im-msg-feed"
                    onScroll={onFeedScroll}
                  >
                    {im.draftDm ? (
                      <div className="im-empty-dm" data-testid="im-empty-dm">
                        <span className={`im-av lg round tone-${avatarToneIndex(im.draftDm.title)}`} aria-hidden="true">
                          {Array.from(im.draftDm.title)[0] ?? '?'}
                        </span>
                        <h3>开始与 {im.draftDm.title} 私聊</h3>
                        <p>还没聊过，发出第一条消息后就会建立私聊。</p>
                      </div>
                    ) : im.isTopicMode ? (
                      im.topicsError && !im.topicThreads.length ? (
                        <div className="im-empty-box" role="alert">
                          <p>{im.topicsError}</p>
                          <button type="button" className="btn sm" onClick={() => void im.refreshActiveChat()}>
                            重新加载
                          </button>
                        </div>
                      ) : im.topicsLoading && !im.topicThreads.length ? (
                        <>
                          {[0, 1, 2].map((sk) => (
                            <div key={sk} className="im-topic-skel" role="status" aria-label="正在加载话题">
                              <span className="im-topic-skel-av" />
                              <div className="im-topic-skel-card">
                                <span className="im-skel-bar short" />
                                <span className="im-skel-bar" />
                                <span className="im-skel-bar mid" />
                              </div>
                            </div>
                          ))}
                        </>
                      ) : (
                        <>
                          {im.topicsError && im.topicThreads.length > 0 ? (
                            <div className="im-inline-err" role="alert">
                              <span>{im.topicsError}</span>
                              <button type="button" className="im-send-act" onClick={() => void im.refreshActiveChat()}>
                                <RefreshCw aria-hidden="true" />
                                <span>重试</span>
                              </button>
                            </div>
                          ) : null}

                          {im.topicsHasMore ? (
                            <div className="im-older-wrap">
                              <button
                                type="button"
                                className="im-older-btn"
                                disabled={im.topicsLoadingOlder}
                                data-testid="im-load-older-topics"
                                onClick={() => {
                                  const el: HTMLDivElement | null = feedRef.current;
                                  if (el) prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                                  void im.loadOlderTopics();
                                }}
                              >
                                {im.topicsLoadingOlder ? '正在加载更早话题…' : '加载更早话题'}
                              </button>
                            </div>
                          ) : null}

                          {im.topicSystemNotices.map((n: ImSystemNotice) => (
                            <div className="im-sys-row" key={n.msgId} data-testid="im-sys-row" role="note">
                              <span className="im-sys-note">
                                <span>{n.text}</span>
                                {(n.foldedCount ?? 1) > 1 ? (
                                  <span className="im-sys-num short">· 折叠 {n.foldedCount} 条</span>
                                ) : null}
                              </span>
                            </div>
                          ))}

                          {im.topicThreads.length === 0 ? (
                            <div className="im-empty-box">
                              <p>这个话题群还没有话题</p>
                              {canSend ? (
                                <button
                                  type="button"
                                  className="im-new-topic-btn"
                                  onClick={() => composerHandleRef.current?.openTopicComposer()}
                                >
                                  <Plus aria-hidden="true" />
                                  <span>新建话题</span>
                                </button>
                              ) : (
                                <span>这里只能看话题。</span>
                              )}
                            </div>
                          ) : (
                            im.topicThreads.map((t: ImThreadSummary, tIdx: number) => {
                              const prevT: ImThreadSummary | undefined = tIdx > 0 ? im.topicThreads[tIdx - 1] : undefined;
                              const curTs = t.rootMessage.createdAt || t.rankTs;
                              const prevTs = prevT ? prevT.rootMessage.createdAt || prevT.rankTs : '';
                              const curDay: string = messageDayKey(curTs);
                              const prevDay: string = prevTs ? messageDayKey(prevTs) : '';
                              const showDateDiv: boolean = Boolean(curDay && curDay !== prevDay);
                              const root: ImMessage = t.rootMessage;
                              const when: string = formatImClock(curTs);
                              const isActive: boolean = im.drawerThread?.threadId === t.threadId;
                              const previews: ImThreadPreviewReply[] = t.previewReplies.slice(-5);
                              const hiddenReplies: number = Math.max(0, t.replyCount - previews.length);
                              const openThisDrawer = (focusInput: boolean): void => {
                                if (!im.selectedChatId) return;
                                openDrawerFor(
                                  {
                                    chatId: im.selectedChatId,
                                    threadId: t.threadId,
                                    rootMsgId: t.rootMsgId || root.msgId,
                                    topicTitle: t.topicTitle,
                                    rootMessage: root,
                                    replyCount: t.replyCount,
                                    isNormalGroupThread: false,
                                  },
                                  previews,
                                  focusInput,
                                );
                              };

                              return (
                                <React.Fragment key={t.threadId}>
                                  {showDateDiv ? (
                                    <div className="im-date-div" data-testid="im-date-div">
                                      <span>{dateDividerLabel(curTs)}</span>
                                    </div>
                                  ) : null}
                                  <article
                                    className={`im-topic-row${actsMsgId === root.msgId ? ' acts-on' : ''}`}
                                    data-testid="im-topic-row"
                                    data-thread-id={t.threadId}
                                    data-local-status={t.localStatus || undefined}
                                  >
                                    <div className="im-topic-av-col">
                                      <ImAvatar
                                        scope={im.cacheScope}
                                        avatarKey={root.sender.avatarKey}
                                        fallback={Array.from(root.sender.name || '?')[0] ?? '?'}
                                        tone={avatarToneIndex(root.sender.id || root.sender.name || t.threadId)}
                                        size="sm"
                                      />
                                    </div>
                                    <div className="im-topic-col">
                                      <div className="im-topic-who">
                                        <span className="im-msg-sender">{root.sender.name}</span>
                                        {root.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
                                        {when ? <span className="im-time-tag short">{when}</span> : null}
                                        {!t.localStatus && !root.deleted && singlePane ? (
                                          <button
                                            type="button"
                                            className="im-topic-m-more"
                                            aria-label="展开话题操作"
                                            aria-expanded={actsMsgId === root.msgId}
                                            data-testid={`im-topic-m-more-${t.threadId}`}
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              handleToggleActs(root.msgId);
                                            }}
                                          >
                                            <MoreHorizontal aria-hidden="true" />
                                          </button>
                                        ) : null}
                                        {!t.localStatus && !root.deleted ? (
                                          <div className="im-topic-who-acts">
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                setActsMsgId('');
                                                copyMessageText(root);
                                              }}
                                            >
                                              <Copy aria-hidden="true" />
                                              <span>复制</span>
                                            </button>
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                setActsMsgId('');
                                                prefillToButler(root);
                                              }}
                                            >
                                              <Send aria-hidden="true" />
                                              <span>转给管家</span>
                                            </button>
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                setActsMsgId('');
                                                prefillToNewTopic(root);
                                              }}
                                            >
                                              <MessageSquarePlus aria-hidden="true" />
                                              <span>开新话题</span>
                                            </button>
                                          </div>
                                        ) : null}
                                      </div>

                                      <div
                                        className={`im-topic-card${isActive ? ' is-active' : ''}`}
                                        data-testid={`im-topic-card-${t.threadId}`}
                                      >
                                        {t.topicTitle ? <h3 className="im-topic-title">{cleanImPreviewText(t.topicTitle)}</h3> : null}
                                        <div className="im-topic-body">
                                          {renderMessageRichBody(root, {
                                            clampLong: true,
                                            expanded: Boolean(expandedTopics[t.threadId]),
                                            onToggleExpand: () =>
                                              setExpandedTopics((prev) => ({
                                                ...prev,
                                                [t.threadId]: !prev[t.threadId],
                                              })),
                                            omitTitle: t.topicTitle,
                                          })}
                                        </div>

                                        {t.replyCount > 0 || previews.length > 0 ? (
                                          <div className="im-topic-replies">
                                            {hiddenReplies > 0 ? (
                                              <button
                                                type="button"
                                                className="im-older-link"
                                                data-testid={`im-topic-older-${t.threadId}`}
                                                onClick={() => openThisDrawer(false)}
                                              >
                                                查看更早 {hiddenReplies} 条话题回复
                                              </button>
                                            ) : null}
                                            {previews.length > 0 ? (
                                              <div className="im-prev-list">
                                                {previews.map((pr: ImThreadPreviewReply) => (
                                                  <button
                                                    key={pr.msgId}
                                                    type="button"
                                                    className="im-prev-row"
                                                    onClick={() => openThisDrawer(false)}
                                                  >
                                                    <ImAvatar
                                                      scope={im.cacheScope}
                                                      avatarKey={pr.sender.avatarKey}
                                                      fallback={Array.from(pr.sender.name || '?')[0] ?? '?'}
                                                      tone={avatarToneIndex(pr.sender.id || pr.sender.name)}
                                                      size="xs"
                                                    />
                                                    <span className="im-prev-txt">
                                                      <span className="im-prev-who">{pr.sender.name}</span>
                                                      <span>{cleanImPreviewText(pr.text) || (pr.hasImage ? '[图片]' : '回复了话题')}</span>
                                                    </span>
                                                  </button>
                                                ))}
                                              </div>
                                            ) : null}
                                          </div>
                                        ) : null}

                                        <div className="im-topic-foot">
                                          <button
                                            type="button"
                                            className="im-topic-reply-btn"
                                            data-testid={`im-topic-reply-btn-${t.threadId}`}
                                            onClick={() => openThisDrawer(true)}
                                          >
                                            <MessageCircle aria-hidden="true" />
                                            <span>回复话题</span>
                                          </button>
                                          {t.replyCount > 0 ? (
                                            <span className="im-topic-num short">{t.replyCount} 条回复</span>
                                          ) : null}
                                        </div>
                                      </div>

                                      {t.localStatus ? (
                                        <div
                                          className={`im-send-state is-${t.localStatus}`}
                                          data-testid={`im-send-state-${t.localStatus}`}
                                          role={t.localStatus === 'uncertain' || t.localStatus === 'not_sent' ? 'alert' : 'status'}
                                        >
                                          {t.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
                                          {t.localStatus === 'uncertain' || t.localStatus === 'not_sent' ? (
                                            <AlertTriangle aria-hidden="true" />
                                          ) : null}
                                          <span>{t.statusNote}</span>
                                          {t.localStatus === 'not_sent' ? (
                                            <>
                                              <button
                                                type="button"
                                                className="im-send-act"
                                                onClick={() => void im.retryFailedTopic(t.threadId)}
                                              >
                                                <RotateCcw aria-hidden="true" />
                                                <span>重试</span>
                                              </button>
                                              <button
                                                type="button"
                                                className="im-send-act"
                                                onClick={() => im.dismissLocalTopic(t.threadId)}
                                              >
                                                <Trash2 aria-hidden="true" />
                                                <span>删除</span>
                                              </button>
                                            </>
                                          ) : null}
                                          {t.localStatus === 'uncertain' ? (
                                            <button
                                              type="button"
                                              className="im-send-act"
                                              onClick={() => void im.refreshActiveChat()}
                                            >
                                              <RefreshCw aria-hidden="true" />
                                              <span>刷新核对</span>
                                            </button>
                                          ) : null}
                                        </div>
                                      ) : null}
                                    </div>
                                  </article>
                                </React.Fragment>
                              );
                            })
                          )}
                        </>
                      )
                    ) : im.messagesError && !im.messages.length ? (
                      <div className="im-empty-box" role="alert">
                        <p>{im.messagesError}</p>
                        <button type="button" className="btn sm" onClick={() => void im.refreshActiveChat()}>
                          重新加载
                        </button>
                      </div>
                    ) : im.messagesLoading && !im.messages.length ? (
                      <ImFeedSkeleton />
                    ) : (
                      <>
                        {/* 顶部未读 / @我 上跳互斥胶囊（零高度粘性定位靠右，@我 优先，绝不遮挡正文与顶栏） */}
                        {!topJumpDismissed && (topJumpAbove.atMeAbove || topJumpAbove.unreadAbove) ? (
                          <div className="im-jump-top-wrap" data-testid="im-top-jump-wrap">
                            {topJumpAbove.atMeAbove ? (
                              <button
                                type="button"
                                className="im-jump-top-btn is-mention short"
                                data-testid="im-top-jump-mention"
                                onClick={() => jumpToTopTarget('at_me')}
                              >
                                <ChevronsUp aria-hidden="true" />
                                <span>
                                  {unreadMarkers.atMeSenderName ? `${unreadMarkers.atMeSenderName} @ 了你` : '有人 @ 了你'}
                                </span>
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="im-jump-top-btn is-unread short"
                                data-testid="im-top-jump-unread"
                                onClick={() => jumpToTopTarget('unread')}
                              >
                                <ChevronsUp aria-hidden="true" />
                                <span>{unreadMarkers.unreadCount > 99 ? '99+ 条新消息' : `${unreadMarkers.unreadCount} 条新消息`}</span>
                              </button>
                            )}
                          </div>
                        ) : null}

                        {im.messagesHasMore ? (
                          <div className="im-older-wrap">
                            <button
                              type="button"
                              className="im-older-btn"
                              disabled={im.loadingOlder}
                              data-testid="im-load-older"
                              onClick={() => {
                                const el: HTMLDivElement | null = feedRef.current;
                                if (el) prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                                void im.loadOlderMessages();
                              }}
                            >
                              {im.loadingOlder ? '正在加载更早消息…' : '加载更早消息'}
                            </button>
                          </div>
                        ) : null}

                        {displayRows.length === 0 ? (
                          <div className="im-empty-box">
                            <p>这个会话里还没有消息</p>
                            <span>{canSend ? '在下面写一句就能发出去。' : '这里只能看消息。'}</span>
                          </div>
                        ) : (
                          <>
                            {renderWin.windowed && renderWin.topSpacerPx > 0 ? (
                              <div
                                className="im-v-spacer"
                                style={{ height: `${renderWin.topSpacerPx}px` }}
                                aria-hidden="true"
                                data-testid="im-v-spacer-top"
                              />
                            ) : null}
                            {displayRows.slice(renderWin.start, renderWin.end).map((row: ImDisplayRow, sliceIdx: number) => {
                              const rIdx: number = renderWin.start + sliceIdx;
                              const flags = displayGroupFlags[rIdx] ?? {
                                showDateDiv: false,
                                merged: false,
                                isGroupStart: true,
                                isGroupEnd: true,
                              };
                              const rKey: string = rowKeyAt(row);
                              const wrapMeasure = (content: React.ReactNode): React.ReactNode =>
                                renderWin.windowed ? (
                                  <div
                                    key={rKey}
                                    className="im-v-row"
                                    ref={(el) => {
                                      if (el) {
                                        const h = Math.round(el.getBoundingClientRect().height);
                                        if (h > 8) rowHeightsRef.current.set(rKey, h);
                                      }
                                    }}
                                  >
                                    {content}
                                  </div>
                                ) : (
                                  <React.Fragment key={rKey}>{content}</React.Fragment>
                                );

                              if (row.kind === 'system') {
                                return wrapMeasure(
                                  <>
                                    {flags.showDateDiv ? (
                                      <div className="im-date-div" data-testid="im-date-div">
                                        <span>{dateDividerLabel(row.createdAt)}</span>
                                      </div>
                                    ) : null}
                                    <div className="im-sys-row" data-testid="im-sys-row" role="note">
                                      <span className="im-sys-note">
                                        <span>{row.text}</span>
                                        {row.count > 1 ? <span className="im-sys-num short">· 折叠 {row.count} 条</span> : null}
                                      </span>
                                    </div>
                                  </>,
                                );
                              }

                              const m: ImMessage = row.message;
                              const threadKey: string = m.threadId || m.msgId;
                              const rowDownloadKey: string = downloadingKey.startsWith(`${m.msgId}:`) ? downloadingKey : '';
                              const plainReply = plainReplyMap.get(m.msgId);
                              const inlineReplies = m.threadPreview?.length
                                ? m.threadPreview
                                : threadInlineMap.get(m.msgId);
                              const rowExtraActions: ImMessageExtraAction[] = [];
                              if (im.selectedChatId && !m.deleted && isConfirmedImMessage(m)) {
                                rowExtraActions.push({
                                  id: 'select',
                                  label: '多选',
                                  icon: <ListChecks aria-hidden="true" />,
                                  onClick: handleEnterSelectMode,
                                });
                                if (im.canAiAssist && canSend && canSendText) {
                                  rowExtraActions.push({
                                    id: 'ai_draft',
                                    label: 'AI 帮拟回复',
                                    icon: <Sparkles aria-hidden="true" />,
                                    onClick: handleAiDraftForMessage,
                                  });
                                }
                              }
                              if (canEditOwnMessage(m, canEditOwn, hasExplicitEditFlags, im.editWindowSeconds, windowNowMs)) {
                                rowExtraActions.push({
                                  id: 'edit',
                                  label: '编辑',
                                  icon: <Pencil aria-hidden="true" />,
                                  onClick: handleStartEdit,
                                });
                              }
                              if (canRecallOwnMessage(m, canRecallOwn, hasExplicitRecallFlags, im.recallWindowSeconds, windowNowMs)) {
                                rowExtraActions.push({
                                  id: 'recall',
                                  label: '撤回',
                                  icon: <Undo2 aria-hidden="true" />,
                                  onClick: handleStartRecall,
                                  danger: true,
                                });
                              }
                              const isRowEditing: boolean = editingMsgId === m.msgId;

                              return wrapMeasure(
                                <ImMessageRow
                                  message={m}
                                  merged={flags.merged}
                                  isGroupStart={flags.isGroupStart}
                                  isGroupEnd={flags.isGroupEnd}
                                  isGroupChat={isGroupChat}
                                  msgAlign={msgAlign}
                                  selfCtx={selfCtx}
                                  inlineThreadReplies={inlineReplies}
                                  plainReplyCount={plainReply?.count ?? 0}
                                  firstPlainReplyMsgId={plainReply?.firstMsgId || undefined}
                                  extraActions={rowExtraActions.length ? rowExtraActions : undefined}
                                  showDateDiv={flags.showDateDiv}
                                  showNewDivider={Boolean(unreadMarkers.firstUnreadMsgId && unreadMarkers.firstUnreadMsgId === m.msgId)}
                                  linkPreviews={im.linkPreviews}
                                  isActsOn={actsMsgId === m.msgId}
                                  isFlashing={flashMsgId === m.msgId}
                                  isDrawerActive={im.drawerThread?.threadId === threadKey}
                                  singlePane={singlePane}
                                  cacheScope={im.cacheScope}
                                  selectedChatId={im.selectedChatId}
                                  activeOpenUrl={activeOpenUrl}
                                  openExternalLabel={app.openExternalLabel}
                                  canSeeImages={canSeeImages}
                                  canDownloadFiles={canDownloadFiles}
                                  canEmojiAssets={canEmojiAssets}
                                  canMergeForwardDetail={canMergeForwardDetail}
                                  canMessageReadState={canMessageReadState}
                                  canForwardMessage={canForwardMessage}
                                  canSend={canSend}
                                  canSendMarkdown={canSendMarkdown}
                                  canReply={canReply}
                                  selectMode={selectMode}
                                  isSelectedForForward={selectedMsgIdSet.has(m.msgId)}
                                  isEditing={isRowEditing}
                                  editDraft={isRowEditing ? editDraft : undefined}
                                  editMarkdown={isRowEditing ? editMarkdown : undefined}
                                  editSaving={isRowEditing ? editSaving : undefined}
                                  editFeedback={isRowEditing ? editFeedback : undefined}
                                  downloadingKey={rowDownloadKey}
                                  fetchMedia={im.fetchMedia}
                                  bumpMediaPriority={im.bumpMediaPriority}
                                  recoverExpiredMedia={im.recoverExpiredMedia}
                                  resolvePlayableMedia={im.resolvePlayableMedia}
                                  fetchVideoCover={im.fetchVideoCover}
                                  onOpenProfile={canOpenProfileCard ? setProfileTarget : undefined}
                                  onOpenLightbox={openLightbox}
                                  onDownloadFile={triggerFileDownload}
                                  onToggleActs={handleToggleActs}
                                  onToggleSelect={handleToggleSelectMsg}
                                  onJumpToMessage={jumpToMessage}
                                  onCopy={copyMessageText}
                                  onReply={handleReplyMessage}
                                  onForwardSingle={handleForwardSingle}
                                  onOpenForwardDetail={handleOpenForwardDetail}
                                  onOpenReadDetail={handleOpenReadDetail}
                                  onEditChange={setEditDraft}
                                  onEditMarkdownChange={setEditMarkdown}
                                  onEditSave={handleSaveEdit}
                                  onEditCancel={handleCancelEdit}
                                  onOpenCoveyTopic={handleOpenCoveyTopic}
                                  onToButler={prefillToButler}
                                  onToNewTopic={prefillToNewTopic}
                                  onOpenThread={handleOpenMessageThread}
                                  onRetryLocal={handleRetryLocal}
                                  onDismissLocal={handleDismissLocal}
                                  onRefresh={handleRefreshActive}
                                />,
                              );
                            })}
                            {renderWin.windowed && renderWin.bottomSpacerPx > 0 ? (
                              <div
                                className="im-v-spacer"
                                style={{ height: `${renderWin.bottomSpacerPx}px` }}
                                aria-hidden="true"
                                data-testid="im-v-spacer-bottom"
                              />
                            ) : null}
                          </>
                        )}

                        {im.anchorMode ? (
                          <div className="im-older-wrap">
                            <button
                              type="button"
                              className="im-older-btn"
                              disabled={im.loadingNewer}
                              data-testid="im-load-newer"
                              onClick={() => void im.loadNewerMessages()}
                            >
                              {im.loadingNewer ? '正在加载更新消息…' : '加载更新消息'}
                            </button>
                          </div>
                        ) : null}
                      </>
                    )}
                  </div>
                  {(showScrollBottom || im.anchorMode) && !im.draftDm ? (
                    <div className="im-feed-floats">
                      <button
                        type="button"
                        className={`im-scroll-bottom-btn short${im.anchorMode || im.newSinceAnchor > 0 || newBelowCount > 0 ? ' has-new' : ''}`}
                        data-testid="im-scroll-bottom-btn"
                        aria-label={im.anchorMode ? '回到最新消息' : '回到底部'}
                        onClick={() => {
                          setNewBelowCount(0);
                          if (im.anchorMode) {
                            void im.jumpToLatest();
                            return;
                          }
                          const el: HTMLDivElement | null = feedRef.current;
                          if (el) {
                            el.scrollTo({ top: el.scrollHeight, behavior: renderWinRef.current.windowed ? 'auto' : 'smooth' });
                            if (renderWinRef.current.windowed) {
                              setFeedScrollWin({ top: el.scrollTop, height: el.clientHeight || 720 });
                              window.requestAnimationFrame(() => {
                                const box = feedRef.current;
                                if (!box) return;
                                box.scrollTop = box.scrollHeight;
                                setFeedScrollWin({ top: box.scrollTop, height: box.clientHeight || 720 });
                              });
                            }
                          }
                          setShowScrollBottom(false);
                          im.setReadingAtBottom(true);
                        }}
                      >
                        <ArrowDown aria-hidden="true" />
                        <span>
                          {im.newSinceAnchor > 0
                            ? `${im.newSinceAnchor} 条新消息`
                            : newBelowCount > 0
                              ? `${newBelowCount} 条新消息`
                              : im.anchorMode
                                ? '回到最新消息'
                                : '回到底部'}
                        </span>
                      </button>
                    </div>
                  ) : null}
                  </div>

                  {/* 单聊话题新回复纤细提示带：位于消息流与输入框之间的正常文档流中，不浮动遮挡任何消息 */}
                  {showThreadActivityBar ? (
                    <div
                      className={`im-thread-activity-bar${threadActivityExpanded ? ' is-expanded' : ''}`}
                      role="region"
                      aria-label="话题新回复提示"
                      data-testid="im-thread-activity"
                    >
                      {(threadActivityExpanded ? visibleThreadActivity : visibleThreadActivity.slice(0, 1)).map((act: ImThreadActivity, idx: number) => {
                        const cleanTitle: string = cleanImPreviewText(act.rootTitle);
                        const cleanSummary: string = cleanImPreviewText(act.summary);
                        const showSummary: boolean = Boolean(cleanSummary && cleanSummary !== cleanTitle);
                        const timeText: string = listWhen(act.createdAt);
                        const extraCount: number = visibleThreadActivity.length - 1;
                        return (
                          <div key={act.threadId} className="im-thread-activity-row" data-testid="im-thread-activity-row">
                            <button
                              type="button"
                              className="im-thread-activity-btn"
                              data-testid="im-thread-activity-open"
                              onClick={() => handleOpenThreadActivity(act)}
                            >
                              <CornerDownRight className="im-thread-activity-ic" aria-hidden="true" />
                              <span className="im-thread-activity-text">
                                {cleanTitle ? (
                                  <>
                                    <span>话题「</span>
                                    <span className="im-thread-activity-title">{cleanTitle}</span>
                                    <span>」有新回复</span>
                                  </>
                                ) : (
                                  <span className="im-thread-activity-title">话题有新回复</span>
                                )}
                                {act.newReplyCount > 1 ? `（${act.newReplyCount} 条）` : ''}
                                {showSummary ? ` · ${cleanSummary}` : ''}
                              </span>
                              {timeText ? <span className="im-thread-activity-time short">{timeText}</span> : null}
                              <ChevronRight className="im-thread-activity-arrow" aria-hidden="true" />
                            </button>
                            {idx === 0 && extraCount > 0 ? (
                              <button
                                type="button"
                                className="im-thread-activity-more short"
                                data-testid="im-thread-activity-toggle"
                                aria-expanded={threadActivityExpanded}
                                onClick={() => setThreadActivityExpanded((v) => !v)}
                              >
                                {threadActivityExpanded ? '收起' : `+${extraCount} 个`}
                              </button>
                            ) : null}
                            {idx === 0 ? (
                              <button
                                type="button"
                                className="im-thread-activity-dismiss"
                                data-testid="im-thread-activity-dismiss"
                                aria-label="收起话题新回复提示"
                                title="收起提示"
                                onClick={handleDismissThreadActivity}
                              >
                                <X aria-hidden="true" />
                              </button>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  ) : null}

                  {/* 底部操作区：多选态支持打包转管家/进专项/开新话题与转发，常态为独立 React.memo 输入框 */}
                  {selectMode && im.selectedChatId ? (
                    <div className="im-select-dock" data-testid="im-select-bar">
                      <div className="im-select-summary">
                        <span>已选 {selectedForwardMessages.length} 条（可按住 Shift 连选，最多 {IM_FORWARD_MSGS_MAX} 条）</span>
                      </div>
                      <div className="im-select-acts">
                        <button
                          type="button"
                          className="im-select-btn is-primary"
                          disabled={selectedForwardMessages.length === 0}
                          data-testid="im-select-to-butler"
                          onClick={() => {
                            const quote = buildBatchSelectedDraft();
                            if (!quote) return;
                            clearSelectModeState();
                            sendDraftToButler(quote);
                          }}
                        >
                          <Send aria-hidden="true" />
                          <span>转给管家</span>
                        </button>
                        <div ref={projectPickerWrapRef} className="im-project-picker-wrap">
                          <button
                            type="button"
                            className="im-select-btn"
                            disabled={selectedForwardMessages.length === 0}
                            aria-expanded={projectPickerOpen}
                            data-testid="im-select-to-project"
                            onClick={() => setProjectPickerOpen((v) => !v)}
                          >
                            <FolderKanban aria-hidden="true" />
                            <span>进专项</span>
                          </button>
                          {projectPickerOpen ? (
                            <div className="im-project-menu" role="menu" data-testid="im-select-project-menu">
                              {activeProjects.length > 0 ? (
                                activeProjects.map((proj: SnapshotProject) => (
                                  <div key={proj.key} className="im-project-menu-row">
                                    <button
                                      type="button"
                                      role="menuitem"
                                      className="im-project-menu-main"
                                      data-testid={`im-select-proj-lead-${proj.key}`}
                                      onClick={() => {
                                        const quote = buildBatchSelectedDraft();
                                        if (!quote) return;
                                        clearSelectModeState();
                                        sendDraftToProject(proj, 'lead', quote);
                                      }}
                                    >
                                      <span className="im-project-menu-title">{proj.title}</span>
                                      <span className="im-project-menu-sub">交负责人</span>
                                    </button>
                                    <button
                                      type="button"
                                      role="menuitem"
                                      className="im-project-menu-new"
                                      data-testid={`im-select-proj-new-${proj.key}`}
                                      onClick={() => {
                                        const quote = buildBatchSelectedDraft();
                                        if (!quote) return;
                                        clearSelectModeState();
                                        sendDraftToProject(proj, 'new_topic', quote);
                                      }}
                                    >
                                      开新话题
                                    </button>
                                  </div>
                                ))
                              ) : (
                                <p className="im-project-menu-empty">当前没有活跃专项</p>
                              )}
                            </div>
                          ) : null}
                        </div>
                        <button
                          type="button"
                          className="im-select-btn"
                          disabled={selectedForwardMessages.length === 0}
                          data-testid="im-select-to-new"
                          onClick={() => {
                            const quote = buildBatchSelectedDraft();
                            if (!quote) return;
                            clearSelectModeState();
                            setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
                            const splitOpened = openSplitTargetOrNav({ kind: 'new' });
                            toast.success(splitOpened ? '已在右侧分屏预填至新话题草稿，补充后即可开始任务' : '已预填至新话题草稿，补充后即可开始任务');
                          }}
                        >
                          <MessageSquarePlus aria-hidden="true" />
                          <span>开新话题</span>
                        </button>
                        {canForwardMessage ? (
                          <>
                            <button
                              type="button"
                              className="im-select-btn"
                              disabled={selectedForwardMessages.length === 0}
                              data-testid="im-select-merge-fwd"
                              onClick={() => setForwardModal({ messages: selectedForwardMessages, initialMode: 'merge' })}
                            >
                              <Forward aria-hidden="true" />
                              <span>合并转发</span>
                            </button>
                            <button
                              type="button"
                              className="im-select-btn"
                              disabled={selectedForwardMessages.length === 0}
                              data-testid="im-select-single-fwd"
                              onClick={() => setForwardModal({ messages: selectedForwardMessages, initialMode: 'single' })}
                            >
                              <Send aria-hidden="true" />
                              <span>逐条转发</span>
                            </button>
                          </>
                        ) : null}
                        <button
                          type="button"
                          className="im-dlg-cancel"
                          data-testid="im-select-cancel"
                          onClick={clearSelectModeState}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      {im.selectedChatId ? (
                        <ImCollabStrip
                          chatId={im.selectedChatId}
                          drafts={matchedOwnerDrafts}
                          proxy={matchedProxy}
                          canFillComposer={canSend && canSendText}
                          onFillComposer={(text: string) => {
                            composerHandleRef.current?.setText(text);
                            composerHandleRef.current?.focus();
                            toast.success('已填入输入框，核对后再手动发送');
                          }}
                        />
                      ) : null}
                      <ImComposer
                        ref={composerHandleRef}
                        appKey={app.key}
                        openExternalLabel={app.openExternalLabel}
                        cacheScope={im.cacheScope}
                        draftKey={draftKey}
                        selectedChatId={im.selectedChatId}
                        activeChatTitle={activeChatTitle}
                        draftDmTitle={im.draftDm?.title ?? ''}
                        activeOpenUrl={activeOpenUrl}
                        desktop={desktop}
                        isGroupChat={isGroupChat}
                        isTopicMode={im.isTopicMode}
                        canSend={canSend}
                        canSendText={canSendText}
                        canSendMarkdown={canSendMarkdown}
                        canSendImage={canSendImage}
                      canSendFile={canSendFile}
                      canMentions={canMentions}
                      allowMentionAll={allowMentionAll}
                      canReplyInThread={canReplyInThread}
                      canEmojiCatalog={canEmojiCatalog}
                      canEmojiAssets={canEmojiAssets}
                      emojiCatalog={im.emojiCatalog}
                      emojiCatalogLoading={im.emojiCatalogLoading}
                      emojiCatalogError={im.emojiCatalogError}
                      ensureEmojiCatalogLoaded={im.ensureEmojiCatalogLoaded}
                      requestEmojis={im.requestEmojis}
                      canAiAssist={im.canAiAssist}
                      aiDraftOpen={aiDraftOpen}
                      onToggleAiDraft={() => {
                        setAiDraftOpen((v) => {
                          if (v) aiDraftAbortRef.current?.abort();
                          return !v;
                        });
                      }}
                      aiDraftPanel={
                        aiDraftOpen && im.canAiAssist && canSend && canSendText && im.selectedChatId ? (
                          <ImAiDraftPanel
                            replyTo={im.replyTo}
                            loading={aiDraftLoading}
                            result={aiDraftResult}
                            errorText={aiDraftError}
                            onGenerate={(intent) => void runAiDraftReply(intent)}
                            onCancel={() => {
                              aiDraftAbortRef.current?.abort();
                              setAiDraftLoading(false);
                            }}
                            onFillComposer={(text) => {
                              composerHandleRef.current?.setText(text);
                              setAiDraftOpen(false);
                              toast.success('已填入输入框，核对后再发送');
                            }}
                            onClose={() => setAiDraftOpen(false)}
                          />
                        ) : undefined
                      }
                      replyTo={im.replyTo}
                      replyInThread={im.replyInThread}
                      onSetReplyTo={im.setReplyTo}
                      onSetReplyInThread={im.setReplyInThread}
                      members={im.members}
                      membersTotal={im.membersTotal}
                      membersLoading={im.membersLoading}
                      membersTruncated={im.membersTruncated}
                      membersTruncatedNotice={im.membersTruncatedNotice}
                      ensureMembersLoaded={im.ensureMembersLoaded}
                      requestAvatars={im.requestAvatars}
                      onSendMessage={im.sendMessage}
                      onCreateTopic={im.createTopic}
                      onDraftPreviewsChange={setDraftPreviews}
                        sharedDraftsRef={sharedDraftsRef}
                        sendKeyMode={sendKeyMode}
                      />
                    </>
                  )}
                </>
              )}
            </section>
          ) : null}

          {showDrawer && !singlePane && !drawerOverlay ? (
            <ImResizeHandle
              edge="left"
              value={effDrawerW}
              min={IM_DRAWER_WIDTH_MIN}
              max={maxAvailDrawerW}
              defaultValue={IM_DRAWER_WIDTH_DEFAULT}
              label="拖动调整右侧抽屉宽度（双击恢复默认）"
              testId="im-drawer-resize-handle"
              onDraggingChange={setResizingPane}
              onChange={setDrawerWidth}
              onCommit={(w) => {
                setDrawerWidth(w);
                saveImPaneWidth(IM_DRAWER_WIDTH_STORAGE_KEY, w);
              }}
            />
          ) : null}

          {/* 中屏覆盖遮罩 */}
          {showDrawer && drawerOverlay ? (
            <div
              className="im-drawer-scrim"
              onClick={
                showSearchDrawer
                  ? closeChatSearchDrawer
                  : showMembersDrawer
                    ? closeMembersDrawer
                    : im.closeTopicDrawer
              }
              aria-hidden="true"
            />
          ) : null}

          {/* 群成员右侧抽屉（真人/机器人分组、群主标、筛选与点击看资料卡） */}
          {showMembersDrawer ? (
            <ImMembersDrawer
              chatTitle={activeChatTitle}
              cacheScope={im.cacheScope}
              desktop={desktop}
              singlePane={singlePane}
              drawerOverlay={drawerOverlay}
              members={im.members}
              total={im.membersTotal ?? im.selectedChat?.memberCount}
              humanCount={im.membersHumanCount ?? im.selectedChat?.humanCount}
              botCount={im.membersBotCount ?? im.selectedChat?.botCount}
              ownerId={im.chatInfo?.ownerId}
              loading={im.membersLoading}
              truncated={im.membersTruncated}
              truncatedNotice={im.membersTruncatedNotice}
              onRefresh={() => {
                if (im.selectedChatId) void im.ensureMembersLoaded(im.selectedChatId);
              }}
              onRequestAvatars={im.requestAvatars}
              onPickMember={handleOpenProfileFromMember}
              onClose={closeMembersDrawer}
            />
          ) : null}

          {/* 当前会话内 5 页签搜索与群资源右侧抽屉（消息筛选 + 文件/媒体/文档/链接） */}
          {showSearchDrawer ? (
            <ImSearchDrawer
              chatId={im.selectedChatId}
              chatTitle={activeChatTitle}
              selectedChat={im.selectedChat}
              cacheScope={im.cacheScope}
              desktop={desktop}
              singlePane={singlePane}
              drawerOverlay={drawerOverlay}
              canSearchRemoteMessages={canSearchRemoteMessages}
              canSearchFilters={canSearchFilters}
              canChatResources={canChatResources}
              canSeeImages={canSeeImages}
              chatSearchQuery={im.chatSearchQuery}
              setChatSearchQuery={im.setChatSearchQuery}
              clearChatSearch={im.clearChatSearch}
              triggerChatSearch={im.triggerChatSearch}
              chatSearchFilters={im.chatSearchFilters}
              setChatSearchFilters={im.setChatSearchFilters}
              chatSearchLoading={im.chatSearchLoading}
              chatSearchResults={im.chatSearchResults}
              chatSearchError={im.chatSearchError}
              chatSearchIndexNotice={im.chatSearchIndexNotice}
              chatSearchRemoteIncluded={im.chatSearchRemoteIncluded}
              members={im.members}
              membersLoading={im.membersLoading}
              ensureMembersLoaded={im.ensureMembersLoaded}
              fetchChatResources={im.fetchChatResources}
              fetchMedia={im.fetchMedia}
              onJumpHit={(hit) => {
                void im.openMessageContext(im.selectedChatId, {
                  ...hit,
                  chatHint: im.selectedChat ?? undefined,
                });
              }}
              onClose={closeChatSearchDrawer}
              inputRef={chatSearchInputRef}
            />
          ) : null}

          {/* 统一话题详情抽屉：话题群与普通群话题串共用 */}
          {showTopicDrawer && im.drawerThread ? (
            <aside
              className={`im-topic-drawer${singlePane ? ' is-full' : drawerOverlay ? ' is-overlay' : ''}`}
              aria-label="话题详情"
              data-testid="im-topic-drawer"
            >
              <header className="im-drawer-hdr">
                <div className="im-drawer-hdr-l">
                  {singlePane ? (
                    <button
                      type="button"
                      className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                      aria-label="返回话题列表"
                      data-testid="im-drawer-back"
                      onClick={im.closeTopicDrawer}
                    >
                      <ArrowLeft aria-hidden="true" />
                    </button>
                  ) : null}
                  <h3 className="im-drawer-title">话题</h3>
                  {im.drawerThread.isNormalGroupThread ? (
                    <span className="im-drawer-sub">
                      {im.selectedChat?.chatType === 'dm' ? '单聊话题串' : '普通群话题串'}
                    </span>
                  ) : null}
                </div>
                <div className="im-drawer-hdr-r">
                  {im.canAiAssist ? (
                    <button
                      type="button"
                      className={`${desktop ? 'im-ico-btn' : 'im-m-ico'}${drawerAiSummary ? ' is-active' : ''}`}
                      aria-label="AI 摘要本话题"
                      title="AI 摘要本话题（只读）"
                      data-testid="im-drawer-ai-summary-btn"
                      onClick={() => {
                        if (drawerAiSummary && drawerAiSummary.status !== 'loading') setDrawerAiSummary(null);
                        else void runDrawerThreadSummary();
                      }}
                    >
                      <Sparkles aria-hidden="true" />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                    aria-label="刷新话题回复"
                    title="刷新话题回复"
                    disabled={im.drawerLoading}
                    onClick={() => void im.refreshDrawer()}
                  >
                    <RefreshCw className={im.drawerLoading ? 'im-spin' : undefined} aria-hidden="true" />
                  </button>
                  {!singlePane ? (
                    <button
                      type="button"
                      className="im-ico-btn"
                      aria-label="关闭话题详情"
                      data-testid="im-drawer-close"
                      onClick={im.closeTopicDrawer}
                    >
                      <X aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              </header>

              {/* 手机端全屏抽屉离线/同步条流内贴顶挂点 */}
              <div ref={drawerOfflineSlotRef} className="im-offline-slot" data-testid="im-drawer-offline-slot" />

              {drawerAiSummary ? (
                <ImAiSummaryCard
                  state={drawerAiSummary}
                  title="话题 AI 摘要"
                  onRefresh={() => void runDrawerThreadSummary()}
                  onCancel={() => {
                    drawerAiAbortRef.current?.abort();
                    setDrawerAiSummary(null);
                  }}
                  onClose={() => setDrawerAiSummary(null)}
                  onSendToButler={(txt) => {
                    sendDraftToButler(`【${activeChatTitle} · 讨论要点】\n${txt}`);
                  }}
                />
              ) : null}

              <div
                ref={drawerFeedRef}
                className="im-drawer-feed"
                data-testid="im-drawer-feed"
                onScroll={onDrawerScroll}
              >
                <div className="im-drawer-root">
                  <div className="im-drawer-root-hd">
                    <ImAvatar
                      scope={im.cacheScope}
                      avatarKey={im.drawerThread.rootMessage.sender.avatarKey}
                      fallback={Array.from(im.drawerThread.rootMessage.sender.name || '?')[0] ?? '?'}
                      tone={avatarToneIndex(im.drawerThread.rootMessage.sender.id || im.drawerThread.rootMessage.sender.name)}
                      size="sm"
                    />
                    <div className="im-drawer-root-meta">
                      <span className="im-msg-sender">{im.drawerThread.rootMessage.sender.name}</span>
                      {formatImClock(im.drawerThread.rootMessage.createdAt) ? (
                        <span className="im-time-tag short">
                          {formatImClock(im.drawerThread.rootMessage.createdAt)}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  {im.drawerThread.topicTitle ? (
                    <h4 className="im-topic-title">{cleanImPreviewText(im.drawerThread.topicTitle)}</h4>
                  ) : null}
                  <div className="im-topic-body">
                    {renderMessageRichBody(im.drawerThread.rootMessage, {
                      omitTitle: im.drawerThread.topicTitle,
                      inDrawer: true,
                    })}
                  </div>
                </div>

                <div className="im-drawer-div">
                  <span>{im.drawerReplyCount > 0 ? `${im.drawerReplyCount} 条话题回复` : '还没有回复'}</span>
                </div>

                {im.drawerLoading && im.drawerReplyCount > im.drawerMessages.length ? (
                  <div className="im-drawer-sync" role="status">
                    <Loader2 className="im-spin" aria-hidden="true" />
                    <span>正在补齐更早 {im.drawerReplyCount - im.drawerMessages.length} 条回复…</span>
                  </div>
                ) : im.drawerLoading && im.drawerMessages.length === 0 ? (
                  <div className="im-drawer-sync" role="status">
                    <Loader2 className="im-spin" aria-hidden="true" />
                    <span>正在加载回复…</span>
                  </div>
                ) : null}

                {im.drawerError ? (
                  <div className="im-inline-err" role="alert">
                    <span>{im.drawerError}</span>
                    <button type="button" className="im-send-act" onClick={() => void im.refreshDrawer()}>
                      <RefreshCw aria-hidden="true" />
                      <span>重试</span>
                    </button>
                  </div>
                ) : null}

                {im.drawerHasMore ? (
                  <div className="im-older-wrap">
                    <button
                      type="button"
                      className="im-older-btn"
                      disabled={im.drawerLoadingOlder}
                      data-testid="im-drawer-load-older"
                      onClick={() => {
                        const el: HTMLDivElement | null = drawerFeedRef.current;
                        if (el) drawerScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                        void im.loadOlderDrawerMessages();
                      }}
                    >
                      {im.drawerLoadingOlder ? '正在加载更早回复…' : '加载更早回复'}
                    </button>
                  </div>
                ) : null}

                {im.drawerMessages.map((rm: ImMessage) => {
                  const rWhen: string = formatImClock(rm.createdAt);
                  return (
                    <article
                      key={rm.msgId}
                      className="im-drawer-reply"
                      data-testid="im-drawer-reply"
                      data-msg-id={rm.msgId}
                      data-local-status={rm.localStatus || undefined}
                    >
                      <ImAvatar
                        scope={im.cacheScope}
                        avatarKey={rm.sender.avatarKey}
                        fallback={Array.from(rm.sender.name || '?')[0] ?? '?'}
                        tone={avatarToneIndex(rm.sender.id || rm.sender.name)}
                        size="sm"
                      />
                      <div className="im-drawer-reply-body">
                        <div className="im-msg-who">
                          <span className="im-msg-sender">{rm.sender.name}</span>
                          {rm.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
                          {rWhen ? <span className="im-time-tag short">{rWhen}</span> : null}
                        </div>
                        {renderMessageRichBody(rm, { inDrawer: true })}
                        {!rm.deleted && rm.coveyTopic ? (
                          <div className="im-covey-topic-row">
                            <ImCoveyTopicBadge topic={rm.coveyTopic} onOpen={handleOpenCoveyTopic} />
                          </div>
                        ) : null}
                        {rm.localStatus ? (
                          <div
                            className={`im-send-state is-${rm.localStatus}`}
                            data-testid={`im-drawer-send-state-${rm.localStatus}`}
                            role={rm.localStatus === 'uncertain' || rm.localStatus === 'not_sent' ? 'alert' : 'status'}
                          >
                            {rm.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
                            {rm.localStatus === 'uncertain' || rm.localStatus === 'not_sent' ? (
                              <AlertTriangle aria-hidden="true" />
                            ) : null}
                            <span>{rm.statusNote}</span>
                            {rm.localStatus === 'not_sent' ? (
                              <>
                                <button
                                  type="button"
                                  className="im-send-act"
                                  onClick={() => void im.retryFailedDrawerMessage(rm.msgId)}
                                >
                                  <RotateCcw aria-hidden="true" />
                                  <span>重试</span>
                                </button>
                                <button
                                  type="button"
                                  className="im-send-act"
                                  onClick={() => im.dismissLocalDrawerMessage(rm.msgId)}
                                >
                                  <Trash2 aria-hidden="true" />
                                  <span>删除</span>
                                </button>
                              </>
                            ) : null}
                            {rm.localStatus === 'uncertain' ? (
                              <button
                                type="button"
                                className="im-send-act"
                                onClick={() => void im.refreshDrawer()}
                              >
                                <RefreshCw aria-hidden="true" />
                                <span>刷新核对</span>
                              </button>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    </article>
                  );
                })}
              </div>

              <div className="im-drawer-foot">
                {!canSend || !canReply ? (
                  <div className="im-readonly-dock">
                    <span>这里只能看回复</span>
                  </div>
                ) : (
                  <div className="im-composer-card im-drawer-composer">
                    {drawerMentionOpen ? (
                      <div className="im-mention-pop" role="listbox" aria-label="选择要提醒的群成员" data-testid="im-drawer-mention-pop">
                        <div className="im-mention-hd">
                          <span>提醒群成员</span>
                          <button type="button" className="im-ico-btn" aria-label="关闭成员列表" onClick={closeDrawerMention}>
                            <X aria-hidden="true" />
                          </button>
                        </div>
                        <div className="im-mention-list">
                          {im.membersLoading && drawerFilteredMembers.length === 0 ? (
                            <p className="im-list-hint">正在加载群成员…</p>
                          ) : drawerFilteredMembers.length === 0 ? (
                            <p className="im-list-hint">没有匹配的群成员</p>
                          ) : (
                            drawerFilteredMembers.map((mem: ImMember, idx: number) => (
                              <button
                                key={mem.id}
                                type="button"
                                role="option"
                                aria-selected={idx === drawerMentionIdx}
                                className={`im-mention-row${idx === drawerMentionIdx ? ' active' : ''}`}
                                data-testid={`im-drawer-mention-opt-${mem.id}`}
                                onMouseEnter={() => setDrawerMentionIdx(idx)}
                                onMouseDown={(e) => {
                                  e.preventDefault();
                                  pickDrawerMember(mem);
                                }}
                              >
                                {mem.isAll ? (
                                  <span className="im-mention-av is-all" aria-hidden="true">@</span>
                                ) : (
                                  <ImAvatar
                                    scope={im.cacheScope}
                                    avatarKey={mem.avatarKey}
                                    fallback={Array.from(mem.name || '?')[0] ?? '?'}
                                    tone={avatarToneIndex(mem.id || mem.name)}
                                    size="xs"
                                    extra="im-mention-real-av"
                                  />
                                )}
                                <div className="im-mention-meta">
                                  <span className="im-mention-name">{mem.name}</span>
                                  {mem.subtitle ? <span className="im-mention-sub">{mem.subtitle}</span> : null}
                                </div>
                              </button>
                            ))
                          )}
                        </div>
                      </div>
                    ) : null}

                    {drawerMentions.length > 0 ? (
                      <div className="im-mention-tags" data-testid="im-drawer-mention-tags">
                        {drawerMentions.map((mt: PluginImMention) => (
                          <span key={mt.id} className="im-m-pill short">
                            <span>@{mt.name}</span>
                            <button
                              type="button"
                              aria-label={`移除提醒 ${mt.name}`}
                              onClick={() => setDrawerMentions((prev) => prev.filter((x) => x.id !== mt.id))}
                            >
                              <X aria-hidden="true" />
                            </button>
                          </span>
                        ))}
                      </div>
                    ) : null}

                    {drawerAtts.items.length > 0 ? (
                      <div className="im-draft-atts">
                        {drawerAtts.items.map((a: Attachment) => {
                          const imgIdx = a.image && a.thumb ? drawerImageAtts.findIndex((x) => x.key === a.key) : -1;
                          return (
                            <div key={a.key} className={`im-draft-att is-${a.phase}`}>
                              {a.image && a.thumb ? (
                                <button
                                  type="button"
                                  className="im-draft-thumb-btn"
                                  aria-label={`预览图片 ${a.name}`}
                                  onClick={() => {
                                    if (imgIdx >= 0) setDrawerPreviewIdx(imgIdx);
                                  }}
                                >
                                  <img src={a.thumb} alt={a.name} className="im-draft-thumb" />
                                </button>
                              ) : (
                                <span className="im-draft-ico" aria-hidden="true">
                                  {a.image ? <ImageIcon /> : <FileText />}
                                </span>
                              )}
                              <div className="im-draft-info">
                                <span className="im-draft-name">{a.name}</span>
                                <span className="im-draft-meta">
                                  {a.phase === 'uploading'
                                    ? `上传中 ${Math.round(a.progress * 100)}%`
                                    : a.phase === 'failed'
                                      ? a.error || '上传失败'
                                      : formatAttachmentSize(a.size)}
                                </span>
                              </div>
                              <button
                                type="button"
                                className="im-draft-act"
                                aria-label={`移除附件 ${a.name}`}
                                onClick={() => drawerAtts.remove(a.key)}
                              >
                                <X aria-hidden="true" />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    ) : null}

                    <textarea
                      ref={drawerTaRef}
                      className="im-composer-ta"
                      rows={1}
                      value={drawerText}
                      disabled={!canSendText}
                      placeholder={canSendText ? (canMentions ? '回复话题…（输入 @ 提醒成员）' : '回复话题…') : '可添加图片或文件回复…'}
                      aria-label="回复话题内容"
                      data-testid="im-drawer-input"
                      onCompositionStart={() => { drawerComposingRef.current = true; }}
                      onCompositionEnd={() => { drawerComposingRef.current = false; }}
                      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
                        const nextVal = e.target.value;
                        const pos = e.target.selectionStart ?? nextVal.length;
                        setDrawerText(nextVal);
                        if (canMentions && im.selectedChatId) {
                          const trig = detectAtTrigger(nextVal, pos);
                          setDrawerMentionTrigger(trig);
                          if (trig) {
                            setDrawerMentionForceOpen(false);
                            void im.ensureMembersLoaded(im.selectedChatId);
                          } else {
                            setDrawerMentionForceOpen(false);
                          }
                        }
                      }}
                      onKeyDown={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
                        if (e.nativeEvent.isComposing || drawerComposingRef.current || e.keyCode === 229) return;
                        if (drawerMentionOpen) {
                          if (e.key === 'ArrowDown' && drawerFilteredMembers.length > 0) {
                            e.preventDefault();
                            setDrawerMentionIdx((i: number) => (i + 1) % drawerFilteredMembers.length);
                            return;
                          }
                          if (e.key === 'ArrowUp' && drawerFilteredMembers.length > 0) {
                            e.preventDefault();
                            setDrawerMentionIdx((i: number) => (i - 1 + drawerFilteredMembers.length) % drawerFilteredMembers.length);
                            return;
                          }
                          if (e.key === 'Enter' && drawerFilteredMembers.length > 0) {
                            e.preventDefault();
                            const picked = drawerFilteredMembers[Math.min(drawerMentionIdx, drawerFilteredMembers.length - 1)];
                            if (picked) pickDrawerMember(picked);
                            return;
                          }
                          if (e.key === 'Escape') {
                            e.preventDefault();
                            closeDrawerMention();
                            return;
                          }
                        }
                        if (desktop && shouldImComposerSend(e, sendKeyMode)) {
                          e.preventDefault();
                          handleDrawerSend();
                        }
                      }}
                      onPaste={(e: React.ClipboardEvent<HTMLTextAreaElement>) => {
                        if (!canSendImage && !canSendFile) return;
                        const files: File[] = [];
                        for (const item of Array.from(e.clipboardData?.items ?? [])) {
                          if (item.kind === 'file') {
                            const f = item.getAsFile();
                            if (f) files.push(f);
                          }
                        }
                        if (!files.length) return;
                        e.preventDefault();
                        void enqueueDrawerFiles(files);
                      }}
                    />

                    {canSendImage ? (
                      <input
                        ref={drawerImgInputRef}
                        type="file"
                        accept="image/*"
                        multiple
                        className="im-hidden-input"
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          if (e.target.files?.length) void enqueueDrawerFiles(e.target.files);
                          e.target.value = '';
                        }}
                      />
                    ) : null}
                    {canSendFile ? (
                      <input
                        ref={drawerFileInputRef}
                        type="file"
                        multiple
                        className="im-hidden-input"
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          if (e.target.files?.length) void enqueueDrawerFiles(e.target.files);
                          e.target.value = '';
                        }}
                      />
                    ) : null}

                    <div className="im-composer-bar">
                      <div className="im-composer-tools">
                        {canMentions ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="提醒群成员"
                            title="提醒群成员"
                            data-testid="im-drawer-tool-mention"
                            onClick={openDrawerMention}
                          >
                            <AtSign aria-hidden="true" />
                          </button>
                        ) : null}
                        {canSendImage ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="添加图片"
                            onClick={() => drawerImgInputRef.current?.click()}
                          >
                            <ImageIcon aria-hidden="true" />
                          </button>
                        ) : null}
                        {canSendFile ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="添加文件"
                            onClick={() => drawerFileInputRef.current?.click()}
                          >
                            <Paperclip aria-hidden="true" />
                          </button>
                        ) : null}
                        {canSendMarkdown && canSendText ? (
                          <button
                            type="button"
                            className={`${desktop ? 'im-tool-btn is-ico' : 'im-m-ico'} im-md-btn${drawerMarkdown ? ' is-active' : ''}`}
                            aria-label="切换 Markdown 回复"
                            aria-pressed={drawerMarkdown}
                            title={drawerMarkdown ? 'Markdown 格式已开启（点击切回纯文本）' : '切换为 Markdown 格式回复'}
                            data-testid="im-drawer-md-toggle"
                            onClick={() => setDrawerMarkdown((v) => !v)}
                          >
                            <span className="im-md-glyph" aria-hidden="true">Aa</span>
                          </button>
                        ) : null}
                        {im.drawerThread.isNormalGroupThread ? (
                          <label className="im-sync-chat-chk short">
                            <input
                              type="checkbox"
                              checked={drawerSyncToChat}
                              data-testid="im-drawer-sync-chat"
                              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setDrawerSyncToChat(e.target.checked)}
                            />
                            <span>同步到群</span>
                          </label>
                        ) : (
                          <span className="im-drawer-hint short" data-testid="im-drawer-hint">仅回话题</span>
                        )}
                      </div>
                      <button
                        type="button"
                        className="im-send-btn"
                        disabled={!canDrawerSubmitNow}
                        aria-label="发送话题回复"
                        data-testid="im-drawer-send-btn"
                        onClick={handleDrawerSend}
                      >
                        <Send aria-hidden="true" />
                        <span>{!drawerAtts.ready ? '上传中…' : '回复'}</span>
                      </button>
                    </div>
                    {drawerPreviewIdx !== null && drawerImageAtts[drawerPreviewIdx] ? (
                      <DraftLightbox
                        items={drawerImageAtts}
                        at={drawerPreviewIdx}
                        onAt={(i: number) => setDrawerPreviewIdx(i)}
                        onClose={() => setDrawerPreviewIdx(null)}
                      />
                    ) : null}
                  </div>
                )}
              </div>
            </aside>
          ) : null}
        </div>
      ) : null}

      {mergeForwardFrame && canMergeForwardDetail ? (
        <ImMergeForwardModal
          initialFrame={mergeForwardFrame}
          cacheScope={im.cacheScope}
          singlePane={singlePane}
          openExternalLabel={app.openExternalLabel}
          activeOpenUrl={activeOpenUrl}
          fetchMergeForward={im.fetchMergeForward}
          formatClock={formatImClock}
          renderChildMessage={(child, onOpenNested) =>
            renderMessageRichBody(child, {
              onOpenForward:
                child.summaryCard?.variant === 'forward' ? () => onOpenNested(child) : undefined,
            })
          }
          onClose={() => setMergeForwardFrame(null)}
        />
      ) : null}

      {readDetailMsg && canMessageReadState && im.selectedChatId ? (
        <ImReadStateModal
          chatId={im.selectedChatId}
          message={readDetailMsg}
          cacheScope={im.cacheScope}
          singlePane={singlePane}
          fetchDetail={im.fetchReadStateDetail}
          onClose={() => setReadDetailMsg(null)}
        />
      ) : null}

      {forwardModal && canForwardMessage && im.selectedChatId ? (
        <ImForwardModal
          sourceChatId={im.selectedChatId}
          sourceChatTitle={activeChatTitle}
          messages={forwardModal.messages}
          initialMode={forwardModal.initialMode}
          chats={im.chats}
          pinned={im.pinned}
          cacheScope={im.cacheScope}
          singlePane={singlePane}
          searchTargets={im.searchForwardTargets}
          onSubmit={im.forwardMessages}
          onSuccess={(summary, opts) => {
            setForwardModal(null);
            setSelectMode(false);
            setSelectedMsgIds([]);
            if (opts?.partial) toast.warning(summary);
            else toast.success(summary);
          }}
          onClose={() => setForwardModal(null)}
        />
      ) : null}

      {recallTarget && canRecallOwn && im.selectedChatId ? (
        <ImRecallConfirmModal
          message={recallTarget}
          openUrl={recallTarget.openUrl || activeOpenUrl}
          openExternalLabel={app.openExternalLabel}
          onConfirm={async () => {
            const res = await im.recallMessage(im.selectedChatId, recallTarget);
            if (res.ok) toast.success('消息已撤回');
            return res;
          }}
          onRefresh={handleRefreshActive}
          onClose={() => setRecallTarget(null)}
        />
      ) : null}

      {profileTarget ? (
        <ImUserProfilePopover
          target={profileTarget}
          chatId={im.selectedChatId || undefined}
          cacheScope={im.cacheScope}
          singlePane={singlePane}
          canUserProfile={canUserProfile}
          canOpenDm={canOpenDm}
          fetchProfile={im.fetchUserProfile}
          onOpenDm={handleOpenDmFromProfile}
          onClose={() => setProfileTarget(null)}
        />
      ) : null}

      {chatCtxMenu && canChatContextMenu ? (
        <ImChatContextMenu
          state={chatCtxMenu}
          canPin={canSetChatPin}
          canMute={canSetChatMute}
          busy={im.chatStateBusy}
          onTogglePin={(chat, nextPinned) => void handleTogglePinChat(chat, nextPinned)}
          onToggleMute={(chat, nextMuted) => void handleToggleMuteChat(chat, nextMuted)}
          onClose={() => setChatCtxMenu(null)}
        />
      ) : null}

      {gallery && galleryLightboxItems.length > 0 ? (
        <Lightbox
          items={galleryLightboxItems}
          at={gallery.at}
          onAt={(i: number) => setGallery((g) => (g ? { ...g, at: i } : null))}
          onClose={() => setGallery(null)}
          onLocateMessage={(msgId: string) => {
            setGallery(null);
            jumpToMessage(msgId);
          }}
          onExpireImage={handleLightboxExpire}
          onRetryFull={handleLightboxRetryFull}
        />
      ) : null}
    </div>
  );
};
