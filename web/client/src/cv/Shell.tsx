import React, { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, Outlet, useLocation, useNavigate, useMatch } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Archive, ArchiveRestore, Bot, ChevronDown, ChevronRight, Compass, FolderOpen, LayoutDashboard, ListTree, Palette, PanelLeft, Pencil, Plus, Search, Settings, Share2, Sparkles, Terminal } from 'lucide-react';
import { toast } from 'sonner';
import { Skeleton } from '@/components/ui/skeleton';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, prefetchProjectRoom, prefetchRoom, prefetchTurns, useAllPeerSettings, useArchiveTopic, usePeers, useRenameTopic, useSettings, useSnapshot, useWarmup } from '@client/src/hooks/use-workbench';
import { sendOp } from './sendOp';
import { mergeLaunchWorkspacesMulti, peerUrlForTopic } from '@client/src/api/peer';
import { errorText } from '@client/src/lib/workbench-format';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { byRecent, hhmm, isRunning, isWaiting, pref, setPref, staleWords, toneOf, toneWord, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { MarqueeTitle } from './MarqueeTitle';
import { subscribeFilePreview } from './filePreview';
import { QuotaOrb } from './QuotaOrb';
import { TerminalHost } from './TerminalHost';
import { terminalCapabilityOf } from './terminalLogic';
import { openTerminal, useTerminalUi } from './terminalStore';

// T379：按需懒加载 FilePreviewDrawer（阻断 vendor-markdown / Md 泄漏进首屏）与 SearchDialog（阻断 941 行 searchIndex 泄漏进首屏）
const LazyFilePreviewDrawer = lazy(() => import('./FilePreviewDrawer').then((m) => ({ default: m.FilePreviewDrawer })));
const SearchDialog = lazy(() => import('./SearchDialog'));

const FilePreviewHost: React.FC = () => {
  const [mounted, setMounted] = useState<boolean>(false);
  useEffect(() => subscribeFilePreview((target) => {
    if (target) setMounted(true);
  }), []);
  if (!mounted) return null;
  return (
    <Suspense fallback={null}>
      <LazyFilePreviewDrawer />
    </Suspense>
  );
};
// 页面头 Head 在 ./Head（T86 体检 #21a：各页引它不再拖上整个外壳）
import { SyncDot } from './Head';
import { ThemeLayer, themeClass } from './ThemeLayer';
import { setBadgeStyle, setCollapsed, setMenu, setPalette, useUi, type UiState } from './store';
import { notePath } from './navBack';
import { useKeyboardFit, useNoZoom, usePageMotion } from './pageMotion';
import { BADGE_STYLES, computeThemePopLayout, PALETTES, paletteMeta, type ThemePopLayout } from './palettes';
import { listTone } from './topicText';
import { askNumbers, asks, askSum, isJumpNextWaitingShortcut, nextWaitingTopic, projectGroups, haltWords, isEarlierProject, isHalted, isMainLaneProject, isPinnedProject, ordinaryProject, QUIET_DAYS, selectMiniHotTopics, selectSideWaitingTopics, stoppedSet, waitingShown, waitingTopicHref, withProjectLaneIntents, withProjectPinIntents, type Asks, type ProjectLaneIntent, type ProjectPinIntent } from './projectData';
import { isEditableTarget, isModalOrPopoverOpen, watchPopDismiss } from './questionForm';
import { ProjectMoveConfirm, TopicDragOn, TopicMoveOn, topicDragProps, useJoinDrop } from './ProjectJoin';
import { isEndedProject, joinable, movable } from './joinPlan';
import { openSteward, stewardName } from './room';
import { stewardPendingQuestions, stewardTakenKeys } from './stewardQuestions';
import { canDo } from './v34';
import { RevisitRowBadge } from './V34Bits';
import { useStaleReload } from './staleReload';
import { canPinTopic, PinButton, ProjectExpiry, ProjectLaneButton, ProjectPinButton, usePinIntents, useProjectLaneIntents, useProjectPinIntents } from './PinBits';
import { useFlip } from './flip';
import { isPinned, pinnedTopics, pinsShown, withPinIntents, type PinIntent } from '@client/src/data/topicPins';
import './covey.css';
import './tags.css';
import './unify.css';
import './craft.css';
import './themes.css';
import './mobile-native.css';
// 侧栏底下的设置链接（.sidelink）的样式在 settings.css：以前设置页、换配置面板顺带引进来；按路由拆包后落在看板时它没到，外壳自己引
import './settings.css';


/** 侧栏话题行右下角画状态点的状态：要你处理、告诉你一声和在做的；做完、空闲、排队、已停止不画（灰点不带信息） */
const LOUD: ReadonlySet<ToneKey> = new Set<ToneKey>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 话题的头像（T645，和飞书私聊区、大厅一样）：自己颜色上的 T 号；状态是右下角一个点，同专项头像上负责人的状态点 */
const TopicLogo: React.FC<{ n: number | null; tone: ToneKey }> = ({ n, tone }) => (
  <span className="a-tlogo">
    <TopicBadge number={n} />
    {LOUD.has(tone) ? <Dot tone={tone} /> : null}
  </span>
);

/** 和话题头像一样宽的空位：「其余 N 个话题」「还有 N 个」的字和上面的标题对齐 */
const LogoSpace: React.FC = () => <span className="a-tlogo a-tspace" aria-hidden="true"><span className="a-tbadge" /></span>;

/** 侧栏里一个话题：一行一条。最近话题能有几百行、快照两秒一刷：没变的话题（快照里同一个对象）不重画 */
/** pin：行尾悬停（或键盘停到）露出图钉，置顶、取消置顶（v59，PinBits.tsx）；bright：置顶区里的行，静着、做完的也不发灰（长期话题静着是常态） */
const TopicRow = React.memo(function TopicRow({
  t, active, stopped, waiting, mini, pin, bright, dragMove = true, onArchive, onRename,
}: {
  t: SnapshotTopic; active: boolean; stopped?: boolean; waiting?: boolean; mini?: boolean; pin?: boolean; bright?: boolean; dragMove?: boolean;
  onArchive?: (t: SnapshotTopic, archived: boolean) => void;
  onRename?: (t: SnapshotTopic, title: string) => void;
}) {
  const qc = useQueryClient();
  const loc = useLocation();
  const dragOn: boolean = React.useContext(TopicDragOn);
  const moveOn: boolean = React.useContext(TopicMoveOn);
  const tn: ToneKey = waiting ? 'waiting' : stopped ? 'stopped' : listTone(t);
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const subs = t.subagents ?? [];
  const activeSubId: string = subs.find((s) => loc.pathname === `/subagents/${encodeURIComponent(s.thread_id)}`)?.thread_id ?? '';
  const [subOpen, setSubOpen] = useState<boolean>(!!activeSubId);
  const [subWas, setSubWas] = useState<string>(activeSubId);
  const [editing, setEditing] = useState<boolean>(false);
  const [draft, setDraft] = useState<string>(t.title);
  const editRef = React.useRef<HTMLInputElement>(null);
  if (activeSubId !== subWas) {
    setSubWas(activeSubId);
    if (activeSubId && !subOpen) setSubOpen(true);
  }
  useEffect(() => {
    if (editing) {
      const inp = editRef.current;
      if (inp) {
        inp.focus();
        inp.select();
      }
    }
  }, [editing]);
  const beginRename = (): void => {
    setDraft(t.title);
    setEditing(true);
  };
  const commitRename = (): void => {
    setEditing(false);
    const next: string = draft.replace(/\s+/gu, ' ').trim();
    if (!next || next === t.title) return;
    onRename?.(t, next);
  };
  if (mini) {
    return (
      <Link to={`/topics/${encodeURIComponent(t.key)}`} className={`row ${active ? 'on' : ''}`} title={name} aria-label={name}>
        <TopicLogo n={t.number} tone={tn} />
      </Link>
    );
  }
  const archived: boolean = !!t.archived;
  const subLive: number = subs.filter((s) => s.status === 'preparing' || s.status === 'running' || s.status === 'waiting').length;
  return (
    <div className={`a-tpwrap a-tpw${isPinned(t) ? ' pinned' : ''}`}>
      <div className={`a-tprow${active ? ' on' : ''}`}>
        {editing ? (
          <div className={`a-tp a-tp-edit${active ? ' on' : ''}`}>
            <TopicLogo n={t.number} tone={tn} />
            <input
              ref={editRef}
              className="a-tp-inp"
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
          </div>
        ) : (
          <>
            <Link
              to={`/topics/${encodeURIComponent(t.key)}`}
              className={`a-tp${active ? ' on' : ''}${t.unseen ? ' unseen' : ''}${(!bright && (tn === 'cancelled' || tn === 'idle')) || archived ? ' dim' : ''}`}
              title={archived && t.gist?.essence ? `${name}\n要点：${t.gist.essence}` : name}
              aria-label={t.unseen ? `${name}（做完还没看）` : name}
              onMouseEnter={() => prefetchTurns(qc, t.key)}
              onTouchStart={() => prefetchTurns(qc, t.key)}
              {...((dragOn && joinable(t)) || (moveOn && dragMove && movable(t)) ? topicDragProps(t) : {})}
            >
              {/* 夜航 v2：一行一条不折行；T645：行首是话题头像（彩色 T 号，状态点在它右下角），标题左对齐成一条线，行尾不再写 T 号 */}
              <TopicLogo n={t.number} tone={tn} />
              <MarqueeTitle text={t.title} className="a-tt" />
              {t.revisit ? <RevisitRowBadge t={t} /> : null}
              {t.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
            </Link>
            {subs.length ? (
              <button
                type="button"
                className={`a-tpsub${subOpen ? ' open' : ''}${subLive ? ' live' : ''}`}
                aria-expanded={subOpen}
                title={subOpen ? '收起子 Agent' : `展开 ${subs.length} 个子 Agent`}
                onClick={() => setSubOpen(!subOpen)}
              >
                <Bot />
                <span>{subs.length}</span>
              </button>
            ) : null}
            {onRename ? (
              <button
                type="button"
                className="a-tparch a-tpedit"
                title="重命名会话"
                aria-label={`重命名 ${name}`}
                onClick={beginRename}
              >
                <Pencil />
              </button>
            ) : null}
            {onArchive ? (
              <button
                type="button"
                className={`a-tparch${archived ? ' show' : ''}`}
                title={archived ? '取消归档，恢复到原位置' : '归档会话'}
                aria-label={archived ? `取消归档 ${name}` : `归档 ${name}`}
                onClick={() => onArchive(t, !archived)}
              >
                {archived ? <ArchiveRestore /> : <Archive />}
              </button>
            ) : null}
            {pin && t.kind === 'topic' && !archived ? <PinButton t={t} className="a-pinb" /> : null}
          </>
        )}
      </div>
      {subOpen && subs.length ? (
        <div className="a-sublist">
          {subs.map((s) => {
            const onSub: boolean = loc.pathname === `/subagents/${encodeURIComponent(s.thread_id)}`;
            const isLive: boolean = s.status === 'preparing' || s.status === 'running' || s.status === 'waiting';
            return (
              <Link
                key={s.thread_id}
                to={`/subagents/${encodeURIComponent(s.thread_id)}`}
                className={`a-subitem${onSub ? ' on' : ''}${isLive ? ' live' : ''}`}
                title={`${s.name} · ${s.task || s.thread_id}`}
              >
                <i className={`a-subdot st-${s.status}`} />
                <MarqueeTitle text={s.name} className="a-subnm" />
                {s.model_name ? <span className="a-submd">{s.model_name}</span> : null}
              </Link>
            );
          })}
        </div>
      ) : null}
    </div>
  );
});

/** 侧栏「等你」区里管家或专项负责人的紧凑单行入口：与 TopicRow 同高对齐，点开直达管家或负责人对话 */
const WaitingRoleRow = React.memo(function WaitingRoleRow({
  t, project, active,
}: {
  t: SnapshotTopic;
  project?: SnapshotProject;
  active: boolean;
}) {
  const qc = useQueryClient();
  const isButler: boolean = t.kind === 'butler';
  const to: string = isButler
    ? '/butler'
    : project
      ? `/projects/${encodeURIComponent(project.key)}`
      : `/topics/${encodeURIComponent(t.key)}`;
  const label: string = isButler ? '管家' : project ? `${project.title} · 负责人` : t.title;
  const warm = (): void => {
    if (isButler) prefetchRoom(qc);
    else if (project) prefetchProjectRoom(qc, project.key);
  };
  return (
    <div className="a-tpwrap a-tpw">
      <div className={`a-tprow${active ? ' on' : ''}`}>
        <Link
          to={to}
          className={`a-tp${active ? ' on' : ''}`}
          title={`${label}（等你回复）`}
          onMouseEnter={warm}
          onTouchStart={warm}
        >
          <span className="a-tlogo a-tlogo-role">
            <RoleAvatar name={isButler ? 'butler' : project?.avatar} />
            <Dot tone="waiting" />
          </span>
          <span className="a-tt">{label}</span>
        </Link>
      </div>
    </div>
  );
});

/** 侧栏置顶上方的「等你」专属区（W51 FEAT-030）：复用 FEAT-028 同源 asks.waiting / waiting_keys 顺序；
 *  无等待项时零占位；超过 WAITING_SHOWN + 1 条时折为“其余 N 个等你”，展开态记在这台浏览器上。 */
const WaitingGroup: React.FC<{
  items: readonly SnapshotTopic[];
  projectByKey: ReadonlyMap<string, SnapshotProject>;
  isOn: (t: SnapshotTopic) => boolean;
  pathname: string;
  canPinFor: (t: SnapshotTopic) => boolean;
  endedProjects: ReadonlySet<string>;
}> = ({ items, projectByKey, isOn, pathname, canPinFor, endedProjects }) => {
  const [open, setOpen] = useState<boolean>(() => pref('grp.waiting', '0') === '1');
  const n: number = waitingShown(items.length, open);
  const toggle = (): void => {
    setPref('grp.waiting', open ? '0' : '1');
    setOpen(!open);
  };
  const previewLabel = (t: SnapshotTopic): string => {
    if (t.kind === 'butler') return '管家';
    if (t.kind === 'lead') return projectByKey.get(t.project_key ?? '')?.title ?? t.title;
    return t.number ? `T${t.number}` : t.title;
  };
  return (
    <div className="a-waiting" aria-label="等你" data-testid="side-waiting-group">
      <div className="sec ss-h a-wait-h">
        <span className="a-wait-hl">
          <Dot tone="waiting" />
          <span>等你</span>
        </span>
        <b>{items.length}</b>
      </div>
      {items.slice(0, n).map((t: SnapshotTopic) => {
        if (t.kind === 'topic') {
          return (
            <TopicRow
              key={t.key}
              t={t}
              active={isOn(t)}
              waiting
              pin={canPinFor(t) || isPinned(t)}
              bright
              dragMove={!t.project_key || !endedProjects.has(t.project_key)}
            />
          );
        }
        const project: SnapshotProject | undefined = t.project_key ? projectByKey.get(t.project_key) : undefined;
        const active: boolean = t.kind === 'butler'
          ? pathname === '/butler'
          : project
            ? pathname === `/projects/${encodeURIComponent(project.key)}`
            : isOn(t);
        return <WaitingRoleRow key={t.key} t={t} project={project} active={active} />;
      })}
      {items.length > n ? (
        <button type="button" className="ss-more" aria-expanded={false} data-testid="side-waiting-toggle" onClick={toggle}>
          <span>其余 {items.length - n} 个等你</span>
          <span className="ss-ids">{items.slice(n).map(previewLabel).join('、')}</span>
          <ChevronRight aria-hidden="true" />
        </button>
      ) : open && waitingShown(items.length, false) < items.length ? (
        <button type="button" className="ss-more" aria-expanded data-testid="side-waiting-toggle" onClick={toggle}>收起</button>
      ) : null}
    </div>
  );
};

/** 侧栏最上面的「置顶」（v59，T1173；主人定的：在要你处理/专项上面，一行一条）：按置顶先后，超过 PIN_SHOWN 个时其余折成“其余 N 个置顶”，
 *  展开与否记在这台浏览器上。没有置顶的话题时整块不画 */
const PinnedGroup: React.FC<{
  pins: SnapshotTopic[];
  isOn: (t: SnapshotTopic) => boolean;
  stoppedKeys: ReadonlySet<string>;
  canPinFor: (t: SnapshotTopic) => boolean;
  endedProjects: ReadonlySet<string>;
}> = ({ pins, isOn, stoppedKeys, canPinFor, endedProjects }) => {
  const [open, setOpen] = useState<boolean>(() => pref('grp.pinned', '0') === '1');
  const n: number = pinsShown(pins.length, open);
  const toggle = (): void => {
    setPref('grp.pinned', open ? '0' : '1');
    setOpen(!open);
  };
  return (
    <div className="a-pins" aria-label="置顶">
      <div className="sec ss-h">
        <span>置顶</span>
        <b>{pins.length}</b>
      </div>
      {pins.slice(0, n).map((t: SnapshotTopic) => (
        <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPinFor(t) || isPinned(t)} bright dragMove={!t.project_key || !endedProjects.has(t.project_key)} />
      ))}
      {pins.length > n ? (
        <button type="button" className="ss-more" aria-expanded={false} onClick={toggle}>
          <span>其余 {pins.length - n} 个置顶</span>
          <span className="ss-ids">{pins.slice(n).map((t: SnapshotTopic) => (t.number ? `T${t.number}` : t.title)).join('、')}</span>
          <ChevronRight aria-hidden="true" />
        </button>
      ) : open && pinsShown(pins.length, false) < pins.length ? (
        <button type="button" className="ss-more" aria-expanded onClick={toggle}>收起</button>
      ) : null}
    </div>
  );
};

/** 收起的窄条侧栏：先是等你、停住、在做这些（最多 12 个，等你优先），一条细线，再是其余置顶的话题（置顶区本身最多 10 个，已在上面的不重画） */
const MiniTopics: React.FC<{
  hotOnes: SnapshotTopic[];
  pins: SnapshotTopic[];
  isOn: (t: SnapshotTopic) => boolean;
  stoppedKeys: ReadonlySet<string>;
  waitingKeys: ReadonlySet<string>;
}> = ({ hotOnes, pins, isOn, stoppedKeys, waitingKeys }) => {
  const hotKeys = new Set<string>(hotOnes.map((t: SnapshotTopic) => t.key));
  const rest: SnapshotTopic[] = pins.filter((t: SnapshotTopic) => !hotKeys.has(t.key));
  return (
    <>
      {hotOnes.map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} waiting={waitingKeys.has(t.key)} stopped={stoppedKeys.has(t.key)} mini />)}
      {rest.length && hotOnes.length ? <i className="a-minisep" aria-hidden="true" /> : null}
      {rest.map((t: SnapshotTopic) => <TopicRow key={`pin-${t.key}`} t={t} active={isOn(t)} waiting={waitingKeys.has(t.key)} stopped={stoppedKeys.has(t.key)} mini />)}
    </>
  );
};

