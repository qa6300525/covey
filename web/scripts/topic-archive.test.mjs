// 历史话题归档（v60）：参数校验 topicArchiveShape、乐观更新 optimisticTopic、看板 asks 排除已归档话题、手机话题页已归档分组
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { topicArchiveShape } from '../server/modules/workbench/workbench.v4.ts';
import { applyOptimistic, optimisticTopic, pullPlan, undoOptimistic } from '../client/src/cv/opTrack.ts';
import { asks } from '../client/src/cv/projectData.ts';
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
