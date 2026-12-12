import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Link2, MoreHorizontal, Plus } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { isRoomFetched, useRoomTurns, useSnapshot, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { butlerActionFlags, butlerHref, copyActionLink, useActionCaps } from './actions';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { RoleAvatar } from './RoleAvatar';
import { SchedulerBackupBar } from './SchedulerBackupBar';
import { SessionChip } from './SessionChip';
import { Sheet } from './m/Sheet';
import { Pill } from './ui';
import { engineText, toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  openQuestionKeys,
  resolveTopicHeadTone,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { filterOwnTurns, resolveRoomRuntimeState } from './convState';
import { lastAgent } from './topicText';
import { shortModelLabel } from './mobileLobby';

const ButlerPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const caps = useActionCaps();
  const flags = butlerActionFlags(caps);
  const [moreOpen, setMoreOpen] = useState<boolean>(false);

  const room = useMemo(() => ({ scope: 'butler' as const }), []);
  const rq = useRoomTurns(true, null, data?.butler_key ?? null, { scope: 'butler' });
  const key: string | null = data?.butler_key ?? rq.data?.butler_key ?? null;
  const t = data?.topics.find((x) => x.key === key);
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(data), [data]);
  const ownTurnsReady: boolean = Boolean(key && rq.data && (rq.isFetchedAfterMount || isRoomFetched({ scope: 'butler' })));
  const ownTurns = useMemo(
    () => (key && rq.data ? filterOwnTurns(rq.data.turns, key, true) : []),
    [key, rq.data],
  );
  const runtime = useMemo(
    () => (key
      ? resolveRoomRuntimeState({
          kind: 'butler',
          topicKey: key,
          ownTurnsReady,
          ownTurns,
          topic: t,
          qKeys,
          snapLive,
        })
      : null),
    [key, ownTurnsReady, ownTurns, t, qKeys, snapLive],
  );
  const lastButler = useMemo(() => lastAgent(ownTurns), [ownTurns]);
  const butlerTone: ToneKey | null = useMemo(() => {
    if (!t || !runtime) return null;
    const baseView = selectTopicView(t, { qKeys, live: snapLive });
    return resolveTopicHeadTone({
      topic: t,
      baseTone: baseView.tone,
      turnsReady: ownTurnsReady,
      running: runtime.running,
      failed: !runtime.running && isFailedTurn(lastButler?.status),
      pressing: selectStopPressing(t),
      lastStatus: lastButler?.status,
      snapLive,
      qKeys,
    });
  }, [t, runtime, qKeys, snapLive, ownTurnsReady, lastButler?.status]);
  const showHeadBadge: boolean = butlerTone === 'waiting'
    || butlerTone === 'stopped'
    || butlerTone === 'stuck'
    || butlerTone === 'running'
    || butlerTone === 'queued';
  const mobileSub: React.ReactNode = useMemo(() => {
    if (desktop) return undefined;
    if (t && showHeadBadge && butlerTone) {
      return (
        <>
          <span className="short">管家</span>
          <span className="m-conv-sub-sep">·</span>
          <span className={`m-conv-sub-txt tone-${butlerTone}`}>{toneWord(butlerTone)}</span>
        </>
      );
    }
    return <span className="short">一对一对话 · 含直管话题回显</span>;
  }, [desktop, t, showHeadBadge, butlerTone]);
  const desktopSub: string | undefined = useMemo(() => {
    if (!desktop) return undefined;
    const parts: string[] = [t ? engineText(t) : '', '一对一对话 · 含直管话题回显'].filter(Boolean);
    return parts.join(' · ') || undefined;
  }, [desktop, t]);
  const butlerShortModel: string = t ? shortModelLabel(t.model_name || engineText(t)) : '';
  const hasMoreMenu: boolean = Boolean(t?.session || flags.newTopic || flags.copyLink);

  return (
    <div className="butler-page-wrap" data-testid="butler-page">
      <Head
        title="管家"
        back={desktop ? undefined : '/lobby'}
        tags={<span className="pj-av-static"><RoleAvatar name="butler" size={desktop ? 24 : 20} zoom zoomLabel="管家" /></span>}
        sub={desktopSub}
        mSub={mobileSub}
        badge={desktop && t && showHeadBadge && butlerTone ? <Pill tone={butlerTone} big /> : undefined}
        right={key ? (
          desktop ? (
            <>
              <SessionChip topic={t} />
              {flags.newTopic ? (
                <Link to="/new" className="butler-new-btn short" data-testid="butler-new-topic-btn">
                  <Plus aria-hidden="true" />
                  <span>新建话题</span>
                </Link>
              ) : null}
            </>
          ) : (
            hasMoreMenu ? (
              <button
                type="button"
                className="mtop-more"
                aria-label="管家更多操作"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
                data-testid="butler-more-btn"
              >
                <MoreHorizontal aria-hidden="true" />
              </button>
            ) : null
          )
        ) : undefined}
      />
      <SchedulerBackupBar role="butler" />
      {!desktop && key && hasMoreMenu ? (
        <Sheet open={moreOpen} onClose={() => setMoreOpen(false)} title="管家">
          {t?.session ? (
            <div className="tm-meta">
              <div className="tm-sess">
                <span className="tm-sess-lbl">会话上下文</span>
                <SessionChip topic={t} />
              </div>
            </div>
          ) : null}
          <div className="tm-list">
            {flags.newTopic ? (
              <Link to="/new" className="tm-item" onClick={() => setMoreOpen(false)} data-testid="butler-mobile-new-btn">
                <Plus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>新建话题</span>
                  <span className="tm-item-sub">直接开启一条独立话题或专项子话题</span>
                </span>
              </Link>
            ) : null}
            {flags.copyLink ? (
              <button
                type="button"
                className="tm-item"
                data-testid="butler-more-copy-link"
                onClick={() => {
                  copyActionLink(butlerHref());
                  setMoreOpen(false);
                }}
              >
                <Link2 aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>复制链接</span>
                </span>
              </button>
            ) : null}
          </div>
        </Sheet>
      ) : null}
      {key ? (
        <Conversation
          key={key}
          topicKey={key}
          mode="chat"
          who="管家"
          butler
          room={room}
          mobileModelLabel={butlerShortModel}
          mobileModelTo="/settings/config"
          empty={(
            <div className="nb-empty" data-testid="butler-empty">
              <b>还没有和管家的对话记录</b>
              <span>在下方直接和管家一对一沟通，直管独立话题的结论也会回显在这里。</span>
            </div>
          )}
          placeholder={desktop ? '和管家说话，或输入 @ 提及专项、话题' : '发消息给管家…'}
        />
      ) : (rq.isLoading || !snapLive) ? (
        <div className="nb-empty">
          <span>正在载入对话…</span>
        </div>
      ) : (
        // 空状态照 docs/ui.md 第 7 节：说真的，说下一步做什么
        <div className="nb-empty">
          <b>还没有和管家的对话</b>
          <span>在飞书私聊里跟 Covey 说一句要做的事，对话会出现在这里。</span>
        </div>
      )}
    </div>
  );
};
export default ButlerPage;
