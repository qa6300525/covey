// 分享对话的选轮次和分享成品的样子（docs/ui.md U56）：
// - 左栏每轮一行的摘要不露 Markdown 记号、跳过“调度记录：”这类短标签，按日期加时段分组；点一下、Shift 连选、从这开始 / 到这结束；
//   顶上的“第 105–114 轮 · 时间段 · 几轮 · 你问了几次 · 约多少字”和快捷范围；
// - 长图画满时说清楚画到第几轮、哪几轮会被截掉（渲染器报画到了哪一条）；
// - 长图和网页分享页对齐网页对话区样式统一：柔和淡蓝微尖角提问气泡（带细蓝边与蓝竖线引用，不写“我 · 时间”）、
//   暖石圆角回答头横条与 6px 圆角彩色 T 号徽标、正文加粗/斜体与浅底蓝字行内代码胶囊、列表悬挂缩进与轻纸卡外底托；
// - 飞书文档和长图、网页走同一套脱敏。
// 跑：npm run test:share-pick
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  askOf,
  charsLabel,
  cutNotice,
  firstSentence,
  groupByPart,
  pickSummary,
  plainText,
  quickRanges,
  roundDigest,
  roundsLabel,
  roundsToShareTurns,
  segmentsOf,
  selectFrom,
  selectSpan,
  shareDocMarkdown,
  shareSubtitle,
  shareTurnsOf,
  spanLabel,
  toggleKey,
} from '../client/src/cv/shareFormat.ts';
import { applyShareRedaction, extractShareBlocks } from '../client/src/cv/shareRedact.ts';
import { renderLongImageWithLayout } from '../client/src/cv/longImage.ts';
import { normalizeShareInput, ownerShareText, renderShareDocument } from '../shared/shareHtml.ts';

/** 本机时区的某一刻（秒）：分组按本地时段算，测试不依赖机器时区 */
const at = (day, h, m = 0) => Math.floor(new Date(2026, 11, day, h, m).getTime() / 1000);
const turn = (key, body, extra = {}) => ({ key, seq: 1, role: 'agent', status: 'done', body, ...extra });
const round = (i, { ask = '', answer = '回答。', when = at(8, 19, i), speaker, auto = false } = {}) => ({
  key: `r${i}`,
  seq: i,
  who: speaker?.name ?? 'Covey',
  owner: ask ? [turn(`o${i}`, ask, { role: 'owner', started_at: when - 60 })] : [],
  agent: turn(`a${i}`, answer, { ended_at: when, started_at: when - 30, ...(auto ? { auto: true } : {}) }),
  ...(speaker ? { speaker } : {}),
});

test('摘要：去掉粗体、反引号、标题井号、列表符号，链接只留文字', () => {
  assert.equal(plainText('## 结论\n- **已合入** `main`，见 [提交记录](https://example.com/c/1)'), '结论 已合入 main，见 提交记录');
  assert.equal(plainText('> 引用 T12：\n> 原话'), '引用 T12： 原话');
  assert.equal(plainText('| 指标 | 结果 |\n| --- | --- |\n| 通过 | 12 |'), '指标 结果 通过 12');
  assert.equal(plainText('**粗** ~~删~~ *斜*'), '粗 删 斜');
});

test('回答第一句：跳过开头单独一行的“调度记录：”，到第一个句号为止', () => {
  assert.equal(firstSentence('调度记录：\n- 已核对 T1587 三份报告。检查表 c1 满足'), '已核对 T1587 三份报告。');
  assert.equal(firstSentence('**整体推进顺利**：前期插件底座都已上线，第二句不要'), '整体推进顺利：前期插件底座都已上线，第二句不要');
  assert.equal(firstSentence('看 v1.2 版本的说明。后面'), '看 v1.2 版本的说明。');
  assert.ok(firstSentence('长'.repeat(400)).endsWith('…'), '太长截断要补省略号');
});

test('你问的那句：引用的几行不算，只留你自己说的', () => {
  assert.equal(askOf('> 引用 负责人：\n> 前面的结论\n\n那现在的 **claude** 请求会受影响吗'), '那现在的 claude 请求会受影响吗');
});

