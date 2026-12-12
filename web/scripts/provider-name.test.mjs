// 模型不在 Harness 自带账号上（经模型网关，如 Flux）时，网页各处都写出供应商：Antigravity · Flux · Gemini 4 Neon，
// 和 Covey 的模型选项同一个约定（core/providers.py：自带的供应商不写）。以前话题页头、上下文浮层、开新话题标签和设置页模型按钮
// 只写“Antigravity · Gemini 4 Neon”，跑在 Flux 上的话题看着像跑在自带账号上；新话题供应商下拉的空项
// “跟上次一样：Flux · Gemini 4 Neon 261118”紧挨着打勾的“Flux”，看着像两个 Flux。跑：npm run test:provider-name
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { engineText } from '../client/src/cv/lib.ts';
import * as MN from '../client/src/cv/modelName.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (path) => readFileSync(join(ROOT, path), 'utf8');
const row = (key, current, text, options = [{ value: current, text }]) => ({ key, kind: key, label: key, current, text, options, editable: true });

test('话题页头和上下文浮层：不是自带的供应商写在 Harness 和模型中间，自带的和旧 Covey 不写', () => {
  const flux = { harness: 'agy', harness_title: 'Antigravity', model: 'flux/gemini-4-neon-261118', model_name: 'Gemini 4 Neon 261118' };
  assert.equal(engineText({ ...flux, provider_name: 'Flux' }), 'Antigravity · Flux · Gemini 4 Neon');
  assert.equal(engineText(flux), 'Antigravity · Gemini 4 Neon'); // 旧 Covey 没推 provider_name
  assert.equal(engineText({ harness: 'agy', harness_title: 'Antigravity', model: 'gemini-4-neon', model_name: 'Gemini 4 Neon' }), 'Antigravity · Gemini 4 Neon');
  assert.equal(engineText({ harness: 'codex', harness_title: 'Codex', model: 'acme/gpt-6-astra', model_name: 'GPT-6 Astra', provider_name: 'Acme' }), 'Codex · Acme · GPT-6 Astra');
});

test('供应商在模型名里的写法从开新话题目录里取：自带的是空串，目录里没有或旧 Covey 没推也是空串', () => {
  const models = [
    { key: 'agy:gemini-4-neon', harness: 'agy', provider: 'google', provider_title: 'Antigravity 自带', provider_name: '' },
    { key: 'agy:flux/gemini-4-neon-261118', harness: 'agy', provider: 'flux', provider_title: 'Flux', provider_name: 'Flux' },
    { key: 'codex:acme/gpt-6-astra', harness: 'codex', provider: 'acme', provider_title: 'Acme' },
  ];
  assert.equal(MN.providerNameOf(models, 'agy', 'flux'), 'Flux');
  assert.equal(MN.providerNameOf(models, 'agy', 'google'), '');
  assert.equal(MN.providerNameOf(models, 'codex', 'acme'), '');
  assert.equal(MN.providerNameOf(models, 'claude', 'flux'), '');
  assert.equal(MN.providerNameOf(undefined, 'agy', 'flux'), '');
});

test('设置页模型按钮：固定在 Flux 上写 Antigravity · Flux · Gemini 4 Neon · max；自带的不写供应商', () => {
  const harness = row('t_harness', 'agy', 'Antigravity');
  const provider = row('t_provider', 'flux', 'Flux');
  const model = MN.formatModelRow(row('t_model', 'flux/gemini-4-neon-261118', 'Gemini 4 Neon 261118'));
  const effort = row('t_effort', 'max', 'max');
  assert.deepEqual(MN.pickerLine({ harness, provider, model, effort }, 'Flux'), { head: 'Antigravity', rest: ['Flux', 'Gemini 4 Neon', 'max'] });
  const own = row('t_provider', 'google', 'Antigravity 自带');
  assert.deepEqual(MN.pickerLine({ harness, provider: own, model, effort }, ''), { head: 'Antigravity', rest: ['Gemini 4 Neon', 'max'] });
});

