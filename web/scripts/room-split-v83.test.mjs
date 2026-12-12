// Batch 2 后端分房与跨端阅读水位单测（v83）：
// 覆盖 PGlite schema 幂等初始化、/api/room 三路严格隔离（含删除 butlerToLeadCte 与旧参数兼容）、
// PUT /api/room/read 单调防回退与并发竞态、/api/snapshot room_reads/room_unread（含原房已读扣除、
// 未初始化防红点风暴、开放问题去重、上限 100 与 REV_SQL 联动）、水位写入的时间上限、2 万多轮次 32 个房间时
// 快照只扫一遍 turns，以及 outbox say target_room 校验。
// 跑：npm run test:room-split-v83
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { sql } from 'drizzle-orm';
import { PgDialect } from 'drizzle-orm/pg-core';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { readRev } from '../server/modules/workbench/workbench.rev.ts';
import { READ_AT_FUTURE_SLACK_S, RoomReadStore, snapshotRoomReadSql } from '../server/modules/workbench/workbench.room-read.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { SnapshotReads } from '../server/modules/workbench/workbench.snapshot.ts';

async function makeDb() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  const captured = [];
  const db = {
    execute(query) {
      const { sql, params } = dialect.sqlToQuery(query);
      captured.push({ text: sql, params });
      return pg.query(sql, params);
    },
  };
  return { pg, db, captured };
}

test('契约版本不低于 83 且自托管 PGlite SCHEMA 幂等建出 room_read_state 与两张 turns 索引', async () => {
  assert.ok(CONTRACT_VERSION >= 83);
  const { pg } = await makeDb();
  try {
    // 重复执行一次 SCHEMA 确认幂等
    await pg.exec(`${SCHEMA.join(';\n')};`);
    const tbl = await pg.query("SELECT table_name FROM information_schema.tables WHERE table_name = 'room_read_state'");
    assert.equal(tbl.rows.length, 1);
    const idx = await pg.query(
      "SELECT indexname FROM pg_indexes WHERE indexname IN ('idx_turns_feed_scopes', 'idx_turns_room_at', 'idx_room_read_state_touched')",
    );
    assert.equal(idx.rows.length, 3);
  } finally {
    await pg.close();
  }
});

