// 切页的方向（T1002 第二期，cv/pageMotion.ts 的 motionOf）：手机进出二级页左右推、一级页之间瞬切（T1081），电脑只淡入，同一页换页签不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { backStep, FADE_MS, FRAMES, hidePhoneTabs, isKeyboardOpen, kbPreOpen, KB_PRE_MS, keyboardFitState, motionOf, nextKeyboardBaseline, PUSH_MS } from '../client/src/cv/pageMotion.ts';
import { createBackgroundInertLock } from '../client/src/cv/bgInert.ts';
import { composerMaxHeight } from '../client/src/cv/composerText.ts';

const T = '/topics/abc';
const P = '/projects/p1';

test('手机：从看板、大厅点进话题、专项详情是推入', () => {
  assert.equal(motionOf('/', T, false, true), 'push');
  assert.equal(motionOf('/butler', P, false, true), 'push');
  assert.equal(motionOf('/projects', P, false, true), 'push');
});

test('手机：后退、返回键的兜底跳转是推回来', () => {
  assert.equal(motionOf(T, '/', true, true), 'back');
  assert.equal(motionOf(T, '/', false, true), 'back');
  assert.equal(motionOf(P, '/projects', true, true), 'back');
});

test('手机：话题之间往前是推入，往回是推回', () => {
  assert.equal(motionOf(T, '/topics/xyz', false, true), 'push');
  assert.equal(motionOf('/topics/xyz', T, true, true), 'back');
});

test('手机：底部两标签（消息 / 看板）之间瞬切，进入二级全屏会话为推入', () => {
  assert.equal(motionOf('/', '/lobby', false, true), 'none');
  assert.equal(motionOf('/lobby', '/', false, true), 'none');
  assert.equal(motionOf('/lobby', '/butler', false, true), 'push');
  assert.equal(motionOf('/butler', '/lobby', false, true), 'back');
  assert.equal(motionOf('/lobby', '/settings', false, true), 'push');
  assert.equal(motionOf('/settings', '/lobby', true, true), 'back');
});

test('同一页里换页签不动：电脑上设置的各页、专项的简报和对话、记忆的两段', () => {
  assert.equal(motionOf('/settings/config', '/settings/quota', false, false), 'none');
  assert.equal(motionOf(P, `${P}/chat`, false, true), 'none');
  assert.equal(motionOf(`${P}/chat`, P, true, false), 'none');
  assert.equal(motionOf('/settings/memory', '/settings/memory/paths', false, true), 'none');
});

test('手机：设置首页是二级列表，点进一类是推入、返回是推回；两标签之间瞬切', () => {
  assert.equal(motionOf('/settings', '/settings/config', false, true), 'push');
  assert.equal(motionOf('/settings/config', '/settings', true, true), 'back');
  assert.equal(motionOf('/settings/config', '/settings', false, true), 'back', '返回键没有上一页时跳到设置首页');
  assert.equal(motionOf('/settings', '/schedules', false, true), 'push');
  assert.equal(motionOf('/lobby', '/search', false, true), 'push');
  assert.equal(motionOf('/', '/lobby', false, true), 'none', '消息大厅与看板为底部两标签，瞬切');
});

test('电脑：换页算作淡入，但不真动（T1081 二期：以前每次切页给整块主栏跑 90 毫秒淡入，把主栏提成全屏合成层）', async () => {
  assert.equal(motionOf('/', T, false, false), 'fade');
  assert.equal(motionOf(T, '/', true, false), 'fade');
  const { readFileSync } = await import('node:fs');
  const src = readFileSync(new URL('../client/src/cv/pageMotion.ts', import.meta.url), 'utf8');
  assert.match(src, /if \(m === 'none' \|\| \(m === 'fade' && !phone\)\) return;/u, '电脑上 fade 不起动画');
});

