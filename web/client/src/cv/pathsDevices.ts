// 设置里「工作空间」（/settings/workspace，B1：从「记忆」拆出来，排在「模型」后、「记忆」前）的纯函数：设置目录怎么排、旧地址跳到哪（带着原来的参数）、
// 两处角标各算哪几条、主目录一行、常用设备收不收成一行、常用路径每行的标签，以及 ⌘K 搜索里的常用路径、设备命中。
// 以前「路径与设备」是「记忆」下面的一段（/settings/memory/paths，T985），已经发出去的卡片、答案卡上还是它，永久跳过来。
// 不碰 DOM、只引类型：测试直接导入（scripts/paths-devices.test.mjs）。数据还是设置条目里的 repos、nodes、home，一个字段都没加。
import { searchTerms, type SearchTerm } from '@shared/search';
import type { MemoryCounts, SettingsData, SettingsDeviceRow, SettingsNodesPage, SettingsRepoItem, SettingsReposPage, SettingsTab } from '@shared/api.interface';
import { kindOf, tailText, type RepoKind } from './reposPage';

/** 「记忆」和「工作空间」的地址：设置页的两类 */
export const MEMORY_TO = '/settings/memory';
export const WORKSPACE_TO = '/settings/workspace';
export const MEMORY_TAB: SettingsTab = { key: 'memory', label: '记忆' };
export const WORKSPACE_TAB: SettingsTab = { key: 'workspace', label: '工作空间' };
export const DEVICES_AT = 'devices';
/** 记忆下面一级的旧地址里认作「路径与设备」的：paths，和直接写旧页签名的 repos、devices、nodes（都去工作空间） */
const PATH_TABS: Set<string> = new Set(['paths', 'repos', 'devices', 'nodes']);

/** 设置页搬走的两个页签（「常用路径」repos、「设备」nodes），设置页不再画，内容在「工作空间」里 */
export const MOVED_TABS: Set<string> = new Set(['repos', 'nodes']);
export const settingsTabsLeft = (tabs: SettingsTab[]): SettingsTab[] => tabs.filter((t: SettingsTab) => !MOVED_TABS.has(t.key));

/** 有没有「工作空间」：Covey 推了常用路径、设备或主目录块（v52 的 home） */
export const workspaceOn = (data: Pick<SettingsData, 'repos' | 'nodes' | 'home'> | null | undefined): boolean =>
  !!data && (hasPaths(data) || (data.home !== undefined && data.home !== null));

/** 设置目录的前三项：模型 · 工作空间 · 记忆，其余（代答，旧 Covey 的几页）照 Covey 推的顺序接在后面。covTabs 是去掉搬走两页后的 Covey 页签；
 *  旧 Covey 没推 repos 时推的「工作区」页（key 也是 workspace）照旧由它自己画，不再插新的 */
export function settingsTabs(covTabs: SettingsTab[], on: { workspace: boolean; memory: boolean }): SettingsTab[] {
  // compat(v43 之前的「工作区」页，L2)：Covey 没推 repos、推的是旧「工作区」页（key 也是 workspace）时照旧画它；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
  const oldWorkspace: boolean = covTabs.some((t: SettingsTab) => t.key === WORKSPACE_TAB.key);
  const mid: SettingsTab[] = [...(on.workspace && !oldWorkspace ? [WORKSPACE_TAB] : []), ...(on.memory ? [MEMORY_TAB] : [])];
  return [...covTabs.slice(0, 1), ...mid, ...covTabs.slice(1)];
}

// compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到新地址；retire when 不再有旧链接在流通（不看 Covey 版本：现版 Covey 生成的都是新地址），目前保留
/** /settings/memory/<sub> 里以前「路径与设备」的几个：paths、repos 去工作空间，devices、nodes 去工作空间的「本机与设备」；
 *  别的（review、log 这些）留在记忆里，是 null */
export function memorySubMoved(sub: string | undefined): string | null {
  if (sub === 'devices' || sub === 'nodes') return `${WORKSPACE_TO}?at=${DEVICES_AT}`;
  if (sub && PATH_TABS.has(sub)) return WORKSPACE_TO;
  return null;
}

/** 设置页的旧地址该跳到哪：/settings/repos 去工作空间，/settings/nodes、/settings/devices 去它的「本机与设备」，/settings/memory/paths（和
 *  repos、devices、nodes）也一样（DESIGN 2.2）；别的返回 null（不跳）。/settings/workspace 现在就是工作空间，不跳 */
