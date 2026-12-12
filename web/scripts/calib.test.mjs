// 快照什么时候取整份（T876 校准）、切回前台和网络恢复、回执前的乐观更新、附件按服务端的段大小切。纯函数和假时钟，不碰网络。
// 跑：npm run test:calib
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as S from '../client/src/data/snapshotMerge.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as U from '../client/src/cv/uploadParts.ts';
import { errorText } from '../client/src/cv/format.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机底栏、页头、共用的导航零件（T1171），接起来读 */
const shellSrc = () => ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map((f) => read(`cv/${f}`)).join('\n');
const MIN = 60_000;

/** 假的页面：照 hooks/use-snapshot.ts 的 fetchSnapshotMerged 走一遍（plan → 取 → 失败记下时刻和次数 / 成功清掉 / 整份记时刻） */
function page() {
  const p = { c: S.calibStart(), cursor: null, has: false, log: [] };
  p.fetch = (now, { fail = false, gap = false, oldServer = false } = {}) => {
    const plan = S.planSnapshot(p.cursor, p.has, p.c, now);
    p.c = plan.next;
    if (fail) {
      p.c = S.calibFailed(p.c, now);
      p.log.push('fail');
      return;
    }
    p.c = S.calibOk(p.c);
    p.cursor = oldServer ? null : `c@${now}`;
    p.has = true;
    let full = plan.since === null;
    if (!full && gap) full = true; // 并不进去，再取一份整份
    if (full) p.c = S.calibGotFull(p.c, now);
    p.log.push(full ? `full:${plan.reason ?? 'gap'}` : 'inc');
  };
  return p;
}

test('第一次取整份；之后每秒都是增量，一小时里只有 30 分钟兜底的那一次整份（不再每分钟一份）', () => {
  const p = page();
  for (let t = 0; t <= 60 * MIN; t += 1000) p.fetch(t);
  const full = p.log.filter((x) => x.startsWith('full'));
  assert.deepEqual(full, ['full:first', 'full:backstop', 'full:backstop']);
  assert.equal(p.log.length, 3601);
  assert.equal(S.FULL_BACKSTOP_MS, 30 * MIN);
});

test('旧服务端（不给游标）：每次都是整份，和以前一样', () => {
  const p = page();
  for (let t = 0; t < 5000; t += 1000) p.fetch(t, { oldServer: true });
  assert.deepEqual(p.log, Array(5).fill('full:first'));
});

test('取失败（T1081）：短时间失败接着取增量，不再整份重取；连着失败满 10 分钟后的那次成功才整份，只补一次', () => {
  const p = page();
  p.fetch(0);
  p.fetch(1000);
  p.fetch(2000, { fail: true });
  p.fetch(3000, { fail: true });
  p.fetch(4000);
  p.fetch(5000);
  assert.deepEqual(p.log, ['full:first', 'inc', 'fail', 'fail', 'inc', 'inc']);
  const q = page();
  q.fetch(0);
  q.fetch(1000, { fail: true });
  q.fetch(5 * MIN, { fail: true });
  q.fetch(1000 + S.OFFLINE_FULL_MS);
  q.fetch(1000 + S.OFFLINE_FULL_MS + 1000);
  assert.deepEqual(q.log, ['full:first', 'fail', 'fail', 'full:reconnect', 'inc']);
  assert.equal(S.OFFLINE_FULL_MS, 10 * MIN);
});

test('失败后退避（T1081）：1、2、4……秒，最多 30 秒；成功一次就回到每秒；静置放慢到 3 秒', () => {
  let c = S.calibStart();
  assert.equal(S.pollMs(c, false), 1000);
  assert.equal(S.pollMs(c, true), S.IDLE_POLL_MS);
  c = S.calibFailed(c, 0);
  assert.equal(S.pollMs(c, false), 2000);
  c = S.calibFailed(c, 1);
  c = S.calibFailed(c, 2);
  assert.equal(S.pollMs(c, false), 8000);
  for (let i = 0; i < 10; i += 1) c = S.calibFailed(c, 3 + i);
  assert.equal(S.pollMs(c, true), S.BACKOFF_MAX_MS, '失败时退避优先于静置');
  assert.equal(c.failedAt, 0, '记的是第一次失败的时刻');
  c = S.calibOk(c);
  assert.deepEqual([c.fails, c.failedAt, S.pollMs(c, false)], [0, null, 1000]);
  assert.equal(S.IDLE_POLL_MS, 3000);
  assert.equal(S.IDLE_AFTER_MS, 30_000);
});

