// T616：边写边渲染的输入框发出去的 Markdown（tidyMarkdown）：空段落并成一个空行、结尾不留空行，代码块里原样
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const src = readFileSync(new URL('../client/src/cv/RichText.tsx', import.meta.url), 'utf8');
const body = src.slice(src.indexOf('export function tidyMarkdown'), src.indexOf('/** 输入框的编辑区要给外面的'));
const js = ts.transpileModule(body, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const { tidyMarkdown } = await import(`data:text/javascript,${encodeURIComponent(js)}`);

test('空段落并成一个空行，结尾空行去掉', () => {
  assert.equal(tidyMarkdown('要改：\n\n- 一\n- 二\n\n\n\n**粗**\n\n'), '要改：\n\n- 一\n- 二\n\n**粗**');
});
test('代码块里的空行原样留着', () => {
  assert.equal(tidyMarkdown('```\na\n\n\nb\n```\n\n\n'), '```\na\n\n\nb\n```');
});
test('空的就是空串', () => {
  assert.equal(tidyMarkdown('\n\n'), '');
});

test('外部清空或切换草稿时用 useLayoutEffect 同步到编辑器，早于 Composer 测高（T162 上游吸收）', () => {
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.match(
    src,
    /useLayoutEffect\(\(\)\s*=>\s*\{\s*if\s*\(!editor\s*\|\|\s*value\s*===\s*last\.current\)\s*return;\s*last\.current\s*=\s*value;\s*editor\.commands\.setContent\(value,\s*\{\s*contentType:\s*'markdown',\s*emitUpdate:\s*false\s*\}\);\s*\},\s*\[editor,\s*value\]\);/u,
    'RichText 需用 useLayoutEffect 同步外部 value，先清内容再让父组件量高',
  );
  assert.match(composer, /useLayoutEffect\(\(\)\s*=>\s*\{\s*syncHeight\(\);/u, 'Composer 在 useLayoutEffect 里测高');
  assert.match(composer, /<RichText\b/u, 'RichText 同步挂载在 Composer 内，不套用异步 RichLazy');
});
