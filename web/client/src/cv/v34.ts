/* 数据约定 v34 的几样在网页上怎么说（纯函数，单测在 scripts/v34.test.mjs）：Covey 定时回看、代发草稿、完成标准与改动两行（和飞书答案卡同义）、
 * 这个 Covey 认不认某个网页操作。 */
import type { OwnerSendDraft, TopicRevisit, TurnCriterion, TurnDelivery } from '@shared/api.interface';

/** 这个 Covey 认这个操作吗（v34 settings.ops）；旧 Covey 不推 ops，新按钮一律不画，照旧只读 */
export const canDo = (ops: readonly string[] | null | undefined, kind: string): boolean => Array.isArray(ops) && ops.includes(kind);

const clock = (sec: number): string =>
  new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai' });
const day = (sec: number): string =>
  new Date(sec * 1000).toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' }).replace(/\//gu, '-');

/** 主语是 Covey（回看是 Covey 到点自己去做的，不是等你回来看）：“Covey 将于 21:40 自动回看：CI 跑完没有”；不是今天的写上日期；
 * 时间过了还没排出去写“已到点，Covey 即将自动回看”；Covey 已经在回看（running）写“Covey 正在自动回看” */
export function revisitWords(r: TopicRevisit, now: number): string {
  const when: string = day(r.at) === day(now) ? clock(r.at) : `${day(r.at)} ${clock(r.at)}`;
  const what: string = r.what ? `：${r.what}` : '';
  if (r.running) return `Covey 正在自动回看${what}`;
  return r.at <= now ? `已到点，Covey 即将自动回看${what}` : `Covey 将于 ${when} 自动回看${what}`;
}

/** 这条定时回看页面上能不能取消：Covey 认 revisit_cancel（settings.ops）、带 set_at（v35）、Covey 还没开始回看 */
export const canCancelRevisit = (ops: readonly string[] | null | undefined, r: TopicRevisit | undefined): boolean =>
  canDo(ops, 'revisit_cancel') && !!r && typeof r.set_at === 'number' && r.set_at > 0 && !r.running;

/** 这条定时回看页面上能不能点「立即看」：Covey 认 revisit_now（settings.ops）、带 set_at、Covey 还没开始回看 */
export const canTriggerRevisitNow = (ops: readonly string[] | null | undefined, r: TopicRevisit | undefined): boolean =>
  canDo(ops, 'revisit_now') && !!r && typeof r.set_at === 'number' && r.set_at > 0 && !r.running;

/** 页面上刚取消掉的定时回看的标识（话题 + 预约时刻）：Covey 办好后再推新数据之前也不画它 */
export const revisitMark = (topicKey: string, setAt: number | undefined): string => `${topicKey}@${setAt ?? ''}`;

/** 自动回看时刻短文案：今天写 HH:MM，跨天写 MM-DD HH:MM */
export function revisitWhen(at: number, now: number): string {
  return day(at) === day(now) ? clock(at) : `${day(at)} ${clock(at)}`;
}

/** 距离下次自动回看的倒计时短文案 */
export function revisitCountdown(at: number, now: number): string {
  const diff: number = Math.round(at - now);
  if (diff <= 0) return '即将开始';
  if (diff < 60) return '不足 1 分钟';
  if (diff < 3600) return `还剩 ${Math.ceil(diff / 60)} 分钟`;
  const h: number = Math.floor(diff / 3600);
  const m: number = Math.floor((diff % 3600) / 60);
  if (diff < 86400) return m > 0 ? `还剩 ${h} 小时 ${m} 分钟` : `还剩 ${h} 小时`;
  return `还剩 ${Math.floor(diff / 86400)} 天`;
}

export interface RevisitProgressView {
  /** 'task' 为外部任务真实进度，'time' 为基于 set_at → at 的时间等待进度 */
  kind: 'task' | 'time';
  /** 0..1 进度比例；纯文本外部进度无法解析比例时为 null */
  ratio: number | null;
  /** 进度条旁展示的简短文案 */
  text: string;
}