export function movedTo(tab: string | undefined, sub?: string): string | null {
  if (tab === 'repos') return WORKSPACE_TO;
  if (tab === 'nodes' || tab === 'devices') return `${WORKSPACE_TO}?at=${DEVICES_AT}`;
  if (tab === MEMORY_TAB.key) return memorySubMoved(sub);
  return null;
}

/** 以前的记忆页 /memory、/memory/<页签> 该跳到哪（一步到位）：路径与设备的几个（paths、repos、devices、nodes）去工作空间（设备的两个再滚到
 *  本机与设备），别的页签（review、log 这些）原样接在 /settings/memory 后面，没有页签就是 /settings/memory */
export function memoryMoved(tab: string | undefined): string {
  return memorySubMoved(tab) ?? (tab ? `${MEMORY_TO}/${encodeURIComponent(tab)}` : MEMORY_TO);
}

/** 跳转不丢参数：目标自带的参数（如 at=devices）在前，原地址的参数全都带上（同名的以原地址为准）。search 是 location.search */
export function withSearch(target: string, search: string): { pathname: string; search: string } {
  const i: number = target.indexOf('?');
  const pathname: string = i < 0 ? target : target.slice(0, i);
  const q = new URLSearchParams(i < 0 ? '' : target.slice(i + 1));
  new URLSearchParams(search).forEach((v: string, k: string) => q.set(k, v));
  const out: string = q.toString();
  return { pathname, search: out ? `?${out}` : '' };
}

/** 有没有路径与设备可看：Covey 推了常用路径或设备（含出错的条目：错误画在页里） */
export const hasPaths = (data: Pick<SettingsData, 'repos' | 'nodes'> | null | undefined): boolean =>
  !!data && ((data.repos !== undefined && data.repos !== null) || (data.nodes !== undefined && data.nodes !== null));

/* ---------- 两处角标（DESIGN 2.4）：待审核按去处分，常用路径建议和 AGENTS.md 建议归「工作空间」，其余（迁移项不算）归「记忆」 ---------- */
const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? Math.max(0, v) : 0);
/** 「工作空间」的角标：memory:index.counts.workspace（v53，path + env 的条数）；旧 Covey 没有就是 0 */
export const workspacePending = (c: Pick<MemoryCounts, 'workspace'> | null | undefined): number => num(c?.workspace);
/** 「记忆」的角标：pending 去掉迁移项和归工作空间的 */
export const memoryPending = (c: Pick<MemoryCounts, 'pending' | 'migrate' | 'workspace'> | null | undefined): number =>
  Math.max(0, num(c?.pending) - num(c?.migrate) - workspacePending(c));
/** Covey 分没分（v53 起 counts 带 workspace）：分了，记忆页就不再画常用路径建议和 AGENTS.md 建议（它们在工作空间）；旧 Covey 照旧画在记忆页 */
export const splitsWorkspace = (c: Pick<MemoryCounts, 'workspace'> | null | undefined): boolean => typeof c?.workspace === 'number';
/** 点左下「设置」去哪：固定进入 /settings（不再被待审核数暗中劫持跳走，待审核项由左栏角标清晰提醒） */
export const settingsTo = (_memory: number, _workspace: number, _upMark: string): string => '/settings';

/** 链接里指到的那一条：?path=<名字> 是常用路径，?device=<别名> 是设备，?at=devices 滚到本机与设备（以后 home、agents、skills、suggest 各一块） */
export interface PathsLink { path: string; device: string; at: string }
export function parsePathsLink(query: { get: (k: string) => string | null }): PathsLink {
  const cut = (v: string | null, n: number): string => (v ?? '').trim().slice(0, n);
  return { path: cut(query.get('path'), 64), device: cut(query.get('device'), 24), at: cut(query.get('at'), 16) };
}
export const pathHref = (name: string): string => `${WORKSPACE_TO}?path=${encodeURIComponent(name)}`;
export const deviceHref = (alias: string): string => `${WORKSPACE_TO}?device=${encodeURIComponent(alias)}`;
export const atHref = (at: string): string => `${WORKSPACE_TO}?at=${encodeURIComponent(at)}`;

