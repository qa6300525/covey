import React from 'react';
import './question-input.css';

/**
 * 底部退让条（UI-B1）：
 * 当存在展开态的待答问题卡时替代底部大输入框 Composer，避免两个输入框同时抢焦点；
 * 保留「回到问题卡」一键滚回与「先聊别的」切回底栏入口，且不影响手机输入栏布局与 QuotaOrb（z: 65）。
 */
export const QuestionYieldBar: React.FC<{
  count: number;
  showJump?: boolean;
  onJump: () => void;
  onSwitchChat: () => void;
}> = ({ count, showJump = true, onJump, onSwitchChat }) => (
  <div className="q-yield-dock" data-testid="question-yield-bar" role="region" aria-label="问题卡作答提示">
    <div className="q-yield-bar">
      <span className="q-yield-l">
        <span className="q-yield-dot" aria-hidden="true" />
        <span className="q-yield-txt">
          {count > 1 ? `正在上方问题卡作答（共 ${count} 题）` : '正在上方问题卡作答'}
        </span>
      </span>
      <span className="q-yield-acts">
        {showJump ? (
          <button
            type="button"
            className="q-yield-btn is-pri"
            data-testid="dock-jump-question"
            onClick={onJump}
          >
            回到问题卡
          </button>
        ) : null}
        <button
          type="button"
          className="q-yield-btn"
          data-testid="dock-switch-chat"
          onClick={onSwitchChat}
        >
          先聊别的
        </button>
      </span>
    </div>
  </div>
);

/** 点“先聊别的”后底栏上方的轻提示条，可一键滚回上方问题卡 */
export const QuestionAsideBanner: React.FC<{
  queued: boolean;
  onBack: () => void;
}> = ({ queued, onBack }) => (
  <div className="q-aside-wrap" data-testid="question-aside-banner">
    <div className="q-aside-banner">
      <span className="q-aside-banner-t">
        {queued
          ? '上方问题卡暂留着，这里发出的话会独立发送或排队，不会顶掉题目'
          : '上方问题卡暂留着，可随时切回上方继续作答'}
      </span>
      <button
        type="button"
        className="q-aside-back"
        data-testid="dock-back-question"
        onClick={onBack}
      >
        回到问题卡
      </button>
    </div>
  </div>
);
