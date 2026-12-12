// 专项页的一页简报（T971 第二期，client/src/cv/briefOne.ts）：按持球方分块、块里卡得越久越靠前、头部小标、
// 自动那行不露条目编号、复盘条的数。跑：npm run test:briefone
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as B from '../client/src/cv/briefData.ts';
import * as O from '../client/src/cv/briefOne.ts';
import * as K from '../client/src/cv/briefLinks.ts';
import { unlayeredRules } from '../vite-layer-order.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const NOW = 1_800_000_000;
const H = 3600;
const topic = (key, number, tone, extra = {}) => ({
  key, number, title: `话题${number}`, kind: 'topic', project_key: 'p1', state: tone === 'running' ? '在做' : '做完', tone, unseen: false,
  updated_at: NOW - 600, harness: 'claude', model: '', latest: '', latest_role: 'agent', round: 1, started_at: NOW - 3600, context: null, running: null,
  progress: {}, ...extra,
});
const item = (id, extra = {}) => ({ id, criterion: `标准${id}`, title: `条目${id}`, topic: '', needs: [], evidence: '', gap: '', state: 'open', at: NOW - 20 * H, ...extra });
const action = (id, extra = {}) => ({ id, title: `动作${id}`, note: '', items: [], topics: [], state: 'open', at: NOW - 20 * H, ...extra });

function build(project, topics, questions = []) {
  const p = { key: 'p1', title: '专项', goal: '目标', status: '在做', status_reason: '', lead_topic_key: 'lead', started_at: NOW - 86400, topic_keys: topics.map((t) => t.key),
    memory: [], library: [], updated_at: NOW, counts: { topics: 0, waiting: 0, running: 0 }, ...project };
  const snap = { topics: [...topics, { ...topic('lead', 0, 'done'), kind: 'lead' }], questions, projects: [p] };
  const b = B.briefOf(p, snap, NOW);
  return O.oneBrief(b, p, snap, NOW);
}

test('在你手上：负责人标的等你（挂一个话题就带去那个话题）、话题的题、停住的话题，等得久的在前', () => {
  const ts = [topic('k24', 24, 'done'), topic('k27', 27, 'stopped', { updated_at: NOW - 2 * H }), topic('k31', 31, 'waiting')];
  const o = build({
    checklist: [item('c3', { waiting_on: 'owner', gap: '去 T24 定先上哪个池', topics: ['T24'], waiting_since: NOW - 3 * H })],
    actions: [action('a3', { title: '新模型上线', items: ['c3'], topics: ['k24'] })],
  }, ts, [{ token: 'q31', topic_key: 'k31', state: 'open', asked_at: NOW - H, questions: [{ id: 'a', question: '按周还是按月？' }] }]);
  assert.deepEqual(o.you.map((r) => [r.kind, r.what, r.topic?.key]), [
    ['item', '去 T24 定先上哪个池', 'k24'],
    ['stopped', '已停住，待决定继续或结束', 'k27'],
    ['topic', '要你定：按周还是按月？', 'k31'],
  ]);
  assert.equal(o.you[0].where, '动作「新模型上线」');
  assert.deepEqual([o.hold, o.holdWords], ['you', '等你 3']);
});

test('在负责人手上：动作的话题都结束了、条目没满足（待核对），挂多久从最后一个话题结束算；没人在跑也没收尾也算一件', () => {
  const ts = [topic('k18', 18, 'done', { updated_at: NOW - 31 * H })];
  const o = build({ checklist: [item('c7', { topic: 'k18' })], actions: [action('a5', { title: '值守接回', items: ['c7'], topics: ['k18'] })] }, ts);
  assert.deepEqual(o.lead.map((r) => [r.what, r.since]), [['「值守接回」话题已结束，待负责人核对', NOW - 31 * H]]);
  assert.deepEqual([o.hold, o.holdWords], ['lead', '待核对 1']);
  const idle = build({ checklist: [item('c1')], actions: [action('a1', { items: ['c1'] })] }, [topic('k1', 1, 'done')]);
  assert.deepEqual(idle.lead.map((r) => [r.key, r.what]), [['stall', '没有在做的话题，也未收尾']]);
});

test('在跑：比自己平均慢很多的（这一步 ≥ 平均每步 3 倍且 ≥ 10 分钟）排前、标出来；其余按编号大的在前', () => {
  const ts = [
    topic('k31', 31, 'running'),
    topic('k32', 32, 'running', { progress: { slow_step: { number: 4, since: NOW - 2760, seconds: 2760, usual: 300 } } }),
    topic('k33', 33, 'running', { progress: { slow_step: { number: 2, since: NOW - 400, seconds: 400, usual: 100 } } }),  // 不到 10 分钟：不算
  ];
  const o = build({}, ts);
  assert.deepEqual(o.run.map((r) => [r.topic.number, r.slow]), [[32, true], [33, false], [31, false]]);
  assert.deepEqual([o.hold, o.holdWords], ['run', '3 在做']);
});

test('进展：没做完的按 等你 → 待核对 → 在做 → 将要做 排，做完的另放', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done'), topic('k3', 3, 'done')];
  const o = build({
    checklist: [item('c1', { topic: 'k1' }), item('c2', { topic: 'k2', state: 'done', evidence: '有' }), item('c3', { topic: 'k3' }), item('c4', { waiting_on: 'owner', gap: '定一下' }), item('c5')],
    actions: [action('a1', { items: ['c1'], topics: ['k1'] }), action('a2', { items: ['c2'], topics: ['k2'] }), action('a3', { items: ['c3'], topics: ['k3'] }),
      action('a4', { items: ['c4'] }), action('a5', { items: ['c5'] })],
  }, ts);
  assert.deepEqual(o.open.map((v) => [v.action.id, v.state]), [['a4', 'owner'], ['a3', 'check'], ['a1', 'doing'], ['a5', 'next']]);
  assert.deepEqual(o.done.map((v) => v.action.id), ['a2']);
});

