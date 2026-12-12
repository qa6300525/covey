// 看大图的缩放和取图结果（cv/zoom.ts、cv/TurnImages.tsx 的 gotOf）：用户反馈手机上图放不大、刚发的图显示“已过期，网页上只留 90 天”。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { RETRY_MS, createImagePool, gotOf, keep, notLoaded, retryAfterMs } from '../client/src/cv/imageGot.ts';
import { FIT, MAX_SCALE, SWIPE_PX, TAP_SCALE, clampView, fitScaleForRotation, isDoubleTap, normalizeRotation, pinch, rotatedBox, swipeOf, toggleAt, transformOf, wheelScale, zoomAt, zoomed } from '../client/src/cv/zoom.ts';

const CV_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

const stage = { w: 390, h: 700 };
const img = { w: 320, h: 690 }; // 手机竖截图放进舞台

const near = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;

test('放大到点的位置：那一处图不动', () => {
  const p = { x: 100, y: -200 };
  const v = zoomAt(FIT, 2, p);
  // 图上原来在 p 的那一点：(p - x) / s 不变
  assert.ok(near((p.x - v.x) / v.s, p.x));
  assert.ok(near((p.y - v.y) / v.s, p.y));
});

test('收进范围：倍数 1 到最大，图比舞台大的一边不露空白，小的一边居中', () => {
  assert.deepEqual(clampView({ s: 0.5, x: 30, y: 40 }, stage, img), FIT);
  assert.equal(clampView({ s: 99, x: 0, y: 0 }, stage, img).s, MAX_SCALE);
  const v = clampView({ s: 2, x: 9999, y: -9999 }, stage, img);
  assert.equal(v.x, (320 * 2 - 390) / 2);
  assert.equal(v.y, -(690 * 2 - 700) / 2);
  const wide = clampView({ s: 1.1, x: 50, y: 0 }, stage, { w: 300, h: 200 });
  assert.equal(wide.x, 0, '放大后还比舞台窄：横向居中');
});

test('双指捏合：两指拉开一倍就放大一倍，图跟着两指中点走', () => {
  const v = pinch(FIT, { x: -50, y: 0 }, { x: 50, y: 0 }, { x: -100, y: 0 }, { x: 100, y: 0 });
  assert.ok(near(v.s, 2));
  assert.ok(near(v.x, 0) && near(v.y, 0), '中点没动');
  const moved = pinch(FIT, { x: -50, y: 0 }, { x: 50, y: 0 }, { x: -40, y: 30 }, { x: 60, y: 30 });
  assert.ok(near(moved.s, 1));
  assert.ok(near(moved.x, 10) && near(moved.y, 30), '两指一起挪：图跟着挪');
});

test('双击：没放大就放到 TAP_SCALE 倍，放大了就回原样', () => {
  const v = toggleAt(FIT, { x: 0, y: 100 }, stage, img);
  assert.equal(v.s, TAP_SCALE);
  assert.ok(zoomed(v));
  assert.deepEqual(toggleAt(v, { x: 0, y: 0 }, stage, img), FIT);
});

test('两下点击：300 毫秒、30 像素以内才算双击', () => {
  assert.equal(isDoubleTap(null, { t: 0, x: 0, y: 0 }), false);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 250, x: 10, y: 10 }), true);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 400, x: 0, y: 0 }), false);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 100, x: 80, y: 0 }), false);
});

test('没放大时左右滑换一张：要够远、以横向为主', () => {
  assert.equal(swipeOf(-SWIPE_PX - 1, 10), 1);
  assert.equal(swipeOf(SWIPE_PX + 1, 0), -1);
  assert.equal(swipeOf(20, 0), 0);
  assert.equal(swipeOf(80, 120), 0, '竖着滑不换');
});

test('滚轮：往上放大、往下缩小，触控板捏合（带 Ctrl）更灵', () => {
  assert.ok(wheelScale(1, -100, false) > 1);
  assert.ok(wheelScale(2, 100, false) < 2);
  assert.ok(wheelScale(1, -10, true) > wheelScale(1, -10, false));
});

test('变换写法', () => {
  assert.equal(transformOf({ s: 2, x: 10, y: -5 }), 'translate3d(10.0px, -5.0px, 0) scale(2.0000)');
});

test('取图结果：只有 410 是过期；404 是网页上没有、其余是暂时取不到，都写“没加载出来”、不记住、稍后再取', () => {
  assert.equal(gotOf(410), 'gone');
  assert.equal(gotOf(404), 'missing');
  for (const st of [undefined, 0, 500, 502, 503, 429]) assert.equal(gotOf(st), 'failed');
  assert.equal(notLoaded('missing'), true);
  assert.equal(notLoaded('failed'), true);
  assert.equal(notLoaded('gone'), false);
  assert.equal(notLoaded(null), false);
  assert.equal(keep('gone'), true);
  assert.equal(keep({ url: 'blob:x' }), true);
  assert.equal(keep('missing'), false);
  assert.equal(keep('failed'), false);
  assert.ok(RETRY_MS.length >= 2 && RETRY_MS.every((ms, i) => i === 0 || ms > RETRY_MS[i - 1]), '越等越久');
});

