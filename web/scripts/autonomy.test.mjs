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

test('resolveAutonomyState 与新纯函数：覆盖倒计时 HH:MM:SS、进度条、近期账本、超时轻提醒、自定义分钟校验与免打扰恢复', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 等宽倒计时与进度条
  assert.equal(A.formatClockHms(3661), '01:01:01');
  assert.equal(A.formatClockHms(0), '00:00:00');
  assert.equal(A.formatClockHms(-5), '00:00:00');
  assert.equal(A.busyProgressPercent(3600, 7200), 50);
  assert.equal(A.busyProgressPercent(60, 7200), 4, '极少剩余时保底 4% 细条可见');
  assert.equal(A.busyProgressPercent(0, 7200), 0);

  // 2. 近期自动推进相对时间与账本摘要（含 0 条、有在做、超 20 条显式截断标记）
  assert.equal(A.formatRelativeRecent(DAY - 20, DAY), '刚刚');
  assert.equal(A.formatRelativeRecent(DAY - 14 * 60, DAY), '14 分钟前');
  assert.equal(A.formatRelativeRecent(DAY - 2 * 3600, DAY), '2 小时前');
  assert.equal(A.formatRelativeRecent(Date.parse('2026-12-11T01:18:00+08:00') / 1000, DAY), '昨天 01:18');

  const emptySum = A.recentSummary([], 0, DAY, true);
  assert.equal(emptySum.empty, true);
  assert.equal(emptySum.title, '近 7 天没有自动推进记录');
  const unsupportedSum = A.recentSummary([], 0, DAY, false);
  assert.equal(unsupportedSum.empty, true);
  assert.equal(unsupportedSum.title, '近期自动推进记录暂时看不到');

  const sampleRecent = [
    {
      token: 'tok-1',
      topic_key: 't-1842',
      topic_number: 1842,
      title: '样式与静态门禁收尾检查',
      pick: '先跑受影响单测再收口（推荐）',
      mode: 'busy',
      at: DAY - 14 * 60,
      state: 'running',
      state_label: '在做',
      can_stop: true,
      can_override: true,
    },
    {
      token: 'tok-2',
      topic_key: 't-1839',
      topic_number: 1839,
      title: '前端构建缓存路径清理确认',
      pick: '保留默认缓存目录（推荐）',
      mode: 'night',
      at: DAY - 3 * 3600,
      state: 'done',
      state_label: '已做完',
      can_stop: false,
      can_override: true,
    },
  ];
  const fullSum = A.recentSummary(sampleRecent, 25, DAY);
  assert.equal(fullSum.empty, false);
  assert.equal(fullSum.title, '近 7 天自动推进 25 条');
  assert.equal(fullSum.sub, '最近 14 分钟前 · 1 条在做');
  assert.equal(fullSum.truncated, true);

  // 3. resolveAutonomyState 透传 wait_remind / recent / recent_total / quietRow / digestRow / nightOn / busyClockHms
  const rich = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: {
        mode: 'busy',
        words: '忙碌托管中，到 16:00 回到夜间托管',
        busy_until: DAY + 101 * 60 + 52,
        busy_return_mode: 'night',
        wait_remind: {
          ...row('wait_remind', 'bridge_main_wait_remind', '超时提醒', '30', '等你超过 30 分钟就提醒一次', [
            { value: 'off', text: '关闭（默认）' },
            { value: '30', text: '等你超过 30 分钟就提醒一次' },
            { value: '60', text: '等你超过 1 小时就提醒一次' },
            { value: '120', text: '等你超过 2 小时就提醒一次' },
          ]),
          minutes: 30,
        },
        recent: sampleRecent,
        recent_total: 25,
      },
    }),
    DAY,
  );
  assert.equal(rich.nightOn, true, '忙碌托管到期回落夜间托管时，夜间自动推进开关应保持开启');
  assert.equal(rich.busyClockHms, '01:41:52');
  assert.equal(rich.busyExtendCapped, false);
  assert.equal(rich.extendSupported, true);
  assert.equal(rich.waitRemindMinutes, 30);
  assert.equal(rich.waitRemindRow?.kind, 'bridge_main_wait_remind');
  assert.equal(rich.recentSupported, true);
  assert.equal(rich.recent.length, 2);
  assert.equal(rich.recentTotal, 25);
  assert.equal(rich.quietRow?.key, 'quiet_hours');
  assert.equal(rich.digestRow?.key, 'digest_times');

  // 3b. 12 小时延长上限（N1）与无 wait_remind/recent 的中间后端（N6）
  const capped = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', busy_until: DAY + 12 * 3600 + 60, busy_return_mode: 'manual', recent: [] },
    }),
    DAY,
  );
  assert.equal(capped.busyExtendCapped, true, '剩余 >= 12 小时应标为已达延长上限');
  assert.equal(capped.extendSupported, true);

  const midBackend = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', busy_until: DAY + 3600, busy_return_mode: 'manual' },
    }),
    DAY,
  );
  assert.equal(midBackend.extendSupported, false, '无 wait_remind 与 recent 的中间版本不显示 +1 小时延长');

  // 4. 折叠头摘要（含旧后端不写不支持的忙碌等待/上限 N3）、自定义分钟校验、免打扰一键恢复与新操作 payload
  assert.equal(A.advancedParamsSummary(rich), '忙碌等 10 分 · 上限 2 次 · 汇总 09:30 / 21:30 · 超时提醒 30 分');
  const legacyState = A.resolveAutonomyState(makeAutonomyConfig({ omitAutonomy: true }), DAY);
  assert.equal(A.advancedParamsSummary(legacyState), '汇总 09:30 / 21:30', '旧后端摘要不应虚写忙碌等待和单话题上限');
  assert.equal(A.validateWaitMinutes('15', 1, 120).value, 15);
  assert.notEqual(A.validateWaitMinutes('0', 1, 120).error, '');
  assert.notEqual(A.validateWaitMinutes('121', 1, 120).error, '');
  assert.notEqual(A.validateWaitMinutes('14', 15, 480).error, '');
  assert.equal(A.validateWaitMinutes('480', 15, 480).value, 480);
  assert.deepEqual(A.quietRecoveryChoice('09:30,23:30'), { option: '', buttonLabel: '恢复 23:30–09:30' });
  assert.deepEqual(A.quietRecoveryChoice('off'), { option: '22:00-09:00', buttonLabel: '恢复 22:00–09:00' });

  assert.deepEqual(A.autonomySwitchPayload('busy_extend_1h', rich), {
    what: 'row',
    kind: 'bridge_main_autonomy_mode',
    option: 'busy_extend_1h',
  });
  assert.deepEqual(A.nightAutoTogglePayload(true, 20), {
    what: 'row',
    kind: 'bridge_main_night_auto_advance',
    option: '20',
  });
  assert.deepEqual(A.nightAutoTogglePayload(false, 20), {
    what: 'row',
    kind: 'bridge_main_night_auto_advance',
    option: 'off',
  });
  assert.deepEqual(A.waitRemindPayload('60'), {
    what: 'row',
    kind: 'bridge_main_wait_remind',
    option: '60',
  });
  assert.deepEqual(A.autoControlPayload('tok-1', 'stop'), { token: 'tok-1', stop_auto: true });
  assert.deepEqual(A.autoControlPayload('tok-1', 'override'), { token: 'tok-1', override_auto: true });
});

