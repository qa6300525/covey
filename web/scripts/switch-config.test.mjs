// 话题页换配置（T616，Covey v20）：初值、有没有变化、网页上换不了的情况。跑：npm run test:switch
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as S from '../client/src/cv/switchConfig.ts';

const m = (key, extra = {}) => ({
  key, harness: key.split(':')[0], harness_title: key.split(':')[0], provider: '', provider_title: '自带', label: key,
  budgets: [{ value: 'high', text: '高' }, { value: 'low', text: '低' }], default_budget: 'high', start_budget: 'high',
  redaction: true, work_modes: [], ...extra,
});
const D = {
  models: [m('claude:opus'), m('codex:gpt', { redaction: false, work_modes: ['auto', 'fast'], start_budget: 'low' })],
  workspaces: [{ name: 'covey', device: '', harnesses: [] }, { name: 'ws-root', device: '', harnesses: [] }],
  run_modes: [{ value: 'direct', text: '原目录' }, { value: 'worktree', text: '独立 worktree' }],
  preselect: { model: 'claude:opus', effort: 'high', work_mode: '', redaction: 'off', workspace: 'covey', run_mode: 'direct' },
};
const C = { model: 'claude:opus', effort: 'high', work_mode: '', workspace: 'covey', run_mode: 'direct', redaction: 'on' };

test('初值补成模型能选的', () => {
  assert.deepEqual(S.fromConfig(D, C), C);
  assert.equal(S.fromConfig(D, { ...C, effort: 'max' }).effort, 'high');
  const g = S.fromConfig(D, { ...C, model: 'codex:gpt', effort: 'zzz' });
  assert.deepEqual([g.effort, g.work_mode, g.redaction], ['low', 'auto', 'off']);
  assert.equal(S.fromConfig(D, { ...C, model: 'gone:x' }).model, 'gone:x');
});

test('没动过不算变化，只补齐也不算', () => {
  const base = S.fromConfig(D, { ...C, effort: 'max' });
  assert.deepEqual(S.changedFields(base, { ...base }), []);
  assert.deepEqual(S.changedFields(base, { ...base, effort: 'low', workspace: 'ws-root' }), ['effort', 'workspace']);
});

test('换不了的情况', () => {
  const base = S.fromConfig(D, C);
  assert.equal(S.switchBlock(D, base, { ...base, effort: 'low' }, false), '');
  assert.equal(S.switchBlock(D, base, { ...base, effort: 'low' }, true), '在做时不能换，先停止');
  assert.match(S.switchBlock(D, base, { ...base, run_mode: 'worktree' }, false), /飞书的换配置卡/u);
  const wt = { ...base, run_mode: 'worktree' };
  assert.equal(S.switchBlock(D, wt, { ...wt, effort: 'low' }, false), '');
  assert.match(S.switchBlock(D, wt, { ...wt, workspace: 'ws-root' }, false), /飞书的换配置卡/u);
  assert.equal(S.switchBlock(D, wt, { ...wt, run_mode: 'direct' }, false), '');
  const gone = { ...base, model: 'gone:x' };
  assert.match(S.switchBlock(D, gone, gone, false), /重选模型/u);
});

// v36：专项负责人的换配置（同飞书专项卡上的「换配置」）：只列能当负责人的模型（bridge_tools），不查 worktree，在做时等它做完
const L = {
  ...D,
  models: [m('claude:opus', { bridge_tools: true }), m('codex:gpt', { redaction: false, bridge_tools: true }), m('pi:gpt')],
};

test('负责人的目录只留能当负责人的模型', () => {
  assert.deepEqual(S.leadData(L).models.map((x) => x.key), ['claude:opus', 'codex:gpt']);
  assert.deepEqual(S.leadData(D).models, []);
  // 别的字段原样（面板的工作区、运行方式等照旧从它取）
  assert.equal(S.leadData(L).workspaces, L.workspaces);
  assert.equal(L.models.length, 3);
});

test('负责人换不了的情况', () => {
  const base = S.fromConfig(L, C);
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, false, true), '');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'codex:gpt' }, false, true), '');
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, true, true), '负责人在做时不能换，请先停止');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false, true), S.LEAD_ONLY);
  // 负责人现在的模型不能当负责人（Harness 换过能力）：没改也说清为什么
  const pi = S.fromConfig(L, { ...C, model: 'pi:gpt' });
  assert.equal(S.switchBlock(L, pi, pi, false, true), S.LEAD_ONLY);
  assert.match(S.switchBlock(L, base, { ...base, model: 'gone:x' }, false, true), /重选模型/u);
  // 工作区、运行方式面板上不画，不查 worktree（Covey 那边拒绝换）
  const wt = { ...base, run_mode: 'worktree' };
  assert.equal(S.switchBlock(L, wt, { ...wt, effort: 'low' }, false, true), '');
  // 普通话题照旧：不看 bridge_tools
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false), '');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false, false), '');
});

import { modelFamily, sortModels } from '../client/src/cv/modelSort.ts';

