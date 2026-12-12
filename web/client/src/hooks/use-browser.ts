/**
 * 网页签数据与细粒度外部订阅 store：
 * - 轮询 GET /api/browser，按网页签是否打开与连接档位自动调整节奏；
 * - 合并直连实时通道推送的本地覆盖态（四态、网址、标题、连接档位），秒级同步到标签栏与侧栏小地球；
 * - 对侧栏 TopicRow 提供按 topicKey 订阅的原始字符串签名，零击穿 React.memo。
 */
import { useEffect, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { BrowserControl, BrowserData, BrowserRequest, BrowserResponse, BrowserSession } from '@shared/api.interface';
import { fetchBrowser } from '@client/src/api/workbench';
import { BROWSER_KEY, browserPollIntervalMs, isBrowserSupported, type BrowserConnTier } from '@client/src/cv/browserModel';
import { KEEP_MS } from './query-shared';
import { useWebContract, useWebOps } from './use-settings-data';

export { BROWSER_KEY };

export interface BrowserLiveOverride {
  control?: BrowserControl;
  drive?: BrowserSession['drive'];
  url?: string;
  title?: string;
  requests?: BrowserRequest[];
  request?: BrowserRequest | null;
  warned?: boolean;
  returnsIn?: number | null;
  connTier?: BrowserConnTier;
}

interface ActiveViewerEntry {
  connTier: BrowserConnTier;
  hasSession: boolean;
}

let cachedData: BrowserData | null = null;
const liveOverrides = new Map<string, BrowserLiveOverride>();
const activeViewers = new Map<string, ActiveViewerEntry>();
const storeListeners = new Set<() => void>();

function requestsSig(list?: readonly BrowserRequest[]): string {
  if (!list || list.length === 0) return '';
  return list.map((r: BrowserRequest) => `${r.id}\u001f${r.kind}\u001f${r.reason}`).join('\u001e');
}

function emitBrowserStore(): void {
  storeListeners.forEach((fn: () => void) => fn());
}

const subscribeBrowserStore = (cb: () => void): (() => void) => {
  storeListeners.add(cb);
  return () => storeListeners.delete(cb);
};

export function setBrowserSnapshotData(next: BrowserData | null): void {
  if (cachedData === next) return;
  cachedData = next;
  emitBrowserStore();
}

export function setBrowserLiveOverride(topicKey: string, patch: BrowserLiveOverride): void {
  if (!topicKey) return;
  const prev = liveOverrides.get(topicKey);
  const merged: BrowserLiveOverride = { ...(prev ?? {}), ...patch };
  if (
    prev
    && prev.control === merged.control
    && prev.drive === merged.drive
    && prev.url === merged.url
    && prev.title === merged.title
    && prev.connTier === merged.connTier
    && prev.warned === merged.warned
    && prev.returnsIn === merged.returnsIn
    && prev.request?.id === merged.request?.id
    && prev.request?.reason === merged.request?.reason
    && requestsSig(prev.requests) === requestsSig(merged.requests)
  ) {
    return;
  }
  liveOverrides.set(topicKey, merged);
  emitBrowserStore();
}

export function clearBrowserLiveOverride(topicKey: string): void {
  if (!topicKey || !liveOverrides.has(topicKey)) return;
  liveOverrides.delete(topicKey);
  emitBrowserStore();
}

/** 网页签组件挂载时登记当前视图、会话就绪态与连接档位，用于动态提频或降频 /api/browser 轮询 */
export function registerBrowserViewer(
  viewerId: string,
  connTier: BrowserConnTier,
  hasSession = true,
): () => void {
  activeViewers.set(viewerId, { connTier, hasSession });
  emitBrowserStore();
  return () => {
    if (activeViewers.delete(viewerId)) emitBrowserStore();
  };
}

export function updateBrowserViewerTier(
  viewerId: string,
  connTier: BrowserConnTier,
  hasSession = true,
): void {
  const cur = activeViewers.get(viewerId);
  if (cur && cur.connTier === connTier && cur.hasSession === hasSession) return;
  activeViewers.set(viewerId, { connTier, hasSession });
  emitBrowserStore();
}

/** 供 Shell 使用：仅订阅当前有网页会话的话题 key 列表签名（未拉取返回 null；缩略帧刷新不会触发重画） */
export function useBrowserTopicKeysSig(): string | null {
  return useSyncExternalStore(
    subscribeBrowserStore,
    () => {
      if (!cachedData) return null;
      return cachedData.sessions
        .map((s: BrowserSession) => s.topic_key)
        .filter(Boolean)
        .sort()
        .join('\u001e');
    },
    () => null,
  );
}

/** 供 PaneTabBar 使用：标记 /api/browser 是否已有在线快照（有快照而某签失联时清除残留的接手/操作态色） */
export function useBrowserSnapshotLoaded(): boolean {
  return useSyncExternalStore(
    subscribeBrowserStore,
    () => cachedData !== null,
    () => false,
  );
}

export function getMergedBrowserSession(topicKey: string): (BrowserSession & { connTier?: BrowserConnTier }) | null {
  if (!topicKey) return null;
  const base: BrowserSession | undefined = cachedData?.sessions.find((s: BrowserSession) => s.topic_key === topicKey);
  const ov: BrowserLiveOverride | undefined = liveOverrides.get(topicKey);
  if (!base) return null;
  if (!ov) return base;
  return {
    ...base,
    ...(ov.control ? { control: ov.control } : {}),
    ...(ov.drive ? { drive: ov.drive } : {}),
    ...(ov.url ? { url: ov.url } : {}),
    ...(ov.title ? { title: ov.title } : {}),
    ...(ov.requests !== undefined ? { requests: ov.requests } : {}),
    ...(ov.request !== undefined ? { request: ov.request } : {}),
    ...(ov.warned !== undefined ? { warned: ov.warned } : {}),
    ...(ov.returnsIn !== undefined ? { returns_in: ov.returnsIn } : {}),
    ...(ov.connTier ? { connTier: ov.connTier } : {}),
  };
}

/** 供侧栏 TopicRow 使用：仅订阅单个话题的小地球四态（返回原始字符串，零重绘击穿） */
export function useBrowserTopicControl(topicKey: string): BrowserControl | null {
  const raw: string = useSyncExternalStore(
    subscribeBrowserStore,
    () => {
      const s = getMergedBrowserSession(topicKey);
      return s ? s.control : '';
    },
    () => '',
  );
  return raw ? (raw as BrowserControl) : null;
}

/** 供 TopicPage 使用：按 topicKey 订阅单个话题网页签的四态与请求原因（无活跃会话时返回 null，零冗余重绘） */
export function useBrowserTopicSession(topicKey: string): {
  control: BrowserControl;
  requestKind: BrowserRequest['kind'] | null;
  requestReason: string;
  title: string;
  url: string;
} | null {
  const sig: string = useSyncExternalStore(
    subscribeBrowserStore,
    () => {
      const s = getMergedBrowserSession(topicKey);
      if (!s) return '';
      return `${s.control}\u001f${s.request?.kind ?? ''}\u001f${s.request?.reason ?? ''}\u001f${s.title}\u001f${s.url}`;
    },
    () => '',
  );
  if (!sig) return null;
  const [control, reqKind, reqReason, title, url] = sig.split('\u001f');
  return {
    control: (control as BrowserControl) || 'watching',
    requestKind: reqKind === 'confirm' || reqKind === 'handoff' ? reqKind : null,
    requestReason: reqReason || '',
    title: title || '',
    url: url || '',
  };
}

/** 供 PaneTabBar 使用：批量订阅本分组内网页签的展示元信息（无网页签时签名恒为空串，零重绘） */
export function useBrowserTabHeaders(topicKeys: readonly string[]): Map<string, {
  title: string;
  url: string;
  control: BrowserControl;
  connTier: BrowserConnTier;
}> {
  const keysSig: string = topicKeys.join('\u001e');
  const sig: string = useSyncExternalStore(
    subscribeBrowserStore,
    () => {
      if (!keysSig) return '';
      const keys: string[] = keysSig.split('\u001e');
      const parts: string[] = [];
      for (const k of keys) {
        const s = getMergedBrowserSession(k);
        if (!s) continue;
        const tier: BrowserConnTier = s.connTier ?? (s.viewers > 0 ? 'live' : 'progress');
        parts.push(`${k}\u001f${s.control}\u001f${tier}\u001f${s.title}\u001f${s.url}`);
      }
      return parts.join('\u001d');
    },
    () => '',
  );
  const map = new Map<string, { title: string; url: string; control: BrowserControl; connTier: BrowserConnTier }>();
  if (!sig) return map;
  for (const row of sig.split('\u001d')) {
    const [k, control, tier, title, url] = row.split('\u001f');
    if (!k) continue;
    map.set(k, {
      control: (control as BrowserControl) || 'watching',
      connTier: (tier as BrowserConnTier) || 'progress',
      title: title || '',
      url: url || '',
    });
  }
  return map;
}

/** 供 PaneTabBar 使用：仅订阅单个网页签标签头的标题、四态与连接档位 */
export function useBrowserTabHeaderMeta(topicKey: string): {
  active: boolean;
  title: string;
  url: string;
  control: BrowserControl;
  connTier: BrowserConnTier;
} {
  const sig: string = useSyncExternalStore(
    subscribeBrowserStore,
    () => {
      const s = getMergedBrowserSession(topicKey);
      if (!s) return '';
      const tier: BrowserConnTier = s.connTier ?? (s.viewers > 0 ? 'live' : 'progress');
      return `${s.control}\u001f${tier}\u001f${s.title}\u001f${s.url}`;
    },
    () => '',
  );
  if (!sig) return { active: false, title: '', url: '', control: 'watching', connTier: 'progress' };
  const [control, tier, title, url] = sig.split('\u001f');
  return {
    active: true,
    control: (control as BrowserControl) || 'watching',
    connTier: (tier as BrowserConnTier) || 'progress',
    title: title || '',
    url: url || '',
  };
}

/** 读取全局 GET /api/browser（Shell 与 BrowserTabPage 共享同一 React Query 缓存） */
export function useBrowser(forceEnable = false) {
  const ops = useWebOps();
  const contract = useWebContract();
  const enabled: boolean = forceEnable || isBrowserSupported(ops, contract);
  const query = useQuery<BrowserResponse | null>({
    queryKey: BROWSER_KEY,
    queryFn: fetchBrowser,
    enabled,
    staleTime: 1500,
    gcTime: KEEP_MS,
    refetchOnWindowFocus: false,
    refetchIntervalInBackground: false,
    refetchInterval: (q): number => {
      const viewers: ActiveViewerEntry[] = [...activeViewers.values()];
      const hasOpen: boolean = viewers.length > 0;
      const openTabHasSession: boolean = viewers.some((v) => v.hasSession);
      const usingProgress: boolean = viewers.some((v) => v.hasSession && v.connTier !== 'live');
      return browserPollIntervalMs({
        hasOpenBrowserTab: hasOpen,
        openTabUsingProgress: usingProgress,
        openTabHasSession,
        data: q.state.data?.data ?? null,
      });
    },
  });

  const data: BrowserData | null = query.data?.data ?? null;
  useEffect(() => {
    setBrowserSnapshotData(data);
  }, [data]);

  return query;
}
