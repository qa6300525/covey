// 网页发出的操作怎么等、回执后拉什么、气泡写什么（T765 F1、F2、F3）。纯函数和假时钟，不碰网络。
// 跑：npm run test:optrack
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { QueryClient } from '@tanstack/query-core';
import * as K from '../client/src/cv/opTrack.ts';
import * as O from '../client/src/cv/opWords.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');
/** 设置页：页壳 Settings.tsx 和 settings/ 里的页签、零件（T1171 拆开），接起来读 */
const SETTINGS = ['cv/Settings.tsx', 'cv/settings/parts.tsx', 'cv/settings/ModelPicker.tsx', 'cv/settings/ConfigTab.tsx', 'cv/settings/LegacyTabs.tsx', 'cv/settings/ProxyTab.tsx', 'cv/settings/SearchResults.tsx'];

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
  // 第一次马上问、挂到 2000；已经超过间隔，马上再问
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
  // 一分钟里问的次数：4×250 + 16×500 + 之后每秒一次，约 70 次小请求（以前每 0.7、1.5 秒问，约 45 次）；新服务端挂着等时远少于这个数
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
  // 话题页没开着（看板上答题）：补取快照代替话题轮次
  assert.deepEqual(K.pullPlan({ kind: 'answer', topic_key: 't1', payload: {} }, false).follow.map(K.pullId), ['turns:t1', 'snapshot']);
  assert.deepEqual(K.pullPlan({ kind: 'seen', topic_key: 't1', payload: {} }), { all: [], follow: [] });
  assert.deepEqual(K.pullPlan({ kind: 'settings', payload: {} }).all.map(K.pullId), ['settings']);
  assert.deepEqual(K.pullPlan({ kind: 'tidy_decide', payload: {} }).all.map(K.pullId), ['tidy', 'snapshot']);
  assert.deepEqual(K.pullPlan({ kind: 'memory_edit', payload: {} }).all.map(K.pullId), ['memory']);
  assert.deepEqual(K.pullPlan({ kind: 'launch', payload: {} }).all.map(K.pullId), ['snapshot']);
  // 任何一种都没有“每 300 毫秒取整份快照”：follow 里的快照只在话题页没开着时才有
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
  // 第二次取完就看到了：只取了两轮，不再往后
  const c = clock(() => null);
  let n = 0;
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull: async (p) => { await c.pull(p); n += 1; }, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => n >= 4);
  assert.equal(seen, true);
  assert.deepEqual(c.pulls.map((x) => x.at), [0, 0, 500, 1000]);
});

