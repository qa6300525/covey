import React, { useState, useSyncExternalStore } from 'react';
import { ArrowRightLeft, ChevronDown, RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
import type { FailureButton, ModelCatalogHarness, SnapshotTopic, TurnFailure } from '@shared/api.interface';
import { newOpId, useSettings, useSnapshot, useWebOps } from '@client/src/hooks/use-workbench';
import { canDo } from './webOps';
import { boardOn } from './lib';
import { formatBackupTargetLabel } from './workerFailover';
import { usePaneNavigate } from './PaneContext';
import { useTick } from './ui';
import { autoRetryWords, foldButtons, recoverPayload, recoverPlan, resolveRecoverAction, type RecoverButton, type RecoverPlan } from './recover';
import { isOverlayPhase, type PendingOp } from '@client/src/data/pendingOps';
import { useOutboxOp, useTopicOverlayOps, type OpResult } from './sendOp';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { openSwitch } from './switchOpen';
import { Sheet } from './m/Sheet';
import { holdStill } from './flip';
import './recover.css';
import './worker-failover.css';
import './m/board-settings.css';

/* 点过的那一颗的回执记在这一页里（内存，不存本机）：点了检查并继续，新的一轮一开，停住的那一轮就不再给按钮，回执还留在它下面 */
interface Said {
  line: string;
  bad: boolean;
  at: number;
}
let said: ReadonlyMap<string, Said> = new Map<string, Said>();
const saidListeners = new Set<() => void>();
const SAID_MS = 10 * 60 * 1000;
const saidKey = (topicKey: string, jobId: string | null | undefined): string => `${topicKey}:${jobId ?? ''}`;
function putSaid(topicKey: string, jobId: string | null | undefined, v: Said): void {
  said = new Map<string, Said>([...said, [saidKey(topicKey, jobId), v]]);
  saidListeners.forEach((l: () => void) => l());
}
/** 这一轮最近一次在网页上点的按钮的回执（10 分钟内），没有是 null；回执到了会重画 */
export function useRecentSaid(topicKey: string, jobId: string | null | undefined): Said | null {
  const all: ReadonlyMap<string, Said> = useSyncExternalStore(
    (cb: () => void) => {
      saidListeners.add(cb);
      return () => saidListeners.delete(cb);
    },
    () => said,
  );
  const v: Said | undefined = all.get(saidKey(topicKey, jobId));
  return v && Date.now() - v.at < SAID_MS ? v : null;
}

/** 只有飞书能做的动作：有机器人链接就给链接，没有就说去哪点 */
function feishuHint(feishu: string, key: FailureButton): void {
  if (key === 'switch_model') {
    if (feishu) {
      toast.message('更换模型需在飞书话题里操作', { action: { label: '去飞书', onClick: () => window.open(feishu, '_blank', 'noopener,noreferrer') } });
    } else {
      toast.message('更换模型需在飞书话题里点击「换配置」');
    }
    return;
  }
  if (feishu) {
    toast.message('这一步需要到飞书里操作', { action: { label: '去飞书', onClick: () => window.open(feishu, '_blank', 'noopener,noreferrer') } });
  } else {
    toast.message('这一步需要到飞书里操作');
  }
}

/**
 * 没成功的一轮的按钮：看板的停住卡、话题页顶上的结论带、对话里那一轮下面共用。
 * - recover：发 recover 操作，和飞书任务卡上点同名按钮是同一个调用；点了以后按钮收起，原地写 Covey 的回执；
 * - switch：展开同页的换配置面板；settings：直接跳到网页设置「模型」页（管家模型）；feishu：提示回飞书；
 * - 排着自动重试：写倒计时，只给“现在重试”“停止自动重试”，不做主按钮。
 * topicKey 是这一轮所在的话题（管家、负责人也行）；jobId 是这一轮的任务号，没有（旧数据）时点了走 noJob（看板：进话题）。
 * fold（手机看板的停住卡）：一行只露主按钮（检查并继续；排着自动重试时是现在重试），其余按钮和 extra 收进「更多」，
 * 从底部弹层里一行一个点；一张卡不再横着排满七八个按钮。
 */
export const RecoverActions: React.FC<{
  failure: TurnFailure;
  topicKey: string;
  jobId: string | null | undefined;
  /** 旧数据（没有 how）时换个模型能不能走同页换配置面板：普通话题能，管家、负责人不能 */
  canSwitch?: boolean;
  /** 是否属于管家：管家停住时点「换个模型」直接跳到网页设置「模型」页（兼容旧数据 how='feishu'） */
  isButler?: boolean;
  /** 跟在按钮后面的（话题页的“先放着”、看板的“不管了”） */
  extra?: React.ReactNode;
  /** 没有任务号时点 recover 按钮做什么；不给就不画这几颗 */
  noJob?: () => void;
  /** 这一页没有换配置面板时「换个模型」怎么办（看板：进话题页并展开它）；不给就兜底提示 */
  onSwitch?: () => void;
  /** 只露主按钮，其余收进「更多」（手机看板） */
  fold?: boolean;
  className?: string;
}> = ({ failure, topicKey, jobId, canSwitch, isButler, extra, noJob, onSwitch, fold, className }) => {
  // 停住的一轮、右栏总览、看板卡各有一组按钮：点一处，处处锁住（同一个话题同一时刻只有一条恢复操作在等）
  const op = useOutboxOp(`recover:${topicKey}`);
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  const activeRecover: PendingOp | undefined = topicOps.find(
    (x: PendingOp) => x.kind === 'recover' && isOverlayPhase(x.phase),
  );
  const nav = usePaneNavigate();
  const { data: snap } = useSnapshot();
  const { data: settingsRes } = useSettings();
  const feishu: string = settingsRes?.data?.feishu ?? '';
  const cfgPage = settingsRes?.data?.config;
  const modelCatalog: readonly ModelCatalogHarness[] = cfgPage && !('error' in cfgPage) && Array.isArray(cfgPage.model_catalog)
    ? cfgPage.model_catalog
    : [];
  const now: number = useTick(15000);
  const butlerTopic: boolean = isButler ?? (snap?.topics.find((t: SnapshotTopic) => t.key === topicKey)?.kind === 'butler');
  const plan: RecoverPlan = recoverPlan(failure, { canSwitch: canSwitch ?? true, isButler: butlerTopic });
  const [pressed, setPressed] = useState<FailureButton | null>(null);
  const [more, setMore] = useState<boolean>(false);
  // 办好了或乐观恢复在途就收起按钮（新的一轮会接着出来）；停止自动重试例外：推回来的这一轮不再排着自动重试时，照新的 failure 再给按钮（检查并继续）
  const done: boolean = (op.phase === 'done' || !!activeRecover) && (pressed !== 'stop_auto_retry' || !!plan.auto);
  const line: string = op.line || (
    activeRecover?.phase === 'awaiting_confirm'
      ? AWAITING_CONFIRM_WORD
      : activeRecover?.phase === 'sending'
        ? opWords('sending')
        : activeRecover?.phase === 'waiting'
          ? opWords('waiting')
          : activeRecover?.phase === 'done'
            ? opWords('done', activeRecover.message)
            : ''
  );
  const lineTitle: string = op.title || (activeRecover?.phase === 'awaiting_confirm' ? opWords('timeout') : '');
  const lineBad: boolean = op.phase === 'failed' || op.phase === 'unsent';
  const press = (b: RecoverButton): void => {
    const act = resolveRecoverAction(b, { jobId, hasOnSwitch: Boolean(onSwitch) });
    if (act.kind === 'settings') {
      nav(act.to);
      return;
    }
    if (act.kind === 'switch') {
      if (!openSwitch(topicKey)) {
        if (act.fallback === 'on_switch') onSwitch?.();
        else feishuHint(feishu, b.key);
      }
      return;
    }
    if (act.kind === 'feishu') {
      feishuHint(feishu, b.key);
      return;
    }
    if (act.kind === 'no_job') {
      noJob?.();
      return;
    }
    setPressed(b.key);
    // 新的一轮一开，这几颗按钮就收起了（组件卸下）：回执照样等到，记下来写在那一轮下面
    void op.run({ op_id: newOpId(), kind: 'recover', topic_key: topicKey, payload: { ...act.payload } }, true).then((r: OpResult) => {
      const words: string = opWords(r.phase, r.message);
      putSaid(topicKey, jobId, { line: words, bad: r.phase === 'failed' || r.phase === 'unsent', at: Date.now() });
      if (r.phase === 'failed' || r.phase === 'unsent') toast.error(words);
    });
  };
  const shown: RecoverButton[] = plan.buttons.filter((b: RecoverButton) => b.how !== 'recover' || !!recoverPayload(jobId, b.key) || !!noJob);
  const autoLine: string = plan.auto ? autoRetryWords(plan.auto, now, failure.title) : '';
  const backupTarget: string = plan.backup ? formatBackupTargetLabel(plan.backup, modelCatalog) : '';
  const backupShown: boolean = !done && Boolean(backupTarget) && shown.some((b: RecoverButton) => b.key === 'backup');
  const icon = (b: RecoverButton): React.ReactNode => (
    b.primary && b.key === 'backup'
      ? <ArrowRightLeft size={13} aria-hidden="true" />
      : b.primary && (b.key === 'continue' || b.key === 'retry')
        ? <RotateCcw />
        : null
  );
  if (fold) {
    const { main, rest } = foldButtons(shown);
    return (
      <div className={`rc-acts rc-fold${className ? ` ${className}` : ''}`}>
        {autoLine ? <span className="rc-auto" role="status">{autoLine}</span> : null}
        {done ? null : (
          <span className="rc-btns">
            {main ? (
              <button
                type="button"
                className={`btn${main.primary ? ' pri' : ''} rc-main`}
                data-action={main.key}
                data-testid={main.key === 'backup' ? 'recover-backup-btn' : undefined}
                disabled={op.busy}
                onClick={() => press(main)}
              >
                {icon(main)}
                {main.label}
              </button>
            ) : null}
            {rest.length || extra ? (
              <button type="button" className="btn rc-more" aria-haspopup="dialog" disabled={op.busy} onClick={() => setMore(true)}>更多<ChevronDown aria-hidden="true" /></button>
            ) : null}
          </span>
        )}
        {backupShown ? (
          <span className="rc-backup-note" data-testid="recover-backup-note">
            将切到备用模型 {backupTarget}{/[）)]$/u.test(backupTarget) ? '' : ' '}并携带交接摘要接着做
          </span>
        ) : null}
        {line ? (
          <span className={`rc-said${lineBad ? ' bad' : ''}`} role={lineBad ? 'alert' : 'status'} title={lineTitle || undefined}>
            {line}
          </span>
        ) : null}
        <Sheet open={more && !done} onClose={() => setMore(false)} title="还能怎么处理">
          <div
            className="rc-sheet"
            onClick={(e: React.MouseEvent<HTMLDivElement>) => {
              if ((e.target as Element).closest('a')) setMore(false);
            }}
          >
            {rest.map((b: RecoverButton) => (
              <button type="button" key={b.key} className="btn rc-srow" data-action={b.key} disabled={op.busy} onClick={() => { setMore(false); press(b); }}>{b.label}</button>
            ))}
            {extra}
          </div>
        </Sheet>
      </div>
    );
  }
  return (
    <div className={`rc-acts${className ? ` ${className}` : ''}`}>
      {autoLine ? <span className="rc-auto" role="status">{autoLine}</span> : null}
      {done ? null : (
        <span className="rc-btns">
          {shown.map((b: RecoverButton) => (
            <button
              type="button"
              key={b.key}
              className={`btn sm${b.primary ? ' pri' : ''}`}
              data-action={b.key}
              data-testid={b.key === 'backup' ? 'recover-backup-btn' : undefined}
              disabled={op.busy}
              onClick={() => press(b)}
            >
              {icon(b)}
              {b.label}
            </button>
          ))}
          {extra}
        </span>
      )}
      {backupShown ? (
        <span className="rc-backup-note" data-testid="recover-backup-note">
          将切到备用模型 {backupTarget}{/[）)]$/u.test(backupTarget) ? '' : ' '}并携带交接摘要接着做
        </span>
      ) : null}
      {line ? (
        <span className={`rc-said${lineBad ? ' bad' : ''}`} role={lineBad ? 'alert' : 'status'} title={lineTitle || undefined}>
          {line}
        </span>
      ) : null}
    </div>
  );
};

