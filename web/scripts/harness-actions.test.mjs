// Harness 能力契约（数据约定 v62，docs/web.md）：话题条目的 harness_title、actions 怎么读，在做时收不了补充怎么明说，
// 服务端快照只留认得的键。跑：npm run test:harness
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { engineText, harnessCan, harnessName, harnessTitle, queuedWords, steerQueues } from '../client/src/cv/lib.ts';
import { harnessActionsOf } from '../server/modules/workbench/workbench.shapes.ts';
import { HARNESS_ACTIONS } from '../shared/api.interface.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (path) => readFileSync(join(ROOT, path), 'utf8');

test('名字：Covey 推的 harness_title 为准；旧 Covey 没有时才按名字认三家，别的原样', () => {
  assert.equal(harnessTitle({ harness: 'dsh', harness_title: 'DeepSeek Harness' }), 'DeepSeek Harness');
  assert.equal(harnessTitle({ harness: 'claude', harness_title: 'Claude Code' }), 'Claude Code');
  assert.equal(harnessTitle({ harness: 'acp', harness_title: 'ACP' }), 'ACP'); // 以前网页写原 id
  assert.equal(harnessTitle({ harness: 'claude' }), 'Claude Code'); // 旧快照
  assert.equal(harnessTitle({ harness: 'agy' }), 'Antigravity');
  assert.equal(harnessTitle({ harness: 'dsh' }), 'dsh');
  assert.equal(harnessTitle(undefined), '');
  assert.equal(harnessName('codex', 'Codex'), 'Codex');
  assert.equal(engineText({ harness: 'dsh', harness_title: 'DeepSeek Harness', model: 'x', model_name: 'V4' }), 'DeepSeek Harness · V4');
});

test('能做什么：按 actions；旧 Covey 不推 actions 时不知道（undefined），不猜', () => {
  assert.equal(harnessCan({ actions: ['steer', 'rewind'] }, 'steer'), true);
  assert.equal(harnessCan({ actions: ['rewind'] }, 'steer'), false);
  assert.equal(harnessCan({ actions: [] }, 'steer'), false);
  assert.equal(harnessCan({}, 'steer'), undefined);
  assert.equal(harnessCan(undefined, 'steer'), undefined);
});

test('在做时收不了补充：明说会排到下一轮；能补充、没在做、旧 Covey、管家都不提示', () => {
  const dsh = { kind: 'topic', actions: ['butler', 'lead'] };
  assert.equal(steerQueues(dsh, true), true);
  assert.equal(steerQueues({ ...dsh, kind: 'lead' }, true), true);
  assert.equal(steerQueues(dsh, false), false);
  assert.equal(steerQueues({ kind: 'topic', actions: ['steer'] }, true), false);
  assert.equal(steerQueues({ kind: 'topic' }, true), false); // 旧 Covey：不知道就不提示
  assert.equal(steerQueues({ kind: 'butler', actions: [] }, true), false); // 管家在做时说的话另开一路
  assert.equal(steerQueues(undefined, true), false);
  const desk = queuedWords('DeepSeek Harness', true);
  assert.equal(desk.placeholder, '会排到下一轮：DeepSeek Harness 在做时收不了补充');
  assert.equal(desk.hint, '现在发的话会排到下一轮，DeepSeek Harness 做完这一轮才看到');
  assert.equal(queuedWords('它', false).placeholder, '会排到下一轮…');
  assert.equal(queuedWords('它', true).hint, '现在发的话会排到下一轮，它做完这一轮才看到');
});

test('对话页接线：输入框的占位和提示走 steerQueues；名字不再按正则猜', () => {
  const conv = read('client/src/cv/Conversation.tsx');
  assert.match(conv, /steerQueues\(topic, running\)/u);
  assert.match(conv, /hint=\{queued\?\.hint(?:\s*\?\?[^}]+)?\}/u);
  assert.match(conv, /harnessTitle\(topic\)/u);
  assert.match(read('client/src/cv/TopicPage.tsx'), /harnessTitle\(t\)/u);
  for (const file of ['client/src/cv/Conversation.tsx', 'client/src/cv/TopicPage.tsx', 'client/src/cv/turnBits.tsx']) {
    assert.doesNotMatch(read(file), /harnessName\([^,)]*\)/u, file); // 每处都带上 Covey 推的名字
  }
});

test('服务端快照只留认得的键（门控表的，同 Covey core/gates.py），去重、照原顺序；不是数组就是没给', () => {
  assert.deepEqual(harnessActionsOf(['steer', 'rewind', 'steer', 'warp_drive', 7, 'compact']), ['steer', 'rewind', 'compact']);
  assert.deepEqual(harnessActionsOf([]), []);
  assert.equal(harnessActionsOf(undefined), undefined);
  assert.equal(harnessActionsOf('steer'), undefined);
  assert.equal(HARNESS_ACTIONS[0], 'steer');
  const snap = read('server/modules/workbench/workbench.snapshot.ts');
  assert.match(snap, /t\.data->>'harness_title' as harness_title/u);
  assert.match(snap, /when \$\{QUIET_TOPIC\} then null else t\.data->'actions'/u); // 轻快照里静止普通话题不带，打开话题页由 /turns 补齐
  assert.match(snap, /:\s*sql\.raw\(`t\.data->'actions'`\)/u);
  assert.match(snap, /\$\{actions\} as harness_actions/u);
  assert.match(read('client/src/data/feedPage.ts'), /needActions: boolean = t\.actions === undefined && full\.actions !== undefined/u);
});
