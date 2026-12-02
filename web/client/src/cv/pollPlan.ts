// 几处轮询拉多勤（T86 体检第 10 条）：纯函数，单测在 scripts/poll-plan.test.mjs。

/** 话题这一路取到什么程度：full 是话题页（在做时高频跟）；aside 只为管家点了“不处理”的题（快照不带，只在这一路有），
 * 不跟着在做高频拉，ASIDE_TURNS_MS 一次；off 不取（大厅、专项页的对话走 /api/room，再取一遍就是双倍的高频轮询） */
export type TurnsUse = 'full' | 'aside' | 'off';
export const ASIDE_TURNS_MS = 30000;

/** 对话组件里话题这一路怎么取：话题页 full；大厅里管家与专项页负责人（T952）aside，只为自己的问题卡和发件行慢慢取 */
export const turnsUseOf = (room: { lead?: unknown } | undefined, butler: boolean): TurnsUse =>
  !room ? 'full' : butler || room.lead ? 'aside' : 'off';

/** 子 Agent 结束后再取多久（秒）：卡片先写成结束、最后一段对话后同步过来的，这段时间里补上；之后不再轮询 */
export const SUBAGENT_SETTLE_S = 30;

type CardLike = { status: string; ended_at: number; last_activity_at?: number };

const ACTIVE = new Set(['preparing', 'running', 'waiting']);

/** 子 Agent 详情的轮询间隔：在做 3 秒；结束后 SUBAGENT_SETTLE_S 秒内 5 秒，之后停（false）。
 * 又动起来（Codex 的子 Agent 能被接着派活）靠快照里父话题的卡片叫醒，见 SubagentPage */
export function subagentPollMs(card: CardLike | undefined, nowSec: number): number | false {
  if (!card || ACTIVE.has(card.status)) return 3000;
  return card.ended_at > 0 && nowSec - card.ended_at < SUBAGENT_SETTLE_S ? 5000 : false;
}

/** 一张子 Agent 卡变没变：状态、最后活动、结束时刻 */
export const subagentCardSig = (card: CardLike): string => `${card.status}:${card.last_activity_at ?? 0}:${card.ended_at}`;
