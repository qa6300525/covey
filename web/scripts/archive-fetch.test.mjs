// 未同步老话题状态页与 topic_fetch 总超时状态机单测：覆盖直达、胶囊透传、页签标题、超时保护、文案区分与快照裁剪豁免。
// 跑：npm run test:archive-fetch
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as AF from '../client/src/cv/archiveFetchState.ts';
import * as K from '../client/src/cv/opTrack.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

test('直达未同步老话题：展示自然口语状态页、提供一键取回与返回看板，支持识别能力检查与旧版降级', () => {
  const checking = AF.resolveArchiveFetchView({
    opsReady: false,
    able: false,
    origin: 'direct',
    state: { requested: false, startedAt: null, doneAt: null, result: null },
    now: 1000,
  });
  assert.equal(checking.stage, 'checking');
  assert.equal(checking.title, '这个话题还没同步到网页');
  assert.equal(checking.primaryAction, null);
  assert.equal(checking.showBoardLink, true);

  const unsupported = AF.resolveArchiveFetchView({
    opsReady: true,
    able: false,
    origin: 'direct',
    state: { requested: false, startedAt: null, doneAt: null, result: null },
    now: 1000,
  });
  assert.equal(unsupported.stage, 'unsupported');
  assert.equal(unsupported.primaryAction, null);
  assert.match(unsupported.detail, /升级到新版本/u);

  const idle = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: false, startedAt: null, doneAt: null, result: null },
    now: 1000,
  });
  assert.equal(idle.stage, 'idle');
  assert.equal(idle.title, '这个话题还没同步到网页');
  assert.doesNotMatch(idle.detail, /看板撤出/u);
  assert.match(idle.detail, /超过 30 天没动静/u);
  assert.match(idle.detail, /保留 7 天/u);
  assert.equal(idle.primaryAction, 'fetch');
  assert.equal(idle.primaryLabel, '取回话题');
  assert.equal(idle.showBoardLink, true);
  assert.equal(idle.showSearchLink, false);
});

test('等待回执超时与请求未发出严格区分：超时绝不错写成“请求没发出去”且不硬写“开发机”', () => {
  const receiptTimeout = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'search',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'timeout', message: '' } },
    now: 31_000,
  });
  assert.equal(receiptTimeout.stage, 'receipt_timeout');
  assert.equal(receiptTimeout.tone, 'warn');
  assert.equal(receiptTimeout.title, '等待本地取回超时');
  assert.doesNotMatch(receiptTimeout.detail, /请求没发出去/u);
  assert.doesNotMatch(receiptTimeout.detail, /开发机/u);
  assert.match(receiptTimeout.detail, /运行 Covey 的机器/u);
  assert.match(receiptTimeout.detail, /取回请求已发出/u);
  assert.equal(receiptTimeout.primaryAction, 'retry');
  assert.equal(receiptTimeout.primaryLabel, '再试一次');
  assert.equal(receiptTimeout.showBoardLink, true);
  assert.equal(receiptTimeout.showSearchLink, true);

  const unsent = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'unsent', message: 'Network Error' } },
    now: 2000,
  });
  assert.equal(unsent.stage, 'unsent');
  assert.equal(unsent.tone, 'error');
  assert.equal(unsent.title, '取回请求没发出去');
  assert.match(unsent.detail, /Network Error/u);
  assert.equal(unsent.primaryAction, 'retry');

  const failed = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'failed', message: '本地未找到该话题的归档记录' } },
    now: 2000,
  });
  assert.equal(failed.stage, 'failed');
  assert.equal(failed.title, '没能取回这个话题');
  assert.match(failed.detail, /本地未找到该话题的归档记录/u);
  assert.equal(failed.primaryAction, 'retry');
});

test('回执 done 后总超时保护：同步超时标题明确为“同步到网页超时”并允许重试', () => {
  // 回执 1 秒后到达，5 秒时尚在同步窗口内
  const syncing = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'search',
    state: { requested: true, startedAt: 0, doneAt: 1000, result: { phase: 'done', message: '已取回网页' } },
    now: 6000,
  });
  assert.equal(syncing.stage, 'syncing');
  assert.equal(syncing.busy, true);
  assert.equal(syncing.primaryAction, null);

  // 回执后满 25 秒仍未入快照 → sync_timeout
  assert.equal(AF.remainingSyncTimeoutMs(0, 1000, 26_000), 0);
  const timedOut = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 0, doneAt: 1000, result: { phase: 'done', message: '已取回网页' } },
    now: 26_000,
  });
  assert.equal(timedOut.stage, 'sync_timeout');
  assert.equal(timedOut.busy, false);
  assert.equal(timedOut.title, '同步到网页超时');
  assert.match(timedOut.detail, /Covey 已收到取回请求/u);
  assert.doesNotMatch(timedOut.detail, /请求没发出去/u);
  assert.equal(timedOut.primaryAction, 'retry');

  // 回执在第 28 秒才到达：总超时硬上限 45 秒约束剩余同步窗口为 17 秒（而非 25 秒）
  assert.equal(AF.remainingSyncTimeoutMs(0, 28_000, 28_000), 17_000);
  assert.equal(AF.remainingSyncTimeoutMs(0, 28_000, 45_000), 0);
  const totalCapped = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'chat',
    state: { requested: true, startedAt: 0, doneAt: 28_000, result: { phase: 'done', message: '已取回' } },
    now: 45_000,
  });
  assert.equal(totalCapped.stage, 'sync_timeout');
  assert.equal(totalCapped.title, '同步到网页超时');
  assert.match(totalCapped.detail, /直答话题/u);

  // 请求阶段极端失联兜底：超过总超时上限自动停止加载
  const stuckReq = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 0, doneAt: null, result: null },
    now: AF.ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
  });
  assert.equal(stuckReq.stage, 'receipt_timeout');
  assert.equal(stuckReq.primaryAction, 'retry');
  assert.doesNotMatch(stuckReq.detail, /开发机/u);
});

