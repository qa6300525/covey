/**
 * 通用聊天区互动弹窗与细节控件（零平台硬编码、全内存态、遵循局部语义色板与手机端 390px 适配）：
 * - ImEmojiImg：细粒度订阅官方小表情图片（反应 18×18 / 正文 20×20），缺失或裂图平滑回落文字；
 * - ImReadRing：自己消息右下角外侧 4px 的 14×14px 三态已读环（未读灰圈 / 部分已读绿扇形 / 全读绿圈对勾）；
 * - ImReadStateModal：329px 群已读双栏弹窗（手机贴底抽屉），小群直显内联成员、大群按需分页，严守只读；
 * - ImMergeForwardModal：480px 合并转发递归详情弹窗（手机全屏钻取），支持任意嵌套层栈式钻取与限条/限深提示；
 * - ImForwardModal：单条/合并转发目标会话选择弹窗（1–10 目标、附言 <= 1000 字、严格三态回执不自动重试）；
 * - ImRecallConfirmModal：撤回自己消息的轻确认弹窗与不确定态警示。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  ExternalLink,
  Forward,
  Info,
  Loader2,
  RefreshCw,
  Search,
  Send,
  X,
} from 'lucide-react';
import type { PluginImForwardMode } from '@shared/api.interface';
import { IM_BLOB_PRIO, useImImageBlob, type ImBlobPriority } from './imMediaBlob';
import {
  avatarToneIndex,
  classifyReadState,
  IM_FORWARD_COMMENT_MAX_CHARS,
  IM_FORWARD_TARGETS_MAX,
  imChatMemory,
  searchLocalSnapshot,
  type ImChatSummary,
  type ImEmojiAsset,
  type ImMessage,
  type ImReadState,
  type ImReadUser,
  type ImRpcErrorInfo,
} from './imChat';

const NOOP_SUB = (): (() => void) => () => undefined;

/** 官方小表情贴图：订阅内存缓存，拿到 imageId 共用全局 6 并发 /api/images 队列，未命中或加载失败平滑回落 emoji / [label] */
export const ImEmojiImg: React.FC<{
  scope?: string;
  emojiKey: string;
  emoji?: string;
  label?: string;
  size: 'react' | 'inline' | 'picker';
  priority?: ImBlobPriority;
}> = React.memo(function ImEmojiImg({ scope, emojiKey, emoji, label, size, priority = IM_BLOB_PRIO.VISIBLE_CHAT }) {
  const subscribe = useCallback(
    (onChange: () => void) => (scope && emojiKey ? imChatMemory.subscribeEmoji(scope, emojiKey, onChange) : NOOP_SUB()),
    [scope, emojiKey],
  );
  const getSnapshot = useCallback(
    (): ImEmojiAsset | undefined => (scope && emojiKey ? imChatMemory.emoji(scope, emojiKey) : undefined),
    [scope, emojiKey],
  );
  const asset = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const blob = useImImageBlob(asset?.imageId, 'thumb', 0, { priority });
  const url = blob.status === 'ok' ? blob.url : null;
  const tip: string = asset?.label || label || emojiKey;

  if (url) {
    const imgCls =
      size === 'react' ? 'im-react-emo-img' : size === 'picker' ? 'im-emoji-pick-img' : 'im-rich-emo-img';
    return (
      <img
        src={url}
        alt={tip}
        title={tip}
        className={imgCls}
        data-testid={size === 'react' ? 'im-react-emo-img' : size === 'picker' ? 'im-emoji-pick-img' : 'im-rich-emo-img'}
        data-emoji-key={emojiKey}
        decoding="async"
        draggable={false}
      />
    );
  }
  if (size === 'react') {
    return emoji ? (
      <span className="im-react-emo" aria-hidden="true">{emoji}</span>
    ) : (
      <span className="im-react-lbl">{tip}</span>
    );
  }
  if (size === 'picker') {
    return (
      <span className="im-emoji-pick-fb" title={tip}>
        {emoji || Array.from(tip)[0] || '?'}
      </span>
    );
  }
  return (
    <span className={emoji ? 'im-rich-emo' : 'im-rich-emo is-txt short'} title={tip}>
      {emoji || `[${tip}]`}
    </span>
  );
});

/** 轻头像（供群已读、转发弹窗、合并转发弹窗复用，共用全局 6 并发取图队列） */
const SmallAvatar: React.FC<{
  scope: string;
  avatarKey?: string;
  fallback: string;
  tone: number;
  size?: 'xs' | 'sm';
}> = React.memo(function SmallAvatar({ scope, avatarKey, fallback, tone, size = 'sm' }) {
  const subscribe = useCallback(
    (onChange: () => void) => (scope && avatarKey ? imChatMemory.subscribeAvatar(scope, avatarKey, onChange) : NOOP_SUB()),
    [scope, avatarKey],
  );
  const getSnapshot = useCallback(
    () => (scope && avatarKey ? imChatMemory.avatar(scope, avatarKey) : undefined),
    [scope, avatarKey],
  );
  const id = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const blob = useImImageBlob(id, 'thumb', 0, { priority: IM_BLOB_PRIO.VISIBLE_CHAT });
  const url = blob.status === 'ok' ? blob.url : null;
  return (
    <span className={`im-av round tone-${tone} ${size}${url ? ' has-img' : ''}`} aria-hidden="true">
      {url ? <img src={url} alt="" className="im-av-img" decoding="async" draggable={false} /> : <span>{fallback}</span>}
    </span>
  );
});

