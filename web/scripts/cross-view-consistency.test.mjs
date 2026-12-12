// 跨视图一致性快照单测：用一份覆盖全部状态与角色的夹具，断言服务端计数、看板、侧栏、专项页、话题列表、⌘K、简报与报告完全一致
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { countProjectTopics, resolveTopicView } from '../shared/topicView.ts';
import {
  openQuestionKeys,
  selectIsLiveTopic,
  selectProjectStatus,
  selectRoleActivity,
  selectRunningTopics,
  selectTopicView,
  selectUnreadResults,
} from '../client/src/cv/topicSelectors.ts';
import { asks, askCounts, BOARD_SWITCH_GATE_MS, boardLayoutSignature, stoppedSet } from '../client/src/cv/projectData.ts';
import { countScopeLive, isLiveTopic, leadActivity, projectGroupCounts } from '../client/src/cv/sideGroupTopics.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';
import { statusGroups } from '../client/src/cv/statusGroups.ts';
import { quickSections } from '../client/src/cv/quickSwitch.ts';
import { getSearchIndex } from '../client/src/cv/searchIndex.ts';
import { briefOf } from '../client/src/cv/briefData.ts';
import { buildReport } from '../client/src/cv/reportData.ts';
import { groupLanes, planSummary, windows } from '../client/src/cv/reportView.ts';

const NOW = 1_800_000_000;
const H = 3600;

function makeTopic(over) {
  const base = {
    key: 't',
    kind: 'topic',
    number: 1,
    title: '话题',
    project_key: null,
    harness: 'claude',
    model: 'opus',
    workspace: 'covey',
    state: '空闲',
    tone: 'idle',
    round: 1,
    updated_at: NOW - 600,
    unseen: false,
    board: '',
    ...over,
  };
  if (!('view' in over)) {
    const derived = resolveTopicView(base, { now: NOW });
    base.view = {
      tone: derived.tone,
      ...(derived.raw_tone !== derived.tone ? { raw_tone: derived.raw_tone } : {}),
      group: derived.group,
      pressing: derived.pressing,
      live: derived.live,
      unread_result: derived.unread_result,
      sort_key: derived.sort_key,
    };
  }
  return base;
}

function makeProject(key, title, status = '在做', extra = {}) {
  return {
    key,
    title,
    goal: `${title}目标`,
    status,
    status_reason: '',
    updated_at: NOW - 300,
    counts: { topics: 0, waiting: 0, running: 0 },
    ...extra,
  };
}

