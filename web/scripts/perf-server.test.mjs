// T876：服务端的上限、内存水位、库查询闸门、回执合批、文件存储的退回（纯逻辑，假库假时钟）。npm run test:perf
// T1082：闸门的三档排队和防饿死、请求定档、请求耗时拆分、大响应自己写出（res.end、Server-Timing、ETag/304）、几个参数解析
import test from 'node:test';
import assert from 'node:assert/strict';
import { bodyBytes, bodyLimit, imageBytes, partBytes, parseBytes, memLimitMb, LEGACY_IMAGE_BYTES, LEGACY_PART_BYTES } from '../server/modules/workbench/workbench.limits.ts';
import { Batcher, Gate, GateBusy, MemoryGuard, gated, inLane, laneOfPath, currentLane, currentPrio, inRequest, newCost, requestPrio, AGE_MS, BULK_UPSERT_BYTES } from '../server/modules/workbench/workbench.guard.ts';
import { etagMatches, forgetBody, sendJson, serverTiming, weakEtag } from '../server/modules/workbench/workbench.respond.ts';
import { intParam, lastOfEach, numParam, parseSkip, setHash, touchesSnapshot } from '../server/modules/workbench/workbench.util.ts';
import { MAX_HELD, canHold, heldNow, setPressureForTest, wake, waitFor } from '../server/modules/workbench/workbench.wake.ts';
import { SettingsReads, extractPluginDirty } from '../server/modules/workbench/workbench.settings-read.ts';
import { BlobPlace, BlobUnavailable, FAIL_OFF, PlatformBlobs, SIGN_REUSE_SECONDS, imagePath, missingColumn, partPath } from '../server/modules/workbench/workbench.blobs.ts';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const MIB = 1024 * 1024;

test('请求体上限：没设是 8mb，认得出的 BODY_SIZE_LIMIT 照用，认不出退回默认', () => {
  assert.equal(bodyLimit({}), '8mb');
  assert.equal(bodyBytes({}), 8 * MIB);
  assert.equal(bodyLimit({ BODY_SIZE_LIMIT: '10mb' }), '10mb');
  assert.equal(bodyBytes({ BODY_SIZE_LIMIT: '512KB' }), 512 * 1024);
  assert.equal(bodyLimit({ BODY_SIZE_LIMIT: 'lots' }), '8mb');
  assert.equal(parseBytes('1048576'), MIB);
  assert.equal(parseBytes('0'), null);
});

test('一张图、附件一段：1 MiB 的旧上限下和以前一样，8mb 时放大到 4 MiB，base64 后整个请求仍在上限里', () => {
  assert.equal(imageBytes(MIB), LEGACY_IMAGE_BYTES);
  assert.equal(partBytes(MIB), LEGACY_PART_BYTES);
  for (const body of [2 * MIB, 8 * MIB, 64 * MIB]) {
    const img = imageBytes(body);
    const part = partBytes(body);
    assert.ok(img <= 4 * MIB && part <= 4 * MIB, '封顶 4 MiB');
    assert.ok(Math.ceil(img / 3) * 4 + 1024 < body, '图片的 base64 放得进请求体');
    assert.ok(Math.ceil(part / 3) * 4 + 1024 < body, '一段的 base64 放得进请求体');
    assert.equal(part % (64 * 1024), 0);
  }
  assert.equal(partBytes(8 * MIB), 4 * MIB);
  // 12 MB 是 FaaS 的硬顶：即便 BODY_SIZE_LIMIT 设得更大，一段 base64 后也远小于它
  assert.ok((Math.ceil(partBytes(64 * MIB) / 3) * 4) < 12 * 1000 * 1000);
});

test('容器内存上限：读 cgroup，max 或读不到是 0（只读一次）', () => {
  const v = memLimitMb((p) => (p.endsWith('memory.max') ? '1073741824\n' : ''));
  assert.ok(v === 1024 || v >= 0);
});

test('内存水位：按常驻/上限分 ok、high、critical，最多每秒读一次，变了才回调', () => {
  let rss = 300;
  let now = 0;
  const seen = [];
  const g = new MemoryGuard({ rss: () => rss, limit: () => 1000, now: () => now }, (l) => seen.push(l));
  assert.equal(g.pressure(), 'ok');
  rss = 750;
  assert.equal(g.pressure(), 'ok', '一秒内用上次的读数');
  now += 1000;
  assert.equal(g.pressure(), 'high');
  rss = 900;
  now += 1000;
  assert.equal(g.pressure(), 'critical');
  rss = 100;
  now += 1000;
  assert.equal(g.pressure(), 'ok');
  assert.deepEqual(seen, ['high', 'critical', 'ok']);
  const none = new MemoryGuard({ rss: () => 999, limit: () => 0, now: () => 0 });
  assert.equal(none.pressure(), 'ok', '读不到上限不拦');
});

test('车道：/openapi/ 是 Covey，其余是页面；中间件设的车道在异步里一直带着', async () => {
  assert.equal(laneOfPath('/app/app_x/openapi/sync/upsert'), 'sync');
  assert.equal(laneOfPath('/openapi/sync/inbox'), 'sync');
  assert.equal(laneOfPath('/app/app_x/api/snapshot'), 'page');
  assert.equal(currentLane(), 'page');
  await inLane('sync', async () => {
    await sleep(1);
    assert.equal(currentLane(), 'sync');
  });
});

/** 假库：记同时在跑几条、各车道最多几条 */
function fakeDb(ms = 5) {
  const st = { now: 0, max: 0, byLane: { page: 0, sync: 0 }, maxLane: { page: 0, sync: 0 }, calls: 0 };
  return {
    st,
    execute(q) {
      const lane = q?.lane ?? currentLane();
      st.calls += 1;
      st.now += 1;
      st.byLane[lane] += 1;
      st.max = Math.max(st.max, st.now);
      st.maxLane[lane] = Math.max(st.maxLane[lane], st.byLane[lane]);
      return sleep(typeof q?.ms === 'number' ? q.ms : ms).then(() => {
        st.now -= 1;
        st.byLane[lane] -= 1;
        return q?.rows ?? [];
      });
    },
  };
}

test('闸门：各车道不超上限，两条车道加起来不超连接池；排满、等太久回 GateBusy', async () => {
  const db = fakeDb(5);
  const g = new Gate({ caps: { page: 4, sync: 2 }, queueMax: 1000, waitMs: 5000 });
  const gdb = gated(db, g);
  const page = Array.from({ length: 60 }, () => inLane('page', () => gdb.execute({})));
  const sync = Array.from({ length: 30 }, () => inLane('sync', () => gdb.execute({})));
  await Promise.all([...page, ...sync]);
  assert.equal(db.st.calls, 90);
  assert.ok(db.st.maxLane.page <= 4, `page 最多 ${db.st.maxLane.page}`);
  assert.ok(db.st.maxLane.sync <= 2, `sync 最多 ${db.st.maxLane.sync}`);
  assert.ok(db.st.max <= 6, `合计最多 ${db.st.max}`);
  assert.equal(g.total, 0);

  const small = new Gate({ caps: { page: 1, sync: 1 }, queueMax: 1, waitMs: 30 });
  const sdb = gated(fakeDb(80), small);
  const a = inLane('page', () => sdb.execute({}));
  const b = inLane('page', () => sdb.execute({}));
  await assert.rejects(inLane('page', () => sdb.execute({})), (e) => e instanceof GateBusy && e.why === 'queue');
  await assert.rejects(b, (e) => e instanceof GateBusy && e.why === 'wait');
  await a;
  // 拒收时可以换成别的错误（模块里换成 Nest 的 503）
  const mapped = gated(fakeDb(80), new Gate({ caps: { page: 1, sync: 1 }, queueMax: 0, waitMs: 10 }), () => 'page', (e) => new Error('503:' + e.why));
  const first = mapped.execute({});
  await assert.rejects(mapped.execute({}), /503:queue/);
  await first;
});

