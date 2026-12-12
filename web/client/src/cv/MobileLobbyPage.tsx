import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { Activity, CheckCheck, ChevronDown, ChevronRight, ExternalLink, LayoutGrid, Link2, MoreHorizontal, Pin, Plus, Search, Settings } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { putRoomRead } from '@client/src/api/workbench';
import { Fold } from '@/components/ui/motion';
import { activityHref, copyActionLink, openPhoneAction, useActionCaps } from './actions';
import { Sheet } from './m/Sheet';
import * as U from './unread';
import { shortWhen } from './format';
import { groupTo } from './groups';
import { buildMobileLobby, estimateLobbyRowHeight, LOBBY_FILTERS, partitionLobbyFeed, sameLobbyRow, type LobbyFeedItem, type LobbyFeedSection, type LobbyFilter, type LobbyPinnedItem } from './mobileLobby';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { pluginsSupported } from './plugins';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { ThemeToggle } from './ThemeToggle';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { Dot, useTick } from './ui';
import { topicPath } from './topicsList';
import {
  SIDEBAR_APPS_CAP,
  collectWorkbenchApps,
  orderWorkbenchApps,
  partitionWorkbenchApps,
  resolveAppBadge,
  useWorkbenchAppsPrefs,
  type WorkbenchAppItem,
} from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import './m/lobby-history.css';

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;
const LOBBY_ROW_GAP = 8;
const EARLIER_BAR_HEIGHT = 46;
const LAYER_HD_HEIGHT = 30;
const LAYER_HD_ERROR_HEIGHT = 40;
const feedItemKey = (item: LobbyFeedItem): string => item.key;

type LobbyAllEntry =
  | { kind: 'row'; key: string; item: LobbyFeedItem; errorCard?: boolean; layerKey?: LobbyFeedSection['key'] }
  | { kind: 'earlier-bar'; key: 'earlier-bar' }
  | { kind: 'layer-hd'; key: string; section: LobbyFeedSection };

const allEntryKey = (entry: LobbyAllEntry): string => entry.key;

/** 长按 500ms 唤起手机公共操作面板（与桌面右键菜单共享 cv/actions.ts） */
function useRowLongPress(onFire: (() => void) | null) {
  const timer = useRef<number>(0);
  const start = useRef<{ x: number; y: number } | null>(null);
  const fired = useRef<boolean>(false);
  const clear = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
    start.current = null;
  };
  return {
    onTouchStart: (e: React.TouchEvent): void => {
      if (!onFire) return;
      const t = e.touches[0];
      if (!t) return;
      fired.current = false;
      start.current = { x: t.clientX, y: t.clientY };
      timer.current = window.setTimeout(() => {
        timer.current = 0;
        fired.current = true;
        onFire();
      }, LONG_PRESS_MS);
    },
    onTouchMove: (e: React.TouchEvent): void => {
      const s = start.current;
      const t = e.touches[0];
      if (!s || !t) return;
      if (Math.abs(t.clientX - s.x) > LONG_PRESS_SLOP || Math.abs(t.clientY - s.y) > LONG_PRESS_SLOP) clear();
    },
    onTouchEnd: clear,
    onTouchCancel: clear,
    onClick: (e: React.MouseEvent): void => {
      if (fired.current) {
        fired.current = false;
        e.preventDefault();
      }
    },
  };
}

// 行都包 memo（sameLobbyRow）：大厅在保活池里藏起、露出（PaneActiveContext 变了）、外壳重画、快照刷新时，这一行没变就不跟着重画
const PinnedRow = React.memo(function PinnedRow({ item }: { item: LobbyPinnedItem }) {
  const press = useRowLongPress(() => openPhoneAction({ kind: 'topic', topic: item.topic }));
  const replaceWord: boolean = Boolean(item.deliveryPhase) && (item.tone === 'result' || item.tone === 'done');
  return (
    <Link
      to={item.to}
      className="m-pin-row"
      data-testid={`pin-row-${item.number ? `T${item.number}` : item.key}`}
      {...press}
    >
      {item.number ? <TopicBadge number={item.number} /> : null}
      <span className="m-pin-title">{item.title}</span>
      {item.deliveryPhase ? (
        <span
          className={`m-del-tag short tone-${item.deliveryPhaseTone ?? 'neutral'}${item.deliveryHeld ? ' is-held' : ''}${item.deliveryMeasured === false ? ' is-unmeasured' : ''}`}
          title={item.deliveryTip || undefined}
          aria-label={item.deliveryTip || item.deliveryPhase}
          data-testid="lobby-delivery-tag"
          data-held={item.deliveryHeld ? '1' : undefined}
          data-measured={item.deliveryMeasured === false ? '0' : undefined}
        >
          {item.deliveryPhase}
        </span>
      ) : null}
      {item.word && !replaceWord ? <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span> : null}
    </Link>
  );
}, sameLobbyRow);

