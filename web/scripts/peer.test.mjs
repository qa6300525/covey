import * as workspaceView from '../client/src/cv/workspaceView.ts';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  disambiguatePeers,
  displayWorkspaceForNode,
  fallbackPeerInfo,
  getPeerByUrl,
  getPeerInfo,
  getPeerInfos,
  isPeerTopic,
  isPeerWorkspace,
  LOCAL_NODE_LABEL,
  LOCAL_NODE_PICKER_LABEL,
  mergeLaunchWorkspaces,
  mergeLaunchWorkspacesMulti,
  mergeSearchHits,
  mergeSearchHitsMulti,
  mergeSnapshots,
  mergeSnapshotsMulti,
  mergeStats,
  mergeStatsMulti,
  nodeSyncStatus,
  normalizePeerLaunchData,
  normalizePeerTopic,
  peerForWorkspace,
  peerLastSync,
  peerNodeId,
  peersOfMe,
  peerUrlForImage,
  peerUrlForSubagent,
  peerUrlForTopic,
  peerWorkspaceName,
  rawPeerWorkspace,
  registerPeerSnapshot,
  registerPeerSubagent,
  registerPeerTopic,
  registerPeerTurns,
  resetPeerRegistry,
  setPeerInfos,
  topicNodeInfo,
} from '../client/src/api/peer.ts';
import { joinBlock, joinable } from '../client/src/cv/joinPlan.ts';

const PEER = { label: '数据机 peer-node', url: 'https://example.invalid/app/app_peer_demo' };

test('peerWorkspaceName / isPeerWorkspace / rawPeerWorkspace 往返一致', () => {
  assert.equal(peerWorkspaceName(PEER.label, 'workspace'), '数据机 peer-node');
  assert.equal(peerWorkspaceName(PEER.label, ''), '数据机 peer-node');
  assert.equal(peerWorkspaceName(PEER.label, 'demo-user'), '数据机 peer-node / demo-user');
  assert.equal(peerWorkspaceName(PEER.label, '数据机 peer-node'), '数据机 peer-node');
  assert.equal(peerWorkspaceName(PEER.label, '数据机 peer-node / demo-user'), '数据机 peer-node / demo-user');

  assert.equal(isPeerWorkspace('数据机 peer-node', PEER), true);
  assert.equal(isPeerWorkspace('数据机 peer-node / demo-user', PEER), true);
  assert.equal(isPeerWorkspace('workspace', PEER), false);
  assert.equal(isPeerWorkspace('covey', PEER), false);

  assert.equal(rawPeerWorkspace('数据机 peer-node', PEER), 'workspace');
  assert.equal(rawPeerWorkspace('数据机 peer-node / demo-user', PEER), 'demo-user');
  assert.equal(rawPeerWorkspace('covey', PEER), 'covey');
});

