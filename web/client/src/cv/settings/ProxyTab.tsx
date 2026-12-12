/** 设置页「代答」页签（方案 A）：开关、登录、发前检查、代答模型（回归本页）、白名单（支持搜人/群与整群成员）以及共用登录态的扩展（如任意会话 /agent）。 */
import React, { useEffect, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import type { SettingsExtensionSection, SettingsProxyContact, SettingsProxyPage, SettingsRow } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Switch } from '@/components/ui/input';
import { useTick } from '../ui';
import { Confirm, Receipt, type Ops, type Phase } from '../settingsOps';
import { whenLine } from '../settingsSearch';
import { Tag, Item, SelectControl, PROXY_LAYOUT } from './parts';
import { ModelPicker } from './ModelPicker';
import { ExtensionCard } from './ExtensionCard';

const FeishuLink: React.FC<{ feishu: string; text: string }> = ({ feishu, text }) =>
  feishu ? (
    <a className="st-link" href={feishu} target="_blank" rel="noopener noreferrer">{text}<ExternalLink /></a>
  ) : <span className="st-faint">在飞书机器人菜单里处理</span>;

export const ContactRow: React.FC<{ c: SettingsProxyContact; ops: Ops }> = ({ c, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `contact:${c.key}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{c.name}</b>
        {c.kind !== '私聊' ? <span className="st-tag">{c.kind}</span> : null}
        {c.from ? <span className="st-faint">来自 {c.from}</span> : null}
        {c.paused ? <Tag tone="neutral" text="已暂停" /> : null}
        {!ask ? (
          <span className="st-end st-acts2">
            <button type="button" className="st-link" disabled={busy} onClick={() => void ops.run(id, { what: 'proxy', op: c.paused ? 'resume' : 'pause', contact: c.key })}>{c.paused ? '恢复' : '暂停'}</button>
            <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>移除</button>
          </span>
        ) : null}
      </div>
      {ask ? <Confirm text={`把 ${c.name} 从白名单里移除？`} ok="确认移除" busy={busy} onOk={() => { setAsk(false); void ops.run(id, { what: 'proxy', op: 'remove', contact: c.key }); }} onNo={() => setAsk(false)} /> : null}
      <Receipt s={s} />
    </div>
  );
};

/** 代答的模型与发前检查改的是 proxy 设置 */
export const proxyMk = (row: SettingsRow, option: string): Record<string, unknown> => ({ what: 'proxy', op: 'row', kind: row.kind, option });

/** 代答总开关：开启直接开；关闭在行下方整行展开确认，不挤在右侧窄列里 */
export const ProxyToggle: React.FC<{ enabled: boolean; ops: Ops; onAskDisable?: () => void }> = ({ enabled, ops, onAskDisable }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const [inlineAsk, setInlineAsk] = useState<boolean>(false);
  const send = (on: boolean): void => {
    setInlineAsk(false);
    void ops.run('proxy:toggle', { what: 'proxy', op: on ? 'enable' : 'disable' });
  };
  if (inlineAsk && !onAskDisable) {
    return <Confirm text="关掉后新消息不再代答，白名单保留" ok="关闭代答" busy={s?.phase === 'saving'} onOk={() => send(false)} onNo={() => setInlineAsk(false)} />;
  }
  return (
    <Switch
      checked={enabled}
      aria-label={enabled ? '关闭代答' : '开启代答'}
      title={enabled ? '关闭代答' : '开启代答'}
      disabled={s?.phase === 'saving'}
      onCheckedChange={(next: boolean) => {
        if (!next) {
          if (onAskDisable) onAskDisable();
          else setInlineAsk(true);
        } else {
          send(true);
        }
      }}
    />
  );
};

const proxyLine = (p: SettingsProxyPage): string => {
  const paused: number = p.contacts.filter((c: SettingsProxyContact) => c.paused).length;
  return [p.enabled ? '开着' : '关着', `白名单 ${p.contacts.length}`, paused ? `暂停 ${paused}` : '', p.enabled && p.group ? `记在群“${p.group}”` : '']
    .filter(Boolean).join(' · ');
};

const loginOf = (p: SettingsProxyPage): 'ok' | 'out' | 'unknown' => p.login ?? (p.login_ok ? 'ok' : 'unknown');

/** 白名单添加：支持姓名、邮箱、群名或 ou_/oc_ ID，并可勾选批量加入整群成员；仅在成功后清空输入，失败保留内容便于修改 */
const ContactAdd: React.FC<{ ops: Ops }> = ({ ops }) => {
  const [text, setText] = useState<string>('');
  const [groupMembers, setGroupMembers] = useState<boolean>(false);
  const [bad, setBad] = useState<string>('');
  const s: Phase | undefined = ops.st['proxy:add'];
  const busy: boolean = s?.phase === 'saving';

  useEffect(() => {
    if (s?.phase === 'done') {
      setText('');
      setGroupMembers(false);
      setBad('');
    }
  }, [s?.phase]);

  const add = (): void => {
    const query: string = text.trim();
    if (!query) {
      setBad('请输入姓名、邮箱、群名或 ID');
      return;
    }
    setBad('');
    void ops.run('proxy:add', { what: 'proxy', op: 'add', query, ...(groupMembers ? { group_members: true } : {}) });
  };

  return (
    <div className="st-addc">
      <div className="st-addr">
        <input
          className="st-in-t"
          type="text"
          value={text}
          maxLength={200}
          disabled={busy}
          placeholder="姓名、邮箱、群名或飞书 ID"
          aria-label="按姓名、邮箱、群名或飞书 ID 添加到白名单"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => { setText(e.target.value); if (bad) setBad(''); }}
          onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) add(); }}
        />
        <button type="button" className="btn pri" disabled={busy || !text.trim()} onClick={add}>添加</button>
      </div>
      <label className="st-chk">
        <input
          type="checkbox"
          checked={groupMembers}
          disabled={busy}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setGroupMembers(e.target.checked)}
        />
        <span>填群名或群 ID 时，把群成员一起加进来</span>
      </label>
      {bad ? <p className="st-bad" role="alert">{bad}</p> : null}
      <Receipt s={s} />
    </div>
  );
};

const leftWords = (until: number, now: number): string => {
  const left: number = Math.max(0, Math.round(until - now));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} 后失效`;
};

const LoginAction: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string; login: 'ok' | 'out' | 'unknown' }> = ({ p, ops, feishu, login }) => {
  const s: Phase | undefined = ops.st['proxy:login'];
  const busy: boolean = s?.phase === 'saving' || p.qr?.state === 'starting' || p.qr?.state === 'waiting';
  if (!p.login_web) return login === 'ok' ? null : <FeishuLink feishu={feishu} text="去飞书扫码" />;
  return (
    <button type="button" className={login === 'ok' ? 'btn sm' : 'btn pri sm'} disabled={busy}
      onClick={() => void ops.run('proxy:login', { what: 'proxy', op: 'login' })}>{login === 'ok' ? '重新登录' : '扫码登录'}</button>
  );
};

