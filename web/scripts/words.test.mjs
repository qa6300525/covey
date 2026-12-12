// 网页上的几处“说法”（T647）：Covey 停推的灰字（P1-C1）、发件的一套状态（P1-C2）、在做的进度说明（P1-C4）、退役状态词不回潮（P1-B8）。
// 跑：npm run test:words
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as F from '../client/src/cv/format.ts';
import * as O from '../client/src/cv/opWords.ts';
import * as T from '../client/src/cv/topicText.ts';

const require = createRequire(import.meta.url);
const ts = require('typescript');
const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(WEB, 'client', 'src', 'cv');
const SELFHOST = join(WEB, 'client', 'src', 'selfhost');
const SHARED = join(WEB, 'shared');

/** 递归收集指定目录下全部 .ts/.tsx 文件（返回相对目录的 POSIX 路径，防止子目录漏扫） */
function walkTs(dir = CV, prefix = '') {
  const out = [];
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const rel = prefix ? `${prefix}/${e.name}` : e.name;
    if (e.isDirectory()) out.push(...walkTs(join(dir, e.name), rel));
    else if (/\.(ts|tsx)$/u.test(e.name)) out.push(rel);
  }
  return out.sort();
}

/** 文案检查覆盖的全部前端/共享源码（cv/ + selfhost/ + shared/） */
function walkCopySources() {
  return [
    ...walkTs(CV).filter((n) => n !== 'look.gen.ts').map((n) => ({ label: `cv/${n}`, abs: join(CV, n) })),
    ...walkTs(SELFHOST).map((n) => ({ label: `selfhost/${n}`, abs: join(SELFHOST, n) })),
    ...walkTs(SHARED).map((n) => ({ label: `shared/${n}`, abs: join(SHARED, n) })),
  ];
}

/* ---------- P1-C1：Covey 停推 ---------- */
test('停推灰字：3 分钟内不说；之后“N 分钟没同步”，再久说小时、天；从没同步过是“还没同步”', () => {
  const now = Date.parse('2026-11-22T23:00:00+08:00');
  const ago = (ms) => new Date(now - ms).toISOString();
  assert.equal(F.staleWords(ago(60_000), now), '');
  assert.equal(F.staleWords(ago(180_000), now), '');
  assert.equal(F.staleWords(ago(5 * 60_000 + 20_000), now), '5 分钟没同步');
  assert.equal(F.staleWords(ago(3 * 3600_000), now), '3 小时没同步');
  assert.equal(F.staleWords(ago(4 * 86400_000), now), '4 天没同步');
  assert.equal(F.staleWords(null, now), '还没同步');
  assert.equal(F.staleWords('不是时间', now), '还没同步');
});

