// 三档分级托管前端单测（严格手动 / 夜间托管 / 忙碌托管）：服务端字段透传、状态推导与到期回落、看板胶囊文案、
// 问题卡倒计时与已自动推进结算展示、旧后端缺省兼容、设置搜索词及源码接线守卫。
// 跑：npm run test:autonomy
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(HERE, '..');
const SRC = resolve(WEB, 'client', 'src');
const readSrc = (...parts) => readFileSync(resolve(SRC, ...parts), 'utf8');

const row = (key, kind, label, current, text, options = [], when = '') => ({
  key,
  kind,
  label,
  current,
  text,
  options,
  editable: true,
  ...(when ? { when } : {}),
});

const makeAutonomyConfig = (overrides = {}) => {
  const autonomy = {
    mode: 'manual',
    words: '严格手动',
    busy_until: null,
    busy_return_mode: null,
    night_minutes: 10,
    busy_wait_minutes: 10,
    max_per_topic: 2,
    window: '22:00-09:00',
    rows: [
      row('autonomy', 'bridge_main_autonomy_mode', '托管模式', 'manual', '严格手动（默认）', [
        { value: 'manual', text: '严格手动（默认）' },
        { value: 'night', text: '夜间托管' },
        { value: 'busy_2h', text: '忙碌 2 小时' },
        { value: 'busy_4h', text: '忙碌 4 小时' },
        { value: 'busy_today', text: '忙碌到今天结束' },
      ], '之后新发的问题卡照新模式；回到严格手动立即生效，忙碌托管到点自动回到开启前的模式'),
      row('busy_wait', 'bridge_main_busy_wait', '忙碌托管等待', '10', '10 分钟没人回就按推荐项继续（默认）', [
        { value: '5', text: '5 分钟没人回就按推荐项继续' },
        { value: '10', text: '10 分钟没人回就按推荐项继续（默认）' },
        { value: '15', text: '15 分钟没人回就按推荐项继续' },
        { value: '20', text: '20 分钟没人回就按推荐项继续' },
      ], '之后新发的问题卡生效'),
      row('auto_cap', 'bridge_main_auto_max_per_topic', '单话题上限', '2', '每个话题每段最多 2 次（默认）', [
        { value: '1', text: '每个话题每段最多 1 次' },
        { value: '2', text: '每个话题每段最多 2 次（默认）' },
        { value: '3', text: '每个话题每段最多 3 次' },
      ], '之后新发的问题卡生效'),
    ],
    ...(overrides.autonomy ?? {}),
  };
  return {
    summary: '',
    locked: '',
    more: [],
    more_note: '',
    topic: { title: '新话题', note: '', rows: [] },
    reminders: overrides.reminders ?? [
      row('digest_times', 'bridge_main_digest_times', '早晚汇总', '09:30,21:30', '早晚 09:30、21:30（默认）'),
      row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', '22:00-09:00', '22:00–09:00'),
    ],
    night_auto_advance: overrides.night_auto_advance ?? {
      ...row('night_auto_advance', 'bridge_main_night_auto_advance', '夜间自动推进', 'off', '关闭（默认）', [
        { value: 'off', text: '关闭（默认）' },
        { value: '5', text: '5 分钟没人回就按推荐项继续' },
        { value: '10', text: '10 分钟没人回就按推荐项继续' },
        { value: '20', text: '20 分钟没人回就按推荐项继续' },
        { value: '30', text: '30 分钟没人回就按推荐项继续' },
      ]),
      minutes: 0,
      window: autonomy.window,
    },
    autonomy: overrides.omitAutonomy ? undefined : autonomy,
  };
};

test('服务端 questionView 透传 auto_advance_mode 与 closed_by，非法或缺失值安全省略', async () => {
  const S = await import(resolve(WEB, 'server/modules/workbench/workbench.snapshot.ts'));
  const baseRow = {
    key: 'tok-auto-1',
    topic_key: 't1',
    turn_key: 't1:2',
    state: 'open',
    ver: 2,
    data: {
      questions: [{ id: 'q1', question: '选哪种格式？', options: [{ label: 'CSV（推荐）' }, { label: 'JSON' }] }],
      auto_advance_at: 1797055500,
      auto_advance_hint: '忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续',
      auto_advance_holdable: true,
      auto_advance_mode: 'busy',
    },
  };
  const busyView = S.questionView(baseRow);
  assert.equal(busyView.auto_advance_mode, 'busy');
  assert.equal(busyView.auto_advance_at, 1797055500);

  const nightView = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_advance_mode: 'night' } });
  assert.equal(nightView.auto_advance_mode, 'night');

  const bogusView = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_advance_mode: 'unknown' } });
  assert.equal(bogusView.auto_advance_mode, undefined);

  const settledView = S.questionView({
    ...baseRow,
    state: 'answered',
    data: { ...baseRow.data, closed_by: 'night_auto', answer: 'CSV（推荐）', closed_at: 1797055500 },
  });
  assert.equal(settledView.closed_by, 'night_auto');
});

