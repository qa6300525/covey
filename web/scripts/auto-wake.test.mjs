// 话题页「在等什么」紧凑条与对话流系统触发来源行数据透传、解析、名词表与样式门禁单测。
// 跑：npm run test:auto-wake
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as Shapes from '../server/modules/workbench/workbench.shapes.ts';
import * as Wake from '../client/src/cv/autoWake.ts';
import * as Sys from '../client/src/cv/systemTurn.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const readCv = (rel) => readFileSync(join(WEB, 'client', 'src', 'cv', rel), 'utf8');

const NOW = 1_765_536_000; // 2026-12-12 18:40:00 CST

test('服务端 shape：revisitOf 保持简单回看轻量兼容，并透传条件回看明细', () => {
  const simple = Shapes.revisitOf({ at: NOW + 1800, what: '看部署是否生效', set_at: NOW, running: false });
  assert.deepEqual(Object.keys(simple).sort(), ['at', 'set_at', 'what']);
  const runningSimple = Shapes.revisitOf({ at: NOW + 1800, what: '看部署是否生效', set_at: NOW, running: true });
  assert.deepEqual(Object.keys(runningSimple).sort(), ['at', 'running', 'set_at', 'what']);

  const cond = Shapes.revisitOf({
    at: NOW + 3600,
    what: '盯合并门禁（条件满足就提前：curl -fsS http://127.0.0.1/status）',
    look: '等待 CI 绿灯',
    set_at: NOW,
    running: false,
    round: 2,
    note: '连续第 2 轮',
    check: {
      every: 5,
      when: 'changed',
      run_text: 'curl -fsS http://127.0.0.1/status',
      next_at: NOW + 300,
      runs: 12,
      errors: 0,
      last: { at: NOW - 60, found: 'not', said: 'pending' },
    },
    hit: { why: 'met', said: 'ok' },
  });
  assert.equal(cond.look, '等待 CI 绿灯');
  assert.equal(cond.round, 2);
  assert.equal(cond.note, '连续第 2 轮');
  assert.equal(cond.check.every, 5);
  assert.equal(cond.check.when, 'changed');
  assert.equal(cond.check.runs, 12);
  assert.equal(cond.check.last.found, 'not');
  assert.equal(cond.check.last.said, 'pending');
  assert.equal(cond.hit.why, 'met');
  assert.equal(cond.hit.said, 'ok');
  assert.match(Wake.revisitCheckLastLine(cond.check, NOW), /暂未满足：pending/u);
});

test('服务端 shape：bgCommandsOf 接受 stopped 状态与超时提醒字段，boundSchedulesOf 与 autoWakeOf 严格校验', () => {
  const bgs = Shapes.bgCommandsOf([
    {
      id: 'bg-102a3e',
      kind: 'managed',
      label: '同卷恢复续跑',
      command: 'python3 run.py',
      log_path: 'runs/cmd.log',
      log_activity: { exists: true, size_bytes: 2048, mtime: NOW - 12 },
      started_at: NOW - 600,
      state: 'running',
      can_stop: true,
      timeout_hook_seconds: 3600,
      hook_count: 1,
      last_hook_at: NOW - 300,
      hook_due_at: NOW + 3300,
    },
    {
      id: 'bg-abcdef',
      kind: 'managed',
      label: '已手动停掉',
      command: 'sleep 99',
      log_path: '',
      log_activity: { exists: false },
      started_at: NOW - 900,
      state: 'stopped',
      can_stop: false,
    },
  ]);
  assert.equal(bgs.length, 2);
  assert.equal(bgs[0].timeout_hook_seconds, 3600);
  assert.equal(bgs[0].hook_count, 1);
  assert.equal(bgs[1].state, 'stopped');

  const scheds = Shapes.boundSchedulesOf([
    { id: 'cc48dd25', title: '每日巡检', rule_text: '每天 09:00', enabled: true, next_at: NOW + 3600 },
    { id: 'not-hex', title: '无效' },
  ]);
  assert.equal(scheds.length, 1);
  assert.equal(scheds[0].title, '每日巡检');
  assert.equal(scheds[0].rule_text, '每天 09:00');

  assert.deepEqual(
    Shapes.autoWakeOf({ kind: 'bg_exit', summary: '长命令已结束', detail: '长命令已结束\n退出码 0' }),
    { kind: 'bg_exit', summary: '长命令已结束', detail: '长命令已结束\n退出码 0' },
  );
  assert.equal(Shapes.autoWakeOf({ kind: 'unknown_kind', summary: 'bad' }), undefined);
});

