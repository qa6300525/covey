/** 三档托管模式（严格手动 / 夜间托管 / 忙碌托管）与等待提醒的纯逻辑推导、倒计时与文案格式化。
 *  供设置「托管与等待」页、设置搜索、看板顶部胶囊、问题卡与对话气泡共用；严格遵守名词表与旧后端缺省兼容。 */
import type {
  AutoAdvanceMode,
  AutonomyMode,
  AutonomyRecentItem,
  QuestionView,
  SettingsAutonomy,
  SettingsConfigPage,
  SettingsRow,
} from '@shared/api.interface';
import { dayKey, shortWhen } from './format';

export const AUTONOMY_MODE_KIND = 'bridge_main_autonomy_mode';
export const BUSY_WAIT_KIND = 'bridge_main_busy_wait';
export const AUTO_CAP_KIND = 'bridge_main_auto_max_per_topic';
export const NIGHT_WAIT_KIND = 'bridge_main_night_auto_advance';
export const WAIT_REMIND_KIND = 'bridge_main_wait_remind';
export const QUIET_HOURS_KIND = 'bridge_main_quiet_hours';
export const DIGEST_TIMES_KIND = 'bridge_main_digest_times';
export const BUSY_EXTEND_1H_OPTION = 'busy_extend_1h';

export const NIGHT_WAIT_PRESETS = [5, 10, 20, 30] as const;
export const BUSY_WAIT_PRESETS = [5, 10, 20, 30] as const;
export const AUTO_CAP_PRESETS = [1, 2, 3] as const;
export const WAIT_REMIND_PRESETS = [30, 60, 120] as const;
export const WAIT_MINUTES_MIN = 1;
export const WAIT_MINUTES_MAX = 120;
export const WAIT_REMIND_MIN = 15;
export const WAIT_REMIND_MAX = 480;
export const WAIT_REMIND_DEFAULT_MINUTES = 30;
/** 忙碌托管「+1 小时」延长上限（自点击时刻起最多 12 小时，与后端 core/night_auto_advance.py EXTEND_MOST 同口径） */
export const BUSY_EXTEND_MAX_SEC = 12 * 3600;

/** 托管与提醒相关下拉行 key：设置搜索结果里统一走下拉行，不套时间自定义输入 */
export const AUTONOMY_ROW_KEYS: ReadonlySet<string> = new Set([
  'autonomy',
  'busy_wait',
  'auto_cap',
  'night_auto_advance',
  'wait_remind',
]);

export const MODE_LABEL: Record<AutonomyMode, string> = {
  manual: '严格手动',
  night: '夜间托管',
  busy: '忙碌托管',
};

export interface BusySpanChoice {
  option: 'busy_2h' | 'busy_4h' | 'busy_today';
  label: string;
  shortLabel: string;
  /** 专注速启台按钮的场景文案（1 步直达开启） */
  sceneLabel: string;
  desc: string;
}

export const BUSY_SPAN_CHOICES: readonly BusySpanChoice[] = [
  { option: 'busy_2h', label: '忙碌 2 小时', shortLabel: '2 小时', sceneLabel: '开会 2 小时', desc: '2 小时后自动回落' },
  { option: 'busy_4h', label: '忙碌 4 小时', shortLabel: '4 小时', sceneLabel: '外出 4 小时', desc: '4 小时后自动回落' },
  { option: 'busy_today', label: '忙碌到今天结束', shortLabel: '到今天结束', sceneLabel: '到今天结束', desc: '次日 00:00 自动回落' },
];

export const AUTONOMY_BOUNDARY_NOTE =
  '放行边界：仅题面标明允许的常规低风险单选题会自动推进；部署、删除、花钱、对外发送、占机器与你明说要自己定的题一律等你确认，自动推进不算你本人同意或授权，也不写进长期决定。';

