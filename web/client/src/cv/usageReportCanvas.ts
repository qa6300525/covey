/**
 * 用量战报 2 倍高清画布渲染与导图工具：
 * - 特刊印刷（editorial）：成稿直接复用共享 assets 的 poster.js（CoveyPoster.draw，900×1680 @ 2x）
 * - 田野手账（journal）：方格点阵手账长图（900×1760 @ 2x）
 * - 值班指挥单（dispatch）：值班工程台账单（900×1560 @ 2x）
 * 无成稿（零工时或数据不足以匹配文案）时三套版式统一按空态绘制，避免前后自相矛盾。
 */
import type { UsageReportEdition, UsageReportPalette, UsageReportSnap } from '@shared/api.interface';
import './usage-report/poster.js';
import {
  LAYOUT_OPTIONS,
  PERIOD_EDITION_NAMES,
  amount,
  fixedHalfEven,
  sanitizeSignature,
  type UsageReportLayout,
} from './usageReportStyle';

interface CoveyPosterGlobal {
  W: number;
  H: number;
  SCALE: number;
  draw: (canvas: HTMLCanvasElement, snap: UsageReportSnap, ed: UsageReportEdition) => unknown;
}

declare global {
  interface Window {
    CoveyPoster?: CoveyPosterGlobal;
  }
}

export interface RenderResult {
  width: number;
  height: number;
  scale: number;
}

export type CopyImageStatus = 'copied' | 'unsupported' | 'denied' | 'failed';

const SCALE = 2;
const SERIF = '"Noto Serif CJK SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", serif';
const SANS = '"Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif';
const MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace';

const pad2 = (x: number): string => String(x).padStart(2, '0');
const fix1 = (x: number): string => fixedHalfEven(Number(x), 1);
const pct1 = (x: number): string => `${fixedHalfEven(x * 100, 1)}%`;
const dm = (d: string): string => `${Number(d.slice(5, 7))} 月 ${Number(d.slice(8, 10))} 日`;
const weekDay = (d: string): string => `周${'日一二三四五六'[new Date(`${d}T12:00:00Z`).getUTCDay()]}`;
const biggestIndex = (arr: readonly number[]): number => arr.indexOf(Math.max(...arr));

const wordOf = (snap: UsageReportSnap, key: string, fallback: string): string => (
  snap.words && Object.prototype.hasOwnProperty.call(snap.words, key) ? snap.words[key] : fallback
);

interface Pen {
  g: CanvasRenderingContext2D;
  line: (x1: number, y1: number, x2: number, y2: number, color: string, size?: number, dash?: number[]) => void;
  rect: (x: number, y: number, w: number, h: number, color: string, alpha?: number) => void;
  strokeRect: (x: number, y: number, w: number, h: number, color: string, size?: number) => void;
  disc: (x: number, y: number, r: number, color: string) => void;
  path: (d: string, color: string, stroke?: number) => void;
  text: (
    words: string,
    x: number,
    y: number,
    size: number,
    color: string,
    font?: string,
    align?: CanvasTextAlign,
    maxW?: number,
    track?: number,
    weight?: number,
  ) => number;
  rosette: (x: number, y: number, r: number, color: string) => void;
}

function makePen(canvas: HTMLCanvasElement): Pen {
  const g = canvas.getContext('2d', { alpha: false });
  if (!g) throw new Error('浏览器不支持 2D 画布渲染');
  const line = (x1: number, y1: number, x2: number, y2: number, color: string, size = 1, dash?: number[]): void => {
    g.save();
    if (dash) g.setLineDash(dash);
    g.beginPath();
    g.moveTo(x1, y1);
    g.lineTo(x2, y2);
    g.lineWidth = size;
    g.strokeStyle = color;
    g.stroke();
    g.restore();
  };
  const rect = (x: number, y: number, w: number, h: number, color: string, alpha = 1): void => {
    g.save();
    g.globalAlpha = alpha;
    g.fillStyle = color;
    g.fillRect(x, y, w, h);
    g.restore();
  };
  const strokeRect = (x: number, y: number, w: number, h: number, color: string, size = 1): void => {
    g.save();
    g.lineWidth = size;
    g.strokeStyle = color;
    g.strokeRect(x, y, w, h);
    g.restore();
  };
  const disc = (x: number, y: number, r: number, color: string): void => {
    g.fillStyle = color;
    g.beginPath();
    g.arc(x, y, r, 0, Math.PI * 2);
    g.fill();
  };
  const path = (d: string, color: string, stroke = 0): void => {
    const p = new Path2D(d);
    if (stroke) {
      g.lineWidth = stroke;
      g.strokeStyle = color;
      g.stroke(p);
    } else {
      g.fillStyle = color;
      g.fill(p);
    }
  };
  const text = (
    words: string,
    x: number,
    y: number,
    size: number,
    color: string,
    font = SERIF,
    align: CanvasTextAlign = 'left',
    maxW = 790,
    track = 0,
    weight = 400,
  ): number => {
    g.save();
    g.fillStyle = color;
    g.textAlign = align;
    g.textBaseline = 'alphabetic';
    if ('letterSpacing' in g) {
      (g as CanvasRenderingContext2D & { letterSpacing: string }).letterSpacing = `${track}px`;
    }
    let scale: number = size;
    g.font = `${weight} ${scale}px ${font}`;
    const measured: number = g.measureText(words).width;
    if (measured > maxW && measured > 0) {
      scale = (size * maxW) / measured;
      g.font = `${weight} ${scale}px ${font}`;
    }
    const drawn: number = g.measureText(words).width;
    g.fillText(words, x, y);
    g.restore();
    return drawn;
  };
  const rosette = (x: number, y: number, r: number, color: string): void => {
    g.save();
    g.translate(x, y);
    for (let j = 0; j < 12; j += 1) {
      g.rotate(Math.PI / 6);
      rect(-r * 0.083, 0, r * 0.166, r, color);
    }
    g.restore();
  };
  return { g, line, rect, strokeRect, disc, path, text, rosette };
}

