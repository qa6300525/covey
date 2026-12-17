// 对话区跟随到底的防回归检查（T603：在做的话题持续刷新时，滚轮往上滑失败）。跑：npm run test:scroll
// 模拟一个滚动区：在做的一轮每次刷新多出一段内容，跟随时程序拉到底；你在中间往上滚，断言不被拉回、总览不被程序的滚动收起。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as F from '../client/src/cv/scrollFollow.ts';
import { computeFeedWindow, WINDOW_MAX_MOBILE } from '../client/src/cv/feedWindow.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

/** 一个滚动区，照 Conversation.tsx 的接法驱动 scrollFollow：浏览器的滚动事件是异步的，这里在每次改 top 后立刻派发 */
class Feed {
  constructor({ height, client, follow = true }) {
    this.height = height;
    this.client = client;
    this.top = follow ? Math.max(0, height - client) : 0;
    this.s = F.start(follow, this.top);
    this.userAt = -1e9;
    this.now = 0;
    this.overview = 'expanded';
  }
  get m() { return { top: this.top, height: this.height, client: this.client }; }
  get distance() { return F.distance(this.m); }
  apply(step) {
    this.s = step.s;
    if (step.overview) this.overview = step.overview === 'compact' ? 'compact' : 'expanded';
  }
  setTop(v) {
    const t = Math.max(0, Math.min(v, this.height - this.client));
    const changed = t !== this.top;
    this.top = t;
    return changed;
  }
  fire() { this.apply(F.scrolled(this.s, this.m, this.now - this.userAt < 800)); }
  /** 在做的一轮刷新：内容变长，跟随时程序拉到底（Conversation.tsx 的 pull） */
  grow(by) {
    this.now += 2000;
    this.height += by;
    if (!this.s.follow) return;
    const before = this.top;
    if (this.setTop(this.height)) {
      this.s = F.pulled(this.s, before, this.top);
      this.fire();
    }
  }
  /** 滚轮：先有 wheel 事件（intent），浏览器再分几帧平滑滚过去，每帧一个滚动事件；中途可能插进一次刷新 */
  wheel(dy, { frames = 4, refreshAt = -1, refreshBy = 40 } = {}) {
    this.now += 16;
    this.userAt = this.now;
    this.apply(F.intent(this.s, dy < 0 ? 'up' : 'down', this.m));
    for (let i = 0; i < frames; i += 1) {
      this.now += 16;
      if (i === refreshAt) this.grow(refreshBy), (this.userAt = this.now);
      if (this.setTop(this.top + dy / frames)) this.fire();
    }
  }
  /** 拖滚动条：没有 wheel 事件，只有按下和一串滚动事件 */
  drag(to) {
    this.now += 16;
    this.userAt = this.now;
    const step = (to - this.top) / 5;
    for (let i = 0; i < 5; i += 1) {
      this.now += 16;
      this.userAt = this.now;
      if (this.setTop(this.top + step)) this.fire();
    }
  }
}

test('手机长对话：离底 80px 前后反复滑动，末屏不反复卸载和补回消息', () => {
  const keys = Array.from({ length: 72 }, (_, i) => `turn-${i}`);
  const heights = new Map(keys.map((key, i) => [key, 115.25 + (i % 5) * 85.5]));
  const height = [...heights.values()].reduce((sum, h) => sum + h, 0);
  const client = 543;
  const windowAt = (d, followBottom) => computeFeedWindow({
    keys, heights, desktop: false, viewportHeight: client, scrollTop: height - client - d, followBottom,
  });
  const bottom = windowAt(0, true);
  assert.equal(bottom.start, keys.length - WINDOW_MAX_MOBILE);
  let state = F.start(true, height - client);
  const latest = [];
  for (const d of [3, 79, 80, 83, 150, 81, 78, 82, 15, 0]) {
    const metrics = { top: height - client - d, height, client };
    state = F.scrolled(state, metrics, true).s;
    latest.push(F.showLatest(state, metrics));
    assert.deepEqual(windowAt(d, state.follow), bottom, `距底 ${d}px，切换跟随也应保留同一批消息`);
  }
  assert.deepEqual(latest, [true, true, true, true, true, true, false, true, false, false]);
  const earlier = windowAt(5400, false);
  assert.ok(earlier.end < keys.length && earlier.start > 0, '回看历史时窗口仍可前移');
  const mounted = keys.slice(earlier.start, earlier.end).reduce((sum, key) => sum + heights.get(key), 0);
  assert.equal(earlier.topSpacerPx + mounted + earlier.bottomSpacerPx, height, '换窗后含小数的实测高度守恒');
});

