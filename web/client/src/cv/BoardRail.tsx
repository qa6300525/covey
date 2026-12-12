import React from 'react';
import { Link } from 'react-router-dom';
import type { DeliveryItem, QuotaSource, SettingsDeviceRow, SettingsNodesPage, SnapshotTopic, StatsResponse } from '@shared/api.interface';
import { useQuota, useSettings, useSnapshot, useUsage } from '@client/src/hooks/use-workbench';
import { fmtTok, shortWhen } from './format';
import { sourceAlert } from './quota';
import { selectQuotaRowDisplay, selectQuotaSources, type SelectedQuotaGroup, type SelectedQuotaRow } from './quotaSelectors';
import { deliveryHead, deliveryState, machineRows, quotaGroups, resolveRailDeliveries, usageLine, type MachineRow, type Meter } from './railData';
import { TopicBadge } from './RoleAvatar';
import { useTick } from './ui';
import { canDo } from './webOps';
import { RevisitPanel } from './LaterBits';
import { BgCommandPanel } from './BgCommandBits';
import { DEVICES_AT, WORKSPACE_TO } from './pathsDevices';
import { pctText } from './deviceMonitor';
import { topicPath } from './topicsList';
import './boardrail.css';

/* 看板右栏：最近交付 → Covey 定时回看 → 机器 → 用量一行 → 额度。
 * 每块是一张浅底圆角卡，一事项一行，时刻和百分比右对齐成一列；颜色只给状态（已上线、偏紧、用完、吃紧），没数据的块整块不画。
 * 做法参考 Persona 的 Overview（Tasks in progress、Computers）和 Collie 的小本本（今日产物、下一条定时），见 docs/ui.md 5.2。 */

const Head: React.FC<{ title: string; sub?: string; to?: string; more?: string }> = ({ title, sub, to, more }) => (
  <h3 className="br-h">
    <b>{title}</b>
    {sub ? <span className="br-sub">{sub}</span> : null}
    {to ? <Link className="br-more" to={to}>{more ?? '全部'} ›</Link> : null}
  </h3>
);

/** 最近交付：近 24 小时每个话题最近做完的一轮，一行是 T 号和结论第一句，下一行状态（已上线、已合主干、几个产物）和时刻。
 * 点了去哪和看板的卡、行同一个算法（topicsList.ts topicPath）：负责人做的交付进专项的对话、管家的进大厅；
 * 快照里还没有这个话题（刚交付、快照没追上）时照普通话题走 */
const Deliveries: React.FC<{ st: StatsResponse | undefined }> = ({ st }) => {
  const d = st?.deliveries;
  const all: SnapshotTopic[] = useSnapshot().data?.topics ?? [];
  if (!d || !d.items.length) return null;
  const resolved = resolveRailDeliveries(d, all);
  return (
    <section className="br-card br-del" data-testid="rail-deliveries">
      <Head title="最近交付" sub={`24 小时 · ${resolved.topics} 个话题 · ${resolved.live} 个已上线`} />
      {resolved.items.slice(0, 6).map((it: DeliveryItem) => {
        const s = deliveryState(it);
        const chipClass = `br-chip short ${s.state}${s.held ? ' is-held' : ''}${s.measured === false ? ' is-unmeasured' : ''}`;
        return (
          <Link key={it.topic_key} className="br-drow" to={topicPath(all.find((t: SnapshotTopic) => t.key === it.topic_key) ?? { key: it.topic_key, kind: 'topic', project_key: null })} title={it.title}>
            <TopicBadge number={it.number} />
            <span className="br-dc">
              <span className="br-dh">{deliveryHead(it.head) || it.title}</span>
              <span className="br-d2">
                <span
                  className={chipClass}
                  title={s.tip || undefined}
                  aria-label={s.tip || s.text}
                  data-testid="rail-delivery-chip"
                  data-delivery-state={s.state}
                  data-held={s.held ? '1' : undefined}
                  data-measured={s.measured === false ? '0' : undefined}
                >
                  <i />{s.text}
                </span>
                {it.artifacts && s.state !== 'files' ? <span className="br-meta">{it.artifacts} 个产物</span> : null}
                <span className="br-time">{shortWhen(it.at)}</span>
              </span>
            </span>
          </Link>
        );
      })}
    </section>
  );
};