/** 轻量矢量鹌鹑印记（与特刊印刷风同源轮廓，用于手账与指挥单落款） */
function drawQuailSeal(p: Pen, x: number, y: number, scale: number, col: UsageReportPalette): void {
  const { g, line, disc, path } = p;
  const i = col.ink;
  const w = col.paper;
  const a = col.accent;
  g.save();
  g.translate(x, y);
  g.scale(scale, scale);
  g.lineJoin = 'round';
  g.lineCap = 'round';
  disc(141, 94, 79, a);
  g.save();
  g.clip(new Path2D('M62 94a79 79 0 1 1 158 0a79 79 0 1 1-158 0'));
  for (let h = 110; h < 183; h += 6) line(54, h, 224, h, w, 0.9 + (h - 110) * 0.02);
  g.restore();
  path('M84 191 L89 213 71 220 90 216 99 218 97 214 92 212 96 192 M131 188 L147 208 134 217 150 212 163 215 151 209 139 186', i);
  path('M73 62 Q61 38 37 44 Q21 46 22 34 Q23 23 38 28 Q65 36 77 60', i);
  const body = 'M45 82 Q46 56 71 51 Q92 47 107 75 Q113 86 131 91 Q177 96 198 130 L228 144 204 152 222 164 181 163 Q165 202 105 202 Q66 203 44 174 Q22 151 40 114 Q52 93 45 82Z';
  path(body, w, 8);
  path(body, i);
  path('M47 79 L23 90 48 91 55 87 M27 92 L48 99 53 92', i);
  disc(64, 78, 6.1, w);
  disc(64.4, 78, 3.6, i);
  disc(63, 76.8, 1, w);
  const belly = 'M40 129 Q67 143 85 138 Q105 180 162 180 C113 218 29 193 40 129';
  path(belly, w);
  path('M89 132 C107 90 163 101 195 140 Q135 124 116 131 Q161 134 202 155 Q125 185 89 132Z', i);
  for (let j = 0; j < 6; j += 1) {
    path(`M${94 + j * 5} ${127 - j * 3} Q${114 + j * 5} ${92 + j * 2} ${168 + j * 5} ${127 + j * 3}`, w, 1.8);
  }
  g.restore();
}

/** 纸面纤维颗粒（固定种子，重绘一致） */
function drawPaperGrain(p: Pen, w: number, h: number, col: UsageReportPalette, density: number, alpha: number): void {
  const { g, rect } = p;
  rect(0, 0, w, h, col.paper);
  let seed = 7253;
  const rand = (): number => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  g.save();
  g.globalAlpha = alpha;
  g.fillStyle = col.ink;
  for (let n = 0; n < density; n += 1) {
    g.fillRect(rand() * w, rand() * h, 0.4 + rand() * 1.35, 0.35 + rand() * 0.55);
  }
  g.restore();
}

function formatRange(snap: UsageReportSnap): string {
  const daily: boolean = snap.days.length === 1;
  return `${snap.since.replace(/-/gu, ' . ')}${daily ? '' : ` — ${snap.until.slice(5).replace('-', ' . ')}`}`;
}

/** 无成稿（零工时或数据太少不足以匹配文案）时的真实说明，按周期是否仍在统计区分动态与静态提示 */
export function emptyCopyFor(snap: UsageReportSnap, emptyHint: string): { title: string; detail: string; sub: string } {
  if (snap.hours > 0) {
    const hrs: string = wordOf(snap, 'hours', fix1(snap.hours));
    const turnsPart: string = snap.tasks.created > 0 ? `（${snap.tasks.created} 轮任务）` : '';
    if (!snap.partial) {
      return {
        title: '这一期的数还不够出一张战报',
        detail: `本期只记下 ${hrs} 小时${turnsPart}，没到出图门槛。`,
        sub: emptyHint ? `${emptyHint}。` : '这一期已经结束。',
      };
    }
    return {
      title: '这一期的数还不够出一张战报',
      detail: `已记下 ${hrs} 小时${turnsPart}，再多跑一会儿就会出图。`,
      sub: emptyHint ? `${emptyHint}。` : '每 15 分钟自动更新一次。',
    };
  }
  if (!snap.partial) {
    return {
      title: '这一期没有工时记录',
      detail: emptyHint ? `这一期已经结束，${emptyHint}。` : '这一期已经结束，没有任务记录。',
      sub: '',
    };
  }
  return {
    title: '这一期还没有工时记录',
    detail: emptyHint ? `等任务跑起来会自动汇总，${emptyHint}。` : '等任务跑起来就会自动汇总。',
    sub: '每 15 分钟自动更新一次。',
  };
}

/** 特刊印刷风空态（不改动共享 poster.js，保持同报头同纸纹，如实区分零工时与数据不足） */
function drawEditorialEmpty(
  canvas: HTMLCanvasElement,
  snap: UsageReportSnap,
  col: UsageReportPalette,
  emptyHint: string,
): RenderResult {
  const W = 900;
  const H = 1680;
  canvas.width = W * SCALE;
  canvas.height = H * SCALE;
  const p: Pen = makePen(canvas);
  const { g, text: T, line } = p;
  const { ink: i, muted: m, rule: r } = col;
  g.scale(SCALE, SCALE);
  drawPaperGrain(p, W, H, col, 41000, 0.065);

  const left = 53;
  const right = 847;
  const editionName: string = PERIOD_EDITION_NAMES[snap.period] ?? '战报';
  T('Covey', 49, 112, 91, i, SERIF, 'left', 298, -4.6, 700);
  line(339, 55, 339, 115, i, 1.8);
  T(`用量${editionName}`, 364, 103, 43, i, SERIF, 'left', 200, 3, 700);
  T(formatRange(snap), right, 76, 22, i, SANS, 'right', 277, 0.2);
  T(snap.partial ? `截至 ${dm(snap.until)} ${snap.cutoff}` : `${dm(snap.until)} 结束`, right, 114, 22, m, SANS, 'right', 278);
  line(left, 149, right, 149, i, 5);
  line(left, 158, right, 158, i, 1.7);

  const msg = emptyCopyFor(snap, emptyHint);
  T(msg.title, left, 326, 48, i, SERIF, 'left', 790, 0, 700);
  T(msg.detail, left, 392, 30, m, SANS, 'left', 790);
  if (msg.sub) T(msg.sub, left, 444, 24, m, SANS, 'left', 790);

  line(left, 1611, right, 1611, r, 1);
  T(`Covey  /  ${col.name}  ·  ${snap.tz}`, right, 1650, 19, m, SANS, 'right', 420);
  return { width: W, height: H, scale: SCALE };
}

