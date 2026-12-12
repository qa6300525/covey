import React, { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, Info, X } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import type { HomeCheck, SettingsHomePage, SettingsResponse, SettingsOp, HomeCheckPayload, HomeConfigPayload, HomeSetPayload } from '@shared/api.interface';
import { newOpId, SETTINGS_KEY } from '@client/src/hooks/use-workbench';
import { Drawer, DrawerContent, DrawerTitle } from '@/components/ui/drawer';
import { RouteCloseGuard } from '@/components/ui/portal';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import { useTick } from './ui';
import * as W from './workspace';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Sheet } from './m/Sheet';
import './m/board-settings.css';

/* 「更改主目录」抽屉（B2，DESIGN 3.2，样张 s2、s2b）：电脑上右侧 520px；手机上是统一的底部弹层（m/Sheet.tsx），
   最高到可视区往下 48px、键盘开着也不落到键盘后面，主按钮「保存并重启 Covey」在底部一行贴左。
   停笔 400ms 发一次 home_check（只读：Covey 在父目录写个探针再删），结果在设置快照 home.switch（state checked）里，逐条绿勾、红叉、蓝色说明；
   「Covey 新建」「接管已有目录」两张单选卡按检查结果自动选、选不了的变淡；接管下面一个默认不勾的「在 AGENTS.md 开头加上 Covey 标准段」；
   产物目录、缓存和临时文件带着现在的值；重启提示固定在按钮上方。检查没通过主按钮变灰、左边写「路径不对，先改路径」。
   「保存并重启 Covey」发 home_set（v54）：回执后 Covey 等到没有会被打断的任务再重启，页首横幅跟着走。 */

/** 可用的模板变量一个一块（.ws-var 不从中间折开，{这一轮} 不会断成两行）；工作空间页的产物目录也用 */
export const TplVars: React.FC = () => (
  <>{W.TEMPLATE_VARS.map((v: string, i: number) => <React.Fragment key={v}>{i ? ' ' : ''}<span className="ws-var">{`{${W.VAR_WORDS[v]}}`}</span></React.Fragment>)}</>
);

const CHECK_MS = 400;
interface Result { input: string; check: HomeCheck | null; error: string; at: number }

const CheckIcon: React.FC<{ tone: W.CheckRow['tone'] }> = ({ tone }) =>
  (tone === 'ok' ? <Check aria-hidden="true" /> : tone === 'bad' ? <X aria-hidden="true" /> : <Info aria-hidden="true" />);