/** 机器：每台一行，点、名字、CPU · 内存 · 盘（80% 及以上标橙）；设置里有设备页（监控节点或 devices.json）才画 */
const Machines: React.FC = () => {
  const nodes = useSettings().data?.data?.nodes;
  const page = nodes && !('error' in nodes) ? (nodes as SettingsNodesPage) : null;
  const rows: MachineRow[] = machineRows(page?.rows as SettingsDeviceRow[] | undefined);
  if (!rows.length) return null;
  const up: number = rows.filter((r: MachineRow) => r.dot === 'ok' || r.dot === 'tight').length;
  return (
    <section className="br-card">
      <Head title="机器" sub={`${up}/${rows.length} 在线`} to={`${WORKSPACE_TO}?at=${DEVICES_AT}`} more="设备" />
      {rows.map((r: MachineRow) => (
        <div key={r.key} className="br-mrow">
          <span className={`br-dot ${r.dot}`} />
          <span className="br-mt">{r.title}</span>
          <span className="br-ms">
            {r.meters.length
              ? r.meters.map((m: Meter) => <span key={m.label} className={`br-m${m.hot ? ' hot' : ''}`}><em>{m.label}</em>{pctText(m.value)}</span>)
              : <span className="br-meta">{r.note}</span>}
          </span>
        </div>
      ))}
    </section>
  );
};

/** 额度：每个来源一组，组名和“k/n 能用”，下面每个号一行细条和剩余（偏紧红；用完、要重新登录直接写原因和恢复时刻）。
 *  和设置页「账号与额度」、侧栏胶囊同一份条目（同一个查询）；Covey 不认 quota_refresh 或没有来源时不画 */
const Quota: React.FC = () => {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const on: boolean = canDo(ops, 'quota_refresh');
  const q = useQuota(on);
  const now: number = useTick(30000);
  const sources: QuotaSource[] = selectQuotaSources(ops, q.data);
  if (!sources.length) return null;
  return (
    <section className="br-card">
      <Head title="额度" to="/settings/quota" more="明细" />
      {sources.map((s: QuotaSource) => {
        const alert: string = sourceAlert(s, now);
        return (
          <div key={s.id} className="br-qs">
            <div className="br-qsh"><b>{s.title}</b>{s.total ? <span>{s.usable}/{s.total} 可用</span> : null}</div>
            {alert ? <div className="br-qalert">{alert}</div> : null}
            {quotaGroups(s, now).map((g: SelectedQuotaGroup) => {
              const items: React.ReactNode = g.rows.map((r: SelectedQuotaRow) => {
                const view = selectQuotaRowDisplay(r);
                return (
                  <div key={r.key} className={`br-q ${r.tone}`} title={view.tip}>
                    <span className="br-qn">{r.name}</span>
                    <span className="br-qb"><i style={{ width: view.barWidth }} /></span>
                    <span className="br-qr">{view.rightText}</span>
                  </div>
                );
              });
              if (!g.account) return <React.Fragment key={g.key}>{items}</React.Fragment>;
              return (
                <div key={g.key} className="br-qg" data-testid="board-quota-group">
                  <div className="br-qah" title={g.account}>{g.account}</div>
                  {items}
                </div>
              );
            })}
          </div>
        );
      })}
    </section>
  );
};

/** 用量一行：本周、今天的 token 和近 7 天的小柱，点了去设置里的「用量」（T1001） */
const Usage: React.FC = () => {
  const { data: u } = useUsage();
  const line = usageLine(u);
  if (!line) return null;
  return (
    <Link className="br-card br-use" to="/settings/usage">
      <span><b>{fmtTok(line.week)}</b>本周</span>
      <span><b>{fmtTok(line.today)}</b>今天</span>
      <span className="br-spark" aria-hidden="true">{line.bars.map((v: number, i: number) => <i key={i} style={{ height: `${Math.max(2, Math.round(v * 18))}px` }} />)}</span>
      <span className="br-more">用量 ›</span>
    </Link>
  );
};

/** 右栏各块数据彼此独立：每个子面板自带空值守卫，数据到达立即各自呈现，不再互相阻塞等待 */
export const BoardRail: React.FC<{ st: StatsResponse | undefined; topics: SnapshotTopic[] }> = ({ st, topics }) => (
  <>
    <Deliveries st={st} />
    <BgCommandPanel topics={topics} />
    <RevisitPanel topics={topics} />
    <Machines />
    <Usage />
    <Quota />
  </>
);