test('resolveAutonomyState：正确推导严格手动、夜间托管、忙碌托管剩余与到点本地自动回落，兼容旧后端', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  // 2026-12-12 14:00:00 +08:00
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 默认严格手动
  const manual = A.resolveAutonomyState(makeAutonomyConfig(), DAY);
  assert.equal(manual.supported, true);
  assert.equal(manual.mode, 'manual');
  assert.equal(manual.modeLabel, '严格手动');
  assert.equal(manual.busyUntil, null);
  assert.equal(manual.quietHoursOff, false);
  assert.equal(manual.busyWaitMinutes, 10);
  assert.equal(manual.maxPerTopic, 2);
  assert.equal(manual.modeRow?.kind, 'bridge_main_autonomy_mode');
  assert.equal(manual.busyWaitRow?.kind, 'bridge_main_busy_wait');
  assert.equal(manual.capRow?.kind, 'bridge_main_auto_max_per_topic');

  // 2. 夜间托管 + 未开夜间免打扰
  const nightOff = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'night', words: '夜间托管', window: '' },
      reminders: [row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', 'off', '关闭')],
    }),
    DAY,
  );
  assert.equal(nightOff.mode, 'night');
  assert.equal(nightOff.modeLabel, '夜间托管');
  assert.equal(nightOff.quietHoursOff, true);

  // 3. 忙碌托管中（2 小时，到 16:00 回到夜间托管）
  const busyUntil = DAY + 2 * 3600;
  const busy = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: {
        mode: 'busy',
        words: '忙碌托管中，到 16:00 回到夜间托管',
        busy_until: busyUntil,
        busy_return_mode: 'night',
        busy_wait_minutes: 5,
        max_per_topic: 3,
      },
    }),
    DAY + 120, // 14:02 -> 剩 1 小时 58 分
  );
  assert.equal(busy.mode, 'busy');
  assert.equal(busy.busyUntilClock, '16:00');
  assert.equal(busy.busyLeftText, '1 小时 58 分');
  assert.equal(busy.returnMode, 'night');
  assert.equal(busy.returnModeLabel, '夜间托管');
  assert.equal(busy.busyWaitMinutes, 5);
  assert.equal(busy.maxPerTopic, 3);

  // 4. 忙碌托管到今天结束（次日 00:00）
  const midnight = Date.parse('2026-12-13T00:00:00+08:00') / 1000;
  const busyToday = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 00:00 回到严格手动', busy_until: midnight, busy_return_mode: 'manual' },
    }),
    DAY,
  );
  assert.equal(busyToday.mode, 'busy');
  assert.equal(busyToday.busyUntilClock, '次日 00:00');
  assert.equal(busyToday.returnModeLabel, '严格手动');

  // 5. 本地时钟越过 busy_until 时即时回落，不显示 0 分钟或负倒计时
  const expired = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 16:00 回到夜间托管', busy_until: busyUntil, busy_return_mode: 'night' },
    }),
    busyUntil + 10,
  );
  assert.equal(expired.mode, 'night');
  assert.equal(expired.busyUntil, null);
  assert.equal(expired.busyLeftText, '');

  // 6. 旧后端无 config.autonomy，仅推 night_auto_advance
  const legacyNight = A.resolveAutonomyState(
    makeAutonomyConfig({
      omitAutonomy: true,
      night_auto_advance: {
        ...row('night_auto_advance', 'bridge_main_night_auto_advance', '夜间自动推进', '20', '20 分钟没人回就按推荐项继续'),
        minutes: 20,
        window: '22:00-09:00',
      },
    }),
    DAY,
  );
  assert.equal(legacyNight.supported, false);
  assert.equal(legacyNight.mode, 'night');
  assert.equal(legacyNight.nightMinutes, 20);

  // 7. 缺省配置不崩
  const empty = A.resolveAutonomyState(undefined, DAY);
  assert.equal(empty.supported, false);
  assert.equal(empty.mode, 'manual');
});

test('autonomyCapsuleSummary：电脑与手机胶囊文案清晰区分三档与忙碌剩余/到期时刻', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;
  const busy = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 16:00 回到严格手动', busy_until: DAY + 7200, busy_return_mode: 'manual' },
    }),
    DAY + 1800, // 剩 1 小时 30 分
  );
  const desk = A.autonomyCapsuleSummary(busy, false);
  assert.equal(desk.tone, 'busy');
  assert.equal(desk.label, '忙碌托管');
  assert.match(desk.detail, /剩 1 小时 30 分/u);
  assert.match(desk.aria, /16:00/u);
  assert.match(desk.aria, /严格手动/u);

  const mob = A.autonomyCapsuleSummary(busy, true);
  assert.equal(mob.tone, 'busy');
  assert.equal(mob.label, '忙碌');
  assert.equal(mob.detail, '至 16:00');
});

