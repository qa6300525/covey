/**
 * 资源额度监控的数据计算、默认字段目录与偏好同步（供全局悬浮球 QuotaOrb 与用量页 UsagePage 共用）。
 * 零外部运行时依赖，可直接由 Node 单测加载。
 */
import type { ResourceQuota, ResourceQuotaCatalogItem, ResourceQuotaField } from '@shared/api.interface';

function readLocal(k: string, d: string): string {
  try {
    return typeof localStorage !== 'undefined' ? (localStorage.getItem(`cv.${k}`) ?? d) : d;
  } catch {
    return d;
  }
}

function writeLocal(k: string, v: string): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(`cv.${k}`, v);
  } catch {
    // ignore private mode / SSR
  }
}

export const QUOTA_HIDDEN_KEY = 'usage.quota.hidden';
export const QUOTA_ORDER_KEY = 'usage.quota.order';
export const QUOTA_ORB_POS_KEY = 'usage.quota.orb_pos';

export const DEFAULT_QUOTA_ORDER: readonly string[] = [
  'antigravity',
  'claude',
  'codex',
  'llmbox',
  'claude_ny',
  'claude_share',
];

const ACCENT_BY_ID: Readonly<Record<string, string>> = {
  antigravity: '#3b6df6',
  claude: '#c96442',
  claude_ny: '#d97757',
  claude_share: '#c96442',
  codex: '#10a37f',
  llmbox: '#2f54eb',
};

const WINDOW_LABELS: Readonly<Record<string, string>> = {
  'Daily Limits': '每日',
  'Weekly Limits': '每周',
};

const FALLBACK_SPECS: Readonly<Record<string, { defaultName: string; fields: Omit<ResourceQuotaField, 'value'>[] }>> = {
  antigravity: {
    defaultName: 'Antigravity',
    fields: [{ key: 'agyCmd', label: 'agy CLI 路径', placeholder: '~/.local/bin/agy' }],
  },
  claude: {
    defaultName: 'Claude',
    fields: [
      { key: 'host', label: 'SSH 主机别名', placeholder: 'quota-claude' },
      { key: 'sshConfig', label: 'SSH 配置路径', placeholder: '~/Library/Application Support/Resource Quota/ssh_config' },
      { key: 'remoteBridge', label: '远端脚本路径', placeholder: '/path/to/remote_bridge.py' },
    ],
  },
  codex: {
    defaultName: 'Codex',
    fields: [{ key: 'codexAuth', label: 'auth.json 路径', placeholder: '~/.codex/auth.json' }],
  },
  llmbox: {
    defaultName: 'LLMBOX',
    fields: [{ key: 'bytedcli', label: 'bytedcli 路径', placeholder: '/opt/homebrew/bin/bytedcli' }],
  },
  claude_ny: {
    defaultName: 'Claude · 纽约',
    fields: [
      { key: 'host', label: 'SSH 主机', placeholder: 'user@host' },
      { key: 'account', label: 'Magpie 账号', placeholder: 'username' },
    ],
  },
  claude_share: {
    defaultName: 'Claude Share',
    fields: [{ key: 'claudeShareConfig', label: '分享配置路径', placeholder: '~/.local/claude-share-magpie/config.json' }],
  },
};

export interface OrbPos {
  side: 'left' | 'right';
  top: number;
}

export type QuotaTone = 'ok' | 'warn' | 'low' | 'idle';

export interface OrbSummary {
  minPct: number | null;
  tone: QuotaTone;
  headline: string;
  hasIssue: boolean;
}

/* ---------- 跨组件实时同步偏好（隐藏项 + 卡片排序） ---------- */
const listeners = new Set<() => void>();
let snapshotVersion = 0;

function emitChange(): void {
  snapshotVersion += 1;
  listeners.forEach((fn) => fn());
}

export function subscribeQuotaPrefs(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

export function getQuotaPrefsVersion(): number {
  return snapshotVersion;
}

function safeStringArray(raw: string, fallback: readonly string[]): string[] {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      return parsed.filter((x): x is string => typeof x === 'string' && x.trim().length > 0);
    }
  } catch {
    // ignore malformed localStorage
  }
  return [...fallback];
}

