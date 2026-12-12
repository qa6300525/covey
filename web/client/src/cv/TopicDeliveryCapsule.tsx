import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import type { SnapshotTopic, TurnView } from '@shared/api.interface';
import { useUpgrade, useWebOps } from '@client/src/hooks/use-workbench';
import { Badge } from '@client/src/components/ui/badge';
import { canDo } from './webOps';
import { resolveTopicDelivery, type TopicDeliveryMatch } from './deliveryPipeline';
import './topic-delivery-capsule.css';

export interface TopicDeliveryCapsuleProps {
  topic: SnapshotTopic | undefined;
  turns: readonly TurnView[];
}

/**
 * 话题页底部实时交付胶囊：
 * 匹配当前话题已合入提交或分支在 pipeline 中的实时阶段并跳灯提示，点击直达更新页查看全链路。
 * 普通未合入话题或旧版 Covey 不推 pipeline 时返回 null，零占位、零干扰。
 */
export const TopicDeliveryCapsule: React.FC<TopicDeliveryCapsuleProps> = ({ topic, turns }) => {
  const webOps: readonly string[] | undefined = useWebOps();
  const enabled: boolean = Boolean(topic && canDo(webOps, 'upgrade'));
  const up = useUpgrade(enabled);
  const pipeline = up.data?.data?.pipeline;

  const match: TopicDeliveryMatch | null = useMemo(
    () => resolveTopicDelivery({ topic, turns, pipeline }),
    [topic, turns, pipeline],
  );

  if (!match) return null;

  const isPulse: boolean = match.lamp === 'pulse-brand' || match.lamp === 'pulse-warn';
  const ariaLabel: string = [
    `交付进度：${match.label}`,
    match.detail,
    match.queueText,
    match.commit ? `提交 ${match.commit}` : '',
    '点击前往更新页查看全链路',
  ].filter(Boolean).join('，');

  return (
    <div className="tdc-dock" data-testid="topic-delivery-dock">
      <Link
        to={match.to}
        className={`tdc-bar tone-${match.tone}`}
        data-testid="topic-delivery-capsule"
        data-stage={match.kind}
        data-lamp={match.lamp}
        aria-label={ariaLabel}
      >
        <span className={`tdc-lamp lamp-${match.lamp}${isPulse ? ' is-pulse' : ''}`} aria-hidden="true" />
        <span className="tdc-label">{match.label}</span>
        {match.detail && match.detail !== match.label ? (
          <span className="tdc-detail">{match.detail}</span>
        ) : null}
        {match.queueText ? (
          <Badge tone={match.tone === 'brand' ? 'brand' : 'warn'}>
            {match.queueText}
          </Badge>
        ) : null}
        {match.staleTabs ? (
          <Badge tone="warn">旧页待刷新</Badge>
        ) : null}
        {match.commit ? (
          <span className="tdc-sha short">{match.commit}</span>
        ) : null}
        <span className="tdc-go short">
          <span>全链路</span>
          <ChevronRight aria-hidden="true" />
        </span>
      </Link>
    </div>
  );
};