export interface AutonomyViewState {
  /** 后端是否已下发 config.autonomy（支持完整三档托管） */
  supported: boolean;
  /** 当前生效档位（客户端时钟越过 busy_until 后即时按回落档算） */
  mode: AutonomyMode;
  modeLabel: string;
  /** 夜间自动推进开关是否开启（夜间托管中，或忙碌托管到期后将回到夜间托管） */
  nightOn: boolean;
  /** 忙碌托管到期时刻（epoch 秒）；仅 mode === 'busy' 时非空 */
  busyUntil: number | null;
  /** 忙碌托管剩余秒数；非忙碌时为 0 */
  busyLeftSec: number;
  /** 忙碌托管剩余时长是否已达「+1 小时」延长上限（>= 12 小时） */
  busyExtendCapped: boolean;
  /** 后端是否支持忙碌托管「+1 小时」延长（与 wait_remind / recent 同版下发） */
  extendSupported: boolean;
  /** 忙碌托管等宽实时倒计时（HH:MM:SS）；非忙碌时为空串 */
  busyClockHms: string;
  /** 到期时刻展示（当天写 HH:MM，跨天写“次日 00:00”） */
  busyUntilClock: string;
  /** 忙碌托管剩余时长（如 “1 小时 58 分”“24 分钟”“不到 1 分钟”） */
  busyLeftText: string;
  /** 到点自动回落的档位 */
  returnMode: 'manual' | 'night';
  returnModeLabel: string;
  /** 夜间免打扰时段（空串表示未开启免打扰） */
  quietWindow: string;
  /** 夜间免打扰是否未开启 */
  quietHoursOff: boolean;
  nightMinutes: number;
  busyWaitMinutes: number;
  maxPerTopic: number;
  /** 超时提醒等待分钟数（0 表示关闭） */
  waitRemindMinutes: number;
  /** 后端是否下发了近期自动推进列表 */
  recentSupported: boolean;
  /** 最近 7 天自动推进记录（最多 20 条，倒序） */
  recent: readonly AutonomyRecentItem[];
  /** 最近 7 天自动推进总条数 */
  recentTotal: number;
  modeRow?: SettingsRow;
  busyWaitRow?: SettingsRow;
  capRow?: SettingsRow;
  nightWaitRow?: SettingsRow;
  waitRemindRow?: SettingsRow & { minutes: number };
  quietRow?: SettingsRow;
  digestRow?: SettingsRow;
}

/** 格式化等宽倒计时 HH:MM:SS（专注速启台大号时钟用） */
export function formatClockHms(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '00:00:00';
  const total: number = Math.floor(sec);
  const h: number = Math.floor(total / 3600);
  const m: number = Math.floor((total % 3600) / 60);
  const r: number = total % 60;
  const pad = (n: number): string => (n < 10 ? `0${n}` : String(n));
  return `${pad(h)}:${pad(m)}:${pad(r)}`;
}

