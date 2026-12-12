/** 侧栏和手机标签栏共用的导航零件（从 Shell.tsx 搬出来，T1171）：大厅图标、当前在哪一页、设置的待处理数和更新角标。 */
import { useLocation } from 'react-router-dom';
import { Activity, MessagesSquare } from 'lucide-react';
import { useSettings, useMemoryMode, useUpgrade } from '@client/src/hooks/use-workbench';
import { useNavOn } from '@client/src/lib/navIntent';
import { upgradeMark } from './upgrade';
import { canDo } from './webOps';
import { memoryPending, workspacePending } from './pathsDevices';

/** 管家入口图标（小尺寸兼容用）；「全部动态」入口统一用 Activity 动态流图标 */
export const HallIcon = MessagesSquare;
export const ActivityIcon = Activity;

/** 一级导航项亮不亮（按下就按去向亮，lib/navIntent.ts）：侧栏、底栏的每一项自己订阅（T1081 三期），整块不跟着按下、点击重画 */
export function useHere(match: (p: string) => boolean): boolean {
  const loc = useLocation();
  return useNavOn(match, loc.pathname);
}

/** 「设置」入口上的待审核数（B1）：设置目录里「记忆」「工作空间」两项各自的数（pathsDevices.ts memoryPending、workspacePending），
 *  「设置」上画两者之和；v45 的 memory:index 才有，迁移带来的不算。点「设置」先去记忆、再去工作空间、再去更新（settingsTo） */
export function usePending(): { memory: number; workspace: number; total: number } {
  const mem = useMemoryMode();
  const memory: number = mem.mode === 'v43' ? memoryPending(mem.index?.counts) : 0;
  const workspace: number = mem.mode === 'v43' ? workspacePending(mem.index?.counts) : 0;
  return { memory, workspace, total: memory + workspace };
}

/** 「设置」上那个数的说明：记忆待审核几条、工作空间几条建议 */
export const pendingWords = (p: { memory: number; workspace: number }): string =>
  [p.memory ? `记忆待审核 ${p.memory} 条` : '', p.workspace ? `工作空间建议 ${p.workspace} 条` : ''].filter(Boolean).join('，');

/** v39：「设置」旁的“有新版本”“更新中”：Covey 认 upgrade 操作才去取版本条目；没有就是空串，什么都不画 */
export function useUpgradeMark(): string {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const on: boolean = canDo(ops, 'upgrade');
  const up = useUpgrade(on);
  return on ? upgradeMark(up.data?.data) : '';
}

/** 手机（<768px）底部标签栏：看板、大厅、专项、话题、设置。专项是专项一览页（/projects），话题是话题页（/topics，T1022：
 *  一整页列全部话题，不再打开侧栏抽屉滚到「最近话题」那一段）。手机上没有侧栏抽屉，导航只在这一排 */
export const onBoard = (p: string): boolean => p === '/';

export const onHall = (p: string): boolean => p === '/butler';

export const onActivity = (p: string): boolean => p === '/activity';
