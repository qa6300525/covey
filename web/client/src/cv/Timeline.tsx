import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Check, Copy, RotateCcw } from 'lucide-react';
import type { TurnFailure, TurnView } from '@shared/api.interface';
import { DismissButton, RecoverActions, useBoardOn, useRecentSaid } from './RecoverBits';
import { OLD_FAILURE_TITLE } from './recover';
import { openSwitch } from './switchOpen';
import { splitTitle } from './topicText';
import './stuck-banner.css';
/* 话题页的一轮按聊天画（chatTurn.tsx，T623）；这里只剩没做完那一轮的原因和按钮 */

/** 没成功的一轮，历史里那行回答就是停止的原话（已在“技术详情”里）：不再当正文画一遍 */
export function stopWords(a: TurnView): boolean {
  const body: string = a.body.trim();
  return a.status === 'failed' && !!body && !!a.failure?.detail && a.failure.detail.includes(body.slice(0, 60));
}

/** B2（IMP-006）：识别 Antigravity 登录失效中文重登指引，提供一键复制命令与账号页直达 */
export function isAgyReloginFailure(failure: TurnFailure | undefined): boolean {
  if (!failure) return false;
  const title = failure.title || '';
  return (title.includes('Antigravity 登录已失效') || title.includes('运行 agy 重新登录')) && !title.includes('地区');
}

/** 失败说明：一句人话（原因在第一行，能做什么在第二行）+ 按钮，内部用语折进“技术详情”。
 * 按钮照 v33 的 failure（labels、how、auto_retry）画，点了发 recover，和飞书任务卡上点同名按钮是同一件事（RecoverBits） */
export const FailBox: React.FC<{
  failure: TurnFailure | undefined;
  /** 这一轮（job_id 给 recover） */
  turn: Pick<TurnView, 'key' | 'job_id'>;
  /** 这一轮所在的话题（管家、负责人也行） */
  topicKey: string;
  actionable: boolean;
  /** 还在看板上（要你处理）才给「不管了」；看板不列了就没什么可拿掉 */
  pressing?: boolean;
  /** 旧数据（没有 how）时换个模型能不能在网页上换：普通话题能 */
  canSwitch?: boolean;
  /** 是否属于管家：管家换个模型直接跳网页设置「模型」页 */
  isButler?: boolean;
  /** 这一页没有这个话题的换配置面板时「换个模型」怎么办（大厅里负责人的：去它的专项页展开）；不给就兜底提示 */
  onSwitch?: () => void;
}> = ({ failure, turn, topicKey, actionable, pressing = true, canSwitch = true, isButler, onSwitch }) => {
  const board: boolean = useBoardOn();
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);
  // 点过检查并继续、新的一轮已经开了：这一轮不再给按钮，点的结果还写在这里
  const said = useRecentSaid(topicKey, turn.job_id);
  if (!failure) {
    // 旧数据没有 failure：只说停住了，不编按钮
    return (
      <div className="a-oldfail">
        <p style={{ color: 'var(--fail)', fontSize: 12 }}>{OLD_FAILURE_TITLE}</p>
        {actionable ? <p className="t3" style={{ fontSize: 12 }}>在下面写一句话，会开始下一轮。</p> : null}
      </div>
    );
  }
  const [head, rest] = splitTitle(failure.title);
  const autoPending: boolean = failure.auto_retry?.state === 'pending';
  const agyRelogin: boolean = isAgyReloginFailure(failure);
  const hasSwitchAction: boolean = failure.actions.includes('switch_model');
  const copyReloginCmd = (): void => {
    void navigator.clipboard?.writeText('agy login').then(() => {
      setCopiedCmd(true);
      window.setTimeout(() => setCopiedCmd(false), 1800);
    }).catch(() => undefined);
  };
  return (
    <div className={`a-fail${autoPending ? ' a-retrying' : ''}`} role={autoPending ? 'status' : 'note'}>
      {autoPending ? <RotateCcw className="a-fic a-spin" /> : <AlertTriangle className="a-fic" />}
      <div className="a-ft">
        <b>{head}</b>
        {rest ? <span className="a-frest">{rest}</span> : null}
        {agyRelogin ? (
          <div className="a-relogin" data-testid="fail-agy-relogin">
            <span>本机终端运行：</span>
            <code className="a-relogin-cmd">agy login</code>
            <button type="button" className="btn sm" data-testid="fail-copy-relogin" onClick={copyReloginCmd}>
              {copiedCmd ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
              {copiedCmd ? '已复制' : '复制命令'}
            </button>
            <Link className="btn sm" to="/settings/quota" data-testid="fail-quota-link">
              账号与额度
            </Link>
            {actionable && !hasSwitchAction && (canSwitch || onSwitch || isButler) ? (
              isButler ? (
                <Link className="btn sm" to="/settings/config" data-testid="fail-relogin-switch">
                  先换个模型
                </Link>
              ) : (
                <button
                  type="button"
                  className="btn sm"
                  data-testid="fail-relogin-switch"
                  onClick={() => (onSwitch ? onSwitch() : openSwitch(topicKey, 'model'))}
                >
                  先换个模型
                </button>
              )
            ) : null}
          </div>
        ) : null}
        {failure.detail ? (
          <details>
            <summary>技术详情</summary>
            <code>{failure.detail}</code>
          </details>
        ) : null}
      </div>
      {actionable ? (
        <RecoverActions
          className="a-fb"
          failure={failure}
          topicKey={topicKey}
          jobId={turn.job_id}
          canSwitch={canSwitch}
          isButler={isButler}
          onSwitch={onSwitch}
          extra={pressing && board ? <DismissButton topicKey={topicKey} className="btn sm a-ghost" /> : null}
        />
      ) : said && !actionable ? (
        <span className={`rc-said${said.bad ? ' bad' : ''}`} role="status">{said.line}</span>
      ) : null}
    </div>
  );
};