test('停止回执后跟得久（T1130）：任务进程停下、推来要回执后 1.5–10 秒，最长跟 15 秒，看到停了就停；补丁（K5）也不提前收手', async () => {
  assert.equal(K.settleMs('stop'), 15000);
  assert.equal(K.settleMs('say'), 15000, '普通发话回执后也跟 15 秒：挂载盘推送慢时你那一轮常在 3 秒以后才到');
  const plan = K.pullPlan({ kind: 'stop', topic_key: 't1', payload: {} });
  // 回执后 4.2 秒才推来已停止：3 秒的窗口会错过，15 秒的在 4.5 秒那次看到
  const c = clock(() => null);
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull: c.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => c.t >= 4200, K.settleMs('stop'));
  assert.equal(seen, true);
  // 看到停下那次（4.5 秒）再补取一次快照：页头、停止钮、侧栏读快照，不等它 2.5–4 秒一次的常规取数
  assert.deepEqual(c.pulls.slice(-2), [{ at: 4500, id: 'turns:t1' }, { at: 4500, id: 'snapshot' }]);
  assert.deepEqual(plan.follow.map(K.pullId), ['turns:t1'], 'follow 里照旧没有快照');
  // 话题页没开着（看板上停的）：follow 本来就带快照，不另补
  assert.equal(K.pullPlan({ kind: 'stop', topic_key: 't1', payload: {} }, false).done, undefined);
  // 第一次取齐就看到停了（Neon 评审 #4）：同时取的快照可能还是旧的，也补取一次
  const first = clock(() => null);
  assert.equal(await K.settle({ now: first.now, sleep: first.sleep, pull: first.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => true, K.settleMs('stop')), true);
  assert.deepEqual(first.pulls.map((x) => x.id), ['turns:t1', 'snapshot', 'snapshot']);
  // 一直没停下：最长 15 秒，每 500 毫秒一次
  const never = clock(() => null);
  assert.equal(await K.settle({ now: never.now, sleep: never.sleep, pull: never.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => false, K.settleMs('stop')), false);
  assert.equal(never.pulls[never.pulls.length - 1].at, 15000);
  // 回执随带补丁：那是回执那一刻（还在停）的样子，照样接着跟
  const patched = clock(() => null);
  const r = { phase: 'done', message: '已转给任务进程停止 #9', patched: true, patchedItems: [{ type: 'topic', key: 't1' }] };
  assert.equal(await K.settle({ now: patched.now, sleep: patched.sleep, pull: patched.pull, view: () => ({}) }, plan, r, () => patched.t >= 1000, K.settleMs('stop')), true);
  assert.deepEqual(patched.pulls.map((x) => x.id), ['turns:t1', 'snapshot', 'turns:t1', 'turns:t1', 'snapshot']);
});

test('普通发话回执后跟 15 秒：你那一轮 8 秒后才推来也在跟取窗口里接上，看到就停', async () => {
  const plan = K.pullPlan({ kind: 'say', topic_key: 't1', payload: { text: 'hi' } });
  const c = clock(() => null);
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull: c.pull, view: () => ({}) }, plan, { phase: 'done', message: '' }, () => c.t >= 8000, K.settleMs('say'));
  assert.equal(seen, true, '3 秒的窗口会错过 8 秒才推来的那一轮');
  assert.equal(c.pulls[c.pulls.length - 1].at, 8000, '看到就停，不跟满 15 秒');
  // 回执随带补丁但你那一轮还没推来：照样接着跟，不在取齐一次后就收手
  const patched = clock(() => null);
  const r = { phase: 'done', message: '已转给话题', patched: true, patchedItems: [{ type: 'topic', key: 't1' }] };
  assert.equal(await K.settle({ now: patched.now, sleep: patched.sleep, pull: patched.pull, view: () => ({}) }, plan, r, () => patched.t >= 5000, K.settleMs('say')), true);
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
  // 一份取数失败不影响别的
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
  assert.equal(ans({ turns: { question: null, turns: [] } }), false, '话题页开着：问题收起但新回答轮次未回来前继续等');
  assert.equal(ans({ turns: { question: { token: 'q2', state: 'open' }, turns: [] } }), false, '换了新题但原回答轮次未回来仍继续等');
  assert.equal(ans({ turns: { question: null, turns: [turn('t:1', 'owner', '旧话')] } }), false, '旧的 owner 轮次不算');
  assert.equal(ans({ turns: { question: null, turns: [{ ...turn('t:2', 'owner', '回答'), source_op: 'o' }] } }), true, '问题收起且按 source_op 对上新回答轮次才停');
  assert.equal(ans({ turns: { question: null, turns: [turn('t:2', 'owner', '回答')] } }), true, '旧后端无 source_op 时按新 owner 轮次兜底');
  assert.equal(ans({ snap: { questions: [{ token: 'q1' }], topics: [] } }), false, '看板：快照里还有这道题');
  assert.equal(ans({ snap: { questions: [], topics: [] } }), true, '看板：快照问题收起即完成');
  assert.equal(ans({}), false, '什么数据都没有不算看到');
  const aside = K.expectation({ op_id: 'o', kind: 'answer', topic_key: 't', payload: { token: 'q1', aside: true } }, before);
  assert.equal(aside({ turns: { question: { token: 'q1', state: 'aside' }, turns: [] } }), true, '不处理不生成用户轮次，问题收起即完成');
  const restore = K.expectation({ op_id: 'o', kind: 'answer', topic_key: 't', payload: { token: 'q1', restore: true } }, before);
  assert.equal(restore({ turns: { question: { token: 'q1', state: 'open' }, turns: [] } }), true);
  assert.equal(restore({ turns: { question: { token: 'q1', state: 'aside' }, turns: [] } }), false);
  const stop = K.expectation({ op_id: 'o', kind: 'stop', topic_key: 't', payload: {} }, before);
  assert.equal(stop({ turns: { topic: { state: '在做' }, turns: [] } }), false);
  assert.equal(stop({ turns: { topic: { state: '空闲' }, turns: [turn('t:2', 'agent', '', 2, 'running')] } }), false);
  assert.equal(stop({ turns: { topic: { state: '已停止' }, turns: [turn('t:2', 'agent', '', 2, 'cancelled')] } }), true);
  // 话题页没开着（看板、专项页上停的，T1130）：看快照里这个话题还在不在做、排队
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'running' }], questions: [] } }), false);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'queued' }], questions: [] } }), false);
  assert.equal(stop({ snap: { topics: [{ key: 't', tone: 'cancelled' }], questions: [] } }), true);
  assert.equal(stop({}), false, '什么数据都没有不算看到');
  // 回执写着停的是 #4（Neon 评审 #6）：#4 不在跑就算停下，后面排着的 #5 接着开跑也一样；#4 还在跑不算
  const stop4 = K.expectation({ op_id: 'o', kind: 'stop', topic_key: 't', payload: {} }, before, '已转给任务进程停止 #4；后面还有 1 条排着的消息会接着做');
  const run = (job) => ({ ...turn(`t:${job}`, 'agent', '', job, 'running'), job_id: String(job) });
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [run(4)] } }), false);
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [run(5)] } }), true);
  assert.equal(stop4({ turns: { topic: { state: '在做' }, turns: [] } }), false, '轮次已没了在跑的，话题还在做：再等推来');
  assert.equal(stop4({ turns: { topic: { state: '已停止' }, turns: [] } }), true);
  // 只在等你时点的停止（Neon 评审 #5）：题收掉才算办完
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
  assert.match(sent.title, /不在线时回来接着办/u);
  assert.equal(O.SENT_WORD, '✓ 已发出');
  // 回执：发件行或跟踪器，谁先到听谁的；写 Covey 的原话
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '已开下一轮' }).text, '已开下一轮');
  assert.equal(O.bubbleWords({ phase: 'sent' }, undefined, { phase: 'done', message: '已作为补充交给在做的任务 #12' }).text, '已作为补充交给在做的任务 #12');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'new' }, { phase: 'waiting', message: '' }).text, '✓ 已发出');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '' }).text, '已执行', '回执没写话才用“已执行”');
  assert.equal(O.bubbleWords({ phase: 'sent' }, { state: 'done', message: '整理专项没有开（COVEY_PROJECT_TIDY）' }).text, '整理专项没有开');
  const bad = O.bubbleWords({ phase: 'sent' }, { state: 'failed', message: '话题不在了' });
  assert.deepEqual([bad.text, bad.tone], ['没办成：话题不在了', 'bad']);
  assert.equal(O.bubbleWords({ phase: 'failed', error: 'Network Error' }).text, '没发出去：Network Error');
  const timed = O.bubbleWords({ phase: 'sent' }, undefined, { phase: 'timeout', message: '' });
  assert.equal(timed.text, O.AWAITING_CONFIRM_WORD, '等满了没回音：温和展示“等 Covey 确认”，不静默回滚');
  assert.equal(timed.tone, 'wait');
  assert.equal(timed.title, O.opWords('timeout'));
});

