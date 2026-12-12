// 大厅（T624）的纯函数：几路轮次排成一条线、每句话交给了谁、@ 候选、引用怎么拼进正文、按负责人筛。跑：npm run test:room
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as R from '../client/src/cv/room.ts';
import * as C from '../client/src/cv/collab.ts';
import { splitQuestionContext } from '../client/src/cv/questionDelegate.ts';

const B = 'butler';
const L = 'lead1';
const T = 'topic12';
const snap = {
  butler_key: B,
  synced_at: null,
  projects: [
    { key: 'p1', title: '夜航改版', goal: '', status: '在做', status_reason: '', lead_topic_key: L, started_at: 100, topic_keys: [T], memory: [], library: [], updated_at: 500, counts: { topics: 1, waiting: 0, running: 0 } },
    { key: 'p2', title: '旧专项', goal: '', status: '做完', status_reason: '', lead_topic_key: 'lead2', started_at: 50, topic_keys: [], memory: [], library: [], updated_at: 400, counts: { topics: 0, waiting: 0, running: 0 } },
    { key: 'p3', title: '节点', goal: '', status: '收起', status_reason: '', lead_topic_key: 'lead3', started_at: 60, topic_keys: [], memory: [], library: [], updated_at: 70, counts: { topics: 0, waiting: 0, running: 0 } },
  ],
  topics: [
    { key: T, number: 12, title: '密度', kind: 'topic', project_key: 'p1', state: '做完', unseen: false, updated_at: 300 },
    { key: 'other', number: 13, title: '别的', kind: 'topic', project_key: null, state: '做完', unseen: false, updated_at: 300 },
  ],
  questions: [{ token: 'q1', topic_key: T, turn_key: null, questions: [{ id: 'a', question: '字号用 13 还是 14？', options: [] }], state: 'open', answer: null, asked_at: 350 }],
};
const turn = (topic_key, seq, role, at, extra = {}) => ({
  key: `${topic_key}:${seq}`, seq, role, status: 'done', body: `${topic_key}-${seq}`, job_id: null, started_at: at, ended_at: at + 5, artifacts: [], topic_key, ...extra,
});

test('成员：管家在前，活跃专项排在已收起前，做完的不在', () => {
  const m = R.members(snap);
  assert.deepEqual(m.map((x) => [x.name, x.dim]), [['管家', false], ['夜航改版 负责人', false], ['节点 负责人', true]]);
});