test('等了多久写到分钟，自动那行的条目编号换成条目名，复盘取等你最久的三次', () => {
  assert.deepEqual([O.waited(30), O.waited(11400), O.waited(3600), O.waited(86400 + 7 * 3600)], ['刚刚', '3 小时 10 分', '1 小时', '1 天 7 小时']);
  assert.equal(O.named('还没满足 c3、c7', [{ id: 'c3', title: '选池子', criterion: 'x' }, { id: 'c7', criterion: '值守接回' }]), '还没满足 「选池子」、「值守接回」');
  const lane = (label, lead, waits) => ({ label, lead, waits: waits.map(([s, e]) => ({ s, e, open: false })) });
  const r = O.retroOf({ lanes: [lane('T24', false, [[0, 35 * H], [0, H]]), lane('负责人', true, [[0, 8 * H]])], questions: [1, 2, 3], leadAnswered: 1, reworks: [1, 2] });
  assert.deepEqual([r.asked, r.byLead, r.rework, r.longest.map((x) => [x.who, x.sec])], [3, 1, 2, [['T24', 35 * H], ['负责人', 8 * H], ['T24', H]]]);
  assert.equal(O.retroOf(null), null);
});

test('页面：删掉负责人空闲大卡片与小输入框，合入话题与文件资源轨、目标展开背景及默认折叠的一行进展摘要', () => {
  const src = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.doesNotMatch(src, /LeadPanel|useSay|<textarea|负责人 · 空闲|bo-foot|bo-band/u);
  assert.match(src, /data-testid="brief-resources-rail"/u);
  assert.match(src, /data-testid="brief-bg-toggle"/u);
  assert.match(src, /data-testid="brief-bg-box"/u);
  assert.match(src, /data-testid="brief-jump-resources"/u);
  assert.match(src, /data-testid="brief-chat-link"/u);
  assert.match(src, /data-testid="brief-memory-link"/u);
  assert.match(src, /data-testid="brief-file-copy"/u);
  assert.equal((src.match(/<ProjectTimeline\b/gu) || []).length, 1);
  assert.match(src, /defaultOpen=\{loc\.hash === `#\$\{TIMELINE_ID\}`\}/u);
  assert.match(src, /useState<'list' \| 'flow'>\(\(\) => \(pref\('bo\.view', 'list'\) === 'flow' \? 'flow' : 'list'\)\)/u);
  assert.match(src, /setPref\('bo\.view', v\)/u);
  assert.doesNotMatch(src, /RetroStrip|\/report`/u);
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  assert.match(css, /@layer ui/u);
  assert.match(css, /container-name:\s*brief/u);
  assert.match(css, /@container brief \(min-width:\s*920px\)/u);
  assert.doesNotMatch(css, /@media\s*\(max-width:\s*767px\)/u, '简报改用容器查询，不再按视口 767px 切双栏');
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, '简报样式禁止裸十六进制色值');
  assert.doesNotMatch(css, /border-left:\s*3px/u, '去掉左侧 3px 彩条');
});

test('话题轨排序与大小专项口径：活跃与有结果置顶；小专项或待看少默认全露；大专项默认 6 条且支持搜索、筛选与文件分类', () => {
  const smallTopics = [
    topic('k1', 1, 'done', { updated_at: NOW - 100 }),
    topic('k2', 2, 'result', { board: 'result', unseen: true, updated_at: NOW - 500 }),
    topic('k3', 3, 'running', { updated_at: NOW - 300 }),
    topic('k4', 4, 'done', { updated_at: NOW - 200 }),
    topic('k5', 5, 'stopped', { board: 'stopped', updated_at: NOW - 400 }),
    topic('k6', 6, 'waiting', { updated_at: NOW - 600 }),
  ];
  const small = O.selectBriefTopics(smallTopics, { now: NOW, live: true });
  assert.equal(small.isSmall, true);
  assert.equal(small.activeFilter, 'all');
  assert.equal(small.shown.length, 6, '总话题 <= 15 默认展示全部');
  assert.deepEqual(
    small.shown.map((x) => x.topic.number),
    [6, 5, 3, 2, 1, 4],
    '顺序为 等你 > 停住 > 在做 > 有结果没看 > 已读按最近',
  );

  // 大专项（20 话题，8 个活跃）：默认筛 active，收起露出 6 条，展开露 8 条，搜 T 号跨全量命中
  const bigTopics = [
    ...Array.from({ length: 8 }, (_, i) => topic(`a${i}`, 200 + i, 'result', { board: 'result', unseen: true, updated_at: NOW - i * 60 })),
    ...Array.from({ length: 12 }, (_, i) => topic(`d${i}`, 100 + i, 'done', { updated_at: NOW - 1000 - i * 60 })),
  ];
  const bigCollapsed = O.selectBriefTopics(bigTopics, { now: NOW, live: true });
  assert.equal(bigCollapsed.isSmall, false);
  assert.equal(bigCollapsed.activeFilter, 'active');
  assert.equal(bigCollapsed.shown.length, O.BRIEF_TOPIC_PREVIEW);
  assert.equal(bigCollapsed.restCount, 2);

  const bigExpanded = O.selectBriefTopics(bigTopics, { now: NOW, live: true, expanded: true });
  assert.equal(bigExpanded.shown.length, 8);

  const bigSearch = O.selectBriefTopics(bigTopics, { now: NOW, live: true, query: 't105' });
  assert.deepEqual(bigSearch.shown.map((x) => x.topic.number), [105]);

  // 大专项但待看 <= 2：默认切回 all，避免首屏空旷
  const calmBig = [
    topic('r1', 301, 'running', { updated_at: NOW - 10 }),
    ...Array.from({ length: 18 }, (_, i) => topic(`c${i}`, 10 + i, 'done', { updated_at: NOW - 100 - i * 60 })),
  ];
  const calmSel = O.selectBriefTopics(calmBig, { now: NOW, live: true });
  assert.equal(calmSel.activeFilter, 'all');
  assert.equal(calmSel.shown.length, O.BRIEF_TOPIC_PREVIEW);
  assert.equal(calmSel.shown[0].topic.number, 301);

  // 专项简报话题轨稳定排序：大专项多在跑话题心跳更新 updated_at 时不跳位、不换批，与侧栏/看板一致
  const running8 = Array.from({ length: 8 }, (_, i) =>
    topic(`run${i}`, 400 + i, 'running', {
      updated_at: NOW - (8 - i) * 10,
      running: { started_at: NOW - (8 - i) * 600 },
    }),
  );
  const done10 = Array.from({ length: 10 }, (_, i) =>
    topic(`done${i}`, 300 + i, 'done', { updated_at: NOW - 5000 - i * 60 }),
  );
  const baseRunSel = O.selectBriefTopics([...running8, ...done10], { now: NOW, live: true });
  assert.equal(baseRunSel.activeFilter, 'active');
  const baseShownKeys = baseRunSel.shown.map((x) => x.topic.key);
  assert.deepEqual(baseShownKeys, ['run7', 'run6', 'run5', 'run4', 'run3', 'run2']);

  for (let tick = 1; tick <= 6; tick += 1) {
    const mutated = [
      ...running8.map((t, i) => ({
        ...t,
        updated_at: NOW + tick * 5 + ((i + tick) % 8) * 100,
      })),
      ...done10,
    ];
    const sel = O.selectBriefTopics(mutated, { now: NOW + tick * 5, live: true });
    assert.deepEqual(
      sel.shown.map((x) => x.topic.key),
      baseShownKeys,
      `tick=${tick} 心跳只改 updated_at 时简报默认露出的 6 条运行话题不得换批或跳位`,
    );
  }

  // 排队同档同样按入队时间稳定排位，不受 updated_at 心跳影响
  const queuedPair = [
    topic('q-old', 501, 'queued', {
      updated_at: NOW + 900,
      queued_jobs: [{ job_id: 'j1', message_id: 'm1', text: 'a', created_at: NOW - 400 }],
    }),
    topic('q-new', 502, 'queued', {
      updated_at: NOW - 50,
      queued_jobs: [{ job_id: 'j2', message_id: 'm2', text: 'b', created_at: NOW - 100 }],
    }),
  ];
  const qSel = O.selectBriefTopics(queuedPair, { now: NOW, live: true });
  assert.deepEqual(qSel.shown.map((x) => x.topic.key), ['q-new', 'q-old']);

  // 当 run0 转为等你时自然浮到最前
  const promoted = [
    ...running8.map((t) => (t.key === 'run0' ? { ...t, state: '等你', tone: 'waiting', running: undefined, updated_at: NOW + 200 } : t)),
    ...done10,
  ];
  const promotedSel = O.selectBriefTopics(promoted, { now: NOW + 200, live: true });
  assert.equal(promotedSel.shown[0].topic.key, 'run0');

  // 文件分类与倒序筛选
  const files = [
    { name: 'report.md', kind: 'doc', link: '/a/report.md', at: NOW - 300 },
    { name: 'compare.png', kind: 'image', link: '/a/compare.png', at: NOW - 100 },
    { name: 'metrics.json', kind: 'file', link: '/a/metrics.json', at: NOW - 200 },
    { name: '交付', kind: 'file', link: 'commit abc', at: NOW - 50 },
  ];
  const allFiles = O.selectBriefFiles(files, 'all');
  assert.deepEqual(allFiles.counts, { all: 4, doc: 2, img: 1, data: 1 });
  assert.equal(allFiles.filtered[0].name, '交付');
  assert.deepEqual(O.selectBriefFiles(files, 'img').filtered.map((f) => f.name), ['compare.png']);
  assert.deepEqual(O.selectBriefFiles(files, 'data').filtered.map((f) => f.name), ['metrics.json']);
  assert.equal(O.cleanGoalText('目标：把简报做清爽'), '把简报做清爽');
});

test('停住了跟看板走：开着看板时只认 board=stopped（几天前停过、看板已不挂的不算在你手上），没开看板时只取三天内的', () => {
  // 用户 11-29 看到一个专项「等你 20」：一轮失败、中断过的话题状态一直是停住，几天前的全被算成在你手上
  const D = 86400;
  const ts = [
    topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }),            // 看板放下了（看过 12 小时、点了不管了、负责人接手的成员）
    topic('k2', 2, 'stopped', { board: 'cancelled', updated_at: NOW - 2 * H }),   // 看板上记成别的
    topic('k3', 3, 'stopped', { board: 'stopped', updated_at: NOW - 4 * D }),     // 看板上还挂着：再久也算
    topic('k4', 4, 'stopped', { updated_at: NOW - 2 * D }),                       // 没开看板：三天内算
    topic('k5', 5, 'stopped', { updated_at: NOW - 4 * D }),                       // 没开看板：三天前的不算
    topic('k6', 6, 'done', { tone: undefined, state: '空闲', latest_status: 'failed', updated_at: NOW - H }), // 无 board 老数据：三天内最新轮失败算停住
  ];
  const o = build({}, ts);
  assert.deepEqual(o.you.map((r) => [r.kind, r.topic?.key]), [['stopped', 'k3'], ['stopped', 'k4'], ['stopped', 'k6']]);
  assert.equal(o.holdWords, '等你 3');
  const none = build({}, [topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }), topic('k2', 2, 'running', { board: 'running' })]);
  assert.deepEqual([none.you.length, none.hold, none.holdWords], [0, 'run', '1 在做']);
});

test('状态词和侧栏一个口径：看板已不挂的旧停住写“已停止”，看板上挂着的写“停住了”', () => {
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: '' })), '已停止');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: 'stopped' })), '停住了');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped')), '停住了');
  const line = B.autoLine('next', [], [topic('k9', 9, 'stopped', { board: '', updated_at: NOW - 3 * H })], new Set(), NOW);
  assert.match(line, /T9 .*已停止/u);
  assert.doesNotMatch(line, /停住了/u);
});

// 话题之间的联系（用户 11-29 选的：行内标因果 + 点话题看上下游 + 竖向脉络）。条目名故意不带编号，好查界面上不露 c1、a1
const NAMES = { c1: '选池子', c2: '压测', c3: '上线', c4: '值守接回', c5: '写文档', c6: '甲', c7: '乙' };
function linked({ c1 = 'open', c2 = 'open' } = {}) {
  const ts = [topic('k1', 1, 'done'), topic('k2', 2, 'running'), topic('k3', 3, 'done'), topic('k5', 5, 'done')];
  const p = {
    key: 'p1', title: '专项', goal: '目标', status: '在做', status_reason: '', lead_topic_key: 'lead', started_at: NOW - 86400, topic_keys: ts.map((t) => t.key),
    memory: [], library: [], updated_at: NOW, counts: { topics: 0, waiting: 0, running: 0 },
    checklist: [
      item('c1', { title: NAMES.c1, topic: 'k1', state: c1 }),
      item('c2', { title: NAMES.c2, topic: 'k2', needs: ['c1'], state: c2 }),
      item('c3', { title: NAMES.c3, topic: 'k3', needs: ['c2'] }),
      item('c4', { title: NAMES.c4, needs: ['c2'], gap: '等压测出数' }),
      item('c5', { title: NAMES.c5, topic: 'k5' }),
      item('c6', { title: NAMES.c6, needs: ['c7'] }),
      item('c7', { title: NAMES.c7, needs: ['c6'] }),  // 成环：不死循环
    ],
    actions: [action('a1', { title: '部署', items: ['c1', 'c2'], topics: ['k1', 'k2'] }), action('a2', { title: '收尾', items: ['c3', 'c4', 'c5'], topics: ['k3', 'k5'] })],
  };
  const snap = { topics: [...ts, { ...topic('lead', 0, 'done'), kind: 'lead' }], questions: [], projects: [p] };
  return B.briefOf(p, snap, NOW);
}
const NO_IDS = /\b[ca]\d+\b/u;

test('行内因果：前置齐没齐、挡住后面几项，一句人话；没有先后关系、都做完了的不写；在跑的话题前置没齐说“未满足”', () => {
  const b = linked();
  assert.equal(K.hintOf(b, ['c2']), '等待「选池子」做完 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c2'], true), '前置「选池子」未满足 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c3']), '等待「压测」做完');
  assert.equal(K.hintOf(b, ['c1']), '做完将解锁「压测」');
  assert.equal(K.hintOf(b, ['c5']), '');                                       // 没有先后关系：不硬写
  assert.equal(K.hintOf(linked({ c1: 'done' }), ['c2']), '前置已齐 · 挡住后面 2 项');
  assert.equal(K.hintOf(linked({ c1: 'done', c2: 'done' }), ['c2']), '');     // 做完了不再提醒
  assert.equal(K.topicHint(b, 'k2', true), '前置「选池子」未满足 · 挡住后面 2 项');
  const [a1, a2] = b.actions;
  assert.equal(K.actionHint(b, a1), '挡住后面 2 项');                          // 动作里的 c1→c2 不算，只算动作外的 c3、c4
  assert.equal(K.actionHint(b, a2), '等待「压测」做完');
  for (const h of [K.hintOf(b, ['c2']), K.topicHint(b, 'k2'), K.actionHint(b, a1), K.actionHint(b, a2)]) assert.doesNotMatch(h, NO_IDS);
});

test('上下游抽屉：话题看它交付的条目，上游前置 → 当前交付 → 下游解锁，再往前往后还有几项；关联话题带上；条目也能单看', () => {
  const b = linked();
  const f = K.flowOf(b, { topic: 'k2' });
  assert.equal(f.topic?.key, 'k2');
  assert.deepEqual(f.self.map((x) => x.name), ['压测']);
  assert.deepEqual(f.up.map((x) => [x.name, x.word, x.topics.map((t) => t.number)]), [['选池子', '未完成', [1]]]);
  assert.deepEqual(f.down.map((x) => x.name), ['上线', '值守接回']);
  assert.deepEqual([f.upMore, f.downMore], [0, 0]);
  assert.deepEqual(f.acts.map((a) => [a.title, a.word]), [['部署', '在做']]);
  const g = K.flowOf(b, { item: 'c3' });
  assert.deepEqual([g.item?.name, g.up.map((x) => x.name), g.upMore, g.down.length], ['上线', ['压测'], 1, 0]);   // 再往前还有 选池子
  const lone = K.flowOf(b, { topic: 'nope' });
  assert.deepEqual([lone.self.length, lone.up.length, lone.down.length], [0, 0, 0]);
});

test('竖向脉络：有先后的按深度一层一层（先做的在上），同层按动作先后；没先后的按动作归组放下面；成环不死循环；高亮整条主线', () => {
  const b = linked();
  const m = K.flowMap(b);
  assert.equal(m.linked, true);
  const at = (c) => m.layers.find((l) => l.ids.includes(c))?.depth;
  assert.deepEqual(['c1', 'c2', 'c3', 'c4'].map(at), [0, 1, 2, 2]);
  assert.deepEqual(m.layers.find((l) => l.depth === 2).ids.filter((c) => c === 'c3' || c === 'c4'), ['c3', 'c4']);  // 同层按动作、再按条目先后
  assert.ok(at('c6') !== undefined && at('c7') !== undefined);  // 成环的两项照样排进来
  assert.deepEqual(m.loose, [{ title: '收尾', ids: ['c5'] }]);
  const ch = K.chainOf(b, 'c2');
  assert.deepEqual([[...ch.up], [...ch.down].sort()], [['c1'], ['c3', 'c4']]);
  assert.deepEqual(['c1', 'c2', 'c3', 'c4', 'c5'].map((c) => K.onChain(ch, c)), [true, true, true, true, false]);
  assert.deepEqual(m.edges.filter((e) => K.edgeOnChain(ch, e)).map((e) => `${e.from}>${e.to}`).sort(), ['c1>c2', 'c2>c3', 'c2>c4']);
  // 一条先后关系都没有：只按动作分组，不画线
  const flat = build({ checklist: [item('c1', { title: '甲' }), item('c2', { title: '乙' })], actions: [action('a1', { title: '做事', items: ['c1', 'c2'] })] }, []);
  const p = { key: 'p1', checklist: [item('c1', { title: '甲' }), item('c2', { title: '乙' })], actions: [action('a1', { title: '做事', items: ['c1', 'c2'] })], goal: '' };
  const m2 = K.flowMap(B.briefOf(p, { topics: [], questions: [] }, NOW));
  assert.deepEqual([m2.linked, m2.layers.length, m2.loose], [false, 0, [{ title: '做事', ids: ['c1', 'c2'] }]]);
  assert.ok(flat);
});

test('负责人最近一句是干净的纯文本：去掉加粗星号、代码引号、标题和列表记号、链接；连字符下划线照旧', () => {
  assert.equal(O.plainPreview('**结论：两项都需要放长。** 已核对配置为 **`Antigravity · gemini-4-neon · low`*…'), '结论：两项都需要放长。 已核对配置为 Antigravity · gemini-4-neon · low…');
  assert.equal(O.plainPreview('## 进展\n- 部署 [llm-queue-gateway](https://x) 完成\n> 引用'), '进展 部署 llm-queue-gateway 完成 引用');
  assert.equal(O.plainPreview('改 harness_bridge/__init__.py 和 a_b'), '改 harness_bridge/__init__.py 和 a_b');
  assert.doesNotMatch(O.plainPreview('**a** *b* `c` ***d***'), /[*`]/u);
});

