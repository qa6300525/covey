// 大厅里管家、负责人的长回答先收起一部分（docs/ui.md U30：1200 字以内整段给，更长的留结论和第一节要点）的纯函数。跑：npm run test:brief-answer
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { BRIEF_MIN, aboutChars, answerBrief, blocksOf, routeBreaks } from '../client/src/cv/answerBrief.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

const long = (n) => '依据'.repeat(n);

test('不长的回答不收', () => {
  assert.equal(answerBrief('放到 T1063「调整网页工作台对话区Logo大小」里做。'), null);
  assert.equal(answerBrief(''), null);
  assert.equal(answerBrief(null), null);
  assert.equal(answerBrief('x'.repeat(BRIEF_MIN)), null);
});

test('1200 字以内整段给（专项里五六百字的回答不再收成一段）', () => {
  assert.equal(BRIEF_MIN, 1200);
  assert.equal(answerBrief(`**结论一句。**\n\n${long(250)}\n\n${long(250)}`), null);
});

test('长回答留结论和第一节的要点，写全文字数和收起的字数', () => {
  const body = `**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**\n\n${long(60)}\n\n${long(60)}\n\n${long(300)}\n\n${long(300)}`;
  const b = answerBrief(body);
  assert.ok(b);
  assert.equal(b.head, `**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**\n\n${long(60)}\n\n${long(60)}`);
  assert.equal(b.total, body.length);
  assert.equal(b.rest, body.length - b.head.length);
});

test('下一节的小标题来了就停，不以光秃秃的小标题收尾', () => {
  const body = `结论：两处都修好了，已经上线。\n\n### 一、改了什么\n\n${long(50)}\n\n### 二、怎么验的\n\n${long(700)}`;
  assert.equal(answerBrief(body).head, `结论：两处都修好了，已经上线。\n\n### 一、改了什么\n\n${long(50)}`);
  const bare = `结论一句，比十六个字长一点点，后面是细节。\n\n${long(170)}\n\n### 细节\n\n${long(700)}`;
  assert.ok(!answerBrief(bare).head.endsWith('### 细节'));
});

test('不在列表中间断开：放得下整个带上，放不下整个退回去', () => {
  const items = (n, w) => Array.from({ length: n }, (_, i) => `${i + 1}. ${long(w)}`).join('\n\n');
  const short = `结论一句，比十六个字长一点点。\n\n${items(4, 30)}\n\n${long(700)}`;
  assert.equal(answerBrief(short).head, `结论一句，比十六个字长一点点。\n\n${items(4, 30)}`);
  const big = `结论一句，比十六个字长一点点。\n\n${long(120)}\n\n${items(6, 40)}\n\n${long(700)}`;
  assert.equal(answerBrief(big).head, `结论一句，比十六个字长一点点。\n\n${long(120)}`);
});

test('按钮上的约数', () => {
  assert.equal(aboutChars(86), 86);
  assert.equal(aboutChars(864), 860);
  assert.equal(aboutChars(1864), 1900);
});

test('第一段是标题或以冒号结尾的空开场时，带上下一段', () => {
  const heading = `### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。\n\n${long(700)}`;
  assert.equal(answerBrief(heading).head, '### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。');
  const opener = `收到，两项均已按你的批复直接双线开工：\n\n1. **T1061** 隔离实测\n2. **T1062** 离线回放\n\n${long(700)}`;
  assert.ok(answerBrief(opener).head.startsWith('收到，两项均已按你的批复直接双线开工：\n\n1. **T1061**'));
});

test('开头几行派活去向整块留着', () => {
  const body = `→ T1068 开工：上线妙搭三层看板，出结果直接发到这里\n→ T1042 接着做：WLBY 降准入 56→44，出结果直接发到这里\n\n${long(700)}`;
  assert.equal(answerBrief(body).head.split('\n').length, 2);
});

test('代码块里的空行不切段；开头就是代码块的不收', () => {
  assert.deepEqual(blocksOf('a\n\n```\nx\n\ny\n```\n\nb'), ['a', '```\nx\n\ny\n```', 'b']);
  assert.equal(answerBrief('```\n' + long(700) + '\n```\n\n结尾'), null);
  assert.equal(answerBrief('```ts\nconst x = 1;\n```\n\n' + long(700)), null);
});