test('状态条汇总：覆盖运行中长命令、条件回看去重、多条不重复计数、周期任务与取消/停掉即时消失', () => {
  const empty = Wake.resolveTopicWakeState({
    topic: { key: 't1' },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(empty.active, false);
  assert.equal(empty.totalCount, 0);
  assert.equal(empty.headChip, '');

  // 已停用的周期任务不误报
  const pausedSched = Wake.resolveTopicWakeState({
    topic: {
      key: 't1',
      bound_schedules: [{ id: 'cc48dd25', title: '停用巡检', rule_text: '每天 09:00', enabled: false, next_at: null }],
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(pausedSched.active, false);

  // 同时存在长命令 + 条件回看 + 启用周期任务
  const multi = Wake.resolveTopicWakeState({
    topic: {
      key: 't1967',
      bg_commands: [
        {
          id: 'bg-102a3e',
          kind: 'managed',
          label: '同卷恢复续跑和编译卷独立复测',
          command: 'python3 eval.py',
          log_path: 'eval.log',
          log_activity: { exists: true, size_bytes: 1024, mtime: NOW - 8 },
          started_at: NOW - 720,
          state: 'running',
          can_stop: true,
        },
      ],
      revisit: {
        at: NOW + 1800,
        what: '检查 20 份答卷是否全部回传',
        set_at: NOW - 60,
        running: false,
        check: { every: 5, when: 'ok', run_text: 'curl -fsS http://127.0.0.1/s', next_at: NOW + 240, runs: 3, errors: 0 },
      },
      bound_schedules: [{ id: 'cc48dd25', title: '每日汇总', rule_text: '每天 09:00', enabled: true, next_at: NOW + 7200 }],
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(multi.active, true);
  assert.equal(multi.primaryKind, 'bg');
  assert.equal(multi.tone, 'live');
  assert.equal(multi.tag, '长命令运行中');
  assert.equal(multi.headline, '同卷恢复续跑和编译卷独立复测');
  assert.equal(multi.totalCount, 3);
  assert.equal(multi.extraCount, 2);
  assert.equal(multi.headChip, '等长命令 +2');
  assert.match(multi.timing, /^已跑 12 分钟$/u);

  // S4：多条长命令时 headline 只写主条标题，不再拼接“等 2 条”导致和 +1 角标重复计数
  const twoBgs = Wake.resolveTopicWakeState({
    topic: {
      key: 't2bg',
      bg_commands: [
        {
          id: 'bg-111111',
          kind: 'managed',
          label: '数据清洗脚本',
          command: 'python3 clean.py',
          log_path: '',
          log_activity: { exists: false },
          started_at: NOW - 300,
          state: 'running',
          can_stop: true,
        },
        {
          id: 'bg-222222',
          kind: 'managed',
          label: '评测回归脚本',
          command: 'python3 eval.py',
          log_path: '',
          log_activity: { exists: false },
          started_at: NOW - 120,
          state: 'running',
          can_stop: true,
        },
      ],
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(twoBgs.headline, '数据清洗脚本');
  assert.doesNotMatch(twoBgs.headline, /等 2 条/u);
  assert.equal(twoBgs.totalCount, 2);
  assert.equal(twoBgs.extraCount, 1);

  // S4 & S8：多条周期任务同样不重复计数，文案写“最近交给这里的周期任务”
  const twoScheds = Wake.resolveTopicWakeState({
    topic: {
      key: 't2sc',
      bound_schedules: [
        { id: 'aa112233', title: '早间巡检', rule_text: '每天 09:00', enabled: true, next_at: NOW + 3600 },
        { id: 'bb445566', title: '晚间汇总', rule_text: '每天 21:00', enabled: true, next_at: NOW + 7200 },
      ],
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(twoScheds.tag, '最近交给这里的周期任务');
  assert.equal(twoScheds.headline, '早间巡检');
  assert.doesNotMatch(twoScheds.headline, /等 2 项/u);
  assert.equal(twoScheds.extraCount, 1);
  assert.equal(twoScheds.headChip, '周期任务 +1');

  // S3：条件回看 what 末尾带“（条件满足就提前：…）”时自动去重
  const dedupRevisit = Wake.resolveTopicWakeState({
    topic: {
      key: 't-cond',
      revisit: {
        at: NOW + 1800,
        what: '检查 20 份答卷（条件满足就提前：curl -fsS http://127.0.0.1/s）',
        set_at: NOW - 60,
        running: false,
        check: { every: 5, when: 'ok', run_text: 'curl -fsS http://127.0.0.1/s', next_at: NOW + 240, runs: 3, errors: 0 },
      },
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(dedupRevisit.tag, '条件回看');
  assert.equal(dedupRevisit.headline, '检查 20 份答卷');
  assert.equal(Wake.revisitGoalText(dedupRevisit.revisit), '检查 20 份答卷');

  // 停掉长命令后立刻切到条件回看；再取消回看后归零
  const afterStopBg = Wake.resolveTopicWakeState({
    topic: {
      key: 't1967',
      bg_commands: [
        {
          id: 'bg-102a3e',
          kind: 'managed',
          label: '同卷恢复续跑',
          command: 'python3 eval.py',
          log_path: '',
          log_activity: { exists: false },
          started_at: NOW - 720,
          state: 'running',
          can_stop: true,
        },
      ],
      revisit: {
        at: NOW + 1800,
        what: '检查答卷',
        set_at: NOW - 60,
        running: false,
        check: { every: 5, when: 'ok', run_text: 'curl -fsS http://127.0.0.1/s', next_at: NOW + 240, runs: 3, errors: 0 },
      },
    },
    cancelledRevisits: new Set(),
    stoppedBgMarks: new Set(['t1967@bg-102a3e']),
    now: NOW,
  });
  assert.equal(afterStopBg.primaryKind, 'revisit');
  assert.equal(afterStopBg.tag, '条件回看');
  assert.equal(afterStopBg.totalCount, 1);

  const afterCancelBoth = Wake.resolveTopicWakeState({
    topic: {
      key: 't1967',
      revisit: { at: NOW + 1800, what: '检查答卷', set_at: NOW - 60, running: false },
    },
    cancelledRevisits: new Set([`t1967@${NOW - 60}`]),
    stoppedBgMarks: new Set(),
    now: NOW,
  });
  assert.equal(afterCancelBoth.active, false);
});

test('B1 防回归：绝不按回答正文猜触发来源（覆盖普通回答、旧版带插话 bridge_wake 与负责人 wake）', () => {
  // 1. 普通用户提问后的回答正文恰好以「⏰ 周期任务…」开头，绝不能标成周期任务
  assert.equal(
    Wake.resolveTurnAutoWake({
      role: 'agent',
      body: '⏰ 周期任务「每日评测汇总」明早 09:00 会按规则跑，我先把巡检逻辑写清了。',
    }),
    null,
  );
  // 2. 普通回答正文引用 [Bridge 叫醒] 字样，也绝不能标成长命令结束
  assert.equal(
    Wake.resolveTurnAutoWake({
      role: 'agent',
      body: '[Bridge 叫醒] 这个话题起的长命令有结束的了：\n- 示例任务（bg-102a3e）；退出码 0',
    }),
    null,
  );
  // 3. 旧版无 auto_wake 且中间插了用户话（无并入触发行）的 bridge_wake 回答，正文提到长命令与超时提醒也不能误猜
  assert.equal(
    Wake.resolveTurnAutoWake({
      role: 'agent',
      source: 'bridge_wake',
      auto: true,
      body: '看了一眼：后台长命令还在跑，第 2 次超时提醒之后日志仍在增长。',
    }),
    null,
  );
  // 4. inferLegacyAutoWake 自身也对 agent 角色显式返回 null
  assert.equal(
    Wake.inferLegacyAutoWake({
      role: 'agent',
      body: '⏰ 周期任务「每日评测汇总」',
    }),
    null,
  );
  // 5. 负责人自醒轮（source=wake / lead_wake）不走回答头来源标签，沿用原有「同步进展」
  assert.equal(
    Wake.resolveTurnAutoWake({
      role: 'agent',
      source: 'wake',
      auto: true,
      auto_wake: { kind: 'lead_wake', summary: '负责人按巡检同步进展' },
      body: '已完成例行巡检',
    }),
    null,
  );
  // 6. 旧数据仅带 source=schedule、无 auto_wake 也无触发行时，只泛化标“周期任务”，不解析回答正文
  assert.deepEqual(
    Wake.resolveTurnAutoWake({
      role: 'agent',
      source: 'schedule',
      auto: true,
      body: '这里是普通汇报正文，不该被当成触发详情。',
    }),
    { kind: 'schedule', label: '周期任务', summary: '', detail: '' },
  );
});

test('历史系统触发轮次解析与 systemTurn 截断前保留原触发详情并过滤模型指令尾巴', () => {
  const longTrigger = {
    key: 'ev-1',
    seq: 10,
    role: 'owner',
    source: 'bridge_wake',
    auto: true,
    body: `[Bridge 叫醒] 这个话题起的长命令有结束的了：\n- 同卷恢复续跑和编译卷独立复测（bg-3100f4）；退出码 0；已跑 12 分钟\n先看日志末尾判断结果，不要凭猜测下结论。`,
    display: '这个话题起的长命令有结束的了',
  };
  const ev = Sys.asSystemEvent(longTrigger);
  assert.equal(ev.role, 'event');
  assert.equal(ev.auto_wake?.kind, 'bg_exit');
  assert.match(ev.auto_wake?.detail ?? '', /退出码 0/u);
  assert.doesNotMatch(ev.auto_wake?.detail ?? '', /先看日志末尾判断结果/u);

  const resolved = Wake.resolveTurnAutoWake({ role: 'agent', body: '已核对完成' }, ev);
  assert.equal(resolved?.kind, 'bg_exit');
  assert.equal(resolved?.label, '长命令结束');
  assert.match(resolved?.detail ?? '', /退出码 0/u);

  // S5：真实 revisits.WAKE_MET 尾部指令句（带逗号）也应被前端旧数据兜底过滤
  const condEv = Sys.asSystemEvent({
    key: 'ev-2',
    seq: 12,
    role: 'owner',
    source: 'bridge_wake',
    auto: true,
    body:
      '[Bridge 叫醒] 你约的条件满足了，提前回来看：盯合并门禁\n\n' +
      '满足方式：命令返回 0\n检查命令：curl -fsS http://127.0.0.1/status\n最近输出：ready\n\n' +
      '先看现在的状态，照常回复。还要接着等，就再写 revisit。',
  });
  assert.equal(condEv.auto_wake?.kind, 'revisit_check');
  assert.doesNotMatch(condEv.auto_wake?.detail ?? '', /先看现在的状态/u);
  assert.doesNotMatch(condEv.auto_wake?.detail ?? '', /再写 revisit/u);
  assert.match(condEv.auto_wake?.detail ?? '', /ready/u);
});

test('pairTopicWakeTriggers：吸收相邻非高亮系统触发行并保留深链高亮与 handover 行', () => {
  const rows = [
    {
      kind: 'act',
      key: 'act-wake-1',
      actKind: 'system',
      tier: 3,
      pinned: false,
      bucket: 'system',
      turn: { key: 't-ev-1', seq: 20, role: 'event', source: 'bridge_wake', body: '长命令已结束' },
      group: { owner: [], agent: { key: 't-ev-1', seq: 20, role: 'event', body: '' }, n: 0 },
      at: NOW - 100,
    },
    {
      kind: 'dialog',
      key: 'dlg-1',
      autoReport: true,
      group: { owner: [], agent: { key: 't-ag-1', seq: 21, role: 'agent', body: '复测通过' }, n: 1 },
      at: NOW - 90,
    },
    {
      kind: 'act',
      key: 'act-handover',
      actKind: 'system',
      tier: 3,
      pinned: false,
      bucket: 'handover',
      turn: { key: 't-ho-1', seq: 22, role: 'event', source: 'handover', body: '转给管家' },
      group: { owner: [], agent: null, n: 0 },
      at: NOW - 50,
    },
    {
      kind: 'dialog',
      key: 'dlg-2',
      autoReport: false,
      group: { owner: [], agent: { key: 't-ag-2', seq: 23, role: 'agent', body: '管家收到' }, n: 2 },
      at: NOW - 40,
    },
  ];
  const paired = Wake.pairTopicWakeTriggers(rows, { unreadLineKey: 't-ev-1' });
  assert.equal(paired.skipKeys.has('act-wake-1'), true);
  assert.equal(paired.triggerByDialogKey.get('dlg-1')?.key, 't-ev-1');
  assert.equal(paired.transferredLineDialogKey, 'dlg-1');
  assert.equal(paired.skipKeys.has('act-handover'), false);

  // 高亮目标行不被吸收
  const withHl = Wake.pairTopicWakeTriggers(rows, { isHighlighted: (r) => r.key === 'act-wake-1' });
  assert.equal(withHl.skipKeys.has('act-wake-1'), false);
});

test('静态门禁：名词表 B2、S2/S10 逻辑、@layer、零裸色、零橙色占用与共享操作入口', () => {
  const tsx = readCv('TopicAutoWakeBar.tsx');
  const wakeTs = readCv('autoWake.ts');
  const actRow = readCv('ActRow.tsx');
  const css = readCv('topic-auto-wake.css');

  // B2 名词表防回潮：渲染文案中禁止出现已退词与内部词
  for (const [name, src] of [['TopicAutoWakeBar.tsx', tsx], ['autoWake.ts', wakeTs]]) {
    assert.doesNotMatch(src, /后台命令/u, `${name} 应统一用「长命令」而非「后台命令」`);
    assert.doesNotMatch(src, /自动拉起/u, `${name} 不应出现未登记词「自动拉起」`);
    assert.doesNotMatch(src, /守候/u, `${name} 不应出现未登记词「守候」`);
    assert.doesNotMatch(src, /负责人叫醒/u, `${name} 不应出现内部词「负责人叫醒」`);
  }
  // autoWake.ts 除历史输入匹配正则（[Bridge 叫醒]）外，所有展示文案均不得带“叫醒”
  assert.doesNotMatch(tsx, /准备叫醒|叫醒/u, 'TopicAutoWakeBar.tsx 不得把内部词「叫醒」展示到界面');
  // S10：单行且 detail === summary 时不重复挂展开按钮
  assert.match(tsx, /wake\.detail\.includes\('\\n'\) \|\| !wake\.summary \|\| wake\.detail !== wake\.summary/u);
  // S2：未并入的触发行在 ActRow 里按 auto_wake/legacy 细分子类标签
  assert.match(actRow, /autoWakeLabel/u);
  assert.match(actRow, /inferLegacyAutoWake/u);

  assert.match(tsx, /kind:\s*'revisit_cancel'/u);
  assert.match(tsx, /kind:\s*'bg_stop'/u);
  assert.match(tsx, /putCancelled\(/u);
  assert.match(tsx, /putStopped\(/u);
  assert.match(css, /@layer ui\s*\{/u);
  assert.match(css, /@layer phone\s*\{/u);
  assert.match(css, /@layer state\s*\{[\s\S]*\.cv\.m\.kb-open\s+\.twk-dock\s*\{\s*display:\s*none;/u);
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, '禁止裸 hex 色值');
  assert.doesNotMatch(css, /--ui-warn|--cv-tone-warn/u, '橙色仅留给等你与可能卡住，状态条不占橙色');
  assert.doesNotMatch(css, /env\(safe-area-inset/u, '禁止直接写 env(safe-area-inset-*)');
  assert.doesNotMatch(css, /\d+vh\b/u, '禁止裸 vh，用 dvh');
});
