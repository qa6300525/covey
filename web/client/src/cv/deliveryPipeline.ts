/**
 * 交付进度（数据约定 v92）纯视图模型与话题匹配逻辑：
 * - 零 DOM / React 依赖，供更新页步进条、五种前后端对齐卡、话题底部交付胶囊与单测共用。
 * - 所有状态词均与 docs/glossary.md 对齐（做完、在做、排队、停住、跳过、空闲）。
 */
import type {
  DeliveryPipeline,
  PipelineAlign,
  PipelineLanded,
  PipelineQueued,
  PipelineStage,
  PipelineStep,
} from '@shared/api.interface';

export type BadgeTone = 'neutral' | 'brand' | 'ok' | 'warn' | 'err';
export type StatusIcon = 'done' | 'failed' | 'waiting' | 'running' | 'idle';
export type NormalizedStageState = 'idle' | 'waiting' | 'doing' | 'done' | 'failed' | 'skipped';

export interface StepperSubStep {
  key: string;
  label: string;
  state: NormalizedStageState;
  statusBadge: StatusIcon;
  tone: BadgeTone;
  stateWord: string;
  detail: string;
}

export interface SoakProgress {
  since: number;
  endsAt: number;
  hours: number;
  elapsed: number;
  remaining: number;
  percent: number;
  ready: boolean;
  summary: string;
}

export interface StepperStageView {
  key: string;
  label: string;
  state: NormalizedStageState;
  statusBadge: StatusIcon;
  tone: BadgeTone;
  stateWord: string;
  detail: string;
  batch: string[];
  scope: string;
  scopeWhy: string;
  skipped: { what: string; why: string }[];
  skippedMore: number;
  coreShort: string;
  release: string;
  steps: StepperSubStep[];
  soak: SoakProgress | null;
}

export interface PipelineStepperView {
  role: 'maintainer' | 'member' | 'other';
  roleLabel: string;
  liveShort: string;
  liveRelease: string;
  stages: StepperStageView[];
  hasActiveDetail: boolean;
}

export interface AlignCardView {
  state: string;
  tone: BadgeTone;
  statusBadge: StatusIcon;
  title: string;
  badgeLabel: string;
  detail: string;
  bridgeShort: string;
  webShort: string;
  staleTabs: number;
  approvalUrl: string;
  canRefresh: boolean;
  canCheck: boolean;
}

export interface QueueRowView {
  commitShort: string;
  branches: string[];
  at: string;
}

export interface QueueListView {
  items: QueueRowView[];
  more: number;
}

export interface LandedRowView {
  name: string;
  topicNumber: number | null;
  commitShort: string;
  handedShort: string;
  state: string;
  stage: string;
  stageLabel: string;
  words: string;
  tone: BadgeTone;
  inFlight: boolean;
}

export interface LandedListView {
  primary: LandedRowView[];
  rest: LandedRowView[];
  more: number;
}

export type TopicDeliveryKind =
  | 'queued_land'
  | 'landing'
  | 'queued_release'
  | 'releasing'
  | 'publishing_web'
  | 'web_approval'
  | 'web_behind'
  | 'held'
  | 'land_failed'
  | 'landed'
  | 'live';

export type CapsuleLamp = 'pulse-brand' | 'pulse-warn' | 'steady-ok' | 'steady-warn' | 'steady-err';

export interface TopicDeliveryMatch {
  kind: TopicDeliveryKind;
  lamp: CapsuleLamp;
  tone: BadgeTone;
  label: string;
  detail: string;
  queueText: string;
  commit: string;
  to: '/settings/upgrade';
  staleTabs: boolean;
}

const HEX_SHA_RE = /^[0-9a-f]{7,40}$/iu;
const HEX_TOKEN_RE = /[0-9a-f]{7,40}/giu;
const HTTPS_URL_RE = /^https:\/\/[^\s]+$/u;
const TOPIC_NUM_RE = /(?:^|[-/])T(\d+)(?:$|[-/])/u;
const TOPIC_KEY_RE = /(?:^|[-/])T\d+-([0-9a-f]{8})(?:$|[-/])/iu;

const STATE_WORDS: Record<NormalizedStageState, string> = {
  done: '做完',
  doing: '在做',
  waiting: '排队',
  failed: '停住',
  skipped: '跳过',
  idle: '空闲',
};

