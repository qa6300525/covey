// 服务端快照怎么并进本页（data/snapshotMerge.ts mergeSnapshot）和已读意图怎么叠上去、撤回来（data/topicSeen.ts），
// 用 fast-check 随机造服务端的变化和送达先后：
// 1. 增量按顺序到：每一步并出来的和服务端那一刻一模一样（并不进去时取整份）；同一份送两遍和送一遍一样；
// 2. 整份、增量晚到或乱序：同一话题的版本不倒退，删掉的不因为晚到的旧版本冒回来（同一份响应里）；
// 3. 已读意图：新一轮、另一个任务的结果绝不被盖住；过期的不再盖；叠上去再撤回原样还原；没改就沿用同一个数组。
// 跑：npm run test:snapprops
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import { mergeSnapshot } from '../client/src/data/snapshotMerge.ts';
import { SEEN_INTENT_MS, makeSeenIntent, restoreSeenTopic, seenCovers, withSeenIntents } from '../client/src/data/topicSeen.ts';

const KEYS = ['k1', 'k2', 'k3', 'k4', 'k5'];
const topicOf = (key, s) => ({ key, kind: 'topic', title: `${key}@${s.ver}`, state: '空闲', ver: s.ver, updated_at: s.at });
const base = { synced_at: 's', butler_key: null, projects: [], questions: [] };

/** 服务端的一串变化：改一个话题（版本加一）、新建、删掉（留墓碑） */
const change = fc.record({ t: fc.constantFrom('edit', 'make', 'drop'), key: fc.constantFrom(...KEYS) });

/** 照变化走一遍，记下每一刻的话题和墓碑 */
function history(changes) {
  const live = new Map([['k1', { ver: 1, at: 1 }]]);
  const tombs = new Map();
  const states = [];
  let clock = 1;
  const snap = () => ({ live: new Map([...live].map(([k, v]) => [k, { ...v }])), tombs: new Map(tombs), at: clock });
  states.push(snap());
  for (const c of changes) {
    clock += 1;
    const cur = live.get(c.key);
    const ver = Math.max(cur?.ver ?? 0, tombs.get(c.key) ?? 0) + 1;
    if (c.t === 'drop') {
      if (!cur) continue;
      live.delete(c.key);
      tombs.set(c.key, ver);
    } else if (c.t === 'make' || cur) {
      live.set(c.key, { ver, at: clock });
      tombs.delete(c.key);
    } else continue;
    states.push(snap());
  }
  return states;
}

const ordered = (st) => [...st.live].sort((a, b) => b[1].at - a[1].at || a[0].localeCompare(b[0]));
const full = (st) => ({ ...base, cursor: `c${st.at}`, topics: ordered(st).map(([k, v]) => topicOf(k, v)) });
/** 从 from 那一刻到 to 那一刻的增量：变过的话题、现在所有话题的 key（按更新倒序；集合没变时只说没变）、这期间删掉的墓碑 */
function delta(from, to) {
  const topics = ordered(to).filter(([k, v]) => from.live.get(k)?.ver !== v.ver).map(([k, v]) => topicOf(k, v));
  const deleted = [...to.tombs].filter(([k, v]) => from.live.has(k) && (from.tombs.get(k) ?? 0) < v).map(([key, ver]) => ({ type: 'topic', key, ver }));
  const keys = ordered(to).map(([k]) => k);
  // K7：话题集合没变时服务端不带 keys，只说 keys_unchanged
  const same = keys.length === from.live.size && keys.every((k) => from.live.has(k));
  return { ...base, cursor: `c${to.at}`, partial: true, ...(same ? { keys_unchanged: true } : { keys }), topics, deleted };
}
const view = (snap) => snap.topics.map((t) => [t.key, t.ver]);

test('增量按顺序到：每一步并出来的话题、版本、先后和服务端那一刻一样；同一份送两遍和送一遍一样', () => {
  fc.assert(
    fc.property(fc.array(change, { maxLength: 30 }), (changes) => {
      const states = history(changes);
      let mine = mergeSnapshot(undefined, full(states[0]));
      for (let i = 1; i < states.length; i += 1) {
        const res = delta(states[i - 1], states[i]);
        const merged = mergeSnapshot(mine, res) ?? mergeSnapshot(mine, full(states[i]));
        assert.deepEqual(view(merged), view(full(states[i])), `第 ${i} 步`);
        const again = mergeSnapshot(merged, res);
        if (again) assert.deepEqual(view(again), view(merged), '同一份增量送两遍');
        mine = merged;
      }
    }),
    { numRuns: 400 },
  );
});

