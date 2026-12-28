// 专项置顶（project_pin / pinned_at）：排序置顶、豁免“更早的专项”、乐观更新与撤销、服务端参数校验与界面接入。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { OUTBOX_KINDS } from '../shared/api.interface.ts';
import { byProjectStart, isEarlierProject, isPinnedProject, metrics, projectGroups, withProjectPinIntents } from '../client/src/cv/projectData.ts';
import { pullPlan } from '../client/src/cv/opTrack.ts';
import { projectPinShape } from '../server/modules/workbench/workbench.v4.ts';

const DIR = path.dirname(fileURLToPath(import.meta.url));
const src = (rel) => fs.readFileSync(path.join(DIR, '..', rel), 'utf8');

const proj = (key, extra = {}) => ({
  key,
  title: `专项 ${key}`,
  goal: '',
  status: '在做',
  status_reason: '',
  lead_topic_key: `lead-${key}`,
  started_at: 1000,
  topic_keys: [],
  memory: [],
  library: [],
  updated_at: 1000,
  counts: { topics: 0, waiting: 0, running: 0 },
  ...extra,
});

test('过期优先于置顶和更早分组，恢复后回原组', () => {
  const pin = { p: proj('pin', { pinned_at: 100, expired: true }) };
  const quiet = { p: proj('quiet', { status: '做完', expired: true }) };
  const live = { p: proj('live') };
  const groups = () => projectGroups([quiet, live, pin], (x) => x.p.status === '做完');
  assert.deepEqual(groups(), { live: [live], old: [], expired: [pin, quiet] });
  delete pin.p.expired;
  delete quiet.p.expired;
  assert.deepEqual(groups(), { live: [pin, live], old: [quiet], expired: [] });
});

test('byProjectStart：置顶专项排在最前（先置顶的在前），未置顶按开专项时间新到旧排', () => {
  const list = [
    proj('new', { started_at: 5000 }),
    proj('pin2', { started_at: 1000, pinned_at: 300 }),
    proj('old', { started_at: 2000 }),
    proj('pin1', { started_at: 500, pinned_at: 100 }),
  ];
  const ordered = [...list].sort(byProjectStart).map((p) => p.key);
  assert.deepEqual(ordered, ['pin1', 'pin2', 'new', 'old']);
});

test('isEarlierProject：置顶专项永不自动归入“更早的专项”，即使多日无动静或已收起/做完', () => {
  const now = 1000 + 30 * 86400;
  const quietUnpinned = proj('p1', { updated_at: 1000 });
  assert.equal(isEarlierProject(quietUnpinned, [], new Set(), now), true);

  const quietPinned = proj('p2', { updated_at: 1000, pinned_at: 1500 });
  assert.equal(isPinnedProject(quietPinned), true);
  assert.equal(isEarlierProject(quietPinned, [], new Set(), now), false);
  assert.equal(isEarlierProject({ ...quietPinned, status: '收起' }, [], new Set(), now), false);
  assert.equal(isEarlierProject({ ...quietPinned, status: '做完' }, [], new Set(), now), false);
});

test('withProjectPinIntents：乐观置顶/取消置顶立即生效，超时后失效', () => {
  const base = [proj('p1'), proj('p2', { pinned_at: 120 })];
  const intents = new Map([
    ['p1', { pinned: true, at: 200, t: 10000 }],
    ['p2', { pinned: false, at: 210, t: 10000 }],
  ]);
  const applied = withProjectPinIntents(base, intents, 11000);
  assert.equal(applied[0].pinned_at, 200);
  assert.equal(applied[1].pinned_at, undefined);

  const expired = withProjectPinIntents(base, intents, 40000);
  assert.equal(expired[0].pinned_at, undefined);
  assert.equal(expired[1].pinned_at, 120);
});

test('服务端：project_pin 参数校验、OUTBOX_KINDS 注册且长度 <= 16，pullPlan 拉取快照', () => {
  assert.ok(OUTBOX_KINDS.includes('project_pin'));
  assert.ok('project_pin'.length <= 16);
  assert.deepEqual(projectPinShape({ pinned: true }, '', 'p1'), { pinned: true });
  assert.deepEqual(projectPinShape({ pinned: true, at: 123.5 }, '', 'p1'), { pinned: true, at: 123.5 });
  assert.deepEqual(projectPinShape({ pinned: false }, '', 'p1'), { pinned: false });
  assert.ok('error' in projectPinShape({ pinned: true }, 't1', 'p1'));
  assert.ok('error' in projectPinShape({ pinned: true }, '', ''));
  assert.ok('error' in projectPinShape({ pinned: 'yes' }, '', 'p1'));
  assert.ok('error' in projectPinShape({ pinned: true, at: -1 }, '', 'p1'));
  assert.ok('error' in projectPinShape({ pinned: true, extra: 1 }, '', 'p1'));
  assert.deepEqual(pullPlan({ kind: 'project_pin', project_key: 'p1', payload: { pinned: true } }), { all: [{ t: 'snapshot' }], follow: [] });
});