test('每轮一行：有提问写你和答，负责人自己醒来的轮标出来', () => {
  const asked = roundDigest(round(1, { ask: '现在进度如何', answer: '调度记录：\n整体推进顺利。后面' }));
  assert.deepEqual([asked.ask, asked.answer, asked.auto], ['现在进度如何', '整体推进顺利。', false]);
  const woke = roundDigest(round(2, { answer: '已核对 T1674 产物。', auto: true }));
  assert.deepEqual([woke.ask, woke.answer, woke.auto], ['', '已核对 T1674 产物。', true]);
  // 你说的话按看得到的字（display）算，不带桥接器加的提及信息
  const shown = round(3, { ask: '原始正文 [提及信息] xxx' });
  shown.owner[0].display = '只要这句';
  assert.equal(roundDigest(shown).ask, '只要这句');
});

test('按日期加时段分组：凌晨、上午、下午、晚上，组头写这组几轮', () => {
  const rows = [at(8, 5), at(8, 9), at(8, 14), at(8, 19), at(8, 23), at(9, 0, 8)].map((t) => ({ at: t }));
  const groups = groupByPart(rows);
  assert.deepEqual(groups.map((g) => [g.label, g.rows.length]), [
    ['12-08 凌晨 · 6:00 前', 1],
    ['12-08 上午 · 6:00–12:00', 1],
    ['12-08 下午 · 12:00–18:00', 1],
    ['12-08 晚上 · 18:00 以后', 2],
    ['12-09 凌晨 · 6:00 前', 1],
  ]);
  assert.equal(groupByPart([{ at: null }])[0].label, '时间不详');
});

test('勾选：点一下勾一轮（最后一轮不让取消）、Shift 连成一段、从这开始 / 到这结束', () => {
  const order = ['a', 'b', 'c', 'd', 'e', 'f'];
  assert.deepEqual(toggleKey(['b'], 'b'), ['b'], '至少留一轮');
  assert.deepEqual(toggleKey(['b'], 'd'), ['b', 'd']);
  assert.deepEqual(toggleKey(['b', 'd'], 'b'), ['d']);
  assert.deepEqual(selectSpan(order, ['a'], 'b', 'e'), ['a', 'b', 'c', 'd', 'e'], 'Shift 连选把中间整段勾上，原来勾的留着');
  assert.deepEqual(selectSpan(order, [], 'e', 'c'), ['c', 'd', 'e'], '往回 Shift 也行');
  assert.deepEqual(selectFrom(order, ['c', 'e'], 'b', 'start'), ['b', 'c', 'd', 'e'], '从这开始：到已选的最末一轮');
  assert.deepEqual(selectFrom(order, ['c', 'e'], 'f', 'end'), ['c', 'd', 'e', 'f'], '到这结束：从已选的最前一轮');
  assert.deepEqual(selectFrom(order, ['e'], 'f', 'start'), ['f'], '起点在已选后面就只有它自己');
  assert.deepEqual(segmentsOf(order, ['a', 'b', 'd', 'f']), [{ from: 0, to: 1 }, { from: 3, to: 3 }, { from: 5, to: 5 }]);
});

test('顶上的摘要：第几轮到第几轮、时间段、几轮、你问了几次、约多少字，不连着时分段', () => {
  assert.equal(roundsLabel([105, 106, 107, 108, 109, 110, 111, 112, 113, 114]), '第 105–114 轮');
  assert.equal(roundsLabel([3, 5, 6, 7]), '第 3、5–7 轮');
  assert.equal(roundsLabel([1, 3, 5, 7, 9]), '第 1–9 轮里的 5 轮');
  assert.equal(spanLabel([at(8, 19, 9), at(8, 20, 23)]), '12-08 19:09 → 20:23');
  assert.equal(spanLabel([at(8, 23, 50), at(9, 0, 8)]), '12-08 23:50 → 12-09 00:08');
  assert.equal(spanLabel([at(8, 19, 9)]), '12-08 19:09');
  assert.equal(charsLabel(860), '约 860 字');
  assert.equal(charsLabel(10_240), '约 1.0 万字');

  const all = Array.from({ length: 6 }, (_, i) => round(i + 1, { ask: i % 2 ? '' : `问题 ${i + 1}`, answer: '答'.repeat(100) }));
  const s = pickSummary(all, ['r2', 'r3', 'r4']);
  assert.equal(s.title, '第 2–4 轮');
  assert.match(s.line, /^12-08 19:0\d → 19:04 · 3 轮 · 你问了 1 次 · 约 \d+ 字$/u);
  assert.deepEqual(s.segments, []);
  const split = pickSummary(all, ['r1', 'r2', 'r5']);
  assert.equal(split.title, '第 1–2、5 轮');
  assert.deepEqual(split.segments.map((x) => x.label), ['第 1–2 轮', '第 5 轮']);
  assert.equal(shareSubtitle(all, ['r2', 'r3', 'r4']), '12-08 19:02 → 19:04 · 第 2–4 轮');
});

