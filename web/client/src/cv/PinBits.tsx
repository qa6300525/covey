/** 置顶（v59）的按钮和发操作：侧栏话题行露出的图钉、话题页页头的图钉都走这里（topicPins.ts 是纯函数）。
 *  点了先记下“点的结果”（PinIntent），侧栏和页头按它马上画；再发 topic_pin（数据机话题自动按 peerUrlForTopic 路由到对应机器）：
 *  没办成就去掉记下的、退回原样并说原因。取消置顶给 5 秒「撤销」，撤销带回原来的置顶时间，回到原来的位置。 */
import React, { useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { Pin } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { peerUrlForTopic } from '@client/src/api/peer';
import { SNAPSHOT_KEY, newOpId, useAllPeerSettings, useSettings, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { sendOp } from './sendOp';
import { holdStill } from './flip';
import { canDo } from './v34';
import { INTENT_MS, PIN_LIMIT, canPinTopic, isPinned, pinnedTopics, withPinIntents, type PinIntent } from '@client/src/data/topicPins';
import { isPinnedProject, withProjectLaneIntents, withProjectPinIntents, type ProjectLaneIntent, type ProjectPinIntent } from './projectData';
export { canPinTopic };

const UNDO_MS = 5000;
const STILL_MS = 1500;
const PINNED_MS = 3000;
const FULL = `最多置顶 ${PIN_LIMIT} 个话题，先取消一个`;

/** 点的那一行留在鼠标底下：量下它在屏幕上的位置，等置顶区多一行或少一行画好以后，侧栏按它挪了多少滚回去 */
function keepInPlace(row: Element | null): () => void {
  const box: HTMLElement | null = row ? (row.closest('.side-scroll') as HTMLElement | null) : null;
  if (!row || !box) return () => undefined;
  const top: number = row.getBoundingClientRect().top;
  return () => {
    window.requestAnimationFrame(() => {
      if (!row.isConnected) return;
      const moved: number = row.getBoundingClientRect().top - top;
      if (Math.abs(moved) >= 1) box.scrollTop += moved;
    });
  };
}

let intents: ReadonlyMap<string, PinIntent> = new Map();
const listeners = new Set<() => void>();
function putIntent(key: string, v: PinIntent | null): void {
  const next = new Map(intents);
  if (v) next.set(key, v);
  else next.delete(key);
  intents = next;
  listeners.forEach((l: () => void) => l());
}

/** 还作数的点击（侧栏、页头叠到快照上画） */
export const usePinIntents = (): ReadonlyMap<string, PinIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => intents,
  );

/** 这个话题所属的机器能不能置顶（Bridge 认 topic_pin，v59）；不传 topicKey 时只要本机或任一数据机支持即为真 */
export function useCanPin(topicKey?: string | null): boolean {
  const targeted = useSettingsForTopic(topicKey);
  const localOps: readonly string[] | undefined = useSettings().data?.data?.ops;
  const allPeerSettings = useAllPeerSettings().data;
  if (topicKey) return canDo(targeted.data?.data?.ops, 'topic_pin');
  if (canDo(localOps, 'topic_pin')) return true;
  return Object.values(allPeerSettings ?? {}).some((s) => canDo(s?.data?.ops, 'topic_pin'));
}

/** 话题现在算不算置顶：先看还作数的点击，再看快照 */
export function pinnedNow(t: SnapshotTopic, now: ReadonlyMap<string, PinIntent> = intents): boolean {
  return isPinned(withPinIntents([t], now, Date.now())[0]);
}

function pinOp(qc: QueryClient, t: SnapshotTopic, pinned: boolean, at?: number, row: Element | null = null): void {
  const cached: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  if (pinned && cached && pinnedTopics(withPinIntents(cached.topics, intents, Date.now())).length >= PIN_LIMIT) {
    toast.error(FULL);
    return;
  }
  const was: number | undefined = withPinIntents([t], intents, Date.now())[0].pinned_at;
  const mark: PinIntent = { pinned, at: at ?? Date.now() / 1000, t: Date.now() };
  holdStill(STILL_MS);
  const keep = keepInPlace(row);
  putIntent(t.key, mark);
  keep();
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  if (!pinned && typeof was === 'number') {
    toast.message(`已取消置顶：${name}`, { action: { label: '撤销', onClick: () => pinOp(qc, t, true, was) }, duration: UNDO_MS });
  } else if (pinned && at === undefined) {
    toast.success(`已置顶：${name}`, { description: '在侧栏最上面的「置顶」里', duration: PINNED_MS });
  }
  const payload: Record<string, unknown> = pinned ? (at === undefined ? { pinned } : { pinned, at }) : { pinned };
  const peerUrl: string | undefined = peerUrlForTopic(t.key) ?? (t.node ? `node:${t.node}` : undefined);
  void sendOp({ op_id: newOpId(), kind: 'topic_pin', topic_key: t.key, payload }, qc, undefined, undefined, INTENT_MS, peerUrl).then((r) => {
    if (r.phase === 'done') return;
    if (intents.get(t.key) === mark) putIntent(t.key, null);
    if (r.phase === 'timeout') toast.message('置顶还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || (pinned ? '没置顶成' : '没取消成'));
  });
}

/** 置顶、取消置顶一个话题（先按点的画，再发 topic_pin）；row 是点的那一行（侧栏里），它留在鼠标底下 */
export function usePinTopic(): (t: SnapshotTopic, pinned: boolean, row?: Element | null) => void {
  const qc: QueryClient = useQueryClient();
  return (t: SnapshotTopic, pinned: boolean, row: Element | null = null) => pinOp(qc, t, pinned, undefined, row);
}

/** 图钉按钮（开关）：已置顶是强调色的实心图钉，没置顶是空心的；label：页头那种带字的，写“已置顶”或“置顶” */
export const PinButton: React.FC<{ t: SnapshotTopic; className?: string; label?: boolean }> = ({ t, className, label }) => {
  usePinIntents();
  const pin = usePinTopic();
  const on: boolean = pinnedNow(t);
  return (
    <button
      type="button"
      className={`${className ?? ''}${on ? ' on' : ''}`}
      aria-pressed={on}
      aria-label="置顶"
      title={on ? '已置顶，点一下取消' : '置顶到侧栏最上面'}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        pin(t, !on, (e.currentTarget as Element).closest('.a-tpw'));
      }}
    >
      <Pin aria-hidden="true" className={on ? 'pin-on' : undefined} />
      {label ? <span>{on ? '已置顶' : '置顶'}</span> : null}
    </button>
  );
};