test('GET /api/room 三路严格隔离、role 筛选、outbox 归属与旧参数兼容，且彻底无 butlerToLead 扫描', async () => {
  const { pg, db, captured } = await makeDb();
  try {
    const t0 = 1_765_000_000;
    const B = 'butler_root_key';
    const L1 = 'lead_p1_key';
    const L2 = 'lead_p2_key';
    const T_IND = 'a'.repeat(32);
    const T_MEM = 'b'.repeat(32);
    const T_GRP = 'c'.repeat(32);
    const T_LEG = 'd'.repeat(32);

    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '数据专项', '在做', 'rp1', $1::jsonb, $2), ('p2', '前端专项', '在做', 'rp2', $3::jsonb, $2)",
      [
        JSON.stringify({ title: '数据专项', lead_topic_key: L1, updated_at: t0 }),
        t0,
        JSON.stringify({ title: '前端专项', lead_topic_key: L2, updated_at: t0 }),
      ],
    );
    const addTopic = (key, pkey, kind, title, extra = {}) => pg.query(
      'INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, $2, $3, $4, $5, false, $6, $7::jsonb, $8)',
      [key, pkey, extra.number ?? null, title, '空闲', `rt-${key}`, JSON.stringify({ kind, project_key: pkey, title, updated_at: t0, ...extra }), t0],
    );
    await addTopic(B, null, 'butler', '管家');
    await addTopic(L1, 'p1', 'lead', '数据专项');
    await addTopic(L2, 'p2', 'lead', '前端专项');
    await addTopic(T_IND, null, 'topic', '独立查单', { number: 11 });
    await addTopic(T_MEM, 'p1', 'topic', '专项子任务', { number: 12 });
    await addTopic(T_GRP, null, 'topic', '群里话题', { number: 13, chat: { key: 'oc_grp1', name: '测试群' } });
    await addTopic(T_LEG, null, 'topic', '旧格式独立话题', { number: 14 });

    const addTurn = (key, topic, seq, role, body, data) => pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, $2, $3, $4, 'done', $5, $6, $7::jsonb)",
      [key, topic, seq, role, body, `ru-${key}`, JSON.stringify(data)],
    );
    const refSend = { kind: 'project_send', from_room: 'butler', to_room: 'lead:p1', from_job_key: 'b-j1' };
    await addTurn(`${B}:1`, B, 1, 'owner', '管家问句', {
      started_at: t0 + 10, ended_at: t0 + 10, home_room: 'butler', turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 10, source_op: 'op-b1',
    });
    await addTurn(`${B}:t1-2`, B, 1, 'agent', '管家 1 号槽回复', {
      started_at: t0 + 11, ended_at: t0 + 15, track: 1, track_seq: 2, home_room: 'butler', turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 15, handoff_ref: refSend,
    });
    await addTurn(`${L1}:1`, L1, 1, 'owner', '经管家转交 p1 原话', {
      started_at: t0 + 20, ended_at: t0 + 20, by: 'owner', via: 'butler', home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 20, handoff_ref: refSend,
    });
    await addTurn(`${L1}:2`, L1, 2, 'agent', '负责人汇报（飞书去重但网页保留）', {
      started_at: t0 + 21, ended_at: t0 + 25, home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 25, feishu_deduped: true,
    });
    await addTurn(`${L1}:3`, L1, 3, 'event', '负责人调度：继续观察', {
      started_at: t0 + 26, ended_at: t0 + 26, event: 'wake', wake: { why: '收件箱有新回执', text: '继续观察' },
      home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1'], room_at: t0 + 26,
    });
    await addTurn(`${L1}:4`, L1, 4, 'event', 'T12 做完了', {
      started_at: t0 + 27, ended_at: t0 + 27, event: 'member_end', home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: [], room_at: t0 + 27,
    });
    await addTurn(`${L2}:1`, L2, 1, 'agent', 'p2 负责人回复', {
      started_at: t0 + 30, ended_at: t0 + 35, home_room: 'lead:p2', turn_project_key: 'p2', feed_scopes: ['lead:p2', 'activity'], room_at: t0 + 35,
    });
    // web_only：无 relayed_at，仅靠 feed_scopes 精准入纯管家 / 负责人 / 全部动态
    await addTurn(`${T_IND}:2`, T_IND, 2, 'agent', '独立话题结论 https://example.feishu.cn/docx/d1', {
      started_at: t0 + 40, ended_at: t0 + 45, home_room: `topic:${T_IND}`, turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 45,
    });
    await addTurn(`${T_MEM}:2`, T_MEM, 2, 'agent', 'p1 子话题结论', {
      started_at: t0 + 50, ended_at: t0 + 55, home_room: `topic:${T_MEM}`, turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 55,
    });
    await addTurn(`${T_GRP}:2`, T_GRP, 2, 'agent', '群聊不进私聊动态', {
      started_at: t0 + 56, ended_at: t0 + 58, home_room: `topic:${T_GRP}`, turn_project_key: '', feed_scopes: [], room_at: t0 + 58,
    });
    // 兼容过渡：旧格式无 feed_scopes 但带 relayed_at 的独立话题结论
    await addTurn(`${T_LEG}:2`, T_LEG, 2, 'agent', '旧格式独立回带结论', {
      started_at: t0 + 60, ended_at: t0 + 62, relayed_at: t0 + 63,
    });

    // 发件箱按 target_room / from_activity 分流
    await pg.query(
      "INSERT INTO outbox(op_id, kind, topic_key, project_key, payload, state) VALUES ('ob-b', 'say', $1, NULL, $2::jsonb, 'new'), ('ob-l1', 'say', $3, 'p1', $4::jsonb, 'new'), ('ob-act', 'say', $3, 'p1', $5::jsonb, 'new')",
      [
        B, JSON.stringify({ text: '问管家', target_room: 'butler' }),
        L1, JSON.stringify({ text: '问 p1', target_room: 'lead:p1' }),
        JSON.stringify({ text: '从全部动态发给 p1', target_room: 'lead:p1', from_activity: true }),
      ],
    );

    const readStore = new RoomReadStore(db);
    const rooms = new RoomReads(db, readStore);

    // 1. 纯管家房：只有管家自身 + 独立话题结论（含新格式与旧回带），严禁出现任何负责人/专项子话题/群聊
    const butlerRes = await rooms.room(null, { limit: 50 }, null, { scope: 'butler' });
    const bKeys = new Set(butlerRes.turns.map((u) => u.key));
    assert.deepEqual(
      [...bKeys].sort(),
      [`${B}:1`, `${B}:t1-2`, `${T_IND}:2`, `${T_LEG}:2`].sort(),
    );
    assert.deepEqual(butlerRes.outbox.map((o) => o.op_id), ['ob-b']);
    const b1 = butlerRes.turns.find((u) => u.key === `${B}:1`);
    assert.equal(b1?.home_room, 'butler');
    assert.equal(b1?.source_op, 'op-b1');
    assert.deepEqual(b1?.feed_scopes, ['butler', 'activity']);
    assert.deepEqual(butlerRes.turns.find((u) => u.key === `${B}:t1-2`)?.handoff_ref, refSend);

    // 2. 负责人房 p1：只有 p1 负责人（含 via=butler / feishu_deduped / wake，排除 member_end）+ p1 子话题，绝不扫管家表
    captured.length = 0;
    const leadRes = await rooms.room(null, { limit: 50 }, 'p1', { scope: 'lead' });
    const lKeys = new Set(leadRes.turns.map((u) => u.key));
    assert.deepEqual(
      [...lKeys].sort(),
      [`${L1}:1`, `${L1}:2`, `${L1}:3`, `${T_MEM}:2`].sort(),
    );
    assert.equal(leadRes.turns.find((u) => u.key === `${L1}:2`)?.feishu_deduped, true);
    assert.deepEqual(leadRes.turns.find((u) => u.key === `${L1}:1`)?.handoff_ref, refSend);
    assert.deepEqual(leadRes.outbox.map((o) => o.op_id).sort(), ['ob-act', 'ob-l1']);
    assert.equal(
      captured.some((q) => q.text.includes('butlerToLead') || q.text.includes("data->'handed'")),
      false,
      'scope=lead 不得回扫管家表',
    );

    // 3. 全部动态：汇总 activity 作用域，不含静默 wake（仅 lead:p1）、member_end 与群聊；支持按 role 过滤
    const actAll = await rooms.room(null, { limit: 50 }, null, { scope: 'activity' });
    const actKeys = new Set(actAll.turns.map((u) => u.key));
    assert.deepEqual(
      [...actKeys].sort(),
      [`${B}:1`, `${B}:t1-2`, `${L1}:1`, `${L1}:2`, `${L2}:1`, `${T_IND}:2`, `${T_LEG}:2`, `${T_MEM}:2`].sort(),
    );
    assert.deepEqual(actAll.outbox.map((o) => o.op_id), ['ob-act']);

    const actButler = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'butler' });
    assert.deepEqual(actButler.turns.map((u) => u.key).sort(), [`${B}:1`, `${B}:t1-2`].sort());

    const actLead = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'lead' });
    assert.deepEqual(actLead.turns.map((u) => u.key).sort(), [`${L1}:1`, `${L1}:2`, `${L2}:1`].sort());

    const actTopic = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'topic' });
    assert.deepEqual(actTopic.turns.map((u) => u.key).sort(), [`${T_IND}:2`, `${T_LEG}:2`, `${T_MEM}:2`].sort());

    // 4. 旧参数兼容：省略 scope 时带 project → lead，不带 project → activity
    const legacyLead = await rooms.room(null, { limit: 50 }, 'p1');
    assert.deepEqual(legacyLead.turns.map((u) => u.key).sort(), [...lKeys].sort());
    const legacyAct = await rooms.room(null, { limit: 50 }, null);
    assert.deepEqual(legacyAct.turns.map((u) => u.key).sort(), [...actKeys].sort());
  } finally {
    await pg.close();
  }
});

