/**
 * 徽标三样：颜色只说状态、只占小面积（规格书第二节）。
 *
 * - Badge：淡底小胶囊，12px 字。tone 只有 neutral / brand / ok / warn / err；数字是 0 时自动降成灰（count={0}）。
 *     <Badge tone="warn">等你</Badge>  <Badge count={unread} tone="err" />
 * - StatusBadge：22px 实心圆徽标（绿勾、红叉、橙点、在做的转圈），状态一变轻轻弹出一次（不回弹，动效 4）。
 *     <StatusBadge status="done" />  <StatusBadge status="failed" onRetry={retry} />
 * - TopicTag：轻彩 T 号，话题身份色的淡底同色相字（与飞书卡片一题一色），只用在看板、页头、动态、最近交付和 Ctrl+K，
 *   侧栏不放。
 *     <TopicTag number={1960} />
 */
import * as React from 'react';
import { Check, Loader2, RotateCw, X } from 'lucide-react';
import { cva, type VariantProps } from 'class-variance-authority';
import { topicIndex } from '@client/src/cv/look.gen';
import { cn } from './cn';
import { countText, prefersReducedMotion } from './logic';
import './ui.css';

export const badgeVariants = cva(
  'inline-flex h-5 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 text-[12px] font-medium leading-none tabular-nums [&_svg]:size-3',
  {
    variants: {
      tone: {
        neutral: 'bg-hover-2 text-ink-2',
        brand: 'bg-brand-tint text-brand-ink',
        ok: 'bg-ok-tint text-ok-ink',
        warn: 'bg-warn-tint text-warn-ink',
        err: 'bg-err-tint text-err-ink',
      },
    },
    defaultVariants: { tone: 'neutral' },
  },
);

export type BadgeProps = React.ComponentProps<'span'> &
  VariantProps<typeof badgeVariants> & {
    /** 计数：给了就显示数字（超过 99 写 99+），是 0 时颜色降成灰 */
    count?: number;
  };

export function Badge({ className, tone, count, children, ...props }: BadgeProps): React.ReactElement {
  const quiet: boolean = count === 0;
  return (
    <span data-slot="badge" className={cn(badgeVariants({ tone: quiet ? 'neutral' : tone }), className)} {...props}>
      {count === undefined ? children : countText(count)}
    </span>
  );
}

export type Status = 'done' | 'failed' | 'waiting' | 'running' | 'idle';

const STATUS_WORD: Record<Status, string> = { done: '完成', failed: '出错', waiting: '等你', running: '在做', idle: '没开始' };

export interface StatusBadgeProps {
  status: Status;
  /** 出错时点它重试：徽标变成重试钮，按下后转圈直到 status 变了 */
  onRetry?: () => void;
  /** 读屏读的字，默认是状态词 */
  label?: string;
  className?: string;
}

/** 22px 圆徽标：只在挂载后 status 真正变了才轻弹一次，初挂、重挂和保活页切回都不跳动，播完即摘掉 .ui-pop */
export function StatusBadge({ status, onRetry, label, className }: StatusBadgeProps): React.ReactElement {
  const [prevStatus, setPrevStatus] = React.useState<Status>(status);
  const [popSeq, setPopSeq] = React.useState<number>(0);
  const [popping, setPopping] = React.useState<boolean>(false);
  const [retrying, setRetrying] = React.useState<boolean>(false);
  if (prevStatus !== status) {
    setPrevStatus(status);
    setRetrying(false);
    if (!prefersReducedMotion()) {
      setPopSeq((n: number) => n + 1);
      setPopping(true);
    }
  }
  React.useEffect(() => {
    if (!popping) return undefined;
    const id: number = window.setTimeout(() => setPopping(false), 360);
    return () => window.clearTimeout(id);
  }, [popping, popSeq]);
  const word: string = label ?? STATUS_WORD[status];
  const shell = cn(
    popping && 'ui-pop',
    'inline-flex size-[22px] shrink-0 items-center justify-center rounded-full [&_svg]:size-3.5',
  );
  if (status === 'failed' && onRetry) {
    return (
      <button
        key={popSeq}
        type="button"
        aria-label={retrying ? '正在重试' : `${word}，点一下重试`}
        disabled={retrying}
        onAnimationEnd={() => setPopping(false)}
        onClick={() => {
          setRetrying(true);
          onRetry();
        }}
        className={cn(shell, 'ui-focus ui-hit cursor-pointer border-0 bg-err text-brand-fg disabled:cursor-default', className)}
      >
        {retrying ? <RotateCw className="ui-spin" /> : <X strokeWidth={2.5} />}
      </button>
    );
  }
  const look: Record<Status, string> = {
    done: 'bg-ok text-brand-fg',
    failed: 'bg-err text-brand-fg',
    waiting: 'bg-warn-tint text-warn',
    running: 'bg-brand-tint text-brand-ink',
    idle: 'bg-hover-2 text-ink-3',
  };
  return (
    <span
      key={popSeq}
      role="img"
      aria-label={word}
      onAnimationEnd={() => setPopping(false)}
      className={cn(shell, look[status], className)}
    >
      {status === 'done' ? <Check strokeWidth={2.5} /> : null}
      {status === 'failed' ? <X strokeWidth={2.5} /> : null}
      {status === 'running' ? <Loader2 className="ui-spin" /> : null}
      {status === 'waiting' || status === 'idle' ? <span className="size-2 rounded-full bg-current" /> : null}
    </span>
  );
}

export interface TopicTagProps extends React.ComponentProps<'span'> {
  /** 话题的 T 号数字；没有号码时显示成灰色 */
  number: number | null | undefined;
}

/** 轻彩 T 号：等宽数字，淡底同色相字；色号与 look.gen.ts topicIndex、core/look.py topic_color 一致 */
export function TopicTag({ number, className, style, ...props }: TopicTagProps): React.ReactElement {
  const i: number = topicIndex(number);
  const tint: React.CSSProperties = i < 0 ? {} : { backgroundColor: `var(--ui-tid-${i}-bg)`, color: `var(--ui-tid-${i}-fg)` };
  return (
    <span
      data-slot="topic-tag"
      className={cn(
        'inline-flex h-5 shrink-0 items-center rounded-chip bg-hover-2 px-1.5 font-mono text-[12px] font-medium leading-none text-ink-3 tabular-nums',
        className,
      )}
      style={{ ...tint, ...style }}
      {...props}
    >
      T{number ?? '—'}
    </span>
  );
}
