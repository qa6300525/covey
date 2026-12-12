/* 被拒的发言（发件箱回执 failed）和没发到网页服务的发言，在对话区怎么认、怎么说、能往哪儿修。纯函数，单测在 scripts/send-handover.test.mjs。
 * 一条失败的发言只画一处：历史里有它的残留行（旧 Covey 先写历史再校验）就在那一行原位画成未发送，没有就留在刚发出的位置（对话末尾的待发气泡）；
 * 删掉后两处都不再画。原因照 Covey 的原话写全，不截断，也不靠一闪而过的提示。 */
import type { OutboxView, SayQuote, SnapshotTopic, TurnView } from '@shared/api.interface';
import { findResidualTurn, type Pending, type PendingFile } from '@client/src/data/pendingOps';
import { plainReceipt } from './opWords';
import { topicPath } from './topicsList';

/** 一条失败的发言：pending 是能拿去重试、放回输入框的那份（本页发的原样，别处发的从发件箱那一行还原） */
export interface FailedSay {
  id: string;
  pending: Pending;
  /** 给人看的原因（完整，不截断） */
  reason: string;
  /** 已删掉：不再画，历史里的残留行也藏起来 */
  dismissed: boolean;
}

const NONE: ReadonlyMap<string, FailedSay> = new Map<string, FailedSay>();

/** 失败气泡顶上那两个字 */
export const FAIL_HEAD = '未发送';

/** Covey 已把话记进历史、只是这一轮没开始（如“话题现在排不上这一轮，话已记进历史但没有开始”）：不写“未发送”，也不给重试，免得历史里出现两遍 */
const KEPT_RE = /记进历史|写进历史|已记下/u;
export const keptInHistory = (reason: string): boolean => KEPT_RE.test(reason);
export const failHead = (reason: string): string => (keptInHistory(reason) ? '没开始' : FAIL_HEAD);

/** 失败的原因：拒收写 Covey 的原话，没发到网页服务写清是哪一步断的 */
export function failReason(p: Pick<Pending, 'error' | 'rejected'>, rowMessage?: string | null): string {
  const said: string = plainReceipt(p.error || rowMessage);
  if (p.rejected || rowMessage !== undefined) return said || 'Covey 没说原因';
  return `网页服务没收到：${said || '连不上网页服务'}`;
}

/** 这条报错是不是在说模型或推理档位配置不对（换个模型、换个档位就能发出去） */
const CONFIG_RE = /推理档位|思考档位|思考预算|模型配置|模型不支持|不支持(?:该|此|这个)?模型|模型(?:不可用|已下线|不存在)|未知(?:的)?模型|reasoning[ _-]?effort|unsupported (?:model|effort)/iu;
export const isConfigFailure = (reason: string): boolean => CONFIG_RE.test(reason);

/** 发件箱里一行被拒的 say 还原成气泡结构（别的设备发的，或回显比回执先到、本页已收掉的） */
export function pendingFromOutbox(row: OutboxView): Pending {
  const p: Record<string, unknown> = row.payload ?? {};
  const str = (v: unknown): string => (typeof v === 'string' ? v.trim() : '');
  const strs = (v: unknown): string[] => (Array.isArray(v) ? v.map(str).filter(Boolean) : []);
  const quoteRaw: Record<string, unknown> | null = p.quote && typeof p.quote === 'object' ? (p.quote as Record<string, unknown>) : null;
  const quoteTopic: string = quoteRaw ? str(quoteRaw.topic_key) : '';
  const quote: SayQuote | undefined = quoteTopic
    ? {
        topic_key: quoteTopic,
        ...(typeof quoteRaw?.seq === 'number' && quoteRaw.seq > 0 ? { seq: quoteRaw.seq } : {}),
        ...(str(quoteRaw?.collab) ? { collab: str(quoteRaw?.collab) } : {}),
      }
    : undefined;
  const to: string[] = strs(p.to);
  const reuse: string[] = strs(p.reuse_images).map((x: string) => x.toLowerCase());
  // 附件（文件 id、名字、类型、大小）一起还原，重试时照原样带上，不悄悄丢掉
  const files: PendingFile[] = Array.isArray(p.files)
    ? p.files.flatMap((f: unknown): PendingFile[] => {
        const r: Record<string, unknown> = f && typeof f === 'object' ? (f as Record<string, unknown>) : {};
        const id: string = str(r.id);
        return id ? [{ id, name: str(r.name) || id, mime: str(r.mime), ...(typeof r.size === 'number' ? { size: r.size } : {}) }] : [];
      })
    : [];
  const at: number = Date.parse(row.created_at);
  return {
    id: row.op_id,
    kind: 'say',
    text: typeof p.text === 'string' ? p.text : '',
    at: Number.isFinite(at) ? at : 0,
    baseSeq: 0,
    phase: 'failed',
    rejected: true,
    error: row.message || '',
    ...(row.topic_key ? { targetTopicKey: row.topic_key } : {}),
    ...(p.room === true ? { room: true } : {}),
    ...(str(p.target_room) ? { targetRoom: str(p.target_room) } : {}),
    ...(p.from_activity === true ? { fromActivity: true } : {}),
    ...(to.length ? { to } : {}),
    ...(str(p.integrator) ? { integrator: str(p.integrator) } : {}),
    ...(quote ? { quote } : {}),
    ...(reuse.length ? { reuseImages: reuse } : {}),
    ...(files.length ? { files } : {}),
  };
}

