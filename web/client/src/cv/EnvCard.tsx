/** 待审核里“写进 AGENTS.md”的建议卡：先看预览，点了才写（从 HomeDoc.tsx 搬出来，T1171）。 */
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import type { HomeFiles, MemoryReviewItem, SettingsHomePage } from '@shared/api.interface';
import { ReceiptLine, type Ctx, type Receipt } from './MemoryCenter.tsx';
import { ENV_HERE_WORDS, agentsTail, keepInMemoryOp, rejectOp, titleShown, writeAgentsOp } from './memoryCenter';

/* ---------- AGENTS.md 建议（待审核 type env） ---------- */
/** 「写入 AGENTS.md」先在下面展开预览（AGENTS.md 最后几行 + 要加的那一行），确认时带着预览时的 sha（终端里改过就不写）；
 *  「改记进记忆」以你的决定为准记进全局；「不要」。AGENTS.md 正在改着（没存）时先不写，免得和自己撞 */
export const EnvCard: React.FC<{ r: MemoryReviewItem; ctx: Ctx; home: SettingsHomePage | null; agents: HomeFiles['agents'] | null; busy: string }> = ({ r, ctx, home, agents, busy: docBusy }) => {
  const [open, setOpen] = useState<boolean>(false);
  const rc: Receipt | undefined = ctx.receipts[r.key];
  const busy: boolean = rc?.phase === 'sending';
  const line: string = (r.env?.line || (r.text ? `- ${r.text.split(/\s+/u).join(' ')}` : '')).trim();
  const why: string = r.env?.why ?? '';
  const noFile: string = !home ? '这个版本的 Covey 没有同步主目录，网页上不能写 AGENTS.md'
    : !home.can.edit ? '主目录没有写权限，网页上不能改 AGENTS.md'
      : !home.agents ? '主目录还没有 AGENTS.md，先在下面写一些内容保存'
        : home.agents.error ? `AGENTS.md ${home.agents.error}` : docBusy;
  const tail = agentsTail(agents ?? null);
  const from: string = r.from?.topic_number ? `T${r.from.topic_number}` : '';
  return (
    <li className="mc-rv ws-env" data-testid="workspace-review-env">
      <div className="mc-t1">
        <span className="mc-off short">AGENTS.md 建议</span>
        <span className="mc-title wrap">{titleShown(r) ? r.title : r.text}</span>
      </div>
      <div className="mc-meta wrap">{ENV_HERE_WORDS}</div>
      <p className="mc-text mono wrap">{line}</p>
      {why ? <span className="mc-sub">建议写入原因：{why}</span> : null}
      {r.quote ? <span className="mc-sub">你的原话：“{r.quote}”</span> : null}
      {from ? <span className="mc-sub">出处：{r.from?.topic_key ? <Link to={`/topics/${encodeURIComponent(r.from.topic_key)}`}>{from}</Link> : from}</span> : null}
      {open ? (
        <div className="ws-preview" data-testid="workspace-env-preview">
          {!agents ? <span className="mc-sub">读取 AGENTS.md…</span> : (
            <>
              <span className="mc-sub">{tail.where}。写入前会存快照，写入后可以撤销</span>
              <pre className="ws-pre">{tail.lines.length ? <>{tail.lines.join('\n')}{'\n'}</> : null}<mark>{line}</mark></pre>
            </>
          )}
        </div>
      ) : null}
      <div className="mc-rv-acts">
        {open ? (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !agents || !!docBusy} data-testid="workspace-env-write"
              onClick={() => { if (agents) void ctx.run(r.key, writeAgentsOp(r, agents.sha), '已写入 AGENTS.md').then((ok: boolean) => { if (ok) setOpen(false); }); }}>确认写入</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => setOpen(false)}>取消</button>
          </>
        ) : (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !!noFile} title={noFile || undefined} onClick={() => setOpen(true)} data-testid="workspace-env-open">写入 AGENTS.md</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepInMemoryOp(r), '已记进记忆')}>改记进记忆</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, rejectOp(r), '已不要')}>不要</button>
          </>
        )}
      </div>
      {noFile && !open ? <span className="mc-sub">{noFile}</span> : null}
      <ReceiptLine r={rc} />
    </li>
  );
};
