import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ChevronDown, ChevronRight, ExternalLink, RefreshCw } from 'lucide-react';
import type {
  DeliveryPipeline,
  SettingsAbout,
  UpgradeBlocker,
  UpgradeChange,
  UpgradeData,
  UpgradePayload,
  UpgradeRelease,
} from '@shared/api.interface';
import { newOpId, useUpgrade } from '@client/src/hooks/use-workbench';
import { Badge, StatusBadge, TopicTag } from '@client/src/components/ui/badge';
import { Button } from '@client/src/components/ui/button';
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from '@client/src/components/ui/collapsible';
import { clock, shortTime } from './format';
import { useOutboxOp, type OutboxOp } from './sendOp';
import { AboutTab } from './settings/AboutTab';
import { HOSTING_WORD } from './about';
import { useTick } from './ui';
import {
  blockedLine,
  blockerItems,
  canCheck,
  channelLabel,
  checkedLine,
  cleanWebText,
  confirmWords,
  lastBlockerItems,
  lastLine,
  moreChanges,
  receiptShown,
  releaseHashLine,
  runState,
  summarizeChanges,
  upgradeHeadline,
  versionLine,
  webLine,
} from './upgrade';
import {
  buildAlignCard,
  buildLandedList,
  buildPipelineStepper,
  buildQueueList,
  extractTopicNumber,
  type AlignCardView,
  type LandedRowView,
  type PipelineStepperView,
  type QueueRowView,
  type StepperStageView,
  type StepperSubStep,
} from './deliveryPipeline';
import './upgrade.css';

/* 设置页「更新」页签（数据约定 v39 / v71 / v92）：现网和最新的版本号、更新通道、实时交付步进条与前后端版本对齐提示卡、
 * 结构化发布说明、网页会不会跟着更新。「全部更新」把机器人和网页一起换成新版，「检查更新」叫 Covey 马上查一次。
 * 两颗按钮都发 upgrade 操作，按钮锁到回执（useOutboxOp），之后的进度看条目的 running、last 与 pipeline。 */

const BlockerList: React.FC<{ items: UpgradeBlocker[]; testId: string }> = ({ items, testId }) => {
  if (!items.length) return null;
  return (
    <ul className="up-blockers" data-testid={testId} role="status">
      {items.map((item: UpgradeBlocker, idx: number) => (
        <li key={`${item.code}-${idx}`} className="up-blocker">
          <div className="up-blocker-t">{item.title}</div>
          {item.detail ? <div className="up-blocker-d">{item.detail}</div> : null}
          {item.action ? <div className="up-blocker-a">建议：{item.action}</div> : null}
        </li>
      ))}
    </ul>
  );
};

const ReleaseBlock: React.FC<{ rel: UpgradeRelease }> = ({ rel }) => (
  <div className="up-rel" data-testid="upgrade-release">
    <div className="up-rel-h">
      <span className="pill tone-result">{rel.version}</span>
      {rel.date ? <span className="st-faint">{rel.date}</span> : null}
      {rel.title ? <span className="up-rel-t">{rel.title}</span> : null}
    </div>
    {rel.highlights.length ? (
      <ul className="up-rel-ul">
        {rel.highlights.map((item: string, idx: number) => <li key={idx}>{item}</li>)}
      </ul>
    ) : null}
    {rel.breaking?.length ? (
      <div className="up-rel-brk">
        <span className="up-rel-bl">升级注意：</span>
        <span>{rel.breaking.join('；')}</span>
      </div>
    ) : null}
  </div>
);

const ChangeRow: React.FC<{ c: UpgradeChange }> = ({ c }) => (
  <li className="up-ch">
    <span className="up-sha short">{c.sha.slice(0, 8)}</span>
    <span className="up-subj">{c.subject || '（没有说明）'}</span>
    <span className="up-meta short">{c.repo}{c.at ? ` · ${shortTime(c.at)}` : ''}</span>
  </li>
);

const Tail: React.FC<{ lines: string[]; log: string }> = ({ lines, log }) => {
  const [open, setOpen] = useState<boolean>(false);
  if (!lines.length) return null;
  return (
    <div className="up-tail">
      <button type="button" className="st-link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown /> : <ChevronRight />}升级输出最后 {lines.length} 行
      </button>
      {open ? <pre className="up-pre">{[...lines, ...(log ? [`（日志文件：${log}）`] : [])].join('\n')}</pre> : null}
    </div>
  );
};

