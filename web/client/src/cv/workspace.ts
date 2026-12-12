// 设置里「工作空间」整页（B2，DESIGN 3.1–3.6）的纯函数：链接指到哪一块、主目录一行的事实、产物目录模板（变量写成中文、按天还是每轮、
// 渲染一个例子、校验）、换主目录的横幅和抽屉（检查结果怎么列、两张单选卡哪张能选）、技能和搜索排除、本机与设备按机器分组（本机第一，
// 其余按设备名单的顺序，不在名单里的单列一张）和每台的折叠、历史一行怎么写。
// 不碰 DOM、只引类型：测试直接导入（scripts/workspace.test.mjs）。AGENTS.md 文档块的切块、拼回、对比、合并在 homeDoc.ts。
import type {
  HomeCheck, HomeConfig, HomeFileLog, HomeSnapshot, HomeSwitch, SettingsDeviceRow, SettingsHomePage, SettingsNodesPage,
  SettingsRepoItem, SettingsReposPage,
} from '@shared/api.interface';

/* ---------- 链接指到哪一块（?at=、?path=、?device=、?change=home） ---------- */
/** 页面上各块的 id：?at=home|agents|rules|turns|skills|devices 滚到那一块（rules、turns 是 v57 的角色规则和页首「这一轮会带什么」） */
export const AT_IDS: Record<string, string> = {
  home: 'ws-home', agents: 'ws-agents', rules: 'ws-rules', turns: 'ws-turns', skills: 'ws-skills', devices: 'ws-devices',
};
export const pathId = (name: string): string => `ws-path-${name}`;
export const machineId = (alias: string): string => `ws-mach-${alias}`;
/** ?at=suggest：先去 AGENTS.md 建议（在 AGENTS.md 一块顶上），没有就去路径建议（在本机与设备块头下面），都没有去 AGENTS.md 一块 */
export function targetOf(link: { path: string; device: string; at: string }, has: { env: boolean; path: boolean }): string {
  if (link.path) return pathId(link.path);
  if (link.device) return machineId(link.device);
  if (link.at === 'suggest') return has.env ? 'ws-suggest-env' : has.path ? 'ws-suggest-path' : AT_IDS.agents;
  return AT_IDS[link.at] ?? '';
}
/** ?change=home 打开「更改主目录」抽屉 */
export const wantsDrawer = (query: { get: (k: string) => string | null }): boolean => query.get('change') === 'home';

/* ---------- 主目录 ---------- */
export const KIND_WORD: Record<SettingsHomePage['kind'], string> = { seeded: 'Covey 新建', adopted: '已有目录' };
/** 2.3 TB、512 GB（两位有效数字，1024 进位） */
export function bytesWord(n: number | null | undefined): string {
  if (typeof n !== 'number' || !Number.isFinite(n) || n < 0) return '';
  const units: string[] = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let v: number = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  const s: string = v >= 100 || i === 0 ? String(Math.round(v)) : v >= 10 ? v.toFixed(0) : v.toFixed(1).replace(/\.0$/u, '');
  return `${s} ${units[i]}`;
}
/** 路径下面那一行小字：可写 · 磁盘剩余 2.1 TB · 3 个话题在做（状态词照名词表） */
export function homeFacts(home: Pick<SettingsHomePage, 'can' | 'free'>, running: number): string {
  return [
    home.can.edit ? '可写' : '没有写权限',
    home.free ? `磁盘剩余 ${bytesWord(home.free.bytes)}` : '',
    running > 0 ? `${running} 个话题在做` : '',
  ].filter(Boolean).join(' · ');
}

