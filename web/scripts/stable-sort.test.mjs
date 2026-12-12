// 运行中话题与活跃专项稳定排序回归单测：
// 模拟 6 个并行运行话题（含在做、排队、可能卡住及缺失 running.started_at）+ 3 个活跃专项持续刷新工具步骤与心跳 updated_at，
// 验证桌面侧栏、手机消息大厅、双端看板、专项列表、群聊、话题列表与 ⌘K 搜索排位纹丝不动；
// 模拟其中一条话题跑完出结果、进入等你或停住，或新开/置顶变化时，验证自然上浮。
// 跑：npm run test:stable-sort
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildMobileLobby } from '../client/src/cv/mobileLobby.ts';
import { sortSideTopics, topicActivityAt } from '../client/src/cv/sidePrefs.ts';
import {
  compareRunningTopics,
  compareTopicsByViewStatus,
  selectProjectSteadyAt,
  selectRunningTopics,
  selectTopicActivityAt,
  selectTopicSteadyAt,
} from '../client/src/cv/topicSelectors.ts';
import { statusGroups } from '../client/src/cv/statusGroups.ts';
import { sideGroups } from '../client/src/cv/groups.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';
import { getSearchIndex } from '../client/src/cv/searchIndex.ts';
import { steadyAt } from '../client/src/cv/lib.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const NOW = 1_760_000_000;

function mkTopic(key, number, tone, updated_at, extra = {}) {
  const state = tone === 'waiting'
    ? '等你'
    : tone === 'stopped'
      ? '停住了'
      : tone === 'stuck'
        ? '可能卡住'
        : tone === 'running' || tone === 'queued'
          ? '在做'
          : tone === 'result' || tone === 'done'
            ? '做完'
            : tone === 'cancelled'
              ? '已停止'
              : '空闲';
  return {
    key,
    kind: 'topic',
    number,
    title: `话题-${key}`,
    project_key: null,
    state,
    tone,
    unseen: tone === 'result',
    updated_at,
    started_at: 'started_at' in extra ? extra.started_at : (NOW - 7200),
    harness: 'claude',
    model: 'opus',
    latest: '',
    latest_role: 'agent',
    round: 2,
    context: null,
    running: null,
    ...extra,
  };
}

function mkProject(key, title, started_at, updated_at, extra = {}) {
  return {
    key,
    title,
    goal: `${title}目标`,
    status: '在做',
    status_reason: '',
    lead_topic_key: `lead-${key}`,
    started_at,
    updated_at,
    topic_keys: [],
    memory: [],
    library: [],
    counts: { topics: 0, waiting: 0, running: 1 },
    avatar: 'fox',
    ...extra,
  };
}

