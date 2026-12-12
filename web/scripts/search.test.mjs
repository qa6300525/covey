// 搜索（数据约定 v68）：拆词、话题级算中、高亮切分，和服务端按会话聚合的搜索在真库（进程内 PGlite，同自托管）上的结果。
// 跑：npm run test:search
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { markParts, searchTerms, termsHitTopic, SEARCH_TERMS_MOST } from '../shared/search.ts';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { SearchReads } from '../server/modules/workbench/workbench.search.ts';
import { snippetText } from '../client/src/cv/searchIndex.ts';

test('命中片段只留读者看到的字：链接和图片留方括号里的字，截断的半截链接去掉网址，去掉记号和豆腐块', () => {
  assert.equal(
    snippetText('部署按 [部署文档](https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rollback) 回退。'),
    '部署按 部署文档 走，出事按 回滚手册 回退。',
  );
  assert.equal(snippetText('档](https://example.com/docs/deploy) 走，出事按'), '档 走，出事按', '片段从链接中间截起');
  assert.equal(snippetText('出事按 [回滚手册](https://example.com/docs/rol'), '出事按 回滚手册', '片段截在网址中间');
  assert.equal(snippetText('看图 ![架构图](https://x.test/a.png "图") 和 [T1426](https://x.test/t/1426)'), '看图 架构图 和 T1426');
  assert.equal(snippetText('## 结论 **已上线** `abc1234` > 引用'), '结论 已上线 abc1234 引用');
  assert.equal(snippetText('前▯后�​，全角，标点：保留'), '前后，全角，标点：保留', '豆腐块、零宽和私用区去掉，全角标点不动');
  assert.equal(snippetText('[a](b) [c](d)'), 'a c');
  assert.equal(snippetText('https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rollback) 回退。'), '走，出事按 回滚手册 回退。', '片段从网址中间截起');
  assert.equal(snippetText('回退。| 第1列 | 第2列 |\n|---|:---:|'), '回退。 第1列 第2列', '表格的竖线和分隔线');
  assert.equal(snippetText('步骤 1) 先停服务'), '步骤 1) 先停服务', '不带 / 的不当网址');
  assert.equal(snippetText('数组 a[0] 和 b[1] 不是链接'), '数组 a[0] 和 b[1] 不是链接');
});

const words = (q) => searchTerms(q).map((t) => [t.text, t.number, t.code]);

test('拆词：空格分开、小写、全角变半角、去重；T 号和纯数字认成号', () => {
  assert.deepEqual(words('T514 报错'), [['t514', 514, true], ['报错', null, false]]);
  assert.deepEqual(words('514'), [['514', 514, false]]);
  assert.deepEqual(words('t 514  Covey'), [['t514', 514, true], ['covey', null, false]]);
  assert.deepEqual(words('#88'), [['t88', 88, true]]);
  assert.deepEqual(words('ＣＯＶＥＹ　５１４'), [['covey', null, false], ['514', 514, false]]);
  assert.deepEqual(words('部署 部署 妙搭'), [['部署', null, false], ['妙搭', null, false]]);
  assert.deepEqual(words('0'), [['0', null, false]], '0 不是话题号');
  assert.deepEqual(words('   '), []);
  assert.equal(searchTerms('a b c d e f g h').length, SEARCH_TERMS_MOST);
  assert.deepEqual(words('t5143x'), [['t5143x', null, false]], '后面跟着字的不是 T 号');
});

test('话题级算中：每个词都要中，T 号只认号，纯数字号和字面都认', () => {
  const t = searchTerms('T514');
  assert.equal(termsHitTopic(t, 514, '随便'), true);
  assert.equal(termsHitTopic(t, 515, '标题里写着 t514'), false);
  const n = searchTerms('514 部署');
  assert.equal(termsHitTopic(n, 514, '妙搭部署'), true);
  assert.equal(termsHitTopic(n, 9, '第 514 次部署'), true);
  assert.equal(termsHitTopic(n, 9, '第 514 次'), false, '少一个词不算');
  assert.equal(termsHitTopic([], 514, 'x'), false);
});

test('高亮切分：几个词都标出来，重叠的并起来，大小写不分', () => {
  assert.deepEqual(markParts('Covey 部署到妙搭', searchTerms('covey 妙搭')), [['Covey', true], [' 部署到', false], ['妙搭', true]]);
  assert.deepEqual(markParts('abcabc', searchTerms('bc ab')), [['abcabc', true]]);
  assert.deepEqual(markParts('没有', searchTerms('x')), [['没有', false]]);
});

/* ---- 服务端：真库上跑 ---- */

