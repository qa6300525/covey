// 快照按增量取（T765 D2，数据约定 v38）：什么时候带 since、增量怎么并进上一份、并不进去怎么办。
// 跑：npm run test:snapmerge
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as S from '../client/src/data/snapshotMerge.ts';

const topic = (key, updated, extra = {}) => ({ key, title: key, updated_at: updated, state: '空闲', kind: 'topic', ...extra });
const snap = (topics, extra = {}) => ({ synced_at: 's', butler_key: null, projects: [], topics, questions: [], ...extra });

test('什么时候带 since：有游标、缓存里有上一份、没有待校准的理由、离上次整份不满 30 分钟（各种理由见 calib.test.mjs）', () => {
  const c = { ...S.calibStart(), lastFullAt: 1000 };
  assert.equal(S.planSnapshot(null, false, c, 1000).since, null);
  assert.equal(S.planSnapshot(undefined, true, c, 1000).since, null, '旧服务端：没有 cursor，永远整份');
  assert.equal(S.planSnapshot('2026-11-25T10:00:00.000Z', true, c, 1000 + 59_000).since, '2026-11-25T10:00:00.000Z');
  assert.equal(S.planSnapshot('2026-11-25T10:00:00.000Z', true, c, 1000 + 10 * 60_000).since, '2026-11-25T10:00:00.000Z', '不再每分钟整份');
  assert.equal(S.planSnapshot('2026-11-25T10:00:00.000Z', true, c, 1000 + S.FULL_BACKSTOP_MS).since, null);
});

test('整份（没有 partial，旧服务端或没带 since）直接替换', () => {
  const res = snap([topic('a', 3)], { cursor: 'c2' });
  assert.equal(S.mergeSnapshot(snap([topic('b', 1)], { cursor: 'c1' }), res), res);
  assert.equal(S.mergeSnapshot(undefined, res), res);
});

test('增量：变过的盖掉旧的，没变的留着，不在 keys 里的拿掉，顺序照 keys，游标换成新的', () => {
  const a = topic('a', 1, { title: '旧 a' });
  const b = topic('b', 2);
  const c = topic('c', 3);
  const prev = snap([c, b, a], { cursor: 'c1', synced_at: 'old' });
  const res = snap([topic('a', 9, { title: '新 a' }), topic('d', 8)], {
    partial: true, keys: ['a', 'd', 'c'], cursor: 'c2', synced_at: 'new', questions: [{ token: 'q' }], projects: [{ key: 'p' }], asks: { waiting: 1 },
  });
  const m = S.mergeSnapshot(prev, res);
  assert.deepEqual(m.topics.map((t) => t.key), ['a', 'd', 'c']);
  assert.equal(m.topics[0].title, '新 a');
  assert.equal(m.topics[2], c, '没变的话题沿用原来的对象');
  assert.equal(m.cursor, 'c2');
  assert.equal(m.synced_at, 'new');
  assert.deepEqual(m.questions, [{ token: 'q' }]);
  assert.deepEqual(m.projects, [{ key: 'p' }]);
  assert.deepEqual(m.asks, { waiting: 1 });
  assert.equal('partial' in m || 'keys' in m, false, '合出来的和整份一样');
});

test('增量里什么都没变：沿用上一份的话题数组（依赖它的组件不白重算）', () => {
  const t = [topic('a', 2), topic('b', 1)];
  const prev = snap(t, { cursor: 'c1' });
  const m = S.mergeSnapshot(prev, snap([], { partial: true, keys: ['a', 'b'], cursor: 'c2' }));
  assert.equal(m.topics, t);
  // 顺序变了（updated_at 变了的话题本身会在 res.topics 里）就换新数组
  const m2 = S.mergeSnapshot(prev, snap([topic('b', 5)], { partial: true, keys: ['b', 'a'], cursor: 'c2' }));
  assert.deepEqual(m2.topics.map((x) => x.key), ['b', 'a']);
});

test('并不进去就返回 null（调用方改取整份）：没有上一份、没带 keys、keys 里有话题上一份和响应里都没有', () => {
  const res = snap([topic('a', 1)], { partial: true, keys: ['a'], cursor: 'c' });
  assert.equal(S.mergeSnapshot(undefined, res), null);
  assert.equal(S.mergeSnapshot(snap([], { cursor: 'c0' }), { ...res, keys: undefined }), null);
  assert.equal(S.mergeSnapshot(snap([topic('z', 1)], { cursor: 'c0' }), { ...res, keys: ['a', 'missing'] }), null);
});

