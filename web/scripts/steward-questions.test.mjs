// 幕僚长问题卡接管闭环 + T324 P1-2/P2-2 单测。跑：npm run test:steward-questions
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as SQ from '../client/src/cv/stewardQuestions.ts';
import { stewardText } from '../client/src/cv/collab.ts';
import { OP_NAME } from '../client/src/cv/opWords.ts';
import { OUTBOX_KINDS } from '../shared/api.interface.ts';
import { stewardAppendShape } from '../server/modules/workbench/workbench.v4.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const CV = join(ROOT, 'web', 'client', 'src', 'cv');

test('幕僚长称呼回退链、现场链接与来源标签', () => {
  const swTopic = { id: 'sw1', name: '旧名', project_key: 'p1', project_name: '迁移账单', lead: false, risk: '' };
  const swLead = { id: 'sw1', name: '子房', project_key: 'p1', project_name: '迁移账单', lead: true, risk: '部署' };
  assert.equal(SQ.stewardRole({ steward: swTopic }, { steward_name: '长史' }), '长史');
  assert.equal(SQ.stewardRole({ steward: swTopic }, {}), '旧名');
  assert.equal(SQ.stewardRole({ steward: { ...swTopic, name: '' } }, {}), '幕僚长');

  assert.equal(SQ.stewardSceneHref('t1', swTopic), '/topics/t1');
  assert.equal(SQ.stewardSceneHref('lead-p1', swLead), '/projects/p1');
  assert.equal(SQ.stewardPath('sw1'), '/steward?id=sw1');

  const topics = [{ key: 't1', number: 42, title: '重构接口' }];
  assert.equal(SQ.stewardSourceLabel('t1', swTopic, topics), '迁移账单 · T42');
  assert.equal(SQ.stewardSourceLabel('t_missing', swTopic, topics), '迁移账单 · 成员话题');
  assert.equal(SQ.stewardSourceLabel('lead-p1', swLead, topics), '迁移账单 · 负责人');
});

test('stewardTakenKeys 与 stewardPendingQuestions 仅收 open 的幕僚长接管题并按时间排序', () => {
  const sw1 = { id: 'sw1', name: '子房', project_key: 'p1', project_name: '专项甲', lead: false, risk: '' };
  const sw2 = { id: 'sw2', name: '子房', project_key: 'p2', project_name: '专项乙', lead: true, risk: '删除' };
  const questions = [
    { token: 'q2', topic_key: 't2', state: 'open', steward: sw1, asked_at: 200 },
    { token: 'q1', topic_key: 't1', state: 'open', steward: sw1, asked_at: 100 },
    { token: 'q3', topic_key: 't3', state: 'answered', steward: sw1, asked_at: 50 },
    { token: 'q4', topic_key: 'lead-p2', state: 'open', steward: sw2, asked_at: 150 },
    { token: 'q5', topic_key: 't5', state: 'open', asked_at: 80 },
  ];
  const taken = SQ.stewardTakenKeys(questions);
  assert.deepEqual([...taken].sort(), ['lead-p2', 't1', 't2']);
  assert.deepEqual(SQ.stewardPendingQuestions({ questions }).map((q) => q.token), ['q1', 'q4', 'q2']);
  assert.deepEqual(SQ.stewardPendingQuestions({ questions }, 'sw1').map((q) => q.token), ['q1', 'q2']);
});

test('P1-2 预置进度短语过滤、最多两条限制，并与后端 steward.py 白名单逐条一致', () => {
  assert.equal(SQ.formatStewardNotes([]), '');
  assert.equal(SQ.formatStewardNotes(['正常推进', '正常推进', '本周内收口', '盯紧进度']), '正常推进、本周内收口');
  assert.equal(SQ.formatStewardNotes(['不在白名单的自由文本', '稳步推进']), '稳步推进');
  assert.equal(stewardText(SQ.formatStewardNotes([])), '幕僚长跟进');
  assert.equal(stewardText(SQ.formatStewardNotes(['正常推进', '本周内收口'])), '正常推进、本周内收口');

  // 交叉校验：前端每条预置短语必须落在 covey/app/steward.py ROOM_PROGRESS 词表内
  const py = readFileSync(join(ROOT, 'covey', 'app', 'steward.py'), 'utf8');
  const m = py.match(/ROOM_PROGRESS\s*=\s*\(([\s\S]*?)\)\nROOM_NOTE/u);
  assert.ok(m, '未找到 ROOM_PROGRESS 定义');
  const raw = [...m[1].matchAll(/r"([^"]+)"/gu)].map((x) => x[1]).join('');
  const progressRe = new RegExp(`^${raw}$`, 'u');
  const pairRe = new RegExp(`^${raw}(?:、${raw})?$`, 'u');
  for (const preset of SQ.STEWARD_NOTE_PRESETS) {
    assert.match(preset, progressRe, `预置短语 ${preset} 未匹配后端 ROOM_PROGRESS`);
  }
  const pair = SQ.formatStewardNotes([SQ.STEWARD_NOTE_PRESETS[0], SQ.STEWARD_NOTE_PRESETS[3]]);
  assert.match(pair, pairRe);
});

