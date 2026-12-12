import React, { useState } from 'react';
import { ChevronRight, FileText, GitBranch } from 'lucide-react';
import type { SettingsRepoItem, SettingsReposPage } from '@shared/api.interface';
import { Confirm, Receipt, type Ops, type Phase } from './settingsOps';
import { ago } from './topicText';
import * as RP from './reposPage';
import * as W from './workspace';

/* 工作空间「本机与设备」里每台机器下面的常用路径（B2，从原来的 PathsDevices.tsx 拆出来）：一条一行（名字、类型、状态、分支，用途，
   路径 · 写法 · 最近用过 · 在跑几个话题），「看 AGENTS.md」只读预览前 12 行（本机仓库按需读，repo_rules_peek；设备上的不读），「改」「移除」；
   「＋ 添加路径」的表单是列表最后一行；本机卡底部可清理的 worktree 一条一个「清理」（worktrees_prune，先确认）。 */

type Peek = { file: string; head: string; lines: number; cut?: boolean } | undefined;

/** 仓库 AGENTS.md 的只读预览：前 12 行，左边一条竖线，最后写共几行、在哪改 */
const PeekBox: React.FC<{ it: SettingsRepoItem; peek: Peek; state?: Phase }> = ({ it, peek, state }) => {
  if (it.device) return <div className="ws-prev"><p className="more">文件在 {it.device} 上，网页不读取远端文件</p></div>;
  if (state?.phase === 'failed') return <div className="ws-prev"><p className="more bad">{state.message}</p></div>;
  if (!peek) return <div className="ws-prev"><p className="more">读取中…</p></div>;
  const p = W.peekLines(peek, 12);
  return (
    <div className="ws-prev" data-testid="path-peek">
      <div className="h"><FileText aria-hidden="true" />仓库的 {peek.file} · 只读预览</div>
      <pre>{p.lines.join('\n')}</pre>
      <p className="more">共 {p.total} 行{peek.cut ? '（文件较长，只读了开头）' : ''} · 在终端或仓库里修改</p>
    </div>
  );
};

export const PathRow: React.FC<{ it: SettingsRepoItem; ops: Ops; now: number; hit: boolean; peek: Peek; peekState?: Phase; onPeek: (name: string) => void }> = (
  { it, ops, now, hit, peek, peekState, onPeek },
) => {
  const [edit, setEdit] = useState<boolean>(false);
  const [ask, setAsk] = useState<boolean>(false);
  const [open, setOpen] = useState<boolean>(false);
  const [d, setD] = useState<RP.RepoDraft>(RP.draftOf(it));
  const sid = `repo:set:${it.name}`;
  const rid = `repo:rm:${it.name}`;
  const busy: boolean = ops.st[sid]?.phase === 'saving';
  const payload = RP.repoSetPayload(it, d);
  const git: boolean = RP.kindOf(it) === 'git';
  const save = (): void => {
    if (!payload) return;
    setEdit(false);
    void ops.run(sid, payload);
  };
  const look = (): void => {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (!it.device && !peek) onPeek(it.name);
  };
  return (
    <div className={`rp-row ws-pr${it.status !== 'active' ? ' dim' : ''}${hit ? ' pd-hit' : ''}`} id={W.pathId(it.name)} data-testid="path-row">
      <div className="rp-main">
        <div className="rp-hd">
          <b className="rp-name">{it.name}</b>
          {W.pathTags(it)
            .filter((t) => t.text !== '可用' && !(t.text === '仓库' && it.status === 'active'))
            .map((t) => <span key={t.text} className={`pill tone-${t.tone}`}>{t.text}</span>)}
          {it.branch ? <span className="ws-tw"><GitBranch aria-hidden="true" />{it.branch}</span> : null}
        </div>
        {it.note ? <div className="rp-note">{it.note}</div> : null}
        <div className="rp-meta">{RP.repoMeta({ ...it, branch: '' }, now, ago).join(' · ')}</div>
        {open ? <PeekBox it={it} peek={peek} state={peekState} /> : null}
      </div>
      {!edit && !ask ? (
        <div className="rp-act">
          {git ? <button type="button" className="st-link" onClick={look} data-testid="path-peek-open">{open ? '收起' : '看 AGENTS.md'}</button> : null}
          <button type="button" className="st-link" disabled={busy} onClick={() => { setD(RP.draftOf(it)); setEdit(true); }}>编辑</button>
          <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button>
        </div>
      ) : null}
      {edit ? (
        <div className="rp-edit">
          <div className="rp-f">
            <input className="st-in-t" value={d.note} maxLength={RP.NOTE_MAX} autoFocus placeholder="简述用途" aria-label="用途"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })}
              onKeyDown={(e: React.KeyboardEvent) => { if (e.nativeEvent.isComposing) return; if (e.key === 'Enter') save(); if (e.key === 'Escape') setEdit(false); }} />
            <span className="st-cnt">{Array.from(d.note).length}/{RP.NOTE_MAX}</span>
          </div>
          <div className="rp-f">
            <select className="st-sel" aria-label="状态" value={d.status} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setD({ ...d, status: e.target.value as RP.RepoStatus })}>
              {RP.STATUS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
            </select>
            <select className="st-sel" aria-label="写入方式" value={d.write_mode} disabled={RP.fixedInPlace(it)} title={RP.fixedInPlace(it) ? '普通目录和远端路径只能在原目录修改' : undefined}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setD({ ...d, write_mode: e.target.value as RP.RepoWriteMode })}>
              {RP.MODE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
            </select>
          </div>
          <div className="rp-f">
            <button type="button" className="btn pri sm" disabled={!payload} onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
          </div>
        </div>
      ) : null}
      {ask ? (
        <Confirm text="只从列表移除，不会删磁盘目录" ok="确认移除" busy={ops.st[rid]?.phase === 'saving'}
          onOk={() => { setAsk(false); void ops.run(rid, RP.repoRemovePayload(it.name)); }} onNo={() => setAsk(false)} />
      ) : null}
      <Receipt s={ops.st[sid]} />
      <Receipt s={ops.st[rid]} />
    </div>
  );
};