/** 快照叠上还作数的置顶/主副线点击（PinBits.tsx）：抽屉关着或刚点完时，自己刚点的也马上画出来 */
function withPins(
  snap: SnapshotResponse | undefined,
  intents: ReadonlyMap<string, PinIntent>,
  projectIntents: ReadonlyMap<string, ProjectPinIntent>,
  projectLaneIntents: ReadonlyMap<string, ProjectLaneIntent>,
): SnapshotResponse | undefined {
  if (!snap || (!intents.size && !projectIntents.size && !projectLaneIntents.size)) return snap;
  const nowMs: number = Date.now();
  const topics = withPinIntents(snap.topics, intents, nowMs);
  const pinnedProjects = withProjectPinIntents(snap.projects, projectIntents, nowMs);
  const projects = withProjectLaneIntents(pinnedProjects, projectLaneIntents, nowMs);
  if (topics === snap.topics && projects === snap.projects) return snap;
  return { ...snap, topics: topics as SnapshotTopic[], projects: projects as SnapshotProject[] };
}

interface SideProject {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  waiting: number;
  stopped: number;
  running: number;
  earlier: boolean;
}

/** 组里先列要紧的（等你、停住、在做），再补最近的，凑到 SHOW_IN_GROUP 个；其余收成“其余 N 个话题” */
const SHOW_IN_GROUP = 3;
/** 工作区分组里默认先展开的活跃会话条数（超过 QUIET_DAYS 天未动且无未看结果的闲置会话默认收起） */
const WS_SHOW = 6;

interface SideWorkspace {
  name: string;
  topics: SnapshotTopic[];
  waiting: number;
  stopped: number;
  running: number;
  last: number;
}

