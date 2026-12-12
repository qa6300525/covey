/**
 * 通用 im_chat 聊天客户端纯逻辑（零 React/DOM 依赖，单测见 web/scripts/im-chat.test.mjs）：
 * - 外边界一次校验并归一化 8 个 im_* RPC 回包与三态发信回执；
 * - 幂等 client_msg_id 生成（cvm_ + 24 位随机十六进制）；
 * - 5 分钟按群成员缓存判断、@ 触发解析/插词/高亮切分与未使用 mention 清理；
 * - 会话行（头像、未读、免打扰、@ 我、最后一条和发送人）、置顶和文件夹行（数据约定 v86）；
 * - 消息流去重合并、按发出时间从旧到新稳定排序与本地发送态对账（本页刚发的临时气泡在服务端真消息回来时合并掉）；
 * - 按会话的内存缓存：切回会话先显示上次内容，后台静默拉最新一页再合并；
 * - 活跃 3 秒 / 脏提示 12 秒 / 列表 10 秒 / 切走或后台 0 QPS 轮询策略；
 * - 转给管家 / 开新话题草稿格式化（仅预填草稿，绝不自动发送）。
 */
import type {
  ImAssistMessage,
  ImAssistPayload,
  ImAssistResult,
  ImCardWire,
  ImChatResourceWire,
  ImSummaryCardWire,
  PluginImAttachmentType,
  PluginImChatFilter,
  PluginImMention,
  PluginImResourceKind,
  PluginImSendFormat,
  PluginImSendResult,
  PluginImTarget,
  PluginOpPayload,
  PluginWorkbenchBadge,
  PluginWorkbenchBadgeTone,
  PluginWorkbenchRpcResult,
  SayFile,
  SettingsProxyContact,
  SettingsProxyHeldReply,
  SettingsProxyPage,
  SnapshotTopic,
} from '@shared/api.interface';
import {
  INLINE_MEDIA_MAX_BYTES,
  PLUGIN_IM_ATTACHMENT_TYPES,
  PLUGIN_IM_REACTION_USERS_MAX,
  PLUGIN_IM_SEARCH_SENDERS_MAX,
  PLUGIN_IM_WINDOW_MAX_SECONDS,
} from '@shared/api.interface';
import { dayKey, shortWhen } from './format';
import { collectBoardDrafts, type BoardDraftEntry } from './ownerSend';
import { safeHttpsUrl } from './plugins';

export type ImChatFilter = PluginImChatFilter;

export const IM_MSG_POLL_ACTIVE_MS = 3_000;
export const IM_MSG_POLL_DIRTY_BACKOFF_MS = 12_000;
export const IM_CHAT_LIST_POLL_MS = 10_000;
export const IM_CHAT_LIST_POLL_LONGPOLL_MS = 45_000;
export const IM_MEMBER_VISIBLE_AVATARS = 12;
export const IM_DIRTY_DEBOUNCE_MS = 250;
export const IM_MUTED_DIRTY_MERGE_MS = 2_500;
export const IM_LIST_REFRESH_WINDOW_MS = 5_000;
export const IM_LIST_REFRESH_MAX_PER_WINDOW = 2;
export const IM_MEDIA_MAP_TTL_MS = 7 * 24 * 60 * 60 * 1000;
export const IM_IDLE_PREFETCH_LIMIT = 10;
export const IM_PREFETCH_WINDOW_MS = 10 * 60 * 1000;
export const IM_PREFETCH_WINDOW_CAP = 20;
export const IM_PREFETCH_CHAT_COOLDOWN_MS = 3 * 60 * 1000;
export const IM_MEDIA_PRIO = {
  BG: 0,
  NEAR: 1,
  VIEWPORT: 2,
  LIGHTBOX: 3,
} as const;
export type ImMediaPriority = (typeof IM_MEDIA_PRIO)[keyof typeof IM_MEDIA_PRIO];
export type ImMediaVariant = 'thumb' | 'full';
/** 数据约定达到此版本后，im_media 显式携带 variant 与 stale_image_id；低于此版本或未知时省略以兼容旧宿主 */
export const IM_MEDIA_VARIANT_CONTRACT_FROM = 91;

export function supportsImMediaVariant(contract: number | undefined): boolean {
  return typeof contract === 'number' && Number.isFinite(contract) && contract >= IM_MEDIA_VARIANT_CONTRACT_FROM;
}

export function buildImMediaPayload(params: {
  pluginId: string;
  entryId: string;
  chatId: string;
  msgId: string;
  resourceKey: string;
  kind: 'image' | 'sticker';
  variant: ImMediaVariant;
  staleImageId?: string;
  contract: number | undefined;
  variantUnsupported?: boolean;
}): PluginOpPayload {
  const allowV91: boolean = !params.variantUnsupported && supportsImMediaVariant(params.contract);
  const staleId: string = params.staleImageId?.trim() ?? '';
  return {
    action: 'im_media',
    plugin_id: params.pluginId,
    entry_id: params.entryId,
    chat_id: params.chatId,
    msg_id: params.msgId,
    resource_key: params.resourceKey,
    kind: params.kind,
    ...(allowV91 ? { variant: params.variant } : {}),
    ...(allowV91 && staleId ? { stale_image_id: staleId } : {}),
  };
}
const IM_IMAGE_ID_RE = /^[0-9a-f]{16,64}$/u;
function asImageId(v: unknown): string | undefined {
  const s = typeof v === 'string' ? v.trim() : '';
  return IM_IMAGE_ID_RE.test(s) ? s : undefined;
}
export const IM_SEARCH_LOCAL_DEBOUNCE_MS = 0;
export const IM_SEARCH_PLUGIN_DEBOUNCE_MS = 120;
export const IM_SEARCH_REMOTE_DEBOUNCE_MS = 350;
export const IM_SEARCH_DEBOUNCE_MS = IM_SEARCH_PLUGIN_DEBOUNCE_MS;
export const IM_MEMBER_CACHE_TTL_MS = 5 * 60 * 1000;
export const IM_MERGE_WINDOW_SEC = 300;
export const IM_EMOJI_KEYS_MAX = 64;
export const IM_READ_STATE_MSGS_MAX = 50;
export const IM_FORWARD_MSGS_MAX = 50;
export const IM_FORWARD_TARGETS_MAX = 10;
export const IM_FORWARD_COMMENT_MAX_CHARS = 1000;
export const IM_EDIT_TEXT_MAX_BYTES = 12 * 1024;
export const IM_BARE_IMAGE_MAX_W = 350;
export const IM_BARE_IMAGE_MAX_H = 320;
export const IM_BARE_IMAGE_MIN_W = 80;
export const IM_BARE_IMAGE_MIN_H = 64;
export const IM_BARE_IMAGE_FALLBACK_W = 240;
export const IM_BARE_IMAGE_FALLBACK_H = 180;
export const IM_SEARCH_CHAT_PREVIEW_LIMIT = 5;

export const CLIENT_MSG_ID_RE = /^cvm_[0-9a-f]{24}$/u;

export type ImCardTone =
  | 'default'
  | 'blue'
  | 'cyan'
  | 'green'
  | 'yellow'
  | 'orange'
  | 'red'
  | 'pink'
  | 'purple'
  | 'indigo'
  | 'grey';

export type ImCardTextSize = 'xs' | 'sm' | 'md' | 'lg';
export type ImCardSpacing = 'none' | 'tight' | 'normal';
export type ImCardImageFit = 'cover' | 'contain';
export type ImCardPanelIconPosition = 'left' | 'right' | 'inline';
export type ImCardColumnsWrap = 'never' | 'narrow';
export type ImCardActionStyle = 'default' | 'primary' | 'danger' | 'text' | 'primary_text' | 'danger_text';
export type ImCardActionSize = 'xs' | 'sm' | 'md';
export type ImCardDensity = 'compact' | 'normal';

const CARD_TONES = new Set<string>([
  'default',
  'blue',
  'cyan',
  'green',
  'yellow',
  'orange',
  'red',
  'pink',
  'purple',
  'indigo',
  'grey',
]);

export interface ImCardTag {
  text: string;
  tone?: ImCardTone;
  solid?: boolean;
}

export interface ImCardHeader {
  title: string;
  subtitle?: string;
  tone?: ImCardTone;
  tags?: ImCardTag[];
  openUrl?: string | null;
}

export interface ImCardField {
  markdown: string;
  short?: boolean;
}

export type ImCardColumnWidth = 'auto' | 'weighted' | number;
export type ImCardColumnAlign = 'left' | 'center' | 'right';
export type ImCardColumnValign = 'top' | 'center' | 'bottom';

export interface ImCardColumn {
  weight?: number;
  width?: ImCardColumnWidth;
  align?: ImCardColumnAlign;
  valign?: ImCardColumnValign;
  tone?: ImCardTone;
  padding?: ImCardSpacing;
  blocks: ImCardBlock[];
}

export interface ImCardTable {
  columns: string[];
  rows: string[][];
  pageSize?: number;
}

export interface ImCardAction {
  kind: 'button' | 'select' | 'input' | 'picker';
  label: string;
  style?: ImCardActionStyle;
  size?: ImCardActionSize;
  width?: 'auto' | 'fill';
  url?: string | null;
  disabled?: boolean;
  placeholder?: string;
  multiline?: boolean;
}

export type ImCardBlock =
  | { type: 'markdown'; content: string; size?: ImCardTextSize }
  | { type: 'rich'; blocks: ImRichBlock[]; size?: ImCardTextSize }
  | { type: 'divider'; spacing?: 'tight' | 'normal' }
  | { type: 'fields'; items: ImCardField[] }
  | { type: 'columns'; columns: ImCardColumn[]; gap?: ImCardSpacing; wrap?: ImCardColumnsWrap; tone?: ImCardTone }
  | {
      type: 'panel';
      title: string;
      expanded?: boolean;
      blocks: ImCardBlock[];
      borderless?: boolean;
      iconPosition?: ImCardPanelIconPosition;
      titleSize?: ImCardTextSize;
      titleTone?: ImCardTone;
    }
  | { type: 'table'; table: ImCardTable }
  | {
      type: 'image';
      resourceKey?: string;
      alt?: string;
      aspectRatio?: number;
      knownImageId?: string;
      width?: number;
      height?: number;
      fit?: ImCardImageFit;
      radius?: number | 'full';
      compact?: boolean;
      preview?: boolean;
      naturalWidth?: number;
      naturalHeight?: number;
    }
  | { type: 'file'; resourceKey?: string; name: string; sizeBytes?: number; summary?: string }
  | { type: 'note'; content: string }
  | { type: 'tags'; items: ImCardTag[] }
  | { type: 'actions'; items: ImCardAction[] }
  | {
      type: 'container';
      tone?: ImCardTone;
      blocks: ImCardBlock[];
      border?: boolean;
      solid?: boolean;
      padding?: ImCardSpacing;
      radius?: number;
      width?: 'auto' | 'fill';
      height?: number;
      url?: string;
    }
  | { type: 'unsupported'; label: string };

export interface ImCard {
  header?: ImCardHeader;
  blocks: ImCardBlock[];
  truncated?: boolean;
  streaming?: boolean;
  needsSourceApp?: boolean;
  density?: ImCardDensity;
  headerUrl?: string | null;
}

export interface ImSummaryCard {
  variant: 'link' | 'doc' | 'share_chat' | 'share_user' | 'forward';
  title: string;
  subtitle?: string;
  url?: string | null;
  count?: number;
  previews?: Array<{ sender: string; text: string }>;
  docType?: string;
  iconKey?: string;
  coverKey?: string;
  knownIconId?: string;
  knownCoverId?: string;
}

export interface ImReaction {
  key: string;
  emoji: string;
  label: string;
  count: number;
  isSelf?: boolean;
  users?: string[];
  knownImageId?: string;
}

export type ImRichTextMark = 'bold' | 'italic' | 'underline' | 'strikethrough' | 'code';

export type ImRichSpan =
  | { type: 'text'; text: string; marks?: ImRichTextMark[]; tone?: ImCardTone }
  | { type: 'tag'; text: string; tone?: ImCardTone; solid?: boolean }
  | { type: 'at'; id: string; name: string; isAll?: boolean; isSelf?: boolean }
  | { type: 'link'; text: string; href: string; docTitle?: string; docType?: string }
  | { type: 'emotion'; key: string; emoji: string; label: string; knownImageId?: string };

export type ImRichBlock =
  | { type: 'paragraph'; spans: ImRichSpan[] }
  | { type: 'heading'; level: number; spans: ImRichSpan[] }
  | { type: 'quote'; spans: ImRichSpan[] }
  | { type: 'list_item'; ordered: boolean; index: number; spans: ImRichSpan[] }
  | { type: 'code_block'; language: string; code: string }
  | { type: 'image'; resourceKey: string; width?: number; height?: number; knownImageId?: string }
  | { type: 'divider' };

export interface ImSavedDraft {
  text: string;
  mentions: PluginImMention[];
  replyTo: ImReplyRef | null;
  replyInThread: boolean;
  syncToChat?: boolean;
  updatedAt: number;
}

export interface ImChatSummary {
  chatId: string;
  chatType: 'dm' | 'group' | 'topic';
  chatMode?: 'default' | 'thread' | 'topic';
  title: string;
  subtitle: string;
  avatarFallback: string;
  /** 插件给的头像 key：插件声明 avatars 时经 im_avatars 换成网页图片，没有就画首字 */
  avatarKey: string;
  /** 回执已知的网页头像图片编号（后端顺带补齐时前端免发 im_avatars） */
  knownAvatarId?: string;
  /** 有没有人 @ 我：me 是点名，all 是 @所有人 */
  mention: 'none' | 'me' | 'all';
  /** 群里最后一条是谁发的，副标题写成“某某：摘要” */
  lastSenderName: string;
  alias?: string;
  memberCount?: number;
  humanCount?: number;
  botCount?: number;
  peerId: string;
  peerKind: string;
  /** 开放平台会话编号（如 oc_...，供匹配代发草稿与代答联系人） */
  openChatId?: string;
  /** 单聊对端开放平台用户编号（如 ou_...，供匹配代发草稿与代答联系人） */
  peerOpenId?: string;
  /** 仅用于转发弹窗：标识尚无现成单聊、将由后端按 contact:/ou_ 自动开聊的新联系人目标 */
  isNewContactTarget?: boolean;
  muted: boolean;
  external: boolean;
  unreadHint: 'none' | 'dot' | 'count';
  unreadCount: number;
  unreadAtCount?: number;
  lastPos?: number;
  localReadPos?: number;
  lastSnippet: string;
  /** 会话列表最新摘要来自只在话题内显示的回复（不上主时间线） */
  lastMessageInThread?: boolean;
  lastTs: number | string;
  dirty: boolean;
  openUrl: string | null;
  matchSource?: 'local' | 'remote';
}

/** 后端 im.chats 响应可选携带的全量未读分组汇总，供页内 Tab 角标跨视图保持稳定 */
export interface ImChatsSummary {
  unreadUnmutedChats?: number;
  unreadAllChats?: number;
  mentionUnmutedChats?: number;
  mentionAllChats?: number;
  totalUnmutedUnread?: number;
}

/** 文件夹行：插件把一批会话收进去（如“折叠的会话”），列表里只占一行，点进去在左栏原地看里面的会话 */
export interface ImFolder {
  folderId: string;
  title: string;
  avatarKey: string;
  knownAvatarId?: string;
  unreadHint: 'none' | 'dot' | 'count';
  unreadCount: number;
  /** 里面有几个会话 @ 了我、几个会话有新消息 */
  mentionChats: number;
  unreadChats: number;
  lastTs: number | string;
  /** 排在哪个会话后面（列表里它前面那一行的 chatId；空串是排第一） */
  afterChatId: string;
}

export interface ImContact {
  contactId: string;
  kind: 'user' | 'bot';
  name: string;
  subtitle: string;
  avatarFallback: string;
  avatarKey: string;
  knownAvatarId?: string;
  existingChatId: string;
  /** 联系人开放平台用户编号（如 ou_...） */
  openId?: string;
  hasChatted: boolean;
  isExternal: boolean;
  hint: string;
  matchSource?: 'local' | 'remote';
}

export interface ImSearchMessageHit {
  msgId: string;
  chatId: string;
  chatTitle: string;
  chatType: 'dm' | 'group' | 'topic';
  chatAvatarKey: string;
  knownAvatarId?: string;
  chatAvatarFallback: string;
  senderName: string;
  snippet: string;
  pos?: number;
  threadId?: string;
  createdAt: number | string;
  openUrl: string | null;
  matchSource?: 'local' | 'remote';
}

export interface ImAttachment {
  kind: string;
  name: string;
  sizeBytes?: number;
  durationSec?: number;
  width?: number;
  height?: number;
  mime?: string;
  summary: string;
  /** 插件给的资源键：插件声明了 media_read / media_file_read 时，拿它调 im_media 换真实图片或文件 */
  resourceKey?: string;
  /** 回执已知的网页图片编号（命中时跳过 im_media 直出缩略图） */
  knownImageId?: string;
  /** 语音消息平台自带转写文字（只读，不主动触发转写写接口） */
  transcript?: string;
  /** 视频封面资源键与尺寸 */
  coverKey?: string;
  coverWidth?: number;
  coverHeight?: number;
  /** 宿主按 coverKey 补齐的视频封面网页图片编号 */
  coverImageId?: string;
}

export interface ImReplyRef {
  msgId: string;
  senderName: string;
  snippet: string;
}

export type ImLocalSendState = 'sending' | 'sent' | 'not_sent' | 'uncertain';

export interface ImReadState {
  readCount: number;
  unreadCount: number;
  totalCount?: number;
  allRead?: boolean;
  readUsers?: ImReadUser[];
  unreadUsers?: ImReadUser[];
}

export interface ImMessageReadState extends ImReadState {
  msgId: string;
}

export interface ImReadUser {
  id: string;
  name: string;
  avatarKey: string;
  knownAvatarId?: string;
}

export interface ImEmojiAsset {
  key: string;
  imageId: string;
  label?: string;
  savedAt?: number;
}

export type ImCoveyTopicTone =
  | 'waiting'
  | 'stopped'
  | 'stuck'
  | 'result'
  | 'running'
  | 'queued'
  | 'done'
  | 'cancelled'
  | 'idle';

export interface ImCoveyTopic {
  key: string;
  number: number;
  state: string;
  tone: ImCoveyTopicTone;
  canOpen: boolean;
}

export interface ImMessage {
  msgId: string;
  sender: {
    id: string;
    name: string;
    kind: 'user' | 'bot' | 'system';
    isSelf: boolean;
    avatarKey: string;
    knownAvatarId?: string;
  };
  msgType: string;
  text: string;
  mentions: PluginImMention[];
  replyTo?: ImReplyRef;
  threadId: string;
  pos?: number;
  threadPos?: number;
  threadMsgType?: 0 | 1 | 2;
  isThreadRoot?: boolean;
  replyCount?: number;
  threadPreviewAvatars?: string[];
  threadPreview?: ImThreadPreviewReply[];
  latestReplyTs?: number | string;
  systemType?: number;
  attachments: ImAttachment[];
  card?: ImCard;
  summaryCard?: ImSummaryCard;
  linkCards?: ImSummaryCard[];
  richBlocks?: ImRichBlock[];
  reactions?: ImReaction[];
  readState?: ImReadState;
  canEdit?: boolean;
  canRecall?: boolean;
  isEdited?: boolean;
  coveyTopic?: ImCoveyTopic;
  createdAt: number | string;
  updatedAt?: number | string;
  deleted: boolean;
  openUrl: string | null;
  /** 仅前端内存态：记录本页刚发出的消息回执三态，不落库 */
  localStatus?: ImLocalSendState;
  clientMsgId?: string;
  statusNote?: string;
  replayed?: boolean;
  retryable?: boolean;
  localFiles?: SayFile[];
  localFormat?: PluginImSendFormat;
}

export interface ImThreadPreviewReply {
  msgId: string;
  threadPos: number;
  sender: {
    id: string;
    name: string;
    kind: 'user' | 'bot' | 'system';
    isSelf: boolean;
    avatarKey: string;
    knownAvatarId?: string;
  };
  text: string;
  msgType: string;
  hasImage?: boolean;
  createdAt: number | string;
}

export interface ImSystemNotice {
  msgId: string;
  systemType: number;
  text: string;
  createdAt: number | string;
  foldedCount?: number;
}

export interface ImThreadSummary {
  threadId: string;
  threadPos: number;
  rootMsgId: string;
  topicTitle: string;
  replyCount: number;
  lastMsgPos: number;
  latestReplyTs: number | string;
  rankTs: number | string;
  rootMessage: ImMessage;
  previewReplies: ImThreadPreviewReply[];
  /** 仅前端内存态：本页新建话题乐观发送状态 */
  localStatus?: ImLocalSendState;
  clientMsgId?: string;
  statusNote?: string;
  retryable?: boolean;
  localFiles?: SayFile[];
  localFormat?: PluginImSendFormat;
}

export type ImDisplayRow =
  | {
      kind: 'system';
      msgId: string;
      text: string;
      systemType: number;
      createdAt: number | string;
      count: number;
      items: ImMessage[];
    }
  | {
      kind: 'message';
      message: ImMessage;
    };

export interface ImMember {
  id: string;
  name: string;
  kind: 'user' | 'bot';
  subtitle: string;
  avatarKey: string;
  knownAvatarId?: string;
  alias?: string;
  isAll?: boolean;
}

export interface ImRpcErrorInfo {
  errorCode: string;
  errorText: string;
  missingScopes: string[];
  reauthHint: string;
  retryAfterSeconds?: number;
  isPermissionOrAuth: boolean;
}

export interface ImOpenDmDraft {
  chatId: string;
  draftTarget?: PluginImTarget;
  title: string;
  subtitle: string;
  hasHistory: boolean;
  openUrl: string | null;
}

export interface ImPollIntervals {
  msgMs: number | null;
  listMs: number | null;
}

function asObj(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function asStr(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v.trim() : fallback;
}

function asBool(v: unknown): boolean {
  return v === true;
}

function asNum(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isFinite(v) ? v : undefined;
}

function asTs(v: unknown): number | string {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string') return v.trim();
  return '';
}

/** 卡片与摘要卡允许的外链协议：仅 http / https / mailto */
export function safeCardUrl(raw: string | null | undefined): string | null {
  if (!raw || typeof raw !== 'string') return null;
  const s: string = raw.trim();
  if (!s || /\s/u.test(s)) return null;
  try {
    const parsed = new URL(s);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:' || parsed.protocol === 'mailto:') {
      return parsed.href;
    }
    return null;
  } catch {
    return null;
  }
}

function asTone(v: unknown): ImCardTone | undefined {
  const s: string = asStr(v).toLowerCase();
  return CARD_TONES.has(s) ? (s as ImCardTone) : undefined;
}

function asCardTextSize(v: unknown): ImCardTextSize | undefined {
  const s: string = asStr(v).toLowerCase();
  return s === 'xs' || s === 'sm' || s === 'md' || s === 'lg' ? s : undefined;
}

function asCardSpacing(v: unknown): ImCardSpacing | undefined {
  const s: string = asStr(v).toLowerCase();
  return s === 'none' || s === 'tight' || s === 'normal' ? s : undefined;
}

function asBoundedInt(v: unknown, min: number, max: number): number | undefined {
  if (typeof v !== 'number' || !Number.isFinite(v)) return undefined;
  const n: number = Math.round(v);
  return n >= min && n <= max ? n : undefined;
}

function asMatchSource(v: unknown): 'local' | 'remote' | undefined {
  const s: string = asStr(v);
  return s === 'local' || s === 'remote' ? s : undefined;
}

function normalizeCardTags(raw: unknown): ImCardTag[] {
  if (!Array.isArray(raw)) return [];
  const out: ImCardTag[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const text: string = asStr(o.text);
    if (!text) continue;
    const tone = asTone(o.tone);
    out.push({ text, ...(tone ? { tone } : {}), ...(o.solid === true ? { solid: true } : {}) });
  }
  return out;
}

function normalizeCardBlocks(raw: unknown, depth = 0): ImCardBlock[] {
  if (!Array.isArray(raw) || depth > 6) return [];
  const out: ImCardBlock[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const kind: string = asStr(o.type);
    if (!kind) continue;
    if (kind === 'markdown') {
      const content: string = typeof o.content === 'string' ? o.content : '';
      const size = asCardTextSize(o.size);
      if (content.trim()) out.push({ type: 'markdown', content, ...(size ? { size } : {}) });
    } else if (kind === 'rich') {
      const blocks = normalizeRichBlocks(o.blocks);
      const size = asCardTextSize(o.size);
      if (blocks.length) out.push({ type: 'rich', blocks, ...(size ? { size } : {}) });
    } else if (kind === 'divider') {
      const rawSp: string = asStr(o.spacing).toLowerCase();
      const spacing: 'tight' | 'normal' | undefined = rawSp === 'tight' || rawSp === 'normal' ? rawSp : undefined;
      out.push({ type: 'divider', ...(spacing ? { spacing } : {}) });
    } else if (kind === 'fields') {
      const items: ImCardField[] = [];
      for (const fi of Array.isArray(o.items) ? o.items : []) {
        const fo = asObj(fi);
        const markdown: string = typeof fo.markdown === 'string' ? fo.markdown : '';
        if (!markdown.trim()) continue;
        items.push({
          markdown,
          ...(fo.short === true ? { short: true } : {}),
        });
      }
      if (items.length) out.push({ type: 'fields', items });
    } else if (kind === 'columns') {
      const cols: ImCardColumn[] = [];
      for (const ci of Array.isArray(o.columns) ? o.columns : []) {
        const co = asObj(ci);
        const weight = asNum(co.weight);
        const rawW = co.width;
        let width: ImCardColumnWidth | undefined;
        if (rawW === 'auto' || rawW === 'weighted') {
          width = rawW;
        } else {
          const pxW = asBoundedInt(rawW, 8, 600);
          if (pxW !== undefined) width = pxW;
        }
        const rawAlign = asStr(co.align);
        const align: ImCardColumnAlign | undefined =
          rawAlign === 'left' || rawAlign === 'center' || rawAlign === 'right' ? rawAlign : undefined;
        const rawValign = asStr(co.valign);
        const valign: ImCardColumnValign | undefined =
          rawValign === 'top' || rawValign === 'center' || rawValign === 'bottom' ? rawValign : undefined;
        const tone = asTone(co.tone);
        const padding = asCardSpacing(co.padding);
        const blocks = normalizeCardBlocks(co.blocks, depth + 1);
        cols.push({
          ...(weight && weight > 0 ? { weight } : {}),
          ...(width !== undefined ? { width } : {}),
          ...(align ? { align } : {}),
          ...(valign ? { valign } : {}),
          ...(tone ? { tone } : {}),
          ...(padding ? { padding } : {}),
          blocks,
        });
      }
      if (cols.length) {
        const gap = asCardSpacing(o.gap);
        const rawWrap: string = asStr(o.wrap).toLowerCase();
        const wrap: ImCardColumnsWrap | undefined = rawWrap === 'never' || rawWrap === 'narrow' ? rawWrap : undefined;
        const tone = asTone(o.tone);
        out.push({
          type: 'columns',
          columns: cols,
          ...(gap ? { gap } : {}),
          ...(wrap ? { wrap } : {}),
          ...(tone ? { tone } : {}),
        });
      }
    } else if (kind === 'panel') {
      const title: string = asStr(o.title) || '详情';
      const blocks = normalizeCardBlocks(o.blocks, depth + 1);
      const rawIconPos: string = asStr(o.icon_position).toLowerCase();
      const iconPosition: ImCardPanelIconPosition | undefined =
        rawIconPos === 'left' || rawIconPos === 'right' || rawIconPos === 'inline' ? rawIconPos : undefined;
      const titleSize = asCardTextSize(o.title_size);
      const titleTone = asTone(o.title_tone);
      out.push({
        type: 'panel',
        title,
        ...(o.expanded === true ? { expanded: true } : {}),
        ...(o.borderless === true ? { borderless: true } : {}),
        ...(iconPosition ? { iconPosition } : {}),
        ...(titleSize ? { titleSize } : {}),
        ...(titleTone ? { titleTone } : {}),
        blocks,
      });
    } else if (kind === 'table') {
      const tbl = asObj(o.table);
      const rawCols = Array.isArray(tbl.columns) ? tbl.columns : [];
      const columns: string[] = rawCols.map((c: unknown) =>
        typeof c === 'string' ? c.trim() : c === undefined || c === null ? '' : String(c).trim(),
      );
      if (!columns.length) continue;
      const rows: string[][] = [];
      for (const ri of Array.isArray(tbl.rows) ? tbl.rows : []) {
        if (!Array.isArray(ri)) continue;
        rows.push(
          columns.map((_, idx: number) => {
            const cell = ri[idx];
            return typeof cell === 'string' ? cell : cell === undefined || cell === null ? '' : String(cell);
          }),
        );
      }
      if (!columns.some(Boolean) && !rows.length) continue;
      const pageSize = asNum(tbl.page_size);
      out.push({
        type: 'table',
        table: {
          columns,
          rows,
          ...(pageSize && pageSize > 0 ? { pageSize: Math.min(50, Math.floor(pageSize)) } : {}),
        },
      });
    } else if (kind === 'image') {
      const resourceKey: string = asStr(o.resource_key);
      const alt: string = asStr(o.alt);
      const aspectRatio = asNum(o.aspect_ratio);
      const knownImageId = asImageId(o.image_id);
      const width = asBoundedInt(o.width, 12, 600);
      const height = asBoundedInt(o.height, 12, 600);
      const rawFit: string = asStr(o.fit).toLowerCase();
      const fit: ImCardImageFit | undefined = rawFit === 'cover' || rawFit === 'contain' ? rawFit : undefined;
      const radius: number | 'full' | undefined =
        o.radius === 'full' ? 'full' : asBoundedInt(o.radius, 0, 32);
      const compact: boolean = o.compact === true;
      const preview: boolean | undefined = typeof o.preview === 'boolean' ? o.preview : undefined;
      const naturalWidth = asBoundedInt(o.natural_width, 1, 8192);
      const naturalHeight = asBoundedInt(o.natural_height, 1, 8192);
      out.push({
        type: 'image',
        ...(resourceKey ? { resourceKey } : {}),
        ...(alt ? { alt } : {}),
        ...(aspectRatio && aspectRatio > 0 ? { aspectRatio } : {}),
        ...(knownImageId ? { knownImageId } : {}),
        ...(width !== undefined ? { width } : {}),
        ...(height !== undefined ? { height } : {}),
        ...(fit ? { fit } : {}),
        ...(radius !== undefined ? { radius } : {}),
        ...(compact ? { compact: true } : {}),
        ...(preview !== undefined ? { preview } : {}),
        ...(naturalWidth !== undefined ? { naturalWidth } : {}),
        ...(naturalHeight !== undefined ? { naturalHeight } : {}),
      });
    } else if (kind === 'file') {
      const resourceKey: string = asStr(o.resource_key);
      const name: string = asStr(o.name) || asStr(o.summary) || '文件';
      const summary: string = asStr(o.summary);
      const sizeBytes = asNum(o.size_bytes);
      out.push({
        type: 'file',
        ...(resourceKey ? { resourceKey } : {}),
        name,
        ...(summary ? { summary } : {}),
        ...(sizeBytes !== undefined && sizeBytes >= 0 ? { sizeBytes } : {}),
      });
    } else if (kind === 'note') {
      const content: string = typeof o.content === 'string' ? o.content.trim() : '';
      if (content) out.push({ type: 'note', content });
    } else if (kind === 'tags') {
      const items = normalizeCardTags(o.items);
      if (items.length) out.push({ type: 'tags', items });
    } else if (kind === 'actions') {
      const items: ImCardAction[] = [];
      for (const ai of Array.isArray(o.items) ? o.items : []) {
        const ao = asObj(ai);
        const placeholder: string = asStr(ao.placeholder);
        const label: string = asStr(ao.label) || placeholder;
        if (!label) continue;
        const rawKind: string = asStr(ao.kind);
        const actionKind: ImCardAction['kind'] =
          rawKind === 'button' || rawKind === 'select' || rawKind === 'input' || rawKind === 'picker'
            ? rawKind
            : 'button';
        const rawStyle: string = asStr(ao.style);
        const style: ImCardAction['style'] =
          rawStyle === 'primary'
          || rawStyle === 'danger'
          || rawStyle === 'default'
          || rawStyle === 'text'
          || rawStyle === 'primary_text'
          || rawStyle === 'danger_text'
            ? rawStyle
            : undefined;
        const rawSize: string = asStr(ao.size).toLowerCase();
        const size: ImCardActionSize | undefined =
          rawSize === 'xs' || rawSize === 'sm' || rawSize === 'md' ? rawSize : undefined;
        const rawWidth: string = asStr(ao.width).toLowerCase();
        const width: 'auto' | 'fill' | undefined = rawWidth === 'auto' || rawWidth === 'fill' ? rawWidth : undefined;
        const url = safeCardUrl(
          asStr(ao.url) || asStr(ao.href) || asStr(ao.open_url) || asStr(ao.openUrl) || asStr(ao.openURL),
        );
        items.push({
          kind: actionKind,
          label,
          ...(style ? { style } : {}),
          ...(size ? { size } : {}),
          ...(width ? { width } : {}),
          ...(url ? { url } : {}),
          ...(ao.disabled === true ? { disabled: true } : {}),
          ...(placeholder ? { placeholder } : {}),
          ...(ao.multiline === true ? { multiline: true } : {}),
        });
      }
      if (items.length) out.push({ type: 'actions', items });
    } else if (kind === 'container') {
      const tone = asTone(o.tone);
      const border: boolean | undefined = typeof o.border === 'boolean' ? o.border : undefined;
      const solid: boolean = o.solid === true;
      const padding = asCardSpacing(o.padding);
      const radius = asBoundedInt(o.radius, 0, 32);
      const rawWidth: string = asStr(o.width).toLowerCase();
      const width: 'auto' | 'fill' | undefined = rawWidth === 'auto' || rawWidth === 'fill' ? rawWidth : undefined;
      const height = asBoundedInt(o.height, 16, 120);
      const url = safeCardUrl(asStr(o.url));
      const blocks = normalizeCardBlocks(o.blocks, depth + 1);
      if (blocks.length) {
        out.push({
          type: 'container',
          ...(tone ? { tone } : {}),
          ...(border !== undefined ? { border } : {}),
          ...(solid ? { solid: true } : {}),
          ...(padding ? { padding } : {}),
          ...(radius !== undefined ? { radius } : {}),
          ...(width ? { width } : {}),
          ...(height !== undefined ? { height } : {}),
          ...(url ? { url } : {}),
          blocks,
        });
      }
    } else if (kind === 'unsupported') {
      const label: string = asStr(o.label) || '暂不支持在网页中展示该模块';
      out.push({ type: 'unsupported', label });
    }
  }
  return out;
}

export function normalizeImCard(raw: ImCardWire | unknown): ImCard | undefined {
  const o = asObj(raw);
  if (!Object.keys(o).length) return undefined;
  const h = asObj(o.header);
  const title: string = asStr(h.title);
  const subtitle: string = asStr(h.subtitle);
  const tone = asTone(h.tone);
  const tags = normalizeCardTags(h.tags);
  const openUrl = safeCardUrl(asStr(h.open_url));
  const header: ImCardHeader | undefined =
    title || tags.length
      ? {
          title,
          ...(subtitle ? { subtitle } : {}),
          ...(tone ? { tone } : {}),
          ...(tags.length ? { tags } : {}),
          ...(openUrl ? { openUrl } : {}),
        }
      : undefined;
  const blocks = normalizeCardBlocks(o.blocks, 0);
  if (!header && !blocks.length) return undefined;
  const rawDensity: string = asStr(o.density).toLowerCase();
  const density: ImCardDensity | undefined =
    rawDensity === 'compact' || rawDensity === 'normal' ? rawDensity : undefined;
  const headerUrl = safeCardUrl(asStr(o.header_url));
  return {
    ...(header ? { header } : {}),
    blocks,
    ...(o.truncated === true ? { truncated: true } : {}),
    ...(o.streaming === true ? { streaming: true } : {}),
    ...(o.needs_source_app === true ? { needsSourceApp: true } : {}),
    ...(density ? { density } : {}),
    ...(headerUrl ? { headerUrl } : {}),
  };
}

export function normalizeSummaryCard(raw: ImSummaryCardWire | unknown): ImSummaryCard | undefined {
  const o = asObj(raw);
  const rawVar: string = asStr(o.variant);
  const variant: ImSummaryCard['variant'] | null =
    rawVar === 'link' || rawVar === 'doc' || rawVar === 'share_chat' || rawVar === 'share_user' || rawVar === 'forward'
      ? rawVar
      : null;
  const title: string = asStr(o.title);
  if (!variant || !title) return undefined;
  const subtitle: string = asStr(o.subtitle);
  const url = safeCardUrl(asStr(o.url));
  const count = asNum(o.count);
  const previews: Array<{ sender: string; text: string }> = [];
  for (const item of Array.isArray(o.previews) ? o.previews : []) {
    const po = asObj(item);
    const sender: string = asStr(po.sender);
    const text: string = asStr(po.text);
    if (sender || text) previews.push({ sender, text });
  }
  const docType: string = asStr(o.doc_type).toLowerCase();
  const iconKey: string = asStr(o.icon_key);
  const coverKey: string = asStr(o.cover_key);
  const knownIconId = asImageId(o.icon_image_id);
  const knownCoverId = asImageId(o.cover_image_id);
  return {
    variant,
    title,
    ...(subtitle ? { subtitle } : {}),
    ...(url ? { url } : {}),
    ...(count !== undefined && count >= 0 ? { count: Math.floor(count) } : {}),
    ...(previews.length ? { previews } : {}),
    ...(docType ? { docType } : {}),
    ...(iconKey ? { iconKey } : {}),
    ...(coverKey ? { coverKey } : {}),
    ...(knownIconId ? { knownIconId } : {}),
    ...(knownCoverId ? { knownCoverId } : {}),
  };
}

const RICH_TEXT_MARKS = new Set<ImRichTextMark>(['bold', 'italic', 'underline', 'strikethrough', 'code']);

export function normalizeLinkCards(raw: unknown): ImSummaryCard[] {
  if (!Array.isArray(raw)) return [];
  const out: ImSummaryCard[] = [];
  for (const item of raw.slice(0, 6)) {
    const card = normalizeSummaryCard(item);
    if (card) out.push(card);
  }
  return out;
}

/** 去除 linkCards 中与主 summaryCard 重复的条目，避免同一文档/链接渲染两张相同卡片 */
export function dedupeLinkCards(
  linkCards: readonly ImSummaryCard[] | undefined,
  summaryCard?: ImSummaryCard,
): ImSummaryCard[] {
  if (!linkCards || !linkCards.length) return [];
  const seen = new Set<string>();
  const keyOf = (c: ImSummaryCard): string => `${c.variant}\n${c.url ?? ''}\n${c.title}`;
  if (summaryCard) seen.add(keyOf(summaryCard));
  const out: ImSummaryCard[] = [];
  for (const card of linkCards) {
    const k = keyOf(card);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(card);
  }
  return out;
}

