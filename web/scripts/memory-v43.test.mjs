// 数据约定 v43、v45（docs/web.md：记忆中心与仓库；v45 记忆一页式，golden 已是 v45 形状）：memory:* 键的认法、memory_edit 新旧两种 payload 的校验、
// settings 新操作和启动、换配置带 repos 的校验，以及 tests/golden/web_memory_v43.json 的形状。跑：npm run test:memv43
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as M from '../server/modules/workbench/workbench.memory-edit.ts';
import { MEMORY_EDIT_ACTIONS_V43, MEMORY_KEY_RE, SETTINGS_KEYS, SETTINGS_WHATS, isSettingsKey } from '../shared/api.interface.ts';

const golden = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'tests', 'golden', 'web_memory_v43.json'), 'utf8'));
const ok = (p) => assert.doesNotThrow(() => M.checkMemoryEdit(p, {}));
const bad = (p, re) => assert.throws(() => M.checkMemoryEdit(p, {}), re);

test('键：10 个旧键仍认（v47 多了 schedules，v51 多了 usage_detail，v52 多了 home_files，v68 多了 topic_archive，v94 多了 browser，v98 多了 topic_ledger，v99 多了 usage_report），golden 里每个 memory:* 键都认，写错的键不认', () => {
  assert.deepEqual([...SETTINGS_KEYS], ['settings', 'usage', 'tidy', 'asks', 'memory', 'upgrade', 'quota', 'schedules', 'usage_detail', 'home_files', 'topic_archive', 'browser', 'topic_ledger', 'usage_report']);
  for (const k of SETTINGS_KEYS) assert.equal(isSettingsKey(k), true, k);
  for (const k of Object.keys(golden.keys)) assert.equal(isSettingsKey(k), true, k);
  for (const k of ['memory:t:abc', 'memory:p:AB', 'memory:p:', 'memory:p:abc', 'memory:p:ABCDEF', 'memory:import:', 'memory:import:1234', 'memory:', 'memory:global:x', 'memory:p:' + 'a'.repeat(33), 'foo']) {
    assert.equal(isSettingsKey(k), false, k);
  }
  assert.ok(MEMORY_KEY_RE.test('memory:p:' + 'a'.repeat(32)));
  // v45 起不再推 previews、import:<页>，正则仍认（否则删不掉库里的旧行）
  assert.equal(isSettingsKey('memory:previews'), true);
  assert.equal(isSettingsKey('memory:import:0'), true);
  assert.equal('memory:p:'.length + 32 <= 41, true);
});

test('golden（v45）：4 种 memory:* 键各一份，没有 previews、import；global 有 ≥2 条待审核和 ≥2 条变更，条目短码前缀对得上 kind', () => {
  assert.equal(golden.version, 45);
  assert.deepEqual(Object.keys(golden.keys).sort(), ['memory:global', 'memory:index', 'memory:p:demo01', 'memory:topics']);
  const g = golden.keys['memory:global'];
  assert.ok(g.review.length >= 2 && g.log.length >= 2);
  const idx = golden.keys['memory:index'];
  assert.equal(idx.version, 45);
  for (const k of ['health', 'imports']) assert.equal(k in idx, false, `index 不该有 ${k}`);
  for (const s of idx.scopes) assert.equal('rules' in s, false, `${s.key} 不该有 rules（配额）`);
  for (const k of Object.keys(idx.revs)) assert.equal(isSettingsKey(k), true, k);
  const entries = [...g.entries, ...golden.keys['memory:p:demo01'].entries, ...golden.keys['memory:topics'].topics.flatMap((t) => t.entries)];
  for (const e of entries) {
    assert.equal(e.code[0], { rule: 'R', decision: 'D', note: 'N' }[e.kind], e.key);
    assert.equal('carried_next' in e, false, `${e.key} 不该有 carried_next`);
  }
});

test('memory_edit v43：golden 里每个 edit 都过，每个 action 至少一份', () => {
  for (const e of golden.edits) ok(e);
  const seen = new Set(golden.edits.map((e) => e.action));
  for (const a of MEMORY_EDIT_ACTIONS_V43) assert.ok(seen.has(a), `golden 缺 ${a}`);
  // v45：去掉 import、ignore，剩 15 个；T1000 加 batch（记忆画布一次存一批）
  assert.equal(MEMORY_EDIT_ACTIONS_V43.length, 16);
  for (const a of ['import', 'ignore']) {
    assert.equal(seen.has(a), false, a);
    bad({ v: 43, action: a, keys: ['fp1'] }, /action/u);
  }
});

