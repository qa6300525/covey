// 手机布局原语的几处判断（cv/m/gesture.ts）：底部弹层往下拖多少算关、横滑框两头要不要渐隐。
// 平台浮标在不在（cv/platformBadge.ts）：认 #root 下平台工具包挂的那颗胶囊，电脑和手机视口两种名字都认。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  SHEET_CLOSE_DY,
  SHEET_DIR_LOCK_RATIO,
  SHEET_FLICK_DY,
  beginSheetBodyDrag,
  hasActiveSelection,
  hscrollFade,
  moveSheetBodyDrag,
  sheetDragClose,
  sheetDragOffset,
  sheetScrimOpacity,
} from '../client/src/cv/m/gesture.ts';
import { BADGE_SELECTOR, badgeElementIn, badgeIn, badgeStateOf, measureBadgeInset } from '../client/src/cv/platformBadge.ts';

const require = createRequire(import.meta.url);
const ts = require('typescript');
const HERE = dirname(fileURLToPath(import.meta.url));

test('底部弹层：往下拖够远就关，往上拖、拖一点点不关', () => {
  assert.equal(sheetDragClose(SHEET_CLOSE_DY, 2000), true);
  assert.equal(sheetDragClose(SHEET_CLOSE_DY - 1, 2000), false);
  assert.equal(sheetDragClose(-200, 100), false);
  assert.equal(sheetDragClose(0, 10), false);
});

test('底部弹层：轻轻往下一甩也关，太短的抖动不算', () => {
  assert.equal(sheetDragClose(40, 50), true);
  assert.equal(sheetDragClose(SHEET_FLICK_DY - 1, 5), false);
  assert.equal(sheetDragClose(40, 400), false);
  assert.equal(sheetDragClose(40, 0), false);
});

test('横滑框：两头还有藏着的内容才渐隐，滑到头那一头不隐', () => {
  assert.deepEqual(hscrollFade(0, 300, 300), { start: false, end: false });
  assert.deepEqual(hscrollFade(0, 300, 300.6), { start: false, end: false });
  assert.deepEqual(hscrollFade(0, 300, 900), { start: false, end: true });
  assert.deepEqual(hscrollFade(200, 300, 900), { start: true, end: true });
  assert.deepEqual(hscrollFade(600, 300, 900), { start: true, end: false });
  assert.deepEqual(hscrollFade(599.5, 300, 900), { start: true, end: false });
});

test('平台浮标：电脑和手机视口两种名字都认，别的节点不算', () => {
  const root = (attr) => ({ querySelector: (sel) => (sel === BADGE_SELECTOR && attr && /-watermark(-mobile)?$/u.test(attr) ? {} : null) });
  assert.equal(badgeIn(root('x-watermark')), true);
  assert.equal(badgeIn(root('x-watermark-mobile')), true);
  assert.equal(badgeIn(root('')), false);
  assert.equal(badgeIn(null), false);
  assert.match(BADGE_SELECTOR, /\$="-watermark"\]/u);
  assert.match(BADGE_SELECTOR, /\$="-watermark-mobile"\]/u);
});

test('Sheet 基于 Base UI Drawer 封装：挂载到 .cv、接 usePaneClose 与 RouteCloseGuard，不因父层重渲染抢焦点', () => {
  const sheetPath = join(HERE, '..', 'client', 'src', 'cv', 'm', 'Sheet.tsx');
  const src = readFileSync(sheetPath, 'utf8');
  assert.match(src, /from '@base-ui\/react\/drawer'/u, 'Sheet.tsx 须基于 Base UI Drawer');
  assert.match(src, /container=\{cvContainer\}/u, 'Sheet.tsx Portal 须挂在 .cv 内');
  assert.match(src, /usePaneClose/u, 'Sheet.tsx 须接入保活页失活自动关闭');
  assert.match(src, /RouteCloseGuard/u, 'Sheet.tsx 须默认接入切路由自动关闭');
  assert.match(src, /swipeDirection="down"/u, 'Sheet.tsx 须启用下滑跟手关闭');
  assert.match(src, /finalFocus=\{handleFinalFocus\}/u, 'Sheet.tsx 须显式保护焦点还原');
});