test('整份或增量晚到、乱序：已经在本页的话题版本不倒退；这份响应删掉的不留着', () => {
  fc.assert(
    fc.property(
      fc.array(change, { maxLength: 25 }),
      fc.array(fc.record({ i: fc.nat(), j: fc.nat(), whole: fc.boolean() }), { minLength: 1, maxLength: 25 }),
      (changes, deliveries) => {
        const states = history(changes);
        let mine = mergeSnapshot(undefined, full(states.at(-1)));
        for (const d of deliveries) {
          const to = states[d.j % states.length];
          const from = states[Math.min(d.i % states.length, d.j % states.length)];
          const res = d.whole ? full(to) : delta(from, to);
          const merged = mergeSnapshot(mine, res);
          if (!merged) continue;
          const had = new Map(mine.topics.map((t) => [t.key, t.ver]));
          for (const t of merged.topics) {
            if (had.has(t.key)) assert.ok(t.ver >= had.get(t.key), `${t.key} 版本 ${had.get(t.key)} → ${t.ver} 倒退了`);
          }
          for (const tomb of res.deleted ?? []) {
            const left = merged.topics.find((t) => t.key === tomb.key);
            assert.ok(!left || left.ver > tomb.ver, `${tomb.key} 删掉了（墓碑版本 ${tomb.ver}）还留着`);
          }
          mine = merged;
        }
      },
    ),
    { numRuns: 400 },
  );
});

/* ---------- 已读意图 ---------- */

const shown = fc.record({
  key: fc.constantFrom('a', 'b', 'c'),
  kind: fc.constantFrom('topic', 'lead', 'butler'),
  unseen: fc.boolean(),
  tone: fc.constantFrom('result', 'done', 'running'),
  round: fc.integer({ min: 0, max: 3 }),
  updated_at: fc.integer({ min: 0, max: 5 }),
  latest_job_id: fc.constantFrom('', 'j1', 'j2'),
});

test('已读意图：新一轮、另一个任务的结果绝不被盖住；过期的不再盖；没改就沿用同一个数组', () => {
  fc.assert(
    fc.property(fc.array(shown, { maxLength: 6 }), fc.array(shown, { maxLength: 3 }), fc.integer({ min: 0, max: 2 * SEEN_INTENT_MS }), (topics, from, age) => {
      const intents = new Map();
      for (const t of from) {
        const i = makeSeenIntent(t, 0);
        if (i) intents.set(t.key, i);
      }
      const out = withSeenIntents(topics, intents, age);
      if (out.every((t, n) => t === topics[n])) assert.equal(out, topics, '没改就是同一个数组');
      out.forEach((t, n) => {
        const was = topics[n];
        if (t === was) return;
        const i = intents.get(was.key);
        assert.ok(i && age < SEEN_INTENT_MS, '只有没过期的意图才盖');
        assert.ok(seenCovers(was, i), '只盖同一版结果');
        assert.ok(!(was.round > i.round), '新一轮绝不被盖住');
        assert.ok(!(i.latestId && was.latest_job_id && was.latest_job_id !== i.latestId), '另一个任务的结果绝不被盖住');
        assert.equal(t.unseen, false);
      });
    }),
    { numRuns: 1000 },
  );
});

test('已读意图叠上去再撤回（发 seen 失败或超时），话题原样还原', () => {
  fc.assert(
    fc.property(shown, fc.integer({ min: 0, max: SEEN_INTENT_MS - 1 }), (t, age) => {
      const i = makeSeenIntent(t, 0);
      fc.pre(i !== null && t.unseen);
      const [seen] = withSeenIntents([t], new Map([[t.key, i]]), age);
      assert.equal(seen.unseen, false);
      assert.deepEqual(restoreSeenTopic(seen, i), { ...t });
    }),
    { numRuns: 1000 },
  );
});