test('questionAutoAdvance：准确区分忙碌托管与夜间托管倒计时、提醒边界、暂停态、已到点与已自动推进结算', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 忙碌托管倒计时
  const busyQ = {
    token: 'q-busy',
    topic_key: 't1',
    turn_key: 't1:1',
    state: 'open',
    answer: null,
    questions: [{ id: '1', question: '选格式？', options: [{ label: 'CSV（推荐）' }] }],
    auto_advance_at: DAY + 300, // 14:05
    auto_advance_mode: 'busy',
    auto_advance_hint: '忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续',
    auto_advance_holdable: true,
  };
  const busyInfo = A.questionAutoAdvance(busyQ, DAY, false);
  assert.equal(busyInfo?.kind, 'countdown');
  assert.equal(busyInfo?.mode, 'busy');
  assert.equal(busyInfo?.modeLabel, '忙碌托管');
  assert.equal(busyInfo?.clock, '14:05');
  assert.equal(busyInfo?.remainingText, '5 分钟');
  assert.equal(busyInfo?.due, false);
  assert.match(busyInfo?.text ?? '', /忙碌托管/u);
  assert.match(busyInfo?.boundary ?? '', /不算你本人|不写进长期决定/u);

  // 2. 倒计时不足 1 分钟与已到点
  const soon = A.questionAutoAdvance(busyQ, DAY + 265, false);
  assert.equal(soon?.remainingText, '不足 1 分钟');
  assert.equal(soon?.due, false);

  const due = A.questionAutoAdvance(busyQ, DAY + 305, false);
  assert.equal(due?.due, true);
  assert.match(due?.remainingText ?? '', /即将自动推进/u);
  assert.match(due?.text ?? '', /忙碌托管.*14:05/u);

  // 3. 点「先等我」暂停态按档区分
  const heldBusy = A.questionAutoAdvance(busyQ, DAY, true);
  assert.equal(heldBusy?.kind, 'paused');
  assert.match(heldBusy?.text ?? '', /已暂停.*忙碌托管/u);

  // 4. 夜间托管 + 旧后端缺省 auto_advance_mode 与 auto_advance_hint
  const NIGHT = Date.parse('2026-12-12T03:10:00+08:00') / 1000;
  const legacyNightQ = {
    token: 'q-night',
    topic_key: 't2',
    turn_key: 't2:1',
    state: 'open',
    answer: null,
    questions: [{ id: '1', question: '继续？', options: [{ label: '继续（推荐）' }] }],
    auto_advance_at: NIGHT + 600, // 03:20
    auto_advance_holdable: true,
  };
  const nightInfo = A.questionAutoAdvance(legacyNightQ, NIGHT, false);
  assert.equal(nightInfo?.kind, 'countdown');
  assert.equal(nightInfo?.mode, 'night');
  assert.equal(nightInfo?.modeLabel, '夜间托管');
  assert.equal(nightInfo?.clock, '03:20');
  assert.equal(nightInfo?.remainingText, '10 分钟');
  assert.match(nightInfo?.text ?? '', /夜间自动推进：03:20 前没人回，就按推荐项继续/u);
  assert.match(nightInfo?.boundary ?? '', /免打扰时段/u);

  // 5. 旧后端缺省 auto_advance_mode 但 hint 含“忙碌托管”时仍识别为 busy
  const inferredBusy = A.questionAutoAdvance(
    { ...busyQ, auto_advance_mode: undefined },
    DAY,
    false,
  );
  assert.equal(inferredBusy?.mode, 'busy');

  // 6. 已自动推进结算态（区分忙碌与夜间，并兼容缺省字段）
  const settledBusy = {
    ...busyQ,
    state: 'answered',
    closed_by: 'night_auto',
    closed_at: DAY + 300,
    answer: 'CSV（推荐）',
  };
  assert.equal(A.isAutoSettledQuestion(settledBusy), true);
  const sBusy = A.autoSettledSummary(settledBusy);
  assert.equal(sBusy.mode, 'busy');
  assert.equal(sBusy.title, '忙碌托管已自动推进');
  assert.equal(sBusy.answerText, 'CSV（推荐）');
  assert.match(sBusy.boundary, /不算.*授权|不写进长期决定/u);

  const settledNightLegacy = {
    ...legacyNightQ,
    state: 'answered',
    closed_by: 'night_auto',
    closed_at: NIGHT + 600,
    answer: '继续（推荐）',
  };
  assert.equal(A.isAutoSettledQuestion(settledNightLegacy), true);
  const sNight = A.autoSettledSummary(settledNightLegacy);
  assert.equal(sNight.mode, 'night');
  assert.equal(sNight.title, '夜间已自动推进');

  assert.equal(A.isAutoSettledQuestion({ ...legacyNightQ, state: 'answered', closed_by: 'owner' }), false);
  assert.equal(A.isAutoSettledQuestion({ ...legacyNightQ, state: 'answered' }), false);
});

