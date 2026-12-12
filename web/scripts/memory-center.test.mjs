// 记忆页（数据约定 v45，一页式，client/src/cv/memoryCenter.ts）的纯函数：拉哪些键、条目按“管哪儿”分组（全局、专项按最近活跃、话题）、
// 组内排序与小节、超额提示、搜索（含你答过的决定）、?code= 和 ?scope= 定位、待审核每条的说明、16 个动作的 payload
// （过服务端 checkMemoryEdit 的 v43 校验）、⌘K 标题秒搜、记录。数据用 tests/golden/web_memory_v43.json（v45 形状，合成数据）。
// 跑：npm run test:memcenter
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as C from '../client/src/cv/memoryCenter.ts';
import * as V from '../client/src/cv/memoryCanvas.ts';
import { checkMemoryEdit } from '../server/modules/workbench/workbench.memory-edit.ts';
import { MEMORY_EDIT_ACTIONS_V43, MEMORY_KEY_RE } from '../shared/api.interface.ts';

const golden = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'tests', 'golden', 'web_memory_v43.json'), 'utf8'));
const K = golden.keys;
const idx = K['memory:index'];
const pool = () => C.poolOf(K['memory:global'], K['memory:topics'], [K['memory:p:demo01']]);
const passes = (p) => assert.doesNotThrow(() => checkMemoryEdit(p, {}), JSON.stringify(p));

test('合成一池：三处的条目都在，话题条目补上话题 key 和 T 号，专项名和话题名能查', () => {
  const p = pool();
  assert.equal(p.entries.length, 5);
  assert.equal(p.review.length, 4);
  assert.equal(p.log.length, 2);
  assert.equal(p.projects.demo01, '演示专项');
  assert.deepEqual(p.topics.t001, { number: 12, title: '演示话题' });
  const dup = C.poolOf(K['memory:global'], null, [{ key: 'p:x1y2z3', title: 'X', entries: [K['memory:global'].entries[0]] }]);
  assert.equal(dup.entries.length, 2, '同 key 只留一条');
});

test('往上提：话题 → 专项（没有专项就全局），专项 → 全局，全局不能再提', () => {
  assert.deepEqual(C.promoteTarget({ scope: 'topic', project_key: 'demo01' }), { scope: 'project', project_key: 'demo01' });
  assert.deepEqual(C.promoteTarget({ scope: 'topic' }), { scope: 'global' });
  assert.deepEqual(C.promoteTarget({ scope: 'project', project_key: 'demo01' }), { scope: 'global' });
  assert.equal(C.promoteTarget({ scope: 'global' }), null);
});

test('编辑框：标题、正文必填，按 index.limits 数字（决定 600）', () => {
  const l = C.limitsOf(idx, 'rule');
  assert.deepEqual(l, { title: 40, text: 200, why: 200 });
  assert.equal(C.limitsOf(idx, 'decision').text, 600);
  assert.equal(C.limitsOf(null, 'decision').text, 600);
  assert.equal(C.draftProblem({ title: '', text: 'x' }, l), '要写标题');
  assert.equal(C.draftProblem({ title: 'x', text: ' ' }, l), '要写正文');
  assert.equal(C.draftProblem({ title: '字'.repeat(41), text: 'x' }, l), '标题最多 40 字');
  assert.equal(C.draftProblem({ title: 'x', text: '字'.repeat(201) }, l), '正文最多 200 字');
  assert.equal(C.draftProblem({ title: 'x', text: 'y', why: '字'.repeat(201) }, l), '原因最多 200 字');
  assert.equal(C.draftProblem({ title: 'x', text: 'y' }, l), '');
  assert.equal(C.charCount('😀测试'), 3);
});

