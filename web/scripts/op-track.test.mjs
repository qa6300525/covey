// 网页发出的操作怎么等、回执后拉什么、气泡写什么（T765 / T1130）。纯函数和假时钟，不碰网络。
// 跑：npm run test:op-track
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { QueryClient } from '@tanstack/query-core';
import * as K from '../client/src/cv/opTrack.ts';
import * as O from '../client/src/cv/opWords.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

/** 假时钟：sleep 只把虚拟时间往前拨；status 记下每次被问的时刻，按 script(t, n) 回话，耗 lat 毫秒 */
function clock(script, { lat = 0 } = {}) {
  const c = { t: 0, calls: [], pulls: [], sleeps: [] };
  c.now = () => c.t;
  c.sleep = async (ms) => { c.sleeps.push(ms); c.t += ms; };
  c.status = async (opId, waitSec) => {
    c.calls.push({ at: c.t, opId, waitSec });
    const r = script(c.t, c.calls.length);
    c.t += typeof lat === 'function' ? lat(c.calls.length) : lat;
    if (r instanceof Error) throw r;
    return r;
  };
  c.pull = async (p) => { c.pulls.push({ at: c.t, id: K.pullId(p) }); };
  return c;
}

test('问回执的间隔：第一次马上问，之后 250 毫秒起，几次后 500 毫秒，约 11 秒后 1 秒', () => {
  assert.deepEqual([0, 1, 2, 3].map(K.pollGap), [0, 250, 250, 250]);
  assert.deepEqual([4, 10, 19].map(K.pollGap), [500, 500, 500]);
  assert.deepEqual([20, 50].map(K.pollGap), [1000, 1000]);
});

test('等回执：旧服务端（马上回、不认 wait）按间隔问，第 3 次见到 done 就返回；每次都带 wait', async () => {
  const c = clock((t, n) => (n >= 3 ? { state: 'done', message: '已开下一轮' } : { state: 'new', message: '' }));
  const r = await K.trackReceipt(c, 'op1');
  assert.deepEqual(r, { phase: 'done', message: '已开下一轮' });
  assert.deepEqual(c.calls.map((x) => x.at), [0, 250, 500]);
  assert.ok(c.calls.every((x) => x.waitSec === K.SERVER_WAIT_S && x.opId === 'op1'));
});

test('等回执：新服务端挂着等（一次问 2 秒才回），问的时间算在间隔里，不连着打也不多睡', async () => {
  const c = clock((t, n) => (n >= 2 ? { state: 'done', message: 'ok' } : { state: 'new', message: '' }), { lat: 2000 });
  const r = await K.trackReceipt(c, 'op1');
  assert.equal(r.phase, 'done');
  assert.deepEqual(c.calls.map((x) => x.at), [0, 2000]);
});

test('等回执：failed 带原因；问不到（网络抖）接着问；等满一分钟是 timeout，不是失败', async () => {
  const f = clock(() => ({ state: 'failed', message: '这一轮已经接着做了' }));
  assert.deepEqual(await K.trackReceipt(f, 'a'), { phase: 'failed', message: '这一轮已经接着做了' });
  const flaky = clock((t, n) => (n < 3 ? new Error('Network Error') : { state: 'done', message: '' }));
  assert.equal((await K.trackReceipt(flaky, 'a')).phase, 'done');
  assert.equal(flaky.calls.length, 3);
  const never = clock(() => ({ state: 'new' }));
  const r = await K.trackReceipt(never, 'a');
  assert.deepEqual(r, { phase: 'timeout', message: '' });
  assert.ok(never.t >= O.OP_WAIT_MS && never.t < O.OP_WAIT_MS + 1500, `等了 ${never.t} 毫秒`);
  assert.ok(never.calls.length > 60 && never.calls.length < 80, `问了 ${never.calls.length} 次`);
});

test('等回执：组件卸了（gone）就不再问，按 timeout 返回', async () => {
  let gone = false;
  const c = clock((t, n) => { if (n === 2) gone = true; return { state: 'new' }; });
  const r = await K.trackReceipt(c, 'a', { gone: () => gone });
  assert.equal(r.phase, 'timeout');
  assert.equal(c.calls.length, 2);
});

