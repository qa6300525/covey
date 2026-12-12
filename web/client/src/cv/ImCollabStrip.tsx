/**
 * 当前会话输入栏上方的协作提示折叠条（就地复用 OwnerSendCard 展示待确认代发，只读展示代答状态与拦下建议回复）。
 * 严守安全红线：代发仍 100% 走用户手动确认；代答状态为只读提示，拦下建议仅允许填入本地输入框由用户核对后手动发送，绝不自动发出。
 */
import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, ChevronUp, CornerDownLeft, MailCheck, ShieldCheck } from 'lucide-react';
import type { SettingsProxyHeldReply } from '@shared/api.interface';
import { shortWhen } from './format';
import type { BoardDraftEntry } from './ownerSend';
import { OwnerSendCard } from './OwnerSendCard';
import type { ImCoveyTopic, MatchedChatProxy } from './imChat';

/** 消息下方的直答话题实时状态徽标（状态词对齐 glossary，canOpen 时先发 topic_fetch 再右侧分屏打开） */
export const ImCoveyTopicBadge: React.FC<{
  topic?: ImCoveyTopic;
  onOpen?: (topic: ImCoveyTopic) => void;
}> = React.memo(function ImCoveyTopicBadge({ topic, onOpen }) {
  if (!topic) return null;
  const label: string = topic.number > 0 ? `T${topic.number}` : '直答话题';
  const body = (
    <>
      <span className={`im-ct-dot tone-${topic.tone}`} aria-hidden="true" />
      <span className="im-ct-num short">{label}</span>
      <span className="im-ct-sep" aria-hidden="true">·</span>
      <span className="im-ct-state short">{topic.state}</span>
      {topic.canOpen ? <ChevronRight className="im-ct-arr" aria-hidden="true" /> : null}
    </>
  );
  if (topic.canOpen && onOpen) {
    return (
      <button
        type="button"
        className={`im-covey-topic-badge is-open tone-${topic.tone}`}
        data-testid="im-covey-topic-btn"
        data-topic-key={topic.key}
        title={`在右侧分屏查看 ${label}（${topic.state}）`}
        onClick={(e) => {
          e.stopPropagation();
          onOpen(topic);
        }}
      >
        {body}
      </button>
    );
  }
  return (
    <span
      className={`im-covey-topic-badge tone-${topic.tone}`}
      data-testid="im-covey-topic-pill"
      data-topic-key={topic.key}
    >
      {body}
    </span>
  );
});

export interface ImCollabStripProps {
  chatId: string;
  drafts: readonly BoardDraftEntry[];
  proxy: MatchedChatProxy | null;
  canFillComposer?: boolean;
  onFillComposer: (text: string) => void;
}

export const ImCollabStrip: React.FC<ImCollabStripProps> = ({
  chatId,
  drafts,
  proxy,
  canFillComposer = true,
  onFillComposer,
}) => {
  const [expanded, setExpanded] = useState<boolean>(false);

  // 切换会话时默认收起，确保绝不遮挡刚打开的新会话正文
  useEffect(() => {
    setExpanded(false);
  }, [chatId]);

  if (!drafts.length && !proxy) return null;

  const heldCount: number = proxy?.held.length ?? 0;
  const heldMore: number = proxy?.heldMore ?? 0;
  const firstDraftNum: number = drafts[0]?.topic.number ?? 0;

  return (
    <section
      className={`im-collab-strip${expanded ? ' is-open' : ''}`}
      aria-label="当前会话协作提示"
      data-testid="im-collab-strip"
    >
      <button
        type="button"
        className="im-collab-toggle"
        aria-expanded={expanded}
        data-testid="im-collab-toggle"
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="im-collab-summary">
          {drafts.length > 0 ? (
            <span className="im-collab-pill is-draft short" data-testid="im-collab-draft-pill">
              <MailCheck aria-hidden="true" />
              <span>
                待确认代发 {drafts.length} 条
                {drafts.length === 1 && firstDraftNum > 0 ? ` · T${firstDraftNum}` : ''}
              </span>
            </span>
          ) : null}
          {proxy ? (
            <span
              className={`im-collab-pill short${proxy.paused ? ' is-proxy-paused' : ' is-proxy-on'}`}
              data-testid="im-collab-proxy-pill"
            >
              <ShieldCheck aria-hidden="true" />
              <span>{proxy.paused ? '代答已暂停' : '代答中'}</span>
            </span>
          ) : null}
          {heldCount > 0 ? (
            <span className="im-collab-held-hint" data-testid="im-collab-held-count">
              {heldCount} 条拦下建议{heldMore > 0 ? `（另有 ${heldMore} 条）` : ''}
            </span>
          ) : null}
        </span>
        <span className="im-collab-chev short" aria-hidden="true">
          <span>{expanded ? '收起' : '查看'}</span>
          {expanded ? <ChevronDown /> : <ChevronUp />}
        </span>
      </button>

      {expanded ? (
        <div className="im-collab-body" data-testid="im-collab-body">
          {drafts.length > 0 ? (
            <div className="im-collab-sec" data-testid="im-collab-drafts-sec">
              {drafts.map((entry: BoardDraftEntry) => (
                <OwnerSendCard
                  key={`${entry.topic.key}:${entry.draft.id}`}
                  topic={entry.topic}
                  draft={entry.draft}
                  variant="board"
                  defaultExpanded={drafts.length === 1}
                />
              ))}
            </div>
          ) : null}

          {proxy ? (
            <div className="im-collab-sec im-collab-proxy-sec" data-testid="im-collab-proxy-sec">
              <div className="im-collab-proxy-hd">
                <span className="im-collab-proxy-name">{proxy.contact.name}</span>
                <span className={`im-collab-proxy-state short${proxy.paused ? ' is-paused' : ''}`}>
                  {proxy.paused ? '代答已暂停（只读）' : '代答中（只读）'}
                </span>
              </div>
              {proxy.held.length > 0 ? (
                <div className="im-collab-held-list">
                  {proxy.held.map((item: SettingsProxyHeldReply) => (
                    <div key={item.id} className="im-collab-held-card" data-testid="im-proxy-held-item">
                      <div className="im-collab-held-meta">
                        <span className="im-collab-held-reason">
                          {item.reason?.trim() || '代答已拦下，未自动发出'}
                        </span>
                        {item.at > 0 ? (
                          <span className="im-collab-held-time short">{shortWhen(item.at)}</span>
                        ) : null}
                      </div>
                      <p className="im-collab-held-text">{item.text}</p>
                      {canFillComposer ? (
                        <div className="im-collab-held-acts">
                          <button
                            type="button"
                            className="im-collab-fill-btn"
                            data-testid="im-proxy-held-fill"
                            onClick={() => {
                              onFillComposer(item.text);
                              setExpanded(false);
                            }}
                          >
                            <CornerDownLeft aria-hidden="true" />
                            <span>填入输入框</span>
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))}
                  {heldMore > 0 ? (
                    <p className="im-collab-held-more" data-testid="im-proxy-held-more">
                      其余 {heldMore} 条拦下建议未列出
                    </p>
                  ) : null}
                </div>
              ) : (
                <p className="im-collab-proxy-note">当前没有待处理的拦下建议回复，调整代答名单请在设置中操作。</p>
              )}
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};