test('服务端：since、cursor、keys、partial 和 wait 都在，不带参数时和以前一样', () => {
  const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'server', 'modules', 'workbench');
  const q = readFileSync(join(dir, 'workbench.snapshot.ts'), 'utf8');
  // 不带参数的 /api/snapshot 走 snapshotFor 的默认值（旧的 snapshot() 透传没人调，T1161 删了）；快照在 T1165 从门面类搬进 workbench.snapshot.ts，门面照样转过去
  assert.match(q, /async snapshotFor\(sinceRaw: string \| null = null, opts: SnapshotOptions = \{\}\)/u);
  assert.match(readFileSync(join(dir, 'workbench.query.service.ts'), 'utf8'), /snapshotFor\(sinceRaw: string \| null = null, opts: SnapshotOptions = \{\}\): Promise<SnapshotReply> \{\n    return this\.snaps\.snapshotFor\(sinceRaw, opts\);/u);
  assert.match(q, /partial: true as const, keys:/u);
  assert.match(q, /make_interval\(secs => \$\{CURSOR_OVERLAP_S\}\)/u);
  assert.match(q, /export const CURSOR_OVERLAP_S = 60;/u, '游标往前留 60 秒：一条写入从开始到提交超过 5 秒也不漏');
  assert.match(q, /select topic_key from turns where _updated_at > /u);
  const inbox = readFileSync(join(dir, 'workbench.sync.service.ts'), 'utf8');
  assert.match(inbox, /return \{ items: res\.value, waited: res\.waited, top: /u);
  assert.match(inbox, /if \(waitMs === null\) \{\s+const items: OutboxRow\[\] = await fetchRows\(\);\s+return \{ items, top \};/u);
  const ctl = readFileSync(join(dir, 'workbench.openapi.controller.ts'), 'utf8');
  assert.match(ctl, /INBOX_WAIT_MAX = 10/u);
  assert.match(readFileSync(join(dir, 'workbench.controller.ts'), 'utf8'), /OUTBOX_WAIT_MAX = 8/u);
});

test('游标不放进缓存的快照里（它每次都变，放进去会让用快照的页面每秒重画一遍）', () => {
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'hooks', 'use-snapshot.ts'), 'utf8');
  assert.match(src, /let snapCursor: string \| null = null;/u);
  assert.match(src, /const \{ cursor: _cursor, \.\.\.data \} = out;/u);
  assert.match(src, /planSnapshot\(snapCursor, !!qc\.getQueryData<SnapshotResponse>\(SNAPSHOT_KEY\), calib, Date\.now\(\)\)/u);
});

/* ---------- T1081 契约 K1：专项增量 ---------- */
const proj = (key, extra = {}) => ({ key, title: key, counts: { topics: 1, waiting: 0, running: 0 }, ...extra });

test('专项增量（K1，带 pinc=1）：变过的专项盖掉旧的、没变的沿用原来的对象、不在 project_keys 里的拿掉，顺序照 project_keys', () => {
  const a = proj('a');
  const b = proj('b');
  const c = proj('c');
  const prev = snap([topic('t', 1)], { projects: [a, b, c] });
  const res = snap([], { partial: true, keys: ['t'], cursor: 'c2', projects: [proj('b', { title: '新 b' })], projects_partial: true, project_keys: ['b', 'a'] });
  const m = S.mergeSnapshot(prev, res);
  assert.deepEqual(m.projects.map((p) => p.key), ['b', 'a']);
  assert.equal(m.projects[0].title, '新 b');
  assert.equal(m.projects[1], a, '没变的专项沿用原来的对象');
  for (const k of ['projects_partial', 'project_keys', 'project_counts', 'partial', 'keys']) assert.equal(k in m, false, `${k} 不进缓存`);
  assert.equal(m.topics, prev.topics, '话题也没变：沿用上一份的数组');
});

test('专项什么都没变：沿用上一份的数组；只有计数变了的换成带新计数的对象', () => {
  const a = proj('a');
  const b = proj('b');
  const prev = snap([], { projects: [a, b] });
  const same = S.mergeSnapshot(prev, snap([], { partial: true, keys: [], projects: [], projects_partial: true, project_keys: ['a', 'b'], project_counts: { a: a.counts } }));
  assert.equal(same.projects, prev.projects);
  const cnt = S.mergeSnapshot(prev, snap([], { partial: true, keys: [], projects: [], projects_partial: true, project_keys: ['a', 'b'], project_counts: { b: { topics: 3, waiting: 1, running: 1 } } }));
  assert.equal(cnt.projects[0], a);
  assert.deepEqual(cnt.projects[1].counts, { topics: 3, waiting: 1, running: 1 });
  assert.notEqual(cnt.projects[1], b);
});

