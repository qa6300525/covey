/**
 * 电脑话题页头的「⋯」（基于 Base UI Popover）：
 * - 话题主区（.a-center）变窄时容器查询收起部分次要操作，打开时实时列此刻被收起的那几项（headFold.ts）；
 * - 支持内嵌切换到「会话上下文」面板并返回菜单；
 * - 依托 Base UI Popover 统一管定位、焦点、Esc、外部点击、挂 .cv 与保活失活自动关闭。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, ExternalLink, Link2, MoreHorizontal, PanelRight, Pin, Share2, UserPlus } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { copyActionLink, topicHref } from './actions';
import { foldedIn, watchFolds, type HeadFold } from './headFold';
import { isLeftGroup } from './groups';
import { pinnedNow, usePinTopic } from './PinBits';
import { useTopicOverlayOps } from './sendOp';
import { SessionPanelBody, SessionRing } from './SessionChip';
import { healthView, type HealthView } from './sessionHealth';
import { nextMenuFocusIndex } from './splitLayout';

type View = 'menu' | 'session';

export const TopicHeadMore: React.FC<{
  t: SnapshotTopic;
  title: string;
  meta: string;
  drawerCount: string;
  canPin: boolean;
  canCopyLink: boolean;
  onOpenDrawer: () => void;
  onInvite?: () => void;
}> = ({ t, title, meta, drawerCount, canPin, canCopyLink, onOpenDrawer, onInvite }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [view, setView] = useState<View>('menu');
  const [folded, setFolded] = useState<ReadonlySet<HeadFold>>(() => new Set<HeadFold>());
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const pinTopic = usePinTopic();
  const overlayOps = useTopicOverlayOps(t.key);

  const close = useCallback((): void => {
    setOpen(false);
    setView('menu');
  }, []);

  useEffect(() => {
    close();
  }, [t.key, close]);

  useEffect(() => {
    if (!open) return undefined;
    return watchFolds(btn.current?.closest('.a-hmeta'), (next: ReadonlySet<HeadFold>) => {
      setFolded(next);
    });
  }, [open]);

  const onOpenChange = (next: boolean): void => {
    if (next) {
      setFolded(foldedIn(btn.current?.closest('.a-hmeta')));
      setView('menu');
    } else {
      setView('menu');
    }
    setOpen(next);
  };

  const onKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.nativeEvent.isComposing || view !== 'menu') return;
    const items: HTMLElement[] = Array.from(pop.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    const next: number | null = nextMenuFocusIndex(items.indexOf(document.activeElement as HTMLElement), items.length, e.key);
    if (next !== null) {
      e.preventDefault();
      items[next]?.focus();
    }
  };

  const sess: HealthView | null = open && folded.has('sess') ? healthView(t, Date.now()) : null;
  const isPinned: boolean = pinnedNow(t, overlayOps);
  const projKey: string = t.project_key ?? '';
  const chatUrl: string = t.chat?.open_url ?? '';
  const foldItems: React.ReactNode[] = [];
  if (folded.has('drawer')) {
    foldItems.push(
      <button
        key="drawer"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-drawer"
        onClick={() => {
          close();
          onOpenDrawer();
        }}
      >
        <PanelRight className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">进度与产物</span>
        {drawerCount ? <span className="sp-more-cnt short">{drawerCount}</span> : null}
      </button>,
    );
  }
  if (sess) {
    foldItems.push(
      <button key="sess" type="button" role="menuitem" className="wt-mi sp-more-item" data-testid="topic-head-more-session" onClick={() => setView('session')}>
        <SessionRing pct={sess.pct} tone={sess.tone} size={14} />
        <span className="sp-more-tx">会话上下文</span>
        <span className="sp-more-cnt short">{sess.short}</span>
      </button>,
    );
  }
  if (folded.has('pin') && canPin) {
    foldItems.push(
      <button
        key="pin"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-pin"
        onClick={() => {
          close();
          pinTopic(t, !isPinned);
        }}
      >
        <Pin className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">{isPinned ? '取消置顶' : '置顶'}</span>
      </button>,
    );
  }
  if (folded.has('proj') && projKey) {
    foldItems.push(
      <Link key="proj" role="menuitem" className="wt-mi sp-more-item" to={`/projects/${encodeURIComponent(projKey)}`} onClick={close}>
        <Share2 className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在专项里看</span>
      </Link>,
    );
  }
  if (folded.has('chat') && chatUrl) {
    foldItems.push(
      <a key="chat" role="menuitem" className="wt-mi sp-more-item" href={chatUrl} target="_blank" rel="noreferrer" onClick={close}>
        <ExternalLink className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在飞书打开</span>
      </a>,
    );
  }
  const hasTail: boolean = canCopyLink || Boolean(onInvite);

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <RouteCloseGuard open={open} onClose={close} />
      <PopoverTrigger
        render={
          <button
            ref={btn}
            type="button"
            className={`btn sm a-hmore${open ? ' on' : ''}`}
            aria-label="话题更多操作"
            title="更多操作"
            data-testid="topic-head-more"
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        }
      />
      <PopoverContent
        align="end"
        side="bottom"
        sideOffset={6}
        className={`wt-menu sp-more-pop a-hmore-pop p-1${view === 'session' ? ' is-session w-[376px]' : ' w-[248px]'}`}
        data-testid="topic-head-more-pop"
        aria-label="话题更多操作"
      >
        <div ref={pop} role={view === 'menu' ? 'menu' : 'region'} onKeyDown={onKey}>
          {view === 'session' ? (
            <div className="sp-more-session">
              <div className="sp-more-subhead">
                <button type="button" className="sp-more-back" onClick={() => setView('menu')} aria-label="返回更多操作">
                  <ArrowLeft className="sp-more-ic" aria-hidden="true" />
                  <span>会话上下文</span>
                </button>
              </div>
              <SessionPanelBody topic={t} onClose={close} />
            </div>
          ) : (
            <>
              <div className="a-hmore-head">
                <b>{t.number ? `T${t.number} ${title}` : title}</b>
                {meta ? <span>{meta}</span> : null}
                {isLeftGroup(t) ? <span>已退群，只能看和整理</span> : null}
              </div>
              {foldItems.length ? <div className="wt-msep" role="separator" /> : null}
              {foldItems}
              {hasTail ? <div className="wt-msep" role="separator" /> : null}
              {canCopyLink ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="topic-head-more-copy"
                  onClick={() => {
                    copyActionLink(topicHref(t.key));
                    close();
                  }}
                >
                  <Link2 className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">复制链接</span>
                </button>
              ) : null}
              {onInvite ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="topic-head-more-invite"
                  onClick={() => {
                    close();
                    onInvite();
                  }}
                >
                  <UserPlus className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">请人一起看</span>
                </button>
              ) : null}
            </>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
};
