import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  collectedAtWords,
  computeOrbSummary,
  moveQuotaOrder,
  normWindowLabel,
  quotaAccent,
  quotaStatusBadge,
  removedCatalogItems,
  resetCountdownWords,
  resolveQuotaCatalog,
  sortQuotaResources,
} from '../client/src/cv/quotaData.ts';

test('相对重置倒计时与到期提示和参考设计一致', () => {
  const now = Date.parse('2026-12-03T13:05:00+08:00');
  assert.equal(resetCountdownWords('2026-12-08T14:24:00+08:00', now), '5 天 1 小时后重置');
  assert.equal(resetCountdownWords('2026-12-03T15:39:00+08:00', now), '2 小时 34 分钟后重置');
  assert.equal(resetCountdownWords('2026-12-03T13:04:00+08:00', now), '已到重置时间，待刷新');
  assert.equal(resetCountdownWords(null, now), '');
});

test('排序默认优先 Antigravity / Claude / Codex / LLMBOX，支持手动拖拽换序', () => {
  const raw = [
    { id: 'llmbox', name: 'LLMBOX', status: 'ok', updatedAt: 1, stale: false, windows: [], balances: [] },
    { id: 'codex', name: 'Codex', status: 'ok', updatedAt: 1, stale: false, windows: [], balances: [] },
    { id: 'antigravity', name: 'Antigravity', status: 'ok', updatedAt: 1, stale: false, windows: [], balances: [] },
    { id: 'claude', name: 'Claude', status: 'ok', updatedAt: 1, stale: false, windows: [], balances: [] },
  ];
  assert.deepEqual(sortQuotaResources(raw, []).map((r) => r.id), ['antigravity', 'claude', 'codex', 'llmbox']);
  const moved = moveQuotaOrder(['antigravity', 'claude', 'codex', 'llmbox'], 'codex', 'antigravity');
  assert.deepEqual(moved, ['codex', 'antigravity', 'claude', 'llmbox']);
  assert.deepEqual(sortQuotaResources(raw, moved).map((r) => r.id), ['codex', 'antigravity', 'claude', 'llmbox']);
});

test('悬浮球摘要计算最低余量、告警色与采集时间文案', () => {
  const sample = [
    {
      id: 'antigravity',
      name: 'Antigravity',
      status: 'ok',
      updatedAt: 1796274300,
      stale: false,
      windows: [
        { id: 'w1', label: 'Gemini · 每周', remainingPct: 10.6, resetsAt: null },
        { id: 'w2', label: 'Gemini · 5 小时', remainingPct: 97.7, resetsAt: null },
      ],
      balances: [],
    },
    {
      id: 'llmbox',
      name: 'LLMBOX',
      status: 'ok',
      updatedAt: 1796274300,
      stale: false,
      windows: [{ id: 'd1', label: 'Daily Limits', remainingPct: 98.7, resetsAt: null }],
      balances: [],
    },
  ];
  const sum = computeOrbSummary(sample);
  assert.equal(sum.minPct, 11);
  assert.equal(sum.tone, 'low');
  assert.equal(sum.hasIssue, false);
  assert.match(sum.headline, /最低剩余 11%（Antigravity · Gemini · 每周）/u);
  assert.equal(normWindowLabel('Daily Limits'), '每日');
  assert.equal(quotaAccent('claude'), '#c96442');
  assert.deepEqual(quotaStatusBadge({ status: 'ok', stale: false }), { text: '已更新', warn: false });
  assert.match(collectedAtWords(1796274300, false, 1796274300 * 1000), /^采集于 \d{2}:\d{2}$/u);
});

test('管理目录补齐与已删监控项过滤', () => {
  const res = [{ id: 'codex', name: 'Codex', status: 'ok', updatedAt: 1, stale: false, windows: [], balances: [] }];
  const fallbackMap = resolveQuotaCatalog(res);
  assert.equal(fallbackMap.get('codex')?.fields[0]?.key, 'codexAuth');

  const serverCatalog = [
    { id: 'codex', defaultName: 'Codex', name: 'Codex 主号', removed: false, fields: [{ key: 'codexAuth', label: 'auth.json 路径', value: '~/.codex/auth.json' }] },
    { id: 'claude_share', defaultName: 'Claude Share', name: 'Claude Share', removed: true, fields: [] },
  ];
  const merged = resolveQuotaCatalog(res, serverCatalog);
  assert.equal(merged.get('codex')?.name, 'Codex 主号');
  assert.deepEqual(removedCatalogItems(serverCatalog).map((x) => x.id), ['claude_share']);
});
