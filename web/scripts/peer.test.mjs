import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  disambiguatePeers,
  getPeerByUrl,
  getPeerInfos,
  isPeerTopic,
  isPeerWorkspace,
  mergeLaunchWorkspaces,
  mergeLaunchWorkspacesMulti,
  mergeSearchHits,
  mergeSearchHitsMulti,
  mergeSnapshots,
  mergeSnapshotsMulti,
  mergeStats,
  mergeStatsMulti,
  normalizePeerLaunchData,
  normalizePeerTopic,
  peerForWorkspace,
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
    mergeLaunchWorkspacesMulti,
    normalizePeerLaunchData,
    peerForWorkspace,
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
        useSettings: () => ({ data: hasLocal ? mkSettings() : null }),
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
    mergeLaunchWorkspacesMulti,
    normalizePeerLaunchData,
    peerForWorkspace,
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
      '@client/src/hooks/use-workbench': { usePeers: () => peers, useSettings: getSettings, useAllPeerSettings: () => ({ data: peerSettings }), newOpId: () => 'op-sidebar' },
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
    mergeLaunchWorkspacesMulti,
    normalizePeerLaunchData,
    peerForWorkspace,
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