test('modelFamily 剥离 claude: 路由前缀后与 codex/agy 一致分组排序', () => {
  assert.equal(modelFamily('claude:claude-share/claude-opus-5-5', 'Claude Opus 5.5 · Claude Share (experimental)').label, 'Claude');
  assert.equal(modelFamily('claude:codex/gpt-6.2-sol', 'GPT-6.2 Sol · Codex').label, 'GPT');
  assert.equal(modelFamily('claude:maso-cowork/gemini-4-argon[1m]', 'Gemini 4 Argon · MASO Cowork').label, 'Gemini');
  assert.equal(modelFamily('claude:llmgw-sso/ali-deepseek-v4.1-flash[1m]', 'ali-deepseek-v4.1-flash · LLMGW SSO').label, 'DeepSeek');
  assert.equal(modelFamily('claude:maso-cowork/seed-stable', 'seed-stable · MASO Cowork').label, 'Seed');
  assert.equal(modelFamily('claude:maso-cowork/ada-qwen-27b-superfast', 'ada-qwen-27b-superfast · MASO Cowork').label, 'Qwen');
  assert.equal(modelFamily('claude:auto/auto', 'Auto · routing group').label, '自动路由');

  const items = [
    { key: 'claude:auto/auto', label: 'Auto · routing group' },
    { key: 'claude:codex/gpt-6.2-sol', label: 'GPT-6.2 Sol · Codex' },
    { key: 'claude:auto/claude-opus-5-5', label: 'Claude Opus 5.5 · routing group' },
    { key: 'claude:maso-cowork/gemini-4-argon[1m]', label: 'Gemini 4 Argon · MASO Cowork' },
  ];
  const sorted = sortModels(items, (x) => x.key, (x) => x.label, () => undefined);
  assert.deepEqual(sorted.map((x) => x.family.label), ['Claude', 'GPT', 'Gemini', '自动路由']);
});

test('远端执行工作区换配置按 harnesses 门禁拦截（含空数组 fail-closed 与 Codex 放开）', () => {
  const remoteData = {
    ...L,
    workspaces: [
      { name: 'covey', device: '', harnesses: [] },
      { name: 'rubrics', device: '', exec_node: 'rubrics', harnesses: ['agy', 'claude', 'codex'] },
      { name: 'no-codex', device: '', exec_node: 'no-codex', harnesses: ['agy', 'claude'] },
      { name: 'broken', device: '', exec_node: 'broken', harnesses: [] },
      { name: 'legacy', device: '', exec_node: 'legacy' },
    ],
  };
  const base = S.fromConfig(remoteData, C);
  // 默认远端目标（含 codex）：允许 claude 与 codex，拦 pi
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'claude:opus' }, false), '');
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'codex:gpt' }, false), '');
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'pi:gpt' }, false), /暂不支持/u);
  // 显式限制不含 codex 的目标：拦 codex
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'no-codex', model: 'codex:gpt' }, false), /暂不支持/u);
  // 配置非法导致 harnesses=[]：所有 Harness 均 fail-closed 拦截
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'broken', model: 'claude:opus' }, false), /没有可用的 Harness/u);
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'broken', model: 'codex:gpt' }, false), /没有可用的 Harness/u);
  // 旧快照未带 harnesses 字段：沿用默认 ['agy', 'claude', 'codex']
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'claude:opus' }, false), '');
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'codex:gpt' }, false), '');
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'pi:gpt' }, false), /暂不支持/u);
});

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const CV_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

test('管家目录 butlerData 与 switchBlock("butler")：允许运行中切模、仅限 bridge_tools、隐藏工作模式与脱敏', () => {
  const L2 = {
    ...L,
    models: [
      m('claude:opus', { bridge_tools: true, work_modes: ['auto', 'fast'], redaction: true }),
      m('codex:gpt', { bridge_tools: true, work_modes: ['plan'], redaction: false }),
      m('pi:gpt', { work_modes: ['auto'], redaction: true }),
    ],
  };
  const bData = S.butlerData(L2);
  assert.deepEqual(bData.models.map((x) => x.key), ['claude:opus', 'codex:gpt']);
  assert.ok(bData.models.every((x) => x.work_modes.length === 0 && x.redaction === false));
  // 不原地修改原 LaunchData
  assert.deepEqual(L2.models[0].work_modes, ['auto', 'fast']);
  assert.equal(L2.models[0].redaction, true);

  const base = S.fromConfig(bData, C);
  assert.equal(base.work_mode, '');
  assert.equal(base.redaction, 'off');
  // 管家空闲与运行中均可直接切模型（不阻塞、不误入普通话题停并换模型）
  assert.equal(S.switchBlock(L, base, { ...base, model: 'codex:gpt' }, false, 'butler'), '');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'codex:gpt' }, true, 'butler'), '');
  assert.equal(S.canTopicRunningSwitch(L, base, { ...base, model: 'codex:gpt' }, true, 'butler'), false);
  // 管家不能用非 bridge_tools 模型
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false, 'butler'), S.BUTLER_ONLY);
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, true, 'butler'), S.BUTLER_ONLY);
  // 负责人契约保持不变（running=true 仍阻塞，走两态模式）
  assert.equal(S.switchBlock(L, S.fromConfig(L, C), { ...S.fromConfig(L, C), effort: 'low' }, true, true), '负责人在做时不能换，请先停止');

  // 源码接线核查：Conversation 在纯管家页挂 ConfigBar 且放开底栏 onStop；ConfigBar 区分 butler 角色
  const convSrc = readFileSync(join(CV_DIR, 'Conversation.tsx'), 'utf8');
  assert.match(convSrc, /butler && !room\?\.lead && topic\?\.kind === 'butler' && topic\.config/u);
  assert.match(convSrc, /onStop=\{running \? stop : undefined\}/u);
  assert.match(convSrc, /stopping=\{running && stopping\}/u);
  const cfgSrc = readFileSync(join(CV_DIR, 'ConfigBar.tsx'), 'utf8');
  assert.match(cfgSrc, /const butler: boolean = topic\?\.kind === 'butler'/u);
  assert.match(cfgSrc, /const topicRunning: boolean = !lead && !butler && busy/u);
  assert.match(cfgSrc, /与设置页「管家」共用配置/u);
});