test('memory_edit v43：拒绝超长、缺字段、不认识的值', () => {
  const add = golden.edits.find((e) => e.action === 'add');
  const dec = { ...add, kind: 'decision', scope: 'project' };
  ok({ ...dec, text: '字'.repeat(600) });
  bad({ ...dec, text: '字'.repeat(601) }, /600/u);
  bad({ ...add, text: '字'.repeat(201) }, /200/u);
  bad({ ...add, title: '字'.repeat(41) }, /title/u);
  bad({ ...add, why: '字'.repeat(201) }, /why/u);
  bad({ v: 43, action: 'undo', keys: [] }, /undo_token/u);
  bad({ v: 43, action: 'undo', keys: [], undo_token: 'x'.repeat(65) }, /undo_token/u);
  bad({ v: 43, action: 'add', keys: [], title: 't', text: 'x', kind: 'rule' }, /kind 和 scope/u);
  ok({ v: 43, action: 'add', keys: [], text: 'x', kind: 'rule', scope: 'global' });  // T1000：标题可以不带，Covey 按正文起
  bad({ v: 43, action: 'add', keys: [], title: 't', kind: 'rule', scope: 'global' }, /text/u);
  bad({ v: 43, action: 'pin', keys: ['a'] }, /action/u);
  bad({ v: 43, action: 'archive', keys: [] }, /keys/u);
  bad({ v: 43, action: 'archive', keys: Array(201).fill('a') }, /200/u);
  bad({ v: 43, action: 'archive', keys: ['a'.repeat(201)] }, /keys/u);
  bad({ v: 43, action: 'edit', keys: ['a'], kind: 'idea' }, /kind/u);
  bad({ v: 43, action: 'edit', keys: ['a'], scope: 'world' }, /scope/u);
  bad({ v: 43, action: 'edit', keys: ['a'], repos: Array(11).fill('r') }, /repos/u);
  bad({ v: 43, action: 'edit', keys: ['a'], oops: 1 }, /字段/u);
  assert.throws(() => M.checkMemoryEdit({ v: 43, action: 'archive', keys: ['a'] }, { topic_key: 't1' }), /topic_key/u);
});

test('memory_edit v53：采纳 AGENTS.md 建议带 to（agents 正文到 600 字、带 base；memory 改记进记忆），别的动作不带', () => {
  const key = 'review:env:a1b2c3';
  ok({ v: 43, action: 'accept', keys: [key], to: 'agents', base: 'f'.repeat(64) });
  ok({ v: 43, action: 'accept', keys: [key], to: 'agents', base: 'f'.repeat(64), text: '字'.repeat(600) });
  bad({ v: 43, action: 'accept', keys: [key], to: 'agents', base: 'f'.repeat(64), text: '字'.repeat(601) }, /600/u);
  ok({ v: 43, action: 'accept', keys: [key], to: 'memory', kind: 'rule' });
  bad({ v: 43, action: 'accept', keys: [key], to: 'memory', text: '字'.repeat(201) }, /200/u);
  bad({ v: 43, action: 'accept', keys: [key], to: 'disk' }, /to/u);
  bad({ v: 43, action: 'reject', keys: [key], to: 'agents' }, /accept/u);
});

test('memory_edit 旧 v37（没有 v）：原规则不变', () => {
  ok({ action: 'add', what: 'principle', scope: 'global', text: '先跑测试' });
  ok({ action: 'pin', key: 'principle:pabcdef' });
  bad({ action: 'add', what: 'principle', scope: 'global', text: '字'.repeat(201) }, /200/u);
  bad({ action: 'archive', key: 'principle:pabcdef' }, /action/u);
  bad({ action: 'pin', key: 'bad' }, /key/u);
  bad({ action: 'pin', key: 'principle:pabcdef', keys: [] }, /字段/u);
});

