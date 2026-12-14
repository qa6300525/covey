// W50 UI-A3 单测：看板拆栏（待拍板/报错停住 + 手机收折）、JumpRail 二分定位与悬停防跳、表格顶栏与 TSV 复制及首列保护。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/ui-a3.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import * as SG from '../client/src/cv/statusGroups.ts';
import * as JM from '../client/src/cv/jumpMarks.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readCv = (name) => readFileSync(join(ROOT, 'client', 'src', 'cv', name), 'utf8');

/** 在 Node 环境安全加载 .tsx 导出的纯函数（mock React / CSS / 图标依赖） */
function loadTsxExports(name) {
  const src = readCv(name);
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id.endsWith('.css')) return {};
    if (id === 'react') {
      const React = {
        memo: (x) => x,
        createElement: () => null,
        useCallback: (fn) => fn,
        useEffect: () => {},
        useRef: (v) => ({ current: v }),
        useState: (v) => [v, () => {}],
      };
      return { __esModule: true, default: React, ...React };
    }
    if (id === 'react-dom') return { createPortal: (x) => x };
    if (id === 'lucide-react') return new Proxy({}, { get: () => () => null });
    if (id === 'sonner') return { toast: { error: () => {}, success: () => {}, message: () => {} } };
    return {};
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports;
}

function mkTopic(overrides) {
  return {
    key: 't1',
    kind: 'topic',
    number: 1,
    title: '测试话题',
    tone: 'idle',
    latest: '',
    latest_role: 'agent',
    updated_at: 1_800_000_000,
    ...overrides,
  };
}

function mkProject(overrides) {
  return {
    key: 'p1',
    title: '测试专项',
    status: '活跃',
    updated_at: 1_800_000_000,
    counts: { topics: 1 },
    ...overrides,
  };
}

test('UI-A3 看板拆栏：partitionBoardAsks 严格拆分「待拍板」与「报错停住」（含停住/护栏停住专项/B1 卡住）', () => {
  assert.equal(typeof SG.partitionBoardAsks, 'function');
  const asks = {
    waiting: [mkTopic({ key: 'w1', number: 11, title: '等你拍板', tone: 'waiting' })],
    stopped: [mkTopic({ key: 's1', number: 12, title: '执行报错', tone: 'stopped' })],
    stuck: [mkTopic({ key: 'k1', number: 13, title: '疑似卡住', tone: 'stuck' })],
    projects: [mkProject({ key: 'p_halt', title: '护栏暂停专项', status: '停住', status_reason: '超出预算' })],
  };

  const split = SG.partitionBoardAsks(asks);
  assert.deepEqual(split.decide.map((t) => t.key), ['w1']);
  assert.deepEqual(split.errorStopped.map((t) => t.key), ['s1']);
  assert.deepEqual(split.errorHalted.map((p) => p.key), ['p_halt']);
  assert.deepEqual(split.errorStuck.map((t) => t.key), ['k1']);
  assert.equal(split.decideCount, 1);
  assert.equal(split.errorCount, 3);
  assert.equal(split.hasDecide, true);
  assert.equal(split.hasError, true);

  // 透传 Covey 算好的 asks 计数时，待拍板对齐 waiting，报错停住对齐 stopped + stuck
  const aligned = SG.partitionBoardAsks(asks, { waiting: 2, stopped: 4, stuck: 1 });
  assert.equal(aligned.decideCount, 2);
  assert.equal(aligned.errorCount, 5);
});