test('回执后拉什么：话题的轮次、大厅和快照各一次，之后只补取这个话题的轮次（不取快照）', () => {
  const say = K.pullPlan({ kind: 'say', topic_key: 't1', payload: { text: 'hi' } });
  assert.deepEqual(say.all.map(K.pullId), ['turns:t1', 'snapshot']);
  assert.deepEqual(say.follow.map(K.pullId), ['turns:t1']);
  const room = K.pullPlan({ kind: 'say', topic_key: 'bt', payload: { text: 'hi', room: true } });
  assert.deepEqual(room.all.map(K.pullId), ['turns:bt', 'room', 'snapshot']);
  assert.deepEqual(room.follow.map(K.pullId), ['turns:bt', 'room']);
  assert.deepEqual(K.pullPlan({ kind: 'answer', topic_key: 't1', payload: {} }, false).follow.map(K.pullId), ['turns:t1', 'snapshot']);
  assert.deepEqual(K.pullPlan({ kind: 'seen', topic_key: 't1', payload: {} }), { all: [], follow: [] });
  assert.deepEqual(K.pullPlan({ kind: 'topic_pin', topic_key: 't1', payload: { pinned: true } }), { all: [], follow: [] });
  assert.deepEqual(K.pullPlan({ kind: 'settings', payload: {} }).all.map(K.pullId), ['settings']);
  assert.deepEqual(K.pullPlan({ kind: 'tidy_decide', payload: {} }).all.map(K.pullId), ['tidy', 'snapshot']);
  assert.deepEqual(K.pullPlan({ kind: 'memory_edit', payload: {} }).all.map(K.pullId), ['memory']);
  assert.deepEqual(K.pullPlan({ kind: 'launch', payload: {} }).all.map(K.pullId), ['snapshot']);
  for (const k of ['say', 'answer', 'stop', 'recover', 'dismiss', 'switch']) {
    assert.ok(!K.pullPlan({ kind: k, topic_key: 't', payload: {} }).follow.some((p) => p.t === 'snapshot'), k);
  }
});

test('回执后取数的节奏：先取齐一次，没看到预期的新状态就每 500 毫秒取话题轮次，最长 3 秒；看到就停', async () => {
  const plan = K.pullPlan({ kind: 'say', topic_key: 't1', payload: { text: 'hi' } });
  const never = clock(() => null);
  const seenNo = await K.settle({ now: never.now, sleep: never.sleep, pull: never.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => false);
  assert.equal(seenNo, false);
  assert.deepEqual(never.pulls.slice(0, 2).map((x) => x.id), ['turns:t1', 'snapshot']);
  assert.ok(never.pulls.slice(2).every((x) => x.id === 'turns:t1'));
  assert.deepEqual(never.pulls.slice(2).map((x) => x.at), [500, 1000, 1500, 2000, 2500, 3000]);
  const c = clock(() => null);
  let n = 0;
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull: async (p) => { await c.pull(p); n += 1; }, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => n >= 4);
  assert.equal(seen, true);
  assert.deepEqual(c.pulls.map((x) => x.at), [0, 0, 500, 1000]);
});