/**
 * 「不管了」（T647 P1-C3：以前话题页的“先放着”只记在这台浏览器上，现在和看板卡一样告诉 Covey）：发 dismiss，Covey 把话题从看板拿掉
 * （同飞书看板卡上的不管了），推回来 board 为空，看板、侧栏、话题页的要你处理一起少一件。Covey 推 board 时才有用，调用方按 boardOn 决定画不画。
 * 点了以后按钮收起，原地写 Covey 的回执；没回音照 opWords 说，不当成失败。
 */
export const DismissButton: React.FC<{ topicKey: string; className?: string }> = ({ topicKey, className }) => {
  // 话题页上停住的一轮和右栏总览各有一个：点一处，另一处也收起、写同一句话；刷新恢复也从 pendingOps 接上
  const op = useOutboxOp(`dismiss:${topicKey}`);
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  const activeDismiss: PendingOp | undefined = topicOps.find(
    (x: PendingOp) => x.kind === 'dismiss' && isOverlayPhase(x.phase),
  );
  const failed: boolean = op.phase === 'failed' || op.phase === 'unsent';
  const hideBtn: boolean = op.busy || op.phase === 'done' || op.phase === 'timeout' || !!activeDismiss;
  const line: string = op.line || (
    activeDismiss?.phase === 'awaiting_confirm'
      ? AWAITING_CONFIRM_WORD
      : activeDismiss?.phase === 'sending'
        ? opWords('sending')
        : activeDismiss?.phase === 'waiting'
          ? opWords('waiting')
          : activeDismiss?.phase === 'done'
            ? opWords('done', activeDismiss.message)
            : ''
  );
  const title: string = op.title || (activeDismiss?.phase === 'awaiting_confirm' ? opWords('timeout') : '');
  return (
    <>
      {hideBtn ? null : (
        <button
          type="button"
          className={className ?? 'btn sm txt'}
          onClick={() => {
            holdStill(450);
            void op.run({ op_id: newOpId(), kind: 'dismiss', topic_key: topicKey, payload: {} });
          }}
          title="从待办中移除此条提醒"
        >
          不管了
        </button>
      )}
      {line ? <span className={`rc-said${failed ? ' bad' : ''}`} role={failed ? 'alert' : 'status'} title={title || undefined}>{line}</span> : null}
    </>
  );
};

