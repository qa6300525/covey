// 专项按负责人合并成一条「有结果」：专项里有话题正常做完还没看时（Covey 把负责人的 unseen 推成 true），网页桌面看板、
// 手机消息大厅「有结果」筛选与底栏角标、话题页「有结果」都数它一条，专项里另有话题在跑、负责人在等你也照样算；
// 点进专项页（发 seen）先乐观记为看过。跑：npm run test:project-results
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveTopicView } from '../shared/topicView.ts';
import { selectTopicView, selectUnreadResults } from '../client/src/cv/topicSelectors.ts';
import { buildMobileLobby, computeMobileBoardCounts } from '../client/src/cv/mobileLobby.ts';
import { asks } from '../client/src/cv/projectData.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';
import { makeSeenIntent, withSeenIntents } from '../client/src/data/topicSeen.ts';

const NOW = 1_760_000_000;
const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

/** 两个专项：p-run 的负责人在跑、T12 做完没看、T13 还在跑；p-ask 的负责人在等你、T21 做完没看；另有一个独立话题 T30 做完没看 */
function sampleSnap({ runUnseen = true, askUnseen = true } = {}) {
  return {
    synced_at: new Date(NOW * 1000).toISOString(),
    butler_key: 'butler-1',
    projects: [
      { key: 'p-run', title: '推理服务扩缩容', status: '进行中', avatar: 'fox', updated_at: NOW - 100, lead_topic_key: 'lead-run' },
      { key: 'p-ask', title: '账号体系改版', status: '进行中', avatar: 'owl', updated_at: NOW - 200, lead_topic_key: 'lead-ask' },
    ],
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: NOW - 60, latest: '' },
      { key: 'lead-run', kind: 'lead', number: null, project_key: 'p-run', title: '负责人', tone: 'running', unseen: runUnseen, updated_at: NOW - 30,
        latest: '正在派活', view: { tone: 'running', group: 'running', pressing: false, live: true, unread_result: runUnseen, sort_key: 3 },
        running: { step_label: '派活', step_kind: 'tool', plan_done: 1, plan_total: 3, started_at: NOW - 90 } },
      { key: 'lead-ask', kind: 'lead', number: null, project_key: 'p-ask', title: '负责人', tone: 'waiting', unseen: askUnseen, updated_at: NOW - 40,
        latest: '要你定方向', view: { tone: 'waiting', group: 'act', pressing: true, live: true, unread_result: askUnseen, sort_key: 0 } },
      { key: 't-12', kind: 'topic', number: 12, project_key: 'p-run', title: '双机并发实测', tone: 'done', board: 'result', unseen: false, updated_at: NOW - 300, latest: '实测完成' },
      { key: 't-13', kind: 'topic', number: 13, project_key: 'p-run', title: '扩容脚本', tone: 'running', updated_at: NOW - 20, latest: '在跑',
        running: { step_label: '跑脚本', step_kind: 'tool', plan_done: 1, plan_total: 2, started_at: NOW - 50 } },
      { key: 't-21', kind: 'topic', number: 21, project_key: 'p-ask', title: '梳理改动清单', tone: 'done', board: 'result', unseen: false, updated_at: NOW - 400, latest: '清单写好' },
      { key: 't-30', kind: 'topic', number: 30, title: '独立排查', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 500, latest: '查清了' },
    ],
    questions: [
      { key: 'q-ask', topic_key: 'lead-ask', token: 'tok-ask', state: 'open', questions: [{ id: 'a', question: '先做哪个？', options: [{ label: 'A' }, { label: 'B' }] }] },
    ],
  };
}

const keys = (list) => list.map((t) => t.key).sort();

test('负责人的 unseen 就是整个专项的有结果：它自己在跑或等你都算，unseen 为假时不算', () => {
  const snap = sampleSnap();
  const run = snap.topics.find((t) => t.key === 'lead-run');
  assert.equal(resolveTopicView(run).unread_result, true);
  assert.equal(resolveTopicView(run).group, 'running', '负责人自己的分组照旧');
  assert.equal(selectTopicView(run).unreadResult, true);
  assert.equal(selectTopicView(run).doing, true);
  const ask = snap.topics.find((t) => t.key === 'lead-ask');
  assert.equal(selectTopicView(ask, { qKeys: new Set(['lead-ask']) }).unreadResult, true);
  assert.equal(selectTopicView({ ...run, unseen: false }).unreadResult, false);
  assert.deepEqual(keys(selectUnreadResults(snap)), ['lead-ask', 'lead-run', 't-30']);
  assert.deepEqual(keys(selectUnreadResults(sampleSnap({ runUnseen: false, askUnseen: false }))), ['t-30']);
});

