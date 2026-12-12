import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, History, Lock } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import {
  RULE_ROLES,
  type RoleRuleBlock,
  type RoleRules,
  type RuleLayer,
  type RuleRole,
  type RuleTurn,
  type SettingsOp,
  type RoleRuleSavePayload,
  type RoleRuleResetPayload,
  type RoleRuleRestorePayload,
} from '@shared/api.interface';
import { fetchHomeFiles } from '@client/src/api/workbench';
import { HOME_FILES_KEY, newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords, plainReceipt } from './opWords';
import { Confirm } from './settingsOps';
import { MEMORY_TO } from './pathsDevices';
import * as R from './roleRules';
import { scrollBehavior } from './scrollMotion';

/* 工作空间页的「这一轮会带什么」（页首一条）和「角色规则」（主目录 AGENTS.md 下面一块），v57，照用户选的样张 C（2026-12-01）。
   数据是主目录文件条目 home_files 的 roles：管家、负责人的默认规则（只读，随 Covey 版本）、我的追加（能改、恢复默认、换回历史里的一版）、
   管家 / 负责人 / 话题一轮各带多少字（分层）。改追加发 role_rule_save / role_rule_reset / role_rule_restore，带读到的 sha：终端里改过就不写，
   框里的改动留着，给「换成现在的」和「用我的覆盖」两个选择。纯函数在 roleRules.ts，样式在 workspace.css（ws-turns、ws-rr）。 */

const scrollTo = (id: string): void => document.getElementById(id)?.scrollIntoView({ block: 'start', behavior: scrollBehavior() });

/* ---------- 页首：这一轮会带什么 ---------- */
const LayerRow: React.FC<{ l: RuleLayer }> = ({ l }) => {
  const mark = R.LAYER_MARKS[l.kind];
  const go: React.ReactNode = l.kind === 'home' ? <button type="button" className="st-link" onClick={() => scrollTo('ws-agents')}>去上面改</button>
    : l.kind === 'mine' ? <button type="button" className="st-link" onClick={() => scrollTo('ws-rules')}>在下面改</button>
      : l.kind === 'memory' ? <Link className="st-link" to={MEMORY_TO}>去「记忆」改</Link> : null;
  return (
    <li className={`ws-layer k-${l.kind}`} data-testid="workspace-turn-layer">
      <div className="ws-layer-r">
        <span className="ws-layer-l">{l.label}</span>
        <span className={`pill ${mark.tone}`}>{mark.label}</span>
        <span className="mono ws-end">{R.layerChars(l)}</span>
      </div>
      <div className="ws-layer-d">{l.note}{go ? <> · {go}</> : null}</div>
    </li>
  );
};

export const TurnSummary: React.FC<{ rules: RoleRules }> = ({ rules }) => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <section className="ws-turns" id="ws-turns" aria-label="这一轮会带什么" data-testid="workspace-turns">
      <button type="button" className="ws-turns-h" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="ws-turns-k">这一轮会带什么</span>
        {rules.turns.map((t: RuleTurn) => <span key={t.role} className="pill tone-idle">{R.turnWord(t)}</span>)}
        <span className="ws-end ws-turns-more">{open ? '收起' : '展开分层'}{open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}</span>
      </button>
      {open ? (
        <>
          <div className="ws-turns-grid">
            {rules.turns.map((t: RuleTurn) => (
              <div key={t.role} className="ws-turn" data-testid={`workspace-turn-${t.role}`}>
                <div className="ws-turn-t"><b>{t.label}</b><span className="mono ws-end">约 {R.num(t.total)} 字</span></div>
                <ul className="ws-layers">{t.layers.map((l: RuleLayer) => <LayerRow key={l.key} l={l} />)}</ul>
              </div>
            ))}
          </div>
          <p className="ws-hint ws-turns-foot">字数是约数：{rules.turns[0]?.left_out ?? ''}。改主目录 AGENTS.md 和我的追加，对之后的每一轮生效。</p>
        </>
      ) : null}
    </section>
  );
};

/* ---------- 角色规则：一个角色 ---------- */
interface Rc { phase: 'saving' | 'done' | 'failed'; message: string }
const failWords = (r: OpResult): string => (r.phase === 'unsent' ? opWords('unsent', r.message) : r.phase === 'timeout' ? opWords('timeout') : opWords('failed', r.message));

