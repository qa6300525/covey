// 双版本回复切换、桌面/手机默认值、历史飞书灰字尾注清理与样式/交互接线单测
// 跑：npm run test:reply-variant
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import {
  defaultReplyVariant,
  replyVariantFoldKey,
  resolveReplyVariant,
  stripLegacyGreyNote,
} from '../client/src/cv/replyVariant.ts';
import { richBlocks } from '../client/src/cv/richBlocks.ts';
import { normalizeRichForShare } from '../client/src/cv/shareFormat.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CV = path.resolve(HERE, '..', 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

test('1. 历史飞书灰字尾注清理：剥除文末 raw-reply.md 与改写尾注并清掉多余空行', () => {
  const legacyNote = "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>";
  assert.equal(
    stripLegacyGreyNote(`结论：通过率提升到 60.0%。\n\n${legacyNote}`),
    '结论：通过率提升到 60.0%。',
  );
  assert.equal(
    stripLegacyGreyNote(`结论：已修好。\n${legacyNote}\n\n`),
    '结论：已修好。',
  );
  assert.equal(
    stripLegacyGreyNote(`结论：已修好。\r\n\r\n<font color="gray">完整原始技术稿已留底在下方产物 raw-reply\u2060.md。</font>\r\n`),
    '结论：已修好。',
  );
  assert.equal(
    stripLegacyGreyNote(
      "结论如下。\n\n<font color='grey'>上面是改写后的简版，完整原稿到</font>[网页工作台](https://example.com/topics/t1)<font color='grey'>看。</font>",
    ),
    '结论如下。',
  );
  assert.equal(
    stripLegacyGreyNote("结论如下。\n\n<font color='grey'>上面是改写后的简版，完整原稿留在这一轮的产物里。</font>"),
    '结论如下。',
  );
  assert.equal(stripLegacyGreyNote(legacyNote), '');
});

test('2. 历史灰字尾注清理绝不误伤围栏代码块、缩进代码块、行内代码与正文中间内容', () => {
  const fencedClosed = [
    '下面是历史上写入的灰字常量：',
    '```html',
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
    '```',
  ].join('\n');
  assert.equal(stripLegacyGreyNote(fencedClosed), fencedClosed);

  const fencedTilde = [
    '示例代码：',
    '~~~html',
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
    '~~~',
  ].join('\n');
  assert.equal(stripLegacyGreyNote(fencedTilde), fencedTilde);

  const fencedUnclosed = [
    '截断中的代码块：',
    '```html',
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
  ].join('\n');
  assert.equal(stripLegacyGreyNote(fencedUnclosed), fencedUnclosed);

  const codeThenLegacy = [
    '改动示例：',
    '```ts',
    'const NOTE = "<font color=\'grey\'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>";',
    '```',
    '',
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
  ].join('\n');
  assert.equal(
    stripLegacyGreyNote(codeThenLegacy),
    [
      '改动示例：',
      '```ts',
      'const NOTE = "<font color=\'grey\'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>";',
      '```',
    ].join('\n'),
  );

  const indentedCode = "缩进代码：\n\n    <font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>";
  assert.equal(stripLegacyGreyNote(indentedCode), indentedCode);

  const inlineCode = "历史尾注写法是 `<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>`。";
  assert.equal(stripLegacyGreyNote(inlineCode), inlineCode);

  const midParagraph = [
    '先说结论。',
    "<font color='grey'>中间引用了一句说明</font>",
    '后面还有正文。',
  ].join('\n\n');
  assert.equal(stripLegacyGreyNote(midParagraph), midParagraph);

  const redFont = "正文结束。\n\n<font color='red'>告警标记</font>";
  assert.equal(stripLegacyGreyNote(redFont), redFont);

  // 文末与改写尾注无关的正常灰字说明原样保留，不能误删
  const unrelatedGreyTail = "结论：通过率 62%。\n\n<font color='grey'>注：62% 是推算值，没跑全量。</font>";
  assert.equal(stripLegacyGreyNote(unrelatedGreyTail), unrelatedGreyTail);

  // 连续两行灰字：第一行是正常推算说明，第二行是历史改写尾注 -> 只去掉第二行，第一行原样保留
  const stackedGreyTail = [
    '结论：通过率 62%。',
    '',
    "<font color='grey'>注：62% 是推算值，没跑全量。</font>",
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
  ].join('\n');
  assert.equal(
    stripLegacyGreyNote(stackedGreyTail),
    "结论：通过率 62%。\n\n<font color='grey'>注：62% 是推算值，没跑全量。</font>",
  );

  const plainNormal = '普通回复，没有任何标签。\n- 第一条\n- 第二条';
  assert.equal(stripLegacyGreyNote(plainNormal), plainNormal);
});