/** 段顶那一行：主目录 …/xx（没推主目录是空串） */
export const homeLine = (p: Pick<SettingsReposPage, 'home'> | null | undefined): string => tailText(p?.home?.tail);

/* ---------- 常用设备 ---------- */
/** 远端的机器（不是 Covey 自己这台） */
export const remoteRows = (p: Pick<SettingsNodesPage, 'rows'> | null | undefined): SettingsDeviceRow[] => (p?.rows ?? []).filter((r: SettingsDeviceRow) => !r.local);
/** 正在加（体检中、没加上）或正在装监控的 */
const pendingJoins = (p: Pick<SettingsNodesPage, 'adding' | 'joins'> | null | undefined): number =>
  [...(p?.adding ?? []), ...(p?.joins ?? [])].filter((j) => j.state !== 'done').length;
/** 常用设备收成一行「＋ 添加远端设备」：没开多设备（没推设备页）、或一台远端机器都没有、也没有在加的；devices.json 读不出来时不收（要看到错） */
export function devicesFolded(p: SettingsNodesPage | null | undefined): boolean {
  if (!p) return true;
  if (p.error) return false;
  if (Array.isArray(p.rows)) return !remoteRows(p).length && !pendingJoins(p);
  return !(p.items ?? []).some((n) => !n.local) && !pendingJoins(p);
}
/** 收起那一行点开后能不能真加：开着多设备（v46 can_add_device），或旧 Covey 的节点页能加节点 */
export const canAddDevice = (p: SettingsNodesPage | null | undefined): boolean => !!p && (Array.isArray(p.rows) ? !!p.can_add_device : p.can_add !== false);
/** 加不了时那一行说明 */
export const NO_DEVICES = '尚未开启多设备功能，请在服务端启用后重试。';

export const KIND_WORD: Record<RepoKind, string> = { git: '仓库', dir: '目录' };
/** 状态的叫法：可用、只读、已冻结 */
const STATUS_WORD: Record<SettingsRepoItem['status'], string> = { active: '可用', readonly: '只读', frozen: '已冻结' };
/** 所在设备的叫法：本机，或设备名单里的名字（名单里没有就写别名） */
function placeWord(it: Pick<SettingsRepoItem, 'device'>, devices: SettingsReposPage['devices']): string {
  const dv: string = it.device ?? '';
  if (!dv) return '本机';
  return (devices ?? []).find((d) => d.alias === dv)?.title || dv;
}
/** 要不要每行都写在哪台：有设备（能加路径的设备，或有路径在设备上）才写，全在本机就不写“本机” */
export const showPlace = (p: Pick<SettingsReposPage, 'items' | 'devices'>): boolean => !!(p.devices ?? []).length || p.items.some((it) => !!it.device);
/** 一行的标签：在哪（要写时）、类型、状态 */
export function rowTags(it: SettingsRepoItem, p: Pick<SettingsReposPage, 'items' | 'devices'>): { text: string; tone: 'running' | 'queued' | 'result' | 'stopped' }[] {
  const out: { text: string; tone: 'running' | 'queued' | 'result' | 'stopped' }[] = [];
  if (showPlace(p)) out.push({ text: placeWord(it, p.devices), tone: 'running' });
  out.push({ text: KIND_WORD[kindOf(it)], tone: 'queued' });
  out.push({ text: STATUS_WORD[it.status] ?? it.status, tone: it.status === 'active' ? 'result' : it.status === 'frozen' ? 'stopped' : 'queued' });
  return out;
}

/* ---------- 搜索：⌘K（和记忆页的搜索框）搜常用路径，⌘K 另搜设备 ---------- */
export interface PathHit {
  name: string;
  /** 灰字：在哪 · 类型 · 用途或路径尾巴 */
  line: string;
}
/** 名字、用途、路径尾巴、所在设备里有这个词的常用路径；名字开头一样的在前，最多 n 条 */
export function searchPaths(p: Pick<SettingsReposPage, 'items' | 'devices'> | null | undefined, query: string, n = 8): PathHit[] {
  const q: string = query.trim().toLowerCase();
  const terms: SearchTerm[] = searchTerms(query);
  if (!q || !terms.length || !p) return [];
  const scored: [number, SettingsRepoItem][] = [];
  for (const it of p.items ?? []) {
    const name: string = it.name.toLowerCase();
    const place: string = it.device ? `${it.device} ${placeWord(it, p.devices)}`.toLowerCase() : '';
    const extra: string = `${it.note ?? ''}\n${it.tail ?? ''}\n${place}`.toLowerCase();
    const hay: string = `${name}\n${extra}`;
    const s: number = name === q ? 0
      : name.startsWith(q) ? 1
        : name.includes(q) || terms.every((x: SearchTerm) => name.includes(x.text)) ? 2
          : extra.includes(q) || terms.every((x: SearchTerm) => hay.includes(x.text)) ? 3 : -1;
    if (s >= 0) scored.push([s, it]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name));
  return scored.slice(0, n).map(([, it]) => ({
    name: it.name,
    line: [showPlace(p) ? placeWord(it, p.devices) : '', KIND_WORD[kindOf(it)], it.note || tailText(it.tail)].filter(Boolean).join(' · '),
  }));
}

