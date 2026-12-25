// 把话题收进专项（project_join）和跨专项移动（project_move）：能不能放、放不了的原因、办成后快照乐观更新、服务端的参数检查、侧栏与专项一览页接线。
// 跑：npm run test:join
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as J from '../client/src/cv/joinPlan.ts';
import { ordinaryProject } from '../client/src/cv/projectData.ts';
import { activeSteward, followedCount, openSteward, stewardChoices } from '../client/src/cv/room.ts';
import * as S from '../server/modules/workbench/workbench.v4.ts';
import { OUTBOX_KINDS } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (name) => readFileSync(join(CV, name), 'utf8');

const topic = (key, more = {}) => ({ key, number: 7, title: '整理账单', kind: 'topic', project_key: null, state: '做完', unseen: false, updated_at: 1, ...more });
const project = (key, more = {}) => ({ key, title: `专项${key}`, status: '在做', status_reason: '', lead_topic_key: `lead-${key}`, topic_keys: [], counts: { topics: 0, waiting: 0, running: 0 }, ...more });
const snap = (topics, projects) => ({ topics, projects, questions: [], butler_key: 'butler' });

test('侧栏只统计普通专项，幕僚长角标不算历史，跟进委托不是话题归入目标', () => {
  const real = project('p', { title: '幕僚长' });
  const active = project('s', { title: '排期', is_steward: true, coordinating: ['p', 'p2'] });
  const paused = { ...active, key: 'paused', status: '收起' };
  const closed = ['做完', '已取消'].map((status) => ({ ...active, status }));
  const all = [real, active, paused, ...closed, { ...active, expired: true }, { ...active, coordinating: [], coordinating_count: 2 }];
  assert.deepEqual(all.filter(ordinaryProject), [real]);
  assert.deepEqual(all.filter(openSteward), [active, paused]);
  assert.deepEqual(all.filter(activeSteward), [active]);
  for (const item of all.slice(1)) assert.match(J.joinBlock(topic('t'), item), /不接收/u);
});

test('管理页只列在做和等你的普通专项；占用、暂停、缺负责人均不可选，兼容只有数量的快照', () => {
  const old = project('old', { is_steward: true, coordinating_count: 2 });
  const items = [project('a'), project('b', { status: '等你' }), project('c'), project('d', { lead_topic_key: null }),
    project('e', { expired: true }), project('f', { status: '停住' }), old];
  assert.ok(openSteward(old));
  assert.equal(followedCount(old), 2);
  assert.deepEqual(stewardChoices(items).filter((x) => !x.reason).map((x) => x.project.key), ['a', 'b', 'c']);
  const choices = stewardChoices([...items, { ...old, coordinating: ['a'] }, { ...old, status: '停住', coordinating: ['b'] },
    { ...old, expired: true, coordinating: ['c'] }]);
  assert.deepEqual(choices.map((x) => x.project.key), ['a', 'b', 'c', 'd']);
  assert.match(choices[0].reason, /跟进/u);
  assert.match(choices[1].reason, /暂停/u);
  assert.equal(choices[2].reason, '');
  assert.match(choices[3].reason, /负责人/u);
});

test('能拖进专项的只有没归专项、没归档、非副节点的普通话题', () => {
  assert.equal(J.joinable(topic('t1'), 'butler'), true);
  assert.equal(J.joinable(topic('t1', { kind: 'lead' })), false);
  assert.equal(J.joinable(topic('butler'), 'butler'), false);
  assert.equal(J.joinable(topic('t1', { kind: 'butler' })), false);
  assert.equal(J.joinable(topic('t1', { project_key: 'p1' })), false);
  assert.equal(J.joinable(topic('t1', { archived: true })), false);
  assert.equal(J.joinable(topic('t1', { node: 'win-pc' })), false);
  assert.equal(J.joinable(undefined), false);
});

