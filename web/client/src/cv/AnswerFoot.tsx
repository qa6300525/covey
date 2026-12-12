import React, { useCallback, useContext, useState, useSyncExternalStore } from 'react';
import {
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronRight,
  Columns2,
  Copy,
  CornerUpLeft,
  ExternalLink,
  FileText,
  Forward,
  GitCommitHorizontal,
  MoreHorizontal,
  Paperclip,
  Share2,
} from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from '@/components/ui/menu';
import type { ArtifactItem, SnapshotTopic, StartedTopic, TurnRanWith, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useMemoryIndex, useWebOps } from '@client/src/hooks/use-workbench';
import { Sheet } from './m/Sheet';
import { NoteExcerptCtx } from './noteExcerptCtx';
import { artifactFold, fileSize, type ArtifactFold as Fold } from './artifactList';
import { rememberTopicHint } from './archiveFetchState';
import { canPreviewArtifact } from './artifactModel';
import { ArtifactFileIcon } from './ArtifactIcon';
import { openArtifactInSplit, openArtifactPreview } from './artifactStore';
import { registerArtifactMeta } from './docCache';
import { artifactDocPath, artifactRefKey } from './docRoute';
import { useSplitViewport } from './splitLayout';
import { codeHref, turnMemoryRows, type TurnMemoryRow } from './memoryCenter';
import { harnessName, isRunning, isWaiting, turnStats } from './lib';
import { useFold } from './foldMemory';
import { fmtDur, fmtTok } from './format';
import { criteriaSummary, deliveryBits } from './deliveryWords';
import { stripLegacyGreyNote } from './replyVariant';
import './webops.css';
import './launch.css';
import './act.css';
import './artifacts.css';
import { copyText } from '@client/src/lib/clipboard';

/* 回答第 3 块（附带条）与第 4 块（尾行）：话题页、管家页、专项负责人对话以及展开后的动作行共用。 */

/** 回答下面一行的“输入”：Harness ｜ 供应商 ｜ 模型 ｜ 思考 ｜ 工作区 */
function inputBits(r: TurnRanWith | undefined): string[] {
  if (!r) return [];
  return [r.harness, r.provider, r.model, r.effort ? `思考 ${r.effort}` : '', r.workspace]
    .filter((x): x is string => !!x);
}

/** “输出”：用时 ｜ 速度 ｜ token ｜ 缓存命中 */
function outputBits(t: TurnView): string[] {
  const out: string[] = [];
  const secs: number | null | undefined = turnStats(t)?.seconds ?? t.seconds;
  if (secs) out.push(`用时 ${fmtDur(secs)}`);
  if (t.speed) out.push(`${Math.round(t.speed)} token/s`);
  if (t.usage?.total) out.push(`token ${fmtTok(t.usage.total)}`);
  const input: number = t.usage?.input ?? 0;
  if (input > 0 && t.usage?.cache_read !== undefined) out.push(`缓存命中 ${((t.usage.cache_read / input) * 100).toFixed(1)}%`);
  return out;
}

export interface TopicChipStatus {
  cls: ' wait' | ' run' | '';
  harnessTitle?: string;
}

const topicStatusMap = new Map<string, TopicChipStatus>();
const topicStatusListeners = new Map<string, Set<() => void>>();
const pendingStatusNotify = new Set<string>();
let lastSyncedTopics: readonly SnapshotTopic[] | null = null;

/** 按话题 key 读取附带条所需的轻量运行/等待状态与 Harness 显示名 */
export function getTopicChipStatus(key: string): TopicChipStatus | undefined {
  return topicStatusMap.get(key);
}

/** 按单个话题 key 订阅状态变化：仅当该话题的 wait/run 或 harness_title 真变化时才触发通知 */
export function subscribeTopicChipStatus(key: string, listener: () => void): () => void {
  let set: Set<() => void> | undefined = topicStatusListeners.get(key);
  if (!set) {
    set = new Set<() => void>();
    topicStatusListeners.set(key, set);
  }
  set.add(listener);
  return () => {
    const cur: Set<() => void> | undefined = topicStatusListeners.get(key);
    if (!cur) return;
    cur.delete(listener);
    if (cur.size === 0) topicStatusListeners.delete(key);
  };
}