test('设置页模型按钮：没固定的行写它现在跟着什么，拆掉“不固定（）”，同一个来源的前缀只写一次', () => {
  const harness = row('t_harness', 'agy', 'Antigravity');
  // 供应商没固定：底下没有模型行，按钮写它跟着的模型，不再只剩一个思考预算
  const provider = MN.formatFollowRow(row('t_provider', '', '不固定（跟上次：Flux · Gemini 4 Neon 261118）'));
  const effort = row('t_effort', '', '不固定（跟上次：max）');
  assert.deepEqual(MN.pickerLine({ harness, provider, effort }, ''), { head: 'Antigravity', rest: ['跟上次：Flux · Gemini 4 Neon', 'max'] });
  // 来源不同的照写
  const claude = row('t_harness', 'claude', 'Claude Code');
  const model = MN.formatModelRow(row('t_model', '', '不固定（跟上次：Opus 5.5）', [{ value: '', text: '不固定（跟上次：Opus 5.5）' }, { value: 'opus', text: 'Opus 5.5' }]));
  const sys = row('t_effort', '', '不固定（系统默认：high）');
  assert.deepEqual(MN.pickerLine({ harness: claude, model, effort: sys }, '').rest, ['跟上次：Opus 5.5', '系统默认：high']);
  // Harness 也没固定：整句在 head 里，模型名整理过
  const whole = MN.formatFollowRow(row('t_harness', '', '不固定（跟上次：Antigravity · Flux · Gemini 4 Neon 261118 · max）'));
  assert.deepEqual(MN.pickerLine({ harness: whole }, ''), { head: '跟上次：Antigravity · Flux · Gemini 4 Neon · max', rest: [] });
});

test('供应商下拉：空项写“不固定（跟上次：…）”，和固定的 Flux 一眼分开，里面的模型名去掉日期尾巴', () => {
  const provider = MN.formatFollowRow(row('t_provider', 'flux', 'Flux', [
    { value: '', text: '不固定（跟上次：Flux · Gemini 4 Neon 261118）' },
    { value: 'google', text: 'Antigravity 自带' },
    { value: 'flux', text: 'Flux' },
  ]));
  assert.deepEqual(provider.options.map((o) => o.text), ['不固定（跟上次：Flux · Gemini 4 Neon）', 'Antigravity 自带', 'Flux']);
  assert.deepEqual(provider.options.map((o) => o.value), ['', 'google', 'flux']); // 底层的值一个不动
  assert.equal(provider.text, 'Flux');
  // 模型行的空项也一样整理，和固定的模型不重名
  const model = MN.formatModelRow(row('t_model', '', '不固定（跟上次：Gemini 4 Neon 261118）', [
    { value: '', text: '不固定（跟上次：Gemini 4 Neon 261118）' },
    { value: 'flux/gemini-4-neon-261118', text: 'Gemini 4 Neon 261118' },
  ]));
  assert.deepEqual(model.options.map((o) => o.text), ['不固定（跟上次：Gemini 4 Neon）', 'Gemini 4 Neon']);
  assert.equal(model.text, '不固定（跟上次：Gemini 4 Neon）');
  // 旧 Covey 推的“跟上次一样：…”也整理模型名；思考预算词、中文、固定的名字原样
  assert.equal(MN.formatFollow('跟上次一样：Flux · Gemini 4 Neon 261118'), '跟上次一样：Flux · Gemini 4 Neon');
  assert.equal(MN.formatFollow('不固定（系统默认：Antigravity · gemini-4-neon · 模型默认）'), '不固定（系统默认：Antigravity · Gemini 4 Neon · 模型默认）');
  assert.equal(MN.formatFollow('Flux'), 'Flux');
  assert.equal(MN.isFollowText('Antigravity 自带'), false);
});

test('接线：开新话题标签、输入框下那行、模型按钮、服务端快照都带上供应商', () => {
  assert.match(read('client/src/cv/launch.ts'), /if \(m\?\.provider_name\) out\.push\(m\.provider_name\)/u);
  assert.match(read('client/src/cv/ConfigBar.tsx'), /model\.provider_name \?\? topic\?\.provider_name/u);
  const picker = read('client/src/cv/settings/ModelPicker.tsx');
  assert.match(picker, /pickerLine\(/u);
  assert.match(picker, /providerNameOf\(models, /u);
  assert.match(picker, /formatFollowRow\(r\)/u);
  assert.match(read('client/src/cv/TopicPage.tsx'), /engineText\(t\)/u);
  assert.match(read('client/src/cv/SessionChip.tsx'), /engineText\(topic\)/u);
  const snap = read('server/modules/workbench/workbench.snapshot.ts');
  assert.match(snap, /t\.data->>'provider_name' as provider_name/u);
  assert.match(snap, /out\.provider_name = /u);
});
