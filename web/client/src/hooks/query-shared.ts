
import type { RoomRoleFilter, RoomScopeKind } from '@shared/api.interface';

/**
 * 所有列表来自同一份快照，每 1 秒取一次：带 ?since= 只取变过的话题（数据约定 v38，见 data/snapshotMerge.ts），整份只在要校准时取
 * （第一次、增量断档、断线或离线满 10 分钟、在后台待满 10 分钟切回来，另有 30 分钟的长兜底：data/snapshotMerge.ts planSnapshot）；
 * 标签页在后台时 react-query 的定时取数本来就停（refetchIntervalInBackground 默认关），切回前台马上取一次增量（watchPage）；
 * 静置（没有在跑的任务、30 秒没碰页面）放慢到 3 秒一次，取失败按次数退避（pollMs）。
 * 旧服务端不认 since，每次都是整份（和以前一样，只是更勤了，所以旧服务端上 1 秒一份整份：699 个话题约 1 MB，库里约 76 毫秒——
 * 要退回去把 POLL_MS 改回 2000）。
 * 话题的轮次在有任务在跑（有人在等它出结果）时也是 1 秒，其余 2 秒；大厅 2 秒。发过操作的话题另由 cv/sendOp.ts 的跟踪器勤取几秒。
 */
export const POLL_MS = 1000;

/** 话题、大厅在不忙时的轮询间隔 */
export const SLOW_POLL_MS = 2000;

export const KEEP_MS = 30 * 60 * 1000;

export const SNAPSHOT_KEY = ['snapshot'] as const;

export const turnsKey = (key: string): readonly unknown[] => ['turns', key];

/** 保活池里藏着的页（lib/keepAlive.tsx）：查询照常在别处用，这一页不收通知、不重画 */
export const quietWhenHidden = (live: boolean): { notifyOnChangeProps?: [] } => (live ? {} : { notifyOnChangeProps: [] });

export const ROOM_KEY = ['room'] as const;

export interface RoomQuerySpec {
  scope?: RoomScopeKind;
  project?: string | null;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

/**
 * 三路分房查询键（v83）：
 * - 专项负责人（lead）：['room', 'project', project]
 * - 纯管家（butler）：['room', 'butler']
 * - 全部动态（activity）：['room', 'activity', role, unreadOnly ? 'unread' : 'all']
 * 键均以 ROOM_KEY 开头，按 ROOM_KEY 刷新、作废、停取时统一覆盖全部房间缓存。
 */
export function roomKey(spec?: string | null | RoomQuerySpec): readonly unknown[] {
  if (typeof spec === 'string') {
    return spec ? [...ROOM_KEY, 'project', spec] : [...ROOM_KEY, 'butler'];
  }
  if (!spec) return [...ROOM_KEY, 'butler'];
  const scope: RoomScopeKind = spec.scope ?? (spec.project ? 'lead' : 'butler');
  if (scope === 'lead' && spec.project) return [...ROOM_KEY, 'project', spec.project];
  if (scope === 'activity') {
    const role: RoomRoleFilter = spec.role ?? 'all';
    return [...ROOM_KEY, 'activity', role, spec.unreadOnly ? 'unread' : 'all'];
  }
  return [...ROOM_KEY, 'butler'];
}

/** 全部动态各筛选变体的公共缓存前缀（供快照失效与水位更新） */
export const ACTIVITY_ROOM_KEY = [...ROOM_KEY, 'activity'] as const;

/** 悬停预取的意图延迟：鼠标停 120 毫秒才算想点（划过侧栏不发一串请求）；触屏不预取（滑动列表时手指一按就发 200 轮请求，T1073 实测） */
export const HOVER_INTENT_MS = 120;

export const touchOnly = (): boolean => typeof window !== 'undefined' && !!window.matchMedia?.('(hover: none)').matches;

export function newOpId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/**
 * 专项详情（T1081 二期，配 compact=1）：快照里专项的 memory、library 不再下发，进专项页（和悬停专项链接 120 毫秒）时取
 * /api/projects/:key 补上。快照不是精简版（旧服务端）时不取，照旧用快照里的
 */
export const projectKey = (key: string): readonly unknown[] => ['project', key];
