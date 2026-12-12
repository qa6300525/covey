// 用量战报单测（共享资产一致性、选稿与银行家舍入对拍、原型链防护、空态与默认周期、署名清洗、WebKit 同步复制与样式守卫）
// 运行：npm run test:usage-report
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import {
  LAYOUT_OPTIONS,
  MAX_SIGNATURE_LEN,
  PERIOD_LABELS,
  PERIOD_ORDER,
  PICK_AS,
  allowed,
  amount,
  availablePeriodsHint,
  badgeFor,
  buildEdition,
  drawLuckyPick,
  eligibleByVoice,
  eligibleTemplates,
  fill,
  fixedHalfEven,
  fnv,
  groupPalettes,
  headline,
  nextEligibleCopy,
  pickInitialPeriod,
  pickStyle,
  reportFilename,
  resolveEdition,
  sanitizeSignature,
} from '../client/src/cv/usageReportStyle.ts';
import {
  copyCanvasToClipboard,
  emptyCopyFor,
  isCanvasReady,
} from '../client/src/cv/usageReportCanvas.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const REPO = path.resolve(WEB, '..');
const ASSET_SRC = path.join(REPO, 'covey', 'assets', 'usage_report');
const ASSET_WEB = path.join(WEB, 'client', 'src', 'cv', 'usage-report');
const CV = path.join(WEB, 'client', 'src', 'cv');

const PALETTES = JSON.parse(fs.readFileSync(path.join(ASSET_WEB, 'palettes.json'), 'utf8'));
const COPY_BANK = JSON.parse(fs.readFileSync(path.join(ASSET_WEB, 'copy.json'), 'utf8'));

function sampleSnap(overrides = {}) {
  const facts = {
    days: 1,
    single: 1,
    partial: 1,
    thisWeek: 0,
    hourNow: 21,
    hours: 158.01,
    workdays: 19.75125,
    busyHours: 21.1,
    parallelHours: 20.5,
    ratio: 7.4886,
    peak: 19,
    hotHour: 2,
    night: 58.956,
    nightRatio: 0.373,
    nights: 1,
    nightOwner: 0,
    done: 723,
    created: 742,
    stops: 10,
    settled: 733,
    success: 723 / 733,
    mod100: 23,
    bestDone: 723,
    bestHours: 158.01,
    active: 1,
    activeHours: 21,
    streak: 14,
    weekendHours: 158.01,
    questions: 35,
    autonomy: 742 / 35,
    steps: 28500,
    tokens: 6_130_000_000,
    output: 120_000_000,
    cacheRatio: 0.971,
    speed: 83,
    engine1Share: 0.602,
    engine2Share: 0.373,
    ...(overrides.facts || {}),
  };
  const words = {
    period: '今天',
    days: '1',
    active: '1',
    hours: '158.0',
    workdays: '19.8',
    busy: '21.1',
    parallel: '20.5',
    average: '7.5',
    ratio: '7.5',
    peak: '19',
    peakAt: '02:30',
    chairs: '11',
    slot: '02:00–03:00',
    hot: '14.1',
    hotShare: '8.9%',
    night: '59.0',
    nightShare: '37.3%',
    nightSlot: '02:00–03:00',
    nightHot: '14.1',
    nights: '1',
    nightOwner: '0',
    best: '12 月 12 日',
    bestHours: '158.0',
    bestDone: '723',
    bestShare: '100.0%',
    done: '723',
    created: '742',
    stops: '10',
    settled: '733',
    success: '98.6%',
    zheng: '144',
    cutoff: '21:11',
    lastWeekday: '周六',
    streak: '14',
    streakFrom: '11 月 29 日',
    endDay: '12 月 12 日',
    weekendHours: '158.0',
    questions: '35',
    autonomy: '21.2',
    steps: '2.9 万',
    stepsPer: '38.4',
    tokens: '61.3 亿',
    input: '60.1 亿',
    output: '1.2 亿',
    cache: '97.1%',
    speed: '83',
    engine1: 'Claude Code',
    engine2: 'Antigravity',
    engine1Share: '60.2%',
    engine2Share: '37.3%',
    ...(overrides.words || {}),
  };
  return {
    v: 1,
    period: 'today',
    since: '2026-12-12',
    until: '2026-12-12',
    partial: true,
    cutoff: '21:11',
    generated_at: 1797081114,
    tz: 'UTC+8',
    days: [{ date: '2026-12-12', hours: 158.01, tasks: 742, done: 723, peak: 19, night: 58.956, weekend: true }],
    hourly: Array.from({ length: 24 }, (_, h) => (h === 2 ? 14.1 : 6.0)),
    quarter: Array.from({ length: 96 }, (_, q) => (q === 10 ? 3.5 : 1.5)),
    hours: 158.01,
    busy_hours: 21.1,
    parallel_hours: 20.5,
    peak: 19,
    peak_at: '02:30',
    night_hours: 58.956,
    night_days: 1,
    night_owner_turns: 0,
    tasks: { created: 742, done: 723, stopped: 10, cancelled: 4, open: 5, settled: 733, success: 723 / 733 },
    tool_steps: 28500,
    questions: 35,
    autonomy: 742 / 35,
    tokens: { total: 6_130_000_000, input: 6_010_000_000, cache: 5_835_710_000, output: 120_000_000, cache_ratio: 0.971, speed: 83, untracked: 0 },
    engines: [{ name: 'Claude Code', share: 0.602 }, { name: 'Antigravity', share: 0.373 }, { name: 'Codex', share: 0.025 }],
    models: [{ name: 'Opus 5.5', share: 0.58 }, { name: 'Gemini 4 Neon', share: 0.37 }, { name: 'GPT-5 Codex', share: 0.05 }],
    active_days: 1,
    active_hours: 21,
    streak: 14,
    streak_from: '2026-11-29',
    ...overrides,
    facts,
    words,
  };
}

