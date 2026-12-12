/** 本机长命令（covey bg，数据约定 v77）在网页上的文案与权限判断纯函数。 */
import type { BgLogActivity, TopicBgCommand } from '@shared/api.interface';
import { canDo } from './webOps';

/** 页面上刚停掉的长命令标识（话题 + 长命令编号）：回执办好后立即隐藏，免得等下一拍快照 */
export const bgMark = (topicKey: string, bgId: string): string => `${topicKey}@${bgId}`;

/** 只有后端支持 bg_stop、且条目为受管运行中（can_stop 为真、非 watch 外部进程）才显示「停掉」按钮 */
export const canStopBg = (ops: readonly string[] | null | undefined, cmd: TopicBgCommand | undefined): boolean =>
  canDo(ops, 'bg_stop') && !!cmd && cmd.can_stop === true && cmd.kind === 'managed' && cmd.state === 'running';

export function bgDurationWords(seconds: number): string {
  const total: number = Math.max(0, Math.floor(seconds));
  if (total < 60) return `${total} 秒`;
  const minutes: number = Math.floor(total / 60);
  const remSec: number = total % 60;
  if (minutes < 10 && remSec > 0) return `${minutes} 分 ${remSec} 秒`;
  if (minutes < 60) return `${minutes} 分钟`;
  const hours: number = Math.floor(minutes / 60);
  const remMin: number = minutes % 60;
  if (hours < 24) return remMin > 0 ? `${hours} 小时 ${remMin} 分钟` : `${hours} 小时`;
  const days: number = Math.floor(hours / 24);
  const remHr: number = hours % 24;
  return remHr > 0 ? `${days} 天 ${remHr} 小时` : `${days} 天`;
}

export function bgSizeWords(bytes: number | undefined): string {
  if (bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${Math.floor(bytes)} B`;
  let value: number = bytes;
  for (const unit of ['KB', 'MB', 'GB', 'TB'] as const) {
    value /= 1024;
    if (value < 1024 || unit === 'TB') return `${value.toFixed(1)} ${unit}`;
  }
  return `${Math.floor(bytes)} B`;
}

export function bgAgeWords(mtime: number | undefined, now: number): string {
  if (mtime === undefined || !Number.isFinite(mtime) || mtime <= 0) return '未知';
  const secs: number = Math.max(0, Math.floor(now - mtime));
  if (secs < 5) return '刚刚';
  if (secs < 60) return `${secs} 秒前`;
  if (secs < 3600) return `${Math.floor(secs / 60)} 分钟前`;
  if (secs < 86400) return `${Math.floor(secs / 3600)} 小时前`;
  return `${Math.floor(secs / 86400)} 天前`;
}

export function bgLogWords(act: BgLogActivity | undefined, now: number): string {
  if (!act || !act.exists) return '日志文件不存在';
  const size: string = bgSizeWords(act.size_bytes);
  if (typeof act.mtime === 'number' && act.mtime > 0) {
    return `${size} · 最后写入 ${bgAgeWords(act.mtime, now)}`;
  }
  return size;
}

export function bgStatusWords(cmd: TopicBgCommand, now: number): string {
  if (cmd.state === 'running') {
    const elapsed: string = bgDurationWords(Math.max(0, now - cmd.started_at));
    return cmd.kind === 'watch' ? `外部监视 · 已跑 ${elapsed}` : `已跑 ${elapsed}`;
  }
  if (cmd.state === 'abnormal') {
    if (cmd.end_reason === 'rebooted') return '机器重启过，准备叫醒';
    if (cmd.end_reason === 'wrapper_killed') return '外层进程被强杀，准备叫醒';
    return '异常结束，准备叫醒';
  }
  if (cmd.end_reason === 'watch_gone') return '外部进程已结束，准备叫醒';
  if (typeof cmd.rc === 'number') return `退出码 ${cmd.rc}，准备叫醒`;
  return '已结束，准备叫醒';
}

export function shortLogPath(logPath: string): string {
  const clean: string = logPath.trim();
  if (!clean) return '';
  const parts: string[] = clean.split('/').filter(Boolean);
  if (parts.length <= 2) return clean;
  return `…/${parts.slice(-2).join('/')}`;
}

const clock = (sec: number): string =>
  new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai' });

export function bgSummaryLine(cmds: readonly TopicBgCommand[]): string {
  const running: TopicBgCommand[] = cmds.filter((c: TopicBgCommand) => c.state === 'running');
  if (running.length > 0) {
    const earliest: number = Math.min(...running.map((c: TopicBgCommand) => c.started_at));
    const pending: number = cmds.length - running.length;
    const base = `${running.length} 条长命令在跑（最早 ${clock(earliest)} 起）`;
    return pending > 0 ? `${base}，另有 ${pending} 条待叫醒` : base;
  }
  return `${cmds.length} 条长命令已结束，准备叫醒`;
}