async function db() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  const ex = {
    execute: (q) => {
      const { sql, params } = dialect.sqlToQuery(q);
      return pg.query(sql, params);
    },
  };
  const put = async (text, params) => pg.query(text, params);
  return { pg, ex, put };
}

const NOW = 1_796_400_000;

async function seed(put) {
  await put(`insert into projects(key, title, status, data, updated_at) values ($1, $2, '在做', $3, $4)`,
    ['p1', '产品打磨与 CUA 全面优化 Covey', JSON.stringify({ goal: '网页工作台推倒重来、搜索与快切' }), NOW]);
  const topic = (key, number, title, project, data, at) =>
    put(`insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, $5, $6)`,
      [key, number, title, project, JSON.stringify(data), at]);
  await topic('k514', 514, '妙搭发布流程', null, { kind: 'topic', gist: { essence: '网页发布到妙搭', goal: '一键发布' } }, NOW - 100);
  await topic('k9', 9, '日志里一堆报错', null, { kind: 'topic' }, NOW - 50);
  await topic('k77', 77, '搜索弹窗', 'p1', { kind: 'topic' }, NOW - 10);
  await topic('lead1', null, '负责人', 'p1', { kind: 'lead' }, NOW - 5);
  await topic('k800', 800, '别的话题', null, { kind: 'topic', chat: { name: '算法组' } }, NOW - 500);
  const turn = (key, topicKey, seq, role, body, data) =>
    put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, $3, $4, $5, $6)`, [key, topicKey, seq, role, body, JSON.stringify(data)]);
  await turn('a1', 'k514', 1, 'owner', '帮我把网页发到妙搭', { started_at: NOW - 400, ended_at: NOW - 400 });
  await turn('a2', 'k514', 2, 'agent', '发布时报错：构建超时，已重试', { started_at: NOW - 300, ended_at: NOW - 290 });
  await turn('a3', 'k514', 3, 'owner', '原文', { started_at: NOW - 200, ended_at: NOW - 200, display: '改过的话：再试一次部署' });
  for (let i = 1; i <= 5; i += 1) await turn(`b${i}`, 'k9', i, 'agent', `第 ${i} 次报错，T514 那边也看看`, { ended_at: NOW - 100 + i });
  await turn('c1', 'k77', 1, 'agent', 'Covey 的搜索要按会话聚合', { ended_at: NOW - 20 });
  await turn('l1', 'lead1', 1, 'agent', '调度记录：派了 T77 做搜索', { ended_at: NOW - 6 });
  // Agent 那一轮的 data 里就算有 display 也不读（只读 body）
  await turn('d1', 'k800', 1, 'agent', '正文没有那个词', { ended_at: NOW - 600, display: '藏在 display 里的报错' });
  // merged=true 的合并轮次页面没有 DOM 锚点，搜索 SQL 必须排除
  await turn('m1', 'k800', 2, 'agent', '合并隐藏词不要被搜出来', { ended_at: NOW - 590, merged: true });
  await put(`insert into sync_state(name, value) values ('topic_archive', $1)`, [JSON.stringify({
    rev: 'r1',
    data: {
      topics: [
        { key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '远程开发机', at: NOW - 40 * 86400 },
        { key: 'old312', number: 312, title: 'frontier llm 相关的词', project: '产品打磨与 CUA 全面优化 Covey', essence: '', at: NOW - 35 * 86400 },
        { key: 'k514', number: 514, title: '目录推得慢一拍，网页上其实还在', project: '', essence: '', at: NOW - 31 * 86400 },
      ],
      cut: 0,
    },
  })]);
}

test('服务端搜索：按会话聚合、纯数字、T 号加词、多词、专项、历史目录、旧页面的平铺结果', async () => {
  const { pg, ex, put } = await db();
  try {
    await seed(put);
    const s = new SearchReads(ex);

    // 纯数字：号对上的话题排第一（话题级），正文里写着 514 的会话也在
    const n = await s.search('514');
    assert.equal(n.groups[0].topic_key, 'k514');
    assert.deepEqual(n.groups[0].fields, ['number']);
    assert.ok(n.groups.some((g) => g.topic_key === 'k9' && g.count === 5), '正文提到 T514 的 5 轮聚成一组');
    const k9 = n.groups.find((g) => g.topic_key === 'k9');
    assert.equal(k9.hits.length, 3, '一组只给最新 3 轮');
    assert.deepEqual(k9.hits.map((h) => h.seq), [5, 4, 3]);
    assert.match(k9.hits[0].snippet, /T514/);

    // T 号加词：号对上 514、正文有“报错”的那一轮；别的话题里的“报错”不算（它们正文里写的是 t514，字面也中，但“报错”+“t514”都在正文里）
    const t = await s.search('T514 报错');
    const keys = t.groups.map((g) => g.topic_key);
    assert.equal(keys[0], 'k514');
    assert.equal(t.groups[0].count, 1);
    assert.equal(t.groups[0].hits[0].seq, 2);
    assert.ok(!keys.includes('k800'), 'display 不是用户那一轮的不读');

    // merged=true 合并轮次不得出现在搜索结果中
    const mergedHit = await s.search('合并隐藏词');
    assert.equal(mergedHit.groups.length, 0);

    // 多词：每个词都要中，大小写不分；用户那一轮读改过的 display
    const m = await s.search('再试一次 部署');
    assert.deepEqual(m.groups.map((g) => g.topic_key), ['k514']);
    assert.equal(m.groups[0].hits[0].seq, 3);
    assert.equal((await s.search('covey 聚合')).groups[0].topic_key, 'k77');
    assert.equal((await s.search('COVEY 聚合')).groups[0].topic_key, 'k77');
    assert.deepEqual((await s.search('covey 没有这个词')).groups, []);

    // 专项：名字、目标；只中专项名的话题不一个个列（搜“covey”只出专项和正文写了 Covey 的会话）
    const p = await s.search('covey');
    assert.deepEqual(p.projects.map((x) => [x.key, x.fields]), [['p1', ['title']]]);
    assert.deepEqual(p.groups.map((g) => g.topic_key), ['k77']);
    assert.deepEqual((await s.search('快切')).projects.map((x) => [x.key, x.fields]), [['p1', ['goal']]]);
    // 专项名加正文：负责人的会话（标题是“负责人”）靠专项名对上
    const lead = await s.search('cua 调度记录');
    assert.deepEqual(lead.groups.map((g) => [g.topic_key, g.kind]), [['lead1', 'lead']]);
    // 要点、群名也算话题级
    assert.deepEqual((await s.search('一键发布')).groups.map((g) => [g.topic_key, g.fields]), [['k514', ['gist']]]);
    assert.deepEqual((await s.search('算法组')).groups.map((g) => [g.topic_key, g.fields]), [['k800', ['chat']]]);

    // 历史目录：超过 30 天的 T 号能搜到；网页上还在的不重复列
    const old = await s.search('T178');
    assert.deepEqual(old.archived.map((r) => r.key), ['old178']);
    assert.deepEqual((await s.search('514')).archived, []);
    assert.deepEqual((await s.search('frontier')).archived.map((r) => r.number), [312]);
    assert.deepEqual((await s.search('T178')).projects, [], 'T 号不找专项');

    // 空词、只有空白
    assert.deepEqual((await s.search('   ')).groups, []);

    // 旧页面：平铺，话题级在前（seq 为 null），轮次在后、新的在前
    const flat = await s.legacy('514', 30);
    assert.equal(flat[0].topic_key, 'k514');
    assert.equal(flat[0].seq, null);
    assert.ok(flat.slice(1).every((h) => h.seq !== null));
    assert.deepEqual(flat.slice(1, 3).map((h) => h.seq), [5, 4]);
    assert.equal((await s.legacy('514', 2)).length, 2);
  } finally {
    await pg.close();
  }
});

test('服务端搜索：会话多于 40 个时只给最新的 40 个、写明还有', async () => {
  const { pg, ex, put } = await db();
  try {
    for (let i = 0; i < 45; i += 1) {
      await put(`insert into topics(key, number, title, data, updated_at) values ($1, $2, $3, '{}', $4)`, [`t${i}`, 1000 + i, `话题 ${i}`, NOW]);
      await put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, 1, 'agent', '都提到了词根', $3)`,
        [`u${i}`, `t${i}`, JSON.stringify({ ended_at: NOW + i })]);
    }
    const r = await new SearchReads(ex).search('词根');
    assert.equal(r.groups.length, 40);
    assert.equal(r.more, true);
    assert.equal(r.groups[0].topic_key, 't44');
  } finally {
    await pg.close();
  }
});

test('负责人调度（v68）：服务端把轮次的 wake 原样交给页面，形状不对的丢掉', async () => {
  const { wakeOf } = await import('../server/modules/workbench/workbench.shapes.ts');
  assert.deepEqual(wakeOf({ why: '收件箱有新回执', text: '核验 T9', extra: 1 }), { why: '收件箱有新回执', text: '核验 T9' });
  assert.deepEqual(wakeOf({ why: 3 }), { why: '', text: '' });
  assert.equal(wakeOf(['x']), undefined);
  assert.equal(wakeOf(undefined), undefined);
});
