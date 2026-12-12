import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { ArrowDown } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, RoomScopeKind, SayDelivery, SayFile, SayQuote, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { afterSend } from '@client/src/lib/idle';
import { useSendOutbox } from './sendOp';
import { addPending, getDraft, patchPending, setDraft, type PendingFile } from '@client/src/lib/conv-store';
import { errorText } from './format';
import { useSay, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import { localImage } from './attachments';
import { quoteText, speaker, targetRoomForTopic, type RoomTurn } from './room';
import type { FoldScope } from './foldMemory';
import { replyVariantFoldKey, resolveReplyVariant } from './replyVariant';
import { ActivityTargetBar } from './ActivityTargetBar';
import { RouteChip, RouteTop } from './RoomBits';
import { dropMention, participants, plainMentions, type MentionAttrs } from './mention';
import { clearMentionEnv, clearMentionListInteraction, onMentionRequest, setMentionEnv } from './mentionEnv';
import { usePaneId } from './PaneContext';
import type { Trigger } from './RichText';
import { resolveFeedSelection, type SelectionPopoverState } from './SelectionToolbar';
import { appendToDraftMarkdown } from './noteModel';
import {
  boxInput,
  candidates,
  fixedTo,
  knownKey,
  matchMentionCandidates,
  mentionInfo,
  plan as planSay,
  resolvePureButlerPlan,
  sayPayload,
  strayed,
  syncPicks,
  type Candidate,
  type MentionInfo,
  type Plan,
  type PlanInput,
  type QuoteRef,
} from './collab';


interface MentionLocalState {
  trigger: Trigger | null;
  active: number;
}

interface MentionLocalStore {
  getState: () => MentionLocalState;
  setTrigger: (t: Trigger | null, resetActive?: boolean) => void;
  setActive: (next: number | ((cur: number) => number)) => void;
  subscribe: (fn: () => void) => () => void;
}

function createMentionLocalStore(): MentionLocalStore {
  let state: MentionLocalState = { trigger: null, active: 0 };
  const listeners = new Set<() => void>();
  const emit = (): void => {
    for (const fn of listeners) fn();
  };
  return {
    getState: () => state,
    setTrigger: (t: Trigger | null, resetActive = false) => {
      const nextActive: number = resetActive ? 0 : state.active;
      const sameTrig: boolean = state.trigger === t
        || (Boolean(state.trigger) && Boolean(t)
          && state.trigger!.query === t!.query
          && state.trigger!.from === t!.from
          && state.trigger!.to === t!.to
          && Boolean(state.trigger!.composing) === Boolean(t!.composing));
      if (sameTrig && nextActive === state.active) return;
      state = { trigger: t, active: nextActive };
      emit();
    },
    setActive: (next: number | ((cur: number) => number)) => {
      const val: number = typeof next === 'function' ? next(state.active) : next;
      if (val === state.active) return;
      state = { ...state, active: val };
      emit();
    },
    subscribe: (fn: () => void) => {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },
  };
}

/** 下沉的 @ 联想顶条：仅自己订阅局部联想状态，输入 @ 筛选或上下键切选项时不触发外层 Conversation 重渲染 */
const MentionRouteTop = React.memo(function MentionRouteTop({
  store,
  canPick,
  cands,
  plan,
  quote,
  info,
  onPick,
  onClearQuote,
  onInvite,
  hasPicks,
}: {
  store: MentionLocalStore;
  canPick: boolean;
  cands: Candidate[];
  plan: Plan;
  quote: QuoteRef | null;
  info: (key: string) => MentionInfo;
  onPick: (key: string) => void;
  onClearQuote: () => void;
  onInvite?: () => void;
  hasPicks: boolean;
}) {
  const local: MentionLocalState = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  const found: Candidate[] | null = useMemo(
    () => (canPick ? matchMentionCandidates(cands, local.trigger, 40) : null),
    [canPick, cands, local.trigger],
  );
  useEffect(() => {
    if (!canPick || !local.trigger) return undefined;
    const onOutside = (e: PointerEvent): void => {
      const target: EventTarget | null = e.target;
      if (target instanceof Element && target.closest('[data-testid="mention-list"], .cp-lite, .cp-rich, .cp-richbox')) return;
      clearMentionListInteraction();
      store.setTrigger(null);
    };
    document.addEventListener('pointerdown', onOutside, true);
    return () => document.removeEventListener('pointerdown', onOutside, true);
  }, [canPick, local.trigger, store]);

  return (
    <RouteTop
      plan={plan}
      quote={quote}
      found={found}
      active={Math.min(local.active, Math.max(0, (found?.length ?? 1) - 1))}
      info={info}
      onPick={onPick}
      onClearQuote={onClearQuote}
      onInvite={onInvite}
      hasPicks={hasPicks}
    />
  );
});

/**
 * 对话底部输入框的点名、汇总方和引用：大厅和话题页能点名的那一套，
 * 交给谁照 route 算；选中回答里的一段浮出“引用这段”；@ 联想态下沉到 MentionRouteTop，打字选人不重绘外层对话。
 */
export function useConvRoute({ room, topicKey, mode, butler, topic, answering, onRequestComposer, snap, butlerKey, collabs, collabMap, maxSeq, input, roomTurns, targetJobId, paneActive = true, fold }: {
  room: { scope?: RoomScopeKind; lead?: { key: string; project: string } } | undefined;
  topicKey: string;
  mode: 'topic' | 'chat';
  butler: boolean;
  topic: SnapshotTopic | undefined;
  /** 有题在等、底栏处于退让轻条态：点名先放下，收到外部插入请求时先通知外层展开底栏 */
  answering: boolean;
  /** 底栏处于问题卡退让态时，先自动切到「先聊别的」展开底栏再执行动作 */
  onRequestComposer?: (run: () => void) => void;
  snap: SnapshotResponse | undefined;
  butlerKey: string | null;
  collabs: CollabView[];
  collabMap: Map<string, CollabView>;
  maxSeq: number;
  input: React.RefObject<ComposerHandle>;
  roomTurns: RoomTurn[];
  /** 当前话题正在运行的任务号：发补充时带上，避免延迟送达并入下一轮 */
  targetJobId?: string;
  /** 当前保活页是否处于前台展示 */
  paneActive?: boolean;
  /** 当前对话页的折叠与双版本记忆域（由 Conversation 传入，避免两边各拼页键） */
  fold: FoldScope;
}) {
  const paneId: string = usePaneId();
  const desktop: boolean = useIsDesktop();
  const send = useSendOutbox();
  const say = useSay(topicKey);
  const isActivity: boolean = room?.scope === 'activity';
  const isPureButler: boolean = room?.scope === 'butler';
  // 全部动态页底栏显式「发给：@对象」当前选中目标（默认管家，支持点击芯片或「回这句」切换）
  const [activityTargetKey, setActivityTargetKey] = useState<string>('');
  const effectiveActivityTarget: string = activityTargetKey || butlerKey || '';
  const activityTargetRef = useRef<string>(effectiveActivityTarget);
  activityTargetRef.current = effectiveActivityTarget;
  useEffect(() => {
    if (isActivity && !activityTargetKey && butlerKey) {
      setActivityTargetKey(butlerKey);
    }
  }, [isActivity, activityTargetKey, butlerKey]);
  // -- 点名、汇总方、引用（大厅和话题页，包 E）：正文里的 @ 胶囊就是参与者（按第一次插入的先后），不从手打的 @ 或 T 号猜；交给谁、谁汇总照 route --------
  // 负责人对话（专项页的对话页签、席位台选中的负责人）交给谁是定的：就是 room.lead 这位，不再去成员栏里找（T1122：做完的专项不在成员栏，
  // 找不到时当成大厅没点人，话交给了管家）
  const fixedLead: string = room?.lead?.key ?? '';
  /** 点到的人（仅记录正文里的真实 @ 胶囊，与全部动态底栏默认目标严格分离）、用户选的汇总方、引用 */
  const [picks, setPicks] = useState<string[]>(() => participants([], getDraft(topicKey)));
  const [chosen, setChosen] = useState<string | null>(null);
  const [quote, setQuote] = useState<QuoteRef | null>(null);
  const bodyPicksRef = useRef<string[]>(picks);
  bodyPicksRef.current = picks;
  const chosenRef = useRef<string | null>(chosen);
  chosenRef.current = chosen;
  /** 局部 @ 联想状态仓（trigger / active 下沉，不触发外层 Conversation 重渲染） */
  const mentionStoreRef = useRef<MentionLocalStore | null>(null);
  if (!mentionStoreRef.current) mentionStoreRef.current = createMentionLocalStore();
  const mentionStore: MentionLocalStore = mentionStoreRef.current;
  /** 能点名：全部动态、纯管家（允许 @ 提及与协作）、普通话题的话题页（底栏未退让给上方问题卡）；负责人对话交给谁是定的 */
  const canPick: boolean = room ? !fixedLead : mode === 'topic' && !butler && topic?.kind === 'topic' && !answering;
  /** 窗格具备点名能力（用于顶栏「成员」在退让态先自动切到「先聊别的」再插入） */
  const canMentionInPane: boolean = canPick || (!room && mode === 'topic' && !butler && topic?.kind === 'topic');
  const here: string | null = room ? null : topicKey;
  // 全部动态中若正文未手动 @ 成员且未挂引用，则按底栏当前选中的快捷目标对象构造路由计划
  const buildPlanInput = (
    bodyPicks: string[],
    integrator: string | null,
    q: QuoteRef | null,
    actTarget: string,
  ): PlanInput => {
    const resolvedPicks: string[] = isActivity && !bodyPicks.length && !q && actTarget && actTarget !== butlerKey
      ? [actTarget]
      : bodyPicks;
    return boxInput({ room, topicKey, canPick, picks: resolvedPicks, integrator }, { quote: q, snap, butler: butlerKey, collabs });
  };
  const planInput: PlanInput = buildPlanInput(picks, chosen, quote, effectiveActivityTarget);
  const planRef = useRef<PlanInput>(planInput);
  planRef.current = planInput;
  const rawPlan: Plan = planSay(planInput);
  const pureButlerResolved = isPureButler
    ? resolvePureButlerPlan(rawPlan, planInput)
    : { plan: rawPlan, relayViaButler: false };
  const sayPlan: Plan = pureButlerResolved.plan;
  const cands: Candidate[] = useMemo(() => (canPick ? candidates(snap, here ? [here] : []) : []), [canPick, snap, here]);
  const candsRef = useRef<Candidate[]>(cands);
  candsRef.current = cands;
  useEffect(() => {
    if (!canPick || !paneActive) mentionStore.setTrigger(null);
  }, [canPick, paneActive, topicKey, mentionStore]);
  /** 胶囊和头像条上一位的样子（认不得的 key 不给，胶囊用自己存的名字） */
  const infoOf = (k: string): MentionInfo => mentionInfo(k, snap, butlerKey);
  // 正文变了：仅同步正文里的真实 @ 胶囊，绝不把全部动态底栏选中的目标对象误清掉（防 RichText 回车 flush 同帧回落纯管家）
  const onText = (v: string): void => {
    if (!canPick) return;
    const prevBodyPicks: string[] = bodyPicksRef.current;
    const prevChosen: string | null = chosenRef.current;
    const next = syncPicks({ ...planRef.current, picks: prevBodyPicks, integrator: prevChosen }, v);
    if (
      next.integrator !== prevChosen
      || next.picks.length !== prevBodyPicks.length
      || next.picks.some((k: string, i: number) => k !== prevBodyPicks[i])
    ) {
      bodyPicksRef.current = next.picks;
      chosenRef.current = next.integrator;
      planRef.current = buildPlanInput(next.picks, next.integrator, planRef.current.quote, activityTargetRef.current);
      setPicks(next.picks);
      setChosen(next.integrator);
    }
  };
  const [sel, setSel] = useState<SelectionPopoverState | null>(null);
  // 问题面板“写回答”：引用不变，面板不因它重画
  const focusComposer = React.useCallback((): void => input.current?.focus(), []);
  const focusInput = (): void => {
    window.requestAnimationFrame(() => input.current?.focus());
  };
  const putQuote = (q: QuoteRef): void => {
    setQuote(q);
    setSel(null);
    focusInput();
  };
  // 引用一条：结构化引用带它在自己话题里的 seq；属于一次认得的协作就带上它（话进那次协作）；全部动态下同时切换底栏发话对象
  const quoteOf = (t: RoomTurn, part?: string): void => {
    if (isActivity && t.topic_key) {
      activityTargetRef.current = t.topic_key;
      setActivityTargetKey(t.topic_key);
    }
    const c: string = t.collab && collabMap.has(t.collab.key) ? t.collab.key : '';
    const quotedBody: string = part ?? resolveReplyVariant(
      t,
      desktop,
      fold.get(replyVariantFoldKey(t)),
    ).activeBody;
    putQuote({
      key: t.key, topic_key: t.topic_key, ...(t.orig_seq ? { seq: t.orig_seq } : {}), ...(c ? { collab: c } : {}),
      who: speaker(t, snap, butlerKey).name, text: quoteText(quotedBody),
    });
  };
  // 选中一位：把“@查询词”换成胶囊（插入、名单由 onText 跟着算）
  const attrsOf = (k: string): MentionAttrs => {
    const i: MentionInfo = infoOf(k);
    return { key: k, kind: i.kind, label: i.label, ...(i.avatar ? { avatar: i.avatar } : {}), number: i.number ?? null };
  };
  const pickKey = (key: string): void => {
    input.current?.mention(attrsOf(key), mentionStore.getState().trigger ?? undefined);
    mentionStore.setTrigger(null, true);
    focusInput();
  };
  // 移出一位：删掉正文里它的所有 @，走输入框命令通道同步编辑器（名单、汇总方由 onText 重算）
  const dropKey = (key: string): void => {
    const v: string = dropMention(getDraft(topicKey), key);
    if (input.current) input.current.setValue(v);
    else setDraft(topicKey, v);
    onText(v);
  };
  const dropKeyRef = useRef<(key: string) => void>(dropKey);
  dropKeyRef.current = dropKey;
  const stableDropKey = useCallback((key: string): void => dropKeyRef.current(key), []);
  // 话题页“请人一起看”：在输入框末尾打一个 @（和自己打的一样），下面列出能请的
  const invite = (): void => {
    mentionStore.setActive(0);
    const text: string = getDraft(topicKey);
    input.current?.insert(text && !/\s$/u.test(text) ? ' @' : '@');
  };
  const onRequestComposerRef = useRef<((run: () => void) => void) | undefined>(onRequestComposer);
  onRequestComposerRef.current = onRequestComposer;
  // 顶栏「成员」点了一位：按本窗格 paneId 接收，避免多窗格同开时串插到另一格；底栏退让时先切到「先聊别的」展开输入框再插入
  useEffect(() => (canMentionInPane && paneActive ? onMentionRequest((a: MentionAttrs) => {
    const run = (): void => {
      input.current?.mention(a);
      focusInput();
    };
    if (answering && onRequestComposerRef.current) onRequestComposerRef.current(run);
    else run();
  }, paneId) : undefined), [canMentionInPane, paneActive, paneId, answering]);
  // 胶囊要的环境：每位的样子、汇总方（带“汇总”角标）、点胶囊的菜单
  const mentionKeys: string[] = picks;
  const infoMap = useMemo(
    () => new Map<string, MentionInfo>(mentionKeys.filter((k: string) => knownKey(k, snap, butlerKey)).map((k: string) => [k, mentionInfo(k, snap, butlerKey)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mentionKeys.join('\u0000'), snap, butlerKey],
  );
  const summarizer: string | null = sayPlan.chip === 'collab' ? sayPlan.owner : null;
  const canSet: boolean = sayPlan.chip === 'collab' || sayPlan.chip === 'router';
  const setIntegrator = useCallback((k: string): void => setChosen(k), []);
  useEffect(() => {
    if (!canPick || !paneActive) return undefined;
    setMentionEnv({ info: infoMap, summarizer, canSet, setIntegrator, remove: stableDropKey }, paneId);
    return undefined;
  }, [canPick, paneActive, infoMap, summarizer, canSet, setIntegrator, stableDropKey, paneId]);
  useEffect(() => () => clearMentionEnv(paneId), [paneId]);
  const isDirectHere = (p: Plan): boolean => p.chip === '' && (!p.topicKey || p.topicKey === topicKey);
  const routeSend = (raw: string, files: SayFile[], delivery?: SayDelivery, reuseImages: string[] = []): boolean => {
    // 正文里的胶囊记号发出去是纯文字 @T586、@管家：模型读得到谁做什么
    const value: string = plainMentions(raw);
    // 名单读最新的（planRef）：输入框发之前刚把编辑器里的字交出来（RichText flush → onText），这一帧的 picks 可能还是旧的
    const cur: PlanInput = planRef.current;
    const rawCurPlan: Plan = cur === planInput ? rawPlan : planSay(cur);
    const resolvedCur = isPureButler
      ? resolvePureButlerPlan(rawCurPlan, cur)
      : { plan: rawCurPlan, relayViaButler: false };
    const curPlan: Plan = resolvedCur.plan;
    const relayViaButler: boolean = resolvedCur.relayViaButler;
    if (curPlan.blocked) {
      toast.error(curPlan.blocked);
      return false;
    }
    // 认定了对谁说（负责人对话、话题页），算出来却交给别人：拦下不发，不把话悄悄交给管家（T1122）
    const stray: string = strayed(fixedTo({ room, topicKey }), curPlan, snap, butlerKey);
    if (stray) {
      toast.error(stray);
      return false;
    }
    const effectiveDelivery: SayDelivery | undefined = delivery === 'queue' && isDirectHere(curPlan) ? 'queue' : undefined;
    const directTargetJob: string | undefined = effectiveDelivery !== 'queue' && !isActivity && isDirectHere(curPlan) ? targetJobId : undefined;
    // 话题页没点人也没引用：和原来一样，就是对这个话题说
    if (!room && !cur.picks.length && !cur.quote) {
      say(value, maxSeq, files, effectiveDelivery, directTargetJob, reuseImages);
      return true;
    }
    // 纯管家页 @ 专项负责人/专项子话题走管家转达：正文保留 @对象 文字，但不带 to/integrator，确保后端落盘到纯管家会话并由管家转交
    const payloadInput: PlanInput = relayViaButler ? { ...cur, picks: [], integrator: null } : cur;
    const payload: Record<string, unknown> = sayPayload(value, files, payloadInput, curPlan, effectiveDelivery, directTargetJob, reuseImages);
    const body: string = typeof payload.text === 'string' ? payload.text : '';
    const target: string | null = curPlan.topicKey || (isActivity ? effectiveActivityTarget : null);
    if (!target || (!body && !files.length && !reuseImages.length)) return false;
    // v83：全部动态发话显式带上 target_room 与 from_activity，纯管家与负责人对话带上对应 target_room，确保服务端精确归属分房
    const resolvedTargetRoom: string | undefined = relayViaButler
      ? 'butler'
      : targetRoomForTopic(target, butlerKey, snap);
    if (resolvedTargetRoom && (isActivity || isPureButler || room?.lead)) {
      payload.target_room = resolvedTargetRoom;
    }
    if (isActivity) {
      payload.from_activity = true;
    }
    const id: string = newOpId();
    const files0: PendingFile[] = files.map((f: SayFile) => ({ id: f.id, name: f.name, mime: f.mime, size: f.size, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
    const at: number = Date.now();
    const base: number = maxSeq;
    // 先发请求、下一个任务再画气泡和清掉点名（T1081，同停止按钮）：点击里直接改状态，大厅整段重画排在请求前面
    send.mutate(
      { op_id: id, kind: 'say', topic_key: target, payload },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
    const quotePayload: SayQuote | undefined = payload.quote && typeof payload.quote === 'object'
      ? (payload.quote as SayQuote)
      : undefined;
    afterSend(() => {
      addPending(
        topicKey,
        {
          id,
          text: body,
          at,
          baseSeq: base,
          phase: 'sending',
          targetTopicKey: target,
          room: !!room,
          ...(resolvedTargetRoom ? { targetRoom: resolvedTargetRoom } : {}),
          ...(isActivity ? { fromActivity: true } : {}),
          ...(!relayViaButler && cur.picks.length ? { to: [...cur.picks] } : {}),
          ...(!relayViaButler && curPlan.integrator ? { integrator: curPlan.integrator } : {}),
          ...(quotePayload ? { quote: quotePayload } : {}),
          ...(raw !== body ? { rawText: raw } : {}),
          ...(effectiveDelivery === 'queue' ? { delivery: 'queue' } : {}),
          ...(files0.length ? { files: files0 } : {}),
          ...(reuseImages.length ? { reuseImages } : {}),
        },
        target,
        !!room,
        directTargetJob || undefined,
      );
      // 多选只管这一句：发出去就清掉，下一句不自动发给同样几位
      setQuote(null);
      setPicks([]);
      setChosen(null);
      mentionStore.setTrigger(null, true);
    });
    return true;
  };
  const pickerKeys = (e: KeyLike): boolean => {
    const local: MentionLocalState = mentionStore.getState();
    const found: Candidate[] | null = canPick ? matchMentionCandidates(candsRef.current, local.trigger, 40) : null;
    if (!found) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      mentionStore.setTrigger(null);
      return true;
    }
    if (!found.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      mentionStore.setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.shiftKey && !e.altKey) || e.key === 'Tab') {
      e.preventDefault();
      pickKey(found[Math.min(local.active, found.length - 1)].key);
      return true;
    }
    return false;
  };
  const route: ComposerRoute | null = room || canPick ? {
    top: (
      <>
        {isActivity ? (
          <ActivityTargetBar
            snap={snap}
            butlerKey={butlerKey}
            targetKey={effectiveActivityTarget}
            onSelect={(k: string) => {
              activityTargetRef.current = k;
              const nextQuote: QuoteRef | null = quote && quote.topic_key !== k ? null : quote;
              planRef.current = buildPlanInput(bodyPicksRef.current, chosenRef.current, nextQuote, k);
              setActivityTargetKey(k);
              if (quote && quote.topic_key !== k) setQuote(null);
              focusInput();
            }}
          />
        ) : null}
        <MentionRouteTop
          store={mentionStore}
          canPick={canPick}
          cands={cands}
          plan={sayPlan}
          quote={quote}
          info={infoOf}
          onPick={pickKey}
          onClearQuote={() => setQuote(null)}
          onInvite={!room && canPick ? invite : undefined}
          hasPicks={picks.length > 0}
        />
      </>
    ),
    chip: fixedLead ? null : <RouteChip plan={sayPlan} info={infoOf} here={here} chosen={!!chosen} onIntegrator={(k: string | null) => setChosen(k)} />,
    title: sayPlan.title,
    keys: canPick ? pickerKeys : undefined,
    send: routeSend,
    onTrigger: canPick
      ? (t: Trigger | null) => {
          mentionStore.setTrigger(t, Boolean(t));
        }
      : undefined,
    ...(sayPlan.blocked ? { blocked: sayPlan.blocked } : {}),
  } : null;
  // 回执上的“回复这次协作”：引用带上协作，由它的汇总方接
  const replyCollab = (row: RoomTurn, c: CollabView | undefined): void => {
    if (!c) return;
    const asked: string = c.asks.find((a) => a.to === topicKey)?.text ?? '';
    putQuote({ key: row.key, topic_key: topicKey, ...(row.seq ? { seq: row.seq } : {}), collab: c.key, who: '这次协作', text: asked });
  };

  // 选中回答里的一段：在话题页与大厅/负责人房间均浮出轻工具条（只认单条消息之内的选区）
  const onMouseUp = (feedRoot?: Element | null): void => {
    if (!room && mode !== 'topic') return;
    window.setTimeout(() => {
      const parsed: SelectionPopoverState | null = resolveFeedSelection(
        window.getSelection(),
        feedRoot ?? null,
        { width: window.innerWidth, height: window.innerHeight },
      );
      if (!parsed) {
        setSel(null);
        return;
      }
      if (room && parsed.roomKey) {
        const hit: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === parsed.roomKey);
        if (!hit) {
          setSel(null);
          return;
        }
      }
      setSel(parsed);
    }, 0);
  };

  /** 划词点击「追问这段」：大厅走结构化引用；普通话题页优先带结构化引用芯片，不可点名时以引用块填入输入框 */
  const askSelection = (target: SelectionPopoverState, fallbackWho = '原回答'): void => {
    if (room && target.roomKey) {
      const rt: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === target.roomKey);
      if (rt) {
        quoteOf(rt, target.text);
        return;
      }
    }
    if (canPick) {
      putQuote({
        key: target.seq ? `${topicKey}:${target.seq}` : topicKey,
        topic_key: target.topicKey || topicKey,
        ...(target.seq ? { seq: target.seq } : {}),
        who: fallbackWho,
        text: quoteText(target.text),
      });
      return;
    }
    const quoted: string = target.text
      .split('\n')
      .map((line: string) => `> ${line}`)
      .join('\n');
    const merged: string = appendToDraftMarkdown(getDraft(topicKey), `${quoted}\n\n`);
    if (input.current) input.current.setValue(merged);
    else setDraft(topicKey, merged);
    setSel(null);
    focusInput();
  };

  const activityTargetLabel: string = isActivity && effectiveActivityTarget
    ? infoOf(effectiveActivityTarget).label
    : '';
  const isMentionOpen = useCallback((): boolean => Boolean(mentionStore.getState().trigger), [mentionStore]);
  return { route, onText, putQuote, quoteOf, sel, setSel, focusComposer, replyCollab, onMouseUp, askSelection, canQueue: isDirectHere(sayPlan) && !isActivity, isMentionOpen, activityTargetLabel };
}