test('页面：进展有「列表 | 脉络」切换、默认列表；点 T 号和条目打开上下游抽屉（Esc、点外面关上，顶上「打开话题」）；脉络不再是横向拖动的大图', () => {
  const page = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.match(page, /pref\('bo\.view', 'list'\) === 'flow' \? 'flow' : 'list'/u);  // 默认列表，记住上次选的
  assert.match(page, /data-testid="brief-view-list"[\s\S]*?列表[\s\S]*?data-testid="brief-view-flow"[\s\S]*?脉络/u);
  assert.match(page, /<FlowView b=\{b\} picked=/u);
  // 手机上抽屉是标准底部面板（sheet），脉络是按状态分组的列表（PhoneFlow）
  assert.match(page, /<FlowDrawer b=\{b\} focus=\{focus\} onPick=\{setFocus\} onClose=\{closeFocus\} sheet=\{!desktop\} \/>/u);
  assert.match(page, /<PhoneFlow b=\{b\} onPick=\{setFocus\} \/>/u);
  assert.match(page, /className="bo-why"/u);
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  assert.match(flow, /e\.key === 'Escape'/u);
  assert.match(flow, /className="bf-scrim" onClick=\{onClose\}/u);
  assert.match(flow, />打开话题<\/Link>/u);
  assert.match(flow, /<h4>前置依赖<\/h4>[\s\S]*<h4>当前目标<\/h4>[\s\S]*<h4>后续影响<\/h4>/u);
  assert.doesNotMatch(flow, /GBOX|graphOf/u);
  // 压暗的条目底色不透明（盖住后面的连线），只淡化字和边框
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  assert.match(css, /\.cv \.fd-card\.dim > \*,\s*\.cv \.fm-card\.dim > \*,\s*\.cv \.fm-pill\.dim > \*,\s*\.cv \.fd-chip\.dim > \*\s*\{\s*opacity:\s*0\.35;\s*\}/u);
  assert.doesNotMatch(css, /\.(?:fd-card|fm-card|fm-pill|fd-chip)\.dim\{[^}]*opacity/u);
  // 抽屉、脉络、行内灰字里给人看的字不拼条目 id（只用 name、title、T 号）
  assert.doesNotMatch(flow, /\{(?:it|x|e)\.id\}<|>\{id\}</u);
});

