/** 看板顶部「准数与编号总账」方案 A 组件：
 *  - 桌面端触发胶囊嵌在结论带首行右侧，常态零首屏增高；
 *  - 手机端铺为全宽 44px 触控轻条，位于状态总览下方；
 *  - 点击原地平滑展开七行总账面板（复用 Fold 原语，零页面刷新），提供「看板上」→ /topics 与「历史目录」→ /search 衔接。 */
import React, { useId } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Fold } from '@/components/ui/motion';
import { usePaneNavigate } from './PaneContext';
import {
  formatCount,
  formatTopicNo,
  type BoardLedgerView,
  type LedgerRowView,
} from './boardLedger';

export interface BoardLedgerTriggerProps {
  view: BoardLedgerView;
  open: boolean;
  controlsId: string;
  onToggle: () => void;
}

/** 结论带首行右侧触发胶囊（手机端自动铺成 44px 全宽轻条） */
export const BoardLedgerTrigger: React.FC<BoardLedgerTriggerProps> = ({
  view,
  open,
  controlsId,
  onToggle,
}) => {
  const renderRightSummary = (): React.ReactNode => {
    if (view.mode === 'loading') return <span>总账核对中…</span>;
    if (view.mode === 'fallback') return <span>总账暂不可用</span>;
    if (view.latest === 0) return <span>还没分过 T 号</span>;
    if (view.mode === 'clean') {
      return (
        <span>
          最新 <b>{formatTopicNo(view.latest)}</b> · 全在看板
        </span>
      );
    }
    if (view.mode === 'alert') {
      return (
        <span>
          至 <b>{formatTopicNo(view.latest)}</b> ·{' '}
          <span className="nb-lg-trig-warn">{formatCount(view.alertCount)} 个待核查</span>
        </span>
      );
    }
    return (
      <span>
        至 <b>{formatTopicNo(view.latest)}</b> · 另 <b>{formatCount(view.diff)}</b> 号去向
      </span>
    );
  };

  return (
    <button
      type="button"
      className={`nb-lg-trig${view.mode === 'alert' ? ' is-alert' : ''}`}
      aria-expanded={open}
      aria-controls={controlsId}
      data-testid="board-ledger-trigger"
      data-mode={view.mode}
      onClick={onToggle}
    >
      <span className="nb-lg-trig-main">
        <i className={`nb-lg-dot is-${view.dotTone}`} aria-hidden="true" />
        <span className="nb-lg-trig-text">
          <span>
            看板 <b>{formatCount(view.boardTotal)}</b> 个
          </span>
          <span className="nb-lg-trig-sep" aria-hidden="true">·</span>
          {renderRightSummary()}
        </span>
      </span>
      <ChevronDown className="nb-lg-chev" aria-hidden="true" />
    </button>
  );
};

export interface BoardLedgerDrawerProps {
  view: BoardLedgerView;
  open: boolean;
  drawerId: string;
  retrying?: boolean;
  onClose: () => void;
  onRetry: () => void;
}

