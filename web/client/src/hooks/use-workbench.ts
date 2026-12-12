/**
 * 网页工作台的数据钩子：按职责分在几个文件里，这里只把它们原样转出（页面照旧从 use-workbench 导入）。
 * 快照与小查询 use-snapshot；话题轮次与大厅 use-turns；预取与暖机 use-prefetch；设置类 use-settings-data；专项详情 use-project；
 * 几处共用的查询键、轮询间隔和小工具 query-shared。
 */
export {
  POLL_MS, SLOW_POLL_MS, SNAPSHOT_KEY, turnsKey, ROOM_KEY, ACTIVITY_ROOM_KEY, roomKey, HOVER_INTENT_MS, newOpId, projectKey,
  type RoomQuerySpec,
} from './query-shared';
export { useMe, useCompactSnap, snapshotFetched, snapshotTier, snapshotTierOf, useSnapshotLive, useSnapshotTier, seedBootMeta, prefetchBootSnapshot, fetchSnapshotMerged, setPollPath, setPollPages, planStaggeredRefetch, FOREGROUND_STAGGER_MS, useSnapshot, useSnapshotOps, useTopicByNumber, useSearchResult, useStats, useUsage, useUsageDetail, useUsageReport, useReport } from './use-snapshot';
export type { SnapshotTier } from './use-snapshot';
export { afterOf, keepCursor, fetchMerged, useTurns, loadOlderTurns, useRoomTurns, loadOlderRoom, isRoomFetched, panePollInterval, UNFOCUSED_POLL_MS } from './use-turns';
export type { OlderLoadStatus } from './use-turns';
export { topicOfPath, prefetchTurns, hoverPrefetch, useWarmup, abortPrefetch, WARM_STALE_MS } from './use-prefetch';
export { SETTINGS_KEY, useSettings, TIDY_KEY, LEDGER_KEY, MEMORY_KEY, useTidy, useLedger, useMemory, MEMORY_INDEX_KEY, useMemoryIndex, useMemoryMode, useMemoryKey, UPGRADE_KEY, useUpgrade, QUOTA_KEY, useQuota, SCHEDULES_KEY, useSchedules, HOME_FILES_KEY, useMemoryKeys, useWebOps, useWebContract } from './use-settings-data';
export { ME_KEY, PEER_SETTINGS_KEY, usePeers, usePeerSettings } from './use-peer-data';
export type { MemoryMode } from './use-settings-data';
export { useProjectDetail, withDetail, useProjectFull, hoverProject } from './use-project';