/** 自动回看两层进度解析：优先展示外部任务真实进度（revisit.progress），无时自动退化为时间等待进度（set_at → at） */
export function revisitProgressInfo(r: TopicRevisit, now: number): RevisitProgressView {
  const prog = r.progress;
  if (prog && typeof prog === 'object') {
    const { done, total, label } = prog;
    if (typeof done === 'number' && typeof total === 'number' && Number.isFinite(done) && Number.isFinite(total) && total > 0 && done >= 0) {
      const ratio: number = Math.max(0, Math.min(1, done / total));
      const pct: number = Math.round(ratio * 100);
      const frac: string = `${done}/${total}`;
      return { kind: 'task', ratio, text: label ? `${label} ${frac} (${pct}%)` : `${frac} (${pct}%)` };
    }
  } else if (typeof prog === 'string' && prog.trim()) {
    const clean: string = prog.trim();
    const m: RegExpMatchArray | null = clean.match(/(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)/u);
    if (m) {
      const done: number = Number(m[1]);
      const total: number = Number(m[2]);
      if (Number.isFinite(done) && Number.isFinite(total) && total > 0 && done >= 0) {
        const ratio: number = Math.max(0, Math.min(1, done / total));
        const pct: number = Math.round(ratio * 100);
        const text: string = /%/u.test(clean) ? clean : `${clean} (${pct}%)`;
        return { kind: 'task', ratio, text };
      }
    }
    return { kind: 'task', ratio: null, text: clean };
  }
  if (r.running) return { kind: 'time', ratio: 1, text: '回看中' };
  const start: number | undefined = typeof r.set_at === 'number' && r.set_at > 0
    ? r.set_at
    : typeof r.minutes === 'number' && r.minutes > 0
      ? r.at - r.minutes * 60
      : undefined;
  if (start !== undefined && r.at > start) {
    const ratio: number = Math.max(0, Math.min(1, (now - start) / (r.at - start)));
    return { kind: 'time', ratio, text: revisitCountdown(r.at, now) };
  }
  return { kind: 'time', ratio: r.at <= now ? 1 : 0, text: revisitCountdown(r.at, now) };
}

export interface RevisitBadgeView {
  text: string;
  title: string;
  running: boolean;
}

/** 左侧栏会话行尾的紧凑回看徽标：等待中显示“⏱ 15:15”，正在回看显示“⏱ 回看中”；悬停展示倒计时、第几次、外部进度与 what 摘要 */
export function revisitBadgeInfo(r: TopicRevisit, now: number): RevisitBadgeView {
  const running: boolean = !!r.running;
  const roundBit: string = r.round ? ` · 第 ${r.round} 次${r.max_round ? `/${r.max_round}` : ''}` : '';
  const prog = revisitProgressInfo(r, now);
  const progBit: string = prog.kind === 'task' ? `\n进度：${prog.text}` : '';
  const whatBit: string = r.what ? `\n要看：${r.what}` : '';
  if (running) {
    return {
      running: true,
      text: '⏱ 回看中',
      title: `Covey 正在自动回看${roundBit}${progBit}${whatBit}`,
    };
  }
  const shortWhen: string = r.at <= now ? '即将' : day(r.at) === day(now) ? clock(r.at) : day(r.at);
  const fullWhen: string = revisitWhen(r.at, now);
  const countdown: string = revisitCountdown(r.at, now);
  return {
    running: false,
    text: `⏱ ${shortWhen}`,
    title: `下次自动回看 ${fullWhen}（${countdown}）${roundBit}${progBit}${whatBit}`,
  };
}