test('多标签压测：6 个标签每秒一份快照（各 7 条并行查询）+ 回执挂等 + Covey 一批 500 条，连接不超 6 条、Covey 的写不被饿死', async () => {
  const db = fakeDb(4);
  const g = new Gate({ caps: { page: 4, sync: 2 }, queueMax: 400, waitMs: 15000 });
  const gdb = gated(db, g);
  const snapshot = () => inLane('page', () => Promise.all(Array.from({ length: 7 }, () => gdb.execute({}))));
  const tabs = [];
  for (let round = 0; round < 3; round += 1) for (let t = 0; t < 6; t += 1) tabs.push(snapshot());
  let syncDone = 0;
  const t0 = Date.now();
  const covey = inLane('sync', async () => {
    for (let i = 0; i < 500; i += 4) {
      await Promise.all(Array.from({ length: 4 }, () => gdb.execute({}).then(() => { syncDone += 1; })));
    }
  });
  await Promise.all([...tabs, covey]);
  assert.equal(syncDone, 500);
  assert.ok(db.st.max <= 6, `同时最多 ${db.st.max} 条连接`);
  assert.ok(Date.now() - t0 < 10000);
  assert.equal(g.refused.page + g.refused.sync, 0);
});

test('回执合批：同一时刻的多次 get 合成一次查询，各拿各的；查询失败一起失败', async () => {
  let fetched = [];
  const b = new Batcher(async (keys) => {
    fetched.push(keys);
    return new Map(keys.filter((k) => k !== 'none').map((k) => [k, { op_id: k, state: 'done' }]));
  }, 5);
  const got = await Promise.all(['a', 'b', 'a', 'none'].map((k) => b.get(k)));
  assert.equal(fetched.length, 1);
  assert.deepEqual(fetched[0].sort(), ['a', 'b', 'none']);
  assert.equal(got[0].op_id, 'a');
  assert.equal(got[3], undefined);
  const bad = new Batcher(async () => { throw new Error('db down'); }, 1);
  await assert.rejects(bad.get('x'), /db down/);
});

test('长轮询：睡着时不占库连接；每条通道各自限挂起数；内存不是 ok 时不挂', async () => {
  const db = fakeDb(2);
  setPressureForTest(() => 'ok');
  let checks = 0;
  const p = waitFor('inbox', 300, 50, async () => { checks += 1; await db.execute({}); return null; }, () => 'timeout');
  await sleep(25);
  assert.equal(db.st.now, 0, 'nap 期间没有在跑的查询');
  assert.equal(heldNow('inbox'), 1);
  assert.equal(await p, 'timeout');
  assert.ok(checks >= 3 && checks <= 8, `查了 ${checks} 次`);
  assert.equal(heldNow('inbox'), 0);

  // 挂满 inbox 不影响 ack
  const holds = Array.from({ length: MAX_HELD.inbox }, () => waitFor('inbox', 200, 50, async () => null, () => 'held'));
  await sleep(5);
  const t0 = Date.now();
  assert.equal(await waitFor('inbox', 200, 50, async () => null, () => 'now'), 'now');
  assert.ok(Date.now() - t0 < 50, '满了马上返回');
  const ackHeld = waitFor('ack', 100, 50, async () => null, () => 'ack-held');
  await sleep(5);
  assert.equal(heldNow('ack'), 1);
  wake('ack');
  assert.equal(await ackHeld, 'ack-held');
  await Promise.all(holds);

  setPressureForTest(() => 'high');
  const t1 = Date.now();
  assert.equal(await waitFor('ack', 500, 50, async () => null, () => 'no-hold'), 'no-hold');
  assert.ok(Date.now() - t1 < 50);
  setPressureForTest(() => 'ok');
});

test('文件存储：签名地址进程里复用、过期或 403 重签；404 是没有；put 回平台给的路径', async () => {
  let now = 0;
  const signs = [];
  const fs = {
    async upload(buf, o) { return { filePath: '/' + o.filePath }; },
    async createSignedUrl(p, s) { signs.push([p, s]); return `https://tos/${p}?sig=${signs.length}`; },
    async remove() { return []; },
  };
  const hits = [];
  const fetchUrl = async (u) => {
    hits.push(u);
    if (u.includes('missing')) return { ok: false, status: 404, arrayBuffer: async () => new ArrayBuffer(0) };
    if (u.endsWith('sig=1') && u.includes('stale')) return { ok: false, status: 403, arrayBuffer: async () => new ArrayBuffer(0) };
    return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
  };
  const b = new PlatformBlobs(fs, fetchUrl, () => now);
  assert.equal(await b.put('covey/images/x-thumb.webp', Buffer.from('a'), 'image/webp'), '/covey/images/x-thumb.webp');
  assert.deepEqual([...(await b.get('/a'))], [1, 2, 3]);
  await b.get('/a');
  assert.equal(signs.length, 1, '有效期内不再签');
  now += SIGN_REUSE_SECONDS * 1000 + 1;
  await b.get('/a');
  assert.equal(signs.length, 2, '过了复用期重签');
  assert.deepEqual([...(await b.get('/stale'))], [1, 2, 3], '403 重签一次');
  assert.equal(await b.get('/missing'), null);
});

test('文件存储连不上、超时、5xx：重签再取一次；还不行是“暂时取不到”，不是“没有”（2026-11-30 现网 ETIMEDOUT 被说成图已过期）', async () => {
  let signs = 0;
  const fs = {
    async upload() { return { filePath: '/x' }; },
    async createSignedUrl(p) { signs += 1; return `https://tos/${p}?sig=${signs}`; },
    async remove() { return []; },
  };
  let calls = 0;
  const flaky = async () => {
    calls += 1;
    if (calls === 1) throw Object.assign(new TypeError('fetch failed'), { cause: { code: 'ETIMEDOUT' } });
    return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([7]).buffer };
  };
  assert.deepEqual([...(await new PlatformBlobs(fs, flaky).get('/a'))], [7], '第一次超时，重签后取到');
  assert.equal(signs, 2);
  const down = async () => { throw Object.assign(new TypeError('fetch failed'), { cause: { code: 'ETIMEDOUT' } }); };
  await assert.rejects(new PlatformBlobs(fs, down).get('/a'), (e) => e instanceof BlobUnavailable && /ETIMEDOUT/u.test(e.message));
  const busy = async () => ({ ok: false, status: 502, arrayBuffer: async () => new ArrayBuffer(0) });
  await assert.rejects(new PlatformBlobs(fs, busy).get('/a'), BlobUnavailable);
  const gone = async () => ({ ok: false, status: 404, arrayBuffer: async () => new ArrayBuffer(0) });
  assert.equal(await new PlatformBlobs(fs, gone).get('/a'), null, '404 才是没有这个文件');
});

