// 专项简报与目标检查表共用的基础判定（client/src/cv/progressData.ts）与服务端形状过滤（workbench.shapes.ts）。跑：npm run test:progress
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as G from '../client/src/cv/progressData.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const it = (id, extra = {}) => ({ id, criterion: `标准 ${id}`, topic: '', needs: [], evidence: '', gap: '', state: 'open', at: 100, ...extra });
const topic = (key, tone, extra = {}) => ({ key, number: Number(key.slice(1)), title: key, kind: 'topic', project_key: 'p1', state: '', unseen: false, updated_at: 1, tone, ...extra });

test('等你按缺口文字推断：本专项 c14、c16 的缺口原文命中，c4、c9、c18、c20 不命中', () => {
  const hit = {
    c14: '只差主人操作：设置卡「配置 › 新话题」固定为 Claude GreenCloud Opus 5.5 xhigh（T67 13:35 核对仍全空）。研报专项的 T77、T81 换豆包工作配置要主人在话题卡点“换配置”，不归本专项；本专项 T74、T76、T78 已做完不用换，T82 的活已由 T85 接手也不用换',
    c16: 'T70 #871 已做完机器人侧：权限 im:chat.tabs:read / write_only 生效，list_tabs 回读标签 is_built_in=true、url 指向网页应用，说明在 chat-tabs.md。只差主人在飞书客户端实测内嵌打开；仍跳浏览器就回 T70 查 H5 安全域名',
  };
  const miss = {
    c4: '主人 11-25 13:43 定排进 T85 部署后的下一批；c20 部署完再开话题做（不默认给 Codex）',
    c9: '主人 14:13 在 T86 确认按 E 做（不改用同事网关），443 先不开。T86 #929 在离线开发 E（第 1/5 步：摸清隧道服务和监控），之后写分流器和单测、临时端口 13499 实测、监控兼容多连接。切换要等空闲，不和 T85 部署同时做，由负责人叫 T86 回来切；监控上线和切换都先问主人',
    c18: 'T87 只调研、出方案和样稿，不改源码、不部署；14:1x 已补主人的量化追踪文档作参考、要求三栏结构。主人定形态后再派实施（上线要部署时先问主人）',
    c20: 'T85 13:17 前置核对都过了：预检 ok=true，两边远端一致，T76 SHA 一致。还在等空闲：T86 #929 在开发 E，T87 在调研；T50、T80 不在本专项。T86、T87 都结束后由负责人叫 T85 回来查是否空闲；T85 部署和 T86 的 E 切换分开做。部署后两条额度线路的 Codex 验收，等 11-26 00:00 额度重置后补测',
  };
  for (const [id, gap] of Object.entries(hit)) assert.ok(G.OWNER_GAP.test(gap), id);
  for (const [id, gap] of Object.entries(miss)) assert.ok(!G.OWNER_GAP.test(gap), id);
  assert.equal(G.ownerWaits(it('c14', { state: 'blocked', gap: hit.c14 })), true);
  assert.equal(G.ownerWaits(it('c20', { gap: miss.c20 })), false);
});

test('等你按缺口文字推断：“用户”和“主人”两种都认；和 Covey 的 OWNER_GAP 是同一条', () => {
  const hit = ['只差用户点头', '等用户试玩', '要用户在话题卡点换配置', '需要用户拍板', '只差主人点头', '等主人试玩', '要主人在话题卡点换配置', '需要主人拍板'];
  const miss = ['用户说不要了', '主人 11-25 定排进下一批', '等外部接口', ''];
  for (const gap of hit) assert.ok(G.OWNER_GAP.test(gap), gap);
  for (const gap of miss) assert.ok(!G.OWNER_GAP.test(gap), gap);
  for (const gap of hit) assert.equal(G.ownerWaits({ gap }), true, gap);
  assert.equal(G.ownerWaits({ gap: '只差用户点头', waiting_on: '' }), false);
  assert.equal(G.ownerWaits({ gap: '没有关键词', waiting_on: 'owner' }), true);
  const py = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'covey', 'core', 'project_checklist.py'), 'utf8');
  const m = /^OWNER_GAP = re\.compile\(r"(.*)"\)$/mu.exec(py);
  assert.ok(m, 'core/project_checklist.py 里找不到 OWNER_GAP');
  assert.equal(G.OWNER_GAP.source, m[1]);
});