test('3. 桌面默认完整原稿、手机默认简版，按单条记忆覆盖，无 plain_body 不出切换', () => {
  assert.equal(defaultReplyVariant(true), 'full');
  assert.equal(defaultReplyVariant(false), 'plain');

  const dualTurn = {
    key: 'turn-10',
    seq: 10,
    body: '### 完整技术原稿\n\n详细数据与对照表。',
    plain_body: '**结论：核心指标提升了 4.4 个百分点。**\n\n- 已完成验证。',
  };
  assert.equal(replyVariantFoldKey(dualTurn), 'rv|turn-10');

  const deskDefault = resolveReplyVariant(dualTurn, true, undefined);
  assert.equal(deskDefault.hasDual, true);
  assert.equal(deskDefault.mode, 'full');
  assert.equal(deskDefault.activeBody, dualTurn.body);
  assert.equal(deskDefault.modeLabel, '原稿');
  assert.equal(deskDefault.switchLabel, '看简版');
  assert.equal(deskDefault.copyLabel, '复制原稿');

  const deskToPlain = resolveReplyVariant(dualTurn, true, true);
  assert.equal(deskToPlain.mode, 'plain');
  assert.equal(deskToPlain.activeBody, dualTurn.plain_body);
  assert.equal(deskToPlain.modeLabel, '简版');
  assert.equal(deskToPlain.switchLabel, '看原稿');
  assert.equal(deskToPlain.copyLabel, '复制简版');

  const phoneDefault = resolveReplyVariant(dualTurn, false, undefined);
  assert.equal(phoneDefault.hasDual, true);
  assert.equal(phoneDefault.mode, 'plain');
  assert.equal(phoneDefault.activeBody, dualTurn.plain_body);
  assert.equal(phoneDefault.modeLabel, '简版');
  assert.equal(phoneDefault.switchLabel, '看原稿');
  assert.equal(phoneDefault.copyLabel, '复制简版');

  const phoneToFull = resolveReplyVariant(dualTurn, false, false);
  assert.equal(phoneToFull.mode, 'full');
  assert.equal(phoneToFull.activeBody, dualTurn.body);
  assert.equal(phoneToFull.modeLabel, '原稿');
  assert.equal(phoneToFull.switchLabel, '看简版');
  assert.equal(phoneToFull.copyLabel, '复制原稿');

  // 无 plain_body、空白 plain_body 或与正文完全相同时均不展示切换入口
  for (const single of [
    { body: '普通回复' },
    { body: '普通回复', plain_body: '' },
    { body: '普通回复', plain_body: '   \n  ' },
    { body: '同一段话', plain_body: '同一段话' },
  ]) {
    const r = resolveReplyVariant(single, false, undefined);
    assert.equal(r.hasDual, false);
    assert.equal(r.mode, 'full');
    assert.equal(r.activeBody, single.body);
    assert.equal(r.copyLabel, '复制这条回答');
  }

  // 上线前历史老消息：无 plain_body，但 body 末尾残留灰字尾注
  const legacyTurn = {
    body: "老消息简版结论。\n\n<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
  };
  const legacyRes = resolveReplyVariant(legacyTurn, true, undefined);
  assert.equal(legacyRes.hasDual, false);
  assert.equal(legacyRes.activeBody, '老消息简版结论。');
  assert.doesNotMatch(legacyRes.activeBody, /<font|raw-reply\.md/u);
});

