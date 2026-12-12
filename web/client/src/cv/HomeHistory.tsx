/** 主目录文件的历史版本和对比（左右并排、上下合一）（从 HomeDoc.tsx 搬出来，T1171）。 */
import React, { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { HomeFile, HomeFiles, HomeShot, SettingsOp, HomeSnapshotPeekPayload, HomeFileRestorePayload } from '@shared/api.interface';
import { plainReceipt } from './opWords';
import * as H from './homeDoc';
import * as W from './workspace';
import { homeOp, failWords } from './homeOps';

/* ---------- 对比 ---------- */
export const SideBySide: React.FC<{ left: string; right: string; leftTitle: string; rightTitle: string }> = ({ left, right, leftTitle, rightTitle }) => {
  const rows: H.SideRow[] = useMemo(() => H.sideBySide(left, right), [left, right]);
  return (
    <div className="ws-sbs" data-testid="home-doc-compare">
      <div className="ws-sbs-h"><span>{leftTitle}</span><span>{rightTitle}</span></div>
      <div className="ws-sbs-b">
        {rows.map((r: H.SideRow, i: number) => (
          <div key={i} className={`ws-sbs-r ${r.kind}`}>
            <pre className="l">{r.l ?? ''}</pre>
            <pre className="r">{r.r ?? ''}</pre>
          </div>
        ))}
      </div>
    </div>
  );
};

const Unified: React.FC<{ from: string; to: string }> = ({ from, to }) => {
  const d = useMemo(() => H.lineDiff(from, to), [from, to]);
  const st = H.diffStat(d);
  const parts = useMemo(() => H.hunks(d, 2), [d]);
  if (!st.added && !st.removed) return <p className="ws-hint">这一版和当前内容相同</p>;
  return (
    <div className="ws-diff" data-testid="home-history-diff">
      <div className="ws-diff-h">这一版 → 现在：+{st.added} −{st.removed}</div>
      {parts.map((x, i: number) => (x.op === 'skip'
        ? <div key={i} className="ws-dl skip">… {x.n} 行没有变化</div>
        : <div key={i} className={`ws-dl ${x.op === '+' ? 'add' : x.op === '-' ? 'del' : ''}`}><i>{x.op === '=' ? ' ' : x.op}</i><span>{x.text}</span></div>))}
    </div>
  );
};

/* ---------- 历史（AGENTS.md 和 .ignore 都用） ---------- */
export const HistoryPanel: React.FC<{ file: HomeFile; files: HomeFiles | null; now: string; sha: string; blocked: string; onClose: () => void; onRestored: () => void }> = (
  { file, files, now, sha, blocked, onClose, onRestored },
) => {
  const qc = useQueryClient();
  const rows: W.HistoryRow[] = useMemo(() => W.historyRows(files?.snapshots?.[file], files?.history, file), [files, file]);
  const [open, setOpen] = useState<string>('');
  const [ask, setAsk] = useState<string>('');
  const [st, setSt] = useState<Record<string, { phase: 'saving' | 'done' | 'failed'; message: string }>>({});
  const shot = (name: string): HomeShot | undefined => files?.shots?.[`${file}/${name}`];
  const peek = async (name: string): Promise<void> => {
    setOpen(name);
    if (shot(name)) return;
    setSt((s) => ({ ...s, [name]: { phase: 'saving', message: '读取这一版…' } }));
    const { r } = await homeOp(qc, { what: 'home_snapshot_peek', file, snapshot: name } satisfies SettingsOp<'home_snapshot_peek', HomeSnapshotPeekPayload>);
    setSt((s) => ({ ...s, [name]: r.phase === 'done' ? { phase: 'done', message: '' } : { phase: 'failed', message: failWords(r) } }));
  };
  const restore = async (name: string): Promise<void> => {
    setAsk('');
    setSt((s) => ({ ...s, [name]: { phase: 'saving', message: '换回中…' } }));
    const { r } = await homeOp(qc, { what: 'home_file_restore', file, snapshot: name, base_sha: sha } satisfies SettingsOp<'home_file_restore', HomeFileRestorePayload>);
    setSt((s) => ({ ...s, [name]: r.phase === 'done' ? { phase: 'done', message: plainReceipt(r.message) } : { phase: 'failed', message: failWords(r) } }));
    if (r.phase === 'done') onRestored();
  };
  return (
    <div className="ws-hist" data-testid={`home-history-${file === '.ignore' ? 'ignore' : 'agents'}`}>
      <div className="ws-hist-h">
        <b>{file} 的历史</b>
        <span className="ws-hint">网页上每次保存前自动存一份，最多保留 30 份、30 天</span>
        <button type="button" className="st-link ws-end" onClick={onClose}>收起</button>
      </div>
      {!rows.length ? <p className="ws-hint">还没有历史版本。第一次在网页上保存时，会先存下修改前的版本</p> : (
        <ul className="ws-hl">
          {rows.map((h: W.HistoryRow) => {
            const s = st[h.name];
            const text: string | undefined = shot(h.name)?.text;
            return (
              <li key={h.name} className={open === h.name ? 'on' : ''} data-testid="home-history-row">
                <div className="ws-hl-r">
                  <span className="ws-hl-t">{W.historyLine(h)}</span>
                  <button type="button" className="st-link" onClick={() => (open === h.name ? setOpen('') : void peek(h.name))}>{open === h.name ? '收起对比' : '对比'}</button>
                  {ask === h.name ? null : (
                    <button type="button" className="st-link" disabled={!!blocked || s?.phase === 'saving'} title={blocked || undefined} onClick={() => setAsk(h.name)} data-testid="home-history-restore">换回这一版</button>
                  )}
                </div>
                {ask === h.name ? (
                  <div className="st-edit st-ask">
                    <span className="st-usev">换回这一版？当前内容会先存为快照，之后还能换回来</span>
                    <button type="button" className="btn sm pri" onClick={() => void restore(h.name)} data-testid="home-history-restore-ok">换回</button>
                    <button type="button" className="btn sm st-quiet" onClick={() => setAsk('')}>取消</button>
                  </div>
                ) : null}
                {open === h.name ? (text !== undefined ? <Unified from={text} to={now} /> : s?.phase === 'failed' ? null : <p className="ws-hint">读取这一版…</p>) : null}
                {s && s.message && s.phase !== 'saving' ? <div className={`st-rc${s.phase === 'failed' ? ' bad' : ''}`}>{s.message}</div> : null}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};