test('UI-A3 看板拆栏：statusGroups 保持 act/running 兼容并同步输出 decide/error 分栏', () => {
  const w = mkTopic({ key: 'w1', number: 1, title: '待定话题', tone: 'waiting' });
  const s = mkTopic({ key: 's1', number: 2, title: '报错话题', tone: 'stopped', latest_failure: { title: '命令失败；重跑', actions: ['continue'] } });
  const k = mkTopic({ key: 'k1', number: 3, title: '卡住话题', tone: 'stuck', progress: { phase: '跑测试', maybe_stuck: true } });
  const r = mkTopic({ key: 'r1', number: 4, title: '运行中', tone: 'running', progress: { phase: '构建中' } });
  const p = mkProject({ key: 'p1', title: '停住专项', status_reason: '护栏停住' });
  const snap = { topics: [w, s, k, r], projects: [p], questions: [] };
  const groups = SG.statusGroups(
    { waiting: [w], stopped: [s], stuck: [k], projects: [p], proposals: [{ id: 'td1', headline: '归入专项', verb: '归入', at: 1_800_000_001 }] },
    snap,
    [r],
  );
  assert.equal(groups.act.length, 5);
  assert.equal(groups.running.length, 1);
  assert.ok(Array.isArray(groups.decide));
  assert.ok(Array.isArray(groups.error));
  assert.deepEqual(groups.decide.map((x) => x.key), ['w1', 'tidy:td1']);
  assert.deepEqual(groups.error.map((x) => x.key), ['s1', 'p:p1', 'k1']);
});

test('幕僚长待拍板单卡与 P2-2 护栏停住直链 /steward?id= 并标自定义称呼', () => {
  const swProj = mkProject({ key: 'sw1', title: '本周联调', is_steward: true, status: '停住', status_reason: '超出预算' });
  const srcTopic = mkTopic({ key: 't_src', number: 18, title: '原成员话题', project_key: 'p1', tone: 'waiting', state: '等你' });
  const swQ = {
    token: 'tok123456789abcd',
    topic_key: 't_src',
    turn_key: null,
    state: 'open',
    answer: null,
    asked_at: 1_800_000_010,
    questions: [{ id: '0', question: '是否发版？', options: [] }],
    steward: { id: 'sw1', name: '子房', project_key: 'p1', project_name: '迁移账单', lead: false, risk: '部署' },
  };
  const snap = { topics: [srcTopic], projects: [swProj], questions: [swQ], steward_name: '子房' };
  const groups = SG.statusGroups({ waiting: [srcTopic], stopped: [], stuck: [], projects: [swProj] }, snap, []);
  assert.equal(groups.decide.length, 1);
  assert.equal(groups.decide[0].title, '子房');
  assert.equal(groups.decide[0].to, '/steward?id=sw1');
  assert.match(groups.decide[0].sub, /高危确认.*迁移账单/u);
  assert.equal(groups.error.length, 1);
  assert.equal(groups.error[0].to, '/steward?id=sw1');
  assert.equal(groups.error[0].title, '本周联调 子房');
});

test('UI-A3 手机按钮收折：foldRecoverButtons 仅留唯一主按钮，其余收进更多弹层', () => {
  assert.equal(typeof SG.foldRecoverButtons, 'function');
  const buttons = [
    { key: 'diagnose', label: '看原因', primary: false },
    { key: 'continue', label: '检查并继续', primary: true },
    { key: 'switch_model', label: '换个模型', primary: false },
  ];
  const folded = SG.foldRecoverButtons(buttons);
  assert.equal(folded.main?.key, 'continue');
  assert.deepEqual(folded.rest.map((b) => b.key), ['diagnose', 'switch_model']);

  // 无 primary（例如排着自动重试）时取第一颗作为主操作按钮
  const noPri = SG.foldRecoverButtons([
    { key: 'retry', label: '现在重试', primary: false },
    { key: 'stop_auto_retry', label: '停止自动重试', primary: false },
  ]);
  assert.equal(noPri.main?.key, 'retry');
  assert.deepEqual(noPri.rest.map((b) => b.key), ['stop_auto_retry']);

  assert.deepEqual(SG.foldRecoverButtons([]), { main: null, rest: [] });
});

