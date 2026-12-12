// 输入框的 Markdown 编辑（T616）：列表续行、Tab 缩进。跑：npm run test:composer
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as C from '../client/src/cv/composerText.ts';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

/** 光标用 | 标出 */
const at = (s) => ({ value: s.replace('|', ''), pos: s.indexOf('|') });
const show = (r) => (r ? r.value.slice(0, r.start) + '|' + r.value.slice(r.start) : null);
const enter = (s) => { const { value, pos } = at(s); return show(C.listEnter(value, pos, pos)); };
const tab = (s, out = false) => { const { value, pos } = at(s); return show(C.listIndent(value, pos, pos, out)); };

test('无序列表续行', () => {
  assert.equal(enter('- 一|'), '- 一\n- |');
  assert.equal(enter('* 一|'), '* 一\n* |');
  assert.equal(enter('  - 子|'), '  - 子\n  - |');
});

test('有序列表编号加一', () => {
  assert.equal(enter('1. 一|'), '1. 一\n2. |');
  assert.equal(enter('9) 九|'), '9) 九\n10) |');
});

test('勾选框续成空的', () => {
  assert.equal(enter('- [x] 做完|'), '- [x] 做完\n- [ ] |');
});

test('行中间按 Enter 把后半段带到下一项', () => {
  assert.equal(enter('- 前|后'), '- 前\n- |后');
});

test('空项再按 Enter 结束列表', () => {
  assert.equal(enter('- 一\n- |'), '- 一\n|');
  assert.equal(enter('1. 一\n2. |\n'), '1. 一\n|\n');
});

test('不是列表、或光标在符号里，交给浏览器', () => {
  assert.equal(enter('普通一句|'), null);
  assert.equal(enter('-|- 一'), null);
  assert.equal(enter('-不是列表|'), null);
});

test('Tab 缩进到上一项的内容开头，Shift+Tab 退回', () => {
  assert.equal(tab('- 一\n- |二'), '- 一\n  - |二');
  assert.equal(tab('1. 一\n2. |二'), '1. 一\n   2. |二');
  assert.equal(tab('- 一\n  - |二', true), '- 一\n- |二');
  assert.equal(tab('- 一\n    - |二', true), '- 一\n- |二');
});

test('第一项、或不是列表时 Tab 不处理', () => {
  assert.equal(tab('- |一'), null);
  assert.equal(tab('文字|'), null);
  assert.equal(tab('- |一', true), null);
});

test('选中几行一起缩进', () => {
  const v = '- 一\n- 二\n- 三';
  const r = C.listIndent(v, v.indexOf('二'), v.length, false);
  assert.equal(r.value, '- 一\n  - 二\n  - 三');
  assert.equal(r.end, r.value.length);
});

// T761：和飞书聊天一样，收着时 Enter 发送、Shift / Ctrl / ⌘ / Alt + Enter 换行；放大后（和触屏手机上）几种 Enter 都换行
const key = (mods = '', extra = {}) => ({
  key: 'Enter', shiftKey: mods.includes('s'), ctrlKey: mods.includes('c'), metaKey: mods.includes('m'), altKey: mods.includes('a'), ...extra,
});
test('收着时 Enter 发送，未开排队时带修饰键的 Enter 换行', () => {
  assert.equal(C.enterAction(key(), true), 'send');
  for (const m of ['s', 'c', 'm', 'a', 'cs']) assert.equal(C.enterAction(key(m), true), 'break', m);
});
test('开启排队发送后，⌘/Ctrl+Enter 走 queue，Shift/Alt+Enter 仍换行', () => {
  assert.equal(C.enterAction(key(), true, true), 'send');
  assert.equal(C.enterAction(key('m'), true, true), 'queue');
  assert.equal(C.enterAction(key('c'), true, true), 'queue');
  for (const m of ['s', 'a', 'ms', 'cs', 'ma', 'ca']) assert.equal(C.enterAction(key(m), true, true), 'break', m);
});
test('放大后几种 Enter 都换行，不发送也不排队', () => {
  for (const m of ['', 's', 'c', 'm', 'a']) {
    assert.equal(C.enterAction(key(m), false), 'break', m);
    assert.equal(C.enterAction(key(m), false, true), 'break', m);
  }
});
test('组字时的回车、别的键交给编辑器', () => {
  assert.equal(C.enterAction(key('', { isComposing: true }), true), null);
  assert.equal(C.enterAction(key('m', { isComposing: true }), true, true), null);
  assert.equal(C.enterAction(key('', { keyCode: 229 }), true), null);
  assert.equal(C.enterAction({ ...key(), key: 'a' }, true), null);
});
test('源码框里在光标处换行', () => {
  assert.deepEqual(C.lineBreak('ab', 1, 1), { value: 'a\nb', start: 2, end: 2 });
  assert.deepEqual(C.lineBreak('abc', 1, 2), { value: 'a\nc', start: 2, end: 2 });
});

