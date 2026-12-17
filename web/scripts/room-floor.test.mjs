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
