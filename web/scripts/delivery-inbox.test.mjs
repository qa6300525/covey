// 结果收件箱三层分层与交付阶段选择器单测：selectDeliveryState、partitionResultTopics、sliceBoardResults、看板与右栏接线守卫。
// 跑：npm run test:delivery-inbox
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  partitionResultTopics,
  selectDeliveryState,
  selectTopicDelivery,
  sliceBoardResults,
} from '../client/src/cv/topicSelectors.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(WEB, rel), 'utf8');

test('selectDeliveryState：覆盖 live / claimed / shipping 各阶段 / held / committed / doc / 缺省降级与色阶守卫', () => {
  // 1. 本机实测已生效（绿）
  const live = selectDeliveryState({
    layer: 'live',
    label: '已生效可用',
    kind: 'code',
    stage: 'live',
    phase: '已生效',
    detail: '本机现网已含本次改动',
    measured: true,
    commits: ['abcdef123456'],
  });
  assert.equal(live.layer, 'live');
  assert.equal(live.isLive, true);
  assert.equal(live.isShipping, false);
  assert.equal(live.phase, '已生效');
  assert.equal(live.phaseTone, 'ok');
  assert.equal(live.held, false);
  assert.equal(live.measured, true);
  assert.match(live.tip, /已生效/u);
  assert.match(live.tip, /本机实测/u);
  assert.match(live.tip, /abcdef1/u);

  // 2. 话题自述已部署（非本机实测，绿 + measured=false + 提示标明按话题自述）
  const claimed = selectDeliveryState({
    layer: 'live',
    label: '已生效可用',
    kind: 'code',
    stage: 'claimed',
    phase: '已部署',
    detail: '按话题交付记录（远端环境）',
    measured: false,
    commits: ['123456789abc'],
    commits_more: 2,
  });
  assert.equal(claimed.isLive, true);
  assert.equal(claimed.phaseTone, 'ok');
  assert.equal(claimed.measured, false);
  assert.match(claimed.tip, /按话题自述，非本机实测/u);
  assert.match(claimed.tip, /等 3 个/u);

  // 3. 在途发布阶段（蓝，不用橙色）
  for (const [stage, phase] of [
    ['releasing', '自动测试中'],
    ['queued_release', '排队自动上线'],
    ['bridge_live', '网页待审批'],
    ['landed', '已合主干等待上线'],
    ['landing', '正在合入主干'],
    ['queued_land', '排队合入主干'],
    ['unlanded', '已提交还没合入'],
  ]) {
    const dv = selectDeliveryState({
      layer: 'shipping',
      label: '排队上线中',
      kind: 'code',
      stage,
      phase,
      measured: true,
    });
    assert.equal(dv.isShipping, true, stage);
    assert.equal(dv.isLive, false, stage);
    assert.equal(dv.phaseTone, 'brand', `${stage} 应为蓝色 brand`);
    assert.equal(dv.held, false, stage);
  }

  // 4. held=true 暂停状态（红警示色）
  const held = selectDeliveryState({
    layer: 'shipping',
    label: '排队上线中',
    kind: 'code',
    stage: 'held',
    phase: '自动上线暂停',
    detail: '连续两次测试失败已暂停',
    measured: true,
    held: true,
  });
  assert.equal(held.isShipping, true);
  assert.equal(held.held, true);
  assert.equal(held.phaseTone, 'err');

  // 5. 外仓提交无法本机跟踪（中性灰 + measured=false）
  const committed = selectDeliveryState({
    layer: 'shipping',
    label: '排队上线中',
    kind: 'code',
    stage: 'committed',
    phase: '已提交待部署',
    measured: false,
  });
  assert.equal(committed.isShipping, true);
  assert.equal(committed.phaseTone, 'neutral');
  assert.equal(committed.measured, false);
  assert.match(committed.tip, /按话题自述，非本机实测/u);

  // 6. 文档/报告交付（不挂阶段冗余胶囊，直接归入已生效可用）
  const doc = selectDeliveryState({ layer: 'live', label: '已生效可用', kind: 'doc' });
  assert.equal(doc.isLive, true);
  assert.equal(doc.isShipping, false);
  assert.equal(doc.phase, '');

  // 7. 旧快照无 delivery_state：不硬猜已生效（hasDeliveryState=false, isLive=false），整份缺失时前端照旧平铺
  const legacyResult = selectDeliveryState(undefined, 'result');
  assert.equal(legacyResult.hasDeliveryState, false);
  assert.equal(legacyResult.layer, 'live');
  assert.equal(legacyResult.isLive, false);
  assert.equal(legacyResult.isShipping, false);
  assert.equal(selectDeliveryState(undefined, 'waiting').layer, 'decide');
  assert.equal(selectDeliveryState(undefined, 'stopped').layer, 'error');
  assert.equal(selectDeliveryState(undefined, 'stuck').layer, 'error');
});

