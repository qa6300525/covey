// 看板右栏（client/src/cv/railData.ts）：最近交付的一句结论和状态、机器的几个数、额度每个号一行、用量一行。跑：npm run test:boardrail
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { deliveryHead, deliveryState, machineRows, meters, quotaGroups, quotaRows, resolveRailDeliveries, usageLine } from '../client/src/cv/railData.ts';
import { deliveriesOf, deliveryStateOf, isDeliveryLive } from '../shared/deliveries.ts';

// 2026-11-29 10:30（上海）
const NOW = Date.parse('2026-11-29T10:30:00+08:00') / 1000;
const at = (d, h, m = 0) => Date.parse(`2026-${d}T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00+08:00`) / 1000;

test('结论第一句：去掉小标题、Markdown 记号和“结论”二字，到第一个句号；太长截断', () => {
  assert.equal(deliveryHead('## 结论\n\n修复已经上线，Bridge 和网页都是新版本。线上看板对得上。'), '修复已经上线，Bridge 和网页都是新版本。');
  assert.equal(deliveryHead('结论：**F2b 已经上线**，现网是第 608 代 `bc97b4f8`。'), 'F2b 已经上线，现网是第 608 代 bc97b4f8。');
  assert.equal(deliveryHead('```\nlog\n```\n- 第一条：[报告](https://x/y) 写好了'), '第一条：报告 写好了');
  assert.equal(deliveryHead('| a | b |\n|---|---|\n| 1 | 2 |'), 'a b');
  assert.equal(deliveryHead('甲'.repeat(100)).length, 80);
  assert.equal(deliveryHead(''), '');
});

test('交付状态：写了上线是已上线；只写了提交是已合主干带短号；只有产物写几个；都没有是做完', () => {
  assert.deepEqual(deliveryState({ deployed: true, commit: 'abc', artifacts: 2 }), { state: 'live', text: '已上线' });
  assert.deepEqual(deliveryState({ deployed: false, commit: '49a4b6a0123456', artifacts: 4 }), { state: 'merged', text: '已合主干 49a4b6a' });
  assert.deepEqual(deliveryState({ deployed: false, commit: '', artifacts: 3 }), { state: 'files', text: '3 个产物' });
  assert.deepEqual(deliveryState({ deployed: false, commit: '', artifacts: 0 }), { state: 'done', text: '做完' });
});

test('服务端：每个话题一行，列最近 8 个；话题数、已上线数按全部算；提交只取第一个', () => {
  const rows = Array.from({ length: 10 }, (_, i) => ({
    topic_key: `k${i}`, number: 900 + i, title: `话题 ${i}`, at: NOW - i * 60, head: '结论', artifacts: i,
    commit: i % 2 ? `c${i}aaaaaaa d${i}bbbbbbb` : '', deployed: i < 3 ? '本机现网第 609 代' : '',
  }));
  const d = deliveriesOf(rows);
  assert.equal(d.items.length, 8);
  assert.equal(d.topics, 10);
  assert.equal(d.live, 3);
  assert.equal(d.items[1].commit, 'c1aaaaaaa');
  assert.equal(d.items[0].deployed, true);
  assert.equal(d.items[5].deployed, false);
});

test('服务端：话题的交付状态（结果收件箱的层）按类型挑字段透传，形状不对就不带', () => {
  const shipping = {
    layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'releasing', phase: '自动测试中', detail: '自动上线中：带扩展核心测试',
    measured: true, held: false, commits: ['abc1234def01', 'nope!', 7], commits_more: 2, extra: 'x',
  };
  assert.deepEqual(deliveryStateOf(shipping), {
    layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'releasing', phase: '自动测试中', detail: '自动上线中：带扩展核心测试',
    measured: true, commits: ['abc1234def01'], commits_more: 2,
  });
  assert.deepEqual(deliveryStateOf({ layer: 'live', label: '已生效可用', kind: 'doc' }), { layer: 'live', label: '已生效可用', kind: 'doc' });
  assert.equal(deliveryStateOf({ layer: 'shipping', label: '排队上线中', kind: 'code', held: true }).held, true);
  for (const bad of [null, 'live', [], { label: '待拍板', kind: 'doc' }, { layer: 'decide', label: 7, kind: 'doc' }]) {
    assert.equal(deliveryStateOf(bad), undefined);
  }
});