export function normalizeReactions(raw: unknown): ImReaction[] {
  if (!Array.isArray(raw)) return [];
  const out: ImReaction[] = [];
  for (const item of raw.slice(0, 32)) {
    const o = asObj(item);
    const key: string = asStr(o.key);
    const count: number | undefined = asNum(o.count);
    if (!key || count === undefined || count <= 0) continue;
    const emoji: string = typeof o.emoji === 'string' ? o.emoji.trim() : '';
    const label: string = asStr(o.label) || key;
    const users: string[] = Array.isArray(o.users)
      ? o.users
          .filter((u: unknown): u is string => typeof u === 'string' && u.trim().length > 0)
          .map((u: string) => u.trim())
          .slice(0, PLUGIN_IM_REACTION_USERS_MAX)
      : [];
    const knownImageId = asImageId(o.image_id);
    out.push({
      key,
      emoji,
      label,
      count: Math.floor(count),
      ...(o.is_self === true ? { isSelf: true } : {}),
      ...(users.length ? { users } : {}),
      ...(knownImageId ? { knownImageId } : {}),
    });
  }
  return out;
}

function normalizeRichSpans(raw: unknown): ImRichSpan[] {
  if (!Array.isArray(raw)) return [];
  const out: ImRichSpan[] = [];
  for (const item of raw.slice(0, 120)) {
    const o = asObj(item);
    const stype: string = asStr(o.type);
    if (stype === 'text') {
      const text: string = typeof o.text === 'string' ? o.text : '';
      if (!text) continue;
      const marks: ImRichTextMark[] = Array.isArray(o.marks)
        ? Array.from(
            new Set(
              o.marks.filter((m: unknown): m is ImRichTextMark => typeof m === 'string' && RICH_TEXT_MARKS.has(m as ImRichTextMark)),
            ),
          )
        : [];
      const rawTone = asTone(o.tone);
      const tone: ImCardTone | undefined = rawTone && rawTone !== 'default' ? rawTone : undefined;
      out.push({ type: 'text', text, ...(marks.length ? { marks } : {}), ...(tone ? { tone } : {}) });
    } else if (stype === 'tag') {
      const text: string = asStr(o.text);
      if (!text) continue;
      const tone = asTone(o.tone);
      out.push({ type: 'tag', text, ...(tone ? { tone } : {}), ...(o.solid === true ? { solid: true } : {}) });
    } else if (stype === 'at') {
      const name: string = asStr(o.name);
      if (!name) continue;
      const id: string = asStr(o.id);
      const isAll: boolean = o.is_all === true || id === 'all';
      const isSelf: boolean = o.is_self === true || o.is_me === true;
      out.push({ type: 'at', id, name, ...(isAll ? { isAll: true } : {}), ...(isSelf ? { isSelf: true } : {}) });
    } else if (stype === 'link') {
      const label: string = typeof o.text === 'string' ? o.text.trim() : '';
      const href: string | null = safeCardUrl(typeof o.href === 'string' ? o.href : '');
      if (href) {
        const docTitle: string = asStr(o.doc_title);
        const docType: string = asStr(o.doc_type);
        out.push({
          type: 'link',
          text: label || href,
          href,
          ...(docTitle ? { docTitle } : {}),
          ...(docType ? { docType } : {}),
        });
      } else if (label) {
        out.push({ type: 'text', text: label });
      }
    } else if (stype === 'emotion') {
      const key: string = asStr(o.key);
      const emoji: string = typeof o.emoji === 'string' ? o.emoji.trim() : '';
      const label: string = asStr(o.label) || key;
      const knownImageId = asImageId(o.image_id);
      if (key || emoji || label) {
        out.push({ type: 'emotion', key, emoji, label, ...(knownImageId ? { knownImageId } : {}) });
      }
    }
  }
  return out;
}

export function normalizeRichBlocks(raw: unknown): ImRichBlock[] {
  if (!Array.isArray(raw)) return [];
  const out: ImRichBlock[] = [];
  for (const item of raw.slice(0, 80)) {
    const o = asObj(item);
    const btype: string = asStr(o.type);
    if (btype === 'paragraph' || btype === 'quote') {
      const spans = normalizeRichSpans(o.spans);
      if (spans.length) out.push({ type: btype, spans });
    } else if (btype === 'heading') {
      const spans = normalizeRichSpans(o.spans);
      if (spans.length) {
        const rawLevel = asNum(o.level);
        const level: number = rawLevel && rawLevel >= 1 && rawLevel <= 6 ? Math.floor(rawLevel) : 2;
        out.push({ type: 'heading', level, spans });
      }
    } else if (btype === 'list_item') {
      const spans = normalizeRichSpans(o.spans);
      if (spans.length) {
        const rawIdx = asNum(o.index);
        out.push({
          type: 'list_item',
          ordered: o.ordered === true,
          index: rawIdx && rawIdx > 0 ? Math.floor(rawIdx) : 1,
          spans,
        });
      }
    } else if (btype === 'code_block') {
      const code: string = typeof o.code === 'string' ? o.code : '';
      if (code) {
        out.push({ type: 'code_block', language: asStr(o.language), code });
      }
    } else if (btype === 'image') {
      const resourceKey: string = asStr(o.resource_key);
      if (resourceKey) {
        const w = asNum(o.width);
        const h = asNum(o.height);
        const knownImageId = asImageId(o.image_id);
        out.push({
          type: 'image',
          resourceKey,
          ...(w && w > 0 ? { width: Math.floor(w) } : {}),
          ...(h && h > 0 ? { height: Math.floor(h) } : {}),
          ...(knownImageId ? { knownImageId } : {}),
        });
      }
    } else if (btype === 'divider') {
      out.push({ type: 'divider' });
    }
  }
  return out;
}

/** 群头栏人数副标题格式化：有完整真人与机器人拆分数据时优先拆开展示；成员被截断时不把群真实总人数改小 */
export function formatGroupMemberSummary(opts: {
  isTopic?: boolean;
  memberCount?: number;
  humanCount?: number;
  botCount?: number;
  truncated?: boolean;
}): string {
  const parts: string[] = [];
  if (opts.isTopic) parts.push('话题群');
  const memberTotal: number =
    typeof opts.memberCount === 'number' && Number.isFinite(opts.memberCount) && opts.memberCount > 0
      ? Math.floor(opts.memberCount)
      : 0;
  const hasSplit: boolean =
    (typeof opts.humanCount === 'number' && Number.isFinite(opts.humanCount) && opts.humanCount >= 0)
    || (typeof opts.botCount === 'number' && Number.isFinite(opts.botCount) && opts.botCount >= 0);
  const humans: number = hasSplit ? Math.max(0, Math.floor(opts.humanCount ?? 0)) : 0;
  const bots: number = hasSplit ? Math.max(0, Math.floor(opts.botCount ?? 0)) : 0;
  const splitTotal: number = humans + bots;
  const splitTruncated: boolean =
    opts.truncated === true || (memberTotal > 0 && splitTotal >= 500 && memberTotal > splitTotal);

  if (splitTruncated) {
    if (memberTotal > splitTotal) {
      parts.push(`${memberTotal} 人`);
      return parts.join(' · ');
    }
    const approx: number = Math.max(memberTotal, splitTotal);
    if (approx > 0) parts.push(`约 ${approx} 人`);
    return parts.join(' · ');
  }
  if (hasSplit && splitTotal > 0) {
    if (humans > 0) parts.push(`${humans} 人`);
    if (bots > 0) parts.push(`${bots} 机器人`);
    return parts.join(' · ');
  }
  if (memberTotal > 0) {
    parts.push(`${memberTotal} 人`);
  }
  return parts.join(' · ');
}

function fallbackChar(name: string, fallback = '?'): string {
  const clean: string = name.trim();
  if (!clean) return fallback;
  return Array.from(clean)[0] ?? fallback;
}

/** 构造四层幂等发信 client_msg_id：固定 `cvm_` + 24 位随机十六进制（总长 28 <= 50） */
export function createClientMsgId(randomHex24?: () => string): string {
  if (randomHex24) {
    const raw: string = randomHex24().toLowerCase().replace(/[^0-9a-f]/gu, '');
    if (raw.length >= 24) return `cvm_${raw.slice(0, 24)}`;
  }
  const bytes = new Uint8Array(12);
  if (typeof globalThis.crypto?.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  let hex = '';
  for (const b of bytes) {
    hex += b.toString(16).padStart(2, '0');
  }
  return `cvm_${hex}`;
}

/** 提取结构化 RPC 错误信息（特别识别 -32008 permission_denied 与 -32003 auth_expired） */
export function extractRpcError(raw: PluginWorkbenchRpcResult | PluginImSendResult | undefined): ImRpcErrorInfo | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = raw as Record<string, unknown>;
  const code: string = asStr(o.error_code);
  const text: string = asStr(o.error_text);
  const okFlag: boolean = o.ok !== false;
  const hasScopes: boolean = Array.isArray(o.missing_scopes) && o.missing_scopes.length > 0;
  const reauthHint: string = asStr(o.reauth_hint);
  if (okFlag && !code && !hasScopes && !reauthHint) return null;
  const missingScopes: string[] = Array.isArray(o.missing_scopes)
    ? o.missing_scopes.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((s: string) => s.trim())
    : [];
  const retryAfter: number | undefined = asNum(o.retry_after_seconds);
  const lowerCode: string = code.toLowerCase();
  const isPermissionOrAuth: boolean =
    lowerCode === 'permission_denied'
    || lowerCode === 'auth_expired'
    || lowerCode === '-32008'
    || lowerCode === '-32003'
    || missingScopes.length > 0
    || Boolean(reauthHint);
  return {
    errorCode: code || (isPermissionOrAuth ? 'permission_denied' : 'rpc_error'),
    errorText: text || (isPermissionOrAuth ? '当前缺少所需权限或登录已失效' : '请求暂时没成功'),
    missingScopes,
    reauthHint,
    ...(retryAfter && retryAfter > 0 ? { retryAfterSeconds: retryAfter } : {}),
    isPermissionOrAuth,
  };
}

function unreadHintOf(v: unknown): ImChatSummary['unreadHint'] {
  const raw: string = asStr(v);
  return raw === 'dot' || raw === 'count' ? raw : 'none';
}

function normalizeChat(raw: unknown): ImChatSummary | null {
  const o = asObj(raw);
  if (asStr(o.row_kind) === 'folder') return null;
  const chatId: string = asStr(o.chat_id);
  if (!chatId) return null;
  const rawType: string = asStr(o.chat_type);
  const rawMode: string = asStr(o.chat_mode);
  const chatMode: ImChatSummary['chatMode'] | undefined =
    rawMode === 'default' || rawMode === 'thread' || rawMode === 'topic' ? rawMode : undefined;
  const chatType: ImChatSummary['chatType'] =
    rawType === 'topic' || chatMode === 'topic' || chatMode === 'thread'
      ? 'topic'
      : rawType === 'dm'
        ? 'dm'
        : 'group';
  const title: string = asStr(o.title) || chatId;
  const rawMention: string = asStr(o.mention);
  const alias: string = asStr(o.alias);
  const memberCount: number | undefined = asNum(o.member_count);
  const humanCount: number | undefined = asNum(o.human_count);
  const botCount: number | undefined = asNum(o.bot_count);
  const lastPos: number | undefined = asNum(o.last_pos);
  const localReadPos: number | undefined = asNum(o.local_read_pos);
  const unreadAtCount: number | undefined = asNum(o.unread_at_count);
  const unreadCount: number = Math.max(0, Math.floor(asNum(o.unread_count) ?? 0));
  const rawHint = unreadHintOf(o.unread_hint);
  const unreadHint: ImChatSummary['unreadHint'] = rawHint !== 'none' ? rawHint : unreadCount > 0 ? 'count' : 'none';
  const knownAvatarId = asImageId(o.avatar_image_id);
  const lastMessageInThread: boolean = asBool(o.last_message_in_thread);
  const openChatId: string = asStr(o.open_chat_id);
  const peerOpenId: string = asStr(o.peer_open_id);
  return {
    chatId,
    chatType,
    ...(chatMode ? { chatMode } : {}),
    title,
    subtitle: asStr(o.subtitle),
    avatarFallback: asStr(o.avatar_fallback) || fallbackChar(title),
    avatarKey: asStr(o.avatar_key),
    ...(knownAvatarId ? { knownAvatarId } : {}),
    mention: rawMention === 'me' || rawMention === 'all' ? rawMention : 'none',
    lastSenderName: asStr(o.last_sender_name),
    ...(alias ? { alias } : {}),
    ...(memberCount !== undefined && memberCount > 0 ? { memberCount: Math.floor(memberCount) } : {}),
    ...(humanCount !== undefined && humanCount >= 0 ? { humanCount: Math.floor(humanCount) } : {}),
    ...(botCount !== undefined && botCount >= 0 ? { botCount: Math.floor(botCount) } : {}),
    peerId: asStr(o.peer_id),
    peerKind: asStr(o.peer_kind),
    ...(openChatId ? { openChatId } : {}),
    ...(peerOpenId ? { peerOpenId } : {}),
    muted: asBool(o.muted),
    external: asBool(o.external),
    unreadHint,
    unreadCount,
    ...(unreadAtCount !== undefined && unreadAtCount >= 0 ? { unreadAtCount: Math.floor(unreadAtCount) } : {}),
    ...(lastPos !== undefined && lastPos >= 0 ? { lastPos: Math.floor(lastPos) } : {}),
    ...(localReadPos !== undefined && localReadPos >= 0 ? { localReadPos: Math.floor(localReadPos) } : {}),
    lastSnippet: asStr(o.last_snippet),
    ...(lastMessageInThread ? { lastMessageInThread: true } : {}),
    lastTs: asTs(o.last_ts),
    dirty: asBool(o.dirty),
    openUrl: safeHttpsUrl(asStr(o.open_url)),
    ...(asMatchSource(o.match_source) ? { matchSource: asMatchSource(o.match_source) } : {}),
  };
}

function normalizeFolder(o: Record<string, unknown>, afterChatId: string): ImFolder | null {
  const folderId: string = asStr(o.folder_id);
  if (!folderId) return null;
  const count = (v: unknown): number => Math.max(0, Math.floor(asNum(v) ?? 0));
  const knownAvatarId = asImageId(o.avatar_image_id);
  return {
    folderId,
    title: asStr(o.title) || '其他会话',
    avatarKey: asStr(o.avatar_key),
    ...(knownAvatarId ? { knownAvatarId } : {}),
    unreadHint: unreadHintOf(o.unread_hint),
    unreadCount: count(o.unread_count),
    mentionChats: count(o.mention_chats),
    unreadChats: count(o.unread_chats),
    lastTs: asTs(o.last_ts),
    afterChatId,
  };
}

function normalizeChatsSummary(raw: unknown): ImChatsSummary | undefined {
  const o = asObj(raw);
  if (!Object.keys(o).length) return undefined;
  const nonNeg = (v: unknown): number | undefined => {
    const n = asNum(v);
    return n !== undefined && n >= 0 ? Math.floor(n) : undefined;
  };
  const unreadUnmutedChats = nonNeg(o.unread_unmuted_chats);
  const unreadAllChats = nonNeg(o.unread_all_chats);
  const mentionUnmutedChats = nonNeg(o.mention_unmuted_chats);
  const mentionAllChats = nonNeg(o.mention_all_chats);
  const totalUnmutedUnread = nonNeg(o.total_unmuted_unread);
  if (
    unreadUnmutedChats === undefined
    && unreadAllChats === undefined
    && mentionUnmutedChats === undefined
    && mentionAllChats === undefined
    && totalUnmutedUnread === undefined
  ) {
    return undefined;
  }
  return {
    ...(unreadUnmutedChats !== undefined ? { unreadUnmutedChats } : {}),
    ...(unreadAllChats !== undefined ? { unreadAllChats } : {}),
    ...(mentionUnmutedChats !== undefined ? { mentionUnmutedChats } : {}),
    ...(mentionAllChats !== undefined ? { mentionAllChats } : {}),
    ...(totalUnmutedUnread !== undefined ? { totalUnmutedUnread } : {}),
  };
}

/**
 * 会话列表回包：`chats` 里按插件给的顺序混着会话行和文件夹行（`row_kind: "folder"`），文件夹记下它排在哪个会话后面；
 * 首页可带 `pinned`（置顶的会话行，按置顶顺序）以及全量聚合 `summary`。旧页面不认文件夹行（没有 chat_id）会自然跳过。
 */
export function parseImChatsResult(raw: PluginWorkbenchRpcResult | undefined): {
  notModified: boolean;
  chats: ImChatSummary[];
  folders: ImFolder[];
  pinned: ImChatSummary[] | null;
  pinnedTotal?: number;
  summary?: ImChatsSummary;
  nextCursor: string;
  hasMore: boolean;
  rev: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { notModified: false, chats: [], folders: [], pinned: null, nextCursor: '', hasMore: false, rev: '', error };
  }
  const chats: ImChatSummary[] = [];
  const folders: ImFolder[] = [];
  for (const item of Array.isArray(raw?.chats) ? raw.chats : []) {
    const o = asObj(item);
    if (asStr(o.row_kind) === 'folder') {
      const folder: ImFolder | null = normalizeFolder(o, chats.length ? chats[chats.length - 1].chatId : '');
      if (folder) folders.push(folder);
      continue;
    }
    const chat: ImChatSummary | null = normalizeChat(o);
    if (chat) chats.push(chat);
  }
  const rawPinned: unknown = (raw as Record<string, unknown> | undefined)?.pinned;
  const rawPinnedTotal: number | undefined = asNum((raw as Record<string, unknown> | undefined)?.pinned_total);
  const summary: ImChatsSummary | undefined = normalizeChatsSummary((raw as Record<string, unknown> | undefined)?.summary);
  return {
    notModified: raw?.not_modified === true,
    chats,
    folders,
    pinned: Array.isArray(rawPinned)
      ? rawPinned.map(normalizeChat).filter((c): c is ImChatSummary => c !== null)
      : null,
    ...(rawPinnedTotal !== undefined && rawPinnedTotal >= 0 ? { pinnedTotal: Math.floor(rawPinnedTotal) } : {}),
    ...(summary ? { summary } : {}),
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    rev: asStr(raw?.rev),
    error: null,
  };
}

export function parseImContactsResult(raw: PluginWorkbenchRpcResult | undefined): {
  contacts: ImContact[];
  hasMore: boolean;
  indexDelayNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { contacts: [], hasMore: false, indexDelayNotice: '', error };
  const contacts: ImContact[] = [];
  for (const item of Array.isArray(raw?.contacts) ? raw.contacts : []) {
    const o = asObj(item);
    const contactId: string = asStr(o.contact_id);
    const openId: string = asStr(o.open_id);
    if (!contactId && !openId) continue;
    const name: string = asStr(o.name) || contactId || openId;
    const existingChatId: string = asStr(o.existing_chat_id);
    const knownAvatarId = asImageId(o.avatar_image_id);
    contacts.push({
      contactId,
      kind: asStr(o.kind) === 'bot' ? 'bot' : 'user',
      name,
      subtitle: asStr(o.subtitle),
      avatarFallback: asStr(o.avatar_fallback) || fallbackChar(name),
      avatarKey: asStr(o.avatar_key),
      ...(knownAvatarId ? { knownAvatarId } : {}),
      existingChatId,
      ...(openId ? { openId } : {}),
      hasChatted: asBool(o.has_chatted) || Boolean(existingChatId),
      isExternal: asBool(o.is_external),
      hint: asStr(o.hint),
      ...(asMatchSource(o.match_source) ? { matchSource: asMatchSource(o.match_source) } : {}),
    });
  }
  return {
    contacts,
    hasMore: raw?.has_more === true,
    indexDelayNotice: asStr(raw?.index_delay_notice),
    error: null,
  };
}

export function parseImChatsSearchResult(raw: PluginWorkbenchRpcResult | undefined): {
  chats: ImChatSummary[];
  nextCursor: string;
  hasMore: boolean;
  indexDelayNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { chats: [], nextCursor: '', hasMore: false, indexDelayNotice: '', error };
  const chats: ImChatSummary[] = (Array.isArray(raw?.chats) ? raw.chats : [])
    .map(normalizeChat)
    .filter((c): c is ImChatSummary => c !== null);
  return {
    chats,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    indexDelayNotice: asStr(raw?.index_delay_notice),
    error: null,
  };
}

export function parseImOpenDmResult(raw: PluginWorkbenchRpcResult | undefined, fallbackContact: ImContact): {
  draft: ImOpenDmDraft | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { draft: null, error };
  const chatId: string = asStr(raw?.chat_id);
  const rawTarget = raw?.draft_target;
  const draftTarget: PluginImTarget | undefined =
    rawTarget && rawTarget.kind === 'contact' && typeof rawTarget.contact_id === 'string' && rawTarget.contact_id
      ? { kind: 'contact', contact_id: rawTarget.contact_id }
      : !chatId
        ? { kind: 'contact', contact_id: fallbackContact.contactId }
        : undefined;
  return {
    draft: {
      chatId,
      ...(draftTarget ? { draftTarget } : {}),
      title: asStr(raw?.title) || fallbackContact.name,
      subtitle: asStr(raw?.subtitle) || fallbackContact.subtitle,
      hasHistory: raw?.has_history === true || Boolean(chatId),
      openUrl: safeHttpsUrl(asStr(raw?.open_url)),
    },
    error: null,
  };
}

function normalizeMentions(raw: unknown): PluginImMention[] {
  if (!Array.isArray(raw)) return [];
  const out: PluginImMention[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const id: string = asStr(o.id);
    const name: string = asStr(o.name);
    if (!id || !name) continue;
    out.push({ id, name, ...(o.is_all === true ? { is_all: true } : {}) });
  }
  return out;
}

function normalizeAttachments(raw: unknown): ImAttachment[] {
  if (!Array.isArray(raw)) return [];
  const out: ImAttachment[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const kind: string = asStr(o.kind) || 'file';
    const name: string = asStr(o.name);
    const summary: string = asStr(o.summary) || name || `[${kind}]`;
    const sizeBytes: number | undefined = asNum(o.size_bytes);
    const durationSec: number | undefined = asNum(o.duration_sec);
    const width: number | undefined = asNum(o.width);
    const height: number | undefined = asNum(o.height);
    const mime: string = asStr(o.mime) || asStr(o.mime_type);
    const resourceKey: string = asStr(o.resource_key);
    const knownImageId = asImageId(o.image_id);
    const transcript: string = typeof o.transcript === 'string' ? o.transcript.trim() : '';
    const coverKey: string = asStr(o.cover_key);
    const coverWidth: number | undefined = asNum(o.cover_width);
    const coverHeight: number | undefined = asNum(o.cover_height);
    const coverImageId = asImageId(o.cover_image_id);
    out.push({
      kind,
      name: name || summary,
      ...(sizeBytes !== undefined ? { sizeBytes } : {}),
      ...(durationSec !== undefined ? { durationSec } : {}),
      ...(width && width > 0 ? { width: Math.floor(width) } : {}),
      ...(height && height > 0 ? { height: Math.floor(height) } : {}),
      ...(mime ? { mime } : {}),
      summary,
      ...(resourceKey ? { resourceKey } : {}),
      ...(knownImageId ? { knownImageId } : {}),
      ...(transcript ? { transcript } : {}),
      ...(coverKey ? { coverKey } : {}),
      ...(coverWidth && coverWidth > 0 ? { coverWidth: Math.floor(coverWidth) } : {}),
      ...(coverHeight && coverHeight > 0 ? { coverHeight: Math.floor(coverHeight) } : {}),
      ...(coverImageId ? { coverImageId } : {}),
    });
  }
  return out;
}

function normalizeReadState(raw: unknown): ImReadState | undefined {
  const o = asObj(raw);
  const rc = asNum(o.read_count);
  const uc = asNum(o.unread_count);
  if (rc === undefined || uc === undefined || !Number.isInteger(rc) || !Number.isInteger(uc) || rc < 0 || uc < 0) {
    return undefined;
  }
  const tc = asNum(o.total_count);
  const readUsers = Array.isArray(o.read_users) ? normalizeReadUsers(o.read_users) : undefined;
  const unreadUsers = Array.isArray(o.unread_users) ? normalizeReadUsers(o.unread_users) : undefined;
  return {
    readCount: rc,
    unreadCount: uc,
    ...(tc !== undefined && Number.isInteger(tc) && tc >= 0 ? { totalCount: tc } : {}),
    ...(typeof o.all_read === 'boolean' ? { allRead: o.all_read } : {}),
    ...(readUsers ? { readUsers } : {}),
    ...(unreadUsers ? { unreadUsers } : {}),
  };
}

const COVEY_TOPIC_STATE_BY_TONE: Readonly<Record<ImCoveyTopicTone, string>> = {
  waiting: '等你',
  stopped: '停住了',
  stuck: '可能卡住',
  result: '有结果',
  running: '在做',
  queued: '排队',
  done: '做完',
  cancelled: '已停止',
  idle: '空闲',
};

const COVEY_TOPIC_STATE_WORDS = new Set<string>(Object.values(COVEY_TOPIC_STATE_BY_TONE));

export function normalizeCoveyTopic(raw: unknown): ImCoveyTopic | undefined {
  const o = asObj(raw);
  const key: string = asStr(o.key);
  if (!key) return undefined;
  const rawTone: string = asStr(o.tone);
  const tone: ImCoveyTopicTone = Object.prototype.hasOwnProperty.call(COVEY_TOPIC_STATE_BY_TONE, rawTone)
    ? (rawTone as ImCoveyTopicTone)
    : 'idle';
  const rawState: string = asStr(o.state);
  const state: string = COVEY_TOPIC_STATE_WORDS.has(rawState) ? rawState : COVEY_TOPIC_STATE_BY_TONE[tone];
  const rawNum = asNum(o.number);
  const number: number = rawNum !== undefined && rawNum > 0 ? Math.floor(rawNum) : 0;
  return {
    key,
    number,
    state,
    tone,
    canOpen: o.can_open === true,
  };
}

function normalizeMessage(raw: unknown): ImMessage | null {
  const o = asObj(raw);
  const msgId: string = asStr(o.msg_id);
  if (!msgId) return null;
  const s = asObj(o.sender);
  const msgType: string = asStr(o.msg_type) || 'text';
  const rawKind: string = asStr(s.kind);
  const senderKind: ImMessage['sender']['kind'] =
    rawKind === 'system' || msgType === 'system'
      ? 'system'
      : rawKind === 'bot'
        ? 'bot'
        : 'user';
  const r = asObj(o.reply_to);
  const replyMsgId: string = asStr(r.msg_id);
  const replyTo: ImReplyRef | undefined = replyMsgId
    ? { msgId: replyMsgId, senderName: asStr(r.sender_name), snippet: asStr(r.snippet) }
    : undefined;
  const echoedClientId: string = asStr(o.client_msg_id);
  const card = normalizeImCard(o.card);
  const summaryCard = normalizeSummaryCard(o.summary_card);
  const linkCards = normalizeLinkCards(o.link_cards);
  const richBlocks = normalizeRichBlocks(o.rich_blocks);
  const reactions = normalizeReactions(o.reactions);
  const readState = normalizeReadState(o.read_state);
  const canEdit: boolean | undefined = typeof o.can_edit === 'boolean' ? o.can_edit : undefined;
  const canRecall: boolean | undefined = typeof o.can_recall === 'boolean' ? o.can_recall : undefined;
  const isEdited: boolean = o.is_edited === true;
  const coveyTopic = normalizeCoveyTopic(o.covey_topic);
  const pos = asNum(o.pos) ?? asNum(o.position);
  const threadPos = asNum(o.thread_pos);
  const rawThreadMsgType = asNum(o.thread_msg_type);
  const threadMsgType: 0 | 1 | 2 | undefined =
    rawThreadMsgType === 0 || rawThreadMsgType === 1 || rawThreadMsgType === 2 ? rawThreadMsgType : undefined;
  const isThreadRoot: boolean | undefined = typeof o.is_thread_root === 'boolean' ? o.is_thread_root : undefined;
  const replyCount = asNum(o.reply_count);
  const systemType = asNum(o.system_type);
  const rawAvs = Array.isArray(o.thread_preview_avatars) ? o.thread_preview_avatars : [];
  const threadPreviewAvatars: string[] = rawAvs
    .filter((k: unknown): k is string => typeof k === 'string' && k.trim().length > 0)
    .map((k: string) => k.trim())
    .slice(0, 3);
  const rawThreadPreview = Array.isArray(o.thread_preview)
    ? o.thread_preview
    : Array.isArray(o.preview_replies)
      ? o.preview_replies
      : [];
  const threadPreview: ImThreadPreviewReply[] = rawThreadPreview
    .map(normalizeThreadPreviewReply)
    .filter((r): r is ImThreadPreviewReply => r !== null)
    .slice(-5);
  const latestReplyTs = o.latest_reply_ts !== undefined ? asTs(o.latest_reply_ts) : '';
  return {
    msgId,
    sender: {
      id: asStr(s.id),
      name: senderKind === 'system' ? '' : asStr(s.name) || (asBool(s.is_self) ? '我' : '成员'),
      kind: senderKind,
      isSelf: senderKind === 'system' ? false : asBool(s.is_self),
      avatarKey: senderKind === 'system' ? '' : asStr(s.avatar_key),
      ...(senderKind !== 'system' && asImageId(s.avatar_image_id) ? { knownAvatarId: asImageId(s.avatar_image_id) } : {}),
    },
    msgType,
    text: typeof o.text === 'string' ? o.text : '',
    mentions: normalizeMentions(o.mentions),
    ...(replyTo ? { replyTo } : {}),
    threadId: asStr(o.thread_id),
    ...(pos !== undefined && pos > 0 ? { pos: Math.floor(pos) } : {}),
    ...(threadPos !== undefined && threadPos >= 0 ? { threadPos: Math.floor(threadPos) } : {}),
    ...(threadMsgType !== undefined ? { threadMsgType } : {}),
    ...(isThreadRoot !== undefined ? { isThreadRoot } : {}),
    ...(replyCount !== undefined && replyCount >= 0 ? { replyCount: Math.floor(replyCount) } : {}),
    ...(threadPreviewAvatars.length ? { threadPreviewAvatars } : {}),
    ...(threadPreview.length ? { threadPreview } : {}),
    ...(latestReplyTs !== '' ? { latestReplyTs } : {}),
    ...(systemType !== undefined && systemType > 0 ? { systemType: Math.floor(systemType) } : {}),
    attachments: normalizeAttachments(o.attachments),
    ...(card ? { card } : {}),
    ...(summaryCard ? { summaryCard } : {}),
    ...(linkCards.length ? { linkCards } : {}),
    ...(richBlocks.length ? { richBlocks } : {}),
    ...(reactions.length ? { reactions } : {}),
    ...(readState ? { readState } : {}),
    ...(canEdit !== undefined ? { canEdit } : {}),
    ...(canRecall !== undefined ? { canRecall } : {}),
    ...(isEdited ? { isEdited: true } : {}),
    ...(coveyTopic ? { coveyTopic } : {}),
    createdAt: asTs(o.created_at),
    ...(o.updated_at !== undefined ? { updatedAt: asTs(o.updated_at) } : {}),
    deleted: asBool(o.deleted),
    openUrl: safeHttpsUrl(asStr(o.open_url)),
    ...(CLIENT_MSG_ID_RE.test(echoedClientId) ? { clientMsgId: echoedClientId } : {}),
  };
}

/** 是否为系统消息（居中灰条，绝不画机器人头像、姓名或悬浮操作条） */
export function isSystemMessage(m: Pick<ImMessage, 'msgType' | 'sender'>): boolean {
  return m.msgType === 'system' || m.sender.kind === 'system';
}

/**
 * 是否为普通群里的真正话题根消息：
 * - 显式下发 isThreadRoot 时以它为准；
 * - threadMsgType===1 为真话题根，threadMsgType===0/2（含普通群被引用回复）绝不误判为话题根；
 * - 旧插件缺省 threadMsgType 时，仅当带 threadPreview 或非空 threadId 且 replyCount>0 才按话题根处理。
 */
export function isTopicRootMessage(
  m: Pick<ImMessage, 'threadMsgType' | 'replyCount' | 'isThreadRoot' | 'threadId' | 'threadPreview'>,
): boolean {
  if (typeof m.isThreadRoot === 'boolean') return m.isThreadRoot;
  if (m.threadMsgType === 1) return true;
  if (m.threadMsgType === 0 || m.threadMsgType === 2) return false;
  if (m.threadPreview && m.threadPreview.length > 0) return true;
  return Boolean(m.threadId && (m.replyCount ?? 0) > 0);
}

const LARGE_GROUP_MUTE_EN_RE = /^this is a large group\.\s*notifications are turned off/iu;

/** 归一化系统消息文案（兜底老版本插件可能透出的英文大群免打扰文案） */
export function normalizeSystemNoticeText(text: string, systemType = 0): string {
  const clean: string = text.trim();
  if (systemType === 1500 || LARGE_GROUP_MUTE_EN_RE.test(clean)) {
    return '当前群成员较多，已自动开启免打扰';
  }
  return clean || '系统提示';
}

/** 连续同类型/同文案系统消息折叠（同一日期内连续同类自动合为一条居中灰条） */
export function groupDisplayMessages(messages: readonly ImMessage[]): ImDisplayRow[] {
  const rows: ImDisplayRow[] = [];
  for (const m of messages) {
    if (!isSystemMessage(m)) {
      rows.push({ kind: 'message', message: m });
      continue;
    }
    const sysType: number = m.systemType ?? 0;
    const normText: string = normalizeSystemNoticeText(m.text, sysType);
    const curDay: string = messageDayKey(m.createdAt);
    const prev = rows[rows.length - 1];
    if (prev && prev.kind === 'system') {
      const prevDay: string = messageDayKey(prev.createdAt);
      const sameDay: boolean = !curDay || !prevDay || curDay === prevDay;
      const sameKind: boolean = (sysType > 0 && prev.systemType === sysType) || prev.text === normText;
      if (sameDay && sameKind) {
        prev.count += 1;
        prev.items.push(m);
        continue;
      }
    }
    rows.push({
      kind: 'system',
      msgId: m.msgId,
      text: normText,
      systemType: sysType,
      createdAt: m.createdAt,
      count: 1,
      items: [m],
    });
  }
  return rows;
}

export function collapseSystemNotices(notices: readonly ImSystemNotice[]): ImSystemNotice[] {
  const out: ImSystemNotice[] = [];
  for (const sn of notices) {
    const text: string = normalizeSystemNoticeText(sn.text, sn.systemType);
    const curDay: string = messageDayKey(sn.createdAt);
    const prev = out[out.length - 1];
    const addCount: number = Math.max(1, sn.foldedCount ?? 1);
    if (prev) {
      const prevDay: string = messageDayKey(prev.createdAt);
      const sameDay: boolean = !curDay || !prevDay || curDay === prevDay;
      const sameKind: boolean = (sn.systemType > 0 && prev.systemType === sn.systemType) || prev.text === text;
      if (sameDay && sameKind) {
        prev.foldedCount = (prev.foldedCount ?? 1) + addCount;
        continue;
      }
    }
    out.push({ ...sn, text, foldedCount: addCount });
  }
  return out;
}

function normalizeThreadPreviewReply(raw: unknown): ImThreadPreviewReply | null {
  const o = asObj(raw);
  const msgId: string = asStr(o.msg_id);
  const s = asObj(o.sender);
  const rawKind: string = asStr(s.kind);
  const senderKind: ImThreadPreviewReply['sender']['kind'] =
    rawKind === 'bot' || rawKind === 'system' ? rawKind : 'user';
  const msgType: string = asStr(o.msg_type) || 'text';
  const text: string = typeof o.text === 'string' ? o.text : '';
  if (!msgId && !text) return null;
  const threadPos: number = Math.max(0, Math.floor(asNum(o.thread_pos) ?? 0));
  // 话题列表的 preview_replies 带嵌套 sender；消息上的 thread_preview 经宿主整理后是平铺的 sender_name / avatar_key
  return {
    msgId: msgId || `prev_${threadPos}`,
    threadPos,
    sender: {
      id: asStr(s.id),
      name: asStr(s.name) || asStr(o.sender_name) || (asBool(s.is_self) ? '我' : '成员'),
      kind: senderKind,
      isSelf: asBool(s.is_self),
      avatarKey: asStr(s.avatar_key) || asStr(o.avatar_key),
      ...(asImageId(s.avatar_image_id) || asImageId(o.avatar_image_id)
        ? { knownAvatarId: asImageId(s.avatar_image_id) || asImageId(o.avatar_image_id) }
        : {}),
    },
    text,
    msgType,
    ...(o.has_image === true || msgType === 'image' ? { hasImage: true } : {}),
    createdAt: asTs(o.ts ?? o.created_at),
  };
}

export function normalizeThreadSummary(raw: unknown): ImThreadSummary | null {
  const o = asObj(raw);
  const threadId: string = asStr(o.thread_id);
  const rootMsg = normalizeMessage(o.root_message);
  const rootMsgId: string = asStr(o.root_msg_id) || rootMsg?.msgId || '';
  if (!threadId || !rootMsg) return null;
  const threadPos: number = Math.max(0, Math.floor(asNum(o.thread_pos) ?? 0));
  const replyCount: number = Math.max(0, Math.floor(asNum(o.reply_count) ?? 0));
  const lastMsgPos: number = Math.max(0, Math.floor(asNum(o.last_msg_pos) ?? 0));
  const previewReplies: ImThreadPreviewReply[] = (Array.isArray(o.preview_replies) ? o.preview_replies : [])
    .map(normalizeThreadPreviewReply)
    .filter((r): r is ImThreadPreviewReply => r !== null)
    .slice(-5);
  return {
    threadId,
    threadPos,
    rootMsgId: rootMsgId || rootMsg.msgId,
    topicTitle: asStr(o.topic_title),
    replyCount: Math.max(replyCount, previewReplies.length),
    lastMsgPos,
    latestReplyTs: asTs(o.latest_reply_ts),
    rankTs: asTs(o.rank_ts ?? o.latest_reply_ts ?? rootMsg.createdAt),
    rootMessage: { ...rootMsg, threadId: rootMsg.threadId || threadId },
    previewReplies,
  };
}

/** 将话题群卡片按位次/时间从旧到新稳定排序（最新话题在最下方，紧贴底部 + 新建话题按钮） */
export function orderTopicThreads(list: readonly ImThreadSummary[]): ImThreadSummary[] {
  const server: ImThreadSummary[] = list.filter((t: ImThreadSummary) => !t.localStatus);
  const locals: ImThreadSummary[] = list.filter((t: ImThreadSummary) => Boolean(t.localStatus));
  const keyed = server.map((t: ImThreadSummary, i: number) => ({
    t,
    i,
    pos: t.threadPos > 0 ? t.threadPos : 0,
    ts: tsSeconds(t.rootMessage.createdAt) ?? tsSeconds(t.rankTs) ?? 0,
  }));
  keyed.sort((a, b) => {
    if (a.pos > 0 && b.pos > 0 && a.pos !== b.pos) return a.pos - b.pos;
    if (a.ts !== b.ts) return a.ts - b.ts;
    return a.i - b.i;
  });
  return [...keyed.map((k) => k.t), ...locals];
}

export function mergeTopicThreads(
  existing: readonly ImThreadSummary[],
  incoming: readonly ImThreadSummary[],
  mode: 'replace' | 'prepend' | 'append' | 'refresh',
): ImThreadSummary[] {
  if (mode === 'prepend') {
    const seen = new Set<string>(existing.map((t) => t.threadId));
    const older = incoming.filter((t) => !seen.has(t.threadId));
    return orderTopicThreads([...older, ...existing]);
  }
  const incomingIds = new Set<string>(incoming.map((t) => t.threadId));
  const incomingRootClientIds = new Set<string>(
    incoming.map((t) => t.rootMessage.clientMsgId).filter((x): x is string => Boolean(x)),
  );
  const kept = existing.filter((t) => {
    if (!t.localStatus) return true;
    if (incomingIds.has(t.threadId)) return false;
    if (t.clientMsgId && incomingRootClientIds.has(t.clientMsgId)) return false;
    return true;
  });
  if (mode === 'replace') {
    const locals = kept.filter((t) => t.localStatus && !incomingIds.has(t.threadId));
    return orderTopicThreads([...incoming, ...locals]);
  }
  const byId = new Map<string, ImThreadSummary>();
  for (const t of kept) byId.set(t.threadId, t);
  for (const t of incoming) byId.set(t.threadId, t);
  return orderTopicThreads(Array.from(byId.values()));
}