test('看板停推时不说“已同步”“暂无待处理”，页底时间不变橙', () => {
  const board = readFileSync(join(CV, 'Board.tsx'), 'utf8');
  // T1081：同步时刻不在快照缓存里（lib/syncMeta.ts），看板单独订阅它
  assert.match(board, /staleWords\(syncedAtIso/u);
  assert.match(board, /const syncedAtIso: string \| null = useSyncedAt\(\);/u);
  assert.match(board, /stale \|\| \(desktop \? '已同步' : ''\)/u);
  const css = readFileSync(join(CV, 'board-v4.css'), 'utf8');
  assert.match(css, /\.nb-updated\.stale,\s*\.cv \.nb-synced\.stale\s*\{\s*color:\s*var\(--ui-ink-3\);/u);
});

/* ---------- P1-C2：发件的一套说法 ---------- */
test('发件状态一套说法：发送中 → 已发出，等 Covey 处理 → 回执 / 没办成：原因 / 没发出去：原因；等满不算失败（ui.md 第 7 节）', () => {
  assert.equal(O.opWords('sending'), '发送中…');
  assert.equal(O.opWords('waiting'), '已发出，等 Covey 处理…');
  assert.equal(O.opWords('done', '已重新展开'), '已重新展开');
  assert.equal(O.opWords('done'), '已执行');
  assert.equal(O.opWords('failed', '这一轮已经接着做了（任务 #23），没有再开一次'), '没办成：这一轮已经接着做了（任务 #23），没有再开一次');
  assert.equal(O.opWords('unsent', 'Network Error'), '没发出去：Network Error');
  const late = O.opWords('timeout');
  assert.doesNotMatch(late, /失败|没办成|没开看板/u);
  assert.equal(late, 'Covey 还没回音：操作留在发件箱里，Covey 回来会接着办');
  // 一分钟的等法（节奏在 opTrack.ts 的 pollGap，单测在 scripts/op-track.test.mjs）：发出后气泡写“✓ 已发出”，回执后写 Covey 的原话
});

test('回执不露开关名（整理专项没开时 Covey 写的 COVEY_PROJECT_TIDY）；「不管了」不再说“只记在这台设备上”', () => {
  assert.equal(O.plainReceipt('整理专项没有开（COVEY_PROJECT_TIDY）'), '整理专项没有开');
  assert.equal(O.plainReceipt('没开 (set COVEY_MEMORY=1 first)'), '没开');
  assert.equal(O.plainReceipt('设 COVEY_MEMORY=1 再试'), '设 再试');
  assert.equal(O.plainReceipt('没开看板（手上的事和 Pin），只记在这台设备上'), '没开看板（手上的事和 Pin），无法从看板移除');
  assert.equal(O.opWords('failed', '整理专项没有开（COVEY_PROJECT_TIDY）'), '没办成：整理专项没有开');
});

test('话题页的动作结果行：同一套说法；换配置、恢复办好时直接写 Covey 的回执', () => {
  assert.equal(O.opLine({ kind: 'stop', payload: {}, state: 'new', message: '' }), '停止：已发出，等 Covey 处理…');
  assert.equal(O.opLine({ kind: 'forget', payload: {}, state: 'failed', message: '这条已经作废了' }), '作废记忆：没办成：这条已经作废了');
  assert.equal(O.opLine({ kind: 'recover', payload: { action: 'continue' }, state: 'done', message: '本话题任务已重新入队，任务 #22。' }), '本话题任务已重新入队，任务 #22。');
  assert.equal(O.opLine({ kind: 'answer', payload: { aside: true }, state: 'done', message: '' }), '不处理：已执行');
});

test('各处发件都走 opWords 或 sendOp，不再各写一套“没有回应”“没有成功”', () => {
  const offenders = [];
  for (const { label, abs } of walkCopySources()) {
    const src = stringsAt(abs).join('\n');
    if (/Covey 没有回应|没有成功|没开看板），先只记|已发出，等 Covey 执行|已提交，等 Covey 执行/u.test(src)) offenders.push(label);
  }
  assert.deepEqual(offenders, []);
});

/* ---------- P1-C4：在做的进度说明 ---------- */
test('进度说明：在等命令跑完、这步比平均慢、可能卡住多久没动静（不写死 30 分钟）', () => {
  const now = 10_000;
  assert.deepEqual(T.progressNote({ command: { since: now - 38 * 60, seconds: 37 * 60, long: true } }, now), { text: '在等一条命令跑完 · 已 38 分钟', stuck: false });
  assert.deepEqual(T.progressNote({ slow_step: { number: 3, since: now - 35 * 60, seconds: 34 * 60, usual: 6 * 60 } }, now), { text: '第 3 步已做 35 分钟，此前平均每步约 6 分钟', stuck: false });
  assert.deepEqual(T.progressNote({ slow_step: { number: 2, since: null, seconds: 70 * 60, usual: null } }, now), { text: '第 2 步已做 1 小时 10 分钟', stuck: false });
  assert.deepEqual(T.progressNote({ maybe_stuck: true, last_activity_at: now - 47 * 60 }, now), { text: '47 分钟没有动静，可能卡住了', stuck: true });
  assert.deepEqual(T.progressNote({ maybe_stuck: true }, now), { text: '可能卡住了', stuck: true });
  // T1130：已请求停止、还没停下（v58 stopping），别的进度说明都让位
  assert.deepEqual(T.progressNote({ stopping: true, maybe_stuck: true, command: { since: now - 60, seconds: 60, long: false } }, now), { text: '正在停…', stuck: false });
  assert.deepEqual(T.progressNote({ phase: '跑测试' }, now), { text: '', stuck: false });
  assert.deepEqual(T.progressNote(undefined, now), { text: '', stuck: false });
  const src = strings('TopicOverview.tsx').join('\n');
  assert.doesNotMatch(src, /30 分钟没有动静|可能卡住了（30 分钟/u);
});

/* ---------- P1-B8：退役的状态词不回潮 ---------- */
// 退役的状态词只有一个来源：covey core/look.py 的 RETIRED，经 scripts/export_look.py 导出进 look.json 的 retired（v34）；
// 这里不再照抄一份（covey tests/test_look.py 核对 web 的 look.json 就是那次导出）
const LOOK = JSON.parse(readFileSync(join(CV, 'look.json'), 'utf8'));
const RETIRED = LOOK.retired ?? {};
// 网页自己说过的旧词：“这一轮失败了 / 停了”（T647 B8）、被停止了、只记在本机的“先放着”（P1-C3 并成不管了）
const WEB_RETIRED = ['这一轮失败了', '这一轮被停止了', '停了', '先放着'];
// 短词只在整句就是它、或当状态前缀（“失败：…”）时算；长词出现在哪都算
const SHORT = new Set(['完成', '失败', '中断', '停了', '先放着']);

/** 一个 .ts/.tsx 文件里给人看的字：字符串、模板串的字面部分、JSX 文本（注释不算） */
function stringsAt(absPath) {
  const text = readFileSync(absPath, 'utf8');
  const sf = ts.createSourceFile(absPath, text, ts.ScriptTarget.Latest, true, absPath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const out = [];
  const walk = (n) => {
    if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) out.push(n.text);
    else if (ts.isTemplateExpression(n)) {
      out.push(n.head.text);
      for (const s of n.templateSpans) out.push(s.literal.text);
    } else if (ts.isJsxText(n)) out.push(n.text);
    // 导入路径、类名、对象 key 里的字不是给人看的
    if (ts.isImportDeclaration(n)) return;
    ts.forEachChild(n, walk);
  };
  walk(sf);
  return out.map((s) => s.trim()).filter(Boolean);
}

const strings = (file) => stringsAt(join(CV, file));

test('页面与共享代码（cv / selfhost / shared）里给人看的字没有退役的状态词（covey look.RETIRED + 网页旧说法）', () => {
  const words = [...Object.values(RETIRED).flat(), ...WEB_RETIRED];
  const hits = [];
  for (const { label, abs } of walkCopySources()) {
    for (const s of stringsAt(abs)) {
      for (const w of words) {
        const bad = SHORT.has(w) ? s === w || s.startsWith(`${w}：`) || s.startsWith(`${w}:`) : s.includes(w);
        if (bad) hits.push(`${label}: “${s.slice(0, 40)}” 含 ${w}`);
      }
    }
  }
  assert.deepEqual(hits, []);
});

test('退役词来自 look.json（covey look.RETIRED 的导出），不是网页自己抄的一份', () => {
  assert.deepEqual(Object.keys(RETIRED).sort(), ['done', 'result', 'revisit', 'running', 'stopped', 'waiting']);
  assert.ok(RETIRED.stopped.includes('执行失败') && RETIRED.waiting.includes('等你回答') && RETIRED.running.includes('进行中'));
});

test('退役词检查自己认得出来：整句的“失败”、“失败：”前缀、长词出现在句中都拦', () => {
  const bad = (s, w) => (SHORT.has(w) ? s === w || s.startsWith(`${w}：`) : s.includes(w));
  assert.ok(bad('失败', '失败'));
  assert.ok(bad('失败：原因', '失败'));
  assert.ok(bad('第 3 轮执行失败', '执行失败'));
  assert.ok(bad('T12 等你回答', '等你回答'));
  // “完成标准”是 Covey 的名词（话题的完成标准），不是状态词
  assert.ok(!bad('完成标准没满足', '完成'));
});

test('“等你 · 要你定”带子的两行：一道题不写题数，几道写“共 N 题”，题面空时有兜底（话题页总览和专项页负责人对话共用，T952）', () => {
  assert.deepEqual(T.askBand({ questions: [{ question: '合进 master 吗？' }] }), { label: '等你 · 要你定', head: '合进 master 吗？' });
  assert.deepEqual(T.askBand({ questions: [{ question: '合进 master 吗？' }, { question: '补文档吗？' }, { question: '另开话题吗？' }] }),
    { label: '等你 · 要你定（共 3 题）', head: '合进 master 吗？' });
  assert.equal(T.askBand({ questions: [{ question: '' }] }).head, '在等你的回答');
});

/* ---------- T1215：时间不是今天的要带月-日 ---------- */
const sh = (s) => Date.parse(`${s}+08:00`) / 1000;
test('shortWhen：今天只写时刻；昨天、过了零点、去年的今天都带月-日；按上海算，零点是 00 不是 24', () => {
  const now = sh('2026-12-03T01:22:00');
  assert.equal(F.shortWhen(sh('2026-12-03T00:05:00'), now), '00:05');
  assert.equal(F.shortWhen(sh('2026-12-02T23:59:00'), now), '12-02 23:59');
  assert.equal(F.shortWhen(sh('2026-11-28T09:30:00'), now), '11-28 09:30');
  assert.equal(F.shortWhen(sh('2025-12-03T01:00:00'), now), '12-03 01:00');
  // 上海 12-03 07:30 是 UTC 12-02 23:30：日子按上海算
  assert.equal(F.shortWhen(sh('2026-12-03T07:30:00'), now), '07:30');
  assert.equal(F.shortWhen(0, now), '');
  assert.equal(F.shortWhen(null, now), '');
  assert.equal(F.hhmm(sh('2026-12-03T00:05:00')), '00:05');
  assert.equal(F.mmdd(sh('2026-01-09T12:00:00')), '01-09');
});

test('单独显示的时间都走 shortWhen：只写时分的 hhmm 只留给同一天里的刻度和起止', () => {
  // 用户 12-03 反馈：网页工作台只显示几点几分，不显示几月几号（对话、轮次、看板、右栏、大厅都是）
  const ALLOWED = new Set(['format.ts', 'reportView.ts', 'ProjectReport.tsx']);
  const bad = [];
  const walk = (dir) => {
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const p = join(dir, e.name);
      if (e.isDirectory()) walk(p);
      else if (/\.tsx?$/u.test(e.name) && !ALLOWED.has(e.name) && /\bhhmm\(/u.test(readFileSync(p, 'utf8'))) bad.push(p.slice(CV.length + 1));
    }
  };
  walk(CV);
  assert.deepEqual(bad, []);
  // 专项报告里只写时刻的只剩：起止的后半段（同一天时）、“现在 HH:MM”、刻度（tickLabels 管跨天）
  const rep = readFileSync(join(CV, 'ProjectReport.tsx'), 'utf8');
  assert.equal((rep.match(/\bhhmm\(/gu) ?? []).length, 2);
  assert.match(rep, /现在 \{hhmm\(now\)\}/u);
});

test('专项时间轴刻度：都在今天只写钟点；跨天时第一个和换天的刻度带月-日；一格一天只写月-日', async () => {
  const { tickLabels } = await import('../client/src/cv/reportView.ts');
  const now = sh('2026-12-03T10:00:00');
  assert.deepEqual(tickLabels([sh('2026-12-03T06:00:00'), sh('2026-12-03T09:00:00')], now), ['06:00', '09:00']);
  assert.deepEqual(
    tickLabels([sh('2026-12-02T18:00:00'), sh('2026-12-02T21:00:00'), sh('2026-12-03T00:00:00'), sh('2026-12-03T03:00:00')], now),
    ['12-02 18:00', '21:00', '12-03 00:00', '03:00'],
  );
  assert.deepEqual(tickLabels([sh('2026-12-01T08:00:00'), sh('2026-12-02T08:00:00')], now), ['12-01', '12-02']);
});

/* ---------- 名词表的旧词、“暂无”空状态、发件说法（T1253：网页侧和核心同一个口径） ---------- */
const REPO = join(CV, '..', '..', '..', '..');
const { execFileSync } = require('node:child_process');

/** docs/glossary.md「不再用」一列的旧词，照 covey/core/glossary_words.py 的读法（CONTEXT 限定的口径、EXTRA 补的词）：
 *  直接问核心，不在网页抄一份；名词表加了旧词，这里当天就拦 */
function glossaryRetired() {
  const out = execFileSync('python3', ['-B', '-c', [
    'import json, sys',
    'sys.path.insert(0, ".")',
    'from covey.core import glossary_words as g',
    'chinese, ascii_words = g._parts(g.parse(g.default_path().read_text(encoding="utf-8")))',
    'print(json.dumps({"chinese": chinese, "ascii": ascii_words}, ensure_ascii=False))',
  ].join('\n')], { cwd: REPO, encoding: 'utf8' });
  const { chinese, ascii } = JSON.parse(out);
  const cjk = /[一-鿿]/u;
  const zh = new RegExp(chinese.join('|'), 'u');
  const en = ascii.length ? new RegExp(`(?<![A-Za-z])(?:${ascii.map((w) => w.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')).join('|')})(?![A-Za-z])`, 'iu') : null;
  return (s) => zh.exec(s) ?? (en && cjk.test(s) ? en.exec(s) : null);
}

// 网页里照旧说、名词表算旧词的几处：逐条写清为什么（文件 → 原句里的词）。现在一处也没有，加之前先想能不能换成名词表的词
const GLOSSARY_OK = new Map([]);

test('页面与共享代码（cv / selfhost / shared）里给人看的字没有名词表的旧词（核心 glossary_words 的口径）', () => {
  const find = glossaryRetired();
  const hits = [];
  for (const { label, abs } of walkCopySources()) {
    for (const s of stringsAt(abs)) {
      const m = find(s);
      if (m && !(GLOSSARY_OK.get(label) ?? []).includes(m[0])) hits.push(`${label}: “${s.slice(0, 40)}” 含 ${m[0]}`);
    }
  }
  assert.deepEqual(hits, []);
});

// “暂无”只留 docs/ui.md 定下的一处：看板结论带一件都没有时写“暂无待处理”（ui.md 第 4 节“最急的那件”、U11）
const ZANWU_OK = new Set(['暂无待处理']);

test('空状态不写“暂无”（覆盖 cv / selfhost / shared）：说为什么空、下一步做什么（ui.md 第 7 节）', () => {
  const hits = [];
  for (const { label, abs } of walkCopySources()) {
    for (const s of stringsAt(abs)) if (s.includes('暂无') && !ZANWU_OK.has(s)) hits.push(`${label}: “${s.slice(0, 40)}”`);
  }
  assert.deepEqual(hits, []);
});

test('发件的几句话和 docs/ui.md 第 7 节“网页上发出一个操作的几句话”一字不差', () => {
  const ui = readFileSync(join(REPO, 'docs', 'ui.md'), 'utf8');
  const rule = ui.split('\n').find((l) => l.includes('**网页上发出一个操作的几句话**')) ?? '';
  assert.ok(rule, 'ui.md 第 7 节的这一条不在了');
  const said = [O.opWords('sending'), O.SENT_WORD, O.opWords('waiting'), O.opWords('done'), O.STOPPING_WORD,
    O.opWords('timeout'), O.opWords('failed', '原因'), O.opWords('unsent', '原因')];
  for (const w of said) assert.ok(rule.includes(`“${w}”`), `opWords 的“${w}”不在 ui.md 那一条里`);
});

test('问题选项的推荐标只有一个认法（core/look.py RECOMMENDED_MARK 经 look.json 生成）：不推荐不算，（推荐）和 (Recommended) 算', async () => {
  const R = await import('../client/src/cv/recommended.ts');
  for (const label of ['首页（推荐）', '首页 (推荐)', '首页 (Recommended)', '首页(recommended)', '首页（ 推荐 ）']) assert.ok(R.isRecommended(label), label);
  for (const label of ['不推荐这个做法', '推荐给同事', '首页', '（推荐人）']) assert.ok(!R.isRecommended(label), label);
  assert.equal(R.withoutRecommended('首页（推荐）'), '首页');
  assert.equal(R.withoutRecommended('Home page (Recommended)'), 'Home page');
  assert.equal(R.withoutRecommended('（推荐）'), '（推荐）', '去完是空的就原样给');
  const q = readFileSync(join(CV, 'Question.tsx'), 'utf8');
  assert.doesNotMatch(q, /推荐\[|\[（\(\]/u, 'Question.tsx 不再自写推荐正则');
  assert.match(q, /isRecommended\(o\.label\)/u);
  const look = JSON.parse(readFileSync(join(CV, 'look.json'), 'utf8'));
  assert.ok(look.recommended?.source, 'look.json 带 recommended（scripts/export_look.py 导出）');
});

test('运行中实时预估 liveEtaDisplay：仅在实时运行且未慢步/未卡住/未停止时给出“预计还要约 N 分”与悬停说明', () => {
  assert.deepEqual(
    T.liveEtaDisplay({ eta_seconds: 480 }, { live: true, running: true }),
    { short: '约 8 分', label: '预计还要约 8 分', tip: T.LIVE_ETA_TIP },
  );
  assert.deepEqual(
    T.liveEtaDisplay({ eta_seconds: 5400 }, { live: true, running: true }),
    { short: '约 1 小时 30 分', label: '预计还要约 1 小时 30 分', tip: T.LIVE_ETA_TIP },
  );
  assert.equal(T.liveEtaDisplay({ eta_seconds: 25 }, { live: true, running: true }).label, '预计还要约 1 分');
  // 超过 24 小时按天换算，避免在 320px 窄屏上拉长截断
  assert.equal(T.etaText(23 * 3600 + 59 * 60), '约 23 小时 59 分');
  assert.equal(T.etaText(24 * 3600), '约 1 天');
  assert.equal(T.etaText(25 * 3600), '约 1 天 1 小时');
  assert.equal(T.etaText(30 * 3600 + 30 * 60), '约 1 天 6 小时');
  assert.equal(T.etaText(48 * 3600), '约 2 天');
  assert.deepEqual(
    T.liveEtaDisplay({ eta_seconds: 26 * 3600 }, { live: true, running: true }),
    { short: '约 1 天 2 小时', label: '预计还要约 1 天 2 小时', tip: T.LIVE_ETA_TIP },
  );

  // 慢步、可能卡住、正在停、非实时或非运行、无效秒数均不展示实时预估
  const empty = { short: '', label: '', tip: '' };
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480, slow_step: { number: 3, seconds: 900, usual: 240 } }, { live: true, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480, maybe_stuck: true }, { live: true, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480, stopping: true }, { live: true, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480 }, { live: true, running: true, stopping: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480 }, { live: false, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 480 }, { live: true, running: false }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: 0 }, { live: true, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay({ eta_seconds: null }, { live: true, running: true }), empty);
  assert.deepEqual(T.liveEtaDisplay(undefined, { live: true, running: true }), empty);
});

test('手机看板「在做」行右侧时长文案：明确带前缀区分剩余预估（还要约 N 分）与实测已跑（已跑 M 分钟）', () => {
  assert.equal(typeof T.mobileRunMeta, 'function', 'topicText.ts 需导出 mobileRunMeta 供手机看板复用与单测');
  assert.equal(T.mobileRunMeta({ done: 3, total: 7, etaShort: '约 8 分', took: '26 分钟' }), '3/7 · 还要约 8 分');
  assert.equal(T.mobileRunMeta({ done: 3, total: 7, etaShort: '约 1 小时 30 分', took: '26 分钟' }), '3/7 · 还要约 1 小时 30 分');
  assert.equal(T.mobileRunMeta({ done: 3, total: 7, etaShort: '', took: '26 分钟' }), '3/7 · 已跑 26 分钟');
  assert.equal(T.mobileRunMeta({ done: 0, total: 0, etaShort: '约 8 分', took: '12 分钟' }), '还要约 8 分');
  assert.equal(T.mobileRunMeta({ done: 0, total: 0, etaShort: '', took: '12 分钟' }), '已跑 12 分钟');
  assert.equal(T.mobileRunMeta({ done: 0, total: 0, etaShort: '', took: '' }), '');

  const board = readFileSync(join(CV, 'Board.tsx'), 'utf8');
  assert.doesNotMatch(board, /runEta\.short\s*\|\|\s*took/u, '手机看板不得无前缀混放剩余预估与已跑时长');
  assert.match(board, /mobileRunMeta\(\{/u);
});

test('话题页与看板实时预估接线：页头、过程卡、运行胶囊与手机看板共用 liveEtaDisplay，且不新增环境变量开关', () => {
  const topicPage = readFileSync(join(CV, 'TopicPage.tsx'), 'utf8');
  const chatTurn = readFileSync(join(CV, 'chatTurn.tsx'), 'utf8');
  const waterfall = readFileSync(join(CV, 'Waterfall.tsx'), 'utf8');
  const convBits = readFileSync(join(CV, 'ConvBits.tsx'), 'utf8');
  const board = readFileSync(join(CV, 'Board.tsx'), 'utf8');

  assert.match(topicPage, /liveEtaDisplay\(t\.progress,\s*\{ live: snapLive, running: tn === 'running' \}\)/u);
  assert.match(topicPage, /data-testid="topic-head-eta"/u);
  assert.match(topicPage, /data-testid="mobile-topic-eta"/u);
  assert.match(chatTurn, /liveEtaDisplay\(liveTopic\.progress,\s*\{ live: snapLive, running: true, stopping: Boolean\(turn\.stopping\) \}\)/u);
  assert.match(waterfall, /data-testid="process-live-eta"/u);
  assert.match(convBits, /liveEtaDisplay\(topic\.progress,\s*\{ live, running: true \}\)/u);
  assert.match(convBits, /data-testid="live-pill-eta"/u);
  assert.match(board, /liveEtaDisplay\(prog,\s*\{ live, running: !v\.waiting && !v\.queued \}\)/u);
  assert.match(board, /data-testid=\{runEta\.short \? 'board-mobile-eta' : undefined\}/u);
});

test('前端面向用户的文案不再指向已下线的飞书设置卡（覆盖 cv / selfhost / shared）', () => {
  const hits = [];
  for (const { label, abs } of walkCopySources()) {
    for (const s of stringsAt(abs)) {
      if (/飞书设置卡|飞书里的设置/u.test(s)) {
        hits.push(`${label}: “${s.slice(0, 60)}”`);
      }
    }
  }
  assert.deepEqual(hits, []);
});
