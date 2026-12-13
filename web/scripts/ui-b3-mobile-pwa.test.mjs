// W50 UI-B3 单测：手机原生手感（同帧 kb-open / 600ms 预收 / --sa-b:0px / 防误缩放 / 44px --hit / 100ms 过场）、
// Sheet 惯性甩手与 1.3 方向锁、Head 手机长标题展开与 52->44px 顶栏压缩、深链返回防呆、双环境 PWA CDN manifest。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/ui-b3-mobile-pwa.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(ROOT, 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');
const readServer = (rel) => readFileSync(join(ROOT, 'server', rel), 'utf8');

function loadTsModule(absPath, mocks = {}) {
  assert.ok(existsSync(absPath), `缺少模块文件：${absPath}`);
  const src = readFileSync(absPath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (Object.prototype.hasOwnProperty.call(mocks, id)) return mocks[id];
    throw new Error(`Unexpected require in ${absPath}: ${id}`);
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports;
}

test('UI-B3 pageMotion：600ms 预收起、键盘视口判定、原子同步与 100ms 手机过场', () => {
  const pm = loadTsModule(join(CV, 'pageMotion.ts'), {
    react: { useEffect: () => {}, useLayoutEffect: () => {}, useRef: (v) => ({ current: v }) },
    'react-router-dom': { useLocation: () => ({ pathname: '/board' }), useNavigationType: () => 'PUSH' },
  });

  // 1. 600ms 预收起窗口
  assert.equal(pm.KB_PRE_MS, 600);
  assert.equal(pm.kbPreOpen(true, 0), true);
  assert.equal(pm.kbPreOpen(true, 599), true);
  assert.equal(pm.kbPreOpen(true, 600), false);
  assert.equal(pm.kbPreOpen(false, 50), false);

  // 2. 无键盘基线维护（横竖屏旋转重置、同宽保高）
  const base0 = pm.nextKeyboardBaseline(null, 393, 852, 852);
  assert.deepEqual(base0, { width: 393, height: 852 });
  const baseKeep = pm.nextKeyboardBaseline(base0, 393, 852, 540);
  assert.equal(baseKeep.height, 852, '键盘弹出时不得压低无键盘基线');
  const baseRot = pm.nextKeyboardBaseline(base0, 852, 393, 393);
  assert.deepEqual(baseRot, { width: 852, height: 393 }, '横竖屏宽度变化 > 40px 应重置基线');

  // 3. 键盘状态推算（iOS visualViewport 缩小、Android adjustResize 缩小、捏合缩放忽略）
  assert.deepEqual(
    pm.keyboardFitState(true, 852, { height: 520, offsetTop: 12, scale: 1 }, 852),
    { open: true, height: '520px', top: '12px' },
  );
  assert.deepEqual(
    pm.keyboardFitState(true, 520, { height: 520, offsetTop: 0, scale: 1 }, 852),
    { open: true, height: '520px', top: '0px' },
    'Android adjustResize 应通过 baseline 识别键盘弹起',
  );
  assert.equal(
    pm.keyboardFitState(true, 852, { height: 520, offsetTop: 0, scale: 1.5 }, 852).open,
    false,
    '捏合缩放态不得误判为键盘弹起',
  );
  assert.equal(
    pm.keyboardFitState(false, 852, { height: 520, offsetTop: 0, scale: 1 }, 852).open,
    false,
  );

  // 4. 原子同步 .kb-open + html[data-kb="1"] + --vvh/--vvt
  const classSet = new Set();
  const hostStyle = new Map();
  const rootStyle = new Map();
  const rootDataset = {};
  const fakeHost = {
    classList: {
      add: (c) => classSet.add(c),
      remove: (c) => classSet.delete(c),
      contains: (c) => classSet.has(c),
    },
    style: {
      setProperty: (k, v) => hostStyle.set(k, v),
      removeProperty: (k) => hostStyle.delete(k),
    },
  };
  const fakeRoot = {
    dataset: rootDataset,
    style: {
      setProperty: (k, v) => rootStyle.set(k, v),
      removeProperty: (k) => rootStyle.delete(k),
    },
  };
  pm.syncKeyboardHost(fakeHost, fakeRoot, true, '520px', '8px');
  assert.equal(classSet.has('kb-open'), true);
  assert.equal(rootDataset.kb, '1');
  assert.equal(rootStyle.get('--vvh'), '520px');
  assert.equal(rootStyle.get('--vvt'), '8px');
  pm.syncKeyboardHost(fakeHost, fakeRoot, false);
  assert.equal(classSet.has('kb-open'), false);
  assert.equal(rootDataset.kb, undefined);
  assert.equal(rootStyle.has('--vvh'), false);
  assert.equal(rootStyle.has('--vvt'), false);

  // 5. 100ms 滑动过场（桌面零延迟、一级底栏瞬切、进二级页推入、返回推回、同专项子页不动）
  assert.equal(pm.PUSH_MS, 100);
  assert.equal(pm.FRAMES.push[0].opacity, 1);
  assert.equal(pm.FRAMES.back[0].opacity, 1);
  assert.equal(pm.motionOf('/board', '/topics/t1', false, false), 'none', '桌面端无多余过场延迟');
  assert.equal(pm.motionOf('/board', '/butler', false, true), 'none', '手机一级底栏之间瞬切');
  assert.equal(pm.motionOf('/board', '/topics/t1', false, true), 'push', '手机进话题二级页推入');
  assert.equal(pm.motionOf('/topics/t1', '/board', true, true), 'back', '手机返回看板推回');
  assert.equal(pm.motionOf('/topics/t1', '/board', false, true), 'back', '从深一层向上返回也算推回');
  assert.equal(pm.motionOf('/projects/p1', '/projects/p1/graph', false, true), 'none', '同一专项内切页签不动');

  // 6. 防误缩放辅助函数
  assert.equal(pm.shouldPreventZoomWheel({ ctrlKey: true }), true);
  assert.equal(pm.shouldPreventZoomWheel({ ctrlKey: false }), false);
});

test('UI-B3 gesture + Sheet：惯性甩手关闭、1.3 方向锁、选字保护与向后兼容 Props', () => {
  const g = loadTsModule(join(CV, 'gesture.ts'));

  assert.equal(g.SHEET_CLOSE_DY, 96);
  assert.equal(g.SHEET_FLICK_V, 0.5);
  assert.equal(g.SHEET_FLICK_DY, 24);
  assert.equal(g.SHEET_DIR_LOCK_RATIO, 1.3);

  // 速度甩手与距离关闭判定
  assert.equal(g.sheetDragClose(-20, 40), false, '向上拖不关');
  assert.equal(g.sheetDragClose(40, 400), false, '短距离慢拖不关');
  assert.equal(g.sheetDragClose(36, 50), true, '快速轻甩（0.72px/ms >= 0.5）应关闭');
  assert.equal(g.sheetDragClose(100, 600), true, '超过 96px 慢拖应关闭');

  // 阻尼偏移与遮罩透明度联动
  assert.equal(g.sheetDragOffset(50), 50);
  assert.ok(g.sheetDragOffset(160) < 160 && g.sheetDragOffset(160) > 96, '超过关闭阈值应有平滑阻尼');
  assert.equal(g.sheetScrimOpacity(0, 480), 1);
  assert.ok(g.sheetScrimOpacity(240, 480) < 1 && g.sheetScrimOpacity(240, 480) >= 0.35);
  assert.equal(g.sheetScrimOpacity(2000, 480), 0.35);

  // 选字保护
  assert.equal(g.hasActiveSelection({ isCollapsed: false, toString: () => '选中一段文字' }), true);
  assert.equal(g.hasActiveSelection({ isCollapsed: true, toString: () => '' }), false);
  assert.equal(g.hasActiveSelection(null), false);

  // 正文下拉接管状态机：未到顶/选字不接管、横滑锁定 scroll 不误关、竖直下拉 1.3 倍锁定 drag
  assert.equal(g.beginSheetBodyDrag({ x: 100, y: 100, at: 0, atTop: false, selecting: false }), null);
  assert.equal(g.beginSheetBodyDrag({ x: 100, y: 100, at: 0, atTop: true, selecting: true }), null);

  const st0 = g.beginSheetBodyDrag({ x: 100, y: 100, at: 0, atTop: true, selecting: false });
  assert.ok(st0);
  const horiz = g.moveSheetBodyDrag(st0, { x: 124, y: 110, at: 20, atTop: true, selecting: false });
  assert.equal(horiz.state.mode, 'scroll', '横向滑动（dy/dx=0.42 < 1.3）必须让给原生滚动，严禁误关');
  assert.equal(horiz.offset, 0);

  const vert = g.moveSheetBodyDrag(st0, { x: 105, y: 124, at: 20, atTop: true, selecting: false });
  assert.equal(vert.state.mode, 'drag', '竖向下拉（dy/dx=4.8 >= 1.3）应锁定为下拉关闭');
  assert.equal(vert.offset, 24);

  // Sheet.tsx 保持向后兼容 Props 并接入 gesture + 路由自动关闭
  const sheetSrc = readCv('Sheet.tsx');
  assert.match(sheetSrc, /from '\.\/gesture'/u);
  assert.match(sheetSrc, /title:\s*string;\s*onClose:\s*\(\)\s*=>\s*void;\s*children:\s*React\.ReactNode/u, 'Sheet Props 必须保持向后兼容（B4′ 直接引用）');
  assert.match(sheetSrc, /sheetDragClose\(/u);
  assert.match(sheetSrc, /beginSheetBodyDrag\(/u);
  assert.match(sheetSrc, /moveSheetBodyDrag\(/u);
  assert.match(sheetSrc, /sheetScrimOpacity\(/u);
  assert.match(sheetSrc, /useLocation/u, 'Sheet 应在路由变化时自动关闭防残余遮罩');
});

test('UI-B3 navBack + Head：深链返回防呆与手机长标题展开', () => {
  const nb = loadTsModule(join(CV, 'navBack.ts'), {
    'react-router-dom': { useNavigate: () => () => {} },
  });

  // 深链直达（idx = 0 或 undefined）：replace 回到 fallback，并把裸 "/" 归一到 "/board" 留在 PWA scope 内
  assert.deepEqual(nb.backStep(0, '/'), { to: '/board', replace: true });
  assert.deepEqual(nb.backStep(undefined, '/board'), { to: '/board', replace: true });
  assert.deepEqual(nb.backStep(0, '/projects/p1', { currentPath: '/topics/t1' }), { to: '/projects/p1', replace: true });
  // fallback 撞上当前页时自动防呆回退到 /board，杜绝死循环
  assert.deepEqual(nb.backStep(0, '/projects/p1', { currentPath: '/projects/p1' }), { to: '/board', replace: true });
  // 站内有上一页时真正后退
  assert.deepEqual(nb.backStep(2, '/board', { currentPath: '/topics/t1', previousPath: '/board' }), { delta: -1 });
  // only 参数：只有上一页正好是目标页才后退，否则直接跳去 fallback
  assert.deepEqual(
    nb.backStep(2, '/topics/t1', { currentPath: '/subagents/s1', previousPath: '/topics/t1', only: '/topics/t1' }),
    { delta: -1 },
  );
  assert.deepEqual(
    nb.backStep(2, '/topics/t1', { currentPath: '/subagents/s1', previousPath: '/board', only: '/topics/t1' }),
    { to: '/topics/t1', replace: false },
  );

  // Head.tsx 手机长标题点击展开 + 键盘收起/切页自动收拢
  const headSrc = readCv('Head.tsx');
  assert.match(headSrc, /mobile-head-toggle/u);
  assert.match(headSrc, /scrollWidth\s*>\s*el\.clientWidth/u, '应检测手机端长标题溢出并允许点击展开全文');
  assert.match(headSrc, /useLocation/u, '切页时应自动收起展开的长标题');
});

test('UI-B3 mobile-native.css + Shell：--sa-b 归零、44px --hit、顶栏 52->44px 压缩与 T287/T205/T233 护栏', () => {
  const mob = readCv('mobile-native.css');
  const shell = readCv('Shell.tsx');

  // --hit: 44px 与 --sa-b 单源归零
  assert.match(mob, /--hit:\s*44px;/u);
  assert.match(mob, /--sa-b:\s*env\(safe-area-inset-bottom,\s*0px\);/u);
  assert.match(mob, /html\[data-kb="1"\][\s\S]*?--sa-b:\s*0px;/u);
  assert.match(mob, /\.cv\.m\.kb-open[\s\S]*?--sa-b:\s*0px;/u);

  // 手机顶栏 52px -> 键盘态 44px 压缩
  assert.match(mob, /\.cv\.m \.mtop\s*\{[\s\S]*?min-height:\s*calc\(52px \+ var\(--safe-top\)\);/u);
  assert.match(mob, /\.cv\.m\.kb-open \.mtop\s*\{[\s\S]*?min-height:\s*calc\(44px \+ var\(--safe-top\)\);/u);

  // 44px 触控热区与 T233 标题 min-width:0 保护
  assert.match(mob, /\.cv\.m \.mtop \.ib\s*\{[\s\S]*?width:\s*var\(--hit\);[\s\S]*?height:\s*var\(--hit\);/u);
  assert.match(mob, /\.cv\.m \.m-sheet-x\s*\{[\s\S]*?width:\s*var\(--hit\);[\s\S]*?height:\s*var\(--hit\);/u);
  assert.match(mob, /\.cv\.m \.mtop \.tt\s*\{[\s\S]*?min-width:\s*0;/u);
  assert.match(mob, /\.cv\.m \.m-sheet-wrap\s*\{[\s\S]*?z-index:\s*var\(--z-viewer,\s*70\);/u);

  // T205 46px 圆形发送键不变
  assert.match(mob, /\.cv\.m \.mcomp \.send\s*\{[\s\S]*?width:\s*46px;[\s\S]*?height:\s*46px;[\s\S]*?border-radius:\s*50%;/u);

  // Shell 接入 pageMotion（useKeyboardFit / useNoZoom / usePageMotion）并保留 covey-standalone
  assert.match(shell, /from '\.\/pageMotion'/u);
  assert.match(shell, /useKeyboardFit\(/u);
  assert.match(shell, /useNoZoom\(/u);
  assert.match(shell, /usePageMotion</u);
  assert.match(shell, /document\.documentElement\.classList\.toggle\('covey-standalone',\s*standalone\)/u);
});

test('UI-B3 双环境 PWA manifest：CDN 图标提取与重写、自定义域名同源与 T287 launch_handler 保留', async () => {
  const mod = await import('../server/modules/view/manifest.ts');
  const viewCtrlSrc = readServer('modules/view/view.controller.ts');

  // 1. 提取 CDN 图标前缀
  const cdnHtml = [
    '<html><head>',
    '<link rel="apple-touch-icon" sizes="180x180" href="https://cdn.example.com/static/covey/apple-touch-icon.png">',
    '</head></html>',
  ].join('\n');
  assert.equal(mod.extractCdnBaseFromHtml(cdnHtml), 'https://cdn.example.com/static/covey/');
  assert.equal(
    mod.extractCdnBaseFromHtml('<link rel="apple-touch-icon" href="{{publicBase}}/apple-touch-icon.png">'),
    '',
    '非绝对 URL 模板不误判为 CDN',
  );

  // 2. buildManifestPayload：有 CDN 时重写相对图标避免 SSO 302，保留 launch_handler 与尾斜杠
  const rawManifest = JSON.stringify({
    name: 'Covey · 我的 AI 团队',
    start_url: './',
    scope: './',
    launch_handler: { client_mode: 'navigate-existing' },
    icons: [
      { src: './icon-192.png', sizes: '192x192', type: 'image/png' },
      { src: 'https://other.cdn/icon.png', sizes: '512x512', type: 'image/png' },
    ],
  });
  const builtCdn = JSON.parse(mod.buildManifestPayload(rawManifest, {
    cdnIconBase: 'https://cdn.example.com/static/covey/',
  }));
  assert.equal(builtCdn.start_url, './');
  assert.equal(builtCdn.scope, './');
  assert.deepEqual(builtCdn.launch_handler, { client_mode: 'navigate-existing' });
  assert.equal(builtCdn.icons[0].src, 'https://cdn.example.com/static/covey/icon-192.png');
  assert.equal(builtCdn.icons[1].src, 'https://other.cdn/icon.png');

  // 3. 自定义域名覆写根作用域（保留尾斜杠 "/"）
  const builtCustom = JSON.parse(mod.buildManifestPayload(rawManifest, {
    cdnIconBase: 'https://cdn.example.com/static/covey/',
    forceRootScope: true,
  }));
  assert.equal(builtCustom.start_url, '/');
  assert.equal(builtCustom.scope, '/');
  assert.equal(builtCustom.id, '/');

  // 4. 合法子路径匹配 & 拒绝深路由/越界段
  assert.equal(mod.isManifestRequest('/app/app_xyz/manifest.webmanifest', ''), true);
  assert.equal(mod.isManifestRequest('/app/app_xyz/topics/manifest.webmanifest', ''), false);
  assert.equal(mod.normalizePublicBase('/app/../etc'), '');

  // 5. createManifestMiddleware 在含 CDN index.html 时输出重写后的图标 + Vary 头，并处理 custom-host
  const dir = mkdtempSync(join(tmpdir(), 'covey-ui-b3-manifest-'));
  try {
    writeFileSync(join(dir, 'manifest.webmanifest'), rawManifest);
    writeFileSync(join(dir, 'index.html'), cdnHtml);
    const mw = mod.createManifestMiddleware(dir, '/app/app_demo');

    const headers1 = {};
    let sent1 = null;
    mw(
      { method: 'GET', path: '/app/app_demo/manifest.webmanifest', headers: {} },
      { setHeader: (k, v) => { headers1[k] = v; }, send: (b) => { sent1 = b; }, end: () => {} },
      () => { assert.fail('不应放行'); },
    );
    assert.equal(headers1['Content-Type'], mod.MANIFEST_CONTENT_TYPE);
    assert.match(headers1.Vary ?? '', /X-Miaoda-Custom-Host/u);
    assert.ok(Buffer.isBuffer(sent1));
    const json1 = JSON.parse(sent1.toString('utf8'));
    assert.equal(json1.icons[0].src, 'https://cdn.example.com/static/covey/icon-192.png');
    assert.equal(json1.scope, './');
    assert.deepEqual(json1.launch_handler, { client_mode: 'navigate-existing' });

    // 自定义域名（无 tenant-host）强制根作用域 "/"
    let sent2 = null;
    mw(
      {
        method: 'GET',
        path: '/app/app_demo/manifest.webmanifest',
        headers: { 'x-miaoda-custom-host': 'covey.mycompany.com' },
      },
      { setHeader: () => {}, send: (b) => { sent2 = b; }, end: () => {} },
      () => { assert.fail('不应放行'); },
    );
    const json2 = JSON.parse(sent2.toString('utf8'));
    assert.equal(json2.start_url, '/');
    assert.equal(json2.scope, '/');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }

  // 6. view.controller.ts 保留 normalizePublicBase 契约并识别 x-miaoda-custom-host
  assert.equal(mod.isCustomHostRequest({ 'x-miaoda-custom-host': 'covey.example.com' }), true);
  assert.equal(mod.isCustomHostRequest({ 'x-miaoda-custom-host': 'covey.example.com', 'x-miaoda-tenant-host': 'tenant.example.com' }), false);
  assert.equal(mod.isCustomHostRequest({}), false);
  assert.match(viewCtrlSrc, /publicBase:\s*normalizePublicBase\(/u);
  assert.match(viewCtrlSrc, /isCustomHostRequest\(req\.headers\)/u);
});
