import assert from 'node:assert/strict';
import { test } from 'node:test';
import { difference, matchesAttempt, progressLayout } from '../client/src/cv/progressGraph.ts';
import { isProgressNode, isProgressSummary } from '../shared/projectProgress.ts';

const metric = { name: '命中率', value: 65.85, unit: '%', basis: '同批样本' };
const fact = {
  id: 'p1.1', topic_key: 'a'.repeat(64), job_id: '1', title: '复算', group: '分批', at: 100,
  choice: '待复核', result: '未通过', evidence: '复算报告', metrics: [metric], outcome: 'done',
  history: [], history_count: 0, parents: [], corrects: '',
};
const link = (id) => ({ id, kind: '演进', part: '分批' });
test('兼容未开启、旧快照、残缺数据和低质量指标', () => {
  const summary = { current: null, focus: { ...fact, sources: [] }, gap: '', gap_topic: '', total: 1, revision: '1'.repeat(16), next: '' };
  assert.equal(isProgressSummary(summary), true);
  for (const v of [null, undefined, {}, { ...summary, current: { title: '空' } }]) assert.equal(isProgressSummary(v), false);
  assert.equal(isProgressNode(fact), true);
  for (const v of [{ metrics: [{ ...metric, value: NaN }] }, { metrics: [{ ...metric, basis: '' }] },
    { parents: [{}] }, { title: {} }, { job_id: '3' }, { history: [null] }]) {
    assert.equal(isProgressNode({ ...fact, ...v }), false);
  }
});
test('指标同时检查名称、单位和条件，百分比相减是百分点', () => {
  assert.equal(difference(metric, { ...metric, value: 64.75 }), '+1.1 个百分点');
  for (const change of [{ unit: '次' }, { name: '召回' }, { basis: '另一批样本' }]) {
    assert.equal(difference(metric, { ...metric, ...change }), '口径不同');
  }
});
test('搜索覆盖话题号、任务号、路线和证据', () => {
  for (const q of ['t42', '#1', '分批', '复算报告']) assert.equal(matchesAttempt(fact, q, 42), true);
  assert.equal(matchesAttempt(fact, 't33', 42), false);
});
test('分叉合流及大图布局不重叠，无来源的尝试不补连线', () => {
  const nodes = Array.from({ length: 240 }, (_, i) => ({
    ...fact, id: `p${i + 1}.1`, job_id: String(i + 1),
    parents: i < 2 ? [] : [link(`p${i}.1`), link(`p${i - 1}.1`)],
  }));
  const layout = progressLayout(nodes);
  assert.equal(layout.edges.length, 476);
  assert.equal(new Set([...layout.positions.values()].map((p) => `${p.x},${p.y}`)).size, 240);
  assert.deepEqual(progressLayout([...nodes].reverse()).positions, layout.positions);
  for (const edge of layout.edges) {
    assert.ok(layout.positions.get(edge.id).x < layout.positions.get(edge.to).x);
    assert.doesNotMatch(edge.path, /NaN|undefined/);
  }
  assert.equal(progressLayout([nodes[2]]).edges.length, 0);
});
