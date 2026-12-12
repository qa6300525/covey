// 设置里「工作空间」整页（B2）的纯函数：本机与设备按机器分组和折叠、产物目录模板（中文变量、例子、校验）、换主目录的横幅和抽屉、
// AGENTS.md 文档块的切块拼回（没动的块逐字节不变）、标准段、冲突时「在磁盘版基础上合并」、按行对比、历史；再读页面源码核对拆成的几个组件和地址参数。
// 跑：node --import ./scripts/alias.mjs --test scripts/workspace.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as W from '../client/src/cv/workspace.ts';
import * as H from '../client/src/cv/homeDoc.ts';
import * as R from '../client/src/cv/roleRules.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (f) => readFileSync(join(CV, f), 'utf8');
const item = (name, extra = {}) => ({ name, tail: `work/${name}`, note: '', status: 'active', write_mode: 'worktree', branch: 'main', rules: [], live_topics: 0, ...extra });
const row = (alias, extra = {}) => ({ alias, title: alias, note: '', access: 'read', listed: true, ssh: `me@${alias}`, runs: true, link: null,
  node: null, check: null, checking: null, local: false, ...extra });
const LOCAL = row('local', { title: '本机', listed: false, ssh: '', runs: false, local: true });
const repos = (items) => ({ home: { tail: 'absolute/work' }, items, worktrees: { total: 0, prunable: [] } });
const nodes = (rows) => ({ summary: '', items: [], rows, can_add: true, can_add_device: true, adding: [], joins: [] });

test('按机器分组：本机第一，其余照设备名单的顺序；路径按 device 分到各台，名单里没有的单列一张「不在设备名单里」', () => {
  const ms = W.machines(nodes([row('gpu-a'), LOCAL, row('mac')]), repos([item('a'), item('b', { device: 'mac' }), item('c', { device: 'gone' }), item('d', { device: 'gpu-a' })]));
  assert.deepEqual(ms.map((m) => [m.alias, m.local, m.orphan]), [['', true, false], ['gpu-a', false, false], ['mac', false, false], ['?', false, true]]);
  assert.deepEqual(ms.map((m) => m.paths.map((p) => p.name)), [['a'], ['d'], ['b'], ['c']]);
  assert.equal(ms[0].row, LOCAL);
  assert.equal(ms[3].title, '不在设备名单里');
  assert.equal(W.machinesHead(ms), '3 台 · 4 条常用路径', '不在名单里的那张不算一台');
  // 没推设备页（没开多设备）：只有本机一张，路径都在本机
  const solo = W.machines(null, repos([item('a'), item('b')]));
  assert.deepEqual(solo.map((m) => [m.title, m.paths.length]), [['本机', 2]]);
  // 旧 Covey 只有监控节点 items
  const old = W.machines({ summary: '', items: [{ alias: 'gpu-a', title: 'GPU A', line: '', grey: false, local: false }] }, repos([]));
  assert.deepEqual(old.map((m) => m.title), ['本机', 'GPU A']);
});

test('折叠：一台超过 8 条时露前 8 条，已冻结的另折成一行；链接指到收着的那条时整台展开', () => {
  const ps = Array.from({ length: 11 }, (_, i) => item(`p${i}`));
  const frozen = [item('old1', { status: 'frozen' }), item('old2', { status: 'frozen' })];
  const f = W.foldPaths([...ps, ...frozen], { open: false, frozenOpen: false });
  assert.equal(W.FOLD_AT, 8);
  assert.deepEqual([f.shown.length, f.hidden, f.frozen.map((p) => p.name)], [8, 3, ['old1', 'old2']]);
  assert.deepEqual([W.foldPaths(ps.slice(0, 8), { open: false, frozenOpen: false }).hidden], [0], '正好 8 条不收');
  const open = W.foldPaths([...ps, ...frozen], { open: true, frozenOpen: true });
  assert.deepEqual([open.shown.length, open.hidden, open.frozen.length], [13, 0, 0]);
  assert.equal(W.foldPaths([...ps, ...frozen], { open: false, frozenOpen: false, focus: 'p10' }).hidden, 0, '指到第 11 条：展开');
  assert.deepEqual(W.foldPaths([...ps, ...frozen], { open: false, frozenOpen: false, focus: 'old2' }).frozen, [], '指到冻结的：冻结的也展开');
  assert.equal(W.pathsTitle({ local: true, title: '本机', orphan: false }, 4), '本机上的常用路径 · 4');
  assert.equal(W.pathsTitle({ local: false, title: '训练机 A', orphan: false }, 1), '训练机 A 上的常用路径 · 1');
  assert.deepEqual(W.pathTags(item('x', { kind: 'dir', status: 'readonly' })).map((t) => t.text), ['目录', '只读']);
});