/** 原地平滑展开总账面板（覆盖常态、异常核查、零差额、首次加载骨架与接口降级五种状态） */
export const BoardLedgerDrawer: React.FC<BoardLedgerDrawerProps> = ({
  view,
  open,
  drawerId,
  retrying = false,
  onClose,
  onRetry,
}) => {
  const nav = usePaneNavigate();

  const navigateRow = (route: '/topics' | '/search'): void => {
    void nav(route);
  };

  const renderRow = (row: LedgerRowView): React.ReactNode => (
    <div
      key={row.key}
      className={`nb-lg-row${row.isZero ? ' is-zero' : ''}${row.isAlert ? ' is-alert' : ''}`}
      data-testid={`board-ledger-row-${row.key}`}
    >
      <div className="nb-lg-row-l">
        <span className="nb-lg-row-name short">{row.name}</span>
        <span className="nb-lg-row-desc">{row.desc}</span>
        {row.outsideChips.length > 0 ? (
          <div className="nb-lg-subchips" data-testid="board-ledger-outside-chips">
            {row.outsideChips.map((chip) => (
              <span key={chip.kind} className="nb-lg-sub-tag">
                {chip.label} <b>{formatCount(chip.count)}</b>
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <div className="nb-lg-row-r">
        <span className="nb-lg-num short">{formatCount(row.count)}</span>
        {row.route && row.linkText ? (
          <button
            type="button"
            className={`nb-lg-link short${row.primaryLink ? ' is-primary' : ''}`}
            data-testid={`board-ledger-link-${row.key}`}
            onClick={() => navigateRow(row.route!)}
          >
            <span>{row.linkText}</span>
            <ChevronRight className="nb-lg-link-ico" aria-hidden="true" />
          </button>
        ) : null}
      </div>
    </div>
  );

  const renderBody = (): React.ReactNode => {
    if (view.mode === 'loading') {
      return (
        <div className="nb-lg-loading" data-testid="board-ledger-loading" aria-busy="true">
          <div className="nb-lg-head">
            <div className="nb-lg-head-l">
              <div className="nb-lg-head-title">
                <span>编号总账</span>
              </div>
              <div className="nb-lg-loading-note">
                正在核对编号总账（看板当前快照已显示 {formatCount(view.snapshotBoardTotal)} 个话题）…
              </div>
            </div>
            <button type="button" className="nb-lg-close short" data-testid="board-ledger-close" onClick={onClose}>
              收起
            </button>
          </div>
          <div className="nb-lg-skel is-bar" />
          <div className="nb-lg-skel is-w88" />
          <div className="nb-lg-skel is-w74" />
          <div className="nb-lg-skel is-w82" />
        </div>
      );
    }

    if (view.mode === 'fallback' || !view.ledger) {
      return (
        <div className="nb-lg-fallback" data-testid="board-ledger-fallback">
          <div className="nb-lg-fallback-txt">
            <b>编号总账暂不可用</b>
            <span>
              Covey 还没推最新总账，或拉取失败。看板目前展示本地快照的 {formatCount(view.snapshotBoardTotal)} 个话题，不影响处理待办。
            </span>
          </div>
          <div className="nb-lg-fallback-acts">
            <button
              type="button"
              className="nb-lg-retry short"
              data-testid="board-ledger-retry"
              disabled={retrying}
              onClick={onRetry}
            >
              {retrying ? '获取中…' : '重新获取'}
            </button>
            <button type="button" className="nb-lg-close short" data-testid="board-ledger-close" onClick={onClose}>
              收起
            </button>
          </div>
        </div>
      );
    }

    const ledger = view.ledger;
    const oldCount: number = ledger.old_on_board;
    const hasLatest: boolean = view.latest > 0;
    const titleText: string = hasLatest ? `T1 – ${formatTopicNo(view.latest)} 编号总账` : '编号总账';
    const sumLabel: string = view.alertCount > 0
      ? `有 ${formatCount(view.alertCount)} 个编号待核查`
      : hasLatest
        ? `七行加起来 ${formatCount(view.rowSum)}，正好对上 ${formatTopicNo(view.latest)}`
        : '还没有分配 T 号的话题';
    const sumEq: string = hasLatest
      ? `${formatCount(view.rowSum)} / ${formatTopicNo(view.latest)}`
      : '0 / 0';

    return (
      <>
        <div className="nb-lg-head">
          <div className="nb-lg-head-l">
            <div className="nb-lg-head-title">
              <span>{titleText}</span>
              <span
                className={`nb-lg-badge${view.alertCount > 0 ? ' is-warn' : ' is-ok'}`}
                data-testid="board-ledger-badge"
              >
                {view.alertCount > 0 ? `${formatCount(view.alertCount)} 个编号待核查` : '已核对 · 0 遗漏'}
              </span>
            </div>
            <div className="nb-lg-formula" data-testid="board-ledger-formula">
              看板上现在 <b>{formatCount(view.boardTotal)}</b> 个 = 带 T 号 <b>{formatCount(ledger.rows.board)}</b> + 编号前老话题 <b>{formatCount(oldCount)}</b>
            </div>
          </div>
          <button type="button" className="nb-lg-close short" data-testid="board-ledger-close" onClick={onClose}>
            收起
          </button>
        </div>

        {view.barSegments.length > 0 ? (
          <div className="nb-lg-bar-wrap" data-testid="board-ledger-bar">
            <div className="nb-lg-bar" role="img" aria-label={`T1 到 ${formatTopicNo(view.latest)} 去向比例`}>
              {view.barSegments.map((seg) => (
                <span
                  key={seg.tone}
                  className={`nb-lg-bar-seg is-${seg.tone}`}
                  style={{ width: `${seg.pct.toFixed(2)}%` }}
                />
              ))}
            </div>
            <div className="nb-lg-bar-legend">
              {view.barSegments.map((seg) => (
                <span key={seg.tone}>
                  <i className={`is-${seg.tone}`} aria-hidden="true" />
                  {seg.label} {formatCount(seg.count)}
                </span>
              ))}
            </div>
          </div>
        ) : null}

        <div className="nb-lg-rows" data-testid="board-ledger-rows">
          {view.rows.map(renderRow)}
        </div>

        <div className="nb-lg-sum" data-testid="board-ledger-sum">
          <span>{sumLabel}</span>
          <span className="nb-lg-sum-eq">{sumEq}</span>
        </div>

        <div className="nb-lg-old" data-testid="board-ledger-old">
          <div className="nb-lg-old-l">
            {oldCount > 0 ? (
              <>
                <div className="nb-lg-old-title">
                  {hasLatest ? `另含编号前老话题（不占 T1 – ${formatTopicNo(view.latest)}）` : '编号前老话题'}
                </div>
                <div className="nb-lg-old-sub">
                  引入 T 号之前建的旧话题，现在仍在看板里，这 {formatCount(oldCount)} 个不占 T 号
                </div>
              </>
            ) : (
              <>
                <div className="nb-lg-old-title">编号前老话题 · 无</div>
                <div className="nb-lg-old-sub">
                  {view.boardTotal > 0
                    ? `看板全部 ${formatCount(view.boardTotal)} 个话题均已分配 T 号`
                    : '当前没有编号前老话题'}
                </div>
              </>
            )}
          </div>
          <span className="nb-lg-old-num short">
            {oldCount > 0 ? `+${formatCount(oldCount)}` : '0'}
          </span>
        </div>
      </>
    );
  };

  return (
    <Fold open={open} className="nb-lg-fold">
      <div
        id={drawerId}
        className="nb-lg-drawer"
        aria-live="off"
        data-testid="board-ledger-drawer"
        data-open={open ? '1' : '0'}
        data-mode={view.mode}
      >
        {renderBody()}
      </div>
    </Fold>
  );
};

export interface BoardLedgerMobileBlockProps {
  view: BoardLedgerView;
  open: boolean;
  retrying?: boolean;
  onToggle: () => void;
  onClose: () => void;
  onRetry: () => void;
}

/** 手机端看板独立条块（全宽 44px 触控轻条 + 下方原地平滑展开面板） */
export const BoardLedgerMobileBlock: React.FC<BoardLedgerMobileBlockProps> = ({
  view,
  open,
  retrying,
  onToggle,
  onClose,
  onRetry,
}) => {
  const drawerId: string = useId();
  return (
    <section className="nb-lg-mwrap" aria-label="看板准数与编号总账" data-testid="board-ledger-mobile">
      <BoardLedgerTrigger view={view} open={open} controlsId={drawerId} onToggle={onToggle} />
      <BoardLedgerDrawer
        view={view}
        open={open}
        drawerId={drawerId}
        retrying={retrying}
        onClose={onClose}
        onRetry={onRetry}
      />
    </section>
  );
};
