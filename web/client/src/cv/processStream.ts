import type { StepView, StepsFetchResult, TurnProgressNote } from '@shared/api.interface';
import { fmtDur } from './format';
import { splitLiveProgress, turnTotalSteps } from './lib';

/** 图标已经说了是什么的标题：行里只写内容（“执行命令：ls” 只写 “ls”） */
const SAID_BY_ICON: Set<string> = new Set([
  '读取文件', '修改文件', '写入文件', '执行命令', '查找文件', '搜索文件', '读取网页', '搜索网页', '分配子任务', '子任务',
]);
/** 这些标题不写进名字，改成名字后的小标签（“后台命令：正式部署阶段 2（后台）” 写成 “正式部署阶段 2 [后台]”） */
const AS_TAG: Record<string, string> = { 后台命令: '后台', 启动后台命令: '后台', 更新检查点: '检查点', 浏览目录: '目录' };

/** 单步达到该时长（秒）标为慢步骤，可在顶栏一键筛选 */
export const SLOW_STEP_SEC = 5;
/** 章节折叠胶囊内最慢一步达到该时长（秒）时直接提示“含慢步骤 …” */
export const PILL_SLOW_TAG_SEC = 8;
/** 第一条进展说明之前的工具，若早于第一条进展超过该秒数则单独归为前置工具段 */
const LEAD_STEP_GRACE_SEC = 3;
/** 纯工具轮次默认最多展示的步骤条数（超出则折起较早步骤，顺主页面自然展开） */
export const STEPS_ONLY_KEEP = 8;
const STEPS_ONLY_FOLD_AT = 12;
/** 长任务分段展开步长：一次多渲染这么多步，避免手机端瞬间挂载 600–1000 个步骤行卡顿 */
export const STEPS_PAGE_SIZE = 80;
/** 叙事模式下单次多展开的章节数 */
export const CHAPTERS_PAGE_SIZE = 16;
/** 单一章节内部工具过多时，单次展示的步骤数 */
export const CHAPTER_STEP_PAGE = 60;
/** 叙事模式点「全部工具」时单次展开的跨章节总步骤预算，防止 16×80 一次挂载上千行 */
export const NARRATIVE_TOTAL_STEP_BUDGET = 160;