test('能跨专项拖动的只有未结束专项里的普通话题（排除负责人、管家、归档、副节点、已结束来源）', () => {
  const active = project('p1', { status: '在做' });
  const paused = project('p2', { status: '收起' });
  const done = project('p3', { status: '做完' });
  const cancelled = project('p4', { status: '已取消' });
  const all = [active, paused, done, cancelled];
  assert.equal(J.movable(topic('t1', { project_key: 'p1' }), 'butler', all), true);
  assert.equal(J.movable(topic('t1', { project_key: 'p2' }), 'butler', all), true);
  assert.equal(J.movable(topic('t1', { project_key: 'p3' }), 'butler', all), false);
  assert.equal(J.movable(topic('t1', { project_key: 'p4' }), 'butler', all), false);
  assert.equal(J.movable(topic('t1'), 'butler', all), false);
  assert.equal(J.movable(topic('t1', { project_key: 'p1', kind: 'lead' }), 'butler', all), false);
  assert.equal(J.movable(topic('t1', { project_key: 'p1', kind: 'butler' }), 'butler', all), false);
  assert.equal(J.movable(topic('butler', { project_key: 'p1' }), 'butler', all), false);
  assert.equal(J.movable(topic('t1', { project_key: 'p1', archived: true }), 'butler', all), false);
  assert.equal(J.movable(topic('t1', { project_key: 'p1', node: 'win-pc' }), 'butler', all), false);
});

test('放不了的原因：旧口径禁止跨专项，allowMove=true 允许未结束专项互移并拦已结束来源/目标', () => {
  const p1 = project('p1');
  const p2 = project('p2', { title: '对账报表' });
  const pDone = project('p3', { title: '已结项', status: '做完' });
  const pCancel = project('p4', { title: '已取消项', status: '已取消' });
  assert.equal(J.joinBlock(topic('t1'), p1), '');
  assert.equal(J.joinBlock(topic('t1'), project('p5', { status: '收起' })), '');
  assert.equal(J.joinBlock(topic('t1'), project('p5', { status: '停住' })), '');
  assert.equal(J.joinBlock(topic('t1'), pDone), '这个专项已经做完了');
  assert.equal(J.joinBlock(topic('t1'), pCancel), '这个专项已经取消了');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p1' }), p1), '已经在这个专项里');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p2' }), p1, [p1, p2]), '已经在专项「对账报表」里，不能在专项之间移动');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'gone' }), p1, [p1]), '已经在专项「另一个专项」里，不能在专项之间移动');
  // allowMove=true：允许跨专项移动，但拦同专项、已结束来源、已结束目标、副节点、负责人、管家、归档
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p2' }), p1, [p1, p2], true), '');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p1' }), p1, [p1, p2], true), '已经在这个专项里');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p3' }), p1, [p1, pDone], true), '来源专项「已结项」已经做完了，不能移出');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p4' }), p1, [p1, pCancel], true), '来源专项「已取消项」已经取消了，不能移出');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p2' }), pDone, [p2, pDone], true), '这个专项已经做完了');
  assert.equal(J.joinBlock(topic('t1', { kind: 'lead' }), p1, [p1], true), '负责人话题不能收进专项');
  assert.equal(J.joinBlock(topic('t1', { kind: 'butler' }), p1, [p1], true), '管家的对话不能收进专项');
  assert.equal(J.joinBlock(topic('t1', { archived: true, project_key: 'p2' }), p1, [p1, p2], true), '已归档的话题先取消归档');
  assert.equal(J.joinBlock(topic('t1', { node: 'win-pc', project_key: 'p2' }), p1, [p1, p2], true), '数据机的话题不能收进本机专项');
});