/** 格式化近期自动推进的相对时间（刚刚 / N 分钟前 / N 小时前 / 昨天 HH:MM / 月-日 HH:MM） */
export function formatRelativeRecent(atSec: number, nowSec: number = Date.now() / 1000): string {
  if (!Number.isFinite(atSec) || atSec <= 0) return '';
  const diff: number = nowSec - atSec;
  if (diff >= 0 && diff < 60) return '刚刚';
  if (diff >= 60 && diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (dayKey(atSec) === dayKey(nowSec) && diff >= 3600) {
    return `${Math.floor(diff / 3600)} 小时前`;
  }
  if (dayKey(atSec) === dayKey(nowSec - 86400)) {
    const w: string = shortWhen(atSec, nowSec);
    const hm: string = w.includes(' ') ? w.slice(w.indexOf(' ') + 1) : w;
    return `昨天 ${hm}`;
  }
  return shortWhen(atSec, nowSec);
}

/** 忙碌托管细进度条百分比（4%–100%）：依据剩余秒数与已知起始跨度基准计算，避免刷新后跳格 */
export function busyProgressPercent(leftSec: number, spanHintSec = 0): number {
  if (!Number.isFinite(leftSec) || leftSec <= 0) return 0;
  const fallbackSpan: number = leftSec <= 2 * 3600 ? 2 * 3600 : leftSec <= 4 * 3600 ? 4 * 3600 : Math.max(leftSec, 8 * 3600);
  const denom: number = Math.max(leftSec, spanHintSec > 0 ? spanHintSec : fallbackSpan);
  return Math.max(4, Math.min(100, Math.round((leftSec / denom) * 1000) / 10));
}

export interface AutonomyRecentSummary {
  empty: boolean;
  title: string;
  sub: string;
  runningCount: number;
  truncated: boolean;
}

/** 近期自动推进账本折叠条的标题与副文摘要 */
export function recentSummary(
  recent: readonly AutonomyRecentItem[],
  recentTotal: number,
  nowSec: number = Date.now() / 1000,
  recentSupported = true,
): AutonomyRecentSummary {
  if (!recentSupported) {
    return {
      empty: true,
      title: '近期自动推进记录暂时看不到',
      sub: '当前服务版本暂未推送，可在早晚汇总和话题页核对',
      runningCount: 0,
      truncated: false,
    };
  }
  const total: number = Math.max(recentTotal, recent.length);
  if (total === 0 || recent.length === 0) {
    return {
      empty: true,
      title: '近 7 天没有自动推进记录',
      sub: '开启托管后，这里会记下每笔自动推进，可随时停下来或改选',
      runningCount: 0,
      truncated: false,
    };
  }
  const runningCount: number = recent.filter((x) => x.state === 'running').length;
  const latestText: string = formatRelativeRecent(recent[0].at, nowSec);
  const subParts: string[] = [];
  if (latestText) subParts.push(`最近 ${latestText}`);
  if (runningCount > 0) subParts.push(`${runningCount} 条在做`);
  return {
    empty: false,
    title: `近 7 天自动推进 ${total} 条`,
    sub: subParts.join(' · '),
    runningCount,
    truncated: total > recent.length,
  };
}

/** 自定义等待 / 超时轻提醒分钟数的前端预检（与后端 parse_busy_wait / parse_wait_remind 口径一致） */
export function validateWaitMinutes(raw: string, min: number, max: number): { value: number | null; error: string } {
  const s: string = raw.trim();
  if (!s || !/^\d+$/u.test(s)) return { value: null, error: `请填 ${min} 到 ${max} 之间的整数分钟` };
  const n: number = Number.parseInt(s, 10);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    return { value: null, error: `请填 ${min} 到 ${max} 之间的整数分钟` };
  }
  return { value: n, error: '' };
}

/** 低频「等待与提醒参数」折叠头的生效摘要（仅汇总后端实际下发支持的项） */
export function advancedParamsSummary(
  state: Pick<
    AutonomyViewState,
    'busyWaitRow' | 'busyWaitMinutes' | 'capRow' | 'maxPerTopic' | 'digestRow' | 'waitRemindRow' | 'waitRemindMinutes'
  >,
): string {
  const parts: string[] = [];
  if (state.busyWaitRow) parts.push(`忙碌等 ${state.busyWaitMinutes} 分`);
  if (state.capRow) parts.push(`上限 ${state.maxPerTopic} 次`);
  if (state.digestRow) {
    const cur: string = state.digestRow.current.trim();
    parts.push(!cur || cur === 'off' ? '汇总已关' : `汇总 ${cur.replace(/,/gu, ' / ')}`);
  }
  if (state.waitRemindRow) {
    parts.push(state.waitRemindMinutes > 0 ? `超时提醒 ${state.waitRemindMinutes} 分` : '超时提醒关');
  }
  return parts.join(' · ');
}

/** 夜间免打扰冲突条「一键恢复」目标选项与按钮文案：早晚汇总有两档以上时恢复跟随汇总，否则直接恢复 22:00-09:00 */
export function quietRecoveryChoice(digestCurrent: string | undefined): { option: string; buttonLabel: string } {
  const raw: string = (digestCurrent ?? '').trim();
  const times: string[] = raw && raw.toLowerCase() !== 'off'
    ? raw.split(/[，,]+/u).map((x) => x.trim()).filter(Boolean)
    : [];
  if (times.length >= 2) {
    const sorted: string[] = [...times].sort();
    const start: string = sorted[sorted.length - 1];
    const end: string = sorted[0];
    return { option: '', buttonLabel: `恢复 ${start}–${end}` };
  }
  return { option: '22:00-09:00', buttonLabel: '恢复 22:00–09:00' };
}

