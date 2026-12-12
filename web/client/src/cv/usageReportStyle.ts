/**
 * 用量战报的色盘、文案筛选、占位符填数与手气抽签（纯函数）。
 * fnv / allowed / fill / headline / eligibleTemplates / badgeFor / pickStyle / buildEdition
 * 与 covey/core/report_style.py 同口径；drawLuckyPick 为网页端交互换一套（主动避开当前色盘组和文案）。
 * 条件和占位符只认快照里的 facts、words：一句文案出现在战报上时，它说的数字一定是这一期算出来的。
 */
import {
  USAGE_REPORT_PERIODS,
  type UsageReportEdition,
  type UsageReportPalette,
  type UsageReportResponse,
  type UsageReportPeriod,
  type UsageReportPeriodData,
  type UsageReportPick,
  type UsageReportSnap,
} from '@shared/api.interface';

export type UsageReportCompareOp = '==' | '>=' | '>' | '<' | '<=';
export type UsageReportCondition = readonly [string, UsageReportCompareOp, number | string];

export interface UsageReportVoice {
  id: string;
  note: string;
}

export interface UsageReportTemplate {
  id: string;
  voice: string;
  metric: string;
  title: string;
  subtitle: string;
  comment: string;
  when: readonly UsageReportCondition[];
}

export interface UsageReportBadge {
  id: string;
  name: string;
  tier: 'regular' | 'special' | string;
  metric: string;
  why: string;
  when: readonly UsageReportCondition[];
}

export interface UsageReportCopyBank {
  version: number;
  voices: readonly UsageReportVoice[];
  templates: readonly UsageReportTemplate[];
  badges: readonly UsageReportBadge[];
}

export type UsageReportLayout = 'editorial' | 'journal' | 'dispatch';

export interface UsageReportLayoutOption {
  id: UsageReportLayout;
  label: string;
  note: string;
  canvasWidth: number;
  canvasHeight: number;
}

export interface UsageReportPaletteGroup {
  group: string;
  items: readonly UsageReportPalette[];
}

export interface UsageReportOverrides {
  paletteId?: string | null;
  voice?: string | null;
  copyId?: string | null;
}

export const PERIOD_ORDER: readonly UsageReportPeriod[] = USAGE_REPORT_PERIODS;

/** 与下方用量明细及后端 PERIOD_WORDS 保持一致的周期叫法 */
export const PERIOD_LABELS: Record<UsageReportPeriod, string> = {
  today: '今天',
  yesterday: '昨天',
  week: '本周',
  last_week: '上周',
  '7d': '近 7 天',
  '30d': '近 30 天',
};

export const PERIOD_EDITION_NAMES: Record<UsageReportPeriod, string> = {
  today: '日报',
  yesterday: '日报',
  week: '周报',
  last_week: '周报',
  '7d': '七日刊',
  '30d': '月刊',
};

/** 选稿回落映射，与 covey/app/panels/usage_report.py 的 PICK_AS 一致 */
export const PICK_AS: Partial<Record<UsageReportPeriod, UsageReportPeriod>> = {
  yesterday: 'today',
  last_week: 'week',
};

export const LAYOUT_OPTIONS: readonly UsageReportLayoutOption[] = [
  { id: 'editorial', label: '特刊印刷', note: '报刊头版与鹌鹑木刻', canvasWidth: 900, canvasHeight: 1680 },
  { id: 'journal', label: '田野手账', note: '方格手账与模型配比', canvasWidth: 900, canvasHeight: 1760 },
  { id: 'dispatch', label: '值班指挥单', note: '值班台账与并发脉冲', canvasWidth: 900, canvasHeight: 1560 },
];

export const MAX_SIGNATURE_LEN = 20;

