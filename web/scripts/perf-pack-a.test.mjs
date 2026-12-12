// 包 A 性能优化回归测试：快照与专项大字段瘦身、topics 去历史 LATERAL 回表、turns 原生 room_at 列与索引、
// 大厅分页瘦身与 CTE 合并、辅助接口 ETag/低优先级、压力早退 waited:false、自托管静态压缩与会话缓存、前端增量游标保护与并行起跑。
// 跑：npm run test:perf-pack-a
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { brotliCompressSync, brotliDecompressSync, gunzipSync, gzipSync } from 'node:zlib';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { sql } from 'drizzle-orm';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { SnapshotReads } from '../server/modules/workbench/workbench.snapshot.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { RoomReadStore, snapshotRoomReadSql } from '../server/modules/workbench/workbench.room-read.ts';
import { requestPrio, PRIO_INTERACTIVE, PRIO_LOW } from '../server/modules/workbench/workbench.guard.ts';
import * as Wake from '../server/modules/workbench/workbench.wake.ts';
import * as AuthLogic from '../server/selfhost/auth.logic.ts';
import * as SnapCache from '../client/src/data/snapCache.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(WEB, rel), 'utf8');

async function makeDb() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  let queryCount = 0;
  const db = {
    resetCount() { queryCount = 0; },
    get count() { return queryCount; },
    execute(query) {
      queryCount += 1;
      const { sql: q, params } = dialect.sqlToQuery(query);
      return pg.query(q, params);
    },
  };
  return { pg, db, dialect };
}

function fakeStorage() {
  const m = new Map();
  return {
    m,
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => m.get(k) ?? null,
    setItem: (k, v) => void m.set(k, String(v)),
    removeItem: (k) => void m.delete(k),
  };
}

test('1. compact=1 剥离专项 6 个详情大字段与 gaps，/api/projects/:key 与 withDetail 按需补齐', async () => {
  const { pg, db } = await makeDb();
  try {
    const now = Math.floor(Date.now() / 1000);
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, ver, data, updated_at) VALUES ($1, $2, '在做', 'r1', 100, $3::jsonb, $4)",
      [
        'p-heavy',
        '重专项',
        JSON.stringify({
          title: '重专项',
          goal: '核心目标',
          status: '在做',
          lead_topic_key: 'lead-1',
          updated_at: now,
          memory: [{ id: 'm1', text: '记忆 1' }],
          library: [{ name: 'doc.md' }],
          checklist: [{ id: 'c1', criterion: '通过验收', topic: 't1', needs: [], evidence: 'ok', gap: '', state: 'open', at: now }],
          milestones: [{ id: 'ms1', at: now, kind: 'milestone', text: '里程碑 1' }],
          decisions: [{ id: 'd1', at: now, kind: 'note', text: '决定 1' }],
          actions: [{ id: 'a1', title: '动作 1', note: '推进中', items: ['c1'], topics: ['t1'], state: 'open', at: now }],
          topic_keys: ['t1', 't2', 't3'],
          background: '很长的专项背景说明',
          gaps: [{ id: 'g1', thread: 't1', text: '缺口 1', at: now }],
        }),
        now,
      ],
    );

    const snaps = new SnapshotReads(db);
    const compact = await snaps.snapshotFor(null, { compact: true });
    const cp = compact.projects.find((p) => p.key === 'p-heavy');
    assert.ok(cp);
    assert.equal(cp.checklist, undefined, 'compact=1 必须剥离 checklist');
    assert.equal(cp.milestones, undefined, 'compact=1 必须剥离 milestones');
    assert.equal(cp.actions, undefined, 'compact=1 必须剥离 actions');
    assert.equal(cp.decisions, undefined, 'compact=1 必须剥离 decisions');
    assert.equal(cp.background, undefined, 'compact=1 必须剥离 background');
    assert.equal(cp.gaps, undefined, 'compact=1 必须剥离 gaps');
    assert.deepEqual(cp.topic_keys, [], 'compact=1 必须剥离 topic_keys');
    assert.equal(cp.memory_count, 1);
    assert.equal(cp.library_count, 1);

    // 非 compact（旧调用）仍保留完整字段
    const full = await snaps.snapshotFor(null, { compact: false });
    const fp = full.projects.find((p) => p.key === 'p-heavy');
    assert.equal(fp.checklist?.length, 1);
    assert.equal(fp.actions?.length, 1);
    assert.equal(fp.background, '很长的专项背景说明');

    // /api/projects/:key、withDetail 与 ProjectBriefOne 接线检查
    const qsvc = readWeb('server/modules/workbench/workbench.query.service.ts');
    assert.match(qsvc, /checklistOf\(d\.checklist\)/u, '/api/projects/:key 必须返回 checklist');
    assert.match(qsvc, /actionsOf\(d\.actions\)/u, '/api/projects/:key 必须返回 actions');
    assert.match(qsvc, /backgroundOf\(d\.background\)/u, '/api/projects/:key 必须返回 background');
    const useProj = readWeb('client/src/hooks/use-project.ts');
    assert.match(useProj, /checklist:/u, 'withDetail 必须合并 checklist 等详情字段');
    const briefOne = readWeb('client/src/cv/ProjectBriefOne.tsx');
    assert.match(briefOne, /briefOf\(full, snap, now\)/u, 'ProjectBriefOne 必须将合并详情后的 full 传给 briefOf');
  } finally {
    await pg.close();
  }
});