test('底部抽屉正文滚顶接管下拉关闭：scrollTop<=0 接管、1.3 方向锁定、选区保护与阻尼回弹', () => {
  assert.equal(SHEET_DIR_LOCK_RATIO, 1.3);

  // 1. 正在选字保护：非折叠且有选中文本时拒绝接管
  assert.equal(hasActiveSelection({ isCollapsed: false, toString: () => '选中的文字' }), true);
  assert.equal(hasActiveSelection({ isCollapsed: true, toString: () => '' }), false);
  assert.equal(hasActiveSelection({ isCollapsed: false, toString: () => '   ' }), false);
  assert.equal(hasActiveSelection(null), false);

  // 2. scrollTop > 0 时不允许接管下拉关闭
  const notAtTop = beginSheetBodyDrag({ x: 120, y: 200, at: 100, atTop: false, selecting: false });
  assert.equal(notAtTop, null, '正文未滚到顶部时不得启动下拉关闭手势');

  // 3. 正在选字时不启动接管
  const selectingStart = beginSheetBodyDrag({ x: 120, y: 200, at: 100, atTop: true, selecting: true });
  assert.equal(selectingStart, null, '存在文本选区时不得启动下拉关闭手势');

  // 4. 横滑或斜滑（dy / |dx| < 1.3）锁为原生滚动，不劫持横向滑块
  const horiz = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  assert.ok(horiz);
  const horizStep = moveSheetBodyDrag(horiz, { x: 130, y: 235, at: 130, atTop: true, selecting: false });
  assert.equal(horizStep.state.mode, 'scroll', 'dy=35, dx=30（比值 1.17 < 1.3）必须让给滚动');
  assert.equal(horizStep.offset, 0);

  // 5. 向上拖（dy < 0）锁为滚动
  const up = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  const upStep = moveSheetBodyDrag(up, { x: 101, y: 185, at: 120, atTop: true, selecting: false });
  assert.equal(upStep.state.mode, 'scroll');

  // 6. 滚到顶后竖直向下拖（dy / |dx| >= 1.3）接管拖拽并平滑阻尼 + 联动遮罩透明度
  const down = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  const lockStep = moveSheetBodyDrag(down, { x: 105, y: 220, at: 130, atTop: true, selecting: false });
  assert.equal(lockStep.state.mode, 'drag', 'dy=20, dx=5（比值 4 >= 1.3）必须接管下拉关闭');
  assert.ok(lockStep.offset > 0 && lockStep.offset <= 20);
  const farStep = moveSheetBodyDrag(lockStep.state, { x: 108, y: 420, at: 260, atTop: true, selecting: false });
  assert.equal(farStep.state.mode, 'drag');
  assert.ok(farStep.offset < 220 && farStep.offset > SHEET_CLOSE_DY, '超过阈值后应带阻尼衰减而非生硬直拉');
  assert.ok(sheetDragOffset(220) < 220 && sheetDragOffset(0) === 0);
  assert.ok(sheetScrimOpacity(farStep.offset, 500) < 1 && sheetScrimOpacity(farStep.offset, 500) >= 0.35);

  // 7. Sheet.tsx 与 Base UI Drawer / primitives.css 接线守卫
  const sheetSrc = readFileSync(join(HERE, '..', 'client', 'src', 'cv', 'm', 'Sheet.tsx'), 'utf8');
  const primCss = readFileSync(join(HERE, '..', 'client', 'src', 'cv', 'm', 'primitives.css'), 'utf8');
  const uiCss = readFileSync(join(HERE, '..', 'client', 'src', 'components', 'ui', 'ui.css'), 'utf8');
  assert.match(sheetSrc, /swipeDirection="down"/u, 'Sheet.tsx 须交由 Base UI Drawer 处理下滑关闭');
  assert.match(uiCss, /--drawer-swipe-movement-y/u, 'ui.css 须由 Base UI 驱动跟手下滑');
  assert.match(uiCss, /\.ui-drawer\[data-swiping\]/u, 'ui.css 拖拽态须关闭过渡时长实现跟手');
  assert.match(primCss, /\.cv \.m-sheet\{[^}]*var\(--sa-b\)/u, 'primitives.css 须保留底部安全区');
  assert.doesNotMatch(primCss, /animation:m-sheet-in[^;]*(both|forwards)/u, '.m-sheet 入场动画不得锁住 transform');
});

