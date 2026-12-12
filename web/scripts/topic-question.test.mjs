// 话题右侧真实问题展示：引用/转发整形（quoteOf）、空标题与空目标兜底、引用预览折叠。
// 跑：npm run test:topic-question
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as T from '../client/src/cv/topicText.ts';

test('quoteOf 规范化引用字段、裁剪超长文本并忽略空内容', () => {
  assert.equal(S.quoteOf(null), undefined);
  assert.equal(S.quoteOf({ label: '引用消息', text: '   ' }), undefined);
  const longText = '问'.repeat(9000);
  const longLabel = '标'.repeat(60);
  const parsed = S.quoteOf({ label: `  ${longLabel}  `, text: `  ${longText}  ` });
  assert.ok(parsed);
  assert.equal(Array.from(parsed.label || '').length, 40);
  assert.equal(parsed.text.length, 8000);
  assert.deepEqual(S.quoteOf({ text: '直接贴出来的卡片正文' }), { text: '直接贴出来的卡片正文' });
});

test('topicGoal 与 topicDisplayTitle 在标题和要点为空时从首条有效用户提问兜底', () => {
  const turns = [
    { key: 'k1', seq: 1, role: 'owner', status: 'done', body: '旧文本', merged: true },
    { key: 'k2', seq: 2, role: 'owner', status: 'done', body: '原始', display: '**排查负责人扎堆追加问题**\n详情如下' },
    { key: 'k3', seq: 3, role: 'agent', status: 'running', body: '' },
  ];
  const emptyTopic = { title: '', gist: undefined };
  assert.equal(T.firstOwnerSummary(turns), '排查负责人扎堆追加问题 详情如下');
  assert.equal(T.topicGoal(emptyTopic, turns), '排查负责人扎堆追加问题 详情如下');
  assert.equal(T.topicDisplayTitle(emptyTopic, turns), '排查负责人扎堆追加问题 详情如下');

  // 仅有引用正文时也能兜底
  const quoteOnly = [
    { key: 'k4', seq: 1, role: 'owner', status: 'done', body: '', quote: { label: '引用消息', text: '信宇反馈每次转发都落到一个话题' } },
  ];
  assert.equal(T.topicGoal(emptyTopic, quoteOnly), '信宇反馈每次转发都落到一个话题');

  // 标题或要点存在时优先保留原值
  assert.equal(T.topicGoal({ title: '原标题', gist: { essence: '核心本质' } }, turns), '核心本质');
  assert.equal(T.topicDisplayTitle({ title: '原标题', gist: { essence: '核心本质' } }, turns), '原标题');
  assert.equal(T.topicGoal(emptyTopic, []), '');
  assert.equal(T.topicDisplayTitle(emptyTopic, []), '');
});

test('quotePreview 短内容直出、超过 4 行或 180 字折叠并给出总字数', () => {
  const short = T.quotePreview('第一行\n第二行\n第三行');
  assert.equal(short.truncated, false);
  assert.equal(short.collapsed, '第一行\n第二行\n第三行');
  assert.equal(short.total, 11);

  const manyLines = T.quotePreview('1\n2\n3\n4\n5');
  assert.equal(manyLines.truncated, true);
  assert.equal(manyLines.collapsed, '1\n2\n3\n4…');
  assert.equal(manyLines.total, 9);

  const longSingle = T.quotePreview('字'.repeat(240));
  assert.equal(longSingle.truncated, true);
  assert.equal(Array.from(longSingle.collapsed).length, 181);
  assert.ok(longSingle.collapsed.endsWith('…'));
  assert.equal(longSingle.total, 240);
});

test('topicGoal 与 topicDisplayTitle 在快照未命中（t 为空）时不崩溃，TopicPage 首次取回外部话题先等待快照', () => {
  const turns = [
    { key: 'k1', seq: 1, role: 'owner', status: 'done', body: '/agent 帮我解读一下这段说明' },
  ];
  assert.equal(T.topicDisplayTitle(undefined, []), '');
  assert.equal(T.topicDisplayTitle(null, []), '');
  assert.equal(T.topicGoal(undefined, []), '');
  assert.equal(T.topicGoal(null, []), '');
  assert.equal(T.topicDisplayTitle(undefined, turns), '/agent 帮我解读一下这段说明');
  assert.equal(T.topicGoal(undefined, turns), '/agent 帮我解读一下这段说明');

  const topicPageSrc = readFileSync(new URL('../client/src/cv/TopicPage.tsx', import.meta.url), 'utf8');
  assert.match(
    topicPageSrc,
    /useTurns\(key,\s*hasSnapTopic \|\| !fetchWanted\(loc\.search\)\)/u,
    'TopicPage 在 ?fetch=1 且快照尚未落地时须暂停轮次请求，避免先打 404 且抢占 snapshot 轮询',
  );
  assert.match(
    topicPageSrc,
    /const noteDisplayTitle: string = \(t \? topicDisplayTitle\(t, turns\) : ''\) \|\| '话题';/u,
    'TopicPage 必须在进入 !t && fetchWanted 分支前保护 noteDisplayTitle 不对空 t 求解',
  );
  assert.match(
    topicPageSrc,
    /const workspace: string = data\?\.topic\?\.workspace \?\? '';/u,
    'TopicPage 读取 data.topic.workspace 须带可选链',
  );
});
