// 对话流三层分层与并组纯函数单测（docs/ui.md 5.5 节）：跑 npm run test:feedrows
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as F from '../client/src/cv/feedRows.ts';
import * as C from '../client/src/cv/collab.ts';
import * as R from '../client/src/cv/room.ts';

const B = 'butler';
const L1 = 'lead1';
const L2 = 'lead2';
const T1 = 'topic1486';
const T2 = 'topic1481';
const T3 = 'topic1484';
const T4 = 'topic1490';

const snap = {
  butler_key: B,
  projects: [
    { key: 'p1', title: '夜航改版', lead_topic_key: L1, status: '在做', started_at: 100, updated_at: 500 },
    { key: 'p2', title: '数据平台', lead_topic_key: L2, status: '在做', started_at: 100, updated_at: 500 },
  ],
  topics: [
    { key: T1, number: 1486, title: '字体校准', kind: 'topic', project_key: 'p1', state: '做完', updated_at: 300 },
    { key: T2, number: 1481, title: '导航抽屉', kind: 'topic', project_key: 'p1', state: '做完', updated_at: 300 },
    { key: T3, number: 1484, title: '真机通道', kind: 'topic', project_key: 'p1', state: '做完', updated_at: 300 },
    { key: T4, number: 1490, title: '性能压测', kind: 'topic', project_key: 'p1', state: '做完', updated_at: 300 },
  ],
};

// 2026-12-06 10:00:00 CST（同天内递增时间戳，避免跨天拆组干扰断言）
const BASE = 1796522400;
const mk = (topic_key, seq, role, offsetSec, extra = {}) => ({
  key: `${topic_key}:${seq}`,
  seq,
  role,
  status: 'done',
  body: `${topic_key}-${seq}`,
  job_id: role === 'agent' ? `j-${topic_key}-${seq}` : null,
  started_at: BASE + offsetSec,
  ended_at: BASE + offsetSec + 5,
  room_at: BASE + offsetSec,
  artifacts: [],
  topic_key,
  ...extra,
});

test('边界：0 条与 1 条输入不崩溃，单条非对话不并组', () => {
  const ctx = { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap };
  assert.deepEqual(F.buildFeedRows([], ctx), []);
  const oneWake = C.groupTurns([mk(L1, 1, 'event', 10, { event: 'wake', wake: { why: '收件箱有新回执', text: '巡检' } })]);
  const rows = F.buildFeedRows(oneWake, ctx);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].kind, 'act');
  assert.equal(rows[0].actKind, 'wake');
  assert.equal(rows[0].tier, 3);
});

test('负责人页：相邻 >=2 条调度和子话题交回自动并成动态组，对话块打断并组', () => {
  const raw = [
    mk(L1, 1, 'owner', 10, { body: '看下这批进度' }),
    mk(L1, 2, 'agent', 20, { body: '好的，我来跟进。' }),
    mk(L1, 3, 'event', 30, { event: 'wake', wake: { why: '收件箱有新回执', text: '巡检 1' } }),
    mk(T1, 2, 'agent', 40, { relayed_at: BASE + 40, body: 'T1486 改完' }),
    mk(T2, 2, 'agent', 50, { relayed_at: BASE + 50, body: 'T1481 改完' }),
    mk(T3, 2, 'agent', 60, { relayed_at: BASE + 60, body: 'T1484 改完' }),
    mk(T4, 2, 'agent', 70, { relayed_at: BASE + 70, body: 'T1490 改完' }),
    mk(L1, 4, 'event', 80, { event: 'wake', wake: { why: '收件箱有新回执', text: '巡检 2' } }),
    mk(L1, 5, 'agent', 90, { source: 'wake', auto: true, body: '第一段汇报结论。\n\n详细拆账……' }),
  ];
  const groups = C.groupTurns(raw);
  const rows = F.buildFeedRows(groups, { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap });
  assert.deepEqual(rows.map((r) => r.kind), ['dialog', 'cluster', 'dialog']);
  assert.equal(rows[1].items.length, 6);
  assert.equal(rows[1].summary, '期间 6 条动态 · T1486、T1481、T1484 等交回 4 次 · 调度 2 次');
  // 本房间主角自己醒来的汇报仍是对话块并带 autoReport 标记
  assert.equal(rows[2].kind, 'dialog');
  assert.equal(rows[2].autoReport, true);
});