// 脉络 D 前沿优先 + 全景 B（用户 11-29 定；算法照 T1003 样张）
function shaped(list, actions = [], tps = []) {
  const ts = [...tps, { ...topic('lead', 0, 'done'), kind: 'lead' }];
  const p = { key: 'p1', goal: '', checklist: list, actions };
  return B.briefOf(p, { topics: ts, questions: [] }, NOW);
}
const it = (id, needs = [], extra = {}) => item(id, { title: `名${id}`, needs, ...extra });

test('传递约简：c25 依赖 c22、c23、c24、c26、c27，而 c23→c24→c26→c27 已经连着：只剩 c27→c25 和 c22→c25', () => {
  const b = shaped([it('c22'), it('c23'), it('c24', ['c23']), it('c26', ['c24']), it('c27', ['c26']), it('c25', ['c22', 'c23', 'c24', 'c26', 'c27'])]);
  const into25 = K.reducedEdges(b).filter((e) => e.to === 'c25').map((e) => e.from).sort();
  assert.deepEqual(into25, ['c22', 'c27']);
  assert.equal(K.reducedEdges(b).length, 5);  // c23→c24、c24→c26、c26→c27、c27→c25、c22→c25
});

test('前沿三分：Trae 形态（1 项做完 + 4 项串行）前沿 1、接下来 1、再往后 2；全部做完时前沿为空', () => {
  const b = shaped([it('c1', [], { state: 'done' }), it('c2', ['c1']), it('c3', ['c2']), it('c4', ['c3']), it('c5', ['c4'])]);
  assert.deepEqual(K.frontierOf(b), { front: ['c2'], next: ['c3'], later: ['c4', 'c5'] });
  const all = shaped([it('c1', [], { state: 'done' }), it('c2', ['c1'], { state: 'done' })]);
  assert.deepEqual(K.frontierOf(all), { front: [], next: [], later: [] });
});

