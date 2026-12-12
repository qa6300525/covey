// 边写边渲染输入框的 Markdown 清理、中文强调边界、哨兵防泄露、粘贴识别、大文本性能与样式层叠行为单测
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import postcss from 'postcss';
import {
  CJK_INPUT_PATTERNS,
  looksLikeMarkdown,
  parseMarkdownTablePreview,
  prepareCjkMarkdown,
  stripSentinelFromMdast,
  stripSentinelFromTiptapDoc,
  tidyMarkdown,
} from '../client/src/cv/markdownCjk.ts';
import { applyMarkdownPaste, revertMarkdownPasteToPlain, sanitizeTiptapDoc, sanitizeTiptapDocWithReport } from '../client/src/cv/richPaste.ts';

const src = readFileSync(new URL('../client/src/cv/RichText.tsx', import.meta.url), 'utf8');

test('空段落并成一个空行，结尾空行去掉', () => {
  assert.equal(tidyMarkdown('要改：\n\n- 一\n- 二\n\n\n\n**粗**\n\n'), '要改：\n\n- 一\n- 二\n\n**粗**');
});
test('代码块里的空行原样留着', () => {
  assert.equal(tidyMarkdown('```\na\n\n\nb\n```\n\n\n'), '```\na\n\n\nb\n```');
});
test('空的就是空串', () => {
  assert.equal(tidyMarkdown('\n\n'), '');
});
test('词中下划线转义会被清理，代码块、行内代码与有意斜体转义原样保留', () => {
  assert.equal(tidyMarkdown('帮我看一下 case009\\_a6c4733dad91 和 foo\\_bar\\_baz'), '帮我看一下 case009_a6c4733dad91 和 foo_bar_baz');
  assert.equal(tidyMarkdown('行内 `keep\\_me` 与正文 case009\\_a6c4733dad91'), '行内 `keep\\_me` 与正文 case009_a6c4733dad91');
  assert.equal(tidyMarkdown('```py\nx = "case009\\_keep"\n```\n\n外面的 case009\\_clean'), '```py\nx = "case009\\_keep"\n```\n\n外面的 case009_clean');
  assert.equal(tidyMarkdown('保留 \\_斜体\\_ 不动'), '保留 \\_斜体\\_ 不动');
});

test('tidyMarkdown 单遍还原非代码区实体，保护字面实体、HTML 标签与列表/引用块首 >', () => {
  assert.equal(tidyMarkdown('单独的 &gt; 符号、x &lt; 10 &amp;&amp; y &gt;= 0、a -&gt; b'), '单独的 > 符号、x < 10 && y >= 0、a -> b');
  assert.equal(tidyMarkdown('字面 &amp;gt; 保持原样，而真实 &gt; 还原'), '字面 &amp;gt; 保持原样，而真实 > 还原');
  assert.equal(tidyMarkdown('字面 &amp;lt;、&amp;amp;、&amp;copy;、&amp;#60;、&amp;#x3c; 均不被解掉'), '字面 &amp;lt;、&amp;amp;、&amp;copy;、&amp;#60;、&amp;#x3c; 均不被解掉');
  assert.equal(tidyMarkdown('标签 &lt;b&gt;粗&lt;/b&gt; 与 &lt;div class="x"&gt; 和 &lt;https://a.test&gt; 保持转义'), '标签 &lt;b&gt;粗&lt;/b&gt; 与 &lt;div class="x"&gt; 和 &lt;https://a.test&gt; 保持转义');
  assert.equal(tidyMarkdown('行内 `a &gt; b &amp; c` 与正文 a &gt; b'), '行内 `a &gt; b &amp; c` 与正文 a > b');
  assert.equal(tidyMarkdown('```html\n<span>&gt;&lt;&amp;</span>\n```\n\n外面 x &gt; 1'), '```html\n<span>&gt;&lt;&amp;</span>\n```\n\n外面 x > 1');
  assert.equal(tidyMarkdown('&gt; 非引用行首保持转义，行内 &gt; 还原'), '&gt; 非引用行首保持转义，行内 > 还原');
  assert.equal(tidyMarkdown('- &gt; 10ms\n1. &gt; 20ms\n- [ ] &gt; 30ms\n> &gt; 嵌套引用内字面大于号'), '- &gt; 10ms\n1. &gt; 20ms\n- [ ] &gt; 30ms\n> &gt; 嵌套引用内字面大于号');
});

test('嵌套列表与引用块内 4+ 空格缩进围栏代码块不被 tidyMarkdown 和 prepareCjkMarkdown 破坏', () => {
  const nested = [
    '- 外层条目',
    '  - 内层条目',
    '',
    '    ```ts',
    '    const s = "&lt;div&gt;";',
    '    const k = "a\\_b";',
    '    const c = "这是**“中文”**不要加哨兵";',
    '    ```',
    '',
    '  外面的 foo\\_bar 和 a &gt; b',
  ].join('\n');
  const cleaned = tidyMarkdown(nested);
  assert.ok(cleaned.includes('const s = "&lt;div&gt;";'), '缩进围栏内 &lt; 原样保留');
  assert.ok(cleaned.includes('const k = "a\\_b";'), '缩进围栏内下划线转义原样保留');
  assert.ok(cleaned.includes('外面的 foo_bar 和 a > b'), '围栏外正常清理');

  const prep = prepareCjkMarkdown(nested);
  assert.equal(prep.sentinel, '', '缩进围栏代码块里的中文加粗不触发哨兵插入');

  const quotedFence = [
    '> 引用里的代码：',
    '> ```py',
    '> x = "a\\_b &gt; c **“不改”**"',
    '> ```',
    '> 外面 a &gt; b',
  ].join('\n');
  assert.ok(tidyMarkdown(quotedFence).includes('> x = "a\\_b &gt; c **“不改”**"'));
  assert.ok(tidyMarkdown(quotedFence).includes('> 外面 a > b'));
  assert.equal(prepareCjkMarkdown(quotedFence).sentinel, '');
});

