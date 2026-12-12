/* 专项页「简报」：暖石细线排版 + 容器查询双栏自适应。
 * 宽容器（>= 920px）为左栏（目标背景、待决提醒、在做话题、动作进展、进展报告与时间轴）+ 右栏粘性资源轨（话题列表、文件交付、对话与记忆入口）；
 * 窄容器（< 920px，含桌面分屏窄栏与手机）自动切为单栏，顶部给出「话题 N · 文件 M 份 ↓」锚点直达资源区。
 * 旧 /rail 链接跳至 /brief#resources，旧 /report 链接跳至 /brief#bo-timeline 并自动展开时间轴。 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  Database,
  FileText,
  Image as ImageIcon,
  MessageSquare,
  PackageCheck,
  Search,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  LibraryItem,
  MemoryIndex,
  ReportResponse,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useMemoryIndex, useProjectFull, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { usePaneLocation, usePaneNavigate, usePaneRootRef } from './PaneContext';
import { useTick } from './ui';
import { pref, setPref, topicHref } from './lib';
import { fmtTok, shortWhen, toDate } from './format';
import { etaText, liveProgressNote } from './topicText';
import { openQuestionKeys } from './topicSelectors';
import { ACT_CLS, ACT_WORD, briefOf, isDoing, phaseOf, type ActionView, type Brief } from './briefData';
import {
  BRIEF_FILE_PREVIEW,
  BRIEF_TOPIC_PAGE,
  RESOURCES_ID,
  briefGoalToggle,
  briefTopicRailState,
  classifyBriefFile,
  cleanGoalText,
  named,
  oneBrief,
  selectBriefFiles,
  selectBriefTopics,
  waited,
  type BriefFileKind,
  type BriefFileSelection,
  type BriefTopicFilter,
  type BriefTopicItem,
  type BriefTopicRailState,
  type BriefTopicSelection,
  type LeadRow,
  type OneBrief,
  type RunRow,
  type YouRow,
} from './briefOne';
import { actionHint, hintOf, topicHint, type Focus } from './briefLinks';
import { FlowDrawer, FlowView, PhoneFlow, TChip } from './BriefFlow';
import { ownerQuote, withQuote } from './progressData';
import { ProjectTimeline } from './ProjectReport';
import { TIMELINE_ID } from './reportView';
import { scrollBehavior } from './scrollMotion';
import './brief.css';
import './briefone.css';
import './m/project-brief.css';

interface Go {
  /** 带着一句话去某个话题的输入框 */
  topic: (t: SnapshotTopic, quote: string) => void;
  /** 带着一句话去负责人对话 */
  lead: (quote: string) => void;
}

