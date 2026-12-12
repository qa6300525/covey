/** 页面头：电脑保持 44px 单层页头；手机二级纯净全屏页头采用 52px（键盘态收矮至 44px），左上一步返回消息大厅，中槽支持标题、副文与点按展开全名，右槽放操作钮。 */
import React, { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ChevronDown, ChevronLeft } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { formatDocTitle } from '@shared/brand';
import { setCoveyDocTitle } from './brandHead';
import { backStep } from './pageMotion';

/** 返回键：站内有上一页就后退（回到你来的那一页、那个滚动位置）；从链接直接打开的没有上一页，换成页面给的上一级 */
function goBack(nav: ReturnType<typeof useNavigate>, fallback: string): void {
  const step = backStep((window.history.state as { idx?: unknown } | null)?.idx, fallback);
  if ('delta' in step) nav(step.delta);
  else nav(step.to, { replace: true });
}

export const Head: React.FC<{
  title: React.ReactNode;
  sub?: React.ReactNode;
  /** 手机二级页头第二行副文（如完整状态步数、角色状态） */
  mSub?: React.ReactNode;
  /** 手机二级页头整块标题点按后展开的内容（完整标题、所属专项跳转等） */
  mExpand?: (close: () => void) => React.ReactNode;
  mExpandLabel?: string;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
  editing?: boolean;
}> = ({ title, sub, mSub, mExpand, mExpandLabel, badge, right, back, tags }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
  const loc = useLocation();
  const [open, setOpen] = useState<boolean>(false);

  useEffect(() => {
    setOpen(false);
  }, [loc.pathname, desktop]);

  useEffect(() => {
    if (typeof title === 'string') setCoveyDocTitle(formatDocTitle(title));
  }, [title]);

  useEffect(() => {
    if (!mExpand) setOpen(false);
  }, [mExpand]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  if (desktop) {
    return (
      <div className="hd">
        <div className="ttl">
          <div className="l1">
            {tags}
            <h1>{title}</h1>
            {badge}
          </div>
          {sub ? <div className="goal">{sub}</div> : null}
        </div>
        <span className="sp" />
        {right}
      </div>
    );
  }
  const hasConvSub: boolean = Boolean(mSub);
  const canExpand: boolean = Boolean(mExpand);
  const midContent: React.ReactNode = (
    <>
      <div className="m-conv-title-line">
        {tags}
        <h1 className="mtop-h1 m-conv-title">{title}</h1>
        {canExpand ? (
          <ChevronDown className={`m-conv-chev${open ? ' is-open' : ''}`} strokeWidth={1.8} aria-hidden="true" />
        ) : null}
      </div>
      {mSub ? <div className="m-conv-sub">{mSub}</div> : null}
    </>
  );
  return (
    <>
      <div className={`mtop${back ? ' m-hdr-conv' : ' top1'}${hasConvSub ? ' has-sub' : ''}`}>
        {back ? (
          <button
            type="button"
            className="ib m-back-btn"
            aria-label="返回"
            data-testid="back-to-lobby"
            onClick={() => goBack(nav, back)}
          >
            <ChevronLeft strokeWidth={1.6} aria-hidden="true" />
          </button>
        ) : null}
        {canExpand ? (
          <div className={`m-conv-hd-mid has-expand${open ? ' is-open' : ''}`}>
            <button
              type="button"
              className="m-conv-hd-btn"
              aria-expanded={open}
              aria-label={mExpandLabel || '展开完整标题与所属专项'}
              data-testid="mobile-head-toggle"
              onClick={() => setOpen((v: boolean) => !v)}
            />
            <div className="m-conv-hd-in">{midContent}</div>
          </div>
        ) : (
          <div className="m-conv-hd-mid">{midContent}</div>
        )}
        {badge || right ? (
          <div className="mtop-act m-hdr-right">
            {badge}
            {right}
          </div>
        ) : null}
      </div>
      {open && mExpand ? (
        <div className="m-conv-expand" data-testid="mobile-head-expand">
          {mExpand(() => setOpen(false))}
        </div>
      ) : null}
    </>
  );
};