/** 计算部分已读 12 点顺时针绿色扇形 SVG 路径（viewBox 16×16，中心 8,8，半径 4.8） */
export function buildReadSectorPath(ratio: number): string {
  const clamped: number = Math.min(0.999, Math.max(0.01, ratio));
  const deg: number = clamped * 360;
  const rad: number = (deg * Math.PI) / 180;
  const r = 4.8;
  const x: number = 8 + r * Math.sin(rad);
  const y: number = 8 - r * Math.cos(rad);
  const largeArc: 0 | 1 = deg > 180 ? 1 : 0;
  return `M 8 8 L 8 ${(8 - r).toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${x.toFixed(2)} ${y.toFixed(2)} Z`;
}

/** 自己发出消息右下角外侧 4px 的 14×14px 三态已读环（未读灰圈 / 部分已读绿扇形 / 全读绿描边环配对勾） */
export const ImReadRing: React.FC<{
  state?: ImReadState;
  isGroupChat: boolean;
  onOpenDetail?: (anchorEl: HTMLElement) => void;
}> = React.memo(function ImReadRing({ state, isGroupChat, onOpenDetail }) {
  const info = classifyReadState(state);
  if (!info) return null;

  const label: string =
    info.kind === 'all'
      ? isGroupChat
        ? '全部已读'
        : '已读'
      : info.kind === 'unread'
        ? isGroupChat && info.unreadCount > 0
          ? `全部未读（${info.unreadCount} 人未读）`
          : '未读'
        : `${info.readCount} 人已读，${info.unreadCount} 人未读`;

  const svg = (
    <svg
      className={`im-read-svg is-${info.kind}`}
      width="14"
      height="14"
      viewBox="0 0 16 16"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="6.8" fill="none" stroke="currentColor" strokeWidth="1.6" />
      {info.kind === 'partial' ? <path d={buildReadSectorPath(info.ratio)} fill="currentColor" /> : null}
      {info.kind === 'all' ? (
        <path
          d="M5.1 8.4 7.1 10.4 10.9 6.6"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      ) : null}
    </svg>
  );

  if (!isGroupChat || !onOpenDetail) {
    return (
      <span
        className={`im-read-ring is-${info.kind}`}
        title={label}
        aria-label={label}
        data-testid="im-read-ring"
        data-read-kind={info.kind}
      >
        {svg}
      </span>
    );
  }

  return (
    <button
      type="button"
      className={`im-read-ring is-${info.kind} is-clickable`}
      title={`${label}（点击查看名单）`}
      aria-label={`${label}，点击查看已读未读成员`}
      data-testid="im-read-ring"
      data-read-kind={info.kind}
      onClick={(e) => {
        e.stopPropagation();
        onOpenDetail(e.currentTarget);
      }}
    >
      {svg}
    </button>
  );
});

