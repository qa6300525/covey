// 子 Agent 的说法：话题因子 Agent 在做（第 17 条）、停住的原因和时限（第 18 条）。纯函数，单测在 scripts/subagent-words.test.mjs。
// 字段是数据约定 v37（Bridge 那半由 T85 加）；旧 Bridge 不推这些字段时，这里全部退回原来的样子。
import type { SnapshotTopic, SubagentCard } from '@shared/api.interface';

type LiveFields = Pick<SnapshotTopic, 'subagents_live' | 'subagents_only'>;

/** 话题里在做的子 Agent 有几个（v37 `subagents_live`；旧 Bridge 没有就是 0） */
export const liveSubagents = (t: LiveFields | null | undefined): number => {
  const n: number = Number(t?.subagents_live ?? 0);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
};

/** 话题“在做”只是因为子 Agent 在跑：主模型那一轮已结束、还没接手（v37 `subagents_only`）。
 * `mainRunning` 是页面自己看到的主模型在跑（turns 里有 running 的一轮）：快照晚到时以它为准，不算“只有子 Agent” */
export const onlySubagents = (t: LiveFields | null | undefined, mainRunning = false): boolean =>
  !mainRunning && !!t?.subagents_only && liveSubagents(t) > 0;

/** “2 个子 Agent 在做” */
export const liveSubagentsText = (n: number): string => `${n} 个子 Agent 在做`;

/** 停住的原因（v37 `end_reason`，Bridge 的错误码，和 covey/app/model_council.py 的 `_ERROR_ZH` 同一套）→ 卡上的短说法 */
const REASON_WORDS: Record<string, string> = {
  timeout: '超时',
  rate_limited: '限流',
  quota_exhausted: '额度用完',
  server_fault: '模型服务出错',
  authentication_error: '鉴权失败',
  region_blocked: '地区受限',
  error: '运行出错',
};

/** 停住了的原因，没有或认不出就空串（不猜）。被停掉的（已停止）不写原因 */
export const subagentReason = (card: Pick<SubagentCard, 'status' | 'end_reason'>): string =>
  card.status === 'failed' && card.end_reason ? (REASON_WORDS[card.end_reason] ?? '') : '';

/** 时限（秒）→ “限时 15 分钟”；没有时限就空串 */
export const timeLimitText = (card: Pick<SubagentCard, 'time_limit'>): string => {
  const sec: number = Number(card.time_limit ?? 0);
  if (!Number.isFinite(sec) || sec <= 0) return '';
  const min: number = Math.round(sec / 60);
  if (min < 1) return `限时 ${Math.round(sec)} 秒`;
  if (min < 60 || min % 60) return `限时 ${min} 分钟`;
  return `限时 ${min / 60} 小时`;
};

/** 状态胶囊上的字：状态词，停住了的跟原因，如“停住了 · 超时” */
export const subagentPillText = (label: string, card: Pick<SubagentCard, 'status' | 'end_reason'>): string => {
  const why: string = subagentReason(card);
  return why ? `${label} · ${why}` : label;
};
