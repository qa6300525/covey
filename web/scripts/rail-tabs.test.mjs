// 话题页右栏页签和页头主按钮的单测（U33，cv/railTabs.ts）。跑：npm run test:railtabs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as R from '../client/src/cv/railTabs.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const turn = (role, at, artifacts = [], delivery, jobId) => ({
  role,
  started_at: at - 5,
  ended_at: at,
  job_id: jobId ?? null,
  artifacts,
  ...(delivery ? { delivery } : {}),
});
const turns = [
  turn('owner', 10),
  turn('agent', 20, [{ name: 'plan.md', key: 'aaaaaaaaaaaaaaaaaaaaaaaa', size: 1200, link: 'https://x/1' }], undefined, '11'),
  turn('event', 25),
  turn('owner', 30),
  turn('agent', 40, [{ name: 'plan.md', key: 'bbbbbbbbbbbbbbbbbbbbbbbb', size: 2400, link: 'https://x/2' }, { name: 'shot.png', uploading: true }], { commit: 'a1b2c3d4e5f6', verified: '跑了单测' }, '22'),
  turn('agent', 50, [], { commit: 'f00dfeed1234', deployed: '本机第 3 代' }, '23'),
];

test('交付物：同名产物归成一个文件，每轮一版，新的在前；最近动过的文件排前，并透传 job_id 与 key', () => {
  const files = R.deliverables(turns);
  assert.deepEqual(files.map((f) => f.name), ['plan.md', 'shot.png']);
  const plan = files[0];
  assert.deepEqual(plan.versions.map((v) => v.round), [2, 1], '你说的话和事件行不算一轮');
  assert.equal(plan.versions[0].link, 'https://x/2');
  assert.equal(plan.versions[0].job_id, '22');
  assert.equal(plan.versions[0].key, 'bbbbbbbbbbbbbbbbbbbbbbbb');
  assert.equal(plan.versions[0].size, 2400);
  assert.equal(plan.versions[1].job_id, '11');
  assert.equal(plan.versions[1].key, 'aaaaaaaaaaaaaaaaaaaaaaaa');
  assert.equal(files[1].versions[0].uploading, true);
  assert.equal(files[1].versions[0].job_id, '22');
});

test('改动：只列写了提交、部署或自检的那几轮，新的在前，字和回答下的“改动”一行一样', () => {
  const rows = R.changes(turns);
  assert.deepEqual(rows.map((r) => r.round), [3, 2]);
  assert.deepEqual(rows[0].bits, ['提交 f00dfee', '已部署：本机第 3 代']);
  assert.deepEqual(rows[1].bits, ['提交 a1b2c3d', '已自检']);
  assert.deepEqual(R.changes([turn('agent', 1)]), []);
});

test('页签：进度、交付物、改动三个，数是交付物几个文件、改动几轮，0 不写；记住的页签认不出就回到进度', () => {
  assert.deepEqual(R.RAIL_TABS.map((t) => t.label), ['进度', '交付物', '改动']);
  assert.equal(R.tabCount('files', 2, 0), '2');
  assert.equal(R.tabCount('changes', 2, 0), '');
  assert.equal(R.tabCount('progress', 5, 5), '');
  assert.equal(R.readTab('files'), 'files');
  assert.equal(R.readTab('whatever'), 'progress');
  assert.equal(R.readTab(null), 'progress');
});

test('页头主按钮：等你是去回答、停住了是检查并继续，别的状态没有', () => {
  assert.deepEqual(R.headAction('waiting'), { label: '去回答', target: 'question' });
  assert.deepEqual(R.headAction('stopped'), { label: '检查并继续', target: 'recover' });
  for (const tone of ['running', 'result', 'done', 'cancelled', 'queued', 'idle']) assert.equal(R.headAction(tone), null, tone);
});

test('接线：右栏画页签和两个面板，页头放主按钮', () => {
  const rail = readFileSync(join(CV, 'TopicOverview.tsx'), 'utf8');
  assert.match(rail, /className="a-rtabs" role="tablist"/u);
  assert.match(rail, /<FilesPanel files=\{files\} topicKey=\{topicKey\} \/>/u);
  assert.match(rail, /<ChangesPanel rows=\{changed\} \/>/u);
  const head = readFileSync(join(CV, 'TopicPage.tsx'), 'utf8');
  assert.match(head, /const act: HeadAction \| null = headAction\(tn\);/u);
  assert.match(head, /className="btn pri sm a-hact"/u);
});
