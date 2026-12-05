// T188 S11 回归测试：收件游标以下有限回查未确认操作（按节点归属、在途集合和 op_id 去重）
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
const DIST_SYNC = join(WEB, 'dist-selfhost/server/modules/workbench/workbench.sync.service.js');
const DIST_SCHEMA = join(WEB, 'dist-selfhost/server/selfhost/schema.js');

let pg;
let dialect;
let WorkbenchSyncService;
let SCHEMA;

function makeDb() {
  return {
    async execute(q) {
      const { sql: text, params } = dialect.sqlToQuery(q);
      return pg.query(text, params);
    },
  };
}

before(async () => {
  assert.ok(existsSync(DIST_SYNC), '先构建：npm run build:selfhost:server');
  ({ WorkbenchSyncService } = require(DIST_SYNC));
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
  await pg.exec('TRUNCATE TABLE topics, outbox RESTART IDENTITY');
}

test('S11-1: 游标以下晚提交 new 操作在 lookback=true 时可回查，旧调用不带 lookback 保持原行为', async () => {
  await resetTables();
  await pg.query("insert into topics(key, data) values ('t1', '{}'::jsonb)");
  // seq=5 先提交并已被 ack；seq=4 晚提交仍为 new
  await pg.query(
    "insert into outbox(seq, op_id, kind, topic_key, payload, state) values (5, 'op-fast-5', 'seen', 't1', '{}'::jsonb, 'done')",
  );
  await pg.query(
    "insert into outbox(seq, op_id, kind, topic_key, payload, state) values (4, 'op-late-4', 'say', 't1', '{\"text\":\"late\"}'::jsonb, 'new')",
  );

  const svc = new WorkbenchSyncService(makeDb());
  const legacy = await svc.inbox(5, 100, 0, undefined, '');
  assert.deepEqual(legacy.items.map((r) => r.op_id), []);

  const looked = await svc.inbox(5, 100, 0, undefined, '', { lookback: true });
  assert.deepEqual(looked.items.map((r) => r.op_id), ['op-late-4']);
  assert.equal(looked.items[0].seq, 4);
});

test('S11-2: 在途慢操作通过 excludeOpIds 去重不重复拉取，快操作继续返回，他节点操作不被领取', async () => {
  await resetTables();
  await pg.query("insert into topics(key, data) values ('t-main', '{}'::jsonb), ('t-other', '{\"node\":\"worker-b\"}'::jsonb)");
  await pg.query(
    `insert into outbox(seq, op_id, kind, topic_key, payload, state) values
      (10, 'op-slow-inflight', 'semantic_search', 't-main', '{}'::jsonb, 'new'),
      (11, 'op-other-node', 'say', 't-other', '{}'::jsonb, 'new'),
      (12, 'op-late-main', 'say', 't-main', '{}'::jsonb, 'new'),
      (15, 'op-fast-main', 'seen', 't-main', '{}'::jsonb, 'new')`,
  );

  const svc = new WorkbenchSyncService(makeDb());
  // 主节点游标已在 14，op-slow-inflight 正在执行中：应排除在途慢操作和他节点操作，返回晚提交的 12 与新到的 15
  const mainRes = await svc.inbox(14, 100, 0, undefined, '', {
    lookback: true,
    excludeOpIds: ['op-slow-inflight'],
  });
  assert.deepEqual(mainRes.items.map((r) => r.op_id), ['op-late-main', 'op-fast-main']);

  // worker-b 只拿到属于自己的 11，拿不到主节点的 10/12/15
  const otherRes = await svc.inbox(14, 100, 0, undefined, 'worker-b', { lookback: true });
  assert.deepEqual(otherRes.items.map((r) => r.op_id), ['op-other-node']);
});

test('S11-3: 有限回查窗口（INBOX_LOOKBACK_SEQ）之外的历史行不被无限回扫', async () => {
  await resetTables();
  await pg.query("insert into topics(key, data) values ('t1', '{}'::jsonb)");
  const win = WorkbenchSyncService.INBOX_LOOKBACK_SEQ;
  await pg.query(
    `insert into outbox(seq, op_id, kind, topic_key, payload, state) values
      (1, 'op-too-old', 'say', 't1', '{}'::jsonb, 'new'),
      ($1, 'op-in-window', 'say', 't1', '{}'::jsonb, 'new')`,
    [1000 - win + 1],
  );

  const svc = new WorkbenchSyncService(makeDb());
  const res = await svc.inbox(1000, 100, 0, undefined, '', { lookback: true });
  assert.deepEqual(res.items.map((r) => r.op_id), ['op-in-window']);
});
