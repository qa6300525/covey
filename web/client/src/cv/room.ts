/**
 * 大厅（T624）：你、管家和各专项的负责人在一条时间线上，和飞书私聊顶层一样。
 * 这里是纯函数：把 /api/room 的几路轮次排成一条线、补上专项的进出和等你回答的问题、算出每句话交给了谁、拼出发出去的话。
 */
import type { HandedTarget, OutboxView, RoomReadMark, RoomRoleFilter, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnHandoverPhase, TurnView } from '@shared/api.interface';
import { isRoomPinnedTurn, turnAt } from '../data/feedPage';
import { turnSourceOp } from '../data/pendingOps';
import { isRunning, isWaiting, toneOf, toneWord } from './lib';
import { counts as unreadCounts, isHomeRead } from './unread';

/** 成员栏和 @ 的一位：管家，或一个没结束的专项的负责人 */
export interface Member {
  key: string;
  kind: 'butler' | 'lead';
  name: string;
  /** 负责人的专项 id；管家为空 */
  project: string;
  /** 收起、停住的负责人灰着；@ 它会重新展开专项 */
  dim: boolean;
}

/** 引用：哪一条、谁说的、引了哪段 */
interface Quote {
  key: string;
  /** 引用交给谁：发这条的话题（管家、负责人或普通话题） */
  topic: string;
  who: string;
  text: string;
}

/** 你说的这句交给了谁，结构化：经管家转给 to、直达 to，或由 integrator 汇总、helpers 协助 */
export interface RouteView {
  via?: 'butler';
  to: string[];
  integrator?: string;
  helpers?: string[];
}

/** 这句话交给谁 */
interface Target {
  key: string;
  label: string;
}

/** 时间线上的一条：原来的轮次（带 topic_key），或大厅自己补的（专项进出、问题、引用转给话题的那句话） */
export type RoomTurn = TurnView & {
  topic_key: string;
  /** 排序用的时刻（秒） */
  room_at: number;
  /** 补出来的：project（专项进出）、question（等你回答）、sent（引用转给话题的那句话）；
   * v31：collab（一次协作的往返，cv/collab.ts 放进来）、receipt（话题页里协助方的回执） */
  synth?: 'project' | 'question' | 'sent' | 'collab' | 'receipt';
  /** question：问的是哪个话题；sent：交给的话题；collab、receipt：哪次协作 */
  ref?: string;
  /** 这一轮在它自己话题里的 seq（大厅从 1 重新编号，引用要原来的） */
  orig_seq?: number;
  /** receipt：收进这行回执的那几行（协助方答咨询的那一轮和回执行） */
  rows?: TurnView[];
  /** 你说的这句交给了谁（“→ 管家 → T12”） */
  route?: string;
  /** 同一句话的结构化写法，界面上画成头像（认不全时画上面的文字） */
  routeView?: RouteView;
  /** 你说的这句最后到了哪些话题、负责人（专项页按负责人筛） */
  targets?: string[];
  /** 你说的这句配给哪一条回答（分组按它配，不按相邻）：它所在对话里紧跟着的那条回答的 key；还没有回答时是空串，单独成组 */
  answer_key?: string;
};

const LIVE_PROJECT = new Set<string>(['在做', '等你', '停住', '收起']);
const GONE_PROJECT: Record<string, string> = { 做完: '做完了', 已取消: '降为普通话题了' };

/** 负责人在名字里的角色词 */
export const LEAD_ROLE = '负责人';

/** 负责人在界面上的名字：“<专项名> 负责人” */
export const leadName = (title: string): string => `${title || '专项'} ${LEAD_ROLE}`;

export function members(snap: SnapshotResponse | undefined): Member[] {
  if (!snap) return [];
  const out: Member[] = [];
  if (snap.butler_key) out.push({ key: snap.butler_key, kind: 'butler', name: '管家', project: '', dim: false });
  const isDim = (p: SnapshotProject): boolean => p.status === '收起' || p.status === '停住';
  const projects: SnapshotProject[] = [...snap.projects].sort(
    (a: SnapshotProject, b: SnapshotProject) => Number(isDim(a)) - Number(isDim(b)) || (a.started_at ?? 0) - (b.started_at ?? 0),
  );
  for (const p of projects) {
    if (!p.lead_topic_key || !LIVE_PROJECT.has(p.status)) continue;
    out.push({ key: p.lead_topic_key, kind: 'lead', name: leadName(p.title), project: p.key, dim: isDim(p) });
  }
  return out;
}

/** 交给了谁，写成一行：“→ 管家 → T12、夜航改版 负责人” */
function routeWords(handed: HandedTarget[] | undefined): string {
  const names: string[] = (handed ?? []).map((h: HandedTarget) => (h.kind === 'lead' ? leadName(h.title) : h.number ? `T${h.number}` : h.title));
  return names.length ? `→ 管家 → ${names.join('、')}` : '→ 管家';
}