test('办成后先把话题挂到专项下（收进 & 跨专项移出并移入）：没有要挂的原样返回', () => {
  const s = snap([topic('t1'), topic('t2')], [project('p1', { topic_keys: ['t0'], counts: { topics: 1, waiting: 0, running: 0 } }), project('p2')]);
  const pending = new Map([['t1', { project: 'p1', at: 1000 }]]);
  const out = J.withJoins(s, pending, 2000);
  assert.equal(out.topics[0].project_key, 'p1');
  assert.equal(out.topics[1].project_key, null);
  assert.deepEqual(out.projects[0].topic_keys, ['t0', 't1']);
  assert.equal(out.projects[0].counts.topics, 2);
  assert.deepEqual(out.projects[1].topic_keys, []);
  assert.equal(s.topics[0].project_key, null);
  assert.equal(J.withJoins(s, new Map(), 2000), s);
  assert.equal(J.withJoins(s, pending, 1000 + J.PENDING_MS + 1), s);
  const elsewhere = snap([topic('t1', { project_key: 'p2' })], [project('p1'), project('p2')]);
  assert.equal(J.withJoins(elsewhere, pending, 2000), elsewhere);

  // 跨专项移动乐观更新：从 p1 摘除并挂到 p2
  const sMove = snap(
    [topic('t1', { project_key: 'p1' }), topic('t2', { project_key: 'p1' })],
    [
      project('p1', { topic_keys: ['t1', 't2'], counts: { topics: 2, waiting: 0, running: 0 } }),
      project('p2', { topic_keys: ['t3'], counts: { topics: 1, waiting: 0, running: 0 } }),
    ],
  );
  const pendingMove = new Map([['t1', { project: 'p2', from: 'p1', at: 1000 }]]);
  const moved = J.withJoins(sMove, pendingMove, 2000);
  assert.equal(moved.topics[0].project_key, 'p2');
  assert.deepEqual(moved.projects[0].topic_keys, ['t2']);
  assert.equal(moved.projects[0].counts.topics, 1);
  assert.deepEqual(moved.projects[1].topic_keys, ['t3', 't1']);
  assert.equal(moved.projects[1].counts.topics, 2);

  // 快照里话题已跑到 p3 时不覆盖
  const drifted = snap([topic('t1', { project_key: 'p3' })], [project('p1'), project('p2'), project('p3')]);
  assert.equal(J.withJoins(drifted, pendingMove, 2000), drifted);
});

test('快照对上了或过期了就不再挂：之后在飞书里移出也照快照显示', () => {
  const pending = new Map([['t1', { project: 'p1', at: 1000 }], ['t2', { project: 'p1', at: 1000 }], ['t3', { project: 'p1', at: 0 }]]);
  const s = snap([topic('t1', { project_key: 'p1' }), topic('t2'), topic('t3')], [project('p1')]);
  const left = J.settleJoins(s, pending, J.PENDING_MS + 500);
  assert.deepEqual([...left.keys()], ['t2']);
});

test('模块里的那一份：applyPendingJoins 挂上、对上后清掉', () => {
  J.addPendingJoin('t9', 'p1', 1000);
  const before = snap([topic('t9')], [project('p1')]);
  assert.equal(J.applyPendingJoins(before, 1500).topics[0].project_key, 'p1');
  const confirmed = snap([topic('t9', { project_key: 'p1' })], [project('p1', { topic_keys: ['t9'] })]);
  assert.equal(J.applyPendingJoins(confirmed, 1600), confirmed);
  const movedOut = snap([topic('t9')], [project('p1')]);
  assert.equal(J.applyPendingJoins(movedOut, 1700), movedOut);
});

