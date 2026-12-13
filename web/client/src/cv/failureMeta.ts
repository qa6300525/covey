/**
 * UP-04（baf83d71）：失败卡片解析“前面做的 N 步保留着”与“报错号”，
 * 同时严格保留 IMP-006（Antigravity 登录已失效 + agy 重登指引）原话不被覆盖。
 */
import type { TurnFailure } from '@shared/api.interface';
import { splitTitle } from './topicText';

const KEPT_STEPS_RE = /前面做的\s+(\d+)\s+步保留着/u;
const ERROR_ID_RE = /(?:^|[；;]\s*)报错号\s+([0-9A-Za-z._:/-]{4,120})/u;
const AGY_RELOGIN_RE = /Antigravity\s*登录已失效/u;

export interface FailureSummary {
  head: string;
  rest: string;
  keptSteps: number | null;
  errorId: string;
  isAgyRelogin: boolean;
}

export function extractKeptSteps(title: string | null | undefined): number | null {
  if (!title) return null;
  const m: RegExpMatchArray | null = KEPT_STEPS_RE.exec(title);
  if (!m) return null;
  const n: number = Number.parseInt(m[1], 10);
  return Number.isFinite(n) && n > 0 ? n : null;
}

export function extractFailureErrorId(detail: string | null | undefined): string {
  if (!detail) return '';
  const m: RegExpMatchArray | null = ERROR_ID_RE.exec(detail);
  return m ? m[1].trim() : '';
}

export function isAgyReloginFailure(failure: Pick<TurnFailure, 'title'> | null | undefined): boolean {
  const title: string = failure?.title || '';
  return AGY_RELOGIN_RE.test(title) && /\bagy\b/iu.test(title);
}

export function formatFailureSummary(failure: Pick<TurnFailure, 'title' | 'detail'>): FailureSummary {
  const [head, rest] = splitTitle(failure.title);
  const isAgyRelogin: boolean = isAgyReloginFailure(failure);
  const keptSteps: number | null = isAgyRelogin ? null : extractKeptSteps(failure.title);
  const errorId: string = extractFailureErrorId(failure.detail);
  return { head, rest, keptSteps, errorId, isAgyRelogin };
}
