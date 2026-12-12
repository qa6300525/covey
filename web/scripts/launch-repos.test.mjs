// 去工作区（v43）：新旧两代 Covey 的判定、payload 清洗、标签文字。D2Y4T：新话题不再选执行设备，payload 一律不带 device。
// T985：网页开新话题、换配置不再选仓库（从主目录开工，用到哪个由 Covey 记下），新 Covey 的 payload 一律不带 repos。
// 跑：node --import ./scripts/alias.mjs --test scripts/launch-repos.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as R from '../client/src/cv/launchRepos.ts';
import * as S from '../client/src/cv/switchConfig.ts';
import { reposOf } from '../server/modules/workbench/workbench.shapes.ts';

const m = (key, extra = {}) => ({
  key, harness: key.split(':')[0], harness_title: key.split(':')[0], provider: '', provider_title: '自带', label: key,
  budgets: [{ value: 'high', text: '高' }], default_budget: 'high', start_budget: 'high', work_modes: [], ...extra,
});
const models = [m('claude:opus'), m('codex:gpt')];
const pre = { model: 'claude:opus', effort: 'high', work_mode: '' };
const NEW = { models, preselect: pre, devices: [{ name: 'mac', dot: 'ok', harnesses: [] }, { name: 'box', dot: 'down', harnesses: ['codex'] }] };
const OLD = {
  models, workspaces: [{ name: 'covey', device: '', harnesses: [] }, { name: 'dev', device: 'box', harnesses: ['codex'] }],
  run_modes: [{ value: 'direct', text: '原目录' }, { value: 'worktree', text: '独立 worktree' }],
  preselect: { ...pre, workspace: 'covey', run_mode: 'worktree' },
};

test('新旧判定', () => {
  assert.equal(R.isRepoMode(NEW), true);
  assert.equal(R.isRepoMode(OLD), false);
  assert.equal(R.isRepoMode({ ...OLD, devices: NEW.devices }), false);
});

// T879 起 Covey 把本机排第一行推来（name ''、local）；D2Y4T 起新 Covey 不推 devices，较旧的还会推
const LOCAL_ROW = { name: '', title: '本机', dot: 'ok', harnesses: [], local: true };
const LIVE = { ...NEW, devices: [LOCAL_ROW, { name: 'testbox', title: 'testbox', dot: 'ok', harnesses: ['codex'] }, { name: 'macmini', title: 'Mac mini', dot: 'never', harnesses: ['claude'] }] };

test('D2Y4T、T985：下线的设备函数和选仓库的函数不再导出', () => {
  for (const k of ['deviceChoices', 'showDevice', 'deviceText', 'applyDevice', 'LOCAL_DEVICE',
    'cycleRepo', 'repoChoices', 'repoModeOf', 'repoWhere', 'placeSummary', 'repoWords', 'MAX_REPOS', 'deviceWord', 'sameRepos']) assert.equal(R[k], undefined, k);
  assert.equal(S.withTopicRepos, undefined);
  assert.ok(!S.SWITCH_FIELDS.includes('repos'));
});

test('开新话题：新 Covey 的 payload 不带 device、repos，较旧面板留下的选择也删掉', () => {
  const sel = { ...pre, device: 'testbox', repos: [{ name: 'a', mode: 'read' }] };
  const p = R.launchPayload(LIVE, sel, 'hi', [], false);
  assert.ok(!('device' in p) && !('repos' in p));
  assert.ok(!('device' in R.launchPayload(NEW, { ...pre, device: 'box' }, 'hi', [], false)));
  assert.ok(!('device' in R.cleanRepoPayload({ ...pre, device: 'macmini' })));
  assert.deepEqual(R.launchPayload(LIVE, { ...pre, device: '' }, 'hi', [], false), { ...pre, text: 'hi' });
  assert.deepEqual(R.launchPayload(NEW, { ...pre, repos: [] }, 'hi', [{ x: 1 }], false), { ...pre, text: 'hi', files: [{ x: 1 }] });
});

