import React, { useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { ArrowUpRight, Settings2 } from 'lucide-react';
import { SAY_TO_MAX, type SnapshotProject, type SnapshotResponse } from '@shared/api.interface';
import { newOpId, useSettings, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { Conversation } from './Conversation';
import { Head } from './Head';
import { ProjectOps } from './V34Bits';
import { stewardText } from './collab';
import { shortWhen } from './lib';
import { leadOf, projectNote } from './projectData';
import { activeSteward, followedCount, openSteward, STEWARD_ENTRY, stewardChoices, stewardName } from './room';
import { useOutboxOp } from './sendOp';
import { firstSentence, lastDoneAgent, shownText } from './topicText';
import './steward.css';

const MAX_PROJECTS = SAY_TO_MAX - 1;

function NewAssignment({ snap }: { snap: SnapshotResponse }) {
  const choices = stewardChoices(snap.projects);
  const [picked, setPicked] = useState<string[]>([]);
  const [note, setNote] = useState('');
  const op = useOutboxOp();
  // 保留勾选时的负责人键。快照刷新后不替换负责人，也不缩小用户点名的范围。
  const stale = picked.some((key) => !choices.some(({ project, reason }) => project.lead_topic_key === key && !reason));
  const submit = async () => {
    if (!snap.butler_key || stale || picked.length < 2 || op.busy) return;
    const result = await op.run({
      op_id: newOpId(), kind: 'say', topic_key: snap.butler_key,
      payload: { room: true, to: [STEWARD_ENTRY, ...picked], text: stewardText(note) },
    });
    if (result.phase === 'done') {
      setPicked([]);
      setNote('');
    }
  };
  return (
    <section className="sw-card sw-new">
      <h2>新建交办</h2>
      <p>选 2 至 {MAX_PROJECTS} 个专项，由{stewardName(snap)}跟进。原负责人继续负责各自的专项。</p>
      <div className="sw-picks">
        {choices.map(({ project, reason }) => {
          const key = project.lead_topic_key ?? '';
          const checked = picked.includes(key);
          return (
            <label key={project.key}>
              <input type="checkbox" checked={checked} disabled={op.busy || !!reason || (!checked && picked.length >= MAX_PROJECTS)}
                onChange={() => {
                  op.reset();
                  setPicked(checked ? picked.filter((k) => k !== key) : [...picked, key]);
                }} />
              <span>{project.title}</span>
              <small>{reason || project.status}</small>
            </label>
          );
        })}
        {!choices.length ? <p>暂无在做或等你处理的专项。</p> : null}
      </div>
      <label className="sw-note">交办说明（可选）
        <input type="text" value={note} disabled={op.busy} placeholder="例如：正常推进、本周内收口"
          onChange={(e) => { op.reset(); setNote(e.target.value); }} />
      </label>
      <div className="sw-line">
        <span>已选 {picked.length} 项</span>
        {stale ? <button className="btn sm" type="button" onClick={() => setPicked([])}>清空重选</button> : null}
        <button className="btn pri" type="button" disabled={!snap.butler_key || stale || picked.length < 2 || op.busy}
          onClick={() => void submit()}>开始跟进</button>
      </div>
      {!snap.butler_key ? <p>管家尚未连接，暂时不能交办。</p> : null}
      {stale ? <p role="alert">名单已变化，请重新选择。</p> : null}
      {op.line ? <p role="status">{op.phase === 'done' ? '已交给管家核对，创建后会在这里显示。' : op.line}</p> : null}
    </section>
  );
}

function Profile({ role }: { role: string }) {
  const config = useSettings(true).data?.data.config;
  const section = config && !('error' in config) ? config.steward : undefined;
  const styles = section?.styles ?? [];
  const current = styles.find((s) => s.value === (section?.persona || ''));
  return (
    <section className="sw-card sw-profile">
      <div className="sw-line"><h2>行事偏好</h2><Link to="/settings/steward">编辑配置</Link></div>
      <strong>{role} · {current?.text || '标准幕僚长'}</strong>
      {current ? <p>{current.hint}</p> : null}
      <p>补充特性：{section?.traits || '未填写'}</p>
      {section?.rows.map((row) => <p key={row.key}>{row.label}：{row.text}</p>)}
      {styles.length ? (
        <details>
          <summary>全部行事风格 · {styles.length} 档</summary>
          {styles.map((s) => <p key={s.value}><strong>{s.text}</strong> {s.hint}</p>)}
        </details>
      ) : null}
    </section>
  );
}

function Progress({ snap, item }: { snap: SnapshotResponse; item: SnapshotProject }) {
  return (
    <section className="sw-card">
      <div className="sw-line"><h2>{item.title}</h2><strong>{activeSteward(item) ? item.status : '已暂停'}</strong></div>
      <p>{item.goal}</p>
      <h3>跟进名单 · {followedCount(item)}</h3>
      {!item.coordinating ? <p>旧快照仅有数量，交办时管家会重新核对名单。</p> : null}
      {item.coordinating?.map((key) => {
        const target = snap.projects.find((p) => p.key === key);
        if (!target) return <p key={key}>该专项暂时不可见</p>;
        const lead = leadOf(snap, target);
        return (
          <Link className="sw-target" to={`/projects/${encodeURIComponent(key)}`} key={key}>
            <div className="sw-line"><b>{target.title}</b><small>{target.expired ? '已过期' : target.status}</small><ArrowUpRight size={15} /></div>
            <p>{firstSentence(lead?.running?.step_label || lead?.latest || projectNote(target)) || '暂无进展'}</p>
          </Link>
        );
      })}
      <ProjectOps p={item} toastDone />
    </section>
  );
}

function Review({ topic, role }: { topic: string; role: string }) {
  const { data, isError } = useTurns(topic);
  if (!data) return <p>{isError ? '对话暂时读不到' : '正在读取对话…'}</p>;
  const conclusion = lastDoneAgent(data.turns);
  const turns = data.turns.filter((t) => !t.merged && t.role !== 'event' && shownText(t));
  return (
    <div className="sw-review">
      {conclusion ? <p><b>最近结论</b>{firstSentence(shownText(conclusion))}</p> : null}
      {turns.map((t) => <p key={t.key}><b>{t.role === 'owner' ? '你' : role} · {shortWhen(t.started_at)}</b>{shownText(t)}</p>)}
      {!turns.length ? <p>暂无对话记录</p> : null}
    </div>
  );
}

const StewardPage: React.FC = () => {
  const { data: snap } = useSnapshot();
  const [params] = useSearchParams();
  if (!snap) return null;
  const role = stewardName(snap);
  const records = snap.projects.filter((p) => p.is_steward).sort((a, b) => b.updated_at - a.updated_at);
  const current = records.filter(openSteward);
  const history = records.filter((p) => !openSteward(p));
  const selected = params.get('id');
  // 多份委托会轮流更新，不能按下一次快照的更新时间切换用户正在输入的对话。
  if (!selected && current.length > 1) return <Navigate replace to={`/steward?id=${encodeURIComponent(current[0].key)}`} />;
  const item = selected ? records.find((p) => p.key === selected) : current[0];
  const previous = item && !openSteward(item);
  const topic = item && (item.lead_topic_key || leadOf(snap, item)?.key);
  const link = (p: SnapshotProject) => (
    <Link key={p.key} to={`/steward?id=${encodeURIComponent(p.key)}`} className="sw-line sw-select" aria-current={item === p ? 'page' : undefined}>
      <span>{p.title}</span><small>{p.expired ? '已过期' : openSteward(p) && !activeSteward(p) ? '已暂停' : p.status} · {shortWhen(p.updated_at)}</small>
    </Link>
  );
  return (
    <>
      <Head title={role} sub={current.length ? `${current.length} 份委托` : '暂无跟进中的委托'}
        right={<Link className="btn sm" to="/settings/steward"><Settings2 />配置</Link>} />
      <div className={`sw-page${item ? ' has-item' : ''}`}>
        <div className="sw-main">
          {current.length > 1 || (current.length && !item) || previous ? (
            <nav className="sw-card"><h2>当前委托</h2>{current.map(link)}{!current.length ? <Link to="/steward">返回新建交办</Link> : null}</nav>
          ) : null}
          {selected && !item ? <p role="alert">未找到这份委托。</p> : null}
          {item && !previous ? <Progress key={item.key} snap={snap} item={item} /> : null}
          {item ? <details className="sw-fold"><summary>新建交办</summary><NewAssignment snap={snap} /></details> : <NewAssignment snap={snap} />}
        </div>
        {item ? (
          <section key={item.key} className="sw-chat">
            <h2>{previous ? item.title : `与${role}对话`}{activeSteward(item) ? '' : ' · 只读'}</h2>
            {!topic ? <p>暂无对话记录</p> : activeSteward(item) ? (
              <Conversation topicKey={topic} mode="chat" who={role} room={{ lead: { key: topic, project: item.key } }}
                placeholder={`对${role}说一句`} />
            ) : <Review topic={topic} role={role} />}
          </section>
        ) : null}
        <div className="sw-more">
          <Profile role={role} />
          <details className="sw-fold" open={previous}>
            <summary>历史委托 · {history.length}</summary>
            {history.length ? history.map(link) : <p>暂无历史委托</p>}
          </details>
        </div>
      </div>
    </>
  );
};
export default StewardPage;