const BranchChip: React.FC<{ name: string }> = ({ name }) => {
  const num: number | null = extractTopicNumber(name);
  if (num) return <TopicTag number={num} title={name} />;
  return <span className="up-branch-chip short" title={name}>{name}</span>;
};

const DeliveryAlignCard: React.FC<{
  card: AlignCardView;
  canCheckNow: boolean;
  onCheck: () => void;
  onRefresh: () => void;
}> = ({ card, canCheckNow, onCheck, onRefresh }) => {
  const hasRevs: boolean = Boolean(card.bridgeShort || card.webShort);
  return (
    <section
      className={`up-align tone-${card.tone}`}
      data-testid="upgrade-align-card"
      data-align-state={card.state}
      role="status"
    >
      <div className="up-align-main">
        <StatusBadge status={card.statusBadge} label={card.badgeLabel} className="up-align-icon" />
        <div className="up-align-body">
          <div className="up-align-h">
            <span className="up-align-t">{card.title}</span>
            <Badge tone={card.tone}>{card.badgeLabel}</Badge>
          </div>
          <p className="up-align-d">{card.detail}</p>
          {hasRevs ? (
            <div className="up-align-revs" data-testid="upgrade-align-revs">
              {card.bridgeShort ? <span>Bridge <code className="up-code">{card.bridgeShort}</code></span> : null}
              {card.bridgeShort && card.webShort ? <span className="up-rev-sep" aria-hidden="true">·</span> : null}
              {card.webShort ? <span>网页 <code className="up-code">{card.webShort}</code></span> : <span>网页未上报</span>}
            </div>
          ) : null}
        </div>
      </div>
      {card.canRefresh || (card.canCheck && canCheckNow) || card.approvalUrl ? (
        <div className="up-align-acts">
          {card.canRefresh ? (
            <Button
              type="button"
              variant={card.state === 'stale_tabs' ? 'brand' : 'secondary'}
              size="sm"
              onClick={onRefresh}
              data-testid="upgrade-align-refresh"
            >
              <RefreshCw aria-hidden="true" />
              刷新页面
            </Button>
          ) : null}
          {card.canCheck && canCheckNow ? (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={onCheck}
              data-testid="upgrade-align-check"
            >
              重新检查
            </Button>
          ) : null}
          {card.approvalUrl ? (
            <a
              href={card.approvalUrl}
              target="_blank"
              rel="noreferrer"
              className="up-align-link"
              data-testid="upgrade-align-approval"
            >
              <span>前往审批</span>
              <ExternalLink aria-hidden="true" />
            </a>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};

const LandedRow: React.FC<{ row: LandedRowView }> = ({ row }) => (
  <li className={`up-landed-row${row.inFlight ? ' is-active' : ''}`} data-testid="pipeline-landed-row" data-stage={row.stage || row.state}>
    <span className="up-landed-id">
      <BranchChip name={row.name} />
      {row.commitShort ? <code className="up-code">{row.commitShort}</code> : null}
    </span>
    <Badge tone={row.tone}>{row.stageLabel}</Badge>
    <span className="up-landed-words">{row.words}</span>
  </li>
);

const DeliveryPipelineSection: React.FC<{
  pipeline: DeliveryPipeline;
  now: number;
  canCheckNow: boolean;
  onCheck: () => void;
  onRefresh: () => void;
}> = ({ pipeline, now, canCheckNow, onCheck, onRefresh }) => {
  const stepper: PipelineStepperView | null = useMemo(() => buildPipelineStepper(pipeline, now), [pipeline, now]);
  const alignCard: AlignCardView | null = useMemo(() => buildAlignCard(pipeline.align), [pipeline.align]);
  const queueList = useMemo(() => buildQueueList(pipeline), [pipeline]);
  const landedList = useMemo(() => buildLandedList(pipeline, 5), [pipeline]);
  const [detailOpen, setDetailOpen] = useState<boolean>(Boolean(stepper?.hasActiveDetail));
  const [landedMoreOpen, setLandedMoreOpen] = useState<boolean>(false);

  const testStage: StepperStageView | undefined = stepper?.stages.find((s: StepperStageView) => s.key === 'test');
  const landStage: StepperStageView | undefined = stepper?.stages.find((s: StepperStageView) => s.key === 'land');
  const hasDetailContent: boolean = Boolean(
    (testStage && (testStage.steps.length > 0 || testStage.scope || testStage.skipped.length > 0))
    || (landStage && landStage.batch.length > 0),
  );

  if (!stepper && !alignCard) return null;

  const colCount: number = stepper ? Math.min(5, Math.max(3, stepper.stages.length)) : 3;

  return (
    <div className="up-pipe-wrap" data-testid="upgrade-delivery-section">
      {alignCard ? (
        <DeliveryAlignCard
          card={alignCard}
          canCheckNow={canCheckNow}
          onCheck={onCheck}
          onRefresh={onRefresh}
        />
      ) : null}

      {stepper ? (
        <section className="up-pipe" data-testid="upgrade-pipeline" data-role={stepper.role}>
          <div className="up-pipe-h">
            <div className="up-pipe-hl">
              <span className="up-pipe-t">实时交付进度</span>
              <Badge tone="neutral">{stepper.roleLabel}</Badge>
            </div>
            {stepper.liveShort ? (
              <span className="up-pipe-live">
                现网 <code className="up-code">{stepper.liveShort}</code>
              </span>
            ) : null}
          </div>

          <ol className={`up-stepper cols-${colCount}`} data-testid="pipeline-stepper">
            {stepper.stages.map((stage: StepperStageView, idx: number) => {
              const isLast: boolean = idx === stepper.stages.length - 1;
              const detailText: string = stage.soak ? stage.soak.summary : stage.detail;
              return (
                <li
                  key={stage.key || idx}
                  className={`up-step is-${stage.state}`}
                  data-testid={`pipeline-stage-${stage.key}`}
                  data-state={stage.state}
                >
                  <div className="up-step-track">
                    <StatusBadge status={stage.statusBadge} label={`${stage.label}：${stage.stateWord}`} />
                    {!isLast ? <span className={`up-step-rail is-${stage.state}`} aria-hidden="true" /> : null}
                  </div>
                  <div className="up-step-body">
                    <div className="up-step-head">
                      <span className="up-step-label">{stage.label}</span>
                      <span className={`up-step-state tone-${stage.tone}`}>{stage.stateWord}</span>
                    </div>
                    {detailText ? <p className="up-step-detail">{detailText}</p> : null}
                    {stage.soak ? (
                      <div
                        className="up-soak"
                        data-testid="pipeline-soak-bar"
                        role="progressbar"
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={stage.soak.percent}
                        aria-label={`stable 观察进度 ${stage.soak.percent}%`}
                      >
                        <span className={`up-soak-fill${stage.soak.ready ? ' is-ready' : ''}`} style={{ width: `${stage.soak.percent}%` }} />
                      </div>
                    ) : null}
                    {stage.batch.length > 0 ? (
                      <div className="up-step-chips">
                        {stage.batch.map((b: string) => <BranchChip key={b} name={b} />)}
                      </div>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ol>

          {hasDetailContent ? (
            <div className="up-pipe-detail">
              <Collapsible open={detailOpen} onOpenChange={setDetailOpen}>
                <CollapsibleTrigger className="up-pipe-toggle" data-testid="pipeline-detail-toggle">
                  <span>
                    {testStage?.scope ? `测试明细 · ${testStage.scope}` : '本轮步骤明细'}
                    {testStage?.coreShort ? `（${testStage.coreShort}）` : ''}
                  </span>
                </CollapsibleTrigger>
                <CollapsiblePanel>
                  <div className="up-pipe-detail-body" data-testid="pipeline-detail-panel">
                    {testStage?.scopeWhy ? (
                      <p className="up-pipe-scope">测试范围：{testStage.scope}（{testStage.scopeWhy}）</p>
                    ) : null}
                    {testStage && testStage.steps.length > 0 ? (
                      <ol className="up-substeps">
                        {testStage.steps.map((sub: StepperSubStep) => (
                          <li key={sub.key} className={`up-substep is-${sub.state}`}>
                            <StatusBadge status={sub.statusBadge} label={`${sub.label}：${sub.stateWord}`} className="size-[18px] [&_svg]:size-3" />
                            <span className="up-sub-l">{sub.label}</span>
                            <span className={`up-sub-st tone-${sub.tone}`}>{sub.stateWord}</span>
                            {sub.detail ? <span className="up-sub-d">{sub.detail}</span> : null}
                          </li>
                        ))}
                      </ol>
                    ) : null}
                    {testStage && testStage.skipped.length > 0 ? (
                      <div className="up-skipped">
                        <div className="up-sub-h">本轮跳过</div>
                        <ul className="up-skipped-list">
                          {testStage.skipped.map((sk, idx: number) => (
                            <li key={`${sk.what}-${idx}`}>
                              <span className="up-skipped-w">{sk.what}</span>
                              {sk.why ? <span className="up-skipped-y">：{sk.why}</span> : null}
                            </li>
                          ))}
                        </ul>
                        {testStage.skippedMore > 0 ? (
                          <p className="up-pipe-more">另有 {testStage.skippedMore} 项已跳过未列出</p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </CollapsiblePanel>
              </Collapsible>
            </div>
          ) : null}

          {queueList.items.length > 0 ? (
            <div className="up-pipe-sub" data-testid="pipeline-queue">
              <div className="up-sub-h">
                <span>排队等下一轮自动上线</span>
                <Badge tone="warn" count={queueList.items.length + queueList.more} />
              </div>
              <ul className="up-queue-list">
                {queueList.items.map((item: QueueRowView, idx: number) => (
                  <li key={`${item.commitShort}-${idx}`} className="up-queue-row">
                    {item.commitShort ? <code className="up-code">{item.commitShort}</code> : null}
                    <span className="up-queue-branches">
                      {item.branches.length > 0
                        ? item.branches.map((b: string) => <BranchChip key={b} name={b} />)
                        : <span className="st-faint">待发布批次</span>}
                    </span>
                    {item.at ? <span className="up-queue-at short">{item.at.slice(11, 16) || item.at}</span> : null}
                  </li>
                ))}
              </ul>
              {queueList.more > 0 ? (
                <p className="up-pipe-more">另有 {queueList.more} 批更早排队未列出</p>
              ) : null}
            </div>
          ) : null}

          {landedList.primary.length > 0 ? (
            <div className="up-pipe-sub" data-testid="pipeline-landed">
              <div className="up-sub-h">
                <span>最近合入批次</span>
                <span className="st-faint">{landedList.primary.length + landedList.rest.length + landedList.more} 份</span>
              </div>
              <ul className="up-landed-list">
                {landedList.primary.map((row: LandedRowView, idx: number) => (
                  <LandedRow key={`${row.name}-${row.commitShort}-${idx}`} row={row} />
                ))}
              </ul>
              {landedList.rest.length > 0 ? (
                <Collapsible open={landedMoreOpen} onOpenChange={setLandedMoreOpen}>
                  <CollapsibleTrigger className="up-pipe-toggle" data-testid="pipeline-landed-toggle">
                    <span>{landedMoreOpen ? '收起更早合入批次' : `展开其余 ${landedList.rest.length} 份合入批次`}</span>
                  </CollapsibleTrigger>
                  <CollapsiblePanel>
                    <ul className="up-landed-list up-landed-rest">
                      {landedList.rest.map((row: LandedRowView, idx: number) => (
                        <LandedRow key={`${row.name}-${row.commitShort}-r${idx}`} row={row} />
                      ))}
                    </ul>
                  </CollapsiblePanel>
                </Collapsible>
              ) : null}
              {landedList.more > 0 ? (
                <p className="up-pipe-more">还有 {landedList.more} 份更早合入记录未列出</p>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}
    </div>
  );
};

const Buttons: React.FC<{ d: UpgradeData; run: OutboxOp; check: OutboxOp }> = ({ d, run, check }) => {
  const [asking, setAsking] = useState<boolean>(false);
  const go = runState(d);
  const busy: boolean = run.busy || check.busy;
  const confirm: string = confirmWords(d);
  if (asking) {
    return (
      <div className="up-confirm" role="group" aria-label="确认全部更新">
        <span className="up-cq">{confirm || '确认更新机器人和网页到最新版本？'}</span>
        <span className="up-acts">
          <button
            type="button"
            className="btn sm pri"
            disabled={busy || !go.ok}
            onClick={() => {
              setAsking(false);
              void run.run({ op_id: newOpId(), kind: 'upgrade', payload: { action: 'run' } satisfies UpgradePayload });
            }}
          >
            确认更新
          </button>
          <button type="button" className="btn sm txt" onClick={() => setAsking(false)}>取消</button>
        </span>
      </div>
    );
  }
  return (
    <div className="up-acts">
      <button type="button" className="btn pri" disabled={busy || !go.ok} title={go.ok ? '将机器人和网页更新至最新版本' : go.why} onClick={() => setAsking(true)}>
        全部更新
      </button>
      <button
        type="button"
        className="btn"
        disabled={busy || !canCheck(d)}
        title="立即检查是否有新版本"
        onClick={() => void check.run({ op_id: newOpId(), kind: 'upgrade', payload: { action: 'check' } satisfies UpgradePayload })}
      >
        检查更新
      </button>
    </div>
  );
};

export const UpgradePanel: React.FC<{ about?: SettingsAbout | null; aboutOpenDefault?: boolean }> = ({ about, aboutOpenDefault = false }) => {
  const loc = useLocation();
  const q = useUpgrade();
  const now: number = useTick(30000);
  const run: OutboxOp = useOutboxOp('upgrade:run');
  const check: OutboxOp = useOutboxOp('upgrade:check');
  const [showRaw, setShowRaw] = useState<boolean>(false);
  const [aboutOpen, setAboutOpen] = useState<boolean>(aboutOpenDefault);
  const aboutRef = useRef<HTMLElement>(null);
  const scrolledKeyRef = useRef<string>('');
  const d: UpgradeData | undefined = q.data?.data;
  useEffect(() => {
    if (!aboutOpenDefault || !about) return;
    if (scrolledKeyRef.current === loc.key) return;
    scrolledKeyRef.current = loc.key;
    setAboutOpen(true);
    window.requestAnimationFrame(() => aboutRef.current?.scrollIntoView({ block: 'start' }));
  }, [aboutOpenDefault, about, loc.key]);
  const aboutSection: React.ReactNode = about ? (
    <section ref={aboutRef} id="upgrade-about" className="up-about" data-testid="upgrade-about">
      <button
        type="button"
        className="ws-adv-toggle"
        aria-expanded={aboutOpen}
        onClick={() => setAboutOpen((v: boolean) => !v)}
        data-testid="upgrade-about-toggle"
      >
        {aboutOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        <span>关于本机</span>
        <span className="ws-adv-sub">主机 · 运行环境 · 托管 · 扩展</span>
      </button>
      {aboutOpen ? (
        <div className="up-about-body">
          <AboutTab about={about} embedded />
        </div>
      ) : null}
    </section>
  ) : null;
  if (!d) {
    return (
      <>
        <p className="st-faint">{q.isLoading ? '读取中…' : '版本信息还没同步过来'}</p>
        {aboutSection}
      </>
    );
  }
  const web: string = webLine(d);
  const last = lastLine(d, now);
  const checked: string = checkedLine(d, now);
  const more: number = moreChanges(d);
  const summary: string = summarizeChanges(d);
  const chText: string = channelLabel(d.channel);
  const hashLine: string = releaseHashLine(d);
  const releases: UpgradeRelease[] = d.releases ?? [];
  const blockers: UpgradeBlocker[] = blockerItems(d);
  const lastBlockers: UpgradeBlocker[] = lastBlockerItems(d);
  const said: string = receiptShown(run.phase) ? run.line : receiptShown(check.phase) ? check.line : '';
  const saidBad: boolean = run.phase === 'failed' || run.phase === 'unsent' || check.phase === 'failed' || check.phase === 'unsent';
  const webKindText: string = d.web ? (d.web.kind === 'miaoda' ? '托管网页' : d.web.kind === 'selfhost' ? '自托管网页' : '网页工作台') : '未启用网页同步';
  const webStatusText: string = web || (d.web ? (d.web.current || !d.available ? '已是最新' : (d.web.manual ? '需手动更新' : '可同步更新')) : '当前只更新机器人');
  const canCheckNow: boolean = !(run.busy || check.busy) && canCheck(d);
  const triggerCheck = (): void => {
    void check.run({ op_id: newOpId(), kind: 'upgrade', payload: { action: 'check' } satisfies UpgradePayload });
  };
  const triggerRefresh = (): void => {
    window.location.reload();
  };
  return (
    <>
      <div className="st-list">
        <div className="st-r up-head">
          <div className="up-hl">
            <span className={`up-big${d.available || d.running ? ' on' : ''}`}>{upgradeHeadline(d)}</span>
            {chText ? <span className="pill tone-idle" data-testid="upgrade-channel">{chText}通道</span> : null}
            {/* release 号里的连字符换成不断行的（U+2011），只在空格处换行 */}
            <span className="st-faint">{versionLine(d).replace(/-/g, '\u2011')}</span>
            {checked ? <span className="st-faint">{checked}</span> : null}
          </div>
          <Buttons d={d} run={run} check={check} />
          {said ? <div className={`st-rc${saidBad ? ' bad' : ''}`} role={saidBad ? 'alert' : 'status'}>{said}</div> : null}
          {d.error ? <div className="st-rc bad">上次检查失败：{cleanWebText(d.error)}</div> : null}
          {blockers.length ? <BlockerList items={blockers} testId="upgrade-blockers" /> : d.blocked ? <div className="up-warn" role="status">{blockedLine(d)}</div> : null}
        </div>
        {d.running ? (
          <div className="st-r up-run">
            <div className="st-l">更新中</div>
            <div className="up-v">
              <span className="st-usev">{d.running.started_at ? `${clock(d.running.started_at)} 开始` : '已开始'}，重启期间页面会短暂重连</span>
            </div>
          </div>
        ) : null}
        {last ? (
          <div className="st-r">
            <div className="st-l">上次更新</div>
            <div className="up-v">
              <span className={last.bad ? 'up-bad' : last.tone === 'warn' ? 'st-warn' : 'st-usev'} data-testid="upgrade-last-line">{last.text}</span>
              <BlockerList items={lastBlockers} testId="upgrade-last-blockers" />
              <Tail lines={d.last?.tail ?? []} log={d.last?.log ?? ''} />
            </div>
          </div>
        ) : null}
      </div>

      {d.pipeline ? (
        <DeliveryPipelineSection
          pipeline={d.pipeline}
          now={now}
          canCheckNow={canCheckNow}
          onCheck={triggerCheck}
          onRefresh={triggerRefresh}
        />
      ) : null}

      <div className="up-comps" data-testid="upgrade-components">
        <div className="up-comp">
          <div className="up-comp-h">
            <span>机器人服务</span>
            <span className={`pill ${d.running ? 'tone-running' : d.available && d.bridge ? 'tone-waiting' : 'tone-result'}`}>
              {d.running ? '更新中' : d.available && d.bridge ? '有新版本' : '已是最新'}
            </span>
          </div>
          <div className="up-comp-v">{versionLine(d).replace(/-/g, '\u2011')}</div>
          <div className="up-comp-s">
            {d.available && d.bridge ? '升级时平滑重启，不会打断正在跑的话题' : '运行正常'}
            {hashLine ? ` · ${hashLine}` : ''}
          </div>
        </div>
        <div className="up-comp">
          <div className="up-comp-h">
            <span>网页工作台</span>
            <span className={`pill ${d.web && !d.web.current && d.available ? 'tone-waiting' : 'tone-result'}`}>
              {d.web ? (d.web.current || !d.available ? '已是最新' : d.web.manual ? '手动更新' : '可同步更新') : '独立维护'}
            </span>
          </div>
          <div className="up-comp-v">{webKindText}</div>
          <div className="up-comp-s">{webStatusText}</div>
        </div>
      </div>
      {about?.hosting ? (
        <div className="up-host" data-testid="upgrade-hosting-row">
          <span className="up-host-l">运行环境托管</span>
          <span className={`pill ${HOSTING_WORD[about.hosting.status]?.tone ?? 'tone-waiting'}`}>
            {HOSTING_WORD[about.hosting.status]?.word ?? '没核实'}
          </span>
          <span className="up-host-s">{about.hosting.summary}{about.hosting.next ? `；${about.hosting.next}` : ''}</span>
        </div>
      ) : null}

      {releases.length ? (
        <div className="up-rels" data-testid="upgrade-releases">
          {releases.map((rel: UpgradeRelease) => <ReleaseBlock key={rel.version} rel={rel} />)}
        </div>
      ) : null}

      {d.changes.length ? (
        <>
          <div className="up-summary" data-testid="upgrade-summary">
            <span className="up-summary-t">{summary}</span>
            <button type="button" className="st-link" aria-expanded={showRaw} onClick={() => setShowRaw((v: boolean) => !v)} data-testid="upgrade-raw-toggle">
              {showRaw ? <ChevronDown /> : <ChevronRight />}
              {showRaw ? '收起原始提交记录' : `查看原始提交记录（${d.changes.length} 条）`}
            </button>
          </div>
          {showRaw ? (
            <>
              <ul className="st-list up-list" data-testid="upgrade-raw-list">
                {d.changes.map((c: UpgradeChange) => <ChangeRow key={`${c.repo}:${c.sha}`} c={c} />)}
              </ul>
              {more ? <p className="st-note">还有 {more} 个更早的提交没列出</p> : null}
            </>
          ) : null}
        </>
      ) : null}

      <p className="st-note">
        定时自动升级可在<Link className="st-inline-link" to="/settings/general">「通用」</Link>里改。
      </p>

      {aboutSection}
    </>
  );
};
