import React, { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Archive, ArchiveRestore, PanelRight, Pencil, Server, Share2, Terminal } from 'lucide-react';
import { toast } from 'sonner';
import { topicPlace } from './workspaceView';
import type { SnapshotProject, SnapshotTopic, TurnView } from '@shared/api.interface';
import { displayWorkspaceForNode, topicNodeInfo } from '@client/src/api/peer';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useArchiveTopic, usePeers, useRenameTopic, useSettings, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { errorText, shortTime } from '@client/src/lib/workbench-format';
import { Conversation } from './Conversation';
import { Head } from './Head';
import { setTopicRail, useUi } from './store';
import { MarqueeTitle } from './MarqueeTitle';
import { Pill } from './ui';
import { engineText, harnessName, isRunning, isWaiting, toneOf, toneWord, type ToneKey } from './lib';
import { liveSubagents, onlySubagents } from './subagentWords';
import { MobileStatus, ProgressRail, TopicOverview } from './TopicOverview';
import { TopicStuckBanner } from './StuckBanner';
import { WorkerFailoverBar } from './WorkerFailoverBar';
import { isTopicStuck } from './stuckLook';
import { RevisitBanner } from './V34Bits';
import { TopicBadge } from './RoleAvatar';
import { lastAgent, listTone, stopPressing } from './topicText';
import { MoveToProjectButton, MoveToProjectSheet } from './ProjectJoin';
import { PinButton, useCanPin } from './PinBits';
import { isPinned } from '@client/src/data/topicPins';
import { normalizeCwd, terminalCapabilityOf } from './terminalLogic';
import { toggleTerminal, useTerminalUi } from './terminalStore';