function buildFixture(stripView = false) {
  const projects = [
    makeProject('p_main', '主专项', '在做'),
    makeProject('p_lead_run', '负责人运行专项', '在做'),
    makeProject('p_lead_queue', '负责人排队专项', '在做'),
    makeProject('p_lead_wait', '负责人等你专项', '在做'),
    makeProject('p_lead_idle', '负责人空闲专项', '在做'),
    makeProject('p_halted', '护栏停住专项', '停住', { status_reason: '预算上限' }),
    makeProject('p_owner_stop', '手动停止专项', '停住', { status_reason: '主人停止' }),
  ];

  const topics = [
    // 普通话题覆盖全部状态
    makeTopic({ key: 't_queue', number: 101, title: '排队话题', project_key: 'p_main', state: '在做', tone: 'queued', updated_at: NOW - 50 }),
    makeTopic({ key: 't_run', number: 102, title: '在跑话题', project_key: 'p_main', state: '在做', tone: 'running', updated_at: NOW - 40 }),
    makeTopic({ key: 't_wait', number: 103, title: '等你话题', project_key: 'p_main', state: '等你', tone: 'waiting', updated_at: NOW - 30 }),
    makeTopic({ key: 't_wait_open_only', number: 104, title: '刚冒出open题的话题', project_key: 'p_main', state: '在做', tone: 'running', updated_at: NOW - 25 }),
    // 失败停住 + legacy unseen=true：绝不进有结果没看，仅进要你处理
    makeTopic({ key: 't_stop_unread', number: 105, title: '停住未读话题', project_key: 'p_main', state: '停住了', tone: 'stopped', board: 'stopped', unseen: true, updated_at: NOW - 20 }),
    // 已撤出看板的停住 + legacy unseen=true：既不进有结果没看也不进要你处理，归为已停止/静默
    makeTopic({ key: 't_stop_dismissed', number: 106, title: '已撤停住未读', project_key: 'p_main', state: '停住了', tone: 'stopped', board: '', unseen: true, updated_at: NOW - 15 }),
    makeTopic({ key: 't_stuck', number: 107, title: '可能卡住话题', project_key: 'p_main', state: '在做', tone: 'stuck', board: 'stuck', updated_at: NOW - 12 }),
    makeTopic({ key: 't_cancel', number: 108, title: '手动停止话题', project_key: 'p_main', state: '已停止', tone: 'cancelled', updated_at: NOW - 10 }),
    makeTopic({ key: 't_result', number: 109, title: '有结果未读话题', project_key: 'p_main', state: '做完', tone: 'result', unseen: true, updated_at: NOW - 8 }),
    makeTopic({ key: 't_done', number: 110, title: '已读做完话题', project_key: 'p_main', state: '做完', tone: 'done', unseen: false, updated_at: NOW - 6 }),
    makeTopic({ key: 't_idle', number: 111, title: '空闲话题', project_key: 'p_main', state: '空闲', tone: 'idle', updated_at: NOW - 4 }),
    // 群里同事发起的等你话题：不算 owner 要你处理（pressing=false），但仍算活跃
    makeTopic({
      key: 't_member_wait', number: 112, title: '同事发起等你', project_key: null, state: '等你', tone: 'waiting',
      chat: { id: 'oc_1', name: '测试群', left: false },
      started_by: { by: 'member', name: '同事甲' },
      updated_at: NOW - 3,
    }),
    // 四个专项的负责人（在跑 / 排队 / 等你 / 空闲）
    makeTopic({ key: 'lead_run', kind: 'lead', number: null, title: '负责人', project_key: 'p_lead_run', state: '在做', tone: 'running', updated_at: NOW - 60 }),
    makeTopic({ key: 'lead_queue', kind: 'lead', number: null, title: '负责人', project_key: 'p_lead_queue', state: '在做', tone: 'queued', updated_at: NOW - 55 }),
    makeTopic({ key: 'lead_wait', kind: 'lead', number: null, title: '负责人', project_key: 'p_lead_wait', state: '等你', tone: 'waiting', updated_at: NOW - 50 }),
    makeTopic({ key: 'lead_idle', kind: 'lead', number: null, title: '负责人', project_key: 'p_lead_idle', state: '空闲', tone: 'idle', updated_at: NOW - 45 }),
    // 管家等你
    makeTopic({ key: 'butler_main', kind: 'butler', number: null, title: '管家', project_key: null, state: '等你', tone: 'waiting', updated_at: NOW - 2 }),
  ];

  const finalTopics = stripView
    ? topics.map((t) => {
        const copy = { ...t };
        delete copy.view;
        return copy;
      })
    : topics;

  const questions = [
    { token: 'q1', topic_key: 't_wait', state: 'open', questions: [{ id: 'a', question: '继续吗', options: [] }], asked_at: NOW - 30 },
    { token: 'q2', topic_key: 't_wait_open_only', state: 'open', questions: [{ id: 'a', question: '确认参数', options: [] }], asked_at: NOW - 25 },
    { token: 'q3', topic_key: 'lead_wait', state: 'open', questions: [{ id: 'a', question: '负责人拍板', options: [] }], asked_at: NOW - 50 },
    { token: 'q4', topic_key: 'butler_main', state: 'open', questions: [{ id: 'a', question: '管家确认', options: [] }], asked_at: NOW - 2 },
    // 已回答的历史题不得把话题拉成等你
    { token: 'q5', topic_key: 't_done', state: 'answered', questions: [{ id: 'a', question: '旧题', options: [] }], asked_at: NOW - 900, answered_at: NOW - 800 },
  ];

  return {
    topics: finalTopics,
    projects,
    questions,
    butler_key: 'butler_main',
    asks: [],
    synced_at: new Date(NOW * 1000).toISOString(),
  };
}