test('专项增量并不进去（project_keys 里有上一份和响应里都没有的、或没带 project_keys）：返回 null，改取整份；旧服务端（没有 projects_partial）照旧整份替换专项', () => {
  const prev = snap([], { projects: [proj('a')] });
  assert.equal(S.mergeSnapshot(prev, snap([], { partial: true, keys: [], projects: [], projects_partial: true, project_keys: ['a', 'zz'] })), null);
  assert.equal(S.mergeSnapshot(prev, snap([], { partial: true, keys: [], projects: [], projects_partial: true })), null);
  const old = S.mergeSnapshot(prev, snap([], { partial: true, keys: [], projects: [proj('x')] }));
  assert.deepEqual(old.projects.map((p) => p.key), ['x']);
});

test('use-snapshot（原 use-workbench）：请求参数由 snapshotQuery 给（pinc、compact 必带，增量带 rev、khash、qhash）；没变（unchanged）时沿用上一份对象，不重画', () => {
  const api = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'api', 'workbench.ts'), 'utf8');
  assert.match(api, /params: snapshotQuery\(since, o\)/u, 'fetchSnapshot 真发出去的参数就是 snapshotQuery 的');
  const hook = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'hooks', 'use-snapshot.ts'), 'utf8');
  assert.match(hook, /if \(isSnapshotUnchanged\(got\)\) \{/u);
  assert.match(hook, /if \(prev\) return prev;/u);
});

/* ---------- T1081 二期：compact=1 与契约 K7（强制防脱节：一期 compact=1 没接通过） ---------- */
import { snapshotQuery } from '../client/src/data/snapshotQuery.ts';

test('快照请求：整份也必带 pinc=1、compact=1；增量必带 since、rev、khash、qhash（没有哈希时带空串，服务端当没带）', () => {
  assert.deepEqual(snapshotQuery(null), { pinc: 1, compact: 1 });
  const inc = snapshotQuery('c9', { rev: '7-1', khash: 'abcd', qhash: 'ef01' });
  assert.deepEqual(inc, { pinc: 1, compact: 1, since: 'c9', rev: '7-1', khash: 'abcd', qhash: 'ef01' });
  const bare = snapshotQuery('c9');
  for (const k of ['pinc', 'compact', 'since', 'rev', 'khash', 'qhash']) assert.ok(k in bare, k);
  const hook = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'hooks', 'use-snapshot.ts'), 'utf8');
  assert.match(hook, /fetchSnapshot\(since, \{ rev: dataRev, khash: keysHash, qhash: questionsHash, intent(?:, signal: ctrl\.signal)? \}\)/u, '增量真把上一份的哈希带上');
});

test('K7：话题集合没变（keys_unchanged）沿用上一份的话题，变过的盖掉、按 updated_at 倒序重排；问题没变（questions_unchanged）沿用同一个数组', () => {
  const a = topic('a', 3);
  const b = topic('b', 2);
  const c = topic('c', 1);
  const qs = [{ token: 'q1', topic_key: 'a' }];
  const prev = snap([a, b, c], { questions: qs, cursor: 'c1' });
  const nothing = S.mergeSnapshot(prev, { synced_at: 's', butler_key: null, projects: [], topics: [], partial: true, keys_unchanged: true, questions_unchanged: true, keys_hash: 'k', questions_hash: 'q' });
  assert.equal(nothing.topics, prev.topics, '什么都没变：同一个数组');
  assert.equal(nothing.questions, qs, '问题沿用同一个数组');
  for (const k of ['keys_unchanged', 'questions_unchanged', 'keys_hash', 'questions_hash']) assert.equal(k in nothing, false, `${k} 不进缓存`);
  const moved = S.mergeSnapshot(prev, snap([topic('c', 9, { title: '新 c' })], { partial: true, keys_unchanged: true, questions: [{ token: 'q2' }] }));
  assert.deepEqual(moved.topics.map((t) => t.key), ['c', 'a', 'b'], '两个在跑的话题更新时刻互换也排得对（集合哈希按 key 字典序，不看顺序）');
  assert.equal(moved.topics[1], a);
  assert.deepEqual(moved.questions, [{ token: 'q2' }]);
  assert.equal(S.mergeSnapshot(prev, snap([topic('zz', 9)], { partial: true, keys_unchanged: true })), null, '冒出上一份没有的话题：并不进去，改取整份');
  assert.equal(S.mergeSnapshot(undefined, { synced_at: 's', butler_key: null, projects: [], topics: [], questions_unchanged: true }), null, '没有上一份不能沿用问题');
  assert.equal(S.isSnapshot({ topics: [], projects: [], questions_unchanged: true }), true, '问题没变时不带 questions 也算一份快照');
});

