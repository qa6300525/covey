// 把话题收进专项（数据约定 v38，Covey 的 project_join）：能不能放、放不了的原因、办成后快照里先挂上、服务端的参数检查。
// 跑：npm run test:join
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as J from '../client/src/cv/joinPlan.ts';
import * as S from '../server/modules/workbench/workbench.v4.ts';
import { OUTBOX_KINDS } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (name) => readFileSync(join(CV, name), 'utf8');

const topic = (key, more = {}) => ({ key, number: 7, title: '整理账单', kind: 'topic', project_key: null, state: '做完', unseen: false, updated_at: 1, ...more });
const project = (key, more = {}) => ({ key, title: `专项${key}`, status: '在做', status_reason: '', lead_topic_key: `lead-${key}`, topic_keys: [], counts: { topics: 0, waiting: 0, running: 0 }, ...more });
const snap = (topics, projects) => ({ topics, projects, questions: [], butler_key: 'butler' });

test('能拖的只有没归专项、没归档的普通话题', () => {
  assert.equal(J.joinable(topic('t1'), 'butler'), true);
  assert.equal(J.joinable(topic('t1', { kind: 'lead' })), false);
  assert.equal(J.joinable(topic('butler'), 'butler'), false);
  assert.equal(J.joinable(topic('t1', { kind: 'butler' })), false);
  assert.equal(J.joinable(topic('t1', { project_key: 'p1' })), false);
  assert.equal(J.joinable(topic('t1', { archived: true })), false);
  assert.equal(J.joinable(undefined), false);
});

test('放不了的原因：已在这个或别的专项、负责人、归档、专项做完或取消；收起和停住的专项能收', () => {
  const p1 = project('p1');
  const p2 = project('p2', { title: '对账报表' });
  assert.equal(J.joinBlock(topic('t1'), p1), '');
  assert.equal(J.joinBlock(topic('t1'), project('p3', { status: '收起' })), '');
  assert.equal(J.joinBlock(topic('t1'), project('p3', { status: '停住' })), '');
  assert.equal(J.joinBlock(topic('t1'), project('p3', { status: '做完' })), '这个专项已经做完了');
  assert.equal(J.joinBlock(topic('t1'), project('p3', { status: '已取消' })), '这个专项已经取消了');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p1' }), p1), '已经在这个专项里');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'p2' }), p1, [p1, p2]), '已经在专项「对账报表」里，不能在专项之间移动');
  assert.equal(J.joinBlock(topic('t1', { project_key: 'gone' }), p1, [p1]), '已经在专项「另一个专项」里，不能在专项之间移动');
  assert.equal(J.joinBlock(topic('t1', { kind: 'lead' }), p1), '负责人话题不能收进专项');
  assert.equal(J.joinBlock(topic('t1', { kind: 'butler' }), p1), '管家的对话不能收进专项');
  assert.equal(J.joinBlock(topic('t1', { archived: true }), p1), '已归档的话题先取消归档');
});

test('办成后先把话题挂到专项下：话题的 project_key、专项的 topic_keys；没有要挂的原样返回', () => {
  const s = snap([topic('t1'), topic('t2')], [project('p1', { topic_keys: ['t0'] }), project('p2')]);
  const pending = new Map([['t1', { project: 'p1', at: 1000 }]]);
  const out = J.withJoins(s, pending, 2000);
  assert.equal(out.topics[0].project_key, 'p1');
  assert.equal(out.topics[1].project_key, null);
  assert.deepEqual(out.projects[0].topic_keys, ['t0', 't1']);
  assert.equal(out.projects[0].counts.topics, 1); // 看板专项卡上的“N 个话题”跟着加
  assert.deepEqual(out.projects[1].topic_keys, []);
  assert.equal(s.topics[0].project_key, null); // 不改原来的快照
  assert.equal(J.withJoins(s, new Map(), 2000), s);
  assert.equal(J.withJoins(s, pending, 1000 + J.PENDING_MS + 1), s); // 过期了照快照来
  const elsewhere = snap([topic('t1', { project_key: 'p2' })], [project('p1'), project('p2')]);
  assert.equal(J.withJoins(elsewhere, pending, 2000), elsewhere); // 已归了别的专项就不动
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
  assert.equal(J.applyPendingJoins(movedOut, 1700), movedOut); // 已清掉：后来移出了不会再挂回去
});

test('服务端：project_join 要话题和专项，payload 是空的；发件箱认这个操作、名字放得进 varchar(16)', () => {
  assert.ok(OUTBOX_KINDS.includes('project_join'));
  assert.ok('project_join'.length <= 16);
  assert.equal(S.projectJoinShape({}, 't1', 'p1'), null);
  assert.equal(S.projectJoinShape({ project_key: 'p1' }, 't1', 'p1'), null);
  assert.match(S.projectJoinShape({}, '', 'p1'), /要 topic_key 和 project_key/u);
  assert.match(S.projectJoinShape({}, 't1', ''), /要 topic_key 和 project_key/u);
  assert.match(S.projectJoinShape({ why: 'x' }, 't1', 'p1'), /payload 要是空的/u);
  assert.match(src('opWords.ts'), /project_join: '收进专项'/u);
});

test('拖动只在桌面展开的侧栏里开，手机抽屉不开；Covey 认 project_join 才开', () => {
  const shell = src('Shell.tsx');
  assert.match(shell, /const dragOn: boolean = !mini && !drawer && canDo\(settingsQuery\.data\?\.data\?\.ops, 'project_join'\);/u);
  assert.match(shell, /<TopicDragOn\.Provider value=\{dragOn\}>/u);
  assert.match(shell, /\{\.\.\.\(dragOn && joinable\(t\) \? topicDragProps\(t\) : \{\}\)\}/u);
  assert.match(shell, /const drop = useJoinDrop\(p, snap\.projects, \(\) => setOpen\(true\)\);/u); // 侧栏的专项组，收进了就展开
  assert.match(src('Board.tsx'), /const drop = useJoinDrop\(p, all\);/u); // 看板的专项卡
});

test('手机：「移到专项」在话题页头，面板画在页头外面（毛玻璃顶栏会框住固定定位）', () => {
  const page = src('TopicPage.tsx');
  assert.match(page, /<MoveToProjectButton t=\{t\} onOpen=\{\(\) => setMoving\(true\)\} \/>/u);
  assert.match(page, /\/>\n\s*\{moving && !desktop \? <MoveToProjectSheet t=\{t\} onClose=\{\(\) => setMoving\(false\)\} \/> : null\}\n\s*<\/>/u);
  const ui = src('ProjectJoin.tsx');
  assert.match(ui, /canDo\(ops, 'project_join'\)/u);
  assert.match(ui, /onDragStart[\s\S]*window\.setTimeout\(\(\) => setDragging\(t\), 0\)/u); // 拖动开始那一刻不动 DOM
});