test('简报共用的活导出完整有效，旧三栏 11 处死导出已清理', () => {
  assert.equal(G.isMet('done'), true);
  assert.equal(G.isMet('dropped'), true);
  assert.equal(G.isMet('open'), false);
  assert.equal(G.ownerSince({ waiting_since: 500, at: 100 }), 500);
  assert.equal(G.ownerSince({ at: 100 }), 100);
  assert.deepEqual(['c10', 'c2', 'c1'].sort(G.byId), ['c1', 'c2', 'c10']);

  const t7 = topic('t7', 'running', { running: { step_label: '在跑测试', step_kind: 'command', plan_doing: '跑全量', plan_done: 2, plan_total: 5, started_at: 1 } });
  const t9 = topic('t9', 'done');
  assert.equal(G.ownerTopic({ topic: 'T7' }, [t7, t9])?.key, 't7');
  assert.equal(G.ownerTopic({ topic: 't7', topics: ['t9'] }, [t7, t9]), undefined, '挂了不止一个话题时不误跳');
  assert.deepEqual(G.topicNow(t7), { live: true, word: '在做', phase: '跑全量', done: 2, total: 5 });
  assert.equal(G.topicNow(t9).live, false);

  assert.equal(G.cut('一二三四五六', 4), '一二三四…');
  const q = G.ownerQuote(it('c20', { criterion: '一'.repeat(45), gap: '二'.repeat(70) }));
  assert.equal(q, `关于 c20「${'一'.repeat(40)}…」· 等你 · ${'二'.repeat(60)}…`);
  assert.equal(G.withQuote(q, '先等一下'), `${q}\n先等一下`);
  assert.equal(G.withQuote(q, '  '), `${q}\n`);

  for (const dead of ['COL_WORD', 'board', 'depGraph', 'endedWords', 'entryDecisions', 'milestoneDays', 'ownerDecisions', 'projectDecisions', 'quoteOf', 'stateWord', 'waitingTopics']) {
    assert.equal(dead in G, false, `已清理的旧三栏死导出不应再存在：${dead}`);
  }
});

test('服务端只收数组，按类型过滤：state 只认 open、done、blocked、dropped，坏的那条不要，一条不剩就当没推', () => {
  assert.equal(S.checklistOf(undefined), undefined);
  assert.equal(S.checklistOf({ items: [] }), undefined);
  assert.equal(S.checklistOf([{ id: 'c1', criterion: '', state: 'open' }]), undefined);
  const got = S.checklistOf([
    { id: 'c1', criterion: ' 新库能写 ', topic: 'tk', needs: ['c2', 'bad', 3], evidence: 'a1b2c3d', gap: '', state: 'done', at: 12.5, job: 'k' },
    { id: 'c2', criterion: '对账', state: 'waiting' },
    { id: 'x3', criterion: '不是条目', state: 'open' },
    { id: 'c1', criterion: '重复的', state: 'open' },
    { id: 'c4', criterion: '对账一致', state: 'blocked', at: 'soon' },
    'c5',
  ]);
  assert.deepEqual(got, [
    { id: 'c1', criterion: '新库能写', topic: 'tk', needs: ['c2'], evidence: 'a1b2c3d', gap: '', state: 'done', at: 12.5 },
    { id: 'c4', criterion: '对账一致', topic: '', needs: [], evidence: '', gap: '', state: 'blocked', at: 0 },
  ]);
  assert.equal(S.projectNotesOf('x'), undefined);
  assert.deepEqual(S.projectNotesOf([{ id: 'n1', at: 5, kind: 'milestone', text: '上线' }, { id: 'n2', text: '' }, { text: '只有正文' }]), [
    { id: 'n1', at: 5, kind: 'milestone', text: '上线' },
    { id: '', at: 0, kind: 'note', text: '只有正文' },
  ]);
  assert.equal(S.projectNotesOf(Array.from({ length: 14 }, (_, i) => ({ id: `n${i}`, text: `第 ${i} 条` }))).length, 10);
});

test('专项页：第一期的三栏和旧简报已换成一页简报，三栏组件不再有', () => {
  const page = readFileSync(join(CV, 'ProjectPage.tsx'), 'utf8');
  assert.match(page, /\['brief', '\/brief', '简报'\]/u);
  assert.doesNotMatch(page, /ProjectProgress/u);
});
