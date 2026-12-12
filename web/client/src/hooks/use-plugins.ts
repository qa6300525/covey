/**
 * 插件中心数据钩子（独立文件，与 use-settings-data 分开维护）：
 * 仅在 Bridge 声明 plugin_op 时启用；
 * - poll=true（插件设置页 / 停留应用页）：静止 10 秒轮询，有安装/升级/回滚/卸载操作时 2.5 秒轮询；
 * - poll='ambient'（桌面侧栏 / 手机大厅等离开应用页后的常驻入口）：30 秒低频刷新 + 窗口聚焦刷新，切后台 0 QPS；
 * - 服务端回报内存水位降级（X-Covey-Degraded）时自动退避。
 */
import { useQuery } from '@tanstack/react-query';
import type { PluginDetailResponse, PluginIndexResponse } from '@shared/api.interface';
import { fetchPluginDetail, fetchPluginsIndex, getServerDegraded } from '@client/src/api/workbench';
import { applyBadgeOptimisticFloors, badgeOptimisticFloors } from '@client/src/cv/workbenchApps';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { KEEP_MS, quietWhenHidden } from './query-shared';

export const PLUGINS_INDEX_KEY = ['plugins', 'index'] as const;
export const pluginDetailKey = (id: string) => ['plugins', 'item', id] as const;
export const PLUGINS_INDEX_AMBIENT_POLL_MS = 30_000;
export type PluginsIndexPollMode = boolean | 'ambient';

const PLUGINS_INDEX_CACHE_PREFIX = 'covey.plugins.index.v1.';
const PLUGINS_INDEX_CACHE_MAX_CHARS = 256 * 1024;
const PLUGINS_INDEX_WHO_KEY = 'covey.snap.who';

function pluginsCacheKey(): string {
  try {
    const who = (typeof window !== 'undefined' ? window.localStorage.getItem(PLUGINS_INDEX_WHO_KEY) : null) || 'default';
    return `${PLUGINS_INDEX_CACHE_PREFIX}${who.slice(0, 64)}`;
  } catch {
    return `${PLUGINS_INDEX_CACHE_PREFIX}default`;
  }
}

/** 读取本地缓存的插件清单，供直达 /apps/<plugin>/<page> 时立即挂载应用并读取 IndexedDB */
export function readCachedPluginsIndex(): PluginIndexResponse | undefined {
  if (typeof window === 'undefined') return undefined;
  try {
    const raw = window.localStorage.getItem(pluginsCacheKey());
    if (!raw || raw.length > PLUGINS_INDEX_CACHE_MAX_CHARS) return undefined;
    const parsed = JSON.parse(raw) as PluginIndexResponse | null;
    if (parsed && typeof parsed === 'object' && parsed.data && Array.isArray(parsed.data.items)) {
      return parsed;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

let lastCacheKey = '';
let lastSerialized = '';

export function writeCachedPluginsIndex(value: PluginIndexResponse | null): void {
  if (typeof window === 'undefined' || !value || !value.data || !Array.isArray(value.data.items)) return;
  try {
    const key: string = pluginsCacheKey();
    const serialized = JSON.stringify(value);
    if (serialized.length > PLUGINS_INDEX_CACHE_MAX_CHARS) return;
    if (key === lastCacheKey && serialized === lastSerialized) return;
    lastCacheKey = key;
    lastSerialized = serialized;
    window.localStorage.setItem(key, serialized);
  } catch {
    // 隐私模式或配额满时静默忽略
  }
}

export const usePluginsIndex = (enabled = true, poll: PluginsIndexPollMode = true) => {
  const active: boolean = usePaneActive();
  const ambient: boolean = poll === 'ambient';
  return useQuery<PluginIndexResponse | null>({
    queryKey: PLUGINS_INDEX_KEY,
    queryFn: async () => {
      const raw = await fetchPluginsIndex();
      if (!raw) return null;
      const guardedData = applyBadgeOptimisticFloors(raw.data, badgeOptimisticFloors);
      const res: PluginIndexResponse = guardedData === raw.data ? raw : { ...raw, data: guardedData };
      writeCachedPluginsIndex(res);
      return res;
    },
    enabled,
    initialData: () => readCachedPluginsIndex(),
    initialDataUpdatedAt: 0,
    staleTime: poll === true ? 10_000 : ambient ? 20_000 : 60_000,
    refetchOnWindowFocus: poll === true || (ambient && active),
    ...quietWhenHidden(active),
    refetchInterval:
      poll === true
        ? (q): number => {
            const running: boolean = (q.state.data?.data.active_ops ?? []).some((op) => op.state === 'running');
            if (running) return getServerDegraded() === 'ok' ? 2500 : 4000;
            return 10_000;
          }
        : ambient && active
          ? (q): number => {
              const running: boolean = (q.state.data?.data.active_ops ?? []).some((op) => op.state === 'running');
              const deg = getServerDegraded();
              if (running) return deg === 'ok' ? 2500 : 4000;
              if (deg === 'critical') return PLUGINS_INDEX_AMBIENT_POLL_MS * 2;
              if (deg === 'high') return Math.round(PLUGINS_INDEX_AMBIENT_POLL_MS * 1.5);
              return PLUGINS_INDEX_AMBIENT_POLL_MS;
            }
          : false,
    gcTime: KEEP_MS,
    retry: 1,
  });
};

export const usePluginDetail = (id: string | undefined, enabled = true) => {
  const active: boolean = usePaneActive();
  return useQuery<PluginDetailResponse | null>({
    queryKey: pluginDetailKey(id ?? ''),
    queryFn: () => fetchPluginDetail(id ?? ''),
    enabled: enabled && !!id,
    staleTime: 10_000,
    refetchOnWindowFocus: false,
    ...quietWhenHidden(active),
    gcTime: KEEP_MS,
    retry: 1,
  });
};
