// 历史向上翻页防漏段：增量重推更早旧轮次时，不拉低连续翻页下界 floor（参考上游 601f240d）
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mergeOlderRoom, mergeRoomResponse, olderRoomBefore } from '../client/src/data/roomFloor.ts';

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