for (const mode of [
  { label: '带 Bridge 派生 view', stripView: false },
  { label: '无 view 旧快照回退', stripView: true },
]) {
  test(`全视图口径严格一致（${mode.label}）`, () => {
    const snap = buildFixture(mode.stripView);
    const qKeys = openQuestionKeys(snap);
    assert.deepEqual([...qKeys].sort(), ['butler_main', 'lead_wait', 't_wait', 't_wait_open_only']);

    // 1. 看板 asks / 在做 / 有结果没看
    const aLive = asks(snap, NOW);
    const stoppedKeys = stoppedSet(aLive);
    assert.deepEqual(aLive.waiting.map((t) => t.key).sort(), ['butler_main', 'lead_wait', 't_wait', 't_wait_open_only']);
    assert.deepEqual(aLive.stopped.map((t) => t.key), ['t_stop_unread']);
    assert.deepEqual(aLive.stuck.map((t) => t.key), ['t_stuck']);
    assert.deepEqual(aLive.projects.map((p) => p.key), ['p_halted'], '手动停止专项不进要你处理');
    assert.equal(selectProjectStatus(snap.projects.find((p) => p.key === 'p_owner_stop')).ownerStopped, true);

    const runningLive = selectRunningTopics(snap, { qKeys, now: NOW, live: true });
    assert.deepEqual(
      runningLive.map((t) => t.key).sort(),
      ['lead_queue', 'lead_run', 'lead_wait', 't_queue', 't_run'],
      '排队普通话题与在跑、排队、等你的负责人必须全部计入全站「在做」',
    );

    // 缓存态 live=false：stuck 折回在做，不误报卡住
    const runningCache = selectRunningTopics(snap, { qKeys, now: NOW, live: false });
    assert.deepEqual(
      runningCache.map((t) => t.key).sort(),
      ['lead_queue', 'lead_run', 'lead_wait', 't_queue', 't_run', 't_stuck'],
    );

    const unread = selectUnreadResults(snap, { qKeys, now: NOW, live: true });
    assert.deepEqual(
      unread.map((t) => t.key),
      ['t_result'],
      '失败/停住且未读绝不可混入「有结果没看」',
    );

    // 2. 服务端 countProjectTopics 与侧栏 projectGroupCounts 逐专项对齐
    for (const p of snap.projects) {
      const own = snap.topics.filter((t) => t.kind === 'topic' && t.project_key === p.key);
      const lead = snap.topics.find((t) => t.kind === 'lead' && t.project_key === p.key);
      const sideCounts = projectGroupCounts(own, lead, stoppedKeys, qKeys);
      const serverCounts = countProjectTopics(snap.topics, p.key, qKeys);
      assert.equal(serverCounts.topics, own.length, `${p.key} topics`);
      assert.equal(serverCounts.waiting, sideCounts.waiting, `${p.key} waiting 服务端与侧栏一致`);
      // 服务端、侧栏与 asks.stuck 三处对「可能卡住」严格同口径：普通 stuck 独立计入 stuck（属要你处理），不混入 running
      assert.equal(serverCounts.running, sideCounts.running, `${p.key} running 服务端与侧栏严格相等（不含普通 stuck）`);
      const stuckInOwn = own.filter((t) => selectTopicView(t, { qKeys, now: NOW }).stuck).length;
      assert.equal(sideCounts.stuck, stuckInOwn, `${p.key} sideCounts.stuck 与 asks.stuck 同口径`);
      assert.equal(
        aLive.stuck.filter((t) => t.project_key === p.key).length,
        sideCounts.stuck,
        `${p.key} asks.stuck 与侧栏 stuck 一致`,
      );
      // 缓存态 live=false 时 stuck 统一降级为 running，侧栏与看板同样对齐
      const sideCache = projectGroupCounts(own, lead, stoppedKeys, qKeys, false);
      assert.equal(sideCache.stuck, 0, `${p.key} 缓存态不报 stuck`);
      assert.equal(sideCache.running, sideCounts.running + stuckInOwn, `${p.key} 缓存态 stuck 折回 running`);
    }

    // 单独断言四个负责人专项：在跑、排队、等你都算 live，空闲不算
    assert.deepEqual(leadActivity(snap.topics.find((t) => t.key === 'lead_run'), qKeys), { waiting: false, running: true, live: true });
    assert.deepEqual(leadActivity(snap.topics.find((t) => t.key === 'lead_queue'), qKeys), { waiting: false, running: true, live: true });
    assert.deepEqual(leadActivity(snap.topics.find((t) => t.key === 'lead_wait'), qKeys), { waiting: true, running: true, live: true });
    assert.deepEqual(leadActivity(snap.topics.find((t) => t.key === 'lead_idle'), qKeys), { waiting: false, running: false, live: false });
    // 负责人等你同时计入在做：看板在做列表、侧栏专项分组和服务端专项计数三处一致
    const runningKeys = selectRunningTopics(snap, { qKeys, now: NOW }).map((t) => t.key);
    assert.ok(runningKeys.includes('lead_wait'), '等你的负责人在看板在做列表里');
    assert.ok(!runningKeys.includes('t_wait'), '等你的普通话题不进在做');
    const leadWaitCounts = countProjectTopics(snap.topics, 'p_lead_wait', qKeys);
    assert.equal(leadWaitCounts.waiting, 1, '负责人等你计入专项等你数');
    assert.equal(leadWaitCounts.running, 1, '负责人等你也计入专项在做数');

    // 3. 侧栏「只看活跃」与专项页同口径（含排队与 3 个活跃负责人）
    const normalTopics = snap.topics.filter((t) => t.kind === 'topic');
    const liveNormalKeys = normalTopics.filter((t) => isLiveTopic(t, stoppedKeys, qKeys)).map((t) => t.key).sort();
    assert.deepEqual(liveNormalKeys, [
      't_member_wait', 't_queue', 't_result', 't_run', 't_stop_unread', 't_stuck', 't_wait', 't_wait_open_only',
    ]);
    for (const t of normalTopics) {
      assert.equal(
        isLiveTopic(t, stoppedKeys, qKeys),
        selectIsLiveTopic(t, { stoppedKeys, qKeys }),
        `isLiveTopic 与 selectIsLiveTopic 一致: ${t.key}`,
      );
    }
    const scopeProjects = snap.projects.map((p) => {
      const own = normalTopics.filter((t) => t.project_key === p.key);
      const lead = snap.topics.find((t) => t.kind === 'lead' && t.project_key === p.key);
      return {
        key: p.key,
        topicLive: own.filter((t) => isLiveTopic(t, stoppedKeys, qKeys)).length,
        leadLive: selectRoleActivity(lead, { qKeys }).live,
      };
    });
    assert.equal(
      countScopeLive({ scope: 'all', looseLive: 0, allTopicLive: liveNormalKeys.length, projects: scopeProjects }),
      liveNormalKeys.length + 3,
      '全站只看活跃 = 8 个活跃普通话题 + 3 个活跃负责人（在跑/排队/等你）',
    );

    // 4. 话题列表页 topicsView 与 statusGroups（与 TopicsPage 一样直接传完整的 runningLive，含在跑/排队/等你的负责人）
    const tv = topicsView(
      snap,
      aLive,
      runningLive,
      'all',
      '',
      (t) => selectTopicView(t, { qKeys, stoppedKeys }).tone,
      (t) => selectTopicView(t, { qKeys, stoppedKeys }).word,
    );
    assert.equal(tv.counts.act, askCounts(aLive).waiting + askCounts(aLive).stopped + askCounts(aLive).stuck);
    assert.equal(tv.counts.running, runningLive.length, '话题列表「在做」与看板一致，含普通在做和在跑/排队/等你的负责人');
    assert.equal(tv.counts.result, 1, '话题列表「有结果没看」只有 t_result，不含停住未读');
    const tvResult = topicsView(
      snap,
      aLive,
      runningLive,
      'result',
      '',
      (t) => selectTopicView(t, { qKeys, stoppedKeys }).tone,
      (t) => selectTopicView(t, { qKeys, stoppedKeys }).word,
    );
    assert.deepEqual(tvResult.sections[0].rows.map((r) => r.key), ['t_result']);
    const runSec = tv.sections.find((s) => s.key === 'running');
    assert.deepEqual(runSec.rows.map((r) => r.key).sort(), ['lead_queue', 'lead_run', 'lead_wait', 't_queue', 't_run']);
    const leadWaitRunRow = runSec.rows.find((r) => r.key === 'lead_wait');
    assert.equal(leadWaitRunRow?.sub, '等你', '话题页在做分组中带开着题目的负责人第二行必须写“等你”');
    const sg = statusGroups(aLive, snap, runningLive);
    assert.deepEqual(sg.running.map((r) => r.key).sort(), ['lead_queue', 'lead_run', 'lead_wait', 't_queue', 't_run']);
    assert.equal(sg.running.find((r) => r.key === 'lead_wait')?.sub, '等你');

    // 5. ⌘K 预建索引与空态「等你和在做」与活跃口径一致（索引 live 包含全部 8 个活跃话题，空态按 QUICK_MOST.live=6 截取）
    const sIdx = getSearchIndex(snap.topics, snap.projects, qKeys, NOW);
    assert.deepEqual(
      sIdx.live.map((e) => e.key).sort(),
      liveNormalKeys,
      '⌘K 预建索引活跃集合必须与侧栏活跃集合严格一致（含排队、含停住未读、不含已撤停住与手动停止）',
    );
    const qs = quickSections({
      q: '',
      topics: snap.topics,
      projects: snap.projects,
      hasButler: true,
      memory: [],
      server: null,
      now: NOW,
      qKeys,
    });
    const liveSec = qs.find((s) => s.key === 'live');
    assert.ok(liveSec, '⌘K 空态应展示「等你和在做」分组');
    const qsLiveIds = new Set(liveSec.items.map((it) => it.id));
    assert.ok(qsLiveIds.has('t:t_stop_unread'), '⌘K 空态活跃包含看板停住话题');
    assert.ok(!qsLiveIds.has('t:t_stop_dismissed'), '⌘K 空态活跃排除已撤看板停住话题');
    assert.ok(!qsLiveIds.has('t:t_cancel'), '⌘K 空态活跃排除手动停止话题');
    // 当活跃数未超截断上限时，排队话题直接出现在空态「等你和在做」里
    const qsQueued = quickSections({
      q: '',
      topics: snap.topics.filter((t) => ['t_queue', 't_stop_dismissed', 't_cancel', 't_done'].includes(t.key)),
      projects: snap.projects,
      hasButler: true,
      memory: [],
      server: null,
      now: NOW,
      qKeys,
    });
    assert.deepEqual(
      qsQueued.find((s) => s.key === 'live')?.items.map((it) => it.id),
      ['t:t_queue'],
      '⌘K 空态在未截断时排队话题必入「等你和在做」，且已撤停住与手动停止不入',
    );

    // 6. 简报 briefOf：验证排队话题使动作处于 doing、等你清单含 t_wait 与 t_wait_open_only（不含历史已答与已撤停住）
    const pMain = {
      ...snap.projects.find((p) => p.key === 'p_main'),
      checklist: [{ id: 'c1', criterion: '排队任务交付', topic: 't_queue', needs: [], evidence: '', gap: '', state: 'open', at: NOW - 100 }],
      actions: [{ id: 'a1', title: '推进排队任务', items: ['c1'], topics: ['t_queue'], note: '', state: 'open', at: NOW - 100 }],
      gaps: [],
    };
    const brief = briefOf(pMain, snap, NOW);
    assert.equal(brief.actions[0].state, 'doing', '简报中挂了排队话题的动作应判为 doing');
    assert.deepEqual(
      brief.owner.filter((r) => r.kind === 'topic').map((r) => r.topic.key).sort(),
      ['t_wait', 't_wait_open_only'],
      '简报「等你」行与看板/侧栏 open 问题口径一致',
    );
  });
}

