// 数据约定 v34（covey docs/web.md）：专项的收尾、停止，到点回来看，代发草稿，完成标准与改动两行，记忆的「不对」，要你处理的权威计数。
// 跑：npm run test:v34
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
// v34.ts 按功能拆成 webOps.ts、laterWords.ts、deliveryWords.ts，V34Bits.tsx 拆成 ProjectOps.tsx、LaterBits.tsx、MemoryWrong.tsx（T1171）
import * as W from '../client/src/cv/webOps.ts';
import * as L from '../client/src/cv/laterWords.ts';
import * as D from '../client/src/cv/deliveryWords.ts';
import * as P from '../client/src/cv/projectData.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import { OUTBOX_KINDS, SETTINGS_KEYS } from '../shared/api.interface.ts';

const V = { ...W, ...L, ...D };
const readBits = () => ['ProjectOps.tsx', 'LaterBits.tsx', 'MemoryWrong.tsx'].map((f) => readFileSync(join(CV, f), 'utf8')).join('\n');

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const NOW = Date.parse('2026-11-23T10:00:00+08:00') / 1000;

test('新操作和新的设置条目网页认得：收尾、停止、记忆的不对，settings 的 asks', () => {
  for (const k of ['project_finish', 'project_stop', 'memory_undo', 'revisit_cancel', 'revisit_now']) assert.ok(OUTBOX_KINDS.includes(k), k);
  assert.ok(SETTINGS_KEYS.includes('asks'));
});

test('只在 Covey 认这个操作时画新按钮（settings.ops）：旧 Covey 没有 ops，一律不画', () => {
  assert.equal(V.canDo(undefined, 'project_finish'), false);
  assert.equal(V.canDo(['say', 'recover'], 'memory_undo'), false);
  assert.equal(V.canDo(['say', 'memory_undo'], 'memory_undo'), true);
  const bits = readBits();
  for (const k of ['project_finish', 'project_stop', 'memory_undo']) assert.match(bits, new RegExp(`canDo\\(ops, '${k}'\\)`, 'u'), k);
  // 停止先问一句（确认停止），不是一点就停；你停住的专项原地有「继续」（reopen 是老操作，旧 Covey 也认，不看 ops）
  assert.match(bits, /确认停止/u);
  assert.match(bits, /again: 'reopen'/u);
});

test('收尾、停止给哪些专项：收尾给在做、等你和停住、收起的，停止只给在做、等你的', () => {
  assert.deepEqual(['在做', '等你', '停住', '收起', '做完', '已取消'].map((status) => P.canFinish({ status })), [true, true, true, true, false, false]);
  assert.deepEqual(['在做', '等你', '停住', '收起', '做完', '已取消'].map((status) => P.canStop({ status })), [true, true, false, false, false, false]);
});

