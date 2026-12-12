// 交付进度步进条、五种前后端版本对齐提示卡与话题底部交付胶囊（v92 pipeline 前端）。
// 覆盖维护者五段 / 同事机三段、五种对齐态 + unknown + 缺省降级、话题提交与分支匹配、轮询节奏与样式/接线防回退。
// 跑：npm run test:delivery-pipeline
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as P from '../client/src/cv/deliveryPipeline.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const read = (name) => readFileSync(join(CV, name), 'utf8');
const NOW = 1_797_015_000;

const maintainerPipeline = (over = {}) => ({
  v: 1,
  role: 'maintainer',
  live: { core: '8038f7fa1780', ext: '19403d2aabcd', release: '8038f7fa-19403d2a' },
  stages: [
    {
      key: 'land',
      label: '合入排队',
      state: 'doing',
      detail: '整批测试中（batch gates），另有 1 份排队',
      batch: ['topic-T2060-152e339b', 'topic-T2058-58916729'],
    },
    {
      key: 'test',
      label: '自动测试',
      state: 'doing',
      detail: '带扩展核心测试，后面还有 1 批排队',
      scope: '按改动选测',
      scope_why: 'bb793fa9 以来的核心改动',
      skipped: [{ what: '真实模型冒烟', why: '这一批没动 Harness，CLI 版本也没变' }],
      skipped_more: 1,
      core: '9a0011223344',
      steps: [
        { key: 'target', label: '取目标提交', state: 'done', detail: '核心 9a001122' },
        { key: 'test-full', label: '带扩展核心测试', state: 'doing', detail: '按改动选测' },
        { key: 'smoke', label: '真实模型冒烟', state: 'skipped', detail: '未改 Harness' },
      ],
    },
    { key: 'bridge', label: '本机 Bridge', state: 'done', detail: '现网 8038f7fa-19403d2a', release: '8038f7fa-19403d2a' },
    { key: 'web', label: '网页发布', state: 'doing', detail: '安装器在更新网页' },
    {
      key: 'soak',
      label: 'stable 观察',
      state: 'doing',
      since: NOW - 3600,
      ends_at: NOW + 3600,
      hours: 2,
      detail: '现网要连续跑满 2 小时',
    },
  ],
  align: {
    state: 'publishing',
    label: '发布中',
    detail: '安装器在更新网页',
    bridge: '8038f7fa1780',
    web: 'bb793fa92688',
  },
  queue: [
    { commit: 'aa11bb22cc33', batch: 'topic-T2061-aaaa1111,topic-T2062-bbbb2222', at: '2026-12-12T02:10:00+08:00' },
  ],
  queue_more: 2,
  landed: [
    { name: 'topic-T1990-9ff75343', handed: '8c07a47a1dd3', commit: '37392aa0afbf', state: 'merged', stage: 'live', words: '本机与网页已生效' },
    { name: 'topic-T1991-0be201a3', handed: '4afc1986badd', commit: 'aab5b3bd1810', state: 'merged', stage: 'live', words: '本机与网页已生效' },
    { name: 'topic-T1997-5fbec796', handed: '82f12c4ec38e', commit: 'be613a683140', state: 'merged', stage: 'live', words: '本机与网页已生效' },
    { name: 'topic-T2045-5443e6bc', handed: 'eeef16f6c7bb', commit: '389d0dff86b6', state: 'merged', stage: 'bridge_live', words: '本机 Bridge 已生效，网页发布中' },
    { name: 'topic-T2049-145b70c7', handed: '112233445566', commit: '9a0011223344', state: 'merged', stage: 'releasing', words: '自动上线中：带扩展核心测试' },
    { name: 'topic-T2050-fe6a1f03', handed: 'abcdef123456', commit: 'fedcba654321', state: 'merged', stage: 'queued_release', words: '已合入，排队等自动上线' },
  ],
  landed_more: 4,
  ...over,
});

