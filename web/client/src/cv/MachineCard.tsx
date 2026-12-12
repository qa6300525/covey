import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, Plus } from 'lucide-react';
import type { HomeFiles, SettingsDeviceRow, SettingsNodesPage, SettingsReposPage } from '@shared/api.interface';
import { Confirm, Receipt, type Ops, type Phase } from './settingsOps';
import { ago } from './topicText';
import * as DV from './devicesPage';
import * as DM from './deviceMonitor';
import * as W from './workspace';
import { DeviceMonitor } from './DeviceMonitor.tsx';
import { PathAdd, PathRow, Prunable } from './PathRows';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { copyText } from '@client/src/lib/clipboard';
import { Sheet } from './m/Sheet';
import './m/board-settings.css';

/* 工作空间「本机与设备」的一台机器一张卡（B2，DESIGN 3.5）：机器头（状态点、名字、别名、运行 Covey / 只读 / 可写、用途，右边只读 / 可写切换、
   检查连接、安装监控节点、改、移除；手机上操作换到第二行）→ 一行事实（本机：主目录在这台机器上 · 监控更新于几分钟前；设备：ssh、连得上没有、上次体检，
   体检没过整行标红；手机上 ssh 那串常常带 -F 配置文件路径、一折好几行，收成一颗「ssh 地址」，点开底部弹层看全、一键复制）→ T1007 的监控图原样（DeviceMonitor；没装监控是一行灰底和「安装监控节点」）→ 这台上的常用路径（超过 8 条收起、
   已冻结的折成一行，「＋ 添加路径」）→ 本机卡底部可清理的 worktree。不在设备名单里的常用路径单列一张橙头卡。 */

/** 监控图看近 1 小时还是近 24 小时：记在这台浏览器上（键沿用 T1007 的 cv.devices.range） */
export function useRange(): [DM.Range, (r: DM.Range) => void] {
  const [range, set] = useState<DM.Range>(() => {
    try {
      const kept: string | null = window.localStorage.getItem(DM.RANGE_KEY);
      return DM.isRange(kept) ? kept : 'h1';
    } catch {
      return 'h1';
    }
  });
  const pick = (r: DM.Range): void => {
    set(r);
    try { window.localStorage.setItem(DM.RANGE_KEY, r); } catch { /* 存不下就只管这一次 */ }
  };
  return [range, pick];
}

export const RangeSwitch: React.FC<{ range: DM.Range; onPick: (r: DM.Range) => void }> = ({ range, onPick }) => (
  <div className="st-opts dv-access ws-rng" role="radiogroup" aria-label="监控图的时间范围">
    {DM.RANGES.map((x) => (
      <button key={x.key} type="button" role="radio" aria-checked={range === x.key} className={`st-opt sm${range === x.key ? ' on' : ''}`} onClick={() => onPick(x.key)}>{x.label}</button>
    ))}
  </div>
);

const AccessSwitch: React.FC<{ r: SettingsDeviceRow; ops: Ops }> = ({ r, ops }) => {
  const id = `device:access:${r.alias}`;
  const s: Phase | undefined = ops.st[id];
  const [want, setWant] = useState<DV.Access | null>(null);
  useEffect(() => setWant(null), [r.access]);
  const cur: string = want !== null && s?.phase !== 'failed' ? want : r.access;
  return (
    <div className="st-opts dv-access" role="radiogroup" aria-label={`${r.title} 可写还是只读`}>
      {(['read', 'write'] as DV.Access[]).map((a: DV.Access) => (
        <button key={a} type="button" role="radio" aria-checked={cur === a} disabled={s?.phase === 'saving'} className={`st-opt sm${cur === a ? ' on' : ''}`}
          onClick={() => { if (cur === a) return; setWant(a); void ops.run(id, DV.accessPayload(r, a)); }}>{DV.accessText(a)}</button>
      ))}
    </div>
  );
};

