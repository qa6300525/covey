/* 「账号与额度」（数据约定 v42，Covey 推的设置条目 quota）：从条目算出表里每一格写什么、颜色、旧不旧，折起来的来源一行写什么，
 * 侧栏胶囊说什么。纯函数，单测在 scripts/quota.test.mjs。时间都是秒；重置、恢复和读数的时刻都按上海时区写几月几号几点几分（11月27日 03:30）。 */
import type { QuotaAccount, QuotaData, QuotaPool, QuotaResponse, QuotaSource, QuotaWindow } from '@shared/api.interface';
import { canDo } from './webOps';

/** 设置页里的页签；Covey 有额度来源才有（4 字菜单名，与运行与系统分组对齐） */
export const QUOTA_TAB = { key: 'quota', label: '账号额度' } as const;

/** 剩余不到这个比例就红 */
export const TIGHT = 0.2;
/** 剩余不超过这个比例算用完（agy 的口径：1% 以下） */
export const SPENT = 0.01;

/** 这个 Covey 有「账号与额度」：认 quota_refresh 操作，也推过来源 */
export const quotaOn = (ops: readonly string[] | null | undefined, r: QuotaResponse | null | undefined): boolean =>
  canDo(ops, 'quota_refresh') && (r?.data?.sources?.length ?? 0) > 0;

