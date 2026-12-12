/* 没成功的一轮上的按钮（Covey 数据约定 v33）：和飞书任务卡、恢复卡做同一件事。
 * - 字照 failure.labels（“检查并继续”，结果没发出去时是“重新投递结果”；“现在重试”）；
 * - 做法照 failure.how：recover 发 recover 操作（Covey 照任务卡的同名按钮办：结果保存了没发出去的只重发保存的那份，不跑模型），
 *   switch 打开同页的换配置，settings 跳到网页设置「模型」页（管家的换个模型），feishu 留给其它只有飞书能做的动作；
 * - 排着自动重试时只给“现在重试”“停止自动重试”和别的，都不做主按钮，免得和排好的那次并排再开一轮。
 * 纯函数，单测在 scripts/recover.test.mjs。 */
import type { FailureAction, FailureButton, FailureHow, RecoverAction, TurnAutoRetry, TurnFailure, TurnFailureBackup, RecoverPayload } from '@shared/api.interface';
import { MODEL_SETTINGS_TO } from './failedSay';

/** 按钮的默认叫法（covey core/failure.py LABELS，docs/ui.md 第 6 节）：旧数据没有 labels 时用 */
const BUTTON_LABEL: Record<FailureButton, string> = {
  continue: '检查并继续',
  retry: '现在重试',
  diagnose: '看原因',
  split: '拆小再试',
  switch_model: '换个模型',
  stop_auto_retry: '停止自动重试',
  backup: '用备用模型接着做',
};

export interface RecoverButton {
  key: FailureButton;
  label: string;
  how: FailureHow;
  /** 实心主按钮；一块最多一个；有备用池建议时归 backup，否则排着自动重试时没有 */
  primary: boolean;
}

export interface RecoverPlan {
  buttons: RecoverButton[];
  /** 排着的自动重试（没有 backup 时上面没有主按钮） */
  auto: TurnAutoRetry | null;
  /** 干活话题备用池给这一轮的备用模型建议（有它时将 backup 排在最前作为主按钮） */
  backup: TurnFailureBackup | null;
}

/** 换个模型在网页上怎么做：普通话题走同页换配置，管家走网页设置「模型」页 */
interface PlanContext {
  canSwitch: boolean;
  /** 是否属于管家：管家模型只在网页设置「模型」页改，兼容旧数据里的 how='feishu' 与无 how */
  isButler?: boolean;
}

const RECOVERS: readonly string[] = ['continue', 'retry', 'diagnose', 'split', 'stop_auto_retry', 'backup'];
const isRecoverAction = (k: string): k is RecoverAction => RECOVERS.includes(k);

/** 这一颗怎么做：Covey 说了算（failure.how）；管家的换个模型兼容旧数据 how='feishu' 或缺省 how，统一去网页设置「模型」页；
 * 说是 switch、页面上却没有能换的面板（旧数据没有 config）时，点的时候再兜底提示（RecoverBits） */
function howOf(f: TurnFailure, key: FailureButton, ctx: PlanContext): FailureHow {
  const said: FailureHow | undefined = f.how?.[key];
  if (key === 'switch_model' && ctx.isButler && (!said || said === 'feishu' || said === 'settings')) {
    return 'settings';
  }
  if (said) return said;
  if (key === 'switch_model') return ctx.canSwitch ? 'switch' : 'feishu';
  return 'recover';
}

const labelOf = (f: TurnFailure, key: FailureButton): string => f.labels?.[key] || BUTTON_LABEL[key];