test('launch payload：旧 Covey 一字不变', () => {
  const p = R.launchPayload(OLD, OLD.preselect, 'hi', [], false);
  assert.deepEqual(p, { ...OLD.preselect, text: 'hi', run_mode: 'worktree' });
  const q = R.launchPayload(OLD, { ...OLD.preselect, workspace: 'dev' }, 'hi', [{ x: 1 }], true);
  assert.equal(q.run_mode, 'direct');
  assert.deepEqual(q.files, [{ x: 1 }]);
});

test('launch payload：新 Covey 键集合是 golden 的去掉 device、repos（从主目录开工）', () => {
  const golden = JSON.parse(readFileSync(new URL('../../tests/golden/web_memory_v43.json', import.meta.url), 'utf8'));
  const want = Object.keys(golden.settings.launch).filter((k) => k !== 'device' && k !== 'repos').sort();
  const sel = { ...pre, workspace: '', run_mode: '', device: 'mac', repos: [{ name: 'a', mode: 'write' }] };
  const p = R.launchPayload(NEW, sel, 'hi', [], false);
  assert.deepEqual(Object.keys(p).sort(), want);
  assert.deepEqual(Object.keys(R.launchPayload(NEW, pre, 'hi', [], false)).sort(), ['effort', 'model', 'text', 'work_mode']);
});

test('switch payload：不带 device、pending_switch；新 Covey 也不带 repos（Covey 当作仓库没改），负责人一样', () => {
  const cur = {
    ...pre,
    workspace: 'old',
    run_mode: 'direct',
    device: 'testbox',
    repos: [{ name: 'a', mode: 'read' }],
    pending_switch: { label: 'Codex · gpt-6', force: false, at: 100 },
  };
  for (const p of [R.switchPayload(NEW, cur), R.switchPayload(LIVE, cur)]) {
    assert.deepEqual(Object.keys(p).sort(), ['effort', 'model', 'work_mode']);
  }
  assert.deepEqual(R.switchPayload(OLD, { ...OLD.preselect, device: 'box', pending_switch: { label: 'x', force: true } }), { ...OLD.preselect });
});

test('换配置：初值就是话题的配置，只看模型几项变没变；worktree 拦截只在旧 Covey', () => {
  const base = S.fromConfig(NEW, { ...pre });
  assert.deepEqual(S.changedFields(base, { ...base }), []);
  assert.deepEqual(S.changedFields(base, { ...base, repos: [{ name: 'a', mode: 'read' }] }), [], '选择里多出的 repos 不算改了');
  assert.deepEqual(S.changedFields(base, { ...base, device: 'box' }), ['device']);
  const wt = { ...base, run_mode: 'worktree', effort: 'low' };
  assert.equal(S.switchBlock(NEW, base, wt, false), '');
  assert.match(S.switchBlock(OLD, S.fromConfig(OLD, OLD.preselect), { ...OLD.preselect, run_mode: 'worktree', effort: 'low', workspace: 'dev' }, false), /飞书/u);
});

test('话题用到的仓库只读写在页头和配置栏：“仓库 a、b”', () => {
  const a = [{ name: 'a', mode: 'read' }, { name: 'b', mode: 'write' }];
  assert.equal(R.repoLabel(a), '仓库 a、b');
  assert.equal(R.repoLabel([...a, { name: 'c' }, { name: 'd' }]), '仓库 a、b 等 4 个');
  assert.equal(R.repoLabel([]), '');
});