const memberPipeline = (over = {}) => ({
  v: 1,
  role: 'member',
  live: { core: '8038f7fa1780', ext: '19403d2aabcd', release: '8038f7fa-19403d2a' },
  stages: [
    { key: 'ready', label: '版本就绪', state: 'waiting', detail: '有新版本 v0.4.0' },
    { key: 'bridge', label: '本机 Bridge', state: 'done', detail: '现网 8038f7fa-19403d2a', release: '8038f7fa-19403d2a' },
    { key: 'web', label: '网页发布', state: 'done', detail: 'Bridge 和网页是同一版' },
  ],
  align: {
    state: 'aligned',
    label: '已对齐',
    detail: 'Bridge 和网页是同一版',
    bridge: '8038f7fa1780',
    web: '8038f7fa1780',
  },
  ...over,
});

test('步进条视图模型：按角色区分维护者五段与同事机三段，实时计算 stable 观察进度并兼容缺省与未知态', () => {
  assert.equal(P.buildPipelineStepper(undefined, NOW), null);
  assert.equal(P.buildPipelineStepper({ v: 1, role: 'maintainer', live: { core: '', ext: '', release: '' }, stages: [], align: null }, NOW), null);

  const m = P.buildPipelineStepper(maintainerPipeline(), NOW);
  assert.ok(m);
  assert.equal(m.role, 'maintainer');
  assert.equal(m.roleLabel, '自动上线');
  assert.equal(m.liveShort, '8038f7fa');
  assert.deepEqual(m.stages.map((s) => s.key), ['land', 'test', 'bridge', 'web', 'soak']);
  assert.equal(m.stages[0].statusBadge, 'running');
  assert.equal(m.stages[0].stateWord, '在做');
  assert.deepEqual(m.stages[0].batch, ['topic-T2060-152e339b', 'topic-T2058-58916729']);
  assert.equal(m.stages[1].steps.length, 3);
  assert.equal(m.stages[1].scope, '按改动选测');
  assert.equal(m.stages[1].skipped.length, 1);
  assert.equal(m.stages[1].skippedMore, 1);
  assert.equal(m.stages[4].soak?.percent, 50);
  assert.equal(m.stages[4].soak?.ready, false);
  assert.match(m.stages[4].soak?.summary ?? '', /1 小时/u);

  // stable 观察跑满时显示已达标
  const soaked = P.buildPipelineStepper(maintainerPipeline(), NOW + 7200);
  assert.equal(soaked.stages[4].soak?.percent, 100);
  assert.equal(soaked.stages[4].soak?.ready, true);

  // 同事机三段
  const mem = P.buildPipelineStepper(memberPipeline(), NOW);
  assert.ok(mem);
  assert.equal(mem.role, 'member');
  assert.equal(mem.roleLabel, '本机升级');
  assert.deepEqual(mem.stages.map((s) => s.key), ['ready', 'bridge', 'web']);
  assert.equal(mem.stages[0].statusBadge, 'waiting');
  assert.equal(mem.stages[0].stateWord, '排队');

  // 未知阶段状态平滑降级为中性空闲，不抛错、不露术语禁词
  const weird = P.buildPipelineStepper(memberPipeline({
    stages: [{ key: 'future', label: '新阶段', state: 'mystery_state', detail: '' }],
  }), NOW);
  assert.equal(weird.stages[0].statusBadge, 'idle');
  assert.equal(weird.stages[0].stateWord, '空闲');
});