const RECENT = 7;
const SEED_RE = /^[A-Za-z0-9_-]{1,32}$/u;
const PLACEHOLDER_RE = /\{([\p{L}\p{N}_]+)\}/gu;
const CJK_PAIR_SPACE_RE = /([\u4e00-\u9fff]) +([\u4e00-\u9fff])/gu;
const CJK_NUM_RE = /([\u4e00-\u9fff])([0-9])/gu;
const NUM_CJK_RE = /([0-9%])([\u4e00-\u9fff])/gu;
// eslint-disable-next-line no-control-regex
const CTRL_AND_INVISIBLE_RE = /[\u0000-\u001f\u007f-\u009f\u200b\u200c\u200e\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]+/gu;
// 只清非组合 emoji 的孤立 ZWJ，保留 👩‍💻 / 🏳️‍🌈 / 👨‍👩‍👧‍👦 / 👩🏽‍💻 等完整组合
const STRAY_ZWJ_RE = /(?<!\p{Extended_Pictographic})(?<!\p{Emoji_Modifier})(?<!\ufe0f)\u200d|\u200d(?!\p{Extended_Pictographic})/gu;
const LONE_SURROGATE_RE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/gu;
const TRAILING_ZWJ_RE = /\u200d+$/u;
const REGIONAL_IND_RE = /[\u{1F1E6}-\u{1F1FF}]/gu;
interface GraphemeSegmenter {
  segment: (input: string) => Iterable<{ segment: string }>;
}
type IntlWithSegmenter = typeof Intl & {
  Segmenter?: new (locales?: string, options?: { granularity: 'grapheme' }) => GraphemeSegmenter;
};
const SegmenterCtor = typeof Intl !== 'undefined' ? (Intl as IntlWithSegmenter).Segmenter : undefined;
const GRAPHEME_SEG: GraphemeSegmenter | null = SegmenterCtor ? new SegmenterCtor(undefined, { granularity: 'grapheme' }) : null;

const HEADLINE_UNITS: Record<string, string> = {
  workdays: '个工作日',
  hours: '小时',
  peak: '个任务同跑',
  done: '轮',
  created: '轮',
  night: '小时',
  autonomy: '轮问一次',
  ratio: '倍并行',
  streak: '天没断',
};

const hasOwn = (obj: object, key: string): boolean => Object.prototype.hasOwnProperty.call(obj, key);

const isFiniteNum = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);

/** IEEE-754 精确二进制浮点逢五取偶（与 Python f"{x:.1f}" / f"{x:.0f}" 逐位一致） */
export function fixedHalfEven(value: number, digits: 0 | 1): string {
  if (!Number.isFinite(value)) return String(value);
  const neg: boolean = value < 0;
  const abs: number = Math.abs(value);
  if (abs >= 1e20) {
    const body = `${BigInt(abs).toString()}${digits === 1 ? '.0' : ''}`;
    return neg ? `-${body}` : body;
  }
  // Number.prototype.toFixed(20) 展开 IEEE-754 binary64 精确值（不同于 Intl 最短十进制串）
  const exact: string = abs.toFixed(20);
  const dot: number = exact.indexOf('.');
  const intPart: string = exact.slice(0, dot);
  const fracPart: string = exact.slice(dot + 1);
  const keepFrac: string = fracPart.slice(0, digits);
  const nextDigit: string = fracPart[digits];
  const tail: string = fracPart.slice(digits + 1);
  let scaled: bigint = BigInt(intPart + keepFrac);
  const roundUp: boolean =
    nextDigit > '5'
    || (nextDigit === '5' && (/[^0]/u.test(tail) || scaled % 2n !== 0n));
  if (roundUp) scaled += 1n;
  if (scaled === 0n) return digits === 1 ? '0.0' : '0';
  const raw: string = scaled.toString();
  const formatted: string = digits === 0
    ? raw
    : `${raw.length > 1 ? raw.slice(0, -1) : '0'}.${raw.slice(-1)}`;
  return neg ? `-${formatted}` : formatted;
}

function compare(op: UsageReportCompareOp, a: number, b: number): boolean {
  switch (op) {
    case '==': return a === b;
    case '>=': return a >= b;
    case '>': return a > b;
    case '<': return a < b;
    case '<=': return a <= b;
    default: return false;
  }
}

/** 32 位 FNV-1a，逐个 UTF-16 码元计算，与 core/report_style.py 的 fnv 一致 */
export function fnv(...parts: string[]): number {
  let value = 2166136261;
  const joined: string = parts.join('/');
  for (let i = 0; i < joined.length; i += 1) {
    value ^= joined.charCodeAt(i);
    value = Math.imul(value, 16777619) >>> 0;
  }
  return value >>> 0;
}

/** 大数按亿、万排版：26.2 亿、15.0 万、904（银行家舍入，与 Python 一致） */
export function amount(value: number): string {
  if (value >= 1e8) return `${fixedHalfEven(value / 1e8, 1)} 亿`;
  if (value >= 1e4) return `${fixedHalfEven(value / 1e4, 1)} 万`;
  return String(Math.trunc(value));
}