test('2. turns 原生 room_at 列与索引消除全表扫描，且支持历史 NULL 行兜底与懒回填', async () => {
  const { pg, db, dialect } = await makeDb();
  try {
    const cols = await pg.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'turns' AND column_name = 'room_at'");
    assert.equal(cols.rows.length, 1, 'turns 必须有原生 room_at 列');
    const idxs = await pg.query("SELECT indexname FROM pg_indexes WHERE tablename = 'turns'");
    const idxNames = new Set(idxs.rows.map((r) => r.indexname));
    assert.ok(idxNames.has('idx_turns_room_at_col'), '必须建立原生 room_at 索引 idx_turns_room_at_col');
    assert.ok(idxNames.has('idx_turns_room_at_null'), '必须建立未回填部分索引 idx_turns_room_at_null');

    const t0 = 1_765_500_000;
    await pg.query(
      "INSERT INTO topics(key, title, state, unseen, rev, ver, data, updated_at) VALUES ('butler', '管家', '空闲', false, 'r', 1, $1::jsonb, $2)",
      [JSON.stringify({ kind: 'butler' }), t0],
    );
    const rows = [];
    for (let i = 1; i <= 3000; i += 1) {
      const at = t0 + i;
      rows.push([`butler:${i}`, 'butler', i, i % 2 ? 'agent' : 'owner', JSON.stringify({ started_at: at - 1, ended_at: at, room_at: at, feed_scopes: ['butler', 'activity'] }), at]);
    }
    for (let i = 0; i < rows.length; i += 500) {
      const chunk = rows.slice(i, i + 500);
      const vals = chunk.map((_, j) => `($${j * 6 + 1}, $${j * 6 + 2}, $${j * 6 + 3}, $${j * 6 + 4}, 'done', 'b', 'r', $${j * 6 + 5}::jsonb, $${j * 6 + 6})`);
      await pg.query(`INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data, room_at) VALUES ${vals.join(',')}`, chunk.flat());
    }
    // 插入 1 条未回填的 NULL 历史行（时间戳高于水位）
    const watermark = t0 + 2990;
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data, room_at) VALUES ('butler:null1', 'butler', 4000, 'agent', 'done', '未回填行', 'r', $1::jsonb, NULL)",
      [JSON.stringify({ started_at: watermark + 50, ended_at: watermark + 60, feed_scopes: ['butler', 'activity'] })],
    );
    await pg.query("INSERT INTO room_read_state(room_key, turn_key, read_at) VALUES ('butler', '', $1), ('activity', '', $1)", [watermark]);
    await pg.exec('ANALYZE');

    const snaps = new SnapshotReads(db, new RoomReadStore(db));
    const snap = await snaps.snapshotFor(null, { compact: true });
    // 水位 2990 之后 2991..2999 奇数共 5 条 agent + 1 条 NULL 行 = 6 条
    assert.equal(snap.room_unread?.butler, 6, '必须同时命中原生 room_at 行与未回填 NULL 历史行');

    // 验证 RoomReadStore / backfill helper 可幂等回填 NULL 行
    const rrMod = await import('../server/modules/workbench/workbench.room-read.ts');
    assert.equal(typeof rrMod.backfillTurnsRoomAt, 'function', '应提供幂等回填 backfillTurnsRoomAt');
    assert.equal(typeof rrMod.turnRoomAtOf, 'function', '应提供纯函数 turnRoomAtOf');
    const filled = await rrMod.backfillTurnsRoomAt(db, 100);
    assert.equal(filled, 1);
    const nullLeft = await pg.query('SELECT count(*)::int as n FROM turns WHERE room_at IS NULL');
    assert.equal(nullLeft.rows[0].n, 0);
    await pg.exec('ANALYZE');

    // 执行计划必须走索引（不含 Seq Scan on turns）
    const q = dialect.sqlToQuery(
      sql`with head as (select 'butler'::text as butler_key), hit as (select false as ok) select ${snapshotRoomReadSql(sql.raw('not (select ok from hit)'), true, true)}`,
    );
    const plan = await pg.query(`EXPLAIN (ANALYZE, FORMAT JSON) ${q.sql}`, q.params);
    const turnsNodes = [];
    const walk = (n) => {
      if (n['Relation Name'] === 'turns') turnsNodes.push(n['Node Type']);
      for (const c of n.Plans ?? []) walk(c);
    };
    walk(plan.rows[0]['QUERY PLAN'][0].Plan);
    assert.ok(turnsNodes.length > 0 && !turnsNodes.includes('Seq Scan'), `turns 不得全表顺序扫，实际计划：${turnsNodes.join(', ')}`);
  } finally {
    await pg.close();
  }
});

