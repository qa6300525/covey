// T188 S11 回归测试：/sync/inbox 游标以下有限回查未确认操作（复用上游 skip: number[] 排除在途，主/副节点控制器透传 lookback）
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
const DIST_CTRL = join(WEB, 'dist-selfhost/server/modules/workbench/workbench.openapi.controller.js');
const DIST_SCHEMA = join(WEB, 'dist-selfhost/server/selfhost/schema.js');

let pg;
let dialect;
let WorkbenchSyncService;
let WorkbenchOpenApiController;
let WorkbenchNodeOpenApiController;
let SCHEMA;

function makeDb() {
  return {
    async execute(q) {
      const { sql: text, params } = dialect.sqlToQuery(q);
      return pg.query(text, params);
    },
  };
}

function fakeRes() {
  const headers = new Map();
  return {
    once() {},
    setHeader(k, v) { headers.set(k.toLowerCase(), v); },
    getHeader(k) { return headers.get(k.toLowerCase()); },
  };
}

before(async () => {
  assert.ok(existsSync(DIST_SYNC), '先构建：npm run build:selfhost:server');
  ({ WorkbenchSyncService } = require(DIST_SYNC));
  ({ WorkbenchOpenApiController, WorkbenchNodeOpenApiController } = require(DIST_CTRL));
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

test('S11-1: 游标以下晚提交 new 操作在 lookback=true 时可回查，不带 lookback 保持严格 seq > after', async () => {
  await resetTables();
  // seq=5 先提交并已被 ack；seq=4 晚提交仍为 new
  await pg.query(
    "insert into outbox(seq, op_id, kind, topic_key, payload, state) values (5, 'op-fast-5', 'seen', 't1', '{}'::jsonb, 'done')",
  );
  await pg.query(
    "insert into outbox(seq, op_id, kind, topic_key, payload, state) values (4, 'op-late-4', 'say', 't1', '{\"text\":\"late\"}'::jsonb, 'new')",
  );

  const svc = new WorkbenchSyncService(makeDb());
  const legacy = await svc.inbox(5, 100, null, () => false, null, '', false);
  assert.deepEqual(legacy.items.map((r) => r.op_id), []);

  const looked = await svc.inbox(5, 100, null, () => false, null, '', true);
  assert.deepEqual(looked.items.map((r) => r.op_id), ['op-late-4']);
  assert.equal(looked.items[0].seq, 4);
  assert.equal(looked.max_seq, 5);
});

test('S11-2: 复用上游 skip: number[] 排除在途慢操作，晚提交与新操作照常返回，并按 _node 隔离主副节点', async () => {
  await resetTables();
  await pg.query(
    `insert into outbox(seq, op_id, kind, topic_key, payload, state) values
      (10, 'op-slow-inflight', 'say', 't-main', '{}'::jsonb, 'new'),
      (11, 'op-other-node', 'say', 't-other', '{"_node":"worker-b"}'::jsonb, 'new'),
      (12, 'op-late-main', 'say', 't-main', '{}'::jsonb, 'new'),
      (15, 'op-fast-main', 'seen', 't-main', '{}'::jsonb, 'new')`,
  );

  const svc = new WorkbenchSyncService(makeDb());
  // 主节点游标已在 14，seq=10 在途中（通过上游 skip=[10] 排除）：返回晚提交的 12 与新到的 15，不返回 10 和副节点的 11
  const mainRes = await svc.inbox(14, 100, null, () => false, [10], '', true);
  assert.deepEqual(mainRes.items.map((r) => r.op_id), ['op-late-main', 'op-fast-main']);
  assert.equal(mainRes.skipping, true);

  // 副节点 worker-b 游标已在 14：开启 lookback 后仅拿到属于自己的晚提交 11，拿不到主节点的 10/12/15
  const otherRes = await svc.inbox(14, 100, null, () => false, [], 'worker-b', true);
  assert.deepEqual(otherRes.items.map((r) => r.op_id), ['op-other-node']);
  assert.equal(otherRes.skipping, true);
  assert.equal(otherRes.items[0].payload._node, undefined);
});

test('S11-3: 有限回查窗口（INBOX_LOOKBACK_SEQ=512）边界外历史行不被回扫', async () => {
  await resetTables();
  const win = WorkbenchSyncService.INBOX_LOOKBACK_SEQ;
  assert.equal(win, 512);
  await pg.query(
    `insert into outbox(seq, op_id, kind, topic_key, payload, state) values
      (1, 'op-too-old', 'say', 't1', '{}'::jsonb, 'new'),
      ($1, 'op-at-floor', 'say', 't1', '{}'::jsonb, 'new'),
      ($2, 'op-in-window', 'say', 't1', '{}'::jsonb, 'new')`,
    [1000 - win, 1000 - win + 1],
  );

  const svc = new WorkbenchSyncService(makeDb());
  const res = await svc.inbox(1000, 100, null, () => false, null, '', true);
  assert.deepEqual(res.items.map((r) => r.op_id), ['op-in-window']);
});

test('S11-4: 主节点与副节点 inbox 控制器均解析 lookback=1/true 并透传给 service（复用 skip）', async () => {
  const calls = [];
  const stubSvc = {
    async inbox(after, limit, waitMs, aborted, skip, node, lookback) {
      calls.push({ after, limit, waitMs, skip, node, lookback });
      return { items: [], max_seq: after };
    },
  };
  const mainCtrl = new WorkbenchOpenApiController(stubSvc, {}, {}, {}, {}, {});
  const nodeCtrl = new WorkbenchNodeOpenApiController(stubSvc, {}, {}, {}, {});

  await mainCtrl.inbox(fakeRes(), '20', '50', undefined, '10,12', '1');
  await mainCtrl.inbox(fakeRes(), '20', '50', undefined, undefined, 'true');
  await mainCtrl.inbox(fakeRes(), '20', '50', undefined, undefined, '0');
  await mainCtrl.inbox(fakeRes(), '20', '50', undefined, undefined, undefined);
  await nodeCtrl.inbox('worker-b', fakeRes(), '30', '50', undefined, '11', '1');
  await nodeCtrl.inbox('worker-b', fakeRes(), '30', '50', undefined, undefined, undefined);

  assert.deepEqual(calls, [
    { after: 20, limit: 50, waitMs: null, skip: [10, 12], node: '', lookback: true },
    { after: 20, limit: 50, waitMs: null, skip: null, node: '', lookback: true },
    { after: 20, limit: 50, waitMs: null, skip: null, node: '', lookback: false },
    { after: 20, limit: 50, waitMs: null, skip: null, node: '', lookback: false },
    { after: 30, limit: 50, waitMs: null, skip: [11], node: 'worker-b', lookback: true },
    { after: 30, limit: 50, waitMs: null, skip: null, node: 'worker-b', lookback: false },
  ]);
});
