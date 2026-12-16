// 页面头 Head 和“最后同步”的灰点 SyncDot：从 Shell.tsx 挪出来（T86 体检 #21a），各页引它不再拖上整个外壳。
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { ArrowLeft, ChevronDown, Menu } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { ageMs } from '@client/src/lib/workbench-format';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { useTick } from './ui';
import { MarqueeTitle } from './MarqueeTitle';
import { setMenu } from './store';
import { useBack } from './navBack';
import { formatDocTitle, APP_FULL_NAME } from '../../../shared/brand';
import { setCoveyDocTitle } from './brandHead';

export const SyncDot: React.FC<{ at?: string | null }> = ({ at }) => {
  useTick(15000);
  const liveAt: string | null = useSyncedAt();
  const effectiveAt: string | null | undefined = liveAt ?? at;
  const age: number | null = ageMs(effectiveAt);
  const fresh: boolean = age !== null && age <= 180000;
  return <i className="sync" title={effectiveAt ? `最后同步 ${effectiveAt}` : '还没同步'} style={fresh ? undefined : { background: 'var(--stop)', animation: 'none' }} />;
};

/**
 * 页面头：电脑一行标题；手机是顶栏（汉堡或返回）。
 * 手机端：
 * - expand 或标题过长被省略号截断时，点击标题区可原地展开全文与副标题，再点或切页/按 Esc/弹键盘自动收起；
 * - 键盘弹起时顶栏由 52px 收矮至 44px；
 * - 返回键走 navBack 深链回退防呆，飞书深链直达点返回安全回到看板或上一级。
 */
export const Head: React.FC<{
  title: React.ReactNode;
  docTitle?: string;
  sub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
}> = ({ title, docTitle, sub, badge, right, back, tags, expand }) => {
  const desktop: boolean = useIsDesktop();
  const loc = useLocation();
  const goBack = useBack(back ?? '/board');
  const [full, setFull] = useState<boolean>(false);
  const [titleOverflow, setTitleOverflow] = useState<boolean>(false);
  const h1Ref = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const raw: string = (docTitle ?? (typeof title === 'string' ? title : '')).trim();
    setCoveyDocTitle(formatDocTitle(raw));
    return () => {
      setCoveyDocTitle(APP_FULL_NAME);
    };
  }, [title, docTitle]);

  // 路由切换或回到桌面态时自动收起已展开的长标题
  useEffect(() => {
    setFull(false);
  }, [loc.pathname, desktop]);

  // 检测手机端标题是否被单行省略号截断，决定是否启用点击展开全文
  useLayoutEffect(() => {
    if (desktop || full) return undefined;
    const el: HTMLHeadingElement | null = h1Ref.current;
    if (!el) return undefined;
    const check = (): void => {
      setTitleOverflow(el.scrollWidth > el.clientWidth + 1);
    };
    check();
    if (typeof ResizeObserver !== 'function') return undefined;
    const ro = new ResizeObserver(check);
    ro.observe(el);
    return () => ro.disconnect();
  }, [desktop, full, title, docTitle]);

  // 展开状态下按 Esc 或弹起软键盘时自动收起
  useEffect(() => {
    if (!full) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setFull(false);
    };
    const onKb = (e: Event): void => {
      const open: boolean = Boolean((e as CustomEvent<{ open?: boolean }>).detail?.open);
      if (open) setFull(false);
    };
    window.addEventListener('keydown', onKey);
    window.addEventListener('cv-kb', onKb);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('cv-kb', onKb);
    };
  }, [full]);

  if (desktop) {
    return (
      <div className="hd">
        <div className="ttl">
          <div className="l1">
            {tags}
            {typeof title === 'string' ? <MarqueeTitle text={title} as="h1" /> : <h1>{title}</h1>}
            {badge}
          </div>
          {sub ? <div className="goal">{sub}</div> : null}
        </div>
        <span className="sp" />
        {right}
      </div>
    );
  }

  const canExpand: boolean = Boolean((expand && sub) || titleOverflow || (back && sub));
  const toggleExpand = (): void => {
    if (!canExpand) return;
    setFull((v: boolean) => !v);
  };

  return (
    <div className={`mtop${canExpand && full ? ' open' : ''}`}>
      {back ? (
        <button type="button" className="ib" aria-label="返回" data-testid="mobile-head-back" onClick={goBack}>
          <ArrowLeft />
        </button>
      ) : (
        <button type="button" className="ib" aria-label="菜单" onClick={() => setMenu(true)}>
          <Menu />
        </button>
      )}
      <div
        className={`tt${canExpand ? ' tap' : ''}`}
        role={canExpand ? 'button' : undefined}
        tabIndex={canExpand ? 0 : undefined}
        aria-expanded={canExpand ? full : undefined}
        aria-label={canExpand ? (full ? '收起完整标题' : '展开完整标题') : undefined}
        data-testid={canExpand ? 'mobile-head-toggle' : undefined}
        onClick={canExpand ? toggleExpand : undefined}
        onKeyDown={canExpand ? (e: React.KeyboardEvent<HTMLDivElement>) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleExpand();
          }
        } : undefined}
      >
        <div className="mtop-tline">
          <h1 ref={h1Ref}>{title}</h1>
          {canExpand && !sub ? <ChevronDown className="msc" aria-hidden="true" /> : null}
        </div>
        {sub ? (
          <span className="ms">
            <span className="mst">{sub}</span>
            {canExpand ? <ChevronDown className="msc" aria-hidden="true" /> : null}
          </span>
        ) : null}
      </div>
      {badge}
      {right}
    </div>
  );
};