test('退回 bytea：没有文件存储、库没有路径列、连着失败几次都走库；路径不含主人信息', () => {
  let now = 0;
  const logs = [];
  const none = new BlobPlace(null);
  assert.equal(none.usable(), false);
  assert.equal(none.mode, 'db');
  const p = new BlobPlace({ put: async () => '', get: async () => null, remove: async () => undefined }, (m) => logs.push(m), () => now);
  assert.equal(p.mode, 'file');
  for (let i = 0; i < FAIL_OFF; i += 1) p.failed('存图', new Error('boom'));
  assert.equal(p.usable(), false, '连着失败就歇一阵');
  assert.equal(logs.length, 1, '同样的错只记一次');
  now += 11 * 60 * 1000;
  assert.equal(p.usable(), true);
  p.ok();
  assert.equal(p.mode, 'file');
  p.noColumns();
  assert.equal(p.usable(), false);
  assert.equal(logs.length, 2, '没有路径列记一行');
  assert.match(logs[1], /42703/u);
  p.noColumns();
  assert.equal(logs.length, 2, '只记一次');
  // 自托管（T1161 D2）：库本来没有路径列，一开始就走 bytea，不记日志
  const quiet = [];
  const selfhost = new BlobPlace(null, (m) => quiet.push(m)).knownWithoutColumns();
  assert.equal(selfhost.columns, false);
  assert.equal(selfhost.mode, 'db');
  selfhost.noColumns();
  assert.deepEqual(quiet, []);
  assert.equal(missingColumn({ code: '42703' }), true);
  assert.equal(missingColumn({ cause: { code: '42703' } }), true);
  assert.equal(missingColumn({ code: '42P01' }), false);
  assert.match(imagePath('ab'.repeat(16), 'thumb', 'image/webp'), /^covey\/images\/[0-9a-f]{32}-[0-9a-f]{12}-thumb\.webp$/u);
  assert.notEqual(imagePath('ab'.repeat(16), 'full', 'image/png'), imagePath('ab'.repeat(16), 'full', 'image/png'), '同一张图每次写都是新对象');
  assert.equal(partPath('c'.repeat(32), 3), `covey/uploads/${'c'.repeat(32)}/3.part`);
});

/* ===== T1082：三档排队、定档、耗时拆分、大响应自己写出 ===== */

test('闸门三档：满了以后空出来的连接先给交互、再普通、最后低档；同档先来先给', async () => {
  const g = new Gate({ caps: { page: 1, sync: 1 }, queueMax: 100, waitMs: 5000 });
  const order = [];
  let release;
  const hold = g.run('page', () => new Promise((r) => { release = r; }));
  const job = (name, prio) => g.run('page', () => { order.push(name); }, prio);
  const all = [job('low-1', 2), job('normal-1', 1), job('user-1', 0), job('low-2', 2), job('user-2', 0), job('normal-2', 1)];
  await sleep(1);
  assert.equal(g.waiting('page'), 6);
  release();
  await hold;
  await Promise.all(all);
  assert.deepEqual(order, ['user-1', 'user-2', 'normal-1', 'normal-2', 'low-1', 'low-2']);
  assert.deepEqual(g.byPrio.page, [2, 2, 2]);
  // 不带档是普通（旧调用照旧）
  await inLane('page', async () => assert.equal(currentPrio(), 1));
});

test('闸门交接：空出来的连接直接记到排队的名下，它醒来之前新来的请求抢不走（并发不多出 1）', async () => {
  const g = new Gate({ caps: { page: 1, sync: 1 }, queueMax: 100, waitMs: 5000 });
  let now = 0;
  let max = 0;
  const job = () => g.run('page', async () => { now += 1; max = Math.max(max, now); await sleep(5); now -= 1; });
  const a = job();
  const b = job();
  await sleep(1);
  assert.equal(g.waiting('page'), 1);
  await a;
  const c = job();
  await Promise.all([b, c]);
  assert.equal(max, 1, `同时最多 ${max} 条`);
  assert.equal(g.inflight.page, 0);
});

test('闸门防饿死：低档等够 2 × AGE_MS 以后排到刚来的交互请求前面', async () => {
  let now = 0;
  const g = new Gate({ caps: { page: 1, sync: 1 }, queueMax: 100, waitMs: 60000 }, () => now);
  const order = [];
  let release;
  const hold = g.run('page', () => new Promise((r) => { release = r; }));
  const low = g.run('page', () => { order.push('low'); }, 2);
  now += 2 * AGE_MS + 1;
  const user = g.run('page', () => { order.push('user'); }, 0);
  await sleep(1);
  release();
  await Promise.all([hold, low, user]);
  assert.deepEqual(order, ['low', 'user']);
  // 没等够：交互的先
  const order2 = [];
  let release2;
  const hold2 = g.run('page', () => new Promise((r) => { release2 = r; }));
  const low2 = g.run('page', () => { order2.push('low'); }, 2);
  now += AGE_MS;
  const user2 = g.run('page', () => { order2.push('user'); }, 0);
  await sleep(1);
  release2();
  await Promise.all([hold2, low2, user2]);
  assert.deepEqual(order2, ['user', 'low']);
});

test('多标签压测（三档）：预取和统计排满时，发件和回执的查询照样先拿到连接，总连接不超 6', async () => {
  const db = fakeDb(6);
  const g = new Gate({ caps: { page: 4, sync: 2 }, queueMax: 400, waitMs: 15000 });
  const gdb = gated(db, g);
  const bg = [];
  for (let i = 0; i < 80; i += 1) bg.push(inRequest(newCost('page', 2), () => gdb.execute({})));
  await sleep(2);
  const t0 = Date.now();
  await inRequest(newCost('page', 0), () => gdb.execute({ ms: 1 }));
  const hi = Date.now() - t0;
  await Promise.all(bg);
  const all = Date.now() - t0;
  assert.ok(hi < all / 4, `交互 ${hi} 毫秒，整批 ${all} 毫秒`);
  assert.ok(db.st.max <= 6);
});