/* ---- 专项置顶（project_pin）：置顶专项固定排在最前，且不会被自动放到“更早的专项”或自动收起 ---- */

let projectIntents: ReadonlyMap<string, ProjectPinIntent> = new Map();
const projectListeners = new Set<() => void>();
function putProjectIntent(key: string, v: ProjectPinIntent | null): void {
  const next = new Map(projectIntents);
  if (v) next.set(key, v);
  else next.delete(key);
  projectIntents = next;
  projectListeners.forEach((l: () => void) => l());
}

/** 还作数的专项置顶点击（侧栏、专项一览、专项页、看板叠到快照上画） */
export const useProjectPinIntents = (): ReadonlyMap<string, ProjectPinIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      projectListeners.add(cb);
      return () => projectListeners.delete(cb);
    },
    () => projectIntents,
  );

/** Covey 是否支持专项置顶（settings.ops 里有 project_pin） */
export function useCanPinProject(): boolean {
  const localOps: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(localOps, 'project_pin');
}

/** 专项现在算不算置顶：先看还作数的点击，再看快照 */
export function pinnedProjectNow(p: SnapshotProject, now: ReadonlyMap<string, ProjectPinIntent> = projectIntents): boolean {
  return isPinnedProject(withProjectPinIntents([p], now, Date.now())[0]);
}