test('要你处理的数只从列出的条目数，Covey 另推的 snap.asks 不再盖掉它（T978：顶上 1 件、下面一件都没有）', () => {
  const local = { waiting: [{}, {}], stopped: [{}], stuck: [], projects: [{}], proposals: [{}] };
  assert.deepEqual(P.askCounts(local), { waiting: 3, stopped: 2, stuck: 0 });
  assert.equal(P.askSum({ waiting: 3, stopped: 0, stuck: 1 }), 4);
  assert.equal(P.askNumbers, undefined);
  // 外壳拆成 Shell + Sidebar + TabBar + Head + shellNav（T1171）：'Shell.tsx' 读整组
  const read = (f) => (f === 'Shell.tsx' ? ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'] : [f]).map((x) => readFileSync(join(CV, x), 'utf8')).join('\n');
  for (const f of ['Board.tsx', 'Shell.tsx']) {
    const src = read(f);
    assert.match(src, /askCounts\(/u, f);
    assert.doesNotMatch(src, /(snap|data)\.asks\b/u, `${f} 还在用 Covey 另推的数`);
  }
});

test('Covey 定时回看：主语是 Covey，今天的只写时刻，过了时间说已到点，正在回看单独一句', () => {
  assert.equal(V.revisitWords({ at: NOW + 3600, what: 'CI 跑完没有' }, NOW), 'Covey 将于 11:00 自动回看：CI 跑完没有');
  assert.equal(V.revisitWords({ at: NOW - 60, what: '' }, NOW), '已到点，Covey 即将自动回看');
  assert.equal(V.revisitWords({ at: NOW + 86400, what: '复查' }, NOW), 'Covey 将于 11-24 10:00 自动回看：复查');
  assert.equal(V.revisitWords({ at: NOW - 60, what: '看 CI', running: true }, NOW), 'Covey 正在自动回看：看 CI');
  // 不再说“约好回来看”“该回来看了”：读着像等你回来看（T675、T611 挂在页面上被当成待办）
  for (const r of [{ at: NOW + 60, what: 'x' }, { at: NOW - 60, what: 'x' }, { at: NOW, what: 'x', running: true }]) {
    assert.doesNotMatch(V.revisitWords(r, NOW), /约好|该回来看/u);
  }
});

test('定时回看的「取消」：Covey 认 revisit_cancel、带 set_at、还没开始回看才给；旧 Covey 一律不画', () => {
  const r = { at: NOW + 60, what: 'x', set_at: 1800000000.5 };
  assert.equal(V.canCancelRevisit(['say', 'revisit_cancel'], r), true);
  assert.equal(V.canCancelRevisit(['say'], r), false);
  assert.equal(V.canCancelRevisit(undefined, r), false);
  assert.equal(V.canCancelRevisit(['revisit_cancel'], { at: NOW + 60, what: 'x' }), false); // 旧 Covey 的数据没有 set_at
  assert.equal(V.canCancelRevisit(['revisit_cancel'], { ...r, running: true }), false); // 正在回看，取消不了这一次
  assert.equal(V.canCancelRevisit(['revisit_cancel'], undefined), false);
  assert.notEqual(V.revisitMark('t1', 1.5), V.revisitMark('t1', 2.5)); // 换了新的预约，不跟着隐藏
  const bits = readBits();
  const later = bits.slice(bits.indexOf('export const LaterLine'), bits.indexOf('export const DraftLines'));
  assert.match(later, /canCancelRevisit\(ops, r\)/u);
  assert.match(later, /kind: 'revisit_cancel'.*payload: \{ set_at: r\.set_at \}/u);
  assert.match(later, /useOutboxOp\(\)/u); // 点击有反馈（发送中 / 回执）
  assert.match(later, /putCancelled\(/u); // 办好后这一条消失
  assert.match(bits, /<b>Covey 定时回看<\/b>/u);
  assert.doesNotMatch(bits.slice(bits.indexOf('export const LaterPanel')), /<Link className="nb-row[^>]*>[^]*?<LaterLine/u); // 按钮不放在链接里
});

test('后端推的定时回看：认 set_at 和 running，形状不对就当没有；取消的形状只认 topic_key 和 set_at', () => {
  assert.deepEqual(S.revisitOf({ at: 1800000000, what: '看 CI', set_at: 1799999000.25, running: true }), { at: 1800000000, what: '看 CI', set_at: 1799999000.25, running: true });
  assert.deepEqual(S.revisitOf({ at: 1800000000, what: '看 CI' }), { at: 1800000000, what: '看 CI' });
  assert.deepEqual(S.revisitOf({ at: 1800000000, what: '', set_at: -1, running: 'yes' }), { at: 1800000000, what: '' });
  assert.equal(S.revisitOf({ at: 0, what: 'x' }), undefined);
  assert.deepEqual(C.revisitCancelShape({ set_at: 1799999000.25 }, 'topic1', ''), { set_at: 1799999000.25 });
  for (const [payload, topic, project] of [[{}, 'topic1', ''], [{ set_at: 'x' }, 'topic1', ''], [{ set_at: 5, extra: 1 }, 'topic1', ''], [{ set_at: 5 }, '', ''], [{ set_at: 5 }, 'topic1', 'p1'], [{ set_at: -3 }, 'topic1', '']]) {
    assert.ok('error' in C.revisitCancelShape(payload, topic, project), JSON.stringify([payload, topic, project]));
  }
});

test('代发草稿只读：一句话说给谁、写了什么，没发出去的说要在卡上再点', () => {
  assert.equal(V.draftWords({ id: 'd1', to: '张三', state: 'waiting', preview: '周报已更新', created_at: null }), '→ 张三：周报已更新');
  assert.equal(V.draftWords({ id: 'd2', to: '', state: 'failed', preview: '', created_at: null }), '→ 收件人待定（没发出去，要在卡上再点一次）');
  // 网页不发任何消息：草稿那几行只有去飞书的链接，没有发件操作
  const bits = readBits();
  // 草稿那几行和看板主栏的代发一组（DraftPanel，T973 从原来的 LaterPanel 拆出来）；定时回看的「取消」在 RevisitPanel，不算
  const drafts = bits.slice(bits.indexOf('export const DraftLines'), bits.indexOf('export const RevisitPanel'));
  assert.ok(drafts.includes('export const DraftPanel'));
  assert.doesNotMatch(drafts, /\.run\(|postOutbox|kind:/u);
});

test('完成标准一行和改动一行，和飞书答案卡同义', () => {
  assert.deepEqual(V.criteriaSummary([{ item: 'a', state: '满足' }, { item: 'b', state: '没满足' }, { item: 'c', state: '没查' }]),
    { text: '1/3 满足 · 1 条没满足 · 1 条没查', unmet: 2 });
  assert.deepEqual(V.criteriaSummary([{ item: 'a', state: '满足' }]), { text: '1/1 满足', unmet: 0 });
  assert.deepEqual(V.criteriaSummary(undefined), { text: '', unmet: 0 });
  assert.deepEqual(V.deliveryBits({ commit: 'd060d7da0d74703e5f59a7d9eaf3eb1b0373722f 3854a59', deployed: '第 9 代', verified: 'lint 通过' }),
    ['提交 d060d7d 3854a59', '已部署：第 9 代', '已自检']);
  assert.deepEqual(V.deliveryBits({ verified: '读了报告' }), ['已自检']);
  assert.deepEqual(V.deliveryBits(undefined), []);
});

test('服务端：到点回来看、代发草稿、完成标准、交付、要你处理只留认得的', () => {
  assert.deepEqual(S.revisitOf({ at: 1800000000, what: 'CI\n跑完没有', extra: 1 }), { at: 1800000000, what: 'CI\n跑完没有' });
  assert.equal(S.revisitOf({ at: 0, what: 'x' }), undefined);
  const drafts = S.ownerSendOf([{ id: 'd1', to: '张三', state: 'waiting', preview: '周报', created_at: 17, link: 'http://evil' },
    { id: '', to: 'x' }, { id: 'd2', to: '李四', link: 'https://applink.example/x' }]);
  assert.deepEqual(drafts.map((d) => [d.id, d.state, d.link ?? '']), [['d1', 'waiting', ''], ['d2', 'waiting', 'https://applink.example/x']]);
  assert.equal(S.ownerSendOf(Array.from({ length: 8 }, (_, i) => ({ id: `d${i}` }))).length, 5);
  assert.deepEqual(S.criteriaOf([{ item: '测试过', state: '满足', evidence: '165 条' }, { item: '' }, { item: '文档', state: '' }]),
    [{ item: '测试过', state: '满足', evidence: '165 条' }, { item: '文档', state: '没查' }]);
  assert.deepEqual(S.deliveryOf({ commit: 'abc1234', deployed: '', verified: 'ok' }), { commit: 'abc1234', verified: 'ok' });
  assert.equal(S.deliveryOf({ commit: '', deployed: '' }), undefined);
  assert.deepEqual(S.asksOf({ waiting: 2, stopped: 1, stuck: 0, at: 5 }), { waiting: 2, stopped: 1, stuck: 0 });
  assert.equal(S.asksOf({ waiting: 2, stopped: 1 }), undefined);
  assert.equal(S.asksOf({ waiting: 1.5, stopped: 1, stuck: 0 }), undefined);
});

test('服务端：收尾、停止要 project_key、payload 空；不对要 topic_key、任务号和记忆编号', () => {
  assert.equal(C.projectOpShape('project_stop', {}, '', 'p1'), null);
  assert.match(C.projectOpShape('project_stop', {}, 't1', 'p1'), /project_key/u);
  assert.match(C.projectOpShape('project_finish', { text: '收' }, '', 'p1'), /空的/u);
  assert.deepEqual(C.memoryUndoShape({ job_id: 7, entry_id: 'e1' }, 't1', ''), { job_id: '7', entry_id: 'e1' });
  assert.match(C.memoryUndoShape({ job_id: 'x', entry_id: 'e1' }, 't1', '').error, /job_id/u);
  assert.match(C.memoryUndoShape({ job_id: '7', entry_id: 'a b' }, 't1', '').error, /entry_id/u);
  assert.match(C.memoryUndoShape({ job_id: '7', entry_id: 'e1' }, '', 'p1').error, /topic_key/u);
});

test('服务端：switch 认布尔 force，topic_config 透传有效的 pending_switch', () => {
  const base = { model: 'codex:gpt', effort: 'high', work_mode: '' };
  assert.doesNotThrow(() => C.checkOutbox('switch', { ...base, force: true }, { topic_key: 't1', project_key: '' }));
  assert.doesNotThrow(() => C.checkOutbox('switch', { ...base, force: false }, { topic_key: 't1', project_key: '' }));
  assert.throws(() => C.checkOutbox('switch', { ...base, force: '1' }, { topic_key: 't1', project_key: '' }), /force 要是布尔值/u);
  const cfg = S.configOf({
    model: 'codex:gpt',
    effort: 'high',
    work_mode: '',
    workspace: 'covey',
    pending_switch: { label: 'Claude · Opus', at: 1800000000 },
  });
  assert.deepEqual(cfg?.pending_switch, { label: 'Claude · Opus', at: 1800000000 });
  const cfgForce = S.configOf({
    model: 'codex:gpt',
    effort: 'high',
    work_mode: '',
    workspace: 'covey',
    pending_switch: { label: 'Claude · Opus', at: 1800000001, force: true },
  });
  assert.deepEqual(cfgForce?.pending_switch, { label: 'Claude · Opus', at: 1800000001, force: true });
  const cfgDefer = S.configOf({
    model: 'codex:gpt',
    effort: 'high',
    work_mode: '',
    workspace: 'covey',
    pending_switch: { label: 'Codex · gpt-6', at: 1800000002, force: false },
  });
  assert.deepEqual(cfgDefer?.pending_switch, { label: 'Codex · gpt-6', at: 1800000002, force: false });
  const cfgBadForce = S.configOf({
    model: 'codex:gpt',
    effort: 'high',
    work_mode: '',
    workspace: 'covey',
    pending_switch: { label: 'Codex · gpt-6', at: 1800000003, force: '1' },
  });
  assert.deepEqual(cfgBadForce?.pending_switch, { label: 'Codex · gpt-6', at: 1800000003 });
  const bad = S.configOf({ model: 'codex:gpt', effort: 'high', work_mode: '', workspace: 'covey', pending_switch: { label: '' } });
  assert.equal(bad?.pending_switch, undefined);
});

test('自动回看绑定会话：revisit_now 门控、侧栏紧凑徽标、两层进度条与服务端进度清洗', () => {
  const r = { at: NOW + 720, set_at: NOW - 1080, what: '看评测进度', round: 3, max_round: 24, minutes: 30 };
  // revisit_now 能力门控
  assert.equal(V.canTriggerRevisitNow(['say', 'revisit_now'], r), true);
  assert.equal(V.canTriggerRevisitNow(['say', 'revisit_cancel'], r), false);
  assert.equal(V.canTriggerRevisitNow(undefined, r), false);
  assert.equal(V.canTriggerRevisitNow(['revisit_now'], { ...r, running: true }), false);
  assert.equal(V.canTriggerRevisitNow(['revisit_now'], { at: NOW + 60, what: 'x' }), false);

  // 侧栏紧凑徽标（等待中 / 回看中）
  const waitBadge = V.revisitBadgeInfo(r, NOW);
  assert.equal(waitBadge.text, '⏱ 10:12');
  assert.equal(waitBadge.running, false);
  assert.match(waitBadge.title, /10:12.*还剩 12 分钟.*第 3 次\/24/u);
  assert.match(waitBadge.title, /看评测进度/u);
  const runBadge = V.revisitBadgeInfo({ ...r, running: true, progress: { done: 34, total: 77, label: '评测' } }, NOW);
  assert.equal(runBadge.text, '⏱ 回看中');
  assert.equal(runBadge.running, true);
  assert.match(runBadge.title, /评测 34\/77 \(44%\)/u);

  // 会话顶部常驻条主文案
  assert.equal(V.revisitBarHeadline(r, NOW), '下次自动回看 10:12（还剩 12 分钟） · 第 3 次');
  assert.equal(V.revisitBarHeadline({ ...r, running: true }, NOW), '正在自动回看 · 第 3 次');

  // 两层进度：有外部任务 progress 时优先展示任务进度（对象与字符串）
  const objProg = V.revisitProgressInfo({ ...r, progress: { done: 34, total: 77, label: '评测' } }, NOW);
  assert.equal(objProg.kind, 'task');
  assert.equal(Math.round((objProg.ratio ?? 0) * 100), 44);
  assert.equal(objProg.text, '评测 34/77 (44%)');
  const strProg = V.revisitProgressInfo({ ...r, progress: '34/77' }, NOW);
  assert.equal(strProg.kind, 'task');
  assert.equal(Math.round((strProg.ratio ?? 0) * 100), 44);
  assert.equal(strProg.text, '34/77 (44%)');
  const plainProg = V.revisitProgressInfo({ ...r, progress: '阶段 2 同步中' }, NOW);
  assert.equal(plainProg.kind, 'task');
  assert.equal(plainProg.ratio, null);
  assert.equal(plainProg.text, '阶段 2 同步中');

  // 无 progress 时退化为基于 set_at -> at 的时间等待进度（已过 1080s / 总 1800s = 60%）
  const timeProg = V.revisitProgressInfo(r, NOW);
  assert.equal(timeProg.kind, 'time');
  assert.equal(Math.round((timeProg.ratio ?? 0) * 100), 60);
  assert.equal(timeProg.text, '还剩 12 分钟');

  // 服务端 revisitOf 扩展字段清洗与 revisitNowShape 校验
  assert.deepEqual(
    S.revisitOf({ at: 1800000000, what: '看评测', set_at: 1799999000, round: 3, max_round: 24, minutes: 15, progress: { done: 34, total: 77, label: '评测' } }),
    { at: 1800000000, what: '看评测', set_at: 1799999000, round: 3, max_round: 24, minutes: 15, progress: { done: 34, total: 77, label: '评测' } },
  );
  assert.deepEqual(
    S.revisitOf({ at: 1800000000, what: '看评测', progress: ' 34/77 ' }),
    { at: 1800000000, what: '看评测', progress: '34/77' },
  );
  assert.deepEqual(
    S.revisitOf({ at: 1800000000, what: '看评测', round: 0, max_round: -1, minutes: -5, progress: { done: -1, total: 0 } }),
    { at: 1800000000, what: '看评测' },
  );
  assert.deepEqual(S.revisitNowShape({ set_at: 1799999000.25 }, 'topic1', ''), { set_at: 1799999000.25 });
  for (const [payload, topic, project] of [[{}, 'topic1', ''], [{ set_at: 'x' }, 'topic1', ''], [{ set_at: 5, extra: 1 }, 'topic1', ''], [{ set_at: 5 }, '', ''], [{ set_at: 5 }, 'topic1', 'p1']]) {
    assert.ok('error' in S.revisitNowShape(payload, topic, project), JSON.stringify([payload, topic, project]));
  }
});

test('回归：取消旧预约后紧接新预约时操作按钮不消失，且副节点按自身能力清单门控立即看', () => {
  // 1) 取消旧预约 (set_at=100) 后切到新预约 (set_at=200)，本地取消/触发态必须按预约标识隔离
  const oldMark = V.revisitMark('t1', 100);
  const newMark = V.revisitMark('t1', 200);
  const opsBoth = ['say', 'revisit_cancel', 'revisit_now'];
  const newRevisit = { at: NOW + 600, set_at: 200, what: '新预约' };
  const afterCancelOld = V.revisitActionState(opsBoth, newRevisit, newMark, {
    cancelPhase: 'done', cancelMark: oldMark, nowPhase: 'done', nowMark: oldMark,
  });
  assert.equal(afterCancelOld.showNow, true);
  assert.equal(afterCancelOld.showCancel, true);
  assert.equal(afterCancelOld.nowDone, false);
  const sameCancelled = V.revisitActionState(opsBoth, { at: NOW + 600, set_at: 100, what: '旧预约' }, oldMark, {
    cancelPhase: 'done', cancelMark: oldMark, nowPhase: 'idle', nowMark: '',
  });
  assert.equal(sameCancelled.showNow, false);
  assert.equal(sameCancelled.showCancel, false);

  // TopicPage 的 RevisitBanner key 需包含 set_at，且 V34Bits 不再直接用未隔离的 cancelOp.phase !== 'done'
  const topicPage = readFileSync(join(CV, 'TopicPage.tsx'), 'utf8');
  assert.match(topicPage, /key=\{`rev:\$\{key\}:\$\{t\.revisit\.set_at/u);
  const bits = readFileSync(join(CV, 'V34Bits.tsx'), 'utf8');
  const banner = bits.slice(bits.indexOf('export const RevisitBanner'));
  assert.match(banner, /revisitActionState\(/u);

  // 2) 多节点能力隔离：主节点支持 revisit_now，旧版副节点仅支持 revisit_cancel，副节点不得回退读主节点 ops
  const peerSettings = {
    'node:gpu1': { data: { ops: ['say', 'revisit_cancel'] } },
    'node:gpu2': { data: { ops: ['say', 'revisit_cancel', 'revisit_now'] } },
  };
  const gpu1Ops = V.opsForTopic(opsBoth, peerSettings, 'node:gpu1');
  assert.equal(V.canCancelRevisit(gpu1Ops, newRevisit), true);
  assert.equal(V.canTriggerRevisitNow(gpu1Ops, newRevisit), false);
  const gpu2Ops = V.opsForTopic(opsBoth, peerSettings, 'node:gpu2');
  assert.equal(V.canTriggerRevisitNow(gpu2Ops, newRevisit), true);
  const unloadedPeerOps = V.opsForTopic(opsBoth, {}, 'node:gpu1');
  assert.equal(V.canTriggerRevisitNow(unloadedPeerOps, newRevisit), false);
  assert.equal(V.canTriggerRevisitNow(V.opsForTopic(opsBoth, peerSettings, undefined), newRevisit), true);
  // V34Bits 中 RevisitBanner 与 LaterLine 均按话题所属节点取 ops，而不是直接读主节点 useOps()
  const revisitSection = bits.slice(bits.indexOf('export const LaterLine'), bits.indexOf('export const DraftLines'));
  assert.match(revisitSection, /useTopicOps\(/u);
  assert.doesNotMatch(revisitSection, /const ops = useOps\(\)/u);
});
