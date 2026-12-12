// T210 C4 & C6 回归测试：
// 1) C4: SETTINGS_WHATS 与 Bridge web_settings.py CHANGES 枚举一致，checkSettings 校验 model_pricing（set/reset/非法入参）
// 2) C6: web-archived-topics 行内 JSONB 原子更新（并发归档 A/B 均保留，取消 A 不影响 B，兼容新旧双分支）
// 3) C6: CouncilCard.tsx 与 api.interface.ts 对 tiebreaker 阶段的步骤条高亮、状态文案与气泡徽章映射
// 运行前先构建：npm run build:selfhost:server
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';

const require = createRequire(import.meta.url);
const WEB = new URL('../', import.meta.url).pathname;
const REPO = join(WEB, '..');
const DIST_SVC = join(WEB, 'dist-selfhost/server/modules/workbench/workbench.query.service.js');
const DIST_SCHEMA = join(WEB, 'dist-selfhost/server/selfhost/schema.js');
const DIST_IFACE = join(WEB, 'dist-selfhost/shared/api.interface.js');

let pg;
let dialect;
let WorkbenchQueryService;
let SCHEMA;
let SETTINGS_WHATS;

function makeDb(hookExecute) {
  return {
    async execute(q) {
      const { sql: text, params } = dialect.sqlToQuery(q);
      if (hookExecute) {
        return hookExecute(text, params, () => pg.query(text, params));
      }
      return pg.query(text, params);
    },
  };
}

before(async () => {
  assert.ok(existsSync(DIST_SVC), '先构建：npm run build:selfhost:server');
  ({ WorkbenchQueryService } = require(DIST_SVC));
  ({ SCHEMA } = require(DIST_SCHEMA));
  ({ SETTINGS_WHATS } = require(DIST_IFACE));
  pg = new PGlite();
  await pg.waitReady;
  dialect = new PgDialect();
  await pg.exec(`${SCHEMA.join(';\n')};`);
});

after(async () => {
  if (pg) await pg.close();
});

async function resetTables() {
  await pg.exec('TRUNCATE TABLE topics, turns, questions, outbox, sync_state, projects RESTART IDENTITY');
}

test('C4-1: SETTINGS_WHATS 与 Bridge web_settings.py CHANGES 枚举完全对齐且包含 model_pricing', () => {
  const pySrc = readFileSync(join(REPO, 'covey/app/web/web_settings.py'), 'utf8');
  const m = pySrc.match(/CHANGES\s*=\s*\(([\s\S]*?)\)/u);
  assert.ok(m, '未在 web_settings.py 找到 CHANGES 定义');
  const pyChanges = [...m[1].matchAll(/"([a-z0-9_]+)"/gu)].map((x) => x[1]);
  assert.ok(pyChanges.includes('model_pricing'));
  assert.deepEqual([...SETTINGS_WHATS].sort(), [...pyChanges].sort());
});

test('C4-2: outbox settings model_pricing 放行合法 set/reset 并拒绝非法参数', async () => {
  await resetTables();
  const svc = new WorkbenchQueryService(makeDb());

  const okSet = await svc.addOutbox({
    op_id: 'op-price-set-1',
    kind: 'settings',
    payload: {
      what: 'model_pricing',
      action: 'set',
      model_key: 'codex:gpt-5',
      rate: { input: 2.5, output: 10, cache_read: 0.25, cache_write: 2.5 },
    },
  });
  assert.equal(okSet.op_id, 'op-price-set-1');

  const okReset = await svc.addOutbox({
    op_id: 'op-price-reset-1',
    kind: 'settings',
    payload: {
      what: 'model_pricing',
      action: 'reset',
      model_key: 'codex:gpt-5',
    },
  });
  assert.equal(okReset.op_id, 'op-price-reset-1');

  const badPayloads = [
    { what: 'model_pricing', action: 'delete', model_key: 'codex:gpt-5' },
    { what: 'model_pricing', action: 'set', model_key: '', rate: { input: 1, output: 2 } },
    { what: 'model_pricing', action: 'set', model_key: 'codex:gpt-5' },
    { what: 'model_pricing', action: 'set', model_key: 'codex:gpt-5', rate: { input: -1, output: 2 } },
    { what: 'model_pricing', action: 'set', model_key: 'codex:gpt-5', rate: { input: 1, output: -0.1 } },
    { what: 'model_pricing', action: 'set', model_key: 'codex:gpt-5', rate: { input: 1, output: 2, cache_read: -1 } },
  ];
  for (let i = 0; i < badPayloads.length; i += 1) {
    await assert.rejects(
      () => svc.addOutbox({ op_id: `op-price-bad-${i}`, kind: 'settings', payload: badPayloads[i] }),
      (err) => err?.status === 400 || err?.name === 'BadRequestException',
      `预期非法 payload #${i} 抛 400`,
    );
  }
});

