/**
 * 群公告条、群成员抽屉、头像资料卡与左栏会话右键菜单（严格按插件能力位渐进开启）：
 * - ImAnnouncementBar：位于顶栏与消息流之间的流内可折叠条（不浮动遮挡消息），文档型公告仅提供外跳按钮，绝不静默预读旧文档；
 * - ImMembersDrawer：右侧抽屉（桌面并排 / 中屏覆盖 / 手机全屏），真人与机器人分组展示、标出群主、按需懒拉可见头像、点行看资料卡；
 * - ImUserProfilePopover：点击头像/成员打开非模态资料卡（部门、职位、签名、状态与一键发消息，手机端贴底抽屉）；
 * - ImChatContextMenu：整列表共用单个左栏右键菜单，仅放开置顶（im_set_pin）与免打扰（im_set_mute），严禁标未读。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  ArrowLeft,
  Bell,
  BellOff,
  Bot,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Loader2,
  Megaphone,
  MessageSquare,
  Pin,
  PinOff,
  RefreshCw,
  Search,
  UserRound,
  Users,
  X,
} from 'lucide-react';
import { shortWhen } from './format';
import { IM_BLOB_PRIO, useImImageBlob } from './imMediaBlob';
import { cleanImPreviewText } from './imTextClean';
import {
  avatarToneIndex,
  IM_MEMBER_VISIBLE_AVATARS,
  imChatMemory,
  type ImChatAnnouncement,
  type ImChatSummary,
  type ImMember,
  type ImUserProfile,
} from './imChat';

const NOOP_SUB = (): (() => void) => () => undefined;

/** 轻头像（共用全局 6 并发 /api/images 队列，供成员抽屉与资料卡使用） */
const PeopleAvatar: React.FC<{
  scope: string;
  avatarKey?: string;
  fallback: string;
  tone: number;
  size?: 'sm' | 'lg';
}> = React.memo(function PeopleAvatar({ scope, avatarKey, fallback, tone, size = 'sm' }) {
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

function formatAnnouncementTime(ts?: number | string): string {
  if (typeof ts === 'number' && ts > 0) {
    return shortWhen(ts > 1e12 ? Math.floor(ts / 1000) : ts);
  }
  if (typeof ts === 'string' && ts.trim()) {
    const parsed = Date.parse(ts);
    if (Number.isFinite(parsed)) return shortWhen(Math.floor(parsed / 1000));
    return ts.trim();
  }
  return '';
}

/** 可折叠群公告条（位于头栏下方正常文档流中，默认单行折叠不占高度，展开查看完整文字与文档外链） */
export const ImAnnouncementBar: React.FC<{
  announcement: ImChatAnnouncement;
  onDismiss: () => void;
}> = ({ announcement, onDismiss }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  const previewText: string = cleanImPreviewText(announcement.text || '') || (announcement.url ? '查看群公告文档' : '');
  const timeText: string = formatAnnouncementTime(announcement.updatedAt);

  if (!previewText && !announcement.url) return null;

  return (
    <div
      className={`im-ann-bar${expanded ? ' is-expanded' : ''}`}
      role="region"
      aria-label="群公告"
      data-testid="im-announcement-bar"
    >
      <div className="im-ann-row">
        <button
          type="button"
          className="im-ann-main"
          aria-expanded={expanded}
          data-testid="im-announcement-toggle"
          onClick={() => setExpanded((v) => !v)}
        >
          <span className="im-ann-ic" aria-hidden="true">
            <Megaphone />
          </span>
          <span className="im-ann-lbl short">群公告</span>
          <span className="im-ann-preview">{expanded ? '' : previewText}</span>
          {expanded ? <ChevronUp className="im-ann-chev" aria-hidden="true" /> : <ChevronDown className="im-ann-chev" aria-hidden="true" />}
        </button>
        {announcement.url && !expanded ? (
          <a
            href={announcement.url}
            target="_blank"
            rel="noopener noreferrer"
            className="im-ann-ext short"
            data-testid="im-announcement-ext"
            onClick={(e) => e.stopPropagation()}
          >
            <span>打开文档</span>
            <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        <button
          type="button"
          className="im-ann-close"
          aria-label="暂时收起群公告条"
          title="暂时收起"
          onClick={onDismiss}
        >
          <X aria-hidden="true" />
        </button>
      </div>

      {expanded ? (
        <div className="im-ann-body" data-testid="im-announcement-body">
          {announcement.text ? <div className="im-ann-text">{announcement.text}</div> : null}
          <div className="im-ann-foot">
            <span className="im-ann-meta">
              {[announcement.updaterName ? `${announcement.updaterName} 更新` : '', timeText].filter(Boolean).join(' · ') || '群公告'}
            </span>
            {announcement.url ? (
              <a
                href={announcement.url}
                target="_blank"
                rel="noopener noreferrer"
                className="im-ann-ext short"
                data-testid="im-announcement-ext-full"
              >
                <span>在原应用查看完整公告</span>
                <ExternalLink aria-hidden="true" />
              </a>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
};

/** 群成员右侧抽屉：真人与机器人分组展示、群主标、搜索与按需头像加载，点行看资料卡 */
export const ImMembersDrawer: React.FC<{
  chatTitle: string;
  cacheScope: string;
  desktop: boolean;
  singlePane: boolean;
  drawerOverlay: boolean;
  members: readonly ImMember[];
  total?: number;
  humanCount?: number;
  botCount?: number;
  ownerId?: string;
  loading: boolean;
  truncated: boolean;
  truncatedNotice: string;
  onRefresh: () => void;
  onRequestAvatars: (keys: readonly string[], opts?: { priority?: boolean }) => void;
  onPickMember: (member: ImMember, anchorEl: HTMLElement) => void;
  onClose: () => void;
}> = ({
  chatTitle,
  cacheScope,
  desktop,
  singlePane,
  drawerOverlay,
  members,
  total,
  humanCount,
  botCount,
  ownerId,
  loading,
  truncated,
  truncatedNotice,
  onRefresh,
  onRequestAvatars,
  onPickMember,
  onClose,
}) => {
  const [query, setQuery] = useState<string>('');
  const [showBots, setShowBots] = useState<boolean>(true);
  const inputRef = useRef<HTMLInputElement>(null);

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

  const kw: string = query.trim().toLowerCase();
  const { humans, bots } = useMemo(() => {
    const h: ImMember[] = [];
    const b: ImMember[] = [];
    for (const m of members) {
      if (m.isAll) continue;
      if (kw) {
        const hay = `${m.name} ${m.alias ?? ''} ${m.subtitle ?? ''}`.toLowerCase();
        if (!hay.includes(kw)) continue;
      }
      if (m.kind === 'bot') b.push(m);
      else h.push(m);
    }
    if (ownerId) {
      h.sort((a, c) => (a.id === ownerId ? -1 : c.id === ownerId ? 1 : 0));
    }
    return { humans: h, bots: b };
  }, [kw, members, ownerId]);

  // 仅按需请求前两屏成员头像，避免大群头像风暴
  useEffect(() => {
    const keys: string[] = [];
    const seen = new Set<string>();
    const cap = IM_MEMBER_VISIBLE_AVATARS * 2;
    for (const m of [...humans.slice(0, cap), ...bots.slice(0, 8)]) {
      if (!m.avatarKey || seen.has(m.avatarKey)) continue;
      seen.add(m.avatarKey);
      keys.push(m.avatarKey);
    }
    if (keys.length) onRequestAvatars(keys, { priority: true });
  }, [bots, humans, onRequestAvatars]);

  const displayTotal: number = total ?? members.length;

  return (
    <aside
      className={`im-topic-drawer im-members-drawer${singlePane ? ' is-full' : drawerOverlay ? ' is-overlay' : ''}`}
      aria-label="群成员列表"
      data-testid="im-members-drawer"
    >
      <header className="im-drawer-hdr">
        <div className="im-drawer-hdr-l">
          {singlePane ? (
            <button
              type="button"
              className={desktop ? 'im-ico-btn' : 'im-m-ico'}
              aria-label="返回会话"
              data-testid="im-members-back"
              onClick={onClose}
            >
              <ArrowLeft aria-hidden="true" />
            </button>
          ) : null}
          <h3 className="im-drawer-title">群成员</h3>
          {displayTotal > 0 ? <span className="im-drawer-sub short">{displayTotal} 人</span> : null}
        </div>
        <div className="im-drawer-hdr-r">
          <button
            type="button"
            className={desktop ? 'im-ico-btn' : 'im-m-ico'}
            aria-label="刷新群成员"
            title="刷新群成员"
            disabled={loading}
            onClick={onRefresh}
          >
            <RefreshCw className={loading ? 'im-spin' : undefined} aria-hidden="true" />
          </button>
          {!singlePane ? (
            <button
              type="button"
              className="im-ico-btn"
              aria-label="关闭群成员抽屉"
              data-testid="im-members-close"
              onClick={onClose}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </header>

      <div className="im-chat-search-bar">
        <div className="im-search-box">
          <Search className="im-search-ic" aria-hidden="true" />
          <input
            ref={inputRef}
            type="search"
            className="im-search-input"
            value={query}
            placeholder={`筛选「${chatTitle}」成员…`}
            aria-label="筛选群成员"
            data-testid="im-members-search"
            onChange={(e) => setQuery(e.target.value)}
          />
          {query ? (
            <button type="button" className="im-search-clear" aria-label="清空筛选" onClick={() => setQuery('')}>
              <X aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      <div className="im-members-body" data-testid="im-members-list">
        {loading && members.length === 0 ? (
          <div className="im-mf-state" role="status">
            <Loader2 className="im-spin" aria-hidden="true" />
            <span>正在加载群成员…</span>
          </div>
        ) : humans.length === 0 && bots.length === 0 ? (
          <div className="im-chat-search-empty">
            <Users aria-hidden="true" />
            <p>{kw ? `没找到叫“${query.trim()}”的成员` : '还没有可展示的群成员'}</p>
          </div>
        ) : (
          <>
            <div className="im-sec-label">
              <span>成员</span>
              <span className="im-sec-cnt short">{kw ? humans.length : (humanCount ?? humans.length)}</span>
            </div>
            {humans.map((m) => {
              const isOwner = Boolean(ownerId && m.id === ownerId);
              return (
                <button
                  key={m.id}
                  type="button"
                  className="im-member-row"
                  data-testid={`im-member-row-${m.id}`}
                  onClick={(e) => onPickMember(m, e.currentTarget)}
                >
                  <PeopleAvatar
                    scope={cacheScope}
                    avatarKey={m.avatarKey}
                    fallback={Array.from(m.name || '?')[0] ?? '?'}
                    tone={avatarToneIndex(m.id || m.name)}
                  />
                  <div className="im-member-meta">
                    <div className="im-member-top">
                      <span className="im-member-name">{m.name}</span>
                      {isOwner ? <span className="im-mini-tag is-accent short" data-testid="im-owner-chip">群主</span> : null}
                    </div>
                    {m.subtitle || m.alias ? (
                      <span className="im-member-sub">{m.subtitle || m.alias}</span>
                    ) : null}
                  </div>
                </button>
              );
            })}

            {bots.length > 0 ? (
              <>
                <button
                  type="button"
                  className="im-member-sec-toggle"
                  aria-expanded={showBots}
                  onClick={() => setShowBots((v) => !v)}
                >
                  <span className="im-member-sec-l">
                    <Bot aria-hidden="true" />
                    <span>机器人</span>
                  </span>
                  <span className="im-sec-cnt short">{kw ? bots.length : (botCount ?? bots.length)}</span>
                </button>
                {showBots
                  ? bots.map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        className="im-member-row"
                        data-testid={`im-member-row-${m.id}`}
                        onClick={(e) => onPickMember(m, e.currentTarget)}
                      >
                        <PeopleAvatar
                          scope={cacheScope}
                          avatarKey={m.avatarKey}
                          fallback={Array.from(m.name || '?')[0] ?? '?'}
                          tone={avatarToneIndex(m.id || m.name)}
                        />
                        <div className="im-member-meta">
                          <div className="im-member-top">
                            <span className="im-member-name">{m.name}</span>
                            <span className="im-mini-tag short">机器人</span>
                          </div>
                          {m.subtitle ? <span className="im-member-sub">{m.subtitle}</span> : null}
                        </div>
                      </button>
                    ))
                  : null}
              </>
            ) : null}

            {truncated ? (
              <p className="im-index-note">{truncatedNotice || '群人数较多，已展示前一批成员，可输入关键词筛选'}</p>
            ) : null}
          </>
        )}
      </div>
    </aside>
  );
};

export interface ImProfileTarget {
  userId: string;
  name: string;
  avatarKey?: string;
  isBot?: boolean;
  isSelf?: boolean;
  anchorRect?: { left: number; top: number; right: number; bottom: number };
}

/** 头像资料卡浮层（桌面随锚点贴边防出屏，手机切为底部抽屉；按 user_profile 能力位补拉部门/职位/签名） */
export const ImUserProfilePopover: React.FC<{
  target: ImProfileTarget;
  chatId?: string;
  cacheScope: string;
  singlePane: boolean;
  canUserProfile: boolean;
  canOpenDm: boolean;
  fetchProfile: (userId: string, chatId?: string) => Promise<{ profile: ImUserProfile | null; error: string }>;
  onOpenDm: (target: { userId: string; name: string; avatarKey?: string; isBot?: boolean }) => void;
  onClose: () => void;
}> = ({
  target,
  chatId,
  cacheScope,
  singlePane,
  canUserProfile,
  canOpenDm,
  fetchProfile,
  onOpenDm,
  onClose,
}) => {
  const [profile, setProfile] = useState<ImUserProfile | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(canUserProfile && target.userId));
  const [errorText, setErrorText] = useState<string>('');
  const [nonce, setNonce] = useState<number>(0);

  useEffect(() => {
    if (!canUserProfile || !target.userId) {
      setLoading(false);
      return undefined;
    }
    let live = true;
    setLoading(true);
    setErrorText('');
    void fetchProfile(target.userId, chatId).then((res) => {
      if (!live) return;
      setLoading(false);
      if (res.profile) setProfile(res.profile);
      else if (res.error) setErrorText(res.error);
    });
    return () => {
      live = false;
    };
  }, [canUserProfile, chatId, fetchProfile, nonce, target.userId]);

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

  const cardStyle: React.CSSProperties | undefined = useMemo(() => {
    if (singlePane || !target.anchorRect || typeof window === 'undefined') return undefined;
    const cardW = 308;
    const cardH = 340;
    const margin = 12;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left = target.anchorRect.right + 10;
    if (left + cardW > vw - margin) {
      left = Math.max(margin, target.anchorRect.left - cardW - 10);
    }
    const top = Math.max(margin, Math.min(vh - cardH - margin, target.anchorRect.top));
    return { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` };
  }, [singlePane, target.anchorRect]);

  const shownName: string = profile?.name || target.name || '成员';
  const shownAvatarKey: string = profile?.avatarKey || target.avatarKey || '';
  const isBot: boolean = Boolean(profile?.isBot ?? target.isBot);
  const allowDm: boolean = Boolean(canOpenDm && target.userId && !target.isSelf && profile?.canDm !== false);

  return (
    <div
      className={`im-modal-scrim${singlePane ? ' is-sheet' : ' is-clear-scrim'}`}
      data-testid="im-profile-scrim"
      onClick={onClose}
    >
      <div
        className={`im-profile-card${singlePane ? ' is-sheet' : ''}`}
        style={cardStyle}
        role="dialog"
        aria-modal="true"
        aria-label={`${shownName} 的资料卡`}
        data-testid="im-profile-popover"
        onClick={(e) => e.stopPropagation()}
      >
        {singlePane ? <div className="im-sheet-handle" aria-hidden="true" /> : null}
        <div className="im-profile-banner">
          <button
            type="button"
            className="im-ico-btn im-profile-close"
            aria-label="关闭资料卡"
            data-testid="im-profile-close"
            onClick={onClose}
          >
            <X aria-hidden="true" />
          </button>
        </div>

        <div className="im-profile-head">
          <div className="im-profile-av-ring">
            <PeopleAvatar
              scope={cacheScope}
              avatarKey={shownAvatarKey}
              fallback={Array.from(shownName)[0] ?? '?'}
              tone={avatarToneIndex(target.userId || shownName)}
              size="lg"
            />
          </div>
          <div className="im-profile-title-row">
            <h3 className="im-profile-name">{shownName}</h3>
            {isBot ? <span className="im-mini-tag short">机器人</span> : null}
          </div>
          {profile?.enName || profile?.alias ? (
            <p className="im-profile-en">{[profile.enName, profile.alias].filter(Boolean).join(' · ')}</p>
          ) : null}
          {profile?.statusText ? <p className="im-profile-status">{profile.statusText}</p> : null}
        </div>

        {allowDm ? (
          <div className="im-profile-acts">
            <button
              type="button"
              className="im-profile-dm-btn"
              data-testid="im-profile-dm-btn"
              onClick={() => {
                onClose();
                onOpenDm({
                  userId: target.userId,
                  name: shownName,
                  avatarKey: shownAvatarKey,
                  isBot,
                });
              }}
            >
              <MessageSquare aria-hidden="true" />
              <span>发消息</span>
            </button>
          </div>
        ) : null}

        <div className="im-profile-fields">
          {loading ? (
            <div className="im-profile-loading" role="status">
              <Loader2 className="im-spin" aria-hidden="true" />
              <span>正在读取成员资料…</span>
            </div>
          ) : errorText ? (
            <div className="im-profile-err" role="alert">
              <span>{errorText}</span>
              <button type="button" className="im-send-act" onClick={() => setNonce((n) => n + 1)}>
                <RefreshCw aria-hidden="true" />
                <span>重试</span>
              </button>
            </div>
          ) : (
            <>
              {profile?.department ? (
                <div className="im-profile-field">
                  <span className="im-profile-fk">部门</span>
                  <span className="im-profile-fv">{profile.department}</span>
                </div>
              ) : null}
              {profile?.jobTitle ? (
                <div className="im-profile-field">
                  <span className="im-profile-fk">职位</span>
                  <span className="im-profile-fv">{profile.jobTitle}</span>
                </div>
              ) : null}
              {profile?.signature ? (
                <div className="im-profile-field">
                  <span className="im-profile-fk">签名</span>
                  <span className="im-profile-fv">{profile.signature}</span>
                </div>
              ) : null}
              {!profile?.department && !profile?.jobTitle && !profile?.signature ? (
                <div className="im-profile-empty">
                  <UserRound aria-hidden="true" />
                  <span>{canUserProfile ? '没有更多公开资料' : '当前插件版本仅展示基础头像与名称'}</span>
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export interface ImChatContextMenuState {
  chat: ImChatSummary;
  isPinned: boolean;
  x: number;
  y: number;
}

/** 左栏会话共享右键菜单（仅暴露置顶与免打扰，严格按能力位控制，严禁标未读） */
export const ImChatContextMenu: React.FC<{
  state: ImChatContextMenuState;
  canPin: boolean;
  canMute: boolean;
  busy: boolean;
  onTogglePin: (chat: ImChatSummary, nextPinned: boolean) => void;
  onToggleMute: (chat: ImChatSummary, nextMuted: boolean) => void;
  onClose: () => void;
}> = ({ state, canPin, canMute, busy, onTogglePin, onToggleMute, onClose }) => {
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDown = (e: MouseEvent): void => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    const onBlur = (): void => onClose();
    document.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    window.addEventListener('blur', onBlur);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('blur', onBlur);
    };
  }, [onClose]);

  const posStyle: React.CSSProperties = useMemo(() => {
    const vw = typeof window !== 'undefined' ? window.innerWidth : 1280;
    const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
    const menuW = 176;
    const menuH = (canPin ? 40 : 0) + (canMute ? 40 : 0) + 12;
    const left = Math.max(8, Math.min(vw - menuW - 8, state.x));
    const top = Math.max(8, Math.min(vh - menuH - 8, state.y));
    return { left: `${Math.round(left)}px`, top: `${Math.round(top)}px` };
  }, [canMute, canPin, state.x, state.y]);

  if (!canPin && !canMute) return null;

  return (
    <div
      ref={menuRef}
      className="im-ctx-menu"
      style={posStyle}
      role="menu"
      aria-label={`${state.chat.title} 会话操作`}
      data-testid="im-chat-context-menu"
      onClick={(e) => e.stopPropagation()}
    >
      {canPin ? (
        <button
          type="button"
          role="menuitem"
          className="im-ctx-item"
          disabled={busy}
          data-testid="im-ctx-pin"
          onClick={() => {
            onClose();
            onTogglePin(state.chat, !state.isPinned);
          }}
        >
          {state.isPinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
          <span>{state.isPinned ? '取消置顶' : '置顶会话'}</span>
        </button>
      ) : null}
      {canMute ? (
        <button
          type="button"
          role="menuitem"
          className="im-ctx-item"
          disabled={busy}
          data-testid="im-ctx-mute"
          onClick={() => {
            onClose();
            onToggleMute(state.chat, !state.chat.muted);
          }}
        >
          {state.chat.muted ? <Bell aria-hidden="true" /> : <BellOff aria-hidden="true" />}
          <span>{state.chat.muted ? '关闭免打扰' : '开启免打扰'}</span>
        </button>
      ) : null}
    </div>
  );
};