test('前后端版本对齐提示卡：完整覆盖五种状态 + unknown 降级 + 未知枚举兜底 + 安全校验审批链接', () => {
  assert.equal(P.buildAlignCard(null), null);
  assert.equal(P.buildAlignCard(undefined), null);

  const aligned = P.buildAlignCard({ state: 'aligned', label: '已对齐', detail: 'Bridge 和网页是同一版', bridge: '8038f7fa1780', web: '8038f7fa1780' });
  assert.equal(aligned.state, 'aligned');
  assert.equal(aligned.tone, 'ok');
  assert.equal(aligned.statusBadge, 'done');
  assert.equal(aligned.canRefresh, false);
  assert.equal(aligned.bridgeShort, '8038f7fa');
  assert.equal(aligned.webShort, '8038f7fa');

  const pub = P.buildAlignCard({ state: 'publishing', label: '发布中', detail: '安装器在更新网页', bridge: '8038f7fa1780', web: 'bb793fa92688' });
  assert.equal(pub.tone, 'brand');
  assert.equal(pub.statusBadge, 'running');
  assert.equal(pub.canRefresh, false);

  const appr = P.buildAlignCard({
    state: 'approval',
    label: '发布待审批',
    detail: '网页发布在等审批，批了网页就是新版',
    bridge: '8038f7fa1780',
    web: 'bb793fa92688',
    approval_url: 'https://example.internal/approve/123',
  });
  assert.equal(appr.tone, 'warn');
  assert.equal(appr.statusBadge, 'waiting');
  assert.equal(appr.approvalUrl, 'https://example.internal/approve/123');

  // 非 https 链接必须过滤
  const badUrl = P.buildAlignCard({
    state: 'approval',
    label: '发布待审批',
    detail: '等审批',
    bridge: '8038f7fa1780',
    web: 'bb793fa92688',
    approval_url: 'javascript:alert(1)',
  });
  assert.equal(badUrl.approvalUrl, '');

  const behind = P.buildAlignCard({ state: 'web_behind', label: '网页滞后', detail: 'Bridge 已是新版，网页还是旧的', bridge: '8038f7fa1780', web: 'bb793fa92688' });
  assert.equal(behind.tone, 'err');
  assert.equal(behind.statusBadge, 'failed');
  assert.equal(behind.canCheck, true);

  const stale = P.buildAlignCard({
    state: 'stale_tabs',
    label: '需刷新旧标签页',
    detail: '还有没刷新的旧网页在用（2 个旧版本），刷新或关掉重开',
    bridge: '8038f7fa1780',
    web: '8038f7fa1780',
    stale_tabs: 2,
  });
  assert.equal(stale.tone, 'warn');
  assert.equal(stale.canRefresh, true);
  assert.equal(stale.staleTabs, 2);

  const unk = P.buildAlignCard({ state: 'unknown', label: '还不知道网页是哪一版', detail: '网页服务端还没报它是哪一版', bridge: '8038f7fa1780', web: '' });
  assert.equal(unk.tone, 'neutral');
  assert.equal(unk.statusBadge, 'idle');
  assert.equal(unk.canRefresh, true);

  const future = P.buildAlignCard({ state: 'future_mode', label: '自定义状态', detail: '说明', bridge: '8038f7fa', web: '' });
  assert.equal(future.tone, 'neutral');
  assert.equal(future.badgeLabel, '自定义状态');
});

test('队列与最近合入批次：倒序置顶展示在途批次，不吞待处理项，正确提取 T 号并保留截断提示', () => {
  const pipe = maintainerPipeline();
  const q = P.buildQueueList(pipe);
  assert.equal(q.items.length, 1);
  assert.equal(q.items[0].commitShort, 'aa11bb22');
  assert.deepEqual(q.items[0].branches, ['topic-T2061-aaaa1111', 'topic-T2062-bbbb2222']);
  assert.equal(q.more, 2);

  const landed = P.buildLandedList(pipe, 4);
  // 最新合入在前，且在途项全部留在 primary（不因默认折叠上限被吞）
  assert.equal(landed.primary.length, 4);
  assert.equal(landed.primary[0].name, 'topic-T2050-fe6a1f03');
  assert.equal(landed.primary[0].topicNumber, 2050);
  assert.equal(landed.primary[0].commitShort, 'fedcba65');
  assert.equal(landed.primary[0].tone, 'warn');
  assert.equal(landed.primary[1].name, 'topic-T2049-145b70c7');
  assert.equal(landed.primary[1].tone, 'brand');
  assert.equal(landed.primary[2].name, 'topic-T2045-5443e6bc');
  assert.equal(landed.primary[2].tone, 'brand');
  assert.equal(landed.rest.length, 2);
  assert.equal(landed.more, 4);

  // 如果在途项超过默认折叠上限，全部在途项都进 primary，绝不被吞
  const manyInFlight = P.buildLandedList({
    ...pipe,
    landed: Array.from({ length: 7 }, (_, i) => ({
      name: `topic-T210${i}-aaaaaaaa`,
      handed: `1111111${i}aaaa`,
      commit: `2222222${i}bbbb`,
      state: 'merged',
      stage: 'releasing',
      words: '自动上线中',
    })),
  }, 5);
  assert.equal(manyInFlight.primary.length, 7);
  assert.equal(manyInFlight.rest.length, 0);
});

