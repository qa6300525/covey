import React, { startTransition, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { BookOpen, ChevronRight, ExternalLink, FolderInput, FolderOutput, Globe, Link2, ListOrdered, MoreHorizontal, NotebookPen, PanelRight, Pencil, Pin, Share2, UserPlus } from 'lucide-react';
import { toast } from 'sonner';
import type { BrowserControl, SnapshotProject, SnapshotTopic, TurnView } from '@shared/api.interface';
import { topicNodeInfo } from '@client/src/api/peer';
import { useBrowserTopicSession } from '@client/src/hooks/use-browser';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { turnsKey, usePeers, useSettings, useSnapshot, useSnapshotLive, useTurns, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { Conversation, useReadonlyStop } from './Conversation';
import { Head } from './Shell';
import { clearInvalidLastWorkPath, makeWorkTab } from './workTabs';
import { focusedPaneOf, openBrowserTabBeside, paneTargetPath, setWorkTabTitle } from './splitLayout';
import { Pill } from './ui';
import { Sheet } from './m/Sheet';
import { engineText, harnessTitle, toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  isRunningTurn,
  openQuestionKeys,
  resolveTopicHeadTone,
  resolveTopicRunning,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { MobileProgress, MobileTopicMemory, ProgressRail, TopicOverview } from './TopicOverview';
import { isRepoMode, repoLabel } from './launchRepos';
import { TopicBadge } from './RoleAvatar';
import { SessionChip } from './SessionChip';
import { withTurnsConfig } from '../data/feedPage';
import { firstParagraph, groupRounds, lastAgent, liveEtaDisplay, topicDisplayTitle, type Round } from './topicText';
import { plainStepText, shortenAbsPaths } from './processStream';
import { enterHold, hasOpenAsk, shouldTreatTopicMissing, topicKeyOf } from './topicSlot';
import { headAction, type HeadAction } from './railTabs';
import { copyActionLink, topicActionFlags, topicHref, useActionCaps } from './actions';
import { PinButton, pinnedNow, usePinTopic } from './PinBits';
import { moveTopicToProject, RenameInput, TitleEdit } from './TitleEdit';
import { byMember, groupLine, isLeftGroup, isOutsideTopic, outsideTopicTitle, readonlyWords, starterWords, topicAllows } from './groups';
import { usePaneActive } from '@client/src/lib/keepAlive';
import {
  scrollPaneToQuestion,
  scrollPaneToRecover,
  setTopicPaneActions,
  usePaneId,
  usePaneInSplit,
  usePaneLocation,
  usePaneNavigate,
  usePaneRootRef,
} from './PaneContext';
import { ArchiveFetch, clearTopicFetchSession, fetchFromChat, fetchWanted } from './ArchiveFetch';
import { formatUnsyncedTabTitle, parseTopicHint, readTopicHint, type TopicHint } from './archiveFetchState';
import { MemoryList, useV43TopicEntries } from './MemoryList';
import { OwnerSendTopicBanner } from './OwnerSendCard';
import { TopicDeliveryCapsule } from './TopicDeliveryCapsule';
import { TopicAutoWakeBar, TopicWakeHeadChip } from './TopicAutoWakeBar';
import { WorkerFailoverBar } from './WorkerFailoverBar';
import { TopicStuckBanner } from './StuckBanner';
import { SubagentCards } from './SubagentCards';
import { briefOf } from './memoryCenter';
import { useTopicOverlayOps } from './sendOp';
import { TopicHeadMore } from './TopicHeadMore';
import { NoteSheet } from './NoteSheet';
import type { NoteExcerptRequest } from './noteExcerptCtx';
import { buildFeishuExcerptMarkdown, isNotesSupported, isProjectNoteEnded } from './noteModel';
import {
  appendExcerptToNote,
  dispatchNoteComposerInsert,
  setGlobalNoteRailOpen,
  setMobileNoteOpen,
  toggleGlobalNoteRail,
  toggleGlobalRightRail,
  toggleMobileNoteOpen,
  useGlobalNoteRailState,
  useMobileNoteOpen,
  useNoteComposerAppendSignal,
  useNoteEntry,
  useNoteScopeForTopic,
  useStashedExcerpts,
} from './noteStore';

/** 网页上只能看的话题（退群或外部直答话题）：说明原因；若 ops 允许停止且正在执行，就地提供停止按钮 */
const ReadOnlyBar: React.FC<{ t: SnapshotTopic }> = ({ t }) => {
  const stopCtx = useReadonlyStop();
  return (
    <div className="g-ro" role="note" data-testid="topic-readonly-bar" data-outside={t.outside ? '1' : undefined}>
      <span>{readonlyWords(t)}</span>
      {stopCtx?.stoppable ? (
        <button
          type="button"
          className="btn sm danger"
          data-testid="readonly-stop-btn"
          disabled={stopCtx.stopping}
          title={stopCtx.stopTitle}
          onClick={stopCtx.onStop}
        >
          {stopCtx.stopping ? stopCtx.stopLabel : '停止'}
        </button>
      ) : null}
      {t.chat?.open_url ? (
        <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">
          {isLeftGroup(t) ? '打开原群查看' : '在飞书打开'}
        </a>
      ) : null}
    </div>
  );
};

/** 页头：桌面保留元信息、专项入口、抽屉钮与主按钮；手机瘦身为 3 槽（← ｜ T 号 + 单行标题 ｜ ⋯ 面板） */
const TopicHead: React.FC<{
  t: SnapshotTopic | undefined;
  qKeys: ReadonlySet<string>;
  workspace: string;
  turns: TurnView[];
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  lastStatus?: string;
  drawerCount: string;
  progressOpen: boolean;
  onOpenDrawer: () => void;
  noteSupported: boolean;
  noteOpen: boolean;
  noteUnsentCount: number;
  noteFeishuLinked: boolean;
  onToggleNote: () => void;
  onInvite: () => void;
  browserControl?: BrowserControl | null;
  onOpenBrowser?: () => void;
}> = ({ t, qKeys, workspace, turns, turnsReady, running, failed, lastStatus, drawerCount, progressOpen, onOpenDrawer, noteSupported, noteOpen, noteUnsentCount, noteFeishuLinked, onToggleNote, onInvite, browserControl, onOpenBrowser }) => {
  const desktop: boolean = useIsDesktop();
  const nav = usePaneNavigate();
  const paneRoot = usePaneRootRef();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const pinTopic = usePinTopic();
  const snapLive: boolean = useSnapshotLive();
  const { data: settings } = useSettings();
  const launch = settings?.data?.launch;
  const [moreOpen, setMoreOpen] = useState<boolean>(false);
  const [renaming, setRenaming] = useState<boolean>(false);
  const [roundsOpen, setRoundsOpen] = useState<boolean>(false);
  const topicKey: string = t?.key ?? '';
  const overlayOps = useTopicOverlayOps(topicKey);
  const v43 = useV43TopicEntries(topicKey, !desktop);
  const ruleCount: number = useMemo(() => (Array.isArray(v43) ? briefOf(v43).total : 0), [v43]);
  const rounds: Round[] = useMemo(() => (moreOpen && !desktop ? groupRounds(turns, t?.round ?? 0).filter((r: Round) => !r.event) : []), [moreOpen, desktop, turns, t?.round]);
  useEffect(() => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
  }, [topicKey]);
  if (!t) return <Head title="话题" back="/lobby" />;
  // 共用操作判定（cv/actions.ts）：桌面与手机页头 ⋯ 保持同一套可见性与动作集合
  const tFlags = topicActionFlags(t, caps, snap?.projects ?? []);
  const pin = tFlags.pin ? <PinButton t={t} className="btn sm a-hpin" label={desktop} /> : null;
  const isPinnedNow: boolean = pinnedNow(t, overlayOps);
  // 停住的跟看板走，且轮次就绪后与 turns 单源对齐，不再被滞后快照拖回“在做”
  const tn: ToneKey = resolveTopicHeadTone({
    topic: t,
    baseTone: selectTopicView(t, { qKeys, live: snapLive }).tone,
    turnsReady,
    running,
    failed,
    pressing: selectStopPressing(t),
    lastStatus,
    snapLive,
    qKeys,
  });
  const word: string = toneWord(tn);
  // 电脑上“第 N 轮”单独包一层：话题主区窄的时候样式表把它藏掉，只留状态词
  const stateText: React.ReactNode = t.round ? <>{word}<span className="a-hround"> · 第 {t.round} 轮</span></> : word;
  const headEta = liveEtaDisplay(t.progress, { live: snapLive, running: tn === 'running' });
  const peers = usePeers();
  const nodeInfo = topicNodeInfo({ key: t.key, node: t.node }, peers);
  const remoteWs = !nodeInfo.isPeer && workspace ? (launch?.workspaces ?? []).find((w) => w.name === workspace && w.exec_node) : undefined;
  const nodeTag: string = nodeInfo.isPeer ? `节点 ${nodeInfo.label}` : remoteWs?.exec_node ? `远端执行 ${remoteWs.exec_node}` : '';
  const started: string = t.started_at ? `${shortTime(t.started_at).split(' ')[0]} 起` : '';
  const place: string = repoLabel(t.repos) || (launch && !isRepoMode(launch) ? workspace : '');
  const meta: string = [groupLine(t), engineText(t), nodeTag, place, started].filter(Boolean).join(' · ');
  const act: HeadAction | null = headAction(tn);
  const shown: HeadAction | null = act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  const go = (): void => {
    if (act?.target === 'question') scrollPaneToQuestion(paneRoot.current);
    else scrollPaneToRecover(paneRoot.current);
  };
  const badgeEl: React.ReactNode = (
    <>
      <Pill tone={tn} text={desktop ? stateText : word} />
      {desktop && headEta.label ? (
        <span className="a-heta short" title={headEta.tip} data-testid="topic-head-eta">
          {headEta.label}
        </span>
      ) : null}
      <TopicWakeHeadChip topic={t} />
      {/* 群话题与外部直答话题标签：主区窄时比标题先让，全文在「⋯」顶上那一行 */}
      {byMember(t) ? <span className="tag a-htag" data-testid="topic-member-tag" title={starterWords(t)}>{starterWords(t)}</span> : null}
      {isLeftGroup(t) ? <span className="tag a-htag" data-testid="topic-left-tag" title="机器人已不在该群，这个话题只能看和整理">已退群</span> : null}
      {isOutsideTopic(t) ? (
        <span
          className="tag a-htag"
          data-testid="topic-outside-tag"
          title={outsideTopicTitle(t) ? `来自「${outsideTopicTitle(t)}」的外部直答话题` : '外部直答话题'}
        >
          {outsideTopicTitle(t) ? `外部 · ${outsideTopicTitle(t)}` : '外部直答'}
        </span>
      ) : null}
    </>
  );
  const mobileTitle: string = topicDisplayTitle(t, turns) || '未命名话题';
  const proj: SnapshotProject | undefined = t.project_key ? snap?.projects.find((p: SnapshotProject) => p.key === t.project_key) : undefined;
  const artifactNames = new Set<string>();
  for (const turn of turns) {
    for (const a of turn.artifacts ?? []) {
      if (a?.name) artifactNames.add(a.name);
    }
  }
  const artifactCount: number = artifactNames.size;
  const prog = t.progress;
  const planTotal: number = prog?.plan_total ?? t.running?.plan_total ?? 0;
  const planDone: number = prog?.plan_total ? (prog.plan_done ?? 0) : (t.running?.plan_done ?? 0);
  const mobileStepLabel: string = tn === 'running' && planTotal > 0
    ? headEta.label ? `${word} ${planDone}/${planTotal}` : `${word} · 第 ${planDone}/${planTotal} 步`
    : tn === 'running' && t.running?.step_label
      ? headEta.label ? word : `${word} · ${shortenAbsPaths(plainStepText(t.running.step_label))}`
      : t.round
        ? `${word} · 第 ${t.round} 轮`
        : word;
  const mobileSub: React.ReactNode = desktop ? undefined : (
    <>
      <span className={`m-conv-sub-txt tone-${tn}`} data-testid="mobile-topic-status">{mobileStepLabel}</span>
      {headEta.label ? (
        <>
          <span className="m-conv-sub-sep">·</span>
          <span className="m-conv-sub-eta" title={headEta.tip} data-testid="mobile-topic-eta">
            {headEta.label}
          </span>
        </>
      ) : null}
      <TopicWakeHeadChip topic={t} compact />
    </>
  );
  const mobileExpand = desktop
    ? undefined
    : (close: () => void): React.ReactNode => (
        <>
          <div className="m-conv-exp-title">
            {t.number ? <TopicBadge number={t.number} /> : null}
            <span>{mobileTitle}</span>
          </div>
          <div className="m-conv-exp-meta">
            {badgeEl}
            {meta ? <span className="m-conv-exp-sub">{meta}</span> : null}
          </div>
          {proj ? (
            <Link
              to={`/projects/${encodeURIComponent(proj.key)}`}
              className="m-conv-proj-link"
              data-testid="mobile-proj-jump"
              onClick={close}
            >
              <span className="m-conv-proj-link-tx">返回专项：{proj.title}</span>
              <ChevronRight size={16} aria-hidden="true" />
            </Link>
          ) : null}
        </>
      );
  const moreBadgeCount: number = ruleCount + (noteSupported ? noteUnsentCount : 0);
  const moreBadgeLabel: string = [
    ruleCount > 0 ? `${ruleCount} 条规矩` : '',
    noteSupported && noteUnsentCount > 0 ? `${noteUnsentCount} 条待发笔记` : '',
  ]
    .filter(Boolean)
    .join('，');
  const closeMore = (): void => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
  };
  return (
    <>
      <Head
        title={desktop ? <TitleEdit t={t} /> : mobileTitle}
        mSub={mobileSub}
        mExpand={mobileExpand}
        mExpandLabel={proj ? '展开完整标题与所属专项' : '展开完整标题'}
        back={desktop ? undefined : '/lobby'}
        tags={t.number ? <TopicBadge number={t.number} /> : undefined}
        badge={desktop ? badgeEl : undefined}
        right={
          desktop ? (
            // 次要操作带 data-fold：话题主区变窄时 desktop-v3.css 按宽度把它们一颗颗藏起来，收进「⋯」（TopicHeadMore）
            <span className="a-hmeta">
              <span className="a-hmeta-tx" title={meta || undefined}>{meta}</span>
              {t.project_key ? (
                <Link className="btn sm" data-fold="proj" to={`/projects/${encodeURIComponent(t.project_key)}`}>
                  <Share2 /> 在专项里看
                </Link>
              ) : null}
              {t.chat?.open_url ? <a className="btn sm" data-fold="chat" href={t.chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : null}
              {pin ? <span className="a-hfold" data-fold="pin">{pin}</span> : null}
              {t.session && !isOutsideTopic(t) ? (
                <span className="a-hfold" data-fold="sess">
                  <SessionChip topic={t} />
                </span>
              ) : null}
              <button
                type="button"
                className={`btn sm tdr-btn${progressOpen ? ' is-on' : ''}`}
                data-fold="drawer"
                aria-pressed={progressOpen}
                onClick={onOpenDrawer}
                data-testid="topic-drawer-open"
              >
                <PanelRight aria-hidden="true" />
                <span>进度与产物</span>
                {drawerCount ? <span className="tdr-n">{drawerCount}</span> : null}
              </button>
              <TopicHeadMore
                t={t}
                title={mobileTitle}
                meta={meta}
                drawerCount={drawerCount}
                canPin={tFlags.pin}
                canCopyLink={tFlags.copyLink}
                onOpenDrawer={onOpenDrawer}
                onInvite={t.kind === 'topic' && topicAllows(t, 'say') ? onInvite : undefined}
              />
              {noteSupported ? (
                <button
                  type="button"
                  className={`btn sm nr-open-btn${noteOpen ? ' is-on' : ''}`}
                  onClick={onToggleNote}
                  aria-pressed={noteOpen}
                  aria-label={noteUnsentCount > 0 ? `精读笔记（${noteUnsentCount} 条待发）` : '精读笔记'}
                  data-testid="topic-note-open"
                  title={noteFeishuLinked ? '旁栏精读笔记（已关联飞书文档）' : '打开旁栏精读笔记'}
                >
                  <NotebookPen strokeWidth={1.6} aria-hidden="true" />
                  <span className="nr-open-tx">笔记</span>
                  {noteUnsentCount > 0 ? <span className="nr-open-n short">{noteUnsentCount}</span> : null}
                  {noteFeishuLinked ? <span className="nr-open-dot" aria-label="已关联飞书文档" /> : null}
                </button>
              ) : null}
              {browserControl && onOpenBrowser ? (
                <button
                  type="button"
                  className="btn sm"
                  onClick={onOpenBrowser}
                  data-testid="topic-browser-open"
                  title="打开或聚焦该话题的网页签"
                >
                  <Globe size={13} aria-hidden="true" />
                  <span>{browserControl === 'need_human' ? '接手网页' : '网页签'}</span>
                </button>
              ) : null}
              {shown ? <button type="button" className="btn pri sm a-hact" onClick={go}>{shown.label}</button> : null}
            </span>
          ) : (
            <>
              {browserControl === 'need_human' && onOpenBrowser ? (
                <button
                  type="button"
                  className="m-hdr-art-btn is-urgent"
                  data-testid="mobile-browser-btn"
                  aria-label="接手网页签"
                  onClick={onOpenBrowser}
                >
                  <Globe aria-hidden="true" />
                  <span>接手</span>
                </button>
              ) : null}
              <button
                type="button"
                className="mtop-more"
                aria-label="话题更多操作"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
                data-testid="topic-more-btn"
              >
                <MoreHorizontal aria-hidden="true" />
                {moreBadgeCount > 0 ? <span className="mtop-more-dot" aria-label={moreBadgeLabel}>{moreBadgeCount}</span> : null}
              </button>
            </>
          )
        }
      />
      {!desktop ? (
        <Sheet open={moreOpen} onClose={closeMore} title={t.number ? `T${t.number} ${mobileTitle}` : mobileTitle}>
          <div className="tm-meta">
            <div className="tm-meta-row">{badgeEl}</div>
            {meta ? <div className="tm-meta-sub">{meta}</div> : null}
            {t.session && !isOutsideTopic(t) ? (
              <div className="tm-sess">
                <span className="tm-sess-lbl">会话上下文</span>
                <SessionChip topic={t} />
              </div>
            ) : null}
          </div>
          {renaming ? (
            <div className="tm-rename-box">
              <RenameInput t={t} onDone={() => setRenaming(false)} hint />
            </div>
          ) : null}
          <div className="tm-list">
            {shown ? (
              <button
                type="button"
                className="tm-item pri"
                onClick={() => {
                  closeMore();
                  window.requestAnimationFrame(go);
                }}
              >
                <span className="tm-item-tx"><span>{shown.label}</span></span>
              </button>
            ) : null}
            <button
              type="button"
              className="tm-item"
              data-testid="topic-drawer-open"
              onClick={() => {
                closeMore();
                onOpenDrawer();
              }}
            >
              <PanelRight aria-hidden="true" />
              <span className="tm-item-tx">
                <span>进度与产物</span>
                <span className="tm-item-sub">查看步骤、交付物与改动记录</span>
              </span>
              {drawerCount ? (
                <span className="tm-item-val short">{drawerCount}</span>
              ) : artifactCount ? (
                <span className="tm-item-val short">{artifactCount}</span>
              ) : null}
            </button>
            {noteSupported ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-note"
                onClick={() => {
                  closeMore();
                  onToggleNote();
                }}
              >
                <NotebookPen aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>精读笔记</span>
                  <span className="tm-item-sub">记录摘录、要点并同步到飞书文档</span>
                </span>
                {noteUnsentCount > 0 ? <span className="tm-item-val short">{noteUnsentCount} 条</span> : null}
              </button>
            ) : null}
            {browserControl && onOpenBrowser ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-browser"
                onClick={() => {
                  closeMore();
                  onOpenBrowser();
                }}
              >
                <Globe aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>{browserControl === 'need_human' ? '接手网页' : '网页签'}</span>
                  <span className="tm-item-sub">查看话题正在打开的网页画面并按需接管</span>
                </span>
              </button>
            ) : null}
            {tFlags.pin ? (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  pinTopic(t, !isPinnedNow);
                  closeMore();
                }}
              >
                <Pin aria-hidden="true" />
                <span className="tm-item-tx"><span>{isPinnedNow ? '取消置顶' : '置顶话题'}</span></span>
              </button>
            ) : null}
            {tFlags.rename ? (
              <button type="button" className="tm-item" onClick={() => setRenaming(true)}>
                <Pencil aria-hidden="true" />
                <span className="tm-item-tx"><span>改名</span></span>
              </button>
            ) : null}
            {tFlags.move && (tFlags.moveOut || tFlags.moveTargets.length > 0) ? (
              <>
                <div className="tm-grp-lbl">调整专项归属</div>
                {tFlags.moveOut ? (
                  <button
                    type="button"
                    className="tm-item"
                    data-testid="topic-more-move-out"
                    onClick={() => {
                      moveTopicToProject(qc, t, null);
                      closeMore();
                    }}
                  >
                    <FolderOutput aria-hidden="true" />
                    <span className="tm-item-tx"><span>移出专项</span></span>
                  </button>
                ) : null}
                {tFlags.moveTargets.map((proj: SnapshotProject) => (
                  <button
                    key={proj.key}
                    type="button"
                    className="tm-item"
                    data-testid="topic-more-move-in"
                    onClick={() => {
                      moveTopicToProject(qc, t, proj.key, proj.title);
                      closeMore();
                    }}
                  >
                    <FolderInput aria-hidden="true" />
                    <span className="tm-item-tx"><span>归入「{proj.title}」</span></span>
                  </button>
                ))}
              </>
            ) : null}
            {tFlags.copyLink ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-copy-link"
                onClick={() => {
                  copyActionLink(topicHref(t.key));
                  closeMore();
                }}
              >
                <Link2 aria-hidden="true" />
                <span className="tm-item-tx"><span>复制链接</span></span>
              </button>
            ) : null}
            {t.kind === 'topic' && topicAllows(t, 'say') ? (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  closeMore();
                  onInvite();
                }}
              >
                <UserPlus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>请人一起看</span>
                  <span className="tm-item-sub">在输入框里 @ 其他成员或话题协作</span>
                </span>
              </button>
            ) : null}
            {rounds.length > 1 ? (
              <button type="button" className="tm-item" aria-expanded={roundsOpen} onClick={() => setRoundsOpen(!roundsOpen)}>
                <ListOrdered aria-hidden="true" />
                <span className="tm-item-tx"><span>跳转轮次</span></span>
                <span className="tm-item-val short">{rounds.length} 轮</span>
              </button>
            ) : null}
            <Link className="tm-item" to="/settings/memory?scope=topics" onClick={closeMore}>
              <BookOpen aria-hidden="true" />
              <span className="tm-item-tx">
                <span>这个话题的规矩</span>
                <span className="tm-item-sub">{ruleCount > 0 ? `已生效 ${ruleCount} 条` : '当前还没有针对这个话题记下的规矩'}</span>
              </span>
              {ruleCount > 0 ? <span className="tm-item-val short">{ruleCount}</span> : null}
            </Link>
            {t.project_key ? (
              <Link className="tm-item" to={`/projects/${encodeURIComponent(t.project_key)}`} onClick={closeMore}>
                <Share2 aria-hidden="true" />
                <span className="tm-item-tx"><span>在专项里看</span></span>
              </Link>
            ) : null}
            {t.chat?.open_url ? (
              <a className="tm-item" href={t.chat.open_url} target="_blank" rel="noreferrer" onClick={closeMore}>
                <ExternalLink aria-hidden="true" />
                <span className="tm-item-tx"><span>在飞书打开</span></span>
              </a>
            ) : null}
          </div>
          {roundsOpen && rounds.length > 1 ? (
            <div className="tm-sec">
              <div className="tm-sec-h">跳到指定轮次</div>
              <div className="tm-rounds">
                {[...rounds].reverse().slice(0, 20).map((r: Round) => {
                  const targetSeq: number | undefined = r.owner[0]?.seq ?? r.agent?.seq;
                  const snippet: string = firstParagraph(r.owner[0]?.body || r.agent?.body || '', 36) || '这一轮';
                  if (!targetSeq) return null;
                  return (
                    <button
                      type="button"
                      key={r.n}
                      className="tm-round"
                      onClick={() => {
                        closeMore();
                        void nav(`?seq=${targetSeq}`, { replace: true });
                      }}
                    >
                      <b>第 {r.n} 轮</b>
                      <span>{snippet}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}
          {ruleCount > 0 && Array.isArray(v43) ? (
            <div className="tm-sec" onClick={closeMore}>
              <MemoryList entries={v43} scope="topics" />
            </div>
          ) : null}
        </Sheet>
      ) : null}
    </>
  );
};

const TopicPage: React.FC = () => {
  const loc = usePaneLocation();
  const paneId: string = usePaneId();
  const inSplit: boolean = usePaneInSplit();
  const paneActive: boolean = usePaneActive();
  const paneRoot = usePaneRootRef();
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const topicBoxRef = useRef<HTMLDivElement | null>(null);
  const key: string = topicKeyOf(loc.pathname);
  // 768–1023 的电脑外壳没有右栏：进度和总览照手机放在对话最上面（T1253）
  const wide: boolean = useIsWide();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const hasSnapTopic: boolean = Boolean(snap?.topics.some((x: SnapshotTopic) => x.key === key));
  const { data, isPlaceholderData, isLoading: turnsLoading, isError: turnsError } = useTurns(key, hasSnapTopic || !fetchWanted(loc.search));
  // “去回答”第 0 帧（T1081 三期）：进一个有题在等的话题时，先只画页头、问题卡（快照里的题，能直接点答）和输入框；
  // 对话、总览、配置栏、右栏下一帧（rAF + 低优先级）再补。只在进这个话题的那一下决定，停在页里时来了新题不再“先收起来”
  // 地址带 ?seq=、?turn=、?collab=（要定位到某一轮）时不先收起对话（T1120 F1：收起的那一帧定位找不到目标，放开后落到页底）
  const asking: boolean = hasOpenAsk(snap?.questions, key);
  const holdNow: boolean = enterHold(asking, loc.search);
  // 桌面端进度与产物合入唯一右侧辅助栏（GlobalNoteRail）；手机端用 Base UI Sheet 展示
  const hasRailParam: boolean = new URLSearchParams(loc.search).has('rail');
  const [drawerOpen, setDrawerOpen] = useState<boolean>(!desktop && hasRailParam);
  const [seenKey, setSeenKey] = useState<string>(key);
  const [holdKey, setHoldKey] = useState<string>(holdNow ? key : '');
  const composerAppendSignal = useNoteComposerAppendSignal(key);
  if (seenKey !== key) {
    setSeenKey(key);
    setHoldKey(holdNow ? key : '');
    // 同一个页面实例换了话题（手机不保活话题页，换话题时页面不重挂）：上一个话题开着的抽屉不带过来
    setDrawerOpen(!desktop && hasRailParam);
  }
  const hold: boolean = !!key && holdKey === key;
  useEffect(() => {
    if (!hold) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setHoldKey('')));
    return () => window.cancelAnimationFrame(id);
  }, [hold]);
  const [inviteSignal, setInviteSignal] = useState<number>(0);
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const globalNote = useGlobalNoteRailState();
  const mobileNoteOpen: boolean = useMobileNoteOpen('topic', key);
  const isThisTopicInRail: boolean = Boolean(
    globalNote.open
    && (
      globalNote.activeTarget?.topicKey === key
      || (globalNote.activeTarget?.scope === 'topic' && globalNote.activeTarget.key === key)
    ),
  );
  const noteOpen: boolean = noteSupported && (
    desktop ? isThisTopicInRail && globalNote.railTab === 'notes' : mobileNoteOpen
  );
  const progressOpen: boolean = desktop
    ? isThisTopicInRail && globalNote.railTab === 'progress'
    : drawerOpen;
  useEffect(() => {
    if (!hasRailParam || !key) return;
    if (desktop) {
      setGlobalNoteRailOpen(true, { scope: 'topic', key, topicKey: key }, 'progress');
    } else {
      setDrawerOpen(true);
    }
  }, [hasRailParam, key, desktop]);
  // 手机保活页失活时同步复位局部抽屉状态
  useEffect(() => {
    if (!paneActive) setDrawerOpen(false);
  }, [paneActive]);
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  // 精简快照里归档话题没有 config：退回轮次接口回的完整 topic.config（换配置栏照旧有东西画）
  const t: SnapshotTopic | undefined = withTurnsConfig(snap?.topics.find((x: SnapshotTopic) => x.key === key), data?.topic);
  const topicProject: SnapshotProject | undefined = t?.project_key
    ? snap?.projects.find((p: SnapshotProject) => p.key === t.project_key)
    : undefined;
  const noteScope = useNoteScopeForTopic(key, Boolean(topicProject));
  const activeNoteKey: string = noteScope === 'project' && topicProject ? topicProject.key : key;
  const activeNoteEntry = useNoteEntry(noteScope, activeNoteKey);
  const stashedExcerpts = useStashedExcerpts(noteScope, activeNoteKey);
  const noteUnsentCount: number = stashedExcerpts.length;
  const noteFeishuLinked: boolean = Boolean(
    (activeNoteEntry.loaded ? activeNoteEntry.meta?.feishu : undefined)
    ?? (noteScope === 'project' ? topicProject?.note_meta?.feishu : t?.note_meta?.feishu),
  );
  const outsideTopic: boolean = isOutsideTopic(t);
  const noteAllowed: boolean = noteSupported && !outsideTopic && topicAllows(t, 'note_op');
  const noteReadOnly: boolean = isLeftGroup(t) || outsideTopic || Boolean(t && !topicAllows(t, 'note_op'));
  const topicReadOnly: boolean = Boolean(t && !topicAllows(t, 'say'));
  const missingTopic: boolean = shouldTreatTopicMissing({
    pathname: loc.pathname,
    hasTopic: Boolean(t),
    snapReady: Boolean(snap),
    snapLive,
    fetchWanted: fetchWanted(loc.search),
    turnsLoading,
    turnsError,
    hasTurnsTopic: Boolean(data?.topic),
  });
  useEffect(() => {
    if (missingTopic) clearInvalidLastWorkPath(loc.pathname);
  }, [missingTopic, loc.pathname]);
  const topicHint: TopicHint | null = useMemo(
    () => parseTopicHint(loc.state) ?? (key ? readTopicHint(key) : null),
    [loc.state, key],
  );
  // 胶囊点击带入话题编号与标题但快照尚未含该话题时，先给页签填友好标题避免探测过渡帧闪现十六进制 key
  useEffect(() => {
    if (!hasSnapTopic && key && topicHint) {
      setWorkTabTitle({ type: 'topic', key }, formatUnsyncedTabTitle(topicHint));
    }
  }, [hasSnapTopic, key, topicHint]);
  // 话题取回或补同步进入快照后，同步清理直达/胶囊取回会话记录，并在轮次曾停在 404 时立即触发重拉载入对话
  useEffect(() => {
    if (!hasSnapTopic || !key) return;
    clearTopicFetchSession(key);
    if (turnsError) {
      void qc.invalidateQueries({ queryKey: turnsKey(key) });
    }
  }, [hasSnapTopic, turnsError, key, qc]);
  const turnsReady: boolean = !!data && !isPlaceholderData;
  const turns: TurnView[] = turnsReady ? (data?.turns ?? []) : [];
  const noteDisplayTitle: string = (t ? topicDisplayTitle(t, turns) : '') || '话题';
  const last: TurnView | undefined = lastAgent(turns);
  const hasRunningTurn: boolean = turns.some(isRunningTurn);
  const running: boolean = turnsReady
    ? hasRunningTurn
    : resolveTopicRunning({ turnsReady: false, turns, snapTopic: t, qKeys });
  const failed: boolean = !running && isFailedTurn(last?.status);
  const workspace: string = data?.topic?.workspace ?? '';
  const hn: string = harnessTitle(t) || '它';
  const placeholder: string = running
    ? desktop ? `补充说明，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}将在本轮看到` : '补充说明…'
    : desktop ? `发消息给 ${hn}，开启新一轮` : '发消息…';
  const drawerCount: string = t?.progress?.plan_total
    ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total}`
    : '';
  const openDrawer = useCallback((): void => {
    if (desktop) {
      toggleGlobalRightRail(
        { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key },
        'progress',
      );
    } else {
      setDrawerOpen(true);
    }
  }, [desktop, key, topicProject?.key]);
  const onToggleNote = useCallback((): void => {
    if (desktop) {
      toggleGlobalNoteRail({
        scope: 'topic',
        key,
        topicKey: key,
        projectKey: topicProject?.key,
      });
    } else {
      toggleMobileNoteOpen('topic', key);
    }
  }, [desktop, key, topicProject?.key]);
  const onCloseMobileNote = useCallback((): void => {
    setMobileNoteOpen('topic', key, false);
  }, [key]);
  const onInsertComposer = useCallback((markdown: string): void => {
    if (!markdown.trim() || !key) return;
    dispatchNoteComposerInsert(key, markdown);
  }, [key]);
  const onNoteExcerpt = useCallback((req: NoteExcerptRequest): void => {
    const excerptMd: string = buildFeishuExcerptMarkdown({
      heading: req.heading,
      text: req.text,
      kind: req.kind,
    });
    if (!excerptMd) return;
    const targetScope = noteScope;
    const targetKey = targetScope === 'project' && topicProject ? topicProject.key : key;
    if (targetScope === 'topic' && noteReadOnly) {
      toast.error('机器人已不在该群，无法修改当前话题笔记');
      return;
    }
    if (targetScope === 'project' && isProjectNoteEnded(topicProject)) {
      toast.error('本专项已结束，无法修改专项总记');
      return;
    }
    void appendExcerptToNote(
      targetScope,
      targetKey,
      {
        excerpt: excerptMd,
        sourceTopicKey: req.topicKey || key,
        sourceSeq: req.origSeq ?? req.seq,
        heading: req.heading,
        openRailTarget: desktop
          ? { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key }
          : undefined,
        openMobile: !desktop,
      },
      qc,
    ).then((res) => {
      if (res.mode === 'feishu') {
        toast.success(targetScope === 'project' ? '已追加到专项总记飞书文档' : '已追加到话题飞书笔记');
      } else if (res.mode === 'stashed') {
        toast.message('已暂存摘录，请在右侧创建或关联飞书文档后自动带入');
      } else if (res.timeout) {
        toast.message(res.message);
      } else {
        toast.error(res.message);
      }
    });
  }, [key, noteScope, topicProject, noteReadOnly, desktop, qc]);
  const triggerInvite = useCallback((): void => setInviteSignal((n: number) => n + 1), []);
  const browserSession = useBrowserTopicSession(key);
  const openTopicBrowser = useCallback((): void => {
    if (!key) return;
    if (!desktop) {
      void nav(`/browser/${encodeURIComponent(key)}`);
      return;
    }
    const next = openBrowserTabBeside(
      makeWorkTab('browser', key, {
        title: browserSession?.title || undefined,
        browser: {
          url: browserSession?.url ?? '',
          controlMode: browserSession?.control === 'agent' ? 'cua' : 'human',
          boundTopicKey: key,
          ...(browserSession ? { control: browserSession.control } : {}),
        },
      }),
    );
    void nav(paneTargetPath(focusedPaneOf(next).target));
  }, [key, desktop, browserSession, nav]);
  const splitHeadAction: HeadAction | null = useMemo(() => {
    if (!t) return null;
    const tn: ToneKey = resolveTopicHeadTone({
      topic: t,
      baseTone: selectTopicView(t, { qKeys, live: snapLive }).tone,
      turnsReady,
      running,
      failed,
      pressing: selectStopPressing(t),
      lastStatus: last?.status,
      snapLive,
      qKeys,
    });
    const act: HeadAction | null = headAction(tn);
    return act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  }, [t, qKeys, snapLive, turnsReady, running, failed, last?.status]);
  const splitHeadTargetRef = useRef<HeadAction['target'] | null>(null);
  splitHeadTargetRef.current = splitHeadAction?.target ?? null;
  const runSplitHeadAction = useCallback((): void => {
    if (splitHeadTargetRef.current === 'question') scrollPaneToQuestion(paneRoot.current);
    else if (splitHeadTargetRef.current) scrollPaneToRecover(paneRoot.current);
  }, [paneRoot]);
  useEffect(() => {
    if (!inSplit || !paneActive || !key || !t) {
      setTopicPaneActions(paneId, null);
      return undefined;
    }
    setTopicPaneActions(paneId, {
      topicKey: key,
      drawerCount,
      headActionLabel: splitHeadAction?.label ?? null,
      openDrawer,
      onInvite: !isOutsideTopic(t) && topicAllows(t, 'say') ? triggerInvite : undefined,
      runHeadAction: splitHeadAction ? runSplitHeadAction : null,
      noteOpen,
      noteUnsentCount: noteAllowed ? noteUnsentCount : 0,
      toggleNote: noteAllowed ? onToggleNote : undefined,
    });
    return () => setTopicPaneActions(paneId, null);
  }, [inSplit, paneActive, paneId, key, t, drawerCount, splitHeadAction, openDrawer, triggerInvite, runSplitHeadAction, noteAllowed, noteOpen, noteUnsentCount, onToggleNote]);
  // 非 /topics/<key> 路径（如分屏切焦或保活冻结过渡帧）直接空渲染，不误跳看板
  if (!key) return null;
  // 超过 30 天、网页上没有的话题（搜索里点了带 ?fetch=1 来）：先取回，有了再画对话；手机保留页头与切换入口
  if (!t && fetchWanted(loc.search)) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title={fetchFromChat(loc.search) ? '直答话题' : '归档话题'} back={fetchFromChat(loc.search) ? undefined : '/search'} />
          <ArchiveFetch topicKey={key} here={false} />
        </div>
      </div>
    );
  }
  // 线上快照与轮次接口均确认网页未同步该老话题：不再静默跳回看板，展示清晰状态页并允许一键取回或返回看板
  if (missingTopic) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title="未同步的话题" back="/" />
          <ArchiveFetch topicKey={key} here={false} auto={false} hint={topicHint} />
        </div>
      </div>
    );
  }
  // 线上快照已落地但不含该话题、仍在核验轮次接口的极短过渡帧：只画页头，避免空输入框一闪而过
  if (!t && !data?.topic && snap && snapLive && turnsLoading) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title="话题" back="/" />
        </div>
      </div>
    );
  }
  return (
    <div className="a-topic" ref={topicBoxRef}>
      <div className="a-center">
        {t && fetchWanted(loc.search) ? <ArchiveFetch topicKey={key} here /> : null}
        <TopicHead
          t={t}
          qKeys={qKeys}
          workspace={workspace}
          turns={turns}
          turnsReady={turnsReady}
          running={running}
          failed={failed}
          lastStatus={last?.status}
          drawerCount={drawerCount}
          progressOpen={progressOpen}
          onOpenDrawer={openDrawer}
          noteSupported={noteAllowed}
          noteOpen={noteOpen}
          noteUnsentCount={noteUnsentCount}
          noteFeishuLinked={noteFeishuLinked}
          onToggleNote={onToggleNote}
          onInvite={triggerInvite}
          browserControl={browserSession?.control ?? null}
          onOpenBrowser={browserSession ? openTopicBrowser : undefined}
        />
        <WorkerFailoverBar topicKey={key} topicLabel={t?.number ? `T${t.number}` : undefined} failover={t?.worker_failover} />
        <TopicStuckBanner topic={t} runningJobId={running ? (t?.latest_job_id ?? null) : null} />
        <SubagentCards subagents={t?.subagents} />
        <OwnerSendTopicBanner topic={t} />
        {browserSession?.control === 'need_human' ? (
          <div className="bt-chat-echo" role="status" data-testid="chat-handoff-card">
            <div className="bt-chat-echo-main">
              <span className="bt-drive-dot is-warn" aria-hidden="true" />
              <div className="bt-chat-echo-text">
                <span className="bt-chat-echo-title">
                  {browserSession.requestKind === 'confirm' ? '网页签请你确认后继续' : '网页签请你接手处理'}
                </span>
                <span className="bt-chat-echo-reason">
                  {browserSession.requestReason || '需要你完成扫码、登录或确认后交还'}
                </span>
              </div>
            </div>
            <button
              type="button"
              className="bt-chat-echo-btn"
              onClick={openTopicBrowser}
              data-testid="chat-handoff-jump-btn"
            >
              {desktop ? '去右侧接管' : '打开网页签接管'}
            </button>
          </div>
        ) : null}
        <Conversation
          key={key}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          hold={hold}
          inviteSignal={inviteSignal}
          onNoteExcerpt={!noteAllowed || (noteReadOnly && !topicProject) ? undefined : onNoteExcerpt}
          composerAppendSignal={composerAppendSignal}
          readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}
          composerLead={!hold ? <TopicAutoWakeBar topic={t} /> : undefined}
          // 顶部仅在显式开启旧版只读代发草稿时露轻巧无框提示带，在等的长命令/回看/周期任务统一在输入框上方常驻
          lead={
            desktop && wide ? (
              <TopicOverview topicKey={key} />
            ) : (
              <>
                <TopicOverview topicKey={key} mobile />
                <MobileProgress topicKey={key} />
              </>
            )
          }
          tail={desktop && !wide ? <MobileTopicMemory topicKey={key} /> : undefined}
        />
        <TopicDeliveryCapsule topic={t} turns={turns} />
      </div>
      {!desktop && noteAllowed ? (
        <NoteSheet
          open={noteOpen}
          onClose={onCloseMobileNote}
          topic={t}
          topicKey={key}
          topicTitle={noteDisplayTitle}
          project={topicProject}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          onInsertComposer={onInsertComposer}
          onNavigateTopic={(targetKey: string) => void nav(`/topics/${encodeURIComponent(targetKey)}`)}
        />
      ) : null}
      {!desktop ? (
        <Sheet open={drawerOpen && paneActive} onClose={() => setDrawerOpen(false)} title="进度与产物">
          <ProgressRail topicKey={key} />
        </Sheet>
      ) : null}
    </div>
  );
};
export default TopicPage;
