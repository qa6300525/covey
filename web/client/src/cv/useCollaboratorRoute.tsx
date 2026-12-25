import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { toast } from 'sonner';
import type { CollabView, LaunchModel, SayFile, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSendOutbox, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { addPending, getDraft, patchPending, setDraft, type PendingFile } from '@client/src/lib/conv-store';
import { errorText } from '@client/src/lib/workbench-format';
import { localImage } from './attachments';
import { useSay, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import { CouncilLauncherModal, type SortedCouncilModel } from './CouncilPicker';
import { sortModels } from './modelSort';
import { quoteText, speaker, type RoomTurn } from './room';
import { RouteChip, RouteTop, type ModelMentionCandidate } from './RoomBits';
import {
  dropMention,
  isModelMention,
  mentionsIn,
  modelKeyFromMention,
  modelMentionKey,
  participants,
  plainMentions,
  stripMentionsText,
  type MentionAttrs,
  type MentionRef,
} from './mention';
import { clearMentionEnv, onMentionRequest, setMentionEnv } from './MentionNode';
import type { Trigger } from './RichText';
import {
  boxInput, candidates, fixedTo, knownKey, mentionInfo, plan as planSay, quoted, sayPayload, searchCandidates, stewardSendError, strayed, syncPicks,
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
  getText: () => string;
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
  onFollowBottom?: () => void;
}

/** 大厅点名（@ 成员胶囊 + 汇总方路由）与话题页 @ 模型（拉起完整子 Agent）及引用逻辑 */
export function useCollaboratorRoute({
  topicKey,
  mode,
  butler,
  answering,
  running,
  liveMode,
  onQueueEnqueue,
  maxSeq,
  getText,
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
  onFollowBottom,
}: UseCollaboratorRouteParams) {
  const location = useLocation();
  const send = useSendOutbox();
  const say = useSay(topicKey);

  const fixedLead: string = room?.lead?.key ?? '';
  const canRoomPick: boolean = !!room && !fixedLead;
  const canModelAt: boolean = !room && mode === 'topic' && !butler && !answering && (topic?.kind === 'topic' || topic?.kind === 'lead');

  const [picks, setPicks] = useState<string[]>(() =>
    participants([], getDraft(topicKey)).filter((k: string) => !isModelMention(k)),
  );
  const [pickedModels, setPickedModels] = useState<string[]>(() =>
    canModelAt
      ? [...new Set<string>(mentionsIn(getDraft(topicKey)).filter((m: MentionRef) => isModelMention(m.key)).map((m: MentionRef) => modelKeyFromMention(m.key)).filter(Boolean))]
      : [],
  );
  useEffect(() => {
    setPickedModels(
      canModelAt
        ? [...new Set<string>(mentionsIn(getText()).filter((m: MentionRef) => isModelMention(m.key)).map((m: MentionRef) => modelKeyFromMention(m.key)).filter(Boolean))]
        : [],
    );
  }, [topicKey, canModelAt, getText]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [quote, setQuote] = useState<QuoteRef | null>(null);
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [councilOpen, setCouncilOpen] = useState<boolean>(false);
  // @ 候选或讨论室发起面板开着时，设置每 10 秒取一次（模型可用的小绿点在里面）；平时不定时拉
  const { data: settings } = useSettingsForTopic(topicKey, canModelAt && (trigger !== null || councilOpen));
  const [active, setActive] = useState<number>(0);
  const [sel, setSel] = useState<TextSelectionQuote | null>(null);

  const currentModelKey: string | undefined = topic?.config?.model;
  const councilDefaults = useMemo(() => {
    const cfg = settings?.data?.config;
    if (!cfg || 'error' in cfg) return undefined;
    return cfg.council;
  }, [settings]);
  const sortedCouncilModels: SortedCouncilModel[] = useMemo(() => {
    const raw: LaunchModel[] = settings?.data?.launch?.models ?? [];
    return sortModels(
      raw,
      (m: LaunchModel) => m.key,
      (m: LaunchModel) => m.label,
      (m: LaunchModel) => m.health,
    );
  }, [settings]);

  const allModels: ModelMentionCandidate[] = useMemo(
    () =>
      sortedCouncilModels.map(({ item: m, family }) => ({
        key: m.key,
        label: m.label,
        harness_title: m.harness_title,
        family: family.label,
        health: m.health,
        isMain: !!currentModelKey && m.key === currentModelKey,
      })),
    [sortedCouncilModels, currentModelKey],
  );

  const modelByKey = useMemo(
    () => new Map<string, ModelMentionCandidate>(allModels.map((m) => [m.key, m])),
    [allModels],
  );

  const modelFound: ModelMentionCandidate[] | null = useMemo(() => {
    if (!canModelAt || !trigger) return null;
    const q: string = trigger.query.trim().toLowerCase();
    if (!q) return allModels;
    const hits = allModels.filter((m: ModelMentionCandidate) =>
      m.label.toLowerCase().includes(q)
      || m.key.toLowerCase().includes(q)
      || m.harness_title.toLowerCase().includes(q)
      || m.family.toLowerCase().includes(q),
    );
    return hits.sort((a: ModelMentionCandidate, b: ModelMentionCandidate) => {
      const aPre = a.label.toLowerCase().startsWith(q) || a.family.toLowerCase().startsWith(q) ? 0 : 1;
      const bPre = b.label.toLowerCase().startsWith(q) || b.family.toLowerCase().startsWith(q) ? 0 : 1;
      return aPre - bPre;
    });
  }, [canModelAt, trigger, allModels]);

  const here: string | null = room ? null : topicKey;
  const planInput: PlanInput = boxInput(
    { room, topicKey, canPick: canRoomPick, picks, integrator: chosen },
    { quote, snap, butler: butlerKey, collabs },
  );
  const planRef = useRef<PlanInput>(planInput);
  planRef.current = planInput;
  const sayPlan: Plan = planSay(planInput);
  const cands: Candidate[] = useMemo(() => (canRoomPick ? candidates(snap) : []), [canRoomPick, snap]);
  const found: Candidate[] | null = canRoomPick && trigger ? searchCandidates(cands, trigger.query) : null;
  const infoOf = (k: string): MentionInfo => {
    if (isModelMention(k)) {
      const mk = modelKeyFromMention(k);
      const hit = modelByKey.get(mk);
      return { key: k, kind: 'model', label: hit?.label ?? mk };
    }
    return mentionInfo(k, snap, butlerKey);
  };

  const onText = (v: string): void => {
    setText(v);
    if (canModelAt) {
      const nextModels: string[] = [
        ...new Set<string>(
          mentionsIn(v)
            .filter((m: MentionRef) => isModelMention(m.key))
            .map((m: MentionRef) => modelKeyFromMention(m.key))
            .filter(Boolean),
        ),
      ];
      setPickedModels((prev: string[]) =>
        prev.length === nextModels.length && prev.every((k: string, i: number) => k === nextModels[i]) ? prev : nextModels,
      );
    }
    if (!canRoomPick) return;
    const cur: PlanInput = planRef.current;
    const next = syncPicks(cur, v);
    const roomOnlyPicks = next.picks.filter((k: string) => !isModelMention(k));
    if (next.integrator !== cur.integrator || roomOnlyPicks.length !== cur.picks.length || roomOnlyPicks.some((k: string, i: number) => k !== cur.picks[i])) {
      planRef.current = { ...cur, picks: roomOnlyPicks, integrator: next.integrator };
      setPicks(roomOnlyPicks);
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

  const pickModel = (item: ModelMentionCandidate): void => {
    inputRef.current?.mention(
      { key: modelMentionKey(item.key), kind: 'model', label: item.label },
      trigger ?? undefined,
    );
    setTrigger(null);
    setActive(0);
    focusInput();
  };

  const dropKey = (key: string): void => {
    const v: string = dropMention(getText(), key);
    setDraft(topicKey, v);
    inputRef.current?.setText?.(v);
    onText(v);
  };

  const invite = (): void => {
    setActive(0);
    const curText: string = getText();
    inputRef.current?.insert(curText && !/\s$/u.test(curText) ? ' @' : '@');
  };

  useEffect(() => (canRoomPick ? onMentionRequest((a: MentionAttrs) => {
    inputRef.current?.mention(a);
    focusInput();
  }) : undefined), [canRoomPick]);

  const activeCouncil = useMemo(
    () =>
      (topic?.councils ?? []).find(
        (c) => c.status === 'running' || c.status === 'awaiting_owner' || c.status === 'synthesizing',
      ) ?? null,
    [topic?.councils],
  );

  const infoMap = useMemo(() => {
    const m = new Map<string, MentionInfo>();
    if (canRoomPick) {
      for (const k of picks) {
        if (knownKey(k, snap, butlerKey)) m.set(k, mentionInfo(k, snap, butlerKey));
      }
    }
    if (canModelAt) {
      for (const mk of pickedModels) {
        const key: string = modelMentionKey(mk);
        const hit = modelByKey.get(mk);
        m.set(key, { key, kind: 'model', label: hit?.label ?? mk });
      }
    }
    return m;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canRoomPick, canModelAt, picks.join('\u0000'), pickedModels, modelByKey, snap, butlerKey]);

  const summarizer: string | null = canRoomPick && sayPlan.chip === 'collab' ? sayPlan.owner : null;
  const canSet: boolean = canRoomPick && (sayPlan.chip === 'collab' || sayPlan.chip === 'router');
  const setIntegrator = (k: string): void => setChosen(k);

  useEffect(() => {
    if (!canRoomPick && !canModelAt) return undefined;
    setMentionEnv({ info: infoMap, summarizer, canSet, setIntegrator, remove: dropKey });
    return undefined;
  });
  useEffect(() => () => clearMentionEnv(), []);

  const routeSend = (raw: string, files: SayFile[]): boolean => {
    const value: string = plainMentions(raw);
    const modelsInMsg: string[] = !room
      ? [...new Set<string>(mentionsIn(raw).filter((x: MentionRef) => isModelMention(x.key)).map((x: MentionRef) => modelKeyFromMention(x.key)).filter(Boolean))]
      : [];
    if (!room && modelsInMsg.length > 0) {
      const taskBody: string = stripMentionsText(raw);
      if (!taskBody && !files.length && !quote) {
        toast.error('请写清楚要交给子 Agent 处理的问题或任务');
        return false;
      }
      if (modelsInMsg.length > 6) {
        toast.error('单次最多同时 @ 6 个模型');
        return false;
      }
      const body: string = quoted(value, quote).trim();
      const id: string = newOpId();
      const shown: PendingFile[] = files.map((f: SayFile) => ({ name: f.name, mime: f.mime, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
      const modelPayload: Record<string, unknown> = { text: body, ...(files.length ? { files } : {}), models: modelsInMsg };
      addPending(topicKey, {
        id, text: body, at: Date.now(), baseSeq: maxSeq, phase: 'sending', ...(shown.length ? { files } : {}),
        retry: { kind: 'say', topic_key: topicKey, payload: modelPayload }, draft: raw,
      });
      send.mutate(
        {
          op_id: id,
          kind: 'say',
          topic_key: topicKey,
          payload: modelPayload,
        },
        {
          onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }),
          onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }),
        },
      );
      setQuote(null);
      setTrigger(null);
      return true;
    }
    if (sayPlan.blocked) {
      toast.error(sayPlan.blocked);
      return false;
    }
    const stray: string = strayed(fixedTo({ room, topicKey }), sayPlan, snap, butlerKey);
    if (stray) {
      toast.error(stray);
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
    const payload: Record<string, unknown> = sayPayload(raw, files, planInput, sayPlan);
    const body: string = typeof payload.text === 'string' ? payload.text : '';
    const error = stewardSendError(planInput, body, files);
    if (error) {
      toast.error(error);
      return false;
    }
    const target: string | null = sayPlan.topicKey;
    if (!target || (!body && !files.length)) return false;
    const id: string = newOpId();
    const shown: PendingFile[] = files.map((f: SayFile) => ({ name: f.name, mime: f.mime, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
    addPending(topicKey, {
      id, text: body, at: Date.now(), baseSeq: maxSeq, phase: 'sending', ...(shown.length ? { files: shown } : {}),
      retry: { kind: 'say', topic_key: target, payload }, draft: raw,
    });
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
    if (modelFound) {
      if (e.key === 'Escape') {
        e.preventDefault();
        setTrigger(null);
        return true;
      }
      if (!modelFound.length) return false;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : modelFound.length - 1)) % modelFound.length);
        return true;
      }
      if ((e.key === 'Enter' && !e.metaKey && !e.ctrlKey) || e.key === 'Tab') {
        e.preventDefault();
        pickModel(modelFound[Math.min(active, modelFound.length - 1)]);
        return true;
      }
      return false;
    }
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

  const openCouncilEntry = (): void => {
    if (activeCouncil) {
      const cards = boxRef.current?.querySelectorAll<HTMLElement>('[data-testid="council-card"]');
      const lastCard = cards && cards.length ? cards[cards.length - 1] : null;
      if (lastCard) {
        lastCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
        onUnfollow();
      }
      toast.info('当前话题已有正在进行的讨论聊天室，可在卡片内继续插话或拍板');
      return;
    }
    setCouncilOpen(true);
  };

  const councilBusyReason: string = running
    ? '当前话题正在执行中，等这一轮结束后即可开启讨论室'
    : activeCouncil
      ? '当前话题已有正在进行的讨论聊天室'
      : '';

  const councilModal: React.ReactNode = canModelAt && sortedCouncilModels.length >= 2 ? (
    <CouncilLauncherModal
      open={councilOpen}
      onClose={() => setCouncilOpen(false)}
      topicKey={topicKey}
      maxSeq={maxSeq}
      models={sortedCouncilModels}
      currentModelKey={currentModelKey}
      defaults={councilDefaults}
      initialPrompt={councilOpen ? getText() : ''}
      busyReason={councilBusyReason}
      onLaunched={(usedInitialPrompt: boolean) => {
        if (usedInitialPrompt) {
          setDraft(topicKey, '');
          inputRef.current?.setText?.('');
          onText('');
        }
        onFollowBottom?.();
      }}
    />
  ) : null;

  const activeListLen: number = modelFound?.length ?? found?.length ?? 1;
  const route: ComposerRoute | null = room || canModelAt ? {
    top: (
      <RouteTop
        plan={sayPlan}
        quote={quote}
        found={found}
        modelFound={modelFound}
        groupModels={!!modelFound && !(trigger?.query.trim())}
        active={Math.min(active, Math.max(0, activeListLen - 1))}
        info={infoOf}
        onPick={pickKey}
        onPickModel={pickModel}
        onClearQuote={() => setQuote(null)}
      />
    ),
    chip: fixedLead || !canRoomPick
      ? null
      : <RouteChip plan={sayPlan} info={infoOf} here={here} chosen={!!chosen} onIntegrator={(k: string | null) => setChosen(k)} />,
    onAtClick: canModelAt && allModels.length > 0 ? invite : undefined,
    onCouncilClick: canModelAt && sortedCouncilModels.length >= 2 ? openCouncilEntry : undefined,
    councilActive: !!activeCouncil,
    title: pickedModels.length > 0
      ? `派 ${pickedModels.length} 个模型作为完整子 Agent 工作，完成后交回当前主模型`
      : sayPlan.title,
    keys: pickerKeys,
    send: routeSend,
    onTrigger: (t: Trigger | null) => {
      setTrigger(t);
      if (t) setActive(0);
    },
    ...(canRoomPick && sayPlan.blocked ? { blocked: sayPlan.blocked } : {}),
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
    hasQuote: !!quote,
    councilModal,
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
