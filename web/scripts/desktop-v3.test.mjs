// 桌面暖石 v3 与房间合并、输入对称、预览标签单测。跑：node --import ./scripts/alias.mjs --test scripts/desktop-v3.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as FP from '../client/src/data/feedPage.ts';
import * as R from '../client/src/cv/room.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';
import * as HF from '../client/src/cv/headFold.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');

const mkTurn = (topic_key, seq, role, status = 'done', extra = {}) => ({
  key: `${topic_key}:${seq}`,
  seq,
  role,
  status,
  body: `${topic_key}-${seq}`,
  job_id: null,
  started_at: seq * 10,
  ended_at: status === 'running' ? null : seq * 10 + 5,
  artifacts: [],
  topic_key,
  ...extra,
});

test('房间增量合并：消费 last_seq / last_seqs / deleted 与 job_id，全量首刷清退旧 running 与 IDB 残留', () => {
  const prev = {
    butler_key: 'b',
    outbox: [],
    turns: [
      mkTurn('b', 1, 'owner'),
      mkTurn('b', 2, 'agent', 'running', { job_id: 'job-1' }),
      mkTurn('lead1', 3, 'agent', 'running', { job_id: 'job-old' }),
      mkTurn('lead1', 4, 'agent', 'done'),
      mkTurn('t9', 5, 'agent', 'done'),
    ],
  };

  // 1. 增量响应带 deleted + last_seqs + 已完结 job-1：删除条目、按轨剪除超界、清退已完结同 job_id 的旧 running
  const inc = FP.mergeRoomInc(prev, {
    butler_key: 'b',
    outbox: [],
    turns: [
      mkTurn('b', 2, 'agent', 'done', { job_id: 'job-1' }),
    ],
    deleted: [{ type: 'turn', key: 't9:5', ver: 2 }],
    last_seqs: { lead1: 3 },
  });
  assert.deepEqual(inc.turns.map((t) => `${t.key}:${t.status}`), ['b:1:done', 'b:2:done', 'lead1:3:running']);

  // 2. 同 topic_key 出现两条 running（不同 seq）：只保留最新那条，杜绝双在跑卡
  const deduped = FP.dedupeRoomRunning([
    mkTurn('lead1', 10, 'agent', 'running', { job_id: 'j1' }),
    mkTurn('lead1', 11, 'agent', 'running', { job_id: 'j2' }),
  ]);
  assert.deepEqual(deduped.map((t) => t.key), ['lead1:11']);

  // 3. 全量首刷（opts.full=true）清退不在最新响应中的旧 running 残留
  const fullRefreshed = FP.mergeRoomInc(
    {
      butler_key: 'b',
      outbox: [],
      turns: [
        mkTurn('b', 1, 'owner'),
        mkTurn('lead1', 3, 'agent', 'running', { job_id: 'stale-idb-job' }),
      ],
    },
    {
      butler_key: 'b',
      outbox: [],
      turns: [mkTurn('b', 1, 'owner'), mkTurn('lead1', 4, 'agent', 'done')],
      last_seq: 4,
    },
    { full: true },
  );
  assert.deepEqual(fullRefreshed.turns.map((t) => `${t.key}:${t.status}`), ['b:1:done', 'lead1:4:done']);

  // 4. useRoomTurns 首次线上取数以 full 替换冷启 IDB 缓存
  const hooks = read('hooks/use-turns.ts');
  assert.match(hooks, /fetchedRooms/u);
  assert.match(hooks, /mergeRoomInc\(/u);
});

test('专项负责人页在跑卡锚定在子话题交回和用户最新插话下方，且清空陈旧 answer_key', () => {
  const snap = {
    butler_key: 'b',
    synced_at: null,
    projects: [
      { key: 'p1', title: '产品打磨', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead1', started_at: 10, topic_keys: ['t1'], memory: [], library: [], updated_at: 500, counts: { topics: 1, waiting: 0, running: 1 } },
    ],
    topics: [
      { key: 't1', number: 101, title: '子话题', kind: 'topic', project_key: 'p1', state: '做完', unseen: false, updated_at: 400 },
    ],
    questions: [],
  };
  const turns = [
    mkTurn('lead1', 1, 'owner', 'done', { started_at: 100, ended_at: 101, answer_key: 'lead1:2' }),
    mkTurn('lead1', 2, 'agent', 'running', { started_at: 102, ended_at: null }),
    mkTurn('t1', 3, 'agent', 'done', { started_at: 200, ended_at: 210, relayed_at: 220 }),
    mkTurn('lead1', 4, 'owner', 'done', { started_at: 250, ended_at: 251 }),
  ];
  const all = R.buildRoom({ turns, outbox: [], snap, butler: 'b' });
  const mine = R.onlyLead(all, 'lead1', 'p1', snap, 'b');
  assert.equal(mine.at(-1)?.key, 'lead1:2', '在跑负责人卡应锚定在子话题交回和最新插话之后');
  const earlierOwner = mine.find((r) => r.key === 'lead1:1');
  assert.equal(earlierOwner?.answer_key, '', '旧主人发言指向被后置的在跑卡时须清掉 answer_key');
});

test('管家页与看板原地展开负责人实时过程卡（不重建 DOM），长步骤展开平滑露出', () => {
  const act = read('cv/ActRow.tsx');
  assert.match(act, /const \[everOpen, setEverOpen\]/u);
  assert.match(act, /hidden=\{!open\}/u);
  assert.match(act, /data-testid=\{running && !isRelay \? 'act-lead-live-panel' : undefined\}/u);

  const board = read('cv/Board.tsx');
  assert.match(board, /const BoardLeadLivePanel/u);
  assert.match(board, /<Fold\s+open=\{open\}/u, '看板负责人实时过程卡须接入平滑 Fold 折叠');
  assert.match(board, /data-testid="board-lead-live-panel"/u);
  assert.match(board, /data-testid="board-lead-process-toggle"/u);

  const wf = read('cv/Waterfall.tsx');
  assert.match(wf, /const revealExpandedSmooth = useCallback/u);
});

test('运行态输入对称、插话引擎排队入口恢复、负责人零 @、活跃优先 @ 弹窗与已结专项只读重开', () => {
  const comp = read('cv/Composer.tsx');
  assert.match(comp, /data-testid="desktop-composer-dock"/u);
  assert.match(comp, /is-subtle/u);
  assert.match(comp, /is-solid/u);
  assert.doesNotMatch(comp, /className="stopb[^"]*"[\s\S]{0,160}<span>停掉<\/span>/u);

  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /const canQueueAction: boolean = canQueueSend && running && !stopping && !autoQueue;/u);
  assert.match(conv, /const canQueueDelivery: boolean = canQueueSend && \(running \|\| stopping \|\| queuedNow \|\| queuedJobs\.length > 0\);/u);

  const route = read('cv/useConvRoute.tsx');
  assert.match(route, /onTrigger: canPick\s*\?/u);
  assert.match(route, /keys: canPick \? pickerKeys : undefined/u);

  const proj = read('cv/ProjectPage.tsx');
  assert.match(proj, /data-testid="project-ended-readonly-bar"/u);
  assert.match(proj, /data-testid="project-reopen-btn"/u);
  assert.match(proj, /重新打开专项/u);
});

test('临时预览标签纯函数与 Option+W 快捷键在输入框和组字态严格豁免', () => {
  const t1 = { type: 'topic', key: 't1' };
  const t2 = { type: 'topic', key: 't2' };
  const t3 = { type: 'topic', key: 't3' };

  // 单击侧栏替换唯一预览签，不扰动已有常驻签
  let tabs = WT.openPermanentTab([], t1);
  tabs = WT.openPreviewTab(tabs, t2);
  assert.deepEqual(tabs, [{ type: 'topic', key: 't1' }, { type: 'topic', key: 't2', preview: true }]);

  tabs = WT.openPreviewTab(tabs, t3);
  assert.deepEqual(tabs, [{ type: 'topic', key: 't1' }, { type: 'topic', key: 't3', preview: true }]);

  // 再次单击已常驻的 t1 不会把它降级为预览签
  const kept = WT.openPreviewTab(tabs, t1);
  assert.deepEqual(kept, tabs);

  // 滚动 / 点击 / 输入转正：原地去掉 preview 标记
  const promoted = WT.promotePreviewTab(tabs, t3);
  assert.deepEqual(promoted, [{ type: 'topic', key: 't1' }, { type: 'topic', key: 't3' }]);
  assert.equal(WT.promotePreviewTab(promoted, t3), promoted, '已常驻签返回原引用');

  // 预览签与常驻签关闭均直接从所在分组移除，当前签被关时切到相邻签；关光回看板
  const group = (list, active) => ({ version: 2, root: { type: 'leaf', id: 'g1', tabs: list, activeTabId: active }, focusedGroupId: 'g1', maximizedGroupId: null, flashGroupId: null, flashSeq: 0 });
  const closedPreview = SL.closeTabPure(group(tabs, 'topic:t3'), 'topic:t3');
  assert.deepEqual(closedPreview.root.tabs, [{ type: 'topic', key: 't1' }]);
  assert.equal(SL.paneTargetPath(SL.focusedPaneOf(closedPreview).target), '/topics/t1');
  const closedPermanent = SL.closeTabPure(group(promoted, 'topic:t1'), 'topic:t1');
  assert.deepEqual(closedPermanent.root.tabs, [{ type: 'topic', key: 't3' }]);
  assert.equal(SL.paneTargetPath(SL.focusedPaneOf(closedPermanent).target), '/topics/t3');
  assert.equal(SL.paneTargetPath(SL.focusedPaneOf(SL.closeTabPure(closedPermanent, 'topic:t3')).target), '/', '关光全站最后一个标签回看板');

  // Option/Alt + W：非组字态无论焦点是否在输入框都关闭当前工作签；其余 Option 组合与组字态/看板页保持豁免
  const optW = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  assert.deepEqual(WT.matchTabShortcut(optW, promoted, 'topic:t3', true, false), { type: 'close', tab: { type: 'topic', key: 't3' } });
  assert.deepEqual(WT.matchTabShortcut(optW, promoted, 'topic:t3', true, true), { type: 'close', tab: { type: 'topic', key: 't3' } }, '输入框聚焦时 Option+W 同样直接关闭当前工作签');
  assert.deepEqual(WT.matchTabShortcut({ key: 'w', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, promoted, 'topic:t3', false, true), { type: 'close', tab: { type: 'topic', key: 't3' } }, 'Win/Linux Alt+W 在输入框聚焦时同样关闭');
  assert.equal(WT.matchTabShortcut({ key: '¡', code: 'Digit1', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, promoted, 'topic:t3', true, true), null, '输入框聚焦时 Option+数字 仍保持豁免');
  assert.equal(WT.matchTabShortcut({ key: '“', code: 'BracketLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, promoted, 'topic:t3', true, true), null, '输入框聚焦时 Option+[ 仍保持豁免');
  assert.equal(WT.matchTabShortcut({ ...optW, isComposing: true }, promoted, 'topic:t3', true, false), null, '组字态必须豁免');
  assert.equal(WT.matchTabShortcut({ key: 'Process', code: '', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, promoted, 'topic:t3', true, false), null, '无物理键码的 keyCode 229 必须豁免');
  assert.deepEqual(WT.matchTabShortcut({ key: 'Process', code: 'KeyW', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false }, promoted, 'topic:t3', true, true), { type: 'close', tab: { type: 'topic', key: 't3' } }, '中文输入法空闲态 keyCode 229 + 物理 KeyW 应正常关闭当前工作签');
  assert.deepEqual(WT.matchTabShortcut({ key: 'w', code: 'KeyW', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false }, promoted, 'topic:t3', true, true), { type: 'close', tab: { type: 'topic', key: 't3' } }, 'macOS 输入框聚焦时 Control+W 同样直接关闭当前工作签');
  assert.equal(WT.matchTabShortcut({ key: 'w', code: 'KeyW', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false }, promoted, 'topic:t3', false, false), null, '非 macOS 的 Ctrl+W 放行给浏览器原生关标签');
  assert.equal(WT.matchTabShortcut(optW, promoted, '', true, false), null, '停在看板页时 Option+W 不关闭任何工作签');

  // 窗格标签栏双击标签与 VS Code 一致：预览签转为常驻签，不再双击关闭（关闭走 ×、中键、右键菜单或 ⌥W）；Shell 保持监听滚动 >40px / 点击 / 输入自动转正
  const bar = read('cv/PaneTabBar.tsx');
  const dblMatch = bar.match(/const onDoubleClickTab = \(tb: WorkTab, e: React\.MouseEvent\): void => \{[\s\S]*?\n\s*\};/u);
  assert.ok(dblMatch, 'PaneTabBar 应定义 onDoubleClickTab');
  assert.match(dblMatch[0], /e\.preventDefault\(\);/u);
  assert.match(dblMatch[0], /e\.stopPropagation\(\);/u);
  assert.match(dblMatch[0], /promoteWorkTab\(tb\);/u, '双击标签转正');
  assert.doesNotMatch(dblMatch[0], /closeTabSynced|closePaneTab/u, '双击标签不得关闭标签');
  assert.doesNotMatch(bar, /双击关闭|双击保留/u, '顶栏悬停提示不得再写双击关闭');
  assert.match(bar, /预览中 · 双击保持打开/u);
  assert.doesNotMatch(bar, /data-testid="wt-shortcut-hint"/u);
  const sh = read('cv/Shell.tsx');
  assert.match(sh, /createPreviewScrollTracker\(40, 800\)/u);
  assert.match(sh, /const onPointerDown = \(e: Event\): void => \{[\s\S]*?promoteActivePreview\(loc\.pathname\)/u);
  assert.match(sh, /const onInput = \(e: Event\): void => \{[\s\S]*?promoteActivePreview\(loc\.pathname\)/u);
  assert.match(sh, /const onKeyDown = \(e: KeyboardEvent\): void => \{[\s\S]*?promoteActivePreview\(loc\.pathname\)/u);
});

test('desktop-v4.css / chat-v4.css / board-v4.css 合规守卫：100% 进 @layer、零裸 hex、零禁用变量、含容器双栏与 960px 水印局部避让', () => {
  for (const rel of ['cv/desktop-v4.css', 'cv/board-v4.css', 'cv/chat-v4.css']) {
    const css = read(rel);
    const root = postcss.parse(css);
    const topNodes = root.nodes.filter((n) => n.type !== 'comment');
    assert.ok(topNodes.length >= 1, `${rel} 不应为空`);
    for (const node of topNodes) {
      assert.equal(node.type, 'atrule', `${rel} 顶层规则须全部进 @layer 或 @media`);
      assert.ok(['layer', 'media', 'keyframes'].includes(node.name), `${rel} 顶层出现未进层规则 @${node.name}`);
    }
    const stripped = css.replace(/\/\*[\s\S]*?\*\//gu, '');
    assert.doesNotMatch(stripped, /#[0-9a-fA-F]{3,8}\b/u, `${rel} 不得含裸 hex 色值`);
    assert.doesNotMatch(stripped, /--badge-lift|--badge-safe/u, `${rel} 不得使用已废弃的 badge-lift 变量`);
  }
  const dStripped = read('cv/desktop-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  const bStripped = read('cv/board-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  const cStripped = read('cv/chat-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(bStripped, /@container main \(min-width: 940px\)/u);
  assert.match(dStripped + bStripped, /@container main \(max-width: 960px\)/u);
  assert.match(dStripped, /border-bottom:\s*1px dashed var\(--ui-brand-ink\)/u);
  assert.match(cStripped, /max-height:\s*min\(320px,\s*45dvh\)/u);
  assert.match(cStripped, /\.cv:not\(\.m\)\s+\.conv\s*>\s*\.d-comp-dock\s*\{[^}]*max-height:\s*calc\(100%\s*-\s*44px\)/u);
  assert.match(cStripped, /\.cv:not\(\.m\)\s+\.d-comp-dock\s+\.composer\s*\{[^}]*max-height:\s*none/u);
});

test('桌面方案 B 极简通纸双色两档表面、通底窗格头、20px 悬浮输入卡与全量对比度守卫', () => {
  const tokensRoot = postcss.parse(read('cv/tokens.css'));
  const collect = (selector) => {
    const out = {};
    tokensRoot.walkRules(selector, (rule) => {
      rule.walkDecls((decl) => {
        out[decl.prop] = decl.value.trim();
      });
    });
    return out;
  };
  const rootTk = collect(':root');
  assert.equal(rootTk['--r-sheet'], '12px', '桌面主舞台通纸圆角应为 12px');
  assert.equal(rootTk['--r-composer'], '20px', '桌面悬浮输入卡圆角应为 20px');

  const dark = collect('.cv');
  const light = collect('.cv.light');

  const hexRgb = (hex) => {
    const m = /^#([0-9a-fA-F]{6})$/u.exec(hex);
    assert.ok(m, `期望 6 位十六进制颜色，实际为 ${hex}`);
    return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
  };
  const lum = (rgb) => {
    const ch = (v) => {
      const n = v / 255;
      return n <= 0.03928 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2]);
  };
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };

  for (const [label, tk] of [['深色', dark], ['浅色', light]]) {
    for (const key of [
      '--d-shell-bg',
      '--d-paper-bg',
      '--d-paper-line',
      '--d-paper-shadow',
      '--d-comp-bg',
      '--d-comp-line',
      '--d-comp-focus-line',
      '--d-comp-shadow',
      '--d-comp-focus-shadow',
      '--d-ask-bg',
      '--d-ask-line',
      '--wt-bar-bg',
      '--wt-bar-line',
      '--wt-tab-on-bg',
      '--wt-tab-on-line',
      '--wt-tab-on-shadow',
      '--wt-tab-pane-bg',
      '--wt-tab-pane-line',
      '--wt-tab-pane-ink',
      '--wt-tab-idle-ink',
      '--wt-tab-hover-bg',
      '--wt-sep',
      '--seg-track-bg',
      '--seg-on-line',
    ]) {
      assert.ok(tk[key], `${label}主题缺少令牌 ${key}`);
    }
    assert.equal(tk['--wt-sw-bg'], undefined, `${label}主题不得保留废弃的 --wt-sw-bg 令牌`);
    assert.equal(tk['--pane-idx-bg'], undefined, `${label}主题不得保留废弃的 --pane-idx-bg 令牌`);

    const shellRgb = hexRgb(tk['--d-shell-bg']);
    const paperRgb = hexRgb(tk['--d-paper-bg']);
    const compRgb = hexRgb(tk['--d-comp-bg']);
    const barRgb = hexRgb(tk['--wt-bar-bg']);
    const paneTabRgb = hexRgb(tk['--wt-tab-pane-bg']);
    const onTabRgb = hexRgb(tk['--wt-tab-on-bg']);

    assert.equal(tk['--wt-bar-bg'], tk['--d-shell-bg'], `${label}顶栏与外托盘应同底消补丁`);
    assert.ok(lum(paperRgb) > lum(shellRgb) && lum(compRgb) >= lum(paperRgb), `${label}桌面表面应按 L0 托盘 < L1 通纸 <= L2 输入浮卡单调递进`);
    assert.ok(lum(onTabRgb) >= lum(paneTabRgb) && lum(paneTabRgb) > lum(barRgb), `${label}顶栏标签应按 激活签 >= 副窗格签 > 托盘底 逐级抬升`);

    assert.ok(ratio(hexRgb(tk['--ink']), paperRgb) >= 12, `${label}大通纸正文对比度不足`);
    assert.ok(ratio(hexRgb(tk['--ink']), compRgb) >= 12, `${label}悬浮输入卡正文对比度不足`);
    assert.ok(ratio(hexRgb(tk['--ink']), onTabRgb) >= 7, `${label}激活签文字对比度不足`);
    assert.ok(ratio(hexRgb(tk['--wt-tab-pane-ink']), paneTabRgb) >= 7, `${label}在屏副窗格签文字对比度不足`);
    assert.ok(ratio(hexRgb(tk['--wt-tab-idle-ink']), barRgb) >= 4.5, `${label}后台签文字相对托盘底对比度不足 AA`);
  }

  const dcss = read('cv/desktop-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  const ccss = read('cv/chat-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(dcss, /\.ptb\s*\{[^}]*background:\s*var\(--ui-page\)/u);
  assert.match(dcss, /\.wt-tab\.on\s*\{[^}]*background:\s*var\(--ui-surface\)[^}]*box-shadow:\s*var\(--ui-shadow-btn\)/u);
  assert.match(dcss, /\.tabs a\.on\s*\{[^}]*background:\s*var\(--ui-surface\)[^}]*box-shadow:\s*var\(--ui-shadow-btn\)/u);
  assert.match(ccss, /\.d-comp-dock \.composer\s*\{[^}]*border-radius:\s*var\(--ui-r-capsule\)[^}]*background:\s*var\(--ui-surface\)[^}]*box-shadow:\s*var\(--ui-shadow-card\)/u, '桌面输入卡须为大圆角柔影浮卡');
  assert.match(ccss, /\.d-comp-dock \.composer:focus-within\s*\{[^}]*box-shadow:\s*var\(--ui-shadow-raised\)/u, '聚焦输入卡须带清晰抬升阴影');

  const spcss = read('cv/split-pane.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(spcss, /\.cv:not\(\.m\)\s+\.ws-body\s*\{[^}]*gap:\s*0;[^}]*padding:\s*0;/u, '桌面主内容容器须零内边距零间隙以防内圈灰缝回潮');
  assert.match(spcss, /\.sp-stage\s*\{[^}]*margin:\s*0;[^}]*border-radius:\s*0;[^}]*border:\s*0;[^}]*background:\s*var\(--d-paper-bg\);[^}]*box-shadow:\s*none;/u, '桌面主舞台须贴边铺满且无外圆角与外浮卡阴影');
  assert.match(dcss, /\.cv:not\(\.m\)\s+\.main\s*\{[^}]*margin:\s*0;[^}]*border-radius:\s*0;[^}]*box-shadow:\s*none;/u, '桌面主区须上右下贴边铺满');
  assert.match(dcss, /\.cv:not\(\.m\)\s+\.st-main\s*\{[^}]*margin:\s*0;[^}]*border-radius:\s*0;[^}]*background:\s*var\(--ui-surface\);[^}]*box-shadow:\s*none;/u, '桌面设置主区须上右下贴边铺满');
  assert.match(dcss, /\.cv:not\(\.m\)\s+\.st-rail\s*\{[^}]*border-right:\s*1px solid var\(--ui-line\);/u, '设置左栏与设置主区须保留 1px 细分割线');

  const convcss = read('cv/conversation-c.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(convcss, /\.cv:not\(\.m\)\s+\.conv\.conv-room\s+\.feed\s+\.msg\s*\{[^}]*background:\s*transparent/u, '桌面房间消息流须采用去外框极简通纸排版');

  const actcss = read('cv/act.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(actcss, /\.cv:not\(\.m\)\s+\.act-ask\s*\{[^}]*background:\s*var\(--ui-warn-tint\)/u, '桌面待办条须使用淡暖琥珀轻胶囊底色');
});

test('对话顶部自动续载阈值、桌面/手机分层批量与话题页去大卡轻提示带守卫', async () => {
  const TS = await import('../client/src/cv/topicSlot.ts');
  const wbSrc = read('api/workbench.ts');
  const fwSrc = read('cv/useFeedWindow.ts');

  assert.match(wbSrc, /export const ROOM_FIRST = 40;/u);
  assert.match(wbSrc, /export const ROOM_FIRST_PHONE = 40;/u);
  assert.match(wbSrc, /export const ROOM_PAGE = 100;/u);
  assert.match(wbSrc, /export const ROOM_PAGE_PHONE = 40;/u);
  assert.match(wbSrc, /export const TURNS_FIRST = 60;/u);
  assert.match(wbSrc, /export const TURNS_FIRST_PHONE = 30;/u);
  assert.match(wbSrc, /export const TURNS_PAGE = 80;/u);
  assert.match(wbSrc, /export const TURNS_PAGE_PHONE = 40;/u);
  assert.match(fwSrc, /export const FEED_WINDOW = 24;/u);
  assert.match(fwSrc, /export const FEED_WINDOW_PHONE = 8;/u);
  assert.equal(TS.AUTO_LOAD_TOP_PX, 280);

  const base = {
    paneActive: true,
    hold: false,
    loaded: true,
    restored: true,
    canEarlier: true,
    fetchingOlder: false,
    olderError: false,
    scrollTop: 200,
    clientHeight: 720,
    autoChain: 0,
    hasPendingJump: false,
  };
  assert.equal(TS.shouldAutoLoadOlder(base), true);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, scrollTop: 280 }), true);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, scrollTop: 281 }), false);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, restored: false }), false);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, fetchingOlder: true }), false);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, olderError: true }), false);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, hasPendingJump: true }), false);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, autoChain: TS.AUTO_CHAIN_MAX }), false);

  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /hasOlder:\s*hasOlder\(rq\.data\)/u);
  assert.match(conv, /data-testid="feed-older-loading"/u);
  assert.match(conv, /data-testid="feed-older-error"/u);

  const topicPage = read('cv/TopicPage.tsx');
  assert.doesNotMatch(topicPage, /className="a-ovlead"/u, '话题页不再用带内边距的 .a-ovlead 包装导致空态占位');
  assert.match(topicPage, /composerLead=\{!hold \? <TopicAutoWakeBar topic=\{t\} \/> : undefined\}/u, '活跃自动拉起与后台守候固定停靠在输入框上方');
  assert.match(topicPage, /<TopicWakeHeadChip topic=\{t\} \/>/u, '话题页头状态旁轻呼应挂起守候');
  const ov = read('cv/TopicOverview.tsx');
  assert.doesNotMatch(ov, /ov2-band|ov2-goal/u);
  assert.match(ov, /if \(!t \|\| !hasDrafts\) return null;/u);
  assert.match(ov, /data-testid="topic-wait-strip"/u);
  assert.match(ov, /data-testid="topic-drawer-goal"/u);
  const wakeBar = read('cv/TopicAutoWakeBar.tsx');
  assert.match(wakeBar, /data-testid="topic-auto-wake-bar"/u);
  assert.match(wakeBar, /data-testid="turn-auto-wake"/u);
});

