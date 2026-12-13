// W50 v3 · B5：专项记忆水位（settings.project_memory_health）前端展示测试。跑：npm run test:b5-memory-health
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as PMH from '../client/src/cv/projectMemoryHealth.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('B5：空数据或未扫描专项时静默不画，兼容旧后端', () => {
  assert.equal(PMH.summarizeProjectMemoryHealth(null), null);
  assert.equal(PMH.summarizeProjectMemoryHealth(undefined), null);
  assert.equal(PMH.summarizeProjectMemoryHealth({
    scanned: 0,
    over_waterline_count: 0,
    needs_archive_count: 0,
    flagged_count: 0,
    over_waterline: [],
    needs_archive: [],
  }), null);
});

test('B5：正常态展示绿点摘要与阈值说明，无异常条目', () => {
  const view = PMH.summarizeProjectMemoryHealth({
    thresholds: { active_entries: 50, paused_days: 7 },
    scanned: 6,
    over_waterline_count: 0,
    needs_archive_count: 0,
    flagged_count: 0,
    over_waterline: [],
    needs_archive: [],
  });
  assert.ok(view);
  assert.equal(view.tone, 'ok');
  assert.equal(view.headline, '专项记忆水位正常');
  assert.match(view.summary, /已查 6 个专项/);
  assert.match(view.summary, /50 条水位线以内/);
  assert.match(view.thresholdNote, /只读诊断/);
  assert.deepEqual(view.overRows, []);
  assert.deepEqual(view.archiveRows, []);
});

test('B5：超水位与待归档告警准确映射条数、体积、原因与专项跳转链接', () => {
  const view = PMH.summarizeProjectMemoryHealth({
    thresholds: { active_entries: 50, paused_days: 7 },
    scanned: 4,
    over_waterline_count: 1,
    needs_archive_count: 2,
    flagged_count: 3,
    over_waterline: [
      {
        project_id: 'p00008',
        name: 'Covey 使用状态巡检与优化',
        state: 'active',
        active_entries: 63,
        limit: 50,
        bytes: 48 * 1024,
        updated_at: 1_800_000_000,
        idle_days: 0.2,
      },
    ],
    needs_archive: [
      {
        project_id: 'p00021',
        name: '结项待归档',
        state: 'done',
        reason: 'done',
        active_entries: 12,
        bytes: 950,
        updated_at: 1_799_700_000,
        idle_days: 3.5,
      },
      {
        project_id: 'p00022',
        name: '长停未归档',
        state: 'paused',
        reason: 'long_paused',
        active_entries: 8,
        bytes: 1_572_864,
        updated_at: 1_799_000_000,
        idle_days: 11.4,
      },
    ],
  });
  assert.ok(view);
  assert.equal(view.tone, 'warn');
  assert.equal(view.headline, '专项记忆水位提醒（3 项）');
  assert.equal(view.summary, '已查 4 个专项 · 超水位 1 个 · 待归档 2 个');
  assert.equal(view.overRows.length, 1);
  assert.equal(view.overRows[0].href, '/projects/p00008');
  assert.equal(view.overRows[0].badge, '超水位');
  assert.equal(view.overRows[0].detail, '63 / 50 条 · 48.0 KB');
  assert.equal(view.archiveRows.length, 2);
  assert.equal(view.archiveRows[0].detail, '已结束未归档 · 12 条 · 950 B');
  assert.equal(view.archiveRows[1].detail, '已暂停 11.4 天未归档 · 8 条 · 1.50 MB');
});

test('B5：类型定义与设置页/专项页接线完整，且仅作只读展示', () => {
  assert.match(readWeb('shared/api.interface.ts'), /project_memory_health\?: SettingsProjectMemoryHealth;/u);
  assert.match(readWeb('client/src/cv/Settings.tsx'), /<ProjectMemoryHealthCard health=\{snap\?\.data\.project_memory_health\} showWhenOk \/>/u);
  assert.match(readWeb('client/src/cv/ProjectsPage.tsx'), /<ProjectMemoryHealthCard health=\{memoryHealth\} showWhenOk=\{false\}/u);
  const cardSrc = readWeb('client/src/cv/ProjectMemoryHealthCard.tsx');
  assert.doesNotMatch(cardSrc, /postOutbox|useOutboxOp|kind:\s*['"](stop|forget|memory_)/u);
});
