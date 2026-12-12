// 首屏本地快照的单测（T992，data/snapCache.ts）。跑：npm run test:snapcache
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as S from '../client/src/data/snapCache.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const bytes = (s) => new TextEncoder().encode(s).length;

/** 一个 localStorage：quota 是字节上限（超了 setItem 抛 QuotaExceededError） */
function fakeStore(quota = Infinity) {
  const m = new Map();
  const used = () => [...m].reduce((n, [k, v]) => n + k.length + bytes(v), 0);
  return {
    m,
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => m.get(k) ?? null,
    removeItem: (k) => void m.delete(k),
    setItem(k, v) {
      const prev = m.get(k);
      m.set(k, String(v));
      if (used() > quota) {
        if (prev === undefined) m.delete(k); else m.set(k, prev);
        const e = new Error('quota');
        e.name = 'QuotaExceededError';
        throw e;
      }
    },
  };
}

const topic = (i, state = '做完', extra = {}) => ({
  key: `t${i}`, number: i, title: `话题 ${i}`, kind: 'topic', project_key: 'p1', state, unseen: false, updated_at: 1000 - i,
  harness: 'claude', model: 'opus', latest: '这一轮的结论'.repeat(20), latest_role: 'agent', ...extra,
});
const snapshot = (n = 400) => ({
  synced_at: null, butler_key: 'b', cursor: '2026-11-29T00:00:00Z', partial: true, keys: ['t1'],
  projects: Array.from({ length: 50 }, (_, i) => ({ key: `p${i}`, title: `专项${i}`, status: '在做', memory: [], library: [] })),
  topics: [
    { ...topic(0, '空闲', { key: 'b', kind: 'butler' }) },
    ...Array.from({ length: n }, (_, i) => topic(i + 1, i === 300 ? '等你' : i === 350 ? '在做' : '做完', i === 380 ? { unseen: true } : {})),
  ],
  questions: [{ key: 'q1', token: 'q1', topic_key: 't301', state: 'open', questions: [] }],
});
const turn = (i, role = 'agent') => ({ key: `b:${i}`, seq: i, role, status: 'done', body: `第 ${i} 轮`.repeat(30), started_at: 1000 + i, ended_at: 1000 + i, topic_key: 'b' });
const room = (n = 200) => ({ butler_key: 'b', cursor: 'c1', turns: Array.from({ length: n }, (_, i) => turn(i + 1)), outbox: Array.from({ length: 30 }, (_, i) => ({ op_id: `o${i}` })), collabs: [{ key: 'c1' }] });

const SITE = 'https://example.test/app/app_x';
const WHO = S.whoOf({ id: 'u1', name: null });
const NOW = 1_800_000_000_000;

test('键 = 站点 + 身份的哈希：不出现身份原文，换身份、换站点键不同', () => {
  const k1 = S.keyOf(SITE, WHO);
  assert.ok(k1.startsWith('covey.snap.'));
  assert.doesNotMatch(k1, /u1/u);
  assert.notEqual(k1, S.keyOf(SITE, S.whoOf({ id: 'u2', name: null })));
  assert.notEqual(k1, S.keyOf('https://other.test', WHO));
  assert.equal(S.siteOf({ origin: 'https://a.test', pathname: '/app/app_x/butler' }), 'https://a.test/app/app_x');
  assert.equal(S.siteOf({ origin: 'http://127.0.0.1:1', pathname: '/butler' }), 'http://127.0.0.1:1');
});

