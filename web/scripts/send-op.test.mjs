// T503-2 + FEAT-059①：sendOp POST 抛错按 op_id 对账、前台“等确认”自动收敛、terminal_ticket 回归保护。
// 跑：node --import ./scripts/alias.mjs --test scripts/send-op.test.mjs
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { QueryClient } from '@tanstack/query-core';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const readSrc = (rel) => readFileSync(join(SRC, rel), 'utf8');

const net = { posts: [], gets: [], post: null, status: null, etag: 'etag-1' };
globalThis.__w52SendOpNet = net;

const STUBS = {
  '@client/src/api/workbench': [
    'const n = () => globalThis.__w52SendOpNet;',
    'export const postOutbox = async (body, opts) => { n().posts.push({ body, opts }); return n().post(body, opts); };',
    'export const fetchOutboxStatus = async (opId, opts) => { n().gets.push({ opId, opts }); return n().status(opId, opts); };',
    'export const getSnapshotEtag = () => n().etag;',
  ].join('\n'),
  '@client/src/hooks/use-workbench': [
    "export const ROOM_KEY = ['room'];",
    "export const SETTINGS_KEY = ['settings'];",
    "export const SNAPSHOT_KEY = ['snapshot'];",
    "export const TIDY_KEY = ['tidy'];",
    "export const turnsKey = (k) => ['turns', k];",
  ].join('\n'),
  '@tanstack/react-query': 'export const useQueryClient = () => { throw new Error("not used in node test"); };',
  sonner: 'export const toast = { message: () => {}, success: () => {}, error: () => {} };',
};

registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    return next(specifier, context);
  },
});

const winListeners = new Map();
const docListeners = new Map();
const addTo = (map, type, fn) => {
  if (!map.has(type)) map.set(type, new Set());
  map.get(type).add(fn);
};
const removeFrom = (map, type, fn) => {
  map.get(type)?.delete(fn);
};
const fire = (map, type) => {
  for (const fn of [...(map.get(type) ?? [])]) fn();
};

globalThis.window = {
  setTimeout,
  clearTimeout,
  addEventListener: (type, fn) => addTo(winListeners, type, fn),
  removeEventListener: (type, fn) => removeFrom(winListeners, type, fn),
};
globalThis.document = {
  hidden: false,
  visibilityState: 'visible',
  addEventListener: (type, fn) => addTo(docListeners, type, fn),
  removeEventListener: (type, fn) => removeFrom(docListeners, type, fn),
};

const {
  AWAITING_RECHECK_MS,
  SHORT_OP_WAIT_MS,
  SYNC_RECHECK_COOLDOWN_MS,
  clearTrackedOp,
  hasRecheckableOps,
  postOutboxReconciled,
  recheckAwaitingOps,
  sendOp,
  shortOpWaitMs,
  trackOp,
  trackedOf,
  watchAwaitingOps,
} = await import('../client/src/cv/sendOp.ts');
const { resetSyncMeta, setSyncedAt } = await import('../client/src/lib/syncMeta.ts');
const { snapshotOptimisticGuard } = await import('../client/src/cv/optimisticGuard.ts');

const nextTick = () => new Promise((r) => setTimeout(r, 0));
const flush = async (n = 8) => {
  for (let i = 0; i < n; i += 1) await nextTick();
};

function makeSnap(topicKey, state = '空闲', tone = 'done') {
  return {
    synced_at: '2026-12-27T00:00:00Z',
    butler_key: 'butler',
    topics: [
      { key: topicKey, number: 101, kind: 'topic', title: 'Demo', state, tone, board: '', updated_at: 1000, unseen: false },
    ],
    projects: [],
    questions: [],
  };
}

function httpError(status, message) {
  const err = new Error(message);
  err.response = { status, data: { error: { message } } };
  return err;
}

