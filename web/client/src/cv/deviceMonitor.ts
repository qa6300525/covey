// 常用设备的监控图（数据约定 v50）的纯函数：每台机器 CPU、内存、磁盘三张小图，读数、阈值、曲线分段、悬停找点。
// 不碰 DOM，测试直接导入（scripts/device-monitor.test.mjs）；画在 DeviceMonitor.tsx，样式 devicemonitor.css（dm-）。
// 照 Persona 的机器监控图：一个指标一张图，纵轴固定 0–100%（几台机器、几张图之间能直接比），没记录的时段断开、不连线，悬停读那一刻的数。
// 颜色照 Covey 的规矩只表示状态（docs/ui.md 第 1、2 节）：平时是中性灰；到 80%（和看板右栏「机器」标橙同一条线）那张变成橙色，
// 旁边写“很忙”“紧张”“快满”，不只靠颜色。
import type { SettingsDeviceRow, SettingsNodeGauges, SettingsNodeTrend } from '@shared/api.interface';

type Metric = 'cpu' | 'mem' | 'disk';
export type Range = 'h1' | 'd1';

export const METRICS: readonly { key: Metric; label: string }[] = [
  { key: 'cpu', label: 'CPU' },
  { key: 'mem', label: '内存' },
  { key: 'disk', label: '磁盘' },
];
export const RANGES: readonly { key: Range; label: string; words: string }[] = [
  { key: 'h1', label: '1 小时', words: '近 1 小时' },
  { key: 'd1', label: '24 小时', words: '近 24 小时' },
];
/** 到这个百分比算吃紧（看板右栏「机器」railData.ts 的 meters 同一条线） */
const TIGHT = 80;
const GIB: number = 1024 ** 3;

export interface Point { t: number; v: number | null }
export interface Run { t: number; v: number }

export const isRange = (s: string | null | undefined): s is Range => s === 'h1' || s === 'd1';

/** 这一行画不画监控图：Covey 推了 v50 的 now 或 trend，而且有一次采样或一段记录（旧 Covey、从没连上过的节点照旧写一行字） */
export function showMonitor(r: SettingsDeviceRow): boolean {
  const node = r.node;
  if (!node || (node.now === undefined && node.trend === undefined)) return false;
  if (node.now) return true;
  return Object.values(node.trend ?? {}).some((tr: SettingsNodeTrend | undefined) =>
    !!tr && METRICS.some((m) => (tr[m.key] ?? []).some((v: number | null) => v !== null)));
}

/** 有没有哪台画了监控图（有才画时间范围的切换） */
export const anyMonitor = (rows: readonly SettingsDeviceRow[]): boolean => rows.some(showMonitor);

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** 一个指标现在的数；没测是 null */
export function valueOf(g: SettingsNodeGauges | null | undefined, m: Metric): number | null {
  const v: unknown = g?.[m];
  return num(v) ? v : null;
}

/** 读数：没测是 —；不到 0.5% 又不是 0 写 <1%（一台空着的容器用了 0.6 GiB / 230 GiB，不是 0%） */
export function pctText(v: number | null | undefined): string {
  if (!num(v)) return '—';
  if (v > 0 && v < 0.5) return '<1%';
  return `${Math.round(Math.min(100, Math.max(0, v)))}%`;
}

/** 字节：1.2 TiB、176 GiB、9.5 GiB、600 MiB */
export function bytesText(n: number | null | undefined): string {
  if (!num(n) || n < 0) return '';
  if (n >= 1024 * GIB) return `${(n / (1024 * GIB)).toFixed(1)} TiB`;
  if (n >= 100 * GIB) return `${Math.round(n / GIB)} GiB`;
  if (n >= GIB) return `${(n / GIB).toFixed(1)} GiB`;
  return `${Math.round(n / 1024 ** 2)} MiB`;
}

/** 读数下面一行小字，[前半, 后半]：CPU 写几核，内存写用了多少（后半是“ / 上限”，手机上窄，只留前半），磁盘写剩多少（哪块盘放在 title 里） */
export function subParts(m: Metric, g: SettingsNodeGauges | null | undefined): [string, string] {
  if (!g) return ['', ''];
  if (m === 'cpu') return [num(g.cores) && g.cores > 0 ? `${Number.isInteger(g.cores) ? g.cores : g.cores.toFixed(1)} 核` : '', ''];
  if (m === 'mem') return num(g.mem_used) && num(g.mem_limit) ? [bytesText(g.mem_used), ` / ${bytesText(g.mem_limit)}`] : ['', ''];
  return [num(g.disk_free) ? `剩 ${bytesText(g.disk_free)}` : '', ''];
}

/** 整行小字 */
export const subText = (m: Metric, g: SettingsNodeGauges | null | undefined): string => subParts(m, g).join('');

/** 磁盘那张的 title：哪块盘、多大 */
export function diskTitle(g: SettingsNodeGauges | null | undefined): string {
  if (!g?.disk_path) return '';
  const total: string = bytesText(g.disk_total);
  return `最满的一块盘：${g.disk_path}${total ? `（共 ${total}）` : ''}`;
}

/** 吃不吃紧：到 TIGHT */
export const tight = (m: Metric, v: number | null | undefined): boolean => num(v) && v >= TIGHT;

/** 吃紧时旁边那个词（机器状况卡上是“内存紧张”“磁盘快满”） */
export const tightWord = (m: Metric): string => (m === 'cpu' ? '很忙' : m === 'disk' ? '快满' : '紧张');

