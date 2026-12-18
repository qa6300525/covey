// 历史向上翻页防漏段：增量重推更早旧轮次时，不拉低连续翻页下界 floor（参考上游 601f240d）
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mergeOlderRoom, mergeRoomResponse, mergeTopicTurns, olderRoomBefore } from '../client/src/data/roomFloor.ts';

const turn = (key, at, body = '') => ({
  key,
  seq: at,
  role: 'agent',
  body: body || `turn-${key}`,
  room_at: at,
  started_at: at,
  ended_at: at,
});

test('增量带回比首屏更早的旧轮次时，翻页起点 floor 不被拉低，不跳过中间未加载历史段', () => {
  // 首屏拿到 [1050, 1060, 1070]，has_more=true，连续翻页下界应定在 1050
  const first = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [turn('t50', 1050), turn('t60', 1060), turn('t70', 1070)],
    outbox: [],
    cursor: 'c1',
    has_more: true,
  });
  assert.equal(olderRoomBefore(first), 1050);

  // 增量同步重推了一条很久以前修改过的旧行 t05 (at=1005) 和新行 t80 (at=1080)
  const afterInc = mergeRoomResponse(first, {
    butler_key: 'b1',
    turns: [turn('t05', 1005, 'updated-old'), turn('t80', 1080)],
    outbox: [],
    cursor: 'c2',
    has_more: false,
  });
  // 旧逻辑取 min(turns) 会把起点拉到 1005，直接跳过 1006..1049；新逻辑保持 floor=1050 且保留 has_more=true
  assert.equal(olderRoomBefore(afterInc), 1050, '增量旧行不能拉低翻页下界');
  assert.equal(afterInc.has_more, true, '增量不覆盖首屏 has_more');

  // 真正往上翻一次，拉回 [1020, 1030, 1040]（含中间段），floor 推进到 1020
  const afterOlder = mergeOlderRoom(afterInc, {
    butler_key: 'b1',
    turns: [turn('t20', 1020), turn('t30', 1030), turn('t40', 1040)],
    outbox: [],
    cursor: null,
    has_more: true,
  });
  assert.equal(olderRoomBefore(afterOlder), 1020, '翻页后下界连续推进到 1020');
  assert.equal(afterOlder.has_more, true);

  // 已有缓存中对旧行的更新不会被翻页返回的旧内容覆盖
  const afterOlderOverlap = mergeOlderRoom(afterOlder, {
    butler_key: 'b1',
    turns: [turn('t05', 1005, 'stale-old'), turn('t10', 1010)],
    outbox: [],
    cursor: null,
    has_more: false,
  });
  assert.equal(olderRoomBefore(afterOlderOverlap), 1005);
  assert.equal(afterOlderOverlap.has_more, false);
  const t05 = afterOlderOverlap.turns.find((t) => t.key === 't05');
  assert.equal(t05.body, 'updated-old', '已有更新版本优先于翻页旧副本');
});

test('旧缓存没有 floor 字段时兜底按已有最小时间计算，切换 butler_key 时重置下界', () => {
  const legacy = {
    butler_key: 'b1',
    turns: [turn('t30', 2030), turn('t40', 2040)],
    outbox: [],
    cursor: 'c1',
    has_more: true,
  };
  assert.equal(olderRoomBefore(legacy), 2030);

  const switched = mergeRoomResponse(legacy, {
    butler_key: 'b2',
    turns: [turn('n1', 3010)],
    outbox: [],
    cursor: 'c9',
    has_more: false,
  });
  assert.equal(olderRoomBefore(switched), 3010);
});

test('服务端按 last_seq 删除已停止的负责人唤醒 running 轮次后，增量合并必须移除幽灵 running 行（T228）', () => {
  // 复现现场：负责人首轮唤醒在跑时缓存了 lead:1 (status=running)
  const runningTurn = {
    ...turn('lead:1', 1796624774, '定位正式版代码'),
    topic_key: 'lead',
    seq: 1,
    status: 'running',
    ended_at: 0,
  };
  const first = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [runningTurn],
    outbox: [],
    cursor: '2026-12-07T06:29:00.000Z',
    has_more: false,
  });
  assert.equal(first.turns.length, 1);
  assert.equal(first.turns[0].status, 'running');

  // 任务停止后 Bridge 推 last_seq=0，服务端删除 lead:1；增量 /api/room 返回空 turns
  const afterStop = mergeRoomResponse(first, {
    butler_key: 'b1',
    turns: [],
    outbox: [],
    cursor: '2026-12-07T06:29:30.000Z',
    has_more: false,
  });
  assert.equal(afterStop.turns.length, 0, '已被服务端清理的 running 轮次不得残留在房间缓存中');
  assert.equal(olderRoomBefore(afterStop), null);
});

