// 悬停样式只给有鼠标的设备（T1002，scripts/hover-only.cjs）：哪些包进 @media (hover:hover)，哪些原样留着。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import postcss from 'postcss';

const require = createRequire(import.meta.url);
const hoverOnly = require('./hover-only.cjs');
// 比较时去掉所有空白：插件输出的换行、缩进和规则无关
const squash = (s) => s.replace(/\s+/gu, '');
const run = async (css) => squash((await postcss([hoverOnly]).process(css, { from: undefined })).css);

test('只有悬停的规则整条包进 hover:hover', async () => {
  assert.equal(await run('.row:hover{background:red}'), squash('@media (hover:hover){ .row:hover{background:red} }'));
});

test('悬停和别的选择器写在一起：悬停的拆出来包，别的留着', async () => {
  const out = await run('.btn:hover,.btn:focus-visible{border-color:blue}');
  assert.equal(out, squash('.btn:focus-visible{border-color:blue} @media (hover:hover){ .btn:hover{border-color:blue} }'));
});

test('靠悬停露出来的操作（opacity、display）不包：触屏上点一下还能露出来', async () => {
  for (const css of ['.msg:hover .act{opacity:1}', '.row:hover .more{display:flex}', '.a:hover .b{visibility:visible}']) {
    assert.equal(await run(css), squash(css));
  }
});

test('已经写在 hover 媒体查询里的、关键帧里的不动', async () => {
  const a = '@media (hover:hover){.x:hover{color:red}}';
  assert.equal(await run(a), squash(a));
  const b = '@media (hover:none){.x:hover{color:red}}';
  assert.equal(await run(b), squash(b));
});

test('其他媒体查询里的悬停规则也包（嵌一层）', async () => {
  assert.equal(await run('@media (max-width:767px){.t:hover{color:red}}'), squash('@media (max-width:767px){ @media (hover:hover){ .t:hover{color:red} }}'));
});

test('嵌套写法（.cv{ & .row:hover{} }）里的也包', async () => {
  assert.equal(await run('.cv{ & .row:hover{color:red} }'), squash('.cv{ @media (hover:hover){ & .row:hover{color:red} } }'));
});

test('没有悬停的规则不动', async () => {
  assert.equal(await run('.a{color:red}.b:active{color:blue}'), squash('.a{color:red}.b:active{color:blue}'));
});