const TZ = 'Asia/Shanghai';
const STAMP = new Intl.DateTimeFormat('en-US', { timeZone: TZ, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

/** 一个时刻怎么写：上海时间的几月几号几点几分（11月27日 03:30）。当天、跨天、周窗口一个写法，一眼看清哪天几点
 * （用户 11-27：刷新时刻要写几月几号几点几分）；不看运行它的机器在哪个时区；没有是空串 */
export function whenWords(sec: number): string {
  if (!(sec > 0)) return '';
  const part: Record<string, string> = {};
  for (const p of STAMP.formatToParts(new Date(sec * 1000))) part[p.type] = p.value;
  return `${part.month}月${part.day}日 ${part.hour}:${part.minute}`;
}

/** “6 小时前”这样的话，悬停说读数多旧 */
export function agoWords(sec: number, now: number): string {
  const s: number = Math.max(0, now - sec);
  if (s < 90) return '刚刚';
  if (s < 5400) return `${Math.round(s / 60)} 分钟前`;
  if (s < 36 * 3600) return `${Math.round(s / 3600)} 小时前`;
  return `${Math.round(s / 86400)} 天前`;
}

/** 距离未来重置或恢复时刻还剩多久（如“剩约 18 分钟”“剩约 2 小时 15 分”）；已过期或未知返回空串 */
export function leftWords(resetAt: number, now: number): string {
  if (!(resetAt > 0) || resetAt <= now) return '';
  const diff: number = Math.round(resetAt - now);
  if (diff < 60) return '剩不到 1 分钟';
  const totalMin: number = Math.round(diff / 60);
  if (totalMin < 60) return `剩约 ${totalMin} 分钟`;
  if (totalMin < 24 * 60) {
    const h: number = Math.floor(totalMin / 60);
    const m: number = totalMin % 60;
    return m > 0 ? `剩约 ${h} 小时 ${m} 分` : `剩约 ${h} 小时`;
  }
  const totalHours: number = Math.round(diff / 3600);
  const d: number = Math.floor(totalHours / 24);
  const h: number = totalHours % 24;
  return h > 0 ? `剩约 ${d} 天 ${h} 小时` : `剩约 ${d} 天`;
}

/** 一格：none 读不到（写“—”、不画条）；out 用完；bar 画条；pct 是剩余百分比（0~100）；at 是时刻或“N 个号平均” */
export interface Cell {
  kind: 'none' | 'out' | 'bar';
  pct: number | null;
  at: string;
  /** 用完或冷却中且恢复时刻在未来时，补充距离恢复的剩余时长（如“剩约 18 分钟”） */
  left?: string;
  stale: boolean;
  tight: boolean;
  /** 号现在用不了（另一个窗口用完、冷却中）：这一格只是窗口本身的读数，灰色，平均里按 0 算（用户 11-29：用完的号别当 100% 算） */
  off: boolean;
  /** 悬停：这个数怎么来的、读数是什么时候的、为什么写“—” */
  title: string;
}
const NONE = (title = '', at = ''): Cell => ({ kind: 'none', pct: null, at, stale: false, tight: false, off: false, title });

/** 表里的列：一种窗口一列（数据约定 v42 的 kind；other 不画） */
export type QuotaCol = '5h' | '7d' | 'day';
const COLS: readonly QuotaCol[] = ['5h', '7d', 'day'];
const KIND_WORDS: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '周', day: '日' };
/** 表头：一列一种窗口 */
export const COL_HEAD: Record<QuotaCol, string> = { '5h': '5 小时剩余', '7d': '周剩余', day: '日剩余' };
const isCol = (kind: string): kind is QuotaCol => (COLS as readonly string[]).includes(kind);
const pctOf = (left: number): number => Math.round(left * 100);

/** 同一种窗口有几个（网关的“Fable 周”和“周”）取剩得最少的；都读不到取第一个 */
export function pickWindow(pool: QuotaPool, kind: QuotaCol): QuotaWindow | null {
  const of: QuotaWindow[] = pool.windows.filter((w: QuotaWindow) => w.kind === kind);
  const read: QuotaWindow[] = of.filter((w: QuotaWindow) => w.left !== null);
  if (read.length) return read.reduce((a: QuotaWindow, b: QuotaWindow) => ((b.left as number) < (a.left as number) ? b : a));
  return of[0] ?? null;
}

/** 这个池因为 state 用完，该写在哪一列：读数里已经用完的那个窗口，没有就写在它的第一列（只有日窗口的写在日那一列，别的写在 5 小时那一列） */
function outKind(pool: QuotaPool): QuotaCol | null {
  if (pool.state !== 'spent' && pool.state !== 'cooling') return null;
  const spent: QuotaWindow | undefined = pool.windows.find((w: QuotaWindow) => isCol(w.kind) && w.left !== null && w.left <= SPENT);
  return spent ? (spent.kind as QuotaCol) : poolCols(pool)[0] ?? '5h';
}

/** 一个池有读数的列，按表头的顺序 */
const poolCols = (pool: QuotaPool): QuotaCol[] => COLS.filter((k: QuotaCol) => pool.windows.some((w: QuotaWindow) => w.kind === k));

/** v62：Harness 自己的账号池（rotates：一个号用完 Harness 自己换下一个，现在是 Antigravity）。
 * compat(v62 之前的 Covey 不推 rotates)：没有这个键时按 kind 为 agy 认；retire when 在用的 Covey 都报到 ≥ v62（版本握手），再预告一个版本后删 */
export const rotatesOf = (source: QuotaSource): boolean => source.rotates ?? source.kind === 'agy';

/** 一个来源画哪几列：它的号有哪几种窗口。Harness 的账号池、网关和一个窗口都没有的来源照旧是 5 小时、周 */
export function colsOf(source: QuotaSource): QuotaCol[] {
  const has: QuotaCol[] = COLS.filter((k: QuotaCol) => source.accounts.some((a: QuotaAccount) => a.pools.some((p: QuotaPool) => p.windows.some((w: QuotaWindow) => w.kind === k))));
  if (rotatesOf(source) || source.kind === 'gateway' || !has.length || has.includes('5h') || has.includes('7d')) return ['5h', '7d'];
  return has;
}

/** 一张表：几列、哪几个来源 */
export interface QuotaTable {
  cols: QuotaCol[];
  sources: QuotaSource[];
}

/** 来源分到几张表：列一样的放一张，先 5 小时和周那张（原来的表），再只有日窗口的那张；空的表不画 */
export function tablesOf(sources: readonly QuotaSource[]): QuotaTable[] {
  const tables: QuotaTable[] = [];
  for (const s of sources) {
    const cols: QuotaCol[] = colsOf(s);
    const same: QuotaTable | undefined = tables.find((t: QuotaTable) => t.cols.join() === cols.join());
    if (same) same.sources.push(s);
    else tables.push({ cols, sources: [s] });
  }
  const order = (t: QuotaTable): number => (t.cols.includes('5h') ? 0 : 1);
  return tables.sort((a: QuotaTable, b: QuotaTable) => order(a) - order(b));
}

/** 号（池）现在能不能用：yes 能用；no 用不了（用完、冷却、暂停、要重新登录、到期），平均里按 0 算；unknown 读不到，不算进平均。
 * 能不能用由来源判断（网关有保留线、保护线），页面不从百分比推 */
export function usableOf(a: QuotaAccount, pool: QuotaPool | undefined): 'yes' | 'no' | 'unknown' {
  if (a.state === 'login_required' || a.state === 'paused' || a.state === 'expired') return 'no';
  const state: string = pool?.state ?? a.state;
  if (state === 'ok') return 'yes';
  return state === 'unknown' ? 'unknown' : 'no';
}

/** 号为什么用不了，一句话：“周用完，12月1日 03:02 恢复”“冷却中，11月29日 02:00 恢复”“要重新登录”；能用是空串 */
export function offWords(a: QuotaAccount, pool: QuotaPool | undefined): string {
  if (a.state === 'login_required') return '要重新登录';
  if (a.state === 'paused') return '已暂停';
  if (a.state === 'expired') return '已到期';
  const state: string = pool?.state ?? a.state;
  const back: number = pool?.available_at ?? a.available_at ?? 0;
  const when: string = back ? `，${whenWords(back)} 恢复` : '';
  if (state === 'spent') {
    const k: QuotaCol | null = pool ? outKind(pool) : null;
    const spentRead: boolean = !!pool && pool.windows.some((w: QuotaWindow) => w.kind === k && w.left !== null && w.left <= SPENT);
    return `${spentRead && k ? (k === 'day' ? '今日额度' : KIND_WORDS[k]) : '额度'}用完${when}`;
  }
  if (state === 'cooling') return `冷却中${when}`;
  if (state === 'paused') return '已暂停';
  if (state === 'login_required') return '要重新登录';
  if (state === 'expired') return '已到期';
  return '';
}

/** 悬停里一个窗口一行：“周 剩 9%，11月30日 19:59 重置，用到 99% 停派”；同一种窗口有几个（周、Fable 周）都列出来 */
function windowLines(pool: QuotaPool, kind: QuotaCol): string[] {
  return pool.windows
    .filter((w: QuotaWindow) => w.kind === kind)
    .map((w: QuotaWindow) => {
      const name: string = w.label || KIND_WORDS[kind];
      if (w.left === null) return `${name} 读不到`;
      const parts: string[] = [`${name} 剩 ${pctOf(w.left)}%`];
      if (w.resets_at) parts.push(`${whenWords(w.resets_at)} 重置`);
      else if (w.left >= 0.995) parts.push('尚未开始计时');
      if (w.ceiling !== undefined && w.ceiling > 0 && w.ceiling < 1) parts.push(`用到 ${pctOf(w.ceiling)}% 停派`);
      return parts.join('，');
    });
}

/** 来源的读数比 ttl 的两倍还旧：表里整份写“—”（数字可能早就不对了），组名下一行说停在几点、为什么 */
const isOld = (source: QuotaSource, now: number): boolean => source.collected_at > 0 && now - source.collected_at > 2 * source.ttl;
const OLD = (source: QuotaSource, now: number): Cell => NONE(`读数停在 ${whenWords(source.collected_at)}（${agoWords(source.collected_at, now)}），太旧不显示`);

/** 同一模型池里是否有另一个未重置的窗口已经用完：用于给未耗尽的伴生窗口（如周已用完时的 5 小时 100%）标灰提示受限。 */
function poolOtherSpentWords(pool: QuotaPool, kind: QuotaCol, now: number, checkedFallback: number): string {
  for (const k of poolCols(pool)) {
    if (k === kind) continue;
    const ow: QuotaWindow | null = pickWindow(pool, k);
    if (!ow || ow.left === null || ow.left > SPENT) continue;
    const oChecked: number = ow.checked_at ?? checkedFallback;
    if (ow.resets_at && ow.resets_at <= now && oChecked < ow.resets_at) continue;
    const when: string = ow.resets_at ? `，${whenWords(ow.resets_at)} 恢复` : '';
    return `${k === 'day' ? '今日额度' : KIND_WORDS[k]}用完${when}`;
  }
  return '';
}

export function cellOf(source: QuotaSource, pool: QuotaPool, kind: QuotaCol, now: number, account?: QuotaAccount): Cell {
  const w: QuotaWindow | null = pickWindow(pool, kind);
  const out: boolean = outKind(pool) === kind;
  if (isOld(source, now)) return OLD(source, now);
  const back: number = pool.available_at ?? w?.resets_at ?? 0;
  if (!w || w.left === null) {
    if (out) {
      const left: string = back ? leftWords(back, now) : '';
      return {
        kind: 'out',
        pct: 0,
        at: back ? `${whenWords(back)} 恢复` : '',
        ...(left ? { left } : {}),
        stale: false,
        tight: false,
        off: false,
        title: back && left ? `${whenWords(back)} 恢复（${left}）` : '',
      };
    }
    return NONE(w ? '读不到' : `没有${KIND_WORDS[kind]}窗口的读数`);
  }
  const checked: number = w.checked_at ?? source.collected_at;
  if (!out && w.resets_at && w.resets_at <= now && checked < w.resets_at) {
    return NONE(`${whenWords(w.resets_at)} 已重置，还没有新读数（重置前剩 ${pctOf(w.left)}%）`, '已重置');
  }
  // v84 stale：这次读取降级或失败，表里是更早一次的读数
  const stale: boolean = source.failing || source.stale === true || (checked > 0 && now - checked > source.stale_after);
  const lines: string[] = windowLines(pool, kind);
  const why: string = source.failing ? '，上次读取失败' : source.stale ? '，最近一次读取降级' : '';
  if (stale) lines.push(checked > 0 ? `${agoWords(checked, now)}的读数（${whenWords(checked)}）${why}` : '上次读取失败');
  if (out || w.left <= SPENT) {
    const at: number = pool.available_at ?? w.resets_at ?? 0;
    const left: string = at ? leftWords(at, now) : '';
    if (left) lines.push(`冷却预计 ${whenWords(at)} 恢复（${left}）`);
    return { kind: 'out', pct: 0, at: at ? `${whenWords(at)} 恢复` : '', ...(left ? { left } : {}), stale, tight: false, off: false, title: lines.join('\n') };
  }
  const accountOffWhy: string = account && usableOf(account, pool) === 'no' ? offWords(account, pool) : '';
  const siblingSpentWhy: string = !accountOffWhy && account ? poolOtherSpentWords(pool, kind, now, source.collected_at) : '';
  if (accountOffWhy) {
    lines.unshift(`当前不可用（${accountOffWhy}），仅展示窗口原始读数，均值按 0 计入`);
  } else if (siblingSpentWhy) {
    lines.unshift(`同池${siblingSpentWhy}，当前受限（仅展示本窗口原始读数）`);
  }
  const off: boolean = Boolean(accountOffWhy || siblingSpentWhy);
  return {
    kind: 'bar',
    pct: pctOf(w.left),
    at: w.resets_at ? whenWords(w.resets_at) : w.left >= 0.995 ? '未开始计时' : '',
    stale,
    tight: !off && w.left < TIGHT,
    off,
    title: lines.join('\n'),
  };
}

/** 账号的名字：登录的邮箱（完整），读不到才用来源给的名字 */
export const nameOf = (a: QuotaAccount): string => a.login || a.name;

/** 手机上账号默认脱敏：邮箱留 @ 前的头两个字（只有一两个字时留一个）和整个域名，中间换成 ***（er***@gmail.com）；
 * 不是邮箱的名字（“工作号”“账号 2”）不算个人信息，原样。截屏发群、旁边有人时不直接露出完整邮箱，点一下账号行再看全的 */
export function maskEmail(name: string): string {
  const at: number = name.lastIndexOf('@');
  if (at <= 0 || at === name.length - 1) return name;
  const local: string = name.slice(0, at);
  const keep: number = [...local].length > 2 ? 2 : 1;
  return `${[...local].slice(0, keep).join('')}***${name.slice(at)}`;
}

/** 整行的话（要重新登录、暂停、到期）；有读数可画的是空串 */
export function rowNote(a: QuotaAccount): string {
  if (a.state === 'login_required') return '要重新登录';
  if (a.state === 'paused') return '已暂停';
  if (a.state === 'expired') return '已到期';
  return '';
}

/** 号在不在用：agy 只有一个池时，在用的号名字前一个蓝点；两个池时蓝点标在模型名前（poolActive） */
export const accountActive = (a: QuotaAccount): boolean => a.pools.length === 1 && a.pools[0].active;

/** 来源折成一行时某一列的平均（用户 11-29 定的口径）：每个号算它现在还能用的那份——能用的号按这一列的剩余，
 * 用不了的号（用完、冷却、暂停、要重新登录、到期）按 0，读不到的号不算；加起来除以算进去的号数。悬停写出算式和谁按 0 算、谁没算 */
export function avgCell(source: QuotaSource, kind: QuotaCol, now: number): Cell {
  if (isOld(source, now)) return OLD(source, now);
  const parts: number[] = [];
  const zero: string[] = [];
  const skipped: string[] = [];
  let staleAll = true;
  for (const a of source.accounts) {
    const p: QuotaPool | undefined = a.pools[0];
    const usable: 'yes' | 'no' | 'unknown' = usableOf(a, p);
    if (usable === 'no') {
      parts.push(0);
      zero.push(`${nameOf(a)} ${offWords(a, p) || '用不了'}`);
      staleAll = false;
      continue;
    }
    const c: Cell = p && usable === 'yes' ? cellOf(source, p, kind, now, a) : NONE();
    if (c.kind === 'none') {
      skipped.push(`${nameOf(a)}${c.at === '已重置' ? ' 已重置、还没有新读数' : ' 读不到'}`);
      continue;
    }
    parts.push(c.kind === 'out' ? 0 : c.pct ?? 0);
    staleAll = staleAll && c.stale;
  }
  if (!parts.length) return NONE(skipped.length ? `没有读得到的号：${skipped.join('；')}` : '');
  const pct: number = Math.round(parts.reduce((sum: number, n: number) => sum + n, 0) / parts.length);
  const n: number = parts.length;
  const sum: string = n <= 12 ? `（${parts.join('+')}）÷ ${n} ≈ ${pct}%` : `${n} 个号相加除以 ${n} ≈ ${pct}%`;
  const lines: string[] = [`${n} 个号的${KIND_WORDS[kind]}剩余平均：${sum}`];
  if (zero.length) lines.push(`现在用不了、按 0 算：${zero.join('；')}`);
  if (skipped.length) lines.push(`没算进去：${skipped.join('；')}`);
  return { kind: 'bar', pct, at: `${n} 个号平均`, stale: staleAll, tight: pct < TIGHT * 100, off: false, title: lines.join('\n') };
}

/** 一个号有没有事：冷却、用完，或有一格剩不到 20%（红点） */
export function accountWarn(source: QuotaSource, a: QuotaAccount, now: number): boolean {
  if (a.state === 'spent' || a.state === 'cooling') return true;
  return a.pools.some((p: QuotaPool) =>
    poolCols(p).some((k: QuotaCol) => {
      const c: Cell = cellOf(source, p, k, now, a);
      return c.tight || c.kind === 'out';
    }),
  );
}

/** 组名后一行小字：来源读不到时说清楚，免得表里一片“—”却不知道为什么。读数太旧（超过 ttl 的两倍）写“读数停在几点 · 原因”；
 * 只是上次没读到写“上次读取没成功 · 原因（数字是几点的）”；读得好好的是空串 */
export function sourceAlert(source: QuotaSource, now: number): string {
  const why: string = source.why ? ` · ${source.why}` : '';
  if (isOld(source, now)) {
    return `读数停在 ${whenWords(source.collected_at)}（${agoWords(source.collected_at, now)}）${source.failing ? why || ' · 上次读取失败' : ''}`;
  }
  if (!source.failing) return '';
  return source.collected_at > 0 ? `上次读取失败${why}，数据停留在 ${whenWords(source.collected_at)}` : `读取失败${why}`;
}

/** v84：组名下一行灰字，来源自己附带的话（status、warning、stale）：有 warning 写它，降级了又没说什么写“来源暂时降级”；
 * 数是上次留下的（stale）而红字没说读数停在几点时，后面接一句“读数停在几点”。和红字（sourceAlert）重复的不写；没有是空串 */
export function sourceNotice(source: QuotaSource, now: number): string {
  const said: string = (source.warning ?? '').trim();
  const words: string = said || (source.status === 'degraded' ? '来源暂时降级' : '');
  if (!words || (source.failing && said === source.why)) return '';
  const kept: boolean = source.stale === true && source.collected_at > 0 && !source.failing && !isOld(source, now);
  return kept ? `${words} · 读数停在 ${whenWords(source.collected_at)}` : words;
}

/** 账号当前不可用的子池列表（单池沿用原语义，多池逐池核对，避免只看 pools[0] 漏掉 3p 等子池） */
function offEntriesOf(a: QuotaAccount): { label: string; why: string }[] {
  if (a.pools.length <= 1) {
    return usableOf(a, a.pools[0]) === 'no' ? [{ label: '', why: offWords(a, a.pools[0]) || '用不了' }] : [];
  }
  const hits: { label: string; why: string }[] = [];
  for (const p of a.pools) {
    if (usableOf(a, p) === 'no') hits.push({ label: p.label || p.key, why: offWords(a, p) || '用不了' });
  }
  return hits;
}

/** 组名旁“k/n 个能用”的悬停：哪几个号现在用不了、为什么 */
export function usableTitle(source: QuotaSource): string {
  const off: string[] = [];
  for (const a of source.accounts) {
    for (const item of offEntriesOf(a)) {
      off.push(item.label ? `${nameOf(a)} · ${item.label}：${item.why}` : `${nameOf(a)}：${item.why}`);
    }
  }
  return off.length ? `现在用不了的号\n${off.join('\n')}` : '';
}

/** 组名后的红点：有号有事 */
export const sourceWarn = (source: QuotaSource, now: number): boolean => source.accounts.some((a: QuotaAccount) => accountWarn(source, a, now));

/** 来源组行上的补充说明：解释红点原因（尤其全部可用但有号低于 20% 时）以及未计入均值的待读账号。 */
export function sourceInlineHints(
  source: QuotaSource,
  cols: readonly QuotaCol[],
  now: number,
  showAvg: boolean,
): { warnTitle: string; note: string; noteTitle: string } {
  if (isOld(source, now)) return { warnTitle: '', note: '', noteTitle: '' };
  const unavailable: string[] = [];
  const tight: string[] = [];
  for (const a of source.accounts) {
    const offItems = offEntriesOf(a);
    if (offItems.length) {
      for (const item of offItems) {
        unavailable.push(item.label ? `${nameOf(a)} · ${item.label}（${item.why}）` : `${nameOf(a)}（${item.why}）`);
      }
    } else if (accountWarn(source, a, now)) {
      tight.push(nameOf(a));
    }
  }
  const warnParts: string[] = [];
  if (unavailable.length) warnParts.push(`${unavailable.length} 个不可用：${unavailable.join('、')}`);
  if (tight.length) warnParts.push(`${tight.length} 个低于 20%：${tight.join('、')}`);
  const warnTitle: string = warnParts.join('；');

  const notes: string[] = [];
  const noteTitles: string[] = [];
  // 全部可用但仍有红点时，显式交代低额度账号数量，消除“全可用却亮红点”的困惑
  if (tight.length > 0 && unavailable.length === 0) {
    notes.push(`${tight.length} 个低于 20%`);
    noteTitles.push(`低于 20% 的账号：${tight.join('、')}`);
  }
  if (showAvg && source.accounts.length > 0) {
    const skippedSet = new Set<string>();
    const skippedDetails: string[] = [];
    for (const k of cols) {
      for (const a of source.accounts) {
        const p: QuotaPool | undefined = a.pools[0];
        const usable = usableOf(a, p);
        if (usable === 'no') continue;
        const c: Cell = p && usable === 'yes' ? cellOf(source, p, k, now, a) : NONE();
        if (c.kind === 'none') {
          const nm: string = nameOf(a);
          if (!skippedSet.has(nm)) {
            skippedSet.add(nm);
            skippedDetails.push(`${nm}（${KIND_WORDS[k]}${c.at === '已重置' ? '已重置待读' : '暂缺读数'}）`);
          }
        }
      }
    }
    if (skippedSet.size > 0) {
      notes.push(`${skippedSet.size} 个待读未计均值`);
      noteTitles.push(`未计入均值的账号：${skippedDetails.join('、')}`);
    }
  }
  return { warnTitle, note: notes.join(' · '), noteTitle: noteTitles.join('\n') };
}

/** 折起来那一行写不写各列的平均：一池能互相顶替的号才写；各管各的（pooled 为 false）不写，平均没有意义 */
export const sumsOf = (source: QuotaSource): boolean => source.pooled !== false;

/** 展开还是折起：用户点过听用户的，否则 Covey 说展开（expand）就展开 */
export const isOpen = (source: QuotaSource, picked: boolean | undefined): boolean => (picked === undefined ? source.expand : picked);

/** 组名旁的小字：Harness 的账号池（rotatesOf）写“N 个号 · 用完自动切换”；各管各的来源（pooled 为 false，比如每个模型一份额度）写“N 项”；
 * 展开的外接来源写“N 个号”；网关和折起的写“k/n 个能用”（读不到的原因另在 sourceAlert） */
export function groupNote(source: QuotaSource, open: boolean): string {
  const n: number = source.accounts.length;
  if (rotatesOf(source)) return `${n} 个号 · 用完自动切换`;
  if (source.pooled === false) return `${n} 项`;
  if (open && source.kind !== 'gateway') return `${n} 个号`;
  return source.total > 0 ? `${source.usable}/${source.total} 个可用` : '';
}

/** 侧栏胶囊：某个来源整体见底，或有号要重新登录；都没有是空串（不画）。点了到这一页。
 * 恢复时刻和表里一样写（几月几号几点几分） */
export function capsuleOf(data: QuotaData | null | undefined): string {
  if (!data) return '';
  const low: QuotaSource | undefined = data.sources.find((s: QuotaSource) => s.low);
  if (low) return `${low.title} 额度见底${low.dry && low.next_available_at ? ` · ${whenWords(low.next_available_at)} 恢复` : ''}`;
  const first = data.relogin[0];
  if (!first) return '';
  const same: number = data.relogin.filter((r: { source: string }) => r.source === first.source).length;
  return `${first.source} 有 ${same} 个号要重新登录`;
}

/** 表上方的红条：哪个来源的哪个号要重新登录；没有是空串 */
/** 手机设置首页的额度概览一行：有来源见底或要重新登录时就说那一件（同侧栏胶囊）；否则每个来源“名字 k/n 可用”，读不到的写读不到。
 * 没有来源是空串（不画这一行） */
export function quotaSummary(data: QuotaData | null | undefined): string {
  if (!data || !data.sources.length) return '';
  const urgent: string = capsuleOf(data);
  if (urgent) return urgent;
  return data.sources
    .map((s: QuotaSource) => (s.failing ? `${s.title} 读不到` : s.total > 0 ? `${s.title} ${s.usable}/${s.total} 可用` : s.title))
    .join(' · ');
}

export const reloginLine = (data: QuotaData): string => data.relogin.map((r: { source: string; name: string }) => `${r.source} · ${r.name} 要重新登录`).join('；');

/** 标题行右边的读数时刻；没有读过是空串 */
export const readWords = (data: QuotaData): string => whenWords(data.read_at);
