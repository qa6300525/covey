// 问题卡的回答带附件（数据约定 v100）：网页服务端照 say 的规矩校验 answer 的 files、reuse_images，
// 只带附件不写字也放行；落库前同样核对附件传完没过期；回答那一轮的附件摘要行原样放行给页面。
import assert from 'node:assert/strict';
import test from 'node:test';
import { CONTRACT_VERSION, UPLOAD_MAX_FILES } from '../shared/api.interface.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { turnAttachmentsOf } from '../server/modules/workbench/workbench.shapes.ts';

const REQ = { topic_key: 't1' };
const TOKEN = 'tok123456789';
const file = (n, extra = {}) => ({ id: String(n).repeat(32).slice(0, 32), name: `截图-${n}.png`, mime: 'image/png', size: 2048, ...extra });
const check = (payload) => checkOutbox('answer', { token: TOKEN, ...payload }, REQ);

test('数据约定升到 v100', () => {
  assert.ok(CONTRACT_VERSION >= 100);
});

test('只带附件不写字的回答放行：单题作答、只交附件当补充说明、交给你定都行', () => {
  assert.doesNotThrow(() => check({ answers: {}, note: '', files: [file(1)] }));
  assert.doesNotThrow(() => check({ files: [file(1), file(2, { name: 'notes.md', mime: 'text/markdown' })] }));
  assert.doesNotThrow(() => check({ skip: true, note: '', files: [file(1)] }));
  assert.doesNotThrow(() => check({ delegate: true, files: [file(1)] }));
  assert.doesNotThrow(() => check({ answers: {}, reuse_images: ['a'.repeat(32)] }));
  assert.doesNotThrow(() => check({ answers: { q1: '标题错位' }, files: [file(1)] }));
});

test('没附件时规矩照旧：什么都没写还是拒收', () => {
  assert.throws(() => check({ answers: {}, note: '' }), /先答题，或写上补充说明再提交/u);
  assert.throws(() => check({ answers: {}, files: [] }), /先答题，或写上补充说明再提交/u);
  assert.throws(() => check({ skip: true, note: ' ' }), /补充说明是空的/u);
  assert.throws(() => check({ skip: true, reuse_images: [] }), /补充说明是空的/u);
});

test('附件的形状和上限同 say：不是数组、编号不对、超过个数、超过大小都拒收', () => {
  assert.throws(() => check({ files: 'a.png' }), /files 要是数组/u);
  assert.throws(() => check({ files: [file(1, { id: '../x' })] }), /附件 id 不合法/u);
  assert.throws(() => check({ files: [file(1, { size: 0 })] }), /附件大小不合法/u);
  assert.throws(() => check({ files: [file(1, { size: 21 * 1024 * 1024 })] }), /附件大小不合法/u);
  assert.throws(() => check({ files: Array.from({ length: UPLOAD_MAX_FILES + 1 }, (_, i) => file(i % 10)) }), /最多 9 个附件/u);
  assert.throws(() => check({ reuse_images: ['not-hex'] }), /复用图片 id 不合法/u);
  assert.throws(() => check({ delegate: true, files: 'x' }), /files 要是数组/u, '交给你定带的附件也要校验');
});

test('复用历史图片的编号统一成小写并去重，和 say 一样', () => {
  const payload = { token: TOKEN, answers: {}, reuse_images: ['AB'.repeat(16), 'ab'.repeat(16)] };
  checkOutbox('answer', payload, REQ);
  assert.deepEqual(payload.reuse_images, ['ab'.repeat(16)]);
});

test('不处理、撤销和先等我只看 token，带不带附件都不挡', () => {
  assert.doesNotThrow(() => check({ aside: true }));
  assert.doesNotThrow(() => check({ restore: true, files: 'ignored' }));
  assert.doesNotThrow(() => check({ hold_auto: true }));
});

test('落库前核对附件：answer 带的附件没传完或过期就整单拒收，传完了才写进发件箱', async () => {
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  let ready = 0;
  const seen = [];
  const db = {
    execute: async (q) => {
      const { sql } = dialect.sqlToQuery(q);
      seen.push(sql);
      if (/from uploads/u.test(sql)) return [{ n: ready }];
      if (/^insert into outbox/u.test(sql.trim())) return [{ seq: seen.length, op_id: `op${seen.length}`, state: 'new' }];
      return [];
    },
  };
  const store = new OutboxStore(db);
  const req = (opId) => ({ op_id: opId, kind: 'answer', topic_key: 't1', payload: { token: TOKEN, answers: {}, files: [file(1), file(2)] } });
  await assert.rejects(store.addOutbox(req('op-half')), /有附件没传完或已过期，删掉重传/u);
  assert.ok(!seen.some((x) => /^insert into outbox/u.test(x.trim())), '没传完的不写进发件箱');
  ready = 2;
  const row = await store.addOutbox(req('op-ok'));
  assert.equal(row.state, 'new');
  assert.ok(seen.some((x) => /^insert into outbox/u.test(x.trim())));
});

test('不处理、撤销和先等我的 answer 落库时也不看附件，不去查上传表', async () => {
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const seen = [];
  const db = {
    execute: async (q) => {
      const { sql } = dialect.sqlToQuery(q);
      seen.push(sql);
      if (/from uploads/u.test(sql)) return [{ n: 0 }];
      if (/^insert into outbox/u.test(sql.trim())) return [{ seq: seen.length, op_id: `op${seen.length}`, state: 'new' }];
      return [];
    },
  };
  const store = new OutboxStore(db);
  for (const [opId, extra] of [['op-aside', { aside: true, files: 'ignored' }], ['op-restore', { restore: true, files: [file(1)] }],
    ['op-hold', { hold_auto: true, files: [file(2)] }]]) {
    const row = await store.addOutbox({ op_id: opId, kind: 'answer', topic_key: 't1', payload: { token: TOKEN, ...extra } });
    assert.equal(row.state, 'new', opId);
  }
  assert.ok(!seen.some((x) => /from uploads/u.test(x)), '这几种不查上传表');
});

test('回答那一轮的附件摘要行原样给页面，形状不对的不给', () => {
  assert.deepEqual(turnAttachmentsOf(['附件：图片 1 张、文件 1 个']), ['附件：图片 1 张、文件 1 个']);
  assert.deepEqual(turnAttachmentsOf([' 附件：文件 2 个 ', '', 3]), ['附件：文件 2 个'], '空的和不是字符串的丢掉');
  assert.equal(turnAttachmentsOf('附件：图片 1 张'), undefined);
  assert.equal(turnAttachmentsOf([]), undefined);
  assert.equal(turnAttachmentsOf(['  ']), undefined);
  assert.equal(turnAttachmentsOf(['x'.repeat(300)])[0].length, 200);
});
