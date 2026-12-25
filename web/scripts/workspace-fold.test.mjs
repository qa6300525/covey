import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const src = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');
const project = { key: 'p', title: '本专项', status: '在做', workspace: 'covey', checklist_topic_keys: ['c'] };
const topics = ['a', 'b', 'c'].map((key, i) => ({ key, project_key: 'p', kind: 'topic', number: i + 1, title: key }));

test('阶段 1.5 · 最近更新默认平铺，已保存的分组偏好、按仓开题仍有效', () => {
  const shell = src('Shell.tsx');
  const init = /const \[topicMode, setTopicMode\] = .*?\(\(\) => (.*)\);/u.exec(shell)[1];
  const mode = new Function('pref', `return ${init}`);
  assert.equal(mode((_, fallback) => fallback), 'time');
  for (const value of ['ws', 'time']) assert.equal(mode(() => value), value);
  assert.match(shell, /setPref\('side.topicMode', next\)/u);
  assert.match(shell, /\/new\?workspace=\$\{encodeURIComponent/u);
  const filter = shell.match(/const numbered: SnapshotTopic\[\] = (.+);/u)[1];
  const js = ts.transpile(`const result = ${filter}`, { target: ts.ScriptTarget.ES2022 });
  const ordered = [{ number: 3 }, { number: 2, hot: true }, { number: 1 }, {}];
  const pick = new Function('activeLoose', 'isHot', 'looseHot', `${js};return result`);
  assert.deepEqual(pick(ordered, (t) => t.hot, [ordered[1]]), ordered.slice(0, 3));
});

test('阶段 1.5 · 新话题先选所属专项，只在有可信字段时提示主仓和负责人隔离能力', async () => {
  assert.ok(src('LaunchPanel.tsx').includes('高级设置'), '新建面板缺少默认折叠入口');
  const { launchPlaceHint, inheritedWorkspace } = await import('../client/src/cv/workspaceView.ts');
  const local = [{ name: 'covey' }];
  assert.equal(inheritedWorkspace(project, local), 'covey');
  assert.equal(inheritedWorkspace({}, local), '');
  assert.equal(inheritedWorkspace(project, [{ name: 'covey', exec_node: 'node' }]), '');
  assert.equal(inheritedWorkspace(project, [{ name: 'covey', device: 'device' }]), '');
  assert.equal(launchPlaceHint(undefined, 'web', false, false), '工作区 web');
  assert.equal(launchPlaceHint(project, 'covey', true, false), '沿用专项主仓 covey');
  assert.match(launchPlaceHint({ ...project, auto_worktree: true }, 'covey', true, false), /负责人开题支持/u);
  assert.match(launchPlaceHint(project, 'web', false, true), /独立 worktree/u);
});

test('阶段 1.5 · 会话隐藏已知本机默认仓，历史用量使用当轮配置', async () => {
  assert.ok(src('AnswerFoot.tsx').includes('本轮用量'), '手机无当轮用量明细开关');
  const { topicPlace, turnPlace } = await import('../client/src/cv/workspaceView.ts');
  const t = topics[0];
  assert.equal(topicPlace(t, 'covey', project, false), '');
  assert.equal(topicPlace(t, 'covey', { ...project, key: 'q' }, false), 'covey');
  assert.equal(topicPlace(t, 'covey', undefined, false), 'covey');
  assert.equal(topicPlace(t, 'web', project, false), 'web');
  assert.equal(topicPlace(t, 'covey', project, true), 'covey');
  assert.match(topicPlace({ ...t, config: { run_mode: 'worktree' } }, 'covey', project, false), /独立 worktree/u);
  assert.match(topicPlace({ ...t, worktree: { branch: 'feat/x' } }, 'covey', project, false), /独立 worktree · feat\/x/u);
  assert.equal(turnPlace({ workspace: 'old' }), 'old');
  assert.equal(turnPlace({ workspace: 'old', project_workspace: 'old' }), '');
  assert.match(turnPlace({ workspace: 'old', exec_node: 'node', project_workspace: 'old' }), /远端 · node · old/u);
  assert.equal(turnPlace(), '');
});

test('阶段 1.5 · 移到专项双端都有入口，拖动与点击均给出保留分支和改派提示', () => {
  const head = src('TopicPage.tsx');
  assert.equal(head.match(/<MoveToProjectButton /gu)?.length, 2);
  assert.doesNotMatch(head, /moving && !desktop/u);
  const move = src('ProjectJoin.tsx');
  assert.equal(move.match(/<MoveNote /gu)?.length, 2);
  assert.match(src('join.css'), /\.project-sheet\{padding-bottom:var\(--badge-bottom\)/u);
  assert.match(move, /任务不中断，不用重选工作区，保留已有分支和 worktree/u);
  assert.match(move, /未完成的目标检查表条目，移走后会提醒原负责人改派/u);
  assert.match(move, /kind: 'project_move',\s*topic_key: t.key,\s*project_key: to.key,\s*payload: \{ from_project: fromKey \}/u);
  assert.match(move, /r.phase === 'timeout'/u);
});

test('阶段 1.5 · 话题数旁拆出新专项，整组选中一次带入，已挂检查表或失效时整组拒绝', async () => {
  assert.ok(src('ProjectPage.tsx').includes('拆出新专项'), '专项页没有常显入口');
  assert.match(src('ProgressHome.tsx'), /找路线<\/button>\s*\{splitAction\}/u);
  const { branchDraft, splitReason } = await import('../client/src/cv/projectBranch.ts');
  const make = (keys, p = project, rows = topics) => branchDraft(p, rows, keys, '目标 "A"', '通过\n复核');
  const text = make(['a', 'b']);
  assert.equal(text.match(/project_branch/gu)?.length, 1);
  const args = JSON.parse(text.slice(text.indexOf('{')));
  assert.deepEqual(args.topics, ['T1', 'T2']);
  assert.equal(args.goal, '通过\n复核');
  assert.equal(args.title, '目标 "A"');
  assert.ok(args.why && !('workspace' in args));
  assert.match(splitReason(project, topics[2]), /未完成/u);
  for (const keys of [[], ['a', 'c'], ['a', 'z'], ['a', 'a']]) assert.equal(make(keys), '');
  assert.equal(make(['a', 'b'], { ...project, checklist_topic_keys: ['b'] }), '');
  for (const patch of [{ archived: true }, { project_key: 'q' }, { node: 'other' }, { kind: 'lead' }]) {
    assert.equal(make(['a', 'b'], project, [topics[0], { ...topics[1], ...patch }]), '');
  }
  assert.equal(branchDraft(project, topics, ['a'], '  ', '确认'), '');
  assert.doesNotMatch(src('ProjectSplit.tsx') + src('projectBranch.ts'), /project_move|sendOp|postOutbox|拆分成功/u);
});

test('开题后只认回执中的新话题号，拒绝标题里的 T 号、重复匹配、旧话题与副节点', async () => {
  const { openedNumber, newLocalTopic } = await import('../client/src/cv/workspaceView.ts');
  assert.equal(openedNumber('已开 T1「T99 回归」：直接开工'), 1);
  for (const line of ['已开 「T1 回归」', '已开 T1x', 'T1 已开', '已开 T0「空」']) assert.equal(openedNumber(line), 0);
  const find = (rows, old = []) => newLocalTopic({ topics: rows }, 1, new Set(old), (k) => k !== 'peer');
  const a = topics[0];
  assert.equal(find([a]), a);
  assert.equal(find([a], ['a']), undefined);
  assert.equal(find([a, { ...a, key: 'd' }]), undefined);
  assert.equal(find([{ ...a, node: 'remote' }]), undefined);
  assert.equal(find([{ ...a, key: 'peer' }]), undefined);
});
