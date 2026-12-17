// 先运行 npm run build:selfhost:server，使用与自托管相同的表和已编译查询。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { PGlite } from '@electric-sql/pglite';
import { drizzle } from 'drizzle-orm/pglite';

const require = createRequire(import.meta.url);
const { SCHEMA } = require('../dist-selfhost/server/selfhost/schema.js');
const { WorkbenchQueryService } = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');
const { WorkbenchController } = require('../dist-selfhost/server/modules/workbench/workbench.controller.js');

test('专项进展只给主人，首页不带明细，原轮次按专项、节点、话题和任务绑定', async (t) => {
  const pg = new PGlite();
  t.after(() => pg.close());
  await pg.exec(SCHEMA.join(';\n'));
  const svc = new WorkbenchQueryService(drizzle(pg));
  const controller = new WorkbenchController(svc);
  const saved = process.env.COVEY_OWNER_USER_ID;
  process.env.COVEY_OWNER_USER_ID = 'example-owner';
  t.after(() => {
    if (saved === undefined) delete process.env.COVEY_OWNER_USER_ID;
    else process.env.COVEY_OWNER_USER_ID = saved;
  });
  const node = {
    id: 'p13.1', topic_key: 'alpha', job_id: '13', at: 10, title: '复算', group: '对照',
    evidence: '复算报告', metrics: [], result: '仅做复验', outcome: 'done', choice: '待复核',
    parents: [], history: [], history_count: 0, corrects: '',
  };
  const summary = { current: null, focus: null, gap: '', gap_topic: '', revision: 'a'.repeat(16), total: 1, next: '' };
  await pg.query("insert into projects(key,data) values ('review',$1::jsonb),('legacy','{}'::jsonb)",
    [JSON.stringify({ progress_summary: summary, progress_nodes: [node] })]);
  await pg.exec("insert into topics(key,project_key) values ('alpha','review'), ('beta','legacy')");
  for (const [seq, topic, extra] of [[2, 'alpha', {}], [3, 'alpha', { node: 'peer' }], [4, 'alpha', { collab: { role: 'helper' } }], [5, 'beta', {}]]) {
    await pg.query('insert into turns(key,topic_key,seq,data) values ($1,$2,$3,$4::jsonb)',
      [`test-${seq}`, topic, seq, JSON.stringify({ job_id: '13', ...extra })]);
  }
  assert.throws(() => controller.projectProgress({ userContext: { userId: 'example-other' } }, {}, 'review'), (e) => e.getStatus() === 403);
  const { projects } = await svc.snapshot();
  const p = projects.find((r) => r.key === 'review');
  assert.deepEqual(p.progress_summary, summary);
  assert.equal(p.progress_nodes, undefined);
  assert.equal(projects.find((r) => r.key === 'legacy').progress_summary, undefined);
  assert.deepEqual(await svc.projectProgress('legacy'), { revision: '', nodes: [] });
  const result = await controller.projectProgress({ userContext: { userId: 'example-owner' } }, { setHeader() {} }, 'review');
  assert.deepEqual(result, { revision: summary.revision, nodes: [{ ...node, seq: 2 }] });
  await pg.exec("update topics set project_key=null where key='alpha'");
  assert.deepEqual((await svc.projectProgress('review')).nodes, []);
});