test('话题交付胶囊匹配：覆盖合入测试、排队上线、自动上线测试、发布网页、待审批、滞后、停住、已生效与无匹配', () => {
  const pipe = maintainerPipeline();

  // 1. 正在 land.py 整批测试中（通过分支名匹配，尚未写入 delivery.commit 也能提示）
  const landing = P.resolveTopicDelivery({
    topic: { key: '152e339b9a4c69a4', number: 2060 },
    turns: [],
    pipeline: pipe,
  });
  assert.ok(landing);
  assert.equal(landing.kind, 'landing');
  assert.equal(landing.lamp, 'pulse-brand');
  assert.equal(landing.to, '/settings/upgrade');
  assert.match(landing.queueText, /同批 2 份/u);

  // 2. 通过短/长 commit SHA 匹配 landed 里的自动上线测试阶段（最新轮优先）
  const releasing = P.resolveTopicDelivery({
    topic: { key: '145b70c7aaaa', number: 2049 },
    turns: [
      { key: 't1', delivery: { commit: 'be613a68' } },
      { key: 't2', delivery: { commit: '9a0011223344556677889900' } },
    ],
    pipeline: pipe,
  });
  assert.ok(releasing);
  assert.equal(releasing.kind, 'releasing');
  assert.equal(releasing.lamp, 'pulse-brand');
  assert.equal(releasing.commit, '9a001122');

  // 3. 通过 handed 提交号匹配 landed 里的网页发布中阶段
  const pubWeb = P.resolveTopicDelivery({
    topic: { key: '5443e6bc1111', number: 2045 },
    turns: [{ key: 't1', delivery: { commit: 'eeef16f6' } }],
    pipeline: pipe,
  });
  assert.ok(pubWeb);
  assert.equal(pubWeb.kind, 'publishing_web');
  assert.equal(pubWeb.lamp, 'pulse-brand');
  assert.match(pubWeb.detail, /网页发布中/u);

  // 4. 排队等自动上线（带队列位置或队列数）
  const queued = P.resolveTopicDelivery({
    topic: { key: 'fe6a1f031111', number: 2050 },
    turns: [{ key: 't1', delivery: { commit: 'fedcba654321' } }],
    pipeline: pipe,
  });
  assert.ok(queued);
  assert.equal(queued.kind, 'queued_release');
  assert.equal(queued.lamp, 'pulse-warn');

  // 5. 仅在 pipeline.queue 里排队（还没进入 landed 或已被截出）
  const inQueueOnly = P.resolveTopicDelivery({
    topic: { key: 'aaaa11112222', number: 2061 },
    turns: [{ key: 't1', delivery: { commit: 'aa11bb22' } }],
    pipeline: pipe,
  });
  assert.ok(inQueueOnly);
  assert.equal(inQueueOnly.kind, 'queued_release');
  assert.equal(inQueueOnly.queueText, '第 1/1 批');

  // 6. 已生效（稳态绿灯，不闪烁）
  const live = P.resolveTopicDelivery({
    topic: { key: '5fbec7961111', number: 1997 },
    turns: [{ key: 't1', delivery: { commit: 'be613a6' } }],
    pipeline: pipe,
  });
  assert.ok(live);
  assert.equal(live.kind, 'live');
  assert.equal(live.lamp, 'steady-ok');
  assert.equal(live.label, '本机与网页已生效');

  // 7. 已生效但有旧标签页时带刷新提醒标记
  const liveStale = P.resolveTopicDelivery({
    topic: { key: '5fbec7961111', number: 1997 },
    turns: [{ key: 't1', delivery: { commit: 'be613a6' } }],
    pipeline: maintainerPipeline({
      align: { state: 'stale_tabs', label: '需刷新旧标签页', detail: '还有旧网页', bridge: '8038f7fa1780', web: '8038f7fa1780', stale_tabs: 1 },
    }),
  });
  assert.equal(liveStale?.staleTabs, true);

  // 8. 边界防误匹配：T20 不得误匹配 topic-T2050-fe6a1f03，T2060 换了 key 也不得误匹配
  assert.equal(P.resolveTopicDelivery({
    topic: { key: '999999990000', number: 20 },
    turns: [],
    pipeline: pipe,
  }), null);
  assert.equal(P.resolveTopicDelivery({
    topic: { key: 'deadbeef0000', number: 2060 },
    turns: [],
    pipeline: pipe,
  }), null);

  // 9. 同事机（无 landed 字段）：通过 live.core 命中本机已生效
  const memberLive = P.resolveTopicDelivery({
    topic: { key: 'abcdef123456', number: 3001 },
    turns: [{ key: 't1', delivery: { commit: '8038f7fa' } }],
    pipeline: memberPipeline(),
  });
  assert.ok(memberLive);
  assert.equal(memberLive.kind, 'live');
  assert.equal(memberLive.lamp, 'steady-ok');

  // 10. 无 pipeline 时返回 null
  assert.equal(P.resolveTopicDelivery({
    topic: { key: '5fbec7961111', number: 1997 },
    turns: [{ key: 't1', delivery: { commit: 'be613a6' } }],
    pipeline: undefined,
  }), null);
});