test('仍在运行中的 running 轮次与已结束的 done 轮次在增量合并中正常保留/更新（T228）', () => {
  const doneTurn = { ...turn('lead:1', 1000, '旧答复'), topic_key: 'lead', seq: 1, status: 'done' };
  const liveTurn = { ...turn('lead:2', 2000, '思考中'), topic_key: 'lead', seq: 2, status: 'running', ended_at: 0 };
  const ghostTurn = { ...turn('lead:3', 2010, '将被清理'), topic_key: 'lead', seq: 3, status: 'running', ended_at: 0 };
  const first = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [doneTurn, liveTurn, ghostTurn],
    outbox: [],
    cursor: 'c1',
    has_more: false,
  });

  // 增量返回：lead:2 仍在跑（进度更新），lead:3 已从服务端删除
  const next = mergeRoomResponse(first, {
    butler_key: 'b1',
    turns: [{ ...liveTurn, body: '执行命令中' }],
    outbox: [],
    cursor: 'c2',
    has_more: false,
  });
  assert.deepEqual(next.turns.map((t) => [t.key, t.status, t.body]), [
    ['lead:1', 'done', '旧答复'],
    ['lead:2', 'running', '执行命令中'],
  ]);
});

test('T287: partial running refresh preserves tool IDs and progress groups until completion', () => {
  const steps = Array.from({ length: 18 }, (_, i) => ({ id: String(i), status: 'done' }));
  const live_events = [1, 2, 3].map(seq => ({ seq, ts: seq, kind: 'content', text: String(seq) }));
  const row = { ...turn('topic:2', 2), job_id: '7632', status: 'running', steps, live_events };
  const partial = { ...row, live_seq: 2, steps: steps.slice(-2), live_events: live_events.slice(-1) };
  const [merged] = mergeTopicTurns([row], [partial], 1);
  assert.deepEqual(merged.steps, steps);
  assert.deepEqual(merged.live_events, live_events);
  const done = { ...partial, status: 'done' };
  assert.deepEqual(mergeTopicTurns([merged], [done], 1), [done]);
});

test('话题页增量合并 mergeTopicTurns 清理已从服务端消失的幽灵 running 与 seq > after 轮次（T228）', () => {
  const prev = [
    { ...turn('t1:1', 1000, '提问'), seq: 1, status: 'done' },
    { ...turn('t1:2', 1010, '正在执行'), seq: 2, status: 'running', ended_at: 0 },
  ];
  // after=1 增量返回为空（seq=2 已被服务端按 last_seq=1 清理）
  const pruned = mergeTopicTurns(prev, [], 1);
  assert.deepEqual(pruned.map((t) => [t.key, t.status]), [['t1:1', 'done']]);

  const live = { ...prev[1], live_seq: 8, job_id: '7596', body: '新进度' };
  const current = [prev[0], live];
  assert.deepEqual(mergeTopicTurns(current, [], 1, prev), current);
  assert.deepEqual(mergeTopicTurns(current, [], 1, current, true), current);
  assert.deepEqual(mergeTopicTurns(current, [], 1, current, false), [prev[0]]);
  const owner = { ...prev[1], role: 'owner', status: 'done' };
  const moved = { ...live, seq: 3, key: 't1:3' };
  assert.deepEqual(mergeTopicTurns(current, [owner, moved], 1, current, true), [prev[0], owner, moved]);
  assert.deepEqual(mergeTopicTurns(current, [{ ...live, live_seq: 7, body: '旧进度' }], 1), current);
  const done = { ...live, status: 'done', body: '最终答复', live_seq: undefined };
  assert.deepEqual(mergeTopicTurns(current, [done], 1), [prev[0], done]);
  assert.deepEqual(mergeTopicTurns([prev[0], done], [live], 1), [prev[0], done]);

  // seq=2 仍存在并转为 done 时正常覆盖
  const updated = mergeTopicTurns(prev, [{ ...turn('t1:2', 1010, '最终答复'), seq: 2, status: 'done' }], 1);
  assert.deepEqual(updated.map((t) => [t.key, t.status, t.body]), [
    ['t1:1', 'done', '提问'],
    ['t1:2', 'done', '最终答复'],
  ]);
});