interface Build {
  turns: TurnView[];
  outbox: OutboxView[];
  snap: SnapshotResponse | undefined;
  butler: string | null;
  /** 专项页的负责人对话（v68）：负责人没对外汇报的唤醒轮（role=event 带 wake）画成折叠的一行；大厅里不画，免得各专项的调度刷屏 */
  wakes?: boolean;
  /** 服务端还有更早历史（has_more 为真）时不提前插入「专项建好了」及早于已加载最早轮次的离开事件，避免时间倒挂 */
  hasOlder?: boolean;
  /** 常规分页窗口下界（秒，不含首屏保底并入的早开工在跑或等用户轮次）；有值时优先用于判断专项进出合成下界 */
  floor?: number;
}

const LEGACY_HANDOVER_PREFIX = /^(?:↩ |⏳ |↪ |⚠️? )/u;
const LEAD_HANDOVER_HINT = /(?:^|\s|↪|↩|⏳|⚠️?)(?:已交给本专项|专项「[^」]+」负责人(?:已处理|正在等你确认|处理未完成|正在处理))/u;
const HANDOVER_PREFIX_STRIP = /^(?:↩|⏳|↪|⚠️?)\s*(?:(?:管家回复|管家正在等你确认|管家处理未完成|管家正在处理|已转交管家，排队处理中|已交给本专项「[^」]+」负责人(?:，排队处理中|处理)|专项「[^」]+」负责人(?:已处理|正在等你确认|处理未完成|正在处理))(?:（[^）]*转的事）)?\s*[：:，,]\s*)?/u;

export interface ParsedHandover {
  target: 'butler' | 'lead';
  phase: TurnHandoverPhase;
  tone: 'run' | 'wait' | 'done' | 'fail';
  badge: string;
  body: string;
}

/** 是否为转交管家或本专项负责人的状态回执行（新数据带结构化 handover 字段，兼容旧库未重推的带前缀回执） */
export function isHandoverReceipt(t: Pick<TurnView, 'role' | 'handover' | 'body'>): boolean {
  return t.role === 'event' && (Boolean(t.handover) || LEGACY_HANDOVER_PREFIX.test(t.body));
}

function inferHandoverPhase(body: string): TurnHandoverPhase {
  if (body.startsWith('↩ ')) return 'done';
  if (body.startsWith('⚠️ ') || body.startsWith('⚠ ')) return 'failed';
  if (body.startsWith('↪ ')) return 'queued';
  if (body.startsWith('⏳ ')) {
    if (/排队处理中/u.test(body)) return 'queued';
    if (/正在处理/u.test(body)) return 'running';
    return 'waiting_user';
  }
  return 'done';
}

/** 解析转交回执的接收方、状态标签与去掉重复前缀后的正文，供普通话题与专项负责人对话页统一渲染 */
export function parseHandoverLine(t: Pick<TurnView, 'body' | 'handover'>): ParsedHandover {
  const raw: string = (t.body ?? '').trim();
  const target: 'butler' | 'lead' = t.handover?.target ?? (LEAD_HANDOVER_HINT.test(raw) ? 'lead' : 'butler');
  const phase: TurnHandoverPhase = t.handover?.phase ?? inferHandoverPhase(raw);
  const who: string = target === 'lead' ? '负责人' : '管家';
  let tone: ParsedHandover['tone'] = 'done';
  let badge = `${who}回执`;
  if (phase === 'queued') {
    tone = 'run';
    badge = `转交${who} · 排队中`;
  } else if (phase === 'running') {
    tone = 'run';
    badge = `${who}处理中`;
  } else if (phase === 'waiting_user') {
    tone = 'wait';
    badge = `${who}等你确认`;
  } else if (phase === 'failed') {
    tone = 'fail';
    badge = raw.includes('没能交给') || raw.includes('没排上') || raw.includes('可能没发出去')
      ? '转交未成功'
      : `${who}未完成`;
  }
  const stripped: string = raw.replace(HANDOVER_PREFIX_STRIP, '').trim();
  return { target, phase, tone, badge, body: stripped || raw };
}

/** 转交回执下面的一个去向：交给的专项（去专项页），开出、转到的话题（去话题页，带它此刻的状态） */
export interface HandoverGo {
  key: string;
  to: string;
  /** 粗体的那个词：专项写“专项”，话题写 T 号（没有编号时为空） */
  tag: string;
  text: string;
  /** 话题此刻的状态字（在做、等你、有结果……）；专项、快照里找不到的话题为空 */
  state: string;
  tone: 'run' | 'wait' | '';
}

/** 转交回执的去向（Covey 推来的 handed：管家或负责人把这件事交给了谁，交给别的专项负责人的，还有负责人接手后开出、转到的话题）。
 * 以前回执只写“已交给某专项负责人”，卡片哪里都点不了，也看不出后来做没做完。专项名、话题标题和状态取快照里最新的。 */