test('一条线：按时刻排，管家那句写交给了谁；经管家转给负责人的那句不重画；话题只留发到私聊的结论', () => {
  const turns = [
    turn(B, 1, 'owner', 200),
    turn(B, 2, 'agent', 201, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    turn(L, 1, 'owner', 202, { by: 'owner', via: 'butler' }),
    turn(L, 2, 'agent', 210),
    turn(L, 3, 'event', 211),
    turn(T, 1, 'owner', 205),
    turn(T, 2, 'agent', 206, { relayed_at: 260 }),
    turn('other', 2, 'agent', 207),
  ];
  const rows = R.buildRoom({ turns, outbox: [], snap, butler: B });
  // 专项进出按时刻插进来（旧专项 p2 在 50 建、400 做完）；负责人的回执行不画；没发到私聊的话题轮次（other）不在
  assert.deepEqual(rows.map((r) => r.key), ['pj-in-p2', 'pj-in-p3', 'pj-in-p1', `${B}:1`, `${B}:2`, `${L}:2`, `${T}:2`, 'q-q1', 'pj-out-p2']);
  const owner = rows.find((r) => r.key === `${B}:1`);
  assert.equal(owner.route, '→ 管家 → 夜航改版 负责人');
  assert.deepEqual(owner.targets, [L]);
  assert.deepEqual(rows.map((r) => r.seq), rows.map((_, i) => i + 1));
});

test('直接对负责人说的写“→ X 负责人”；引用转给话题的那句（已执行）补一行“→ T12”', () => {
  const turns = [turn(L, 1, 'owner', 300), turn(L, 2, 'agent', 310)];
  const outbox = [
    { seq: 1, op_id: 'o1', kind: 'say', topic_key: T, project_key: null, payload: { text: '> 引用 T12 密度：\n> 正文\n\n再压一档', room: true }, state: 'done', message: '', created_at: new Date(320_000).toISOString() },
    { seq: 2, op_id: 'o2', kind: 'say', topic_key: T, project_key: null, payload: { text: '还没执行', room: true }, state: 'new', message: '', created_at: new Date(321_000).toISOString() },
  ];
  const rows = R.buildRoom({ turns, outbox, snap, butler: B });
  assert.equal(rows.find((r) => r.key === `${L}:1`).route, '→ 夜航改版 负责人');
  const sent = rows.filter((r) => r.synth === 'sent');
  assert.deepEqual(sent.map((r) => [r.key, r.route, r.role]), [['ob-o1', '→ T12', 'owner']]);
});

test('按负责人筛：它说的、你对它说的（直接或经管家）、专项里话题的结论和问题', () => {
  const turns = [
    turn(B, 1, 'owner', 200), turn(B, 2, 'agent', 201, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    turn(B, 3, 'owner', 220), turn(B, 4, 'agent', 221),
    turn(L, 2, 'agent', 230), turn(T, 2, 'agent', 240, { relayed_at: 241 }), turn('other', 2, 'agent', 250, { relayed_at: 251 }),
  ];
  const all = R.buildRoom({ turns, outbox: [], snap, butler: B });
  const mine = R.onlyLead(all, L, 'p1', snap, B);
  assert.deepEqual(mine.map((r) => r.key), ['pj-in-p1', `${B}:1`, `${L}:2`, `${T}:2`, 'q-q1']);
});

test('@ 候选：光标前打的 @ 和后面的字；名字里有就列', () => {
  assert.deepEqual(R.mentionAt('帮我 @夜', 5), { query: '夜', start: 3 });
  assert.equal(R.mentionAt('邮箱a@b', 5), null);
  assert.equal(R.mentionAt('@夜航 改', 6), null);
  // 放宽：中文后紧挨着也弹（T642）
  assert.deepEqual(R.mentionAt('请@夜', 3), { query: '夜', start: 1 });
  assert.deepEqual(R.mentionMatches(R.members(snap), '夜航').map((m) => m.name), ['夜航改版 负责人']);
});

test('交给谁：@ 优先，其次引用的那条，都没有是管家；引用拼成 Markdown 引用块', () => {
  const lead = R.members(snap)[1];
  const quote = { key: 'k', topic: T, who: 'T12 密度', text: '第一行\n\n\n\n第二行' };
  assert.equal(R.targetOf(null, null, B, snap).label, '管家');
  assert.equal(R.targetOf(null, quote, B, snap).label, 'T12');
  assert.equal(R.targetOf(lead, quote, B, snap).key, L);
  assert.equal(R.withQuote(' 再压一档 ', quote), '> 引用 T12 密度：\n> 第一行\n> \n> 第二行\n\n再压一档');
  assert.equal(R.withQuote('只说话', null), '只说话');
  assert.ok(R.quoteText('字'.repeat(400)).endsWith('…'));
});

test('专项页的负责人对话（T952）：负责人自己在等你的题照话题页画，发件行并上负责人自己的；大厅没有这道题', () => {
  const q = { token: 'ql', topic_key: L, turn_key: null, questions: [{ id: 'a', question: '合进 master 吗？', options: [] }], state: 'open', answer: null };
  const mine = [{ op_id: 'a1', kind: 'answer', state: 'done' }];
  const hall = [{ op_id: 's1', kind: 'say', state: 'failed' }, { op_id: 'a1', kind: 'answer', state: 'new' }];
  const lead = R.roomQuestion(true, { question: q, outbox: mine }, hall);
  assert.equal(lead.question, q);
  assert.deepEqual(lead.ops.map((o) => [o.op_id, o.state]), [['a1', 'done'], ['s1', 'failed']]);
  assert.deepEqual(R.roomQuestion(false, { question: q, outbox: mine }, hall), { question: null, ops: hall });
  // 负责人的对话还没取到（占位）时没有题，不报错
  assert.deepEqual(R.roomQuestion(true, undefined, hall), { question: null, ops: hall });
});

test('专项页的负责人对话接上了负责人自己的题：底部完整问题卡可视时隐藏顶部重复摘要卡，滚出可视区后浮现单行跳转条（T952 / U5）', () => {
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'Conversation.tsx'), 'utf8');
  assert.doesNotMatch(src, /question: null, outbox: rq\.data\.outbox/u);
  assert.match(src, /roomQuestion\(!!room\.lead, ownData/u);
  assert.doesNotMatch(src, /<AskBand\b/u, '不再在底部问题卡上方无条件叠画整块 AskBand');
  assert.match(src, /IntersectionObserver/u, '监听底部 #a-question 在滚动区内的可视状态');
  assert.match(src, /shouldShowAskJump\(/u);
  assert.match(src, /data-testid="lead-ask-jump"/u, '离开问题卡时显示紧凑单行跳转条');
  // 负责人在等你时输入框不写“写你的回答”：不引用问题卡对它说的话是它新的一轮，题照旧等着（和飞书一样）
  assert.match(src, /waiting && !butler && !isLeadTopic\(topic\) \? '写你的回答'/u);
});

test('负责人调度（v68）：专项页的负责人对话画带 wake 的那一行，别的回执行不画；大厅里都不画', () => {
  const turns = [
    turn(L, 1, 'agent', 100),
    turn(L, 2, 'event', 110, { body: '负责人调度：核验 T9 交付', wake: { why: '收件箱有新回执', text: '核验 T9 交付' } }),
    turn(L, 3, 'event', 120, { body: 'T9 做完了' }),
  ];
  const mine = (rows) => rows.filter((r) => r.topic_key === L && !r.synth);
  const project = R.buildRoom({ turns, outbox: [], snap, butler: B, wakes: true });
  assert.deepEqual(mine(project).map((r) => r.role), ['agent', 'event']);
  assert.equal(mine(project)[1].wake.why, '收件箱有新回执');
  const hall = R.buildRoom({ turns, outbox: [], snap, butler: B });
  assert.deepEqual(mine(hall).map((r) => r.role), ['agent'], '大厅只有负责人的回答');
});

test('大厅与负责人页外部 ?seq= 按原始 orig_seq + topic_key 映射到重编显示序号，未加载时不误命中重编序号', () => {
  // 模拟服务端原始 seq 较大（管家 12/13，负责人 41/42，子话题回带 12），经 buildRoom/onlyLead 后被重编为 1..N
  const turns = [
    turn(T, 12, 'agent', 90, { relayed_at: 90 }),
    turn(B, 12, 'owner', 100),
    turn(B, 13, 'agent', 105),
    turn(L, 41, 'owner', 110),
    turn(L, 42, 'agent', 115),
  ];
  const hall = R.buildRoom({ turns, outbox: [], snap, butler: B });
  // 管家原始 seq=13 在 hall 中被重编后 seq !== 13，必须准确映射到它的重编 displaySeq
  const butler13 = hall.find((r) => !r.synth && r.topic_key === B && r.orig_seq === 13);
  assert.ok(butler13 && butler13.seq !== 13, '管家原始 seq=13 已在时间线重编');
  assert.deepEqual(R.resolveRoomSeqTarget(hall, B, 13), { displaySeq: butler13.seq, fetchSeq: 13, loaded: true });
  // 外部 ?seq=1 是管家更早未拉取的历史，尽管 hall 里已有重编后的 seq=1（其他轮次或合成项），绝不能误命中
  assert.deepEqual(R.resolveRoomSeqTarget(hall, B, 1), { displaySeq: null, fetchSeq: 1, loaded: false });
  // 负责人页 onlyLead 再重编一次后，外部 ?seq=42 仍按 orig_seq 准确映射，不被子话题或管家同序号干扰
  const leadRows = R.onlyLead(hall, L, 'p1', snap, B);
  const lead42 = leadRows.find((r) => !r.synth && r.topic_key === L && r.orig_seq === 42);
  assert.ok(lead42 && lead42.seq !== 42);
  assert.deepEqual(R.resolveRoomSeqTarget(leadRows, L, 42), { displaySeq: lead42.seq, fetchSeq: 42, loaded: true });
  assert.deepEqual(R.resolveRoomSeqTarget(leadRows, L, 12), { displaySeq: null, fetchSeq: 12, loaded: false }, '不误把子话题/管家的 orig_seq=12 当成负责人自己的');
});

test('手机窄屏下统一动作行 .act-head 与动态组 .act-cl-head 保 44px 触控高度且摘要单行截断', () => {
  const actSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'ActRow.tsx'), 'utf8');
  assert.match(actSrc, /act-st\$\{failed \? ' is-bad' : running \? ' is-run' : ''\}/u);
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'act.css'), 'utf8');
  const phone = css.slice(css.indexOf('@layer phone'));
  assert.match(phone, /\.cv\.m \.act-head,\s*\.cv\.m \.act-cl-head\s*\{[^}]*min-height:\s*var\(--hit\)/u);
  assert.match(phone, /\.cv\.m \.act-ask \.act-first\s*\{[^}]*-webkit-line-clamp:\s*2/u);
});

