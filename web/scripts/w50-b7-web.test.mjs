/** W50 B7 前端统一收口单测：覆盖 B1（stuck_look / silent-command 卡死）、B2（agy 中文重登）、B3（worker_health 数组）、B5（project_memory 只读水位）与 4.4 第 2 类补回项。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { progressNote } from '../client/src/cv/topicText.ts';
import { aboutOf, degradedWorkersOf, projectMemoryOf, workerHealthLine } from '../client/src/cv/about.ts';
import { canTriggerRevisitNow } from '../client/src/cv/laterWords.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { failureOf, stuckLookResultOf, subagentsOf } from '../server/modules/workbench/workbench.shapes.ts';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

test('B1：静音命令卡死（command 与 maybe_stuck 同时存在）仍判定 stuck=true，不吞掉卡死态', () => {
  const res = progressNote(
    {
      stage: '跑命令',
      command: 'pytest -q tests/test_slow.py',
      maybe_stuck: true,
      quiet_seconds: 360,
      stuck_reason: '命令 6 分钟无输出',
    },
    0,
  );
  assert.ok(res);
  assert.equal(res.stuck, true, '同时存在 command 与 maybe_stuck 时必须判定 stuck=true');
  assert.match(res.text, /可能卡住了/);
  assert.match(res.text, /命令/);

  const normal = progressNote({ stage: '跑命令', command: 'pytest -q', maybe_stuck: false }, 0);
  assert.ok(normal);
  assert.equal(normal.stuck, false);
});

test('B1：stuck_look 出队校验与回执解析支持单话题与全局两类形态', () => {
  assert.doesNotThrow(() =>
    checkOutbox('stuck_look', { job_id: 'j1' }, { op_id: 'op-look-1', kind: 'stuck_look', topic_key: 't1', payload: { job_id: 'j1' } }),
  );
  assert.doesNotThrow(() =>
    checkOutbox('stuck_look', {}, { op_id: 'op-look-all', kind: 'stuck_look', payload: {} }),
  );
  assert.throws(() =>
    checkOutbox('stuck_look', {}, { op_id: 'op-look-bad', kind: 'stuck_look', project_key: 'p1', payload: {} }),
  );

  const single = stuckLookResultOf({
    mode: 'topic',
    job_id: 'j1',
    status: 'running',
    verdict: '可能在等命令输出',
    quiet_seconds: 360,
    checked_at: 1700000000,
    processes: [{ name: 'pytest', state: 'S', depth: 1, busy: false }],
    steps: [{ at: 1699999640, did: '运行测试 pytest' }],
  });
  assert.ok(single && single.mode === 'topic');
  assert.equal(single.verdict, '可能在等命令输出');
  assert.equal(single.processes?.[0]?.name, 'pytest');

  const all = stuckLookResultOf({
    mode: 'overview',
    checked_at: 1700000000,
    stuck_after: 300,
    running_count: 2,
    maybe_stuck_count: 1,
    command_silent_count: 1,
    over_24h_count: 0,
    items: [{ job_id: 'j1', key: 't1', topic_id: 't1', status: 'running', phase: '跑命令', elapsed_seconds: 400, quiet_seconds: 360, last_activity_at: 1699999640, last_activity: 'pytest', maybe_stuck: true, runner_alive: true }],
  });
  assert.ok(all && all.mode === 'overview');
  assert.equal(all.maybe_stuck_count, 1);
  assert.equal(all.items.length, 1);

  assert.equal(stuckLookResultOf({ mode: 'other' }), undefined);
});

test('B2：failureOf 保留 labels.backup，且 Timeline/Board 具备 agy 中文重登引导', () => {
  const f = failureOf({
    kind: 'authentication_error',
    title: '登录过期了',
    detail: 'Antigravity 凭证失效，请运行 agy login 重新登录',
    actions: ['diagnose'],
    labels: { diagnose: '查看诊断', backup: '先换个模型' },
  });
  assert.ok(f);
  assert.equal(f.labels?.backup, '先换个模型');

  const timeline = read('../client/src/cv/Timeline.tsx');
  assert.match(timeline, /isAgyReloginFailure/);
  assert.match(timeline, /agy login/);
  assert.match(timeline, /\/settings\/quota/);

  const board = read('../client/src/cv/Board.tsx');
  assert.match(board, /重新登录/);
});

test('B3：degradedWorkersOf 正确解析后端数组（保留服务名而非下标）并过滤正常服务', () => {
  const list = degradedWorkersOf([
    { name: 'outbox', state: 'retrying', consecutive_failures: 3, total_failures: 5, backoff_seconds: 60, last_error: 'timeout' },
    { name: 'sync', state: 'ok', consecutive_failures: 0, total_failures: 0, backoff_seconds: 0, last_error: '' },
  ]);
  assert.equal(list.length, 1);
  assert.equal(list[0].name, 'outbox');
  assert.equal(list[0].state, 'retrying');
  assert.match(workerHealthLine(list[0]), /退避重试中.*连续失败 3 次.*退避 60 秒.*timeout/);

  // 兼容旧对象形态
  const legacy = degradedWorkersOf({ poller: { state: 'retrying', consecutive_failures: 2, backoff_seconds: 30 } });
  assert.equal(legacy.length, 1);
  assert.equal(legacy[0].name, 'poller');
});

test('B5：projectMemoryOf 与 aboutOf 解析只读记忆水位诊断，AboutTab 不含自动清理写操作', () => {
  const pm = projectMemoryOf({
    thresholds: { active_entries: 50, paused_days: 7 },
    scanned: 4,
    over_waterline: [{ project_id: 'p1', name: '巡检专项', state: 'active', active_entries: 62, limit: 50, bytes: 18432 }],
    needs_archive: [{ project_id: 'p2', name: '旧专项', state: 'done', active_entries: 15, bytes: 8192, idle_days: 20 }],
  });
  assert.ok(pm);
  assert.equal(pm.thresholds.active_entries, 50);
  assert.equal(pm.over_waterline[0].project_id, 'p1');
  assert.equal(pm.needs_archive[0].idle_days, 20);

  const about = aboutOf({
    about: {
      host: 'mac-mini',
      harnesses: [],
      down: [],
      groups: [],
      features: [],
      extensions: [],
      state_dir: '',
      project_memory: {
        thresholds: { active_entries: 50, paused_days: 7 },
        scanned: 2,
        over_waterline: [{ project_id: 'p1', name: '巡检专项', state: 'active', active_entries: 62, limit: 50, bytes: 18432 }],
        needs_archive: [],
      },
    },
  });
  assert.ok(about?.project_memory);
  assert.equal(about.project_memory.over_waterline.length, 1);

  const aboutTab = read('../client/src/cv/settings/AboutTab.tsx');
  assert.match(aboutTab, /about-project-memory/);
  assert.match(aboutTab, /about-worker-health/);
  assert.match(aboutTab, /RunningDiagSection/);
  assert.doesNotMatch(aboutTab, /memory_delete|memory_archive|sendOp\([^)]*memory/);
});

test('4.4 第 2 类补回项：T242 立即回看门控、@模型 subagentsOf、manifest launch_handler 与组件接线', () => {
  assert.equal(canTriggerRevisitNow(['revisit_now'], { at: 1700000000, set_at: 1699990000 }), true);
  assert.equal(canTriggerRevisitNow(['say', 'stop'], { at: 1700000000, set_at: 1699990000 }), false);
  assert.equal(canTriggerRevisitNow(['revisit_now'], { at: 1700000000, set_at: 1699990000, running: true }), false);
  assert.equal(canTriggerRevisitNow(['revisit_now'], undefined), false);

  const subs = subagentsOf([
    { thread_id: 's1', label: 'Codex', model: 'gpt-5', status: 'running', summary: '排查测试', steps: 3 },
  ]);
  assert.ok(subs && subs.length === 1);
  assert.equal(subs[0].label, 'Codex');
  assert.equal(subs[0].status, 'running');

  const manifest = JSON.parse(read('../client/public/manifest.webmanifest'));
  assert.equal(manifest.launch_handler?.client_mode, 'navigate-existing');

  const configBar = read('../client/src/cv/ConfigBar.tsx');
  assert.match(configBar, /usePeerSettings/);
  assert.match(configBar, /rawPeerWorkspace/);
  assert.match(configBar, /config-node-badge/);

  const projectsPage = read('../client/src/cv/ProjectsPage.tsx');
  assert.match(projectsPage, /useCanLaneProject/);
  assert.match(projectsPage, /ProjectPinButton/);
  assert.match(projectsPage, /ProjectLaneButton/);

  const configTab = read('../client/src/cv/settings/ConfigTab.tsx');
  assert.match(configTab, /CouncilDefaultsSection/);

  const stuckBanner = read('../client/src/cv/StuckBanner.tsx');
  assert.doesNotMatch(stuckBanner, /useEffect[\s\S]{0,160}kind:\s*'stop'/);
});