function pinProjectOp(qc: QueryClient, p: SnapshotProject, pinned: boolean, at?: number, row: Element | null = null): void {
  const was: number | undefined = withProjectPinIntents([p], projectIntents, Date.now())[0].pinned_at;
  const mark: ProjectPinIntent = { pinned, at: at ?? Date.now() / 1000, t: Date.now() };
  holdStill(STILL_MS);
  const keep = keepInPlace(row);
  putProjectIntent(p.key, mark);
  keep();
  if (!pinned && typeof was === 'number') {
    toast.message(`已取消置顶专项：${p.title}`, { action: { label: '撤销', onClick: () => pinProjectOp(qc, p, true, was) }, duration: UNDO_MS });
  } else if (pinned && at === undefined) {
    toast.success(`已置顶专项：${p.title}`, { description: '固定在专项顶部，不会自动移入「更早的专项」', duration: PINNED_MS });
  }
  const payload: Record<string, unknown> = pinned ? (at === undefined ? { pinned } : { pinned, at }) : { pinned };
  void sendOp({ op_id: newOpId(), kind: 'project_pin', project_key: p.key, payload }, qc, undefined, undefined, INTENT_MS).then((r) => {
    if (r.phase === 'done') return;
    if (projectIntents.get(p.key) === mark) putProjectIntent(p.key, null);
    if (r.phase === 'timeout') toast.message('置顶还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || (pinned ? '没置顶成' : '没取消成'));
  });
}

/** 置顶、取消置顶一个专项（先按点的画，再发 project_pin） */
export function usePinProject(): (p: SnapshotProject, pinned: boolean, row?: Element | null) => void {
  const qc: QueryClient = useQueryClient();
  return (p: SnapshotProject, pinned: boolean, row: Element | null = null) => pinProjectOp(qc, p, pinned, undefined, row);
}

/** 专项图钉按钮（开关）：已置顶是强调色实心图钉，未置顶是空心；label：页头带文字 */
export const ProjectPinButton: React.FC<{ p: SnapshotProject; className?: string; label?: boolean }> = ({ p, className, label }) => {
  useProjectPinIntents();
  const pin = usePinProject();
  const on: boolean = pinnedProjectNow(p);
  return (
    <button
      type="button"
      className={`${className ?? ''}${on ? ' on' : ''}`}
      aria-pressed={on}
      aria-label={on ? `取消置顶专项 ${p.title}` : `置顶专项 ${p.title}`}
      title={on ? '已置顶（不会自动移入更早的专项），点一下取消' : '置顶专项：固定在顶部，不自动移入更早的专项'}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        pin(p, !on, (e.currentTarget as Element).closest('.a-grph'));
      }}
    >
      <Pin aria-hidden="true" className={on ? 'pin-on' : undefined} />
      {label ? <span>{on ? '已置顶' : '置顶'}</span> : null}
    </button>
  );
};

/* ---- 专项主线/副线（project_lane）：支持乐观切换，点击后立即可在主线/副线分组间移动 ---- */

let projectLaneIntents: ReadonlyMap<string, ProjectLaneIntent> = new Map();
const projectLaneListeners = new Set<() => void>();
function putProjectLaneIntent(key: string, v: ProjectLaneIntent | null): void {
  const next = new Map(projectLaneIntents);
  if (v) next.set(key, v);
  else next.delete(key);
  projectLaneIntents = next;
  projectLaneListeners.forEach((l: () => void) => l());
}

/** 还作数的主线/副线切换点击（侧栏、专项一览、专项页叠到快照上画） */
export const useProjectLaneIntents = (): ReadonlyMap<string, ProjectLaneIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      projectLaneListeners.add(cb);
      return () => projectLaneListeners.delete(cb);
    },
    () => projectLaneIntents,
  );