test('等你、出错/卡住、用户原话绝不并组', () => {
  const raw = [
    mk(L1, 1, 'event', 10, { event: 'wake', wake: { why: '回执', text: '1' } }),
    mk(L1, 2, 'event', 20, { event: 'wake', wake: { why: '回执', text: '2' } }),
    // 别处等你（synth=question）绝不并组
    mk(T1, 3, 'event', 30, { synth: 'question', body: '选哪版？', ref: T1 }),
    // 转交回执等你确认（waiting_user）绝不并组
    mk(L1, 4, 'event', 40, { event: 'handover', body: '⏳ 管家正在等你确认：是否发版', handover: { target: 'butler', phase: 'waiting_user' } }),
    // 出错的子话题交回绝不并组
    mk(T2, 5, 'agent', 50, { status: 'failed', relayed_at: BASE + 50, body: '测试未通过' }),
    // 出错的转交回执绝不并组
    mk(L1, 6, 'event', 60, { event: 'handover', body: '⚠️ 管家处理未完成：超时', handover: { target: 'butler', phase: 'failed' } }),
    // 随后两条普通调度照常并组
    mk(L1, 7, 'event', 70, { event: 'wake', wake: { why: '回执', text: '3' } }),
    mk(L1, 8, 'event', 80, { event: 'wake', wake: { why: '回执', text: '4' } }),
    // 用户原话单独存在（尚无回答）也绝不并组
    mk(L1, 9, 'owner', 90, { body: '继续往下推进' }),
  ];
  const groups = C.groupTurns(raw);
  const rows = F.buildFeedRows(groups, { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap });
  assert.deepEqual(
    rows.map((r) => (r.kind === 'act' ? `act:${r.actKind}:pin=${r.pinned}` : r.kind)),
    [
      'cluster',
      'act:question:pin=true',
      'act:handover:pin=true',
      'act:relay:pin=true',
      'act:handover:pin=true',
      'cluster',
      'dialog',
    ],
  );
});

test('管家页：管家对话和回你的负责人回答为对话块；别的负责人自醒汇报、话题交回与专项进出降为动作行并自动并组', () => {
  const raw = [
    mk(B, 1, 'owner', 10, { body: '查一下数据平台进展' }),
    mk(B, 2, 'agent', 15, { body: '已转给数据平台负责人。' }),
    // 回你的负责人回答（source=relay / 非 auto）：保留为对话块
    mk(L2, 1, 'agent', 25, { source: 'relay', body: '数据平台已跑完基线。' }),
    // 别的负责人自己醒来的汇报（auto=true）：二级动作行
    mk(L1, 1, 'agent', 35, { source: 'wake', auto: true, body: '夜航改版同步进展：子话题继续跑。' }),
    // 话题交回：二级动作行
    mk(T1, 2, 'agent', 45, { relayed_at: BASE + 45, body: 'T1486 已合入' }),
    // 专项建好事件：三级动作行
    mk(L2, 2, 'event', 55, { synth: 'project', body: '专项「数据平台」建好了' }),
  ];
  const groups = C.groupTurns(raw);
  const rows = F.buildFeedRows(groups, { mode: 'chat', room: {}, topicKey: B, butlerKey: B, snap });
  assert.deepEqual(rows.map((r) => r.kind), ['dialog', 'dialog', 'cluster']);
  assert.equal(rows[2].items.length, 3);
  assert.deepEqual(rows[2].items.map((x) => x.actKind), ['lead_auto', 'relay', 'project']);
  assert.equal(rows[2].summary, '期间 3 条动态 · T1486 交回 1 次 · 负责人同步 1 次 · 专项动态 1 次');
});