const RoleEditor: React.FC<{ role: RuleRole; rules: RoleRules; hidden: boolean }> = ({ role, rules, hidden }) => {
  const qc = useQueryClient();
  const b: RoleRuleBlock = rules[role];
  const word: string = R.ROLE_WORDS[role];
  const [open, setOpen] = useState<boolean>(false);
  const [draft, setDraft] = useState<string | null>(null); // null：没在改，框里是磁盘上的
  const [base, setBase] = useState<string>(b.added.sha); // 开始改时读到的 sha，保存时带上
  const [ask, setAsk] = useState<string>(''); // 'reset' 或要换回的那一份
  const [hist, setHist] = useState<boolean>(false);
  const [peek, setPeek] = useState<string>('');
  const [rc, setRc] = useState<Rc | null>(null);
  const st: R.EditState = R.editState(b, draft, base);
  useEffect(() => {
    if (draft === null) setBase(b.added.sha);
  }, [draft, b.added.sha]);
  const text: string = draft ?? b.added.text;
  const im: R.Impact = R.impact(rules, role, text);
  const busy: boolean = rc?.phase === 'saving';
  const held: string = st !== 'clean' ? '先保存或取消，再换' : '';

  /** 发一个操作，等回执、再取一次主目录文件条目（Covey 回执前已推）；成功返回 true */
  const run = async (payload: Record<string, unknown>, saving: string): Promise<boolean> => {
    setRc({ phase: 'saving', message: saving });
    const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload }, qc);
    if (r.settled) await r.settled;
    try {
      await qc.fetchQuery({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, staleTime: 0 });
    } catch {
      /* 取不到就等下一次 10 秒的轮询 */
    }
    const ok: boolean = r.phase === 'done';
    setRc(ok ? { phase: 'done', message: plainReceipt(r.message) } : { phase: 'failed', message: failWords(r) });
    return ok;
  };
  const save = async (): Promise<void> => {
    if (await run({ what: 'role_rule_save', role, text: draft ?? '', base_sha: base } satisfies SettingsOp<'role_rule_save', RoleRuleSavePayload>, '保存中…')) setDraft(null);
  };
  const reset = async (): Promise<void> => {
    setAsk('');
    if (await run({ what: 'role_rule_reset', role, base_sha: b.added.sha } satisfies SettingsOp<'role_rule_reset', RoleRuleResetPayload>, '恢复中…')) setDraft(null);
  };
  const restore = async (name: string): Promise<void> => {
    setAsk('');
    if (await run({ what: 'role_rule_restore', role, name, base_sha: b.added.sha } satisfies SettingsOp<'role_rule_restore', RoleRuleRestorePayload>, '换回中…')) setDraft(null);
  };
  const rows: number = Math.min(16, Math.max(4, text.split('\n').length + 1));
  return (
    <div className="ws-rr" hidden={hidden} data-testid={`role-rules-${role}`}>
      <div className="ws-std-slim" data-testid={`role-default-${role}`}>
        <span className="ws-std-slim-t">
          <Lock aria-hidden="true" />
          <span>{word}规则（默认） · 只读 · 随 Covey 版本更新</span>
        </span>
        <span className="ws-faint">{R.num(b.default.chars)} 字 · {R.ROLE_REACH[role]}</span>
        <button type="button" className="st-link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? '收起' : '展开看'}</button>
      </div>
      {open ? (
        <div className="ws-std-drawer">
          <pre className="ws-rr-pre">{b.default.text}</pre>
        </div>
      ) : null}
      <div className="ws-rr-mine" data-testid={`role-mine-${role}`}>
        <div className="ws-rr-h">
          <b>我的追加</b>
          <span className="pill tone-done">你加的</span>
          <span className="ws-faint">每一轮跟在默认规则后面；冲突时以默认为准</span>
          <button type="button" className={`st-link ws-end${hist ? ' on' : ''}`} onClick={() => setHist(!hist)} data-testid={`role-history-btn-${role}`}>
            <History aria-hidden="true" />历史{b.history.length ? ` · ${b.history.length}` : ''}
          </button>
        </div>
        {st === 'conflict' ? (
          <div className="ws-conflict" role="alert" data-testid={`role-conflict-${role}`}>
            <p><b>这一段在别处改过了</b>（现在 {R.num(b.added.chars)} 字）。你的改动还没写进去，仍在下面的框里。</p>
            <div className="ws-acts">
              <button type="button" className="btn sm" onClick={() => setDraft(null)}>换成现在的</button>
              <button type="button" className="btn sm pri" onClick={() => setBase(b.added.sha)}>用我的覆盖</button>
            </div>
          </div>
        ) : null}
        <textarea className="ws-ta ws-rr-ta" value={text} rows={rows} spellCheck={false} aria-label={`${word}的追加`}
          placeholder={`写只给${word}的做法，一行一条，比如“汇报先写结论，再写依据”。留空就是只用默认规则`}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setDraft(e.target.value)} data-testid={`role-text-${role}`} />
        {st !== 'clean' ? <div className={`ws-rr-warn${im.bad ? ' bad' : ''}`} role="status" data-testid={`role-impact-${role}`}>{im.words}</div> : null}
        <div className="ws-rr-acts">
          <button type="button" className="btn pri sm" disabled={st === 'clean' || im.bad || busy} onClick={() => void save()} data-testid={`role-save-${role}`}>保存</button>
          {st !== 'clean' ? <button type="button" className="btn sm st-quiet" onClick={() => setDraft(null)}>取消</button> : null}
          {b.added.text && ask !== 'reset' ? (
            <button type="button" className="btn sm" disabled={!!held || busy} title={held || undefined} onClick={() => setAsk('reset')} data-testid={`role-reset-${role}`}>恢复默认</button>
          ) : null}
          <span className={`mono ws-end ws-rr-cnt${im.bad ? ' bad' : ''}`}>{R.num(im.chars)} / {R.num(rules.limit)} 字</span>
        </div>
        {ask === 'reset' ? (
          <Confirm text={`清空${word}的追加、只用默认规则？清空前的会存进历史，之后还能换回来`} ok="恢复默认" busy={busy} onOk={() => void reset()} onNo={() => setAsk('')} />
        ) : null}
        {rc && rc.message ? <div className={`st-rc${rc.phase === 'failed' ? ' bad' : ''}`} role="status">{rc.message}</div> : null}
        {hist ? (
          <div className="ws-hist" data-testid={`role-history-${role}`}>
            <div className="ws-hist-h">
              <b>追加历史</b>
              <span className="ws-hint">每次保存、恢复默认之前自动存一份，最多 20 份</span>
              <button type="button" className="st-link ws-end" onClick={() => setHist(false)}>收起</button>
            </div>
            {!b.history.length ? <p className="ws-hint">还没有历史。第一次改的时候，会先存下改之前的那一版</p> : (
              <ul className="ws-hl">
                {b.history.map((h: RoleRuleBlock['history'][number]) => (
                  <li key={h.name} className={peek === h.name ? 'on' : ''} data-testid="role-history-row">
                    <div className="ws-hl-r">
                      <span className="ws-hl-t">{R.keptLine(h)}</span>
                      <button type="button" className="st-link" onClick={() => setPeek(peek === h.name ? '' : h.name)}>{peek === h.name ? '收起' : '看'}</button>
                      {ask === h.name ? null : (
                        <button type="button" className="st-link" disabled={!!held || busy} title={held || undefined} onClick={() => setAsk(h.name)}>换回这一版</button>
                      )}
                    </div>
                    {ask === h.name ? (
                      <Confirm text="换回这一版？现在的会先存进历史" ok="换回这一版" busy={busy} onOk={() => void restore(h.name)} onNo={() => setAsk('')} />
                    ) : null}
                    {peek === h.name ? <pre className="ws-rr-pre">{h.text}</pre> : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}
      </div>
    </div>
  );
};

/* ---------- 角色规则：整块 ---------- */
export const RoleRulesBlock: React.FC<{ rules: RoleRules | null; loading: boolean }> = ({ rules, loading }) => {
  const [role, setRole] = useState<RuleRole>('butler');
  return (
    <section className="pd-sec ws-sec" id="ws-rules" aria-label="角色规则" data-testid="role-rules">
      <div className="pd-h">
        <h3 className="pd-t">角色规则</h3>
        <div className="st-opts ws-rng" role="radiogroup" aria-label="看哪个角色">
          {RULE_ROLES.map((r: RuleRole) => (
            <button key={r} type="button" role="radio" aria-checked={role === r} className={`st-opt sm${role === r ? ' on' : ''}`} onClick={() => setRole(r)}>{R.ROLE_WORDS[r]}</button>
          ))}
        </div>
      </div>
      <p className="ws-sub">只对管家或负责人生效的规矩。默认规则只读；你要加的写在「我的追加」，下一轮生效。对所有话题生效的写在上面的 AGENTS.md。</p>
      {rules ? (
        <div className="ws-card ws-rr-card">
          {RULE_ROLES.map((r: RuleRole) => <RoleEditor key={r} role={r} rules={rules} hidden={r !== role} />)}
        </div>
      ) : <p className="ws-hint">{loading ? '读取角色规则…' : '这个版本的 Covey 还没有同步角色规则，升级后就能在这里看和改'}</p>}
    </section>
  );
};
