// 数据约定 v77（covey docs/web.md）：话题活跃长命令展示、日志 stat 活跃度与 bg_stop 停掉操作。
// 跑：npm run test:bg
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as B from '../client/src/cv/bgWords.ts';
import * as O from '../client/src/cv/opWords.ts';
import * as T from '../client/src/cv/opTrack.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import { CONTRACT_VERSION, OUTBOX_KINDS } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const NOW = Date.parse('2026-12-06T15:30:00+08:00') / 1000;

test('数据约定升到 v77，发件箱认得 bg_stop', () => {
  assert.ok(CONTRACT_VERSION >= 77);
  assert.ok(OUTBOX_KINDS.includes('bg_stop'));
  assert.equal(O.opLine({ kind: 'bg_stop', payload: { bg_id: 'bg-3f9a2c' }, state: 'done', message: '已停掉' }), '已停掉');
  assert.equal(O.opLine({ kind: 'bg_stop', payload: { bg_id: 'bg-3f9a2c' }, state: 'new', message: '' }), '停掉长命令：已发出，等 Covey 处理…');
});

test('服务端整形 bgCommandsOf：外部 watch 与已结束条目一律不给 can_stop，异常数据丢弃', () => {
  const rows = S.bgCommandsOf([
    {
      id: 'bg-3f9a2c',
      kind: 'managed',
      label: 'eval-1',
      command: 'python3 run_eval.py',
      log_path: '/abs/runs/k/bg/bg-3f9a2c/out.log',
      log_activity: { exists: true, size_bytes: 128000, mtime: NOW - 120 },
      started_at: NOW - 600,
      state: 'running',
      can_stop: true,
    },
    {
      id: 'bg-7c01de',
      kind: 'watch',
      label: 'external',
      command: 'python3 train.py',
      log_path: '',
      log_activity: { exists: false },
      started_at: NOW - 1200,
      state: 'running',
      can_stop: true, // 即使上游错给 true，服务端整形也强制压成 false
    },
    {
      id: 'bg-91b4e0',
      kind: 'managed',
      label: 'done',
      command: 'make',
      log_path: '',
      log_activity: { exists: true, size_bytes: 10, mtime: NOW - 5 },
      started_at: NOW - 500,
      ended_at: NOW - 3,
      state: 'exited',
      rc: 0,
      can_stop: true, // 已结束不给停掉
    },
    { id: 'bad-id', kind: 'managed', started_at: NOW, state: 'running', can_stop: true },
  ]);
  assert.equal(rows?.length, 3);
  assert.equal(rows?.[0].can_stop, true);
  assert.equal(rows?.[1].can_stop, false);
  assert.equal(rows?.[2].can_stop, false);
  assert.equal(S.bgCommandsOf([]), undefined);
  assert.equal(S.bgCommandsOf('invalid'), undefined);
});

test('发件校验 bgStopShape：只要 topic_key 和合法 bg_id，拒绝多字段或带 project_key', () => {
  assert.deepEqual(C.bgStopShape({ bg_id: 'bg-3f9a2c' }, 'topic1', ''), { bg_id: 'bg-3f9a2c' });
  for (const [payload, topic, project] of [
    [{}, 'topic1', ''],
    [{ bg_id: 'not-valid' }, 'topic1', ''],
    [{ bg_id: 'bg-3f9a2c', extra: 1 }, 'topic1', ''],
    [{ bg_id: 'bg-3f9a2c' }, '', ''],
    [{ bg_id: 'bg-3f9a2c' }, 'topic1', 'proj1'],
  ]) {
    assert.ok('error' in C.bgStopShape(payload, topic, project), JSON.stringify([payload, topic, project]));
  }
});

test('前端权限判断与活跃度文案：外部 watch 不给按钮，日志大小与最后写入时间格式清晰', () => {
  const managed = {
    id: 'bg-3f9a2c', kind: 'managed', label: 'eval-1', command: 'python3 a.py',
    log_path: '/a/b/bg-3f9a2c/out.log', log_activity: { exists: true, size_bytes: 12 * 1024 * 1024, mtime: NOW - 18 * 60 },
    started_at: NOW - 23 * 60, state: 'running', can_stop: true,
  };
  const watch = { ...managed, id: 'bg-7c01de', kind: 'watch', can_stop: false };
  assert.equal(B.canStopBg(['say', 'bg_stop'], managed), true);
  assert.equal(B.canStopBg(['say'], managed), false);
  assert.equal(B.canStopBg(['bg_stop'], watch), false);
  assert.equal(B.canStopBg(['bg_stop'], { ...managed, state: 'exited' }), false);
  assert.equal(B.bgLogWords(managed.log_activity, NOW), '12.0 MB · 最后写入 18 分钟前');
  assert.equal(B.bgLogWords({ exists: false }, NOW), '日志文件不存在');
  assert.equal(B.shortLogPath('/mnt/x/runs/k/bg-3f9a2c/out.log'), '…/bg-3f9a2c/out.log');
  assert.equal(B.bgStatusWords(managed, NOW), '已跑 23 分钟');
  assert.equal(B.bgStatusWords(watch, NOW), '外部监视 · 已跑 23 分钟');

  const src = readFileSync(join(CV, 'BgCommandBits.tsx'), 'utf8');
  assert.match(src, /canStopBg\(ops, cmd\)/u);
  assert.match(src, /kind: 'bg_stop'.*payload: \{ bg_id: cmd\.id \}/u);
  assert.match(src, /外部进程/u);

  const exp = T.expectation({ op_id: 'op1', kind: 'bg_stop', topic_key: 't1', payload: { bg_id: 'bg-3f9a2c' } }, new Set());
  assert.ok(exp);
  assert.equal(exp({ turns: { topic: { bg_commands: [managed] } } }), false);
  assert.equal(exp({ turns: { topic: { bg_commands: [watch] } } }), true);
});