export function handoverGoes(t: Pick<TurnView, 'handed'>, snap: Pick<SnapshotResponse, 'projects' | 'topics'> | undefined): HandoverGo[] {
  const out: HandoverGo[] = [];
  for (const h of t.handed ?? []) {
    if (h.kind === 'lead') {
      if (!h.project_key) continue;
      const p: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === h.project_key);
      out.push({ key: `lead:${h.key}`, to: `/projects/${encodeURIComponent(h.project_key)}`, tag: '专项', text: p?.title || h.title, state: '', tone: '' });
      continue;
    }
    const topic: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === h.key);
    const number: number | null | undefined = topic?.number ?? h.number;
    out.push({
      key: `topic:${h.key}`,
      to: `/topics/${encodeURIComponent(h.key)}`,
      tag: number ? `T${number}` : '',
      text: topic?.title || h.title || (number ? '' : '话题'),
      state: topic ? toneWord(toneOf(topic)) : '',
      tone: topic && isWaiting(topic) ? 'wait' : topic && isRunning(topic) ? 'run' : '',
    });
  }
  return out;
}

/** # compat(v83): 无 handoff_ref 的历史旧数据轻量配对窗（仅限缺少 handoff_ref 的旧记录，v83 新记录严格走 O(1) handoff_ref） */
const LEGACY_HANDOFF_SLACK_S = 60;
const LEGACY_HANDOFF_WINDOW_S = 600;

interface LegacyButlerHandedSlot {
  at: number;
  ansAt: number;
  text: string;
  used: boolean;
}

const sameLegacyHandoffText = (a: string, b: string): boolean => Boolean(a && b && (a === b || a.includes(b) || b.includes(a)));

/** # compat(v83): 仅用于无 handoff_ref 的历史老数据在同视图配对管家原话，绝不作用于带 handoff_ref 的 v83 轮次 */
function matchLegacyButlerHanded(slots: LegacyButlerHandedSlot[] | undefined, at: number, text: string): boolean {
  if (!slots?.length) return false;
  let bestIdx = -1;
  let bestTextHit = false;
  let bestDelta = Infinity;
  for (let idx = 0; idx < slots.length; idx += 1) {
    const slot: LegacyButlerHandedSlot = slots[idx];
    if (slot.used) continue;
    if (at < slot.at - LEGACY_HANDOFF_SLACK_S) continue;
    if (at > Math.max(slot.at, slot.ansAt) + LEGACY_HANDOFF_WINDOW_S) continue;
    const textHit: boolean = sameLegacyHandoffText(text, slot.text);
    const delta: number = Math.abs(at - slot.at);
    if (bestIdx === -1 || (textHit && !bestTextHit) || (textHit === bestTextHit && delta < bestDelta)) {
      bestIdx = idx;
      bestTextHit = textHit;
      bestDelta = delta;
    }
  }
  if (bestIdx >= 0) {
    slots[bestIdx].used = true;
    return true;
  }
  return slots.some((slot: LegacyButlerHandedSlot) => slot.used
    && sameLegacyHandoffText(text, slot.text)
    && at >= slot.at - LEGACY_HANDOFF_SLACK_S
    && at <= slot.ansAt + LEGACY_HANDOFF_SLACK_S);
}

/** 从负责人侧轮次判断它是否已在当前视图中被管家侧原话覆盖（v83 走 O(1) handoff_ref 精确去重，历史无 handoff_ref 走轻量 via='butler' 过渡兼容） */
function isButlerHandoffDeduped(
  t: TurnView,
  rowAt: number,
  butlerMsgIds: ReadonlySet<string>,
  butlerJobKeys: ReadonlySet<string>,
  legacySlots: LegacyButlerHandedSlot[] | undefined,
): boolean {
  const ref = t.handoff_ref;
  if (ref) {
    const srcMsg: string = (ref.source_message_id ?? '').trim();
    if (srcMsg && butlerMsgIds.has(srcMsg)) return true;
    const fromJob: string = (ref.from_job_key ?? '').trim();
    if (fromJob && butlerJobKeys.has(fromJob)) return true;
    return false;
  }
  // # compat(v83): 兼容无 handoff_ref 的历史旧数据
  if (t.merged) return true;
  const mid: string = (t.message_id ?? '').trim();
  if (mid && butlerMsgIds.has(mid)) return true;
  const lText: string = (t.display || t.body || '').trim();
  return matchLegacyButlerHanded(legacySlots, rowAt, lText);
}

/** 将一个目标话题 key 规范化为 v83 outbox.payload.target_room（butler | lead:<project> | topic:<topic_key>） */
export function targetRoomForTopic(
  topicKey: string | null | undefined,
  butlerKey: string | null,
  snap?: Pick<SnapshotResponse, 'projects' | 'topics'>,
): string | undefined {
  const k: string = (topicKey ?? '').trim();
  if (!k) return undefined;
  if (butlerKey && k === butlerKey) return 'butler';
  const proj: SnapshotProject | undefined = snap?.projects.find((p: SnapshotProject) => p.lead_topic_key === k);
  if (proj) return `lead:${proj.key}`;
  const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === k);
  if (topic?.kind === 'butler') return 'butler';
  if (topic?.kind === 'lead' && topic.project_key) return `lead:${topic.project_key}`;
  return `topic:${k}`;
}