export function parseImThreadsResult(raw: PluginWorkbenchRpcResult | undefined): {
  chatId: string;
  chatMode: 'default' | 'thread' | 'topic';
  source?: 'local' | 'remote' | 'merged';
  stale: boolean;
  readonlyPreserved: boolean;
  hasMore: boolean;
  nextCursor: string;
  threads: ImThreadSummary[];
  systemNotices: ImSystemNotice[];
  latestThreadPos: number;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return {
      chatId: '',
      chatMode: 'topic',
      stale: false,
      readonlyPreserved: true,
      hasMore: false,
      nextCursor: '',
      threads: [],
      systemNotices: [],
      latestThreadPos: 0,
      error,
    };
  }
  const threads: ImThreadSummary[] = orderTopicThreads(
    (Array.isArray(raw?.threads) ? raw.threads : [])
      .map(normalizeThreadSummary)
      .filter((t): t is ImThreadSummary => t !== null),
  );
  const rawNotices = Array.isArray(raw?.system_notices) ? raw.system_notices : [];
  const notices: ImSystemNotice[] = [];
  for (let i = 0; i < rawNotices.length; i += 1) {
    const o = asObj(rawNotices[i]);
    const sysType = Math.max(0, Math.floor(asNum(o.system_type) ?? 0));
    const text = normalizeSystemNoticeText(asStr(o.text), sysType);
    if (!text) continue;
    notices.push({
      msgId: asStr(o.msg_id) || `sys_${i}`,
      systemType: sysType,
      text,
      createdAt: asTs(o.ts ?? o.created_at),
      foldedCount: Math.max(1, Math.floor(asNum(o.folded_count) ?? 1)),
    });
  }
  const latestThreadPos = threads.reduce((mx, t) => Math.max(mx, t.threadPos), 0);
  const rawMode = asStr(raw?.chat_mode);
  const chatMode: 'default' | 'thread' | 'topic' =
    rawMode === 'default' || rawMode === 'thread' || rawMode === 'topic' ? rawMode : 'topic';
  const rawSource = raw?.source;
  const source: 'local' | 'remote' | 'merged' | undefined =
    rawSource === 'local' || rawSource === 'remote' || rawSource === 'merged' ? rawSource : undefined;
  return {
    chatId: asStr(raw?.chat_id),
    chatMode,
    ...(source ? { source } : {}),
    stale: raw?.stale === true,
    readonlyPreserved: raw?.readonly_preserved !== false,
    hasMore: raw?.has_more === true,
    nextCursor: asStr(raw?.next_cursor),
    threads,
    systemNotices: collapseSystemNotices(notices),
    latestThreadPos,
    error: null,
  };
}

export function parseImThreadMessagesResult(raw: PluginWorkbenchRpcResult | undefined): {
  chatId: string;
  threadId: string;
  source?: 'local' | 'remote' | 'merged';
  readonlyPreserved: boolean;
  replyCount: number;
  hasMore: boolean;
  nextCursor: string;
  rootMessage: ImMessage | null;
  messages: ImMessage[];
  latestThreadPos: number;
  recallWindowSeconds?: number;
  editWindowSeconds?: number;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return {
      chatId: '',
      threadId: '',
      readonlyPreserved: true,
      replyCount: 0,
      hasMore: false,
      nextCursor: '',
      rootMessage: null,
      messages: [],
      latestThreadPos: 0,
      error,
    };
  }
  const rootMessage = raw?.root_message ? normalizeMessage(raw.root_message) : null;
  const parsedMsgs = (Array.isArray(raw?.messages) ? raw.messages : [])
    .map(normalizeMessage)
    .filter((m): m is ImMessage => m !== null);
  // 话题回复优先按 threadPos 正序，缺失时回落发出时间从旧到新
  const orderedMsgs = [...parsedMsgs].sort((a, b) => {
    const pa = a.threadPos ?? 0;
    const pb = b.threadPos ?? 0;
    if (pa > 0 && pb > 0 && pa !== pb) return pa - pb;
    const ta = tsSeconds(a.createdAt) ?? 0;
    const tb = tsSeconds(b.createdAt) ?? 0;
    return ta - tb;
  });
  const latestThreadPos = orderedMsgs.reduce((mx, m) => Math.max(mx, m.threadPos ?? 0), 0);
  const replyCount = Math.max(orderedMsgs.length, Math.floor(asNum(raw?.reply_count) ?? 0));
  const rawSource = raw?.source;
  const source: 'local' | 'remote' | 'merged' | undefined =
    rawSource === 'local' || rawSource === 'remote' || rawSource === 'merged' ? rawSource : undefined;
  const recallWindowSeconds = normalizeOpWindowSeconds(raw?.recall_window_seconds);
  const editWindowSeconds = normalizeOpWindowSeconds(raw?.edit_window_seconds);
  return {
    chatId: asStr(raw?.chat_id),
    threadId: asStr(raw?.thread_id),
    ...(source ? { source } : {}),
    readonlyPreserved: raw?.readonly_preserved !== false,
    replyCount,
    hasMore: raw?.has_more === true,
    nextCursor: asStr(raw?.next_cursor),
    rootMessage,
    messages: orderedMsgs,
    latestThreadPos,
    ...(recallWindowSeconds !== undefined ? { recallWindowSeconds } : {}),
    ...(editWindowSeconds !== undefined ? { editWindowSeconds } : {}),
    error: null,
  };
}

function normalizeOptionalRpcBadge(raw: unknown): PluginWorkbenchBadge | null | undefined {
  if (raw === null) return null;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const o = raw as Record<string, unknown>;
  const text: string = typeof o.text === 'string' ? o.text.trim().slice(0, 8) : '';
  const tone: PluginWorkbenchBadgeTone | undefined =
    o.tone === 'fail' || o.tone === 'wait' || o.tone === 'accent' || o.tone === 'neutral'
      ? o.tone
      : undefined;
  if (!text && !tone) return null;
  return { ...(text ? { text } : {}), ...(tone ? { tone } : {}) };
}

export function parseImMarkReadResult(raw: PluginWorkbenchRpcResult | undefined): {
  ok: boolean;
  chatId: string;
  localReadPos?: number;
  effectiveUnreadCount?: number;
  totalUnmutedUnread?: number;
  hasBadge: boolean;
  badge?: PluginWorkbenchBadge | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { ok: false, chatId: '', hasBadge: false, error };
  }
  const localReadPos = asNum(raw?.local_read_pos);
  const effectiveUnreadCount = asNum(raw?.effective_unread_count);
  const totalUnmutedUnread = asNum(raw?.total_unmuted_unread);
  const hasBadgeKey: boolean = Boolean(raw && typeof raw === 'object' && 'badge' in raw);
  const badge = hasBadgeKey ? normalizeOptionalRpcBadge((raw as Record<string, unknown>).badge) : undefined;
  return {
    ok: raw?.ok !== false,
    chatId: asStr(raw?.chat_id),
    ...(localReadPos !== undefined && localReadPos >= 0 ? { localReadPos: Math.floor(localReadPos) } : {}),
    ...(effectiveUnreadCount !== undefined && effectiveUnreadCount >= 0
      ? { effectiveUnreadCount: Math.floor(effectiveUnreadCount) }
      : {}),
    ...(totalUnmutedUnread !== undefined && totalUnmutedUnread >= 0
      ? { totalUnmutedUnread: Math.floor(totalUnmutedUnread) }
      : {}),
    hasBadge: hasBadgeKey && badge !== undefined,
    ...(hasBadgeKey && badge !== undefined ? { badge } : {}),
    error: null,
  };
}

/** 将话题预览回复转成初始抽屉消息（点开抽屉 0ms 直出，绝不白屏） */
export function previewRepliesToMessages(previews: readonly ImThreadPreviewReply[], threadId: string): ImMessage[] {
  return previews.map((r) => ({
    msgId: r.msgId,
    sender: { ...r.sender },
    msgType: r.msgType || 'text',
    text: r.text,
    mentions: [],
    threadId,
    threadPos: r.threadPos,
    threadMsgType: 2,
    attachments: [],
    createdAt: r.createdAt,
    deleted: false,
    openUrl: null,
  }));
}

/** 本地乐观消红点：将目标会话在列表/置顶里的未读数、@ 提醒与脏圆点即时归零 */
export function applyLocalMarkReadToList(
  list: readonly ImChatSummary[],
  chatId: string,
  readPos?: number,
): ImChatSummary[] {
  let changed = false;
  const next = list.map((c: ImChatSummary) => {
    if (c.chatId !== chatId) return c;
    const nextReadPos = Math.max(c.localReadPos ?? 0, readPos ?? c.lastPos ?? 0);
    if (
      c.unreadCount === 0
      && (c.unreadAtCount ?? 0) === 0
      && c.unreadHint === 'none'
      && c.mention === 'none'
      && !c.dirty
      && (c.localReadPos ?? 0) >= nextReadPos
    ) {
      return c;
    }
    changed = true;
    return {
      ...c,
      unreadCount: 0,
      unreadAtCount: 0,
      unreadHint: 'none' as const,
      mention: 'none' as const,
      dirty: false,
      ...(nextReadPos > 0 ? { localReadPos: nextReadPos } : {}),
    };
  });
  return changed ? next : [...list];
}

/** 仅汇总非静音会话的有效未读红点总数（去重 chats 与 pinned，静音灰标不计入侧栏红点） */
export function computeUnmutedUnreadTotal(
  chats: readonly ImChatSummary[],
  pinned: readonly ImChatSummary[] = [],
): number {
  const seen = new Set<string>();
  let total = 0;
  for (const c of [...pinned, ...chats]) {
    if (seen.has(c.chatId)) continue;
    seen.add(c.chatId);
    if (c.muted) continue;
    if (c.unreadCount > 0) total += c.unreadCount;
    else if (c.unreadHint === 'dot') total += 1;
  }
  return total;
}

/**
 * 合并 markChatRead 的行快照来源：优先采用调用方传入的最新行（hint），并与当前列表行（stored）取较大未读数与消息位置。
 * 解决活跃会话收到新消息时，列表先被 applyReadFloors 乐观清零导致后续微任务 markChatRead 误判 hasUnread=false 的问题。
 */
export function mergeMarkReadSource(
  stored: ImChatSummary | undefined,
  hint: ImChatSummary | undefined,
): {
  hasUnread: boolean;
  prevUnread: number;
  prevUnreadAt?: number;
  prevHint: ImChatSummary['unreadHint'];
  prevMention: ImChatSummary['mention'];
  prevDirty: boolean;
  prevMuted: boolean;
  prevLocalReadPos: number;
  targetReadPos: number;
} {
  if (!stored && !hint) {
    return {
      hasUnread: false,
      prevUnread: 0,
      prevHint: 'none',
      prevMention: 'none',
      prevDirty: false,
      prevMuted: false,
      prevLocalReadPos: 0,
      targetReadPos: 0,
    };
  }
  const s = stored;
  const h = hint;
  const prevUnread: number = Math.max(s?.unreadCount ?? 0, h?.unreadCount ?? 0);
  const prevUnreadAt: number | undefined =
    h?.unreadAtCount !== undefined || s?.unreadAtCount !== undefined
      ? Math.max(s?.unreadAtCount ?? 0, h?.unreadAtCount ?? 0)
      : undefined;
  const prevHint: ImChatSummary['unreadHint'] =
    h?.unreadHint === 'count' || s?.unreadHint === 'count'
      ? 'count'
      : h?.unreadHint === 'dot' || s?.unreadHint === 'dot'
        ? 'dot'
        : 'none';
  const prevMention: ImChatSummary['mention'] =
    h?.mention === 'me' || s?.mention === 'me'
      ? 'me'
      : h?.mention === 'all' || s?.mention === 'all'
        ? 'all'
        : 'none';
  const prevDirty: boolean = Boolean(s?.dirty || h?.dirty);
  const prevMuted: boolean = h ? h.muted : Boolean(s?.muted);
  const hintHasUnread: boolean = Boolean(
    h && (h.unreadCount > 0 || h.unreadHint !== 'none' || h.dirty || h.mention !== 'none'),
  );
  // 若 hint 明确来自刚拉回的未读行，以 hint 的 localReadPos 为基准，避免已被本地乐观清零的 stored.localReadPos 盖住游标推进
  const prevLocalReadPos: number = hintHasUnread
    ? (h?.localReadPos ?? 0)
    : (h?.localReadPos ?? s?.localReadPos ?? 0);
  const maxLastPos: number = Math.max(s?.lastPos ?? 0, h?.lastPos ?? 0);
  const targetReadPos: number = Math.max(maxLastPos, prevLocalReadPos);
  const hasUnread: boolean =
    prevUnread > 0
    || prevHint !== 'none'
    || prevDirty
    || prevMention !== 'none'
    || (targetReadPos > 0 && targetReadPos > prevLocalReadPos);
  return {
    hasUnread,
    prevUnread,
    ...(prevUnreadAt !== undefined ? { prevUnreadAt } : {}),
    prevHint,
    prevMention,
    prevDirty,
    prevMuted,
    prevLocalReadPos,
    targetReadPos,
  };
}

/**
 * 计算页内「未读」「@我」Tab 的稳定角标计数：
 * - 优先读取后端 im.chats 响应的全量聚合 summary（默认只算非静音，跨 Tab 切换恒定不跳变）；
 * - 兼容旧后端回退：优先以「全部」视图快照为基线且过滤静音会话，不再按当前 Tab 分页子集现数。
 */
export function computeImTabCounts(opts: {
  summary?: ImChatsSummary | null;
  chats: readonly ImChatSummary[];
  pinned: readonly ImChatSummary[];
  allChats?: readonly ImChatSummary[];
  allPinned?: readonly ImChatSummary[];
  localClearedUnmutedIds?: ReadonlySet<string>;
  localClearedMentionIds?: ReadonlySet<string>;
}): { unreadChatsCount: number; mentionChatsCount: number } {
  const summary = opts.summary;
  const clearedUnread: number = opts.localClearedUnmutedIds?.size ?? 0;
  const clearedMention: number = opts.localClearedMentionIds?.size ?? 0;

  let unreadChatsCount: number;
  if (typeof summary?.unreadUnmutedChats === 'number') {
    unreadChatsCount = Math.max(0, summary.unreadUnmutedChats - clearedUnread);
  } else {
    const baseChats = opts.allChats && opts.allChats.length > 0 ? opts.allChats : opts.chats;
    const basePinned = opts.allPinned && opts.allPinned.length > 0 ? opts.allPinned : opts.pinned;
    const seen = new Set<string>();
    let n = 0;
    for (const c of [...basePinned, ...baseChats]) {
      if (seen.has(c.chatId)) continue;
      seen.add(c.chatId);
      if (c.muted) continue;
      if (c.unreadCount > 0 || c.unreadHint !== 'none' || c.dirty) n += 1;
    }
    unreadChatsCount = n;
  }

  let mentionChatsCount: number;
  if (typeof summary?.mentionUnmutedChats === 'number') {
    mentionChatsCount = Math.max(0, summary.mentionUnmutedChats - clearedMention);
  } else {
    const baseChats = opts.allChats && opts.allChats.length > 0 ? opts.allChats : opts.chats;
    const basePinned = opts.allPinned && opts.allPinned.length > 0 ? opts.allPinned : opts.pinned;
    const seen = new Set<string>();
    let n = 0;
    for (const c of [...basePinned, ...baseChats]) {
      if (seen.has(c.chatId)) continue;
      seen.add(c.chatId);
      if (c.muted) continue;
      if (c.mention !== 'none') n += 1;
    }
    mentionChatsCount = n;
  }

  return { unreadChatsCount, mentionChatsCount };
}

/** 仅提取群成员列表中当前视口可见窗口（默认约 12 人）的非空去重头像 key */
export function computeVisibleMemberAvatarKeys(
  members: readonly ImMember[],
  startIndex = 0,
  windowSize: number = IM_MEMBER_VISIBLE_AVATARS,
): string[] {
  if (!members.length) return [];
  const safeStart: number = Math.max(0, Math.min(members.length, Math.floor(startIndex)));
  const safeSize: number = Math.max(1, Math.floor(windowSize));
  const out: string[] = [];
  const seen = new Set<string>();
  const end: number = Math.min(members.length, safeStart + safeSize);
  for (let i = safeStart; i < end; i += 1) {
    const k: string = members[i].avatarKey;
    if (!k || seen.has(k)) continue;
    seen.add(k);
    out.push(k);
  }
  return out;
}

/** 最新页附带的话题新回复提示：比当前主时间线最新消息更新、且只在话题内显示的回复（按根合并） */
export interface ImThreadActivity {
  rootMsgId: string;
  threadId: string;
  rootTitle: string;
  latestMsgId: string;
  senderId: string;
  senderName: string;
  summary: string;
  createdAt: number | string;
  newReplyCount: number;
  replyCount: number;
}

function normalizeThreadActivity(raw: unknown): ImThreadActivity[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: ImThreadActivity[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const rootMsgId: string = asStr(o.root_msg_id);
    const threadId: string = asStr(o.thread_id) || rootMsgId;
    if (!threadId || seen.has(threadId)) continue;
    seen.add(threadId);
    const newReplyCount: number = Math.max(1, Math.floor(asNum(o.new_reply_count) ?? 1));
    const replyCount: number = Math.max(newReplyCount, Math.floor(asNum(o.reply_count) ?? newReplyCount));
    out.push({
      rootMsgId: rootMsgId || threadId,
      threadId,
      rootTitle: asStr(o.root_title),
      latestMsgId: asStr(o.latest_msg_id),
      senderId: asStr(o.sender_id),
      senderName: asStr(o.sender_name),
      summary: asStr(o.summary),
      createdAt: asTs(o.created_at),
      newReplyCount,
      replyCount,
    });
  }
  return out;
}

export function threadActivityDismissKey(item: ImThreadActivity): string {
  const tid: string = item.threadId || item.rootMsgId;
  const marker: string = item.latestMsgId || `${String(item.createdAt)}:${item.replyCount}`;
  return `${tid}\n${marker}`;
}

export function filterVisibleThreadActivity(
  items: readonly ImThreadActivity[],
  messages: readonly ImMessage[],
  dismissedKeys?: ReadonlySet<string>,
): ImThreadActivity[] {
  if (!items.length) return [];
  let newestMainSec: number | null = null;
  for (const m of messages) {
    if (m.localStatus === 'not_sent') continue;
    const sec: number | null = tsSeconds(m.createdAt);
    if (sec !== null && (newestMainSec === null || sec > newestMainSec)) {
      newestMainSec = sec;
    }
  }
  return items.filter((item: ImThreadActivity) => {
    if (dismissedKeys?.has(threadActivityDismissKey(item))) return false;
    const itemSec: number | null = tsSeconds(item.createdAt);
    if (itemSec !== null && newestMainSec !== null && itemSec <= newestMainSec) return false;
    return true;
  });
}

export function parseImMessagesResult(raw: PluginWorkbenchRpcResult | undefined): {
  chatId: string;
  messages: ImMessage[];
  nextCursor: string;
  hasMore: boolean;
  latestMsgId: string;
  aroundPos?: number;
  anchorMsgId: string;
  hasNewer: boolean;
  effectiveReadPos?: number;
  atMePos?: number;
  localMaxPos?: number;
  localReadPos?: number;
  effectiveUnreadCount?: number;
  readonlyPreserved: boolean;
  threadActivity?: ImThreadActivity[];
  recallWindowSeconds?: number;
  editWindowSeconds?: number;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return {
      chatId: '',
      messages: [],
      nextCursor: '',
      hasMore: false,
      latestMsgId: '',
      anchorMsgId: '',
      hasNewer: false,
      readonlyPreserved: true,
      error,
    };
  }
  const messages: ImMessage[] = orderMessages(
    (Array.isArray(raw?.messages) ? raw.messages : [])
      .map(normalizeMessage)
      .filter((m): m is ImMessage => m !== null),
  );
  const latestMsgId: string = asStr(raw?.latest_msg_id) || (messages.length ? messages[messages.length - 1].msgId : '');
  const rawAround = asNum(raw?.around_pos);
  const aroundPos: number | undefined = rawAround !== undefined && rawAround > 0 ? Math.floor(rawAround) : undefined;
  const rawObj = asObj(raw);
  const nonNegInt = (v: unknown): number | undefined => {
    const n = asNum(v);
    return n !== undefined && n >= 0 ? Math.floor(n) : undefined;
  };
  const effectiveReadPos = nonNegInt(rawObj.effective_read_pos);
  const atMePos = nonNegInt(rawObj.at_me_pos);
  const localMaxPos = nonNegInt(rawObj.local_max_pos);
  const localReadPos = nonNegInt(rawObj.local_read_pos);
  const effectiveUnreadCount = nonNegInt(rawObj.effective_unread_count);
  const recallWindowSeconds = normalizeOpWindowSeconds(rawObj.recall_window_seconds);
  const editWindowSeconds = normalizeOpWindowSeconds(rawObj.edit_window_seconds);
  const rawActivity: unknown = rawObj.thread_activity;
  return {
    chatId: asStr(raw?.chat_id),
    messages,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    latestMsgId,
    ...(aroundPos !== undefined ? { aroundPos } : {}),
    anchorMsgId: asStr(raw?.anchor_msg_id),
    hasNewer: raw?.has_newer === true,
    ...(effectiveReadPos !== undefined ? { effectiveReadPos } : {}),
    ...(atMePos !== undefined ? { atMePos } : {}),
    ...(localMaxPos !== undefined ? { localMaxPos } : {}),
    ...(localReadPos !== undefined ? { localReadPos } : {}),
    ...(effectiveUnreadCount !== undefined ? { effectiveUnreadCount } : {}),
    readonlyPreserved: raw?.readonly_preserved !== false,
    ...(Array.isArray(rawActivity) ? { threadActivity: normalizeThreadActivity(rawActivity) } : {}),
    ...(recallWindowSeconds !== undefined ? { recallWindowSeconds } : {}),
    ...(editWindowSeconds !== undefined ? { editWindowSeconds } : {}),
    error: null,
  };
}

export function parseImMembersResult(raw: PluginWorkbenchRpcResult | undefined): {
  members: ImMember[];
  total?: number;
  humanCount?: number;
  botCount?: number;
  truncated: boolean;
  truncatedNotice: string;
  nextCursor: string;
  hasMore: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { members: [], truncated: false, truncatedNotice: '', nextCursor: '', hasMore: false, error };
  }
  const members: ImMember[] = [];
  for (const item of Array.isArray(raw?.members) ? raw.members : []) {
    const o = asObj(item);
    const id: string = asStr(o.id);
    const name: string = asStr(o.name);
    if (!id || !name) continue;
    const alias: string = asStr(o.alias);
    const knownAvatarId = asImageId(o.avatar_image_id);
    members.push({
      id,
      name,
      kind: asStr(o.kind) === 'bot' ? 'bot' : 'user',
      subtitle: asStr(o.subtitle),
      avatarKey: asStr(o.avatar_key),
      ...(knownAvatarId ? { knownAvatarId } : {}),
      ...(alias ? { alias } : {}),
    });
  }
  const total: number | undefined = asNum(raw?.total);
  const humanCount: number | undefined = asNum(raw?.human_count);
  const botCount: number | undefined = asNum(raw?.bot_count);
  return {
    members,
    ...(total !== undefined ? { total } : {}),
    ...(humanCount !== undefined && humanCount >= 0 ? { humanCount: Math.floor(humanCount) } : {}),
    ...(botCount !== undefined && botCount >= 0 ? { botCount: Math.floor(botCount) } : {}),
    truncated: raw?.truncated === true || (typeof raw?.truncated === 'number' && raw.truncated > 0),
    truncatedNotice: asStr(raw?.truncated_notice),
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    error: null,
  };
}

export function parseImSearchResult(raw: PluginWorkbenchRpcResult | undefined): {
  contacts: ImContact[];
  chats: ImChatSummary[];
  messages: ImSearchMessageHit[];
  hasMore: boolean;
  truncated: boolean;
  fallback: boolean;
  source?: 'local' | 'remote' | 'merged';
  indexDelayNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return {
      contacts: [],
      chats: [],
      messages: [],
      hasMore: false,
      truncated: false,
      fallback: false,
      indexDelayNotice: '',
      error,
    };
  }
  const contactsParsed = parseImContactsResult(raw);
  const chatsParsed = parseImChatsSearchResult(raw);
  const messages: ImSearchMessageHit[] = [];
  const seenMsgs = new Set<string>();
  for (const item of Array.isArray(raw?.messages) ? raw.messages : []) {
    const o = asObj(item);
    const chatId: string = asStr(o.chat_id);
    const msgId: string = asStr(o.msg_id);
    const snippet: string = asStr(o.snippet) || asStr(o.text);
    if (!chatId || !snippet) continue;
    const dedupeKey = msgId ? `${chatId}\n${msgId}` : `${chatId}\n${snippet.slice(0, 64)}`;
    if (seenMsgs.has(dedupeKey)) continue;
    seenMsgs.add(dedupeKey);
    const senderObj = asObj(o.sender);
    const rawChatType = asStr(o.chat_type);
    const chatType: ImSearchMessageHit['chatType'] =
      rawChatType === 'dm' || rawChatType === 'topic' ? rawChatType : 'group';
    const chatTitle: string = asStr(o.chat_title) || asStr(o.chat_name) || chatId;
    const rawMatch = asStr(o.source) || asStr(o.match_source);
    const rawPos = asNum(o.position) ?? asNum(o.pos);
    const hitThreadId: string = asStr(o.thread_id) || asStr(o.threadId);
    const knownAvatarId = asImageId(o.chat_avatar_image_id) || asImageId(o.avatar_image_id);
    messages.push({
      msgId: msgId || dedupeKey,
      chatId,
      chatTitle,
      chatType,
      chatAvatarKey: asStr(o.chat_avatar_key) || asStr(o.avatar_key),
      ...(knownAvatarId ? { knownAvatarId } : {}),
      chatAvatarFallback: asStr(o.chat_avatar_fallback) || fallbackChar(chatTitle),
      senderName: asStr(o.sender_name) || asStr(senderObj.name),
      snippet: snippet.length > 220 ? `${snippet.slice(0, 219)}…` : snippet,
      ...(rawPos !== undefined && rawPos > 0 ? { pos: Math.floor(rawPos) } : {}),
      ...(hitThreadId ? { threadId: hitThreadId } : {}),
      createdAt: asTs(o.created_at),
      openUrl: safeHttpsUrl(asStr(o.open_url)),
      ...(rawMatch === 'local' || rawMatch === 'remote' ? { matchSource: rawMatch } : {}),
    });
  }
  const rawSource = raw?.source;
  const source: 'local' | 'remote' | 'merged' | undefined =
    rawSource === 'local' || rawSource === 'remote' || rawSource === 'merged' ? rawSource : undefined;
  return {
    contacts: contactsParsed.contacts,
    chats: chatsParsed.chats,
    messages,
    hasMore: raw?.has_more === true,
    truncated: raw?.truncated === true,
    fallback: raw?.fallback === true,
    ...(source ? { source } : {}),
    indexDelayNotice: asStr(raw?.index_delay_notice) || contactsParsed.indexDelayNotice || chatsParsed.indexDelayNotice,
    error: null,
  };
}