test('3. compact=1 消除静止历史话题 LATERAL 回表并支持首屏轻摘要', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = 1_765_600_000;
    const cols = await pg.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'topics' AND column_name = 'latest_summary'");
    assert.equal(cols.rows.length, 1, 'topics 必须有 latest_summary 列');

    await pg.query(
      "INSERT INTO topics(key, title, state, unseen, rev, ver, data, updated_at, latest_summary) VALUES ($1, $2, '在做', false, 'r', 1, $3::jsonb, $4, $5::jsonb)",
      ['active-1', '活跃话题', JSON.stringify({ state: '在做', tone: 'running' }), t0 + 100, JSON.stringify({ body: '活跃摘要', role: 'agent', status: 'running', key: 'active-1:1', job_id: '42' })],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, ver, data, room_at) VALUES ('active-1:1', 'active-1', 1, 'agent', 'running', '正在执行中', 'u1', 2, $1::jsonb, $2)",
      [JSON.stringify({ job_id: '42' }), t0 + 100],
    );
    await pg.query(
      "INSERT INTO topics(key, title, state, unseen, rev, ver, data, updated_at, latest_summary) VALUES ($1, $2, '做完', false, 'r', 1, $3::jsonb, $4, $5::jsonb)",
      ['quiet-1', '历史话题', JSON.stringify({ state: '做完', tone: 'done' }), t0 - 10, JSON.stringify({ body: '轻摘要内容'.repeat(25), role: 'agent', status: 'done', key: 'quiet-1:1' })],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, ver, data, room_at) VALUES ('quiet-1:1', 'quiet-1', 1, 'agent', 'done', '原表长正文', 'u2', 2, $1::jsonb, $2)",
      [JSON.stringify({ job_id: '99' }), t0 - 10],
    );

    const snaps = new SnapshotReads(db);
    const compact = await snaps.snapshotFor(null, { compact: true });
    const q1 = compact.topics.find((t) => t.key === 'quiet-1');
    const act = compact.topics.find((t) => t.key === 'active-1');
    assert.ok(q1 && act);
    assert.equal(q1.latest_key, undefined, 'compact=1 静止历史话题不带 latest_key');
    assert.ok(q1.latest.length > 0 && q1.latest.length <= 80, `静止历史话题应由 latest_summary 提供 <=80 字轻摘要，实际：${q1.latest.length}`);
    assert.equal(act.latest_key, 'active-1:1', '活跃话题保留完整 latest_key');
    assert.equal(act.latest_job_id, '42');

    const snapSrc = readWeb('server/modules/workbench/workbench.snapshot.ts');
    assert.match(snapSrc, /not\s*\(\$\{(?:sql\.raw\()?QUIET_TOPIC\)?\}\)/u, 'compact=1 的 LATEST_OWN LATERAL 必须按 not(QUIET_TOPIC) 门控跳过历史话题回表');
  } finally {
    await pg.close();
  }
});