/** 版式二：田野手账长图（900×1760 @ 2x） */
function drawJournal(
  canvas: HTMLCanvasElement,
  snap: UsageReportSnap,
  ed: UsageReportEdition | null,
  fallbackPalette: UsageReportPalette,
  signature: string,
  emptyHint: string,
): RenderResult {
  const W = 900;
  const H = 1760;
  canvas.width = W * SCALE;
  canvas.height = H * SCALE;
  const p: Pen = makePen(canvas);
  const { g, text: T, line, rect, strokeRect, rosette } = p;
  const col: UsageReportPalette = ed?.palette ?? fallbackPalette;
  const { ink: i, muted: m, rule: r, tint: t, accent: a } = col;
  g.scale(SCALE, SCALE);
  drawPaperGrain(p, W, H, col, 32000, 0.05);

  const left = 72;
  const right = 844;
  const span = right - left;

  // 左侧装订线与手账方格点阵
  line(34, 34, 34, H - 34, r, 1.2, [8, 6]);
  line(42, 34, 42, H - 34, r, 0.7);
  g.save();
  g.fillStyle = r;
  g.globalAlpha = 0.22;
  for (let gx = left; gx <= right; gx += 24) {
    for (let gy = 160; gy <= 1656; gy += 24) {
      g.fillRect(gx - 0.8, gy - 0.8, 1.6, 1.6);
    }
  }
  g.restore();

  // 页头
  const editionName: string = PERIOD_EDITION_NAMES[snap.period] ?? '战报';
  T('Covey', left, 102, 62, i, SERIF, 'left', 220, -2.5, 700);
  line(266, 56, 266, 108, i, 1.5);
  T(`用量手账 · ${editionName}`, 286, 98, 30, i, SERIF, 'left', 270, 1.5, 700);
  T(formatRange(snap), right, 74, 20, i, SANS, 'right', 260, 0.2, 500);
  T(snap.partial ? `截至 ${dm(snap.until)} ${snap.cutoff}` : `${dm(snap.until)} 结束`, right, 106, 19, m, SANS, 'right', 260);
  line(left, 132, right, 132, i, 2.5);
  line(left, 139, right, 139, r, 1);

  if (!ed) {
    const msg = emptyCopyFor(snap, emptyHint);
    T(msg.title, left, 310, 44, i, SERIF, 'left', span, 0, 700);
    T(msg.detail, left, 372, 26, m, SANS, 'left', span);
    if (msg.sub) T(msg.sub, left, 420, 22, m, SANS, 'left', span);
    line(left, 1668, right, 1668, r, 1);
    T(`Covey 手账  /  ${col.name}  ·  ${snap.tz}`, right, 1710, 18, m, SANS, 'right', 420);
    return { width: W, height: H, scale: SCALE };
  }

  // 头条与右侧观察便签
  T(ed.title, left, 214, 48, i, SERIF, 'left', span, 0.4, 700);
  const slipX = 568;
  const slipW = right - slipX;
  const unitW = Math.min(200, 26 + ed.unit.length * 36);
  const numW = T(ed.number, left - 4, 420, 182, a, SERIF, 'left', slipX - left - unitW - 22, -7, 700);
  T(ed.unit, left + numW + 8, 415, 38, i, SERIF, 'left', unitW, 0, 700);

  rect(slipX, 254, slipW, 188, t);
  rect(slipX, 254, slipW, 4, a);
  const ratioWord: string = wordOf(snap, 'ratio', snap.busy_hours > 0 ? fix1(snap.hours / snap.busy_hours) : '—');
  const slipRows: readonly [string, string][] = [
    ['钟上时长', `${wordOf(snap, 'busy', fix1(snap.busy_hours))} 小时`],
    ['并行倍率', ratioWord === '—' ? '—' : `${ratioWord} 倍`],
    ['连续活跃', `${wordOf(snap, 'streak', String(snap.streak))} 天`],
  ];
  slipRows.forEach(([k, v], idx) => {
    const ry = 308 + idx * 50;
    if (idx > 0) line(slipX + 18, ry - 28, right - 18, ry - 28, r, 0.8);
    T(k, slipX + 18, ry, 18, m, SANS, 'left', 100);
    T(v, right - 18, ry + 1, 24, i, SERIF, 'right', slipW - 134, -0.4, 700);
  });

  // 副标题摘录
  rect(left, 468, 4, 42, a);
  T(ed.subtitle, left + 18, 499, 28, i, SERIF, 'left', span - 22);
  line(left, 538, right, 538, r, 1.2);

  // 24 小时热度手账格
  const daily: boolean = snap.days.length === 1;
  const monthly: boolean = snap.days.length > 10;
  const cut: number = Number(snap.cutoff.slice(0, 2)) + Number(snap.cutoff.slice(3, 5)) / 60;
  const hot: number = biggestIndex(snap.hourly);
  const maxHour: number = Math.max(...snap.hourly, 1e-9);

  T('昼夜节律手账', left, 588, 30, i, SERIF, 'left', 320, 0, 700);
  T(`${daily ? '' : '每日同一时段叠合 · '}24 小时热度格`, right, 586, 20, m, SANS, 'right', 420);

  const cellW = span / 24;
  const nightW = cellW * 7 - 4;
  line(left, 622, left + nightW, 622, r, 1);
  line(left, 622, left, 630, r, 1);
  line(left + nightW, 622, left + nightW, 630, r, 1);
  T(`凌晨 0–7 点 · ${wordOf(snap, 'night', fix1(snap.night_hours))} 小时`, left + nightW / 2, 615, 17, m, SANS, 'center', nightW);

  for (let h = 0; h < 24; h += 1) {
    const cx = left + h * cellW;
    const cw = cellW - 4;
    const val = snap.hourly[h] ?? 0;
    const future = daily && snap.partial && h >= cut;
    rect(cx, 638, cw, 54, t);
    if (future) {
      rect(cx + cw / 2 - 2, 663, 4, 4, r);
    } else if (val > 0) {
      const ratio = val / maxHour;
      const isHot = h === hot;
      const fillH = Math.max(8, ratio * 54);
      const alpha = isHot ? 1 : ratio >= 0.7 ? 0.9 : ratio >= 0.35 ? 0.56 : 0.28;
      rect(cx, 692 - fillH, cw, fillH, isHot ? a : i, alpha);
    }
  }
  for (let h = 0; h <= 24; h += 3) {
    T(pad2(h), left + (span * h) / 24, 720, 19, m, MONO, h === 0 ? 'left' : h === 24 ? 'right' : 'center');
  }
  rosette(left + 12, 762, 10, a);
  T(ed.note, left + 34, 771, 25, i, SERIF, 'left', span - 36);
  line(left, 800, right, 800, r, 1.2);

  // 分时 / 每日手账条
  const bars: number[] = daily
    ? Array.from({ length: 8 }, (_, j) => snap.hourly.slice(j * 3, j * 3 + 3).reduce((x, y) => x + y, 0))
    : snap.days.map((d) => d.hours);
  const maxBar = Math.max(...bars, 1e-9);
  const bestIdx = biggestIndex(bars);
  const bestTag = daily ? `${pad2(bestIdx * 3)}:00–${pad2(bestIdx * 3 + 3)}:00` : dm(snap.days[bestIdx].date);

  T(daily ? '每三小时手账' : monthly ? '三十日工时柱图' : '每日工时手账', left, 848, 30, i, SERIF, 'left', 340, 0, 700);
  T(
    `${bars.filter((b) => b === maxBar).length > 1 ? '并列最高  ' : '最高  '}${bestTag}  /  ${fix1(maxBar)} 小时`,
    right,
    846,
    22,
    a,
    SANS,
    'right',
    420,
  );

  if (!monthly) {
    const pitch = Math.min(34, 268 / Math.max(bars.length, 1));
    const startY = 884;
    const trackX = left + 114;
    const trackW = span - 216;
    bars.forEach((b, j) => {
      const y = startY + j * pitch;
      const hi = b === maxBar && b > 0;
      const future = daily && snap.partial && j * 3 >= cut;
      const ongoing = snap.partial && (daily ? j * 3 < cut && (j + 1) * 3 > cut : j === bars.length - 1);
      const label = daily
        ? `${pad2(j * 3)}–${pad2(j * 3 + 3)}${ongoing ? '*' : ''}`
        : `${weekDay(snap.days[j].date)} ${snap.days[j].date.slice(5).replace('-', '/')}${ongoing ? '*' : ''}`;
      T(label, left, y + 14, 19, hi ? a : m, SANS, 'left', 106, 0, hi ? 600 : 400);
      rect(trackX, y + 3, trackW, 13, t);
      if (b > 0) rect(trackX, y + 3, Math.max(4, (b / maxBar) * trackW), 13, hi ? a : i);
      T(future ? '—' : `${fix1(b)} h`, right, y + 14, 20, hi ? a : future ? m : i, MONO, 'right', 90, 0, hi ? 600 : 400);
    });
  } else {
    const barW = span / bars.length;
    const gap = 5;
    const baseY = 1106;
    bars.forEach((b, j) => {
      const ctr = left + (j + 0.5) * barW;
      const bh = (b / maxBar) * 186;
      const hi = b === maxBar && b > 0;
      const ongoing = snap.partial && j === bars.length - 1;
      if (b > 0) rect(ctr - (barW - gap) / 2, baseY - bh, barW - gap, bh, hi ? a : i);
      // 仅在首个最高柱上方标数字，避免多日并列最高时 30 个标签横向叠字
      if (j === bestIdx && b > 0) {
        const edge: CanvasTextAlign = j === 0 ? 'left' : j === bars.length - 1 ? 'right' : 'center';
        const at = edge === 'left' ? left : edge === 'right' ? right : ctr;
        T(fix1(b), at, baseY - bh - 10, 19, a, MONO, edge, 72, 0, 600);
      }
      if (j === 0 || j === bars.length - 1 || (j % 5 === 4 && j < bars.length - 3)) {
        const edge: CanvasTextAlign = j === 0 ? 'left' : j === bars.length - 1 ? 'right' : 'center';
        const at = edge === 'left' ? left : edge === 'right' ? right : ctr;
        T(`${snap.days[j].date.slice(5).replace('-', '/')}${ongoing ? '*' : ''}`, at, 1134, 18, hi ? a : m, MONO, edge, 70);
      }
    });
    line(left, baseY + 1, right, baseY + 1, i, 1.5);
  }

  T(
    snap.partial ? `* 截至 ${snap.cutoff}${daily ? ' · — 还没到这个时段' : '，这天还没过完'}` : '* 整期已结束',
    left,
    1168,
    18,
    m,
    SANS,
    'left',
    520,
  );
  T('单位 · 小时', right, 1168, 18, m, SANS, 'right', 200);
  line(left, 1190, right, 1190, i, 1.8);

  // 下方双栏手账标本：放手与吞吐 | 引擎与模型配比（优先读 snap.words 与文案保持同口径）
  const midX = left + span / 2;
  const colW = span / 2 - 22;
  line(midX, 1210, midX, 1492, r, 1);

  const tk = snap.tokens;
  const asked = snap.tasks.created ? snap.questions : null;
  const autoWord: string = wordOf(snap, 'autonomy', snap.autonomy == null ? '—' : fix1(snap.autonomy));
  const autoVal = asked === 0 ? '0 次问你' : autoWord === '—' ? '—' : `${autoWord} 轮/次`;
  const autoSub = asked === 0 ? `${snap.tasks.created} 轮，没发问题卡` : `问题卡 ${asked ?? 0} 张 · 共 ${snap.tasks.created} 轮`;
  const tokWord: string = wordOf(snap, 'tokens', amount(tk.total));
  const tokVal = tk.total ? `${tokWord} Token` : '—';
  const cacheWord: string = wordOf(snap, 'cache', tk.cache_ratio == null ? '—' : pct1(tk.cache_ratio));
  const speedWord: string = wordOf(snap, 'speed', tk.speed == null ? '—' : fixedHalfEven(tk.speed, 0));
  const tokSub = `缓存命中 ${cacheWord}${speedWord === '—' ? '' : ` · ${speedWord} Token/秒`}`;
  const stepsWord: string = wordOf(snap, 'steps', amount(snap.tool_steps));
  const successWord: string = wordOf(snap, 'success', snap.tasks.success == null ? '—' : pct1(snap.tasks.success));
  const stepsVal = `${stepsWord} 次`;
  const stepsSub = `做完 ${snap.tasks.done} 轮 · 跑通率 ${successWord}`;
  const peakVal = `${snap.peak} 个同跑`;
  const peakSub = snap.peak_at ? `首次碰头在 ${snap.peak_at}` : '按时间重叠实测';

  const leftRows: readonly [string, string, string][] = [
    ['省心放手比', autoVal, autoSub],
    ['Token 吞吐', tokVal, tokSub],
    ['工具调用', stepsVal, stepsSub],
    ['并发峰值', peakVal, peakSub],
  ];
  leftRows.forEach(([k, v, sub], idx) => {
    const ry = 1234 + idx * 66;
    if (idx > 0) line(left, ry - 22, midX - 20, ry - 22, r, 0.8);
    T(k, left, ry, 18, m, SANS, 'left', 120);
    T(v, midX - 22, ry + 2, 26, i, SERIF, 'right', colW - 110, -0.5, 700);
    T(sub, left, ry + 26, 17, m, SANS, 'left', colW);
  });

  const rx = midX + 22;
  T('引擎分工', rx, 1234, 19, m, SANS, 'left', colW, 0.5);
  if (snap.engines.some((e) => e.share > 0)) {
    let bx = rx;
    snap.engines.forEach((e, idx) => {
      const len = colW * e.share;
      rect(bx, 1248, Math.max(len - 2, 0), 14, idx === 0 ? a : idx === 1 ? i : r);
      bx += len;
    });
    const engWords = [wordOf(snap, 'engine1Share', ''), wordOf(snap, 'engine2Share', '')];
    snap.engines.slice(0, 2).forEach((e, idx) => {
      const shareStr = engWords[idx] && engWords[idx] !== '—' ? engWords[idx] : pct1(e.share);
      T(`${e.name}  ${shareStr}`, rx, 1288 + idx * 25, 19, idx === 0 ? a : i, SANS, 'left', colW);
    });
  } else {
    T('这期没有 Token 记录', rx, 1284, 19, m, SANS, 'left', colW);
  }

  line(rx, 1332, right, 1332, r, 0.8);
  T('模型系列配比', rx, 1360, 19, m, SANS, 'left', colW, 0.5);
  const topModels = snap.models.filter((item) => item.share > 0).slice(0, 3);
  if (topModels.length > 0) {
    topModels.forEach((item, idx) => {
      const my = 1392 + idx * 36;
      T(item.name, rx, my, 18, idx === 0 ? i : m, SANS, 'left', 175, 0, idx === 0 ? 600 : 400);
      rect(rx + 182, my - 11, 114, 10, t);
      rect(rx + 182, my - 11, Math.max(3, 114 * item.share), 10, idx === 0 ? a : i);
      T(pct1(item.share), right, my, 18, idx === 0 ? a : i, MONO, 'right', 66);
    });
  } else {
    T('这期没有模型 Token 记录', rx, 1396, 18, m, SANS, 'left', colW);
  }

  line(left, 1510, right, 1510, i, 1.8);

  // 底部方章与署名落款
  const stampWord = ed.badge ? ed.badge.name : '用量手账';
  g.save();
  g.translate(160, 1594);
  g.rotate(-0.038);
  strokeRect(-86, -28, 172, 56, a, 2.4);
  strokeRect(-80, -22, 160, 44, a, 0.9);
  T(stampWord, 0, 10, 27, a, SERIF, 'center', 148, 2.5, 700);
  g.restore();

  const stampTextW = right - 274 - 96;
  T(ed.badge ? ed.badge.why : '这一期的数都在手账里记好了。', 274, 1588, 24, i, SERIF, 'left', stampTextW);
  T(
    signature ? `署名 · ${signature}  ·  不含话题名与仓库路径` : '匿名展示 · 不含话题名与仓库路径',
    274,
    1624,
    18,
    m,
    SANS,
    'left',
    stampTextW,
  );
  drawQuailSeal(p, right - 82, 1554, 0.35, col);

  line(left, 1666, right, 1666, r, 1);
  T('重叠工时相加 · 凌晨按 0–7 点 · 8 小时折 1 工作日', left, 1708, 18, m, SANS, 'left', 470);
  T(`Covey 手账  /  ${col.name}  ·  ${snap.tz}`, right, 1708, 18, m, SANS, 'right', 300);
  return { width: W, height: H, scale: SCALE };
}