test('收了也省不了多少（开头占全文七成以上）就不收', () => {
  assert.equal(answerBrief(`${long(650)}\n\n短尾巴`), null);
});

test('连着的几行去向各占一行（补硬换行），别的单个换行不动', () => {
  assert.equal(routeBreaks('→ T7 接着做：甲\n→ T9 开工：乙'), '→ T7 接着做：甲  \n→ T9 开工：乙');
  assert.equal(routeBreaks('结论一句\n接着一句'), '结论一句\n接着一句');
  assert.equal(routeBreaks('结论\n\n→ T7 开工：甲'), '结论\n\n→ T7 开工：甲');
});

test('自醒汇报与正常回答统一放宽到 1200 字：三四百字汇报全量展示，超过 1200 字走底部渐隐与无框文字展开', () => {
  const medium = `**第一段自醒汇报结论，本轮巡检与状态同步已经完成。**\n\n${long(100)}\n\n${long(100)}`;
  assert.ok(medium.length > 350 && medium.length < BRIEF_MIN);
  assert.equal(answerBrief(medium), null, '三四百字自醒汇报不再折叠');

  const huge = `**超长自醒汇报结论，各子话题已完成全部回归与产物核验。**\n\n${long(350)}\n\n${long(350)}`;
  assert.ok(huge.length > BRIEF_MIN);
  const hb = answerBrief(huge);
  assert.ok(hb, '超过 1200 字长汇报才折叠');
  assert.equal(hb.head, '**超长自醒汇报结论，各子话题已完成全部回归与产物核验。**');

  const turnSrc = readFileSync(join(CV, 'chatTurn.tsx'), 'utf8');
  assert.doesNotMatch(turnSrc, /answerBriefAuto/u, '不再按 280 字单独折叠自醒汇报');
  assert.match(turnSrc, /className="brief-clip"/u);
  assert.match(turnSrc, /className="brief-fade"/u);

  const css = readFileSync(join(CV, 'conversation-c.css'), 'utf8');
  assert.match(css, /\.cv \.conv \.brief-fade\s*\{[^}]*linear-gradient/u);
  assert.match(css, /\.cv \.conv \.brief-more\s*\{[^}]*border:\s*0;[^}]*background:\s*transparent;/u);
});

test('超过 1200 字的紧排无空行列表与单块多行文本可按条目/换行边界折叠，不再整块折不动', () => {
  const tightList = [
    '调度记录：',
    ...Array.from({ length: 24 }, (_, i) => `- 第 ${i + 1} 项：${long(30)}`),
  ].join('\n');
  assert.ok(tightList.length > BRIEF_MIN);
  const b = answerBrief(tightList);
  assert.ok(b, '紧排无空行长列表应能折叠');
  assert.ok(b.head.startsWith('调度记录：\n- 第 1 项：'));
  assert.ok(b.rest > 0 && b.head.length < tightList.length);

  const singleBlock = Array.from({ length: 20 }, (_, i) => `第 ${i + 1} 行进展：${long(32)}。`).join('\n');
  assert.ok(singleBlock.length > BRIEF_MIN);
  const sb = answerBrief(singleBlock);
  assert.ok(sb, '单块多行长文应按行边界折叠');
  assert.ok(sb.head.startsWith('第 1 行进展：'));
  assert.ok(sb.rest > 0 && sb.head.length < singleBlock.length);
});

