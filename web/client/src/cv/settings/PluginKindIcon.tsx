/**
 * 插件中心的类别图标：市场卡片、已安装列表和详情页头共用，统一中性单色线性图标（不带彩色底块）。
 * 状态只看行右侧的文字/开关，图标不抢焦点。
 */
import React from 'react';
import { Bot, Cable, MessagesSquare, Puzzle, Server, Wrench, type LucideIcon } from 'lucide-react';
import { PLUGIN_KIND_LABEL, type PluginKind } from '../plugins';

const KIND_ICON: Readonly<Record<PluginKind, LucideIcon>> = {
  channel: MessagesSquare,
  connector: Cable,
  tool: Wrench,
  agent: Bot,
  environment: Server,
  extension: Puzzle,
};

export const PluginKindIcon: React.FC<{ kind: PluginKind }> = ({ kind }) => {
  const Icon: LucideIcon = KIND_ICON[kind];
  return (
    <span
      className="plg-ico"
      data-kind={kind}
      title={PLUGIN_KIND_LABEL[kind]}
      aria-hidden="true"
    >
      <Icon strokeWidth={1.65} />
    </span>
  );
};
