// W52 Wave 6 FEAT-045（瘦身版）单测：服务端 room truncated 精确判定（limit+1）、前端截断自动补拉与断层整份替换
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/feat045-room-truncated-catchup.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import { drizzle } from 'drizzle-orm/pglite';

import {
  mergeRoomCatchUp,
  mergeRoomResponse,
  roomNeedsCatchUp,
  roomPageGap,
} from '../client/src/data/roomFloor.ts';

const require = createRequire(import.meta.url);
const { SCHEMA } = require('../dist-selfhost/server/selfhost/schema.js');
const { WorkbenchQueryService } = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readClient = (rel) => readFileSync(join(ROOT, 'client', 'src', rel), 'utf8');

const mkTurn = (topic, seq, at, extra = {}) => ({
  key: `${topic}:${seq}`,
  topic_key: topic,
  seq,
  role: 'agent',
  status: 'done',
  body: `msg-${seq}`,
  job_id: String(seq),
  started_at: at - 2,
  ended_at: at,
  artifacts: [],
  ...extra,
});

test('FEAT-045: BFF room() 增量多查一条精准判断 truncated（刚好满上限不截断，超过才 truncated=true）', async (t) => {
  const pg = new PGlite();
  t.after(() => pg.close());
  await pg.exec(SCHEMA.join(';\n'));
  const svc = new WorkbenchQueryService(drizzle(pg));

  const project = 'p_trunc';
  const lead = 'lead_trunc';
  const butler = 'butler_trunc';
  await pg.query(
    "insert into projects(key, title, status, data, updated_at) values ($1, '断层测试', 'active', $2::jsonb, 1797600000)",
    [project, JSON.stringify({ lead_topic_key: lead })],
  );
  await pg.query(
    "insert into topics(key, project_key, title, state, data, updated_at) values ($1, null, '管家', '空闲', $2::jsonb, 1797600000), ($3, $4, '负责人', '做完', $5::jsonb, 1797600000)",
    [butler, JSON.stringify({ kind: 'butler' }), lead, project, JSON.stringify({ kind: 'lead' })],
  );

  // 恰好 60 条（ROOM_LEAD = 60）更新于 cursor 之后 -> 不算截断
  const since = new Date(Date.now() - 120_000).toISOString();
  for (let i = 1; i <= 60; i += 1) {
    await pg.query(
      `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values ($1, $2, $3, 'agent', 'done', $4, $5::jsonb, now())`,
      [`${lead}:${i}`, lead, i, `line-${i}`, JSON.stringify({ started_at: 1797600000 + i, ended_at: 1797600001 + i })],
    );
  }
  const exact = await svc.room(since, {}, project);
  assert.equal(exact.turns.length, 60);
  assert.equal(exact.truncated, undefined, '刚好等于 ROOM_LEAD=60 不应标记 truncated');

  // 插入第 61 条 -> 超过 ROOM_LEAD，必须返回 truncated: true 且只返回最新 60 条
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values ($1, $2, 61, 'agent', 'done', 'line-61', $3::jsonb, now())`,
    [`${lead}:61`, lead, JSON.stringify({ started_at: 1797600061, ended_at: 1797600062 })],
  );
  const over = await svc.room(since, {}, project);
  assert.equal(over.turns.length, 60);
  assert.equal(over.truncated, true, '超过 ROOM_LEAD=60 必须标记 truncated=true');
  assert.equal(over.turns.some((x) => x.key === `${lead}:61`), true);
  assert.equal(over.turns.some((x) => x.key === `${lead}:1`), false);

  // 全局大厅（project=null）同样精准识别单负责人超 ROOM_LEAD
  const hallOver = await svc.room(since, {}, null);
  assert.equal(hallOver.truncated, true, '全局大厅分支超过 ROOM_LEAD 同样标记 truncated=true');
});

test('FEAT-045: roomNeedsCatchUp 避免 60s 重叠反复补拉，mergeRoomCatchUp 接不上整份换、接得上后并更新页', () => {
  const lead = 'lead_gap';
  const prev = mergeRoomResponse(undefined, {
    butler_key: 'b1',
    turns: [mkTurn(lead, 1, 100), mkTurn(lead, 2, 110)],
    outbox: [],
    cursor: '2026-12-27T00:00:00Z',
    has_more: false,
  });

  // 1) 60s 重叠期截断增量里都是手里已有的行 -> 不需要补拉
  assert.equal(
    roomNeedsCatchUp(prev, {
      butler_key: 'b1',
      turns: [mkTurn(lead, 1, 100), mkTurn(lead, 2, 110)],
      outbox: [],
      cursor: '2026-12-27T00:00:10Z',
      truncated: true,
    }),
    false,
  );

  // 2) 截断增量里带回手里没有的新常规行 -> 必须触发补拉
  const incGap = {
    butler_key: 'b1',
    turns: [mkTurn(lead, 50, 500)],
    outbox: [{ seq: 1, op_id: 'o1', kind: 'say', topic_key: lead, project_key: null, payload: {}, state: 'new', message: '', created_at: '2026-12-27T00:05:00Z' }],
    cursor: '2026-12-27T00:05:00Z',
    truncated: true,
  };
  assert.equal(roomNeedsCatchUp(prev, incGap), true);

  // 3) 补拉的最近一页起点(400) > 旧数据最新(110) 且 has_more=true -> 接不上，整份替换为最近一页，避免中间永久缺段
  const pageDisconnected = {
    butler_key: 'b1',
    turns: [mkTurn(lead, 40, 400), mkTurn(lead, 50, 500), mkTurn(lead, 51, 510)],
    outbox: [],
    cursor: '2026-12-27T00:05:10Z',
    has_more: true,
  };
  assert.equal(roomPageGap(prev.turns, pageDisconnected, 400), true);
  const replaced = mergeRoomCatchUp(prev, incGap, pageDisconnected);
  assert.deepEqual(replaced.turns.map((t) => t.key), [`${lead}:40`, `${lead}:50`, `${lead}:51`]);
  assert.equal(replaced.floor, 400, '整份替换后 floor 推进到最新一页起点，向上翻页可无缝拉回中间段');
  assert.equal(replaced.has_more, true);
  assert.equal('truncated' in replaced, false, '瞬态 truncated 标志不得残留进缓存');

  // 4) 补拉的最近一页与手里旧数据接得上（起点 105 <= 旧最新 110）-> 先并 inc 再并更新的 page，不丢刚到的 seq=51 且 outbox 取较新页
  const pageConnected = {
    butler_key: 'b1',
    turns: [mkTurn(lead, 2, 110), mkTurn(lead, 3, 120), mkTurn(lead, 4, 130)],
    outbox: [{ seq: 2, op_id: 'o1', kind: 'say', topic_key: lead, project_key: null, payload: {}, state: 'done', message: '', created_at: '2026-12-27T00:05:10Z' }],
    cursor: '2026-12-27T00:05:10Z',
    has_more: true,
  };
  const incConnected = {
    butler_key: 'b1',
    turns: [mkTurn(lead, 3, 120, { body: 'old-inc-body' })],
    outbox: [{ seq: 1, op_id: 'o1', kind: 'say', topic_key: lead, project_key: null, payload: {}, state: 'new', message: '', created_at: '2026-12-27T00:05:00Z' }],
    cursor: '2026-12-27T00:05:00Z',
    truncated: true,
  };
  const stitched = mergeRoomCatchUp(prev, incConnected, pageConnected);
  assert.deepEqual(
    stitched.turns.map((t) => t.key).sort(),
    [`${lead}:1`, `${lead}:2`, `${lead}:3`, `${lead}:4`],
  );
  assert.equal(stitched.turns.find((t) => t.key === `${lead}:3`)?.body, 'msg-3', '后并 page 保留更新正文');
  assert.equal(stitched.outbox[0]?.state, 'done', '后并 page 保留较新发件状态不被 inc 倒灌');
  assert.equal(stitched.floor, 100);
});

test('FEAT-045: use-workbench.ts 接线守卫（自动截断补拉 + 保 Wave 5 watchAwaitingOps/无 window.focus）', () => {
  const src = readClient('hooks/use-workbench.ts');
  assert.match(src, /roomNeedsCatchUp/u);
  assert.match(src, /mergeRoomCatchUp/u);
  assert.match(src, /watchAwaitingOps/u);
  assert.match(src, /recheckAwaitingOps/u);
  assert.doesNotMatch(src, /window\.addEventListener\(['"]focus['"]/u);
});
