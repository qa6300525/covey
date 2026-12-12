// 记忆画布（T1000，client/src/cv/memoryCanvas.ts）的纯函数：标题正文合一、分节、比出最小改动（batch 的 ops）、粘贴拆行、
// 后台新快照并进来不盖掉正在打的字、旧 Covey 一条条发。数据用 tests/golden/web_memory_v43.json（合成）加几条手写的条目。
// 跑：npm run test:canvas-edit
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as V from '../client/src/cv/memoryCanvas.ts';
import * as C from '../client/src/cv/memoryCenter.ts';
import { checkMemoryEdit } from '../server/modules/workbench/workbench.memory-edit.ts';

const golden = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'tests', 'golden', 'web_memory_v43.json'), 'utf8'));
const K = golden.keys;
const pool = () => C.poolOf(K['memory:global'], K['memory:topics'], [K['memory:p:demo01']]);
const entry = (o) => ({ key: 'global:g1', code: 'RAAAA1', kind: 'rule', scope: 'global', title: '', text: '', status: 'active', said: 'owner', by: 'owner', origin: { at: 1 }, rev: 'r1', ...o });
const base = (items) => new Map(items.filter((i) => i.key).map((i) => [i.key, { ...i }]));
const P = { topics: {}, projects: {} };

test('标题正文合一：标题是正文开头截的、或正文里有，只写正文；老条目标题说了正文没说的，合成“标题：正文”，一个字不丢', () => {
  assert.equal(V.displayText({ title: '提交前先跑测试', text: '提交前先跑测试，失败就不提交。' }), '提交前先跑测试，失败就不提交。');
  assert.equal(V.displayText({ title: '回复先给结论…', text: '回复先给结论，再展开原因。' }), '回复先给结论，再展开原因。');
  assert.equal(V.displayText({ title: '部署规矩', text: '改完就部署到本机现网。' }), '部署规矩：改完就部署到本机现网。');
  assert.equal(V.displayText({ title: '部署 · 规矩', text: '部署规矩是改完就上。' }), '部署规矩是改完就上。', '只差空白和标点也算说到了');
  assert.equal(V.displayText({ title: '', text: '  多个   空格\n换行 ' }), '多个 空格 换行');
  assert.equal(V.titleCovered('排查结论：', '日志里的超时来自上游'), false);
  assert.equal(V.displayText({ title: '改完先跑测试', text: '改完代码先跑相关测试，过了再合并' }), '改完代码先跑相关测试，过了再合并', '标题的字按顺序都在正文里：只写正文');
  assert.equal(V.displayText({ title: '飞书登录方式', text: '网页验收要飞书网页登录时复制代答的登录' }), '飞书登录方式：网页验收要飞书网页登录时复制代答的登录', '“方式”正文里没有：合成');
});

test('自动标题和 Covey 的 memstore.auto_title 一样：第一句，短于 8 个字带下一句，最多 40 字；答过的题取问句', () => {
  assert.equal(V.autoTitle('回复先给结论。再展开原因，长的放进折叠。'), '回复先给结论。再展开原因，长的放进折叠');
  assert.equal(V.autoTitle('提交代码前先跑全部相关测试，失败就不提交。'), '提交代码前先跑全部相关测试，失败就不提交');
  assert.equal(V.autoTitle('主人答：要不要部署？→ 部署'), '要不要部署？');
  assert.equal(Array.from(V.autoTitle('字'.repeat(60))).length, 40);
  assert.ok(V.autoTitle('字'.repeat(60)).endsWith('…'));
});