test('settings：4 个新 what 在清单里，golden 样例过校验，写错的拒绝；旧 workspace_* 还在', () => {
  for (const w of ['repos_set', 'repos_add', 'repos_remove', 'worktrees_prune', 'workspace_add', 'workspace_remove', 'workspace_prune']) assert.ok(SETTINGS_WHATS.includes(w), w);
  for (const w of ['repos_set', 'repos_add', 'repos_remove', 'worktrees_prune']) assert.equal(M.reposSettingsError(w, golden.settings[w]), null, w);
  assert.match(M.reposSettingsError('repos_set', { name: 'x', status: 'gone' }), /status/u);
  assert.match(M.reposSettingsError('repos_set', { name: 'x', write_mode: 'copy' }), /write_mode/u);
  assert.match(M.reposSettingsError('repos_set', { name: 'x'.repeat(65) }), /name/u);
  assert.match(M.reposSettingsError('repos_set', { name: 'x', note: 'n'.repeat(201) }), /note/u);
  assert.match(M.reposSettingsError('repos_add', { path: '/' + 'p'.repeat(500) }), /path/u);
  assert.match(M.reposSettingsError('repos_add', { path: '' }), /path/u);
  assert.match(M.reposSettingsError('repos_remove', {}), /name/u);
  assert.match(M.reposSettingsError('worktrees_prune', { paths: Array(51).fill('/a') }), /50/u);
  assert.match(M.reposSettingsError('worktrees_prune', { paths: ['/' + 'p'.repeat(500)] }), /paths/u);
});

test('settings v52：主目录的 4 个 what 在清单里，home_files 是设置键；形状对的过，写错的拒绝', () => {
  for (const w of ['home_config', 'home_file_save', 'home_file_restore', 'repo_rules_peek']) assert.ok(SETTINGS_WHATS.includes(w), w);
  assert.ok(SETTINGS_KEYS.includes('home_files'));
  assert.equal(isSettingsKey('home_files'), true);
  const sha = 'a'.repeat(64);
  const ok = [
    ['home_config', { runs_template: '{home}/runs/{date}-T{no}/{run}', cache_env: true }],
    ['home_config', { run_scope: 'turn' }],
    ['home_file_save', { file: 'AGENTS.md', base_sha: sha, own: '\n## 自己的约定\n' }],
    ['home_file_save', { file: '.ignore', base_sha: '', text: '*-data/\n' }],
    ['home_file_restore', { file: 'AGENTS.md', base_sha: sha, snapshot: '20261129-201400-0123abcd.md' }],
    ['repo_rules_peek', { name: 'covey' }],
  ];
  for (const [w, p] of ok) assert.equal(M.homeSettingsError(w, p), null, `${w} ${JSON.stringify(p)}`);
  const bad = [
    ['home_config', {}, /要改的项/u],
    ['home_config', { workdir: '/x' }, /不认识/u],
    ['home_config', { runs_template: '/abs/{run}' }, /\{home\}/u],
    ['home_config', { cache_env: 'yes' }, /布尔/u],
    ['home_config', { run_scope: 'hour' }, /run_scope/u],
    ['home_file_save', { file: 'CLAUDE.md', base_sha: sha, text: 'x' }, /file/u],
    ['home_file_save', { file: 'AGENTS.md', base_sha: 'nope', text: 'x' }, /base_sha/u],
    ['home_file_save', { file: 'AGENTS.md', base_sha: sha }, /中的一个/u],
    ['home_file_save', { file: 'AGENTS.md', base_sha: sha, own: 'a', text: 'b' }, /中的一个/u],
    ['home_file_save', { file: '.ignore', base_sha: sha, own: 'a' }, /只收 text/u],
    ['home_file_save', { file: 'AGENTS.md', base_sha: sha, text: '字'.repeat(22000) }, /64 KB/u],
    ['home_file_save', { file: 'AGENTS.md', base_sha: sha, text: 'x', path: '/etc/passwd' }, /只带/u],
    ['home_file_restore', { file: 'AGENTS.md', base_sha: sha, snapshot: '../x.md' }, /snapshot/u],
    ['repo_rules_peek', {}, /name/u],
    ['repo_rules_peek', { name: 'x', path: '/etc' }, /只带 name/u],
  ];
  for (const [w, p, re] of bad) assert.match(M.homeSettingsError(w, p) ?? '', re, `${w} ${JSON.stringify(p)}`);
});