test('服务端：project_join 与 project_move 参数校验与 OUTBOX_KINDS（varchar(16)）', () => {
  assert.ok(OUTBOX_KINDS.includes('project_join'));
  assert.ok(OUTBOX_KINDS.includes('project_move'));
  assert.ok('project_join'.length <= 16);
  assert.ok('project_move'.length <= 16);
  assert.equal(S.projectJoinShape({}, 't1', 'p1'), null);
  assert.equal(S.projectJoinShape({ project_key: 'p1' }, 't1', 'p1'), null);
  assert.match(S.projectJoinShape({}, '', 'p1'), /要 topic_key 和 project_key/u);
  assert.match(S.projectJoinShape({}, 't1', ''), /要 topic_key 和 project_key/u);
  assert.match(S.projectJoinShape({ why: 'x' }, 't1', 'p1'), /payload 要是空的/u);

  assert.equal(S.projectMoveShape({}, 't1', 'p2'), null);
  assert.equal(S.projectMoveShape({ from_project: 'p1', project_key: 'p2' }, 't1', 'p2'), null);
  assert.match(S.projectMoveShape({}, '', 'p2'), /要 topic_key 和 project_key/u);
  assert.match(S.projectMoveShape({ from_project: '' }, 't1', 'p2'), /from_project 要是非空字符串/u);
  assert.match(S.projectMoveShape({ extra: 1 }, 't1', 'p2'), /不认识 extra/u);

  const words = src('opWords.ts');
  assert.match(words, /project_join: '收进专项'/u);
  assert.match(words, /project_move: '移到另一个专项'/u);
});

test('专项一览展开已过期后，普通成员仍有跨专项拖出入口', () => {
  const page = src('ProjectsPage.tsx');
  const start = page.indexOf('expiredOpen && expired.map');
  const expanded = page.slice(start, page.indexOf('</section>', start));
  assert.match(expanded, /<ProjectCard\b[^>]*canMove=\{canMove\}/u);
  assert.match(page, /p\.expired \? x\.topics :/u);
  const from = project('p1', { expired: true });
  const member = topic('t1', { project_key: from.key });
  assert.equal(J.movable(member, 'butler', [from]), true);
  assert.equal(J.joinBlock(member, project('p2'), [from], true), '');
});

test('拖动在桌面侧栏、看板与专项一览页接线，手机抽屉不开；跨专项移动先弹确认', () => {
  const shell = src('Shell.tsx');
  assert.match(shell, /const dragOn: boolean = !mini && !drawer && canDo\(settingsQuery\.data\?\.data\?\.ops, 'project_join'\);/u);
  assert.match(shell, /const moveOn: boolean = !mini && !drawer && canDo\(settingsQuery\.data\?\.data\?\.ops, 'project_move'\);/u);
  assert.match(shell, /<TopicDragOn\.Provider value=\{dragOn\}>/u);
  assert.match(shell, /<TopicMoveOn\.Provider value=\{moveOn\}>/u);
  assert.match(shell, /<ProjectMoveConfirm \/>/u);
  assert.match(shell, /const drop = useJoinDrop\(p, snap\.projects, \(\) => setOpen\(true\)\);/u);
  assert.match(src('Board.tsx'), /const drop = useJoinDrop\(p, all\);/u);
  const projectsPage = src('ProjectsPage.tsx');
  assert.match(projectsPage, /const drop = useJoinDrop\(p, all\);/u);
  assert.match(projectsPage, /canMove && movable\(t, butlerKey, all\) \? topicDragProps\(t\) : \{\}/u);
  const ui = src('ProjectJoin.tsx');
  assert.match(ui, /data-testid="project-move-confirm"/u);
  assert.match(ui, /确定把「\{topicName\(req\.topic\)\}」从专项「\{fromTitle\}」移到「\{req\.to\.title\}」吗？/u);
});

test('桌面和手机：「移到专项」在话题页头，面板画在页头外面，支持跨专项确认', () => {
  const page = src('TopicPage.tsx');
  assert.match(page, /<MoveToProjectButton t=\{t\} onOpen=\{\(\) => setMoving\(true\)\} \/>/u);
  assert.match(page, /\/>\n\s*\{moving \? <MoveToProjectSheet key=\{t\.project_key\} t=\{t\} onClose=\{\(\) => setMoving\(false\)\} \/> : null\}\n\s*<\/>/u);
  const ui = src('ProjectJoin.tsx');
  assert.match(ui, /canDo\(ops, 'project_join'\)/u);
  assert.match(ui, /canDo\(ops, 'project_move'\)/u);
  assert.match(ui, /onDragStart[\s\S]*window\.setTimeout\(\(\) => setDragging\(t\), 0\)/u);
});