/** 会话顶部常驻「自动回看条」的主标题文案 */
export function revisitBarHeadline(r: TopicRevisit, now: number): string {
  const roundBit: string = r.round ? ` · 第 ${r.round} 次` : '';
  if (r.running) return `正在自动回看${roundBit}`;
  const when: string = revisitWhen(r.at, now);
  const countdown: string = revisitCountdown(r.at, now);
  return r.at <= now ? `已到点，即将自动回看${roundBit}` : `下次自动回看 ${when}（${countdown}）${roundBit}`;
}

/** 按话题所属节点解析操作能力清单：副节点只看该副节点自己的 settings.ops，绝不回退读主节点 ops */
export function opsForTopic(
  localOps: readonly string[] | null | undefined,
  peerSettingsMap: Readonly<Record<string, { data?: { ops?: readonly string[] } } | null | undefined>> | null | undefined,
  peerUrl: string | undefined,
): readonly string[] | undefined {
  if (peerUrl) return peerSettingsMap?.[peerUrl]?.data?.ops;
  return localOps ?? undefined;
}

/** 按预约标识（topicKey@set_at）隔离本地取消与立即看状态，避免取消旧预约后同一会话新预约缺操作按钮 */
export function revisitActionState(
  ops: readonly string[] | null | undefined,
  r: TopicRevisit | undefined,
  mark: string,
  state: { cancelPhase: string; cancelMark: string; nowPhase: string; nowMark: string },
): { cancelDone: boolean; nowDone: boolean; showNow: boolean; showCancel: boolean } {
  const cancelDone: boolean = !!mark && state.cancelMark === mark && state.cancelPhase === 'done';
  const nowDone: boolean = !!mark && state.nowMark === mark && state.nowPhase === 'done';
  return {
    cancelDone,
    nowDone,
    showNow: canTriggerRevisitNow(ops, r) && !cancelDone,
    showCancel: canCancelRevisit(ops, r) && !cancelDone,
  };
}

/** 一条代发草稿的那句话：“→ 张三：周报已更新…”，没发出去的说一声 */
export function draftWords(d: OwnerSendDraft): string {
  const to: string = d.to ? `→ ${d.to}` : '→ 收件人待定';
  const head: string = d.preview ? `：${d.preview.length > 40 ? `${d.preview.slice(0, 40)}…` : d.preview}` : '';
  return d.state === 'failed' ? `${to}${head}（没发出去，要在卡上再点一次）` : `${to}${head}`;
}

/** 完成标准那一行的摘要：“2/3 满足 · 1 条没满足”；全满足是“3/3 满足”；没有就是空串 */
export function criteriaSummary(list: readonly TurnCriterion[] | undefined): { text: string; unmet: number } {
  if (!list || !list.length) return { text: '', unmet: 0 };
  const met: number = list.filter((c: TurnCriterion) => c.state === '满足').length;
  const no: number = list.filter((c: TurnCriterion) => c.state === '没满足').length;
  const unchecked: number = list.length - met - no;
  const rest: string[] = [no ? `${no} 条没满足` : '', unchecked ? `${unchecked} 条没查` : ''].filter(Boolean);
  return { text: `${met}/${list.length} 满足${rest.length ? ` · ${rest.join(' · ')}` : ''}`, unmet: no + unchecked };
}

/** 改动那一行的几项（同飞书答案卡“改动 提交号 ｜ 第 N 代 ｜ 已自检”）：提交号取前 7 位，几个提交都列；部署写到哪；自检有话就写“已自检” */
export function deliveryBits(d: TurnDelivery | undefined): string[] {
  if (!d) return [];
  const commits: string[] = String(d.commit ?? '').split(/[\s,，、]+/u).filter(Boolean)
    .map((c: string) => (/^[0-9a-f]{8,40}$/iu.test(c) ? c.slice(0, 7) : c));
  return [commits.length ? `提交 ${commits.join(' ')}` : '', d.deployed ? `已部署：${d.deployed}` : '', d.verified ? '已自检' : ''].filter(Boolean);
}