const usedOps = [];
const usedQcs = [];
function makeQc() {
  const qc = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } });
  usedQcs.push(qc);
  return qc;
}
afterEach(() => {
  net.posts.length = 0;
  net.gets.length = 0;
  net.post = null;
  net.status = null;
  for (const id of usedOps.splice(0)) clearTrackedOp(id);
  for (const qc of usedQcs.splice(0)) qc.clear();
  snapshotOptimisticGuard.clear();
  resetSyncMeta();
  globalThis.document.hidden = false;
  globalThis.document.visibilityState = 'visible';
});

test('T503-2（带 QueryClient）：POST 抛网络错但服务端已落库 done 时，按 op_id 对账无缝转 done，不丢乐观更新、不误报 unsent', async () => {
  const qc = makeQc();
  qc.setQueryData(['snapshot'], makeSnap('t-reconcile-done'));
  const opId = 'op-net-done-1';
  usedOps.push(opId);

  net.post = async () => {
    throw new Error('Network Error');
  };
  net.status = async (id) => ({ op_id: id, kind: 'say', state: 'done', message: '已开下一轮', created_at: '' });

  let sentCount = 0;
  const res = await sendOp(
    { op_id: opId, kind: 'say', topic_key: 't-reconcile-done', payload: { text: '继续执行' } },
    qc,
    () => { sentCount += 1; },
  );

  assert.equal(res.phase, 'done');
  assert.equal(res.message, '已开下一轮');
  assert.equal(sentCount, 1, '对账确认已入队后须触发 onSent');
  assert.equal(net.gets.length, 1);
  assert.equal(net.gets[0].opId, opId);
  assert.equal(trackedOf(opId)?.phase, 'done');
  // 乐观更新在 done 时保留（不回滚为“空闲”）
  const snap = qc.getQueryData(['snapshot']);
  assert.equal(snap.topics[0].state, '在做');
  await res.settled;
});

test('T503-2（带 QueryClient）：POST 抛 502 且首次对账抖动、二次查到 new 时，无缝转入跟踪收敛，不误报 unsent', async () => {
  const qc = makeQc();
  qc.setQueryData(['snapshot'], makeSnap('t-reconcile-new'));
  const opId = 'op-502-new-1';
  usedOps.push(opId);

  net.post = async () => {
    throw httpError(502, 'Bad Gateway');
  };
  let probes = 0;
  net.status = async (id) => {
    probes += 1;
    if (probes === 1) throw new Error('ECONNRESET');
    if (probes === 2) return { op_id: id, kind: 'say', state: 'new', message: '', created_at: '' };
    return { op_id: id, kind: 'say', state: 'done', message: '已作为补充交给任务 #8', created_at: '' };
  };

  let sentCount = 0;
  const res = await sendOp(
    { op_id: opId, kind: 'say', topic_key: 't-reconcile-new', payload: { text: '补一句' } },
    qc,
    () => { sentCount += 1; },
  );

  assert.equal(res.phase, 'done');
  assert.equal(res.message, '已作为补充交给任务 #8');
  assert.equal(sentCount, 1);
  assert.ok(probes >= 3, `应先重试对账拿到 new，再经 trackReceipt 拿到 done，实际 probes=${probes}`);
  assert.equal(trackedOf(opId)?.phase, 'done');
  await res.settled;
});

test('T503-2（带 QueryClient）：POST 抛错但服务端已落库并回执 failed 时，触发 onSent、回滚乐观态并返回 failed 而非 unsent', async () => {
  const qc = makeQc();
  qc.setQueryData(['snapshot'], makeSnap('t-reconcile-fail'));
  const opId = 'op-net-failed-1';
  usedOps.push(opId);

  net.post = async () => {
    throw new Error('timeout of 10000ms exceeded');
  };
  net.status = async (id) => ({ op_id: id, kind: 'say', state: 'failed', message: '话题已停止', created_at: '' });

  let sentCount = 0;
  const res = await sendOp(
    { op_id: opId, kind: 'say', topic_key: 't-reconcile-fail', payload: { text: 'hi' } },
    qc,
    () => { sentCount += 1; },
  );

  assert.equal(res.phase, 'failed');
  assert.equal(res.message, '话题已停止');
  assert.equal(sentCount, 1);
  // failed 时须回滚乐观态回“空闲”
  assert.equal(qc.getQueryData(['snapshot']).topics[0].state, '空闲');
  await res.settled;
});