test('定档（K4）：发件和问回执总是交互；X-Covey-Intent 认 user/poll/prefetch；统计、搜索默认低；Covey 小批推送先排、大批让路', () => {
  assert.equal(requestPrio('page', 'POST', '/app/app_x/api/outbox', 'prefetch', undefined), 0);
  assert.equal(requestPrio('page', 'GET', '/api/outbox/op-1', undefined, undefined), 0);
  assert.equal(requestPrio('page', 'GET', '/api/snapshot', 'user', undefined), 0);
  assert.equal(requestPrio('page', 'GET', '/api/snapshot', ' Poll ', undefined), 1);
  assert.equal(requestPrio('page', 'GET', '/api/topics/x/turns', 'prefetch', undefined), 2);
  assert.equal(requestPrio('page', 'GET', '/api/snapshot', undefined, undefined), 1);
  assert.equal(requestPrio('page', 'GET', '/api/snapshot', 'whatever', undefined), 1);
  assert.equal(requestPrio('page', 'GET', '/api/stats', undefined, undefined), 2);
  assert.equal(requestPrio('page', 'GET', '/api/search', undefined, undefined), 1, '搜索（v68）和别的页面请求同档');
  assert.equal(requestPrio('page', 'GET', '/api/search', 'user', undefined), 0, '⌘K 边打边搜按交互');
  assert.equal(requestPrio('page', 'GET', '/api/stats', 'user', undefined), 0, '点了的统计按交互');
  assert.equal(requestPrio('sync', 'GET', '/openapi/sync/inbox', undefined, undefined), 0);
  assert.equal(requestPrio('sync', 'POST', '/app/app_x/openapi/sync/ack', 'prefetch', '999999'), 0);
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/upsert', undefined, '2048'), 0);
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/upsert', undefined, String(BULK_UPSERT_BYTES + 1)), 2);
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/upsert', undefined, undefined), 2, '不知道多大当大批');
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/upsert', 'user', String(4 * 1024 * 1024)), 0, 'Covey 说是交互就是交互');
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/image', undefined, '100'), 1);
  assert.equal(requestPrio('sync', 'POST', '/openapi/sync/blobs/backfill', undefined, '10'), 2);
});

test('请求耗时拆分：排队、跑库按墙钟算（并行的不重复算），查询条数照数；闸门拒收时也收得住', async () => {
  const db = fakeDb(30);
  const g = new Gate({ caps: { page: 2, sync: 1 }, queueMax: 100, waitMs: 5000 });
  const gdb = gated(db, g);
  const cost = newCost('page', 1);
  const t0 = performance.now();
  await inRequest(cost, () => Promise.all([gdb.execute({}), gdb.execute({}), gdb.execute({}), gdb.execute({})]));
  const wall = performance.now() - t0;
  assert.equal(cost.queries, 4);
  assert.ok(cost.dbMs >= 50 && cost.dbMs <= wall + 1, `跑库 ${cost.dbMs.toFixed(1)}，墙钟 ${wall.toFixed(1)}`);
  assert.ok(cost.gateMs >= 20 && cost.gateMs <= wall + 1, `排队 ${cost.gateMs.toFixed(1)}`);
  assert.equal(cost.waiting, 0);
  assert.equal(cost.running, 0);
  const st = serverTiming(process.hrtime.bigint() - 5_000_000n, cost);
  assert.match(st, /^gate;dur=\d+\.\d, db;dur=\d+\.\d;desc="4q", app;dur=\d+\.\d$/u);
  // 拒收：排队计数照样收住
  const tiny = new Gate({ caps: { page: 1, sync: 1 }, queueMax: 0, waitMs: 10 });
  const tdb = gated(fakeDb(20), tiny);
  const c2 = newCost('page', 1);
  await inRequest(c2, async () => {
    const first = tdb.execute({});
    await assert.rejects(tdb.execute({}), GateBusy);
    await first;
  });
  assert.equal(c2.waiting, 0);
  assert.equal(c2.running, 0);
  assert.equal(serverTiming(undefined, undefined), '');
});

/** 假的 Express 响应：记状态码、头和写出的正文 */
function fakeRes() {
  const headers = {};
  return {
    statusCode: 200,
    headers,
    body: null,
    ended: false,
    setHeader(k, v) { headers[k.toLowerCase()] = v; },
    removeHeader(k) { delete headers[k.toLowerCase()]; },
    getHeader(k) { return headers[k.toLowerCase()]; },
    end(b) { this.body = b ?? null; this.ended = true; },
  };
}

test('大响应自己写出：序列化一次成 Buffer，带长度、类型、Server-Timing；null 是 200 空正文（和 Nest 一样）', async () => {
  const payload = { topics: Array.from({ length: 50 }, (_, i) => ({ key: `t${i}`, title: '话题' + i })), cursor: 'c' };
  const res = fakeRes();
  const cost = newCost('page', 1);
  const n = inRequest(cost, () => sendJson({ headers: {} }, res, payload, { t0: process.hrtime.bigint() }));
  assert.equal(res.statusCode, 200);
  assert.ok(Buffer.isBuffer(res.body));
  assert.deepEqual(JSON.parse(res.body.toString('utf8')), payload);
  assert.equal(n, res.body.length);
  assert.equal(res.headers['content-length'], String(res.body.length));
  assert.equal(res.headers['content-type'], 'application/json; charset=utf-8');
  assert.match(res.headers['server-timing'], /gate;dur=.*db;dur=.*app;dur=/u);
  assert.equal(res.headers.etag, undefined, '不要 ETag 的不给');
  const nul = fakeRes();
  sendJson({ headers: {} }, nul, null);
  assert.equal(nul.statusCode, 200);
  assert.equal(nul.body, null);
  assert.equal(nul.headers['content-length'], '0');
});

test('ETag：弱比较，没变回 304 不带正文，变了回 200；* 也算对上', () => {
  const payload = { turns: [{ key: 'a', body: '你好' }], cursor: '2026-12-01T00:00:00.000Z' };
  const first = fakeRes();
  sendJson({ headers: {} }, first, payload, { etag: true });
  const tag = first.headers.etag;
  assert.match(tag, /^W\/"[0-9a-f]+-[A-Za-z0-9_-]{27}"$/u);
  assert.equal(tag, weakEtag(first.body));
  assert.equal(first.headers['cache-control'], 'private, no-cache');
  const again = fakeRes();
  assert.equal(sendJson({ headers: { 'if-none-match': tag } }, again, payload, { etag: true }), 0);
  assert.equal(again.statusCode, 304);
  assert.equal(again.body, null);
  assert.equal(again.headers.etag, tag);
  const changed = fakeRes();
  sendJson({ headers: { 'if-none-match': tag } }, changed, { ...payload, cursor: 'x' }, { etag: true });
  assert.equal(changed.statusCode, 200);
  assert.ok(changed.body.length > 0);
  assert.equal(etagMatches(`"other", ${tag.slice(2)}`, tag), true, '强写法也认');
  assert.equal(etagMatches('*', tag), true);
  assert.equal(etagMatches('', tag), false);
  assert.equal(etagMatches(undefined, tag), false);
});

test('大请求体用完就丢：req.body 拿掉，平台拦截器拿不到', () => {
  const req = { body: { items: [1, 2, 3] } };
  forgetBody(req);
  assert.equal(req.body, undefined);
});