/** 格式化到期时刻：上海时区；当天写 HH:MM，跨到次日标出“次日 HH:MM”，更远写月-日 时:分 */
export function formatExpiryClock(untilSec: number, nowSec: number): string {
  const w: string = shortWhen(untilSec, nowSec);
  if (!w) return '';
  if (dayKey(untilSec) === dayKey(nowSec)) return w;
  const hm: string = w.includes(' ') ? w.slice(w.indexOf(' ') + 1) : w;
  return dayKey(untilSec) === dayKey(nowSec + 86400) ? `次日 ${hm}` : w;
}

/** 格式化剩余倒计时（用于忙碌托管胶囊与问题卡倒计时，按分钟单调递减，不跳 1 分钟） */
export function formatRemainingDuration(sec: number, compact = false): string {
  if (!Number.isFinite(sec) || sec <= 0) return '';
  if (sec < 60) return compact ? '不到 1 分' : '不到 1 分钟';
  const mins: number = Math.floor(sec / 60);
  if (mins < 60) return compact ? `${mins} 分` : `${mins} 分钟`;
  const h: number = Math.floor(mins / 60);
  const m: number = mins % 60;
  if (m === 0) return `${h} 小时`;
  return `${h} 小时 ${m} 分`;
}

/** 结合客户端当前时钟（epoch 秒）推导托管状态，兼容旧后端（仅推 night_auto_advance）与缺省字段 */
export function resolveAutonomyState(
  config: SettingsConfigPage | null | undefined,
  nowSec: number = Date.now() / 1000,
): AutonomyViewState {
  const reminders: SettingsRow[] = Array.isArray(config?.reminders) ? config.reminders : [];
  const quietRow: SettingsRow | undefined = reminders.find((r: SettingsRow) => r.key === 'quiet_hours' || r.kind === QUIET_HOURS_KIND);
  const digestRow: SettingsRow | undefined = reminders.find((r: SettingsRow) => r.key === 'digest_times' || r.kind === DIGEST_TIMES_KIND);
  const quietRowOff: boolean = quietRow?.current === 'off';
  const nightRow = config?.night_auto_advance;
  const aut: SettingsAutonomy | undefined = config?.autonomy;

  if (!aut) {
    const nightOn: boolean = !!nightRow && nightRow.current !== 'off';
    const mode: AutonomyMode = nightOn ? 'night' : 'manual';
    const quietWindow: string = typeof nightRow?.window === 'string' ? nightRow.window : '';
    const parsedNight: number = typeof nightRow?.minutes === 'number' && nightRow.minutes > 0
      ? nightRow.minutes
      : Number.parseInt(nightRow?.current ?? '', 10) || 10;
    return {
      supported: false,
      mode,
      modeLabel: MODE_LABEL[mode],
      nightOn,
      busyUntil: null,
      busyLeftSec: 0,
      busyExtendCapped: false,
      extendSupported: false,
      busyClockHms: '',
      busyUntilClock: '',
      busyLeftText: '',
      returnMode: 'manual',
      returnModeLabel: MODE_LABEL.manual,
      quietWindow,
      quietHoursOff: quietRowOff || !quietWindow,
      nightMinutes: parsedNight,
      busyWaitMinutes: 10,
      maxPerTopic: 2,
      waitRemindMinutes: 0,
      recentSupported: false,
      recent: [],
      recentTotal: 0,
      nightWaitRow: nightRow,
      quietRow,
      digestRow,
    };
  }

  const rows: SettingsRow[] = Array.isArray(aut.rows) ? aut.rows : [];
  const modeRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTONOMY_MODE_KIND || r.key === 'autonomy');
  const busyWaitRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === BUSY_WAIT_KIND || r.key === 'busy_wait');
  const capRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTO_CAP_KIND || r.key === 'auto_cap');
  const waitRemindRow = aut.wait_remind;
  const waitRemindMinutes: number = waitRemindRow
    ? (typeof waitRemindRow.minutes === 'number' && waitRemindRow.minutes > 0
      ? waitRemindRow.minutes
      : waitRemindRow.current !== 'off'
        ? (Number.parseInt(waitRemindRow.current, 10) || 0)
        : 0)
    : 0;
  const recentSupported: boolean = Array.isArray(aut.recent);
  const recent: AutonomyRecentItem[] = recentSupported ? (aut.recent as AutonomyRecentItem[]) : [];
  const recentTotal: number = typeof aut.recent_total === 'number' && aut.recent_total >= recent.length
    ? aut.recent_total
    : recent.length;

  const returnMode: 'manual' | 'night' = aut.busy_return_mode === 'night' ? 'night' : 'manual';
  const rawBusyUntil: number | null = typeof aut.busy_until === 'number' && Number.isFinite(aut.busy_until) ? aut.busy_until : null;
  const busyActive: boolean = aut.mode === 'busy' && rawBusyUntil !== null && nowSec < rawBusyUntil;
  const effectiveMode: AutonomyMode = aut.mode === 'busy'
    ? (busyActive ? 'busy' : returnMode)
    : aut.mode === 'night' ? 'night' : 'manual';
  const busyUntil: number | null = effectiveMode === 'busy' ? rawBusyUntil : null;
  const busyLeftSec: number = busyUntil !== null ? Math.max(0, busyUntil - nowSec) : 0;
  const busyExtendCapped: boolean = busyUntil !== null && busyLeftSec >= BUSY_EXTEND_MAX_SEC;
  const extendSupported: boolean = Boolean(aut.wait_remind || recentSupported);
  const quietWindow: string = typeof aut.window === 'string' ? aut.window : (typeof nightRow?.window === 'string' ? nightRow.window : '');
  const nightOn: boolean = effectiveMode === 'night' || (effectiveMode === 'busy' && returnMode === 'night');

  return {
    supported: true,
    mode: effectiveMode,
    modeLabel: MODE_LABEL[effectiveMode],
    nightOn,
    busyUntil,
    busyLeftSec,
    busyExtendCapped,
    extendSupported,
    busyClockHms: busyUntil !== null ? formatClockHms(busyLeftSec) : '',
    busyUntilClock: busyUntil !== null ? formatExpiryClock(busyUntil, nowSec) : '',
    busyLeftText: busyUntil !== null ? formatRemainingDuration(busyLeftSec) : '',
    returnMode,
    returnModeLabel: MODE_LABEL[returnMode],
    quietWindow,
    quietHoursOff: quietRowOff || !quietWindow,
    nightMinutes: typeof aut.night_minutes === 'number' && aut.night_minutes > 0 ? aut.night_minutes : 10,
    busyWaitMinutes: typeof aut.busy_wait_minutes === 'number' && aut.busy_wait_minutes > 0 ? aut.busy_wait_minutes : 10,
    maxPerTopic: typeof aut.max_per_topic === 'number' && aut.max_per_topic > 0 ? aut.max_per_topic : 2,
    waitRemindMinutes,
    recentSupported,
    recent,
    recentTotal,
    modeRow,
    busyWaitRow,
    capRow,
    nightWaitRow: nightRow,
    waitRemindRow,
    quietRow,
    digestRow,
  };
}