test('4. /api/room 首屏收到 40 轮、已完成轮次仅带步骤计数并支持单轮步骤直查，roomPage 与 /turns 合并为 1–2 条 CTE SQL', async () => {
  const wbClient = readWeb('client/src/api/workbench.ts');
  assert.match(wbClient, /export const ROOM_FIRST = 40;/u, '桌面 /api/room 首屏默认分页应收紧到 40 轮');

  const { pg, db } = await makeDb();
  try {
    const t0 = 1_765_700_000;
    const bigSteps = Array.from({ length: 12 }, (_, i) => ({
      id: `s${i}`,
      kind: i % 3 === 0 ? 'think' : 'tool',
      label: `步骤 ${i} ` + '详情'.repeat(40),
      started_at: t0 + i,
      ended_at: t0 + i + 1,
      status: 'done',
    }));
    const notes = [{ id: 'n1', at: t0 + 1, text: '进展说明'.repeat(30) }];
    await pg.query(
      "INSERT INTO topics(key, title, state, unseen, rev, ver, data, updated_at) VALUES ('bk', '管家', '在做', false, 'r', 1, $1::jsonb, $2)",
      [JSON.stringify({ kind: 'butler', state: '在做' }), t0 + 50],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, ver, data, room_at) VALUES ($1, 'bk', 1, 'agent', 'done', '已完成回答', 'u1', 2, $2::jsonb, $3), ($4, 'bk', 2, 'agent', 'running', '正在回答', 'u2', 3, $5::jsonb, $6)",
      [
        'bk:1',
        JSON.stringify({ job_id: '701', seconds: 15, steps: bigSteps, total_steps: 12, progress_notes: notes, room_at: t0 + 10, feed_scopes: ['butler', 'activity'] }),
        t0 + 10,
        'bk:2',
        JSON.stringify({ job_id: '702', steps: bigSteps.slice(0, 2), total_steps: 2, progress_notes: notes, room_at: t0 + 20, feed_scopes: ['butler', 'activity'] }),
        t0 + 20,
      ],
    );

    const rooms = new RoomReads(db, new RoomReadStore(db));
    db.resetCount();
    const res = await rooms.room(null, { limit: 40 }, null, { scope: 'butler' });
    assert.ok(db.count <= 2, `roomPage 应合并为 1–2 条 CTE SQL，实际跑了 ${db.count} 条`);

    const doneTurn = res.turns.find((t) => t.key === 'bk:1');
    const liveTurn = res.turns.find((t) => t.key === 'bk:2');
    assert.ok(doneTurn && liveTurn);
    assert.equal(doneTurn.steps, undefined, '/api/room 已完成轮次默认剥离 steps 明细');
    assert.equal(doneTurn.progress_notes, undefined, '/api/room 已完成轮次默认剥离 progress_notes 明细');
    assert.equal(doneTurn.steps_count, 12, '/api/room 已完成轮次保留步骤计数 steps_count');
    assert.equal(doneTurn.tool_steps, 8);
    assert.equal(doneTurn.think_steps, 4);
    assert.equal(doneTurn.progress_notes_count, 1);
    assert.equal(liveTurn.steps?.length, 2, '运行中轮次保留实时 steps');
    assert.equal(liveTurn.progress_notes?.length, 1);

    // 单轮步骤直查接口
    const snaps = new SnapshotReads(db);
    assert.equal(typeof snaps.turnSteps, 'function', 'SnapshotReads 应提供单轮步骤直查 turnSteps()');
    const fetchedSteps = await snaps.turnSteps('bk:1');
    assert.equal(fetchedSteps.steps.length, 12);
    assert.equal(fetchedSteps.total_steps, 12);
    assert.equal(fetchedSteps.progress_notes?.length, 1);

    // /api/topics/:key/turns 合并为 1 条 SQL（初读与增量）
    db.resetCount();
    const tFull = await snaps.turns('bk', null, null, { limit: 40 });
    assert.equal(db.count, 1, `/turns 初读应合并为 1 条 SQL，实际 ${db.count} 条`);
    assert.equal(tFull.turns.length, 2);

    db.resetCount();
    const tInc = await snaps.turns('bk', 1, tFull.cursor ?? null);
    assert.equal(db.count, 1, `/turns 增量应合并为 1 条 SQL，实际 ${db.count} 条`);
    assert.ok(tInc.turns.some((t) => t.key === 'bk:2'));
  } finally {
    await pg.close();
  }
});

