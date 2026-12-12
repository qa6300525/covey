// 管家与负责人备用前端行为与冷却剩余恢复时间单测（不依赖网络与线上登录态）。
// 跑：npm run test:scheduler-backup
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as SB from '../client/src/cv/schedulerBackup.ts';
import * as Q from '../client/src/cv/quota.ts';
import * as QS from '../client/src/cv/quotaSelectors.ts';
import * as SS from '../client/src/cv/settingsSearch.ts';
import * as K from '../client/src/cv/opTrack.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const read = (rel) => readFileSync(join(CV, rel), 'utf8');
const NOW = Date.parse('2026-12-08T10:00:00+08:00') / 1000;

test('管家与负责人备用状态解析与倒计时文案：未切备返回 null，切备态实时算剩余冷却分钟，过期提示可切回', () => {
  assert.equal(SB.backupStatusOf(null), null);
  assert.equal(SB.backupStatusOf({ config: { error: 'read failed' } }), null);
  assert.equal(SB.backupStatusOf({ config: { backup: { title: '管家与负责人备用', rows: [] } } }), null);

  const activeStatus = {
    active: true,
    at: NOW - 60,
    reason_code: 'quota_exhausted',
    reason_detail: '额度用完了',
    primary: { harness: 'claude', model: 'claude-opus-4-6', effort: 'high' },
    backup: { harness: 'codex', model: 'gpt-5.4', effort: 'high' },
    primary_label: 'Claude Code · claude-opus-4-6 · high',
    backup_label: 'Codex · gpt-5.4 · high',
    reset_at: NOW + 28 * 60,
    remaining: '约 28 分钟',
    reset_clock: '10:28',
    cooldown: '预计 10:28 恢复（还剩约 28 分钟）',
    triggered_role: 'butler',
    restore_kind: 'bridge_main_backup_restore',
  };
  assert.equal(SB.backupStatusOf({ config: { backup: { title: '管家与负责人备用', rows: [], status: activeStatus } } }), activeStatus);

  const live = SB.formatBackupSummary(activeStatus, NOW);
  assert.match(live.headline, /已切管家与负责人备用/u);
  assert.match(live.meta, /10:28 恢复（剩约 28 分钟）/u);

  const expired = SB.formatBackupSummary(activeStatus, NOW + 40 * 60);
  assert.match(expired.meta, /冷却窗口已到，可切回原主模型/u);

  assert.deepEqual(SB.backupRestorePayload(activeStatus), {
    what: 'row',
    kind: 'bridge_main_backup_restore',
    option: 'restore',
  });
});

test('一键切回原主模型刷新计划同时拉取 settings 与 snapshot，普通设置行仍只拉 settings', () => {
  const restorePlan = K.pullPlan({ kind: 'settings', payload: { what: 'row', kind: 'bridge_main_backup_restore', option: 'restore' } });
  assert.deepEqual(restorePlan.all.map(K.pullId), ['settings', 'snapshot']);

  const regularPlan = K.pullPlan({ kind: 'settings', payload: { what: 'row', kind: 'bridge_main_backup_harness', option: 'codex' } });
  assert.deepEqual(regularPlan.all.map(K.pullId), ['settings']);
});

test('设置页搜索覆盖管家与负责人备用（兼容旧名）与 b_ 前缀模型行', () => {
  const data = {
    config: {
      summary: '',
      topic: { title: '新话题', rows: [] },
      main: { title: '管家和负责人', on: true, rows: [] },
      backup: {
        title: '管家与负责人备用',
        note: '仅管家和专项负责人限流时自动切用',
        rows: [
          { key: 'b_harness', kind: 'bridge_main_backup_harness', label: 'Harness', current: 'codex', text: 'Codex', editable: true, options: [] },
          { key: 'b_model', kind: 'bridge_main_backup_model', label: '模型', current: 'gpt-5.4', text: 'gpt-5.4', editable: true, options: [] },
        ],
      },
      more: [],
      more_note: '',
      locked: '',
    },
  };
  const tabs = [{ key: 'config', label: '模型' }];
  const groups = SS.searchGroups(data, tabs);
  for (const q of ['备用', '管家与负责人备用', '备用调度模型']) {
    const hit = SS.filterGroups(groups, q);
    assert.equal(hit.length, 1);
    assert.equal(hit[0].id, 'config:backup');
    assert.equal(hit[0].title, '管家与负责人备用');
    assert.equal(hit[0].look, 'backup');
    assert.equal(hit[0].items.length, 2);
  }
});