test('Retry-After 解析：支持秒数和 HTTP 日期，非法或缺失时回退默认等待时长', () => {
  assert.equal(retryAfterMs({ 'retry-after': '5' }, 2000), 5000);
  assert.equal(retryAfterMs({ 'Retry-After': '0' }, 2000), 500, '低于下限时钳制到 500ms');
  assert.equal(retryAfterMs({ 'retry-after': '999' }, 2000), 60_000, '高于上限时钳制到 60s');
  const now = Date.parse('2026-12-07T06:00:00Z');
  assert.equal(retryAfterMs({ 'retry-after': 'Mon, 07 Dec 2026 06:00:08 GMT' }, 2000, now), 8000);
  assert.equal(retryAfterMs({ 'retry-after': 'bad-value' }, 2000, now), 2000);
  assert.equal(retryAfterMs(undefined, 2000, now), 2000);
});

test('图片缓存池：引用计数保护仍在显示的图不被容量淘汰，卸载后按 LRU 回收，同时限制并发数与取消排队', async () => {
  const revoked = [];
  const started = [];
  const gates = new Map();
  const pool = createImagePool({
    limit: 2,
    maxConcurrent: 2,
    fetchImage: (id) => {
      started.push(id);
      return new Promise((resolve) => {
        gates.set(id, resolve);
      });
    },
    revoke: (u) => revoked.push(u),
  });

  // 同时请求 3 张：并发上限 2，第 3 张排队不立刻发请求
  const l1 = pool.acquire('a:thumb', 'a');
  const l2 = pool.acquire('b:thumb', 'b');
  const l3 = pool.acquire('c:thumb', 'c');
  assert.deepEqual(started, ['a', 'b'], '并发上限为 2，第 3 张先排队');
  assert.equal(pool.stats().queued, 1);

  // c 还在排队时组件卸载：直接取消排队，不发多余请求
  l3.release();
  const r3 = await l3.promise;
  assert.equal(r3.got, 'failed');
  assert.equal(pool.stats().queued, 0);

  // a、b 加载成功并仍挂载在 DOM（refs === 1）
  gates.get('a')({ got: { url: 'blob:a' } });
  gates.get('b')({ got: { url: 'blob:b' } });
  assert.deepEqual((await l1.promise).got, { url: 'blob:a' });
  assert.deepEqual((await l2.promise).got, { url: 'blob:b' });
  await new Promise((r) => setTimeout(r, 0));

  // 再加载第 3 张 d，超过 limit=2，但 a 和 b 都在显示中（refs=1），绝不能吊销它们
  const l4 = pool.acquire('d:thumb', 'd');
  gates.get('d')({ got: { url: 'blob:d' } });
  assert.deepEqual((await l4.promise).got, { url: 'blob:d' });
  assert.deepEqual(revoked, [], '所有在显图片都受引用计数保护，不吊销');

  // 重新命中 a（LRU 移到尾部）后释放多余租约与 b：淘汰队头且闲置的 b，保住刚命中的 a
  const l1b = pool.acquire('a:thumb', 'a');
  await l1b.promise;
  l1b.release(); // refs: 2 -> 1（a 已移到 LRU 尾部）
  l2.release(); // refs: 1 -> 0（b 在队头且闲置，超限时先淘汰 b）
  assert.deepEqual(revoked, ['blob:b'], '卸载到 refs=0 且超限时淘汰最久未用的 b，保留刚命中的 a');
  assert.equal(pool.stats().size, 2);

  // 单持有者卸载后失效或直接失效：旧租约释放后才吊销损坏的 blob 地址
  pool.invalidate('a:thumb', 'blob:a');
  assert.equal(revoked.includes('blob:a'), false, '仍有持有者未释放时不提前吊销旧地址');
  l1.release();
  assert.ok(revoked.includes('blob:a'), '最后一个旧持有者释放后才真正吊销旧地址');
});