const LoginQr: React.FC<{ qr: NonNullable<SettingsProxyPage['qr']>; desktop: boolean }> = ({ qr, desktop }) => {
  const now: number = useTick(1000);
  if (qr.state === 'starting') return <div className="st-qr"><span className="st-faint">正在生成二维码…</span></div>;
  if (qr.state === 'failed') return <div className="st-qr"><span className="st-bad">登录失败：{qr.words || '未获取到结果'}</span></div>;
  if (qr.state !== 'waiting' || !qr.image) return null;
  return (
    <div className="st-qr">
      <img src={qr.image} alt="代答登录二维码" width={132} height={132} />
      <div>
        <b>用飞书手机端扫码</b>
        <p className="st-faint">{qr.until ? leftWords(qr.until, now) : ''}{qr.until ? ' · ' : ''}扫码后自动更新状态</p>
        {!desktop ? <p className="st-faint">当前在手机上不方便扫本机屏幕，可在电脑浏览器打开本页扫码，或去飞书私聊发“代答”登录。</p> : null}
      </div>
    </div>
  );
};

export const ProxyTab: React.FC<{
  p: SettingsProxyPage;
  extensions?: SettingsExtensionSection[];
  ops: Ops;
  feishu: string;
}> = ({ p, extensions = [], ops, feishu }) => {
  const desktop: boolean = useIsDesktop();
  const [askDisable, setAskDisable] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const probs: string[] = p.problems ?? [];
  const login: 'ok' | 'out' | 'unknown' = loginOf(p);
  const proxyEff: string = whenLine(p.rows ?? []);
  const proxyExts: SettingsExtensionSection[] = extensions.filter((ex) => ex.tab === 'proxy' || (!ex.tab && ex.key === 'agent_anywhere'));

  return (
    <>
      <div className="st-list st-card">
        <Item label="代答开关" desc={proxyLine(p)}>
          <ProxyToggle enabled={p.enabled} ops={ops} onAskDisable={() => setAskDisable(true)} />
        </Item>
        {askDisable && p.enabled ? (
          <div className="st-confirm-row">
            <Confirm
              text="关掉后新消息不再代答，白名单保留"
              ok="关闭代答"
              busy={s?.phase === 'saving'}
              onOk={() => {
                setAskDisable(false);
                void ops.run('proxy:toggle', { what: 'proxy', op: 'disable' });
              }}
              onNo={() => setAskDisable(false)}
            />
          </div>
        ) : null}
        {p.enabled ? (
          <Item
            label="登录状态"
            tone={login === 'out' ? 'warn' : undefined}
            desc={login === 'ok' ? <><i className="st-dot ok" aria-hidden="true" />已登录</> : login === 'out' ? '未登录，回复无法发出' : '未检查'}
          >
            <LoginAction p={p} ops={ops} feishu={feishu} login={login} />
          </Item>
        ) : null}
        {p.enabled && p.qr ? <LoginQr qr={p.qr} desktop={desktop} /> : null}
        {p.rows.length ? (
          <Item label="默认模型" hint={proxyEff || undefined} desc="白名单里的联系人共用这个模型">
            <ModelPicker title="代答话题的模型" rows={p.rows} layout={PROXY_LAYOUT} ops={ops} mk={proxyMk} eff={proxyEff} next={p.next} />
          </Item>
        ) : null}
        {p.reply_check ? (
          <Item label={p.reply_check.label} hint={p.reply_check.when ? `生效：${p.reply_check.when}` : undefined} desc="代答发出去前先检查一遍内容">
            <SelectControl row={p.reply_check} ops={ops} mk={proxyMk} />
          </Item>
        ) : null}
      </div>
      <Receipt s={s} />
      <Receipt s={ops.st['proxy:login']} />
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}

      <section className="st-sec">
        <h3 className="st-h">白名单</h3>
        <div className="st-list st-card">
          <ContactAdd ops={ops} />
          {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : (
            <div className="st-r st-tr"><span className="st-faint">白名单还是空的，在上面搜人或群就能加</span></div>
          )}
        </div>
      </section>

      {proxyExts.map((ex: SettingsExtensionSection) => <ExtensionCard key={ex.key} s={ex} ops={ops} />)}
    </>
  );
};
