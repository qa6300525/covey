import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Search, Users } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { TOPIC } from '@shared/collab';
import { candidates, mentionInfo, searchCandidates, type Candidate } from './collab';
import { requestMention } from './mentionEnv';
import { usePaneId } from './PaneContext';
import { Who } from './RoomBits';
import { portalRoot, useFloatingPop } from './useFloatingPop';
import { Sheet } from './m/Sheet';
import './collab.css';

/** 没搜的时候“最近话题”列几个 */
const RECENT = 12;

/** 成员搜索与分组列表正文（复用在页头 MemberMenu 与分屏窗格头「⋯」菜单内，按所在窗格 paneId 隔离插入 @） */
export const MemberPickerBody: React.FC<{ onPicked?: () => void; autoFocus?: boolean }> = ({ onPicked, autoFocus = false }) => {
  const paneId: string = usePaneId();
  const { data: snap } = useSnapshot();
  const [q, setQ] = useState<string>('');
  const field = useRef<HTMLInputElement>(null);
  const list: Candidate[] = useMemo(() => candidates(snap), [snap]);
  const butler: string | null = snap?.butler_key ?? null;
  useEffect(() => {
    if (autoFocus) field.current?.focus();
  }, [autoFocus]);
  const people: Candidate[] = list.filter((c: Candidate) => c.role !== TOPIC);
  const shown: Candidate[] = q.trim() ? searchCandidates(list, q, 40) : [...people, ...list.filter((c: Candidate) => c.role === TOPIC).slice(0, RECENT)];
  const groups: { name: string; rows: Candidate[] }[] = [
    { name: '管家', rows: shown.filter((c: Candidate) => c.role === 'butler') },
    { name: '专项负责人', rows: shown.filter((c: Candidate) => c.role === 'lead') },
    { name: q.trim() ? '话题' : '最近话题', rows: shown.filter((c: Candidate) => c.role === TOPIC) },
  ].filter((g: { rows: Candidate[] }) => g.rows.length > 0);
  const pick = (c: Candidate): void => {
    const i = mentionInfo(c.key, snap, butler);
    requestMention({ key: c.key, kind: i.kind, label: i.label, ...(i.avatar ? { avatar: i.avatar } : {}), number: i.number ?? null }, paneId);
    setQ('');
    onPicked?.();
  };
  if (!snap) return null;
  return (
    <>
      <label className="mm-search">
        <Search />
        <input ref={field} value={q} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQ(e.target.value)} placeholder="搜索成员、T 号或话题标题" aria-label="找成员" />
      </label>
      <div className="mm-list">
        {groups.length ? groups.map((g: { name: string; rows: Candidate[] }) => (
          <div className="mm-grp" key={g.name}>
            <div className="mm-gh">{g.name}</div>
            {g.rows.map((c: Candidate) => (
              <button type="button" className={`mm-row${c.dim ? ' dim' : ''}`} key={c.key} onClick={() => pick(c)} data-key={c.key}>
                <Who info={mentionInfo(c.key, snap, butler)} />
                <span className="mm-t">{c.role === TOPIC ? c.title : ''}</span>
                <span className="mm-s t3">{c.role === TOPIC ? c.state : c.dim ? '收起了' : ''}</span>
              </button>
            ))}
          </div>
        )) : <p className="t3 mm-none">未找到匹配成员或话题</p>}
      </div>
    </>
  );
};

/**
 * 大厅页头右侧的「成员 N」：点开有搜索框，分组列管家、各专项负责人、最近话题（头像、状态）；
 * 点一位就在输入框光标处插入一枚 @ 胶囊（交给 Conversation 的输入框）。N 是管家加没结束的专项的负责人。
 */
export const MemberMenu: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const [open, setOpen] = useState<boolean>(false);
  const box = useRef<HTMLDivElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const list: Candidate[] = useMemo(() => candidates(snap), [snap]);
  const close = useCallback(() => {
    setOpen(false);
  }, []);
  const popStyle = useFloatingPop({
    open: open && desktop,
    triggerRef: box,
    popRef: pop,
    width: 340,
    estHeight: 420,
    align: 'right',
    enabled: desktop,
    onClose: close,
  });
  const people: Candidate[] = list.filter((c: Candidate) => c.role !== TOPIC);
  if (!snap) return null;
  return (
    <div className="mm" ref={box}>
      <button
        type="button"
        className={`mm-btn${open ? ' on' : ''}`}
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-haspopup="dialog"
        title="查看成员，点击可 @ 提及"
        data-testid="member-btn"
      >
        <Users /><span className="mm-lbl">成员</span><span className="mm-n">{people.length}</span>
      </button>
      {open && desktop
        ? createPortal(
            <div
              ref={pop}
              className="mm-pop mm-pop-portal"
              role="dialog"
              aria-label="成员"
              data-testid="member-pop"
              style={popStyle ?? { position: 'fixed', left: 8, top: 8, width: 340, zIndex: 70, visibility: 'hidden' }}
            >
              <MemberPickerBody onPicked={close} autoFocus />
            </div>,
            portalRoot(),
          )
        : null}
      {!desktop ? (
        <Sheet open={open} onClose={close} title={`成员（${people.length}）`} className="mm-sheet">
          <MemberPickerBody onPicked={close} />
        </Sheet>
      ) : null}
    </div>
  );
};
