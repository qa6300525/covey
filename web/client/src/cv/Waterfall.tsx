import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Bot, ChevronDown, ChevronRight, Circle, FileText, Globe, Lightbulb, Pencil, Search, Terminal } from 'lucide-react';
import { StatusBadge } from '@/components/ui/badge';
import { Fold } from '@/components/ui/motion';
import type { StepView, StepsFetchResult, TurnProgressNote } from '@shared/api.interface';
import { fetchTurnSteps } from '@client/src/api/workbench';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { STEP_CLS } from './lib';
import { firstStagger, type FirstStagger } from './firstStagger';
import { fmtDur, shortWhen } from './format';
import { Md } from './Md';
import { plainReceipt } from './opWords';
import { scrollBehavior } from './scrollMotion';
import { sendOp, type OpResult } from './sendOp';
import { Dot, useTick } from './ui';
import { canDo } from './webOps';
import {
  CHAPTERS_PAGE_SIZE,
  CHAPTER_STEP_PAGE,
  NARRATIVE_TOTAL_STEP_BUDGET,
  PILL_SLOW_TAG_SEC,
  SLOW_STEP_SEC,
  STEPS_PAGE_SIZE,
  buildFoldBarPlan,
  buildProcessModel,
  filterChaptersSlow,
  fmtStepDur,
  mergeFullProcess,
  sliceChapterSteps,
  sliceChapters,
  slicePlainSteps,
  stepParts,
  type ProcessChapter,
  type ProcessModel,
  type ProcessStepItem,
} from './processStream';

/** 运行中每秒刷新过程模型时，复用已完成步骤的旧 ProcessStepItem 引用，避免几十个历史 StepRow 每秒全量重建 */
export function stabilizeProcessModel(
  next: ProcessModel,
  cache: Map<string, ProcessStepItem>,
): ProcessModel {
  const reusedByKey = new Map<string, ProcessStepItem>();
  const nextKeys = new Set<string>();
  const stableSteps: ProcessStepItem[] = next.steps.map((item: ProcessStepItem) => {
    nextKeys.add(item.key);
    const prev: ProcessStepItem | undefined = cache.get(item.key);
    if (
      prev
      && !item.running
      && !prev.running
      && prev.step === item.step
      && prev.index === item.index
      && prev.dur === item.dur
      && prev.slow === item.slow
      && prev.failed === item.failed
    ) {
      reusedByKey.set(item.key, prev);
      return prev;
    }
    cache.set(item.key, item);
    reusedByKey.set(item.key, item);
    return item;
  });
  for (const key of cache.keys()) {
    if (!nextKeys.has(key)) cache.delete(key);
  }
  const stableChapters: ProcessChapter[] = next.chapters.map((ch: ProcessChapter) => {
    let changed = false;
    const chSteps: ProcessStepItem[] = ch.steps.map((item: ProcessStepItem) => {
      const stable: ProcessStepItem = reusedByKey.get(item.key) ?? item;
      if (stable !== item) changed = true;
      return stable;
    });
    return changed ? { ...ch, steps: chSteps } : ch;
  });
  return { ...next, steps: stableSteps, chapters: stableChapters };
}

export { stepParts } from './processStream';

const STEPS_FETCH_WAIT_MS = 12000;
const FULL_STEPS_CACHE_MAX = 16;
/** 运行中轮次的客户端按需缓存短有效期，避免切出久留后再回来看命中过旧快照产生断层 */
const LIVE_CACHE_TTL_MS = 45000;
/** 运行中轮次出现 >80 步断层时的静默重拉节流间隔 */
const AUTO_REFRESH_GAP_MS = 15000;

interface CachedStepsEntry {
  data: StepsFetchResult;
  cachedAt: number;
  live: boolean;
}
const fullStepsCache = new Map<string, CachedStepsEntry>();

function readCachedSteps(key: string, live: boolean): StepsFetchResult | null {
  if (!key) return null;
  const hit: CachedStepsEntry | undefined = fullStepsCache.get(key);
  if (!hit) return null;
  if (live && Date.now() - hit.cachedAt > LIVE_CACHE_TTL_MS) {
    fullStepsCache.delete(key);
    return null;
  }
  fullStepsCache.delete(key);
  fullStepsCache.set(key, hit);
  return hit.data;
}

function writeCachedSteps(key: string, data: StepsFetchResult, live: boolean): void {
  if (!key) return;
  fullStepsCache.delete(key);
  fullStepsCache.set(key, { data, cachedAt: Date.now(), live });
  while (fullStepsCache.size > FULL_STEPS_CACHE_MAX) {
    const oldest: string | undefined = fullStepsCache.keys().next().value;
    if (oldest !== undefined) fullStepsCache.delete(oldest);
    else break;
  }
}

type FetchState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'loaded'; complete: boolean }
  | { status: 'unsupported' }
  | { status: 'fallback'; note: string; retryable: boolean };

const ICON: Record<string, React.ReactNode> = {
  read: <FileText />,
  edit: <Pencil />,
  command: <Terminal />,
  search: <Search />,
  subagent: <Bot />,
  think: <Lightbulb />,
  web: <Globe />,
  other: <Circle />,
};

const clockSec = (sec: number | null): string =>
  sec ? new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '';

const barToneClass = (item: ProcessStepItem): string => {
  if (item.failed) return ' fail';
  if (item.slow) return ' slow';
  const cls: string = STEP_CLS[item.step.kind] ?? '';
  return cls ? ` ${cls}` : '';
};