test('专项详情跟着快照刷新（T1089 回归 B）：增量带回来的专项、整份里 updated_at／记忆条数／文件份数变了的、新冒出来的算改了；没变、只是话题计数变了、没有上一份时不算', () => {
  const a = proj('a', { updated_at: 10, memory_count: 3, library_count: 1 });
  const b = proj('b', { updated_at: 20, memory_count: 0, library_count: 0 });
  const prev = snap([], { projects: [a, b] });
  assert.deepEqual(S.changedProjects(prev, { projects: [proj('b', { updated_at: 20 })], projects_partial: true }), ['b'], '增量带回来的就是改过的');
  assert.deepEqual(S.changedProjects(prev, { projects: [], projects_partial: true }), [], '增量里没有专项（只有话题计数变了，走 project_counts）');
  assert.deepEqual(S.changedProjects(prev, { projects: [a, b] }), [], '整份、什么都没变：一个也不失效（静置 0 请求）');
  assert.deepEqual(S.changedProjects(prev, { projects: [{ ...a }, { ...b }] }), [], '整份、对象换了但字段一样：不算');
  assert.deepEqual(S.changedProjects(prev, { projects: [{ ...a, memory_count: 4 }, b] }), ['a'], 'Covey 新记了一条专项记忆');
  assert.deepEqual(S.changedProjects(prev, { projects: [a, { ...b, library_count: 1 }] }), ['b'], '新加了一份文件');
  assert.deepEqual(S.changedProjects(prev, { projects: [{ ...a, updated_at: 11 }, b] }), ['a'], '专项本身改过（改记忆正文条数不变时靠它）');
  assert.deepEqual(S.changedProjects(prev, { projects: [a, b, proj('c', { updated_at: 30 })] }), ['c'], '新冒出来的专项');
  assert.deepEqual(S.changedProjects(undefined, { projects: [a, b] }), [], '没有上一份（冷启第一份）：专项页挂上时自己取');
});

test('use-snapshot（原 use-workbench）：取到快照后按 changedProjects 只失效开着的专项页（refetchType active）；精简标记可订阅，本地缓存是精简快照时入口就置位', () => {
  const wb = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../client/src/hooks/use-snapshot.ts'), 'utf8');
  assert.match(wb, /if \(isCompactSnap\(\)\) for \(const k of changedProjects\(prev, res\)\) void qc\.invalidateQueries\(\{ queryKey: projectKey\(k\), refetchType: 'active' \}, no\);/u);
  assert.match(wb, /if \(boot\.snapshot\.compact === true\) markCompactSnap\(\);/u, '冷启读本地缓存时就置位');
  assert.match(wb, /if \(r\.compact === true\) markCompactSnap\(\);/u, '线上快照是精简版时置位');
  assert.doesNotMatch(wb, /refetchInterval[^\n]*projectKey|projectKey[^\n]*refetchInterval/u, '专项详情不加定时轮询');
});