test('UI-A3 JumpRail：buildMarkPositions + activeIndexFromPositions 二分查找与线性 activeIndex 完全等价', () => {
  assert.equal(typeof JM.buildMarkPositions, 'function');
  assert.equal(typeof JM.activeIndexFromPositions, 'function');

  // 200 条含前段收起 null 的长对话
  const tops = Array.from({ length: 200 }, (_, i) => (i < 5 ? null : (i - 5) * 240));
  const { positions, monotonic } = JM.buildMarkPositions(tops);
  assert.equal(monotonic, true);
  assert.equal(positions.length, 195);

  const height = 195 * 240 + 400;
  for (const top of [0, 10, 500, 3200, 18900, 45000, height - 600, height - 602]) {
    const view = { top, client: 600, height };
    assert.equal(
      JM.activeIndexFromPositions(positions, tops.length, view),
      JM.activeIndex(tops, view),
      `mismatch at scrollTop=${top}`,
    );
  }

  // 非单调检测与空位置表兜底
  const nonMono = JM.buildMarkPositions([100, 400, 200]);
  assert.equal(nonMono.monotonic, false);
  assert.equal(JM.activeIndexFromPositions([], 10, { top: 0, client: 600, height: 1200 }), 9);
});

test('UI-A3 JumpRail：pickIndex 滞回防抖、stableTickLength 防波浪跳动与显示/越界守卫', () => {
  assert.equal(typeof JM.pickIndex, 'function');
  assert.equal(typeof JM.stableTickLength, 'function');
  assert.equal(typeof JM.shouldShowJumpRail, 'function');
  assert.equal(typeof JM.isPointInsideRect, 'function');

  // 间距 g=10，prev=2 区间为 [20, 30)，STICK=3 -> [17, 33) 内手抖不切
  assert.equal(JM.pickIndex(18, 10, 10, 2), 2);
  assert.equal(JM.pickIndex(31, 10, 10, 2), 2);
  assert.equal(JM.pickIndex(16, 10, 10, 2), 1);
  assert.equal(JM.pickIndex(34, 10, 10, 2), 3);
  assert.equal(JM.pickIndex(25, 10, 10, null), 2);

  // stableTickLength 仅拉长 active 和 hover，不拉长邻近项
  assert.equal(JM.stableTickLength(5, 0, 5), JM.LEN.active);
  assert.equal(JM.stableTickLength(6, 0, 5), JM.LEN.base);
  assert.equal(JM.stableTickLength(4, 0, 5), JM.LEN.base);
  assert.equal(JM.stableTickLength(2, 2, 5), JM.LEN.active);

  // 短对话或过窄容器隐藏刻度条
  assert.equal(JM.shouldShowJumpRail(1, { scrollHeight: 2000, clientHeight: 600, clientWidth: 1000 }), false);
  assert.equal(JM.shouldShowJumpRail(5, { scrollHeight: 620, clientHeight: 600, clientWidth: 1000 }), false);
  assert.equal(JM.shouldShowJumpRail(5, { scrollHeight: 2000, clientHeight: 600, clientWidth: 500 }), false);
  assert.equal(JM.shouldShowJumpRail(5, { scrollHeight: 2000, clientHeight: 600, clientWidth: 900 }), true);

  // 越界检测
  const rect = { left: 6, right: 40, top: 100, bottom: 300 };
  assert.equal(JM.isPointInsideRect(20, 150, rect), true);
  assert.equal(JM.isPointInsideRect(45, 150, rect), false);
});

