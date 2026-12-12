// 列表里的东西挪位置时滑过去（T1002，cv/flip.ts 的 moves）：哪些要滑、滑多少，哪些淡入，哪些不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { moves } from '../client/src/cv/flip.ts';

const a = { n: 'a' };
const b = { n: 'b' };
const c = { n: 'c' };

test('上面插进来一件：下面的从原位置滑下去，新的淡入', () => {
  const before = new Map([[a, 0], [b, 60]]);
  const after = new Map([[c, 0], [a, 60], [b, 120]]);
  assert.deepEqual(moves(before, after, 1000), [{ el: c, dy: null }, { el: a, dy: -60 }, { el: b, dy: -60 }]);
});

test('没挪、只挪了 1px（字宽抖动）的不动', () => {
  assert.deepEqual(moves(new Map([[a, 10], [b, 50]]), new Map([[a, 10], [b, 51]]), 1000), []);
});

test('一下挪得比一屏半还远的不滑（是整页换了，不是挪了一截）', () => {
  assert.deepEqual(moves(new Map([[a, 0]]), new Map([[a, 2000]]), 1200), []);
});

test('往上挪（上面那件做完拿掉了）也滑', () => {
  assert.deepEqual(moves(new Map([[a, 0], [b, 60]]), new Map([[b, 0]]), 1000), [{ el: b, dy: 60 }]);
});

test('只有增删、换序才量了比（T1081）：同一批元素同样顺序（只改了字）不起动画', async () => {
  const { sameOrder } = await import('../client/src/cv/flip.ts');
  assert.equal(sameOrder([a, b], [a, b]), true);
  assert.equal(sameOrder([a, b], [b, a]), false);
  assert.equal(sameOrder([a, b], [a, b, c]), false);
  assert.equal(sameOrder([], []), true);
});

test('一下冒出太多、刚挂上、冷启静默期都不动画（T1081 二期：侧栏展开一次起 80 多个 WAAPI 动画，INP 592 毫秒）', async () => {
  const { flipAnimates, FLIP_MAX_ADDED } = await import('../client/src/cv/flip.ts');
  assert.equal(FLIP_MAX_ADDED, 8);
  assert.equal(flipAnimates(10, 1, false), true, '平常一两件增删照旧滑');
  assert.equal(flipAnimates(0, 1, false), false, '上一次没有东西（刚展开、刚挂上）');
  assert.equal(flipAnimates(10, 9, false), false, '一下冒出 9 个（展开侧栏、展开“其余 N 个”）');
  assert.equal(flipAnimates(10, 1, true), false, '冷启静默期');
});

test('冷启静默期（T1089 补）：线上快照到了再等 600 毫秒；离线冷启（一直没到）挂上后满 3 秒照样放开；两样都不超过 3 秒', async () => {
  const { bootQuietLeft, BOOT_QUIET_MS, BOOT_QUIET_MAX_MS } = await import('../client/src/lib/bootQuiet.ts');
  assert.equal(BOOT_QUIET_MS, 600);
  assert.equal(BOOT_QUIET_MAX_MS, 3000);
  assert.equal(bootQuietLeft(false, 1000, 1000), 3000, '刚挂上、还没取到：最多等 3 秒');
  assert.equal(bootQuietLeft(false, 1000, 3500), 500);
  assert.equal(bootQuietLeft(false, 1000, 9000), 0, '早过了 3 秒');
  assert.equal(bootQuietLeft(true, 1000, 1200), 600, '取到了：再等 600 毫秒');
  assert.equal(bootQuietLeft(true, 1000, 3700), 300, '取到时已快满 3 秒：不超过 3 秒');
});