test('共享资产镜像与 covey/assets/usage_report/ 逐字节一致，含 52 套色盘（7 组）、72 句文案（5 口吻）和 39 枚徽章', () => {
  if (fs.existsSync(ASSET_SRC)) {
    for (const file of ['palettes.json', 'copy.json', 'poster.js']) {
      assert.ok(
        fs.readFileSync(path.join(ASSET_SRC, file)).equals(fs.readFileSync(path.join(ASSET_WEB, file))),
        `${file} 与核心资产不一致，请运行 node scripts/sync-usage-report.mjs`,
      );
    }
  }
  assert.equal(PALETTES.length, 52);
  const groups = groupPalettes(PALETTES);
  assert.equal(groups.length, 7);
  assert.equal(PALETTES.filter((p) => p.mode === 'light').length, 38);
  assert.equal(PALETTES.filter((p) => p.mode === 'dark').length, 14);
  assert.equal(COPY_BANK.voices.length, 5);
  assert.equal(COPY_BANK.templates.length, 72);
  assert.equal(COPY_BANK.badges.length, 39);
});

test('fnv、pickStyle、buildEdition 与银行家舍入（amount/headline）与 Python core/report_style.py 逐位对齐', () => {
  const snap = sampleSnap();
  // 恰好一半的银行家舍入：26.25 亿 -> 26.2 亿，1.25 万 -> 1.2 万，0.9725 -> 97.2%，0.625 -> 62%
  assert.equal(fixedHalfEven(82.5, 0), '82');
  assert.equal(fixedHalfEven(83.5, 0), '84');
  assert.equal(amount(2_625_000_000), '26.2 亿');
  assert.equal(amount(12_500), '1.2 万');
  assert.deepEqual(headline('tokens', { ...snap.facts, tokens: 2_625_000_000 }, snap.words), ['26.2', '亿 Token']);
  assert.deepEqual(headline('cache', { ...snap.facts, cacheRatio: 0.9725 }, snap.words), ['97.2', '% 命中']);
  assert.deepEqual(headline('success', { ...snap.facts, success: 0.0125 }, snap.words), ['1.2', '% 跑通']);
  assert.deepEqual(headline('engine', { ...snap.facts, engine1Share: 0.625 }, snap.words), ['62', '% 走 Claude Code']);

  if (fs.existsSync(path.join(REPO, 'covey', 'core', 'report_style.py'))) {
    const pyScript = [
      'import json, sys',
      `sys.path.insert(0, ${JSON.stringify(REPO)})`,
      'from covey.core import report_style',
      'snap = json.loads(sys.argv[1])',
      'out = {',
      '  "fnv1": report_style.fnv("2026-12-12", "today", "palette", ""),',
      '  "fnv2": report_style.fnv("2026-12-12", "30d", "copy", "seed_9"),',
      '  "fnv_cjk": report_style.fnv("中文", "测试"),',
      '  "pick_today": report_style.pick("2026-12-12", "today", snap["facts"]),',
      '  "pick_seed": report_style.pick("2026-12-12", "today", snap["facts"], seed="s42"),',
      '  "edition": report_style.edition(snap, "p35", "c17"),',
      '  "eligible": [t["id"] for t in report_style.eligible(snap["facts"])],',
      '  "amt_2625": report_style.amount(2625000000),',
      '  "amt_12500": report_style.amount(12500),',
      '  "hl_cache": list(report_style.headline("cache", {**snap["facts"], "cacheRatio": 0.9725}, snap["words"])),',
      '  "hl_engine": list(report_style.headline("engine", {**snap["facts"], "engine1Share": 0.625}, snap["words"])),',
      '}',
      'print(json.dumps(out, ensure_ascii=False))',
    ].join('\n');
    const py = JSON.parse(execFileSync('python3', ['-B', '-c', pyScript, JSON.stringify(snap)], { encoding: 'utf8' }));
    assert.equal(fnv('2026-12-12', 'today', 'palette', ''), py.fnv1);
    assert.equal(fnv('2026-12-12', '30d', 'copy', 'seed_9'), py.fnv2);
    assert.equal(fnv('中文', '测试'), py.fnv_cjk);
    assert.deepEqual(pickStyle('2026-12-12', 'today', snap.facts, PALETTES, COPY_BANK), py.pick_today);
    assert.deepEqual(pickStyle('2026-12-12', 'today', snap.facts, PALETTES, COPY_BANK, [], 's42'), py.pick_seed);
    assert.deepEqual(buildEdition(snap, 'p35', 'c17', PALETTES, COPY_BANK), py.edition);
    assert.deepEqual(eligibleTemplates(snap.facts, COPY_BANK).map((t) => t.id), py.eligible);
    assert.equal(amount(2_625_000_000), py.amt_2625);
    assert.equal(amount(12_500), py.amt_12500);
    assert.deepEqual(headline('cache', { ...snap.facts, cacheRatio: 0.9725 }, snap.words), py.hl_cache);
    assert.deepEqual(headline('engine', { ...snap.facts, engine1Share: 0.625 }, snap.words), py.hl_engine);
  }
});