test('前端乐观更新（seen / dismiss / answer）改 tone/unseen/board 时，resolveTopicView 立即同步不残留旧 view', () => {
  const resultTopic = makeTopic({ key: 't_r', state: '做完', tone: 'result', unseen: true });
  assert.equal(selectTopicView(resultTopic).unreadResult, true);
  // 乐观 seen
  const afterSeen = { ...resultTopic, unseen: false, tone: 'done' };
  const vSeen = selectTopicView(afterSeen);
  assert.equal(vSeen.tone, 'done');
  assert.equal(vSeen.unreadResult, false);
  assert.equal(vSeen.live, false);

  // 乐观 dismiss
  const stoppedTopic = makeTopic({ key: 't_s', state: '停住了', tone: 'stopped', board: 'stopped' });
  assert.equal(selectTopicView(stoppedTopic).stopped, true);
  const afterDismiss = { ...stoppedTopic, board: '' };
  const vDismiss = selectTopicView(afterDismiss);
  assert.equal(vDismiss.tone, 'cancelled');
  assert.equal(vDismiss.stopped, false);
  assert.equal(vDismiss.live, false);

  // 乐观 answer
  const waitTopic = makeTopic({ key: 't_w', state: '等你', tone: 'waiting' });
  const afterAnswer = { ...waitTopic, tone: 'running' };
  const vAns = selectTopicView(afterAnswer);
  assert.equal(vAns.tone, 'running');
  assert.equal(vAns.doing, true);
  assert.equal(vAns.waiting, false);
});