test('额度冷却剩余恢复时间与多子池悬停诊断：不破坏既有绝对时刻口径并补全 3p 子池', () => {
  assert.equal(Q.leftWords(NOW - 10, NOW), '');
  assert.equal(Q.leftWords(NOW + 25, NOW), '剩不到 1 分钟');
  assert.equal(Q.leftWords(NOW + 18 * 60, NOW), '剩约 18 分钟');
  assert.equal(Q.leftWords(NOW + 2 * 3600 + 15 * 60, NOW), '剩约 2 小时 15 分');

  const src = {
    id: 'agy',
    kind: 'agy',
    title: 'Antigravity',
    collected_at: NOW - 30,
    ttl: 600,
    stale_after: 600,
    read_at: NOW - 30,
    failing: false,
    usable: 1,
    total: 1,
    next_available_at: null,
    low: false,
    dry: false,
    expand: true,
    relogin: [],
    accounts: [
      {
        name: '主号',
        state: 'ok',
        available_at: null,
        pools: [
          { key: 'gemini', label: 'Gemini', active: true, state: 'ok', available_at: null, windows: [{ kind: '5h', label: '5 小时', left: 0.8, resets_at: NOW + 7200 }] },
          { key: '3p', label: '3P', active: false, state: 'cooling', available_at: NOW + 1800, windows: [{ kind: '5h', label: '5 小时', left: 0, resets_at: NOW + 1800 }] },
        ],
      },
    ],
  };

  // Multi-subpool usableTitle & sourceInlineHints surface cooling 3p subpool even when pools[0] (gemini) is healthy.
  assert.match(Q.usableTitle(src), /主号 · 3P：冷却中/u);
  const hints = Q.sourceInlineHints(src, ['5h'], NOW, false);
  assert.match(hints.warnTitle, /主号 · 3P/u);

  // Cooling cell preserves absolute recovery clock in `at` and provides remaining duration in `left` and `title`.
  const cell = Q.cellOf(src, src.accounts[0].pools[1], '5h', NOW, src.accounts[0]);
  assert.equal(cell.kind, 'out');
  assert.equal(cell.at, '12月8日 10:30 恢复');
  assert.equal(cell.left, '剩约 30 分钟');
  assert.match(cell.title, /剩约 30 分钟/u);

  // Board rail quota rows preserve exact base note and surface remaining cooldown via `left` and row display.
  const rows = QS.selectBoardQuotaRows(src, NOW);
  const row3p = rows.find((r) => r.pool === '3P');
  assert.ok(row3p);
  assert.equal(row3p.tone, 'off');
  assert.match(row3p.note, /12月8日 10:30 恢复/u);
  assert.equal(row3p.left, '剩约 30 分钟');
  const display = QS.selectQuotaRowDisplay(row3p);
  assert.match(display.rightText, /剩约 30 分钟/u);
  assert.match(display.tip, /剩约 30 分钟/u);
});

test('大厅、专项页与设置页接线：仅在管家和负责人挂顶部切备条，样式全进 @layer 且无裸十六进制色值', () => {
  assert.match(read('ButlerPage.tsx'), /<SchedulerBackupBar role="butler" \/>/u);
  assert.match(read('ProjectPage.tsx'), /<SchedulerBackupBar role="lead" \/>/u);
  assert.match(read('settings/ConfigTab.tsx'), /<BackupActiveBanner /u);
  const css = read('scheduler-backup.css');
  assert.match(css, /@layer ui/u);
  assert.match(css, /@layer phone/u);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(css), false, '不允许裸 hex 色值');
});
