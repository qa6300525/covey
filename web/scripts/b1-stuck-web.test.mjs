// W50 v3 · B1：疑似卡死橙色只读提示与 stuck_look 只读诊断测试。跑：npm run test:b1-stuck-web
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isOutboxKind, OUTBOX_KINDS } from '../shared/api.interface.ts';
import { stuckLookShape } from '../server/modules/workbench/workbench.v4.ts';
import { progressNote } from '../client/src/cv/topicText.ts';
import * as SL from '../client/src/cv/stuckLook.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('B1：progressNote 在命令静默且 maybe_stuck=true 时优先提示疑似卡住（stuck=true）', () => {
  const now = 100_000;
  const silentCmd = progressNote(
    {
      maybe_stuck: true,
      last_activity_at: now - 42 * 60,
      command: { since: now - 42 * 60, seconds: 42 * 60, long: true },
    },
    now,
  );
  assert.equal(silentCmd.stuck, true);
  assert.match(silentCmd.text, /在等命令返回/);
  assert.match(silentCmd.text, /42 分钟没有动静，可能卡住了/);

  // 有新输出的命令未触发 maybe_stuck 时，仍正常展示等命令跑完（stuck=false）
  const activeCmd = progressNote(
    {
      maybe_stuck: false,
      last_activity_at: now - 30,
      command: { since: now - 38 * 60, seconds: 38 * 60, long: true },
    },
    now,
  );
  assert.equal(activeCmd.stuck, false);
  assert.equal(activeCmd.text, '在等一条命令跑完 · 已 38 分钟');

  // 已请求停止优先于卡死提示
  assert.deepEqual(
    progressNote({ stopping: true, maybe_stuck: true, command: { since: now - 3600, seconds: 3600, long: true } }, now),
    { text: '正在停…', stuck: false },
  );
});

test('B1：isTopicStuck 与 parseStuckLookResult 覆盖单话题、已结束、总览与非法响应', () => {
  assert.equal(SL.isTopicStuck({ tone: 'stuck', progress: undefined }), true);
  assert.equal(SL.isTopicStuck({ tone: 'running', progress: { maybe_stuck: true } }), true);
  assert.equal(SL.isTopicStuck({ tone: 'stuck', progress: { stopping: true, maybe_stuck: true } }), false);
  assert.equal(SL.isTopicStuck({ tone: 'running', progress: { maybe_stuck: false } }), false);
  assert.equal(SL.canStuckLook(['say', 'stuck_look']), true);
  assert.equal(SL.canStuckLook(['say']), false);

  const topicParsed = SL.parseStuckLookResult(JSON.stringify({
    mode: 'topic',
    topic_key: 'omt_1',
    job_id: 201,
    status: 'running',
    verdict: '在等命令 pytest 返回，但它这一秒没在用 CPU',
    lines: ['任务进程：还在', '下面的进程：pytest（空闲）'],
    quiet_seconds: 2400,
    runner: true,
    checked_at: 1_800_000_000,
  }));
  assert.ok(topicParsed && topicParsed.mode === 'topic');
  assert.equal(topicParsed.job_id, 201);
  assert.equal(topicParsed.lines.length, 2);

  const ovParsed = SL.parseStuckLookResult(JSON.stringify({
    mode: 'overview',
    running_count: 2,
    maybe_stuck_count: 1,
    command_silent_count: 1,
    over_24h_count: 0,
    stuck_after_seconds: 1800,
    checked_at: 1_800_000_000,
    items: [
      {
        job_id: 201,
        key: 'k1',
        topic_id: 'omt_1',
        status: 'running',
        phase: '跑单测',
        elapsed_seconds: 3600,
        quiet_seconds: 2400,
        last_activity: '运行命令',
        maybe_stuck: true,
        command: { since: 1_799_997_600, seconds: 2400, long: true },
        over_24h: false,
        runner_alive: true,
      },
    ],
  }));
  assert.ok(ovParsed && ovParsed.mode === 'overview');
  assert.equal(ovParsed.running_count, 2);
  assert.equal(ovParsed.items[0].maybe_stuck, true);

  assert.equal(SL.parseStuckLookResult('not json'), null);
  assert.equal(SL.parseStuckLookResult('{}'), null);
  assert.equal(SL.parseStuckLookResult(JSON.stringify({ mode: 'topic', verdict: '' })), null);
});

test('B1：服务端 OUTBOX_KINDS 与 stuckLookShape 校验单话题/总览与非法参数', () => {
  assert.ok(OUTBOX_KINDS.includes('stuck_look'));
  assert.equal(isOutboxKind('stuck_look'), true);

  assert.deepEqual(stuckLookShape({}, '', ''), {});
  assert.deepEqual(stuckLookShape({}, 'omt_1', ''), {});
  assert.deepEqual(stuckLookShape({ job_id: 201 }, 'omt_1', ''), { job_id: '201' });
  assert.deepEqual(stuckLookShape({ job_id: '201' }, 'omt_1', ''), { job_id: '201' });

  assert.ok('error' in stuckLookShape({}, 'omt_1', 'p1'));
  assert.ok('error' in stuckLookShape({ job_id: '201' }, '', ''));
  assert.ok('error' in stuckLookShape({ job_id: 'abc' }, 'omt_1', ''));
  assert.ok('error' in stuckLookShape({ kill: true }, 'omt_1', ''));
});

test('B1：网页接线到位、对话流过滤原始 JSON、且卡死提示组件绝不包含杀进程或停止按钮', () => {
  assert.match(readWeb('client/src/cv/TopicPage.tsx'), /<TopicStuckBanner /u);
  assert.match(readWeb('client/src/cv/Board.tsx'), /<BoardStuckLook/u);
  assert.match(readWeb('client/src/cv/Settings.tsx'), /<RunningDiagCard ops=\{snap\?\.data\.ops\} \/>/u);
  assert.match(readWeb('client/src/cv/Conversation.tsx'), /o\.kind !== 'stuck_look'/u);
  assert.match(readWeb('server/modules/workbench/workbench.query.service.ts'), /if \(kind === 'stuck_look'\)/u);

  // 安全红线：StuckBanner.tsx 绝不能发 stop/end/recover 或出现杀进程/停止按钮
  const bannerSrc = readWeb('client/src/cv/StuckBanner.tsx');
  assert.doesNotMatch(bannerSrc, /kind:\s*['"](stop|end|recover)['"]/u);
  assert.doesNotMatch(bannerSrc, /ConfirmButton|>停止|<\/button>.*停止|强制停止|杀死|终止进程/u);
});