test('动效收短（T1081，二期再收）：二级页推入推回不超过 100 毫秒、起点不透明、只推 10%；电脑淡入不从全透明开始', () => {
  assert.ok(PUSH_MS <= 100, `推入 ${PUSH_MS} 毫秒`);
  assert.match(String(FRAMES.push[0].transform), /translate3d\(10%/u);
  assert.equal(FRAMES.push[0].opacity, 1);
  assert.equal(FRAMES.back[0].opacity, 1);
  assert.ok(FRAMES.fade[0].opacity >= 0.5, '淡入起点不是全透明');
  assert.ok(FADE_MS <= 100);
});

test('手机二级纯净全屏页隐藏底栏（仅 / 与 /lobby 展示底部两标签），软键盘弹起挂 kb-open 并收紧输入限高', () => {
  assert.equal(hidePhoneTabs('/'), false);
  assert.equal(hidePhoneTabs('/lobby'), false);
  assert.equal(hidePhoneTabs('/butler'), true);
  assert.equal(hidePhoneTabs('/topics/abc'), true);
  assert.equal(hidePhoneTabs('/projects/p1'), true);
  assert.equal(hidePhoneTabs('/projects/p1/chat'), true);
  // 所有二级页均不画底部两标签：管家、话题、专项、设置首页与子页、周期任务、搜索、新话题
  for (const p of ['/settings', '/settings/general', '/settings/memory/paths', '/schedules', '/search', '/new', '/topics', '/projects']) {
    assert.equal(hidePhoneTabs(p), true, p);
  }
  for (const p of ['/newer', '/searching']) assert.equal(hidePhoneTabs(p), false, p);

  // 软键盘弹起、收起、捏合缩放（iOS visualViewport 缩小）
  assert.deepEqual(keyboardFitState(true, 844, { height: 420, offsetTop: 18, scale: 1 }), { open: true, height: '420px', top: '18px' });
  assert.deepEqual(keyboardFitState(false, 844, { height: 420, offsetTop: 0, scale: 1 }), { open: false, height: '', top: '' });
  assert.deepEqual(keyboardFitState(true, 844, { height: 820, offsetTop: 0, scale: 1 }), { open: false, height: '', top: '' });
  assert.deepEqual(keyboardFitState(true, 844, { height: 420, offsetTop: 0, scale: 1.5 }), { open: false, height: '', top: '' });

  // Android adjustResize：innerHeight 与 visualViewport.height 同步缩小（差值为 0），依赖无键盘基线识别
  const b0 = nextKeyboardBaseline(null, 390, 844, 844, true);
  assert.deepEqual(b0, { width: 390, height: 844 });
  const bResize = nextKeyboardBaseline(b0, 390, 430, 430, false);
  assert.equal(bResize.height, 844, '同宽度下软键盘挤矮不冲掉基线高度');
  assert.deepEqual(keyboardFitState(true, 430, { height: 430, offsetTop: 0, scale: 1 }, bResize.height), { open: true, height: '430px', top: '0px' });
  assert.deepEqual(keyboardFitState(true, 780, { height: 780, offsetTop: 0, scale: 1 }, bResize.height), { open: false, height: '', top: '' }, '地址栏收放 64px 不误判键盘');
  // 屏幕旋转到横屏（宽度变化 > 40px）：重置基线为横屏高度，避免误把横屏当键盘
  const bLand = nextKeyboardBaseline(b0, 844, 390, 390, false);
  assert.deepEqual(bLand, { width: 844, height: 390 });
  assert.deepEqual(keyboardFitState(true, 390, { height: 390, offsetTop: 0, scale: 1 }, bLand.height), { open: false, height: '', top: '' });

  // 手机软键盘弹起时（含 iOS visualViewport 与 Android adjustResize kbOpen=true），编辑区限高收紧到 48–132px
  const kbH = composerMaxHeight({
    desktop: false, big: false, innerHeight: 844, visualHeight: 360, convHeight: 300,
    chromeHeight: 68, belowHeight: 40, elTop: 160, inConv: true,
  });
  assert.ok(kbH >= 48 && kbH <= 132, `键盘态输入区限高 ${kbH}px 应在 48–132px 内`);
  const androidKbH = composerMaxHeight({
    desktop: false, big: false, innerHeight: 430, visualHeight: 430, convHeight: 378,
    chromeHeight: 68, belowHeight: 40, elTop: 220, inConv: true, kbOpen: true,
  });
  assert.ok(androidKbH >= 48 && androidKbH <= 132, `Android adjustResize 键盘态限高 ${androidKbH}px 应在 48–132px 内`);
  const normalH = composerMaxHeight({
    desktop: true, big: false, innerHeight: 900, visualHeight: 900, convHeight: 800,
    chromeHeight: 80, belowHeight: 40, elTop: 500, inConv: true,
  });
  assert.equal(normalH, 360);
});

test('页头返回键：站内有上一页就后退，从链接直接打开的换成上一级、不压新页', () => {
  assert.deepEqual(backStep(3, '/projects/p1'), { delta: -1 });
  assert.deepEqual(backStep(0, '/projects/p1'), { to: '/projects/p1' });
  assert.deepEqual(backStep(undefined, '/projects'), { to: '/projects' });
  // 从飞书卡片打开专项里的话题：话题（idx 0）→ 换成专项页（仍是 idx 0）→ 再按返回换成专项一览，不再退回话题
  const first = backStep(0, '/projects/p1');
  assert.ok('to' in first);
  assert.deepEqual(backStep(0, '/projects'), { to: '/projects' });
});

test('手机：新话题也是二级页，进去推入', () => {
  assert.equal(motionOf('/butler', '/new', false, true), 'push');
  assert.equal(motionOf('/new', '/butler', true, true), 'back');
});

test('键盘：点进输入框后一小会儿，可视区还没变矮也先按键盘开着收起底栏；过了这会儿还没弹出来就放回来', () => {
  assert.equal(kbPreOpen(true, 0), true);
  assert.equal(kbPreOpen(true, KB_PRE_MS - 1), true);
  assert.equal(kbPreOpen(true, KB_PRE_MS), false);
  assert.equal(kbPreOpen(false, 10), false, '没在打字');
  assert.equal(kbPreOpen(true, -1), false, '还没聚焦过');
});

test('弹层背景 inert 引用计数锁：多层弹层叠加时逐层释放才解冻主容器，重复释放幂等', () => {
  const attrs = new Map();
  const el = {
    inert: false,
    setAttribute: (k, v) => attrs.set(k, v),
    removeAttribute: (k) => attrs.delete(k),
  };
  const lock = createBackgroundInertLock(() => el);
  assert.equal(lock.depth(), 0);
  const r1 = lock.acquire();
  assert.equal(el.inert, true);
  assert.equal(attrs.get('aria-hidden'), 'true');
  assert.equal(lock.depth(), 1);
  const r2 = lock.acquire();
  assert.equal(el.inert, true);
  assert.equal(lock.depth(), 2);
  r1();
  r1(); // 重复释放不把计数减穿
  assert.equal(el.inert, true, '还有第 2 层弹层开着，主容器保持 inert');
  assert.equal(lock.depth(), 1);
  r2();
  assert.equal(el.inert, false, '全部弹层关闭后恢复可交互');
  assert.equal(attrs.has('aria-hidden'), false);
  assert.equal(lock.depth(), 0);
});

test('键盘收起原子清理与主题同步：退出 kb-open 清 --app-h/--app-top，store 同步 html/body/theme-color，Toaster 在 .cv 内显式传主题', async () => {
  const { readFileSync } = await import('node:fs');
  const read = (p) => readFileSync(new URL(`../client/src/${p}`, import.meta.url), 'utf8');
  assert.equal(isKeyboardOpen(), false);
  const pm = read('cv/pageMotion.ts');
  assert.match(pm, /removeProperty\('--app-h'\)/u);
  assert.match(pm, /removeProperty\('--app-top'\)/u);
  assert.match(pm, /data-kb/u);
  const store = read('cv/store.ts');
  assert.match(store, /#FAFAFB/u);
  assert.match(store, /#17181A/u);
  assert.match(store, /document\.body\.style\.backgroundColor/u);
  assert.match(store, /theme-color/u);
  const sonner = read('components/ui/sonner.tsx');
  assert.doesNotMatch(sonner, /from\s+['"]next-themes['"]/u, '不再依赖无 Provider 的 next-themes');
  assert.match(sonner, /ui\.light \? 'light' : 'dark'/u);
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /<Toaster \/>/u);
  const mount = read('mountApp.tsx');
  assert.doesNotMatch(mount, /<Toaster/u, 'Toaster 已从 body 根移入 .cv 子树');
});

test('手机 /docs/* 二级文档页隐藏底栏，从话题/专项进入为推入、返回为推回', () => {
  for (const p of ['/docs/note/topic/abc', '/docs/artifact/abc/j1/a1', '/docs/canvas/abc/k1/0']) {
    assert.equal(hidePhoneTabs(p), true, `${p} 须隐藏手机底部两标签栏`);
    assert.equal(motionOf(T, p, false, true), 'push', `从话题进 ${p} 应为推入`);
    assert.equal(motionOf(p, T, false, true), 'back', `从 ${p} 回话题应为推回`);
    assert.equal(motionOf(P, p, false, true), 'push', `从专项进 ${p} 应为推入`);
    assert.equal(motionOf(p, P, false, true), 'back', `从 ${p} 回专项应为推回`);
  }
  assert.equal(hidePhoneTabs('/docsify'), false, '不误伤同前缀非 /docs 路由');
});