/* ---------- 源码里的约定（旧写法不许回来） ---------- */
function files(dir, out = []) {
  for (const e of readdirSync(join(SRC, dir), { withFileTypes: true })) {
    if (e.isDirectory()) files(join(dir, e.name), out);
    else if (/\.(ts|tsx)$/u.test(e.name)) out.push(join(dir, e.name));
  }
  return out;
}

test('refetchQueries 一律 cancelRefetch: false（上一次没回来就跳过，不取消在途请求）；不再每次发完把快照整份 invalidate', () => {
  const bad = [];
  for (const f of files('')) {
    const src = read(f);
    for (const m of src.matchAll(/refetchQueries\(([^;]*?)\)(?:\.then|;|\))/gsu)) {
      if (!/cancelRefetch: false|, no\b/u.test(m[0])) bad.push(`${f}: ${m[0].slice(0, 80)}`);
    }
    if (/invalidateQueries\(\{ queryKey: SNAPSHOT_KEY/u.test(src)) bad.push(`${f}: invalidate 快照`);
  }
  assert.deepEqual(bad, []);
  assert.match(read('cv/sendOp.ts'), /const no = \{ cancelRefetch: false \} as const/u);
});

test('各处自己的等法都换成了跟踪器：opDelay、设置页的密问、整理按钮的 2 秒、整理建议的硬等、开话题每秒拉快照', () => {
  assert.doesNotMatch(read('cv/opWords.ts'), /opDelay|OP_TRIES/u);
  // 设置页的发件 T985 挪进 settingsOps.tsx（设置页和记忆的路径与设备共用）
  const settings = SETTINGS.map(read).join('\n') + read('cv/settingsOps.tsx');
  assert.doesNotMatch(settings, /fetchOutboxStatus|postOutbox|i < 4 \? 250/u);
  assert.match(settings, /sendOp\(\{ op_id: newOpId\(\), kind: 'settings'/u);
  const board = read('cv/Board.tsx');
  assert.doesNotMatch(board, /fetchOutboxStatus|refetchInterval/u);
  // 「整理」按钮 T973 从看板右栏挪到侧栏和专项一览，组件搬进 Tidy.tsx
  const tidy = read('cv/Tidy.tsx');
  assert.match(tidy, /useTrackedOp\(op\?\.id\)/u);
  assert.doesNotMatch(tidy, /setTimeout\(refetch, (1500|4000)\)/u);
  const launch = read('cv/launch.ts');
  assert.doesNotMatch(launch, /invalidateQueries/u);
  assert.match(launch, /await r\.settled/u);
});

test('点了就锁、锁到有结果：看板快速答题走跟踪器；问题卡等 POST 回来才写“已发出”；停止写“正在停…”', () => {
  const board = read('cv/Board.tsx');
  assert.doesNotMatch(board, /ans\.send\(/u);
  assert.match(board, /const quickLocked: boolean = quickOp\.busy \|\| quickOp\.phase === 'done' \|\| quickOp\.phase === 'timeout';/u);
  assert.match(board, /disabled=\{quickLocked\}/u);
  const q = read('cv/Question.tsx');
  assert.match(q, /ans\.posted \? 'sent' : 'sending'/u);
  assert.match(q, /form\.phase === 'sending'/u);
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /stopping=\{stopping\}/u);
  assert.match(read('cv/Composer.tsx'), /正在停…/u);
  assert.match(read('cv/ConvBits.tsx'), /bubbleWords\(p, row, tr\)/u);
});

test('同一件事在页面上有几处按钮（停住的一轮、右栏总览、看板卡）：不管了、接着做共用一份状态，点一处处处锁住', () => {
  const rb = read('cv/RecoverBits.tsx');
  assert.match(rb, /useOutboxOp\(`recover:\$\{topicKey\}`\)/u);
  assert.match(rb, /useOutboxOp\(`dismiss:\$\{topicKey\}`\)/u);
  const so = read('cv/sendOp.ts');
  assert.match(so, /export function useOutboxOp\(shareKey\?: string\)/u);
  assert.match(so, /\(\) => !keep && !shareKey && !alive\.current/u);
  // 停止：统一收拢到 pendingOps（同一帧防连点、只对点的时候在跑的任务锁着、15 秒到点放开、超时显示等 Covey 确认）
  const conv = read('cv/useConvStop.ts');
  assert.match(conv, /useTopicOverlayOps\(topicKey\)/u);
  assert.match(conv, /if \(stopClicked\.current\) return null;/u);
  assert.match(conv, /\(!stopJob \|\| stopJob === liveJob\)/u);
  assert.match(conv, /STOP_DONE_HOLD_MS - \(Date\.now\(\) - at\)/u);
  assert.match(conv, /awaitingConfirm \? AWAITING_CONFIRM_WORD : STOPPING_WORD/u);
  // 大厅与专项页负责人对话：停止均带 room，并附带当前运行任务号，回执后连大厅一起取
  assert.match(conv, /payload: \{ \.\.\.buildStopPayload\(!!room, job\) \}/u);
  assert.deepEqual(K.pullPlan({ kind: 'stop', topic_key: 'lead', payload: { room: true } }).follow.map(K.pullId), ['turns:lead', 'room']);
  assert.deepEqual(K.pullPlan({ kind: 'stop', topic_key: 'butler', payload: { room: true } }).follow.map(K.pullId), ['turns:butler', 'room']);
});

test('交过的题等新状态时，题面照话题的发件行与 pendingOps 锁住：刷新、换页面回来、另一个窗口都不让再点一次（T837）', () => {
  // 11-26 T732：回答 18:17 交给了任务，网页 3 分半后才收到新状态；页面重开后题又能点，用户点了“不处理”，回“这题你已经答过了”
  const op = (seq, payload, state) => ({ seq, op_id: `op-${seq}`, kind: 'answer', topic_key: 't', project_key: null, payload, state, message: '', created_at: '' });
  const ans = op(257, { token: 'tk', answers: { q1: '你自己点呗' }, note: '' }, 'done');
  assert.equal(K.priorAnswer([ans], 'tk'), ans);
  assert.equal(K.priorAnswer([{ ...ans, state: 'new' }], 'tk')?.op_id, 'op-257'); // 还在等 Covey 收
  assert.equal(K.priorAnswer([{ ...ans, state: 'failed' }], 'tk'), null); // 没办成：照常能答
  assert.equal(K.priorAnswer([ans], 'other'), null); // 别的题
  assert.equal(K.priorAnswer([{ ...ans, kind: 'say' }], 'tk'), null);
  const aside = op(258, { token: 'tk', aside: true }, 'done');
  const restore = op(259, { token: 'tk', restore: true }, 'done');
  assert.equal(K.answerAct(aside), 'aside');
  assert.equal(K.priorAnswer([ans, aside], 'tk'), aside); // 按 seq 取最新的一条
  assert.equal(K.priorAnswer([restore, aside, ans], 'tk'), null); // 撤销了不处理：题又开着
  // 题面：锁不锁、那一行字不只看这个组件发过什么，也看发件行与统一 pendingOps（刷新可恢复、超时不解锁）
  const q = read('cv/Question.tsx');
  assert.match(q, /const prior: OutboxView \| null = !own && token \? priorAnswer\(ops, token\) : null;/u);
  assert.match(q, /const closing: boolean = own \|\| !!prior \|\| \(!!pendingOp/u);
  assert.match(q, /act: own \? ans\.act : pendingOp\?\.intent\.type === 'answer' \? pendingOp\.intent\.act : prior \? answerAct\(prior\) : ''/u);
  assert.match(q, /AWAITING_CONFIRM_WORD/u);
});

test('记忆回执后只重取 memory:index（和旧键 memory），带 rev 的数据键不重取：rev 走 A→B→A，缓存里不残留 B 的内容', async () => {
  assert.equal(K.isMemoryPullKey(['memory']), true);
  assert.equal(K.isMemoryPullKey(['memory', 'memory:index']), true);
  assert.equal(K.isMemoryPullKey(['memory', 'memory:items', 'A']), false);
  assert.equal(K.isMemoryPullKey(['settings']), false);
  // 假 Bridge：index 说现在的 rev，数据键永远回当下的内容
  let bridge = { rev: 'A', body: 'content-A' };
  const qc = new QueryClient();
  const fetched = [];
  // 页面在看：给它们挂上观察者，使其 active
  const { QueryObserver } = await import('@tanstack/query-core');
  const watch = (key, fn, extra = {}) => { const o = new QueryObserver(qc, { queryKey: key, queryFn: fn, staleTime: Infinity, ...extra }); return o.subscribe(() => {}); };
  const pull = () => qc.refetchQueries({ type: 'active', predicate: (q) => K.isMemoryPullKey(q.queryKey) }, { cancelRefetch: false });
  let un = watch(['memory', 'memory:index'], async () => { fetched.push('index'); return { rev: bridge.rev }; }, { staleTime: 0 });
  let unA = watch(['memory', 'memory:items', 'A'], async () => { fetched.push('items@A'); return bridge.body; });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'A']), 'content-A');
  // 操作回执后 Bridge 变成 B；回执后的取数只取 index
  bridge = { rev: 'B', body: 'content-B' };
  fetched.length = 0;
  await pull();
  assert.deepEqual(fetched, ['index']);
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'A']), 'content-A');
  // 页面按 index 的新 rev 去取 B 的键，再因撤销回到 A
  unA();
  const unB = watch(['memory', 'memory:items', 'B'], async () => { fetched.push('items@B'); return bridge.body; });
  await new Promise((r) => setTimeout(r, 20));
  bridge = { rev: 'A', body: 'content-A' };
  await pull();
  unB();
  unA = watch(['memory', 'memory:items', 'A'], async () => { fetched.push('items@A'); return bridge.body; });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'A']), 'content-A');
  assert.equal(qc.getQueryData(['memory', 'memory:items', 'B']), 'content-B');
  un(); unA();
  qc.clear();
});