/* ---------- 产物目录模板（home.json） ---------- */
/** 模板里的变量，页面上写成中文淡色块 */
export const VAR_WORDS: Record<string, string> = { home: '主目录', date: '日期', no: '话题号', slug: '短名', topic8: '话题 8 位', run: '这一轮' };
/** 改名前的写法（{话题8位}）照样认 */
const OLD_VAR_WORDS: Record<string, string> = { 话题8位: 'topic8' };
export const TEMPLATE_VARS: readonly string[] = ['home', 'date', 'no', 'slug', 'topic8', 'run'];
const TEMPLATE_MAX = 300;
export interface TplPart { text: string; v?: string }
/** 模板拆成字和变量：{home}/tasks/{date} → [主目录][/tasks/][日期]；不认识的 {x} 原样当字 */
export function templateParts(t: string): TplPart[] {
  const out: TplPart[] = [];
  const re = /\{([^{}]*)\}/gu;
  let last = 0;
  for (let m = re.exec(t); m; m = re.exec(t)) {
    if (!TEMPLATE_VARS.includes(m[1])) continue;
    if (m.index > last) out.push({ text: t.slice(last, m.index) });
    out.push({ text: VAR_WORDS[m[1]], v: m[1] });
    last = m.index + m[0].length;
  }
  if (last < t.length) out.push({ text: t.slice(last) });
  return out;
}
const pad = (n: number): string => String(n).padStart(2, '0');
const ymd = (d: Date): string => `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}`;
/** 产物目录一个例子（演示的话题：T12「login-page」）：按天分一层时 {run} 是日期，每轮一层时是 日期-时分-任务前 4 位 */
export function templateExample(t: string, o: { home: string; scope: HomeConfig['run_scope']; now: number }): string {
  const d = new Date(o.now * 1000);
  const run: string = o.scope === 'turn' ? `${ymd(d)}-${pad(d.getHours())}${pad(d.getMinutes())}-ab12` : ymd(d);
  const vals: Record<string, string> = { home: o.home.replace(/\/+$/u, ''), date: ymd(d), no: '12', slug: 'login-page', topic8: 'a1b2c3d4', run };
  return t.replace(/\{([^{}]*)\}/gu, (all: string, k: string) => vals[k] ?? all);
}
/** 例子里主目录换成 …，免得一行被长路径占满 */
export const shortExample = (example: string, home: string): string => {
  const h: string = home.replace(/\/+$/u, '');
  return h && example.startsWith(`${h}/`) ? `…${example.slice(h.length)}` : example;
};
export const SCOPE_WORDS: Record<HomeConfig['run_scope'], string> = {
  topic_day: '同一话题同一天的几轮输出放在同一个目录',
  turn: '每一轮的输出单独放一个目录',
};
export const SCOPE_OPTIONS: { value: HomeConfig['run_scope']; text: string }[] = [
  { value: 'topic_day', text: '每天一个目录' },
  { value: 'turn', text: '每轮一个目录' },
];
export const CACHE_WORDS: Record<'on' | 'off', string> = {
  on: '缓存和临时文件放在各话题产物目录里，不占系统盘，话题结束后可一起删掉',
  off: '使用系统默认目录（~/.cache、/tmp）',
};
/** 模板哪里不对（照 Covey core/home_files.py check_template）；没问题是空串 */
export function templateError(value: string, runs: boolean): string {
  const v: string = value.trim();
  const label: string = runs ? '产物目录' : '脚本目录';
  if (!v) return `${label}不能为空`;
  if (Array.from(v).length > TEMPLATE_MAX || /[\r\n\t]/u.test(v)) return `${label}只能写一行，最多 ${TEMPLATE_MAX} 字`;
  if (!v.startsWith('{home}/')) return '要以 {主目录}/ 开头，产物只能放在主目录下';
  const names: string[] = Array.from(v.matchAll(/\{([^{}]*)\}/gu), (m: RegExpMatchArray) => m[1]);
  const bad: string | undefined = names.find((n: string) => !TEMPLATE_VARS.includes(n));
  if (bad !== undefined) return `不认识变量 {${bad}}，可用的有 ${TEMPLATE_VARS.map((n: string) => `{${VAR_WORDS[n]}}`).join(' ')}`;
  if (names.filter((n: string) => n === 'home').length > 1) return '{主目录} 只能用一次';
  if (v.split('/').some((seg: string, i: number) => i > 0 && (seg === '..' || seg === '.' || (seg === '' && i < v.split('/').length - 1)))) return '路径里不能有 ..、. 或空的一级';
  if (!names.includes('no') && !names.includes('topic8')) return '要包含 {话题号} 或 {话题 8 位}，每个话题才有自己的目录';
  if (runs && !v.endsWith('/{run}')) return '产物目录要以 /{这一轮} 结尾';
  if (!runs && names.includes('run')) return '脚本目录不能带 {这一轮}';
  return '';
}
/** 页面上写模板：用户看到的是中文变量，存的是 {home} 这种；输入框里两种都认（{主目录} → {home}） */
export function templateIn(s: string): string {
  let out: string = s;
  for (const [k, w] of Object.entries(VAR_WORDS)) out = out.split(`{${w}}`).join(`{${k}}`);
  for (const [w, k] of Object.entries(OLD_VAR_WORDS)) out = out.split(`{${w}}`).join(`{${k}}`);
  return out;
}
export function templateOut(s: string): string {
  return s.replace(/\{([^{}]*)\}/gu, (all: string, k: string) => (VAR_WORDS[k] ? `{${VAR_WORDS[k]}}` : all));
}
/** 改产物目录要发的 home_config：只带变了的几项；都没变是 null。没配过 home.json 的（configured=false）几项都带上，Covey 新建一份 */
export function configPayload(cur: HomeConfig, d: { runs: string; sessions: string; scope: HomeConfig['run_scope'] }): Record<string, unknown> | null {
  const runs: string = templateIn(d.runs.trim());
  const sessions: string = templateIn(d.sessions.trim());
  if (templateError(runs, true) || templateError(sessions, false)) return null;
  const p: Record<string, unknown> = { what: 'home_config' };
  if (runs !== cur.runs_template || !cur.configured) p.runs_template = runs;
  if (sessions !== cur.sessions_template || !cur.configured) p.sessions_template = sessions;
  if (d.scope !== cur.run_scope || !cur.configured) p.run_scope = d.scope;
  return Object.keys(p).length > 1 ? p : null;
}

