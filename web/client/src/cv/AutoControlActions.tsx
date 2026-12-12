/** 已自动推进问题卡的反悔控制按钮（「停下来」「改选」）：
 *  话题页结算卡与设置「托管与等待」近期自动推进账本共用同一 answer 操作通道与共享锁状态。 */
import React, { useState } from 'react';
import { toast } from 'sonner';
import type { AutoControl } from '@shared/api.interface';
import { Button } from '@/components/ui/button';
import { newOpId } from '@client/src/hooks/use-workbench';
import { useOutboxOp } from './sendOp';
import { AWAITING_CONFIRM_WORD, opWords, plainReceipt } from './opWords';
import { autoControlPayload } from './autonomy';

export const AutoControlActions: React.FC<{
  token: string;
  topicKey: string;
  control?: AutoControl;
  compact?: boolean;
}> = ({ token, topicKey, control, compact = false }) => {
  const op = useOutboxOp(`auto-ctl:${token}`);
  const [lastAct, setLastAct] = useState<'stop' | 'override' | null>(null);
  const canStop: boolean = Boolean(control?.can_stop);
  const canOverride: boolean = Boolean(control?.can_override);

  if (!canStop && !canOverride) return null;

  const fire = async (action: 'stop' | 'override'): Promise<void> => {
    if (op.busy) return;
    setLastAct(action);
    const r = await op.run(
      {
        op_id: newOpId(),
        kind: 'answer',
        topic_key: topicKey,
        payload: autoControlPayload(token, action),
      },
      true,
    );
    if (r.phase === 'done') {
      toast.success(
        plainReceipt(r.message) || (action === 'stop' ? '已停下来' : '已重开问题卡，请重新选'),
      );
    } else if (r.phase === 'timeout') {
      toast.message(AWAITING_CONFIRM_WORD);
    } else if (r.phase === 'unsent') {
      toast.error(opWords('unsent', r.message));
    }
  };

  return (
    <div
      className={`aut-ctl-wrap${compact ? ' is-compact' : ''}`}
      data-testid="auto-control-actions"
    >
      <div className="aut-ctl-btns">
        {canStop ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="aut-ctl-btn is-stop"
            data-testid="auto-control-stop"
            disabled={op.busy}
            onClick={() => void fire('stop')}
          >
            {op.busy && lastAct === 'stop' ? '正在停止…' : '停下来'}
          </Button>
        ) : null}
        {canOverride ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="aut-ctl-btn is-override"
            data-testid="auto-control-override"
            disabled={op.busy}
            onClick={() => void fire('override')}
          >
            {op.busy && lastAct === 'override' ? '正在改选…' : '改选'}
          </Button>
        ) : null}
      </div>
      {op.phase === 'failed' || op.phase === 'unsent' ? (
        <div className="aut-ctl-msg is-err" role="alert">{op.line}</div>
      ) : op.phase === 'timeout' ? (
        <div className="aut-ctl-msg" role="status" title={op.title}>{op.line}</div>
      ) : null}
    </div>
  );
};