test('停止回执后跟得久（T1130）：任务进程停下、推来要回执后 1.5–10 秒，最长跟 15 秒，看到停了就停；补丁也不提前收手', async () => {
  assert.equal(K.settleMs('stop'), 15000);
  assert.equal(K.settleMs('say'), K.SETTLE_MS);
  const plan = K.pullPlan({ kind: 'stop', topic_key: 't1', payload: {} });
  const c = clock(() => null);
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull: c.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => c.t >= 4200, K.settleMs('stop'));
  assert.equal(seen, true);
  assert.deepEqual(c.pulls.slice(-2), [{ at: 4500, id: 'turns:t1' }, { at: 4500, id: 'snapshot' }]);
  assert.deepEqual(plan.follow.map(K.pullId), ['turns:t1'], 'follow 里照旧没有快照');
  assert.equal(K.pullPlan({ kind: 'stop', topic_key: 't1', payload: {} }, false).done, undefined);
  const first = clock(() => null);
  assert.equal(await K.settle({ now: first.now, sleep: first.sleep, pull: first.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => true, K.settleMs('stop')), true);
  assert.deepEqual(first.pulls.map((x) => x.id), ['turns:t1', 'snapshot', 'snapshot']);
  const never = clock(() => null);
  assert.equal(await K.settle({ now: never.now, sleep: never.sleep, pull: never.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => false, K.settleMs('stop')), false);
  assert.equal(never.pulls[never.pulls.length - 1].at, 15000);
  const patched = clock(() => null);
  const r = { phase: 'done', message: '已转给任务进程停止 #9', patched: true, patchedItems: [{ type: 'topic', key: 't1' }] };
  assert.equal(await K.settle({ now: patched.now, sleep: patched.sleep, pull: patched.pull, view: () => ({}) }, plan, r, () => patched.t >= 1000, K.settleMs('stop')), true);
  assert.deepEqual(patched.pulls.map((x) => x.id), ['turns:t1', 'snapshot', 'turns:t1', 'turns:t1', 'snapshot']);
});

test('回执后取数：没有预期的新状态的只补取两次；没办成的取一次；预期一开始就成立不再取', async () => {
  const plan = { all: [{ t: 'settings' }], follow: [{ t: 'settings' }] };
  const blind = clock(() => null);
  await K.settle({ now: blind.now, sleep: blind.sleep, pull: blind.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, null);
  assert.equal(blind.pulls.length, 1 + K.SETTLE_BLIND);
  const failed = clock(() => null);
  await K.settle({ now: failed.now, sleep: failed.sleep, pull: failed.pull, view: () => ({}) }, plan, { phase: 'failed', message: 'x' }, () => false);
  assert.equal(failed.pulls.length, 1);
  const already = clock(() => null);
  assert.equal(await K.settle({ now: already.now, sleep: already.sleep, pull: already.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => true), true);
  assert.equal(already.pulls.length, 1);
  const boom = clock(() => null);
  await K.settle({ now: boom.now, sleep: boom.sleep, pull: async (p) => { if (p.t === 'turns') throw new Error('x'); await boom.pull(p); }, view: () => ({}) }, K.pullPlan({ kind: 'say', topic_key: 't', payload: {} }), { phase: 'done', message: '' }, null);
  assert.ok(boom.pulls.some((x) => x.id === 'snapshot'));
});

const turn = (key, role, body, seq = 1, status = 'done') => ({ key, role, body, seq, status });
test('预期的新状态：你的话出现、问题收起、话题停了、新一轮开了、卡片从看板消失、新话题进了快照', () => {
  const before = new Set(['t:1']);
  const say = K.expectation({ op_id: 'o1', kind: 'say', topic_key: 't', payload: { text: ' 你好 ' } }, before);
  assert.equal(say({ turns: { turns: [turn('t:1', 'owner', '你好')] } }), false, '原来就有的不算');
  assert.equal(say({ turns: { turns: [turn('t:1', 'owner', '你好'), turn('t:2', 'owner', '你好')] } }), true);
  assert.equal(say({ turns: { turns: [turn('t:2', 'owner', '你好\n\n附件：a.png')] } }), true, '带附件的正文后面有附件块');
  assert.equal(say({ turns: { turns: [turn('t:2', 'owner', '别的话')] } }), false);
  assert.equal(say({ room: { turns: [turn('ob-o1', 'owner', '')] } }), true, '大厅的落地条目');
  const ans = K.expectation({ op_id: 'o', kind: 'answer', topic_key: 't', payload: { token: 'q1', answers: {} } }, before);
  assert.equal(ans({ turns: { question: { token: 'q1', state: 'open' }, turns: [] } }), false);
  assert.equal(ans({ turns: { question: null, turns: [] } }), true);
  assert.equal(ans({ turns: { question: { token: 'q2', state: 'open' }, turns: [] } }), true);
  assert.equal(ans({ snap: { questions: [{ token: 'q1' }], topics: [] } }), false, '看板：快照里还有这道题');
  assert.equal(ans({ snap: { questions: [], topics: [] } }), true);
  assert.equal(ans({}), false, '什么数据都没有不算看到');
  const aside = K.expectation({ op_id: 'o', kind: 'answer', topic_key: 't', payload: { token: 'q1', aside: true } }, before);
  assert.equal(aside({ turns: { question: { token: 'q1', state: 'aside' }, turns: [] } }), true);
  const restore = K.expectation({ op_id: 'o', kind: 'answer', topic_key: 't', payload: { token: 'q1', restore: true } }, before);
  assert.equal(restore({ turns: { question: { token: 'q1', state: 'open' }, turns: [] } }), true);
  assert.equal(restore({ turns: { question: { token: 'q1', state: 'aside' }, turns: [] } }), false);
  const stop = K.expectation({ op_id: 'o', kind: 'stop', topic_key: 't', payload: {} }, before);
  assert.equal(stop({ turns: { topic: { state: '在做' }, turns: [] } }), false);
  assert.equal(stop({ turns: { topic: { state: '空闲' }, turns: [turn('t:2', 'agent', '', 2, 'running')] } }), false);
  assert.equal(stop({ turns: { topic: { state: '已停止' }, turns: [turn('t:2', 'agent', '', 2, 'cancelled')] } }), true);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'running' }], questions: [] } }), false);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'queued' }], questions: [] } }), false);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'cancelled' }], questions: [] } }), true);
  assert.equal(stop({}), false, '什么数据都没有不算看到');
  const stop4 = K.expectation({ op_id: 'o', kind: 'stop', topic_key: 't', payload: {} }, before, '已转给任务进程停止 #4；后面还有 1 条排着的消息会接着做');
  const run = (job) => ({ ...turn(`t:${job}`, 'agent', '', job, 'running'), job_id: String(job) });
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [run(4)] } }), false);
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [run(5)] } }), true);
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [] } }), false, '轮次已没了在跑的，话题还在做：再等推来');
  assert.equal(stop4({ turns: { topic: { state: '已停止' }, turns: [] } }), true);
  assert.equal(stop({ turns: { topic: { state: '等你' }, turns: [], question: { token: 'q', state: 'open' } } }), false);
  assert.equal(stop({ turns: { topic: { state: '已停止' }, turns: [], question: { token: 'q', state: 'closed' } } }), true);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'waiting' }], questions: [{ token: 'q', topic_key: 't' }] } }), false);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'cancelled' }], questions: [{ token: 'q', topic_key: 'other' }] } }), true);
  assert.equal(K.expectation({ op_id: 'o', kind: 'stop', topic_key: 't', payload: { collab: 'c1' } }, before), null);
  const rec = K.expectation({ op_id: 'o', kind: 'recover', topic_key: 't', payload: { action: 'continue', job_id: '3' } }, before);
  assert.equal(rec({ turns: { topic: { state: '已停止' }, turns: [turn('t:1', 'agent', '')] } }), false);
  assert.equal(rec({ turns: { topic: { state: '在做' }, turns: [] } }), true);
  assert.equal(K.expectation({ op_id: 'o', kind: 'recover', topic_key: 't', payload: { action: 'stop_auto_retry' } }, before), null);
  const dis = K.expectation({ op_id: 'o', kind: 'dismiss', topic_key: 't', payload: {} }, before);
  assert.equal(dis({ snap: { topics: [{ key: 't', board: 'stopped' }], questions: [] } }), false);
  assert.equal(dis({ snap: { topics: [{ key: 't', board: '' }], questions: [] } }), true);
  const launch = K.expectation({ op_id: 'o', kind: 'launch', payload: {} }, before, '已开话题 T915，任务 #6001');
  assert.equal(launch({ snap: { topics: [{ number: 914, kind: 'topic' }], questions: [] } }), false);
  assert.equal(launch({ snap: { topics: [{ number: 915, kind: 'topic' }], questions: [] } }), true);
  assert.equal(K.expectation({ op_id: 'o', kind: 'launch', payload: {} }, before, '已开话题'), null);
  assert.equal(K.expectation({ op_id: 'o', kind: 'settings', payload: {} }, before), null);
});