/** ⌘K 搜到的一台设备（B1）：别名在 ?device= 里，点了去工作空间那台 */
export interface DeviceHit {
  alias: string;
  title: string;
  /** 灰字：本机或可写、只读 · 用途 */
  line: string;
}
const ACCESS_WORD: Record<string, string> = { write: '可写', read: '只读' };
/** 名字、别名、用途里有这个词的设备（设置条目 nodes 的 rows；旧 Covey 只有 items 时按 items）；别名或名字开头一样的在前，最多 n 条 */
export function searchDevices(p: SettingsNodesPage | null | undefined, query: string, n = 8): DeviceHit[] {
  const q: string = query.trim().toLowerCase();
  const terms: SearchTerm[] = searchTerms(query);
  if (!q || !terms.length || !p) return [];
  const rows: { alias: string; title: string; note: string; local: boolean; access: string }[] = Array.isArray(p.rows)
    ? p.rows.map((r: SettingsDeviceRow) => ({ alias: r.alias, title: r.title || r.alias, note: r.note ?? '', local: !!r.local, access: r.access ?? '' }))
    : (p.items ?? []).map((it) => ({ alias: it.alias, title: it.title || it.alias, note: '', local: !!it.local, access: '' }));
  const scored: [number, (typeof rows)[number]][] = [];
  for (const r of rows) {
    const a: string = r.alias.toLowerCase();
    const t: string = r.title.toLowerCase();
    const note: string = r.note.toLowerCase();
    const hay: string = `${a} ${t} ${note} ${r.local ? '本机' : ''}`;
    const s: number = a === q || t === q ? 0
      : a.startsWith(q) || t.startsWith(q) ? 1
        : a.includes(q) || t.includes(q) || terms.every((x: SearchTerm) => a.includes(x.text) || t.includes(x.text)) ? 2
          : note.includes(q) || (r.local && '本机'.includes(q)) || terms.every((x: SearchTerm) => hay.includes(x.text)) ? 3 : -1;
    if (s >= 0) scored.push([s, r]);
  }
  scored.sort((x, y) => x[0] - y[0] || Number(y[1].local) - Number(x[1].local) || x[1].alias.localeCompare(y[1].alias));
  return scored.slice(0, n).map(([, r]) => ({
    alias: r.alias,
    title: r.title,
    line: [r.local ? '本机' : ACCESS_WORD[r.access] ?? '', r.title !== r.alias ? r.alias : '', r.note].filter(Boolean).join(' · '),
  }));
}

/** 设置条目里的常用路径页：推了、不是错误条目才算 */
export function reposOf(data: Pick<SettingsData, 'repos'> | null | undefined): SettingsReposPage | null {
  const p: unknown = data?.repos;
  return p && typeof p === 'object' && Array.isArray((p as SettingsReposPage).items) ? (p as SettingsReposPage) : null;
}
/** 设置条目里的设备页 */
export function nodesOf(data: Pick<SettingsData, 'nodes'> | null | undefined): SettingsNodesPage | null {
  const p: unknown = data?.nodes;
  return p && typeof p === 'object' && Array.isArray((p as SettingsNodesPage).items) ? (p as SettingsNodesPage) : null;
}
/** 错误条目（这一块 Covey 没读出来，只有 error、没有 items）的原因；不是错误条目是空串 */
export function errorOf(page: unknown): string {
  if (!page || typeof page !== 'object' || Array.isArray((page as { items?: unknown }).items)) return '';
  const e: unknown = (page as { error?: unknown }).error;
  return typeof e === 'string' ? e : '';
}