test('老数据前缀回退：无 source/auto/event 时仍准确区分系统叫醒、老转交回执与老负责人自醒汇报', () => {
  // 1. 普通话题页：[Bridge 叫醒] 与 周期任务 转为系统动作行，相邻两条合并，不画成用户气泡
  const topicRaw = [
    mk(T1, 1, 'owner', 10, { body: '[Bridge 叫醒] 到了上一轮约定的回看时间，要看的是：编译结果' }),
    mk(T1, 2, 'owner', 20, { body: '⏰ 周期任务：晨间巡检' }),
    mk(T1, 3, 'agent', 30, { body: '已巡检完，无异常。' }),
    // 老转交回执无 handover/event 字段，靠 ↩ 前缀识别
    mk(T1, 4, 'event', 40, { body: '↩ 管家回复（T1486 转的事）：已交给夜航改版负责人。' }),
  ];
  const topicGroups = C.groupTurns(topicRaw);
  const topicRows = F.buildFeedRows(topicGroups, { mode: 'topic', topicKey: T1, snap });
  assert.deepEqual(topicRows.map((r) => (r.kind === 'act' ? `act:${r.actKind}` : r.kind)), ['cluster', 'dialog', 'act:handover']);
  assert.equal(topicRows[0].items.every((x) => x.actKind === 'system'), true);

  // 2. 管家页老数据：负责人无 source/auto，但 replyRef 为 sync 或正文以「同步进展」打头，降为 lead_auto
  const replyMap = new Map([[`${L1}:2`, { kind: 'sync', at: BASE + 20 }]]);
  const legacyRoom = C.groupTurns([
    mk(L1, 2, 'agent', 20, { body: '夜航改版继续推进' }),
    mk(L2, 2, 'agent', 30, { body: '同步进展：今天合入两笔改动' }),
  ]);
  const legacyRows = F.buildFeedRows(legacyRoom, { mode: 'chat', room: {}, topicKey: B, butlerKey: B, snap, replyMap });
  assert.equal(legacyRows.length, 1);
  assert.equal(legacyRows[0].kind, 'cluster');
  assert.deepEqual(legacyRows[0].items.map((x) => x.actKind), ['lead_auto', 'lead_auto']);
});

test('跨天不跨组，全是系统条目以及上千条压测性能与结果正确', () => {
  // 跨天：昨天 1 条调度 + 今天 1 条调度不并成同一组
  const crossDay = C.groupTurns([
    mk(L1, 1, 'event', 0, { event: 'wake', wake: { why: '昨', text: '昨' } }),
    mk(L1, 2, 'event', 86400 + 10, { event: 'wake', wake: { why: '今', text: '今' } }),
  ]);
  const crossRows = F.buildFeedRows(crossDay, { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap });
  assert.deepEqual(crossRows.map((r) => r.kind), ['act', 'act']);

  // 全是系统条目：1200 条同天调度收成一个动态组，耗时极短且计数准确
  const many = [];
  for (let i = 1; i <= 1200; i += 1) {
    many.push(mk(L1, i, 'event', i, { event: 'wake', wake: { why: '回执', text: `记录 ${i}` } }));
  }
  const t0 = Date.now();
  const manyRows = F.buildFeedRows(C.groupTurns(many), { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap });
  const cost = Date.now() - t0;
  assert.equal(manyRows.length, 1);
  assert.equal(manyRows[0].kind, 'cluster');
  assert.equal(manyRows[0].items.length, 1200);
  assert.equal(manyRows[0].summary, '期间 1200 条动态 · 调度 1200 次');
  assert.ok(cost < 500, `1200 条归组耗时 ${cost}ms 过慢`);
});

