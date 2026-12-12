// 乐观操作的纯核心（client/src/data/opCore.ts）和接着它的薄仓（data/pendingOps.ts）、旧发件接口（lib/conv-store.ts）：
// 1. 基于模型的随机状态机：拿 Lean 模型导出的转移表（tests/golden/formal/web_ops.json）当参照，fast-check 随机排一串事件——
//    登记、POST 回包或报错、回执超时、重查、Covey 的结论（晚到、重复、和发件箱那一行一起来）、新快照（对上了的、还是旧的）、
//    时间往前走——每一步核对薄仓里每条操作的阶段、叠不叠到视图上、留不留；
// 2. 模型导出的每串事件在真薄仓里重放一遍；
// 3. 多标签页往 IndexedDB 合并：本页收掉的不复活、新的为准、删掉记号粘住、同一份并两次一样；
// 4. 改前会错的先后：Covey 已经办好了，这页的 POST 才报错（以前画成“没发出去”，你会再发一遍）。
// 跑：npm run test:opcore
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import fc from 'fast-check';
import * as C from '../client/src/data/opCore.ts';
import * as PO from '../client/src/data/pendingOps.ts';
import { addPending, patchPending } from '../client/src/lib/conv-store.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(readFileSync(join(HERE, '..', '..', 'tests', 'golden', 'formal', 'web_ops.json'), 'utf8'));
const read = (rel) => readFileSync(join(HERE, '..', 'client', 'src', rel), 'utf8');
/** Lean 模型的转移表：参照，不调 opCore.nextPhase */
const STEP = new Map(cases.step.map(([p, e, n]) => [`${p}/${e}`, n]));
const spec = (phase, ev) => STEP.get(`${phase}/${ev}`);
const VERDICT = new Set(['done', 'failed']);
const DRAWN = new Set(['sending', 'waiting', 'awaiting_confirm', 'done']);
const TOPICS = ['ta', 'tb'];

/* ---------- 基于模型的随机状态机 ---------- */

/** 模型：每条操作的阶段、时刻、服务端定好的结论（同一条只会有一个结论）、收到过结论没有；服务端每个话题的标题和在不在做 */
function freshWorld() {
  const clock = { t: 1_800_000_000_000 };
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock.t });
  const model = { ops: new Map(), n: 0, title: { ta: '旧名', tb: '旧名' }, running: { ta: true, tb: true }, clock };
  return { model: () => model, real: () => store };
}

const ids = (m) => [...m.ops.keys()];
const pick = (m, i) => ids(m)[i % m.ops.size];

/** 和服务端对上了没有：改名看标题，停止看还在不在做；发送中、被后来的盖过还在等回执的都不算（pendingOps.ts isConvergedBy*） */
function converged(m, op, via) {
  if (op.phase === 'sending' || (op.superseded && op.phase === 'waiting')) return false;
  if (op.kind === 'stop') return !m.running[op.topic];
  return via === 'snapshot' && m.title[op.topic] === op.title;
}

/** 规格：对账时留不留（不调 opCore.retainOp） */
function keep(m, op, conv) {
  if (op.phase === 'failed' || op.phase === 'unsent') return true;
  if (m.clock.t - op.createdAt >= 86_400_000) return false;
  if (op.phase === 'done' && m.clock.t - op.doneAt >= 60_000) return false;
  return !conv;
}

function sweep(m, via, topic) {
  for (const [id, op] of [...m.ops]) {
    if (topic && op.topic !== topic) continue;
    if (!keep(m, op, converged(m, op, via))) m.ops.delete(id);
  }
}

function hear(m, op, ev) {
  const was = op.phase;
  op.phase = spec(was, ev);
  if (op.phase !== was && op.phase === 'done') op.doneAt = m.clock.t;
  if (VERDICT.has(ev)) op.heard = true;
}