test('分节：全局两节，专项按最近活跃排、前两个展开，你定的规矩 / 负责人记的 / 专项资料；话题收着；画布里没有决定，已收起单列', () => {
  const p = pool();
  const lead = entry({ key: 'project:demo01:l1', code: 'RLEAD1', scope: 'project', project_key: 'demo01', said: 'summary', by: 'lead', text: '导出都用旧版' });
  const gs = V.buildCanvas({ ...p, entries: [...p.entries, lead] }, ['demo01'], {});
  assert.deepEqual(gs.map((g) => g.key), ['global', 'p:demo01', 'topics']);
  const [g, pj, t] = gs;
  assert.deepEqual(g.sections.map((s) => s.title), ['全局 · 长期规矩', '全局 · 工作资料']);
  assert.equal(g.sections[0].items.length, 1);
  assert.equal(g.sections[1].items.length, 1);
  assert.deepEqual(pj.sections.map((s) => s.id), ['p:demo01:rule', 'p:demo01:lead', 'p:demo01:note']);
  assert.equal(pj.sections[1].items[0].key, lead.key);
  assert.equal(pj.sections[1].said, 'summary');
  assert.equal(pj.open, true);
  assert.equal(t.open, false);
  assert.ok(!gs.flatMap((x) => x.sections).flatMap((s) => s.items).some((i) => i.key.startsWith('decision:')), '决定不在画布里');
  // 没有规矩和资料的专项不画；挪进去的（extra）照样画一组
  assert.equal(V.buildCanvas(p, ['zz9zz9'], {}).some((x) => x.key === 'p:zz9zz9'), false);
  assert.equal(V.buildCanvas(p, [], {}, { zz9zz9: '新专项' }).find((x) => x.key === 'p:zz9zz9')?.title, '专项「新专项」');
  // 三个专项：按最近活跃排，只展开前两个
  const proj = (id, at) => entry({ key: `project:${id}:a`, code: `R${id.slice(0, 4).toUpperCase()}1`, scope: 'project', project_key: id, text: id, origin: { at } });
  const three = V.buildCanvas({ ...p, entries: [proj('aaa111', 1), proj('bbb222', 2), proj('ccc333', 3)] }, ['aaa111', 'bbb222', 'ccc333'], { aaa111: 30, bbb222: 10, ccc333: 20 });
  assert.deepEqual(three.filter((x) => x.kind === 'project').map((x) => [x.key, x.open]), [['p:aaa111', true], ['p:ccc333', true], ['p:bbb222', false]]);
  // 一节里按记下的先后排：新写的接在后面
  const two = V.buildCanvas({ ...p, entries: [entry({ key: 'global:b', code: 'RB', text: 'b', origin: { at: 9 } }), entry({ key: 'global:a', code: 'RA', text: 'a', origin: { at: 3 } })] });
  assert.deepEqual(two[0].sections[0].items.map((i) => i.text), ['a', 'b']);
});

test('标签：你定的不标，负责人记的、自动学的淡色标出；话题一节写 T 号；超出名额写只带标题', () => {
  const it = V.itemOf(entry({ said: 'summary', by: 'learn', over_cap: true }), P);
  assert.deepEqual(V.tagsOf(it), ['自动学的', '只带标题']);
  assert.deepEqual(V.tagsOf(V.itemOf(entry({}), P)), []);
  const tp = V.itemOf(entry({ scope: 'topic', topic_key: 't1', topic_number: 918 }), P);
  assert.deepEqual(V.tagsOf(tp), ['T918']);
  assert.deepEqual(V.tagsOf(V.itemOf(entry({ said: 'summary', by: 'lead' }), P), { said: 'summary' }), [], '负责人记的一节里不再逐条标');
  assert.equal(V.fromLine({ originNumber: 918, at: 1795900000 }), 'T918 · 11-29');
});

test('比出最小改动：记、改、删、挪（顺带改类别和字）、确认；改回原样没有改动，空行不发；先删、再改和挪、最后记新的', () => {
  const a = V.itemOf(entry({ key: 'global:a', code: 'RA', text: '甲', rev: 'ra' }), P);
  const b = V.itemOf(entry({ key: 'global:b', code: 'RB', text: '乙', rev: 'rb' }), P);
  const c = V.itemOf(entry({ key: 'global:c', code: 'RC', text: '丙', rev: 'rc', said: 'summary', by: 'lead', scope: 'project', project_key: 'demo01' }), P);
  const d = V.itemOf(entry({ key: 'global:d', code: 'RD', text: '丁', rev: 'rd' }), P);
  const bl = base([a, b, c, d]);
  assert.deepEqual(V.diff([a, b, c, d], bl).ops, []);
  const blank = V.blankItem({ kind: 'note', place: { scope: 'global' } });
  const items = [
    { ...a, text: '甲改了' },
    { ...b, text: '' },
    { ...c, place: { scope: 'global' }, kind: 'note', text: '丙也改了', confirm: true },
    { ...blank, text: '  新的一条  ' },
    V.blankItem({ kind: 'rule', place: { scope: 'global' } }),
  ];
  const r = V.diff(items, bl);
  assert.deepEqual(r.ops, [
    { action: 'void', key: 'global:b', base: 'rb' },
    { action: 'void', key: 'global:d', base: 'rd' },
    { action: 'edit', key: 'global:a', base: 'ra', text: '甲改了' },
    { action: 'move', key: 'global:c', base: 'rc', scope: 'global', kind: 'note', text: '丙也改了', confirm: true },
    { action: 'add', kind: 'note', scope: 'global', text: '新的一条' },
  ]);
  assert.equal(r.changed, 5);
  assert.equal(r.voids, 2);
  assert.equal(r.ids.length, r.ops.length);
  assert.doesNotThrow(() => checkMemoryEdit(V.batchOp(r.ops), {}), '过网页服务端的校验');
  // 改了又改回去（或 ⌘Z 撤回）：没有改动
  assert.deepEqual(V.diff([{ ...a, text: ' 甲 ' }, b, c, d], bl).ops, []);
  // 只改类别（必带 ↔ 按需），同一处：edit 带 kind
  assert.deepEqual(V.diff([{ ...a, kind: 'note' }, b, c, d], bl).ops, [{ action: 'edit', key: 'global:a', base: 'ra', kind: 'note' }]);
  // 只是确认成你定的
  assert.deepEqual(V.diff([a, b, { ...c, confirm: true }, d], bl).ops, [{ action: 'confirm', key: 'global:c', base: 'rc' }]);
});