test('4. 富文本块（图解、折叠块、提示框）与分享格式化保持完好且剥除历史尾注', () => {
  const fullWithRich = [
    '> [!NOTE] 结论',
    '> 核心链路已稳定。',
    '',
    '```figure',
    '吞吐对比图',
    '基线 | img:0123456789abcdef | 默认',
    '优化后 | img:fedcba9876543210',
    '```',
    '',
    '<details>',
    '<summary>详细拆账</summary>',
    '共验证 12 项。',
    '</details>',
    '',
    "<font color='grey'>完整原始技术稿已留底在下方产物 raw-reply.md。</font>",
  ].join('\n');

  const cleaned = stripLegacyGreyNote(fullWithRich);
  assert.doesNotMatch(cleaned, /<font|raw-reply\.md/u);
  const kinds = richBlocks(cleaned).map((b) => b.kind);
  assert.deepEqual(kinds, ['callout', 'figure', 'details']);

  const shared = normalizeRichForShare(fullWithRich);
  assert.doesNotMatch(shared.markdown, /<font|raw-reply\.md/u);
  assert.equal(shared.figureImages.length, 1);
  assert.equal(shared.figureImages[0].id, '0123456789abcdef');
});

test('5. 样式分层、零裸色值、手机 44px 热区与滚动防跳接线守卫', () => {
  const cssSrc = readCv('reply-variant.css');
  const root = postcss.parse(cssSrc);
  const unlayered = [];
  const rawHex = [];
  let desktopHeight = '';
  let mobileMinH = '';
  let mobileMinW = '';

  root.walkRules((rule) => {
    let hasLayer = false;
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer') hasLayer = true;
    }
    if (!hasLayer) unlayered.push(rule.selector);
    rule.walkDecls((d) => {
      if (/#[0-9a-fA-F]{3,8}\b/u.test(d.value)) rawHex.push(`${rule.selector}: ${d.prop}=${d.value}`);
      if (rule.selector === '.cv .rv-toggle' && d.prop === 'height') desktopHeight = d.value;
      if (rule.selector === '.cv.m .rv-toggle' && d.prop === 'min-height') mobileMinH = d.value;
      if (rule.selector === '.cv.m .rv-toggle' && d.prop === 'min-width') mobileMinW = d.value;
    });
  });

  assert.deepEqual(unlayered, [], 'reply-variant.css 所有规则必须写入 @layer');
  assert.deepEqual(rawHex, [], 'reply-variant.css 不得写裸十六进制色值');
  assert.equal(desktopHeight, '24px', '桌面切换按钮高度应为 24px');
  assert.equal(mobileMinH, 'var(--hit)', '手机切换按钮最小高度应为 var(--hit)（44px）');
  assert.equal(mobileMinW, 'var(--hit)', '手机切换按钮最小宽度应为 var(--hit)（44px）');

  const compSrc = readCv('ReplyVariant.tsx');
  assert.match(compSrc, /covey:feed-unfollow/u, '切换时须通知对话区取消自动滚底，避免页面跳动');
  assert.match(compSrc, /useLayoutEffect/u, '切换后须在同帧补偿滚动位移');
  assert.match(compSrc, /className="rv-toggle short"/u, '切换按钮须带 short 短标签类防折行');
  assert.doesNotMatch(compSrc, /aria-pressed/u, '动作文案会切换的按钮不加多余的 aria-pressed');

  const turnSrc = readCv('chatTurn.tsx');
  assert.match(turnSrc, /useReplyVariant\(turn,\s*desktop\)/u);
  assert.match(turnSrc, /answerBrief\(variant\.activeBody\)/u);
  assert.match(turnSrc, /copy=\{variant\.copySpec\}/u, '尾栏复制按钮须复制当前正在看的版本');

  const actSrc = readCv('ActRow.tsx');
  assert.match(actSrc, /useReplyVariant\(t,\s*desktop\)/u);
  assert.match(actSrc, /copy=\{variant\.copySpec\}/u);

  const routeSrc = readCv('useConvRoute.tsx');
  assert.match(routeSrc, /resolveReplyVariant\(/u, '引用须跟随该条消息当前正在看的版本');
  assert.match(routeSrc, /fold\.get\(replyVariantFoldKey\(/u, '引用应直接读 Conversation 传入的 fold 记忆域，不再各拼页键');
});