test('增量并不进去（断档）当场再取整份，兜底的 30 分钟从这次重算', () => {
  const p = page();
  p.fetch(0);
  p.fetch(10 * MIN, { gap: true });
  p.fetch(35 * MIN);
  p.fetch(40 * MIN);
  assert.deepEqual(p.log, ['full:first', 'full:gap', 'inc', 'full:backstop']);
});

test('网络恢复（online，T1081）：离线不满 10 分钟接着取增量；离线满 10 分钟下一次整份，之后照常增量', () => {
  const p = page();
  p.fetch(0);
  p.c = S.calibOffline(p.c, 500);
  p.c = S.calibOnline(p.c, 60_000);
  p.fetch(61_000);
  assert.deepEqual(p.log, ['full:first', 'inc']);
  p.c = S.calibOffline(p.c, 100_000);
  p.c = S.calibOffline(p.c, 200_000);
  p.c = S.calibOnline(p.c, 100_000 + S.OFFLINE_FULL_MS);
  assert.equal(p.c.offlineAt, null);
  p.fetch(100_000 + S.OFFLINE_FULL_MS + 1000);
  p.fetch(100_000 + S.OFFLINE_FULL_MS + 2000);
  assert.deepEqual(p.log.slice(2), ['full:online', 'inc']);
  // 没报过离线的 online 不整份
  const q = page();
  q.fetch(0);
  q.c = S.calibOnline(q.c, 5000);
  q.fetch(6000);
  assert.deepEqual(q.log, ['full:first', 'inc']);
});

test('切到后台又回来（T1081）：待满 10 分钟的那次整份校准，不满照常先取增量（以前满 30 秒就整份）；连着几次 hidden 从第一次算', () => {
  const p = page();
  p.fetch(0);
  p.c = S.calibHidden(p.c, 1000);
  p.c = S.calibVisible(p.c, 1000 + 5 * MIN);
  p.fetch(5 * MIN + 2000);
  assert.deepEqual(p.log, ['full:first', 'inc']);
  assert.equal(S.AWAY_FULL_MS, 10 * MIN);
  p.c = S.calibHidden(p.c, 6 * MIN);
  p.c = S.calibHidden(p.c, 7 * MIN);
  p.c = S.calibVisible(p.c, 6 * MIN + S.AWAY_FULL_MS);
  assert.equal(p.c.hiddenAt, null);
  assert.equal(p.c.pending, 'back');
  p.fetch(6 * MIN + S.AWAY_FULL_MS + 1000);
  p.fetch(6 * MIN + S.AWAY_FULL_MS + 2000);
  assert.deepEqual(p.log.slice(2), ['full:back', 'inc']);
});

test('在后台待满 10 分钟、其间取失败过：回来只补一次整份', () => {
  const p = page();
  p.fetch(0);
  p.c = S.calibHidden(p.c, 1000);
  p.fetch(2000, { fail: true }); // 后台时网页操作回执后的取数失败（opTrack 的 pull 不看前后台）
  p.c = S.calibVisible(p.c, 1000 + S.AWAY_FULL_MS);
  p.fetch(1000 + S.AWAY_FULL_MS + 500);
  p.fetch(1000 + S.AWAY_FULL_MS + 1500);
  assert.deepEqual(p.log, ['full:first', 'fail', 'full:back', 'inc']);
});

