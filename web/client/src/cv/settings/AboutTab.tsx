import React from 'react';
import { Link } from 'react-router-dom';
import type { SettingsAbout, SettingsWorkerHealth } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { codeParts, degradedWorkersOf, workerHealthLine } from '../about';
import { PLUGINS_TO } from '../plugins';
import { RunningDiagSection } from '../StuckBanner';

/** 一行说明，里面的参数名放等宽字（不混进标题） */
const Line: React.FC<{ text: string }> = ({ text }) => (
  <>{codeParts(text).map((p, i) => (p.code ? <code key={i} className="mono">{p.text}</code> : <React.Fragment key={i}>{p.text}</React.Fragment>))}</>
);

function fmtKb(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

/**
 * 设置页「关于本机」（只读，/settings/about 及「更新与关于」下方折叠区）：
 * 展示本机实时状态（主机名、运行环境、托管状态、已启用扩展）与 W50 诊断信息（后台服务健康、专项记忆水位、运行中任务诊断）。
 * about 缺了（旧 Covey）写一句还没同步，不报错。
 */
export const AboutTab: React.FC<{
  about: SettingsAbout | null;
  workerHealth?: readonly SettingsWorkerHealth[];
  embedded?: boolean;
}> = ({ about, workerHealth, embedded }) => {
  const settingsWorkerHealth = useSettings().data?.data?.worker_health;
  if (!about) {
    return <p className="st-faint" data-testid="about-missing">这一页还没同步过来，稍后刷新，或升级 Covey 后就能在这里看。</p>;
  }
  const degraded = degradedWorkersOf(workerHealth ?? settingsWorkerHealth);
  const pm = about.project_memory;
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
          <div className="st-item" data-testid="about-worker-health">
            <div className="st-item-t">
              <div className="st-item-l">后台服务健康</div>
              {degraded.length === 0 ? (
                <div className="st-item-d st-now">运行正常（无退避重试中的后台服务）</div>
              ) : (
                <ul className="wh-list" data-testid="about-worker-health-list">
                  {degraded.map((w) => (
                    <li key={w.name}>
                      <span className="wh-name">{w.name}</span>：{workerHealthLine(w)}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          {pm ? (
            <div className="st-item" data-testid="about-project-memory">
              <div className="st-item-t">
                <div className="st-item-l">专项记忆水位（只读诊断）</div>
                <div className="st-item-d st-now">
                  共扫描 {pm.scanned} 个专项：活跃超水位 {pm.over_waterline_count} 个（阈值 &gt;{pm.thresholds.active_entries} 条），待归档 {pm.needs_archive_count} 个（已结项或暂停 ≥{pm.thresholds.paused_days} 天）。
                </div>
                {pm.over_waterline.length > 0 ? (
                  <ul className="pm-list" data-testid="about-pm-over">
                    {pm.over_waterline.map((item) => (
                      <li key={`over:${item.project_id}`} className="pm-row">
                        <Link className="st-link" to={`/projects/${encodeURIComponent(item.project_id)}/memory`}>
                          {item.name}
                        </Link>
                        <span className="pm-row-meta">
                          {item.active_entries} / {item.limit ?? pm.thresholds.active_entries} 条
                          {item.bytes ? ` · ${fmtKb(item.bytes)}` : ''}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
                {pm.needs_archive.length > 0 ? (
                  <ul className="pm-list" data-testid="about-pm-archive">
                    {pm.needs_archive.map((item) => (
                      <li key={`arch:${item.project_id}`} className="pm-row">
                        <Link className="st-link" to={`/projects/${encodeURIComponent(item.project_id)}/memory`}>
                          {item.name}
                        </Link>
                        <span className="pm-row-meta">
                          {item.reason === 'done' ? '已结项未归档' : `已暂停 ${item.idle_days} 天未归档`} · {item.active_entries} 条
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            </div>
          ) : null}
          <RunningDiagSection />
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
