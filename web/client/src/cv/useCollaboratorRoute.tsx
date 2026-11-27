import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { toast } from 'sonner';
import type { CollabView, SayFile, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSendOutbox } from '@client/src/hooks/use-workbench';
import { addPending, getDraft, patchPending, setDraft } from '@client/src/lib/conv-store';
import { errorText } from '@client/src/lib/workbench-format';
import { useSay, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import { CouncilStrip, CouncilTrigger, DEFAULT_COUNCIL_DRAFT, type CouncilDraft } from './CouncilPicker';
import { members as roomMembers, quoteText, speaker, type Member, type RoomTurn } from './room';
import { RouteChip, RouteTop } from './RoomBits';
import { dropMention, participants, plainMentions, type MentionAttrs } from './mention';
import { clearMentionEnv, onMentionRequest, setMentionEnv } from './MentionNode';
import type { Trigger } from './RichText';
import {
  candidates, knownKey, mentionInfo, plan as planSay, sayPayload, searchCandidates, syncPicks,
  type Candidate, type Group, type MentionInfo, type Plan, type PlanInput, type QuoteRef,
} from './collab';

export interface TextSelectionQuote {
  x: number;
  y: number;
  turn: RoomTurn;
  text: string;
}

export interface UseCollaboratorRouteParams {
  topicKey: string;
  mode: 'topic' | 'chat';
  butler: boolean;
  answering: boolean;
  running: boolean;
  liveMode: 'queue' | 'steer';
  onQueueEnqueue?: (text: string, files: SayFile[]) => void;
  maxSeq: number;
  text: string;
  setText: (v: string) => void;
  inputRef: React.RefObject<ComposerHandle | null>;
  boxRef: React.RefObject<HTMLDivElement | null>;
  room?: { lead?: { key: string; project: string } };
  roomTurns: RoomTurn[];
  groups: Group[];
  loaded: boolean;
  snap: SnapshotResponse | undefined;
  topic: SnapshotTopic | undefined;
  butlerKey: string | null;
  collabs: CollabView[];
  collabMap: Map<string, CollabView>;
  onUnfollow: () => void;
}

/** 点名（@ 胶囊）、汇总方路由、结构化引用、大厅划词引用与 ?collab= 定位 */
export function useCollaboratorRoute({
  topicKey,
  mode,
  butler,
  answering,
  running,
  liveMode,
  onQueueEnqueue,
  maxSeq,
  text,
  setText,
  inputRef,
  boxRef,
  room,
  roomTurns,
  groups,
  loaded,
  snap,
  topic,
  butlerKey,
  collabs,
  collabMap,
  onUnfollow,
}: UseCollaboratorRouteParams) {
  const location = useLocation();
  const send = useSendOutbox();
  const say = useSay(topicKey);

  const memberList: Member[] = useMemo(() => roomMembers(snap), [snap]);
  const fixedLead: Member | null = room?.lead ? (memberList.find((m: Member) => m.key === room.lead?.key) ?? null) : null;
  const [picks, setPicks] = useState<string[]>(() => participants([], getDraft(topicKey)));
  const [chosen, setChosen] = useState<string | null>(null);
  const [quote, setQuote] = useState<QuoteRef | null>(null);
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [active, setActive] = useState<number>(0);
  const [sel, setSel] = useState<TextSelectionQuote | null>(null);
  const [councilDraft, setCouncilDraft] = useState<CouncilDraft>(() => ({ ...DEFAULT_COUNCIL_DRAFT }));
  useEffect(() => {
    setCouncilDraft({ ...DEFAULT_COUNCIL_DRAFT });
  }, [topicKey]);

  const canPick: boolean = room ? !fixedLead : mode === 'topic' && !butler && topic?.kind === 'topic' && !answering;
  const here: string | null = room ? null : topicKey;
  const planInput: PlanInput = {
    where: room ? 'room' : 'topic',
    here,
    picks: fixedLead ? [fixedLead.key] : canPick ? picks : [],
    integrator: chosen,
    quote,
    snap,
    butler: butlerKey,
    collabs,
  };
  const planRef = useRef<PlanInput>(planInput);
  planRef.current = planInput;
  const sayPlan: Plan = planSay(planInput);
  const cands: Candidate[] = useMemo(() => (canPick ? candidates(snap, here ? [here] : []) : []), [canPick, snap, here]);
  const found: Candidate[] | null = canPick && trigger ? searchCandidates(cands, trigger.query) : null;
  const infoOf = (k: string): MentionInfo => mentionInfo(k, snap, butlerKey);

  const onText = (v: string): void => {
    setText(v);
    if (!canPick) return;
    const cur: PlanInput = planRef.current;
    const next = syncPicks(cur, v);
    if (next.integrator !== cur.integrator || next.picks.length !== cur.picks.length || next.picks.some((k: string, i: number) => k !== cur.picks[i])) {
      planRef.current = { ...cur, picks: next.picks, integrator: next.integrator };
      setPicks(next.picks);
      setChosen(next.integrator);
    }
  };

  const focusInput = (): void => {
    window.requestAnimationFrame(() => inputRef.current?.focus());
  };

  const putQuote = (q: QuoteRef): void => {
    setQuote(q);
    setSel(null);
    focusInput();
  };

  const quoteOf = (t: RoomTurn, part?: string): void => {
    const c: string = t.collab && collabMap.has(t.collab.key) ? t.collab.key : '';
    putQuote({
      key: t.key,
      topic_key: t.topic_key,
      ...(t.orig_seq ? { seq: t.orig_seq } : {}),
      ...(c ? { collab: c } : {}),
      who: speaker(t, snap, butlerKey).name,
      text: quoteText(part ?? t.body),
    });
  };

  const attrsOf = (k: string): MentionAttrs => {
    const i: MentionInfo = infoOf(k);
    return { key: k, kind: i.kind, label: i.label, ...(i.avatar ? { avatar: i.avatar } : {}), number: i.number ?? null };
  };

  const pickKey = (key: string): void => {
    inputRef.current?.mention(attrsOf(key), trigger ?? undefined);
    setTrigger(null);
    setActive(0);
    focusInput();
  };

  const dropKey = (key: string): void => {
    const v: string = dropMention(text, key);
    setDraft(topicKey, v);
    onText(v);
  };

  const invite = (): void => {
    setActive(0);
    inputRef.current?.insert(text && !/\s$/u.test(text) ? ' @' : '@');
  };

  useEffect(() => (canPick ? onMentionRequest((a: MentionAttrs) => {
    inputRef.current?.mention(a);
    focusInput();
  }) : undefined), [canPick]);

  const mentionKeys: string[] = picks;
  const infoMap = useMemo(
    () => new Map<string, MentionInfo>(mentionKeys.filter((k: string) => knownKey(k, snap, butlerKey)).map((k: string) => [k, mentionInfo(k, snap, butlerKey)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mentionKeys.join('\u0000'), snap, butlerKey],
  );
  const summarizer: string | null = sayPlan.chip === 'collab' ? sayPlan.owner : null;
  const canSet: boolean = sayPlan.chip === 'collab' || sayPlan.chip === 'router';
  const setIntegrator = (k: string): void => setChosen(k);

  useEffect(() => {
    if (!canPick) return undefined;
    setMentionEnv({ info: infoMap, summarizer, canSet, setIntegrator, remove: dropKey });
    return undefined;
  });
  useEffect(() => () => clearMentionEnv(), []);

  const routeSend = (raw: string, files: SayFile[]): boolean => {
    const value: string = plainMentions(raw);
    if (!room && councilDraft.models.length > 0) {
      const clean: string = value.trim();
      if (!clean) {
        toast.error('请先写清楚要大家讨论的问题');
        return false;
      }
      if (running) {
        toast.error('当前话题正在执行中，等这一轮结束后再发起多模型讨论');
        return false;
      }
      const id: string = newOpId();
      addPending(topicKey, { id, text: clean, at: Date.now(), baseSeq: maxSeq, phase: 'sending' });
      send.mutate(
        {
          op_id: id,
          kind: 'council',
          topic_key: topicKey,
          payload: {
            text: clean,
            models: councilDraft.models,
            rounds: councilDraft.models.length >= 2 ? councilDraft.rounds : 1,
            angle: councilDraft.angle,
          },
        },
        {
          onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }),
          onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }),
        },
      );
      setCouncilDraft({ ...DEFAULT_COUNCIL_DRAFT });
      return true;
    }
    if (sayPlan.blocked) {
      toast.error(sayPlan.blocked);
      return false;
    }
    if (!room && !picks.length && !quote) {
      if (mode === 'topic' && running && !butler && liveMode === 'queue' && onQueueEnqueue) {
        onQueueEnqueue(value, files);
        return true;
      }
      say(value, maxSeq, files, mode === 'topic' && running && !butler && liveMode === 'queue' ? { queue: true } : undefined);
      return true;
    }
    const payload: Record<string, unknown> = sayPayload(value, files, planInput, sayPlan);
    const body: string = typeof payload.text === 'string' ? payload.text : '';
    const target: string | null = sayPlan.topicKey;
    if (!target || (!body && !files.length)) return false;
    const id: string = newOpId();
    const shown = files.map((f: SayFile) => ({ name: f.name, mime: f.mime }));
    addPending(topicKey, { id, text: body, at: Date.now(), baseSeq: maxSeq, phase: 'sending', ...(shown.length ? { files: shown } : {}) });
    send.mutate(
      { op_id: id, kind: 'say', topic_key: target, payload },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
    setQuote(null);
    setPicks([]);
    setChosen(null);
    setTrigger(null);
    return true;
  };

  const pickerKeys = (e: KeyLike): boolean => {
    if (!found) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      setTrigger(null);
      return true;
    }
    if (!found.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.metaKey && !e.ctrlKey) || e.key === 'Tab') {
      e.preventDefault();
      pickKey(found[Math.min(active, found.length - 1)].key);
      return true;
    }
    return false;
  };

  const canCouncil: boolean = !room && mode === 'topic' && !butler && !answering && (topic?.kind === 'topic' || topic?.kind === 'lead');
  const route: ComposerRoute | null = room || canPick || canCouncil ? {
    top: (
      <RouteTop
        plan={sayPlan}
        quote={quote}
        found={found}
        active={Math.min(active, Math.max(0, (found?.length ?? 1) - 1))}
        info={infoOf}
        onPick={pickKey}
        onClearQuote={() => setQuote(null)}
        onInvite={!room && canPick ? invite : undefined}
        councilTrigger={canCouncil ? (
          <CouncilTrigger
            draft={councilDraft}
            onChange={setCouncilDraft}
            currentModelKey={topic?.config?.model}
            disabled={running}
          />
        ) : undefined}
        councilStrip={canCouncil && councilDraft.models.length > 0 ? (
          <CouncilStrip
            draft={councilDraft}
            onChange={setCouncilDraft}
            currentModelKey={topic?.config?.model}
          />
        ) : undefined}
        hasPicks={picks.length > 0}
      />
    ),
    chip: fixedLead || councilDraft.models.length > 0 ? null : <RouteChip plan={sayPlan} info={infoOf} here={here} chosen={!!chosen} onIntegrator={(k: string | null) => setChosen(k)} />,
    title: councilDraft.models.length > 0 ? `邀请 ${councilDraft.models.length} 个模型讨论，再由当前话题主模型汇总` : sayPlan.title,
    keys: pickerKeys,
    send: routeSend,
    onTrigger: (t: Trigger | null) => {
      setTrigger(t);
      if (t) setActive(0);
    },
    ...(sayPlan.blocked ? { blocked: sayPlan.blocked } : {}),
  } : null;

  const replyCollab = (row: RoomTurn, c: CollabView | undefined): void => {
    if (!c) return;
    const asked: string = c.asks.find((a) => a.to === topicKey)?.text ?? '';
    putQuote({ key: row.key, topic_key: topicKey, ...(row.seq ? { seq: row.seq } : {}), collab: c.key, who: '这次协作', text: asked });
  };

  const focusCollab: string | null = new URLSearchParams(location.search).get('collab');
  const collabFor = useRef<string>('');
  useEffect(() => {
    if (!focusCollab || !loaded) return;
    const id = `${location.key}:${focusCollab}`;
    if (collabFor.current === id) return;
    const el: Element | null | undefined = boxRef.current?.querySelector(`[data-collab="${CSS.escape(focusCollab)}"]`);
    if (!el) return;
    collabFor.current = id;
    el.scrollIntoView({ block: 'center' });
    onUnfollow();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusCollab, loaded, groups, location.key]);

  const onMouseUp = (): void => {
    if (!room) return;
    window.setTimeout(() => {
      const s = window.getSelection();
      const words: string = s?.toString().trim() ?? '';
      const node: Node | null | undefined = s?.anchorNode;
      const el: Element | null = node ? (node.nodeType === 1 ? (node as Element) : node.parentElement) : null;
      const host: Element | null | undefined = el?.closest('[data-room-key]');
      const focusEl: Node | null | undefined = s?.focusNode;
      if (!words || !host || !s?.rangeCount || (focusEl && !host.contains(focusEl))) {
        setSel(null);
        return;
      }
      const t: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === host.getAttribute('data-room-key'));
      if (!t) return;
      const r: DOMRect = s.getRangeAt(0).getBoundingClientRect();
      setSel({ x: r.left + r.width / 2, y: r.top - 6, turn: t, text: words });
    }, 0);
  };

  return {
    route,
    onText,
    sel,
    clearSel: () => setSel(null),
    putQuote,
    quoteOf,
    replyCollab,
    focusCollab,
    onMouseUp,
  };
}
