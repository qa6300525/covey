/**
 * UP-14（纯前端）：问题卡等待时长提示。
 * - formatQuestionPending：待回答问题卡在标题栏展示已等主人作答的时长（基于 QuestionView.asked_at）。
 * - formatAnswerWaitLine：提交回答后等待 Covey 处理超过 3 秒时，状态行逐秒附已等时长（借鉴上游 6b1790f3）。
 */
import { opWords } from './opWords';

export const ANSWER_WAIT_SHOW_AFTER_SEC = 3;

export function formatQuestionPending(askedAtSec: number | null | undefined, nowSec: number): string {
  if (askedAtSec === null || askedAtSec === undefined || !Number.isFinite(askedAtSec) || askedAtSec <= 0) return '';
  if (!Number.isFinite(nowSec)) return '';
  const elapsed: number = Math.max(0, Math.floor(nowSec - askedAtSec));
  if (elapsed < 60) return '已等不到 1 分钟';
  if (elapsed < 3600) return `已等 ${Math.floor(elapsed / 60)} 分钟`;
  if (elapsed < 86400) {
    const h: number = Math.floor(elapsed / 3600);
    const m: number = Math.floor((elapsed % 3600) / 60);
    return m > 0 ? `已等 ${h} 小时 ${m} 分` : `已等 ${h} 小时`;
  }
  const d: number = Math.floor(elapsed / 86400);
  const h: number = Math.floor((elapsed % 86400) / 3600);
  return h > 0 ? `已等 ${d} 天 ${h} 小时` : `已等 ${d} 天`;
}

export function formatAnswerWaitLine(elapsedSec: number): string {
  const sec: number = Number.isFinite(elapsedSec) ? Math.max(0, Math.floor(elapsedSec)) : 0;
  if (sec <= ANSWER_WAIT_SHOW_AFTER_SEC) return opWords('waiting');
  if (sec < 60) return `${opWords('waiting')}（已等 ${sec} 秒）`;
  const min: number = Math.floor(sec / 60);
  const rem: number = sec % 60;
  return rem > 0
    ? `${opWords('waiting')}（已等 ${min} 分 ${rem} 秒）`
    : `${opWords('waiting')}（已等 ${min} 分钟）`;
}