/** 模板或徽章的 when 条件是否全部成立；右值以 $ 开头时读取同名事实字段 */
export function allowed(
  entry: { when: readonly UsageReportCondition[] },
  facts: Record<string, number | null>,
): boolean {
  for (const [field, op, rawRight] of entry.when) {
    const a: number | null | undefined = hasOwn(facts, field) ? facts[field] : null;
    const b: number | null | undefined = typeof rawRight === 'string' && rawRight.startsWith('$')
      ? (hasOwn(facts, rawRight.slice(1)) ? facts[rawRight.slice(1)] : null)
      : typeof rawRight === 'number'
        ? rawRight
        : null;
    if (!isFiniteNum(a) || !isFiniteNum(b) || !compare(op, a, b)) return false;
  }
  return true;
}

/** 填充 {占位符} 并按中文排版规则调整中数空格（只查自身属性，不走原型链） */
export function fill(text: string, words: Record<string, string>): string {
  const replaced: string = text.replace(PLACEHOLDER_RE, (_, key: string) => {
    if (!hasOwn(words, key)) throw new Error(`文案占位符 ${key} 没有对应的数`);
    return words[key];
  });
  return replaced
    .replace(CJK_PAIR_SPACE_RE, '$1$2')
    .replace(CJK_NUM_RE, '$1 $2')
    .replace(NUM_CJK_RE, '$1 $2');
}

/** 大数字和单位（与 core/report_style.py 的 headline 一致） */
export function headline(
  metric: string,
  facts: Record<string, number | null>,
  words: Record<string, string>,
): [string, string] {
  if (metric === 'tokens') {
    const total: number = facts.tokens ?? 0;
    if (total >= 1e4) {
      const formatted: string = amount(total);
      const cut: number = formatted.lastIndexOf(' ');
      const num: string = cut >= 0 ? formatted.slice(0, cut) : formatted;
      const unit: string = cut >= 0 ? formatted.slice(cut + 1) : '';
      return [num, `${unit} Token`.trim()];
    }
    return [hasOwn(words, 'tokens') ? words.tokens : '0', 'Token'];
  }
  if (metric === 'steps') {
    const formatted: string = amount(facts.steps ?? 0);
    const cut: number = formatted.indexOf(' ');
    const num: string = cut >= 0 ? formatted.slice(0, cut) : formatted;
    const unit: string = cut >= 0 ? formatted.slice(cut + 1) : '';
    return [num, unit ? `${unit}次调用` : '次调用'];
  }
  if (metric === 'cache') {
    return [fixedHalfEven((facts.cacheRatio ?? 0) * 100, 1), '% 命中'];
  }
  if (metric === 'success') {
    return [fixedHalfEven((facts.success ?? 0) * 100, 1), '% 跑通'];
  }
  if (metric === 'engine') {
    return [fixedHalfEven((facts.engine1Share ?? 0) * 100, 0), `% 走 ${hasOwn(words, 'engine1') ? words.engine1 : ''}`];
  }
  return [hasOwn(words, metric) ? words[metric] : '—', hasOwn(HEADLINE_UNITS, metric) ? HEADLINE_UNITS[metric] : ''];
}

/** 这一期满足 when 条件的全部文案 */
export function eligibleTemplates(
  facts: Record<string, number | null>,
  bank: UsageReportCopyBank,
): UsageReportTemplate[] {
  return bank.templates.filter((entry) => allowed(entry, facts));
}

/** 按 5 种口吻整理本期可用文案（保留 copy.json 的口吻顺序） */
export function eligibleByVoice(
  facts: Record<string, number | null>,
  bank: UsageReportCopyBank,
): { voice: UsageReportVoice; templates: UsageReportTemplate[] }[] {
  const ok: UsageReportTemplate[] = eligibleTemplates(facts, bank);
  return bank.voices.map((voice) => ({
    voice,
    templates: ok.filter((t) => t.voice === voice.id),
  }));
}

/** 与文案最搭的一枚满足门槛的徽章；一枚都不够格时返回 null */
export function badgeFor(
  template: UsageReportTemplate,
  facts: Record<string, number | null>,
  bank: UsageReportCopyBank,
): UsageReportBadge | null {
  let best: UsageReportBadge | null = null;
  let bestScore = -Infinity;
  for (const entry of bank.badges) {
    if (!allowed(entry, facts)) continue;
    const night: number = template.voice === '夜班闲聊' && entry.metric === 'night' ? 1 : 0;
    const score: number = 3 * Number(entry.metric === template.metric) + 2 * Number(entry.tier === 'special') + 5 * night;
    if (score > bestScore) {
      bestScore = score;
      best = entry;
    }
  }
  return best;
}

