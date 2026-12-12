/** 设置页单层分组左栏与手机首页共用的导航结构（3 大组：常规与偏好 / 环境与记忆 / 运行与系统）。 */
import type { SettingsData, SettingsTab } from '@shared/api.interface';
import { canDo } from './webOps';

export type SettingsGroupKey = 'prefs' | 'work' | 'system';

export interface SettingsNavGroup {
  key: SettingsGroupKey;
  label: string;
  tabs: SettingsTab[];
}

export const GENERAL_TAB: SettingsTab = { key: 'general', label: '通用' };
export const AUTONOMY_TAB: SettingsTab = { key: 'autonomy', label: '托管与等待' };
export const USAGE_TAB: SettingsTab = { key: 'usage', label: '用量' };

const GROUP_META: readonly { key: SettingsGroupKey; label: string; keys: readonly string[] }[] = [
  { key: 'prefs', label: '常规与偏好', keys: ['general', 'config', 'autonomy', 'proxy', 'topic', 'main', 'groups'] },
  { key: 'work', label: '环境与记忆', keys: ['workspace', 'memory', 'plugins'] },
  { key: 'system', label: '运行与系统', keys: ['usage', 'quota', 'upgrade', 'about'] },
];

/** 按方案 A 将平铺页签归入 3 大组（空组自动省略，未知旧页签归入第一组尾部）。电脑左栏与手机设置首页共用。 */
export function groupSettingsTabs(tabs: readonly SettingsTab[]): SettingsNavGroup[] {
  const byKey = new Map<string, SettingsTab>();
  for (const t of tabs) {
    if (!byKey.has(t.key)) byKey.set(t.key, t);
  }
  const used = new Set<string>();
  const groups: SettingsNavGroup[] = [];
  for (const meta of GROUP_META) {
    const items: SettingsTab[] = [];
    for (const k of meta.keys) {
      const hit = byKey.get(k);
      if (hit) {
        items.push(hit);
        used.add(k);
      }
    }
    if (items.length) groups.push({ key: meta.key, label: meta.label, tabs: items });
  }
  const rest = tabs.filter((t) => !used.has(t.key));
  if (rest.length) {
    if (groups.length) groups[0].tabs.push(...rest);
    else groups.push({ key: 'prefs', label: '常规与偏好', tabs: rest });
  }
  return groups;
}

/** 查询某个页签属于哪一大组 */
export function tabGroupOf(tabKey: string): SettingsGroupKey {
  for (const meta of GROUP_META) {
    if (meta.keys.includes(tabKey)) return meta.key;
  }
  return 'prefs';
}

/** 构造设置页最终页签序列：通用 → 模型 → 托管与等待 → 代答 → 工作空间 → 记忆 → 插件 → 用量 → 账号额度 → 更新（无更新页时退回“关于”）。 */
export function composeSettingsTabs(opts: {
  baseTabs: readonly SettingsTab[];
  autonomyTab?: SettingsTab | null;
  pluginsTab?: SettingsTab | null;
  quotaTab?: SettingsTab | null;
  upgradeTab?: SettingsTab | null;
  aboutTab?: SettingsTab | null;
}): SettingsTab[] {
  const seen = new Set<string>();
  const out: SettingsTab[] = [];
  const push = (t: SettingsTab | null | undefined): void => {
    if (!t || seen.has(t.key)) return;
    seen.add(t.key);
    out.push(t);
  };
  push(GENERAL_TAB);
  let placedAutonomy = false;
  for (const t of opts.baseTabs) {
    push(t);
    if (t.key === 'config' && opts.autonomyTab) {
      push(opts.autonomyTab);
      placedAutonomy = true;
    }
  }
  if (!placedAutonomy && opts.autonomyTab) push(opts.autonomyTab);
  push(opts.pluginsTab);
  push(USAGE_TAB);
  push(opts.quotaTab);
  if (opts.upgradeTab) {
    push(opts.upgradeTab);
  } else if (opts.aboutTab) {
    push(opts.aboutTab);
  }
  return out;
}

/** 静态能力位驱动的导航开关：首帧即可确定左栏结构，不因异步子接口到达而插队或改名。 */
export interface StaticSettingsNavFlags {
  memory: boolean;
  quota: boolean;
  upgrade: boolean;
  schedules: boolean;
}

export function resolveStaticNavFlags(
  data: Pick<SettingsData, 'ops' | 'about'> | null | undefined,
  memMode?: 'v43' | 'v37' | 'off' | 'loading',
): StaticSettingsNavFlags {
  const ops = data?.ops;
  const aboutFeatures = Array.isArray(data?.about?.features) ? data.about.features : [];
  const memFeature = aboutFeatures.find((f) => f && typeof f.name === 'string' && f.name === '记忆');
  const staticMemory: boolean = memFeature ? memFeature.on === true : canDo(ops, 'memory_edit');
  const memory: boolean = memMode === 'v43' || memMode === 'v37'
    ? true
    : memMode === 'off'
      ? false
      : staticMemory;
  return {
    memory,
    quota: canDo(ops, 'quota_refresh'),
    upgrade: canDo(ops, 'upgrade'),
    schedules: canDo(ops, 'schedule_save'),
  };
}

/** 旧链接 /settings/about：当存在“更新”页时合并跳转到 /settings/upgrade?at=about 自动展开“关于与能力”。 */
export function aboutTargetPath(upgradeShown: boolean): string {
  return upgradeShown ? '/settings/upgrade?at=about' : '/settings/about';
}

const HHMM = /^(?:[01]?\d|2[0-3]):[0-5]\d$/;

function normHHMM(t: string): string {
  const [h, m] = t.split(':');
  return `${h.padStart(2, '0')}:${m}`;
}

export function timePlaceholder(key: string): string {
  if (key === 'digest_times') return '如 09:30,21:30 或 off';
  if (key === 'quiet_hours') return '如 23:00-08:30 或 off';
  if (key === 'auto_upgrade') return '如 05:00，留空关闭';
  return '';
}

/** 自定义时间前端预检：与后端 butler_settings.py 口径一致，立刻指出格式不对，避免无意义发包等待 */
export function validateTimeInput(key: string, raw: string): string {
  const v = raw.trim();
  if (key === 'digest_times') {
    if (!v) return '请填写时间（如 09:30,21:30）或填 off 关闭';
    if (v.toLowerCase() === 'off') return '';
    const parts = v.split(/[，,]+/u).map((s) => s.trim()).filter(Boolean);
    if (!parts.length || parts.some((p) => !HHMM.test(p))) return '格式不对，请用逗号分隔 24 小时制时间（如 09:30,21:30）或填 off';
    const uniq = new Set(parts.map(normHHMM));
    if (uniq.size > 6) return '最多设置 6 个汇总时间点';
    return '';
  }
  if (key === 'quiet_hours') {
    if (!v || v.toLowerCase() === 'off') return '';
    const m = /^(\d{1,2}:\d{2})\s*[-–—~～]\s*(\d{1,2}:\d{2})$/u.exec(v);
    if (!m || !HHMM.test(m[1]) || !HHMM.test(m[2])) return '格式不对，请填起止时间（如 23:00-08:30）、留空跟随汇总或 off';
    if (normHHMM(m[1]) === normHHMM(m[2])) return '开始和结束时间不能相同';
    return '';
  }
  if (key === 'auto_upgrade') {
    if (!v || v.toLowerCase() === 'off') return '';
    if (!HHMM.test(v)) return '格式不对，请填 24 小时制时间（如 05:00）或留空关闭';
    return '';
  }
  return '';
}