const STATE_ICONS: Record<NormalizedStageState, StatusIcon> = {
  done: 'done',
  doing: 'running',
  waiting: 'waiting',
  failed: 'failed',
  skipped: 'idle',
  idle: 'idle',
};

const STATE_TONES: Record<NormalizedStageState, BadgeTone> = {
  done: 'ok',
  doing: 'brand',
  waiting: 'warn',
  failed: 'err',
  skipped: 'neutral',
  idle: 'neutral',
};

function normalizeStageState(raw: string | undefined): NormalizedStageState {
  if (raw === 'done' || raw === 'doing' || raw === 'waiting' || raw === 'failed' || raw === 'skipped' || raw === 'idle') {
    return raw;
  }
  return 'idle';
}

/** 统一输出 8 位短提交号，非合法提交哈希返回空串 */
export function shortSha(sha: string | null | undefined): string {
  const s: string = String(sha ?? '').trim().toLowerCase();
  if (!HEX_SHA_RE.test(s)) return '';
  return s.slice(0, 8);
}

/** 从分支或合入记录名提取话题 T 号（严格分隔符边界，避免 T20 误匹配 T200） */
export function extractTopicNumber(name: string | null | undefined): number | null {
  const m = TOPIC_NUM_RE.exec(String(name ?? '').trim());
  if (!m) return null;
  const n: number = Number(m[1]);
  return Number.isInteger(n) && n > 0 ? n : null;
}

function shaMatches(a: string, b: string): boolean {
  const x: string = a.trim().toLowerCase();
  const y: string = b.trim().toLowerCase();
  if (!HEX_SHA_RE.test(x) || !HEX_SHA_RE.test(y)) return false;
  return x.startsWith(y) || y.startsWith(x);
}

function branchMatchesTopic(
  name: string,
  topic: { key?: string | null; number?: number | null } | null | undefined,
): boolean {
  if (!name || !topic || !topic.number) return false;
  const num: number | null = extractTopicNumber(name);
  if (num !== topic.number) return false;
  const keyMatch = TOPIC_KEY_RE.exec(name.trim());
  if (keyMatch && topic.key) {
    return topic.key.trim().toLowerCase().startsWith(keyMatch[1].toLowerCase());
  }
  return true;
}

function formatDurationZh(seconds: number): string {
  const s: number = Math.max(0, Math.round(seconds));
  if (s < 60) return '不足 1 分钟';
  const totalMins: number = Math.round(s / 60);
  if (totalMins < 60) return `${totalMins} 分钟`;
  const hours: number = Math.floor(totalMins / 60);
  const mins: number = totalMins % 60;
  return mins === 0 ? `${hours} 小时` : `${hours} 小时 ${mins} 分钟`;
}

function buildSoak(stage: PipelineStage, state: NormalizedStageState, now: number): SoakProgress | null {
  if (stage.key !== 'soak') return null;
  const since: number = typeof stage.since === 'number' && stage.since > 0 ? stage.since : 0;
  const endsAt: number = typeof stage.ends_at === 'number' && stage.ends_at > since ? stage.ends_at : 0;
  if (!since || !endsAt) return null;
  const total: number = endsAt - since;
  const elapsed: number = Math.max(0, Math.min(total, now - since));
  const remaining: number = Math.max(0, endsAt - now);
  const ready: boolean = state === 'done' || now >= endsAt;
  const percent: number = ready ? 100 : Math.min(99, Math.round((elapsed / total) * 100));
  const hours: number = typeof stage.hours === 'number' && stage.hours > 0
    ? stage.hours
    : Math.round((total / 3600) * 10) / 10;
  const summary: string = ready
    ? `现网已跑满 ${hours} 小时，可切正式版`
    : `已运行 ${formatDurationZh(elapsed)}，还差 ${formatDurationZh(remaining)}`;
  return { since, endsAt, hours, elapsed, remaining, percent, ready, summary };
}

function buildSubStep(step: PipelineStep): StepperSubStep {
  const state: NormalizedStageState = normalizeStageState(step.state);
  return {
    key: String(step.key || ''),
    label: String(step.label || step.key || ''),
    state,
    statusBadge: STATE_ICONS[state],
    tone: STATE_TONES[state],
    stateWord: STATE_WORDS[state],
    detail: String(step.detail || ''),
  };
}