test('输入框发的话的气泡：写进网页库就是正式的样子“✓ 已发出”，Covey 回执后写它的原话，不是笼统的“已执行”', () => {
  const sending = O.bubbleWords({ phase: 'sending' });
  assert.deepEqual([sending.text, sending.faded], ['发送中…', true]);
  const sent = O.bubbleWords({ phase: 'sent' });
  assert.deepEqual([sent.text, sent.tone, sent.faded], ['✓ 已发出', 'wait', false]);
  assert.match(sent.title, /离线时会自动排队/u);
  assert.equal(O.SENT_WORD, '✓ 已发出');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '已开下一轮' }).text, '已开下一轮');
  assert.equal(O.bubbleWords({ phase: 'sent' }, undefined, { phase: 'done', message: '已作为补充交给在做的任务 #12' }).text, '已作为补充交给在做的任务 #12');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'new' }, { phase: 'waiting', message: '' }).text, '✓ 已发出');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '' }).text, '已执行', '回执没写话才用“已执行”');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '整理专项没有开（COVEY_PROJECT_TIDY）' }).text, '整理专项没有开');
  const bad = O.bubbleWords({ phase: 'sent' }, { state: 'failed', message: '话题不在了' });
  assert.deepEqual([bad.text, bad.tone], ['没办成：话题不在了', 'bad']);
  assert.equal(O.bubbleWords({ phase: 'failed', error: 'Network Error' }).text, '没发出去：Network Error');
  assert.equal(O.bubbleWords({ phase: 'sent' }, undefined, { phase: 'timeout', message: '' }).text, '✓ 已发出', '等满了没回音：操作还在发件箱里，仍写已发出');
});

