// 专项置顶（project_pin / pinned_at）：排序置顶、服务端参数校验与 Plan A v2 界面接入。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { OUTBOX_KINDS } from '../shared/api.interface.ts';
import { byProjectStart, isPinnedProject } from '../client/src/cv/projectData.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';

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

test('byProjectStart：置顶专项排在最前（先置顶的在前），未置顶按开专项时间新到旧排', () => {
  const list = [
    proj('new', { started_at: 5000 }),
    proj('pin2', { started_at: 1000, pinned_at: 300 }),
    proj('old', { started_at: 2000 }),
    proj('pin1', { started_at: 500, pinned_at: 100 }),
  ];
  const ordered = [...list].sort(byProjectStart).map((p) => p.key);
  assert.deepEqual(ordered, ['pin1', 'pin2', 'new', 'old']);
  assert.equal(isPinnedProject(proj('p1')), false);
  assert.equal(isPinnedProject(proj('p2', { pinned_at: 1500 })), true);
});

test('服务端：project_pin 参数校验与 OUTBOX_KINDS 注册且长度 <= 16', () => {
  assert.ok(OUTBOX_KINDS.includes('project_pin'));
  assert.ok('project_pin'.length <= 16);
  assert.doesNotThrow(() => checkOutbox('project_pin', { pinned: true }, { op_id: 'o1', kind: 'project_pin', project_key: 'proj0001', payload: { pinned: true } }));
  assert.doesNotThrow(() => checkOutbox('project_pin', { pinned: false }, { op_id: 'o2', kind: 'project_pin', project_key: 'proj0001', payload: { pinned: false } }));
  assert.throws(() => checkOutbox('project_pin', { pinned: true }, { op_id: 'o3', kind: 'project_pin', topic_key: 't1', project_key: 'proj0001', payload: { pinned: true } }));
  assert.throws(() => checkOutbox('project_pin', { pinned: true }, { op_id: 'o4', kind: 'project_pin', payload: { pinned: true } }));
  assert.throws(() => checkOutbox('project_pin', { pinned: 'yes' }, { op_id: 'o5', kind: 'project_pin', project_key: 'proj0001', payload: { pinned: 'yes' } }));
});

test('前端接入：专项详情与专项一览均接入专项置顶与排序', () => {
  assert.match(src('client/src/cv/PinBits.tsx'), /export const ProjectPinButton/u);
  assert.match(src('client/src/cv/ProjectPage.tsx'), /ProjectPinButton/u);
  assert.match(src('client/src/cv/ProjectsPage.tsx'), /pinned_at/u);
});