test('产物目录模板：变量写成中文淡色块、按天还是每轮的例子、校验照 Covey 的规则、只发变了的几项', () => {
  const t = '{home}/misc-tasks/runs/{date}-{slug}-{topic8}/{run}';
  assert.deepEqual(W.templateParts(t).map((p) => (p.v ? `[${p.text}]` : p.text)).join(''), '[主目录]/misc-tasks/runs/[日期]-[短名]-[话题 8 位]/[这一轮]');
  assert.deepEqual(W.templateParts('{home}/{x}/a'), [{ text: '主目录', v: 'home' }, { text: '/{x}/a' }], '不认识的变量原样当字');
  const now = new Date(2026, 10, 29, 14, 32).getTime() / 1000;
  assert.equal(W.templateExample(t, { home: '/absolute/work/', scope: 'topic_day', now }), '/absolute/work/misc-tasks/runs/20261129-login-page-a1b2c3d4/20261129');
  assert.equal(W.templateExample(t, { home: '/absolute/work', scope: 'turn', now }), '/absolute/work/misc-tasks/runs/20261129-login-page-a1b2c3d4/20261129-1432-ab12');
  assert.equal(W.shortExample('/absolute/work/tasks/x', '/absolute/work'), '…/tasks/x');
  assert.equal(W.templateIn('{主目录}/tasks/runs/{日期}-T{话题号}/{这一轮}'), '{home}/tasks/runs/{date}-T{no}/{run}');
  assert.equal(W.templateOut('{home}/a/{run}'), '{主目录}/a/{这一轮}');
  assert.equal(W.templateError('{home}/tasks/runs/{date}-T{no}-{slug}/{run}', true), '');
  assert.equal(W.templateError('{home}/tasks/sessions/{date}-T{no}-{slug}', false), '');
  assert.match(W.templateError('/tmp/{no}/{run}', true), /主目录/u);
  assert.match(W.templateError('{home}/a/{who}/{no}/{run}', true), /不认识/u);
  assert.match(W.templateError('{home}/../{no}/{run}', true), /\.\./u);
  assert.match(W.templateError('{home}/runs/{date}/{run}', true), /话题号/u);
  assert.match(W.templateError('{home}/runs/{no}', true), /这一轮/u);
  assert.match(W.templateError('{home}/s/{no}/{run}', false), /不能带/u);
  assert.match(W.templateError('', true), /不能为空/u);
  const cur = { runs_template: '{home}/r/{no}/{run}', sessions_template: '{home}/s/{no}', cache_env: false, run_scope: 'topic_day', configured: true };
  assert.equal(W.configPayload(cur, { runs: '{主目录}/r/{话题号}/{这一轮}', sessions: '{home}/s/{no}', scope: 'topic_day' }), null, '没变不发');
  assert.deepEqual(W.configPayload(cur, { runs: '{home}/r/{no}/{run}', sessions: '{home}/s/{no}', scope: 'turn' }), { what: 'home_config', run_scope: 'turn' });
  assert.deepEqual(W.configPayload({ ...cur, configured: false }, { runs: '{home}/r/{no}/{run}', sessions: '{home}/s/{no}', scope: 'topic_day' }),
    { what: 'home_config', runs_template: '{home}/r/{no}/{run}', sessions_template: '{home}/s/{no}', run_scope: 'topic_day' }, '没配过 home.json：几项都带上');
  assert.equal(W.configPayload(cur, { runs: '/bad/{run}', sessions: '{home}/s/{no}', scope: 'turn' }), null, '不对的不发');
});