test('设置页、看板胶囊与问题卡源码接线、样式分层与名词表守卫', () => {
  const general = readSrc('cv', 'settings', 'GeneralTab.tsx');
  const autonomyTab = readSrc('cv', 'settings', 'AutonomyTab.tsx');
  const boundaryPop = readSrc('cv', 'settings', 'AutonomyBoundaryPopover.tsx');
  const ctlActions = readSrc('cv', 'AutoControlActions.tsx');
  const settings = readSrc('cv', 'Settings.tsx');
  const settingsHome = readSrc('cv', 'SettingsHome.tsx');
  const capsule = readSrc('cv', 'AutonomyCapsule.tsx');
  const autonomyCss = readSrc('cv', 'autonomy.css');
  const autonomyTabCss = readSrc('cv', 'autonomy-tab.css');
  const board = readSrc('cv', 'Board.tsx');
  const question = readSrc('cv', 'Question.tsx');
  const tagsCss = readSrc('cv', 'tags.css');

  // 1. GeneralTab 已瘦身，彻底迁出托管与早晚汇总/免打扰；AutonomyTab 承载方案 A 完整界面
  assert.doesNotMatch(general, /resolveAutonomyState|settings-autonomy-section|digest_times|quiet_hours/u);
  assert.match(autonomyTab, /resolveAutonomyState/u);
  assert.match(autonomyTab, /autonomy-focus-card/u);
  assert.match(autonomyTab, /autonomy-start-\$\{c\.option\}/u);
  assert.match(autonomyTab, /autonomy-busy-extend/u);
  assert.match(autonomyTab, /autonomy-busy-stop/u);
  assert.match(autonomyTab, /autonomy-audit-toggle/u);
  assert.match(autonomyTab, /autonomy-night-switch/u);
  assert.match(autonomyTab, /autonomy-quiet-warn/u);
  assert.match(autonomyTab, /autonomy-advanced-toggle/u);
  assert.match(autonomyTab, /autonomy-wait-remind-switch/u);
  assert.match(autonomyTab, /<AutoControlActions\b/u);
  assert.match(autonomyTab, /<TopicTag\b/u);
  assert.match(autonomyTab, /<Switch\b/u);
  assert.match(autonomyTab, /<Collapsible\b/u);
  assert.match(autonomyTab, /<Segmented\b/u);
  assert.match(autonomyTab, /<Select\b/u);

  // 1b. Settings.tsx / SettingsHome.tsx 接入 /settings/autonomy、暖琥珀忙碌小点与放行边界浮层
  assert.match(settings, /AUTONOMY_TAB/u);
  assert.match(settings, /settings-autonomy-busy-dot/u);
  assert.match(settings, /<AutonomyBoundaryPopover\b/u);
  assert.match(settings, /<AutonomyBoundaryPopover\s+compact\s*\/>/u);
  assert.match(settingsHome, /settings-home-autonomy-busy-dot/u);
  assert.match(boundaryPop, /from '@\/components\/ui\/popover'/u);
  assert.match(boundaryPop, /<Popover\b/u);

  // 2. AutonomyCapsule 使用 Base UI Popover，跳转至 /settings/autonomy 并挂入 Board 双端顶栏
  assert.match(capsule, /from '@\/components\/ui\/popover'/u);
  assert.match(capsule, /to="\/settings\/autonomy"/u);
  assert.match(capsule, /<Popover\b/u);
  assert.match(capsule, /<PopoverTrigger\b/u);
  assert.match(capsule, /<PopoverContent\b/u);
  assert.match(capsule, /board-autonomy-capsule/u);
  assert.match(board, /import \{ AutonomyCapsule \} from '\.\/AutonomyCapsule'/u);
  assert.match(board, /<AutonomyCapsule\s*\/>/u);
  assert.match(board, /<AutonomyCapsule\s+compact\s*\/>/u);

  // 3. Question.tsx 与 Board.tsx 接入倒计时、已自动推进结算展示与共用反悔控制组件
  assert.match(question, /questionAutoAdvance/u);
  assert.match(question, /isAutoSettledQuestion/u);
  assert.match(question, /question-auto-settled/u);
  assert.match(question, /<AutoControlActions\b/u);
  assert.match(ctlActions, /auto-control-stop/u);
  assert.match(ctlActions, /auto-control-override/u);
  assert.match(board, /questionAutoAdvance/u);
  assert.match(board, /board-question-auto-bar/u);

  // 4. autonomy.css 与 autonomy-tab.css 严格进 @layer、零裸 hex、浮层不脱流定位
  for (const [cssName, cssText] of [['autonomy.css', autonomyCss], ['autonomy-tab.css', autonomyTabCss]]) {
    const root = postcss.parse(cssText);
    root.each((node) => {
      if (node.type === 'comment') return;
      assert.equal(node.type, 'atrule', `${cssName} 顶层规则必须全部写在 @layer 内`);
      assert.equal(node.name, 'layer');
    });
    root.walkDecls((d) => {
      assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `${cssName} 禁止裸色值：${d.prop}: ${d.value}`);
    });
    root.walkRules((r) => {
      if (r.selectors.some((s) => /\.(?:aut-pop|aut-boundary-pop)\b/u.test(s) && !/\.aut-pop-/u.test(s))) {
        r.walkDecls((d) => {
          if (d.prop === 'position') assert.equal(d.value.trim(), 'relative');
          if (['top', 'right', 'bottom', 'left'].includes(d.prop)) assert.equal(d.value.trim(), 'auto');
        });
      }
    });
  }

  // 5. 新增短标签均已登记进 tags.css
  for (const cls of ['.aut-cap-pill', '.aut-pop-tag', '.q-auto-tag', '.q-auto-st-tag', '.aut-state-tag', '.aut-mode-tag', '.aut-st-tag']) {
    assert.ok(tagsCss.includes(cls), `tags.css 缺少短标签类 ${cls}`);
  }

  // 6. 名词表与后端行名一致防回潮（docs/glossary.md + settings_rows.py）
  const retired = /自治档位|托管级别|勿扰托管|夜间超时自动推进|夜间自动选|高危卡超时轻提醒|夜间自动托管|单话题连续上限|到今晚结束|夜间稳态/u;
  for (const [name, text] of [
    ['GeneralTab.tsx', general],
    ['AutonomyTab.tsx', autonomyTab],
    ['AutonomyBoundaryPopover.tsx', boundaryPop],
    ['AutoControlActions.tsx', ctlActions],
    ['AutonomyCapsule.tsx', capsule],
    ['Question.tsx', question],
    ['Board.tsx', board],
  ]) {
    assert.doesNotMatch(text, retired, `${name} 不得出现名词表已停用或与后端不一致的说法`);
  }
  const nightFoldStart = autonomyTab.indexOf('<Collapsible open={shownNightOn}>');
  const nightFoldEnd = autonomyTab.indexOf('</Collapsible>', nightFoldStart);
  assert.ok(autonomyTab.indexOf('data-testid="autonomy-quiet-row"') > nightFoldEnd, '夜间免打扰须在夜间自动推进折叠区之外，严格手动下直接可见可改');
});