test('图片缓存池多持有者破图恢复：失效只脱离旧条目，绝不扣错新条目引用计数或误吊销新图', async () => {
  const revoked = [];
  let seq = 0;
  const pool = createImagePool({
    limit: 2,
    maxConcurrent: 2,
    fetchImage: async (id) => {
      seq += 1;
      return { got: { url: `blob:${id}:${seq}` } };
    },
    revoke: (u) => revoked.push(u),
  });

  // A 和 B 共同持有同一张图的第 1 份链接
  const leaseA = pool.acquire('x:thumb', 'x');
  const leaseB = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseA.promise).got, { url: 'blob:x:1' });
  assert.deepEqual((await leaseB.promise).got, { url: 'blob:x:1' });

  // B 报告 blob:x:1 破图并重拉拿到 blob:x:2，同时释放旧租约 B
  pool.invalidate('x:thumb', 'blob:x:1');
  leaseB.release();
  assert.deepEqual(revoked, [], 'A 仍在使用旧条目，此时不吊销 blob:x:1');

  const leaseB2 = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseB2.promise).got, { url: 'blob:x:2' });

  // A 后来卸载，只应释放自己持有的旧条目并吊销 blob:x:1，不能影响 B2 正在展示的 blob:x:2
  leaseA.release();
  assert.deepEqual(revoked, ['blob:x:1'], '旧条目归零后仅吊销 blob:x:1');

  // 即使后续新图超容量触发淘汰，blob:x:2 的引用计数仍为 1，绝不会被淘汰吊销
  const other1 = pool.acquire('y:thumb', 'y');
  const other2 = pool.acquire('z:thumb', 'z');
  await other1.promise;
  await other2.promise;
  other1.release();
  other2.release();
  assert.equal(revoked.includes('blob:x:2'), false, 'B2 仍在显示中的 blob:x:2 不得被误吊销');

  // 对已经切换为 blob:x:2 的 key 误传过期 badUrl（blob:x:1）时，直接忽略不破坏新条目
  pool.invalidate('x:thumb', 'blob:x:1');
  const leaseC = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseC.promise).got, { url: 'blob:x:2' }, '过期的 badUrl 不会清掉当前有效条目');
  leaseC.release();
  leaseB2.release();
});

test('clampView 兜底未加载零尺寸与非法坐标，并保证宽图/超宽图/超长图放大拖动可触达左右与上下边缘', () => {
  // 图片未解码完成（offsetWidth/offsetHeight 为 0）或传入 NaN 坐标时必须安全回退 FIT，不能产生 NaN 变换
  assert.deepEqual(clampView({ s: TAP_SCALE, x: 120, y: -40 }, { w: 390, h: 680 }, { w: 0, h: 0 }), FIT);
  assert.deepEqual(clampView({ s: TAP_SCALE, x: 120, y: -40 }, { w: 0, h: 680 }, { w: 374, h: 226 }), FIT);
  const cleanNan = clampView({ s: 2, x: Number.NaN, y: Number.POSITIVE_INFINITY }, { w: 390, h: 680 }, { w: 374, h: 226 });
  assert.equal(Number.isFinite(cleanNan.x) && Number.isFinite(cleanNan.y), true);
  assert.deepEqual(cleanNan, { s: 2, x: 0, y: 0 });

  // 390px 手机舞台上的宽图（1520x920 按宽适配为 374x226）：放大后往左/右拖到头，左右边缘均精确贴合视口 0..390
  const phoneStage = { w: 390, h: 680 };
  const wideFit = { w: 374, h: 226 };
  const rightEdge = clampView({ s: TAP_SCALE, x: -9999, y: 0 }, phoneStage, wideFit);
  const leftEdge = clampView({ s: TAP_SCALE, x: 9999, y: 0 }, phoneStage, wideFit);
  const scaledW = wideFit.w * rightEdge.s;
  assert.ok(near(phoneStage.w / 2 + rightEdge.x + scaledW / 2, phoneStage.w), '拖到最右边缘时图右缘必须完整落进视口右侧');
  assert.ok(near(phoneStage.w / 2 + leftEdge.x - scaledW / 2, 0), '拖到最左边缘时图左缘必须完整落进视口左侧');
  assert.equal(rightEdge.y, 0, '放大后高度未超舞台时保持垂直居中');

  // 超宽横图（2400x320 -> 374x50）放到最大倍数同样精确触达左右边缘、垂直居中
  const ultraWide = { w: 374, h: 50 };
  const uwRight = clampView({ s: MAX_SCALE, x: -9999, y: 999 }, phoneStage, ultraWide);
  assert.ok(near(phoneStage.w / 2 + uwRight.x + (ultraWide.w * MAX_SCALE) / 2, phoneStage.w));
  assert.equal(uwRight.y, 0);

  // 超长竖图（600x2400 -> 170x680）放大后可完整触达上下左右边缘
  const tallFit = { w: 170, h: 680 };
  const tallBottom = clampView({ s: TAP_SCALE, x: -9999, y: -9999 }, phoneStage, tallFit);
  assert.ok(near(phoneStage.w / 2 + tallBottom.x + (tallFit.w * TAP_SCALE) / 2, phoneStage.w));
  assert.ok(near(phoneStage.h / 2 + tallBottom.y + (tallFit.h * TAP_SCALE) / 2, phoneStage.h));

  // 达到最大倍数 MAX_SCALE 后继续放大（键盘 + / 滚轮 / 双指外扩）画面不得沿焦点反方向漂移
  const atMax = { s: MAX_SCALE, x: 100, y: -40 };
  const pushed = clampView(zoomAt(atMax, MAX_SCALE * 1.5, { x: 0, y: 0 }), phoneStage, wideFit);
  assert.deepEqual(pushed, atMax, '已达最大倍数后继续放大必须保持原位不漂移');
  const pinchedAtMax = clampView(
    pinch(atMax, { x: -50, y: 0 }, { x: 50, y: 0 }, { x: -120, y: 0 }, { x: 120, y: 0 }),
    phoneStage,
    wideFit,
  );
  assert.deepEqual(pinchedAtMax, atMax, '已达最大倍数后继续双指外扩保持原位不漂移');
});

