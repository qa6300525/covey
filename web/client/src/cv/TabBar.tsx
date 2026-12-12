/** 手机一级主屏两标签底栏（「消息」+「看板」）：
 *  - 仅在一级页 `/lobby` 与 `/` 展示，进入管家、负责人或话题后自动隐藏切换纯净全屏会话；
 *  - 计数统一来自 mobileLobby.ts 的 computeMobileBoardCounts，与大厅和看板 100% 自洽；
 *  - 托管水印出现时通过 CSS 在底栏右侧局部让出水印宽度，不设独立底部托槽。 */
import React, { useMemo } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { LayoutGrid, MessageSquare } from 'lucide-react';
import { useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { useNavOn } from '@client/src/lib/navIntent';
import { computeMobileBoardCounts } from './mobileLobby';
import { useTick } from './ui';
import './m/lobby-history.css';

export interface MobileTabBadges {
  lobbyUnread: number;
  boardAct: number;
  lobbyText: string;
  boardText: string;
}

/** 格式化底栏数字角标（超过 99 显示 99+，0 隐藏） */
export function computeTabBadges(lobbyUnread: number, boardAct: number): MobileTabBadges {
  const lobby: number = Math.max(0, lobbyUnread);
  const board: number = Math.max(0, boardAct);
  return {
    lobbyUnread: lobby,
    boardAct: board,
    lobbyText: lobby > 99 ? '99+' : lobby > 0 ? String(lobby) : '',
    boardText: board > 99 ? '99+' : board > 0 ? String(board) : '',
  };
}

const MobileTabItem: React.FC<{
  to: string;
  match: (p: string) => boolean;
  label: string;
  icon: React.ReactNode;
  badgeText: string;
  badgeAria: string;
  badgeTone: 'wait' | 'unread';
  testId: string;
  badgeTestId: string;
}> = ({ to, match, label, icon, badgeText, badgeAria, badgeTone, testId, badgeTestId }) => {
  const loc = useLocation();
  const on: boolean = useNavOn(match, loc.pathname);
  return (
    <Link
      to={to}
      className={`m-tab${on ? ' is-on' : ''}`}
      aria-current={on ? 'page' : undefined}
      data-testid={testId}
    >
      <span className="m-tab-ico" aria-hidden="true">{icon}</span>
      <span>{label}</span>
      {badgeText ? (
        <span
          className={`m-tab-badge short${badgeTone === 'unread' ? ' is-unread' : ''}`}
          data-testid={badgeTestId}
          aria-label={badgeAria}
        >
          {badgeText}
        </span>
      ) : null}
    </Link>
  );
};

const isLobbyPath = (p: string): boolean => p === '/lobby';
const isBoardPath = (p: string): boolean => p === '/';

export const TabBar: React.FC = () => {
  const { data: snap } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const now: number = useTick(30000);

  const badges: MobileTabBadges = useMemo(() => {
    if (!snap) return computeTabBadges(0, 0);
    const c = computeMobileBoardCounts(snap, now, live, tidy);
    return computeTabBadges(c.lobbyUnread, c.actTotal);
  }, [snap, now, live, tidy]);

  return (
    <nav className="m-tabbar" aria-label="主导航" data-testid="mobile-tabbar">
      <div className="m-tabbar-inner">
        <MobileTabItem
          to="/lobby"
          match={isLobbyPath}
          label="消息"
          icon={<MessageSquare strokeWidth={1.6} />}
          badgeText={badges.lobbyText}
          badgeAria={`${badges.lobbyUnread} 个有结果`}
          badgeTone="unread"
          testId="tab-lobby"
          badgeTestId="badge-lobby"
        />
        <MobileTabItem
          to="/"
          match={isBoardPath}
          label="看板"
          icon={<LayoutGrid strokeWidth={1.6} />}
          badgeText={badges.boardText}
          badgeAria={`${badges.boardAct} 项要处理`}
          badgeTone="wait"
          testId="tab-board"
          badgeTestId="badge-board"
        />
      </div>
    </nav>
  );
};