test('mergeSnapshots 将数据机普通话题与问题合并进快照，并保留较新同步时间与累加 asks', () => {
  const local = {
    projects: [],
    topics: [
      { key: 'mac-t1', kind: 'topic', number: 1, title: 'Mac T1', workspace: 'covey', state: '做完', updated_at: 100 },
      { key: 'mac-butler', kind: 'butler', number: 0, title: '管家', state: '空闲', updated_at: 100 },
    ],
    questions: [],
    butler_key: 'mac-butler',
    synced_at: '2026-12-01T09:00:00.000Z',
    asks: { waiting: 1, stopped: 0, stuck: 0 },
  };
  const peerSnap = {
    projects: [{ key: 'peer-p1', title: '不合入的远端专项' }],
    topics: [
      { key: 'peer-butler', kind: 'butler', number: 0, title: '管家', state: '空闲', updated_at: 200 },
      {
        key: 'peer-t1',
        kind: 'topic',
        number: 1,
        title: 'Rubrics T1',
        workspace: 'workspace',
        config: { model: 'm1', effort: 'high', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' },
        state: '等你',
        pinned_at: 456.7,
        updated_at: 200,
      },
    ],
    questions: [
      { token: 'q-peer', topic_key: 'peer-t1', turn_key: null, questions: [], state: 'open', answer: null },
      { token: 'q-butler', topic_key: 'peer-butler', turn_key: null, questions: [], state: 'open', answer: null },
    ],
    butler_key: 'peer-butler',
    synced_at: '2026-12-01T10:10:00.000Z',
  };

  const merged = mergeSnapshots(local, peerSnap, PEER, (s) => ({
    waiting: s.questions.length,
    stopped: 0,
    stuck: 0,
  }));

  assert.equal(merged.topics.length, 3);
  const peerTopic = merged.topics.find((t) => t.key === 'peer-t1');
  assert.equal(peerTopic?.workspace, '数据机 peer-node');
  assert.equal(peerTopic?.config?.workspace, '数据机 peer-node');
  assert.equal(peerTopic?.pinned_at, 456.7);
  assert.equal(merged.topics.some((t) => t.key === 'peer-butler'), false);
  assert.deepEqual(merged.questions.map((q) => q.token), ['q-peer']);
  assert.equal(merged.synced_at, '2026-12-01T10:10:00.000Z');
  assert.deepEqual(merged.asks, { waiting: 2, stopped: 0, stuck: 0 });
});

test('mergeLaunchWorkspaces 与 normalizePeerLaunchData 映射数据机工作区且去重', () => {
  const localLaunch = {
    models: [],
    workspaces: [{ name: 'workspace', harnesses: [] }, { name: 'covey', harnesses: [] }],
    run_modes: [],
    preselect: { model: 'm1', effort: '', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' },
  };
  const peerLaunch = {
    models: [],
    workspaces: [{ name: 'workspace', harnesses: [] }, { name: 'data', harnesses: [] }],
    run_modes: [],
    preselect: { model: 'm2', effort: '', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' },
  };
  const norm = normalizePeerLaunchData(peerLaunch, PEER);
  assert.equal(norm.preselect.workspace, '数据机 peer-node');
  assert.deepEqual(norm.workspaces.map((w) => w.name), ['数据机 peer-node', '数据机 peer-node / data']);

  const all = mergeLaunchWorkspaces(localLaunch, peerLaunch, PEER);
  assert.deepEqual(all.map((w) => w.name), ['workspace', 'covey', '数据机 peer-node', '数据机 peer-node / data']);
});

test('registerPeerSnapshot / registerPeerTurns 登记归属并禁止将数据机话题收进本机专项', () => {
  resetPeerRegistry();
  registerPeerSnapshot(
    {
      projects: [],
      topics: [
        { key: 'peer-t3', kind: 'topic', number: 3, title: 'T3', workspace: 'workspace', state: '做完', updated_at: 10, subagents: [{ thread_id: 'sa-1' }] },
      ],
      questions: [],
      butler_key: null,
      synced_at: null,
    },
    PEER,
  );
  assert.equal(isPeerTopic('peer-t3'), true);
  assert.equal(peerUrlForTopic('peer-t3'), PEER.url);
  assert.equal(peerUrlForSubagent('sa-1'), PEER.url);

  const turns = registerPeerTurns(
    {
      topic: { key: 'peer-t3', kind: 'topic', number: 3, title: 'T3', workspace: 'workspace', project_title: null, state: '做完', updated_at: 10, subagents: [{ thread_id: 'sa-2' }] },
      turns: [{ key: 'turn-1', seq: 1, role: 'agent', body: 'hi', images: [{ id: 'img-9' }] }],
      question: null,
      outbox: [],
    },
    PEER,
  );
  assert.equal(turns.topic.workspace, '数据机 peer-node');
  assert.equal(peerUrlForImage('img-9'), PEER.url);
  assert.equal(peerUrlForSubagent('sa-2'), PEER.url);

  const topicObj = normalizePeerTopic(turns.topic, PEER);
  assert.equal(joinable(topicObj), false);
  assert.equal(joinBlock(topicObj, { key: 'p1', title: 'P1', status: '在做' }), '数据机的话题不能收进本机专项');
  resetPeerRegistry();
});

test('mergeStats / mergeSearchHits 合并排序并去重', () => {
  const stats = mergeStats(
    { activity: [{ topic_key: 'a', at: 10 }], feed: [{ topic_key: 'a', number: 1, title: 'A', done: 1, failed: 0, asked: 0, at: 10 }] },
    { activity: [{ topic_key: 'b', at: 20 }], feed: [{ topic_key: 'b', number: 1, title: 'B', done: 1, failed: 0, asked: 0, at: 20 }] },
  );
  assert.deepEqual(stats.feed.map((f) => f.topic_key), ['b', 'a']);

  const hits = mergeSearchHits(
    [{ topic_key: 'a', kind: 'topic', seq: null, number: 1, title: 'A', snippet: '', role: 'agent', at: 10 }],
    [{ topic_key: 'b', kind: 'topic', seq: null, number: 1, title: 'B', snippet: '', role: 'agent', at: 30 }],
  );
  assert.deepEqual(hits.map((h) => h.topic_key), ['b', 'a']);
});

test('registerPeerSubagent / registerPeerTopic（M2）：深链直接打开子 Agent 时按 parent.node 登记归属', () => {
  resetPeerRegistry();
  const nodePeer = { label: '数据机 peer-node', url: 'node:rubrics' };
  registerPeerSubagent('sa-deep-1', nodePeer.url);
  registerPeerTopic('peer-parent-1', nodePeer.url);
  assert.equal(peerUrlForSubagent('sa-deep-1'), 'node:rubrics');
  assert.equal(peerUrlForTopic('peer-parent-1'), 'node:rubrics');
  assert.equal(isPeerTopic('peer-parent-1'), true);
  resetPeerRegistry();
});

test('多副节点：peersOfMe / peerForWorkspace / mergeSnapshotsMulti / mergeLaunchWorkspacesMulti / mergeStatsMulti / mergeSearchHitsMulti', () => {
  resetPeerRegistry();
  const rubrics = { label: '数据机 rubrics', url: 'node:rubrics' };
  const winPc = { label: '数据机 win-pc', url: 'node:win-pc' };

  assert.deepEqual(peersOfMe({ peer: winPc, peers: [winPc, rubrics, winPc] }), [winPc, rubrics]);
  assert.deepEqual(peersOfMe({ peer: rubrics }), [rubrics]);

  setPeerInfos([winPc, rubrics]);
  assert.deepEqual(getPeerInfos(), [winPc, rubrics]);
  assert.deepEqual(getPeerByUrl('node:rubrics'), rubrics);
  assert.deepEqual(getPeerByUrl('node:win-pc'), winPc);
  assert.equal(getPeerByUrl('node:unknown'), null);

  assert.deepEqual(peerForWorkspace('数据机 rubrics', [winPc, rubrics]), rubrics);
  assert.deepEqual(peerForWorkspace('数据机 win-pc / repo', [winPc, rubrics]), winPc);
  assert.equal(peerForWorkspace('covey', [winPc, rubrics]), null);

  const localSnap = {
    projects: [],
    topics: [{ key: 'mac-t1', kind: 'topic', number: 1, title: 'Mac T1', workspace: 'covey', state: '做完', updated_at: 100 }],
    questions: [],
    butler_key: null,
    synced_at: '2026-12-07T09:00:00.000Z',
    asks: { waiting: 1, stopped: 0, stuck: 0 },
  };
  const rubricsSnap = {
    projects: [],
    topics: [{ key: 'r-t1', kind: 'topic', number: 1, title: 'Rubrics T1', workspace: 'workspace', state: '等你', updated_at: 150 }],
    questions: [{ token: 'q-r', topic_key: 'r-t1', turn_key: null, questions: [], state: 'open', answer: null }],
    butler_key: null,
    synced_at: '2026-12-07T10:00:00.000Z',
  };
  const winSnap = {
    projects: [],
    topics: [{ key: 'w-t1', kind: 'topic', number: 1, title: 'Win T1', workspace: 'app', state: '等你', updated_at: 200 }],
    questions: [{ token: 'q-w', topic_key: 'w-t1', turn_key: null, questions: [], state: 'open', answer: null }],
    butler_key: null,
    synced_at: '2026-12-07T11:00:00.000Z',
  };
  registerPeerSnapshot(rubricsSnap, rubrics);
  registerPeerSnapshot(winSnap, winPc);
  assert.equal(peerUrlForTopic('r-t1'), 'node:rubrics');
  assert.equal(peerUrlForTopic('w-t1'), 'node:win-pc');

  const merged = mergeSnapshotsMulti(
    localSnap,
    [
      { peer: winPc, snap: winSnap },
      { peer: rubrics, snap: rubricsSnap },
    ],
    (s) => ({ waiting: s.questions.length, stopped: 0, stuck: 0 }),
  );
  assert.deepEqual(
    merged.topics.map((t) => [t.key, t.workspace]),
    [
      ['mac-t1', 'covey'],
      ['w-t1', '数据机 win-pc / app'],
      ['r-t1', '数据机 rubrics'],
    ],
  );
  assert.deepEqual(merged.questions.map((q) => q.token), ['q-w', 'q-r']);
  assert.equal(merged.synced_at, '2026-12-07T11:00:00.000Z');
  assert.deepEqual(merged.asks, { waiting: 3, stopped: 0, stuck: 0 });

  const allWs = mergeLaunchWorkspacesMulti(
    { models: [], workspaces: [{ name: 'covey', harnesses: [] }], run_modes: [], preselect: { model: 'm', effort: '', work_mode: '', redaction: 'off', workspace: 'covey', run_mode: 'direct' } },
    [
      { peer: winPc, launch: { models: [], workspaces: [{ name: 'workspace', harnesses: [] }, { name: 'app', harnesses: [] }], run_modes: [], preselect: { model: 'm', effort: '', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' } } },
      { peer: rubrics, launch: { models: [], workspaces: [{ name: 'workspace', harnesses: [] }], run_modes: [], preselect: { model: 'm', effort: '', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' } } },
    ],
  );
  assert.deepEqual(allWs.map((w) => w.name), ['covey', '数据机 win-pc', '数据机 win-pc / app', '数据机 rubrics']);

  const stats = mergeStatsMulti(
    { activity: [{ topic_key: 'mac-t1', at: 10 }], feed: [{ topic_key: 'mac-t1', number: 1, title: 'M', done: 1, failed: 0, asked: 0, at: 10 }] },
    [
      { activity: [{ topic_key: 'r-t1', at: 20 }], feed: [{ topic_key: 'r-t1', number: 1, title: 'R', done: 1, failed: 0, asked: 0, at: 20 }] },
      { activity: [{ topic_key: 'w-t1', at: 30 }], feed: [{ topic_key: 'w-t1', number: 1, title: 'W', done: 1, failed: 0, asked: 0, at: 30 }] },
    ],
  );
  assert.deepEqual(stats.feed.map((f) => f.topic_key), ['w-t1', 'r-t1', 'mac-t1']);

  const hits = mergeSearchHitsMulti(
    [{ topic_key: 'mac-t1', kind: 'topic', seq: null, number: 1, title: 'M', snippet: '', role: 'agent', at: 10 }],
    [
      [{ topic_key: 'r-t1', kind: 'topic', seq: null, number: 1, title: 'R', snippet: '', role: 'agent', at: 20 }],
      [{ topic_key: 'w-t1', kind: 'topic', seq: null, number: 1, title: 'W', snippet: '', role: 'agent', at: 30 }],
    ],
  );
  assert.deepEqual(hits.map((h) => h.topic_key), ['w-t1', 'r-t1', 'mac-t1']);
  resetPeerRegistry();
});

test('多副节点同名消歧：不同 URL 同展示名时自动按节点 ID 区分，不吞工作区也不错投', () => {
  const rubrics = { label: '计算机', url: 'node:rubrics' };
  const winPc = { label: '计算机', url: 'node:win-pc' };
  assert.equal(peerNodeId('node:win-pc'), 'win-pc');

  const safe = disambiguatePeers([rubrics, winPc]);
  assert.deepEqual(safe, [
    { label: '计算机 (rubrics)', url: 'node:rubrics' },
    { label: '计算机 (win-pc)', url: 'node:win-pc' },
  ]);
  // 幂等
  assert.deepEqual(disambiguatePeers(safe), safe);
  assert.deepEqual(peersOfMe({ peer: rubrics, peers: [rubrics, winPc] }), safe);

  const launch = {
    models: [],
    workspaces: [{ name: 'workspace', harnesses: [] }, { name: 'repo', harnesses: [] }],
    run_modes: [],
    preselect: { model: 'm', effort: '', work_mode: '', redaction: 'off', workspace: 'workspace', run_mode: 'direct' },
  };
  const allWs = mergeLaunchWorkspacesMulti(undefined, [
    { peer: rubrics, launch },
    { peer: winPc, launch },
  ]);
  assert.deepEqual(
    allWs.map((w) => w.name),
    ['计算机 (rubrics)', '计算机 (rubrics) / repo', '计算机 (win-pc)', '计算机 (win-pc) / repo'],
  );
  assert.equal(peerForWorkspace('计算机 (rubrics)', safe)?.url, 'node:rubrics');
  assert.equal(peerForWorkspace('计算机 (win-pc) / repo', safe)?.url, 'node:win-pc');

  const merged = mergeSnapshotsMulti(
    { projects: [], topics: [], questions: [], butler_key: null, synced_at: null },
    [
      { peer: rubrics, snap: { projects: [], topics: [{ key: 'r1', kind: 'topic', number: 1, title: 'R', workspace: 'workspace', state: '做完', updated_at: 10 }], questions: [], butler_key: null, synced_at: null } },
      { peer: winPc, snap: { projects: [], topics: [{ key: 'w1', kind: 'topic', number: 1, title: 'W', workspace: 'workspace', state: '做完', updated_at: 20 }], questions: [], butler_key: null, synced_at: null } },
    ],
  );
  assert.deepEqual(
    merged.topics.map((t) => [t.key, t.workspace]),
    [
      ['r1', '计算机 (rubrics)'],
      ['w1', '计算机 (win-pc)'],
    ],
  );
});

test('useLaunchBox 路由回归：单副节点刷新失败绝不静默错投，且同名双副节点各自路由正确', () => {
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const loadLaunch = (deps) => {
    const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/launch.ts'), 'utf8');
    const js = ts.transpileModule(src, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
    }).outputText;
    const mod = {};
    new Function('exports', 'require', js)(mod, (k) => deps[k]);
    return mod;
  };
  const peerMod = {
    disambiguatePeers,
    displayWorkspaceForNode,
    LOCAL_NODE_LABEL,
    LOCAL_NODE_PICKER_LABEL,
    mergeLaunchWorkspacesMulti,
    nodeSyncStatus,
    normalizePeerLaunchData,
    peerForWorkspace,
    peerLastSync,
    peerUrlForTopic,
    rawPeerWorkspace,
  };
  const mkSettings = () => ({
    data: {
      launch: {
        preselect: { workspace: 'workspace', model: 'm', effort: '', work_mode: '', redaction: 'off', run_mode: 'direct' },
        models: [{ key: 'm', harness: 'h', work_modes: [] }],
        workspaces: [{ name: 'workspace', harnesses: ['h'] }],
        run_modes: [],
      },
    },
  });

  // 1) 单副节点设置刷新失败时，无论主节点是否配置开题，都不得静默改投到其他副节点或主节点
  for (const hasLocal of [false, true]) {
    const local = hasLocal ? mkSettings() : null;
    const nodes = [
      { url: 'node:rubrics', label: '数据机 rubrics' },
      { url: 'node:win-pc', label: '数据机 win-pc' },
    ];
    const peerData = { 'node:rubrics': mkSettings(), 'node:win-pc': mkSettings() };
    const calls = [];
    const messages = [];
    const hook = loadLaunch({
      react: {
        useState: (x) => [x, (v) => messages.push(v)],
        useEffect: () => {},
        useRef: (x) => ({ current: x }),
        useSyncExternalStore: (_cb, s) => s(),
      },
      'react-router-dom': { useNavigate: () => () => {} },
      '@tanstack/react-query': { useQueryClient: () => ({}) },
      '@client/src/api/peer': peerMod,
      '@client/src/hooks/use-workbench': {
        usePeers: () => nodes,
        useSettings: () => ({ data: local }),
        useSnapshot: () => ({ data: undefined }),
        useAllPeerSettings: () => ({ data: peerData }),
        newOpId: () => 'op-test',
      },
      './lib': { pref: (_k, d) => d },
      './opWords': {},
      './sendOp': {
        sendOp: (body, _a, _b, _c, url) => {
          calls.push({ target: url ?? 'main', workspace: body.payload.workspace });
          return new Promise(() => {});
        },
      },
    });
    let box = hook.useLaunchBox();
    box.edit((c, s) => hook.pickWorkspace(c, s, '数据机 win-pc'));
    box = hook.useLaunchBox();
    box.send('first', () => {});
    peerData['node:win-pc'] = null;
    box = hook.useLaunchBox();
    assert.equal(box.peerUrl, 'node:win-pc');
    box.send('while-down', () => {});
    assert.deepEqual(calls, [{ target: 'node:win-pc', workspace: 'workspace' }]);
    assert.ok(messages.some((m) => typeof m === 'string' && m.includes('当前不可用')));
    // 恢复后仍发往原目标 node:win-pc
    peerData['node:win-pc'] = mkSettings();
    box = hook.useLaunchBox();
    box.send('recovered', () => {});
    assert.deepEqual(calls, [
      { target: 'node:win-pc', workspace: 'workspace' },
      { target: 'node:win-pc', workspace: 'workspace' },
    ]);
    if (local) {
      local.data.launch.models.push(
        { key: 'a', harness: 'agy', harness_title: 'Antigravity', work_modes: [], budgets: [] },
        { key: 'c', harness: 'claude', harness_title: 'Claude Code', work_modes: [], budgets: [] },
        { key: 'x', harness: 'codex', harness_title: 'Codex', work_modes: [], budgets: [] },
      );
      const target = { name: 'remote-project', exec_node: 'rubrics', exec_online: true, harnesses: ['agy', 'claude', 'codex'] };
      nodes[0].last_sync = new Date().toISOString();
      box = hook.useLaunchBox();
      assert.ok(box.nodes.some((n) => n.key === 'node:rubrics'));
      box.selectNode('node:rubrics');
      local.data.launch.workspaces.push(target);
      box = hook.useLaunchBox();
      assert.deepEqual(box.nodes.map((n) => n.key), ['local', 'node:win-pc']);
      assert.ok(!box.data.workspaces.some((w) => w.name === '数据机 rubrics'));
      box.send('旧节点草稿', () => {});
      assert.equal(calls.length, 2);
      box.selectNode(null);
      box = hook.useLaunchBox();
      box.edit((d, s) => hook.pickWorkspace(d, { ...s, run_mode: 'worktree' }, 'remote-project'));
      box = hook.useLaunchBox();
      assert.equal(box.sel.model, 'a');
      assert.equal(box.sel.run_mode, 'direct');
      assert.ok(hook.summaryTags(box.data, box.sel, box.selectedNodeLabel).includes('远端执行 · rubrics'));
      box.send('新入口', () => {});
      assert.deepEqual(calls.at(-1), { target: 'main', workspace: 'remote-project' });
      // Claude Code 也支持远端执行
      box.edit((d, s) => ({ ...s, model: 'c' }));
      box = hook.useLaunchBox();
      assert.equal(box.sel.model, 'c');
      box.send('Claude 远端入口', () => {});
      assert.equal(calls.length, 4);
      assert.deepEqual(calls.at(-1), { target: 'main', workspace: 'remote-project' });
      // Codex 二期放开远端执行
      box.edit((d, s) => ({ ...s, model: 'x' }));
      box = hook.useLaunchBox();
      assert.equal(box.sel.model, 'x');
      box.send('Codex 远端入口', () => {});
      assert.equal(calls.length, 5);
      assert.deepEqual(calls.at(-1), { target: 'main', workspace: 'remote-project' });
      local.data.launch.workspaces.push({ name: 'second', exec_node: 'win-pc', exec_online: false, harnesses: ['agy', 'claude', 'codex'] });
      box = hook.useLaunchBox();
      assert.deepEqual(box.nodes.map((n) => n.key), ['local']);
      box.edit((d, s) => hook.pickWorkspace(d, s, 'second'));
      box = hook.useLaunchBox();
      assert.match(box.executionBlocked, /win-pc.*离线/);
      box.send('离线不发', () => {});
      assert.equal(calls.length, 5);
      local.data.launch.workspaces.at(-1).exec_online = true;
      box = hook.useLaunchBox();
      assert.equal(box.executionBlocked, undefined);
      box.send('重新上线', () => {});
      assert.deepEqual(calls.at(-1), { target: 'main', workspace: 'second' });
      local.data.launch.workspaces.at(-1).exec_online = false;
      box = hook.useLaunchBox();
      box.send('选中后离线', () => {});
      assert.equal(box.sel.workspace, 'second');
      assert.equal(calls.length, 6);
      // harnesses 为空数组时 fail-closed 拦截发送（不回退放行）
      local.data.launch.workspaces.push({ name: 'broken-remote', exec_node: 'broken', exec_online: true, harnesses: [] });
      box = hook.useLaunchBox();
      box.edit((d, s) => hook.pickWorkspace(d, s, 'broken-remote'));
      box = hook.useLaunchBox();
      box.send('坏配置不发', () => {});
      assert.equal(calls.length, 6);
      assert.ok(messages.some((m) => typeof m === 'string' && m.includes('没有可用的 Harness')));
    }
  }

  // 2) 两台副节点展示名相同时，分别选择各自发往对应 URL
  const sameNodes = [
    { url: 'node:rubrics', label: '计算机' },
    { url: 'node:win-pc', label: '计算机' },
  ];
  const sameData = { 'node:rubrics': mkSettings(), 'node:win-pc': mkSettings() };
  const sameCalls = [];
  const hook2 = loadLaunch({
    react: {
      useState: (x) => [x, () => {}],
      useEffect: () => {},
      useRef: (x) => ({ current: x }),
      useSyncExternalStore: (_cb, s) => s(),
    },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': peerMod,
    '@client/src/hooks/use-workbench': {
      usePeers: () => sameNodes,
      useSettings: () => ({ data: null }),
      useSnapshot: () => ({ data: undefined }),
      useAllPeerSettings: () => ({ data: sameData }),
      newOpId: () => 'op-same',
    },
    './lib': { pref: (_k, d) => d },
    './opWords': {},
    './sendOp': {
      sendOp: (body, _a, _b, _c, url) => {
        sameCalls.push({ target: url ?? 'main', workspace: body.payload.workspace });
        return new Promise(() => {});
      },
    },
  });
  let box2 = hook2.useLaunchBox();
  assert.deepEqual(
    box2.data.workspaces.map((w) => w.name),
    ['计算机 (rubrics)', '计算机 (win-pc)'],
  );
  box2.edit((c, s) => hook2.pickWorkspace(c, s, '计算机 (rubrics)'));
  box2 = hook2.useLaunchBox();
  box2.send('to-rubrics', () => {});
  box2.edit((c, s) => hook2.pickWorkspace(c, s, '计算机 (win-pc)'));
  box2 = hook2.useLaunchBox();
  box2.send('to-win', () => {});
  assert.deepEqual(sameCalls, [
    { target: 'node:rubrics', workspace: 'workspace' },
    { target: 'node:win-pc', workspace: 'workspace' },
  ]);
});

test('NewTopic 侧栏首次开题回归：URL 指定目标副节点设置不可用时发 0 操作，恢复后仅发往目标节点', () => {
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const load = (rel, deps) => {
    const src = fs.readFileSync(path.join(webRoot, 'client/src', rel), 'utf8');
    const js = ts.transpileModule(src, {
      fileName: rel,
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    const mod = {};
    new Function('require', 'exports', js)((k) => deps[k], mod);
    return mod;
  };
  const peerMod = {
    disambiguatePeers,
    displayWorkspaceForNode,
    LOCAL_NODE_LABEL,
    LOCAL_NODE_PICKER_LABEL,
    mergeLaunchWorkspacesMulti,
    nodeSyncStatus,
    normalizePeerLaunchData,
    peerForWorkspace,
    peerLastSync,
    peerUrlForTopic,
    rawPeerWorkspace,
  };
  const mkSettings = () => ({
    data: {
      launch: {
        models: [{ key: 'm', title: 'm', harness: 'h', work_modes: [], budgets: [] }],
        preselect: { workspace: 'workspace', model: 'm', effort: '', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: 'workspace', harnesses: ['h'] }],
        run_modes: [],
      },
    },
  });

  for (const hasLocal of [false, true]) {
    const peers = [
      { url: 'node:rubrics', label: '数据机 rubrics' },
      { url: 'node:win-pc', label: '数据机 win-pc' },
    ];
    const peerSettings = { 'node:rubrics': mkSettings(), 'node:win-pc': null };
    const calls = [];
    const getSettings = () => ({ data: hasLocal ? mkSettings() : null });
    const hook = load('cv/launch.ts', {
      react: { useState: (v) => [v, () => {}], useEffect: () => {}, useRef: (v) => ({ current: v }), useSyncExternalStore: (_, get) => get() },
      '@client/src/hooks/use-workbench': { usePeers: () => peers, useSettings: getSettings, useSnapshot: () => ({ data: undefined }), useAllPeerSettings: () => ({ data: peerSettings }), newOpId: () => 'op-sidebar' },
      'react-router-dom': { useNavigate: () => () => {} },
      '@tanstack/react-query': { useQueryClient: () => ({}) },
      '@client/src/api/peer': peerMod,
      './lib': { pref: (_, v) => v },
      './opWords': {},
      './sendOp': {
        sendOp: (body, _a, _b, _c, url) => {
          calls.push({ target: url ?? 'main', workspace: body.payload.workspace });
          return new Promise(() => {});
        },
      },
    });
    const ComposerSym = Symbol('Composer');
    const appliedRef = { current: '' };
    let box;
    const jsx = (type, props) => {
      if (type === ComposerSym) box = props.launch;
      return { type, props };
    };
    const reactMock = { useRef: () => appliedRef, useEffect: (fn) => fn() };
    const query = new URLSearchParams({ workspace: '数据机 win-pc' });
    const NewTopicPage = load('cv/NewTopic.tsx', {
      'react/jsx-runtime': { jsx, jsxs: jsx },
      react: { ...reactMock, default: reactMock },
      'react-router-dom': { useSearchParams: () => [query] },
      '@client/src/hooks/use-workbench': { useSettings: getSettings },
      '@client/src/lib/workbench-format': {},
      './Head': {},
      './ProjectJoin': { useProjectJoin: () => undefined },
      './launch': hook,
      './Composer': { Composer: ComposerSym },
      './LaunchPanel': {},
      './composerText': {},
    }).default;

    // 不可用阶段：界面保持 数据机 win-pc，发件 0 次
    NewTopicPage();
    NewTopicPage();
    assert.equal(box.sel.workspace, '数据机 win-pc');
    box.send('while-unavailable', () => {});
    assert.equal(calls.length, 0);

    // 恢复阶段：仅发往 node:win-pc
    peerSettings['node:win-pc'] = mkSettings();
    NewTopicPage();
    NewTopicPage();
    assert.equal(box.sel.workspace, '数据机 win-pc');
    box.send('after-recover', () => {});
    assert.deepEqual(calls, [{ target: 'node:win-pc', workspace: 'workspace' }]);
  }
});

test('NewTopic 冷启动回归：/api/me 首次失败前不锁死为本机，发现与设置恢复后正确路由到目标副节点', () => {
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const load = (rel, deps) => {
    const src = fs.readFileSync(path.join(webRoot, 'client/src', rel), 'utf8');
    const js = ts.transpileModule(src, {
      fileName: rel,
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    const mod = {};
    new Function('require', 'exports', js)((k) => deps[k], mod);
    return mod;
  };
  const peerMod = {
    disambiguatePeers,
    displayWorkspaceForNode,
    LOCAL_NODE_LABEL,
    LOCAL_NODE_PICKER_LABEL,
    mergeLaunchWorkspacesMulti,
    nodeSyncStatus,
    normalizePeerLaunchData,
    peerForWorkspace,
    peerLastSync,
    peerUrlForTopic,
    rawPeerWorkspace,
  };
  const mkSettings = () => ({
    data: {
      launch: {
        models: [{ key: 'm', title: 'm', harness: 'h', work_modes: [], budgets: [] }],
        preselect: { workspace: 'workspace', model: 'm', effort: '', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: 'workspace', harnesses: ['h'] }],
        run_modes: [],
      },
    },
  });

  const allNodes = [
    { url: 'node:rubrics', label: '数据机 rubrics' },
    { url: 'node:win-pc', label: '数据机 win-pc' },
  ];
  let discoveredPeers = [];
  let peerSettings = {};
  const calls = [];
  const getSettings = () => ({ data: mkSettings() });
  const hook = load('cv/launch.ts', {
    react: { useState: (v) => [v, () => {}], useEffect: () => {}, useRef: (v) => ({ current: v }), useSyncExternalStore: (_, get) => get() },
    '@client/src/hooks/use-workbench': {
      usePeers: () => discoveredPeers,
      useSettings: getSettings,
      useSnapshot: () => ({ data: undefined }),
      useAllPeerSettings: () => ({ data: peerSettings }),
      newOpId: () => 'op-cold',
    },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': peerMod,
    './lib': { pref: (_, v) => v },
    './opWords': {},
    './sendOp': {
      sendOp: (body, _a, _b, _c, url) => {
        calls.push({ target: url ?? 'main', workspace: body.payload.workspace });
        return new Promise(() => {});
      },
    },
  });
  const ComposerSym = Symbol('Composer');
  const appliedRef = { current: '' };
  let box;
  const jsx = (type, props) => {
    if (type === ComposerSym) box = props.launch;
    return { type, props };
  };
  const reactMock = { useRef: () => appliedRef, useEffect: (fn) => fn() };
  const query = new URLSearchParams({ workspace: '数据机 win-pc' });
  const NewTopicPage = load('cv/NewTopic.tsx', {
    'react/jsx-runtime': { jsx, jsxs: jsx },
    react: { ...reactMock, default: reactMock },
    'react-router-dom': { useSearchParams: () => [query] },
    '@client/src/hooks/use-workbench': { useSettings: getSettings },
    '@client/src/lib/workbench-format': {},
    './Head': {},
    './ProjectJoin': { useProjectJoin: () => undefined },
    './launch': hook,
    './Composer': { Composer: ComposerSym },
    './LaunchPanel': {},
    './composerText': {},
  }).default;

  // 冷启动阶段：/api/me 失败导致 peers=[]，即使发件也必须发 0 操作（绝不锁死为 main）
  NewTopicPage();
  NewTopicPage();
  assert.equal(box.sel.workspace, '数据机 win-pc');
  box.send('before-discover', () => {});
  assert.equal(calls.length, 0);

  // /api/me 重试成功、两台副节点设置恢复后：自动重绑到 node:win-pc 且 workspace 还原为 workspace
  discoveredPeers = allNodes;
  peerSettings = { 'node:rubrics': mkSettings(), 'node:win-pc': mkSettings() };
  NewTopicPage();
  NewTopicPage();
  assert.equal(box.sel.workspace, '数据机 win-pc');
  assert.equal(box.peerUrl, 'node:win-pc');
  box.send('after-discover', () => {});
  assert.deepEqual(calls, [{ target: 'node:win-pc', workspace: 'workspace' }]);
});

test('markSeenSent 按版本去重：同轮不重复发，新一轮 updated_at 变大后重新放行上报', async () => {
  const convStore = await import('../client/src/lib/conv-store.ts');
  assert.equal(typeof convStore.resetSeenSent, 'function', '缺少 resetSeenSent');
  convStore.resetSeenSent();
  assert.equal(convStore.markSeenSent('win-t1', 100), true);
  assert.equal(convStore.markSeenSent('win-t1', 100), false, '同一轮次不应重复发送 seen');
  assert.equal(convStore.markSeenSent('win-t1', 99), false, '更旧版本不应重复发送 seen');
  assert.equal(convStore.markSeenSent('win-t1', 200), true, '新一轮 updated_at 增大后必须允许重新发送 seen');
  assert.equal(convStore.markSeenSent('win-t1', 200), false);
  convStore.resetSeenSent();

  // 确认 Conversation.tsx 等待详情载入后按详情 updated_at 上报 seen_at，且乐观清点仅清 updated_at <= seenAt
  const convSrc = fs.readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(convSrc, /loaded && tq\.data\?\.topic\?\.key === topicKey/, 'Conversation.tsx 必须等待当前话题详情载入后再上报 seen');
  assert.match(convSrc, /detailUpdatedAt/, 'Conversation.tsx 必须使用已载入详情的 updated_at 作为 seen_at');
  assert.match(convSrc, /kind:\s*'seen'[\s\S]{0,120}seen_at:\s*seenAt/, 'Conversation.tsx 发送 seen 必须携带 seen_at');
  assert.match(convSrc, /t\.key === topicKey && t\.updated_at <= seenAt/, '乐观清点必须按 updated_at <= seenAt 防误清新一轮');

  // 确认 Board.tsx「记为看过」携带卡片当前显示的 seen_at，ResultRow 按 key+updated_at 防止新一轮复用旧态，且 opTrack 乐观更新按 seen_at 护栏
  const boardSrc = fs.readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  assert.match(boardSrc, /kind:\s*'seen'[\s\S]{0,120}seen_at:\s*seenAt/, 'Board.tsx 记为看过必须携带当前显示的 seen_at');
  assert.match(boardSrc, /<ResultRow key=\{`\$\{t\.key\}:\$\{t\.updated_at\}`\} t=\{t\} \/>/, 'ResultRow 行键必须含 t.updated_at 防新一轮复用旧态');
  const { optimisticTopic } = await import('../client/src/cv/opTrack.ts');
  const v200 = { key: 't1', kind: 'topic', unseen: true, tone: 'result', updated_at: 200 };
  assert.equal(optimisticTopic({ kind: 'seen', payload: { seen_at: 100 } }, v200), null, '旧 seen_at 乐观更新不得误清 V200');
  const cleared = optimisticTopic({ kind: 'seen', payload: { seen_at: 200 } }, v200);
  assert.equal(cleared?.unseen, false);
  assert.equal(cleared?.tone, 'done');
});

test('节点状态与会话归属解析：nodeSyncStatus / topicNodeInfo / displayWorkspaceForNode', () => {
  resetPeerRegistry();
  const now = Date.parse('2026-12-08T15:50:00.000Z');
  const onlineSt = nodeSyncStatus('2026-12-08T15:48:30.000Z', now);
  assert.equal(onlineSt.online, true);
  assert.equal(onlineSt.state, 'online');
  assert.equal(onlineSt.label, '在线');

  const offlineSt = nodeSyncStatus('2026-12-04T08:12:17.970Z', now);
  assert.equal(offlineSt.online, false);
  assert.equal(offlineSt.state, 'offline');
  assert.equal(offlineSt.label, '离线');
  assert.ok(offlineSt.detail.includes('4 天前'));

  const unknownSt = nodeSyncStatus('', now);
  assert.equal(unknownSt.online, false);
  assert.equal(unknownSt.state, 'unknown');
  assert.equal(unknownSt.label, '未同步');

  const peers = [
    { label: '数据机 win-pc', url: 'node:win-pc', last_sync: '2026-12-08T15:49:00.000Z' },
    { label: '数据机 rubrics', url: 'node:rubrics', last_sync: '2026-12-04T08:12:17.970Z' },
  ];
  setPeerInfos(peers);
  assert.equal(peerLastSync('node:win-pc'), '2026-12-08T15:49:00.000Z');
  registerPeerSnapshot(
    { topics: [{ key: 'w-1', kind: 'topic', workspace: 'Windows 调试', state: '做完', title: 'W' }], projects: [], questions: [], synced_at: '2026-12-08T15:49:50.000Z' },
    peers[0],
  );
  assert.equal(peerLastSync('node:win-pc'), '2026-12-08T15:49:50.000Z');

  // 主节点会话
  const localInfo = topicNodeInfo({ key: 'local-1' }, peers);
  assert.deepEqual(localInfo, { isPeer: false, nodeId: '', label: '主节点' });
  assert.equal(displayWorkspaceForNode('covey', localInfo), 'covey');

  // 已登记副节点会话
  const winInfo = topicNodeInfo({ key: 'w-1' }, peers);
  assert.equal(winInfo.isPeer, true);
  assert.equal(winInfo.nodeId, 'win-pc');
  assert.equal(winInfo.label, '数据机 win-pc');
  assert.equal(displayWorkspaceForNode('数据机 win-pc / Windows 调试', winInfo), 'Windows 调试');

  // 直达链接仅带 topic.node 的副节点会话
  const rubricsInfo = topicNodeInfo({ key: 'r-direct', node: 'rubrics' }, peers);
  assert.equal(rubricsInfo.isPeer, true);
  assert.equal(rubricsInfo.nodeId, 'rubrics');
  assert.equal(rubricsInfo.label, '数据机 rubrics');
  assert.equal(displayWorkspaceForNode('数据机 rubrics', rubricsInfo), 'workspace');

  // peers 尚未拉到时按 node 兜底
  const fallbackInfo = topicNodeInfo({ key: 'x-direct', node: 'gpu-1' }, []);
  assert.equal(fallbackInfo.isPeer, true);
  assert.equal(fallbackInfo.label, '数据机 gpu-1');
});

test('新建会话机器节点选择：列出主节点与全部副节点（含离线节点）并按节点切换工作区与发件目标', () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/launch.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const nowIso = new Date().toISOString();
  const oldIso = '2026-12-04T08:12:17.970Z';
  const peers = [
    { url: 'node:win-pc', label: '数据机 win-pc', last_sync: nowIso },
    { url: 'node:rubrics', label: '数据机 rubrics', last_sync: oldIso },
  ];
  const mkLaunch = (wsName) => ({
    data: {
      launch: {
        models: [{ key: 'm1', label: 'Model 1', harness: 'codex', harness_title: 'Codex', provider: 'p', provider_title: 'P', work_modes: [], budgets: [{ value: 'medium', text: '中' }], start_budget: 'medium', redaction: false }],
        preselect: { workspace: wsName, model: 'm1', effort: 'medium', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: wsName, device: '', harnesses: ['codex'] }],
        run_modes: [{ value: 'direct', text: '原目录' }],
      },
    },
  });
  const peerSettings = {
    'node:win-pc': mkLaunch('Windows 调试'),
    'node:rubrics': null, // 模拟离线且无配置
  };
  const calls = [];
  const deps = {
    react: { useState: (v) => [v, () => {}], useEffect: () => {}, useRef: (v) => ({ current: v }), useSyncExternalStore: (_, get) => get() },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': {
      disambiguatePeers,
      displayWorkspaceForNode,
      LOCAL_NODE_LABEL,
      LOCAL_NODE_PICKER_LABEL,
      mergeLaunchWorkspacesMulti,
      nodeSyncStatus,
      normalizePeerLaunchData,
      peerForWorkspace,
      peerLastSync,
      peerUrlForTopic,
      rawPeerWorkspace,
    },
    '@client/src/hooks/use-workbench': {
      usePeers: () => peers,
      useSettings: () => ({ data: mkLaunch('covey') }),
      useSnapshot: () => ({ data: { synced_at: nowIso } }),
      useAllPeerSettings: () => ({ data: peerSettings }),
      newOpId: () => 'op-node-pick',
    },
    './lib': { pref: (_, v) => v },
    './opWords': {},
    './sendOp': {
      sendOp: (body, _a, _b, _c, url) => {
        calls.push({ target: url ?? 'main', workspace: body.payload.workspace });
        return new Promise(() => {});
      },
    },
  };
  const mod = {};
  new Function('exports', 'require', js)(mod, (k) => deps[k]);

  let box = mod.useLaunchBox();
  // 默认选中主节点，nodes 包含主节点 + win-pc(在线) + rubrics(离线)
  assert.equal(box.selectedNodeKey, 'local');
  assert.equal(box.selectedNodeLabel, '主节点');
  assert.deepEqual(
    box.nodes.map((n) => ({ key: n.key, online: n.online, available: n.available })),
    [
      { key: 'local', online: true, available: true },
      { key: 'node:win-pc', online: true, available: true },
      { key: 'node:rubrics', online: false, available: false },
    ],
  );
  assert.deepEqual(box.activeWorkspaces.map((w) => w.name), ['covey']);

  // 切换到副节点 win-pc：工作区切为 win-pc 的工作区，摘要带节点名且工作区不重复前缀
  box.selectNode('node:win-pc');
  box = mod.useLaunchBox();
  assert.equal(box.selectedNodeKey, 'node:win-pc');
  assert.equal(box.peerUrl, 'node:win-pc');
  assert.deepEqual(box.activeWorkspaces.map((w) => w.name), ['数据机 win-pc / Windows 调试']);
  const tags = mod.summaryTags(box.data, box.sel, box.selectedNodeLabel);
  assert.equal(tags[0], '数据机 win-pc');
  assert.ok(tags.includes('Windows 调试'));
  box.send('run on win-pc', () => {});
  assert.deepEqual(calls, [{ target: 'node:win-pc', workspace: 'Windows 调试' }]);

  // 切换到离线/无配置的副节点 rubrics：给出明确提示且阻止误发
  box.selectNode('node:rubrics');
  box = mod.useLaunchBox();
  assert.equal(box.selectedNodeKey, 'node:rubrics');
  assert.ok(box.nodeHint && box.nodeHint.includes('数据机 rubrics'));
  box.send('should-block', () => {});
  assert.equal(calls.length, 1);

  // 切回主节点
  box.selectNode(null);
  box = mod.useLaunchBox();
  assert.equal(box.selectedNodeKey, 'local');
  assert.equal(box.peerUrl, undefined);
  assert.deepEqual(box.activeWorkspaces.map((w) => w.name), ['covey']);
});

test('T244 复核回归 1+2：切到离线无配置节点后改思考预算不改目标机器，且等待回执期间重选节点不重复入队', () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/launch.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const nowIso = new Date().toISOString();
  const oldIso = '2026-12-04T08:12:17.970Z';
  const peers = [
    { url: 'node:win-pc', label: '数据机 win-pc', last_sync: nowIso },
    { url: 'node:rubrics', label: '数据机 rubrics', last_sync: oldIso },
  ];
  const mkLaunch = (wsName) => ({
    data: {
      launch: {
        models: [
          {
            key: 'm1',
            label: 'Model 1',
            harness: 'codex',
            harness_title: 'Codex',
            provider: 'p',
            provider_title: 'P',
            work_modes: [],
            budgets: [{ value: 'medium', text: '中' }, { value: 'high', text: '高' }],
            start_budget: 'medium',
            redaction: false,
          },
        ],
        preselect: { workspace: wsName, model: 'm1', effort: 'medium', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: wsName, device: '', harnesses: ['codex'] }],
        run_modes: [{ value: 'direct', text: '原目录' }],
      },
    },
  });
  // 有状态的 useState 模拟，完整复现 phase 变更
  const states = [];
  let hookIdx = 0;
  const calls = [];
  const deps = {
    react: {
      useState: (init) => {
        const i = hookIdx++;
        if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
        return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
      },
      useEffect: () => {},
      useRef: (v) => ({ current: v }),
      useSyncExternalStore: (_, get) => get(),
    },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': {
      disambiguatePeers,
      displayWorkspaceForNode,
      LOCAL_NODE_LABEL,
      LOCAL_NODE_PICKER_LABEL,
      mergeLaunchWorkspacesMulti,
      nodeSyncStatus,
      normalizePeerLaunchData,
      peerForWorkspace,
      peerLastSync,
      peerUrlForTopic,
      rawPeerWorkspace,
    },
    '@client/src/hooks/use-workbench': {
      usePeers: () => peers,
      useSettings: () => ({ data: mkLaunch('covey') }),
      useSnapshot: () => ({ data: { synced_at: nowIso, local_synced_at: nowIso } }),
      useAllPeerSettings: () => ({ data: { 'node:win-pc': mkLaunch('windows-qa'), 'node:rubrics': null } }),
      newOpId: () => `op-${calls.length + 1}`,
    },
    './lib': { pref: (_, v) => v },
    './opWords': {},
    './sendOp': {
      sendOp: (body, _a, _b, _c, url) => {
        calls.push({ op_id: body.op_id, target: url ?? 'main', workspace: body.payload.workspace });
        return new Promise(() => {}); // 模拟等待回执
      },
    },
  };
  const mod = {};
  new Function('exports', 'require', js)(mod, (k) => deps[k]);
  const render = () => {
    hookIdx = 0;
    return mod.useLaunchBox();
  };

  // 1) 从 win-pc 切到离线无配置的 rubrics，改思考预算为 high，绝不能切回 win-pc 或错投
  let box = render();
  box.selectNode('node:win-pc');
  box = render();
  assert.equal(box.selectedNodeKey, 'node:win-pc');

  box.selectNode('node:rubrics');
  box = render();
  assert.equal(box.selectedNodeKey, 'node:rubrics');
  assert.equal(box.peerUrl, 'node:rubrics');

  box.edit((_d, s) => ({ ...s, effort: 'high' }));
  box = render();
  assert.equal(box.selectedNodeKey, 'node:rubrics');
  assert.equal(box.peerUrl, 'node:rubrics');
  assert.equal(box.sel.effort, 'high');
  box.send('must-not-route-to-win-pc', () => {});
  assert.equal(calls.length, 0);

  // 2) 切回 win-pc 发送一次进入 sending，等待回执期间再次点击 win-pc 或切节点均不得重置 phase 或重复入队
  box.selectNode('node:win-pc');
  box = render();
  assert.equal(box.selectedNodeKey, 'node:win-pc');
  box.send('single-launch', () => {});
  box = render();
  assert.equal(box.phase, 'sending');
  assert.equal(calls.length, 1);

  box.selectNode('node:win-pc');
  box = render();
  assert.equal(box.phase, 'sending');
  assert.equal(box.selectedNodeKey, 'node:win-pc');

  box.selectNode(null);
  box = render();
  assert.equal(box.phase, 'sending');
  assert.equal(box.selectedNodeKey, 'node:win-pc');

  box.send('single-launch', () => {});
  assert.equal(calls.length, 1);
});

test('T244 复核回归 3：主节点离线而副节点在线时，主节点严格取 local_synced_at 不借用副节点心跳', () => {
  resetPeerRegistry();
  const now = Date.now();
  const localOldIso = new Date(now - 60 * 60_000).toISOString();
  const winFreshIso = new Date(now - 5_000).toISOString();
  const rubricsOldIso = new Date(now - 10 * 60_000).toISOString();
  const winPeer = { url: 'node:win-pc', label: '数据机 win-pc', last_sync: winFreshIso };
  const rubricsPeer = { url: 'node:rubrics', label: '数据机 rubrics', last_sync: rubricsOldIso };
  const merged = mergeSnapshotsMulti(
    { synced_at: localOldIso, butler_key: 'b', projects: [], topics: [], questions: [] },
    [
      { peer: winPeer, snap: { synced_at: winFreshIso, butler_key: null, projects: [], topics: [], questions: [] } },
      { peer: rubricsPeer, snap: { synced_at: rubricsOldIso, butler_key: null, projects: [], topics: [], questions: [] } },
    ],
  );
  // 合并快照的 synced_at 是最新心跳，但 local_synced_at 保留主节点自己的 60 分钟前时间
  assert.equal(merged.synced_at, winFreshIso);
  assert.equal(merged.local_synced_at, localOldIso);

  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/launch.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const mkLaunch = (wsName) => ({
    data: {
      launch: {
        models: [{ key: 'm1', label: 'M1', harness: 'codex', harness_title: 'Codex', provider: 'p', provider_title: 'P', work_modes: [], budgets: [], start_budget: '', redaction: false }],
        preselect: { workspace: wsName, model: 'm1', effort: '', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: wsName, device: '', harnesses: ['codex'] }],
        run_modes: [{ value: 'direct', text: '原目录' }],
      },
    },
  });
  const mod = {};
  new Function('exports', 'require', js)(mod, (k) => ({
    react: { useState: (v) => [v, () => {}], useEffect: () => {}, useRef: (v) => ({ current: v }), useSyncExternalStore: (_, get) => get() },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': {
      disambiguatePeers,
      displayWorkspaceForNode,
      LOCAL_NODE_LABEL,
      LOCAL_NODE_PICKER_LABEL,
      mergeLaunchWorkspacesMulti,
      nodeSyncStatus,
      normalizePeerLaunchData,
      peerForWorkspace,
      peerLastSync,
      peerUrlForTopic,
      rawPeerWorkspace,
    },
    '@client/src/hooks/use-workbench': {
      usePeers: () => [winPeer, rubricsPeer],
      useSettings: () => ({ data: mkLaunch('covey') }),
      useSnapshot: () => ({ data: merged }),
      useAllPeerSettings: () => ({ data: { 'node:win-pc': mkLaunch('win'), 'node:rubrics': mkLaunch('ws') } }),
      newOpId: () => 'op-hb',
    },
    './lib': { pref: (_, v) => v },
    './opWords': {},
    './sendOp': { sendOp: () => new Promise(() => {}) },
  }[k]));

  const box = mod.useLaunchBox();
  assert.deepEqual(
    box.nodes.map((n) => ({ key: n.key, online: n.online, status: n.statusLabel })),
    [
      { key: 'local', online: false, status: '离线' },
      { key: 'node:win-pc', online: true, status: '在线' },
      { key: 'node:rubrics', online: false, status: '离线' },
    ],
  );
});

test('T244 复核回归 4：直达新节点会话在快照缺行时兜底使用 turns.topic 渲染桌面与手机页头机名', () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/TopicPage.tsx'), 'utf8');
  const js = ts.transpileModule(src, {
    fileName: 'TopicPage.tsx',
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;

  const HeadSym = Symbol('Head');
  const jsx = (type, props) => ({ type, props });
  const FragmentSym = Symbol('Fragment');
  let isDesktop = true;
  let sourceNode = 'new-peer';
  const mod = {};
  new Function('exports', 'require', js)(mod, (k) => ({
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: FragmentSym },
    react: {
      default: {},
      useEffect: () => {},
      useRef: (v) => ({ current: v }),
      useState: (v) => [v, () => {}],
    },
    'react-router-dom': { useNavigate: () => () => {}, useParams: () => ({ key: 'np-topic-1' }) },
    'lucide-react': { Archive: 'i', ArchiveRestore: 'i', PanelRight: 'i', Pencil: 'i', Server: 'i', Share2: 'i', Terminal: 'i' },
    sonner: { toast: { message: () => {}, error: () => {} } },
    '@client/src/api/peer': { displayWorkspaceForNode, topicNodeInfo },
    '@client/src/hooks/use-breakpoint': { useIsDesktop: () => isDesktop },
    '@client/src/hooks/use-workbench': {
      useArchiveTopic: () => ({ isPending: false, mutate: () => {} }),
      usePeers: () => [], // 标签页打开时尚未发现 new-peer
      useSettings: () => ({ data: { data: { launch: { workspaces: [{ name: 'workspace', exec_node: 'remote' }] } } } }),
      useRenameTopic: () => ({ isPending: false, mutate: () => {} }),
      useSnapshot: () => ({ data: { synced_at: null, butler_key: null, projects: [], topics: [], questions: [] } }),
      useTurns: () => ({
        data: {
          topic: { key: 'np-topic-1', kind: 'topic', number: 9, title: '新节点直达', state: '做完', harness: 'agy', node: sourceNode, workspace: 'workspace', round: 1 },
          turns: [],
          question: null,
          outbox: [],
        },
      }),
    },
    '@client/src/lib/workbench-format': { errorText: String, shortTime: () => '' },
    './Conversation': { Conversation: 'Conversation' },
    './workspaceView': workspaceView,
    './Head': { Head: HeadSym },
    './store': { setTopicRail: () => {}, useUi: () => ({ topicRail: '' }) },
    './MarqueeTitle': { MarqueeTitle: 'MarqueeTitle' },
    './ui': { Pill: 'Pill' },
    './lib': { engineText: () => '', harnessName: () => 'Codex', isRunning: () => false, isWaiting: () => false, toneOf: () => 'done', toneWord: () => '做完' },
    './subagentWords': { liveSubagents: () => 0, onlySubagents: () => false },
    './TopicOverview': { MobileStatus: 'MobileStatus', ProgressRail: 'ProgressRail', TopicOverview: 'TopicOverview' },
    './StuckBanner': { TopicStuckBanner: 'TopicStuckBanner' },
    './WorkerFailoverBar': { WorkerFailoverBar: 'WorkerFailoverBar' },
    './stuckLook': { isTopicStuck: () => false },
    './V34Bits': { RevisitBanner: 'RevisitBanner' },
    './RoleAvatar': { TopicBadge: 'TopicBadge' },
    './topicText': { lastAgent: () => undefined, listTone: () => 'done', stopPressing: () => false },
    './ProjectJoin': { MoveToProjectButton: 'MoveToProjectButton', MoveToProjectSheet: 'MoveToProjectSheet' },
    './PinBits': { PinButton: 'PinButton', useCanPin: () => false },
    '@client/src/data/topicPins': { isPinned: () => false },
    './terminalLogic': { normalizeCwd: (v) => String(v || '').trim(), terminalCapabilityOf: () => null },
    './terminalStore': {
      toggleTerminal: () => {},
      useTerminalUi: () => ({ open: false, maximized: false, height: 360, cwd: '', topicKey: '', sessionId: '', sessionCwd: '', connState: 'idle' }),
    },
  }[k]));

  const findHeadProps = (node) => {
    if (!node || typeof node !== 'object') return null;
    if (node.type === HeadSym) return node.props;
    if (typeof node.type === 'function') return findHeadProps(node.type(node.props));
    const ch = node.props?.children;
    if (Array.isArray(ch)) {
      for (const c of ch) {
        const hit = findHeadProps(c);
        if (hit) return hit;
      }
    } else if (ch) {
      return findHeadProps(ch);
    }
    return null;
  };
  const collectText = (node) => {
    if (node == null || typeof node === 'boolean') return '';
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (Array.isArray(node)) return node.map(collectText).join(' ');
    if (typeof node === 'object') return collectText(node.props?.children);
    return '';
  };

  // 桌面端：页头不提前返回「话题」，badge 内明确包含「数据机 new-peer」
  isDesktop = true;
  const deskHead = findHeadProps(mod.default());
  assert.ok(deskHead, '桌面端应渲染 Head');
  assert.ok(collectText(deskHead.badge).includes('数据机 new-peer'), `桌面端 badge 应含机名，实际: ${collectText(deskHead.badge)}`);

  // 手机端：页头 sub 包含「数据机 new-peer」
  isDesktop = false;
  const mobHead = findHeadProps(mod.default());
  assert.ok(mobHead, '手机端应渲染 Head');
  assert.ok(String(mobHead.sub ?? '').includes('数据机 new-peer'), `手机端 sub 应含机名，实际: ${mobHead.sub}`);
  assert.ok(!mobHead.sub.includes('远端执行'));
  sourceNode = '';
  assert.match(findHeadProps(mod.default()).sub, /模型在主节点 · 远端执行 remote/);
  isDesktop = true;
  assert.match(collectText(findHeadProps(mod.default()).badge), /模型在主节点 · 远端执行 remote/);
});

test('T244 #4648 回归 1：副节点从无配置恢复同步后自动回填默认工作区，保留用户选定的机器/模型/预算并成功开题', () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/cv/launch.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const nowIso = new Date().toISOString();
  const peers = [
    { url: 'node:win-pc', label: '数据机 win-pc', last_sync: nowIso },
    { url: 'node:rubrics', label: '数据机 rubrics', last_sync: nowIso },
  ];
  const models = [
    {
      key: 'm1',
      label: 'Model 1',
      harness: 'codex',
      harness_title: 'Codex',
      provider: 'p',
      provider_title: 'P',
      work_modes: [],
      budgets: [{ value: 'medium', text: '中' }, { value: 'high', text: '高' }],
      start_budget: 'medium',
      redaction: false,
    },
    {
      key: 'm2',
      label: 'Model 2',
      harness: 'codex',
      harness_title: 'Codex',
      provider: 'p',
      provider_title: 'P',
      work_modes: [],
      budgets: [{ value: 'medium', text: '中' }, { value: 'high', text: '高' }],
      start_budget: 'medium',
      redaction: false,
    },
  ];
  const mkLaunch = (wsName) => ({
    data: {
      launch: {
        models,
        preselect: { workspace: wsName, model: 'm1', effort: 'medium', work_mode: '', redaction: 'off', run_mode: 'direct' },
        workspaces: [{ name: wsName, device: '', harnesses: ['codex'] }],
        run_modes: [{ value: 'direct', text: '原目录' }],
      },
    },
  });
  const peerSettings = {
    'node:win-pc': mkLaunch('windows-qa'),
    'node:rubrics': null, // 初始无配置
  };
  const states = [];
  let hookIdx = 0;
  const calls = [];
  const deps = {
    react: {
      useState: (init) => {
        const i = hookIdx++;
        if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
        return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
      },
      useEffect: () => {},
      useRef: (v) => ({ current: v }),
      useSyncExternalStore: (_, get) => get(),
    },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': {
      disambiguatePeers,
      displayWorkspaceForNode,
      LOCAL_NODE_LABEL,
      LOCAL_NODE_PICKER_LABEL,
      mergeLaunchWorkspacesMulti,
      nodeSyncStatus,
      normalizePeerLaunchData,
      peerForWorkspace,
      peerLastSync,
      peerUrlForTopic,
      rawPeerWorkspace,
    },
    '@client/src/hooks/use-workbench': {
      usePeers: () => peers,
      useSettings: () => ({ data: mkLaunch('covey') }),
      useSnapshot: () => ({ data: { synced_at: nowIso, local_synced_at: nowIso } }),
      useAllPeerSettings: () => ({ data: peerSettings }),
      newOpId: () => `op-recover-${calls.length + 1}`,
    },
    './lib': { pref: (_, v) => v },
    './opWords': {},
    './sendOp': {
      sendOp: (body, _a, _b, _c, url) => {
        calls.push({ target: url ?? 'main', workspace: body.payload.workspace, model: body.payload.model, effort: body.payload.effort });
        return new Promise(() => {});
      },
    },
  };
  const mod = {};
  new Function('exports', 'require', js)(mod, (k) => deps[k]);
  const render = () => {
    hookIdx = 0;
    return mod.useLaunchBox();
  };

  let box = render();
  box.selectNode('node:win-pc');
  box = render();
  box.selectNode('node:rubrics');
  box = render();
  // 在无配置阶段切模型 m2 与预算 high
  box.edit((d, s) => mod.pickModel(d, s, 'm2'));
  box = render();
  box.edit((_d, s) => ({ ...s, effort: 'high' }));
  box = render();
  assert.equal(box.selectedNodeKey, 'node:rubrics');
  assert.equal(box.sel.workspace, '');
  box.send('blocked-before-recover', () => {});
  assert.equal(calls.length, 0);

  // rubrics 恢复同步配置（唯一默认工作区 rubrics-qa）
  peerSettings['node:rubrics'] = mkLaunch('rubrics-qa');
  box = render();
  assert.equal(box.selectedNodeKey, 'node:rubrics');
  assert.equal(box.sel.workspace, '数据机 rubrics / rubrics-qa');
  assert.equal(box.sel.model, 'm2');
  assert.equal(box.sel.effort, 'high');

  box.send('launch-after-recover', () => {});
  assert.deepEqual(calls, [{ target: 'node:rubrics', workspace: 'rubrics-qa', model: 'm2', effort: 'high' }]);
});