test('参数和小工具：skip、去重、快照版本、哪些写入算快照变了', () => {
  assert.deepEqual(parseSkip('3, 5,3,abc,-1,7.5,9', 64), [3, 5, 9]);
  assert.deepEqual(parseSkip('', 64), []);
  assert.deepEqual(parseSkip(undefined, 64), []);
  assert.equal(parseSkip(Array.from({ length: 100 }, (_, i) => i).join(','), 64).length, 64);
  const items = [{ type: 'turn', key: 'a', rev: '1' }, { type: 'turn', key: 'b', rev: '1' }, { type: 'turn', key: 'a', rev: '2' }];
  assert.deepEqual(lastOfEach(items).map((x) => `${x.key}${x.rev}`), ['b1', 'a2']);
  for (const t of ['project', 'topic', 'turn', 'question']) assert.equal(touchesSnapshot(t, 'k'), true);
  assert.equal(touchesSnapshot('settings', 'asks'), true);
  assert.equal(touchesSnapshot('settings', 'usage'), false);
  assert.equal(touchesSnapshot('collab', 'c'), false);
  assert.equal(touchesSnapshot('login', 'l'), false);
  assert.equal(intParam('30', 1, 200), 30);
  assert.equal(intParam('0', 1, 200), null);
  assert.equal(intParam('201', 1, 200), null);
  assert.equal(intParam('2.5', 1, 200), null);
  assert.equal(intParam(undefined, 1, 200), null);
  assert.equal(numParam('1764547200.5'), 1764547200.5);
  assert.equal(numParam('x'), null);
  assert.equal(numParam(''), null);
});

test('K7 集合哈希（T1082 二期）：和顺序无关（两个在跑的话题换先后不变），增删一个就变；16 位十六进制', () => {
  const a = setHash(['t1', 't9', 'bk', 'p:lead']);
  assert.match(a, /^[0-9a-f]{16}$/u);
  assert.equal(setHash(['t9', 't1', 'p:lead', 'bk']), a, '顺序换了不变');
  assert.notEqual(setHash(['t1', 't9', 'bk']), a, '少一个就变');
  assert.notEqual(setHash(['t1', 't9', 'bk', 'p:lead', 'new']), a, '多一个就变');
  assert.notEqual(setHash(['q1:r1:100']), setHash(['q1:r1:101']), '问题改动时刻变了就变');
  assert.notEqual(setHash(['ab', 'c']), setHash(['a', 'bc']), '分隔符防拼接撞车');
  assert.equal(setHash([]), setHash([]));
});

test('/api/plugins/dirty 长轮询：复用 wake(plugin_dirty) 毫秒唤醒，内存高压自动降级短回', async () => {
  let dirtyRev = 5;
  const db = {
    async execute() {
      return {
        rows: [
          {
            value: {
              rev: `idx-${dirtyRev}`,
              at: '2026-12-09T14:00:00Z',
              data: {
                items: [
                  {
                    id: 'demo-im',
                    workbench: [{ entry_id: 'messages', dirty_rev: dirtyRev }],
                  },
                ],
              },
            },
          },
        ],
      };
    },
  };
  const reads = new SettingsReads(db);

  // 1) 无 since 时立刻返回当前签名与 dirty_revs
  setPressureForTest(() => 'ok');
  const initial = await reads.pluginsDirty('', 15_000);
  assert.equal(initial.rev, 'd:demo-im/messages=5');
  assert.deepEqual(initial.dirty_revs, { 'demo-im/messages': 5 });
  assert.equal(initial.changed, false);
  assert.equal(initial.waited, false);
  assert.equal(initial.degraded, false);

  // 2) 带相同 since 时挂起等待，被 wake('plugin_dirty') 立刻唤醒
  const t0 = Date.now();
  const pending = reads.pluginsDirty(initial.rev, 5_000);
  await sleep(30);
  assert.equal(heldNow('plugin_dirty'), 1);
  assert.equal(canHold('plugin_dirty'), true);
  dirtyRev = 6;
  wake('plugin_dirty');
  const woke = await pending;
  assert.ok(Date.now() - t0 < 1500, '应由 wake(plugin_dirty) 立即唤醒而非等满超时');
  assert.equal(woke.changed, true);
  assert.equal(woke.waited, true);
  assert.equal(woke.rev, 'd:demo-im/messages=6');
  assert.equal(heldNow('plugin_dirty'), 0);

  // 3) 内存高压时绝不挂起，立刻返回 degraded=true, waited=false 让前端回退 10 秒轮询
  setPressureForTest(() => 'high');
  try {
    const t1 = Date.now();
    const deg = await reads.pluginsDirty(woke.rev, 15_000);
    assert.ok(Date.now() - t1 < 200);
    assert.equal(deg.changed, false);
    assert.equal(deg.waited, false);
    assert.equal(deg.degraded, true);
    assert.equal(heldNow('plugin_dirty'), 0);
  } finally {
    setPressureForTest(() => 'ok');
  }

  // 4) extractPluginDirty 空/无 dirty_rev 时退回 index rev
  const onlyIdx = extractPluginDirty({ rev: 'r99', at: '', data: { items: [{ id: 'p', workbench: [{ entry_id: 'e' }] }] } });
  assert.equal(onlyIdx.rev, 'i:r99');
  assert.deepEqual(onlyIdx.dirty_revs, {});

  // 5) 增量 chat_ids 与 badge_changed：仅变更会话命中、角标未变时 badge_changed=false、仅角标变时毫秒唤醒且 chat_ids=[]
  let dirtyRev2 = 10;
  let badgeRev2 = 1;
  let badgeText = '3';
  let dirtyLog2 = [{ rev: 10, chats: ['c_init'] }];
  const db2 = {
    async execute() {
      return {
        rows: [{
          value: {
            rev: `idx-${dirtyRev2}-${badgeRev2}`,
            at: '2026-12-10T02:00:00Z',
            data: {
              items: [{
                id: 'demo-im',
                workbench: [{
                  entry_id: 'messages',
                  dirty_rev: dirtyRev2,
                  badge_rev: badgeRev2,
                  badge: badgeText ? { text: badgeText, tone: 'fail' } : undefined,
                  dirty_log: dirtyLog2,
                }],
              }],
            },
          },
        }],
      };
    },
  };
  const reads2 = new SettingsReads(db2);
  const baseSnap = await reads2.pluginsDirty('', 0);
  assert.equal(baseSnap.badge_changed, false);
  assert.deepEqual(baseSnap.chat_ids, []);

  // 静音群消息到达：dirty_rev 递增但 badge 不变
  dirtyRev2 = 11;
  dirtyLog2 = [{ rev: 10, chats: ['c_init'] }, { rev: 11, chats: ['c_muted_1'] }];
  const mutedDelta = await reads2.pluginsDirty(baseSnap.rev, 0);
  assert.equal(mutedDelta.changed, true);
  assert.equal(mutedDelta.badge_changed, false);
  assert.equal(mutedDelta.full_refresh, false);
  assert.deepEqual(mutedDelta.chat_ids, ['c_muted_1']);
  assert.deepEqual(mutedDelta.chat_ids_by_entry, { 'demo-im/messages': ['c_muted_1'] });

  // 仅角标变化（如本地消红点）：dirty_rev 不变但 badge_rev 变化，长轮询毫秒唤醒且 chat_ids=[]
  const waitBadge = reads2.pluginsDirty(mutedDelta.rev, 5_000);
  await sleep(30);
  badgeRev2 = 2;
  badgeText = '2';
  wake('plugin_dirty');
  const badgeWoke = await waitBadge;
  assert.equal(badgeWoke.changed, true);
  assert.equal(badgeWoke.waited, true);
  assert.equal(badgeWoke.badge_changed, true);
  assert.deepEqual(badgeWoke.chat_ids, []);
  assert.equal(badgeWoke.full_refresh, false);

  // 日志截断或通配 all=true：回落 full_refresh=true
  dirtyRev2 = 25;
  dirtyLog2 = [{ rev: 25, chats: ['c_x'] }];
  const truncated = await reads2.pluginsDirty(badgeWoke.rev, 0);
  assert.equal(truncated.full_refresh, true);
});

