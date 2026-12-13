import React, { useRef, useState } from 'react';

/** 截断标题悬停自动横向滚动播放完整内容（类似 Codex Desktop）；未截断时完全静止 */
export const MarqueeTitle: React.FC<{
  text: string;
  className?: string;
  as?: 'span' | 'h1';
}> = ({ text, className = '', as = 'span' }) => {
  const wrapRef = useRef<HTMLElement | null>(null);
  const innerRef = useRef<HTMLSpanElement | null>(null);
  const [anim, setAnim] = useState<{ dist: number; dur: number } | null>(null);

  const onEnter = (): void => {
    const wrap: HTMLElement | null = wrapRef.current;
    if (!wrap) return;
    const overflow: number = Math.ceil(wrap.scrollWidth - wrap.clientWidth);
    if (overflow > 3) {
      const dist: number = overflow + 18;
      const dur: number = Math.max(2.6, Math.min(14, dist / 36));
      setAnim({ dist, dur });
    } else if (anim) {
      setAnim(null);
    }
  };

  const onLeave = (): void => {
    if (anim) setAnim(null);
  };

  const style = anim
    ? ({ '--mq-dist': `-${anim.dist}px`, '--mq-dur': `${anim.dur.toFixed(2)}s` } as React.CSSProperties)
    : undefined;

  const cls = `mq ${className}${anim ? ' mq-run' : ''}`.trim();

  if (as === 'h1') {
    return (
      <h1
        ref={(el) => { wrapRef.current = el; }}
        className={cls}
        style={style}
        title={text}
        onMouseEnter={onEnter}
        onMouseLeave={onLeave}
      >
        <span ref={innerRef} className="mq-in">{text}</span>
      </h1>
    );
  }

  return (
    <span
      ref={(el) => { wrapRef.current = el; }}
      className={cls}
      style={style}
      onMouseEnter={onEnter}
      onMouseLeave={onLeave}
    >
      <span ref={innerRef} className="mq-in">{text}</span>
    </span>
  );
};