test('主目录一行事实和换主目录的横幅：等空闲能取消、重启中没有按钮、完成「知道了」、换回了「再试一次」、等太久「再等等」', () => {
  assert.equal(W.bytesWord(2.3 * 1024 ** 4), '2.3 TB');
  assert.equal(W.bytesWord(512 * 1024 ** 3), '512 GB');
  assert.equal(W.homeFacts({ can: { edit: true, switch: true }, free: { bytes: 2.3 * 1024 ** 4 } }, 3), '可写 · 磁盘剩余 2.3 TB · 3 个话题在做');
  const ago = (sec, now) => (now - sec < 60 ? '刚刚' : `${Math.round((now - sec) / 60)} 分钟前`);
  assert.equal(W.localFacts({ node: { now: { at: 100 } } }, 130, ago), '主目录在这台机器上 · 监控刚刚更新', '刚刚不写成“更新于 刚刚”');
  assert.equal(W.localFacts({ node: { now: { at: 100 } } }, 400, ago), '主目录在这台机器上 · 监控更新于 5 分钟前');
  assert.equal(W.localFacts(null, 400, ago), '主目录在这台机器上');
  const sw = (state, extra = {}) => ({ id: 'hs-1', state, from: '/absolute/work', to: '/absolute/team-work', mode: 'adopt', waiting: [], since: 1000, error: '', ...extra });
  assert.equal(W.switchBanner(null, 0), null);
  assert.equal(W.switchBanner(sw('checked'), 0), null, '只是检查过不画');
  const wait = W.switchBanner(sw('waiting', { waiting: ['代答批次在发送'] }), 1040);
  assert.deepEqual([wait.tone, wait.acts], ['run', ['cancel']]);
  assert.match(wait.text, /等代答批次在发送（已等 40 秒）/u);
  assert.deepEqual(W.switchBanner(sw('restarting'), 0).acts, []);
  assert.deepEqual(W.switchBanner(sw('done'), 0), { tone: 'done', text: '主目录已换成 /absolute/team-work，在做的话题留在原目录做完', acts: ['ok'] });
  const back = W.switchBanner(sw('rolled_back', { error: '新目录写不进（权限不够）' }), 0);
  assert.deepEqual([back.tone, back.acts, back.text], ['fail', ['retry', 'ok'], '没换成，已换回 /absolute/work：新目录写不进（权限不够）']);
  assert.deepEqual(W.switchBanner(sw('timeout'), 0).acts, ['wait', 'cancel']);
  assert.equal(W.switching(sw('waiting')), true);
  assert.equal(W.switching(sw('done')), false);
});

test('抽屉：检查结果分条（绿勾、红叉、蓝色说明），两张单选卡按目录自动选，家目录被拒时写「路径不对，先改路径」', () => {
  const items = (bad = {}) => ['absolute', 'home_dir', 'system', 'data', 'install', 'parent', 'writable', 'same', 'local']
    .map((key) => ({ key, ok: !bad[key], words: bad[key] ?? '' }));
  const facts = (f = {}) => ({ exists: true, empty: false, entries: 214, agents: true, claude: false, seeded: false, git: false, free: 2.3 * 1024 ** 4, ...f });
  const ok = { ok: true, items: items(), facts: facts() };
  const rows = W.checkRows(ok);
  assert.deepEqual(rows.filter((r) => r.tone === 'ok').map((r) => r.text), ['是绝对路径，不是 /、家目录或系统目录', '不在 Covey 的数据目录和安装目录里', 'Covey 有写权限']);
  assert.ok(rows.some((r) => r.tone === 'info' && r.text === '目录已存在，最上层有 214 项，有 AGENTS.md，没有 CLAUDE.md'));
  assert.deepEqual(W.modeChoice(ok), { seed: false, adopt: true, pick: 'adopt', why: '这个目录不是空的，只能接管。' });
  assert.deepEqual(W.modeChoice({ ...ok, facts: facts({ exists: false, entries: 0 }) }), { seed: true, adopt: false, pick: 'seed', why: '目录还不存在，只能由 Covey 新建。' });
  assert.deepEqual(W.modeChoice({ ...ok, facts: facts({ empty: true, entries: 0 }) }).pick, 'seed', '空目录两张都能选，默认新建');
  assert.deepEqual(W.modeChoice({ ...ok, facts: facts({ seeded: true }) }).seed, true, '已有 .covey-home 的也算新建');
  const home = { ok: false, items: items({ home_dir: '这是家目录：话题会在家目录里到处放东西' }), facts: facts() };
  const hr = W.checkRows(home);
  assert.ok(hr.some((r) => r.tone === 'bad' && /家目录/u.test(r.text)));
  assert.ok(!hr.some((r) => r.text.startsWith('是绝对路径')), '家目录没过：第一行不打勾');
  assert.deepEqual(W.modeChoice(home).pick, null);
  assert.equal(W.drawerFoot({ input: '/home/me', checking: false, check: home, at: 0, now: 0, can: true, why: '' }), '路径不对，先改路径');
  assert.equal(W.drawerFoot({ input: '/a', checking: false, check: ok, at: 100, now: 102, can: true, why: '' }), '已检查 · 刚刚');
  assert.equal(W.drawerFoot({ input: '/a', checking: true, check: null, at: 0, now: 0, can: true, why: '' }), '检查中…');
  assert.equal(W.drawerFoot({ input: '/a', checking: false, check: ok, at: 0, now: 0, can: false, why: '换不了' }), '换不了');
  assert.equal(W.drawerFoot({ input: '/home/me', checking: false, check: home, at: 0, now: 0, can: false, why: '换不了' }), '路径不对，先改路径', '路径不对先说路径');
  assert.deepEqual(W.checkRows({ ok: false, items: [{ key: 'absolute', ok: false, words: '要写完整路径，从 / 开头' }], facts: facts({ exists: false }) }),
    [{ tone: 'bad', text: '要写完整路径，从 / 开头' }], '不是绝对路径：只有一条，不写目录的说明');
  assert.match(W.restartWords(3), /在做的 3 个话题留在原目录做完/u);
});