test('32 MiB 热门缩略图 LRU 缓存与 OUTBOX_STEP_MS=100、addOutboxAndWait 守卫', async () => {
  const { ThumbLruCache, THUMB_CACHE_MAX_BYTES } = await import('../server/modules/workbench/workbench.thumb-cache.ts');
  const { OUTBOX_STEP_MS } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { memory } = await import('../server/modules/workbench/workbench.guard.ts');

  assert.equal(OUTBOX_STEP_MS, 100);
  assert.equal(THUMB_CACHE_MAX_BYTES, 32 * 1024 * 1024);

  const lru = new ThumbLruCache(10);
  const now = 1_700_000_000_000;
  lru.set('a', 'image/webp', Buffer.from('12345'), now + 60_000, now);
  lru.set('b', 'image/webp', Buffer.from('67890'), now + 60_000, now);
  assert.equal(lru.stats().bytes, 10);
  // 访问 a 将其移到队尾，随后写入 c 淘汰最久未用的 b
  assert.deepEqual(lru.get('a', now)?.data, Buffer.from('12345'));
  lru.set('c', 'image/webp', Buffer.from('abcde'), now + 60_000, now);
  assert.equal(lru.get('b', now), null);
  assert.deepEqual(lru.get('a', now)?.data, Buffer.from('12345'));
  assert.deepEqual(lru.get('c', now)?.data, Buffer.from('abcde'));
  // 过期不返回
  assert.equal(lru.get('a', now + 60_001), null);
  // 内存压力非 ok 时自动清空缓存
  const origPressure = memory.pressure.bind(memory);
  memory.pressure = () => 'high';
  try {
    assert.equal(lru.get('c', now), null);
    assert.equal(lru.stats().count, 0);
  } finally {
    memory.pressure = origPressure;
  }
});

test('缩略图缓存：大图另有 8 MiB 小预算、先挤大图不挤头像；查重延期跟着延；命中、没命中、淘汰都记数；命中标 memory', async () => {
  const { ThumbLruCache, THUMB_CACHE_LARGE_ENTRY_BYTES, THUMB_CACHE_LARGE_MAX_BYTES, THUMB_CACHE_ENTRY_MAX_BYTES } = await import('../server/modules/workbench/workbench.thumb-cache.ts');
  assert.equal(THUMB_CACHE_LARGE_ENTRY_BYTES, 64 * 1024);
  assert.equal(THUMB_CACHE_LARGE_MAX_BYTES, 8 * MIB);
  assert.equal(THUMB_CACHE_ENTRY_MAX_BYTES, 256 * 1024);
  const now = 1_700_000_000_000;
  const exp = now + 60_000;
  // 总预算 4 MiB、大图预算 512 KiB（构造参数缩小，好看清“大图只挤大图”）
  const lru = new ThumbLruCache(4 * MIB, 512 * 1024);
  const big = (n) => Buffer.alloc(THUMB_CACHE_LARGE_ENTRY_BYTES + 1, n);
  const small = (n) => Buffer.alloc(4 * 1024, n);
  for (let i = 0; i < 20; i += 1) lru.set(`s${i}`, 'image/webp', small(i), exp, now);
  for (let i = 0; i < 9; i += 1) lru.set(`b${i}`, 'image/webp', big(i), exp, now);
  const st = lru.stats();
  assert.ok(st.largeBytes <= 512 * 1024, `大图合起来不超过它的预算（${st.largeBytes}）`);
  assert.equal(st.count, 20 + 7, '512 KiB 装得下 7 张 64 KiB+1 的大图，最早的两张被挤掉');
  assert.equal(lru.get('b0', now), null);
  assert.equal(lru.get('b1', now), null);
  for (let i = 0; i < 20; i += 1) assert.ok(lru.get(`s${i}`, now), `头像 s${i} 没被大图挤掉`);
  // 刚用过的大图往后排：再放一张大图挤掉的是最久没用的 b3，不是刚取过的 b2
  assert.ok(lru.get('b2', now));
  lru.set('b9', 'image/webp', big(9), exp, now);
  assert.equal(lru.get('b3', now), null);
  assert.ok(lru.get('b2', now));
  // 超过单图上限的不进
  lru.set('huge', 'image/webp', Buffer.alloc(THUMB_CACHE_ENTRY_MAX_BYTES + 1), exp, now);
  assert.equal(lru.get('huge', now), null);
  // 命中给出来源 memory
  assert.equal(lru.get('s0', now)?.source, 'memory');
  // 查重延期：只往后延，不往前缩
  lru.extend(['s1', 'nope'], exp + 3_600_000);
  lru.extend(['s1'], exp - 1);
  assert.equal(lru.get('s1', exp + 1)?.source, 'memory', '延过的到原来的时刻还在');
  assert.equal(lru.get('s2', exp + 1), null, '没延的到点就失效');
  // 删一张大图，大图预算跟着减
  const before = lru.stats().largeBytes;
  lru.delete('b9');
  assert.equal(lru.stats().largeBytes, before - big(9).length);
  const counted = lru.stats();
  assert.ok(counted.hits > 0 && counted.misses > 0 && counted.evictions >= 3, JSON.stringify(counted));
  // 总预算满了按最久没用淘汰，大图小图一样
  const tiny = new ThumbLruCache(10, 10);
  tiny.set('x', 'image/webp', Buffer.from('12345'), exp, now);
  tiny.set('y', 'image/webp', Buffer.from('67890'), exp, now);
  tiny.set('z', 'image/webp', Buffer.from('abcde'), exp, now);
  assert.equal(tiny.get('x', now), null);
  assert.equal(tiny.stats().bytes, 10);
  tiny.clear();
  assert.deepEqual([tiny.stats().count, tiny.stats().bytes, tiny.stats().largeBytes], [0, 0, 0]);
});