test('when 条件与 fill 严格防护：不走原型链，Unicode 未知占位符抛错，缺字段判不成立', () => {
  const snap = sampleSnap();
  const badgesByName = Object.fromEntries(COPY_BANK.badges.map((b) => [b.name, b]));
  const tplById = Object.fromEntries(COPY_BANK.templates.map((t) => [t.id, t]));

  assert.equal(allowed(badgesByName['四桌加一'], { ...snap.facts, peak: 17 }), true);
  assert.equal(allowed(badgesByName['四桌加一'], { ...snap.facts, peak: 16 }), false);
  assert.equal(allowed(badgesByName['五桌缺一'], { ...snap.facts, peak: 19 }), true);
  assert.equal(allowed(badgesByName['熬夜的是机器'], { ...snap.facts, night: 4, nightOwner: 0 }), true);
  assert.equal(allowed(badgesByName['熬夜的是机器'], { ...snap.facts, night: 4, nightOwner: 1 }), false);
  assert.equal(allowed(tplById.c07, { ...snap.facts, days: 7, workdays: 10 }), true);
  assert.equal(allowed(tplById.c07, { ...snap.facts, days: 7, workdays: 5 }), false);
  assert.equal(allowed(tplById.c72, { ...snap.facts, engine2Share: null }), false);
  assert.equal(allowed(tplById.c71, { ...snap.facts, speed: null }), false);
  assert.equal(allowed({ when: [['constructor', '>=', 0]] }, snap.facts), false);

  for (const badKey of ['{constructor}', '{toString}', '{__proto__}', '{hasOwnProperty}', '{中文}']) {
    assert.throws(() => fill(badKey, snap.words), /没有对应的数/u, `${badKey} 不应穿透原型链`);
  }

  assert.throws(() => buildEdition(snap, 'p01', 'c01', PALETTES, COPY_BANK), /对不上/u);
  for (const tpl of COPY_BANK.templates) {
    for (const k of ['title', 'subtitle', 'comment']) {
      const filled = fill(tpl[k], snap.words);
      assert.doesNotMatch(filled, /\{\w+\}/u, `${tpl.id}.${k} 残留占位符`);
    }
  }
  for (const b of COPY_BANK.badges) {
    const filled = fill(b.why, snap.words);
    assert.doesNotMatch(filled, /\{\w+\}/u, `${b.id}.why 残留占位符`);
  }
});

