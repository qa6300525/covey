/* 过程流（ProcessTimeline）里工具调用的展开状态：一组工具调用默认收起，在跑的、已结束的一轮都一样，只有主人点开的才展开。
 * 状态按步骤记、放在 ProcessTimeline 里，不放在每一组自己身上：快照刷新时组的键会变（live_events 只推最近 32 条、下标跟着挪，
 * steps 只推最近 80 步，晚到的模型回复会把一组拆成两组），组一重挂，放在它身上的状态就回到默认，主人点开的会被收回去。
 * W50 UI-B5 补充：完成轮（仅 turn.status === 'completed'）在结束后 AUTO_FOLD_MS（2.6s）自动收折已展开过程，
 * 手动停止（stopped）或报错（failed）的轮一律保持展开不自动折叠。 */
import type { StepView } from '@shared/api.interface';

/** 完成轮自动折叠延迟（ms）：2.6 秒给用户看清最后一步再收折 */
export const AUTO_FOLD_MS = 2600;

/** 一步的键：Covey 推的步骤 id；旧数据没有 id 的按它在组里的位置和开始时刻 */
export const stepKey = (s: StepView, idx: number): string => s.id || `${idx}-${s.started_at}`;

const keysOf = (tools: readonly StepView[]): string[] => tools.map(stepKey);

/** 这一组是不是展开的：主人点开时记下了组里的每一步，还有一步记着就算展开（后来的新步骤、被拆开的两半都跟着展开） */
export const batchOpen = (opened: ReadonlySet<string>, tools: readonly StepView[]): boolean =>
  keysOf(tools).some((k: string) => opened.has(k));

/** 点一下一组的标题：收起的展开（组里的步都记上），展开的收起（组里的步都划掉） */
export function toggleBatch(opened: ReadonlySet<string>, tools: readonly StepView[]): Set<string> {
  const next: Set<string> = new Set(opened);
  const was: boolean = batchOpen(opened, tools);
  for (const k of keysOf(tools)) {
    if (was) next.delete(k);
    else next.add(k);
  }
  return next;
}

/** 这一组里点开看详情的那一步的键，没有就是 '' */
export const pickedIn = (picked: ReadonlySet<string>, tools: readonly StepView[]): string =>
  keysOf(tools).find((k: string) => picked.has(k)) ?? '';

/** 点一下一步：一组里同时只开一步的详情，点开着的那一步就是收起 */
export function togglePick(picked: ReadonlySet<string>, tools: readonly StepView[], key: string): Set<string> {
  const next: Set<string> = new Set(picked);
  const was: boolean = picked.has(key);
  for (const k of keysOf(tools)) next.delete(k);
  if (!was) next.add(key);
  return next;
}

/** 严格护栏：仅正常完成轮（'done' / 'completed'）允许 2.6s 自动折叠；手动停止/报错/中断/运行中一律不自动折叠 */
export function isAutoFoldEligibleStatus(status: string | undefined): boolean {
  return status === 'done' || status === 'completed';
}

export interface AutoFoldCheck {
  prevLive: boolean;
  live: boolean;
  status?: string;
  hasOpenContent: boolean;
  userLocked?: boolean;
  hasFailedStep?: boolean;
  reducedMotion?: boolean;
}

/** 判定本轮结束时是否安排 2.6s 自动折叠：仅当运行态切到 completed、有已展开内容、无失败步骤且未被用户手动锁定时触发 */
export function shouldScheduleAutoFold(opts: AutoFoldCheck): boolean {
  if (!opts.prevLive || opts.live) return false;
  if (!isAutoFoldEligibleStatus(opts.status)) return false;
  if (!opts.hasOpenContent) return false;
  if (opts.userLocked || opts.hasFailedStep || opts.reducedMotion) return false;
  return true;
}