test('存下的不超过 200 KB，条数有上限，去掉游标和增量记号；要你处理的话题、管家一定在', () => {
  const store = fakeStore();
  assert.ok(S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW));
  const raw = store.getItem(S.keyOf(SITE, WHO));
  assert.ok(bytes(raw) <= S.SNAP_MAX_BYTES, `大小 ${bytes(raw)}`);
  const e = JSON.parse(raw);
  assert.equal(e.v, S.SNAP_VERSION);
  assert.ok(e.snapshot.topics.length <= 150);
  assert.ok(e.snapshot.projects.length <= 40);
  assert.equal(e.snapshot.cursor, undefined);
  assert.equal(e.snapshot.partial, undefined);
  assert.equal(e.snapshot.keys, undefined);
  assert.equal(e.room.cursor, undefined);
  assert.ok(e.room.turns.length <= 60 && e.room.turns.length > 0);
  assert.equal(e.room.turns.at(-1).seq, 200, '留下的是最近的几轮');
  const keys = e.snapshot.topics.map((t) => t.key);
  for (const k of ['b', 't301', 't351', 't381']) assert.ok(keys.includes(k), `${k} 该留`);
  // 顺序不变：最近动过的在前
  const nums = e.snapshot.topics.filter((t) => t.kind === 'topic').map((t) => t.number);
  assert.deepEqual(nums, [...nums].sort((a, b) => a - b));
});

test('装不下就按档位往下缩；缩到底也装不下就不存', () => {
  const big = snapshot(400);
  big.topics.forEach((t) => { t.latest = '很长的内容'.repeat(400); });
  const b = S.fit(SITE, WHO, big, null, NOW, 0);
  assert.ok(b && b.stage > 0, `缩到了第 ${b?.stage} 档`);
  assert.ok(bytes(b.json) <= S.SNAP_MAX_BYTES);
  assert.equal(S.fit(SITE, WHO, big, null, NOW, 0, 0, 100), null);
  const store = fakeStore();
  assert.equal(S.save(store, SITE, WHO, big, null, NOW, 0), true);
  assert.equal(S.save(fakeStore(), SITE, WHO, big, null, NOW, 0, ), true);
});

test('配额满：缩小再试；最小的一档也写不进就清掉旧的、返回 false', () => {
  const full = snapshot();
  const roomed = room();
  const first = S.fit(SITE, WHO, full, roomed, NOW, NOW);
  const store = fakeStore(bytes(first.json) - 1000); // 比第一档小一点：第一档写不进
  assert.ok(S.save(store, SITE, WHO, full, roomed, NOW, NOW));
  const e = JSON.parse(store.getItem(S.keyOf(SITE, WHO)));
  assert.ok(e.snapshot.topics.length < 150, `缩了：${e.snapshot.topics.length}`);
  const tiny = fakeStore(50);
  tiny.setItem('covey.snap.old', 'x');
  assert.equal(S.save(tiny, SITE, WHO, full, roomed, NOW, NOW), false);
  assert.equal(tiny.getItem(S.keyOf(SITE, WHO)), null);
});

test('读：对得上才给；30 天过期、版本、站点、身份不对、坏数据都丢并删掉', () => {
  const store = fakeStore();
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  assert.ok(S.load(store, SITE, WHO, NOW + 1000));
  assert.ok(S.load(store, SITE, WHO, NOW + S.SNAP_TTL_MS - 1000));
  assert.equal(S.load(store, SITE, WHO, NOW + S.SNAP_TTL_MS + 1000), null, '过期');
  assert.equal(store.getItem(S.keyOf(SITE, WHO)), null, '过期的当场删');
  // 版本
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  const k = S.keyOf(SITE, WHO);
  store.setItem(k, store.getItem(k).replace(`"v":${S.SNAP_VERSION}`, '"v":99'));
  assert.equal(S.load(store, SITE, WHO, NOW), null);
  // 站点、身份写在里面的也要对
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  const e = JSON.parse(store.getItem(k));
  store.setItem(k, JSON.stringify({ ...e, site: 'https://evil.test' }));
  assert.equal(S.load(store, SITE, WHO, NOW), null);
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  store.setItem(k, JSON.stringify({ ...e, who: 'other' }));
  assert.equal(S.load(store, SITE, WHO, NOW), null);
  // 坏数据
  store.setItem(k, '{坏的');
  assert.equal(S.load(store, SITE, WHO, NOW), null);
  assert.equal(store.getItem(k), null);
  store.setItem(k, JSON.stringify({ ...e, snapshot: { topics: 1 } }));
  assert.equal(S.load(store, SITE, WHO, NOW), null);
  // 时钟在将来
  S.save(store, SITE, WHO, snapshot(), room(), NOW + 10 * 86400000, NOW);
  assert.equal(S.load(store, SITE, WHO, NOW), null);
});

