import React from 'react';
import { Link } from 'react-router-dom';
import type { SettingsAbout } from '@shared/api.interface';
import { codeParts } from '../about';
import { PLUGINS_TO } from '../plugins';

/** 一行说明，里面的参数名放等宽字（不混进标题） */
const Line: React.FC<{ text: string }> = ({ text }) => (
  <>{codeParts(text).map((p, i) => (p.code ? <code key={i} className="mono">{p.text}</code> : <React.Fragment key={i}>{p.text}</React.Fragment>))}</>
);

/**
 * 设置页「关于本机」（只读，/settings/about 及「更新与关于」下方折叠区）：
 * 只展示 4 项本机实时状态：主机名、可用与不可用运行环境（含原因）、运行环境托管状态、已启用扩展。
 * about 缺了（旧 Covey）写一句还没同步，不报错。
 */
export const AboutTab: React.FC<{ about: SettingsAbout | null; embedded?: boolean }> = ({ about, embedded }) => {
  if (!about) {
    return <p className="st-faint" data-testid="about-missing">这一页还没同步过来，稍后刷新，或升级 Covey 后就能在这里看。</p>;
  }
  return (
    <div className={embedded ? 'ab ab-embed' : 'ab'} data-testid="about">
      <section className="st-sec">
        <div className="st-list st-card">
          <div className="st-item" data-testid="about-host">
            <div className="st-item-t">
              <div className="st-item-l">主机名</div>
              <div className="st-item-d st-now mono">{about.host || '未读取'}</div>
            </div>
          </div>
          <div className="st-item" data-testid="about-harnesses">
            <div className="st-item-t">
              <div className="st-item-l">可用运行环境</div>
              <div className="st-item-d st-now">{about.harnesses.length ? about.harnesses.join('、') : '一个都没启用'}</div>
            </div>
          </div>
          {about.down.map(([name, why]) => (
            <div className="st-item ab-f off" key={name} data-testid="about-down">
              <div className="st-item-t">
                <div className="st-item-l">{name}</div>
                <div className="st-item-d"><Line text={`现在用不了：${why}`} /></div>
              </div>
            </div>
          ))}
          {about.hosting ? (
            <div className="st-item" data-testid="about-hosting">
              <div className="st-item-t">
                <div className="st-item-l">运行环境托管</div>
                <div className="st-item-d st-now">{about.hosting.summary}</div>
                {about.hosting.next ? <div className="st-item-d ab-sub"><Line text={about.hosting.next} /></div> : null}
              </div>
            </div>
          ) : null}
          <div className="st-item" data-testid="about-extensions">
            <div className="st-item-t">
              <div className="st-item-l">已启用扩展</div>
              <div className="st-item-d st-now">{about.extensions.length ? about.extensions.join('、') : '没有启用扩展'}</div>
            </div>
            <Link className="st-link" to={PLUGINS_TO}>管理插件</Link>
          </div>
        </div>
      </section>
    </div>
  );
};
