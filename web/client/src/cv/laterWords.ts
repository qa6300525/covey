/** Covey 定时回看和代发草稿在网页上怎么说（纯函数，T1171 从 v34.ts 拆出，单测在 scripts/v34.test.mjs）。 */
import type { OwnerSendDraft, TopicRevisit } from '@shared/api.interface';
import { canDo } from './webOps';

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

/** 这条定时回看页面上能不能立即触发回看（T242）：Covey 认 revisit_now（settings.ops）、带 set_at 且当前未在回看 */
export const canTriggerRevisitNow = (ops: readonly string[] | null | undefined, r: TopicRevisit | undefined): boolean =>
  canDo(ops, 'revisit_now') && !!r && typeof r.set_at === 'number' && r.set_at > 0 && !r.running;

/** 页面上刚取消掉的定时回看的标识（话题 + 预约时刻）：Covey 办好后再推新数据之前也不画它 */
export const revisitMark = (topicKey: string, setAt: number | undefined): string => `${topicKey}@${setAt ?? ''}`;

/** 一条代发草稿的那句话：“→ 张三：周报已更新…”，没发出去的说一声 */
export function draftWords(d: OwnerSendDraft): string {
  const to: string = d.to ? `→ ${d.to}` : '→ 收件人待定';
  const head: string = d.preview ? `：${d.preview.length > 40 ? `${d.preview.slice(0, 40)}…` : d.preview}` : '';
  return d.state === 'failed' ? `${to}${head}（没发出去，要在卡上再点一次）` : `${to}${head}`;
}