/** 版式三：值班指挥单（900×1560 @ 2x） */
function drawDispatch(
  canvas: HTMLCanvasElement,
  snap: UsageReportSnap,
  ed: UsageReportEdition | null,
  fallbackPalette: UsageReportPalette,
  signature: string,
  emptyHint: string,
): RenderResult {
  const W = 900;
  const H = 1560;
  canvas.width = W * SCALE;
  canvas.height = H * SCALE;
  const p: Pen = makePen(canvas);
  const { g, text: T, line, rect, strokeRect } = p;
  const col: UsageReportPalette = ed?.palette ?? fallbackPalette;
  const { paper: w, ink: i, muted: m, rule: r, tint: t, accent: a } = col;
  g.scale(SCALE, SCALE);
  drawPaperGrain(p, W, H, col, 20000, 0.035);

  const left = 44;
  const right = 856;
  const span = right - left;
  const top = 44;
  const bottom = 1484;

  // 外框线（双线调度表）
  strokeRect(left, top, span, bottom - top, i, 2.2);
  strokeRect(left + 4, top + 4, span - 8, bottom - top - 8, r, 0.8);

  // 第一格：指挥单头（三栏）
  const h1 = 148;
  const c1 = 444;
  const c2 = 676;
  line(left, h1, right, h1, i, 1.8);
  line(c1, top, c1, h1, i, 1.2);
  line(c2, top, c2, h1, i, 1.2);
  rect(c2 + 1, top + 1, right - c2 - 2, h1 - top - 2, a);

  const editionName = PERIOD_EDITION_NAMES[snap.period] ?? '战报';
  T('Covey', left + 20, 96, 40, i, SERIF, 'left', 140, -1.5, 700);
  T('值班指挥单', left + 162, 95, 29, i, SANS, 'left', 220, 1.2, 700);
  T(`用量${editionName} · 运行台账`, left + 20, 128, 18, m, SANS, 'left', 360);

  T('统计区间', c1 + 18, 76, 16, m, SANS, 'left', 190);
  T(formatRange(snap), c1 + 18, 104, 19, i, MONO, 'left', 200, -0.2, 600);
  T(snap.partial ? `统计中 · 截至 ${snap.cutoff}` : '已结束 · 24:00', c1 + 18, 130, 17, m, SANS, 'left', 200);

  T(ed?.badge ? ed.badge.name : '值班记录', (c2 + right) / 2, 104, 27, w, SERIF, 'center', 158, 2, 700);
  T(ed ? '本期徽章' : '本期状态', (c2 + right) / 2, 130, 15, w, SANS, 'center', 150);

  if (!ed) {
    const msg = emptyCopyFor(snap, emptyHint);
    T(msg.title, left + 24, 300, 42, i, SERIF, 'left', span - 48, 0, 700);
    T(msg.detail, left + 24, 360, 24, m, SANS, 'left', span - 48);
    if (msg.sub) T(msg.sub, left + 24, 404, 20, m, SANS, 'left', span - 48);
    T('Covey 用量战报 · 值班指挥单', left, 1524, 17, m, SANS, 'left', 400);
    T(`${col.name}  ·  ${snap.tz}`, right, 1524, 17, m, SANS, 'right', 320);
    return { width: W, height: H, scale: SCALE };
  }

  // 第二格：核心头条 + 右侧 4 行遥测栏
  const h2 = 452;
  const splitX = 564;
  line(left, h2, right, h2, i, 1.6);
  line(splitX, h1, splitX, h2, i, 1.2);
  rect(splitX + 1, h1 + 1, right - splitX - 2, h2 - h1 - 2, t);

  T(ed.title, left + 22, 206, 42, i, SERIF, 'left', splitX - left - 44, 0.3, 700);
  const unitW = Math.min(200, 24 + ed.unit.length * 34);
  const numW = T(ed.number, left + 18, 362, 166, a, SERIF, 'left', splitX - left - 44 - unitW, -6, 700);
  T(ed.unit, left + 26 + numW, 358, 35, i, SERIF, 'left', unitW, 0, 700);
  T(ed.subtitle, left + 22, 422, 23, i, SANS, 'left', splitX - left - 44);

  const ratioWord: string = wordOf(snap, 'ratio', snap.busy_hours > 0 ? fix1(snap.hours / snap.busy_hours) : '—');
  const teleRows: readonly [string, string, string][] = [
    ['累计工时', `${wordOf(snap, 'hours', fix1(snap.hours))} h`, '重叠时段各计各账'],
    ['钟上时长', `${wordOf(snap, 'busy', fix1(snap.busy_hours))} h`, '至少一任务在跑'],
    ['并发峰值', `${snap.peak} 路`, snap.peak_at ? `首次到达 ${snap.peak_at}` : '按时间重叠实测'],
    ['并行倍率', ratioWord === '—' ? '—' : `${ratioWord} 倍`, `并行重叠 ${wordOf(snap, 'parallel', fix1(snap.parallel_hours))} h`],
  ];
  const rowH = (h2 - h1) / 4;
  teleRows.forEach(([k, v, sub], idx) => {
    const ry = h1 + idx * rowH;
    if (idx > 0) line(splitX + 1, ry, right - 1, ry, r, 0.8);
    T(k, splitX + 18, ry + 33, 18, m, SANS, 'left', 110);
    T(v, right - 18, ry + 36, 28, idx === 2 ? a : i, MONO, 'right', 150, -0.5, 700);
    T(sub, splitX + 18, ry + 61, 15, m, SANS, 'left', right - splitX - 36);
  });

  // 第三格：分时 / 逐日负荷图
  const h3 = 786;
  const daily = snap.days.length === 1;
  const monthly = snap.days.length > 10;
  const cut = Number(snap.cutoff.slice(0, 2)) + Number(snap.cutoff.slice(3, 5)) / 60;
  const bars = daily
    ? Array.from({ length: 8 }, (_, j) => snap.hourly.slice(j * 3, j * 3 + 3).reduce((x, y) => x + y, 0))
    : snap.days.map((d) => d.hours);
  const maxBar = Math.max(...bars, 1e-9);
  const bestIdx = biggestIndex(bars);
  const bestTag = daily ? `${pad2(bestIdx * 3)}:00–${pad2(bestIdx * 3 + 3)}:00` : dm(snap.days[bestIdx].date);

  T(daily ? '分时负荷（每 3 小时）' : '逐日负荷分布', left + 22, 492, 26, i, SANS, 'left', 340, 0, 700);
  T(
    `${bars.filter((b) => b === maxBar).length > 1 ? '并列最高  ' : '最高  '}${bestTag}  /  ${fix1(maxBar)} 小时`,
    right - 22,
    492,
    21,
    a,
    SANS,
    'right',
    420,
  );

  const chartL = left + 22;
  const chartR = right - 22;
  const chartW = chartR - chartL;
  const baseY = 706;
  const barMaxH = 148;
  line(chartL, baseY - barMaxH, chartR, baseY - barMaxH, r, 0.8, [4, 4]);
  line(chartL, baseY - barMaxH / 2, chartR, baseY - barMaxH / 2, r, 0.8, [4, 4]);

  const barStep = chartW / bars.length;
  const barGap = monthly ? 5 : barStep * 0.28;
  bars.forEach((b, j) => {
    const ctr = chartL + (j + 0.5) * barStep;
    const bh = (b / maxBar) * barMaxH;
    const hi = b === maxBar && b > 0;
    const future = daily && snap.partial && j * 3 >= cut;
    const ongoing = snap.partial && (daily ? j * 3 < cut && (j + 1) * 3 > cut : j === bars.length - 1);
    if (b > 0) rect(ctr - (barStep - barGap) / 2, baseY - bh, barStep - barGap, bh, hi ? a : i);
    if (!monthly) {
      T(future ? '—' : fix1(b), ctr, baseY - bh - 10, 22, hi ? a : future ? m : i, MONO, 'center', barStep - 4);
    }
    if (!monthly || j === 0 || j === bars.length - 1 || (j % 5 === 4 && j < bars.length - 3)) {
      const mark = daily ? `${pad2(j * 3)}–${pad2(j * 3 + 3)}` : monthly ? snap.days[j].date.slice(5).replace('-', '/') : weekDay(snap.days[j].date);
      const edge: CanvasTextAlign = monthly && j === 0 ? 'left' : monthly && j === bars.length - 1 ? 'right' : 'center';
      const at = edge === 'left' ? chartL : edge === 'right' ? chartR : ctr;
      T(`${mark}${ongoing ? '*' : ''}`, at, 736, monthly ? 18 : 20, hi ? a : m, MONO, edge, monthly ? 70 : barStep - 2);
    }
  });
  line(chartL, baseY + 1, chartR, baseY + 1, i, 1.6);
  T(
    snap.partial ? `* 截至 ${snap.cutoff}${daily ? ' · — 未到时段' : '，这天还没过完'}` : '* 整期已结束',
    chartL,
    768,
    17,
    m,
    SANS,
    'left',
    520,
  );
  T('单位 · 小时', chartR, 768, 17, m, SANS, 'right', 180);
  line(left, h3, right, h3, i, 1.5);

  // 第四格：96 格 15 分钟脉冲带 + 备注行
  const h4 = 1030;
  const hot = biggestIndex(snap.hourly);
  const highQ = Math.max(...snap.quarter, 1e-9);
  T('24 小时并发脉冲', chartL, 824, 26, i, SANS, 'left', 320, 0, 700);
  T(`${daily ? '' : '每日叠合 · '}每格 15 分钟 · 浅底为 00–07 夜班`, chartR, 824, 18, m, SANS, 'right', 460);

  rect(chartL, 842, (chartW * 7) / 24, 88, t);
  const qStep = chartW / 96;
  for (let j = 0; j < 96; j += 1) {
    const x = chartL + qStep * (j + 0.5);
    const qh = ((snap.quarter[j] ?? 0) / highQ) * 80;
    if (daily && snap.partial && j / 4 >= cut) {
      rect(x - 1, 926, 2, 2, r);
      continue;
    }
    if (qh > 0) rect(x - 2.2, 930 - Math.max(qh, 2), 4.4, Math.max(qh, 2), Math.floor(j / 4) === hot ? a : i);
  }
  line(chartL, 930, chartR, 930, i, 1.4);
  for (let j = 0; j <= 24; j += 3) {
    T(pad2(j), chartL + (chartW * j) / 24, 956, 18, m, MONO, j === 0 ? 'left' : j === 24 ? 'right' : 'center');
  }
  rect(left + 1, 976, span - 2, h4 - 977, t);
  line(left, 976, right, 976, r, 0.9);
  T('备注', chartL, 1011, 20, a, SANS, 'left', 60, 0, 700);
  T(ed.note, chartL + 60, 1011, 22, i, SERIF, 'left', chartW - 60);
  line(left, h4, right, h4, i, 1.6);

  // 第五格：2×2 运行台账（优先读 snap.words 与后端文案保持同口径）
  const h5 = 1366;
  const midY = (h4 + h5) / 2;
  const midX = left + span / 2;
  const cellW = span / 2 - 44;
  line(left, midY, right, midY, r, 1);
  line(midX, h4, midX, h5, r, 1);
  line(left, h5, right, h5, i, 1.6);

  const tk = snap.tokens;
  const asked = snap.tasks.created ? snap.questions : null;
  const autoWord: string = wordOf(snap, 'autonomy', snap.autonomy == null ? '—' : fix1(snap.autonomy));
  const autoNum = asked === 0 ? '0' : autoWord;
  const autoUnit = asked === 0 ? '次问你' : '轮问一次';
  const successWord: string = wordOf(snap, 'success', snap.tasks.success == null ? '—' : pct1(snap.tasks.success));
  const stepsWord: string = wordOf(snap, 'steps', amount(snap.tool_steps));

  // 左上：任务台账
  T('任务台账', left + 22, h4 + 34, 18, m, SANS, 'left', cellW);
  const doneW = T(String(snap.tasks.done), left + 22, h4 + 92, 46, i, MONO, 'left', 180, -1, 700);
  T('轮做完', left + 30 + doneW, h4 + 90, 21, i, SANS, 'left', 120);
  T(
    `新开 ${snap.tasks.created} · 停住 ${snap.tasks.stopped} · 跑通率 ${successWord}`,
    left + 22,
    h4 + 124,
    18,
    m,
    SANS,
    'left',
    cellW,
  );
  T(`工具调用 ${stepsWord} 次`, left + 22, h4 + 150, 18, i, SANS, 'left', cellW);

  // 右上：放手与夜班
  T('放手与夜班', midX + 22, h4 + 34, 18, m, SANS, 'left', cellW);
  const autoW = T(autoNum, midX + 22, h4 + 92, 46, i, MONO, 'left', 180, -1, 700);
  T(autoUnit, midX + 30 + autoW, h4 + 90, 21, i, SANS, 'left', 140);
  T(
    `问题卡 ${asked ?? 0} 张 · 凌晨 0–7 点 ${wordOf(snap, 'night', fix1(snap.night_hours))} 小时`,
    midX + 22,
    h4 + 124,
    18,
    m,
    SANS,
    'left',
    cellW,
  );
  T(
    `凌晨本人发起 ${snap.night_owner_turns} 轮 · 连跑 ${snap.streak} 天`,
    midX + 22,
    h4 + 150,
    18,
    i,
    SANS,
    'left',
    cellW,
  );

  // 左下：算力吞吐
  T('算力吞吐', left + 22, midY + 34, 18, m, SANS, 'left', cellW);
  const tokStr: string = tk.total ? wordOf(snap, 'tokens', amount(tk.total)) : '—';
  const [tokNum, tokTail] = tokStr.includes(' ') ? tokStr.split(' ') : [tokStr, ''];
  const tokW = T(tokNum, left + 22, midY + 92, 46, i, MONO, 'left', 200, -1, 700);
  if (tk.total) T(`${tokTail} Token`.trim(), left + 30 + tokW, midY + 90, 21, i, SANS, 'left', 150);
  const inWord: string = wordOf(snap, 'input', amount(tk.input));
  const outWord: string = wordOf(snap, 'output', amount(tk.output));
  const cacheWord: string = wordOf(snap, 'cache', tk.cache_ratio == null ? '—' : pct1(tk.cache_ratio));
  const speedWord: string = wordOf(snap, 'speed', tk.speed == null ? '—' : fixedHalfEven(tk.speed, 0));
  T(
    tk.total ? `输入 ${inWord} · 输出 ${outWord}` : '这期没有 Token 记录',
    left + 22,
    midY + 124,
    18,
    m,
    SANS,
    'left',
    cellW,
  );
  T(
    `缓存命中 ${cacheWord}${speedWord === '—' ? '' : ` · 均速 ${speedWord} Token/秒`}`,
    left + 22,
    midY + 150,
    18,
    i,
    SANS,
    'left',
    cellW,
  );

  // 右下：引擎与模型队列
  T('引擎与模型队列', midX + 22, midY + 34, 18, m, SANS, 'left', cellW);
  if (snap.engines.some((e) => e.share > 0)) {
    let ex = midX + 22;
    snap.engines.forEach((e, idx) => {
      const len = cellW * e.share;
      rect(ex, midY + 52, Math.max(len - 2, 0), 14, idx === 0 ? a : idx === 1 ? i : r);
      ex += len;
    });
    const engWords = [wordOf(snap, 'engine1Share', ''), wordOf(snap, 'engine2Share', '')];
    const engLine = snap.engines.slice(0, 2).map((e, idx) => {
      const shareStr = engWords[idx] && engWords[idx] !== '—' ? engWords[idx] : pct1(e.share);
      return `${e.name} ${shareStr}`;
    }).join('  ·  ');
    T(engLine, midX + 22, midY + 98, 20, i, SANS, 'left', cellW, 0, 600);
    const modLine = snap.models.filter((x) => x.share > 0).slice(0, 3).map((x) => `${x.name} ${pct1(x.share)}`).join(' · ');
    T(modLine ? `主要模型：${modLine}` : '主要模型：—', midX + 22, midY + 132, 17, m, SANS, 'left', cellW);
    T(`活跃 ${snap.active_days} 天 · ${snap.active_hours} 个钟点`, midX + 22, midY + 154, 17, m, SANS, 'left', cellW);
  } else {
    T('这期没有 Token 记录', midX + 22, midY + 96, 20, m, SANS, 'left', cellW);
  }

  // 第六格：底栏签收（左栏 66..506，右栏 526..762，中间恒定留 20 px 间距，20 字署名不叠字）
  T(
    ed.badge ? `徽章 · ${ed.badge.why}` : '全部指标由任务记录汇总，不含话题名与仓库路径。',
    left + 22,
    1414,
    21,
    i,
    SERIF,
    'left',
    440,
  );
  T('重叠工时相加 · 凌晨 0–7 点 · 8 小时折 1 工作日', left + 22, 1454, 17, m, SANS, 'left', 440);
  T(signature ? `署名 · ${signature}` : '匿名台账', 762, 1414, 19, i, SANS, 'right', 236, 0, 600);
  T(`${col.name}  ·  ${snap.tz}`, 762, 1454, 17, m, SANS, 'right', 236);
  drawQuailSeal(p, 774, 1384, 0.31, col);

  // 框外页脚
  T('Covey 用量战报 · 值班指挥单', left, 1524, 17, m, SANS, 'left', 420);
  T(`${snap.since} — ${snap.until}`, right, 1524, 17, m, MONO, 'right', 320);
  return { width: W, height: H, scale: SCALE };
}