test('机器：监控那行拆成格，读不到写 null，80% 起算吃紧；没装监控写原因', () => {
  assert.deepEqual(meters('CPU 9% · 内存 80% · 盘 51%'), [
    { label: 'CPU', value: 9, hot: false }, { label: '内存', value: 80, hot: true }, { label: '盘', value: 51, hot: false }]);
  assert.deepEqual(meters('CPU ? · 内存 26%')[0], { label: 'CPU', value: null, hot: false });
  assert.deepEqual(meters('CPU 0% · 内存 <1% · 盘 14%')[1], { label: '内存', value: 0.4, hot: false }); // 空着的容器：不是 0%，也不丢这一格
  const rows = machineRows([
    { alias: 'local', title: '本机', note: '', access: '', listed: false, ssh: '', runs: false, link: null, node: { dot: 'ok', line: 'CPU 9% · 内存 80% · 盘 51%', grey: false }, check: null, checking: null, local: true },
    { alias: 'gpu1', title: '', note: '', access: 'write', listed: true, ssh: 'gpu1', runs: true, link: { state: 'down', text: '连不上' }, node: null, check: null, checking: null, local: false },
  ]);
  assert.equal(rows[0].dot, 'ok');
  assert.equal(rows[0].meters.length, 3);
  assert.deepEqual([rows[1].title, rows[1].dot, rows[1].note], ['gpu1', 'down', '连不上']);
  assert.deepEqual(machineRows(undefined), []);
});

const win = (kind, left, over = {}) => ({ kind, label: kind === '5h' ? '5 小时' : '周', left, resets_at: at('12-03', 15), checked_at: NOW - 60, ...over });
const pool = (windows, over = {}) => ({ key: '', label: '', active: false, state: 'ok', available_at: null, windows, ...over });
const acc = (name, pools, over = {}) => ({ name, state: 'ok', available_at: null, pools, ...over });
const src = (accounts, over = {}) => ({ id: 'g', kind: 'gateway', title: 'Claude 网关', collected_at: NOW - 60, ttl: 600, stale_after: 900, read_at: NOW - 60,
  failing: false, usable: 0, total: accounts.length, next_available_at: null, low: false, dry: false, expand: false, relogin: [], accounts, ...over });

test('额度：每个号一行，周剩余；偏紧红，5 小时偏紧另写；用完、要重新登录写原因', () => {
  const rows = quotaRows(src([
    acc('A1', [pool([win('5h', 0.99), win('7d', 0.08)])]),
    acc('A2', [pool([win('5h', 0.1), win('7d', 0.6)])]),
    acc('A3', [pool([win('7d', 0.01)], { state: 'spent', available_at: at('12-01', 3, 2) })], { state: 'spent', available_at: at('12-01', 3, 2) }),
    acc('A4', [pool([win('7d', 0.5)])], { state: 'login_required' }),
    acc('A5', [pool([win('7d', 0.87)])]),
  ]), NOW);
  assert.deepEqual(rows.map((r) => [r.name, r.tone, r.pct, r.h5]), [
    ['A1', 'tight', 8, null], ['A2', 'tight', 60, 10], ['A3', 'off', null, null], ['A4', 'off', null, null], ['A5', 'ok', 87, null]]);
  assert.match(rows[2].note, /用完.*12月1日 03:02 恢复/u);
  assert.equal(rows[3].note, '要重新登录');
});

test('额度：agy 一个号几个池时每池一行，名字带池名；已重置还没新读数的格不算', () => {
  const g = (left) => pool([win('5h', left, { resets_at: at('11-29', 10, 0), checked_at: at('11-29', 9, 0) }), win('7d', 0.4)], { key: 'gemini', label: 'Gemini' });
  const t = pool([win('7d', 0.9)], { key: '3p', label: 'Claude/GPT' });
  const rows = quotaRows(src([acc('主号', [g(0.05), t])], { kind: 'agy', title: 'agy' }), NOW);
  assert.deepEqual(rows.map((r) => [r.name, r.tone, r.pct]), [['主号 · Gemini', 'ok', 40], ['主号 · Claude/GPT', 'ok', 90]]);
});

test('看板右栏额度分组（U6）：单池来源保持扁平，多池来源按账号分组且子行仅展示清晰池名', () => {
  const single = quotaGroups(src([acc('Codex 主号', [pool([win('7d', 0.2)])])], { id: 'codex', kind: 'codex', title: 'Codex' }), NOW);
  assert.equal(single.length, 1);
  assert.equal(single[0].account, '');
  assert.deepEqual(single[0].rows.map((r) => [r.name, r.pct]), [['Codex 主号', 20]]);

  const multi = quotaGroups(src([
    acc('主号', [
      pool([win('7d', 0.24)], { key: 'gemini', label: 'Gemini' }),
      pool([win('7d', 1.0)], { key: '3p', label: 'Claude/GPT' }),
    ]),
    acc('副号', [
      pool([win('7d', 0, { resets_at: at('12-08', 14, 5) })], { key: 'gemini', label: 'Gemini', state: 'spent', available_at: at('12-08', 14, 5) }),
      pool([win('7d', 0)], { key: '3p', label: 'Claude/GPT', state: 'spent' }),
    ], { state: 'spent' }),
  ], { id: 'agy', kind: 'agy', title: 'Antigravity' }), NOW);
  assert.deepEqual(multi.map((g) => [g.account, g.rows.map((r) => r.name)]), [
    ['主号', ['Gemini', 'Claude/GPT']],
    ['副号', ['Gemini', 'Claude/GPT']],
  ]);
  assert.equal(multi[1].rows[0].tone, 'off');
  assert.equal(multi[1].rows[0].note, '周用完，12月8日 14:05 恢复');
});