test('条目状态：卡住、等你、在跑、在等前置、待核对、可以开始、做完、不做了', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done')];
  const b = shaped([
    it('c1', [], { state: 'blocked' }), it('c2', [], { waiting_on: 'owner', gap: '等主人定' }), it('c3', [], { topic: 'k1' }),
    it('c4', ['c9']), it('c5', [], { topic: 'k2' }), it('c6'), it('c7', [], { state: 'done' }), it('c8', [], { state: 'dropped' }), it('c9'),
  ], [], ts);
  assert.deepEqual(['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8'].map((c) => K.itemState(b, c)), ['stop', 'wait', 'run', 'later', 'check', 'ready', 'done', 'gone']);
  assert.deepEqual(['c1', 'c4', 'c6'].map((c) => K.STATE_WORD[K.itemState(b, c)]), ['卡住', '等待前置', '可开始']);
});

test('关系一句：前置齐没齐、做完解锁谁或挡住后面几项；没有前置写没有前置；只写条目名，不露编号', () => {
  const b = shaped([it('c1'), it('c2', [], { state: 'done' }), it('c3', ['c1', 'c2']), it('c4', ['c3']), it('c5', ['c3']), it('c6', ['c2'])]);
  assert.equal(K.relLine(b, 'c3'), '在等「名c1」 · 挡住后面 2 项');
  assert.equal(K.relLine(b, 'c6'), '前置 1 项已齐');
  assert.equal(K.relLine(b, 'c1'), '没有前置 · 做完解锁「名c3」');
  const plain = shaped([item('c1', { title: '', criterion: '选定池子' }), item('c2', { title: '', criterion: '压测', needs: ['c1'] })]);
  for (const c of ['c1', 'c2']) assert.doesNotMatch(K.relLine(plain, c), /\b[ca]\d+\b/u);
});

test('做完的顺序：按 done_at；没有 done_at 的按深度、再按编号，不报错', () => {
  const b = shaped([it('c1', [], { state: 'done', done_at: NOW - 100 }), it('c2', [], { state: 'done', done_at: NOW - 900 }), it('c3', ['c1'], { state: 'done' }), it('c4', [], { state: 'done' })]);
  const o = K.doneOrder(b);
  assert.deepEqual(o.slice(0, 2), ['c2', 'c1']);
  assert.deepEqual(new Set(o), new Set(['c1', 'c2', 'c3', 'c4']));
  assert.deepEqual(K.doneOrder(shaped([it('c4', [], { state: 'done' }), it('c3', ['c4'], { state: 'done' })])), ['c4', 'c3']);
});

