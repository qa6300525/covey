import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { SnapshotTopic } from '@shared/api.interface';
import { healthView, type HealthRow, type HealthView, type RingTone } from './sessionHealth';
import { engineText } from './lib';
import { useTick } from './ui';
import './session.css';

const SIZE = 16;
const STROKE = 2.4;

/** 上下文圆环：满一圈是压缩线或新开线；颜色按 sessionHealth.ts 的 tone（灰、靛、靛加点、在做的蓝；刚压过只画底环） */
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
      {tone === 'due' ? <circle className="sx-dot" cx={size - 2.6} cy={2.6} r={2.6} /> : null}
    </svg>
  );
};

const Row: React.FC<{ row: HealthRow }> = ({ row }) => (
  <div className="sx-r">
    <b>{row.label}</b>
    <span className="sx-v">
      {row.text}
      {row.aside ? <em className="sx-aside">{row.aside}</em> : null}
      {row.sub ? <span className="sx-s">{row.sub}</span> : null}
    </span>
  </div>
);

/**
 * 会话体检（数据约定 v47，主人在三版样张里选的 A）：管家页和专项「对话」头部一颗胶囊，圆环加用了多少；
 * 点开一行一项：上下文、压缩、会话、下一轮。Covey 没推 session（旧版本、还没跑过一轮）时不画。
 */
export const SessionChip: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const [open, setOpen] = useState<boolean>(false);
  const box = useRef<HTMLDivElement>(null);
  // “今天 11:22”“明天 11:43 后”跟着钟走：一分钟重算一次就够
  const now: number = useTick(60_000);
  const close = useCallback(() => setOpen(false), []);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent): void => {
      if (!box.current?.contains(e.target as Node)) close();
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open, close]);
  const v: HealthView | null = topic ? healthView(topic, now) : null;
  if (!v) return null;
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
        <SessionRing pct={v.pct} tone={v.tone} />
        <span className="sx-n">{v.short}</span>
      </button>
      {open ? (
        <div className="sx-pop" role="dialog" aria-label={v.head} data-testid="session-pop">
          <div className="sx-h">
            {v.head}
            {topic && engineText(topic) ? <small>{engineText(topic)}</small> : null}
          </div>
          <div className="sx-rows">
            {v.rows.map((row: HealthRow) => (
              <Row key={row.label} row={row} />
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
};
