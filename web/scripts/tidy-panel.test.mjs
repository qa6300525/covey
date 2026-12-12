// 看板「整理专项」面板纯函数、样式分层与双端边距/触控热区守卫。跑：npm run test:tidy
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as T from '../client/src/cv/tidyData.ts';

const require = createRequire(import.meta.url);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const CV = path.resolve(HERE, '..', 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

const P = (id, state, extra = {}) => ({
  id, run: 'r', kind: 'split', tag: '拆出', verb: '拆出来', headline: `拆出新专项「${id}」`, from: '', why: '', goal: '',
  topics: [], state, note: '', at: 0, ...extra,
});
const D = (proposals, running = null, last_run = undefined) => ({ proposals, running, updated_at: 0, ...(last_run ? { last_run } : {}) });
const RUN = (state, extra = {}) => ({ run: 'r1', state, retry: false, origin: 'web', at: 0, progress: { done: 0, total: 0, current: '' }, ...extra });

test('一条建议都没有不画；正在整理画进度（T884：网页上点的整理在面板上看得到）', () => {
  assert.equal(T.shown(T.look(D([])), []), false);
  assert.equal(T.shown(T.look(D([], { done: 3, total: 10 })), []), true);
});

test('有要你定的：总是画、一进来展开；点过收起就收成一行，其中一条在别处定掉了还收着，来了新的一条再展开', () => {
  const l = T.look(D([P('a', 'open'), P('x', 'open'), P('b', 'done')]));
  assert.equal(T.shown(l, l.marks), true);
  assert.equal(T.startOpen(l, ''), true);
  assert.equal(T.startOpen(l, l.batch), false);
  assert.equal(T.startOpen(T.look(D([P('a', 'open'), P('x', 'done'), P('b', 'done')])), l.batch), false);
  const more = T.look(D([P('c', 'open'), P('a', 'open'), P('b', 'done')]));
  assert.equal(T.startOpen(more, l.batch), true);
});

test('这次进看板以后：点了收起，来了新的一条才自己展开；点了展开或定了一条，定完最后一条也不突然收起', () => {
  const l = T.look(D([P('a', 'open'), P('b', 'done')]));
  const folded = T.choice(l, false);
  assert.equal(T.isOpen(l, folded, ''), false);
  assert.equal(T.isOpen(T.look(D([P('b', 'done'), P('a', 'done')])), folded, ''), false);
  assert.equal(T.isOpen(T.look(D([P('c', 'open'), P('a', 'open'), P('b', 'done')])), folded, ''), true);
  const opened = T.choice(l, true);
  assert.equal(T.isOpen(T.look(D([P('a', 'done'), P('b', 'done')])), opened, ''), true);
  assert.equal(T.isOpen(T.look(D([P('a', 'done'), P('b', 'done')])), null, ''), false, '没点过：都定好了收成一行');
});

test('都定好了：收成一行；点「知道了」就不画，有新建议或哪条的结果变了再出来', () => {
  const l = T.look(D([P('a', 'done'), P('b', 'declined')]));
  assert.equal(T.startOpen(l, ''), false);
  assert.equal(T.shown(l, []), true);
  assert.equal(T.dismissible(l), true);
  const gone = T.remember(l, []);
  assert.equal(T.shown(l, gone), false);
  assert.equal(T.shown(T.look(D([P('a', 'done')])), gone), false, '过了 24 小时少了一条：还是不画');
  assert.equal(T.shown(T.look(D([P('a', 'failed'), P('b', 'declined')])), gone), true, '结果变了');
  assert.equal(T.shown(T.look(D([P('c', 'done'), P('a', 'done'), P('b', 'declined')])), gone), true, '新的一条');
  assert.equal(T.shown(T.look(D([P('a', 'done')], { done: 1, total: 9 })), gone), true, '又在整理');
});

test('「知道了」只在都定好了、没在整理时能点；记下的样子不重复、有上限', () => {
  assert.equal(T.dismissible(T.look(D([P('a', 'open'), P('b', 'done')]))), false);
  assert.equal(T.dismissible(T.look(D([P('b', 'done')], { done: 1, total: 2 }))), false);
  const l = T.look(D([P('a', 'done')]));
  assert.deepEqual(T.remember(l, ['a:done', 'x:declined']), ['a:done', 'x:declined']);
  const many = Array.from({ length: T.MARKS_KEPT + 50 }, (_, i) => `z${i}:done`);
  const kept = T.remember(l, many);
  assert.equal(kept.length, T.MARKS_KEPT);
  assert.equal(kept[0], 'a:done');
});

test('一行的字：要你定的说条数和第一条；都定好了说“等 N 条”和没做成几条', () => {
  const asking = T.panelWords(T.look(D([P('a', 'open'), P('b', 'open'), P('c', 'failed')])));
  assert.deepEqual(asking, { state: '要你定 2 条', head: '拆出新专项「a」', more: '', count: '', run: '', failed: '', fail: '' });
  const settled = T.panelWords(T.look(D([P('a', 'done'), P('b', 'declined'), P('c', 'failed')], { done: 2, total: 5 })));
  assert.deepEqual(settled, { state: '已处理', head: '拆出新专项「a」', more: '等 3 条', count: '3 条', run: '正在整理（2/5）', failed: '1 条失败', fail: '' });
  assert.equal(T.panelWords(T.look(D([P('a', 'done')]))).more, '');
});

test('定好的一行末尾的结果词：照办了按种类说，没做成是红的', () => {
  assert.deepEqual(T.outcome({ kind: 'split', state: 'done' }), { word: '已拆分', tone: 'ok' });
  assert.deepEqual(T.outcome({ kind: 'create', state: 'done' }), { word: '已新建', tone: 'ok' });
  assert.deepEqual(T.outcome({ kind: 'leave', state: 'done' }), { word: '已移出', tone: 'ok' });
  assert.deepEqual(T.outcome({ kind: 'split', state: 'failed' }), { word: '出错', tone: 'bad' });
  assert.deepEqual(T.outcome({ kind: 'create', state: 'declined' }), { word: '不用', tone: 'off' });
  assert.deepEqual(T.outcome({ kind: 'create', state: 'expired' }), { word: '已过期', tone: 'off' });
  assert.deepEqual(T.outcome({ kind: 'create', state: 'never' }), { word: '不再提议', tone: 'off' });
});

test('T884 最近一次没整理成：没有建议也画原因，「知道了」收走，下一次没整理成再出来；旧版 Covey 不带 last_run 照旧', () => {
  const bad = RUN('failed', { why: 'Codex 登录失效或没有权限', why_code: 'authentication_error', via: 'codex' });
  const l = T.look(D([], null, bad));
  assert.equal(T.shown(l, []), true);
  assert.equal(T.dismissible(l), true);
  assert.equal(T.failWords(T.failedRun(l)), '整理失败：Codex 登录失效或没有权限');
  assert.equal(T.wantsSettings(T.failedRun(l)), true);
  assert.equal(T.panelWords(l).state, '整理失败');
  const gone = T.remember(l, []);
  assert.equal(T.shown(l, gone), false);
  assert.equal(T.shown(T.look(D([], null, { ...bad, run: 'r2' })), gone), true, '又一次没整理成');
  assert.equal(T.shown(T.look(D([], null, RUN('done'))), []), false, '最近一次整理好了、没有建议：不画');
  assert.equal(T.shown(T.look(D([])), []), false);
});

test('T884 过一会儿真能好的才说再试，不给「去设置」；选了不用模型说去设置选一个', () => {
  const late = T.look(D([], null, RUN('failed', { why: 'Codex 判断超时了', why_code: 'timeout', retry: true })));
  assert.equal(T.nextWords(T.failedRun(late)), '请稍后重试。');
  assert.equal(T.wantsSettings(T.failedRun(late)), false);
  const none = T.look(D([], null, RUN('failed', { why: '辅助模型选了不用模型', why_code: 'none' })));
  assert.match(T.nextWords(T.failedRun(none)), /选择辅助模型/);
});

test('T884 正在整理：读到哪个话题、读了几个，进度条的比例；没在整理时不算没整理成', () => {
  const run = RUN('running', { progress: { done: 3, total: 10, current: 'T503 老话题' } });
  const l = T.look(D([], { done: 3, total: 10 }, run));
  assert.equal(T.progressWords(l), '正在读 T503 老话题（3/10）');
  assert.equal(T.progressShare(l), 0.3);
  assert.equal(T.failedRun(l), null);
  assert.equal(T.dismissible(l), false);
  const judging = T.look(D([], { done: 10, total: 10 }, RUN('running', { progress: { done: 10, total: 10, current: '' } })));
  assert.equal(T.progressWords(judging), '正在判断（10 个话题）');
  assert.equal(T.progressWords(T.look(D([], { done: 1, total: 4 }))), '正在整理（1/4）', '旧版 Covey：只有 running');
  assert.equal(T.progressShare(T.look(D([], { done: 0, total: 0 }))), null);
});

test('T884 有建议时最近一次没整理成：收成一行也写原因', () => {
  const l = T.look(D([P('a', 'done')], null, RUN('failed', { why: 'Claude Code 被官方内容安全拦了' })));
  assert.equal(T.panelWords(l).fail, '整理失败：Claude Code 被官方内容安全拦了');
  assert.equal(T.shown(l, []), true);
});

test('tidy.css 全量进 @layer ui/desktop/phone、已迁出 legacy、零禁用断点媒体查询与零裸 hex', () => {
  const { LEGACY } = require('./wrap-legacy-layer.cjs');
  assert.ok(!LEGACY.includes('cv/tidy.css'), 'cv/tidy.css 已自行声明 @layer，不得留在 wrap-legacy-layer.cjs LEGACY 名单');

  const css = readCv('tidy.css');
  const root = postcss.parse(css, { from: 'cv/tidy.css' });
  const topLayers = [];
  root.walkRules((rule) => {
    let cur = rule.parent;
    let inLayer = false;
    while (cur && cur.type !== 'root') {
      if (cur.type === 'atrule' && cur.name === 'layer') inLayer = true;
      cur = cur.parent;
    }
    assert.ok(inLayer, `tidy.css 存在未进 @layer 的规则：${rule.selector}`);
  });
  root.walkAtRules('layer', (at) => {
    if (at.params) topLayers.push(at.params.trim());
  });
  for (const name of ['ui', 'desktop', 'phone']) {
    assert.ok(topLayers.includes(name), `tidy.css 缺少 @layer ${name}`);
  }
  root.walkAtRules('media', (at) => {
    assert.doesNotMatch(at.params, /max-width\s*:\s*767/u, 'tidy.css 不得保留 @media (max-width:767px)，手机规则统一放 @layer phone');
  });
  const stripped = css.replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.doesNotMatch(stripped, /#[0-9a-fA-F]{3,8}\b/u, 'tidy.css 不得含裸十六进制色值');
  assert.doesNotMatch(stripped, /(?<![\w-])\d+(?:\.\d+)?vh\b/u, 'tidy.css 不得使用裸 vh');
});

test('手机端整理专项与紧邻代发草稿：16px 对齐、顶部发丝线、44px 真热区、无竖排挤碎标题', () => {
  const css = readCv('tidy.css');
  assert.match(css, /\.cv\.m\s+\.td-panel\s*\{[^}]*padding:\s*var\(--sp-1\)\s+var\(--sp-4\)/u, '手机 .td-panel 须统一 16px 左右内边距');
  assert.match(css, /\.cv\.m\s+\.td-panel\s*\{[^}]*border-top:\s*1px solid var\(--hairline\)/u, '手机 .td-panel 须带顶部细分割线衔接上下分区');
  assert.match(css, /\.cv\.m\s+\.td-lm\s*\{[^}]*padding:\s*var\(--sp-2\)\s+var\(--sp-3\)\s+var\(--sp-2\)\s+var\(--sp-4\)/u, '手机收起条 .td-lm 左侧须对齐 16px');
  for (const sel of ['\\.td-act', '\\.td-lm', '\\.td-rt', '\\.td-go', '\\.td-btns \\.btn', '\\.td-fail-go', '\\.td-topics \\.nb-tno']) {
    assert.match(css, new RegExp(`\\.cv\\.m[^\\n{]*${sel}[^{]*\\{[^}]*min-height:\\s*var\\(--hit\\)`, 'u'), `手机 ${sel} 须保证 >= 44px（--hit）真高`);
  }
  assert.match(css, /\.cv\.m\s+\.td-panel\s+\.td-acts\s*\{[^}]*gap:\s*var\(--hit-gap\)/u, '手机标题栏右侧按钮间距须 >= 8px（--hit-gap）');
  assert.match(css, /\.cv\.m\s+:is\([^)]*\.td-act[^)]*\)::after\s*\{\s*content:\s*none/u, '手机端已给 44px 真高后须关闭 a11y 透明 ::after 扩区');

  const tsx = readCv('Tidy.tsx');
  assert.match(tsx, /className="td-ph-name short"/u, '整理专项标题须标记 short 防止窄屏被挤成竖排换行');
  assert.match(tsx, /className="td-run-line"/u, '正在整理的进度文案须独立成行，不与标题按钮争宽');
  assert.match(tsx, /l\.running && w\.state \? <p className="td-run-line">\{w\.state\}<\/p>/u, '无建议仅正在整理时须读取 w.state 展示实时进度文案');
  assert.match(tsx, /has-go/u, '已处理行须标记 has-go 以便手机端按是否有「去专项」自适应列宽');

  const osCss = readCv('owner-send.css');
  assert.match(
    osCss,
    /\.cv\.m\s+\.os-board\s*>\s*\.nb-sh\s*\{[^}]*padding:\s*0\s+var\(--sp-4\)\s+var\(--sp-2\)[^}]*font-size:\s*var\(--fs-xs\)/u,
    '手机看板代发草稿标题须与「等你/在做」同阶（12px、16px 内边距）',
  );
});