test('PUT /api/room/read：单条与批量写入、非法参数 400、单调防回退与并发竞态不回退', async () => {
  const { pg, db } = await makeDb();
  try {
    const store = new RoomReadStore(db);

    // 1. 非法输入全部 400
    for (const bad of [
      null,
      {},
      { room_key: 'topic:abc', turn_key: 'x:1', read_at: 100 },
      { room_key: 'bad room', turn_key: 'x:1', read_at: 100 },
      { room_key: 'butler', turn_key: 'x:1', read_at: -1 },
      { room_key: 'butler', turn_key: 'x:1', read_at: 'not-a-number' },
      { items: [] },
      { items: Array.from({ length: 21 }, (_, i) => ({ room_key: `lead:p${i}`, turn_key: '', read_at: 100 })) },
    ]) {
      await assert.rejects(() => store.upsert(bad), (err) => err?.status === 400, `非法请求必须 400：${JSON.stringify(bad)}`);
    }

    // 2. 单条写入与单调防回退
    const r1 = await store.upsert({ room_key: 'butler', turn_key: '', read_at: 2000 });
    assert.deepEqual(r1, { room_key: 'butler', turn_key: '', read_at: 2000 });

    // 同 read_at 且原 turn_key 为空，允许补齐非空 turn_key
    const r2 = await store.upsert({ room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });
    assert.deepEqual(r2, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 同 read_at 传空 turn_key 不得擦除已落盘的非空 turn_key
    const r3 = await store.upsert({ room_key: 'butler', turn_key: '', read_at: 2000 });
    assert.deepEqual(r3, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 旧 read_at 不得回退，返回当前生效水位
    const rOld = await store.upsert({ room_key: 'butler', turn_key: 'butler:1', read_at: 1500 });
    assert.deepEqual(rOld, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 3. 批量写入（最多 20 条）与并发竞态
    const batch = await store.upsert({
      items: [
        { room_key: 'lead:p1', turn_key: 'l1:1', read_at: 1000 },
        { room_key: 'activity', turn_key: 'l1:1', read_at: 1000 },
      ],
    });
    assert.equal(batch.items.length, 2);

    await Promise.all([
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:3', read_at: 1800 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:5', read_at: 2500 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:2', read_at: 1200 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:4', read_at: 2100 }),
    ]);
    const finalLead = await store.readOne('lead:p1');
    assert.deepEqual(finalLead, { key: 'l1:5', at: 2500 });
  } finally {
    await pg.close();
  }
});

test('GET /api/snapshot room_reads/room_unread：未初始化防红点风暴、原房已读扣除、开放问题去重、100 上限与 REV_SQL 联动', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = 1_765_100_000;
    const B = 'butler_k';
    const L1 = 'lead_k1';
    const T_IND = 'e'.repeat(32);
    const T_MEM = 'f'.repeat(32);

    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '核对专项', '在做', 'rp1', $1::jsonb, $2)",
      [JSON.stringify({ title: '核对专项', lead_topic_key: L1, updated_at: t0 }), t0],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, NULL, '管家', '空闲', false, 'b1', $2::jsonb, $3), ($4, 'p1', NULL, '核对专项', '空闲', false, 'l1', $5::jsonb, $3), ($6, NULL, 21, '独立话题', '空闲', false, 't1', $7::jsonb, $3), ($8, 'p1', 22, '成员话题', '空闲', false, 't2', $9::jsonb, $3)",
      [
        B, JSON.stringify({ kind: 'butler', title: '管家', updated_at: t0 }), t0,
        L1, JSON.stringify({ kind: 'lead', project_key: 'p1', title: '核对专项', updated_at: t0 }),
        T_IND, JSON.stringify({ kind: 'topic', title: '独立话题', number: 21, updated_at: t0 }),
        T_MEM, JSON.stringify({ kind: 'topic', project_key: 'p1', title: '成员话题', number: 22, updated_at: t0 }),
      ],
    );
    const addTurn = (key, topic, seq, role, data) => pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, $2, $3, $4, 'done', '正文', $5, $6::jsonb)",
      [key, topic, seq, role, `r-${key}`, JSON.stringify(data)],
    );
    // 历史存量消息（在水位 1000 之后）
    await addTurn(`${B}:1`, B, 1, 'owner', { started_at: t0 + 100, ended_at: t0 + 100, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 100 });
    await addTurn(`${B}:2`, B, 2, 'agent', { started_at: t0 + 110, ended_at: t0 + 120, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 120 });
    await addTurn(`${T_IND}:2`, T_IND, 2, 'agent', { started_at: t0 + 130, ended_at: t0 + 140, home_room: `topic:${T_IND}`, turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 140 });
    await addTurn(`${L1}:2`, L1, 2, 'agent', { started_at: t0 + 150, ended_at: t0 + 160, home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 160 });
    await addTurn(`${T_MEM}:2`, T_MEM, 2, 'agent', { started_at: t0 + 170, ended_at: t0 + 180, home_room: `topic:${T_MEM}`, turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 180 });
    // 两道开放问题：q1 挂在已计数的 L1:2 上（不得重复计），q2 挂在无新 agent 轮的独立时刻上（应计入 1）
    await pg.query(
      "INSERT INTO questions(key, topic_key, turn_key, state, rev, data) VALUES ('q1', $1, $2, 'open', 'rq1', $3::jsonb), ('q2', $4, NULL, 'open', 'rq2', $5::jsonb)",
      [
        L1, `${L1}:2`, JSON.stringify({ topic_key: L1, asked_at: t0 + 161, questions: [] }),
        T_MEM, JSON.stringify({ topic_key: T_MEM, asked_at: t0 + 190, questions: [] }),
      ],
    );

    const store = new RoomReadStore(db);
    const snaps = new SnapshotReads(db, store);
    const rooms = new RoomReads(db, store);

    // 1. 首次未初始化：防红点风暴，所有房间未读为 0
    const s0 = await snaps.snapshotFor(null, { compact: true, rev: '' });
    assert.deepEqual(s0.room_reads, {});
    assert.equal(s0.room_unread?.butler, 0);
    assert.equal(s0.room_unread?.['lead:p1'], 0);
    assert.equal(s0.room_unread?.activity, 0);
    const revBefore = (await readRev(db)).rev;

    // 2. 初始化水位在 t0 + 50：owner 不计数，butler 2 条（B:2 + T_IND:2），lead:p1 3 条（L1:2 + T_MEM:2 + q2，q1 不重复计），activity 5 条
    await store.upsert({
      items: [
        { room_key: 'butler', turn_key: '', read_at: t0 + 50 },
        { room_key: 'lead:p1', turn_key: '', read_at: t0 + 50 },
        { room_key: 'activity', turn_key: '', read_at: t0 + 50 },
      ],
    });
    const revAfter = (await readRev(db)).rev;
    assert.notEqual(revAfter, revBefore, '更新 room_read_state 后 REV_SQL 必须变化');
    const s1 = await snaps.snapshotFor(null, { compact: true, rev: revBefore });
    assert.notEqual(s1.unchanged, true, '带旧 rev 请求快照不得误返 unchanged');
    assert.equal(s1.room_unread?.butler, 2);
    assert.equal(s1.room_unread?.['lead:p1'], 3);
    assert.equal(s1.room_unread?.activity, 5);

    // 3. 在纯管家房读到 t0 + 150：覆盖了 B:2(120) 与独立话题回显 T_IND:2(140)，全部动态自动扣除这两条！
    await store.upsert({ room_key: 'butler', turn_key: `${T_IND}:2`, read_at: t0 + 150 });
    const s2 = await snaps.snapshotFor(null, { compact: true });
    assert.equal(s2.room_unread?.butler, 0);
    assert.equal(s2.room_unread?.['lead:p1'], 3);
    assert.equal(s2.room_unread?.activity, 3);

    // 全部动态 unread_only=1 也同步扣除已被纯管家房读过的两条，仅剩 p1 两条未读轮次
    const actUnread = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', unreadOnly: true });
    assert.deepEqual(actUnread.turns.map((u) => u.key).sort(), [`${L1}:2`, `${T_MEM}:2`].sort());

    // 4. 在 p1 负责人房读到 t0 + 200：lead:p1 与 activity 同步归零
    await store.upsert({ room_key: 'lead:p1', turn_key: `${T_MEM}:2`, read_at: t0 + 200 });
    const s3 = await snaps.snapshotFor(null, { compact: true });
    assert.equal(s3.room_unread?.['lead:p1'], 0);
    assert.equal(s3.room_unread?.activity, 0);

    // 5. 未读上限封顶 100
    for (let i = 1; i <= 115; i += 1) {
      await addTurn(`${B}:bulk-${i}`, B, 100 + i, 'agent', {
        started_at: t0 + 300 + i, ended_at: t0 + 300 + i, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 300 + i,
      });
    }
    const sCap = await snaps.snapshotFor(null, { compact: true });
    assert.equal(sCap.room_unread?.butler, 100);
    assert.equal(sCap.room_unread?.activity, 100);
  } finally {
    await pg.close();
  }
});