export interface AutonomyCapsuleView {
  tone: 'neutral' | 'night' | 'busy';
  label: string;
  detail: string;
  aria: string;
  warnQuiet: boolean;
}

/** 看板顶部托管胶囊的展示文本（电脑与手机共用同一真源） */
export function autonomyCapsuleSummary(state: AutonomyViewState, compact: boolean): AutonomyCapsuleView {
  if (state.mode === 'busy') {
    const label = compact ? '忙碌' : '忙碌托管';
    const clockShort: string = state.busyUntilClock.replace(/^次日\s+/u, '');
    const detail: string = compact
      ? (clockShort ? `至 ${clockShort}` : state.busyLeftText ? `剩 ${state.busyLeftText}` : '')
      : (state.busyLeftText ? `剩 ${state.busyLeftText}` : state.busyUntilClock ? `至 ${state.busyUntilClock}` : '');
    const aria = `托管模式：忙碌托管，${state.busyLeftText ? `剩余 ${state.busyLeftText}，` : ''}${state.busyUntilClock ? `到 ${state.busyUntilClock} 回到${state.returnModeLabel}` : ''}，点击切换`;
    return { tone: 'busy', label, detail, aria, warnQuiet: false };
  }
  if (state.mode === 'night') {
    const warnQuiet: boolean = state.quietHoursOff;
    return {
      tone: 'night',
      label: '夜间托管',
      detail: !compact && warnQuiet ? '未开免打扰' : '',
      aria: warnQuiet
        ? '托管模式：夜间托管（当前未开夜间免打扰，开启后才会生效），点击切换'
        : `托管模式：夜间托管${state.quietWindow ? `（${state.quietWindow}）` : ''}，点击切换`,
      warnQuiet,
    };
  }
  return {
    tone: 'neutral',
    label: '严格手动',
    detail: '',
    aria: '托管模式：严格手动，全部问题卡等你本人确认，点击切换',
    warnQuiet: false,
  };
}