const fenceLines = (s) => s.split('\n').filter((l) => /^(?:`{3,}|~{3,})/u.test(l.trim())).length;

test('代码围栏边界：紧排代码块含列表/diff 行、单块代码块、缩进代码块与波浪线围栏均不截在围栏中间', () => {
  // 1. 紧排块里代码围栏内含“- ”行
  const tightFenceList = [
    '回归跑完了，结果贴在下面，失败的两条我已经开话题去修：',
    '```text',
    ...Array.from({ length: 45 }, (_, i) => `- test_case_${i} ............ ok ${long(6)}`),
    '```',
    '后续：等 T12 交回后再整体复跑一次。',
  ].join('\n');
  assert.ok(tightFenceList.length > BRIEF_MIN);
  const b1 = answerBrief(tightFenceList);
  if (b1) assert.equal(fenceLines(b1.head) % 2, 0, `头部围栏不成对：${b1.head}`);

  // 2. 单块无空行文本里含代码围栏且无列表行：露出结论行，不截进 yaml 围栏
  const singleFence = [
    '结论：配置已改好，下面是生效的片段，一起看看有没有问题吧。',
    '```yaml',
    ...Array.from({ length: 50 }, (_, i) => `key_${i}: value_${i}_${'x'.repeat(20)}`),
    '```',
    '以上。',
  ].join('\n');
  assert.ok(singleFence.length > BRIEF_MIN);
  const b2 = answerBrief(singleFence);
  assert.ok(b2, '单块带代码围栏的长汇报应能在围栏前收起');
  assert.equal(fenceLines(b2.head) % 2, 0, `单块代码围栏不成对：${b2.head}`);
  assert.equal(b2.head, '结论：配置已改好，下面是生效的片段，一起看看有没有问题吧。');

  // 3. 长回答（>1200 字）紧排代码块含“- ”行
  const longTight = [
    '结论：回归里两条失败，原因都在缓存层，细节如下：',
    '```text',
    ...Array.from({ length: 60 }, (_, i) => `- case_${i} ${'.'.repeat(10)} ${i % 7 ? 'ok' : 'FAIL'} ${long(4)}`),
    '```',
    '下一步：先修缓存再复跑。',
  ].join('\n');
  const b3 = answerBrief(longTight);
  if (b3) assert.equal(fenceLines(b3.head) % 2, 0, `长回答围栏不成对：${b3.head}`);

  // 4. 列表项内缩进代码块含“- ”行
  const indentedFence = [
    '结论：两步就能复现，详见下面的步骤，一起确认。',
    '',
    '1. 先跑脚本',
    '   ```bash',
    '   - not a list, just output',
    '   - another output line',
    '   ```',
    '2. 再看日志',
    ...Array.from({ length: 30 }, (_, i) => `${i + 3}. 第 ${i + 3} 步 ${long(18)}`),
  ].join('\n');
  assert.ok(indentedFence.length > BRIEF_MIN);
  const b4 = answerBrief(indentedFence);
  if (b4) assert.equal(fenceLines(b4.head) % 2, 0, `缩进代码块围栏不成对：${b4.head}`);

  // 5. 真实形态：>1200 字回答，第二段“改动如下：”紧跟 diff 围栏（无空行），diff 行以 -/+ 开头
  const diff = Array.from({ length: 30 }, (_, i) => (i % 2 ? `+ const v${i} = next(${i}); // ${long(3)}` : `- const v${i} = prev(${i}); // ${long(3)}`));
  const realDiff = [
    '**结论：缓存层的两处竞态都修好了，已合入并上线。**',
    '',
    `改动如下：\n\`\`\`diff\n${diff.join('\n')}\n\`\`\``,
    '',
    long(400),
  ].join('\n');
  const b5 = answerBrief(realDiff);
  assert.ok(b5, '超长回答带紧贴 diff 块应只露首段结论');
  assert.equal(fenceLines(b5.head) % 2, 0, `diff 围栏不成对：${b5.head}`);
  assert.equal(b5.head, '**结论：缓存层的两处竞态都修好了，已合入并上线。**');

  // 6. 波浪线 ~~~ 代码围栏与畸形未闭合围栏兜底：绝不产出奇数个围栏
  const tildeFence = [
    '结论：波浪线围栏测试已完成，详细日志收起在下面。',
    '~~~diff',
    ...Array.from({ length: 50 }, (_, i) => `- old_line_${i} ${long(10)}`),
    '~~~',
    '完成。',
  ].join('\n');
  assert.ok(tildeFence.length > BRIEF_MIN);
  const b6 = answerBrief(tildeFence);
  assert.ok(b6);
  assert.equal(fenceLines(b6.head) % 2, 0);

  const unclosedFence = [
    '结论：下方是流式中断未闭合的日志片段。',
    '',
    '```log',
    ...Array.from({ length: 40 }, (_, i) => `line ${i} ${long(10)}`),
  ].join('\n');
  const b7 = answerBrief(unclosedFence);
  if (b7) assert.equal(fenceLines(b7.head) % 2, 0);
});