test('跨层话题配色守卫（方案 A v2 降饱和轻彩 --ui-tid-* + 12 色 WCAG AA）与侧栏交互守卫', async () => {
  const { TOPIC_COLORS } = await import('../client/src/cv/look.gen.ts');
  const dcssRaw = read('cv/desktop-v4.css');
  const dcss = dcssRaw.replace(/\/\*[\s\S]*?\*\//gu, '');
  const tokensRoot = postcss.parse(read('cv/tokens.css'));

  const collectTokens = (selector) => {
    const out = {};
    tokensRoot.walkRules(selector, (rule) => {
      rule.walkDecls((decl) => {
        out[decl.prop] = decl.value.trim();
      });
    });
    return out;
  };
  const darkTk = collectTokens('.cv');
  const lightTk = collectTokens('.cv.light');

  const hexRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const lum = (rgb) => {
    const ch = (v) => {
      const n = v / 255;
      return n <= 0.03928 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2]);
  };
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };

  for (let i = 0; i < TOPIC_COLORS.length; i += 1) {
    const rDark = ratio(hexRgb(darkTk[`--ui-tid-${i}-fg`]), hexRgb(darkTk[`--ui-tid-${i}-bg`]));
    assert.ok(rDark >= 4.5, `深色轻彩 T 号 #${i} 对比度 ${rDark.toFixed(2)} < 4.5`);
    const rLight = ratio(hexRgb(lightTk[`--ui-tid-${i}-fg`]), hexRgb(lightTk[`--ui-tid-${i}-bg`]));
    assert.ok(rLight >= 4.5, `浅色轻彩 T 号 #${i} 对比度 ${rLight.toFixed(2)} < 4.5`);
  }

  // 3. 侧栏与工作标签栏轻彩 T 号及交互对齐守卫：全宽侧栏、顶签栏与分屏窗格头均复用同源 TopicBadge 轻彩胶囊
  const side = read('cv/Sidebar.tsx');
  assert.match(side, /className="a-st-rail"/u, 'TopicLogo 须渲染固定 12px 状态轨道 .a-st-rail');
  const topicLogoBlock = side.slice(side.indexOf('const TopicLogo:'), side.indexOf('const LogoSpace:'));
  assert.match(topicLogoBlock, /<TopicBadge\s+number=\{n\}\s*\/>/u, 'TopicLogo 全宽与收起态均须渲染 TopicBadge 轻彩 T 号胶囊');
  assert.doesNotMatch(topicLogoBlock, /mini\s*\?\s*<TopicBadge/u, '全宽侧栏不得隐藏 TopicBadge');
  assert.match(dcss, /\.a-side\s+\.a-tlogo\s+\.a-tbadge\s*\{[^}]*height:\s*18px/u, '全宽侧栏轻彩 T 号胶囊须保持 18px 紧凑尺寸');
  assert.doesNotMatch(dcss, /\.a-side\s+\.a-tlogo\s+\.a-tbadge\s*\{[^}]*(?:color|background)\s*:/u, '侧栏轻彩 T 号胶囊不得覆写 badge.css 的降饱和轻彩底字');

  const wtBar = read('cv/PaneTabBar.tsx');
  assert.match(wtBar, /<TopicBadge\s+number=\{t\.number\}\s+className="wt-code"\s*\/>/u, '窗格标签栏话题签须复用 TopicBadge 降饱和轻彩 T 号');
  assert.doesNotMatch(wtBar, /<span\s+className="wt-code">/u, '窗格标签栏不得退回纯灰字 span.wt-code');
  const wtCodeRule = dcss.match(/\.cv:not\(\.m\)\s+\.wt-code\s*\{[^}]*\}/u);
  assert.ok(wtCodeRule, 'desktop-v4.css 须保留 .wt-code 紧凑尺寸规则');
  assert.match(wtCodeRule[0], /height:\s*18px/u, '标签栏轻彩 T 号胶囊高度须紧凑控制在 18px');
  assert.doesNotMatch(wtCodeRule[0], /(?:color|background)\s*:/u, '标签栏 .wt-code 不得把轻彩 T 号覆写成纯灰字或洗底');

  const splitCss = read('cv/split-pane.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.doesNotMatch(splitCss, /\.sp-hd\b|\.wt-pidx\b|\.sp-idx\b|\.side-pane-idx\b|\.sp-sw\b/u, 'split-pane.css 不得残留旧窗格头、1..4 序号或四格切换器规则');
  const splitChrome = read('cv/SplitChrome.tsx');
  assert.doesNotMatch(splitChrome, /SplitPaneHeader/u, 'SplitChrome.tsx 不得残留旧 36px SplitPaneHeader');
  const chatCss = read('cv/chat-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.doesNotMatch(chatCss, /\.cv\s+\.msg\s+\.who\s+span\s*\{/u, '消息头次文字样式不得用宽泛 span 覆写发言人 .a-tbadge 字色');
  assert.match(side, /data-testid="side-pin-mark"/u, '已置顶话题行须在时间左侧渲染柔和置顶微标');
  assert.doesNotMatch(side, /side-rename-btn|side-project-rename-btn/u, '侧栏不得再渲染悬停铅笔按钮');
  assert.doesNotMatch(side, /双击可改名|双击保留或改名/u, '侧栏提示文案不得再含双击改名字样');
  assert.doesNotMatch(side, /startRename\(/u, '侧栏双击只转常驻签，不再走原地改名分支');
  assert.match(side, /data-testid="side-topic-more-btn"/u);
  assert.match(side, /data-testid="side-project-more-btn"/u);
  assert.match(side, /data-testid="side-butler-more-btn"/u);
  assert.match(side, /onOpenHistory=\{\(\) => openQuickSwitch\(p\.key\)\}/u);
  assert.match(side, /onOpenHistory=\{\(\) => openQuickSwitch\('butler'\)\}/u);
  assert.match(
    side,
    /data-testid="side-group-more"[\s\S]*?onClick=\{\(\) => onExpand\(sel\.nextExtra\)\}/u,
    '左侧「更早的 N 个」须直接触发原地展开 onExpand，不被 onOpenHistory 劫持',
  );
  assert.doesNotMatch(
    side,
    /onOpenHistory\s*\?\s*onOpenHistory\(\)\s*:\s*onExpand/u,
    '不得把「更早的 N 个」与范围快切绑在同一个按钮的 onClick 里',
  );
  assert.match(
    side,
    /data-testid="side-group-search"[\s\S]*?onClick=\{onOpenHistory\}[\s\S]*?搜本组/u,
    '右侧须提供独立的「搜本组」按钮单独调用 onOpenHistory',
  );
  assert.doesNotMatch(side, /is-scope-qs|范围快切/u, '应移除旧版混绑的范围快切假双按钮样式与文案');

  assert.match(dcss, /\.a-side\s+\.a-gmore\b[^{]*\{[^}]*flex:\s*1;[^}]*min-width:\s*0;/u, '左侧原地展开按钮须以 flex: 1 占左侧空间，不再 width: 100% 霸占整行');
  assert.match(dcss, /\.a-side\s+\.a-gmore-search\b[^{]*\{[^}]*min-height:\s*28px/u, '右侧独立「搜本组」按钮须具备独立点击热区');
  assert.match(dcss, /\.a-side\s+\.a-gmore-search:hover\b[^{]*\{[^}]*background:\s*var\(--ui-hover\)/u, '右侧独立「搜本组」按钮须有独立悬停反馈');
  assert.match(dcss, /\.a-side\s+\.a-st-rail\s*\{[^}]*width:\s*12px/u, '桌面侧栏状态轨道须固定 12px');
  assert.match(dcss, /\.side\.a-side\.mini\s+\.a-st-rail:empty\s*\{[^}]*display:\s*none/u, '窄轨空状态轨不得占宽占高');
  assert.match(dcss, /\.a-side\s+\.a-chev\s*\{[^}]*width:\s*26px[^}]*height:\s*26px/u, '折叠箭头热区须扩至 26px');
  assert.match(dcss, /@media\s*\(hover:\s*none\)\s*\{[\s\S]*?\.a-tpw\s+\.a-tacts[\s\S]*?\.a-grph\s+\.a-gacts/u, '触屏宽屏须保留常驻轻量更多入口');
});

test('桌面侧栏与专项一览结构守卫（方案 B）：管家置顶于对话树并紧接活跃专项与历史专项、搜索穿透只看活跃、/projects 支持历史专项视图', () => {
  const side = read('cv/Sidebar.tsx');
  const butlerIdx = side.indexOf('{showButlerInTree ? (');
  const liveIdx = side.indexOf('{live.map((x: SideProject) => (showProjectInTree');
  const histIdx = side.indexOf('data-testid="side-history-projects"');
  assert.ok(butlerIdx > 0 && liveIdx > 0 && histIdx > 0, '侧栏须同时存在树顶管家、活跃专项与历史专项区');
  assert.ok(butlerIdx < liveIdx && liveIdx < histIdx, '方案 B 桌面侧栏顺序须为：管家树顶分组 → 活跃专项 → 历史专项折叠区');
  assert.match(side, /data-testid="side-projects-all-link"/u, '侧栏专项标题旁须提供清晰可辨的 /projects 全部入口');
  assert.match(side, /st\.closed \|\| st\.ownerStopped \|\| quietLong/u, 'p2done 须将手动停止的空闲专项归入历史专项');
  assert.match(side, /const historyProjects: SideProject\[\] = effectiveScope === 'all' \? old : \[\];/u, '开启只看活跃时仍保留历史专项折叠入口');
  assert.match(side, /const filteredOld = filtering[\s\S]*?matchQuery\(t, x\.p\.title\)[\s\S]*?\.filter\(\(it\) => it\.kids\.length > 0 \|\| it\.projHit\)/u, '侧栏搜索命中历史专项名、目标或其话题时不受只看活跃遮挡');

  const projPage = read('cv/ProjectsPage.tsx');
  assert.match(projPage, /data-testid="projects-filter-history"/u, '/projects 须提供历史专项直达筛选');
  assert.match(projPage, /data-testid="projects-history-list"/u, '/projects 历史视图须直接列出全部历史专项');
  assert.match(projPage, /pref\('projects\.old', '1'\)/u, '/projects 全部视图默认展开历史专项区');
  assert.match(projPage, /st\.closed \|\| st\.ownerStopped \|\| now - x\.last > QUIET_DAYS \* 86400/u, '/projects 历史专项分类须覆盖已停止状态');
});

test('侧栏「对话」标题行：标题加计数在左，全部专项、整理、全部折叠是同一种 24px 图标按钮，不用蓝字链接', () => {
  const side = read('cv/Sidebar.tsx');
  const head = side.slice(side.indexOf('<div className="sec" id="side-projects">', side.indexOf('<SideDragCtx.Provider')));
  const row = head.slice(0, head.indexOf('</div>'));
  assert.match(row, /<span className="a-sec-t"[^>]*>\s*对话\s*\{[^}]*<b className="a-secn">/u, '标题只写「对话」，计数用小节通用的 a-secn 紧跟标题');
  assert.match(row, /<b className="a-secn">\{shownGroups\}<\/b>/u);
  assert.match(side, /const shownGroups: number = live\.filter\(showProjectInTree\)\.length \+ \(showButlerInTree \? 1 : 0\);/u,
    '计数只数下面真画出来的管家和专项，开了「只看活跃」藏起来的不算');
  assert.match(row, /<span className="a-sec-r">\s*\{allProjectsLink\}\s*\{tidyOn \? <TidyButton icon \/> : null\}/u, '右边依次是全部专项、整理、全部折叠');
  assert.match(row, /className="a-sec-act"[\s\S]*?data-testid="side-collapse-all-btn"/u);
  assert.doesNotMatch(side, /a-secl|a-sec-cnt|a-sec-fold|管家与专项/u, '旧的标题链接、蓝字「全部专项」和贴在折叠钮后的计数都已去掉');
  assert.match(side, /const allProjectsLink[^=]*=\s*\(\s*<Link to="\/projects" className="a-sec-act" title="[^"]+" aria-label="全部专项" data-testid="side-projects-all-link">/u);
  assert.match(side, /<span className="a-sec-t">专项<b className="a-secn">[^\n]*\n\s*<span className="a-sec-r">\{allProjectsLink\}<\/span>/u, '搜索时的「专项」小节用同一个入口');

  const tidy = read('cv/Tidy.tsx');
  const icon = tidy.slice(tidy.indexOf('if (icon) {'), tidy.indexOf('if (compact) {'));
  assert.match(icon, /className=\{`a-sec-act/u);
  assert.match(icon, /aria-busy=\{busy \|\| undefined\}/u, '整理中要读屏可知');
  assert.doesNotMatch(icon, /disabled=\{busy\}/u, '整理中不用 disabled，悬停还能看到「整理中」的提示');
  assert.match(icon, /<Loader2 className="spin"/u, '整理中换成转圈图标，宽度不变');

  const dcss = read('cv/desktop-v4.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(dcss, /\.a-side\s+\.a-sec-act\s*\{[^}]*width:\s*24px;[^}]*height:\s*24px;[^}]*color:\s*var\(--ui-ink-3\)/u, '三个按钮和分组行的「+」「⋯」同尺寸');
  assert.match(dcss, /\.a-side\s+\.a-sec-act\s+svg\s*\{[^}]*width:\s*13px;[^}]*height:\s*13px/u);
  assert.match(dcss, /\.a-side\s+\.a-sec-reset\s*\{[^}]*background:\s*var\(--ui-hover\)/u, '「恢复全部」常驻浅底，看得出是按钮');
  assert.doesNotMatch(read('cv/tidy.css'), /\.a-secl-go|\.a-sec-fold|\.a-sec-cnt|\.sec > \.a-tidy/u, 'cv/tidy.css 不再留旧标题行的样式');
});

test('话题页头按话题主区实际宽度收拢：主区自带容器与横向裁切，次要操作按序分档收进「⋯」，T 号、标题、状态、笔记钮与主按钮一直在', () => {
  const root = postcss.parse(read('cv/desktop-v4.css'));
  const top = new Map();
  root.walkRules((r) => {
    if (r.parent?.type === 'atrule' && r.parent.name === 'layer') top.set(r.selector, Object.fromEntries(r.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value])));
  });
  // 1. 开笔记栏拉宽时 .main 不变、话题主区变窄：容器挂在话题主区上，横向裁切兜底，页头盖不到右边的笔记栏
  const center = top.get('.cv:not(.m) .a-topic > .a-center');
  assert.equal(center?.container, 'topic-main / inline-size');
  assert.equal(center?.['overflow-x'], 'clip');
  assert.equal(center?.['min-width'], '0');
  const hd = top.get('.cv .hd') ?? top.get('.cv:not(.m) .hd');
  assert.equal(hd?.['overflow-x'], 'clip', '所有电脑页头都只在自己的框里截掉，不横着画到旁边的栏');
  assert.equal(hd?.['min-width'], '0');
  assert.equal((top.get('.cv:not(.m) .a-topic .a-hmeta') ?? top.get('.cv:not(.m) .a-hmeta'))?.flex, 'none', '右侧操作整组不被压缩，挤压只落在标题上');

  // 2. 次要操作的分档：只按话题主区（topic-main）量，先收的阈值更大，和 headFold.ts 的顺序一致
  const at = new Map();
  const hidden = [];
  root.walkAtRules('container', (a) => {
    a.walkRules((r) => {
      if (!/\.a-topic/u.test(r.selector)) return;
      assert.match(a.params, /^topic-main /u, `话题页头的容器查询必须点名 topic-main：${a.params}`);
      if (!r.nodes.some((d) => d.prop === 'display' && d.value === 'none')) return;
      hidden.push(...r.selectors);
      const fold = /\[data-fold="(\w+)"\]/u.exec(r.selector)?.[1];
      const px = /max-width: (\d+)px/u.exec(a.params)?.[1];
      if (fold) at.set(fold, Number(px));
    });
  });
  assert.deepEqual([...at.keys()].sort(), [...HF.HEAD_FOLDS].sort());
  const widths = HF.HEAD_FOLDS.map((k) => at.get(k));
  for (let i = 1; i < widths.length; i += 1) assert.ok(widths[i] < widths[i - 1], `${HF.HEAD_FOLDS[i]} 应比 ${HF.HEAD_FOLDS[i - 1]} 更晚收起`);
  assert.ok(hidden.some((s) => s.endsWith('.a-hround')), '窄时状态省掉“第 N 轮”');
  assert.ok(hidden.some((s) => s.endsWith('.nr-open-tx')), '更窄时笔记钮只留图标和角标');
  for (const keep of ['.a-hact', '.nr-open-btn', '.a-hmore', '.a-tbadge', 'h1', '.pill', '.a-hmeta']) {
    assert.ok(!hidden.some((s) => s.endsWith(keep)), `${keep} 任何宽度都不能藏`);
  }

  // 3. 接线：每个次要操作带 data-fold，「⋯」接在页头里，笔记钮只剩图标时仍有可读的名字
  const page = read('cv/TopicPage.tsx');
  for (const k of HF.HEAD_FOLDS) assert.match(page, new RegExp(`data-fold="${k}"`, 'u'));
  assert.match(page, /<TopicHeadMore\b/u);
  assert.match(page, /className="a-hround"/u);
  assert.match(page, /className="nr-open-tx"/u);
  assert.match(page, /aria-label=\{noteUnsentCount > 0 \? `精读笔记（\$\{noteUnsentCount\} 条待发）` : '精读笔记'\}/u);

  // 4. 「⋯」只列此刻没画出来的那几颗：读 data-fold 元素有没有盒子，不认识的键不收
  const el = (fold, shown) => ({ dataset: { fold }, getClientRects: () => (shown ? [{}] : []) });
  const box = { querySelectorAll: () => [el('chat', false), el('proj', false), el('pin', true), el('sess', true), el('drawer', false), el('other', false)] };
  assert.deepEqual([...HF.foldedIn(box)].sort(), ['chat', 'drawer', 'proj']);
  assert.equal(HF.foldedIn(null).size, 0);
});


/** 只够浮层收起逻辑用的假 document：按 Node 自带的 EventTarget 派发，activeElement 跟着 focus() 走 */
function fakeDoc() {
  const doc = new EventTarget();
  doc.activeElement = null;
  return doc;
}
const keyEvent = (key, extra = {}) => Object.assign(new Event('keydown', { cancelable: true }), { key, isComposing: false, ...extra });
function fakeEl(name, doc, { shown = true } = {}) {
  return { name, getClientRects: () => (shown ? [{}] : []), focus() { doc.activeElement = this; }, contains: (x) => x?.name === name };
}

test('共用浮层按 Esc：收起浮层并标记已处理，焦点不在浮层里也不让后面的 Esc 监听再当一次；组字中、别的窗格不收', async () => {
  const FPop = await import('../client/src/cv/popDismiss.ts');
  const saved = globalThis.document;
  const doc = fakeDoc();
  globalThis.document = doc;
  try {
    let closed = 0;
    const stop = FPop.watchPopDismiss({ triggerRef: { current: null }, popRef: { current: null }, paneFocused: true, onClose: () => { closed += 1; } });
    const esc = keyEvent('Escape');
    doc.dispatchEvent(esc);
    assert.equal(closed, 1, 'Esc 收起浮层');
    assert.equal(esc.defaultPrevented, true, 'Esc 用掉了，后面只认 defaultPrevented 的监听不再收别的');
    const composing = keyEvent('Escape', { isComposing: true });
    doc.dispatchEvent(composing);
    assert.equal(closed, 1, '组字时的 Esc 是取消候选词，不收浮层');
    assert.equal(composing.defaultPrevented, false);
    stop();
    doc.dispatchEvent(keyEvent('Escape'));
    assert.equal(closed, 1, '收起后不再监听');

    // 分屏时别的窗格开着浮层：本窗格不收、不标记
    let other = 0;
    const stopOther = FPop.watchPopDismiss({ triggerRef: { current: null }, popRef: { current: null }, paneFocused: false, onClose: () => { other += 1; } });
    const esc2 = keyEvent('Escape');
    doc.dispatchEvent(esc2);
    assert.equal(other, 0);
    assert.equal(esc2.defaultPrevented, false);
    stopOther();
  } finally {
    globalThis.document = saved;
  }
});

test('浮层里按 Tab 不出去：在能聚焦的几处之间转圈，只有一个返回钮时留在原地，Shift+Tab 倒着走', async () => {
  const FPop = await import('../client/src/cv/popDismiss.ts');
  const saved = globalThis.document;
  const doc = fakeDoc();
  globalThis.document = doc;
  try {
    const back = fakeEl('back', doc);
    const hidden = fakeEl('hidden', doc, { shown: false });
    const one = { querySelectorAll: () => [back, hidden] };
    back.focus();
    assert.equal(FPop.keepTabInside(one, false), true);
    assert.equal(doc.activeElement, back, '会话上下文里只有返回钮：Tab 后焦点还在它上面，不掉回页面');
    doc.activeElement = null;
    assert.equal(FPop.keepTabInside(one, false), true);
    assert.equal(doc.activeElement, back, '焦点不在浮层里时拉回第一处');

    const a = fakeEl('a', doc);
    const b = fakeEl('b', doc);
    const c = fakeEl('c', doc);
    const three = { querySelectorAll: () => [a, b, c] };
    c.focus();
    FPop.keepTabInside(three, false);
    assert.equal(doc.activeElement, a, '最后一处再 Tab 回到第一处');
    FPop.keepTabInside(three, true);
    assert.equal(doc.activeElement, c, 'Shift+Tab 从第一处回到最后一处');
    assert.equal(FPop.keepTabInside({ querySelectorAll: () => [hidden] }, false), false, '没有能聚焦的就交给调用方');
    assert.equal(FPop.keepTabInside(null, false), false);
  } finally {
    globalThis.document = saved;
  }
});

test('「⋯」开着时主区变宽变窄：跟着重读页头收起了哪几颗，菜单列表不停在打开那一刻；没变不回调，关掉就停', () => {
  const saved = globalThis.ResizeObserver;
  const observers = [];
  globalThis.ResizeObserver = class {
    constructor(cb) { this.cb = cb; this.targets = []; this.off = false; observers.push(this); }
    observe(el) { this.targets.push(el); }
    disconnect() { this.off = true; }
  };
  try {
    const shown = { chat: false, proj: false, pin: false, sess: false, drawer: false };
    const box = { querySelectorAll: () => Object.keys(shown).map((fold) => ({ dataset: { fold }, getClientRects: () => (shown[fold] ? [{}] : []) })) };
    const seen = [];
    const stop = HF.watchFolds(box, (next) => seen.push([...next].sort()));
    assert.equal(observers.length, 1);
    assert.deepEqual(observers[0].targets, [box], '看的是页头右侧那一组（有颗按钮放回或收起，它的宽度就变）');
    observers[0].cb();
    assert.deepEqual(seen, [], '刚打开时的那次回调和打开时读的一样，不重画');
    // 拉宽：进度与产物、上下文用量放回页头
    shown.drawer = true;
    shown.sess = true;
    observers[0].cb();
    assert.deepEqual(seen, [['chat', 'pin', 'proj']]);
    // 只是笔记钮文字显隐、收起的集合没变：不回调
    observers[0].cb();
    assert.equal(seen.length, 1);
    // 再拉窄：又收回去
    shown.drawer = false;
    observers[0].cb();
    assert.deepEqual(seen[1], ['chat', 'drawer', 'pin', 'proj']);
    stop();
    assert.equal(observers[0].off, true, '菜单关了就不再看');
    assert.equal(typeof HF.watchFolds(null, () => {}), 'function', '没有页头时给一个空的停止函数');
  } finally {
    globalThis.ResizeObserver = saved;
  }
});

test('200px 极窄侧栏顶栏防贴撞：侧栏声明容器查询，窄于约 220px 时收起排序按钮文字只留图标并保留无障碍与悬停提示', () => {
  const root = postcss.parse(read('cv/desktop-v4.css'));
  const sideDecls = new Map();
  root.walkRules((r) => {
    if (r.parent?.type === 'atrule' && r.parent.name === 'layer') {
      sideDecls.set(r.selector, Object.fromEntries(r.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value])));
    }
  });
  const sideContainer = sideDecls.get('.cv:not(.m) .side.a-side:not(.mini)') ?? sideDecls.get('.cv:not(.m) .side.a-side');
  assert.ok(sideContainer, 'desktop-v3.css 应声明侧栏规则');
  assert.ok(
    sideContainer.container === 'side / inline-size'
      || (sideContainer['container-type'] === 'inline-size' && sideContainer['container-name'] === 'side'),
    '非收起侧栏须启用 side 容器查询以响应拖拽窄宽',
  );

  let hidesSortText = false;
  let compactsSortBtn = false;
  root.walkAtRules('container', (a) => {
    if (!/^side\s*\(\s*max-width:\s*(\d+)px\s*\)$/u.test(a.params.trim())) return;
    const maxW = Number(/max-width:\s*(\d+)px/u.exec(a.params)[1]);
    // 侧栏左右各 8px padding，容器内容宽约 204–216px 对应外宽 220–232px：200px 必收起，240px（内容 224px）不误收
    assert.ok(maxW >= 196 && maxW <= 216, `side 容器阈值应对应约 220px 外宽（内容宽 196–216px），实际 ${maxW}px`);
    a.walkRules((r) => {
      const decls = Object.fromEntries(r.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value]));
      if (/\.qf-sort\s+\.qf-sort-tx\b/u.test(r.selector) && decls.display === 'none') hidesSortText = true;
      if (/\.qf-sort\b/u.test(r.selector) && !/\.qf-sort-tx\b/u.test(r.selector) && decls.padding === '0') compactsSortBtn = true;
    });
  });
  assert.equal(hidesSortText, true, '窄侧栏须在 @layer desktop 内收起排序按钮文字 .qf-sort-tx');
  assert.equal(compactsSortBtn, true, '窄侧栏收起文字后须收紧 .qf-sort 为紧凑图标按钮');

  const sideSrc = read('cv/Sidebar.tsx');
  const sortMatch = sideSrc.match(/data-testid="side-sort-btn"[\s\S]{0,400}<\/button>/u);
  assert.ok(sortMatch, 'Sidebar.tsx 应渲染 side-sort-btn');
  assert.match(sortMatch[0], /<span className="qf-sort-tx">\{cur\.shortLabel\}<\/span>/u, '排序文字须使用 .qf-sort-tx 供极窄侧栏容器查询收起');
  assert.match(sideSrc, /aria-label=\{`侧边栏排序：\$\{cur\.label\}`\}/u, '收起文字后须保留完整 aria-label');
  assert.match(sideSrc, /title=\{`话题排序：\$\{cur\.label\}（点此切换）`\}/u, '收起文字后须保留完整 title 悬停提示');
});

test('pref() 内存缓存与 setPref 同步更新：避免侧栏重复同步读取 localStorage', async () => {
  const { pref, setPref } = await import('../client/src/cv/lib.ts');
  const prevWin = globalThis.window;
  const mkStorage = (init = {}) => {
    const map = new Map(Object.entries(init));
    let reads = 0;
    let writes = 0;
    return {
      get reads() { return reads; },
      get writes() { return writes; },
      getItem(k) { reads += 1; return map.has(k) ? map.get(k) : null; },
      setItem(k, v) { writes += 1; map.set(k, String(v)); },
      removeItem(k) { map.delete(k); },
    };
  };
  try {
    const s1 = mkStorage({ 'covey.grp.p1': '1' });
    globalThis.window = { localStorage: s1 };
    assert.equal(pref('grp.p1', '0'), '1');
    assert.equal(pref('grp.p1', '0'), '1');
    assert.equal(pref('grp.p1', '0'), '1');
    assert.equal(s1.reads, 1, '命中内存缓存后不得重复调用 localStorage.getItem');

    // 缺失键也应缓存 null，避免反复 miss 读盘
    assert.equal(pref('grp.missing', 'fallback'), 'fallback');
    assert.equal(pref('grp.missing', 'other'), 'other');
    assert.equal(s1.reads, 2, '缺失键缓存后二次读取不应再次查 localStorage');

    // setPref 同步刷新缓存，后续 pref 零读盘返回新值
    setPref('grp.p1', '0');
    assert.equal(s1.writes, 1);
    assert.equal(pref('grp.p1', '1'), '0');
    assert.equal(s1.reads, 2, 'setPref 后读回直接命中内存缓存');

    // 切换 Storage 实例后自动隔离不串味
    const s2 = mkStorage({ 'covey.grp.p1': '1' });
    globalThis.window = { localStorage: s2 };
    assert.equal(pref('grp.p1', '0'), '1');
    assert.equal(s2.reads, 1);
  } finally {
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
  }
});

test('useHeld 冻结控制器仅在快照真变化时触发刷新，无变化零 setState', async () => {
  const holdMod = await import('../client/src/cv/sideHold.ts');
  assert.equal(typeof holdMod.createHoldController, 'function', 'sideHold.ts 须导出纯状态机 createHoldController');

  let flushes = 0;
  const ctrl = holdMod.createHoldController(() => { flushes += 1; });
  const snap1 = { rev: 1 };
  const snap2 = { rev: 2 };

  // 1. 鼠标移入、移动、移出期间快照未变：全程零 flush
  assert.equal(ctrl.read(snap1), snap1);
  ctrl.touch();
  assert.equal(ctrl.read(snap1), snap1);
  ctrl.touch();
  ctrl.release();
  assert.equal(flushes, 0, '冻结期间快照未变时不得触发 setState');

  // 2. 冻结期间快照由 snap1 变为 snap2：视图保持 snap1，释放时仅 flush 1 次并切到 snap2
  ctrl.touch();
  assert.equal(ctrl.read(snap2), snap1, '悬停冻结期应保持旧快照不跳动');
  assert.equal(flushes, 0, '收到新快照但尚未释放时不主动 flush');
  ctrl.release();
  assert.equal(flushes, 1, '冻结期间快照真变化时释放才触发一次 flush');
  assert.equal(ctrl.read(snap2), snap2, '释放后立即切到最新快照');

  // 3. 重复 release 无副作用
  ctrl.release();
  assert.equal(flushes, 1);

  // 4. 初始未加载快照时移入，首份快照到达后锁住且未变化释放零 flush
  const ctrl2 = holdMod.createHoldController(() => { flushes += 1; });
  assert.equal(ctrl2.read(undefined), undefined);
  ctrl2.touch();
  assert.equal(ctrl2.read(snap1), snap1);
  ctrl2.release();
  assert.equal(flushes, 1, '首份到达后未再变化，释放零 flush');
});

test('侧栏渲染减负与悬停防回流守卫（单遍分桶、分组 memo、去内部 useLocation、折叠跳过排序、RelTime 拆分、遮罩不改盒模型）', () => {
  const side = read('cv/Sidebar.tsx');

  // 1. sideView 单遍 O(T) 分桶，不再对每个专项全表 filter
  const svStart = side.indexOf('function sideView(');
  const svEnd = side.indexOf('function applySideStoppedRetire(');
  assert.ok(svStart > 0 && svEnd > svStart);
  const svBody = side.slice(svStart, svEnd);
  assert.match(svBody, /new Map<string,\s*SnapshotTopic\[\]>\(\)/u, 'sideView 须按 project_key 单遍建桶 Map');
  assert.doesNotMatch(svBody, /topics\s*\.\s*filter\(\(t: SnapshotTopic\) => t\.project_key === p\.key\)/u, 'sideView 不得按专项 O(P×T) 重复过滤 topics');

  // 2. 分组组件均包 React.memo，且内部不再调用 useLocation()
  for (const name of ['PinnedGroup', 'GroupTopicList', 'ProjectGroup', 'ButlerGroup', 'ChatGroup']) {
    assert.match(side, new RegExp(`const ${name} = React\\.memo\\(`, 'u'), `${name} 须使用 React.memo 包裹`);
  }
  const pgBody = side.slice(side.indexOf('const ProjectGroup = React.memo('), side.indexOf('const ButlerGroup = React.memo('));
  const bgBody = side.slice(side.indexOf('const ButlerGroup = React.memo('), side.indexOf('const ChatGroup = React.memo('));
  const cgBody = side.slice(side.indexOf('const ChatGroup = React.memo('), side.indexOf('const QUIET_DAYS'));
  for (const [label, body] of [['ProjectGroup', pgBody], ['ButlerGroup', bgBody], ['ChatGroup', cgBody]]) {
    assert.ok(body.length > 0, `应能截取 ${label} 定义体`);
    assert.doesNotMatch(body, /\buseLocation\s*\(/u, `${label} 内部不得调用 useLocation()`);
  }

  // 3. ProjectGroup 与 ChatGroup 折叠态跳过 sortSideTopics
  assert.match(pgBody, /if \(!show\) return /u, 'ProjectGroup 折叠态须跳过排序与分桶计算');
  assert.match(cgBody, /if \(!show\) return /u, 'ChatGroup 折叠态须跳过排序计算');

  // 4. 拆出 <RelTime /> 仅 <1 小时条目订阅分钟时钟，Sidebar 顶层不再每分钟 useTick(60000) 击穿全部 TopicRow
  assert.match(side, /const RelTime\b/u, '须拆出独立 <RelTime /> 组件');
  assert.match(side, /<RelTime\s+at=\{t\.updated_at\}/u, 'TopicRow 须改用 <RelTime /> 显示时间');
  const sbStart = side.indexOf('const Sidebar: React.FC');
  const sbBody = side.slice(sbStart);
  assert.doesNotMatch(sbBody, /\buseTick\(60000\)/u, 'Sidebar 顶层不得用 useTick(60000) 每分钟全量重渲染');

  // 5. desktop-v3.css 侧栏悬停改绝对定位渐变遮罩：仅切 opacity/pointer-events，不改 padding-right / width / display
  const dRoot = postcss.parse(read('cv/desktop-v4.css'));
  let foundTopicMask = false;
  let foundGroupMask = false;
  let foundGroupHoverOpacity = false;
  dRoot.walkRules((rule) => {
    const inHoverNone = (() => {
      for (let p = rule.parent; p; p = p.parent) {
        if (p.type === 'atrule' && p.name === 'media' && /hover:\s*none/u.test(p.params)) return true;
      }
      return false;
    })();
    if (inHoverNone) return;
    const sels = rule.selectors;
    const decls = Object.fromEntries(rule.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value.trim()]));

    for (const sel of sels) {
      if (/\.a-tpw\s+\.a-tacts$/u.test(sel)) {
        assert.equal(decls.position, 'absolute');
        assert.match(decls.background ?? '', /linear-gradient\(/u, '.a-tacts 须带渐变遮罩防图标压字');
        foundTopicMask = true;
      }
      if (/\.a-grph\s+\.a-gacts$/u.test(sel) && !/drag-into/u.test(sel)) {
        assert.equal(decls.position, 'absolute', '.a-gacts 须改为绝对定位不占文档流');
        assert.notEqual(decls.display, 'none', '.a-gacts 常态不得为 display: none 导致悬停切 display 重排');
        assert.match(decls.background ?? '', /linear-gradient\(/u, '.a-gacts 须带渐变遮罩');
        foundGroupMask = true;
      }
      if (/\.a-grph:is\(:hover.+\)\s+\.a-gacts$/u.test(sel)) {
        assert.equal(decls.opacity, '1');
        assert.equal(decls['pointer-events'], 'auto');
        assert.equal(decls.display, undefined, '.a-grph:hover .a-gacts 不得切换 display');
        foundGroupHoverOpacity = true;
      }
      if (/\.a-tpw[^,]*:hover[^,]*\.a-tp\b/u.test(sel)) {
        assert.doesNotMatch(decls['padding-right'] ?? '', /^(84|56|32)px$/u, '话题行悬停不得改大 .a-tp padding-right 引发回流');
      }
      if (/\.a-tpw[^,]*:hover[^,]*\.a-tmeta\b/u.test(sel)) {
        assert.notEqual(decls.width, '0', '话题行悬停不得把 .a-tmeta width 压为 0 引发回流');
      }
    }
  });
  assert.equal(foundTopicMask, true, 'desktop-v3.css 须为 .a-tpw .a-tacts 配置渐变遮罩');
  assert.equal(foundGroupMask, true, 'desktop-v3.css 须为 .a-grph .a-gacts 配置绝对定位渐变遮罩');
  assert.equal(foundGroupHoverOpacity, true, 'desktop-v3.css 须通过 opacity 显露 .a-gacts');
});

test('列表头像 96x96 WebP 瘦身、Inter 字体 preload 与手机端 lobby 并行预加载', async () => {
  const { existsSync, readdirSync, statSync } = await import('node:fs');
  const avatarsDir = join(ROOT, '..', '..', '..', 'covey', 'assets', 'avatars');
  const pngFiles = readdirSync(avatarsDir).filter((f) => f.endsWith('.png')).sort();
  assert.equal(pngFiles.length, 80, '核心目录应有 80 张 480x480 PNG 原图');

  const webpSizeOf = (buf) => {
    assert.equal(buf.subarray(0, 4).toString('ascii'), 'RIFF');
    assert.equal(buf.subarray(8, 12).toString('ascii'), 'WEBP');
    const chunk = buf.subarray(12, 16).toString('ascii');
    if (chunk === 'VP8X') {
      const w = 1 + buf.readUIntLE(24, 3);
      const h = 1 + buf.readUIntLE(27, 3);
      return [w, h];
    }
    if (chunk === 'VP8L') {
      const b0 = buf[21];
      const b1 = buf[22];
      const b2 = buf[23];
      const b3 = buf[24];
      const w = 1 + (((b1 & 0x3f) << 8) | b0);
      const h = 1 + (((b3 & 0x0f) << 10) | (b2 << 2) | ((b1 & 0xc0) >> 6));
      return [w, h];
    }
    if (chunk === 'VP8 ') {
      const w = buf.readUInt16LE(26) & 0x3fff;
      const h = buf.readUInt16LE(28) & 0x3fff;
      return [w, h];
    }
    throw new Error(`未知 WebP chunk: ${chunk}`);
  };

  let totalPng = 0;
  let totalWebp = 0;
  for (const f of pngFiles) {
    const pngPath = join(avatarsDir, f);
    const webpPath = join(avatarsDir, f.replace(/\.png$/u, '.webp'));
    assert.equal(existsSync(webpPath), true, `缺少对应 96x96 WebP 缩略图：${f}`);
    totalPng += statSync(pngPath).size;
    totalWebp += statSync(webpPath).size;
    const [w, h] = webpSizeOf(readFileSync(webpPath));
    assert.deepEqual([w, h], [96, 96], `${f} 的 WebP 尺寸应为 96x96`);
  }
  const reduction = 1 - totalWebp / totalPng;
  assert.ok(reduction >= 0.8, `80 张头像 WebP 体积降幅应 >= 80%，实际 ${(reduction * 100).toFixed(1)}%`);
  const butlerPng = statSync(join(avatarsDir, 'butler.png')).size;
  const butlerWebp = statSync(join(avatarsDir, 'butler.webp')).size;
  assert.ok(1 - butlerWebp / butlerPng >= 0.8, `管家头像 WebP 体积降幅应 >= 80%（${butlerPng} -> ${butlerWebp}）`);

  // sync-avatars.mjs 同步 .webp；RoleAvatar.tsx 列表小图用 WebP（带 no-inline）、放大查看按需用原图 PNG
  const syncSrc = readFileSync(join(ROOT, '..', '..', 'scripts', 'sync-avatars.mjs'), 'utf8');
  assert.match(syncSrc, /\.webp/u, 'sync-avatars.mjs 须同步 .webp 缩略图');

  const roleSrc = read('cv/RoleAvatar.tsx');
  assert.match(roleSrc, /import\.meta\.glob<string>\('\.\/avatars\/\*\.webp'[\s\S]*no-inline/u, 'RoleAvatar 须引入 96x96 WebP 且禁用内联防撑大首屏 JS');
  assert.match(roleSrc, /import\.meta\.glob<string>\('\.\/avatars\/\*\.png'/u, 'RoleAvatar 须保留原图 PNG 映射供放大查看与大预览使用');
  assert.match(roleSrc, /openAvatarZoom\(\{[^}]*src:\s*fullSrc/u, '点击放大查看须向灯箱传高清原图 fullSrc');

  // index.html 补 Inter woff2 preload
  const html = readFileSync(join(ROOT, '..', 'index.html'), 'utf8');
  assert.match(
    html,
    /<link\s+[^>]*rel="preload"[^>]*inter-latin-wght-normal\.woff2[^>]*as="font"[^>]*type="font\/woff2"[^>]*crossorigin/u,
    'web/client/index.html 须为 Inter woff2 补 <link rel="preload">',
  );

  // app.tsx 在手机屏宽下并行预加载 /lobby
  const appSrc = read('app.tsx');
  assert.match(appSrc, /\(min-width:\s*768px\)/u, 'app.tsx 须按 768px 桌面断点判定手机屏宽');
  assert.match(appSrc, /MobileLobbyPage\.preload\(\)/u, 'app.tsx 须在手机屏宽下并行预加载 MobileLobbyPage');
});

test('桌面侧栏分组间距统一节奏：取消主导航与置顶区下外边距叠加，统一为发丝线分隔并保留窄轨与拖拽态', () => {
  const root = postcss.parse(read('cv/desktop-v4.css'));
  const rules = new Map();
  root.walkRules((r) => {
    if (r.parent?.type === 'atrule' && r.parent.name === 'layer') {
      rules.set(
        r.selector.replace(/\s+/gu, ' ').trim(),
        Object.fromEntries(r.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value])),
      );
    }
  });

  const nav = rules.get('.cv:not(.m) .a-side .side-primary-nav');
  assert.equal(nav?.padding, '0 0 6px', '主导航底边内边距收齐至 6px，与「全部动态 → 应用」分割线上距对齐');
  assert.equal(nav?.['margin-bottom'], '0', '主导航下外边距归零，避免与下方小节 padding-top 双重叠加');

  const pins = rules.get('.cv:not(.m) .a-side .a-pins');
  assert.equal(pins?.['margin-bottom'], '0', '置顶区下外边距归零，避免与「对话」小节标题上距叠加');
  assert.equal(pins?.['padding-bottom'], '6px', '置顶区底部留出与主导航一致的 6px');
  assert.equal(pins?.['border-bottom'], '1px solid var(--ui-line)', '置顶区底部使用与上方一致的发丝线分隔');

  const pinsDrag = rules.get('.cv:not(.m) .a-side .a-pins.drag-over');
  assert.equal(pinsDrag?.['border-bottom-color'], 'transparent', '拖拽悬停置顶区时隐藏底线，避免与高亮底色冲突');

  const navBeforePinsDrag = rules.get('.cv:not(.m) .a-side .side-primary-nav:has(+ .a-pins.drag-over)');
  assert.equal(navBeforePinsDrag?.['border-bottom-color'], 'transparent', '拖拽悬停置顶区时同步隐藏主导航底线，避免高亮块顶边贴线');

  const sec = rules.get('.cv:not(.m) .a-side .sec');
  assert.ok(sec?.padding, '桌面侧栏普通小节标题定义内边距');

  const secDrag = rules.get('.cv:not(.m) .a-side :is(.a-grp, .a-tpw, .a-tp, .a-more, .a-archive) + .sec.drag-over');
  assert.equal(secDrag?.['border-top-color'], 'var(--ui-brand)', '拖拽悬停普通小节时保留强调色顶线反馈');

  const miniNav = rules.get('.cv:not(.m) .side.a-side.mini .side-primary-nav');
  assert.equal(miniNav?.['padding-bottom'], 'var(--sp-2)', '收起窄轨仍保留主导航底部内边距');
  assert.equal(miniNav?.['margin-bottom'], 'var(--sp-2)', '收起窄轨仍保留主导航下间距，避免图标紧贴分割线');

  const noDoubleLine = rules.get(
    '.cv:not(.m) .a-side :is(.side-primary-nav, .a-pins) + .a-archive, .cv:not(.m) .a-side .side-primary-nav + .a-pin-drop-float + .a-archive',
  );
  assert.equal(noDoubleLine?.['border-top'], '0', '主导航或置顶区直接紧接折叠归档区时去掉后者顶线，杜绝双发丝线');
});
