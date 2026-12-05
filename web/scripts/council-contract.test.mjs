// 运行 npm run test:council：验证构建后的真实服务校验，覆盖网页自动选模与手选契约。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { WorkbenchQueryService } = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');
const service = new WorkbenchQueryService({});
const request = { topic_key: 'topic-test' };
const payload = { text: '评估当前方案', mode: 'chatroom', preset: 'debate', angle: 'balanced' };

test('讨论室接受网页默认自动选择及手选模型', () => {
  for (const models of [[], ['codex:model-test'], ['a', 'b', 'c', 'd']]) {
    assert.doesNotThrow(() => service.checkPayload('council', { ...payload, models }, request));
  }
});

test('自动选择不放宽模型格式和数量限制', () => {
  for (const models of [undefined, 'auto', [null], [''], ['   '], ['x'.repeat(201)], ['a', 'b', 'c', 'd', 'e']]) {
    assert.throws(() => service.checkPayload('council', { ...payload, models }, request), (error) => error.getStatus() === 400);
  }
});

test('自动选择仍要求有效议题和话题归属', () => {
  assert.throws(() => service.checkPayload('council', { ...payload, models: [], text: '' }, request));
  assert.throws(() => service.checkPayload('council', { ...payload, models: [] }, {}));
  assert.throws(() => service.checkPayload('council', { ...payload, models: [] }, { ...request, project_key: 'project-test' }));
});