test('v76 单调 ver 与删除墓碑：低 ver 绝不覆盖高 ver，墓碑按 ver 精准删除且不泄露进缓存，data_rev 换库/倒退可识别', () => {
  const prev = snap([topic('a', 10, { title: '新a', ver: 200 }), topic('b', 8, { title: 'b', ver: 150 })], {
    projects: [proj('p1', { title: '新专项', ver: 200 }), proj('p2', { title: '待删专项', ver: 100 })],
    questions: [{ token: 'q1', topic_key: 'a', state: 'open', ver: 200 }, { token: 'q2', topic_key: 'b', state: 'open', ver: 100 }],
  });

  // 增量低 ver 不覆盖高 ver
  const staleInc = S.mergeSnapshot(prev, snap([topic('a', 9, { title: '旧a', ver: 100 })], {
    partial: true,
    keys: ['a', 'b'],
    projects_partial: true,
    projects: [proj('p1', { title: '旧专项', ver: 100 })],
    project_keys: ['p1', 'p2'],
    questions: [{ token: 'q1', topic_key: 'a', state: 'open', ver: 100 }, { token: 'q2', topic_key: 'b', state: 'open', ver: 100 }],
  }));
  assert.equal(staleInc.topics.find((t) => t.key === 'a').title, '新a');
  assert.equal(staleInc.projects.find((p) => p.key === 'p1').title, '新专项');
  assert.equal(staleInc.questions.find((q) => q.token === 'q1').ver, 200);

  // 整份晚到低 ver 同样不回滚高 ver
  const staleFull = S.mergeSnapshot(prev, snap([topic('a', 9, { title: '整份旧a', ver: 120 }), topic('b', 8, { title: 'b', ver: 150 })], {
    projects: [proj('p1', { title: '整份旧专项', ver: 120 })],
    questions: [{ token: 'q1', topic_key: 'a', state: 'open', ver: 120 }],
  }));
  assert.equal(staleFull.topics.find((t) => t.key === 'a').title, '新a');
  assert.equal(staleFull.projects[0].title, '新专项');

  // 删除墓碑：高 ver 墓碑删除对应话题/专项/问题，低 ver 墓碑不误删高 ver 实体，deleted 字段不留进缓存
  const tombRes = S.mergeSnapshot(prev, snap([], {
    partial: true,
    keys: ['a'],
    projects_partial: true,
    projects: [],
    project_keys: ['p1'],
    questions_unchanged: true,
    deleted: [
      { type: 'topic', key: 'a', ver: 150 },
      { type: 'topic', key: 'b', ver: 200 },
      { type: 'project', key: 'p2', ver: 200 },
      { type: 'question', key: 'q2', ver: 200 },
    ],
  }));
  assert.deepEqual(tombRes.topics.map((t) => t.key), ['a']);
  assert.deepEqual(tombRes.projects.map((p) => p.key), ['p1']);
  assert.deepEqual(tombRes.questions.map((q) => q.token), ['q1']);
  assert.equal('deleted' in tombRes, false, 'deleted 墓碑不留在缓存快照里');

  // data_rev 代际换库或序号倒退检测
  assert.equal(S.revEpochConflict('abc.10-1000', 'abc.12-2000'), false, '同库递增正常');
  assert.equal(S.revEpochConflict('abc.10-1000', 'xyz.1-2000'), true, 'base 变化说明换库');
  assert.equal(S.revEpochConflict('abc.10-1000', 'abc.5-2000'), true, '同库序号倒退说明恢复备份');
  assert.equal(S.revEpochConflict('abc.10-1000', 'abc.10-1000'), false);
});