test('topicText.saidLabel 区分忙碌托管自动推进与夜间自动推进，兼容无 body 的旧轮次', async () => {
  const T = await import(resolve(SRC, 'cv/topicText.ts'));
  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（忙碌托管自动推进：用户 10 分钟没回，Bridge 按推荐项替用户选的。）' }, true),
    '忙碌托管自动推进',
  );
  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（夜间自动推进：用户 10 分钟没回。）' }, true),
    '夜间自动推进',
  );
  assert.equal(T.saidLabel({ by: 'auto', body: '' }, true), '夜间自动推进');
});

test('设置页、看板胶囊与问题卡源码接线、样式分层与名词表守卫', () => {
  const general = readSrc('cv', 'settings', 'GeneralTab.tsx');
  const capsule = readSrc('cv', 'AutonomyCapsule.tsx');
  const autonomyCss = readSrc('cv', 'autonomy.css');
  const board = readSrc('cv', 'Board.tsx');
  const question = readSrc('cv', 'Question.tsx');
  const tagsCss = readSrc('cv', 'tags.css');

  // 1. GeneralTab 接入 config.autonomy 三档与三行设置
  assert.match(general, /resolveAutonomyState/u);
  assert.match(general, /settings-autonomy-section/u);
  assert.match(general, /autonomy-tier-manual/u);
  assert.match(general, /autonomy-tier-night/u);
  assert.match(general, /autonomy-tier-busy/u);
  assert.match(general, /busy_2h/u);
  assert.match(general, /busy_4h/u);
  assert.match(general, /busy_today/u);
  assert.match(general, /autonomy-quiet-warn/u);

  // 2. AutonomyCapsule 使用 Base UI Popover 并挂入 Board 双端顶栏
  assert.match(capsule, /from '@\/components\/ui\/popover'/u);
  assert.match(capsule, /<Popover\b/u);
  assert.match(capsule, /<PopoverTrigger\b/u);
  assert.match(capsule, /<PopoverContent\b/u);
  assert.match(capsule, /board-autonomy-capsule/u);
  assert.match(board, /import \{ AutonomyCapsule \} from '\.\/AutonomyCapsule'/u);
  assert.match(board, /<AutonomyCapsule\s*\/>/u);
  assert.match(board, /<AutonomyCapsule\s+compact\s*\/>/u);

  // 3. Question.tsx 与 Board.tsx 接入倒计时与已自动推进结算展示
  assert.match(question, /questionAutoAdvance/u);
  assert.match(question, /isAutoSettledQuestion/u);
  assert.match(question, /question-auto-settled/u);
  assert.match(board, /questionAutoAdvance/u);
  assert.match(board, /board-question-auto-bar/u);

  // 4. autonomy.css 严格进 @layer、零裸 hex、.aut-pop 不脱流定位
  const root = postcss.parse(autonomyCss);
  root.each((node) => {
    if (node.type === 'comment') return;
    assert.equal(node.type, 'atrule', 'autonomy.css 顶层规则必须全部写在 @layer 内');
    assert.equal(node.name, 'layer');
  });
  root.walkDecls((d) => {
    assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `autonomy.css 禁止裸色值：${d.prop}: ${d.value}`);
  });
  root.walkRules((r) => {
    if (r.selectors.some((s) => /\.aut-pop\b/u.test(s) && !/\.aut-pop-/u.test(s))) {
      r.walkDecls((d) => {
        if (d.prop === 'position') assert.equal(d.value.trim(), 'relative');
        if (['top', 'right', 'bottom', 'left'].includes(d.prop)) assert.equal(d.value.trim(), 'auto');
      });
    }
  });

  // 5. 新增短标签均已登记进 tags.css
  for (const cls of ['.aut-cap-pill', '.aut-pop-tag', '.q-auto-tag']) {
    assert.ok(tagsCss.includes(cls), `tags.css 缺少短标签类 ${cls}`);
  }

  // 6. 名词表防回潮（docs/glossary.md）
  const retired = /自治档位|托管级别|勿扰托管|夜间超时自动推进|夜间自动选/u;
  for (const [name, text] of [
    ['GeneralTab.tsx', general],
    ['AutonomyCapsule.tsx', capsule],
    ['Question.tsx', question],
    ['Board.tsx', board],
  ]) {
    assert.doesNotMatch(text, retired, `${name} 不得出现名词表已停用的说法`);
  }
});