const commands = [
  fc.record({ kind: fc.constantFrom('topic_rename', 'stop'), topic: fc.constantFrom(...TOPICS), title: fc.constantFrom('甲', '乙'), verdict: fc.constantFrom('done', 'failed') }).map((c) => ({
    check: () => true,
    run(m, store) {
      m.n += 1;
      const opId = `op${m.n}`;
      const slot = c.kind === 'topic_rename' ? `rename:${c.topic}` : '';
      let superseded = false;
      for (const [id, op] of [...m.ops]) {
        if (slot && op.slot === slot) {
          m.ops.delete(id);
          superseded = true;
        }
      }
      m.ops.set(opId, { kind: c.kind, topic: c.topic, title: c.title, slot, verdict: c.verdict, phase: 'sending', createdAt: m.clock.t, doneAt: 0, superseded, heard: false });
      store.upsert({
        opId,
        kind: c.kind,
        outboxKind: c.kind,
        topicKey: c.topic,
        phase: 'sending',
        message: '',
        createdAt: m.clock.t,
        updatedAt: m.clock.t,
        settled: false,
        intent: c.kind === 'topic_rename' ? { type: 'topic_rename', title: c.title } : { type: 'stop' },
      });
    },
    toString: () => `登记 ${c.kind} ${c.topic} ${c.title}（服务端会说 ${c.verdict}）`,
  })),
  // 本页收到的消息：POST 回包、报错、重查说还排着、超时；或者 Covey 的结论（一条操作的结论只有一个，可以来好几次）
  fc.record({ i: fc.nat(), ev: fc.constantFrom('posted', 'lost', 'queued', 'timeout', 'verdict') }).map((c) => ({
    check: (m) => m.ops.size > 0,
    run(m, store) {
      const id = pick(m, c.i);
      const op = m.ops.get(id);
      const ev = c.ev === 'verdict' ? op.verdict : c.ev;
      hear(m, op, ev);
      store.apply(id, ev, { message: '' });
    },
    toString: () => `第 ${c.i} 条收到 ${c.ev}`,
  })),
  // 话题轮次带回来发件箱那一行（这条操作的结论），接着按这份轮次对账
  fc.record({ i: fc.nat() }).map((c) => ({
    check: (m) => m.ops.size > 0,
    run(m, store) {
      const id = pick(m, c.i);
      const op = m.ops.get(id);
      hear(m, op, op.verdict);
      sweep(m, 'turns', op.topic);
      const state = m.running[op.topic] ? '在做' : '空闲';
      store.reconcileTurns(op.topic, { topic: { key: op.topic, kind: 'topic', state }, turns: [], outbox: [{ op_id: id, kind: op.kind, state: op.verdict, message: '' }], question: null });
    },
    toString: () => `第 ${c.i} 条那个话题的轮次带回发件箱那一行`,
  })),
  // Covey 真的办了某一条：标题改了、停下了（快照还没到）
  fc.record({ i: fc.nat() }).map((c) => ({
    check: (m) => m.ops.size > 0,
    run(m) {
      const op = m.ops.get(pick(m, c.i));
      if (op.kind === 'stop') m.running[op.topic] = false;
      else m.title[op.topic] = op.title;
    },
    toString: () => `服务端办了第 ${c.i} 条`,
  })),
  fc.constantFrom(...TOPICS).map((topic) => ({
    check: () => true,
    run(m) {
      m.running[topic] = true;
    },
    toString: () => `${topic} 又开始做了`,
  })),
  // 新快照到了：按服务端现在的样子（可能还是旧的）对账
  fc.constant({
    check: () => true,
    run(m, store) {
      sweep(m, 'snapshot');
      const topics = TOPICS.map((key) => ({ key, kind: 'topic', title: m.title[key], title_custom: m.title[key] !== '旧名', state: m.running[key] ? '在做' : '空闲', tone: m.running[key] ? 'running' : 'done', updated_at: 1 }));
      store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics, questions: [] }, m.clock.t);
    },
    toString: () => '新快照到了',
  }),
  fc.constantFrom(1, 59_999, 60_000, 3_600_000, 86_400_000).map((ms) => ({
    check: () => true,
    run(m) {
      m.clock.t += ms;
    },
    toString: () => `过了 ${ms} 毫秒`,
  })),
];

function agree(m, store) {
  const drawn = new Set(store.snapshotOps().map((op) => op.opId));
  for (const [id, op] of m.ops) {
    const got = store.get(id);
    assert.ok(got, `${id} 还该留着（${op.phase}）`);
    assert.equal(got.phase, op.phase, `${id} 的阶段`);
    if (op.heard) assert.equal(got.phase, op.verdict, `${id}：Covey 说过 ${op.verdict}，页面上就一直是它`);
    assert.equal(drawn.has(id), DRAWN.has(op.phase), `${id} 叠不叠到视图上`);
  }
  for (const op of store.all()) assert.ok(m.ops.has(op.opId), `${op.opId} 该收掉了还留着（${op.phase}）`);
}

test('随机先后的回执、发件箱那一行、新旧快照和时间：薄仓里每条操作的阶段、叠不叠、留不留都和模型一样', () => {
  const real = (cmd) => ({
    check: cmd.check,
    run(w, store) {
      cmd.run(w, store);
      agree(w, store);
    },
    toString: cmd.toString,
  });
  fc.assert(
    fc.property(fc.commands(commands.map((a) => a.map(real)), { maxCommands: 60, size: 'medium' }), (cmds) => {
      const world = freshWorld();
      fc.modelRun(() => ({ model: world.model(), real: world.real() }), cmds);
    }),
    { numRuns: 300 },
  );
});

