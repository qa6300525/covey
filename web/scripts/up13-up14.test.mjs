// W50 ranking v3 · Batch 6（纯前端）：UP-13 手机端长回复折叠 + UP-14 问题卡等待时长。跑：npm run test:up13-up14
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as RF from '../client/src/cv/replyFold.ts';
import * as QW from '../client/src/cv/questionWait.ts';
import { opWords } from '../client/src/cv/opWords.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('UP-13：桌面端永不折叠，手机端短回复/进行中/隐藏正文/跳转高亮不折叠', () => {
  const longText = '正文'.repeat(400);
  const manyLines = Array.from({ length: 24 }, (_, i) => `- 第 ${i + 1} 项`).join('\n');

  assert.equal(RF.shouldFoldMobileReply(longText, { desktop: true }), false);
  assert.equal(RF.shouldFoldMobileReply(manyLines, { desktop: true }), false);

  assert.equal(RF.shouldFoldMobileReply('', { desktop: false }), false);
  assert.equal(RF.shouldFoldMobileReply('一句短结论', { desktop: false }), false);
  assert.equal(RF.shouldFoldMobileReply(longText, { desktop: false, live: true }), false);
  assert.equal(RF.shouldFoldMobileReply(longText, { desktop: false, hideBody: true }), false);
  assert.equal(RF.shouldFoldMobileReply(longText, { desktop: false, highlighted: true }), false);
});

test('UP-13：手机端超字数或超行数长回复默认折叠，且展开/收起文案清晰', () => {
  const longChars = '长段落测试内容。'.repeat(90); // 720 字
  assert.equal(RF.shouldFoldMobileReply(longChars, { desktop: false }), true);
  const charStats = RF.replyStats(longChars);
  assert.ok(charStats.chars >= RF.MOBILE_FOLD_MIN_CHARS);
  assert.equal(RF.replyFoldButtonText(false, charStats), `展开完整原稿（约 ${charStats.chars.toLocaleString('en-US')} 字）`);
  assert.equal(RF.replyFoldButtonText(true, charStats), '收起长回复');

  // T292 Markdown 表格含 <br> 与行内 code，总字数不足 600 但超过 16 行，仍按行数折叠
  const tableRows = [
    '| 项目 | 结论 | 备注 |',
    '| --- | --- | --- |',
    ...Array.from({ length: 16 }, (_, i) => `| R${i + 1} | \`ok\`<br>第${i + 1}行 | 保留原样 |`),
  ].join('\n');
  const tableStats = RF.replyStats(tableRows);
  assert.ok(tableStats.chars < RF.MOBILE_FOLD_MIN_CHARS);
  assert.ok(tableStats.lines >= RF.MOBILE_FOLD_MIN_LINES);
  assert.equal(RF.shouldFoldMobileReply(tableRows, { desktop: false }), true);
  assert.equal(RF.replyFoldButtonText(false, tableStats), `展开完整原稿（${tableStats.lines} 行）`);
});

test('UP-13：chatTurn.tsx 无损传入 turn.body，不截断原文（保住 T292 表格与代码块），跳转高亮自动展开', () => {
  const src = readCv('chatTurn.tsx');
  assert.match(src, /\buseIsDesktop\(/u);
  assert.match(src, /\bshouldFoldMobileReply\(turn\.body,\s*\{\s*desktop,\s*live,\s*hideBody\s*\}\)/u);
  assert.match(src, /const foldedBody: boolean = foldableBody && !bodyExpanded && !hl;/u);
  assert.match(src, /data-testid="mobile-reply-fold"/u);
  assert.match(src, /data-testid="mobile-reply-fold-toggle"/u);
  assert.match(src, /<Md body=\{turn\.body\} dim=\{false\} \/>/u);
  // 严禁把 turn.body slice 截断传给 Md
  assert.doesNotMatch(src, /<Md body=\{turn\.body\.slice/u);
});

test('UP-14：formatQuestionPending 覆盖秒/分/小时/天与缺省或时钟回拨边界', () => {
  const now = 1_800_000_000;
  assert.equal(QW.formatQuestionPending(null, now), '');
  assert.equal(QW.formatQuestionPending(undefined, now), '');
  assert.equal(QW.formatQuestionPending(0, now), '');
  assert.equal(QW.formatQuestionPending(Number.NaN, now), '');
  assert.equal(QW.formatQuestionPending(now + 120, now), '已等不到 1 分钟');
  assert.equal(QW.formatQuestionPending(now - 45, now), '已等不到 1 分钟');
  assert.equal(QW.formatQuestionPending(now - 5 * 60, now), '已等 5 分钟');
  assert.equal(QW.formatQuestionPending(now - 2 * 3600, now), '已等 2 小时');
  assert.equal(QW.formatQuestionPending(now - (2 * 3600 + 15 * 60), now), '已等 2 小时 15 分');
  assert.equal(QW.formatQuestionPending(now - 2 * 86400, now), '已等 2 天');
  assert.equal(QW.formatQuestionPending(now - (86400 + 3 * 3600), now), '已等 1 天 3 小时');
});

test('UP-14：formatAnswerWaitLine 在 3 秒内保持原话，超过 3 秒逐秒附等待时长', () => {
  const base = opWords('waiting');
  assert.equal(QW.formatAnswerWaitLine(-5), base);
  assert.equal(QW.formatAnswerWaitLine(0), base);
  assert.equal(QW.formatAnswerWaitLine(3), base);
  assert.equal(QW.formatAnswerWaitLine(4), `${base}（已等 4 秒）`);
  assert.equal(QW.formatAnswerWaitLine(59), `${base}（已等 59 秒）`);
  assert.equal(QW.formatAnswerWaitLine(60), `${base}（已等 1 分钟）`);
  assert.equal(QW.formatAnswerWaitLine(125), `${base}（已等 2 分 5 秒）`);
});

test('UP-14：Question.tsx 接入题面已等时长与提交中逐秒计时，且仅在 phase=sent 时挂载秒表', () => {
  const src = readCv('Question.tsx');
  assert.match(src, /const QuestionWaitBadge:/u);
  assert.match(src, /useTick\(30000\)/u);
  assert.match(src, /data-testid="question-wait-duration"/u);
  assert.match(src, /const WaitingPhaseLine:/u);
  assert.match(src, /useTick\(1000\)/u);
  assert.match(src, /data-testid="question-phase-waiting"/u);
  assert.match(src, /if \(form\.phase === 'sent'\) return <WaitingPhaseLine sentAt=\{form\.sentAt\} \/>;/u);
});