test('换窗以整组高度占位，滑窗和回到最新使用同一个跟随决定', () => {
  const css = readFileSync(join(CV, 'covey.css'), 'utf8');
  const conv = readFileSync(join(CV, 'Conversation.tsx'), 'utf8');
  assert.match(css, /\.fw-item\s*\{[^}]*display:\s*flow-root/u, '首尾外边距不能折叠到测量盒外');
  assert.match(conv, /nextFollow: boolean = isFollowing\(\)/u, '不要再单独用距底距离覆盖用户的上翻意图');
  assert.match(conv, /if \(windowResult\.bottomSpacerPx > 0\) return onFollowOnSend\(\)/u, '不要平滑滚过未挂载的消息');
});

test('手机慢拖：小于单帧阈值的位移可累计，反向也能识别', () => {
  let origin = 300;
  const directions = [];
  for (const y of [302, 301, 303, 305, 304, 302, 300]) {
    const dir = F.touchDir(origin, y);
    if (dir) {
      directions.push(dir);
      origin = y;
    }
  }
  assert.deepEqual(directions, ['up', 'down']);
  assert.equal(F.touchDir(null, 302), null);
  assert.equal(F.touchDir(300, undefined), null);
});

test('在做的话题持续刷新时往上滚：位置不被拉回，出现「回到最新」', () => {
  const f = new Feed({ height: 2400, client: 500 });
  for (let i = 0; i < 3; i += 1) f.grow(60);
  assert.equal(f.distance, 0, '跟随时新内容贴底');
  // 一格滚轮只有 60px，还在 NEAR_BOTTOM 里：旧代码这里仍算“在底部”，下一次刷新就拉回去
  f.wheel(-60, { refreshAt: 1 });
  const top = f.top;
  assert.equal(f.s.follow, false, '往上滚马上停止跟随');
  for (let i = 0; i < 10; i += 1) f.grow(80);
  assert.equal(f.top, top, '持续刷新不改你的位置');
  assert.ok(F.showLatest(f.s, f.m), '离开底部有「回到最新」');
});

test('往下滚回底部附近恢复跟随', () => {
  const f = new Feed({ height: 2400, client: 500 });
  f.wheel(-400);
  f.grow(100);
  assert.equal(f.s.follow, false);
  f.wheel(f.distance - 30);
  assert.ok(f.distance < F.NEAR_BOTTOM);
  assert.equal(f.s.follow, true, '回到底部附近恢复跟随');
  f.grow(100);
  assert.equal(f.distance, 0, '恢复后新内容又贴底');
  assert.equal(F.showLatest(f.s, f.m), false);
});

test('拖滚动条往上：停止跟随；拖回底：恢复', () => {
  const f = new Feed({ height: 3000, client: 600 });
  f.drag(1000);
  assert.equal(f.s.follow, false);
  f.grow(200);
  assert.equal(f.top, 1000);
  f.drag(f.height - f.client);
  assert.equal(f.s.follow, true);
});

test('跟随拉到底不算你往下滚：总览不被收起（T603 的根因）', () => {
  // 内容只比滚动区高一点：总览一收起，滚动区就滚不动了
  const f = new Feed({ height: 487, client: 456 });
  f.top = 0;
  f.s = F.start(true, 0);
  f.userAt = f.now; // 你刚动过滚轮
  f.grow(40); // 刷新，程序拉到底（71px）
  assert.equal(f.overview, 'expanded', '程序的滚动不能收起总览');
  assert.equal(f.s.downBy, 0);
});

test('总览收起后滚动区滚不动了，往上滚仍能展开', () => {
  const f = new Feed({ height: 600, client: 600 });
  f.overview = 'compact';
  f.wheel(-100); // 滚不动，没有滚动事件
  assert.equal(f.overview, 'expanded');
});

test('你往下滚才收起总览，滚回顶上展开', () => {
  const f = new Feed({ height: 3000, client: 500, follow: false });
  f.wheel(200);
  assert.equal(f.overview, 'compact');
  f.wheel(-300);
  assert.equal(f.top, 0);
  assert.equal(f.overview, 'expanded');
});