test('T244 #4648 回归 2：同标签页直达新节点刷新 /api/me 拿到配置机名，且默认名场景下首次与二次轮询工作区严格一致', async () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/api/workbench.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;

  let mePayload = { name: 'owner', peers: [{ label: '数据机 win-pc', url: 'node:win-pc' }] };
  let meCalls = 0;
  const axiosForBackend = async (cfg) => {
    if (cfg.url === '/api/me') {
      meCalls += 1;
      return { data: mePayload };
    }
    if (cfg.url === '/api/topics/np-1/turns') {
      return {
        data: {
          topic: { key: 'np-1', kind: 'topic', title: '新节点', state: '做完', node: 'new-peer', workspace: 'late-ws', round: 1 },
          turns: [{ key: 't1', seq: 1, role: 'agent', status: 'done', body: 'ok' }],
          question: null,
          outbox: [],
        },
      };
    }
    if (cfg.url === '/api/topics/up-1/turns') {
      return {
        data: {
          topic: { key: 'up-1', kind: 'topic', title: '未知节点', state: '做完', node: 'unknown-peer', workspace: 'late-ws', round: 1 },
          turns: [{ key: 't1', seq: 1, role: 'agent', status: 'done', body: 'ok' }],
          question: null,
          outbox: [],
        },
      };
    }
    throw new Error(`unexpected url: ${cfg.url}`);
  };

  const wb = {};
  new Function('exports', 'require', js)(wb, (k) => ({
    '@lark-apaas/client-toolkit/utils/getAxiosForBackend': { axiosForBackend },
    './peer': {
      fallbackPeerInfo,
      getPeerByUrl,
      getPeerInfo,
      getPeerInfos,
      mergeSearchHitsMulti,
      mergeSnapshotsMulti,
      mergeStatsMulti,
      peersOfMe,
      peerUrlForImage,
      peerUrlForOp: () => undefined,
      peerUrlForSubagent,
      peerUrlForTopic,
      peerUrlForUpload: () => undefined,
      registerPeerOp: () => {},
      registerPeerSnapshot,
      registerPeerSubagent,
      registerPeerTopic,
      registerPeerTurns,
      registerPeerUpload: () => {},
      setPeerInfos,
    },
    '@client/src/cv/webBuild': { buildHeader: () => ({}), noteServed: () => {} },
  }[k]));

  // 1) 标签页先加载旧节点清单
  await wb.fetchMe();
  assert.equal(meCalls, 1);

  // 2) 后端新接入 new-peer（带配置名「新接入评测机」），同标签页直达 np-1
  mePayload = {
    name: 'owner',
    peers: [
      { label: '新接入评测机', url: 'node:new-peer' },
      { label: '数据机 win-pc', url: 'node:win-pc' },
    ],
  };
  const firstNamed = await wb.fetchTurns('np-1', null);
  assert.equal(meCalls, 2);
  assert.equal(wb.getLatestMe().peers[0].label, '新接入评测机');
  assert.equal(firstNamed.topic.workspace, '新接入评测机 / late-ws');
  const nodeA = topicNodeInfo(firstNamed.topic);
  assert.equal(nodeA.label, '新接入评测机');
  assert.equal(displayWorkspaceForNode(firstNamed.topic.workspace, nodeA), 'late-ws');

  // 二次轮询 np-1：名称与工作区完全一致
  const secondNamed = await wb.fetchTurns('np-1', 1);
  assert.equal(secondNamed.topic.workspace, '新接入评测机 / late-ws');
  assert.equal(displayWorkspaceForNode(secondNamed.topic.workspace, topicNodeInfo(secondNamed.topic)), 'late-ws');

  // 3) 服务端 /api/me 暂未包含 unknown-peer（默认名场景）：首次与二次轮询均使用「数据机 unknown-peer」，不出现「数据机 / late-ws」
  const firstFallback = await wb.fetchTurns('up-1', null);
  assert.equal(firstFallback.topic.workspace, '数据机 unknown-peer / late-ws');
  assert.equal(displayWorkspaceForNode(firstFallback.topic.workspace, topicNodeInfo(firstFallback.topic)), 'late-ws');

  const secondFallback = await wb.fetchTurns('up-1', 1);
  assert.equal(secondFallback.topic.workspace, '数据机 unknown-peer / late-ws');
  assert.equal(displayWorkspaceForNode(secondFallback.topic.workspace, topicNodeInfo(secondFallback.topic)), 'late-ws');
});