test('比改动：超字数的、撞了的、上一次还在等回音又改了的先不发，别的照发；要删的多了不自动存', () => {
  const a = V.itemOf(entry({ key: 'global:a', code: 'RA', text: '甲', rev: 'ra' }), P);
  const b = V.itemOf(entry({ key: 'global:b', code: 'RB', text: '乙', rev: 'rb' }), P);
  const bl = base([a, b]);
  const r = V.diff([{ ...a, text: '字'.repeat(201) }, { ...b, text: '乙2' }], bl);
  assert.deepEqual(r.ops.map((o) => o.key), ['global:b']);
  assert.deepEqual(r.blocked, [{ id: a.id, why: 'over' }]);
  assert.deepEqual(V.diff([{ ...a, text: '甲2', conflict: 'changed', theirs: '甲3' }, b], bl).blocked.map((x) => x.why), ['conflict']);
  const sent = { op: 'op1', text: '甲2', kind: 'rule', place: 'global', action: 'edit', at: 1 };
  assert.deepEqual(V.diff([{ ...a, text: '甲2', sent }, b], bl).ops, [], '存出去的样子没变：不重发');
  assert.deepEqual(V.diff([{ ...a, text: '甲23', sent }, b], bl).blocked.map((x) => x.why), ['waiting']);
  const many = Array.from({ length: 12 }, (_, i) => V.itemOf(entry({ key: `global:x${i}`, code: `RX${i}`, text: `x${i}`, rev: `r${i}` }), P));
  const big = V.diff([], base(many));
  assert.equal(big.voids, 12);
  assert.match(V.unsavedWords(big), /要删 12 条/u);
  assert.ok(big.voids >= V.BIG_DELETE);
  assert.equal(V.take(big, 5).ops.length, 5);
});

test('粘贴多行拆条：去掉行首的列表符号和空行；一行原样；光标前后的字接在第一行前、最后一行后', () => {
  assert.deepEqual(V.splitPaste('- 先跑测试\n* 再提交\r\n\n• 最后部署\n1. 第一\n2、第二\n（3）第三\na) 甲\n- [x] 做完的\n> 引用'), ['先跑测试', '再提交', '最后部署', '第一', '第二', '第三', '甲', '做完的', '引用']);
  assert.deepEqual(V.splitPaste('- 只有一行'), ['- 只有一行']);
  assert.deepEqual(V.splitPaste('1.5 秒内存完\n2.0 版'), ['1.5 秒内存完', '2.0 版'], '小数不是列表符号');
  assert.deepEqual(V.splitPaste('\n\n'), []);
  assert.deepEqual(V.pasteInto('前', '后', ['一', '二', '三']), { first: '前一', rest: ['二', '三后'] });
  assert.deepEqual(V.pasteInto('前', '后', ['一']), { first: '前一后', rest: [] });
});

test('放进一节：类别和去处跟着那一节；话题一节跟着旁边那条的话题；拖进「你定的规矩」的别人记的算确认，拖出来不算', () => {
  const lead = V.itemOf(entry({ key: 'project:demo01:l1', scope: 'project', project_key: 'demo01', said: 'summary', by: 'lead' }), P);
  const mine = { kind: 'rule', place: { scope: 'project', project_key: 'demo01' }, said: 'owner' };
  assert.equal(V.settleIn(lead, mine).confirm, true);
  assert.equal(V.settleIn({ ...lead, confirm: true }, { kind: 'rule', place: { scope: 'project', project_key: 'demo01' }, said: 'summary' }).confirm, undefined, '拖回负责人记的：不算');
  assert.equal(V.settleIn({ ...lead, confirm: true }, { kind: 'note', place: { scope: 'global' }, said: '' }).confirm, true, '点过确认的挪到别处照旧算');
  assert.equal(V.settleIn(lead, { kind: 'note', place: { scope: 'global' }, said: '' }).confirm, undefined);
  const g = V.itemOf(entry({ key: 'global:a' }), P);
  assert.deepEqual(V.settleIn(g, { kind: 'rule', place: null, said: '' }, { place: { scope: 'topic', topic_key: 't9' } }).place, { scope: 'topic', topic_key: 't9' });
  assert.equal(V.settleIn(g, { kind: 'note', place: { scope: 'global' }, said: '' }).kind, 'note');
  assert.equal(V.sectionOf({ scope: 'project', project_key: 'demo01', kind: 'rule', said: 'summary' }), 'p:demo01:lead');
});