test('一轮下“带了 N 条记忆”：用到的和带入的两份清单不按下标配对，标题查 memory:index.titles，查不到只留短码', () => {
  const titles = [['R7K2', '提交前先跑测试', 'k1'], ['D3MX9', '部署走灰度', 'k2'], ['Q1W2', '旧仓库不要动', 'k3']];
  // 用到的是后半段那条：不能被配成 codes[0]
  const r = C.turnMemoryRows({ used: [{ code: 'D3MX9', title: '部署走灰度' }], codes: ['R7K2', 'D3MX9', 'Q1W2', 'ZZZZ'] }, titles);
  assert.deepEqual(r.used, [{ code: 'D3MX9', title: '部署走灰度' }]);
  assert.deepEqual(r.carried, [{ code: 'R7K2', title: '提交前先跑测试' }, { code: 'Q1W2', title: '旧仓库不要动' }, { code: 'ZZZZ', title: '' }]);
  // 旧 Bridge：used 只有标题（code 空），不渲染成链接，也不影响 codes 的列出；没有 titles 就只给短码
  const old = C.turnMemoryRows({ used: [{ code: '', title: '只有标题' }], codes: ['R7K2'] }, null);
  assert.deepEqual(old.used, [{ code: '', title: '只有标题' }]);
  assert.deepEqual(old.carried, [{ code: 'R7K2', title: '' }]);
  // used 空、codes 非空也有内容可展开
  assert.equal(C.turnMemoryRows({ used: [], codes: ['R7K2'] }, titles).carried.length, 1);
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'AnswerFoot.tsx'), 'utf8');
  assert.match(src, /codes\.length > 0/u);
  assert.doesNotMatch(src, /mem\.codes\[i\]/u);
  assert.doesNotMatch(src, /\{mem\.used\.length \? \(\s*<button/u);
  // 旧格式任务记录只有 M 号：两份清单都空，不给一个点开是空的按钮（CUA C13 复验）
  const empty = C.turnMemoryRows({ used: [], codes: [] }, titles);
  assert.deepEqual([empty.used.length, empty.carried.length], [0, 0]);
  assert.match(src, /memCanOpen: boolean = !!memRows && \(memRows\.used\.length > 0 \|\| memRows\.carried\.length > 0\)/u);
  assert.match(src, /\{memCanOpen \? \(\s*<button/u);
});

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机底栏、页头、共用的导航零件（T1171），接起来读 */
const shellSrc = () => ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map((f) => readFileSync(join(SRC, 'cv', f), 'utf8')).join('\n');

test('首屏：非话题页（记忆中心、设置）晚 3 秒再预热话题，话题页和大厅马上开始', async () => {
  const W = await import('../client/src/data/warmup.ts');
  assert.equal(W.warmupDelay('/'), 0);
  assert.equal(W.warmupDelay('/topics/abc'), 0);
  assert.equal(W.warmupDelay('/memory'), 3000);
  assert.equal(W.warmupDelay('/memory/review'), 3000);
  assert.equal(W.warmupDelay('/settings/memory'), 3000);
  assert.equal(W.warmupDelay('/memoryx'), 0);
  // 只看打开网页时的首屏路由：之后切页不重排预热
  const shell = shellSrc();
  assert.match(shell, /useState<number>\(\(\) => warmupDelay\(loc\.pathname\)\)/u);
  assert.match(shell, /useWarmup\(warmDelay\)/u);
  // T1081：首次快照从线上取到、浏览器空闲以后才预热，走预取队列（同时最多 2 个、导航时取消）
  const wb = readFileSync(join(SRC, 'hooks', 'use-prefetch.ts'), 'utf8');
  assert.match(wb, /cancelIdle = whenIdle\(\(\) => \{/u);
  assert.match(wb, /\}, delayMs\);/u);
  assert.match(wb, /const ready: boolean = snapshotFetched\(\) && !!data;/u);
});


/* ---------- v45：一页式 ---------- */
const E = (code, o = {}) => ({
  key: `k:${code}`, code, kind: 'rule', scope: 'global', title: `标题 ${code}`, text: `正文 ${code}`, status: 'active', said: 'owner', by: 'owner',
  origin: { at: 100 }, rev: `rev-${code}`, ...o,
});
const PROJ = { 'aaaaaa': '演示服务', 'bbbbbb': '发布流程', 'cccccc': '数据看板', 'dddddd': '没规矩的专项' };
const synth = (entries) => ({ entries, review: [], log: [], projects: PROJ, topics: { t1: { number: 12, title: '演示话题' } } });
const P1 = (code, pk, o = {}) => E(code, { scope: 'project', project_key: pk, ...o });

test('index：认 v45 和老 Covey 的 v43，更老的、缺字段的不认', () => {
  assert.equal(idx.version, 45);
  assert.equal(C.isMemoryIndex(idx), true);
  assert.equal(C.isMemoryIndex({ ...idx, version: 43 }), true);
  assert.equal(C.isMemoryIndex({ ...idx, version: 37 }), false);
  assert.equal(C.isMemoryIndex({ on: true, groups: [] }), false);
  assert.equal(C.isMemoryIndex(null), false);
});

test('拉哪些键：全局、话题、有记忆的专项；没有记忆的专项、index 自己、没有 rev 的、v45 前的预览和导入页都不拉', () => {
  assert.deepEqual(C.keysToLoad(idx).map((k) => k.key), ['memory:global', 'memory:p:demo01', 'memory:topics']);
  assert.equal(C.keysToLoad(idx).find((k) => k.key === 'memory:global').rev, 'gv1');
  const revs = { ...idx.revs, 'memory:previews': 'x', 'memory:import:0': 'y', 'memory:p:empty1': 'z', 'memory:p:newone': 'n' };
  const scopes = [...idx.scopes, { key: 'p:empty1', title: '空', counts: { rule: 0, decision: 0, note: 0, pending: 0 }, rev: 'z' }];
  assert.deepEqual(C.keysToLoad({ revs, scopes }).map((k) => k.key), ['memory:global', 'memory:p:demo01', 'memory:p:newone', 'memory:topics'], 'index 里没有摘要的专项照拉');
  assert.deepEqual(C.keysToLoad(null), []);
  assert.deepEqual(C.keysToLoad({ revs: { 'memory:global': '' } }), []);
  // v45 起不再推这两种键，但正则仍认（否则删不掉库里的旧行）
  assert.ok(MEMORY_KEY_RE.test('memory:previews') && MEMORY_KEY_RE.test('memory:import:3'));
});

test('记忆页按需拉取：挂载只拉全局记忆，展开话题、指定单专项或搜索时再按需加拉', () => {
  const all = [
    { key: 'memory:global', rev: 'g1' },
    { key: 'memory:p:a1', rev: 'pa1' },
    { key: 'memory:p:b2', rev: 'pb2' },
    { key: 'memory:topics', rev: 't1' },
  ];
  assert.deepEqual(C.keysOnDemand(all, { search: false, topics: false, scope: '' }).map((k) => k.key), ['memory:global']);
  assert.deepEqual(C.keysOnDemand(all, { search: false, topics: true, scope: '' }).map((k) => k.key), ['memory:global', 'memory:topics']);
  assert.deepEqual(C.keysOnDemand(all, { search: false, topics: false, scope: 'topics' }).map((k) => k.key), ['memory:global', 'memory:topics']);
  assert.deepEqual(C.keysOnDemand(all, { search: false, topics: false, scope: 'p:a1' }).map((k) => k.key), ['memory:global', 'memory:p:a1']);
  assert.deepEqual(C.keysOnDemand(all, { search: true, topics: false, scope: '' }).map((k) => k.key), ['memory:global', 'memory:p:a1', 'memory:p:b2', 'memory:topics']);
});

test('分组：全局、专项（最近活跃在前）、话题；没有在用规矩的专项不出现；决定不在分组里', () => {
  const entries = [
    E('R1'), E('R2', { said: 'summary', by: 'learn' }), E('N1', { kind: 'note', said: 'summary', by: 'learn' }),
    P1('R3', 'aaaaaa'), P1('R4', 'aaaaaa', { said: 'summary', by: 'lead' }), P1('R5', 'bbbbbb'), P1('N2', 'cccccc', { kind: 'note' }),
    P1('D1', 'aaaaaa', { kind: 'decision' }), P1('R6', 'dddddd', { status: 'archived' }),
    E('R7', { scope: 'topic', topic_key: 't1', topic_number: 12 }),
  ];
  const p = synth(entries);
  // 没有 updated：按 index 顺序
  assert.deepEqual(C.buildGroups(p, ['aaaaaa', 'bbbbbb', 'cccccc', 'dddddd']).map((g) => g.key), ['global', 'p:aaaaaa', 'p:bbbbbb', 'topics']);
  // 有 updated：新的在前，没有的排在后面
  assert.deepEqual(C.buildGroups(p, ['aaaaaa', 'bbbbbb'], { bbbbbb: 50 }).map((g) => g.key), ['global', 'p:bbbbbb', 'p:aaaaaa', 'topics']);
  const gs = C.buildGroups(p, ['aaaaaa', 'bbbbbb'], { aaaaaa: 9, bbbbbb: 50 });
  const all = gs.flatMap((g) => [...g.rules, ...g.sections.flatMap((s) => s.rows)]);
  assert.equal(all.some((e) => e.kind === 'decision'), false, '决定不在分组里');
  assert.deepEqual(C.defaultOpen(gs), new Set(['global', 'p:bbbbbb', 'p:aaaaaa']));
  const many = C.buildGroups(synth([P1('A', 'aaaaaa'), P1('B', 'bbbbbb'), P1('C', 'cccccc'), E('T', { scope: 'topic', topic_key: 't1' })]), ['aaaaaa', 'bbbbbb', 'cccccc']);
  assert.deepEqual([...C.defaultOpen(many)], ['p:aaaaaa', 'p:bbbbbb'], '只展开最近活跃的两个专项，话题默认折叠');
  assert.deepEqual(C.updatedOf([{ key: 'a', updated_at: 5 }, { key: 'b' }, { key: 'c', updated_at: 0 }]), { a: 5 });
});

test('组里：你定的规矩直接列，其余收进折叠小节；组标题带计数；资料和已收起各一节', () => {
  const entries = [
    E('R1', { origin: { at: 10 } }), E('R2', { origin: { at: 30 } }), E('R3', { said: 'summary', by: 'learn' }),
    E('N1', { kind: 'note', said: 'summary', by: 'learn' }), E('N2', { kind: 'note', status: 'archived' }), E('R9', { status: 'void' }),
    P1('P1', 'aaaaaa'), P1('P2', 'aaaaaa', { said: 'summary', by: 'lead' }), P1('P3', 'aaaaaa', { said: 'summary', by: 'lead' }),
    P1('PN', 'aaaaaa', { kind: 'note' }), P1('PS', 'aaaaaa', { status: 'archived' }), P1('PD', 'aaaaaa', { kind: 'decision' }),
  ];
  const [g, pj] = C.buildGroups(synth(entries), ['aaaaaa']);
  assert.equal(g.title, '全局 · 4 条', '全局组数规矩和资料');
  assert.equal(g.head, '长期规矩 · 3 条', '全局的规矩一段：长期规矩');
  assert.deepEqual(g.rules.map((e) => e.code), ['R2', 'R1'], '你定的直接列，新的在前');
  assert.deepEqual(g.sections.map((s) => s.title), ['自动学的 1 条', '工作资料 · 1 条', '已收起 2 条']);
  assert.deepEqual(g.sections.map((s) => !!s.open), [false, true, false], '全局的“工作资料”默认展开，别的折叠');
  assert.equal(g.sections[2].shelf, true);
  assert.deepEqual(g.sections[2].rows.map((e) => e.code).sort(), ['N2', 'R9'], '已收起 = 归档和作废的规矩、资料');
  assert.equal(pj.title, '专项「演示服务」 · 你定的 1 条 · 负责人记的 2 条');
  assert.deepEqual(pj.sections.map((s) => s.title), ['负责人记的 2 条 · 只在这个专项照做', '工作资料 1 条', '已收起 1 条']);
  assert.equal(pj.head, '', '专项组没有“长期规矩”这一行');
  assert.equal(pj.sections.some((s) => s.open), false, '专项的资料照旧折叠');
  // 规矩切成资料后短码不变（R6M64）：按 kind 归进“工作资料”，不按首字母
  const [g2] = C.buildGroups(synth([E('R6M64', { kind: 'note' }), E('RXWZZ')]));
  assert.deepEqual([g2.head, g2.rules.map((e) => e.code), g2.sections.map((s) => s.rows.map((e) => e.code))],
    ['长期规矩 · 1 条', ['RXWZZ'], [['R6M64']]]);
  const only = C.buildGroups(synth([E('N1', { kind: 'note' })]))[0];
  assert.deepEqual([only.title, only.head], ['全局 · 1 条', ''], '没有规矩时不写“每一轮都带”那一行');
  assert.deepEqual([pj.owner, pj.others, pj.total], [1, 2, 3]);
  assert.equal(C.groupTitle({ kind: 'topics', name: '话题', total: 2, owner: 2, others: 0 }), '话题 · 2 条');
  assert.equal(C.groupTitle({ kind: 'project', name: 'X', total: 2, owner: 0, others: 2 }), '专项「X」 · 负责人记的 2 条', '0 条的不写');
  // 行尾小标签：小节标题说过谁的就不再写；话题组里写 T 号
  const pool = synth([]);
  assert.deepEqual(C.rowTags(entries[0], { said: true, pool }), ['你定的']);
  assert.deepEqual(C.rowTags(entries[2], { said: false, pool }), []);
  assert.deepEqual(C.rowTags(E('T', { scope: 'topic', topic_key: 't1' }), { said: true, pool }), ['你定的', 'T12']);
});

test('超额：不画配额条，组标题后写“N 条只带标题”（只数在用规矩的 over_cap），0 不写', () => {
  const [g] = C.buildGroups(synth([E('R1'), E('R2', { over_cap: true }), E('R3', { over_cap: true }), E('R4', { over_cap: true, status: 'archived' })]));
  assert.equal(g.over, 2);
  assert.equal(C.overLine(g.over), '2 条只带标题');
  assert.equal(C.overLine(0), '');
  assert.equal(C.overLine(C.buildGroups(synth([E('R1')]))[0].over), '');
});

test('搜索：规矩、资料写它属于哪一组；决定写成“上次你答过：…（T12 · 11-26）”；再用 index.titles 补没取到的', () => {
  const entries = [
    E('R1', { title: '提交前先跑测试' }), P1('R2', 'aaaaaa', { title: '生产变更要确认', text: '测试环境除外' }),
    E('N1', { kind: 'note', title: '端口', text: '服务在 8080 端口', status: 'archived' }),
    E('R3', { scope: 'topic', topic_key: 't1', topic_number: 12, title: '话题只读' }),
    P1('D1', 'aaaaaa', { kind: 'decision', title: '先上线只读页', text: '第一版只做查看和审核', origin: { at: 1795000000, topic_number: 12 } }),
    P1('D2', 'aaaaaa', { kind: 'decision', title: '作废的测试决定', status: 'void' }),
  ];
  const pool = synth(entries);
  const titles = [['R1', '提交前先跑测试', 'k:R1'], ['RFAR1', '没取到的测试规矩', 'global:far'], ['NFAR2', '别的资料', 'global:far2']];
  const hits = C.searchMemory(pool, titles, '测试');
  assert.deepEqual(hits.map((h) => h.code), ['R1', 'R2', 'RFAR1'], '标题命中在前，正文命中其次，再补标题表里没取到的；作废的决定不搜');
  assert.equal(hits[0].line, '规矩 · 全局');
  assert.equal(hits[1].line, '规矩 · 专项「演示服务」');
  assert.equal(hits[2].entry, undefined);
  assert.equal(hits[2].line, '规矩');
  assert.equal(C.searchMemory(pool, titles, '8080')[0].line, '资料 · 全局 · 已收起', '已收起的也能搜到');
  assert.equal(C.searchMemory(pool, titles, '话题只读')[0].line, '规矩 · 话题 T12');
  const d = C.searchMemory(pool, titles, '只读页')[0];
  assert.equal(d.kind, 'decision');
  assert.match(d.line, /^上次你答过：第一版只做查看和审核（T12 · \d\d-\d\d）$/u);
  assert.equal(C.decisionLine({ text: '', title: '只有标题', origin: { at: 0 } }), '上次你答过：只有标题', '没有正文用标题，没有 T 号和日期不写括号');
  assert.equal(C.decisionLine({ text: '字'.repeat(80), title: 't', origin: { at: 0 }, topic_number: 7 }), `上次你答过：${'字'.repeat(60)}…（T7）`);
  assert.deepEqual(C.searchMemory(pool, titles, '  '), []);
  assert.deepEqual(C.searchMemory(pool, null, '不存在的词'), []);
  assert.equal(C.kindOfCode('DB2H5W'), 'decision');
  assert.equal(C.kindOfCode('nt6b3y'), 'note');
  // 类别以条目（标题表第 4 项）为准，旧标题表没有才按首字母
  assert.equal(C.kindOf({ code: 'R6M64', kind: 'note' }), 'note');
  assert.equal(C.kindOf({ code: 'R6M64' }), 'rule');
  assert.equal(C.kindOf({ code: 'R6M64', kind: 'bogus' }), 'rule');
  const turned = C.searchMemory(synth([]), [['R6M64', 'Covey 改完直接部署', 'global:r6', 'note']], '部署');
  assert.deepEqual([turned[0].kind, turned[0].line], ['note', '资料']);
  assert.equal(C.searchTitles([['R6M64', 'Covey 改完直接部署', 'global:r6', 'note']], 'r6m64')[0].kind, 'note');
  assert.equal(C.searchTitles([['R6M64', 'x', 'global:r6']], 'r6m64')[0].kind, undefined, '旧标题表三项照读');
  assert.equal(C.decisionHit(pool, 'd1').entry.code, 'D1');
  assert.equal(C.decisionHit(pool, 'R1'), null);
});

test('链接：?code= 展开它所在的组和小节，决定当作搜索结果；?scope= 认三种范围；/settings/memory/<页签>（以前的 /memory/<页签>）照样是这一页', () => {
  const entries = [E('R1'), P1('P1', 'aaaaaa'), P1('P2', 'aaaaaa', { said: 'summary', by: 'lead' }), P1('PS', 'aaaaaa', { status: 'archived' }), P1('D1', 'aaaaaa', { kind: 'decision' })];
  const pool = synth(entries);
  const groups = C.buildGroups(pool, ['aaaaaa']);
  const loc = (c) => C.locate(pool, groups, c);
  assert.deepEqual([loc('r1').group, loc('r1').section], ['global', ''], '你定的直接列：不用展开小节');
  assert.deepEqual([loc('P2').group, loc('P2').section], ['p:aaaaaa', 'others']);
  assert.deepEqual([loc('PS').group, loc('PS').section], ['p:aaaaaa', 'shelved']);
  assert.equal(loc('D1').decision, true);
  assert.equal(loc('NOPE'), null);
  assert.equal(loc(''), null);
  const q = (s) => new URLSearchParams(s);
  assert.deepEqual(C.parseLink(undefined, q('code=RK7M2Q&scope=p:abc123')), { code: 'RK7M2Q', scope: 'p:abc123', review: false, log: false });
  for (const s of ['global', 'topics', 'p:demo01']) assert.equal(C.parseLink(undefined, q(`scope=${s}`)).scope, s);
  assert.equal(C.parseLink(undefined, q('scope=all')).scope, '', '不认的范围当没有');
  assert.equal(C.parseLink(undefined, q('scope=p:')).scope, '');
  for (const tab of ['rules', 'decisions', 'notes', 'whatever']) assert.deepEqual(C.parseLink(tab, q('')), { code: '', scope: '', review: false, log: false }, tab);
  assert.equal(C.parseLink('review', q('')).review, true, '/memory/review 滚到待审核块');
  assert.equal(C.parseLink('log', q('')).log, true);
  assert.equal(C.parseLink(undefined, q('view=log')).log, true, '?view=log 记住在看记录');
  // T985：记忆收进设置左侧目录，链接都指 /settings/memory（以前的 /memory 带着参数跳过来）
  assert.equal(C.codeHref('RK7M2Q'), '/settings/memory?code=RK7M2Q');
  assert.equal(C.scopeHref('p:abc'), '/settings/memory?scope=p%3Aabc');
});

test('待审核：迁移项按专项折成一行汇总，其余逐条；每条一行灰字写是哪一种、采纳后会怎样；标题是正文开头就不重复', () => {
  const mk = (over) => ({ key: 'r', type: 'migrate', title: '', text: '', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01' }, created_at: 1, ...over });
  const rows = [mk({ key: 'a', text: '长文 A' }), mk({ key: 'b', text: '长文 B' }), mk({ key: 'c', suggest: { kind: 'rule', scope: 'global' } }), mk({ key: 'd', type: 'learn', created_at: 5 }), mk({ key: 'e', type: 'learn', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01', grant: 'deploy' }, created_at: 9 })];
  const { todo, groups } = C.reviewSplit(rows, { projects: { demo01: '推理服务快速部署' } });
  assert.deepEqual(todo.map((r) => r.key), ['e', 'd'], '新的在前');
  assert.deepEqual(groups.map((g) => [g.label, g.rows.length]), [['推理服务快速部署', 2], ['全局', 1]]);
  assert.equal(C.groupLine(groups[0]), '推理服务快速部署：2 条负责人约束在按规矩带');
  assert.equal(C.titleShown({ title: '提交前先跑测试', text: '提交前先跑测试，再推送' }), false);
  assert.equal(C.titleShown({ title: '提交前先跑测试…', text: '提交前先跑测试，再推送' }), false);
  assert.equal(C.titleShown({ title: '测试规矩', text: '提交前先跑测试' }), true);
  assert.equal(C.titleShown({ title: '只有标题', text: '' }), true);
  const pool = { projects: { demo01: '演示专项' } };
  const [learn, conflict, wider, grant] = K['memory:global'].review;
  // 待审核只剩两种（推断全局、放行类）和一次性的回滚冲突、旧版迁移；「不要」都是保持原样（T908 M3b）
  assert.equal(C.reviewLine(wider, pool), '建议加入全局规矩（点「不要」留在原处）');
  assert.equal(C.reviewLine(wider, pool), C.WIDER_WORDS);
  assert.equal(C.reviewLine(grant, pool), C.GRANT_WORDS);
  assert.equal(C.reviewLine(learn, pool), '建议加入全局规矩，采纳后每轮生效');
  assert.equal(C.reviewLine(mk({ type: 'learn', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01' } }), pool), '自动学习候选，采纳后生效');
  assert.equal(C.reviewLine(mk({ type: 'migrate', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01' } }), pool), '迁移自旧版，采纳后转为你定的规矩');
  assert.equal(C.reviewLine(conflict, pool), '与已有条目存在冲突');
  // v53：AGENTS.md 建议一行灰字和设置卡同一句；这一页只有「改记进记忆」（accept 带 to: 'memory'）和「不要」
  assert.equal(C.reviewLine(mk({ type: 'env', suggest: { kind: 'note', scope: 'global' } }), pool), C.ENV_WORDS);
  assert.deepEqual(C.keepInMemoryOp({ key: 'review:env:a1' }), { v: 43, action: 'accept', keys: ['review:env:a1'], to: 'memory' });
  for (const gone of ['lead', 'tidy', 'class3', 'candidate', 'import']) assert.equal(C.REVIEW_WORDS[gone], undefined, gone);
  assert.equal(C.reviewLine(mk({ type: 'nope' }), pool), C.REVIEW_OTHER);
  for (const r of [learn, conflict, wider, grant, ...rows]) assert.doesNotMatch(C.reviewLine(r, pool), /undefined|导入|体检|预览|改成资料|只关掉这一项/u, r.key);
  assert.equal(C.todoPending({ pending: 93, migrate: 90 }), 3, '角标口径不变：不含迁移项');
  assert.equal(C.todoPending({ pending: 90, migrate: 90 }), 0);
  assert.equal(C.todoPending({ pending: 5 }), 5);
  assert.equal(C.todoPending(undefined), 0);
  // B1：「设置」上是记忆、工作空间两项之和（pathsDevices.ts memoryPending + workspacePending = todoPending）
  assert.match(shellSrc(), /memoryPending\(mem\.index\?\.counts\)/u);
  assert.match(shellSrc(), /workspacePending\(mem\.index\?\.counts\)/u);
});

test('16 个动作：payload 都带 v: 43，都过服务端校验；动一条的带 base = 条目 rev；没有 import、ignore；batch 是记忆画布一次存的一批', () => {
  const p = pool();
  const rule = p.entries.find((e) => e.code === 'RK7M2Q');
  const topicNote = p.entries.find((e) => e.code === 'NT6B3Y');
  const dec = p.entries.find((e) => e.code === 'DB2H5W');
  const [learn, conflict] = p.review;
  const made = [
    C.addOp({ title: '提交前先跑测试', text: '提交前先跑相关测试。', kind: 'rule', scope: 'global' }),
    C.editOp(rule, { title: rule.title, text: '改过的正文', why: '' }),
    C.moveOp(rule, { scope: 'project', project_key: 'demo01' }),
    C.archiveOp(rule),
    C.restoreOp(rule),
    C.voidOp(dec, '决定已作废'),
    C.acceptOp(learn),
    C.rejectOp(learn),
    { ...C.op('accept_all', []) },
    { ...C.op('reject_all', []) },
    C.keepOp('keep_left', conflict),
    C.keepOp('keep_right', conflict),
    C.keepOp('keep_both', conflict),
    C.promoteOp(topicNote, C.promoteTarget(topicNote, 'demo01')),
    C.undoOp('u-0001'),
    V.batchOp([{ action: 'add', kind: 'rule', scope: 'global', text: '先给结论' }, { action: 'void', key: rule.key, base: rule.rev }]),
  ];
  assert.deepEqual(made.map((x) => x.action).sort(), [...MEMORY_EDIT_ACTIONS_V43].sort());
  for (const x of made) {
    assert.equal(x.v, 43);
    assert.ok(Array.isArray(x.keys));
    passes(x);
  }
  assert.equal('importOp' in C || 'ignoreOp' in C || 'allOp' in C, false);
  assert.equal(made[1].base, 'rrk7m2q');
  assert.equal(made[1].kind, 'rule', '改的时候带 kind，服务端按它数正文上限');
  assert.equal(made[2].base, 'rrk7m2q');
  assert.equal(made[3].base, 'rrk7m2q');
  assert.deepEqual(made[10].keys, ['global:g4d5e6', 'review:conflict:b2'], '左边是已有的，右边是新来的');
  assert.deepEqual(made[13].keys, ['topic:t001:n4e5f6']);
  assert.equal(made[13].project_key, 'demo01');
  assert.equal('why' in made[1], false, '空的不带');
  // 换管哪儿：话题要带 topic_key
  assert.deepEqual(C.moveOp(rule, { scope: 'topic', topic_key: 't001' }), { v: 43, action: 'move', keys: ['global:g1a2b3'], scope: 'topic', topic_key: 't001', base: 'rrk7m2q' });
  passes(C.moveOp(rule, { scope: 'topic', topic_key: 't001' }));
  // 决定正文能到 600 字
  passes(C.editOp(dec, { title: dec.title, text: '字'.repeat(600) }));
  assert.throws(() => checkMemoryEdit(C.editOp(rule, { title: rule.title, text: '字'.repeat(201) }), {}), /200/u);
  const acc = C.acceptOp(learn, { title: '回复先说结论再说原因', kind: 'rule', scope: 'project', project_key: 'demo01' });
  assert.equal(acc.title, '回复先说结论再说原因');
  assert.equal(C.acceptOp(learn, { title: learn.title }).title, undefined, '没改的不带');
  passes(acc);
});

test('⌘K：标题表秒搜，短码完全一样的最前，不分大小写，最多 n 条', () => {
  assert.deepEqual(C.searchTitles(idx.titles, '测试').map((h) => h.code), ['RK7M2Q']);
  assert.deepEqual(C.searchTitles(idx.titles, 'nq3x9a').map((h) => h.code), ['NQ3X9A']);
  assert.equal(C.searchTitles(idx.titles, '').length, 0);
  assert.equal(C.searchTitles(null, 'x').length, 0);
  const many = Array.from({ length: 30 }, (_, i) => [`R${i}`, `规矩 ${i}`, `global:g${i}`]);
  assert.equal(C.searchTitles(many, '规矩', 8).length, 8);
  assert.deepEqual(C.searchTitles([['RAB', 'x', 'k1'], ['RA', 'y', 'k2']], 'ra').map((h) => h.code), ['RA', 'RAB'], '完全一样的在前');
  const src = readFileSync(join(SRC, 'cv', 'Search.tsx'), 'utf8');
  assert.match(src, /KIND_WORD\[kindOf\(m\)\]/u);
});

test('记录：谁、做了什么、因为哪句话；Bridge 写进变更记录的动作都有中文词', () => {
  const [a, b] = K['memory:global'].log;
  assert.deepEqual(C.logLine(a), { who: '你', action: '采纳', title: '提交前先跑测试', because: 'T12 “提交之前先跑测试”' });
  assert.equal(C.logLine(b).because, '');
  for (const act of MEMORY_EDIT_ACTIONS_V43) assert.ok(C.ACTION_WORD[act], act);
  assert.ok(C.ACTION_WORD.import && C.ACTION_WORD.ignore, '旧的变更记录里还有导入、留在原工具');
  const bridge = ['add', 'edit', 'archive', 'restore', 'void', 'settle', 'supersede', 'kind', 'confirm', 'move', 'undo', 'accept', 'reject', 'keep_left', 'keep_right', 'keep_both'];
  const core = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'covey');
  for (const f of ['core/memstore.py', 'core/memory_review.py', 'app/web/web_memory.py', 'app/memory/memory_tidy.py']) {
    let src = '';
    try { src = readFileSync(join(core, f), 'utf8'); } catch { continue; }
    for (const m of src.matchAll(/\baction="([a-z_]+)"/gu)) bridge.push(m[1]);
  }
  for (const act of new Set(bridge)) {
    assert.ok(C.ACTION_WORD[act], `动作 ${act} 缺中文词`);
    assert.doesNotMatch(C.ACTION_WORD[act], /^[a-z_]+$/u, act);
  }
  assert.equal(C.logLine({ at: 1, who: 'owner', action: 'confirm', refs: [], title: '同事机器' }).action, '确认了');
});

test('右栏精简：一行“这个专项的规矩 N 条”，下面至多 n 条规矩，你定的在前；不看决定、资料', () => {
  const entries = [
    P1('A', 'aaaaaa', { said: 'summary', by: 'lead', origin: { at: 900 } }), P1('B', 'aaaaaa', { origin: { at: 100 } }), P1('C', 'aaaaaa', { origin: { at: 200 } }),
    P1('N', 'aaaaaa', { kind: 'note' }), P1('D', 'aaaaaa', { kind: 'decision', in_progress: true }), P1('X', 'aaaaaa', { status: 'archived' }), P1('O', 'aaaaaa', { over_cap: true, origin: { at: 50 } }),
  ];
  const b = C.briefOf(entries, 3);
  assert.deepEqual(b.rules.map((e) => e.code), ['C', 'B', 'O'], '你定的在前，新的在前');
  assert.equal(b.total, 4, '在用规矩：A B C O');
  assert.equal(C.briefOf(entries, 6).rules.at(-1).code, 'A', '负责人记的排在你定的后面');
  assert.equal(C.briefLine(b, 'p:aaaaaa'), '这个专项的规矩 4 条');
  assert.equal(C.briefLine(C.briefOf([]), 'topics'), '这个话题的规矩 0 条');
  const list = readFileSync(join(SRC, 'cv', 'MemoryList.tsx'), 'utf8');
  assert.doesNotMatch(list, /在办的决定|carried_next|资料 /u);
  assert.match(list, /只带标题/u);
  // B3：专项的那一行和每条指向专项页的「记忆」页签，话题的照旧去设置里的记忆页
  assert.match(list, /hrefIn\(scope\)/u);
  assert.match(list, /hrefIn\(scope, e\.code\)/u);
});

test('一页式：页面没有页签、范围下拉、体检、配额条、预览、导入的残留；有待审核块、记录链接、搜索、记一条', () => {
  const src = readFileSync(join(SRC, 'cv', 'MemoryCenter.tsx'), 'utf8');
  for (const gone of ['TABS', 'mc-tabs', 'Health', 'Rooms', 'PreviewDrawer', 'ImportDrawer', '全部采纳', '全部不要', '下一轮带什么', 'carried_next', 'memory:previews', 'memory:import']) assert.doesNotMatch(src, new RegExp(gone, 'u'), gone);
  for (const have of ['memory-review', 'memory-log-link', 'memory-new', '搜索记忆', 'id="mc-review"']) assert.ok(src.includes(have), have);
  // 记一条（T1000 起在记忆画布里直接写）只有规矩、资料
  assert.ok(src.includes('<MemoryCanvas ref={canvas}'), '规矩与资料是记忆画布');
  assert.match(readFileSync(join(SRC, 'cv', 'memoryCanvas.ts'), 'utf8'), /export type CanvasKind = 'rule' \| 'note';/u);
  // 撤销失败有页面提示
  assert.match(src, /id\.startsWith\('undo:'\)\) toast\.error/u);
  const turn = readFileSync(join(SRC, 'cv', 'turnBits.tsx'), 'utf8');
  assert.match(turn, /superseded: '收起了'/u);
  assert.match(turn, /pending: '待审核'/u);
  assert.match(turn, /n\.kind === 'remembered' \|\| n\.kind === 'superseded' \|\| n\.kind === 'pending'/u);
});

test('手机（≤767px）：按钮和点按区不小于 40px，不写死颜色，不放横向滚动', () => {
  const css = readFileSync(join(SRC, 'cv', 'memorycenter.css'), 'utf8');
  const phone = css.slice(css.indexOf('@media (max-width:767px)'));
  for (const sel of ['.cv .mc-btn{height:40px', '.cv .mc-act,.cv .mc-ic{min-height:40px;min-width:40px}', '.cv .mc-link{min-height:40px;min-width:40px']) assert.ok(phone.includes(sel), sel);
  assert.doesNotMatch(css, /overflow-x:\s*(auto|scroll)/u);
  assert.match(css, /\.cv \.mc-gh\{[^}]*min-height:40px/u);
});

test('v45：侧栏和记忆页认 version 43 及以后的 memory:index（只认 43 时 v45 的 Covey 会退回旧的设置页「记忆」）', () => {
  const hook = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'hooks', 'use-settings-data.ts'), 'utf8');
  assert.doesNotMatch(hook, /version\s*===\s*43/u);
  assert.match(hook, /v >= 43/u);
  assert.equal(golden.keys['memory:index'].version, 45);
  assert.ok(C.isMemoryIndex(golden.keys['memory:index']));
});

test('待审核里的常用路径建议（T994）：三种各一句灰字和标签，事实一行，用途改过才带 text，采纳不要都过服务端校验', () => {
  const add = { key: 'review:path:aa', type: 'path', title: '常用路径建议：foo', text: '记进常用路径：/w/foo', suggest: { kind: 'note', scope: 'global' }, created_at: 1,
    path: { op: 'add', name: 'foo', path: '/w/foo', kind: 'git', note: '推荐服务', topics: 3 } };
  const note = { ...add, key: 'review:path:bb', path: { op: 'note', name: 'bar', path: '/w/bar', kind: 'dir', note: '数据脚本' } };
  const gone = { ...add, key: 'review:path:cc', path: { op: 'remove', name: 'old', path: '/w/old', kind: 'git', note: '', reason: 'missing' } };
  const idle = { ...gone, key: 'review:path:dd', path: { ...gone.path, reason: 'idle' } };
  assert.deepEqual([add, note, gone].map((r) => C.PATH_LABEL[C.pathOf(r).op]), ['常用路径建议', '补用途描述', '失效或久未用路径']);
  assert.equal(C.reviewLine(add), C.PATH_WORDS.add);
  assert.equal(C.reviewLine(gone), C.PATH_GONE);
  assert.equal(C.reviewLine(idle), C.PATH_WORDS.remove);
  assert.equal(C.pathFacts(add.path), '仓库 · 本机 · 3 个话题用过');
  assert.equal(C.pathFacts({ ...note.path, device: 'gpu1' }), '目录 · 设备 gpu1');
  assert.equal(C.pathFacts(gone.path), '仓库 · 本机 · 目录不在了');
  assert.equal(C.pathFacts(idle.path), '仓库 · 本机 · 很久没有话题用它');
  assert.deepEqual([add, note, gone].map((r) => C.pathNoteEditable(r.path)), [true, true, false]);
  assert.deepEqual(C.acceptPathOp(add, '推荐服务'), { v: 43, action: 'accept', keys: ['review:path:aa'] }, '没改用途不带 text');
  assert.deepEqual(C.acceptPathOp(add, ' 排序层 '), { v: 43, action: 'accept', keys: ['review:path:aa'], text: '排序层' });
  for (const p of [C.acceptPathOp(add, '排序层'), C.acceptPathOp(gone), C.rejectOp(add)]) passes(p);
  assert.equal(C.pathOf({ ...add, type: 'learn' }), null, '别的类型不当路径建议');
  assert.equal(C.pathOf({ ...add, path: undefined }), null, '旧 Covey 不推 path：照普通一条画');
  assert.equal(C.reviewLine({ ...add, path: undefined }), C.REVIEW_OTHER);
  const src = readFileSync(join(SRC, 'cv', 'MemoryCenter.tsx'), 'utf8');
  assert.ok(src.includes('memory-review-path'), '路径建议有自己的一块');
  assert.match(src, /aria-label="用途"/u, '采纳前能改用途');
});

test('搜索结果顺序（T994）：常用路径在最前，规矩资料其次，“上次你答过”的决定排最后、只露前几条', () => {
  const entries = [
    P1('D1', 'aaaaaa', { kind: 'decision', title: 'covey 先上线只读页', text: '第一版', origin: { at: 1795000000, topic_number: 12 } }),
    P1('D2', 'aaaaaa', { kind: 'decision', title: 'covey 部署要等', text: '第二版', origin: { at: 1795000100, topic_number: 13 } }),
    E('R1', { title: '改 covey 前先跑测试' }),
    P1('D3', 'aaaaaa', { kind: 'decision', title: 'covey 网页先发', text: 'x', origin: { at: 1795000200 } }),
    P1('D4', 'aaaaaa', { kind: 'decision', title: 'covey 不推 stable', text: 'y', origin: { at: 1795000300 } }),
    E('N1', { kind: 'note', title: 'covey 的端口', text: '8080' }),
  ];
  const hits = C.searchMemory(synth(entries), [], 'covey');
  assert.deepEqual(hits.map((h) => h.kind === 'decision'), [false, false, true, true, true, true], '决定都排在规矩资料后面');
  const { main, decisions } = C.splitHits(hits);
  assert.deepEqual(main.map((h) => h.code).sort(), ['N1', 'R1']);
  assert.equal(decisions.length, 4);
  assert.equal(C.DECISIONS_SHOWN, 3);
  const src = readFileSync(join(SRC, 'cv', 'MemoryCenter.tsx'), 'utf8');
  const order = ['memory-path-hits', 'memory-hits', 'memory-decision-hits', 'memory-decisions-more'].map((id) => src.indexOf(`data-testid="${id}"`));
  assert.ok(order.every((at) => at > 0), '四块都在');
  assert.deepEqual([...order].sort((a, b) => a - b), order, '常用路径 → 规矩与资料 → 上次你答过 → 再看更多');
});

/* ---------- B3：设置里的记忆页瘦身、专项页的「记忆」页签 ---------- */
test('B3：短码属于哪个范围——先读标题表的 scope（第 5 项或对象字段），旧 Covey 按条目 key 推；专项里的一条去专项页', () => {
  const ids = new Set(['demo01']);
  assert.equal(C.titleScope(['RK7M2Q', 't', 'global:g1a2b3', 'rule']), 'global');
  assert.equal(C.titleScope(['RX', 't', 'project:demo01:x', 'rule']), 'p:demo01');
  assert.equal(C.titleScope(['RT', 't', 'topic:t001:r1', 'rule']), 'topics');
  assert.equal(C.titleScope(['DB2H5W', 't', 'decision:demo01:d7f8a9', 'decision'], ids), 'p:demo01', '决定那一段是已知的专项');
  assert.equal(C.titleScope(['DQ', 't', 'decision:t001:d1', 'decision'], ids), 'topics', '不是专项就是话题');
  assert.equal(C.titleScope(['RX', 't', 'global:x', 'rule', 'p:demo01']), 'p:demo01', 'Covey 给了 scope 就照它');
  assert.equal(C.titleScope({ code: 'RX', key: 'global:x', scope: 'topics' }), 'topics');
  assert.equal(C.titleScope(['RX', 't', 'global:x', 'rule', 'nonsense']), 'global', '不认的 scope 不用');
  assert.equal(C.titleScope(null), '');
  const p = { ...pool(), entries: [...pool().entries, P1('RPRJ01', 'demo01', { key: 'project:demo01:r1' })] };
  assert.equal(C.codeScope(p, idx.titles, 'rprj01'), 'p:demo01', '取到的条目里先找');
  assert.equal(C.codeScope(p, idx.titles, 'RK7M2Q'), 'global');
  assert.equal(C.codeScope({ entries: [] }, idx.titles, 'DB2H5W', ids), 'p:demo01', '没取到就看标题表');
  assert.equal(C.codeScope({ entries: [] }, idx.titles, 'NOPE'), '');
  assert.equal(C.projectMemoryHref('demo01'), '/projects/demo01/memory');
  assert.equal(C.projectMemoryHref('demo01', 'RPRJ01'), '/projects/demo01/memory?code=RPRJ01');
  assert.equal(C.hrefIn('p:demo01', 'RPRJ01'), '/projects/demo01/memory?code=RPRJ01');
  assert.equal(C.hrefIn('p:demo01'), '/projects/demo01/memory');
  assert.equal(C.hrefIn('topics', 'RT4P8D'), '/settings/memory?code=RT4P8D');
  assert.equal(C.hrefIn('topics'), '/settings/memory?scope=topics');
});

test('B3：待审核的小标签——放行类「授权」、推断全局和冲突的规矩「规矩」、资料「资料」；路径建议、迁移项不给；专项页只列建议去它那儿的', () => {
  const rv = K['memory:global'].review;
  assert.deepEqual(C.reviewTag({ type: 'learn', suggest: { kind: 'rule', scope: 'global', grant: 'deploy' } }), { word: '授权', tone: 'grant' });
  assert.deepEqual(C.reviewTag(rv[0]), { word: '规矩', tone: 'rule' });
  assert.deepEqual(C.reviewTag(rv[1]), { word: '资料', tone: 'note' }, '冲突的是一条资料');
  assert.equal(C.reviewTag({ type: 'path', suggest: { kind: 'note', scope: 'global' } }), null);
  assert.equal(C.reviewTag({ type: 'migrate', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01' } }), null);
  const rows = [...rv, { key: 'review:learn:p1', type: 'learn', title: 'x', text: 'x', suggest: { kind: 'rule', scope: 'project', project_key: 'demo01' }, created_at: 1 }];
  assert.deepEqual(C.reviewOf(rows, 'p:demo01').map((r) => r.key), ['review:learn:d4', 'review:learn:p1'], '合成数据里本来就有一条建议去 demo01');
  assert.deepEqual(C.reviewOf(rows, 'p:other').map((r) => r.key), []);
});

test('B3：专项记忆索引——有记忆的在前按最近改动排，没有的写“还没有”排后面；条数读 index，标题行数有记忆的专项', () => {
  const scopes = [
    { key: 'global', title: '全局', counts: { rule: 5, decision: 0, note: 2, pending: 0 } },
    { key: 'p:aaa111', title: '账号体系', counts: { rule: 6, decision: 3, note: 2, pending: 1 } },
    { key: 'p:bbb222', title: '发布流程', counts: { rule: 2, decision: 1, note: 0, pending: 0 } },
  ];
  const pl = {
    entries: [P1('RA1', 'aaa111', { origin: { at: 100 } }), P1('RB1', 'bbb222', { origin: { at: 300 } })],
    log: [{ at: 500, who: 'owner', action: 'edit', refs: ['project:aaa111:x'], title: 't' }, { at: 900, who: 'owner', action: 'add', refs: ['global:g'], title: 'g' }],
    projects: {},
  };
  const snapProjects = [
    { key: 'ccc333', title: '数据看板', avatar: 'cat', updated_at: 50 },
    { key: 'ddd444', title: '没动过的', updated_at: 10 },
    { key: 'aaa111', title: '账号体系', avatar: 'dog', updated_at: 1 },
  ];
  const rows = C.projectRows(scopes, pl, snapProjects);
  assert.deepEqual(rows.map((r) => [r.id, r.total, r.at]), [['aaa111', 11, 500], ['bbb222', 3, 300], ['ccc333', 0, 0], ['ddd444', 0, 0]]);
  assert.equal(rows[0].avatar, 'dog', '头像取快照里的');
  assert.equal(C.rowCounts(rows[0]), '规矩 6 · 资料 2 · 决定 3');
  assert.equal(C.rowCounts(rows[1]), '规矩 2 · 决定 1');
  assert.equal(C.rowCounts(rows[2]), '还没有');
  assert.equal(C.indexTitle(rows), '专项记忆 · 4 个专项 · 14 条（2 个还没有记忆）');
  assert.equal(C.indexTitle(rows.slice(0, 2)), '专项记忆 · 2 个专项 · 14 条');
  assert.equal(C.INDEX_SHOWN, 8);
  const page = readFileSync(join(SRC, 'cv', 'MemoryCenter.tsx'), 'utf8');
  assert.match(page, /keysOnDemand\(all, \{ search: deep, topics: withTopics, scope: link\.scope \}\)/u);
  assert.match(page, /data-testid="memory-topics-open"/u);
  assert.match(page, /正在加载各专项记忆并搜索/u);
  assert.match(page, /rows\.slice\(0, INDEX_SHOWN\)/u);
  assert.match(page, /再看 \{rows\.length - shown\.length\} 个/u);
  assert.match(page, /pref\(INDEX_PREF, '1'\) !== '0'/u, '默认展开，折起来记在本浏览器');
  assert.match(page, /placeholder="搜全部记忆（含各专项、话题）"/u);
  assert.match(page, /scope="global"/u);
  assert.doesNotMatch(page, /SegBar|去路径与设备|mc-seg/u, 'B1：两段切换去掉了，路径与设备在「工作空间」');
  assert.match(page, /「工作空间」<\/Link>的 AGENTS\.md/u, '页首说明指向工作空间的 AGENTS.md');
});

test('B3：专项页的只读「决定」——在办和办完的，新的在前；字去掉“主人答：”开头', () => {
  const es = [
    P1('D1', 'aaaaaa', { kind: 'decision', text: '主人答：登录成功跳哪？→跳首页', origin: { at: 1 } }),
    P1('D2', 'aaaaaa', { kind: 'decision', text: '找回密码先只做邮箱', status: 'done', origin: { at: 3 } }),
    P1('D3', 'aaaaaa', { kind: 'decision', text: '作废的', status: 'void', origin: { at: 2 } }),
    P1('R1', 'aaaaaa', { kind: 'rule', text: '不是决定' }),
  ];
  assert.deepEqual(C.decisionsOf(es).map((e) => e.code), ['D2', 'D1']);
  assert.equal(C.decisionWords(es[0]), '登录成功跳哪？ → 跳首页');
  assert.equal(C.decisionWords({ text: '', title: '只有标题' }), '只有标题');
});

test('B1：⌘K 记忆命中带范围（专项的去专项页）；归工作空间的待审核是常用路径建议和 AGENTS.md 建议；写入 AGENTS.md 带预览时的 sha', () => {
  const titles = [['RA1', '全局一条', 'global:x', 'rule', 'global'], ['RB2', '专项一条', 'project:p1:y', 'rule', 'p:p1'], ['DC3', '答过', 'decision:p2:z', 'decision']];
  const hits = C.searchTitles(titles, '一条', 8);
  assert.deepEqual(hits.map((h) => [h.code, h.scope]), [['RA1', 'global'], ['RB2', 'p:p1']]);
  assert.equal(C.hrefIn(hits[1].scope, hits[1].code), '/projects/p1/memory?code=RB2');
  assert.equal(C.hrefIn(hits[0].scope, hits[0].code), '/settings/memory?code=RA1');
  assert.equal(C.searchTitles(titles, '答过', 8, new Set(['p2']))[0].scope, 'p:p2', '没带范围的旧行按已知专项推');
  assert.equal(C.searchTitles(titles, '答过', 8)[0].scope, 'topics');
  for (const [type, want] of [['path', true], ['env', true], ['learn', false], ['conflict', false], ['migrate', false]]) assert.equal(C.isWorkspaceReview({ type }), want, type);
  assert.deepEqual(C.writeAgentsOp({ key: 'review:env:a1' }, 'sha1'), { v: 43, action: 'accept', keys: ['review:env:a1'], to: 'agents', base: 'sha1' });
  assert.deepEqual(C.agentsTail({ text: '# 标准段\n...\n# 自己的约定\n- a\n', own: '- a\n- b\n' }), { where: '追加在「自己的约定」末尾', lines: ['- a', '- b'] });
  assert.deepEqual(C.agentsTail({ text: '1\n2\n3\n4\n5\n', own: null }), { where: '追加在文件末尾', lines: ['2', '3', '4', '5'] });
  assert.deepEqual(C.agentsTail({ text: '', own: null }).lines, []);
  assert.deepEqual(C.agentsTail({ text: '# 头\n\n## 搜索\n- a\n- b\n', own: null }).lines, ['## 搜索', '- a', '- b'], '头上的空行不画');
  assert.deepEqual(C.agentsTail(null), { where: '', lines: [] });
});

test('记忆页首帧等待全局键与快照就绪并展示稳定高度占位，话题键仅按需加载', () => {
  const page = readFileSync(join(SRC, 'cv', 'MemoryCenter.tsx'), 'utf8');
  assert.match(page, /const needGlobal: boolean = !!index\.revs\['memory:global'\];/u);
  assert.match(page, /const needTopics: boolean = keys\.some\(\(k\) => k\.key === 'memory:topics'\);/u);
  assert.match(page, /const loading: boolean = !primed && loadingNow;/u, '首帧就绪后锁定，避免编辑途中卸回骨架');
  assert.match(page, /className="mc-skel"/u);
  const css = readFileSync(join(SRC, 'cv', 'memorycenter.css'), 'utf8');
  assert.match(css, /\.cv \.mc-skel\{min-height:360px\}/u);
});
