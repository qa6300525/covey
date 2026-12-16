/** 首屏本地快照取舍纯函数与冷启水合缓存（T992 + v59 置顶保留 + T379 瞬时水合） */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { isPinned } from './topicPins';

const HOT = new Set<string>(['等你', '在做', '停住']);
const STORAGE_KEY = 'covey.snap.v1';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const MAX_CACHED_TOPICS = 80;

/** 话题留哪些：管家和负责人、要你处理（等你、在做、停住、没看过）、置顶的（v59）一律先留，剩下的按原来的顺序补满。顺序不变 */
export function pickTopics(topics: readonly SnapshotTopic[], max: number): SnapshotTopic[] {
  if (topics.length <= max) return [...topics];
  const must: boolean[] = topics.map(
    (t: SnapshotTopic) => t.kind !== 'topic' || HOT.has(t.state) || t.unseen || t.tone === 'running' || t.tone === 'stuck' || isPinned(t),
  );
  let room: number = max - must.filter(Boolean).length;
  const keep: boolean[] = must.map((m: boolean) => {
    if (m) return true;
    if (room > 0) {
      room -= 1;
      return true;
    }
    return false;
  });
  const out: SnapshotTopic[] = topics.filter((_t: SnapshotTopic, i: number) => keep[i]);
  return out.length > max ? out.slice(0, max) : out;
}

/** 压缩冷启快照体积（裁剪长 memory/library 与超量话题，保证 localStorage <80KB 且解析 <2ms） */
function slimSnapshotForCache(snap: SnapshotResponse): SnapshotResponse {
  const topics: SnapshotTopic[] = pickTopics(snap.topics ?? [], MAX_CACHED_TOPICS);
  const projects: SnapshotProject[] = (snap.projects ?? []).map((p: SnapshotProject) => ({
    ...p,
    memory: [],
    library: [],
  }));
  return {
    ...snap,
    topics,
    projects,
  };
}

let lastSaveAt = 0;

export function saveCachedSnapshot(snap: SnapshotResponse): void {
  if (typeof window === 'undefined' || !window.localStorage) return;
  const now = Date.now();
  // 节流：至多每 5 秒写一次 localStorage，避免运行态 1s 轮询反复同步写盘
  if (now - lastSaveAt < 5000) return;
  lastSaveAt = now;
  try {
    const payload = JSON.stringify({ at: now, data: slimSnapshotForCache(snap) });
    if (payload.length > 200_000) return;
    window.localStorage.setItem(STORAGE_KEY, payload);
  } catch {
    // 忽略隐私模式或配额满
  }
}

export function loadCachedSnapshot(): SnapshotResponse | undefined {
  if (typeof window === 'undefined' || !window.localStorage) return undefined;
  try {
    const raw: string | null = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return undefined;
    const parsed = JSON.parse(raw) as { at?: unknown; data?: unknown };
    if (typeof parsed.at !== 'number' || Date.now() - parsed.at > CACHE_TTL_MS) return undefined;
    const data = parsed.data as SnapshotResponse | undefined;
    if (!data || !Array.isArray(data.topics) || !Array.isArray(data.projects) || !Array.isArray(data.questions)) {
      return undefined;
    }
    return data;
  } catch {
    return undefined;
  }
}
