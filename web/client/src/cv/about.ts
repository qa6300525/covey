/* 设置页「关于本机」（只读，/settings/about，以及「更新与关于」下方折叠区）：
 * 只展示这台机器的 4 项实时状态：主机名、可用与不可用运行环境（含原因）、运行环境托管状态、已启用扩展。
 * 旧服务端若仍携带 groups/features 字段，解析层照常兼容但不上页面。纯函数，单测在 scripts/about.test.mjs。 */
import type { SettingsAbout, SettingsAboutFeature, SettingsData, SettingsHostingStatus } from '@shared/api.interface';

/** 设置页里的独立兜底页签（无「更新」页时显示） */
export const ABOUT_TAB = { key: 'about', label: '关于本机' } as const;
export const ABOUT_TO = '/settings/about';

const strs = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x: unknown): x is string => typeof x === 'string') : []);
const pairs = (v: unknown): [string, string][] =>
  (Array.isArray(v) ? v.filter((x: unknown): x is [string, string] => Array.isArray(x) && typeof x[0] === 'string' && typeof x[1] === 'string') : []);

/** 设置条目里的 about：缺了或形状不对返回 null（旧 Covey 不推），缺的列表当空的 */
export function aboutOf(data: Pick<SettingsData, 'about'> | null | undefined): SettingsAbout | null {
  const a = data?.about as Partial<SettingsAbout> | undefined;
  if (!a || typeof a !== 'object') return null;
  if (!Array.isArray(a.harnesses) && !Array.isArray(a.features)) return null;
  const features: SettingsAboutFeature[] = Array.isArray(a.features)
    ? a.features
      .filter((f): f is SettingsAboutFeature => !!f && typeof f === 'object' && typeof f.name === 'string')
      .map((f) => ({ name: f.name, group: String(f.group ?? ''), good: String(f.good ?? ''), on: f.on === true, line: String(f.line ?? ''), switch: String(f.switch ?? '') }))
    : [];
  const out: SettingsAbout = {
    host: String(a.host ?? ''),
    harnesses: strs(a.harnesses),
    down: pairs(a.down),
    groups: pairs(a.groups),
    features,
    extensions: strs(a.extensions),
    state_dir: String(a.state_dir ?? ''),
  };
  const hosting = hostingOf(a.hosting);
  return hosting ? { ...out, hosting } : out;
}

/** 运行环境托管那一行：形状不对或没写的不画（旧服务端没有这一项） */
export function hostingOf(raw: unknown): SettingsHostingStatus | null {
  const h = raw as Partial<SettingsHostingStatus> | undefined;
  if (!h || typeof h !== 'object' || typeof h.summary !== 'string' || !h.summary.trim()) return null;
  const status: SettingsHostingStatus['status'] = h.status && h.status in HOSTING_WORD ? h.status : 'unknown';
  return { status, summary: h.summary, next: String(h.next ?? '') };
}

/** 一行字里的部署参数名（大写下划线，可带 =值）切出来放等宽字；其余照原样 */
export function codeParts(text: string): { code: boolean; text: string }[] {
  const out: { code: boolean; text: string }[] = [];
  const re = /[A-Z][A-Z0-9]*_[A-Z0-9_]+(?:=[^\s、，,。；）)]+)?/g;
  let at = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > at) out.push({ code: false, text: text.slice(at, i) });
    out.push({ code: true, text: m[0] });
    at = i + m[0].length;
  }
  if (at < text.length) out.push({ code: false, text: text.slice(at) });
  return out;
}

/** 运行环境托管那一行的小标签：正常不写字，只在要人管时写 */
export const HOSTING_WORD: Readonly<Record<'ok' | 'warn' | 'fail' | 'unknown', { word: string; tone: string }>> = {
  ok: { word: '正常', tone: 'tone-result' },
  warn: { word: '要留意', tone: 'tone-waiting' },
  fail: { word: '没装好', tone: 'tone-stopped' },
  unknown: { word: '没核实', tone: 'tone-waiting' },
};