/** 归一化三态发信回执：超时或非结构化异常一律归为 UNCERTAIN 且禁止自动重发 */
export function parseImSendResult(
  raw: PluginImSendResult | undefined,
  phase: 'done' | 'failed' | 'unsent' | 'timeout',
  fallbackMessage = '',
): {
  outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
  msgId: string;
  msgIds?: string[];
  sentCount?: number;
  failedCount?: number;
  chatId: string;
  threadId?: string;
  replyCount?: number;
  createdAt: number | string;
  replayed: boolean;
  retryable: boolean;
  message?: ImMessage;
  thread?: ImThreadSummary;
  chatSummary?: ImChatSummary;
  error: ImRpcErrorInfo | null;
} {
  if (phase === 'unsent') {
    return {
      outcome: 'NOT_SENT',
      msgId: '',
      chatId: '',
      createdAt: '',
      replayed: false,
      retryable: true,
      error: {
        errorCode: 'network_unsent',
        errorText: fallbackMessage || '请求未发到服务端，可以重试',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  if (phase === 'timeout' || !raw || typeof raw !== 'object') {
    return {
      outcome: 'UNCERTAIN',
      msgId: '',
      chatId: '',
      createdAt: '',
      replayed: false,
      retryable: false,
      error: {
        errorCode: phase === 'timeout' ? 'send_timeout' : 'send_uncertain',
        errorText: fallbackMessage || '不确定发出去没有，请勿盲目重发，等几秒看消息有没有出现',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN' =
    raw.outcome === 'SENT' || raw.outcome === 'NOT_SENT' || raw.outcome === 'UNCERTAIN'
      ? raw.outcome
      : 'UNCERTAIN';
  const err = outcome === 'SENT' ? null : (extractRpcError(raw) ?? {
    errorCode: raw.error_code || (outcome === 'NOT_SENT' ? 'send_not_sent' : 'send_uncertain'),
    errorText: raw.error_text || fallbackMessage || (outcome === 'NOT_SENT' ? '消息未发出' : '发送状态不确定，请勿盲目重发'),
    missingScopes: Array.isArray(raw.missing_scopes) ? raw.missing_scopes : [],
    reauthHint: raw.reauth_hint || '',
    isPermissionOrAuth: raw.error_code === 'permission_denied' || raw.error_code === 'auth_expired',
  });
  const msgIds: string[] = Array.isArray(raw.msg_ids)
    ? raw.msg_ids.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((s: string) => s.trim())
    : [];
  const sentCount = asNum(raw.sent_count);
  const failedCount = asNum(raw.failed_count);
  const echoedMessage: ImMessage | null = outcome === 'SENT' && raw.message ? normalizeMessage(raw.message) : null;
  const echoedThread: ImThreadSummary | null = outcome === 'SENT' && raw.thread ? normalizeThreadSummary(raw.thread) : null;
  const echoedChatSummary: ImChatSummary | null = outcome === 'SENT' && raw.chat_summary ? normalizeChat(raw.chat_summary) : null;
  const threadId: string = asStr(raw.thread_id) || echoedThread?.threadId || echoedMessage?.threadId || '';
  const replyCount = asNum(raw.reply_count);
  return {
    outcome,
    msgId: asStr(raw.msg_id) || msgIds[0] || echoedMessage?.msgId || echoedThread?.rootMsgId || '',
    ...(msgIds.length ? { msgIds } : {}),
    ...(sentCount !== undefined ? { sentCount: Math.max(0, Math.floor(sentCount)) } : {}),
    ...(failedCount !== undefined ? { failedCount: Math.max(0, Math.floor(failedCount)) } : {}),
    chatId: asStr(raw.chat_id) || echoedChatSummary?.chatId || '',
    ...(threadId ? { threadId } : {}),
    ...(replyCount !== undefined && replyCount >= 0 ? { replyCount: Math.floor(replyCount) } : {}),
    createdAt: asTs(raw.created_at) || echoedMessage?.createdAt || '',
    replayed: raw.replayed === true,
    retryable: outcome === 'NOT_SENT' ? raw.retryable === true : false,
    ...(echoedMessage ? { message: echoedMessage } : {}),
    ...(echoedThread ? { thread: echoedThread } : {}),
    ...(echoedChatSummary ? { chatSummary: echoedChatSummary } : {}),
    error: err,
  };
}

/** 将发信回执携带的会话摘要原地合入列表顶部，避免发后补拉完整会话列表 */
export function applySentChatSummary(
  chats: readonly ImChatSummary[],
  summary: ImChatSummary,
): ImChatSummary[] {
  const existing = chats.find((c: ImChatSummary) => c.chatId === summary.chatId);
  const merged: ImChatSummary = existing
    ? {
        ...existing,
        ...summary,
        title: summary.title && summary.title !== summary.chatId ? summary.title : existing.title,
        subtitle: summary.subtitle || existing.subtitle,
        avatarKey: summary.avatarKey || existing.avatarKey,
        avatarFallback: existing.avatarFallback || summary.avatarFallback,
        memberCount: summary.memberCount ?? existing.memberCount,
        peerId: summary.peerId || existing.peerId,
        peerKind: summary.peerKind || existing.peerKind,
        ...((summary.openChatId || existing.openChatId) ? { openChatId: summary.openChatId || existing.openChatId } : {}),
        ...((summary.peerOpenId || existing.peerOpenId) ? { peerOpenId: summary.peerOpenId || existing.peerOpenId } : {}),
        muted: existing.muted,
        external: existing.external,
        openUrl: summary.openUrl || existing.openUrl,
        lastMessageInThread: summary.lastMessageInThread ? true : undefined,
      }
    : summary;
  return [merged, ...chats.filter((c: ImChatSummary) => c.chatId !== summary.chatId)];
}

function tsSeconds(v: number | string | undefined): number | null {
  if (typeof v === 'number' && Number.isFinite(v) && v > 0) return v > 1e12 ? v / 1000 : v;
  if (typeof v === 'string' && v.trim()) {
    const n: number = Number(v);
    if (Number.isFinite(n) && n > 0) return n > 1e12 ? n / 1000 : n;
    const parsed: number = Date.parse(v);
    if (Number.isFinite(parsed)) return parsed / 1000;
  }
  return null;
}

function sameWords(a: string, b: string): boolean {
  const norm = (t: string): string => t.replace(/\s+/gu, ' ').trim();
  if (norm(a) === norm(b)) return true;
  // 有的平台回流时把 @ 改写成别的样子，去掉 @词 再比一次
  const bare = (t: string): string => norm(t.replace(/@[^\s@]+/gu, ''));
  return Boolean(bare(a)) && bare(a) === bare(b);
}

/** 本页刚发、还挂着本地发送态的临时气泡（未发出的不算：它确实没到服务端） */
function isPendingLocal(m: ImMessage): boolean {
  return m.localStatus === 'sending' || m.localStatus === 'sent' || m.localStatus === 'uncertain';
}

/**
 * 找出被服务端真消息“认领”的本地临时气泡：同 msgId、服务端回显同一个 client_msg_id，
 * 或者是自己发的、文字一样、时间不早于本地气泡两分钟以上。每条服务端消息只认领一条。
 */
function claimedLocals(existing: readonly ImMessage[], incoming: readonly ImMessage[]): Set<string> {
  const claimed = new Set<string>();
  const used = new Set<string>();
  for (const local of existing) {
    if (!isPendingLocal(local)) continue;
    const localTs: number | null = tsSeconds(local.createdAt);
    const hit: ImMessage | undefined = incoming.find((m: ImMessage) => {
      if (used.has(m.msgId) || m.localStatus) return false;
      if (m.msgId === local.msgId) return true;
      if (m.clientMsgId && local.clientMsgId) return m.clientMsgId === local.clientMsgId;
      if (!m.sender.isSelf || !sameWords(m.text, local.text)) return false;
      const ts: number | null = tsSeconds(m.createdAt);
      return localTs === null || ts === null || ts >= localTs - 120;
    });
    if (!hit) continue;
    used.add(hit.msgId);
    claimed.add(local.msgId);
  }
  return claimed;
}

/**
 * 合并消息列表，按 msgId 去重：
 * - replace：换成服务端这一页，本地还没被认领的临时气泡留在末尾；
 * - prepend：上拉加载的更早历史放前面；
 * - append：增量新消息追加到末尾，同 msgId 的就地更新；
 * 三种都会先把服务端已经带回来的本地临时气泡删掉，避免“我”和本人姓名两条一样的气泡。
 */
/** 服务端重拉消息未带 read_state 时，保留本地已通过 im_read_state 补齐的已读状态，避免已读绿环闪烁 */
function preserveKnownReadState(
  existing: readonly ImMessage[],
  incoming: readonly ImMessage[],
): ImMessage[] {
  if (!existing.length || !incoming.length) return [...incoming];
  const prevById = new Map<string, ImReadState>();
  for (const m of existing) {
    if (m.readState && !m.deleted) prevById.set(m.msgId, m.readState);
  }
  if (!prevById.size) return [...incoming];
  return incoming.map((m: ImMessage) => {
    if (m.deleted || m.readState) return m;
    const known = prevById.get(m.msgId);
    return known ? { ...m, readState: known } : m;
  });
}

export function mergeMessages(
  existing: readonly ImMessage[],
  incoming: readonly ImMessage[],
  mode: 'replace' | 'prepend' | 'append',
): ImMessage[] {
  if (mode === 'prepend') {
    const existingIds = new Set<string>(existing.map((m: ImMessage) => m.msgId));
    const older: ImMessage[] = incoming.filter((m: ImMessage) => !existingIds.has(m.msgId));
    return orderMessages([...older, ...existing]);
  }
  const safeIncoming: ImMessage[] = preserveKnownReadState(existing, incoming);
  const claimed: Set<string> = claimedLocals(existing, safeIncoming);
  const kept: ImMessage[] = existing.filter((m: ImMessage) => !claimed.has(m.msgId));
  if (mode === 'replace') {
    const incomingIds = new Set<string>(safeIncoming.map((m: ImMessage) => m.msgId));
    const localKeep: ImMessage[] = kept.filter((m: ImMessage) => m.localStatus && !incomingIds.has(m.msgId));
    return orderMessages(dedupeOrdered([...safeIncoming, ...localKeep]));
  }
  if (!safeIncoming.length) return kept;
  const incomingById = new Map<string, ImMessage>(safeIncoming.map((m: ImMessage) => [m.msgId, m]));
  const updated: ImMessage[] = kept.map((m: ImMessage) => incomingById.get(m.msgId) ?? m);
  const seen = new Set<string>(updated.map((m: ImMessage) => m.msgId));
  const fresh: ImMessage[] = safeIncoming.filter((m: ImMessage) => !seen.has(m.msgId));
  // 新消息插到本地临时气泡前面：没认领的临时气泡始终贴在最下面
  return orderMessages([...updated, ...fresh]);
}

/**
 * 切回有缓存的会话后，后台拉到的最新一页和缓存合并：
 * 和缓存有重叠就保留缓存里更早的部分（已经翻过的历史不丢），没有重叠说明中间断了档，整页换新。
 */
export function mergeRefresh(
  cached: readonly ImMessage[],
  latest: readonly ImMessage[],
): { messages: ImMessage[]; keptOlder: boolean } {
  if (!latest.length) return { messages: [...cached], keptOlder: true };
  const safeLatest: ImMessage[] = preserveKnownReadState(cached, latest);
  const claimed: Set<string> = claimedLocals(cached, safeLatest);
  const kept: ImMessage[] = cached.filter((m: ImMessage) => !claimed.has(m.msgId));
  const locals: ImMessage[] = kept.filter((m: ImMessage) => Boolean(m.localStatus));
  const server: ImMessage[] = kept.filter((m: ImMessage) => !m.localStatus);
  const latestIds = new Set<string>(safeLatest.map((m: ImMessage) => m.msgId));
  const overlapAt: number = server.findIndex((m: ImMessage) => latestIds.has(m.msgId));
  if (overlapAt === -1) return { messages: orderMessages(dedupeOrdered([...safeLatest, ...locals])), keptOlder: false };
  return { messages: orderMessages(dedupeOrdered([...server.slice(0, overlapAt), ...safeLatest, ...locals])), keptOlder: true };
}

/**
 * 切回有缓存会话并携带 after_msg_id 增量拉取时的合并：
 * - 返回空数组：无新消息，保留全部缓存；
 * - 与缓存有重叠（旧插件忽略 after_msg_id 返回整页，或有消息编辑）：复用 mergeRefresh 保留更早历史；
 * - 无重叠且条数小于单页上限：纯增量新消息，直接追加到缓存尾部并保留更早历史；
 * - 无重叠且达到单页上限：离开期间消息超出一整页，视为断档换新页。
 */
export function mergeIncrementalRefresh(
  cached: readonly ImMessage[],
  incoming: readonly ImMessage[],
  pageLimit = 30,
): { messages: ImMessage[]; keptOlder: boolean } {
  if (!incoming.length) return { messages: [...cached], keptOlder: true };
  const incomingIds = new Set<string>(incoming.map((m: ImMessage) => m.msgId));
  const hasOverlap: boolean = cached.some((m: ImMessage) => !m.localStatus && incomingIds.has(m.msgId));
  if (hasOverlap) return mergeRefresh(cached, incoming);
  if (incoming.length < pageLimit) {
    return { messages: mergeMessages(cached, incoming, 'append'), keptOlder: true };
  }
  return mergeRefresh(cached, incoming);
}

/**
 * 消息按发出时间从旧到新稳定排序：同一时刻保持原来的先后，没有时间的跟在它前一条后面；本页刚发的临时气泡始终在最后。
 * 插件一页给的是从新到旧还是从旧到新都一样画对。
 */
export function orderMessages(list: readonly ImMessage[]): ImMessage[] {
  const server: ImMessage[] = list.filter((m: ImMessage) => !m.localStatus);
  const locals: ImMessage[] = list.filter((m: ImMessage) => Boolean(m.localStatus));
  let carry: number = Number.NEGATIVE_INFINITY;
  const keyed = server.map((m: ImMessage, i: number) => {
    const ts: number | null = tsSeconds(m.createdAt);
    if (ts !== null) carry = ts;
    return { m, i, ts: ts ?? carry };
  });
  keyed.sort((a, b) => a.ts - b.ts || a.i - b.i);
  return [...keyed.map((k) => k.m), ...locals];
}

function dedupeOrdered(list: readonly ImMessage[]): ImMessage[] {
  const seen = new Set<string>();
  const out: ImMessage[] = [];
  for (const m of list) {
    if (seen.has(m.msgId)) continue;
    seen.add(m.msgId);
    out.push(m);
  }
  return out;
}

export interface ImThreadCache {
  messages: ImMessage[];
  nextCursor: string;
  hasMore: boolean;
  latestMsgId: string;
}

export interface ImTopicThreadsCache {
  threads: ImThreadSummary[];
  systemNotices: ImSystemNotice[];
  nextCursor: string;
  hasMore: boolean;
  latestThreadPos: number;
}

export interface ImThreadDetailCache {
  threadId: string;
  rootMessage: ImMessage | null;
  messages: ImMessage[];
  replyCount: number;
  nextCursor: string;
  hasMore: boolean;
  latestThreadPos: number;
}

export interface ImListCache {
  chats: ImChatSummary[];
  folders: ImFolder[];
  pinned: ImChatSummary[];
  pinnedTotal?: number;
  summary?: ImChatsSummary;
  nextCursor: string;
  hasMore: boolean;
  rev: string;
}

/** 列表缓存按“哪个视图”记：一种筛选，或者某个文件夹里面 */
export function imListView(filter: ImChatFilter, folderId = ''): string {
  return folderId ? `folder:${folderId}` : filter;
}

/** 每个聊天应用最多记住多少个会话的消息 */
export const IM_THREAD_CACHE_MAX = 60;
/** 最多记住多少条头像或聊天图片的网页图片编号（与 IndexedDB 持久化映射上限对齐） */
export const IM_MEDIA_CACHE_MAX = 2000;
export const IM_IDB_MEDIA_MAP_MAX = 2000;

/** 聊天图片送上网页后的编号和尺寸（按 /api/images/:id 取） */
export interface ImMediaImage {
  id: string;
  w: number;
  h: number;
  savedAt?: number;
}

/** 聊天普通文件/音视频送上网页后的编号与元信息（按 /api/uploads/:id/download 下载或 ?inline=1 行内播放） */
export interface ImMediaFile {
  fileId: string;
  name: string;
  mime: string;
  size: number;
  playable?: boolean;
}

export function parseImMediaFileResult(raw: PluginWorkbenchRpcResult | undefined): {
  file: ImMediaFile | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { file: null, error };
  const fileId: string = asStr(raw?.file_id);
  if (!/^[0-9a-f]{16,64}$/u.test(fileId)) {
    return {
      file: null,
      error: { errorCode: 'bad_result', errorText: '文件没取到', missingScopes: [], reauthHint: '', isPermissionOrAuth: false },
    };
  }
  const rawObj = asObj(raw);
  return {
    file: {
      fileId,
      name: asStr(raw?.name) || '文件',
      mime: asStr(raw?.mime) || 'application/octet-stream',
      size: Math.max(0, Math.floor(asNum(raw?.size) ?? 0)),
      ...(rawObj.playable === true ? { playable: true } : {}),
    },
    error: null,
  };
}

export function mediaKey(
  appKey: string,
  chatId: string,
  msgId: string,
  resourceKey: string,
  variant?: ImMediaVariant,
): string {
  const base = [appKey, chatId, msgId, resourceKey].join('\n');
  return variant === 'full' ? `${base}\nfull` : base;
}

/** im_media 回执：拿到图片编号，或者一句为什么没拿到（限流时带建议的重试秒数） */
export function parseImMediaResult(raw: PluginWorkbenchRpcResult | undefined): {
  image: ImMediaImage | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { image: null, error };
  const id: string = asStr(raw?.image_id);
  if (!/^[0-9a-f]{16,64}$/u.test(id)) {
    return {
      image: null,
      error: { errorCode: 'bad_result', errorText: '图片没取到', missingScopes: [], reauthHint: '', isPermissionOrAuth: false },
    };
  }
  return { image: { id, w: Math.max(0, asNum(raw?.w) ?? 0), h: Math.max(0, asNum(raw?.h) ?? 0) }, error: null };
}

/** im_avatars 回执：换到的头像（key → 网页图片编号）和这次没换到的 key */
export function parseImAvatarsResult(raw: PluginWorkbenchRpcResult | undefined): {
  avatars: Map<string, string>;
  missing: string[];
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  const avatars = new Map<string, string>();
  if (error) return { avatars, missing: [], error };
  const o = asObj(raw);
  for (const item of Array.isArray(o.avatars) ? o.avatars : []) {
    const row = asObj(item);
    const key: string = asStr(row.key);
    const id: string = asStr(row.image_id);
    if (key && /^[0-9a-f]{16,64}$/u.test(id)) avatars.set(key, id);
  }
  const missing: string[] = (Array.isArray(o.missing) ? o.missing : [])
    .filter((k: unknown): k is string => typeof k === 'string' && k.trim().length > 0);
  return { avatars, missing, error: null };
}

/** im_merge_forward 回执：递归展开合并转发里的子消息列表（支持 truncated / depth_limited 提示） */
export function parseImMergeForwardResult(raw: PluginWorkbenchRpcResult | undefined): {
  title: string;
  messages: ImMessage[];
  truncated: boolean;
  depthLimited: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { title: '', messages: [], truncated: false, depthLimited: false, error };
  }
  const messages: ImMessage[] = orderMessages(
    (Array.isArray(raw?.messages) ? raw.messages : [])
      .map(normalizeMessage)
      .filter((m): m is ImMessage => m !== null),
  );
  return {
    title: asStr(raw?.title),
    messages,
    truncated: raw?.truncated === true,
    depthLimited: raw?.depth_limited === true,
    error: null,
  };
}

/** im_emojis 回执：官方小表情 key → 网页图片编号映射与缺失列表 */
export function parseImEmojisResult(raw: PluginWorkbenchRpcResult | undefined): {
  emojis: Map<string, ImEmojiAsset>;
  missing: string[];
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  const emojis = new Map<string, ImEmojiAsset>();
  if (error) return { emojis, missing: [], error };
  const o = asObj(raw);
  for (const item of Array.isArray(o.emojis) ? o.emojis : []) {
    const row = asObj(item);
    const key: string = asStr(row.key);
    const imageId: string = asStr(row.image_id);
    if (!key || !/^[0-9a-f]{16,64}$/u.test(imageId)) continue;
    const label: string = asStr(row.label);
    emojis.set(key, { key, imageId, ...(label ? { label } : {}) });
  }
  const missing: string[] = (Array.isArray(o.missing) ? o.missing : [])
    .filter((k: unknown): k is string => typeof k === 'string' && k.trim().length > 0)
    .map((k: string) => k.trim());
  return { emojis, missing, error: null };
}

function normalizeReadUsers(raw: unknown): ImReadUser[] {
  if (!Array.isArray(raw)) return [];
  const out: ImReadUser[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const o = asObj(item);
    const id: string = asStr(o.id);
    const name: string = asStr(o.name);
    if (!id || !name || seen.has(id)) continue;
    seen.add(id);
    const knownAvatarId = asImageId(o.avatar_image_id);
    out.push({ id, name, avatarKey: asStr(o.avatar_key), ...(knownAvatarId ? { knownAvatarId } : {}) });
  }
  return out;
}

/** im_read_state 回执：兼容批量已读计数（states）与单条消息已读/未读成员分页（read_users / unread_users） */
export function parseImReadStateResult(raw: PluginWorkbenchRpcResult | undefined): {
  states: ImMessageReadState[];
  readUsers: ImReadUser[];
  unreadUsers: ImReadUser[];
  hasReadUsers: boolean;
  hasUnreadUsers: boolean;
  nextCursor: string;
  hasMore: boolean;
  truncated: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return {
      states: [],
      readUsers: [],
      unreadUsers: [],
      hasReadUsers: false,
      hasUnreadUsers: false,
      nextCursor: '',
      hasMore: false,
      truncated: false,
      error,
    };
  }
  const states: ImMessageReadState[] = [];
  const seenMsg = new Set<string>();
  for (const item of Array.isArray(raw?.states) ? raw.states : []) {
    const o = asObj(item);
    const msgId: string = asStr(o.msg_id);
    const st = normalizeReadState(o);
    if (!msgId || !st || seenMsg.has(msgId)) continue;
    seenMsg.add(msgId);
    states.push({ msgId, ...st });
  }
  const hasReadUsers: boolean = Array.isArray(raw?.read_users);
  const hasUnreadUsers: boolean = Array.isArray(raw?.unread_users);
  return {
    states,
    readUsers: normalizeReadUsers(raw?.read_users),
    unreadUsers: normalizeReadUsers(raw?.unread_users),
    hasReadUsers,
    hasUnreadUsers,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    truncated: raw?.truncated === true,
    error: null,
  };
}

/** 将撤回/编辑/转发的边界错误码统一翻译为易懂大白话（优先保留含具体中文原因的服务端提示） */
export function formatImWriteError(
  action: 'recall' | 'edit' | 'forward',
  errorCode: string,
  rawText = '',
): string {
  const code: string = (errorCode || '').trim().toLowerCase();
  const rawTrim: string = (rawText || '').trim();
  const text: string = rawTrim === '请求暂时没成功' ? '' : rawTrim;
  const hasCjk: boolean = /[\u4e00-\u9fff]/u.test(text);
  const verb: string = action === 'recall' ? '撤回' : action === 'edit' ? '编辑' : '转发';

  if (code === 'uncertain') {
    if (hasCjk && text.includes('核对')) return text;
    return `${verb}结果不确定，请去原会话核对后再操作，切勿盲目重试`;
  }
  if (code === 'not_own_message') {
    return hasCjk ? text : `只能${verb}自己发出的消息`;
  }
  if (code === 'window_expired') {
    return hasCjk ? text : `已超过 24 小时可${verb}时间，无法再${verb}`;
  }
  if (code === 'refused') {
    return hasCjk ? text : `当前消息不支持${verb}，或已被对方会话拒绝`;
  }
  if (code === 'bad_request' || code === 'invalid_params') {
    return hasCjk ? text : `${verb}内容或参数不符合要求，请调整后再试`;
  }
  if (hasCjk) return text;
  if (text && !/^[a-z0-9_.-]+$/iu.test(text)) return text;
  return action === 'forward' ? '转发失败，消息未发出，可调整后手动重发' : `消息未能${verb}`;
}

/** im_recall 回执：严守不确定态（timeout / error_code==='uncertain'）清晰提示，绝不自动重试 */
export function parseImRecallResult(
  raw: PluginWorkbenchRpcResult | undefined,
  phase: 'done' | 'failed' | 'unsent' | 'timeout',
  fallbackMessage = '',
): {
  ok: boolean;
  uncertain: boolean;
  msgId: string;
  deleted: boolean;
  error: ImRpcErrorInfo | null;
} {
  if (phase === 'unsent') {
    return {
      ok: false,
      uncertain: false,
      msgId: '',
      deleted: false,
      error: {
        errorCode: 'network_unsent',
        errorText: fallbackMessage || '撤回请求未发出，请检查网络后重试',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  if (phase === 'timeout' || !raw || typeof raw !== 'object') {
    return {
      ok: false,
      uncertain: true,
      msgId: '',
      deleted: false,
      error: {
        errorCode: 'uncertain',
        errorText: formatImWriteError('recall', 'uncertain', fallbackMessage),
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const err = extractRpcError(raw);
  const ok: boolean = raw.ok === true && !err;
  if (ok) {
    return {
      ok: true,
      uncertain: false,
      msgId: asStr(raw.msg_id),
      deleted: raw.deleted !== false,
      error: null,
    };
  }
  const errorCode: string = err?.errorCode || 'recall_failed';
  const isUncertain: boolean = errorCode === 'uncertain';
  const rawErrText: string = asStr(raw.error_text) || fallbackMessage;
  return {
    ok: false,
    uncertain: isUncertain,
    msgId: asStr(raw.msg_id),
    deleted: false,
    error: {
      ...(err ?? { missingScopes: [], reauthHint: '', isPermissionOrAuth: false }),
      errorCode,
      errorText: formatImWriteError('recall', errorCode, rawErrText),
    },
  };
}

/** im_edit 回执：返回更新后的消息或明确错误；不确定态提示去原会话核对，绝不自动重试 */
export function parseImEditResult(
  raw: PluginWorkbenchRpcResult | undefined,
  phase: 'done' | 'failed' | 'unsent' | 'timeout',
  fallbackMessage = '',
): {
  ok: boolean;
  uncertain: boolean;
  msgId: string;
  isEdited: boolean;
  message?: ImMessage;
  error: ImRpcErrorInfo | null;
} {
  if (phase === 'unsent') {
    return {
      ok: false,
      uncertain: false,
      msgId: '',
      isEdited: false,
      error: {
        errorCode: 'network_unsent',
        errorText: fallbackMessage || '编辑请求未发出，请检查网络后重试',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  if (phase === 'timeout' || !raw || typeof raw !== 'object') {
    return {
      ok: false,
      uncertain: true,
      msgId: '',
      isEdited: false,
      error: {
        errorCode: 'uncertain',
        errorText: formatImWriteError('edit', 'uncertain', fallbackMessage),
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const err = extractRpcError(raw);
  const ok: boolean = raw.ok === true && !err;
  if (ok) {
    const editedMsg = raw.message ? normalizeMessage(raw.message) : null;
    return {
      ok: true,
      uncertain: false,
      msgId: asStr(raw.msg_id) || editedMsg?.msgId || '',
      isEdited: raw.is_edited !== false,
      ...(editedMsg ? { message: editedMsg } : {}),
      error: null,
    };
  }
  const errorCode: string = err?.errorCode || 'edit_failed';
  const isUncertain: boolean = errorCode === 'uncertain';
  const rawErrText: string = asStr(raw.error_text) || fallbackMessage;
  return {
    ok: false,
    uncertain: isUncertain,
    msgId: asStr(raw.msg_id),
    isEdited: false,
    error: {
      ...(err ?? { missingScopes: [], reauthHint: '', isPermissionOrAuth: false }),
      errorCode,
      errorText: formatImWriteError('edit', errorCode, rawErrText),
    },
  };
}

const WEEKDAYS: readonly string[] = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];

/** 会话列表右上角的时间：今天写时分，昨天写“昨天”，一周内写星期几，今年写几月几日，更早写年/月/日（上海时间） */
export function listWhen(ts: number | string, nowSec: number = Date.now() / 1000): string {
  const sec: number | null = tsSeconds(ts);
  if (sec === null) return '';
  const day: string = dayKey(sec);
  if (day === dayKey(nowSec)) return shortWhen(sec, nowSec);
  if (day === dayKey(nowSec - 86400)) return '昨天';
  const [y, m, d] = day.split('-').map(Number);
  const [ny, nm, nd] = dayKey(nowSec).split('-').map(Number);
  const daysAgo: number = Math.round((Date.UTC(ny, nm - 1, nd) - Date.UTC(y, m - 1, d)) / 86400000);
  if (daysAgo > 1 && daysAgo < 7) return WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
  return y === ny ? `${m}月${d}日` : `${y}/${m}/${d}`;
}

/** 会话行第二行：群里写“发送人：摘要”，私聊只写摘要；没有最后一条时空着，不拿群简介凑 */
export function chatPreview(c: ImChatSummary): string {
  if (!c.lastSnippet) return '';
  return c.chatType !== 'dm' && c.lastSenderName ? `${c.lastSenderName}：${c.lastSnippet}` : c.lastSnippet;
}

/** 文件夹行第二行：几个会话 @ 了你（红字）和几个会话有新消息 */
export function folderPreview(f: ImFolder): { mention: string; rest: string } {
  const mention: string = f.mentionChats > 0 ? `[${f.mentionChats}个会话有人@你]` : '';
  const rest: string = f.unreadChats > 0 ? `${f.unreadChats}个会话有新消息` : mention ? '' : '没有新消息';
  return { mention, rest };
}

/** 消息正文只是附件占位（如“[图片]”）时，图片或附件卡已经说明了，正文不再重复画 */
export function isAttachmentPlaceholder(text: string, attachments: readonly ImAttachment[]): boolean {
  return attachments.length > 0 && /^\[[^\]\n]{1,12}\]$/u.test(text.trim());
}

/** 按 (account_id, appKey) 构造聊天缓存隔离键 */
export function imCacheScope(accountId: string | undefined, appKey: string): string {
  const acct = (accountId ?? '').trim() || 'default';
  return `${acct}\n${appKey}`;
}

/** 轻量 IndexedDB 热缓存硬上限：24 MiB、最近 Top 60 会话、每会话最近 30 条脱敏文本与图片/表情映射 */
export const IM_IDB_MAX_BYTES = 24 * 1024 * 1024;
export const IM_IDB_TOP_THREADS = 60;
export const IM_IDB_MSGS_PER_THREAD = 30;
const IM_IDB_ENTRY_MAX_BYTES = 512 * 1024;
const IM_IDB_NAME = 'covey_im_hot_cache_v1';
const IM_IDB_STORE = 'entries';

/** IndexedDB 持久化的头像与聊天图片映射（单 scope 合计最多 2000 条，带 7 天过期时间戳） */
export interface ImMediaMapCache {
  avatars: Array<[string, string]>;
  media: Array<[string, ImMediaImage]>;
  avatarSavedAt?: Record<string, number>;
  savedAt?: number;
}

/** IndexedDB 持久化的官方小表情映射（独立存储避免挤压头像与图片配额） */
export interface ImEmojiMapCache {
  emojis: ImEmojiAsset[];
  savedAt?: number;
}

type ImIdbKind = 'list' | 'thread' | 'topics' | 'media_map' | 'emoji_map';
type ImIdbPayload = ImListCache | ImThreadCache | ImTopicThreadsCache | ImMediaMapCache | ImEmojiMapCache;

function isImMediaExpired(savedAt: number | undefined, nowMs: number): boolean {
  return typeof savedAt === 'number' && savedAt > 0 && nowMs - savedAt > IM_MEDIA_MAP_TTL_MS;
}

interface ImIdbMeta {
  key: string;
  kind: ImIdbKind;
  scope: string;
  pluginId: string;
  updatedAt: number;
  bytes: number;
}

interface ImIdbRecord extends ImIdbMeta {
  payload: ImIdbPayload;
}

/**
 * 页面内存里的聊天缓存：按隔离键（兼容裸 appKey 或 (account_id, appKey)）记会话列表、最近会话消息、话题流、图片与头像，
 * 切走再切回时先把上次内容摆出来，再在后台静默拉最新。头像支持按 key 细粒度订阅，避免单张头像到达引起整树重渲染。
 */
export class ImChatMemory {
  private readonly lists = new Map<string, ImListCache>();
  private readonly threads = new Map<string, Map<string, ImThreadCache>>();
  private readonly topicFeeds = new Map<string, Map<string, ImTopicThreadsCache>>();
  private readonly threadDetails = new Map<string, Map<string, ImThreadDetailCache>>();
  private readonly media = new Map<string, ImMediaImage>();
  private readonly avatars = new Map<string, string>();
  private readonly avatarSavedAt = new Map<string, number>();
  private readonly avatarListeners = new Map<string, Set<() => void>>();
  private readonly emojis = new Map<string, ImEmojiAsset>();
  private readonly emojiListeners = new Map<string, Set<() => void>>();
  private readonly selfProfiles = new Map<string, ImSelfProfile>();

  private emitAvatar(fullKey: string): void {
    const subs = this.avatarListeners.get(fullKey);
    if (!subs) return;
    for (const fn of Array.from(subs)) fn();
  }

  private emitEmoji(fullKey: string): void {
    const subs = this.emojiListeners.get(fullKey);
    if (!subs) return;
    for (const fn of Array.from(subs)) fn();
  }

  /** 按具体 (scopeKey, emojiKey) 细粒度订阅官方小表情图片编号变化，单表情到达只重绘对应节点 */
  subscribeEmoji(scopeKey: string, emojiKey: string, listener: () => void): () => void {
    if (!scopeKey || !emojiKey) return () => undefined;
    const fullKey = `${scopeKey}\n${emojiKey}`;
    let subs = this.emojiListeners.get(fullKey);
    if (!subs) {
      subs = new Set();
      this.emojiListeners.set(fullKey, subs);
    }
    subs.add(listener);
    return () => {
      const cur = this.emojiListeners.get(fullKey);
      if (!cur) return;
      cur.delete(listener);
      if (cur.size === 0) this.emojiListeners.delete(fullKey);
    };
  }

  /** 按具体 (scopeKey, avatarKey) 细粒度订阅头像编号变化，单头像到达只重绘对应头像节点 */
  subscribeAvatar(scopeKey: string, avatarKey: string, listener: () => void): () => void {
    if (!scopeKey || !avatarKey) return () => undefined;
    const fullKey = `${scopeKey}\n${avatarKey}`;
    let subs = this.avatarListeners.get(fullKey);
    if (!subs) {
      subs = new Set();
      this.avatarListeners.set(fullKey, subs);
    }
    subs.add(listener);
    return () => {
      const cur = this.avatarListeners.get(fullKey);
      if (!cur) return;
      cur.delete(listener);
      if (cur.size === 0) this.avatarListeners.delete(fullKey);
    };
  }

  list(scopeKey: string, view: string): ImListCache | undefined {
    return this.lists.get(`${scopeKey}\n${view}`);
  }

  putList(scopeKey: string, view: string, entry: ImListCache): void {
    this.lists.set(`${scopeKey}\n${view}`, entry);
  }

  /** 将本地已读同步应用到该 scope 下所有已缓存列表视图（全部/未读/文件夹） */
  markReadInLists(scopeKey: string, chatId: string, readPos?: number): void {
    const prefix = `${scopeKey}\n`;
    for (const [key, entry] of this.lists.entries()) {
      if (!key.startsWith(prefix)) continue;
      this.lists.set(key, {
        ...entry,
        chats: applyLocalMarkReadToList(entry.chats, chatId, readPos),
        pinned: applyLocalMarkReadToList(entry.pinned, chatId, readPos),
      });
    }
  }

  thread(scopeKey: string, chatId: string): ImThreadCache | undefined {
    return this.threads.get(scopeKey)?.get(chatId);
  }

  allThreads(scopeKey: string): ReadonlyMap<string, ImThreadCache> | undefined {
    return this.threads.get(scopeKey);
  }

  putThread(scopeKey: string, chatId: string, entry: ImThreadCache): void {
    let byChat: Map<string, ImThreadCache> | undefined = this.threads.get(scopeKey);
    if (!byChat) {
      byChat = new Map();
      this.threads.set(scopeKey, byChat);
    }
    byChat.delete(chatId);
    byChat.set(chatId, entry);
    while (byChat.size > IM_THREAD_CACHE_MAX) {
      const oldest: string | undefined = byChat.keys().next().value;
      if (oldest === undefined) break;
      byChat.delete(oldest);
    }
  }

  topicFeed(scopeKey: string, chatId: string): ImTopicThreadsCache | undefined {
    return this.topicFeeds.get(scopeKey)?.get(chatId);
  }

  putTopicFeed(scopeKey: string, chatId: string, entry: ImTopicThreadsCache): void {
    let byChat: Map<string, ImTopicThreadsCache> | undefined = this.topicFeeds.get(scopeKey);
    if (!byChat) {
      byChat = new Map();
      this.topicFeeds.set(scopeKey, byChat);
    }
    byChat.delete(chatId);
    byChat.set(chatId, entry);
    while (byChat.size > IM_THREAD_CACHE_MAX) {
      const oldest: string | undefined = byChat.keys().next().value;
      if (oldest === undefined) break;
      byChat.delete(oldest);
    }
  }

  threadDetail(scopeKey: string, threadId: string): ImThreadDetailCache | undefined {
    return this.threadDetails.get(scopeKey)?.get(threadId);
  }

  putThreadDetail(scopeKey: string, threadId: string, entry: ImThreadDetailCache): void {
    let byThread: Map<string, ImThreadDetailCache> | undefined = this.threadDetails.get(scopeKey);
    if (!byThread) {
      byThread = new Map();
      this.threadDetails.set(scopeKey, byThread);
    }
    byThread.delete(threadId);
    byThread.set(threadId, entry);
    while (byThread.size > IM_THREAD_CACHE_MAX) {
      const oldest: string | undefined = byThread.keys().next().value;
      if (oldest === undefined) break;
      byThread.delete(oldest);
    }
  }

  image(key: string, nowMs: number = Date.now()): ImMediaImage | undefined {
    const img = this.media.get(key);
    if (!img) return undefined;
    if (isImMediaExpired(img.savedAt, nowMs)) {
      this.media.delete(key);
      return undefined;
    }
    return img;
  }

  /** 头像 key 换到的网页图片编号（按应用隔离键分开记，7 天自动过期） */
  avatar(scopeKey: string, avatarKey: string, nowMs: number = Date.now()): string | undefined {
    const fullKey = `${scopeKey}\n${avatarKey}`;
    const id = this.avatars.get(fullKey);
    if (!id) return undefined;
    const savedAt = this.avatarSavedAt.get(fullKey);
    if (isImMediaExpired(savedAt, nowMs)) {
      this.avatars.delete(fullKey);
      this.avatarSavedAt.delete(fullKey);
      return undefined;
    }
    return id;
  }

  /** 官方表情 key 换到的网页图片编号（跨会话切回直接命中前端内存缓存不重复拉，7 天自动过期） */
  emoji(scopeKey: string, emojiKey: string, nowMs: number = Date.now()): ImEmojiAsset | undefined {
    const fullKey = `${scopeKey}\n${emojiKey}`;
    const asset = this.emojis.get(fullKey);
    if (!asset) return undefined;
    if (isImMediaExpired(asset.savedAt, nowMs)) {
      this.emojis.delete(fullKey);
      return undefined;
    }
    return asset;
  }

  /** 主动清除失效聊天图片映射（供 410/404 回退重拉使用） */
  deleteImage(key: string): boolean {
    return this.media.delete(key);
  }

  /** 主动清除失效头像映射并通知对应订阅节点重拉 */
  deleteAvatar(scopeKey: string, avatarKey: string): boolean {
    const fullKey = `${scopeKey}\n${avatarKey}`;
    const existed = this.avatars.delete(fullKey);
    this.avatarSavedAt.delete(fullKey);
    if (existed) this.emitAvatar(fullKey);
    return existed;
  }

  /** 主动清除失效表情映射并通知对应订阅节点重拉 */
  deleteEmoji(scopeKey: string, emojiKey: string): boolean {
    const fullKey = `${scopeKey}\n${emojiKey}`;
    const existed = this.emojis.delete(fullKey);
    if (existed) this.emitEmoji(fullKey);
    return existed;
  }

  /** 按应用隔离键读取最近同步到的本人身份与头像，供乐观发送气泡直接复用真实头像 */
  selfProfile(scopeKey: string): ImSelfProfile | undefined {
    return this.selfProfiles.get(scopeKey);
  }

  putSelfProfile(scopeKey: string, profile: ImSelfProfile): void {
    if (!scopeKey) return;
    const prev = this.selfProfiles.get(scopeKey);
    const id: string = profile.id && profile.id !== 'self' ? profile.id : (prev?.id ?? '');
    const name: string = profile.name && profile.name !== '我' ? profile.name : (prev?.name ?? '');
    const avatarKey: string = profile.avatarKey || prev?.avatarKey || '';
    if (!id && !name && !avatarKey) return;
    this.selfProfiles.set(scopeKey, { id, name, avatarKey });
  }

  putEmoji(scopeKey: string, asset: ImEmojiAsset, nowMs: number = Date.now()): void {
    const key = `${scopeKey}\n${asset.key}`;
    const prev = this.emojis.get(key);
    const stored: ImEmojiAsset = { ...asset, savedAt: asset.savedAt ?? nowMs };
    this.emojis.delete(key);
    this.emojis.set(key, stored);
    let evictedKey: string | undefined;
    while (this.emojis.size > IM_MEDIA_CACHE_MAX) {
      const oldest: string | undefined = this.emojis.keys().next().value;
      if (oldest === undefined) break;
      this.emojis.delete(oldest);
      evictedKey = oldest;
    }
    if (!prev || prev.imageId !== stored.imageId || prev.label !== stored.label) this.emitEmoji(key);
    if (evictedKey && evictedKey !== key) this.emitEmoji(evictedKey);
  }

  putAvatar(scopeKey: string, avatarKey: string, imageId: string, nowMs: number = Date.now()): void {
    const key = `${scopeKey}\n${avatarKey}`;
    const prev = this.avatars.get(key);
    this.avatars.delete(key);
    this.avatars.set(key, imageId);
    this.avatarSavedAt.set(key, nowMs);
    let evictedKey: string | undefined;
    while (this.avatars.size > IM_MEDIA_CACHE_MAX) {
      const oldest: string | undefined = this.avatars.keys().next().value;
      if (oldest === undefined) break;
      this.avatars.delete(oldest);
      this.avatarSavedAt.delete(oldest);
      evictedKey = oldest;
    }
    if (prev !== imageId) this.emitAvatar(key);
    if (evictedKey && evictedKey !== key) this.emitAvatar(evictedKey);
  }

  putImage(key: string, image: ImMediaImage, nowMs: number = Date.now()): void {
    this.media.delete(key);
    this.media.set(key, { ...image, savedAt: image.savedAt ?? nowMs });
    while (this.media.size > IM_MEDIA_CACHE_MAX) {
      const oldest: string | undefined = this.media.keys().next().value;
      if (oldest === undefined) break;
      this.media.delete(oldest);
    }
  }

  /** 导出某 scope 下最近使用的头像与图片映射（过滤过期项），供写入 IndexedDB 持久化 */
  exportMediaMap(scopeKey: string, maxEntries = IM_IDB_MEDIA_MAP_MAX, nowMs: number = Date.now()): ImMediaMapCache {
    const prefix = `${scopeKey}\n`;
    const avAll: Array<[string, string, number]> = [];
    for (const [k, id] of this.avatars.entries()) {
      if (!k.startsWith(prefix)) continue;
      const savedAt = this.avatarSavedAt.get(k) ?? nowMs;
      if (isImMediaExpired(savedAt, nowMs)) continue;
      avAll.push([k.slice(prefix.length), id, savedAt]);
    }
    const medAll: Array<[string, ImMediaImage]> = [];
    for (const [k, img] of this.media.entries()) {
      if (!k.startsWith(prefix)) continue;
      if (isImMediaExpired(img.savedAt, nowMs)) continue;
      medAll.push([k.slice(prefix.length), { ...img, savedAt: img.savedAt ?? nowMs }]);
    }
    const cap = Math.max(1, maxEntries);
    const avKeep = Math.min(avAll.length, Math.max(Math.floor(cap * 0.7), cap - medAll.length));
    const medKeep = Math.min(medAll.length, Math.max(0, cap - avKeep));
    const keptAv = avAll.slice(-avKeep);
    const avatarSavedAt: Record<string, number> = {};
    const avatars: Array<[string, string]> = [];
    for (const [k, id, ts] of keptAv) {
      avatars.push([k, id]);
      avatarSavedAt[k] = ts;
    }
    return {
      avatars,
      media: medAll.slice(-medKeep),
      avatarSavedAt,
      savedAt: nowMs,
    };
  }

  /** 导出某 scope 下未过期的官方小表情映射，供独立持久化进 IndexedDB */
  exportEmojiMap(scopeKey: string, maxEntries = IM_MEDIA_CACHE_MAX, nowMs: number = Date.now()): ImEmojiMapCache {
    const prefix = `${scopeKey}\n`;
    const all: ImEmojiAsset[] = [];
    for (const [k, asset] of this.emojis.entries()) {
      if (!k.startsWith(prefix)) continue;
      if (isImMediaExpired(asset.savedAt, nowMs)) continue;
      all.push({ ...asset, savedAt: asset.savedAt ?? nowMs });
    }
    const cap = Math.max(1, maxEntries);
    return {
      emojis: all.slice(-cap),
      savedAt: nowMs,
    };
  }

  /** 将 IndexedDB 读出的头像与图片映射注入内存（跳过超过 7 天条目），仅通知发生变化的头像订阅者 */
  hydrateMediaMap(scopeKey: string, map: ImMediaMapCache, nowMs: number = Date.now()): number {
    let changed = 0;
    const prefix = `${scopeKey}\n`;
    const fallbackTs = typeof map.savedAt === 'number' && map.savedAt > 0 ? map.savedAt : undefined;
    for (const [avKey, imageId] of map.avatars ?? []) {
      if (!avKey || !imageId) continue;
      const savedAt = map.avatarSavedAt?.[avKey] ?? fallbackTs;
      if (isImMediaExpired(savedAt, nowMs)) continue;
      const fullKey = `${prefix}${avKey}`;
      if (this.avatars.has(fullKey)) continue;
      this.avatars.set(fullKey, imageId);
      if (savedAt) this.avatarSavedAt.set(fullKey, savedAt);
      while (this.avatars.size > IM_MEDIA_CACHE_MAX) {
        const oldest: string | undefined = this.avatars.keys().next().value;
        if (oldest === undefined) break;
        this.avatars.delete(oldest);
        this.avatarSavedAt.delete(oldest);
      }
      this.emitAvatar(fullKey);
      changed += 1;
    }
    for (const [subKey, img] of map.media ?? []) {
      if (!subKey || !img || !img.id) continue;
      const savedAt = img.savedAt ?? fallbackTs;
      if (isImMediaExpired(savedAt, nowMs)) continue;
      const fullKey = `${prefix}${subKey}`;
      if (this.media.has(fullKey)) continue;
      this.media.set(fullKey, { ...img, ...(savedAt ? { savedAt } : {}) });
      while (this.media.size > IM_MEDIA_CACHE_MAX) {
        const oldest: string | undefined = this.media.keys().next().value;
        if (oldest === undefined) break;
        this.media.delete(oldest);
      }
      changed += 1;
    }
    return changed;
  }

  /** 将 IndexedDB 读出的小表情映射注入内存（跳过超过 7 天条目），通知订阅者直接渲染 */
  hydrateEmojiMap(scopeKey: string, map: ImEmojiMapCache, nowMs: number = Date.now()): number {
    let changed = 0;
    const prefix = `${scopeKey}\n`;
    const fallbackTs = typeof map.savedAt === 'number' && map.savedAt > 0 ? map.savedAt : undefined;
    for (const asset of map.emojis ?? []) {
      if (!asset || !asset.key || !asset.imageId) continue;
      const savedAt = asset.savedAt ?? fallbackTs;
      if (isImMediaExpired(savedAt, nowMs)) continue;
      const fullKey = `${prefix}${asset.key}`;
      if (this.emojis.has(fullKey)) continue;
      this.emojis.set(fullKey, { ...asset, ...(savedAt ? { savedAt } : {}) });
      while (this.emojis.size > IM_MEDIA_CACHE_MAX) {
        const oldest: string | undefined = this.emojis.keys().next().value;
        if (oldest === undefined) break;
        this.emojis.delete(oldest);
      }
      this.emitEmoji(fullKey);
      changed += 1;
    }
    return changed;
  }

  /** 按插件 ID 或全量清空内存缓存，用于登出、切号或鉴权失效 */
  clear(opts: { pluginId?: string; all?: boolean } = {}): void {
    if (opts.all || !opts.pluginId) {
      this.lists.clear();
      this.threads.clear();
      this.topicFeeds.clear();
      this.threadDetails.clear();
      this.media.clear();
      const prevKeys = Array.from(this.avatars.keys());
      this.avatars.clear();
      this.avatarSavedAt.clear();
      for (const k of prevKeys) this.emitAvatar(k);
      const prevEmojis = Array.from(this.emojis.keys());
      this.emojis.clear();
      for (const k of prevEmojis) this.emitEmoji(k);
      this.selfProfiles.clear();
      return;
    }
    const marker = `${opts.pluginId}/`;
    const matchKey = (k: string): boolean => k.startsWith(marker) || k.includes(`\n${marker}`);
    for (const k of Array.from(this.lists.keys())) {
      if (matchKey(k)) this.lists.delete(k);
    }
    for (const k of Array.from(this.threads.keys())) {
      if (matchKey(k)) this.threads.delete(k);
    }
    for (const k of Array.from(this.topicFeeds.keys())) {
      if (matchKey(k)) this.topicFeeds.delete(k);
    }
    for (const k of Array.from(this.threadDetails.keys())) {
      if (matchKey(k)) this.threadDetails.delete(k);
    }
    for (const k of Array.from(this.media.keys())) {
      if (matchKey(k)) this.media.delete(k);
    }
    for (const k of Array.from(this.avatars.keys())) {
      if (matchKey(k)) {
        this.avatars.delete(k);
        this.avatarSavedAt.delete(k);
        this.emitAvatar(k);
      }
    }
    for (const k of Array.from(this.emojis.keys())) {
      if (matchKey(k)) {
        this.emojis.delete(k);
        this.emitEmoji(k);
      }
    }
    for (const k of Array.from(this.selfProfiles.keys())) {
      if (matchKey(k)) this.selfProfiles.delete(k);
    }
  }
}

export const imChatMemory = new ImChatMemory();

export function utf8ByteLength(text: string): number {
  if (typeof TextEncoder === 'function') return new TextEncoder().encode(text).length;
  return text.length * 2;
}

function pluginIdFromAppKey(appKey: string): string {
  const idx = appKey.indexOf('/');
  return idx > 0 ? appKey.slice(0, idx) : appKey;
}

/** 仅保留列表首页脱敏文本摘要供 IndexedDB 持久化，裁去过长字段 */
export function sanitizeImListForCache(entry: ImListCache): ImListCache {
  const trimChat = (c: ImChatSummary): ImChatSummary => ({
    ...c,
    title: c.title.slice(0, 120),
    subtitle: c.subtitle.slice(0, 120),
    lastSnippet: c.lastSnippet.slice(0, 240),
  });
  return {
    chats: entry.chats.slice(0, 60).map(trimChat),
    folders: entry.folders.slice(0, 20),
    pinned: entry.pinned.slice(0, 40).map(trimChat),
    ...(entry.pinnedTotal !== undefined ? { pinnedTotal: entry.pinnedTotal } : {}),
    ...(entry.summary ? { summary: entry.summary } : {}),
    nextCursor: entry.nextCursor,
    hasMore: entry.hasMore,
    rev: entry.rev,
  };
}

/** 仅保留最近 30 条已落定脱敏文本消息供 IndexedDB 持久化（不存未落定本地气泡、本地文件与超大富卡片） */
export function sanitizeImThreadForCache(entry: ImThreadCache): ImThreadCache {
  const settled = entry.messages
    .filter((m: ImMessage) => !m.localStatus)
    .slice(-IM_IDB_MSGS_PER_THREAD)
    .map((m: ImMessage): ImMessage => ({
      msgId: m.msgId,
      sender: { ...m.sender, name: m.sender.name.slice(0, 80) },
      msgType: m.msgType,
      text: m.text.length > 2000 ? `${m.text.slice(0, 1999)}…` : m.text,
      mentions: m.mentions.slice(0, 20),
      ...(m.replyTo
        ? {
            replyTo: {
              msgId: m.replyTo.msgId,
              senderName: m.replyTo.senderName.slice(0, 80),
              snippet: m.replyTo.snippet.slice(0, 200),
            },
          }
        : {}),
      threadId: m.threadId,
      ...(m.pos !== undefined ? { pos: m.pos } : {}),
      ...(m.threadPos !== undefined ? { threadPos: m.threadPos } : {}),
      ...(m.threadMsgType !== undefined ? { threadMsgType: m.threadMsgType } : {}),
      ...(m.isThreadRoot !== undefined ? { isThreadRoot: m.isThreadRoot } : {}),
      ...(m.replyCount !== undefined ? { replyCount: m.replyCount } : {}),
      ...(m.threadPreviewAvatars?.length ? { threadPreviewAvatars: m.threadPreviewAvatars.slice(0, 3) } : {}),
      ...(m.threadPreview?.length ? { threadPreview: m.threadPreview.slice(-2) } : {}),
      ...(m.latestReplyTs !== undefined ? { latestReplyTs: m.latestReplyTs } : {}),
      ...(m.systemType !== undefined ? { systemType: m.systemType } : {}),
      attachments: m.attachments.slice(0, 9).map((a: ImAttachment) => ({
        kind: a.kind,
        name: a.name.slice(0, 120),
        summary: a.summary.slice(0, 160),
        ...(a.sizeBytes !== undefined ? { sizeBytes: a.sizeBytes } : {}),
        ...(a.durationSec !== undefined ? { durationSec: a.durationSec } : {}),
        ...(a.width !== undefined ? { width: a.width } : {}),
        ...(a.height !== undefined ? { height: a.height } : {}),
        ...(a.mime ? { mime: a.mime.slice(0, 80) } : {}),
        ...(a.resourceKey ? { resourceKey: a.resourceKey } : {}),
        ...(a.knownImageId ? { knownImageId: a.knownImageId } : {}),
      })),
      ...(m.summaryCard ? { summaryCard: m.summaryCard } : {}),
      ...(m.linkCards?.length ? { linkCards: m.linkCards.slice(0, 4) } : {}),
      ...(m.richBlocks?.length ? { richBlocks: m.richBlocks.slice(0, 40) } : {}),
      ...(m.reactions?.length ? { reactions: m.reactions.slice(0, 16) } : {}),
      ...(m.readState ? { readState: m.readState } : {}),
      ...(m.canEdit !== undefined ? { canEdit: m.canEdit } : {}),
      ...(m.canRecall !== undefined ? { canRecall: m.canRecall } : {}),
      ...(m.isEdited ? { isEdited: true } : {}),
      createdAt: m.createdAt,
      ...(m.updatedAt !== undefined ? { updatedAt: m.updatedAt } : {}),
      deleted: m.deleted,
      openUrl: m.openUrl,
    }));
  return {
    messages: settled,
    nextCursor: entry.nextCursor,
    hasMore: entry.hasMore,
    latestMsgId: entry.latestMsgId,
  };
}

/** 仅保留最近 20 条已落定话题群卡片与最新 5 条预览供 IndexedDB 持久化 */
export function sanitizeImTopicThreadsForCache(entry: ImTopicThreadsCache): ImTopicThreadsCache {
  const settled = entry.threads
    .filter((t: ImThreadSummary) => !t.localStatus)
    .slice(-20)
    .map((t: ImThreadSummary): ImThreadSummary => {
      const cleanRoot = sanitizeImThreadForCache({
        messages: [t.rootMessage],
        nextCursor: '',
        hasMore: false,
        latestMsgId: t.rootMsgId,
      }).messages[0] ?? t.rootMessage;
      return {
        threadId: t.threadId,
        threadPos: t.threadPos,
        rootMsgId: t.rootMsgId,
        topicTitle: t.topicTitle.slice(0, 200),
        replyCount: t.replyCount,
        lastMsgPos: t.lastMsgPos,
        latestReplyTs: t.latestReplyTs,
        rankTs: t.rankTs,
        rootMessage: cleanRoot,
        previewReplies: t.previewReplies.slice(-5).map((r) => ({
          ...r,
          sender: { ...r.sender, name: r.sender.name.slice(0, 80) },
          text: r.text.length > 400 ? `${r.text.slice(0, 399)}…` : r.text,
        })),
      };
    });
  return {
    threads: settled,
    systemNotices: entry.systemNotices.slice(0, 10),
    nextCursor: entry.nextCursor,
    hasMore: entry.hasMore,
    latestThreadPos: entry.latestThreadPos,
  };
}

/** 清洗并裁剪头像与图片映射（总条数 <= IM_IDB_MEDIA_MAP_MAX，自动剔除超过 7 天条目），仅存 id/尺寸不存原图字节 */
export function sanitizeImMediaMapForCache(
  map: ImMediaMapCache,
  maxEntries = IM_IDB_MEDIA_MAP_MAX,
  nowMs: number = Date.now(),
): ImMediaMapCache {
  const idRe = IM_IMAGE_ID_RE;
  const fallbackTs = typeof map.savedAt === 'number' && map.savedAt > 0 ? map.savedAt : undefined;
  const cleanAvatars: Array<[string, string, number | undefined]> = [];
  const seenAv = new Set<string>();
  for (const pair of map.avatars ?? []) {
    if (!Array.isArray(pair) || pair.length < 2) continue;
    const k = String(pair[0] ?? '').slice(0, 256);
    const id = String(pair[1] ?? '');
    if (!k || !idRe.test(id) || seenAv.has(k)) continue;
    const savedAt = map.avatarSavedAt?.[k] ?? fallbackTs;
    if (isImMediaExpired(savedAt, nowMs)) continue;
    seenAv.add(k);
    cleanAvatars.push([k, id, savedAt]);
  }
  const cleanMedia: Array<[string, ImMediaImage]> = [];
  const seenMed = new Set<string>();
  for (const pair of map.media ?? []) {
    if (!Array.isArray(pair) || pair.length < 2) continue;
    const k = String(pair[0] ?? '').slice(0, 320);
    const img = pair[1];
    if (!k || !img || typeof img !== 'object' || !idRe.test(String(img.id ?? '')) || seenMed.has(k)) continue;
    const savedAt = typeof img.savedAt === 'number' && img.savedAt > 0 ? img.savedAt : fallbackTs;
    if (isImMediaExpired(savedAt, nowMs)) continue;
    seenMed.add(k);
    cleanMedia.push([
      k,
      {
        id: img.id,
        w: Math.max(0, Math.floor(Number(img.w) || 0)),
        h: Math.max(0, Math.floor(Number(img.h) || 0)),
        ...(savedAt ? { savedAt } : {}),
      },
    ]);
  }
  const cap = Math.max(1, maxEntries);
  const avKeep = Math.min(cleanAvatars.length, Math.max(Math.floor(cap * 0.7), cap - cleanMedia.length));
  const medKeep = Math.min(cleanMedia.length, Math.max(0, cap - avKeep));
  const keptAv = cleanAvatars.slice(-avKeep);
  const avatars: Array<[string, string]> = [];
  const avatarSavedAt: Record<string, number> = {};
  let hasAvTs = false;
  for (const [k, id, ts] of keptAv) {
    avatars.push([k, id]);
    if (ts) {
      avatarSavedAt[k] = ts;
      hasAvTs = true;
    }
  }
  return {
    avatars,
    media: cleanMedia.slice(-medKeep),
    ...(hasAvTs ? { avatarSavedAt } : {}),
    ...(fallbackTs ? { savedAt: fallbackTs } : { savedAt: nowMs }),
  };
}

/** 清洗并裁剪官方小表情映射（自动剔除超过 7 天条目） */
export function sanitizeImEmojiMapForCache(
  map: ImEmojiMapCache,
  maxEntries = IM_MEDIA_CACHE_MAX,
  nowMs: number = Date.now(),
): ImEmojiMapCache {
  const fallbackTs = typeof map.savedAt === 'number' && map.savedAt > 0 ? map.savedAt : undefined;
  const clean: ImEmojiAsset[] = [];
  const seen = new Set<string>();
  for (const item of map.emojis ?? []) {
    if (!item || typeof item !== 'object') continue;
    const key = String(item.key ?? '').trim().slice(0, 128);
    const imageId = String(item.imageId ?? '').trim();
    if (!key || !IM_IMAGE_ID_RE.test(imageId) || seen.has(key)) continue;
    const savedAt = typeof item.savedAt === 'number' && item.savedAt > 0 ? item.savedAt : fallbackTs;
    if (isImMediaExpired(savedAt, nowMs)) continue;
    seen.add(key);
    const label = typeof item.label === 'string' ? item.label.trim().slice(0, 64) : '';
    clean.push({
      key,
      imageId,
      ...(label ? { label } : {}),
      ...(savedAt ? { savedAt } : {}),
    });
  }
  const cap = Math.max(1, maxEntries);
  return {
    emojis: clean.slice(-cap),
    savedAt: fallbackTs ?? nowMs,
  };
}

export class ImHotIdbCache {
  private disabled = false;
  private dbPromise: Promise<IDBDatabase | null> | null = null;
  private readonly maxBytes: number;
  private readonly meta = new Map<string, ImIdbMeta>();
  private totalBytes = 0;
  private lastClock = 0;
  private metaLoaded = false;
  private metaLoading: Promise<void> | null = null;

  constructor(maxBytes = IM_IDB_MAX_BYTES) {
    this.maxBytes = maxBytes;
  }

  private open(): Promise<IDBDatabase | null> {
    if (this.disabled) return Promise.resolve(null);
    if (typeof globalThis.indexedDB === 'undefined') {
      return Promise.resolve(null);
    }
    if (this.dbPromise) return this.dbPromise;
    this.dbPromise = new Promise<IDBDatabase | null>((resolve) => {
      try {
        const req = globalThis.indexedDB.open(IM_IDB_NAME, 1);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(IM_IDB_STORE)) {
            db.createObjectStore(IM_IDB_STORE, { keyPath: 'key' });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => {
          this.disabled = true;
          this.dbPromise = null;
          resolve(null);
        };
      } catch {
        this.disabled = true;
        this.dbPromise = null;
        resolve(null);
      }
    });
    return this.dbPromise;
  }

  /** 仅在首轮写盘前一次性加载轻量元数据并累计字节数，彻底去掉每次 put() 的 store.getAll() 全表扫描 */
  private ensureMeta(db: IDBDatabase): Promise<void> {
    if (this.metaLoaded) return Promise.resolve();
    if (this.metaLoading) return this.metaLoading;
    this.metaLoading = new Promise<void>((resolve) => {
      try {
        const tx = db.transaction(IM_IDB_STORE, 'readonly');
        const store = tx.objectStore(IM_IDB_STORE);
        const recordRow = (r: ImIdbRecord): void => {
          if (!r || typeof r.key !== 'string') return;
          const bytes = Number(r.bytes) || 0;
          const prev = this.meta.get(r.key);
          if (prev) this.totalBytes = Math.max(0, this.totalBytes - prev.bytes);
          this.meta.set(r.key, {
            key: r.key,
            kind: r.kind,
            scope: r.scope,
            pluginId: r.pluginId,
            updatedAt: Number(r.updatedAt) || 0,
            bytes,
          });
          this.totalBytes += bytes;
        };
        if (typeof store.openCursor === 'function') {
          const curReq = store.openCursor();
          curReq.onsuccess = () => {
            const cursor = curReq.result;
            if (cursor) {
              recordRow(cursor.value as ImIdbRecord);
              cursor.continue();
            } else {
              this.metaLoaded = true;
              resolve();
            }
          };
          curReq.onerror = () => {
            this.metaLoaded = true;
            resolve();
          };
        } else {
          const allReq = store.getAll();
          allReq.onsuccess = () => {
            const rows = (Array.isArray(allReq.result) ? allReq.result : []) as ImIdbRecord[];
            for (const r of rows) recordRow(r);
            this.metaLoaded = true;
            resolve();
          };
          allReq.onerror = () => {
            this.metaLoaded = true;
            resolve();
          };
        }
      } catch {
        this.metaLoaded = true;
        resolve();
      }
    }).finally(() => {
      this.metaLoading = null;
    });
    return this.metaLoading;
  }

  private setMeta(entry: ImIdbMeta): void {
    const prev = this.meta.get(entry.key);
    if (prev) this.totalBytes = Math.max(0, this.totalBytes - prev.bytes);
    this.meta.set(entry.key, entry);
    this.totalBytes += entry.bytes;
  }

  private deleteMeta(key: string): void {
    const prev = this.meta.get(key);
    if (!prev) return;
    this.meta.delete(key);
    this.totalBytes = Math.max(0, this.totalBytes - prev.bytes);
  }

  async get<T extends ImIdbPayload>(key: string): Promise<T | null> {
    const rec = await this.getWithMeta<T>(key);
    return rec ? rec.payload : null;
  }

  async getWithMeta<T extends ImIdbPayload>(key: string): Promise<{ payload: T; updatedAt: number } | null> {
    const db = await this.open();
    if (!db) return null;
    return new Promise<{ payload: T; updatedAt: number } | null>((resolve) => {
      try {
        const tx = db.transaction(IM_IDB_STORE, 'readonly');
        const req = tx.objectStore(IM_IDB_STORE).get(key);
        req.onsuccess = () => {
          const rec = req.result as ImIdbRecord | undefined;
          if (rec && rec.payload) {
            resolve({ payload: rec.payload as T, updatedAt: Number(rec.updatedAt) || 0 });
          } else {
            resolve(null);
          }
        };
        req.onerror = () => resolve(null);
      } catch {
        this.disabled = true;
        resolve(null);
      }
    });
  }

  async put(record: Omit<ImIdbRecord, 'bytes' | 'updatedAt'>): Promise<boolean> {
    const db = await this.open();
    if (!db) return false;
    let bytes = 0;
    try {
      bytes = utf8ByteLength(JSON.stringify(record.payload));
    } catch {
      return false;
    }
    if (bytes <= 0 || bytes > IM_IDB_ENTRY_MAX_BYTES || bytes > this.maxBytes) return false;
    await this.ensureMeta(db);
    const nowTs = Math.max(Date.now(), this.lastClock + 1);
    this.lastClock = nowTs;
    const fullRec: ImIdbRecord = { ...record, bytes, updatedAt: nowTs };
    const nextMeta: ImIdbMeta = {
      key: fullRec.key,
      kind: fullRec.kind,
      scope: fullRec.scope,
      pluginId: fullRec.pluginId,
      updatedAt: fullRec.updatedAt,
      bytes: fullRec.bytes,
    };
    const prevMeta = this.meta.get(fullRec.key);
    const candidateRows = Array.from(this.meta.values()).filter((r) => r.key !== fullRec.key);
    candidateRows.push(nextMeta);
    const toDelete = new Set<string>();
    // 1) 每个 (account, appKey) 仅保留最近 Top 60 会话线程（普通会话与话题群共用配额）
    const sameScopeThreads = candidateRows
      .filter((r) => (r.kind === 'thread' || r.kind === 'topics') && r.scope === fullRec.scope)
      .sort((a, b) => a.updatedAt - b.updatedAt);
    if (sameScopeThreads.length > IM_IDB_TOP_THREADS) {
      for (const old of sameScopeThreads.slice(0, sameScopeThreads.length - IM_IDB_TOP_THREADS)) {
        if (old.key !== fullRec.key) toDelete.add(old.key);
      }
    }
    // 2) 全库总字节硬上限 24 MiB，靠内存计数计算淘汰，优先删旧线程、其次删映射，最后删旧列表
    let projectedBytes = this.totalBytes - (prevMeta?.bytes ?? 0) + fullRec.bytes;
    for (const k of toDelete) {
      projectedBytes -= this.meta.get(k)?.bytes ?? 0;
    }
    if (projectedBytes > this.maxBytes) {
      const priorityOf = (kind: ImIdbKind): number =>
        kind === 'list' ? 2 : kind === 'media_map' || kind === 'emoji_map' ? 1 : 0;
      const surviving = candidateRows
        .filter((r) => !toDelete.has(r.key) && r.key !== fullRec.key)
        .sort((a, b) => {
          const pa = priorityOf(a.kind);
          const pb = priorityOf(b.kind);
          if (pa !== pb) return pa - pb;
          return a.updatedAt - b.updatedAt;
        });
      for (const victim of surviving) {
        if (projectedBytes <= this.maxBytes) break;
        toDelete.add(victim.key);
        projectedBytes -= victim.bytes || 0;
      }
    }
    return new Promise<boolean>((resolve) => {
      try {
        const tx = db.transaction(IM_IDB_STORE, 'readwrite');
        const store = tx.objectStore(IM_IDB_STORE);
        store.put(fullRec);
        for (const k of toDelete) store.delete(k);
        tx.oncomplete = () => {
          this.setMeta(nextMeta);
          for (const k of toDelete) this.deleteMeta(k);
          resolve(true);
        };
        tx.onerror = () => {
          this.disabled = true;
          resolve(false);
        };
        tx.onabort = () => {
          this.disabled = true;
          resolve(false);
        };
      } catch {
        this.disabled = true;
        resolve(false);
      }
    });
  }

  async clear(opts: { pluginId?: string; all?: boolean } = {}): Promise<void> {
    const db = await this.open();
    if (!db) return;
    if (!opts.all && opts.pluginId) {
      await this.ensureMeta(db);
    }
    await new Promise<void>((resolve) => {
      try {
        const tx = db.transaction(IM_IDB_STORE, 'readwrite');
        const store = tx.objectStore(IM_IDB_STORE);
        const removedKeys: string[] = [];
        if (opts.all || !opts.pluginId) {
          store.clear();
        } else {
          for (const row of this.meta.values()) {
            if (row.pluginId === opts.pluginId) {
              store.delete(row.key);
              removedKeys.push(row.key);
            }
          }
        }
        tx.oncomplete = () => {
          if (opts.all || !opts.pluginId) {
            this.meta.clear();
            this.totalBytes = 0;
            this.metaLoaded = true;
          } else {
            for (const k of removedKeys) this.deleteMeta(k);
          }
          resolve();
        };
        tx.onerror = () => resolve();
        tx.onabort = () => resolve();
      } catch {
        this.disabled = true;
        resolve();
      }
    });
  }
}

const imHotIdb = new ImHotIdbCache();

export async function hydrateImMediaMapFromIdb(
  accountId: string | undefined,
  appKey: string,
  nowMs: number = Date.now(),
): Promise<ImMediaMapCache | null> {
  const scope = imCacheScope(accountId, appKey);
  const rec = await imHotIdb.getWithMeta<ImMediaMapCache>(`media_map\n${scope}`);
  if (!rec) return null;
  const withTs: ImMediaMapCache = rec.payload.savedAt
    ? rec.payload
    : { ...rec.payload, ...(rec.updatedAt > 0 ? { savedAt: rec.updatedAt } : {}) };
  return sanitizeImMediaMapForCache(withTs, IM_IDB_MEDIA_MAP_MAX, nowMs);
}

export async function persistImMediaMapToIdb(
  accountId: string | undefined,
  appKey: string,
  map: ImMediaMapCache,
): Promise<boolean> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.put({
    key: `media_map\n${scope}`,
    kind: 'media_map',
    scope,
    pluginId: pluginIdFromAppKey(appKey),
    payload: sanitizeImMediaMapForCache(map),
  });
}

export async function hydrateImEmojiMapFromIdb(
  accountId: string | undefined,
  appKey: string,
  nowMs: number = Date.now(),
): Promise<ImEmojiMapCache | null> {
  const scope = imCacheScope(accountId, appKey);
  const rec = await imHotIdb.getWithMeta<ImEmojiMapCache>(`emoji_map\n${scope}`);
  if (!rec) return null;
  const withTs: ImEmojiMapCache = rec.payload.savedAt
    ? rec.payload
    : { ...rec.payload, ...(rec.updatedAt > 0 ? { savedAt: rec.updatedAt } : {}) };
  return sanitizeImEmojiMapForCache(withTs, IM_MEDIA_CACHE_MAX, nowMs);
}

export async function persistImEmojiMapToIdb(
  accountId: string | undefined,
  appKey: string,
  map: ImEmojiMapCache,
): Promise<boolean> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.put({
    key: `emoji_map\n${scope}`,
    kind: 'emoji_map',
    scope,
    pluginId: pluginIdFromAppKey(appKey),
    payload: sanitizeImEmojiMapForCache(map),
  });
}

export async function hydrateImListFromIdb(
  accountId: string | undefined,
  appKey: string,
  view: string,
): Promise<ImListCache | null> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.get<ImListCache>(`list\n${scope}\n${view}`);
}

export async function persistImListToIdb(
  accountId: string | undefined,
  appKey: string,
  view: string,
  entry: ImListCache,
): Promise<boolean> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.put({
    key: `list\n${scope}\n${view}`,
    kind: 'list',
    scope,
    pluginId: pluginIdFromAppKey(appKey),
    payload: sanitizeImListForCache(entry),
  });
}

export async function hydrateImThreadFromIdb(
  accountId: string | undefined,
  appKey: string,
  chatId: string,
): Promise<ImThreadCache | null> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.get<ImThreadCache>(`thread\n${scope}\n${chatId}`);
}

export async function persistImThreadToIdb(
  accountId: string | undefined,
  appKey: string,
  chatId: string,
  entry: ImThreadCache,
): Promise<boolean> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.put({
    key: `thread\n${scope}\n${chatId}`,
    kind: 'thread',
    scope,
    pluginId: pluginIdFromAppKey(appKey),
    payload: sanitizeImThreadForCache(entry),
  });
}

export async function hydrateImTopicsFromIdb(
  accountId: string | undefined,
  appKey: string,
  chatId: string,
): Promise<ImTopicThreadsCache | null> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.get<ImTopicThreadsCache>(`topics\n${scope}\n${chatId}`);
}

export async function persistImTopicsToIdb(
  accountId: string | undefined,
  appKey: string,
  chatId: string,
  entry: ImTopicThreadsCache,
): Promise<boolean> {
  const scope = imCacheScope(accountId, appKey);
  return imHotIdb.put({
    key: `topics\n${scope}\n${chatId}`,
    kind: 'topics',
    scope,
    pluginId: pluginIdFromAppKey(appKey),
    payload: sanitizeImTopicThreadsForCache(entry),
  });
}

/** 统一清理聊天内存与 IndexedDB 热缓存（登出、切号、鉴权失效时调用） */
export async function clearImChatCache(opts: { pluginId?: string; all?: boolean } = {}): Promise<void> {
  imChatMemory.clear(opts);
  await imHotIdb.clear(opts);
}

/** 本地 0 ms 扫描已缓存会话线程中的消息正文（与远端 im_search 正文结果互补） */
export function searchLocalCachedMessages(
  query: string,
  scopeKey: string,
  knownChats: readonly ImChatSummary[],
  limit = 12,
): ImSearchMessageHit[] {
  const kw = query.trim().toLowerCase();
  if (!kw) return [];
  const threads = imChatMemory.allThreads(scopeKey);
  if (!threads || !threads.size) return [];
  const chatMap = new Map<string, ImChatSummary>(knownChats.map((c) => [c.chatId, c]));
  const hits: Array<{ hit: ImSearchMessageHit; ts: number }> = [];
  for (const [chatId, thread] of threads.entries()) {
    const chat = chatMap.get(chatId);
    for (let i = thread.messages.length - 1; i >= 0; i -= 1) {
      const m = thread.messages[i];
      if (m.deleted || !m.text) continue;
      if (!m.text.toLowerCase().includes(kw)) continue;
      const chatTitle = chat?.title || chatId;
      hits.push({
        ts: tsSeconds(m.createdAt) ?? 0,
        hit: {
          msgId: m.msgId,
          chatId,
          chatTitle,
          chatType: chat?.chatType ?? 'group',
          chatAvatarKey: chat?.avatarKey ?? '',
          chatAvatarFallback: chat?.avatarFallback || fallbackChar(chatTitle),
          senderName: m.sender.name,
          snippet: m.text.length > 220 ? `${m.text.slice(0, 219)}…` : m.text,
          createdAt: m.createdAt,
          openUrl: m.openUrl || chat?.openUrl || null,
          matchSource: 'local',
        },
      });
      if (hits.length >= limit * 2) break;
    }
  }
  hits.sort((a, b) => b.ts - a.ts);
  return hits.slice(0, limit).map((x) => x.hit);
}

/** 计算活跃轮询周期：切走或切后台立即停定时器（0 QPS）；开启脏提示退让至 12 秒；长轮询健康时列表退让至 45 秒 */
export function computeImPollIntervals(opts: {
  active: boolean;
  visible: boolean;
  hasSelectedChat: boolean;
  dirtyHintRealtime: boolean;
  dirtyLongPollOk?: boolean;
  degraded?: 'ok' | 'high' | 'critical';
}): ImPollIntervals {
  if (!opts.active || !opts.visible) return { msgMs: null, listMs: null };
  const factor: number = opts.degraded === 'critical' ? 2 : opts.degraded === 'high' ? 1.5 : 1;
  const baseMsg: number = opts.dirtyHintRealtime ? IM_MSG_POLL_DIRTY_BACKOFF_MS : IM_MSG_POLL_ACTIVE_MS;
  const baseList: number = opts.dirtyLongPollOk ? IM_CHAT_LIST_POLL_LONGPOLL_MS : IM_CHAT_LIST_POLL_MS;
  return {
    msgMs: opts.hasSelectedChat ? Math.round(baseMsg * factor) : null,
    listMs: Math.round(baseList * factor),
  };
}

/** 群成员缓存是否仍在 5 分钟有效期内 */
export function isMemberCacheFresh(fetchedAtMs: number | undefined, nowMs: number = Date.now()): boolean {
  if (typeof fetchedAtMs !== 'number' || !Number.isFinite(fetchedAtMs)) return false;
  return nowMs - fetchedAtMs >= 0 && nowMs - fetchedAtMs < IM_MEMBER_CACHE_TTL_MS;
}

/** 在本地缓存的群成员列表中按关键词筛选（0 QPS），支持在群聊头部注入 @所有人 */
export function filterMembersLocal(
  members: readonly ImMember[],
  query: string,
  opts: { allowMentionAll?: boolean; totalCount?: number } = {},
): ImMember[] {
  const list: ImMember[] = [];
  if (opts.allowMentionAll) {
    list.push({
      id: 'all',
      name: '所有人',
      kind: 'user',
      subtitle: opts.totalCount ? `通知群内全部 ${opts.totalCount} 位成员` : '通知群内全部成员',
      avatarKey: '',
      isAll: true,
    });
  }
  for (const m of members) list.push(m);
  const q: string = query.trim().toLowerCase();
  if (!q) return list;
  return list.filter(
    (m: ImMember) =>
      m.name.toLowerCase().includes(q)
      || m.subtitle.toLowerCase().includes(q)
      || (m.alias?.toLowerCase().includes(q) ?? false)
      || (m.isAll && ('all'.includes(q) || '所有人'.includes(q))),
  );
}

/** 检测光标前的 `@查询词` 触发区间：支持行首、空白或中文/标点紧接唤起，避免邮箱地址误触 */
export function detectAtTrigger(
  text: string,
  cursorPos: number,
): { start: number; end: number; query: string } | null {
  const safeCursor: number = Math.max(0, Math.min(text.length, cursorPos));
  const before: string = text.slice(0, safeCursor);
  const m: RegExpExecArray | null = /(?:^|[^\w.%+-])@([^\s@]*)$/u.exec(before);
  if (!m) return null;
  const query: string = m[1] ?? '';
  const atIndex: number = safeCursor - query.length - 1;
  if (atIndex < 0 || text[atIndex] !== '@') return null;
  return { start: atIndex, end: safeCursor, query };
}

/** 选中群成员后将 `@查询词` 替换为 `@名字 ` 并记录结构化 mention */
export function applyMentionPick(
  text: string,
  trigger: { start: number; end: number },
  member: Pick<ImMember, 'id' | 'name' | 'isAll'>,
  currentMentions: readonly PluginImMention[],
): { nextText: string; nextCursor: number; nextMentions: PluginImMention[] } {
  const token = `@${member.name} `;
  const nextText = `${text.slice(0, trigger.start)}${token}${text.slice(trigger.end)}`;
  const nextCursor: number = trigger.start + token.length;
  const exists: boolean = currentMentions.some((m: PluginImMention) => m.id === member.id);
  const nextMentions: PluginImMention[] = exists
    ? [...currentMentions]
    : [...currentMentions, { id: member.id, name: member.name, ...(member.isAll ? { is_all: true } : {}) }];
  return { nextText, nextCursor, nextMentions };
}

/** 仅保留正文里仍然存在的 `@名字` 结构化提及，避免删字后残留脏 mention */
export function pruneUnusedMentions(
  text: string,
  mentions: readonly PluginImMention[],
): PluginImMention[] {
  if (!mentions.length) return [];
  return mentions.filter((m: PluginImMention) => text.includes(`@${m.name}`));
}

const DEFAULT_MENTION_RE = /(@[^\s@，。,.!?;:：；！？]+)/gu;
const MENTION_REGEX_CACHE_MAX = 200;
const mentionRegexCache = new Map<string, RegExp>();

function getMentionRegex(mentions?: readonly PluginImMention[]): { re: RegExp; key: string } {
  if (!mentions || !mentions.length) {
    DEFAULT_MENTION_RE.lastIndex = 0;
    return { re: DEFAULT_MENTION_RE, key: '' };
  }
  const names: string[] = mentions
    .map((m: PluginImMention) => m.name.trim())
    .filter(Boolean)
    .sort((a: string, b: string) => b.length - a.length || a.localeCompare(b));
  if (!names.length) {
    DEFAULT_MENTION_RE.lastIndex = 0;
    return { re: DEFAULT_MENTION_RE, key: '' };
  }
  const key = names.join('\n');
  let re = mentionRegexCache.get(key);
  if (re) {
    mentionRegexCache.delete(key);
    mentionRegexCache.set(key, re);
    re.lastIndex = 0;
    return { re, key };
  }
  const escapedNames: string[] = names.map((n: string) => n.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&'));
  re = new RegExp(`(@(?:${escapedNames.join('|')})|@[^\\s@，。,.!?;:：；！？]+)`, 'gu');
  mentionRegexCache.set(key, re);
  while (mentionRegexCache.size > MENTION_REGEX_CACHE_MAX) {
    const oldest = mentionRegexCache.keys().next().value;
    if (oldest === undefined) break;
    mentionRegexCache.delete(oldest);
  }
  return { re, key };
}

/** 将消息正文安全切分为纯文本与 `@高亮` 片段（纯 React 渲染，复用缓存正则避免快滚反复编译） */
export function splitMentionSegments(
  text: string,
  mentions?: readonly PluginImMention[],
): Array<{ text: string; isMention: boolean }> {
  if (!text) return [];
  const { re } = getMentionRegex(mentions);
  const out: Array<{ text: string; isMention: boolean }> = [];
  let last = 0;
  let match: RegExpExecArray | null = re.exec(text);
  while (match !== null) {
    if (match.index > last) {
      out.push({ text: text.slice(last, match.index), isMention: false });
    }
    out.push({ text: match[0], isMention: true });
    last = match.index + match[0].length;
    match = re.exec(text);
  }
  if (last < text.length) {
    out.push({ text: text.slice(last), isMention: false });
  }
  return out;
}

/** 格式化消息引用草稿（用于「转给管家」与「开新话题」，只预填草稿不自动发） */
export function formatImMessageDraft(opts: {
  appTitle: string;
  chatTitle: string;
  senderName: string;
  text: string;
  openUrl?: string | null;
}): string {
  const head = `【${opts.appTitle} · ${opts.chatTitle}】${opts.senderName}：`;
  const lines: string[] = [head, opts.text.trim() || '（附件消息）'];
  const link: string | null = safeHttpsUrl(opts.openUrl);
  if (link) lines.push(`原会话：${link}`);
  lines.push('', '请帮我跟进这条消息：');
  return lines.join('\n');
}

/** 格式化附件字节大小 */
export function formatAttachmentSize(bytes: number | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 格式化音视频时长 */
export function formatDuration(sec: number | undefined): string {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec <= 0) return '';
  const total: number = Math.round(sec);
  const m: number = Math.floor(total / 60);
  const s: number = total % 60;
  return m > 0 ? `${m}:${String(s).padStart(2, '0')}` : `${s}s`;
}

/** 确定性头像色调索引（0..4），对应 CSS 暖石语义色板，无硬编码 hex */
export function avatarToneIndex(seed: string): number {
  let h = 0;
  for (let i = 0; i < seed.length; i += 1) {
    h = ((h * 31) + seed.charCodeAt(i)) >>> 0;
  }
  return h % 5;
}

/** 筛选本地会话列表（全部 / 私聊 / 群聊 / 未读 / @我 + 可选本地关键词；未读页签支持 sessionReadIds 软留存防跳动） */
export function filterChatsLocal(
  chats: readonly ImChatSummary[],
  filter: ImChatFilter,
  query = '',
  sessionReadIds?: ReadonlySet<string>,
): ImChatSummary[] {
  const kw: string = query.trim().toLowerCase();
  return chats.filter((c: ImChatSummary) => {
    if (filter === 'dm' && c.chatType !== 'dm') return false;
    if (filter === 'group' && c.chatType === 'dm') return false;
    if (
      filter === 'unread'
      && !(c.unreadCount > 0 || c.unreadHint !== 'none' || c.dirty || Boolean(sessionReadIds?.has(c.chatId)))
    ) {
      return false;
    }
    if (filter === 'mention' && c.mention === 'none') return false;
    if (!kw) return true;
    return c.title.toLowerCase().includes(kw)
      || c.subtitle.toLowerCase().includes(kw)
      || c.lastSnippet.toLowerCase().includes(kw);
  });
}

/** 0 ms 本地优先检索：同时覆盖当前列表、置顶与已知会话（不受当前筛选 tab 限制），按前缀/标题/摘要排序 */
export function searchLocalSnapshot(
  query: string,
  sources: {
    chats: readonly ImChatSummary[];
    pinned?: readonly ImChatSummary[];
    extra?: readonly ImChatSummary[];
  },
): ImChatSummary[] {
  const kw: string = query.trim().toLowerCase();
  if (!kw) return [];
  const seen = new Set<string>();
  const scored: Array<{ chat: ImChatSummary; score: number; ts: number }> = [];
  const all: ImChatSummary[] = [
    ...(sources.pinned ?? []),
    ...sources.chats,
    ...(sources.extra ?? []),
  ];
  for (const c of all) {
    if (seen.has(c.chatId)) continue;
    seen.add(c.chatId);
    const title: string = c.title.toLowerCase();
    const sub: string = c.subtitle.toLowerCase();
    const sender: string = c.lastSenderName.toLowerCase();
    const snip: string = c.lastSnippet.toLowerCase();
    let score = 0;
    if (title === kw) score = 5;
    else if (title.startsWith(kw)) score = 4;
    else if (title.includes(kw)) score = 3;
    else if (sub.includes(kw) || sender.includes(kw)) score = 2;
    else if (snip.includes(kw)) score = 1;
    if (score > 0) {
      scored.push({
        chat: { ...c, matchSource: 'local' },
        score,
        ts: tsSeconds(c.lastTs) ?? 0,
      });
    }
  }
  scored.sort((a, b) => b.score - a.score || b.ts - a.ts);
  return scored.map((s) => s.chat);
}

/** 搜索结果关键词安全切分（纯 React 高亮，绝不拼 HTML） */
export function highlightQuerySegments(text: string, query: string): Array<{ text: string; hit: boolean }> {
  if (!text) return [];
  const q: string = query.trim();
  if (!q) return [{ text, hit: false }];
  const lowerText: string = text.toLowerCase();
  const lowerQ: string = q.toLowerCase();
  const out: Array<{ text: string; hit: boolean }> = [];
  let pos = 0;
  let idx: number = lowerText.indexOf(lowerQ, pos);
  while (idx !== -1) {
    if (idx > pos) out.push({ text: text.slice(pos, idx), hit: false });
    out.push({ text: text.slice(idx, idx + lowerQ.length), hit: true });
    pos = idx + lowerQ.length;
    idx = lowerText.indexOf(lowerQ, pos);
  }
  if (pos < text.length) out.push({ text: text.slice(pos), hit: false });
  return out;
}

const URL_IN_TEXT_RE = /https?:\/\/[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/gu;
const TRAILING_PUNCT_RE = /[.,!?;:\])]+$/u;
const SEGMENTS_CACHE_MAX = 240;
type ImTextSegment = { kind: 'text' | 'mention' | 'url'; text: string; href?: string };
const messageSegmentsCache = new Map<string, readonly ImTextSegment[]>();

/** 同时切分 @ 提及与 http(s) 链接，供普通消息气泡渲染（纯 React + 有界缓存避免滚动重复解析） */
export function splitMessageSegments(
  text: string,
  mentions?: readonly PluginImMention[],
): Array<{ kind: 'text' | 'mention' | 'url'; text: string; href?: string }> {
  if (!text) return [];
  const { key: mentionKey } = getMentionRegex(mentions);
  const cacheKey = text.length <= 2000 ? `${mentionKey}\0${text}` : '';
  if (cacheKey) {
    const cached = messageSegmentsCache.get(cacheKey);
    if (cached) {
      messageSegmentsCache.delete(cacheKey);
      messageSegmentsCache.set(cacheKey, cached);
      return [...cached];
    }
  }
  const mentionParts = splitMentionSegments(text, mentions);
  const out: ImTextSegment[] = [];
  for (const part of mentionParts) {
    if (part.isMention) {
      out.push({ kind: 'mention', text: part.text });
      continue;
    }
    const raw: string = part.text;
    let last = 0;
    for (const m of raw.matchAll(URL_IN_TEXT_RE)) {
      if (m.index === undefined) continue;
      let token: string = m[0];
      let trail = '';
      const pm = TRAILING_PUNCT_RE.exec(token);
      if (pm) {
        // 保留成对圆括号（如维基百科 URL），其余末尾标点剥离回纯文本
        let cut: string = pm[0];
        let body: string = token.slice(0, token.length - cut.length);
        while (cut.startsWith(')') && (body.match(/\(/gu)?.length ?? 0) > (body.match(/\)/gu)?.length ?? 0)) {
          body += ')';
          cut = cut.slice(1);
        }
        token = body;
        trail = cut;
      }
      const safe = safeHttpsUrl(token);
      if (!safe) continue;
      if (m.index > last) out.push({ kind: 'text', text: raw.slice(last, m.index) });
      out.push({ kind: 'url', text: token, href: safe });
      if (trail) out.push({ kind: 'text', text: trail });
      last = m.index + m[0].length;
    }
    if (last < raw.length) out.push({ kind: 'text', text: raw.slice(last) });
  }
  if (cacheKey) {
    messageSegmentsCache.set(cacheKey, out);
    while (messageSegmentsCache.size > SEGMENTS_CACHE_MAX) {
      const oldest = messageSegmentsCache.keys().next().value;
      if (oldest === undefined) break;
      messageSegmentsCache.delete(oldest);
    }
  }
  return out;
}

/** 消息日期键（上海时间 YYYY-MM-DD）；无时间返回空串 */
export function messageDayKey(ts: number | string): string {
  const sec = tsSeconds(ts);
  return sec === null ? '' : dayKey(sec);
}

/** 消息流日期分隔线文案：今天 / 昨天 / 一周内星期几 / 今年 M月D日 / 跨年 YYYY年M月D日 */
export function dateDividerLabel(ts: number | string, nowSec: number = Date.now() / 1000): string {
  const sec = tsSeconds(ts);
  if (sec === null) return '';
  const day: string = dayKey(sec);
  if (day === dayKey(nowSec)) return '今天';
  if (day === dayKey(nowSec - 86400)) return '昨天';
  const [y, m, d] = day.split('-').map(Number);
  const [ny, nm, nd] = dayKey(nowSec).split('-').map(Number);
  const daysAgo: number = Math.round((Date.UTC(ny, nm - 1, nd) - Date.UTC(y, m - 1, d)) / 86400000);
  if (daysAgo > 1 && daysAgo < 7) return WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
  return y === ny ? `${m}月${d}日` : `${y}年${m}月${d}日`;
}

/** 同人 5 分钟内连续普通消息合并：隐藏后续头像与姓名，保留悬停时间，供动态四态圆角复用 */
export function shouldMergeMessages(prev: ImMessage | undefined, cur: ImMessage): boolean {
  if (!prev) return false;
  if (prev.deleted || cur.deleted) return false;
  if (prev.card || cur.card || prev.summaryCard || cur.summaryCard) return false;
  if (isTopicRootMessage(prev) || isTopicRootMessage(cur)) return false;
  if (cur.replyTo) return false;
  if (prev.sender.kind === 'system' || cur.sender.kind === 'system') return false;
  if (prev.sender.isSelf !== cur.sender.isSelf) return false;
  const sameSender: boolean = prev.sender.id && cur.sender.id
    ? prev.sender.id === cur.sender.id
    : prev.sender.name === cur.sender.name;
  if (!sameSender) return false;
  const t1 = tsSeconds(prev.createdAt);
  const t2 = tsSeconds(cur.createdAt);
  if (t1 === null || t2 === null) return false;
  if (dayKey(t1) !== dayKey(t2)) return false;
  const gap: number = t2 - t1;
  return gap >= 0 && gap <= IM_MERGE_WINDOW_SEC;
}

export interface ImMessageGroupFlag {
  showDateDiv: boolean;
  merged: boolean;
  isGroupStart: boolean;
  isGroupEnd: boolean;
}

/** 一次遍历计算每条展示行的日期分隔、同人合并、块首 isGroupStart 与块尾 isGroupEnd（支撑首/中/末/单条四态动态圆角） */
export function computeMessageGroupFlags(rows: readonly ImDisplayRow[]): ImMessageGroupFlag[] {
  const showDate: boolean[] = rows.map((row, idx) => {
    const prev = idx > 0 ? rows[idx - 1] : undefined;
    const curTs = row.kind === 'system' ? row.createdAt : row.message.createdAt;
    const prevTs = prev ? (prev.kind === 'system' ? prev.createdAt : prev.message.createdAt) : '';
    const curDay = messageDayKey(curTs);
    const prevDay = prevTs ? messageDayKey(prevTs) : '';
    return Boolean(curDay && curDay !== prevDay);
  });
  const mergedList: boolean[] = rows.map((row, idx) => {
    if (row.kind !== 'message' || showDate[idx]) return false;
    const prev = idx > 0 ? rows[idx - 1] : undefined;
    if (!prev || prev.kind !== 'message') return false;
    return shouldMergeMessages(prev.message, row.message);
  });
  return rows.map((row, idx) => {
    if (row.kind !== 'message') {
      return { showDateDiv: showDate[idx], merged: false, isGroupStart: true, isGroupEnd: true };
    }
    const merged = mergedList[idx];
    const nextMerges = idx + 1 < rows.length && mergedList[idx + 1];
    return {
      showDateDiv: showDate[idx],
      merged,
      isGroupStart: !merged,
      isGroupEnd: !nextMerges,
    };
  });
}

/** 剔除已被 richBlocks 内嵌或 summaryCard 完整表达的占位附件（根治合并转发双卡套娃） */
export function filterRedundantAttachments(
  attachments: readonly ImAttachment[],
  summaryCard: ImSummaryCard | undefined,
  inlineImageKeys: ReadonlySet<string>,
): ImAttachment[] {
  return attachments.filter((att: ImAttachment) => {
    if (att.resourceKey && inlineImageKeys.has(att.resourceKey)) return false;
    if (summaryCard?.variant === 'forward' && att.kind === 'merge_forward') return false;
    if (
      summaryCard
      && !att.resourceKey
      && ((summaryCard.variant === 'share_chat' && att.kind === 'share_chat')
        || (summaryCard.variant === 'share_user' && att.kind === 'share_user'))
    ) {
      return false;
    }
    return true;
  });
}

export type ImBareMediaKind = 'none' | 'image' | 'sticker';

/** 判断消息是否应剥离气泡外框：纯图保留 1px 细边零内边距，纯贴纸 104×104 无框；带引用/正文/反应/话题内联则恢复气泡 */
export function classifyBareMedia(
  m: Pick<ImMessage, 'deleted' | 'card' | 'summaryCard' | 'replyTo' | 'reactions' | 'isEdited'>,
  opts: {
    hasRichBlocks: boolean;
    hasVisibleText: boolean;
    hasThreadInline: boolean;
    imageAtts: readonly ImAttachment[];
    otherAttsCount: number;
    localImagesCount: number;
  },
): ImBareMediaKind {
  if (
    m.deleted
    || m.card
    || m.summaryCard
    || m.replyTo
    || m.isEdited
    || (m.reactions && m.reactions.length > 0)
    || opts.hasRichBlocks
    || opts.hasVisibleText
    || opts.hasThreadInline
    || opts.otherAttsCount > 0
  ) {
    return 'none';
  }
  const totalImgs = opts.imageAtts.length + opts.localImagesCount;
  if (totalImgs === 0) return 'none';
  if (opts.localImagesCount === 0 && opts.imageAtts.length === 1 && opts.imageAtts[0].kind === 'sticker') {
    return 'sticker';
  }
  return 'image';
}

export type ImActionToolbarPlacement = 'inline-right' | 'inline-left' | 'bubble-top-right' | 'meta-right';

export interface ImRectLike {
  left: number;
  right: number;
  top: number;
  width: number;
  height: number;
}

/**
 * 3 级防裁切悬停工具栏定位：
 * 1) inline-right（或镜像靠右消息 inline-left）：气泡旁侧有余量紧贴 4px；
 * 2) bubble-top-right：旁侧放不下且气泡够宽时，右缘齐平骑压在气泡顶边；
 * 3) meta-right：均放不下时回退到主内容列右缘、姓名行齐平或气泡正上方 2px。
 */
export function computeActionToolbarPlacement(input: {
  origin: Pick<ImRectLike, 'left' | 'top'>;
  main: ImRectLike;
  bubble: ImRectLike;
  meta?: ImRectLike | null;
  toolbarWidth: number;
  toolbarHeight: number;
  mirrored?: boolean;
}): { placement: ImActionToolbarPlacement; left: number; top: number } {
  const { origin, main, bubble, meta, toolbarWidth, toolbarHeight, mirrored } = input;
  const tw = Math.max(24, toolbarWidth);
  const th = Math.max(24, toolbarHeight);
  const rightSpace = main.right - bubble.right;
  const leftSpace = bubble.left - main.left;

  if (mirrored && leftSpace >= tw + 4) {
    return {
      placement: 'inline-left',
      left: Math.round(bubble.left - origin.left - tw - 4),
      top: Math.round(bubble.top - origin.top),
    };
  }
  if (!mirrored && rightSpace >= tw + 4) {
    return {
      placement: 'inline-right',
      left: Math.round(bubble.right - origin.left + 4),
      top: Math.round(bubble.top - origin.top),
    };
  }
  if (mirrored && rightSpace >= tw + 4) {
    return {
      placement: 'inline-right',
      left: Math.round(bubble.right - origin.left + 4),
      top: Math.round(bubble.top - origin.top),
    };
  }
  if (bubble.width >= tw + 8) {
    return {
      placement: 'bubble-top-right',
      left: Math.round(bubble.right - origin.left - tw),
      top: Math.round(bubble.top - origin.top - th / 2),
    };
  }
  const clampedLeft = Math.max(0, main.width - tw) + (main.left - origin.left);
  const top = meta ? meta.top - origin.top - 2 : bubble.top - origin.top - th - 2;
  return {
    placement: 'meta-right',
    left: Math.round(clampedLeft),
    top: Math.round(top),
  };
}

/** 判定某段 `@提及` 是否命中当前登录者或 @所有人（决定蓝底白字胶囊 vs 纯蓝字） */
export function isMentionSelfOrAll(
  rawText: string,
  mentions: readonly PluginImMention[] | undefined,
  selfCtx: { ids?: ReadonlySet<string>; names?: ReadonlySet<string> } = {},
): boolean {
  const cleanName = rawText.replace(/^@/u, '').trim();
  if (!cleanName) return false;
  if (cleanName === '所有人' || cleanName.toLowerCase() === 'all' || cleanName === '我') return true;
  if (selfCtx.names?.has(cleanName)) return true;
  if (mentions && mentions.length > 0) {
    for (const m of mentions) {
      if (m.name.trim() !== cleanName) continue;
      if (m.is_all === true || m.id === 'all') return true;
      if (m.id && selfCtx.ids?.has(m.id)) return true;
    }
  }
  return false;
}

export type ImMessageAlign = 'left' | 'between';
export const IM_ALIGN_STORAGE_KEY = 'covey.im.msgAlign.v1';

/** 读取聊天区气泡对齐偏好：默认全左对齐，可选「我的消息靠右」 */
export function loadImMessageAlign(): ImMessageAlign {
  if (typeof localStorage === 'undefined') return 'left';
  try {
    return localStorage.getItem(IM_ALIGN_STORAGE_KEY) === 'between' ? 'between' : 'left';
  } catch {
    return 'left';
  }
}

/** 持久化聊天区气泡对齐偏好 */
export function saveImMessageAlign(mode: ImMessageAlign): boolean {
  if (typeof localStorage === 'undefined') return false;
  try {
    localStorage.setItem(IM_ALIGN_STORAGE_KEY, mode);
    return true;
  } catch {
    return false;
  }
}

/** 0 ms 检索当前会话已加载消息（供会话内搜索抽屉与服务端 im_search(chat_id) 互补去重） */
export function searchLocalChatMessages(
  query: string,
  messages: readonly ImMessage[],
  chat: Pick<ImChatSummary, 'chatId' | 'title' | 'chatType' | 'avatarKey' | 'avatarFallback' | 'openUrl'>,
  limit = 30,
): ImSearchMessageHit[] {
  const kw = query.trim().toLowerCase();
  if (!kw || !chat.chatId) return [];
  const hits: Array<{ hit: ImSearchMessageHit; ts: number }> = [];
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.deleted || isSystemMessage(m)) continue;
    const hay = [
      m.text,
      m.card?.header?.title ?? '',
      m.summaryCard?.title ?? '',
      ...(m.summaryCard?.previews?.map((p) => `${p.sender} ${p.text}`) ?? []),
      m.sender.name,
    ]
      .filter(Boolean)
      .join(' ');
    if (!hay || !hay.toLowerCase().includes(kw)) continue;
    let rawSnip = (m.text || '').trim();
    if (!rawSnip || !rawSnip.toLowerCase().includes(kw)) {
      if (m.summaryCard) {
        const hitLine = m.summaryCard.previews?.find((p) => `${p.sender} ${p.text}`.toLowerCase().includes(kw));
        rawSnip = hitLine
          ? `${m.summaryCard.title} · ${hitLine.sender ? `${hitLine.sender}：` : ''}${hitLine.text}`
          : m.summaryCard.title;
      } else if (m.card?.header?.title) {
        rawSnip = m.card.header.title;
      }
    }
    if (!rawSnip) rawSnip = hay.trim();
    hits.push({
      ts: tsSeconds(m.createdAt) ?? 0,
      hit: {
        msgId: m.msgId,
        chatId: chat.chatId,
        chatTitle: chat.title || chat.chatId,
        chatType: chat.chatType,
        chatAvatarKey: chat.avatarKey,
        chatAvatarFallback: chat.avatarFallback || fallbackChar(chat.title || chat.chatId),
        senderName: m.sender.name,
        snippet: rawSnip.length > 220 ? `${rawSnip.slice(0, 219)}…` : rawSnip,
        ...(m.pos ? { pos: m.pos } : {}),
        createdAt: m.createdAt,
        openUrl: m.openUrl || chat.openUrl || null,
        matchSource: 'local',
      },
    });
    if (hits.length >= limit * 2) break;
  }
  hits.sort((a, b) => b.ts - a.ts);
  return hits.slice(0, limit).map((x) => x.hit);
}

/** 置顶网格折叠计算：默认 2 行，超出时末格让给展开圆钮并汇总折叠项未读（未免打扰优先红，全免打扰灰） */
export function computePinnedCollapse(
  pinned: readonly ImChatSummary[],
  cols: number,
  opts: { expanded?: boolean; rows?: number; pinnedTotal?: number } = {},
): {
  visible: ImChatSummary[];
  hidden: ImChatSummary[];
  showExpand: boolean;
  showCollapse: boolean;
  hiddenUnread: number;
  hiddenHasDot: boolean;
  hiddenAllMuted: boolean;
  totalCount: number;
} {
  const safeCols: number = Math.max(3, Math.floor(cols));
  const rows: number = Math.max(1, Math.floor(opts.rows ?? 2));
  const cap: number = safeCols * rows;
  const totalCount: number = Math.max(pinned.length, opts.pinnedTotal ?? 0);
  if (pinned.length <= cap) {
    return {
      visible: [...pinned],
      hidden: [],
      showExpand: false,
      showCollapse: false,
      hiddenUnread: 0,
      hiddenHasDot: false,
      hiddenAllMuted: false,
      totalCount,
    };
  }
  if (opts.expanded) {
    return {
      visible: [...pinned],
      hidden: [],
      showExpand: false,
      showCollapse: true,
      hiddenUnread: 0,
      hiddenHasDot: false,
      hiddenAllMuted: false,
      totalCount,
    };
  }
  const visible: ImChatSummary[] = pinned.slice(0, Math.max(1, cap - 1));
  const hidden: ImChatSummary[] = pinned.slice(visible.length);
  let redCount = 0;
  let redDot = false;
  let mutedCount = 0;
  let mutedDot = false;
  for (const c of hidden) {
    const cnt: number = c.unreadHint === 'count' ? c.unreadCount : 0;
    const dot: boolean = c.dirty || c.unreadHint === 'dot';
    if (c.muted) {
      mutedCount += cnt;
      if (dot) mutedDot = true;
    } else {
      redCount += cnt;
      if (dot) redDot = true;
    }
  }
  const hasRed: boolean = redCount > 0 || redDot;
  return {
    visible,
    hidden,
    showExpand: true,
    showCollapse: false,
    hiddenUnread: hasRed ? redCount : mutedCount,
    hiddenHasDot: hasRed ? (redCount === 0 && redDot) : (mutedCount === 0 && mutedDot),
    hiddenAllMuted: !hasRed && (mutedCount > 0 || mutedDot),
    totalCount,
  };
}

/** 附件发送时的本地占位摘要（用于无文字纯附件发送的会话副标题与回执） */
export function imAttachmentSummaryText(files: readonly SayFile[]): string {
  if (!files.length) return '';
  const imgs = files.filter((f: SayFile) => f.mime.startsWith('image/'));
  if (imgs.length === files.length) {
    return imgs.length === 1 ? '[图片]' : `[图片] ×${imgs.length}`;
  }
  if (files.length === 1) return `[文件] ${files[0].name}`;
  return `[文件] ${files[0].name} 等 ${files.length} 个附件`;
}

export const IM_DRAFTS_STORAGE_PREFIX = 'covey.im.drafts.v1:';
export const IM_DRAFTS_MAX_ENTRIES = 80;
export const IM_DRAFT_TEXT_MAX = 4000;

function draftStorageKey(scope: string): string {
  return `${IM_DRAFTS_STORAGE_PREFIX}${scope.replace(/\n/gu, ':')}`;
}

/** 从 localStorage 读取按 (account, appKey) 隔离的会话草稿表（隐私模式/无 DOM 时静默降级为空） */
export function loadImDrafts(scope: string): Map<string, ImSavedDraft> {
  const out = new Map<string, ImSavedDraft>();
  if (!scope || typeof localStorage === 'undefined') return out;
  try {
    const raw = localStorage.getItem(draftStorageKey(scope));
    if (!raw) return out;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return out;
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (!k || k === 'none') continue;
      const o = asObj(v);
      const text: string = typeof o.text === 'string' ? o.text.slice(0, IM_DRAFT_TEXT_MAX) : '';
      const mentions = normalizeMentions(o.mentions).slice(0, 30);
      const ro = asObj(o.replyTo);
      const rId = asStr(ro.msgId);
      const replyTo: ImReplyRef | null = rId
        ? { msgId: rId, senderName: asStr(ro.senderName), snippet: asStr(ro.snippet) }
        : null;
      if (!text.trim() && !mentions.length && !replyTo) continue;
      out.set(k, {
        text,
        mentions,
        replyTo,
        replyInThread: o.replyInThread === true,
        ...(typeof o.syncToChat === 'boolean' ? { syncToChat: o.syncToChat } : {}),
        updatedAt: Math.max(0, Math.floor(asNum(o.updatedAt) ?? 0)),
      });
    }
  } catch {
    // 隐私模式或存储损坏：降级为纯内存草稿
  }
  return out;
}

/** 将会话草稿表裁剪后写入 localStorage（最多保留 80 条最新草稿） */
export function persistImDrafts(scope: string, drafts: ReadonlyMap<string, ImSavedDraft>): boolean {
  if (!scope || typeof localStorage === 'undefined') return false;
  try {
    const entries = Array.from(drafts.entries())
      .filter(([k, d]) => Boolean(k && k !== 'none' && (d.text.trim() || d.mentions.length || d.replyTo)))
      .sort((a, b) => b[1].updatedAt - a[1].updatedAt)
      .slice(0, IM_DRAFTS_MAX_ENTRIES);
    if (!entries.length) {
      localStorage.removeItem(draftStorageKey(scope));
      return true;
    }
    const obj: Record<string, ImSavedDraft> = {};
    for (const [k, d] of entries) {
      obj[k] = {
        text: d.text.slice(0, IM_DRAFT_TEXT_MAX),
        mentions: d.mentions.slice(0, 30),
        replyTo: d.replyTo,
        replyInThread: d.replyInThread,
        ...(typeof d.syncToChat === 'boolean' ? { syncToChat: d.syncToChat } : {}),
        updatedAt: d.updatedAt,
      };
    }
    localStorage.setItem(draftStorageKey(scope), JSON.stringify(obj));
    return true;
  } catch {
    return false;
  }
}

/** 更新单条会话草稿并立即持久化到 localStorage */
export function saveImDraft(
  scope: string,
  drafts: ReadonlyMap<string, ImSavedDraft>,
  draftKey: string,
  draft: Omit<ImSavedDraft, 'updatedAt'> | null,
  nowMs: number = Date.now(),
): Map<string, ImSavedDraft> {
  const next = new Map<string, ImSavedDraft>(drafts);
  if (!draftKey || draftKey === 'none') return next;
  if (!draft || (!draft.text.trim() && !draft.mentions.length && !draft.replyTo)) {
    next.delete(draftKey);
  } else {
    next.set(draftKey, {
      text: draft.text.slice(0, IM_DRAFT_TEXT_MAX),
      mentions: draft.mentions.slice(0, 30),
      replyTo: draft.replyTo,
      replyInThread: draft.replyInThread,
      ...(typeof draft.syncToChat === 'boolean' ? { syncToChat: draft.syncToChat } : {}),
      updatedAt: nowMs,
    });
  }
  persistImDrafts(scope, next);
  return next;
}

/** 提取各会话非空草稿单行摘要，供左侧会话列表显示红字 [草稿] */
export function extractChatDraftPreviews(drafts: ReadonlyMap<string, ImSavedDraft>): Map<string, string> {
  const out = new Map<string, string>();
  for (const [key, d] of drafts.entries()) {
    if (!key.startsWith('chat:')) continue;
    const chatId = key.slice(5);
    const clean = d.text.replace(/\s+/gu, ' ').trim();
    if (chatId && clean) {
      out.set(chatId, clean.length > 80 ? `${clean.slice(0, 79)}…` : clean);
    }
  }
  return out;
}

export interface ImGalleryPhotoRef {
  msgId: string;
  resourceKey: string;
  name: string;
  width?: number;
  height?: number;
  knownImageId?: string;
}

function collectCardImages(
  blocks: readonly ImCardBlock[],
  out: Array<{ resourceKey: string; name: string; knownImageId?: string }>,
): void {
  for (const b of blocks) {
    if (b.type === 'image' && (b.resourceKey || b.knownImageId)) {
      out.push({
        resourceKey: b.resourceKey || `img:${b.knownImageId}`,
        name: b.alt || '图片',
        ...(b.knownImageId ? { knownImageId: b.knownImageId } : {}),
      });
    } else if (b.type === 'rich') {
      for (const rb of b.blocks) {
        if (rb.type === 'image' && (rb.resourceKey || rb.knownImageId)) {
          out.push({
            resourceKey: rb.resourceKey || `img:${rb.knownImageId}`,
            name: '图片',
            ...(rb.knownImageId ? { knownImageId: rb.knownImageId } : {}),
          });
        }
      }
    } else if (b.type === 'columns') {
      for (const col of b.columns) collectCardImages(col.blocks, out);
    } else if (b.type === 'panel' || b.type === 'container') {
      collectCardImages(b.blocks, out);
    }
  }
}

/** 按消息先后顺序收集一组消息内的全部图片资源（覆盖普通附件、richBlocks 混排图与卡片内图），去重保序供多图灯箱左右切换 */
export function collectMessagesImageRefs(messages: readonly ImMessage[]): ImGalleryPhotoRef[] {
  const out: ImGalleryPhotoRef[] = [];
  const seen = new Set<string>();
  const pushOne = (item: ImGalleryPhotoRef): void => {
    const key = `${item.msgId}\n${item.resourceKey}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push(item);
  };
  for (const m of messages) {
    if (m.deleted) continue;
    if (m.card) {
      const cardImgs: Array<{ resourceKey: string; name: string; knownImageId?: string }> = [];
      collectCardImages(m.card.blocks, cardImgs);
      for (const ci of cardImgs) {
        pushOne({
          msgId: m.msgId,
          resourceKey: ci.resourceKey,
          name: ci.name,
          ...(ci.knownImageId ? { knownImageId: ci.knownImageId } : {}),
        });
      }
    }
    if (m.richBlocks?.length) {
      for (const rb of m.richBlocks) {
        if (rb.type === 'image' && rb.resourceKey) {
          pushOne({
            msgId: m.msgId,
            resourceKey: rb.resourceKey,
            name: '图片',
            ...(rb.width ? { width: rb.width } : {}),
            ...(rb.height ? { height: rb.height } : {}),
            ...(rb.knownImageId ? { knownImageId: rb.knownImageId } : {}),
          });
        }
      }
    }
    for (const att of m.attachments) {
      if ((att.kind === 'image' || att.kind === 'sticker') && att.resourceKey) {
        pushOne({
          msgId: m.msgId,
          resourceKey: att.resourceKey,
          name: att.name || '图片',
          ...(att.width ? { width: att.width } : {}),
          ...(att.height ? { height: att.height } : {}),
          ...(att.knownImageId ? { knownImageId: att.knownImageId } : {}),
        });
      }
    }
  }
  return out;
}

function collectCardBlockEmojiKeys(blocks: readonly ImCardBlock[], add: (k: string | undefined) => void): void {
  for (const b of blocks) {
    if (b.type === 'rich') {
      for (const rb of b.blocks) {
        if ('spans' in rb && Array.isArray(rb.spans)) {
          for (const sp of rb.spans) {
            if (sp.type === 'emotion') add(sp.key);
          }
        }
      }
    } else if (b.type === 'columns') {
      for (const col of b.columns) collectCardBlockEmojiKeys(col.blocks, add);
    } else if (b.type === 'panel' || b.type === 'container') {
      collectCardBlockEmojiKeys(b.blocks, add);
    }
  }
}

/** 收集一组消息中全部表情回应 key 与富文本 emotion 片段 key（覆盖卡片内 rich 块，去重保序） */
export function collectMessageEmojiKeys(messages: readonly ImMessage[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const add = (raw: string | undefined): void => {
    const k: string = (raw ?? '').trim();
    if (!k || k.length > 128 || seen.has(k)) return;
    seen.add(k);
    out.push(k);
  };
  for (const m of messages) {
    if (m.deleted) continue;
    if (m.reactions?.length) {
      for (const r of m.reactions) add(r.key);
    }
    if (m.richBlocks?.length) {
      for (const blk of m.richBlocks) {
        if ('spans' in blk && Array.isArray(blk.spans)) {
          for (const sp of blk.spans) {
            if (sp.type === 'emotion') add(sp.key);
          }
        }
      }
    }
    if (m.card) {
      collectCardBlockEmojiKeys(m.card.blocks, add);
    }
  }
  return out;
}

export type ImReadRingKind = 'unread' | 'partial' | 'all';

export interface ImReadRingInfo {
  kind: ImReadRingKind;
  readCount: number;
  unreadCount: number;
  totalCount: number;
  ratio: number;
}

/** 归一化自己发出消息的三态已读环数据（未读灰圈 / 部分已读绿扇形饼环 / 全读绿圈对勾） */
export function classifyReadState(state: ImReadState | undefined): ImReadRingInfo | null {
  if (!state) return null;
  const readCount: number = Math.max(0, Math.floor(state.readCount));
  const unreadCount: number = Math.max(0, Math.floor(state.unreadCount));
  const totalCount: number = Math.max(state.totalCount ?? 0, readCount + unreadCount);
  if (state.allRead === true || (unreadCount === 0 && readCount > 0)) {
    return { kind: 'all', readCount, unreadCount: 0, totalCount: Math.max(totalCount, readCount), ratio: 1 };
  }
  if (readCount === 0) {
    return { kind: 'unread', readCount: 0, unreadCount, totalCount, ratio: 0 };
  }
  const denom: number = Math.max(1, totalCount);
  const ratio: number = Math.min(0.99, Math.max(0.01, readCount / denom));
  return { kind: 'partial', readCount, unreadCount, totalCount, ratio };
}

export interface ImSelfProfile {
  id: string;
  name: string;
  avatarKey: string;
}

export interface ImImageBoxSpec {
  width: number;
  height: number;
  wide: boolean;
  contain: boolean;
  known: boolean;
}

/**
 * 计算聊天单图的确定像素盒（落在 maxWidth × maxHeight 内）：
 * - 传入卡片显式尺寸（explicitWidth / explicitHeight）时跳过聊天大图 80×64 下限与 240×180 占位，按声明尺寸渲染；
 * - compact 模式下按自然尺寸直出且不强抬至 80×64；
 * - 已知原始宽高时按原比例等比缩放，避免 shrink-to-fit 容器内百分比宽塌成 2×2 或外框撑宽留白；
 * - 极窄超宽图给最小高度保护并切 contain 展示完整主体；
 * - 尺寸未知时给稳定骨架宽高，待加载解码后由自然尺寸刷新。
 */
export function computeChatImageBox(input: {
  w?: number;
  h?: number;
  aspectRatio?: number;
  maxWidth?: number;
  maxHeight?: number;
  gone?: boolean;
  explicitWidth?: number;
  explicitHeight?: number;
  fit?: ImCardImageFit;
  compact?: boolean;
}): ImImageBoxSpec {
  if (input.gone) {
    return { width: 160, height: 96, wide: false, contain: false, known: false };
  }
  const rawW: number = typeof input.w === 'number' && Number.isFinite(input.w) && input.w > 0 ? input.w : 0;
  const rawH: number = typeof input.h === 'number' && Number.isFinite(input.h) && input.h > 0 ? input.h : 0;
  const ar: number = typeof input.aspectRatio === 'number' && Number.isFinite(input.aspectRatio) && input.aspectRatio > 0
    ? input.aspectRatio
    : 0;
  const expW: number = typeof input.explicitWidth === 'number' && Number.isFinite(input.explicitWidth) && input.explicitWidth > 0
    ? Math.round(input.explicitWidth)
    : 0;
  const expH: number = typeof input.explicitHeight === 'number' && Number.isFinite(input.explicitHeight) && input.explicitHeight > 0
    ? Math.round(input.explicitHeight)
    : 0;

  if (expW > 0 || expH > 0) {
    const capW: number = Math.max(12, Math.floor(input.maxWidth ?? 600));
    const capH: number = Math.max(12, Math.floor(input.maxHeight ?? 600));
    const natRatio: number = rawW > 0 && rawH > 0 ? rawW / rawH : ar;
    let width: number = expW > 0 ? expW : natRatio > 0 ? Math.round(expH * natRatio) : expH;
    let height: number = expH > 0 ? expH : natRatio > 0 ? Math.round(expW / natRatio) : expW;
    const scale: number = Math.min(1, capW / Math.max(1, width), capH / Math.max(1, height));
    width = Math.max(12, Math.round(width * scale));
    height = Math.max(12, Math.round(height * scale));
    const ratio: number = width / height;
    const wide: boolean = ratio > 2.4;
    const contain: boolean = input.fit === 'contain' ? true : input.fit === 'cover' ? false : wide;
    return { width, height, wide, contain, known: true };
  }

  const maxW: number = Math.max(IM_BARE_IMAGE_MIN_W, Math.floor(input.maxWidth ?? IM_BARE_IMAGE_MAX_W));
  const maxH: number = Math.max(IM_BARE_IMAGE_MIN_H, Math.floor(input.maxHeight ?? IM_BARE_IMAGE_MAX_H));

  if (rawW > 0 && rawH > 0) {
    const ratio: number = rawW / rawH;
    const wide: boolean = ratio > 2.4;
    const scale: number = Math.min(1, maxW / rawW, maxH / rawH);
    let width: number = Math.round(rawW * scale);
    let height: number = Math.round(rawH * scale);
    if (input.compact) {
      width = Math.max(12, Math.min(maxW, width));
      height = Math.max(12, Math.min(maxH, height));
      const contain: boolean = input.fit === 'contain' ? true : input.fit === 'cover' ? false : wide;
      return { width, height, wide, contain, known: true };
    }
    let contain: boolean = input.fit === 'contain' ? true : input.fit === 'cover' ? false : wide;
    if (width < IM_BARE_IMAGE_MIN_W) {
      width = Math.min(maxW, IM_BARE_IMAGE_MIN_W);
      if (rawW < IM_BARE_IMAGE_MIN_W && input.fit !== 'cover') contain = true;
    }
    if (height < IM_BARE_IMAGE_MIN_H) {
      height = Math.min(maxH, IM_BARE_IMAGE_MIN_H);
      if (input.fit !== 'cover') contain = true;
    }
    return {
      width: Math.max(IM_BARE_IMAGE_MIN_W, Math.min(maxW, width)),
      height: Math.max(IM_BARE_IMAGE_MIN_H, Math.min(maxH, height)),
      wide,
      contain,
      known: true,
    };
  }

  if (ar > 0) {
    const clamped: number = Math.max(0.55, Math.min(2.4, ar));
    if (clamped >= 1) {
      const width: number = Math.min(maxW, IM_BARE_IMAGE_FALLBACK_W);
      const height: number = Math.max(IM_BARE_IMAGE_MIN_H, Math.min(maxH, Math.round(width / clamped)));
      return { width, height, wide: ar > 2.4, contain: input.fit === 'contain' || ar > 2.4, known: false };
    }
    const height: number = Math.min(maxH, 220);
    const width: number = Math.max(IM_BARE_IMAGE_MIN_W, Math.min(maxW, Math.round(height * clamped)));
    return { width, height, wide: false, contain: input.fit === 'contain', known: false };
  }

  return {
    width: Math.min(maxW, IM_BARE_IMAGE_FALLBACK_W),
    height: Math.min(maxH, IM_BARE_IMAGE_FALLBACK_H),
    wide: false,
    contain: input.fit === 'contain',
    known: false,
  };
}

/** 判断消息是否已拿到真实服务端 msgId（未挂发送中/失败/不确定态），用于放行操作栏、编辑、撤回与已读查询 */
export function isConfirmedImMessage(m: Pick<ImMessage, 'localStatus'> & { msgId?: string }): boolean {
  if (!m.localStatus) return true;
  if (m.localStatus !== 'sent') return false;
  const id: string = (m.msgId ?? '').trim();
  return Boolean(id) && !id.startsWith('local_');
}

/** 从当前会话消息流与跨会话缓存中解析本人真实头像与姓名，避免刚发出的乐观气泡闪出默认占位头像 */
export function resolveOptimisticSelfSender(
  messages: readonly ImMessage[],
  cached?: ImSelfProfile | null,
): ImMessage['sender'] {
  let id: string = cached?.id && cached.id !== 'self' ? cached.id : '';
  let name: string = cached?.name && cached.name !== '我' ? cached.name : '';
  let avatarKey: string = cached?.avatarKey ?? '';
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const s = messages[i]?.sender;
    if (!s?.isSelf) continue;
    if (!id && s.id && s.id !== 'self') id = s.id;
    if (!name && s.name && s.name !== '我') name = s.name;
    if (!avatarKey && s.avatarKey) avatarKey = s.avatarKey;
    if (id && name && avatarKey) break;
  }
  return {
    id: id || 'self',
    name: name || '我',
    kind: 'user',
    isSelf: true,
    avatarKey,
  };
}

/** 发送确认后更新乐观气泡：拿到真实服务端 msgId 时清除发送中阻塞态、补齐默认可编辑/撤回与本人真实头像 */
export function finalizeSentMessage(
  optimistic: ImMessage,
  parsed: {
    msgId?: string;
    createdAt?: number | string;
    replayed?: boolean;
    sentCount?: number;
    failedCount?: number;
    message?: ImMessage;
  },
  fallbackSelf?: ImSelfProfile | null,
): ImMessage {
  const realId: string = (parsed.message?.msgId || parsed.msgId || '').trim();
  const hasServerId: boolean = Boolean(realId) && !realId.startsWith('local_');
  const finalId: string = realId || optimistic.msgId;
  const hasPartialFail: boolean = Boolean(parsed.failedCount && parsed.failedCount > 0);
  const note: string = hasPartialFail
    ? `已发出 ${parsed.sentCount ?? 1} 项，${parsed.failedCount} 项未发出`
    : '已发出';

  const base: ImMessage = parsed.message
    ? {
        ...parsed.message,
        msgId: finalId,
        sender: {
          ...parsed.message.sender,
          id: parsed.message.sender.id && parsed.message.sender.id !== 'self'
            ? parsed.message.sender.id
            : (optimistic.sender.id !== 'self' ? optimistic.sender.id : (fallbackSelf?.id || 'self')),
          name: parsed.message.sender.name && parsed.message.sender.name !== '我'
            ? parsed.message.sender.name
            : (optimistic.sender.name !== '我' ? optimistic.sender.name : (fallbackSelf?.name || '我')),
          avatarKey: parsed.message.sender.avatarKey || optimistic.sender.avatarKey || fallbackSelf?.avatarKey || '',
          isSelf: true,
        },
        createdAt: parsed.message.createdAt || parsed.createdAt || optimistic.createdAt,
        clientMsgId: parsed.message.clientMsgId || optimistic.clientMsgId,
        replayed: parsed.replayed,
        ...(optimistic.localFiles?.length ? { localFiles: optimistic.localFiles } : {}),
      }
    : {
        ...optimistic,
        msgId: finalId,
        createdAt: parsed.createdAt || optimistic.createdAt,
        replayed: parsed.replayed,
      };

  const hasLocalImgFiles: boolean = Boolean(optimistic.localFiles?.some((f) => f.mime.startsWith('image/')));
  const serverHasImgKey: boolean = Boolean(
    base.attachments.some((a) => (a.kind === 'image' || a.kind === 'sticker') && Boolean(a.resourceKey)),
  );
  const needsLocalPreview: boolean = hasLocalImgFiles && !serverHasImgKey;
  const canDefaultEdit: boolean = !base.card && !base.summaryCard && Boolean(base.text.trim() || base.richBlocks?.length);

  if (hasServerId) {
    const keepSentBadge: boolean = needsLocalPreview || hasPartialFail;
    return {
      ...base,
      canRecall: base.canRecall ?? true,
      ...(base.canEdit !== undefined ? { canEdit: base.canEdit } : canDefaultEdit ? { canEdit: true } : {}),
      localStatus: keepSentBadge ? 'sent' : undefined,
      statusNote: keepSentBadge ? note : undefined,
      ...(keepSentBadge ? {} : { localFiles: undefined }),
    };
  }

  return {
    ...base,
    localStatus: 'sent',
    statusNote: note,
  };
}

export interface ImSearchSectionSlice<T> {
  visible: T[];
  hiddenCount: number;
  canExpand: boolean;
}

/** 全局搜索会话区默认展示前 limit 条，避免会话命中挤出首屏挡住下方远端聊天记录 */
export function sliceSearchSection<T>(
  items: readonly T[],
  expanded: boolean,
  limit: number = IM_SEARCH_CHAT_PREVIEW_LIMIT,
): ImSearchSectionSlice<T> {
  const cap: number = Math.max(1, Math.floor(limit));
  if (expanded || items.length <= cap) {
    return { visible: [...items], hiddenCount: 0, canExpand: false };
  }
  return {
    visible: items.slice(0, cap),
    hiddenCount: items.length - cap,
    canExpand: true,
  };
}

/** 归一化平台下发的撤回/编辑有效窗口秒数（0 表示不限时，正数夹紧在协议上限内） */
export function normalizeOpWindowSeconds(raw: unknown): number | undefined {
  const n = asNum(raw);
  if (n === undefined || !Number.isFinite(n) || n < 0) return undefined;
  const sec: number = Math.floor(n);
  if (sec === 0) return 0;
  return Math.min(PLUGIN_IM_WINDOW_MAX_SECONDS, sec);
}

/** 校验消息是否仍在动态撤回/编辑时限窗口内（0 为不限时，未下发返回 true 交由原逻辑判定） */
export function isWithinOperationWindow(
  createdAt: number | string | undefined,
  windowSeconds: number | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (windowSeconds === undefined || windowSeconds === 0) return true;
  if (windowSeconds < 0) return false;
  const sentSec: number | null = tsSeconds(createdAt);
  if (sentSec === null) return true;
  const elapsedSec: number = nowMs / 1000 - sentSec;
  return elapsedSec <= windowSeconds;
}

/** 判断某条本人消息是否允许展示「撤回」入口：绝不对他人消息、已撤回或未拿回服务端 ID 的本地消息露出 */
export function canRecallOwnMessage(
  m: Pick<ImMessage, 'sender' | 'deleted' | 'localStatus' | 'canRecall'> & { msgId?: string; createdAt?: number | string },
  capEnabled: boolean,
  hasExplicitFlags = false,
  windowSeconds?: number,
  nowMs?: number,
): boolean {
  if (!capEnabled || !m.sender.isSelf || m.deleted || !isConfirmedImMessage(m)) return false;
  if (m.canRecall === false) return false;
  if (!isWithinOperationWindow(m.createdAt, windowSeconds, nowMs)) return false;
  if (m.canRecall === true) return true;
  if (windowSeconds === 0) return true;
  return !hasExplicitFlags;
}

/** 判断某条本人消息是否允许展示「编辑」入口：绝不对他人消息、卡片、合并转发、已撤回或未拿回服务端 ID 的本地消息露出 */
export function canEditOwnMessage(
  m: Pick<ImMessage, 'sender' | 'deleted' | 'localStatus' | 'canEdit' | 'card' | 'summaryCard' | 'text' | 'richBlocks'> & { msgId?: string; createdAt?: number | string },
  capEnabled: boolean,
  hasExplicitFlags = false,
  windowSeconds?: number,
  nowMs?: number,
): boolean {
  if (!capEnabled || !m.sender.isSelf || m.deleted || !isConfirmedImMessage(m)) return false;
  if (m.canEdit === false) return false;
  if (m.card || m.summaryCard) return false;
  if (!isWithinOperationWindow(m.createdAt, windowSeconds, nowMs)) return false;
  if (m.canEdit === true) return true;
  if (windowSeconds === 0) return Boolean(m.text.trim() || (m.richBlocks && m.richBlocks.length > 0));
  if (hasExplicitFlags) return false;
  return Boolean(m.text.trim() || (m.richBlocks && m.richBlocks.length > 0));
}

/** 从消息中提取可编辑的纯文本初始值（普通正文优先，富文本回落串联 spans） */
export function extractEditableMessageText(m: Pick<ImMessage, 'text' | 'richBlocks'>): string {
  if (m.text.trim()) return m.text;
  if (!m.richBlocks?.length) return '';
  const lines: string[] = [];
  for (const b of m.richBlocks) {
    if (b.type === 'code_block') {
      lines.push(b.code);
    } else if ('spans' in b) {
      const line = b.spans
        .map((sp) => {
          if (sp.type === 'at') return sp.isAll ? '@所有人' : `@${sp.name}`;
          if (sp.type === 'emotion') return sp.emoji || `[${sp.label || sp.key}]`;
          if (sp.type === 'link') return sp.text || sp.href;
          return sp.text;
        })
        .join('');
      if (line) lines.push(line);
    }
  }
  return lines.join('\n').trim();
}

/** 原地更新已撤回消息，清除正文/卡片/附件并切至已撤回态 */
export function applyMessageRecalled(messages: readonly ImMessage[], msgId: string): ImMessage[] {
  let changed = false;
  const next = messages.map((m: ImMessage) => {
    if (m.msgId !== msgId) return m;
    changed = true;
    return {
      ...m,
      deleted: true,
      text: '',
      attachments: [],
      card: undefined,
      summaryCard: undefined,
      linkCards: undefined,
      richBlocks: undefined,
      reactions: undefined,
      canEdit: false,
      canRecall: false,
      localStatus: undefined,
      statusNote: undefined,
    };
  });
  return changed ? next : [...messages];
}

/** 原地更新已编辑消息：优先采信服务端返回的标准化消息，否则按提交正文刷新并标 isEdited */
export function applyMessageEdited(
  messages: readonly ImMessage[],
  msgId: string,
  text: string,
  mentions: readonly PluginImMention[] = [],
  serverMsg?: ImMessage,
): ImMessage[] {
  let changed = false;
  const next = messages.map((m: ImMessage) => {
    if (m.msgId !== msgId) return m;
    changed = true;
    if (serverMsg) {
      return {
        ...serverMsg,
        isEdited: true,
        localStatus: undefined,
        statusNote: undefined,
        ...(serverMsg.pos === undefined && m.pos !== undefined ? { pos: m.pos } : {}),
        ...(serverMsg.readState === undefined && m.readState !== undefined ? { readState: m.readState } : {}),
      };
    }
    return {
      ...m,
      text,
      mentions: [...mentions],
      richBlocks: undefined,
      isEdited: true,
      localStatus: undefined,
      statusNote: undefined,
    };
  });
  return changed ? next : [...messages];
}

/** 批量合并 im_read_state 拉回的已读人数至消息流（仅就地替换发生变化的条目） */
export function applyReadStatesToMessages(
  messages: readonly ImMessage[],
  states: readonly ImMessageReadState[],
): ImMessage[] {
  if (!states.length) return [...messages];
  const byId = new Map<string, ImReadState>();
  for (const st of states) {
    byId.set(st.msgId, {
      readCount: st.readCount,
      unreadCount: st.unreadCount,
      ...(st.totalCount !== undefined ? { totalCount: st.totalCount } : {}),
      ...(st.allRead !== undefined ? { allRead: st.allRead } : {}),
    });
  }
  let changed = false;
  const next = messages.map((m: ImMessage) => {
    const incoming = byId.get(m.msgId);
    if (!incoming) return m;
    const prev = m.readState;
    if (
      prev
      && prev.readCount === incoming.readCount
      && prev.unreadCount === incoming.unreadCount
      && prev.totalCount === incoming.totalCount
      && prev.allRead === incoming.allRead
    ) {
      return m;
    }
    changed = true;
    return { ...m, readState: incoming };
  });
  return changed ? next : [...messages];
}

/** 筛选当前会话可见近期本人消息中需要批量查询已读状态的 msg_id（最多 50 条，已全读不再重复查） */
export function selectReadStatePollIds(
  messages: readonly ImMessage[],
  limit: number = IM_READ_STATE_MSGS_MAX,
): string[] {
  const cap: number = Math.max(1, Math.min(IM_READ_STATE_MSGS_MAX, Math.floor(limit)));
  const out: string[] = [];
  for (let i = messages.length - 1; i >= 0 && out.length < cap; i -= 1) {
    const m = messages[i];
    if (!m.sender.isSelf || m.deleted || !isConfirmedImMessage(m) || isSystemMessage(m)) continue;
    const ring = classifyReadState(m.readState);
    if (ring?.kind === 'all') continue;
    out.push(m.msgId);
  }
  return out;
}

/* ============================================================================
 * 性能一二批调度纯逻辑：通知合并、优先级媒体调度、空闲预取规划与已知图片编号回填
 * ============================================================================ */

/** 从会话/文件夹/联系人/成员列表中批量回填后端附带的已知头像图片编号，命中后跳过 im_avatars 往返 */
export function seedInlineMediaFromChats(
  scopeKey: string,
  items: {
    chats?: readonly ImChatSummary[];
    pinned?: readonly ImChatSummary[];
    folders?: readonly ImFolder[];
    contacts?: readonly ImContact[];
    members?: readonly ImMember[];
    searchHits?: readonly ImSearchMessageHit[];
    readUsers?: readonly ImReadUser[];
  },
  nowMs: number = Date.now(),
): boolean {
  if (!scopeKey) return false;
  let seeded = false;
  const putAv = (key: string | undefined, imageId: string | undefined): void => {
    if (!key || !imageId || !IM_IMAGE_ID_RE.test(imageId)) return;
    if (imChatMemory.avatar(scopeKey, key, nowMs) === imageId) return;
    imChatMemory.putAvatar(scopeKey, key, imageId, nowMs);
    seeded = true;
  };
  for (const c of items.chats ?? []) putAv(c.avatarKey, c.knownAvatarId);
  for (const c of items.pinned ?? []) putAv(c.avatarKey, c.knownAvatarId);
  for (const f of items.folders ?? []) putAv(f.avatarKey, f.knownAvatarId);
  for (const c of items.contacts ?? []) putAv(c.avatarKey, c.knownAvatarId);
  for (const m of items.members ?? []) putAv(m.avatarKey, m.knownAvatarId);
  for (const h of items.searchHits ?? []) putAv(h.chatAvatarKey, h.knownAvatarId);
  for (const u of items.readUsers ?? []) putAv(u.avatarKey, u.knownAvatarId);
  return seeded;
}

function seedCardBlockImages(
  scopeKey: string,
  chatId: string,
  msgId: string,
  blocks: readonly ImCardBlock[],
  nowMs: number,
): boolean {
  let seeded = false;
  for (const b of blocks) {
    if (b.type === 'image' && b.resourceKey && b.knownImageId && IM_IMAGE_ID_RE.test(b.knownImageId)) {
      const k = mediaKey(scopeKey, chatId, msgId, b.resourceKey);
      if (imChatMemory.image(k, nowMs)?.id !== b.knownImageId) {
        imChatMemory.putImage(k, { id: b.knownImageId, w: 0, h: 0, savedAt: nowMs }, nowMs);
        seeded = true;
      }
    } else if (b.type === 'rich') {
      for (const rb of b.blocks) {
        if (rb.type === 'image' && rb.resourceKey && rb.knownImageId && IM_IMAGE_ID_RE.test(rb.knownImageId)) {
          const k = mediaKey(scopeKey, chatId, msgId, rb.resourceKey);
          if (imChatMemory.image(k, nowMs)?.id !== rb.knownImageId) {
            imChatMemory.putImage(k, { id: rb.knownImageId, w: rb.width ?? 0, h: rb.height ?? 0, savedAt: nowMs }, nowMs);
            seeded = true;
          }
        } else if ('spans' in rb && Array.isArray(rb.spans)) {
          for (const sp of rb.spans) {
            if (sp.type === 'emotion' && sp.key && sp.knownImageId && IM_IMAGE_ID_RE.test(sp.knownImageId)) {
              if (imChatMemory.emoji(scopeKey, sp.key, nowMs)?.imageId !== sp.knownImageId) {
                imChatMemory.putEmoji(
                  scopeKey,
                  { key: sp.key, imageId: sp.knownImageId, ...(sp.label ? { label: sp.label } : {}), savedAt: nowMs },
                  nowMs,
                );
              }
            }
          }
        }
      }
    } else if (b.type === 'columns') {
      for (const col of b.columns) {
        if (seedCardBlockImages(scopeKey, chatId, msgId, col.blocks, nowMs)) seeded = true;
      }
    } else if (b.type === 'panel' || b.type === 'container') {
      if (seedCardBlockImages(scopeKey, chatId, msgId, b.blocks, nowMs)) seeded = true;
    }
  }
  return seeded;
}

/** 从消息或话题预览中批量回填后端已知的头像、聊天图片与小表情图片编号，命中后免发对应 RPC */
export function seedInlineMediaFromMessages(
  scopeKey: string,
  chatId: string,
  messages: readonly ImMessage[],
  nowMs: number = Date.now(),
): { mediaSeeded: boolean; emojiSeeded: boolean } {
  if (!scopeKey) return { mediaSeeded: false, emojiSeeded: false };
  let mediaSeeded = false;
  let emojiSeeded = false;
  for (const m of messages) {
    if (m.sender.avatarKey && m.sender.knownAvatarId && IM_IMAGE_ID_RE.test(m.sender.knownAvatarId)) {
      if (imChatMemory.avatar(scopeKey, m.sender.avatarKey, nowMs) !== m.sender.knownAvatarId) {
        imChatMemory.putAvatar(scopeKey, m.sender.avatarKey, m.sender.knownAvatarId, nowMs);
        mediaSeeded = true;
      }
    }
    if (m.threadPreview?.length) {
      for (const p of m.threadPreview) {
        if (p.sender.avatarKey && p.sender.knownAvatarId && IM_IMAGE_ID_RE.test(p.sender.knownAvatarId)) {
          if (imChatMemory.avatar(scopeKey, p.sender.avatarKey, nowMs) !== p.sender.knownAvatarId) {
            imChatMemory.putAvatar(scopeKey, p.sender.avatarKey, p.sender.knownAvatarId, nowMs);
            mediaSeeded = true;
          }
        }
      }
    }
    if (chatId) {
      for (const att of m.attachments) {
        if (att.resourceKey && att.knownImageId && IM_IMAGE_ID_RE.test(att.knownImageId)) {
          const k = mediaKey(scopeKey, chatId, m.msgId, att.resourceKey);
          if (imChatMemory.image(k, nowMs)?.id !== att.knownImageId) {
            imChatMemory.putImage(
              k,
              { id: att.knownImageId, w: att.width ?? 0, h: att.height ?? 0, savedAt: nowMs },
              nowMs,
            );
            mediaSeeded = true;
          }
        }
      }
      if (m.card && seedCardBlockImages(scopeKey, chatId, m.msgId, m.card.blocks, nowMs)) {
        mediaSeeded = true;
      }
    }
    if (m.richBlocks?.length) {
      for (const b of m.richBlocks) {
        if (b.type === 'image' && chatId && b.resourceKey && b.knownImageId && IM_IMAGE_ID_RE.test(b.knownImageId)) {
          const k = mediaKey(scopeKey, chatId, m.msgId, b.resourceKey);
          if (imChatMemory.image(k, nowMs)?.id !== b.knownImageId) {
            imChatMemory.putImage(
              k,
              { id: b.knownImageId, w: b.width ?? 0, h: b.height ?? 0, savedAt: nowMs },
              nowMs,
            );
            mediaSeeded = true;
          }
        } else if ('spans' in b && Array.isArray(b.spans)) {
          for (const sp of b.spans) {
            if (sp.type === 'emotion' && sp.key && sp.knownImageId && IM_IMAGE_ID_RE.test(sp.knownImageId)) {
              if (imChatMemory.emoji(scopeKey, sp.key, nowMs)?.imageId !== sp.knownImageId) {
                imChatMemory.putEmoji(
                  scopeKey,
                  { key: sp.key, imageId: sp.knownImageId, ...(sp.label ? { label: sp.label } : {}), savedAt: nowMs },
                  nowMs,
                );
                emojiSeeded = true;
              }
            }
          }
        }
      }
    }
    if (m.reactions?.length) {
      for (const r of m.reactions) {
        if (r.key && r.knownImageId && IM_IMAGE_ID_RE.test(r.knownImageId)) {
          if (imChatMemory.emoji(scopeKey, r.key, nowMs)?.imageId !== r.knownImageId) {
            imChatMemory.putEmoji(
              scopeKey,
              { key: r.key, imageId: r.knownImageId, ...(r.label ? { label: r.label } : {}), savedAt: nowMs },
              nowMs,
            );
            emojiSeeded = true;
          }
        }
      }
    }
  }
  return { mediaSeeded, emojiSeeded };
}

export interface ImRefreshCoalescer {
  /** 请求一次列表静默刷新：窗口外立即放行（第 1 次），窗口内合并到尾刷（每 5 秒最多 2 次） */
  request: (nowMs?: number, minDelayMs?: number) => { mode: 'now' } | { mode: 'defer'; delayMs: number };
  /** 尾刷定时器到点真正发出时记录计数 */
  markFired: (nowMs?: number) => void;
  /** 手动刷新成功后重置当前窗口起点，避免随后立刻重复刷 */
  markManual: (nowMs?: number) => void;
  reset: () => void;
}

/**
 * 列表静默刷新合并器：任意 5 秒窗口内最多放行 2 次（首条通知立即刷，窗口内后续通知合并成一次尾刷）。
 */
export function createImRefreshCoalescer(opts: {
  windowMs?: number;
  maxPerWindow?: number;
  minTrailingDelayMs?: number;
} = {}): ImRefreshCoalescer {
  const windowMs = Math.max(500, opts.windowMs ?? IM_LIST_REFRESH_WINDOW_MS);
  const maxPerWindow = Math.max(1, opts.maxPerWindow ?? IM_LIST_REFRESH_MAX_PER_WINDOW);
  const defaultTrailingDelay = Math.max(100, opts.minTrailingDelayMs ?? IM_DIRTY_DEBOUNCE_MS);
  let windowStart = 0;
  let fired = 0;

  const rollWindow = (nowMs: number): void => {
    if (windowStart === 0 || nowMs - windowStart >= windowMs) {
      windowStart = nowMs;
      fired = 0;
    }
  };

  return {
    request(nowMs: number = Date.now(), minDelayMs?: number) {
      rollWindow(nowMs);
      if (fired === 0) {
        fired = 1;
        return { mode: 'now' };
      }
      if (fired < maxPerWindow) {
        // 窗口内第 2 次：等待至少半窗口或用户指定的最小合并间隔，把密集通知合并成一次尾刷
        const remain = Math.max(0, windowStart + windowMs - nowMs);
        const target = Math.max(defaultTrailingDelay, minDelayMs ?? Math.min(remain, Math.round(windowMs * 0.5)));
        return { mode: 'defer', delayMs: Math.min(windowMs, Math.max(defaultTrailingDelay, target)) };
      }
      // 本窗口 2 次配额已满：推迟到窗口结束时刻进入下一窗口
      const untilNext = Math.max(defaultTrailingDelay, windowStart + windowMs - nowMs);
      return { mode: 'defer', delayMs: untilNext };
    },
    markFired(nowMs: number = Date.now()) {
      rollWindow(nowMs);
      fired += 1;
    },
    markManual(nowMs: number = Date.now()) {
      windowStart = nowMs;
      fired = 1;
    },
    reset() {
      windowStart = 0;
      fired = 0;
    },
  };
}

export interface ImMediaSlotLease {
  acquired: boolean;
  release: () => void;
}

export interface ImMediaScheduler {
  acquire: (req: {
    key: string;
    chatId: string;
    scope: string;
    priority: ImMediaPriority;
    pinned?: boolean;
  }) => Promise<ImMediaSlotLease>;
  bumpPriority: (key: string, priority: ImMediaPriority) => boolean;
  cancelOtherChats: (keepChatId: string, scope: string) => number;
  cancelAll: () => number;
  stats: () => { running: number; waiting: number };
}

/**
 * 聊天图片并发调度器：
 * - 按优先级（灯箱 > 视口内 > 视口附近 > 后台）出队，同优先级先入先出；
 * - 切会话/切作用域时立即丢弃旧会话未发出队列项；
 * - 配合调用方在限流等待前释放槽位，避免重试等待期间死占并发名额。
 */
export function createImMediaScheduler(concurrency = 4): ImMediaScheduler {
  const cap = Math.max(1, Math.floor(concurrency));
  let running = 0;
  let seqGen = 0;
  interface Waiter {
    key: string;
    chatId: string;
    scope: string;
    priority: ImMediaPriority;
    pinned: boolean;
    seq: number;
    resolve: (lease: ImMediaSlotLease) => void;
  }
  const waiting: Waiter[] = [];

  const makeRelease = (): (() => void) => {
    let done = false;
    return () => {
      if (done) return;
      done = true;
      running = Math.max(0, running - 1);
      pump();
    };
  };

  const pump = (): void => {
    while (running < cap && waiting.length > 0) {
      let bestIdx = 0;
      for (let i = 1; i < waiting.length; i += 1) {
        const a = waiting[i];
        const b = waiting[bestIdx];
        if (a.priority > b.priority || (a.priority === b.priority && a.seq < b.seq)) {
          bestIdx = i;
        }
      }
      const next = waiting.splice(bestIdx, 1)[0];
      running += 1;
      next.resolve({ acquired: true, release: makeRelease() });
    }
  };

  return {
    acquire(req) {
      if (running < cap) {
        running += 1;
        return Promise.resolve({ acquired: true, release: makeRelease() });
      }
      return new Promise<ImMediaSlotLease>((resolve) => {
        seqGen += 1;
        waiting.push({
          key: req.key,
          chatId: req.chatId,
          scope: req.scope,
          priority: req.priority,
          pinned: Boolean(req.pinned),
          seq: seqGen,
          resolve,
        });
      });
    },
    bumpPriority(key, priority) {
      let bumped = false;
      for (const w of waiting) {
        if (w.key === key && priority > w.priority) {
          w.priority = priority;
          bumped = true;
        }
      }
      return bumped;
    },
    cancelOtherChats(keepChatId, scope) {
      let removed = 0;
      for (let i = waiting.length - 1; i >= 0; i -= 1) {
        const w = waiting[i];
        if (w.pinned && w.scope === scope) continue;
        if (w.scope !== scope || w.chatId !== keepChatId) {
          waiting.splice(i, 1);
          removed += 1;
          w.resolve({ acquired: false, release: () => undefined });
        }
      }
      return removed;
    },
    cancelAll() {
      const removed = waiting.length;
      while (waiting.length > 0) {
        const w = waiting.pop();
        w?.resolve({ acquired: false, release: () => undefined });
      }
      return removed;
    },
    stats() {
      return { running, waiting: waiting.length };
    },
  };
}

/** 挑出空闲预取的前 8–12 个置顶或活跃会话（排除当前会话与已有缓存会话，未读/@我与置顶优先） */
export function pickImPrefetchCandidates(
  pinned: readonly ImChatSummary[],
  chats: readonly ImChatSummary[],
  opts: {
    selectedChatId?: string;
    hasCached?: (chatId: string, chatType: ImChatSummary['chatType']) => boolean;
    limit?: number;
  } = {},
): Array<Pick<ImChatSummary, 'chatId' | 'chatType'>> {
  const limit = Math.max(1, Math.min(12, Math.floor(opts.limit ?? IM_IDLE_PREFETCH_LIMIT)));
  const pinnedSet = new Set<string>(pinned.map((c) => c.chatId));
  const seen = new Set<string>();
  const scored: Array<{ chat: ImChatSummary; score: number; idx: number }> = [];
  const combined: ImChatSummary[] = [...pinned, ...chats];
  for (let i = 0; i < combined.length; i += 1) {
    const c = combined[i];
    if (!c.chatId || seen.has(c.chatId)) continue;
    seen.add(c.chatId);
    if (opts.selectedChatId && c.chatId === opts.selectedChatId) continue;
    if (opts.hasCached?.(c.chatId, c.chatType)) continue;
    const isUnread = c.unreadCount > 0 || c.unreadHint !== 'none' || c.dirty;
    let score = 0;
    if (!c.muted && c.mention !== 'none') score += 400;
    if (!c.muted && isUnread) score += 200;
    if (pinnedSet.has(c.chatId)) score += 100;
    if (c.muted && isUnread) score += 30;
    scored.push({ chat: c, score, idx: i });
  }
  scored.sort((a, b) => b.score - a.score || a.idx - b.idx);
  return scored.slice(0, limit).map((s) => ({ chatId: s.chat.chatId, chatType: s.chat.chatType }));
}

export interface ImPrefetchBudget {
  canRun: (chatId: string, nowMs?: number) => boolean;
  record: (chatId: string, nowMs?: number) => void;
  usedInWindow: (nowMs?: number) => number;
  reset: () => void;
}

/** 预取滑动预算：10 分钟内最多预取 20 个会话，单会话冷却期内不重复预取 */
export function createImPrefetchBudget(opts: {
  windowMs?: number;
  cap?: number;
  cooldownMs?: number;
} = {}): ImPrefetchBudget {
  const windowMs = Math.max(10_000, opts.windowMs ?? IM_PREFETCH_WINDOW_MS);
  const cap = Math.max(1, opts.cap ?? IM_PREFETCH_WINDOW_CAP);
  const cooldownMs = Math.max(5_000, opts.cooldownMs ?? IM_PREFETCH_CHAT_COOLDOWN_MS);
  const timestamps: number[] = [];
  const lastByChat = new Map<string, number>();

  const prune = (nowMs: number): void => {
    while (timestamps.length > 0 && nowMs - timestamps[0] >= windowMs) {
      timestamps.shift();
    }
    for (const [k, ts] of Array.from(lastByChat.entries())) {
      if (nowMs - ts >= cooldownMs) lastByChat.delete(k);
    }
  };

  return {
    canRun(chatId, nowMs = Date.now()) {
      if (!chatId) return false;
      prune(nowMs);
      if (timestamps.length >= cap) return false;
      const last = lastByChat.get(chatId);
      if (last !== undefined && nowMs - last < cooldownMs) return false;
      return true;
    },
    record(chatId, nowMs = Date.now()) {
      if (!chatId) return;
      prune(nowMs);
      timestamps.push(nowMs);
      lastByChat.set(chatId, nowMs);
    },
    usedInWindow(nowMs = Date.now()) {
      prune(nowMs);
      return timestamps.length;
    },
    reset() {
      timestamps.length = 0;
      lastByChat.clear();
    },
  };
}

export const IM_LAST_CHAT_STORAGE_PREFIX = 'covey.im.lastChat.v1:';

function lastChatStorageKey(scope: string): string {
  return `${IM_LAST_CHAT_STORAGE_PREFIX}${scope.replace(/\n/gu, ':')}`;
}

/** 读取上次打开的会话 ID（刷新后静默恢复内容，绝不自动消红点） */
export function loadImLastChatId(scope: string): string {
  if (!scope || typeof localStorage === 'undefined') return '';
  try {
    return (localStorage.getItem(lastChatStorageKey(scope)) ?? '').trim();
  } catch {
    return '';
  }
}

/** 持久化上次打开的会话 ID（传入空串表示清空，如手机退回列表） */
export function saveImLastChatId(scope: string, chatId: string): boolean {
  if (!scope || typeof localStorage === 'undefined') return false;
  try {
    const clean = chatId.trim();
    if (!clean) {
      localStorage.removeItem(lastChatStorageKey(scope));
    } else {
      localStorage.setItem(lastChatStorageKey(scope), clean);
    }
    return true;
  } catch {
    return false;
  }
}

export type ImSendKeyMode = 'enter' | 'mod_enter';
export const IM_SEND_KEY_STORAGE_KEY = 'covey.im.sendKey.v1';

/** 读取聊天输入框发送快捷键偏好：默认按 Enter 发送，可切换为 ⌘/Ctrl + Enter 发送 */
export function loadImSendKeyMode(): ImSendKeyMode {
  if (typeof localStorage === 'undefined') return 'enter';
  try {
    return localStorage.getItem(IM_SEND_KEY_STORAGE_KEY) === 'mod_enter' ? 'mod_enter' : 'enter';
  } catch {
    return 'enter';
  }
}

/** 持久化聊天输入框发送快捷键偏好 */
export function saveImSendKeyMode(mode: ImSendKeyMode): boolean {
  if (typeof localStorage === 'undefined') return false;
  try {
    localStorage.setItem(IM_SEND_KEY_STORAGE_KEY, mode);
    return true;
  } catch {
    return false;
  }
}

/** 按当前发送快捷键偏好判断是否应提交消息（输入法组字期间永不提交） */
export function shouldImComposerSend(
  e: { key: string; shiftKey?: boolean; metaKey?: boolean; ctrlKey?: boolean; altKey?: boolean; isComposing?: boolean; keyCode?: number },
  mode: ImSendKeyMode,
): boolean {
  if (e.isComposing || e.keyCode === 229) return false;
  if (e.key !== 'Enter') return false;
  if (mode === 'mod_enter') {
    return Boolean((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey);
  }
  return !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey;
}

/** 打包多选的 1–50 条消息为结构化草稿（转给管家 / 进专项 / 开新话题，仅预填草稿不自动发，超长显式标注省略条数） */
export function formatImBatchDraft(opts: {
  appTitle: string;
  chatTitle: string;
  messages: readonly ImMessage[];
  openUrl?: string | null;
  maxChars?: number;
  prompt?: string;
}): string {
  const ordered = orderMessages(opts.messages.slice(0, IM_FORWARD_MSGS_MAX));
  if (!ordered.length) return '';
  if (ordered.length === 1) {
    const one = ordered[0];
    const body = one.text.trim()
      || one.summaryCard?.title
      || one.card?.header?.title
      || one.attachments[0]?.summary
      || '（附件消息）';
    return formatImMessageDraft({
      appTitle: opts.appTitle,
      chatTitle: opts.chatTitle,
      senderName: one.sender.name || '成员',
      text: body,
      openUrl: one.openUrl || opts.openUrl,
    });
  }
  const maxChars = Math.max(600, Math.floor(opts.maxChars ?? 6000));
  const head = `【${opts.appTitle} · ${opts.chatTitle}】摘录 ${ordered.length} 条聊天记录：`;
  const link = safeHttpsUrl(opts.openUrl);
  const footerLines: string[] = [];
  if (link) footerLines.push(`原会话：${link}`);
  footerLines.push('', opts.prompt || '请结合以上记录帮我处理：');
  const footer = footerLines.join('\n');
  const budget = Math.max(300, maxChars - head.length - footer.length - 48);

  const bodyLines: string[] = [];
  let used = 0;
  let omitted = 0;
  for (let i = 0; i < ordered.length; i += 1) {
    const m = ordered[i];
    const when = shortWhen(tsSeconds(m.createdAt)) || '';
    const rawBody = (
      m.text.trim()
      || m.summaryCard?.title
      || m.card?.header?.title
      || m.attachments.map((a) => a.summary || a.name).filter(Boolean).join(' ')
      || '（附件消息）'
    ).replace(/\s+/gu, ' ');
    const clippedBody = rawBody.length > 260 ? `${rawBody.slice(0, 259)}…` : rawBody;
    const line = `${when ? `[${when}] ` : ''}${m.sender.name || '成员'}：${clippedBody}`;
    if (bodyLines.length > 0 && used + line.length + 1 > budget) {
      omitted = ordered.length - i;
      break;
    }
    bodyLines.push(line);
    used += line.length + 1;
  }
  if (omitted > 0) {
    bodyLines.push(`…（其余 ${omitted} 条已省略）`);
  }
  return [head, ...bodyLines, footer].join('\n');
}

function isChatUnreadForJump(c: ImChatSummary): boolean {
  return c.unreadCount > 0 || c.unreadHint !== 'none' || c.dirty;
}

/** 环形查找下一条未读会话（优先非免打扰未读，次选免打扰未读），供 Alt+U 快捷键跳转 */
export function findNextUnreadChat(
  orderedChats: readonly ImChatSummary[],
  currentChatId: string,
): ImChatSummary | null {
  if (!orderedChats.length) return null;
  const deduped: ImChatSummary[] = [];
  const seen = new Set<string>();
  for (const c of orderedChats) {
    if (!c.chatId || seen.has(c.chatId)) continue;
    seen.add(c.chatId);
    deduped.push(c);
  }
  if (!deduped.length) return null;
  const curIdx = currentChatId ? deduped.findIndex((c) => c.chatId === currentChatId) : -1;
  const pick = (pred: (c: ImChatSummary) => boolean): ImChatSummary | null => {
    for (let step = 1; step <= deduped.length; step += 1) {
      const idx = (curIdx + step) % deduped.length;
      const cand = deduped[idx];
      if (pred(cand)) return cand;
    }
    return null;
  };
  return (
    pick((c) => !c.muted && isChatUnreadForJump(c) && c.chatId !== currentChatId)
    ?? pick((c) => isChatUnreadForJump(c) && c.chatId !== currentChatId)
    ?? pick((c) => !c.muted && isChatUnreadForJump(c))
    ?? pick((c) => isChatUnreadForJump(c))
  );
}

/** 在当前会话列表中按方向切相邻会话（delta = -1 上一个 / +1 下一个），供 Alt+↑/↓ 使用 */
export function findAdjacentChat(
  orderedChats: readonly ImChatSummary[],
  currentChatId: string,
  delta: -1 | 1,
): ImChatSummary | null {
  const deduped: ImChatSummary[] = [];
  const seen = new Set<string>();
  for (const c of orderedChats) {
    if (!c.chatId || seen.has(c.chatId)) continue;
    seen.add(c.chatId);
    deduped.push(c);
  }
  if (!deduped.length) return null;
  const curIdx = currentChatId ? deduped.findIndex((c) => c.chatId === currentChatId) : -1;
  if (curIdx < 0) return delta > 0 ? deduped[0] : deduped[deduped.length - 1];
  const nextIdx = (curIdx + delta + deduped.length) % deduped.length;
  return deduped[nextIdx] ?? null;
}

/* ============================================================================
 * 卡片版式计算、第二批能力纯逻辑（未读分割与上跳、链接预览、官方表情目录与常用、
 * 音视频内联播放、群公告/资料卡、会话置顶/免打扰与只读 AI 摘要/拟回复）
 * ============================================================================ */

/** 按分栏列宽契约（auto / 像素 / weight）生成 CSS Grid 轨道模板字符串 */
export function buildCardColumnsTemplate(columns: readonly ImCardColumn[]): string {
  if (!columns.length) return 'minmax(0, 1fr)';
  return columns
    .map((col: ImCardColumn) => {
      if (col.width === 'auto') return 'minmax(0, max-content)';
      if (typeof col.width === 'number' && Number.isFinite(col.width) && col.width >= 8 && col.width <= 600) {
        return `minmax(0, ${Math.round(col.width)}px)`;
      }
      const w = Math.max(1, Math.min(12, col.weight ?? 1));
      return `minmax(0, ${w}fr)`;
    })
    .join(' ');
}

function hasCardSourceOnlyInteraction(blocks: readonly ImCardBlock[]): boolean {
  for (const b of blocks) {
    if (b.type === 'actions') {
      if (b.items.some((act: ImCardAction) => !act.url && act.disabled !== true)) return true;
    } else if (b.type === 'unsupported') {
      return true;
    } else if (b.type === 'columns') {
      for (const col of b.columns) {
        if (hasCardSourceOnlyInteraction(col.blocks)) return true;
      }
    } else if (b.type === 'panel' || b.type === 'container') {
      if (hasCardSourceOnlyInteraction(b.blocks)) return true;
    }
  }
  return false;
}

/** 只有卡片明确标记 needsSourceApp 且包含真实未禁用回调按钮或未支持交互块时才展示「部分交互仅在原应用可用」 */
export function shouldShowCardSourceAppNote(card: ImCard): boolean {
  if (!card.needsSourceApp) return false;
  return hasCardSourceOnlyInteraction(card.blocks);
}

export interface ImUnreadMarkerState {
  firstUnreadMsgId: string;
  firstUnreadPos: number;
  unreadCount: number;
  firstUnreadAboveLoaded: boolean;
  atMePos: number;
  atMeMsgId: string;
  atMeSenderName: string;
  atMeAboveLoaded: boolean;
}

/** 计算当前进入会话后的新消息分割线位置与顶部未读/@我跳跃目标（只用本地进入水位，绝不改远端已读） */
export function computeUnreadMarkers(
  messages: readonly ImMessage[],
  entry: { entryReadPos?: number; entryAtMePos?: number; entryUnreadCount?: number },
): ImUnreadMarkerState {
  const readPos: number =
    typeof entry.entryReadPos === 'number' && Number.isFinite(entry.entryReadPos) && entry.entryReadPos > 0
      ? Math.floor(entry.entryReadPos)
      : 0;
  const atMePos: number =
    typeof entry.entryAtMePos === 'number' && Number.isFinite(entry.entryAtMePos) && entry.entryAtMePos > 0
      ? Math.floor(entry.entryAtMePos)
      : 0;
  const entryUnread: number =
    typeof entry.entryUnreadCount === 'number' && Number.isFinite(entry.entryUnreadCount) && entry.entryUnreadCount > 0
      ? Math.floor(entry.entryUnreadCount)
      : 0;

  let firstUnreadMsgId = '';
  let firstUnreadPos = 0;
  let loadedUnreadCount = 0;
  let minLoadedPos = Number.POSITIVE_INFINITY;
  let atMeMsgId = '';
  let atMeSenderName = '';

  for (const m of messages) {
    if (m.pos && m.pos > 0 && m.pos < minLoadedPos) minLoadedPos = m.pos;
    if (atMePos > 0 && m.pos === atMePos && !m.deleted) {
      atMeMsgId = m.msgId;
      atMeSenderName = m.sender.name;
    }
    if (readPos > 0 && !m.deleted && !m.sender.isSelf && m.pos && m.pos > readPos) {
      loadedUnreadCount += 1;
      if (!firstUnreadMsgId) {
        firstUnreadMsgId = m.msgId;
        firstUnreadPos = m.pos;
      }
    }
  }

  const hasLoadedPos = Number.isFinite(minLoadedPos);
  const firstUnreadAboveLoaded = Boolean(
    readPos > 0 && hasLoadedPos && minLoadedPos > readPos + 1 && (entryUnread > 0 || loadedUnreadCount > 0),
  );
  const atMeAboveLoaded = Boolean(atMePos > 0 && !atMeMsgId && (!hasLoadedPos || atMePos < minLoadedPos));
  const unreadCount = Math.max(loadedUnreadCount, firstUnreadAboveLoaded ? entryUnread : 0);

  return {
    firstUnreadMsgId: firstUnreadAboveLoaded ? '' : firstUnreadMsgId,
    firstUnreadPos: firstUnreadAboveLoaded ? readPos + 1 : firstUnreadPos,
    unreadCount,
    firstUnreadAboveLoaded,
    atMePos,
    atMeMsgId,
    atMeSenderName,
    atMeAboveLoaded,
  };
}

export interface ImLinkPreviewEntry {
  url: string;
  msgId?: string;
  card: ImSummaryCard;
}

export const IM_LINK_PREVIEW_MAX_ITEMS = 50;
const BARE_URL_RE = /https?:\/\/[^\s<>"'()[\]{}\u3000-\u303f\uff00-\uffef]+/gu;

function trimTrailingUrlPunct(raw: string): string {
  return raw.replace(/[.,;:!?。，；：！？、]+$/u, '');
}

/** 提取当前可见消息里的裸链接（不扫描后台预取会话），按 (url, msgId) 去重保序，最多 50 条 */
export function extractBareUrlsFromMessages(
  messages: readonly ImMessage[],
  alreadyResolved: ReadonlySet<string>,
  limit: number = IM_LINK_PREVIEW_MAX_ITEMS,
): Array<{ url: string; msg_id?: string }> {
  const out: Array<{ url: string; msg_id?: string }> = [];
  const seen = new Set<string>();
  const addUrl = (rawUrl: string, msgId: string): void => {
    if (out.length >= limit) return;
    const clean = safeHttpsUrl(trimTrailingUrlPunct(rawUrl)) ?? safeCardUrl(trimTrailingUrlPunct(rawUrl));
    if (!clean || (!clean.startsWith('http://') && !clean.startsWith('https://'))) return;
    if (clean.length > 2048 || alreadyResolved.has(clean)) return;
    const dedupeKey = `${clean}\n${msgId}`;
    if (seen.has(dedupeKey)) return;
    seen.add(dedupeKey);
    out.push({ url: clean, ...(msgId ? { msg_id: msgId } : {}) });
  };

  for (const m of messages) {
    if (out.length >= limit) break;
    if (m.deleted || m.card) continue;
    const existingUrls = new Set<string>();
    if (m.summaryCard?.url) existingUrls.add(m.summaryCard.url);
    for (const lc of m.linkCards ?? []) {
      if (lc.url) existingUrls.add(lc.url);
    }
    if (m.richBlocks?.length) {
      for (const blk of m.richBlocks) {
        if (!('spans' in blk) || !Array.isArray(blk.spans)) continue;
        for (const sp of blk.spans) {
          if (sp.type === 'link' && sp.href && !sp.docTitle && !existingUrls.has(sp.href)) {
            if (!sp.text || sp.text.trim() === sp.href.trim()) {
              addUrl(sp.href, m.msgId);
            }
          }
        }
      }
    } else if (m.text && m.text.includes('http')) {
      for (const match of m.text.matchAll(BARE_URL_RE)) {
        const u = trimTrailingUrlPunct(match[0]);
        if (u && !existingUrls.has(u)) addUrl(u, m.msgId);
      }
    }
  }
  return out;
}

export function parseImLinkPreviewResult(raw: PluginWorkbenchRpcResult | undefined): {
  previews: ImLinkPreviewEntry[];
  missing: string[];
  truncated: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { previews: [], missing: [], truncated: false, error };
  const o = asObj(raw);
  const previews: ImLinkPreviewEntry[] = [];
  for (const item of Array.isArray(o.previews) ? o.previews : []) {
    const row = asObj(item);
    const url = safeCardUrl(asStr(row.url));
    const card = normalizeSummaryCard(row.card);
    if (!url || !card || (card.variant !== 'link' && card.variant !== 'doc')) continue;
    const msgId = asStr(row.msg_id);
    previews.push({ url, ...(msgId ? { msgId } : {}), card });
  }
  const missing: string[] = (Array.isArray(o.missing) ? o.missing : [])
    .filter((u: unknown): u is string => typeof u === 'string' && u.trim().length > 0)
    .map((u: string) => u.trim());
  return { previews, missing, truncated: o.truncated === true, error: null };
}

export interface ImEmojiCatalogItem {
  key: string;
  label: string;
}

export interface ImEmojiCatalogGroup {
  id: string;
  title: string;
  emojis: ImEmojiCatalogItem[];
}

export const IM_EMOJI_MRU_MAX = 18;
const EMOJI_MRU_STORAGE_PREFIX = 'covey:im:emoji-mru:';

export function parseImEmojiCatalogResult(raw: PluginWorkbenchRpcResult | undefined): {
  groups: ImEmojiCatalogGroup[];
  truncated: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { groups: [], truncated: false, error };
  const o = asObj(raw);
  const groups: ImEmojiCatalogGroup[] = [];
  for (const g of Array.isArray(o.groups) ? o.groups.slice(0, 32) : []) {
    const go = asObj(g);
    const id = asStr(go.id) || `group-${groups.length}`;
    const title = asStr(go.title) || '默认表情';
    const emojis: ImEmojiCatalogItem[] = [];
    const seen = new Set<string>();
    for (const e of Array.isArray(go.emojis) ? go.emojis : []) {
      const eo = asObj(e);
      const key = asStr(eo.key);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      emojis.push({ key, label: asStr(eo.label) || key });
    }
    if (emojis.length) groups.push({ id, title, emojis });
  }
  return { groups, truncated: o.truncated === true, error: null };
}

export function loadImEmojiMru(scope: string): string[] {
  if (!scope || typeof window === 'undefined' || !window.localStorage) return [];
  try {
    const raw = window.localStorage.getItem(`${EMOJI_MRU_STORAGE_PREFIX}${scope}`);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((k: unknown): k is string => typeof k === 'string' && k.trim().length > 0)
      .map((k: string) => k.trim())
      .slice(0, IM_EMOJI_MRU_MAX);
  } catch {
    return [];
  }
}

export function recordImEmojiMru(scope: string, key: string, prev: readonly string[]): string[] {
  const clean = key.trim();
  if (!clean) return [...prev];
  const next = [clean, ...prev.filter((k) => k !== clean)].slice(0, IM_EMOJI_MRU_MAX);
  if (scope && typeof window !== 'undefined' && window.localStorage) {
    try {
      window.localStorage.setItem(`${EMOJI_MRU_STORAGE_PREFIX}${scope}`, JSON.stringify(next));
    } catch {
      // 忽略存储配额限制
    }
  }
  return next;
}

/** 构造输入框原生小表情插入文本（与插件和平台原生解析格式对齐） */
export function formatNativeEmojiToken(item: { key: string; label?: string }): string {
  const label = (item.label ?? '').trim();
  if (label) {
    if (label.startsWith('[') && label.endsWith(']') && label.length >= 3) return label;
    return `[${label}]`;
  }
  return `[${item.key.trim()}]`;
}

export const IM_INLINE_MEDIA_MAX_BYTES = INLINE_MEDIA_MAX_BYTES;

/** 构造支持 HTTP 206 Range 的行内播放地址 */
export function buildInlineMediaUrl(fileId: string): string {
  return `/api/uploads/${encodeURIComponent(fileId)}/download?inline=1`;
}

/** 判断音视频文件是否满足 ≤ 20 MiB 且服务端标记可安全行内播放 */
export function canPlayMediaInline(sizeBytes?: number, playable?: boolean): boolean {
  if (playable === false) return false;
  if (typeof sizeBytes === 'number' && Number.isFinite(sizeBytes) && sizeBytes > IM_INLINE_MEDIA_MAX_BYTES) {
    return false;
  }
  return true;
}

/** 将秒数格式化为紧凑音频/视频时长（音频 12″ / 1′05″；视频 0:12 / 1:05） */
export function formatMediaDuration(sec: number | undefined, style: 'audio' | 'video' = 'audio'): string {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec <= 0) return '';
  const total = Math.max(1, Math.round(sec));
  const mins = Math.floor(total / 60);
  const rem = total % 60;
  if (style === 'video') {
    return `${mins}:${String(rem).padStart(2, '0')}`;
  }
  if (mins <= 0) return `${rem}″`;
  return `${mins}′${String(rem).padStart(2, '0')}″`;
}

/** 计算视频封面安全展示盒尺寸（不超 360×240，缺尺寸给 280×168） */
export function fitVideoCoverBox(w?: number, h?: number): { width: number; height: number } {
  if (!w || !h || w <= 0 || h <= 0) return { width: 280, height: 168 };
  const maxW = 360;
  const maxH = 240;
  const scale = Math.min(1, maxW / w, maxH / h);
  return {
    width: Math.max(160, Math.round(w * scale)),
    height: Math.max(108, Math.round(h * scale)),
  };
}

export interface ImChatAnnouncement {
  text?: string;
  url?: string | null;
  updatedAt?: number | string;
  updaterName?: string;
}

export interface ImChatInfo {
  chatId: string;
  name?: string;
  description?: string;
  avatarKey?: string;
  memberCount?: number;
  ownerId?: string;
  ownerName?: string;
  announcement?: ImChatAnnouncement;
}

export function parseImChatInfoResult(raw: PluginWorkbenchRpcResult | undefined): {
  info: ImChatInfo | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { info: null, error };
  const o = asObj(raw);
  const c = asObj(o.chat);
  const chatId = asStr(c.chat_id);
  if (!chatId) return { info: null, error: null };
  const annObj = asObj(c.announcement);
  const annText = typeof annObj.text === 'string' ? annObj.text.trim() : '';
  const annUrl = safeHttpsUrl(asStr(annObj.url)) ?? safeCardUrl(asStr(annObj.url));
  const annUpdatedAt = asTs(annObj.updated_at);
  const annUpdater = asStr(annObj.updater_name);
  const announcement: ImChatAnnouncement | undefined =
    annText || annUrl
      ? {
          ...(annText ? { text: annText } : {}),
          ...(annUrl ? { url: annUrl } : {}),
          ...(annUpdatedAt ? { updatedAt: annUpdatedAt } : {}),
          ...(annUpdater ? { updaterName: annUpdater } : {}),
        }
      : undefined;
  const memberCount = asNum(c.member_count);
  return {
    info: {
      chatId,
      ...(asStr(c.name) ? { name: asStr(c.name) } : {}),
      ...(asStr(c.description) ? { description: asStr(c.description) } : {}),
      ...(asStr(c.avatar_key) ? { avatarKey: asStr(c.avatar_key) } : {}),
      ...(memberCount !== undefined && memberCount >= 0 ? { memberCount: Math.floor(memberCount) } : {}),
      ...(asStr(c.owner_id) ? { ownerId: asStr(c.owner_id) } : {}),
      ...(asStr(c.owner_name) ? { ownerName: asStr(c.owner_name) } : {}),
      ...(announcement ? { announcement } : {}),
    },
    error: null,
  };
}

export interface ImUserProfile {
  userId: string;
  name: string;
  enName?: string;
  alias?: string;
  avatarKey?: string;
  department?: string;
  jobTitle?: string;
  signature?: string;
  statusText?: string;
  isBot?: boolean;
  canDm?: boolean;
}

export function parseImUserProfileResult(raw: PluginWorkbenchRpcResult | undefined): {
  profile: ImUserProfile | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { profile: null, error };
  const o = asObj(raw);
  const p = asObj(o.profile);
  const userId = asStr(p.user_id);
  const name = asStr(p.name);
  if (!userId || !name) return { profile: null, error: null };
  return {
    profile: {
      userId,
      name,
      ...(asStr(p.en_name) ? { enName: asStr(p.en_name) } : {}),
      ...(asStr(p.alias) ? { alias: asStr(p.alias) } : {}),
      ...(asStr(p.avatar_key) ? { avatarKey: asStr(p.avatar_key) } : {}),
      ...(asStr(p.department) ? { department: asStr(p.department) } : {}),
      ...(asStr(p.job_title) ? { jobTitle: asStr(p.job_title) } : {}),
      ...(asStr(p.signature) ? { signature: asStr(p.signature) } : {}),
      ...(asStr(p.status_text) ? { statusText: asStr(p.status_text) } : {}),
      ...(p.is_bot === true ? { isBot: true } : {}),
      ...(typeof p.can_dm === 'boolean' ? { canDm: p.can_dm } : {}),
    },
    error: null,
  };
}

/** 解析会话置顶/免打扰写操作回执（严守不自动重试，超时/缺布尔 ok 判为 uncertain） */
export function parseImChatStateResult(
  raw: unknown,
  phase: 'done' | 'failed' | 'unsent' | 'timeout',
  fallbackMessage = '',
): {
  ok: boolean;
  uncertain: boolean;
  pinned?: boolean;
  muted?: boolean;
  error: ImRpcErrorInfo | null;
} {
  if (phase === 'unsent') {
    return {
      ok: false,
      uncertain: false,
      error: {
        errorCode: 'network_unsent',
        errorText: fallbackMessage || '请求没发出去，请检查网络后再试',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const o = asObj(raw);
  if (phase === 'timeout' || !Object.keys(o).length || typeof o.ok !== 'boolean') {
    return {
      ok: false,
      uncertain: true,
      error: {
        errorCode: 'uncertain',
        errorText: asStr(o.error_text) || fallbackMessage || '操作结果不确定，请去原应用核对后再操作',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const err = extractRpcError(o as PluginWorkbenchRpcResult);
  if (o.ok === true && !err) {
    return {
      ok: true,
      uncertain: false,
      ...(typeof o.pinned === 'boolean' ? { pinned: o.pinned } : {}),
      ...(typeof o.muted === 'boolean' ? { muted: o.muted } : {}),
      error: null,
    };
  }
  const code = err?.errorCode || asStr(o.error_code) || 'rpc_error';
  return {
    ok: false,
    uncertain: code === 'uncertain',
    error: err ?? {
      errorCode: code,
      errorText: asStr(o.error_text) || fallbackMessage || '会话设置更新没成功',
      missingScopes: [],
      reauthHint: '',
      isPermissionOrAuth: false,
    },
  };
}

/** 构造只读 AI 摘要/拟回复的精简消息列表（严格控制在 60 KiB 以内，绝不带入已撤回消息）。
 *  同一 msg_id 只留最后一条；targetId 是拟回复点名要回的那条：先给它留位置，再从最新往前补满条数和字节，
 *  这样它再早也不会被裁掉。它已撤回或没有文字时列表里就没有它，服务端会直说找不到，不会改回另一条 */
export function buildImAssistMessages(
  messages: readonly ImMessage[],
  maxCount = 60,
  targetId = '',
): ImAssistMessage[] {
  const candidates: ImAssistMessage[] = [];
  for (const m of messages) {
    if (m.deleted || m.sender.kind === 'system') continue;
    const parts: string[] = [];
    if (m.card?.header?.title) parts.push(`[卡片] ${m.card.header.title}`);
    if (m.text.trim()) parts.push(m.text.trim());
    else if (m.summaryCard?.title) parts.push(`[${m.summaryCard.variant === 'forward' ? '聊天记录' : '链接'}] ${m.summaryCard.title}`);
    else if (m.attachments.length) {
      const attTexts = m.attachments.map((a) => (a.transcript ? `[语音转写] ${a.transcript}` : a.summary || a.name));
      parts.push(attTexts.join(' '));
    }
    const body = parts.join('\n').trim();
    if (!body) continue;
    const sender = (m.sender.name || (m.sender.isSelf ? '我' : '成员')).slice(0, 80);
    const text = body.length > 1800 ? `${body.slice(0, 1799)}…` : body;
    let at: number | undefined;
    if (typeof m.createdAt === 'number' && Number.isFinite(m.createdAt) && m.createdAt > 0) {
      at = m.createdAt > 1e11 ? Math.floor(m.createdAt / 1000) : Math.floor(m.createdAt);
    } else if (typeof m.createdAt === 'string' && m.createdAt.trim()) {
      const parsed = Date.parse(m.createdAt);
      if (Number.isFinite(parsed) && parsed > 0) at = Math.floor(parsed / 1000);
    }
    candidates.push({
      sender,
      text,
      ...(at !== undefined && at >= 0 && at < 1e11 ? { at } : {}),
      ...(m.msgId && m.msgId.length <= 128 ? { msg_id: m.msgId } : {}),
      ...(m.sender.isSelf ? { is_self: true } : {}),
    });
  }
  const lastAt = new Map<string, number>();
  candidates.forEach((c, i) => {
    if (c.msg_id) lastAt.set(c.msg_id, i);
  });
  const unique = candidates.filter((c, i) => !c.msg_id || lastAt.get(c.msg_id) === i);
  const limit = Math.max(1, Math.min(200, maxCount));
  const sizeOf = (item: ImAssistMessage): number => utf8ByteLength(JSON.stringify(item)) + 2;
  // 留出 4 KiB 头部余量，从最新的消息往前取，整包 UTF-8 <= 60 KiB；点名的那条先占位
  const keep = new Set<number>();
  let bytes = 0;
  const target = targetId ? unique.findIndex((c) => c.msg_id === targetId) : -1;
  if (target >= 0) {
    keep.add(target);
    bytes += sizeOf(unique[target]);
  }
  for (let i = unique.length - 1; i >= 0 && keep.size < limit; i -= 1) {
    if (keep.has(i)) continue;
    const itemBytes = sizeOf(unique[i]);
    if (bytes + itemBytes > 58_000 && keep.size > 0) break;
    bytes += itemBytes;
    keep.add(i);
  }
  return unique.filter((_, i) => keep.has(i));
}

/** 构造 im_assist 严格契约载荷（summary 绝不携带 reply_to_msg_id / intent） */
export function buildImAssistPayload(opts: {
  mode: 'summary' | 'draft';
  messages: readonly ImMessage[];
  chatTitle?: string;
  chatKind?: 'dm' | 'group' | 'topic';
  replyToMsgId?: string;
  intent?: string;
}): ImAssistPayload | null {
  const rid = opts.mode === 'draft' ? (opts.replyToMsgId ?? '').trim().slice(0, 128) : '';
  const msgs = buildImAssistMessages(opts.messages, 60, rid);
  if (!msgs.length) return null;
  const title = (opts.chatTitle ?? '').trim().slice(0, 120);
  const base: ImAssistPayload = {
    mode: opts.mode,
    messages: msgs,
    ...(title ? { chat_title: title } : {}),
    ...(opts.chatKind ? { chat_kind: opts.chatKind } : {}),
  };
  if (opts.mode === 'draft') {
    const intent = (opts.intent ?? '').trim().slice(0, 200);
    return {
      ...base,
      ...(rid ? { reply_to_msg_id: rid } : {}),
      ...(intent ? { intent } : {}),
    };
  }
  return base;
}

export interface ImAssistParsed {
  ok: boolean;
  mode: 'summary' | 'draft';
  text: string;
  ms?: number;
  truncated: boolean;
  used?: number;
  errorCode?: 'off' | 'failed';
  errorText: string;
}

export function parseImAssistResult(raw: unknown, fallbackMode: 'summary' | 'draft'): ImAssistParsed {
  const o = asObj(raw) as Partial<ImAssistResult>;
  const mode: 'summary' | 'draft' = o.mode === 'draft' || o.mode === 'summary' ? o.mode : fallbackMode;
  const ok = o.ok === true && typeof o.text === 'string' && o.text.trim().length > 0;
  const errorCode: 'off' | 'failed' | undefined =
    o.error_code === 'off' ? 'off' : o.error_code === 'failed' ? 'failed' : ok ? undefined : 'failed';
  return {
    ok,
    mode,
    text: typeof o.text === 'string' ? o.text.trim() : '',
    ...(typeof o.ms === 'number' && Number.isFinite(o.ms) ? { ms: Math.round(o.ms) } : {}),
    truncated: o.truncated === true,
    ...(typeof o.used === 'number' && Number.isFinite(o.used) ? { used: Math.floor(o.used) } : {}),
    ...(errorCode ? { errorCode } : {}),
    errorText:
      typeof o.error_text === 'string' && o.error_text.trim()
        ? o.error_text.trim()
        : errorCode === 'off'
          ? '当前未开启辅助模型，可在设置「模型」页开启'
          : '生成没成功，请稍后再试',
  };
}

/** 按能力位与 Aa 开关决定是否附带 format='markdown'（默认纯文本时不传 format 键以兼容旧插件） */
export function resolveImSendFormat(
  canSendMarkdown: boolean,
  markdownEnabled: boolean,
): PluginImSendFormat | undefined {
  return canSendMarkdown && markdownEnabled ? 'markdown' : undefined;
}

/** 为当前会话构造用于匹配代发草稿与代答联系人的标识集合（单聊额外纳入对端开放编号） */
function chatMatchIds(chat: Pick<ImChatSummary, 'chatId' | 'chatType' | 'openChatId' | 'peerId' | 'peerOpenId'>): {
  chatIds: Set<string>;
  peerIds: Set<string>;
} {
  const chatIds = new Set<string>();
  if (chat.openChatId?.trim()) chatIds.add(chat.openChatId.trim());
  if (chat.chatId?.trim()) chatIds.add(chat.chatId.trim());
  const peerIds = new Set<string>();
  if (chat.chatType === 'dm') {
    if (chat.peerOpenId?.trim()) peerIds.add(chat.peerOpenId.trim());
    if (chat.peerId?.trim()) peerIds.add(chat.peerId.trim());
  }
  return { chatIds, peerIds };
}

/** 在当前会话就地匹配待确认的代发草稿（按 target_chat_id / target_open_id 精确对应，绝不跨群误挂） */
export function matchChatOwnerSendDrafts(
  chat: Pick<ImChatSummary, 'chatId' | 'chatType' | 'openChatId' | 'peerId' | 'peerOpenId'> | null | undefined,
  topics: readonly SnapshotTopic[] | undefined | null,
): BoardDraftEntry[] {
  if (!chat || !topics?.length) return [];
  const { chatIds, peerIds } = chatMatchIds(chat);
  if (!chatIds.size && !peerIds.size) return [];
  return collectBoardDrafts(topics).items.filter((entry: BoardDraftEntry) => {
    const tc: string = (entry.draft.target_chat_id ?? '').trim();
    if (tc && chatIds.has(tc)) return true;
    const to: string = (entry.draft.target_open_id ?? '').trim();
    if (to && peerIds.has(to)) return true;
    return false;
  });
}

export interface MatchedChatProxy {
  contact: SettingsProxyContact;
  paused: boolean;
  held: SettingsProxyHeldReply[];
  heldMore: number;
}

/** 在当前会话就地匹配代答联系人及其拦下建议回复（只读展示，建议仅可填入输入框） */
export function matchChatProxyContact(
  chat: Pick<ImChatSummary, 'chatId' | 'chatType' | 'openChatId' | 'peerId' | 'peerOpenId'> | null | undefined,
  proxyPage: SettingsProxyPage | undefined | null,
): MatchedChatProxy | null {
  if (!chat || !proxyPage?.contacts?.length) return null;
  const { chatIds, peerIds } = chatMatchIds(chat);
  if (!chatIds.size && !peerIds.size) return null;
  for (const contact of proxyPage.contacts) {
    const tc: string = (contact.target_chat_id ?? '').trim();
    const to: string = (contact.target_open_id ?? '').trim();
    if ((tc && chatIds.has(tc)) || (to && peerIds.has(to))) {
      const held: SettingsProxyHeldReply[] = Array.isArray(contact.held)
        ? contact.held.filter((h): h is SettingsProxyHeldReply => Boolean(h && typeof h.text === 'string' && h.text.trim()))
        : [];
      const heldMore: number = typeof contact.held_more === 'number' && Number.isFinite(contact.held_more) && contact.held_more > 0
        ? Math.floor(contact.held_more)
        : 0;
      const globalDisabled: boolean = proxyPage.enabled === false;
      if (globalDisabled && !held.length && heldMore <= 0) return null;
      return {
        contact,
        paused: globalDisabled || Boolean(contact.paused),
        held,
        heldMore,
      };
    }
  }
  return null;
}

/** 把搜索到的联系人转为转发候选目标：已有单聊沿用原 chatId，尚无单聊的新联系人使用 contact:<id> 或 ou_ */
export function buildForwardTargetFromContact(ct: ImContact): ImChatSummary | null {
  const existingId: string = ct.existingChatId.trim();
  const isNew = !existingId;
  const rawContactId: string = ct.contactId.trim();
  const normalizedContactTarget: string = !rawContactId
    ? ''
    : rawContactId.startsWith('contact:') || rawContactId.startsWith('ou_')
      ? rawContactId
      : `contact:${rawContactId}`;
  const targetId: string = existingId || normalizedContactTarget || (ct.openId?.trim() || '');
  if (!targetId) return null;
  return {
    chatId: targetId,
    chatType: 'dm',
    title: ct.name,
    subtitle: ct.subtitle || (isNew ? '新联系人' : ''),
    avatarFallback: ct.avatarFallback,
    avatarKey: ct.avatarKey,
    ...(ct.knownAvatarId ? { knownAvatarId: ct.knownAvatarId } : {}),
    mention: 'none',
    lastSenderName: '',
    peerId: ct.contactId,
    peerKind: ct.kind,
    ...(ct.openId ? { peerOpenId: ct.openId } : {}),
    ...(isNew ? { isNewContactTarget: true } : {}),
    muted: false,
    external: ct.isExternal,
    unreadHint: 'none',
    unreadCount: 0,
    lastSnippet: '',
    lastTs: '',
    dirty: false,
    openUrl: null,
    ...(ct.matchSource ? { matchSource: ct.matchSource } : {}),
  };
}

export type ImSearchTimePreset = 'any' | 'day' | 'week' | 'month' | 'three_months' | 'custom';

export interface ImChatSearchFilters {
  senderIds: string[];
  timePreset: ImSearchTimePreset;
  /** YYYY-MM-DD（仅 timePreset='custom' 使用） */
  customFromDate: string;
  /** YYYY-MM-DD（仅 timePreset='custom' 使用） */
  customToDate: string;
  attachmentTypes: PluginImAttachmentType[];
}

export const DEFAULT_IM_CHAT_SEARCH_FILTERS: Readonly<ImChatSearchFilters> = {
  senderIds: [],
  timePreset: 'any',
  customFromDate: '',
  customToDate: '',
  attachmentTypes: [],
};

const ATTACHMENT_TYPE_SET = new Set<string>(PLUGIN_IM_ATTACHMENT_TYPES);

export function hasActiveSearchFilters(filters: ImChatSearchFilters): boolean {
  if (filters.senderIds.length > 0) return true;
  if (filters.attachmentTypes.length > 0) return true;
  if (filters.timePreset === 'custom') {
    return Boolean(filters.customFromDate.trim() || filters.customToDate.trim());
  }
  return filters.timePreset !== 'any';
}

function parseDateBoundarySec(raw: string, endOfDay: boolean): number | undefined {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/u.exec(raw.trim());
  if (!m) return undefined;
  const y = Number(m[1]);
  const mo = Number(m[2]) - 1;
  const d = Number(m[3]);
  const dt = endOfDay
    ? new Date(y, mo, d, 23, 59, 59)
    : new Date(y, mo, d, 0, 0, 0);
  const ms = dt.getTime();
  return Number.isFinite(ms) && ms > 0 ? Math.floor(ms / 1000) : undefined;
}

export interface ResolvedSearchFilterPayload {
  ok: boolean;
  error?: string;
  sender_ids?: string[];
  time_from?: number;
  time_to?: number;
  attachment_types?: PluginImAttachmentType[];
}

/** 把界面筛选条件整理成服务端 im_search / im_chat_resources 参数（校验日期顺序与数量上限） */
export function buildSearchFilterPayload(
  filters: ImChatSearchFilters,
  opts: { allowAttachmentTypes?: boolean; nowSec?: number } = {},
): ResolvedSearchFilterPayload {
  const nowSec: number = opts.nowSec ?? Math.floor(Date.now() / 1000);
  const senderIds: string[] = Array.from(
    new Set(filters.senderIds.map((s) => s.trim()).filter(Boolean)),
  ).slice(0, PLUGIN_IM_SEARCH_SENDERS_MAX);

  let timeFrom: number | undefined;
  let timeTo: number | undefined;
  if (filters.timePreset === 'day') {
    timeFrom = Math.max(1, nowSec - 86400);
    timeTo = nowSec;
  } else if (filters.timePreset === 'week') {
    timeFrom = Math.max(1, nowSec - 7 * 86400);
    timeTo = nowSec;
  } else if (filters.timePreset === 'month') {
    timeFrom = Math.max(1, nowSec - 30 * 86400);
    timeTo = nowSec;
  } else if (filters.timePreset === 'three_months') {
    timeFrom = Math.max(1, nowSec - 90 * 86400);
    timeTo = nowSec;
  } else if (filters.timePreset === 'custom') {
    timeFrom = parseDateBoundarySec(filters.customFromDate, false);
    timeTo = parseDateBoundarySec(filters.customToDate, true);
    if (timeFrom !== undefined && timeTo !== undefined && timeFrom > timeTo) {
      return { ok: false, error: '结束日期不能早于开始日期' };
    }
  }

  const attachmentTypes: PluginImAttachmentType[] = opts.allowAttachmentTypes === false
    ? []
    : Array.from(
        new Set(
          filters.attachmentTypes.filter((t): t is PluginImAttachmentType => ATTACHMENT_TYPE_SET.has(t)),
        ),
      );

  return {
    ok: true,
    ...(senderIds.length ? { sender_ids: senderIds } : {}),
    ...(timeFrom !== undefined ? { time_from: timeFrom } : {}),
    ...(timeTo !== undefined ? { time_to: timeTo } : {}),
    ...(attachmentTypes.length ? { attachment_types: attachmentTypes } : {}),
  };
}

function messageMatchesAttachmentType(m: ImMessage, type: PluginImAttachmentType): boolean {
  if (type === 'image') {
    if (m.msgType === 'image' || m.msgType === 'sticker') return true;
    if (m.attachments.some((a) => a.kind === 'image' || a.kind === 'sticker')) return true;
    return Boolean(m.richBlocks?.some((b) => b.type === 'image'));
  }
  if (type === 'video') {
    if (m.msgType === 'media' || m.msgType === 'video') return true;
    return m.attachments.some((a) => a.kind === 'video' || a.kind === 'media');
  }
  if (type === 'audio') {
    if (m.msgType === 'audio') return true;
    return m.attachments.some((a) => a.kind === 'audio');
  }
  if (type === 'file') {
    if (m.msgType === 'file') return true;
    return m.attachments.some((a) => a.kind === 'file');
  }
  if (type === 'doc') {
    if (m.summaryCard?.docType) return true;
    if (m.linkCards?.some((c) => Boolean(c.docType))) return true;
    return Boolean(m.richBlocks?.some((b) => 'spans' in b && b.spans.some((s) => s.type === 'link' && Boolean(s.docType))));
  }
  if (type === 'link') {
    if (m.summaryCard?.url) return true;
    if (m.linkCards?.some((c) => Boolean(c.url))) return true;
    if (m.richBlocks?.some((b) => 'spans' in b && b.spans.some((s) => s.type === 'link' && Boolean(s.href)))) return true;
    return /https?:\/\/\S+/u.test(m.text);
  }
  return false;
}

/** 结合关键词与筛选条件过滤当前会话已加载消息（支持有筛选条件时关键词为空） */
export function filterLocalChatMessages(
  query: string,
  messages: readonly ImMessage[],
  filters: ImChatSearchFilters,
  chat: Pick<ImChatSummary, 'chatId' | 'title' | 'chatType' | 'avatarKey' | 'avatarFallback' | 'openUrl'>,
  limit = 30,
  nowSec?: number,
): ImSearchMessageHit[] {
  const kw: string = query.trim().toLowerCase();
  const activeFilter: boolean = hasActiveSearchFilters(filters);
  if ((!kw && !activeFilter) || !chat.chatId) return [];
  const resolved = buildSearchFilterPayload(filters, { allowAttachmentTypes: true, nowSec });
  if (!resolved.ok) return [];
  const senderSet = resolved.sender_ids?.length ? new Set<string>(resolved.sender_ids) : null;
  const attTypes = resolved.attachment_types ?? [];

  const hits: Array<{ hit: ImSearchMessageHit; ts: number }> = [];
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.deleted || isSystemMessage(m)) continue;
    if (senderSet && !senderSet.has(m.sender.id)) continue;
    const msgSec = tsSeconds(m.createdAt);
    if (resolved.time_from !== undefined && (msgSec === null || msgSec < resolved.time_from)) continue;
    if (resolved.time_to !== undefined && (msgSec === null || msgSec > resolved.time_to)) continue;
    if (attTypes.length > 0 && !attTypes.some((t) => messageMatchesAttachmentType(m, t))) continue;

    const hay = [
      m.text,
      m.card?.header?.title ?? '',
      m.summaryCard?.title ?? '',
      ...(m.summaryCard?.previews?.map((p) => `${p.sender} ${p.text}`) ?? []),
      ...m.attachments.map((a) => a.name || a.summary),
      m.sender.name,
    ]
      .filter(Boolean)
      .join(' ');
    if (kw && (!hay || !hay.toLowerCase().includes(kw))) continue;

    let rawSnip = (m.text || '').trim();
    if (!rawSnip || (kw && !rawSnip.toLowerCase().includes(kw))) {
      if (m.summaryCard) {
        const hitLine = kw
          ? m.summaryCard.previews?.find((p) => `${p.sender} ${p.text}`.toLowerCase().includes(kw))
          : undefined;
        rawSnip = hitLine
          ? `${m.summaryCard.title} · ${hitLine.sender ? `${hitLine.sender}：` : ''}${hitLine.text}`
          : m.summaryCard.title;
      } else if (m.card?.header?.title) {
        rawSnip = m.card.header.title;
      } else if (m.attachments.length) {
        rawSnip = m.attachments.map((a) => a.name || a.summary).filter(Boolean).join(' · ');
      }
    }
    if (!rawSnip) rawSnip = hay.trim() || '[消息]';
    hits.push({
      ts: msgSec ?? 0,
      hit: {
        msgId: m.msgId,
        chatId: chat.chatId,
        chatTitle: chat.title || chat.chatId,
        chatType: chat.chatType,
        chatAvatarKey: chat.avatarKey,
        chatAvatarFallback: chat.avatarFallback || fallbackChar(chat.title || chat.chatId),
        senderName: m.sender.name,
        snippet: rawSnip.length > 220 ? `${rawSnip.slice(0, 219)}…` : rawSnip,
        ...(m.pos ? { pos: m.pos } : {}),
        ...(m.threadId ? { threadId: m.threadId } : {}),
        createdAt: m.createdAt,
        openUrl: m.openUrl || chat.openUrl || null,
        matchSource: 'local',
      },
    });
    if (hits.length >= limit) break;
  }
  hits.sort((a, b) => b.ts - a.ts);
  return hits.map((h) => h.hit);
}

export type ImChatResourceKind = PluginImResourceKind;

export interface ImChatResourceItem {
  msgId: string;
  kind: ImChatResourceWire['kind'];
  title: string;
  senderId: string;
  senderName: string;
  createdAt: number | string;
  url: string | null;
  resourceKey: string;
  thumbKey: string;
  sizeBytes?: number;
  mime: string;
  docType: string;
}

const VALID_RESOURCE_ITEM_KINDS = new Set<string>(['file', 'image', 'video', 'audio', 'doc', 'link']);

export function parseImChatResourcesResult(raw: PluginWorkbenchRpcResult | undefined): {
  items: ImChatResourceItem[];
  hasMore: boolean;
  nextCursor: string;
  truncated: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { items: [], hasMore: false, nextCursor: '', truncated: false, error };
  }
  const items: ImChatResourceItem[] = [];
  for (const entry of Array.isArray(raw?.items) ? raw.items : []) {
    const o = asObj(entry);
    const msgId: string = asStr(o.msg_id);
    if (!msgId) continue;
    const rawKind: string = asStr(o.kind);
    const kind: ImChatResourceWire['kind'] = VALID_RESOURCE_ITEM_KINDS.has(rawKind)
      ? (rawKind as ImChatResourceWire['kind'])
      : 'file';
    const url: string | null = safeHttpsUrl(asStr(o.url));
    const title: string = asStr(o.title) || url || `[${kind}]`;
    const sizeBytes = asNum(o.size_bytes);
    items.push({
      msgId,
      kind,
      title,
      senderId: asStr(o.sender_id),
      senderName: asStr(o.sender_name),
      createdAt: asTs(o.created_at),
      url,
      resourceKey: asStr(o.resource_key),
      thumbKey: asStr(o.thumb_key),
      ...(sizeBytes !== undefined && sizeBytes >= 0 ? { sizeBytes: Math.floor(sizeBytes) } : {}),
      mime: asStr(o.mime),
      docType: asStr(o.doc_type),
    });
  }
  return {
    items,
    hasMore: raw?.has_more === true,
    nextCursor: asStr(raw?.cursor),
    truncated: raw?.truncated === true,
    error: null,
  };
}

export function chatResourceStableKey(item: Pick<ImChatResourceItem, 'msgId' | 'kind' | 'resourceKey' | 'thumbKey' | 'url' | 'title'>): string {
  return `${item.msgId}\0${item.kind}\0${item.resourceKey || item.thumbKey || item.url || item.title}`;
}

/** 跨页合并会话资源列表并稳定去重 */
export function dedupeChatResourceItems(
  prev: readonly ImChatResourceItem[],
  incoming: readonly ImChatResourceItem[],
): ImChatResourceItem[] {
  const seen = new Set<string>();
  const out: ImChatResourceItem[] = [];
  for (const item of [...prev, ...incoming]) {
    const k: string = chatResourceStableKey(item);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(item);
  }
  return out;
}

export interface ImMediaPeriodGroup {
  key: string;
  label: string;
  items: ImChatResourceItem[];
}

/** 将媒体资源按「本周 / 本月 / YYYY 年 M 月 / 更早」分组，供资源页签 3 列网格使用 */
export function groupMediaResourcesByPeriod(
  items: readonly ImChatResourceItem[],
  nowMs: number = Date.now(),
): ImMediaPeriodGroup[] {
  if (!items.length) return [];
  const now = new Date(nowMs);
  const curYear = now.getFullYear();
  const curMonth = now.getMonth();
  const weekAgoSec = Math.floor(nowMs / 1000) - 7 * 86400;
  const groups = new Map<string, ImMediaPeriodGroup>();
  for (const item of items) {
    const sec = tsSeconds(item.createdAt);
    let key = 'other';
    let label = '更早';
    if (sec !== null) {
      const d = new Date(sec * 1000);
      const y = d.getFullYear();
      const m = d.getMonth();
      if (sec >= weekAgoSec) {
        key = 'week';
        label = '近 7 天';
      } else if (y === curYear && m === curMonth) {
        key = 'month';
        label = '本月';
      } else {
        key = `${y}-${String(m + 1).padStart(2, '0')}`;
        label = `${y} 年 ${m + 1} 月`;
      }
    }
    let grp = groups.get(key);
    if (!grp) {
      grp = { key, label, items: [] };
      groups.set(key, grp);
    }
    grp.items.push(item);
  }
  return [...groups.values()];
}

export const IM_RENDER_WINDOW_THRESHOLD = 100;
export const IM_RENDER_WINDOW_OVERSCAN = 28;
export const IM_RENDER_WINDOW_DEFAULT_HEIGHT = 76;

export interface MessageRenderWindowInput {
  total: number;
  rowHeightAt: (index: number) => number;
  scrollTop: number;
  viewportHeight: number;
  threshold?: number;
  overscan?: number;
  defaultHeight?: number;
  pinnedIndices?: readonly number[];
}

export interface MessageRenderWindowResult {
  windowed: boolean;
  start: number;
  end: number;
  topSpacerPx: number;
  bottomSpacerPx: number;
  totalHeight: number;
  /** 返回任意行索引在虚拟坐标系下的顶部偏移（未窗口化时返回 0） */
  offsetOf: (index: number) => number;
}

/** 超过阈值（默认 100 条）的长会话轻量滑动渲染窗口：基于实测高度前缀和与二分查找，保证锚点与未读线稳定 */
export function computeMessageRenderWindow(input: MessageRenderWindowInput): MessageRenderWindowResult {
  const {
    total,
    rowHeightAt,
    scrollTop,
    viewportHeight,
    threshold = IM_RENDER_WINDOW_THRESHOLD,
    overscan = IM_RENDER_WINDOW_OVERSCAN,
    defaultHeight = IM_RENDER_WINDOW_DEFAULT_HEIGHT,
    pinnedIndices,
  } = input;
  if (total <= threshold || total <= 0) {
    return {
      windowed: false,
      start: 0,
      end: Math.max(0, total),
      topSpacerPx: 0,
      bottomSpacerPx: 0,
      totalHeight: 0,
      offsetOf: () => 0,
    };
  }
  const offsets = new Float64Array(total + 1);
  for (let i = 0; i < total; i += 1) {
    const rawH: number = rowHeightAt(i);
    const h: number = Number.isFinite(rawH) && rawH > 8 ? rawH : defaultHeight;
    offsets[i + 1] = offsets[i] + h;
  }
  const totalHeight: number = offsets[total];
  const topPx: number = Math.max(0, Math.min(scrollTop, totalHeight));
  const botPx: number = Math.max(topPx, topPx + Math.max(240, viewportHeight));

  // 二分找第一个底边进入视口的行
  let lo = 0;
  let hi = total - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (offsets[mid + 1] < topPx) lo = mid + 1;
    else hi = mid;
  }
  const visStart: number = lo;

  // 二分找最后一个顶边位于视口内的行
  let lo2 = visStart;
  let hi2 = total - 1;
  while (lo2 < hi2) {
    const mid = (lo2 + hi2 + 1) >> 1;
    if (offsets[mid] <= botPx) lo2 = mid;
    else hi2 = mid - 1;
  }
  const visEnd: number = lo2 + 1;

  let start: number = Math.max(0, visStart - overscan);
  let end: number = Math.min(total, visEnd + overscan);
  if (pinnedIndices?.length) {
    for (const idx of pinnedIndices) {
      if (idx < 0 || idx >= total) continue;
      // 若钉住的目标行就在附近（2 * overscan 内），一并覆盖防抖动；距离过远由跳转函数主动移窗
      if (idx < start && start - idx <= overscan * 2) start = idx;
      if (idx >= end && idx - end <= overscan * 2) end = Math.min(total, idx + 1);
    }
  }
  const topSpacerPx: number = Math.round(offsets[start]);
  const bottomSpacerPx: number = Math.max(0, Math.round(totalHeight - offsets[end]));
  return {
    windowed: true,
    start,
    end,
    topSpacerPx,
    bottomSpacerPx,
    totalHeight: Math.round(totalHeight),
    offsetOf: (index: number): number => {
      const clamped = Math.max(0, Math.min(total, Math.floor(index)));
      return Math.round(offsets[clamped]);
    },
  };
}