test('UI-A3 表格顶栏：TSV 导出（单元格换行/<br>/制表符规范）与行列计数准确', () => {
  const { formatTableTsv, measureTableSize, formatTableMeta, extractTableTsv } = loadTsxExports('MdTable.tsx');
  assert.equal(typeof formatTableTsv, 'function');
  assert.equal(typeof measureTableSize, 'function');
  assert.equal(typeof formatTableMeta, 'function');
  assert.equal(typeof extractTableTsv, 'function');

  const tsv = formatTableTsv([
    ['指标\n说明', '优化前\t短连接', '优化后'],
    ['  首包耗时  ', '120ms\r\n(p90)', '45ms'],
    ['吞吐', '100', '280'],
  ]);
  assert.equal(tsv, '指标 说明\t优化前 短连接\t优化后\n首包耗时\t120ms (p90)\t45ms\n吞吐\t100\t280');
  assert.equal(formatTableTsv([]), '');

  // 模拟 DOM table（含 thead + tbody + colSpan + <br> 渲染后的 innerText）
  const fakeTable = {
    tBodies: [{ rows: [
      { cells: [{ innerText: '首包耗时', colSpan: 1 }, { innerText: '120ms\n(p90)', colSpan: 2 }] },
      { cells: [{ innerText: '吞吐', colSpan: 1 }, { innerText: '100', colSpan: 1 }, { innerText: '280', colSpan: 1 }] },
    ] }],
    tHead: { rows: [{ cells: [{ innerText: '指标', colSpan: 1 }, { innerText: '优化前', colSpan: 1 }, { innerText: '优化后', colSpan: 1 }] }] },
    rows: [
      { cells: [{ innerText: '指标', colSpan: 1 }, { innerText: '优化前', colSpan: 1 }, { innerText: '优化后', colSpan: 1 }] },
      { cells: [{ innerText: '首包耗时', colSpan: 1 }, { innerText: '120ms\n(p90)', colSpan: 2 }] },
      { cells: [{ innerText: '吞吐', colSpan: 1 }, { innerText: '100', colSpan: 1 }, { innerText: '280', colSpan: 1 }] },
    ],
  };
  const size = measureTableSize(fakeTable);
  assert.deepEqual(size, { rows: 2, cols: 3 });
  assert.equal(formatTableMeta(size), '2 行 × 3 列');
  assert.equal(formatTableMeta(null), '表格');
  assert.equal(extractTableTsv(fakeTable), '指标\t优化前\t优化后\n首包耗时\t120ms (p90)\n吞吐\t100\t280');
});

test('UI-A3 源码与必保定制护栏：拆栏/收折/二分定位/表格顶栏接线到位，且保住 B1、UP-04、T292、T304', () => {
  const board = readCv('Board.tsx');
  assert.match(board, /data-testid="board-decide-section"/u);
  assert.match(board, /data-testid="board-stopped-section"/u);
  assert.match(board, /fold=\{!desktop\}/u);
  assert.match(board, /<BoardStuckLook/u);
  assert.match(board, /formatFailureSummary\(f\)/u);
  assert.match(board, /!p\.expired/u);

  const recoverBits = readCv('RecoverBits.tsx');
  assert.match(recoverBits, /fold\?: boolean/u);
  assert.match(recoverBits, /useOutboxOp\(`recover:\$\{topicKey\}`\)/u);
  assert.match(recoverBits, /createPortal\(/u);
  assert.match(recoverBits, /<Sheet/u);

  const jumpRail = readCv('JumpRail.tsx');
  assert.match(jumpRail, /activeIndexFromPositions/u);
  assert.match(jumpRail, /setHeld/u);
  assert.match(jumpRail, /clearPreview/u);
  assert.match(jumpRail, /stableTickLength/u);

  const mdTable = readCv('MdTable.tsx');
  assert.match(mdTable, /data-testid="md-table-bar"/u);
  assert.match(mdTable, /data-testid="md-table-count"/u);
  assert.match(mdTable, /data-testid="md-table-copy"/u);
  assert.match(mdTable, /data-testid="md-table-zoom"/u);

  const tableCss = readCv('table.css');
  assert.match(tableCss, /:first-child[^{]*\{[^}]*min-width:4\.5em/u);
  assert.match(tableCss, /\.cv \.mdt-bar\{/u);
  // T292 护栏
  assert.match(tableCss, /\.cv \.mdt :is\(td,th\) code,\.cv \.mdt-body :is\(td,th\) code\{[^}]*display:inline-block[^}]*max-width:100%[^}]*overflow-wrap:anywhere/u);
});
