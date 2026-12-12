import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronDown, ChevronRight, Copy, Folder, History, Plus } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import type {
  HomeFiles,
  MemoryGlobalData,
  MemoryIndex,
  MemoryReviewItem,
  SettingsHomePage,
  SettingsNodesPage,
  SettingsReposPage,
  SnapshotTopic,
  SettingsOp,
  HomeSetPayload,
  HomeSwitchCancelPayload,
  HomeFileSavePayload,
  RepoRulesPeekPayload,
} from '@shared/api.interface';
import { HOME_FILES_KEY, SETTINGS_KEY, useMemoryKeys, useMemoryMode, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { Receipt, useSettingsOps, type Ops, type Phase } from './settingsOps';
import { ReviewCard, useMemoryActions, type Ctx } from './MemoryCenter.tsx';
import { isWorkspaceReview, poolOf, type Pool } from './memoryCenter';
import { isRunning } from './lib';
import { useTick } from './ui';
import { HomeDocBlock, useHomeFilesLive } from './HomeDoc.tsx';
import { HistoryPanel } from './HomeHistory';
import { HomeDrawer, TplVars } from './HomeDrawer';
import { RoleRulesBlock, TurnSummary } from './RoleRules.tsx';
import { DeviceAdd, MachineCard, Pending, RangeSwitch, useRange, type MachineCtx } from './MachineCard';
import * as PD from './pathsDevices';
import * as DM from './deviceMonitor';
import * as W from './workspace';
import './settings.css';
import './repos.css';
import './memorycenter.css';
import './workspace.css';
import { scrollBehavior } from './scrollMotion';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import './m/board-settings.css';
import './settings-paper.css';

/* 设置左侧目录里的「工作空间」（/settings/workspace，B1 拆出来，B2 照定稿样张 s1、s2、s2b 建成整页，DESIGN 3.1–3.6）：
   页首一句说明 → 换主目录的状态横幅（v54 home.switch）→ 这一轮会带什么（v57，管家 / 负责人 / 话题各约多少字，展开分层，RoleRules.tsx）→
   主目录（路径、Covey 新建 / 接管、产物目录模板行内改、缓存和临时文件、「更改…」抽屉 HomeDrawer.tsx）→ 主目录的 AGENTS.md（AGENTS.md 建议 +
   文档块编辑器、标准段、冲突三选一、历史，HomeDoc.tsx）→ 角色规则（v57，管家 / 负责人：默认规则只读、我的追加、恢复默认、历史，RoleRules.tsx）
   → 技能和搜索排除（电脑并排、手机叠放）→ 本机与设备（块头台数、条数和监控图时间范围，路径建议，一台机器一张卡 MachineCard.tsx，块尾加设备）。
   认 ?path=、?device=、?at=home|agents|rules|turns|skills|devices|suggest（滚过去，指到的那条标出来）和 ?change=home（直接打开抽屉）。
   数据：设置条目的 home、repos、nodes，主目录文件条目 home_files（v57 起带 roles），待审核从 memory:global 里筛归工作空间的两种；纯函数在
   workspace.ts、homeDoc.ts、roleRules.ts，样式 workspace.css（ws-）。 */

/* ---------- 待审核里归工作空间的两种：AGENTS.md 建议（env）挂 AGENTS.md 一块，路径建议（path）挂本机与设备块头 ---------- */
function useWorkspaceReview(index: MemoryIndex | null): { env: MemoryReviewItem[]; path: MemoryReviewItem[]; ctx: Ctx | null; notice: React.ReactNode; loading: boolean } {
  const rev: string | undefined = index?.revs['memory:global'];
  const keys = useMemo(() => (rev ? [{ key: 'memory:global', rev }] : []), [rev]);
  const got = useMemoryKeys(keys);
  const pool: Pool = useMemo(() => poolOf(got.data['memory:global'] as MemoryGlobalData | undefined, undefined, []), [got.data]);
  const rows: MemoryReviewItem[] = useMemo(() => pool.review.filter(isWorkspaceReview).sort((a, b) => b.created_at - a.created_at), [pool.review]);
  const { receipts, run, notice } = useMemoryActions(pool);
  const ctx: Ctx | null = index ? { pool, index, receipts, run, focus: '' } : null;
  return { env: rows.filter((r) => r.type === 'env'), path: rows.filter((r) => r.type !== 'env'), ctx, notice, loading: got.loading };
}

/* ---------- 换主目录的状态横幅 ---------- */
const SwitchBanner: React.FC<{ home: SettingsHomePage; ops: Ops; onRetry: (to: string) => void }> = ({ home, ops, onRetry }) => {
  const now: number = useTick(1000);
  const qc = useQueryClient();
  const sw = home.switch;
  const moving: boolean = W.switching(sw);
  // 在换的时候勤一点取设置：重启前后页面跟着走
  useEffect(() => {
    if (!moving) return undefined;
    const t: number = window.setInterval(() => void qc.invalidateQueries({ queryKey: SETTINGS_KEY }), 3000);
    return () => window.clearInterval(t);
  }, [moving, qc]);
  const b: W.Banner | null = W.switchBanner(sw, now);
  if (!b || !sw) return null;
  const s: Phase | undefined = ops.st['home:switch'];
  const act = (a: W.BannerAct): void => {
    if (a === 'retry') onRetry(sw.to);
    else if (a === 'wait') void ops.run('home:switch', { what: 'home_set', path: sw.to, mode: sw.mode, ...(sw.add_rules ? { add_rules: true } : {}) } satisfies SettingsOp<'home_set', HomeSetPayload>);
    else void ops.run('home:switch', { what: 'home_switch_cancel', id: sw.id } satisfies SettingsOp<'home_switch_cancel', HomeSwitchCancelPayload>);
  };
  return (
    <div className={`ws-banner ${b.tone}`} role="status" data-testid="home-switch-banner" data-state={sw.state}>
      <span className="t">{b.text}</span>
      <span className="ws-acts">
        {b.acts.map((a: W.BannerAct) => (
          <button key={a} type="button" className={`btn sm${a === 'retry' || a === 'wait' ? ' pri' : ''}`} disabled={s?.phase === 'saving'} onClick={() => act(a)}>{W.BANNER_ACT_WORDS[a]}</button>
        ))}
      </span>
      <Receipt s={s} />
    </div>
  );
};

/* ---------- 主目录 ---------- */
const Tpl: React.FC<{ t: string }> = ({ t }) => (
  <span className="ws-tpl">{W.templateParts(t).map((p: W.TplPart, i: number) => (p.v ? <span key={i} className="ws-var">{`{${p.text}}`}</span> : <span key={i}>{p.text}</span>))}</span>
);

const HomeBlock: React.FC<{ home: SettingsHomePage; ops: Ops; running: number; onChange: () => void }> = ({ home, ops, running, onChange }) => {
  const now: number = useTick(60000);
  const c = home.config ?? { configured: false, runs_template: '', sessions_template: '', run_scope: 'topic_day' as const, cache_env: false };
  const [edit, setEdit] = useState<boolean>(false);
  const [d, setD] = useState({ runs: W.templateOut(c.runs_template), sessions: W.templateOut(c.sessions_template), scope: c.run_scope });
  const [copied, setCopied] = useState<boolean>(false);
  const runsErr: string = W.templateError(W.templateIn(d.runs), true);
  const sessErr: string = W.templateError(W.templateIn(d.sessions), false);
  const payload = W.configPayload(c, d);
  const open = (): void => {
    setD({ runs: W.templateOut(c.runs_template), sessions: W.templateOut(c.sessions_template), scope: c.run_scope });
    setEdit(true);
  };
  const save = (): void => {
    if (!payload) return;
    setEdit(false);
    void ops.run('home:config', payload);
  };
  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(home.path);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };
  const example: string = W.shortExample(W.templateExample(c.runs_template, { home: home.path, scope: c.run_scope, now }), home.path);
  const cs: Phase | undefined = ops.st['home:cache'];
  return (
    <section className="pd-sec ws-sec" id="ws-home" aria-label="主目录" data-testid="home-block">
      <div className="pd-h">
        <h3 className="pd-t">主目录</h3>
        <span className="pill tone-result" data-testid="home-kind">{W.KIND_WORD[home.kind]}</span>
        <button type="button" className="btn sm ws-end" onClick={onChange} data-testid="home-change">更改…</button>
      </div>
      <div className="ws-card">
        <div className="ws-home">
          <div className="ws-hp">
            <Folder aria-hidden="true" />
            <span className="ws-path" data-testid="home-path">{home.path}</span>
            <button type="button" className="st-link" onClick={() => void copy()}><Copy aria-hidden="true" />{copied ? '已复制' : '复制'}</button>
          </div>
          <div className="ws-hn">{W.homeFacts(home, running)}</div>
        </div>
        <div className="ws-cell" data-testid="home-runs">
          <span className="k">产物目录</span>
          <span className="v">{c.configured ? <Tpl t={c.runs_template} /> : <span className="ws-faint">未设置，话题的输出放在 Covey 的状态目录里</span>}</span>
          {!edit ? <button type="button" className="st-link" onClick={open} data-testid="home-runs-edit">{c.configured ? '编辑' : '设置'}</button> : <span />}
          {c.configured && !edit ? <span className="s">{W.SCOPE_WORDS[c.run_scope]}。例：<span className="mono">{example}</span></span> : null}
          {edit ? (
            <div className="ws-tedit" data-testid="home-runs-form">
              <label className="ws-fl">产物目录
                <input className={`st-in-t mono${runsErr ? ' bad' : ''}`} value={d.runs} spellCheck={false} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, runs: e.target.value })} />
              </label>
              {runsErr ? <span className="ws-hint bad">{runsErr}</span> : <span className="ws-hint">例：<span className="mono">{W.shortExample(W.templateExample(W.templateIn(d.runs), { home: home.path, scope: d.scope, now }), home.path)}</span></span>}
              <label className="ws-fl">脚本目录
                <input className={`st-in-t mono${sessErr ? ' bad' : ''}`} value={d.sessions} spellCheck={false} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, sessions: e.target.value })} />
              </label>
              {sessErr ? <span className="ws-hint bad">{sessErr}</span> : <span className="ws-hint">话题的脚本、排查工具和 README 放这里</span>}
              <div className="st-opts" role="radiogroup" aria-label="产物目录按天还是按轮分">
                {W.SCOPE_OPTIONS.map((o) => (
                  <button key={o.value} type="button" role="radio" aria-checked={d.scope === o.value} className={`st-opt sm${d.scope === o.value ? ' on' : ''}`} onClick={() => setD({ ...d, scope: o.value })}>{o.text}</button>
                ))}
              </div>
              <span className="ws-hint">可用变量 <TplVars />，必须在 <span className="ws-var">{'{主目录}'}</span>/ 下。改动只影响之后新开的话题</span>
              <div className="rp-f">
                <button type="button" className="btn pri sm" disabled={!payload} onClick={save} data-testid="home-runs-save">保存</button>
                <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
              </div>
            </div>
          ) : null}
          <Receipt s={ops.st['home:config']} />
        </div>
        <div className="ws-cell" data-testid="home-cache">
          <span className="k">缓存和临时文件</span>
          <span className="v ws-plain" data-testid="home-cache-words">{W.CACHE_WORDS[c.cache_env ? 'on' : 'off']}</span>
          <div className="st-opts" role="radiogroup" aria-label="缓存和临时文件">
            {[true, false].map((v: boolean) => (
              <button key={String(v)} type="button" role="radio" aria-checked={c.cache_env === v} disabled={cs?.phase === 'saving'} className={`st-opt sm${c.cache_env === v ? ' on' : ''}`}
                onClick={() => { if (c.cache_env !== v) void ops.run('home:cache', { what: 'home_config', cache_env: v }); }}>{v ? '放在产物目录' : '系统默认'}</button>
            ))}
          </div>
          <Receipt s={cs} />
        </div>
      </div>
    </section>
  );
};