/** 全部动态页的成员与只看未读客户端精滤（与服务端 scope=activity 配合，确保切成员或跨端已读后即时收敛） */
export function filterActivityRows(
  rows: readonly RoomTurn[],
  opts: {
    role?: RoomRoleFilter;
    memberKey?: string | null;
    butlerKey?: string | null;
    snap?: Pick<SnapshotResponse, 'projects' | 'topics'>;
    unreadOnly?: boolean;
    activityMark?: RoomReadMark | null;
    homeReads?: Readonly<Record<string, RoomReadMark>> | null;
  },
): RoomTurn[] {
  const { role = 'all', memberKey = null, butlerKey = null, snap, unreadOnly = false, activityMark = null, homeReads = null } = opts;
  const leadsByTopic = new Map<string, string>();
  for (const p of snap?.projects ?? []) {
    if (p.lead_topic_key) leadsByTopic.set(p.lead_topic_key, p.key);
  }
  const topicProject = new Map<string, string>();
  for (const t of snap?.topics ?? []) {
    if (t.project_key) topicProject.set(t.key, t.project_key);
  }
  const filtered: RoomTurn[] = rows.filter((r: RoomTurn) => {
    if (memberKey) {
      if (memberKey === 'butler') {
        const isButlerTurn: boolean = r.topic_key === butlerKey || r.home_room === 'butler';
        const isLooseTopic: boolean = !leadsByTopic.has(r.topic_key) && !topicProject.has(r.topic_key) && r.topic_key !== butlerKey;
        if (!isButlerTurn && !isLooseTopic) return false;
      } else if (memberKey === 'topic') {
        if (r.topic_key === butlerKey || leadsByTopic.has(r.topic_key)) return false;
      } else if (memberKey.startsWith('lead:')) {
        const pk: string = memberKey.slice(5);
        const hitLead: boolean = leadsByTopic.get(r.topic_key) === pk
          || r.home_room === memberKey
          || (r.turn_project_key !== undefined ? r.turn_project_key === pk : topicProject.get(r.topic_key) === pk);
        if (!hitLead) return false;
      } else if (r.topic_key !== memberKey) {
        return false;
      }
    } else if (role !== 'all') {
      if (role === 'butler' && r.topic_key !== butlerKey && r.home_room !== 'butler') return false;
      if (role === 'lead' && !leadsByTopic.has(r.topic_key) && !(r.home_room?.startsWith('lead:'))) return false;
      if (role === 'topic' && (r.topic_key === butlerKey || leadsByTopic.has(r.topic_key))) return false;
    }
    if (unreadOnly) {
      if (!unreadCounts(r)) return false;
      if (activityMark && r.room_at <= activityMark.at) return false;
      if (isHomeRead(r, homeReads, 'activity', { butlerKey, topicProject, projects: snap?.projects, topics: snap?.topics })) return false;
    }
    return true;
  });
  return filtered.map((r: RoomTurn, i: number) => ({ ...r, seq: i + 1 }));
}

/**
 * 排成一条线：
 * - 管家：全部轮次；你说的那句后面写交给了谁（取它后面紧跟的那条管家回答的 handed）。
 * - 负责人：它的回答；你直接对它说的（不经管家）也在，写“→ X 负责人”；经管家转来的那句通过 v83 handoff_ref O(1) 精确去重，
 *   管家原话已滚出当前窗口时保留原话兜底；内部事件行不画，只有专项页（wakes）画负责人调度行和转交回执行。
 * - 普通话题：只有结论发到私聊的那一轮。
 * - 补上：专项建好/离开、等你回答的问题、引用转给话题的已完成发件（按 source_op / op_id 精确判重）。
 * 时刻相同按话题内的 seq；最后从 1 重新编号。
 */
