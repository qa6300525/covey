import React, { useMemo, useState, useSyncExternalStore } from 'react';
import { Check, Copy, CornerDownRight } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotTopic, TurnRanWith, TurnView } from '@shared/api.interface';
import { turnPlace } from './workspaceView';
import { fmtDur, fmtTok, turnStats } from './lib';
import { criteriaSummary, deliveryBits } from './v34';
import { openFilePreview } from './filePreview';

/* 回答下面的输入、输出两行和「复制」（T645 + W50 UI-B5 独立状态索引 + React.memo 稳态）：
 * 话题页、大厅的回答和大厅里展开的话题结论（回带）共用，和飞书答案卡、回带卡一样。 */

/* ================= 按 topicKey 细粒度话题状态索引（不订阅整份快照） ================= */

export interface TopicChipStatus {
  cls: ' wait' | ' run' | '';
  harnessTitle?: string;
}

const topicStatusMap = new Map<string, TopicChipStatus>();
const topicStatusListeners = new Map<string, Set<() => void>>();
const pendingStatusNotify = new Set<string>();
let lastSyncedTopicsRef: readonly Pick<SnapshotTopic, 'key' | 'tone' | 'state' | 'harness'>[] | undefined;

function deriveStatus(t: Pick<SnapshotTopic, 'tone' | 'state' | 'harness'>): TopicChipStatus {
  const cls: TopicChipStatus['cls'] =
    t.tone === 'waiting' || t.state === '等你'
      ? ' wait'
      : t.tone === 'running' || t.state === '在做'
        ? ' run'
        : '';
  return t.harness ? { cls, harnessTitle: t.harness } : { cls };
}

function sameTopicStatus(a: TopicChipStatus | undefined, b: TopicChipStatus | undefined): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.cls === b.cls && a.harnessTitle === b.harnessTitle;
}

function flushTopicStatusNotify(): void {
  if (!pendingStatusNotify.size) return;
  const keys: string[] = [...pendingStatusNotify];
  pendingStatusNotify.clear();
  for (const k of keys) {
    const subs = topicStatusListeners.get(k);
    if (!subs) continue;
    for (const fn of [...subs]) fn();
  }
}

/**
 * 同步轻量话题状态索引（仅在状态真有变化或话题被移除时标记通知，避免每秒快照把无关历史轮次全部重绘）。
 * notify=false 可在渲染期首帧预填，随后在 useEffect 中以 notify=true 统一派发。
 */
export function syncTopicStatusIndex(
  topics: readonly Pick<SnapshotTopic, 'key' | 'tone' | 'state' | 'harness'>[] | undefined,
  notify = true,
): void {
  if (topics && topics !== lastSyncedTopicsRef) {
    lastSyncedTopicsRef = topics;
    const seen = new Set<string>();
    for (const t of topics) {
      seen.add(t.key);
      const next: TopicChipStatus = deriveStatus(t);
      const prev: TopicChipStatus | undefined = topicStatusMap.get(t.key);
      if (!sameTopicStatus(prev, next)) {
        topicStatusMap.set(t.key, next);
        if (topicStatusListeners.has(t.key)) pendingStatusNotify.add(t.key);
      }
    }
    for (const k of [...topicStatusMap.keys()]) {
      if (!seen.has(k)) {
        topicStatusMap.delete(k);
        if (topicStatusListeners.has(k)) pendingStatusNotify.add(k);
      }
    }
  }
  if (notify) flushTopicStatusNotify();
}

export function getTopicStatus(topicKey: string): TopicChipStatus | undefined {
  return topicStatusMap.get(topicKey);
}

export function subscribeTopicStatus(topicKey: string, fn: () => void): () => void {
  let set = topicStatusListeners.get(topicKey);
  if (!set) {
    set = new Set<() => void>();
    topicStatusListeners.set(topicKey, set);
  }
  set.add(fn);
  return () => {
    const cur = topicStatusListeners.get(topicKey);
    if (!cur) return;
    cur.delete(fn);
    if (cur.size === 0) topicStatusListeners.delete(topicKey);
  };
}