export const HomeDrawer: React.FC<{ home: SettingsHomePage; running: number; start: string; onClose: () => void }> = ({ home, running, start, onClose }) => {
  const qc = useQueryClient();
  const now: number = useTick(1000);
  const [input, setInput] = useState<string>(start);
  const [checking, setChecking] = useState<boolean>(false);
  const [res, setRes] = useState<Result | null>(null);
  const [mode, setMode] = useState<'seed' | 'adopt' | null>(null);
  const [addRules, setAddRules] = useState<boolean>(false);
  const [runs, setRuns] = useState<string>(W.templateOut(home.config.runs_template));
  const [cache, setCache] = useState<boolean>(home.config.cache_env);
  const [sending, setSending] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');
  const latest = useRef<string>('');
  const box = useRef<HTMLInputElement | null>(null);
  const desktop: boolean = useIsDesktop();

  // 停笔 400ms 查一次；后来又改了的，之前那次的结果不要
  useEffect(() => {
    const path: string = input.trim();
    latest.current = path;
    if (!path) {
      setRes(null);
      setChecking(false);
      return undefined;
    }
    const t: number = window.setTimeout(() => {
      setChecking(true);
      void (async () => {
        const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload: { what: 'home_check', path } satisfies SettingsOp<'home_check', HomeCheckPayload> }, qc);
        if (r.settled) await r.settled;
        if (latest.current !== path) return;
        setChecking(false);
        if (r.phase !== 'done') {
          setRes({ input: path, check: null, error: r.phase === 'unsent' ? opWords('unsent', r.message) : r.phase === 'timeout' ? opWords('timeout') : opWords('failed', r.message), at: Date.now() / 1000 });
          return;
        }
        const data: SettingsResponse | null | undefined = qc.getQueryData<SettingsResponse | null>(SETTINGS_KEY);
        const h = data?.data.home;
        const sw = h && !('error' in h) ? h.switch : null;
        setRes({ input: path, check: sw && sw.state === 'checked' && sw.check ? sw.check : null, error: sw?.check ? '' : '没拿到检查结果，稍后再试', at: Date.now() / 1000 });
      })();
    }, CHECK_MS);
    return () => window.clearTimeout(t);
  }, [input, qc]);

  const check: HomeCheck | null = res && res.input === input.trim() ? res.check : null;
  const rows: W.CheckRow[] = useMemo(() => W.checkRows(check), [check]);
  const choice: W.ModeChoice = useMemo(() => W.modeChoice(check), [check]);
  useEffect(() => {
    setMode(choice.pick);
    if (choice.pick !== 'adopt') setAddRules(false);
  }, [choice.pick]);
  const tplErr: string = W.templateError(W.templateIn(runs), true);
  const why: string = home.can.switch ? '' : '这个部署的 Covey 不由服务托管，不能在网页上换。请用 ./install --workdir 更换';
  const ok: boolean = !!check?.ok && !!mode && home.can.switch && !tplErr && !sending && !checking;
  const save = async (): Promise<void> => {
    if (!ok || !mode) return;
    setSending(true);
    setErr('');
    const config: HomeConfigPayload = {};
    const t: string = W.templateIn(runs.trim());
    if (t !== home.config.runs_template) config.runs_template = t;
    if (cache !== home.config.cache_env) config.cache_env = cache;
    const payload: Record<string, unknown> = { what: 'home_set', path: input.trim(), mode, ...(mode === 'adopt' && addRules ? { add_rules: true } : {}), ...(Object.keys(config).length ? { config } : {}) } satisfies SettingsOp<'home_set', HomeSetPayload>;
    const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload }, qc);
    if (r.settled) await r.settled;
    setSending(false);
    if (r.phase === 'done') onClose();
    else setErr(r.phase === 'unsent' ? opWords('unsent', r.message) : r.phase === 'timeout' ? opWords('timeout') : opWords('failed', r.message));
  };
  const foot: string = err || res?.error || W.drawerFoot({ input, checking, check, at: res?.at ?? 0, now, can: home.can.switch, why });
  const bad: boolean = !!err || !!res?.error || (!!check && !check.ok) || !home.can.switch;
  const example: string = W.shortExample(W.templateExample(W.templateIn(runs), { home: input.trim() || home.path, scope: home.config.run_scope, now }), input.trim() || home.path);
  const fields = (
    <>
          <div className="ws-f">
            <span className="l">当前</span>
            <div className="now"><span className="mono">{home.path}</span><span className="pill tone-result">{W.KIND_WORD[home.kind]}</span></div>
          </div>
          <div className="ws-f">
            <label className="l" htmlFor="ws-new-home">新的主目录</label>
            <input id="ws-new-home" ref={box} className={`ws-inp${check ? (check.ok ? ' ok' : ' bad') : ''}`} value={input} spellCheck={false} autoComplete="off"
              placeholder="/absolute/team-work" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setInput(e.target.value)} data-testid="home-drawer-input" />
            <div className="ws-hint">只能选 Covey 所在这台机器上的目录</div>
          </div>
          {rows.length ? (
            <ul className="ws-chk" data-testid="home-drawer-checks">
              {rows.map((r: W.CheckRow, i: number) => <li key={i} className={r.tone}><CheckIcon tone={r.tone} /><span>{r.text}</span></li>)}
            </ul>
          ) : checking ? <p className="ws-hint">检查中…</p> : null}
          {check?.ok ? (
            <>
              <div className="ws-f">
                <span className="l">使用方式</span>
                <div className="ws-modes" role="radiogroup" aria-label="使用方式">
                  <button type="button" role="radio" aria-checked={mode === 'seed'} disabled={!choice.seed} className={`ws-mode${mode === 'seed' ? ' on' : ''}${choice.seed ? '' : ' off'}`}
                    onClick={() => setMode('seed')} data-testid="home-drawer-seed">
                    <span className="t"><i aria-hidden="true" />Covey 新建</span>
                    <span className="d">用于不存在或空的目录。Covey 会写入 AGENTS.md（标准段和自己的约定）、CLAUDE.md、.ignore 和 .skills/，标准段随 Covey 升级更新</span>
                  </button>
                  <button type="button" role="radio" aria-checked={mode === 'adopt'} disabled={!choice.adopt} className={`ws-mode${mode === 'adopt' ? ' on' : ''}${choice.adopt ? '' : ' off'}`}
                    onClick={() => setMode('adopt')} data-testid="home-drawer-adopt">
                    <span className="t"><i aria-hidden="true" />接管已有目录</span>
                    <span className="d">不改动已有文件。AGENTS.md 整份都能在网页上编辑，每次保存前自动存快照，可以换回；不加标准段，不随 Covey 升级</span>
                  </button>
                </div>
                {choice.why ? <div className="ws-hint">{choice.why}</div> : null}
              </div>
              {mode === 'adopt' ? (
                <label className="ws-tick">
                  <input type="checkbox" checked={addRules} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setAddRules(e.target.checked)} data-testid="home-drawer-rules" />
                  <span>在 AGENTS.md 开头加上 Covey 标准段（之后随 Covey 升级更新，添加前先存快照）</span>
                </label>
              ) : null}
            </>
          ) : null}
          <div className="ws-f">
            <label className="l" htmlFor="ws-new-runs">产物目录</label>
            <input id="ws-new-runs" className={`ws-inp${tplErr ? ' bad' : ''}`} value={runs} spellCheck={false} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setRuns(e.target.value)} />
            <div className={`ws-hint${tplErr ? ' bad' : ''}`}>{tplErr || <>例：<span className="mono">{example}</span> · 可用变量 <TplVars />，必须在主目录下</>}</div>
          </div>
          <div className="ws-f">
            <span className="l">缓存和临时文件</span>
            <div className="st-opts" role="radiogroup" aria-label="缓存和临时文件">
              {[true, false].map((v: boolean) => (
                <button key={String(v)} type="button" role="radio" aria-checked={cache === v} className={`st-opt sm${cache === v ? ' on' : ''}`} onClick={() => setCache(v)}>{v ? '放在产物目录' : '系统默认'}</button>
              ))}
            </div>
            <div className="ws-hint">{W.CACHE_WORDS[cache ? 'on' : 'off']}</div>
          </div>
    </>
  );
  const warn = (
    <div className="ws-warn ws-dwarn" data-testid="home-drawer-restart">
      <AlertTriangle aria-hidden="true" />
      <span><b>保存后 Covey 重启一次，十几秒。</b>{W.restartWords(running)}</span>
    </div>
  );
  if (!desktop) {
    return (
      <Sheet
        open
        onClose={onClose}
        title="更改主目录"
        className="ws-dsheet"
        foot={{ primary: { label: sending ? '保存中…' : '保存并重启 Covey', onClick: () => void save(), disabled: !ok } }}
      >
        <div className="ws-db" data-testid="home-drawer">
          {fields}
          {warn}
          <p className={`ws-dnote${bad ? ' bad' : ''}`} data-testid="home-drawer-foot">{foot}</p>
        </div>
      </Sheet>
    );
  }
  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Drawer open onOpenChange={(next: boolean) => { if (!next) onClose(); }} side="right">
        <DrawerContent
          closable={false}
          noPadding
          initialFocus={box}
          aria-label="更改主目录"
          data-testid="home-drawer"
          className="ws-drawer"
        >
          <DrawerTitle className="sr-only">更改主目录</DrawerTitle>
          <div className="ws-dh">
            <h3>更改主目录</h3>
            <button type="button" className="x" onClick={onClose} aria-label="关闭"><X /></button>
          </div>
          <div className="ws-db">{fields}</div>
          {warn}
          <div className="ws-df">
            <span className={`n${bad ? ' bad' : ''}`} data-testid="home-drawer-foot">{foot}</span>
            <button type="button" className="btn" onClick={onClose}>取消</button>
            <button type="button" className="btn pri" disabled={!ok} onClick={() => void save()} data-testid="home-drawer-save">{sending ? '保存中…' : '保存并重启 Covey'}</button>
          </div>
        </DrawerContent>
      </Drawer>
    </>
  );
};