test('用量一行：近 7 天合计、今天、每天相对高度；没数据不画', () => {
  const days = Array.from({ length: 9 }, (_, i) => ({ date: `2026-11-${String(21 + i).padStart(2, '0')}`, tokens: (i + 1) * 10, tasks: 0, topics: 0, input: 0, cache: 0, output: 0, untracked: 0 }));
  const u = usageLine({ days });
  assert.equal(u.week, 30 + 40 + 50 + 60 + 70 + 80 + 90);
  assert.equal(u.today, 90);
  assert.equal(u.bars.length, 7);
  assert.equal(u.bars[6], 1);
  assert.equal(usageLine({ days: [] }), null);
  assert.equal(usageLine(null), null);
});

test('额度：只有日额度的号也有读数，偏紧或用完标红；同时有周/5h 窗口时不混入日窗口', () => {
  const day = (left) => ({ kind: 'day', label: '日', left, resets_at: NOW + 3600, checked_at: NOW - 60 });
  const rows = quotaRows(src([
    acc('日号', [pool([day(1.0)])]),
    acc('日号中', [pool([day(0.42)])]),
    acc('日号紧', [pool([day(0.05)])]),
    acc('周号', [pool([win('7d', 0.7), day(0.01)])]),
    acc('五小时号', [pool([win('5h', 0.55), day(0.01)])]),
  ], { id: 'd', kind: 'codex', title: '日额度' }), NOW);
  assert.deepEqual(rows.map((r) => [r.name, r.pct, r.tone]), [
    ['日号', 100, 'ok'],
    ['日号中', 42, 'ok'],
    ['日号紧', 5, 'tight'],
    ['周号', 70, 'ok'],
    ['五小时号', 55, 'ok'],
  ]);
});

test('额度：来源读数超过 2 倍 ttl 时与设置页同口径不画陈旧百分比', () => {
  const rows = quotaRows(src([
    acc('过旧号', [pool([win('7d', 0.12)])]),
    acc('停用号', [pool([win('7d', 0.5)])], { state: 'login_required' }),
  ], { collected_at: NOW - 2000, ttl: 600 }), NOW);
  assert.deepEqual(rows.map((r) => [r.name, r.pct, r.tone, r.note]), [
    ['过旧号', null, 'ok', ''],
    ['停用号', null, 'off', '要重新登录'],
  ]);
});

test('看板右栏顺序与窄屏折行：额度位于用量下方，收件箱卡片窄容器折行防标题消失', () => {
  const cvDir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
  const rail = readFileSync(join(cvDir, 'BoardRail.tsx'), 'utf8');
  assert.match(rail, /<Usage \/>\s*<Quota \/>/u);
  const boardCss = readFileSync(join(cvDir, 'board-v4.css'), 'utf8');
  assert.match(boardCss, /\.cv \.nb-actgrid,\s*\.cv \.nb-rows\s*\{[^}]*display:\s*flex;\s*flex-direction:\s*column/u);
  assert.match(boardCss, /\.cv \.nb-act\s*\{[^}]*display:\s*flex;\s*flex-direction:\s*column/u);
});