test('快捷范围：当前这轮、最近 10 轮、今天、我问过的、全部', () => {
  const all = Array.from({ length: 12 }, (_, i) => round(i + 1, { ask: i < 3 ? '问' : '', when: i < 6 ? at(8, 10, i) : at(9, 10, i) }));
  const quick = quickRanges(all, 'r7', at(9, 12));
  assert.deepEqual(quick.map((q) => q.label), ['当前这轮', '最近 10 轮', '今天', '我问过的 3', '全部 12']);
  assert.deepEqual(quick.find((q) => q.id === 'today').keys, ['r7', 'r8', 'r9', 'r10', 'r11', 'r12']);
  assert.deepEqual(quickRanges([round(1)], 'r1', at(9, 12)).map((q) => q.label), ['当前这轮']);
});

test('长图画满的提示：画到第几轮中途、哪几轮会被截掉、只留装得下的几轮', () => {
  const picked = ['r105', 'r106', 'r107', 'r108'];
  const number = (k) => Number(k.slice(1));
  // 每轮一问一答：8 条记录；画完 5 条（第 107 轮的提问），第 107 轮的回答画了一半
  const roundOf = [0, 0, 1, 1, 2, 2, 3, 3];
  assert.deepEqual(cutNotice(picked, roundOf, 5, 6, number), {
    text: '长图画到第 107 轮中途就满了，第 108 轮会被截掉',
    keep: ['r105', 'r106'],
  });
  // 刚好画完第 106 轮
  assert.deepEqual(cutNotice(picked, roundOf, 4, 4, number), {
    text: '长图画到第 106 轮就满了，第 107–108 轮会被截掉',
    keep: ['r105', 'r106'],
  });
  // 最后一轮画了一半
  assert.equal(cutNotice(picked, roundOf, 7, 8, number).text, '长图画到第 108 轮中途就满了，这一轮后半段会被截掉');
  assert.equal(cutNotice(picked, roundOf, 8, 8, number), null, '都画完了不提示');
  assert.deepEqual(cutNotice(picked, roundOf, 0, 0, number).keep, []);
});