test('大厅那份过期、没有时，快照照样能读', () => {
  const store = fakeStore();
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW - S.SNAP_TTL_MS - 5000);
  const e = S.load(store, SITE, WHO, NOW);
  assert.ok(e && e.snapshot);
  assert.equal(e.room, null);
  const none = fakeStore();
  S.save(none, SITE, WHO, snapshot(), null, NOW, 0);
  assert.equal(S.load(none, SITE, WHO, NOW).room, null);
});

test('冷启动靠最近验过的身份找键；/api/me 回来身份不同就清掉并撤掉画出来的', () => {
  const store = fakeStore();
  assert.equal(S.loadBoot(store, SITE, NOW), null);
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  assert.ok(S.loadBoot(store, SITE, NOW + 1000));
  assert.equal(S.settle(store, WHO, WHO), false, '一样：不动');
  assert.ok(S.loadBoot(store, SITE, NOW + 1000));
  const other = S.whoOf({ id: 'u2', name: null });
  assert.equal(S.settle(store, other, WHO), true, '换了人');
  assert.equal(S.loadBoot(store, SITE, NOW + 1000), null);
  assert.equal([...store.m.keys()].filter((k) => k.startsWith('covey.snap.') && k !== S.SNAP_WHO).length, 0);
  assert.equal(store.getItem(S.SNAP_WHO), other);
  // 第一次验（冷启动没读到任何东西）：不用撤
  assert.equal(S.settle(fakeStore(), WHO, null), false);
});

test('写成功后别的身份、别的站点留下的键一并删掉；退出登录整份清', () => {
  const store = fakeStore();
  store.setItem('covey.theme', 'light');
  store.setItem('covey.draft.t1', '{}');
  S.save(store, 'https://a.test', WHO, snapshot(), null, NOW, 0);
  S.save(store, 'https://b.test', WHO, snapshot(), null, NOW, 0);
  const snaps = [...store.m.keys()].filter((k) => k.startsWith('covey.snap.') && k !== S.SNAP_WHO);
  assert.equal(snaps.length, 1);
  S.clearAll(store);
  assert.deepEqual([...store.m.keys()].sort(), ['covey.draft.t1', 'covey.theme']);
});

test('不存密钥和令牌：存下的里面没有 cookie、csrf、授权头、密钥这些字', () => {
  const store = fakeStore();
  S.save(store, SITE, WHO, snapshot(), room(), NOW, NOW);
  const raw = store.getItem(S.keyOf(SITE, WHO));
  assert.doesNotMatch(raw, /covey_session|covey_login|x-covey-csrf|authorization|bearer|api[_-]?key|secret|password/iu);
  const src = readFileSync(join(CV, 'data', 'snapCache.ts'), 'utf8') + readFileSync(join(CV, 'hooks', 'use-snapshot-cache.ts'), 'utf8');
  assert.doesNotMatch(src, /document\.cookie|sessionStorage/u);
});