/** 更新页一条线实时步进条视图模型（维护者五段 / 同事机三段；pipeline 缺省返回 null） */
export function buildPipelineStepper(
  pipeline: DeliveryPipeline | null | undefined,
  now: number,
): PipelineStepperView | null {
  if (!pipeline || !Array.isArray(pipeline.stages) || pipeline.stages.length === 0) return null;
  const role: 'maintainer' | 'member' | 'other' = pipeline.role === 'maintainer'
    ? 'maintainer'
    : pipeline.role === 'member'
      ? 'member'
      : 'other';
  const roleLabel: string = role === 'maintainer' ? '自动上线' : role === 'member' ? '本机升级' : '交付进度';
  const stages: StepperStageView[] = pipeline.stages.map((stage: PipelineStage) => {
    const state: NormalizedStageState = normalizeStageState(stage.state);
    const steps: StepperSubStep[] = Array.isArray(stage.steps) ? stage.steps.map(buildSubStep) : [];
    const skipped: { what: string; why: string }[] = Array.isArray(stage.skipped)
      ? stage.skipped
        .filter((row) => row && typeof row.what === 'string' && row.what.trim().length > 0)
        .map((row) => ({ what: row.what.trim(), why: String(row.why || '').trim() }))
      : [];
    const batch: string[] = Array.isArray(stage.batch)
      ? stage.batch.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
      : [];
    return {
      key: String(stage.key || ''),
      label: String(stage.label || stage.key || ''),
      state,
      statusBadge: STATE_ICONS[state],
      tone: STATE_TONES[state],
      stateWord: STATE_WORDS[state],
      detail: String(stage.detail || ''),
      batch,
      scope: String(stage.scope || ''),
      scopeWhy: String(stage.scope_why || ''),
      skipped,
      skippedMore: typeof stage.skipped_more === 'number' && stage.skipped_more > 0 ? stage.skipped_more : 0,
      coreShort: shortSha(stage.core),
      release: String(stage.release || ''),
      steps,
      soak: buildSoak(stage, state, now),
    };
  });
  const hasActiveDetail: boolean = stages.some(
    (s: StepperStageView) =>
      (s.key === 'land' || s.key === 'test')
      && (s.state === 'doing' || s.state === 'failed')
      && (s.steps.length > 0 || s.batch.length > 0 || s.skipped.length > 0),
  );
  return {
    role,
    roleLabel,
    liveShort: shortSha(pipeline.live?.core),
    liveRelease: String(pipeline.live?.release || ''),
    stages,
    hasActiveDetail,
  };
}