test('PUT /api/room/read：read_at 夹到库里现在 + 容差与最新 room_at 之内，以前写进去的未来水位能被拉回', async () => {
  const { pg, db } = await makeDb();
  try {
    const store = new RoomReadStore(db);
    const now = Date.now() / 1000;
    // 1. 浏览器时钟快了一天：写进去的水位不超过库里现在 + 容差，turn_key 清空（它指的那条不在这个时刻）
    const fast = await store.upsert({ room_key: 'butler', turn_key: 'b:9', read_at: now + 86_400 });
    assert.ok(fast.read_at <= Date.now() / 1000 + READ_AT_FUTURE_SLACK_S + 1, `水位被推到未来：${fast.read_at - now}s`);
    assert.ok(fast.read_at >= now + READ_AT_FUTURE_SLACK_S - 5);
    assert.equal(fast.turn_key, '');

    // 2. 修好之前写进去的未来水位：下一次写入把它拉回上限以内，之后照旧单调
    await pg.query("INSERT INTO room_read_state(room_key, turn_key, read_at) VALUES ('activity', 'x:1', $1)", [now + 30 * 86_400]);
    const healed = await store.upsert({ room_key: 'activity', turn_key: 'a:3', read_at: now - 10 });
    assert.equal(healed.turn_key, 'a:3');
    assert.ok(Math.abs(healed.read_at - (now - 10)) < 1e-6);
    const back = await store.upsert({ room_key: 'activity', turn_key: 'a:2', read_at: now - 20 });
    assert.equal(back.turn_key, 'a:3', '拉回之后照旧单调，不再往回退');

    // 3. Covey 主机时钟比库快：读到库里最新一条 room_at 仍然写得进去
    const ahead = now + 3600;
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ('t:1', 't', 1, 'agent', 'done', 'x', 'r', $1::jsonb)",
      [JSON.stringify({ room_at: ahead, ended_at: ahead, feed_scopes: ['lead:p1', 'activity'] })],
    );
    const lead = await store.upsert({ room_key: 'lead:p1', turn_key: 't:1', read_at: ahead });
    assert.deepEqual(lead, { room_key: 'lead:p1', turn_key: 't:1', read_at: ahead });
  } finally {
    await pg.close();
  }
});