const WorkspaceGroup: React.FC<{
  x: SideWorkspace;
  now: number;
  defaultOpen: boolean;
  stoppedKeys: ReadonlySet<string>;
  launchOn: boolean;
  canPinFor: (t: SnapshotTopic) => boolean;
  onArchive: (t: SnapshotTopic, archived: boolean) => void;
  onRename: (t: SnapshotTopic, title: string) => void;
}> = React.memo(({ x, now, defaultOpen, stoppedKeys, launchOn, canPinFor, onArchive, onRename }) => {
  const loc = useLocation();
  const activeTopic: SnapshotTopic | undefined = x.topics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
  const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.running > 0;
  const saved: string = pref(`ws.${x.name}`, '');
  const [open, setOpen] = useState<boolean>(saved ? saved === '1' : (attention || defaultOpen));
  const [all, setAll] = useState<boolean>(false);
  const here: string = activeTopic ? activeTopic.key : '';
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  const idle = (t: SnapshotTopic): boolean => !hot(t) && !t.unseen && now - t.updated_at > QUIET_DAYS * 86400;
  const activeList: SnapshotTopic[] = x.topics.filter((t: SnapshotTopic) => !idle(t));
  const idleList: SnapshotTopic[] = x.topics.filter(idle);
  const ordered: SnapshotTopic[] = [...x.topics.filter(hot), ...activeList.filter((t: SnapshotTopic) => !hot(t)), ...idleList];
  const n: number = activeList.length
    ? Math.min(activeList.length, Math.max(WS_SHOW, x.topics.filter(hot).length))
    : Math.min(ordered.length, 3);
  let list: SnapshotTopic[] = all ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const hiddenCount: number = Math.max(0, ordered.length - list.length);
  const allHiddenIdle: boolean = hiddenCount > 0 && ordered.filter((t: SnapshotTopic) => !list.includes(t)).every(idle);
  const cnt: React.ReactNode = x.waiting || x.stopped
    ? <em className="a-cnt wait" title={`${x.waiting} 等你 · ${x.stopped} 停住了`}>{x.waiting + x.stopped}</em>
    : x.running ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em>
    : <em className="a-cnt">{x.topics.length}</em>;
  const toggle = (): void => {
    setPref(`ws.${x.name}`, open ? '0' : '1');
    setOpen(!open);
  };
  return (
    <div className={`a-grp a-wsgrp${open ? ' open' : ''}`}>
      <div className="a-grph">
        <button type="button" className="a-chev" aria-label={open ? `收起 ${x.name}` : `展开 ${x.name}`} aria-expanded={open} onClick={toggle}>
          <ChevronRight />
        </button>
        <button type="button" className="a-gname a-wsname" onClick={toggle} title={x.name}>
          <FolderOpen className="a-wsic" aria-hidden="true" />
          <MarqueeTitle text={x.name} className="a-gtitle" />
        </button>
        {launchOn && x.name !== '未分组' ? (
          <Link
            to={`/new?workspace=${encodeURIComponent(x.name)}`}
            className="a-wsadd"
            title={`在 ${x.name} 新建会话`}
            aria-label={`在 ${x.name} 新建会话`}
          >
            <Plus />
          </Link>
        ) : null}
        {cnt}
      </div>
      {open ? (
        <div className="a-grpb a-wsb">
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPinFor(t) || isPinned(t)} onArchive={onArchive} onRename={onRename} />
          ))}
          {hiddenCount > 0 || all ? (
            <button type="button" className="a-more" onClick={() => setAll(!all)}>
              <LogoSpace />
              {all ? '收起' : allHiddenIdle ? `闲置会话 · ${hiddenCount}` : `其余 ${hiddenCount} 个会话`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

const ProjectGroup: React.FC<{
  x: SideProject;
  snap: SnapshotResponse;
  stoppedKeys: ReadonlySet<string>;
  taken: ReadonlySet<string>;
  lead?: SnapshotTopic;
  canPinFor: (t: SnapshotTopic) => boolean;
  canPinProject: boolean;
  canSwitchLane: boolean;
  onArchive: (t: SnapshotTopic, archived: boolean) => void;
  onRename: (t: SnapshotTopic, title: string) => void;
}> = React.memo(({ x, snap, stoppedKeys, taken, lead, canPinFor, canPinProject, canSwitchLane, onArchive, onRename }) => {
  const loc = useLocation();
  const qc = useQueryClient();
  const { p } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const activeTopic: SnapshotTopic | undefined = x.topics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
  const onProject: boolean = loc.pathname === base || loc.pathname.startsWith(`${base}/`);
  // 有等你、停住或在做的话题（或专项自己被护栏停住）时默认展开；手动收起过的照手动的
  const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.running > 0 || isHalted(p);
  const saved: string = pref(`grp.${p.key}`, '');
  const [open, setOpen] = useState<boolean>(saved ? saved === '1' : attention);
  const [all, setAll] = useState<boolean>(false);
  // 走进这个专项（点了专项名，或打开了它的一个话题）就展开，看得到它的话题；不记成偏好，箭头照样能收起
  const here: string = onProject ? base : activeTopic ? activeTopic.key : '';
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = open;
  const nowSec: number = Math.floor(Date.now() / 1000);
  const checklistSet = new Set<string>(p.checklist_topic_keys ?? []);
  const isCold = (t: SnapshotTopic): boolean => {
    if (isWaiting(t) || isRunning(t) || t.unseen || checklistSet.has(t.key)) return false;
    const anchor = Math.max(t.updated_at || 0, t.joined_at ?? 0);
    return anchor > 0 && (nowSec - anchor) >= 48 * 3600;
  };
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || (stoppedKeys.has(t.key) && !isCold(t)) || checklistSet.has(t.key);
  const activePool: SnapshotTopic[] = x.topics.filter((t: SnapshotTopic) => !isCold(t));
  const coldPool: SnapshotTopic[] = x.topics.filter(isCold);
  const ordered: SnapshotTopic[] = [
    ...activePool.filter(hot),
    ...activePool.filter((t: SnapshotTopic) => !hot(t)),
    ...coldPool,
  ];
  const n: number = Math.min(activePool.length, Math.max(SHOW_IN_GROUP, activePool.filter(hot).length));
  let list: SnapshotTopic[] = all ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  // 护栏停住的专项自己也算一件停住了（和看板、飞书一个数），名字后面的数是红的
  const halted: boolean = isHalted(p);
  const cnt: React.ReactNode = x.waiting || x.stopped || halted
    ? <em className={`a-cnt wait${halted ? ' halt' : ''}`} title={`${x.waiting} 等你 · ${x.stopped + (halted ? 1 : 0)} 停住了${halted ? `（专项${haltWords(p)}）` : ''}`}>{x.waiting + x.stopped + (halted ? 1 : 0)}</em>
    : x.running ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em> : <em className="a-cnt">{x.topics.length}</em>;
  const toggle = (): void => {
    setPref(`grp.${p.key}`, show ? '0' : '1');
    setOpen(!show);
  };
  // 头像和专项名共用一个入口；状态点仍表示负责人在做或等你（已被幕僚长接管的题不重复标在原负责人上）。
  const leadBusy: boolean = !!lead && (isRunning(lead) || (isWaiting(lead) && !taken.has(lead.key)));
  // 从侧栏拖来的话题放在这一组上就收进这个专项（v38 project_join）；收进了就展开，看得到它（不记成偏好）
  const drop = useJoinDrop(p, snap.projects, () => setOpen(true));
  const pinned: boolean = isPinnedProject(p);
  return (
    <div className={`a-grp${show ? ' open' : ''}${drop.cls}`} {...drop.props}>
      <div className={`a-grph${onProject ? ' on' : ''}${pinned ? ' pinned' : ''}`}>
        <button type="button" className="a-chev" aria-label={show ? `收起 ${p.title}` : `展开 ${p.title}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link
          to={base}
          className={`a-gname${onProject ? ' on' : ''}`}
          title={p.goal ? `${p.title}\n${p.goal}` : p.title}
          onMouseEnter={() => prefetchProjectRoom(qc, p.key)}
          onTouchStart={() => prefetchProjectRoom(qc, p.key)}
        >
          <span className="a-project-avatar" title={leadBusy && lead ? `负责人 · ${toneWord(toneOf(lead))}` : '负责人'}>
            <RoleAvatar name={p.avatar} />
            {leadBusy && lead ? <i className={`tone-${toneOf(lead)}`} /> : null}
          </span>
          <MarqueeTitle text={p.title} className="a-gtitle" />
        </Link>
        {canSwitchLane ? <ProjectLaneButton p={p} className="a-laneb" compact /> : null}
        <ProjectExpiry items={[p]} side />
        {canPinProject || pinned ? <ProjectPinButton p={p} className="a-pinb" /> : null}
        {cnt}
      </div>
      {drop.hint}
      {show ? (
        <div className="a-grpb">
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPinFor(t) || isPinned(t)} dragMove={!isEndedProject(p)} onArchive={onArchive} onRename={onRename} />
          ))}
          {ordered.length > list.length || all ? (
            <button type="button" className="a-more" onClick={() => setAll(!all)}>
              <LogoSpace />
              {all ? '收起' : coldPool.length > 0 && list.length === activePool.length ? `已收起 ${coldPool.length} 个闲置话题` : `其余 ${ordered.length - list.length} 个话题`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

/** 最近话题先画 LOOSE_PAGE 个，滚到离底部不到 LOOSE_AHEAD 像素时再画 LOOSE_PAGE 个（数据都在快照里，只是少画些行） */
const LOOSE_PAGE = 50;
const LOOSE_AHEAD = 320;

/** 最近话题的底部：滚到附近自动接着往下画；也是个按钮（键盘、或浏览器没有 IntersectionObserver 时点它） */
const LoadMore: React.FC<{ root: React.RefObject<HTMLDivElement>; at: number; left: number; onMore: () => void }> = ({ root, at, left, onMore }) => {
  const ref = React.useRef<HTMLButtonElement>(null);
  const more = React.useRef<() => void>(onMore);
  more.current = onMore;
  useEffect(() => {
    const el: HTMLButtonElement | null = ref.current;
    if (!el || typeof IntersectionObserver === 'undefined') return undefined;
    // 每画完一页换一个观察者：刚开始观察时会先回调一次，画完它还在视野里（屏幕高、行少）就接着画，直到填满
    const io = new IntersectionObserver(
      (es: IntersectionObserverEntry[]) => {
        if (es.some((e: IntersectionObserverEntry) => e.isIntersecting)) more.current();
      },
      { root: root.current, rootMargin: `0px 0px ${LOOSE_AHEAD}px 0px` },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [root, at]);
  return (
    <button ref={ref} type="button" className="a-more a-loadmore" onClick={onMore}>
      <LogoSpace />
      还有 {left} 个
    </button>
  );
};

const SideSearch: React.FC<{ mini: boolean; onOpen: () => void }> = ({ mini, onOpen }) => (
  <button type="button" className="search" aria-label="搜索" aria-haspopup="dialog" onClick={onOpen} style={mini ? { justifyContent: 'center', padding: 0 } : { textAlign: 'left' }}>
    <Search />
    {!mini ? <><span>搜索话题、对话或 T 号</span><span className="kbd">⌘K</span></> : null}
  </button>
);

const SIDE_MIN = 196;
const SIDE_MAX = 480;
const SIDE_DEF = 240;
const clampSide = (w: number): number => Math.max(SIDE_MIN, Math.min(SIDE_MAX, Math.round(w)));
/** 侧栏宽度：主人拖过就是拖到的宽度，没拖过是 SIDE_DEF。真侧栏和冷启动骨架都用它（T86 体检 S-5：骨架以前没写宽度，
 * 落到样式表里的 248px，真侧栏一出来是 240px，首屏跳 8px） */
const savedSideW = (): number => {
  const raw: number = Number(pref('side_width', String(SIDE_DEF)));
  return Number.isFinite(raw) && raw >= SIDE_MIN ? clampSide(raw) : SIDE_DEF;
};

/** 侧栏本体。快照从外面给：手机抽屉关着时外面一直给同一份，这里整块不重画 */
const SidebarBody = React.memo(function SidebarBody({ data, mini, drawer, open = true, onSearch }: { data: SnapshotResponse; mini: boolean; drawer?: boolean; open?: boolean; onSearch: () => void }) {
  const ui = useUi();
  const loc = useLocation();
  const now: number = useTick(60000);
  const [shown, setShown] = useState<number>(LOOSE_PAGE);
  const scroller = React.useRef<HTMLDivElement>(null);
  const flipRef = useFlip<HTMLDivElement>('.a-tpwrap, .a-grp, .sec, .ss-more', !mini);
  const setScrollRef = useCallback((el: HTMLDivElement | null) => {
    (scroller as React.MutableRefObject<HTMLDivElement | null>).current = el;
    flipRef(el);
  }, [flipRef]);
  const asideRef = React.useRef<HTMLElement>(null);
  const [sideW, setSideW] = useState<number>(savedSideW);
  const [resizing, setResizing] = useState<boolean>(false);
  const startResize = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (mini || drawer) return;
    e.preventDefault();
    const startX: number = e.clientX;
    const startW: number = sideW;
    let latestW: number = startW;
    let raf = 0;
    setResizing(true);
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const onMove = (ev: PointerEvent): void => {
      latestW = clampSide(startW + (ev.clientX - startX));
      if (!raf) {
        raf = window.requestAnimationFrame(() => {
          raf = 0;
          if (asideRef.current) asideRef.current.style.width = `${latestW}px`;
        });
      }
    };
    const onUp = (): void => {
      if (raf) {
        window.cancelAnimationFrame(raf);
        raf = 0;
      }
      setSideW(latestW);
      setResizing(false);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      setPref('side_width', String(latestW));
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  };
  const resetSideWidth = (): void => {
    setSideW(SIDE_DEF);
    setPref('side_width', String(SIDE_DEF));
  };
  const qc = useQueryClient();
  const settingsQuery = useSettings();
  const allPeerSettingsQuery = useAllPeerSettings();
  const peers = usePeers();
  const localOps: readonly string[] | undefined = settingsQuery.data?.data?.ops;
  const peerSettingsMap = allPeerSettingsQuery.data;
  const canPinFor = useCallback(
    (t: SnapshotTopic): boolean => {
      const peerUrl = peerUrlForTopic(t.key) ?? (t.node ? `node:${t.node}` : undefined);
      const ops = peerUrl ? peerSettingsMap?.[peerUrl]?.data?.ops : undefined;
      return canPinTopic(t, localOps, ops);
    },
    [localOps, peerSettingsMap],
  );
  const canPinProject: boolean = canDo(localOps, 'project_pin');
  const canSwitchProjectLane: boolean = canDo(localOps, 'project_lane');
  const canAutoArchive: boolean = canDo(localOps, 'topic_archive');
  const [scanningArch, setScanningArch] = useState<boolean>(false);
  // 桌面上展开的侧栏里，普通话题能拖进专项（v38 project_join），专项下话题能跨专项拖动（project_move）；手机抽屉不开，不和滑动、侧栏手势抢
  const dragOn: boolean = !mini && !drawer && canDo(settingsQuery.data?.data?.ops, 'project_join');
  const moveOn: boolean = !mini && !drawer && canDo(settingsQuery.data?.data?.ops, 'project_move');
  const endedProjects: ReadonlySet<string> = useMemo(
    () => new Set<string>(data.projects.filter(isEndedProject).map((p: SnapshotProject) => p.key)),
    [data.projects],
  );
  const launchData = settingsQuery.data?.data?.launch;
  const termCap = terminalCapabilityOf(settingsQuery.data);
  const termUi = useTerminalUi();
  const peerLaunchEntries = useMemo(
    () => peers.map((peer) => ({ peer, launch: peerSettingsMap?.[peer.url]?.data?.launch })),
    [peers, peerSettingsMap],
  );
  const launchOn: boolean = !!launchData || peerLaunchEntries.some((e) => !!e.launch);
  const [unOpen, setUnOpen] = useState<boolean>(false);
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [expiredOpen, setExpiredOpen] = useState(false);
  const [oldWas, setOldWas] = useState<string>('');
  const [topicMode, setTopicMode] = useState<'ws' | 'time'>(() => (pref('side.topicMode', 'time') === 'ws' ? 'ws' : 'time'));
  const [emptyWsOpen, setEmptyWsOpen] = useState<boolean>(() => pref('ws.__empty__', '0') === '1');
  const [archOpen, setArchOpen] = useState<boolean>(() => pref('ws.__archived__', '0') === '1');
  const [archWas, setArchWas] = useState<string>('');
  const [idleOpen, setIdleOpen] = useState<boolean>(() => pref('ws.__idle__', '0') === '1');
  const [idleWas, setIdleWas] = useState<string>('');
  // 这两个回调要一直是同一个函数：话题行按入参判断要不要重画（TopicRow 的 React.memo），每次都给新函数就等于每行每次都重画
  const { mutate: renameTopic } = useRenameTopic();
  const { mutate: archiveTopic } = useArchiveTopic();
  const handleRename = useCallback((t: SnapshotTopic, title: string): void => {
    renameTopic(
      { key: t.key, title },
      {
        onSuccess: () => toast.message(`已重命名为「${title}」`),
        onError: (err: Error) => toast.error(errorText(err)),
      },
    );
  }, [renameTopic]);
  const handleArchive = useCallback((t: SnapshotTopic, archived: boolean): void => {
    const label: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
    archiveTopic(
      { key: t.key, archived },
      {
        onSuccess: () => {
          toast.message(archived ? `已归档「${label}」` : `已恢复「${label}」（后续不再自动归档）`, {
            action: {
              label: '撤销',
              onClick: () => archiveTopic({ key: t.key, archived: !archived }),
            },
          });
        },
        onError: (err: Error) => toast.error(errorText(err)),
      },
    );
  }, [archiveTopic]);
  const toggleTopicMode = (): void => {
    const next: 'ws' | 'time' = topicMode === 'ws' ? 'time' : 'ws';
    setPref('side.topicMode', next);
    setTopicMode(next);
  };
  const toggleEmptyWs = (): void => {
    setPref('ws.__empty__', emptyWsOpen ? '0' : '1');
    setEmptyWsOpen(!emptyWsOpen);
  };
  const toggleArch = (): void => {
    setPref('ws.__archived__', archOpen ? '0' : '1');
    setArchOpen(!archOpen);
  };
  const runArchiveScan = (): void => {
    if (scanningArch) return;
    setScanningArch(true);
    void sendOp({ op_id: newOpId(), kind: 'topic_archive', payload: { scan: true } }, qc).then((r) => {
      setScanningArch(false);
      if (r.phase === 'done') {
        const m = /批次\s+(a[0-9a-f]{8})/u.exec(r.message || '');
        const batchId: string = m?.[1] ?? '';
        toast.message(r.message || '闲置话题整理好了', batchId ? {
          action: {
            label: '撤销',
            onClick: () => {
              void sendOp({ op_id: newOpId(), kind: 'topic_archive', payload: { undo_batch: batchId } }, qc).then((u) => {
                if (u.phase === 'done') toast.message(u.message || '已撤销本次归档');
                else toast.error(u.message || '撤销没办成');
              });
            },
          },
        } : undefined);
      } else if (r.phase === 'timeout') {
        toast.message('整理请求还在处理中，稍后自动刷新');
      } else {
        toast.error(r.message || '闲置话题整理没办成');
      }
    });
  };
  const toggleIdle = (): void => {
    setPref('ws.__idle__', idleOpen ? '0' : '1');
    setIdleOpen(!idleOpen);
  };
  const touchRef = React.useRef<{ x: number; y: number; t0: number; active: boolean; locked: boolean }>({ x: 0, y: 0, t0: 0, active: false, locked: false });
  useEffect(() => {
    if (!drawer || !open) return;
    // 手机端点击底栏「话题」或菜单打开抽屉时，应从抽屉顶部展示（不跳到中段的 #side-topics）；
    // 仅在显式聚焦专项区域时定位到 #side-projects，其余打开抽屉统一回到顶部。
    if (ui.focus === 'projects') {
      document.getElementById('side-projects')?.scrollIntoView({ block: 'start' });
      return;
    }
    if (scroller.current) scroller.current.scrollTop = 0;
  }, [drawer, open, ui.focus]);
  const derived = useMemo(() => {
    const topics: SnapshotTopic[] = [];
    const topicByKey = new Map<string, SnapshotTopic>();
    const topicsByProject = new Map<string, SnapshotTopic[]>();
    let logoChars = 4;
    let running = 0;
    for (const t of data.topics) {
      topicByKey.set(t.key, t);
      if (t.kind !== 'topic') continue;
      topics.push(t);
      if (t.number) {
        const len = String(t.number).length + 1;
        if (len > logoChars) logoChars = len;
      }
      if (toneOf(t) === 'running') running += 1;
      if (t.project_key) {
        let arr = topicsByProject.get(t.project_key);
        if (!arr) {
          arr = [];
          topicsByProject.set(t.project_key, arr);
        }
        arr.push(t);
      }
    }
    const pins: SnapshotTopic[] = pinnedTopics(topics.filter((t: SnapshotTopic) => !t.archived));
    const qKeys = new Set<string>(data.questions.map((q) => q.topic_key));
    const a: Asks = asks(data, now);
    const act: number = askSum(askNumbers(a, data.asks));
    const stoppedKeys: Set<string> = stoppedSet(a);
    const ids = new Set<string>(data.projects.map((p: SnapshotProject) => p.key));
    const role = stewardName(data);
    const commissions = data.projects.filter(openSteward).length;
    const taken: Set<string> = stewardTakenKeys(data.questions);
    const stewardLeadKeys = new Set<string>(
      data.projects.filter((p) => p.is_steward && p.lead_topic_key).map((p) => p.lead_topic_key as string),
    );
    const stewardWaitTokens = new Set<string>([
      ...stewardPendingQuestions(data).map((q) => q.token),
      ...data.questions.filter((q) => q.state === 'open' && stewardLeadKeys.has(q.topic_key)).map((q) => q.token),
    ]);
    const stewardWaitCount: number = stewardWaitTokens.size;
    const groups: SideProject[] = data.projects.filter(ordinaryProject).map((p: SnapshotProject): SideProject => {
      const members: SnapshotTopic[] = topicsByProject.get(p.key) ?? [];
      const own: SnapshotTopic[] = members.filter((t: SnapshotTopic) => !t.archived).sort(byRecent);
      return {
        p,
        topics: own,
        waiting: own.filter((t: SnapshotTopic) => (isWaiting(t) || qKeys.has(t.key)) && !taken.has(t.key)).length,
        stopped: own.filter((t: SnapshotTopic) => stoppedKeys.has(t.key)).length,
        running: own.filter(isRunning).length,
        earlier: isEarlierProject(p, members, qKeys, now),
      };
    });
    const { live, old, expired } = projectGroups(groups, (x) => x.earlier);
    const liveMain: SideProject[] = [];
    const liveSide: SideProject[] = [];
    for (const x of live) {
      if (isMainLaneProject(x.p)) liveMain.push(x);
      else liveSide.push(x);
    }
    const isHot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || qKeys.has(t.key) || stoppedKeys.has(t.key);
    const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !t.project_key || !ids.has(t.project_key)).sort(byRecent);
    const archivedTopics: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !!t.archived).sort(byRecent);
    const activeLoose: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !t.archived);
    const looseHot: SnapshotTopic[] = activeLoose.filter(isHot);
    // loose 已按最近更新排序。筛选时保持原顺序，避免旧的运行中话题越过较新的回答。
    const numbered: SnapshotTopic[] = activeLoose.filter((t: SnapshotTopic) => isHot(t) || !!t.number);
    const unnumbered: SnapshotTopic[] = activeLoose.filter((t: SnapshotTopic) => !isHot(t) && !t.number);
    const isIdleTopic = (t: SnapshotTopic): boolean => !isHot(t) && !t.unseen && now - t.updated_at > QUIET_DAYS * 86400;
    const freshNumbered: SnapshotTopic[] = numbered.filter((t: SnapshotTopic) => !isIdleTopic(t));
    const recentNumbered: SnapshotTopic[] = freshNumbered.length ? freshNumbered : numbered.slice(0, 5);
    const recentSet = new Set<SnapshotTopic>(recentNumbered);
    const idleNumbered: SnapshotTopic[] = numbered.filter((t: SnapshotTopic) => !recentSet.has(t));
    const wsMap = new Map<string, SnapshotTopic[]>();
    for (const t of numbered) {
      const key: string = (t.workspace || t.config?.workspace || '').trim() || '未分组';
      let arr = wsMap.get(key);
      if (!arr) {
        arr = [];
        wsMap.set(key, arr);
      }
      arr.push(t);
    }
    const wsGroups: SideWorkspace[] = [...wsMap.entries()].map(([name, list]: [string, SnapshotTopic[]]): SideWorkspace => {
      let last = 0;
      let w = 0;
      let st = 0;
      let rn = 0;
      for (const t of list) {
        if (t.updated_at > last) last = t.updated_at;
        if (isWaiting(t) || qKeys.has(t.key)) w += 1;
        if (stoppedKeys.has(t.key)) st += 1;
        if (isRunning(t)) rn += 1;
      }
      return { name, topics: [...list].sort(byRecent), waiting: w, stopped: st, running: rn, last };
    }).sort((x: SideWorkspace, y: SideWorkspace) => {
      const rx: number = x.waiting || x.stopped ? 0 : x.running ? 1 : 2;
      const ry: number = y.waiting || y.stopped ? 0 : y.running ? 1 : 2;
      return rx - ry || y.last - x.last || x.name.localeCompare(y.name);
    });
    const projectByKey = new Map<string, SnapshotProject>(data.projects.map((p: SnapshotProject) => [p.key, p]));
    const waitingItems: SnapshotTopic[] = selectSideWaitingTopics(data, now);
    const waitingKeySet = new Set<string>(waitingItems.map((t: SnapshotTopic) => t.key));
    const waitingOrder = new Map<string, number>(waitingItems.map((t: SnapshotTopic, i: number) => [t.key, i]));
    const miniHotOnes: SnapshotTopic[] = selectMiniHotTopics(topics, isHot, {
      waitingKeys: waitingKeySet,
      waitingOrder,
      stoppedKeys,
    });
    return {
      topicByKey,
      projectByKey,
      waitingItems,
      waitingKeySet,
      pins,
      logoChars,
      act,
      stoppedKeys,
      running,
      role,
      commissions,
      taken,
      stewardWaitCount,
      groups,
      live,
      liveMain,
      liveSide,
      old,
      expired,
      archivedTopics,
      looseHot,
      numbered,
      unnumbered,
      recentNumbered,
      idleNumbered,
      wsMap,
      wsGroups,
      miniHotOnes,
    };
  }, [data, now]);
  const {
    topicByKey, projectByKey, waitingItems, waitingKeySet, pins, logoChars, act, stoppedKeys, running, role, commissions, taken, stewardWaitCount,
    groups, live, liveMain, liveSide, old, expired, archivedTopics, looseHot, numbered, unnumbered, recentNumbered, idleNumbered, wsMap, wsGroups, miniHotOnes,
  } = derived;
  const shownN: number = Math.max(shown, looseHot.length);
  const isOn = (t: SnapshotTopic): boolean => loc.pathname === `/topics/${encodeURIComponent(t.key)}`;
  const idleHere: string = idleNumbered.find(isOn)?.key ?? '';
  if (idleHere !== idleWas) {
    setIdleWas(idleHere);
    if (idleHere && !idleOpen) setIdleOpen(true);
  }
  const archHere: string = archivedTopics.find(isOn)?.key ?? '';
  if (archHere !== archWas) {
    setArchWas(archHere);
    if (archHere && !archOpen) setArchOpen(true);
  }
  // 走进一个更早的专项（它的页或它的话题）时把“更早的专项”打开，侧栏里看得到自己在哪；不记成偏好
  const inProject = (x: SideProject): boolean => {
    const base: string = `/projects/${encodeURIComponent(x.p.key)}`;
    return loc.pathname === base || loc.pathname.startsWith(`${base}/`) || x.topics.some(isOn);
  };
  const oldHere: string = old.find(inProject)?.p.key ?? '';
  if (oldHere !== oldWas) {
    setOldWas(oldHere);
    if (oldHere && !oldOpen) setOldOpen(true);
  }
  const toggleOld = (): void => {
    setPref('grp.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  const configuredWs: string[] = useMemo(
    () => mergeLaunchWorkspacesMulti(launchData, peerLaunchEntries)
      .map((w) => w.name)
      .filter((name: string) => !!name && !wsMap.has(name)),
    [launchData, peerLaunchEntries, wsMap],
  );
  // 手机抽屉：点了链接才收起（换页本来也会收）；展开收起专项、点“还有 N 个”、点搜索框都不收
  const go = (e: React.MouseEvent): void => {
    if (drawer && e.target instanceof Element && e.target.closest('a')) setMenu(false);
  };
  // 手机抽屉左滑关闭手势：拖够 72px 或快速轻扫都收起
  const onDrawerTouchStart = (e: React.TouchEvent<HTMLElement>): void => {
    if (!drawer || e.touches.length !== 1) return;
    touchRef.current = { x: e.touches[0].clientX, y: e.touches[0].clientY, t0: performance.now(), active: true, locked: false };
  };
  const onDrawerTouchMove = (e: React.TouchEvent<HTMLElement>): void => {
    const st = touchRef.current;
    if (!drawer || !st.active || e.touches.length !== 1) return;
    const dx: number = e.touches[0].clientX - st.x;
    const dy: number = e.touches[0].clientY - st.y;
    if (!st.locked) {
      if (Math.abs(dy) > Math.abs(dx) && Math.abs(dy) > 8) {
        st.active = false;
        return;
      }
      if (dx < -10 && Math.abs(dx) > Math.abs(dy)) st.locked = true;
    }
    // 跟手位移直接写到 DOM：走 state 的话每次 touchmove 都要把整个侧栏的分组排序重算一遍
    if (st.locked) {
      e.currentTarget.classList.add('dragging');
      e.currentTarget.style.transform = `translate3d(${Math.min(0, dx)}px, 0, 0)`;
    }
  };
  const onDrawerTouchEnd = (e: React.TouchEvent<HTMLElement>): void => {
    const st = touchRef.current;
    if (!drawer) return;
    const dx: number = e.type === 'touchend' ? e.changedTouches[0].clientX - st.x : 0;
    const vx: number = dx / Math.max(1, performance.now() - st.t0);
    const shouldClose: boolean = st.locked && (dx < -72 || (dx < -24 && vx < -0.4));
    touchRef.current = { x: 0, y: 0, t0: 0, active: false, locked: false };
    e.currentTarget.classList.remove('dragging');
    e.currentTarget.style.removeProperty('transform');
    if (shouldClose) setMenu(false);
  };
  return (
    <TopicDragOn.Provider value={dragOn}>
    <TopicMoveOn.Provider value={moveOn}>
    <aside
      ref={asideRef}
      className={`side a-side${mini ? ' mini' : ''}${drawer ? ` drawer-side${open ? ' open' : ''}` : ''}${resizing ? ' resizing' : ''}`}
      aria-hidden={drawer && !open ? true : undefined}
      onClick={go}
      onTouchStart={drawer ? onDrawerTouchStart : undefined}
      onTouchMove={drawer ? onDrawerTouchMove : undefined}
      onTouchEnd={drawer ? onDrawerTouchEnd : undefined}
      onTouchCancel={drawer ? onDrawerTouchEnd : undefined}
      style={{
        '--tw': logoChars,
        ...(mini || drawer ? {} : { width: sideW }),
      } as React.CSSProperties}
    >
      <div className="brand">
        <div className="logo">C</div>
        {mini ? null : (
          <>
            <span className="name">Covey</span>
            <SyncDot at={data.synced_at} />
            <span className="sp" />
          </>
        )}
        {drawer ? null : (
          <button type="button" aria-label={mini ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!ui.collapsed)} style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--t3)' }}>
            <PanelLeft />
          </button>
        )}
      </div>
      <SideSearch mini={mini} onOpen={onSearch} />
      <div ref={setScrollRef} className="side-scroll" style={{ overflowY: 'auto', flex: 1, minHeight: 0 }} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div onClick={go}>
          {launchOn ? (
            <Link to="/new" className={`row a-nav ${loc.pathname === '/new' ? 'on' : ''}`} title="新话题">
              <Plus className="ic" />
              {mini ? null : <span className="t">新话题</span>}
            </Link>
          ) : null}
          <Link
            to="/butler"
            className={`row a-nav ${loc.pathname === '/butler' ? 'on' : ''}`}
            title="大厅：你、管家和各专项的负责人"
            onMouseEnter={() => prefetchRoom(qc)}
            onTouchStart={() => prefetchRoom(qc)}
          >
            <RoleAvatar name="butler" />
            {mini ? null : <span className="t">大厅</span>}
          </Link>
          <Link to="/board" className={`row a-nav ${loc.pathname === '/' || loc.pathname === '/board' ? 'on' : ''}`} title="看板">
            <LayoutDashboard className="ic" />
            {mini ? null : (
              <>
                <span className="t">看板</span>
                <span className="r">
                  {act ? <em className="a-badge wait" title="要你处理（等你、停住了、可能卡住）">{act} 件</em> : null}
                  {running ? <em className="a-badge run">{running} 在做</em> : null}
                </span>
              </>
            )}
          </Link>
          <Link to="/steward" className={`row a-nav ${loc.pathname === '/steward' ? 'on' : ''}`} aria-label={role}
            title={commissions || stewardWaitCount ? `${role} · ${commissions} 份委托${stewardWaitCount ? ` · ${stewardWaitCount} 待定` : ''}` : role}>
            <Compass className="ic" />
            {mini ? null : <span className="t">{role}</span>}
            {!mini && (stewardWaitCount > 0 || commissions > 0) ? (
              <span className="r">
                {stewardWaitCount > 0 ? <em className="a-badge wait">{stewardWaitCount} 待定</em> : null}
                {commissions > 0 ? <em className="a-badge run">{commissions} 份委托</em> : null}
              </span>
            ) : null}
          </Link>
          {termCap ? (
            <button
              type="button"
              className={`row a-nav${termUi.open ? ' on' : ''}`}
              title="内嵌直连终端（直连本机，零过妙搭）"
              data-testid="sidebar-terminal-btn"
              onClick={() => {
                if (drawer) setMenu(false);
                openTerminal({ cwd: termUi.cwd || termCap.default_cwd });
              }}
            >
              <Terminal className="ic" />
              {mini ? null : (
                <>
                  <span className="t">终端</span>
                  {termUi.connState === 'connected' ? <span className="r"><em className="a-badge run">已连</em></span> : null}
                </>
              )}
            </button>
          ) : null}
          {mini ? (
            <MiniTopics hotOnes={miniHotOnes} pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} waitingKeys={waitingKeySet} />
          ) : (
            <>
              {waitingItems.length ? (
                <WaitingGroup
                  items={waitingItems}
                  projectByKey={projectByKey}
                  isOn={isOn}
                  pathname={loc.pathname}
                  canPinFor={canPinFor}
                  endedProjects={endedProjects}
                />
              ) : null}
              {pins.length ? <PinnedGroup pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} canPinFor={canPinFor} endedProjects={endedProjects} /> : null}
              {groups.length ? (
                <div className="sec" id="side-projects">
                  <span>专项</span>
                  <span>{groups.length}</span>
                </div>
              ) : null}
              {live.length && canSwitchProjectLane ? (
                <>
                  <div className="a-lane-head is-main" data-testid="side-lane-main">
                    <span>主线</span>
                    <em>{liveMain.length}</em>
                  </div>
                  {liveMain.length ? (
                    liveMain.map((x: SideProject) => (
                      <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} taken={taken} lead={x.p.lead_topic_key ? topicByKey.get(x.p.lead_topic_key) : undefined} canPinFor={canPinFor} canPinProject={canPinProject} canSwitchLane={canSwitchProjectLane} onArchive={handleArchive} onRename={handleRename} />
                    ))
                  ) : (
                    <div className="a-lane-empty">暂无主线专项</div>
                  )}
                  <div className="a-lane-head is-side" data-testid="side-lane-side">
                    <span>副线</span>
                    <em>{liveSide.length}</em>
                  </div>
                  {liveSide.length ? (
                    liveSide.map((x: SideProject) => (
                      <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} taken={taken} lead={x.p.lead_topic_key ? topicByKey.get(x.p.lead_topic_key) : undefined} canPinFor={canPinFor} canPinProject={canPinProject} canSwitchLane={canSwitchProjectLane} onArchive={handleArchive} onRename={handleRename} />
                    ))
                  ) : (
                    <div className="a-lane-empty">暂无副线专项</div>
                  )}
                </>
              ) : (
                live.map((x: SideProject) => (
                  <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} taken={taken} lead={x.p.lead_topic_key ? topicByKey.get(x.p.lead_topic_key) : undefined} canPinFor={canPinFor} canPinProject={canPinProject} canSwitchLane={canSwitchProjectLane} onArchive={handleArchive} onRename={handleRename} />
                ))
              )}
              {old.length ? (
                <section className={`a-archive${oldOpen ? ' open' : ''}`} aria-label="更早的专项">
                  <button type="button" className="a-archive-toggle" aria-expanded={oldOpen} aria-controls={`${drawer ? 'drawer' : 'side'}-earlier-projects`} onClick={toggleOld}>
                    <span>更早的专项</span>
                    <span className="a-archive-count">{old.length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {/* 分组只负责收放；里面仍是同一级专项，不套用子话题的缩进和竖线。 */}
                  {oldOpen ? (
                    <div className="a-archive-list" id={`${drawer ? 'drawer' : 'side'}-earlier-projects`}>
                      {old.map((x: SideProject) => (
                        <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} taken={taken} lead={x.p.lead_topic_key ? topicByKey.get(x.p.lead_topic_key) : undefined} canPinFor={canPinFor} canPinProject={canPinProject} canSwitchLane={canSwitchProjectLane} onArchive={handleArchive} onRename={handleRename} />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {expired.length ? (
                <section className={`a-archive${expiredOpen ? ' open' : ''}`} aria-label="已过期">
                  <button type="button" className="a-archive-toggle" aria-expanded={expiredOpen} onClick={() => setExpiredOpen(!expiredOpen)}>
                    <span>已过期</span><span className="a-archive-count">{expired.length}</span><ChevronRight aria-hidden="true" />
                  </button>
                  {expiredOpen && expired.map((x) => (
                    <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} taken={taken} lead={x.p.lead_topic_key ? topicByKey.get(x.p.lead_topic_key) : undefined} canPinFor={canPinFor} canPinProject={canPinProject} canSwitchLane={canSwitchProjectLane} onArchive={handleArchive} onRename={handleRename} />
                  ))}
                </section>
              ) : null}
              <div className="sec a-sech" id="side-topics" title={groups.length ? '不属于专项的话题' : undefined}>
                <span>{topicMode === 'ws' ? '工作区与会话' : '最近话题'} <b className="a-secn">{numbered.length}</b></span>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  {canAutoArchive && idleNumbered.length > 0 ? (
                    <button
                      type="button"
                      className="a-modebtn"
                      disabled={scanningArch}
                      onClick={runArchiveScan}
                      title="扫描并归档闲置话题（自动补齐要点，随时可恢复）"
                    >
                      {scanningArch ? '整理中…' : '整理归档'}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="a-modebtn"
                    onClick={toggleTopicMode}
                    title={topicMode === 'ws' ? '切换为按最近时间平铺' : '切换为按工作区分组'}
                  >
                    {topicMode === 'ws' ? '按时间' : '按工作区'}
                  </button>
                </span>
              </div>
              {topicMode === 'ws' ? (
                <>
                  {wsGroups.map((x: SideWorkspace, idx: number) => (
                    <WorkspaceGroup key={x.name} x={x} now={now} defaultOpen={idx < 5} stoppedKeys={stoppedKeys} launchOn={launchOn} canPinFor={canPinFor} onArchive={handleArchive} onRename={handleRename} />
                  ))}
                  {configuredWs.length ? (
                    <section className={`a-archive a-ws-empty${emptyWsOpen ? ' open' : ''}`} aria-label="其他工作区">
                      <button type="button" className="a-archive-toggle" aria-expanded={emptyWsOpen} onClick={toggleEmptyWs}>
                        <span>其他工作区（暂无会话）</span>
                        <span className="a-archive-count">{configuredWs.length}</span>
                        <ChevronRight aria-hidden="true" />
                      </button>
                      {emptyWsOpen ? (
                        <div className="a-archive-list">
                          {configuredWs.map((wsName: string) => (
                            <div key={wsName} className="a-ws-idle">
                              <FolderOpen className="a-wsic" aria-hidden="true" />
                              <span className="a-gtitle" title={wsName}>{wsName}</span>
                              {launchOn ? (
                                <Link
                                  to={`/new?workspace=${encodeURIComponent(wsName)}`}
                                  className="a-wsadd show"
                                  title={`在 ${wsName} 新建会话`}
                                  aria-label={`在 ${wsName} 新建会话`}
                                >
                                  <Plus />
                                </Link>
                              ) : null}
                            </div>
                          ))}
                        </div>
                      ) : null}
                    </section>
                  ) : null}
                </>
              ) : (
                <>
                  {recentNumbered.slice(0, shownN).map((t: SnapshotTopic) => (
                    <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPinFor(t) || isPinned(t)} onArchive={handleArchive} onRename={handleRename} />
                  ))}
                  {recentNumbered.length > shownN ? (
                    <LoadMore root={scroller} at={shownN} left={recentNumbered.length - shownN} onMore={() => setShown(shownN + LOOSE_PAGE)} />
                  ) : null}
                  {idleNumbered.length ? (
                    <section className={`a-archive a-tp-idle${idleOpen ? ' open' : ''}`} aria-label="闲置会话">
                      <button type="button" className="a-archive-toggle" aria-expanded={idleOpen} onClick={toggleIdle}>
                        <span>闲置会话</span>
                        <span className="a-archive-count">{idleNumbered.length}</span>
                        <ChevronRight aria-hidden="true" />
                      </button>
                      {idleOpen ? (
                        <div className="a-archive-list">
                          {idleNumbered.map((t: SnapshotTopic) => (
                            <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPinFor(t) || isPinned(t)} onArchive={handleArchive} onRename={handleRename} />
                          ))}
                        </div>
                      ) : null}
                    </section>
                  ) : null}
                </>
              )}
              {archivedTopics.length ? (
                <section className={`a-archive a-tp-archived${archOpen ? ' open' : ''}`} aria-label="已归档会话">
                  <button type="button" className="a-archive-toggle" aria-expanded={archOpen} onClick={toggleArch}>
                    <span>已归档会话</span>
                    <span className="a-archive-count">{archivedTopics.length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {archOpen ? (
                    <div className="a-archive-list">
                      {archivedTopics.map((t: SnapshotTopic) => (
                        <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} onArchive={handleArchive} onRename={handleRename} />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {unnumbered.length ? (
                <>
                  <div className={`a-grp a-old${unOpen ? ' open' : ''}`}>
                    <div className="a-grph">
                      <button type="button" className="a-chev" aria-expanded={unOpen} aria-label={unOpen ? '收起未编号的话题' : '展开未编号的话题'} onClick={() => setUnOpen(!unOpen)}>
                        <ChevronRight />
                      </button>
                      <button type="button" className="a-gname" onClick={() => setUnOpen(!unOpen)}>未编号</button>
                      <em className="a-cnt">{unnumbered.length}</em>
                    </div>
                    {unOpen ? (
                      <div className="a-grpb">
                        {unnumbered.map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} pin={canPinFor(t) || isPinned(t)} onRename={handleRename} />)}
                      </div>
                    ) : null}
                  </div>
                </>
              ) : null}
            </>
          )}
        </div>
      </div>
      <div className="sidefoot">
        <Link to="/settings" className={`sidelink${loc.pathname.startsWith('/settings') ? ' on' : ''}`} title="设置" aria-label="设置">
          <Settings />
          {mini ? null : <span>设置</span>}
        </Link>
        {mini ? null : <QuickThemePicker active={!drawer || open} />}
        {mini ? null : <Avatar />}
      </div>
      {!mini && !drawer ? (
        <div
          className="a-sresizer"
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整侧边栏宽度"
          title="拖动调整宽度 · 双击重置"
          onPointerDown={startResize}
          onDoubleClick={resetSideWidth}
        />
      ) : null}
    </aside>
    </TopicMoveOn.Provider>
    </TopicDragOn.Provider>
  );
});

/** 侧栏：电脑上常驻，跟着快照走；手机上是抽屉，关着时留着关上那一刻的快照（不跟着每秒的刷新重排分组），打开时换成最新的 */
const Sidebar: React.FC<{ mini: boolean; drawer?: boolean; open?: boolean; onSearch: () => void }> = ({ mini, drawer, open = true, onSearch }) => {
  const { data } = useSnapshot();
  const intents = usePinIntents();
  const projectIntents = useProjectPinIntents();
  const projectLaneIntents = useProjectLaneIntents();
  const [held, setHeld] = useState<SnapshotResponse | undefined>(data);
  // 只有抽屉用得着留一份：开着时跟着换，关着时不动（还没有留过就先留下第一份）
  if (drawer && (open || !held) && held !== data) setHeld(data);
  const raw: SnapshotResponse | undefined = !drawer || open ? data : held ?? data;
  const shown: SnapshotResponse | undefined = useMemo(() => withPins(raw, intents, projectIntents, projectLaneIntents), [raw, intents, projectIntents, projectLaneIntents]);
  if (!shown) return null;
  return <SidebarBody data={shown} mini={mini} drawer={drawer} open={open} onSearch={onSearch} />;
};

/** 妙搭平台在右下角悬浮的“妙搭生成”（@lark-apaas/client-toolkit 的 Watermark，挂在 #root 下、不在 .cv 里）。
 * 底栏给它留出右侧宽度；键盘弹起时让配置行占用这段高度，发送键留在上一行。 */
function badgeGap(): { right: number; bottom: number } {
  const w: number = window.innerWidth;
  const vv = window.visualViewport;
  const h: number = vv ? vv.offsetTop + vv.height : window.innerHeight;
  const els: Element[] = [...document.querySelectorAll('[data-custom-element$="-watermark-mobile"]')];
  for (const [x, y] of [[w - 24, h - 30], [w - 40, h - 40]]) {
    for (const el of document.elementsFromPoint(x, y)) {
      if (el !== document.body && el !== document.documentElement && el.id !== 'root' && !el.closest('.cv')) els.push(el);
    }
  }
  let right = 0;
  let bottom = 0;
  for (const el of els) {
    const r: DOMRect = el.getBoundingClientRect();
    if (r.width > 0 && r.width < w * 0.6 && r.bottom > h - 70 && r.top < h) {
      right = Math.max(right, Math.ceil(w - r.left + 6));
      bottom = Math.max(bottom, Math.ceil(h - r.top));
    }
  }
  return { right, bottom };
}

function usePlatformBadgeGap(desktop: boolean) {
  const [gap, setGap] = useState({ right: 0, bottom: 0 });
  useEffect(() => {
    if (desktop) return;
    const measure = (): void => {
      const next = badgeGap();
      setGap(prev => prev.right === next.right && prev.bottom === next.bottom ? prev : next);
    };
    measure();
    // 它是页面载入、问过平台以后才挂上的，主人点“不再显示”又会拿掉：盯着 #root 的直接子节点
    const root: HTMLElement | null = document.getElementById('root');
    const mo = new MutationObserver(() => window.requestAnimationFrame(measure));
    if (root) mo.observe(root, { childList: true });
    window.addEventListener('resize', measure);
    window.visualViewport?.addEventListener('resize', measure);
    window.visualViewport?.addEventListener('scroll', measure);
    return () => {
      mo.disconnect();
      window.removeEventListener('resize', measure);
      window.visualViewport?.removeEventListener('resize', measure);
      window.visualViewport?.removeEventListener('scroll', measure);
    };
  }, [desktop]);
  return gap;
}

/** 手机（<768px）底部标签栏：话题（左侧，从左往右呼出抽屉）、看板、大厅、专项、设置。直接切换路由并配合后台预热实现「先切再加载」 */
const TabBar: React.FC = () => {
  const qc = useQueryClient();
  const loc = useLocation();
  const nav = useNavigate();
  const ui = useUi();
  const { data } = useSnapshot();
  const now: number = useTick(60000);
  // 和看板、侧栏同一个数（projectData.ts asks）
  const act: number = data ? askSum(askNumbers(asks(data, now), data.asks)) : 0;
  const goTab = (to: string): void => {
    if (ui.menu) setMenu(false);
    if (loc.pathname === to) return;
    nav(to);
  };
  const onTopics: boolean = (ui.menu && ui.focus === 'topics') || (loc.pathname.startsWith('/topics/') && !ui.menu);
  return (
    <nav className="nb-tabs" aria-label="主导航">
      <button
        type="button"
        className={onTopics ? 'on' : ''}
        onClick={() => setMenu(!ui.menu, 'topics')}
      >
        <ListTree />
        <span>话题</span>
      </button>
      <button type="button" className={(loc.pathname === '/' || loc.pathname === '/board') && !ui.menu ? 'on' : ''} onClick={() => goTab('/board')}>
        <LayoutDashboard />
        <span>看板</span>
        {act ? <em>{act}</em> : null}
      </button>
      <button
        type="button"
        className={loc.pathname === '/butler' && !ui.menu ? 'on' : ''}
        onTouchStart={() => prefetchRoom(qc)}
        onClick={() => goTab('/butler')}
      >
        <Sparkles />
        <span>大厅</span>
      </button>
      <button type="button" className={(loc.pathname === '/projects' || loc.pathname.startsWith('/projects/')) && !ui.menu ? 'on' : ''} onClick={() => goTab('/projects')}>
        <FolderOpen />
        <span>专项</span>
      </button>
      <button type="button" className={loc.pathname.startsWith('/settings') && !ui.menu ? 'on' : ''} onClick={() => goTab('/settings')}>
        <Settings />
        <span>设置</span>
      </button>
    </nav>
  );
};

/** 侧栏底栏快捷配色按钮：不跳页即可实时切换 6 套精选配色与 3 种 T 号风格。
 * 浮层经 Portal 挂到 body 的 ThemeLayer 上并做 fixed 防溢出定位，避免被 .side { overflow: hidden } 裁切。 */
const QuickThemePicker: React.FC<{ active?: boolean }> = ({ active = true }) => {
  const ui = useUi();
  const [open, setOpen] = useState<boolean>(false);
  const [layout, setLayout] = useState<ThemePopLayout | null>(null);
  const wrapRef = React.useRef<HTMLSpanElement>(null);
  const btnRef = React.useRef<HTMLButtonElement>(null);
  const popRef = React.useRef<HTMLDivElement>(null);

  const updateLayout = useCallback((): void => {
    const btn: HTMLButtonElement | null = btnRef.current;
    if (!btn) return;
    const rect: DOMRect = btn.getBoundingClientRect();
    setLayout(
      computeThemePopLayout(
        { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom },
        { width: window.innerWidth, height: window.innerHeight },
      ),
    );
  }, []);

  // 移动端抽屉收起时自动关闭浮层，避免抽屉关闭后浮层悬空残留
  useEffect(() => {
    if (!active && open) setOpen(false);
  }, [active, open]);

  useLayoutEffect(() => {
    if (!open) {
      setLayout(null);
      return undefined;
    }
    updateLayout();
    const onViewportChange = (): void => updateLayout();
    window.addEventListener('resize', onViewportChange);
    window.addEventListener('scroll', onViewportChange, true);
    const sideEl: Element | null = btnRef.current?.closest('.side') ?? null;
    const ro: ResizeObserver | null = typeof ResizeObserver === 'function' ? new ResizeObserver(onViewportChange) : null;
    if (ro && sideEl) ro.observe(sideEl);
    return () => {
      window.removeEventListener('resize', onViewportChange);
      window.removeEventListener('scroll', onViewportChange, true);
      ro?.disconnect();
    };
  }, [open, updateLayout]);

  useEffect(() => {
    if (!open) return undefined;
    return watchPopDismiss({
      triggerRef: wrapRef,
      popRef,
      onClose: () => setOpen(false),
    });
  }, [open]);

  const cur = paletteMeta(ui.palette);
  const popover = open && layout && typeof document !== 'undefined'
    ? createPortal(
        <ThemeLayer>
          <div
            ref={popRef}
            className="sf-theme-pop"
            role="dialog"
            aria-label="快捷切换外观配色"
            style={{
              left: layout.left,
              width: layout.width,
              ...(layout.top !== undefined ? { top: layout.top } : {}),
              ...(layout.bottom !== undefined ? { bottom: layout.bottom } : {}),
              maxHeight: layout.maxHeight,
            }}
          >
            <div className="sf-theme-hd">主题配色</div>
            <div className="sf-swatches">
              {PALETTES.map((p) => (
                <button
                  key={p.key}
                  type="button"
                  className={`sf-swatch${ui.palette === p.key ? ' on' : ''}`}
                  onClick={() => setPalette(p.key)}
                  title={p.desc}
                >
                  <span className="sf-ring" style={{ background: `linear-gradient(135deg, ${p.swatches.bg} 45%, ${p.swatches.accent} 45%)` }} />
                  <span>{p.name}</span>
                </button>
              ))}
            </div>
            <div className="sf-theme-hd" style={{ marginTop: 2 }}>T 号风格</div>
            <div className="sf-seg" role="radiogroup" aria-label="T 号风格">
              {BADGE_STYLES.map((b) => (
                <button
                  key={b.key}
                  type="button"
                  role="radio"
                  aria-checked={ui.badgeStyle === b.key}
                  className={ui.badgeStyle === b.key ? 'on' : undefined}
                  title={b.desc}
                  onClick={() => setBadgeStyle(b.key)}
                >
                  {b.name}
                </button>
              ))}
            </div>
          </div>
        </ThemeLayer>,
        document.body,
      )
    : null;

  return (
    <span className="sf-theme-wrap" ref={wrapRef}>
      <button
        ref={btnRef}
        type="button"
        className={`sf-theme-btn${open ? ' on' : ''}`}
        onClick={() => setOpen((v) => !v)}
        title={`切换配色（当前：${cur.name}）`}
        aria-label="切换配色"
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        <Palette />
        <span>配色</span>
      </button>
      {popover}
    </span>
  );
};

/** 同步 Chrome/PWA theme-color、底色，并在移动端检测飞书容器、standalone PWA 与软键盘同帧响应 */
function useMobileNativeShell(desktop: boolean, palette: UiState['palette'], light: boolean): { inFeishu: boolean; kbOpen: boolean } {
  const [inFeishu] = useState<boolean>(() => typeof navigator !== 'undefined' && /Lark|Feishu/i.test(navigator.userAgent));
  const [kbOpen, setKbOpen] = useState<boolean>(false);

  useNoZoom();
  useKeyboardFit(!desktop, setKbOpen);

  useEffect(() => {
    const bg: string = paletteMeta(palette).swatches.bg;
    document.documentElement.style.backgroundColor = bg;
    document.body.style.backgroundColor = bg;
    let themeMeta: HTMLMetaElement | null = document.querySelector('meta[name="theme-color"]');
    if (!themeMeta) {
      themeMeta = document.createElement('meta');
      themeMeta.name = 'theme-color';
      document.head.appendChild(themeMeta);
    }
    themeMeta.content = bg;
    const statusMeta: HTMLMetaElement | null = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
    if (statusMeta) statusMeta.content = light ? 'default' : 'black-translucent';
  }, [palette, light]);

  useEffect(() => {
    const standalone: boolean =
      !desktop &&
      ((typeof window.matchMedia === 'function' &&
        (window.matchMedia('(display-mode: standalone)').matches || window.matchMedia('(display-mode: fullscreen)').matches)) ||
        (navigator as Navigator & { standalone?: boolean }).standalone === true);
    document.documentElement.classList.toggle('covey-standalone', standalone);
    return () => {
      document.documentElement.classList.remove('covey-standalone');
    };
  }, [desktop]);

  return { inFeishu, kbOpen };
}

/**
 * 同步停了（超过 3 分钟没收到 Covey 的推送）或连不上服务器时，每一页顶上都说一句：现在看到的是旧数据。
 * 以前只有侧栏的小点（手机上在抽屉里）和看板页头说，别的页看不出来。灰字，不用橙色（docs/ui.md 第 7 节）
 */
const StaleBar: React.FC<{ words: string; onRetry: () => void }> = ({ words, onRetry }) => (
  <div className="stale-bar" role="status">
    <span>{words}</span>
    <button type="button" onClick={onRetry}>刷新</button>
  </div>
);

const StaleBarHost: React.FC<{
  syncedAt: string | null | undefined;
  down: boolean;
  pathname: string;
  onRetry: () => void;
  onActiveChange: (active: boolean) => void;
}> = React.memo(({ syncedAt, down, pathname, onRetry, onActiveChange }) => {
  const staleNow: number = useTick(15000);
  const liveSyncedAt: string | null = useSyncedAt();
  const effectiveSyncedAt: string | null | undefined = liveSyncedAt ?? syncedAt;
  const behind: string = effectiveSyncedAt ? staleWords(effectiveSyncedAt, staleNow * 1000) : '';
  const shownAt: string = effectiveSyncedAt ? hhmm(Date.parse(effectiveSyncedAt) / 1000) : '';
  const words: string = down
    ? `连不上服务器，显示的是${shownAt ? ` ${shownAt} 的` : '旧'}数据`
    : behind && pathname !== '/' && pathname !== '/board'
      ? `Covey ${behind}，显示的是${shownAt ? ` ${shownAt} 的` : '旧'}数据`
      : '';
  useEffect(() => {
    onActiveChange(Boolean(words));
  }, [words, onActiveChange]);
  if (!words) return null;
  return <StaleBar words={words} onRetry={onRetry} />;
});

const Shell: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const ui = useUi();
  useStaleReload();
  const { inFeishu, kbOpen } = useMobileNativeShell(desktop, ui.palette, ui.light);
  const gap = usePlatformBadgeGap(desktop);
  const motionRef = usePageMotion<HTMLElement>(!desktop);
  const { isLoading, isError, error, refetch, data, fetchStatus } = useSnapshot();
  const loc = useLocation();
  const nav = useNavigate();
  const snapDataRef = React.useRef<SnapshotResponse | undefined>(data);
  snapDataRef.current = data;
  // 没网时请求是挂起的（不算出错）；有旧数据就接着显示，顶上说明
  const down: boolean = !!data && (isError || fetchStatus === 'paused');
  const [hasStale, setHasStale] = useState<boolean>(false);
  const handleRetry = useCallback(() => { void refetch(); }, [refetch]);
  const [drawerReady, setDrawerReady] = useState<boolean>(false);
  const [searchOpen, setSearchOpen] = useState<boolean>(false);
  const searchOpenRef = React.useRef<boolean>(false);
  searchOpenRef.current = searchOpen;
  const openSearch = useCallback(() => setSearchOpen(true), []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229) return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  // W51 FEAT-028：全局快捷键 Ctrl/⌘+Shift+J 按后端 waiting_keys 顺序顺延跳转到下一个等你处理的话题
  useEffect(() => {
    let composing = false;
    const onCompStart = (): void => { composing = true; };
    const onCompEnd = (): void => { composing = false; };
    const scrollToQuestion = (): void => {
      const anchor = document.querySelector('[data-question-anchor="1"]');
      if (anchor && typeof anchor.scrollIntoView === 'function') {
        anchor.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      if (!isJumpNextWaitingShortcut(e, composing)) return;
      const activeEl: Element | null = typeof document !== 'undefined' ? document.activeElement : null;
      if (isEditableTarget(e.target) || isEditableTarget(activeEl)) return;
      if (searchOpenRef.current || isModalOrPopoverOpen(typeof document !== 'undefined' ? document : null, e.target) || isModalOrPopoverOpen(typeof document !== 'undefined' ? document : null, activeEl)) return;
      e.preventDefault();
      const snap = snapDataRef.current;
      if (!snap) {
        toast.message('正在加载工作台数据');
        return;
      }
      const butlerKey: string = snap.butler_key ?? snap.topics.find((t: SnapshotTopic) => t.kind === 'butler')?.key ?? '';
      let currentTopicKey = '';
      const topicMatch = /^\/topics\/([^/?#]+)/u.exec(loc.pathname);
      const projMatch = /^\/projects\/([^/?#]+)/u.exec(loc.pathname);
      if (topicMatch) {
        try {
          currentTopicKey = decodeURIComponent(topicMatch[1]);
        } catch {
          currentTopicKey = topicMatch[1];
        }
      } else if (loc.pathname === '/butler') {
        currentTopicKey = butlerKey;
      } else if (projMatch) {
        let pKey: string = projMatch[1];
        try {
          pKey = decodeURIComponent(projMatch[1]);
        } catch {
          /* keep raw */
        }
        const proj = snap.projects.find((p: SnapshotProject) => p.key === pKey);
        currentTopicKey = proj?.lead_topic_key ?? '';
      }
      const result = nextWaitingTopic(snap, Math.floor(Date.now() / 1000), { currentTopicKey });
      if (result.kind === 'empty') {
        toast.message('目前没有等你处理的话题');
        return;
      }
      if (result.kind === 'stay') {
        scrollToQuestion();
        toast.message('当前已是唯一等你处理的话题');
        return;
      }
      const projectByKey = new Map<string, SnapshotProject>(snap.projects.map((p: SnapshotProject) => [p.key, p]));
      const href: string = waitingTopicHref(result.topic, projectByKey);
      nav(href);
      window.requestAnimationFrame(scrollToQuestion);
    };
    window.addEventListener('compositionstart', onCompStart, true);
    window.addEventListener('compositionend', onCompEnd, true);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('compositionstart', onCompStart, true);
      window.removeEventListener('compositionend', onCompEnd, true);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [loc.pathname, nav]);
  useWarmup();
  useEffect(() => setMenu(false), [loc.pathname]);
  useEffect(() => notePath(loc.pathname), [loc.pathname]);
  useEffect(() => {
    if (desktop) return undefined;
    if (ui.menu) {
      setDrawerReady(true);
      return undefined;
    }
    const id: number = window.setTimeout(() => setDrawerReady(true), 400);
    return () => window.clearTimeout(id);
  }, [desktop, ui.menu]);
  useMatch('/');
  const cls: string = `${themeClass(ui)}${desktop ? '' : ' m'}${inFeishu ? ' in-feishu' : ''}${kbOpen ? ' kb-open' : ''}${hasStale ? ' has-stale' : ''}`;
  // 数据还没到：在取，或没网时请求挂着（这时不算“在载入”，以前会落到各页自己的空白上）
  if (isLoading || (!data && !isError)) {
    return (
      <div className={cls} data-testid="first-load">
        <div className="app">
          {desktop ? (
            <>
              {ui.collapsed ? (
                <div className="side mini" style={{ gap: 12, paddingTop: 16 }}>
                  <Skeleton className="h-8 w-8" />
                </div>
              ) : (
                <div className="side" style={{ gap: 12, paddingTop: 16, width: savedSideW() }}>
                  <Skeleton className="h-6 w-24" />
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-7 w-full" />
                  <Skeleton className="h-7 w-3/4" />
                </div>
              )}
              <div className="main" />
            </>
          ) : (
            // 手机没有侧栏：骨架也是单栏（顶栏一行、几行内容），载入后不整页换版式
            <div className="main" style={{ padding: '14px 14px 0', display: 'flex', flexDirection: 'column', gap: 12 }}>
              <Skeleton className="h-7 w-32" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-3/4" />
            </div>
          )}
          {fetchStatus === 'paused' ? <p className="first-note" role="status">没有网络，连上后会自动载入。</p> : null}
        </div>
      </div>
    );
  }
  if (isError && !data) {
    return (
      <div className={cls}>
        <div style={{ display: 'grid', placeItems: 'center', height: '100dvh', gap: 12, textAlign: 'center' }}>
          <p style={{ color: 'var(--fail)' }}>{errorText(error)}</p>
          {/* 原生按钮加站里的 .btn：全站只有这一处用 ui/button，它把 radix 的 Slot 和 cva 带进了首屏包（T86 体检第 13 条） */}
          <button type="button" className="btn sm" onClick={() => void refetch()}>
            重试
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className={cls}>
      <div
        className="app"
        data-platform-badge={(!desktop && gap.right > 0) || undefined}
        style={{ '--badge-right': `${gap.right}px`, '--badge-bottom': `${gap.bottom}px` } as React.CSSProperties}
      >
        {desktop ? <Sidebar mini={ui.collapsed} onSearch={openSearch} /> : null}
        <main className="main" ref={motionRef}>
          <StaleBarHost syncedAt={data.synced_at} down={down} pathname={loc.pathname} onRetry={handleRetry} onActiveChange={setHasStale} />
          <Outlet />
        </main>
        {!desktop && (drawerReady || ui.menu) ? (
          <>
            <div className={`scrim${ui.menu ? ' open' : ''}`} onClick={() => setMenu(false)} />
            <Sidebar mini={false} drawer open={ui.menu} onSearch={openSearch} />
          </>
        ) : null}
        {desktop ? null : <TabBar />}
      </div>
      <QuotaOrb />
      <FilePreviewHost />
      <TerminalHost />
      <ProjectMoveConfirm />
      <Suspense fallback={null}>
        {searchOpen ? <SearchDialog onClose={() => setSearchOpen(false)} /> : null}
      </Suspense>
    </div>
  );
};

export default Shell;
export { Plus };