export function readQuotaHidden(): string[] {
  return safeStringArray(readLocal(QUOTA_HIDDEN_KEY, '["claude_share"]'), ['claude_share']);
}

export function writeQuotaHidden(next: readonly string[]): void {
  const uniq = Array.from(new Set(next.filter((x) => typeof x === 'string' && x.length > 0)));
  writeLocal(QUOTA_HIDDEN_KEY, JSON.stringify(uniq));
  emitChange();
}

export function readQuotaOrder(): string[] {
  return safeStringArray(readLocal(QUOTA_ORDER_KEY, '[]'), []);
}

export function writeQuotaOrder(next: readonly string[]): void {
  const uniq = Array.from(new Set(next.filter((x) => typeof x === 'string' && x.length > 0)));
  writeLocal(QUOTA_ORDER_KEY, JSON.stringify(uniq));
  emitChange();
}

export function readOrbPos(): OrbPos {
  try {
    const parsed: unknown = JSON.parse(readLocal(QUOTA_ORB_POS_KEY, ''));
    if (parsed && typeof parsed === 'object') {
      const rec = parsed as Record<string, unknown>;
      const side = rec.side === 'left' ? 'left' : 'right';
      const top = Number(rec.top);
      if (Number.isFinite(top) && top >= 12) return { side, top: Math.round(top) };
    }
  } catch {
    // default
  }
  return { side: 'right', top: 62 };
}

export function writeOrbPos(pos: OrbPos): void {
  writeLocal(QUOTA_ORB_POS_KEY, JSON.stringify({ side: pos.side, top: Math.max(12, Math.round(pos.top)) }));
}

/* ---------- 目录补齐、排序、品牌色与文案计算 ---------- */

/** 合并服务端推来的 catalog；旧快照还没带 catalog 时用内置规格补齐，保证编辑表单随时可用 */
export function resolveQuotaCatalog(
  resources: readonly ResourceQuota[],
  catalog?: readonly ResourceQuotaCatalogItem[],
): Map<string, ResourceQuotaCatalogItem> {
  const out = new Map<string, ResourceQuotaCatalogItem>();
  if (catalog?.length) {
    for (const item of catalog) out.set(item.id, item);
  }
  for (const r of resources) {
    if (!out.has(r.id)) {
      const fb = FALLBACK_SPECS[r.id];
      out.set(r.id, {
        id: r.id,
        defaultName: fb?.defaultName ?? r.name,
        name: r.name,
        removed: false,
        fields: (fb?.fields ?? []).map((f) => ({ ...f, value: '' })),
      });
    }
  }
  return out;
}

export function removedCatalogItems(catalog?: readonly ResourceQuotaCatalogItem[]): ResourceQuotaCatalogItem[] {
  return (catalog ?? []).filter((item) => item.removed === true);
}

export function quotaAccent(id: string, name = ''): string {
  if (ACCENT_BY_ID[id]) return ACCENT_BY_ID[id];
  const lower = `${id} ${name}`.toLowerCase();
  if (lower.includes('claude')) return '#c96442';
  if (lower.includes('codex') || lower.includes('openai')) return '#10a37f';
  if (lower.includes('antigravity') || lower.includes('gemini')) return '#3b6df6';
  if (lower.includes('llmbox')) return '#2f54eb';
  return '#4f6ef7';
}

export function sortQuotaResources(
  resources: readonly ResourceQuota[],
  customOrder: readonly string[],
): ResourceQuota[] {
  const rank = (id: string, idx: number): number => {
    const customIdx = customOrder.indexOf(id);
    if (customIdx >= 0) return customIdx;
    const defIdx = DEFAULT_QUOTA_ORDER.indexOf(id);
    if (defIdx >= 0) return 100 + defIdx;
    return 1000 + idx;
  };
  return resources
    .map((item, idx) => ({ item, r: rank(item.id, idx) }))
    .sort((a, b) => a.r - b.r)
    .map((x) => x.item);
}

export function moveQuotaOrder(
  shownIds: readonly string[],
  fromId: string,
  toId: string,
): string[] {
  const next = [...shownIds];
  const fromIdx = next.indexOf(fromId);
  const toIdx = next.indexOf(toId);
  if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return next;
  const [moved] = next.splice(fromIdx, 1);
  next.splice(toIdx, 0, moved);
  return next;
}

