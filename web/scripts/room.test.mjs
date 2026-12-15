// 大厅（T624）的纯函数：几路轮次排成一条线、每句话交给了谁、@ 候选、引用怎么拼进正文、按负责人筛。跑：npm run test:room
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as R from '../client/src/cv/room.ts';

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

test('成员：管家在前，没结束的专项各一位负责人，收起的灰着，做完的不在', () => {
  const m = R.members(snap);
  assert.deepEqual(m.map((x) => [x.name, x.dim]), [['管家', false], ['幕僚长', false], ['节点 负责人', true], ['夜航改版 负责人', false]]);
  assert.match(m[1].stewardHint, /再 @ 至少 1 个/u);
});

test('活跃幕僚长替代交办入口，旧名单、已收尾和过期的不会混入普通负责人', () => {
  const active = { ...snap.projects[0], key: 's1', lead_topic_key: 'ls', title: '交付', is_steward: true, coordinating_count: 3 };
  const data = { ...snap, projects: [...snap.projects, active, { ...active, key: 's2', lead_topic_key: 'ls2', status: '等你' }] };
  const list = R.members(data);
  assert.deepEqual(list.map((m) => m.key), [B, 'ls', 'ls2', 'lead3', L]);
  assert.deepEqual([list[1].name, list[1].stewardHint], ['交付 幕僚长', '跟进 3 个专项']);
  assert.equal(R.speaker({ topic_key: 'ls' }, data, B).name, list[1].name);
  for (const change of [{ expired: true }, { coordinating_count: 0 }, { status: '停住' }, { status: '做完' }, { status: '收起' }]) {
    const people = R.members({ ...snap, projects: [{ ...active, ...change }] });
    assert.deepEqual(people.map((m) => m.key), [B, R.STEWARD_ENTRY]);
  }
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
});

test('引用的那段太长截断', () => {
  assert.ok(R.quoteText('字'.repeat(400)).endsWith('…'));
});

test('没变的行保持原对象：重排出来内容一样的换回上一次的，整条没变还是上一次的数组；变了的那一行才是新的', () => {
  const turns = [turn(B, 1, 'owner', 200), turn(B, 2, 'agent', 201, { handed: [{ key: L, kind: 'lead', number: 0, title: '夜航改版', project_key: 'p1', how: 'send' }] }), turn(L, 2, 'agent', 210)];
  const a = R.buildRoom({ turns, outbox: [], snap, butler: B });
  // 快照刷新了一次（话题的更新时间变了），轮次没变：每一行都是原来的对象，数组也是原来的
  const snap2 = { ...snap, topics: snap.topics.map((t) => ({ ...t, updated_at: t.updated_at + 1 })) };
  const b = R.keepRows(a, R.buildRoom({ turns, outbox: [], snap: snap2, butler: B }));
  assert.equal(b, a);
  // 管家那条回答长了：只有它是新对象；它前面你说的那句（去向没变）和别的行还是原来的
  const turns3 = turns.map((t) => (t.key === `${B}:2` ? { ...t, body: '改过了' } : t));
  const c = R.keepRows(a, R.buildRoom({ turns: turns3, outbox: [], snap, butler: B }));
  assert.notEqual(c, a);
  const at = (rows, key) => rows.find((r) => r.key === key);
  assert.notEqual(at(c, `${B}:2`), at(a, `${B}:2`));
  assert.equal(at(c, `${B}:2`).body, '改过了');
  assert.equal(at(c, `${B}:1`), at(a, `${B}:1`));
  assert.equal(at(c, `${L}:2`), at(a, `${L}:2`));
  // 多了一行：前面的行不动，后面被挤着重新编号的是新对象
  const d = R.keepRows(a, R.buildRoom({ turns: [...turns, turn(L, 3, 'agent', 211)], outbox: [], snap, butler: B }));
  assert.equal(d.length, a.length + 1);
  assert.equal(at(d, `${B}:1`), at(a, `${B}:1`));
  assert.equal(R.keepRows([], a), a);
});