test('headline、badgeFor 与 resolveEdition（含 yesterday/last_week 回落映射对齐后端 PICK_AS）', () => {
  const snap = sampleSnap();
  assert.equal(amount(6_130_000_000), '61.3 亿');
  assert.equal(amount(154_000), '15.4 万');
  assert.equal(amount(904), '904');
  assert.deepEqual(headline('tokens', snap.facts, snap.words), ['61.3', '亿 Token']);
  assert.deepEqual(headline('tokens', { ...snap.facts, tokens: 850 }, { ...snap.words, tokens: '850' }), ['850', 'Token']);
  assert.deepEqual(headline('steps', { ...snap.facts, steps: 154_000 }, snap.words), ['15.4', '万次调用']);
  assert.deepEqual(headline('steps', { ...snap.facts, steps: 320 }, snap.words), ['320', '次调用']);
  assert.deepEqual(headline('cache', snap.facts, snap.words), ['97.1', '% 命中']);
  assert.deepEqual(headline('success', snap.facts, snap.words), ['98.6', '% 跑通']);
  assert.deepEqual(headline('engine', snap.facts, snap.words), ['60', '% 走 Claude Code']);

  const nightTpl = COPY_BANK.templates.find((t) => t.voice === '夜班闲聊');
  const nightBadge = badgeFor(nightTpl, snap.facts, COPY_BANK);
  assert.ok(nightBadge && nightBadge.metric === 'night', '夜班闲聊优先匹配夜班徽章');

  assert.equal(PICK_AS.yesterday, 'today');
  assert.equal(PICK_AS.last_week, 'week');
  const ySnap = sampleSnap({ period: 'yesterday', since: '2026-12-11', until: '2026-12-11' });
  const expectedPick = pickStyle('2026-12-11', 'today', ySnap.facts, PALETTES, COPY_BANK);
  const yResolved = resolveEdition({ snap: ySnap, pick: null, edition: null }, {}, PALETTES, COPY_BANK);
  assert.equal(yResolved.copy, expectedPick.copy);
  assert.equal(yResolved.palette.id, expectedPick.palette);
});

test('默认周期选择与真实空态引导语：凌晨回落有工时周期，全零时不点名空周期', () => {
  const richSnap = sampleSnap();
  const richEd = buildEdition(richSnap, 'p35', 'c17', PALETTES, COPY_BANK);
  const zeroSnap = (period) => sampleSnap({
    period,
    hours: 0,
    facts: { hours: 0, peak: 0, done: 0, created: 0, night: 0, parallelHours: 0, busyHours: 0, days: 1 },
  });

  // 正常白天：今天有工时，默认落今天
  const normalReport = {
    v: 1,
    generated_at: 1,
    periods: {
      today: { snap: richSnap, pick: null, edition: richEd },
      yesterday: { snap: zeroSnap('yesterday'), pick: null, edition: null },
      week: { snap: zeroSnap('week'), pick: null, edition: null },
      last_week: { snap: zeroSnap('last_week'), pick: null, edition: null },
      '7d': { snap: zeroSnap('7d'), pick: null, edition: null },
      '30d': { snap: zeroSnap('30d'), pick: null, edition: null },
    },
  };
  assert.equal(pickInitialPeriod(normalReport, PALETTES, COPY_BANK), 'today');

  // 凌晨今天 0 小时，昨天有成稿 -> 默认落昨天
  const midnightReport = {
    v: 1,
    generated_at: 1,
    periods: {
      ...normalReport.periods,
      today: { snap: zeroSnap('today'), pick: null, edition: null },
      yesterday: { snap: sampleSnap({ period: 'yesterday' }), pick: null, edition: richEd },
      week: { snap: sampleSnap({ period: 'week' }), pick: null, edition: richEd },
    },
  };
  assert.equal(pickInitialPeriod(midnightReport, PALETTES, COPY_BANK), 'yesterday');
  assert.equal(availablePeriodsHint(midnightReport, 'today', PALETTES, COPY_BANK), '也可以先切到昨天或本周看看');

  // 全零：不点名任何空周期
  const allZeroReport = {
    v: 1,
    generated_at: 1,
    periods: Object.fromEntries(PERIOD_ORDER.map((k) => [k, { snap: zeroSnap(k), pick: null, edition: null }])),
  };
  assert.equal(pickInitialPeriod(allZeroReport, PALETTES, COPY_BANK), 'today');
  assert.equal(availablePeriodsHint(allZeroReport, 'week', PALETTES, COPY_BANK), '');
});