test('灯箱专属样式表 lightbox.css 全量进 @layer、零裸色值，锁死单列宽度防超长标题与宽图撑出手机视口', () => {
  const cssPath = path.join(CV_DIR, 'lightbox.css');
  assert.ok(fs.existsSync(cssPath), '必须存在独立分层样式表 cv/lightbox.css');
  const css = fs.readFileSync(cssPath, 'utf8');
  assert.doesNotMatch(css, /(?<![\w-])#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/u, 'lightbox.css 不得写裸十六进制色值');

  const root = postcss.parse(css);
  const rulesByLayer = { ui: new Map(), phone: new Map() };
  const unlayered = [];
  root.walkRules((rule) => {
    let inKeyframes = false;
    let inReducedMotion = false;
    let layer = null;
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && /keyframes$/u.test(p.name)) inKeyframes = true;
      if (p.type === 'atrule' && p.name === 'media' && /prefers-reduced-motion/u.test(p.params)) inReducedMotion = true;
      if (p.type === 'atrule' && p.name === 'layer') layer = p.params.trim();
    }
    if (inKeyframes) return;
    if (!layer) {
      unlayered.push(rule.selector);
      return;
    }
    if (inReducedMotion) return;
    const bucket = rulesByLayer[layer];
    if (!bucket) return;
    for (const sel of rule.selectors) {
      const key = sel.trim();
      const map = bucket.get(key) || {};
      rule.each((d) => {
        if (d.type === 'decl') map[d.prop.toLowerCase()] = d.value.trim();
      });
      bucket.set(key, map);
    }
  });
  assert.deepEqual(unlayered, [], 'lightbox.css 所有样式规则必须写在 @layer 内');

  const lbx = rulesByLayer.ui.get('.lbx') || {};
  assert.equal(lbx['grid-template-columns'], 'minmax(0, 1fr)', '.lbx 必须显式限定单列轨道 minmax(0, 1fr)，禁止隐式 auto 列被子项撑出视口');
  assert.equal(lbx['grid-template-rows'], 'auto minmax(0, 1fr) auto');
  assert.equal(lbx.width, '100%');
  assert.equal(lbx['max-width'], '100%');
  assert.equal(lbx.overflow, 'hidden');

  const top = rulesByLayer.ui.get('.lbx-top') || {};
  assert.equal(top.width, '100%');
  assert.equal(top['max-width'], '100%');
  assert.equal(top['min-width'], '0');
  assert.equal(top.overflow, 'hidden');

  const note = rulesByLayer.ui.get('.lbx-note') || {};
  assert.equal(note['min-width'], '0');
  assert.equal(note.overflow, 'hidden');
  assert.equal(note['text-overflow'], 'ellipsis');
  assert.equal(note['white-space'], 'nowrap');

  const btn = rulesByLayer.ui.get('.lbx-btn') || {};
  assert.equal(btn.flex, 'none', '顶栏按钮必须 flex: none 防止被长说明压窄');
  const phoneBtn = rulesByLayer.phone.get('.lbx-btn') || {};
  assert.equal(phoneBtn.width, 'var(--hit)', '手机端灯箱顶栏按钮需达到 44px 触控热区');
  assert.equal(phoneBtn.height, 'var(--hit)');

  const stage = rulesByLayer.ui.get('.lbx-stage') || {};
  assert.equal(stage['grid-template-columns'], 'minmax(0, 1fr)');
  assert.equal(stage['grid-template-rows'], 'minmax(0, 1fr)');
  assert.equal(stage['min-width'], '0');
  assert.equal(stage['min-height'], '0');
  assert.equal(stage.width, '100%');
  assert.equal(stage['max-width'], '100%');
  assert.equal(stage.overflow, 'hidden');

  const stageImg = rulesByLayer.ui.get('.lbx-stage img') || {};
  assert.equal(stageImg['max-width'], '100%');
  assert.equal(stageImg['max-height'], '100%', '主图按舞台真实净高自适应，不再用写死 150px 偏移导致带安全区 iPhone 上下裁切');
  assert.equal(stageImg.width, 'auto');
  assert.equal(stageImg.height, 'auto');
  assert.equal(stageImg['object-fit'], 'contain');

  const strip = rulesByLayer.ui.get('.lbx-strip') || {};
  assert.equal(strip.width, '100%');
  assert.equal(strip['max-width'], '100%');
  assert.equal(strip['min-width'], '0');
  assert.equal(strip['overflow-x'], 'auto');
  assert.notEqual(strip['justify-content'], 'center', '多图缩略条禁止用不安全 justify-content: center 导致左端缩略图滑不到');
  assert.equal((rulesByLayer.ui.get('.lbx-strip > button:first-child') || {})['margin-left'], 'auto');
  assert.equal((rulesByLayer.ui.get('.lbx-strip > button:last-child') || {})['margin-right'], 'auto');
  const lbxAv = rulesByLayer.ui.get('.lbx.lbx-av') || {};
  assert.equal(lbxAv['padding-bottom'], '0', '头像灯箱底部安全区已由 .lbx-av-bar 承担，外层须清零防双倍安全区');
  const lbxAvStage = rulesByLayer.ui.get('.lbx.lbx-av .lbx-stage') || {};
  assert.equal(lbxAvStage['container-type'], 'size', '头像灯箱舞台须启用 container-type: size 供正圆按可用宽高压限');
  const lbxAvImg = rulesByLayer.ui.get('.lbx.lbx-av .lbx-stage img') || {};
  assert.equal(lbxAvImg['aspect-ratio'], '1', '头像灯箱图片须锁死 1:1 比例防止矮视口压扁成椭圆');
  assert.equal(lbxAvImg['object-fit'], 'cover');
  const lbxAvAct = rulesByLayer.ui.get('.lbx-av-act') || {};
  assert.equal(lbxAvAct.background, 'var(--btn-bg)', '灯箱更换头像按钮须用 --btn-bg 保证深浅双主题高对比度');
  const phoneAvAct = rulesByLayer.phone.get('.lbx-av-act') || {};
  assert.equal(phoneAvAct['min-height'], 'var(--hit)', '手机端灯箱更换头像按钮须达到 44px 触控热区');
});