test('内容只多出一点时不收起总览（收起后滚不动会被夹回顶上又展开，来回跳）', () => {
  const f = new Feed({ height: 487, client: 316, follow: false });
  f.wheel(171);
  assert.equal(f.distance, 0);
  assert.equal(f.overview, 'expanded');
});

test('点「回到最新」：平滑滚动途中不断跟随，到了继续贴底', () => {
  const f = new Feed({ height: 3000, client: 500 });
  f.wheel(-1500);
  assert.equal(f.s.follow, false);
  f.s = F.home(f.s);
  const to = f.height - f.client;
  for (let i = 1; i <= 6; i += 1) {
    f.now += 50;
    if (f.setTop(f.top + (to - f.top) / (7 - i))) f.fire(); // 不是你的输入
    assert.equal(f.s.follow, true, `平滑滚动第 ${i} 帧仍在跟随`);
  }
  f.grow(100);
  assert.equal(f.distance, 0);
  // 途中你又往上滚：打断
  f.wheel(-300);
  f.s = F.home(f.s);
  f.wheel(-100);
  assert.equal(f.s.follow, false);
  assert.equal(f.s.homing, false);
});

test('到底了还往下滚：恢复跟随（不会再有滚动事件）', () => {
  const f = new Feed({ height: 3000, client: 500 });
  f.wheel(-30);
  assert.equal(f.s.follow, false);
  f.wheel(30);
  assert.equal(f.distance, 0);
  f.wheel(100);
  assert.equal(f.s.follow, true);
});

test('点开一轮让内容变长：不在底部附近就停止跟随', () => {
  const f = new Feed({ height: 2000, client: 500 });
  f.height += 900; // 点开第 1 轮
  f.s = F.clickedResize(f.s, f.m);
  assert.equal(f.s.follow, false);
  f.grow(100);
  assert.notEqual(f.distance, 0);
});

test('Conversation.tsx 接法：用 scrollFollow，不再自己按 800ms 窗口判断收起，也没有旧的 atBottom', () => {
  const conv = readFileSync(join(CV, 'Conversation.tsx'), 'utf8');
  const hook = readFileSync(join(CV, 'useScrollFollow.ts'), 'utf8');
  assert.match(conv, /from '\.\/useScrollFollow'/u);
  assert.match(hook, /from '\.\/scrollFollow'/u);
  assert.doesNotMatch(`${conv}\n${hook}`, /atBottom/u);
  assert.match(hook, /F\.pulled\(/u, '程序拉到底要记进 ownTop');
  assert.match(conv, /onWheel=\{onWheel\}/u);
  assert.match(conv, /回到最新/u);
  // 全站：别处不能再写“设 scrollTop 到 scrollHeight”的自动贴底
  for (const name of ['TopicPage.tsx', 'ButlerPage.tsx', 'ProjectPage.tsx', 'Timeline.tsx', 'Waterfall.tsx', 'TopicOverview.tsx']) {
    assert.doesNotMatch(readFileSync(join(CV, name), 'utf8'), /scrollTop\s*=\s*[^=;]*scrollHeight/u, `${name} 自己贴底`);
  }
});

test('上翻看旧消息后发出新消息：立即恢复跟随并拉到最新，后续流式输出继续贴底', () => {
  const f = new Feed({ height: 3000, client: 500 });
  f.wheel(-1200);
  assert.equal(f.s.follow, false);
  assert.ok(F.showLatest(f.s, f.m));
  // 用户在输入框发出一句新话：恢复跟随并拉到底
  f.s = F.sent(f.s);
  assert.equal(f.s.follow, true);
  assert.equal(f.s.homing, false);
  f.grow(80); // 新消息气泡挂载
  assert.equal(f.distance, 0, '发出新消息后立即贴到最底');
  assert.equal(F.showLatest(f.s, f.m), false, '「回到最新」按钮随之收起');
  f.grow(140); // 模型开始流式回复
  assert.equal(f.distance, 0, '后续模型回复继续自动贴底');
});

test('键盘方向', () => {
  assert.equal(F.keyDir('PageUp'), 'up');
  assert.equal(F.keyDir(' ', true), 'up');
  assert.equal(F.keyDir(' '), 'down');
  assert.equal(F.keyDir('a'), null);
});

test('后退回到离开时的位置：离底部远不跟随（刷新不把你拉走、给「回到最新」），离底部近照常跟随', () => {
  // 回到中间：程序设的 scrollTop 认成自己的，不当成你在滚
  const mid = { top: 1200, height: 3000, client: 500 };
  let s = F.restored(mid.top, mid);
  assert.equal(s.follow, false);
  assert.equal(s.ownTop, 1200);
  assert.ok(F.showLatest(s, mid));
  const step = F.scrolled(s, mid, false);
  assert.equal(step.cause, 'own');
  assert.equal(step.overview, null);
  assert.equal(step.s.follow, false);
  // 回到底部附近：接着跟随
  const low = { top: 2460, height: 3000, client: 500 };
  s = F.restored(low.top, low);
  assert.equal(s.follow, true);
  assert.equal(F.showLatest(s, low), false);
});

test('手机抽屉点「话题」打开时回到顶部，不再强制跳到中段 #side-topics（T162）', () => {
  const shell = readFileSync(join(CV, 'Shell.tsx'), 'utf8');
  assert.doesNotMatch(shell, /getElementById\(`side-\$\{ui\.focus\}`\)\?\.scrollIntoView/u, '不再按 ui.focus=topics 把抽屉滚到中段 #side-topics');
  assert.match(shell, /if \(!drawer \|\| !open\) return;[\s\S]*?if \(scroller\.current\) scroller\.current\.scrollTop = 0;[\s\S]*?\}, \[drawer, open, ui\.focus\]\);/u, '仅在手机抽屉打开切换时回到顶部，不依赖快照刷新');
});