test('手气抽签、口吻筛选与零工时/数据不足空态处理', () => {
  const snap = sampleSnap();
  const cached = buildEdition(snap, 'p35', 'c17', PALETTES, COPY_BANK);
  const periodData = { snap, pick: null, edition: cached };

  assert.equal(resolveEdition(periodData, {}, PALETTES, COPY_BANK), cached);
  const recolored = resolveEdition(periodData, { paletteId: 'p01' }, PALETTES, COPY_BANK);
  assert.equal(recolored.palette.id, 'p01');
  assert.equal(recolored.copy, 'c17');
  const voiced = resolveEdition(periodData, { voice: '群里聊聊' }, PALETTES, COPY_BANK);
  assert.equal(voiced.voice, '群里聊聊');

  const dayOnlySnap = sampleSnap({ facts: { night: 0, nightRatio: 0, nights: 0, hotHour: 14 } });
  const nightGroup = eligibleByVoice(dayOnlySnap.facts, COPY_BANK).find((g) => g.voice.id === '夜班闲聊');
  assert.equal(nightGroup.templates.length, 0);
  const fallback = resolveEdition({ snap: dayOnlySnap, pick: null, edition: null }, { voice: '夜班闲聊' }, PALETTES, COPY_BANK);
  assert.ok(fallback && fallback.voice !== '夜班闲聊');

  const lucky = drawLuckyPick(snap, 'p35', 'c17', 0, PALETTES, COPY_BANK);
  assert.ok(lucky);
  assert.notEqual(lucky.paletteId, 'p35');
  assert.notEqual(lucky.copyId, 'c17');
  const next = nextEligibleCopy(snap, lucky.copyId, null, COPY_BANK);
  assert.ok(next && next.id !== lucky.copyId);
});

test('空态说明区分已结束周期与统计中周期，且单句不超过 40 字', () => {
  const closedZero = emptyCopyFor(sampleSnap({ period: 'yesterday', partial: false, hours: 0, tasks: { created: 0, done: 0, failed: 0, cancelled: 0, success: null } }), '');
  assert.equal(closedZero.title, '这一期没有工时记录');
  assert.equal(closedZero.sub, '');
  assert.doesNotMatch(`${closedZero.title} ${closedZero.detail} ${closedZero.sub}`, /自动汇总|自动更新|再多跑一会儿|自动出图/u);

  const closedTiny = emptyCopyFor(sampleSnap({ period: 'last_week', partial: false, hours: 0.3, words: { hours: '0.3' }, tasks: { created: 2, done: 2, failed: 0, cancelled: 0, success: 1 } }), '也可以先切到近 7 天看看');
  assert.match(closedTiny.detail, /0\.3 小时/u);
  assert.match(closedTiny.sub, /近 7 天/u);
  assert.doesNotMatch(`${closedTiny.title} ${closedTiny.detail} ${closedTiny.sub}`, /自动汇总|自动更新|再多跑一会儿|自动出图/u);

  const closedTinyNoHint = emptyCopyFor(sampleSnap({ period: 'yesterday', partial: false, hours: 0.2, words: { hours: '0.2' }, tasks: { created: 1, done: 1, failed: 0, cancelled: 0, success: 1 } }), '');
  assert.equal(closedTinyNoHint.sub, '这一期已经结束。');

  const ongoingZero = emptyCopyFor(sampleSnap({ period: 'today', partial: true, hours: 0, tasks: { created: 0, done: 0, failed: 0, cancelled: 0, success: null } }), '也可以先切到昨日、本周或近 30 天看看');
  assert.match(ongoingZero.detail, /自动汇总/u);
  assert.match(ongoingZero.sub, /15 分钟/u);

  const ongoingTiny = emptyCopyFor(sampleSnap({ period: 'today', partial: true, hours: 0.3, words: { hours: '0.3' }, tasks: { created: 2, done: 2, failed: 0, cancelled: 0, success: 1 } }), '');
  assert.match(ongoingTiny.detail, /再多跑一会儿/u);
  assert.match(ongoingTiny.sub, /15 分钟/u);

  for (const msg of [closedZero, closedTiny, closedTinyNoHint, ongoingZero, ongoingTiny]) {
    for (const part of [msg.title, msg.detail, msg.sub].filter(Boolean)) {
      for (const sentence of part.split('。').filter(Boolean)) {
        assert.ok([...sentence].length <= 40, `空态单句超 40 字：${sentence}`);
      }
    }
  }
});