/** 前后端版本对齐状态提示卡视图模型（完整覆盖 5 种对齐态 + unknown 降级 + 未知枚举兜底） */
export function buildAlignCard(align: PipelineAlign | null | undefined): AlignCardView | null {
  if (!align || typeof align !== 'object') return null;
  const state: string = String(align.state || 'unknown').trim();
  const bridgeShort: string = shortSha(align.bridge);
  const webShort: string = shortSha(align.web);
  const staleTabs: number = typeof align.stale_tabs === 'number' && align.stale_tabs > 0 ? align.stale_tabs : 0;
  const rawUrl: string = String(align.approval_url || '').trim();
  const approvalUrl: string = HTTPS_URL_RE.test(rawUrl) ? rawUrl : '';
  const rawLabel: string = String(align.label || '').trim();
  const rawDetail: string = String(align.detail || '').trim();

  if (state === 'aligned') {
    return {
      state,
      tone: 'ok',
      statusBadge: 'done',
      title: '前后端已对齐',
      badgeLabel: rawLabel || '已对齐',
      detail: rawDetail || 'Bridge 和网页是同一版',
      bridgeShort,
      webShort,
      staleTabs: 0,
      approvalUrl: '',
      canRefresh: false,
      canCheck: false,
    };
  }
  if (state === 'publishing') {
    return {
      state,
      tone: 'brand',
      statusBadge: 'running',
      title: '网页发布中',
      badgeLabel: rawLabel || '发布中',
      detail: rawDetail || '正在发布新版网页工作台',
      bridgeShort,
      webShort,
      staleTabs: 0,
      approvalUrl: '',
      canRefresh: false,
      canCheck: false,
    };
  }
  if (state === 'approval') {
    return {
      state,
      tone: 'warn',
      statusBadge: 'waiting',
      title: '网页发布待审批',
      badgeLabel: rawLabel || '发布待审批',
      detail: rawDetail || '网页发布在等审批，批了网页就是新版',
      bridgeShort,
      webShort,
      staleTabs: 0,
      approvalUrl,
      canRefresh: false,
      canCheck: false,
    };
  }
  if (state === 'web_behind') {
    return {
      state,
      tone: 'err',
      statusBadge: 'failed',
      title: '网页版本滞后',
      badgeLabel: rawLabel || '网页滞后',
      detail: rawDetail || 'Bridge 已是新版，网页还是旧的',
      bridgeShort,
      webShort,
      staleTabs: 0,
      approvalUrl: '',
      canRefresh: false,
      canCheck: true,
    };
  }
  if (state === 'stale_tabs') {
    return {
      state,
      tone: 'warn',
      statusBadge: 'waiting',
      title: '当前存在旧版标签页',
      badgeLabel: rawLabel || '需刷新旧标签页',
      detail: rawDetail || (staleTabs > 0 ? `还有没刷新的旧网页在用（${staleTabs} 个旧版本），刷新或关掉重开` : '服务端已切换新版，请刷新页面'),
      bridgeShort,
      webShort,
      staleTabs,
      approvalUrl: '',
      canRefresh: true,
      canCheck: false,
    };
  }
  return {
    state,
    tone: 'neutral',
    statusBadge: 'idle',
    title: '暂未确认网页版本',
    badgeLabel: rawLabel || '还不知道网页是哪一版',
    detail: rawDetail || '网页服务端还没报它是哪一版，可稍候或刷新页面重新核对',
    bridgeShort,
    webShort,
    staleTabs: 0,
    approvalUrl: '',
    canRefresh: true,
    canCheck: false,
  };
}

/** 排队等下一轮自动上线的批次列表 */
export function buildQueueList(pipeline: DeliveryPipeline | null | undefined): QueueListView {
  if (!pipeline || !Array.isArray(pipeline.queue)) return { items: [], more: 0 };
  const items: QueueRowView[] = pipeline.queue.map((row: PipelineQueued) => ({
    commitShort: shortSha(row.commit),
    branches: String(row.batch || '').split(',').map((b: string) => b.trim()).filter(Boolean),
    at: String(row.at || '').trim(),
  }));
  const more: number = typeof pipeline.queue_more === 'number' && pipeline.queue_more > 0 ? pipeline.queue_more : 0;
  return { items, more };
}

function landedToneAndLabel(row: PipelineLanded, alignState: string): { tone: BadgeTone; stageLabel: string; inFlight: boolean } {
  if (row.state !== 'merged') {
    return { tone: 'err', stageLabel: '合入未过', inFlight: true };
  }
  const st: string = String(row.stage || '');
  if (st === 'live') return { tone: 'ok', stageLabel: '已生效', inFlight: false };
  if (st === 'releasing') return { tone: 'brand', stageLabel: '自动上线', inFlight: true };
  if (st === 'bridge_live') {
    if (alignState === 'publishing') return { tone: 'brand', stageLabel: '发布网页', inFlight: true };
    if (alignState === 'web_behind') return { tone: 'err', stageLabel: '网页滞后', inFlight: true };
    return { tone: 'warn', stageLabel: '网页待更新', inFlight: true };
  }
  if (st === 'queued_release') return { tone: 'warn', stageLabel: '排队上线', inFlight: true };
  if (st === 'held') return { tone: 'err', stageLabel: '上线停住', inFlight: true };
  return { tone: 'warn', stageLabel: '已合入', inFlight: true };
}