test('快照未读：2 万多轮次、32 个房间水位只扫一遍 turns，延迟不随房间数放大；已删专项的水位不参与', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = 1_765_200_000;
    const projects = [];
    const topics = [['BUTLER', null, 'butler']];
    for (let p = 0; p < 30; p += 1) {
      projects.push(`p${p}`);
      topics.push([`lead${p}`, `p${p}`, 'lead']);
      for (let m = 0; m < 7; m += 1) topics.push([`m${p}_${m}`, `p${p}`, 'topic']);
    }
    for (let i = 0; i < 160; i += 1) topics.push([`ind${i}`, null, 'topic']);
    for (const pk of projects) {
      await pg.query(
        "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ($1, $2, '在做', 'r', $3::jsonb, $4)",
        [pk, `专项${pk}`, JSON.stringify({ lead_topic_key: `lead${pk.slice(1)}` }), t0],
      );
    }
    const rows = [];
    for (const [key, pk, kind] of topics) {
      await pg.query(
        "INSERT INTO topics(key, project_key, title, state, unseen, rev, data, updated_at) VALUES ($1, $2, $3, '空闲', false, 'r', $4::jsonb, $5)",
        [key, pk, key, JSON.stringify({ kind, project_key: pk }), t0],
      );
      // 每个话题 60 轮：一半 v83（带 room_at、feed_scopes），一半旧数据（成员和独立话题的结论只带 relayed_at）
      for (let s = 0; s < 60; s += 1) {
        const at = t0 + rows.length + 1;
        const v83 = rows.length % 2 === 1;
        const role = s % 2 ? 'agent' : 'owner';
        const data = { started_at: at - 1, ended_at: at, pad: 'x'.repeat(200) };
        if (kind === 'topic' && role === 'agent' && !v83) data.relayed_at = at;
        if (v83) {
          const home = kind === 'butler' ? 'butler' : kind === 'lead' ? `lead:${pk}` : `topic:${key}`;
          let scopes = [];
          if (home === 'butler') scopes = ['butler', 'activity'];
          else if (home.startsWith('lead:')) scopes = [home, 'activity'];
          else if (role === 'agent') scopes = [pk ? `lead:${pk}` : 'butler', 'activity'];
          Object.assign(data, { home_room: home, turn_project_key: pk ?? '', room_at: at, feed_scopes: scopes });
        }
        rows.push([`${key}:${s}`, key, s, role, JSON.stringify(data)]);
      }
    }
    for (let i = 0; i < rows.length; i += 500) {
      const chunk = rows.slice(i, i + 500);
      const values = chunk.map((_, j) => `($${j * 5 + 1}, $${j * 5 + 2}, $${j * 5 + 3}, $${j * 5 + 4}, 'done', 'b', 'r', $${j * 5 + 5}::jsonb)`);
      await pg.query(`INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ${values.join(',')}`, chunk.flat());
    }
    await pg.exec('ANALYZE');
    assert.ok(rows.length >= 20_000, `轮次规模不够：${rows.length}`);

    const half = t0 + Math.floor(rows.length / 2);
    const snaps = new SnapshotReads(db, new RoomReadStore(db));
    const median = async (fn) => {
      const ms = [];
      for (let i = 0; i < 3; i += 1) {
        const started = performance.now();
        await fn();
        ms.push(performance.now() - started);
      }
      return ms.sort((a, b) => a - b)[1];
    };
    // 未读计数这一段的执行计划里 turns 一共被扫了几遍（以前每个水位行一遍）
    const turnsScans = async () => {
      const q = new PgDialect().sqlToQuery(
        sql`with head as (select 'BUTLER'::text as butler_key), hit as (select false as ok) select ${snapshotRoomReadSql(sql.raw('not (select ok from hit)'), true)}`,
      );
      const plan = await pg.query(`EXPLAIN (ANALYZE, FORMAT JSON) ${q.sql}`, q.params);
      let loops = 0;
      const walk = (node) => {
        if (node['Relation Name'] === 'turns') loops += node['Actual Loops'];
        for (const child of node.Plans ?? []) walk(child);
      };
      walk(plan.rows[0]['QUERY PLAN'][0].Plan);
      return loops;
    };

    await pg.query("INSERT INTO room_read_state(room_key, turn_key, read_at) VALUES ('butler', '', $1), ('activity', '', $1)", [half]);
    const two = await median(() => snaps.snapshotFor(null, { compact: true }));
    for (const pk of projects) {
      await pg.query("INSERT INTO room_read_state(room_key, turn_key, read_at) VALUES ($1, '', $2)", [`lead:${pk}`, half]);
    }
    // 已删专项留下的水位行：照样回给前端，但不再参与计数
    await pg.query("INSERT INTO room_read_state(room_key, turn_key, read_at) VALUES ('lead:gone', '', $1)", [half]);
    const scans = await turnsScans();
    const all = await median(() => snaps.snapshotFor(null, { compact: true }));
    const since = await median(() => snaps.snapshotFor(new Date(Date.now() - 5_000).toISOString(), { compact: true }));
    const snap = await snaps.snapshotFor(null, { compact: true });

    assert.ok(scans <= 2, `未读计数对 turns 扫了 ${scans} 遍（应与房间数无关）`);
    assert.ok(all < two * 2 + 50, `32 个房间 ${all.toFixed(0)}ms，2 个房间 ${two.toFixed(0)}ms：延迟随房间数放大`);
    assert.ok(all < 1500 && since < 1500, `快照太慢：全量 ${all.toFixed(0)}ms，增量 ${since.toFixed(0)}ms`);
    assert.equal(Object.keys(snap.room_reads ?? {}).length, 33);
    assert.equal(snap.room_unread?.['lead:gone'], 0);
    assert.equal(snap.room_unread?.butler, 100);
    assert.equal(snap.room_unread?.activity, 100);
    // 专项按顺序造数：p0 的轮次都在水位之前，p29 的都在之后
    assert.equal(snap.room_unread?.['lead:p0'], 0);
    assert.equal(snap.room_unread?.['lead:p29'], 100);
  } finally {
    await pg.close();
  }
});