test('settings v54：换主目录的 3 个 what 在清单里；形状对的过，写错的拒绝（路径能不能用由 Covey 核）', () => {
  for (const w of ['home_check', 'home_set', 'home_switch_cancel']) assert.ok(SETTINGS_WHATS.includes(w), w);
  const ok = [
    ['home_check', { path: '/absolute/team-work' }],
    ['home_set', { path: '/absolute/team-work', mode: 'seed' }],
    ['home_set', { path: '/absolute/team-work', mode: 'adopt', add_rules: true, config: { cache_env: true } }],
    ['home_set', { path: '/absolute/team-work', mode: 'adopt', config: {} }],
    ['home_switch_cancel', { id: 'hs-20261130-010203-a1b2c3' }],
  ];
  for (const [w, p] of ok) assert.equal(M.homeSettingsError(w, p), null, `${w} ${JSON.stringify(p)}`);
  const bad = [
    ['home_check', {}, /path/u],
    ['home_check', { path: '   ' }, /path/u],
    ['home_check', { path: '/a\n/b' }, /一行/u],
    ['home_check', { path: '/x', mode: 'seed' }, /只带 path/u],
    ['home_set', { path: '/x' }, /mode/u],
    ['home_set', { path: '/x', mode: 'move' }, /mode/u],
    ['home_set', { path: '/x', mode: 'adopt', add_rules: 'yes' }, /布尔/u],
    ['home_set', { path: '/x', mode: 'adopt', config: [] }, /config/u],
    ['home_set', { path: '/x', mode: 'adopt', config: { runs_template: '/abs/{run}' } }, /\{home\}/u],
    ['home_set', { path: '/x', mode: 'adopt', config: { workdir: '/y' } }, /home_set 的 config 不认识/u],
    ['home_set', { path: '/x', mode: 'adopt', workdir: '/y' }, /只带/u],
    ['home_switch_cancel', {}, /id/u],
    ['home_switch_cancel', { id: '../x' }, /id/u],
  ];
  for (const [w, p, re] of bad) assert.match(M.homeSettingsError(w, p) ?? '', re, `${w} ${JSON.stringify(p)}`);
});

test('settings v55：历史读快照全文的 what 在清单里；只带 file、snapshot，快照名照 Covey 的格式', () => {
  assert.ok(SETTINGS_WHATS.includes('home_snapshot_peek'));
  assert.equal(M.homeSettingsError('home_snapshot_peek', { file: 'AGENTS.md', snapshot: '20261129-201400-0123abcd.md' }), null);
  assert.equal(M.homeSettingsError('home_snapshot_peek', { file: '.ignore', snapshot: '20261129-201400-0123abcd.md' }), null);
  const bad = [
    ['home_snapshot_peek', { file: 'CLAUDE.md', snapshot: '20261129-201400-0123abcd.md' }, /file/u],
    ['home_snapshot_peek', { file: 'AGENTS.md' }, /snapshot/u],
    ['home_snapshot_peek', { file: 'AGENTS.md', snapshot: '../../etc/passwd' }, /snapshot/u],
    ['home_snapshot_peek', { file: 'AGENTS.md', snapshot: '20261129-201400-0123abcd.md', base_sha: '' }, /只带/u],
  ];
  for (const [w, p, re] of bad) assert.match(M.homeSettingsError(w, p) ?? '', re, `${w} ${JSON.stringify(p)}`);
});

test('settings v57：我的追加的三个 what 在清单里；role 只能是管家、负责人，base_sha 是 sha256 或空串，历史名是这个角色的', () => {
  for (const w of ['role_rule_save', 'role_rule_reset', 'role_rule_restore']) assert.ok(SETTINGS_WHATS.includes(w), w);
  const sha = 'a'.repeat(64);
  const ok = [
    ['role_rule_save', { role: 'lead', text: '- 估工期给区间。', base_sha: '' }],
    ['role_rule_save', { role: 'butler', text: '', base_sha: sha }],
    ['role_rule_reset', { role: 'butler', base_sha: sha }],
    ['role_rule_restore', { role: 'lead', name: 'lead-20261201-104500.md', base_sha: '' }],
  ];
  for (const [w, p] of ok) assert.equal(M.roleRuleSettingsError(w, p), null, `${w} ${JSON.stringify(p)}`);
  const bad = [
    ['role_rule_save', { role: 'topic', text: 'x', base_sha: '' }, /role/u],
    ['role_rule_save', { role: 'lead', text: 3, base_sha: '' }, /文字/u],
    ['role_rule_save', { role: 'lead', text: '字'.repeat(4001), base_sha: '' }, /文字/u],
    ['role_rule_save', { role: 'lead', text: 'x' }, /base_sha/u],
    ['role_rule_save', { role: 'lead', text: 'x', base_sha: 'abc' }, /base_sha/u],
    ['role_rule_save', { role: 'lead', text: 'x', base_sha: '', file: 'AGENTS.md' }, /只带/u],
    ['role_rule_reset', { role: 'lead', base_sha: '', text: '' }, /只带/u],
    ['role_rule_restore', { role: 'lead', name: 'butler-20261201-104500.md', base_sha: '' }, /name/u],
    ['role_rule_restore', { role: 'lead', name: '../lead.md', base_sha: '' }, /name/u],
  ];
  for (const [w, p, re] of bad) assert.match(M.roleRuleSettingsError(w, p) ?? '', re, `${w} ${JSON.stringify(p)}`);
});