export function useTopicStatus(topicKey: string): TopicChipStatus | undefined {
  return useSyncExternalStore(
    (cb: () => void) => subscribeTopicStatus(topicKey, cb),
    () => topicStatusMap.get(topicKey),
    () => topicStatusMap.get(topicKey),
  );
}

export function resetTopicStatusIndex(): void {
  topicStatusMap.clear();
  pendingStatusNotify.clear();
  lastSyncedTopicsRef = undefined;
}

/** 复制一段字：先用剪贴板接口，嵌在飞书里拿不到时退回选中再复制 */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 落到下面的老办法
  }
  try {
    const area: HTMLTextAreaElement = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok: boolean = document.execCommand('copy');
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

/** 读取回答轮次自带的交回负责人状态原文；缺省或空白字符串返回空串（严格零占位） */
export function handedBackText(turn: Pick<TurnView, 'handed_back'> | null | undefined): string {
  return typeof turn?.handed_back === 'string' ? turn.handed_back.trim() : '';
}

/** 回答下面一行的“输入”：Harness ｜ 供应商 ｜ 模型（含真实模型 ID）｜ 思考 ｜ 脱敏 ｜ 工作区（v27 ran_with，没有的不写） */
export function inputBits(r: TurnRanWith | undefined): string[] {
  if (!r) return [];
  const modelLabel: string = r.actual_model
    ? (r.model && r.model !== r.actual_model ? `${r.model} (${r.actual_model})` : r.actual_model)
    : (r.model ?? '');
  return [r.harness, r.provider, modelLabel, r.effort ? `思考 ${r.effort}` : '', r.redaction ? (r.redaction === 'on' ? '脱敏开' : '脱敏关') : '', turnPlace(r) || r.workspace]
    .filter((x): x is string => !!x);
}

/** “输出”：用时 ｜ 速度 ｜ token ｜ 缓存命中（缓存读到的占输入的几成） */
export function outputBits(t: TurnView): string[] {
  const out: string[] = [];
  const secs: number | null | undefined = turnStats(t)?.seconds ?? t.seconds;
  if (secs) out.push(`用时 ${fmtDur(secs)}`);
  if (t.speed) out.push(`${Math.round(t.speed)} token/s`);
  if (t.usage?.total) out.push(`token ${fmtTok(t.usage.total)}`);
  const input: number = t.usage?.input ?? 0;
  if (input > 0 && t.usage?.cache_read !== undefined) out.push(`缓存命中 ${((t.usage.cache_read / input) * 100).toFixed(1)}%`);
  return out;
}

/** 紧凑单行摘要：只提炼最关键的模型/思考档位 + 用时/用量/缓存，完整输入输出放悬停提示（不丢字段，少占一行高度） */
function compactMetaBits(turn: TurnView): { bits: string[]; tip: string } {
  const inBits: string[] = inputBits(turn.ran_with);
  const outBits: string[] = outputBits(turn);
  const r = turn.ran_with;
  const conciseIn: string[] = [];
  if (r) {
    const m: string = r.actual_model || r.model || r.harness || '';
    if (m) conciseIn.push(r.effort ? `${m} (${r.effort})` : m);
    else if (r.effort) conciseIn.push(`思考 ${r.effort}`);
  }
  const place = turnPlace(r);
  if (place) conciseIn.push(place);
  const bits: string[] = [...conciseIn, ...outBits];
  const tipParts: string[] = [];
  if (inBits.length) tipParts.push(`输入：${inBits.join(' · ')}`);
  if (outBits.length) tipParts.push(`输出：${outBits.join(' · ')}`);
  return { bits, tip: tipParts.join('\n') || '这一轮的配置与用量' };
}

interface AnswerFootProps {
  turn: TurnView;
  /** 复制什么（默认是回答正文）；停住那一轮正文是停下时的原话、不画，复制的是原因和技术详情 */
  copy?: { text: string; label: string };
}

/** 回答底栏（高密度单行版）：模型与用时/token 合为紧凑单行（悬停看完整输入输出明细），复制按钮紧随其后；
 *  有代码改动或完成标准时才额外展开对应行。已包 React.memo 且不订阅整份快照。 */
const AnswerFootInner: React.FC<AnswerFootProps> = ({ turn, copy: what }) => {
  const [done, setDone] = useState<boolean>(false);
  const [usage, setUsage] = useState(false);
  const [open, setOpen] = useState<boolean>(false);
  const rows = useMemo(() => {
    const meta = compactMetaBits(turn);
    const deliv: string[] = deliveryBits(turn.delivery);
    return [
      ...(meta.bits.length || turn.ran_with?.workspace ? [{ key: 'meta', tip: meta.tip, bits: meta.bits }] : []),
      ...(deliv.length
        ? [{ key: 'deliv', label: '改动', tip: turn.delivery?.verified ? `自检：${turn.delivery.verified}` : '这一轮的提交和部署', bits: deliv }]
        : []),
    ];
  }, [turn]);
  // v34：完成标准一行：几条满足，点开是每一条和它的依据
  const crit = useMemo(() => criteriaSummary(turn.criteria), [turn.criteria]);
  const reviewPage = turn.review_page;
  const handedBack: string = handedBackText(turn);
  const canCopy: boolean = Boolean(what?.text ?? turn.body);
  const copy = (): void => {
    void copyText(what?.text ?? turn.body).then((ok: boolean) => {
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
  if (!rows.length && !button && !crit.text && !reviewPage && !handedBack) return null;
  return (
    <div className="afoot">
      {rows.map((r, i: number) => (
        <div className="afoot-row" key={r.key} title={r.tip}>
          {r.label ? <b>{r.label}</b> : null}
          <span className="afoot-bits">
            {r.bits.map((x: string, j: number) => <span key={j}>{x}</span>)}
            {r.key === 'meta' ? (
              <button type="button" className="afoot-crit" aria-expanded={usage} onClick={() => setUsage(!usage)}>
                {usage ? '收起用量' : '本轮用量'}
              </button>
            ) : null}
            {i === rows.length - 1 ? button : null}
          </span>
        </div>
      ))}
      {usage && rows[0]?.key === 'meta' ? <div className="afoot-usage">{rows[0].tip}</div> : null}
      {rows.length || !button ? null : <div className="afoot-row">{button}</div>}
      {crit.text ? (
        <div className="afoot-row">
          <b>完成标准</b>
          <span className="afoot-bits">
            <button type="button" className={`afoot-crit${crit.unmet ? ' unmet' : ''}`} aria-expanded={open} onClick={() => setOpen(!open)}>
              {crit.text}{open ? ' · 收起' : ' · 展开'}
            </button>
          </span>
        </div>
      ) : null}
      {crit.text && open ? (
        <div className="afoot-list">
          {(turn.criteria ?? []).map((c, i: number) => (
            <span key={i}><span className={`st${c.state === '满足' ? '' : ' no'}`}>{c.state}</span>{c.item}{c.evidence ? `（${c.evidence}）` : ''}</span>
          ))}
        </div>
      ) : null}
      {reviewPage ? (
        <div className="afoot-row" data-testid="turn-review-page">
          <b>核对页</b>
          <span className="afoot-bits">
            {reviewPage.path ? (
              <button
                type="button"
                className="afoot-crit"
                onClick={() => openFilePreview({ path: reviewPage.path!, label: reviewPage.name })}
              >
                打开 1 分钟交付核对页
              </button>
            ) : reviewPage.link ? (
              <a href={reviewPage.link} target="_blank" rel="noreferrer">
                打开 1 分钟交付核对页
              </a>
            ) : null}
            {reviewPage.path && reviewPage.link ? (
              <a href={reviewPage.link} target="_blank" rel="noreferrer">
                云空间打开
              </a>
            ) : null}
          </span>
        </div>
      ) : null}
      {handedBack ? (
        <div className="afoot-handed" data-testid="turn-handed-back" role="note">
          <CornerDownRight className="afoot-handed-ic" aria-hidden="true" />
          <span className="afoot-handed-t">{handedBack}</span>
        </div>
      ) : null}
    </div>
  );
};

export const AnswerFoot = React.memo(AnswerFootInner, (prev: AnswerFootProps, next: AnswerFootProps): boolean => (
  prev.turn === next.turn && prev.copy?.text === next.copy?.text && prev.copy?.label === next.copy?.label
));