/** 329px 群已读成员双栏浮层（手机 390px 贴底抽屉）：小群直显已有成员、大群按需分页，严守只读 */
export const ImReadStateModal: React.FC<{
  chatId: string;
  message: ImMessage;
  cacheScope: string;
  singlePane: boolean;
  fetchDetail: (chatId: string, msgId: string, cursor?: string) => Promise<{
    readUsers: ImReadUser[];
    unreadUsers: ImReadUser[];
    hasReadUsers: boolean;
    hasUnreadUsers: boolean;
    nextCursor: string;
    hasMore: boolean;
    truncated: boolean;
    error: ImRpcErrorInfo | null;
  }>;
  onClose: () => void;
}> = ({ chatId, message, cacheScope, singlePane, fetchDetail, onClose }) => {
  const inlineRead = message.readState?.readUsers;
  const inlineUnread = message.readState?.unreadUsers;
  const hasInlineUsers: boolean = Boolean(
    (inlineRead && inlineRead.length > 0) || (inlineUnread && inlineUnread.length > 0),
  );
  const [readUsers, setReadUsers] = useState<ImReadUser[]>(() => inlineRead ?? []);
  const [unreadUsers, setUnreadUsers] = useState<ImReadUser[]>(() => inlineUnread ?? []);
  const [loading, setLoading] = useState<boolean>(!hasInlineUsers);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [nextCursor, setNextCursor] = useState<string>('');
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [truncated, setTruncated] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [filterText, setFilterText] = useState<string>('');

  const mergeUsers = (prev: readonly ImReadUser[], incoming: readonly ImReadUser[]): ImReadUser[] => {
    if (!incoming.length) return [...prev];
    const seen = new Set<string>(prev.map((u) => u.id));
    const out: ImReadUser[] = [...prev];
    for (const u of incoming) {
      if (seen.has(u.id)) continue;
      seen.add(u.id);
      out.push(u);
    }
    return out;
  };

  const loadPage = useCallback(
    async (cursor?: string): Promise<void> => {
      if (cursor) setLoadingMore(true);
      else setLoading(true);
      setError('');
      const res = await fetchDetail(chatId, message.msgId, cursor);
      if (cursor) setLoadingMore(false);
      else setLoading(false);
      if (res.error) {
        setError(res.error.errorText || '加载已读成员失败');
        return;
      }
      if (cursor) {
        setReadUsers((prev) => mergeUsers(prev, res.readUsers));
        setUnreadUsers((prev) => mergeUsers(prev, res.unreadUsers));
      } else {
        if (res.hasReadUsers || res.readUsers.length > 0) setReadUsers(res.readUsers);
        if (res.hasUnreadUsers || res.unreadUsers.length > 0) setUnreadUsers(res.unreadUsers);
      }
      setNextCursor(res.nextCursor);
      setHasMore(res.hasMore && Boolean(res.nextCursor));
      setTruncated(res.truncated);
    },
    [chatId, fetchDetail, message.msgId],
  );

  useEffect(() => {
    if (hasInlineUsers) return;
    void loadPage();
  }, [hasInlineUsers, loadPage]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const ring = classifyReadState(message.readState);
  const readTotal: number = Math.max(ring?.readCount ?? 0, readUsers.length);
  const unreadTotal: number = Math.max(ring?.unreadCount ?? 0, unreadUsers.length);
  const totalMembers: number = Math.max(ring?.totalCount ?? 0, readTotal + unreadTotal);

  const kw: string = filterText.trim().toLowerCase();
  const shownRead: ImReadUser[] = useMemo(
    () => (kw ? readUsers.filter((u) => u.name.toLowerCase().includes(kw)) : readUsers),
    [kw, readUsers],
  );
  const shownUnread: ImReadUser[] = useMemo(
    () => (kw ? unreadUsers.filter((u) => u.name.toLowerCase().includes(kw)) : unreadUsers),
    [kw, unreadUsers],
  );

  return (
    <div
      className={`im-modal-scrim${singlePane ? ' is-sheet' : ' is-light-scrim'}`}
      data-testid="im-read-detail-scrim"
      onClick={onClose}
    >
      <div
        className={`im-read-pop${singlePane ? ' is-sheet' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="消息已读详情"
        data-testid="im-read-detail-modal"
        onClick={(e) => e.stopPropagation()}
      >
        {singlePane ? <div className="im-sheet-handle" aria-hidden="true" /> : null}
        <header className="im-read-pop-hd">
          <h3 className="im-read-pop-title">消息已读详情</h3>
          <button
            type="button"
            className={singlePane ? 'im-m-ico' : 'im-ico-btn'}
            aria-label="关闭已读详情"
            data-testid="im-read-detail-close"
            onClick={onClose}
          >
            <X aria-hidden="true" />
          </button>
        </header>

        {totalMembers >= 6 ? (
          <div className="im-read-search-wrap">
            <div className="im-search-box">
              <Search className="im-search-ic" aria-hidden="true" />
              <input
                type="search"
                className="im-search-input"
                value={filterText}
                placeholder="筛选已读或未读成员"
                aria-label="筛选已读或未读成员"
                onChange={(e) => setFilterText(e.target.value)}
              />
              {filterText ? (
                <button type="button" className="im-search-clear" aria-label="清空筛选" onClick={() => setFilterText('')}>
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </div>
          </div>
        ) : null}

        {error ? (
          <div className="im-read-err" role="alert">
            <span>{error}</span>
            <button type="button" className="im-send-act" onClick={() => void loadPage()}>
              <RefreshCw aria-hidden="true" />
              <span>重试</span>
            </button>
          </div>
        ) : null}

        <div className="im-read-cols">
          <div className="im-read-col" data-testid="im-read-col-read">
            <div className="im-read-col-hd">
              <span className="im-read-col-n short">{readTotal}</span>
              <span className="im-read-col-lbl">已读</span>
            </div>
            <div className="im-read-col-list">
              {loading && !readUsers.length ? (
                <div className="im-read-empty" role="status">
                  <Loader2 className="im-spin" aria-hidden="true" />
                  <span>加载中…</span>
                </div>
              ) : shownRead.length > 0 ? (
                shownRead.map((u: ImReadUser) => (
                  <div key={u.id} className="im-read-user" data-testid="im-read-user-row">
                    <SmallAvatar
                      scope={cacheScope}
                      avatarKey={u.avatarKey}
                      fallback={Array.from(u.name)[0] ?? '?'}
                      tone={avatarToneIndex(u.id || u.name)}
                      size="xs"
                    />
                    <span className="im-read-user-name">{u.name}</span>
                  </div>
                ))
              ) : (
                <div className="im-read-empty">{kw ? '没有匹配的成员' : '还没有人已读'}</div>
              )}
            </div>
          </div>

          <div className="im-read-col is-right" data-testid="im-read-col-unread">
            <div className="im-read-col-hd">
              <span className="im-read-col-n short">{unreadTotal}</span>
              <span className="im-read-col-lbl">未读</span>
            </div>
            <div className="im-read-col-list">
              {loading && !unreadUsers.length ? (
                <div className="im-read-empty" role="status">
                  <Loader2 className="im-spin" aria-hidden="true" />
                  <span>加载中…</span>
                </div>
              ) : shownUnread.length > 0 ? (
                shownUnread.map((u: ImReadUser) => (
                  <div key={u.id} className="im-read-user" data-testid="im-unread-user-row">
                    <SmallAvatar
                      scope={cacheScope}
                      avatarKey={u.avatarKey}
                      fallback={Array.from(u.name)[0] ?? '?'}
                      tone={avatarToneIndex(u.id || u.name)}
                      size="xs"
                    />
                    <span className="im-read-user-name">{u.name}</span>
                  </div>
                ))
              ) : (
                <div className="im-read-empty">{kw ? '没有匹配的成员' : '全员已读'}</div>
              )}
            </div>
          </div>
        </div>

        <footer className="im-read-pop-foot">
          {hasMore ? (
            <button
              type="button"
              className="im-read-more-btn"
              disabled={loadingMore}
              data-testid="im-read-load-more"
              onClick={() => void loadPage(nextCursor)}
            >
              {loadingMore ? '正在加载更多成员…' : '加载更多成员'}
            </button>
          ) : truncated ? (
            <span className="im-read-foot-note">群人数较多，其余成员可在原应用查看</span>
          ) : (
            <span className="im-read-foot-note">仅只读查询，不会触发已读回执</span>
          )}
        </footer>
      </div>
    </div>
  );
};

export interface ImMergeForwardFrame {
  chatId: string;
  msgId: string;
  title: string;
}

/** 480px 合并转发递归详情弹窗（手机 390px 全屏钻取）：支持嵌套栈返回上一层，复现子消息正文/富文本/图片/卡片/嵌套转发 */
export const ImMergeForwardModal: React.FC<{
  initialFrame: ImMergeForwardFrame;
  cacheScope: string;
  singlePane: boolean;
  openExternalLabel: string;
  activeOpenUrl: string | null;
  fetchMergeForward: (chatId: string, msgId: string, opts?: { force?: boolean }) => Promise<{
    title: string;
    messages: ImMessage[];
    truncated: boolean;
    depthLimited: boolean;
    error: ImRpcErrorInfo | null;
  }>;
  renderChildMessage: (m: ImMessage, onOpenNested: (child: ImMessage) => void) => React.ReactNode;
  formatClock: (ts: number | string) => string;
  onClose: () => void;
}> = ({
  initialFrame,
  cacheScope,
  singlePane,
  openExternalLabel,
  activeOpenUrl,
  fetchMergeForward,
  renderChildMessage,
  formatClock,
  onClose,
}) => {
  const [stack, setStack] = useState<ImMergeForwardFrame[]>([initialFrame]);
  const current = stack[stack.length - 1];
  const [title, setTitle] = useState<string>(initialFrame.title);
  const [messages, setMessages] = useState<ImMessage[]>([]);
  const [truncated, setTruncated] = useState<boolean>(false);
  const [depthLimited, setDepthLimited] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string>('');
  const reqSeqRef = useRef<number>(0);

  const loadFrame = useCallback(
    async (frame: ImMergeForwardFrame, force = false): Promise<void> => {
      const seq = reqSeqRef.current + 1;
      reqSeqRef.current = seq;
      setLoading(true);
      setError('');
      setTitle(frame.title || '聊天记录');
      const res = await fetchMergeForward(frame.chatId, frame.msgId, { force });
      if (reqSeqRef.current !== seq) return;
      setLoading(false);
      if (res.error) {
        setMessages([]);
        setTruncated(false);
        setDepthLimited(false);
        setError(res.error.errorText || '合并转发记录加载失败');
        return;
      }
      if (res.title) setTitle(res.title);
      setMessages(res.messages);
      setTruncated(res.truncated);
      setDepthLimited(res.depthLimited);
    },
    [fetchMergeForward],
  );

  useEffect(() => {
    void loadFrame(current);
  }, [current, loadFrame]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (stack.length > 1) setStack((prev) => prev.slice(0, -1));
        else onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, stack.length]);

  const handleOpenNested = useCallback(
    (child: ImMessage): void => {
      if (!child.msgId) return;
      setStack((prev) => [
        ...prev,
        {
          chatId: current.chatId,
          msgId: child.msgId,
          title: child.summaryCard?.title || '嵌套聊天记录',
        },
      ]);
    },
    [current.chatId],
  );

  const canGoBack: boolean = stack.length > 1;

  return (
    <div
      className={`im-modal-scrim${singlePane ? ' is-full' : ''}`}
      data-testid="im-merge-forward-scrim"
      onClick={singlePane ? undefined : onClose}
    >
      <div
        className={`im-mf-dialog${singlePane ? ' is-full' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={title || '合并转发聊天记录'}
        data-testid="im-merge-forward-modal"
        data-depth={stack.length}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="im-mf-hdr">
          <div className="im-mf-hdr-l">
            {canGoBack || singlePane ? (
              <button
                type="button"
                className={singlePane ? 'im-m-ico' : 'im-ico-btn'}
                aria-label={canGoBack ? '返回上一层聊天记录' : '返回会话'}
                data-testid={canGoBack ? 'im-mf-back-layer' : 'im-mf-close'}
                onClick={() => {
                  if (canGoBack) setStack((prev) => prev.slice(0, -1));
                  else onClose();
                }}
              >
                <ArrowLeft aria-hidden="true" />
              </button>
            ) : null}
            <div className="im-mf-hdr-txt">
              <h3 className="im-mf-title" data-testid="im-mf-title">{title || '聊天记录'}</h3>
              <span className="im-mf-sub">
                {loading
                  ? '正在加载…'
                  : canGoBack
                    ? `第 ${stack.length} 层 · 共 ${messages.length} 条消息`
                    : `共 ${messages.length} 条消息`}
              </span>
            </div>
          </div>
          <div className="im-mf-hdr-r">
            {!singlePane ? (
              <button
                type="button"
                className="im-ico-btn"
                aria-label="关闭合并转发详情"
                data-testid="im-mf-close"
                onClick={onClose}
              >
                <X aria-hidden="true" />
              </button>
            ) : null}
          </div>
        </header>

        {truncated || depthLimited ? (
          <div className="im-mf-banner" role="status" data-testid="im-mf-limit-banner">
            <Info aria-hidden="true" />
            <span>
              {truncated && depthLimited
                ? '消息条数与嵌套层数超出展示上限，完整记录请到原应用查看'
                : depthLimited
                  ? '合并转发嵌套层数较深，更深层记录请到原应用查看'
                  : '合并转发消息较多，已截断尾部内容，完整记录请到原应用查看'}
            </span>
            {activeOpenUrl ? (
              <a
                href={activeOpenUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="im-mf-ext-link short"
              >
                <span>{openExternalLabel}</span>
                <ExternalLink aria-hidden="true" />
              </a>
            ) : null}
          </div>
        ) : null}

        <div className="im-mf-body" data-testid="im-mf-body">
          {loading ? (
            <div className="im-mf-state" role="status">
              <Loader2 className="im-spin" aria-hidden="true" />
              <span>正在加载合并转发记录…</span>
            </div>
          ) : error ? (
            <div className="im-mf-state is-err" role="alert">
              <AlertTriangle aria-hidden="true" />
              <p>{error}</p>
              <button type="button" className="btn sm" onClick={() => void loadFrame(current, true)}>
                重新加载
              </button>
            </div>
          ) : messages.length === 0 ? (
            <div className="im-mf-state">
              <p>这条合并转发里没有可展示的消息</p>
            </div>
          ) : (
            <div className="im-mf-list">
              {messages.map((child: ImMessage) => {
                const when: string = formatClock(child.createdAt);
                return (
                  <article
                    key={child.msgId}
                    className="im-mf-row"
                    data-testid="im-mf-child-row"
                    data-msg-id={child.msgId}
                  >
                    <SmallAvatar
                      scope={cacheScope}
                      avatarKey={child.sender.avatarKey}
                      fallback={Array.from(child.sender.name || '?')[0] ?? '?'}
                      tone={avatarToneIndex(child.sender.id || child.sender.name)}
                    />
                    <div className="im-mf-row-main">
                      <div className="im-mf-row-hd">
                        <span className="im-msg-sender">{child.sender.name || '成员'}</span>
                        {when ? <span className="im-time-tag short">{when}</span> : null}
                      </div>
                      <div className="im-mf-row-bubble">
                        {renderChildMessage(child, handleOpenNested)}
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

/** 单条 / 合并转发目标会话选择弹窗（复用已有会话列表 + 远端检索，选 1–10 目标与可选附言，严守三态不自动重试） */
export const ImForwardModal: React.FC<{
  sourceChatId: string;
  sourceChatTitle: string;
  messages: readonly ImMessage[];
  initialMode: PluginImForwardMode;
  chats: readonly ImChatSummary[];
  pinned: readonly ImChatSummary[];
  cacheScope: string;
  singlePane: boolean;
  searchTargets: (query: string) => Promise<ImChatSummary[]>;
  onSubmit: (opts: {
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
  onSuccess: (summary: string, opts?: { partial?: boolean }) => void;
  onClose: () => void;
}> = ({
  sourceChatId,
  sourceChatTitle,
  messages,
  initialMode,
  chats,
  pinned,
  cacheScope,
  singlePane,
  searchTargets,
  onSubmit,
  onSuccess,
  onClose,
}) => {
  const [mode, setMode] = useState<PluginImForwardMode>(messages.length > 1 ? initialMode : 'single');
  const [query, setQuery] = useState<string>('');
  const [searchComposing, setSearchComposing] = useState<boolean>(false);
  const [remoteMatches, setRemoteMatches] = useState<ImChatSummary[]>([]);
  const [searching, setSearching] = useState<boolean>(false);
  const [picked, setPicked] = useState<ImChatSummary[]>([]);
  const [comment, setComment] = useState<string>('');
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [resultState, setResultState] = useState<{
    kind: 'error' | 'uncertain';
    text: string;
  } | null>(null);
  const searchSeqRef = useRef<number>(0);
  const composingRef = useRef<boolean>(false);

  useEffect(() => {
    if (searchComposing) return undefined;
    const q = query.trim();
    if (!q) {
      searchSeqRef.current += 1;
      setRemoteMatches([]);
      setSearching(false);
      return undefined;
    }
    const seq = searchSeqRef.current + 1;
    searchSeqRef.current = seq;
    setSearching(true);
    const timer = window.setTimeout(() => {
      void searchTargets(q).then((hits) => {
        if (searchSeqRef.current !== seq) return;
        setSearching(false);
        setRemoteMatches(hits);
      });
    }, 240);
    return () => window.clearTimeout(timer);
  }, [query, searchComposing, searchTargets]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !submitting) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, submitting]);

  const candidates: ImChatSummary[] = useMemo(() => {
    const q = query.trim();
    const base: ImChatSummary[] = q
      ? searchLocalSnapshot(q, { chats, pinned })
      : (() => {
          const seen = new Set<string>();
          const all: ImChatSummary[] = [];
          for (const c of [...pinned, ...chats]) {
            if (seen.has(c.chatId)) continue;
            seen.add(c.chatId);
            all.push(c);
          }
          return all;
        })();
    if (!q || !remoteMatches.length) return base;
    const seen = new Set<string>(base.map((c) => c.chatId));
    return [...base, ...remoteMatches.filter((c) => !seen.has(c.chatId))];
  }, [chats, pinned, query, remoteMatches]);

  const pickedIds = useMemo(() => new Set<string>(picked.map((c) => c.chatId)), [picked]);
  const commentLen: number = Array.from(comment).length;
  const commentTooLong: boolean = commentLen > IM_FORWARD_COMMENT_MAX_CHARS;

  const togglePick = (chat: ImChatSummary): void => {
    if (submitting || resultState?.kind === 'uncertain') return;
    setResultState(null);
    setPicked((prev) => {
      if (prev.some((c) => c.chatId === chat.chatId)) {
        return prev.filter((c) => c.chatId !== chat.chatId);
      }
      if (prev.length >= IM_FORWARD_TARGETS_MAX) return prev;
      return [...prev, chat];
    });
  };

  const handleConfirm = async (): Promise<void> => {
    if (submitting || !picked.length || commentTooLong || resultState?.kind === 'uncertain') return;
    setSubmitting(true);
    setResultState(null);
    const res = await onSubmit({
      chatId: sourceChatId,
      msgIds: messages.map((m) => m.msgId),
      targetChatIds: picked.map((c) => c.chatId),
      mode: messages.length > 1 ? mode : 'single',
      comment: comment.trim() || undefined,
    });
    setSubmitting(false);
    if (res.outcome === 'SENT') {
      const modeLabel = messages.length > 1 && mode === 'merge' ? '合并转发' : '转发';
      const failedCount: number = res.failedCount ?? 0;
      if (failedCount > 0) {
        const sentCount: number = res.sentCount ?? Math.max(0, picked.length - failedCount);
        onSuccess(`已${modeLabel}成功 ${sentCount} 项，另有 ${failedCount} 项未送达`, { partial: true });
        return;
      }
      const targetSummary = picked.length === 1 ? `「${picked[0].title}」` : `${res.sentCount ?? picked.length} 个会话`;
      onSuccess(`已${modeLabel}至 ${targetSummary}`, { partial: false });
      return;
    }
    if (res.outcome === 'UNCERTAIN') {
      setResultState({
        kind: 'uncertain',
        text: res.errorText || '转发结果不确定，请去目标会话核对，切勿盲目重发',
      });
      return;
    }
    setResultState({
      kind: 'error',
      text: res.errorText || '转发失败，消息未发出，可调整后手动重发',
    });
  };

  const previewText: string =
    messages.length === 1
      ? `${messages[0].sender.name ? `${messages[0].sender.name}：` : ''}${messages[0].text || messages[0].card?.header?.title || messages[0].summaryCard?.title || '[附件消息]'}`
      : `[${mode === 'merge' ? '合并转发' : '逐条转发'}] 「${sourceChatTitle}」的 ${messages.length} 条消息`;

  return (
    <div
      className={`im-modal-scrim${singlePane ? ' is-full' : ''}`}
      data-testid="im-forward-scrim"
      onClick={singlePane || submitting ? undefined : onClose}
    >
      <div
        className={`im-fwd-dialog${singlePane ? ' is-full' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="转发消息"
        data-testid="im-forward-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="im-mf-hdr">
          <div className="im-mf-hdr-l">
            {singlePane ? (
              <button
                type="button"
                className="im-m-ico"
                aria-label="关闭转发"
                disabled={submitting}
                data-testid="im-forward-close"
                onClick={onClose}
              >
                <ArrowLeft aria-hidden="true" />
              </button>
            ) : null}
            <div className="im-mf-hdr-txt">
              <h3 className="im-mf-title">
                {messages.length > 1 ? `转发 ${messages.length} 条消息` : '转发消息'}
              </h3>
              <span className="im-mf-sub">
                已选 {picked.length} / {IM_FORWARD_TARGETS_MAX} 个目标会话
              </span>
            </div>
          </div>
          {!singlePane ? (
            <button
              type="button"
              className="im-ico-btn"
              aria-label="关闭转发"
              disabled={submitting}
              data-testid="im-forward-close"
              onClick={onClose}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </header>

        {messages.length > 1 ? (
          <div className="im-fwd-mode-bar" role="radiogroup" aria-label="转发方式">
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'merge'}
              className={`im-fwd-mode-btn${mode === 'merge' ? ' on' : ''}`}
              data-testid="im-forward-mode-merge"
              disabled={submitting || resultState?.kind === 'uncertain'}
              onClick={() => setMode('merge')}
            >
              合并转发
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'single'}
              className={`im-fwd-mode-btn${mode === 'single' ? ' on' : ''}`}
              data-testid="im-forward-mode-single"
              disabled={submitting || resultState?.kind === 'uncertain'}
              onClick={() => setMode('single')}
            >
              逐条转发
            </button>
          </div>
        ) : null}

        <div className="im-fwd-search-area">
          {picked.length > 0 ? (
            <div className="im-fwd-picked" data-testid="im-forward-picked">
              {picked.map((c) => (
                <span key={c.chatId} className="im-fwd-chip short">
                  <SmallAvatar
                    scope={cacheScope}
                    avatarKey={c.avatarKey}
                    fallback={c.avatarFallback}
                    tone={avatarToneIndex(c.chatId)}
                    size="xs"
                  />
                  <span className="im-fwd-chip-name">{c.title}</span>
                  <button
                    type="button"
                    className="im-fwd-chip-del"
                    aria-label={`移除 ${c.title}`}
                    disabled={submitting || resultState?.kind === 'uncertain'}
                    onClick={() => togglePick(c)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </span>
              ))}
            </div>
          ) : null}
          <div className="im-search-box">
            <Search className="im-search-ic" aria-hidden="true" />
            <input
              type="search"
              className="im-search-input"
              value={query}
              placeholder="搜索目标联系人或群聊"
              aria-label="搜索目标会话"
              data-testid="im-forward-search"
              disabled={submitting || resultState?.kind === 'uncertain'}
              onCompositionStart={() => {
                composingRef.current = true;
                setSearchComposing(true);
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
                setSearchComposing(false);
              }}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query ? (
              <button type="button" className="im-search-clear" aria-label="清空搜索" onClick={() => setQuery('')}>
                <X aria-hidden="true" />
              </button>
            ) : null}
          </div>
        </div>

        <div className="im-fwd-list" data-testid="im-forward-list">
          {candidates.length > 0 ? (
            candidates.map((c: ImChatSummary) => {
              const checked: boolean = pickedIds.has(c.chatId);
              const disabledRow: boolean =
                submitting
                || resultState?.kind === 'uncertain'
                || (!checked && picked.length >= IM_FORWARD_TARGETS_MAX);
              return (
                <button
                  key={c.chatId}
                  type="button"
                  className={`im-fwd-target${checked ? ' is-checked' : ''}`}
                  data-testid={`im-forward-target-${c.chatId}`}
                  aria-pressed={checked}
                  disabled={disabledRow}
                  onClick={() => togglePick(c)}
                >
                  <span className={`im-chk-box${checked ? ' is-on' : ''}`} aria-hidden="true">
                    {checked ? <Check /> : null}
                  </span>
                  <SmallAvatar
                    scope={cacheScope}
                    avatarKey={c.avatarKey}
                    fallback={c.avatarFallback}
                    tone={avatarToneIndex(c.chatId)}
                  />
                  <div className="im-fwd-target-meta">
                    <span className="im-fwd-target-title-row">
                      <span className="im-fwd-target-title">{c.title}</span>
                      {c.isNewContactTarget ? (
                        <span className="im-fwd-new-tag short" data-testid="im-forward-new-contact-tag">新联系人</span>
                      ) : null}
                    </span>
                    {c.chatType !== 'dm' && c.memberCount ? (
                      <span className="im-fwd-target-sub">{c.memberCount} 人</span>
                    ) : c.subtitle ? (
                      <span className="im-fwd-target-sub">{c.subtitle}</span>
                    ) : null}
                  </div>
                </button>
              );
            })
          ) : (
            <div className="im-mf-state">
              {searching ? (
                <>
                  <Loader2 className="im-spin" aria-hidden="true" />
                  <span>正在搜索会话…</span>
                </>
              ) : (
                <p>没有找到匹配的会话</p>
              )}
            </div>
          )}
        </div>

        <div className="im-fwd-compose">
          <div className="im-fwd-preview-box" title={previewText}>
            <Forward aria-hidden="true" />
            <span className="im-fwd-preview-txt">{previewText}</span>
          </div>
          <textarea
            className="im-fwd-comment"
            rows={2}
            value={comment}
            placeholder="给对方留言（可选，最多 1000 字）"
            aria-label="转发附言"
            data-testid="im-forward-comment"
            disabled={submitting || resultState?.kind === 'uncertain'}
            onChange={(e) => setComment(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) return;
              if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                e.preventDefault();
                void handleConfirm();
              }
            }}
          />
          {commentLen > 800 ? (
            <div className={`im-fwd-char-note${commentTooLong ? ' is-over' : ''}`}>
              {commentLen} / {IM_FORWARD_COMMENT_MAX_CHARS}
            </div>
          ) : null}
          {resultState ? (
            <div
              className={`im-write-feedback is-${resultState.kind}`}
              role="alert"
              data-testid={`im-forward-feedback-${resultState.kind}`}
            >
              <AlertTriangle aria-hidden="true" />
              <span>{resultState.text}</span>
            </div>
          ) : null}
        </div>

        <footer className="im-fwd-foot-bar">
          <button
            type="button"
            className="im-dlg-cancel"
            disabled={submitting}
            onClick={onClose}
          >
            {resultState?.kind === 'uncertain' ? '关闭' : '取消'}
          </button>
          {resultState?.kind !== 'uncertain' ? (
            <button
              type="button"
              className="im-send-btn"
              disabled={submitting || picked.length === 0 || commentTooLong}
              data-testid="im-forward-submit"
              onClick={() => void handleConfirm()}
            >
              {submitting ? <Loader2 className="im-spin" aria-hidden="true" /> : <Send aria-hidden="true" />}
              <span>{submitting ? '正在转发…' : picked.length > 1 ? `发送 (${picked.length})` : '发送'}</span>
            </button>
          ) : null}
        </footer>
      </div>
    </div>
  );
};

/** 撤回自己发出的消息：轻确认弹窗 + uncertain 警示态（绝不自动重试） */
export const ImRecallConfirmModal: React.FC<{
  message: ImMessage;
  openUrl: string | null;
  openExternalLabel: string;
  onConfirm: () => Promise<{ ok: boolean; uncertain: boolean; errorText: string; errorCode: string }>;
  onRefresh: () => void;
  onClose: () => void;
}> = ({ message, openUrl, openExternalLabel, onConfirm, onRefresh, onClose }) => {
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [feedback, setFeedback] = useState<{ kind: 'error' | 'uncertain'; text: string } | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !submitting) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, submitting]);

  const snippet: string = (
    message.text
    || message.card?.header?.title
    || message.summaryCard?.title
    || message.attachments[0]?.summary
    || '这条消息'
  ).slice(0, 80);

  const runRecall = async (): Promise<void> => {
    if (submitting || feedback?.kind === 'uncertain') return;
    setSubmitting(true);
    setFeedback(null);
    const res = await onConfirm();
    setSubmitting(false);
    if (res.ok) {
      onClose();
      return;
    }
    if (res.uncertain) {
      setFeedback({
        kind: 'uncertain',
        text: res.errorText || '撤回结果不确定，请去原会话核对后再操作',
      });
      return;
    }
    setFeedback({
      kind: 'error',
      text: res.errorText || '消息未能撤回',
    });
  };

  return (
    <div
      className="im-modal-scrim"
      data-testid="im-recall-scrim"
      onClick={submitting ? undefined : onClose}
    >
      <div
        className="im-confirm-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="撤回消息确认"
        data-testid="im-recall-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 className="im-confirm-title">撤回这条消息？</h3>
        <p className="im-confirm-desc">撤回后对方将无法查看原消息内容。</p>
        <div className="im-confirm-quote">{snippet}</div>

        {feedback ? (
          <div
            className={`im-write-feedback is-${feedback.kind}`}
            role="alert"
            data-testid={`im-recall-feedback-${feedback.kind}`}
          >
            <AlertTriangle aria-hidden="true" />
            <span>{feedback.text}</span>
          </div>
        ) : null}

        <div className="im-confirm-acts">
          {feedback?.kind === 'uncertain' ? (
            <>
              {openUrl ? (
                <a
                  href={openUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="im-dlg-cancel"
                >
                  {openExternalLabel}
                </a>
              ) : null}
              <button
                type="button"
                className="im-dlg-cancel"
                onClick={() => {
                  onRefresh();
                  onClose();
                }}
              >
                刷新核对
              </button>
              <button type="button" className="im-send-btn" onClick={onClose}>
                我知道了
              </button>
            </>
          ) : (
            <>
              <button type="button" className="im-dlg-cancel" disabled={submitting} onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="im-danger-btn"
                disabled={submitting}
                data-testid="im-recall-confirm-btn"
                onClick={() => void runRecall()}
              >
                {submitting ? '正在撤回…' : '撤回消息'}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