test('右栏最近交付按 delivery_state 翻绿：顺带自动上线提交不再停在已合主干，排队中/暂停/非实测与文档交付各有降级口径', () => {
  // 1. 服务端 deliveriesOf：代码交付以 delivery_state.layer === live 为准，文档交付不虚增已上线数
  const rows = [
    {
      topic_key: 't-ridealong', number: 201, title: '顺带上线提交', at: NOW - 30, head: '结论：已合入主干', artifacts: 1,
      commit: 'aaaa11112222', deployed: '',
      delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'live', phase: '已生效', measured: true, commits: ['aaaa11112222'] },
    },
    {
      topic_key: 't-shipping', number: 202, title: '正在自动测试', at: NOW - 60, head: '结论：代码已合入', artifacts: 0,
      commit: 'bbbb22223333', deployed: '模型旧自述',
      delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'releasing', phase: '自动测试中', measured: true, commits: ['bbbb22223333'] },
    },
    {
      topic_key: 't-held', number: 203, title: '自动上线暂停', at: NOW - 90, head: '结论：等修复重试', artifacts: 0,
      commit: 'cccc33334444', deployed: '',
      delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'held', phase: '自动上线暂停', measured: true, held: true },
    },
    {
      topic_key: 't-claimed', number: 204, title: '远端自述已部署', at: NOW - 120, head: '结论：远端已部署', artifacts: 0,
      commit: 'dddd44445555', deployed: '',
      delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'claimed', phase: '已部署', measured: false },
    },
    {
      topic_key: 't-doc', number: 205, title: '纯分析报告', at: NOW - 150, head: '结论：报告已落盘', artifacts: 2,
      commit: '', deployed: '',
      delivery_state: { layer: 'live', label: '已生效可用', kind: 'doc' },
    },
    {
      topic_key: 't-legacy', number: 206, title: '旧格式回退', at: NOW - 180, head: '结论：已上线', artifacts: 0,
      commit: 'eeee55556666', deployed: '本机现网第 700 代',
    },
  ];
  const d = deliveriesOf(rows);
  assert.equal(d.topics, 6);
  assert.equal(d.live, 3, '顺带上线(live) + 远端自述(claimed) + 旧格式回退 = 3；文档与排队中/暂停不计入已上线');
  assert.equal(d.items[0].deployed, true);
  assert.equal(d.items[1].deployed, false);
  assert.equal(d.items[2].deployed, false);
  assert.equal(d.items[3].deployed, true);
  assert.equal(d.items[4].deployed, false);
  assert.equal(d.items[5].deployed, true);

  // 2. deliveryState 卡片胶囊：阶段词、held 警示标记、非本机实测提示与外仓降级
  const sLive = deliveryState(d.items[0]);
  assert.equal(sLive.state, 'live');
  assert.equal(sLive.text, '已生效');
  assert.equal(sLive.measured, true);
  assert.match(sLive.tip ?? '', /本机实测/u);

  const sShip = deliveryState(d.items[1]);
  assert.equal(sShip.state, 'shipping');
  assert.equal(sShip.text, '自动测试中');
  assert.equal(sShip.held, undefined);

  const sHeld = deliveryState(d.items[2]);
  assert.equal(sHeld.state, 'shipping');
  assert.equal(sHeld.text, '自动上线暂停');
  assert.equal(sHeld.held, true);

  const sClaimed = deliveryState(d.items[3]);
  assert.equal(sClaimed.state, 'live');
  assert.equal(sClaimed.text, '已部署');
  assert.equal(sClaimed.measured, false);
  assert.match(sClaimed.tip ?? '', /按话题自述，非本机实测/u);

  const sDoc = deliveryState(d.items[4]);
  assert.deepEqual(sDoc, { state: 'files', text: '2 个产物' });

  const sCommitted = deliveryState({
    deployed: false, commit: 'ffff66667777', artifacts: 0,
    delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'committed', phase: '已提交待部署', measured: false },
  });
  assert.equal(sCommitted.state, 'merged');
  assert.equal(sCommitted.text, '已提交待部署');
  assert.equal(sCommitted.measured, false);

  // 3. resolveRailDeliveries 叠加实时快照：stats 还没刷新时，快照里 t-shipping 翻 live 立即同步翻绿并加 1
  assert.equal(isDeliveryLive(d.items[0].delivery_state, false), true);
  const overlaid = resolveRailDeliveries(d, [
    {
      key: 't-shipping',
      delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'live', phase: '已生效', measured: true },
    },
  ]);
  assert.equal(overlaid.live, 4);
  assert.equal(overlaid.shipping, 1);
  assert.equal(overlaid.items[1].deployed, true);
  assert.equal(deliveryState(overlaid.items[1]).state, 'live');
  assert.equal(deliveryState(overlaid.items[1]).text, '已生效');

  // 4. M6：近 24 小时这一轮只是后续闲聊（既没 commit 也没 deployed、服务端没给 delivery_state）时，绝不从快照叠加旧代码交付
  const chatOnly = deliveriesOf([
    { topic_key: 't-chat', number: 207, title: '闲聊追问', at: NOW - 10, head: '好的收到', artifacts: 0, commit: '', deployed: '' },
  ]);
  const notLeaked = resolveRailDeliveries(chatOnly, [
    {
      key: 't-chat',
      delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'live', phase: '已生效', measured: true },
    },
  ]);
  assert.equal(notLeaked.live, 0);
  assert.equal(notLeaked.items[0].deployed, false);
  assert.deepEqual(deliveryState(notLeaked.items[0]), { state: 'done', text: '做完' });
});