/** 校验画布已完成指定版式的 2 倍绘制，拒绝导出浏览器默认的 300×150 空白画布 */
export function isCanvasReady(canvas: HTMLCanvasElement | null, layout: UsageReportLayout): boolean {
  if (!canvas) return false;
  const meta = LAYOUT_OPTIONS.find((x) => x.id === layout) ?? LAYOUT_OPTIONS[0];
  return canvas.width === meta.canvasWidth * SCALE && canvas.height === meta.canvasHeight * SCALE;
}

/** 统一渲染入口：按所选版式将战报绘制到 2 倍高清画布 */
export function renderUsageReport(
  canvas: HTMLCanvasElement,
  snap: UsageReportSnap,
  edition: UsageReportEdition | null,
  layout: UsageReportLayout,
  fallbackPalette: UsageReportPalette,
  signature = '',
  emptyHint = '',
): RenderResult {
  const cleanSig: string = sanitizeSignature(signature);

  if (layout === 'editorial') {
    if (!edition) {
      return drawEditorialEmpty(canvas, snap, fallbackPalette, emptyHint);
    }
    const poster: CoveyPosterGlobal | undefined = (typeof window !== 'undefined' ? window.CoveyPoster : undefined)
      ?? (globalThis as unknown as { CoveyPoster?: CoveyPosterGlobal }).CoveyPoster;
    if (!poster) throw new Error('共享特刊画布 poster.js 未加载');
    // 署名非空时替换页脚末尾时区位，避免 20 字署名与时区同时塞进 297 px 缩得太小
    const signedSnap: UsageReportSnap = cleanSig ? { ...snap, tz: cleanSig } : snap;
    poster.draw(canvas, signedSnap, edition);
    return { width: poster.W, height: poster.H, scale: poster.SCALE };
  }
  if (layout === 'journal') {
    return drawJournal(canvas, snap, edition, fallbackPalette, cleanSig, emptyHint);
  }
  return drawDispatch(canvas, snap, edition, fallbackPalette, cleanSig, emptyHint);
}