test('中文标点与行内代码紧邻强调在 remark-gfm 与 @tiptap/markdown 双引擎下解析准确、不误伤算式且零哨兵残留', async () => {
  const { unified } = await import('unified');
  const { default: remarkParse } = await import('remark-parse');
  const { default: remarkGfm } = await import('remark-gfm');
  const { default: StarterKit } = await import('@tiptap/starter-kit');
  const { MarkdownManager } = await import('@tiptap/markdown');
  const { Node } = await import('@tiptap/core');

  const proc = unified().use(remarkParse).use(remarkGfm);
  const TableNode = Node.create({
    name: 'markdownTable',
    group: 'block',
    atom: true,
    addAttributes: () => ({ raw: { default: '' } }),
    markdownTokenName: 'table',
    parseMarkdown: (t) => ({ type: 'markdownTable', attrs: { raw: String(t.raw || '').trim() } }),
    renderMarkdown: (n) => String(n.attrs?.raw || ''),
  });
  const mgr = new MarkdownManager({
    extensions: [StarterKit.configure({ link: { openOnClick: false, autolink: false, linkOnPaste: false }, underline: false }), TableNode],
    indentation: { style: 'space', size: 2 },
  });

  const textOf = (n) => n.value ?? (n.children || []).map(textOf).join('');
  const collectType = (n, type, out = []) => {
    if (n.type === type) out.push(textOf(n));
    for (const c of n.children || []) collectType(c, type, out);
    return out;
  };
  const hasPua = (s) => /[\uE000-\uE0FF]/u.test(s);

  const md = '第一处是**“输入区限高”**导致换行不长高，第二处是**（中文标点）**紧邻，第三处是**`Option+W`**被豁免，还有*“斜体”*与~~（删除）~~。';
  const prep = prepareCjkMarkdown(md);
  assert.ok(prep.sentinel, '中文紧邻标点强调应触发哨兵修复');
  const ast = proc.parse(prep.text);
  stripSentinelFromMdast(ast, prep.sentinel);
  assert.ok(!hasPua(JSON.stringify(ast)), 'remark 解析清理后不得残留哨兵');
  assert.deepEqual(collectType(ast, 'strong'), ['“输入区限高”', '（中文标点）', 'Option+W']);
  assert.deepEqual(collectType(ast, 'emphasis'), ['“斜体”']);
  assert.deepEqual(collectType(ast, 'delete'), ['（删除）']);

  const doc = stripSentinelFromTiptapDoc(mgr.parse(prep.text), prep.sentinel);
  const docJson = JSON.stringify(doc);
  assert.ok(!hasPua(docJson), 'TipTap 解析清理后不得残留哨兵');
  assert.ok(!docJson.includes('"text":""'), 'TipTap JSON 不得留空文本节点');
  const roundtrip = tidyMarkdown(mgr.serialize(doc));
  assert.equal(roundtrip, md, '富文本往返应完整保留原文');

  // 实体往返真实语义：列表项首 > 与字面 &lt; / <b> 不被破坏
  const entityMd = '- &gt; 10ms\n\n字面 &amp;lt; 和 &lt;b&gt;标签&lt;/b&gt;';
  const entityDoc = mgr.parse(entityMd);
  const entityOut = tidyMarkdown(mgr.serialize(entityDoc));
  const entityAst = proc.parse(entityOut);
  assert.deepEqual(collectType(entityAst, 'blockquote'), [], '列表项里的字面 > 不得变成引用块');
  assert.ok(textOf(entityAst).includes('> 10ms'));
  assert.ok(textOf(entityAst).includes('&lt;'), '字面 &lt; 往返后仍显示 &lt;');
  assert.ok(textOf(entityAst).includes('<b>标签</b>'), '字面 HTML 标签往返后不被吃掉');

  // 算式与英文表达式不得被中文边界修补误伤为斜体或加粗
  for (const mathSample of [
    'x*(y+z)*2',
    'y = 2**(n-1) + (m)**2',
    '总价 = 单价*(1+税率)*数量',
    '总价=单价*（1+税率）*数量',
  ]) {
    const mp = prepareCjkMarkdown(mathSample);
    assert.equal(mp.sentinel, '', `${mathSample} 不应触发中文哨兵修补`);
    const mast = proc.parse(mp.text);
    stripSentinelFromMdast(mast, mp.sentinel);
    assert.deepEqual(collectType(mast, 'emphasis'), [], `${mathSample} 不应误变斜体`);
    assert.deepEqual(collectType(mast, 'strong'), [], `${mathSample} 不应误变加粗`);
  }
  assert.equal(prepareCjkMarkdown('a*(b+c)*d + e*(f)*g').sentinel, '', '纯英文算式不触发中文哨兵');

  // 含中文加粗的 GFM 表格、4 空格缩进代码、图片 alt、链接 title 与 HTML 块绝不泄露私用区哨兵
  const leakCases = [
    '| 项 | 说明 |\n| --- | --- |\n| 1 | 这是**“重点”**内容 |',
    '正文前一句\n\n    const x = "这是**“缩进代码”**啊";\n\n后一句',
    '![这是**“图片说明”**啊](https://example.com/a.png "这是**“标题”**啊")',
    '<div>\n这是**“HTML块”**内容\n</div>',
    '看 [链接](https://example.com "这是**“提示”**啊") 和按**<kbd>Ctrl</kbd>**退出',
  ];
  for (const sample of leakCases) {
    const p = prepareCjkMarkdown(sample);
    const mast = proc.parse(p.text);
    stripSentinelFromMdast(mast, p.sentinel);
    assert.equal(hasPua(JSON.stringify(mast)), false, `remark AST 不得泄露哨兵：${sample}`);

    const tdoc = stripSentinelFromTiptapDoc(mgr.parse(p.text), p.sentinel);
    assert.equal(hasPua(JSON.stringify(tdoc)), false, `TipTap JSON 不得泄露哨兵：${sample}`);
    assert.equal(hasPua(tidyMarkdown(mgr.serialize(tdoc))), false, `TipTap 序列化正文不得泄露哨兵：${sample}`);
  }

  // 链接与 GFM 表格往返不丢数据
  const linkAndTable = '查看 [参考文档](https://example.com/a?x=1&y=2)\n\n| 列1 | 列2 |\n| --- | --- |\n| a | b |';
  const doc2 = mgr.parse(linkAndTable);
  assert.equal(tidyMarkdown(mgr.serialize(doc2)), linkAndTable);

  // 代码块、行内代码、URL 与未闭合星号不被误伤
  const safeMd = '行内 `是**“字面”**啊` 与 [链接](https://example.com/a**“b”**c) 和 2 * 3 * 4\n\n```ts\nconst s = "是**“代码”**啊";\n```';
  assert.equal(prepareCjkMarkdown(safeMd).sentinel, '', '代码块、行内代码与 URL 内星号不得误加哨兵');

  // 实时输入规则：紧贴中文生效，不误伤下划线标识符和中文算式
  assert.ok(CJK_INPUT_PATTERNS.bold.test('这是**重点**'));
  assert.ok(CJK_INPUT_PATTERNS.strike.test('这是~~旧方案~~'));
  assert.ok(CJK_INPUT_PATTERNS.italic.test('还有*“斜体”*'));
  assert.equal(CJK_INPUT_PATTERNS.italic.test('面积=长*宽*'), false, '中文乘法公式不误触斜体');
  assert.equal(CJK_INPUT_PATTERNS.italic.test('总价=单价*（1+税率）*'), false, '中文括号乘法公式不误触斜体');
  assert.equal(CJK_INPUT_PATTERNS.italic.test('x*(y+z)*'), false, '英文算式不误触斜体');
  assert.equal(CJK_INPUT_PATTERNS.bold.test('x**(y+z)**'), false, '英文幂运算不误触加粗');
  assert.doesNotMatch(src, /\\b__|match:\\s*\/[^/]*_[^/]*\//u, 'CjkMarkdownInput 不再放宽下划线避免误伤 在__init__ 和 删掉_tmp_');

  // 表格预览解析
  assert.deepEqual(parseMarkdownTablePreview('| 列1 | 列2 |\n| --- | --- |\n| a | b |'), { headers: ['列1', '列2'], rows: [['a', 'b']] });

  // RichText 接线守卫：保留链接、表格、中文输入规则、纯文本回退与 Shift+Enter 键码
  assert.match(src, /link:\s*\{\s*openOnClick:\s*false/u, 'RichText 须启用只读链接避免切源码丢 URL');
  assert.match(src, /export const MarkdownTable = Node\.create/u, 'RichText 须注册 MarkdownTable 防止表格清空');
  assert.match(src, /export const CjkMarkdownInput = Extension\.create/u, 'RichText 须注册中文实时 Markdown 输入规则');
  assert.match(src, /looksLikeMarkdown\(plain\)/u, 'RichText 粘贴纯文本须支持 Markdown 解析');
  assert.match(src, /改为纯文本/u, 'Markdown 粘贴后提供一键改为纯文本回退');
  assert.match(src, /keyCode:\s*13,\s*which:\s*13/u, 'Shift+Enter 合成 Enter 事件须携带 keyCode/which 13');
});

test('looksLikeMarkdown 拒绝 git diff、shell 注释脚本、YAML、Javadoc、日志与缩进代码，保留真 Markdown', () => {
  const nonMarkdown = [
    '普通一句自然语言，没有格式',
    'diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1,3 +1,3 @@\n-old line\n+new line',
    '# 部署脚本\ncd /app && npm run build\n# 重启服务\nsystemctl restart app',
    'services:\n  web:\n    image: nginx:1.25\n    ports:\n      - "8080:80"\n    environment:\n      - NODE_ENV=production',
    '/**\n * 处理用户请求\n * @param id 用户标识\n */',
    '2026-12-07 10:00:01 INFO worker started\n2026-12-07 10:00:02 ERROR failed on `token` check\n2026-12-07 10:00:03 WARN retry 1',
    'def __init__(self, x):\n    self._val = x\n    # setup\n    return None',
    '    - indented four spaces not a top list\n    - another line',
    '-     five spaces after dash',
  ];
  for (const sample of nonMarkdown) {
    assert.equal(looksLikeMarkdown(sample), false, `不应把代码/日志误判为 Markdown：\n${sample}`);
  }

  const realMarkdown = [
    '## 标题\n\n- 项一\n- 项二',
    '这是**“加粗”**和 `code`',
    '- [x] 已完成\n- [ ] 待处理',
    '| 列1 | 列2 |\n| --- | --- |\n| a | b |',
    '```ts\nconst x = 1;\n```',
    '参考 [文档](https://example.com)',
  ];
  for (const sample of realMarkdown) {
    assert.equal(looksLikeMarkdown(sample), true, `真 Markdown 应识别：\n${sample}`);
  }
});

test('长文本与对抗输入在毫秒级完成，不发生 O(n^2) 主线程卡顿', () => {
  const cases = [
    ['45KB glob 列表', Array.from({ length: 1200 }, (_, i) => `file_${i}_*.log *glob*`).join('\n')],
    ['对抗未闭合星号', `${'a*'.repeat(3000)} ${'b**'.repeat(3000)}`],
    ['2000 行无空行代码', Array.from({ length: 2000 }, (_, i) => `int *p${i} = a * (b + ${i}); // **note**`).join('\n')],
    ['100KB 竖线长行', `|${'a|'.repeat(25_000)}`],
    ['20000 行日志', Array.from({ length: 20_000 }, (_, i) => `line ${i}: ok`).join('\n')],
  ];
  for (const [label, input] of cases) {
    const t0 = performance.now();
    prepareCjkMarkdown(input);
    looksLikeMarkdown(input);
    const elapsed = performance.now() - t0;
    assert.ok(elapsed < 300, `${label} 耗时 ${elapsed.toFixed(1)}ms，超过 300ms 预算`);
  }
});

test('conversation-c.css @layer ui 保留旧过程说明行内代码/加粗字重、正文 13px 中性行内代码与嵌套任务列表缩进', () => {
  const css = readFileSync(new URL('../client/src/cv/conversation-c.css', import.meta.url), 'utf8');
  const root = postcss.parse(css);
  const declsOf = (selectorExact) => {
    const out = new Map();
    root.walkRules((rule) => {
      if (rule.selectors.some((s) => s.trim() === selectorExact)) {
        rule.walkDecls((d) => out.set(d.prop, d.value));
      }
    });
    return out;
  };

  const mdCode = declsOf('.cv .mdans :not(pre) > code');
  assert.equal(mdCode.get('font-size'), '13px', '正文行内代码应使用 13px 整数刻度中性等宽字');
  assert.equal(mdCode.get('color'), 'inherit', '正文行内代码应跟随正文色，不再借用蓝色');
  assert.equal(mdCode.get('border'), '0', '正文行内代码去掉厚描边');

  const psStrong = declsOf('.cv .conv .ps-ch-md .mdans strong');
  assert.equal(psStrong.get('font-weight'), '500', '旧过程说明小字加粗应降回 500');

  const psCode = declsOf('.cv .conv .ps-ch-md .mdans :not(pre) > code');
  assert.equal(psCode.get('font-size'), '12px', '旧过程说明行内代码恢复 12px');
  assert.equal(psCode.get('color'), 'var(--t2)', '旧过程说明行内代码恢复 --t2');
  assert.ok(psCode.get('border')?.includes('var(--line)'), '旧过程说明行内代码恢复浅描边');

  const topTaskInConv = declsOf('.cv .conv .mdans ul.contains-task-list');
  assert.equal(topTaskInConv.get('padding-left'), '4px', '对话区顶层任务列表应覆盖通用 ul 的 20px，保持 4px 左内边距');

  const nestedTask = declsOf('.cv .conv .mdans ul.contains-task-list ul.contains-task-list');
  assert.equal(nestedTask.get('padding-left'), '20px', '嵌套任务列表应保留 20px 左缩进');

  const tiptapNestedTask = declsOf('.cv .cp-rich ul[data-type="taskList"] ul[data-type="taskList"]');
  assert.equal(tiptapNestedTask.get('padding-left'), '20px', '富文本嵌套任务列表应保留 20px 左缩进');
});

// T789（用户截图 T774）：发完一段多行长消息，输入框清空了却还卡在近半屏高。Composer 在 useLayoutEffect 里按编辑区的 scrollHeight 定高；
// RichText 把外面换的字（发出后清空、换话题的草稿）写进编辑器要早于它，才量得到新字的高。React 先跑子组件的 layout effect、再跑父组件的，
// 所有 layout effect 跑完才跑 useEffect：所以这一步必须是 RichText 里的 useLayoutEffect，RichText 必须是 Composer 画出来的子组件
/** 包住 marker 的那个 hook 叫什么（marker 前面最近的 useEffect( / useLayoutEffect(） */
const hookAround = (code, marker) => {
  const at = code.indexOf(marker);
  assert.ok(at > 0, `找不到 ${marker}`);
  const before = code.slice(0, at);
  const eff = before.lastIndexOf('useEffect(');
  const lay = before.lastIndexOf('useLayoutEffect(');
  return lay > eff ? 'useLayoutEffect' : 'useEffect';
};
test('外面换的字先写进编辑器；输入框不钉死高度（T1081）：发出后清空，输入框自己回到一行高', () => {
  assert.equal(hookAround(src, 'editor.commands.setContent(value'), 'useLayoutEffect', 'RichText 同步外部 value 要在 layout effect 里');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  // 以前每个按键把编辑区高度量出来写死在 style.height 上（T789 清空后卡在半屏高）；现在只设上限，编辑区随内容自己长高、清空就缩回
  assert.doesNotMatch(composer, /el\.style\.height = `\$\{Math\.min\(el\.scrollHeight/u);
  assert.match(composer, /el\.style\.maxHeight = `\$\{max\}px`;/u);
  assert.match(composer, /if \(liveRich \|\| fieldSizing\) el\.style\.height = '';/u);
  assert.match(composer, /\}, \[big, desktop, mode, liveRich, room, att\.items\.length, richReady\]\);/u, '上限不随每个按键重算');
  assert.match(composer, /<RichLazy\b/u, '编辑器按需加载，仍是 Composer 画出来的子组件');
});

test('电脑第一次点输入框不丢焦点（T1253）：编辑器挂上以后才建，加载期间文本框留在原处，挂好再把焦点接过去', () => {
  // 渲染时就建（immediatelyRender: true）的编辑器会被 useEditor 在 1ms 后当成没挂上销毁：Suspense 显出来那一轮渲染被切片时正好赶上，
  // 后面再碰就报 view 不可用、commands 读不到，整块退回文本框，第一次点进来的焦点和打的字都丢了
  assert.match(src, /immediatelyRender: false/u);
  assert.doesNotMatch(src, /immediatelyRender: true/u);
  assert.match(src, /cb\.current\.onShown\?\.\(\)/u, '编辑器建好、挂进页面才告诉外面');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(composer, /fallback=\{textArea\}/u, '不再拿另一个文本框当占位（换了元素，焦点就丢）');
  assert.match(composer, /\{liveRich \? null : textArea\}/u, '文本框在第一格，编辑器挂好前一直是同一个元素');
  assert.match(composer, /hidden=\{!richLive\}/u, '编辑器挂好前藏着');
  assert.match(composer, /document\.activeElement === localRef\.current\) focusRich\.current = true/u, '文本框有焦点才接过去，不抢别处的焦点');
});

test('连续快速发送走命令式 clear/setValue：同步清空并取消 150ms 节流定时器，不依赖 value 回弹', () => {
  assert.match(src, /clear:\s*\(\)\s*=>\s*void/u, 'EditHandle 暴露 clear 命令');
  assert.match(src, /setValue:\s*\(md:\s*string\)\s*=>\s*void/u, 'EditHandle 暴露 setValue 命令');
  assert.match(src, /clear:\s*\(\)\s*=>\s*\{[\s\S]*?cancelTimer\(\)[\s\S]*?ed\.commands\.clearContent\(true\)/u, 'clear 同步调用 clearContent(true) 并取消待执行节流定时器');
  assert.match(src, /setValue:\s*\(md:\s*string\)\s*=>\s*\{[\s\S]*?cancelTimer\(\)/u, 'setValue 取消节流定时器并写入内容');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.match(composer, /rich\.current\?\.clear\(\)/u, 'Composer 清空直接调命令式 clear()');
  assert.match(composer, /rich\.current\?\.setValue\(v\)/u, 'Composer 外部填入直接调命令式 setValue()');
  const conv = readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(conv, /input\.current\.setValue\(text\)/u, '排队草稿填入输入框走命令通道');
  const route = readFileSync(new URL('../client/src/cv/useConvRoute.tsx', import.meta.url), 'utf8');
  assert.match(route, /input\.current\.setValue\(v\)/u, '移出点名胶囊改写输入框走命令通道');
});

test('二轮补修 #9：tidyMarkdown 保护段首不完整 HTML 开头与含 & 的标签属性，后续段落不被吞为原样 HTML 块', async () => {
  const { unified } = await import('unified');
  const { default: remarkParse } = await import('remark-parse');
  const { default: remarkGfm } = await import('remark-gfm');
  const proc = unified().use(remarkParse).use(remarkGfm);

  const textOf = (n) => n.value ?? (n.children || []).map(textOf).join('');
  const collectType = (n, type, out = []) => {
    if (n.type === type) out.push(textOf(n));
    for (const c of n.children || []) collectType(c, type, out);
    return out;
  };

  const openers = [
    '&lt;script type="text/javascript"\n\n后续**粗**',
    '&lt;!-- 未闭合注释\n\n后续**粗**',
    '&lt;?php echo 1\n\n后续**粗**',
    '&lt;!DOCTYPE html\n\n后续**粗**',
    '&lt;div class="card"\n\n后续**粗**',
    '&lt;p 没闭合的段落标签\n\n后续**粗**',
    '- &lt;script src="a.js"\n\n后续**粗**',
  ];
  for (const raw of openers) {
    const out = tidyMarkdown(raw);
    assert.ok(out.includes('&lt;'), `不完整 HTML 开头必须保留 &lt; 转义：${out}`);
    const ast = proc.parse(out);
    assert.deepEqual(collectType(ast, 'html'), [], `不得在 remark AST 中生成 raw html 块：${out}`);
    assert.deepEqual(collectType(ast, 'strong'), ['粗'], `后续段落 **粗** 必须正常解析为加粗：${out}`);
  }

  // 含 & 的链接标签属性同样保护 &lt; 不变成 raw html
  const hrefTag = tidyMarkdown('&lt;a href="/x?a=1&amp;b=2"&gt;点我&lt;/a&gt;\n\n后一句**重点**');
  assert.ok(hrefTag.startsWith('&lt;a '), `含 & 的标签开头须保留 &lt; 转义：${hrefTag}`);
  const hrefAst = proc.parse(hrefTag);
  assert.deepEqual(collectType(hrefAst, 'html'), []);
  assert.deepEqual(collectType(hrefAst, 'strong'), ['重点']);

  // 合法比较符与算式不受影响
  assert.equal(tidyMarkdown('x &lt; 10 &amp;&amp; y &gt;= 0 且延迟 &lt; 5ms'), 'x < 10 && y >= 0 且延迟 < 5ms');

  // 对抗输入：一万个未闭合 <!-- 保持线性耗时
  const t0 = performance.now();
  const stress = tidyMarkdown('&lt;!-- '.repeat(10_000));
  const elapsed = performance.now() - t0;
  assert.ok(stress.startsWith('&lt;!-- '));
  assert.ok(elapsed < 100, `10000 个未闭合注释耗时 ${elapsed.toFixed(1)}ms，超过 100ms 预算`);
});

test('二轮补修 #10A：RichText 粘贴 Markdown 前切断历史分组，「改为纯文本」只还原本次粘贴绝不吞掉 500ms 内刚打的字', async () => {
  const { Schema } = await import('@tiptap/pm/model');
  const { EditorState, TextSelection } = await import('@tiptap/pm/state');
  const { history, undo } = await import('@tiptap/pm/history');

  const schema = new Schema({
    nodes: {
      doc: { content: 'block+' },
      paragraph: { group: 'block', content: 'inline*', toDOM: () => ['p', 0] },
      heading: { group: 'block', content: 'inline*', attrs: { level: { default: 2 } }, toDOM: () => ['h2', 0] },
      text: { group: 'inline' },
    },
    marks: {
      bold: { toDOM: () => ['strong', 0] },
    },
  });

  const jsonToNodes = (input) => {
    const list = Array.isArray(input) ? input : [input];
    return list.map((item) => schema.nodeFromJSON(item));
  };

  let state = EditorState.create({
    schema,
    doc: schema.nodeFromJSON({ type: 'doc', content: [{ type: 'paragraph' }] }),
    plugins: [history({ newGroupDelay: 500 })],
  });

  const ed = {
    get isEmpty() {
      return state.doc.textContent.length === 0;
    },
    get state() {
      return state;
    },
    view: {
      dispatch(tr) {
        state = state.apply(tr);
      },
    },
    commands: {
      setContent(docJson) {
        const nextDoc = schema.nodeFromJSON(docJson);
        const tr = state.tr.replaceWith(0, state.doc.content.size, nextDoc.content);
        state = state.apply(tr);
        return true;
      },
      insertContent(content) {
        const nodes = jsonToNodes(content);
        let tr = state.tr;
        if (nodes.every((n) => n.isInline)) {
          tr = tr.replaceSelectionWith(nodes[0], false);
          for (let i = 1; i < nodes.length; i += 1) {
            tr = tr.insert(tr.selection.from, nodes[i]);
          }
        } else {
          const pos = tr.selection.from;
          const insertAt = tr.doc.resolve(pos).after(1);
          tr = tr.insert(insertAt, nodes);
          tr = tr.setSelection(TextSelection.near(tr.doc.resolve(Math.min(insertAt + 1, tr.doc.content.size))));
        }
        state = state.apply(tr);
        return true;
      },
      focus() {
        return true;
      },
      undo() {
        return undo(state, (tr) => {
          state = state.apply(tr);
        });
      },
    },
  };

  // 1. 用户在编辑器内先打入“日志：”，紧接着（< 500ms 同一撤销窗口内）粘贴 Markdown
  ed.view.dispatch(ed.state.tr.insertText('日志：'));
  assert.equal(ed.state.doc.textContent, '日志：');

  const parsed = {
    type: 'doc',
    content: [
      { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: '小结' }] },
      { type: 'paragraph', content: [{ type: 'text', text: '重点', marks: [{ type: 'bold' }] }] },
    ],
  };
  const plain = '## 小结\n**重点**';
  const snap = applyMarkdownPaste(ed, parsed, plain);
  assert.ok(snap);
  assert.equal(snap.wasEmptyBefore, false);
  assert.equal(ed.state.doc.childCount, 3);
  assert.equal(ed.state.doc.child(0).textContent, '日志：');

  // 2. 立即点「改为纯文本」：必须保留粘贴前刚打的“日志：”，只把粘贴段还原成纯文本
  const res = revertMarkdownPasteToPlain(ed, snap);
  assert.equal(res, 'reverted');
  assert.equal(ed.state.doc.child(0).textContent, '日志：', '改为纯文本绝不能连带删掉粘贴前 500ms 内刚打的字');
  assert.equal(ed.state.doc.child(1).textContent, '## 小结');
  assert.equal(ed.state.doc.child(2).textContent, '**重点**');

  // 3. 之后再按一次 Ctrl+Z：只撤回刚才回填的纯文本，依然保留“日志：”
  ed.commands.undo();
  assert.equal(ed.state.doc.textContent, '日志：', '纯文本回填后单独撤销依然保留粘贴前原文');

  // 4. 用户若已继续编辑，点旧 toast「改为纯文本」应安全返回 edited 不破坏新内容
  const snap2 = applyMarkdownPaste(ed, { type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'text', text: '重点', marks: [{ type: 'bold' }] }] }] }, '**重点**');
  assert.ok(snap2);
  ed.view.dispatch(ed.state.tr.insertText('，补充'));
  assert.equal(revertMarkdownPasteToPlain(ed, snap2), 'edited');
  assert.ok(ed.state.doc.textContent.includes('，补充'));

  // RichText 接线守卫
  assert.match(src, /applyMarkdownPaste\(/u);
  assert.match(src, /revertMarkdownPasteToPlain\(/u);
});

test('二轮补修 #10B：looksLikeMarkdown 不再误排除 4 空格嵌套列表、常规说明正文、日期变更日志与大段空行', () => {
  const shouldRecognize = [
    '- 父项\n    - 子项一\n    - 子项二',
    '1. 第一步\n    - 子步骤 A\n    - 子步骤 B',
    '- 要点一\n\n    这是 4 空格缩进的列表续段',
    '# Plan\ngo to next step',
    '# Checklist\nmake sure all checks pass',
    '# Files\nsee src/a/b and docs/c',
    '## 注意\nWarning: 仅限内网访问\nInfo: 默认关闭',
    '## 更新记录\n2026-12-07 10:00 修复分屏焦点\n2026-12-07 11:00 补充单测',
    '## 用法\nExample:\n  - name: demo',
  ];
  for (const sample of shouldRecognize) {
    assert.equal(looksLikeMarkdown(sample), true, `正常 Markdown 不应被误排除：\n${sample}`);
  }

  // 48KB 连续尾部空行线性耗时（无 O(n^2) 尾部回溯正则）
  const hugeTrailingBlanks = `## 标题\n\n- 项一${'\n   '.repeat(12_000)}`;
  const t0 = performance.now();
  assert.equal(looksLikeMarkdown(hugeTrailingBlanks), true);
  const elapsed = performance.now() - t0;
  assert.ok(elapsed < 100, `48KB 连续尾部空行耗时 ${elapsed.toFixed(1)}ms，超过 100ms 预算`);
});

test('真实 TipTap 3 insertContentAt：含互斥/重复 mark、空容器、顶层图片与综合 Markdown 在空框和非空框全光标位置完整粘贴且可还原纯文本', async () => {
  const { commands: tiptapCommands, getSchema, Node } = await import('@tiptap/core');
  const { default: StarterKit } = await import('@tiptap/starter-kit');
  const { MarkdownManager } = await import('@tiptap/markdown');
  const { TaskItem, TaskList } = await import('@tiptap/extension-list');
  const { EditorState, TextSelection } = await import('@tiptap/pm/state');
  const { history, undo } = await import('@tiptap/pm/history');

  const TableNode = Node.create({
    name: 'markdownTable',
    group: 'block',
    atom: true,
    addAttributes: () => ({ raw: { default: '' } }),
    markdownTokenName: 'table',
    parseMarkdown: (t) => ({ type: 'markdownTable', attrs: { raw: String(t.raw || '').trim() } }),
    renderMarkdown: (n) => String(n.attrs?.raw || ''),
  });
  const RichKit = StarterKit.extend({
    addExtensions() {
      return (this.parent?.() ?? []).map((ext) => (ext.name === 'code' ? ext.extend({ excludes: 'code' }) : ext));
    },
  });

  const buildEditorEnv = (useRichKit) => {
    const extensions = [
      (useRichKit ? RichKit : StarterKit).configure({
        link: { openOnClick: false, autolink: false, linkOnPaste: false },
        underline: false,
      }),
      TaskList,
      TaskItem.configure({ nested: true }),
      TableNode,
    ];
    const schema = getSchema(extensions);
    const mgr = new MarkdownManager({ extensions, indentation: { style: 'space', size: 2 } });
    const parse = (md) => {
      const p = prepareCjkMarkdown(md);
      const raw = mgr.parse(p.text);
      return p.sentinel ? stripSentinelFromTiptapDoc(raw, p.sentinel) : raw;
    };
    const createEditor = (initDoc, selFrom, selTo) => {
      let state = EditorState.create({
        schema,
        doc: initDoc ? schema.nodeFromJSON(initDoc) : undefined,
        plugins: [history({ newGroupDelay: 500 })],
      });
      if (selFrom !== undefined) {
        state = state.apply(state.tr.setSelection(TextSelection.create(state.doc, selFrom, selTo ?? selFrom)));
      }
      const fakeEditor = {
        schema,
        options: { parseOptions: {}, enableContentCheck: false, emitContentError: false },
        emit() {},
        storage: {},
      };
      return {
        get isEmpty() {
          return state.doc.textContent.length === 0
            && state.doc.childCount === 1
            && state.doc.firstChild?.type.name === 'paragraph';
        },
        get state() { return state; },
        view: {
          dispatch(tr) { state = state.apply(tr); },
        },
        commands: {
          setContent(content) {
            const tr = state.tr;
            const ok = tiptapCommands.setContent(content)({ editor: fakeEditor, tr, dispatch: () => {}, commands: {} });
            if (ok) state = state.apply(tr);
            return ok;
          },
          insertContent(content) {
            const tr = state.tr;
            const ok = tiptapCommands.insertContentAt({ from: tr.selection.from, to: tr.selection.to }, content)({
              editor: fakeEditor,
              tr,
              dispatch: () => {},
              commands: {},
            });
            if (ok) state = state.apply(tr);
            return ok;
          },
          focus(pos) {
            if (pos === 'end') state = state.apply(state.tr.setSelection(TextSelection.atEnd(state.doc)));
            return true;
          },
          undo() {
            return undo(state, (tr) => { state = state.apply(tr); });
          },
        },
      };
    };
    return { schema, mgr, parse, createEditor };
  };

  const trickySamples = [
    ['加粗含行内代码', '**先改 `richPaste.ts` 里的逻辑**'],
    ['斜体含行内代码', '*注意 `code` 写法*'],
    ['删除线含行内代码', '~~旧的 `foo()` 写法~~'],
    ['链接含行内代码', '查看 [`RichText.tsx`](https://example.com/RichText.tsx) 文件'],
    ['重复加粗', '****重复加粗****'],
    ['嵌套链接', '[外层 [内层](https://a.example)](https://b.example)'],
    ['空引用', '> '],
    ['空有序列表项', '1. \n2. 第二项'],
    ['空任务清单项', '- [ ] \n- [x] 已完成'],
    ['独立图片裸文本', '![结构图](https://example.com/fig.png)'],
    [
      '综合助手回复',
      '**已定位根因：`richPaste.ts` 缺清洗。**\n\n### 核心明细\n\n- 查看 [`RichText.tsx`](https://example.com/r) 粘贴入口\n- 覆盖空框与非空框\n\n| 场景 | 结果 |\n| --- | --- |\n| 空框 | 通过 |\n| 非空框 | 通过 |\n\n```ts\nconst ok = true;\n```\n\n> 详见说明',
    ],
  ];

  // 默认 StarterKit（code.excludes='_'）与 RichStarterKit（code.excludes='code'）两条链路都必须通过 node.check()
  for (const useRichKit of [false, true]) {
    const { schema, mgr, parse, createEditor } = buildEditorEnv(useRichKit);
    for (const [label, md] of trickySamples) {
      const parsed = parse(md);
      const clean = sanitizeTiptapDoc(parsed, schema);
      schema.nodeFromJSON(clean).check();

      const singlePara = { type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'text', text: '前面后面' }] }] };
      const twoParas = {
        type: 'doc',
        content: [
          { type: 'paragraph', content: [{ type: 'text', text: '第一段文字' }] },
          { type: 'paragraph', content: [{ type: 'text', text: '第二段文字' }] },
        ],
      };
      const placements = [
        ['空框', null, undefined, undefined],
        ['行首', singlePara, 1, 1],
        ['行中', singlePara, 3, 3],
        ['行尾', singlePara, 5, 5],
        ['选中替换', singlePara, 2, 4],
        ['跨段替换', twoParas, 3, 10],
      ];

      for (const [posLabel, initDoc, from, to] of placements) {
        const ed = createEditor(initDoc, from, to);
        const beforeText = ed.state.doc.textContent;
        const snap = applyMarkdownPaste(ed, parsed, md);
        assert.ok(snap, `${useRichKit ? 'RichKit' : 'DefaultKit'} ${label} @ ${posLabel} 必须成功返回快照`);
        ed.state.doc.check();
        const afterMd = tidyMarkdown(mgr.serialize(ed.state.doc.toJSON()));
        if (posLabel === '行首') assert.ok(afterMd.includes('前面后面'), `${label} 行首粘贴不得丢原正文`);
        if (posLabel === '行中') {
          assert.ok(afterMd.includes('前面') && afterMd.includes('后面'), `${label} 行中粘贴须保留前后正文`);
        }
        if (posLabel === '行尾') assert.ok(afterMd.includes('前面后面'), `${label} 行尾粘贴不得丢原正文`);
        if (posLabel === '选中替换') {
          assert.ok(afterMd.includes('前') && afterMd.includes('面') && !afterMd.includes('面后'), `${label} 选中替换须只替选区`);
        }
        if (posLabel === '跨段替换') {
          assert.ok(afterMd.includes('第一') && afterMd.includes('段文字'), `${label} 跨段替换须保留选区外前后文`);
        }
        if (useRichKit && label === '综合助手回复' && posLabel === '行尾') {
          assert.ok(afterMd.includes('**已定位根因：`richPaste.ts` 缺清洗。**'), 'RichKit 须无损保留加粗内行内代码');
          assert.ok(afterMd.includes('[`RichText.tsx`](https://example.com/r)'), 'RichKit 须无损保留链接内行内代码');
          assert.ok(afterMd.includes('### 核心明细') && afterMd.includes('| 场景 | 结果 |') && afterMd.includes('```ts') && afterMd.includes('> 详见说明'));
        }

        // 「改为纯文本」与后续 Ctrl+Z 撤销隔离
        assert.equal(revertMarkdownPasteToPlain(ed, snap), 'reverted', `${label} @ ${posLabel} 改为纯文本须成功`);
        ed.state.doc.check();
        ed.commands.undo();
        if (posLabel !== '空框') {
          assert.equal(ed.state.doc.textContent, beforeText, `${label} @ ${posLabel} 撤销纯文本后须完整回到粘贴前正文`);
        }
      }
    }
  }
});