test('outbox checkOutbox：say 支持合法 target_room 与 from_activity，拒绝非法格式', () => {
  const tid = 'a'.repeat(32);
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: 'butler', from_activity: true }, { op_id: 'o1', kind: 'say', topic_key: tid }));
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: 'lead:p_1-ok', from_activity: false }, { op_id: 'o2', kind: 'say', topic_key: '' }));
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: `topic:${tid}` }, { op_id: 'o3', kind: 'say', topic_key: '' }));

  for (const [payload, req] of [
    [{ text: '你好', target_room: 'activity' }, { op_id: 'b1', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'lead:bad id' }, { op_id: 'b2', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'topic:bad id' }, { op_id: 'b3', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'topic:' }, { op_id: 'b3b', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: `lead:${'x'.repeat(165)}` }, { op_id: 'b4', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'butler', from_activity: 'true' }, { op_id: 'b5', kind: 'say', topic_key: '' }],
  ]) {
    assert.throws(() => checkOutbox('say', payload, req), (err) => err?.status === 400, `非法 outbox 必须 400：${JSON.stringify(payload)}`);
  }
});

test('纯管家房取协作：管家参与的，加上汇总方、协助方全是直管独立话题的；有负责人、专项子话题或群话题参与的不取（整页和增量一致）', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = 1_790_000_000;
    const B = 'f'.repeat(32);
    const L1 = 'e'.repeat(32);
    const T18 = '1'.repeat(32);
    const T20 = '2'.repeat(32);
    const T_MEM = '3'.repeat(32);
    const T_GRP = '4'.repeat(32);
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '数据专项', '在做', 'rp1', $1::jsonb, $2)",
      [JSON.stringify({ title: '数据专项', lead_topic_key: L1, updated_at: t0 }), t0],
    );
    const addTopic = (key, pkey, kind, extra = {}) => pg.query(
      'INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, $2, $3, $4, $5, false, $6, $7::jsonb, $8)',
      [key, pkey, extra.number ?? null, key.slice(0, 4), '空闲', `rt-${key}`, JSON.stringify({ kind, project_key: pkey, updated_at: t0, ...extra }), t0],
    );
    await addTopic(B, null, 'butler');
    await addTopic(L1, 'p1', 'lead');
    await addTopic(T18, null, 'topic', { number: 18 });
    await addTopic(T20, null, 'topic', { number: 20 });
    await addTopic(T_MEM, 'p1', 'topic', { number: 21 });
    await addTopic(T_GRP, null, 'topic', { number: 22, chat: { key: 'oc_grp1', name: '测试群' } });
    const addCollab = (key, integrator, helpers) => pg.query(
      "INSERT INTO collabs(key, integrator, state, rev, data, updated_at) VALUES ($1, $2, 'open', $3, $4::jsonb, $5)",
      [key, integrator, `rc-${key}`, JSON.stringify({ integrator, helpers, root: { message_id: `web-op-${key}` }, created_at: t0, updated_at: t0, asks: [] }), t0],
    );
    await addCollab('c-ind', T18, [T20]);
    await addCollab('c-ind-butler', T18, [B]);
    await addCollab('c-butler-lead', B, [L1]);
    await addCollab('c-ind-lead', T18, [L1]);
    await addCollab('c-ind-mem', T18, [T_MEM]);
    await addCollab('c-grp', T_GRP, [T18]);
    await addCollab('c-lead', L1, [T_MEM]);

    const rooms = new RoomReads(db, new RoomReadStore(db));
    const want = ['c-butler-lead', 'c-ind', 'c-ind-butler'];
    const page = await rooms.room(null, { limit: 50 }, null, { scope: 'butler' });
    assert.deepEqual(page.collabs.map((c) => c.key).sort(), want, '整页：独立话题之间的协作也要进纯管家房');
    const delta = await rooms.room('2000-01-01T00:00:00.000Z', {}, null, { scope: 'butler' });
    assert.deepEqual(delta.collabs.map((c) => c.key).sort(), want, '增量：同一套条件');
    const lead = await rooms.room(null, { limit: 50 }, 'p1', { scope: 'lead' });
    assert.deepEqual(lead.collabs.map((c) => c.key).sort(), ['c-butler-lead', 'c-ind-lead', 'c-ind-mem', 'c-lead'], '负责人房照旧：负责人或专项子话题参与的');
    const act = await rooms.room(null, { limit: 50 }, null, { scope: 'activity' });
    assert.equal(act.collabs.length, 7, '全部动态照旧不筛');
  } finally {
    await pg.close();
  }
});