/** 将最新快照话题同步进轻量状态索引；notify=false 可用于首帧预填，随后由 effect 统一派发通知 */
export function syncTopicStatusIndex(topics: readonly SnapshotTopic[] | undefined, notify = true): void {
  if (topics && topics !== lastSyncedTopics) {
    lastSyncedTopics = topics;
    const present = new Set<string>();
    for (const t of topics) {
      present.add(t.key);
      const cls: TopicChipStatus['cls'] = isWaiting(t) ? ' wait' : isRunning(t) ? ' run' : '';
      const harnessTitle: string | undefined = t.harness_title;
      const prev: TopicChipStatus | undefined = topicStatusMap.get(t.key);
      if (!prev || prev.cls !== cls || prev.harnessTitle !== harnessTitle) {
        topicStatusMap.set(t.key, { cls, harnessTitle });
        if (topicStatusListeners.has(t.key)) pendingStatusNotify.add(t.key);
      }
    }
    for (const key of topicStatusMap.keys()) {
      if (!present.has(key)) {
        topicStatusMap.delete(key);
        if (topicStatusListeners.has(key)) pendingStatusNotify.add(key);
      }
    }
  }
  if (!notify || !pendingStatusNotify.size) return;
  const keys: string[] = Array.from(pendingStatusNotify);
  pendingStatusNotify.clear();
  for (const key of keys) {
    const set: Set<() => void> | undefined = topicStatusListeners.get(key);
    if (set) for (const cb of set) cb();
  }
}

const StartedTopicChip = React.memo(function StartedTopicChip({ s }: { s: StartedTopic }) {
  const subscribe = useCallback((cb: () => void) => subscribeTopicChipStatus(s.key, cb), [s.key]);
  const getSnap = useCallback(() => getTopicChipStatus(s.key), [s.key]);
  const status: TopicChipStatus | undefined = useSyncExternalStore(subscribe, getSnap, getSnap);
  const cls: string = status?.cls ?? '';
  return (
    <Link
      to={`/topics/${encodeURIComponent(s.key)}`}
      state={{ topicHint: { number: s.number, title: s.title } }}
      data-topic-number={s.number > 0 ? String(s.number) : undefined}
      data-topic-title={s.title || undefined}
      onClick={() => rememberTopicHint(s.key, { number: s.number > 0 ? s.number : null, title: s.title })}
      className={`att-chip${cls}`}
    >
      <span className="att-chip-in">
        <span className="att-chip-t">
          → <b>T{s.number}</b> {s.title}
          {s.harness ? ` · ${harnessName(s.harness, status?.harnessTitle)}` : ''}
        </span>
      </span>
    </Link>
  );
});

