/**
 * 设置页四组导航结构（T338 / M115）：
 * - 模型与对话（config 模型默认、council 讨论室与容灾）
 * - 提醒与外观（notifications 提醒与静默、appearance 外观与配色）
 * - 工作环境（workspace 工作区、redaction 敏感词脱敏）
 * - 连接与诊断（groups 群聊、nodes 设备、proxy 代答、diag 运行诊断，以及未知远端分页兜底）
 * 纯函数，不碰 DOM，便于 node:test 独立校验。
 */
import type {
  SettingsConfigPage,
  SettingsData,
  SettingsTab,
} from '@shared/api.interface';

export type SettingsGroupKey = 'models' | 'prefs' | 'env' | 'connect';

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
  { key: 'models', label: '模型与对话' },
  { key: 'prefs', label: '提醒与外观' },
  { key: 'env', label: '工作环境' },
  { key: 'connect', label: '连接与诊断' },
];

const TAB_META: Record<string, { group: SettingsGroupKey; label?: string; desc: string; order: number }> = {
  config: { group: 'models', label: '模型默认', desc: '新话题、管家、独立复核、专项负责人与子 Agent', order: 10 },
  council: { group: 'models', label: '讨论室与容灾', desc: '多模型讨论室默认配置与资源不可用自动切备', order: 20 },
  notifications: { group: 'prefs', label: '提醒与静默', desc: '仅需我回应才弹飞书与副线按时段静默', order: 30 },
  appearance: { group: 'prefs', label: '外观与配色', desc: '6 套主题配色方案与 T 号徽标风格', order: 40 },
  workspace: { group: 'env', label: '工作区', desc: '已登记工作目录、用途说明与远程执行目录', order: 50 },
  redaction: { group: 'env', label: '敏感词脱敏', desc: '敏感词脱敏词表、替换开关与命中记录', order: 60 },
  groups: { group: 'connect', label: '群聊', desc: '飞书群启用状态与免@策略', order: 70 },
  nodes: { group: 'connect', label: '设备', desc: '本机与远端设备状态、SSH 接入与刷新', order: 80 },
  proxy: { group: 'connect', label: '代答', desc: '飞书代答开关、模型配置与联系人白名单', order: 90 },
  diag: { group: 'connect', label: '运行诊断', desc: '后台部件健康、专项记忆水位、运行中任务与登录会话', order: 100 },
};

const isErr = (p: unknown): boolean => !!p && typeof p === 'object' && typeof (p as { error?: unknown }).error === 'string';

/** 运行诊断页待关注告警数（后台部件退避 + 专项记忆水位提醒），供侧栏角标与手机首页显示。 */
export function diagAlertCount(data: SettingsData | null | undefined): number {
  if (!data) return 0;
  const workers = Array.isArray(data.worker_health) ? data.worker_health.length : 0;
  const memoryFlagged = typeof data.project_memory_health?.flagged_count === 'number'
    ? data.project_memory_health.flagged_count
    : 0;
  return workers + memoryFlagged;
}

/** 合并服务端推送的 tabs 与拆分后的前端分页（讨论室与容灾、提醒与静默、外观与配色、运行诊断），去重并保留稳定顺序。 */
export function resolveSettingsTabs(data: SettingsData | null | undefined): SettingsTab[] {
  const seen = new Set<string>();
  const out: SettingsTab[] = [];
  for (const t of data?.tabs ?? []) {
    if (!t?.key || seen.has(t.key)) continue;
    seen.add(t.key);
    const override = TAB_META[t.key]?.label;
    out.push({ key: t.key, label: override ?? (t.label || t.key) });
  }
  const virtualTabs: readonly { key: string; label: string }[] = [
    { key: 'council', label: '讨论室与容灾' },
    { key: 'notifications', label: '提醒与静默' },
    { key: 'appearance', label: '外观与配色' },
    { key: 'diag', label: '运行诊断' },
  ];
  for (const vt of virtualTabs) {
    if (!seen.has(vt.key)) {
      seen.add(vt.key);
      out.push({ key: vt.key, label: vt.label });
    }
  }
  return out;
}

/** 将可用分页组织为 4 组导航（过滤空组，保持每组内稳定排序）。 */
export function buildSettingsNavGroups(tabs: readonly SettingsTab[]): SettingsNavGroup[] {
  const buckets: Record<SettingsGroupKey, { item: SettingsNavItem; order: number }[]> = {
    models: [],
    prefs: [],
    env: [],
    connect: [],
  };
  tabs.forEach((t: SettingsTab, idx: number) => {
    const meta = TAB_META[t.key] ?? { group: 'connect' as SettingsGroupKey, desc: '该项由 Covey 同步提供', order: 120 + idx };
    buckets[meta.group].push({
      order: meta.order,
      item: { key: t.key, label: meta.label ?? t.label, group: meta.group, desc: meta.desc },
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
  const cfg = data.config && !isErr(data.config) ? (data.config as SettingsConfigPage) : null;
  if (tabKey === 'council') {
    const fb = data.auto_fallback;
    const fbWord = fb?.enabled ? `自动切备已启用（${fb.target_label || fb.harness || '已配置'}）` : '自动切备未启用';
    const cCount = cfg?.council?.models?.length ?? 0;
    const cWord = cCount > 0 ? `默认模型 ${cCount} 个` : '讨论室自动选模';
    return `${cWord} · ${fbWord}`;
  }
  if (tabKey === 'notifications') {
    const lq = cfg?.lane_quiet;
    if (!lq) return '未启用主副线静默（COVEY_SIDE_QUIET=0）';
    if (lq.summary) return lq.summary;
    return lq.enabled ? `副线静默 ${lq.start}–${lq.end}` : (lq.feishu_response_only ? '全天仅需回应才弹飞书' : '已暂停副线静默');
  }
  if (tabKey === 'appearance') return '6 套主题配色 · T 号徽标风格';
  if (tabKey === 'diag') {
    const alerts = diagAlertCount(data);
    if (alerts > 0) return `${alerts} 项待关注提醒 · 运行中任务与会话诊断`;
    const scanned = data.project_memory_health?.scanned ?? 0;
    return scanned > 0 ? `全部正常（已查 ${scanned} 个专项）· 运行中任务与会话` : '后台部件、专项水位、运行中任务与登录会话';
  }
  const page = (data as unknown as Record<string, unknown>)[tabKey];
  if (page && typeof page === 'object' && 'summary' in page && typeof (page as { summary?: unknown }).summary === 'string') {
    const s = ((page as { summary: string }).summary || '').trim();
    if (s) return s;
  }
  return fallbackDesc;
}

export function findNavGroupLabel(groups: readonly SettingsNavGroup[], tabKey: string): string {
  for (const g of groups) {
    if (g.items.some((i) => i.key === tabKey)) return g.label;
  }
  return '设置';
}
