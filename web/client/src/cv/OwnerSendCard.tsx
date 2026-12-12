/** 代发草稿网页确认与改稿组件：覆盖 5 种状态与 4 个发件箱动作，自动探测 owner_send_act 并在旧版 Bridge 降级只读。 */
import React, { useEffect, useId, useMemo, useReducer, useState, useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Loader2,
  MessageSquare,
  Send,
} from 'lucide-react';
import {
  OWNER_SEND_TEXT_MAX,
  type OwnerSendActPayload,
  type OwnerSendCandidate,
  type OwnerSendDraft,
  type SnapshotTopic,
} from '@shared/api.interface';
import { newOpId, useSettings, useWebOps } from '@client/src/hooks/use-workbench';
import { shortWhen } from './format';
import { opWords } from './opWords';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { useOutboxOp, type OpResult, type OutboxOp } from './sendOp';
import { topicPath } from './topicsList';
import { useTick } from './ui';
import {
  buildDropPayload,
  buildPickPayload,
  canActOwnerSend,
  collectBoardDrafts,
  createDraftCardUiState,
  draftCardUiReducer,
  draftInitialText,
  draftSnapshotKey,
  draftStateMeta,
  formatCandidate,
  normalizeDraftState,
  resolveDraftViewModel,
  topicBannerSummary,
  validateDraftAsk,
  validateDraftSend,
  type BoardDraftEntry,
  type DraftCardViewModel,
  type FormattedCandidate,
  type NormalizedOwnerSendState,
} from './ownerSend';
import './owner-send.css';

/* 刚办完的草稿动作在下一批快照到达前于本页内短时覆盖：drop 立即隐去，send 立即切入 sending 锁定态；
 * 键包含草稿 digest、state 和 updated_at，一旦服务端推回新态自动让位。 */
type LocalDraftOverlay = 'dropped' | 'sending';

let localDraftOverlays: ReadonlyMap<string, LocalDraftOverlay> = new Map<string, LocalDraftOverlay>();
const overlayListeners = new Set<() => void>();

function putDraftOverlay(snapKey: string, next: LocalDraftOverlay): void {
  const m = new Map<string, LocalDraftOverlay>(localDraftOverlays);
  m.set(snapKey, next);
  localDraftOverlays = m;
  overlayListeners.forEach((cb: () => void) => cb());
}

function useDraftOverlays(): ReadonlyMap<string, LocalDraftOverlay> {
  return useSyncExternalStore(
    (cb: () => void) => {
      overlayListeners.add(cb);
      return () => overlayListeners.delete(cb);
    },
    () => localDraftOverlays,
  );
}

export interface OwnerSendCardViewProps {
  topic: SnapshotTopic;
  draft: OwnerSendDraft;
  canAct: boolean;
  feishuUrl: string;
  now: number;
  variant: 'board' | 'topic';
  defaultExpanded?: boolean;
  localOverlay?: LocalDraftOverlay;
  op: Pick<OutboxOp, 'phase' | 'line' | 'title' | 'busy'>;
  onSubmitAction: (payload: OwnerSendActPayload) => Promise<OpResult>;
}