test('取缩略图合批：同一 id 同时来只查一次；在查的满 2 条时新来的排着、前一条回来一起查；一条最多 64 个；查失败同批都拿到错', async () => {
  const { ThumbLookup, THUMB_LOOKUP_BATCH, THUMB_LOOKUP_INFLIGHT, imageTiming } = await import('../server/modules/workbench/workbench.images.read.ts');
  assert.equal(THUMB_LOOKUP_BATCH, 64);
  assert.equal(THUMB_LOOKUP_INFLIGHT, 2);
  const calls = [];
  let inflight = 0;
  let peak = 0;
  const release = [];
  const lookup = new ThumbLookup(async (ids) => {
    calls.push([...ids]);
    inflight += 1;
    peak = Math.max(peak, inflight);
    await new Promise((r) => release.push(r));
    inflight -= 1;
    return ids.filter((id) => !id.startsWith('missing')).map((id) => ({ id, mime: 'image/webp', path: null, data: Buffer.from(id).toString('base64'), expired: false, exp_sec: 1 }));
  });
  const first = lookup.get('a');
  const again = lookup.get('a');
  assert.equal(first, again, '同一个 id 共用一个结果');
  const second = lookup.get('b');
  assert.deepEqual(calls, [['a'], ['b']], '前两条马上查（不额外等）');
  // 两条在查：再来 100 个（含重复、含没有的）都排着
  const ids = Array.from({ length: 100 }, (_, i) => `c${i}`);
  const rest = [...ids, 'c0', 'missing-1'].map((id) => lookup.get(id));
  assert.equal(calls.length, 2, '满两条时新来的先排着');
  release.shift()();
  await first;
  await new Promise((r) => setImmediate(r));
  assert.equal(calls.length, 3);
  assert.equal(calls[2].length, 64, '一条最多 64 个');
  release.shift()();
  await second;
  await new Promise((r) => setImmediate(r));
  assert.equal(calls.length, 4);
  assert.deepEqual(calls[3], [...ids.slice(64), 'missing-1'], '剩下的（去重后）一条查完');
  while (release.length) release.shift()();
  const rows = await Promise.all(rest);
  assert.equal(rows[0]?.id, 'c0');
  assert.equal(rows[100]?.id, 'c0', '重复的 c0 拿到同一行');
  assert.equal(rows[101], null, '库里没有的给 null');
  assert.ok(peak <= THUMB_LOOKUP_INFLIGHT, `同时在查不超过 2 条（实际 ${peak}）`);
  assert.equal(lookup.queries, 4);
  assert.equal(lookup.ids, 2 + 101);

  // 查库失败：同批的都拿到这个错，下一次照常再查
  let fail = true;
  const batches = [];
  let open;
  const flaky = new ThumbLookup(async (batch) => {
    batches.push([...batch]);
    if (batch[0] === 'w') await new Promise((r) => { open = r; });
    if (fail) throw new Error('服务端忙，稍后再试');
    return batch.map((id) => ({ id, mime: 'image/png', path: null, data: '', expired: false, exp_sec: 1 }));
  }, 64, 1);
  const blocker = flaky.get('w');
  const bad = [flaky.get('x'), flaky.get('y')];
  open();
  await assert.rejects(blocker, /服务端忙/u);
  await assert.rejects(bad[0], /服务端忙/u);
  await assert.rejects(bad[1], /服务端忙/u);
  assert.deepEqual(batches, [['w'], ['x', 'y']]);
  fail = false;
  assert.equal((await flaky.get('x'))?.id, 'x');

  // Server-Timing：带上这次从哪拿到的
  assert.match(imageTiming(process.hrtime.bigint(), 'memory'), /app;dur=[\d.]+, img;desc=memory$/u);
});

