import type { QuestionView } from '@shared/api.interface';

/** 常规单题（2 个及以上选项且经后端高危闸判定 delegatable === true）才允许显示「交给你定」 */
export function canDelegateQuestion(q: QuestionView | null | undefined): boolean {
  if (!q || q.state !== 'open' || q.delegatable !== true) return false;
  if (q.questions.length !== 1) return false;
  return q.questions[0].options.length >= 2;
}

const CTX_COLLAPSE_AT = 360;
const CTX_PREVIEW = 280;

/** 题目背景折展判断：360 字以内完整直出；超长时先露 280 字并提供一键展开全文，展开后绝不残存省略号 */
export function splitQuestionContext(context: string): { text: string; preview: string; long: boolean } {
  const text: string = context.trim();
  const chars: string[] = Array.from(text);
  if (chars.length <= CTX_COLLAPSE_AT) return { text, preview: text, long: false };
  return { text, preview: `${chars.slice(0, CTX_PREVIEW).join('').trimEnd()}…`, long: true };
}