test('T985 面板：新话题和换配置没有选仓库的块、没有「调整仓库」、没有折起的设备与仓库一行，样式也删干净', () => {
  const panel = readFileSync(new URL('../client/src/cv/LaunchPanel.tsx', import.meta.url), 'utf8');
  for (const gone of ['RepoPicker', '调整仓库', 'lx-repo', 'lx-rp', 'lx-fold', 'cycleRepo', 'repoChoices', 'useSettings', 'switching']) assert.ok(!panel.includes(gone), gone);
  assert.doesNotMatch(panel, /label="执行设备"|pickDevice|deviceChoices|showDevice/u); // D2Y4T：新话题面板没有执行设备下拉
  for (const keep of ["row('Harness'", "row('供应商'", "row('模型'", "row('思考预算'", "row('工作模式'"]) assert.ok(panel.includes(keep), keep);
  const css = readFileSync(new URL('../client/src/cv/launch.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.lx-(?:repo|rp|rk|rn|rm|fold|full)\b/u);
  const bar = readFileSync(new URL('../client/src/cv/ConfigBar.tsx', import.meta.url), 'utf8');
  assert.ok(!bar.includes('switching:') && !bar.includes('withTopicRepos') && !bar.includes('仓库不展开'));
  assert.match(bar, /switchPayload\(all, cur\)/u);
  const launch = readFileSync(new URL('../client/src/cv/launch.ts', import.meta.url), 'utf8');
  assert.doesNotMatch(launch, /sel\.repos/u);
});

test('开新话题直归专项：仅在显式传非空 projectKey 且后端支持时携带 project_key', () => {
  const withProj = { ...NEW, supports_project: true };
  assert.deepEqual(R.launchPayload(withProj, pre, '开工', [], false, 'proj0001'), {
    ...pre, text: '开工', project_key: 'proj0001',
  });
  // 未选专项或后端不支持时绝不多带 project_key 键
  assert.ok(!('project_key' in R.launchPayload(withProj, pre, '开工', [], false, '')));
  assert.ok(!('project_key' in R.launchPayload(withProj, pre, '开工', [], false, null)));
  assert.ok(!('project_key' in R.launchPayload({ ...NEW, supports_project: false }, pre, '开工', [], false, 'proj0001')));
});

test('服务端 reposOf 与快照/查询接线：清洗合法 repos，仅普通话题透传', () => {
  assert.equal(reposOf(null), undefined);
  assert.equal(reposOf([]), undefined);
  assert.equal(reposOf([{ name: '  ' }, 'bad']), undefined);
  assert.deepEqual(
    reposOf([
      { name: 'covey', mode: 'write', worktree_tail: 'covey', branch: 'topic/T1-abcd', rules_read: true, extra: 1 },
      { name: 'docs', mode: 'other', worktree_tail: '', branch: '', rules_read: 'yes' },
      { name: '' },
    ]),
    [
      { name: 'covey', mode: 'write', worktree_tail: 'covey', branch: 'topic/T1-abcd', rules_read: true },
      { name: 'docs', mode: 'read', rules_read: false },
    ],
  );
  assert.equal(reposOf(Array.from({ length: 25 }, (_, i) => ({ name: `r${i}`, mode: 'read', rules_read: false }))).length, 20);
  const snapSrc = readFileSync(new URL('../server/modules/workbench/workbench.snapshot.ts', import.meta.url), 'utf8');
  assert.match(snapSrc, /case when \$\{ORDINARY_TOPIC\} then null else t\.data->'repos' end/u);
  assert.match(snapSrc, /:\s*sql\.raw\(`t\.data->'repos'`\)/u);
  assert.match(snapSrc, /\$\{repos\} as repos/u);
  assert.match(snapSrc, /const repos = reposOf\(r\.repos\);\s*\n\s*if \(repos\) out\.repos = repos;/u);
  const querySrc = readFileSync(new URL('../server/modules/workbench/workbench.query.service.ts', import.meta.url), 'utf8');
  assert.match(querySrc, /reposOf\(r\.data\?\.repos\)/u);
  const feedSrc = readFileSync(new URL('../client/src/data/feedPage.ts', import.meta.url), 'utf8');
  assert.match(feedSrc, /needRepos: boolean = t\.repos === undefined && full\.repos !== undefined/u);
});
