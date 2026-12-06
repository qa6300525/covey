import type { CouncilAngle, CouncilPreset } from '@shared/api.interface';

export interface BuildCouncilPayloadArgs {
  text: string;
  autoGuests: boolean;
  guests: string[];
  /** 已保存默认配置在当前弹窗打开时预填出的模型列表（空数组表示未配置默认模型） */
  prefilledDefaultGuests: string[];
  moderatorKey?: string;
  preset: CouncilPreset;
  angle: CouncilAngle;
  mode: 'chatroom' | 'classic';
}

function sameModelList(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

/**
 * 构造发起讨论室的 outbox payload：
 * - 切回自动选模（autoGuests=true）：显式传 models: ['auto']，覆盖已保存默认模型列表；
 * - 接受预填的默认阵容且未手改（prefilledDefaultGuests 非空且与 guests 一致）：省略 models 字段，
 *   交由 Bridge 走默认阵容继承 + 冷却/下线自动跳过与健康补齐；
 * - 用户手动增删改了模型：发送显式 models 数组。
 */
export function buildCouncilPayload(args: BuildCouncilPayloadArgs): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    text: args.text,
    ...(args.moderatorKey ? { moderator_model: args.moderatorKey } : {}),
    preset: args.preset,
    angle: args.angle,
    mode: args.mode,
  };
  if (args.autoGuests) {
    payload.models = ['auto'];
  } else if (!(args.prefilledDefaultGuests.length > 0 && sameModelList(args.guests, args.prefilledDefaultGuests))) {
    payload.models = [...args.guests];
  }
  return payload;
}