export function buildRoom({ turns, outbox, snap, butler, wakes = false, hasOlder = false, floor }: Build): RoomTurn[] {
  const leads = new Map<string, SnapshotProject>();
  for (const p of snap?.projects ?? []) if (p.lead_topic_key) leads.set(p.lead_topic_key, p);
  const topics = new Map<string, SnapshotTopic>((snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t]));
  const byTopic = new Map<string, TurnView[]>();
  for (const t of turns) {
    const k: string = t.topic_key ?? '';
    if (!byTopic.has(k)) byTopic.set(k, []);
    byTopic.get(k)!.push(t);
  }
  const butlerMsgIds = new Set<string>();
  const butlerJobKeys = new Set<string>();
  const legacyHandedFromButler = new Map<string, LegacyButlerHandedSlot[]>();
  const topicOrder: [string, TurnView[]][] = [...byTopic.entries()];
  // 先处理管家桶收齐 O(1) source_message_id 与 from_job_key 索引（及旧数据 handed 过渡索引），再处理各负责人桶精确去重转交副本
  topicOrder.sort((a: [string, TurnView[]], b: [string, TurnView[]]) => (a[0] === butler ? -1 : b[0] === butler ? 1 : 0));
  const out: RoomTurn[] = [];
  for (const [key, list] of topicOrder) {
    // 管家其余几路的行和管家自己的行可能同号（seq 是它前面管家有几条）：同号时管家自己的在前，几路按路、按那一路里的先后
    list.sort((a: TurnView, b: TurnView) => a.seq - b.seq || (a.track ?? 0) - (b.track ?? 0) || (a.track_seq ?? 0) - (b.track_seq ?? 0));
    const lead: SnapshotProject | undefined = leads.get(key);
    list.forEach((t: TurnView, i: number) => {
      const row: RoomTurn = { ...t, topic_key: key, room_at: turnAt(t), orig_seq: t.seq };
      if (key === butler) {
        if (t.role === 'owner') {
          const answer: TurnView | undefined = list.slice(i + 1).find((x: TurnView) => x.role !== 'owner' && sameTrack(x, t));
          row.route = routeWords(answer?.handed);
          row.targets = (answer?.handed ?? []).map((h: HandedTarget) => h.key);
          row.routeView = { via: 'butler', to: row.targets };
          row.answer_key = answerKey(list, i);
          if (!t.merged) {
            if (t.message_id) butlerMsgIds.add(t.message_id.trim());
            const srcOp: string = turnSourceOp(t);
            if (srcOp) {
              butlerMsgIds.add(srcOp);
              butlerMsgIds.add(`web-${srcOp}`);
            }
            if (t.key) butlerMsgIds.add(t.key);
            if (answer?.handed?.length) {
              const ansAt: number = Math.max(row.room_at, turnAt(answer));
              const text: string = (t.display || t.body || '').trim();
              for (const h of answer.handed) {
                if (!legacyHandedFromButler.has(h.key)) legacyHandedFromButler.set(h.key, []);
                legacyHandedFromButler.get(h.key)!.push({ at: row.room_at, ansAt, text, used: false });
              }
            }
          }
        } else if (t.job_id) {
          butlerJobKeys.add(t.job_id.trim());
          butlerJobKeys.add(`${key}:${t.job_id.trim()}`);
        }
        out.push(row);
      } else if (lead) {
        if (t.role === 'event' && !(wakes && (t.wake || isHandoverReceipt(t)))) return;
        if (t.role === 'owner') {
          if (t.by && t.by !== 'owner') return;
          const viaButler: boolean = Boolean(t.handoff_ref) || t.via === 'butler' || t.source === 'relay';
          if (viaButler) {
            if (isButlerHandoffDeduped(t, row.room_at, butlerMsgIds, butlerJobKeys, legacyHandedFromButler.get(key))) return;
            row.route = `→ 管家 → ${leadName(lead.title)}`;
            row.targets = [key];
            row.routeView = { via: 'butler', to: [key] };
          } else {
            row.route = `→ ${leadName(lead.title)}`;
            row.targets = [key];
            row.routeView = { to: [key] };
          }
          row.answer_key = answerKey(list, i);
        }
        out.push(row);
      } else if (t.role !== 'owner' && (t.relayed_at || (Array.isArray(t.feed_scopes) && t.feed_scopes.length > 0)) && topics.has(key)) {
        out.push(row);
      }
    });
  }
  let earliestAt: number | null = null;
  if (hasOlder) {
    if (typeof floor === 'number' && Number.isFinite(floor) && floor > 0) {
      earliestAt = floor;
    } else {
      for (const row of out) {
        if (isRoomPinnedTurn(row)) continue;
        if (row.room_at > 0 && (earliestAt === null || row.room_at < earliestAt)) earliestAt = row.room_at;
      }
    }
  }
  for (const p of snap?.projects ?? []) {
    if (!p.lead_topic_key || !p.started_at) continue;
    if (!hasOlder || (earliestAt !== null && p.started_at >= earliestAt)) {
      out.push(synth(`pj-in-${p.key}`, p.lead_topic_key, p.started_at, 'project', `专项「${p.title}」建好了，${leadName(p.title)}加入`));
    }
    const gone: string | undefined = GONE_PROJECT[p.status];
    if (gone && p.updated_at > p.started_at && (!hasOlder || (earliestAt !== null && p.updated_at >= earliestAt))) {
      out.push(synth(`pj-out-${p.key}`, p.lead_topic_key, p.updated_at, 'project', `专项「${p.title}」${gone}，${leadName(p.title)}离开`));
    }
  }
  for (const q of snap?.questions ?? []) {
    if (q.state !== 'open' || !q.questions.length) continue;
    const t: SnapshotTopic | undefined = topics.get(q.topic_key);
    if (!t && !leads.has(q.topic_key) && q.topic_key !== butler) continue;
    if (!t && !q.asked_at) continue;
    const head: string = q.questions[0].question || q.questions[0].header || '';
    const more: string = q.questions.length > 1 ? `（共 ${q.questions.length} 题）` : '';
    const row: RoomTurn = synth(`q-${q.token}`, q.topic_key, q.asked_at ?? t?.updated_at ?? 0, 'question', `${head}${more}`);
    row.ref = q.topic_key;
    out.push(row);
  }
  // 精确按 source_op / op_id 识别已回显的网页发件；仅对完全缺少 source_op 的旧后端历史轮次按同 topic_key + 正文兜底
  const echoedOps = new Set<string>();
  const legacyEchoedByTopic = new Set<string>();
  for (const t of turns) {
    if (t.role !== 'owner') continue;
    const op: string = turnSourceOp(t);
    if (op) {
      echoedOps.add(op);
    } else if (t.topic_key && t.body.trim()) {
      legacyEchoedByTopic.add(`${t.topic_key}\u0000${t.body.trim()}`);
    }
  }
  const who = (k: string): string => {
    if (k === butler) return '管家';
    const p: SnapshotProject | undefined = leads.get(k);
    if (p) return leadName(p.title);
    const t: SnapshotTopic | undefined = topics.get(k);
    return t?.number ? `T${t.number}` : t?.title ?? '话题';
  };
  for (const o of outbox) {
    // 交给管家、负责人的话会作为它们的一轮回来；交给普通话题的（引用了它的结论）只在话题里，这里补一行
    if (o.kind !== 'say' || o.state !== 'done' || !o.topic_key || o.topic_key === butler || leads.has(o.topic_key)) continue;
    const text: string = typeof o.payload?.text === 'string' ? o.payload.text : '';
    if (!text.trim() || echoedOps.has(o.op_id) || legacyEchoedByTopic.has(`${o.topic_key}\u0000${text.trim()}`)) continue;
    const t: SnapshotTopic | undefined = topics.get(o.topic_key);
    const at: number = Date.parse(o.created_at) / 1000 || 0;
    const row: RoomTurn = { ...synth(`ob-${o.op_id}`, o.topic_key, at, 'sent', text), role: 'owner' };
    row.ref = o.topic_key;
    row.answer_key = '';  // 话题对它的回答是一条结论行，不认领这句：单独成组
    row.route = `→ ${t?.number ? `T${t.number}` : t?.title ?? '话题'}`;
    row.targets = [o.topic_key];
    row.routeView = { to: [o.topic_key] };
    // v31：点了几位的那句（payload.to）：写谁汇总、谁协助（交给的那位就是汇总方）
    const to: string[] = Array.isArray(o.payload?.to) ? (o.payload.to as unknown[]).filter((k): k is string => typeof k === 'string') : [];
    const helpers: string[] = to.filter((k: string) => k !== o.topic_key);
    if (helpers.length) {
      row.route = `→ ${who(o.topic_key)} 汇总 · 协助 ${helpers.map(who).join('、')}`;
      row.targets = [o.topic_key, ...helpers];
      row.routeView = { to: [], integrator: o.topic_key, helpers };
    }
    out.push(row);
  }
  out.sort((a: RoomTurn, b: RoomTurn) => a.room_at - b.room_at
    || (a.topic_key === b.topic_key ? a.seq - b.seq || (a.track ?? 0) - (b.track ?? 0) || (a.track_seq ?? 0) - (b.track_seq ?? 0) : 0));
  return out.map((t: RoomTurn, i: number) => ({ ...t, seq: i + 1 }));
}