test('sendOp 的 memory 取数用 isMemoryPullKey，不再用整个 [memory] 前缀', () => {
  const so = read('cv/sendOp.ts');
  assert.match(so, /isMemoryPullKey\(q\.queryKey\)/u);
  assert.match(so, /p\.t === 'memory'/u);
});

test('设置页的格子乐观更新（T970）：点了马上照选的画，不转圈、不变灰、不锁；同一格只认最后一次的回执', () => {
  const settings = SETTINGS.map(read).join('\n') + read('cv/settingsOps.tsx');
  const css = read('cv/settings.css');
  assert.match(settings, /busy=\{busy && !cell\}/u); // 格子里的下拉保存中也能接着改
  assert.match(settings, /if \(s\?\.phase !== 'saving'\) setWant\(null\)/u); // 有了结果才以快照为准
  assert.match(settings, /seq\.current\[id\] === mine/u); // 前一次晚到的回执不改这一格
  assert.doesNotMatch(css, /\.st-cell\.saving::after|\.st-cell\.saving \.st-l/u); // 不转圈、不变灰
  assert.match(settings, /stale \? \(\s*<span className="st-one st-wait"[^>]*>更新中…<\/span>/u); // 联动的后几格等 Covey 算
});

/* ---------- T1081：回执随带补丁（K5）、seen 不挂长轮询 ---------- */
test('回执随带补丁（K5，OutboxStatus.patched）：数据已经在库里，取齐一次就停，不再每 500 毫秒勤取几秒等推送', async () => {
  // 服务端实落的形状（T1082）：patched = { items: [{type, key}], data_rev }，不带正文
  const c = clock((t, n) => ({ state: 'done', message: '已记下', patched: { items: [{ type: 'topic', key: 't1' }, { type: 'settings', key: 'tidy' }, { bad: 1 }], data_rev: '9-1' } }));
  const r = await K.trackReceipt(c, 'op9');
  assert.deepEqual(r, { phase: 'done', message: '已记下', patched: true, patchedItems: [{ type: 'topic', key: 't1' }, { type: 'settings', key: 'tidy' }] });
  assert.deepEqual(K.patchedPulls(r.patchedItems, 't1').map(K.pullId), ['snapshot', 'turns:t1', 'tidy']);
  assert.deepEqual(K.patchedPulls([{ type: 'settings', key: 'memory:index' }, { type: 'settings', key: 'settings' }, { type: 'login', key: 'x' }, { type: 'question', key: 'q' }]).map(K.pullId), ['memory', 'settings', 'snapshot']);
  const plan = K.pullPlan({ kind: 'say', topic_key: 't1', payload: { text: 'hi' } });
  const p = clock(() => null);
  const ok = await K.settle({ now: p.now, sleep: p.sleep, pull: p.pull, view: () => ({}) }, plan, r, () => false);
  assert.equal(ok, false);
  assert.deepEqual(p.pulls.map((x) => x.id), ['turns:t1', 'snapshot'], '只取齐一次');
  // 旧服务端不带 patched：照旧勤取
  const old = await K.trackReceipt(clock(() => ({ state: 'done', message: '' })), 'op8');
  assert.equal('patched' in old, false);
});

test('seen 不挂长轮询（T1081）：wait=0，隔 1.5 秒、3 秒、再 10 秒问一次，等满 60 秒还没回音照旧算没回音', async () => {
  const c = clock(() => ({ state: 'new' }));
  const r = await K.trackReceipt(c, 'seen1', { waitSec: K.QUIET_WAIT_S, gap: K.quietGap, ms: K.QUIET_MS });
  assert.equal(r.phase, 'timeout');
  assert.ok(c.calls.every((x) => x.waitSec === 0), '不带 wait');
  assert.deepEqual(c.calls.slice(0, 4).map((x) => x.at), [1500, 4500, 7500, 17500]);
  assert.ok(c.calls.length <= 9, `问了 ${c.calls.length} 次`);
  assert.match(read('cv/sendOp.ts'), /void trackOp\(qc, trackedBody, \{ quiet: true \}\);/u);
});

test('重新打开、停止专项（12-09 17:11 重开后只读底条挂了约一分钟）：回执后取快照、没看到新状态接着取，跟到 15 秒；看到专项换了状态就停', async () => {
  for (const kind of ['reopen', 'project_stop', 'project_finish']) {
    const plan = K.pullPlan({ kind, project_key: 'p1', payload: {} });
    assert.deepEqual(plan.all.map(K.pullId), ['snapshot'], kind);
    assert.deepEqual(plan.follow.map(K.pullId), ['snapshot'], `${kind}：以前 follow 为空，取一次就停`);
  }
  assert.equal(K.settleMs('reopen'), 15000);
  assert.equal(K.settleMs('project_stop'), 15000);
  const snap = (status, status_reason = '') => ({ snap: { projects: [{ key: 'p1', status, status_reason }], topics: [], questions: [] } });
  const reopen = K.expectation({ op_id: 'o', kind: 'reopen', project_key: 'p1', payload: {} }, new Set());
  assert.equal(reopen(snap('做完', '再说话会重开')), false);
  assert.equal(reopen(snap('收起', '没有新的事')), false);
  assert.equal(reopen(snap('停住', 'token 用完了')), false);
  assert.equal(reopen(snap('停住', '主人停止')), false);
  assert.equal(reopen(snap('在做')), true);
  assert.equal(reopen(snap('等你', '有题等你')), true);
  assert.equal(reopen({}), false, '快照还没取到不算');
  const stop = K.expectation({ op_id: 'o', kind: 'project_stop', project_key: 'p1', payload: {} }, new Set());
  assert.equal(stop(snap('在做')), false);
  assert.equal(stop(snap('等你')), false);
  assert.equal(stop(snap('停住', '主人停止')), true);
  assert.equal(K.expectation({ op_id: 'o', kind: 'reopen', payload: {} }, new Set()), null, '不带专项的没有预期');
  // 旧 Covey 不随回执带专项：快照 4 秒后才换成在做，跟取一直取到那时，不在补取两次（约 1 秒）后就停
  const c = clock(() => null);
  let view = snap('做完');
  const pull = async (p) => { await c.pull(p); if (c.t >= 4000) view = snap('在做'); };
  const seen = await K.settle({ now: c.now, sleep: c.sleep, pull, view: () => view }, K.pullPlan({ kind: 'reopen', project_key: 'p1', payload: {} }),
    { phase: 'done', message: '已重新打开，负责人等你的新要求' }, reopen, K.settleMs('reopen'));
  assert.equal(seen, true);
  assert.ok(c.pulls.length > 1 + K.SETTLE_BLIND, `取了 ${c.pulls.length} 次`);
  assert.ok(c.t >= 4000 && c.t < 6000, `${c.t} 毫秒时停`);
});

test('switch / recover / project_finish 的收敛预期与长窗口：看板与侧栏无 turns 时也能按快照收敛', () => {
  assert.equal(K.settleMs('switch'), 15000);
  assert.equal(K.settleMs('recover'), 15000);
  assert.equal(K.settleMs('project_finish'), 15000);

  // switch：同时支持 turns 和 snap 视图收敛
  const swExp = K.expectation(
    { op_id: 'sw1', kind: 'switch', topic_key: 't1', payload: { model: 'agy:gemini-4-neon', effort: 'high', work_mode: '' } },
    new Set(),
  );
  assert.ok(swExp, 'switch 必须提供 expectation');
  assert.equal(swExp({ turns: { topic: { key: 't1', config: { model: 'claude:sonnet', effort: 'medium', work_mode: '' } }, turns: [] } }), false);
  assert.equal(swExp({ turns: { topic: { key: 't1', config: { model: 'agy:gemini-4-neon', effort: 'high', work_mode: '' } }, turns: [] } }), true);
  assert.equal(swExp({ snap: { topics: [{ key: 't1', config: { model: 'agy:gemini-4-neon', effort: 'high', work_mode: '' } }], projects: [], questions: [] } }), true);

  // 负责人带 force 的 switch：跨引擎延迟切或待停稳时，按匹配 force 的 pending_switch 收敛，不与另一档混淆
  const swDefer = K.expectation(
    { op_id: 'sw2', kind: 'switch', topic_key: 'lead1', payload: { model: 'codex:gpt', effort: 'high', work_mode: '', force: false } },
    new Set(),
  );
  assert.ok(swDefer);
  assert.equal(swDefer({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'high', work_mode: '', pending_switch: { label: 'Codex · gpt', force: true } } }], projects: [], questions: [] } }), false);
  assert.equal(swDefer({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'high', work_mode: '', pending_switch: { label: 'Codex · gpt', force: false } } }], projects: [], questions: [] } }), true);
  const swForce = K.expectation(
    { op_id: 'sw3', kind: 'switch', topic_key: 'lead1', payload: { model: 'codex:gpt', effort: 'high', work_mode: '', force: true } },
    new Set(),
  );
  assert.ok(swForce);
  assert.equal(swForce({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'high', work_mode: '', pending_switch: { label: 'Codex · gpt', force: false } } }], projects: [], questions: [] } }), false);
  assert.equal(swForce({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'high', work_mode: '', pending_switch: { label: 'Codex · gpt', force: true } } }], projects: [], questions: [] } }), true);

  // 二次改选同档待切：已有 force=false 的旧待切时，不得拿旧待切当成已对上，须看到新 label 或新 at 才收敛
  const stalePending = { label: 'Codex · gpt-6', force: false, at: 1000 };
  const swDeferSecond = K.expectation(
    { op_id: 'sw4', kind: 'switch', topic_key: 'lead1', payload: { model: 'codex:gpt-6-mini', effort: 'medium', work_mode: 'auto', force: false } },
    new Set(),
    '负责人这一轮做完后将自动切换为 Codex · gpt-6-mini，不打断这一轮',
    stalePending,
  );
  assert.ok(swDeferSecond);
  assert.equal(swDeferSecond({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: stalePending } }], projects: [], questions: [] } }), false);
  assert.equal(swDeferSecond({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: { label: 'Codex · gpt-6-mini', force: false, at: 1005 } } }], projects: [], questions: [] } }), true);

  // 同档旧待切仅改思考预算（label 不变但 at 刷新）：旧 at 仍判未对上，新 at 才判对上
  const swSameLabelNewAt = K.expectation(
    { op_id: 'sw5', kind: 'switch', topic_key: 'lead1', payload: { model: 'codex:gpt-6', effort: 'low', work_mode: 'auto', force: false } },
    new Set(),
    '',
    stalePending,
  );
  assert.ok(swSameLabelNewAt);
  assert.equal(swSameLabelNewAt({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: { label: 'Codex · gpt-6', force: false, at: 1000 } } }], projects: [], questions: [] } }), false);
  assert.equal(swSameLabelNewAt({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: { label: 'Codex · gpt-6', force: false, at: 1008 } } }], projects: [], questions: [] } }), true);

  // 仅凭后端待切回执（未传 prevPending）也能拦住旧模型 label，避免误收敛
  const swForceReceiptOnly = K.expectation(
    { op_id: 'sw6', kind: 'switch', topic_key: 'lead1', payload: { model: 'codex:gpt-6-mini', effort: 'medium', work_mode: 'auto', force: true } },
    new Set(),
    '已请负责人停下当前轮和排着的任务，停稳后将自动切换为 Codex · gpt-6-mini；停稳前发给负责人的话仍由原来的配置回答',
  );
  assert.ok(swForceReceiptOnly);
  assert.equal(swForceReceiptOnly({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: { label: 'Codex · gpt-6', force: true, at: 1000 } } }], projects: [], questions: [] } }), false);
  assert.equal(swForceReceiptOnly({ snap: { topics: [{ key: 'lead1', config: { model: 'claude:opus', effort: 'xhigh', work_mode: '', pending_switch: { label: 'Codex · gpt-6-mini', force: true, at: 1005 } } }], projects: [], questions: [] } }), true);

  // recover：看板或侧栏右键重跑时 v.turns 为空，靠 v.snap 准确收敛
  const recExp = K.expectation({ op_id: 'rc1', kind: 'recover', topic_key: 't2', payload: { job_id: '9', action: 'continue' } }, new Set());
  assert.ok(recExp);
  assert.equal(recExp({ snap: { topics: [{ key: 't2', state: '停住了', tone: 'stopped' }], projects: [], questions: [] } }), false);
  assert.equal(recExp({ snap: { topics: [{ key: 't2', state: '在做', tone: 'running' }], projects: [], questions: [] } }), true);

  // project_finish：停住专项变在做即收敛，原本在做拉一次即收敛
  const pfExp = K.expectation({ op_id: 'pf1', kind: 'project_finish', project_key: 'p1', payload: {} }, new Set());
  assert.ok(pfExp, 'project_finish 必须提供 expectation');
  assert.equal(pfExp({ snap: { projects: [{ key: 'p1', status: '停住', status_reason: 'token 用完了' }], topics: [], questions: [] } }), false);
  assert.equal(pfExp({ snap: { projects: [{ key: 'p1', status: '在做', status_reason: '' }], topics: [], questions: [] } }), true);
});