test('前端接入：侧栏、专项一览、专项详情与看板均接入专项置顶，且 Hook 无条件位于早退之前', () => {
  assert.match(src('client/src/cv/Shell.tsx'), /ProjectPinButton/u);
  assert.match(src('client/src/cv/ProjectsPage.tsx'), /isPinnedProject/u);
  assert.match(src('client/src/cv/ProjectsPage.tsx'), /ProjectPinButton/u);
  assert.match(src('client/src/cv/ProjectPage.tsx'), /ProjectPinButton/u);
  assert.match(src('client/src/cv/Board.tsx'), /withProjectPinIntents/u);
  for (const rel of ['client/src/cv/Board.tsx', 'client/src/cv/ProjectPage.tsx', 'client/src/cv/ProjectsPage.tsx']) {
    const code = src(rel);
    const hookIdx = code.indexOf('useProjectPinIntents()');
    const guardIdx = code.indexOf('if (!snap) return null;');
    assert.ok(hookIdx > 0 && guardIdx > 0 && hookIdx < guardIdx, `${rel}: useProjectPinIntents 必须在 if (!snap) return null 之前调用`);
  }
});

test('P1-3：projectData.metrics 排除打回（含在途/未确认）与非主人未确认记录，保留旧记录口径', () => {
  const p = proj('p1', { started_at: 1000 });
  const onlyBounce = {
    project_key: 'p1',
    turns: [],
    questions: [
      { token: 'b0', topic_key: 't1', state: 'held', asked_at: 1080, answered_at: null, closed_at: null, closed_by: 'lead_bounce_pending' },
      { token: 'b1', topic_key: 't1', state: 'answered', asked_at: 1100, answered_at: 1130, closed_at: 1130, closed_by: 'lead_bounce' },
      { token: 'b2', topic_key: 't1', state: 'answered', asked_at: 1200, answered_at: 1245, closed_at: 1245, closed_by: 'bounced' },
      { token: 'b3', topic_key: 't1', state: 'answered', asked_at: 1250, answered_at: 1280, closed_at: 1280, closed_by: 'lead_bounce_unconfirmed' },
    ],
  };
  const mOnly = metrics(onlyBounce, p, []);
  assert.equal(mOnly.avgWait, null);
  assert.equal(mOnly.questions, 0);

  const unconfirmedOnly = {
    project_key: 'p1',
    turns: [],
    questions: [
      { token: 'u1', topic_key: 't1', state: 'answered', asked_at: 1100, answered_at: 1130, closed_at: 1130, closed_by: 'lead_unconfirmed' },
      { token: 'u2', topic_key: 't1', state: 'answered', asked_at: 1200, answered_at: 1230, closed_at: 1230, closed_by: 'steward_unconfirmed' },
    ],
  };
  assert.equal(metrics(unconfirmedOnly, p, []).avgWait, null);

  const mixed = {
    project_key: 'p1',
    turns: [],
    questions: [
      { token: 'b0', topic_key: 't1', state: 'held', asked_at: 1080, answered_at: null, closed_at: null, closed_by: 'lead_bounce_pending' },
      { token: 'b1', topic_key: 't1', state: 'answered', asked_at: 1100, answered_at: 1130, closed_at: 1130, closed_by: 'lead_bounce' },
      { token: 'u1', topic_key: 't1', state: 'answered', asked_at: 1120, answered_at: 1150, closed_at: 1150, closed_by: 'lead_unconfirmed' },
      { token: 'l1', topic_key: 't1', state: 'answered', asked_at: 1150, answered_at: 1170, closed_at: 1170, closed_by: 'lead' },
      { token: 'o1', topic_key: 't1', state: 'answered', asked_at: 1200, answered_at: 1260, closed_at: 1260, closed_by: 'owner' },
      { token: 'f1', topic_key: 't1', state: 'answered', asked_at: 1300, answered_at: 1420, closed_at: 1420, closed_by: 'feedback' },
      { token: 'leg', topic_key: 't1', state: '', asked_at: 1400, answered_at: 1580, closed_at: null, closed_by: '' },
    ],
  };
  const mMix = metrics(mixed, p, []);
  assert.equal(mMix.avgWait, 120);
  assert.equal(mMix.questions, 5);
});