/** 将画布异步编码为 2 倍高清 PNG Blob */
export function canvasToPngBlob(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => {
    if (typeof canvas.toBlob !== 'function') {
      resolve(null);
      return;
    }
    canvas.toBlob((blob) => resolve(blob), 'image/png');
  });
}

/**
 * 复制画布 PNG 到系统剪贴板（同步发起 clipboard.write，保活 Safari / iOS / 飞书 iOS 用户手势）。
 * 若已预备好 Blob 则直接写入；否则把 Promise<Blob> 传给 ClipboardItem，全程不在 write 前 await。
 */
export async function copyCanvasToClipboard(
  canvas: HTMLCanvasElement,
  preparedBlob?: Blob | null,
): Promise<CopyImageStatus> {
  const CItem = (typeof window !== 'undefined'
    ? (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem
    : (globalThis as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem);
  if (typeof navigator === 'undefined' || !navigator.clipboard?.write || !CItem) {
    return 'unsupported';
  }
  const ENCODE_ERR = 'COVEY_PNG_ENCODE_FAILED';
  try {
    const payload: Blob | Promise<Blob> = preparedBlob ?? canvasToPngBlob(canvas).then((blob) => {
      if (!blob) throw new Error(ENCODE_ERR);
      return blob;
    });
    const item = new CItem({ 'image/png': payload as unknown as Blob });
    await navigator.clipboard.write([item]);
    return 'copied';
  } catch (err: unknown) {
    if (err instanceof Error && err.message === ENCODE_ERR) return 'failed';
    const name = err instanceof Error ? err.name : '';
    if (name === 'NotAllowedError' || name === 'SecurityError') return 'denied';
    if (name === 'NotSupportedError' || name === 'TypeError') return 'unsupported';
    return 'failed';
  }
}
