/* 网页发给 Covey 的操作（发件箱）从点下去到有回执，各处用同一套说法（T647 P1-C2），同一个等法在 opTrack.ts（T765）：
 * 发送中 → 已发出，等 Covey → Covey 回的那句（办好了）/ 没办成：原因；等满 OP_WAIT_MS 还没回音不算失败，
 * 操作留在发件箱里，Covey 回来会接着办。纯函数，单测在 scripts/words.test.mjs。 */
import type { OutboxView } from '@shared/api.interface';

/** 一条操作走到哪了：unsent 是请求本身没发出去（网络、校验），timeout 是等满了还没回音（不是失败） */
export type OpPhase = 'sending' | 'waiting' | 'done' | 'failed' | 'unsent' | 'timeout';

/** 等回执最多等多久；Covey 每半秒取一次发件，通常一两秒就回 */
export const OP_WAIT_MS = 60000;
/** 回执里给人看的那句：去掉开关名这类内部词（“整理专项没有开（COVEY_PROJECT_TIDY）”→“整理专项没有开”），多余的空白收成一个 */
export function plainReceipt(message: string | null | undefined): string {
  return String(message ?? '')
    // 旧 Covey 的「不管了」没开看板时说“只记在这台设备上”：网页已不在本机另记（P1-C3），照实说无法移除
    .replace(/[，,]\s*只记在这台设备上/gu, '，无法从看板移除')
    .replace(/\s*[（(][^（）()]*\b(?:COVEY|LARK_BRIDGE)_[A-Z0-9_]+[^（）()]*[）)]/gu, '')
    .replace(/\b(?:COVEY|LARK_BRIDGE)_[A-Z0-9_]+(?:=\S+)?/gu, '')
    .replace(/[ \t]{2,}/gu, ' ')
    .replace(/\s+([，。；：])/gu, '$1')
    .trim();
}

/** 一条操作此刻的那句话。message：done、failed 时是 Covey 的回执，unsent 时是请求失败的原因 */
export function opWords(phase: OpPhase, message?: string | null): string {
  const said: string = plainReceipt(message);
  switch (phase) {
    case 'sending':
      return '发送中…';
    case 'waiting':
      return '已发出，等 Covey 处理…';
    case 'done':
      return said || '已执行';
    case 'failed':
      return `没办成：${said || 'Covey 没说原因'}`;
    case 'unsent':
      return `没发出去：${said || '连不上网页服务'}`;
    default:
      return 'Covey 还没回音：操作留在发件箱里，Covey 回来会接着办';
  }
}

/** 输入框发的话，气泡里写的几个词：写进网页库了（POST 成功）、等 Covey 确认（超时不回滚）、Covey 回执后写它的原话 */
export const SENT_WORD = '✓ 已发出';
export const AWAITING_CONFIRM_WORD = '等 Covey 确认';
const SENT_TITLE = '已写进发件箱：Covey 在线马上办，不在线时回来接着办';

/** 输入框发出去的一句话的气泡：phase 是网页库这一步（sending 还在发、sent 写进去了、failed 没发出去），row 是发件箱那一行，tracked 是跟踪器问到的回执。
 * 回执（办好了）写 Covey 的原话（plainReceipt），不是笼统的“已执行”；超时进入 awaitingConfirm 时温和展示“等 Covey 确认”，不静默回滚。
 * tone：wait 还没回音、ok 办好了、bad 没办成 */
