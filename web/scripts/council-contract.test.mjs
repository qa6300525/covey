// 运行 npm run test:council：验证构建后的真实服务校验，覆盖设置枚举 SETTINGS_WHATS、默认阵容继承与弹窗提交契约。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { buildCouncilPayload } from '../client/src/cv/councilPayload.ts';

const require = createRequire(import.meta.url);
const { WorkbenchQueryService } = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');
const { SETTINGS_WHATS } = require('../dist-selfhost/shared/api.interface.js');
const service = new WorkbenchQueryService({});
const request = { topic_key: 'topic-test' };
const payload = { text: '评估当前方案', mode: 'chatroom', preset: 'debate', angle: 'balanced' };

test('SETTINGS_WHATS 包含 council，保存与清空讨论室默认配置均可正常入队', () => {
  assert.ok(SETTINGS_WHATS.includes('council'));
  assert.doesNotThrow(() => service.checkPayload('settings', {
    what: 'council',
    preset: 'deep',
    mode: 'classic',
    models: ['codex:gpt-6.2-astra', 'agy:gemini-4-carbon-low'],
  }, {}));
  assert.doesNotThrow(() => service.checkPayload('settings', {
    what: 'council',
    preset: '',
    mode: '',
    models: [],
    timeout: 0,
  }, {}));
  assert.doesNotThrow(() => service.checkPayload('settings', {
    what: 'council',
    preset: 'debate',
    mode: 'chatroom',
    models: [],
    timeout: 300,
  }, {}));
  for (const bad of [
    { what: 'council', preset: 'unknown', mode: '', models: [] },
    { what: 'council', preset: '', mode: 'bad', models: [] },
    { what: 'council', preset: '', mode: '', models: ['a', 'b', 'c', 'd', 'e'] },
    { what: 'council', preset: '', mode: '', models: [''] },
    { what: 'council', preset: '', mode: '', models: [], timeout: 59 },
    { what: 'council', preset: '', mode: '', models: [], timeout: 601 },
    { what: 'council', preset: '', mode: '', models: [], timeout: 180.5 },
    { what: 'council', preset: '', mode: '', models: [], timeout: '300' },
    { what: 'council', preset: '', mode: '', models: [], timeout: true },
  ]) {
    assert.throws(() => service.checkPayload('settings', bad, {}), (error) => error.getStatus() === 400);
  }
});

test('讨论室发起接口校验可选 timeout 覆盖（0 或 60–600 整数）', () => {
  for (const timeout of [0, 60, 180, 300, 600]) {
    assert.doesNotThrow(() => service.checkPayload('council', { ...payload, timeout }, request));
  }
  for (const timeout of [59, 601, -1, 120.5, '300', false]) {
    assert.throws(() => service.checkPayload('council', { ...payload, timeout }, request), (error) => error.getStatus() === 400);
  }
});

test('讨论室接受沿用默认阵容（省略 models）、自动选模及手选模型', () => {
  assert.doesNotThrow(() => service.checkPayload('council', { ...payload }, request));
  for (const models of [[], ['auto'], ['codex:model-test'], ['a', 'b', 'c', 'd']]) {
    assert.doesNotThrow(() => service.checkPayload('council', { ...payload, models }, request));
  }
});

test('自动选择不放宽模型格式和数量限制', () => {
  for (const models of ['auto', [null], [''], ['   '], ['x'.repeat(201)], ['a', 'b', 'c', 'd', 'e']]) {
    assert.throws(() => service.checkPayload('council', { ...payload, models }, request), (error) => error.getStatus() === 400);
  }
});

test('自动选择仍要求有效议题和话题归属', () => {
  assert.throws(() => service.checkPayload('council', { ...payload, models: [], text: '' }, request));
  assert.throws(() => service.checkPayload('council', { ...payload, models: [] }, {}));
  assert.throws(() => service.checkPayload('council', { ...payload, models: [] }, { ...request, project_key: 'project-test' }));
});

test('CouncilPicker 提交契约：接受预填省略 models、手改发显式 models、切自动发 ["auto"]', () => {
  const base = {
    text: '评估新方案',
    preset: 'debate',
    angle: 'balanced',
    mode: 'chatroom',
    prefilledDefaultGuests: ['codex:a', 'agy:b'],
  };

  // 1. 接受预填、未手改 -> 省略 models，走 Bridge 默认阵容 + 冷却降级补齐
  const keepDefault = buildCouncilPayload({ ...base, autoGuests: false, guests: ['codex:a', 'agy:b'] });
  assert.equal('models' in keepDefault, false);

  // 2. 手动增删改了模型 -> 发送显式 models 数组
  const manualOverride = buildCouncilPayload({ ...base, autoGuests: false, guests: ['codex:a', 'claude:c'] });
  assert.deepEqual(manualOverride.models, ['codex:a', 'claude:c']);

  // 3. 显式切回自动选模 -> 发送 ["auto"]
  const forceAuto = buildCouncilPayload({ ...base, autoGuests: true, guests: [] });
  assert.deepEqual(forceAuto.models, ['auto']);
});