test('停止控制器与 UI 约定：独立请求、连点防抖、liveJob 绑定、15 秒到期、专项负责人带 room、STOPPING_WORD', () => {
  const so = read('cv/sendOp.ts');
  assert.match(so, /export function useOutboxOp\(shareKey\?: string\)/u);
  assert.match(so, /\(\) => !keep && !shareKey && !alive\.current/u);
  assert.match(so, /const no = \{ cancelRefetch: false \} as const/u);
  assert.match(so, /isMemoryPullKey\(q\.queryKey\)/u);

  const conv = read('cv/Conversation.tsx') + read('cv/useStopController.ts') + read('cv/opTrack.ts');
  assert.match(conv, /stopping=\{stopping\}/u);
  assert.match(conv, /window\.setTimeout\(\(\) => setStopOp\(/u);
  assert.match(conv, /stopFailed\.current\.has\(id\) \|\| cur\?\.id === id \? cur : \{ id, posted: false, job \}/u);
  assert.match(conv, /if \(stopClicked\.current\) return;/u);
  assert.match(conv, /\(!stopOpJob \|\| !liveJob \|\| stopOpJob === liveJob\)/u);
  assert.match(conv, /Math\.max\(0, STOP_HOLD_MS - \(Date\.now\(\) - stopTr\.at\)\)/u);
  assert.match(conv, /payload: buildStopPayload\(Boolean\(room\?\.lead\), job\)/u);
  assert.deepEqual(K.pullPlan({ kind: 'stop', topic_key: 'lead', payload: { room: true } }).follow.map(K.pullId), ['turns:lead', 'room']);

  assert.match(read('cv/Composer.tsx'), /STOPPING_WORD/u);
  assert.match(read('cv/CollabBits.tsx'), /if \(got === 'done'\) stopTimer\.current = window\.setTimeout\(\(\) => setStopping\(false\), 15000\)/u);
  assert.match(read('cv/Question.tsx'), /form\.act === 'stop' \? '已请求停止，题一并收掉'/u);
  assert.match(read('cv/chatTurn.tsx'), /STOPPING_WORD/u);
});

test('交过的题等新状态时，题面照话题的发件行锁住', () => {
  const op = (seq, payload, state) => ({ seq, op_id: `op-${seq}`, kind: 'answer', topic_key: 't', project_key: null, payload, state, message: '', created_at: '' });
  const ans = op(257, { token: 'tk', answers: { q1: '你自己点呗' }, note: '' }, 'done');
  assert.equal(K.priorAnswer([ans], 'tk'), ans);
  assert.equal(K.priorAnswer([{ ...ans, state: 'new' }], 'tk')?.op_id, 'op-257');
  assert.equal(K.priorAnswer([{ ...ans, state: 'failed' }], 'tk'), null);
  assert.equal(K.priorAnswer([ans], 'other'), null);
  assert.equal(K.priorAnswer([{ ...ans, kind: 'say' }], 'tk'), null);
  const aside = op(258, { token: 'tk', aside: true }, 'done');
  const restore = op(259, { token: 'tk', restore: true }, 'done');
  assert.equal(K.answerAct(aside), 'aside');
  assert.equal(K.answerAct(restore), 'restore');
  assert.equal(K.priorAnswer([ans, aside], 'tk'), aside);
  assert.equal(K.priorAnswer([restore, aside, ans], 'tk'), null);
});

test('管家换配置与设置页双向同步：switch 拉 settings，bridge_main_* 设置拉 snapshot', () => {
  const sw = K.pullPlan({ kind: 'switch', topic_key: 'butler-root', payload: {} }, true);
  assert.deepEqual(sw.all.map(K.pullId), ['turns:butler-root', 'snapshot', 'settings']);
  assert.deepEqual((sw.done ?? []).map(K.pullId), ['settings']);

  for (const settingKind of ['bridge_main_harness', 'bridge_main_provider', 'bridge_main_model', 'bridge_main_effort', 'bridge_main_redaction']) {
    const plan = K.pullPlan({ kind: 'settings', topic_key: null, payload: { what: 'row', kind: settingKind, option: 'x' } }, false);
    assert.deepEqual(plan.all.map(K.pullId), ['settings', 'snapshot']);
  }
  const other = K.pullPlan({ kind: 'settings', topic_key: null, payload: { what: 'row', kind: 'bridge_default_model', option: 'x' } }, false);
  assert.deepEqual(other.all.map(K.pullId), ['settings']);
});

test('记忆回执后只重取 memory:index（和旧键 memory），带 rev 的数据键不重取', async () => {
  assert.equal(K.isMemoryPullKey(['memory']), true);
  assert.equal(K.isMemoryPullKey(['memory', 'memory:index']), true);
  assert.equal(K.isMemoryPullKey(['memory', 'memory:items', 'A']), false);
  assert.equal(K.isMemoryPullKey(['settings']), false);
  let bridge = { rev: 'A', body: 'content-A' };
  const qc = new QueryClient();
  const fetched = [];
  const { QueryObserver } = await import('@tanstack/query-core');
  const watch = (key, fn, extra = {}) => { const o = new QueryObserver(qc, { queryKey: key, queryFn: fn, staleTime: Infinity, ...extra }); return o.subscribe(() => {}); };
  const pull = () => qc.refetchQueries({ type: 'active', predicate: (q) => K.isMemoryPullKey(q.queryKey) }, { cancelRefetch: false });
  const un = watch(['memory', 'memory:index'], async () => { fetched.push('index'); return { rev: bridge.rev }; }, { staleTime: 0 });
  const unA = watch(['memory', 'memory:items', 'A'], async () => { fetched.push('items@A'); return bridge.body; });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'A']), 'content-A');
  bridge = { rev: 'B', body: 'content-B' };
  fetched.length = 0;
  await pull();
  assert.deepEqual(fetched, ['index']);
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'A']), 'content-A');
  un();
  unA();
  qc.clear();
});