test('T503-2（无 QueryClient 重载）：POST 抛网络错后按 op_id 对账，查到 done 或 new 均不误报 unsent', async () => {
  const opDone = 'op-noqc-done';
  net.post = async () => {
    throw new Error('Network Error');
  };
  net.status = async (id) => ({ op_id: id, kind: 'terminal_ticket', state: 'done', message: '{"ticket":"t1"}', created_at: '' });

  let sent1 = 0;
  const r1 = await sendOp(
    { op_id: opDone, kind: 'terminal_ticket', payload: { cwd: '/repo' } },
    () => { sent1 += 1; },
  );
  assert.equal(r1.phase, 'done');
  assert.equal(r1.message, '{"ticket":"t1"}');
  assert.equal(sent1, 1);

  const opNew = 'op-noqc-new';
  let calls = 0;
  net.status = async (id) => {
    calls += 1;
    if (calls === 1) return { op_id: id, kind: 'terminal_ticket', state: 'new', message: '', created_at: '' };
    return { op_id: id, kind: 'terminal_ticket', state: 'done', message: '{"ticket":"t2"}', created_at: '' };
  };
  let sent2 = 0;
  const r2 = await sendOp(
    { op_id: opNew, kind: 'terminal_ticket', payload: { cwd: '/repo' } },
    () => { sent2 += 1; },
  );
  assert.equal(r2.phase, 'done');
  assert.equal(r2.message, '{"ticket":"t2"}');
  assert.equal(sent2, 1);
  assert.ok(calls >= 2);
});

test('T503-2：明确 HTTP 4xx 业务拒收（400/409/429）不发对账 GET，直接回滚乐观态并返回 unsent', async () => {
  for (const [status, msg] of [[400, '参数不对'], [409, '页面版本旧，请刷新'], [429, '请求过频']]) {
    net.gets.length = 0;
    const qc = makeQc();
    qc.setQueryData(['snapshot'], makeSnap(`t-4xx-${status}`));
    const opId = `op-4xx-${status}`;
    usedOps.push(opId);

    net.post = async () => {
      throw httpError(status, msg);
    };
    net.status = async () => {
      throw new Error('4xx 拒收不应触发 GET 对账');
    };

    let sentCount = 0;
    const res = await sendOp(
      { op_id: opId, kind: 'say', topic_key: `t-4xx-${status}`, payload: { text: 'test' } },
      qc,
      () => { sentCount += 1; },
    );

    assert.equal(res.phase, 'unsent');
    assert.equal(res.message, msg);
    assert.equal(sentCount, 0);
    assert.equal(net.gets.length, 0, `HTTP ${status} 不应发 GET 对账`);
    assert.equal(qc.getQueryData(['snapshot']).topics[0].state, '空闲', '乐观更新应回滚');
  }
});

test('T503-2：POST 抛网络错后对账返回 404 确认未入队，立即停止探测、回滚乐观态并返回 unsent', async () => {
  const qc = makeQc();
  qc.setQueryData(['snapshot'], makeSnap('t-404'));
  const opId = 'op-net-404';
  usedOps.push(opId);

  net.post = async () => {
    throw new Error('Failed to fetch');
  };
  net.status = async () => {
    throw httpError(404, '没有这条发件');
  };

  let sentCount = 0;
  const res = await sendOp(
    { op_id: opId, kind: 'say', topic_key: 't-404', payload: { text: '未到达' } },
    qc,
    () => { sentCount += 1; },
  );

  assert.equal(res.phase, 'unsent');
  assert.equal(res.message, 'Failed to fetch');
  assert.equal(sentCount, 0);
  assert.equal(net.gets.length, 1, '收到 404 应立即停探，只问 1 次');
  assert.equal(qc.getQueryData(['snapshot']).topics[0].state, '空闲');
});