test('后台新快照并进来：没改过的跟着服务端走，改过的留着（服务端也动了就标冲突），自己存的见到回音就绑上，多出来的接在节末', () => {
  const a = V.itemOf(entry({ key: 'global:a', code: 'RA', text: '甲', rev: 'ra' }), P);
  const b = V.itemOf(entry({ key: 'global:b', code: 'RB', text: '乙', rev: 'rb' }), P);
  const c = V.itemOf(entry({ key: 'global:c', code: 'RC', text: '丙', rev: 'rc' }), P);
  const bl = base([a, b, c]);
  const srv = (o) => entry(o);
  // a 没改、服务端改了 → 刷新；b 改了、服务端没动 → 留着；c 改了、服务端也改了 → 冲突；d 是后台新学的 → 接在节末
  const plan = V.mergePlan([a, { ...b, text: '乙改' }, { ...c, text: '丙改' }], bl, [
    srv({ key: 'global:a', code: 'RA', text: '甲（别处改的）', rev: 'ra2' }),
    srv({ key: 'global:b', code: 'RB', text: '乙', rev: 'rb' }),
    srv({ key: 'global:c', code: 'RC', text: '丙（别处改的）', rev: 'rc2' }),
    srv({ key: 'global:d', code: 'RD', text: '后台新学的', rev: 'rd', said: 'summary', by: 'learn', kind: 'note' }),
  ], P);
  assert.deepEqual(plan.map((p) => p.t), ['update', 'conflict', 'insert']);
  assert.equal(plan[0].item.text, '甲（别处改的）');
  assert.equal(plan[0].item.id, a.id);
  assert.deepEqual([plan[1].id, plan[1].kind, plan[1].theirs], [c.id, 'changed', '丙（别处改的）']);
  assert.deepEqual([plan[2].section, plan[2].item.key], ['g:note', 'global:d']);
  // 没改过的服务端没了 → 去掉；改过的没了 → 冲突（gone）
  assert.deepEqual(V.mergePlan([a, { ...b, text: '乙改' }], bl, [], P).map((p) => [p.t, p.kind ?? '']), [['remove', ''], ['conflict', 'gone']]);
  // 服务端的字和你改的一样：直接绑上，不算冲突
  assert.deepEqual(V.mergePlan([{ ...a, text: '甲2' }], base([a]), [srv({ key: 'global:a', code: 'RA', text: '甲2', rev: 'ra2' })], P).map((p) => p.t), ['bind']);
  // 你在这一页删掉、还没存的：服务端没动就不放回来
  assert.deepEqual(V.mergePlan([], base([a]), [srv({ key: 'global:a', code: 'RA', text: '甲', rev: 'ra' })], P), []);
});

test('自己存出去的见到回音：新记的按 去处+类别+字 绑上，挪走的按短码绑到新 key，改的换上新 rev，删空的那一行变回新行，服务端并进已有的就去掉', () => {
  const sent = (action, text, kind = 'rule', place = 'global') => ({ op: 'op1', action, text, kind, place, at: 1 });
  const fresh = { ...V.blankItem({ kind: 'rule', place: { scope: 'global' } }), text: '新的一条再多打几个字', sent: sent('add', '新的一条') };
  const srvNew = entry({ key: 'global:n1', code: 'RNEW1', text: '新的一条', rev: 'rn' });
  const p1 = V.mergePlan([fresh], new Map(), [srvNew], P);
  assert.deepEqual(p1.map((p) => p.t), ['bind']);
  assert.deepEqual([p1[0].item.key, p1[0].item.rev, p1[0].item.base, p1[0].item.text, p1[0].item.sent], ['global:n1', 'rn', '新的一条', '新的一条再多打几个字', undefined]);
  assert.deepEqual(V.diff([p1[0].item], base([p1[0].item])).ops, [{ action: 'edit', key: 'global:n1', base: 'rn', text: '新的一条再多打几个字' }], '绑上以后又打的字照样算改动');
  const a = V.itemOf(entry({ key: 'topic:t1:a', code: 'RA', text: '甲', rev: 'ra', scope: 'topic', topic_key: 't1' }), P);
  const moved = { ...a, place: { scope: 'global' }, kind: 'note', sent: sent('move', '甲', 'note') };
  const p2 = V.mergePlan([moved], base([a]), [entry({ key: 'global:m1', code: 'RA', text: '甲', rev: 'rm', kind: 'note' })], P);
  assert.deepEqual(p2.map((p) => [p.t, p.item?.key]), [['bind', 'global:m1']]);
  const e = V.itemOf(entry({ key: 'global:e', code: 'RE', text: '戊', rev: 're' }), P);
  const p3 = V.mergePlan([{ ...e, text: '戊2', sent: sent('edit', '戊2') }], base([e]), [entry({ key: 'global:e', code: 'RE', text: '戊2', rev: 're2' })], P);
  assert.deepEqual(p3.map((p) => [p.t, p.item?.rev]), [['bind', 're2']]);
  const v = V.mergePlan([{ ...e, text: '', sent: sent('void', '') }], base([e]), [], P);
  assert.deepEqual(v.map((p) => p.t), ['unbind']);
  const dup = { ...V.blankItem({ kind: 'rule', place: { scope: 'global' } }), text: '戊', sent: sent('add', '戊') };
  assert.deepEqual(V.mergePlan([e, dup], base([e]), [entry({ key: 'global:e', code: 'RE', text: '戊', rev: 're' })], P).map((p) => p.t), ['drop']);
});