test('applyMarkdownPaste 失败或文档未变时返回 null 且 RichText 仅在写入确认后才 e.preventDefault()', async () => {
  const { Schema } = await import('@tiptap/pm/model');
  const { EditorState } = await import('@tiptap/pm/state');
  const schema = new Schema({
    nodes: {
      doc: { content: 'block+' },
      paragraph: { group: 'block', content: 'inline*', toDOM: () => ['p', 0] },
      text: { group: 'inline' },
    },
  });
  const baseState = EditorState.create({
    schema,
    doc: schema.nodeFromJSON({ type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'text', text: '已有内容' }] }] }),
  });

  const makeFailingEditor = (insertImpl) => ({
    isEmpty: false,
    state: baseState,
    view: { dispatch() {} },
    commands: {
      setContent: () => false,
      insertContent: insertImpl,
      focus: () => true,
      undo: () => true,
    },
  });

  const parsed = { type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'text', text: '新内容' }] }] };
  assert.equal(applyMarkdownPaste(makeFailingEditor(() => false), parsed, '新内容'), null, 'insertContent 返回 false 须返回 null');
  assert.equal(applyMarkdownPaste(makeFailingEditor(() => true), parsed, '新内容'), null, '文档未实际变化时须返回 null');
  assert.equal(
    applyMarkdownPaste(makeFailingEditor(() => { throw new RangeError('boom'); }), parsed, '新内容'),
    null,
    'insertContent 抛错时须捕获并返回 null 以便回退原生粘贴',
  );
  assert.equal(
    applyMarkdownPaste(makeFailingEditor(() => true), { type: 'doc', content: [{ type: 'text', text: '' }] }, ''),
    null,
    '清洗后无有效块时须返回 null',
  );

  // RichText 接线守卫：先确认 applyMarkdownPaste 成功再调用 e.preventDefault()，并启用 RichStarterKit 与 sanitizeTiptapDoc
  const applyAt = src.indexOf('const pasteSnap = applyMarkdownPaste(ed, parsed, plain);');
  const guardAt = src.indexOf('if (!pasteSnap) return false;', applyAt);
  const preventAt = src.indexOf('e.preventDefault();', guardAt);
  assert.ok(applyAt > 0 && guardAt > applyAt && preventAt > guardAt, 'RichText 必须在确认 applyMarkdownPaste 写入成功后再 e.preventDefault()');
  assert.match(src, /const RichStarterKit = StarterKit\.extend\(/u, 'RichText 须通过 RichStarterKit 放开 code mark 互斥');
  assert.match(src, /excludes:\s*'code'/u, 'code mark 须仅排斥自身重复，允许与加粗/链接等共存');
  assert.match(src, /sanitizeTiptapDoc\(/u, 'CjkMarkdown 解析出口须统一按 Schema 清洗');
});

