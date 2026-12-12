import React, { useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, Check, ChevronDown, Handshake, Quote as QuoteIcon, UserPlus, X } from 'lucide-react';
import type { QuestionView, SnapshotResponse } from '@shared/api.interface';
import { TOPIC } from '@shared/collab';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { hasPicture, RoleAvatar as Picture, TopicBadge } from './RoleAvatar';
import { askBand } from './topicText';
import type { RoomTurn, RouteView } from './room';
import { knownKey, mentionInfo, type Candidate, type MentionInfo, type Plan, type QuoteRef } from './collab';
import { clearMentionListInteraction, markMentionListInteraction } from './mentionEnv';
import { scrollPaneToQuestion, usePaneRootRef } from './PaneContext';
import { portalRoot, useFloatingPop } from './useFloatingPop';
import './room.css';
import './collab.css';
import { scrollBehavior } from './scrollMotion';

/** 一位的头像（管家、负责人的固定头像，话题是它的 T 号）；不是 bare 时管家、负责人后面带名字（话题的 T 号头像自己就写着号码）。
 *  刷新后从草稿读回的胶囊没有号码，从名字“T586”里认 */
export const Who: React.FC<{ info: MentionInfo; bare?: boolean; zoom?: boolean }> = ({ info, bare = false, zoom = false }) => {
  const num: number | null = info.number ?? (/^T(\d+)$/u.exec(info.label)?.[1] ? Number(/^T(\d+)$/u.exec(info.label)?.[1]) : null);
  return (
    <span className={`who ${info.kind}`} data-who={info.key}>
      <RoleAvatar who={{ kind: info.kind, avatar: info.avatar, number: num }} zoom={zoom} />
      {!bare && info.kind !== 'topic' ? <span className="who-n">{info.label}</span> : null}
    </span>
  );
};

/** 底栏那颗汇总小胶囊：多人协作“由 [T586] 汇总 ▾”（点开在参与者里换一位）、只点了负责人“由管家归口 ▾”（可指定其中一位）、协助方超过 3 位变红；
 *  单 @、没 @ 什么都不画；回复这次协作写在引用条上，这里不画 */
export const RouteChip: React.FC<{
  plan: Plan;
  info: (key: string) => MentionInfo;
  here: string | null;
  chosen: boolean;
  onIntegrator: (key: string | null) => void;
}> = ({ plan, info, here, chosen, onIntegrator }) => {
  const [open, setOpen] = useState<boolean>(false);
  const close = React.useCallback(() => setOpen(false), []);
  const box = useRef<HTMLSpanElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const popStyle = useFloatingPop({
    open,
    triggerRef: box,
    popRef: pop,
    width: 240,
    estHeight: 180,
    align: 'left',
    prefer: 'above',
    gap: 4,
    onClose: close,
  });
  if (plan.chip === 'bad') {
    return <span className="rc bad" role="alert" data-testid="room-blocked"><AlertTriangle />{plan.blocked}</span>;
  }
  if (plan.chip === 'relay') {
    return <span className="rc" title={plan.title} data-testid="butler-relay-chip">{plan.line || '由管家转达'}</span>;
  }
  if (plan.chip !== 'collab' && plan.chip !== 'router') return null;
  const router: boolean = plan.chip === 'router';
  const owner: MentionInfo | null = router ? null : info(plan.owner);
  return (
    <span className="rc-wrap" ref={box}>
      <button
        type="button"
        className={`rc${open ? ' open' : ''}`}
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-haspopup="menu"
        title={plan.title}
        data-testid="route-chip"
      >
        {router ? (
          <>由管家分派</>
        ) : (
          <>
            <Handshake />由 {owner ? <Who info={owner} zoom={false} /> : null}{here && plan.owner === here ? '（这个话题）' : ''} 汇总
          </>
        )}
        <ChevronDown className="rc-d" />
      </button>
      {open
        ? createPortal(
            <span
              ref={pop}
              className="rm-menu rc-menu rc-menu-portal"
              role="menu"
              aria-label="换一位汇总"
              data-testid="route-chip-menu"
              style={popStyle ?? { position: 'fixed', left: 8, top: 8, width: 240, zIndex: 70, visibility: 'hidden' }}
            >
              {router ? <span className="rc-h t3">由管家分派负责人，也可直接指定</span> : null}
              {!router && owner ? <span className="rc-cur" role="menuitem" aria-disabled="true"><Check /><Who info={owner} zoom={false} /><span className="t3">{here && plan.owner === here ? '这个话题' : '汇总方'}</span></span> : null}
              {plan.choices.map((k: string) => (
                <button type="button" role="menuitem" key={k} onClick={() => { onIntegrator(k); close(); }} data-testid="change-integrator-pick">
                  <span className="rc-gap" />由 <Who info={info(k)} zoom={false} /> 汇总
                </button>
              ))}
              {chosen ? <button type="button" role="menuitem" onClick={() => { onIntegrator(null); close(); }}><span className="t3">恢复默认</span></button> : null}
            </span>,
            portalRoot(),
          )
        : null}
    </span>
  );
};