test('分享的记录：回答头写短名，话题带 T 号和它的颜色；你说的话用看得到的字', () => {
  const rs = [
    round(1, { ask: '现在进度如何', speaker: { kind: 'lead', name: '负责人' } }),
    round(2, { speaker: { kind: 'topic', name: '修插件热挂载', number: 1673 } }),
  ];
  rs[0].owner[0].display = '现在进度如何？';
  const { turns, roundOf } = shareTurnsOf(rs);
  assert.deepEqual(roundOf, [0, 0, 1]);
  assert.equal(turns[0].body, '现在进度如何？');
  assert.equal(turns[1].who, '负责人');
  assert.equal(turns[1].badge, undefined);
  assert.equal(turns[2].who, '修插件热挂载');
  assert.equal(turns[2].badge, 'T1673');
  assert.match(turns[2].hue, /^#[0-9A-F]{6}$/iu);
  const withPic = roundsToShareTurns([round(3, { speaker: { kind: 'lead', name: '负责人', avatar: 'bot-teal' } })], new Map([['avatar:bot-teal', 'data:image/png;base64,AAAA']]));
  assert.equal(withPic[0].avatar, 'data:image/png;base64,AAAA');
});

test('提问气泡的字：不露 Markdown，引用缩成一行“负责人：前 40 字…”，脱敏记号不从中间截断', () => {
  const said = ownerShareText('> 引用 Covey插件体系与多端渠道接入 负责人：\n> 刚第一批为了不再误伤同事的官方 Claude，把它改名为“个人专属 Claude Code 网关”\n\n那现在跑的 **claude** 请求会受影响吗？\n- 看 [提交](https://example.com/x)\n- `land.py` 呢');
  assert.ok(said.quote.startsWith('负责人：刚第一批为了不再误伤同事的官方 Claude'), said.quote);
  assert.ok(said.quote.endsWith('…') && said.quote.length <= 40, '引用最多 40 个字，截了补省略号');
  assert.equal(said.text, '那现在跑的 claude 请求会受影响吗？\n• 看 提交\n• land.py 呢');
  const masked = ownerShareText(`> 引用 T12：${'字'.repeat(36)}[[已脱敏]]后面\n\n正文`);
  assert.ok(masked.quote.endsWith('…'));
  assert.doesNotMatch(masked.quote, /\[\[已脱[^\]]*…/u, '不把 [[已脱敏]] 截成半个');
});

test('网页分享页：柔和淡蓝微尖角气泡带细蓝边与引用竖线，暖石圆角回答头与 6px T 号徽标，行内代码浅底蓝字', () => {
  const html = renderShareDocument({
    title: '分享',
    subtitle: '12-08 19:09 → 20:23 · 第 105–114 轮',
    theme: 'light',
    turns: [
      { role: 'owner', who: '我', time: '12-08 19:06', body: '> 引用 负责人：\n> 上一条\n\n现在 **进度** 如何' },
      { role: 'agent', who: '负责人', time: '12-08 19:09', body: '**整体推进顺利**，检查 `web_ops.py` 即可' },
      { role: 'agent', who: '修插件热挂载', time: '12-08 19:22', body: '好了', badge: 'T1673', hue: '#C2410C' },
    ],
  });
  assert.doesNotMatch(html, /class="sh-meta"/u, '提问气泡不再有“我 · 时间”抬头');
  assert.match(html, /<div class="sh-quote">引用「负责人：上一条」<\/div>/u);
  assert.match(html, /<div class="sh-owner-body">现在 进度 如何<\/div>/u);
  assert.match(html, /--bubble:#E4EEFB;--bubble-bd:rgba\(31,84,199,\.16\)/u, '浅色提问气泡对齐对话区柔和淡蓝');
  assert.match(html, /--bubble:#1D2A40;--bubble-bd:rgba\(104,162,255,\.22\)/u, '深色提问气泡对齐对话区石板蓝');
  assert.match(html, /\.sh-bubble\{max-width:84%;background:var\(--bubble\);border:1px solid var\(--bubble-bd\);border-radius:14px 14px 5px 14px;padding:13px 18px\}/u);
  assert.match(html, /\.sh-quote\{[^}]*border-left:2\.5px solid var\(--quote-bar\)/u, '引用行左侧带细蓝竖线');
  assert.match(html, /\.sh-who\{[^}]*background:var\(--who-bg\);border:1px solid var\(--who-bd\)/u, '回答头采用暖石圆角横条');
  assert.match(html, /\.sh-tag\{[^}]*border-radius:6px/u, 'T 号徽标对齐 6px 圆角矩形');
  assert.match(html, /\.sh-md code\{[^}]*color:var\(--icode-fg\)/u, '行内代码胶囊浅底蓝字');
  assert.match(html, /\.sh-agent\+\.sh-owner\{margin-top:20px\}/u, '新提问前拉宽轮次间距');
  assert.match(html, /\.sh-owner-body\{font-size:15px;line-height:24px/u, '提问字号跟回答一样');
  assert.match(html, /<span class="sh-av">负<\/span><b>负责人<\/b>/u);
  assert.match(html, /<span class="sh-tag" style="background:#C2410C">T1673<\/span><b>修插件热挂载<\/b>/u);
  assert.match(html, /\.sh-time\{font-size:12px;color:var\(--t4\)/u);
  assert.match(html, /<strong>整体推进顺利<\/strong>.*<code>web_ops\.py<\/code>/u);
  assert.match(html, /<script>/u, '在线分享页照旧带切换深浅色的小脚本');
  const pv = renderShareDocument({ title: '分享', turns: [{ role: 'agent', who: '负责人', body: '好' }] }, { noScript: true });
  assert.doesNotMatch(pv, /<script|sh-theme-btn/u, '弹窗里的沙箱预览不带脚本');
});

test('服务端收下的回答头字段：T 号、颜色、头像图都校验过，乱写的丢掉', () => {
  const ok = normalizeShareInput({
    title: 't',
    turns: [
      { role: 'agent', who: 'a', body: 'x', badge: 'T12', hue: '#0F766E', avatar: 'data:image/png;base64,AAAA' },
      { role: 'agent', who: 'b', body: 'y', badge: 'T1"><script>', hue: 'red;background:url(x)', avatar: 'https://evil.example/x.png' },
      { role: 'owner', who: '我', body: 'z', badge: 'T3' },
    ],
  });
  assert.equal(ok.ok, true);
  const [a, b, c] = ok.value.turns;
  assert.deepEqual([a.badge, a.hue, a.avatar], ['T12', '#0F766E', 'data:image/png;base64,AAAA']);
  assert.deepEqual([b.badge, b.hue, b.avatar], [undefined, undefined, undefined]);
  assert.equal(c.badge, undefined, '提问不带回答头');
});

test('飞书文档和长图、网页走同一套脱敏：正文从脱敏过的记录拼，记号换成【已脱敏】', () => {
  const mail = ['demo.owner', 'example.com'].join('@');
  const turns = roundsToShareTurns([round(1, { ask: `发到 ${mail}`, answer: `已发给 ${mail}`, speaker: { kind: 'lead', name: '负责人' } })]);
  const agentBlock = extractShareBlocks(turns).find((b) => b.kind !== 'owner');
  assert.ok(agentBlock, '应提取出回答区块的稳定涂红编号');
  const doc = applyShareRedaction({ title: '分享', subtitle: '副标题', turns }, { autoRedact: true, redactedBlockIds: new Set([agentBlock.id]) }).doc;
  const md = shareDocMarkdown(doc);
  assert.doesNotMatch(md, new RegExp(mail.replace('.', '\\.'), 'u'), '飞书文档里不能有原文邮箱');
  assert.doesNotMatch(md, /\[\[/u);
  assert.match(md, /^# 分享\n\n> 副标题\n\n### 提问 · /u);
  assert.match(md, /【已脱敏】/u);
  assert.match(md, /### 负责人 · [\s\S]*【已隐私涂红】/u, '手动涂红的段落在文档里也涂掉');
});

test('审查补的边界：只有图的记录不因图没拉到而消失、引用截断不劈开记号、__init__.py 不被改、同一时段隔开各成一组、筛选时连选保留看不见的已勾', () => {
  // 只有图的提问：拉没拉到图，记录条数和下标都一样，涂红编号才对得上
  const r1 = round(1, { ask: '' });
  r1.owner = [turn('o1', '', { role: 'owner', images: [{ id: 'img1' }] })];
  const rs = [r1, round(2, { ask: '第二轮', answer: '答二' })];
  const bare = shareTurnsOf(rs);
  const pics = shareTurnsOf(rs, new Map([['img1', 'data:image/png;base64,AAAA']]));
  assert.equal(bare.turns.length, pics.turns.length);
  assert.deepEqual(bare.roundOf, pics.roundOf);
  assert.deepEqual(bare.imageCounts, [1, 0, 0, 0]);
  // 引用截断：切点落在 [[已脱敏]] 中间任何一处都切在它前面
  for (let n = 25; n <= 45; n += 1) {
    const q = ownerShareText(`> 引用 T12：${'字'.repeat(n)}[[已脱敏]]后面还有字\n\n正文`).quote;
    assert.doesNotMatch(q.replace(/\[\[已脱敏\]\]/gu, ''), /\[|\]/u, `前面 ${n} 个字时：${q}`);
  }
  // 只去成对的记号
  assert.equal(ownerShareText('看看 __init__.py 和 a__b，**粗体** 和 `代码`').text, '看看 __init__.py 和 a__b，粗体 和 代码');
  assert.equal(plainText('__init__.py 和 a__b'), '__init__.py 和 a__b');
  // 同一时段隔开出现：各成一组，id 不重复
  const groups = groupByPart([{ at: at(8, 19) }, { at: at(8, 23, 30) }, { at: at(9, 1) }, { at: at(8, 20) }]);
  assert.equal(new Set(groups.map((g) => g.id)).size, groups.length);
  // 筛选时 Shift 连选：order 是看得见的那几轮，原来勾的（含看不见的）都留着
  assert.deepEqual(selectSpan(['b', 'd', 'f'], ['a', 'b'], 'b', 'f').sort(), ['a', 'b', 'd', 'f']);
});

// ---- 长图在假画布上画：记下写了哪些字、坐标、字重、颜色和描边，数画到第几条 ----
function fakeCanvas() {
  const texts = [];
  const calls = [];
  const fills = [];
  const strokes = [];
  let ctxSeq = 0;
  const makeCtx = (record) => {
    const ctx = {
      fillStyle: '', strokeStyle: '', lineWidth: 0, font: '', textAlign: '', textBaseline: '', globalAlpha: 1,
      scale() {}, save() {}, restore() {}, clip() {}, beginPath() {}, moveTo() {}, lineTo() {}, arcTo() {}, closePath() {},
      fill() { if (record) fills.push(String(ctx.fillStyle)); },
      fillRect() {}, drawImage() {},
      stroke() { if (record) strokes.push(String(ctx.strokeStyle)); },
      fillText(s, x, y) {
        if (!record) return;
        const text = String(s);
        texts.push(text);
        calls.push({ text, x, y, font: ctx.font, fillStyle: ctx.fillStyle });
      },
      measureText: (s) => ({ width: [...String(s)].length * 12 }),
    };
    return ctx;
  };
  globalThis.document = {
    createElement: () => {
      const idx = ctxSeq++;
      const c = { width: 0, height: 0, getContext: () => makeCtx(idx > 0), toBlob: (cb) => setTimeout(() => cb(new Blob(['png'])), 0) };
      return c;
    },
  };
  return { texts, calls, fills, strokes };
}

test('长图：柔和淡蓝提问气泡带细蓝边与引用竖线、暖石 T 号横条、正文加粗与蓝字代码胶囊、列表悬挂缩进及防断词', async () => {
  const prev = globalThis.document;
  const seen = fakeCanvas();
  try {
    const out = await renderLongImageWithLayout({
      title: '分享',
      subtitle: '12-08 19:09 → 20:23 · 第 105–114 轮',
      theme: 'light',
      turns: [
        { role: 'owner', who: '我', time: '12-08 19:06', body: '> 引用 负责人：\n> 上一条\n\n现在 **进度** 如何' },
        {
          role: 'agent',
          who: 'Antigravity',
          time: '21:38',
          badge: 'T1121',
          hue: '#C2410C',
          body: [
            '**结论**：改 `web_ops.py` 即可，*顺手*核对 `__init__.py`、_说明_、***重点***、算式 2*3*4=24，以及 **参数 `**kwargs` 透传**。',
            '',
            '- **悬挂缩进验证**：' + '这是一段足够长到一定会折成两行的无序列表说明正文用于校验第二行左对齐位置。',
            '',
            '```bash',
            'python3 -B scripts/run_oracle.py --case case089_fc789e1eef42 --no-network',
            '```',
          ].join('\n'),
        },
        { role: 'owner', who: '我', time: '21:40', body: '收到' },
      ],
    }, { width: 420, theme: 'light' });
    assert.equal(out.truncated, false);
    assert.equal(out.turnsDone, 3);
    assert.ok(!seen.texts.some((t) => t.startsWith('我 ·') || t.includes('12-08 19:06')), '气泡里不画“我 · 时间”');
    assert.ok(!seen.texts.some((t) => t.includes('`')), 'Markdown 反引号不进画布');
    const joined = seen.texts.join('');
    assert.ok(joined.includes('2*3*4=24'), '算式里的乘号 2*3*4=24 必须原样保留');
    assert.ok(joined.includes('顺手') && joined.includes('__init__.py') && joined.includes('说明') && joined.includes('重点'), '斜体/下划线/粗斜体内容完整保留');
    assert.ok(!joined.includes('*顺手*') && !joined.includes('_说明_') && !joined.includes('***重点***'), '已配对的斜体/粗斜体定界符不裸露');
    assert.ok(seen.calls.some((c) => c.text.includes('顺手') && c.font.startsWith('italic 400 15px')), '单星号斜体应按 italic 400 字型绘制');
    assert.ok(seen.calls.some((c) => c.text.includes('说明') && c.font.startsWith('italic 400 15px')), '单下划线斜体应按 italic 400 字型绘制');
    assert.ok(seen.calls.some((c) => c.text.includes('重点') && c.font.startsWith('italic 600 15px')), '三星号粗斜体应按 italic 600 字型绘制');
    assert.ok(seen.calls.some((c) => c.text === '**kwargs' && c.fillStyle === '#1F54C7' && c.font.includes('monospace')), '加粗内套含 ** 的行内代码应完整画成代码胶囊而不提前截断外层加粗');
    assert.ok(seen.calls.some((c) => c.text.includes('参数') && c.font.startsWith('600 15px')), '加粗内套行内代码前的文字应保持加粗');
    assert.ok(seen.calls.some((c) => c.text.includes('透传') && c.font.startsWith('600 15px')), '加粗内套行内代码后的文字应保持加粗');
    assert.ok(seen.texts.includes('引用「负责人：上一条」'));
    assert.ok(seen.texts.includes('现在 进度 如何'));
    assert.ok(seen.texts.includes('T1121') && seen.texts.includes('Antigravity'));
    assert.ok(seen.fills.includes('#E4EEFB'), '浅色提问气泡应使用对话区柔和淡蓝');
    assert.ok(seen.strokes.includes('rgba(31, 84, 199, 0.16)'), '浅色提问气泡应描细蓝边');
    assert.ok(seen.fills.includes('#F4F2ED'), '回答头应画暖石圆角横条');
    assert.ok(seen.fills.includes('#C2410C'), '普通话题回答头应画彩色 T 号徽标');
    // 正文加粗与浅底蓝字行内代码胶囊
    const boldHit = seen.calls.find((c) => c.text.includes('结论') && c.font.startsWith('600 15px'));
    assert.ok(boldHit, '回答正文加粗段应按 600 字重绘制');
    const codeHit = seen.calls.find((c) => c.text === 'web_ops.py' && c.fillStyle === '#1F54C7' && c.font.includes('monospace'));
    assert.ok(codeHit, '行内代码胶囊应按浅底蓝字等宽绘制');
    // 列表悬挂缩进：列表条目所有折行都从 padX + 16 开始（420 宽下 outerPad=10, padX=26, 正文起点=42）
    const listWrapLines = seen.calls.filter((c) => c.text.includes('这是一段') || c.text.includes('校验第二行'));
    assert.ok(listWrapLines.length >= 2, '长列表项应折成多行');
    for (const l of listWrapLines) {
      assert.ok(l.x >= 42, `列表折行须悬挂缩进对齐（期望 >= 42，实际 ${l.x}：${l.text}）`);
    }
    // 代码块按词元换行：完整参数名不被腰斩
    assert.ok(seen.texts.some((t) => t.includes('case089_fc789e1eef42')), '代码块窄屏换行不应把完整参数从词中劈断');
    // 页眉副标题与页脚外底托品牌收口（窄屏副标题允许折行，按整串比对）
    assert.ok(seen.texts.join('').includes('12-08 19:09 → 20:23 · 第 105–114 轮'));
    assert.ok(seen.texts.includes('Covey') && seen.texts.includes('共 3 条记录'));

    // 深色主题同样对齐网页对话区色板（石板蓝气泡、淡蓝细边、深暖石回答头横条、亮蓝代码胶囊）
    const darkSeen = fakeCanvas();
    const darkOut = await renderLongImageWithLayout({
      title: '深色验证',
      theme: 'dark',
      turns: [
        { role: 'owner', who: '我', body: '确认深色气泡' },
        { role: 'agent', who: 'Antigravity', body: '检查 `tokens.css` 生效。', badge: 'T1121', hue: '#C2410C' },
      ],
    }, { width: 740, theme: 'dark' });
    assert.equal(darkOut.turnsDone, 2);
    assert.ok(darkSeen.fills.includes('#1D2A40'), '深色提问气泡应为 #1D2A40');
    assert.ok(darkSeen.strokes.includes('rgba(104, 162, 255, 0.22)'), '深色提问气泡应描淡蓝细边');
    assert.ok(darkSeen.fills.includes('#25231F'), '深色回答头应为暖石横条 #25231F');
    assert.ok(darkSeen.calls.some((c) => c.text === 'tokens.css' && c.fillStyle === '#7AB0FF'), '深色行内代码应为亮蓝 #7AB0FF');
  } finally {
    globalThis.document = prev;
  }
});

test('长图画满：渲染器报出整条画完和动了笔的记录数，和 cutNotice 对得上', async () => {
  const prev = globalThis.document;
  fakeCanvas();
  try {
    const turns = [];
    for (let i = 0; i < 12; i += 1) {
      turns.push({ role: 'owner', who: '我', body: `第 ${i + 1} 个问题` });
      turns.push({ role: 'agent', who: '负责人', body: Array.from({ length: 40 }, (_, k) => `第 ${k + 1} 段：${'长句子'.repeat(30)}`).join('\n\n') });
    }
    const out = await renderLongImageWithLayout({ title: '长', turns, theme: 'dark' }, { width: 740 });
    assert.equal(out.truncated, true);
    assert.ok(out.turnsDone < turns.length);
    assert.ok(out.turnsStarted === out.turnsDone || out.turnsStarted === out.turnsDone + 1);
    const picked = Array.from({ length: 12 }, (_, i) => `r${i + 1}`);
    const roundOf = turns.map((_, i) => Math.floor(i / 2));
    const notice = cutNotice(picked, roundOf, out.turnsDone, out.turnsStarted, (k) => Number(k.slice(1)));
    assert.ok(notice && /^长图画到第 \d+ 轮(中途)?就满了，/u.test(notice.text), notice?.text);
  } finally {
    globalThis.document = prev;
  }
});

test('长图窄屏表格与有序列表：单列超长时不挤爆短列且列与列零重叠，9 到 10 有序列表左对齐一致', async () => {
  const prev = globalThis.document;
  const seen = fakeCanvas();
  try {
    const longCell = '这是一段超过一百三十字的超长表格说明文字用于验证手机竖图四列表格里前三列短内容不会被极度压扁也不会和相邻列发生字压字重叠问题，同时确认自动换行严格受当前列宽约束且各列视觉边界清清楚楚没有任何半字溢出到下一列区域内部去影响阅读体验。';
    const olLines = Array.from({ length: 10 }, (_, idx) => `${idx + 1}. 第${idx + 1}条有序正文`);
    const out = await renderLongImageWithLayout({
      title: '窄表与有序列表回归',
      theme: 'light',
      turns: [
        {
          role: 'agent',
          who: 'Antigravity',
          time: '22:10',
          badge: 'T1818',
          hue: '#1F54C7',
          body: [
            '| 序号 | 阶段 | 状态 | 详细说明 |',
            '| --- | --- | --- | --- |',
            `| 01 | 初筛 | 通过 | ${longCell} |`,
            `| 02 | 复审 | 待修 | 简短备注 |`,
            '',
            ...olLines,
          ].join('\n'),
        },
      ],
    }, { width: 420, theme: 'light' });
    assert.equal(out.truncated, false);
    const tableBlock = out.blocks.find((b) => b.kind === 'table');
    assert.ok(tableBlock, '应记录表格区块');
    // 表格内每一条横向水平线上，按 x 排序后相邻单元格文字绝不重叠，且不超出表格右边界
    const tableCalls = seen.calls.filter(
      (c) => c.y >= tableBlock.y && c.y <= tableBlock.y + tableBlock.h && c.font.includes('12px'),
    );
    assert.ok(tableCalls.length >= 10, '表格应绘制表头和各行单元格文字');
    const byRowY = new Map();
    for (const c of tableCalls) {
      const key = Math.round(c.y);
      const list = byRowY.get(key) ?? [];
      list.push(c);
      byRowY.set(key, list);
    }
    for (const [ry, rowCalls] of byRowY.entries()) {
      rowCalls.sort((a, b) => a.x - b.x);
      for (let i = 0; i < rowCalls.length; i += 1) {
        const cur = rowCalls[i];
        const curW = [...cur.text].length * 12;
        assert.ok(
          cur.x + curW <= tableBlock.x + tableBlock.w + 1,
          `表格行 y=${ry} 文字「${cur.text}」超出右边界`,
        );
        if (i + 1 < rowCalls.length) {
          const next = rowCalls[i + 1];
          assert.ok(
            cur.x + curW <= next.x + 1,
            `表格行 y=${ry} 发生列重叠：「${cur.text}」右沿 ${cur.x + curW} > 「${next.text}」左沿 ${next.x}`,
          );
        }
      }
    }
    // 有序列表第 1 条和第 10 条正文左边缘必须严格对齐
    const firstItem = seen.calls.find((c) => c.text.includes('第1条有序正文'));
    const tenthItem = seen.calls.find((c) => c.text.includes('第10条有序正文'));
    assert.ok(firstItem && tenthItem, '有序列表第 1 条与第 10 条都应绘出');
    assert.equal(firstItem.x, tenthItem.x, `有序列表 9→10 左边缘错位：第 1 条 x=${firstItem.x}，第 10 条 x=${tenthItem.x}`);
  } finally {
    globalThis.document = prev;
  }
});

test('单话题搜索与网页超长标题保护：sameInPicker 发言人不污染搜索，shareHtml 回答头带截断样式', () => {
  const sameTopicRound = round(1, {
    ask: '改气泡配色',
    answer: '已处理完成。',
    speaker: { kind: 'topic', name: 'Antigravity', number: 1121, sameInPicker: true },
  });
  assert.equal(roundDigest(sameTopicRound).text.includes('antigravity'), false, '单话题隐藏发言人时搜索文本不应带入 Harness 名');
  const multiRoomRound = round(2, {
    ask: '看进度',
    answer: '正常。',
    speaker: { kind: 'topic', name: '专题排障', number: 1122 },
  });
  assert.equal(roundDigest(multiRoomRound).text.includes('专题排障'), true, '多发言人房间仍应支持按发言人名搜索');

  const html = renderShareDocument({
    title: '长标题测试',
    theme: 'light',
    turns: [{ role: 'agent', who: 'SuperLongTopicNameWithoutAnySpacesForMobileOverflowCheck', time: '22:15', badge: 'T1818', hue: '#1F54C7', body: '正文' }],
  });
  assert.ok(html.includes('.sh-who b{font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'), '回答头标题须单行省略防撑破手机横条');
  assert.ok(html.includes('.sh-time{font-size:12px;color:var(--t4);font-variant-numeric:tabular-nums;flex:none}'), '回答头时间须禁止被长标题压扁');
});
