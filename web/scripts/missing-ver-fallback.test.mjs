// 服务端老库缺 ver 列 / 缺 sync_tombstones 表（42703 / 42P01）平滑降级，与自托管 build.sh 原子构建标记防误判测试
// 跑：npm run test:missing-ver
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { SnapshotReads } from '../server/modules/workbench/workbench.snapshot.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { RoomReadStore } from '../server/modules/workbench/workbench.room-read.ts';
import { readRev } from '../server/modules/workbench/workbench.rev.ts';
import { missingColumn, missingTable } from '../server/modules/workbench/workbench.util.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const TS = 'timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP';

// 模拟 v76 之前未跑迁移的老库：不含 ver 列，不含 sync_tombstones 表
const LEGACY_SCHEMA = [
  `CREATE TABLE projects (
    key varchar(128) PRIMARY KEY, title text NOT NULL DEFAULT '', status varchar(16) NOT NULL DEFAULT '在做',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE topics (
    key varchar(128) PRIMARY KEY, project_key varchar(128), number integer, title text NOT NULL DEFAULT '',
    state varchar(16) NOT NULL DEFAULT '空闲', unseen boolean NOT NULL DEFAULT false, rev varchar(64) NOT NULL DEFAULT '',
    data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE turns (
    key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, seq integer NOT NULL DEFAULT 0,
    role varchar(16) NOT NULL DEFAULT 'agent', status varchar(16) NOT NULL DEFAULT 'done', body text NOT NULL DEFAULT '',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE questions (
    key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, turn_key varchar(160), state varchar(16) NOT NULL DEFAULT 'open',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE outbox (
    seq bigserial, op_id varchar(64) PRIMARY KEY, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '',
    acked_at timestamptz(3), _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE sync_state (
    name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE collabs (
    key varchar(128) PRIMARY KEY, integrator varchar(128) NOT NULL DEFAULT '', state varchar(24) NOT NULL DEFAULT 'open',
    rev text NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
];

async function makeLegacyDb() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${LEGACY_SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  return {
    pg,
    db: {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    },
  };
}

test('missingTable 与 missingColumn 各自严格区分 42P01 与 42703', () => {
  assert.equal(missingTable({ code: '42P01' }), true);
  assert.equal(missingTable({ cause: { code: '42P01' } }), true);
  assert.equal(missingTable({ code: '42703' }), false);
  assert.equal(missingColumn({ code: '42703' }), true);
  assert.equal(missingColumn({ cause: { code: '42703' } }), true);
  assert.equal(missingColumn({ code: '42P01' }), false);
});

test('老库缺 ver 列与 sync_tombstones 表时：SnapshotReads 与 RoomReads 平滑降级，不报 42703/500', async () => {
  const { pg, db } = await makeLegacyDb();
  try {
    const nowS = Math.floor(Date.now() / 1000);
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ($1, $2, '在做', 'pr1', $3::jsonb, $4)",
      ['p1', '老库专项', JSON.stringify({ title: '老库专项', lead_topic_key: 'lead1', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, NULL, '管家', '空闲', false, 'b1', $2::jsonb, $3)",
      ['butler1', JSON.stringify({ kind: 'butler', title: '管家', state: '空闲', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, 'p1', 12, '老库话题', '等你', false, 't1', $2::jsonb, $3)",
      ['t1', JSON.stringify({ kind: 'topic', project_key: 'p1', title: '老库话题', state: '等你', tone: 'waiting', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 't1', 1, 'agent', 'done', '老库轮次', 'u1', $2::jsonb)",
      ['t1:1', JSON.stringify({ topic_key: 't1', seq: 1, role: 'agent', status: 'done', started_at: nowS - 20, ended_at: nowS - 10, relayed_at: nowS - 10 })],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'butler1', 1, 'agent', 'done', '管家回答', 'bu1', $2::jsonb)",
      ['butler1:1', JSON.stringify({ topic_key: 'butler1', seq: 1, role: 'agent', status: 'done', started_at: nowS - 15, ended_at: nowS - 5 })],
    );
    await pg.query(
      "INSERT INTO questions(key, topic_key, turn_key, state, rev, data) VALUES ('q1', 't1', 't1:1', 'open', 'qr1', $1::jsonb)",
      [JSON.stringify({ topic_key: 't1', questions: [{ header: '确认', question: '继续？', options: [] }] })],
    );

    const snaps = new SnapshotReads(db);
    const full = await snaps.snapshotFor(null, { compact: true, rev: '' });
    assert.equal(full.topics.length, 2);
    assert.equal(full.topics.find((t) => t.key === 't1')?.title, '老库话题');
    assert.equal(full.topics.find((t) => t.key === 't1')?.ver, undefined);
    assert.equal(full.projects[0]?.title, '老库专项');
    assert.equal(full.questions?.length, 1);

    // 增量快照同时缺 sync_tombstones 与 ver 列：平滑返回 partial 且不抛错
    const sinceIso = new Date(Date.now() - 120_000).toISOString();
    const delta = await snaps.snapshotFor(sinceIso, { pinc: true, compact: true });
    assert.equal(delta.partial, true);
    assert.equal(delta.deleted, undefined);

    // 话题轮次（初读 + 增量）均平滑降级
    const tFull = await snaps.turns('t1', null, null, { limit: 20 });
    assert.equal(tFull.topic.title, '老库话题');
    assert.equal(tFull.turns[0]?.body, '老库轮次');
    assert.equal(tFull.question?.token, 'q1');
    const tDelta = await snaps.turns('t1', 0, sinceIso);
    assert.equal(tDelta.turns.length, 1);
    assert.equal(tDelta.deleted, undefined);

    // 大厅 / 分房初读、分页与增量均平滑降级（同步验证缺失 room_read_state 表时 42P01 优雅降级）
    assert.deepEqual(full.room_reads, {});
    assert.deepEqual(full.room_unread, {});
    const rev = await readRev(db);
    assert.equal(typeof rev.rev, 'string');
    const reads = new RoomReadStore(db);
    const up = await reads.upsert({ room_key: 'butler', turn_key: 'butler1:1', read_at: nowS });
    assert.deepEqual(up, { room_key: 'butler', turn_key: 'butler1:1', read_at: nowS });

    const rooms = new RoomReads(db, reads);
    const rInit = await rooms.room(null);
    assert.ok(rInit.turns.some((u) => u.key === 'butler1:1'));
    assert.equal(rInit.room_read, null);
    const rButler = await rooms.room(null, { limit: 10 }, null, { scope: 'butler' });
    assert.ok(rButler.turns.some((u) => u.key === 'butler1:1'));
    const rLead = await rooms.room(null, { limit: 10 }, 'p1', { scope: 'lead' });
    assert.equal(rLead.room_read, null);
    const rPage = await rooms.room(null, { limit: 10 });
    assert.ok(rPage.turns.some((u) => u.key === 'butler1:1'));
    const rDelta = await rooms.room(sinceIso);
    assert.equal(rDelta.deleted, undefined);
  } finally {
    await pg.close();
  }
});

test('build.sh：构建失败不写新版本标记也不删旧产物，成功后原子切换并写版本标记', () => {
  const root = mkdtempSync(join(tmpdir(), 'covey-selfhost-build-'));
  try {
    const binDir = join(root, 'bin');
    const target = join(root, 'target');
    const webV1 = join(root, 'rel-v1', 'web');
    const webV2 = join(root, 'rel-v2', 'web');
    mkdirSync(binDir, { recursive: true });
    const realBuildSh = readFileSync(join(WEB_ROOT, 'deploy/selfhost/build.sh'), 'utf8');

    const seedWeb = (dir, versionTag) => {
      mkdirSync(join(dir, 'deploy/selfhost'), { recursive: true });
      mkdirSync(join(dir, 'scripts'), { recursive: true });
      writeFileSync(join(dir, 'deploy/selfhost/build.sh'), realBuildSh);
      chmodSync(join(dir, 'deploy/selfhost/build.sh'), 0o755);
      writeFileSync(join(dir, 'scripts/sync-avatars.mjs'), 'process.exit(0);\n');
      writeFileSync(join(dir, 'package.json'), JSON.stringify({ name: 'fake-web', version: versionTag }));
      writeFileSync(join(dir, 'package-lock.json'), JSON.stringify({ lockfileVersion: 3, tag: 'same-lock' }));
      writeFileSync(join(dir, '.env.example'), `VER=${versionTag}\n`);
    };
    seedWeb(webV1, 'v1');
    seedWeb(webV2, 'v2');

    // 假 npm：根据 FAKE_NPM_MODE 模拟 ci/build 成功或失败
    const fakeNpm = join(binDir, 'npm');
    writeFileSync(fakeNpm, `#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "ci" ]; then
  if [ "\${FAKE_NPM_MODE:-ok}" = "fail-ci" ]; then
    echo "simulated npm ci failure" >&2
    exit 1
  fi
  mkdir -p node_modules
  exit 0
fi
if [ "$1" = "run" ]; then
  if [ "\${FAKE_NPM_MODE:-ok}" = "fail-build" ]; then
    echo "simulated build failure" >&2
    exit 1
  fi
  mkdir -p dist-selfhost/server/selfhost dist-selfhost/client
  VER="$(cat .env 2>/dev/null || echo unknown)"
  printf '%s\\n' "$VER" > dist-selfhost/server/selfhost/main.js
  printf '<html>%s</html>\\n' "$VER" > dist-selfhost/client/index.html
  exit 0
fi
exit 0
`);
    chmodSync(fakeNpm, 0o755);

    const runBuild = (webDir, mode) => execFileSync(
      'bash',
      [join(webDir, 'deploy/selfhost/build.sh'), target],
      {
        env: { ...process.env, PATH: `${binDir}:${process.env.PATH}`, FAKE_NPM_MODE: mode },
        encoding: 'utf8',
        stdio: 'pipe',
      },
    );

    // 1. 首次构建失败：不写 source 标记，不留 dist-selfhost，仍允许下次重试
    assert.throws(() => runBuild(webV1, 'fail-build'), /simulated build failure/u);
    const markPath = join(target, '.covey-selfhost-build');
    assert.equal(existsSync(markPath), true);
    assert.equal(readFileSync(markPath, 'utf8').includes(`source ${webV1}`), false, '失败后绝不可写入 source 版本标记');
    assert.equal(existsSync(join(target, 'dist-selfhost')), false);

    // 2. 首次构建成功：写入 v1 产物和 v1 source 标记，并保留 data/logs
    mkdirSync(join(target, 'data'), { recursive: true });
    writeFileSync(join(target, 'data/keep.txt'), 'keep-me');
    runBuild(webV1, 'ok');
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV1}`);
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v1');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');

    // 3. 升级到 v2 中途构建失败：旧 v1 dist-selfhost、旧 v1 标记与 data/ 全部完好无损
    assert.throws(() => runBuild(webV2, 'fail-build'), /simulated build failure/u);
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV1}`, '升级失败后标记仍停留在 v1，不会被误判成 v2');
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v1', '旧线上产物保持完好');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');

    // 4. 修复后重试升级到 v2 成功：原子切换为 v2 产物并更新标记为 v2
    runBuild(webV2, 'ok');
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV2}`);
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v2');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('v83 分房删除 butlerToLeadCte 后：scope=lead 不再回扫管家表，保留 via=butler 与无变体符 ⚠ 回执行，LATEST_OWN 同 seq 排序稳定', async () => {
  const { pg, db } = await makeLegacyDb();
  try {
    const nowS = 1_700_000_000;
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ($1, $2, '在做', 'pr1', $3::jsonb, $4)",
      ['p1', '数据专项', JSON.stringify({ title: '数据专项', lead_topic_key: 'lead1', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, NULL, '管家', '空闲', false, 'b1', $2::jsonb, $3)",
      ['butler1', JSON.stringify({ kind: 'butler', title: '管家', state: '空闲', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, 'p1', NULL, '负责人', '空闲', false, 'l1', $2::jsonb, $3)",
      ['lead1', JSON.stringify({ kind: 'lead', project_key: 'p1', title: '负责人', state: '空闲', updated_at: nowS }), nowS],
    );
    const insertTurn = (key, topic, seq, role, body, data) => pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, $2, $3, $4, 'done', $5, $6, $7::jsonb)",
      [key, topic, seq, role, body, `rev-${key}`, JSON.stringify(data)],
    );
    const handedLead = [{ key: 'lead1', kind: 'lead', number: 0, title: '数据专项', project_key: 'p1', how: 'send' }];
    await insertTurn('butler1:1', 'butler1', 1, 'owner', '0号槽闲聊1', { started_at: nowS + 10, ended_at: nowS + 10 });
    await insertTurn('butler1:2', 'butler1', 2, 'agent', '0号槽回复1', { started_at: nowS + 15, ended_at: nowS + 20 });
    await insertTurn('butler1:t1-1', 'butler1', 2, 'owner', '1号槽同seq原话', { started_at: nowS + 25, ended_at: nowS + 25, track: 1, track_seq: 1 });
    await insertTurn('butler1:t1-2', 'butler1', 2, 'agent', '1号槽已转交', { started_at: nowS + 26, ended_at: nowS + 28, track: 1, track_seq: 2, handed: handedLead });
    await insertTurn('butler1:t2-1', 'butler1', 1, 'owner', '2号槽穿插前原话', { started_at: nowS + 12, ended_at: nowS + 12, track: 2, track_seq: 1 });
    await insertTurn('butler1:t2-2', 'butler1', 2, 'agent', '2号槽穿插后转交', { started_at: nowS + 30, ended_at: nowS + 32, track: 2, track_seq: 2, handed: handedLead });
    await insertTurn('butler1:t1-3', 'butler1', 2, 'owner', '1号槽无关追问', { started_at: nowS + 40, ended_at: nowS + 40, track: 1, track_seq: 3 });
    await insertTurn('butler1:t1-10', 'butler1', 2, 'agent', '1号槽最新回复', { started_at: nowS + 45, ended_at: nowS + 46, track: 1, track_seq: 10 });
    // 负责人侧：含管家转交落地原话（via='butler' + handoff_ref）、无变体符 ⚠ 回执行、以及普通内部事件行
    await insertTurn('lead1:1', 'lead1', 1, 'owner', '1号槽同seq原话', {
      started_at: nowS + 27, ended_at: nowS + 27, by: 'owner', via: 'butler',
      handoff_ref: { kind: 'project_send', from_room: 'butler', to_room: 'lead:p1', from_job_key: 'b-job-1' },
    });
    await insertTurn('lead1:2', 'lead1', 2, 'event', '⚠ 管家处理未完成：超时', { started_at: nowS + 50, ended_at: nowS + 50 });
    await insertTurn('lead1:3', 'lead1', 3, 'event', 'T9 做完了', { started_at: nowS + 51, ended_at: nowS + 51 });

    const rooms = new RoomReads(db);
    // 分页模式（project=p1，同时兼容省略 scope 的旧调用）
    const paged = await rooms.room(null, { limit: 40 }, 'p1');
    const pagedKeys = new Set(paged.turns.map((u) => u.key));
    assert.equal(pagedKeys.has('lead1:1'), true, '负责人侧 via=butler 落地原话必须返回');
    assert.equal(pagedKeys.has('lead1:2'), true, 'LEAD_ROW 必须保留无变体符 ⚠ 的回执行');
    assert.equal(pagedKeys.has('lead1:3'), false, 'LEAD_ROW 仍须过滤普通内部事件行');
    for (const bk of ['butler1:1', 'butler1:2', 'butler1:t1-1', 'butler1:t1-2', 'butler1:t2-1', 'butler1:t2-2', 'butler1:t1-3']) {
      assert.equal(pagedKeys.has(bk), false, `v83 负责人房间不得再跨房拉入管家行 ${bk}`);
    }

    // 增量模式（带 after）也严守分房边界
    const delta = await rooms.room(new Date(Date.now() - 3600_000).toISOString(), {}, 'p1', { scope: 'lead' });
    const deltaKeys = new Set(delta.turns.map((u) => u.key));
    assert.equal(deltaKeys.has('lead1:1'), true);
    assert.equal(deltaKeys.has('lead1:2'), true);
    assert.equal(deltaKeys.has('butler1:t1-1'), false);

    // 纯管家房返回全部管家多轨轮次，且绝不混入负责人行
    const butlerRoom = await rooms.room(null, { limit: 40 }, null, { scope: 'butler' });
    const butlerKeys = new Set(butlerRoom.turns.map((u) => u.key));
    assert.equal(butlerKeys.has('butler1:t1-1'), true);
    assert.equal(butlerKeys.has('butler1:t2-2'), true);
    assert.equal(butlerKeys.has('lead1:1'), false);
    assert.equal(butlerKeys.has('lead1:2'), false);

    // LATEST_OWN 在同 seq 下必须按 track / track_seq 稳定选出最新行（而非受字典序或物理扫描序影响）
    const snaps = new SnapshotReads(db);
    const snap = await snaps.snapshotFor(null, { compact: false });
    const butlerTopic = snap.topics.find((t) => t.key === 'butler1');
    assert.equal(butlerTopic?.latest_key, 'butler1:t2-2', '同 seq 下按 (track desc, track_seq desc) 稳定确定最新行');
  } finally {
    await pg.close();
  }
});