const PICK_TAP_SLOP_PX = 10;
const PICK_TOUCH_DEDUP_MS = 400;

/** 输入框上沿：打 @ 时的候选（每行头像、名字，话题再带标题和状态）、引用哪条；话题页没点人时一个“请人一起看”。 */
export const RouteTop: React.FC<{
  plan: Plan;
  quote: QuoteRef | null;
  found: Candidate[] | null;
  active: number;
  info: (key: string) => MentionInfo;
  onPick: (key: string) => void;
  onClearQuote: () => void;
  /** 话题页：没点人时露一个“请人一起看”（在输入框里打一个 @） */
  onInvite?: () => void;
  /** 正文里已经有人了 */
  hasPicks: boolean;
}> = ({ plan, quote, found, active, info, onPick, onClearQuote, onInvite, hasPicks }) => {
  const desktop: boolean = useIsDesktop();
  const touchStart = useRef<{ x: number; y: number; key: string; moved: boolean } | null>(null);
  const lastTouchPickAt = useRef<number>(0);
  const showInvite: boolean = Boolean(desktop && onInvite && !hasPicks && !found && !quote);
  if (!found && !quote && !showInvite) return null;
  const commitPick = (key: string): void => {
    clearMentionListInteraction();
    onPick(key);
  };
  return (
  <div className="rm-top">
    {found ? (
      <div
        className="rm-picks"
        role="listbox"
        aria-label="@ 谁"
        data-testid="mention-list"
        onPointerDown={() => markMentionListInteraction()}
        onTouchStart={() => markMentionListInteraction()}
      >
        {found.length ? <div className="rm-picks-hd">提及成员或专项（共 {found.length} 项）</div> : null}
        {found.length ? found.map((c: Candidate, i: number) => (
          <button
            type="button"
            role="option"
            aria-selected={i === active}
            key={c.key}
            className={`rm-pick${i === active ? ' on' : ''}${c.dim ? ' dim' : ''}`}
            data-key={c.key}
            onMouseDown={(e: React.MouseEvent) => {
              e.preventDefault();
              markMentionListInteraction();
            }}
            onTouchStart={(e: React.TouchEvent) => {
              markMentionListInteraction();
              const t: React.Touch | undefined = e.touches[0];
              touchStart.current = t ? { x: t.clientX, y: t.clientY, key: c.key, moved: false } : null;
            }}
            onTouchMove={(e: React.TouchEvent) => {
              const s = touchStart.current;
              const t: React.Touch | undefined = e.touches[0];
              if (!s || !t) return;
              if (Math.abs(t.clientX - s.x) > PICK_TAP_SLOP_PX || Math.abs(t.clientY - s.y) > PICK_TAP_SLOP_PX) s.moved = true;
            }}
            onTouchCancel={() => {
              touchStart.current = null;
            }}
            onTouchEnd={(e: React.TouchEvent) => {
              const s = touchStart.current;
              touchStart.current = null;
              if (!s || s.moved || s.key !== c.key) return;
              e.preventDefault();
              lastTouchPickAt.current = Date.now();
              commitPick(c.key);
            }}
            onClick={(e: React.MouseEvent) => {
              if (Date.now() - lastTouchPickAt.current < PICK_TOUCH_DEDUP_MS) {
                e.preventDefault();
                return;
              }
              e.preventDefault();
              commitPick(c.key);
            }}
          >
            <Who info={info(c.key)} />
            {c.role === TOPIC ? <span className="rm-ptitle">{c.title}</span> : <span className="rm-ptitle" />}
            {c.role === TOPIC && c.state ? <span className="rm-pstate">{c.state}</span> : c.dim ? <span className="t3">收起了</span> : null}
          </button>
        )) : <span className="t3 rm-none">未找到匹配成员或话题</span>}
      </div>
    ) : null}
    {quote ? (
      <div className="rm-quote" data-testid="room-quote">
        <QuoteIcon />
        <span className="rm-qwho">
          {quote.collab && plan.collab ? <>回复这次协作 · 由 <Who info={info(plan.owner)} /> 汇总</> : `引用 ${quote.who}`}
        </span>
        <span className="rm-qtx">{(quote.text || quote.who).replace(/\s+/gu, ' ')}</span>
        <button type="button" className="rm-x" onClick={onClearQuote} aria-label="取消引用" title="取消引用"><X /></button>
      </div>
    ) : null}
    {desktop && onInvite && !hasPicks && !found && !quote ? (
      <button type="button" className="rm-invite" onClick={onInvite} title="邀请其他成员或话题协作" data-testid="invite">
        <UserPlus />请人一起看
      </button>
    ) : null}
  </div>
  );
};