test('批量传缩略图：32 KiB 以内的一条语句直接进库、不碰文件存储；大的最多 6 张并发传文件存储，再一条语句写路径；都进热缓存', async () => {
  const { writeThumbs, mapLimit, keepThumbInDb, INLINE_THUMB_MAX_BYTES, BLOB_PUT_CONCURRENCY } = await import('../server/modules/workbench/workbench.images.write.ts');
  const { ThumbLruCache } = await import('../server/modules/workbench/workbench.thumb-cache.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  assert.equal(INLINE_THUMB_MAX_BYTES, 32 * 1024);
  assert.equal(BLOB_PUT_CONCURRENCY, 6);

  const queries = [];
  const db = { execute: async (q) => { queries.push(dialect.sqlToQuery(q)); return []; } };
  let inflight = 0;
  let peak = 0;
  const puts = [];
  const store = {
    async put(path) { inflight += 1; peak = Math.max(peak, inflight); puts.push(path); await sleep(15); inflight -= 1; return '/' + path; },
    async get() { return null; },
    async remove() { return undefined; },
  };
  const blobs = new BlobPlace(store);
  const cache = new ThumbLruCache();
  const exp = Date.now() + 3600_000;
  const at = new Date(exp).toISOString();
  const mk = (i, bytes) => ({ id: i.toString(16).padStart(32, '0'), mime: 'image/webp', w: 96, h: 96, data: Buffer.alloc(bytes, i), at, expiresAtMs: exp });
  const small = [1, 2, 3].map((i) => mk(i, 4 * 1024));
  const edge = mk(4, INLINE_THUMB_MAX_BYTES);
  const large = [5, 6, 7, 8, 9, 10, 11, 12].map((i) => mk(i, INLINE_THUMB_MAX_BYTES + 1));
  const items = [small[0], ...large.slice(0, 4), small[1], edge, ...large.slice(4), small[2]];
  const t0 = Date.now();
  const uploaded = await writeThumbs(db, blobs, cache, items);
  const took = Date.now() - t0;
  assert.deepEqual(uploaded, items.map((it) => it.id), '全部写好，顺序同传上来的');
  assert.equal(puts.length, large.length, '只有超过 32 KiB 的进文件存储');
  assert.ok(puts.every((p) => /-thumb\.webp$/u.test(p)));
  assert.ok(peak > 1 && peak <= BLOB_PUT_CONCURRENCY, `并发传，最多 6 张（实际 ${peak}）`);
  assert.ok(took < large.length * 15, `不是逐张串行（${took} ms）`);
  assert.equal(queries.length, 2, '一条写路径、一条写字节，不逐张写库');
  const pathSql = queries.find((q) => q.sql.includes('thumb_path'));
  const byteaSql = queries.find((q) => q.sql.includes('thumb_data') && !q.sql.includes('thumb_path'));
  assert.ok(pathSql && /jsonb_to_recordset/u.test(pathSql.sql));
  assert.ok(byteaSql && /jsonb_to_recordset/u.test(byteaSql.sql));
  const byteaRows = JSON.parse(byteaSql.params[0]);
  assert.deepEqual(byteaRows.map((r) => r.id).sort(), [...small, edge].map((it) => it.id).sort(), '小图连同正好 32 KiB 的进库');
  assert.equal(Buffer.from(byteaRows[0].b64, 'base64').length, 4 * 1024);
  for (const it of items) assert.ok(cache.get(it.id), `${it.id} 在热缓存里`);

  // 文件存储连不上：大的也退回库里，一条语句写完
  queries.length = 0;
  const down = new BlobPlace({ async put() { throw new Error('ETIMEDOUT'); }, async get() { return null; }, async remove() { return undefined; } }, () => undefined);
  const got = await writeThumbs(db, down, new ThumbLruCache(), large.slice(0, 2));
  assert.deepEqual(got, large.slice(0, 2).map((it) => it.id));
  assert.equal(queries.length, 1);
  assert.equal(JSON.parse(queries[0].params[0]).length, 2);

  // 自托管（没有文件存储）：全部一条语句进库
  queries.length = 0;
  assert.equal((await writeThumbs(db, new BlobPlace(null), new ThumbLruCache(), items)).length, items.length);
  assert.equal(queries.length, 1);

  // 只在文件存储里的小图读过一次后补进库；大的不补
  queries.length = 0;
  await keepThumbInDb(db, small[0].id, small[0].data);
  await keepThumbInDb(db, large[0].id, large[0].data);
  assert.equal(queries.length, 1);
  assert.match(queries[0].sql, /update images set thumb_data = decode\(/u);
  assert.match(queries[0].sql, /thumb_data is null and thumb_path is not null/u);

  // mapLimit：结果和输入一一对应
  assert.deepEqual(await mapLimit([3, 1, 2], 2, async (n) => { await sleep(n); return n * 10; }), [30, 10, 20]);
  assert.deepEqual(await mapLimit([], 6, async (n) => n), []);
});

test('过期图片先删行再删文件：清理删文件时同一张图重传，新行引用的对象都在；新路径顶掉的旧对象删掉', async () => {
  const { storeBlob, writePath, writeThumbs, sweepExpired, INLINE_THUMB_MAX_BYTES } = await import('../server/modules/workbench/workbench.images.write.ts');
  const { ThumbLruCache } = await import('../server/modules/workbench/workbench.thumb-cache.ts');
  const { SCHEMA } = await import('../server/selfhost/schema.ts');
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const pg = new PGlite();
  await pg.waitReady;
  try {
    // 妙搭的库：自托管的表加上文件存储的路径列（web/deploy/miaoda/migrations/20261127-t876-blobs.sql）
    await pg.exec(`${SCHEMA.join(';\n')};\nalter table images add column thumb_path text;\nalter table images add column full_path text;`);
    const dialect = new PgDialect();
    const db = { execute: (q) => { const { sql: text, params } = dialect.sqlToQuery(q); return pg.query(text, params); } };
    const objects = new Set();
    let whileRemoving = null; // 文件存储删文件那一刻插进来的事
    const store = {
      async put(path) { objects.add(path); return path; },
      async get(path) { return objects.has(path) ? Buffer.from('x') : null; },
      async remove(paths) {
        const run = whileRemoving;
        whileRemoving = null;
        if (run) await run();
        for (const p of paths) objects.delete(p);
      },
    };
    const blobs = new BlobPlace(store);
    const id = 'ab'.repeat(16);
    const past = new Date(Date.now() - 3600_000).toISOString();
    const later = new Date(Date.now() + 3600_000).toISOString();
    const upload = async (v, at, data = Buffer.from(v)) => {
      const path = await storeBlob(blobs, id, v, 'image/webp', data);
      assert.ok(await writePath(db, blobs, { id, mime: 'image/webp', w: 1, h: 1, at }, v, path));
      return path;
    };
    const row = async () => (await pg.query('select thumb_path, full_path, expires_at > now() as live from images where id = $1', [id])).rows[0];
    const intact = async () => {
      const r = await row();
      return !!r && [r.thumb_path, r.full_path].filter(Boolean).every((p) => objects.has(p));
    };

    // 一张已过期的图，清理删它的文件时又整张传上来
    const oldThumb = await upload('thumb', past);
    const oldFull = await upload('full', past);
    whileRemoving = async () => { await upload('thumb', later); await upload('full', later); };
    await sweepExpired(db, blobs);
    assert.equal((await row())?.live, true, '重传的那张留着');
    assert.ok(await intact(), '库里这一行引用的对象都在（以前路径固定，这里删掉的正是重传的，一直 404）');
    assert.ok(!objects.has(oldThumb) && !objects.has(oldFull), '过期那一代的对象删掉了');
    assert.equal(objects.size, 2);

    // 过期后先重传缩略图、再清理：行续了期就不删，原图那份还被它引用、不删；被顶掉的旧缩略图删掉
    await pg.query('update images set expires_at = $1 where id = $2', [past, id]);
    const { thumb_path: before } = await row();
    await upload('thumb', later);
    await sweepExpired(db, blobs);
    assert.ok(await intact());
    assert.ok(!objects.has(before), '顶掉的旧缩略图删掉，不留没人引用的对象');
    assert.equal(objects.size, 2);

    // 一批大缩略图（进文件存储）再传一遍：一条语句写路径，顶掉的旧对象一并删掉
    const big = (n) => ({ id: n.toString(16).padStart(32, '0'), mime: 'image/webp', w: 1, h: 1, data: Buffer.alloc(INLINE_THUMB_MAX_BYTES + 1, n), at: later, expiresAtMs: Date.now() + 3600_000 });
    const batch = [big(1), big(2)];
    assert.deepEqual(await writeThumbs(db, blobs, new ThumbLruCache(), batch), batch.map((it) => it.id));
    assert.equal(objects.size, 4);
    assert.deepEqual(await writeThumbs(db, blobs, new ThumbLruCache(), batch), batch.map((it) => it.id));
    assert.equal(objects.size, 4, '旧的两份删掉了');
    const paths = (await pg.query('select thumb_path from images where id = any($1)', [batch.map((it) => it.id)])).rows.map((r) => r.thumb_path);
    assert.ok(paths.every((p) => objects.has(p)));
  } finally {
    await pg.close();
  }
});

/** drizzle 的 sql 拼成文字（只认它的文字片段，参数写成 ?），给假库按语句分辨 */
const sqlText = (q) => (q?.queryChunks ?? []).map((c) => (Array.isArray(c?.value) ? c.value.join('') : c?.queryChunks ? sqlText(c) : '?')).join('');

test('v91 建单等回执：只读 plugin_op 去重只看最近一段 seq；刚建的单第一次不查库，被回执叫醒才查', async () => {
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const seen = [];
  let acked = false;
  const db = {
    execute(q) {
      const text = sqlText(q);
      seen.push(text);
      if (text.includes('insert into outbox')) return Promise.resolve([{ seq: 7, op_id: 'op-91', state: 'new' }]);
      if (text.includes('from outbox where op_id in')) {
        return Promise.resolve([{ op_id: 'op-91', kind: 'plugin_op', state: acked ? 'done' : 'new', message: '', action: 'im_messages' }]);
      }
      return Promise.resolve([]);
    },
  };
  const store = new OutboxStore(db);
  const req = { op_id: 'op-91', kind: 'plugin_op', payload: { action: 'im_messages', plugin_id: 'demo', chat_id: 'c1', limit: 30 } };
  const pending = store.addOutboxAndWait(req, 2000);
  await sleep(60);
  assert.equal(seen.length, 2, `建单只有去重和写入两条：${JSON.stringify(seen)}`);
  assert.match(seen[0], /seq > \(select coalesce\(max\(seq\), 0\) from outbox\) - \?/u, '去重只看最近一段，不扫整张表');
  assert.match(seen[1], /insert into outbox/u);
  acked = true;
  wake('ack');
  const got = await pending;
  assert.equal(got.state, 'done');
  assert.equal(seen.filter((t) => t.includes('from outbox where op_id in')).length, 1, '被叫醒才查一次');
});