/** 画哪几颗、谁是主按钮。actions 为空就是现在没有能点的（Covey 故意不给：换旧模型重试、重启后的自动接着做已经排好），不补「检查并继续」 */
export function recoverPlan(f: TurnFailure, ctx: PlanContext): RecoverPlan {
  const auto: TurnAutoRetry | null = f.auto_retry?.state === 'pending' ? f.auto_retry : null;
  const backup: TurnFailureBackup | null = f.backup?.action === 'backup' && f.backup.harness && f.backup.model ? f.backup : null;
  const keys: FailureButton[] = auto
    ? [...(auto.now ? [auto.now] : []), 'stop_auto_retry', ...f.actions.filter((a: FailureAction) => a !== 'continue' && a !== 'retry')]
    : [...f.actions];
  const seen = new Set<FailureButton>();
  const buttons: RecoverButton[] = [];
  for (const key of keys) {
    if (seen.has(key)) continue;
    seen.add(key);
    const label: string = auto && key === auto.now ? (f.labels?.[key] && key !== 'continue' ? f.labels[key] as string : BUTTON_LABEL.retry) : labelOf(f, key);
    buttons.push({ key, label, how: howOf(f, key, ctx), primary: false });
  }
  // 一块最多一个主按钮：有干活话题备用池建议时「用备用模型接着做」占主按钮，原有重试降为次按钮；否则照旧取第一颗接着做的
  if (backup) {
    buttons.unshift({
      key: 'backup',
      label: f.labels?.backup || BUTTON_LABEL.backup,
      how: 'recover',
      primary: true,
    });
  } else if (!auto) {
    const main: RecoverButton | undefined = buttons.find((b: RecoverButton) => b.key === 'continue' || b.key === 'retry') ?? buttons[0];
    if (main) main.primary = true;
  }
  return { buttons, auto, backup };
}

/** 手机看板的停住卡只露一颗（fold）：有主按钮露主按钮，排着自动重试（没有主按钮）时露第一颗（现在重试）；其余收进「更多」 */
export function foldButtons(buttons: readonly RecoverButton[]): { main: RecoverButton | null; rest: RecoverButton[] } {
  const main: RecoverButton | null = buttons.find((b: RecoverButton) => b.primary) ?? buttons[0] ?? null;
  return { main, rest: buttons.filter((b: RecoverButton) => b !== main) };
}

/** 自动重试的倒计时：“约 3 分钟后自动重试（第 2/5 次）”；时间到了还没开始是“马上自动重试”。at 是秒。
 * title：那一轮的原因那句，Covey 已经在里面写了第几次时就不再重复 */
export function autoRetryWords(a: TurnAutoRetry, now: number, title = ''): string {
  if (a.kind === 'policy_retry') return '';
  const said: boolean = !!a.attempt && title.includes(`第 ${a.attempt}`);
  const nth: string = a.attempt && !said ? (a.total ? `（第 ${a.attempt}/${a.total} 次）` : `（第 ${a.attempt} 次）`) : '';
  if (!a.at) return `已排好自动重试${nth}`;
  const left: number = a.at - now;
  if (left <= 30) return `马上自动重试${nth}`;
  if (left < 3600) return `约 ${Math.max(1, Math.round(left / 60))} 分钟后自动重试${nth}`;
  const h: number = Math.floor(left / 3600);
  const m: number = Math.round((left % 3600) / 60);
  return `约 ${h} 小时${m ? ` ${m} 分钟` : ''}后自动重试${nth}`;
}

/** recover 操作的 payload；这一轮没有任务号（旧数据）就发不了，返回 null */
export function recoverPayload(jobId: string | null | undefined, key: FailureButton): RecoverPayload | null {
  const job: string = String(jobId ?? '').trim();
  if (!/^\d{1,12}$/u.test(job) || !isRecoverAction(key)) return null;
  return { job_id: job, action: key };
}

export type RecoverClickAction =
  | { kind: 'switch'; fallback: 'on_switch' | 'feishu' }
  | { kind: 'settings'; to: string }
  | { kind: 'feishu' }
  | { kind: 'recover'; payload: RecoverPayload }
  | { kind: 'no_job' };

/** 点恢复区按钮时的动作分发：settings 直接跳网页设置「模型」页，switch 展开换配置或走页面跳转，feishu 提示回飞书，其余发 recover */
export function resolveRecoverAction(
  b: Pick<RecoverButton, 'key' | 'how'>,
  ctx: { jobId: string | null | undefined; hasOnSwitch: boolean },
): RecoverClickAction {
  if (b.how === 'settings') return { kind: 'settings', to: MODEL_SETTINGS_TO };
  if (b.how === 'switch') return { kind: 'switch', fallback: ctx.hasOnSwitch ? 'on_switch' : 'feishu' };
  if (b.how === 'feishu') return { kind: 'feishu' };
  const payload: RecoverPayload | null = recoverPayload(ctx.jobId, b.key);
  return payload ? { kind: 'recover', payload } : { kind: 'no_job' };
}

/** 没有 failure 字段的旧数据：只说停住了，不编按钮（在下面写一句就开下一轮） */
export const OLD_FAILURE_TITLE = '本轮已停止，未获取到具体原因';