test('撤销码、Covey 点名的那一条、旧 Covey 没有 batch 时一条条发', () => {
  assert.equal(V.tokenOf('ab-12_x.y'), 'w-ab-12_xy');
  assert.equal(V.tokenOf('x'.repeat(80)).length, 64);
  assert.equal(V.codeInWords('这条刚在别处改过，这一批都没存：「改完就部署」（R6M64）'), 'R6M64');
  assert.equal(V.codeInWords('这一批没有改动'), '');
  assert.equal(V.batchMax({ limits: { title: 40, text: 200, decision_text: 600, batch: 100 } }), 100);
  assert.equal(V.batchMax({ limits: { title: 40, text: 200, decision_text: 600 } }), 0);
  const ops = [
    { action: 'add', kind: 'rule', scope: 'project', project_key: 'demo01', text: '先给结论。再说原因' },
    { action: 'edit', key: 'global:a', base: 'ra', text: '甲改了' },
    { action: 'void', key: 'global:b', base: 'rb' },
    { action: 'move', key: 'global:c', base: 'rc', scope: 'global', kind: 'note' },
    { action: 'move', key: 'global:d', base: 'rd', scope: 'project', project_key: 'demo01' },
    { action: 'confirm', key: 'global:e', base: 're' },
  ];
  const s = V.serialOps(ops);
  assert.deepEqual(s.map((p) => [p.action, p.keys[0] ?? '', p.base ?? '']), [
    ['add', '', ''], ['edit', 'global:a', 'ra'], ['void', 'global:b', 'rb'], ['edit', 'global:c', 'rc'], ['move', 'global:c', ''], ['move', 'global:d', 'rd'],
  ]);
  assert.equal(s[0].title, '先给结论。再说原因');
  for (const p of s) assert.doesNotThrow(() => checkMemoryEdit(p, {}), JSON.stringify(p));
});

test('挪到…：全局两节、各专项（画着的和没画的）的规矩和资料、近来有记忆的话题', () => {
  const p = pool();
  const d = V.destinations(V.buildCanvas(p, ['demo01']), [{ key: 'global', title: '全局' }, { key: 'p:demo01', title: '演示专项' }, { key: 'p:zz9zz9', title: '别的专项' }], p);
  assert.deepEqual(d.slice(0, 2).map((x) => x.section), ['g:rule', 'g:note']);
  assert.ok(d.some((x) => x.section === 'p:zz9zz9:rule' && x.label === '专项「别的专项」 · 你定的规矩'));
  assert.ok(d.some((x) => x.section === 't:rule' && x.place?.topic_key === 't001'));
});

test('存出去还没认回来就在页面上删掉的行：服务端那条认出来记进基线（下一次存删掉它），别处改过的不算', () => {
  const sent = (action, text, kind = 'rule', place = 'global') => ({ op: 'op1', action, text, kind, place, at: 1 });
  const added = entry({ key: 'global:n1', code: 'RN1', text: '刚记的', rev: 'rn' });
  const moved = entry({ key: 'global:m1', code: 'RA', text: '甲', rev: 'rm', kind: 'note' });
  const edited = entry({ key: 'global:e', code: 'RE', text: '戊2', rev: 're2' });
  const other = entry({ key: 'global:o', code: 'RO', text: '别处改的', rev: 'ro2' });
  const g = V.ghostPlan([
    { sent: sent('add', '刚记的'), key: '', code: '' },
    { sent: sent('move', '甲', 'note'), key: 'topic:t1:a', code: 'RA' },
    { sent: sent('edit', '戊2'), key: 'global:e', code: 'RE' },
    { sent: sent('edit', '我改的'), key: 'global:o', code: 'RO' },
  ], [added, moved, edited, other], new Set(), P);
  assert.deepEqual(g.set.map((i) => i.key), ['global:n1', 'global:m1', 'global:e']);
  assert.deepEqual(g.drop, ['topic:t1:a']);
  assert.deepEqual(g.done, [0, 1, 2]);
  const bl = new Map(g.set.map((i) => [i.key, i]));
  assert.deepEqual(V.diff([], bl).ops.map((o) => [o.action, o.key]), [['void', 'global:n1'], ['void', 'global:m1'], ['void', 'global:e']], '下一次存把它们删掉');
  assert.deepEqual(V.mergePlan([], bl, [added, moved, edited], P), [], '不会再放回来');
});

