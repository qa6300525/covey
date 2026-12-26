// W52 Wave 7-A (FEAT-054): T 号识别/跳转、问题卡整卡背景与多来源胶囊、既有保护套件源码契约单测。
// 跑：npm run test:w52-w7a
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as TR from '../client/src/cv/topicRef.ts';
import {
  CONTRACT_VERSION,
  QUESTION_SOURCE_TOPICS_MAX,
  QUESTION_SUMMARY_MAX_CHARS,
} from '../shared/api.interface.ts';
import { questionSourcesOf, questionSummaryOf } from '../server/modules/workbench/workbench.v4.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const CV = join(ROOT, 'web', 'client', 'src', 'cv');
const WEB = join(ROOT, 'web');

test('CONTRACT_VERSION 严守 63 且常量口径正确', () => {
  assert.equal(CONTRACT_VERSION, 63);
  assert.equal(QUESTION_SUMMARY_MAX_CHARS, 300);
  assert.equal(QUESTION_SOURCE_TOPICS_MAX, 6);
});

test('splitTopicText 准确切分中文语境 T 号并严格排除时间戳/T0/标识符/路径', () => {
  assert.deepEqual(TR.splitTopicText(''), []);
  assert.deepEqual(TR.splitTopicText('没有编号的普通句子'), [{ kind: 'text', value: '没有编号的普通句子' }]);

  // 合法中文标点/括号/空格边界
  assert.deepEqual(TR.splitTopicText('请看 T12、T105（与 T999999）'), [
    { kind: 'text', value: '请看 ' },
    { kind: 'topic', number: 12, label: 'T12' },
    { kind: 'text', value: '、' },
    { kind: 'topic', number: 105, label: 'T105' },
    { kind: 'text', value: '（与 ' },
    { kind: 'topic', number: 999999, label: 'T999999' },
    { kind: 'text', value: '）' },
  ]);

  // 非法边界：ISO 时间戳、前导 0、T0、标识符后缀/前缀、超 6 位、短横/斜杠前缀
  const negatives = [
    '2026-12-27T01:32:27+08:00',
    'T0 和 T01 不是话题',
    'T12_foo 与 T12a 与 fooT12',
    'T1234567 超过上限',
    '/tmp/T12/out.log 与 foo-T12',
  ];
  for (const s of negatives) {
    assert.deepEqual(TR.splitTopicText(s), [{ kind: 'text', value: s }], `误匹配了: ${s}`);
  }
});

test('matchInlineCodeTopic 仅匹配纯 T 号行内代码，不误触路径与表达式', () => {
  assert.equal(TR.matchInlineCodeTopic('T12'), 12);
  assert.equal(TR.matchInlineCodeTopic('  T588  '), 588);
  assert.equal(TR.matchInlineCodeTopic('T0'), null);
  assert.equal(TR.matchInlineCodeTopic('T05'), null);
  assert.equal(TR.matchInlineCodeTopic('T12_foo'), null);
  assert.equal(TR.matchInlineCodeTopic('/Users/a/T12'), null);
  assert.equal(TR.matchInlineCodeTopic('T12 + T13'), null);
});

test('topicChipHref / parseTopicNumberParam / resolvedTopicPath / custom schemes 路由映射', () => {
  assert.equal(TR.topicChipHref(42, 'topic-key-42'), '/topics/topic-key-42');
  assert.equal(TR.topicChipHref(42, ''), '/t/42');
  assert.equal(TR.topicChipHref(42, null), '/t/42');
  assert.equal(TR.topicChipHref(0, null), '/board');

  assert.equal(TR.parseTopicNumberParam('42'), 42);
  assert.equal(TR.parseTopicNumberParam('T42'), 42);
  assert.equal(TR.parseTopicNumberParam('t999999'), 999999);
  assert.equal(TR.parseTopicNumberParam('0'), null);
  assert.equal(TR.parseTopicNumberParam('012'), null);
  assert.equal(TR.parseTopicNumberParam('1000000'), null);
  assert.equal(TR.parseTopicNumberParam('abc'), null);

  assert.equal(TR.resolvedTopicPath({ key: 'bk', kind: 'butler', project_key: null }), '/butler');
  assert.equal(TR.resolvedTopicPath({ key: 'lk', kind: 'lead', project_key: 'proj1' }), '/projects/proj1');
  assert.equal(TR.resolvedTopicPath({ key: 'tk', kind: 'topic', project_key: 'proj1' }), '/topics/tk');

  assert.equal(TR.isCoveyTopicScheme('covey-topic:abc'), true);
  assert.equal(TR.isCoveyTopicScheme('covey-topic-num:12'), true);
  assert.equal(TR.isCoveyTopicScheme('covey-topic-code:12'), true);
  assert.equal(TR.isCoveyTopicScheme('javascript:alert(1)'), false);

  assert.deepEqual(TR.decodeCoveyTopicNumHref('covey-topic-num:88'), { number: 88, code: false });
  assert.deepEqual(TR.decodeCoveyTopicNumHref('covey-topic-code:88'), { number: 88, code: true });
  assert.equal(TR.decodeCoveyTopicNumHref('covey-topic-num:0'), null);
  assert.equal(TR.parseTopicLabelNumber('T88'), 88);
  assert.equal(TR.parseTopicLabelNumber('X88'), null);
});

