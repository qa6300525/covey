import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { BR_HTML_RE, remarkHtmlBr } from '../client/src/components/ui/markdown-br.ts';

function renderMd(md) {
  return renderToStaticMarkup(
    React.createElement(ReactMarkdown, { remarkPlugins: [remarkGfm, remarkHtmlBr] }, md),
  );
}

test('table header and cell <br>, <br/>, <br />, <BR> render as line breaks', () => {
  const md = [
    '| 操作 | 优化前短连接<br>总耗时 p50 / p90 | 优化后<br/>Keep-Alive<br />总耗时 |',
    '| --- | --- | --- |',
    '| `win_exec` (`echo hello_t248`) | **粗体<br>换行** | a<BR><br   />b |',
  ].join('\n');

  const html = renderMd(md);
  assert.match(html, /<th>优化前短连接<br\/>\s*总耗时 p50 \/ p90<\/th>/u);
  assert.match(html, /<th>优化后<br\/>\s*Keep-Alive<br\/>\s*总耗时<\/th>/u);
  assert.match(html, /<strong>粗体<br\/>\s*换行<\/strong>/u);
  assert.match(html, /<td>a<br\/>\s*<br\/>\s*b<\/td>/u);
  assert.doesNotMatch(html, /&lt;br\s*\/?&gt;/iu);
});

test('other raw HTML and <br> with attributes remain escaped as plain text', () => {
  const md = [
    '| 场景 | 内容 |',
    '| --- | --- |',
    '| 转义 | <b>bold</b> <script>alert(1)</script> <img src=x onerror=alert(1)> <br onclick="evil()"> </br> |',
    '| 段落 | <div>div</div> |',
  ].join('\n');

  const html = renderMd(md);
  assert.ok(html.includes('&lt;b&gt;bold&lt;/b&gt;'));
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'));
  assert.ok(html.includes('&lt;br onclick=&quot;evil()&quot;&gt;'));
  assert.ok(html.includes('&lt;/br&gt;'));
  assert.ok(html.includes('&lt;div&gt;div&lt;/div&gt;'));
  assert.doesNotMatch(html, /<(?:script|img|b|div|br\b)/iu);
});

test('inline code and fenced code blocks keep literal <br>', () => {
  const md = [
    '| 列 | 值 |',
    '| --- | --- |',
    '| 行内 | `<br>` `<br />` |',
    '',
    '```html',
    '<br>',
    '```',
  ].join('\n');

  const html = renderMd(md);
  assert.ok(html.includes('<code>&lt;br&gt;</code>'));
  assert.ok(html.includes('<code>&lt;br /&gt;</code>'));
  assert.match(html, /<pre><code class="language-html">&lt;br&gt;\n<\/code><\/pre>/u);
  assert.doesNotMatch(html, /<br\/>/u);
});

test('standalone block-level <br> converts safely without raw html injection', () => {
  const html = renderMd('第一段\n\n<br>\n\n第二段');
  assert.match(html, /<p>第一段<\/p>\s*<p><br\/>\s*<\/p>\s*<p>第二段<\/p>/u);
  assert.equal(BR_HTML_RE.test('<br>'), true);
  assert.equal(BR_HTML_RE.test('<br/>'), true);
  assert.equal(BR_HTML_RE.test('<br />'), true);
  assert.equal(BR_HTML_RE.test('<br class="x">'), false);
  assert.equal(BR_HTML_RE.test('</br>'), false);
});

test('markdown.tsx enables remarkHtmlBr without rehype-raw and table.css restores table + inline-code rules', () => {
  const root = path.resolve(import.meta.dirname, '..');
  const mdSrc = fs.readFileSync(path.join(root, 'client/src/components/ui/markdown.tsx'), 'utf8');
  assert.match(mdSrc, /remarkHtmlBr/u);
  assert.doesNotMatch(mdSrc, /rehype-raw|rehypeRaw/u);

  const cssSrc = fs.readFileSync(path.join(root, 'client/src/cv/table.css'), 'utf8');
  assert.match(cssSrc, /\.cv \.mdt-scroll\{/u);
  assert.match(cssSrc, /\.cv \.mdt table,\.cv \.mdt-body table\{/u);
  assert.match(cssSrc, /\.cv \.mdt :is\(td,th\) code,\.cv \.mdt-body :is\(td,th\) code\{[^}]*display:inline-block[^}]*max-width:100%[^}]*overflow-wrap:anywhere/u);
  assert.match(cssSrc, /\.cv \.mdt pre code,\.cv \.mdt-body pre code\{/u);
});