test('链接指到哪一块：?path=、?device=、?at=home|agents|skills|devices|suggest；?change=home 打开抽屉', () => {
  const L = (o) => ({ path: '', device: '', at: '', ...o });
  assert.equal(W.targetOf(L({ path: 'demo' }), { env: false, path: false }), 'ws-path-demo');
  assert.equal(W.targetOf(L({ device: 'gpu-a' }), { env: false, path: false }), 'ws-mach-gpu-a');
  for (const [at, id] of [['home', 'ws-home'], ['agents', 'ws-agents'], ['skills', 'ws-skills'], ['devices', 'ws-devices']]) assert.equal(W.targetOf(L({ at }), { env: false, path: false }), id);
  assert.equal(W.targetOf(L({ at: 'suggest' }), { env: true, path: true }), 'ws-suggest-env');
  assert.equal(W.targetOf(L({ at: 'suggest' }), { env: false, path: true }), 'ws-suggest-path');
  assert.equal(W.targetOf(L({ at: 'suggest' }), { env: false, path: false }), 'ws-agents');
  assert.equal(W.targetOf(L({ at: 'nope' }), { env: false, path: false }), '');
  assert.equal(W.wantsDrawer(new URLSearchParams('change=home')), true);
  assert.equal(W.wantsDrawer(new URLSearchParams('at=home')), false);
});

/* ---------- AGENTS.md 文档块 ---------- */
const AGENTS = '# 主目录\n\n- 先查常用路径\n\n- 命令设超时\n\n## 产物\n数据放 `runs/`，app\\_id 不进仓库。\n\n<!-- 注释 -->\n\n| a | b |\n|---|---|\n| 1 | 2 |\n';
// 手写的顶层记号（和 marked 的 lexer 一样：几个 raw 首尾相接是全文）
const TOKENS = [
  { type: 'heading', raw: '# 主目录\n\n' }, { type: 'list', raw: '- 先查常用路径\n\n- 命令设超时\n\n' }, { type: 'heading', raw: '## 产物\n' },
  { type: 'paragraph', raw: '数据放 `runs/`，app\\_id 不进仓库。\n' }, { type: 'space', raw: '\n' }, { type: 'html', raw: '<!-- 注释 -->\n\n' },
  { type: 'table', raw: '| a | b |\n|---|---|\n| 1 | 2 |\n' },
];
// 编辑器的写法：列表收紧、转义成 app\_id……（和原文不一样也没关系：没动就用原文）
const CANON = ['# 主目录', '- 先查常用路径\n- 命令设超时', '## 产物', '数据放 `runs/`，app\\_id 不进仓库。', '<!-- 注释 -->', '| a | b |\n|---|---|\n| 1 | 2 |'];

test('切块：几块和它们之间的空白；html 注释、表格原样当源码块；拼不回原文时 null', () => {
  const s = H.splitBlocks(TOKENS, AGENTS);
  assert.ok(s);
  assert.equal(s.lead, '');
  assert.deepEqual(s.blocks.map((b) => b.kind), ['md', 'md', 'md', 'md', 'raw', 'raw']);
  assert.deepEqual(s.blocks.map((b) => b.sep), ['\n\n', '\n\n', '\n', '\n\n', '\n\n', '\n']);
  assert.equal(s.blocks[1].raw, '- 先查常用路径\n\n- 命令设超时');
  assert.equal(H.splitBlocks(TOKENS, AGENTS.replace(/\n/gu, '\r\n')), null);
  assert.deepEqual(H.roughBlocks('a\n\n```\nx\n\ny\n```\n\nb'), ['a', '```\nx\n\ny\n```', 'b'], '粗切不切开代码块');
});