/** 专项页（T624）：大厅里和这位负责人有关的那部分——它说的、你对它说的（直接说或经管家转来）、专项里话题发到私聊的结论和问题、专项的进出；
 *  负责人在跑轮次锚定在子话题交回与用户最新插话下方，避免 started_at 较早导致在跑过程卡悬在旧位置 */
export function onlyLead(rows: RoomTurn[], lead: string, project: string, snap: SnapshotResponse | undefined, butler: string | null): RoomTurn[] {
  const mine = new Set<string>((snap?.topics ?? []).filter((t: SnapshotTopic) => t.project_key === project && t.kind === 'topic').map((t: SnapshotTopic) => t.key));
  const filtered: RoomTurn[] = rows.filter((t: RoomTurn) => {
    if (t.synth === 'collab') return !!t.targets?.includes(lead) || mine.has(t.topic_key);
    if (t.topic_key === lead) return true;
    if (t.topic_key === butler) return t.role === 'owner' && !!t.targets?.includes(lead);
    if (t.synth === 'sent') return mine.has(t.ref ?? '');
    return mine.has(t.topic_key);
  });
  const isLeadLive = (t: RoomTurn): boolean =>
    !t.synth && t.topic_key === lead && t.role !== 'owner' && t.role !== 'event' && t.status === 'running';
  const movedKeys = new Set<string>();
  const rest: RoomTurn[] = [];
  const liveTail: RoomTurn[] = [];
  let lastNonLiveIdx = -1;
  for (let i = filtered.length - 1; i >= 0; i -= 1) {
    if (!isLeadLive(filtered[i])) {
      lastNonLiveIdx = i;
      break;
    }
  }
  filtered.forEach((t: RoomTurn, idx: number) => {
    if (isLeadLive(t) && idx < lastNonLiveIdx) {
      movedKeys.add(t.key);
      liveTail.push(t);
    } else {
      rest.push(t);
    }
  });
  const ordered: RoomTurn[] = movedKeys.size
    ? [
        ...rest.map((t: RoomTurn) => (t.role === 'owner' && t.answer_key && movedKeys.has(t.answer_key) ? { ...t, answer_key: '' } : t)),
        ...liveTail,
      ]
    : filtered;
  return ordered.map((t: RoomTurn, i: number) => ({ ...t, seq: i + 1 }));
}