test('删除 butlerToLeadCte 后：现网规模大过程文本下 scope=lead 不扫管家表，首屏与增量轮询均毫秒级', async () => {
  const { pg } = await makeLegacyDb();
  const dialect = new PgDialect();
  const captured = [];
  const db = {
    execute(query) {
      const { sql: text, params } = dialect.sqlToQuery(query);
      captured.push({ text, params });
      return pg.query(text, params);
    },
  };
  try {
    await pg.exec('CREATE INDEX idx_turns_topic_key ON turns(topic_key, seq)');
    const nowS = 1_700_000_000;
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '数据专项', '在做', 'pr1', $1::jsonb, $2)",
      [JSON.stringify({ title: '数据专项', lead_topic_key: 'lead1', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ('butler1', NULL, NULL, '管家', '空闲', false, 'b1', $1::jsonb, $2)",
      [JSON.stringify({ kind: 'butler', title: '管家', state: '空闲', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ('lead1', 'p1', NULL, '负责人', '空闲', false, 'l1', $1::jsonb, $2)",
      [JSON.stringify({ kind: 'lead', project_key: 'p1', title: '负责人', state: '空闲', updated_at: nowS }), nowS],
    );
    const stepsText = (i) => JSON.stringify(Array.from({ length: 60 }, (_, k) => ({
      id: `s${i}-${k}`,
      title: `读取 covey/app/web/web_collect.py 第 ${k * 37 + i} 行附近`,
      status: 'done',
      detail: `grep -n "build_ask_receipts" 输出第 ${k} 处：在 web_collect.py 里找到调用点，参数 handed 由 receipt_handed 计算，缓存键包含 opened_rev 与专项名 ${i * 61 + k}`,
    })));
    const handedLead = [{ key: 'lead1', kind: 'lead', number: 0, title: '数据专项', project_key: 'p1', how: 'send' }];
    const rounds = [];
    for (let r = 1; r <= 50; r += 1) rounds.push([0, r, 50]);
    for (let track = 1; track <= 4; track += 1) {
      const total = track <= 2 ? 16 : 15;
      for (let r = 1; r <= total; r += 1) rounds.push([track, r, total]);
    }
    for (const [i, [track, r, total]] of rounds.entries()) {
      const seqOwner = track === 0 ? 2 * r - 1 : r * 3;
      const seqAns = track === 0 ? 2 * r : r * 3;
      const base = nowS + track * 7 + r * 60;
      const extraO = track ? { track, track_seq: 2 * r - 1 } : {};
      const extraA = track ? { track, track_seq: 2 * r } : {};
      const keyO = track ? `butler1:t${track}-${2 * r - 1}` : `butler1:${seqOwner}`;
      const keyA = track ? `butler1:t${track}-${2 * r}` : `butler1:${seqAns}`;
      await pg.query(
        "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'butler1', $2, 'owner', 'done', $3, $4, $5::jsonb)",
        [keyO, seqOwner, `请帮我核对专项导出字段与排序规则（轮 ${i}）`, `rev-${keyO}`, JSON.stringify({
          started_at: base, ended_at: base, ...extraO,
        })],
      );
      const big = r > total - 10;
      await pg.query(
        "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'butler1', $2, 'agent', 'done', $3, $4, $5::jsonb)",
        [keyA, seqAns, '已转给专项负责人处理', `rev-${keyA}`, JSON.stringify({
          started_at: base + 1, ended_at: base + 30,
          ...(big ? { steps: stepsText(i) } : {}), ...extraA, handed: handedLead,
        })],
      );
    }
    const expectedLeadKeys = new Set();
    for (let k = 1; k <= 10; k += 1) {
      const keyO = `lead1:${2 * k - 1}`;
      const keyA = `lead1:${2 * k}`;
      expectedLeadKeys.add(keyO);
      expectedLeadKeys.add(keyA);
      await pg.query(
        "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'lead1', $2, 'owner', 'done', $3, $4, $5::jsonb)",
        [keyO, 2 * k - 1, `转交需求 ${k}`, `rev-${keyO}`, JSON.stringify({ started_at: nowS + k * 100, ended_at: nowS + k * 100, via: 'butler', home_room: 'lead:p1', feed_scopes: ['lead:p1', 'activity'], room_at: nowS + k * 100 })],
      );
      await pg.query(
        "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'lead1', $2, 'agent', 'done', $3, $4, $5::jsonb)",
        [keyA, 2 * k, `负责人答复 ${k}`, `rev-${keyA}`, JSON.stringify({ started_at: nowS + k * 100 + 1, ended_at: nowS + k * 100 + 20, home_room: 'lead:p1', feed_scopes: ['lead:p1', 'activity'], room_at: nowS + k * 100 + 20 })],
      );
    }
    await pg.exec('ANALYZE');

    const rooms = new RoomReads(db);
    captured.length = 0;
    const first = await rooms.room(null, { limit: 80 }, 'p1', { scope: 'lead' });
    const actualKeys = new Set(first.turns.map((u) => u.key));
    assert.deepEqual(actualKeys, expectedLeadKeys, '负责人房间首屏只返回负责人自身轮次，绝不拉取管家行');
    assert.equal(
      captured.some((q) => q.text.includes("data->'handed'") || q.text.includes('butlerToLead')),
      false,
      'scope=lead SQL 不得包含已废弃的 butlerToLead / handed 回扫',
    );

    const tPage0 = performance.now();
    for (let k = 0; k < 3; k += 1) await rooms.room(null, { limit: 40 }, 'p1', { scope: 'lead' });
    const pageMs = (performance.now() - tPage0) / 3;
    assert.ok(pageMs < 120, `负责人房间首屏耗时 ${pageMs.toFixed(1)}ms 过高`);

    captured.length = 0;
    const sinceRecent = new Date(Date.now() - 10_000).toISOString();
    const delta = await rooms.room(sinceRecent, {}, 'p1', { scope: 'lead' });
    assert.equal(delta.turns.every((u) => u.topic_key === 'lead1'), true);
    assert.equal(
      captured.some((q) => q.text.includes("data->'handed'") || q.text.includes('butlerToLead')),
      false,
      '增量轮询也不得回扫管家表',
    );
    const tPoll0 = performance.now();
    for (let k = 0; k < 3; k += 1) await rooms.room(sinceRecent, {}, 'p1', { scope: 'lead' });
    const pollMs = (performance.now() - tPoll0) / 3;
    assert.ok(pollMs < 120, `负责人房间增量轮询耗时 ${pollMs.toFixed(1)}ms 过高`);
  } finally {
    await pg.close();
  }
});