/* ---------- 技能和搜索排除 ---------- */
const SkillsIgnore: React.FC<{ home: SettingsHomePage; ops: Ops; files: HomeFiles | null }> = ({ home, ops, files }) => {
  const ig = home.ignore;
  const [edit, setEdit] = useState<boolean>(false);
  const [text, setText] = useState<string>(ig?.text ?? '');
  const [hist, setHist] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['home:ignore'];
  const long: boolean = !!ig && ig.lines > 200;
  const save = (): void => {
    void ops.run('home:ignore', { what: 'home_file_save', file: '.ignore', base_sha: ig?.sha ?? '', text: text.endsWith('\n') || !text ? text : `${text}\n` } satisfies SettingsOp<'home_file_save', HomeFileSavePayload>).then(() => setEdit(false));
  };
  return (
    <section className="pd-sec ws-sec" id="ws-skills" aria-label="技能和搜索排除">
      <div className="ws-two">
        <div className="ws-col" data-testid="home-skills">
          <div className="pd-h">
            <h3 className="pd-t">技能</h3>
            <span className="ws-code">.skills/</span>
            <span className="pd-n">{home.skills.length} 个</span>
          </div>
          <div className="ws-card">
            {home.skills.length ? home.skills.slice(0, W.SKILLS_SHOWN).map((k) => (
              <div key={k.name} className={`ws-li${k.depth === 2 ? ' sub' : ''}`}>
                <span className="n">{k.name}/</span>
                <span className="d">{k.desc}</span>
                <span className="in">SKILL.md</span>
              </div>
            )) : <div className="ws-li"><span className="d">没有 .skills/</span></div>}
            <div className="ws-foot">只列两层；在终端里增删，话题启动时自动加载</div>
          </div>
        </div>
        <div className="ws-col" data-testid="home-ignore">
          <div className="pd-h">
            <h3 className="pd-t">搜索排除</h3>
            <span className="ws-code">.ignore</span>
            <button type="button" className="st-link ws-end" onClick={() => setHist(!hist)}><History aria-hidden="true" />历史</button>
            {home.can.edit && !edit && !long ? <button type="button" className="st-link" onClick={() => { setText(ig?.text ?? ''); setEdit(true); }} data-testid="home-ignore-edit">{ig ? '编辑' : '新建'}</button> : null}
          </div>
          {hist ? <HistoryPanel file=".ignore" files={files} now={ig?.text ?? ''} sha={ig?.sha ?? ''} blocked={edit ? '先保存或取消，再换回' : ''} onClose={() => setHist(false)} onRestored={() => setEdit(false)} /> : null}
          <div className="ws-card">
            {edit ? (
              <div className="ws-igedit">
                <textarea className="ws-ta mono" value={text} rows={Math.min(16, Math.max(6, text.split('\n').length + 1))} spellCheck={false}
                  onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setText(e.target.value)} aria-label=".ignore" />
                <div className="rp-f">
                  <button type="button" className="btn pri sm" disabled={s?.phase === 'saving'} onClick={save}>保存</button>
                  <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
                  {s?.phase === 'failed' ? <button type="button" className="st-link" onClick={() => setText(ig?.text ?? '')}>换成磁盘上的</button> : null}
                </div>
              </div>
            ) : ig ? (
              <pre className="ws-ign">{W.ignoreLines(ig.text).map((l: W.IgnoreLine, i: number) => <span key={i} className={l.comment ? 'c' : ''}>{l.text}{'\n'}</span>)}</pre>
            ) : <div className="ws-li"><span className="d">没有 .ignore</span></div>}
            <div className="ws-foot">{long ? `只显示前 200 行（共 ${ig?.lines} 行），请在终端里修改` : '话题里用 rg 搜索时跳过这些路径'}</div>
          </div>
          <Receipt s={s} />
        </div>
      </div>
    </section>
  );
};