test('useFlip 去掉 characterData 监听且仅测量视口内元素，不击穿 content-visibility: auto', async () => {
  const { readFileSync } = await import('node:fs');
  const flipMod = await import('../client/src/cv/flip.ts');
  const src = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');

  assert.doesNotMatch(src, /characterData\s*:\s*true/u, 'useFlip 的 MutationObserver 不得监听 characterData');
  assert.equal(typeof flipMod.collectVisibleOffsets, 'function', 'flip.ts 须导出视口内测量纯函数 collectVisibleOffsets');

  const measured = [];
  const mkEl = (id, top, height = 30) => ({
    id,
    getBoundingClientRect() {
      measured.push(id);
      return { top, bottom: top + height, height };
    },
  });
  const box = {
    scrollTop: 100,
    clientHeight: 300,
    getBoundingClientRect: () => ({ top: 100, bottom: 400, height: 300 }),
  };
  const eAbove = mkEl('above', -40);
  const eIn1 = mkEl('in1', 120);
  const eIn2 = mkEl('in2', 360);
  const eBelow1 = mkEl('below1', 520);
  const eBelow2 = mkEl('below2', 900);
  const all = [eAbove, eIn1, eIn2, eBelow1, eBelow2];

  // 1. 有 IntersectionObserver 维护的 visibleSet 时：完全不调用视口外元素的 getBoundingClientRect
  measured.length = 0;
  const withVis = flipMod.collectVisibleOffsets(box, all, {
    visible: new Set([eIn1, eIn2]),
    viewportHeight: 900,
  });
  assert.deepEqual(measured, ['in1', 'in2'], '已由 visibleSet 过滤时绝不测量视口外元素');
  assert.deepEqual([...withVis.keys()], [eIn1, eIn2]);
  assert.equal(withVis.get(eIn1), 120);
  assert.equal(withVis.get(eIn2), 360);

  // 2. 无 visibleSet 兜底路径：仅收录视口内条目并在跌出视口底部后提前中止扫描
  measured.length = 0;
  const fallback = flipMod.collectVisibleOffsets(box, all, { viewportHeight: 900, margin: 0 });
  assert.deepEqual([...fallback.keys()], [eIn1, eIn2], '兜底路径只收录视口内元素');
  assert.equal(measured.includes('below2'), false, '越过视口底部后应提前终止后续元素测量');
});

test('看板多点防飘移守卫：flip.ts 统一坐标系原点、Board.tsx 去除右栏双监听并静默按钮点击、GlideMenu 仅键盘聚焦留框', async () => {
  const { readFileSync } = await import('node:fs');
  const flipSrc = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');
  const boardSrc = readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  const motionSrc = readFileSync(new URL('../client/src/components/ui/motion.tsx', import.meta.url), 'utf8');

  assert.doesNotMatch(flipSrc, /rootBounds\?\.top/u, 'IntersectionObserver 不得把带 rootMargin 偏移的 rootBounds.top 当作容器原点');
  assert.match(flipSrc, /box\.getBoundingClientRect\(\)\.top - box\.scrollTop/u, 'IO 与 collectVisibleOffsets 须使用同一容器坐标原点');
  assert.doesNotMatch(boardSrc, /useFlip\(mainRef,\s*'[^']*\.br-card/u, 'flipMain 不得重复监听右侧栏 .br-card/.br-drow');
  assert.match(boardSrc, /holdStill\(450\)/u, '看板按钮操作须在 300ms 切换门闸期间静默 FLIP 防误滑');
  assert.match(motionSrc, /:focus-visible/u, 'GlideMenu 离开时仅键盘 focus-visible 保留滑框，鼠标点击不残影');
  // 浏览器滚动锚定补偿 scrollShift=+44 时：视口内未真实移动的卡片 dy=0 不起动画，下方真实上移 60px 的行精准滑 +60px
  const beforeAnchor = new Map([[a, 197], [b, 621]]);
  const afterAnchor = new Map([[a, 241], [b, 605]]);
  assert.deepEqual(moves(beforeAnchor, afterAnchor, 1000, 44), [{ el: b, dy: 60 }]);
});

