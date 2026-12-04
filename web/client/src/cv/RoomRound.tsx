import React from 'react';
import type { SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';
import { AgentTurn, OwnerBubble } from './chatTurn';
import { RelayTurn, RoleAvatar, RouteWho } from './RoomBits';
import { speaker, type RoomTurn, type Speaker } from './room';
import { FailBox, stopWords } from './Timeline';

interface RoomRoundProps {
  owner: TurnView[];
  agent: RoomTurn | null;
  hl: number | null;
  /** 只在名字、头像、T 号变了时才换的快照（room.ts namesSig）：说话的人、去向从它读 */
  names: SnapshotResponse | undefined;
  butlerKey: string | null;
  /** 回答所在的话题（发到私聊的话题结论要它的 T 号和标题） */
  topic: SnapshotTopic | undefined;
  /** 仅在运行中传入实时话题快照，供展示阶段进展且不影响已完成轮次的 memo */
  liveTopic?: SnapshotTopic;
  /** 停住的这一轮还能不能点按钮：是这位最近的一条回答，而且它没在做、没在等你 */
  actionable: boolean;
  onQuote: (t: RoomTurn) => void;
  /** 大厅里负责人的「换个模型」：去它的专项页展开；不给就照 FailBox 的默认 */
  switchTo?: string;
  onSwitch: (to: string) => void;
}

/** 大厅、专项页里的一轮：你说的几句（带去向）和回答；发到私聊的话题结论收成一行 */
const RoomRoundInner: React.FC<RoomRoundProps> = ({ owner, agent, hl, names, butlerKey, topic, liveTopic, actionable, onQuote, switchTo, onSwitch }) => {
  const who: Speaker | null = agent ? speaker(agent, names, butlerKey) : null;
  if (agent && who?.kind === 'topic') {
    return <RelayTurn t={agent} topic={topic} hl={hl === agent.seq} onQuote={() => onQuote(agent)} />;
  }
  return (
    <>
      {owner.map((o: TurnView) => (
        <OwnerBubble
          key={o.key}
          o={o}
          answers={agent?.answers}
          hl={hl === o.seq}
          route={(o as RoomTurn).route ? <RouteWho t={o as RoomTurn} snap={names} butler={butlerKey} /> : undefined}
        />
      ))}
      {agent && who ? (
        <AgentTurn
          turn={agent}
          hl={hl === agent.seq}
          who={who.name}
          avatar={<RoleAvatar who={who} />}
          onQuote={() => onQuote(agent)}
          roomKey={agent.key}
          liveTopic={liveTopic}
          hideBody={stopWords(agent)}
          fail={agent.status === 'failed' && agent.failure ? (
            <FailBox
              failure={agent.failure}
              turn={{ key: agent.key, job_id: agent.job_id }}
              topicKey={agent.topic_key}
              actionable={actionable}
              pressing={false}
              canSwitch={false}
              onSwitch={switchTo ? () => onSwitch(switchTo) : undefined}
            />
          ) : undefined}
        />
      ) : null}
    </>
  );
};

const hlIn = (hl: number | null, owner: TurnView[], agent: TurnView | null): number | null => {
  if (hl === null) return null;
  if (agent?.seq === hl) return hl;
  return owner.some((o: TurnView) => o.seq === hl) ? hl : null;
};

/** 没变的一轮不重画：行是同一个对象（keepRows）、名字没变、高亮不在这一轮 */
export const RoomRound = React.memo(RoomRoundInner, (prev: RoomRoundProps, next: RoomRoundProps): boolean => {
  if (prev.agent !== next.agent) return false;
  if (prev.owner.length !== next.owner.length || prev.owner.some((o: TurnView, i: number) => o !== next.owner[i])) return false;
  if (hlIn(prev.hl, prev.owner, prev.agent) !== hlIn(next.hl, next.owner, next.agent)) return false;
  return prev.names === next.names && prev.butlerKey === next.butlerKey && prev.topic === next.topic
    && prev.liveTopic === next.liveTopic
    && prev.actionable === next.actionable && prev.onQuote === next.onQuote && prev.switchTo === next.switchTo && prev.onSwitch === next.onSwitch;
});