test('房间增量响应触及 ROOM_LEAD=60 上限截断时，不误删仍在库中的旧回复，未触及上限时仍清理已删行（T228/T159）', () => {
  const firstTurn = {
    ...turn('lead/1', 1, 'earlier reply'),
    topic_key: 'lead',
    seq: 1,
    status: 'running',
    ended_at: 0,
  };
  const first = mergeRoomResponse(undefined, {
    butler_key: 'butler',
    turns: [firstTurn],
    outbox: [],
    cursor: 'previous',
    has_more: false,
  });

  // 离开期间 lead/1 正常完成，随后又新增 60 条记录；增量查询按 ROOM_LEAD=60 上限仅返回最新 60 条（不含 lead/1）
  const newer60 = Array.from({ length: 60 }, (_, idx) => {
    const seq = idx + 2;
    return {
      ...turn(`lead/${seq}`, seq, 'later'),
      topic_key: 'lead',
      seq,
      role: seq % 2 === 0 ? 'owner' : 'agent',
      status: 'done',
    };
  });
  const truncated = mergeRoomResponse(first, {
    butler_key: 'butler',
    turns: newer60,
    outbox: [],
    cursor: 'updated',
    has_more: false,
  });
  assert.equal(truncated.turns.some((t) => t.key === 'lead/1'), true, '触及 60 条上限截断时不得误删 lead/1');
  assert.equal(truncated.turns.length, 61);
  assert.equal(truncated.has_more, false);
  // 同话题已有更新的终态轮次（seq 2..61），带正文的 lead/1 保留历史的同时结算为 done，不再作为僵尸 running 残留
  assert.equal(truncated.turns.find((t) => t.key === 'lead/1').status, 'done');

  // 紧接着连续两次空轮询（0 条返回）：被满页保护保留下来的 lead/1 不得被误删
  const emptyPoll1 = mergeRoomResponse(truncated, {
    butler_key: 'butler',
    turns: [],
    outbox: [],
    cursor: 'next-1',
    has_more: false,
  });
  assert.equal(emptyPoll1.turns.some((t) => t.key === 'lead/1'), true, '满页截断后的第 1 次空轮询不得误删 lead/1');
  assert.equal(emptyPoll1.turns.length, 61);
  assert.equal(emptyPoll1.has_more, false);

  const emptyPoll2 = mergeRoomResponse(emptyPoll1, {
    butler_key: 'butler',
    turns: [],
    outbox: [],
    cursor: 'next-2',
    has_more: false,
  });
  assert.equal(emptyPoll2.turns.some((t) => t.key === 'lead/1'), true, '满页截断后的第 2 次空轮询仍不得误删 lead/1');
  assert.equal(emptyPoll2.turns.length, 61);

  // 若后续响应再次返回 lead/1（已转为 done），正常覆盖并解除 truncatedKeys 保护
  const refreshed = mergeRoomResponse(emptyPoll2, {
    butler_key: 'butler',
    turns: [{ ...firstTurn, status: 'done', body: 'final reply', ended_at: 3 }],
    outbox: [],
    cursor: 'next-3',
    has_more: false,
  });
  const lead1 = refreshed.turns.find((t) => t.key === 'lead/1');
  assert.equal(lead1.status, 'done');
  assert.equal(lead1.body, 'final reply');
  assert.equal(refreshed.truncatedKeys, undefined);

  // 对照：未触及上限（增量返回 0 条）时，已被服务端删除的 lead/1 仍能被准确清理
  const deleted = mergeRoomResponse(first, {
    butler_key: 'butler',
    turns: [],
    outbox: [],
    cursor: 'updated',
    has_more: false,
  });
  assert.equal(deleted.turns.some((t) => t.key === 'lead/1'), false);
  assert.equal(deleted.turns.length, 0);
});

