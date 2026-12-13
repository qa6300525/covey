// 几处轮询拉多勤（T86 体检第 10 条 + W50 UI-B5 自适应退避轮询）：纯函数，单测在 scripts/poll-plan.test.mjs 与 scripts/ui-b5-perf-skeleton-poll.test.mjs。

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

/* ================= W50 UI-B5：自适应退避轮询（带上限 + 用户交互立刻回最快档） ================= */

/** 用户交互后维持最快档的窗口（ms） */
export const POLL_INTERACTION_FAST_MS = 10_000;
/** 前台空闲退避上限（ms）：15 秒封顶，不无限拉长 */
export const POLL_IDLE_MAX_MS = 15_000;
/** 连续请求失败指数退避上限（ms）：30 秒封顶（2s -> 4s -> 8s -> 16s -> 30s） */
export const POLL_ERROR_MAX_MS = 30_000;

export interface AdaptivePollInput {
  /** 当前有运行中的任务、在跑轮次或待处理发件 */
  active: boolean;
  /** 最快档间隔（ms），如 snapshot=1000 / turns=600 / room=800 */
  fastMs: number;
  /** 默认空闲起步间隔（ms），默认 2500 */
  baseMs?: number;
  /** 页面处于后台隐藏态时暂停轮询（返回 false） */
  hidden?: boolean;
  /** 连续失败次数（0 表示正常） */
  consecutiveFails?: number;
  /** 距离最近一次用户交互的毫秒数（0 表示刚刚交互） */
  idleMs?: number;
  /** 是否处于写操作突发窗口 */
  actionBurst?: boolean;
  /** 空闲退避上限（ms），默认 POLL_IDLE_MAX_MS */
  maxIdleMs?: number;
  /** 报错退避上限（ms），默认 POLL_ERROR_MAX_MS */
  maxErrorMs?: number;
}

/**
 * 计算自适应轮询间隔（ms），返回 false 表示暂停：
 * 1. 页面隐藏（hidden=true）-> false（切后台停止轮询）；
 * 2. 连续报错（consecutiveFails > 0）-> 指数退避，封顶 maxErrorMs（30s）；
 * 3. 任务运行中 / 写操作突发 / 用户刚刚交互（idleMs < POLL_INTERACTION_FAST_MS）-> 立即走最快档 fastMs；
 * 4. 前台空闲随静置时间分档退避（baseMs -> 5s -> 10s -> 15s），严格封顶 maxIdleMs。
 */
export function adaptivePollMs(input: AdaptivePollInput): number | false {
  if (input.hidden) return false;
  const fastMs: number = Math.max(250, input.fastMs);
  const baseMs: number = Math.max(fastMs, input.baseMs ?? 2500);
  const maxIdleMs: number = Math.max(baseMs, input.maxIdleMs ?? POLL_IDLE_MAX_MS);
  const maxErrorMs: number = Math.max(fastMs, input.maxErrorMs ?? POLL_ERROR_MAX_MS);
  const fails: number = Math.max(0, Math.floor(input.consecutiveFails ?? 0));

  if (fails > 0) {
    const exp: number = Math.min(fails, 5);
    const stepBase: number = Math.max(fastMs, 1000);
    return Math.min(maxErrorMs, stepBase * (2 ** exp));
  }

  const idleMs: number = Math.max(0, input.idleMs ?? 0);
  if (input.active || input.actionBurst || idleMs < POLL_INTERACTION_FAST_MS) {
    return fastMs;
  }
  if (idleMs < 30_000) return Math.min(maxIdleMs, baseMs);
  if (idleMs < 90_000) return Math.min(maxIdleMs, Math.max(baseMs, 5000));
  if (idleMs < 180_000) return Math.min(maxIdleMs, Math.max(baseMs, 10_000));
  return maxIdleMs;
}

export interface PollBackoffController {
  /**
   * 记录用户交互并计算唤醒计划：
   * - 立刻把空闲时钟清零回到最快档；
   * - 若此前已进入退避（或尚有未发出的待唤醒标记）：
   *   - 距上次拉取 >= fastMs -> 返回 0（立刻唤醒补拉）；
   *   - 距上次拉取 < fastMs -> 返回剩余毫秒数 fastMs - elapsed（排期提前拉取，缩短 15s 定时器），且保留 pendingWake 供后续点击继续唤醒；
   * - 若已在最快档且无待唤醒 -> 返回 null。
   */
  planInteractionWake: (fastMs: number) => number | null;
  /** 记录用户交互：立刻把空闲时钟清零回到最快档；若此前已进入退避（或待唤醒）且距上次拉取 >= fastMs，返回 true 指示立即唤醒补拉 */
  noteInteraction: (fastMs: number) => boolean;
  /** 记录一次成功拉取 */
  recordFetchAt: (at?: number) => void;
  /** 记录一次失败（递增连续失败计数） */
  recordFailure: () => number;
  /** 重置失败计数（成功或切回前台/重连时） */
  resetFailures: () => void;
  /** 当前静置毫秒数 */
  getIdleMs: () => number;
  /** 当前连续失败次数 */
  getFails: () => number;
  /** 按当前状态计算轮询间隔 */
  interval: (opts: Omit<AdaptivePollInput, 'idleMs' | 'consecutiveFails'>) => number | false;
}

/** 可测试的自适应退避控制器：跟踪最近交互时刻、最近拉取时刻、待唤醒标记与连续失败次数 */
export function createPollBackoffController(now: () => number = () => Date.now()): PollBackoffController {
  let lastInteractionAt: number = now();
  let lastFetchAt = 0;
  let consecutiveFails = 0;
  let lastComputedMs = 0;
  let pendingWake = false;

  const planInteractionWake = (fastMs: number): number | null => {
    const t: number = now();
    const prevIdle: number = Math.max(0, t - lastInteractionAt);
    const wasBackedOff: boolean =
      pendingWake || prevIdle >= POLL_INTERACTION_FAST_MS || lastComputedMs > fastMs || consecutiveFails > 0;
    lastInteractionAt = t;
    // 用户主动交互时清掉旧的错误退避计数，确保立刻回到最快档重新尝试
    consecutiveFails = 0;
    lastComputedMs = fastMs;
    if (!wasBackedOff) return null;
    if (lastFetchAt === 0 || t - lastFetchAt >= fastMs) {
      pendingWake = false;
      return 0;
    }
    pendingWake = true;
    return Math.max(1, fastMs - (t - lastFetchAt));
  };

  return {
    planInteractionWake,
    noteInteraction(fastMs: number): boolean {
      return planInteractionWake(fastMs) === 0;
    },
    recordFetchAt(at?: number): void {
      lastFetchAt = at ?? now();
      consecutiveFails = 0;
      pendingWake = false;
    },
    recordFailure(): number {
      consecutiveFails += 1;
      return consecutiveFails;
    },
    resetFailures(): void {
      consecutiveFails = 0;
    },
    getIdleMs(): number {
      return Math.max(0, now() - lastInteractionAt);
    },
    getFails(): number {
      return consecutiveFails;
    },
    interval(opts: Omit<AdaptivePollInput, 'idleMs' | 'consecutiveFails'>): number | false {
      const ms = adaptivePollMs({
        ...opts,
        idleMs: Math.max(0, now() - lastInteractionAt),
        consecutiveFails,
      });
      if (typeof ms === 'number') lastComputedMs = ms;
      return ms;
    },
  };
}