test('模型导出的每串事件（最多三条，含重复和乱序）在真薄仓里走一遍，阶段和叠不叠都和模型一样', () => {
  let clock = 1_800_000_000_000;
  for (const [start, events, want] of cases.runs) {
    const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
    store.upsert({ opId: 'r', kind: 'topic_pin', outboxKind: 'topic_pin', topicKey: 't', phase: start, message: '', createdAt: clock, updatedAt: clock, settled: false, intent: { type: 'topic_pin', pinned: true, at: clock } });
    for (const ev of events) {
      clock += 1;
      store.apply('r', ev, { message: '' });
    }
    assert.equal(store.get('r').phase, want, `${start} → ${events.join(' → ')}`);
    assert.equal(store.snapshotOps().some((op) => op.opId === 'r'), DRAWN.has(want));
  }
});

/* ---------- 多标签页合并 ---------- */

const anOp = fc.record({
  opId: fc.constantFrom('a', 'b', 'c', 'd'),
  topicKey: fc.constantFrom('t1', 't2'),
  kind: fc.constantFrom('topic_rename', 'stop', 'say'),
  phase: fc.constantFrom(...C.OP_PHASES),
  updatedAt: fc.integer({ min: 1, max: 5 }),
  dismissed: fc.boolean(),
}).map((o) => ({
  ...o,
  outboxKind: o.kind,
  message: '',
  createdAt: 0,
  settled: false,
  intent: o.kind === 'topic_rename' ? { type: 'topic_rename', title: 'x' } : o.kind === 'stop' ? { type: 'stop' } : { type: 'say', text: 'x', baseSeq: 0 },
}));
const uniq = (list) => [...new Map(list.map((o) => [o.opId, o])).values()];
const ops = fc.array(anOp, { maxLength: 6 }).map(uniq);

test('多标签页合并：本页收掉的不复活、同一条新的为准（一样新本页为准）、删掉记号粘住、本页的几条互不拿掉、同一份并两次一样、最多留 cap 条', () => {
  fc.assert(
    fc.property(ops, ops, fc.subarray(['a', 'b', 'c', 'd']), fc.integer({ min: 1, max: 8 }), (remote, local, gone, cap) => {
      const removed = new Set(gone);
      const out = C.mergeStoredOps(remote, local, removed, cap);
      const localIds = new Set(local.map((o) => o.opId));
      assert.ok(out.length <= cap);
      assert.equal(new Set(out.map((o) => o.opId)).size, out.length, '同一条只留一份');
      for (const o of out) {
        if (removed.has(o.opId)) assert.ok(localIds.has(o.opId), `${o.opId} 本页收掉了，库里那份不复活`);
        const mine = local.find((x) => x.opId === o.opId);
        const theirs = remote.find((x) => x.opId === o.opId && !removed.has(x.opId));
        if (mine && theirs) {
          assert.equal(o.updatedAt, Math.max(mine.updatedAt, theirs.updatedAt), '新的为准');
          if (o.phase === 'failed' && (mine.dismissed || theirs.dismissed)) assert.equal(o.dismissed, true, '删掉记号粘住');
        }
      }
      if (out.length < cap) {
        for (const o of local) assert.ok(out.some((x) => x.opId === o.opId), `本页的 ${o.opId} 要写进去`);
      }
      const byId = (list) => [...list].sort((x, y) => x.opId.localeCompare(y.opId));
      if (out.length < cap) assert.deepEqual(byId(C.mergeStoredOps(out, local, removed, cap)), byId(out), '没超上限时，同一份再并一次不变');
    }),
    { numRuns: 500 },
  );
});

test('两条改同一话题标题的操作都还在这页等回执（另一个标签页存进库里、刷新时读回来的）：存回去两条都在（以前后一条把前一条挤掉，再刷新就没了）', async () => {
  const now = 1_800_000_000_000;
  const op = (opId, updatedAt, title) => ({ opId, kind: 'topic_rename', outboxKind: 'topic_rename', topicKey: 't1', phase: 'awaiting_confirm', message: '', createdAt: now - 1000, updatedAt, settled: false, intent: { type: 'topic_rename', title } });
  const saved = new Map();
  const env = { v: PO.PENDING_OPS_VERSION, site: 's', who: 'w', savedAt: now, ops: [op('y', now - 10, '乙'), op('x', now - 5, '甲')] };
  const storage = {
    get: async (k) => saved.get(k) ?? env,
    set: async (k, v) => { saved.set(k, v); },
    del: async (k) => { saved.delete(k); },
    keys: async () => [...saved.keys()],
    clear: async () => saved.clear(),
  };
  const store = PO.createPendingOpsStore({ storage: () => storage, now: () => now });
  await store.prime('s', 'w', 0);
  assert.deepEqual(store.all().map((o) => o.opId).sort(), ['x', 'y']);
  await store.flush();
  assert.equal(saved.size, 1);
  assert.deepEqual([...saved.values()][0].ops.map((o) => o.opId).sort(), ['x', 'y']);
});

