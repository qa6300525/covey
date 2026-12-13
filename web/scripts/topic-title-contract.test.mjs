// T188 R2 回归测试：话题网页改名并发原子合并、快照/详情/搜索共用有效标题并保留飞书原标题检索能力
// 运行前先构建：npm run build:selfhost:server
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';

const require = createRequire(import.meta.url);
const WEB = new URL('../', import.meta.url).pathname;
const DIST_SVC = join(WEB, 'dist-selfhost/server/modules/workbench/workbench.query.service.js');
const DIST_SCHEMA = join(WEB, 'dist-selfhost/server/selfhost/schema.js');

let pg;
let dialect;
let WorkbenchQueryService;
let SCHEMA;

function makeDb(hookExecute) {
  return {
    async execute(q) {
      const { sql: text, params } = dialect.sqlToQuery(q);
      if (hookExecute) {
        return hookExecute(text, params, () => pg.query(text, params));
      }
      return pg.query(text, params);
    },
  };
}

before(async () => {
  assert.ok(existsSync(DIST_SVC), '先构建：npm run build:selfhost:server');
  ({ WorkbenchQueryService } = require(DIST_SVC));
  ({ SCHEMA } = require(DIST_SCHEMA));
  pg = new PGlite();
  await pg.waitReady;
  dialect = new PgDialect();
  await pg.exec(`${SCHEMA.join(';\n')};`);
});

after(async () => {
  if (pg) await pg.close();
});

async function resetTables() {
  await pg.exec('TRUNCATE TABLE topics, turns, questions, outbox, sync_state, projects RESTART IDENTITY');
}

test('R2-1: 并发改名 A/B 均保留，且清空 A 不影响 B', async () => {
  await resetTables();
  // 在 SELECT web-topic-titles 时人为制造双协程交错：若实现先 SELECT 再整行写回，则会丢失其一
  let selectWaiters = [];
  const db = makeDb(async (text, _params, run) => {
    const res = await run();
    if (/select\s+payload\s+from\s+outbox\s+where\s+op_id\s*=\s*'web-topic-titles'/iu.test(text)) {
      await new Promise((resolve) => {
        selectWaiters.push(resolve);
        if (selectWaiters.length >= 2) {
          const all = selectWaiters;
          selectWaiters = [];
          all.forEach((fn) => fn());
        }
        setTimeout(resolve, 50);
      });
    }
    return res;
  });
  const svc = new WorkbenchQueryService(db);

  await Promise.all([
    svc.setTopicTitle('topic-a', '并发新名A'),
    svc.setTopicTitle('topic-b', '并发新名B'),
  ]);

  const row1 = (await pg.query("select payload from outbox where op_id = 'web-topic-titles'")).rows[0];
  assert.deepEqual(row1?.payload?.titles, {
    'topic-a': '并发新名A',
    'topic-b': '并发新名B',
  });

  // 并发清空 A、同时更新 B：A 被删，B 保留新值
  selectWaiters = [];
  await Promise.all([
    svc.setTopicTitle('topic-a', ''),
    svc.setTopicTitle('topic-b', '更新后名B'),
  ]);

  const row2 = (await pg.query("select payload from outbox where op_id = 'web-topic-titles'")).rows[0];
  assert.deepEqual(row2?.payload?.titles, {
    'topic-b': '更新后名B',
  });
});

test('R2-2: 快照、详情与标题搜索共用有效标题，保留飞书原标题检索并在清空后恢复', async () => {
  await resetTables();
  await pg.query(
    `insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
     values ($1, null, $2, $3, '空闲', false, 'r1', $4::jsonb, 1700000000)`,
    ['topic-a', 188, '飞书原始主题Alpha', JSON.stringify({ kind: 'topic', workspace: '/tmp/ws' })],
  );
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, rev, data)
     values ($1, $2, 1, 'agent', 'done', '讨论正文关键字Gamma', 't1', $3::jsonb)`,
    ['topic-a:1', 'topic-a', JSON.stringify({ ended_at: 1700000001 })],
  );

  const svc = new WorkbenchQueryService(makeDb());
  await svc.setTopicTitle('topic-a', '自定义工作台名称Beta');

  // 1) 快照显示有效标题
  const snap = await svc.snapshot('');
  const snapTopic = snap.topics.find((t) => t.key === 'topic-a');
  assert.equal(snapTopic?.title, '自定义工作台名称Beta');

  // 2) 详情 turns 接口显示有效标题
  const detail = await svc.turns('topic-a', null);
  assert.equal(detail.topic.title, '自定义工作台名称Beta');

  // 3) 按新名搜索可命中且标题为有效标题
  const byCustom = await svc.search('自定义工作台名称Beta', 20, '');
  assert.ok(byCustom.some((h) => h.topic_key === 'topic-a' && h.source === 'topic' && h.title === '自定义工作台名称Beta'));

  // 4) 按飞书原标题搜索仍可命中（保留检索能力），且返回标题为有效标题
  const byOrig = await svc.search('飞书原始主题Alpha', 20, '');
  assert.ok(byOrig.some((h) => h.topic_key === 'topic-a' && h.source === 'topic' && h.title === '自定义工作台名称Beta'));

  // 5) 按 T 号及正文搜索返回的标题均为有效标题
  const byNum = await svc.search('T188', 20, '');
  assert.equal(byNum[0]?.topic_key, 'topic-a');
  assert.equal(byNum[0]?.title, '自定义工作台名称Beta');
  const byBody = await svc.search('关键字Gamma', 20, '');
  assert.equal(byBody[0]?.topic_key, 'topic-a');
  assert.equal(byBody[0]?.title, '自定义工作台名称Beta');

  // 6) 清空自定义标题后，快照/详情/搜索全部恢复原标题，旧自定义名不再命中
  await svc.setTopicTitle('topic-a', '');
  const snapAfter = await svc.snapshot('');
  assert.equal(snapAfter.topics.find((t) => t.key === 'topic-a')?.title, '飞书原始主题Alpha');
  const detailAfter = await svc.turns('topic-a', null);
  assert.equal(detailAfter.topic.title, '飞书原始主题Alpha');
  const byCustomAfter = await svc.search('自定义工作台名称Beta', 20, '');
  assert.equal(byCustomAfter.length, 0);
  const byOrigAfter = await svc.search('飞书原始主题Alpha', 20, '');
  assert.ok(byOrigAfter.some((h) => h.topic_key === 'topic-a' && h.title === '飞书原始主题Alpha'));
});