test('拼回：没动的块逐字节不变（空行、转义、结尾换行都照原文）；改一块只动那一块；新加的接在后面；拖动换位置；全删是空串', () => {
  const s = H.splitBlocks(TOKENS, AGENTS);
  const same = CANON.map((md, blk) => ({ blk, md }));
  assert.equal(H.assemble(s, same, CANON), AGENTS);
  const edited = same.map((p) => (p.blk === 3 ? { ...p, md: '数据放 `runs/` 下面。' } : p));
  const out = H.assemble(s, edited, CANON);
  assert.deepEqual(H.lineDiff(AGENTS, out).filter((d) => d.op !== '='), [
    { op: '-', text: '数据放 `runs/`，app\\_id 不进仓库。' }, { op: '+', text: '数据放 `runs/` 下面。' }]);
  const added = H.assemble(s, [...same, { blk: null, md: '- 新的一条\n' }], CANON);
  assert.ok(added.startsWith(AGENTS.replace(/\n$/u, '')) && added.endsWith('\n\n- 新的一条\n'));
  const moved = H.assemble(s, [same[0], same[2], same[3], same[1], same[4], same[5]], CANON);
  assert.ok(moved.includes('## 产物\n数据放'), '原来挨着的两块之间照原文（标题和段落之间没有空行）');
  assert.ok(moved.includes('不进仓库。\n\n- 先查常用路径\n\n- 命令设超时\n\n<!-- 注释 -->'), '挪动的块原文不变，前后空一行');
  assert.equal(H.assemble(s, [{ blk: 0, md: '' }], CANON), '');
  // 同一块拆成两个节点（回车）：这一组和原来不一样，按编辑器的写法
  const split = H.assemble(s, [same[0], { blk: 1, md: '- 先查常用路径\n- 命令设超时\n- 再一条' }, ...same.slice(2)], CANON);
  assert.ok(split.includes('- 先查常用路径\n- 命令设超时\n- 再一条\n\n## 产物'));
  // 自己的约定开头的空行（lead）照旧
  const own = H.splitBlocks([{ type: 'space', raw: '\n' }, { type: 'heading', raw: '## 自己的约定\n\n' }, { type: 'paragraph', raw: '写在这下面。\n' }], '\n## 自己的约定\n\n写在这下面。\n');
  assert.equal(H.assemble(own, [{ blk: 0, md: '## 自己的约定' }, { blk: 1, md: '写在这下面。' }], ['## 自己的约定', '写在这下面。']), '\n## 自己的约定\n\n写在这下面。\n');
});

test('标准段：标记恰好一对才拆（前面的、标准段、自己的约定），版本和节标题；不成对整份可改', () => {
  const rules = '<!-- covey-home-rules:begin v2（Covey 的标准段） -->\n# 主目录\n\n## 搜索纪律\n\n- 只搜仓库\n\n## 产物放哪\n\n- 放产物目录\n<!-- covey-home-rules:end -->\n';
  const own = '\n## 自己的约定\n\n写在这下面。\n';
  const p = H.rulesPart(`前言\n${rules}${own}`);
  assert.deepEqual([p.prefix, p.rules, p.own, p.version, p.heads], ['前言\n', rules, own, 2, ['搜索纪律', '产物放哪']]);
  assert.equal(H.headsLine(p.heads), '共 2 节：搜索纪律 · 产物放哪');
  assert.equal(H.rulesPart(rules.replace(' v2', '') + own).version, 0, '旧标记没有版本是 0');
  assert.equal(H.rulesPart(rules + rules + own), null, '两对');
  assert.equal(H.rulesPart(own), null, '没有');
  assert.equal(H.rulesPart('<!-- covey-home-rules:end -->\n<!-- covey-home-rules:begin v2 -->\n'), null, '结束在开始前面');
});

test('冲突：「在磁盘版基础上合并」把网页上新加或改过的块接到磁盘版末尾；对比按行，左右两栏把连着的删和加并排', () => {
  const base = '# A\n\n- 一\n\n- 二\n';
  const web = '# A\n\n- 一（网页改的）\n\n- 二\n\n- 三（网页加的）\n';
  const disk = '# A\n\n- 一\n\n- 二\n\n终端里加了一段。\n';
  const m = H.mergeAppend(base, web, disk);
  assert.equal(m.added, 2);
  assert.equal(m.text, '# A\n\n- 一\n\n- 二\n\n终端里加了一段。\n\n- 一（网页改的）\n\n- 三（网页加的）\n');
  assert.deepEqual(H.mergeAppend(base, base, disk), { text: disk, added: 0 }, '网页上没改：就是磁盘版');
  assert.deepEqual(H.mergeAppend(base, disk, disk).added, 0, '网页和磁盘改成一样的：不重复接');
  const d = H.lineDiff('a\nb\nc\n', 'a\nB\nc\nd\n');
  assert.deepEqual(d, [{ op: '=', text: 'a' }, { op: '-', text: 'b' }, { op: '+', text: 'B' }, { op: '=', text: 'c' }, { op: '+', text: 'd' }]);
  assert.deepEqual(H.diffStat(d), { added: 2, removed: 1 });
  assert.deepEqual(H.sideBySide('a\nb\nc', 'a\nB\nc\nd'), [
    { l: 'a', r: 'a', kind: 'same' }, { l: 'b', r: 'B', kind: 'mod' }, { l: 'c', r: 'c', kind: 'same' }, { l: null, r: 'd', kind: 'add' }]);
  const many = Array.from({ length: 30 }, (_, i) => `行 ${i}`).join('\n');
  const h = H.hunks(H.lineDiff(many, many.replace('行 15', '改 15')), 2);
  assert.deepEqual(h.map((x) => (x.op === 'skip' ? `…${x.n}` : x.op)), ['…13', '=', '=', '-', '+', '=', '=', '…12']);
  assert.equal(H.phaseWords('saved', { claude: 'same' }), '已保存 · 已同步 CLAUDE.md');
  assert.equal(H.phaseWords('saved', { claude: 'absent' }), '已保存', '接管的主目录没有 CLAUDE.md：不提');
  assert.equal(H.claudeWords('differs'), 'CLAUDE.md 和 AGENTS.md 内容不同，没有同步');
  assert.equal(H.lessEscapes('配置 app\\_id 和 COVEY\\_HOME；`a\\_b` 不动；\\_开头的不动\n```\nx\\_y\n```'), '配置 app_id 和 COVEY_HOME；`a\\_b` 不动；\\_开头的不动\n```\nx\\_y\n```');
});