export interface RoomSeqResolution {
  /** 已在当前 roomTurns 中命中的重编显示序号（供 DOM data-seq 查找、展开窗口与高亮）；尚未加载时为 null */
  displaySeq: number | null;
  /** 传给 loadOlderRoom 向服务端往前补拉的原始序号 */
  fetchSeq: number;
  /** 是否已在当前 roomTurns 中找到目标轮次 */
  loaded: boolean;
}

/**
 * 大厅与负责人页把原始轮次重编为 1..N（原序号保留在 orig_seq）。
 * 外部链接 / 搜索传来的 ?seq= 是主说话人（管家或负责人）的原始序号：
 * 按 topic_key + orig_seq（兼容无 orig_seq 的单测数据回退 t.seq）解析成当前重编序号，避免错位或误判已加载。
 */
export function resolveRoomSeqTarget(
  roomTurns: readonly RoomTurn[],
  topicKey: string,
  rawSeq: number,
): RoomSeqResolution {
  // 管家其余几路的行和管家自己的行同号，链接里的 seq 指的是管家自己那一条
  const hit: RoomTurn | undefined = roomTurns.find(
    (t: RoomTurn) => !t.synth && !t.track && t.topic_key === topicKey && (t.orig_seq ?? t.seq) === rawSeq,
  );
  if (hit) return { displaySeq: hit.seq, fetchSeq: rawSeq, loaded: true };
  return { displaySeq: null, fetchSeq: rawSeq, loaded: false };
}

/**
 * 专项页的负责人对话（T952）：负责人自己在等你答的题，和话题页上同一道题一样画——顶上“等你 · 要你定”、底下问题面板、输入框就是回答。
 * 题和它的发件行（交过回答的锁住）都从负责人自己的对话（`own`，/api/topics/<负责人>）读，发件行再并上大厅的；
 * 大厅不是哪一个话题的，没有这道题（大厅里的题是一行“等你”，点了去那个话题答）。以前专项页也一律没有，题只在从看板点进负责人时才看得到。
 */
export function roomQuestion<Q>(lead: boolean, own: { question?: Q | null; outbox?: OutboxView[] } | undefined, roomOutbox: OutboxView[]): { question: Q | null; ops: OutboxView[] } {
  if (!lead) return { question: null, ops: roomOutbox };
  const mine: OutboxView[] = own?.outbox ?? [];
  const seen = new Set<string>(mine.map((o: OutboxView) => o.op_id));
  return { question: own?.question ?? null, ops: [...mine, ...roomOutbox.filter((o: OutboxView) => !seen.has(o.op_id))] };
}

/** 管家其余几路的行只和同一路的配（没有 track 的是管家自己那一路） */
const sameTrack = (a: TurnView, b: TurnView): boolean => (a.track ?? 0) === (b.track ?? 0);

/** 一个对话（按 seq 排好）里第 i 行你说的话该配的回答：它后面同一路里第一条回答（role agent）的 key，没有就是空串 */
function answerKey(list: TurnView[], i: number): string {
  return list.slice(i + 1).find((x: TurnView) => x.role === 'agent' && sameTrack(x, list[i]))?.key ?? '';
}

function synth(key: string, topic: string, at: number, kind: 'project' | 'question' | 'sent', body: string): RoomTurn {
  return {
    key, seq: 0, role: kind === 'sent' ? 'owner' : 'event', status: 'done', body, job_id: null,
    started_at: at, ended_at: at, artifacts: [], topic_key: topic, room_at: at, synth: kind,
  };
}

/** 说话的是谁，头像跟飞书私聊区一样（T645）：管家一张固定图；负责人用它专项的固定头像（`avatar`，旧数据没有）；话题用自己的 T 号（`number`） */
export interface Speaker {
  name: string;
  kind: 'butler' | 'lead' | 'topic';
  /** 负责人：专项的固定头像名（Covey v30） */
  avatar?: string;
  /** 话题：T 号 */
  number?: number | null;
  /** 话题：标题（T 号在头像上，名字只写标题） */
  title?: string;
}

/** 全部动态中单条发言的「回这句」轻按钮文案 */
export function activityReplyLabel(sp: Speaker): string {
  if (sp.kind === 'butler') return '回管家';
  if (sp.kind === 'lead') return '回负责人';
  return sp.number ? `回 T${sp.number}` : '回这句';
}