/** 专项当前赛道：先看还作数的点击，再看快照 */
export function projectLaneNow(p: SnapshotProject, now: ReadonlyMap<string, ProjectLaneIntent> = projectLaneIntents): 'main' | 'side' {
  return withProjectLaneIntents([p], now, Date.now())[0].lane === 'main' ? 'main' : 'side';
}

/** 批量过期沿用单项操作，每个专项独立确认。 */
export const ProjectExpiry: React.FC<{ items: SnapshotProject[]; batch?: boolean; side?: boolean }> = ({ items, batch, side }) => {
  const qc = useQueryClient();
  const ops = useSettings().data?.data?.ops;
  const [busy, setBusy] = React.useState(false);
  if (!canDo(ops, 'project_expire')) return null;
  const expired = !items[0]?.expired;
  const label = expired ? '过期' : '恢复';
  return (
    <button type="button" className={side ? 'a-laneb' : 'pl-laneb'} disabled={busy || !items.length}
      title={expired ? '标记为过期，不停止任务或关闭待答' : '恢复专项'}
      onClick={async (e) => {
        e.preventDefault();
        e.stopPropagation();
        setBusy(true);
        const results = await Promise.all(items.map((p) =>
          sendOp({ op_id: newOpId(), kind: 'project_expire', project_key: p.key, payload: { expired } }, qc)));
        setBusy(false);
        const pending = items.filter((_, i) => results[i].phase !== 'done');
        if (pending.length) toast.error('未确认成功：' + pending.map((p) => p.title).join('、'));
        else toast.success(expired ? '专项已标记为过期' : '专项已恢复');
      }}>
      {batch ? `过期所选（${items.length}）` : label}
    </button>
  );
};

/** 后端是否支持切换专项主线/副线（project_lane） */
export function useCanSwitchProjectLane(): boolean {
  const localOps: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(localOps, 'project_lane');
}

/** 主线/副线切换按钮：展示当前赛道，点击一键切换 main / side（compact 时在侧栏显示“主”/“副”） */
export const ProjectLaneButton: React.FC<{ p: SnapshotProject; className?: string; compact?: boolean }> = ({ p, className, compact }) => {
  useProjectLaneIntents();
  const qc: QueryClient = useQueryClient();
  const canSwitch: boolean = useCanSwitchProjectLane();
  const [busy, setBusy] = React.useState(false);
  const current: 'main' | 'side' = projectLaneNow(p);
  const isMain: boolean = current === 'main';
  const next: 'main' | 'side' = isMain ? 'side' : 'main';
  return (
    <button
      type="button"
      className={`${className ?? ''}${isMain ? ' on' : ''}`}
      disabled={!canSwitch || busy}
      aria-pressed={isMain}
      aria-label={`切换专项 ${p.title} 为${isMain ? '副线' : '主线'}`}
      title={isMain ? '当前主线（静默时段照常提醒），点击切换为副线' : '当前副线（静默时段免打扰），点击切换为主线'}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        if (!canSwitch || busy) return;
        const mark: ProjectLaneIntent = { lane: next, t: Date.now() };
        holdStill(STILL_MS);
        putProjectLaneIntent(p.key, mark);
        setBusy(true);
        toast.success(next === 'main' ? `已设为主线：${p.title}` : `已设为副线：${p.title}`, { duration: PINNED_MS });
        void sendOp({ op_id: newOpId(), kind: 'project_lane', project_key: p.key, payload: { lane: next } }, qc, undefined, undefined, INTENT_MS).then((r) => {
          setBusy(false);
          if (r.phase === 'done') return;
          if (projectLaneIntents.get(p.key) === mark) putProjectLaneIntent(p.key, null);
          if (r.phase === 'timeout') toast.message('主线/副线切换还在发件箱里，Covey 收到后会改');
          else toast.error(r.message || '主线/副线切换失败');
        });
      }}
    >
      <span>{compact ? (isMain ? '主' : '副') : (isMain ? '主线' : '副线')}</span>
    </button>
  );
};