test('路由胶囊提示解析、dataset 透传、页签标题格式化与记忆缓存', () => {
  assert.deepEqual(AF.parseTopicHint({ topicHint: { number: 128, title: '  老归档话题  ' } }), { number: 128, title: '老归档话题' });
  assert.deepEqual(AF.parseTopicHint({ topicHint: { number: -1, title: '仅标题' } }), { number: null, title: '仅标题' });
  assert.equal(AF.parseTopicHint(null), null);
  assert.equal(AF.parseTopicHint({ topicHint: {} }), null);

  assert.deepEqual(
    AF.parseTopicHintFromDataset({ topicNumber: '142', topicTitle: '  归档压缩演练  ' }),
    { number: 142, title: '归档压缩演练' },
  );
  assert.deepEqual(
    AF.parseTopicHintFromDataset({ topicNumber: '0', topicTitle: '无编号老话题' }),
    { number: null, title: '无编号老话题' },
  );
  assert.equal(AF.parseTopicHintFromDataset({}), null);

  assert.equal(AF.formatUnsyncedTabTitle({ number: 142, title: '归档压缩演练' }), 'T142 归档压缩演练');
  assert.equal(AF.formatUnsyncedTabTitle({ number: 142, title: '' }), 'T142');
  assert.equal(AF.formatUnsyncedTabTitle({ number: null, title: '归档压缩演练' }), '归档压缩演练');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'direct'), '未同步的话题');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'search'), '归档话题');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'chat'), '直答话题');

  AF.clearRememberedTopicHints();
  AF.rememberTopicHint('b2c3d4e5', { number: 142, title: '归档压缩演练' });
  assert.deepEqual(AF.readTopicHint('b2c3d4e5'), { number: 142, title: '归档压缩演练' });
  assert.equal(AF.readTopicHint('unknown'), null);
  AF.clearRememberedTopicHints();

  const preserved = AF.collectPreservedTopicKeys('/topics/t-old', new Set(['t-split-old']), new Set(['t-fetching']));
  assert.deepEqual([...preserved].sort(), ['t-fetching', 't-old', 't-split-old']);

  // 非话题路由不把看板等路径混入豁免表，保证历史残留失效标签仍可正常清理
  const fromBoard = AF.collectPreservedTopicKeys('/', new Set(), new Set());
  assert.equal(fromBoard.size, 0);
});

test('opTrack 的 topic_fetch 计划只跟轻量快照、入库后补拉轮次并设长跟取窗口', () => {
  const plan = K.pullPlan({ kind: 'topic_fetch', topic_key: 't-old', payload: {} });
  assert.deepEqual(plan.all.map(K.pullId), ['snapshot']);
  assert.deepEqual(plan.follow.map(K.pullId), ['snapshot']);
  assert.deepEqual((plan.done ?? []).map(K.pullId), ['turns:t-old']);
  assert.equal(K.settleMs('topic_fetch'), 20_000);

  const exp = K.expectation({ op_id: 'op1', kind: 'topic_fetch', topic_key: 't-old', payload: {} }, new Set());
  assert.ok(exp);
  assert.equal(exp({ snap: { topics: [{ key: 't-other' }], questions: [] } }), false);
  assert.equal(exp({ snap: { topics: [{ key: 't-old' }], questions: [] } }), true);
});

test('关键接入检查：去重回退、页签友好标题、返回看板清签与直达取回清会话', () => {
  const topicSrc = read('cv/TopicPage.tsx');
  assert.doesNotMatch(topicSrc, /<Navigate\s+to="\/"\s+replace/u);
  assert.doesNotMatch(topicSrc, /<PaneRedirect\s+to="\/"\s+replace/u);
  assert.ok(topicSrc.includes('clearTopicFetchSession('), 'TopicPage 话题落库后须同步清理直达取回会话');

  const arfSrc = read('cv/ArchiveFetch.tsx');
  assert.ok(arfSrc.includes('setWorkTabTitle('), 'ArchiveFetch 须设置友好页签标题避免裸露十六进制 key');
  assert.ok(arfSrc.includes('closePaneTab('), 'ArchiveFetch 点返回看板后须清理未同步页签');
  assert.ok(arfSrc.includes('usePaneActive('), 'ArchiveFetch 须只在可见窗格登记挂载豁免');

  const shellSrc = read('cv/Shell.tsx');
  assert.ok(shellSrc.includes('collectPreservedTopicKeys('));
  assert.ok(shellSrc.includes('parseTopicHintFromDataset('), 'Shell Alt+点击分屏须透传胶囊编号与标题');

  const turnsSrc = read('hooks/use-turns.ts');
  assert.ok(turnsSrc.includes('isNotFoundError('));
});