test('C6-1: 并发归档 A/B 在 Covey 归档与 legacy 双模式下均原子保留，互不覆盖', async () => {
  await resetTables();
  // 注入 settings 快照宣告支持 topic_archive
  await pg.query(
    `insert into sync_state(name, value) values ('settings', $1::jsonb)`,
    [JSON.stringify({ data: { ops: ['topic_archive'] } })],
  );

  let selectWaiters = [];
  const db = makeDb(async (text, _params, run) => {
    const res = await run();
    if (/select\s+payload\s+from\s+outbox\s+where\s+op_id\s*=\s*'web-archived-topics'/iu.test(text)) {
      await new Promise((resolve) => {
        selectWaiters.push(resolve);
        if (selectWaiters.length >= 2) {
          const all = selectWaiters;
          selectWaiters = [];
          all.forEach((fn) => fn());
        }
        setTimeout(resolve, 50);
      });
    }
    return res;
  });
  const svc = new WorkbenchQueryService(db);

  // 1) Covey 归档模式：并发归档 topic-a 与 topic-b
  await Promise.all([
    svc.setTopicArchived('topic-a', true),
    svc.setTopicArchived('topic-b', true),
  ]);
  const row1 = (await pg.query("select payload from outbox where op_id = 'web-archived-topics'")).rows[0];
  assert.equal(row1?.payload?.overrides?.['topic-a']?.archived, true);
  assert.equal(row1?.payload?.overrides?.['topic-b']?.archived, true);

  // 取消归档 topic-a，不影响 topic-b
  await svc.setTopicArchived('topic-a', false);
  const row2 = (await pg.query("select payload from outbox where op_id = 'web-archived-topics'")).rows[0];
  assert.equal(row2?.payload?.overrides?.['topic-a']?.archived, false);
  assert.equal(row2?.payload?.overrides?.['topic-b']?.archived, true);

  // 2) Legacy 模式（无 topic_archive 能力）：并发归档 topic-c 与 topic-d
  await resetTables();
  selectWaiters = [];
  await Promise.all([
    svc.setTopicArchived('topic-c', true),
    svc.setTopicArchived('topic-d', true),
  ]);
  const row3 = (await pg.query("select payload from outbox where op_id = 'web-archived-topics'")).rows[0];
  assert.deepEqual([...(row3?.payload?.keys || [])].sort(), ['topic-c', 'topic-d']);
});

test('C6-2: CouncilCard.tsx 为 tiebreaker 补齐状态文案、步骤条高亮与气泡徽章', () => {
  const cardSrc = readFileSync(join(WEB, 'client/src/cv/CouncilCard.tsx'), 'utf8');
  assert.match(cardSrc, /council\.stage === 'tiebreaker'[\s\S]*?仲裁模型正在兜底裁决/u);
  assert.match(cardSrc, /council\.stage === 'tiebreaker'[\s\S]*?\?\s*\(council\.rounds >= 2 \? 3 : 2\)/u);
  assert.match(cardSrc, /msg\.stage === 'tiebreaker'[\s\S]*?'仲裁兜底'/u);
  const ifaceSrc = readFileSync(join(WEB, 'shared/api.interface.ts'), 'utf8');
  assert.match(ifaceSrc, /stage:\s*[^;\n]*'tiebreaker'/u);
});
