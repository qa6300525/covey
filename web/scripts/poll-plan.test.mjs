// 几处轮询拉多勤（T86 体检第 10 条）：大厅、专项页不再双倍取，子 Agent 结束后停。跑：npm run test:poll
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as P from '../client/src/cv/pollPlan.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');

test('对话组件里话题这一路：话题页照旧，大厅里管家与专项页负责人只为自己的题慢慢取', () => {
  assert.equal(P.turnsUseOf(undefined, false), 'full');
  assert.equal(P.turnsUseOf(undefined, true), 'full');
  assert.equal(P.turnsUseOf({}, true), 'aside');
  assert.equal(P.turnsUseOf({}, false), 'off');
  assert.equal(P.turnsUseOf({ lead: { key: 'l', project: 'p' } }, false), 'aside');
  assert.equal(P.turnsUseOf({ lead: { key: 'l', project: 'p' } }, true), 'aside');
  assert.equal(P.ASIDE_TURNS_MS, 30000);
});

test('子 Agent 详情：在做 3 秒；结束后补取 30 秒、5 秒一次；之后停', () => {
  const now = 10_000;
  assert.equal(P.subagentPollMs(undefined, now), 3000);
  for (const status of ['preparing', 'running', 'waiting']) assert.equal(P.subagentPollMs({ status, ended_at: 0 }, now), 3000);
  assert.equal(P.subagentPollMs({ status: 'completed', ended_at: now - 5 }, now), 5000);
  assert.equal(P.subagentPollMs({ status: 'failed', ended_at: now - 29 }, now), 5000);
  assert.equal(P.subagentPollMs({ status: 'failed', ended_at: now - 30 }, now), false);
  assert.equal(P.subagentPollMs({ status: 'interrupted', ended_at: now - 3600 }, now), false);
  assert.equal(P.subagentPollMs({ status: 'completed', ended_at: 0 }, now), false);
});

test('卡片签名：状态、最后活动、结束时刻任一变了就不同', () => {
  const a = { status: 'completed', last_activity_at: 5, ended_at: 9 };
  assert.equal(P.subagentCardSig(a), P.subagentCardSig({ ...a }));
  assert.notEqual(P.subagentCardSig(a), P.subagentCardSig({ ...a, status: 'running' }));
  assert.notEqual(P.subagentCardSig(a), P.subagentCardSig({ ...a, last_activity_at: 6 }));
  assert.notEqual(P.subagentCardSig(a), P.subagentCardSig({ ...a, ended_at: 10 }));
});

test('设置不再全站常驻 10 秒拉：默认不定时，只有 live 才带间隔', () => {
  const hook = readFileSync(join(SRC, 'hooks', 'use-workbench.ts'), 'utf8');
  const body = hook.slice(hook.indexOf('export function useSettings'), hook.indexOf('export const TIDY_KEY'));
  assert.match(body, /refetchInterval: live \? SETTINGS_LIVE_MS : false/u);
  // 外壳、看板这些常驻的地方不带 live
  for (const f of ['cv/Shell.tsx', 'cv/Board.tsx', 'cv/ConfigBar.tsx', 'cv/Composer.tsx', 'cv/launch.ts']) {
    const s = readFileSync(join(SRC, f), 'utf8');
    assert.ok(!/useSettings\(true\)/u.test(s), `${f} 不该常驻实时取设置`);
  }
  // 看得见可用状态、设置会变的地方开着时才实时
  assert.match(readFileSync(join(SRC, 'cv/Settings.tsx'), 'utf8'), /useSettings\(true\)/u);
  assert.match(readFileSync(join(SRC, 'cv/LaunchPanel.tsx'), 'utf8'), /useSettings\(true\)/u);
  // 讨论室和 @ 候选共用话题所属节点的设置，选择器本身只接收候选列表。
  assert.match(readFileSync(join(SRC, 'cv/useCollaboratorRoute.tsx'), 'utf8'),
    /useSettingsForTopic\(topicKey, canModelAt && \(trigger !== null \|\| councilOpen\)\)/u);
  assert.match(body, /useSettings\(live && !peer\)/u);
  assert.match(body, /usePeerSettings\(live && peer, peerUrl\)/u);
});