test('5. 6 个只读辅助接口补 ETag/304 与低优先级，内存高压早退返回 waited: false', async () => {
  for (const path of ['/api/settings', '/api/memory', '/api/tidy', '/api/upgrade', '/api/quota', '/api/usage', '/api/schedules', '/api/stats']) {
    assert.equal(requestPrio('page', 'GET', path, undefined, undefined), PRIO_LOW, `${path} 默认应走 PRIO_LOW`);
    assert.equal(requestPrio('page', 'GET', path, 'user', undefined), PRIO_INTERACTIVE, `${path} 带 user 意图应走 PRIO_INTERACTIVE`);
  }

  const ctl = readWeb('server/modules/workbench/workbench.controller.ts');
  for (const route of ['settings', 'memory', 'upgrade', 'quota', 'schedules', 'tidy', 'stats', 'usage']) {
    const re = new RegExp(`@Get\\('${route}'\\)[\\s\\S]{0,600}respond[\\s\\S]{0,200}etag:\\s*true`, 'u');
    assert.match(ctl, re, `/api/${route} 必须走 respond(..., { etag: true })`);
  }

  assert.equal(typeof Wake.waitForResult, 'function', 'workbench.wake.ts 应导出 waitForResult 区分真实等待与压力早退');
  Wake.setPressureForTest(() => 'high');
  try {
    const t0 = Date.now();
    const highRes = await Wake.waitForResult('inbox', 5000, 50, async () => null, () => []);
    assert.ok(Date.now() - t0 < 200);
    assert.equal(highRes.waited, false, '高压早退时 waited 必须为 false');
  } finally {
    Wake.setPressureForTest(() => 'ok');
  }
  const okRes = await Wake.waitForResult('inbox', 40, 15, async () => null, () => []);
  assert.equal(okRes.waited, true, '正常水位真实等待后 waited 应为 true');

  const syncSrc = readWeb('server/modules/workbench/workbench.sync.service.ts');
  assert.match(syncSrc, /waitForResult/u, 'workbench.sync.service.ts 必须使用 waitForResult 透传真实 waited 标志');
  assert.doesNotMatch(syncSrc, /return \{ items, waited: true \}/u, '禁止无条件硬编码 waited: true');
});