test('flip.ts 纯逻辑行为：视口外元素不计入新增、同帧两次结算与中途打断不丢首段位移、容器作用域静默互不串扰', async () => {
  const {
    FLIP_MAX_ADDED,
    clearHoldStill,
    countVisibleAdded,
    effectiveBeforeOffsets,
    holdStill,
    isHeldStill,
    planFlipMoves,
  } = await import('../client/src/cv/flip.ts');

  // 1. 必改二行为断言：36 个被追踪元素里有 14 个在视口外，纯删除 1 行时新增数为 0（不得把 14 个视口外元素算成新增跳过动画）
  const visEls = Array.from({ length: 22 }, (_, i) => ({ id: `row-${i}` }));
  const last = new Map(visEls.map((el, i) => [el, i * 33]));
  const afterDelete = new Map(visEls.slice(1).map((el, i) => [el, i * 33]));
  assert.equal(countVisibleAdded(last, afterDelete), 0);
  const delPlan = planFlipMoves({
    lastCount: 36,
    newlyObservedCount: 0,
    last,
    now: afterDelete,
    limit: 1200,
    scrollShift: 0,
    quiet: false,
  });
  assert.equal(delPlan.added, 0, '视口外 14 个元素不得计入 added');
  assert.equal(delPlan.willAnimate, true, '长列表后台删除可见行须正常起齐步动画');
  assert.equal(delPlan.items.length, 21);
  assert.equal(delPlan.items[0].dy, 33);

  // 1b. 长列表插入 1 行时同样正常起动画（新行淡入 + 下方行滑移）；批量展开超上限仍跳过动画
  const inserted = { id: 'new-0' };
  const afterInsert = new Map([[inserted, 0], ...visEls.map((el, i) => [el, (i + 1) * 33])]);
  const insPlan = planFlipMoves({
    lastCount: 36,
    newlyObservedCount: 1,
    last,
    now: afterInsert,
    limit: 1200,
    scrollShift: 0,
    quiet: false,
  });
  assert.equal(insPlan.willAnimate, true);
  assert.equal(insPlan.added, 1);
  assert.equal(insPlan.items[0].dy, null);
  assert.equal(insPlan.items[1].dy, -33);

  const bulkPlan = planFlipMoves({
    lastCount: 36,
    newlyObservedCount: FLIP_MAX_ADDED + 4,
    last,
    now: afterInsert,
    limit: 1200,
    scrollShift: 0,
    quiet: false,
  });
  assert.equal(bulkPlan.willAnimate, false, '一次批量新增超上限须跳过动画保护 INP');
  assert.deepEqual(bulkPlan.items, []);

  // 1c. 滚动触底收回 scrollShift=-33：上方布局未变的行滑 -33px，下方布局已缩 33px 的行净位移 0 不误滑
  const topRow = { id: 'top' };
  const botRow = { id: 'bot' };
  const clampPlan = planFlipMoves({
    lastCount: 20,
    newlyObservedCount: 0,
    last: new Map([[topRow, 200], [botRow, 400]]),
    now: new Map([[topRow, 200], [botRow, 367]]),
    limit: 1200,
    scrollShift: -33,
    quiet: false,
  });
  assert.deepEqual(clampPlan.items, [{ el: topRow, dy: -33 }]);

  // 2. 同帧两次结算与跨帧打断：取消旧动画前按视觉位置反推真实起点，绝不丢第一段位移
  const row = { id: 'moving' };
  const after1 = new Map([[row, 130]]);
  // 第一次结算：100 -> 130，起了 translateY(-30px)；同帧第二次结算前新布局变成 160，带旧 transform 的视觉位置为 160 - 30 = 130
  const after2 = new Map([[row, 160]]);
  const effSameFrame = effectiveBeforeOffsets(after1, after2, new Map([[row, 130]]));
  assert.equal(effSameFrame.get(row), 100, '同帧第二次结算须还原到最初起点 100');
  const sameFramePlan = planFlipMoves({
    lastCount: 10,
    newlyObservedCount: 1,
    last: after1,
    now: after2,
    limit: 1200,
    scrollShift: 0,
    quiet: false,
    visualBeforeCancel: new Map([[row, 130]]),
  });
  assert.deepEqual(sameFramePlan.items, [{ el: row, dy: -60 }], '同帧连续两次各插 30px 须合并为整段 -60px 动画');

  // 跨帧中途打断：旧动画滑到一半剩余 -12px（新布局 160 叠加 -12px -> 视觉 148px），须从真实视觉位置 118px 连贯滑到 160px（-42px）
  const midFlightPlan = planFlipMoves({
    lastCount: 10,
    newlyObservedCount: 1,
    last: after1,
    now: after2,
    limit: 1200,
    scrollShift: 0,
    quiet: false,
    visualBeforeCancel: new Map([[row, 148]]),
  });
  assert.deepEqual(midFlightPlan.items, [{ el: row, dy: -42 }]);

  // 3. 容器作用域静默隔离：静默 sidebar 绝不波及看板或无作用域容器；clearHoldStill 可立即解除
  const t0 = performance.now();
  holdStill(500, 'sidebar');
  assert.equal(isHeldStill('sidebar', t0 + 10), true);
  assert.equal(isHeldStill('board', t0 + 10), false, '侧栏静默不得波及看板作用域');
  assert.equal(isHeldStill(undefined, t0 + 10), false, '侧栏静默不得波及未设作用域的容器');
  clearHoldStill('sidebar');
  assert.equal(isHeldStill('sidebar', t0 + 10), false, 'clearHoldStill 须立即解除侧栏静默以放行移出平滑收起');
});

