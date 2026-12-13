/**
 * @模型受邀子 Agent 精简只读卡片（合并清单 4.4 第 2 类 7.4）：
 * 当后端通过 topic.subagents 推送受邀子 Agent 时，在话题页对话区上方展示模型、状态、步数与摘要，并支持点击跳转子会话。
 */
import React from 'react';
import { Link } from 'react-router-dom';
import type { SubagentCard } from '@shared/api.interface';
import { Pill } from './ui';
import type { ToneKey } from './lib';
import './stuck-banner.css';

function subagentTone(status: string | undefined): { tone: ToneKey; text: string } {
  const s: string = String(status ?? '').toLowerCase();
  if (s === 'running' || s === 'queued' || s === 'pending' || s === 'submitting') return { tone: 'running', text: '在做' };
  if (s === 'failed' || s === 'error') return { tone: 'stopped', text: '停住了' };
  if (s === 'stopped' || s === 'cancelled' || s === 'interrupted') return { tone: 'cancelled', text: '已停止' };
  return { tone: 'done', text: '做完' };
}

export const SubagentCards: React.FC<{ subagents?: readonly SubagentCard[] }> = ({ subagents }) => {
  if (!subagents?.length) return null;
  return (
    <section className="subag-bar" aria-label="受邀子 Agent" data-testid="subagent-cards">
      {subagents.map((card: SubagentCard) => {
        const st = subagentTone(card.status);
        const name: string = card.label || card.model_name || card.model || card.role || card.thread_id;
        const target: string = card.topic_id ? `/topics/${encodeURIComponent(card.topic_id)}` : '';
        return (
          <div key={card.thread_id} className="subag-card" data-testid="subagent-card">
            <div className="subag-main">
              <div className="subag-hd">
                <strong>{name}</strong>
                {card.role && card.role !== name ? <span className="t3">{card.role}</span> : null}
                <Pill tone={st.tone} text={st.text} />
                {typeof card.steps === 'number' && card.steps > 0 ? <span className="t3">{card.steps} 步</span> : null}
              </div>
              {card.summary || card.prompt ? (
                <div className="subag-sum" title={card.summary || card.prompt}>
                  {card.summary || card.prompt}
                </div>
              ) : null}
            </div>
            {target ? (
              <Link className="btn sm" to={target}>
                查看子会话
              </Link>
            ) : null}
          </div>
        );
      })}
    </section>
  );
};
