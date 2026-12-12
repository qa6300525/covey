/** 双端共用操作清单与可见性单信源：桌面侧栏（Sidebar / SideMenu）与手机端（SwitcherSheet / 页头 ⋯ / 话题列表行尾）
 *  全部从此文件读取动作声明、权限判定与基础执行逻辑，确保两端操作对等不漂移。
 *  静态规则 web/scripts/phone-rules.test.mjs 会逐条校验 ACTIONS 中每项必须声明 phone 或 desktopOnly。 */
import { useSyncExternalStore } from 'react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { topicAllows } from './groups';
import { useCanPin } from './PinBits';
import { useCanProjectAvatar, useCanProjectRename, useCanRename, useCanTopicMove } from './TitleEdit';
import { selectProjectStatus } from './topicSelectors';

export type ActionTargetKind = 'topic' | 'project' | 'butler';

export interface ActionDef {
  id: string;
  target: ActionTargetKind;
  label: string;
  desktop: string;
  phone?: string;
  desktopOnly?: string;
}

/** 全站话题、专项与管家动作清单：新增动作必须登记在此，并明确给出手机入口或仅限桌面的理由 */
export const ACTIONS: readonly ActionDef[] = [
  { id: 'topic.rename', target: 'topic', label: '改名', desktop: '侧栏悬停 / 右键 / 双击 / 页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.pin', target: 'topic', label: '置顶', desktop: '侧栏悬停 / 右键 / 页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.move', target: 'topic', label: '归入或移出专项', desktop: '侧栏右键 / 拖拽', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.openProject', target: 'topic', label: '在专项里看', desktop: '话题页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.copyLink', target: 'topic', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.share', target: 'topic', label: '分享对话', desktop: '回复尾栏', phone: '回复尾栏 ⋯ 面板' },
  { id: 'topic.stop', target: 'topic', label: '停止当前轮', desktop: '输入框停止钮', phone: '输入框停止钮' },
  { id: 'topic.openTab', target: 'topic', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
  { id: 'project.newTopic', target: 'project', label: '新建话题', desktop: '侧栏 + / 右键 / 页头', phone: '切换面板 + / 长按菜单 / 页头 ⋯' },
  { id: 'project.rename', target: 'project', label: '改名', desktop: '侧栏悬停 / 右键 / 双击 / 页头', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.avatar', target: 'project', label: '更换头像', desktop: '侧栏右键 / 页头头像', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.copyLink', target: 'project', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.status', target: 'project', label: '继续 / 收尾 / 停止', desktop: '专项页头 ⋯', phone: '专项页头 ⋯ 面板' },
  { id: 'project.scope', target: 'project', label: '只看此组', desktop: '侧栏右键', desktopOnly: '手机切换面板已支持原地展开与底部 @ 筛选' },
  { id: 'project.openTab', target: 'project', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
  { id: 'butler.newTopic', target: 'butler', label: '新建话题', desktop: '侧栏 + / 右键', phone: '切换面板 + / 长按菜单 / 页头 ⋯' },
  { id: 'butler.copyLink', target: 'butler', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'butler.scope', target: 'butler', label: '只看此组', desktop: '侧栏右键', desktopOnly: '手机切换面板已支持原地展开与底部 @ 筛选' },
  { id: 'butler.openTab', target: 'butler', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
];

export interface ActionCaps {
  canRename: boolean;
  canPin: boolean;
  canMove: boolean;
  canProjectRename: boolean;
  canProjectAvatar: boolean;
  canLaunch: boolean;
  canProjectNew: boolean;
}

export interface TopicActionFlags {
  rename: boolean;
  pin: boolean;
  move: boolean;
  moveOut: boolean;
  moveTargets: SnapshotProject[];
  openProject: boolean;
  copyLink: boolean;
}

export interface ProjectActionFlags {
  newTopic: boolean;
  rename: boolean;
  avatar: boolean;
  copyLink: boolean;
}

export interface ButlerActionFlags {
  newTopic: boolean;
  copyLink: boolean;
}

/** 当前后端配置下允许执行的操作能力集合 */
export function useActionCaps(): ActionCaps {
  const launchCfg = useSettings().data?.data?.launch;
  const canRename: boolean = useCanRename();
  const canPin: boolean = useCanPin();
  const canMove: boolean = useCanTopicMove();
  const canProjectRename: boolean = useCanProjectRename();
  const canProjectAvatar: boolean = useCanProjectAvatar();
  return {
    canRename,
    canPin,
    canMove,
    canProjectRename,
    canProjectAvatar,
    canLaunch: Boolean(launchCfg),
    canProjectNew: Boolean(launchCfg && launchCfg.supports_project),
  };
}

/** 话题可执行动作的唯一判定入口（桌面与手机共用） */
export function topicActionFlags(
  t: SnapshotTopic,
  caps: ActionCaps,
  projects: readonly SnapshotProject[],
  maxMoveTargets = 6,
): TopicActionFlags {
  const isTopic: boolean = t.kind === 'topic';
  const move: boolean = caps.canMove && isTopic && !t.chat && !t.outside && topicAllows(t, 'topic_move');
  const moveTargets: SnapshotProject[] = move
    ? projects
      .filter((p: SnapshotProject) => p.key !== t.project_key && p.status !== '做完' && p.status !== '已取消')
      .slice(0, maxMoveTargets)
    : [];
  return {
    rename: caps.canRename && isTopic && topicAllows(t, 'topic_rename'),
    pin: caps.canPin && isTopic && topicAllows(t, 'topic_pin'),
    move,
    moveOut: move && Boolean(t.project_key),
    moveTargets,
    openProject: Boolean(t.project_key),
    copyLink: true,
  };
}

/** 专项可执行动作的唯一判定入口（桌面与手机共用） */
export function projectActionFlags(p: SnapshotProject, caps: ActionCaps): ProjectActionFlags {
  const status = selectProjectStatus(p);
  return {
    newTopic: caps.canProjectNew && status.canCreateTopic,
    rename: caps.canProjectRename && status.canEditMeta,
    avatar: caps.canProjectAvatar && status.canEditMeta,
    copyLink: true,
  };
}

/** 管家可执行动作的唯一判定入口（桌面与手机共用） */
export function butlerActionFlags(caps: ActionCaps): ButlerActionFlags {
  return {
    newTopic: caps.canLaunch,
    copyLink: true,
  };
}

/** 将应用内路径拼成完整绝对链接（兼容子路径部署；不使用 import.meta.env.BASE_URL，避免托管 CDN 域名拼坏链接） */
export function buildActionHref(appPath: string, basePath: string = process.env.CLIENT_BASE_PATH || ''): string {
  const clean: string = appPath.startsWith('/') ? appPath : `/${appPath}`;
  if (typeof window === 'undefined') return clean;
  const rawBase: string = basePath.trim();
  const base: string = /^https?:\/\//iu.test(rawBase) ? '' : rawBase.replace(/\/+$/u, '');
  const prefixed: string = base ? `${base.startsWith('/') ? base : `/${base}`}${clean}` : clean;
  return new URL(prefixed, window.location.origin).toString();
}

export const topicHref = (key: string): string => buildActionHref(`/topics/${encodeURIComponent(key)}`);
export const projectHref = (key: string): string => buildActionHref(`/projects/${encodeURIComponent(key)}`);
export const butlerHref = (): string => buildActionHref('/butler');
export const activityHref = (): string => buildActionHref('/activity');

/** 复制链接并弹出统一提示 */
export function copyActionLink(href: string): void {
  if (!href) return;
  if (!navigator.clipboard?.writeText) {
    toast.error('当前浏览器不支持自动复制');
    return;
  }
  void navigator.clipboard.writeText(href).then(
    () => toast.message('已复制链接'),
    () => toast.error('没复制成'),
  );
}

/* ---------- 手机端共用操作面板外部 store（挂载在 Shell.tsx，供 SwitcherSheet 与列表行调用） ---------- */

export type PhoneActionTarget =
  | { kind: 'topic'; topic: SnapshotTopic }
  | { kind: 'project'; project: SnapshotProject }
  | { kind: 'butler' };

let phoneActionTarget: PhoneActionTarget | null = null;
const phoneActionSubs = new Set<() => void>();

const emitPhoneAction = (): void => {
  phoneActionSubs.forEach((fn: () => void) => fn());
};

export function openPhoneAction(target: PhoneActionTarget): void {
  phoneActionTarget = target;
  emitPhoneAction();
}

export function closePhoneAction(): void {
  if (!phoneActionTarget) return;
  phoneActionTarget = null;
  emitPhoneAction();
}

export function usePhoneActionTarget(): PhoneActionTarget | null {
  return useSyncExternalStore(
    (cb: () => void) => {
      phoneActionSubs.add(cb);
      return () => phoneActionSubs.delete(cb);
    },
    () => phoneActionTarget,
  );
}