/** 页头：T 号、标题、状态和轮次；右边一行小字（Harness · 模型 · 工作区 · 几号起）。token 总数这类挪进每轮的“过程” */
export const TopicHead: React.FC<{
  t: SnapshotTopic | undefined;
  workspace: string;
  node?: string;
  project?: SnapshotProject;
  failed: boolean;
  railOpen?: boolean;
  railActive?: boolean;
  onToggleRail?: () => void;
}> = ({ t, workspace, node, project, failed, railOpen, railActive, onToggleRail }) => {
  const nav = useNavigate();
  const desktop: boolean = useIsDesktop();
  const peers = usePeers();
  const { data: settings } = useSettings();
  const termUi = useTerminalUi();
  const canPin: boolean = useCanPin(t?.key);
  const archiveMut = useArchiveTopic();
  const renameMut = useRenameTopic();
  const [editing, setEditing] = useState<boolean>(false);
  const [draft, setDraft] = useState<string>('');
  // 「移到专项」的面板：画在页头外面（手机顶栏是毛玻璃，里面的固定定位会被它框住）
  const [moving, setMoving] = useState<boolean>(false);
  const inpRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    setEditing(false);
    setMoving(false);
  }, [t?.key]);
  useEffect(() => {
    if (editing && inpRef.current) {
      inpRef.current.focus();
      inpRef.current.select();
    }
  }, [editing]);
  if (!t) return <Head title="话题" back="/" />;
  // 置顶（v59）：普通话题才有；电脑放在右边那行小字里，手机放在页头右边
  const pin = (canPin || isPinned(t)) && t.kind === 'topic' ? <PinButton t={t} className="btn sm a-hpin" label={desktop} /> : null;
  // 停住的跟看板走：看板不列了（看过、点了不管了）就是灰的“已停止”，不再是红的“停住了”（T550 P1-4）
  const tn: ToneKey = failed && !isRunning(t) && !isWaiting(t) ? (stopPressing(t) ? 'stopped' : 'cancelled') : listTone(t);
  const word: string = toneWord(tn);
  // 只有子 Agent 在做（v37）：页头写几个子 Agent，不写第几轮（那一轮已经结束了）
  const stateText: string = onlySubagents(t) ? `${word} · ${liveSubagents(t)} 个子 Agent` : t.round ? `${word} · 第 ${t.round} 轮` : word;
  const nodeInfo = topicNodeInfo({ key: t.key, node: node || t.node }, peers);
  const remoteWs = !nodeInfo.isPeer ? settings?.data?.launch?.workspaces.find((w) => w.name === workspace) : undefined;
  const remoteAllowed = !!remoteWs?.exec_node && (
    Array.isArray(remoteWs.harnesses)
      ? remoteWs.harnesses.includes(t.harness ?? '')
      : (t.harness === 'agy' || t.harness === 'claude' || t.harness === 'codex')
  );
  const remote = remoteAllowed ? remoteWs?.exec_node : undefined;
  const location = remote ? `模型在${nodeInfo.label} · 远端执行 ${remote}` : nodeInfo.label;
  const shownWorkspace: string = displayWorkspaceForNode(workspace, nodeInfo);
  const started: string = t.started_at ? `${shortTime(t.started_at).split(' ')[0]} 起` : '';
  const place = topicPlace(t, shownWorkspace, project, nodeInfo.isPeer || !!remoteWs?.exec_node);
  const meta: string = [engineText(t), place, started].filter(Boolean).join(' · ');
  const nodeChip = (
    <span
      className={`a-node-chip${nodeInfo.isPeer || remote ? ' peer' : ''}`}
      title={remote
        ? `${location}${t.harness === 'claude' ? '（不支持回退一步：文件快照仅追踪本机改动）' : ''}`
        : nodeInfo.isPeer ? `运行节点：${nodeInfo.label}（${nodeInfo.nodeId}）` : '运行节点：主节点（本机）'}
      data-testid="topic-node-badge"
    >
      <Server aria-hidden="true" />
      <span>{location}</span>
    </span>
  );
  const archived: boolean = !!t.archived;
  const beginRename = (): void => {
    setDraft(t.title);
    setEditing(true);
  };
  const commitRename = (): void => {
    setEditing(false);
    const next: string = draft.replace(/\s+/gu, ' ').trim();
    if (!next || next === t.title) return;
    renameMut.mutate(
      { key: t.key, title: next },
      {
        onSuccess: () => toast.message(`已重命名为「${next}」`),
        onError: (err: Error) => toast.error(errorText(err)),
      },
    );
  };
  const toggleArchive = (): void => {
    const next: boolean = !archived;
    archiveMut.mutate(
      { key: t.key, archived: next },
      {
        onSuccess: () => toast.message(next ? '已归档此会话' : '已取消归档，恢复到工作区', {
          action: {
            label: '撤销',
            onClick: () => archiveMut.mutate({ key: t.key, archived: !next }, { onError: (err: Error) => toast.error(errorText(err)) }),
          },
        }),
        onError: (err: Error) => toast.error(errorText(err)),
      },
    );
  };
  const renameBtn = t.kind === 'topic' && !editing ? (
    <button
      type="button"
      className="a-hd-edit"
      onClick={beginRename}
      disabled={renameMut.isPending}
      title="重命名会话（也可双击标题）"
      aria-label="重命名会话"
    >
      <Pencil />
    </button>
  ) : null;
  const archiveBtn = t.kind === 'topic' ? (
    <button
      type="button"
      className="btn sm"
      onClick={toggleArchive}
      disabled={archiveMut.isPending}
      title={archived ? '取消归档，恢复到工作区列表' : '归档此会话'}
    >
      {archived ? <ArchiveRestore style={{ width: 13, height: 13 }} /> : <Archive style={{ width: 13, height: 13 }} />}
      {desktop ? (archived ? '取消归档' : '归档') : null}
    </button>
  ) : null;
  const termCap = !nodeInfo.isPeer ? terminalCapabilityOf(settings) : null;
  const matchedTermCwd: string = termCap?.workspaces?.find((w) => w.name === workspace)?.path || termCap?.default_cwd || '';
  const termBoundCwd: string = normalizeCwd(termUi.sessionCwd || termUi.cwd);
  const termOpenHere: boolean = termUi.open && (!matchedTermCwd || !termBoundCwd || normalizeCwd(matchedTermCwd) === termBoundCwd);
  const termBtn = termCap ? (
    <button
      type="button"
      className={`btn sm${termOpenHere ? ' on' : ''}`}
      onClick={() => toggleTerminal({ cwd: matchedTermCwd, topicKey: t.key })}
      title="在此工作目录打开内嵌直连终端（零过妙搭）"
      aria-label="打开终端"
      data-testid="topic-terminal-btn"
    >
      <Terminal style={{ width: 13, height: 13 }} />
      {desktop ? (termOpenHere ? '收起终端' : '终端') : null}
    </button>
  ) : null;
  const titleNode: React.ReactNode = editing ? (
    <input
      ref={inpRef}
      className="a-hd-inp"
      value={draft}
      maxLength={120}
      aria-label="重命名会话"
      onChange={(e: React.ChangeEvent<HTMLInputElement>) => setDraft(e.target.value)}
      onBlur={commitRename}
      onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === 'Enter') {
          e.preventDefault();
          commitRename();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          setEditing(false);
        }
      }}
    />
  ) : desktop ? (
    <span className="a-hd-title" onDoubleClick={t.kind === 'topic' ? beginRename : undefined} title={`${t.title}（双击可重命名）`}>
      <MarqueeTitle text={t.title} />
      {renameBtn}
    </span>
  ) : !t.number ? (
    t.title
  ) : (
    <>
      <TopicBadge number={t.number} />
      {t.title}
    </>
  );
  return (
    <>
    <Head
      title={titleNode}
      docTitle={t.number ? `T${t.number} ${t.title}` : t.title}
      sub={desktop ? undefined : [location, place, stateText].filter(Boolean).join(' · ')}
      back={desktop ? undefined : t.project_key ? `/projects/${encodeURIComponent(t.project_key)}` : '/board'}
      tags={t.number && desktop ? <TopicBadge number={t.number} /> : undefined}
      badge={desktop ? <><Pill tone={tn} text={stateText} />{nodeChip}</> : undefined}
      right={
        desktop ? (
          <span className="a-hmeta">
            <span title={meta}>{meta}</span>
            <MoveToProjectButton t={t} onOpen={() => setMoving(true)} />
            {termBtn}
            {pin}
            {archiveBtn}
            {t.project_key ? (
              <a className="btn sm" role="button" onClick={() => nav(`/projects/${encodeURIComponent(t.project_key ?? '')}/graph?sel=${encodeURIComponent(t.key)}`)}>
                <Share2 /> 在全图里看
              </a>
            ) : null}
            {onToggleRail ? (
              <button
                type="button"
                className={`ib${railOpen ? ' on' : ''}`}
                aria-pressed={!!railOpen}
                aria-label={railOpen ? '收起进度栏' : '展开进度栏'}
                title={railOpen ? '收起右侧进度与记忆栏' : '展开右侧进度与记忆栏'}
                onClick={onToggleRail}
              >
                <PanelRight />
                {!railOpen && railActive ? <i className="ib-dot" /> : null}
              </button>
            ) : null}
          </span>
        ) : (
          <span className="topic-actions">
            {termBtn}
            {renameBtn}
            {pin}
            <MoveToProjectButton t={t} onOpen={() => setMoving(true)} />
            {archiveBtn}
          </span>
        )
      }
    />
    {moving ? <MoveToProjectSheet key={t.project_key} t={t} onClose={() => setMoving(false)} /> : null}
    </>
  );
};