test('署名清洗：清零宽/双向控制符/C1 控制符/孤立代理项、保留组合 emoji、限 20 码点且幂等', () => {
  assert.equal(MAX_SIGNATURE_LEN, 20);
  assert.equal(sanitizeSignature(''), '');
  assert.equal(sanitizeSignature('  张三\n  https://intranet.example/a /mnt/secret/repo  '), '张三');
  assert.equal(sanitizeSignature('a\u200bb\u200dc\u2060d\ufeffe'), 'a b c d e');
  assert.equal(sanitizeSignature('0\u200d1'), '0 1');
  assert.equal(sanitizeSignature('\u202eevil\u202c'), 'evil');
  assert.equal(sanitizeSignature('\u0085\u0091name\u009f'), 'name');
  assert.equal(sanitizeSignature('x\ud83d'), 'x');
  assert.equal(sanitizeSignature('~/code/covey C:\\Users\\alice\\repo ../secret'), '');
  assert.equal(sanitizeSignature('张三 👩‍💻 ❤️ 🏳️‍🌈'), '张三 👩‍💻 ❤️ 🏳️‍🌈');
  assert.equal(sanitizeSignature('👩🏽‍💻 值班'), '👩🏽‍💻 值班');
  assert.equal(sanitizeSignature('👩\u200d'), '👩');
  assert.equal([...sanitizeSignature('一二三四五六七八九十一二三四五六七八九十多余')].length, 20);
  // 截断时按字素边界停下，不拆散组合 emoji / 国旗 / 组合重音，且二次清洗结果一致
  for (const s of ['🇨🇳🇺🇸'.repeat(6), 'e\u0301'.repeat(15), '👨‍👩‍👧‍👦'.repeat(4), '👩‍💻'.repeat(10), `${'a'.repeat(19)} b`]) {
    const once = sanitizeSignature(s);
    assert.equal(sanitizeSignature(once), once);
    assert.ok([...once].length <= MAX_SIGNATURE_LEN);
    assert.doesNotMatch(once, /[\u200b\u200c\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff\u0080-\u009f]/u);
    assert.doesNotMatch(once, /\u200d$/u);
    assert.doesNotMatch(once, /\s$/u);
  }
  assert.equal(sanitizeSignature('👨‍👩‍👧‍👦'.repeat(4)), '👨‍👩‍👧‍👦👨‍👩‍👧‍👦');
  assert.equal(sanitizeSignature('e\u0301'.repeat(15)), 'e\u0301'.repeat(10));

  const snap = sampleSnap();
  assert.equal(reportFilename('today', snap, 'editorial'), 'covey-用量战报-今天-2026-12-12.png');
  assert.equal(reportFilename('30d', snap, 'journal'), 'covey-用量战报-近30天-田野手账-2026-12-12.png');
  assert.equal(reportFilename('week', snap, 'dispatch'), 'covey-用量战报-本周-值班指挥单-2026-12-12.png');
});