const isUrl = (s: string | undefined): boolean => Boolean(s && /^https?:\/\//iu.test(s));

const fileDisplayName = (f: LibraryItem): string =>
  f.name === '交付' && f.topic_number ? `交付 · T${f.topic_number}` : f.name;

const fileSizeText = (size: number | null | undefined): string =>
  size ? fmtTok(size).replace('K', ' KB').replace('M', ' MB') : '';

const fileTimeText = (at: number | string | null | undefined, now: number): string => {
  const d: Date | null = toDate(at);
  return d ? shortWhen(d.getTime() / 1000, now) : '';
};

const FileGlyph: React.FC<{ f: LibraryItem }> = ({ f }) => {
  if (f.name === '交付') return <PackageCheck aria-hidden="true" />;
  const kind = classifyBriefFile(f);
  if (kind === 'img') return <ImageIcon aria-hidden="true" />;
  if (kind === 'data') return <Database aria-hidden="true" />;
  return <FileText aria-hidden="true" />;
};

/** 专项记忆条数：优先认记忆索引里的条数，精简快照下认 memory_count */
const memoryCount = (
  p: Pick<SnapshotProject, 'key' | 'memory' | 'memory_count'>,
  idx: MemoryIndex | null | undefined,
): number => {
  const c = idx?.on ? idx.scopes.find((x) => x.key === `p:${p.key}`)?.counts : undefined;
  if (idx?.on) return c ? (c.rule || 0) + (c.note || 0) + (c.decision || 0) : 0;
  return p.memory_count ?? p.memory?.length ?? 0;
};

/** 文件份数：优先认 library_count，缺失时从详情补齐的 library 数组数 */
const libraryCount = (p: Pick<SnapshotProject, 'library' | 'library_count'>): number =>
  p.library_count ?? p.library?.length ?? 0;

const Since: React.FC<{ at: number; now: number; warn?: boolean }> = ({ at, now, warn }) =>
  at ? <span className={`bo-since short${warn ? ' warn' : ''}`}>已等 {waited(now - at)}</span> : null;

/** 等你决定或处理的提醒行 */
const YouRows: React.FC<{ rows: YouRow[]; now: number; live: boolean; go: Go; b: Brief }> = ({ rows, now, live, go, b }) => (
  <>
    {rows.map((r: YouRow) => {
      const quote: string = r.item ? ownerQuote(r.item) : r.topic ? `关于 T${r.topic.number}「${r.topic.title}」` : '';
      const why: string = r.item ? hintOf(b, [r.item.id]) : r.topic ? topicHint(b, r.topic.key) : '';
      return (
        <div key={r.key} className="bo-row tone-wait">
          <i className="bo-dot tone-waiting" aria-hidden="true" />
          <span className="bo-txt">
            <b>{r.what}</b>
            <small>{r.where}</small>
            {why ? <small className="bo-why">{why}</small> : null}
          </span>
          {live ? <Since at={r.since} now={now} warn /> : null}
          <span className="bo-btns">
            {r.kind === 'topic' || r.kind === 'stopped' ? (
              <Link className="btn sm pri" to={topicHref(r.topic as SnapshotTopic)}>
                {r.kind === 'topic' ? '去回答' : '去看看'}
              </Link>
            ) : r.topic ? (
              <button type="button" className="btn sm pri" onClick={() => go.topic(r.topic as SnapshotTopic, quote)}>
                去 T{r.topic.number} 说
              </button>
            ) : (
              <button type="button" className="btn sm pri" onClick={() => go.lead(quote)}>
                {r.kind === 'lead' ? '去回答' : '和负责人说'}
              </button>
            )}
          </span>
        </div>
      );
    })}
  </>
);

/** 待负责人核对的提醒行 */
const LeadRows: React.FC<{ rows: LeadRow[]; now: number; live: boolean; go: Go }> = ({ rows, now, live, go }) => (
  <>
    {rows.map((r: LeadRow) => (
      <div key={r.key} className="bo-row tone-check">
        <i className="bo-dot tone-running" aria-hidden="true" />
        <span className="bo-txt">
          <b>{r.what}</b>
          {r.where ? <small>{r.where}</small> : null}
        </span>
        {live && r.since ? <span className="bo-since short">已等 {waited(now - r.since)}</span> : null}
        <span className="bo-btns">
          <button type="button" className="btn sm" onClick={() => go.lead(`请核对确认：${r.what}`)}>
            催负责人
          </button>
        </span>
      </div>
    ))}
  </>
);

/** 正在做的话题行：无框等宽 T 号加 7px 状态点 */
const RunRows: React.FC<{ rows: RunRow[]; now: number; live: boolean; b: Brief }> = ({ rows, now, live, b }) => (
  <>
    {rows.map(({ topic: t, slow }: RunRow) => {
      const prog = t.progress;
      const total: number = prog?.plan_total ?? t.running?.plan_total ?? 0;
      const done: number = prog?.plan_total ? (prog.plan_done ?? 0) : (t.running?.plan_done ?? 0);
      const note: string = liveProgressNote(prog, now, live).text;
      const showSlow: boolean = live && slow;
      const start: number = t.running?.started_at ?? t.started_at ?? 0;
      const eta: string = etaText(prog?.eta_seconds);
      const why: string = topicHint(b, t.key, true);
      const stepWords: string = [
        total ? `第 ${Math.min(done + 1, total)}/${total} 步` : '',
        phaseOf(t) || (prog?.stopping ? '' : '在做'),
        note,
      ]
        .filter(Boolean)
        .join(' · ');
      return (
        <Link key={t.key} to={topicHref(t)} className={`bo-run-row${showSlow ? ' slow' : ''}`}>
          <span className="bo-tcode short">
            <i className={`bo-dot ${showSlow ? 'tone-waiting' : 'tone-running'}`} aria-hidden="true" />
            T{t.number}
          </span>
          <span className="bo-txt">
            <b>{t.title}</b>
            <small>{stepWords}</small>
            {why ? <small className="bo-why">{why}</small> : null}
          </span>
          <span className="bo-time short">
            {live && start ? <span>已做 {waited(now - start)}</span> : null}
            {eta ? <em>预计{eta}</em> : showSlow ? <em>这一步比平时慢</em> : null}
          </span>
        </Link>
      );
    })}
  </>
);

/** 动作一行：平铺细线、7px 状态点加状态字，不画彩色胶囊 */
const ActRow: React.FC<{ v: ActionView; now: number; b: Brief; onPick: (f: Focus) => void }> = ({ v, now, b, onPick }) => {
  const why: string = actionHint(b, v);
  const last: number = v.topics
    .filter((t: SnapshotTopic) => !isDoing(t))
    .reduce((m: number, t: SnapshotTopic) => Math.max(m, t.updated_at || 0), 0);
  const stale: boolean = Boolean(v.action.note && v.action.at && last > v.action.at + 600);
  const doneCount: number = v.items.filter((it) => it.state === 'done').length;
  return (
    <div className={`bo-act pb-s-${ACT_CLS[v.state]}`}>
      <span className="bo-act-st short">
        <i className="bo-dot" aria-hidden="true" />
        {ACT_WORD[v.state]}
      </span>
      <span className="bo-txt">
        <span className="bo-act-top">
          <b>{v.action.title}</b>
          {v.items.length ? (
            <span className="bo-act-frac short">
              {doneCount}/{v.items.length}
            </span>
          ) : null}
        </span>
        <small>{named(v.auto, v.items)}</small>
        {why ? <small className="bo-why">{why}</small> : null}
        {v.action.note && v.state !== 'done' ? (
          <small className="bo-note">
            负责人 {shortWhen(v.action.at, now)}：{v.action.note}
            {stale ? <i className="bo-stale">可能过时</i> : null}
          </small>
        ) : null}
        {v.topics.length ? (
          <span className="bf-ts bo-acts-t">
            {v.topics.slice(0, 8).map((t: SnapshotTopic) => (
              <TChip key={t.key} t={t} onPick={onPick} />
            ))}
            {v.topics.length > 8 ? <i>+{v.topics.length - 8}</i> : null}
          </span>
        ) : null}
      </span>
    </div>
  );
};

/** 文件行：标题、T 号 / 大小 / 时间，及一键复制路径按钮 */
const BriefFileRow: React.FC<{ f: LibraryItem; now: number }> = ({ f, now }) => {
  const [copied, setCopied] = useState<boolean>(false);
  const copyTimer = useRef<number | null>(null);
  const name: string = fileDisplayName(f);
  const size: string = fileSizeText(f.size);
  const atText: string = fileTimeText(f.at, now);
  const copyValue: string = f.link || f.name;

  useEffect(
    () => () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    },
    [],
  );

  const onCopy = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    const writer = navigator.clipboard?.writeText;
    if (!writer) {
      toast.error('复制失败，请手动选中复制');
      return;
    }
    void writer.call(navigator.clipboard, copyValue).then(
      () => {
        setCopied(true);
        if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
        copyTimer.current = window.setTimeout(() => {
          copyTimer.current = null;
          setCopied(false);
        }, 1500);
      },
      () => toast.error('复制失败，请手动选中复制'),
    );
  };

  return (
    <div className="bo-frow" data-testid="brief-file-item">
      <span className="bo-fic">
        <FileGlyph f={f} />
      </span>
      <span className="bo-ftx">
        {isUrl(f.link) ? (
          <a className="bo-file-name" href={f.link} target="_blank" rel="noreferrer" title={f.link}>
            {name}
          </a>
        ) : (
          <span className="bo-file-name" title={copyValue}>
            {name}
          </span>
        )}
        <span className="bo-fmeta">
          {f.topic_number && name === f.name ? <span className="mono short">T{f.topic_number}</span> : null}
          {size ? <span className="short">{size}</span> : null}
          {atText ? <span className="short">{atText}</span> : null}
        </span>
      </span>
      <button
        type="button"
        className={`bo-fcopy short${copied ? ' is-done' : ''}`}
        title={copied ? '已复制' : `复制：${copyValue}`}
        aria-label={copied ? '已复制' : f.link ? `复制 ${name} 的路径` : `复制 ${name}`}
        data-testid="brief-file-copy"
        onClick={onCopy}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
      </button>
    </div>
  );
};