/** 单条代发草稿交互视图（纯 props 驱动，便于看板、话题页复用与直接渲染单测） */
export const OwnerSendCardView: React.FC<OwnerSendCardViewProps> = ({
  topic,
  draft,
  canAct,
  feishuUrl,
  now,
  variant,
  defaultExpanded = false,
  localOverlay,
  op,
  onSubmitAction,
}) => {
  const fieldId: string = useId();
  const [ui, dispatch] = useReducer(
    draftCardUiReducer,
    { draft, defaultExpanded },
    (init) => createDraftCardUiState(init.draft, init.defaultExpanded),
  );

  const serverText: string = draftInitialText(draft);
  const serverDigest: string = draft.digest ?? '';
  useEffect(() => {
    dispatch({ type: 'sync_server', digest: serverDigest, text: serverText });
  }, [serverDigest, serverText]);

  const vm: DraftCardViewModel = useMemo(
    () =>
      resolveDraftViewModel({
        draft,
        ui,
        canAct,
        busy: op.busy,
        localSending: localOverlay === 'sending',
      }),
    [draft, ui, canAct, op.busy, localOverlay],
  );
  const { state: effectiveState, meta, who, editable, placeholders: blanks, trimmedLen, emptyBody, tooLong } = vm;
  const cardLink: string = draft.link || feishuUrl;
  const whenText: string = shortWhen(draft.updated_at ?? draft.created_at, now);

  const previewLine: string =
    effectiveState === 'unsent' || effectiveState === 'uncertain'
      ? (draft.reason || meta.summary)
      : (draft.preview || serverText.replace(/\s+/gu, ' ').trim() || meta.summary);

  const handleSend = async (): Promise<void> => {
    const check = validateDraftSend({ ...draft, state: effectiveState }, ui.text, ui.dirty);
    if (!check.ok) {
      if ('message' in check) dispatch({ type: 'set_error', message: check.message });
      return;
    }
    dispatch({ type: 'set_error', message: '' });
    if ('payload' in check) await onSubmitAction(check.payload);
  };

  const handleDropConfirm = async (): Promise<void> => {
    dispatch({ type: 'cancel_drop_confirm' });
    await onSubmitAction(buildDropPayload(draft.id));
  };

  const handlePick = async (index: number): Promise<void> => {
    const payload = buildPickPayload(draft.id, index);
    if (!payload) return;
    dispatch({ type: 'set_error', message: '' });
    await onSubmitAction(payload);
  };

  const handleAskSubmit = async (): Promise<void> => {
    const check = validateDraftAsk(draft.id, ui.askWords);
    if (!check.ok) {
      if ('message' in check) dispatch({ type: 'set_error', message: check.message });
      return;
    }
    dispatch({ type: 'set_error', message: '' });
    if ('payload' in check) {
      const res: OpResult = await onSubmitAction(check.payload);
      if (res.phase === 'done') dispatch({ type: 'ask_sent' });
    }
  };

  const statusBad: boolean = Boolean(ui.localError) || op.phase === 'failed' || op.phase === 'unsent';
  const statusOk: boolean = !ui.localError && op.phase === 'done';
  const statusText: string = ui.localError || op.line;
  const candidates: OwnerSendCandidate[] = Array.isArray(draft.candidates) ? draft.candidates : [];

  return (
    <article
      className={`os-card is-${effectiveState} is-${variant}`}
      data-testid="owner-send-card"
      data-draft-id={draft.id}
      data-draft-state={effectiveState}
    >
      <div className="os-summary">
        <button
          type="button"
          className="os-summary-btn"
          aria-expanded={ui.expanded}
          data-testid="owner-send-summary-toggle"
          onClick={() => dispatch({ type: 'toggle_expand' })}
        >
          <span className="os-summary-top">
            <span className={`os-state tone-${meta.tone} short`} data-testid="owner-send-state-badge">
              {effectiveState === 'sending' ? <Loader2 className="os-spin" aria-hidden="true" /> : null}
              {meta.label}
            </span>
            <span className="os-to">
              <span className="os-to-lbl short">发给</span>
              <span className="os-to-name">{who.name}</span>
              {who.kindLabel ? <span className="os-kind short">{who.kindLabel}</span> : null}
              {who.meta ? <span className="os-to-meta">{who.meta}</span> : null}
            </span>
            {whenText ? <span className="os-time short">{whenText}</span> : null}
          </span>
          {!ui.expanded ? (
            <p className={`os-preview${effectiveState === 'unsent' || effectiveState === 'uncertain' ? ' is-alert' : ''}`}>
              {previewLine}
            </p>
          ) : null}
        </button>

        <div className="os-summary-side">
          {variant === 'board' ? (
            <Link
              to={topicPath(topic)}
              className="os-topic-link"
              title={topic.title}
              data-testid="owner-send-topic-link"
            >
              {topic.kind === 'topic' ? (
                topic.number ? <TopicBadge number={topic.number} /> : null
              ) : (
                <RoleAvatar name={topic.kind === 'butler' ? 'butler' : undefined} size={20} />
              )}
              <span className="os-topic-title">{topic.title}</span>
            </Link>
          ) : null}
          <button
            type="button"
            className="os-toggle-btn short"
            aria-expanded={ui.expanded}
            data-testid="owner-send-expand-btn"
            onClick={() => dispatch({ type: 'toggle_expand' })}
          >
            <span>{ui.expanded ? '收起' : meta.actionable && canAct ? '展开处理' : '查看详情'}</span>
            {ui.expanded ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
          </button>
        </div>
      </div>

      {ui.expanded ? (
        <div className="os-detail" data-testid="owner-send-detail">
          <div className="os-meta-rows">
            <div className="os-meta-row">
              <span className="os-meta-k short">收件人</span>
              <span className="os-meta-v">
                {who.name}
                {who.kindLabel ? `（${who.kindLabel}）` : ''}
                {who.meta ? ` · ${who.meta}` : ''}
              </span>
            </div>
            {draft.why ? (
              <div className="os-meta-row" data-testid="owner-send-why">
                <span className="os-meta-k short">原因</span>
                <span className="os-meta-v">{draft.why}</span>
              </div>
            ) : null}
          </div>

          {effectiveState === 'unsent' ? (
            <div className="os-alert is-danger" role="alert" data-testid="owner-send-unsent-reason">
              <AlertTriangle aria-hidden="true" />
              <div className="os-alert-body">
                <span>上次没发出：{draft.reason || '发送受阻，核对后可重新发送'}</span>
                {draft.reason && draft.reason.includes('登录') ? (
                  <span>若网页登录已过期，可在飞书机器人菜单「代答」里重新扫码登录。</span>
                ) : null}
              </div>
            </div>
          ) : null}

          {effectiveState === 'uncertain' ? (
            <div className="os-alert is-danger" role="alert" data-testid="owner-send-uncertain-alert">
              <AlertTriangle aria-hidden="true" />
              <div className="os-alert-body">
                <span>
                  发送结果待核对：{draft.reason || '发送工具没有返回明确结果'}。消息可能已发出，不会自动重发，请到飞书会话核对。
                </span>
              </div>
            </div>
          ) : null}

          {effectiveState === 'sending' ? (
            <div className="os-alert is-info" role="status" data-testid="owner-send-sending-banner">
              <Loader2 className="os-spin" aria-hidden="true" />
              <div className="os-alert-body">
                <span>正在以你的身份发送中，请勿重复操作；发送结果会同步回到话题。</span>
              </div>
            </div>
          ) : null}

          {effectiveState === 'choose' ? (
            <>
              <div className="os-picks" data-testid="owner-send-candidates">
                <p className="os-picks-title">
                  按“{draft.to || '收件人'}”找到多位候选人，{canAct ? '点选要发给的那位：' : '请到飞书原卡选择收件人：'}
                </p>
                {candidates.length > 0 ? (
                  <div className="os-pick-list">
                    {candidates.map((c: OwnerSendCandidate) => {
                      const fc: FormattedCandidate = formatCandidate(c);
                      return vm.showPickButtons ? (
                        <button
                          key={fc.index}
                          type="button"
                          className="os-pick-item"
                          disabled={op.busy}
                          data-testid={`owner-send-pick-${fc.index}`}
                          onClick={() => void handlePick(fc.index)}
                        >
                          <span className="os-pick-main">
                            <span className="os-pick-name">{fc.name}</span>
                            {fc.meta ? <span className="os-pick-meta">{fc.meta}</span> : null}
                          </span>
                          <span className="os-pick-go short">选择</span>
                        </button>
                      ) : (
                        <div key={fc.index} className="os-pick-item is-readonly">
                          <span className="os-pick-main">
                            <span className="os-pick-name">{fc.name}</span>
                            {fc.meta ? <span className="os-pick-meta">{fc.meta}</span> : null}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="os-ro-note">候选列表为空，请刷新或去飞书原卡查看。</p>
                )}
              </div>
              {serverText ? <pre className="os-readonly-body">{serverText}</pre> : null}
            </>
          ) : effectiveState === 'drafted' || effectiveState === 'unsent' ? (
            <>
              {editable ? (
                <div className="os-editor-wrap">
                  <div className="os-editor-head">
                    <label htmlFor={`${fieldId}-body`}>发送正文（可直接改稿，发出的就是框里的内容）</label>
                    <span className="os-editor-tools">
                      {ui.dirty ? (
                        <>
                          <span className="os-edited-mark short">已修改</span>
                          <button
                            type="button"
                            className="os-link-inline short"
                            disabled={op.busy}
                            onClick={() => dispatch({ type: 'reset_text' })}
                          >
                            还原原文
                          </button>
                        </>
                      ) : null}
                    </span>
                  </div>
                  {ui.serverUpdated ? (
                    <div className="os-sync-note" role="status">
                      <span>草稿原文刚有更新，已保留你当前的修改。</span>
                      <button
                        type="button"
                        className="os-link-inline short"
                        onClick={() => dispatch({ type: 'apply_server' })}
                      >
                        同步最新原文
                      </button>
                    </div>
                  ) : null}
                  <textarea
                    id={`${fieldId}-body`}
                    className="os-textarea"
                    rows={4}
                    value={ui.text}
                    disabled={op.busy}
                    aria-invalid={blanks.length > 0 || tooLong || emptyBody}
                    aria-describedby={blanks.length > 0 ? `${fieldId}-ph` : undefined}
                    data-testid="owner-send-textarea"
                    placeholder="填写要以你的身份发送给对方的正文"
                    onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) =>
                      dispatch({ type: 'edit_text', value: e.target.value })
                    }
                  />
                  <div className="os-editor-foot">
                    <span>保留换行原文发送</span>
                    <span
                      className={`os-char-count short${tooLong || emptyBody ? ' is-over' : ''}`}
                      data-testid="owner-send-char-count"
                    >
                      {trimmedLen} / {OWNER_SEND_TEXT_MAX}
                    </span>
                  </div>
                </div>
              ) : (
                <pre className="os-readonly-body" data-testid="owner-send-readonly-body">
                  {serverText || '（正文为空）'}
                </pre>
              )}

              {blanks.length > 0 ? (
                <div
                  id={`${fieldId}-ph`}
                  className="os-alert is-warn"
                  role="alert"
                  data-testid="owner-send-placeholders"
                >
                  <AlertTriangle aria-hidden="true" />
                  <div className="os-alert-body">
                    <span>
                      正文里还有未填的占位符，{editable ? '请先在上方正文框替换后再发送：' : '请先修改后再发送：'}
                    </span>
                    <div className="os-alert-chips">
                      {blanks.map((b: string) => (
                        <code key={b} className="os-ph-chip short">
                          {b}
                        </code>
                      ))}
                    </div>
                  </div>
                </div>
              ) : null}
            </>
          ) : (
            <pre className="os-readonly-body" data-testid="owner-send-readonly-body">
              {serverText || '（正文为空）'}
            </pre>
          )}

          {vm.showDropConfirm ? (
            <div className="os-confirm-bar" role="group" aria-label="确认不发送代发草稿" data-testid="owner-send-drop-bar">
              <span className="os-confirm-q">确定不发这条草稿？作废后不会发给对方。</span>
              <button
                type="button"
                className="os-btn os-btn-danger short"
                disabled={op.busy}
                data-testid="owner-send-drop-confirm"
                onClick={() => void handleDropConfirm()}
              >
                确认不发
              </button>
              <button
                type="button"
                className="os-btn os-btn-ghost short"
                disabled={op.busy}
                data-testid="owner-send-drop-cancel"
                onClick={() => dispatch({ type: 'cancel_drop_confirm' })}
              >
                取消
              </button>
            </div>
          ) : null}

          {vm.showAskBox ? (
            <div className="os-ask-box" data-testid="owner-send-ask-box">
              <input
                type="text"
                className="os-ask-input"
                value={ui.askWords}
                disabled={op.busy}
                placeholder="问来源话题一句，草稿保持原样不会发出…"
                aria-label="先问一句内容"
                data-testid="owner-send-ask-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                  dispatch({ type: 'edit_ask', value: e.target.value })
                }
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                    e.preventDefault();
                    void handleAskSubmit();
                  } else if (e.key === 'Escape') {
                    dispatch({ type: 'close_ask' });
                  }
                }}
              />
              <div className="os-ask-acts">
                <button
                  type="button"
                  className="os-btn os-btn-pri short"
                  disabled={op.busy || !ui.askWords.trim()}
                  data-testid="owner-send-ask-submit"
                  onClick={() => void handleAskSubmit()}
                >
                  发给话题
                </button>
                <button
                  type="button"
                  className="os-btn os-btn-ghost short"
                  disabled={op.busy}
                  data-testid="owner-send-ask-cancel"
                  onClick={() => dispatch({ type: 'close_ask' })}
                >
                  取消
                </button>
              </div>
            </div>
          ) : null}

          <div className="os-acts" data-testid="owner-send-actions">
            {vm.showSendBtn ? (
              <button
                type="button"
                className="os-btn os-btn-pri short"
                disabled={vm.sendDisabled}
                title={vm.sendDisabledHint || undefined}
                data-testid="owner-send-submit-btn"
                onClick={() => void handleSend()}
              >
                <Send aria-hidden="true" />
                <span>{vm.sendLabel}</span>
              </button>
            ) : null}
            {vm.showDropBtn ? (
              <button
                type="button"
                className="os-btn short"
                disabled={op.busy}
                data-testid="owner-send-drop-btn"
                onClick={() => dispatch({ type: 'open_drop_confirm' })}
              >
                不发送
              </button>
            ) : null}
            {vm.showAskBtn ? (
              <button
                type="button"
                className="os-btn os-btn-ghost short"
                disabled={op.busy}
                data-testid="owner-send-ask-btn"
                onClick={() => dispatch({ type: 'open_ask' })}
              >
                <MessageSquare aria-hidden="true" />
                <span>先问一句</span>
              </button>
            ) : null}
            {vm.showSendingLocked ? (
              <button
                type="button"
                className="os-btn short"
                disabled
                data-testid="owner-send-sending-btn"
              >
                <Loader2 className="os-spin" aria-hidden="true" />
                <span>发送中…</span>
              </button>
            ) : null}
            {vm.showUncertainNote ? (
              <span className="os-ro-note" data-testid="owner-send-uncertain-note">
                不提供重发按钮，避免重复发送给对方。
              </span>
            ) : null}
            {vm.showReadonlyNote ? (
              <span className="os-ro-note" data-testid="owner-send-readonly-note">
                {vm.readonlyReason}
              </span>
            ) : null}

            {cardLink ? (
              <a
                className="os-link short"
                href={cardLink}
                target="_blank"
                rel="noopener noreferrer"
                data-testid="owner-send-feishu-link"
              >
                <span>{vm.feishuLinkLabel}</span>
                <ExternalLink aria-hidden="true" />
              </a>
            ) : null}
          </div>

          {statusText ? (
            <div
              className={`os-status-line${statusBad ? ' is-bad' : statusOk ? ' is-ok' : ''}`}
              role={statusBad ? 'alert' : 'status'}
              title={op.title || undefined}
              data-testid="owner-send-status-line"
            >
              {statusText}
            </div>
          ) : null}
        </div>
      ) : null}
    </article>
  );
};

