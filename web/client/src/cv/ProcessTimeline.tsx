import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Bot, ChevronDown, ChevronRight, Circle, FileText, Globe, Lightbulb, Pencil, Search, Terminal } from 'lucide-react';
import type { LiveProcessEvent, StepView } from '@shared/api.interface';
import { Md } from './Md';
import { fmtDur, fmtShort, STEP_VERB } from './lib';
import { AUTO_FOLD_MS, batchOpen, isAutoFoldEligibleStatus, pickedIn, shouldScheduleAutoFold, stepKey, toggleBatch, togglePick } from './processFold';
import { expandedReasoningStore, reasoningSummaryLines, stableReasoningBlockKey } from './reasoningStore';
import { stepParts } from './Waterfall';
import { useTick } from './ui';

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

const clockHM = (sec: number | null | undefined): string =>
  sec ? new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }) : '';

/** 把 `/bin/zsh -lc "ssh -o BatchMode=yes ... host 'actual cmd'"` 洗成一眼能看懂的简短命令摘要 */
export function cleanCmdSummary(raw: string): string {
  let s: string = raw.trim();
  if (!s) return s;

  // 1. 剥掉 /bin/zsh -lc "..." 或 bash -lc '...'
  const sh = /^(?:\/bin\/)?(?:z|ba|da)?sh\s+-[a-z]*c\s+(['"])([\s\S]*)\1$/u.exec(s);
  if (sh) s = sh[2].trim();
  else {
    const shOpen = /^(?:\/bin\/)?(?:z|ba|da)?sh\s+-[a-z]*c\s+(['"])([\s\S]*)$/u.exec(s);
    if (shOpen) s = shOpen[2].trim();
  }

  // 2. 剥掉开头轮询用的 sleep N; / sleep N &&
  let sleepTag = '';
  const sl = /^sleep\s+(\d+)\s*(?:;|&&)\s*([\s\S]+)$/u.exec(s);
  if (sl) {
    sleepTag = `等 ${sl[1]}s → `;
    s = sl[2].trim();
  }

  // 3. 折叠冗长的 ssh -o BatchMode=yes ... user@host -p 22222 <cmd>
  if (/^ssh\s+/u.test(s)) {
    const hostMatch = /\b([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)\b/u.exec(s);
    let shortHost = 'ssh';
    if (hostMatch) {
      const userPart = hostMatch[1].split('@')[0];
      shortHost = userPart.split('.')[0].slice(0, 12);
      const afterHost = s.slice(hostMatch.index + hostMatch[0].length).replace(/^\s*(?:-p\s+\d+\s*)*/u, '').trim();
      if (afterHost) {
        const cleanedRemote = afterHost
          .replace(/^['"]|['"]$/gu, '')
          .replace(/<<\s*['"]?EOF['"]?[\s\S]*$/u, '<<EOF')
          .replace(/\s+/gu, ' ')
          .trim();
        return `${sleepTag}ssh ${shortHost}: ${cleanedRemote}`;
      }
      return `${sleepTag}ssh ${shortHost}`;
    }
    // 截断前的 ssh -o ... 片段
    if (/^ssh\s+-o\s+BatchMode/u.test(s)) {
      return `${sleepTag}ssh 远端命令`;
    }
  }

  return `${sleepTag}${s.replace(/\s+/gu, ' ').trim()}`;
}

export function readableStepLabel(s: StepView): { title: string; full: string; tag: string } {
  const p = stepParts(s);
  const rawFull: string = p.more || p.name;
  if (s.kind === 'command') {
    const cleaned = cleanCmdSummary(p.more || p.name);
    // 如果 clean 出来的只是通用的 "ssh 远端命令" 而原名更有信息，保留原名
    const title = cleaned || p.name;
    return { title, full: rawFull, tag: p.tag };
  }
  return { title: p.name, full: rawFull, tag: p.tag };
}

export interface NarrativeGroup {
  id: string;
  ts: number | null;
  content: string;
  reasonings: string[];
  tools: StepView[];
}

function sameStringList(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((x, i) => x === b[i]);
}

function sameToolList(a: readonly StepView[], b: readonly StepView[]): boolean {
  return a.length === b.length && a.every((x, i) => (
    x === b[i] || (
      x.id === b[i].id &&
      x.status === b[i].status &&
      x.ended_at === b[i].ended_at &&
      x.started_at === b[i].started_at &&
      x.label === b[i].label &&
      x.detail === b[i].detail
    )
  ));
}

function fnv32(s: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i += 1) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36);
}

function buildGroups(steps: readonly StepView[], liveEvents?: readonly LiveProcessEvent[], fallbackBody?: string): NarrativeGroup[] {
  // 将模型带时间戳的 content/reasoning 事件与工具调用按时间戳稳定混排（同秒时模型说明排在工具前面）
  const combined: StepView[] = [];
  const tagged: { ts: number; pri: number; idx: number; step: StepView }[] = [];
  const seenEvKeys = new Map<string, number>();
  (liveEvents ?? []).forEach((ev, idx) => {
    const txt = (ev.text || '').trim();
    if (!txt) return;
    // 使用事件自身稳定 id 或 (kind + ts + 内容摘要哈希) 生成稳态 key，杜绝 32 条滑窗左移时全量重挂
    const rawId = typeof ev.id === 'string' && ev.id.trim() ? ev.id.trim() : '';
    const baseKey = rawId || `${ev.kind === 'reasoning' ? 'r' : 'c'}-${Math.round((ev.ts || 0) * 1000)}-${fnv32(txt.slice(0, 96))}`;
    const dupIdx = seenEvKeys.get(baseKey) ?? 0;
    seenEvKeys.set(baseKey, dupIdx + 1);
    const stableId = dupIdx === 0 ? `ev-${baseKey}` : `ev-${baseKey}-${dupIdx}`;
    tagged.push({
      ts: ev.ts || 0,
      pri: 0,
      idx,
      step: {
        id: stableId,
        kind: ev.kind === 'reasoning' ? 'reasoning' : 'content',
        label: txt.split('\n')[0].slice(0, 120),
        detail: txt,
        started_at: ev.ts || null,
        ended_at: ev.ts || null,
        status: 'done',
      },
    });
  });
  steps.forEach((s, idx) => {
    tagged.push({ ts: s.started_at ?? 0, pri: 1, idx, step: s });
  });
  tagged.sort((a, b) => a.ts - b.ts || a.pri - b.pri || a.idx - b.idx);
  for (const row of tagged) combined.push(row.step);

  const groups: NarrativeGroup[] = [];
  let cur: NarrativeGroup | null = null;
  let pendingReasonings: string[] = [];

  const ensureGroup = (ts: number | null, idSeed: string): NarrativeGroup => {
    if (!cur) {
      cur = { id: idSeed, ts, content: '', reasonings: pendingReasonings, tools: [] };
      pendingReasonings = [];
      groups.push(cur);
    }
    return cur;
  };

  for (let i = 0; i < combined.length; i += 1) {
    const s = combined[i];
    if (s.kind === 'reasoning') {
      const txt = (s.detail || s.label || '').trim();
      if (!txt) continue;
      if (cur && !cur.tools.length) {
        cur.reasonings.push(txt);
      } else {
        pendingReasonings.push(txt);
      }
      continue;
    }
    if (s.kind === 'content') {
      const txt = (s.detail || s.label || '').trim();
      if (!txt) continue;
      cur = {
        id: s.id || `c-${i}`,
        ts: s.started_at,
        content: txt,
        reasonings: pendingReasonings,
        tools: [],
      };
      pendingReasonings = [];
      groups.push(cur);
      continue;
    }
    // 普通工具调用：归属到最近一条模型 content 下方
    const g = ensureGroup(s.started_at, s.id || `t-${i}`);
    g.tools.push(s);
  }

  if (pendingReasonings.length) {
    groups.push({
      id: `r-tail-${fnv32(pendingReasonings[0].slice(0, 96))}`,
      ts: combined[combined.length - 1]?.started_at ?? null,
      content: '',
      reasonings: pendingReasonings,
      tools: [],
    });
  }

  // 如果没有任何 content / reasoning，且外部有 fallbackBody：把引用块（模型思考）归到折叠思考区，其余挂到正文
  const hasAnyNarrative = groups.some((g) => g.content || g.reasonings.length);
  if (!hasAnyNarrative && fallbackBody?.trim()) {
    const blocks = fallbackBody.trim().split(/\n\n+/u);
    const fbReasonings: string[] = [];
    const fbContents: string[] = [];
    for (const blk of blocks) {
      const trimmed = blk.trim();
      if (!trimmed) continue;
      if (trimmed.split('\n').every((ln) => ln.trim().startsWith('>'))) {
        fbReasonings.push(trimmed.split('\n').map((ln) => ln.replace(/^\s*>\s?/u, '')).join('\n').trim());
      } else {
        fbContents.push(trimmed);
      }
    }
    const contentText = fbContents.join('\n\n').trim();
    if (groups.length) {
      groups[0] = { ...groups[0], content: contentText, reasonings: [...fbReasonings, ...groups[0].reasonings] };
    } else if (contentText || fbReasonings.length) {
      groups.push({ id: 'fallback-body', ts: null, content: contentText, reasonings: fbReasonings, tools: [] });
    }
  }

  return groups;
}

/** W50 UI-B5 稳态引用：未变化的历史叙事组复用原对象引用，避免流式/定时刷新触发整段过程流重绘 */
export function stabilizeNarrativeGroups(
  steps: readonly StepView[],
  liveEvents: readonly LiveProcessEvent[] | undefined,
  fallbackBody: string | undefined,
  cache: Map<string, NarrativeGroup>,
): NarrativeGroup[] {
  const raw: NarrativeGroup[] = buildGroups(steps, liveEvents, fallbackBody);
  const nextKeys = new Set<string>();
  const out: NarrativeGroup[] = raw.map((g: NarrativeGroup) => {
    nextKeys.add(g.id);
    const prev: NarrativeGroup | undefined = cache.get(g.id);
    if (
      prev &&
      prev.ts === g.ts &&
      prev.content === g.content &&
      sameStringList(prev.reasonings, g.reasonings) &&
      sameToolList(prev.tools, g.tools)
    ) {
      return prev;
    }
    cache.set(g.id, g);
    return g;
  });
  for (const k of [...cache.keys()]) {
    if (!nextKeys.has(k)) cache.delete(k);
  }
  return out;
}

function summarizeKinds(tools: StepView[]): string {
  const counts = new Map<string, number>();
  for (const t of tools) {
    const label = STEP_VERB[t.kind] || '工具';
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts.entries()].map(([k, n]) => `${k} ${n}`).join(' · ');
}

/** 一组工具调用：收起时只有标题一行（在做什么或几个工具、出错几个、用时），点开是每步一行，再点一步看它的详情。
 * 展开和点开的那一步由 ProcessTimeline 记着（processFold.ts），这里不存状态。 */
const ToolBatch: React.FC<{
  tools: StepView[];
  live: boolean;
  open: boolean;
  picked: string;
  onToggle: (tools: StepView[]) => void;
  onPick: (tools: StepView[], key: string) => void;
}> = React.memo(function ToolBatch({ tools, live, open, picked, onToggle, onPick }) {
  // 非运行态传 0（零计时器订阅）
  const now: number = useTick(live ? 1000 : 0);
  const runningStep: StepView | undefined = [...tools].reverse().find((t) => t.status === 'running');
  const failedCount: number = tools.filter((t) => t.status === 'failed').length;
  const totalSec: number = tools.reduce((acc, t) => {
    if (!t.started_at) return acc;
    const end = t.ended_at ?? (t.status === 'running' ? now : t.started_at);
    return acc + Math.max(0, end - t.started_at);
  }, 0);
  const runningLabel = runningStep ? readableStepLabel(runningStep).title : '';

  return (
    <div className={`pt-tools${runningStep ? ' live' : ''}${open ? ' open' : ''}`}>
      <button type="button" className="pt-tools-h" onClick={() => onToggle(tools)} aria-expanded={open}>
        {open ? <ChevronDown className="pt-chev" /> : <ChevronRight className="pt-chev" />}
        {runningStep ? <i className="pt-dot run" /> : failedCount ? <i className="pt-dot fail" /> : <Terminal className="pt-hic" />}
        <span className="pt-htxt">
          <b>{tools.length} 个工具调用</b>
          <span className="t3">{runningStep ? ` · 正在执行 ${runningLabel}` : `（${summarizeKinds(tools)}）`}</span>
          {failedCount ? <span className="pt-bad"> · {failedCount} 个出错</span> : null}
        </span>
        {totalSec >= 0.5 ? <span className="pt-dur">{fmtDur(totalSec)}</span> : null}
      </button>
      {open ? (
        <div className="pt-tlist">
          {tools.map((s: StepView, idx: number) => {
            const key = stepKey(s, idx);
            const isRun = s.status === 'running';
            const isFail = s.status === 'failed';
            const dur = s.started_at ? Math.max(0, (s.ended_at ?? (isRun ? now : s.started_at)) - s.started_at) : 0;
            const info = readableStepLabel(s);
            const showDetail = picked === key;
            return (
              <div key={key} className={`pt-trow-wrap${showDetail ? ' on' : ''}`}>
                <button
                  type="button"
                  className={`pt-trow${isRun ? ' live' : ''}${isFail ? ' fail' : ''}`}
                  onClick={() => onPick(tools, key)}
                  aria-expanded={showDetail}
                >
                  <span className="pt-tic">{ICON[s.kind] ?? ICON.other}</span>
                  <span className="pt-tname" title={info.full}>{info.title}</span>
                  {info.tag ? <span className="wft">{info.tag}</span> : null}
                  {isFail ? <span className="pt-tfail">出错</span> : null}
                  <span className="pt-tdur">{fmtShort(dur)}</span>
                </button>
                {showDetail ? (
                  <div className="wfd pt-tdetail">
                    <div className="wfd-c">{info.full}</div>
                    <div className="wfd-m">
                      {clockHM(s.started_at)}
                      {s.ended_at ? ` – ${clockHM(s.ended_at)}` : isRun ? ' – 执行中' : ''}
                      <span className="sep">·</span>
                      {fmtShort(dur)}
                    </div>
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
});

const ReasoningFold: React.FC<{
  items: string[];
  turnKey?: string;
  live?: boolean;
  isLatest?: boolean;
  hasStreamingBody?: boolean;
}> = ({ items, turnKey, live = false, isLatest = false, hasStreamingBody = false }) => {
  const blockKey: string = stableReasoningBlockKey(items);
  const storeKey: string = turnKey || '__ephemeral__';
  const [localOpen, setLocalOpen] = useState<boolean>(false);
  const persistedOpen: boolean = useSyncExternalStore(
    (cb: () => void) => expandedReasoningStore.subscribe(cb),
    () => (turnKey ? expandedReasoningStore.isExpanded(storeKey, blockKey) : false),
    () => false,
  );
  const open: boolean = turnKey ? persistedOpen : localOpen;
  const toggleOpen = (): void => {
    if (turnKey) {
      expandedReasoningStore.toggle(storeKey, blockKey);
    } else {
      setLocalOpen((v: boolean) => !v);
    }
  };
  const merged = items.join('\n\n');
  if (!merged) return null;
  const summary = reasoningSummaryLines(items, 2, 120);
  const showRollingPreview: boolean = !open && live && isLatest && !hasStreamingBody && summary.lines.length > 0;
  const label = items.length > 1
    ? `模型思考（${items.length} 段 · ${summary.chars} 字）`
    : `模型思考（${summary.chars} 字）`;
  return (
    <div className={`pt-think${open ? ' open' : ''}${showRollingPreview ? ' has-prev' : ''}`} data-testid="reasoning-fold" data-block-key={blockKey}>
      <button type="button" className="pt-think-h" onClick={toggleOpen} aria-expanded={open}>
        {open ? <ChevronDown /> : <ChevronRight />}
        <Lightbulb />
        <span className="pt-think-t">{open ? '模型思考' : label}</span>
        <span className="sp" />
        <span className="pt-think-act">{open ? '收起' : '展开全部'}</span>
      </button>
      {showRollingPreview ? (
        <div
          className="pt-think-prev"
          data-testid="reasoning-rolling-summary"
          onClick={toggleOpen}
          onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              toggleOpen();
            }
          }}
          role="button"
          tabIndex={0}
        >
          {summary.lines.map((line: string, i: number) => (
            <div key={i} className="pt-think-pline">{line}</div>
          ))}
        </div>
      ) : null}
      {open ? (
        <div className="pt-think-b">
          <Md body={merged} />
        </div>
      ) : null}
    </div>
  );
};

/** 叙事式过程流：每个模型中间回复（content）在上，它触发的一组工具调用紧凑挂在下方，可一键展开。
 * 工具调用默认都收起（在跑的、已结束的一轮一样），标题一行写着在做什么；主人点开的记在这里，快照刷新、新步骤进来不收回去。
 * 完成轮（turnStatus === 'completed' 且无报错步骤）结束后 2.6s 自动收折已展开的工具批次；手动停止/报错轮一律保持展开。 */
const ProcessTimelineInner: React.FC<{
  steps: StepView[];
  liveEvents?: LiveProcessEvent[];
  live: boolean;
  fallbackBody?: string;
  turnStatus?: string;
  turnKey?: string;
  hasStreamingBody?: boolean;
  onOpenChange?: (hasOpen: boolean) => void;
  onAutoFold?: () => void;
  onDomGrow?: () => void;
}> = ({ steps, liveEvents, live, fallbackBody, turnStatus, turnKey, hasStreamingBody, onOpenChange, onAutoFold, onDomGrow }) => {
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set<string>());
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set<string>());
  const groupCacheRef = useRef<Map<string, NarrativeGroup>>(new Map());
  const prevLiveRef = useRef<boolean>(live);
  const userLockedRef = useRef<boolean>(false);
  const autoFoldTimerRef = useRef<number | null>(null);
  const stepsRef = useRef<StepView[]>(steps);
  stepsRef.current = steps;
  const hasOpenRef = useRef<boolean>(opened.size > 0 || picked.size > 0);
  hasOpenRef.current = opened.size > 0 || picked.size > 0;
  const onOpenChangeRef = useRef<((hasOpen: boolean) => void) | undefined>(onOpenChange);
  onOpenChangeRef.current = onOpenChange;
  const onAutoFoldRef = useRef<(() => void) | undefined>(onAutoFold);
  onAutoFoldRef.current = onAutoFold;

  const clearAutoFoldTimer = (): void => {
    if (autoFoldTimerRef.current !== null) {
      window.clearTimeout(autoFoldTimerRef.current);
      autoFoldTimerRef.current = null;
    }
  };

  useEffect(() => {
    onOpenChangeRef.current?.(opened.size > 0 || picked.size > 0);
  }, [opened.size, picked.size]);

  useEffect(() => clearAutoFoldTimer, []);

  // 仅监听 live / turnStatus 切换，避免轮询刷新 steps 数组引用或父级回调引用在 2.6s 途中清掉计时器
  useEffect(() => {
    const wasLive: boolean = prevLiveRef.current;
    prevLiveRef.current = live;
    if (live) {
      userLockedRef.current = false;
      clearAutoFoldTimer();
      return;
    }
    if (!isAutoFoldEligibleStatus(turnStatus)) {
      clearAutoFoldTimer();
      return;
    }
    if (autoFoldTimerRef.current !== null) return;
    const hasFailedStep: boolean = stepsRef.current.some((s: StepView) => s.status === 'failed');
    const reducedMotion: boolean = typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
    const schedule: boolean = shouldScheduleAutoFold({
      prevLive: wasLive,
      live,
      status: turnStatus,
      hasOpenContent: hasOpenRef.current,
      userLocked: userLockedRef.current,
      hasFailedStep,
      reducedMotion,
    });
    if (!schedule) return;
    autoFoldTimerRef.current = window.setTimeout(() => {
      autoFoldTimerRef.current = null;
      if (userLockedRef.current) return;
      if (stepsRef.current.some((s: StepView) => s.status === 'failed')) return;
      setOpened(new Set<string>());
      setPicked(new Set<string>());
      onAutoFoldRef.current?.();
    }, AUTO_FOLD_MS);
  }, [live, turnStatus]);

  const liveRef = useRef<boolean>(live);
  liveRef.current = live;

  const handleToggleBatch = useCallback((tools: StepView[]): void => {
    if (!liveRef.current) {
      userLockedRef.current = true;
      if (autoFoldTimerRef.current !== null) {
        window.clearTimeout(autoFoldTimerRef.current);
        autoFoldTimerRef.current = null;
      }
    }
    setOpened((prev: ReadonlySet<string>) => toggleBatch(prev, tools));
  }, []);

  const handlePickStep = useCallback((tools: StepView[], key: string): void => {
    setPicked((prev: ReadonlySet<string>) => togglePick(prev, tools, key));
  }, []);

  const groups = stabilizeNarrativeGroups(steps, liveEvents, fallbackBody, groupCacheRef.current);
  if (!groups.length) return null;
  return (
    <div className="pt-flow">
      {groups.map((g: NarrativeGroup, idx: number) => {
        const isLast = idx === groups.length - 1;
        return (
          <div key={g.id} className={`pt-step${isLast && live ? ' cur' : ''}`}>
            {g.reasonings.length ? (
              <ReasoningFold
                items={g.reasonings}
                turnKey={turnKey}
                live={live}
                isLatest={isLast}
                hasStreamingBody={Boolean(hasStreamingBody || g.content)}
              />
            ) : null}
            {g.content ? (
              <div className="pt-content">
                {g.ts ? <span className="pt-ts">{clockHM(g.ts)}</span> : null}
                <Md body={g.content} streaming={live && isLast} onStreamFlush={live && isLast ? onDomGrow : undefined} />
              </div>
            ) : null}
            {g.tools.length ? (
              <ToolBatch
                tools={g.tools}
                live={live}
                open={batchOpen(opened, g.tools)}
                picked={pickedIn(picked, g.tools)}
                onToggle={handleToggleBatch}
                onPick={handlePickStep}
              />
            ) : null}
          </div>
        );
      })}
    </div>
  );
};

export const ProcessTimeline = React.memo(ProcessTimelineInner);