/** 最近合入批次列表：最新在前，所有在途批次置顶且永不被默认上限截断 */
export function buildLandedList(
  pipeline: DeliveryPipeline | null | undefined,
  defaultLimit = 5,
): LandedListView {
  if (!pipeline || !Array.isArray(pipeline.landed) || pipeline.landed.length === 0) {
    return { primary: [], rest: [], more: 0 };
  }
  const alignState: string = String(pipeline.align?.state || '');
  const newestFirst: LandedRowView[] = [...pipeline.landed].reverse().map((row: PipelineLanded) => {
    const meta = landedToneAndLabel(row, alignState);
    const words: string = String(row.words || '').trim()
      || (row.state !== 'merged' ? `合入没成（${row.state}）` : meta.stageLabel);
    return {
      name: String(row.name || ''),
      topicNumber: extractTopicNumber(row.name),
      commitShort: shortSha(row.commit) || shortSha(row.handed),
      handedShort: shortSha(row.handed),
      state: String(row.state || ''),
      stage: String(row.stage || ''),
      stageLabel: meta.stageLabel,
      words,
      tone: meta.tone,
      inFlight: meta.inFlight,
    };
  });
  const active: LandedRowView[] = newestFirst.filter((r: LandedRowView) => r.inFlight);
  const done: LandedRowView[] = newestFirst.filter((r: LandedRowView) => !r.inFlight);
  const ordered: LandedRowView[] = [...active, ...done];
  const cutAt: number = Math.max(defaultLimit, active.length);
  const more: number = typeof pipeline.landed_more === 'number' && pipeline.landed_more > 0 ? pipeline.landed_more : 0;
  return {
    primary: ordered.slice(0, cutAt),
    rest: ordered.slice(cutAt),
    more,
  };
}

/** 从话题轮次（新到旧）提取全部有效交付提交号 */
function extractTopicCommits(turns: readonly { delivery?: { commit?: string } }[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const raw: string = String(turns[i]?.delivery?.commit ?? '');
    if (!raw) continue;
    const matches = raw.match(HEX_TOKEN_RE);
    if (!matches) continue;
    for (const token of matches) {
      const low: string = token.toLowerCase();
      if (!seen.has(low)) {
        seen.add(low);
        out.push(low);
      }
    }
  }
  return out;
}

function findQueuePosition(
  queue: readonly PipelineQueued[] | undefined,
  commits: readonly string[],
  topic: { key?: string | null; number?: number | null } | null | undefined,
): { index: number; total: number; commit: string } | null {
  if (!Array.isArray(queue) || queue.length === 0) return null;
  for (let i = 0; i < queue.length; i += 1) {
    const row: PipelineQueued = queue[i];
    const branches: string[] = String(row.batch || '').split(',').map((b: string) => b.trim()).filter(Boolean);
    const hitCommit: boolean = Boolean(row.commit && commits.some((c: string) => shaMatches(c, row.commit)));
    const hitBranch: boolean = branches.some((b: string) => branchMatchesTopic(b, topic));
    if (hitCommit || hitBranch) {
      return { index: i, total: queue.length, commit: shortSha(row.commit) };
    }
  }
  return null;
}