test('侧栏悬停暂留静默话题状态机与分组选集：悬停切话题 0 行增删，移出后一次平滑释放，非悬停即时生效', async () => {
  const { createHoldController } = await import('../client/src/cv/sideHold.ts');
  const { createRetainController, selectGroupTopics } = await import('../client/src/cv/sideGroupTopics.ts');

  const mk = (key, number) => ({
    key, kind: 'topic', number, title: key, updated_at: 1000 + number, state: '做完', tone: 'done', unseen: false,
  });
  const ordered = [
    mk('t-1971', 1971),
    mk('t-1970', 1970),
    mk('t-1910', 1910),
    mk('t-1909', 1909),
    mk('t-1908', 1908),
    mk('t-1907', 1907),
    mk('t-1906', 1906),
  ];
  const hotKeys = new Set(['t-1971', 't-1970']);

  let snapFlushes = 0;
  let retainFlushes = 0;
  const retain = createRetainController(() => { retainFlushes += 1; });
  const hold = createHoldController(
    () => { snapFlushes += 1; },
    () => retain.release(),
  );
  const snap = { rev: 1 };
  hold.read(snap);

  // 1. 鼠标在侧栏内（模拟滚到底点 T1970 或 scrollTop=0 点下方行）：离开静默话题 T1910 时先暂留不隐藏
  hold.touch();
  assert.equal(hold.isHolding(), true);
  let rKeys = retain.sync('t-1910', hold.isHolding(), 100);
  const beforeSel = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1910', retainKeys: rKeys, activeOnly: true });
  assert.deepEqual(beforeSel.shown.map((t) => t.key), ['t-1971', 't-1970', 't-1910']);
  assert.equal(beforeSel.hiddenCalmCount, 4);

  rKeys = retain.sync('t-1970', hold.isHolding(), 160);
  assert.equal(rKeys.has('t-1910'), true, '悬停期间切离 T1910 须当场暂留 T1910');
  const duringHoverSel = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1970', retainKeys: rKeys, activeOnly: true });
  assert.deepEqual(duringHoverSel.shown.map((t) => t.key), ['t-1971', 't-1970', 't-1910'], '悬停切话题期间展示行序列完全不变（0px 位移）');
  assert.equal(duringHoverSel.hiddenCalmCount, 4, '未隐藏前隐藏计数保持一致');

  // 2. 连点多次仍不消失；鼠标移出侧栏后即使快照本身未变，onRelease 也必须触发一次释放并隐藏 T1910
  rKeys = retain.sync('t-1971', hold.isHolding(), 250);
  assert.equal(rKeys.has('t-1910'), true);
  hold.release();
  assert.equal(hold.isHolding(), false);
  assert.equal(snapFlushes, 0, '快照未变不触发快照刷新');
  assert.equal(retainFlushes, 1, '移出侧栏须释放暂留并触发一次平滑重绘');

  rKeys = retain.sync('t-1971', hold.isHolding(), 300);
  assert.equal(rKeys.size, 0);
  const afterLeaveSel = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1971', retainKeys: rKeys, activeOnly: true });
  assert.deepEqual(afterLeaveSel.shown.map((t) => t.key), ['t-1971', 't-1970']);
  assert.equal(afterLeaveSel.hiddenCalmCount, 5, '移出后 T1910 归入已隐藏静默计数');

  // 3. 鼠标在侧栏外（顶栏切签 / 键盘导航）：不暂留，直接交由齐步 FLIP 收起
  retain.sync('t-1910', false, 400);
  const outsideKeys = retain.sync('t-1970', false, 450);
  assert.equal(outsideKeys.size, 0, '非悬停切换不应残留暂留项');

  // 4. 点未看失败话题触发 markStoppedTopicSeen（导航落地前）：pinPending 防止该行先卸载再重建
  hold.touch();
  retain.sync('t-1970', true, 500);
  retain.pinPending('t-1909', 510);
  const beforeRouteSet = retain.sync('t-1970', true, 520);
  assert.equal(beforeRouteSet.has('t-1909'), true, '路由落地前待切入话题须保持挂载');
  const afterRouteSet = retain.sync('t-1909', true, 550);
  assert.equal(afterRouteSet.has('t-1909'), false, '切入后成为 activeKey 自动退出待切入集合');
  hold.release();

  // 5. 「全部」模式下离开超出默认 3 条的老静默话题（t-1906），悬停期间同样 0 行变动；
  //    clearSilent 须返回是否清空了条目，且不经 sync(..., false) 直接断言快照已空、仍悬停时也不会残留
  hold.touch();
  const allBefore = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1906', retainKeys: retain.sync('t-1906', true, 600), activeOnly: false });
  const allDuring = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1970', retainKeys: retain.sync('t-1970', true, 650), activeOnly: false });
  assert.deepEqual(allDuring.shown.map((t) => t.key), allBefore.shown.map((t) => t.key), '全部模式下悬停离开老静默话题也不应删行跳动');
  assert.equal(retain.current().has('t-1906'), true, '清空前快照须含暂留项 t-1906');
  const cleared = retain.clearSilent();
  assert.equal(cleared, true, '非空集合调 clearSilent 须返回 true 以便调用方触发侧栏重画');
  assert.equal(retain.clearSilent(), false, '空集合再次调 clearSilent 须返回 false 避免多余重画');
  assert.equal(retain.current().size, 0, '不经 sync(..., false) 直接读快照须已立即清空');
  const afterClearDirect = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1970', retainKeys: retain.current(), activeOnly: false });
  assert.equal(afterClearDirect.shown.some((t) => t.key === 't-1906'), false, '清空后直接按快照渲染须隐藏老静默话题');
  const stillHoverAfterClear = retain.sync('t-1970', true, 700);
  assert.equal(stillHoverAfterClear.size, 0, '鼠标仍停在侧栏内时被清空的暂留项不得回弹');

  // 6. 模拟组级「重新隐藏 / 收起」按钮父子接线：鼠标仍在侧栏内，清暂留须驱动父级重画，让分组立刻拿到空 retainedKeys 且移出不再冗余刷新
  let parentRenders = 0;
  let lastGroupRetained = retain.current();
  const renderParent = (activeKey, holding, nowMs) => {
    parentRenders += 1;
    lastGroupRetained = retain.sync(activeKey, holding, nowMs);
  };
  const flushesBeforeBtn = retainFlushes;
  renderParent('t-1910', true, 800);
  renderParent('t-1970', true, 850);
  assert.equal(lastGroupRetained.has('t-1910'), true);
  // 点击「重新隐藏」/「收起」按钮：清暂留返回 true -> 父级立即重画 -> 分组收到空 retainedKeys
  if (retain.clearSilent()) renderParent('t-1970', true, 900);
  assert.equal(lastGroupRetained.size, 0, '按钮点击后分组必须当场拿到空的 retainedKeys');
  const afterBtnSel = selectGroupTopics({ ordered, hotKeys, activeKey: 't-1970', retainKeys: lastGroupRetained, activeOnly: true });
  assert.equal(afterBtnSel.shown.some((t) => t.key === 't-1910'), false, '点击重新隐藏后刚离开的静默话题不得残留');
  hold.release();
  assert.equal(retainFlushes, flushesBeforeBtn, '按钮已清空并重画后，后续移出侧栏不再冗余触发 release 刷新');
  assert.equal(parentRenders, 3);
});

