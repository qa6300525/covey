/**
 * 分屏 36px 单行窗格头右侧「⋯」更多菜单：
 * - 话题格：页头主操作（去回答/去处理）、进度与产物抽屉、置顶/取消置顶、就地改名、在专项里看、在飞书打开、请人一起看、会话上下文详情、复制链接；
 * - 专项格：新话题、就地改名、更换负责人头像、负责人上下文详情、继续/收尾/停止（带二次确认与回执）、复制链接；
 * - 管家格：成员 @ 提及（按本窗格 paneId 隔离插入）、新建话题、会话上下文详情、复制链接；
 * - 看板格不显示「⋯」按钮，保持顶栏克制单行。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  ArrowLeft,
  ChevronRight,
  Columns2,
  ExternalLink,
  ImageIcon,
  Link2,
  Merge,
  MoreHorizontal,
  NotebookPen,
  PanelRight,
  Pencil,
  Pin,
  Play,
  Plus,
  RotateCcw,
  Rows2,
  Share2,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom';
import { useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { isOutsideTopic } from './groups';
import {
  activityHref,
  butlerActionFlags,
  butlerHref,
  copyActionLink,
  projectActionFlags,
  projectHref,
  topicActionFlags,
  topicHref,
  useActionCaps,
  type ActionCaps,
} from './actions';
import { candidates } from './collab';
import { TOPIC } from '@shared/collab';
import { MemberPickerBody } from './MemberMenu';
import { opWords } from './opWords';
import { usePaneId, usePaneNavigate, useTopicPaneActions } from './PaneContext';
import { pinnedNow, usePinTopic } from './PinBits';
import { anchorPop, type AnchorPopBox, type RectBox } from './popPlace';
import { openAvatarPicker } from './ProjectAvatarPicker';
import { isHalted, leadOf } from './projectData';
import { StopConfirm, useProjectOps, type ProjectKind, type ProjectOpsState } from './ProjectOps';
import { useTopicOverlayOps } from './sendOp';
import { SessionPanelBody, SessionRing } from './SessionChip';
import { healthView, type HealthView } from './sessionHealth';
import { nextMenuFocusIndex, paneMoreCapabilities, paneTargetPathname, type PaneSlot } from './splitLayout';
import { ProjectRenameInput, RenameInput } from './TitleEdit';
import { useTick } from './ui';
import { portalRoot } from './useFloatingPop';
import { parseDocKey } from './docRoute';
import { useArtifactMeta } from './docCache';
import { isNotesSupported } from './noteModel';
import { toggleGlobalNoteRail, useGlobalNoteRailState, useNoteStore } from './noteStore';

type PopView = 'menu' | 'rename' | 'members' | 'session';

const ProjectOpsSection: React.FC<{
  project: SnapshotProject;
  openRef: React.RefObject<boolean>;
}> = ({ project, openRef }) => {
  const o: ProjectOpsState = useProjectOps(project, false, false);
  if (isHalted(project)) return null;
  const hasAny: boolean = o.asking || (o.mayAgain && o.shown('again')) || (o.mayFinish && o.shown('finish')) || (o.mayStop && o.shown('stop')) || Boolean(o.said);
  if (!hasAny) return null;
  const run = async (k: ProjectKind): Promise<void> => {
    const r = await o.act(k);
    if (openRef.current) return;
    const line: string = opWords(r.phase, r.message);
    if (r.phase === 'done') toast.success(line);
    else if (r.phase === 'timeout') toast(line);
    else toast.error(line);
  };
  return (
    <>
      <div className="wt-msep" role="separator" />
      {o.asking ? (
        <div className="sp-more-confirm">
          <StopConfirm p={project} o={o} />
        </div>
      ) : (
        <>
          {o.mayAgain && o.shown('again') ? (
            <button type="button" role="menuitem" className="wt-mi sp-more-item" disabled={o.busy} onClick={() => void run('again')}>
              <Play className="sp-more-ic" aria-hidden="true" />
              <span className="sp-more-tx">继续专项</span>
            </button>
          ) : null}
          {o.mayFinish && o.shown('finish') ? (
            <button type="button" role="menuitem" className="wt-mi sp-more-item" disabled={o.busy} onClick={() => void run('finish')}>
              <span className="sp-more-tx">收尾专项</span>
            </button>
          ) : null}
          {o.mayStop && o.shown('stop') ? (
            <button type="button" role="menuitem" className="wt-mi sp-more-item danger" disabled={o.busy} onClick={() => o.setAsking(true)}>
              <span className="sp-more-tx">停止专项</span>
            </button>
          ) : null}
        </>
      )}
      {o.said ? (
        <div className={`sp-more-said${o.said.bad ? ' bad' : ''}`} role={o.said.bad ? 'alert' : 'status'}>
          {o.said.line}
        </div>
      ) : null}
    </>
  );
};

export interface PaneGroupMenuActions {
  canSplit: boolean;
  onSplitRight: () => void;
  onSplitBottom: () => void;
  showMerge?: boolean;
  canMerge: boolean;
  mergeDisabledReason?: string;
  onMergeGroup: () => void;
  canReopenClosed?: boolean;
  reopenTitle?: string;
  onReopenClosed?: () => void;
  canCloseOthers: boolean;
  onCloseOthers: () => void;
  canCloseGroup?: boolean;
  onCloseGroup: () => void;
}

const PROJ_SUB_TABS: readonly { id: 'chat' | 'brief' | 'memory'; sub: string; label: string }[] = [
  { id: 'chat', sub: '', label: '对话' },
  { id: 'brief', sub: '/brief', label: '简报' },
  { id: 'memory', sub: '/memory', label: '记忆' },
];

export const SplitPaneMoreMenu: React.FC<{
  pane: PaneSlot;
  snap: SnapshotResponse | undefined;
  paneId?: string;
  paneNav?: (to: To | number, options?: NavigateOptions) => void;
  onSwitchProjectSub?: (sub: string) => void;
  groupActions?: PaneGroupMenuActions;
}> = ({ pane, snap, paneId: paneIdProp, paneNav: paneNavProp, onSwitchProjectSub, groupActions }) => {
  const ctxPaneId: string = usePaneId();
  const ctxPaneNav = usePaneNavigate();
  const paneId: string = paneIdProp ?? ctxPaneId;
  const paneNav = paneNavProp ?? ctxPaneNav;
  const topNav = useNavigate();
  const loc = useLocation();
  const caps: ActionCaps = useActionCaps();
  const pinTopic = usePinTopic();
  const topicActions = useTopicPaneActions(paneId);
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const globalNote = useGlobalNoteRailState();
  const parsedDoc = pane.target.kind === 'doc' ? parseDocKey(pane.target.key) : null;
  const artifactMeta = useArtifactMeta(parsedDoc?.docKind === 'artifact' ? parsedDoc.key : undefined);
  const docLiveUrl: string | undefined = useNoteStore((s) => (
    parsedDoc?.docKind === 'note'
      ? s.entries[`${parsedDoc.scope}:${parsedDoc.targetKey}`]?.meta?.feishu?.doc_url
      : undefined
  ));
  const now: number = useTick(60_000);

  const [triggerRect, setTriggerRect] = useState<RectBox | null>(null);
  const [view, setView] = useState<PopView>('menu');
  const btnRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const openRef = useRef<boolean>(false);
  const initialFocusRef = useRef<'first' | 'last'>('first');
  openRef.current = Boolean(triggerRect);

  const targetKey: string = pane.target.kind === 'topic' || pane.target.kind === 'project' ? pane.target.key : '';
  const topic: SnapshotTopic | undefined = pane.target.kind === 'topic'
    ? snap?.topics.find((t: SnapshotTopic) => t.key === targetKey)
    : undefined;
  const project: SnapshotProject | undefined = pane.target.kind === 'project'
    ? snap?.projects.find((p: SnapshotProject) => p.key === targetKey)
    : undefined;
  const lead: SnapshotTopic | undefined = project && snap ? leadOf(snap, project) : undefined;
  const butlerTopic: SnapshotTopic | undefined = pane.target.kind === 'butler' && snap?.butler_key
    ? snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key)
    : undefined;

  const overlayOps = useTopicOverlayOps(topic?.key ?? '');
  const isPinnedNow: boolean = topic ? pinnedNow(topic, overlayOps) : false;

  const sessionTopic: SnapshotTopic | undefined = pane.target.kind === 'topic'
    ? (isOutsideTopic(topic) ? undefined : topic)
    : pane.target.kind === 'project'
      ? lead
      : butlerTopic;
  const sessionView: HealthView | null = useMemo(
    () => (sessionTopic ? healthView(sessionTopic, now) : null),
    [sessionTopic, now],
  );

  const memberCount: number = useMemo(() => {
    if (pane.target.kind !== 'activity' || !snap) return 0;
    return candidates(snap).filter((c) => c.role !== TOPIC).length;
  }, [pane.target.kind, snap]);

  const activeTopicActions = topicActions && topic && topicActions.topicKey === topic.key ? topicActions : null;

  const close = useCallback((opts?: { restoreFocus?: boolean }): void => {
    if (!openRef.current) return;
    openRef.current = false;
    setTriggerRect(null);
    setView('menu');
    if (opts?.restoreFocus) {
      window.requestAnimationFrame(() => btnRef.current?.focus());
    }
  }, []);

  const targetSig: string = `${pane.target.kind}:${pane.target.kind === 'topic' || pane.target.kind === 'project' || pane.target.kind === 'app' || pane.target.kind === 'doc' || pane.target.kind === 'browser' ? pane.target.key : ''}`;
  useEffect(() => {
    close();
  }, [targetSig, loc.pathname, close]);

  useEffect(() => {
    if (!triggerRect || view !== 'menu') return undefined;
    const raf: number = window.requestAnimationFrame(() => {
      const root: HTMLDivElement | null = popRef.current;
      if (!root) return;
      const items: HTMLElement[] = Array.from(
        root.querySelectorAll<HTMLElement>('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'),
      );
      if (!items.length) return;
      const target: HTMLElement = initialFocusRef.current === 'last' ? items[items.length - 1] : items[0];
      initialFocusRef.current = 'first';
      target.focus();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [triggerRect, view]);

  useEffect(() => {
    if (!triggerRect) return undefined;
    const onDown = (e: PointerEvent): void => {
      const node = e.target as Node | null;
      if (popRef.current?.contains(node) || btnRef.current?.contains(node)) return;
      close();
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        close({ restoreFocus: true });
      }
    };
    const onResize = (): void => close();
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, [triggerRect, close]);

  const tFlags = topic ? topicActionFlags(topic, caps, snap?.projects ?? []) : null;
  const pFlags = project ? projectActionFlags(project, caps) : null;
  const bFlags = butlerActionFlags(caps);
  const projectNoteOpen: boolean = Boolean(
    project && globalNote.open && globalNote.activeTarget?.scope === 'project' && globalNote.activeTarget.key === project.key,
  );
  const docSnapUrl: string | undefined = parsedDoc?.docKind === 'note'
    ? (parsedDoc.scope === 'project'
        ? snap?.projects.find((p: SnapshotProject) => p.key === parsedDoc.targetKey)?.note_meta?.feishu?.doc_url
        : snap?.topics.find((t: SnapshotTopic) => t.key === parsedDoc.targetKey)?.note_meta?.feishu?.doc_url)
    : undefined;
  const docFeishuUrl: string | undefined = parsedDoc?.docKind === 'artifact' ? artifactMeta?.link : (docLiveUrl || docSnapUrl);

  const menuCaps = paneMoreCapabilities({
    kind: pane.target.kind,
    hasTarget: pane.target.kind === 'topic' ? Boolean(topic) : pane.target.kind === 'project' ? Boolean(project) : true,
    hasDrawer: Boolean(activeTopicActions),
    hasNote: Boolean(activeTopicActions?.toggleNote) || (pane.target.kind === 'project' && Boolean(project) && noteSupported),
    hasHeadAction: Boolean(activeTopicActions?.headActionLabel && activeTopicActions.runHeadAction),
    canPin: Boolean(tFlags?.pin),
    canRename: Boolean(pane.target.kind === 'topic' ? tFlags?.rename : pFlags?.rename),
    canOpenProject: Boolean(tFlags?.openProject),
    hasFeishuUrl: Boolean(topic?.chat?.open_url) || Boolean(docFeishuUrl),
    canNewTopic: Boolean(pane.target.kind === 'project' ? pFlags?.newTopic : pane.target.kind === 'butler' ? bFlags.newTopic : false),
    canAvatar: Boolean(pFlags?.avatar),
    hasSession: Boolean(sessionView),
    hasMembers: pane.target.kind === 'activity' && Boolean(snap),
    hasProjectOps: Boolean(project && !isHalted(project)),
    canCopyLink: Boolean(
      pane.target.kind === 'topic'
        ? tFlags?.copyLink
        : pane.target.kind === 'project'
          ? pFlags?.copyLink
          : pane.target.kind === 'app' || pane.target.kind === 'activity' || pane.target.kind === 'doc' || pane.target.kind === 'browser'
            ? true
            : bFlags.copyLink,
    ),
  });

  const hasPageActions: boolean = menuCaps.showButton;
  if (!hasPageActions && !groupActions) return null;

  const projSub: string = pane.target.kind === 'project' ? (pane.target.sub ?? '') : '';
  const activeProjTab: 'chat' | 'brief' | 'memory' = projSub.startsWith('/brief') || projSub.startsWith('/rail')
    ? 'brief'
    : projSub.startsWith('/memory')
      ? 'memory'
      : 'chat';

  const popWidth: number = view === 'session' ? 360 : view === 'members' ? 320 : view === 'rename' ? 280 : 232;
  const popEstHeight: number = view === 'session'
    ? 380
    : view === 'members'
      ? 380
      : view === 'rename'
        ? 96
        : groupActions
          ? 440
          : 290;
  const popBox: AnchorPopBox | null = triggerRect && typeof window !== 'undefined'
    ? (() => {
        const belowSpace: number = window.innerHeight - 8 - (triggerRect.bottom + 4);
        const aboveSpace: number = triggerRect.top - 4 - 8;
        const prefer: 'below' | 'above' = belowSpace < popEstHeight && aboveSpace > belowSpace ? 'above' : 'below';
        return anchorPop({
          trigger: triggerRect,
          width: popWidth,
          height: popEstHeight,
          viewport: { width: window.innerWidth, height: window.innerHeight },
          align: 'right',
          prefer,
          gap: 4,
        });
      })()
    : null;

  const openMenuAt = (el: HTMLButtonElement, focusAt: 'first' | 'last' = 'first'): void => {
    const r: DOMRect = el.getBoundingClientRect();
    initialFocusRef.current = focusAt;
    openRef.current = true;
    setView('menu');
    setTriggerRect({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
  };

  const toggleMenu = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    if (triggerRect) {
      close({ restoreFocus: true });
      return;
    }
    openMenuAt(e.currentTarget, 'first');
  };

  const onButtonKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (!triggerRect && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault();
      e.stopPropagation();
      openMenuAt(e.currentTarget, e.key === 'ArrowUp' ? 'last' : 'first');
    }
  };

  const onPopKeyDown = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close({ restoreFocus: true });
      return;
    }
    if (view !== 'menu') return;
    if (e.key === 'Tab') {
      e.preventDefault();
      e.stopPropagation();
      close({ restoreFocus: true });
      return;
    }
    const root: HTMLDivElement | null = popRef.current;
    if (!root) return;
    const items: HTMLElement[] = Array.from(
      root.querySelectorAll<HTMLElement>('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'),
    );
    if (!items.length) return;
    const curIdx: number = items.indexOf(document.activeElement as HTMLElement);
    const nextIdx: number | null = nextMenuFocusIndex(curIdx, items.length, e.key);
    if (nextIdx !== null) {
      e.preventDefault();
      e.stopPropagation();
      items[nextIdx]?.focus();
    }
  };

  const renderBackHead = (title: string): React.ReactNode => (
    <div className="sp-more-subhead">
      <button type="button" className="sp-more-back" onClick={() => setView('menu')} aria-label="返回更多菜单">
        <ArrowLeft className="sp-more-ic" aria-hidden="true" />
        <span>{title}</span>
      </button>
    </div>
  );

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        className={`sp-btn${triggerRect ? ' on' : ''}`}
        data-testid={`split-pane-more-${pane.id}`}
        aria-label="更多操作"
        aria-haspopup="menu"
        aria-expanded={Boolean(triggerRect)}
        title="更多操作"
        onClick={toggleMenu}
        onDoubleClick={(e: React.MouseEvent) => e.stopPropagation()}
        onKeyDown={onButtonKeyDown}
      >
        <MoreHorizontal className="sp-ic" aria-hidden="true" />
      </button>
      {triggerRect && popBox
        ? createPortal(
            <div
              ref={popRef}
              className={`wt-menu sp-more-pop${view !== 'menu' ? ` is-${view}` : ''}`}
              role={view === 'menu' ? 'menu' : 'dialog'}
              aria-label="窗格更多操作"
              data-testid={`split-pane-more-pop-${pane.id}`}
              style={{
                position: 'fixed',
                left: popBox.left,
                width: popBox.width,
                maxHeight: popBox.maxHeight,
                ...(popBox.top !== undefined ? { top: popBox.top } : { bottom: popBox.bottom }),
                zIndex: 82,
              }}
              onClick={(e: React.MouseEvent) => e.stopPropagation()}
              onDoubleClick={(e: React.MouseEvent) => e.stopPropagation()}
              onKeyDown={onPopKeyDown}
            >
              {view === 'rename' && topic ? (
                <div className="sp-more-rename" data-testid="split-more-rename-box">
                  {renderBackHead('修改话题名称')}
                  <RenameInput t={topic} onDone={() => close({ restoreFocus: true })} hint />
                </div>
              ) : view === 'rename' && project ? (
                <div className="sp-more-rename" data-testid="split-more-rename-box">
                  {renderBackHead('修改专项名称')}
                  <ProjectRenameInput p={project} onDone={() => close({ restoreFocus: true })} hint />
                </div>
              ) : view === 'members' ? (
                <div className="sp-more-members" data-testid="split-more-members-box">
                  {renderBackHead(`成员（${memberCount}）`)}
                  <MemberPickerBody onPicked={close} autoFocus />
                </div>
              ) : view === 'session' && sessionTopic ? (
                <div className="sp-more-session" data-testid="split-more-session-box">
                  {renderBackHead('会话上下文')}
                  <SessionPanelBody topic={sessionTopic} onClose={() => close({ restoreFocus: true })} />
                </div>
              ) : pane.target.kind === 'topic' && topic && tFlags ? (
                <>
                  {activeTopicActions?.headActionLabel && activeTopicActions.runHeadAction ? (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        className="wt-mi sp-more-item is-pri"
                        data-testid="split-more-head-action"
                        onClick={() => {
                          const fn = activeTopicActions.runHeadAction;
                          close();
                          fn?.();
                        }}
                      >
                        <span className="sp-more-tx">{activeTopicActions.headActionLabel}</span>
                      </button>
                      <div className="wt-msep" role="separator" />
                    </>
                  ) : null}
                  {activeTopicActions ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-drawer"
                      onClick={() => {
                        close();
                        activeTopicActions.openDrawer();
                      }}
                    >
                      <PanelRight className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">进度与产物</span>
                      {activeTopicActions.drawerCount ? <span className="sp-more-cnt short">{activeTopicActions.drawerCount}</span> : null}
                    </button>
                  ) : null}
                  {activeTopicActions?.toggleNote ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-note"
                      onClick={() => {
                        close();
                        activeTopicActions.toggleNote?.();
                      }}
                    >
                      <NotebookPen className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">{activeTopicActions.noteOpen ? '收起精读笔记' : '打开精读笔记'}</span>
                      {activeTopicActions.noteUnsentCount ? <span className="sp-more-cnt short">{activeTopicActions.noteUnsentCount}</span> : null}
                    </button>
                  ) : null}
                  {tFlags.pin ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-pin"
                      onClick={() => {
                        close({ restoreFocus: true });
                        pinTopic(topic, !isPinnedNow);
                      }}
                    >
                      <Pin className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">{isPinnedNow ? '取消置顶' : '置顶'}</span>
                    </button>
                  ) : null}
                  {tFlags.rename ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-rename"
                      onClick={() => setView('rename')}
                    >
                      <Pencil className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">改名</span>
                    </button>
                  ) : null}
                  {tFlags.openProject && topic.project_key ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-to-project"
                      onClick={() => {
                        close();
                        paneNav(`/projects/${encodeURIComponent(topic.project_key!)}`);
                      }}
                    >
                      <Share2 className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">在专项里看</span>
                    </button>
                  ) : null}
                  {topic.chat?.open_url ? (
                    <a
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      href={topic.chat.open_url}
                      target="_blank"
                      rel="noreferrer"
                      data-testid="split-more-feishu"
                      onClick={() => close()}
                    >
                      <ExternalLink className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">在飞书打开</span>
                    </a>
                  ) : null}
                  {activeTopicActions ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-invite"
                      onClick={() => {
                        close();
                        activeTopicActions.onInvite();
                      }}
                    >
                      <UserPlus className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">请人一起看</span>
                    </button>
                  ) : null}
                  {sessionView ? (
                    <>
                      <div className="wt-msep" role="separator" />
                      <button
                        type="button"
                        role="menuitem"
                        className="wt-mi sp-more-item"
                        data-testid="split-more-session"
                        onClick={() => setView('session')}
                      >
                        <SessionRing pct={sessionView.pct} tone={sessionView.tone} size={14} />
                        <span className="sp-more-tx">会话上下文</span>
                        <span className="sp-more-cnt short">{sessionView.short}</span>
                        <ChevronRight className="sp-more-chev" aria-hidden="true" />
                      </button>
                    </>
                  ) : null}
                  <div className="wt-msep" role="separator" />
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-copy"
                    onClick={() => {
                      copyActionLink(topicHref(topic.key));
                      close({ restoreFocus: true });
                    }}
                  >
                    <Link2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">复制链接</span>
                  </button>
                </>
              ) : pane.target.kind === 'project' && project && pFlags ? (
                <>
                  {onSwitchProjectSub ? (
                    <>
                      <div className="sp-more-subtabs" role="group" aria-label="专项视图">
                        {PROJ_SUB_TABS.map((tb) => (
                          <button
                            key={tb.id}
                            type="button"
                            role="menuitem"
                            className={`sp-more-subtab${activeProjTab === tb.id ? ' on' : ''}`}
                            aria-current={activeProjTab === tb.id ? 'page' : undefined}
                            data-testid={`split-pane-tab-opt-${tb.id}`}
                            onClick={() => {
                              close();
                              onSwitchProjectSub(tb.sub);
                            }}
                          >
                            {tb.label}
                          </button>
                        ))}
                      </div>
                      <div className="wt-msep" role="separator" />
                    </>
                  ) : null}
                  {noteSupported ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-note"
                      onClick={() => {
                        close();
                        toggleGlobalNoteRail({ scope: 'project', key: project.key, projectKey: project.key });
                      }}
                    >
                      <NotebookPen className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">{projectNoteOpen ? '收起专项总记' : '打开专项总记'}</span>
                    </button>
                  ) : null}
                  {pFlags.newTopic ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-new-topic"
                      onClick={() => {
                        close();
                        void topNav(`/new?project=${encodeURIComponent(project.key)}`);
                      }}
                    >
                      <Plus className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">新话题</span>
                    </button>
                  ) : null}
                  {pFlags.rename ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-rename"
                      onClick={() => setView('rename')}
                    >
                      <Pencil className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">改名</span>
                    </button>
                  ) : null}
                  {pFlags.avatar ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-avatar"
                      onClick={() => {
                        const rect = triggerRect;
                        close();
                        openAvatarPicker(project.key, rect, true);
                      }}
                    >
                      <ImageIcon className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">更换负责人头像</span>
                    </button>
                  ) : null}
                  {sessionView ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-session"
                      onClick={() => setView('session')}
                    >
                      <SessionRing pct={sessionView.pct} tone={sessionView.tone} size={14} />
                      <span className="sp-more-tx">负责人上下文</span>
                      <span className="sp-more-cnt short">{sessionView.short}</span>
                      <ChevronRight className="sp-more-chev" aria-hidden="true" />
                    </button>
                  ) : null}
                  <ProjectOpsSection project={project} openRef={openRef} />
                  <div className="wt-msep" role="separator" />
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-copy"
                    onClick={() => {
                      copyActionLink(projectHref(project.key));
                      close({ restoreFocus: true });
                    }}
                  >
                    <Link2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">复制链接</span>
                  </button>
                </>
              ) : pane.target.kind === 'activity' ? (
                <>
                  {snap ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-members"
                      onClick={() => setView('members')}
                    >
                      <Users className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">成员</span>
                      <span className="sp-more-cnt short">{memberCount}</span>
                      <ChevronRight className="sp-more-chev" aria-hidden="true" />
                    </button>
                  ) : null}
                  <div className="wt-msep" role="separator" />
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-copy"
                    onClick={() => {
                      copyActionLink(activityHref());
                      close({ restoreFocus: true });
                    }}
                  >
                    <Link2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">复制链接</span>
                  </button>
                </>
              ) : pane.target.kind === 'butler' ? (
                <>
                  {bFlags.newTopic ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-new-topic"
                      onClick={() => {
                        close();
                        void topNav('/new');
                      }}
                    >
                      <Plus className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">新建话题</span>
                    </button>
                  ) : null}
                  {sessionView ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-session"
                      onClick={() => setView('session')}
                    >
                      <SessionRing pct={sessionView.pct} tone={sessionView.tone} size={14} />
                      <span className="sp-more-tx">会话上下文</span>
                      <span className="sp-more-cnt short">{sessionView.short}</span>
                      <ChevronRight className="sp-more-chev" aria-hidden="true" />
                    </button>
                  ) : null}
                  <div className="wt-msep" role="separator" />
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-copy"
                    onClick={() => {
                      copyActionLink(butlerHref());
                      close({ restoreFocus: true });
                    }}
                  >
                    <Link2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">复制链接</span>
                  </button>
                </>
              ) : pane.target.kind === 'app' ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="split-more-copy"
                  onClick={() => {
                    copyActionLink(paneTargetPathname(pane.target));
                    close({ restoreFocus: true });
                  }}
                >
                  <Link2 className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">复制链接</span>
                </button>
              ) : pane.target.kind === 'doc' ? (
                <>
                  {docFeishuUrl ? (
                    <a
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      href={docFeishuUrl}
                      target="_blank"
                      rel="noreferrer"
                      data-testid="split-more-feishu"
                      onClick={() => close()}
                    >
                      <ExternalLink className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">在飞书打开</span>
                    </a>
                  ) : null}
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-copy"
                    onClick={() => {
                      copyActionLink(paneTargetPathname(pane.target));
                      close({ restoreFocus: true });
                    }}
                  >
                    <Link2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">复制链接</span>
                  </button>
                </>
              ) : pane.target.kind === 'browser' ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="split-more-copy"
                  onClick={() => {
                    const boundKey: string = pane.target.kind === 'browser' ? (pane.target.boundTopicKey || pane.target.key) : '';
                    copyActionLink(boundKey ? `${topicHref(boundKey)}?tab=browser` : paneTargetPathname(pane.target));
                    close({ restoreFocus: true });
                  }}
                >
                  <Link2 className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">复制网页签直达链接</span>
                </button>
              ) : null}
              {view === 'menu' && groupActions ? (
                <>
                  {hasPageActions ? <div className="wt-msep" role="separator" /> : null}
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-split-right"
                    disabled={!groupActions.canSplit}
                    onClick={() => {
                      close();
                      groupActions.onSplitRight();
                    }}
                  >
                    <Columns2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">向右拆分</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-split-bottom"
                    disabled={!groupActions.canSplit}
                    onClick={() => {
                      close();
                      groupActions.onSplitBottom();
                    }}
                  >
                    <Rows2 className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">向下拆分</span>
                  </button>
                  {groupActions.showMerge ?? groupActions.canMerge ? (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        className="wt-mi sp-more-item"
                        data-testid="split-more-merge-group"
                        disabled={!groupActions.canMerge}
                        title={!groupActions.canMerge ? groupActions.mergeDisabledReason : undefined}
                        onClick={() => {
                          close();
                          groupActions.onMergeGroup();
                        }}
                      >
                        <Merge className="sp-more-ic" aria-hidden="true" />
                        <span className="sp-more-tx">合并到相邻窗格</span>
                      </button>
                      {!groupActions.canMerge && groupActions.mergeDisabledReason ? (
                        <div className="wt-menu-note" data-testid="split-more-merge-note" role="note">
                          {groupActions.mergeDisabledReason}
                        </div>
                      ) : null}
                    </>
                  ) : null}
                  {groupActions.onReopenClosed ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="split-more-reopen"
                      disabled={!groupActions.canReopenClosed}
                      title={groupActions.reopenTitle}
                      onClick={() => {
                        close();
                        groupActions.onReopenClosed?.();
                      }}
                    >
                      <RotateCcw className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">撤销关闭</span>
                    </button>
                  ) : null}
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="split-more-close-others"
                    disabled={!groupActions.canCloseOthers}
                    onClick={() => {
                      close();
                      groupActions.onCloseOthers();
                    }}
                  >
                    <span className="sp-more-tx">关闭其他标签</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item danger"
                    data-testid="split-more-close-group"
                    disabled={groupActions.canCloseGroup === false}
                    onClick={() => {
                      close();
                      groupActions.onCloseGroup();
                    }}
                  >
                    <X className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">关闭此窗格</span>
                  </button>
                </>
              ) : null}
            </div>,
            portalRoot(),
          )
        : null}
    </>
  );
};