test('selectTopicDelivery：专项负责人可继承已做完子话题的 delivery_state', () => {
  const lead = { delivery_state: undefined };
  const child = {
    delivery_state: {
      layer: 'shipping',
      label: '排队上线中',
      kind: 'code',
      stage: 'bridge_live',
      phase: '网页待审批',
      measured: true,
    },
  };
  const dv = selectTopicDelivery(lead, { fallbackTopic: child, tone: 'result' });
  assert.equal(dv.hasDeliveryState, true);
  assert.equal(dv.isShipping, true);
  assert.equal(dv.phase, '网页待审批');
  assert.equal(dv.phaseTone, 'brand');
});

test('partitionResultTopics 与 sliceBoardResults：缺 delivery_state 不硬猜已生效，排队区 held 稳排最前防截断隐藏，超上限多区保底', () => {
  const items = [
    { id: 'r1', ds: { layer: 'live', label: '已生效可用', kind: 'doc' } },
    { id: 'r2', ds: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'releasing', phase: '自动测试中' } },
    { id: 'r3', ds: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'live', phase: '已生效', measured: true } },
    { id: 'r4', ds: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'held', phase: '自动上线暂停', held: true } },
    { id: 'r5', ds: undefined },
  ];
  const part = partitionResultTopics(items, (x) => selectDeliveryState(x.ds, 'result'));
  assert.equal(part.hasAnyDeliveryState, true);
  assert.deepEqual(part.live.map((x) => x.id), ['r1', 'r3']);
  assert.deepEqual(part.shipping.map((x) => x.id), ['r4', 'r2'], 'held 停住项必须在截断前稳定排到排队组最前');
  assert.deepEqual(part.other.map((x) => x.id), ['r5'], '无 delivery_state 的结果单列 other，不硬猜归入已生效可用');
  assert.equal(part.heldCount, 1);

  // 整份快照都缺 delivery_state：hasAnyDeliveryState=false，全部进 other 供前端照旧平铺
  const legacyOnly = partitionResultTopics([{ id: 'o1', ds: undefined }, { id: 'o2', ds: undefined }], (x) => selectDeliveryState(x.ds, 'result'));
  assert.equal(legacyOnly.hasAnyDeliveryState, false);
  assert.deepEqual(legacyOnly.live, []);
  assert.deepEqual(legacyOnly.shipping, []);
  assert.deepEqual(legacyOnly.other.map((x) => x.id), ['o1', 'o2']);

  // 未超上限全列
  const under = sliceBoardResults(part.live, part.shipping, 12, part.other);
  assert.equal(under.live.length, 2);
  assert.equal(under.shipping.length, 2);
  assert.equal(under.other.length, 1);
  assert.equal(under.hidden, 0);

  // 超上限：10 条 live + 10 条 shipping，cap=12 时各保底 6 条，绝不被单侧挤空
  const live10 = Array.from({ length: 10 }, (_, i) => `l${i}`);
  const ship10 = Array.from({ length: 10 }, (_, i) => `s${i}`);
  const balanced = sliceBoardResults(live10, ship10, 12);
  assert.equal(balanced.live.length, 6);
  assert.equal(balanced.shipping.length, 6);
  assert.equal(balanced.other.length, 0);
  assert.equal(balanced.hidden, 8);

  // 一侧少于半数（2 条 live + 15 条 shipping，cap=12）：live 全显 2 条，其余 10 条给 shipping
  const skewed = sliceBoardResults(['l0', 'l1'], Array.from({ length: 15 }, (_, i) => `s${i}`), 12);
  assert.equal(skewed.live.length, 2);
  assert.equal(skewed.shipping.length, 10);
  assert.equal(skewed.hidden, 5);

  // 三区均有且超上限：8 live + 8 shipping + 1 other，cap=12 → other 占 1，剩余 11 按 6/5 均衡
  const three = sliceBoardResults(live10.slice(0, 8), ship10.slice(0, 8), 12, ['o0']);
  assert.equal(three.live.length, 6);
  assert.equal(three.shipping.length, 5);
  assert.equal(three.other.length, 1);
  assert.equal(three.hidden, 5);

  // 单侧为空
  const onlyShip = sliceBoardResults([], ship10, 4);
  assert.deepEqual(onlyShip, { live: [], shipping: ['s0', 's1', 's2', 's3'], other: [], hidden: 6 });
});

