/* 同步时刻单独放（T1081 syncMetaStore）：快照响应里的 synced_at 每推一批就变，以前留在快照缓存里，快照顶层对象跟着每次换新，
 * 所有用快照的组件（含每段 Markdown）跟着重画。现在取快照时剥出来放这里，只有看它的“同步点”“已同步”订阅。 */
import { create } from 'zustand';

interface SyncMeta {
  /** 服务端最后一次收到 Covey 推送的时刻（ISO 串）；还没同步过是 null */
  syncedAt: string | null;
}

const useSyncMetaStore = create<SyncMeta>(() => ({ syncedAt: null }));

/** 记下这次响应的同步时刻：没带（undefined，比如 unchanged 的短回执）不动，一样也不动 */
export function setSyncedAt(v: string | null | undefined): void {
  if (v === undefined) return;
  if (useSyncMetaStore.getState().syncedAt !== v) useSyncMetaStore.setState({ syncedAt: v });
}

export const getSyncedAt = (): string | null => useSyncMetaStore.getState().syncedAt;

/** 最后同步时刻（只有它变了才重画） */
export const useSyncedAt = (): string | null => useSyncMetaStore((s: SyncMeta) => s.syncedAt);
