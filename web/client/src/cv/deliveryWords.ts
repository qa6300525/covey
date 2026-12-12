/** 一轮的完成标准与改动两行（和飞书答案卡同义；纯函数，T1171 从 v34.ts 拆出，单测在 scripts/v34.test.mjs）。 */
import type { TurnCriterion, TurnDelivery } from '@shared/api.interface';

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