test('看板、右栏、手机大厅与服务端 stats 接线守卫：拆栏顺序、结果行不转圈、大厅单虚拟列表与仅交付轮采信', () => {
  const board = readWeb('client/src/cv/Board.tsx');
  assert.match(board, /data-testid="board-decide-section"/u);
  assert.match(board, /data-testid="board-stopped-section"/u);
  assert.match(board, /data-testid="board-result-live"/u);
  assert.match(board, /data-testid="board-result-shipping"/u);
  assert.match(board, /data-testid="board-result-other"/u);
  assert.match(board, /data-testid="board-result-held-cnt"/u);
  assert.match(board, /data-testid="delivery-phase-tag"/u);
  // B2 守卫：ResultRow 必须保持 StatusBadge status="done"，绝不对排队/停住结果行挂在做转圈或停住红叉
  const resultRowStart = board.indexOf('const ResultRow:');
  const resultRowEnd = board.indexOf('const SYNCING =', resultRowStart);
  const resultRowSlice = board.slice(resultRowStart, resultRowEnd);
  assert.match(resultRowSlice, /<StatusBadge status="done"/u, '结果行 StatusBadge 必须保持 done');
  assert.doesNotMatch(resultRowSlice, /status=\{badgeStatus\}|isShipping \? 'running'/u, '结果行不得挂 running 转圈或 failed 红叉');
  // M5 守卫：待拍板计数与结论带 c.waiting 一致
  assert.match(board, /data-testid="board-decide-cnt">\{c\.waiting\}/u, '待拍板组头计数须与等你总数 c.waiting 对齐');
  // 桌面看板按 待拍板 → 整理/代发 → 报错停住 顺序分栏
  const mainStart = board.indexOf('const mainBody = (');
  const mainSlice = board.slice(mainStart);
  const decideIdx = mainSlice.indexOf('data-testid="board-decide-section"');
  const tidyIdx = mainSlice.indexOf('<TidyPanel />');
  const errorIdx = mainSlice.indexOf('data-testid="board-stopped-section"');
  assert.ok(decideIdx > 0 && tidyIdx > decideIdx && errorIdx > tidyIdx, '桌面看板须按 待拍板 → 整理/代发 → 报错停住 顺序分栏');

  // B1 守卫：手机消息页非 projects 筛选共用同一个 VirtualRows（items={allEntries}），切筛选绝不双列表卸载重挂
  const lobby = readWeb('client/src/cv/MobileLobbyPage.tsx');
  assert.match(lobby, /kind:\s*'layer-hd'/u, '分区头应作为条目并入单 VirtualRows');
  assert.doesNotMatch(lobby, /partitionedSections\.map/u, '禁止按分区循环挂载多个 VirtualRows');

  const rail = readWeb('client/src/cv/BoardRail.tsx');
  assert.match(rail, /resolveRailDeliveries\(d,\s*all\)/u);
  assert.match(rail, /data-testid="rail-delivery-chip"/u);

  // M6 守卫：workbench.stats.ts 仅在 24 小时这一轮本身写了 commit 或 deployed 时才采信 t.data->delivery_state
  const stats = readWeb('server/modules/workbench/workbench.stats.ts');
  assert.match(stats, /u\.data->'delivery'->>'commit'[\s\S]*u\.data->'delivery'->>'deployed'[\s\S]*then t\.data->'delivery_state'/u);
});