/** 本页记着的拒收气泡（含删掉的记号）和发件箱里被拒的 say 合成一张表，按 op_id 认；本页的优先（带着附件和原始草稿）。
 *  请求报错（unsent）的不进表：它可能其实到了，历史里那一行是真发出去的，不能画成未发送 */
export function failedSayIndex(outbox: readonly OutboxView[], local: readonly Pending[]): ReadonlyMap<string, FailedSay> {
  if (!local.length && !outbox.some((o: OutboxView) => o.kind === 'say' && o.state === 'failed')) return NONE;
  const out = new Map<string, FailedSay>();
  for (const row of outbox) {
    if (row.kind !== 'say' || row.state !== 'failed' || !row.op_id) continue;
    out.set(row.op_id, { id: row.op_id, pending: pendingFromOutbox(row), reason: failReason({ rejected: true }, row.message), dismissed: false });
  }
  for (const p of local) {
    if (p.phase !== 'failed' || !p.rejected) continue;
    const row: FailedSay | undefined = out.get(p.id);
    const reason: string = p.error ? failReason(p) : row?.reason ?? failReason(p);
    out.set(p.id, { id: p.id, pending: p, reason, dismissed: !!p.dismissed });
  }
  return out;
}

/** 历史里哪几行其实是失败发言的残留（轮次 key → 那条失败）：在原位画成未发送；删掉的那几行藏起来 */
export function failedTurnsOf(
  turns: readonly Pick<TurnView, 'key' | 'role' | 'source_op' | 'message_id'>[],
  idx: ReadonlyMap<string, FailedSay>,
): ReadonlyMap<string, FailedSay> {
  if (!idx.size || !turns.length) return NONE;
  const out = new Map<string, FailedSay>();
  for (const f of idx.values()) {
    const hit = findResidualTurn(f.pending, turns);
    if (hit) out.set(hit.key, f);
  }
  return out.size ? out : NONE;
}

/** 失败的发言能往哪儿修：报错在说模型或推理档位时，管家去「设置 → 模型」，负责人和话题就地打开换配置 */
export type FailFix =
  | { kind: 'settings'; label: string; to: string }
  | { kind: 'switch'; label: string; topicKey: string; to: string };

export const MODEL_SETTINGS_TO = '/settings/config';

export function failFix(
  reason: string,
  targetKey: string,
  ctx: { butlerKey: string | null; topic?: Pick<SnapshotTopic, 'key' | 'kind' | 'project_key'> },
): FailFix | null {
  if (!targetKey || !isConfigFailure(reason)) return null;
  if (targetKey === ctx.butlerKey || ctx.topic?.kind === 'butler') return { kind: 'settings', label: '去设置 → 模型', to: MODEL_SETTINGS_TO };
  if (!ctx.topic) return null;
  return { kind: 'switch', label: '换配置', topicKey: targetKey, to: `${topicPath(ctx.topic)}?switch=1` };
}
