import React, { useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { toast } from 'sonner';
import type { TurnRanWith, TurnView } from '@shared/api.interface';
import { fmtDur, fmtTok, turnStats } from './lib';
import { criteriaSummary, deliveryBits } from './v34';

/* 回答下面的输入、输出两行和「复制」（T645）：话题页、大厅的回答和大厅里展开的话题结论（回带）共用，和飞书答案卡、回带卡一样 */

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

/** 回答下面一行的“输入”：Harness ｜ 供应商 ｜ 模型（含真实模型 ID）｜ 思考 ｜ 脱敏 ｜ 工作区（v27 ran_with，没有的不写） */
export function inputBits(r: TurnRanWith | undefined): string[] {
  if (!r) return [];
  const modelLabel: string = r.actual_model
    ? (r.model && r.model !== r.actual_model ? `${r.model} (${r.actual_model})` : r.actual_model)
    : (r.model ?? '');
  return [r.harness, r.provider, modelLabel, r.effort ? `思考 ${r.effort}` : '', r.redaction ? (r.redaction === 'on' ? '脱敏开' : '脱敏关') : '', r.workspace]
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
  const bits: string[] = [...conciseIn, ...outBits];
  const tipParts: string[] = [];
  if (inBits.length) tipParts.push(`输入：${inBits.join(' · ')}`);
  if (outBits.length) tipParts.push(`输出：${outBits.join(' · ')}`);
  return { bits, tip: tipParts.join('\n') || '这一轮的配置与用量' };
}

/** 回答底栏（高密度单行版）：模型与用时/token 合为紧凑单行（悬停看完整输入输出明细），复制按钮紧随其后；
 *  有代码改动或完成标准时才额外展开对应行。 */
export const AnswerFoot: React.FC<{
  turn: TurnView;
  /** 复制什么（默认是回答正文）；停住那一轮正文是停下时的原话、不画，复制的是原因和技术详情 */
  copy?: { text: string; label: string };
}> = ({ turn, copy: what }) => {
  const [done, setDone] = useState<boolean>(false);
  const [open, setOpen] = useState<boolean>(false);
  const meta = compactMetaBits(turn);
  const deliv: string[] = deliveryBits(turn.delivery);
  const rows: { key: string; label?: string; tip: string; bits: string[] }[] = [
    ...(meta.bits.length ? [{ key: 'meta', tip: meta.tip, bits: meta.bits }] : []),
    ...(deliv.length
      ? [{ key: 'deliv', label: '改动', tip: turn.delivery?.verified ? `自检：${turn.delivery.verified}` : '这一轮的提交和部署', bits: deliv }]
      : []),
  ];
  // v34：完成标准一行：几条满足，点开是每一条和它的依据
  const crit = criteriaSummary(turn.criteria);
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
  const button: React.ReactNode = (
    <button type="button" className="afoot-copy" onClick={copy} title={what?.label ?? '复制这条回答'} aria-label={what?.label ?? '复制这条回答'}>
      {done ? <Check /> : <Copy />}
      <span>{done ? '已复制' : '复制'}</span>
    </button>
  );
  return (
    <div className="afoot">
      {rows.map((r, i: number) => (
        <div className="afoot-row" key={r.key} title={r.tip}>
          {r.label ? <b>{r.label}</b> : null}
          <span className="afoot-bits">
            {r.bits.map((x: string, j: number) => <span key={j}>{x}</span>)}
            {i === rows.length - 1 ? button : null}
          </span>
        </div>
      ))}
      {rows.length ? null : <div className="afoot-row">{button}</div>}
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
    </div>
  );
};