test('手动停止任务在报告页中彻底排除出交付与工时超支，并在时间轴归入停止组而非做完组', () => {
  const mkTurn = (key, number, over) => ({
    topic_key: key,
    number,
    title: `话题${number}`,
    kind: 'topic',
    harness: 'claude',
    seq: 1,
    role: 'agent',
    status: 'done',
    started_at: NOW - 2 * H,
    ended_at: NOW - H,
    seconds: 3600,
    usage: null,
    artifacts: 0,
    artifact: null,
    estimate_seconds: null,
    head: null,
    ...over,
  });
  const rep = {
    project_key: 'p',
    questions: [],
    turns: [
      // 手动停止话题，既有早期普通轮也有 cancelled/stopped 轮
      mkTurn('cancelled_t', 1, { seq: 1, status: 'done', started_at: NOW - 4 * H, ended_at: NOW - 3 * H, seconds: 600, estimate_seconds: 600, artifacts: 1 }),
      mkTurn('cancelled_t', 1, { seq: 2, status: 'cancelled', started_at: NOW - 2 * H, ended_at: NOW - H, seconds: 4 * H, estimate_seconds: 600, artifacts: 3 }),
      mkTurn('stopped_t', 2, { seq: 3, status: 'stopped', started_at: NOW - 2 * H, ended_at: NOW - H, seconds: 3 * H, estimate_seconds: 600, artifacts: 2 }),
      mkTurn('done_t', 3, { seq: 4, status: 'done', started_at: NOW - 2 * H, ended_at: NOW - H, seconds: 900, estimate_seconds: 900, artifacts: 1 }),
    ],
  };
  const topics = [
    makeTopic({ key: 'cancelled_t', number: 1, title: '被手动停掉', state: '已停止', tone: 'cancelled' }),
    makeTopic({ key: 'stopped_t', number: 2, title: '单轮停掉', state: '已停止', tone: 'cancelled' }),
    makeTopic({ key: 'done_t', number: 3, title: '正常做完', state: '做完', tone: 'done' }),
  ];
  const m = buildReport(rep, topics, undefined, NOW, NOW - 10 * H);
  const cLane = m.lanes.find((l) => l.key === 'cancelled_t');
  const sLane = m.lanes.find((l) => l.key === 'stopped_t');
  assert.equal(cLane.delivered.length, 1, 'cancelled 轮次的产物不计交付');
  assert.equal(sLane.delivered.length, 0, 'stopped 轮次的产物不计交付');
  assert.equal(planSummary(m).over.length, 0, 'cancelled 与 stopped 轮次均不触发工时超支');

  const g = groupLanes(m.lanes, windows(m.t0, NOW)[0]);
  assert.deepEqual(g.done.map((l) => l.key), ['done_t'], '只有正常做完话题进做完组');
  assert.deepEqual(g.idle.map((l) => l.key).sort(), ['cancelled_t', 'stopped_t'], '手动停止话题即使带历史轮次也归入停止组');
});