test('提示语、排队键名和文件大小', () => {
  assert.equal(C.ENTER_HINT, 'Enter 发送 · Shift+Enter 换行');
  assert.equal(C.modEnterKey('MacIntel'), '⌘+Enter');
  assert.equal(C.modEnterKey('Win32'), 'Ctrl+Enter');
  assert.equal(C.modEnterKey('Linux x86_64'), 'Ctrl+Enter');
  assert.equal(C.queueEnterHint('⌘+Enter'), 'Enter 补充当前轮 · ⌘+Enter 排到下一轮 · Shift+Enter 换行');
  assert.equal(C.fmtSize(500), '500 B');
  assert.equal(C.fmtSize(12 * 1024), '12 KB');
  assert.equal(C.fmtSize(3.4 * 1024 * 1024), '3.4 MB');
});

test('换占位字真能重画（T952）：TipTap 的 extension.options 每次读是新拷贝，改它不进插件；占位是从 ref 读的函数', () => {
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'RichText.tsx'), 'utf8');
  assert.match(src, /Placeholder\.configure\(\{ placeholder: \(\) => hint\.current \}\)/u);
  assert.match(src, /hint\.current = placeholder;/u);
  assert.doesNotMatch(src, /x\.options\.placeholder = /u);
  assert.match(src, /view\.dispatch\(editor\.state\.tr\)/u);
});