export function normWindowLabel(raw: string): string {
  const trimmed = raw.trim();
  return WINDOW_LABELS[trimmed] ?? trimmed;
}

export function formatRemainingPct(pct: number | null): string {
  if (pct === null || !Number.isFinite(pct)) return '—';
  const clamped = Math.max(0, Math.min(100, pct));
  return `${Math.round(clamped)}%`;
}

/** 相对重置时间文案（对齐参考截图：“5 天 1 小时后重置”、“已到重置时间，待刷新”） */
export function resetCountdownWords(resetsAt: string | null | undefined, nowMs: number = Date.now()): string {
  if (!resetsAt) return '';
  const targetMs = Date.parse(resetsAt);
  if (!Number.isFinite(targetMs)) return '';
  const diffMs = targetMs - nowMs;
  if (diffMs <= 0) return '已到重置时间，待刷新';
  const totalMinutes = Math.floor(diffMs / 60_000);
  if (totalMinutes < 1) return '不到 1 分钟后重置';
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  if (days > 0) {
    return hours > 0 ? `${days} 天 ${hours} 小时后重置` : `${days} 天后重置`;
  }
  if (hours > 0) {
    return minutes > 0 ? `${hours} 小时 ${minutes} 分钟后重置` : `${hours} 小时后重置`;
  }
  return `${minutes} 分钟后重置`;
}

/** 卡片右上角状态词 */
export function quotaStatusBadge(resource: Pick<ResourceQuota, 'status' | 'stale'>): { text: string; warn: boolean } {
  if (resource.status === 'expired') return { text: '鉴权已失效', warn: true };
  if (resource.status === 'rate_limited') return { text: '额度查询限流', warn: true };
  if (resource.status !== 'ok') return { text: '暂不可用', warn: true };
  if (resource.stale) return { text: '待刷新', warn: false };
  return { text: '已更新', warn: false };
}

/** 卡片底部采集时间（当天：“采集于 13:05”；跨天：“采集于 12/02 13:05”） */
export function collectedAtWords(updatedAtSec: number | null, stale: boolean, nowMs: number = Date.now()): string {
  if (updatedAtSec === null || !Number.isFinite(updatedAtSec)) return '';
  const dt = new Date(updatedAtSec * 1000);
  const now = new Date(nowMs);
  const pad = (n: number): string => String(n).padStart(2, '0');
  const hhmm = `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  const sameDay =
    dt.getFullYear() === now.getFullYear() &&
    dt.getMonth() === now.getMonth() &&
    dt.getDate() === now.getDate();
  const stamp = sameDay ? hhmm : `${pad(dt.getMonth() + 1)}/${pad(dt.getDate())} ${hhmm}`;
  return `${stale ? '上次采集 ' : '采集于 '}${stamp}`;
}

/** 悬浮球中心态势计算：取当前展示资源里最低剩余百分比，决定颜色与悬停摘要 */
export function computeOrbSummary(shown: readonly ResourceQuota[]): OrbSummary {
  let minPct: number | null = null;
  let minTarget = '';
  let hasIssue = false;

  for (const r of shown) {
    if (r.status !== 'ok') hasIssue = true;
    for (const w of r.windows) {
      if (w.remainingPct === null || !Number.isFinite(w.remainingPct)) continue;
      const pct = Math.max(0, Math.min(100, w.remainingPct));
      if (minPct === null || pct < minPct) {
        minPct = pct;
        minTarget = `${r.name} · ${normWindowLabel(w.label)}`;
      }
    }
  }

  if (minPct === null) {
    return {
      minPct: null,
      tone: hasIssue ? 'warn' : 'idle',
      headline: shown.length ? '资源额度 · 悬停查看详情' : '资源额度 · 点击刷新获取',
      hasIssue,
    };
  }

  const rounded = Math.round(minPct);
  const tone: QuotaTone = rounded < 15 ? 'low' : rounded < 35 ? 'warn' : 'ok';
  return {
    minPct: rounded,
    tone,
    headline: `最低剩余 ${rounded}%（${minTarget}）`,
    hasIssue,
  };
}