test('T503-2：postOutboxReconciled 对 408 请求超时允许按 op_id 对账救回', async () => {
  const opId = 'op-408-ok';
  net.post = async () => {
    throw httpError(408, 'Request Timeout');
  };
  net.status = async (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });

  const out = await postOutboxReconciled(
    { op_id: opId, kind: 'say', topic_key: 't-408', payload: { text: 'hello' } },
    { waitMs: 2000, reconcileDelays: [0] },
  );
  assert.equal(out.op_id, opId);
  assert.equal(out.state, 'new');
  assert.equal(net.gets.length, 1);
});

test('FEAT-059①：前台常驻“等确认（timeout）”随 synced_at 前进（带 5s 冷却）与前后台切回/联网恢复自动收敛，仍为 new 时保持 timeout 不闪回 waiting', async () => {
  const realNow = Date.now;
  const qc = makeQc();
  const opId = 'op-fg-converge-1';
  usedOps.push(opId);
  const stop = watchAwaitingOps(qc);

  try {
    // 1) 通过真实 trackOp 走入 timeout 态（先在真实时钟下迅速过期）
    net.status = async (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });
    const timed = await trackOp(
      qc,
      { op_id: opId, kind: 'say', topic_key: 't-fg', payload: { text: '查一下状态' } },
      { ms: 1, mark: null },
    );
    assert.equal(timed.phase, 'timeout');
    assert.equal(trackedOf(opId)?.phase, 'timeout');
    assert.equal(hasRecheckableOps(), true);
    net.gets.length = 0;

    // 冻结时钟测 5s 冷却窗口
    let now = 9_000_000;
    Date.now = () => now;

    // 2) synced_at 前进时服务端仍为 new：发起 1 次复查，保持 timeout 不闪回 waiting
    setSyncedAt('2026-12-27T00:10:00.000Z');
    await flush();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 1);
    assert.equal(trackedOf(opId)?.phase, 'timeout', '仍为 new 时不得闪回 waiting');
    assert.equal(hasRecheckableOps(), true);

    // 3) 冷却期内再次推进 synced_at 不重复轰炸
    now += SYNC_RECHECK_COOLDOWN_MS - 500;
    setSyncedAt('2026-12-27T00:10:02.000Z');
    await flush();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 1);

    // 4) 切到后台时 synced_at 推进不复查；切回前台时立即复查并收敛到 done
    now += 1_000;
    globalThis.document.hidden = true;
    globalThis.document.visibilityState = 'hidden';
    fire(docListeners, 'visibilitychange');
    setSyncedAt('2026-12-27T00:10:10.000Z');
    await flush();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 1, '后台态不发起复查');

    net.status = async (id) => ({
      op_id: id,
      kind: 'say',
      state: 'done',
      message: '已开下一轮',
      created_at: '',
      patched: { items: [{ type: 'topic', key: 't-fg' }] },
    });
    globalThis.document.hidden = false;
    globalThis.document.visibilityState = 'visible';
    fire(docListeners, 'visibilitychange');
    await flush(15);

    assert.equal(net.gets.filter((g) => g.opId === opId).length, 2);
    assert.equal(trackedOf(opId)?.phase, 'done');
    assert.equal(trackedOf(opId)?.message, '已开下一轮');
    assert.equal(hasRecheckableOps(), false, '收敛后自动清空待复查队列');
    assert.equal(AWAITING_RECHECK_MS, 10_000);
    assert.equal(SYNC_RECHECK_COOLDOWN_MS, 5_000);
  } finally {
    stop();
    Date.now = realNow;
  }
});

