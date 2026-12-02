import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  isPeerTopic,
  isPeerWorkspace,
  mergeLaunchWorkspaces,
  mergeSearchHits,
  mergeSnapshots,
  mergeStats,
  normalizePeerLaunchData,
  normalizePeerTopic,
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