function buildConcurrentSnap(tick = 0) {
  // 模拟每次工具步骤心跳：不同话题、负责人与专项记录交替刷出最新的 updated_at
  const bump = (offset) => NOW - 100 + tick * 7 + offset;
  const projects = [
    mkProject('p-alpha', 'Alpha专项', NOW - 3000, bump(tick % 3 === 0 ? 90 : 10)),
    mkProject('p-beta', 'Beta专项', NOW - 2000, bump(tick % 3 === 1 ? 95 : 15)),
    mkProject('p-gamma', 'Gamma专项', NOW - 1000, bump(tick % 3 === 2 ? 99 : 5)),
  ];
  const leads = [
    mkTopic('lead-p-alpha', null, 'running', bump(tick % 3 === 0 ? 105 : 20), {
      kind: 'lead',
      project_key: 'p-alpha',
      running: { step_label: `alpha-step-${tick}`, step_kind: 'read', plan_done: tick % 5, plan_total: 5, started_at: NOW - 800 },
    }),
    mkTopic('lead-p-beta', null, 'queued', bump(tick % 3 === 1 ? 110 : 25), {
      kind: 'lead',
      project_key: 'p-beta',
      running: null,
    }),
    mkTopic('lead-p-gamma', null, 'running', bump(tick % 3 === 2 ? 115 : 12), {
      kind: 'lead',
      project_key: 'p-gamma',
      running: { step_label: `gamma-step-${tick}`, step_kind: 'command', plan_done: tick % 4, plan_total: 4, started_at: NOW - 600 },
    }),
  ];

  // 6 个并行运行话题（覆盖在做带 started_at、在做缺 started_at、排队带/缺 queued_jobs、可能卡住）
  const topics = [
    mkTopic('t1', 1501, 'running', bump(tick % 6 === 0 ? 200 : 10), {
      project_key: 'p-alpha',
      running: { step_label: `run-1-${tick}`, step_kind: 'read', plan_done: 1 + (tick % 3), plan_total: 6, started_at: NOW - 600 },
    }),
    mkTopic('t2', 1502, 'running', bump(tick % 6 === 1 ? 210 : 12), {
      project_key: 'p-alpha',
      running: { step_label: `run-2-${tick}`, step_kind: 'edit', plan_done: 2 + (tick % 3), plan_total: 6, started_at: NOW - 400 },
    }),
    mkTopic('t3', 1503, 'running', bump(tick % 6 === 2 ? 220 : 14), {
      project_key: 'p-beta',
      running: null,
      started_at: NOW - 3500,
    }),
    mkTopic('t4', 1504, 'queued', bump(tick % 6 === 3 ? 230 : 16), {
      project_key: 'p-beta',
      running: null,
      queued_jobs: [{ job_id: 'j4', message_id: 'm4', text: '排队任务', created_at: NOW - 500 }],
    }),
    mkTopic('t5', 1505, 'queued', bump(tick % 6 === 4 ? 240 : 18), {
      project_key: 'p-gamma',
      running: null,
      started_at: null,
    }),
    mkTopic('t6', 1506, 'stuck', bump(tick % 6 === 5 ? 250 : 20), {
      project_key: 'p-gamma',
      board: 'stuck',
      running: null,
      progress: { maybe_stuck: true, last_activity_at: NOW - 1800, phase: `等待-${tick}` },
    }),
    // 各专项已完结基线话题：p-beta (NOW - 1200) > p-alpha (NOW - 1500)
    mkTopic('t-done-alpha', 1401, 'done', NOW - 1500, { project_key: 'p-alpha' }),
    mkTopic('t-done-beta', 1402, 'done', NOW - 1200, { project_key: 'p-beta' }),
    mkTopic('t-done-gamma', 1403, 'done', NOW - 900, { project_key: 'p-gamma' }),
    // 群聊里 2 条并发运行话题
    mkTopic('g-run-1', 1511, 'running', bump(tick % 2 === 0 ? 300 : 30), {
      chat: { key: 'c-team', space: 'team', name: '开发群' },
      running: { step_label: `g1-${tick}`, step_kind: 'read', plan_done: 1, plan_total: 3, started_at: NOW - 700 },
    }),
    mkTopic('g-run-2', 1512, 'queued', bump(tick % 2 === 1 ? 310 : 35), {
      chat: { key: 'c-team', space: 'team', name: '开发群' },
      running: null,
    }),
  ];

  const butler = mkTopic('butler-main', null, 'idle', NOW - 5000, { kind: 'butler', title: '管家' });
  return {
    synced_at: new Date((NOW + tick * 3) * 1000).toISOString(),
    butler_key: 'butler-main',
    projects,
    topics: [butler, ...leads, ...topics],
    questions: [],
  };
}

