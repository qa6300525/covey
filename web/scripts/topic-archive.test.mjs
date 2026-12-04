// 历史话题归档（v60）：参数校验 topicArchiveShape、乐观更新 optimisticTopic、看板 asks 排除已归档话题、手机话题页已归档分组
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { topicArchiveShape } from '../server/modules/workbench/workbench.v4.ts';
import { applyOptimistic, optimisticTopic, pullPlan, undoOptimistic } from '../client/src/cv/opTrack.ts';
import { asks, isEarlierProject } from '../client/src/cv/projectData.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';

const topic = (key, n, extra = {}) => ({
  key,
  kind: 'topic',
  number: n,
  title: `话题${n}`,
  tone: 'done',
  state: '做完',
  unseen: false,
  latest: '',
  updated_at: 1000 + n,
  project_key: null,
  ...extra,
});

test('topicArchiveShape 校验单条归档、一键扫描与撤销批次', () => {
  assert.deepEqual(topicArchiveShape({ archived: true }, 't1', ''), { ok: true });
  assert.deepEqual(topicArchiveShape({ archived: false, why: '保留值班话题' }, 't1', ''), { ok: true });
  assert.deepEqual(topicArchiveShape({ scan: true }, '', ''), { ok: true });
  assert.deepEqual(topicArchiveShape({ undo_batch: 'a1b2c3d4e' }, '', ''), { ok: true });
  assert.ok('error' in topicArchiveShape({ archived: true }, '', ''));
  assert.ok('error' in topicArchiveShape({ scan: true }, 't1', ''));
  assert.ok('error' in topicArchiveShape({ undo_batch: 'bad' }, '', ''));
});

test('optimisticTopic 与 pullPlan：单条归档走快速通道并乐观更新，批量扫描拉取快照', () => {
  const t = topic('a', 1);
  const arch = optimisticTopic({ kind: 'topic_archive', payload: { archived: true } }, t, 900);
  assert.equal(arch.archived, true);
  assert.equal(arch.archived_at, 900);
  const unarch = optimisticTopic({ kind: 'topic_archive', payload: { archived: false } }, arch, 950);
  assert.equal('archived' in unarch, false);
  assert.equal('archived_at' in unarch, false);

  const snap = { topics: [t], projects: [], questions: [] };
  const got = applyOptimistic(snap, { kind: 'topic_archive', topic_key: 'a', payload: { archived: true } });
  assert.equal(got.snap.topics[0].archived, true);
  assert.equal(undoOptimistic(got.snap, got.mark).topics[0].archived, undefined);

  assert.deepEqual(pullPlan({ kind: 'topic_archive', topic_key: 'a', payload: { archived: true } }), { all: [], follow: [] });
  assert.deepEqual(pullPlan({ kind: 'topic_archive', payload: { scan: true } }), {
    all: [{ t: 'snapshot' }],
    follow: [],
  });
});

test('网页看板 asks 与手机话题列表：活跃列表排除已归档话题，全部视图底部展示已归档并优先显示要点', () => {
  const active = topic('k1', 1, { unseen: true, tone: 'result', state: '有结果' });
  const archived = topic('k2', 2, {
    archived: true,
    unseen: true,
    tone: 'stopped',
    state: '停住了',
    board: 'stopped',
    gist: { essence: '排查旧版本构建缓存冲突' },
  });
  const snap = { projects: [], questions: [], topics: [active, archived] };
  const a = asks(snap, 2000);
  assert.equal(a.stopped.length, 0, '已归档话题不计入网页看板停住了');

  const view = topicsView(snap, a, [], 'all', '', (t) => t.tone, (t) => t.state);
  assert.deepEqual(view.sections.map((s) => s.key), ['recent', 'archived']);
  assert.deepEqual(view.sections[0].rows.map((r) => r.key), ['k1']);
  assert.deepEqual(view.sections[1].rows.map((r) => r.key), ['k2']);
  assert.match(view.sections[1].rows[0].sub, /排查旧版本构建缓存冲突/);

  // 搜索时仍能搜到已归档话题
  const searched = topicsView(snap, a, [], 'all', '话题2', (t) => t.tone, (t) => t.state);
  assert.deepEqual(searched.sections[0].rows.map((r) => r.key), ['k2']);
});

test('已完成专项的唯一停住话题归档后，专项保持原分区、成员归属不变，目标话题不再计入待处理', () => {
  const now = 1_800_000_000;
  const p = { key: 'p1', status: '做完', updated_at: now - 1200 };
  const stopped = topic('t1', 1, { project_key: p.key, tone: 'stopped', board: 'stopped', updated_at: now - 1800 });
  const other = topic('t2', 2, { project_key: p.key });
  const snap = { topics: [stopped, other], projects: [p], questions: [] };
  const earlier = (s) => isEarlierProject(s.projects[0], s.topics, new Set(), now);
  assert.equal(earlier(snap), false);
  assert.equal(asks(snap, now).stopped.length, 1);

  const archived = applyOptimistic(snap, { kind: 'topic_archive', topic_key: stopped.key, payload: { archived: true } }).snap;
  assert.equal(earlier(archived), false, '归档不能把整个专项移入更早分区');
  assert.strictEqual(archived.projects, snap.projects);
  assert.strictEqual(archived.topics[1], other);
  assert.deepEqual(archived.topics.map((t) => t.project_key), ['p1', 'p1']);
  assert.deepEqual(archived.topics.filter((t) => !t.archived).map((t) => t.key), ['t2']);
  assert.equal(asks(archived, now).stopped.length, 0);

  const restored = applyOptimistic(archived, { kind: 'topic_archive', topic_key: stopped.key, payload: { archived: false } }).snap;
  assert.equal(earlier(restored), false);
  assert.deepEqual(restored.topics, snap.topics);
  assert.equal(asks(restored, now).stopped.length, 1);
});

test('归档唯一近期话题不改变专项分区；实际闲置、结项和护栏停止仍按原规则分区', () => {
  const now = 1_800_000_000;
  const p = { key: 'p1', status: '在做', updated_at: now - 4 * 86400 };
  const recent = topic('t1', 1, { project_key: p.key, updated_at: now - 60 });
  const snap = { topics: [recent], projects: [p], questions: [] };
  assert.equal(isEarlierProject(p, snap.topics, new Set(), now), false);
  const archived = applyOptimistic(snap, { kind: 'topic_archive', topic_key: recent.key, payload: { archived: true } }).snap;
  assert.equal(isEarlierProject(p, archived.topics, new Set(), now), false);
  assert.equal(isEarlierProject(p, archived.topics, new Set(), now + 4 * 86400), true);
  assert.equal(isEarlierProject({ ...p, status: '做完' }, archived.topics, new Set(), now), true);
  assert.equal(isEarlierProject({ ...p, status: '停住', status_reason: 'token 用完了' }, archived.topics, new Set(), now + 4 * 86400), false);
});