/* ---------- 换主目录：页首横幅（v54 home.switch） ---------- */
export type BannerAct = 'cancel' | 'ok' | 'retry' | 'wait';
export interface Banner { tone: 'run' | 'done' | 'fail' | 'wait'; text: string; acts: BannerAct[] }
const secs = (n: number): string => (n < 60 ? `${Math.max(0, Math.round(n))} 秒` : `${Math.round(n / 60)} 分钟`);
/** 横幅：checked（只是检查过）不画；等空闲可取消；重启中没有按钮；完成「知道了」；换回了「再试一次」「知道了」；等太久「再等等」「取消」 */
export function switchBanner(sw: HomeSwitch | null | undefined, now: number): Banner | null {
  if (!sw || sw.state === 'checked') return null;
  const waited: string = sw.since ? `（已等 ${secs(now - sw.since)}）` : '';
  switch (sw.state) {
    case 'queued':
    case 'waiting':
      return { tone: 'run', text: `正在换主目录到 ${sw.to}：${sw.waiting.length ? `等${sw.waiting.join('、')}` : '等会被重启打断的任务做完'}${waited}`, acts: ['cancel'] };
    case 'preparing':
    case 'restarting':
    case 'verifying':
      return { tone: 'run', text: '正在重启 Covey，十几秒后自动刷新', acts: [] };
    case 'done':
      return { tone: 'done', text: `主目录已换成 ${sw.to}，在做的话题留在原目录做完`, acts: ['ok'] };
    case 'rolled_back':
      return { tone: 'fail', text: `没换成，已换回 ${sw.from}${sw.error ? `：${sw.error}` : ''}`, acts: ['retry', 'ok'] };
    case 'failed':
      return { tone: 'fail', text: `没换成，主目录没变${sw.error ? `：${sw.error}` : ''}`, acts: ['retry', 'ok'] };
    case 'timeout':
      return { tone: 'wait', text: `等了 10 分钟仍有任务会被打断，暂时没换${sw.error ? `（${sw.error}）` : ''}`, acts: ['wait', 'cancel'] };
    case 'cancelled':
      return { tone: 'done', text: `已取消，主目录没换${sw.error ? `：${sw.error}` : ''}`, acts: ['ok'] };
    default:
      return null;
  }
}
export const BANNER_ACT_WORDS: Record<BannerAct, string> = { cancel: '取消', ok: '知道了', retry: '再试一次', wait: '再等等' };
/** 横幅在不在“动”：等空闲、重启中（页面这时勤一点取设置） */
export const switching = (sw: HomeSwitch | null | undefined): boolean =>
  !!sw && ['queued', 'waiting', 'preparing', 'restarting', 'verifying'].includes(sw.state);

