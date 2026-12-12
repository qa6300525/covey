// sendOp 发件后怎么收回执：POST 一跳就回了 done 时什么情况下直接收工，什么情况下还得按 op_id 再问一次回执。
// 只把网络请求和几个 React 数据钩子换成假的，sendOp、trackOp、opTrack、pendingOps 都跑真代码。跑：npm run test:sendop
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { QueryClient } from '@tanstack/query-core';

const net = { posts: [], gets: [], post: null, status: null };
globalThis.__sendOpTestNet = net;

const STUBS = {
  '@client/src/api/workbench': [
    'const n = () => globalThis.__sendOpTestNet;',
    'export const postOutbox = async (body, waitSec) => { n().posts.push({ body, waitSec }); return n().post(body); };',
    'export const fetchOutboxStatus = async (opId, waitSec) => { n().gets.push({ opId, waitSec }); return n().status(opId); };',
  ].join('\n'),
  '@client/src/hooks/use-workbench': [
    "export const MEMORY_KEY = ['memory'], QUOTA_KEY = ['quota'], ROOM_KEY = ['room'], SCHEDULES_KEY = ['schedules'];",
    "export const SETTINGS_KEY = ['settings'], SNAPSHOT_KEY = ['snapshot'], TIDY_KEY = ['tidy'], UPGRADE_KEY = ['upgrade'];",
    "export const projectKey = (k) => ['project', k]; export const turnsKey = (k) => ['turns', k];",
  ].join('\n'),
  '@client/src/hooks/use-plugins': "export const PLUGINS_INDEX_KEY = ['plugins']; export const pluginDetailKey = (id) => ['plugin', id];",
  '@client/src/lib/conv-store': [
    'export const clearSeenSent = () => {}; export const flushDrafts = () => {}; export const getDraft = () => "";',
    'export const markSeenSent = () => {}; export const setDraft = () => {};',
  ].join('\n'),
};

registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    return next(specifier, context);
  },
});

// opTrack 的等待用 window.setTimeout
globalThis.window = { setTimeout, clearTimeout };
const { sendOp } = await import('../client/src/cv/sendOp.ts');
const PO = await import('../client/src/data/pendingOps.ts');

afterEach(() => {
  net.posts.length = 0;
  net.gets.length = 0;
  net.post = null;
  net.status = null;
});

const ARTIFACT = { key: 'ab'.repeat(12), name: 'report.md', ext: '.md', size: 12, kind: 'text', text: '# 结论\n', encoding: 'utf-8', truncated: false };
const STEPS = { steps: [{ seq: 1, text: '读代码' }], total: 1 };

const NEEDS_DATA = [
  { kind: 'artifact_fetch', payload: { job_id: '7', key: ARTIFACT.key }, data: ARTIFACT },
  { kind: 'steps_fetch', payload: { job_id: '7' }, data: STEPS },
  { kind: 'note_op', payload: { action: 'fetch' }, data: { meta: null } },
  { kind: 'share_doc', payload: { job_id: '7' }, data: { url: 'https://example.feishu.cn/docx/Share1' } },
];

for (const c of NEEDS_DATA) {
  test(`${c.kind}：POST 复用到已回执的旧单却没带 data（旧服务端）时，按旧 op_id 再问一次回执把数据取回来`, async () => {
    net.post = () => ({ seq: 5185, op_id: 'old-op', state: 'done' });
    net.status = (opId) => ({ op_id: opId, kind: c.kind, state: 'done', message: '', created_at: '', data: c.data });
    const res = await sendOp({ op_id: `new-op-${c.kind}`, kind: c.kind, topic_key: 't9', payload: c.payload }, new QueryClient());
    assert.equal(res.phase, 'done');
    assert.deepEqual(res.data, c.data, '拿到的是旧单的结果数据');
    assert.deepEqual(net.gets.map((g) => g.opId), ['old-op'], '问的是复用到的旧单，只问一次');
  });
}

