import React, { Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { PaneRedirect, usePaneFocused, usePaneInSplit, usePaneLocation, usePaneNavigate } from './PaneContext';
import { Brain, ChevronRight, FileText, Home, ImageIcon, Link2, Lock, MessageSquare, MoreHorizontal, NotebookPen, NotebookText, PanelRight, Pencil, Play, Plus } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useReport, useRoomTurns, useSnapshot, useSnapshotTier, useWebContract, useWebOps, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { getDraft, markSeenSent, setDraft } from '@client/src/lib/conv-store';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { seenToken } from '@client/src/data/topicSeen';
import { usePageVisible } from './ConvBits';
import { whenIdle } from '@client/src/lib/idle';
import { dayKey, shortWhen } from './format';
import { Head } from './Shell';
import { Conversation } from './Conversation';
import { SessionChip } from './SessionChip';
import { lazyPage } from './pages';
import { Pill, useTick } from './ui';
import { haltWords, isHalted, leadOf, metrics, ownTopics, projectKeyOfPath, projectNote, projectPill, projectResultTopic, type ProjectMetrics } from './projectData';
import { pictureUrl, RoleAvatar, TopicBadge } from './RoleAvatar';
import { openAvatarZoom } from './AvatarLightbox';
import { SchedulerBackupBar } from './SchedulerBackupBar';
import { ProjectMenu, ProjectOps, reopenProject, type ProjectMenuView } from './ProjectOps';
import { ProjectLaneButton, ProjectPinButton } from './PinBits';
import { sendQuiet, useOutboxOp } from './sendOp';
import { copyActionLink, projectActionFlags, projectHref, useActionCaps } from './actions';
import { ProjectTitleEdit } from './TitleEdit';
import { openAvatarPicker } from './ProjectAvatarPicker';
import { briefOf, type Brief } from './briefData';
import { RESOURCES_ID, oneBrief, stripWords, type OneBrief } from './briefOne';
import { withQuote } from './progressData';
import { TIMELINE_ID } from './reportView';
import { Sheet } from './m/Sheet';
import { NoteSheet } from './NoteSheet';
import type { NoteExcerptRequest } from './noteExcerptCtx';
import { buildFeishuExcerptMarkdown, isNotesSupported } from './noteModel';
import {
  appendExcerptToNote,
  dispatchNoteComposerInsert,
  setMobileNoteOpen,
  toggleGlobalNoteRail,
  toggleGlobalRightRail,
  toggleMobileNoteOpen,
  useGlobalNoteRailState,
  useMobileNoteOpen,
  useNoteComposerAppendSignal,
  useNoteEntry,
  useStashedExcerpts,
} from './noteStore';
import './recover.css';
import './mproj.css';
import { compareTopicsByRecent, openQuestionKeys, selectProjectStatus, selectTopicView } from './topicSelectors';
import './projects.css';
import './projectmenu.css';
// 简报的两张样式表跟着专项页一起挂（简报本身按需载入）：它们一直随专项页这一块载入，里面几条通用类名（.st-run 这类）
// 别的页也碰得到，挪走会让那几页的样子跟着变
import './brief.css';
import './briefone.css';
import './m/project-brief.css';

/** 专项页（对话优先）：打开 /projects/<key> 默认直接进入负责人「对话」，
 * 电脑顶栏与分屏头统一提供「对话 | 简报 | 记忆」三个页签，话题与文件并入简报页资源轨；
 * 手机是一行 46px 的页头（← · 专项名 · 「简报 / 对话」胶囊 · ⋯），记忆、上下文、前往管家、改名、换头像、收尾停止收进 ⋯ 底部面板，
 * 对话最上面一行简报摘要条跟着对话滚走。
 * 旧地址 /progress、/graph 跳去 /brief，/report 跳去 /brief#bo-timeline，/rail 跳去 /brief#resources，/chat 始终进入负责人对话。
 *
 * 对话、简报、记忆各自按需载入（React.lazy）：专项页本身很轻，冷启动时页头和骨架先出来，
 * 不等对话、编辑器那几大块一起下载解析完。 */
type View = 'chat' | 'brief' | 'memory';

const ProjectBriefOne = lazyPage(() => import('./ProjectBriefOne'));
const ProjectMemory = lazyPage(() => import('./ProjectMemory'));

/** 电脑单层 44px 页头内联三分段页签：对话 | 简报 | 记忆（窄档自动收成图标以保标题与右侧菜单） */
const ProjectTabs: React.FC<{ base: string; view: View }> = ({ base, view }) => {
  const items: [View, string, string][] = [
    ['chat', '', '对话'],
    ['brief', '/brief', '简报'],
    ['memory', '/memory', '记忆'],
  ];
  const icons: Record<View, React.ReactNode> = {
    chat: <MessageSquare className="pj-tab-ic" strokeWidth={1.7} aria-hidden="true" />,
    brief: <FileText className="pj-tab-ic" strokeWidth={1.7} aria-hidden="true" />,
    memory: <Brain className="pj-tab-ic" strokeWidth={1.7} aria-hidden="true" />,
  };
  const on = (v: View): string => (view === v ? 'on' : '');
  const warm = (v: View): void => {
    if (v === 'brief') void ProjectBriefOne.preload().catch(() => undefined);
    else if (v === 'memory') void ProjectMemory.preload().catch(() => undefined);
  };
  return (
    <div className="tabs pj-tabs" role="tablist" aria-label="专项视图">
      {items.map(([v, path, label]) => (
        <Link
          key={v}
          to={`${base}${path}`}
          className={on(v)}
          role="tab"
          aria-selected={view === v}
          aria-label={label}
          title={label}
          data-testid={`project-tab-${v}`}
          onMouseEnter={() => warm(v)}
          onFocus={() => warm(v)}
        >
          {icons[v]}
          <span className="pj-tab-tx">{label}</span>
        </Link>
      ))}
    </div>
  );
};

/** 已结束专项只读底条：替换输入框，已做完的专项提供主按钮「重新打开专项」。点了专项先画成在做（乐观），这一条马上换回输入框，
 * 不再藏起按钮干等 Covey 推回新状态；没办成退回只读并 toast 原因 */
const EndedReadOnlyBar: React.FC<{ p: SnapshotProject; finished: boolean }> = ({ p, finished }) => {
  const op = useOutboxOp();
  return (
    <div className="pj-ended-bar" role="note" data-testid="project-ended-readonly-bar">
      <div className="pj-ended-inner">
        <div className="pj-ended-info">
          <Lock aria-hidden="true" />
          <div className="pj-ended-tx">
            <div className="pj-ended-title">{finished ? '本专项已结束，当前为只读状态' : '本专项已取消，当前为只读状态'}</div>
            <div className="pj-ended-sub">
              {op.line || (finished ? '历史对话和产物均可回看，如需继续推进请先重新打开。' : '历史对话和产物均可随时查阅。')}
            </div>
          </div>
        </div>
        {finished && op.phase !== 'done' ? (
          <div className="pj-ended-acts">
            <button
              type="button"
              className="btn pri pj-reopen-btn"
              disabled={op.busy}
              data-testid="project-reopen-btn"
              onClick={() => void reopenProject(op, p.key)}
            >
              <Play aria-hidden="true" />
              <span>重新打开专项</span>
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
};

/** 护栏停住的专项（T647 P0-3，docs/ui.md 2.2）：头部下面一条红色“停住了 · 原因”和「继续」。继续发 reopen，
 * 同飞书停住卡上的继续（Covey 把专项改回在做、唤醒次数重新数，token 用完的从现在重新算）；专项先画成在做，这一条马上收起 */
const HaltBar: React.FC<{ p: SnapshotProject }> = ({ p }) => {
  const op = useOutboxOp();
  return (
    <div className="pj-halt" role="status">
      <span className="pj-hw">{haltWords(p)}</span>
      <span className="pj-hn">{op.line || `已暂停，负责人不会继续推进${/token/iu.test(p.status_reason) ? '；继续后 token 重新计数' : ''}`}</span>
      {op.phase === 'done' ? null : (
        <button type="button" className="btn sm pri" disabled={op.busy} onClick={() => void reopenProject(op, p.key)}>
          <Play /> 继续
        </button>
      )}
      {/* v34：同停住卡上的收尾（Covey 认 project_finish 时才有） */}
      {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly />}
    </div>
  );
};

/** 对话还没到时的骨架：几条一左一右的灰条，和对话同样的位置；对话一到就换掉（不再空白干挂一行「载入对话…」）。
 * 对话已经挂上、轮次还没到时，骨架浮在对话区上面（pj-skelbox 高度是 0），轮次一到拿掉它，下面的东西不跟着动 */
const ChatSkel: React.FC = () => (
  <div className="pj-skel" aria-busy="true" aria-label="正在载入对话" data-testid="project-chat-skeleton">
    <i className="pj-skel-day" />
    <i className="pj-skel-msg out" />
    <i className="pj-skel-msg in" />
    <i className="pj-skel-msg in s" />
    <i className="pj-skel-msg out s" />
  </div>
);

/** 还没有负责人那一路时，退回 v1：话题列表 + 选中话题的对话。手机上列表上面补一个说话的入口（开新话题、带着专项名去找管家），
 * 不会只剩一串话题、不知道该和谁说 */
const Fallback: React.FC<{ topics: SnapshotTopic[]; qKeys: ReadonlySet<string>; sel: string | undefined; desktop: boolean; live: boolean; entry?: React.ReactNode }> = ({ topics, qKeys, sel, desktop, live, entry }) => {
  const list: SnapshotTopic[] = [...topics].sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b, { qKeys, live }));
  const cur: SnapshotTopic | undefined = list.find((t: SnapshotTopic) => t.key === sel)
    ?? list.find((t: SnapshotTopic) => selectTopicView(t, { qKeys, live }).waiting)
    ?? list.find((t: SnapshotTopic) => selectTopicView(t, { qKeys, live }).doing)
    ?? list[0];
  const listEl = (
    <div className={desktop ? 'rp pj-fb-side' : 'scroll pj-fb'}>
      {desktop ? null : entry}
      <div className="rps">
        {list.map((t: SnapshotTopic) => (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`row${cur?.key === t.key && desktop ? ' on' : ''}`}>
            <i className={`dot tone-${selectTopicView(t, { qKeys, live }).tone}`} /><TopicBadge number={t.number} /><span className="t">{t.title}</span>
          </Link>
        ))}
        {!list.length ? <p className="t3 a-pempty">这个专项还没有话题。</p> : null}
      </div>
    </div>
  );
  if (!desktop) return listEl;
  return (
    <div className="pj-fb-wrap">
      {listEl}
      {cur ? (
        <Suspense fallback={<div className="pj-fb-main" />}>
          <Conversation key={cur.key} topicKey={cur.key} mode="topic" placeholder="对这个话题说一句" />
        </Suspense>
      ) : <div className="pj-fb-main" />}
    </div>
  );
};

/** 冷启动时本地缓存里还没有这个专项：保留路由并提示正在同步，等待线上快照 */
const SyncingPage: React.FC = () => (
  <>
    <Head title="专项" back="/lobby" />
    <p className="sync-wait" role="status">正在同步最新状态…</p>
  </>
);

/** 对话最上面一行简报摘要（手机，跟着对话滚走、不吸顶）：球在谁手上的那颗点、等你 / 待核对 / 在做 / 做完几个动作，右边「简报 ›」。
 * 没有要动的（briefOne.ts stripWords 是空串）时不画，不留一条空条 */
const BriefStrip: React.FC<{ p: SnapshotProject; snap: SnapshotResponse; base: string }> = ({ p, snap, base }) => {
  const now: number = useTick(30000);
  const b: Brief = useMemo(() => briefOf(p, snap, now), [p, snap, now]);
  const o: OneBrief = useMemo(() => oneBrief(b, p, snap, now), [b, p, snap, now]);
  const words: string = stripWords(b, o);
  if (!words) return null;
  return (
    <Link to={`${base}/brief`} className="pj-strip" data-testid="project-brief-strip" aria-label={`简报：${words}`}>
      <span className="pj-strip-in">
        <i className={`pj-dot h-${o.hold}`} aria-hidden="true" />
        <span className="pj-strip-t">{words}</span>
        <span className="pj-strip-go">简报<ChevronRight aria-hidden="true" /></span>
      </span>
    </Link>
  );
};

/** 页头右边的轻描边胶囊：对话页是「简报」，简报页是「对话」；外面一圈 44px 见方好点，里面的胶囊 28px 高 */
const SwitchCap: React.FC<{ to: string; brief: boolean }> = ({ to, brief }) => (
  <Link to={to} className="pj-cap" data-testid={brief ? 'project-cap-chat' : 'project-cap-brief'}>
    <span className="pj-cap-in">{brief ? <MessageSquare aria-hidden="true" /> : <NotebookText aria-hidden="true" />}{brief ? '对话' : '简报'}</span>
  </Link>
);

/** 一行：图标、字、右边的小字或箭头；Link 或按钮 */
const SheetRow: React.FC<{ icon: React.ReactNode; label: string; note?: React.ReactNode; to?: string; on?: boolean; onClick?: () => void; testid?: string }> = ({ icon, label, note, to, on, onClick, testid }) => {
  const body = (
    <>
      <span className="pj-sh-ic" aria-hidden="true">{icon}</span>
      <span className="pj-sh-l">{label}</span>
      {note ? <span className="pj-sh-n">{note}</span> : null}
      {on ? <span className="pj-sh-on">当前</span> : <ChevronRight className="pj-sh-chev" aria-hidden="true" />}
    </>
  );
  return to ? (
    <Link to={to} className={`pj-sh-row${on ? ' on' : ''}`} aria-current={on ? 'page' : undefined} onClick={onClick} data-testid={testid}>{body}</Link>
  ) : (
    <button type="button" className="pj-sh-row" onClick={onClick} data-testid={testid}>{body}</button>
  );
};

/** 手机页头 ⋯ 打开的底部面板：目标、三个去处（对话、简报、记忆，当前这一处标出来）、上下文、开新话题、改名、换头像、前往管家，
 * 最下面是收尾、停止（同电脑标题栏 ⋯ 的那几颗，ProjectOps）。点了去别处的先收起面板 */
const ProjectSheet: React.FC<{
  open: boolean;
  onClose: () => void;
  p: SnapshotProject;
  lead: SnapshotTopic | undefined;
  view: View;
  base: string;
  pill: React.ReactNode;
  started: string;
  newTo: string | null;
  onRename: (() => void) | undefined;
  onAvatar: (() => void) | undefined;
  onOpenNote?: () => void;
  halted: boolean;
}> = ({ open, onClose, p, lead, view, base, pill, started, newTo, onRename, onAvatar, onOpenNote, halted }) => {
  const goal: string = projectNote(p);
  const later = (fn: () => void) => (): void => {
    onClose();
    fn();
  };
  return (
    <Sheet open={open} onClose={onClose} title={p.title} className="pj-sheet">
      <div className="pj-sh-head">
        <span className="pj-sh-av"><RoleAvatar name={p.avatar} size={28} zoom zoomLabel={`${p.title} · 负责人`} /></span>
        <span className="pj-sh-st">{pill}{started ? <span className="pj-sh-when">{started}</span> : null}</span>
      </div>
      {goal ? <p className="pj-sh-goal">{p.goal ? <b>目标</b> : null}{goal}</p> : null}
      <nav className="pj-sh-list" aria-label="专项里的几处">
        <SheetRow icon={<MessageSquare />} label="和负责人对话" to={base} on={view === 'chat'} onClick={onClose} testid="project-sheet-chat" />
        <SheetRow icon={<NotebookText />} label="简报" to={`${base}/brief`} on={view === 'brief'} onClick={onClose} testid="project-sheet-brief" />
        <SheetRow icon={<Brain />} label="记忆" to={`${base}/memory`} on={view === 'memory'} onClick={onClose} testid="project-sheet-memory" />
        {onOpenNote ? <SheetRow icon={<NotebookPen />} label="专项总记" onClick={later(onOpenNote)} testid="project-sheet-note" /> : null}
      </nav>
      <div className="pj-sh-list">
        {lead ? (
          <div className="pj-sh-row pj-sh-ctx">
            <span className="pj-sh-ic" aria-hidden="true"><FileText /></span>
            <span className="pj-sh-l">负责人的上下文</span>
            <Suspense fallback={null}><SessionChip topic={lead} /></Suspense>
          </div>
        ) : null}
        {newTo ? <SheetRow icon={<Plus />} label="在这个专项开新话题" to={newTo} onClick={onClose} testid="project-sheet-new" /> : null}
        {onRename ? <SheetRow icon={<Pencil />} label="改专项名" onClick={later(onRename)} testid="project-sheet-rename" /> : null}
        {onAvatar ? <SheetRow icon={<ImageIcon />} label="换负责人头像" onClick={later(onAvatar)} testid="project-sheet-avatar" /> : null}
        <SheetRow icon={<Link2 />} label="复制链接" onClick={later(() => copyActionLink(projectHref(p.key)))} testid="project-sheet-copy-link" />
        <SheetRow icon={<Home />} label="前往管家" to="/butler" onClick={onClose} testid="project-sheet-butler" />
      </div>
      {halted ? null : <ProjectOps p={p} className="pj-sh-ops" />}
    </Sheet>
  );
};

const ProjectPage: React.FC = () => {
  const loc = usePaneLocation();
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const inSplit: boolean = usePaneInSplit();
  const paneFocused: boolean = usePaneFocused();
  const key: string = projectKeyOfPath(loc.pathname);
  const desktop: boolean = useIsDesktop();
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);
  const [renaming, setRenaming] = useState<boolean>(false);
  const { data: snap } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const live: boolean = tier === 'live';
  const caps = useActionCaps();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const globalNote = useGlobalNoteRailState();
  const mobileNoteOpen: boolean = useMobileNoteOpen('project', key);
  const projectNoteEntry = useNoteEntry('project', key);
  const projectStashed = useStashedExcerpts('project', key);
  const rest: string = key ? loc.pathname.slice(`/projects/${encodeURIComponent(key)}`.length) : '';
  const needReport: boolean = Boolean(key) && rest.startsWith('/brief');
  const { data: rep } = useReport(key, needReport);
  const rawProj: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === key);
  const leadNow: SnapshotTopic | undefined = snap && rawProj ? leadOf(snap, rawProj) : undefined;
  const leadComposerSignal = useNoteComposerAppendSignal(leadNow?.key ?? '');
  const isThisProjectInRail: boolean = Boolean(
    globalNote.open && globalNote.activeTarget?.scope === 'project' && globalNote.activeTarget.key === key,
  );
  const noteOpen: boolean = noteSupported && (
    desktop
      ? isThisProjectInRail && globalNote.railTab === 'notes'
      : mobileNoteOpen
  );
  const progressOpen: boolean = desktop && isThisProjectInRail && globalNote.railTab === 'progress';
  const noteFeishuLinked: boolean = Boolean(
    (projectNoteEntry.loaded ? projectNoteEntry.meta?.feishu : undefined)
    ?? rawProj?.note_meta?.feishu,
  );
  const onToggleProjectNote = useCallback((): void => {
    if (!key) return;
    if (desktop) {
      toggleGlobalNoteRail({ scope: 'project', key, projectKey: key });
    } else {
      toggleMobileNoteOpen('project', key);
    }
  }, [desktop, key]);
  const onToggleRightRail = useCallback((): void => {
    if (!key || !desktop) return;
    toggleGlobalRightRail({ scope: 'project', key, projectKey: key }, 'progress');
  }, [desktop, key]);
  const onProjectNoteExcerpt = useCallback((req: NoteExcerptRequest): void => {
    if (!key) return;
    const excerptMd: string = buildFeishuExcerptMarkdown({
      heading: req.heading,
      text: req.text,
      kind: req.kind,
    });
    if (!excerptMd) return;
    const srcTopicKey: string | undefined = req.topicKey || leadNow?.key || undefined;
    const srcSeq: number | undefined = req.origSeq ?? req.seq;
    void appendExcerptToNote(
      'project',
      key,
      {
        excerpt: excerptMd,
        sourceTopicKey: srcTopicKey,
        sourceSeq: srcSeq,
        heading: req.heading,
        openRailTarget: desktop ? { scope: 'project', key, projectKey: key } : undefined,
        openMobile: !desktop,
      },
      qc,
    ).then((res) => {
      if (res.mode === 'feishu') {
        toast.success('已追加到专项总记飞书文档');
      } else if (res.mode === 'stashed') {
        toast.message('已暂存摘录，请在右侧创建或关联飞书文档后自动带入');
      } else if (res.timeout) {
        toast.message(res.message);
      } else {
        toast.error(res.message);
      }
    });
  }, [key, leadNow?.key, desktop, qc]);
  // 手机对话页：负责人对话还没取到（也没有上次存下的尾巴）时画骨架。和对话自己取的是同一份查询（同一个键，不多取）
  const phoneChat: boolean = !desktop && !!leadNow && (rest === '' || rest.startsWith('/chat') || rest.startsWith('/t/'));
  const room = useRoomTurns(phoneChat, phoneChat ? key : null, leadNow?.key ?? null, { scope: 'lead' });
  const closeSheet = useCallback((): void => setSheetOpen(false), []);
  const leadRoom = useMemo(
    () => (leadNow && key ? { scope: 'lead' as const, lead: { key: leadNow.key, project: key } } : undefined),
    [leadNow?.key, key],
  );

  // 点进专项页（对话、简报、记忆哪一页都算）就是看过了这个专项的结果：负责人代表整个专项的「有结果」，记为看过一次；
  // 待在页上时又有话题做完（做完的那个话题或它的版本变了）再记一次。只在这一格正显示、页面在前台、焦点在这一格时记
  const paneActive: boolean = usePaneActive();
  const pageVisible: boolean = usePageVisible();
  const leadResult: boolean = Boolean(leadNow && selectTopicView(leadNow).unreadResult);
  const resultTopic: SnapshotTopic | undefined = leadResult && snap && rawProj ? projectResultTopic(snap, rawProj) : undefined;
  const leadSeenSig: string = leadNow ? `${seenToken(leadNow)}:${resultTopic?.key ?? ''}:${resultTopic?.updated_at ?? ''}` : '';
  useEffect(() => {
    if (!leadNow || !leadResult || !paneActive || !pageVisible || !paneFocused) return;
    if (!markSeenSent(leadNow.key, leadSeenSig)) return;
    sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: leadNow.key, payload: {} });
  }, [leadNow?.key, leadResult, paneActive, pageVisible, paneFocused, leadSeenSig, qc]);

  useEffect(() => {
    setSheetOpen(false);
    setRenaming(false);
  }, [key]);
  useEffect(() => {
    setSheetOpen(false);
  }, [loc.pathname]);
  useEffect(() => whenIdle(() => {
    void ProjectBriefOne.preload().catch(() => undefined);
  }, 1500), []);

  const [pageEl, setPageEl] = useState<HTMLDivElement | null>(null);
  const [narrowTabs, setNarrowTabs] = useState<boolean>(false);
  useEffect(() => {
    if (!desktop || !pageEl) {
      setNarrowTabs(false);
      return undefined;
    }
    const sync = (): void => {
      const w: number = pageEl.getBoundingClientRect().width;
      if (w > 0) setNarrowTabs(w <= 360);
    };
    sync();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(sync);
    ro.observe(pageEl);
    return () => ro.disconnect();
  }, [desktop, pageEl]);

  if (!snap) return desktop ? null : (
    <>
      <Head title="专项" back="/lobby" />
      <ChatSkel />
    </>
  );
  // 非 /projects/<key> 路径（如分屏切焦或保活冻结过渡帧）绝不触发回看板跳转
  if (!key) return null;
  // 本地缓存是裁剪过的子集，找不到专项不代表它不存在；等线上快照到达后再决定是否回看板（分屏态仅重定向本窗格，不劫持聚焦格）
  if (!rawProj) return live ? (inSplit ? <PaneRedirect to="/" replace /> : <Navigate to="/" replace />) : <SyncingPage />;
  const p: SnapshotProject = rawProj;
  const base: string = `/projects/${encodeURIComponent(key)}`;
  if (inSplit && !paneFocused) {
    if (rest.startsWith('/progress') || rest.startsWith('/graph')) return <PaneRedirect to={`${base}/brief`} replace />;
    if (rest.startsWith('/report')) return <PaneRedirect to={{ pathname: `${base}/brief`, hash: `#${TIMELINE_ID}` }} replace />;
    if (rest.startsWith('/rail')) return <PaneRedirect to={{ pathname: `${base}/brief`, hash: `#${RESOURCES_ID}` }} replace />;
  }
  // compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到简报对应锚点或对话；/chat 始终进对话，/brief 始终进简报
  if (rest.startsWith('/progress') || rest.startsWith('/graph')) return <Navigate to={`${base}/brief`} replace />;
  if (rest.startsWith('/report')) return <Navigate to={{ pathname: `${base}/brief`, hash: `#${TIMELINE_ID}` }} replace />;
  if (rest.startsWith('/rail')) return <Navigate to={{ pathname: `${base}/brief`, hash: `#${RESOURCES_ID}` }} replace />;
  const q = new URLSearchParams(loc.search);
  const forceChat: boolean = rest === '' && (q.has('turn') || q.has('switch'));
  const view: View = forceChat || rest.startsWith('/chat') || rest.startsWith('/t/')
    ? 'chat'
    : rest.startsWith('/brief')
      ? 'brief'
      : rest.startsWith('/memory')
        ? 'memory'
        : 'chat';
  const qKeys: Set<string> = openQuestionKeys(snap);
  const topics: SnapshotTopic[] = ownTopics(snap, p);
  const lead: SnapshotTopic | undefined = leadNow;
  const projStatus = selectProjectStatus(p);
  const isEnded: boolean = projStatus.finished || projStatus.cancelled;
  const halted: boolean = isHalted(p);
  const pFlags = projectActionFlags(p, caps);
  const m: ProjectMetrics = metrics(rep, p, topics);
  const { tone: pillTone, text: pillText } = projectPill(
    p,
    topics.map((x: SnapshotTopic) => selectTopicView(x, { qKeys, live }).tone),
    lead,
    { qKeys, live },
  );
  const started: string = m.startedAt ? `${dayKey(m.startedAt) === dayKey(Date.now() / 1000) ? '今天 ' : ''}${shortWhen(m.startedAt)} 起` : '';
  const selTopic: string | undefined = rest.startsWith('/t/') ? decodeURIComponent(rest.slice(3)) : undefined;
  const canEditAvatar: boolean = pFlags.avatar;
  const canRenameProj: boolean = pFlags.rename;
  const canNewHere: boolean = pFlags.newTopic;
  const newTo: string = `/new?project=${encodeURIComponent(p.key)}`;
  const startRename: (() => void) | undefined = canRenameProj ? () => setRenaming(true) : undefined;
  const pickAvatar = (r: DOMRect, inMain: boolean): void => openAvatarPicker(p.key, { left: r.left, right: r.right, top: r.top, bottom: r.bottom }, inMain);
  const avSize: number = desktop ? 24 : 20;
  const openHeadAvatar = (r: DOMRect): void => {
    const src: string | undefined = pictureUrl(p.avatar);
    if (!src) {
      if (canEditAvatar) pickAvatar(r, true);
      return;
    }
    openAvatarZoom({
      name: p.avatar ?? '',
      src,
      label: `${p.title} · 负责人`,
      onChangeAvatar: canEditAvatar ? () => pickAvatar(r, true) : undefined,
    });
  };
  const avatarTag: React.ReactNode = canEditAvatar ? (
    <button
      type="button"
      className="pj-av-btn"
      title="点击放大查看负责人头像（可更换）"
      aria-label={`查看或更换「${p.title}」的负责人头像`}
      data-testid="project-head-avatar"
      onClick={(e: React.MouseEvent<HTMLButtonElement>) => openHeadAvatar(e.currentTarget.getBoundingClientRect())}
    >
      <RoleAvatar name={p.avatar} size={avSize} zoom={false} />
    </button>
  ) : (
    <span className="pj-av-static"><RoleAvatar name={p.avatar} size={avSize} zoom zoomLabel={`${p.title} · 负责人`} /></span>
  );
  const pill: React.ReactNode = <Pill tone={pillTone} text={pillText} big />;
  // 带着专项名去找管家说（没有负责人的专项，手机上话题列表上面那个入口）
  const toButler = (): void => {
    if (snap.butler_key) setDraft(snap.butler_key, withQuote(`关于专项「${p.title}」`, getDraft(snap.butler_key)));
    void nav('/butler');
  };
  const panelWord: string = view === 'memory' ? '记忆' : '';
  const phoneTitle: React.ReactNode = panelWord && !renaming
    ? <>{panelWord}<span className="pj-ttl-p"> · {p.title}</span></>
    : view === 'brief' && !renaming
      ? <>{p.title}<span className="pj-ttl-suf"> · 简报</span></>
      : <ProjectTitleEdit p={p} editing={renaming} onEditingChange={setRenaming} tapToEdit={false} />;
  const phoneRight: React.ReactNode = (
    <>
      {noteSupported ? (
        <button
          type="button"
          className={`m-hdr-note-btn${noteOpen ? ' is-on' : ''}`}
          data-testid="project-mobile-note-btn"
          aria-label="专项总记"
          aria-pressed={noteOpen}
          onClick={onToggleProjectNote}
        >
          <NotebookPen strokeWidth={1.6} aria-hidden="true" />
          <span>{projectStashed.length > 0 ? `笔记 ${projectStashed.length}` : '笔记'}</span>
        </button>
      ) : null}
      <ProjectLaneButton p={p} className="btn sm" />
      {view === 'chat' || view === 'brief' ? <SwitchCap to={view === 'brief' ? base : `${base}/brief`} brief={view === 'brief'} /> : null}
      <button
        type="button"
        className="ib pj-more"
        aria-label="专项操作：记忆、上下文、改名、收尾"
        aria-haspopup="dialog"
        aria-expanded={sheetOpen}
        data-testid="project-more"
        onClick={() => setSheetOpen(true)}
      >
        <MoreHorizontal />
      </button>
    </>
  );
  const leadDone: number = lead?.progress?.plan_done ?? lead?.running?.plan_done ?? 0;
  const leadTotal: number = lead?.progress?.plan_total ?? lead?.running?.plan_total ?? 0;
  const mobileSub: React.ReactNode = desktop
    ? undefined
    : isEnded
      ? <span>{projStatus.finished ? '已结束' : '已取消'} · {topics.length} 个话题</span>
      : (
        <>
          <span className="short">负责人</span>
          <span className="m-conv-sub-sep">·</span>
          <span className={`m-conv-sub-txt tone-${pillTone}`}>
            {pillText || (pillTone === 'running' && leadTotal > 0 ? `在做 · 第 ${leadDone}/${leadTotal} 步` : pillTone === 'running' ? '在做' : pillTone === 'waiting' ? '等你' : pillTone === 'stopped' ? '停住了' : '空闲')}
          </span>
        </>
      );
  const railOpen: boolean = desktop && globalNote.open;
  const menuViews: ProjectMenuView[] | undefined = desktop && narrowTabs ? [
    { key: 'chat', to: base, label: '对话', icon: <MessageSquare strokeWidth={1.7} aria-hidden="true" />, active: view === 'chat' },
    {
      key: 'brief',
      to: `${base}/brief`,
      label: '简报',
      icon: <FileText strokeWidth={1.7} aria-hidden="true" />,
      active: view === 'brief',
      onWarm: () => void ProjectBriefOne.preload().catch(() => undefined),
    },
    {
      key: 'memory',
      to: `${base}/memory`,
      label: '记忆',
      icon: <Brain strokeWidth={1.7} aria-hidden="true" />,
      active: view === 'memory',
      onWarm: () => void ProjectMemory.preload().catch(() => undefined),
    },
  ] : undefined;
  return (
    <div ref={setPageEl} className={`pj-page${railOpen ? ' rail-open' : ''}`} data-testid="project-page">
      <Head
        title={desktop ? <ProjectTitleEdit p={p} editing={renaming} onEditingChange={setRenaming} tapToEdit={desktop} /> : phoneTitle}
        mSub={mobileSub}
        badge={desktop ? pill : undefined}
        tags={avatarTag}
        back={desktop ? undefined : panelWord ? base : '/lobby'}
        expand={desktop}
        editing={!desktop && renaming}
        right={
          desktop ? (
            <>
              <ProjectPinButton p={p} className="btn sm" />
              <ProjectLaneButton p={p} className="btn sm" />
              <ProjectTabs base={base} view={view} />
              <button
                type="button"
                className={`btn sm tdr-btn${progressOpen ? ' is-on' : ''}`}
                data-testid="project-progress-open"
                aria-pressed={progressOpen}
                aria-label="进度与产物"
                title="打开右侧进度与话题总览"
                onClick={onToggleRightRail}
              >
                <PanelRight strokeWidth={1.6} aria-hidden="true" />
                <span>进度</span>
              </button>
              {noteSupported ? (
                <button
                  type="button"
                  className={`btn sm nr-open-btn${noteOpen ? ' is-on' : ''}`}
                  data-testid="project-note-open"
                  aria-pressed={noteOpen}
                  aria-label="专项总记"
                  title={noteFeishuLinked ? '专项总记（已关联飞书文档）' : '打开专项总记'}
                  onClick={onToggleProjectNote}
                >
                  <NotebookPen strokeWidth={1.6} aria-hidden="true" />
                  <span className="nr-open-tx">笔记</span>
                  {projectStashed.length > 0 ? <span className="nr-open-n short">{projectStashed.length}</span> : null}
                  {noteFeishuLinked ? <span className="nr-open-dot" aria-label="已关联飞书文档" /> : null}
                </button>
              ) : null}
              {lead ? (
                <span className="pj-hfold" data-pj-fold="sess">
                  <SessionChip topic={lead} />
                </span>
              ) : null}
              {canNewHere ? (
                <Link to={newTo} className="btn sm pj-new-btn" title={`在「${p.title}」下直接开新话题`} aria-label="新话题" data-testid="project-new-topic-btn">
                  <Plus aria-hidden="true" />
                  <span className="pj-new-tx">新话题</span>
                </Link>
              ) : null}
              {halted && !narrowTabs ? null : (
                <ProjectMenu
                  key={p.key}
                  p={p}
                  onRename={halted ? undefined : startRename}
                  views={menuViews}
                  hideOps={halted}
                />
              )}
            </>
          ) : phoneRight
        }
      />
      {halted ? <HaltBar key={p.key} p={p} /> : null}
      {lead && !isEnded ? <SchedulerBackupBar role="lead" /> : null}
      {desktop ? null : (
        <>
          <ProjectSheet
            open={sheetOpen}
            onClose={closeSheet}
            p={p}
            lead={lead}
            view={view}
            base={base}
            pill={pill}
            started={started}
            newTo={canNewHere ? newTo : null}
            onRename={startRename}
            onAvatar={canEditAvatar ? () => pickAvatar(document.querySelector('.cv .mtop')?.getBoundingClientRect() ?? new DOMRect(0, 0, 0, 46), true) : undefined}
            onOpenNote={noteSupported ? () => setMobileNoteOpen('project', p.key, true) : undefined}
            halted={halted}
          />
          {noteSupported ? (
            <NoteSheet
              open={mobileNoteOpen}
              onClose={() => setMobileNoteOpen('project', p.key, false)}
              topic={lead}
              topicKey={lead?.key ?? ''}
              topicTitle={p.title}
              project={p}
              projectKey={p.key}
              fixedScope="project"
              topicReadOnly={isEnded}
              noteReadOnly={isEnded}
              onInsertComposer={lead && !isEnded ? (md: string) => dispatchNoteComposerInsert(lead.key, md) : undefined}
              onNavigateTopic={(tk: string) => nav(`/topics/${encodeURIComponent(tk)}`)}
            />
          ) : null}
        </>
      )}
      <div className={desktop ? 'pj-body-wrap' : `pj-body-wrap pj-body v-${view}`}>
        <Suspense fallback={view === 'chat' ? <ChatSkel /> : <div className="pj-wait" aria-busy="true" />}>
          {view === 'brief' ? (
            <ProjectBriefOne key={p.key} p={p} snap={snap} lead={lead} base={base} rep={rep} topics={topics} />
          ) : view === 'memory' ? (
            <ProjectMemory key={p.key} p={p} />
          ) : lead ? (
            <Conversation
              key={lead.key}
              topicKey={lead.key}
              mode="chat"
              who="负责人"
              room={leadRoom}
              onNoteExcerpt={!noteSupported || isEnded ? undefined : onProjectNoteExcerpt}
              composerAppendSignal={leadComposerSignal}
              head={desktop ? undefined : room.data ? null : <div className="pj-skelbox"><ChatSkel /></div>}
              lead={desktop ? undefined : <BriefStrip p={p} snap={snap} base={base} />}
              readonly={isEnded ? <EndedReadOnlyBar p={p} finished={projStatus.finished} /> : undefined}
              placeholder="发消息给负责人"
            />
          ) : (
            <Fallback
              topics={topics}
              qKeys={qKeys}
              sel={selTopic}
              desktop={desktop}
              live={live}
              entry={(
                <div className="pj-nolead" data-testid="project-nolead">
                  <p>这个专项还没有负责人对话。在专项里开个新话题，或者带着专项名去找管家说。</p>
                  <div className="pj-nolead-acts">
                    {canNewHere ? <Link className="btn pri" to={newTo}><Plus aria-hidden="true" />开新话题</Link> : null}
                    <button type="button" className="btn" onClick={toButler}>找管家说</button>
                  </div>
                </div>
              )}
            />
          )}
        </Suspense>
      </div>
    </div>
  );
};
export default ProjectPage;
