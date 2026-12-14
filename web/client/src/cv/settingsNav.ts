/**
 * 设置页四组八页导航结构（T338 / M115）：
 * - 模型与对话（config 模型默认、council 讨论室与容灾）
 * - 提醒与外观（notifications 提醒与静默、appearance 外观与配色）
 * - 工作环境（workspace 工作区、redaction 敏感词脱敏）
 * - 连接与诊断（channels 群聊 · 设备 · 代答、diag 运行诊断）
 * 严格保持 4 组 8 页；旧路径 /settings/groups、/settings/nodes、/settings/proxy 自动归并至 channels 对应锚点。
 * 纯函数，不碰 DOM，便于 node:test 独立校验。
 */
import type {
  SettingsConfigPage,
  SettingsData,
  SettingsGroupsPage,
  SettingsNodesPage,
  SettingsProxyPage,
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

const CHANNEL_ALIAS_SECTIONS: Record<string, string> = {
  groups: 'st-sec-groups',
  nodes: 'st-sec-nodes',
  proxy: 'st-sec-proxy',
};

const TAB_META: Record<string, { group: SettingsGroupKey; label?: string; desc: string; order: number }> = {
  config: { group: 'models', label: '模型默认', desc: '新话题、管家、独立复核、专项负责人与子 Agent', order: 10 },
  council: { group: 'models', label: '讨论室与容灾', desc: '多模型讨论室默认配置与资源不可用自动切备', order: 20 },
  notifications: { group: 'prefs', label: '提醒与静默', desc: '仅需我回应才弹飞书与副线按时段静默', order: 30 },
  appearance: { group: 'prefs', label: '外观与配色', desc: '6 套主题配色方案与 T 号徽标风格', order: 40 },
  workspace: { group: 'env', label: '工作区', desc: '已登记工作目录、用途说明与远程执行目录', order: 50 },
  redaction: { group: 'env', label: '敏感词脱敏', desc: '敏感词脱敏词表、替换开关与命中记录', order: 60 },
  channels: { group: 'connect', label: '群聊 · 设备 · 代答', desc: '飞书群免@、本机与远端 SSH 设备、飞书代答白名单', order: 70 },
  diag: { group: 'connect', label: '运行诊断', desc: '后台部件健康、专项记忆水位、运行中任务与登录会话', order: 80 },
};

const isErr = (p: unknown): boolean => !!p && typeof p === 'object' && typeof (p as { error?: unknown }).error === 'string';

/** 将旧版独立子页路径（groups/nodes/proxy）归一化到合并后的 channels 分页及对应分节锚点。 */
export function canonicalSettingsTab(tab: string | undefined): { tab: string; sectionId?: string } {
  const key = (tab ?? '').trim();
  if (key === 'steward') return { tab: 'config', sectionId: 'st-sec-steward' };
  if (key in CHANNEL_ALIAS_SECTIONS) {
    return { tab: 'channels', sectionId: CHANNEL_ALIAS_SECTIONS[key] };
  }
  return { tab: key };
}

/** 运行诊断页待关注告警数（后台部件退避 + 专项记忆水位提醒），供侧栏角标与手机首页显示。 */
export function diagAlertCount(data: SettingsData | null | undefined): number {
  if (!data) return 0;
  const workers = Array.isArray(data.worker_health) ? data.worker_health.length : 0;
  const memoryFlagged = typeof data.project_memory_health?.flagged_count === 'number'
    ? data.project_memory_health.flagged_count
    : 0;
  return workers + memoryFlagged;
}

/** 合并服务端推送的 tabs 与前端拆分/合并后的 8 页结构：groups/nodes/proxy 统一并入 channels，稳定输出 4 组 8 页。 */
export function resolveSettingsTabs(data: SettingsData | null | undefined): SettingsTab[] {
  const seen = new Set<string>();
  const out: SettingsTab[] = [];
  const push = (key: string, label: string): void => {
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push({ key, label });
  };

  for (const t of data?.tabs ?? []) {
    if (!t?.key) continue;
    if (t.key in CHANNEL_ALIAS_SECTIONS) {
      push('channels', TAB_META.channels.label ?? '群聊 · 设备 · 代答');
      continue;
    }
    push(t.key, TAB_META[t.key]?.label ?? (t.label || t.key));
  }

  const fixedTabs: readonly { key: string; label: string }[] = [
    { key: 'config', label: '模型默认' },
    { key: 'council', label: '讨论室与容灾' },
    { key: 'notifications', label: '提醒与静默' },
    { key: 'appearance', label: '外观与配色' },
    { key: 'workspace', label: '工作区' },
    { key: 'redaction', label: '敏感词脱敏' },
    { key: 'channels', label: '群聊 · 设备 · 代答' },
    { key: 'diag', label: '运行诊断' },
  ];
  for (const ft of fixedTabs) {
    push(ft.key, ft.label);
  }
  return out;
}

/** 将可用分页组织为 4 组导航（过滤空组，保持每组内稳定排序；标准部署固定为 4 组 8 页）。 */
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
  if (tabKey === 'channels') {
    const parts: string[] = [];
    const grp = data.groups && !isErr(data.groups) ? (data.groups as SettingsGroupsPage) : null;
    if (grp?.summary) parts.push(grp.summary);
    const nodes = data.nodes && !isErr(data.nodes) ? (data.nodes as SettingsNodesPage) : null;
    if (nodes?.summary) parts.push(nodes.summary);
    const proxy = data.proxy && !isErr(data.proxy) ? (data.proxy as SettingsProxyPage) : null;
    if (proxy) parts.push(proxy.enabled ? '代答已开启' : '代答未开启');
    return parts.length ? parts.join(' · ') : fallbackDesc;
  }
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
  const target = canonicalSettingsTab(tabKey).tab;
  for (const g of groups) {
    if (g.items.some((i) => i.key === target)) return g.label;
  }
  return '设置';
}
