import React, { useCallback, useEffect, useState } from 'react';
import { Link, Outlet, useLocation, useNavigate, useMatch } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Archive, ArchiveRestore, ArrowLeft, Bot, ChevronDown, ChevronRight, FolderOpen, LayoutDashboard, ListTree, Menu, Palette, PanelLeft, Pencil, Plus, Search, Settings, Share2, Sparkles } from 'lucide-react';
import { toast } from 'sonner';
import { Skeleton } from '@/components/ui/skeleton';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { prefetchRoom, prefetchTurns, useArchiveTopic, useRenameTopic, useSettings, useSnapshot, useWarmup } from '@client/src/hooks/use-workbench';
import { ageMs, errorText } from '@client/src/lib/workbench-format';
import { byRecent, hhmm, isRunning, isWaiting, pref, setPref, staleWords, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { MarqueeTitle } from './MarqueeTitle';
import { FilePreviewDrawer } from './FilePreviewDrawer';
import { setBadgeStyle, setCollapsed, setMenu, setPalette, useUi, type UiState } from './store';
import { notePath, useBack } from './navBack';
import { BADGE_STYLES, PALETTES, paletteMeta } from './palettes';
import { listTone } from './topicText';
import { askNumbers, asks, askSum, haltWords, isHalted, stoppedSet, type Asks } from './projectData';
import './covey.css';
import './tags.css';
import './unify.css';
import './craft.css';
import './themes.css';
import './mobile-native.css';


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
const TopicRow = React.memo(function TopicRow({
  t, active, stopped, mini, onArchive, onRename,
}: {
  t: SnapshotTopic; active: boolean; stopped?: boolean; mini?: boolean;
  onArchive?: (t: SnapshotTopic, archived: boolean) => void;
  onRename?: (t: SnapshotTopic, title: string) => void;
}) {
  const qc = useQueryClient();
  const loc = useLocation();
  const tn: ToneKey = stopped ? 'stopped' : listTone(t);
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
    <div className="a-tpwrap">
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
              className={`a-tp${active ? ' on' : ''}${t.unseen ? ' unseen' : ''}${tn === 'cancelled' || tn === 'idle' || archived ? ' dim' : ''}`}
              title={name}
              aria-label={t.unseen ? `${name}（做完还没看）` : name}
              onMouseEnter={() => prefetchTurns(qc, t.key)}
              onTouchStart={() => prefetchTurns(qc, t.key)}
            >
              {/* 夜航 v2：一行一条不折行；T645：行首是话题头像（彩色 T 号，状态点在它右下角），标题左对齐成一条线，行尾不再写 T 号 */}
              <TopicLogo n={t.number} tone={tn} />
              <MarqueeTitle text={t.title} className="a-tt" />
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

interface SideProject {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  waiting: number;
  stopped: number;
  running: number;
  last: number;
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
  onArchive: (t: SnapshotTopic, archived: boolean) => void;
  onRename: (t: SnapshotTopic, title: string) => void;
}> = ({ x, now, defaultOpen, stoppedKeys, launchOn, onArchive, onRename }) => {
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
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} onArchive={onArchive} onRename={onRename} />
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
};

const ProjectGroup: React.FC<{
  x: SideProject;
  snap: SnapshotResponse;
  stoppedKeys: ReadonlySet<string>;
  onArchive: (t: SnapshotTopic, archived: boolean) => void;
  onRename: (t: SnapshotTopic, title: string) => void;
}> = ({ x, snap, stoppedKeys, onArchive, onRename }) => {
  const loc = useLocation();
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
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  const ordered: SnapshotTopic[] = [...x.topics.filter(hot), ...x.topics.filter((t: SnapshotTopic) => !hot(t))];
  const n: number = Math.max(SHOW_IN_GROUP, x.topics.filter(hot).length);
  let list: SnapshotTopic[] = all ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const lead: SnapshotTopic | undefined = snap.topics.find((t: SnapshotTopic) => t.key === p.lead_topic_key);
  // 护栏停住的专项自己也算一件停住了（和看板、飞书一个数），名字后面的数是红的
  const halted: boolean = isHalted(p);
  const cnt: React.ReactNode = x.waiting || x.stopped || halted
    ? <em className={`a-cnt wait${halted ? ' halt' : ''}`} title={`${x.waiting} 等你 · ${x.stopped + (halted ? 1 : 0)} 停住了${halted ? `（专项${haltWords(p)}）` : ''}`}>{x.waiting + x.stopped + (halted ? 1 : 0)}</em>
    : x.running ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em> : <em className="a-cnt">{x.topics.length}</em>;
  const toggle = (): void => {
    setPref(`grp.${p.key}`, show ? '0' : '1');
    setOpen(!show);
  };
  // 头像和专项名共用一个入口；状态点仍表示负责人在做或等你。
  const leadBusy: boolean = !!lead && (isRunning(lead) || isWaiting(lead));
  return (
    <div className={`a-grp${show ? ' open' : ''}`}>
      <div className={`a-grph${onProject ? ' on' : ''}`}>
        <button type="button" className="a-chev" aria-label={show ? `收起 ${p.title}` : `展开 ${p.title}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link to={base} className={`a-gname${onProject ? ' on' : ''}`} title={p.goal ? `${p.title}\n${p.goal}` : p.title}>
          <span className="a-project-avatar" title={leadBusy && lead ? `负责人 · ${toneWord(toneOf(lead))}` : '负责人'}>
            <RoleAvatar name={p.avatar} />
            {leadBusy && lead ? <i className={`tone-${toneOf(lead)}`} /> : null}
          </span>
          <MarqueeTitle text={p.title} className="a-gtitle" />
        </Link>
        {cnt}
      </div>
      {show ? (
        <div className="a-grpb">
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} onArchive={onArchive} onRename={onRename} />
          ))}
          {ordered.length > list.length || all ? (
            <button type="button" className="a-more" onClick={() => setAll(!all)}>
              <LogoSpace />
              {all ? '收起' : `其余 ${ordered.length - list.length} 个话题`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

/** 安静的专项：没有等你、停住、在做的话题，且三天没动静（或已经做完、收起） */
const QUIET_DAYS = 3;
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

const p2done = (status: string, quietLong: boolean): boolean => ['做完', '收起', '已取消'].includes(status) || quietLong;

const SideSearch: React.FC<{ mini: boolean }> = ({ mini }) => {
  const nav = useNavigate();
  const loc = useLocation();
  const ref = React.useRef<HTMLInputElement>(null);
  const [value, setValue] = useState<string>('');
  const { data } = useSnapshot();
  // 输入的是 T 号、快照里有这个话题：回车直接打开它
  const direct = (): SnapshotTopic | undefined => {
    const n: number | null = topicNumberOf(value);
    return n === null ? undefined : data?.topics.find((t: SnapshotTopic) => t.kind === 'topic' && t.number === n);
  };
  useEffect(() => {
    const on = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (mini) {
          setCollapsed(false);
          window.setTimeout(() => ref.current?.focus(), 40);
        } else {
          ref.current?.focus();
          ref.current?.select();
        }
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [mini]);
  useEffect(() => {
    const q: string = value.trim();
    const id: number = window.setTimeout(() => {
      if (q) nav(`/search?q=${encodeURIComponent(q)}`, { replace: loc.pathname === '/search' });
    }, 300);
    return () => window.clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  if (mini) {
    return (
      <div className="search" style={{ justifyContent: 'center', padding: 0 }}>
        <Search />
      </div>
    );
  }
  return (
    <label className="search">
      <Search />
      <input
        ref={ref}
        value={value}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setValue(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Escape') {
            setValue('');
            e.currentTarget.blur();
            return;
          }
          if (e.key !== 'Enter' || e.nativeEvent.isComposing) return;
          const t: SnapshotTopic | undefined = direct();
          if (t) {
            e.preventDefault();
            setValue('');
            nav(`/topics/${encodeURIComponent(t.key)}`);
          } else if (value.trim()) nav(`/search?q=${encodeURIComponent(value.trim())}`, { replace: loc.pathname === '/search' });
        }}
        placeholder="搜索话题、对话或 T 号"
        aria-label="搜索"
        style={{ flex: 1, minWidth: 0, background: 'transparent', border: 0, outline: 0, color: 'var(--t1)', font: 'inherit' }}
      />
      <span className="kbd">⌘K</span>
    </label>
  );
};

export const SyncDot: React.FC<{ at: string | null | undefined }> = ({ at }) => {
  useTick(15000);
  const age: number | null = ageMs(at);
  const fresh: boolean = age !== null && age <= 180000;
  return <i className="sync" title={at ? `最后同步 ${at}` : '还没同步'} style={fresh ? undefined : { background: 'var(--stop)', animation: 'none' }} />;
};

const SIDE_MIN = 196;
const SIDE_MAX = 480;
const SIDE_DEF = 240;
const clampSide = (w: number): number => Math.max(SIDE_MIN, Math.min(SIDE_MAX, Math.round(w)));

/** 侧栏本体。快照从外面给：手机抽屉关着时外面一直给同一份，这里整块不重画 */
const SidebarBody = React.memo(function SidebarBody({ data, mini, drawer, open = true }: { data: SnapshotResponse; mini: boolean; drawer?: boolean; open?: boolean }) {
  const ui = useUi();
  const loc = useLocation();
  const now: number = useTick(60000);
  const [shown, setShown] = useState<number>(LOOSE_PAGE);
  const scroller = React.useRef<HTMLDivElement>(null);
  const [sideW, setSideW] = useState<number>(() => {
    const raw: number = Number(pref('side_width', String(SIDE_DEF)));
    return Number.isFinite(raw) && raw >= SIDE_MIN ? clampSide(raw) : SIDE_DEF;
  });
  const [resizing, setResizing] = useState<boolean>(false);
  const startResize = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (mini || drawer) return;
    e.preventDefault();
    const startX: number = e.clientX;
    const startW: number = sideW;
    let latestW: number = startW;
    setResizing(true);
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const onMove = (ev: PointerEvent): void => {
      latestW = clampSide(startW + (ev.clientX - startX));
      setSideW(latestW);
    };
    const onUp = (): void => {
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
  const settingsQuery = useSettings();
  const launchData = settingsQuery.data?.data?.launch;
  const launchOn: boolean = !!launchData;
  const [unOpen, setUnOpen] = useState<boolean>(false);
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [oldWas, setOldWas] = useState<string>('');
  const [topicMode, setTopicMode] = useState<'ws' | 'time'>(() => (pref('side.topicMode', 'ws') === 'time' ? 'time' : 'ws'));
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
          toast.message(archived ? `已归档「${label}」` : `已恢复「${label}」`, {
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
  const toggleIdle = (): void => {
    setPref('ws.__idle__', idleOpen ? '0' : '1');
    setIdleOpen(!idleOpen);
  };
  const touchRef = React.useRef<{ x: number; y: number; t0: number; active: boolean; locked: boolean }>({ x: 0, y: 0, t0: 0, active: false, locked: false });
  useEffect(() => {
    if (drawer && open && ui.focus) document.getElementById(`side-${ui.focus}`)?.scrollIntoView({ block: 'start' });
  }, [drawer, open, ui.focus]);
  const topics: SnapshotTopic[] = data.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  // 话题头像一样宽（按最长的号码，至少 T 加三位）：一列标题对成一条线，T7 和 T645 不会让标题错开
  const logoChars: number = topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4);
  const qKeys = new Set<string>(data.questions.map((q) => q.topic_key));
  // 要你处理：和看板、手机标签栏同一个数（projectData.ts asks）：管家、负责人的题，可能卡住，护栏停住的专项都算
  const a: Asks = asks(data, now);
  const act: number = askSum(askNumbers(a, data.asks));
  const stoppedKeys: Set<string> = stoppedSet(a);
  // “N 在做”同看板结论带：可能卡住的算在要你处理里，不再数一遍
  const running: number = topics.filter((t: SnapshotTopic) => toneOf(t) === 'running').length;
  const ids = new Set<string>(data.projects.map((p: SnapshotProject) => p.key));
  const groups: SideProject[] = data.projects.map((p: SnapshotProject): SideProject => {
    const own: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.project_key === p.key && !t.archived).sort(byRecent);
    return {
      p,
      topics: own,
      waiting: own.filter((t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key)).length,
      stopped: own.filter((t: SnapshotTopic) => stoppedKeys.has(t.key)).length,
      running: own.filter(isRunning).length,
      last: Math.max(p.updated_at, ...own.map((t: SnapshotTopic) => t.updated_at)),
    };
  });
  const quiet = (x: SideProject): boolean =>
    !x.waiting && !x.stopped && !x.running && !isHalted(x.p) && p2done(x.p.status, now - x.last > QUIET_DAYS * 86400);
  const rank = (x: SideProject): number => (x.waiting || x.stopped || isHalted(x.p) ? 0 : x.running ? 1 : 2);
  const live: SideProject[] = groups.filter((x: SideProject) => !quiet(x)).sort((a: SideProject, b: SideProject) => rank(a) - rank(b) || b.last - a.last || a.p.key.localeCompare(b.p.key));
  const old: SideProject[] = groups.filter(quiet).sort((a: SideProject, b: SideProject) => b.last - a.last);
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || qKeys.has(t.key) || stoppedKeys.has(t.key);
  const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !t.project_key || !ids.has(t.project_key)).sort(byRecent);
  const archivedTopics: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !!t.archived).sort(byRecent);
  const activeLoose: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !t.archived);
  const looseHot: SnapshotTopic[] = activeLoose.filter(hot);
  const numbered: SnapshotTopic[] = [...looseHot, ...activeLoose.filter((t: SnapshotTopic) => !hot(t) && !!t.number)];
  const unnumbered: SnapshotTopic[] = activeLoose.filter((t: SnapshotTopic) => !hot(t) && !t.number);
  const isIdleTopic = (t: SnapshotTopic): boolean => !hot(t) && !t.unseen && now - t.updated_at > QUIET_DAYS * 86400;
  const freshNumbered: SnapshotTopic[] = numbered.filter((t: SnapshotTopic) => !isIdleTopic(t));
  const recentNumbered: SnapshotTopic[] = freshNumbered.length ? freshNumbered : numbered.slice(0, 5);
  const idleNumbered: SnapshotTopic[] = numbered.filter((t: SnapshotTopic) => !recentNumbered.includes(t));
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
  // 按工作区把未归入专项的会话分组（类似 Codex 桌面端的「工作区 + 会话」视图）
  const wsMap = new Map<string, SnapshotTopic[]>();
  for (const t of numbered) {
    const key: string = (t.workspace || t.config?.workspace || '').trim() || '未分组';
    const arr: SnapshotTopic[] = wsMap.get(key) ?? [];
    arr.push(t);
    wsMap.set(key, arr);
  }
  const wsGroups: SideWorkspace[] = [...wsMap.entries()].map(([name, list]: [string, SnapshotTopic[]]): SideWorkspace => ({
    name,
    topics: [...list].sort(byRecent),
    waiting: list.filter((t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key)).length,
    stopped: list.filter((t: SnapshotTopic) => stoppedKeys.has(t.key)).length,
    running: list.filter(isRunning).length,
    last: Math.max(0, ...list.map((t: SnapshotTopic) => t.updated_at)),
  })).sort((x: SideWorkspace, y: SideWorkspace) => {
    const rx: number = x.waiting || x.stopped ? 0 : x.running ? 1 : 2;
    const ry: number = y.waiting || y.stopped ? 0 : y.running ? 1 : 2;
    return rx - ry || y.last - x.last || x.name.localeCompare(y.name);
  });
  const configuredWs: string[] = (launchData?.workspaces ?? []).map((w) => w.name).filter((name: string) => !!name && !wsMap.has(name));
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
    <aside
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
      <SideSearch mini={mini} />
      <div ref={scroller} style={{ overflowY: 'auto', flex: 1, minHeight: 0 }} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div onClick={go}>
          {launchOn ? (
            <Link to="/new" className={`row a-nav ${loc.pathname === '/new' ? 'on' : ''}`} title="新话题">
              <Plus className="ic" />
              {mini ? null : <span className="t">新话题</span>}
            </Link>
          ) : null}
          <Link to="/butler" className={`row a-nav ${loc.pathname === '/butler' ? 'on' : ''}`} title="大厅：你、管家和各专项的负责人">
            <RoleAvatar name="butler" />
            {mini ? null : <span className="t">大厅</span>}
          </Link>
          <Link to="/" className={`row a-nav ${loc.pathname === '/' ? 'on' : ''}`} title="看板">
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
          {mini ? (
            topics.filter(hot).slice(0, 12).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} mini />)
          ) : (
            <>
              {groups.length ? (
                <div className="sec" id="side-projects">
                  <span>专项</span>
                  <span>{groups.length}</span>
                </div>
              ) : null}
              {live.map((x: SideProject) => (
                <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} onArchive={handleArchive} onRename={handleRename} />
              ))}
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
                        <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} onArchive={handleArchive} onRename={handleRename} />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              <div className="sec a-sech" id="side-topics" title={groups.length ? '不属于专项的话题' : undefined}>
                <span>{topicMode === 'ws' ? '工作区与会话' : '最近话题'} <b className="a-secn">{numbered.length}</b></span>
                <button
                  type="button"
                  className="a-modebtn"
                  onClick={toggleTopicMode}
                  title={topicMode === 'ws' ? '切换为按最近时间平铺' : '切换为按工作区分组'}
                >
                  {topicMode === 'ws' ? '按时间' : '按工作区'}
                </button>
              </div>
              {topicMode === 'ws' ? (
                <>
                  {wsGroups.map((x: SideWorkspace, idx: number) => (
                    <WorkspaceGroup key={x.name} x={x} now={now} defaultOpen={idx < 5} stoppedKeys={stoppedKeys} launchOn={launchOn} onArchive={handleArchive} onRename={handleRename} />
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
                    <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} onArchive={handleArchive} onRename={handleRename} />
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
                            <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} onArchive={handleArchive} onRename={handleRename} />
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
                        {unnumbered.map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} onRename={handleRename} />)}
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
        {mini ? null : <QuickThemePicker />}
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
  );
});

/** 侧栏：电脑上常驻，跟着快照走；手机上是抽屉，关着时留着关上那一刻的快照（不跟着每秒的刷新重排分组），打开时换成最新的 */
const Sidebar: React.FC<{ mini: boolean; drawer?: boolean; open?: boolean }> = ({ mini, drawer, open = true }) => {
  const { data } = useSnapshot();
  const [held, setHeld] = useState<SnapshotResponse | undefined>(data);
  // 只有抽屉用得着留一份：开着时跟着换，关着时不动（还没有留过就先留下第一份）
  if (drawer && (open || !held) && held !== data) setHeld(data);
  const shown: SnapshotResponse | undefined = !drawer || open ? data : held ?? data;
  if (!shown) return null;
  return <SidebarBody data={shown} mini={mini} drawer={drawer} open={open} />;
};

/** 妙搭平台在右下角悬浮的“妙搭生成”（@lark-apaas/client-toolkit 的 Watermark，挂在 #root 下、不在 .cv 里）。
 * 应用里关不掉（主人可以在它的菜单里点“不再显示”）：量出它占了多宽，手机标签栏右边让出来；它没了就不让 */
function badgeGap(): number {
  const w: number = window.innerWidth;
  const h: number = window.innerHeight;
  const els: Element[] = [...document.querySelectorAll('[data-custom-element$="-watermark-mobile"]')];
  for (const [x, y] of [[w - 24, h - 30], [w - 40, h - 40]]) {
    for (const el of document.elementsFromPoint(x, y)) {
      if (el !== document.body && el !== document.documentElement && el.id !== 'root' && !el.closest('.cv')) els.push(el);
    }
  }
  let gap = 0;
  for (const el of els) {
    const r: DOMRect = el.getBoundingClientRect();
    if (r.width > 0 && r.width < w * 0.6 && r.bottom > h - 70 && r.top < h) gap = Math.max(gap, Math.ceil(w - r.left + 6));
  }
  return gap;
}

function usePlatformBadgeGap(): number {
  const [gap, setGap] = useState<number>(0);
  useEffect(() => {
    const measure = (): void => setGap(badgeGap());
    measure();
    // 它是页面载入、问过平台以后才挂上的，主人点“不再显示”又会拿掉：盯着 #root 的直接子节点
    const root: HTMLElement | null = document.getElementById('root');
    const mo = new MutationObserver(() => window.requestAnimationFrame(measure));
    if (root) mo.observe(root, { childList: true });
    window.addEventListener('resize', measure);
    return () => {
      mo.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);
  return gap;
}

/** 手机（<768px）底部标签栏：话题（左侧，从左往右呼出抽屉）、看板、大厅、专项、设置。直接切换路由并配合后台预热实现「先切再加载」 */
const TabBar: React.FC = () => {
  const gap: number = usePlatformBadgeGap();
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
    <nav className="nb-tabs" aria-label="主导航" style={gap ? { paddingRight: gap } : undefined}>
      <button
        type="button"
        className={onTopics ? 'on' : ''}
        onClick={() => setMenu(!ui.menu, 'topics')}
      >
        <ListTree />
        <span>话题</span>
      </button>
      <button type="button" className={loc.pathname === '/' && !ui.menu ? 'on' : ''} onClick={() => goTab('/')}>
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

/** 页面头：电脑一行标题；手机是顶栏（汉堡或返回）。expand：手机上点标题区把副标题（专项的目标）展开成几行，再点收起 */
export const Head: React.FC<{
  title: React.ReactNode;
  docTitle?: string;
  sub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
}> = ({ title, docTitle, sub, badge, right, back, tags, expand }) => {
  const desktop: boolean = useIsDesktop();
  const goBack = useBack(back ?? '/');
  const [full, setFull] = useState<boolean>(false);
  useEffect(() => {
    const raw: string = (docTitle ?? (typeof title === 'string' ? title : '')).trim();
    document.title = raw && raw !== 'Covey' ? `${raw} · Covey` : 'Covey';
    return () => {
      document.title = 'Covey';
    };
  }, [title, docTitle]);
  if (desktop) {
    return (
      <div className="hd">
        <div className="ttl">
          <div className="l1">
            {tags}
            {typeof title === 'string' ? <MarqueeTitle text={title} as="h1" /> : <h1>{title}</h1>}
            {badge}
          </div>
          {sub ? <div className="goal">{sub}</div> : null}
        </div>
        <span className="sp" />
        {right}
      </div>
    );
  }
  const canExpand: boolean = !!expand && !!sub;
  return (
    <div className={`mtop${canExpand && full ? ' open' : ''}`}>
      {back ? (
        <a className="ib" role="button" aria-label="返回" onClick={goBack}>
          <ArrowLeft />
        </a>
      ) : (
        <a className="ib" role="button" aria-label="菜单" onClick={() => setMenu(true)}>
          <Menu />
        </a>
      )}
      <div
        className={`tt${canExpand ? ' tap' : ''}`}
        role={canExpand ? 'button' : undefined}
        aria-expanded={canExpand ? full : undefined}
        onClick={canExpand ? () => setFull(!full) : undefined}
      >
        <h1>{title}</h1>
        {sub ? (
          <span className="ms">
            <span className="mst">{sub}</span>
            {canExpand ? <ChevronDown className="msc" /> : null}
          </span>
        ) : null}
      </div>
      {badge}
      {right}
    </div>
  );
};

/** 侧栏底栏快捷配色按钮：不跳页即可实时切换 6 套精选配色与 3 种 T 号风格 */
const QuickThemePicker: React.FC = () => {
  const ui = useUi();
  const [open, setOpen] = useState<boolean>(false);
  const wrapRef = React.useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  const cur = paletteMeta(ui.palette);
  return (
    <span className="sf-theme-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`sf-theme-btn${open ? ' on' : ''}`}
        onClick={() => setOpen(!open)}
        title={`切换配色（当前：${cur.name}）`}
        aria-label="切换配色"
      >
        <Palette />
        <span>配色</span>
      </button>
      {open ? (
        <div className="sf-theme-pop" role="dialog" aria-label="快捷切换外观配色">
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
          <div className="mc-seg" role="group" aria-label="T 号风格" style={{ width: '100%' }}>
            {BADGE_STYLES.map((b) => (
              <button
                key={b.key}
                type="button"
                style={{ flex: 1 }}
                className={ui.badgeStyle === b.key ? 'on' : undefined}
                title={b.desc}
                onClick={() => setBadgeStyle(b.key)}
              >
                {b.name === '低饱和微彩' ? '微彩' : b.name === '极简单色' ? '单色' : '醒目'}
              </button>
            ))}
          </div>
        </div>
      ) : null}
    </span>
  );
};

function isEditableEl(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  if (el.isContentEditable) return true;
  const tag: string = el.tagName;
  if (tag === 'TEXTAREA') return true;
  if (tag === 'INPUT') {
    const type: string = (el as HTMLInputElement).type;
    return !['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'range', 'color'].includes(type);
  }
  return false;
}

/** 同步 Chrome/PWA theme-color、底色，并在移动端检测飞书容器与软键盘状态 */
function useMobileNativeShell(desktop: boolean, palette: UiState['palette'], light: boolean): { inFeishu: boolean; kbOpen: boolean } {
  const [inFeishu] = useState<boolean>(() => typeof navigator !== 'undefined' && /Lark|Feishu/i.test(navigator.userAgent));
  const [kbOpen, setKbOpen] = useState<boolean>(false);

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
    if (desktop) {
      setKbOpen(false);
      document.documentElement.style.removeProperty('--vvh');
      document.documentElement.style.removeProperty('--vvt');
      return undefined;
    }
    let maxH: number = window.visualViewport?.height ?? window.innerHeight;
    let lastOrient: boolean = window.innerWidth > window.innerHeight;
    let focusOn = false;
    let blurTimer = 0;
    // 焦点还在输入框、键盘却已经收了（Android 按返回键收键盘不会让输入框失焦）：
    // 这次聚焦期间量到过可视区变矮、现在又回来了，就算键盘收了，标签栏回来。再点输入框键盘弹出，可视区又变矮，照常收起
    let sawShrunk = false;
    let folded = false;

    const sync = (): void => {
      const vv: VisualViewport | null = window.visualViewport;
      const curH: number = vv ? vv.height : window.innerHeight;
      const orient: boolean = window.innerWidth > window.innerHeight;
      const turned: boolean = orient !== lastOrient;
      if (turned) {
        lastOrient = orient;
        maxH = curH;
      } else if (curH > maxH) {
        maxH = curH;
      }
      const shrunk: boolean = maxH - curH > 130;
      if (shrunk) {
        sawShrunk = true;
        folded = false;
      } else if (focusOn && sawShrunk && !turned) {
        folded = true;
      }
      setKbOpen(shrunk || (focusOn && !folded));
      if (vv && shrunk) {
        document.documentElement.style.setProperty('--vvh', `${Math.round(curH)}px`);
        document.documentElement.style.setProperty('--vvt', `${Math.max(0, Math.round(vv.offsetTop))}px`);
      } else {
        document.documentElement.style.removeProperty('--vvh');
        document.documentElement.style.removeProperty('--vvt');
      }
    };
    const onFocusIn = (e: FocusEvent): void => {
      if (!isEditableEl(e.target)) return;
      window.clearTimeout(blurTimer);
      focusOn = true;
      sawShrunk = false;
      folded = false;
      sync();
    };
    const onFocusOut = (): void => {
      window.clearTimeout(blurTimer);
      blurTimer = window.setTimeout(() => {
        focusOn = isEditableEl(document.activeElement);
        sync();
      }, 120);
    };
    const vv: VisualViewport | null = window.visualViewport;
    // iOS 弹出键盘后会再把可视区往下平移（只发 scroll、不发 resize），不跟着更新的话整页框停在原处，输入框被顶到屏幕最上面
    vv?.addEventListener('resize', sync);
    vv?.addEventListener('scroll', sync);
    window.addEventListener('resize', sync);
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    sync();
    return () => {
      window.clearTimeout(blurTimer);
      vv?.removeEventListener('resize', sync);
      vv?.removeEventListener('scroll', sync);
      window.removeEventListener('resize', sync);
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      document.documentElement.style.removeProperty('--vvh');
      document.documentElement.style.removeProperty('--vvt');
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

const Shell: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const ui = useUi();
  const { inFeishu, kbOpen } = useMobileNativeShell(desktop, ui.palette, ui.light);
  const { isLoading, isError, error, refetch, data, fetchStatus } = useSnapshot();
  const loc = useLocation();
  const staleNow: number = useTick(15000);
  // 没网时请求是挂起的（不算出错）；有旧数据就接着显示，顶上说明
  const down: boolean = !!data && (isError || fetchStatus === 'paused');
  const behind: string = data?.synced_at ? staleWords(data.synced_at, staleNow * 1000) : '';
  const shownAt: string = data?.synced_at ? hhmm(Date.parse(data.synced_at) / 1000) : '';
  // 看板页头自己写着“N 分钟没同步”，那一页只在连不上时出这一条
  const staleWordsLine: string = down
    ? `连不上服务器，显示的是${shownAt ? ` ${shownAt} 的` : '旧'}数据`
    : behind && loc.pathname !== '/' ? `Covey ${behind}，显示的是${shownAt ? ` ${shownAt} 的` : '旧'}数据` : '';
  const [drawerReady, setDrawerReady] = useState<boolean>(false);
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
  const cls: string = `cv${ui.light ? ' light' : ''} pal-${ui.palette} bmode-${ui.badgeStyle}${desktop ? '' : ' m'}${inFeishu ? ' in-feishu' : ''}${kbOpen ? ' kb-open' : ''}${staleWordsLine ? ' has-stale' : ''}`;
  // 数据还没到：在取，或没网时请求挂着（这时不算“在载入”，以前会落到各页自己的空白上）
  if (isLoading || (!data && !isError)) {
    return (
      <div className={cls} data-testid="first-load">
        <div className="app">
          {desktop ? (
            <>
              <div className="side" style={{ gap: 12, paddingTop: 16 }}>
                <Skeleton className="h-6 w-24" />
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-7 w-full" />
                <Skeleton className="h-7 w-3/4" />
              </div>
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
      <div className="app">
        {desktop ? <Sidebar mini={ui.collapsed} /> : null}
        <main className="main">
          {staleWordsLine ? <StaleBar words={staleWordsLine} onRetry={() => void refetch()} /> : null}
          <Outlet />
        </main>
        {!desktop && (drawerReady || ui.menu) ? (
          <>
            <div className={`scrim${ui.menu ? ' open' : ''}`} onClick={() => setMenu(false)} />
            <Sidebar mini={false} drawer open={ui.menu} />
          </>
        ) : null}
        {desktop ? null : <TabBar />}
      </div>
      <FilePreviewDrawer />
    </div>
  );
};

export default Shell;
export { Plus };