/* ---------- 本机与设备 ---------- */
const MachinesBlock: React.FC<{ nodes: SettingsNodesPage | null; nodesErr: string; repos: SettingsReposPage | null; reposErr: string; ops: Ops;
  link: PD.PathsLink; review: { path: MemoryReviewItem[]; ctx: Ctx | null }; peeks: HomeFiles['peek'] }> = ({ nodes, nodesErr, repos, reposErr, ops, link, review, peeks }) => {
  const now: number = useTick(30000);
  const qc = useQueryClient();
  const [range, setRange] = useRange();
  const [adding, setAdding] = useState<boolean>(false);
  const [peekSt, setPeekSt] = useState<Record<string, Phase>>({});
  const wantSuggest: boolean = link.at === 'suggest';
  const [pathOpen, setPathOpen] = useState<boolean>(wantSuggest);
  useEffect(() => {
    if (wantSuggest) setPathOpen(true);
  }, [wantSuggest]);
  const ms: W.Machine[] = useMemo(() => W.machines(nodes, repos), [nodes, repos]);
  const rows = nodes?.rows ?? [];
  const onPeek = useCallback((name: string): void => {
    setPeekSt((s) => ({ ...s, [name]: { phase: 'saving', message: '' } }));
    void ops.run(`peek:${name}`, { what: 'repo_rules_peek', name } satisfies SettingsOp<'repo_rules_peek', RepoRulesPeekPayload>).then(async () => {
      await qc.invalidateQueries({ queryKey: HOME_FILES_KEY });
    });
  }, [ops, qc]);
  useEffect(() => {
    // 预览的回执：失败写在那一行（成功的看 home_files.peek）
    setPeekSt((s) => {
      const next: Record<string, Phase> = { ...s };
      for (const k of Object.keys(s)) {
        const r: Phase | undefined = ops.st[`peek:${k}`];
        if (r && r.phase !== 'saving') next[k] = r;
      }
      return next;
    });
  }, [ops.st]);
  const range1: React.ReactNode = DM.anyMonitor(rows) ? <RangeSwitch range={range} onPick={setRange} /> : null;
  const c: MachineCtx = { ops, now, range, rangeSwitch: range1, repos, canNode: !!nodes?.can_add, focusPath: link.path, focusDevice: link.device, peeks, peekSt, onPeek };
  const rs: Phase | undefined = ops.st['node:refresh'];
  const can: boolean = PD.canAddDevice(nodes);
  const desktop: boolean = useIsDesktop();
  const refresh: React.ReactNode = nodes ? <button type="button" className="st-link" disabled={rs?.phase === 'saving'} onClick={() => void ops.run('node:refresh', { what: 'refresh' })}>刷新</button> : null;
  return (
    <section className="pd-sec ws-sec" id="ws-devices" aria-label="本机与设备" data-testid="machines">
      {desktop ? (
        <div className="pd-h">
          <h3 className="pd-t">本机与设备</h3>
          <span className="pd-n" data-testid="machines-head">{W.machinesHead(ms)}</span>
          <span className="ws-end" />
          {refresh}
        </div>
      ) : (
        <div className="pd-h ws-mh2">
          <h3 className="pd-t">本机与设备</h3>
          <span className="ws-hact">{refresh}</span>
          <span className="pd-n" data-testid="machines-head">{W.machinesHead(ms)}</span>
        </div>
      )}
      <Receipt s={rs} />
      {nodesErr ? <p className="pd-err">设备信息没读出来：{nodesErr}</p> : null}
      {nodes?.error ? <p className="pd-err">设备配置读坏了：{nodes.error}</p> : null}
      {reposErr ? <p className="pd-err">常用路径没读出来：{reposErr}</p> : null}
      {review.path.length && review.ctx ? (
        <div className="ws-sgs" id="ws-suggest-path" data-testid="workspace-review-path">
          <div className="mc-rv-strip" data-testid="workspace-review-path-strip">
            <div className="mc-rv-strip-l">
              <span>有 {review.path.length} 条待确认路径建议</span>
            </div>
            <div className="mc-rv-strip-r">
              <button
                type="button"
                className="btn sm"
                aria-expanded={pathOpen}
                onClick={() => setPathOpen((v: boolean) => !v)}
                data-testid="workspace-review-path-toggle"
              >
                {pathOpen ? '收起' : '查看并处理'}
              </button>
            </div>
          </div>
          {pathOpen ? (
            <ul className="mc-list">
              {review.path.map((r: MemoryReviewItem) => <ReviewCard key={r.key} r={r} ctx={review.ctx as Ctx} here />)}
            </ul>
          ) : null}
        </div>
      ) : null}
      {ms.map((m: W.Machine) => <MachineCard key={m.orphan ? '?' : m.alias || 'local'} m={m} c={c} />)}
      {nodes ? <Pending p={nodes} /> : null}
      {adding ? (can ? <DeviceAdd p={nodes} ops={ops} onClose={() => setAdding(false)} /> : (
        <div className="pd-form pd-form-ft">
          <span className="pd-hint">{PD.NO_DEVICES}</span>
          <button type="button" className="st-link" onClick={() => setAdding(false)}>收起</button>
        </div>
      )) : (
        <button type="button" className="pd-more" onClick={() => setAdding(true)} data-testid="device-add-open"><Plus aria-hidden="true" />添加远端设备</button>
      )}
      <p className="ws-hint">{W.NO_SECRETS}</p>
    </section>
  );
};

