/**
 * 设置页三组导航结构（UI-B4′）：
 * - 常规与偏好（config 模型与行为、appearance 外观与配色）
 * - 环境与记忆（workspace 工作区、redaction 脱敏）
 * - 运行与系统（nodes 设备、groups 群聊、proxy 代答，以及未知远端分页兜底）
 * 纯函数，不碰 DOM，便于 node:test 独立校验。
 */
import type { SettingsData, SettingsTab } from '@shared/api.interface';

export type SettingsGroupKey = 'general' | 'env' | 'system';

export interface SettingsNavItem {
  key: string;
  label: string;
  group: SettingsGroupKey;
  desc: string;
}

export interface SettingsNavGroup {
  key: SettingsGroupKey;
  label: string;
  items: SettingsNavItem[];
}

export const SETTINGS_GROUP_META: readonly { key: SettingsGroupKey; label: string }[] = [
  { key: 'general', label: '常规与偏好' },
  { key: 'env', label: '环境与记忆' },
  { key: 'system', label: '运行与系统' },
];

const TAB_META: Record<string, { group: SettingsGroupKey; desc: string; order: number }> = {
  config: { group: 'general', desc: '新话题、管家、负责人模型、讨论室与主副线静默', order: 10 },
  appearance: { group: 'general', desc: '6 套主题配色方案与 T 号显示样式', order: 20 },
  workspace: { group: 'env', desc: '已登记工作目录、用途说明与远程执行目录', order: 30 },
  redaction: { group: 'env', desc: '敏感词脱敏词表、替换开关与命中记录', order: 40 },
  nodes: { group: 'system', desc: '本机与远端设备状态、SSH 接入与刷新', order: 50 },
  groups: { group: 'system', desc: '飞书群启用状态与免@策略', order: 60 },
  proxy: { group: 'system', desc: '飞书代答开关、模型配置与联系人白名单', order: 70 },
};

/** 合并服务端推送的 tabs 与本地「外观与配色」，去重并保留稳定顺序。 */
export function resolveSettingsTabs(data: SettingsData | null | undefined): SettingsTab[] {
  const seen = new Set<string>();
  const out: SettingsTab[] = [];
  for (const t of data?.tabs ?? []) {
    if (!t?.key || seen.has(t.key)) continue;
    seen.add(t.key);
    out.push({ key: t.key, label: t.label || t.key });
  }
  if (!seen.has('appearance')) {
    out.push({ key: 'appearance', label: '外观与配色' });
  }
  return out;
}

/** 将可用分页组织为 3 组导航（过滤空组，保持每组内稳定排序）。 */
export function buildSettingsNavGroups(tabs: readonly SettingsTab[]): SettingsNavGroup[] {
  const buckets: Record<SettingsGroupKey, { item: SettingsNavItem; order: number }[]> = {
    general: [],
    env: [],
    system: [],
  };
  tabs.forEach((t: SettingsTab, idx: number) => {
    const meta = TAB_META[t.key] ?? { group: 'system' as SettingsGroupKey, desc: '该项由 Covey 同步提供', order: 100 + idx };
    buckets[meta.group].push({
      order: meta.order,
      item: { key: t.key, label: t.label, group: meta.group, desc: meta.desc },
    });
  });
  return SETTINGS_GROUP_META
    .map((g) => ({
      key: g.key,
      label: g.label,
      items: buckets[g.key].sort((a, b) => a.order - b.order).map((x) => x.item),
    }))
    .filter((g) => g.items.length > 0);
}

/** 手机端设置首页每个入口的实时摘要（无数据时回退静态说明）。 */
export function tabSummary(data: SettingsData | null | undefined, tabKey: string, fallbackDesc: string): string {
  if (!data) return fallbackDesc;
  const page = (data as unknown as Record<string, unknown>)[tabKey];
  if (page && typeof page === 'object' && 'summary' in page && typeof (page as { summary?: unknown }).summary === 'string') {
    const s = ((page as { summary: string }).summary || '').trim();
    if (s) return s;
  }
  if (tabKey === 'appearance') return '6 套主题配色 · T 号风格';
  return fallbackDesc;
}

export function findNavGroupLabel(groups: readonly SettingsNavGroup[], tabKey: string): string {
  for (const g of groups) {
    if (g.items.some((i) => i.key === tabKey)) return g.label;
  }
  return '设置';
}