test('轮询提速判定：有在途交付阶段时 5 秒轮询，只有 2 小时 stable 观察或全空闲时保持 60 秒', () => {
  assert.equal(P.pipelineNeedsFastPoll(undefined), false);
  assert.equal(P.pipelineNeedsFastPoll(maintainerPipeline()), true);
  // 只有 soak 在做、其余全 done 且 aligned 且无排队/无在途 landed：不必 5 秒高频轮询
  const onlySoak = maintainerPipeline({
    stages: [
      { key: 'land', label: '合入排队', state: 'done', detail: '' },
      { key: 'test', label: '自动测试', state: 'done', detail: '上一轮通过' },
      { key: 'bridge', label: '本机 Bridge', state: 'done', detail: '现网 8038f7fa' },
      { key: 'web', label: '网页发布', state: 'done', detail: '已对齐' },
      { key: 'soak', label: 'stable 观察', state: 'doing', since: NOW - 600, ends_at: NOW + 6600, hours: 2, detail: '跑满 2 小时' },
    ],
    align: { state: 'aligned', label: '已对齐', detail: 'Bridge 和网页是同一版', bridge: '8038f7fa1780', web: '8038f7fa1780' },
    queue: [],
    landed: [{ name: 'topic-T1997-5fbec796', handed: '82f12c4ec38e', commit: 'be613a683140', state: 'merged', stage: 'live', words: '本机与网页已生效' }],
  });
  assert.equal(P.pipelineNeedsFastPoll(onlySoak), false);
});

test('页面与样式接线：使用 Base UI 原语、单源令牌与减弱动效降级，挂载在话题页底部区域', () => {
  const upgradeTsx = read('Upgrade.tsx');
  assert.match(upgradeTsx, /StatusBadge/u);
  assert.match(upgradeTsx, /Collapsible/u);
  assert.match(upgradeTsx, /upgrade-pipeline/u);
  assert.match(upgradeTsx, /upgrade-align-card/u);
  assert.match(upgradeTsx, /window\.location\.reload/u);

  const topicPage = read('TopicPage.tsx');
  assert.match(topicPage, /TopicDeliveryCapsule/u);

  const capsule = read('TopicDeliveryCapsule.tsx');
  assert.match(capsule, /topic-delivery-capsule/u);
  assert.match(capsule, /to=\{match\.to\}/u);
  assert.match(capsule, /canDo\(webOps, 'upgrade'\)/u);
  const logic = read('deliveryPipeline.ts');
  assert.match(logic, /\/settings\/upgrade/u);

  for (const cssName of ['upgrade.css', 'topic-delivery-capsule.css']) {
    const css = read(cssName);
    assert.match(css, /@layer ui/u, `${cssName} 必须声明 @layer ui`);
    assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, `${cssName} 不得写裸十六进制色值`);
  }
  const capsuleCss = read('topic-delivery-capsule.css');
  assert.match(capsuleCss, /prefers-reduced-motion/u);
});
