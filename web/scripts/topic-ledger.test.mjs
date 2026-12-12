// 编号总账（v98）的形状校验与看板方案 A 前端五态逻辑单测：
// 1. 服务端 GET /api/ledger 与网页前端均经 web/shared/topicLedger.ts 的 ledgerOf 校验，七行之和不等于最新号一律降级；
// 2. 看板状态机（web/client/src/cv/boardLedger.ts）完整覆盖常态有差额、异常核查态、零差额小数据态、首次加载中与接口降级态；
// 3. 数字规范（T 号不带千分位逗号、纯计数千分位）、两笔账恒等式、外部渠道拆列与跳转路由（/topics、/search）防回退。
// 跑：npm run test:ledger
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { ledgerOf } from '../shared/topicLedger.ts';
import { LEDGER_ROWS } from '../shared/api.interface.ts';
import {
  deriveBoardLedgerView,
  formatCount,
  formatTopicNo,
} from '../client/src/cv/boardLedger.ts';

const good = () => ({
  latest: 10,
  rows: { board: 4, archive: 1, lead: 1, empty: 1, outside: 2, unlisted: 1, missing: 0 },
  outside: { group: 1, answer_only: 1 },
  old_on_board: 3,
});

const realNormal = () => ({
  latest: 2190,
  rows: { board: 1747, archive: 231, lead: 16, empty: 33, outside: 163, unlisted: 0, missing: 0 },
  outside: { group: 147, proxy: 9, answer_only: 7 },
  old_on_board: 78,
});

test('a ledger whose rows add up to the latest number comes through as it is', () => {
  assert.deepEqual(ledgerOf(good()), good());
});

test('rows that do not add up, a row missing or a count that is no count read as no ledger', () => {
  assert.equal(ledgerOf({ ...good(), latest: 11 }), null);
  const missingRow = good();
  delete missingRow.rows.missing;
  assert.equal(ledgerOf(missingRow), null);
  assert.equal(ledgerOf({ ...good(), old_on_board: -1 }), null);
  assert.equal(ledgerOf({ ...good(), rows: { ...good().rows, board: 4.5 } }), null);
  assert.equal(ledgerOf(null), null);
  assert.equal(ledgerOf('x'), null);
});

test('only the known channels of the outside row are kept, and none of zero', () => {
  const led = ledgerOf({ ...good(), outside: { group: 1, answer_only: 1, proxy: 0, elsewhere: 5 } });
  assert.deepEqual(led.outside, { group: 1, answer_only: 1 });
});

test('数字格式：T 号绝不带千分位逗号，纯计数带千分位', () => {
  assert.equal(formatTopicNo(2190), 'T2190');
  assert.equal(formatTopicNo(10000), 'T10000');
  assert.equal(formatTopicNo(18), 'T18');
  assert.equal(formatCount(1825), '1,825');
  assert.equal(formatCount(0), '0');
  assert.equal(formatCount(-5), '0');
});