test('托管右下角浮标：实测底部占用高度并驱动弹层与手机滚动列表末尾留白，隐藏或自托管零多余空白', () => {
  const fakeBadge = {
    getBoundingClientRect: () => ({ top: 799, bottom: 832, height: 33, width: 97 }),
  };
  const hiddenBadge = {
    getBoundingClientRect: () => ({ top: 0, bottom: 0, height: 0, width: 0 }),
  };
  const offscreenBadge = {
    getBoundingClientRect: () => ({ top: 900, bottom: 933, height: 33, width: 97 }),
  };
  const fakeRoot = {
    querySelector: (sel) => (sel === BADGE_SELECTOR ? fakeBadge : null),
  };
  assert.equal(badgeElementIn(fakeRoot), fakeBadge);
  assert.equal(badgeElementIn(null), null);
  assert.equal(measureBadgeInset(fakeBadge, 844), 45, '右下距底 12px、高 33px 的浮标占用底部 45px');
  assert.equal(measureBadgeInset(hiddenBadge, 844), 0);
  assert.equal(measureBadgeInset(offscreenBadge, 844), 0);
  assert.equal(measureBadgeInset(null, 844), 0);
  assert.deepEqual(badgeStateOf(fakeBadge, 844), { on: true, inset: 45 });
  assert.deepEqual(badgeStateOf(hiddenBadge, 844), { on: false, inset: 0 }, '浮标节点被隐藏时按不在处理，避免回落多留空白');
  assert.deepEqual(badgeStateOf(offscreenBadge, 844), { on: false, inset: 0 });
  assert.deepEqual(badgeStateOf(null, 844), { on: false, inset: 0 });

  const readCv = (rel) => readFileSync(join(HERE, '..', 'client', 'src', 'cv', rel), 'utf8');
  const shellTsx = readCv('Shell.tsx');
  const primCss = readCv('m/primitives.css');
  const shellCss = readCv('m/shell.css');
  const briefMobileCss = readCv('m/project-brief.css');
  const tokensCss = readCv('tokens.css');

  assert.match(tokensCss, /--wm-clear-y:\s*48px/u, 'tokens.css 须提供托管水印竖向兜底高度令牌');
  assert.match(shellTsx, /useBadgeInset\(\)/u, 'Shell 须订阅托管水印实测高度');
  assert.match(shellTsx, /'--wm-inset':/u, 'Shell 须在托管有水印时向 .cv 写入 --wm-inset');
  assert.match(
    primCss,
    /\.cv\.has-plat-badge \.m-sheet\s*\{[^}]*padding-bottom:\s*calc\(max\(var\(--sa-b\),\s*var\(--wm-inset,\s*var\(--wm-clear-y\)\)\)\s*\+\s*var\(--sp-2\)\)/u,
    '底部弹层在托管有水印时须取安全区与水印实测高度较大值并留间距',
  );
  assert.match(primCss, /\.cv\.m\.kb-open \.m-sheet\{padding-bottom:0\}/u, '软键盘弹起时底部弹层须回收底留白');
  assert.match(
    shellCss,
    /\.cv\.m\.notabs\.has-plat-badge\s*:is\(\.tl-page,\s*\.pl-page,\s*\.pm-scroll,\s*\.scroll\)\s*\{[^}]*padding-bottom:\s*calc\(var\(--sp-8\)\s*\+\s*max\(var\(--sa-b\),\s*var\(--wm-inset,\s*var\(--wm-clear-y\)\)\)\)/u,
    '无底栏手机滚动列表在托管有水印时须仅在列表末尾叠出浮标占高',
  );
  assert.match(
    shellCss,
    /\.cv\.m\.notabs\.has-plat-badge \.st-wrap\s*\{[^}]*padding-bottom:\s*calc\(var\(--sp-6\)\s*\+\s*max\(var\(--sa-b\),\s*var\(--wm-inset,\s*var\(--wm-clear-y\)\)\)\)/u,
    '设置/额度/周期滚动列表在托管有水印时须仅在列表末尾叠出浮标占高',
  );
  assert.doesNotMatch(shellCss, /\.has-plat-badge[^{]*\{[^}]*margin-bottom:/u, '列表页不得因浮标常驻底边 margin-bottom 空带');
  assert.match(
    briefMobileCss,
    /\.cv\.m\.notabs\.has-plat-badge \.bo-grid\{padding-bottom:calc\(var\(--sp-8\)\s*\+\s*max\(var\(--sa-b\),\s*var\(--wm-inset,\s*var\(--wm-clear-y\)\)\)\)\}/u,
    '专项简报在托管有水印时须仅在末尾叠出浮标占高',
  );
});

test('手机话题顶栏、发给按钮条、网页签连接态与四项小控件尺寸与对比度守卫', () => {
  const readCv = (rel) => readFileSync(join(HERE, '..', 'client', 'src', 'cv', rel), 'utf8');
  const headTsx = readCv('Head.tsx');
  const topicTsx = readCv('TopicPage.tsx');
  const mV4Css = readCv('m/mobile-v4.css');
  const targetTsx = readCv('ActivityTargetBar.tsx');
  const roomCss = readCv('room-split.css');
  const browserTsx = readCv('BrowserTabPage.tsx');
  const browserCss = readCv('browser-tab.css');
  const sidebarTsx = readCv('Sidebar.tsx');
  const baseCss = readCv('base-shell.css');
  const briefOneTsx = readCv('ProjectBriefOne.tsx');
  const briefOneCss = readCv('briefone.css');
  const schedCss = readCv('schedules.css');
  const briefCss = readCv('brief.css');
  const pkgJson = JSON.parse(readFileSync(join(HERE, '..', 'package.json'), 'utf8'));

  // 1. 手机话题顶栏：标题可展开看全名并返回专项，仅接管态常驻网页入口，进度、笔记与网页签收进更多
  assert.match(headTsx, /data-testid="mobile-head-toggle"/u);
  assert.match(headTsx, /data-testid="mobile-head-expand"/u);
  assert.match(topicTsx, /browserControl === 'need_human' && onOpenBrowser/u, '手机顶栏仅在需要接手时常驻网页签入口');
  assert.doesNotMatch(topicTsx, /data-testid="mobile-note-btn"/u, '手机顶栏不再常驻笔记按钮');
  assert.doesNotMatch(topicTsx, /data-testid="mobile-artifacts-btn"/u, '手机顶栏不再常驻进度/产物按钮');
  assert.match(topicTsx, /data-testid="topic-more-browser"/u, '更多面板须提供网页签入口');
  assert.match(topicTsx, /const moreBadgeCount:\s*number\s*=\s*ruleCount\s*\+\s*\(noteSupported \? noteUnsentCount : 0\)/u, '更多按钮小红点须计入待发笔记数');
  assert.doesNotMatch(topicTsx, /内置网页签/u, '界面文案按名词表统一称“网页签”');
  assert.doesNotMatch(mV4Css, /\.m-conv-proj-btn\b/u, '已废弃的 .m-conv-proj-btn 须清理');
  assert.match(mV4Css, /\.cv\.m \.m-conv-proj-link\s*\{[^}]*min-height:\s*var\(--hit\)/u, '展开面板的返回专项链接须不少于 44px 高');

  // 2. 发给一排按钮：横滚容器内靠真实 44px 外层按钮承接点击，聚焦环画在内层防横滚裁切
  assert.match(targetTsx, /className="act-target-chip-in"/u);
  assert.match(targetTsx, /className="act-target-pick-in"/u);
  assert.doesNotMatch(roomCss, /\.act-target-chip::after/u, '横滚容器内快捷收件人按钮不得再靠 ::after 撑高');
  assert.match(roomCss, /\.cv\.m \.act-target-chip\s*\{[^}]*min-height:\s*var\(--hit\)/u);
  assert.match(roomCss, /\.cv \.act-target-chip:focus-visible \.act-target-chip-in\s*\{[^}]*outline:/u);

  // 3. 网页签顶部连接状态：外层按钮承接热区（桌面 >= 24px、手机 >= 44px），内层只显状态与箭头
  assert.match(browserTsx, /className="bt-conn-btn"[\s\S]*data-testid="browser-conn-pill"/u);
  assert.match(browserTsx, /className="bt-conn-btn"[\s\S]*data-testid="browser-mobile-conn-pill"/u);
  assert.match(browserCss, /\.cv \.bt-conn-btn\s*\{[^}]*min-height:\s*24px/u);
  assert.match(browserCss, /\.cv\.m \.bt-conn-btn\s*\{[^}]*min-height:\s*var\(--hit\)/u);
  assert.match(browserCss, /\.cv \.bt-link-btn\s*\{[^}]*min-height:\s*24px/u);

  // 4. 四项小控件与 stylelint 脚本引号
  assert.match(sidebarTsx, /className="kbd-btn"/u);
  assert.match(baseCss, /\.cv \.kbd-btn\s*\{[^}]*min-height:\s*24px/u);
  assert.match(briefOneTsx, /data-testid="brief-view-list"/u);
  assert.match(briefOneCss, /\.cv \.bo-view button\s*\{[^}]*min-height:\s*24px/u);
  assert.match(schedCss, /\.cv \.sc-ed \.mc-sel,\.cv \.sc-time\{min-height:var\(--hit\);height:var\(--hit\)\}/u);
  assert.match(briefCss, /\.cv \.pb-s-check\{--c:var\(--accent-t\);--c-bg:var\(--accent-bg\)\}/u);
  assert.match(briefCss, /background:var\(--c-bg,/u);
  assert.equal(pkgJson.scripts.stylelint, 'stylelint "client/src/**/*.css" --quiet');
});