const TopicPage: React.FC = () => {
  const { key = '' } = useParams();
  const desktop: boolean = useIsDesktop();
  const ui = useUi();
  const { data: snap } = useSnapshot();
  // Conversation owns the fetch interval and SSE connection.
  const { data } = useTurns(key, 'off');
  const t: SnapshotTopic | undefined =
    snap?.topics.find((x: SnapshotTopic) => x.key === key) ?? (data?.topic as SnapshotTopic | undefined);
  const turns: TurnView[] = data?.turns ?? [];
  const last: TurnView | undefined = lastAgent(turns);
  const running: boolean = (!!t && isRunning(t)) || turns.some((x: TurnView) => x.status === 'running');
  const failed: boolean = !running && last?.status === 'failed';
  const workspace: string = data?.topic.workspace || t?.config?.workspace || t?.workspace || '';
  const hn: string = harnessName(t?.harness ?? '') || '它';
  const placeholder: string = running
    ? desktop ? `补充一句，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}会在这一轮里看到` : '补充一句…'
    : desktop ? `说点什么，会作为新一轮发给 ${hn}` : '说点什么…';
  // 没有待答问题或报错停住时默认单行紧凑条，点开才展开完整总览；有阻塞时自动展开提醒
  const hasOpenQuestion: boolean = !!data?.question && data.question.state === 'open';
  const needsAttention: boolean = (failed && (!t || stopPressing(t))) || hasOpenQuestion || (!!t && isWaiting(t));
  const [ovState, setOvState] = useState<'auto' | 'open' | 'closed'>('auto');
  useEffect(() => setOvState('auto'), [key]);
  const compact: boolean = ovState === 'open' ? false : ovState === 'closed' ? true : !needsAttention;
  const centerRef = useRef<HTMLDivElement | null>(null);
  const ovWrapRef = useRef<HTMLDivElement | null>(null);
  const prevOvHRef = useRef<number | null>(null);
  const useOvLayoutEffect = typeof React.useLayoutEffect === 'function' ? React.useLayoutEffect : useEffect;
  useOvLayoutEffect(() => {
    const ov = ovWrapRef.current;
    if (!desktop || !ov) {
      prevOvHRef.current = null;
      return;
    }
    const nextH: number = ov.getBoundingClientRect().height;
    const prevH: number | null = prevOvHRef.current;
    prevOvHRef.current = nextH;
    if (prevH === null) return;
    const delta: number = nextH - prevH;
    if (Math.abs(delta) <= 4) return;
    const feed = centerRef.current?.querySelector<HTMLElement>('.feed[data-testid="turns"]');
    if (!feed || feed.scrollTop <= 0) return;
    const distToBottom: number = feed.scrollHeight - feed.scrollTop - feed.clientHeight;
    if (distToBottom > 80) {
      feed.scrollTop = Math.max(0, feed.scrollTop + delta);
    }
  }, [desktop, compact, key]);
  const hasRailInfo: boolean = (t?.progress?.plan_total ?? 0) > 0
    || turns.some((x: TurnView) => (x.plan?.length ?? 0) > 0)
    || (data?.memory?.length ?? 0) > 0;
  const railOpen: boolean = ui.topicRail === '1' ? true : ui.topicRail === '0' ? false : hasRailInfo;
  return (
    <div className="a-topic">
      <div className="a-center" ref={centerRef}>
        <TopicHead
          t={t}
          workspace={workspace}
          project={snap?.projects.find((p) => p.key === t?.project_key)}
          node={data?.topic.node}
          failed={failed}
          railOpen={railOpen}
          railActive={hasRailInfo}
          onToggleRail={() => setTopicRail(!railOpen)}
        />
        {desktop ? (
          <div className="a-ovwrap" ref={ovWrapRef}>
            <TopicOverview
              key={`ov:${key}`}
              topicKey={key}
              compact={compact}
              onExpand={() => setOvState('open')}
              onCollapse={() => setOvState('closed')}
            />
            <TopicStuckBanner key={`stuck:${key}`} topic={t} />
            <WorkerFailoverBar key={`fb:${key}`} topic={t} />
            {t?.revisit ? <RevisitBanner key={`rev:${key}:${t.revisit.set_at ?? ''}`} t={t} /> : null}
          </div>
        ) : (
          <>
            <MobileStatus key={`mstat:${key}`} topicKey={key} />
            {t?.config?.fallback?.active ? (
              <div className="a-ovwrap a-mrev">
                <WorkerFailoverBar key={`mfb:${key}`} topic={t} />
              </div>
            ) : null}
            {isTopicStuck(t) ? (
              <div className="a-ovwrap a-mrev">
                <TopicStuckBanner key={`mstuck:${key}`} topic={t} />
              </div>
            ) : null}
            {t?.revisit ? (
              <div className="a-ovwrap a-mrev">
                <RevisitBanner key={`rev:${key}:${t.revisit.set_at ?? ''}`} t={t} />
              </div>
            ) : null}
          </>
        )}
        <Conversation
          key={`conv:${key}`}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          onUserScroll={desktop ? (down: boolean) => { if (down) setOvState('closed'); } : undefined}
        />
      </div>
      {desktop && railOpen ? <ProgressRail topicKey={key} /> : null}
    </div>
  );
};
export default TopicPage;
