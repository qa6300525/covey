// 2026-12-18 10:17 专项房 seq 前移 -1 BFF + 前端联调契约回归（依赖 npm run build:selfhost:server）
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { PGlite } from '@electric-sql/pglite';
import { drizzle } from 'drizzle-orm/pglite';
import { mergeRoomResponse, mergeTopicTurns } from '../client/src/data/roomFloor.ts';

const require = createRequire(import.meta.url);
const { SCHEMA } = require('../dist-selfhost/server/selfhost/schema.js');
const { WorkbenchQueryService } = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');

test('BFF /api/room 返回 topic_max_seq 且 /api/topics/:key/turns 返回 max_seq，seq 前移 -1 后不出现双气泡也不吞运行轮', async (t) => {
  const pg = new PGlite();
  t.after(() => pg.close());
  await pg.exec(SCHEMA.join(';\n'));
  const svc = new WorkbenchQueryService(drizzle(pg));

  const project = '3943c1785c7e';
  const lead = '31c38d360e59747adab02a2c75bfbdad';
  const butler = '25e895fe321a6d6773112538d382ad56';
  const promptText = '汇报下现状 ，都在干啥， 遇到啥问题了，后续计划怎么办？';

  await pg.query(
    "insert into projects(key, title, status, data, updated_at) values ($1, $2, 'active', $3::jsonb, 1797560229)",
    [project, 'AV效果提升', JSON.stringify({ lead_topic_key: lead })],
  );
  await pg.query(
    "insert into topics(key, project_key, title, state, data, updated_at) values ($1, null, '管家', '空闲', $2::jsonb, 1797560229), ($3, $4, '负责人', '在做', $5::jsonb, 1797560230)",
    [butler, JSON.stringify({ kind: 'butler' }), lead, project, JSON.stringify({ kind: 'lead', last_seq: 278 })],
  );
  // 10:17:12 偏移前：:276 agent(done), :277 owner(done), :278 agent(running)
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values
      ($1, $4, 276, 'agent', 'done', '旧答复', $5::jsonb, now() - interval '10 seconds'),
      ($2, $4, 277, 'owner', 'done', $6, $7::jsonb, now() - interval '5 seconds'),
      ($3, $4, 278, 'agent', 'running', '目前分级准确率还没法验收', $8::jsonb, now() - interval '4 seconds')`,
    [
      `${lead}:276`,
      `${lead}:277`,
      `${lead}:278`,
      lead,
      JSON.stringify({ job_id: '8196', started_at: 1797558732, ended_at: 1797558771 }),
      promptText,
      JSON.stringify({ started_at: 1797560229, ended_at: 1797560229 }),
      JSON.stringify({ job_id: '8201', started_at: 1797560230, ended_at: 0 }),
    ],
  );

  // 首屏 roomPage + 话题页 turns
  const roomFirst = await svc.room(null, { limit: 40 }, project);
  const cachedRoom = mergeRoomResponse(undefined, roomFirst);
  assert.equal(cachedRoom.turns.find((x) => x.key === `${lead}:277`)?.role, 'owner');
  assert.equal(cachedRoom.turns.find((x) => x.key === `${lead}:278`)?.role, 'agent');

  const turnsBefore = await svc.turns(lead, null, null, false);
  assert.equal(turnsBefore.max_seq, 278);
  const liveBefore = await svc.turns(lead, 276, null, true);
  assert.equal(liveBefore.max_seq, 278);

  // 模拟 10:17:51.605 服务端 DELETE seq > 277 并将 :275/:276/:277 整体前移 -1
  await pg.query('delete from turns where topic_key = $1 and seq > 277', [lead]);
  await pg.query('delete from turns where topic_key = $1 and seq in (275, 276, 277)', [lead]);
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values
      ($1, $4, 275, 'agent', 'done', '旧答复', $5::jsonb, now() + interval '1 second'),
      ($2, $4, 276, 'owner', 'done', $6, $7::jsonb, now() + interval '1 second'),
      ($3, $4, 277, 'agent', 'running', '目前分级准确率还没法验收', $8::jsonb, now() + interval '1 second')`,
    [
      `${lead}:275`,
      `${lead}:276`,
      `${lead}:277`,
      lead,
      JSON.stringify({ job_id: '8196', started_at: 1797558732, ended_at: 1797558771 }),
      promptText,
      JSON.stringify({ started_at: 1797560229, ended_at: 1797560229 }),
      JSON.stringify({ job_id: '8201', started_at: 1797560230, ended_at: 0 }),
    ],
  );

  // 增量 room() 必须返回 topic_max_seq[lead] = 277，合并后严格 1 条 owner + 1 条 running agent
  const roomInc = await svc.room(cachedRoom.cursor, {}, project);
  assert.equal(roomInc.topic_max_seq?.[lead], 277);
  const mergedRoom = mergeRoomResponse(cachedRoom, roomInc);
  const owners = mergedRoom.turns.filter((x) => x.role === 'owner' && x.body === promptText);
  assert.equal(owners.length, 1, '真实 BFF room 增量合并后用户气泡必须严格为 1 条');
  assert.equal(owners[0].key, `${lead}:276`);
  assert.equal(mergedRoom.turns.find((x) => x.key === `${lead}:277`)?.role, 'agent');
  assert.equal(mergedRoom.turns.find((x) => x.key === `${lead}:277`)?.status, 'running');
  assert.equal(mergedRoom.turns.some((x) => x.key === `${lead}:278`), false);

  // 话题页 turns 增量同样返回 max_seq = 277 并干净裁剪旧 :278
  const turnsInc = await svc.turns(lead, 278, turnsBefore.cursor ?? null, false);
  assert.equal(turnsInc.max_seq, 277);
  const mergedTopic = mergeTopicTurns(turnsBefore.turns, turnsInc.turns, 278, turnsBefore.turns, true, {
    truncated: turnsInc.truncated,
    maxSeq: turnsInc.max_seq,
  });
  assert.equal(mergedTopic.filter((x) => x.role === 'owner').length, 1);
  assert.equal(mergedTopic.find((x) => x.key === `${lead}:277`)?.role, 'agent');
  assert.equal(mergedTopic.some((x) => x.key === `${lead}:278`), false);
});