test('planSnapshot 领走待校准理由；这次失败了 calibFailed 记下失败（满 10 分钟再整份）', () => {
  const c = { ...S.calibStart(), lastFullAt: 0, pending: 'back' };
  const plan = S.planSnapshot('cur', true, c, 1000);
  assert.deepEqual([plan.since, plan.reason, plan.next.pending], [null, 'back', null]);
  const failed = S.calibFailed(plan.next, 1000);
  assert.deepEqual([failed.fails, failed.failedAt], [1, 1000]);
  const inc = S.planSnapshot('cur', true, { ...c, pending: null, lastFullAt: 1000 }, 2000);
  assert.deepEqual([inc.since, inc.reason], ['cur', null]);
  assert.equal(S.planSnapshot('cur', false, S.calibStart(), 0).reason, 'first', '缓存里没有上一份');
});

test('use-snapshot（原 use-workbench）：校准状态是模块变量；前后台、网络恢复只挂一份监听，卸下时摘掉；切回前台取快照、开着的话题和大厅，不取消在途请求', () => {
  const src = read('hooks/use-snapshot.ts');
  assert.match(src, /let calib: Calib = calibStart\(\);/u);
  assert.match(src, /const plan = planSnapshot\(snapCursor, /u);
  assert.match(src, /calib = calibFailed\(calib, Date\.now\(\)\)/u);
  assert.match(src, /calib = calibOk\(calib\)/u);
  assert.match(src, /window\.addEventListener\('offline', onOffline\)/u);
  assert.match(src, /document\.addEventListener\('visibilitychange', onVisibility\)/u);
  assert.match(src, /document\.removeEventListener\('visibilitychange', onVisibility\)/u);
  assert.match(src, /window\.addEventListener\('online', onOnline\)/u);
  assert.match(src, /window\.removeEventListener\('online', onOnline\)/u);
  assert.match(src, /if \(watchers === 1 && /u);
  assert.match(src, /useEffect\(\(\) => watchPage\(qc\), \[qc\]\)/u);
  assert.match(src, /refetchQueries\(\{ queryKey: \['turns'\], type: 'active' \}, no\)/u);
  assert.match(src, /refetchQueries\(\{ queryKey: ROOM_KEY, type: 'active' \}, no\)/u);
  assert.match(src, /const no = \{ cancelRefetch: false \} as const;/u);
  assert.doesNotMatch(src, /refetchIntervalInBackground: true/u, '后台不轮询');
  assert.doesNotMatch(read('data/snapshotMerge.ts'), /FULL_EVERY_MS|sinceFor/u, '每分钟整份的老办法不回来');
});

/* ---------- 乐观更新 ---------- */
const topic = (key, extra = {}) => ({ key, title: key, updated_at: 1, state: '做完', kind: 'topic', unseen: false, ...extra });
const snap = (topics) => ({ synced_at: 's', butler_key: null, projects: [], topics, questions: [] });

test('乐观更新只做 seen 和 dismiss：seen 把 unseen 置 false、有结果没看换成 done；dismiss 把 board 置空串；别的操作不改', () => {
  const t = topic('a', { unseen: true, tone: 'result', board: 'result' });
  assert.deepEqual(K.optimisticTopic({ kind: 'seen' }, t), { ...t, unseen: false, tone: 'done' });
  assert.equal(K.optimisticTopic({ kind: 'seen' }, topic('b', { tone: 'done' })), null, '已经看过');
  assert.deepEqual(K.optimisticTopic({ kind: 'dismiss' }, t), { ...t, board: '' });
  assert.equal(K.optimisticTopic({ kind: 'dismiss' }, topic('c', { board: '' })), null, '已经不在看板上');
  assert.equal(K.optimisticTopic({ kind: 'dismiss' }, topic('d')), null, '没开看板（不推 board）');
  for (const kind of ['say', 'answer', 'stop', 'recover', 'launch', 'switch']) assert.equal(K.optimisticTopic({ kind }, t), null, kind);
});

test('放进快照只换这一个话题的对象，别的沿用；缓存里没有快照、没有这个话题、不用改都是 null', () => {
  const a = topic('a', { unseen: true, tone: 'result' });
  const b = topic('b');
  const s = snap([b, a]);
  const got = K.applyOptimistic(s, { kind: 'seen', topic_key: 'a' });
  assert.equal(got.snap.topics[0], b);
  assert.equal(got.snap.topics[1].unseen, false);
  assert.equal(got.mark.was, a);
  assert.equal(got.mark.placed, got.snap.topics[1]);
  assert.equal(s.topics[1], a, '原来的快照不动');
  assert.equal(K.applyOptimistic(undefined, { kind: 'seen', topic_key: 'a' }), null);
  assert.equal(K.applyOptimistic(s, { kind: 'seen', topic_key: 'zz' }), null);
  assert.equal(K.applyOptimistic(s, { kind: 'seen', topic_key: 'b' }), null);
  assert.equal(K.applyOptimistic(s, { kind: 'seen' }), null);
});

test('改回：缓存里还是放进去的那个对象才换回；增量期间推来了它的新状态、或取过整份，以推来的为准', () => {
  const a = topic('a', { board: 'stopped', tone: 'stopped' });
  const got = K.applyOptimistic(snap([a]), { kind: 'dismiss', topic_key: 'a' });
  // 增量并进来别的话题（mergeSnapshot 沿用没变的对象）：放进去的还在，改回
  const merged = S.mergeSnapshot(got.snap, { ...snap([topic('x')]), partial: true, keys: ['x', 'a'], cursor: 'c' });
  const back = K.undoOptimistic(merged, got.mark);
  assert.equal(back.topics.find((t) => t.key === 'a'), a);
  // Covey 推来了 a 的新状态：不改回
  const pushed = S.mergeSnapshot(got.snap, { ...snap([topic('a', { board: '' })]), partial: true, keys: ['a'], cursor: 'c' });
  assert.equal(K.undoOptimistic(pushed, got.mark), null);
  assert.equal(K.undoOptimistic(undefined, got.mark), null);
});

test('什么时候改回：只有服务端明确拒绝（failed）才回滚；等满没回音（timeout）转为等 Covey 确认不静默回滚；办成了不改回', () => {
  assert.equal(K.shouldUndo('failed', false), true);
  assert.equal(K.shouldUndo('timeout', false), false);
  assert.equal(K.shouldUndo('timeout', true), false);
  assert.equal(K.shouldUndo('done', false), false);
});

test('发件跟踪接上统一 pendingOps：trackOp 登记意图、失败按 shouldUndo 撤回、超时转 awaiting_confirm；seen 走 sendQuiet', () => {
  const so = read('cv/sendOp.ts');
  assert.match(so, /registerPendingOp\(qc, body, 'waiting'\)/u);
  assert.match(so, /if \(shouldUndo\(r\.phase, !!o\.gone\?\.\(\)\)\)/u);
  assert.match(so, /pendingOps\.apply\(body\.op_id, 'timeout'\)/u);
  assert.match(so, /export function sendQuiet\(qc: QueryClient, body: OutboxRequest\): void/u);
  for (const f of ['cv/Board.tsx', 'cv/Conversation.tsx']) {
    const src = read(f);
    assert.match(src, /sendQuiet\(qc, \{ op_id: newOpId\(\), kind: 'seen'/u, f);
    assert.doesNotMatch(src, /postOutboxQuiet\(\{ op_id: newOpId\(\), kind: 'seen'/u, f);
  }
  // seen 回执后不取数；dismiss 回执后只取这个话题和增量快照
  assert.deepEqual(K.pullPlan({ kind: 'seen', topic_key: 'a', payload: {} }), { all: [], follow: [] });
  assert.deepEqual(K.pullPlan({ kind: 'dismiss', topic_key: 'a', payload: {} }, true).follow.map(K.pullId), ['turns:a']);
});

/* ---------- 附件分段 ---------- */
test('附件分段：新服务端给 part_bytes 且段数对得上就照它切，最后一段可以短；旧服务端、对不上照 512 KiB', () => {
  const K512 = 512 * 1024;
  const size = 10 * 1024 * 1024 + 7;
  const MB4 = 4 * 1024 * 1024;
  assert.equal(U.partBytesOf({ parts: 3, part_bytes: MB4 }, size), MB4);
  assert.equal(U.partBytesOf({ parts: Math.ceil(size / K512) }, size), K512, '旧服务端不带 part_bytes');
  assert.equal(U.partBytesOf({ parts: 2, part_bytes: MB4 }, size), K512, '段数对不上');
  assert.equal(U.partBytesOf({ parts: 3, part_bytes: 0 }, size), K512);
  assert.equal(U.partBytesOf({ parts: 3, part_bytes: 1.5 }, size), K512);
  const ranges = [0, 1, 2].map((n) => U.partRange(n, MB4, size));
  assert.deepEqual(ranges, [[0, MB4], [MB4, 2 * MB4], [2 * MB4, size]]);
  assert.equal(ranges.reduce((s, [a, b]) => s + (b - a), 0), size, '拼起来正好是整个文件');
  const att = read('cv/attachments.ts');
  assert.match(att, /const each: number = partBytesOf\(started, f\.size\);/u);
  assert.doesNotMatch(att, /n \* UPLOAD_PART_BYTES/u);
});

test('附件上传调度、取消、Retry-After、错误文案与去缩略图落盘', async () => {
  // 并发上限 2 + 取消排队任务
  const q = U.createUploadQueue(2);
  let active = 0;
  let peak = 0;
  const done = [];
  const gates = [];
  const runTask = (id) =>
    q.enqueue(id, async () => {
      active += 1;
      peak = Math.max(peak, active);
      await new Promise((r) => gates.push(r));
      done.push(id);
      active -= 1;
    });
  const p1 = runTask('k1');
  const p2 = runTask('k2');
  const p3 = runTask('k3');
  const p4 = runTask('k4');
  assert.deepEqual(q.stats(), { active: 2, queued: 2 });
  q.cancel('k3');
  assert.deepEqual(q.stats(), { active: 2, queued: 1 });
  while (gates.length || q.stats().active > 0) {
    const fn = gates.shift();
    if (fn) fn();
    await new Promise((r) => setTimeout(r, 0));
  }
  await Promise.all([p1, p2, p3, p4]);
  assert.equal(peak, 2);
  assert.deepEqual(done, ['k1', 'k2', 'k4'], '取消的排队任务不会执行');

  // 非重试 4xx、取消错误与 Retry-After 退避
  const abortErr = Object.assign(new Error('canceled'), { name: 'AbortError' });
  assert.equal(U.isRetryableUploadError(abortErr), false);
  assert.equal(U.isRetryableUploadError({ response: { status: 413 } }), false);
  assert.equal(U.isRetryableUploadError({ response: { status: 400 } }), false);
  assert.equal(U.isRetryableUploadError({ response: { status: 503 } }), true);
  assert.equal(U.isRetryableUploadError({ response: { status: 429 } }), true);
  assert.equal(U.uploadRetryDelayMs({ response: { status: 503, headers: { 'retry-after': '5' } } }, 0), 5000);
  assert.equal(U.uploadRetryDelayMs({ response: { status: 500 } }, 1), 1200);

  // sleepWithSignal 取消即刻中断
  const ac = new AbortController();
  const sleeping = U.sleepWithSignal(30_000, ac.signal);
  ac.abort();
  await assert.rejects(sleeping, (e) => U.isAbortError(e));

  // localStorage 剥离 thumb dataURL
  const saved = U.stripThumbsForStorage([
    { key: 'a', phase: 'done', file: { id: 'f1' }, thumb: 'data:image/jpeg;base64,AAA' },
    { key: 'b', phase: 'uploading', thumb: 'data:image/jpeg;base64,BBB' },
  ]);
  assert.equal(saved.length, 1);
  assert.equal('thumb' in saved[0], false, '落盘前必须剥掉图片缩略图 dataURL');

  // errorText 识别 Nest 顶层 message（如 503 内存护栏）
  assert.equal(errorText({ response: { status: 503, data: { statusCode: 503, message: '服务端内存紧张，稍后再试' } } }), '服务端内存紧张，稍后再试');
});

// T876：首屏预取按集合、只补缺的和过期的（data/warmup.ts）
import { askedKeys, needsWarm, warmList, warmMax, warmSig, WARM_CONCURRENCY, WARM_STALE_MS } from '../client/src/data/warmup.ts';

test('预取：要紧的在前，电脑最多 6 个、手机 4 个（T1081，以前 24 个）；不预取管家；顺序变了集合签名不变；只补缺的和超过 5 分钟的', () => {
  const t = (key, state, at, extra = {}) => ({ key, state, updated_at: at, unseen: false, kind: 'topic', ...extra });
  const topics = [t('a', '空闲', 10), t('b', '在做', 5), t('c', '等你', 1), t('d', '空闲', 20, { unseen: true })];
  const list = warmList(topics);
  // T1081 二期：按档排——等你（看板“去回答”）最先，再在做，再没看过的结果，再最近的
  assert.deepEqual(list, ['c', 'b', 'd', 'a']);
  const swapped = warmList([t('a', '空闲', 10), t('b', '在做', 30), t('c', '等你', 1), t('d', '空闲', 20, { unseen: true })]);
  assert.equal(warmSig(swapped), warmSig(list), '集合没变，effect 不重跑');
  const waits = Array.from({ length: 6 }, (_, i) => t(`w${i}`, '等你', i));
  assert.deepEqual(warmList([...Array.from({ length: 10 }, (_, i) => t(`r${i}`, '在做', 100 + i)), ...waits], warmMax(true)), ['w0', 'w1', 'w2', 'w3'], '手机 4 个先给等你的（同看板卡片顺序：最早问的在前），在做的再新也排后面');
  const asked = askedKeys([{ topic_key: 'r3', state: 'open' }, { topic_key: 'r4', state: 'answered' }]);
  assert.deepEqual([...asked], ['r3'], '只认 open 的题');
  assert.deepEqual(warmList([...Array.from({ length: 10 }, (_, i) => t(`r${i}`, '在做', 100 + i)), t('w0', '等你', 1)], warmMax(true), asked), ['w0', 'r3', 'r9', 'r8'], '有题在等的话题状态没写等你也算等你（同看板）');
  const many = Array.from({ length: 40 }, (_, i) => t(`k${i}`, '在做', i));
  assert.equal(warmList(many).length, 6);
  assert.equal(warmList(many, warmMax(true)).length, 4);
  assert.equal(warmList(many, warmMax(false)).length, 6);
  assert.equal(WARM_CONCURRENCY, 2);
  assert.deepEqual(warmList([t('m', '在做', 99, { kind: 'butler' })]), [], '管家走大厅，不预取它的轮次');
  assert.equal(needsWarm(undefined, 1000), true);
  assert.equal(needsWarm(0, 1000), true);
  assert.equal(needsWarm(1000, 1000 + WARM_STALE_MS - 1), false);
  assert.equal(needsWarm(1000, 1000 + WARM_STALE_MS + 1), true);
});

test('快照响应不完整（空串、截断的 JSON 被当成字符串、缺 topics）不当快照', () => {
  assert.equal(S.isSnapshot(''), false);
  assert.equal(S.isSnapshot('{"topics":[1,'), false);
  assert.equal(S.isSnapshot(null), false);
  assert.equal(S.isSnapshot({ projects: [], questions: [] }), false);
  assert.equal(S.isSnapshot({ topics: [], projects: [], questions: [], synced_at: null }), true);
});

test('快照按页分级节拍（T1081 二期）：对话页 2.5/4 秒，设置这类 2.5/5 秒，看板刚碰 1.5 秒、静置有在跑 3.5 秒、全站没在跑 5 秒；失败照旧退避', () => {
  const c = S.calibStart();
  assert.equal(S.pollPage('/butler'), 'conv');
  assert.equal(S.pollPage('/topics/abc'), 'conv');
  assert.equal(S.pollPage('/projects/p'), 'conv');
  assert.equal(S.pollPage('/projects/p/chat'), 'conv');
  assert.equal(S.pollPage('/projects/p/t/x'), 'conv');
  assert.equal(S.pollPage('/settings/memory'), 'quiet');
  assert.equal(S.pollPage('/search'), 'quiet');
  assert.equal(S.pollPage('/'), 'board');
  assert.equal(S.pollPage('/projects/p/brief'), 'board');
  assert.equal(S.pollPage('/topics'), 'board');
  assert.equal(S.pagePollMs(c, 'conv', 5000, true), 2500);
  assert.equal(S.pagePollMs(c, 'conv', 25_000, true), 4000);
  assert.equal(S.pagePollMs(c, 'quiet', 5000, true), 2500);
  assert.equal(S.pagePollMs(c, 'quiet', 15_000, true), 5000);
  assert.equal(S.pagePollMs(c, 'board', 5000, false), 1500);
  assert.equal(S.pagePollMs(c, 'board', 20_000, true), 1500);
  assert.equal(S.pagePollMs(c, 'board', 20_000, false), 2500);
  assert.equal(S.pagePollMs(c, 'board', 40_000, true), 3500);
  assert.equal(S.pagePollMs(c, 'board', 40_000, false), 5000);
  assert.equal(S.pagePollMs(S.calibFailed(c, 0), 'board', 1000, true), 2000, '失败退避优先');
  const hook = read('hooks/use-snapshot.ts');
  assert.match(hook, /refetchInterval: \(q\): number => pagePollMs\(calib, page, Date\.now\(\) - touchedAt, anyRunning\(q\.state\.data\)\)/u);
  assert.match(hook, /if \(touchedAt - lastSnapAt > 2000\) void qc\.refetchQueries/u, '一碰页面、离上次取到超过 2 秒就补取');
  assert.match(shellSrc(), /setPollPath\(loc\.pathname\);/u);
});

test('写操作改到专项（T1089 回归 B）：操作带的 project_key、记忆编辑的 project_key、批量每一处的 project_key、回执随带的 project 条目都要重取详情；改记忆认不出专项时全部开着的专项页重取；别的操作不取', () => {
  assert.deepEqual(K.projectsTouched({ kind: 'reopen', project_key: 'p1', payload: {} }), ['p1']);
  assert.deepEqual(K.projectsTouched({ kind: 'forget', project_key: 'p1', payload: { project_key: 'p1', entry_id: 'm' } }), ['p1'], '同一个只算一次');
  assert.deepEqual(K.projectsTouched({ kind: 'memory_edit', payload: { v: 43, action: 'add', scope: 'project', project_key: 'p2' } }), ['p2']);
  assert.deepEqual(K.projectsTouched({ kind: 'memory_edit', payload: { v: 43, action: 'batch', ops: [{ action: 'add', scope: 'project', project_key: 'p3' }, { action: 'edit', key: 'k', base: 'r' }, null] } }), ['p3']);
  assert.deepEqual(K.projectsTouched({ kind: 'memory_edit', payload: { v: 43, action: 'edit', keys: ['k'] } }), [K.ANY_PROJECT], '改已有条目只带 key：开着的专项页都重取');
  assert.deepEqual(K.projectsTouched({ kind: 'say', topic_key: 't', payload: {} }, [{ type: 'turn', key: 'x' }, { type: 'project', key: 'p4' }]), ['p4'], '回执随带的条目里有专项');
  assert.deepEqual(K.projectsTouched({ kind: 'say', topic_key: 't', payload: {} }, [{ type: 'turn', key: 'x' }]), [], '和专项无关：一个请求也不发');
  assert.deepEqual(K.projectsTouched({ kind: 'seen', topic_key: 't', payload: {} }), []);
});

test('sendOp：办成了才按 projectsTouched 失效专项详情，只重取开着的（refetchType active）', () => {
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../client/src/cv/sendOp.ts'), 'utf8');
  assert.match(src, /if \(r\.phase === 'done'\) \{\n\s+for \(const k of projectsTouched\(body, r\.patchedItems\)\) void qc\.invalidateQueries\(\{ queryKey: k === ANY_PROJECT \? \['project'\] : projectKey\(k\), refetchType: 'active' \}, no\);/u);
});