test('专项负责人转交管家回执：负责人对话页保留全部状态回执（结构化与旧库前缀兼容），仍过滤内部事件行；大厅不重复画', () => {
  const turns = [
    turn(L, 1, 'agent', 100, { body: '已转交管家，管家安排好后会把回执发回这里。' }),
    turn(L, 2, 'event', 110, { body: 'T9 做完了' }),
    turn(L, 3, 'event', 115, { body: '⏳ 已转交管家，排队处理中：修复手机端样式', handover: { target: 'butler', phase: 'queued' } }),
    turn(L, 4, 'event', 118, { body: '⏳ 管家正在处理（专项「夜航改版」负责人 转的事）：修复手机端样式', handover: { target: 'butler', phase: 'running' } }),
    turn(L, 5, 'event', 120, { body: '⏳ 管家正在等你确认（专项「夜航改版」负责人 转的事）：确认修复范围', handover: { target: 'butler', phase: 'waiting_user' } }),
    turn(L, 6, 'event', 130, { body: '↩ 管家回复（专项「夜航改版」负责人 转的事）：已交给手机端专项紧急处理。', handover: { target: 'butler', phase: 'done' } }),
    turn(L, 7, 'event', 135, { body: '⚠️ 管家处理未完成（专项「夜航改版」负责人 转的事）：管家那边这件事没做完', handover: { target: 'butler', phase: 'failed' } }),
    // 旧库尚未重推结构化 handover 字段的存量回执也必须展示
    turn(L, 8, 'event', 140, { body: '↩ 管家回复（专项「夜航改版」负责人 转的事）：历史回执照常可见。' }),
  ];
  const mine = (rows) => rows.filter((r) => r.topic_key === L && !r.synth);
  const project = R.buildRoom({ turns, outbox: [], snap, butler: B, wakes: true });
  const leadPage = R.onlyLead(project, L, 'p1', snap, B);
  assert.deepEqual(
    mine(leadPage).map((r) => r.orig_seq),
    [1, 3, 4, 5, 6, 7, 8],
    '负责人对话页必须保留全部转交回执，并继续过滤 T9 做完了 这类内部事件行',
  );
  const hall = R.buildRoom({ turns, outbox: [], snap, butler: B });
  assert.deepEqual(mine(hall).map((r) => r.orig_seq), [1], '大厅已有管家本体回复，不重复画负责人侧转交回执');

  // 解析器：统一提取状态标签与去掉重复前缀的正文
  const doneParsed = R.parseHandoverLine(turns[5]);
  assert.deepEqual([doneParsed.target, doneParsed.phase, doneParsed.tone, doneParsed.badge], ['butler', 'done', 'done', '管家回执']);
  assert.equal(doneParsed.body, '已交给手机端专项紧急处理。');
  const legacyParsed = R.parseHandoverLine(turns[7]);
  assert.deepEqual([legacyParsed.target, legacyParsed.phase, legacyParsed.badge], ['butler', 'done', '管家回执']);
  assert.equal(legacyParsed.body, '历史回执照常可见。');
  const waitParsed = R.parseHandoverLine(turns[4]);
  assert.deepEqual([waitParsed.phase, waitParsed.tone, waitParsed.badge], ['waiting_user', 'wait', '管家等你确认']);
  const notHanded = R.parseHandoverLine({ body: '⚠️ 这件事没能交给管家：消息没发出去。' });
  assert.deepEqual([notHanded.phase, notHanded.tone, notHanded.badge], ['failed', 'fail', '转交未成功']);
  const leadTarget = R.parseHandoverLine({ body: '↩ 专项「夜航改版」负责人已处理（T12 转的事）：已开 T40', handover: { target: 'lead', phase: 'done' } });
  assert.deepEqual([leadTarget.target, leadTarget.badge, leadTarget.body], ['lead', '负责人回执', '已开 T40']);

  // feedRows.ts + ActRow.tsx 将所有转交回执统一归入动作行渲染（普通话题与负责人对话一致）
  const feedSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'feedRows.ts'), 'utf8');
  const convSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'Conversation.tsx'), 'utf8');
  assert.match(feedSrc, /isHandoverReceipt\(rt\)/u);
  assert.match(convSrc, /<ActRow\b/u);
});

test('转交回执的去向：交给的专项链到专项页，负责人开出的话题链到话题页并带此刻的状态', () => {
  const receipt = {
    handed: [
      { key: 'lead2', kind: 'lead', number: 0, title: '旧名字', project_key: 'p2', how: 'send' },
      { key: T, kind: 'topic', number: 12, title: '旧标题', project_key: 'p2', how: 'start' },
      { key: 'gone', kind: 'topic', number: 40, title: '找不到的话题', project_key: '', how: 'send' },
      { key: 'lead9', kind: 'lead', number: 0, title: '没有专项号', project_key: '', how: 'send' },
    ],
  };
  const running = { ...snap, topics: snap.topics.map((x) => (x.key === T ? { ...x, state: '在做', tone: 'running' } : x)) };
  assert.deepEqual(R.handoverGoes(receipt, running), [
    { key: 'lead:lead2', to: '/projects/p2', tag: '专项', text: '旧专项', state: '', tone: '' },
    { key: `topic:${T}`, to: `/topics/${T}`, tag: 'T12', text: '密度', state: '在做', tone: 'run' },
    { key: 'topic:gone', to: '/topics/gone', tag: 'T40', text: '找不到的话题', state: '', tone: '' },
  ]);
  assert.deepEqual(R.handoverGoes({}, snap), [], '没有去向的回执（排队中、旧数据）不画');
  const actSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'ActRow.tsx'), 'utf8');
  assert.match(actSrc, /handoverGoes\(t, snap\)/u);
  assert.match(actSrc, /<Link key=\{g\.key\} to=\{g\.to\}/u);
});

// 回答上面那一行“回你哪句”（docs/ui.md U30）：按归属对上，不串人
import { replyExcerpt, replyRefs } from '../client/src/cv/replyRef.ts';