test('全景的串行段：约简后 1→1→1 的链并成一段（同一行 → 连着），分叉处另起；段内的线不画；没有先后的单列、没做完的在前', () => {
  const b = shaped([it('c1'), it('c2', ['c1']), it('c3', ['c2']), it('c4', ['c3']), it('c5', ['c3']), it('c6', [], { state: 'done' }), it('c7')]);
  const m = K.chainSegments(b);
  assert.deepEqual(m.rows, [[['c1', 'c2', 'c3']], [['c4'], ['c5']]]);
  assert.deepEqual(m.edges.map((e) => `${e.from}>${e.to}`).sort(), ['c3>c4', 'c3>c5']);
  assert.deepEqual(m.loose, ['c7', 'c6']);
  const red = K.chainSegments(shaped([it('c1'), it('c2', ['c1']), it('c3', ['c1', 'c2'])]));
  assert.deepEqual([red.rows, red.removed], [[[['c1', 'c2', 'c3']]], 1]);
});

test('条目名兜底：有短标题用短标题；没有时截到完成标准的第一个标点，超过 16 字截成 15 字加省略号', () => {
  assert.equal(B.itemName({ title: '选池子', criterion: '很长的完成标准' }), '选池子');
  assert.equal(B.itemName({ title: '  ', criterion: '建服务元信息硬约定（P1-M）：确认平台写入方式' }), '建服务元信息硬约定');
  assert.equal(B.itemName({ criterion: 'P0-1 PD 池提速：RDMA 按 P 并发批量探针' }), 'P0-1 PD 池提速');
  assert.equal(B.itemName({ criterion: '一二三四五六七八九十一二三四五六七八九十，后面' }), '一二三四五六七八九十一二三四五…');
  assert.equal(B.itemName({ criterion: '短的' }), '短的');
  assert.equal(B.itemTitled({ title: '有' }), true);
  // 前沿卡片、抽屉里拿得到完整完成标准；缺口里的编号换成条目名
  const b = shaped([item('c1', { title: '', criterion: '建服务元信息硬约定（P1-M）：确认平台写入方式' }), item('c2', { title: '', criterion: '压测', needs: ['c1'], gap: '等 c1 先定' })]);
  assert.deepEqual([K.flowItem(b, 'c1').titled, K.flowItem(b, 'c1').criterion], [false, '建服务元信息硬约定（P1-M）：确认平台写入方式']);
  assert.equal(K.flowItem(b, 'c2').gap, '等 「建服务元信息硬约定」 先定');
});

test('页面：脉络默认前沿（做完小点轨 + 全景 › + 前沿卡片 + 接下来 + 再往后），一键切全景（‹ 回到前沿），只记页面状态；两种共用抽屉和悬停主线', () => {
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  assert.match(flow, /export const FrontierView: React\.FC/u);
  assert.match(flow, /export const CompactMap: React\.FC/u);
  assert.match(flow, /const \[pan, setPan\] = useState<boolean>\(false\);/u);
  assert.match(flow, /pan \? <CompactMap \{\.\.\.props\} onBack=\{\(\) => setPan\(false\)\} \/> : <FrontierView \{\.\.\.props\} onPan=\{\(\) => setPan\(true\)\} \/>/u);
  for (const w of ['<StateIcon k="done" size={12} /> 做完 {done.length}/{b.ctx.items.size}', '>全部依赖 ›</button>', '当前重点 · {front.length} 项', '↓ 接下来', '后续 {fr.later.length} 项', '‹ 返回重点', '完成标准：']) assert.ok(flow.includes(w), w);
  assert.equal((flow.match(/useChain\(b, picked\)/gu) || []).length, 2);
  assert.doesNotMatch(flow, /useNavigate|searchParams|location\.search/u);  // 全景不进地址
  assert.doesNotMatch(flow, /第 \$\{l\.depth \+ 1\} 步|flowMap\(/u);       // 不再有「第 N 步」独占行
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  for (const v of ['#', 'rgb(']) assert.ok(!css.includes(v), `简报与脉络样式只用主题变量：${v}`);
});

test('脉络全部依赖连通子图与 ALAP 靠右阶段列（真实 17 条拓扑）：活跃子图前置、6 条已完成独立子图归入历史折叠、5 条直接前置贴紧终审不跨列', () => {
  const b = shaped([
    // 6 条已完成历史独立子图
    it('c1', [], { state: 'done' }),
    it('c2', [], { state: 'done' }),
    it('c3', [], { state: 'done' }),
    it('c4', ['c1', 'c2', 'c3'], { state: 'done' }),
    it('c5', ['c1'], { state: 'done' }),
    it('c6', ['c2', 'c3', 'c4'], { state: 'done' }),
    // 8 条活跃依赖子图（主链 c9->c13->c14->c7 + 4 条直接汇入 c7，含 3 条已满足前置与 1 条未完成前置）
    it('c9', [], { state: 'done' }),
    it('c12', [], { state: 'done' }),
    it('c13', ['c9']),
    it('c14', ['c13']),
    it('c15', [], { state: 'done' }),
    it('c16', [], { state: 'done' }),
    it('c17', []),
    it('c7', ['c12', 'c13', 'c14', 'c15', 'c16', 'c17']),
    // 3 条无先后已完成项
    it('c8', [], { state: 'done' }),
    it('c10', [], { state: 'done' }),
    it('c11', [], { state: 'done' }),
  ]);
  const fg = K.flowComponents(b);
  assert.equal(fg.active.length, 1);
  assert.equal(fg.done.length, 1);
  assert.equal(fg.doneItemCount, 6);
  assert.deepEqual(fg.looseActive, []);
  assert.deepEqual(fg.looseDone, ['c8', 'c10', 'c11']);
  // 活跃子图按 ALAP 分 4 列：c9 | c13 | [未完成 c14/c17 在前，已满足 c12/c15/c16 在后] | c7
  const cols = fg.active[0].columns;
  assert.equal(cols.length, 4);
  assert.deepEqual(cols[0], ['c9']);
  assert.deepEqual(cols[1], ['c13']);
  assert.deepEqual(cols[2].slice(0, 2), ['c14', 'c17']);
  assert.deepEqual(cols[2].slice(2).sort(), ['c12', 'c15', 'c16']);
  assert.deepEqual(cols[3], ['c7']);
  // 活跃子图全部边跨度均为 1（零跨列飞线）
  const colOf = new Map();
  cols.forEach((col, i) => col.forEach((id) => colOf.set(id, i)));
  for (const e of fg.active[0].edges) {
    assert.equal(colOf.get(e.to) - colOf.get(e.from), 1, `边 ${e.from}->${e.to} 不应跨列`);
  }
});

/* ---------- 手机端重构第 3 批：简报的手机样子 ---------- */
test('手机脉络按状态分组：等你、卡住、在做、待核对、可开始、等待前置、做完、不做了；空的组不出现，做完的最近做完在上', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done')];
  const b = shaped([
    it('c1', [], { state: 'blocked' }), it('c2', [], { waiting_on: 'owner', gap: '等主人定' }), it('c3', [], { topic: 'k1' }),
    it('c5', [], { topic: 'k2' }), it('c6'), it('c7', [], { state: 'done', done_at: NOW - 900 }), it('c8', [], { state: 'done', done_at: NOW - 100 }),
  ], [], ts);
  const g = O.flowGroups(b);
  assert.deepEqual(g.map((x) => x.state), ['wait', 'stop', 'run', 'check', 'ready', 'done']);
  assert.deepEqual(g.find((x) => x.state === 'done').ids, ['c8', 'c7'], '最近做完的在上');
  assert.equal(g.reduce((n, x) => n + x.ids.length, 0), 7, '每个条目只在一组里');
});