test('目标定位：rowMatchesTarget 与 rowHasTurnKey 能穿透动态组识别高亮与未读线', () => {
  const raw = [
    mk(L1, 1, 'event', 10, { event: 'wake', wake: { why: '回执', text: '1' } }),
    mk(T1, 2, 'agent', 20, { relayed_at: BASE + 20, body: '结论' }),
  ];
  const rows = F.buildFeedRows(C.groupTurns(raw), { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap });
  assert.equal(rows.length, 1);
  assert.equal(rows[0].kind, 'cluster');
  assert.equal(F.rowMatchesTarget(rows[0], { seq: 2, topicKey: T1 }, null), true);
  assert.equal(F.rowMatchesTarget(rows[0], { seq: 99, topicKey: T1 }, null), false);
  assert.equal(F.rowHasTurnKey(rows[0], `${T1}:2`), true);
  assert.equal(F.rowHasTurnKey(rows[0], `${T2}:2`), false);
  // 顺带核对 buildRoom 产出的交错流经 buildFeedRows 仍保留原话去重
  const built = R.buildRoom({
    turns: [
      mk(B, 1, 'owner', 10, { body: '帮我查' }),
      mk(B, 2, 'agent', 15, { handed: [{ key: L1, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
      mk(L1, 1, 'owner', 16, { body: '帮我查', via: 'butler', source: 'relay' }),
      mk(L1, 2, 'agent', 25, { source: 'relay', body: '已查清' }),
    ],
    outbox: [],
    snap,
    butler: B,
  });
  const hallRows = F.buildFeedRows(C.groupTurns(built), { mode: 'chat', room: {}, topicKey: B, butlerKey: B, snap });
  const ownerCount = hallRows.filter((r) => r.kind === 'dialog').flatMap((r) => r.group.owner).length;
  assert.equal(ownerCount, 1);
});

test('handover 全相位、stuck 轮次、失败 wake 与纯系统多 owner 组保护不丢行', () => {
  const ctx = { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap };
  const raw = [
    // queued / running 转交回执绝不并组
    mk(L1, 1, 'event', 10, { event: 'handover', body: '已转给管家，排队处理中', handover: { target: 'butler', phase: 'queued' } }),
    mk(L1, 2, 'event', 20, { event: 'handover', body: '管家正在处理', handover: { target: 'butler', phase: 'running' } }),
    // 带去向小卡的 done 转交回执（handed 非空）绝不并组
    mk(L1, 3, 'event', 30, {
      event: 'handover',
      body: '已转给夜航改版处理',
      handover: { target: 'butler', phase: 'done' },
      handed: [{ key: T1, kind: 'topic', number: 1486, title: '字体校准', how: 'send' }],
    }),
    // 两条不带去向的普通 done 转交回执允许正常并组
    mk(L1, 4, 'event', 40, { event: 'handover', body: '已办结一', handover: { target: 'butler', phase: 'done' } }),
    mk(L1, 5, 'event', 50, { event: 'handover', body: '已办结二', handover: { target: 'butler', phase: 'done' } }),
    // 可能卡住（stuck）的子话题交回绝不并组
    mk(T1, 6, 'agent', 60, { status: 'stuck', relayed_at: BASE + 60, body: '等待外部接口响应超时' }),
    // 出错与卡住的调度（wake）绝不并组
    mk(L1, 7, 'event', 70, { event: 'wake', status: 'failed', wake: { why: '巡检', text: '失败' } }),
    mk(L1, 8, 'event', 80, { event: 'wake', status: 'stuck', wake: { why: '巡检', text: '卡住' } }),
  ];
  const rows = F.buildFeedRows(C.groupTurns(raw), ctx);
  assert.deepEqual(
    rows.map((r) => (r.kind === 'act' ? `act:${r.actKind}:pin=${r.pinned}` : r.kind)),
    [
      'act:handover:pin=true',
      'act:handover:pin=true',
      'act:handover:pin=true',
      'cluster',
      'act:relay:pin=true',
      'act:wake:pin=true',
      'act:wake:pin=true',
    ],
  );
  assert.equal(rows[3].items.length, 2);

  // 直接传入包含多条系统 owner 且无 agent 的组时，buildFeedRows 全量展开，不丢弃第 2..N 条
  const multiSysGroup = {
    owner: [
      mk(T1, 10, 'owner', 100, { body: '[Bridge 叫醒] 第一条叫醒' }),
      mk(T1, 11, 'owner', 110, { body: '⏰ 周期任务：第二条巡检' }),
      mk(T1, 12, 'owner', 120, { body: '[Bridge 叫醒] 第三条叫醒' }),
    ],
    agent: null,
    n: 0,
  };
  const sysRows = F.buildFeedRows([multiSysGroup], { mode: 'topic', topicKey: T1, snap });
  assert.equal(sysRows.length, 1);
  assert.equal(sysRows[0].kind, 'cluster');
  assert.equal(sysRows[0].items.length, 3);
  assert.deepEqual(sysRows[0].items.map((x) => x.turn.seq), [10, 11, 12]);
});

test('管家大厅：负责人自醒失败轮归入对话块保留 FailBox 恢复入口，成功与在跑自醒轮仍为 lead_auto 动作行', () => {
  const ctx = { mode: 'chat', room: {}, topicKey: B, butlerKey: B, snap };
  const raw = [
    // 负责人自醒失败（status=failed 带 failure）：归入一级 dialog，保留 autoReport 标记与 FailBox 入口
    mk(L1, 1, 'agent', 10, {
      source: 'wake',
      auto: true,
      status: 'failed',
      body: 'API Error: 429 rate limited',
      failure: { title: '额度用完了，到点会自动重试', actions: ['retry', 'continue'] },
    }),
    // 负责人自醒在跑：仍为 pinned 的 lead_auto 动作行
    mk(L2, 2, 'agent', 20, { source: 'wake', auto: true, status: 'running', ended_at: null, body: '' }),
    // 两次成功的负责人自醒汇报：仍为可并组的 lead_auto 动作行
    mk(L1, 3, 'agent', 30, { source: 'wake', auto: true, status: 'done', body: '同步进展一' }),
    mk(L2, 4, 'agent', 40, { source: 'wake', auto: true, status: 'done', body: '同步进展二' }),
  ];
  const rows = F.buildFeedRows(C.groupTurns(raw), ctx);
  assert.deepEqual(
    rows.map((r) => (r.kind === 'act' ? `act:${r.actKind}:pin=${r.pinned}` : r.kind)),
    ['dialog', 'act:lead_auto:pin=true', 'cluster'],
  );
  assert.equal(rows[0].autoReport, true, '自醒失败轮保留自醒标记');
  assert.equal(rows[0].group.agent.status, 'failed');
  assert.deepEqual(rows[2].items.map((x) => x.actKind), ['lead_auto', 'lead_auto']);
});

test('负责人页：直接 @ 子话题追问的回复不折进动态组，且后续调度绝不倒挂到用户气泡上方', () => {
  const ctx = { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap };
  const raw = [
    // 早期后台常规交回与调度（未直接点名）：仍应合并为动态组
    mk(T2, 1, 'agent', 10, { relayed_at: BASE + 10, body: 'T1481 后台核对完成' }),
    mk(T3, 1, 'agent', 20, { relayed_at: BASE + 20, body: 'T1484 后台核对完成' }),
    mk(L1, 1, 'event', 30, { event: 'wake', wake: { why: '巡检', text: '后台巡检' } }),
    // 用户直接 @T1486 追问（synth=sent, answer_key=''）
    mk(T1, 2, 'owner', 40, { synth: 'sent', ref: T1, answer_key: '', targets: [T1], body: '这个恢复顺序具体是指什么？' }),
    // T1486 直接回复：应直接提升为 dialog，不与后面的调度并组
    mk(T1, 3, 'agent', 50, { relayed_at: BASE + 50, body: '指先恢复网络命名空间再挂快照卷。' }),
    // 用户第二次直接 @T1486 追问
    mk(T1, 4, 'owner', 60, { synth: 'sent', ref: T1, answer_key: '', targets: [T1], body: '再补一组复现日志' }),
    // 两次后续负责人调度：必须留在第二次追问气泡之后，不能跨过 owner 倒挂到前面
    mk(L1, 2, 'event', 70, { event: 'wake', wake: { why: 'T1486 交回', text: '记录说明' } }),
    mk(L1, 3, 'event', 80, { event: 'wake', wake: { why: '巡检', text: '继续等确认' } }),
  ];
  const groups = C.groupTurns(raw);
  const rows = F.buildFeedRows(groups, ctx);
  assert.deepEqual(
    rows.map((r) => (r.kind === 'dialog' ? `dialog:${r.group.agent?.key ?? r.group.owner[0]?.key}` : r.kind)),
    [
      'cluster',
      `dialog:${T1}:2`,
      `dialog:${T1}:3`,
      `dialog:${T1}:4`,
      'cluster',
    ],
  );
  assert.equal(rows[0].items.length, 3, '后台交回与调度仍合并为动态组');
  assert.equal(rows[4].items.length, 2, '后续两次调度排在第二次用户追问之后并组');
});

test('负责人页：当前待答问题关联的来源子话题详细说明卡直接提升为 dialog 并带定位标记', () => {
  const snapWithAsk = {
    ...snap,
    questions: [
      {
        token: 'q-lead-1',
        topic_key: L1,
        project_key: 'p1',
        source_topic_key: T1,
        turn_key: null,
        state: 'open',
        answer: null,
        asked_at: BASE + 100,
        questions: [{ id: 'a', header: '档位', question: '是否加第五档？', options: [] }],
      },
      {
        token: 'q-sub-2',
        topic_key: T4,
        project_key: 'p1',
        turn_key: null,
        state: 'open',
        answer: null,
        asked_at: BASE + 150,
        questions: [{ id: 'b', header: '压测', question: '压测并发定多少？', options: [] }],
      },
    ],
  };
  const ctx = { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: B, snap: snapWithAsk };
  const raw = [
    mk(T2, 1, 'agent', 20, { relayed_at: BASE + 20, body: '无关子话题 1' }),
    mk(T3, 1, 'agent', 30, { relayed_at: BASE + 30, body: '无关子话题 2' }),
    // T1486 在负责人发问前给出的详细可行性分析卡：应提升为 dialog
    mk(T1, 2, 'agent', 80, { relayed_at: BASE + 80, body: '### 可行性分析\n支持增设第五档。' }),
    mk(L1, 1, 'event', 100, { synth: 'question', key: 'q-q-lead-1', ref: L1, body: '是否加第五档？' }),
    // T1490 自己提问前的说明卡：同样应提升为 dialog
    mk(T4, 2, 'agent', 140, { relayed_at: BASE + 140, body: '当前 128 并发延迟拐点已测出。' }),
    mk(T4, 3, 'event', 150, { synth: 'question', key: 'q-q-sub-2', ref: T4, body: '压测并发定多少？' }),
  ];
  const rows = F.buildFeedRows(C.groupTurns(raw), ctx);
  assert.deepEqual(
    rows.map((r) => (r.kind === 'act' ? `act:${r.actKind}` : r.kind)),
    ['cluster', 'dialog', 'act:question', 'dialog', 'act:question'],
  );
  assert.deepEqual(rows[1].questionContextFor, ['q-lead-1']);
  assert.equal(rows[1].group.agent.key, `${T1}:2`);
  assert.deepEqual(rows[3].questionContextFor, ['q-sub-2']);
  assert.equal(rows[3].group.agent.key, `${T4}:2`);
});

test('防刷屏收紧：全部动态 6 道待答题、管家转派、协作协助方与 20 小时前旧交回绝不拆碎期间动态', () => {
  const L3 = 'lead3';
  const X1 = 'topicX1';
  const X2 = 'topicX2';
  const X3 = 'topicX3';
  const X4 = 'topicX4';
  const richSnap = {
    butler_key: B,
    projects: [
      ...snap.projects,
      { key: 'p3', title: '存储优化', lead_topic_key: L3, status: '在做', started_at: 100, updated_at: 500 },
    ],
    topics: [
      ...snap.topics,
      { key: X1, number: 1501, title: '日志抽检', kind: 'topic', project_key: 'p2', state: '做完', updated_at: 300 },
      { key: X2, number: 1502, title: '汇总协作', kind: 'topic', project_key: 'p2', state: '做完', updated_at: 300 },
      { key: X3, number: 1503, title: '协助核对', kind: 'topic', project_key: 'p3', state: '做完', updated_at: 300 },
      { key: X4, number: 1504, title: '指标回归', kind: 'topic', project_key: 'p3', state: '做完', updated_at: 300 },
    ],
    questions: [
      { token: 'q1', topic_key: L1, project_key: 'p1', source_topic_key: T1, turn_key: null, state: 'open', answer: null, asked_at: BASE + 300, questions: [{ id: 'a', question: 'Q1？', options: [] }] },
      { token: 'q2', topic_key: T2, project_key: 'p1', turn_key: null, state: 'open', answer: null, asked_at: BASE + 310, questions: [{ id: 'a', question: 'Q2？', options: [] }] },
      { token: 'q3', topic_key: L2, project_key: 'p2', source_topic_key: X1, turn_key: null, state: 'open', answer: null, asked_at: BASE + 320, questions: [{ id: 'a', question: 'Q3？', options: [] }] },
      { token: 'q4', topic_key: X2, project_key: 'p2', turn_key: null, state: 'open', answer: null, asked_at: BASE + 330, questions: [{ id: 'a', question: 'Q4？', options: [] }] },
      { token: 'q5', topic_key: L3, project_key: 'p3', source_topic_key: X3, turn_key: null, state: 'open', answer: null, asked_at: BASE + 340, questions: [{ id: 'a', question: 'Q5？', options: [] }] },
      { token: 'q6', topic_key: X4, project_key: 'p3', turn_key: null, state: 'open', answer: null, asked_at: BASE + 350, questions: [{ id: 'a', question: 'Q6？', options: [] }] },
    ],
  };

  // 1. 全部动态页：6 道跨专项待答题 + 管家转派 X1 + 多人协作 @X2/@X3，全部常规子话题交回仍收进动态组不刷屏
  const activityRaw = [
    // 管家原话带 handed targets=[X1]（经管家转派，不是用户直接 @X1）
    mk(B, 1, 'owner', 10, { body: '帮我查下日志', targets: [X1], route: '→ 管家 → T1501' }),
    mk(B, 2, 'agent', 15, { body: '已转给 T1501。' }),
    // 多人协作发件行（@X2 汇总、@X3 协助）：不是单点直达追问
    mk(X2, 1, 'owner', 20, { synth: 'sent', ref: X2, answer_key: '', targets: [X2, X3], routeView: { to: [], integrator: X2, helpers: [X3] }, body: '一起核对口径' }),
    // 8 条子话题交回（其中 6 条对应 6 道 open 题或管家转派/协作）
    mk(T1, 2, 'agent', 100, { relayed_at: BASE + 100, body: 'T1 说明' }),
    mk(T2, 2, 'agent', 110, { relayed_at: BASE + 110, body: 'T2 说明' }),
    mk(T3, 2, 'agent', 120, { relayed_at: BASE + 120, body: 'T3 交回' }),
    mk(T4, 2, 'agent', 130, { relayed_at: BASE + 130, body: 'T4 交回' }),
    mk(X1, 2, 'agent', 140, { relayed_at: BASE + 140, body: 'X1 常规交回' }),
    mk(X2, 2, 'agent', 150, { relayed_at: BASE + 150, body: 'X2 交回' }),
    mk(X3, 2, 'agent', 160, { relayed_at: BASE + 160, body: 'X3 协作常规交回' }),
    mk(X4, 2, 'agent', 170, { relayed_at: BASE + 170, body: 'X4 说明' }),
  ];
  const actRows = F.buildFeedRows(C.groupTurns(activityRaw), {
    mode: 'chat',
    room: { scope: 'activity' },
    topicKey: B,
    butlerKey: B,
    snap: richSnap,
  });
  const promotedSubtopicDialogs = actRows.filter((r) => r.kind === 'dialog' && r.group.agent && r.group.agent.topic_key !== B);
  assert.equal(promotedSubtopicDialogs.length, 0, '全部动态页不得因跨专项待答题、管家转派或多人协作把常规交回提成对话块');
  const relayCluster = actRows.find((r) => r.kind === 'cluster');
  assert.ok(relayCluster && relayCluster.items.length === 8, '8 条常规子话题交回应完整并入同一动态组');

  // 2. 管家大厅：管家转派 X1（6 小时后交回）与协作协助方 X3（2 小时后交回）照常并进动态组
  const butlerRaw = [
    mk(B, 1, 'owner', 10, { body: '帮我看下', targets: [X1] }),
    mk(B, 2, 'agent', 15, { body: '已转派' }),
    mk(X2, 1, 'owner', 20, { synth: 'sent', ref: X2, answer_key: '', targets: [X2, X3], routeView: { to: [], integrator: X2, helpers: [X3] }, body: '协作看下' }),
    mk(T3, 2, 'agent', 7220, { relayed_at: BASE + 7220, body: '常规交回' }),
    mk(X3, 2, 'agent', 7250, { relayed_at: BASE + 7250, body: 'X3 两小时后常规交回' }),
    mk(X1, 2, 'agent', 21610, { relayed_at: BASE + 21610, body: 'X1 六小时后常规交回' }),
  ];
  const butlerRows = F.buildFeedRows(C.groupTurns(butlerRaw), {
    mode: 'chat',
    room: { scope: 'butler' },
    topicKey: B,
    butlerKey: B,
    snap: richSnap,
  });
  const butlerCluster = butlerRows.find((r) => r.kind === 'cluster');
  assert.ok(butlerCluster && butlerCluster.items.length === 3, '管家转派与协作协助方交回必须保留在动态组里');

  // 3. 负责人页：来源子话题唯一一条交回在发问前 20 小时 -> 超出 2 小时贴近窗，不得误提为前文说明卡；
  //    用户单点 @T2 追问后首条即时回复提为 dialog，第二条后续常规交回及超时 5 小时后的交回不提
  const oldAskAt = BASE + 20 * 3600;
  const staleSnap = {
    ...snap,
    questions: [
      { token: 'q-stale', topic_key: L1, project_key: 'p1', source_topic_key: T1, turn_key: null, state: 'open', answer: null, asked_at: oldAskAt, questions: [{ id: 'a', question: '旧来源题？', options: [] }] },
    ],
  };
  const staleRaw = [
    // T1 在 20 小时前的旧交回 + 一条常规调度 -> 同天并入动态组，不得标成前文说明卡
    mk(T1, 1, 'agent', 100, { relayed_at: BASE + 100, body: '20 小时前的旧交回' }),
    mk(L1, 1, 'event', 120, { event: 'wake', wake: { why: '巡检', text: '旧巡检' } }),
    // 20 小时后发起问题
    mk(L1, 2, 'event', 20 * 3600, { synth: 'question', key: 'q-q-stale', ref: L1, body: '旧来源题？' }),
    // 直接 @T2 后首条即时回复提升，后续第二条交回回归动作行
    mk(T2, 1, 'owner', 20 * 3600 + 60, { synth: 'sent', ref: T2, answer_key: '', targets: [T2], routeView: { to: [T2] }, body: '看下这里' }),
    mk(T2, 2, 'agent', 20 * 3600 + 120, { relayed_at: BASE + 20 * 3600 + 120, body: '直接回你的第一条' }),
    mk(T2, 3, 'agent', 20 * 3600 + 300, { relayed_at: BASE + 20 * 3600 + 300, body: '后续常规交回' }),
    mk(L1, 3, 'event', 20 * 3600 + 320, { event: 'wake', wake: { why: '巡检', text: '后续巡检' } }),
    // 直接 @T3 后 5 小时才交回（超出 2 小时窗）：不提升
    mk(T3, 1, 'owner', 20 * 3600 + 400, { synth: 'sent', ref: T3, answer_key: '', targets: [T3], routeView: { to: [T3] }, body: '顺便查一下' }),
    mk(T3, 2, 'agent', 25 * 3600 + 500, { relayed_at: BASE + 25 * 3600 + 500, body: '5 小时后的交回' }),
  ];
  const staleRows = F.buildFeedRows(C.groupTurns(staleRaw), {
    mode: 'chat',
    room: { scope: 'lead', lead: { key: L1, project: 'p1' } },
    topicKey: L1,
    butlerKey: B,
    snap: staleSnap,
  });
  assert.equal(staleRows.some((r) => r.kind === 'dialog' && r.questionContextFor?.includes('q-stale')), false, '20 小时前的旧交回不得标为前文说明卡');
  assert.equal(staleRows.some((r) => r.kind === 'dialog' && r.group.agent?.key === `${T2}:2`), true, '单点 @ 追问后首条即时回复仍直出');
  assert.equal(staleRows.some((r) => r.kind === 'dialog' && r.group.agent?.key === `${T2}:3`), false, '同一子话题的第二条后续常规交回不重复提升');
  assert.equal(staleRows.some((r) => r.kind === 'dialog' && r.group.agent?.key === `${T3}:2`), false, '超出 2 小时直接回复窗口的交回不提升');
});