function choose<T extends { id: string }>(
  items: readonly T[],
  key: 'palette' | 'copy',
  minorKey: keyof T,
  day: string,
  period: string,
  recent: readonly Record<string, string | undefined>[],
  seed: string,
): T {
  let pool: T[] = [...items];
  if (!seed) {
    for (const past of recent) {
      const rest: T[] = pool.filter((item) => item.id !== past[key]);
      if (rest.length === 0) break;
      pool = rest;
    }
  }
  if (recent.length > 0) {
    const prevMinor: string | undefined = recent[0][minorKey as string];
    const other: T[] = pool.filter((item) => String(item[minorKey]) !== prevMinor);
    if (other.length > 0) pool = other;
  }
  return pool[fnv(day, period, key, seed) % pool.length];
}

/** 按日期或手气种子挑一套色盘与文案（与 core/report_style.py 的 pick 同口径） */
export function pickStyle(
  day: string,
  period: string,
  facts: Record<string, number | null>,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
  history: readonly UsageReportPick[] = [],
  seed = '',
): UsageReportPick | null {
  if (seed && !SEED_RE.test(seed)) {
    throw new Error('种子只能是 1 到 32 个字母、数字、下划线或连字符');
  }
  const texts: UsageReportTemplate[] = eligibleTemplates(facts, bank);
  if (texts.length === 0 || palettes.length === 0) return null;
  const textIds = new Set<string>(texts.map((entry) => entry.id));
  const paletteIds = new Set<string>(palettes.map((entry) => entry.id));
  if (!seed) {
    const kept = history.find(
      (h) => h.date === day && h.period === period && textIds.has(h.copy) && paletteIds.has(h.palette),
    );
    if (kept) return { ...kept };
  }
  const recent: UsageReportPick[] = history
    .filter((h) => h.period === period && String(h.date ?? '') < day)
    .sort((a, b) => String(b.date ?? '').localeCompare(String(a.date ?? '')))
    .slice(0, RECENT);
  const color = choose(
    palettes,
    'palette',
    'group',
    day,
    period,
    recent.map((h) => ({ palette: h.palette, group: h.group })),
    seed,
  );
  const text = choose(
    texts,
    'copy',
    'voice',
    day,
    period,
    recent.map((h) => ({ copy: h.copy, voice: h.voice })),
    seed,
  );
  return { date: day, period, palette: color.id, copy: text.id, group: color.group, voice: text.voice };
}

/** 填好数的战报成稿；文案不满足这一期的 when 条件时抛错 */
export function buildEdition(
  snap: UsageReportSnap,
  paletteId: string,
  copyId: string,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
): UsageReportEdition {
  const palette = palettes.find((p) => p.id === paletteId);
  const template = bank.templates.find((t) => t.id === copyId);
  if (!palette || !template) throw new Error(`没有这套色盘或文案：${paletteId} ${copyId}`);
  if (!allowed(template, snap.facts)) throw new Error(`文案 ${copyId} 和这一期的数对不上`);
  const [number, unit] = headline(template.metric, snap.facts, snap.words);
  const badge = badgeFor(template, snap.facts, bank);
  return {
    palette: { ...palette },
    copy: copyId,
    voice: template.voice,
    metric: template.metric,
    title: fill(template.title, snap.words),
    number,
    unit: fill(unit, snap.words),
    subtitle: fill(template.subtitle, snap.words),
    note: fill(template.comment, snap.words),
    badge: badge ? { name: badge.name, why: fill(badge.why, snap.words) } : null,
  };
}

/** 按 palettes.json 的自然顺序分组 */
export function groupPalettes(palettes: readonly UsageReportPalette[]): UsageReportPaletteGroup[] {
  const map = new Map<string, UsageReportPalette[]>();
  for (const p of palettes) {
    const list = map.get(p.group);
    if (list) list.push(p);
    else map.set(p.group, [p]);
  }
  return [...map.entries()].map(([group, items]) => ({ group, items }));
}