test('POST 复用直接带回 data（新服务端）时一跳收工，不再多问一次回执', async () => {
  net.post = () => ({ seq: 5185, op_id: 'old-op', state: 'done', message: '', data: ARTIFACT });
  net.status = () => assert.fail('带了 data 不该再问');
  const res = await sendOp({ op_id: 'new-op', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key: ARTIFACT.key } }, new QueryClient());
  assert.equal(res.phase, 'done');
  assert.deepEqual(res.data, ARTIFACT);
  assert.equal(net.gets.length, 0);
});

test('不靠结果数据的操作 POST 回了 done 照旧直接收工；failed 也不再追问', async () => {
  net.status = () => assert.fail('不该再问');
  net.post = (body) => ({ seq: 1, op_id: body.op_id, state: 'done' });
  const pin = await sendOp({ op_id: 'pin-op', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  assert.equal(pin.phase, 'done');
  net.post = (body) => ({ seq: 2, op_id: body.op_id, state: 'failed', message: '文件不在了' });
  const gone = await sendOp({ op_id: 'af-failed', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key: ARTIFACT.key } }, new QueryClient());
  assert.equal(gone.phase, 'failed');
  assert.equal(gone.message, '文件不在了');
  assert.equal(net.gets.length, 0);
});

/* 回执从几处同时来、先后不定（opCore.nextPhase）：以前各处各写各的阶段，下面三种先后都会错 */

const turnsWith = (row) => ({ topic: { key: 't9', kind: 'topic', state: '在做' }, turns: [], outbox: [row], question: null });
const snapOf = (title) => ({ synced_at: 's', butler_key: null, projects: [], topics: [{ key: 't9', kind: 'topic', title, title_custom: false, state: '空闲', updated_at: 1 }], questions: [] });

test('等回执时发件箱那一行先说了拒收，接着页面走开、回执按超时收场：还是拒收，改名不再叠回去（以前改回等 Covey 确认，最长挂 24 小时）', async () => {
  let left = false;
  net.post = (body) => ({ seq: 1, op_id: body.op_id, state: 'new' });
  net.status = (opId) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: opId, kind: 'topic_rename', state: 'failed', message: '标题太长' }));
    left = true;
    return { op_id: opId, kind: 'topic_rename', state: 'new', message: '', created_at: '' };
  };
  const res = await sendOp({ op_id: 'rn-late', kind: 'topic_rename', topic_key: 't9', payload: { title: '新名字' } }, new QueryClient(), undefined, () => left);
  assert.equal(res.phase, 'timeout');
  assert.equal(PO.pendingOps.get('rn-late').phase, 'failed');
  assert.equal(PO.overlaySnapshot(snapOf('旧名字'), PO.pendingOps.snapshotOps()).topics[0].title, '旧名字', '拒收的改名不再画上去');
  PO.pendingOps.remove('rn-late');
});

test('Covey 已经办好了，这页的 POST 才报错：还是办好，不画成没发出去、也不回 unsent 让你再发一遍', async () => {
  net.post = (body) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: body.op_id, kind: 'topic_pin', state: 'done', message: '' }));
    throw new Error('网络断了一下');
  };
  net.status = () => assert.fail('POST 报错了不该再问');
  const res = await sendOp({ op_id: 'pin-late-error', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  assert.equal(res.phase, 'done');
  assert.equal(PO.pendingOps.get('pin-late-error').phase, 'done');
  PO.pendingOps.remove('pin-late-error');
});

test('POST 的回包比发件箱那一行晚到：办好以后不再退回等回执', async () => {
  net.post = (body) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: body.op_id, kind: 'topic_pin', state: 'done', message: '' }));
    return { seq: 3, op_id: body.op_id, state: 'new' };
  };
  net.status = (opId) => ({ op_id: opId, kind: 'topic_pin', state: 'done', message: '', created_at: '' });
  const phases = [];
  const off = PO.pendingOps.subscribeOp('pin-late-reply', () => phases.push(PO.pendingOps.get('pin-late-reply')?.phase));
  const res = await sendOp({ op_id: 'pin-late-reply', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  off();
  assert.equal(res.phase, 'done');
  assert.ok(phases.includes('done'));
  assert.deepEqual(phases.slice(phases.indexOf('done')).filter((p) => p !== 'done'), [], `办好以后的阶段：${phases.join(' → ')}`);
  PO.pendingOps.remove('pin-late-reply');
});