test('问题卡露在可视区里不画「回到最新」；短对话不贴底留白；运行态旋转加载环与降级齐备（T162）', () => {
  const view = { top: 52, bottom: 660 };
  assert.equal(F.questionInView(null, view), false, '没有问题卡照旧');
  assert.equal(F.questionInView({ top: 640, bottom: 980 }, view), true, '只露出上沿 20px');
  assert.equal(F.questionInView({ top: 100, bottom: 500 }, view), true, '整块在可视区里');
  assert.equal(F.questionInView({ top: -400, bottom: 300 }, view), true, '长问题卡只看到中间一段');
  assert.equal(F.questionInView({ top: 700, bottom: 1000 }, view), false, '问题卡还在下方：按钮照常');
  assert.equal(F.questionInView({ top: 660, bottom: 1000 }, view), false, '上沿正好贴底边不算露出');
  assert.equal(F.questionInView({ top: -300, bottom: 52 }, view), false, '问题卡已滚出上方');

  const hook = readFileSync(join(CV, 'useScrollFollow.ts'), 'utf8');
  const conv = readFileSync(join(CV, 'Conversation.tsx'), 'utf8');
  const css = readFileSync(join(CV, 'covey.css'), 'utf8');
  assert.match(hook, /setAskSeen\(F\.questionInView\(/u);
  assert.match(conv, /\{latest && !askSeen \?/u);
  assert.doesNotMatch(css, /\.cv \.feed>\.col\{margin-top:auto\}/u, '去掉短对话贴底留白');
  assert.match(css, /\.cv \.dot\.tone-running[\s\S]*?animation:spin/u, '恢复运行态旋转加载环');
  assert.match(css, /prefers-reduced-motion:reduce[\s\S]*?\.cv \.dot\.tone-running/u, '保留减少动效降级');
});

test('手机端 PWA 走正常流 100vh 避开 iOS fixed 59pt 截断，底栏相对 .app 贴底且收紧底部安全区（T162）', () => {
  const mob = readFileSync(join(CV, 'mobile-native.css'), 'utf8');
  const shell = readFileSync(join(CV, 'Shell.tsx'), 'utf8');
  assert.match(mob, /--safe-bottom:\s*env\(safe-area-inset-bottom,\s*0px\);[\s\S]*?--tabbar-safe:\s*max\(0px,\s*calc\(var\(--safe-bottom\) - 14px\)\);[\s\S]*?--tabbar:\s*calc\(52px \+ var\(--tabbar-safe\)\);/u, '--tabbar 使用收紧后的 --tabbar-safe');
  assert.match(mob, /@media \(display-mode: standalone\), \(display-mode: fullscreen\)[\s\S]*?\.cv\.m\s*\{[\s\S]*?position:\s*relative;[\s\S]*?height:\s*100vh;/u, 'standalone 模式下 .cv.m 走正常流 100vh 铺满物理整屏');
  assert.match(mob, /html\.covey-standalone \.cv\.m\s*\{[\s\S]*?position:\s*relative;[\s\S]*?height:\s*100vh;/u, 'navigator.standalone 兜底同步走 100vh');
  assert.match(mob, /\.cv\.m \.app\s*\{[\s\S]*?position:\s*relative;[\s\S]*?height:\s*100%;/u, '.app 作为底栏与抽屉的定位容器');
  assert.match(mob, /\.cv\.m \.nb-tabs\s*\{[\s\S]*?position:\s*absolute;[\s\S]*?bottom:\s*0;[\s\S]*?height:\s*var\(--tabbar\);[\s\S]*?padding:\s*4px 4px calc\(4px \+ var\(--tabbar-safe\)\);/u, '底栏相对 .app 贴紧底边且高度与 --tabbar 一致');
  assert.match(mob, /\.cv\.m\.kb-open\s*\{[\s\S]*?position:\s*fixed;[\s\S]*?height:\s*var\(--vvh,\s*100%\);/u, '键盘弹起时切回 fixed 跟随可视区');
  assert.match(mob, /\.cv\.m\.kb-open\s*\{[\s\S]*?--tabbar:\s*0px;/u, '键盘弹起时 --tabbar 归零');
  assert.match(shell, /document\.documentElement\.classList\.toggle\('covey-standalone',\s*standalone\)/u, 'Shell 同步检测 standalone 状态');
  assert.doesNotMatch(mob, /\.cv\.m \.nb-tabs::after/u, '不再依赖易被裁切的伪元素遮底缝');
});

test('手机话题页顶部进度栏与对话区不共用同级 key，且按当前会话最新任务取步骤（T162）', () => {
  const page = readFileSync(join(CV, 'TopicPage.tsx'), 'utf8');
  const ov = readFileSync(join(CV, 'TopicOverview.tsx'), 'utf8');
  assert.match(page, /<MobileStatus\s+key=\{`mstat:\$\{key\}`\}\s+topicKey=\{key\}\s*\/>/u, 'MobileStatus 需使用独立前缀 key，避免与同级 Conversation 冲突导致残留叠加');
  assert.match(page, /<Conversation\s+key=\{`conv:\$\{key\}`\}/u, 'Conversation 需使用独立前缀 key');
  assert.match(ov, /const latestTurn:\s*TurnView \| undefined = live \?\? last;\s*const plan:\s*PlanItem\[\] = latestTurn\?\.plan \?\? \[\];/u, '进度步骤仅取当前会话最新任务，不跨轮借用旧任务步骤');
});

test('T387 零跳动：pulled 同步 lastTop、ownActive 短期程序滚动令牌与非用户收缩不断跟', () => {
  // 1) pulled 同步更新 lastTop，防止后续异步帧计算虚假 delta
  let s = F.start(true, 100);
  s = F.pulled(s, 100, 420);
  assert.equal(s.ownTop, 420);
  assert.equal(s.lastTop, 420);

  // 2) 程序拉底后、异步 onScroll 到达前内容又增高导致 scrollTop 偏移 >=2px：ownActive=true 仍判为 own，不收总览、不断跟随
  const stepOwn = F.scrolled(s, { top: 460, height: 1200, client: 500 }, true, { ownActive: true });
  assert.equal(stepOwn.cause, 'own');
  assert.equal(stepOwn.overview, null);
  assert.equal(stepOwn.s.follow, true);

  // 3) 跟随时非用户触发的内容收缩（浏览器夹回 scrollTop），即使 800ms 内刚点过页面也不得误判为用户上翻断跟
  const beforeShrink = F.start(true, 1500);
  const stepShrink = F.scrolled(beforeShrink, { top: 1200, height: 1700, client: 500 }, true, { heightShrunk: true });
  assert.equal(stepShrink.cause, 'other');
  assert.equal(stepShrink.s.follow, true, '非用户收缩夹回 scrollTop 不得断开自动跟随');

  // 4) covey.css .feed 必须禁浏览器原生 overflow-anchor 避免与 JS holdPlace/restorePlace 互相打架
  const css = readFileSync(join(CV, 'covey.css'), 'utf8');
  assert.match(css, /\.cv \.feed\{[^}]*overflow-anchor:\s*none/u, '.feed 须设 overflow-anchor: none');
});