test('手机简报页：触控热区 44px、窄屏直达资源轨、脉络不画小圆点、不靠悬停，上下游是底部面板', () => {
  const page = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.match(page, /data-testid="brief-jump-resources"/u);
  assert.match(page, /data-testid="brief-resources-rail"/u);
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  const phone = flow.slice(flow.indexOf('export const PhoneFlow'), flow.indexOf('/* ---- 上下游抽屉 ---- */'));
  assert.ok(phone.length > 200);
  assert.doesNotMatch(phone, /fd-dot|onMouseEnter|hoverOf/u);
  assert.match(phone, /className="pf-it" onClick=\{\(\) => onPick\(\{ item: id \}\)\}/u);
  assert.match(flow, /<Sheet open onClose=\{onClose\} title=\{title\} className="bf-sheet">/u);
  const css = readFileSync(join(CV, 'm', 'project-brief.css'), 'utf8');
  assert.match(css, /\.cv\.m \.pf-it\{[^}]*min-height:48px/u, '脉络每行至少 48px');
  assert.match(css, /\.cv\.m \.pf-gh\{[^}]*min-height:48px/u);
  assert.match(css, /\.cv\.m \.bo-trow\{[^}]*min-height:48px/u, '手机话题轨每行至少 48px');
  assert.match(css, /\.cv\.m \.bo-search input\{[^}]*font-size:var\(--fs-input\)/u, '手机搜索框 16px 防缩放');
});

test('大专项搜索超过 50 条不静默截断：显式标出剩余匹配数，支持分批再显示与一键展开全部', () => {
  const big140 = [
    ...Array.from({ length: 130 }, (_, i) =>
      topic(`m${i}`, 1000 + i, i < 8 ? 'result' : 'done', {
        title: `压测任务 #${i + 1}`,
        board: i < 8 ? 'result' : '',
        unseen: i < 8,
        updated_at: NOW - i * 60,
      }),
    ),
    ...Array.from({ length: 10 }, (_, i) =>
      topic(`o${i}`, 2000 + i, 'done', {
        title: `归档项 #${i + 1}`,
        updated_at: NOW - 10000 - i * 60,
      }),
    ),
  ];

  const page1 = O.selectBriefTopics(big140, { now: NOW, live: true, query: '压测' });
  assert.equal(page1.filtered.length, 130);
  assert.equal(page1.shown.length, O.BRIEF_TOPIC_PAGE);
  assert.equal(page1.restCount, 80);
  assert.equal(page1.hasMoreInPage, true);

  const rail1 = O.briefTopicRailState(page1, { query: '压测', expanded: false });
  assert.equal(rail1.listExpanded, true, '搜索大结果列表进入限高滚动展开态');
  assert.equal(rail1.searchTruncatedNote, '还有 80 条匹配未展示');
  assert.equal(rail1.canLoadMore, true, '余量超过一页时提供再显示一批');
  assert.equal(rail1.canShowAllMatches, true, '提供一键展开全部匹配');
  assert.equal(rail1.showFooter, true);

  // 分批加载第二页后余 30 条（<= 50），只保留展开全部，不重复画两个同效果按钮
  const page2 = O.selectBriefTopics(big140, { now: NOW, live: true, query: '压测', pageLimit: 100 });
  assert.equal(page2.shown.length, 100);
  assert.equal(page2.restCount, 30);
  const rail2 = O.briefTopicRailState(page2, { query: '压测', expanded: false });
  assert.equal(rail2.searchTruncatedNote, '还有 30 条匹配未展示');
  assert.equal(rail2.canLoadMore, false);
  assert.equal(rail2.canShowAllMatches, true);
  assert.equal(rail2.showFooter, true);

  // 一键展开全部（pageLimit = Infinity）后全部 130 条展示，截断提示消失
  const full = O.selectBriefTopics(big140, { now: NOW, live: true, query: '压测', pageLimit: Number.POSITIVE_INFINITY });
  assert.equal(full.shown.length, 130);
  assert.equal(full.restCount, 0);
  assert.equal(full.hasMoreInPage, false);
  const railFull = O.briefTopicRailState(full, { query: '压测', expanded: false });
  assert.equal(railFull.searchTruncatedNote, '');
  assert.equal(railFull.canShowAllMatches, false);
  assert.equal(railFull.showFooter, false);

  // 精确命中 <= 50 条时不画多余截断提示
  const exact = O.selectBriefTopics(big140, { now: NOW, live: true, query: 't1005' });
  assert.equal(exact.shown.length, 1);
  const railExact = O.briefTopicRailState(exact, { query: 't1005', expanded: false });
  assert.equal(railExact.searchTruncatedNote, '');
  assert.equal(railExact.showFooter, false);
});