/* ---------- 换主目录：抽屉 ---------- */
export interface CheckRow { tone: 'ok' | 'bad' | 'info'; text: string }
const OK_WORDS: { keys: string[]; text: string }[] = [
  { keys: ['absolute', 'home_dir', 'system'], text: '是绝对路径，不是 /、家目录或系统目录' },
  { keys: ['data', 'install'], text: '不在 Covey 的数据目录和安装目录里' },
  { keys: ['parent', 'writable'], text: 'Covey 有写权限' },
];
/** 检查结果一条一行：没通过的红叉写原因；通过的几条并成三行绿勾；目录是什么样、是不是 git 仓库、剩多少空间是蓝色说明（不拦） */
export function checkRows(c: HomeCheck | null | undefined): CheckRow[] {
  if (!c) return [];
  const out: CheckRow[] = [];
  const by: Record<string, { ok: boolean; words: string }> = {};
  for (const it of c.items) by[it.key] = it;
  for (const g of OK_WORDS) {
    const seen = g.keys.filter((k: string) => by[k]);
    if (seen.length && seen.every((k: string) => by[k].ok)) out.push({ tone: 'ok', text: g.text });
  }
  for (const it of c.items) if (!it.ok) out.push({ tone: 'bad', text: it.words || '没通过' });
  const f = c.facts;
  if (c.items.every((it) => it.key !== 'absolute' || it.ok) && c.items.length > 1) {
    const has = (b: boolean, what: string): string => `${b ? '有' : '没有'} ${what}`;
    if (!f.exists) out.push({ tone: 'info', text: '目录还不存在，保存后由 Covey 创建' });
    else if (f.empty) out.push({ tone: 'info', text: '目录是空的' });
    else out.push({ tone: 'info', text: `目录已存在，最上层有 ${f.entries} 项，${has(f.agents, 'AGENTS.md')}，${has(f.claude, 'CLAUDE.md')}${f.seeded ? '，是 Covey 建过的主目录' : ''}` });
    if (f.git) out.push({ tone: 'info', text: '这是一个 git 仓库，主目录最好设成放仓库的上一级目录' });
    if (typeof f.free === 'number') out.push({ tone: 'info', text: `磁盘剩余 ${bytesWord(f.free)}` });
  }
  return out;
}
export interface ModeChoice { seed: boolean; adopt: boolean; pick: 'seed' | 'adopt' | null; why: string }
/** 两张单选卡哪张能选（照 Covey app/launch/home_switch.py mode_refusal）：不存在、空的或已有 .covey-home 的能新建，已存在的能接管；
 *  按检查结果自动选（能新建就新建，不然接管），选不了的那张变淡，下面一行写为什么 */
export function modeChoice(c: HomeCheck | null | undefined): ModeChoice {
  if (!c || !c.ok) return { seed: false, adopt: false, pick: null, why: '' };
  const f = c.facts;
  const seed: boolean = !f.exists || f.empty || f.seeded;
  const adopt: boolean = f.exists;
  const pick: 'seed' | 'adopt' | null = seed && (!f.exists || f.empty || f.seeded) ? 'seed' : adopt ? 'adopt' : null;
  const why: string = !seed ? '这个目录不是空的，只能接管。' : !adopt ? '目录还不存在，只能由 Covey 新建。' : '';
  return { seed, adopt, pick, why };
}
/** 重启提示（固定在按钮上方）：在跑的话题在原目录跑完 */
export function restartWords(running: number): string {
  return `${running > 0 ? `在做的 ${running} 个话题留在原目录做完，` : ''}之后新开的话题从新目录启动。重启时飞书和网页会断开几秒；新目录启动不了会自动换回。`;
}
/** 抽屉底部左边那句：检查中；检查没通过写“路径不对，先改路径”；这个部署换不了写为什么；检查过多久 */
export function drawerFoot(o: { input: string; checking: boolean; check: HomeCheck | null; at: number; now: number; can: boolean; why: string }): string {
  if (!o.input.trim()) return o.can ? '填写新的主目录' : o.why || '这个部署不支持在网页上换主目录';
  if (o.checking) return '检查中…';
  if (o.check && !o.check.ok) return '路径不对，先改路径';
  if (!o.can) return o.why || '这个部署不支持在网页上换主目录';
  if (!o.check) return '';
  return `已检查 · ${o.now - o.at < 5 ? '刚刚' : `${Math.round(o.now - o.at)} 秒前`}`;
}