test('侧栏 FLIP 选择器完整性与窄侧栏静默提示行样式守卫', async () => {
  const { readFileSync } = await import('node:fs');
  const postcss = (await import('postcss')).default;
  const sideGroupMod = await import('../client/src/cv/sideGroupTopics.ts');
  const sideSrc = readFileSync(new URL('../client/src/cv/Sidebar.tsx', import.meta.url), 'utf8');
  const cssSrc = readFileSync(new URL('../client/src/cv/desktop-v4.css', import.meta.url), 'utf8');

  // 1. 选择器覆盖全部叶级行（含分组头、静默组尾、搜索态与空状态）且绝不包含父子嵌套裸 .a-tp / .a-grp
  assert.equal(typeof sideGroupMod.SIDEBAR_FLIP_SELECTOR, 'string', 'sideGroupTopics.ts 须导出 SIDEBAR_FLIP_SELECTOR');
  const parts = sideGroupMod.SIDEBAR_FLIP_SELECTOR.split(',').map((s) => s.trim()).filter(Boolean);
  for (const required of [
    '.sec', '.ss-more', '.a-grph', '.a-tpw', '.a-exp-div', '.a-gfoot',
    '.a-loadmore', '.a-archive-toggle', '.s1-fullsearch', '.s1-tree-empty',
  ]) {
    assert.ok(parts.includes(required), `SIDEBAR_FLIP_SELECTOR 缺少关键叶级行 ${required}`);
  }
  assert.equal(parts.includes('.a-tp'), false, 'SIDEBAR_FLIP_SELECTOR 不得含裸 .a-tp，避免与外层 .a-tpw 父子嵌套叠加位移');
  assert.equal(parts.includes('.a-grp'), false, 'SIDEBAR_FLIP_SELECTOR 不得含整组 .a-grp，避免与内部 .a-grph/.a-tpw 嵌套叠加');
  assert.match(sideSrc, /useFlip<HTMLDivElement>\(SIDEBAR_FLIP_SELECTOR,\s*true,\s*SIDEBAR_FLIP_SCOPE\)/u, 'Sidebar 须以独立作用域挂载 SIDEBAR_FLIP_SELECTOR');
  assert.match(sideSrc, /data-testid="side-group-hidden-calm"[\s\S]{0,180}className="a-gfoot-note"\s+title=\{`已隐藏 \$\{sel\.hiddenCalmCount\} 个静默话题`\}/u, '静默提示行须提供完整文案 title 供窄侧栏悬停查看');
  // 1b. 侧栏接线核查：组级「重新隐藏 / 收起」按钮点击须经 clearRetainedNow 触发 setRetainRev，且所有非搜索分组（含历史专项）全部传入 retainedKeys
  assert.match(
    sideSrc,
    /const clearRetainedNow = useCallback\(\(\): void => \{\s*if \(retainCtrlRef\.current\?\.clearSilent\(\)\) setRetainRev\(\(n: number\) => n \+ 1\);\s*\}, \[\]\);/u,
    'clearRetainedNow 须在 clearSilent() 返回 true 时触发 setRetainRev 重画侧栏',
  );
  assert.match(
    sideSrc,
    /btn\.matches\('\[data-testid="side-group-hide-calm"\], \[data-testid="side-group-collapse"\]'\)\)\s*\{\s*clearRetainedNow\(\);/u,
    '组级重新隐藏与收起按钮点击须调用 clearRetainedNow，确保分组当场收到空 retainedKeys',
  );
  const groupTags = [...sideSrc.matchAll(/<(ProjectGroup|ButlerGroup|ChatGroup)\b[\s\S]*?\/>/gu)].map((m) => m[0]);
  const nonFilteringGroups = groupTags.filter((tag) => !/\bfiltering\b/u.test(tag));
  assert.ok(nonFilteringGroups.length >= 5, `预期至少 5 处非搜索态分组渲染点（含历史专项），实际 ${nonFilteringGroups.length}`);
  for (const tag of nonFilteringGroups) {
    assert.match(tag, /\bretainedKeys=/u, `非搜索态分组漏传 retainedKeys：\n${tag.slice(0, 160)}`);
  }

  // 2. 窄侧栏 .a-gfoot-calm / .a-gfoot-note / .a-gfoot-btn / .a-gfoot-done 单行与省略 AST 校验
  const root = postcss.parse(cssSrc);
  const rules = new Map();
  root.walkRules((rule) => {
    const decls = Object.fromEntries(rule.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value.trim()]));
    for (const sel of rule.selectors) {
      rules.set(sel.replace(/\s+/gu, ' ').trim(), { ...(rules.get(sel.replace(/\s+/gu, ' ').trim()) ?? {}), ...decls });
    }
  });
  const calm = rules.get('.cv:not(.m) .a-side .a-gfoot-calm');
  assert.ok(calm, 'desktop-v4.css 须声明 .a-gfoot-calm 规则');
  assert.equal(calm['justify-content'], 'space-between');
  assert.equal(calm['min-height'], '28px');

  const note = rules.get('.cv:not(.m) .a-side .a-gfoot-note');
  assert.ok(note, 'desktop-v4.css 须声明 .a-gfoot-note 规则防止图标按块级折行');
  assert.equal(note.display, 'inline-flex');
  assert.equal(note['align-items'], 'center');
  assert.equal(note['min-width'], '0');
  assert.equal(note['white-space'], 'nowrap');

  const noteSpan = rules.get('.cv:not(.m) .a-side .a-gfoot-note > span');
  assert.ok(noteSpan, 'desktop-v4.css 须为 .a-gfoot-note > span 配置单行省略');
  assert.equal(noteSpan['white-space'], 'nowrap');
  assert.equal(noteSpan['text-overflow'], 'ellipsis');
  assert.equal(noteSpan.overflow, 'hidden');

  const noteSvg = rules.get('.cv:not(.m) .a-side .a-gfoot-note svg');
  assert.ok(noteSvg, 'desktop-v4.css 须锁定 .a-gfoot-note svg 尺寸与 flex: none');
  assert.equal(noteSvg.width, '12px');
  assert.equal(noteSvg.height, '12px');
  assert.equal(noteSvg.flex, 'none');

  const footBtn = rules.get('.cv:not(.m) .a-side .a-gfoot-btn');
  assert.ok(footBtn, 'desktop-v4.css 须声明 .a-gfoot-btn');
  assert.equal(footBtn['white-space'], 'nowrap');
  assert.equal(footBtn.flex, 'none');

  const footDone = rules.get('.cv:not(.m) .a-side .a-gfoot-done');
  assert.ok(footDone, 'desktop-v4.css 须声明 .a-gfoot-done 单行省略');
  assert.equal(footDone['white-space'], 'nowrap');
  assert.equal(footDone['text-overflow'], 'ellipsis');
});