test('画布尺寸校验拒绝 300×150 默认空白图，剪贴板复制同步触发 write 保活 WebKit 手势并区分失败原因', async () => {
  assert.equal(isCanvasReady(null, 'editorial'), false);
  assert.equal(isCanvasReady({ width: 300, height: 150 }, 'editorial'), false);
  assert.equal(isCanvasReady({ width: 1800, height: 3360 }, 'editorial'), true);
  assert.equal(isCanvasReady({ width: 1800, height: 3520 }, 'journal'), true);
  assert.equal(isCanvasReady({ width: 1800, height: 3120 }, 'dispatch'), true);

  const origNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const origCI = Object.getOwnPropertyDescriptor(globalThis, 'ClipboardItem');
  const setEnv = (nav, CI) => {
    Object.defineProperty(globalThis, 'navigator', { value: nav, configurable: true, writable: true });
    Object.defineProperty(globalThis, 'ClipboardItem', { value: CI, configurable: true, writable: true });
  };
  try {
    // 1) 无 preparedBlob 时，write 必须在同步调用栈内立刻触发（不能先 await toBlob）
    let writeCalledSync = false;
    let receivedPayload = null;
    class FakeCI {
      constructor(map) { this.map = map; }
    }
    setEnv(
      {
        clipboard: {
          write: (items) => {
            writeCalledSync = true;
            receivedPayload = items[0].map['image/png'];
            return Promise.resolve(receivedPayload).then(() => undefined);
          },
        },
      },
      FakeCI,
    );
    const asyncCanvas = {
      toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 10),
    };
    const p = copyCanvasToClipboard(asyncCanvas);
    assert.equal(writeCalledSync, true, 'clipboard.write 须在点击当下同步调用，不能先 await toBlob');
    assert.equal(await p, 'copied');

    // 2) NotAllowedError -> denied；NotSupportedError -> unsupported；普通 Error -> failed（不混进 unsupported）
    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotAllowedError' })) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'denied');

    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotSupportedError' })) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'unsupported');

    setEnv({ clipboard: { write: () => Promise.reject(new Error('transient io error')) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'failed');

    setEnv({}, undefined);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'unsupported');
  } finally {
    if (origNav) Object.defineProperty(globalThis, 'navigator', origNav);
    if (origCI) Object.defineProperty(globalThis, 'ClipboardItem', origCI);
    else delete globalThis.ClipboardItem;
  }
});

test('源码与样式守卫：刷新报错不卸画布、ZoomStage 大图、无失实文案、样式全进 @layer 且零裸 hex', () => {
  const studio = fs.readFileSync(path.join(CV, 'UsageReportStudio.tsx'), 'utf8');
  const canvas = fs.readFileSync(path.join(CV, 'usageReportCanvas.ts'), 'utf8');
  const page = fs.readFileSync(path.join(CV, 'UsagePage.tsx'), 'utf8');
  const css = fs.readFileSync(path.join(CV, 'usageReport.css'), 'utf8');

  assert.match(page, /<UsageReportStudio\s*\/>/u, 'UsagePage 须直接接入 UsageReportStudio');
  assert.match(canvas, /import\s+['"]\.\/usage-report\/poster\.js['"]/u, '特刊印刷风须直接复用共享 poster.js');
  assert.match(canvas, /poster\.draw\(canvas,/u, '特刊印刷风须调用 CoveyPoster.draw');
  assert.match(studio, /const \[signed, setSigned\] = useState<boolean>\(false\)/u, '署名开关须默认关闭（匿名）');
  assert.match(studio, /reportQ\.isError && !report/u, '后台刷新失败不得卸掉已有战报画布');
  assert.match(studio, /reportQ\.isRefetchError/u, '后台刷新失败须原地展示灰字提示');
  assert.match(studio, /<ZoomStage\b/u, '查看大图须复用 ZoomStage 支持捏合与双击缩放');
  assert.match(studio, /maxLength=\{MAX_SIGNATURE_LEN\}/u, '署名输入框上限须与清洗长度 20 字一致');
  assert.doesNotMatch(studio, /发 \/report/u, '空态不得失实声称 /report 会刷新网页缓存');
  assert.doesNotMatch(studio, /花名/u, '署名提示不得与默认真名自相矛盾');
  assert.doesNotMatch(canvas, /工坊/u, '导出图片页脚不得带界面内部词“工坊”');
  assert.match(studio, /当前浏览器不支持直接复制图片/u, '不支持剪贴板写图时须有清晰中文提示');

  const root = postcss.parse(css, { from: 'cv/usageReport.css' });
  const topLayers = [];
  root.each((node) => {
    if (node.type === 'comment') return;
    assert.equal(node.type, 'atrule', 'usageReport.css 顶层只允许 @layer');
    assert.equal(node.name, 'layer');
    topLayers.push(node.params.trim());
  });
  assert.deepEqual(topLayers, ['ui', 'phone']);
  root.walkDecls((d) => {
    assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `usageReport.css 不得出现裸 hex：${d.prop}: ${d.value}`);
  });
});