test('历史：一行一份快照（新的在前、最多 30 份），配上存下它的那次保存加减了几行', () => {
  const snaps = Array.from({ length: 32 }, (_, i) => ({ name: `2026113${i % 2}-0${i % 10}0000-0000000${i % 10}.md`, at: 1764400000 - i * 60, size: 6340 }));
  const log = [{ at: 1, file: 'AGENTS.md', from_sha: 'a', to_sha: 'b', by: 'web', op: 'save', snapshot: snaps[0].name, claude: 'absent', added: 3, removed: 1 },
    { at: 1, file: '.ignore', from_sha: 'a', to_sha: 'b', by: 'web', op: 'save', snapshot: snaps[1].name, claude: '', added: 9, removed: 9 }];
  const rows = W.historyRows(snaps, log, 'AGENTS.md');
  assert.equal(rows.length, 30);
  assert.deepEqual([rows[0].added, rows[0].removed, rows[1].added], [3, 1, 0], '.ignore 的那行不算到 AGENTS.md 上');
  assert.match(W.historyLine(rows[0]), /修改前的版本 · 6\.2 KB · 改动 \+3 −1$/u);
  assert.deepEqual(W.ignoreLines('# 注释\n*-data/\n').map((l) => l.comment), [true, false]);
  assert.deepEqual(W.pruneShown([1, 2, 3, 4, 5], false), { shown: [1, 2, 3], more: 2 }, '可清理的 worktree 多于 3 个只露 3 个');
  assert.deepEqual(W.pruneShown([1, 2, 3, 4, 5], true), { shown: [1, 2, 3, 4, 5], more: 0 });
  assert.deepEqual(W.pruneShown([1, 2], false), { shown: [1, 2], more: 0 });
  assert.deepEqual(W.peekLines({ head: Array.from({ length: 20 }, (_, i) => `l${i}`).join('\n'), lines: 46 }, 12).lines.length, 12);
});

test('页面源码：拆成 Workspace、HomeDrawer、HomeDoc、MachineCard、PathRows；监控图原样复用；文档块编辑器用 TipTap 的 Markdown；历史按需读快照', () => {
  const ws = src('Workspace.tsx');
  for (const have of ['<HomeBlock ', '<HomeDocBlock ', '<SkillsIgnore ', '<MachinesBlock ', '<SwitchBanner ', '<HomeDrawer ', 'W.targetOf(link', 'W.wantsDrawer(sp)', '<RangeSwitch ']) assert.ok(ws.includes(have), have);
  const order = ['<SwitchBanner ', '<HomeBlock ', '<MachinesBlock ', '<HomeDocBlock ', '<SkillsIgnore '].map((x) => ws.indexOf(x));
  assert.deepEqual(order, [...order].sort((a, b) => a - b), '从上到下：横幅、主目录、本机与设备、AGENTS.md、高级区内的技能和搜索排除');
  const mc = src('MachineCard.tsx');
  assert.ok(mc.includes('<DeviceMonitor r={r} range={c.range} now={now} />') && mc.includes('W.NO_MONITOR') && mc.includes('DM.RANGE_KEY'));
  // 主目录文档拆出写入 AGENTS.md 的卡、历史对比和发件小工具（T1171）：接起来读
  const doc = ['HomeDoc.tsx', 'EnvCard.tsx', 'HomeHistory.tsx', 'homeOps.ts'].map(src).join('\n');
  for (const have of ["from '@tiptap/markdown'", 'H.assemble(', "what: 'home_snapshot_peek'", "what: 'home_file_restore'", "what: 'home_file_save'", 'base_sha: s.saved.sha', 'own: text', '改用磁盘上的版本', '在磁盘版基础上合并', '看对比', 'Covey 标准段', '自己的约定 · Covey 升级时保留', '对之后新开的话题生效']) assert.ok(doc.includes(have), have);
  const dr = src('HomeDrawer.tsx');
  for (const have of ["what: 'home_check'", "what: 'home_set'", 'CHECK_MS = 400', '路径不对，先改路径', '保存并重启 Covey', '在 AGENTS.md 开头加上 Covey 标准段']) assert.ok(dr.includes(have) || src('workspace.ts').includes(have), have);
  const pr = src('PathRows.tsx');
  assert.ok(pr.includes('W.peekLines(peek, 12)') && pr.includes('网页不读取远端文件'));
  const css = src('workspace.css');
  assert.match(css, /\.cv \.ws-drawer\{[^}]*width:520px/u);
  assert.match(css.slice(css.indexOf('@media (max-width:767px)')), /\.cv \.ws-drawer\{[^}]*height:92dvh/u);
  assert.match(css.slice(css.indexOf('@media (max-width:767px)')), /\.cv \.ws \.btn,\.cv \.ws-drawer \.btn\{min-height:40px\}/u);
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/iu);
});