test('夜间自动推进「先等我」（hold_auto）：不删题不改话题态不锁表单，收到 holdable 清除即收敛', () => {
  const body = { op_id: 'ha1', kind: 'answer', topic_key: 't1', payload: { token: 'tok1', hold_auto: true } };
  assert.equal(K.settleMs('answer', body.payload), K.SETTLE_MS);
  assert.equal(K.answerAct(body), 'hold_auto');
  assert.equal(K.priorAnswer([{ op_id: 'ha1', seq: 1, kind: 'answer', state: 'done', payload: body.payload }], 'tok1'), null);

  const snap = {
    topics: [{ key: 't1', state: '等你', tone: 'waiting' }],
    projects: [],
    questions: [{ token: 'tok1', topic_key: 't1', state: 'open', auto_advance_holdable: true }],
  };
  assert.equal(K.applyOptimistic(snap, body), null, 'hold_auto 不应把待答题从快照移除或改成在做');

  const exp = K.expectation(body, new Set());
  assert.ok(exp);
  assert.equal(exp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok1', state: 'open', auto_advance_holdable: true } } }), false);
  assert.equal(exp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok1', state: 'open' } } }), true);
});

test('自动推进反悔动作（stop_auto / override_auto）：不造假回答气泡、不删题、同步刷新 settings 与 turns 并正确收敛', async () => {
  const P = await import('../client/src/data/pendingOps.ts');
  const W = await import('../client/src/cv/opWords.ts');
  const stopBody = { op_id: 'sa1', kind: 'answer', topic_key: 't1', payload: { token: 'tok1', stop_auto: true } };
  const ovBody = { op_id: 'oa1', kind: 'answer', topic_key: 't1', payload: { token: 'tok1', override_auto: true } };

  assert.equal(K.answerAct(stopBody), 'stop_auto');
  assert.equal(K.answerAct(ovBody), 'override_auto');
  assert.equal(K.priorAnswer([{ op_id: 'sa1', seq: 1, kind: 'answer', state: 'done', payload: stopBody.payload }], 'tok1'), null);
  assert.equal(K.priorAnswer([{ op_id: 'oa1', seq: 2, kind: 'answer', state: 'done', payload: ovBody.payload }], 'tok1'), null);

  assert.equal(P.buildIntentFromOutbox(stopBody, { includeAnswerBubble: true }).type, 'other', 'stop_auto 不应乐观插入用户回答气泡');
  assert.equal(P.buildIntentFromOutbox(ovBody, { includeAnswerBubble: true }).type, 'other', 'override_auto 不应乐观插入用户回答气泡');
  assert.match(W.opLine({ kind: 'answer', payload: stopBody.payload, state: 'done', message: '' }), /^停下来：/u);
  assert.match(W.opLine({ kind: 'answer', payload: ovBody.payload, state: 'done', message: '' }), /^改选：/u);
  assert.equal(
    W.opLine({ kind: 'answer', payload: stopBody.payload, state: 'done', message: '已停下来：这次自动推进对应的续跑已停止' }),
    '已停下来：这次自动推进对应的续跑已停止',
    '有后端回执时直接展示回执，不叠“停下来：已停下来：”重复前缀',
  );
  assert.equal(
    W.opLine({ kind: 'answer', payload: ovBody.payload, state: 'done', message: '已重开问题卡，请重新选择' }),
    '已重开问题卡，请重新选择',
  );
  assert.match(W.opLine({ kind: 'answer', payload: stopBody.payload, state: 'failed', message: '已经停下了' }), /^停下来：没办成：/u);

  const snap = {
    topics: [{ key: 't1', state: '在做', tone: 'running' }],
    projects: [],
    questions: [{ token: 'tok1', topic_key: 't1', state: 'answered' }],
  };
  assert.equal(K.applyOptimistic(snap, stopBody), null);
  assert.equal(K.applyOptimistic(snap, ovBody), null);

  const stopPlan = K.pullPlan(stopBody, false);
  assert.ok(stopPlan.all.some((p) => p.t === 'settings'), '停下来回执后应刷新设置页近期自动推进账本');
  assert.ok(stopPlan.all.some((p) => p.t === 'turns' && p.key === 't1'));

  const stopExp = K.expectation(stopBody, new Set());
  assert.ok(stopExp);
  assert.equal(stopExp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok1', state: 'answered', auto_control: { can_stop: true } } } }), false);
  assert.equal(stopExp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok1', state: 'answered', auto_control: { can_stop: false } } } }), true);

  const ovExp = K.expectation(ovBody, new Set());
  assert.ok(ovExp);
  assert.equal(ovExp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok1', state: 'answered', auto_control: { can_override: true } } } }), false);
  assert.equal(ovExp({ turns: { topic: { key: 't1' }, turns: [], question: { token: 'tok-new', state: 'open' } } }), true);
});

test('IM 二批只读与互动动作不触发插件列表重拉（PLUGIN_NO_PULL_ACTIONS）', () => {
  for (const action of ['im_merge_forward', 'im_emojis', 'im_read_state', 'im_forward', 'im_recall', 'im_edit', 'im_chat_resources']) {
    const plan = K.pullPlan({ kind: 'plugin_op', payload: { plugin_id: 'demo_im', action } });
    assert.deepEqual(plan, { all: [], follow: [] }, `${action} 不应触发插件索引刷新`);
  }
});