test('小专项点「去话题轨看」进入筛选态不再锁死：露出筛选条与重置入口，切回全部后恢复清爽默认态', () => {
  const small10 = [
    topic('u1', 1, 'result', { board: 'result', unseen: true, updated_at: NOW - 60 }),
    topic('u2', 2, 'result', { board: 'result', unseen: true, updated_at: NOW - 120 }),
    ...Array.from({ length: 8 }, (_, i) => topic(`d${i}`, 10 + i, 'done', { updated_at: NOW - 300 - i * 60 })),
  ];

  // 默认态：小专项全露 10 条，不堆砌搜索框与筛选胶囊
  const initSel = O.selectBriefTopics(small10, { now: NOW, live: true });
  assert.equal(initSel.isSmall, true);
  assert.equal(initSel.defaultFilter, 'all');
  assert.equal(initSel.activeFilter, 'all');
  assert.equal(initSel.shown.length, 10);
  const initRail = O.briefTopicRailState(initSel, { query: '', expanded: false });
  assert.equal(initRail.filterOverridden, false);
  assert.equal(initRail.showFilters, false);
  assert.equal(initRail.showSearch, false);
  assert.equal(initRail.showFooter, false);

  // 点「去话题轨看」设为 active 筛选：处于非默认筛选态，必须露出筛选条与重置全部出口
  const inspectedSel = O.selectBriefTopics(small10, { now: NOW, live: true, filter: 'active', expanded: true });
  assert.equal(inspectedSel.shown.length, 2);
  assert.equal(inspectedSel.activeFilter, 'active');
  const inspectedRail = O.briefTopicRailState(inspectedSel, { query: '', expanded: true });
  assert.equal(inspectedRail.filterOverridden, true);
  assert.equal(inspectedRail.showFilters, true, '小专项处于非默认筛选态时必须露出可清除的筛选条');
  assert.equal(inspectedRail.canShowAllTopics, true, '小专项筛选收窄后底部提供查看全部出口');
  assert.equal(inspectedRail.showFooter, true);

  // 即使未读全被标已读、过滤结果为 0 条，依然保留筛选条与重置入口
  const allRead = small10.map((t) => ({ ...t, tone: 'done', board: '', unseen: false }));
  const emptyFiltered = O.selectBriefTopics(allRead, { now: NOW, live: true, filter: 'active', expanded: true });
  assert.equal(emptyFiltered.shown.length, 0);
  const emptyRail = O.briefTopicRailState(emptyFiltered, { query: '', expanded: true });
  assert.equal(emptyRail.filterOverridden, true);
  assert.equal(emptyRail.showFilters, true);
  assert.equal(emptyRail.canShowAllTopics, true);

  // 切回全部后恢复默认态
  const resetSel = O.selectBriefTopics(small10, { now: NOW, live: true, filter: undefined });
  const resetRail = O.briefTopicRailState(resetSel, { query: '', expanded: false });
  assert.equal(resetSel.shown.length, 10);
  assert.equal(resetRail.filterOverridden, false);
  assert.equal(resetRail.showFilters, false);
  assert.equal(resetRail.showFooter, false);

  // 小专项若残留搜索词，仍保留搜索框以便清空
  const residualSearch = O.selectBriefTopics(small10, { now: NOW, live: true, query: '话题' });
  assert.equal(O.briefTopicRailState(residualSearch, { query: '话题', expanded: false }).showSearch, true);
});

test('简报目标两行展开按钮按实测溢出决定：不靠 72 字硬阈值，无背景用「展开全文 / 收起全文」且展开后不丢收起按钮', () => {
  // 窄栏 52 字溢出两行、无背景 -> 露出「展开全文」
  assert.deepEqual(O.briefGoalToggle({ hasBg: false, goalOverflow: true, open: false }), { show: true, label: '展开全文' });
  // 展开后去掉 clamp，实测不再溢出但仍保持「收起全文」，不把用户锁死在展开态
  assert.deepEqual(O.briefGoalToggle({ hasBg: false, goalOverflow: false, open: true }), { show: true, label: '收起全文' });
  // 宽屏 80 字放得下、无背景 -> 不画无用按钮
  assert.deepEqual(O.briefGoalToggle({ hasBg: false, goalOverflow: false, open: false }), { show: false, label: '' });
  // 有背景说明时始终画「展开背景 / 收起背景」
  assert.deepEqual(O.briefGoalToggle({ hasBg: true, goalOverflow: false, open: false }), { show: true, label: '展开背景' });
  assert.deepEqual(O.briefGoalToggle({ hasBg: true, goalOverflow: true, open: true }), { show: true, label: '收起背景' });

  const page = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.doesNotMatch(page, /goalText\.length\s*>\s*72/u, '不得再依赖 72 字硬阈值判断目标截断');
  assert.match(page, /ResizeObserver/u, '目标截断须用 ResizeObserver 实测溢出');
  assert.match(page, /briefGoalToggle\(/u);
  assert.match(page, /briefTopicRailState\(/u);
});

test('简报右栏粘性定位样式 AST 校验：全量进 @layer、.bo-grid 拉伸铺满、.bo-rail-in 容器限高内滚且零祖先裁切', () => {
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  assert.deepEqual(unlayeredRules(css), [], 'briefone.css 所有规则必须位于 @layer 内');
  const root = postcss.parse(css);
  const declsOf = (containerNode, selector) => {
    const out = new Map();
    containerNode.walkRules((rule) => {
      if (rule.selector.split(',').map((s) => s.trim()).includes(selector)) {
        rule.walkDecls((d) => out.set(d.prop, d.value.trim()));
      }
    });
    return out;
  };

  // .bo-page 使用 container-type: size，保证 100cqh 取到的是滚动容器本身高度而非外层视口
  const pageDecls = declsOf(root, '.cv .bo-page');
  assert.equal(pageDecls.get('container-name'), 'brief');
  assert.equal(pageDecls.get('container-type'), 'size');

  // 宽屏 @container brief (min-width: 920px) 内部校验
  let wideAt = null;
  root.walkAtRules('container', (at) => {
    if (/brief\s*\(min-width:\s*920px\)/u.test(at.params)) wideAt = at;
  });
  assert.ok(wideAt, '缺少 @container brief (min-width: 920px)');

  const wideGrid = declsOf(wideAt, '.cv .bo-grid');
  assert.notEqual(wideGrid.get('align-items'), 'start', 'align-items:start 会把 .bo-rail 压成内容高度导致 .bo-rail-in 粘性失效');
  assert.equal(wideGrid.get('align-items'), 'stretch');

  const wideRail = declsOf(wideAt, '.cv .bo-rail');
  assert.notEqual(wideRail.get('overflow'), 'hidden');
  assert.notEqual(wideRail.get('overflow-y'), 'hidden');

  const wideRailIn = declsOf(wideAt, '.cv .bo-rail-in');
  assert.equal(wideRailIn.get('position'), 'sticky');
  assert.ok(wideRailIn.get('top'), '.bo-rail-in 需声明 sticky top');
  assert.match(wideRailIn.get('max-height') || '', /cqh/u, '.bo-rail-in 需按容器高度 cqh 限高，适配分屏矮窗');
  assert.equal(wideRailIn.get('overflow-y'), 'auto');
});
