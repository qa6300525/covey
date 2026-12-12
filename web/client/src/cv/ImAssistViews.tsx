/**
 * 聊天区只读 AI 摘要卡与“AI 帮拟回复”草稿回填面板（走宿主通用 im_assist 动作）：
 * - ImAiSummaryCard：流内可折叠摘要卡（绝不浮动遮挡消息），支持随时取消、复制摘要、转给管家或开新话题；
 * - ImAiDraftPanel：位于输入框上方的轻量拟稿条，可选输入一句话意图，生成结果仅预览或一键回填本地输入框，
 *   绝不自动调用发送接口、绝不上报已读。
 */
import React, { useEffect, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  CornerDownLeft,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
  Send,
  Sparkles,
  X,
} from 'lucide-react';
import { Md } from './Md';
import type { ImAssistParsed, ImReplyRef } from './imChat';

export interface ImAiSummaryViewState {
  status: 'loading' | 'ready' | 'error';
  result?: ImAssistParsed;
  errorText?: string;
}

/** 一键只读 AI 摘要卡（流内插入，支持折叠、取消、复制、转给管家与开新话题） */
export const ImAiSummaryCard: React.FC<{
  state: ImAiSummaryViewState;
  title?: string;
  onRefresh: () => void;
  onCancel: () => void;
  onClose: () => void;
  onSendToButler?: (summaryText: string) => void;
  onOpenNewTopic?: (summaryText: string) => void;
}> = ({ state, title = 'AI 摘要', onRefresh, onCancel, onClose, onSendToButler, onOpenNewTopic }) => {
  const [collapsed, setCollapsed] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);

  const handleCopy = (): void => {
    const text = state.result?.text;
    if (!text || !navigator.clipboard?.writeText) return;
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    });
  };

  const metaParts: string[] = [];
  if (state.result?.used) metaParts.push(`基于最近 ${state.result.used} 条消息`);
  if (state.result?.truncated) metaParts.push('已截断更早记录');
  if (state.result?.ms && state.result.ms > 0) metaParts.push(`${(state.result.ms / 1000).toFixed(1)}s`);

  return (
    <section
      className={`im-ai-card${collapsed ? ' is-collapsed' : ''}`}
      aria-label={title}
      data-testid="im-ai-summary-card"
    >
      <header className="im-ai-card-hd">
        <div className="im-ai-card-hd-l">
          <Sparkles className="im-ai-ic" aria-hidden="true" />
          <span className="im-ai-title">{title}</span>
          <span className="im-mini-tag short">只读</span>
          {metaParts.length > 0 ? <span className="im-ai-meta">{metaParts.join(' · ')}</span> : null}
        </div>
        <div className="im-ai-card-hd-r">
          {state.status !== 'loading' ? (
            <button
              type="button"
              className="im-ico-btn"
              aria-label="重新生成摘要"
              title="重新生成摘要"
              onClick={onRefresh}
            >
              <RefreshCw aria-hidden="true" />
            </button>
          ) : null}
          <button
            type="button"
            className="im-ico-btn"
            aria-label={collapsed ? '展开摘要' : '收起摘要'}
            aria-expanded={!collapsed}
            onClick={() => setCollapsed((v) => !v)}
          >
            {collapsed ? <ChevronDown aria-hidden="true" /> : <ChevronUp aria-hidden="true" />}
          </button>
          <button
            type="button"
            className="im-ico-btn"
            aria-label="关闭摘要卡"
            data-testid="im-ai-summary-close"
            onClick={() => {
              if (state.status === 'loading') onCancel();
              onClose();
            }}
          >
            <X aria-hidden="true" />
          </button>
        </div>
      </header>

      {!collapsed ? (
        <div className="im-ai-card-body">
          {state.status === 'loading' ? (
            <div className="im-ai-loading" role="status" data-testid="im-ai-summary-loading">
              <div className="im-ai-loading-row">
                <Loader2 className="im-spin" aria-hidden="true" />
                <span>正在整理近期对话要点，不触碰已读状态…</span>
                <button type="button" className="im-send-act" onClick={onCancel}>
                  取消
                </button>
              </div>
              <div className="im-ai-skel-lines" aria-hidden="true">
                <span className="im-skel-bar" />
                <span className="im-skel-bar mid" />
              </div>
            </div>
          ) : state.status === 'error' ? (
            <div className="im-ai-err" role="alert" data-testid="im-ai-summary-error">
              <span>{state.errorText || '生成摘要没成功，请稍后再试'}</span>
              <button type="button" className="im-send-act" onClick={onRefresh}>
                <RefreshCw aria-hidden="true" />
                <span>再试一次</span>
              </button>
            </div>
          ) : state.result?.text ? (
            <>
              <div className="im-ai-md" data-testid="im-ai-summary-body">
                <Md body={state.result.text} breaks />
              </div>
              <footer className="im-ai-card-foot">
                <button type="button" className="im-ai-act" onClick={handleCopy}>
                  {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
                  <span>{copied ? '已复制' : '复制摘要'}</span>
                </button>
                {onSendToButler ? (
                  <button
                    type="button"
                    className="im-ai-act"
                    data-testid="im-ai-summary-butler"
                    onClick={() => onSendToButler(state.result!.text)}
                  >
                    <Send aria-hidden="true" />
                    <span>转给管家</span>
                  </button>
                ) : null}
                {onOpenNewTopic ? (
                  <button
                    type="button"
                    className="im-ai-act"
                    data-testid="im-ai-summary-new-topic"
                    onClick={() => onOpenNewTopic(state.result!.text)}
                  >
                    <MessageSquarePlus aria-hidden="true" />
                    <span>开新话题</span>
                  </button>
                ) : null}
              </footer>
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};

const QUICK_INTENTS: readonly string[] = ['简短确认收到', '礼貌说明稍后回复', '追问具体细节'];

export interface ImAiDraftPanelProps {
  replyTo: ImReplyRef | null;
  loading: boolean;
  result: ImAssistParsed | null;
  errorText: string;
  onGenerate: (intent: string) => void;
  onCancel: () => void;
  onFillComposer: (text: string) => void;
  onClose: () => void;
}

/** “AI 帮拟回复”流内面板：生成结果仅支持回填本地输入框，绝不自动发出消息 */
export const ImAiDraftPanel: React.FC<ImAiDraftPanelProps> = ({
  replyTo,
  loading,
  result,
  errorText,
  onGenerate,
  onCancel,
  onFillComposer,
  onClose,
}) => {
  const [intent, setIntent] = useState<string>('');
  const composingRef = useRef<boolean>(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (loading) onCancel();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [loading, onCancel, onClose]);

  return (
    <div className="im-ai-draft" role="region" aria-label="AI 帮拟回复" data-testid="im-ai-draft-panel">
      <div className="im-ai-draft-hd">
        <div className="im-ai-draft-hd-l">
          <Sparkles className="im-ai-ic" aria-hidden="true" />
          <span className="im-ai-title">AI 帮拟回复</span>
          {replyTo ? (
            <span className="im-ai-reply-ref">针对 {replyTo.senderName}：{replyTo.snippet || '该消息'}</span>
          ) : null}
        </div>
        <button
          type="button"
          className="im-ico-btn"
          aria-label="关闭帮拟回复"
          data-testid="im-ai-draft-close"
          onClick={() => {
            if (loading) onCancel();
            onClose();
          }}
        >
          <X aria-hidden="true" />
        </button>
      </div>

      <div className="im-ai-draft-row">
        <input
          ref={inputRef}
          type="text"
          className="im-ai-intent-in"
          maxLength={200}
          value={intent}
          disabled={loading}
          placeholder="想怎么回？例如：委婉推到下周三（可留空直接拟稿）"
          aria-label="回复意图"
          data-testid="im-ai-draft-intent"
          onCompositionStart={() => { composingRef.current = true; }}
          onCompositionEnd={() => { composingRef.current = false; }}
          onChange={(e) => setIntent(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) return;
            if (e.key === 'Enter' && !loading) {
              e.preventDefault();
              onGenerate(intent.trim());
            }
          }}
        />
        {loading ? (
          <button type="button" className="im-ai-gen-btn" onClick={onCancel}>
            <span>取消</span>
          </button>
        ) : (
          <button
            type="button"
            className="im-ai-gen-btn is-primary"
            data-testid="im-ai-draft-run"
            onClick={() => onGenerate(intent.trim())}
          >
            <Sparkles aria-hidden="true" />
            <span>{result?.text ? '换一版' : '生成草稿'}</span>
          </button>
        )}
      </div>

      {!result?.text && !loading ? (
        <div className="im-ai-chips">
          {QUICK_INTENTS.map((q) => (
            <button
              key={q}
              type="button"
              className="im-ai-chip short"
              onClick={() => {
                setIntent(q);
                onGenerate(q);
              }}
            >
              {q}
            </button>
          ))}
        </div>
      ) : null}

      {loading ? (
        <div className="im-ai-draft-loading" role="status">
          <Loader2 className="im-spin" aria-hidden="true" />
          <span>正在起草回复…</span>
        </div>
      ) : errorText ? (
        <div className="im-ai-err" role="alert">
          <span>{errorText}</span>
        </div>
      ) : result?.text ? (
        <div className="im-ai-draft-preview" data-testid="im-ai-draft-preview">
          <div className="im-ai-draft-text">{result.text}</div>
          <div className="im-ai-draft-foot">
            <span className="im-ai-safe-note">仅填入输入框，由你核对后手动发送</span>
            <button
              type="button"
              className="im-ai-fill-btn"
              data-testid="im-ai-draft-fill"
              onClick={() => onFillComposer(result.text)}
            >
              <CornerDownLeft aria-hidden="true" />
              <span>填入输入框</span>
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
};