test('看板 300 ms 切换门闸配置与结构签名稳定性', () => {
  assert.equal(BOARD_SWITCH_GATE_MS, 300);
  const snap = buildFixture(false);
  const qKeys = openQuestionKeys(snap);
  const a = asks(snap, NOW);
  const unseen = selectUnreadResults(snap, { qKeys, now: NOW, live: true });
  const running = selectRunningTopics(snap, { qKeys, now: NOW, live: true });
  const sig1 = boardLayoutSignature(a, unseen, running);
  // 原地更新在跑话题进度说明，不改变分组签名
  const runningUpdated = running.map((t) => ({ ...t, latest: '刚跑完单测' }));
  const sig2 = boardLayoutSignature(a, unseen, runningUpdated);
  assert.equal(sig1, sig2, '原地进度文字变化不触发门闸延迟');
  // 增减条目立即改变签名
  const sig3 = boardLayoutSignature(a, unseen, running.slice(0, -1));
  assert.notEqual(sig1, sig3);
});

test('负责人因新冒出题目等你时，看板在做行、话题页在做分组与侧栏全部一致显示“等你”', () => {
  const projects = [
    makeProject('p_open_q', '新题等你专项', '在做'),
    makeProject('p_view_wait', '纯视图等你专项', '在做'),
  ];
  // 场景 A：负责人快照仍停在 running + 阶段，但刚冒出一道 open 题；场景 B：负责人仅靠 view 判等你、无 open 题
  const leadOpenQ = makeTopic({
    key: 'lead_open_q', kind: 'lead', number: null, title: '负责人', project_key: 'p_open_q',
    state: '在做', tone: 'running', progress: { phase: '汇总阶段' }, updated_at: NOW - 20,
  });
  const leadViewWait = makeTopic({
    key: 'lead_view_wait', kind: 'lead', number: null, title: '负责人', project_key: 'p_view_wait',
    state: '等你', tone: 'waiting', updated_at: NOW - 15,
  });
  const snap = {
    topics: [leadOpenQ, leadViewWait],
    projects,
    questions: [
      { token: 'q_lead_new', topic_key: 'lead_open_q', state: 'open', questions: [{ id: 'a', question: '确认上线吗' }], asked_at: NOW - 10 },
    ],
    butler_key: null,
    asks: [],
    synced_at: new Date(NOW * 1000).toISOString(),
  };
  const qKeys = openQuestionKeys(snap);
  // 1. 看板在做行取视图带上 qKeys 时，即使快照仍为 running，v.waiting 也必为 true（从而行标签写“等你”）
  assert.equal(selectTopicView(leadOpenQ, { qKeys, live: true }).waiting, true);
  assert.equal(selectTopicView(leadViewWait, { qKeys, live: true }).waiting, true);
  const boardSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'Board.tsx'), 'utf8');
  assert.match(boardSrc, /selectTopicView\(t,\s*\{\s*qKeys,\s*live\s*\}\)/u, 'Board.tsx RunRow 取视图必须传入 qKeys');

  // 2. 看板在做列表、话题页在做分组、侧栏与服务端计数全部同时计入两个等你的负责人
  const aLive = asks(snap, NOW);
  const runningLive = selectRunningTopics(snap, { qKeys, now: NOW, live: true });
  assert.deepEqual(aLive.waiting.map((t) => t.key).sort(), ['lead_open_q', 'lead_view_wait']);
  assert.deepEqual(runningLive.map((t) => t.key).sort(), ['lead_open_q', 'lead_view_wait']);
  const sg = statusGroups(aLive, snap, runningLive);
  assert.deepEqual(sg.running.map((r) => [r.key, r.sub]).sort(), [
    ['lead_open_q', '等你'],
    ['lead_view_wait', '等你'],
  ]);
  const tv = topicsView(
    snap,
    aLive,
    runningLive,
    'all',
    '',
    (t) => selectTopicView(t, { qKeys }).tone,
    (t) => selectTopicView(t, { qKeys }).word,
  );
  assert.equal(tv.counts.running, 2);
  const runRows = tv.sections.find((s) => s.key === 'running')?.rows ?? [];
  assert.deepEqual(runRows.map((r) => [r.key, r.sub]).sort(), [
    ['lead_open_q', '等你'],
    ['lead_view_wait', '等你'],
  ]);
  assert.deepEqual(countProjectTopics(snap.topics, 'p_open_q', qKeys), { topics: 0, waiting: 1, running: 1 });
  assert.deepEqual(countProjectTopics(snap.topics, 'p_view_wait', qKeys), { topics: 0, waiting: 1, running: 1 });
});