/* ---------- 技能和搜索排除 ---------- */
export const SKILLS_SHOWN = 60;
export interface IgnoreLine { text: string; comment: boolean }
export const ignoreLines = (text: string): IgnoreLine[] =>
  text.replace(/\n$/u, '').split('\n').map((t: string) => ({ text: t, comment: /^\s*#/u.test(t) }));

/* ---------- 本机与设备：按机器分组 ---------- */
export interface Machine {
  /** 本机是 ''，设备是别名，不在名单里的那一张是 '?' */
  alias: string;
  title: string;
  local: boolean;
  /** 不在设备名单里的路径（单列一张橙头卡） */
  orphan: boolean;
  row: SettingsDeviceRow | null;
  paths: SettingsRepoItem[];
}
const LOCAL_TITLE = '本机';
/** 一台机器一张卡：本机排第一（设备页 rows 里 local 的那行；没有就只画名字），其余按设备名单（rows）的顺序；
 *  常用路径按 device 分到各台（'' 是本机），device 不在名单里的并成最后一张「不在设备名单里」 */
export function machines(nodes: SettingsNodesPage | null | undefined, repos: SettingsReposPage | null | undefined): Machine[] {
  const rows: SettingsDeviceRow[] = Array.isArray(nodes?.rows) ? nodes.rows : [];
  const localRow: SettingsDeviceRow | null = rows.find((r: SettingsDeviceRow) => r.local) ?? null;
  const out: Machine[] = [{ alias: '', title: localRow?.title || LOCAL_TITLE, local: true, orphan: false, row: localRow, paths: [] }];
  for (const r of rows) if (!r.local) out.push({ alias: r.alias, title: r.title || r.alias, local: false, orphan: false, row: r, paths: [] });
  // 旧 Covey（没有 rows）：监控节点一台一行，只有名字
  if (!Array.isArray(nodes?.rows)) {
    for (const n of nodes?.items ?? []) if (!n.local) out.push({ alias: n.alias, title: n.title || n.alias, local: false, orphan: false, row: null, paths: [] });
  }
  const by = new Map<string, Machine>(out.map((m: Machine) => [m.alias, m]));
  const lost: SettingsRepoItem[] = [];
  for (const it of repos?.items ?? []) {
    const m: Machine | undefined = by.get(it.device ?? '');
    if (m) m.paths.push(it);
    else lost.push(it);
  }
  if (lost.length) out.push({ alias: '?', title: '不在设备名单里', local: false, orphan: true, row: null, paths: lost });
  return out;
}
/** 块头：本机与设备 · 3 台 · 6 条常用路径 */
export function machinesHead(ms: Machine[]): string {
  const n: number = ms.filter((m: Machine) => !m.orphan).length;
  const p: number = ms.reduce((s: number, m: Machine) => s + m.paths.length, 0);
  return `${n} 台 · ${p} 条常用路径`;
}
/** 一台超过 FOLD_AT 条时收起，露前 FOLD_AT 条 */
export const FOLD_AT = 8;
export interface Folded { shown: SettingsRepoItem[]; hidden: number; frozen: SettingsRepoItem[] }
/** 已冻结的另折成一行；其余超过 FOLD_AT 条时（没展开）只露前 FOLD_AT 条。focus 是链接指到的那条：它被收着就整台展开 */
export function foldPaths(paths: SettingsRepoItem[], o: { open: boolean; frozenOpen: boolean; focus?: string }): Folded {
  const live: SettingsRepoItem[] = paths.filter((p: SettingsRepoItem) => p.status !== 'frozen');
  const frozen: SettingsRepoItem[] = paths.filter((p: SettingsRepoItem) => p.status === 'frozen');
  const hit: boolean = !!o.focus && live.findIndex((p: SettingsRepoItem) => p.name === o.focus) >= FOLD_AT;
  const fz: boolean = o.frozenOpen || (!!o.focus && frozen.some((p: SettingsRepoItem) => p.name === o.focus));
  const open: boolean = o.open || hit || live.length <= FOLD_AT;
  const shown: SettingsRepoItem[] = open ? live : live.slice(0, FOLD_AT);
  return { shown: fz ? [...shown, ...frozen] : shown, hidden: live.length - shown.length, frozen: fz ? [] : frozen };
}
/** 一台的路径小标题：本机上的常用路径 · 4 */
export const pathsTitle = (m: Pick<Machine, 'local' | 'title' | 'orphan'>, n: number): string =>
  `${m.orphan ? '这些常用路径' : m.local ? '本机上的常用路径' : `${m.title} 上的常用路径`} · ${n}`;
/** 本机那一行事实：主目录在这台机器上 · 监控更新于 1 分钟前（刚刚的写“监控刚刚更新”） */
export function localFacts(r: SettingsDeviceRow | null, now: number, agoOf: (sec: number | null | undefined, now: number) => string): string {
  const at: number | null | undefined = r?.node?.now?.at;
  const ago: string = at ? agoOf(at, now) : '';
  return ['主目录在这台机器上', !ago ? '' : ago === '刚刚' ? '监控刚刚更新' : `监控更新于 ${ago}`].filter(Boolean).join(' · ');
}
/** 一行路径的标签（按机器分组了，不再写在哪台）：类型、状态 */
export function pathTags(it: SettingsRepoItem): { text: string; tone: 'queued' | 'result' | 'stopped' }[] {
  const kind: string = it.kind === 'dir' ? '目录' : '仓库';
  const st: string = { active: '可用', readonly: '只读', frozen: '已冻结' }[it.status] ?? it.status;
  return [{ text: kind, tone: 'queued' }, { text: st, tone: it.status === 'active' ? 'result' : it.status === 'frozen' ? 'stopped' : 'queued' }];
}
/** 仓库 AGENTS.md 预览：前 n 行，和共几行 */
export function peekLines(p: { head: string; lines: number } | null | undefined, n = 12): { lines: string[]; total: number } {
  if (!p) return { lines: [], total: 0 };
  return { lines: p.head.replace(/\n$/u, '').split('\n').slice(0, n), total: p.lines };
}
/** 本机卡底部可清理的 worktree：多于 PRUNE_SHOWN 个时只露前几个，其余「再看 N 个」（现网常有几十个结束了的话题留下的） */
export const PRUNE_SHOWN = 3;
export function pruneShown<T>(list: readonly T[], open: boolean): { shown: T[]; more: number } {
  const shown: T[] = open || list.length <= PRUNE_SHOWN ? [...list] : list.slice(0, PRUNE_SHOWN);
  return { shown, more: list.length - shown.length };
}
export const EMPTY_PATHS = '这台机器还没有常用路径；话题用到这里的目录时会提示添加。';
export const NO_MONITOR = '还没装监控节点，暂时看不到资源用量';
export const NO_SECRETS = '网页不存密码和私钥，远端设备需配好 SSH 免密登录。';

/* ---------- 历史 ---------- */
export interface HistoryRow { name: string; at: number; size: number; added: number; removed: number; op: string }
/** 历史一行一份快照（新的在前，最多 30 份）：几点存的、多大、那次保存加减了几行（log.jsonl 里存下它的那一行） */
export function historyRows(snaps: HomeSnapshot[] | undefined, log: HomeFileLog[] | undefined, file: string): HistoryRow[] {
  const by = new Map<string, HomeFileLog>();
  for (const e of log ?? []) if (e.file === file && e.snapshot && !by.has(e.snapshot)) by.set(e.snapshot, e);
  return (snaps ?? []).slice(0, 30).map((s: HomeSnapshot) => {
    const e: HomeFileLog | undefined = by.get(s.name);
    return { name: s.name, at: s.at, size: s.size, added: e?.added ?? 0, removed: e?.removed ?? 0, op: e?.op ?? '' };
  });
}
/** 11-30 02:14 */
export function whenWord(sec: number): string {
  const d = new Date(sec * 1000);
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export const historyLine = (r: HistoryRow): string =>
  [`${whenWord(r.at)} ${r.op === 'restore' ? '换回前' : '修改前'}的版本`, bytesWord(r.size), r.added || r.removed ? `改动 +${r.added} −${r.removed}` : ''].filter(Boolean).join(' · ');

/** 工作空间首屏等待记忆建议的兜底上限（毫秒）：超过后直接先画页面，建议条到达再出现 */
export const REVIEW_WAIT_MS = 1500;

/** 工作空间首屏是否仍在等待数据：只等设置、主目录文件，以及 v43 模式下尚未超时的待确认建议 */
export function workspaceLoading(o: {
  settingsLoading: boolean;
  hasHome: boolean;
  filesLoading: boolean;
  memoryMode: string;
  reviewLoading: boolean;
  reviewTimedOut: boolean;
}): boolean {
  return o.settingsLoading || (o.hasHome && o.filesLoading) || (o.memoryMode === 'v43' && o.reviewLoading && !o.reviewTimedOut);
}