const FeedRow = React.memo(function FeedRow({
  item,
  timeText,
  onActivityAction,
  rowProps,
  errorCard,
  layerKey,
}: {
  item: LobbyFeedItem;
  timeText: string;
  onActivityAction?: () => void;
  rowProps?: RowProps | null;
  errorCard?: boolean;
  layerKey?: LobbyFeedSection['key'];
}) {
  const openAction: (() => void) | null = item.kind === 'butler'
    ? () => openPhoneAction({ kind: 'butler' })
    : item.kind === 'activity' && onActivityAction
      ? onActivityAction
      : item.kind === 'project' && item.project
        ? () => openPhoneAction({ kind: 'project', project: item.project! })
        : item.kind === 'topic' && item.topic
          ? () => openPhoneAction({ kind: 'topic', topic: item.topic! })
          : null;
  const press = useRowLongPress(openAction);
  const cardClass = `m-feed-card${errorCard ? ' is-error-card' : ''}${item.deliveryHeld ? ' is-held-card' : ''}`;
  return (
    <div ref={rowProps?.ref} data-index={rowProps?.['data-index']} className={cardClass} data-lobby-layer={layerKey}>
      <Link
        to={item.to}
        className="m-feed-row"
        data-testid={`lobby-row-${item.kind === 'topic' && item.number ? `T${item.number}` : item.key}`}
        {...press}
      >
        {item.kind === 'activity' ? (
          <span className="m-av-activity-mark" aria-hidden="true">
            <Activity strokeWidth={1.8} />
          </span>
        ) : item.avatar ? (
          <span className="m-av-wrap">
            <RoleAvatar name={item.avatar} size={40} lazy />
          </span>
        ) : (
          <span className="m-av-topic-mark" aria-hidden="true">
            <Dot tone={item.tone} />
            {item.number ? <TopicBadge number={item.number} /> : null}
          </span>
        )}
        <div className="m-row-body">
          <div className="m-row-top">
            <div className="m-row-title">{item.name}</div>
            {timeText ? <span className="m-row-time short">{timeText}</span> : null}
          </div>
          <div className="m-row-sub">
            <span className="m-row-preview">{item.preview}</span>
            <span className="m-row-tail">
              {item.deliveryPhase ? (
                <span
                  className={`m-del-tag short tone-${item.deliveryPhaseTone ?? 'neutral'}${item.deliveryHeld ? ' is-held' : ''}${item.deliveryMeasured === false ? ' is-unmeasured' : ''}`}
                  title={item.deliveryTip || undefined}
                  aria-label={item.deliveryTip || item.deliveryPhase}
                  data-testid="lobby-delivery-tag"
                  data-held={item.deliveryHeld ? '1' : undefined}
                  data-measured={item.deliveryMeasured === false ? '0' : undefined}
                >
                  {item.deliveryPhase}
                </span>
              ) : null}
              {item.word && !(Boolean(item.deliveryPhase) && (item.tone === 'result' || item.tone === 'done')) ? (
                <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span>
              ) : null}
              {item.unread > 0 ? (
                <span
                  className={`m-unread short${item.unreadTone === 'muted' ? ' is-muted' : ''}`}
                  data-testid={item.kind === 'activity' ? 'lobby-activity-unread' : item.kind === 'butler' ? 'lobby-butler-unread' : undefined}
                  aria-label={`${item.unread} 条待看`}
                >
                  {item.unread > 99 ? '99+' : item.unread}
                </span>
              ) : null}
            </span>
          </div>
        </div>
      </Link>
      {openAction ? (
        <button
          type="button"
          className="m-row-more"
          aria-label={`${item.name} 更多操作`}
          onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
            e.preventDefault();
            e.stopPropagation();
            openAction();
          }}
        >
          <MoreHorizontal aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}, sameLobbyRow);

/** 手机「消息」大厅顶部横向「已装应用」胶囊条（样张 A：不动 U47 底部两标签；前 3 +「全部 N」贴底抽屉） */
const MobileAppsStrip: React.FC = () => {
  const ops = useSettings().data?.data?.ops;
  const supported: boolean = pluginsSupported(ops);
  const idx = usePluginsIndex(supported, 'ambient');
  const prefs = useWorkbenchAppsPrefs();
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);

  const ordered: WorkbenchAppItem[] = useMemo(() => {
    if (!supported) return [];
    return orderWorkbenchApps(collectWorkbenchApps(idx.data?.data), prefs.order);
  }, [supported, idx.data?.data, prefs.order]);

  const part = useMemo(
    () => partitionWorkbenchApps(ordered, '', false, SIDEBAR_APPS_CAP),
    [ordered],
  );

  if (!ordered.length) return null;

  const renderBadge = (app: WorkbenchAppItem): React.ReactNode => {
    const resolved = resolveAppBadge(app);
    if (resolved) {
      if (resolved.kind === 'count') {
        return <span className={`m-app-badge tone-${resolved.tone}`}>{resolved.text}</span>;
      }
      return <span className={`side-app-dot tone-${resolved.tone}`} aria-hidden="true" />;
    }
    if (app.attention) {
      return <span className="side-app-dot tone-wait" aria-hidden="true" />;
    }
    return null;
  };

  return (
    <>
      <div className="m-apps-bar" role="region" aria-label="已装应用" data-testid="mobile-apps-strip">
        <div className="m-apps-strip" data-hscroll="">
          {part.top.map((app: WorkbenchAppItem) => {
            if (app.template === 'external_link' && app.externalUrl) {
              return (
                <a
                  key={app.key}
                  href={app.externalUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="m-app-chip"
                  data-testid={`mobile-app-chip-${app.pluginId}-${app.entryId}`}
                >
                  <WorkbenchIcon name={app.icon} />
                  <span>{app.shortTitle}</span>
                  {renderBadge(app)}
                  <ExternalLink aria-hidden="true" />
                </a>
              );
            }
            return (
              <Link
                key={app.key}
                to={app.route}
                className="m-app-chip"
                data-testid={`mobile-app-chip-${app.pluginId}-${app.entryId}`}
              >
                <WorkbenchIcon name={app.icon} />
                <span>{app.shortTitle}</span>
                {renderBadge(app)}
              </Link>
            );
          })}
        </div>
        {part.hidden.length > 0 ? (
          <div className="m-apps-all-wrap">
            <button
              type="button"
              className="m-app-chip m-app-all-chip"
              aria-haspopup="dialog"
              aria-expanded={sheetOpen}
              data-testid="mobile-apps-all-btn"
              onClick={() => setSheetOpen(true)}
            >
              <LayoutGrid aria-hidden="true" />
              <span>全部 {ordered.length}</span>
              {part.bubbledBadge ? (
                <span
                  className={`side-apps-bubble tone-${part.bubbledBadge.tone}`}
                  title={part.bubbledBadge.summary}
                  aria-label={part.bubbledBadge.summary}
                />
              ) : null}
            </button>
          </div>
        ) : null}
      </div>

      <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title={`已装应用（${ordered.length}）`} className="m-apps-sheet">
        <div data-testid="mobile-apps-sheet">
          <div className="m-apps-sheet-hd">
            <Link
              to="/settings/plugins"
              className="m-apps-sheet-manage"
              onClick={() => setSheetOpen(false)}
            >
              管理插件
            </Link>
          </div>
          <div className="m-apps-grid">
            {ordered.map((app: WorkbenchAppItem) => {
              const b = renderBadge(app);
              if (app.template === 'external_link' && app.externalUrl) {
                return (
                  <a
                    key={app.key}
                    href={app.externalUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="m-app-tile"
                    onClick={() => setSheetOpen(false)}
                  >
                    <span className="m-app-tile-ico">
                      <WorkbenchIcon name={app.icon} />
                    </span>
                    <span className="m-app-tile-lbl">{app.shortTitle}</span>
                    {b ? <span className="m-app-tile-b">{b}</span> : null}
                  </a>
                );
              }
              return (
                <Link
                  key={app.key}
                  to={app.route}
                  className="m-app-tile"
                  onClick={() => setSheetOpen(false)}
                >
                  <span className="m-app-tile-ico">
                    <WorkbenchIcon name={app.icon} />
                  </span>
                  <span className="m-app-tile-lbl">{app.shortTitle}</span>
                  {b ? <span className="m-app-tile-b">{b}</span> : null}
                </Link>
              );
            })}
          </div>
        </div>
      </Sheet>
    </>
  );
};

/** 手机一级「消息」大厅（暖石纸感通底 + 发丝细分割线）：顶部状态与新建/搜索/设置、已装应用横条、5 档筛选（含专项直达）、去看板轻条、置顶去重区与全量会话流 */
const MobileLobbyPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const { data: settings } = useSettings();
  const caps = useActionCaps();
  const pend = usePending();
  const upMark: string = useUpgradeMark();
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();
  const [earlierOpen, setEarlierOpen] = useState<boolean>(false);
  const [groupsOpen, setGroupsOpen] = useState<boolean>(false);
  const [pinnedOpen, setPinnedOpen] = useState<boolean>(false);
  const [activitySheetOpen, setActivitySheetOpen] = useState<boolean>(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const rawFilter: string = params.get('f') ?? 'all';
  const filter: LobbyFilter = LOBBY_FILTERS.some((f) => f.key === rawFilter) ? (rawFilter as LobbyFilter) : 'all';
  const setFilter = (next: LobbyFilter): void => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    const sp = new URLSearchParams(params);
    if (next === 'all') sp.delete('f');
    else sp.set('f', next);
    setParams(sp, { replace: true });
  };

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [filter]);

  const view = useMemo(
    () => (snap ? buildMobileLobby(snap, now, live, filter, undefined, tidy) : null),
    [snap, now, live, filter, tidy],
  );
  const openActivitySheet = useCallback((): void => setActivitySheetOpen(true), []);
  const renderFeedRow = useCallback(
    (item: LobbyFeedItem, _i: number, p: RowProps | null): React.ReactNode => (
      <FeedRow
        item={item}
        timeText={item.at ? shortWhen(item.at, now) : ''}
        onActivityAction={item.kind === 'activity' ? openActivitySheet : undefined}
        rowProps={p}
      />
    ),
    [now, openActivitySheet],
  );

  const headFeed: LobbyFeedItem[] = useMemo(
    () => (view && filter === 'all' ? view.feed.filter((item: LobbyFeedItem) => item.kind !== 'topic') : []),
    [view, filter],
  );
  const topicFeed: LobbyFeedItem[] = useMemo(
    () => (view && filter === 'all' ? view.feed.filter((item: LobbyFeedItem) => item.kind === 'topic') : []),
    [view, filter],
  );
  const allEntries: LobbyAllEntry[] = useMemo(() => {
    if (!view || filter === 'projects') return [];
    if (filter === 'all') {
      const list: LobbyAllEntry[] = [];
      for (const item of headFeed) list.push({ kind: 'row', key: item.key, item });
      if (view.earlierProjects.length > 0) {
        list.push({ kind: 'earlier-bar', key: 'earlier-bar' });
        if (earlierOpen) {
          for (const item of view.earlierProjects) list.push({ kind: 'row', key: `earlier:${item.key}`, item });
        }
      }
      for (const item of topicFeed) list.push({ kind: 'row', key: item.key, item });
      return list;
    }
    if (filter === 'waiting' || filter === 'result') {
      const sections: LobbyFeedSection[] = partitionLobbyFeed(view.feed, filter);
      if (sections.length === 0) {
        return view.feed.map((item: LobbyFeedItem): LobbyAllEntry => ({ kind: 'row', key: item.key, item }));
      }
      const list: LobbyAllEntry[] = [];
      for (const sec of sections) {
        list.push({ kind: 'layer-hd', key: `hd:${sec.key}`, section: sec });
        const isErr: boolean = sec.key === 'error';
        for (const item of sec.items) {
          list.push({ kind: 'row', key: item.key, item, errorCard: isErr, layerKey: sec.key });
        }
      }
      return list;
    }
    return view.feed.map((item: LobbyFeedItem): LobbyAllEntry => ({ kind: 'row', key: item.key, item }));
  }, [view, filter, headFeed, topicFeed, earlierOpen]);

  const estimateFeedRow = useCallback(
    (item: LobbyFeedItem): number => estimateLobbyRowHeight(item, now),
    [now],
  );
  const estimateAllEntry = useCallback(
    (entry: LobbyAllEntry): number => (
      entry.kind === 'earlier-bar'
        ? EARLIER_BAR_HEIGHT
        : entry.kind === 'layer-hd'
          ? (entry.section.tone === 'error' ? LAYER_HD_ERROR_HEIGHT : LAYER_HD_HEIGHT)
          : estimateLobbyRowHeight(entry.item, now)
    ),
    [now],
  );
  const earlierCount: number = view?.earlierProjects.length ?? 0;
  const renderAllEntry = useCallback(
    (entry: LobbyAllEntry, _i: number, p: RowProps | null): React.ReactNode => {
      if (entry.kind === 'earlier-bar') {
        return (
          <div ref={p?.ref} data-index={p?.['data-index']} className="m-proj-hist" data-testid="lobby-earlier-projects">
            <div className="m-proj-hist-bar">
              <button
                type="button"
                className="m-proj-hist-btn"
                aria-expanded={earlierOpen}
                data-testid="lobby-toggle-earlier"
                onClick={() => setEarlierOpen((v: boolean) => !v)}
              >
                {earlierOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                <span>历史专项</span>
                <span className="m-proj-hist-n short">{earlierCount}</span>
              </button>
              <Link to="/projects" className="m-proj-all-link short" data-testid="lobby-all-projects-link">
                全部专项
                <ChevronRight aria-hidden="true" />
              </Link>
            </div>
          </div>
        );
      }
      if (entry.kind === 'layer-hd') {
        const sec = entry.section;
        return (
          <div
            ref={p?.ref}
            data-index={p?.['data-index']}
            className={`m-layer-hd m-layer-hd-entry tone-${sec.tone}`}
            data-testid={`lobby-sec-${sec.key}`}
          >
            <span className="m-layer-dot" aria-hidden="true" />
            <span className="m-layer-lbl">{sec.label}</span>
            <span className="m-layer-cnt short">{sec.items.length}</span>
            {sec.heldCount > 0 ? (
              <span className="m-del-tag short tone-err is-held" data-testid="lobby-held-cnt">
                {sec.heldCount} 项停住
              </span>
            ) : (
              <span className="m-layer-hint">{sec.hint}</span>
            )}
          </div>
        );
      }
      return (
        <FeedRow
          item={entry.item}
          timeText={entry.item.at ? shortWhen(entry.item.at, now) : ''}
          onActivityAction={entry.item.kind === 'activity' ? openActivitySheet : undefined}
          rowProps={p}
          errorCard={entry.errorCard}
          layerKey={entry.layerKey}
        />
      );
    },
    [earlierOpen, earlierCount, now, openActivitySheet],
  );

  // 桌面访问 /lobby 直接回到主工作台看板
  if (desktop) return <Navigate to="/" replace />;
  if (!view) return null;

  const { counts, filterCounts, pinned, feed, earlierProjects, groups } = view;
  const showNew: boolean = settings?.data ? caps.canLaunch : true;
  const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
  const settingsAria: string = hasSettingsDot
    ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
    : '设置';

  const headerSub: string = counts.actTotal || counts.runningCount
    ? `${counts.actTotal} 要处理 · ${counts.runningCount} 在做`
    : counts.unreadResults
      ? `${counts.unreadResults} 个有结果`
      : '暂无待处理';

  const noticeParts: string[] = [];
  if (counts.waitingCount > 0) noticeParts.push(`${counts.waitingCount} 件待拍板`);
  if (counts.stoppedAndStuckCount > 0) noticeParts.push(`${counts.stoppedAndStuckCount} 件报错停住`);
  const noticeErrorOnly: boolean = counts.waitingCount === 0 && counts.stoppedAndStuckCount > 0;

  const filterCount = (k: LobbyFilter): number => {
    if (k === 'projects') return filterCounts.projects;
    if (k === 'waiting') return filterCounts.waiting;
    if (k === 'running') return filterCounts.running;
    if (k === 'result') return filterCounts.result;
    return 0;
  };

  return (
    <div className="m-lobby-page" data-screen="mobile-lobby" data-testid="mobile-lobby">
      <header className="m-hdr">
        <div className="m-hdr-left">
          <h1 className="m-hdr-title">消息</h1>
          <span className="m-hdr-sub">{headerSub}</span>
        </div>
        <div className="m-hdr-right">
          <Link to="/search" className="m-ico-btn" aria-label="搜索" data-testid="mobile-lobby-search">
            <Search aria-hidden="true" />
          </Link>
          <ThemeToggle />
          {showNew ? (
            <Link to="/new" className="m-ico-btn" aria-label="新建话题" data-testid="mobile-new-topic">
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
          <Link to="/settings" className="m-ico-btn m-settings-btn" aria-label={settingsAria} data-testid="mobile-settings-btn">
            <Settings aria-hidden="true" />
            {hasSettingsDot ? (
              <span className="m-settings-dot" data-testid="mobile-settings-dot" aria-hidden="true">
                {pend.total > 0 ? (pend.total > 99 ? '99+' : pend.total) : ''}
              </span>
            ) : null}
          </Link>
        </div>
      </header>

      <MobileAppsStrip />

      <div className="m-filter-row" role="tablist" aria-label="消息筛选">
        {LOBBY_FILTERS.map((f) => {
          const n: number = filterCount(f.key);
          const on: boolean = filter === f.key;
          return (
            <button
              key={f.key}
              type="button"
              role="tab"
              aria-selected={on}
              className={`m-flt${on ? ' is-on' : ''}`}
              data-lobby-filter={f.key}
              onClick={() => setFilter(f.key)}
            >
              <span>{f.label}</span>
              {f.key !== 'all' && n > 0 ? <span className="m-flt-n short">{n}</span> : null}
            </button>
          );
        })}
      </div>

      <div ref={scrollRef} className="m-scroll m-scroll-with-tabs" data-testid="mobile-lobby-scroll">
        {filter === 'all' && counts.actTotal > 0 ? (
          <Link to="/" className={`m-lobby-notice${noticeErrorOnly ? ' is-error' : ''}`} data-testid="lobby-go-board">
            <span className="m-lobby-notice-txt">{noticeParts.join(' · ')}</span>
            <span className="m-lobby-notice-go short">
              去看板
              <ChevronRight aria-hidden="true" />
            </span>
          </Link>
        ) : null}

        {filter === 'all' && pinned.length > 0 ? (
          <>
            <section className="m-pinned-stack" aria-label="置顶" data-testid="lobby-pinned">
              <button
                type="button"
                className="m-sec-hd m-pin-toggle"
                aria-expanded={pinnedOpen || pinned.length <= 1}
                onClick={() => setPinnedOpen((v: boolean) => !v)}
              >
                <Pin aria-hidden="true" />
                <span>置顶</span>
                <span>{pinned.length}</span>
                {pinned.length > 1 ? (
                  <ChevronRight className={`m-pin-chev${pinnedOpen ? ' is-open' : ''}`} aria-hidden="true" />
                ) : null}
              </button>
              <Fold open={pinnedOpen || pinned.length <= 1}>
                <div className="m-pin-list">
                  {pinned.map((p: LobbyPinnedItem) => (
                    <PinnedRow key={p.key} item={p} />
                  ))}
                </div>
              </Fold>
            </section>
            <div className="m-band-sep" aria-hidden="true" />
          </>
        ) : null}

        {filter === 'projects' ? (
          <>
            <div className="m-proj-tab-head" data-testid="lobby-projects-head">
              <span className="m-proj-tab-sum">
                {feed.length > 0 ? `活跃 ${feed.length} 个` : '当前没有活跃专项'}
                {earlierProjects.length > 0 ? ` · 历史 ${earlierProjects.length} 个` : ''}
              </span>
              <Link to="/projects" className="m-proj-all-link short" data-testid="lobby-all-projects-link">
                专项一览
                <ChevronRight aria-hidden="true" />
              </Link>
            </div>
            <section className="m-feed" aria-label="专项列表" data-testid="lobby-feed">
              {feed.length > 0 ? (
                <>
                  <div className="m-sec-hd">
                    <span>活跃专项</span>
                    <span>{feed.length}</span>
                  </div>
                  <VirtualRows
                    items={feed}
                    scroller={scrollRef}
                    estimate={estimateFeedRow}
                    keyOf={feedItemKey}
                    gap={LOBBY_ROW_GAP}
                    className="m-feed-virt"
                    min={30}
                    overscan={6}
                    row={renderFeedRow}
                  />
                </>
              ) : null}
              {earlierProjects.length > 0 ? (
                <section className="m-proj-hist m-proj-hist-open" aria-label="历史专项" data-testid="lobby-earlier-projects">
                  <div className="m-sec-hd">
                    <span>历史专项</span>
                    <span>{earlierProjects.length}</span>
                  </div>
                  <VirtualRows
                    items={earlierProjects}
                    scroller={scrollRef}
                    estimate={estimateFeedRow}
                    keyOf={feedItemKey}
                    gap={LOBBY_ROW_GAP}
                    className="m-feed-virt"
                    min={30}
                    overscan={6}
                    row={renderFeedRow}
                  />
                </section>
              ) : null}
              {feed.length === 0 && earlierProjects.length === 0 ? (
                <div className="m-lobby-empty">
                  <b>还没有专项</b>
                  <span>向管家交代长期任务会自动建立专项，也可去专项一览整理现有话题。</span>
                </div>
              ) : null}
            </section>
          </>
        ) : (
          <section className="m-feed" aria-label="会话列表" data-testid="lobby-feed">
            {allEntries.length > 0 ? (
              <VirtualRows
                items={allEntries}
                scroller={scrollRef}
                estimate={estimateAllEntry}
                keyOf={allEntryKey}
                gap={LOBBY_ROW_GAP}
                className="m-feed-virt"
                min={20}
                overscan={6}
                row={renderAllEntry}
              />
            ) : filter === 'all' ? (
              <div className="m-lobby-empty">
                <b>还没有会话</b>
                <span>点右上角「+」新建话题，或在飞书里给 Covey 发一句话。</span>
              </div>
            ) : (
              <div className="m-lobby-empty">
                <b>当前筛选下没有会话</b>
                <span>切回「全部」可查看所有会话。</span>
              </div>
            )}
          </section>
        )}

        {filter === 'all' && groups.length > 0 ? (
          <section className="m-fold-sec" aria-label="群聊" data-testid="lobby-groups">
            <button
              type="button"
              className="m-fold-hd"
              aria-expanded={groupsOpen}
              data-testid="lobby-toggle-groups"
              onClick={() => setGroupsOpen((v: boolean) => !v)}
            >
              <span>群聊（{groups.length}）</span>
              {groupsOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            </button>
            {groupsOpen ? (
              <div className="m-feed">
                {groups.map((g) => (
                  <Link key={g.key} to={groupTo(g.key)} className="m-pin-row">
                    <span className="m-tcode short">#</span>
                    <span className="m-pin-title">{g.name}</span>
                    <span className="m-row-time short">{g.topics.length} 个话题</span>
                  </Link>
                ))}
              </div>
            ) : null}
          </section>
        ) : null}

        {filter === 'result' && counts.unreadResults > 0 ? (
          <div className="m-lobby-foot-link">
            <Link to={topicPath(counts.unread[0])} className="m-foot-go">打开最新有结果话题 ›</Link>
          </div>
        ) : null}
      </div>
      <Sheet open={activitySheetOpen} onClose={() => setActivitySheetOpen(false)} title="全部动态">
        <div className="tm-list">
          <Link to="/activity" className="tm-item" onClick={() => setActivitySheetOpen(false)}>
            <Activity aria-hidden="true" />
            <span className="tm-item-tx">
              <span>打开全部动态</span>
              <span className="tm-item-sub">按时间线查看管家、负责人与话题全部动态</span>
            </span>
          </Link>
          <button
            type="button"
            className="tm-item"
            data-testid="lobby-activity-mark-read"
            onClick={() => {
              const floorAt: number = U.maxSnapRoomAt(snap);
              setActivitySheetOpen(false);
              if (floorAt <= 0) return;
              const mark: U.ReadMark = { key: '', at: floorAt };
              U.saveRoomMark('activity', mark);
              U.applyOptimisticRoomRead(qc, 'activity', mark, 0);
              U.scheduleRoomReadSync('activity', mark, {
                immediate: true,
                send: putRoomRead,
                onSuccess: () => toast.success('已将全部动态标为已读'),
                onError: () => toast.error('同步已读状态失败，稍后将自动重试'),
              });
            }}
          >
            <CheckCheck aria-hidden="true" />
            <span className="tm-item-tx">
              <span>全部标已读</span>
              <span className="tm-item-sub">清空全部动态未读数并跨端同步</span>
            </span>
          </button>
          <button
            type="button"
            className="tm-item"
            onClick={() => {
              copyActionLink(activityHref());
              setActivitySheetOpen(false);
            }}
          >
            <Link2 aria-hidden="true" />
            <span className="tm-item-tx">
              <span>复制链接</span>
            </span>
          </button>
        </div>
      </Sheet>
    </div>
  );
};

export default MobileLobbyPage;