test('回执随带补丁（K5，OutboxStatus.patched）：数据已经在库里，取齐一次就停；seen 不挂长轮询', async () => {
  const c = clock(() => ({ state: 'done', message: '已记下', patched: { items: [{ type: 'topic', key: 't1' }, { type: 'settings', key: 'tidy' }, { bad: 1 }], data_rev: '9-1' } }));
  const r = await K.trackReceipt(c, 'op9');
  assert.deepEqual(r, { phase: 'done', message: '已记下', patched: true, patchedItems: [{ type: 'topic', key: 't1' }, { type: 'settings', key: 'tidy' }] });
  assert.deepEqual(K.patchedPulls(r.patchedItems, 't1').map(K.pullId), ['snapshot', 'turns:t1', 'tidy']);
  assert.deepEqual(K.patchedPulls([{ type: 'settings', key: 'memory:index' }, { type: 'settings', key: 'settings' }, { type: 'login', key: 'x' }, { type: 'question', key: 'q' }]).map(K.pullId), ['memory', 'settings', 'snapshot']);
  const plan = K.pullPlan({ kind: 'say', topic_key: 't1', payload: { text: 'hi' } });
  const p = clock(() => null);
  const ok = await K.settle({ now: p.now, sleep: p.sleep, pull: p.pull, view: () => ({}) }, plan, r, () => false);
  assert.equal(ok, false);
  assert.deepEqual(p.pulls.map((x) => x.id), ['turns:t1', 'snapshot'], '只取齐一次');

  const q = clock(() => ({ state: 'new' }));
  const qr = await K.trackReceipt(q, 'seen1', { waitSec: K.QUIET_WAIT_S, gap: K.quietGap, ms: K.QUIET_MS });
  assert.equal(qr.phase, 'timeout');
  assert.ok(q.calls.every((x) => x.waitSec === 0), '不带 wait');
  assert.deepEqual(q.calls.slice(0, 4).map((x) => x.at), [1500, 4500, 7500, 17500]);
  assert.ok(q.calls.length <= 9, `问了 ${q.calls.length} 次`);
  assert.match(read('cv/sendOp.ts'), /\(\) => void trackOp\(qc, body, \{ quiet: true/u);
});

test('T503-2 纯函数对账：4xx（非 408）直拒不探，网络/408/5xx 按退避探测并在 200/404 时立刻收口', async () => {
  const errWith = (status, msg = 'err') => Object.assign(new Error(msg), { response: { status } });
  assert.equal(K.httpStatusOf(errWith(409)), 409);
  assert.equal(K.httpStatusOf(new Error('Network Error')), null);
  assert.equal(K.isDefiniteClientReject(errWith(400)), true);
  assert.equal(K.isDefiniteClientReject(errWith(404)), true);
  assert.equal(K.isDefiniteClientReject(errWith(409)), true);
  assert.equal(K.isDefiniteClientReject(errWith(429)), true);
  assert.equal(K.isDefiniteClientReject(errWith(408)), false, '408 超时可能已入队，须对账');
  assert.equal(K.isDefiniteClientReject(errWith(502)), false);
  assert.equal(K.isDefiniteClientReject(new Error('Network Error')), false);

  // 1) 4xx 客户端拒收：0 次探测直接 null
  const c400 = clock(() => ({ op_id: 'op1', kind: 'say', state: 'done', message: '', created_at: '' }));
  assert.equal(await K.reconcilePostError({ sleep: c400.sleep, status: (id) => c400.status(id, 0) }, 'op1', errWith(400)), null);
  assert.equal(c400.calls.length, 0);

  // 2) 网络报错后第 2 次探到 new：按 POST_RECONCILE_DELAYS_MS 退避并返回
  const cRetry = clock((_t, n) => (n === 1 ? new Error('ECONNRESET') : { op_id: 'op2', kind: 'say', state: 'new', message: '', created_at: '' }));
  const got = await K.reconcilePostError({ sleep: cRetry.sleep, status: (id) => cRetry.status(id, 0) }, 'op2', new Error('Network Error'));
  assert.equal(got?.state, 'new');
  assert.deepEqual(cRetry.sleeps, [K.POST_RECONCILE_DELAYS_MS[1]]);

  // 3) 网络报错后探到 404：确认未落库，立刻停探
  const c404 = clock(() => errWith(404, '没有这条发件'));
  assert.equal(await K.reconcilePostError({ sleep: c404.sleep, status: (id) => c404.status(id, 0) }, 'op3', new Error('Network Error')), null);
  assert.equal(c404.calls.length, 1);

  // 4) 持续断网：探测次数有严格上限
  const cOff = clock(() => new Error('Failed to fetch'));
  assert.equal(await K.reconcilePostError({ sleep: cOff.sleep, status: (id) => cOff.status(id, 0) }, 'op4', new Error('Failed to fetch')), null);
  assert.equal(cOff.calls.length, K.POST_RECONCILE_DELAYS_MS.length);
});