test('服务端 questionSummaryOf 与 questionSourcesOf 清洗、去重与 6 项截断', () => {
  assert.equal(questionSummaryOf(''), undefined);
  assert.equal(questionSummaryOf(123), undefined);
  assert.equal(questionSummaryOf('第一段  \n\n\n\n  第二段 '), '第一段\n\n第二段');
  const clipped = questionSummaryOf('字'.repeat(QUESTION_SUMMARY_MAX_CHARS + 20));
  assert.equal(Array.from(clipped).length, QUESTION_SUMMARY_MAX_CHARS);
  assert.ok(clipped.endsWith('…'));

  const rawSources = [
    { topic_key: 't1', number: 11, title: '来源一', auto_linked: true },
    { topic_key: 't1', number: 11, title: '重复忽略' },
    { topic_key: '', number: 12, title: '空key忽略' },
    { topic_key: 't2', number: 12, title: '来源二', inferred: true },
    { topic_key: 't3', number: 13, title: '来源三' },
    { topic_key: 't4', number: 14, title: '来源四' },
    { topic_key: 't5', number: 15, title: '来源五' },
    { topic_key: 't6', number: 16, title: '来源六' },
    { topic_key: 't7', number: 17, title: '超限截断' },
  ];
  const clean = questionSourcesOf(rawSources);
  assert.equal(clean.length, QUESTION_SOURCE_TOPICS_MAX);
  assert.deepEqual(clean[0], { topic_key: 't1', number: 11, title: '来源一', auto_linked: true });
  assert.deepEqual(clean[1], { topic_key: 't2', number: 12, title: '来源二', inferred: true });
  assert.equal(clean.some((x) => x.topic_key === 't7'), false);
});

test('源码契约：FEAT-054 挂载点与既有红线保护（T536 终端 / W51 快捷键 / Md 流式预览 / Steward / 6套主题）', () => {
  // 1. app.tsx 注册 /t/:number 与 /topics/num/:number
  const app = readFileSync(join(WEB, 'client', 'src', 'app.tsx'), 'utf8');
  assert.match(app, /path="t\/:number"/u);
  assert.match(app, /path="topics\/num\/:number"/u);
  assert.match(app, /TopicByNumberPage/u);

  // 2. Question.tsx 保留 W51 快捷键与 Steward 元信息，并渲染 summary / source_topics / pack rows
  const q = readFileSync(join(CV, 'Question.tsx'), 'utf8');
  assert.match(q, /data-testid="question-summary"/u);
  assert.match(q, /data-testid="question-source-bar"/u);
  assert.match(q, /data-testid="question-source-omitted"/u);
  assert.match(q, /data-testid="question-pack-rows"/u);
  assert.match(q, /data-testid="question-hotkey-hint"/u);
  assert.match(q, /<StewardQuestionMeta question=\{question\} \/>/u);

  // 3. Md.tsx 保留流式分块、本地路径预览、T292 表格，并支持 3 种 topic scheme 胶囊
  const md = readFileSync(join(CV, 'Md.tsx'), 'utf8');
  assert.match(md, /splitStableMarkdownBlocks/u);
  assert.match(md, /STREAM_THROTTLE_MS/u);
  assert.match(md, /openFilePreview/u);
  assert.match(md, /MdTable/u);
  assert.match(md, /COVEY_TOPIC_NUM_SCHEME/u);
  assert.match(md, /COVEY_TOPIC_CODE_SCHEME/u);
  assert.match(md, /<TopicChip/u);

  // 4. TopicPage.tsx 严守 T536 Web Terminal 按钮零回归
  const tp = readFileSync(join(CV, 'TopicPage.tsx'), 'utf8');
  assert.match(tp, /data-testid="topic-terminal-btn"/u);

  // 5. StewardPage.tsx 严守全部既有功能并接入 TopicText
  const sw = readFileSync(join(CV, 'StewardPage.tsx'), 'utf8');
  assert.match(sw, /data-testid="steward-pending-questions"/u);
  assert.match(sw, /data-testid="steward-answered-reviews"/u);
  assert.match(sw, /data-testid="steward-append"/u);
  assert.match(sw, /<TopicText/u);

  // 6. topic-chip.css 仅用本地 6 主题 CSS 变量，严禁引入上游 --ui-* 未定义 token
  const css = readFileSync(join(CV, 'topic-chip.css'), 'utf8');
  assert.doesNotMatch(css, /var\(--ui-/u, '不得引入上游未定义的 --ui-* token');
  assert.match(css, /var\(--s2\)/u);
  assert.match(css, /var\(--a1\)/u);
  assert.match(css, /@media \(max-width: 767px\)/u);
});