test('6. 自托管静态 .br/.gz 压缩中间件、AuthService 30 秒会话缓存、前端增量游标保护与并联起跑', async () => {
  // 1) 自托管静态压缩
  const mod = await import('../server/selfhost/static-compress.ts');
  assert.equal(typeof mod.createStaticCompressMiddleware, 'function');
  assert.equal(typeof mod.sendCompressedFile, 'function');

  const dir = mkdtempSync(join(tmpdir(), 'covey-sh-comp-'));
  try {
    mkdirSync(join(dir, 'assets'));
    const jsBody = 'export const msg = "' + 'hello-covey-perf-'.repeat(120) + '";\n';
    writeFileSync(join(dir, 'assets', 'app.js'), jsBody);
    writeFileSync(join(dir, 'assets', 'app.js.br'), brotliCompressSync(Buffer.from(jsBody)));
    writeFileSync(join(dir, 'assets', 'app.js.gz'), gzipSync(Buffer.from(jsBody)));
    const htmlBody = '<!doctype html><html><body>' + '<p>covey</p>'.repeat(120) + '</body></html>';
    writeFileSync(join(dir, 'index.html'), htmlBody);

    const mw = mod.createStaticCompressMiddleware(dir);
    const runMw = (url, headers = {}) => new Promise((resolve) => {
      const h = {};
      let nextCalled = false;
      const res = {
        statusCode: 200,
        body: null,
        setHeader(k, v) { h[k.toLowerCase()] = v; },
        getHeader(k) { return h[k.toLowerCase()]; },
        removeHeader(k) { delete h[k.toLowerCase()]; },
        end(b) { this.body = b ?? null; resolve({ nextCalled, statusCode: this.statusCode, headers: h, body: this.body }); },
      };
      mw({ method: 'GET', path: url, url, headers }, res, () => {
        nextCalled = true;
        resolve({ nextCalled, statusCode: res.statusCode, headers: h, body: null });
      });
    });

    const br = await runMw('/assets/app.js', { 'accept-encoding': 'gzip, deflate, br' });
    assert.equal(br.nextCalled, false);
    assert.equal(br.headers['content-encoding'], 'br');
    assert.match(br.headers.vary ?? '', /Accept-Encoding/iu);
    assert.match(br.headers['cache-control'] ?? '', /immutable/u);
    assert.equal(brotliDecompressSync(br.body).toString('utf8'), jsBody);

    const gz = await runMw('/assets/app.js', { 'accept-encoding': 'gzip' });
    assert.equal(gz.headers['content-encoding'], 'gzip');
    assert.equal(gunzipSync(gz.body).toString('utf8'), jsBody);

    const idxRes = await runMw('/index.html', { 'accept-encoding': 'br, gzip' });
    assert.equal(idxRes.headers['content-encoding'], 'br');
    assert.equal(brotliDecompressSync(idxRes.body).toString('utf8'), htmlBody);

    const notMod = await runMw('/assets/app.js', { 'accept-encoding': 'br', 'if-none-match': br.headers.etag });
    assert.equal(notMod.statusCode, 304);

    const trav = await runMw('/../etc/passwd', { 'accept-encoding': 'br' });
    assert.equal(trav.body, null);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }

  // 2) AuthLogic.SessionCache 30 秒缓存与失效
  assert.equal(typeof AuthLogic.SessionCache, 'function', 'auth.logic.ts 应导出 SessionCache');
  const sc = new AuthLogic.SessionCache(30_000);
  const t1 = 1_800_000_000_000;
  sc.set('h1', { id: 's1', expiresAt: t1 + 86_400_000, lastUsedAt: t1 - 120_000 }, t1);
  assert.equal(sc.get('h1', t1 + 10_000)?.id, 's1');
  assert.equal(sc.get('h1', t1 + 31_000), null, '超过 30 秒 TTL 必须失效');
  sc.set('h1', { id: 's1', expiresAt: t1 + 86_400_000, lastUsedAt: t1 }, t1);
  sc.deleteById('s1');
  assert.equal(sc.get('h1', t1 + 1000), null, '按 session id 删除必须立即生效');

  // 3) localStorage 轻游标存取与清理保护
  assert.equal(typeof SnapCache.saveBootSync, 'function', 'snapCache 应导出 saveBootSync');
  assert.equal(typeof SnapCache.loadBootSync, 'function', 'snapCache 应导出 loadBootSync');
  const st = fakeStorage();
  const site = 'https://example.test/app/app_x';
  const who = SnapCache.whoOf({ id: 'u1', name: 'tester' });
  const now = 1_800_000_000_000;
  const sync = { cursor: '2026-12-09T10:00:00.000Z', dataRev: 'abc.5-1000', keysHash: '0123456789abcdef', questionsHash: 'fedcba9876543210', complete: true };
  st.setItem(SnapCache.SNAP_WHO, who);
  SnapCache.saveBootSync(st, site, who, sync, now);
  const rawSync = st.getItem(SnapCache.SNAP_SYNC);
  assert.ok(rawSync && rawSync.length < 400, '轻游标元信息必须精简保存在 localStorage');
  assert.deepEqual(SnapCache.loadBootSync(st, site, now + 1000), sync);
  SnapCache.clearAll(st, '__none__');
  assert.deepEqual(SnapCache.loadBootSync(st, site, now + 1000), sync, 'clearAll(__none__) 必须保留 SNAP_SYNC');
  SnapCache.clearAll(st);
  assert.equal(SnapCache.loadBootSync(st, site, now + 1000), null, '登出 clearAll 必须清掉 SNAP_SYNC');

  // 4) 前端接线检查
  const cacheHook = readWeb('client/src/hooks/use-snapshot-cache.ts');
  assert.match(cacheHook, /snapshotFetched\(\)/u, 'use-snapshot-cache 必须用 snapshotFetched() 守卫 flush 防抹掉 sync 游标');
  assert.doesNotMatch(cacheHook, /roomKey\(\{ scope: 'butler' \}\)/u, '不再读取并重复写入无用的 IdbEntry.room');
  assert.doesNotMatch(cacheHook, /saveBootSync\(/u, 'localStorage 轻游标只能在 saveIdb 落盘后写入，防止游标跑在 IndexedDB 前面');
  assert.equal(typeof SnapCache.waitLateBoot, 'function', 'snapCache 应导出 waitLateBoot 供延迟读盘复用预取');
  assert.equal(await SnapCache.waitLateBoot(10), null, '无在途延迟读盘时 waitLateBoot 应立刻返回 null');

  const mountSrc = readWeb('client/src/mountApp.tsx');
  assert.match(mountSrc, /prefetchBootSnapshot\(\)/u, 'mountApp 首行必须与 primeBoot 并行发起快照');
  const snapHook = readWeb('client/src/hooks/use-snapshot.ts');
  assert.match(snapHook, /export function prefetchBootSnapshot\(/u);
  assert.match(snapHook, /waitLateBoot\(/u, 'fetchSnapshotMerged 遇延迟读盘必须先等 waitLateBoot 再决定是否复用预取，避免误杀回退全量');

  const butlerSrc = readWeb('client/src/cv/ButlerPage.tsx');
  assert.doesNotMatch(butlerSrc, /useRoomTurns\(Boolean\(key\)/u, 'ButlerPage 不得再等 butler_key 才请求 /api/room');
  assert.match(butlerSrc, /useRoomTurns\(true,/u);

  const appCont = readWeb('client/src/selfhost/AppContainer.tsx');
  assert.match(appCont, /setQueryData\(\['me'\]/u, '自托管 AppContainer 应把 /api/me 结果写入 React Query 缓存避免双发');
  assert.doesNotMatch(appCont, /useState<Gate>\(\(\) => \(hasBoot\(\) \? 'in' : 'checking'\)\)/u, '非 /pair 路径不应因 !hasBoot 串行阻塞在 checking');
});