test('源码契约：/steward 待拍板与代答留痕、预置短语芯片、看板与侧栏防双计及 P2-2 停住直链', () => {
  const stewardPage = readFileSync(join(CV, 'StewardPage.tsx'), 'utf8');
  assert.match(stewardPage, /data-testid="steward-pending-questions"/u);
  assert.match(stewardPage, /data-testid="steward-answered-reviews"/u);
  assert.match(stewardPage, /data-testid="steward-note-presets"/u);
  assert.doesNotMatch(stewardPage, /<input[^>]+type="text"[^>]+placeholder="例如：正常推进/u, 'P1-2 不得再保留自由文本交办框');

  const question = readFileSync(join(CV, 'Question.tsx'), 'utf8');
  assert.match(question, /data-testid="steward-question-meta"/u);
  assert.match(question, /data-testid="steward-scene-link"/u);

  const board = readFileSync(join(CV, 'Board.tsx'), 'utf8');
  assert.match(board, /isSteward \? stewardPath\(p\.key\)/u);
  assert.match(board, /stewardTakenKeys\(snap\.questions\)/u);

  for (const f of ['Shell.tsx', 'ProjectsPage.tsx', 'ProjectPage.tsx']) {
    const src = readFileSync(join(CV, f), 'utf8');
    assert.match(src, /stewardTakenKeys\(/u, `${f} 必须扣除已被幕僚长接管的题防止原专项双计`);
  }

  // P1-1: StewardQuestionCard 必须订阅原话题 outbox，并走 aside 慢档避免绕过 SSE 降频
  assert.match(stewardPage, /useTurns\(question\.topic_key,\s*'aside'\)/u, 'P1-1 StewardQuestionCard 必须以 aside 档订阅原话题 outbox');
  assert.match(stewardPage, /useQuestionForm\(question\.topic_key,\s*question,\s*data\?\.outbox\s*\?\?\s*\[\],\s*false\)/u);

  // P1-2: 大厅时间线新升级卡必须从实时 snap.questions 查找元数据，不得依赖不含 questions 的 names 缓存
  const conv = readFileSync(join(CV, 'Conversation.tsx'), 'utf8');
  assert.match(conv, /const matchedQ = \(snap \?\? names\)\?\.questions\.find\(/u, 'P1-2 matchedQ 必须读实时 snap.questions');
  assert.match(conv, /<QuestionRow[^>]+question=\{matchedQ\}\s+snap=\{snap \?\? names\}/u);

  // T362: 单专项新建与已有幕僚长追加入口（含 settings.ops 门控与 opWords 映射）
  assert.match(stewardPage, /data-testid="steward-append"/u);
  assert.match(stewardPage, /canDo\(settingsOps,\s*'steward_append'\)/u, 'P1-1 AppendAssignment 必须受 settings.ops 门控');
  assert.doesNotMatch(stewardPage, /picked\.length < 2/u, '不得再残留至少 2 个专项的前端拦截');
  assert.match(stewardPage, /选 1 至 \{MAX_PROJECTS\} 个专项/u);
  assert.equal(OP_NAME.steward_append, '追加跟进专项');
});

test('T362：steward_append 注册在 OUTBOX_KINDS 且长度 <= 16，服务端入参校验覆盖单专项/多专项与非法输入', () => {
  assert.ok(OUTBOX_KINDS.includes('steward_append'));
  assert.ok('steward_append'.length <= 16);
  assert.deepEqual(stewardAppendShape({ targets: ['p1'] }, '', 'sw1'), { targets: ['p1'] });
  assert.deepEqual(stewardAppendShape({ targets: ['p1', 'p2'], note: '正常推进' }, '', 'sw1'), { targets: ['p1', 'p2'], note: '正常推进' });
  assert.ok('error' in stewardAppendShape({ targets: ['p1'] }, 't1', 'sw1'));
  assert.ok('error' in stewardAppendShape({ targets: ['p1'] }, '', ''));
  assert.ok('error' in stewardAppendShape({ targets: [] }, '', 'sw1'));
  assert.ok('error' in stewardAppendShape({ targets: ['p1', 'p1'] }, '', 'sw1'));
  assert.ok('error' in stewardAppendShape({ targets: ['p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8'] }, '', 'sw1'));
  assert.ok('error' in stewardAppendShape({ targets: ['p1'], extra: 1 }, '', 'sw1'));
  assert.ok('error' in stewardAppendShape({ targets: ['p1'], note: 'a'.repeat(121) }, '', 'sw1'));
});