/** 推断问题项所属自动推进档位（优先认 auto_advance_mode，兼容旧后端按提示文案兜底） */
export function inferQuestionAutoMode(
  q: Pick<QuestionView, 'auto_advance_mode' | 'auto_advance_hint'>,
): AutoAdvanceMode {
  if (q.auto_advance_mode === 'busy' || q.auto_advance_mode === 'night') return q.auto_advance_mode;
  if (typeof q.auto_advance_hint === 'string' && q.auto_advance_hint.includes('忙碌托管')) return 'busy';
  return 'night';
}

export interface QuestionAutoAdvanceView {
  kind: 'countdown' | 'paused';
  mode: AutoAdvanceMode;
  modeLabel: string;
  clock: string;
  remainingText: string;
  due: boolean;
  /** 话题页问题卡主提示文案 */
  text: string;
  /** 看板问题卡精简提示文案 */
  boardText: string;
  /** 提醒边界说明（区别夜间免打扰与忙碌托管边界） */
  boundary: string;
}

const QUESTION_BOUNDARY: Record<AutoAdvanceMode, string> = {
  busy: '忙碌托管仅对常规低风险单选题生效，不算你本人同意或授权，也不写进长期决定',
  night: '仅在夜间免打扰时段对常规低风险单选题生效，不算你本人同意或授权，也不写进长期决定',
};

/** 计算 open 问题卡的倒计时或暂停展示信息；不计划自动推进时返回 null */
export function questionAutoAdvance(
  q: Pick<QuestionView, 'state' | 'auto_advance_at' | 'auto_advance_mode' | 'auto_advance_hint' | 'auto_advance_holdable'>,
  nowSec: number = Date.now() / 1000,
  heldLocally = false,
): QuestionAutoAdvanceView | null {
  if (q.state !== 'open') return null;
  const mode: AutoAdvanceMode = inferQuestionAutoMode(q);
  const modeLabel: string = MODE_LABEL[mode];
  const hasDeadline: boolean = typeof q.auto_advance_at === 'number' && Number.isFinite(q.auto_advance_at);

  if (heldLocally) {
    const text = mode === 'busy'
      ? '已暂停本题忙碌托管自动推进，会一直等你回复'
      : '已暂停本题夜间自动推进，会一直等你回复';
    return {
      kind: 'paused',
      mode,
      modeLabel,
      clock: '',
      remainingText: '',
      due: false,
      text,
      boardText: text,
      boundary: '',
    };
  }

  if (hasDeadline) {
    const at: number = q.auto_advance_at as number;
    const clock: string = shortWhen(at, nowSec);
    const leftSec: number = at - nowSec;
    const due: boolean = leftSec <= 0;
    const remainingText: string = due
      ? '即将自动推进'
      : leftSec < 60
        ? '不足 1 分钟'
        : formatRemainingDuration(leftSec);
    const fallbackText: string = mode === 'busy'
      ? `忙碌托管：${clock} 前没人回，就按推荐项继续`
      : `夜间自动推进：${clock} 前没人回，就按推荐项继续`;
    const text: string = due
      ? `${modeLabel}：已到 ${clock}，即将按推荐项继续`
      : (q.auto_advance_hint || fallbackText);
    const boardText: string = due
      ? `已到 ${clock}，即将按推荐项继续`
      : `剩 ${remainingText} · ${clock} 前没人回按推荐继续`;
    return {
      kind: 'countdown',
      mode,
      modeLabel,
      clock,
      remainingText,
      due,
      text,
      boardText,
      boundary: QUESTION_BOUNDARY[mode],
    };
  }

  if (typeof q.auto_advance_hint === 'string' && q.auto_advance_hint.trim()) {
    const text: string = q.auto_advance_hint.trim();
    return {
      kind: 'paused',
      mode,
      modeLabel,
      clock: '',
      remainingText: '',
      due: false,
      text,
      boardText: text,
      boundary: '',
    };
  }
  return null;
}