/** 你说的那句下面的去向：“→ [头像] 汇总 · 协助 [头像][头像]”“→ 管家 → [T12]”；窄栏每个名字最多两行，点击原地切换看全称 */
export const RouteWho: React.FC<{ t: RoomTurn; snap: SnapshotResponse | undefined; butler: string | null }> = ({ t, snap, butler }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  const v: RouteView | undefined = t.routeView;
  const keys: string[] = v ? [...(v.integrator ? [v.integrator] : []), ...(v.helpers ?? []), ...v.to] : [];
  const structured: boolean = Boolean(v && t.route && keys.every((k: string) => knownKey(k, snap, butler)) && (!v.via || butler));
  const toggle = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    setExpanded((prev: boolean) => !prev);
  };
  if (!structured) {
    if (!t.route) return null;
    return (
      <button
        type="button"
        className={`rt rt-btn rt-plain-btn${expanded ? ' is-open' : ''}`}
        data-testid="route-who"
        aria-expanded={expanded}
        aria-label={t.route}
        title={t.route}
        onClick={toggle}
      >
        <span className="rt-plain">{t.route}</span>
      </button>
    );
  }
  const who = (k: string): React.ReactNode => <Who key={k} info={mentionInfo(k, snap, butler)} />;
  return (
    <button
      type="button"
      className={`rt rt-btn${expanded ? ' is-open' : ''}`}
      data-testid="route-who"
      aria-expanded={expanded}
      aria-label={t.route}
      title={t.route}
      onClick={toggle}
    >
      <span className="rt-arrow" aria-hidden="true">→</span>
      <span className="rt-list">
        {v!.via && butler ? <>{who(butler)}{v!.to.length ? <span className="rt-sep" aria-hidden="true">→</span> : null}</> : null}
        {v!.integrator ? <>{who(v!.integrator)}<span className="rt-meta">汇总</span>{v!.helpers?.length ? <><span className="rt-meta">· 协助</span>{v!.helpers.map(who)}</> : null}</> : v!.to.map(who)}
      </span>
    </button>
  );
};

/** 滚到指定窗格（默认当前文档）底下的问题面板（data-question-anchor） */
export const toQuestion = (root?: ParentNode | null): void => {
  scrollPaneToQuestion(root);
};

/** 专项页负责人对话的顶上：负责人在等你答的题，和话题页总览的“等你 · 要你定”同一条带子；去回答滚到底下的问题面板 */
export const AskBand: React.FC<{ q: QuestionView }> = ({ q }) => {
  const paneRoot = usePaneRootRef();
  const { label, head } = askBand(q);
  return (
    <div className="a-ovwrap rm-askband">
      <section className="a-ov ov2" aria-label="等你 · 要你定">
        <div className="ov2-band">
          <div className="ov2-l1">{label}</div>
          <h2 className="ov2-head">{head}</h2>
          <div className="ov2-act">
            <button type="button" className="btn pri sm" onClick={() => toQuestion(paneRoot.current)}>去回答</button>
          </div>
        </div>
      </section>
    </div>
  );
};

/** 选中一段字时浮出的“引用这段” */
export const SelectionQuote: React.FC<{ at: { x: number; y: number }; onClick: () => void }> = ({ at, onClick }) => (
  <button
    type="button"
    className="rm-selq"
    style={{ left: at.x, top: at.y }}
    onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
    onClick={onClick}
  >
    <QuoteIcon />引用这段
  </button>
);

/** 说话人的头像：管家是管家那张图，负责人是它专项的固定头像（旧数据没分到时一个“负”字），话题是它的 T 号 */
export const RoleAvatar: React.FC<{ who: { kind: 'butler' | 'lead' | 'topic' | 'model'; avatar?: string; number?: number | null }; zoom?: boolean }> = ({ who, zoom = false }) => {
  if (who.kind === 'topic') return <TopicBadge number={who.number} />;
  const name: string | undefined = who.kind === 'butler' ? 'butler' : who.avatar;
  if (hasPicture(name)) return <span className="rm-pic"><Picture name={name} size={28} zoom={zoom} /></span>;
  return <span className={`avc rm-av ${who.kind}`}>{who.kind === 'lead' ? '负' : '管'}</span>;
};