function fromLandedRow(
  row: PipelineLanded,
  pipeline: DeliveryPipeline,
  queuePos: { index: number; total: number; commit: string } | null,
): TopicDeliveryMatch {
  const commit: string = shortSha(row.commit) || shortSha(row.handed);
  const alignState: string = String(pipeline.align?.state || '');
  const staleTabs: boolean = alignState === 'stale_tabs';
  const words: string = String(row.words || '').trim();
  const queueTotal: number = Array.isArray(pipeline.queue) ? pipeline.queue.length : 0;

  if (row.state !== 'merged') {
    return {
      kind: 'land_failed',
      lamp: 'steady-err',
      tone: 'err',
      label: '合入未通过',
      detail: words || `合入没成（${row.state}）`,
      queueText: '',
      commit,
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }

  const st: string = String(row.stage || '');
  if (st === 'live') {
    return {
      kind: 'live',
      lamp: 'steady-ok',
      tone: 'ok',
      label: words || '本机与网页已生效',
      detail: staleTabs ? '新版已生效，存在旧标签页待刷新' : '',
      queueText: '',
      commit,
      to: '/settings/upgrade',
      staleTabs,
    };
  }
  if (st === 'bridge_live') {
    if (alignState === 'publishing') {
      return {
        kind: 'publishing_web',
        lamp: 'pulse-brand',
        tone: 'brand',
        label: '发布网页',
        detail: words || '本机 Bridge 已生效，网页发布中',
        queueText: '',
        commit,
        to: '/settings/upgrade',
        staleTabs: false,
      };
    }
    if (alignState === 'approval') {
      return {
        kind: 'web_approval',
        lamp: 'steady-warn',
        tone: 'warn',
        label: '网页待审批',
        detail: words || '本机 Bridge 已生效，网页发布在等审批',
        queueText: '',
        commit,
        to: '/settings/upgrade',
        staleTabs: false,
      };
    }
    if (alignState === 'web_behind') {
      return {
        kind: 'web_behind',
        lamp: 'steady-err',
        tone: 'err',
        label: '网页滞后',
        detail: words || '本机 Bridge 已生效，网页还是旧的',
        queueText: '',
        commit,
        to: '/settings/upgrade',
        staleTabs: false,
      };
    }
    return {
      kind: 'publishing_web',
      lamp: 'steady-warn',
      tone: 'warn',
      label: '网页待更新',
      detail: words || '本机 Bridge 已生效，网页还没更新',
      queueText: '',
      commit,
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }
  if (st === 'releasing') {
    return {
      kind: 'releasing',
      lamp: 'pulse-brand',
      tone: 'brand',
      label: '自动上线测试',
      detail: words || '自动上线测试中',
      queueText: queueTotal > 0 ? `后有 ${queueTotal} 批排队` : '',
      commit,
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }
  if (st === 'queued_release') {
    const queueText: string = queuePos
      ? `第 ${queuePos.index + 1}/${queuePos.total} 批`
      : queueTotal > 0
        ? `${queueTotal} 批排队中`
        : '';
    return {
      kind: 'queued_release',
      lamp: 'pulse-warn',
      tone: 'warn',
      label: '排队等自动上线',
      detail: words || '已合入，排队等自动上线',
      queueText,
      commit,
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }
  if (st === 'held') {
    return {
      kind: 'held',
      lamp: 'steady-err',
      tone: 'err',
      label: '自动上线停住',
      detail: words || '已合入，自动上线已暂停或停住',
      queueText: '',
      commit,
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }
  return {
    kind: 'landed',
    lamp: 'steady-warn',
    tone: 'warn',
    label: pipeline.role === 'member' ? '等待本机升级' : '已合入主干',
    detail: words || (pipeline.role === 'member' ? '已合入主干，等这台机器升级' : '已合入主干，还没上线'),
    queueText: '',
    commit,
    to: '/settings/upgrade',
    staleTabs: false,
  };
}

/** 话题页底部交付胶囊匹配：按当前话题的提交与分支匹配 pipeline 实时阶段，无匹配返回 null */
export function resolveTopicDelivery(input: {
  topic: { key?: string | null; number?: number | null } | null | undefined;
  turns: readonly { delivery?: { commit?: string } }[];
  pipeline: DeliveryPipeline | null | undefined;
}): TopicDeliveryMatch | null {
  const { topic, turns, pipeline } = input;
  if (!pipeline || !Array.isArray(pipeline.stages)) return null;

  const commits: string[] = extractTopicCommits(turns);
  const landStage: PipelineStage | undefined = pipeline.stages.find((s: PipelineStage) => s.key === 'land');
  const testStage: PipelineStage | undefined = pipeline.stages.find((s: PipelineStage) => s.key === 'test');

  // 1. 正在合入批次里测试或等待（哪怕本轮尚未落盘 delivery.commit 也能第一时间跳灯提示）
  if (landStage && (landStage.state === 'doing' || landStage.state === 'waiting') && Array.isArray(landStage.batch)) {
    const hitInBatch: boolean = landStage.batch.some((b: string) => branchMatchesTopic(b, topic));
    if (hitInBatch) {
      const isDoing: boolean = landStage.state === 'doing';
      const batchN: number = landStage.batch.length;
      return {
        kind: isDoing ? 'landing' : 'queued_land',
        lamp: isDoing ? 'pulse-brand' : 'pulse-warn',
        tone: isDoing ? 'brand' : 'warn',
        label: isDoing ? '排队合入 · 整批测试中' : '排队合入',
        detail: landStage.detail || (isDoing ? '正在运行合入前全量测试' : '等待进入合入批次'),
        queueText: batchN > 1 ? `同批 ${batchN} 份` : '',
        commit: shortSha(commits[0]),
        to: '/settings/upgrade',
        staleTabs: false,
      };
    }
  }

  const queuePos = findQueuePosition(pipeline.queue, commits, topic);

  // 2. 匹配 pipeline.landed（优先按本话题最新提交号匹配 commit/handed，再按分支名兜底）
  if (Array.isArray(pipeline.landed) && pipeline.landed.length > 0) {
    const newestFirst: PipelineLanded[] = [...pipeline.landed].reverse();
    for (const commit of commits) {
      const hitBySha = newestFirst.find(
        (row: PipelineLanded) =>
          (row.commit && shaMatches(commit, row.commit))
          || (row.handed && shaMatches(commit, row.handed)),
      );
      if (hitBySha) return fromLandedRow(hitBySha, pipeline, queuePos);
    }
    const hitByBranch = newestFirst.find((row: PipelineLanded) => branchMatchesTopic(row.name, topic));
    if (hitByBranch) return fromLandedRow(hitByBranch, pipeline, queuePos);
  }

  // 3. 尚未在 landed 中（或已被截出），但在 pipeline.queue 等待下一轮自动上线
  if (queuePos) {
    return {
      kind: 'queued_release',
      lamp: 'pulse-warn',
      tone: 'warn',
      label: '排队等自动上线',
      detail: '已合入主干，等待下一轮自动上线',
      queueText: `第 ${queuePos.index + 1}/${queuePos.total} 批`,
      commit: queuePos.commit || shortSha(commits[0]),
      to: '/settings/upgrade',
      staleTabs: false,
    };
  }

  // 4. 兜底：直配 testStage.core 或 pipeline.live.core（覆盖同事机无 landed 列表或超 30 条记录场景）
  if (commits.length > 0) {
    if (testStage && testStage.state === 'doing' && testStage.core) {
      const hitTest = commits.find((c: string) => shaMatches(c, testStage.core ?? ''));
      if (hitTest) {
        return {
          kind: 'releasing',
          lamp: 'pulse-brand',
          tone: 'brand',
          label: '自动上线测试',
          detail: testStage.detail ? `自动上线中：${testStage.detail}` : '自动上线测试中',
          queueText: '',
          commit: shortSha(hitTest),
          to: '/settings/upgrade',
          staleTabs: false,
        };
      }
    }
    if (pipeline.live?.core) {
      const hitLive = commits.find((c: string) => shaMatches(c, pipeline.live.core));
      if (hitLive) {
        const alignState: string = String(pipeline.align?.state || '');
        if (!pipeline.align || alignState === 'aligned' || alignState === 'stale_tabs') {
          return {
            kind: 'live',
            lamp: 'steady-ok',
            tone: 'ok',
            label: pipeline.align ? '本机与网页已生效' : '本机已生效',
            detail: alignState === 'stale_tabs' ? '新版已生效，存在旧标签页待刷新' : '',
            queueText: '',
            commit: shortSha(hitLive),
            to: '/settings/upgrade',
            staleTabs: alignState === 'stale_tabs',
          };
        }
        return fromLandedRow(
          { name: '', handed: '', commit: hitLive, state: 'merged', stage: 'bridge_live', words: '' },
          pipeline,
          null,
        );
      }
    }
  }

  return null;
}

/** 是否需要 5 秒高频刷新 /api/upgrade（与后端 stamps() 5 秒节奏对齐；仅有 2 小时 stable 观察时不提速） */
export function pipelineNeedsFastPoll(pipeline: DeliveryPipeline | null | undefined): boolean {
  if (!pipeline || !Array.isArray(pipeline.stages)) return false;
  if (pipeline.align?.state === 'publishing') return true;
  if (Array.isArray(pipeline.queue) && pipeline.queue.length > 0) return true;
  if (pipeline.stages.some((s: PipelineStage) => s.key !== 'soak' && (s.state === 'doing' || s.state === 'waiting'))) {
    return true;
  }
  if (
    Array.isArray(pipeline.landed)
    && pipeline.landed.some(
      (r: PipelineLanded) =>
        r.state === 'merged' && (r.stage === 'releasing' || r.stage === 'queued_release' || r.stage === 'bridge_live'),
    )
  ) {
    return true;
  }
  return false;
}
