/** 三档托管模式（严格手动 / 夜间托管 / 忙碌托管）的纯逻辑推导、倒计时与文案格式化。
 *  供设置通用页、设置搜索、看板顶部胶囊、问题卡与对话气泡共用；严格遵守名词表与旧后端缺省兼容。 */
import type {
  AutoAdvanceMode,
  AutonomyMode,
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

/** 托管相关行 key：设置搜索结果里统一走下拉行，不套时间自定义输入 */
export const AUTONOMY_ROW_KEYS: ReadonlySet<string> = new Set([
  'autonomy',
  'busy_wait',
  'auto_cap',
  'night_auto_advance',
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
  desc: string;
}

export const BUSY_SPAN_CHOICES: readonly BusySpanChoice[] = [
  { option: 'busy_2h', label: '忙碌 2 小时', shortLabel: '2 小时', desc: '2 小时后自动回落' },
  { option: 'busy_4h', label: '忙碌 4 小时', shortLabel: '4 小时', desc: '4 小时后自动回落' },
  { option: 'busy_today', label: '忙碌到今天结束', shortLabel: '到今天结束', desc: '次日 00:00 自动回落' },
];

export const AUTONOMY_BOUNDARY_NOTE =
  '放行边界：仅题面标明允许的常规低风险单选题会自动推进；部署、删除、花钱、对外发送、占机器与你明说要自己定的题一律等你确认，自动推进不算你本人同意或授权，也不写进长期决定。';

export interface AutonomyViewState {
  /** 后端是否已下发 config.autonomy（支持完整三档托管） */
  supported: boolean;
  /** 当前生效档位（客户端时钟越过 busy_until 后即时按回落档算） */
  mode: AutonomyMode;
  modeLabel: string;
  /** 忙碌托管到期时刻（epoch 秒）；仅 mode === 'busy' 时非空 */
  busyUntil: number | null;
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
  modeRow?: SettingsRow;
  busyWaitRow?: SettingsRow;
  capRow?: SettingsRow;
  nightWaitRow?: SettingsRow;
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
  const quietRowOff: boolean = reminders.some((r: SettingsRow) => r.key === 'quiet_hours' && r.current === 'off');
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
      busyUntil: null,
      busyUntilClock: '',
      busyLeftText: '',
      returnMode: 'manual',
      returnModeLabel: MODE_LABEL.manual,
      quietWindow,
      quietHoursOff: quietRowOff || !quietWindow,
      nightMinutes: parsedNight,
      busyWaitMinutes: 10,
      maxPerTopic: 2,
      nightWaitRow: nightRow,
    };
  }

  const rows: SettingsRow[] = Array.isArray(aut.rows) ? aut.rows : [];
  const modeRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTONOMY_MODE_KIND || r.key === 'autonomy');
  const busyWaitRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === BUSY_WAIT_KIND || r.key === 'busy_wait');
  const capRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTO_CAP_KIND || r.key === 'auto_cap');

  const returnMode: 'manual' | 'night' = aut.busy_return_mode === 'night' ? 'night' : 'manual';
  const rawBusyUntil: number | null = typeof aut.busy_until === 'number' && Number.isFinite(aut.busy_until) ? aut.busy_until : null;
  const busyActive: boolean = aut.mode === 'busy' && rawBusyUntil !== null && nowSec < rawBusyUntil;
  const effectiveMode: AutonomyMode = aut.mode === 'busy'
    ? (busyActive ? 'busy' : returnMode)
    : aut.mode === 'night' ? 'night' : 'manual';
  const busyUntil: number | null = effectiveMode === 'busy' ? rawBusyUntil : null;
  const busyLeftSec: number = busyUntil !== null ? Math.max(0, busyUntil - nowSec) : 0;
  const quietWindow: string = typeof aut.window === 'string' ? aut.window : (typeof nightRow?.window === 'string' ? nightRow.window : '');

  return {
    supported: true,
    mode: effectiveMode,
    modeLabel: MODE_LABEL[effectiveMode],
    busyUntil,
    busyUntilClock: busyUntil !== null ? formatExpiryClock(busyUntil, nowSec) : '',
    busyLeftText: busyUntil !== null ? formatRemainingDuration(busyLeftSec) : '',
    returnMode,
    returnModeLabel: MODE_LABEL[returnMode],
    quietWindow,
    quietHoursOff: quietRowOff || !quietWindow,
    nightMinutes: typeof aut.night_minutes === 'number' && aut.night_minutes > 0 ? aut.night_minutes : 10,
    busyWaitMinutes: typeof aut.busy_wait_minutes === 'number' && aut.busy_wait_minutes > 0 ? aut.busy_wait_minutes : 10,
    maxPerTopic: typeof aut.max_per_topic === 'number' && aut.max_per_topic > 0 ? aut.max_per_topic : 2,
    modeRow,
    busyWaitRow,
    capRow,
    nightWaitRow: nightRow,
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
  option: 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today',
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
