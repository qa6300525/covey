// 群里的话题（v61，client/src/cv/groups.ts；UI 拍板 U36）：侧栏「群聊」一节的分组和数、谁开的、网页能做什么、要你处理不算同事开的。跑：npm run test:groups
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { byMember, groupCount, groupLine, groupName, groupSub, isOutsideTopic, outsideTopicTitle, readonlyWords, sideGroups, starterWords, topicAllows, withGroup } from '../client/src/cv/groups.ts';
import { asks, groupShare } from '../client/src/cv/projectData.ts';
import { saidLabel } from '../client/src/cv/topicText.ts';

const chatA = { key: 'c_aaaaaaaaaa', space: 'team', name: '评测对齐群' };
const chatB = { key: 'c_bbbbbbbbbb', space: 'team', name: '训练平台答疑群' };
const topic = (key, n, tone, extra = {}) => ({ key, kind: 'topic', number: n, title: `话题${n}`, tone, state: tone, unseen: false, latest: '', updated_at: 1000 + n, project_key: null, ...extra });
const mine = topic('g12', 12, 'waiting', { chat: chatA, started_by: { by: 'owner' }, ops: ['seen', 'topic_pin'] });
const run = topic('g11', 11, 'running', { chat: chatA, started_by: { by: 'owner' } });
const theirs = topic('g13', 13, 'waiting', { chat: chatB, started_by: { by: 'member', name: '张三' } });
const plain = topic('p7', 7, 'waiting');
const waits = (t) => t.tone === 'waiting';
const runs = (t) => t.tone === 'running';

test('按群分：同事开的等你不算进群名后面的要紧数；要紧的群在前', () => {
  const gs = sideGroups([theirs, run, mine, plain], waits, () => false, runs, (t) => t.updated_at);
  assert.deepEqual(gs.map((g) => [g.key, g.name, g.topics.map((t) => t.key), g.waiting, g.running]), [
    ['c_aaaaaaaaaa', '评测对齐群', ['g12', 'g11'], 1, 1], ['c_bbbbbbbbbb', '训练平台答疑群', ['g13'], 0, 0]]);
  assert.deepEqual(groupCount(gs[0]), { n: 1, loud: true });
  assert.equal(groupCount(gs[1]), null);
  assert.equal(groupCount({ waiting: 0, stopped: 0, running: 2 }).loud, false);
  assert.equal(groupSub(gs[0], (t) => (t.tone === 'waiting' ? '等你' : '在做'), (t) => waits(t) || runs(t)), 'T12 等你 · T11 在做');
});

test('私聊的话题不分组；群名不知道写“群聊”', () => {
  assert.deepEqual(sideGroups([plain], waits, () => false, runs, (t) => t.updated_at), []);
  assert.equal(groupName({ name: '' }), '群聊');
  assert.equal(groupName(undefined), '群聊');
});

test('谁开的、页头那一行、第二行前面的群名', () => {
  assert.equal(starterWords(mine), '你发起');
  assert.equal(starterWords(theirs), '张三发起');
  assert.equal(starterWords({ chat: chatB, started_by: { by: 'member', name: '' } }), '群成员发起');
  assert.equal(starterWords(plain), '');
  assert.equal(groupLine(theirs), '# 训练平台答疑群 · 张三发起');
  assert.equal(withGroup(mine, '在等你'), '# 评测对齐群 · 在等你');
  assert.equal(withGroup(plain, '在等你'), '在等你');
  assert.ok(byMember(theirs) && !byMember(mine) && !byMember(plain));
});

test('网页能做什么：话题给了 ops 就只认它；没给（私聊的、旧 Covey）都能做', () => {
  assert.ok(topicAllows(mine, 'seen'));
  assert.ok(!topicAllows(mine, 'say'));
  assert.ok(!topicAllows(mine, 'answer'));
  assert.ok(topicAllows(plain, 'say'));
  assert.ok(topicAllows(undefined, 'say'));
});

test('要你处理：同事开的群话题不算；主人在群里开的算，结论带写“（群里 M）”', () => {
  const snap = { topics: [mine, theirs, plain], projects: [], questions: [{ topic_key: 'g13', state: 'open' }] };
  const a = asks(snap, 2000, null);
  assert.deepEqual(a.waiting.map((t) => t.key).sort(), ['g12', 'p7']);
  assert.equal(groupShare(a), 1);
});

test('群里同事说的那一行写他的名字', () => {
  assert.equal(saidLabel({ by: 'member', by_name: '张三' }, false), '张三说');
  assert.equal(saidLabel({ by: 'member', by_name: '' }, false), '群成员说');
  assert.equal(saidLabel({ by: 'member', by_name: '张三' }, true), '张三的回答');
  assert.equal(saidLabel({ by: 'owner' }, false), '你说');
});

test('外部直答话题识别、来源标题与受控只读文案', () => {
  const outsideRunning = topic('ext1', 88, 'running', {
    outside: { title: '产研答疑群' },
    ops: ['seen', 'stop'],
  });
  const outsideViewOnly = topic('ext2', 89, 'idle', {
    outside: {},
    ops: ['seen'],
  });
  assert.equal(isOutsideTopic(outsideRunning), true);
  assert.equal(isOutsideTopic(plain), false);
  assert.equal(outsideTopicTitle(outsideRunning), '产研答疑群');
  assert.equal(outsideTopicTitle(outsideViewOnly), '');
  assert.equal(readonlyWords(outsideRunning), '来自「产研答疑群」的外部直答话题，网页上仅支持查看进度与停止');
  assert.equal(readonlyWords(outsideViewOnly), '来自外部会话的直答话题，网页上仅支持查看进度');
  assert.equal(topicAllows(outsideRunning, 'stop'), true);
  assert.equal(topicAllows(outsideRunning, 'say'), false);
  assert.equal(topicAllows(outsideRunning, 'topic_rename'), false);
  assert.equal(topicAllows(outsideRunning, 'topic_move'), false);
});