/** 话题带 board：只有这时「不管了」才画（2026-12-03 起关了飞书 Pin 的 Covey 也带、也拿得掉；更早的不带时拿不掉） */
export function useBoardOn(): boolean {
  const { data } = useSnapshot();
  return boardOn(data?.topics ?? []);
}

/** 看板「终结」按钮（web_ended）：发 kind='end'，停止在跑任务/讨论室、取消自动重试并彻底撤出看板；旧 Covey 不认 end 时回退 DismissButton */
export const EndButton: React.FC<{ topicKey: string; className?: string }> = ({ topicKey, className }) => {
  const ops = useWebOps();
  const op = useOutboxOp(`end:${topicKey}`);
  if (!canDo(ops, 'end')) return <DismissButton topicKey={topicKey} className={className} />;
  const failed: boolean = op.phase === 'failed' || op.phase === 'unsent';
  const hideBtn: boolean = op.busy || op.phase === 'done' || op.phase === 'timeout';
  const line: string = op.line;
  const title: string = op.title;
  return (
    <span className="rc-end">
      {hideBtn ? null : (
        <button
          type="button"
          className={className ?? 'btn sm txt rc-endbtn'}
          data-testid="board-end-btn"
          onClick={() => {
            holdStill(450);
            void op.run({ op_id: newOpId(), kind: 'end', topic_key: topicKey, payload: {} });
          }}
          title="终结此话题（停止任务/重试并从看板移除）"
        >
          终结
        </button>
      )}
      {line ? <span className={`rc-said${failed ? ' bad' : ''}`} role={failed ? 'alert' : 'status'} title={title || undefined}>{line}</span> : null}
    </span>
  );
};