test('离页中止保护：不监听 beforeunload（取消离页不锁死轮询），pagehide 中止在途并在回前台/交互/pageshow 后自愈', async () => {
  const hookPath = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'hooks', 'use-snapshot.ts');
  const src = readFileSync(hookPath, 'utf8');
  assert.doesNotMatch(src, /addEventListener\(['"]beforeunload['"]/u, '不应在 beforeunload 永久锁死轮询');
  assert.match(src, /addEventListener\(['"]pagehide['"]/u, '保留 pagehide 中止在途请求');

  const ts = (await import('typescript')).default;
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const docListeners = new Map();
  const winListeners = new Map();
  const addL = (map) => (ev, fn) => {
    if (!map.has(ev)) map.set(ev, new Set());
    map.get(ev).add(fn);
  };
  const rmL = (map) => (ev, fn) => { map.get(ev)?.delete(fn); };
  const fire = (map, ev) => { for (const fn of [...(map.get(ev) ?? [])]) fn(); };

  let fetchCalls = 0;
  let lastSignal = null;
  let holdPending = null;
  const okReply = { synced_at: '2026-12-07T00:00:00Z', butler_key: null, projects: [], topics: [], questions: [], cursor: 'c1', data_rev: 'r1' };

  const stubs = {
    '@tanstack/react-query': { keepPreviousData: {}, useQuery: () => ({}), useQueryClient: () => ({}) },
    react: { useEffect: () => {}, useMemo: (f) => f(), useSyncExternalStore: (_, g) => g() },
    '@client/src/api/workbench': {
      fetchMe: async () => ({ name: null }),
      fetchReport: async () => ({}),
      fetchSearchResult: async () => ({}),
      fetchStats: async () => ({}),
      fetchUsage: async () => null,
      fetchUsageDetail: async () => null,
      fetchSnapshot: (_since, opts) => {
        fetchCalls += 1;
        lastSignal = opts?.signal ?? null;
        if (opts?.signal?.aborted) {
          const err = new Error('aborted');
          err.name = 'AbortError';
          return Promise.reject(err);
        }
        if (holdPending) {
          const trigger = holdPending;
          holdPending = null;
          return new Promise((resolve, reject) => {
            opts?.signal?.addEventListener('abort', () => {
              const err = new Error('aborted');
              err.name = 'AbortError';
              reject(err);
            }, { once: true });
            trigger(resolve);
          });
        }
        return Promise.resolve(okReply);
      },
    },
    '@shared/api.interface': { isSnapshotUnchanged: (r) => Boolean(r && r.unchanged) },
    '@client/src/data/snapCache': { bootEntry: () => null, validBootSync: () => null },
    '@client/src/data/snapshotMerge': S,
    '@client/src/lib/syncMeta': { setSyncedAt: () => {} },
    '@client/src/lib/topicIndex': { syncTopicIndex: () => {} },
    '@client/src/data/pendingOps': { overlaySnapshot: (d) => d, pendingOps: { reconcileSnapshot: () => {}, subscribeSnapshot: () => () => {}, snapshotOps: () => [] } },
    '@client/src/cv/unread': { overlayPendingRoomReads: (d) => d },
    '@client/src/lib/keepAlive': { usePaneActive: () => true },
    '@client/src/lib/compactSnap': { isCompactSnap: () => false, markCompactSnap: () => {}, subscribeCompactSnap: () => () => {} },
    './query-shared': { KEEP_MS: 60000, SNAPSHOT_KEY: ['snapshot'], quietWhenHidden: () => ({}), ROOM_KEY: ['room'], ACTIVITY_ROOM_KEY: ['room', 'activity'], projectKey: (k) => ['project', k], roomKey: () => ['room'], turnsKey: (k) => ['turns', k] },
  };

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const fakeDoc = { visibilityState: 'visible', addEventListener: addL(docListeners), removeEventListener: rmL(docListeners) };
  const fakeWin = { addEventListener: addL(winListeners), removeEventListener: rmL(winListeners) };
  try {
    globalThis.document = fakeDoc;
    globalThis.window = fakeWin;
    const mod = { exports: {} };
    new Function('require', 'module', 'exports', outputText)((id) => {
      if (id in stubs) return stubs[id];
      throw new Error(`未提供 stub 的依赖：${id}`);
    }, mod, mod.exports);

    const qc = { getQueryData: () => undefined, invalidateQueries: () => Promise.resolve(), refetchQueries: () => Promise.resolve() };
    const stopWatch = mod.exports.watchPage(qc);

    // 1. 触发 beforeunload（例如用户取消离页确认框）绝不能锁死后续快照轮询
    fire(winListeners, 'beforeunload');
    const r1 = await mod.exports.fetchSnapshotMerged(qc, 'poll');
    assert.ok(r1 && Array.isArray(r1.topics));
    assert.equal(lastSignal?.aborted, false);

    // 2. pagehide 中止在途请求并暂时阻止后续拉取
    let release;
    holdPending = (res) => { release = res; };
    const inflight = mod.exports.fetchSnapshotMerged(qc, 'poll');
    assert.equal(typeof release, 'function');
    fire(winListeners, 'pagehide');
    await assert.rejects(inflight, { name: 'AbortError' });
    assert.equal(lastSignal?.aborted, true);
    await assert.rejects(mod.exports.fetchSnapshotMerged(qc, 'poll'), { name: 'AbortError' });

    // 3. 回前台（visibilitychange -> visible）自愈重置，轮询立即恢复
    fakeDoc.visibilityState = 'visible';
    fire(docListeners, 'visibilitychange');
    const r2 = await mod.exports.fetchSnapshotMerged(qc, 'poll');
    assert.ok(r2 && Array.isArray(r2.topics));
    assert.equal(lastSignal?.aborted, false);

    // 4. 再次 pagehide 后，页面交互（pointerdown）和 pageshow 同样可自愈
    fire(winListeners, 'pagehide');
    fire(docListeners, 'pointerdown');
    const r3 = await mod.exports.fetchSnapshotMerged(qc, 'poll');
    assert.ok(r3 && Array.isArray(r3.topics));

    fire(winListeners, 'pagehide');
    fire(winListeners, 'pageshow');
    const r4 = await mod.exports.fetchSnapshotMerged(qc, 'poll');
    assert.ok(r4 && Array.isArray(r4.topics));
    assert.ok(fetchCalls >= 5);
    stopWatch();
  } finally {
    if (prevDoc === undefined) delete globalThis.document;
    else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
  }
});