test('接线：快照与三路分房用它做初始数据，Shell 挂写入，自托管退出登录清掉', () => {
  const hook = readFileSync(join(CV, 'hooks', 'use-snapshot.ts'), 'utf8') + readFileSync(join(CV, 'hooks', 'use-turns.ts'), 'utf8');
  assert.match(hook, /initialData: \(\): SnapshotResponse \| undefined => bootEntry\(\)\?\.snapshot/u);
  assert.match(hook, /initialData: \(\): RoomWire \| undefined => bootRoom\(cacheSlot\)\?\.data/u);
  assert.match(['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map((f) => readFileSync(join(CV, 'cv', f), 'utf8')).join('\n'), /useSnapshotCache\(\);/u);
  assert.match(readFileSync(join(CV, 'selfhost', 'SessionsPanel.tsx'), 'utf8'), /clearStored\(\);/u);
  assert.match(readFileSync(join(CV, 'selfhost', 'AppContainer.tsx'), 'utf8'), /clearStored\(\);/u);
});

/* ---------- T1081：存 IndexedDB（异步、结构化克隆），外加最近打开的话题 ---------- */
test('IndexedDB 那份：快照同第一档、大厅只留最后 25 轮、最近 8 个话题各留最后 25 轮（裁掉前面的标 has_more），不带游标', async () => {
  const C = await import('../client/src/data/snapCache.ts');
  const turnsOf = (n) => Array.from({ length: n }, (_, i) => ({ key: `k${i}`, seq: i + 1, role: 'agent', body: 'x', started_at: i, ended_at: i, status: 'done', artifacts: [] }));
  const tp = { key: 't', title: 't', updated_at: 1, state: '空闲', kind: 'topic', workspace: '', project_title: null };
  const topics = Array.from({ length: 10 }, (_, i) => ({ key: `t${i}`, at: 1000 + i, data: { topic: tp, turns: turnsOf(i === 9 ? 40 : 5), question: null, outbox: [], cursor: 'c' } }));
  const snapshot = { synced_at: 's', butler_key: null, projects: [], topics: [], questions: [], cursor: 'x' };
  const room = { butler_key: 'b', turns: turnsOf(60).map((t) => ({ ...t, topic_key: 'b' })), outbox: [], cursor: 'r' };
  const e = C.buildIdbEntry('site', 'who', snapshot, room, 10, 20, topics);
  assert.equal(e.v, C.IDB_VERSION);
  assert.equal(e.room.turns.length, C.ROOM_TAIL);
  assert.equal('cursor' in e.snapshot, false);
  assert.deepEqual(Object.keys(e.turns).sort(), ['t2', 't3', 't4', 't5', 't6', 't7', 't8', 't9'], '只留最近更新的 8 个');
  assert.equal(e.turns.t9.data.turns.length, C.TAIL_TURNS);
  assert.equal(e.turns.t9.data.turns.at(-1).seq, 40, '留的是最后几轮');
  assert.equal(e.turns.t9.data.has_more, true, '裁掉了前面的：往上翻再取');
  assert.equal(e.turns.t2.data.has_more, undefined, '没裁的不标');
  assert.equal('cursor' in e.turns.t9.data, false);
  // 读回：版本、站点、身份、过期都对才给；过期的话题去掉
  assert.equal(C.checkIdb(e, 'site', 'who', 100).turns.t9.at, 1009);
  assert.equal(C.checkIdb(e, 'site', 'other', 100), null);
  assert.equal(C.checkIdb({ ...e, v: 1 }, 'site', 'who', 100), null);
  assert.equal(C.checkIdb(e, 'site', 'who', 10 + C.SNAP_TTL_MS + 1), null);
  const old = { ...e, turns: { ...e.turns, t9: { ...e.turns.t9, at: -C.SNAP_TTL_MS } } };
  assert.equal('t9' in C.checkIdb(old, 'site', 'who', 100).turns, false);
});

test('接线（T1081）：入口先读本地快照再渲染；写在后台、关页面时和每分钟最多一次；身份对上以后清掉别的身份留下的', () => {
  // 两个入口共用 mountApp.tsx（T1165），启动时并行预热本地快照与 IndexedDB 待确认操作
  const mount = readFileSync(join(CV, 'mountApp.tsx'), 'utf8');
  assert.match(mount, /void primeBoot\(\)\.finally\(\(\) => \{/u);
  assert.match(mount, /primePendingOps\(\)/u);
  for (const f of ['index.tsx', join('selfhost', 'main.tsx')]) assert.match(readFileSync(join(CV, f), 'utf8'), /^mountApp\(\n  \/\/ [^\n]*\n(?:  \/\/ [^\n]*\n)*  <BrowserRouter /mu, f);
  const hook = readFileSync(join(CV, 'hooks', 'use-snapshot-cache.ts'), 'utf8');
  assert.match(hook, /void saveIdb\(e\);/u);
  assert.match(hook, /\}, SAVE_EVERY_MS\);/u);
  assert.match(hook, /pruneIdb\(siteOf\(window\.location\), who\)/u);
  assert.doesNotMatch(hook, /SNAP_DEBOUNCE_MS/u, '不再有新数据就 350 毫秒写一次');
});

test('裁剪优先保留按 tone 判定的停住了、可能卡住、在做、等你话题，不受中文状态文案变动影响', () => {
  const topics = [
    ...Array.from({ length: 20 }, (_, i) => topic(i + 1, '做完', { tone: 'done' })),
    topic(21, '停住了', { tone: 'stopped' }),
    topic(22, '停住了'),
    topic(23, '在做', { tone: 'stuck' }),
    topic(24, '等你', { tone: 'waiting' }),
  ];
  const kept = S.pickTopics(topics, 10).map((t) => t.key);
  for (const k of ['t21', 't22', 't23', 't24']) assert.ok(kept.includes(k), `${k} 应在裁剪后保留`);
  assert.equal(kept.length, 10);
});

test('冷启缓存保护接线：useSnapshotLive 门控标签清理、专项自动跳转与缓存态时间告警', () => {
  const snapHook = readFileSync(join(CV, 'hooks', 'use-snapshot.ts'), 'utf8');
  assert.match(snapHook, /export const useSnapshotLive = \(\): boolean => useSyncExternalStore/u);
  const shell = readFileSync(join(CV, 'cv', 'Shell.tsx'), 'utf8');
  assert.match(shell, /if \(!fetched \|\| !data \|\| \(!data\.topics\.length && !data\.projects\.length\)\) return;/u);
  const proj = readFileSync(join(CV, 'cv', 'ProjectPage.tsx'), 'utf8');
  assert.match(proj, /if \(!rawProj\) return live \? \(inSplit \? <PaneRedirect to="\/" replace \/> : <Navigate to="\/" replace \/>\) : <SyncingPage \/>;/u);
  const lobby = readFileSync(join(CV, 'cv', 'mobileLobby.ts'), 'utf8');
  assert.match(lobby, /const stuck: SnapshotTopic\[\] = live \? takeUnique\(found\.stuck\) : \[\];/u);
  const board = readFileSync(join(CV, 'cv', 'Board.tsx'), 'utf8');
  assert.match(board, /computeMobileBoardCounts\(snap, now, live, tidy\)/u);
  assert.match(board, /const stale: string = live \? staleWords\(syncedAtIso, now \* 1000\) : '';/u);
  assert.match(board, /const note: string = live \|\| !pn\.stuck \? pn\.text : '';/u);
  const side = readFileSync(join(CV, 'cv', 'Sidebar.tsx'), 'utf8');
  assert.match(side, /const a: Asks = snapLive \? found : \{ \.\.\.found, stuck: \[\] \};/u);
  const mobileTabs = readFileSync(join(CV, 'cv', 'TabBar.tsx'), 'utf8');
  assert.match(mobileTabs, /computeMobileBoardCounts\(snap, now, live, tidy\)/u);
  const convBits = readFileSync(join(CV, 'cv', 'ConvBits.tsx'), 'utf8');
  assert.match(convBits, /const stuck: boolean = live && note\.stuck;/u);
});

test('数据等级（boot / live）：useSnapshotTier 导出、bootSafeTone 压平红警、liveProgressNote 屏蔽缓存态时间告警与顶栏温和提示', async () => {
  const { bootSafeTone } = await import('../client/src/cv/lib.ts');
  const { liveProgressNote } = await import('../client/src/cv/topicText.ts');
  assert.equal(bootSafeTone('stuck', false), 'running');
  assert.equal(bootSafeTone('stuck', true), 'stuck');
  assert.equal(bootSafeTone('waiting', false), 'waiting');
  assert.equal(bootSafeTone('done', false), 'done');

  const slowProg = { maybe_stuck: true, last_activity_at: 1000 };
  assert.deepEqual(liveProgressNote(slowProg, 2200, false), { text: '', stuck: false });
  assert.equal(liveProgressNote(slowProg, 2200, true).stuck, true);
  assert.deepEqual(liveProgressNote({ stopping: true }, 2200, false), { text: '正在停…', stuck: false });

  const snapHook = readFileSync(join(CV, 'hooks', 'use-snapshot.ts'), 'utf8');
  assert.match(snapHook, /export type SnapshotTier = 'boot' \| 'live';/u);
  assert.match(snapHook, /export const snapshotTierOf =/u);
  assert.match(snapHook, /export const useSnapshotTier =/u);
  assert.match(readFileSync(join(CV, 'cv', 'Shell.tsx'), 'utf8'), /const snapTier: SnapshotTier = useSnapshotTier\(\);/u);
  assert.match(readFileSync(join(CV, 'cv', 'OfflineBar.tsx'), 'utf8'), /data-testid="boot-sync-bar"/u);
  assert.match(readFileSync(join(CV, 'cv', 'PaneTabBar.tsx'), 'utf8'), /data-testid="work-tab-syncing"/u);
  assert.match(readFileSync(join(CV, 'cv', 'ProjectPage.tsx'), 'utf8'), /selectTopicView\(x, \{ qKeys, live \}\)/u);
  assert.match(readFileSync(join(CV, 'cv', 'Sidebar.tsx'), 'utf8'), /\{snapLive \? <SyncDot \/> : null\}/u);
  assert.match(readFileSync(join(CV, 'cv', 'ProjectBriefOne.tsx'), 'utf8'), /liveProgressNote\(/u);
  assert.match(readFileSync(join(CV, 'cv', 'chatTurn.tsx'), 'utf8'), /liveProgressNote\(/u);
  assert.match(readFileSync(join(CV, 'cv', 'TopicOverview.tsx'), 'utf8'), /liveProgressNote\(/u);
});

test('v76 IndexedDB v3 增量冷启：4 MB 预算内不裁话题并持久化顶层 sync 元信息，超限退回裁剪且去掉 sync，超 6 天窗口自动回退全量', () => {
  assert.equal(S.IDB_VERSION, 3);
  const full520 = snapshot(520);
  const sync = { cursor: '2026-12-06T01:00:00.000Z', dataRev: 'abc.12-1796500000000', keysHash: '0123456789abcdef', questionsHash: 'fedcba9876543210', complete: true, maxVer: 9999 };
  const entry = S.buildIdbEntry(SITE, WHO, full520, room(40), NOW, NOW, [], sync);
  assert.equal(entry.v, 3);
  assert.equal(entry.snapshot.topics.length, 521, '预算内全量保留全部话题，不裁员');
  assert.equal('cursor' in entry.snapshot, false, 'cursor 不放进 snapshot 内部');
  assert.deepEqual(entry.sync, sync);
  assert.deepEqual(S.checkIdb(entry, SITE, WHO, NOW + 1000)?.sync, sync);
  assert.deepEqual(S.validBootSync(entry, NOW + 1000), sync);
  assert.equal(S.validBootSync(entry, NOW + S.BOOT_INC_MAX_AGE_MS + 1000), null, '超过 6 天安全窗口禁用增量冷启');

  // 超出体积上限时自动降级裁剪并清除 sync，迫使下次冷启走全量轻快照
  const tiny = S.buildIdbEntry(SITE, WHO, full520, room(40), NOW, NOW, [], sync, 1024);
  assert.ok(tiny.snapshot.topics.length <= 150, '超限退回裁剪档位');
  assert.equal(tiny.sync, undefined, '裁剪后的缓存绝不带增量游标');
  assert.equal(S.validBootSync(tiny, NOW + 1000), null);

  // 接线检查：seedBootSync 不提前置位 live，use-snapshot-cache 持久化 sync 元信息并保留 pendingOps 范围隔离
  const snapHook = readFileSync(join(CV, 'hooks', 'use-snapshot.ts'), 'utf8');
  const cacheHook = readFileSync(join(CV, 'hooks', 'use-snapshot-cache.ts'), 'utf8');
  assert.match(snapHook, /export function seedBootSync\(/u);
  assert.match(snapHook, /export function snapshotSyncMeta\(/u);
  assert.match(snapHook, /revEpochConflict\(prevRev, res\.data_rev\)/u);
  assert.match(snapHook, /pendingOps\.reconcileSnapshot\(prev\)/u);
  assert.match(cacheHook, /seedBootSync\(e\)/u);
  assert.match(cacheHook, /snapshotSyncMeta\(snap\)/u);
  assert.match(cacheHook, /pendingOps\.setScope\(siteOf\(window\.location\), who\)/u);
});