const StepRow = React.memo(function StepRow({
  item,
  totalSteps,
  maxDur,
  expanded,
  staggerIndex,
  onToggle,
}: {
  item: ProcessStepItem;
  totalSteps: number;
  maxDur: number;
  expanded: boolean;
  staggerIndex?: number;
  onToggle: (key: string) => void;
}) {
  const { step, parts, dur, running, slow, failed } = item;
  const pct: number = Math.max(4, Math.min(100, (dur / Math.max(maxDur, 1)) * 100));
  const durLabel: string = running ? `已跑 ${Math.max(1, Math.round(dur))} 秒` : failed ? '出错' : fmtStepDur(dur);
  const fullName: string = parts.name.startsWith('…/') && parts.more ? parts.more : parts.name;
  const extraCmd: string = parts.more && !(parts.name.startsWith('…/') && parts.more) ? parts.more : '';
  return (
    <div
      className="ps-sitem"
      data-step-index={item.index}
      style={staggerIndex !== undefined ? ({ '--i': staggerIndex } as React.CSSProperties) : undefined}
    >
      <button
        type="button"
        className={`ps-srow${running ? ' is-live' : ''}${failed ? ' fail' : ''}${expanded ? ' on' : ''}`}
        aria-expanded={expanded}
        onClick={() => onToggle(item.key)}
      >
        <span className="ps-sico" aria-hidden="true">
          {failed ? (
            <StatusBadge status="failed" className="ps-st-badge" label="出错" />
          ) : running ? (
            <StatusBadge status="running" className="ps-st-badge" label="运行中" />
          ) : (
            ICON[step.kind] ?? ICON.other
          )}
        </span>
        <span className="ps-sname">
          {parts.verb ? <span className="ps-sverb">{parts.verb}</span> : null}
          <span className="ps-sname-chip">{parts.name}</span>
          {parts.tag ? <span className="ps-stag">{parts.tag}</span> : null}
        </span>
        <span className="ps-sbar" aria-hidden="true">
          <i className={`ps-sbar-fill${barToneClass(item)}${running ? ' is-live' : ''}`} style={{ width: `${pct.toFixed(1)}%` }} />
        </span>
        <span className={`ps-sdur${slow ? ' slow' : ''}${failed ? ' fail' : ''}`}>{durLabel}</span>
      </button>
      {expanded ? (
        <div className="ps-sdet">
          {fullName !== parts.name ? <div className="ps-sdet-n">{fullName}</div> : null}
          {extraCmd ? <code className="ps-sdet-c">{extraCmd}</code> : null}
          <div className="ps-sdet-m">
            {totalSteps > 1 ? (
              <>
                第 {item.index} / {totalSteps} 步
                <span className="sep">｜</span>
              </>
            ) : null}
            {step.started_at ? `${clockSec(step.started_at)} → ${running ? '现在' : clockSec(step.ended_at)}` : '时刻未知'}
            <span className="sep">｜</span>
            {running ? `已运行 ${fmtStepDur(dur)}` : `耗时 ${fmtStepDur(dur)}`}
            {parts.verb ? (
              <>
                <span className="sep">｜</span>
                {parts.verb}
              </>
            ) : null}
            {failed ? (
              <>
                <span className="sep">｜</span>
                <span className="ps-sdet-f">出错</span>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
});

export interface ProcessStreamProps {
  /** 轮次主键（大厅等列表省略已完成轮次 steps 时直查 /api/turns/:key/steps） */
  turnKey?: string;
  /** 列表接口省略了 steps/progress_notes 明细，展开时先直查数据库补齐 */
  stepsOmitted?: boolean;
  topicKey?: string;
  jobId?: string | null;
  steps?: StepView[];
  totalSteps?: number;
  progressNotes?: TurnProgressNote[];
  liveBody?: string;
  live: boolean;
  brief?: boolean;
  startedAt?: number | null;
  elapsed?: number | null;
  liveHeadline?: string;
  liveWaitSub?: string;
  liveEta?: string;
  liveEtaTip?: string;
  stuck?: boolean;
  /** 是否允许顶栏整体折叠成一行（运行态启用；已完成轮次由外层按钮控制显隐时设为 false） */
  collapsible?: boolean;
  /** 旧轮次按需加载完步骤后回传摘要，供外层折叠钮即时刷新步数与耗时 */
  onStepsLoaded?: (summary: { totalSteps: number; toolSec: number }) => void;
  /** 运行中过程卡展开状态同步给外层（含叙事流自动展开），供完成时决定是否执行 2.6 秒收起过渡 */
  onCardOpenChange?: (open: boolean) => void;
  /** 你手动点开、收起运行中的过程卡时回传：这一轮跑完换成做完的过程块时照你最后的选择开着或收着 */
  onCardToggle?: (open: boolean) => void;
  footer?: React.ReactNode;
}

/**
 * 方案 1「叙事主线交织流」（对标 Claude Extended Thinking + Perplexity Steps）：
 * - 整块对齐 740px 对话阅读列宽，彻底淘汰空旷横向甘特与 280px 固定高度嵌套滚框；
 * - 中文进展为主时间线章节，每段触发的工具收成轻胶囊挂在对应章节下方，点击原地展开全宽步骤行与 64px 耗时微条；
 * - 常规同步保持最近 80 步轻量；点「全部工具」或「加载全部 N 步」时经 steps_fetch（v70）按需补齐完整步骤与进展，并按总预算分段展开、锚定视口防拽回底部。
 */
export const ProcessStream: React.FC<ProcessStreamProps> = ({
  turnKey,
  stepsOmitted = false,
  topicKey,
  jobId,
  steps,
  totalSteps,
  progressNotes,
  liveBody,
  live,
  brief,
  startedAt,
  elapsed,
  liveHeadline,
  liveWaitSub,
  liveEta,
  liveEtaTip,
  stuck,
  collapsible = false,
  onStepsLoaded,
  onCardOpenChange,
  onCardToggle,
  footer,
}) => {
  const qc = useQueryClient();
  const desktop: boolean = useIsDesktop();
  const ops = useWebOps();
  const now: number = useTick(live ? 1000 : 0);
  const cacheKey: string = topicKey && jobId ? `${topicKey}:${jobId}` : (turnKey ? `turn:${turnKey}` : '');
  const prevStepItemsRef = useRef<Map<string, ProcessStepItem>>(new Map());
  // 逐条错开上浮只给第一次画出来时就在的那批步骤，后到的新步骤不按下标等（firstStagger.ts）
  const [stagger] = useState<FirstStagger>(firstStagger);
  useEffect(() => stagger.seal(), [stagger]);

  const [fetched, setFetched] = useState<StepsFetchResult | null>(() => readCachedSteps(cacheKey, live));
  const [fetchState, setFetchState] = useState<FetchState>(() => {
    const cached: StepsFetchResult | null = readCachedSteps(cacheKey, live);
    return cached ? { status: 'loaded', complete: cached.complete !== false } : { status: 'idle' };
  });
  const cardRef = useRef<HTMLDivElement | null>(null);
  /** user：是你点开的（展开、加载更早步骤）才取消对话区跟随；在跑轮次的静默补拉只锚住视口，不打断贴底跟随 */
  const pendingAnchorRef = useRef<{ feed: HTMLElement; el: HTMLElement; top: number; user: boolean } | null>(null);
  const goneRef = useRef<boolean>(false);
  const fetchingRef = useRef<boolean>(false);
  const lastAutoRefreshRef = useRef<number>(0);
  const reportedSummaryRef = useRef<string>('');

  const notifyExpandUnfollow = useCallback((): void => {
    cardRef.current?.dispatchEvent(new CustomEvent('covey:feed-unfollow', { bubbles: true }));
  }, []);

  /** 向下展开长步骤/工具框/过程卡后平滑露出刚展开的区域，不把顶部标题顶出可视区 */
  const revealExpandedSmooth = useCallback((selector?: string): void => {
    window.requestAnimationFrame(() => {
      const card: HTMLDivElement | null = cardRef.current;
      const feed: HTMLElement | null = card?.closest<HTMLElement>('.feed') ?? null;
      if (!card || !feed || !card.isConnected) return;
      const target: HTMLElement = (selector ? card.querySelector<HTMLElement>(selector) : null) ?? card;
      const feedRect: DOMRect = feed.getBoundingClientRect();
      const targetRect: DOMRect = target.getBoundingClientRect();
      const overflow: number = targetRect.bottom - (feedRect.bottom - 16);
      if (overflow <= 4) return;
      const maxAdvance: number = Math.max(0, targetRect.top - feedRect.top - 16);
      const step: number = Math.min(overflow, Math.max(maxAdvance, Math.min(overflow, Math.round(feedRect.height * 0.45))));
      if (step <= 4) return;
      feed.scrollTo({ top: feed.scrollTop + Math.round(step), behavior: scrollBehavior() });
    });
  }, []);

  const captureViewportAnchor = useCallback((user = true): void => {
    const card: HTMLDivElement | null = cardRef.current;
    const feed: HTMLElement | null = card?.closest<HTMLElement>('.feed') ?? null;
    if (card && feed) {
      const feedTop: number = feed.getBoundingClientRect().top;
      const candidates: NodeListOf<HTMLElement> = card.querySelectorAll<HTMLElement>('.ps-ch, .ps-sitem');
      let anchor: HTMLElement = card;
      for (const el of candidates) {
        if (el.getBoundingClientRect().bottom > feedTop + 8) {
          anchor = el;
          break;
        }
      }
      pendingAnchorRef.current = { feed, el: anchor, top: anchor.getBoundingClientRect().top, user };
    }
    if (user) notifyExpandUnfollow();
  }, [notifyExpandUnfollow]);

  useEffect(() => {
    goneRef.current = false;
    return () => {
      goneRef.current = true;
    };
  }, []);

  useEffect(() => {
    const cached: StepsFetchResult | null = readCachedSteps(cacheKey, live);
    setFetched(cached);
    setFetchState(cached ? { status: 'loaded', complete: cached.complete !== false } : { status: 'idle' });
    fetchingRef.current = false;
    reportedSummaryRef.current = '';
  }, [cacheKey, live]);

  const merged = useMemo(
    () => mergeFullProcess(fetched, steps, totalSteps, progressNotes),
    [fetched, steps, totalSteps, progressNotes],
  );

  // 运行中连续合并推进后同步刷新内存缓存，切走再回来时不会命中落后快照产生断层
  useEffect(() => {
    if (!cacheKey || !fetched || merged.gap || !merged.steps?.length) return;
    if (merged.steps.length <= fetched.steps.length && (merged.totalSteps ?? 0) <= fetched.total_steps) return;
    writeCachedSteps(cacheKey, {
      steps: merged.steps,
      total_steps: merged.totalSteps ?? merged.steps.length,
      ...(merged.progressNotes?.length ? { progress_notes: merged.progressNotes } : {}),
      complete: fetched.complete,
    }, live);
  }, [cacheKey, fetched, merged.gap, merged.steps, merged.totalSteps, merged.progressNotes, live]);

  const model = useMemo(
    () =>
      stabilizeProcessModel(
        buildProcessModel({
          steps: merged.steps,
          totalSteps: merged.totalSteps,
          startIndex: merged.startIndex,
          progressNotes: merged.progressNotes,
          liveBody,
          live,
          startedAt,
          elapsed,
          now,
        }),
        prevStepItemsRef.current,
      ),
    [merged.steps, merged.totalSteps, merged.startIndex, merged.progressNotes, liveBody, live, startedAt, elapsed, now],
  );

  // 旧轮次按需拉回步骤后同步刷新外层折叠钮摘要
  useEffect(() => {
    if (!fetched || !onStepsLoaded || model.totalSteps <= 0) return;
    const sig = `${cacheKey}:${model.totalSteps}:${Math.round(model.toolSec)}`;
    if (reportedSummaryRef.current === sig) return;
    reportedSummaryRef.current = sig;
    onStepsLoaded({ totalSteps: model.totalSteps, toolSec: model.toolSec });
  }, [fetched, onStepsLoaded, cacheKey, model.totalSteps, model.toolSec]);

  const hasNarrative: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => !!c.text);
  const [cardOpen, setCardOpen] = useState<boolean>(() => !collapsible || hasNarrative);
  const [everExpanded, setEverExpanded] = useState<boolean>(() => !collapsible || hasNarrative);
  useEffect(() => {
    if (cardOpen) setEverExpanded(true);
    if (live) onCardOpenChange?.(cardOpen);
  }, [cardOpen, live, onCardOpenChange]);
  const [userToggledCard, setUserToggledCard] = useState<boolean>(false);
  const [earlierOpen, setEarlierOpen] = useState<boolean>(false);
  const [chapterLimit, setChapterLimit] = useState<number>(CHAPTERS_PAGE_SIZE);
  const [chapterStepBudget, setChapterStepBudget] = useState<number | null>(NARRATIVE_TOTAL_STEP_BUDGET);
  const [plainLimit, setPlainLimit] = useState<number>(STEPS_PAGE_SIZE);
  const [chStepLimits, setChStepLimits] = useState<Record<string, number>>({});
  const [slowOnly, setSlowOnly] = useState<boolean>(false);
  const [allToolsOpen, setAllToolsOpen] = useState<boolean>(false);
  const [chOpenMap, setChOpenMap] = useState<Record<string, boolean>>({});
  const [openStepKey, setOpenStepKey] = useState<string>('');

  // DOM 向上插入较早步骤/章节后立即补偿 scrollTop，锚定展开前视口并保持 unfollow
  useLayoutEffect(() => {
    const anchor = pendingAnchorRef.current;
    if (!anchor) return;
    pendingAnchorRef.current = null;
    if (anchor.feed.isConnected && anchor.el.isConnected) {
      const delta: number = anchor.el.getBoundingClientRect().top - anchor.top;
      if (Math.abs(delta) > 1) anchor.feed.scrollTop += Math.round(delta);
    }
    if (anchor.user) notifyExpandUnfollow();
  }, [fetched, earlierOpen, chapterLimit, chapterStepBudget, plainLimit, chStepLimits, notifyExpandUnfollow]);

  // 运行中刚出现第一条中文进展时，如用户未手动收起，自动平滑露出最新叙事流
  useEffect(() => {
    if (collapsible && live && hasNarrative && !userToggledCard) {
      setCardOpen(true);
    }
  }, [collapsible, live, hasNarrative, userToggledCard]);

  // 慢步骤归零时自动关闭慢步骤筛选
  useEffect(() => {
    if (slowOnly && model.slowCount === 0) setSlowOnly(false);
  }, [slowOnly, model.slowCount]);

  const opsKnown: boolean = ops !== undefined;
  const supportsFetch: boolean = canDo(ops, 'steps_fetch');
  const canRequestFetch: boolean = !!cacheKey && (!opsKnown || supportsFetch);

  const triggerFetchFull = useCallback(async (opts: { silent?: boolean } = {}): Promise<void> => {
    if (fetchingRef.current) return;
    // 大厅等列表接口省略了已完成轮次的 steps 明细：先走 HTTP 直查数据库（约几十毫秒，无需经 Bridge 往返）
    if (!live && stepsOmitted && turnKey && !fetched) {
      fetchingRef.current = true;
      if (!opts.silent) {
        notifyExpandUnfollow();
        setFetchState({ status: 'loading' });
      }
      try {
        const direct: StepsFetchResult = await fetchTurnSteps(turnKey, { intent: 'user' });
        fetchingRef.current = false;
        if (goneRef.current) return;
        if (direct && (direct.steps.length > 0 || (direct.progress_notes?.length ?? 0) > 0)) {
          captureViewportAnchor(!opts.silent);
          if (cacheKey) writeCachedSteps(cacheKey, direct, false);
          setFetched(direct);
          // 库里存的步骤已被 80 步截断时保持 idle，继续允许点击「加载全部 N 步」走 steps_fetch 补齐完整步骤
          setFetchState(direct.complete === false ? { status: 'idle' } : { status: 'loaded', complete: true });
          return;
        }
      } catch {
        fetchingRef.current = false;
        if (goneRef.current) return;
        if (!opts.silent) {
          setFetchState({ status: 'fallback', note: '加载执行过程失败，请重试', retryable: true });
        }
        return;
      }
    }
    if (!topicKey || !jobId) return;
    if (ops !== undefined && !canDo(ops, 'steps_fetch')) {
      setFetchState({ status: 'unsupported' });
      return;
    }
    fetchingRef.current = true;
    if (!opts.silent) {
      notifyExpandUnfollow();
      setFetchState({ status: 'loading' });
    }
    const r: OpResult = await sendOp(
      { op_id: newOpId(), kind: 'steps_fetch', topic_key: topicKey, payload: { job_id: jobId } },
      qc,
      undefined,
      () => goneRef.current,
      STEPS_FETCH_WAIT_MS,
    );
    fetchingRef.current = false;
    if (goneRef.current) return;
    const stepsData: StepsFetchResult | null = r.phase === 'done' && r.data && 'steps' in r.data && 'total_steps' in r.data ? r.data : null;
    if (stepsData && (stepsData.steps.length > 0 || (stepsData.progress_notes?.length ?? 0) > 0)) {
      captureViewportAnchor(!opts.silent);
      writeCachedSteps(cacheKey, stepsData, live);
      setFetched(stepsData);
      setFetchState({ status: 'loaded', complete: stepsData.complete !== false });
      if (!opts.silent) {
        setEarlierOpen(true);
        setChapterLimit((n: number) => Math.max(n, CHAPTERS_PAGE_SIZE));
        setChapterStepBudget((b: number | null) => (b === null ? null : Math.max(b, NARRATIVE_TOTAL_STEP_BUDGET)));
        setPlainLimit((n: number) => Math.max(n, STEPS_PAGE_SIZE));
      }
      return;
    }
    if (opts.silent) return;
    if (r.phase === 'done') {
      setFetchState({
        status: 'fallback',
        note: '本次回执未带回完整步骤，请重试',
        retryable: true,
      });
      return;
    }
    if (r.phase === 'timeout') {
      setFetchState({
        status: 'fallback',
        note: 'Covey 暂时离线或响应较慢，继续展示最近步骤',
        retryable: true,
      });
      return;
    }
    if (r.phase === 'unsent') {
      setFetchState({
        status: 'fallback',
        note: '暂时连不上网页服务，继续展示最近步骤',
        retryable: true,
      });
      return;
    }
    const reason: string = plainReceipt(r.message);
    setFetchState({
      status: 'fallback',
      note: reason || '暂时无法加载更早步骤，继续展示最近步骤',
      retryable: !/已清理|不认识|没有可展示|只有机器人的使用者|超过单次传输上限/u.test(reason),
    });
  }, [turnKey, stepsOmitted, fetched, topicKey, jobId, cacheKey, ops, qc, live, notifyExpandUnfollow, captureViewportAnchor]);

  // 大厅已完成轮次默认剥离 steps 明细：自动挂载路径走 silent 直查 /api/turns/:key/steps 补齐，不发 unfollow 打断贴底跟随
  useEffect(() => {
    if (live || !stepsOmitted || !turnKey || fetched || steps?.length || fetchState.status !== 'idle') return;
    void triggerFetchFull({ silent: true });
  }, [live, stepsOmitted, turnKey, fetched, steps, fetchState.status, triggerFetchFull]);

  // 运行中任务推进超 80 步出现中间断层时，自动静默补拉最新全量以保持 1..N 连续无断层
  useEffect(() => {
    if (!live || !merged.gap || !cacheKey || fetchingRef.current) return;
    if (opsKnown && !supportsFetch) return;
    if (fetchState.status === 'unsupported' || (fetchState.status === 'fallback' && !fetchState.retryable)) return;
    const t: number = Date.now();
    if (t - lastAutoRefreshRef.current < AUTO_REFRESH_GAP_MS) return;
    lastAutoRefreshRef.current = t;
    void triggerFetchFull({ silent: true });
  }, [live, merged.gap, cacheKey, opsKnown, supportsFetch, fetchState, triggerFetchFull]);

  const filteredChapters: ProcessChapter[] = useMemo(
    () => filterChaptersSlow(model.chapters, slowOnly),
    [model.chapters, slowOnly],
  );
  const chapterSlice = useMemo(
    () =>
      sliceChapters(filteredChapters, {
        live,
        brief,
        expandedEarlier: earlierOpen,
        slowOnly,
        maxShown: earlierOpen ? chapterLimit : undefined,
        stepBudget: earlierOpen && allToolsOpen && chapterStepBudget !== null ? chapterStepBudget : undefined,
      }),
    [filteredChapters, live, brief, earlierOpen, slowOnly, chapterLimit, allToolsOpen, chapterStepBudget],
  );

  const plainFilteredSteps: ProcessStepItem[] = useMemo(
    () => (slowOnly ? model.steps.filter((s: ProcessStepItem) => s.slow || s.running) : model.steps),
    [model.steps, slowOnly],
  );
  const plainSlice = useMemo(
    () =>
      slicePlainSteps(plainFilteredSteps, {
        expandedEarlier: earlierOpen,
        slowOnly,
        maxShown: earlierOpen ? plainLimit : undefined,
      }),
    [plainFilteredSteps, earlierOpen, slowOnly, plainLimit],
  );

  const hasCollapsibleToolGroups: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => c.steps.length > 0);
  const showAllToolsAction: boolean = hasCollapsibleToolGroups || model.truncated;
  const totalSecLabel: string = model.totalSec > 0 ? fmtDur(model.totalSec) : '';
  const splitLabel: string = !live && model.shownSteps > 0
    ? (model.thinkSec !== null
      ? `工具 ${fmtDur(model.toolSec)} · 思考 ${fmtDur(model.thinkSec)}`
      : `工具 ${fmtDur(model.toolSec)}`)
    : '';
  const toggleCard = (): void => {
    if (!collapsible) return;
    const next: boolean = !cardOpen;
    notifyExpandUnfollow();
    setUserToggledCard(true);
    setCardOpen(next);
    onCardToggle?.(next);
    if (next) revealExpandedSmooth();
  };
  const toggleChapterTools = (id: string, currentlyOpen: boolean): void => {
    notifyExpandUnfollow();
    setChOpenMap((prev: Record<string, boolean>) => ({ ...prev, [id]: !currentlyOpen }));
    if (!currentlyOpen) revealExpandedSmooth('.ps-tbox');
  };
  const toggleStep = useCallback((key: string): void => {
    notifyExpandUnfollow();
    setOpenStepKey((cur: string) => {
      const next: string = cur === key ? '' : key;
      if (next) revealExpandedSmooth('.ps-sdet');
      return next;
    });
  }, [notifyExpandUnfollow, revealExpandedSmooth]);

  const handleAllToolsClick = (): void => {
    if (fetchState.status === 'loading') return;
    const next: boolean = !allToolsOpen;
    setAllToolsOpen(next);
    setChOpenMap({});
    if (next) {
      captureViewportAnchor();
      if (model.mode === 'steps-only') {
        setEarlierOpen(true);
        setPlainLimit((n: number) => Math.max(n, STEPS_PAGE_SIZE));
      }
      const alreadyCapped: boolean = fetchState.status === 'loaded' && !fetchState.complete && !merged.gap;
      const blockedFallback: boolean = fetchState.status === 'fallback' && !fetchState.retryable;
      if (model.truncated && cacheKey && !alreadyCapped && !blockedFallback) {
        if (opsKnown && !supportsFetch) {
          setFetchState({ status: 'unsupported' });
        } else if (fetchState.status !== 'unsupported') {
          void triggerFetchFull();
        }
      }
      revealExpandedSmooth();
    } else if (model.mode === 'steps-only') {
      notifyExpandUnfollow();
      setEarlierOpen(false);
    }
  };

  const canLoadOlderTrace: boolean = !live && model.shownSteps === 0 && !!cacheKey;
  const canExpandBody: boolean = model.chapters.length > 0 || model.steps.length > 0 || canLoadOlderTrace || !!footer;
  const defaultChapterKeep: number = live ? (brief ? 1 : 3) : 8;
  const expandEarlierLocal = (): void => {
    captureViewportAnchor();
    if (model.mode === 'narrative') {
      if (!earlierOpen) {
        setEarlierOpen(true);
        setChapterLimit(Math.max(CHAPTERS_PAGE_SIZE, chapterSlice.shown.length + CHAPTERS_PAGE_SIZE));
        setChapterStepBudget(NARRATIVE_TOTAL_STEP_BUDGET);
      } else {
        setChapterLimit((n: number) => n + CHAPTERS_PAGE_SIZE);
        setChapterStepBudget((b: number | null) => (b === null ? null : b + NARRATIVE_TOTAL_STEP_BUDGET));
      }
      return;
    }
    if (!earlierOpen) {
      setEarlierOpen(true);
      setPlainLimit(STEPS_PAGE_SIZE);
    } else {
      setPlainLimit((n: number) => n + STEPS_PAGE_SIZE);
    }
  };
  const foldPlan = buildFoldBarPlan({
    mode: model.mode === 'narrative' ? 'narrative' : 'plain',
    truncated: model.truncated,
    earlierOpen,
    earlierCount: model.mode === 'narrative' ? chapterSlice.earlierCount : plainSlice.earlierCount,
    earlierSteps: model.mode === 'narrative' ? chapterSlice.earlierSteps : 0,
    totalLocalPlain: plainFilteredSteps.length,
    allToolsOpen,
    chapterStepBudget,
  });

  return (
    <div
      ref={cardRef}
      className={`ps-card${live ? ' is-live' : ''}${stuck ? ' stuck' : ''}${!cardOpen ? ' folded' : ''}`}
      data-testid={live ? 'live-process-card' : 'process-stream-card'}
    >
      <div className="ps-head">
        <div className="ps-head-top">
          {collapsible && canExpandBody ? (
            <button
              type="button"
              className="ps-head-main"
              onClick={toggleCard}
              aria-expanded={cardOpen}
              title={cardOpen ? '收起过程' : '展开过程'}
            >
              <Dot tone={live ? (stuck ? 'stuck' : 'running') : 'done'} />
              {model.totalSteps > 0 ? <b>{model.totalSteps} 步</b> : <b>过程</b>}
              {totalSecLabel ? <span className="ps-dur">{totalSecLabel}</span> : null}
              {live && liveEta ? (
                <span className="ps-eta" title={liveEtaTip} data-testid="process-live-eta">
                  {liveEta}
                </span>
              ) : null}
              {!cardOpen && liveHeadline ? <span className="ps-now">{liveHeadline}</span> : null}
              {liveWaitSub ? <span className={`ps-wait${stuck ? ' stuck' : ''}`}>{liveWaitSub}</span> : null}
              {!live && splitLabel ? <span className="ps-split">{splitLabel}</span> : null}
            </button>
          ) : (
            <div className="ps-head-main static">
              <Dot tone={live ? (stuck ? 'stuck' : 'running') : 'done'} />
              {model.totalSteps > 0 ? <b>{model.totalSteps} 步</b> : <b>过程</b>}
              {totalSecLabel ? <span className="ps-dur">{totalSecLabel}</span> : null}
              {live && liveEta ? (
                <span className="ps-eta" title={liveEtaTip} data-testid="process-live-eta">
                  {liveEta}
                </span>
              ) : null}
              {live && liveHeadline && !hasNarrative ? <span className="ps-now">{liveHeadline}</span> : null}
              {liveWaitSub ? <span className={`ps-wait${stuck ? ' stuck' : ''}`}>{liveWaitSub}</span> : null}
              {!live && splitLabel ? <span className="ps-split">{splitLabel}</span> : null}
            </div>
          )}
          {collapsible && canExpandBody ? (
            <button
              type="button"
              className="ps-chev"
              onClick={toggleCard}
              aria-label={cardOpen ? '收起过程' : '展开过程'}
              aria-expanded={cardOpen}
            >
              {cardOpen ? <ChevronDown /> : <ChevronRight />}
            </button>
          ) : null}
        </div>
        {cardOpen && (model.slowCount > 0 || showAllToolsAction) ? (
          <div className="ps-actions">
            {model.slowCount > 0 ? (
              <button
                type="button"
                className={`ps-chip${slowOnly ? ' active' : ''}`}
                aria-pressed={slowOnly}
                data-testid="process-slow-filter"
                onClick={() => setSlowOnly((v: boolean) => !v)}
              >
                <span className="ps-chip-in short">{desktop ? <>仅慢步骤（&gt;{SLOW_STEP_SEC} 秒）</> : '慢步骤'}</span>
              </button>
            ) : null}
            {showAllToolsAction ? (
              <button
                type="button"
                className={`ps-chip${allToolsOpen ? ' active' : ''}`}
                aria-pressed={allToolsOpen}
                aria-busy={fetchState.status === 'loading'}
                disabled={fetchState.status === 'loading'}
                data-testid="process-all-tools-toggle"
                onClick={handleAllToolsClick}
              >
                <span className="ps-chip-in short">{fetchState.status === 'loading' ? '加载中…' : allToolsOpen ? '收起工具' : '全部工具'}</span>
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {canExpandBody ? (
        <Fold open={cardOpen} className="ps-body-fold">
          {cardOpen || everExpanded ? (
          <div className="ps-body" data-testid={live ? 'live-progress-notes' : 'process-stream-body'}>
          {model.truncated ? (() => {
            const plainTruncIdle: boolean = fetchState.status === 'idle' && !merged.gap && !(opsKnown && !supportsFetch && !!cacheKey);
            const mobileInlineMerged: boolean = !desktop && plainTruncIdle && foldPlan.mergedIntoTrunc;
            const earlierCount: number = model.mode === 'narrative' ? chapterSlice.earlierCount : plainSlice.earlierCount;
            const batchSize: number = model.mode === 'narrative' ? CHAPTERS_PAGE_SIZE : STEPS_PAGE_SIZE;
            const unit: string = model.mode === 'narrative' ? '段' : '步';
            const showFoldedTotal: boolean = earlierCount > batchSize;
            return (
              <div className={`wf-trunc${mobileInlineMerged ? ' is-inline' : ''}`} data-testid="steps-truncated-note" role="status">
                {!mobileInlineMerged ? (
                  <span className="wf-trunc-main">
                    {fetchState.status === 'loading' ? (
                      <>
                        <Dot tone="running" />
                        <span data-testid="steps-fetch-loading">正在加载全部 {model.totalSteps} 步…</span>
                      </>
                    ) : merged.gap ? (
                      <span data-testid="steps-gap-note">
                        已展示第 1–{model.shownSteps} 步，后面新增约 {merged.staleNewCount} 步（共 {model.totalSteps} 步）{foldPlan.mergedNote ? ` · ${foldPlan.mergedNote}` : ''}
                      </span>
                    ) : fetchState.status === 'loaded' && !fetchState.complete ? (
                      <span>已加载最近 {model.shownSteps} 步（共 {model.totalSteps} 步，已达单次拉取上限）{foldPlan.mergedNote ? ` · ${foldPlan.mergedNote}` : ''}</span>
                    ) : fetchState.status === 'unsupported' || (opsKnown && !supportsFetch && !!cacheKey) ? (
                      <span data-testid="steps-fetch-note">
                        仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）· 当前 Covey 版本暂不支持加载更早步骤{foldPlan.mergedNote ? ` · ${foldPlan.mergedNote}` : ''}
                      </span>
                    ) : fetchState.status === 'fallback' ? (
                      <span data-testid="steps-fetch-note">
                        仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）· {fetchState.note}{foldPlan.mergedNote ? ` · ${foldPlan.mergedNote}` : ''}
                      </span>
                    ) : !desktop ? (
                      <span>最近 {model.shownSteps} / {model.totalSteps} 步</span>
                    ) : (
                      <span>仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）{foldPlan.mergedNote ? ` · ${foldPlan.mergedNote}` : ''}</span>
                    )}
                  </span>
                ) : null}
                <span className="wf-trunc-acts">
                  {foldPlan.mergedIntoTrunc ? (
                    <button
                      type="button"
                      className="ps-trunc-btn is-expand"
                      aria-expanded={earlierOpen}
                      data-testid="live-progress-toggle"
                      onClick={expandEarlierLocal}
                    >
                      <ChevronRight />
                      <span>
                        {foldPlan.expandLabel}
                        {mobileInlineMerged && showFoldedTotal ? <em className="ps-trunc-sub">（已折 {earlierCount} {unit}）</em> : null}
                      </span>
                    </button>
                  ) : null}
                  {fetchState.status === 'loading' ? null : fetchState.status === 'fallback' && fetchState.retryable ? (
                    <button
                      type="button"
                      className="ps-trunc-btn is-load short"
                      data-testid="load-full-steps-btn"
                      onClick={() => {
                        setAllToolsOpen(true);
                        void triggerFetchFull();
                      }}
                    >
                      重试
                    </button>
                  ) : merged.gap && canRequestFetch ? (
                    <button
                      type="button"
                      className="ps-trunc-btn is-load short"
                      data-testid="load-full-steps-btn"
                      onClick={() => {
                        setAllToolsOpen(true);
                        void triggerFetchFull();
                      }}
                    >
                      补齐最新 {model.totalSteps} 步
                    </button>
                  ) : fetchState.status === 'idle' && canRequestFetch ? (
                    <button
                      type="button"
                      className="ps-trunc-btn is-load short"
                      data-testid="load-full-steps-btn"
                      onClick={() => {
                        setAllToolsOpen(true);
                        void triggerFetchFull();
                      }}
                    >
                      加载全部 {model.totalSteps} 步
                    </button>
                  ) : fetchState.status === 'loaded' && fetchState.complete && canRequestFetch ? (
                    <button
                      type="button"
                      className="ps-trunc-btn is-load short"
                      data-testid="load-full-steps-btn"
                      onClick={() => {
                        setAllToolsOpen(true);
                        void triggerFetchFull();
                      }}
                    >
                      补齐最新 {model.totalSteps} 步
                    </button>
                  ) : null}
                </span>
              </div>
            );
          })() : canLoadOlderTrace ? (
            <div className="wf-trunc" data-testid="older-steps-fetch-bar" role="status">
              <span className="wf-trunc-main">
                {fetchState.status === 'loading' ? (
                  <>
                    <Dot tone="running" />
                    <span data-testid="steps-fetch-loading">正在从本机加载本轮执行步骤…</span>
                  </>
                ) : fetchState.status === 'unsupported' || (opsKnown && !supportsFetch) ? (
                  <span data-testid="steps-fetch-note">本轮较早，当前 Covey 版本暂不支持按需加载历史步骤</span>
                ) : fetchState.status === 'fallback' ? (
                  <span data-testid="steps-fetch-note">本轮较早，{fetchState.note}</span>
                ) : (
                  <span>本轮较早，常规同步未保留执行步骤</span>
                )}
              </span>
              {fetchState.status === 'loading' ? null : fetchState.status === 'fallback' && fetchState.retryable ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => {
                    setAllToolsOpen(true);
                    void triggerFetchFull();
                  }}
                >
                  重试
                </button>
              ) : fetchState.status === 'idle' && canRequestFetch ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => {
                    setAllToolsOpen(true);
                    void triggerFetchFull();
                  }}
                >
                  加载本轮步骤
                </button>
              ) : null}
            </div>
          ) : null}

          {model.mode === 'narrative' ? (
            <div className="ps-stream">
              {chapterSlice.earlierCount > 0 && !foldPlan.mergedIntoTrunc ? (
                <div className="ps-fold-row">
                  <button
                    type="button"
                    className="ps-fold-btn"
                    aria-expanded={earlierOpen}
                    data-testid="live-progress-toggle"
                    onClick={expandEarlierLocal}
                  >
                    <ChevronRight />
                    {foldPlan.expandLabel}
                  </button>
                  {foldPlan.canExpandAllLocal ? (
                    <button
                      type="button"
                      className="ps-more-btn"
                      data-testid="expand-all-chapters-btn"
                      onClick={() => {
                        captureViewportAnchor();
                        setEarlierOpen(true);
                        setChapterLimit(filteredChapters.length);
                        setChapterStepBudget(null);
                      }}
                    >
                      一次展开全部
                    </button>
                  ) : null}
                </div>
              ) : earlierOpen && !slowOnly && filteredChapters.length > defaultChapterKeep ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => {
                    setEarlierOpen(false);
                    setChapterLimit(CHAPTERS_PAGE_SIZE);
                    setChapterStepBudget(NARRATIVE_TOTAL_STEP_BUDGET);
                  }}
                >
                  <ChevronDown />
                  收起较早进展
                </button>
              ) : null}

              {chapterSlice.shown.length ? (
                chapterSlice.shown.map((ch: ProcessChapter, idx: number) => {
                  const isLast: boolean = idx === chapterSlice.shown.length - 1;
                  const isLiveChapter: boolean = live && (ch.hasRunning || isLast);
                  const manualState: boolean | undefined = chOpenMap[ch.id];
                  const defaultExpanded: boolean = allToolsOpen || slowOnly || (live && ch.hasRunning);
                  const toolsExpanded: boolean = manualState !== undefined ? manualState : defaultExpanded;
                  const firstKind: string = ch.steps[0]?.step.kind ?? 'command';
                  const timeStr: string = shortWhen(ch.at);
                  const visibleLimit: number = chStepLimits[ch.id] ?? CHAPTER_STEP_PAGE;
                  const chSteps = slowOnly ? { shown: ch.steps, hidden: 0 } : sliceChapterSteps(ch.steps, visibleLimit);
                  return (
                    <div
                      key={ch.id}
                      className={`ps-ch${isLiveChapter ? ' live-ch' : isLast ? ' latest' : ''}`}
                    >
                      <span className="ps-rail" aria-hidden="true">
                        {live && ch.hasRunning ? <Dot tone="running" /> : <i className="ps-dot" />}
                        {!isLast ? <span className="ps-line" /> : null}
                      </span>
                      <div className="ps-ch-body">
                        {ch.text ? (
                          <div className="ps-ch-content">
                            {timeStr ? <span className="ps-clock">{timeStr}</span> : null}
                            <div className="ps-ch-md">
                              <Md body={ch.text} dim={false} streaming={isLiveChapter} />
                            </div>
                          </div>
                        ) : null}
                        {ch.steps.length ? (
                          toolsExpanded ? (
                            <div className="ps-tbox" data-testid="process-tool-box">
                              <button
                                type="button"
                                className="ps-tbox-hd"
                                aria-expanded={true}
                                onClick={() => toggleChapterTools(ch.id, true)}
                              >
                                <ChevronDown />
                                <span>
                                  {ch.lead ? '先执行' : '本段执行'} {ch.steps.length} 个工具 · 合计 {fmtStepDur(ch.toolSec)}
                                </span>
                              </button>
                              {chSteps.hidden > 0 ? (
                                <div className="ps-ch-more">
                                  <button
                                    type="button"
                                    className="ps-more-btn"
                                    data-testid="chapter-more-steps-btn"
                                    onClick={() => {
                                      captureViewportAnchor();
                                      setChStepLimits((prev: Record<string, number>) => ({
                                        ...prev,
                                        [ch.id]: (prev[ch.id] ?? CHAPTER_STEP_PAGE) + STEPS_PAGE_SIZE,
                                      }));
                                    }}
                                  >
                                    再展开较早 {Math.min(STEPS_PAGE_SIZE, chSteps.hidden)} 步（本段还剩 {chSteps.hidden} 步）
                                  </button>
                                  <button
                                    type="button"
                                    className="ps-more-btn"
                                    data-testid="chapter-all-steps-btn"
                                    onClick={() => {
                                      captureViewportAnchor();
                                      setChStepLimits((prev: Record<string, number>) => ({
                                        ...prev,
                                        [ch.id]: ch.steps.length,
                                      }));
                                    }}
                                  >
                                    本段全展开
                                  </button>
                                </div>
                              ) : null}
                              <div className={`ps-slist${live && chSteps.shown.length <= 8 ? ' ui-stagger' : ''}`}>
                                {chSteps.shown.map((item: ProcessStepItem, idx: number) => (
                                  <StepRow
                                    key={item.key}
                                    item={item}
                                    totalSteps={model.totalSteps}
                                    maxDur={model.maxStepDur}
                                    expanded={openStepKey === item.key}
                                    staggerIndex={live && chSteps.shown.length <= 8 ? stagger.at(item.key, idx) : undefined}
                                    onToggle={toggleStep}
                                  />
                                ))}
                              </div>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className="ps-tpill"
                              aria-expanded={false}
                              data-testid="process-tool-pill"
                              onClick={() => toggleChapterTools(ch.id, false)}
                            >
                              <span className="ps-tpill-in">
                                <span className="ps-tpill-ico" aria-hidden="true">{ICON[firstKind] ?? ICON.command}</span>
                                <span>
                                  {ch.lead ? '前置工具' : '工具'} {ch.steps.length} · {fmtStepDur(ch.toolSec)}
                                </span>
                                {ch.hasFailed ? <span className="ps-fail-tag">含出错</span> : null}
                                {!ch.hasFailed && ch.slowestSec >= PILL_SLOW_TAG_SEC ? (
                                  <span className="ps-slow-tag">含慢步骤 {fmtStepDur(ch.slowestSec)}</span>
                                ) : null}
                                <ChevronRight />
                              </span>
                            </button>
                          )
                        ) : null}
                      </div>
                    </div>
                  );
                })
              ) : (
                <div className="ps-empty">本轮没有符合筛选条件的步骤</div>
              )}
            </div>
          ) : (
            <div className="ps-plain">
              {plainSlice.earlierCount > 0 && !foldPlan.mergedIntoTrunc ? (
                <div className="ps-fold-row">
                  <button
                    type="button"
                    className="ps-fold-btn"
                    aria-expanded={earlierOpen}
                    data-testid="live-progress-toggle"
                    onClick={expandEarlierLocal}
                  >
                    <ChevronRight />
                    {foldPlan.expandLabel}
                  </button>
                  {foldPlan.canExpandAllLocal ? (
                    <button
                      type="button"
                      className="ps-more-btn"
                      data-testid="expand-all-steps-btn"
                      onClick={() => {
                        captureViewportAnchor();
                        setEarlierOpen(true);
                        setPlainLimit(plainFilteredSteps.length);
                      }}
                    >
                      全部展开
                    </button>
                  ) : null}
                </div>
              ) : earlierOpen && !slowOnly && plainFilteredSteps.length > 12 ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => {
                    setEarlierOpen(false);
                    setPlainLimit(STEPS_PAGE_SIZE);
                  }}
                >
                  <ChevronDown />
                  收起较早步骤
                </button>
              ) : null}
              <div className={`ps-slist${live && plainSlice.shown.length <= 8 ? ' ui-stagger' : ''}`}>
                {plainSlice.shown.map((item: ProcessStepItem, idx: number) => (
                  <StepRow
                    key={item.key}
                    item={item}
                    totalSteps={model.totalSteps}
                    maxDur={model.maxStepDur}
                    expanded={openStepKey === item.key}
                    staggerIndex={live && plainSlice.shown.length <= 8 ? stagger.at(item.key, idx) : undefined}
                    onToggle={toggleStep}
                  />
                ))}
              </div>
            </div>
          )}

          {footer ? <div className="ps-foot">{footer}</div> : null}
          </div>
          ) : null}
        </Fold>
      ) : null}
    </div>
  );
};

/** 兼容入口：保留旧导出名，内部直接走方案 1 收窄全宽步骤流（不再渲染横向大甘特） */
export const Waterfall: React.FC<{ steps: StepView[]; live: boolean; rows?: number }> = ({ steps, live }) => (
  <ProcessStream steps={steps} live={live} collapsible={false} />
);