export const ProjectBriefOne: React.FC<{
  p: SnapshotProject;
  snap: SnapshotResponse;
  lead: SnapshotTopic | undefined;
  base: string;
  rep?: ReportResponse;
  topics: SnapshotTopic[];
}> = ({ p, snap, lead, base, rep, topics }) => {
  const desktop: boolean = useIsDesktop();
  const live: boolean = useSnapshotLive();
  const now: number = useTick(30000);
  const nav = usePaneNavigate();
  const paneRoot = usePaneRootRef();
  const loc = usePaneLocation();

  // 精简快照补齐详情里的文件与背景，加载中不误闪“还没有文件”
  const { p: full, loading: fullLoading } = useProjectFull(p);
  const mem: MemoryIndex | null | undefined = useMemoryIndex().data?.data;

  const [bgOpen, setBgOpen] = useState<boolean>(false);
  const [goalOverflow, setGoalOverflow] = useState<boolean>(false);
  const goalRef = useRef<HTMLParagraphElement | null>(null);
  const [doneOpen, setDoneOpen] = useState<boolean>(false);
  const [view, setViewRaw] = useState<'list' | 'flow'>(() => (pref('bo.view', 'list') === 'flow' ? 'flow' : 'list'));
  const setView = (v: 'list' | 'flow'): void => {
    setViewRaw(v);
    setPref('bo.view', v);
  };
  const [focus, setFocus] = useState<Focus | null>(null);
  const closeFocus = useCallback((): void => setFocus(null), []);

  // 话题轨状态：大专项默认收起 6 条并支持筛选、搜索与原地展开；小专项（<= 15）默认全露
  const [topicFilter, setTopicFilter] = useState<BriefTopicFilter | undefined>(undefined);
  const [topicQuery, setTopicQuery] = useState<string>('');
  const [topicsOpen, setTopicsOpen] = useState<boolean>(false);
  const [topicPageLimit, setTopicPageLimit] = useState<number>(BRIEF_TOPIC_PAGE);

  // 文件轨状态：按类型筛选、默认露 5 份可原地展开
  const [fileKind, setFileKind] = useState<BriefFileKind>('all');
  const [filesOpen, setFilesOpen] = useState<boolean>(false);
  const [filePageLimit, setFilePageLimit] = useState<number>(BRIEF_TOPIC_PAGE);

  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const b: Brief = useMemo(() => briefOf(full, snap, now), [full, snap, now]);
  const o: OneBrief = useMemo(() => oneBrief(b, full, snap, now), [b, full, snap, now]);

  const topicSel: BriefTopicSelection = useMemo(
    () =>
      selectBriefTopics(topics, {
        qKeys,
        now,
        live,
        filter: topicFilter,
        query: topicQuery,
        expanded: topicsOpen,
        pageLimit: topicPageLimit,
      }),
    [topics, qKeys, now, live, topicFilter, topicQuery, topicsOpen, topicPageLimit],
  );

  const fileSel: BriefFileSelection = useMemo(
    () => selectBriefFiles(full.library ?? [], fileKind),
    [full.library, fileKind],
  );

  const fileCount: number = libraryCount(full);
  const memCount: number = memoryCount(full, mem);
  const filesWaiting: boolean = fullLoading && !(full.library?.length);
  const shownFiles: LibraryItem[] = filesOpen
    ? fileSel.filtered.slice(0, filePageLimit)
    : fileSel.filtered.slice(0, BRIEF_FILE_PREVIEW);
  const restFiles: number = Math.max(0, fileSel.filtered.length - shownFiles.length);

  const jumpTo = useCallback(
    (id: string, smooth: boolean): void => {
      const scope: ParentNode = paneRoot.current ?? document;
      const el: HTMLElement | null = scope.querySelector<HTMLElement>(`#${id}`);
      el?.scrollIntoView({ behavior: smooth ? scrollBehavior() : 'auto', block: 'start' });
    },
    [paneRoot],
  );

  // /rail -> /brief#resources 与 /report -> /brief#bo-timeline 平滑滚至对应位置
  useEffect(() => {
    const target: string = loc.hash === `#${RESOURCES_ID}` ? RESOURCES_ID : loc.hash === `#${TIMELINE_ID}` ? TIMELINE_ID : '';
    if (!target) return undefined;
    const id = window.setTimeout(() => jumpTo(target, false), 60);
    return () => window.clearTimeout(id);
  }, [loc.hash, jumpTo]);

  const go: Go = {
    topic: (t: SnapshotTopic, quote: string) => {
      setDraft(t.key, withQuote(quote, getDraft(t.key)));
      nav(topicHref(t));
    },
    lead: (quote: string) => {
      if (lead) setDraft(lead.key, withQuote(quote, getDraft(lead.key)));
      nav(`${base}/chat`);
    },
  };

  const goalText: string = cleanGoalText(full.goal || p.goal);
  const bgText: string = (full.background || p.background || '').trim();

  // 按实际容器宽度实测目标正文是否超出两行，不依赖固定字数阈值；展开后保留收起入口
  useLayoutEffect(() => {
    const el: HTMLParagraphElement | null = goalRef.current;
    if (!el || !goalText) {
      setGoalOverflow(false);
      return undefined;
    }
    let cancelled = false;
    const measure = (): void => {
      if (cancelled || bgOpen) return;
      setGoalOverflow(el.scrollHeight > el.clientHeight + 1);
    };
    measure();
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    ro?.observe(el);
    void document.fonts?.ready.then(measure);
    return () => {
      cancelled = true;
      ro?.disconnect();
    };
  }, [goalText, bgOpen]);

  const goalToggle = briefGoalToggle({ hasBg: Boolean(bgText), goalOverflow, open: bgOpen });
  const topicRail: BriefTopicRailState = briefTopicRailState(topicSel, { query: topicQuery, expanded: topicsOpen });
  const doneItems: number = useMemo(
    () => [...b.ctx.items.values()].filter((it) => it.state === 'done').length,
    [b.ctx.items],
  );
  const hasAttn: boolean = o.you.length > 0 || o.lead.length > 0 || topicSel.unread.length > 0;
  const attnCount: number = o.you.length + o.lead.length + (topicSel.unread.length > 0 ? 1 : 0);

  const onInspectUnread = (): void => {
    setTopicFilter('active');
    setTopicQuery('');
    setTopicsOpen(true);
    jumpTo(RESOURCES_ID, true);
  };

  const unreadPreview: string = topicSel.unread
    .slice(0, 2)
    .map((x: BriefTopicItem) => `T${x.topic.number} ${x.topic.title}`)
    .join(' · ');

  const allFileChips: readonly { kind: BriefFileKind; label: string; n: number }[] = [
    { kind: 'all', label: '全部', n: fileSel.counts.all },
    { kind: 'doc', label: '报告', n: fileSel.counts.doc },
    { kind: 'img', label: '图表', n: fileSel.counts.img },
    { kind: 'data', label: '数据', n: fileSel.counts.data },
  ];
  const fileChips = allFileChips.filter((c) => c.kind === 'all' || c.n > 0);

  return (
    <div className="bo-page">
      <div className="bo-grid">
        <div className="bo-main">
          {/* 1. 目标、状态与窄屏资源直达 */}
          <header className="bo-goal-blk">
            <div className="bo-st-row">
              <i className={`bo-dot h-${o.hold}`} aria-hidden="true" />
              <strong className={`bo-st-words short h-${o.hold}`}>{o.holdWords}</strong>
              <span className="bo-meta-nums">
                {b.ctx.items.size ? (
                  <span className="short">
                    检查项 {doneItems}/{b.ctx.items.size}
                  </span>
                ) : null}
                {b.actions.length ? (
                  <span className="short">
                    动作 {o.done.length}/{b.actions.length}
                  </span>
                ) : null}
                <span className="bo-wide-only short">
                  话题 {topics.length} · 文件 {fileCount} 份
                </span>
              </span>
              <button
                type="button"
                className="bo-jump-res short"
                data-testid="brief-jump-resources"
                onClick={() => jumpTo(RESOURCES_ID, true)}
              >
                话题 {topics.length} · 文件 {fileCount} 份 ↓
              </button>
            </div>

            {goalText ? (
              <div className="bo-goal-wrap">
                <p ref={goalRef} className={`bo-goal-text${bgOpen ? '' : ' is-clamped'}`}>
                  {goalText}
                </p>
                {goalToggle.show ? (
                  <div className="bo-goal-acts">
                    <button
                      type="button"
                      className="bo-bg-btn"
                      aria-expanded={bgOpen}
                      data-testid="brief-bg-toggle"
                      onClick={() => setBgOpen((v: boolean) => !v)}
                    >
                      <span>{goalToggle.label}</span>
                      {bgOpen ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
                    </button>
                  </div>
                ) : null}
                {bgOpen && bgText ? (
                  <div className="bo-bg-box" data-testid="brief-bg-box">
                    <span className="bo-bg-lbl">当前背景</span>
                    <p>{bgText}</p>
                  </div>
                ) : null}
              </div>
            ) : bgText ? (
              <div className="bo-goal-wrap">
                <div className="bo-bg-box" data-testid="brief-bg-box">
                  <span className="bo-bg-lbl">当前背景</span>
                  <p>{bgText}</p>
                </div>
              </div>
            ) : null}
          </header>

          {/* 2. 现在值得你先看：等你处理、有结果没看、待负责人核对 */}
          {hasAttn ? (
            <section className="bo-sec bo-attn" aria-label="现在值得你先看">
              <div className="bo-sh">
                <h3>现在值得你先看</h3>
                <span className="bo-num short">{attnCount}</span>
              </div>
              <div className="bo-attn-list">
                <YouRows rows={o.you} now={now} live={live} go={go} b={b} />
                {topicSel.unread.length > 0 ? (
                  <div className="bo-row tone-done" data-testid="brief-unread-row">
                    <i className="bo-dot tone-result" aria-hidden="true" />
                    <span className="bo-txt">
                      <b>{topicSel.unread.length} 个话题有结果没看</b>
                      {unreadPreview ? (
                        <small>
                          {unreadPreview}
                          {topicSel.unread.length > 2 ? ` 等 ${topicSel.unread.length} 个` : ''}
                        </small>
                      ) : null}
                    </span>
                    <span className="bo-btns">
                      {topicSel.unread.length === 1 ? (
                        <Link className="btn sm" to={topicHref(topicSel.unread[0].topic)}>
                          去看看
                        </Link>
                      ) : (
                        <button type="button" className="btn sm" onClick={onInspectUnread}>
                          去话题轨看
                        </button>
                      )}
                    </span>
                  </div>
                ) : null}
                <LeadRows rows={o.lead} now={now} live={live} go={go} />
              </div>
            </section>
          ) : null}

          {/* 3. 正在做的话题 */}
          {o.run.length > 0 ? (
            <section className="bo-sec bo-run" aria-label="正在做的话题">
              <div className="bo-sh">
                <h3>正在做的话题</h3>
                <span className="bo-num short">{o.run.length}</span>
              </div>
              <div className="bo-run-list">
                <RunRows rows={o.run} now={now} live={live} b={b} />
              </div>
            </section>
          ) : null}

          {/* 4. 动作进展（列表 / 脉络） */}
          <section className="bo-sec bo-prog" aria-label="动作进展">
            <div className="bo-sh">
              <h3>动作进展</h3>
              {b.actions.length ? (
                <span className="bo-num short">
                  {o.done.length}/{b.actions.length} 做完
                </span>
              ) : null}
              {b.actions.length ? (
                <span className="bo-bar" aria-hidden="true">
                  {(['owner', 'check', 'doing', 'next', 'done'] as const).map((s) =>
                    b.counts[s] ? <i key={s} className={`pb-s-${ACT_CLS[s]}`} style={{ flex: b.counts[s] }} /> : null,
                  )}
                </span>
              ) : null}
              {b.ctx.items.size ? (
                <span className="bo-view" role="tablist" aria-label="进展视图">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={view === 'list'}
                    className={view === 'list' ? 'short on' : 'short'}
                    data-testid="brief-view-list"
                    onClick={() => setView('list')}
                  >
                    列表
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={view === 'flow'}
                    className={view === 'flow' ? 'short on' : 'short'}
                    data-testid="brief-view-flow"
                    onClick={() => setView('flow')}
                  >
                    脉络
                  </button>
                </span>
              ) : null}
            </div>
            {view === 'flow' ? (
              desktop ? (
                <FlowView b={b} picked={focus && 'item' in focus ? focus.item : ''} onPick={setFocus} />
              ) : (
                <PhoneFlow b={b} onPick={setFocus} />
              )
            ) : (
              <div className="bo-acts">
                {!b.actions.length ? (
                  <p className="bo-muted bo-empty">
                    负责人还没把目标拆成动作{b.members.length ? `；专项里有 ${b.members.length} 个话题` : ''}
                  </p>
                ) : null}
                {o.open.map((v: ActionView) => (
                  <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />
                ))}
                {o.done.length ? (
                  <button
                    type="button"
                    className="bo-fold"
                    aria-expanded={doneOpen}
                    onClick={() => setDoneOpen((v: boolean) => !v)}
                  >
                    {doneOpen ? '收起做完的' : `做完 ${o.done.length} 个动作 ›`}
                  </button>
                ) : null}
                {doneOpen
                  ? o.done.map((v: ActionView) => <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />)
                  : null}
                {b.actions.length && b.unmapped.length ? (
                  <p className="bo-muted bo-un">未关联目标的话题 {b.unmapped.length} 个</p>
                ) : null}
              </div>
            )}
          </section>

          {/* 5. 进展报告与时间轴（默认收成一行真实统计，可原地展开） */}
          <ProjectTimeline
            p={p}
            topics={topics}
            lead={lead}
            rep={rep}
            now={now}
            defaultOpen={loc.hash === `#${TIMELINE_ID}`}
          />
        </div>

        {/* 右栏（宽屏 340px 粘性 / 窄屏自动堆叠到底部）：话题与文件资源轨 + 对话与记忆快捷入口 */}
        <aside className="bo-rail" id={RESOURCES_ID} data-testid="brief-resources-rail" aria-label="话题与文件">
          <div className="bo-rail-in">
            {/* A. 话题轨 */}
            <section className="bo-rsec bo-rtopics" aria-label="专项话题">
              <div className="bo-rh">
                <h3>话题</h3>
                <span className="bo-num short">{topics.length}</span>
                {topicSel.priorityCount > 0 ? (
                  <span className="bo-rh-sub short">待看与在做 {topicSel.priorityCount}</span>
                ) : null}
              </div>

              {topicRail.showSearch || topicRail.showFilters ? (
                <div className="bo-rctrl">
                  {topicRail.showSearch ? (
                    <div className="bo-search">
                      <Search className="bo-search-ic" aria-hidden="true" />
                      <input
                        type="search"
                        value={topicQuery}
                        placeholder="筛 T 号或标题…"
                        aria-label="搜索话题"
                        data-testid="brief-topic-search"
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          setTopicQuery(e.target.value);
                          setTopicPageLimit(BRIEF_TOPIC_PAGE);
                        }}
                      />
                      {topicQuery ? (
                        <button
                          type="button"
                          className="bo-search-x"
                          aria-label="清空搜索"
                          onClick={() => {
                            setTopicQuery('');
                            setTopicPageLimit(BRIEF_TOPIC_PAGE);
                          }}
                        >
                          <X aria-hidden="true" />
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                  {topicRail.showFilters ? (
                    <div className="bo-chips" role="group" aria-label="筛选话题状态">
                      {(
                        [
                          ['active', `待看与在做 ${topicSel.priorityCount}`],
                          ['all', `全部 ${topics.length}`],
                          ['done', `已读做完 ${topicSel.doneCount}`],
                        ] as const
                      ).map(([k, label]) => (
                        <button
                          key={k}
                          type="button"
                          className={`bo-chip short${topicSel.activeFilter === k ? ' on' : ''}`}
                          aria-pressed={topicSel.activeFilter === k}
                          data-testid={`brief-topic-filter-${k}`}
                          onClick={() => {
                            setTopicQuery('');
                            setTopicFilter(k === topicSel.defaultFilter ? undefined : k);
                            setTopicPageLimit(BRIEF_TOPIC_PAGE);
                            if (k !== 'active') setTopicsOpen(true);
                          }}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}

              {topicSel.shown.length > 0 ? (
                <div className={`bo-tlist${topicRail.listExpanded ? ' is-expanded' : ''}`}>
                  {topicSel.shown.map(({ topic: t, view: tv, priority }: BriefTopicItem) => (
                    <Link
                      key={t.key}
                      to={topicHref(t)}
                      className={`bo-trow${priority ? ' is-pri' : ''}`}
                      data-testid="brief-topic-item"
                    >
                      <i className={`bo-dot tone-${tv.tone}`} aria-hidden="true" />
                      <span className="bo-tcode short">T{t.number}</span>
                      <span className="bo-tttl" title={t.title}>
                        {t.title}
                      </span>
                      <span className={`bo-tst short${priority ? ` tone-${tv.tone}` : ''}`}>
                        {priority ? tv.word : shortWhen(t.updated_at, now)}
                      </span>
                    </Link>
                  ))}
                </div>
              ) : (
                <p className="bo-muted bo-empty">
                  {!topics.length
                    ? '这个专项还没有话题。'
                    : topicQuery.trim()
                      ? `没有匹配「${topicQuery.trim()}」的话题。`
                      : '这一类里还没有话题，切到「全部」可查看历史记录。'}
                </p>
              )}

              {topicRail.showFooter ? (
                <div className="bo-rfoot">
                  {topicRail.searchTruncatedNote ? (
                    <span className="bo-rtrunc short" role="status" data-testid="brief-topics-trunc-note">
                      {topicRail.searchTruncatedNote}
                    </span>
                  ) : null}
                  {topicRail.canExpandRest ? (
                    <button
                      type="button"
                      className="bo-rmore"
                      data-testid="brief-topics-toggle"
                      onClick={() => setTopicsOpen(true)}
                    >
                      展开其余 {topicSel.restCount} 条
                    </button>
                  ) : null}
                  {topicRail.canShowAllTopics ? (
                    <button
                      type="button"
                      className="bo-rmore"
                      data-testid={topicSel.isSmall ? 'brief-topics-reset' : 'brief-topics-toggle'}
                      onClick={() => {
                        setTopicFilter(topicSel.isSmall ? undefined : 'all');
                        setTopicsOpen(!topicSel.isSmall);
                        setTopicPageLimit(BRIEF_TOPIC_PAGE);
                      }}
                    >
                      查看全部 {topics.length} 个话题
                    </button>
                  ) : null}
                  {topicRail.canLoadMore ? (
                    <button
                      type="button"
                      className="bo-rmore"
                      data-testid="brief-topics-more"
                      onClick={() => setTopicPageLimit((n: number) => n + BRIEF_TOPIC_PAGE)}
                    >
                      {topicRail.searchTruncatedNote
                        ? `再显示 ${Math.min(BRIEF_TOPIC_PAGE, topicSel.restCount)} 条`
                        : `再显示 ${Math.min(BRIEF_TOPIC_PAGE, topicSel.restCount)} 条（余 ${topicSel.restCount}）`}
                    </button>
                  ) : null}
                  {topicRail.canShowAllMatches ? (
                    <button
                      type="button"
                      className="bo-rmore"
                      data-testid="brief-topics-show-all"
                      onClick={() => setTopicPageLimit(Number.POSITIVE_INFINITY)}
                    >
                      展开全部（共 {topicSel.filtered.length} 条）
                    </button>
                  ) : null}
                  {topicRail.canCollapse ? (
                    <button
                      type="button"
                      className="bo-rmore"
                      data-testid="brief-topics-toggle"
                      onClick={() => {
                        setTopicsOpen(false);
                        setTopicPageLimit(BRIEF_TOPIC_PAGE);
                      }}
                    >
                      收起
                    </button>
                  ) : null}
                </div>
              ) : null}
            </section>

            {/* B. 文件与交付轨 */}
            <section className="bo-rsec bo-rfiles" aria-label="文件与交付">
              <div className="bo-rh">
                <h3>文件与交付</h3>
                <span className="bo-num short">{fileCount}</span>
              </div>

              {filesWaiting ? (
                <p className="bo-muted bo-empty" aria-busy="true">
                  文件载入中…
                </p>
              ) : fileSel.all.length > 0 ? (
                <>
                  {fileChips.length > 1 ? (
                    <div className="bo-chips" role="group" aria-label="按类型筛选文件">
                      {fileChips.map((c) => (
                        <button
                          key={c.kind}
                          type="button"
                          className={`bo-chip short${fileKind === c.kind ? ' on' : ''}`}
                          aria-pressed={fileKind === c.kind}
                          data-testid={`brief-file-filter-${c.kind}`}
                          onClick={() => {
                            setFileKind(c.kind);
                            setFilePageLimit(BRIEF_TOPIC_PAGE);
                          }}
                        >
                          {c.label} {c.n}
                        </button>
                      ))}
                    </div>
                  ) : null}
                  <div className={`bo-flist${filesOpen ? ' is-expanded' : ''}`}>
                    {shownFiles.map((f: LibraryItem, idx: number) => (
                      <BriefFileRow key={`${idx}:${f.name}:${String(f.at ?? '')}`} f={f} now={now} />
                    ))}
                  </div>
                  {fileSel.filtered.length > BRIEF_FILE_PREVIEW ? (
                    <div className="bo-rfoot">
                      {!filesOpen ? (
                        <button
                          type="button"
                          className="bo-rmore"
                          data-testid="brief-files-toggle"
                          onClick={() => setFilesOpen(true)}
                        >
                          展开其余 {restFiles} 份
                        </button>
                      ) : (
                        <>
                          {restFiles > 0 ? (
                            <button
                              type="button"
                              className="bo-rmore"
                              onClick={() => setFilePageLimit((n: number) => n + BRIEF_TOPIC_PAGE)}
                            >
                              再显示 {Math.min(BRIEF_TOPIC_PAGE, restFiles)} 份（余 {restFiles}）
                            </button>
                          ) : null}
                          <button
                            type="button"
                            className="bo-rmore"
                            data-testid="brief-files-toggle"
                            onClick={() => {
                              setFilesOpen(false);
                              setFilePageLimit(BRIEF_TOPIC_PAGE);
                            }}
                          >
                            收起
                          </button>
                        </>
                      )}
                    </div>
                  ) : null}
                </>
              ) : (
                <p className="bo-muted bo-empty">还没有文件。话题交付的产物会出现在这里。</p>
              )}
            </section>

            {/* C. 一行直达对话与记忆 */}
            <nav className="bo-rlinks" aria-label="快捷入口">
              <Link to={`${base}/chat`} className="bo-rlink" data-testid="brief-chat-link">
                <MessageSquare aria-hidden="true" />
                <span className="bo-rlink-lbl">去和负责人对话</span>
                {lead?.updated_at ? <small className="short">{shortWhen(lead.updated_at, now)}</small> : null}
                <ChevronRight className="bo-rlink-chev" aria-hidden="true" />
              </Link>
              <Link to={`${base}/memory`} className="bo-rlink" data-testid="brief-memory-link">
                <Brain aria-hidden="true" />
                <span className="bo-rlink-lbl">专项记忆</span>
                <small className="short">{memCount} 条</small>
                <ChevronRight className="bo-rlink-chev" aria-hidden="true" />
              </Link>
            </nav>
          </div>
        </aside>
      </div>

      {focus ? <FlowDrawer b={b} focus={focus} onPick={setFocus} onClose={closeFocus} sheet={!desktop} /> : null}
    </div>
  );
};

export default ProjectBriefOne;
