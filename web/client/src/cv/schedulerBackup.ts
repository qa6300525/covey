/** 管家与专项负责人的备用模型状态纯函数：供顶部状态条、设置页横幅与单测共用。 */
import type { SettingsBackupStatus, SettingsConfigPage, SettingsData } from '@shared/api.interface';
import { formatModelSentence } from './modelName';
import { leftWords, whenWords } from './quota';

export const DEFAULT_RESTORE_KIND = 'bridge_main_backup_restore';

/** 从设置快照中提取正在生效的备用调度状态；未激活或旧版服务端返回 null */
export function backupStatusOf(data: SettingsData | null | undefined): SettingsBackupStatus | null {
  const cfg = data?.config;
  if (!cfg || typeof cfg !== 'object' || 'error' in cfg) return null;
  const st = (cfg as SettingsConfigPage).backup?.status;
  return st && st.active ? st : null;
}

/** 根据当前时间拼出主标题与冷却恢复说明（不依赖静态快照里老化的倒计时文案） */
export function formatBackupSummary(status: SettingsBackupStatus, nowSec: number): { headline: string; meta: string } {
  const backupName: string = formatModelSentence(status.backup_label || status.backup?.model || status.backup?.harness || '备用模型');
  const primaryName: string = formatModelSentence(status.primary_label || status.primary?.model || status.primary?.harness || '原主模型');
  const headline = `已切管家与负责人备用 · ${backupName}`;
  const resetAt: number = Number(status.reset_at || 0);
  if (resetAt > 0) {
    const left: string = leftWords(resetAt, nowSec);
    if (left) {
      const clock: string = status.reset_clock || whenWords(resetAt);
      return {
        headline,
        meta: `原主模型 ${primaryName} 冷却中，预计 ${clock} 恢复（${left}）`,
      };
    }
    return {
      headline,
      meta: `原主模型 ${primaryName} 冷却窗口已到，可切回原主模型`,
    };
  }
  if (status.cooldown) {
    return {
      headline,
      meta: `原主模型 ${primaryName} · ${status.cooldown}`,
    };
  }
  return {
    headline,
    meta: `原主模型 ${primaryName} 限流触发，可随时一键切回`,
  };
}

/** 一键切回原主模型发给 Covey 的 settings 操作载荷 */
export function backupRestorePayload(status: SettingsBackupStatus): { what: 'row'; kind: string; option: 'restore' } {
  return {
    what: 'row',
    kind: status.restore_kind || DEFAULT_RESTORE_KIND,
    option: 'restore',
  };
}
