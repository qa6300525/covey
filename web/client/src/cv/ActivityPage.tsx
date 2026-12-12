import React, { useCallback, useMemo, useRef, useState } from 'react';
import { Activity, Check, CheckCheck, ChevronDown, Users } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { RoomRoleFilter, SnapshotProject } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { putRoomRead } from '@client/src/api/workbench';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { usePaneInSplit } from './PaneContext';
import { RoleAvatar } from './RoleAvatar';
import { Sheet } from './m/Sheet';
import { leadName } from './room';
import { selectProjectStatus } from './topicSelectors';
import * as U from './unread';

interface MemberFilterOption {
  id: string;
  role: RoomRoleFilter;
  memberKey: string | null;
  label: string;
  avatar?: string;
}

const ActivityPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const inSplit: boolean = usePaneInSplit();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const [unreadOnly, setUnreadOnly] = useState<boolean>(false);
  const [memberId, setMemberId] = useState<string>('all');
  const [memberOpen, setMemberOpen] = useState<boolean>(false);
  const [liveUnread, setLiveUnread] = useState<number | null>(null);
  const markAllReadRef = useRef<((cb?: Pick<U.RoomReadSyncDeps, 'onSuccess' | 'onError'>) => void) | null>(null);
  const closeMember = useCallback((): void => setMemberOpen(false), []);

  const memberOptions: MemberFilterOption[] = useMemo(() => {
    const list: MemberFilterOption[] = [
      { id: 'all', role: 'all', memberKey: null, label: '全部成员' },
    ];
    if (snap?.butler_key) {
      list.push({ id: 'butler', role: 'butler', memberKey: 'butler', label: '管家', avatar: 'butler' });
    }
    const activeProjs: SnapshotProject[] = [...(snap?.projects ?? [])]
      .filter((p: SnapshotProject) => {
        if (!p.lead_topic_key) return false;
        const st = selectProjectStatus(p);
        return !st.finished && !st.cancelled && !st.folded && !st.ownerStopped;
      })
      .sort((a: SnapshotProject, b: SnapshotProject) => b.updated_at - a.updated_at);
    for (const p of activeProjs) {
      list.push({
        id: `lead:${p.key}`,
        role: 'all',
        memberKey: `lead:${p.key}`,
        label: leadName(p.title),
        avatar: p.avatar,
      });
    }
    list.push({ id: 'topic', role: 'topic', memberKey: 'topic', label: '话题结论与提问' });
    return list;
  }, [snap?.butler_key, snap?.projects]);

  const activeMember: MemberFilterOption = useMemo(
    () => memberOptions.find((o: MemberFilterOption) => o.id === memberId) ?? memberOptions[0],
    [memberOptions, memberId],
  );
  const memberCount: number = useMemo(
    () => Math.max(0, memberOptions.length - 2),
    [memberOptions.length],
  );
  const unreadCount: number = Math.max(snap?.room_unread?.activity ?? 0, liveUnread ?? 0);

  const handleMarkAllRead = useCallback((): void => {
    const syncCallbacks: Pick<U.RoomReadSyncDeps, 'onSuccess' | 'onError'> = {
      onSuccess: () => toast.success('已将全部动态标为已读'),
      onError: () => toast.error('同步已读状态失败，稍后将自动重试'),
    };
    if (markAllReadRef.current) {
      markAllReadRef.current(syncCallbacks);
    } else {
      const floorAt: number = U.maxSnapRoomAt(snap);
      if (floorAt > 0) {
        const mark: U.ReadMark = { key: '', at: floorAt };
        U.saveRoomMark('activity', mark);
        U.applyOptimisticRoomRead(qc, 'activity', mark, 0);
        U.scheduleRoomReadSync('activity', mark, { immediate: true, send: putRoomRead, ...syncCallbacks });
      }
    }
    setLiveUnread(0);
  }, [qc, snap]);

  const room = useMemo(() => ({
    scope: 'activity' as const,
    role: activeMember.role,
    memberKey: activeMember.memberKey,
    unreadOnly,
    onMarkAllReadRef: markAllReadRef,
    onUnreadCount: setLiveUnread,
  }), [activeMember.role, activeMember.memberKey, unreadOnly]);

  const pickMember = (id: string): void => {
    setMemberId(id);
    setMemberOpen(false);
  };

  const segControl = (
    <div className="act-seg" role="tablist" aria-label="动态筛选">
      <button
        type="button"
        role="tab"
        aria-selected={!unreadOnly}
        className={`act-seg-btn short${!unreadOnly ? ' is-on' : ''}`}
        data-testid="activity-filter-all"
        onClick={() => setUnreadOnly(false)}
      >
        全部
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={unreadOnly}
        className={`act-seg-btn short${unreadOnly ? ' is-on' : ''}`}
        data-testid="activity-filter-unread"
        onClick={() => setUnreadOnly(true)}
      >
        <span>只看未读</span>
        {unreadCount > 0 ? <span className="act-seg-num">{unreadCount > 99 ? '99+' : unreadCount}</span> : null}
      </button>
    </div>
  );

  const memberTrigger = (
    <button
      type="button"
      className={`act-flt-btn short${activeMember.id !== 'all' ? ' is-active' : ''}`}
      aria-haspopup="menu"
      aria-expanded={memberOpen}
      data-testid="activity-member-filter"
      onClick={!desktop ? () => setMemberOpen((v: boolean) => !v) : undefined}
    >
      <Users aria-hidden="true" />
      <span>{activeMember.id === 'all' ? `成员 ${memberCount || ''}`.trim() : activeMember.label}</span>
      <ChevronDown aria-hidden="true" />
    </button>
  );

  const renderDesktopMemberControl = (): React.ReactElement => (
    <span className="act-flt-wrap">
      <RouteCloseGuard open={memberOpen} onClose={closeMember} />
      <Popover open={memberOpen} onOpenChange={setMemberOpen}>
        <PopoverTrigger render={memberTrigger} />
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={6}
          className="act-flt-menu w-[248px] p-1"
          role="menu"
          aria-label="按成员筛选全部动态"
          data-testid="activity-member-menu"
        >
          {memberOptions.map((opt: MemberFilterOption) => (
            <button
              key={opt.id}
              type="button"
              role="menuitemradio"
              aria-checked={opt.id === activeMember.id}
              className={`act-flt-opt${opt.id === activeMember.id ? ' is-on' : ''}`}
              data-testid={`activity-member-opt-${opt.id}`}
              onClick={() => pickMember(opt.id)}
            >
              {opt.avatar ? <RoleAvatar name={opt.avatar} size={18} /> : null}
              <span className="act-flt-opt-name">{opt.label}</span>
              {opt.id === activeMember.id ? <Check className="act-flt-opt-check" aria-hidden="true" /> : null}
            </button>
          ))}
        </PopoverContent>
      </Popover>
    </span>
  );

  const memberBtn = desktop ? renderDesktopMemberControl() : (
    <span className="act-flt-wrap">{memberTrigger}</span>
  );

  const markReadBtn = (
    <button
      type="button"
      className="act-read-btn short"
      disabled={unreadCount <= 0}
      data-testid="activity-mark-all-read"
      onClick={handleMarkAllRead}
    >
      <CheckCheck aria-hidden="true" />
      <span>全部标已读</span>
    </button>
  );

  return (
    <div className="act-page" data-testid="activity-page">
      <Head
        title="全部动态"
        back={desktop ? undefined : '/lobby'}
        tags={<span className="act-hd-ico" aria-hidden="true"><Activity /></span>}
        badge={desktop ? segControl : undefined}
        mSub={!desktop ? <span className="short">管家、负责人与话题全员时间线</span> : undefined}
        right={desktop && !inSplit ? (
          <>
            {memberBtn}
            {markReadBtn}
          </>
        ) : undefined}
      />
      {!desktop || inSplit ? (
        <div
          className={desktop ? 'act-split-toolbar' : 'act-mobile-toolbar'}
          data-testid={desktop ? 'activity-split-toolbar' : 'activity-mobile-toolbar'}
        >
          {segControl}
          <div className="act-mobile-toolbar-r">
            {memberBtn}
            {markReadBtn}
          </div>
        </div>
      ) : null}

      {!desktop ? (
        <Sheet open={memberOpen} onClose={closeMember} title="按成员筛选">
          <div className="tm-list">
            {memberOptions.map((opt: MemberFilterOption) => (
              <button
                key={opt.id}
                type="button"
                aria-pressed={opt.id === activeMember.id}
                className={`tm-item${opt.id === activeMember.id ? ' is-on' : ''}`}
                data-testid={`activity-member-opt-${opt.id}`}
                onClick={() => pickMember(opt.id)}
              >
                {opt.avatar ? <RoleAvatar name={opt.avatar} size={20} /> : <Users aria-hidden="true" />}
                <span className="tm-item-tx">
                  <span>{opt.label}</span>
                </span>
                {opt.id === activeMember.id ? <Check className="act-flt-opt-check" aria-hidden="true" /> : null}
              </button>
            ))}
          </div>
        </Sheet>
      ) : null}

      <Conversation
        key="activity"
        topicKey="activity"
        mode="chat"
        who="全部动态"
        room={room}
        empty={unreadOnly ? (
          <div className="nb-empty" data-testid="activity-empty-unread">
            <b>全部动态都看过了</b>
            <span>暂时没有新的未读动态（在原房间读过的条目会自动扣除）。</span>
            <button type="button" className="act-empty-btn short" onClick={() => setUnreadOnly(false)}>
              查看全部动态
            </button>
          </div>
        ) : activeMember.id !== 'all' ? (
          <div className="nb-empty" data-testid="activity-empty-member">
            <b>{activeMember.label} 暂时没有动态</b>
            <span>可以切回全部成员，或在底栏选择对象发起新对话。</span>
            <button type="button" className="act-empty-btn short" onClick={() => setMemberId('all')}>
              查看全部成员
            </button>
          </div>
        ) : (
          <div className="nb-empty" data-testid="activity-empty-all">
            <b>还没有全员动态</b>
            <span>在底栏选择 @对象 发第一条消息，管家、负责人和话题的进展都会汇总在这里。</span>
          </div>
        )}
        placeholder={desktop ? '发消息给所选对象，输入 @ 切换对象或发起协作…' : '发消息给所选对象…'}
      />
    </div>
  );
};

export default ActivityPage;