test('richPaste：createCheckedNode 两次校验均失败丢节点时，整体返回 null 回退纯文本粘贴', async () => {
  const { Schema } = await import('@tiptap/pm/model');
  const { EditorState } = await import('@tiptap/pm/state');
  const strictSchema = new Schema({
    nodes: {
      doc: { content: 'block+' },
      paragraph: { group: 'block', content: 'inline*', toDOM: () => ['p', 0] },
      // 必填字符串属性且无默认值：若 attrs 缺失，两次 createAndFill + check() 都会校验失败返回 null
      strictCard: { group: 'block', atom: true, attrs: { reqId: { validate: 'string' } }, toDOM: () => ['div', 0] },
      text: { group: 'inline' },
    },
  });
  const badParsed = {
    type: 'doc',
    content: [
      { type: 'paragraph', content: [{ type: 'text', text: '正常段落一' }] },
      { type: 'strictCard', attrs: {} },
      { type: 'paragraph', content: [{ type: 'text', text: '正常段落二' }] },
    ],
  };
  const rep = sanitizeTiptapDocWithReport(badParsed, strictSchema);
  assert.equal(rep.dropped, true, '节点两次校验均失败被丢弃时必须上报 dropped=true');

  const initState = EditorState.create({
    schema: strictSchema,
    doc: strictSchema.nodeFromJSON({ type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'text', text: '已有内容' }] }] }),
  });
  let insertCalled = false;
  const fakeEd = {
    isEmpty: false,
    state: initState,
    view: { dispatch() {} },
    commands: {
      setContent: () => true,
      insertContent: () => { insertCalled = true; return true; },
      focus: () => true,
      undo: () => true,
    },
  };
  assert.equal(applyMarkdownPaste(fakeEd, badParsed, '正常段落一\n丢失卡片原文\n正常段落二'), null, '清洗丢节点时必须整体返回 null 回退原生纯文本粘贴');
  assert.equal(insertCalled, false, '回退纯文本时不得部分写入截断后的富文本');
});