test('手机消息大厅：6 个并行运行话题与 3 个活跃专项持续心跳刷新时排位纹丝不动，跑完、等你、新开与置顶自然变序', () => {
  const baseline = buildMobileLobby(buildConcurrentSnap(0), NOW, true, 'all');
  const baseProjKeys = baseline.feed.filter((x) => x.kind === 'project').map((x) => x.key);
  const baseTopicKeys = baseline.feed.filter((x) => x.kind === 'topic').map((x) => x.key);
  // 初始基线：p-gamma 因有 stuck 话题排在最急，p-beta (NOW - 1200) 排在 p-alpha (NOW - 1500) 前
  assert.deepEqual(baseProjKeys, ['project:p-gamma', 'project:p-beta', 'project:p-alpha']);

  for (let tick = 1; tick <= 8; tick += 1) {
    const view = buildMobileLobby(buildConcurrentSnap(tick), NOW + tick * 3, true, 'all');
    assert.deepEqual(
      view.feed.filter((x) => x.kind === 'project').map((x) => x.key),
      baseProjKeys,
      `tick=${tick} 活跃专项顺序不得随心跳跳位`,
    );
    assert.deepEqual(
      view.feed.filter((x) => x.kind === 'topic').map((x) => x.key),
      baseTopicKeys,
      `tick=${tick} 运行中普通话题顺序不得随心跳跳位`,
    );
  }

  // t1 真正跑完出结果：同为 running 档的 p-alpha 立刻超越 p-beta 上浮（卡住的 p-gamma 仍居更紧急档）
  const finishedSnap = buildConcurrentSnap(9);
  const t1 = finishedSnap.topics.find((t) => t.key === 't1');
  t1.tone = 'result';
  t1.state = '做完';
  t1.unseen = true;
  t1.running = null;
  t1.updated_at = NOW + 500;
  const afterFinish = buildMobileLobby(finishedSnap, NOW + 505, true, 'all');
  assert.deepEqual(
    afterFinish.feed.filter((x) => x.kind === 'project').map((x) => x.key),
    ['project:p-gamma', 'project:p-alpha', 'project:p-beta'],
    '子话题跑完后所属专项应在同档自然上浮',
  );

  // t2 进入等你：所属专项立刻跃升到最紧急首位，t2 自身也排到普通话题首位
  const waitSnap = buildConcurrentSnap(10);
  const t2 = waitSnap.topics.find((t) => t.key === 't2');
  t2.tone = 'waiting';
  t2.state = '等你';
  t2.running = null;
  t2.updated_at = NOW + 600;
  waitSnap.questions = [{ token: 'q-t2', topic_key: 't2', state: 'open', asked_at: NOW + 600, questions: [{ id: 'a', question: '确认？', options: [] }] }];
  const afterWait = buildMobileLobby(waitSnap, NOW + 605, true, 'all');
  assert.equal(afterWait.feed.filter((x) => x.kind === 'project')[0]?.key, 'project:p-alpha');
  assert.equal(afterWait.feed.filter((x) => x.kind === 'topic')[0]?.key, 'topic:t2');

  // 新开专项 p-delta 与置顶话题 t2：均立即自然响应
  const newSnap = buildConcurrentSnap(11);
  newSnap.projects.push(mkProject('p-delta', 'Delta新专项', NOW + 700, NOW + 700));
  newSnap.topics.push(
    mkTopic('lead-p-delta', null, 'running', NOW + 705, {
      kind: 'lead',
      project_key: 'p-delta',
      running: { step_label: '启动', step_kind: 'read', plan_done: 0, plan_total: 2, started_at: NOW + 701 },
    }),
  );
  newSnap.topics.find((t) => t.key === 't2').pinned_at = NOW + 710;
  const afterNewAndPin = buildMobileLobby(newSnap, NOW + 715, true, 'all');
  assert.deepEqual(afterNewAndPin.pinned.map((x) => x.key), ['t2']);
  assert.ok(!afterNewAndPin.feed.some((x) => x.topic?.key === 't2'), '置顶后从下方流去重');
  assert.deepEqual(
    afterNewAndPin.feed.filter((x) => x.kind === 'project').map((x) => x.key),
    ['project:p-gamma', 'project:p-delta', 'project:p-beta', 'project:p-alpha'],
    '新开专项按 started_at 自然排到同档活跃专项首位',
  );
});