/* ---------- B3：画布按页面范围画 ---------- */
const lead1 = () => entry({ key: 'project:demo01:l1', code: 'RLEAD1', scope: 'project', project_key: 'demo01', said: 'summary', by: 'lead', text: '导出都用旧版', rev: 'rl1' });
const proj1 = () => entry({ key: 'project:demo01:r1', code: 'RPRJ01', scope: 'project', project_key: 'demo01', text: '登录页先给设计看', rev: 'rp1' });
const withProject = () => {
  const p = pool();
  return { ...p, entries: [...p.entries, lead1(), proj1()] };
};

test('范围：设置里（global）只画全局两节和话题组，看不到专项分组；专项页（p:<专项>）只画这个专项，不画组头，没有条目也画', () => {
  const p = withProject();
  const g = V.buildCanvas(p, ['demo01'], {}, { zz9zz9: '新专项' }, 'global');
  assert.deepEqual(g.map((x) => x.key), ['global', 'topics']);
  assert.ok(!g.some((x) => x.kind === 'project'), '设置里看不到专项分组（挪进去的 extra 也不画）');
  const pj = V.buildCanvas(p, [], {}, {}, 'p:demo01');
  assert.deepEqual(pj.map((x) => x.key), ['p:demo01']);
  assert.equal(pj[0].title, '', '专项页的标题栏已经写了是哪个专项：不再画组头');
  assert.equal(pj[0].open, true);
  assert.deepEqual(pj[0].sections.map((s) => s.id), ['p:demo01:rule', 'p:demo01:lead', 'p:demo01:note']);
  assert.deepEqual(pj[0].sections[0].items.map((i) => i.code), ['RPRJ01']);
  const none = V.buildCanvas(pool(), [], {}, {}, 'p:empty1');
  assert.deepEqual(none.map((x) => [x.key, x.sections.map((s) => s.id)]), [['p:empty1', ['p:empty1:rule', 'p:empty1:note']]], '还没有条目的专项照样有两节能写');
  // 不给范围的旧调用照旧全摊开
  assert.deepEqual(V.buildCanvas(p, ['demo01']).map((x) => x.key), ['global', 'p:demo01', 'topics']);
  // 负责人记的超过 6 条默认收着
  const many = Array.from({ length: 7 }, (_, i) => entry({ key: `project:demo01:m${i}`, code: `RM${i}`, scope: 'project', project_key: 'demo01', said: 'summary', by: 'lead', text: `第 ${i} 条` }));
  assert.equal(V.buildCanvas({ ...p, entries: many }, [], {}, {}, 'p:demo01')[0].sections.find((s) => s.id === 'p:demo01:lead').open, false);
});

test('范围：画布只看这个范围的条目，范围外的既不画也不会被当成删掉（比改动、并快照都按它）', () => {
  const p = withProject();
  assert.equal(V.inScope(lead1(), 'p:demo01'), true);
  assert.equal(V.inScope(lead1(), 'global'), false);
  assert.equal(V.inScope(entry({ scope: 'topic', topic_key: 't001' }), 'global'), true);
  assert.equal(V.inScope(entry({}), 'p:demo01'), false);
  assert.equal(V.inScope(lead1(), 'p:demo0'), false, '专项 id 要整个对上');
  const sg = V.scopePool(p, 'global');
  assert.ok(sg.entries.every((e) => e.scope !== 'project'));
  assert.equal(sg.projects, p.projects, '专项名照旧全带（挪进专项的菜单要用）');
  assert.equal(V.scopePool(p, 'all'), p);
  for (const scope of ['global', 'p:demo01']) {
    const sp = V.scopePool(p, scope);
    const items = V.buildCanvas(sp, [], {}, {}, scope).flatMap((x) => x.sections).flatMap((s) => s.items);
    const bl = base(items);
    assert.deepEqual(V.diff(items, bl).ops, [], `${scope}：没改就没有改动`);
    assert.deepEqual(V.mergePlan(items, bl, sp.entries, sp), [], `${scope}：范围外的不会被当成新来的插进来`);
  }
});