/** 接入发件箱与设置探测的完整单条代发草稿卡 */
export const OwnerSendCard: React.FC<{
  topic: SnapshotTopic;
  draft: OwnerSendDraft;
  variant: 'board' | 'topic';
  defaultExpanded?: boolean;
}> = ({ topic, draft, variant, defaultExpanded = false }) => {
  const ops = useWebOps();
  const feishuUrl: string = useSettings().data?.data?.feishu ?? '';
  const now: number = useTick(30000);
  const overlays = useDraftOverlays();
  const snapKey: string = draftSnapshotKey(topic.key, draft);
  const overlay: LocalDraftOverlay | undefined = overlays.get(snapKey);
  const canAct: boolean = canActOwnerSend(ops, topic);
  const op = useOutboxOp(`owner_send:${topic.key}:${draft.id}`);

  if (overlay === 'dropped') return null;

  const submitAction = async (payload: OwnerSendActPayload): Promise<OpResult> => {
    const res: OpResult = await op.run(
      {
        op_id: newOpId(),
        kind: 'owner_send_act',
        topic_key: topic.key,
        payload: { ...payload },
      },
      true,
    );
    if (res.phase === 'done') {
      if (payload.action === 'drop') {
        putDraftOverlay(snapKey, 'dropped');
        toast.success(opWords('done', res.message));
      } else if (payload.action === 'send') {
        putDraftOverlay(snapKey, 'sending');
        toast.success(opWords('done', res.message));
      }
    }
    return res;
  };

  return (
    <OwnerSendCardView
      topic={topic}
      draft={draft}
      canAct={canAct}
      feishuUrl={feishuUrl}
      now={now}
      variant={variant}
      defaultExpanded={defaultExpanded}
      localOverlay={overlay}
      op={op}
      onSubmitAction={submitAction}
    />
  );
};