export interface MachineCtx {
  ops: Ops;
  now: number;
  range: DM.Range;
  rangeSwitch?: React.ReactNode;
  repos: SettingsReposPage | null;
  canNode: boolean;
  focusPath: string;
  focusDevice: string;
  peeks: HomeFiles['peek'];
  peekSt: Record<string, Phase>;
  onPeek: (name: string) => void;
}

/** 手机上的「ssh 地址」：底部弹层里整串照原样（等宽、能折行），主按钮「复制」贴左 */
const SshSheet: React.FC<{ title: string; ssh: string; onClose: () => void }> = ({ title, ssh, onClose }) => {
  const [done, setDone] = useState<boolean>(false);
  const cmd: string = `ssh ${ssh}`;
  return (
    <Sheet open onClose={onClose} title={`连接 ${title}`} foot={{ primary: { label: done ? '已复制' : '复制', onClick: () => void copyText(cmd, { readonly: true }).then((ok: boolean) => setDone(ok)) }, cancel: '关闭' }}>
      <pre className="ws-sshcmd" data-testid="machine-ssh-full">{cmd}</pre>
      <p className="ws-hint">在 Covey 所在的机器上用这一串连过去；改地址点右上角「编辑」</p>
    </Sheet>
  );
};

export const MachineCard: React.FC<{ m: W.Machine; c: MachineCtx }> = ({ m, c }) => {
  const { ops, now } = c;
  const r: SettingsDeviceRow | null = m.row;
  const desktop: boolean = useIsDesktop();
  const [sshOpen, setSshOpen] = useState<boolean>(false);
  const [ask, setAsk] = useState<boolean>(false);
  const [edit, setEdit] = useState<boolean>(false);
  const [adding, setAdding] = useState<boolean>(false);
  const [open, setOpen] = useState<boolean>(false);
  const [frozenOpen, setFrozenOpen] = useState<boolean>(false);
  const [chartsOpen, setChartsOpen] = useState<boolean>(false);
  const [d, setD] = useState<DV.EditDraft>(r ? DV.editDraftOf(r) : { title: '', note: '', ssh: '' });
  const alias: string = r?.alias ?? m.alias;
  const cid = `device:check:${alias}`;
  const sid = `device:set:${alias}`;
  const rid = `device:rm:${alias}`;
  const nid = `device:node:${alias}`;
  const charted: boolean = !!r && DM.showMonitor(r);
  const check = r ? DV.checkLine(r, now, ago) : { text: '', bad: false };
  // 手机上 ssh 那串不写进这一行（点「ssh 地址」看），只留连得上没有、监控和上次体检
  const sshHere: boolean = !desktop && !!r?.runs && !!r.ssh;
  const link: string = r ? (sshHere ? r.link?.text ?? '' : DV.linkLine(r)) : '';
  const facts: string = m.local ? W.localFacts(r, now, ago) : r ? [link, DV.nodeLine(r, charted), check.bad ? '' : check.text].filter(Boolean).join(' · ') : '';
  const payload = r ? DV.deviceSetPayload(r, d) : null;
  const removable: boolean = !!r && !r.local && (r.listed || !!r.node);
  const fold: W.Folded = W.foldPaths(m.paths, { open, frozenOpen, focus: c.focusPath });
  const key: string = m.row?.alias || m.alias || 'local';
  const hit: boolean = !!c.focusDevice && !m.orphan && c.focusDevice === key;
  const save = (): void => {
    if (!payload) return;
    setEdit(false);
    void ops.run(sid, payload);
  };
  // 远端设备右侧已有「只读/可写」开关时，不再在标题旁重复画「只读」「可写」标签
  const rawTags: string[] = m.local ? ['运行 Covey'] : r ? DV.rowTags(r) : [];
  const tags: string[] = !m.local && r?.listed && !edit && !ask
    ? rawTags.filter((t: string) => t !== '可写' && t !== '只读')
    : rawTags;
  return (
    <div className={`ws-mach${m.orphan ? ' orphan' : ''}${hit ? ' pd-hit' : ''}`} id={m.orphan ? 'ws-mach-orphan' : W.machineId(key)} data-testid={m.local ? 'machine-local' : m.orphan ? 'machine-orphan' : 'machine'}>
      <div className="ws-mh">
        {m.orphan ? null : <i className={`st-dot ${r ? (DV.busy(r) ? 'busy' : DV.rowDot(r)) : 'never'}`} aria-hidden="true" />}
        <b className="rp-name">{m.title}</b>
        {r && r.title !== r.alias && !m.local ? <span className="st-faint dv-alias">{r.alias}</span> : null}
        {tags.map((t: string) => <span key={t} className={`pill ${t === '可写' || t === '运行 Covey' ? 'tone-result' : 'tone-queued'}`}>{t}</span>)}
        {r?.note ? <span className="rp-note ws-mnote">{r.note}</span> : null}
        {m.orphan ? <span className="ws-mnote">这些路径所在的设备不在设备名单里，可以把设备加回名单，或移除这些路径</span> : null}
        {r && !m.local && !edit && !ask ? (
          <div className="ws-macts">
            {r.listed ? <AccessSwitch r={r} ops={ops} /> : null}
            {r.listed && r.runs ? <button type="button" className="st-link" disabled={DV.busy(r) || ops.st[cid]?.phase === 'saving'} onClick={() => void ops.run(cid, { what: 'device_check', alias: r.alias })}>检查连接</button> : null}
            {r.listed ? <button type="button" className="st-link" onClick={() => { setD(DV.editDraftOf(r)); setEdit(true); }}>编辑</button> : null}
            {removable ? <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button> : null}
          </div>
        ) : null}
      </div>
      {sshHere ? (
        <div className="ws-mm ws-mssh">
          <span>{facts}</span>
          <button type="button" className="ws-sshb" onClick={() => setSshOpen(true)} data-testid="machine-ssh">ssh 地址</button>
        </div>
      ) : facts ? <div className="ws-mm">{facts}</div> : null}
      {sshOpen && r ? <SshSheet title={m.title} ssh={r.ssh} onClose={() => setSshOpen(false)} /> : null}
      {check.bad ? <div className="ws-mm bad">{check.text}</div> : null}
      {edit && r ? (
        <div className="rp-edit ws-medit">
          <div className="rp-f">
            <input className="st-in-t" value={d.title} maxLength={DV.TITLE_MAX} placeholder="显示名" aria-label="显示名" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, title: e.target.value })} />
            <input className="st-in-t" value={d.note} maxLength={DV.NOTE_MAX} placeholder="用途（一行）" aria-label="用途" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })} />
          </div>
          {r.runs ? (
            <div className="rp-f">
              <input className="st-in-t" value={d.ssh} maxLength={DV.SSH_MAX} placeholder="ssh 地址，如 me@host -p 22" aria-label="ssh 地址" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, ssh: e.target.value })} />
            </div>
          ) : null}
          <div className="rp-f">
            <button type="button" className="btn pri sm" disabled={!payload} onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
          </div>
        </div>
      ) : null}
      {ask && r ? (
        <div className="ws-medit">
          <Confirm text={DV.removeAsk(r)} ok="确认移除" busy={ops.st[rid]?.phase === 'saving'} onOk={() => { setAsk(false); void ops.run(rid, { what: 'device_remove', alias: r.alias }); }} onNo={() => setAsk(false)} />
        </div>
      ) : null}
      {r?.checking?.state === 'done' && r.checking.message ? <div className="ws-mm">{r.checking.message}</div> : null}
      <div className="ws-rcs">
        <Receipt s={ops.st[cid]} />
        <Receipt s={ops.st[sid]} />
        <Receipt s={ops.st[rid]} />
        <Receipt s={ops.st[nid]} />
        <Receipt s={ops.st[`device:access:${alias}`]} />
      </div>
      {m.orphan ? null : charted && r ? (
        <>
          <div className="ws-metrics-row" data-testid="machine-metrics-row">
            {DM.METRICS.map((mt) => {
              const val: number | null = DM.valueOf(r.node?.now ?? null, mt.key);
              const tight: boolean = r.node?.dot !== 'down' && DM.tight(mt.key, val);
              return (
                <span key={mt.key} className={`ws-metric-chip${tight ? ' tight' : ''}`}>
                  <span>{mt.label}</span>
                  <span>{DM.pctText(val)}</span>
                </span>
              );
            })}
            <button
              type="button"
              className="st-link ws-end"
              aria-expanded={chartsOpen}
              onClick={() => setChartsOpen((v: boolean) => !v)}
              data-testid="machine-monitor-toggle"
            >
              {chartsOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              {chartsOpen ? '收起趋势图' : '展开趋势图'}
            </button>
          </div>
          {chartsOpen && c.rangeSwitch ? <div className="ws-mon-bar">{c.rangeSwitch}</div> : null}
          {chartsOpen ? <div className="ws-mon"><DeviceMonitor r={r} range={c.range} now={now} /></div> : null}
        </>
      ) : (
        <div className="ws-nomon" data-testid="machine-no-monitor">
          <span>{W.NO_MONITOR}</span>
          {r && DV.canInstallNode(r, c.canNode) ? <button type="button" className="st-link" disabled={ops.st[nid]?.phase === 'saving'} onClick={() => void ops.run(nid, DV.nodeAddPayload(r))}>安装监控节点</button> : null}
        </div>
      )}
      {c.repos ? (
        <>
          <div className="ws-ph">
            <span>{W.pathsTitle(m, m.paths.length)}</span>
            {m.orphan ? null : <button type="button" className="st-link" onClick={() => setAdding(true)} data-testid="path-add-open"><Plus aria-hidden="true" />添加路径</button>}
          </div>
          {fold.shown.map((it) => (
            <PathRow key={it.name} it={it} ops={ops} now={now} hit={c.focusPath === it.name} peek={c.peeks?.[it.name]} peekState={c.peekSt[it.name]} onPeek={c.onPeek} />
          ))}
          {fold.hidden ? <button type="button" className="ws-fold" onClick={() => setOpen(true)} data-testid="machine-more"><ChevronRight aria-hidden="true" />展开其余 {fold.hidden} 条</button> : null}
          {open && m.paths.filter((p) => p.status !== 'frozen').length > W.FOLD_AT ? <button type="button" className="ws-fold" onClick={() => setOpen(false)}>收起</button> : null}
          {fold.frozen.length ? (
            <button type="button" className="ws-fold" onClick={() => setFrozenOpen(true)} data-testid="machine-frozen">
              <ChevronRight aria-hidden="true" />另有 {fold.frozen.length} 条已冻结：{fold.frozen.map((p) => p.name).join('、')}
            </button>
          ) : null}
          {!m.paths.length ? <div className="ws-empty">{W.EMPTY_PATHS}</div> : null}
          {adding ? <PathAdd ops={ops} device={m.local ? '' : m.alias} devices={c.repos.devices} onClose={() => setAdding(false)} /> : null}
          {m.local ? <Prunable p={c.repos} ops={ops} /> : null}
        </>
      ) : null}
    </div>
  );
};