test('范围：专项页里编辑记在这个专项；挪到全局、别的专项单独存一处 move（顺带改过的字），撤销码照常；新写的挪走是在那边记一条', () => {
  const sp = V.scopePool(withProject(), 'p:demo01');
  const items = V.buildCanvas(sp, [], {}, {}, 'p:demo01').flatMap((x) => x.sections).flatMap((s) => s.items);
  const bl = base(items);
  const it = items.find((i) => i.code === 'RPRJ01');
  // 就地改字、在这一节新写一条：去处都是这个专项
  const fresh = { ...V.blankItem({ kind: 'note', place: { scope: 'project', project_key: 'demo01' } }), text: '预发账号在团队密码库' };
  const d = V.diff([...items.map((x) => (x.id === it.id ? { ...x, text: '登录页的改动先给设计看一眼再合' } : x)), fresh], bl);
  assert.deepEqual(d.ops, [
    { action: 'edit', key: it.key, base: 'rp1', text: '登录页的改动先给设计看一眼再合' },
    { action: 'add', kind: 'note', scope: 'project', project_key: 'demo01', text: '预发账号在团队密码库' },
  ]);
  // 提到全局：类别不变（规矩进每一轮都带）
  assert.deepEqual(V.awayPlan(it, bl.get(it.key), { section: 'g:rule' }).ops, [{ action: 'move', key: it.key, base: 'rp1', scope: 'global' }]);
  // 挪到别的专项、顺带改过的字
  assert.deepEqual(V.awayPlan({ ...it, text: '改过的字' }, bl.get(it.key), { section: 'p:other1:rule' }).ops,
    [{ action: 'move', key: it.key, base: 'rp1', scope: 'project', project_key: 'other1', text: '改过的字' }]);
  // 资料挪成另一个专项的资料；负责人记的提到全局：谁定的不变（不顺带确认）
  const l = items.find((i) => i.code === 'RLEAD1');
  assert.deepEqual(V.awayPlan(l, bl.get(l.key), { section: 'g:rule' }).ops, [{ action: 'move', key: l.key, base: 'rl1', scope: 'global' }]);
  // 新写还没存的一行挪走：在那边记一条；空行没有改动；超字数的拦下
  assert.deepEqual(V.awayPlan(fresh, undefined, { section: 'g:note' }).ops, [{ action: 'add', kind: 'note', scope: 'global', text: '预发账号在团队密码库' }]);
  assert.deepEqual(V.awayPlan({ ...fresh, text: '' }, undefined, { section: 'g:note' }).ops, []);
  assert.equal(V.awayPlan({ ...it, text: '字'.repeat(201) }, bl.get(it.key), { section: 'g:rule' }).blocked[0].why, 'over');
  // 一处存成一个 batch，撤销码是那一次操作的
  assert.deepEqual(V.batchOp(V.awayPlan(it, bl.get(it.key), { section: 'g:rule' }).ops), { v: 43, action: 'batch', keys: [], ops: [{ action: 'move', key: it.key, base: 'rp1', scope: 'global' }] });
  assert.equal(V.tokenOf('op-away-1'), 'w-op-away-1');
  // 挪走以后：快照里这个专项没有它了，画布上也没有、基线里也去掉了 → 没有改动、没有补丁；撤销以后它回来 → 接在原来那一节末尾
  const left = items.filter((i) => i.key !== it.key);
  const bl2 = new Map([...bl].filter(([k]) => k !== it.key));
  const gone = { ...sp, entries: sp.entries.filter((e) => e.key !== it.key) };
  assert.deepEqual(V.diff(left, bl2).ops, []);
  assert.deepEqual(V.mergePlan(left, bl2, gone.entries, gone), []);
  const back = V.mergePlan(left, bl2, sp.entries, sp);
  assert.deepEqual(back.map((x) => [x.t, x.section, x.item?.key]), [['insert', 'p:demo01:rule', it.key]]);
});

test('范围：「挪到…」的去处跟着页面走——专项页是本专项规矩↔资料、提到全局、挪到别的专项（二级菜单）；设置里是全局规矩↔资料、话题、挪进专项', () => {
  const p = withProject();
  const scopes = [{ key: 'global', title: '全局' }, { key: 'topics', title: '话题' }, { key: 'p:demo01', title: '演示专项' }, { key: 'p:zz9zz9', title: '别的专项' }];
  const pd = V.destinations(V.buildCanvas(V.scopePool(p, 'p:demo01'), [], {}, {}, 'p:demo01'), scopes, p, { scope: 'p:demo01', kind: 'rule' });
  assert.deepEqual(pd.filter((d) => !d.sub).map((d) => [d.section, d.label, !!d.away]), [
    ['p:demo01:rule', '你定的规矩', false], ['p:demo01:note', '专项资料', false], ['g:rule', '提到全局', true],
  ]);
  assert.deepEqual(pd.filter((d) => d.sub).map((d) => [d.section, d.label, d.away]), [['p:zz9zz9:rule', '别的专项', true]], '二级菜单里没有自己这个专项');
  const pn = V.destinations([], [...scopes, { key: 'p:zz9zz9', title: '重复的' }], p, { scope: 'p:demo01', kind: 'note' });
  assert.deepEqual(pn.filter((d) => d.away).map((d) => d.section), ['g:note', 'p:zz9zz9:note'], '资料提到全局是「相关时才带」，挪过去还是资料；同一个专项只列一次');
  const gd = V.destinations(V.buildCanvas(V.scopePool(p, 'global'), [], {}, {}, 'global'), scopes, p, { scope: 'global', kind: 'rule' });
  assert.deepEqual(gd.filter((d) => !d.sub && !d.place).map((d) => d.section), ['g:rule', 'g:note']);
  assert.ok(gd.some((d) => d.section === 't:rule' && d.place?.topic_key === 't001'), '话题组在设置的画布上：照旧能挪进话题');
  assert.deepEqual(gd.filter((d) => d.sub).map((d) => [d.section, d.label]), [['p:demo01:rule', '演示专项'], ['p:zz9zz9:rule', '别的专项']]);
  assert.ok(gd.filter((d) => d.sub).every((d) => d.away));
  assert.equal(V.subWord('p:demo01'), '挪到别的专项…');
  assert.equal(V.subWord('global'), '挪进专项…');
  assert.equal(V.awayWord({ section: 'g:note', label: '提到全局' }), '全局 · 工作资料');
  assert.equal(V.awayWord({ section: 'p:zz9zz9:rule', label: '别的专项' }), '专项「别的专项」');
  assert.deepEqual(V.sectionPlace('p:zz9zz9:note'), { kind: 'note', place: { scope: 'project', project_key: 'zz9zz9' } });
  assert.deepEqual(V.sectionPlace('t:rule'), { kind: 'rule', place: null });
});

