// 页面头 Head 和“最后同步”的灰点 SyncDot：从 Shell.tsx 挪出来（T86 体检 #21a），各页引它不再拖上整个外壳。
import React, { useEffect, useState } from 'react';
import { ArrowLeft, ChevronDown, Menu } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { ageMs } from '@client/src/lib/workbench-format';
import { useTick } from './ui';
import { MarqueeTitle } from './MarqueeTitle';
import { setMenu } from './store';
import { useBack } from './navBack';
import { formatDocTitle, APP_FULL_NAME } from '../../../shared/brand';
import { setCoveyDocTitle } from './brandHead';

export const SyncDot: React.FC<{ at: string | null | undefined }> = ({ at }) => {
  useTick(15000);
  const age: number | null = ageMs(at);
  const fresh: boolean = age !== null && age <= 180000;
  return <i className="sync" title={at ? `最后同步 ${at}` : '还没同步'} style={fresh ? undefined : { background: 'var(--stop)', animation: 'none' }} />;
};

/** 页面头：电脑一行标题；手机是顶栏（汉堡或返回）。expand：手机上点标题区把副标题（专项的目标）展开成几行，再点收起 */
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
  const goBack = useBack(back ?? '/');
  const [full, setFull] = useState<boolean>(false);
  useEffect(() => {
    const raw: string = (docTitle ?? (typeof title === 'string' ? title : '')).trim();
    setCoveyDocTitle(formatDocTitle(raw));
    return () => {
      setCoveyDocTitle(APP_FULL_NAME);
    };
  }, [title, docTitle]);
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
  const canExpand: boolean = !!expand && !!sub;
  return (
    <div className={`mtop${canExpand && full ? ' open' : ''}`}>
      {back ? (
        <a className="ib" role="button" aria-label="返回" onClick={goBack}>
          <ArrowLeft />
        </a>
      ) : (
        <a className="ib" role="button" aria-label="菜单" onClick={() => setMenu(true)}>
          <Menu />
        </a>
      )}
      <div
        className={`tt${canExpand ? ' tap' : ''}`}
        role={canExpand ? 'button' : undefined}
        aria-expanded={canExpand ? full : undefined}
        onClick={canExpand ? () => setFull(!full) : undefined}
      >
        <h1>{title}</h1>
        {sub ? (
          <span className="ms">
            <span className="mst">{sub}</span>
            {canExpand ? <ChevronDown className="msc" /> : null}
          </span>
        ) : null}
      </div>
      {badge}
      {right}
    </div>
  );
};