test('满页截断时仅统计 agent 终态且按 seq 判定：owner 补充行和更小 seq 失败轮不得误杀/误结在途 running（T228/T159）', () => {
  const runningTurn = {
    ...turn('lead/10', 1000, '正在执行'),
    topic_key: 'lead',
    seq: 10,
    role: 'agent',
    status: 'running',
    ended_at: 0,
  };
  const first = mergeRoomResponse(undefined, {
    butler_key: 'butler',
    turns: [runningTurn],
    outbox: [],
    cursor: 'p0',
    has_more: false,
  });

  // 场景 1：满页 60 条全是 owner 补充行（含更晚时间与更大 seq）——绝不能把 owner/done 算作负责人完成信号
  const ownerOnly60 = Array.from({ length: 60 }, (_, idx) => {
    const seq = 11 + idx;
    return {
      ...turn(`lead/${seq}`, 1010 + idx, '主人补充'),
      topic_key: 'lead',
      seq,
      role: 'owner',
      status: 'done',
    };
  });
  const afterOwner60 = mergeRoomResponse(first, {
    butler_key: 'butler',
    turns: ownerOnly60,
    outbox: [],
    cursor: 'p1',
    has_more: false,
  });
  const kept = afterOwner60.turns.find((t) => t.key === 'lead/10');
  assert.ok(kept, '满页全是 owner 补充时，在途 running 行不得被移除');
  assert.equal(kept.status, 'running', 'owner/done 绝不能把在途 agent/running 误标为 done');

  // 场景 2：失败旧轮 seq=9 的 ended_at=1001 晚于重试新轮 seq=10 的 started_at=1000，不得因 ±1s 钟差误结 seq=10
  const failedOlderAndOwners = [
    {
      ...turn('lead/9', 990, '旧轮失败'),
      topic_key: 'lead',
      seq: 9,
      role: 'agent',
      status: 'failed',
      ended_at: 1001,
    },
    ...ownerOnly60.slice(0, 59),
  ];
  const afterRetrySkew = mergeRoomResponse(first, {
    butler_key: 'butler',
    turns: failedOlderAndOwners,
    outbox: [],
    cursor: 'p2',
    has_more: false,
  });
  const retryRow = afterRetrySkew.turns.find((t) => t.key === 'lead/10');
  assert.ok(retryRow, '更小 seq 失败轮 ended_at=started_at+1 不得误删重试新轮');
  assert.equal(retryRow.status, 'running', '更小 seq 失败轮 ended_at=started_at+1 不得把重试新轮误标为 done');
});

test('T387 零跳动：排队补充下非末尾运行轮保护、truncated 截断、stopped 终态护栏与高 live_seq 吸收 web-push 全量字段', () => {
  // 1) R4：running agent(:14) 后紧跟 queued owner(:15)，增量 poll 仅返回 :15 且话题仍 running -> 绝不闪空 :14
  const runningAgent = {
    ...turn('t1:14', 1000, '正在流式输出的长内容'),
    seq: 14,
    role: 'agent',
    status: 'running',
    ended_at: 0,
    live_seq: 10,
    job_id: 'j14',
    steps: [{ id: 's1', kind: 'read', label: '读代码', started_at: 1000, ended_at: 1001, status: 'done' }],
  };
  const queuedOwner = {
    ...turn('t1:15', 1010, '顺便把手机端边界也一起核对下'),
    seq: 15,
    role: 'owner',
    status: 'queued',
    ended_at: 0,
  };
  const prev = [
    { ...turn('t1:13', 990, '主提问'), seq: 13, role: 'owner', status: 'done' },
    runningAgent,
    queuedOwner,
  ];
  const mergedR4 = mergeTopicTurns(prev, [queuedOwner], 13, prev, true);
  assert.ok(mergedR4.some((t) => t.key === 't1:14' && t.status === 'running'), '排队补充位于末尾时，缺席的 running agent(:14) 必须保留');

  // 2) truncated=true（命中 liveLimit=20/50 或增量上限 500）时不得按空缺误删运行轮
  const mergedTrunc = mergeTopicTurns(prev, [queuedOwner], 13, prev, false, { truncated: true });
  assert.ok(mergedTrunc.some((t) => t.key === 't1:14'), 'truncated=true 时不得误删未出现在响应里的运行轮');

  // 3) stopped 终态不得被晚到 running 复活
  const stoppedAgent = { ...runningAgent, status: 'stopped', ended_at: 1020 };
  const afterStopped = mergeTopicTurns([prev[0], stoppedAgent], [runningAgent], 13);
  assert.equal(afterStopped.find((t) => t.key === 't1:14')?.status, 'stopped', 'stopped 终态不得被晚到 running 复活');

  // 4) old.live_seq > incoming.live_seq 时保留 SSE 较新阶段/正文，同时吸收 web-push 带来的 steps/usage/context/plan
  const sseNewer = { ...runningAgent, live_seq: 12, body: '实时更新更长的流式正文', steps: [], usage: { output: 50 } };
  const webPushFull = {
    ...runningAgent,
    live_seq: 9,
    body: '较旧正文',
    steps: [{ id: 's1', kind: 'command', label: '跑测试', started_at: 1000, ended_at: 1002, status: 'done' }],
    usage: { input: 2000, output: 40, total: 2040 },
    context: { used: 2040, limit: 200000 },
  };
  const mergedPair = mergeTopicTurns([prev[0], sseNewer], [webPushFull], 13);
  const t14 = mergedPair.find((t) => t.key === 't1:14');
  assert.equal(t14.body, '实时更新更长的流式正文', '高 live_seq 正文不被旧正文回退');
  assert.equal(t14.steps.length, 1, '高 live_seq 运行轮必须吸收 web-push 完整 steps');
  assert.equal(t14.usage.input, 2000, '高 live_seq 运行轮必须吸收 web-push 完整 input usage');
  assert.equal(t14.context.used, 2040, '高 live_seq 运行轮必须吸收 web-push context');

  // 5) mergeRoomResponse 同步应用 running 保护（高 live_seq 不丢 web-push steps 且空 body 不擦除已有正文）
  const roomFirst = mergeRoomResponse(undefined, {
    butler_key: 'butler',
    turns: [{ ...sseNewer, topic_key: 'lead', key: 'lead/14' }],
    outbox: [],
    cursor: 'c1',
    has_more: false,
  });
  const roomMerged = mergeRoomResponse(roomFirst, {
    butler_key: 'butler',
    turns: [{ ...webPushFull, topic_key: 'lead', key: 'lead/14', body: '' }],
    outbox: [],
    cursor: 'c2',
    has_more: false,
  });
  const rt14 = roomMerged.turns.find((t) => t.key === 'lead/14');
  assert.equal(rt14.body, '实时更新更长的流式正文', '大厅/专项房同样不得被空 body 擦除已有正文');
  assert.equal(rt14.steps.length, 1, '大厅/专项房同样应合并 steps');
});