const said = (key, topic, at, body, extra = {}) => ({ key, seq: at, role: 'owner', status: 'done', body, job_id: null, started_at: at, ended_at: at, artifacts: [], topic_key: topic, ...extra });
const answer = (key, topic, at) => ({ key, seq: at, role: 'assistant', status: 'done', body: '好', job_id: 'j' + key, started_at: at, ended_at: at + 1, artifacts: [], topic_key: topic });

test('回你哪句：大厅按话题对，隔着别人的几条也不串人', () => {
  const groups = [
    { owner: [said('o1', B, 100, '帮我看看昨天的部署'), said('o2', L, 110, '> 引用的一段\n专项现在卡在哪')], agent: answer('a1', B, 120) },
    { owner: [], agent: answer('a2', L, 130) },
  ];
  const refs = replyRefs(groups, (t) => t.topic_key ?? '');
  assert.deepEqual(refs.get('a1'), { kind: 'reply', at: 100, text: '帮我看看昨天的部署' });
  assert.deepEqual(refs.get('a2'), { kind: 'reply', at: 110, text: '专项现在卡在哪' });
});

test('回你哪句：就在那句正下面不写，回过以后又来一轮写同步进展，没说过话的不写', () => {
  const groups = [
    { owner: [], agent: answer('a0', T, 90) },
    { owner: [said('o1', T, 100, '开工')], agent: answer('a1', T, 110) },
    { owner: [], agent: answer('a2', T, 200) },
  ];
  const refs = replyRefs(groups, () => T);
  assert.equal(refs.has('a0'), false);
  assert.equal(refs.has('a1'), false);
  assert.deepEqual(refs.get('a2'), { kind: 'sync', at: 200 });
});

test('回你哪句：负责人、管家转来的话和群里同事说的不算你说的，回的是他们那句时不写', () => {
  const groups = [
    { owner: [said('o1', L, 100, '原话'), said('o2', L, 105, '转来的', { by: 'butler' })], agent: answer('a1', L, 110) },
    { owner: [said('o3', L, 120, '同事说的', { by: 'member' })], agent: answer('a2', L, 130) },
  ];
  const refs = replyRefs(groups, () => L);
  assert.deepEqual(refs.get('a1'), { kind: 'reply', at: 100, text: '原话' });
  assert.equal(refs.has('a2'), false);
});

test('回你哪句：摘前 24 个字，去掉引用、代码、图和链接网址', () => {
  assert.equal(replyExcerpt('> 别人的话\n看 [T12](covey:abc) 的 `日志` ![图](x.png)'), '看 T12 的 日志');
  assert.equal(replyExcerpt('一二三四五六七八九十一二三四五六七八九十一二三四五六'), '一二三四五六七八九十一二三四五六七八九十一二三四…');
  assert.equal(replyExcerpt('```\ncode\n```'), '');
});

test('大厅配对：你的话只配给它自己的回答；管家没答完时插进来的负责人回答、话题结论不认领它，它也不会不见', () => {
  const turns = [
    turn(B, 1, 'owner', 200),
    turn(L, 1, 'owner', 190, { by: 'owner' }),
    turn(L, 2, 'agent', 201),
    turn(T, 3, 'agent', 202, { relayed_at: 207 }),
    turn(B, 2, 'agent', 230),
  ];
  const rows = R.buildRoom({ turns, outbox: [], snap, butler: B });
  assert.equal(rows.find((r) => r.key === `${B}:1`).answer_key, `${B}:2`);
  assert.equal(rows.find((r) => r.key === `${L}:1`).answer_key, `${L}:2`);
  const groups = C.groupTurns(rows.filter((r) => !r.synth));
  const shape = groups.map((g) => [g.owner.map((o) => o.key), g.agent?.key ?? null]);
  // 管家那句不被负责人回答和话题结论认领：先单独一组；负责人那句配负责人的回答；管家的回答到了单独一组
  assert.deepEqual(shape, [[[`${B}:1`], null], [[`${L}:1`], `${L}:2`], [[], `${T}:3`], [[], `${B}:2`]]);
  // 每句你说的话都还在
  assert.equal(groups.flatMap((g) => g.owner).length, 2);
  // 话题页（没有 answer_key）照旧和紧跟着的回答配
  const topicGroups = C.groupTurns([turn(T, 1, 'owner', 1), turn(T, 2, 'agent', 2)]);
  assert.deepEqual(topicGroups.map((g) => [g.owner.length, g.agent?.key]), [[1, `${T}:2`]]);
});

test('大厅里发给普通话题的那句（发件行）单独成组，不被话题的结论行吞掉', () => {
  const outbox = [{ op_id: 'o9', kind: 'say', topic_key: T, state: 'done', created_at: new Date(300 * 1000).toISOString(), payload: { text: '接着看密度' } }];
  const rows = R.buildRoom({ turns: [turn(T, 4, 'agent', 310, { relayed_at: 320 })], outbox, snap, butler: B });
  const sent = rows.find((r) => r.synth === 'sent');
  assert.equal(sent.answer_key, '');
  const groups = C.groupTurns(rows.filter((r) => r.synth !== 'project' && r.synth !== 'question'));
  assert.deepEqual(groups.map((g) => [g.owner.map((o) => o.key), g.agent?.key ?? null]), [[['ob-o9'], null], [[], `${T}:4`]]);
});

test('管家同时做几件事：其余几路的行和管家自己的同号也各配各的回答，链接里的 seq 只认管家自己那条', () => {
  const turns = [
    turn(B, 1, 'owner', 100),
    { ...turn(B, 1, 'owner', 110), key: `${B}:t1-1`, track: 1, track_seq: 1 },
    { ...turn(B, 1, 'agent', 120), key: `${B}:t1-2`, track: 1, track_seq: 2 },
    turn(B, 2, 'agent', 130),
  ];
  const rows = R.buildRoom({ turns, outbox: [], snap, butler: B });
  assert.equal(rows.find((r) => r.key === `${B}:1`).answer_key, `${B}:2`);
  assert.equal(rows.find((r) => r.key === `${B}:t1-1`).answer_key, `${B}:t1-2`);
  const groups = C.groupTurns(rows.filter((r) => !r.synth));
  assert.deepEqual(groups.map((g) => [g.owner.map((o) => o.key), g.agent?.key ?? null]),
    [[[`${B}:1`], null], [[`${B}:t1-1`], `${B}:t1-2`], [[], `${B}:2`]]);
  // 说话人都是管家
  assert.ok(rows.filter((r) => !r.synth).every((r) => R.speaker(r, snap, B).kind === 'butler'));
  // ?seq=1 指管家自己的第 1 条，不是第 1 路那条
  const hit = R.resolveRoomSeqTarget(rows, B, 1);
  assert.equal(rows.find((r) => r.seq === hit.displaySeq).key, `${B}:1`);
});