/* ---------- v57：角色规则和页首「这一轮会带什么」（roleRules.ts、RoleRules.tsx） ---------- */
const block = (text = '', extra = {}) => ({
  default: { text: '[负责人规则]\n- 只读', chars: 6000 },
  added: { text, chars: Array.from(text).length, sha: text ? 'a'.repeat(64) : '', said: text ? 43 + Array.from(text).length : 0, head: 43 },
  history: [], ...extra,
});
const rulesOf = (lead = block()) => ({
  limit: 1500, butler: { ...block(), added: { ...block().added, head: 42 } }, lead,
  turns: [
    { role: 'butler', label: '管家', total: 14147, layers: [], left_out: '不含主人这条消息' },
    { role: 'lead', label: '负责人', total: 13474 + lead.added.said, layers: [], left_out: '' },
    { role: 'topic', label: '话题', total: 10007, layers: [], left_out: '' },
  ],
});

test('角色规则：字数按码点、去首尾空白，和 Covey 一样；保存前说多带多少字、给谁、这一轮约多少字', () => {
  assert.equal(R.charsOf('  - 估工期给区间。\n'), 9);
  assert.equal(R.charsOf('😀'), 1, '一个表情算一个字');
  const rules = rulesOf();
  const add = R.impact(rules, 'lead', '- 估工期给区间。');
  assert.deepEqual([add.chars, add.delta, add.after, add.bad], [9, 52, 13526, false]);
  assert.equal(add.words, '保存后每个专项的负责人每一轮都带上，多 52 字（+1%），这一轮约 13,526 字');
  assert.match(R.impact(rules, 'butler', '- 先报结论。').words, /^保存后管家每一轮都带上，多 49 字/u);
  // 改短、清空
  const had = rulesOf(block('- 第一条。\n- 第二条。'));
  assert.match(R.impact(had, 'lead', '- 第一条。').words, /少 7 字/u);
  assert.equal(R.impact(had, 'lead', '').words, `保存后清空追加，负责人回到默认规则，少 ${had.lead.added.said} 字（−1%）`);
  // 超过上限：保存不了
  const over = R.impact(rules, 'lead', '字'.repeat(1503));
  assert.deepEqual([over.bad, over.over], [true, 3]);
  assert.equal(over.words, '超出 3 字，最多 1,500 字，保存不了');
});

test('角色规则：编辑状态——没改、改了、别处改过（开始改时的 sha 和现在的不一样）', () => {
  const b = block('- 第一条。');
  assert.equal(R.editState(b, null, b.added.sha), 'clean');
  assert.equal(R.editState(b, '- 第一条。', b.added.sha), 'clean');
  assert.equal(R.editState(b, '- 第一条。\n- 第二条。', b.added.sha), 'dirty');
  assert.equal(R.editState(b, '- 第一条。\n- 第二条。', 'b'.repeat(64)), 'conflict');
  assert.equal(R.saidOf(b, 0), 0, '没有追加，一轮不多带');
  assert.equal(R.saidOf(b, 10), 53);
});

test('这一轮会带什么：每层的标记和字数写法；历史一行', () => {
  assert.equal(R.LAYER_MARKS.covey.label, '只读');
  assert.equal(R.LAYER_MARKS.role.label, '只读');
  assert.equal(R.LAYER_MARKS.mine.label, '你加的');
  assert.equal(R.layerChars({ chars: null }), '读不到');
  assert.equal(R.layerChars({ chars: 0 }), '—');
  assert.equal(R.layerChars({ chars: 4228 }), '4,228 字');
  assert.equal(R.turnWord({ label: '管家', total: 14147 }), '管家 约 14,147 字');
  const at = new Date(2026, 10, 30, 2, 14).getTime() / 1000;
  assert.equal(R.keptLine({ at, chars: 286 }), '11-30 02:14 改之前的 · 286 字');
  assert.equal(W.AT_IDS.rules, 'ws-rules');
  assert.equal(W.targetOf({ path: '', device: '', at: 'turns' }, { env: false, path: false }), 'ws-turns');
});