/** 回答第 3 块：附带条，把开的话题、产物、改动与完成标准收成一排小块，点开看明细 */
export const TurnAttachments: React.FC<{ turn: TurnView; topicKey?: string }> = React.memo(function TurnAttachments({ turn, topicKey }) {
  const desktop: boolean = useIsDesktop();
  const topNav = useNavigate();
  const ops: readonly string[] | undefined = useWebOps();
  const { viewportWidth } = useSplitViewport();
  const started: StartedTopic[] = turn.started_topics ?? [];
  const artFold: Fold | null = artifactFold(turn.artifacts);
  const delivBits: string[] = deliveryBits(turn.delivery);
  const crit = criteriaSummary(turn.criteria);
  // 产物、交付、完成标准明细开没开记在本页（cv/foldMemory.ts）：这一轮重挂、进二级页再回来都照旧
  const [artOpen, setArtOpen] = useFold(`art|${turn.key}`, artFold ? artFold.open : false);
  const [delivOpen, setDelivOpen] = useFold(`deliv|${turn.key}`, false);
  const [critOpen, setCritOpen] = useFold(`crit|${turn.key}`, false);

  if (!started.length && !artFold && !delivBits.length && !crit.text) return null;

  const artShown: boolean = artFold ? artOpen : false;
  const hasDelivDetail: boolean = Boolean(turn.delivery?.verified);
  const validArtifacts: ArtifactItem[] = (turn.artifacts ?? []).filter((a: ArtifactItem) => !!a?.name);
  const effectiveTopicKey: string = turn.topic_key || topicKey || '';
  const jobId: string = turn.job_id !== null && turn.job_id !== undefined ? String(turn.job_id) : '';

  return (
    <div className="turn-atts" data-testid="turn-attachments">
      <div className="turn-atts-row">
        {started.map((s: StartedTopic) => (
          <StartedTopicChip key={s.key} s={s} />
        ))}

        {artFold ? (
          <button
            type="button"
            className={`att-chip${artShown ? ' on' : ''}${artFold.bad ? ' is-warn' : ''}`}
            aria-expanded={artShown}
            onClick={() => setArtOpen(!artShown)}
            data-testid="artifacts"
          >
            <span className="att-chip-in">
              {artShown ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <Paperclip aria-hidden="true" />
              <span className="att-chip-t">{artFold.title}</span>
              {artFold.bad ? <span className="att-chip-bad">· {artFold.bad}</span> : null}
            </span>
          </button>
        ) : null}

        {delivBits.length > 0 ? (
          hasDelivDetail ? (
            <button
              type="button"
              className={`att-chip${delivOpen ? ' on' : ''}`}
              aria-expanded={delivOpen}
              onClick={() => setDelivOpen(!delivOpen)}
              title={`自检：${turn.delivery?.verified ?? ''}`}
              data-testid="att-delivery"
            >
              <span className="att-chip-in">
                {delivOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                <GitCommitHorizontal aria-hidden="true" />
                <span className="att-chip-t">改动 · {delivBits.join(' · ')}</span>
              </span>
            </button>
          ) : (
            <span className="att-chip" data-testid="att-delivery">
              <span className="att-chip-in">
                <GitCommitHorizontal aria-hidden="true" />
                <span className="att-chip-t">改动 · {delivBits.join(' · ')}</span>
              </span>
            </span>
          )
        ) : null}

        {crit.text ? (
          <button
            type="button"
            className={`att-chip${critOpen ? ' on' : ''}${crit.unmet ? ' is-warn' : ''}`}
            aria-expanded={critOpen}
            onClick={() => setCritOpen(!critOpen)}
            data-testid="att-criteria"
          >
            <span className="att-chip-in">
              {critOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <span className="att-chip-t">完成标准 · {crit.text}</span>
            </span>
          </button>
        ) : null}
      </div>

      {artFold && artShown ? (
        <div className="att-panel" data-testid="att-artifacts-panel">
          <ul className="afiles-list">
            {validArtifacts.map((a: ArtifactItem, i: number) => {
              const previewable: boolean = Boolean(effectiveTopicKey) && canPreviewArtifact(a, jobId, ops);
              const refKey: string = previewable ? artifactRefKey(a) : '';
              const previewPath: string = previewable && refKey ? artifactDocPath(effectiveTopicKey, jobId, refKey) : '';
              if (previewable && previewPath) {
                return (
                  <li key={i} className="afiles-row" data-testid="artifact-row">
                    <a
                      href={previewPath}
                      className="afiles-main"
                      data-testid="artifact-preview-link"
                      title={desktop ? `页内预览 ${a.name}（Alt + 点击右侧分屏）` : `页内预览 ${a.name}`}
                      onPointerDown={() => {
                        registerArtifactMeta(effectiveTopicKey, jobId, refKey, {
                          name: a.name,
                          link: a.link,
                          size: a.size,
                        });
                      }}
                      onClick={(e: React.MouseEvent<HTMLAnchorElement>) => {
                        if (e.button !== 0 || e.ctrlKey || e.shiftKey || e.metaKey) return;
                        e.preventDefault();
                        e.stopPropagation();
                        if (desktop && e.altKey) {
                          openArtifactInSplit({
                            topicKey: effectiveTopicKey,
                            jobId,
                            item: a,
                            desktop,
                            viewportWidth,
                            navigate: topNav,
                          });
                          return;
                        }
                        openArtifactPreview({
                          topicKey: effectiveTopicKey,
                          jobId,
                          item: a,
                          desktop,
                          viewportWidth,
                          navigate: topNav,
                        });
                      }}
                    >
                      <ArtifactFileIcon name={a.name} className="afiles-fi" />
                      <span className="afiles-n">{a.name}</span>
                    </a>
                    {a.size !== undefined ? <span className="afiles-sz">{fileSize(a.size)}</span> : null}
                    {!a.link && a.error ? <span className="afiles-err">{a.error}</span> : null}
                    {!a.link && !a.error ? <span className="afiles-sz">{a.uploading ? '上传中' : '未上传'}</span> : null}
                    <span className="afiles-acts">
                      {desktop ? (
                        <button
                          type="button"
                          className="afiles-ibtn"
                          data-testid="artifact-split-btn"
                          aria-label={`在右侧分屏打开 ${a.name}`}
                          title="在右侧分屏打开（Alt + 点击）"
                          onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                            e.stopPropagation();
                            openArtifactInSplit({
                              topicKey: effectiveTopicKey,
                              jobId,
                              item: a,
                              desktop,
                              viewportWidth,
                              navigate: topNav,
                            });
                          }}
                        >
                          <Columns2 strokeWidth={1.6} aria-hidden="true" />
                        </button>
                      ) : null}
                      {a.link ? (
                        <a
                          href={a.link}
                          target="_blank"
                          rel="noreferrer"
                          className="afiles-ibtn"
                          data-testid="artifact-feishu-link"
                          aria-label={`在飞书云空间打开 ${a.name}`}
                          title={`在飞书云空间打开 ${a.name}`}
                        >
                          <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                        </a>
                      ) : null}
                    </span>
                  </li>
                );
              }
              return (
                <li key={i}>
                  <FileText className="afiles-fi" />
                  {a.link ? (
                    <a href={a.link} target="_blank" rel="noreferrer" title={`在云空间打开 ${a.name}`}>
                      <span className="afiles-n">{a.name}</span>
                      <ExternalLink className="afiles-go" />
                    </a>
                  ) : (
                    <span className="afiles-n">{a.name}</span>
                  )}
                  {a.link && a.size !== undefined ? <span className="afiles-sz">{fileSize(a.size)}</span> : null}
                  {!a.link && a.error ? <span className="afiles-err">{a.error}</span> : null}
                  {!a.link && !a.error ? <span className="afiles-sz">{a.uploading ? '上传中' : '未上传'}</span> : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {delivBits.length > 0 && hasDelivDetail && delivOpen ? (
        <div className="att-panel" data-testid="att-delivery-panel">
          <div className="att-panel-row">
            <span className="att-panel-k">改动</span>
            <span className="att-panel-v">{delivBits.join(' ｜ ')}</span>
          </div>
          {turn.delivery?.verified ? (
            <div className="att-panel-row">
              <span className="att-panel-k">自检</span>
              <span className="att-panel-v">{turn.delivery.verified}</span>
            </div>
          ) : null}
        </div>
      ) : null}

      {crit.text && critOpen ? (
        <div className="att-panel" data-testid="att-criteria-panel">
          {(turn.criteria ?? []).map((c, i: number) => (
            <div className="att-panel-row" key={i}>
              <span className={`att-crit-st${c.state === '满足' ? '' : ' no'}`}>{c.state}</span>
              <span className="att-panel-v">
                {c.item}
                {c.evidence ? `（${c.evidence}）` : ''}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
});

/** 回答页脚上的「分享 / 转负责人」动作上下文：由 Conversation 稳定提供，避免打断 React.memo */
export interface TurnActions {
  onShare: (turnKey: string) => void;
  onForward: (turnKey: string) => void;
}
export const TurnActionsCtx = React.createContext<TurnActions | null>(null);

/** 回答第 4 块（尾行）：左侧放统一执行过程入口（无过程时放用时），右侧放操作（桌面：复制 / 引用 / 分享 / 转负责人 / 详情；手机只留复制与 ⋯）。
 *  输入、输出与记忆默认收进「详情」（桌面）或底部弹层（手机）；改动与完成标准已收进上方附带条 TurnAttachments。 */
export const AnswerFoot: React.FC<{
  turn: TurnView;
  /** 复制什么（默认是回答正文）；停住那一轮正文不画时复制原因和技术详情 */
  copy?: { text: string; label: string };
  /** 统一收进尾行左侧的过程折叠入口 */
  process?: { label: string; open: boolean; onToggle: () => void };
  /** 移入尾行的引用入口 */
  onQuote?: () => void;
}> = React.memo(function AnswerFoot({ turn, copy: what, process, onQuote }) {
  const desktop: boolean = useIsDesktop();
  const actions = useContext(TurnActionsCtx);
  const excerptCtx = useContext(NoteExcerptCtx);
  const [done, setDone] = useState<boolean>(false);
  const [memOpen, setMemOpen] = useState<boolean>(false);
  const [more, setMore] = useState<boolean>(false);
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);

  const detail: { label: string; tip: string; bits: string[] }[] = [
    { label: '输入', tip: '这一轮用的配置', bits: inputBits(turn.ran_with) },
    { label: '输出', tip: '这一轮的用时和用量', bits: outputBits(turn) },
  ].filter((r) => r.bits.length > 0);

  const mem = turn.memory && (turn.memory.count > 0 || turn.memory.used.length > 0 || turn.memory.codes.length > 0) ? turn.memory : null;
  const memIndex = useMemoryIndex(memOpen || sheetOpen).data?.data;
  const memRows = mem ? turnMemoryRows(mem, memIndex?.titles) : null;
  const memCount: number = mem ? Math.max(mem.count, mem.codes.length) : 0;
  // 有短码或用到的条目才能展开；旧格式的任务记录没有短码时只写“带了 N 条”，不给点开是空的按钮
  const memCanOpen: boolean = !!memRows && (memRows.used.length > 0 || memRows.carried.length > 0);
  const memText: string = mem ? `带了 ${memCount} 条记忆${mem.used.length ? ` · 用到 ${mem.used.length} 条` : ''}` : '';

  const memItem = (r: TurnMemoryRow, i: number): React.ReactNode => (
    <span key={`${r.code}-${i}`}>
      {r.code ? <Link to={codeHref(r.code)}>{r.title || '查看这条记忆'}</Link> : r.title}
    </span>
  );

  const memRow: React.ReactNode = mem && memRows ? (
    <>
      <div className="afoot-row" key="memory">
        <b>记忆</b>
        <span className="afoot-bits">
          {memCanOpen ? (
            <button type="button" className="afoot-crit" aria-expanded={memOpen} onClick={() => setMemOpen(!memOpen)}>
              {memText}{memOpen ? ' · 收起' : ' · 展开'}
            </button>
          ) : <span>{memText}</span>}
        </span>
      </div>
      {memOpen && memCanOpen ? (
        <div className="afoot-list">
          {memRows.used.length ? <b className="afoot-sub">用到</b> : null}
          {memRows.used.map(memItem)}
          {memRows.carried.length ? <b className="afoot-sub">{memRows.used.length ? '还带入了' : '带入了'}</b> : null}
          {memRows.carried.map(memItem)}
        </div>
      ) : null}
    </>
  ) : null;

  const copyPayload: string = what?.text ?? stripLegacyGreyNote(turn.body ?? '');
  const canCopy: boolean = Boolean(copyPayload.trim());
  const copy = (): void => {
    void copyText(copyPayload, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('没复制上，请手动选中');
        return;
      }
      setDone(true);
      window.setTimeout(() => setDone(false), 1500);
    });
  };

  const button: React.ReactNode = canCopy ? (
    <button type="button" className="afoot-copy" onClick={copy} title={what?.label ?? '复制这条回答'} aria-label={what?.label ?? '复制这条回答'}>
      {done ? <Check /> : <Copy />}
      <span>{done ? '已复制' : '复制'}</span>
    </button>
  ) : null;

  const took: string | undefined = outputBits(turn).find((x: string) => x.startsWith('用时 '));
  const hasMore: boolean = detail.length > 0 || !!memRow;
  const rowOf = (r: { label: string; tip: string; bits: string[] }): React.ReactNode => (
    <div className="afoot-row" key={r.label}>
      <b>{r.label}</b>
      <span className="afoot-bits">{r.bits.map((x: string, j: number) => <span key={j} title={r.tip}>{x}</span>)}</span>
    </div>
  );
  const canExcerpt: boolean = Boolean(excerptCtx && canCopy);
  const triggerExcerpt = (): void => {
    if (!excerptCtx || !canCopy) return;
    excerptCtx.onExcerpt({
      text: copyPayload,
      seq: turn.seq || undefined,
      topicKey: turn.topic_key || undefined,
      kind: 'paragraph',
    });
  };
  const hasDesktopMenu: boolean = desktop && (canExcerpt || Boolean(actions && turn.key) || hasMore);
  const hasSheet: boolean = !desktop && (Boolean(onQuote) || canExcerpt || Boolean(actions && turn.key) || hasMore);

  return (
    <div className="afoot">
      <div className="afoot-row afoot-sum">
        <span className="afoot-l">
          {process ? (
            <button
              type="button"
              className={`afoot-proc short${process.open ? ' on' : ''}`}
              aria-expanded={process.open}
              onClick={process.onToggle}
              data-testid="turn-process"
            >
              {process.open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <span className="afoot-proc-t">{process.label}</span>
            </button>
          ) : took ? (
            <span className="afoot-took short" title="这一轮的用时">{took}</span>
          ) : null}
        </span>
        <span className="afoot-r">
          {button}
          {desktop ? (
            <>
              {onQuote ? (
                <button
                  type="button"
                  className="afoot-copy"
                  onClick={onQuote}
                  title="引用此条消息"
                  aria-label="引用此条消息"
                  data-testid="turn-quote"
                >
                  <CornerUpLeft />
                  <span>引用</span>
                </button>
              ) : null}
              {hasDesktopMenu ? (
                <Menu>
                  <MenuTrigger
                    render={
                      <button
                        type="button"
                        className="afoot-copy afoot-menu-btn"
                        title="更多操作与详情"
                        aria-label="更多操作与详情"
                        data-testid="afoot-desktop-more"
                      >
                        <MoreHorizontal aria-hidden="true" />
                      </button>
                    }
                  />
                  <MenuContent align="end">
                    {canExcerpt ? (
                      <MenuItem data-testid="turn-excerpt" onClick={triggerExcerpt}>
                        <BookmarkPlus aria-hidden="true" />
                        <span>记入精读笔记</span>
                      </MenuItem>
                    ) : null}
                    {actions && turn.key ? (
                      <>
                        <MenuItem data-testid="turn-share" onClick={() => actions.onShare(turn.key)}>
                          <Share2 aria-hidden="true" />
                          <span>分享这条对话</span>
                        </MenuItem>
                        <MenuItem data-testid="turn-forward" onClick={() => actions.onForward(turn.key)}>
                          <Forward aria-hidden="true" />
                          <span>转发给负责人</span>
                        </MenuItem>
                      </>
                    ) : null}
                    {hasMore ? (
                      <>
                        {canExcerpt || (actions && turn.key) ? <MenuSeparator /> : null}
                        <MenuItem className="afoot-more" onClick={() => setMore((v) => !v)}>
                          <span>{more ? '收起运行详情' : '查看运行详情'}</span>
                        </MenuItem>
                      </>
                    ) : null}
                  </MenuContent>
                </Menu>
              ) : null}
            </>
          ) : (
            hasSheet ? (
              <button
                type="button"
                className="afoot-mbtn"
                aria-label="更多操作与详情"
                aria-expanded={sheetOpen}
                onClick={() => setSheetOpen(true)}
                data-testid="afoot-more-sheet"
              >
                <MoreHorizontal aria-hidden="true" />
              </button>
            ) : null
          )}
        </span>
      </div>

      {desktop && more ? (
        <>
          {detail.some((r) => r.label === '输入') ? null : memRow}
          {detail.map((r) => (
            <React.Fragment key={r.label}>
              {rowOf(r)}
              {r.label === '输入' ? memRow : null}
            </React.Fragment>
          ))}
        </>
      ) : null}

      {hasSheet ? (
        <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title="这条回答">
          {(onQuote || canExcerpt || (actions && turn.key)) ? (
            <div className="tm-list">
              {canExcerpt ? (
                <button
                  type="button"
                  className="tm-item"
                  data-testid="turn-excerpt"
                  onClick={() => {
                    setSheetOpen(false);
                    triggerExcerpt();
                  }}
                >
                  <BookmarkPlus aria-hidden="true" />
                  <span className="tm-item-tx">
                    <span>记入精读笔记</span>
                    <span className="tm-item-sub">把这条回答摘录进旁栏笔记并保留回跳锚点</span>
                  </span>
                </button>
              ) : null}
              {onQuote ? (
                <button
                  type="button"
                  className="tm-item"
                  data-testid="turn-quote"
                  onClick={() => {
                    setSheetOpen(false);
                    onQuote();
                  }}
                >
                  <CornerUpLeft aria-hidden="true" />
                  <span className="tm-item-tx">
                    <span>引用这条回答</span>
                    <span className="tm-item-sub">把这条内容带进输入框继续追问</span>
                  </span>
                </button>
              ) : null}
              {actions && turn.key ? (
                <>
                  <button
                    type="button"
                    className="tm-item"
                    data-testid="turn-share"
                    onClick={() => {
                      setSheetOpen(false);
                      actions.onShare(turn.key);
                    }}
                  >
                    <Share2 aria-hidden="true" />
                    <span className="tm-item-tx">
                      <span>分享这条对话</span>
                      <span className="tm-item-sub">生成长图、飞书文档或网页链接</span>
                    </span>
                  </button>
                  <button
                    type="button"
                    className="tm-item"
                    data-testid="turn-forward"
                    onClick={() => {
                      setSheetOpen(false);
                      actions.onForward(turn.key);
                    }}
                  >
                    <Forward aria-hidden="true" />
                    <span className="tm-item-tx">
                      <span>转发给负责人</span>
                      <span className="tm-item-sub">把这条结论转交给指定专项负责人</span>
                    </span>
                  </button>
                </>
              ) : null}
            </div>
          ) : null}
          {hasMore ? (
            <div className="afoot-sheet-sec">
              {detail.map((r) => (
                <div className="afoot-sheet-row" key={r.label}>
                  <b>{r.label}</b>
                  <span>{r.bits.join(' ｜ ')}</span>
                </div>
              ))}
              {mem && memRows ? (
                <div className="afoot-sheet-row">
                  <b>记忆</b>
                  <span>{memText}</span>
                  {memCanOpen ? (
                    <div className="afoot-sheet-mems">
                      {[...memRows.used, ...memRows.carried].map((r: TurnMemoryRow, i: number) =>
                        r.code ? (
                          <Link key={`${r.code}-${i}`} to={codeHref(r.code)} onClick={() => setSheetOpen(false)}>
                            {r.title || '查看这条记忆'}
                          </Link>
                        ) : (
                          <span key={`m-${i}`}>{r.title}</span>
                        ),
                      )}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </Sheet>
      ) : null}
    </div>
  );
});