test('跨端真值对照：Python topic_view 与 TS resolveTopicView 全部 480 组输入逐键一致（含负责人代表专项的 unseen）', (ctx) => {
  const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
  const collectPy = join(repoRoot, 'covey', 'app', 'web', 'web_collect.py');
  if (!existsSync(collectPy)) {
    ctx.skip('独立 web/ 目录下无 covey Python 源码，跳过跨端实时对照');
    return;
  }
  const pyCode = [
    'import json',
    'from covey.app.web.web_collect import topic_view',
    'tones = ["waiting", "stopped", "stuck", "running", "queued", "result", "done", "cancelled", "idle", "unknown_x"]',
    'kinds = ["topic", "lead", "butler"]',
    'boards = [None, "", "stopped", "running"]',
    'rows = []',
    'for tone in tones:',
    '    for kind in kinds:',
    '        for board in boards:',
    '            for by_member in (False, True):',
    '                for unseen in (False, True):',
    '                    rows.append({"tone": tone, "kind": kind, "board": board, "by_member": by_member, "unseen": unseen, "view": topic_view(tone, kind=kind, board=board, by_member=by_member, unseen=unseen)})',
    'print(json.dumps(rows, ensure_ascii=False))',
  ].join('\n');
  const raw = execFileSync('python3', ['-B', '-c', pyCode], {
    cwd: repoRoot,
    env: { ...process.env, COVEY_EXTENSIONS: '', LARK_BRIDGE_EXTENSIONS: '', PYTHONPATH: repoRoot },
    encoding: 'utf8',
  });
  const cases = JSON.parse(raw);
  assert.equal(cases.length, 480);
  for (const c of cases) {
    const pyExpected = {
      tone: c.view.tone,
      raw_tone: c.view.raw_tone ?? c.view.tone,
      group: c.view.group,
      pressing: c.view.pressing,
      live: c.view.live,
      unread_result: c.view.unread_result,
      sort_key: c.view.sort_key,
    };
    const baseInput = {
      key: 'parity',
      kind: c.kind,
      state: '空闲',
      unseen: c.unseen,
      tone: c.tone,
      ...(c.board !== null ? { board: c.board } : {}),
      ...(c.by_member ? { started_by: { by: 'member', name: '同事' } } : {}),
    };
    const tag = JSON.stringify({ tone: c.tone, kind: c.kind, board: c.board, by_member: c.by_member, unseen: c.unseen });
    const tsFallback = resolveTopicView(baseInput, { live: true });
    assert.deepEqual(tsFallback, pyExpected, `TS 回退路径与 Python topic_view 不一致：${tag}`);
    const tsPushed = resolveTopicView({ ...baseInput, view: c.view }, { live: true });
    assert.deepEqual(tsPushed, pyExpected, `TS 直读 Python view 路径与 Python topic_view 不一致：${tag}`);
  }
});