export function bubbleWords(
  p: { phase: 'sending' | 'sent' | 'failed'; error?: string; awaitingConfirm?: boolean; rejected?: boolean },
  row?: { state: string; message?: string | null },
  tracked?: { phase: OpPhase | 'awaiting_confirm'; message?: string | null },
): { text: string; tone: 'wait' | 'ok' | 'bad'; faded: boolean; title: string } {
  // 服务端发件箱已有同 op_id 的记录时，优先以服务端状态为准（哪怕本页 POST 曾因断网/502 标成 failed，也不能把已收下的单继续画成没发出去）
  if (row) {
    if (row.state === 'failed') return { text: opWords('failed', row.message), tone: 'bad', faded: false, title: '' };
    if (row.state === 'done') return { text: opWords('done', row.message), tone: 'ok', faded: false, title: '' };
    if (row.state === 'new') {
      if (p.awaitingConfirm || tracked?.phase === 'timeout' || tracked?.phase === 'awaiting_confirm') {
        return { text: AWAITING_CONFIRM_WORD, tone: 'wait', faded: false, title: opWords('timeout') };
      }
      return { text: SENT_WORD, tone: 'wait', faded: false, title: SENT_TITLE };
    }
  }
  if (p.phase === 'failed') {
    if (tracked?.phase === 'done') return { text: opWords('done', tracked.message), tone: 'ok', faded: false, title: '' };
    if (p.rejected) return { text: opWords('failed', p.error || tracked?.message), tone: 'bad', faded: false, title: '' };
    return { text: opWords('unsent', p.error), tone: 'bad', faded: false, title: '' };
  }
  const state: string = tracked?.phase === 'done' || tracked?.phase === 'failed' ? tracked.phase : '';
  const message: string | null | undefined = tracked?.message;
  if (state === 'failed') return { text: opWords('failed', message), tone: 'bad', faded: false, title: '' };
  if (state === 'done') return { text: opWords('done', message), tone: 'ok', faded: false, title: '' };
  if (p.awaitingConfirm || tracked?.phase === 'timeout' || tracked?.phase === 'awaiting_confirm') {
    return { text: AWAITING_CONFIRM_WORD, tone: 'wait', faded: false, title: opWords('timeout') };
  }
  if (p.phase === 'sent') return { text: SENT_WORD, tone: 'wait', faded: false, title: SENT_TITLE };
  return { text: opWords('sending'), tone: 'wait', faded: true, title: '' };
}

/** 发件箱一行的状态换成 OpPhase（new 还在等） */
const rowPhase = (state: string): OpPhase => (state === 'done' ? 'done' : state === 'failed' ? 'failed' : 'waiting');

/** 已请求停止、还没停下（T765 F2 的停止钮，T1130 起在跑那一轮的状态、页头、侧栏、看板也这么写） */
export const STOPPING_WORD = '正在停…';

/** 话题页“动作”的名字：结果行写“停止：已执行”“作废记忆：没办成：…” */
const OP_NAME: Record<string, string> = {
  answer: '回答',
  stop: '停止',
  reopen: '继续专项',
  forget: '作废记忆',
  switch: '换配置',
  recover: '接着做',
  dismiss: '不管了',
  tidy: '整理',
  tidy_decide: '整理建议',
  project_finish: '收尾专项',
  project_stop: '停止专项',
  memory_undo: '撤销记忆',
  revisit_cancel: '取消定时回看',
  revisit_now: '立即回看',
  bg_stop: '停掉长命令',
  schedule_save: '保存周期任务',
  schedule_remove: '删除周期任务',
  topic_move: '调整归属',
  project_rename: '专项改名',
  project_avatar: '更换头像',
  topic_fetch: '取回话题',
  steps_fetch: '加载完整步骤',
  share_doc: '导出飞书文档',
  queue_edit: '修改排队消息',
  owner_send_act: '代发草稿',
  plugin_op: '插件操作',
  artifact_fetch: '打开产物',
  browser_op: '网页签操作',
  stuck_look: '运行诊断',
  end: '终结话题',
};

/** 话题页里一条动作（回答、补充说明、停止、换配置、恢复…）的结果行。换配置、恢复办好时直接写 Covey 的回执（从什么换成什么、任务几号） */
export function opLine(o: Pick<OutboxView, 'kind' | 'payload' | 'state' | 'message'>): string {
  const p: Record<string, unknown> = o.payload ?? {};
  const lesser: string = o.kind !== 'answer' ? '' : p.skip === true ? '补充说明' : p.ask === true ? '先问一句' : p.aside === true ? '不处理' : p.restore === true ? '撤销不处理' : p.delegate === true ? '交给你定' : p.hold_auto === true ? '先等我' : p.stop_auto === true ? '停下来' : p.override_auto === true ? '改选' : '';
  const what: string = lesser || (o.kind === 'stop' && p.collab ? '停止本次协作' : o.kind === 'stop' && p.job_id ? '撤回排队消息' : OP_NAME[o.kind] ?? o.kind);
  const phase: OpPhase = rowPhase(o.state);
  const autoCtl: boolean = o.kind === 'answer' && (p.stop_auto === true || p.override_auto === true);
  if ((autoCtl || o.kind === 'switch' || o.kind === 'recover' || o.kind === 'memory_undo' || o.kind === 'revisit_cancel' || o.kind === 'revisit_now' || o.kind === 'bg_stop' || o.kind === 'owner_send_act' || o.kind === 'stuck_look' || o.kind === 'end') && phase === 'done' && plainReceipt(o.message)) return plainReceipt(o.message);
  return `${what}：${opWords(phase, o.message)}`;
}
