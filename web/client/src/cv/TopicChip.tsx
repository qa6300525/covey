import React, { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import type { TopicByNumberResponse } from '@shared/api.interface';
import { fetchTopicByNumber } from '@client/src/api/workbench';
import { useTopicKeyByNumber } from '@client/src/hooks/use-workbench';
import { topicColor } from './look.gen';
import { resolvedTopicPath, splitTopicText, topicChipHref } from './topicRef';
import './topic-chip.css';

/** 客户端按需解析缓存（避免同一老 T 号重复打接口；仅缓存命中结果，未命中允许后续重试） */
const resolvedPathCache = new Map<number, string>();

/** 判断点击是否落在了嵌套交互元素（链接/按钮/输入/T号胶囊）上，防止外层可点行拦截子链接 */
export function isInteractiveClickTarget(target: EventTarget | null, boundary?: HTMLElement | null): boolean {
  let el: HTMLElement | null = target instanceof HTMLElement ? target : null;
  while (el && el !== boundary) {
    const tag = el.tagName;
    if (tag === 'A' || tag === 'BUTTON' || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'LABEL') {
      return true;
    }
    if (el.getAttribute('role') === 'button' || el.getAttribute('role') === 'link' || el.classList.contains('t-chip')) {
      return true;
    }
    el = el.parentElement;
  }
  return false;
}

export interface TopicChipProps {
  number: number;
  topicKey?: string | null;
  title?: string;
  label?: string;
  code?: boolean;
  inferred?: boolean;
  autoLinked?: boolean;
  className?: string;
  onNavigate?: () => void;
}

export const TopicChip: React.FC<TopicChipProps> = ({
  number,
  topicKey,
  title,
  label,
  code = false,
  inferred = false,
  autoLinked = false,
  className,
  onNavigate,
}) => {
  const byNumber = useTopicKeyByNumber();
  const nav = useNavigate();
  const [busy, setBusy] = useState<boolean>(false);

  const knownKey: string | undefined = (topicKey && topicKey.trim()) || byNumber.get(number);
  const cachedPath: string | undefined = !knownKey ? resolvedPathCache.get(number) : undefined;
  const href: string = cachedPath || topicChipHref(number, knownKey);
  const isLegacy: boolean = !knownKey && !cachedPath;
  const numText: string = label || (number > 0 ? `T${number}` : '');
  const color: string = number > 0 ? topicColor(number) : 'var(--a1)';

  const handleClick = (e: React.MouseEvent<HTMLAnchorElement>): void => {
    e.stopPropagation();
    // 保留中键/修饰键新标签打开行为
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) {
      return;
    }
    onNavigate?.();
    if (!isLegacy || number < 1) return;
    // 老话题：先按需查一次 /api/topics/by-number/:number，命中直达目标页避免中转页闪烁；未命中或失败落到 /t/:number
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    void fetchTopicByNumber(number)
      .then((res: TopicByNumberResponse) => {
        if (res.found) {
          const dest = resolvedTopicPath(res);
          resolvedPathCache.set(number, dest);
          nav(dest);
        } else {
          nav(`/t/${number}`);
        }
      })
      .catch(() => {
        nav(`/t/${number}`);
      })
      .finally(() => {
        setBusy(false);
      });
  };

  const cls = [
    't-chip',
    code ? 'is-code' : '',
    isLegacy ? 'is-legacy' : '',
    inferred ? 'is-inferred' : '',
    busy ? 'is-busy' : '',
    className || '',
  ]
    .filter(Boolean)
    .join(' ');

  const tooltip = [
    numText,
    title || '',
    inferred ? '（文本推断）' : autoLinked ? '（自动关联）' : '',
    isLegacy ? '· 点击按话题号查找并跳转' : '· 点击打开话题',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <Link
      to={href}
      className={cls}
      title={tooltip}
      data-testid="topic-chip"
      data-topic-number={number > 0 ? String(number) : undefined}
      onClick={handleClick}
    >
      <span className="t-chip-dot" style={{ '--tc-c': color } as React.CSSProperties} aria-hidden="true" />
      {numText ? <span className="t-chip-num">{numText}</span> : null}
      {title ? <span className="t-chip-title">{title}</span> : null}
      {inferred ? <span className="t-chip-note">推断</span> : null}
    </Link>
  );
};

/** 将普通文本中的 T12 / T108 自动渲染为可点击的 TopicChip（跳过非法边界与时间戳）。
 * 注意：不要放入 <button> 或 <a> 内部，以免产生非法嵌套交互元素。 */
export const TopicText: React.FC<{ text?: string | null; disabled?: boolean }> = React.memo(({ text, disabled = false }) => {
  if (!text) return null;
  if (disabled) return <>{text}</>;
  const parts = splitTopicText(text);
  if (parts.length === 1 && parts[0].kind === 'text') return <>{text}</>;
  return (
    <>
      {parts.map((part, idx) =>
        part.kind === 'text' ? (
          <React.Fragment key={idx}>{part.value}</React.Fragment>
        ) : (
          <TopicChip key={`${part.number}-${idx}`} number={part.number} label={part.label} />
        ),
      )}
    </>
  );
});