test('launch、switch 的 repos：golden 过，超过 10 项、name 太长、mode 不对拒绝；不带照旧', () => {
  assert.equal(M.launchReposError(undefined), null);
  assert.equal(M.launchReposError(golden.settings.launch.repos), null);
  assert.equal(M.launchReposError(golden.settings.switch.repos), null);
  assert.equal('workspace' in golden.settings.launch || 'run_mode' in golden.settings.launch, false);
  assert.equal(M.launchReposError(Array.from({ length: 10 }, (_, i) => ({ name: `r${i}`, mode: 'read' }))), null);
  assert.ok(M.launchReposError(Array.from({ length: 11 }, (_, i) => ({ name: `r${i}`, mode: 'read' }))));
  assert.ok(M.launchReposError([{ name: 'x'.repeat(65), mode: 'read' }]));
  assert.ok(M.launchReposError([{ name: 'x', mode: 'rw' }]));
  assert.ok(M.launchReposError('demo'));
});

test('一轮的 memory：Covey 推来的 {count, used, codes} 原样留下（截断到上限），不像的丢掉', () => {
  assert.deepEqual(M.turnMemoryOf({ count: 3, used: ['提交前先跑测试'], codes: ['R7K2', 'D3MX9'] }), { count: 3, used: [{ code: '', title: '提交前先跑测试' }], codes: ['R7K2', 'D3MX9'] });
  // 新契约：used 是 [{code, title}]，code 可以是空串；不认的形状丢掉
  assert.deepEqual(M.turnMemoryOf({ count: 5, used: [{ code: 'R7K2', title: '提交前先跑测试' }, { code: '', title: '只有标题' }, 7, null, {}], codes: ['R7K2', 'D3MX9'] }),
    { count: 5, used: [{ code: 'R7K2', title: '提交前先跑测试' }, { code: '', title: '只有标题' }], codes: ['R7K2', 'D3MX9'] });
  assert.deepEqual(M.turnMemoryOf({ count: 2, used: [], codes: ['A1', 'B2'] }), { count: 2, used: [], codes: ['A1', 'B2'] });
  assert.equal(M.turnMemoryOf({ count: 2, used: [{ code: 'x'.repeat(50), title: 't'.repeat(200) }], codes: [] }).used[0].title.length, 80);
  assert.equal(M.turnMemoryOf(null), null);
  assert.equal(M.turnMemoryOf([]), null);
  assert.equal(M.turnMemoryOf({ count: 0, used: [], codes: [] }), null);
  assert.deepEqual(M.turnMemoryOf({ count: -1, used: [1, 'x'], codes: 'R1' }), { count: 0, used: [{ code: '', title: 'x' }], codes: [] });
  assert.equal(M.turnMemoryOf({ count: 2, used: ['a'.repeat(200)], codes: [] }).used[0].title.length, 80);
});

test('memory_edit batch（T1000 记忆画布）：每处的形状过了才进发件箱，条目在不在、版本对不对由 Covey 说', () => {
  const b = golden.edits.find((e) => e.action === 'batch');
  ok(b);
  assert.deepEqual(new Set(b.ops.map((o) => o.action)), new Set(['add', 'edit', 'move', 'void', 'confirm']));
  const add = { action: 'add', kind: 'rule', scope: 'global', text: '先给结论' };
  ok({ v: 43, action: 'batch', keys: [], ops: Array(100).fill(add) });
  bad({ v: 43, action: 'batch', keys: [], ops: Array(101).fill(add) }, /100/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [] }, /ops/u);
  bad({ v: 43, action: 'batch', keys: [] }, /ops/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ ...add, kind: 'decision' }] }, /规矩或资料/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ ...add, text: '字'.repeat(201) }] }, /200/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ ...add, text: ' ' }] }, /text/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ action: 'edit', key: 'global:g1', text: 'x' }] }, /base/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ action: 'move', key: 'global:g1', base: 'r1' }] }, /scope/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ action: 'pin', key: 'global:g1', base: 'r1' }] }, /action/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ ...add, extra: 1 }] }, /不认识的字段/u);
  bad({ v: 43, action: 'batch', keys: [], ops: [{ action: 'confirm', key: 'global:g1', base: 'r1', confirm: 'yes' }] }, /confirm/u);
  bad({ v: 43, action: 'edit', keys: ['global:g1'], ops: [add] }, /只有 batch/u);
});