test('名字的指纹：状态、更新时间变了不算；改名、换头像、加话题才变', () => {
  const base = R.namesSig(snap);
  assert.equal(R.namesSig(undefined), '');
  assert.equal(R.namesSig({ ...snap, topics: snap.topics.map((t) => ({ ...t, state: '在做', updated_at: 999 })) }), base);
  assert.equal(R.namesSig({ ...snap, projects: snap.projects.map((p) => ({ ...p, status: '停住', updated_at: 999 })) }), base);
  assert.notEqual(R.namesSig({ ...snap, topics: snap.topics.map((t) => (t.key === T ? { ...t, title: '密度（改）' } : t)) }), base);
  assert.notEqual(R.namesSig({ ...snap, projects: snap.projects.map((p) => (p.key === 'p1' ? { ...p, avatar: 'G-2' } : p)) }), base);
  assert.notEqual(R.namesSig({ ...snap, topics: [...snap.topics, { key: 'new', number: 14, title: '新的', kind: 'topic', project_key: null, state: '在做', unseen: false, updated_at: 1 }] }), base);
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

test('专项页的负责人对话接上了负责人自己的题：顶上“等你 · 要你定”、底下问题面板；不再一律 question: null（T952）', () => {
  const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'Conversation.tsx'), 'utf8');
  assert.doesNotMatch(src, /question: null, outbox: rq\.data\.outbox/u);
  assert.match(src, /roomQuestion\(!!room\.lead, tq\.data/u);
  assert.match(src, /room\?\.lead && asking \? <AskBand q=\{asking\} \/>/u);
  // 负责人在等你时输入框不写“写你的回答或补充”：不引用问题卡对它说的话是它新的一轮，题照旧等着（和飞书一样）
  assert.match(src, /waiting && !butler && topic\?\.kind !== 'lead' \? '写你的回答或补充'/u);
});

test('负责人/专项已结束或已有更新终态轮次时，过滤空占位僵尸 running 气泡并结算带正文旧 running 行，不误伤新启动的真实 running（T228）', () => {
  const doneSnap = {
    ...snap,
    projects: snap.projects.map((p) => (p.key === 'p1' ? { ...p, status: '做完', updated_at: 300 } : p)),
    topics: snap.topics.map((t) => (t.key === L ? { ...t, state: '做完', tone: 'done', updated_at: 300 } : t)),
  };
  const turns = [
    turn(L, 161, 'agent', 200, { status: 'failed', body: '模型列表里已经没有 gemini-4-carbon' }),
    // 复现 14:16 空占位僵尸气泡（无正文、无步骤）
    turn(L, 163, 'agent', 210, { status: 'running', ended_at: 0, body: '' }),
    // 复现 14:20 #4427 正常完成
    turn(L, 162, 'agent', 300, { status: 'done', body: '已核验并调用 project_finish' }),
  ];
  const rows = R.onlyLead(R.buildRoom({ turns, outbox: [], snap: doneSnap, butler: B }), L, 'p1', doneSnap, B);
  assert.equal(rows.some((r) => r.key === `${L}:163`), false, '已结束专项下的空占位僵尸 running 气泡必须隐藏');
  assert.equal(rows.some((r) => r.status === 'running'), false, '不应残留任何 running 状态');
  assert.equal(rows.some((r) => r.key === `${L}:162` && r.status === 'done'), true);

  // 带正文的历史截断 running 行（如满页截断保留）：保留正文但结算为 done，不再标在做
  const withBody = [
    turn(L, 1, 'agent', 100, { status: 'running', ended_at: 0, body: 'earlier reply' }),
    turn(L, 61, 'agent', 300, { status: 'done', body: 'later' }),
  ];
  const settledRows = R.onlyLead(R.buildRoom({ turns: withBody, outbox: [], snap: doneSnap, butler: B }), L, 'p1', doneSnap, B);
  const first = settledRows.find((r) => r.key === `${L}:1`);
  assert.ok(first, '带正文的历史记录不得消失');
  assert.equal(first.status, 'done');

  // 对照：新启动的真实 running 气泡（started_at=350 > snap.updated_at=300 且晚于已有终态轮次），即使快照晚半拍未更新也必须保留
  const liveSnap = {
    ...snap,
    topics: snap.topics.map((t) => (t.key === L ? { ...t, state: '做完', tone: 'done', updated_at: 300 } : t)),
  };
  const liveTurns = [
    turn(L, 162, 'agent', 300, { status: 'done', body: '上一轮完成' }),
    turn(L, 163, 'agent', 350, { status: 'running', ended_at: 0, body: '' }),
  ];
  const liveRows = R.onlyLead(R.buildRoom({ turns: liveTurns, outbox: [], snap: liveSnap, butler: B }), L, 'p1', liveSnap, B);
  const liveRow = liveRows.find((r) => r.key === `${L}:163`);
  assert.ok(liveRow && liveRow.status === 'running', '刚启动的真实 running 气泡不可被误杀');
});

test('在途任务收到主人补充及 ±1s 时间边界时，不误隐藏也不误标 done（T228/T159）', () => {
  const withLeadTopic = (extra) => [
    ...snap.topics,
    { key: L, number: 0, title: '夜航改版', kind: 'lead', project_key: 'p1', unseen: false, ...extra },
  ];
  const runningSnap = {
    ...snap,
    topics: withLeadTopic({ state: '在做', tone: 'running', updated_at: 1005 }),
  };

  // 1a. 在途空运行气泡 + 主人补充 owner/done：必须保留且保持 running
  const emptyWithOwner = [
    turn(L, 10, 'agent', 1000, { status: 'running', ended_at: 0, body: '' }),
    turn(L, 11, 'owner', 1005, { status: 'done', ended_at: 1005, body: '补充一条约束' }),
  ];
  const emptyRows = R.onlyLead(R.buildRoom({ turns: emptyWithOwner, outbox: [], snap: runningSnap, butler: B }), L, 'p1', runningSnap, B);
  const emptyRunning = emptyRows.find((r) => r.key === `${L}:10`);
  assert.ok(emptyRunning && emptyRunning.status === 'running', '在途空运行气泡收到 owner/done 补充时必须保持 running');

  // 1b. 在途带步骤运行气泡 + 主人补充 owner/done：必须保持 running（不得被改成 done）
  const steppedWithOwner = [
    turn(L, 10, 'agent', 1000, { status: 'running', ended_at: 0, body: '', steps: [{ kind: 'tool', label: '读文件', detail: '', status: 'running' }] }),
    turn(L, 11, 'owner', 1005, { status: 'done', ended_at: 1005, body: '再顺便查下日志' }),
  ];
  const steppedRows = R.onlyLead(R.buildRoom({ turns: steppedWithOwner, outbox: [], snap: runningSnap, butler: B }), L, 'p1', runningSnap, B);
  const steppedRunning = steppedRows.find((r) => r.key === `${L}:10`);
  assert.ok(steppedRunning && steppedRunning.status === 'running', '在途带步骤运行气泡收到 owner/done 补充时必须保持 running');

  // 2a. 已结束专项的 lead.updated_at 与新轮 started_at 相等（同秒边界）：不误隐藏
  const sameSecSnap = {
    ...snap,
    projects: snap.projects.map((p) => (p.key === 'p1' ? { ...p, status: '做完', updated_at: 1000 } : p)),
    topics: withLeadTopic({ state: '做完', tone: 'done', updated_at: 1000 }),
  };
  const sameSecRows = R.onlyLead(
    R.buildRoom({ turns: [turn(L, 20, 'agent', 1000, { status: 'running', ended_at: 0, body: '' })], outbox: [], snap: sameSecSnap, butler: B }),
    L, 'p1', sameSecSnap, B,
  );
  const sameSecRow = sameSecRows.find((r) => r.key === `${L}:20`);
  assert.ok(sameSecRow && sameSecRow.status === 'running', 'lead.updated_at === started_at 同秒边界不得误隐藏新轮');

  // 2b. 旧话题快照 topicSnap.updated_at 比新轮 started_at 晚 1 秒：不误隐藏
  const skewSnap = {
    ...snap,
    topics: withLeadTopic({ state: '做完', tone: 'done', updated_at: 1001 }),
  };
  const skewRows = R.onlyLead(
    R.buildRoom({ turns: [turn(L, 21, 'agent', 1000, { status: 'running', ended_at: 0, body: '' })], outbox: [], snap: skewSnap, butler: B }),
    L, 'p1', skewSnap, B,
  );
  const skewRow = skewRows.find((r) => r.key === `${L}:21`);
  assert.ok(skewRow && skewRow.status === 'running', 'topicSnap.updated_at = started_at + 1 秒不得误隐藏新轮');

  // 2c. 失败轮 ended_at 比重试新轮 started_at 晚 1 秒：按 seq 判定不误隐藏重试新轮
  const retryTurns = [
    turn(L, 30, 'agent', 990, { status: 'failed', ended_at: 1001, body: '上游瞬时错误' }),
    turn(L, 31, 'agent', 1000, { status: 'running', ended_at: 0, body: '' }),
  ];
  const retrySnap = {
    ...snap,
    topics: withLeadTopic({ state: '失败', tone: 'failed', updated_at: 1001 }),
  };
  const retryRows = R.onlyLead(R.buildRoom({ turns: retryTurns, outbox: [], snap: retrySnap, butler: B }), L, 'p1', retrySnap, B);
  const retryRow = retryRows.find((r) => r.key === `${L}:31`);
  assert.ok(retryRow && retryRow.status === 'running', '失败轮 ended_at = 重试轮 started_at + 1 时不得误隐藏重试新轮');

  // 3. 负责人待答期间（state='等你'、tone='waiting'、带 progress、updated_at > started_at + 5s）另开新轮：同时保留旧问题与新任务运行气泡
  const waitingWithRunSnap = {
    ...snap,
    topics: withLeadTopic({
      state: '等你',
      tone: 'waiting',
      updated_at: 1012,
      progress: { phase: '运行中', started_at: 1000, elapsed_sec: 12 },
    }),
    questions: [
      ...snap.questions,
      { token: 'q-lead', topic_key: L, turn_key: `${L}:40`, questions: [{ id: 'q1', question: '确认上线范围？', options: [] }], state: 'open', answer: null, asked_at: 900 },
    ],
  };
  const waitingTurns = [
    turn(L, 40, 'agent', 900, { status: 'waiting', ended_at: 905, body: '请确认上线范围' }),
    turn(L, 41, 'owner', 1000, { status: 'done', ended_at: 1000, body: '顺便查一下另一项' }),
    turn(L, 42, 'agent', 1000, { status: 'running', ended_at: 0, body: '' }),
  ];
  const waitingRows = R.onlyLead(R.buildRoom({ turns: waitingTurns, outbox: [], snap: waitingWithRunSnap, butler: B }), L, 'p1', waitingWithRunSnap, B);
  const waitingQ = waitingRows.find((r) => r.key === 'q-q-lead');
  const waitingNewRun = waitingRows.find((r) => r.key === `${L}:42`);
  assert.ok(waitingQ, '待答期间的旧开放问题必须保留');
  assert.ok(waitingNewRun && waitingNewRun.status === 'running', '待答期间（waiting + progress + updated_at > started_at + 5s）新开任务的 running 气泡不得被误隐藏');

  // 3b. 运行中可能卡住（tone='stuck' 且带 progress）时同样不得误隐藏
  const stuckSnap = {
    ...snap,
    topics: withLeadTopic({
      state: '在做',
      tone: 'stuck',
      updated_at: 1020,
      progress: { phase: '运行中', started_at: 1000, elapsed_sec: 20, maybe_stuck: true },
    }),
  };
  const stuckRows = R.onlyLead(
    R.buildRoom({ turns: [turn(L, 43, 'agent', 1000, { status: 'running', ended_at: 0, body: '' })], outbox: [], snap: stuckSnap, butler: B }),
    L, 'p1', stuckSnap, B,
  );
  const stuckRow = stuckRows.find((r) => r.key === `${L}:43`);
  assert.ok(stuckRow && stuckRow.status === 'running', 'tone=stuck 且带 progress 的在途任务不得被误隐藏');
});

test('原专项对话流过滤已被幕僚长接管的问题行，不与幕僚长单卡重复呈现', () => {
  const swSnap = {
    ...snap,
    topics: [
      ...snap.topics,
      { key: L, number: 0, title: '夜航改版', kind: 'lead', project_key: 'p1', state: '在做', tone: 'running', updated_at: 1000, unseen: false },
    ],
    questions: [
      {
        token: 'swtok1',
        topic_key: T,
        turn_key: null,
        state: 'open',
        answer: null,
        asked_at: 950,
        questions: [{ id: '0', question: '是否发版？', options: [] }],
        steward: { id: 'p_sw', name: '子房', project_key: 'p1', project_name: '夜航改版', lead: false, risk: '部署' },
      },
    ],
  };
  const built = R.buildRoom({ turns: [], outbox: [], snap: swSnap, butler: B });
  const roomQ = built.find((r) => r.key === 'q-swtok1');
  assert.ok(roomQ && roomQ.body.startsWith('高危确认 · '), '大厅问题行带高危前缀');
  const leadRows = R.onlyLead(built, L, 'p1', swSnap, B);
  assert.equal(leadRows.some((r) => r.key === 'q-swtok1'), false, '原专项对话流不应重复呈现已被幕僚长接管的问题');
});
