import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Columns2,
  Loader2,
  Sparkles,
  Square,
} from 'lucide-react';
import type { CouncilEntry, CouncilView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Md } from './Md';
import { fmtDur } from './lib';
import { ConfirmButton } from './ui';
import { sendAndWait } from './sendOp';
import { ANGLE_LABEL } from './CouncilPicker';
import './council.css';

const isLive = (c: CouncilView): boolean => c.status === 'running' || c.status === 'synthesizing';

function statusIcon(status: CouncilEntry['status']): React.ReactNode {
  if (status === 'done') return <CheckCircle2 />;
  if (status === 'running') return <Loader2 className="mc-spin" />;
  return <AlertTriangle />;
}

function totalSeconds(c: CouncilView): number | null {
  if (!c.created_at) return null;
  const end = c.ended_at ?? c.updated_at;
  if (!end || end < c.created_at) return null;
  return Math.max(1, Math.round(end - c.created_at));
}

export const CouncilCard: React.FC<{
  council: CouncilView;
  topicKey: string;
}> = ({ council, topicKey }) => {
  const desktop: boolean = useIsDesktop();
  const live: boolean = isLive(council);
  const [open, setOpen] = useState<boolean>(() => live);
  const userToggled = useRef<boolean>(false);
  const prevStatus = useRef<string>(council.status);
  const [round, setRound] = useState<number>(() => (council.current_round >= 2 ? 2 : 1));
  const [activeKey, setActiveKey] = useState<string>(() => council.participants[0]?.key ?? '');
  const [compare, setCompare] = useState<boolean>(false);
  const [showBrief, setShowBrief] = useState<boolean>(false);
  const [stopping, setStopping] = useState<boolean>(false);

  // 自动折叠：从进行中变为已完成时，若用户没手动固定，自动收起为紧凑摘要条
  useEffect(() => {
    const wasLive = prevStatus.current === 'running' || prevStatus.current === 'synthesizing';
    prevStatus.current = council.status;
    if (wasLive && council.status === 'done' && !userToggled.current) {
      setOpen(false);
    }
  }, [council.status]);

  // 进入第 2 轮时自动切到第 2 轮 Tab
  useEffect(() => {
    if (council.stage === 'round_2') setRound(2);
  }, [council.stage]);

  const roundEntries: CouncilEntry[] = useMemo(
    () => council.entries.filter((e: CouncilEntry) => e.round === round),
    [council.entries, round],
  );

  // 如果当前选中模型没有内容但另一个已完成，首次自动选中第一个已完成模型方便边跑边看
  useEffect(() => {
    if (!roundEntries.length) return;
    const cur = roundEntries.find((e: CouncilEntry) => e.key === activeKey);
    if (!cur) {
      const firstDone = roundEntries.find((e: CouncilEntry) => e.status === 'done');
      setActiveKey((firstDone ?? roundEntries[0]).key);
    }
  }, [roundEntries, activeKey]);

  const r1Entries = useMemo(() => council.entries.filter((e: CouncilEntry) => e.round === 1), [council.entries]);
  const r2Entries = useMemo(() => council.entries.filter((e: CouncilEntry) => e.round === 2), [council.entries]);
  const r1Done = r1Entries.filter((e: CouncilEntry) => e.status === 'done').length;
  const r2Done = r2Entries.filter((e: CouncilEntry) => e.status === 'done').length;
  const totalP = council.participants.length || r1Entries.length;
  const participantNames = council.participants.map((p) => p.label).join('、');
  const dur = totalSeconds(council);
  const activeEntry = roundEntries.find((e: CouncilEntry) => e.key === activeKey) ?? roundEntries[0];

  const onToggle = (): void => {
    userToggled.current = true;
    setOpen(!open);
  };

  const onStop = async (): Promise<void> => {
    setStopping(true);
    await sendAndWait(
      { op_id: newOpId(), kind: 'council_stop', topic_key: topicKey, payload: { council_id: council.id } },
      '已发出：停止多模型讨论',
    );
    setStopping(false);
  };

  const statusText: string =
    council.status === 'running'
      ? council.stage === 'briefing'
        ? '主模型正在收集话题与代码背景'
        : council.stage === 'round_2'
          ? '第 2 轮交叉互评中'
          : '第 1 轮独立评审中'
      : council.status === 'synthesizing'
        ? '主模型正在汇总定稿'
        : council.status === 'done'
          ? '多模型讨论做完了'
          : council.status === 'stopped'
            ? '多模型讨论已停止'
            : '多模型讨论未能完成';

  const hasBriefStage: boolean = council.stage === 'briefing' || !!council.brief;
  const briefStepClass: string = council.stage === 'briefing' ? 'active' : council.brief ? 'done' : '';
  const r1StepClass: string =
    council.stage === 'briefing'
      ? ''
      : council.stage === 'round_1'
        ? 'active'
        : 'done';
  const r2StepClass =
    council.stage === 'round_2'
      ? 'active'
      : council.stage === 'synthesizing' || council.stage === 'done'
        ? 'done'
        : '';
  const synthStepClass =
    council.stage === 'synthesizing' ? 'active' : council.stage === 'done' ? 'done' : '';

  const renderEntry = (entry: CouncilEntry, showHeader: boolean): React.ReactNode => {
    const part = council.participants.find((p) => p.key === entry.key);
    const roundWord = entry.round === 1 ? '第 1 轮独立评审' : '第 2 轮交叉互评';
    return (
      <div key={`${entry.round}-${entry.key}`}>
        {showHeader ? (
          <div className="mc-entry-hd">
            <b>{entry.label}</b>
            {part?.harness_title ? <span>{part.harness_title}</span> : null}
            <span>· {roundWord}</span>
            {entry.seconds ? <span>· {fmtDur(entry.seconds)}</span> : null}
          </div>
        ) : null}
        {entry.status === 'done' && entry.body ? (
          <Md body={entry.body} dim={false} />
        ) : entry.status === 'running' ? (
          <div className="mc-empty">
            <Loader2 className="mc-spin" style={{ width: 14, height: 14, color: 'var(--a1)' }} />
            <span>{entry.label} 正在思考并审阅上下文…</span>
          </div>
        ) : entry.status === 'pending' ? (
          <div className="mc-empty">
            <span>等待第 1 轮全部完成后开始互评…</span>
          </div>
        ) : (
          <div className="mc-empty">
            <AlertTriangle style={{ width: 14, height: 14, color: 'var(--wait)' }} />
            <span>{entry.error || '本轮未返回结果'}</span>
          </div>
        )}
      </div>
    );
  };

  return (
    <div className={`mc-card${open ? ' open' : ''}${live ? ' is-live' : ''}`} data-council={council.id} data-testid="council-card">
      <div className="mc-card-bar">
        <button type="button" className="mc-card-toggle" onClick={onToggle} aria-expanded={open}>
          {open ? <ChevronDown /> : <ChevronRight />}
          <Sparkles className="mc-spark" />
          <span className="mc-card-summary">
            <b>{statusText}</b>
            {' · '}
            {council.rounds} 轮
            {ANGLE_LABEL[council.angle] ? ` · ${ANGLE_LABEL[council.angle]}` : ''}
            {participantNames ? ` · ${participantNames}` : ''}
            {dur ? `（${fmtDur(dur)}）` : ''}
          </span>
          <span className="mc-card-expand">{open ? '收起' : '展开原始讨论'}</span>
        </button>
        {live && council.status === 'running' ? (
          <ConfirmButton className="btn sm" confirm="确认停止" onConfirm={() => void onStop()} disabled={stopping} title="停止受邀模型的剩余评审。停了接不回来，要再点一下">
            <Square style={{ width: 11, height: 11 }} />
            {stopping ? '停止中…' : '停止'}
          </ConfirmButton>
        ) : null}
      </div>

      {open ? (
        <>
          <div className="mc-stepper">
            {hasBriefStage ? (
              <>
                <span className={`mc-step ${briefStepClass}`}>
                  {briefStepClass === 'done' ? <CheckCircle2 /> : <Loader2 className="mc-spin" />}
                  ⓪ 背景收集
                </span>
                <span className="mc-arrow">→</span>
              </>
            ) : null}
            <span className={`mc-step ${r1StepClass}`}>
              {r1StepClass === 'done' ? <CheckCircle2 /> : r1StepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
              ① 独立评审 {r1Done}/{totalP}
            </span>
            {council.rounds >= 2 ? (
              <>
                <span className="mc-arrow">→</span>
                <span className={`mc-step ${r2StepClass}`}>
                  {r2StepClass === 'done' ? <CheckCircle2 /> : r2StepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
                  ② 交叉互评 {r2Done}/{totalP}
                </span>
              </>
            ) : null}
            <span className="mc-arrow">→</span>
            <span className={`mc-step ${synthStepClass}`}>
              {synthStepClass === 'done' ? <CheckCircle2 /> : synthStepClass === 'active' ? <Loader2 className="mc-spin" /> : null}
              {council.rounds >= 2 ? '③' : '②'} 主模型汇总
            </span>
          </div>

          <div className="mc-toolbar">
            <div className="mc-tabs" role="tablist" aria-label="受邀模型发言">
              {roundEntries.map((entry: CouncilEntry) => (
                <button
                  type="button"
                  role="tab"
                  key={entry.key}
                  aria-selected={!compare && activeEntry?.key === entry.key}
                  className={`mc-tab st-${entry.status}${!compare && activeEntry?.key === entry.key ? ' on' : ''}`}
                  onClick={() => {
                    setCompare(false);
                    setShowBrief(false);
                    setActiveKey(entry.key);
                  }}
                >
                  {statusIcon(entry.status)}
                  <span>{entry.label}</span>
                  {entry.status === 'done' && entry.seconds ? (
                    <span className="mc-tab-sec">{fmtDur(entry.seconds)}</span>
                  ) : entry.status === 'running' ? (
                    <span className="mc-tab-sec">思考中</span>
                  ) : entry.status === 'failed' ? (
                    <span className="mc-tab-sec">出错</span>
                  ) : entry.status === 'skipped' ? (
                    <span className="mc-tab-sec">已跳过</span>
                  ) : null}
                </button>
              ))}
            </div>
            <div className="mc-controls">
              {council.brief ? (
                <button
                  type="button"
                  className={`mc-pill-btn${showBrief ? ' on' : ''}`}
                  style={showBrief ? { borderColor: 'var(--a1)', color: 'var(--a1)' } : undefined}
                  onClick={() => {
                    setShowBrief(!showBrief);
                    if (!showBrief) setCompare(false);
                  }}
                  title="查看分发给各受邀模型的背景事实包"
                >
                  背景事实包
                </button>
              ) : null}
              {council.rounds >= 2 ? (
                <div className="mc-seg" role="group" aria-label="轮次切换">
                  <button type="button" className={round === 1 ? 'on' : undefined} onClick={() => { setShowBrief(false); setRound(1); }}>第 1 轮</button>
                  <button type="button" className={round === 2 ? 'on' : undefined} onClick={() => { setShowBrief(false); setRound(2); }}>第 2 轮</button>
                </div>
              ) : null}
              {desktop && roundEntries.length >= 2 ? (
                <button
                  type="button"
                  className={`mc-pill-btn${compare ? ' on' : ''}`}
                  style={compare ? { borderColor: 'var(--a1)', color: 'var(--a1)' } : undefined}
                  onClick={() => {
                    const next = !compare;
                    setCompare(next);
                    if (next) setShowBrief(false);
                  }}
                  title="并排对比各模型同一轮的观点"
                >
                  <Columns2 style={{ width: 12, height: 12 }} />
                  并排对比
                </button>
              ) : null}
            </div>
          </div>

          {council.error ? (
            <div className="mc-body"><div className="mc-err">{council.error}</div></div>
          ) : council.stage === 'briefing' ? (
            <div className="mc-body">
              <div className="mc-empty">
                <Loader2 className="mc-spin" style={{ width: 14, height: 14, color: 'var(--a1)' }} />
                <span>主模型正在只读检索工作区关键代码与话题产物，生成统一的评审背景事实包…</span>
              </div>
              {council.brief ? <Md body={council.brief} dim={false} /> : null}
            </div>
          ) : showBrief && council.brief ? (
            <div className="mc-body">
              <div className="mc-entry-hd">
                <b>评审背景事实包</b>
                <span>· 已同步提供给所有受邀模型</span>
              </div>
              <Md body={council.brief} dim={false} />
            </div>
          ) : compare && desktop && roundEntries.length >= 2 ? (
            <div className="mc-compare">
              {roundEntries.map((entry: CouncilEntry) => (
                <div className="mc-col" key={entry.key}>
                  {renderEntry(entry, true)}
                </div>
              ))}
            </div>
          ) : activeEntry ? (
            <div className="mc-body">
              {renderEntry(activeEntry, true)}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
};