/** 手气抽签（网页交互重抽）：换一套不同的色盘和可用文案（尽量同时换掉色盘组和文案） */
export function drawLuckyPick(
  snap: UsageReportSnap,
  currentPaletteId: string | null,
  currentCopyId: string | null,
  roll: number,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
  voiceFilter?: string | null,
): { paletteId: string; copyId: string; voice: string; nextRoll: number } | null {
  const allEligible: UsageReportTemplate[] = eligibleTemplates(snap.facts, bank);
  if (allEligible.length === 0 || palettes.length === 0) return null;
  const scoped: UsageReportTemplate[] = voiceFilter
    ? allEligible.filter((t) => t.voice === voiceFilter)
    : allEligible;
  const copyPool: UsageReportTemplate[] = scoped.length > 0 ? scoped : allEligible;
  const currentPalette = palettes.find((p) => p.id === currentPaletteId) ?? null;

  for (let step = 1; step <= 24; step += 1) {
    const nextRoll: number = roll + step;
    const seed = `lucky-${nextRoll}`;
    const pPool: readonly UsageReportPalette[] = currentPalette && palettes.length > 1
      ? palettes.filter((p) => p.group !== currentPalette.group)
      : palettes;
    const pal: UsageReportPalette = (pPool.length > 0 ? pPool : palettes)[fnv(snap.until, snap.period, 'palette', seed) % (pPool.length > 0 ? pPool.length : palettes.length)];
    const cPool: readonly UsageReportTemplate[] = currentCopyId && copyPool.length > 1
      ? copyPool.filter((t) => t.id !== currentCopyId)
      : copyPool;
    const tpl: UsageReportTemplate = cPool[fnv(snap.until, snap.period, 'copy', seed) % cPool.length];
    if (pal.id !== currentPaletteId || tpl.id !== currentCopyId || (palettes.length === 1 && copyPool.length === 1)) {
      return { paletteId: pal.id, copyId: tpl.id, voice: tpl.voice, nextRoll };
    }
  }
  const fallbackPal: UsageReportPalette = palettes.find((p) => p.id !== currentPaletteId) ?? palettes[0];
  const fallbackTpl: UsageReportTemplate = copyPool.find((t) => t.id !== currentCopyId) ?? copyPool[0];
  return { paletteId: fallbackPal.id, copyId: fallbackTpl.id, voice: fallbackTpl.voice, nextRoll: roll + 1 };
}

/** 在当前口吻或全量可用文案中切到下一句 */
export function nextEligibleCopy(
  snap: UsageReportSnap,
  currentCopyId: string | null,
  voiceFilter: string | null,
  bank: UsageReportCopyBank,
): UsageReportTemplate | null {
  const allEligible: UsageReportTemplate[] = eligibleTemplates(snap.facts, bank);
  if (allEligible.length === 0) return null;
  const scoped: UsageReportTemplate[] = voiceFilter
    ? allEligible.filter((t) => t.voice === voiceFilter)
    : allEligible;
  const pool: UsageReportTemplate[] = scoped.length > 0 ? scoped : allEligible;
  const idx: number = pool.findIndex((t) => t.id === currentCopyId);
  return pool[(idx + 1) % pool.length];
}

/** 结合后端缓存成稿与前端覆盖选项，严格产出合规成稿（无工时或无匹配文案时返回 null） */
export function resolveEdition(
  periodData: UsageReportPeriodData | null | undefined,
  overrides: UsageReportOverrides,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
): UsageReportEdition | null {
  if (!periodData || !(periodData.snap.hours > 0)) return null;
  const { snap, edition: cached } = periodData;
  const hasOverride = Boolean(overrides.paletteId || overrides.copyId || overrides.voice);
  if (!hasOverride && cached) return cached;

  const okTemplates: UsageReportTemplate[] = eligibleTemplates(snap.facts, bank);
  if (okTemplates.length === 0 || palettes.length === 0) return null;

  const pickPeriod: UsageReportPeriod = PICK_AS[snap.period] ?? snap.period;
  const autoPick: UsageReportPick | null = !cached
    ? pickStyle(snap.until, pickPeriod, snap.facts, palettes, bank)
    : null;

  const paletteId: string = overrides.paletteId && palettes.some((p) => p.id === overrides.paletteId)
    ? overrides.paletteId
    : (cached?.palette.id && palettes.some((p) => p.id === cached.palette.id)
      ? cached.palette.id
      : (autoPick?.palette && palettes.some((p) => p.id === autoPick.palette) ? autoPick.palette : palettes[0].id));

  let chosen: UsageReportTemplate | undefined;
  if (overrides.copyId) {
    const exact = okTemplates.find((t) => t.id === overrides.copyId);
    if (exact && (!overrides.voice || exact.voice === overrides.voice)) chosen = exact;
  }
  if (!chosen && overrides.voice) {
    const inVoice = okTemplates.filter((t) => t.voice === overrides.voice);
    if (inVoice.length > 0) {
      chosen = inVoice[fnv(snap.until, snap.period, 'voice', overrides.voice) % inVoice.length];
    }
  }
  if (!chosen && cached) {
    chosen = okTemplates.find((t) => t.id === cached.copy);
  }
  if (!chosen) {
    chosen = okTemplates.find((t) => t.id === autoPick?.copy) ?? okTemplates[0];
  }
  return buildEdition(snap, paletteId, chosen.id, palettes, bank);
}