test('2026-12-18 10:17 专项房 seq 前移 -1 回归：旧 owner(done) 不得拦截新 agent(running)，彻底消除双用户气泡与吞运行轮', () => {
  const lead = '31c38d360e59747adab02a2c75bfbdad';
  const promptText = '汇报下现状 ，都在干啥， 遇到啥问题了，后续计划怎么办？';
  const prevAnswer = {
    ...turn(`${lead}:276`, 1797558732, 'T236 复现了 4 种错误或空响应被误判为成功的情况，未签发探测回执。'),
    topic_key: lead,
    seq: 276,
    role: 'agent',
    status: 'done',
    job_id: '8196',
  };
  const ownerBefore = {
    ...turn(`${lead}:277`, 1797560229, promptText),
    topic_key: lead,
    seq: 277,
    role: 'owner',
    status: 'done',
    job_id: null,
  };
  const agentBefore = {
    ...turn(`${lead}:278`, 1797560230, '目前分级准确率还没法验收，四箱真机补验也没启动。'),
    topic_key: lead,
    seq: 278,
    role: 'agent',
    status: 'running',
    job_id: '8201',
    ended_at: 0,
  };

  // 10:17:12 首轮同步缓存状态：:277 owner(done) + :278 agent(running)
  const beforeShift = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [prevAnswer, ownerBefore, agentBefore],
    outbox: [],
    cursor: '2026-12-18T02:17:51.000Z',
    has_more: true,
  });

  // 10:17:52 负责人 seq 整体 -1（:278 被 DELETE，:275/:276/:277 整体前移），先测无 topic_max_seq 旧服务端兼容路径
  const shiftedRes = {
    butler_key: 'b1',
    turns: [
      { ...prevAnswer, key: `${lead}:275`, seq: 275 },
      { ...ownerBefore, key: `${lead}:276`, seq: 276 },
      { ...agentBefore, key: `${lead}:277`, seq: 277 },
    ],
    outbox: [],
    cursor: '2026-12-18T02:17:52.264Z',
    has_more: false,
  };
  const afterShift = mergeRoomResponse(beforeShift, shiftedRes);
  const ownerRows = afterShift.turns.filter((t) => t.role === 'owner' && t.body === promptText);
  assert.equal(ownerRows.length, 1, 'seq 前移 -1 后用户请求气泡必须严格为 1 条，绝不出现双气泡');
  assert.equal(ownerRows[0].key, `${lead}:276`);
  const agent277 = afterShift.turns.find((t) => t.key === `${lead}:277`);
  assert.equal(agent277?.role, 'agent', '新 :277 agent(running) 不得被旧 :277 owner(done) 吞掉');
  assert.equal(agent277?.status, 'running');
  assert.equal(agent277?.job_id, '8201');
  assert.equal(afterShift.turns.some((t) => t.key === `${lead}:278`), false, '已删旧尾部 :278 必须被清理');

  // 场景 2：尾轮已终态 done 时 seq 整体 -1（带/不带 topic_max_seq 都不得残留重复 agent）
  const beforeDoneShift = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [
      ownerBefore,
      { ...agentBefore, status: 'done', ended_at: 1797560318 },
    ],
    outbox: [],
    cursor: 'c1',
    has_more: true,
  });
  const afterDoneShiftNoMax = mergeRoomResponse(beforeDoneShift, {
    butler_key: 'b1',
    turns: [
      { ...ownerBefore, key: `${lead}:276`, seq: 276 },
      { ...agentBefore, key: `${lead}:277`, seq: 277, status: 'done', ended_at: 1797560318 },
    ],
    outbox: [],
    cursor: 'c2',
    has_more: false,
  });
  assert.deepEqual(
    afterDoneShiftNoMax.turns.map((t) => [t.key, t.role, t.status]).sort(),
    [[`${lead}:276`, 'owner', 'done'], [`${lead}:277`, 'agent', 'done']],
    '即使无 topic_max_seq，同 job_id 前移后旧 :278(done) 也不得残留双气泡',
  );

  // 场景 3：seq 整体 -2（旧 :277 owner(done) 不在新响应 keys 中）—— 带 topic_max_seq 精准裁剪，不带时也靠重排检测清理
  const afterShift2WithMax = mergeRoomResponse(beforeShift, {
    butler_key: 'b1',
    turns: [
      { ...ownerBefore, key: `${lead}:275`, seq: 275 },
      { ...agentBefore, key: `${lead}:276`, seq: 276 },
    ],
    outbox: [],
    cursor: 'c3',
    has_more: false,
    topic_max_seq: { [lead]: 276 },
  });
  assert.equal(afterShift2WithMax.turns.filter((t) => t.role === 'owner').length, 1, '带 topic_max_seq 时 seq -2 不得残留旧 :277 owner');
  assert.equal(afterShift2WithMax.turns.some((t) => t.key === `${lead}:277`), false);

  const afterShift2NoMax = mergeRoomResponse(beforeShift, {
    butler_key: 'b1',
    turns: [
      { ...ownerBefore, key: `${lead}:275`, seq: 275 },
      { ...agentBefore, key: `${lead}:276`, seq: 276 },
    ],
    outbox: [],
    cursor: 'c3',
    has_more: false,
  });
  assert.equal(afterShift2NoMax.turns.filter((t) => t.role === 'owner').length, 1, '无 topic_max_seq 时重排检测同样清理旧 :277 owner');

  // 场景 4：历史无 job_id 的旧 agent(done) 被更晚的新 agent(running) 顶替时不得拦截，但同任务终态仍防复活
  const legacyDone = { ...turn(`${lead}:10`, 1000, '旧答复'), topic_key: lead, seq: 10, role: 'agent', status: 'done', job_id: null };
  const freshRun = { ...turn(`${lead}:10`, 2000, '新运行中'), topic_key: lead, seq: 10, role: 'agent', status: 'running', job_id: '9001', ended_at: 0 };
  const mergedFresh = mergeTopicTurns([legacyDone], [freshRun], 9);
  assert.equal(mergedFresh[0].status, 'running', '不同时间的旧 agent(done, job_id=null) 不得挡住新 agent(running)');
  assert.equal(mergedFresh[0].job_id, '9001');

  // 场景 5：话题页 mergeTopicTurns 在 seq -1 且带 maxSeq 时同步替换 owner->agent 并裁剪已删旧尾部
  const topicAfterShift = mergeTopicTurns(
    [prevAnswer, ownerBefore, agentBefore],
    [
      { ...prevAnswer, key: `${lead}:275`, seq: 275 },
      { ...ownerBefore, key: `${lead}:276`, seq: 276 },
      { ...agentBefore, key: `${lead}:277`, seq: 277 },
    ],
    278,
    [prevAnswer, ownerBefore, agentBefore],
    true,
    { maxSeq: 277 },
  );
  assert.equal(topicAfterShift.filter((t) => t.role === 'owner').length, 1);
  assert.equal(topicAfterShift.find((t) => t.key === `${lead}:277`)?.role, 'agent');
  assert.equal(topicAfterShift.some((t) => t.key === `${lead}:278`), false);
});