/** 旧版 Covey 推的是卡片用的转义文本（&amp;、COVEY\_CORE）；这里还原反斜杠与实体，并兜底缺 label/detail 的空值 */
export const plainStepText = (s: string | null | undefined): string =>
  (s ?? '')
    .replace(/\\([`*_[\]\\])/gu, '$1')
    .replace(/&lt;/gu, '<')
    .replace(/&gt;/gu, '>')
    .replace(/&quot;/gu, '"')
    .replace(/&#x27;|&#39;/gu, "'")
    .replace(/&amp;/gu, '&')
    .replace(/&[#a-z0-9]{2,6}$/iu, '…');

export interface StepParts {
  /** 行里写的名字 */
  name: string;
  /** 名字后的小标签：后台、检查点 */
  tag: string;
  /** 步骤标题：执行命令、读取文件 */
  verb: string;
  /** 点开才显示的：命令，或完整路径、完整名字 */
  more: string;
}

const DEEP_ABS_PATH_RE = /(?<![A-Za-z0-9_.:/-])(\/(?:[^\s/：:，,。；;（）()[\]{}「」"'`]+\/){2,}[^\s/：:，,。；;（）()[\]{}「」"'`]+\/?)/gu;

/** 把单行文本中 3 级及以上的 Unix 本机绝对路径收短为 `…/<上级>/<文件名>`，保留 URL 与 2 级短路径 */
export function shortenAbsPaths(text: string): string {
  if (!text || !text.includes('/')) return text;
  return text.replace(DEEP_ABS_PATH_RE, (full: string): string => {
    const trailingSlash: boolean = full.endsWith('/');
    const parts: string[] = full.split('/').filter(Boolean);
    if (parts.length <= 2) return full;
    return `…/${parts.slice(-2).join('/')}${trailingSlash ? '/' : ''}`;
  });
}

/** 一行写什么：标题变成图标或小标签，名字只写目的，命令和完整路径放到点开以后 */
export function stepParts(s: StepView): StepParts {
  const label: string = plainStepText(s.label);
  const m: RegExpMatchArray | null = s.kind === 'other' ? null : label.match(/^([^：·\s]{2,8})：(.*)$/su);
  const verb: string = m ? m[1] : '';
  let rest: string = m ? m[2] : label;
  let more: string = s.detail ? plainStepText(s.detail) : '';
  const cut: number = rest.indexOf(' · ');
  if (cut > 0) {
    more = more || rest.slice(cut + 3);
    rest = rest.slice(0, cut);
  }
  const tag: string = AS_TAG[verb] ?? '';
  let name: string = (m && !SAID_BY_ICON.has(verb) && !tag ? `${verb}：${rest}` : rest).trim();
  if (tag === '后台') name = name.replace(/\s*[（(]后台[)）]$/u, '');
  if (/^\/\S+$/u.test(name)) {
    const parts: string[] = name.split('/').filter(Boolean);
    if (parts.length > 2) {
      more = more || name;
      name = `…/${parts.slice(-2).join('/')}`;
    }
  } else {
    const shortened: string = shortenAbsPaths(name);
    if (shortened !== name) {
      more = more || name;
      name = shortened;
    }
  }
  return { name: name || label, tag, verb, more };
}

/** 运行中折叠步骤卡的单行摘要：保留动作动词并压短深层本机绝对路径，还原转义字符 */
export function liveStepHeadline(s: StepView): string {
  const parts: StepParts = stepParts(s);
  const name: string = shortenAbsPaths(parts.name).trim();
  if (!name) return shortenAbsPaths(plainStepText(s.label)).trim();
  if (parts.verb && !name.startsWith(`${parts.verb}：`)) {
    return `${parts.verb}：${name}`;
  }
  return name;
}

/** 一步的时长（秒）；运行中按当前时刻实时计算 */
export function stepDuration(s: StepView, now: number): number {
  const st: number | null = s.started_at;
  if (st === null || !Number.isFinite(st)) return 0;
  if (s.status === 'running') return Math.max(0, now - st);
  const en: number | null = s.ended_at;
  if (en === null || !Number.isFinite(en)) return 0;
  return Math.max(0, en - st);
}

/** 过程面板里的步骤时长：1 分钟内保留 0.1 秒精度（≥10 秒的整秒不补 .0），1 分钟以上用分秒 */
export function fmtStepDur(sec: number): string {
  const s: number = Math.max(0, Number.isFinite(sec) ? sec : 0);
  if (s < 60) {
    const r1: number = Math.round(s * 10) / 10;
    if (r1 >= 10 && Math.abs(r1 - Math.round(r1)) < 0.05) return `${Math.round(r1)} 秒`;
    return `${r1.toFixed(1)} 秒`;
  }
  return fmtDur(s, true);
}

export interface ProcessStepItem {
  step: StepView;
  key: string;
  /** 从第 1 步起的真实序号（截断时按 totalSteps 对齐到末尾） */
  index: number;
  parts: StepParts;
  dur: number;
  running: boolean;
  slow: boolean;
  failed: boolean;
}

export interface ProcessChapter {
  id: string;
  /** 第一条中文进展前已执行的纯工具段（无正文） */
  lead?: boolean;
  at: number | null;
  text: string;
  steps: ProcessStepItem[];
  toolSec: number;
  slowestSec: number;
  hasRunning: boolean;
  hasSlow: boolean;
  hasFailed: boolean;
}

export interface ProcessModel {
  mode: 'narrative' | 'steps-only';
  chapters: ProcessChapter[];
  steps: ProcessStepItem[];
  totalSteps: number;
  shownSteps: number;
  truncated: boolean;
  totalSec: number;
  toolSec: number;
  /** 扣除工具后的思考/等待时长；工具并发叠加超过墙钟或总时长未知时为 null */
  thinkSec: number | null;
  maxStepDur: number;
  slowCount: number;
  hasRunningStep: boolean;
}

function finalizeChapter(id: string, at: number | null, text: string, steps: ProcessStepItem[], lead = false): ProcessChapter {
  let toolSec = 0;
  let slowestSec = 0;
  let hasRunning = false;
  let hasSlow = false;
  let hasFailed = false;
  for (const item of steps) {
    toolSec += item.dur;
    if (item.dur > slowestSec) slowestSec = item.dur;
    if (item.running) hasRunning = true;
    if (item.slow) hasSlow = true;
    if (item.failed) hasFailed = true;
  }
  return { id, ...(lead ? { lead: true } : {}), at, text, steps, toolSec, slowestSec, hasRunning, hasSlow, hasFailed };
}

/**
 * 方案 1「叙事主线交织流」核心编排器：
 * 1. 有带时间戳的 progress_notes（v69）时，按因果时间把 steps 交织挂载到触发它的中文进展章节下；
 * 2. 旧运行态只有 turn.body 无 progress_notes 时，自动拆成进展章节并把 steps 挂在末章（100% 向后兼容）；
 * 3. 无中文进展的纯工具轮次进入 steps-only 紧凑全宽列表，彻底取代横向甘特与嵌套滚框。
 */
/** 步骤去重键：优先用 StepView.id，缺省时按类型+开始时刻+标题生成稳定指纹，避免无 id 时重复追加 */
export function stepMatchKey(step: StepView): string {
  if (step.id) return `id:${step.id}`;
  return `fp:${step.kind}|${step.started_at ?? ''}|${step.label ?? ''}`;
}

export interface MergedProcess {
  steps: StepView[] | undefined;
  totalSteps: number | undefined;
  progressNotes: TurnProgressNote[] | undefined;
  /** 常规同步窗口已跑出已拉取快照 80 步以上导致中间出现断层：不硬拼错编序号，保留前段 1..N 真序号并提示补齐 */
  gap: boolean;
  /** 断层时尾部大约新增的未拉取步数 */
  staleNewCount: number;
  /** steps[0] 对应的 1-based 起始序号（用于断层时锁定前段真实序号不被 totalSteps 右移） */
  startIndex?: number;
}

/**
 * 将按需拉取的完整步骤与进展说明（v70 steps_fetch）同常规实时同步数据合并：
 * - 先检测 syncedSteps 与 fetched.steps 是否存在交集或步数连续；
 * - 连续时按 stepMatchKey 原地刷新状态并追加末尾新步，保持 1..N 完整连续；
 * - 一旦发现中间断层（如运行中又推进超 80 步或命中旧缓存），绝不硬拼错编前段序号，而是保持原 1..F 编号并标明 gap 触发静默补齐。
 */
export function mergeFullProcess(
  fetched: StepsFetchResult | null | undefined,
  syncedSteps?: StepView[],
  syncedTotalSteps?: number,
  syncedNotes?: TurnProgressNote[],
): MergedProcess {
  if (!fetched) {
    return {
      steps: syncedSteps,
      totalSteps: syncedTotalSteps,
      progressNotes: syncedNotes,
      gap: false,
      staleNewCount: 0,
    };
  }
  const fetchedComplete: boolean = fetched.complete !== false && fetched.steps.length >= fetched.total_steps;
  const startIndex: number = fetchedComplete ? 1 : Math.max(1, fetched.total_steps - fetched.steps.length + 1);
  const byKey = new Map<string, number>();
  for (let i = 0; i < fetched.steps.length; i += 1) {
    byKey.set(stepMatchKey(fetched.steps[i]), i);
  }
  const syncedCount: number = syncedSteps?.length ?? 0;
  const liveTotal: number = Math.max(syncedTotalSteps ?? 0, syncedCount);
  const hasOverlap: boolean = syncedCount > 0 && syncedSteps!.some((s: StepView) => byKey.has(stepMatchKey(s)));
  const isContiguous: boolean =
    syncedCount === 0
    || hasOverlap
    || (liveTotal <= fetched.total_steps + syncedCount && fetched.steps.length > 0);

  if (!isContiguous) {
    return {
      steps: fetched.steps,
      totalSteps: Math.max(fetched.total_steps, liveTotal),
      progressNotes: fetched.progress_notes ?? syncedNotes,
      gap: true,
      staleNewCount: Math.max(1, liveTotal - fetched.total_steps),
      startIndex,
    };
  }

  const mergedSteps: StepView[] = fetched.steps.slice();
  if (syncedSteps?.length) {
    for (const s of syncedSteps) {
      const k: string = stepMatchKey(s);
      const idx: number | undefined = byKey.get(k);
      if (idx !== undefined) {
        mergedSteps[idx] = s;
      } else {
        byKey.set(k, mergedSteps.length);
        mergedSteps.push(s);
      }
    }
  }
  const totalSteps: number = Math.max(fetched.total_steps, startIndex - 1 + mergedSteps.length, liveTotal);

  let progressNotes: TurnProgressNote[] | undefined;
  if (fetched.progress_notes?.length || syncedNotes?.length) {
    const mergedNotes: TurnProgressNote[] = (fetched.progress_notes ?? []).slice();
    const noteById = new Map<string, number>();
    for (let i = 0; i < mergedNotes.length; i += 1) {
      noteById.set(mergedNotes[i].id, i);
    }
    for (const n of syncedNotes ?? []) {
      const idx: number | undefined = noteById.get(n.id);
      if (idx !== undefined) {
        mergedNotes[idx] = n;
      } else {
        noteById.set(n.id, mergedNotes.length);
        mergedNotes.push(n);
      }
    }
    progressNotes = mergedNotes;
  }
  return {
    steps: mergedSteps,
    totalSteps,
    progressNotes,
    gap: false,
    staleNewCount: 0,
    startIndex,
  };
}

export function buildProcessModel(input: {
  steps?: StepView[];
  totalSteps?: number;
  startIndex?: number;
  progressNotes?: TurnProgressNote[];
  liveBody?: string;
  live: boolean;
  startedAt?: number | null;
  elapsed?: number | null;
  now: number;
}): ProcessModel {
  const rawSteps: StepView[] = (input.steps ?? []).filter((s): s is StepView => Boolean(s));
  const totalSteps: number = turnTotalSteps({ steps: rawSteps, total_steps: input.totalSteps });
  const indexOffset: number = typeof input.startIndex === 'number' && Number.isFinite(input.startIndex) && input.startIndex >= 1
    ? Math.round(input.startIndex) - 1
    : Math.max(0, totalSteps - rawSteps.length);
  const stepItems: ProcessStepItem[] = rawSteps.map((s: StepView, idx: number): ProcessStepItem => {
    const running: boolean = s.status === 'running';
    const failed: boolean = s.status === 'failed';
    const dur: number = stepDuration(s, input.now);
    return {
      step: s,
      key: s.id || `step-${indexOffset + idx}`,
      index: indexOffset + idx + 1,
      parts: stepParts(s),
      dur,
      running,
      slow: !running && dur > SLOW_STEP_SEC,
      failed,
    };
  });

  const shownSteps: number = stepItems.length;
  const truncated: boolean = totalSteps > shownSteps;
  const toolSec: number = stepItems.reduce((sum: number, item: ProcessStepItem) => sum + item.dur, 0);
  const maxStepDur: number = stepItems.reduce((m: number, item: ProcessStepItem) => Math.max(m, item.dur), 1);
  const slowCount: number = stepItems.filter((item: ProcessStepItem) => item.slow).length;
  const hasRunningStep: boolean = stepItems.some((item: ProcessStepItem) => item.running);

  let totalSec: number = typeof input.elapsed === 'number' && Number.isFinite(input.elapsed) && input.elapsed > 0 ? input.elapsed : 0;
  if (!totalSec && stepItems.length) {
    const starts: number[] = rawSteps.map((s: StepView) => s.started_at).filter((v: number | null): v is number => typeof v === 'number' && v > 0);
    const ends: number[] = rawSteps
      .map((s: StepView) => (s.status === 'running' ? input.now : s.ended_at ?? s.started_at))
      .filter((v: number | null): v is number => typeof v === 'number' && v > 0);
    if (starts.length && ends.length) totalSec = Math.max(0, Math.max(...ends) - Math.min(...starts));
  }
  const thinkSec: number | null = !truncated && totalSec > 0 && totalSec >= toolSec - 0.5
    ? Math.max(0, totalSec - toolSec)
    : null;

  const pnotes: TurnProgressNote[] = (input.progressNotes ?? []).filter((n: TurnProgressNote) => !!(n?.text ?? '').trim());
  if (pnotes.length) {
    const buckets: ProcessStepItem[][] = pnotes.map(() => []);
    const leadBucket: ProcessStepItem[] = [];
    const hasTimestamps: boolean = pnotes.some((n: TurnProgressNote) => typeof n.at === 'number' && Number.isFinite(n.at));
    const firstAt: number | null = pnotes.find((n: TurnProgressNote) => typeof n.at === 'number' && Number.isFinite(n.at))?.at ?? null;

    for (const item of stepItems) {
      const sat: number | null = item.step.started_at;
      if (!hasTimestamps || sat === null || !Number.isFinite(sat)) {
        buckets[buckets.length - 1].push(item);
        continue;
      }
      if (firstAt !== null && sat < firstAt - LEAD_STEP_GRACE_SEC) {
        leadBucket.push(item);
        continue;
      }
      let target = 0;
      for (let i = 0; i < pnotes.length; i += 1) {
        const nat: number | null = pnotes[i].at;
        if (nat === null || !Number.isFinite(nat)) continue;
        const grace: number = i === 0 ? LEAD_STEP_GRACE_SEC : 1;
        if (sat + grace >= nat) target = i;
      }
      buckets[target].push(item);
    }

    const chapters: ProcessChapter[] = [];
    if (leadBucket.length) {
      chapters.push(finalizeChapter('__lead__', leadBucket[0].step.started_at, '', leadBucket, true));
    }
    for (let i = 0; i < pnotes.length; i += 1) {
      chapters.push(finalizeChapter(pnotes[i].id || `pn-${i}`, pnotes[i].at, pnotes[i].text, buckets[i], false));
    }
    return {
      mode: 'narrative',
      chapters,
      steps: stepItems,
      totalSteps,
      shownSteps,
      truncated,
      totalSec,
      toolSec,
      thinkSec,
      maxStepDur,
      slowCount,
      hasRunningStep,
    };
  }

  // 向后兼容：旧运行态没有 progress_notes 但 turn.body 里有中文进展说明
  if (input.live && input.liveBody && input.liveBody.trim()) {
    const split = splitLiveProgress(input.liveBody, 999);
    if (split.blocks.length) {
      const chapters: ProcessChapter[] = split.blocks.map((text: string, idx: number) =>
        finalizeChapter(`live-${idx}`, null, text, idx === split.blocks.length - 1 ? stepItems : [], false),
      );
      return {
        mode: 'narrative',
        chapters,
        steps: stepItems,
        totalSteps,
        shownSteps,
        truncated,
        totalSec,
        toolSec,
        thinkSec,
        maxStepDur,
        slowCount,
        hasRunningStep,
      };
    }
  }

  // 纯工具轮次（无中文进展说明）
  const chapters: ProcessChapter[] = stepItems.length
    ? [finalizeChapter('__steps__', stepItems[0].step.started_at, '', stepItems, true)]
    : [];
  return {
    mode: 'steps-only',
    chapters,
    steps: stepItems,
    totalSteps,
    shownSteps,
    truncated,
    totalSec,
    toolSec,
    thinkSec,
    maxStepDur,
    slowCount,
    hasRunningStep,
  };
}

/** 仅慢步骤（>5 秒）筛选：只保留包含慢步骤或运行中步骤的章节与对应行 */
export function filterChaptersSlow(chapters: ProcessChapter[], slowOnly: boolean): ProcessChapter[] {
  if (!slowOnly) return chapters;
  const out: ProcessChapter[] = [];
  for (const ch of chapters) {
    const kept: ProcessStepItem[] = ch.steps.filter((s: ProcessStepItem) => s.slow || s.running);
    if (!kept.length) continue;
    out.push(finalizeChapter(ch.id, ch.at, ch.text, kept, !!ch.lead));
  }
  return out;
}

/** 叙事章节折叠计算（零嵌套滚框：点击展开后按 maxShown 与跨章节总步数预算 stepBudget 分段流畅展开） */
export function sliceChapters(
  chapters: ProcessChapter[],
  opts: { live: boolean; brief?: boolean; expandedEarlier: boolean; slowOnly: boolean; maxShown?: number; stepBudget?: number },
): { shown: ProcessChapter[]; earlierCount: number; earlierSteps: number } {
  if (opts.slowOnly) {
    return { shown: chapters, earlierCount: 0, earlierSteps: 0 };
  }
  if (opts.expandedEarlier) {
    const cap: number = opts.maxShown && opts.maxShown > 0 ? Math.min(chapters.length, opts.maxShown) : chapters.length;
    let take: number = cap;
    if (opts.stepBudget && opts.stepBudget > 0 && chapters.length > 2) {
      let acc = 0;
      let count = 0;
      for (let i = chapters.length - 1; i >= Math.max(0, chapters.length - cap); i -= 1) {
        const chSteps: number = Math.min(chapters[i].steps.length, CHAPTER_STEP_PAGE);
        if (count >= 2 && acc + chSteps > opts.stepBudget) break;
        acc += chSteps;
        count += 1;
      }
      take = Math.max(2, count);
    }
    if (chapters.length <= take) {
      return { shown: chapters, earlierCount: 0, earlierSteps: 0 };
    }
    const hidden: ProcessChapter[] = chapters.slice(0, chapters.length - take);
    const earlierSteps: number = hidden.reduce((sum: number, c: ProcessChapter) => sum + c.steps.length, 0);
    return {
      shown: chapters.slice(chapters.length - take),
      earlierCount: hidden.length,
      earlierSteps,
    };
  }
  const keep: number = opts.live ? (opts.brief ? 1 : 3) : (chapters.length > 8 ? 4 : chapters.length);
  if (chapters.length <= keep) {
    return { shown: chapters, earlierCount: 0, earlierSteps: 0 };
  }
  const hidden: ProcessChapter[] = chapters.slice(0, chapters.length - keep);
  const earlierSteps: number = hidden.reduce((sum: number, c: ProcessChapter) => sum + c.steps.length, 0);
  return {
    shown: chapters.slice(chapters.length - keep),
    earlierCount: hidden.length,
    earlierSteps,
  };
}

/** 纯工具模式下较早步骤折叠计算（支持按 maxShown 分段展开，避免百步级一次挂载卡顿） */
export function slicePlainSteps(
  steps: ProcessStepItem[],
  opts: { expandedEarlier: boolean; slowOnly: boolean; maxShown?: number },
): { shown: ProcessStepItem[]; earlierCount: number } {
  if (opts.slowOnly || steps.length <= STEPS_ONLY_FOLD_AT) {
    return { shown: steps, earlierCount: 0 };
  }
  if (opts.expandedEarlier) {
    const cap: number | undefined = opts.maxShown;
    if (!cap || steps.length <= cap) {
      return { shown: steps, earlierCount: 0 };
    }
    return {
      shown: steps.slice(steps.length - cap),
      earlierCount: steps.length - cap,
    };
  }
  return {
    shown: steps.slice(steps.length - STEPS_ONLY_KEEP),
    earlierCount: steps.length - STEPS_ONLY_KEEP,
  };
}

/** 单一章节内部工具过多时按最近 visibleLimit 条分段，返回待展示步骤与剩余更早条数 */
export function sliceChapterSteps(
  steps: ProcessStepItem[],
  visibleLimit: number,
): { shown: ProcessStepItem[]; hidden: number } {
  if (steps.length <= visibleLimit) return { shown: steps, hidden: 0 };
  return {
    shown: steps.slice(steps.length - visibleLimit),
    hidden: steps.length - visibleLimit,
  };
}

export interface FoldBarPlan {
  /** 远程截断条与本地折叠条是否合并为单条展示 */
  mergedIntoTrunc: boolean;
  /** 合并态下追加在截断主文案后的本地折叠说明 */
  mergedNote: string;
  /** 本地展开按钮文案 */
  expandLabel: string;
  /** 是否有“展开全部本地项”副按钮 */
  canExpandAllLocal: boolean;
}

/** 统一过程区顶部的远程截断条与本地分页折叠条：两者同时存在时合并为单条，避免双条叠放且步数口径互相冲突。 */
export function buildFoldBarPlan(opts: {
  mode: 'narrative' | 'plain';
  truncated: boolean;
  earlierOpen: boolean;
  earlierCount: number;
  earlierSteps: number;
  totalLocalPlain: number;
  allToolsOpen: boolean;
  chapterStepBudget: number | null;
}): FoldBarPlan {
  const hasLocalEarlier: boolean = opts.earlierCount > 0;
  const mergedIntoTrunc: boolean = opts.truncated && hasLocalEarlier;
  if (!hasLocalEarlier) {
    return { mergedIntoTrunc: false, mergedNote: '', expandLabel: '', canExpandAllLocal: false };
  }
  if (opts.mode === 'narrative') {
    const batch: number = Math.min(CHAPTERS_PAGE_SIZE, opts.earlierCount);
    const expandLabel: string = mergedIntoTrunc
      ? `${opts.earlierOpen ? '再展开' : '展开'}较早 ${batch} 段`
      : opts.earlierCount > CHAPTERS_PAGE_SIZE
        ? `${opts.earlierOpen ? '再展开' : '展开'}较早 ${CHAPTERS_PAGE_SIZE} 段进展（还剩 ${opts.earlierCount} 段 · ${opts.earlierSteps} 步）`
        : `${opts.earlierOpen ? '再展开' : '展开'}较早 ${opts.earlierCount} 段进展${opts.earlierSteps > 0 ? `（含 ${opts.earlierSteps} 个步骤）` : ''}`;
    const mergedNote: string = `当前页折叠了 ${opts.earlierCount} 段较早进展`;
    const canExpandAllLocal: boolean = opts.earlierCount > CHAPTERS_PAGE_SIZE
      || (opts.allToolsOpen && opts.chapterStepBudget !== null && opts.earlierSteps > NARRATIVE_TOTAL_STEP_BUDGET);
    return { mergedIntoTrunc, mergedNote, expandLabel, canExpandAllLocal };
  }
  const batch: number = Math.min(STEPS_PAGE_SIZE, opts.earlierCount);
  const expandLabel: string = mergedIntoTrunc
    ? `${opts.earlierOpen ? '再展开' : '展开'}较早 ${batch} 步`
    : opts.earlierCount > STEPS_PAGE_SIZE
      ? `${opts.earlierOpen ? '再展开' : '展开'}较早 ${STEPS_PAGE_SIZE} 步（还剩 ${opts.earlierCount} 步 / 共 ${opts.totalLocalPlain} 步）`
      : `展开较早 ${opts.earlierCount} 步（共 ${opts.totalLocalPlain} 步）`;
  const mergedNote: string = `当前页折叠了较早 ${opts.earlierCount} 步`;
  const canExpandAllLocal: boolean = opts.earlierCount > STEPS_PAGE_SIZE;
  return { mergedIntoTrunc, mergedNote, expandLabel, canExpandAllLocal };
}