/** 没有数的原因（悬停提示）：CPU 要两次采样才算得出，节点刚启动的第一份没有；一直没有的是这台的系统测不了（如很旧的节点） */
export function missingWhy(m: Metric, g: SettingsNodeGauges | null | undefined): string {
  if (!g) return '刚连上，约 10 秒后出第一次读数';
  if (valueOf(g, m) !== null) return '';
  return m === 'cpu' ? '监控节点暂未上报 CPU（刚启动时需等待约 10 秒完成首次采样，若持续无数据则当前系统不支持采集）' : '当前监控节点未上报该指标';
}

/** 一条曲线的点：从 t0 起每 step 秒一个，null 是那段没有记录 */
export function points(tr: SettingsNodeTrend | null | undefined, m: Metric): Point[] {
  const vs: readonly (number | null)[] = tr?.[m] ?? [];
  if (!tr || !num(tr.t0) || !num(tr.step) || tr.step <= 0) return [];
  return vs.map((v: number | null, i: number): Point => ({ t: tr.t0 + i * tr.step, v: num(v) ? v : null }));
}

/** 末尾接上最新一次采样，曲线停在读数上：只在它比最后一点新时接 */
export function withNow(ps: readonly Point[], at: number | null | undefined, v: number | null | undefined): Point[] {
  if (!num(at) || !num(v)) return [...ps];
  const last: Point | undefined = ps[ps.length - 1];
  if (last && at <= last.t) return [...ps];
  return [...ps, { t: at, v }];
}

/** 连着的几段：遇到 null 断开（Persona 的 runs），单独一点也是一段 */
export function runs(ps: readonly Point[]): Run[][] {
  const out: Run[][] = [];
  let cur: Run[] = [];
  for (const p of ps) {
    if (p.v === null) {
      if (cur.length) out.push(cur);
      cur = [];
      continue;
    }
    cur.push({ t: p.t, v: p.v });
  }
  if (cur.length) out.push(cur);
  return out;
}

/** 一段时间里一个数都没有 */
export const empty = (ps: readonly Point[]): boolean => !ps.some((p: Point) => p.v !== null);

/** 横轴：第一点到最后一点；没有点时是 [0, 1] */
export function domain(ps: readonly Point[]): [number, number] {
  if (!ps.length) return [0, 1];
  const t0: number = ps[0].t;
  const t1: number = ps[ps.length - 1].t;
  return [t0, t1 > t0 ? t1 : t0 + 1];
}

/** 悬停的那一刻：离 t 最近的有数的点，隔开超过两格（落在缺口里）是 null */
export function nearest(ps: readonly Point[], t: number, step: number): Point | null {
  let best: Point | null = null;
  for (const p of ps) {
    if (p.v === null) continue;
    if (!best || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
  }
  return best && Math.abs(best.t - t) <= 2 * step ? best : null;
}

/** 键盘左右键：从现在悬停的那一刻（没有就是最后一点）挪 n 格，夹在两头 */
export function stepTo(ps: readonly Point[], from: number | null, n: number): number | null {
  if (!ps.length) return null;
  let i: number = ps.length - 1;
  if (from !== null) {
    i = 0;
    for (let k = 0; k < ps.length; k++) if (Math.abs(ps[k].t - from) < Math.abs(ps[i].t - from)) i = k;
    i += n;
  }
  return ps[Math.min(ps.length - 1, Math.max(0, i))].t;
}

/** 区间里最高的数（读屏的摘要用） */
export function peak(ps: readonly Point[]): number | null {
  let best: number | null = null;
  for (const p of ps) if (p.v !== null && (best === null || p.v > best)) best = p.v;
  return best;
}

const two = (n: number): string => String(n).padStart(2, '0');

/** 时刻：14:32；不是今天的写“昨天 14:30”或“11-27 14:30”（本机时区） */
export function clock(t: number, now: number): string {
  const d: Date = new Date(t * 1000);
  const today: Date = new Date(now * 1000);
  const hm: string = `${two(d.getHours())}:${two(d.getMinutes())}`;
  const day = (x: Date): number => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const back: number = Math.round((day(today) - day(d)) / 86400000);
  if (back <= 0) return hm;
  if (back === 1) return `昨天 ${hm}`;
  return `${two(d.getMonth() + 1)}-${two(d.getDate())} ${hm}`;
}

/** 读数上方右边那几个字：悬停时是那一刻，失联的写“最后 14:02”；平时不写（读数就是现在的，一屏十几个“现在”是噪音） */
export function whenText(hover: number | null, down: boolean, at: number | null | undefined, now: number): string {
  if (hover !== null) return clock(hover, now);
  if (down) return num(at) ? `最后 ${clock(at, now)}` : '失联';
  return '';
}

/** 一张图给读屏的一句话：CPU 现在 12%，近 1 小时最高 30% */
export function summary(label: string, range: Range, cur: number | null, ps: readonly Point[]): string {
  const words: string = RANGES.find((r) => r.key === range)?.words ?? '';
  const top: number | null = peak(ps);
  if (cur === null && top === null) return `${label}：${words}没有记录`;
  const parts: string[] = [];
  if (cur !== null) parts.push(`现在 ${pctText(cur)}`);
  if (top !== null) parts.push(`${words}最高 ${pctText(top)}`);
  return `${label} ${parts.join('，')}`;
}

/** 折线的 points：x、y 是换算函数 */
export const polyline = (run: readonly Run[], x: (t: number) => number, y: (v: number) => number): string =>
  run.map((p: Run) => `${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');

/** 记住的时间范围（这台浏览器上） */
export const RANGE_KEY = 'cv.devices.range';