/** 一条回答是谁说的：管家、“X 负责人”，或“T12 标题” */
export function speaker(t: RoomTurn, snap: SnapshotResponse | undefined, butler: string | null): Speaker {
  const topic: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === t.topic_key);
  if (t.topic_key === butler || topic?.kind === 'butler') return { name: '管家', kind: 'butler' };
  const p: SnapshotProject | undefined = snap?.projects.find(
    (x: SnapshotProject) => x.lead_topic_key === t.topic_key || (topic?.kind === 'lead' && Boolean(topic.project_key) && x.key === topic.project_key),
  );
  if (p) return { name: leadName(p.title), kind: 'lead', ...(p.avatar ? { avatar: p.avatar } : {}) };
  if (topic?.kind === 'lead') return { name: topic.title || '负责人', kind: 'lead' };
  const num: number | null = topic?.number && topic.number > 0 ? topic.number : null;
  return topic
    ? { name: `${num ? `T${num} ` : ''}${topic.title}`, kind: 'topic', number: num, title: topic.title }
    : { name: '话题', kind: 'topic' };
}

/** 编辑器里光标前那段字的胶囊占位（胶囊不是“@ 前面的字母数字”，也不是查询词的一部分） */
export const OBJ = '\uFFFC';

/**
 * 光标前正在打的 @（同时认半角 @ 与中文键盘全角 ＠）：返回触发词和触发符号位置；不在打就是 null。
 * 中文后紧挨着也算（“请@T5”“请＠T5”），字母数字、下划线后面的不算（邮箱 a@b）。
 */
export function mentionAt(text: string, caret: number): { query: string; start: number } | null {
  const pos: number = Math.max(0, Math.min(caret, text.length));
  const before: string = text.slice(0, pos);
  const m: RegExpMatchArray | null = before.match(/(?:^|[^A-Za-z0-9_])[@＠]([^\s@＠\uFFFC]{0,20})$/u);
  if (!m) return null;
  return { query: m[1], start: pos - m[1].length - 1 };
}

/** 光标前正在打的 @ / ＠：查询词、触发片段在正文里的起止位置，以及是否仍在输入法组字中 */
export interface MentionTrigger {
  query: string;
  from: number;
  to: number;
  composing?: boolean;
}

/**
 * 计算输入框当前的 @ / ＠ 候选触发状态：
 * - 非组字态按光标前 mentionAt 实时计算；退格删掉触发符或输入空格后立即返回 null 关闭候选。
 * - 组字态（中文输入法或移动联想键盘）若已命中 @ / ＠ 则直接弹出并标 composing=true；
 *   若候选已打开且输入法在未落字拼音中插入空格，只要原触发符仍在且同行未越界，保留查询词并延伸替换终点 to，避免吞掉候选。
 */
export function resolveMentionTrigger(
  text: string,
  caret: number,
  composing: boolean,
  prev: MentionTrigger | null,
): MentionTrigger | null {
  const pos: number = Math.max(0, Math.min(caret, text.length));
  const direct = mentionAt(text, pos);
  if (direct) {
    return composing
      ? { query: direct.query, from: direct.start, to: pos, composing: true }
      : { query: direct.query, from: direct.start, to: pos };
  }
  if (!composing || !prev || pos <= prev.from) return null;
  const ch: string = text.slice(prev.from, prev.from + 1);
  if (ch !== '@' && ch !== '＠') return null;
  const span: string = text.slice(prev.from + 1, pos);
  if (/[\r\n\uFFFC]/u.test(span) || span.length > 32) return null;
  return { query: prev.query, from: prev.from, to: pos, composing: true };
}

/** @ 候选：名字里有打的字（不分大小写）的成员 */
export function mentionMatches(list: Member[], query: string): Member[] {
  const q: string = query.trim().toLowerCase();
  return q ? list.filter((m: Member) => m.name.toLowerCase().includes(q)) : list;
}

const QUOTE_CHARS = 300;

/** 引用的那段：去掉多余空行，太长截断 */
export function quoteText(text: string): string {
  const t: string = text.replace(/\r/gu, '').replace(/\n{3,}/gu, '\n\n').trim();
  return t.length > QUOTE_CHARS ? `${t.slice(0, QUOTE_CHARS)}…` : t;
}

/** 发出去的正文：有引用时在前面放一段 Markdown 引用（“> 引用 T12 标题：”），和飞书里引用一条回复一样交给模型 */
export function withQuote(text: string, quote: Quote | null): string {
  const body: string = text.trim();
  if (!quote) return body;
  const lines: string[] = quoteText(quote.text).split('\n').map((l: string) => `> ${l}`);
  return `> 引用 ${quote.who}：\n${lines.join('\n')}\n\n${body}`;
}

/** 这句话交给谁：@ 的那位优先，其次是引用的那条的话题，都没有就是管家 */
export function targetOf(to: Member | null, quote: Quote | null, butler: string | null, snap: SnapshotResponse | undefined): Target | null {
  if (to) return { key: to.key, label: to.name };
  if (quote) {
    const p: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.lead_topic_key === quote.topic);
    if (quote.topic === butler) return { key: quote.topic, label: '管家' };
    if (p) return { key: quote.topic, label: leadName(p.title) };
    const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === quote.topic);
    return { key: quote.topic, label: t?.number ? `T${t.number}` : t?.title ?? '话题' };
  }
  return butler ? { key: butler, label: '管家' } : null;
}
