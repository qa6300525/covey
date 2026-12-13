// 过程流里的工具调用默认收起（在跑的、已结束的一轮一样），主人点开的在快照刷新、新步骤进来时不收回去。跑：npm run test:process
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as F from '../client/src/cv/processFold.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const step = (id, status = 'done') => ({ id, kind: 'command', label: `执行命令：${id}`, started_at: 100, ended_at: status === 'running' ? null : 101, status });
const NONE = new Set();

test('工具调用默认收起：没点过的一组不展开，里面有在跑的、出错的一步也一样', () => {
  assert.equal(F.batchOpen(NONE, [step('a'), step('b', 'running')]), false);
  assert.equal(F.batchOpen(NONE, [step('a', 'failed')]), false);
  assert.equal(F.pickedIn(NONE, [step('a')]), '');
});

test('点一下展开，再点收起；别的组不跟着动', () => {
  const one = [step('a'), step('b')];
  const other = [step('c')];
  const opened = F.toggleBatch(NONE, one);
  assert.equal(F.batchOpen(opened, one), true);
  assert.equal(F.batchOpen(opened, other), false);
  assert.equal(NONE.size, 0, '不改传进来的那一份');
  const closed = F.toggleBatch(opened, one);
  assert.equal(F.batchOpen(closed, one), false);
  assert.equal(closed.size, 0);
});

test('主人点开的一组，快照刷新后还开着：新步骤进来、最早的一步被挤出最近 80 步、晚到的回复把它拆成两组', () => {
  const opened = F.toggleBatch(NONE, [step('a'), step('b')]);
  // 新步骤进了同一组
  assert.equal(F.batchOpen(opened, [step('a'), step('b'), step('c', 'running')]), true);
  // 最早的一步不再推了
  assert.equal(F.batchOpen(opened, [step('b'), step('c')]), true);
  // 一条模型回复排到了 a、b 之间：两半都还开着
  assert.equal(F.batchOpen(opened, [step('a')]), true);
  assert.equal(F.batchOpen(opened, [step('b'), step('c')]), true);
  // 后来新开的一组仍然收起
  assert.equal(F.batchOpen(opened, [step('d', 'running')]), false);
  // 展开以后进来的步骤，收起时一并划掉，不留半开
  const closed = F.toggleBatch(opened, [step('a'), step('b'), step('c')]);
  assert.equal(F.batchOpen(closed, [step('a'), step('b'), step('c')]), false);
  assert.equal(F.batchOpen(closed, [step('c')]), false);
});

test('一步的详情：点一下看，再点收起，一组里同时只开一步，别的组各管各的', () => {
  const one = [step('a'), step('b')];
  const other = [step('c')];
  let picked = F.togglePick(NONE, one, 'a');
  assert.equal(F.pickedIn(picked, one), 'a');
  picked = F.togglePick(picked, other, 'c');
  picked = F.togglePick(picked, one, 'b');
  assert.equal(F.pickedIn(picked, one), 'b');
  assert.equal(F.pickedIn(picked, other), 'c');
  picked = F.togglePick(picked, one, 'b');
  assert.equal(F.pickedIn(picked, one), '');
  assert.equal(F.pickedIn(picked, other), 'c');
});

test('没有 id 的旧步骤按位置和开始时刻认', () => {
  const old = { kind: 'read', label: '读取文件：a.py', started_at: 7, ended_at: 8, status: 'done' };
  assert.equal(F.stepKey(old, 2), '2-7');
  assert.equal(F.stepKey(step('s1'), 2), 's1');
  assert.equal(F.batchOpen(F.toggleBatch(NONE, [old]), [old]), true);
});

test('ProcessTimeline.tsx 接法：一组工具调用自己不存状态、没有“默认展开”的条件，展开与否只看主人点开过的', () => {
  const src = readFileSync(join(CV, 'ProcessTimeline.tsx'), 'utf8');
  assert.doesNotMatch(src, /defaultOpen|defaultToolsOpen/u, '不再按在跑、最后一组、只有一组这些条件默认展开');
  const batch = src.slice(src.indexOf('const ToolBatch'), src.indexOf('const ReasoningFold'));
  assert.ok(batch.length > 0);
  assert.doesNotMatch(batch, /useState/u, 'ToolBatch 重挂时不能丢状态，状态在 ProcessTimeline');
  assert.match(src, /open=\{batchOpen\(opened, g\.tools\)\}/u);
  assert.match(src, /useState<ReadonlySet<string>>\(\(\) => new Set<string>\(\)\)/u, '一开始什么都没点开');
  // 收起时标题一行仍写着在做什么、几个工具、出错几个、用时
  const head = batch.slice(batch.indexOf('pt-tools-h'), batch.indexOf('{open ? ('));
  for (const word of ['正在执行', '个工具调用', '个出错', 'fmtDur(totalSec)']) assert.ok(head.includes(word), word);
  // 思考那一块的默认状态没动：仍是自己记、默认收起
  assert.match(src.slice(src.indexOf('const ReasoningFold')), /useState<boolean>\(false\)/u);
});
