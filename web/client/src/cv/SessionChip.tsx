import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { healthView, type BreakdownRow, type HealthRow, type HealthView, type MetricCell, type RingTone } from './sessionHealth';
import { engineText } from './lib';
import { useTick } from './ui';
import { useBackgroundInert } from './bgInert';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { portalRoot, useFloatingPop } from './useFloatingPop';
import './session.css';

const SIZE = 16;
const SIZE_MOBILE = 14;
const STROKE = 2.2;

/** 上下文圆环：满一圈是压缩线、新开线或模型窗口；颜色按 sessionHealth.ts 的 tone（灰、品牌色、品牌色加点、在做的蓝；刚压过或未知上限画虚线底环） */
export const SessionRing: React.FC<{ pct: number; tone: RingTone; size?: number }> = ({ pct, tone, size = SIZE }) => {
  const r: number = (size - STROKE) / 2;
  const c: number = 2 * Math.PI * r;
  const mid: number = size / 2;
  return (
    <svg className={`sx-ring ${tone}`} width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
      <circle className="sx-track" cx={mid} cy={mid} r={r} />
      {pct > 0 ? (
        <circle className="sx-arc" cx={mid} cy={mid} r={r} strokeDasharray={`${(c * pct).toFixed(2)} ${c.toFixed(2)}`} transform={`rotate(-90 ${mid} ${mid})`} />
      ) : null}
      {tone === 'due' ? <circle className="sx-dot" cx={size - 2.4} cy={2.4} r={2.4} /> : null}
    </svg>
  );
};

const PanelBody: React.FC<{ v: HealthView; eng: string; mobile: boolean; onClose: () => void }> = ({ v, eng, mobile, onClose }) => (
  <>
    {mobile ? <div className="sx-grab" aria-hidden="true" /> : null}
    <div className="sx-h">
      <div className="sx-ht">
        <span className="sx-title">{v.head}</span>
        {eng ? <small>{eng}</small> : null}
      </div>
      {mobile ? (
        <button type="button" className="sx-close" aria-label="关闭" onClick={onClose}>
          <X aria-hidden="true" />
        </button>
      ) : null}
    </div>

    <div className="sx-hero">
      <div className="sx-hero-top">
        <span className="sx-num">
          <strong className="sx-big">{v.hero.usedText}</strong>
          {v.hero.denText ? <span className="sx-den">{v.hero.denText}</span> : null}
        </span>
        <span className={`sx-rem${v.hero.accent ? ' on' : ''}`}>{v.hero.rightText}</span>
      </div>
      {v.hero.showBar ? (
        <div className="sx-bar" role="presentation" data-testid="session-bar">
          {v.breakdown.length > 0 ? (
            <div className="sx-fill" style={{ width: `${v.hero.fillPct > 0 ? Math.max(2, Math.round(v.hero.fillPct * 10000) / 100) : 0}%` }}>
              {v.breakdown.map((b: BreakdownRow) => (
                <i key={b.key} className={`sx-seg k-${b.key}`} style={{ flexGrow: b.pct }} title={`${b.label} ${b.tokens}（${b.pct}%）`} />
              ))}
            </div>
          ) : v.hero.fillPct > 0 ? (
            <i className={`sx-seg sx-solo ${v.tone}`} style={{ width: `${Math.max(2, Math.round(v.hero.fillPct * 100))}%` }} />
          ) : null}
        </div>
      ) : null}
      {v.hero.note ? <div className="sx-hnote">{v.hero.note}</div> : null}
    </div>

    {v.breakdown.length > 0 ? (
      <div className="sx-bd" data-testid="session-breakdown">
        <div className="sx-bd-h">
          <span>构成</span>
          <span>估算</span>
        </div>
        <div className="sx-bd-list">
          {v.breakdown.map((b: BreakdownRow) => (
            <div key={b.key} className="sx-bd-r" title={b.tip}>
              <i className={`sx-swatch k-${b.key}`} aria-hidden="true" />
              <span className="sx-bd-name">
                {b.label}
                {b.note ? <small>{b.note}</small> : null}
              </span>
              <span className="sx-bd-tok">{b.tokens}</span>
              <span className="sx-bd-pct">{b.pct}%</span>
            </div>
          ))}
        </div>
      </div>
    ) : null}

    {v.metrics.length > 0 ? (
      <div className="sx-eff" style={{ gridTemplateColumns: `repeat(${v.metrics.length}, minmax(0, 1fr))` }} data-testid="session-metrics">
        {v.metrics.map((m: MetricCell) => (
          <div key={m.label} className="sx-eff-c">
            <span className="sx-eff-k">{m.label}</span>
            <span className="sx-eff-v">{m.value}</span>
          </div>
        ))}
      </div>
    ) : null}

    <div className="sx-rows">
      {v.rows.map((row: HealthRow) => (
        <div key={row.label} className="sx-r">
          <b>{row.label}</b>
          <span className="sx-v">
            {row.text}
            {row.sub ? <span className="sx-s">{row.sub}</span> : null}
          </span>
        </div>
      ))}
    </div>
  </>
);

