/**
 * 工作台插件 24 个语义图标白名单渲染器（严格对应 api.interface.ts PLUGIN_WORKBENCH_ICONS，禁用 URL/自定义 SVG/emoji）。
 */
import React from 'react';
import {
  Activity,
  Bell,
  Bookmark,
  Calendar,
  CheckSquare,
  Clock,
  Code,
  Compass,
  Database,
  ExternalLink,
  FileText,
  Folder,
  GitPullRequest,
  Globe,
  Inbox,
  LayoutGrid,
  Mail,
  MessageCircle,
  MessageSquare,
  Rss,
  Search,
  Terminal,
  Users,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import type { PluginWorkbenchIcon } from '@shared/api.interface';

const ICON_MAP: Readonly<Record<PluginWorkbenchIcon, LucideIcon>> = {
  'message-square': MessageSquare,
  'message-circle': MessageCircle,
  mail: Mail,
  calendar: Calendar,
  'check-square': CheckSquare,
  bell: Bell,
  rss: Rss,
  inbox: Inbox,
  code: Code,
  'git-pull-request': GitPullRequest,
  activity: Activity,
  'file-text': FileText,
  users: Users,
  wrench: Wrench,
  compass: Compass,
  'layout-grid': LayoutGrid,
  globe: Globe,
  terminal: Terminal,
  database: Database,
  folder: Folder,
  bookmark: Bookmark,
  search: Search,
  clock: Clock,
  'external-link': ExternalLink,
};

export const WorkbenchIcon: React.FC<{
  name?: PluginWorkbenchIcon | string;
  className?: string;
  strokeWidth?: number;
}> = ({ name, className, strokeWidth = 1.8 }) => {
  const Icon: LucideIcon = (name && ICON_MAP[name as PluginWorkbenchIcon]) || LayoutGrid;
  return <Icon className={className} strokeWidth={strokeWidth} aria-hidden="true" />;
};