test('ZoomStage、TurnImages 与 DraftLightbox 统一接入 lightbox.css、加载后重算边界与缩放控制', () => {
  const zoomStage = fs.readFileSync(path.join(CV_DIR, 'ZoomStage.tsx'), 'utf8');
  const turnImages = fs.readFileSync(path.join(CV_DIR, 'TurnImages.tsx'), 'utf8');
  const draftLightbox = fs.readFileSync(path.join(CV_DIR, 'DraftLightbox.tsx'), 'utf8');

  for (const [name, src] of [
    ['ZoomStage.tsx', zoomStage],
    ['TurnImages.tsx', turnImages],
    ['DraftLightbox.tsx', draftLightbox],
  ]) {
    assert.match(src, /import\s+['"]\.\/lightbox\.css['"];/u, `${name} 必须引入 lightbox.css`);
  }

  assert.match(zoomStage, /iw\s*<=\s*0\s*\|\|\s*ih\s*<=\s*0/u, 'ZoomStage.boxes 须跳过未加载完的零尺寸图片');
  assert.match(zoomStage, /onLoad=\{/u, 'ZoomStage 的 <img> 须在 onLoad 时重算缩放边界');
  assert.match(zoomStage, /ResizeObserver/u, 'ZoomStage 须监听舞台尺寸变化并重钳位缩放视图');
  assert.match(zoomStage, /stageRef\.current\?\.classList\.remove\('dragging'\)/u, '切图重置时须清理 dragging 光标态');

  assert.match(turnImages, /className=\{n > 1 \? 'lbx has-strip' : 'lbx'\}/u, '多图灯箱须挂 has-strip 以区分单图与多图安全区留白');
  assert.match(turnImages, /onClick=\{\(\) => \{ if \(!big\) onClose\(\); \}\}/u, '放大态点击安全区留白不得绕过 ZoomStage 误关灯箱');
  assert.match(draftLightbox, /ZoomHandle/u, 'DraftLightbox 须与 TurnImages 一致支持放大/复位控制');
  assert.match(draftLightbox, /onClick=\{\(\) => \{ if \(!big\) onClose\(\); \}\}/u, 'DraftLightbox 放大态点击安全区留白同样不得误关灯箱');
  assert.match(draftLightbox, /from '@\/components\/ui\/dialog'/u, 'DraftLightbox 须迁到 Base UI Dialog（内置滚动锁定、背景锁定与失活关闭）');
  assert.match(draftLightbox, /<RouteCloseGuard\b/u, 'DraftLightbox 须接入切路由自动关闭');
  assert.match(turnImages, /from '@\/components\/ui\/dialog'/u, 'TurnImages Lightbox 须迁到 Base UI Dialog');
  assert.match(turnImages, /<RouteCloseGuard\b/u, 'TurnImages Lightbox 须接入切路由自动关闭');
});

test('AvatarLightbox、79 高清头像池与默认不拦截导航契约：全量 480px、全员默认不放大、非导航显式开启、灯箱焦点与 Esc 避让 ⌘K', async () => {
  const { PROJECT_AVATARS } = await import('../shared/api.interface.ts');
  assert.equal(PROJECT_AVATARS.length, 79, '候选池应为 8 个几何同事 + 7 个高饱和旧头 + 64 个热梗共 79 个');
  assert.equal(new Set(PROJECT_AVATARS).size, 79, '候选池头像名不得重复');
  assert.equal(PROJECT_AVATARS.filter((n) => n.startsWith('bot-')).length, 8);
  assert.equal(PROJECT_AVATARS.filter((n) => n.startsWith('G-') || n.startsWith('sea-')).length, 7);
  assert.equal(PROJECT_AVATARS.filter((n) => n.startsWith('meme-')).length, 64);

  const avatarsDir = path.resolve(CV_DIR, '..', '..', '..', '..', 'covey', 'assets', 'avatars');
  for (const name of ['butler', ...PROJECT_AVATARS]) {
    const fp = path.join(avatarsDir, `${name}.png`);
    assert.ok(fs.existsSync(fp), `缺少头像资源 ${name}.png`);
    const head = fs.readFileSync(fp).subarray(0, 24);
    assert.equal(head.readUInt32BE(16), 480, `头像 ${name}.png 宽度须为 480px`);
    assert.equal(head.readUInt32BE(20), 480, `头像 ${name}.png 高度须为 480px`);
  }

  const avLightbox = fs.readFileSync(path.join(CV_DIR, 'AvatarLightbox.tsx'), 'utf8');
  assert.match(avLightbox, /import\s+['"]\.\/lightbox\.css['"];/u, 'AvatarLightbox 必须引入 lightbox.css');
  assert.match(avLightbox, /from '@\/components\/ui\/dialog'/u, 'AvatarLightbox 须迁到 Base UI Dialog（内置焦点陷阱、背景与滚动锁定）');
  assert.match(avLightbox, /<RouteCloseGuard\b/u, 'AvatarLightbox 挂在 Shell 顶层须接入切路由自动关闭');
  assert.match(avLightbox, /data-testid="avatar-lightbox"/u);
  assert.match(avLightbox, /data-testid="avatar-lightbox-change"/u);
  assert.match(avLightbox, /<ZoomStage\b/u);
  assert.match(avLightbox, /initialFocus=\{dialogRef\}/u, 'AvatarLightbox 打开后须能将焦点移入对话容器');
  assert.match(avLightbox, /finalFocus=\{handleFinalFocus\}/u, 'AvatarLightbox 关闭后仅在焦点未切走时归还触发元素');
  assert.match(avLightbox, /isDialogCoveredByHigherModal\(/u, 'AvatarLightbox 须避让更高层模态框（如 ⌘K）');
  assert.match(avLightbox, /window\.addEventListener\('keydown', key\);/u, 'AvatarLightbox 须在冒泡阶段监听按键，不得用捕获阶段截胡 ⌘K 的 Esc');
  assert.doesNotMatch(avLightbox, /window\.addEventListener\('keydown', key, true\)/u);
  for (const name of ['butler', ...PROJECT_AVATARS]) {
    assert.ok(avLightbox.includes(`'${name}':`) || avLightbox.includes(`${name}:`), `AVATAR_LABELS 缺少中文名：${name}`);
  }

  const roleAvatar = fs.readFileSync(path.join(CV_DIR, 'RoleAvatar.tsx'), 'utf8');
  assert.match(roleAvatar, /const canZoom:\s*boolean\s*=\s*zoom\s*\?\?\s*false;/u, 'RoleAvatar 默认必须关闭点击放大，防止拦截侧栏与手机大厅整行导航');
  assert.doesNotMatch(roleAvatar, /size\s*>=\s*18/u, '禁止按尺寸隐式开启点击放大');
  assert.match(roleAvatar, /e\.preventDefault\(\);\s*e\.stopPropagation\(\);/u, '显式开启放大时点击头像仍须阻止默认行为与冒泡');
  assert.match(roleAvatar, /openAvatarZoom\(/u);

  const roomBits = fs.readFileSync(path.join(CV_DIR, 'RoomBits.tsx'), 'utf8');
  assert.match(roomBits, /export const Who:[\s\S]*?zoom = false/u, 'Who 胶囊默认不开启头像放大，避免拦截 @ 候选与成员菜单点击');
  assert.match(roomBits, /export const RoleAvatar:[\s\S]*?zoom = false/u, 'RoomBits.RoleAvatar 默认不开启放大，由非导航发言处显式传 zoom');

  const conv = fs.readFileSync(path.join(CV_DIR, 'Conversation.tsx'), 'utf8');
  assert.match(conv, /<RoleAvatar who=\{\{ kind: f\.kind, avatar: f\.avatar, number: f\.number \}\} zoom \/>/u, '对话区发言人头像须显式开启放大');

  const butler = fs.readFileSync(path.join(CV_DIR, 'ButlerPage.tsx'), 'utf8');
  assert.match(butler, /<RoleAvatar name="butler" size=\{desktop \? 24 : 20\} zoom zoomLabel="管家" \/>/u, '管家页头头像须显式开启放大');

  const mobileLobby = fs.readFileSync(path.join(CV_DIR, 'MobileLobbyPage.tsx'), 'utf8');
  assert.doesNotMatch(mobileLobby, /<RoleAvatar[^>]*\bzoom\b/u, '手机大厅整行链接内的头像不得开启放大');
  assert.doesNotMatch(mobileLobby, /zoomLabel=/u, '手机大厅导航头像无需挂放大标签');

  const sidebar = fs.readFileSync(path.join(CV_DIR, 'Sidebar.tsx'), 'utf8');
  assert.doesNotMatch(sidebar, /<RoleAvatar[^>]*\bzoom(?:\s|\/|>|=)/u, '侧栏（含收起态管家与专项行）导航头像不得开启放大');

  const picker = fs.readFileSync(path.join(CV_DIR, 'ProjectAvatarPicker.tsx'), 'utf8');
  assert.match(picker, /import\s+['"]\.\/avatar-picker\.css['"];/u, '选择器须引入独立分层样式表 avatar-picker.css');
  assert.match(picker, /AVATAR_GROUPS/u, '选择器须按组呈现全部候选头像');
  assert.match(picker, /<RoleAvatar name=\{name\} size=\{DESKTOP_PICKER_GRID_SIZE\} zoom=\{false\}/u, '桌面选择器内部项须关闭放大并采用放大后的头像格');
  assert.match(picker, /<RoleAvatar name=\{name\} size=\{PHONE_PICKER_GRID_SIZE\} zoom=\{false\}/u, '手机选择器内部项须关闭放大并采用宽敞大格');
  assert.match(picker, /onMouseEnter=\{\(\) => setPreviewed\(name\)\}/u, '桌面选择器须支持鼠标悬停实时放大预览');
  assert.match(picker, /onFocus=\{\(\) => setPreviewed\(name\)\}/u, '桌面选择器须支持键盘焦点实时放大预览');
  assert.match(picker, /<Sheet\b[\s\S]*className="pj-av-sheet"/u, '手机端须改用底部面板并先点预览再确认选用');

  const proj = fs.readFileSync(path.join(CV_DIR, 'ProjectPage.tsx'), 'utf8');
  assert.match(proj, /openAvatarZoom\(/u, '专项页头点击头像须打开放大浮层');
  assert.match(proj, /onChangeAvatar:/u, '专项页头放大浮层须保留更换头像入口');
  assert.match(proj, /<RoleAvatar name=\{p\.avatar\} size=\{avSize\} zoom zoomLabel=/u, '不可编辑态专项页头头像也须显式开启放大');

  const sheet = fs.readFileSync(path.join(CV_DIR, 'm', 'Sheet.tsx'), 'utf8');
  assert.match(sheet, /isDialogCoveredByHigherModal\(popupRef\.current\)/u, '底层 Sheet 按 Esc 须避让叠在上方的灯箱或 ⌘K');

  const shell = fs.readFileSync(path.join(CV_DIR, 'Shell.tsx'), 'utf8');
  assert.match(shell, /<AvatarLightbox \/>/u, 'Shell 必须挂载 AvatarLightbox');
});

test('灯箱旋转 90°、边界缩放、底部工具栏（缩小/放大/1:1/旋转/下载原图）与多图回调接入', () => {
  assert.equal(normalizeRotation(0), 0);
  assert.equal(normalizeRotation(90), 90);
  assert.equal(normalizeRotation(-90), 270);
  assert.equal(normalizeRotation(450), 90);

  // 旋转 90°/270° 交换包围盒宽高并计算适配缩放比防裁切
  assert.deepEqual(rotatedBox({ w: 400, h: 200 }, 90), { w: 200, h: 400 });
  assert.deepEqual(rotatedBox({ w: 400, h: 200 }, 180), { w: 400, h: 200 });
  const rotFit = fitScaleForRotation({ w: 300, h: 220 }, { w: 300, h: 150 }, 90);
  assert.ok(near(rotFit, 220 / 300), '横图转 90° 高度超过舞台时应按比例缩小至完整可见');
  assert.equal(fitScaleForRotation({ w: 500, h: 500 }, { w: 200, h: 150 }, 90), 1);

  // transformOf 默认 0° 输出不变，非 0° 追加 rotate
  assert.equal(transformOf({ s: 2, x: 10, y: -5 }), 'translate3d(10.0px, -5.0px, 0) scale(2.0000)');
  assert.equal(transformOf({ s: 1.5, x: 0, y: 0 }, 90), 'translate3d(0.0px, 0.0px, 0) scale(1.5000) rotate(90deg)');

  // 旋转 90° 后拖动边界按旋转后的尺寸约束
  const clampedRot = clampView({ s: 2, x: 9999, y: -9999 }, { w: 300, h: 300 }, { w: 200, h: 100 }, MAX_SCALE, 90);
  assert.equal(clampedRot.x, 0, '转 90° 后宽 100*2=200 < 300 应水平居中');
  assert.equal(clampedRot.y, -(200 * 2 - 300) / 2, '转 90° 后高 200*2=400 > 300 应夹在垂直边缘');

  // TurnImages 导出 Lightbox、支持 SentImages.onOpen、底部工具栏含缩放/1:1/旋转/下载原图
  const tiSrc = fs.readFileSync(path.join(CV_DIR, 'TurnImages.tsx'), 'utf8');
  for (const marker of [
    'export const Lightbox',
    'export function lightboxDownloadName',
    'onOpen?: (index: number) => void',
    'data-testid="lbx-tools"',
    'data-testid="lbx-zoom-out"',
    'data-testid="lbx-zoom-in"',
    'data-testid="lbx-reset"',
    'data-testid="lbx-rotate"',
    'data-testid="lbx-download"',
    'data-testid="lbx-thumb-skel"',
  ]) {
    assert.ok(tiSrc.includes(marker), `TurnImages.tsx 缺少：${marker}`);
  }
  const lbxCss = fs.readFileSync(path.join(CV_DIR, 'lightbox.css'), 'utf8');
  assert.ok(lbxCss.includes('.lbx-thumb-skel'), 'lightbox.css 须提供远距缩略图柔和骨架占位样式');
  assert.match(lbxCss, /prefers-reduced-motion:\s*reduce[\s\S]*?\.lbx-thumb-skel/u, '骨架动画须尊重 prefers-reduced-motion');
});

test('灯箱捕获阶段方向键与 Esc 防穿透、标注器初始与取消文字草稿后恢复弹层焦点（B1 / S1 / S11）', () => {
  const turnImages = fs.readFileSync(path.join(CV_DIR, 'TurnImages.tsx'), 'utf8');
  const draftLightbox = fs.readFileSync(path.join(CV_DIR, 'DraftLightbox.tsx'), 'utf8');
  const annotator = fs.readFileSync(path.join(CV_DIR, 'ImageAnnotator.tsx'), 'utf8');

  // Base UI DialogPopup 在冒泡阶段对 ArrowLeft/ArrowRight 调 stopPropagation，两处图片灯箱须在捕获阶段拦截方向键
  for (const [name, src] of [['TurnImages.tsx', turnImages], ['DraftLightbox.tsx', draftLightbox]]) {
    assert.match(src, /window\.addEventListener\('keydown', key, true\);/u, `${name} 须在捕获阶段监听方向键以绕过 DialogPopup 冒泡拦截`);
    assert.match(src, /window\.removeEventListener\('keydown', key, true\);/u, `${name} 须在卸载时解绑捕获阶段监听`);
    assert.match(src, /e\.key === 'ArrowRight'[\s\S]{0,120}e\.preventDefault\(\);[\s\S]{0,80}e\.stopPropagation\(\);/u, `${name} 处理 ArrowRight 时须 preventDefault + stopPropagation`);
    assert.match(src, /e\.key === 'Escape'[\s\S]{0,120}e\.preventDefault\(\);[\s\S]{0,80}e\.stopPropagation\(\);[\s\S]{0,80}onClose\(\);/u, `${name} 须在捕获阶段拦截 Esc 防穿透到放大输入框`);
    assert.match(src, /initialFocus=\{dialogRef\}/u, `${name} 打开时须聚焦弹层自身`);
  }

  // 验证冒泡拦截不会阻断捕获阶段翻图（模拟 Base UI DialogPopup 的 COMPOSITE_KEYS stopPropagation）
  let pageIdx = 0;
  const total = 2;
  const target = new EventTarget();
  const onCapture = (e) => {
    if (e.key === 'ArrowRight') {
      e.preventDefault();
      e.stopPropagation();
      pageIdx = (pageIdx + 1) % total;
    }
  };
  const onBubbleSwallow = (e) => {
    if (e.key === 'ArrowRight') e.stopPropagation();
  };
  target.addEventListener('keydown', onCapture, true);
  target.addEventListener('keydown', onBubbleSwallow, false);
  const ev = new Event('keydown', { bubbles: true, cancelable: true });
  Object.defineProperty(ev, 'key', { value: 'ArrowRight' });
  target.dispatchEvent(ev);
  assert.equal(pageIdx, 1, '两张图按 → 须翻到第 2 张（2 / 2）');

  // ImageAnnotator：打开时初始焦点落在弹层容器（Enter 直接保存而非误点首色块），取消文字草稿后恢复焦点到弹层
  assert.match(annotator, /const dialogRef = useRef<HTMLDivElement \| null>\(null\);/u);
  assert.match(annotator, /ref=\{dialogRef\}[\s\S]{0,80}initialFocus=\{dialogRef\}/u);
  assert.match(annotator, /dialogRef\.current\?\.focus\(\{ preventScroll: true \}\)/u);
});