/** 内联会话体检详情正文（供分屏窗格头「⋯」菜单原地展开，避免双层 Portal 遮挡） */
export const SessionPanelBody: React.FC<{ topic: SnapshotTopic; onClose: () => void }> = ({ topic, onClose }) => {
  const now: number = useTick(60_000);
  const v: HealthView | null = healthView(topic, now);
  if (!v) return null;
  return <PanelBody v={v} eng={engineText(topic)} mobile={false} onClose={onClose} />;
};

/**
 * 会话状态（数据约定 v47 / v74，方案 A）：管家、负责人与普通话题页头一颗胶囊（圆环 + 用了多少）；
 * 电脑点击展开分层仪表盘浮层（水位与构成条、分类构成、实测效率、压缩/会话/下一轮），手机展开统一贴底抽屉与遮罩。
 * Covey 未推 session（旧版本、尚未跑过一轮）时不画。
 */
export const SessionChip: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const desktop: boolean = useIsDesktop();
  const paneActive: boolean = usePaneActive();
  const [open, setOpen] = useState<boolean>(false);
  useBackgroundInert(open && !desktop && paneActive);
  useEffect(() => {
    if (!paneActive) setOpen(false);
  }, [paneActive]);
  const box = useRef<HTMLDivElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  // “今天 11:22”“昨天 22:14”跟着钟走：一分钟重算一次就够
  const now: number = useTick(60_000);
  const close = useCallback(() => setOpen(false), []);
  const popStyle = useFloatingPop({
    open: open && desktop,
    triggerRef: box,
    popRef: pop,
    width: 376,
    estHeight: 390,
    align: 'right',
    enabled: desktop,
    onClose: close,
  });

  // 切换话题时自动收起已展开的浮层或抽屉
  const topicKey: string = topic?.key ?? '';
  useEffect(() => {
    setOpen(false);
  }, [topicKey]);

  // 手机贴底抽屉支持按 Esc 关闭（桌面由 useFloatingPop 统一监听）
  useEffect(() => {
    if (!open || desktop) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, desktop, close]);

  const v: HealthView | null = topic ? healthView(topic, now) : null;
  if (!v) return null;
  const eng: string = topic ? engineText(topic) : '';
  return (
    <div className="sx" ref={box}>
      <button
        type="button"
        className={`sx-btn${open ? ' on' : ''}`}
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={v.title}
        data-testid="session-chip"
      >
        <SessionRing pct={v.pct} tone={v.tone} size={desktop ? SIZE : SIZE_MOBILE} />
        <span className="sx-n">{v.short}</span>
      </button>
      {open && paneActive
        ? createPortal(
            desktop ? (
              <div
                ref={pop}
                className="sx-pop sx-pop-portal"
                role="dialog"
                aria-label={v.head}
                data-testid="session-pop"
                style={popStyle ?? { position: 'fixed', left: 8, top: 8, width: 376, zIndex: 'var(--z-modal)' as unknown as number, visibility: 'hidden' }}
              >
                <PanelBody v={v} eng={eng} mobile={false} onClose={close} />
              </div>
            ) : (
              <div
                className="sx-scrim"
                role="presentation"
                data-testid="session-scrim"
                onClick={(e: React.MouseEvent) => {
                  if (e.target === e.currentTarget) close();
                }}
              >
                <div
                  ref={pop}
                  className="sx-sheet"
                  role="dialog"
                  aria-modal="true"
                  aria-label={v.head}
                  data-testid="session-pop"
                >
                  <PanelBody v={v} eng={eng} mobile onClose={close} />
                </div>
              </div>
            ),
            portalRoot(),
          )
        : null}
    </div>
  );
};