test('设置和侧栏里文字输入框的回车先判中文输入法组字（T1253）：选字的回车不提交、不跳', () => {
  const src = (f) => readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../client/src/cv', f), 'utf8');
  for (const f of ['PathRows.tsx', 'settings/LegacyTabs.tsx', 'settings/ProxyTab.tsx', 'settings/ConfigTab.tsx']) {
    for (const m of src(f).matchAll(/onKeyDown=\{\(e: React\.KeyboardEvent[^)]*\) => \{[^}]*e\.key === 'Enter'[^}]*\}/gu)) {
      assert.match(m[0], /isComposing/u, `${f}：${m[0].slice(0, 80)}`);
    }
  }
  assert.match(src('PathRows.tsx'), /const onKey = \(e: React\.KeyboardEvent\): void => \{ if \(e\.nativeEvent\.isComposing\) return;/u);
  const side = src('Sidebar.tsx');
  assert.match(side, /if \(!composing\.current\) onChange\(v\);/u, '侧栏实时筛树组字时不按拼音抖动');
  assert.match(side, /onCompositionEnd=\{\(e: React\.CompositionEvent<HTMLInputElement>\) => \{\s*composing\.current = false;/u, '组字结束再提交筛选');
  assert.match(side, /if \(e\.key !== 'Enter' \|\| e\.nativeEvent\.isComposing \|\| composing\.current\) return;/u, '侧栏搜索组字时回车不跳转');
});

test('运行中输入框底栏：停止/排队/发送按钮永不收缩换行，左右分栏且窄宽按优先级省略左侧次要信息', async () => {
  const { default: postcss } = await import('postcss');
  const cv = join(dirname(fileURLToPath(import.meta.url)), '../client/src/cv');
  const read = (f) => readFileSync(join(cv, f), 'utf8');
  const declsOf = (file, selector) => {
    const out = {};
    postcss.parse(read(file)).walkRules((r) => {
      if (r.parent?.type === 'atrule' && r.parent.name === 'container') return;
      if (r.selector.split(',').map((s) => s.trim()).includes(selector)) {
        r.each((d) => { if (d.type === 'decl') out[d.prop] = d.value.trim(); });
      }
    });
    return out;
  };

  // 基础按钮不收缩、单行不折行（已迁入 base-shell.css 与 m/conversation.css）
  const stopb = declsOf('base-shell.css', '.cv .stopb');
  assert.equal(stopb.flex, 'none');
  assert.equal(stopb['white-space'], 'nowrap');
  assert.equal(stopb['line-height'], '1');
  assert.equal(declsOf('base-shell.css', '.cv .stopb svg').flex, 'none');
  assert.equal(declsOf('base-shell.css', '.cv .send').flex, 'none');

  // 桌面底栏左右分栏与容器自适应降级
  const compCss = read('composer.css');
  const bar = declsOf('composer.css', '.cv .composer .bar');
  assert.equal(bar['min-width'], '0');
  assert.equal(bar['container-type'], 'inline-size');
  const dLeft = declsOf('composer.css', '.cv .composer .bar .cp-left');
  assert.equal(dLeft.flex, '1 1 0');
  assert.equal(dLeft['min-width'], '0');
  assert.equal(declsOf('composer.css', '.cv .composer .bar .cp-right').flex, 'none');
  assert.equal(declsOf('composer.css', '.cv .cfg').flex, '0 1 auto');
  assert.equal(declsOf('composer.css', '.cv .cfg')['min-width'], '0');
  assert.equal(declsOf('composer.css', '.cv .cp-qbtn').flex, 'none');
  assert.equal(declsOf('composer.css', '.cv .cp-qbtn')['white-space'], 'nowrap');
  assert.equal(declsOf('composer.css', '.cv .cp-chip:empty').display, 'none');
  assert.match(compCss, /\.cv \.composer \.bar:has\(\.cp-chip \.rc\) \.cfg-busy-note\{display:none\}/u);
  assert.match(compCss, /\.cv \.composer \.bar:has\(\.stopb\):has\(\.cp-qbtn\) \.cfg-where\{display:none\}/u);
  assert.match(compCss, /@container composer-bar \(max-width:720px\)\{[\s\S]*?\.cfg-busy-note\{display:none\}/u);
  assert.match(compCss, /@container composer-bar \(max-width:660px\)\{[\s\S]*?\.cp-qkbd\{display:none\}[\s\S]*?\.cp-ctxbar\{display:none\}/u);
  assert.match(compCss, /@container composer-bar \(max-width:560px\)\{[\s\S]*?\.cp-extra\{display:none\}/u);
  assert.match(compCss, /@container composer-bar \(max-width:440px\)\{[\s\S]*?\.cp-right \.cp-ic\{display:none\}/u);

  // 手机两行满宽无字纯图标输入栏（m/conversation.css）：操作组与发送/停止按钮不收缩
  const mconvCss = read('m/conversation.css');
  assert.match(mconvCss, /\.cv\.m \.mcomp \.mcomp-row2\s*\{/u);
  assert.match(mconvCss, /\.cv\.m \.mcomp \.mcomp-right\s*\{[^}]*flex:\s*none/u);
  assert.match(mconvCss, /\.cv\.m \.mcomp \.comp-action\s*\{[^}]*flex:\s*none/u);

  // 组件结构：桌面按 cp-left / cp-right 分组，手机两行输入按 mcomp-tools / mcomp-right 分组
  const compTsx = read('Composer.tsx');
  assert.equal((compTsx.match(/className="cp-left"/gu) || []).length, 1);
  assert.equal((compTsx.match(/className="cp-right"/gu) || []).length, 1);
  assert.equal((compTsx.match(/className="mcomp-tools"/gu) || []).length, 1);
  assert.equal((compTsx.match(/className="mcomp-right"/gu) || []).length, 1);
});

test('纯文本与手机模式粘贴富链接转 Markdown：有效 http/https/mailto 链接保留 URL、拦截脚本协议且不误伤普通粘贴', () => {
  // 1. 飞书文档与网页典型富链接片段（含 StartFragment、嵌套 span、实体与多链接）
  const feishuHtml = [
    '<html><body><!--StartFragment-->',
    '<p>请看 <a href="https://example.feishu.cn/docx/abc123?from=chat&amp;tab=1"><span>架构设计 &amp; 评审</span></a> 和 ',
    '<a href="https://example.com/path_(v2)">参考 [草案]</a></p>',
    '<p>联系 <a href="mailto:dev@example.com">开发组</a></p>',
    '<!--EndFragment--></body></html>',
  ].join('');
  const md = C.htmlLinksToMarkdown(feishuHtml, '请看 架构设计 & 评审 和 参考 [草案]\n联系 开发组');
  assert.equal(
    md,
    '请看 [架构设计 & 评审](https://example.feishu.cn/docx/abc123?from=chat&tab=1) 和 [参考 \\[草案\\]](https://example.com/path_%28v2%29)\n联系 [开发组](mailto:dev@example.com)',
  );

  // 2. 尾反斜杠与内含反斜杠/方括号的链接文字正确转义，避免生成失效的 [文字\](url)
  assert.equal(
    C.htmlLinksToMarkdown('<a href="https://example.com/p">文字\\</a>'),
    '[文字\\\\](https://example.com/p)',
  );
  assert.equal(
    C.htmlLinksToMarkdown('<a href="https://example.com/win">C:\\dir\\[a]\\</a>'),
    '[C:\\\\dir\\\\\\[a\\]\\\\](https://example.com/win)',
  );

  // 3. 拦截脚本与危险协议（javascript / vbscript / data / 控制字符混淆）
  assert.equal(C.htmlLinksToMarkdown('<a href="javascript:alert(1)">点我</a>'), null);
  assert.equal(C.htmlLinksToMarkdown('<a href="java\nscript:alert(1)">点我</a>'), null);
  assert.equal(C.htmlLinksToMarkdown('<a href="data:text/html,<script>alert(1)</script>">载荷</a>'), null);
  assert.equal(C.htmlLinksToMarkdown('<a href="vbscript:msgbox(1)">旧脚本</a>'), null);
  const mixed = C.htmlLinksToMarkdown('<p><a href="javascript:alert(1)">危险文字</a> 与 <a href="https://safe.example/doc">安全文档</a></p>');
  assert.equal(mixed, '危险文字 与 [安全文档](https://safe.example/doc)');

  // 3. 普通纯文本 HTML（无链接）或裸链接（文字与 URL 相同）返回 null，走原生粘贴
  assert.equal(C.htmlLinksToMarkdown('<p>只是普通复制的一段话</p>'), null);
  assert.equal(C.htmlLinksToMarkdown('<a href="https://example.com/a">https://example.com/a</a>'), null);

  // 4. 已经是 Markdown 链接的纯文本（如从代码编辑器复制）不重复套娃
  assert.equal(
    C.htmlLinksToMarkdown(
      '<pre><a href="https://example.com/doc">文档</a></pre>',
      '[文档](https://example.com/doc)',
    ),
    null,
  );

  // 5. applyTextPaste 在选区处写入并准确推进光标
  assert.deepEqual(
    C.applyTextPaste('看这里：旧词。', 4, 6, '[文档](https://example.com)'),
    { value: '看这里：[文档](https://example.com)。', start: 29, end: 29 },
  );

  // 6. Composer.tsx 仅在原生 textarea（纯文本/手机轻量/源码模式）接入富链接粘贴，不动桌面富文本
  const compSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../client/src/cv/Composer.tsx'), 'utf8');
  assert.match(compSrc, /htmlLinksToMarkdown/u, 'Composer.tsx 须在纯文本/手机 textarea onPaste 接入富链接转 Markdown');
  assert.match(compSrc, /applyTextPaste/u, 'Composer.tsx 须在光标/选区处写入转换后的 Markdown 链接');
});