/* ---------- 手机端重构第 3 批：专项记忆在手机上 ---------- */
test('「负责人记的」小字：电脑写可拖入确认；手机拖不动，专项页（上面有「待你确认」）不写，别处说点开一条确认', () => {
  assert.equal(V.leadHint(false, true), '可拖入「你定的规矩」确认');
  assert.equal(V.leadHint(true, true), '');
  assert.equal(V.leadHint(true, false), '点开一条可确认是你定的');
  // 测试里没有 window：按电脑画，分节标题旁照旧是“可拖入”
  const g = V.buildCanvas(pool(), ['demo01'], {}, {}, 'p:demo01');
  const lead = g[0].sections.find((s) => s.id.endsWith(':lead'));
  if (lead) assert.equal(lead.hint, '可拖入「你定的规矩」确认');
});

test('手机「待你确认」：这个专项在用的、负责人记的规矩，去掉点过「忽略」的；你定的、资料、收起了的、别的专项的不列', () => {
  const es = [
    entry({ key: 'project:p1:a', scope: 'project', project_key: 'p1', said: 'summary', by: 'lead' }),
    entry({ key: 'project:p1:b', scope: 'project', project_key: 'p1', said: 'owner' }),
    entry({ key: 'project:p1:c', scope: 'project', project_key: 'p1', said: 'summary', kind: 'note' }),
    entry({ key: 'project:p1:d', scope: 'project', project_key: 'p1', said: 'summary', status: 'archived' }),
    entry({ key: 'project:p2:e', scope: 'project', project_key: 'p2', said: 'summary' }),
    entry({ key: 'project:p1:f', scope: 'project', project_key: 'p1', said: 'summary' }),
  ];
  assert.deepEqual(V.pendingConfirm(es, 'p1', new Set(['project:p1:f'])).map((e) => e.key), ['project:p1:a']);
  const page = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'ProjectMemory.tsx'), 'utf8');
  assert.match(page, /batchOp\(\[\{ action: 'confirm', key: e\.key, base: e\.rev \}\]\)/u, '确认发 confirm，带条目 rev');
  assert.match(page, />确认入规矩<\/button>[\s\S]*?>忽略<\/button>/u);
});

test('TipTap 视图挂载安全与设置主内容区局部错误边界：不裸摸未挂载 editor.view，单页出错不拖垮整站', () => {
  const cvDir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
  const readCv = (name) => readFileSync(join(cvDir, name), 'utf8');
  const uce = readCv('useCanvasEditor.ts');
  assert.match(uce, /handleDOMEvents\s*:\s*\{[\s\S]*?compositionend/u, 'useCanvasEditor 须经 editorProps.handleDOMEvents 监听 compositionend');
  assert.doesNotMatch(uce, /editor\.view\.dom/u, 'useCanvasEditor 不得在 useEffect 中直接访问 editor.view.dom');

  for (const name of [
    'useCanvasEditor.ts',
    'HomeDoc.tsx',
    'MemoryCanvas.tsx',
    'RichText.tsx',
    'canvasKeys.ts',
    'useCanvasDrag.ts',
    'useCanvasMerge.ts',
    'useCanvasSave.ts',
    'useCanvasSections.ts',
  ]) {
    const src = readCv(name);
    assert.doesNotMatch(src, /\b(?:editor|ed|this\.editor|edRef\.current)\??\.view\b/u, `${name} 访问编辑器 view 须经统一挂载守卫函数`);
  }

  const settings = readCv('Settings.tsx');
  assert.match(settings, /import\s+\{[^}]*ErrorBoundary[^}]*\}\s+from\s+'react-error-boundary'/u, 'Settings.tsx 须引入 ErrorBoundary');
  assert.match(settings, /<ErrorBoundary\b[\s\S]*resetKeys=/u, '设置页主内容区须外包带 resetKeys 的局部 ErrorBoundary');
});