/** 该问题卡是否已由托管模式自动推进结算（兼容旧后端缺省 closed_by） */
export function isAutoSettledQuestion(
  q: Pick<QuestionView, 'state' | 'closed_by'> | null | undefined,
): boolean {
  return !!q && q.state === 'answered' && q.closed_by === 'night_auto';
}

export interface AutoSettledSummary {
  mode: AutoAdvanceMode;
  modeLabel: string;
  title: string;
  answerText: string;
  boundary: string;
}

/** 已自动推进问题卡的结算展示文案（区分忙碌托管与夜间托管） */
export function autoSettledSummary(
  q: Pick<QuestionView, 'auto_advance_mode' | 'auto_advance_hint' | 'answer'>,
): AutoSettledSummary {
  const mode: AutoAdvanceMode = inferQuestionAutoMode(q);
  const answerText: string = typeof q.answer === 'string' ? q.answer.trim() : '';
  return {
    mode,
    modeLabel: MODE_LABEL[mode],
    title: mode === 'busy' ? '忙碌托管已自动推进' : '夜间已自动推进',
    answerText,
    boundary: '这不是你本人的回答，不算同意或授权，也不写进长期决定；如需调整，直接在话题里说明。',
  };
}

/** 构造三档切换设置操作 payload；旧后端无 config.autonomy 时回退到 night_auto_advance 行 */
export function autonomySwitchPayload(
  option: 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today' | typeof BUSY_EXTEND_1H_OPTION,
  state: Pick<AutonomyViewState, 'supported' | 'nightMinutes'>,
): Record<string, unknown> {
  if (state.supported) {
    return { what: 'row', kind: AUTONOMY_MODE_KIND, option };
  }
  return {
    what: 'row',
    kind: NIGHT_WAIT_KIND,
    option: option === 'night' ? String(state.nightMinutes || 10) : 'off',
  };
}

/** 构造夜间自动推进开关 / 等待分钟数操作 payload（忙碌托管开着时后端只改到期回落档，不中断倒计时） */
export function nightAutoTogglePayload(on: boolean, minutes: number): Record<string, unknown> {
  return {
    what: 'row',
    kind: NIGHT_WAIT_KIND,
    option: on ? String(minutes > 0 ? minutes : 10) : 'off',
  };
}

/** 构造超时提醒设置操作 payload */
export function waitRemindPayload(option: string): Record<string, unknown> {
  return { what: 'row', kind: WAIT_REMIND_KIND, option };
}

/** 构造自动推进反悔动作（停下来 / 改选）的 answer outbox payload */
export function autoControlPayload(token: string, action: 'stop' | 'override'): Record<string, unknown> {
  return action === 'override'
    ? { token, override_auto: true }
    : { token, stop_auto: true };
}