test('页面源码：主目录、本机与设备、AGENTS.md 在首屏，提示词字数与角色规则收在高级折叠区；改追加带读到的 sha', () => {
  const ws = src('Workspace.tsx');
  const order = ['<SwitchBanner ', '<HomeBlock ', '<MachinesBlock ', '<HomeDocBlock ', 'data-testid="workspace-advanced"', '<TurnSummary ', '<RoleRulesBlock ', '<SkillsIgnore '].map((x) => ws.indexOf(x));
  assert.ok(order.every((i) => i > 0));
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  const rr = src('RoleRules.tsx');
  for (const have of ["what: 'role_rule_save'", "what: 'role_rule_reset'", "what: 'role_rule_restore'", 'base_sha: base', 'base_sha: b.added.sha',
    '只读 · 随 Covey 版本更新', '我的追加', '恢复默认', '换成现在的', '用我的覆盖', 'R.impact(rules, role, text)', 'HOME_FILES_KEY']) assert.ok(rr.includes(have), have);
  const css = src('workspace.css');
  assert.match(css.slice(css.indexOf('@media (max-width:1023px)')), /\.cv \.ws-turns-grid\{grid-template-columns:minmax\(0,1fr\)\}/u, '窄屏三栏叠成一栏');
});

test('工作空间待确认路径与环境建议默认收起为单行折叠条，首帧仅在 v43 下等 review 并设 1.5 秒兜底上限', () => {
  assert.equal(W.REVIEW_WAIT_MS, 1500);
  // memoryMode 还在 loading 或走旧版 v37 兜底时，绝不阻塞工作空间首屏
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: false, memoryMode: 'loading', reviewLoading: true, reviewTimedOut: false }), false);
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: false, memoryMode: 'v37', reviewLoading: true, reviewTimedOut: false }), false);
  // v43 下等待 review.loading，但超过 1.5 秒兜底后立刻放行首屏
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: false, memoryMode: 'v43', reviewLoading: true, reviewTimedOut: false }), true);
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: false, memoryMode: 'v43', reviewLoading: true, reviewTimedOut: true }), false);
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: false, memoryMode: 'v43', reviewLoading: false, reviewTimedOut: false }), false);
  // 设置或主目录文件本身仍在加载时照常等待
  assert.equal(W.workspaceLoading({ settingsLoading: true, hasHome: true, filesLoading: false, memoryMode: 'v43', reviewLoading: false, reviewTimedOut: true }), true);
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: true, filesLoading: true, memoryMode: 'v43', reviewLoading: false, reviewTimedOut: true }), true);
  assert.equal(W.workspaceLoading({ settingsLoading: false, hasHome: false, filesLoading: true, memoryMode: 'v43', reviewLoading: false, reviewTimedOut: true }), false);

  const ws = src('Workspace.tsx');
  assert.match(ws, /data-testid="workspace-review-path-strip"/u);
  assert.match(ws, /data-testid="workspace-review-path-toggle"/u);
  assert.match(ws, /const wantSuggest: boolean = link\.at === 'suggest';/u);
  assert.match(ws, /const \[pathOpen, setPathOpen\] = useState<boolean>\(wantSuggest\);/u);
  assert.doesNotMatch(ws, /mode === 'loading' \|\| review\.loading/u, '不再在 memory:index 加载阶段阻塞工作空间首屏');
  assert.match(ws, /const waitReview: boolean = mode === 'v43' && review\.loading;/u);
  assert.match(ws, /W\.REVIEW_WAIT_MS/u);
  assert.match(ws, /W\.workspaceLoading\(/u);
  assert.match(ws, /if \(!primed && loadingNow\)/u, '首帧画完后锁定，后台新键不卸载正在编辑的文档');
  assert.match(ws, /className="ws-skel"/u);
  assert.match(ws, /suggestOpen=\{link\.at === 'suggest'\}/u);
  const doc = src('HomeDoc.tsx');
  assert.match(doc, /data-testid="workspace-review-env-strip"/u);
  assert.match(doc, /data-testid="workspace-review-env-toggle"/u);
  assert.match(doc, /const \[envOpen, setEnvOpen\] = useState<boolean>\(suggestOpen\);/u);
  assert.match(doc, /useLayoutEffect\(\(\) => \{/u, '首帧绘制前同步载入正文，避免编辑器高度突变推动下方区块');
  const css = src('workspace.css');
  assert.match(css, /\.cv \.ws-skel\{min-height:360px\}/u);
});