test('T244 #4668 回归：节点清单稳定后空闲轮询 fetchMerged 不因结构共享引用差异重复失效 PEER_SETTINGS_KEY', async () => {
  resetPeerRegistry();
  const webRoot = path.resolve(import.meta.dirname, '..');
  const ts = createRequire(path.join(webRoot, 'package.json'))('typescript');
  const src = fs.readFileSync(path.join(webRoot, 'client/src/hooks/use-workbench.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;

  let latestMe = { name: 'owner', peers: [{ label: '数据机 win-pc', url: 'node:win-pc' }] };
  const hooks = {};
  new Function('exports', 'require', js)(hooks, (k) => ({
    '@tanstack/react-query': { keepPreviousData: () => {}, useMutation: () => {}, useQuery: () => {}, useQueryClient: () => ({}) },
    react: { useEffect: () => {}, useMemo: (f) => f(), useRef: (v) => ({ current: v }) },
    '@client/src/api/workbench': {
      fetchAllPeerSettings: async () => ({}),
      fetchMe: async () => latestMe,
      fetchReport: async () => ({}),
      fetchRoom: async () => ({}),
      fetchSearch: async () => [],
      fetchSettings: async () => null,
      fetchStats: async () => ({}),
      fetchSubagent: async () => ({}),
      fetchTidy: async () => null,
      fetchSnapshot: async () => ({}),
      fetchTurns: async () => ({
        topic: { key: 't-idle', kind: 'topic', title: 'Idle', state: '做完', round: 1, node: 'new-peer', workspace: '新接入评测机 / late-ws' },
        turns: [{ key: 'turn-1', seq: 1, role: 'agent', status: 'done', body: 'ok' }],
        question: null,
        outbox: [],
      }),
      fetchUsage: async () => null,
      getLatestMe: () => latestMe,
      isActionBurstWindow: () => false,
      postOutbox: async () => ({}),
      postTopicArchive: async () => ({}),
      postTopicTitle: async () => ({}),
      ROOM_FIRST: 40,
    },
    '@client/src/api/peer': { isPeerTopic, peersOfMe, peerUrlForTopic },
    '@client/src/cv/collab': { mergeCollabs: (a, b) => b ?? a },
    '@client/src/cv/pollPlan': { ASIDE_TURNS_MS: 10000, subagentPollMs: () => 2500 },
    '@client/src/cv/joinPlan': { applyPendingJoins: (x) => x },
    '@client/src/cv/projectData': { askCounts: () => ({ waiting: 0, stopped: 0, stuck: 0 }), asks: () => [] },
    '@client/src/data/roomFloor': { mergeOlderRoom: (x) => x, mergeRoomResponse: (x) => x, mergeTopicTurns: (_p, n) => n, olderRoomBefore: () => null },
    '@client/src/cv/sendOp': { trackOp: () => {}, waitOutbox: async () => ({}) },
  }[k]));

  // 模拟 React Query 结构共享：每次 setQueryData 都存一份克隆对象（引用永远 !== latestMe）
  const cache = new Map();
  let setMeCalls = 0;
  const invalidated = [];
  const keyStr = (qk) => JSON.stringify(qk);
  cache.set(keyStr(hooks.ME_KEY), structuredClone(latestMe));
  const qc = {
    getQueryData: (qk) => cache.get(keyStr(qk)),
    setQueryData: (qk, val) => {
      if (keyStr(qk) === keyStr(hooks.ME_KEY)) setMeCalls += 1;
      cache.set(keyStr(qk), structuredClone(val));
    },
    invalidateQueries: ({ queryKey }) => {
      invalidated.push(keyStr(queryKey));
    },
  };

  // 1) 初始稳定态：即使 cachedMe 与 latestMe 引用不同，也不触发 setQueryData 或 invalidateQueries
  await hooks.fetchMerged(qc, 't-idle');
  assert.equal(setMeCalls, 0);
  assert.equal(invalidated.length, 0);

  // 2) 新节点接入导致 /api/me 清单变化：仅触发 1 次 ME_KEY 更新与 1 次 PEER_SETTINGS_KEY 失效
  latestMe = {
    name: 'owner',
    peers: [
      { label: '新接入评测机', url: 'node:new-peer' },
      { label: '数据机 win-pc', url: 'node:win-pc' },
    ],
  };
  await hooks.fetchMerged(qc, 't-idle');
  assert.equal(setMeCalls, 1);
  assert.deepEqual(invalidated, [keyStr(hooks.PEER_SETTINGS_KEY)]);

  // 3) 清单稳定后连续 4 轮空闲详情轮询（引用仍不同）：0 次重复更新、0 次设置失效
  for (let i = 0; i < 4; i += 1) {
    await hooks.fetchMerged(qc, 't-idle');
  }
  assert.equal(setMeCalls, 1);
  assert.equal(invalidated.length, 1);
});