test('状态 1（常态有差额）：两笔账恒等式、七行顺序、别的渠道拆列与路由映射准确', () => {
  const view = deriveBoardLedgerView({
    ledger: realNormal(),
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(view.mode, 'normal');
  assert.equal(view.dotTone, 'ok');
  assert.equal(view.boardTotal, 1825);
  assert.equal(view.diff, 443);
  assert.equal(view.alertCount, 0);
  assert.equal(view.rowSum, 2190);
  assert.equal(view.triggerSummaryText, '至 T2190 · 另 443 号去向');
  assert.deepEqual(view.rows.map((r) => r.key), [...LEDGER_ROWS]);

  const boardRow = view.rows.find((r) => r.key === 'board');
  assert.equal(boardRow?.route, '/topics');
  assert.equal(boardRow?.linkText, '看话题页');

  const archiveRow = view.rows.find((r) => r.key === 'archive');
  assert.equal(archiveRow?.route, '/search');
  assert.equal(archiveRow?.linkText, '查历史目录');
  assert.equal(archiveRow?.primaryLink, true);

  const outsideRow = view.rows.find((r) => r.key === 'outside');
  assert.deepEqual(outsideRow?.outsideChips, [
    { kind: 'group', label: '群聊', count: 147 },
    { kind: 'proxy', label: '代答', count: 9 },
    { kind: 'answer_only', label: '直答', count: 7 },
  ]);

  const unlistedRow = view.rows.find((r) => r.key === 'unlisted');
  assert.equal(unlistedRow?.isZero, true);
  assert.equal(unlistedRow?.isAlert, false);
  assert.equal(unlistedRow?.desc, '全部已进历史目录');

  const barTotal = view.barSegments.reduce((acc, s) => acc + s.count, 0);
  assert.equal(barTotal, 2190);
  assert.deepEqual(view.barSegments.map((s) => s.tone), ['board', 'archive', 'other']);
  const otherSeg = view.barSegments.find((s) => s.tone === 'other');
  assert.equal(otherSeg?.label, '其余去向');
  assert.equal(otherSeg?.count, 16 + 33 + 163);
  assert.ok(!otherSeg?.label.includes('空号'), '灰段不含空号，空号归在橙色待核查段');
});

test('状态 2（异常核查态）：unlisted 或 missing > 0 时标橙告警并进入比例条待核查段', () => {
  const alertLedger = {
    latest: 2190,
    rows: { board: 1747, archive: 215, lead: 16, empty: 33, outside: 163, unlisted: 14, missing: 2 },
    outside: { group: 147, proxy: 9, answer_only: 7 },
    old_on_board: 78,
  };
  const view = deriveBoardLedgerView({
    ledger: alertLedger,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(view.mode, 'alert');
  assert.equal(view.dotTone, 'warn');
  assert.equal(view.alertCount, 16);
  assert.equal(view.rowSum, 2190);
  assert.equal(view.triggerSummaryText, '至 T2190 · 16 个待核查');

  const unlistedRow = view.rows.find((r) => r.key === 'unlisted');
  const missingRow = view.rows.find((r) => r.key === 'missing');
  assert.equal(unlistedRow?.isAlert, true);
  assert.equal(unlistedRow?.desc, '已归档但未进历史目录');
  assert.equal(missingRow?.isAlert, true);
  assert.equal(missingRow?.desc, '建话题中断留下的空号');
  assert.deepEqual(view.barSegments.map((s) => s.tone), ['board', 'archive', 'other', 'warn']);
});

test('状态 3（零差额小数据态与 0 条极简空部署）：全部在看板时不露差额且无 0 值错链', () => {
  const cleanLedger = {
    latest: 18,
    rows: { board: 18, archive: 0, lead: 0, empty: 0, outside: 0, unlisted: 0, missing: 0 },
    outside: {},
    old_on_board: 0,
  };
  const view = deriveBoardLedgerView({
    ledger: cleanLedger,
    loading: false,
    snapshotBoardTotal: 18,
  });
  assert.equal(view.mode, 'clean');
  assert.equal(view.dotTone, 'ok');
  assert.equal(view.boardTotal, 18);
  assert.equal(view.diff, 0);
  assert.equal(view.triggerSummaryText, '最新 T18 · 全在看板');
  const archiveRow = view.rows.find((r) => r.key === 'archive');
  assert.equal(archiveRow?.isZero, true);
  assert.equal(archiveRow?.route, undefined);

  const zeroLedger = {
    latest: 0,
    rows: { board: 0, archive: 0, lead: 0, empty: 0, outside: 0, unlisted: 0, missing: 0 },
    outside: {},
    old_on_board: 0,
  };
  const emptyView = deriveBoardLedgerView({
    ledger: zeroLedger,
    loading: false,
    snapshotBoardTotal: 0,
  });
  assert.equal(emptyView.mode, 'clean');
  assert.equal(emptyView.barSegments.length, 0);
  assert.equal(emptyView.triggerSummaryText, '还没分过 T 号');
});

test('状态 4（首次加载中）：保留快照准数，不显示误导性的 0', () => {
  const view = deriveBoardLedgerView({
    ledger: undefined,
    loading: true,
    snapshotBoardTotal: 1825,
  });
  assert.equal(view.mode, 'loading');
  assert.equal(view.dotTone, 'muted');
  assert.equal(view.boardTotal, 1825);
  assert.equal(view.snapshotBoardTotal, 1825);
  assert.equal(view.triggerSummaryText, '总账核对中…');
});

test('状态 5（接口降级态）：null、异常、恒等式损坏均统一回退快照准数并支持恢复', () => {
  const fromNull = deriveBoardLedgerView({
    ledger: null,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromNull.mode, 'fallback');
  assert.equal(fromNull.dotTone, 'muted');
  assert.equal(fromNull.boardTotal, 1825);
  assert.equal(fromNull.triggerSummaryText, '总账暂不可用');

  const fromErr = deriveBoardLedgerView({
    ledger: realNormal(),
    loading: false,
    error: true,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromErr.mode, 'fallback');

  const broken = { ...realNormal(), latest: 9999 };
  const fromBroken = deriveBoardLedgerView({
    ledger: broken,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromBroken.mode, 'fallback');

  // 模拟点击「重新获取」后恢复为常态
  const recovered = deriveBoardLedgerView({
    ledger: realNormal(),
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(recovered.mode, 'normal');
  assert.equal(recovered.boardTotal, 1825);
});

test('useLedger 托管前缀定时刷新：window.location.pathname 为 /app/x/ 时仍给 30 秒，保活隐藏时停轮询', () => {
  const hookPath = fileURLToPath(new URL('../client/src/hooks/use-settings-data.ts', import.meta.url));
  const { outputText } = ts.transpileModule(readFileSync(hookPath, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });

  const runUseLedger = (pathname, paneActive, enabled = true) => {
    const prevWindow = globalThis.window;
    globalThis.window = { location: { pathname } };
    let capturedOpts = null;
    try {
      const stubs = {
        '@tanstack/react-query': {
          keepPreviousData: Symbol('keepPreviousData'),
          useQueries: () => [],
          useQuery: (opts) => {
            capturedOpts = opts;
            return opts;
          },
        },
        '@client/src/api/workbench': {
          fetchSettings: () => null,
          fetchTidy: () => null,
          fetchLedger: () => null,
          fetchMemory: () => null,
          fetchMemoryKey: () => null,
          fetchUpgrade: () => null,
          fetchQuota: () => null,
          fetchSchedules: () => null,
        },
        '@client/src/lib/keepAlive': {
          usePaneActive: () => paneActive,
        },
        '@client/src/cv/deliveryPipeline': {
          pipelineNeedsFastPoll: () => false,
        },
        './query-shared': {
          KEEP_MS: 300_000,
          quietWhenHidden: (active) => (active ? {} : { notifyOnChangeProps: [] }),
        },
      };
      const mod = { exports: {} };
      const fakeRequire = (id) => {
        if (id in stubs) return stubs[id];
        throw new Error(`未提供 stub 的依赖：${id}`);
      };
      new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
      mod.exports.useLedger(enabled);
      const rawInterval = capturedOpts?.refetchInterval;
      const resolvedInterval = typeof rawInterval === 'function' ? rawInterval({}) : rawInterval;
      return { enabled: capturedOpts?.enabled, refetchInterval: resolvedInterval };
    } finally {
      if (prevWindow === undefined) delete globalThis.window;
      else globalThis.window = prevWindow;
    }
  };

  // 托管环境带 /app/<应用 id>/ 前缀、子路径与自托管根路径均应每 30 秒自动刷新
  for (const pathname of ['/app/x/', '/app/app_local_review/', '/app/x/board', '/', '/board']) {
    const res = runUseLedger(pathname, true, true);
    assert.equal(res.enabled, true, `${pathname} 可见态应启用查询`);
    assert.equal(res.refetchInterval, 30_000, `${pathname} 可见态须给 30 秒定时刷新，不能被路径前缀拦住`);
  }

  // 保活池隐藏时停止查询与轮询
  const hidden = runUseLedger('/app/x/', false, true);
  assert.equal(hidden.enabled, false);
  assert.equal(hidden.refetchInterval, false);

  // 首屏快照未到达（enabled=false）时不提前发请求
  const waitingSnap = runUseLedger('/app/x/', true, false);
  assert.equal(waitingSnap.enabled, false);
});

test('前端接入守卫：fetchLedger 走 ledgerOf 降级、useLedger 按 active 轮询、文案无生造缩写与 AI 腔', () => {
  const api = readFileSync(new URL('../client/src/api/workbench.ts', import.meta.url), 'utf8');
  const ledgerFnMatch = api.match(/export async function fetchLedger\(\): Promise<TopicLedgerResponse>[\s\S]*?\n\}/u);
  assert.ok(ledgerFnMatch, 'workbench.ts 应导出 fetchLedger()');
  const ledgerFn = ledgerFnMatch[0];
  assert.match(ledgerFn, /url:\s*'\/api\/ledger'/u);
  assert.match(ledgerFn, /return ledgerOf\(res\.data\)/u);
  assert.match(ledgerFn, /\bcatch\b/u);

  const hooks = readFileSync(new URL('../client/src/hooks/use-settings-data.ts', import.meta.url), 'utf8');
  const useLedgerMatch = hooks.match(/export const useLedger = [\s\S]*?\n\};/u);
  assert.ok(useLedgerMatch, 'use-settings-data.ts 应导出 useLedger');
  assert.match(hooks, /export const LEDGER_KEY = \['ledger'\] as const/u);
  assert.match(useLedgerMatch[0], /enabled:\s*enabled && active/u);
  assert.match(useLedgerMatch[0], /refetchInterval:\s*active \? 30_000 : false/u);
  assert.doesNotMatch(useLedgerMatch[0], /routeMatches/u, 'useLedger 不应依赖无 basename 的 routeMatches');

  const barrel = readFileSync(new URL('../client/src/hooks/use-workbench.ts', import.meta.url), 'utf8');
  assert.match(barrel, /\buseLedger\b/u);

  const board = readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  assert.match(board, /const ledgerQuery = useLedger\(Boolean\(snap\)\)/u);
  assert.match(board, /<BoardLedgerTrigger\b/u);
  assert.match(board, /<BoardLedgerDrawer\b/u);
  assert.match(board, /<BoardLedgerMobileBlock\b/u);
  assert.match(board, /ledgerQuery\.refetch\(\)/u);

  const comp = readFileSync(new URL('../client/src/cv/BoardLedger.tsx', import.meta.url), 'utf8');
  assert.match(comp, /data-testid="board-ledger-retry"/u);
  assert.match(comp, /重新获取/u);
  assert.doesNotMatch(comp, /看板实显|严丝合缝/u, '文案不应含自造缩写或 AI 腔');
});