/** 在这台上记一条常用路径：卡里路径列表的最后一行（设备卡的 device 定好了） */
export const PathAdd: React.FC<{ ops: Ops; device: string; devices: SettingsReposPage['devices']; onClose: () => void }> = ({ ops, device, devices, onClose }) => {
  const [path, setPath] = useState<string>('');
  const [name, setName] = useState<string>('');
  const [note, setNote] = useState<string>('');
  const id = `repo:add:${device}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  const payload = RP.repoAddPayload(path, name, note, device);
  const add = (): void => {
    if (!payload) return;
    void ops.run(id, payload);
    setPath('');
    setName('');
    setNote('');
  };
  const onKey = (e: React.KeyboardEvent): void => { if (e.nativeEvent.isComposing) return; if (e.key === 'Enter') add(); if (e.key === 'Escape') onClose(); };
  return (
    <div className="rp-add pd-form" data-testid="path-add">
      <div className="rp-addrow">
        <input className="st-in-t" value={path} maxLength={RP.PATH_MAX} disabled={busy} autoFocus placeholder={RP.addHint(device, devices ?? [])} aria-label="路径"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPath(e.target.value)} onKeyDown={onKey} />
        <button type="button" className="btn pri" disabled={busy || !payload} onClick={add}>添加</button>
      </div>
      <div className="rp-addrow">
        <input className="st-in-t" value={name} maxLength={RP.NAME_MAX} disabled={busy} placeholder="名字（可不填）" aria-label="名字"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setName(e.target.value)} onKeyDown={onKey} />
        <input className="st-in-t" value={note} maxLength={RP.NOTE_MAX} disabled={busy} placeholder="用途（可不填）" aria-label="用途"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNote(e.target.value)} onKeyDown={onKey} />
      </div>
      <div className="pd-form-ft">
        <span className="pd-hint">{device ? '远端路径会在那台设备上检查，只能在原目录修改。' : '带 .git 的按仓库处理，否则按普通目录处理。'}</span>
        <button type="button" className="st-link" onClick={onClose}>收起</button>
      </div>
      <Receipt s={s} />
    </div>
  );
};

/** 本机卡底部：worktree 几个、几个可清理；每个可清理的写哪个仓库、分支、哪个话题、结束于哪天，旁边一个「清理」（先确认）；
 *  多于 3 个时只露前 3 个、「再看 N 个」，右上「全部清理」（一次最多 50 个，先确认） */
export const Prunable: React.FC<{ p: SettingsReposPage; ops: Ops }> = ({ p, ops }) => {
  const list = p.worktrees?.prunable ?? [];
  const total: number = p.worktrees?.total ?? 0;
  const [ask, setAsk] = useState<string>('');
  const [open, setOpen] = useState<boolean>(false);
  if (!total && !list.length) return null;
  const { shown, more } = W.pruneShown(list, open);
  const all = RP.pruneBatch(list.map(RP.pruneKey), list);
  const aid = 'wt:prune:all';
  return (
    <div className="ws-wt" data-testid="worktree-prune">
      <div className="ws-wt-h">
        <GitBranch aria-hidden="true" /><b>worktree {total} 个{list.length ? `，${list.length} 个可清理` : '，都在使用'}</b>
        {list.length > 1 && ask !== '*' ? <button type="button" className="st-link ws-end" disabled={ops.st[aid]?.phase === 'saving'} onClick={() => setAsk('*')}>全部清理</button> : null}
      </div>
      {ask === '*' ? (
        <Confirm text={RP.pruneAskText(all.paths.length, all.rest).replace('选中的', '这')} ok="确认清理" busy={ops.st[aid]?.phase === 'saving'}
          onOk={() => { setAsk(''); void ops.run(aid, RP.prunePayload(all.paths)); }} onNo={() => setAsk('')} />
      ) : null}
      <Receipt s={ops.st[aid]} />
      {shown.map((w) => {
        const k: string = RP.pruneKey(w);
        const id = `wt:prune:${k}`;
        return (
          <div key={k} className="ws-wt-r">
            <span className="st-path">{RP.pruneLine(w)}</span>
            {ask === k ? (
              <Confirm text="清理这个 worktree 目录和分支？" ok="确认清理" busy={ops.st[id]?.phase === 'saving'}
                onOk={() => { setAsk(''); void ops.run(id, RP.prunePayload([k])); }} onNo={() => setAsk('')} />
            ) : <button type="button" className="btn sm" disabled={ops.st[id]?.phase === 'saving'} onClick={() => setAsk(k)}>清理</button>}
            <Receipt s={ops.st[id]} />
          </div>
        );
      })}
      {more ? <button type="button" className="ws-fold ws-wt-more" onClick={() => setOpen(true)} data-testid="worktree-more"><ChevronRight aria-hidden="true" />展开其余 {more} 个</button> : null}
      {open && list.length > W.PRUNE_SHOWN ? <button type="button" className="ws-fold ws-wt-more" onClick={() => setOpen(false)}>收起</button> : null}
    </div>
  );
};