test('管家转给负责人的原话不画两遍（via=butler 或 source=relay），用户分两次发的相同短句两边都保留', () => {
  const turns = [
    turn(B, 1, 'owner', 100, { body: '答了 1 题：立即下线' }),
    turn(B, 2, 'agent', 101, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    // 旧库里尚未重推 via、但已带 source=relay 的负责人侧转交行，也必须滤掉
    turn(L, 1, 'owner', 102, { body: '答了 1 题：立即下线', by: 'owner', source: 'relay' }),
    turn(L, 2, 'agent', 110),
    // 用户分两次发相同短句“好的”：先对管家说一次，隔几分钟又直接对负责人说一次，以及对负责人再说一次，全部保留
    turn(B, 3, 'owner', 200, { body: '好的', by: 'owner' }),
    turn(B, 4, 'agent', 201),
    turn(L, 3, 'owner', 260, { body: '好的', by: 'owner' }),
    turn(L, 4, 'agent', 265),
    turn(L, 5, 'owner', 320, { body: '好的', by: 'owner' }),
    turn(L, 6, 'agent', 325),
  ];
  const hall = R.buildRoom({ turns, outbox: [], snap, butler: B });
  const hallOwners = hall.filter((r) => r.role === 'owner' && !r.synth);
  assert.deepEqual(
    hallOwners.map((r) => [r.key, r.body]),
    [[`${B}:1`, '答了 1 题：立即下线'], [`${B}:3`, '好的'], [`${L}:3`, '好的'], [`${L}:5`, '好的']],
  );
  const leadPage = R.onlyLead(hall, L, 'p1', snap, B).filter((r) => r.role === 'owner' && !r.synth);
  assert.deepEqual(
    leadPage.map((r) => [r.key, r.body]),
    [[`${B}:1`, '答了 1 题：立即下线'], [`${L}:3`, '好的'], [`${L}:5`, '好的']],
  );
});

test('负责人侧 via=butler/source=relay 仅在同视图确有管家配对原话时隐藏：100 轮老化、opened 清理、失败缺 handed 与分页跨页均保底不丢原话', () => {
  // 1. 管家滚出 100 轮：视图里只有今天的新一轮指向 L，十天前的历史 via=butler 原话必须保底保留
  const agedTurns = [
    turn(L, 1, 'owner', 1000, { body: '十天前经管家转来的原话', by: 'owner', via: 'butler' }),
    turn(L, 2, 'agent', 1010, { body: '十天前负责人回复' }),
    turn(B, 99, 'owner', 900_000, { body: '今天的新任务' }),
    turn(B, 100, 'agent', 900_005, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    turn(L, 3, 'owner', 900_006, { body: '今天的新任务', by: 'owner', via: 'butler' }),
    turn(L, 4, 'agent', 900_020, { body: '今天负责人回复' }),
  ];
  const agedHall = R.buildRoom({ turns: agedTurns, outbox: [], snap, butler: B });
  const agedLead = R.onlyLead(agedHall, L, 'p1', snap, B);
  const agedOwners = agedLead.filter((r) => r.role === 'owner' && !r.synth);
  assert.deepEqual(
    agedOwners.map((r) => [r.key, r.body, r.route]),
    [
      [`${L}:1`, '十天前经管家转来的原话', '→ 管家 → 夜航改版 负责人'],
      [`${B}:99`, '今天的新任务', '→ 管家 → 夜航改版 负责人'],
    ],
    '十天前管家侧已滚出时保底展示负责人侧原话，今天同视图已配对时不重复画',
  );

  // 2. opened 7 天老化清理或管家失败/取消老数据无 handed：管家侧 targets 为空，负责人侧原话必须保留
  const noHandedTurns = [
    turn(B, 1, 'owner', 200, { body: '转交后管家中断' }),
    turn(B, 2, 'agent', 205, { status: 'failed' }),
    turn(L, 1, 'owner', 206, { body: '转交后管家中断', by: 'owner', source: 'relay' }),
    turn(L, 2, 'agent', 220, { body: '负责人照常做完了' }),
  ];
  const noHandedLead = R.onlyLead(R.buildRoom({ turns: noHandedTurns, outbox: [], snap, butler: B }), L, 'p1', snap, B);
  assert.deepEqual(
    noHandedLead.filter((r) => r.role === 'owner' && !r.synth).map((r) => r.key),
    [`${L}:1`],
    '管家侧缺 handed 时，负责人页仍保留该轮原话',
  );

  // 3. 分页跨页：管家在 t=100 转发但落入更早页，首页仅有负责人排队至 t=400 执行的原话与更晚一轮 t=500
  const page1Turns = [
    turn(L, 1, 'owner', 400, { body: '排队很久的跨页原话', by: 'owner', via: 'butler' }),
    turn(L, 2, 'agent', 420, { body: '跨页原话的回复' }),
    turn(B, 3, 'owner', 500, { body: '本页新一轮' }),
    turn(B, 4, 'agent', 505, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    turn(L, 3, 'owner', 506, { body: '本页新一轮', by: 'owner', via: 'butler' }),
    turn(L, 4, 'agent', 520, { body: '本页回复' }),
  ];
  const page1Owners = R.buildRoom({ turns: page1Turns, outbox: [], snap, butler: B }).filter((r) => r.role === 'owner' && !r.synth);
  assert.deepEqual(
    page1Owners.map((r) => r.key),
    [`${L}:1`, `${B}:3`],
    '首页未拉到 t=100 管家原话时，t=400 负责人侧原话不能被 t=500 新一轮误删',
  );
  // 翻早页合入 t=100 管家原话与回答后，自动恢复去重只保留管家侧一份
  const mergedTurns = [
    turn(B, 1, 'owner', 100, { body: '排队很久的跨页原话' }),
    turn(B, 2, 'agent', 105, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }),
    ...page1Turns,
  ];
  const mergedOwners = R.buildRoom({ turns: mergedTurns, outbox: [], snap, butler: B }).filter((r) => r.role === 'owner' && !r.synth);
  assert.deepEqual(
    mergedOwners.map((r) => r.key),
    [`${B}:1`, `${B}:3`],
    '合入更早页后管家原话与负责人原话重新配对并去重',
  );

  // 4. 无变体符 ⚠ （U+26A0 不带 U+FE0F）的旧回执行解析阶段也必须判为 failed
  const plainWarn = R.parseHandoverLine({ body: '⚠ 管家处理未完成：超时了' });
  assert.equal(plainWarn.phase, 'failed');
  assert.equal(plainWarn.tone, 'fail');
});

test('并行两路转交同一负责人时已用槽兜底须核对原文，不误藏另一路原话；同轮同原文连续转发两次仍正常去重', () => {
  const toL = [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }];
  // 主轨 X：1000 说“查一下导出字段”，1001 转给 L，X 跑到 1600 才结束
  // 1 号槽 Y：1300 说“顺便把排序也改了”，1306 也转给 L，但 Y 仍在跑、尚未写出管家回答行（专项页不含 Y 的管家行）
  const butlerX = [
    turn(B, 1, 'owner', 1000, { ended_at: 1000, body: '查一下导出字段' }),
    turn(B, 2, 'agent', 1000.5, { ended_at: 1600, body: '已转给负责人', handed: toL }),
  ];
  const leadRows = [
    turn(L, 1, 'owner', 1001, { ended_at: 1001, body: '查一下导出字段', by: 'owner', via: 'butler' }),
    // 同轮 X 再次转发同原文副本（或包含原文）：仍由已用槽 X 覆盖去重
    turn(L, 2, 'owner', 1005, { ended_at: 1005, body: '查一下导出字段（补充上下文）', by: 'owner', via: 'butler' }),
    // 另一路 Y 转来的不同原话，时刻虽落在 X 的 [1000, 1600] 执行区间内，但原文不同且无未用槽，绝不能误藏
    turn(L, 3, 'owner', 1306, { ended_at: 1306, body: '顺便把排序也改了', by: 'owner', via: 'butler' }),
    turn(L, 4, 'agent', 1306.5, { ended_at: 1700, body: '两件都在做' }),
  ];
  const page = R.onlyLead(R.buildRoom({ turns: [...butlerX, ...leadRows], outbox: [], snap, butler: B, wakes: true }), L, 'p1', snap, B);
  const owners = page.filter((r) => r.role === 'owner' && !r.synth).map((r) => [r.key, r.body]);
  assert.deepEqual(
    owners,
    [
      [`${B}:1`, '查一下导出字段'],
      [`${L}:3`, '顺便把排序也改了'],
    ],
    '同轮同原文重复副本正常去重，并行另一路 Y 的不同原话必须在专项页保留',
  );
});

test('仍有更早历史（hasOlder=true）时不提前插入早于已加载最早轮次的 pj-in-*/pj-out-*，但已加载区间内新建的专项照常显示', () => {
  const turns = [
    turn(L, 10, 'owner', 350, { by: 'owner' }),
    turn(L, 11, 'agent', 420),
  ];
  const withOlder = R.buildRoom({ turns, outbox: [], snap, butler: B, wakes: true, hasOlder: true });
  assert.equal(withOlder.some((r) => r.key.startsWith('pj-in-')), false, '早于已加载最早轮次（350）的旧专项建好了不提前插入');
  // p2.updated_at=400 >= earliestAt(350) 保留，若再把轮次整体推晚到 450 则 pj-out-p2 也隐藏
  assert.equal(withOlder.some((r) => r.key === 'pj-out-p2'), true);

  // 已加载区间为 350–420，新建专项 p4 开始于 400（>= earliestAt）：即使 hasOlder=true 也必须正常显示“专项建好了”
  const snapWithNew = {
    ...snap,
    projects: [
      ...snap.projects,
      { key: 'p4', title: '今日新建专项', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead4', started_at: 400, topic_keys: [], memory: [], library: [], updated_at: 410, counts: { topics: 0, waiting: 0, running: 0 } },
    ],
  };
  const withNewAndOlder = R.buildRoom({ turns, outbox: [], snap: snapWithNew, butler: B, wakes: true, hasOlder: true });
  assert.equal(withNewAndOlder.some((r) => r.key === 'pj-in-p4'), true, '开始时间不早于最早一条的专项必须正常显示建好了');
  assert.equal(withNewAndOlder.some((r) => r.key === 'pj-in-p1'), false, '开始时间早于最早一条的旧专项仍隐藏');

  const laterTurns = [
    turn(L, 20, 'owner', 450, { by: 'owner' }),
    turn(L, 21, 'agent', 480),
  ];
  const withOlderLater = R.buildRoom({ turns: laterTurns, outbox: [], snap: snapWithNew, butler: B, wakes: true, hasOlder: true });
  assert.equal(withOlderLater.some((r) => r.key.startsWith('pj-in-')), false);
  assert.equal(withOlderLater.some((r) => r.key === 'pj-out-p2'), false, '早于已加载最早轮次的离开事件不得提前插入');

  const emptyWithOlder = R.buildRoom({ turns: [], outbox: [], snap: snapWithNew, butler: B, wakes: true, hasOlder: true });
  assert.equal(emptyWithOlder.some((r) => r.synth === 'project'), false);

  const reachedStart = R.buildRoom({ turns: laterTurns, outbox: [], snap: snapWithNew, butler: B, wakes: true, hasOlder: false });
  assert.equal(reachedStart.some((r) => r.key === 'pj-in-p1'), true, '加载到最早一页后自然展示专项建好了');
  assert.equal(reachedStart.some((r) => r.key === 'pj-in-p4'), true);
  assert.equal(reachedStart.some((r) => r.key === 'pj-out-p2'), true);
});

test('大厅与专项首屏含早开工 running/waiting 轮次时，hasOlder=true 优先按服务端 floor（无 floor 时跳过保底轮次）算 earliestAt，不提前合成专项建好了/离开', () => {
  const snapRich = {
    ...snap,
    projects: [
      { key: 'p1', title: '夜航改版', goal: '', status: '在做', status_reason: '', lead_topic_key: L, started_at: 100, topic_keys: [T], memory: [], library: [], updated_at: 500, counts: { topics: 1, waiting: 0, running: 0 } },
      { key: 'p2', title: '旧专项', goal: '', status: '做完', status_reason: '', lead_topic_key: 'lead2', started_at: 50, topic_keys: [], memory: [], library: [], updated_at: 300, counts: { topics: 0, waiting: 0, running: 0 } },
      { key: 'p3', title: '节点', goal: '', status: '收起', status_reason: '', lead_topic_key: 'lead3', started_at: 60, topic_keys: [], memory: [], library: [], updated_at: 70, counts: { topics: 0, waiting: 0, running: 0 } },
      { key: 'p4', title: '今日新建专项', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead4', started_at: 420, topic_keys: [], memory: [], library: [], updated_at: 460, counts: { topics: 0, waiting: 0, running: 0 } },
      { key: 'p5', title: '刚做完专项', goal: '', status: '做完', status_reason: '', lead_topic_key: 'lead5', started_at: 120, topic_keys: [], memory: [], library: [], updated_at: 440, counts: { topics: 0, waiting: 0, running: 0 } },
    ],
  };
  const regularTurns = [
    turn(B, 20, 'owner', 400),
    turn(B, 21, 'agent', 430),
  ];
  const earlyRunning = turn(L, 3, 'agent', 80, { status: 'running', ended_at: 0 });
  const earlyWaiting = turn('lead3', 4, 'agent', 90, { status: 'waiting', ended_at: 95 });
  const turns = [...regularTurns, earlyRunning, earlyWaiting];

  // 1. 新服务端带常规分页下界 floor=400：早开工 running/waiting 轮次仍在时间线上，但绝不拉早 earliestAt
  const withFloor = R.buildRoom({ turns, outbox: [], snap: snapRich, butler: B, hasOlder: true, floor: 400 });
  assert.equal(withFloor.some((r) => r.key === earlyRunning.key), true, '早开工 running 轮次照常保留');
  assert.equal(withFloor.some((r) => r.key === earlyWaiting.key), true, '早开工 waiting 轮次照常保留');
  assert.equal(withFloor.some((r) => r.key === 'pj-in-p1'), false, '早开工轮次不得拉早 earliestAt 提前合成旧专项建好了');
  assert.equal(withFloor.some((r) => r.key === 'pj-out-p2'), false, '早于常规下界的离开事件不得提前合成');
  assert.equal(withFloor.some((r) => r.key === 'pj-in-p5'), false, '早于常规下界的建好了不得提前合成');
  assert.equal(withFloor.some((r) => r.key === 'pj-in-p4'), true, '常规分页窗口内新建的专项照常合成建好了');
  assert.equal(withFloor.some((r) => r.key === 'pj-out-p5'), true, '常规分页窗口内完成的专项照常合成离开');

  // 专项负责人页同理：早开工 running 轮次不导致提前合成 pj-in-p1
  const leadWithFloor = R.onlyLead(
    R.buildRoom({ turns: [turn(L, 10, 'owner', 400, { by: 'owner' }), turn(L, 11, 'agent', 430), earlyRunning], outbox: [], snap: snapRich, butler: B, wakes: true, hasOlder: true, floor: 400 }),
    L,
    'p1',
    snapRich,
    B,
  );
  assert.equal(leadWithFloor.some((r) => r.key === 'pj-in-p1'), false, '专项负责人页有 floor 时不提前合成专项建好了');

  // 2. 服务端 floor 优先于本地兜底：常规页边本身是在跑轮（floor=380）或增量重推带回更早终态旧轮（t=40）均严格按 floor 判界
  const snapWithEdge = {
    ...snapRich,
    projects: [
      ...snapRich.projects,
      { key: 'p6', title: '页边新建专项', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead6', started_at: 390, topic_keys: [], memory: [], library: [], updated_at: 395, counts: { topics: 0, waiting: 0, running: 0 } },
    ],
  };
  const edgeLive = turn(L, 9, 'agent', 380, { status: 'running', ended_at: 0 });
  const withEdgeFloor = R.buildRoom({ turns: [...regularTurns, edgeLive], outbox: [], snap: snapWithEdge, butler: B, hasOlder: true, floor: 380 });
  assert.equal(withEdgeFloor.some((r) => r.key === 'pj-in-p6'), true, '服务端 floor 指向页边在跑轮时，区间内新建专项照常合成');
  const withBackfilledOld = R.buildRoom({ turns: [...regularTurns, turn(B, 1, 'agent', 40, { ended_at: 45 })], outbox: [], snap: snapRich, butler: B, hasOlder: true, floor: 400 });
  assert.equal(withBackfilledOld.some((r) => r.key === 'pj-in-p1'), false, '有服务端 floor 时，增量重推的更早终态轮次也不提前拉早 earliestAt');

  // 3. 旧服务端响应未带 floor：排除首屏保底并入的 running/waiting 轮次再算 earliestAt
  const legacyBoth = R.buildRoom({ turns, outbox: [], snap: snapRich, butler: B, hasOlder: true });
  assert.equal(legacyBoth.some((r) => r.key === 'pj-in-p1'), false, '无 floor 时跳过早开工 running/waiting，不提前合成建好了');
  assert.equal(legacyBoth.some((r) => r.key === 'pj-out-p2'), false, '无 floor 时跳过早开工 running/waiting，不提前合成离开');
  assert.equal(legacyBoth.some((r) => r.key === 'pj-in-p4'), true, '无 floor 时常规窗口内新建专项仍照常合成');
  assert.equal(legacyBoth.some((r) => r.key === 'pj-out-p5'), true, '无 floor 时常规窗口内完成专项仍照常合成');

  const legacyWaitingOnly = R.buildRoom({ turns: [...regularTurns, earlyWaiting], outbox: [], snap: snapRich, butler: B, hasOlder: true });
  assert.equal(legacyWaitingOnly.some((r) => r.key === 'pj-in-p1'), false, '无 floor 仅含早开工 waiting 轮次时同样不拉早 earliestAt');
  assert.equal(legacyWaitingOnly.some((r) => r.key === 'pj-out-p2'), false);
  assert.equal(legacyWaitingOnly.some((r) => r.key === 'pj-in-p4'), true);

  // 整页仅剩保底 running/waiting 且无 floor 时，hasOlder=true 下不提前合成任何专项进出行
  const onlyPinned = R.buildRoom({ turns: [earlyRunning, earlyWaiting], outbox: [], snap: snapRich, butler: B, hasOlder: true });
  assert.equal(onlyPinned.some((r) => r.synth === 'project'), false, '无常规轮次且无 floor 时不提前合成专项进出');

  // 4. Conversation.tsx 必须把响应的 floor 传给 buildRoom
  const convSrc = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'Conversation.tsx'), 'utf8');
  assert.match(convSrc, /buildRoom\(\{[\s\S]*?hasOlder:\s*hasOlder\(rq\.data\),[\s\S]*?floor:\s*roomFloorOf\(rq\.data\)/u, 'Conversation.tsx 应向 buildRoom 传入服务端 floor');
});

test('问题横条发问身份识别与来源直达：负责人不再退回通用「话题」，无 T 号话题不丢标题', () => {
  const leadSnap = {
    ...snap,
    topics: [
      ...snap.topics,
      { key: L, number: 0, title: '负责人', kind: 'lead', project_key: 'p1', state: '等你', unseen: false, updated_at: 400 },
      { key: 'lead-orphan', number: 0, title: '独立负责人', kind: 'lead', project_key: null, state: '等你', unseen: false, updated_at: 400 },
      { key: 't-nonum', number: 0, title: '排查挂载锁竞争', kind: 'topic', project_key: 'p1', state: '等你', unseen: false, updated_at: 400 },
    ],
  };
  assert.deepEqual(R.speaker({ topic_key: L }, leadSnap, B), { name: '夜航改版 负责人', kind: 'lead' });
  assert.deepEqual(R.speaker({ topic_key: 'lead-orphan' }, leadSnap, B), { name: '独立负责人', kind: 'lead' });
  assert.deepEqual(R.speaker({ topic_key: B }, leadSnap, B), { name: '管家', kind: 'butler' });
  assert.deepEqual(R.speaker({ topic_key: 't-nonum' }, leadSnap, B), { name: '排查挂载锁竞争', kind: 'topic', number: null, title: '排查挂载锁竞争' });

  const cvDir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
  const actSrc = readFileSync(join(cvDir, 'ActRow.tsx'), 'utf8');
  assert.match(actSrc, /const sp: Speaker = speaker\(t, snap, butlerKey\);/u, '问题横条统一走 speaker() 识别真实身份');
  assert.match(actSrc, /t\.key\.startsWith\('q-'\)[\s\S]*?`q-\$\{x\.token\}` === t\.key/u, '同话题多道待答题时按当前横条 token 精确匹配来源，不误命中另一道题');
  assert.match(actSrc, /sourceKey && sourceTopic \?/u, '来源话题不在当前快照里时不渲染死链');
  assert.match(actSrc, /data-testid="act-question-source"/u, '问题横条带来源子话题说明直达入口');
  assert.match(actSrc, /\/projects\/\$\{encodeURIComponent\(proj\.key\)\}\/chat/u, '非本房负责人问题横条直达专项负责人对话');

  // 快照里没有话题记录且 asked_at 为空的负责人问题不合成 room_at=0 排到时间线最顶
  const orphanLeadSnap = {
    ...snap,
    questions: [
      { token: 'q-zero', topic_key: L, turn_key: null, state: 'open', answer: null, asked_at: null, questions: [{ id: 'a', question: '缺时间？', options: [] }] },
    ],
  };
  const orphanRows = R.buildRoom({ turns: [turn(B, 1, 'owner', 200)], outbox: [], snap: orphanLeadSnap, butler: B });
  assert.equal(orphanRows.some((r) => r.key === 'q-q-zero'), false, '无 topic 记录且无 asked_at 的问题不合成 0 时刻横条');
});

test('问题卡满宽对齐、完整背景折展、SlideSwap 不裁切与收起态展开后滚位守卫', () => {
  // 220 字常规背景直接完整输出，不带省略号
  const normal = '实测四档总耗时 6.5 小时。'.repeat(16);
  const normalRes = splitQuestionContext(normal);
  assert.equal(normalRes.long, false);
  assert.equal(normalRes.text, normal);
  assert.equal(normalRes.preview.endsWith('…'), false);

  // 420 字超长背景先露 280 字预览，展开后返回完整原文且无残留省略号
  const longCtx = '甲'.repeat(420);
  const longRes = splitQuestionContext(longCtx);
  assert.equal(longRes.long, true);
  assert.equal(Array.from(longRes.preview).length, 281);
  assert.ok(longRes.preview.endsWith('…'));
  assert.equal(longRes.text, longCtx);

  const clientSrc = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
  const chatCss = readFileSync(join(clientSrc, 'cv', 'chat-v4.css'), 'utf8');
  const qcBlock = chatCss.slice(chatCss.indexOf('.cv .qc {'), chatCss.indexOf('.cv .qc.qc-muted'));
  assert.doesNotMatch(qcBlock, /max-width:\s*600px/u, '问题卡取消 600px 窄宽上限，与对话栏等宽');
  assert.match(qcBlock, /width:\s*100%/u);

  const motionSrc = readFileSync(join(clientSrc, 'components', 'ui', 'motion.tsx'), 'utf8');
  assert.match(motionSrc, /data-animating=\{animating \? '1' : undefined\}/u, 'SlideSwap 仅切题过渡期间锁定高度');
  const uiCss = readFileSync(join(clientSrc, 'components', 'ui', 'ui.css'), 'utf8');
  assert.match(uiCss, /\.ui-slide\s*\{[^}]*overflow:\s*visible;/u, 'SlideSwap 静止态放开 overflow 避免裁切');
  assert.match(uiCss, /\.ui-slide\[data-animating="1"\]\s*\{[^}]*overflow:\s*hidden;/u);

  // 收起态点「去回答 ›」必须等 QuestionPanel 展开完成布局提交后再滚位；来源话题不在快照时不出死链
  const qSrc = readFileSync(join(clientSrc, 'cv', 'Question.tsx'), 'utf8');
  assert.match(qSrc, /useLayoutEffect\(\(\) => \{[\s\S]*?pendingScrollRef\.current === 0 \|\| folded \|\| optimisticFold[\s\S]*?onExpandedRef\.current\?\.\(\)/u, 'QuestionPanel 在展开态提交后的 useLayoutEffect 里触发滚位');
  assert.match(qSrc, /sourceTopic\.canOpen \? \(/u, '来源话题不在当前快照时不渲染打开话题死链');
  const convSrc = readFileSync(join(clientSrc, 'cv', 'Conversation.tsx'), 'utf8');
  assert.match(convSrc, /onExpanded=\{stableScrollToQuestion\}/u, 'Conversation 通过 onExpanded 在展开布局完成后再滚动');
  assert.doesNotMatch(convSrc, /requestAnimationFrame\(\(\) => \{\s*scrollPaneToQuestion/u, '不得在展开前用 rAF 抢先按收起高度滚动');
  assert.doesNotMatch(convSrc, /requestAnimationFrame\(\(\) => toQuestion/u, '顶部等你条也不得在展开前抢先滚动');
});