/** 看板待处理区的代发草稿分节：桌面与手机复用，直接可展开确认、改稿与处理 */
export const OwnerSendBoardPanel: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const overlays = useDraftOverlays();
  const droppedKeys: Set<string> = useMemo(() => {
    const out = new Set<string>();
    overlays.forEach((v: LocalDraftOverlay, k: string) => {
      if (v === 'dropped') out.add(k);
    });
    return out;
  }, [overlays]);

  const { items, total } = useMemo(
    () => collectBoardDrafts(topics, droppedKeys),
    [topics, droppedKeys],
  );
  if (!total) return null;

  return (
    <section className="os-board" aria-label="代发草稿" data-testid="board-owner-send-section">
      <h2 className="nb-sh">
        代发草稿<em data-testid="board-owner-send-cnt">{total}</em>
      </h2>
      <div className="os-board-list">
        {items.map((entry: BoardDraftEntry, idx: number) => (
          <OwnerSendCard
            key={`${entry.topic.key}:${entry.draft.id}`}
            topic={entry.topic}
            draft={entry.draft}
            variant="board"
            defaultExpanded={idx === 0 && draftStateMeta(entry.state).actionable}
          />
        ))}
      </div>
    </section>
  );
};

/** 话题页顶部代发草稿轻提示带：有待处理代发草稿时露单行轻条，点开原地展开确认与改稿，无则零占位 */
export const OwnerSendTopicBanner: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const ops = useWebOps();
  const overlays = useDraftOverlays();
  const [open, setOpen] = useState<boolean>(false);
  const topicKey: string = topic?.key ?? '';
  useEffect(() => {
    setOpen(false);
  }, [topicKey]);

  const visibleDrafts: OwnerSendDraft[] = useMemo(() => {
    if (!topic?.owner_send?.length) return [];
    return topic.owner_send.filter(
      (d: OwnerSendDraft) => overlays.get(draftSnapshotKey(topic.key, d)) !== 'dropped',
    );
  }, [topic, overlays]);

  if (!topic || !visibleDrafts.length) return null;

  const canAct: boolean = canActOwnerSend(ops, topic);
  const states: NormalizedOwnerSendState[] = visibleDrafts.map((d: OwnerSendDraft) =>
    overlays.get(draftSnapshotKey(topic.key, d)) === 'sending' ? 'sending' : normalizeDraftState(d),
  );
  const headTone: 'waiting' | 'stopped' | 'running' = states.some((s) => s === 'unsent' || s === 'uncertain')
    ? 'stopped'
    : states.some((s) => s === 'drafted' || s === 'choose')
      ? 'waiting'
      : 'running';
  const summary: string = topicBannerSummary(visibleDrafts);

  return (
    <section
      className="os-topic-bar"
      aria-label="代发草稿"
      data-testid="topic-owner-send-banner"
    >
      <button
        type="button"
        className={`os-topic-head is-${headTone}`}
        aria-expanded={open}
        data-testid="topic-owner-send-toggle"
        onClick={() => setOpen((cur: boolean) => !cur)}
      >
        <Send className="os-topic-head-ico" aria-hidden="true" />
        <span className="os-topic-head-title short">代发草稿</span>
        <span className="os-topic-head-sum">{summary}</span>
        <span className="os-topic-head-act short">
          <span>{open ? '收起' : canAct ? '展开处理' : '查看'}</span>
          {open ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
        </span>
      </button>
      {open ? (
        <div className="os-topic-body" data-testid="topic-owner-send-panel">
          <div className="os-topic-body-inner">
            {visibleDrafts.map((d: OwnerSendDraft, idx: number) => (
              <OwnerSendCard
                key={d.id}
                topic={topic}
                draft={d}
                variant="topic"
                defaultExpanded={visibleDrafts.length === 1 || idx === 0}
              />
            ))}
          </div>
        </div>
      ) : null}
    </section>
  );
};