/** 首次进入时的默认周期：今天有工时则停在今天；凌晨今天为空时，自动落到第一个有战报或有工时的周期 */
export function pickInitialPeriod(
  report: UsageReportResponse | null | undefined,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
): UsageReportPeriod {
  if (!report?.periods) return 'today';
  if ((report.periods.today?.snap.hours ?? 0) > 0) return 'today';
  const withEdition = PERIOD_ORDER.find((key) => Boolean(resolveEdition(report.periods[key], {}, palettes, bank)));
  if (withEdition) return withEdition;
  const withHours = PERIOD_ORDER.find((key) => (report.periods[key]?.snap.hours ?? 0) > 0);
  return withHours ?? 'today';
}

/** 按实际有战报成稿的其他周期拼接真实空态引导语；全部为空时不点名任何周期 */
export function availablePeriodsHint(
  report: UsageReportResponse | null | undefined,
  current: UsageReportPeriod,
  palettes: readonly UsageReportPalette[],
  bank: UsageReportCopyBank,
): string {
  if (!report?.periods) return '';
  const ready: string[] = PERIOD_ORDER
    .filter((key) => key !== current && Boolean(resolveEdition(report.periods[key], {}, palettes, bank)))
    .slice(0, 3)
    .map((key) => PERIOD_LABELS[key]);
  if (ready.length === 0) return '';
  if (ready.length === 1) return `也可以先切到${ready[0]}看看`;
  if (ready.length === 2) return `也可以先切到${ready[0]}或${ready[1]}看看`;
  return `也可以先切到${ready[0]}、${ready[1]}或${ready[2]}看看`;
}

/** 脱敏署名清洗：去控制字符、零宽/双向控制符、孤立代理项、网址与路径，按字素边界限 20 码点且保留组合 emoji */
export function sanitizeSignature(raw: string | null | undefined): string {
  if (!raw) return '';
  const clean: string = raw
    .replace(LONE_SURROGATE_RE, '')
    .replace(CTRL_AND_INVISIBLE_RE, ' ')
    .replace(STRAY_ZWJ_RE, ' ')
    .replace(/(?:https?|ftp|file):\/\/\S+/giu, '')
    .replace(/(?:^|\s)(?:\/|~\/|\.\.?\/|[A-Za-z]:\\)\S*/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
  let out: string;
  if (GRAPHEME_SEG) {
    let acc = '';
    let count = 0;
    for (const { segment } of GRAPHEME_SEG.segment(clean)) {
      const len: number = [...segment].length;
      if (count + len > MAX_SIGNATURE_LEN) break;
      acc += segment;
      count += len;
    }
    out = acc.replace(TRAILING_ZWJ_RE, '').trim();
  } else {
    out = [...clean].slice(0, MAX_SIGNATURE_LEN).join('').replace(TRAILING_ZWJ_RE, '').trim();
    const flags: RegExpMatchArray | null = out.match(REGIONAL_IND_RE);
    if (flags && flags.length % 2 === 1 && /[\u{1F1E6}-\u{1F1FF}]$/u.test(out)) {
      out = [...out].slice(0, -1).join('').trim();
    }
  }
  return out;
}

/** 导出的 2 倍高清 PNG 文件名 */
export function reportFilename(period: UsageReportPeriod, snap: UsageReportSnap, layout: UsageReportLayout): string {
  const periodWord: string = PERIOD_LABELS[period].replace(/\s+/gu, '');
  const layoutWord: string = layout === 'editorial' ? '' : `-${LAYOUT_OPTIONS.find((x) => x.id === layout)?.label ?? layout}`;
  return `covey-用量战报-${periodWord}${layoutWord}-${snap.until}.png`;
}