/* ---------- 整页 ---------- */
export const WorkspacePane: React.FC = () => {
  const { mode, index } = useMemoryMode();
  const [sp, setSp] = useSearchParams();
  const q = useSettings();
  const ops: Ops = useSettingsOps();
  const snap = useSnapshot();
  const data = q.data?.data ?? null;
  const home: SettingsHomePage | null = data?.home && !('error' in data.home) ? data.home : null;
  const repos: SettingsReposPage | null = PD.reposOf(data);
  const nodes: SettingsNodesPage | null = PD.nodesOf(data);
  const link: PD.PathsLink = PD.parsePathsLink(sp);
  const review = useWorkspaceReview(mode === 'v43' ? index : null);
  const files = useHomeFilesLive(!!home);
  const roles = files.data?.data?.roles ?? null;
  const running: number = useMemo(() => (snap.data?.topics ?? []).filter((t: SnapshotTopic) => t.kind === 'topic' && isRunning(t)).length, [snap.data]);
  const [drawer, setDrawer] = useState<string | null>(null);
  // 高级调试与角色规则（Prompt 字数、角色规则、技能与 .ignore）默认折叠，不占首屏；深链跳到 turns/rules/skills 时自动展开
  const wantsAdvanced: boolean = link.at === 'turns' || link.at === 'rules' || link.at === 'skills';
  const [advOpen, setAdvOpen] = useState<boolean>(wantsAdvanced);
  useEffect(() => {
    if (wantsAdvanced) setAdvOpen(true);
  }, [wantsAdvanced]);
  // ?change=home：打开抽屉一次，地址上去掉它（关了不再弹）
  useEffect(() => {
    if (!home || !W.wantsDrawer(sp)) return;
    setDrawer('');
    const next = new URLSearchParams(sp);
    next.delete('change');
    setSp(next, { replace: true });
  }, [home, sp, setSp]);
  // 链接指到的那一块、那一条：上面几块（AGENTS.md 全文、建议）都取回来、高度定了再滚过去一次，同一个目标只滚一次；
  // 滚完半秒后再对一次（监控图、预览后画出来会把下面的往下推），其间你自己滚过就不再动
  const target: string = W.targetOf(link, { env: review.env.length > 0, path: review.path.length > 0 });
  const ready: boolean = (!home || files.isFetched) && mode !== 'loading' && !review.loading;
  const scrolled = useRef<string>('');
  useEffect(() => {
    if (!target) {
      scrolled.current = '';
      return undefined;
    }
    if (!ready || scrolled.current === target) return undefined;
    const el: HTMLElement | null = document.getElementById(target);
    if (!el) return undefined;
    scrolled.current = target;
    const block: ScrollLogicalPosition = link.path || link.device ? 'center' : 'start';
    let moved = false;
    const mine = (): void => { moved = true; };
    window.addEventListener('wheel', mine, { passive: true, once: true });
    window.addEventListener('touchmove', mine, { passive: true, once: true });
    const rafId: number = window.requestAnimationFrame(() => el.scrollIntoView({ block, behavior: scrollBehavior() }));
    const timerId: number = window.setTimeout(() => {
      window.removeEventListener('wheel', mine);
      window.removeEventListener('touchmove', mine);
      if (!moved && scrolled.current === target) document.getElementById(target)?.scrollIntoView({ block });
    }, 900);
    return () => {
      window.cancelAnimationFrame(rafId);
      window.clearTimeout(timerId);
      window.removeEventListener('wheel', mine);
      window.removeEventListener('touchmove', mine);
    };
  }, [target, ready, advOpen, link.path, link.device, data, review.env.length, review.path.length]);
  const waitReview: boolean = mode === 'v43' && review.loading;
  const [reviewTimedOut, setReviewTimedOut] = useState<boolean>(false);
  useEffect(() => {
    if (!waitReview || reviewTimedOut) return undefined;
    const timer: number = window.setTimeout(() => setReviewTimedOut(true), W.REVIEW_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [waitReview, reviewTimedOut]);
  const loadingNow: boolean = W.workspaceLoading({
    settingsLoading: q.isLoading,
    hasHome: !!home,
    filesLoading: files.isLoading,
    memoryMode: mode,
    reviewLoading: review.loading,
    reviewTimedOut,
  });
  const [primed, setPrimed] = useState<boolean>(!loadingNow);
  useEffect(() => {
    if (!loadingNow) setPrimed(true);
  }, [loadingNow]);
  // 等设置、主目录文件与 v43 下的工作空间待确认建议（带兜底上限）就绪后再绘首帧；首帧画完后锁定，避免后台新键卸载正在编辑的文档
  if (!primed && loadingNow) {
    return <div className="ws-skel" aria-busy="true" aria-label="正在读取工作空间"><p className="mc-empty">读取中…</p></div>;
  }
  if (!data || !(PD.hasPaths(data) || home)) return <p className="mc-empty">工作空间数据还没同步过来，确认 Covey 在运行后再刷新。</p>;
  const oldHome: string = home ? '' : PD.homeLine(repos);
  return (
    <div className="mc mc-embed ws" data-testid="workspace">
      <p className="mc-intro" data-testid="workspace-intro">
        主目录、常用路径和设备都在这里管；个人偏好和授权在<Link to={PD.MEMORY_TO}>「记忆」</Link>里。
      </p>
      {review.notice}
      {home ? <SwitchBanner home={home} ops={ops} onRetry={(to: string) => setDrawer(to)} /> : null}
      {home ? <HomeBlock home={home} ops={ops} running={running} onChange={() => setDrawer('')} /> : oldHome ? (
        <div className="pd-home" id="ws-home" data-testid="paths-home"><span className="pd-k">主目录</span><b className="pd-hv">{oldHome}</b></div>
      ) : null}
      <MachinesBlock nodes={nodes} nodesErr={PD.errorOf(data.nodes)} repos={repos} reposErr={PD.errorOf(data.repos)} ops={ops} link={link}
        review={review} peeks={files.data?.data.peek ?? {}} />
      {data.config && !('error' in data.config) && data.config.topic.trusted?.length ? (
        <section className="st-sec" id="ws-trusted" data-testid="workspace-trusted">
          <h3 className="st-h">已授权目录</h3>
          <div className="st-list st-card">
            {data.config.topic.trusted.map((t: { key: string; text: string }) => (
              <div key={t.key} className="st-item">
                <div className="st-item-t">
                  <div className="st-item-l">{t.text}</div>
                  <Receipt s={ops.st[`untrust:${t.key}`]} />
                </div>
                <div className="st-item-c">
                  <button
                    type="button"
                    className="st-link danger"
                    disabled={ops.st[`untrust:${t.key}`]?.phase === 'saving'}
                    onClick={() => void ops.run(`untrust:${t.key}`, { what: 'untrust', key: t.key })}
                  >
                    移除
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : null}
      {home ? <HomeDocBlock home={home} envRows={review.env} ctx={review.ctx} suggestOpen={link.at === 'suggest'} /> : null}
      {home ? (
        <section className="ws-adv" data-testid="workspace-advanced">
          <button
            type="button"
            className="ws-adv-toggle"
            aria-expanded={advOpen}
            onClick={() => setAdvOpen((v: boolean) => !v)}
            data-testid="workspace-advanced-toggle"
          >
            {advOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            <span>更多配置</span>
            <span className="ws-adv-sub">角色规则 · 每轮字数 · 技能与搜索排除</span>
          </button>
          {advOpen ? (
            <div className="ws-adv-body">
              {roles ? <TurnSummary rules={roles} /> : null}
              <RoleRulesBlock rules={roles} loading={files.isLoading} />
              <SkillsIgnore home={home} ops={ops} files={files.data?.data ?? null} />
            </div>
          ) : null}
        </section>
      ) : null}
      {drawer !== null && home ? <HomeDrawer home={home} running={running} start={drawer} onClose={() => setDrawer(null)} /> : null}
    </div>
  );
};