test('桌面侧栏四档排序：状态优先与最近活动在 6 个运行中/排队/卡住话题心跳刷新时排位纹丝不动，且满足严格弱序', () => {
  const onlyRunKeys = ['t1', 't2', 't3', 't4', 't5', 't6', 't-done-alpha', 't-done-beta'];
  const pick = (snap) => snap.topics.filter((t) => onlyRunKeys.includes(t.key));
  const baseStatus = sortSideTopics(pick(buildConcurrentSnap(0)), 'status').map((t) => t.key);
  const baseRecent = sortSideTopics(pick(buildConcurrentSnap(0)), 'recent').map((t) => t.key);
  const baseNumDesc = sortSideTopics(pick(buildConcurrentSnap(0)), 'number_desc').map((t) => t.key);
  const baseNumAsc = sortSideTopics(pick(buildConcurrentSnap(0)), 'number_asc').map((t) => t.key);

  for (let tick = 1; tick <= 8; tick += 1) {
    const items = pick(buildConcurrentSnap(tick));
    assert.deepEqual(sortSideTopics(items, 'status').map((t) => t.key), baseStatus, `tick=${tick} 状态优先不得跳位`);
    assert.deepEqual(sortSideTopics(items, 'recent').map((t) => t.key), baseRecent, `tick=${tick} 最近活动不得跳位`);
    assert.deepEqual(sortSideTopics(items, 'number_desc').map((t) => t.key), baseNumDesc, `tick=${tick} 编号倒序不变`);
    assert.deepEqual(sortSideTopics(items, 'number_asc').map((t) => t.key), baseNumAsc, `tick=${tick} 编号正序不变`);
  }

  // 缺失 running.started_at 的运行/排队/卡住话题绝不回落到心跳 updated_at
  const missingRun = mkTopic('t-miss', 1600, 'running', NOW + 9999, { running: null, started_at: null });
  const missingQueue = mkTopic('t-qmiss', 1601, 'queued', NOW + 9998, { running: null, started_at: null });
  assert.equal(topicActivityAt(missingRun), 0);
  assert.equal(topicActivityAt(missingQueue), 0);
  assert.equal(selectTopicActivityAt(missingRun), 0);
  assert.equal(steadyAt(missingQueue), 0, 'steadyAt 必须屏蔽排队态心跳 updated_at');
  assert.equal(selectTopicSteadyAt(missingQueue), 0);

  // stopped 与多个 stuck（有/无 started_at）全排列验证严格弱序传递性
  const sStop = mkTopic('k-stop', 200, 'stopped', NOW - 300, { board: 'stopped' });
  const sStuckA = mkTopic('k-stuck-a', 300, 'stuck', NOW - 10, { board: 'stuck', running: { started_at: NOW - 500, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } });
  const sStuckB = mkTopic('k-stuck-b', 100, 'stuck', NOW - 5, { board: 'stuck', running: null, started_at: null });
  const triPerms = [
    [sStop, sStuckA, sStuckB], [sStop, sStuckB, sStuckA],
    [sStuckA, sStop, sStuckB], [sStuckA, sStuckB, sStop],
    [sStuckB, sStop, sStuckA], [sStuckB, sStuckA, sStop],
  ];
  const ctx = { stoppedKeys: new Set(['k-stop']) };
  for (const p of triPerms) {
    assert.deepEqual(sortSideTopics(p, 'status', ctx).map((t) => t.key), ['k-stop', 'k-stuck-b', 'k-stuck-a']);
  }

  // t5 跑完出结果后，在「最近活动」自然上浮到首位
  const doneSnap = buildConcurrentSnap(9);
  const t5 = doneSnap.topics.find((t) => t.key === 't5');
  t5.tone = 'result';
  t5.state = '做完';
  t5.unseen = true;
  t5.updated_at = NOW + 800;
  assert.equal(sortSideTopics(pick(doneSnap), 'recent')[0]?.key, 't5');
});

test('专项列表排序与活跃子话题排序：屏蔽负责人工具调用与子话题心跳，仅在完结、停住或新开时变序', () => {
  const rankProjects = (snap) => snap.projects
    .map((p) => {
      const lead = snap.topics.find((t) => t.kind === 'lead' && t.project_key === p.key);
      const own = snap.topics.filter((t) => t.kind === 'topic' && t.project_key === p.key);
      const steady = selectProjectSteadyAt(p, lead, own, { now: NOW, live: true });
      const orderedOwn = [...own].sort((a, b) => compareTopicsByViewStatus(a, b, { now: NOW, live: true }));
      return { key: p.key, steady, ownKeys: orderedOwn.map((t) => t.key) };
    })
    .sort((a, b) => b.steady - a.steady || a.key.localeCompare(b.key));

  const base = rankProjects(buildConcurrentSnap(0));
  for (let tick = 1; tick <= 8; tick += 1) {
    assert.deepEqual(rankProjects(buildConcurrentSnap(tick)), base, `tick=${tick} 专项稳定时间与组内话题序均不得漂移`);
  }

  // Alpha 专项负责人真正跑完一轮（变成 done）：p-alpha 的 steady 立刻跃升到首位
  const leadDone = buildConcurrentSnap(9);
  const leadAlpha = leadDone.topics.find((t) => t.key === 'lead-p-alpha');
  leadAlpha.tone = 'done';
  leadAlpha.state = '做完';
  leadAlpha.running = null;
  leadAlpha.updated_at = NOW + 900;
  assert.equal(rankProjects(leadDone)[0]?.key, 'p-alpha');

  // Alpha 专项被护栏停住（halted）：立刻纳入停住时刻 p.updated_at 上浮
  const haltedSnap = buildConcurrentSnap(10);
  const pAlpha = haltedSnap.projects.find((p) => p.key === 'p-alpha');
  pAlpha.status = '停住';
  pAlpha.status_reason = 'token 用完了';
  pAlpha.updated_at = NOW + 950;
  assert.equal(rankProjects(haltedSnap)[0]?.key, 'p-alpha');
});