test('FEAT-059①：online 恢复联网与显式 recheckAwaitingOps 均能把 timeout 操作收敛到 failed/done，404 自动摘除', async () => {
  const qc = makeQc();
  const opOnline = 'op-online-converge';
  const opGone = 'op-404-drop';
  usedOps.push(opOnline, opGone);
  const stop = watchAwaitingOps(qc);

  try {
    net.status = async (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });
    await trackOp(qc, { op_id: opOnline, kind: 'say', topic_key: 't-net', payload: { text: 'a' } }, { ms: 1, mark: null });
    await trackOp(qc, { op_id: opGone, kind: 'say', topic_key: 't-net', payload: { text: 'b' } }, { ms: 1, mark: null });
    assert.equal(hasRecheckableOps(), true);
    net.gets.length = 0;

    net.status = async (id) => {
      if (id === opGone) throw httpError(404, '没有这条发件');
      return { op_id: id, kind: 'say', state: 'failed', message: '已被取消', created_at: '' };
    };
    fire(winListeners, 'online');
    await flush(15);

    assert.equal(trackedOf(opOnline)?.phase, 'failed');
    assert.equal(trackedOf(opOnline)?.message, '已被取消');
    assert.equal(hasRecheckableOps(), false, 'failed 收敛且 404 摘除后不再残留待复查项');

    // 窗口重聚焦（focus）同样能把 timeout 操作收敛到 done
    const opFocus = 'op-focus-converge';
    usedOps.push(opFocus);
    net.status = async (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });
    await trackOp(qc, { op_id: opFocus, kind: 'say', topic_key: 't-net', payload: { text: 'c' } }, { ms: 1, mark: null });
    assert.equal(trackedOf(opFocus)?.phase, 'timeout');
    net.status = async (id) => ({
      op_id: id,
      kind: 'say',
      state: 'done',
      message: '已聚焦收敛',
      created_at: '',
      patched: { items: [{ type: 'topic', key: 't-net' }] },
    });
    const realNow = Date.now;
    Date.now = () => realNow() + SYNC_RECHECK_COOLDOWN_MS + 1_000;
    try {
      fire(winListeners, 'focus');
      await flush(15);
    } finally {
      Date.now = realNow;
    }
    assert.equal(trackedOf(opFocus)?.phase, 'done');
    assert.equal(trackedOf(opFocus)?.message, '已聚焦收敛');
    assert.equal(hasRecheckableOps(), false);

    // 再显式调一次 recheckAwaitingOps 不再发任何请求
    const before = net.gets.length;
    await recheckAwaitingOps(qc);
    assert.equal(net.gets.length, before);
  } finally {
    stop();
  }
});

test('回归保护：SHORT_OP_KINDS 完整保留 T536 terminal_ticket，且 use-workbench.ts 接入前台收敛并严守 T387 SSE/退避与无 window.focus 约定', () => {
  assert.equal(shortOpWaitMs('terminal_ticket'), SHORT_OP_WAIT_MS, 'T536 terminal_ticket 须继续走短操作 1 跳快路径');
  assert.equal(shortOpWaitMs('say'), SHORT_OP_WAIT_MS);
  assert.equal(shortOpWaitMs('upgrade'), 0);

  const wbSrc = readSrc('hooks/use-workbench.ts');
  assert.match(wbSrc, /watchAwaitingOps/u);
  assert.match(wbSrc, /recheckAwaitingOps/u);
  assert.match(wbSrc, /postOutboxReconciled/u);
  assert.match(wbSrc, /isTopicSseConnected/u, 'T387 SSE 连接判断不可破坏');
  assert.match(wbSrc, /getChannelPollCtrl/u, 'per-channel 独立退避控制器不可破坏');
  assert.doesNotMatch(wbSrc, /addEventListener\(['"]focus['"]/u, 'use-workbench.ts 严守不加 window.focus 监听');
});