/** 加一台设备（v46：devices.json，填了 ssh 先体检、默认只读；旧 Covey：经 ssh 装监控节点）：块尾展开 */
export const DeviceAdd: React.FC<{ p: SettingsNodesPage | null; ops: Ops; onClose: () => void }> = ({ p, ops, onClose }) => {
  // compat(v46 之前的设备页，L6)：没推 rows 的旧 Covey 照旧画节点列表、经 ssh 装监控节点；retire when 在用的 Covey 都报到 ≥ v46（版本握手），再预告一个版本后删
  const v46: boolean = !p || DV.hasRows(p);
  const [d, setD] = useState<DV.DeviceDraft>(DV.emptyDraft());
  const id: string = v46 ? 'device:add' : 'node:add';
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  const bad: boolean = !!d.name && !DV.NAME.test(d.name);
  const payload: Record<string, unknown> | null = v46
    ? DV.deviceAddPayload(d)
    : DV.NAME.test(d.name) && d.ssh.trim() ? { what: 'node_add', name: d.name, title: d.title.trim(), ssh: d.ssh.trim() } : null;
  const send = (): void => {
    if (!payload || busy) return;
    void ops.run(id, payload);
    setD(DV.emptyDraft());
  };
  return (
    <div className="st-form pd-form" data-testid="device-add">
      <label className="st-fl">别名<input className="st-in-t" value={d.name} maxLength={24} disabled={busy} autoFocus placeholder="小写字母开头，如 buildbox" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, name: e.target.value.trim() })} /></label>
      <label className="st-fl">显示名<input className="st-in-t" value={d.title} maxLength={DV.TITLE_MAX} disabled={busy} placeholder="可不填" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, title: e.target.value })} /></label>
      <label className="st-fl">ssh 地址<input className="st-in-t" value={d.ssh} maxLength={DV.SSH_MAX} disabled={busy} placeholder={v46 ? '~/.ssh/config 的别名或 user@host -p 22；可不填' : 'user@host -p 22'} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, ssh: e.target.value })} /></label>
      {v46 ? (
        <>
          <label className="st-fl">用途<input className="st-in-t" value={d.note} maxLength={DV.NOTE_MAX} disabled={busy} placeholder="一行，可不填" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })} /></label>
          <div className="st-fl dv-fl">读写
            <div className="st-opts dv-access" role="radiogroup" aria-label="新设备可写还是只读">
              {(['read', 'write'] as DV.Access[]).map((a: DV.Access) => (
                <button key={a} type="button" role="radio" aria-checked={d.access === a} disabled={busy} className={`st-opt sm${d.access === a ? ' on' : ''}`} onClick={() => setD({ ...d, access: a })}>{DV.accessText(a)}</button>
              ))}
            </div>
          </div>
        </>
      ) : null}
      <div className="pd-form-ft">
        <span className={`pd-hint${bad ? ' bad' : ''}`}>
          {bad ? '别名需以小写字母开头，只能含小写字母、数字和 -，最多 24 字'
            : !v46 ? '经 SSH 安装监控节点'
              : d.ssh.trim() ? '需支持 SSH 免密登录，检测通过后添加（默认只读）' : '不填 SSH 时只能看状态，不能在上面跑任务'}
        </span>
        <button type="button" className="st-link" onClick={onClose}>收起</button>
        <button type="button" className="btn pri" disabled={!payload || busy} onClick={send}>{v46 ? DV.addLabel(d) : '添加'}</button>
      </div>
      <Receipt s={s} />
    </div>
  );
};

/** 正在加的设备、正在装的监控节点（体检中、失败及原因） */
export const Pending: React.FC<{ p: SettingsNodesPage }> = ({ p }) => (
  <>
    {(p.adding ?? []).filter((j) => j.state !== 'done').map((j) => (
      <div key={`add-${j.alias}`} className="ws-pend">
        <i className={`st-dot ${j.state === 'checking' ? 'busy' : 'down'}`} aria-hidden="true" />
        <b className="rp-name">{j.alias}</b>
        <span className={`rp-meta${j.state === 'failed' ? ' dv-bad' : ''}`}>{j.state === 'checking' ? '连接检测中…' : `没加上：${j.message}`}</span>
      </div>
    ))}
    {(p.joins ?? []).filter((j) => j.state !== 'done').map((j) => (
      <div key={`join-${j.alias}`} className="ws-pend">
        <i className={`st-dot ${j.state === 'joining' ? 'busy' : 'down'}`} aria-hidden="true" />
        <b className="rp-name">{j.alias}</b>
        <span className={`rp-meta${j.state === 'failed' ? ' dv-bad' : ''}`}>{j.state === 'joining' ? '监控节点安装中…' : `监控节点没装上：${j.message}`}</span>
      </div>
    ))}
  </>
);