test('手机消息大厅、底栏角标与看板：专项各算一条有结果，同时照旧在「要处理」「在做」里', () => {
  const snap = sampleSnap();
  const counts = computeMobileBoardCounts(snap, NOW, true);
  assert.deepEqual(keys(counts.unread), ['lead-ask', 'lead-run', 't-30']);
  assert.equal(counts.unreadResults, 3);
  assert.equal(counts.lobbyUnread, 3, '底栏「消息」角标数同一批');
  assert.ok(counts.waiting.some((t) => t.key === 'lead-ask'), '负责人在等你仍算要处理');
  assert.ok(counts.running.some((t) => t.key === 'lead-run'), '负责人在跑仍算在做');
  const lobby = buildMobileLobby(snap, NOW, true, 'result');
  assert.equal(lobby.filterCounts.result, 3);
  const rows = lobby.feed.filter((x) => x.kind === 'project');
  assert.deepEqual(rows.map((x) => x.project.key).sort(), ['p-ask', 'p-run']);
  const runRow = rows.find((x) => x.project.key === 'p-run');
  assert.equal(runRow.to, '/projects/p-run');
  assert.equal(runRow.preview, 'T12 有结果 · 双机并发实测', '预览写明是哪个话题做完了');
  assert.ok(runRow.unread >= 1);
  assert.ok(lobby.feed.some((x) => x.topic?.key === 't-30'));
  // 记为看过后（unseen 回到 false）专项不再进「有结果」
  const after = buildMobileLobby(sampleSnap({ runUnseen: false, askUnseen: false }), NOW, true, 'result');
  assert.deepEqual(after.feed.filter((x) => x.kind === 'project'), []);
  assert.equal(after.filterCounts.result, 1);
});

test('「有结果」筛选里专项行先说做完的是哪个话题，别的筛选照旧先说子话题在等你', () => {
  const snap = sampleSnap();
  snap.topics.push({ key: 't-14', kind: 'topic', number: 14, project_key: 'p-run', title: '选扩容阈值', tone: 'waiting', updated_at: NOW - 10, latest: '要你定' });
  snap.questions.push({ key: 'q-14', topic_key: 't-14', token: 'tok-14', state: 'open', questions: [{ id: 'a', question: '阈值取多少？', options: [{ label: '80%' }, { label: '90%' }] }] });
  const inResult = buildMobileLobby(snap, NOW, true, 'result').feed.find((x) => x.project?.key === 'p-run');
  assert.equal(inResult.preview, 'T12 有结果 · 双机并发实测');
  const inAll = buildMobileLobby(snap, NOW, true, 'all').feed.find((x) => x.project?.key === 'p-run');
  assert.match(inAll.preview, /T14 等你/u);
});

test('话题页「有结果」：专项一行写专项名和做完的话题，点开进专项页', () => {
  const snap = sampleSnap();
  const found = asks(snap, NOW);
  const view = topicsView(snap, found, [], 'result', '', (t) => t.tone, () => '有结果');
  assert.equal(view.counts.result, 3);
  const rows = view.sections[0].rows;
  const run = rows.find((r) => r.key === 'lead-run');
  assert.equal(run.title, '推理服务扩缩容');
  assert.equal(run.to, '/projects/p-run/chat');
  assert.match(run.sub, /T12 双机并发实测/u);
  assert.equal(run.unseen, true);
});

test('点进专项页的已读意图：负责人也能乐观记为看过，只翻 unseen', () => {
  const snap = sampleSnap();
  const lead = snap.topics.find((t) => t.key === 'lead-run');
  const intent = makeSeenIntent(lead, NOW * 1000);
  assert.ok(intent, '负责人有专项结果没看时能记为看过');
  const merged = withSeenIntents(snap.topics, new Map([['lead-run', intent]]), NOW * 1000 + 10);
  const next = merged.find((t) => t.key === 'lead-run');
  assert.equal(next.unseen, false);
  assert.equal(next.tone, 'running');
  assert.equal(selectTopicView(next).unreadResult, false);
  assert.equal(makeSeenIntent({ ...lead, unseen: false }, NOW * 1000), null);
});

test('专项页进页即记为看过：发 seen 的位置在专项页本身，不进对话组件', () => {
  const page = readFileSync(join(CV, 'ProjectPage.tsx'), 'utf8');
  assert.match(page, /kind: 'seen', topic_key: leadNow\.key/u);
  assert.match(page, /markSeenSent\(leadNow\.key, leadSeenSig\)/u);
});