test('看板在做、状态分组、群聊、话题搜索、⌘K 索引与服务端快照查询：心跳期间全链路纹丝不动', () => {
  const s0 = buildConcurrentSnap(0);
  const baseBoardRun = selectRunningTopics(s0, { now: NOW, live: true }).map((t) => t.key);
  const baseStatusRun = statusGroups({ waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, s0, selectRunningTopics(s0, { now: NOW, live: true })).running.map((r) => r.key);
  const baseChatTopics = sideGroups(
    s0.topics,
    () => false,
    () => false,
    (t) => t.tone === 'running' || t.tone === 'queued',
    (t) => selectTopicSteadyAt(t, { now: NOW, live: true }),
  )[0].topics.map((t) => t.key);
  const baseSearchLive = getSearchIndex(s0.topics, s0.projects, new Set(), NOW).live.map((e) => e.key);
  const baseSearchProjects = getSearchIndex(s0.topics, s0.projects, new Set(), NOW).projects.map((p) => p.key);
  const baseFoundTopics = topicsView(
    s0,
    { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] },
    selectRunningTopics(s0, { now: NOW, live: true }),
    'all',
    '话题-t',
    (t) => t.tone,
    () => '',
  ).sections[0].rows.map((r) => r.key);

  for (let tick = 1; tick <= 8; tick += 1) {
    const st = buildConcurrentSnap(tick);
    const run = selectRunningTopics(st, { now: NOW + tick * 3, live: true });
    assert.deepEqual(run.map((t) => t.key), baseBoardRun, `tick=${tick} 看板在做不得跳位`);
    assert.deepEqual(
      statusGroups({ waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, st, run).running.map((r) => r.key),
      baseStatusRun,
      `tick=${tick} statusGroups 在做不得跳位`,
    );
    assert.deepEqual(
      sideGroups(
        st.topics,
        () => false,
        () => false,
        (t) => t.tone === 'running' || t.tone === 'queued',
        (t) => selectTopicSteadyAt(t, { now: NOW + tick * 3, live: true }),
      )[0].topics.map((t) => t.key),
      baseChatTopics,
      `tick=${tick} 群聊内运行中话题不得跳位`,
    );
    const idx = getSearchIndex(st.topics, st.projects, new Set(), NOW + tick * 3);
    assert.deepEqual(idx.live.map((e) => e.key), baseSearchLive, `tick=${tick} ⌘K 等你和在做列表不得跳位`);
    assert.deepEqual(idx.projects.map((p) => p.key), baseSearchProjects, `tick=${tick} ⌘K 专项顺序不得跳位`);
    assert.deepEqual(
      topicsView(
        st,
        { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] },
        run,
        'all',
        '话题-t',
        (t) => t.tone,
        () => '',
      ).sections[0].rows.map((r) => r.key),
      baseFoundTopics,
      `tick=${tick} 话题页搜索命中不得跳位`,
    );
  }

  // compareRunningTopics：缺失 running.started_at 时仍认 queued_jobs[0].created_at，绝不读 updated_at
  const qOld = mkTopic('q-old', 100, 'queued', NOW + 5000, { queued_jobs: [{ job_id: '1', message_id: 'm1', text: 'a', created_at: NOW - 200 }] });
  const qNew = mkTopic('q-new', 101, 'queued', NOW - 10, { queued_jobs: [{ job_id: '2', message_id: 'm2', text: 'b', created_at: NOW - 100 }] });
  assert.ok(compareRunningTopics(qNew, qOld) < 0);

  // 服务端快照查询排除 role='event'，避免协作事件行抢占运行轮 started_at
  const snapServer = readFileSync(join(WEB_ROOT, 'server', 'modules', 'workbench', 'workbench.snapshot.ts'), 'utf8');
  assert.match(snapServer, /and w\.status = 'running' and w\.role <> 'owner' and w\.role <> 'event'/u);
});