/* ---------- 改前会错的先后 ---------- */

test('Covey 已经办好了，这页的 POST 才报错：不改回“没发出去”（以前会画成未发送，你再发一遍就重复了）', () => {
  const now = Date.now();
  addPending('tz', { id: 'say-late-error', text: '你好', at: now, baseSeq: 0, phase: 'sending' });
  PO.pendingOps.reconcileTurns('tz', { topic: { key: 'tz', kind: 'topic', state: '在做' }, turns: [], outbox: [{ op_id: 'say-late-error', kind: 'say', state: 'done', message: '' }], question: null });
  assert.equal(PO.pendingOps.get('say-late-error').phase, 'done');
  patchPending('tz', 'say-late-error', { phase: 'failed', error: '网络断了一下' });
  assert.equal(PO.pendingOps.get('say-late-error').phase, 'done');
  assert.equal(PO.pendingOps.failedSays().some((p) => p.id === 'say-late-error'), false, '不进失败气泡');
  PO.pendingOps.remove('say-late-error');
});

test('改阶段只走 apply：发件流程和旧发件接口里不再有直接写 phase 的 patch', () => {
  for (const rel of ['cv/sendOp.ts', 'lib/conv-store.ts']) {
    const src = read(rel);
    assert.doesNotMatch(src, /pendingOps\.patch\([^)]*phase:/u, rel);
  }
  const store = read('data/pendingOps.ts');
  assert.match(store, /const phase: PendingOpPhase = nextPhase\(prev\.phase, ev\);/u, 'apply 照 nextPhase 改');
  assert.match(store, /const phase: PendingOpPhase = nextPhase\(cur\.phase, row\.state\);/u, '发件箱那一行也照 nextPhase 改');
});

test('负责人跨引擎待切或强停待停稳的 switch 乐观态：只挂 pending_switch、不覆写现行模型，待切推回后干净收敛', () => {
  const now = 1_800_000_000_000;
  const store = PO.createPendingOpsStore({ now: () => now });
  const lead = {
    key: 'lead-defer',
    kind: 'lead',
    harness: 'claude',
    model: 'opus',
    model_name: 'Opus 5.5',
    state: '在做',
    tone: 'running',
    config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', workspace: 'covey', run_mode: 'direct' },
  };
  store.upsert({
    opId: 'sw-defer-1',
    kind: 'switch',
    outboxKind: 'switch',
    topicKey: 'lead-defer',
    phase: 'waiting',
    message: '',
    createdAt: now,
    updatedAt: now,
    settled: false,
    intent: {
      type: 'switch',
      model: 'codex:gpt-6',
      effort: 'high',
      workMode: '',
      modelName: 'gpt-6',
      harness: 'codex',
      harnessTitle: 'Codex',
      pendingOnly: { label: 'Codex · gpt-6', force: false },
    },
  });
  const overlaid = PO.overlaySnapshot({ topics: [lead], projects: [], questions: [] }, store.all(), now);
  assert.equal(overlaid.topics[0].config.model, 'claude:opus', '延迟待切不覆写现行运行模型');
  assert.equal(overlaid.topics[0].model_name, 'Opus 5.5');
  assert.deepEqual(overlaid.topics[0].config.pending_switch, { label: 'Codex · gpt-6', force: false });

  // 服务端推回 force: true（与所选 force: false 不一致）不误收敛
  store.reconcileSnapshot({
    topics: [{ ...lead, config: { ...lead.config, pending_switch: { label: 'Codex · gpt-6', force: true, at: 100 } } }],
    projects: [],
    questions: [],
  }, now);
  assert.ok(store.get('sw-defer-1'), 'force 不匹配时保留未决意图');

  // 服务端推回 force: false 后立即收敛回收
  store.reconcileSnapshot({
    topics: [{ ...lead, config: { ...lead.config, pending_switch: { label: 'Codex · gpt-6', force: false, at: 101 } } }],
    projects: [],
    questions: [],
  }, now);
  assert.equal(store.get('sw-defer-1'), undefined, '匹配 pending_switch.force 后收敛清除');
});
