// PWA manifest 路径、相对 scope 与 MIME 回归测试（T163）
// 跑：npm run test:manifest
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  MANIFEST_CONTENT_TYPE,
  createManifestMiddleware,
  isManifestRequest,
  normalizePublicBase,
} from '../server/modules/view/manifest.ts';
import { APP_FULL_NAME, APP_SHORT_NAME, formatDocTitle } from '../shared/brand.ts';
import { restoreCoveyHeadHtml } from '../vite-web-build.ts';
import { coveyFaviconSpecs, normalizeFaviconBase, syncCoveyFavicons } from '../client/src/cv/brandHead.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => readFileSync(join(WEB, rel), 'utf8');

test('manifest.webmanifest 使用相对路径，在妙搭子路径和根路径下都覆盖全部路由', () => {
  const manifest = JSON.parse(read('client/public/manifest.webmanifest'));
  assert.equal(manifest.name, APP_FULL_NAME);
  assert.equal(manifest.short_name, APP_SHORT_NAME);
  assert.ok(
    typeof manifest.description === 'string' && manifest.description.startsWith(APP_FULL_NAME),
    `manifest description 应以全名开头: ${manifest.description}`,
  );
  assert.equal(manifest.start_url, './');
  assert.equal(manifest.scope, './');
  assert.equal(manifest.launch_handler.client_mode, 'navigate-existing');
  assert.ok(Array.isArray(manifest.icons) && manifest.icons.length > 0);
  for (const icon of manifest.icons) {
    assert.ok(
      typeof icon.src === 'string' && icon.src.startsWith('./'),
      `icon src 应为相对路径: ${icon.src}`,
    );
  }

  // 妙搭子路径部署：/app/app_demo/manifest.webmanifest
  const miaodaManifestUrl = 'https://example.feishuapp.com/app/app_demo/manifest.webmanifest';
  const miaodaStart = new URL(manifest.start_url, miaodaManifestUrl).href;
  const miaodaScope = new URL(manifest.scope, miaodaManifestUrl).href;
  assert.equal(miaodaStart, 'https://example.feishuapp.com/app/app_demo/');
  assert.equal(miaodaScope, 'https://example.feishuapp.com/app/app_demo/');
  for (const route of ['board', 'projects/p1', 'projects/p1/graph?sel=t156', 'topics/t156', 'butler', 'settings']) {
    const target = new URL(route, miaodaScope).href;
    assert.ok(target.startsWith(miaodaScope), `${target} 应落在 scope ${miaodaScope} 内`);
  }

  // 自托管 / 自定义域名部署：/manifest.webmanifest
  const rootManifestUrl = 'https://covey.example.com/manifest.webmanifest';
  assert.equal(new URL(manifest.start_url, rootManifestUrl).href, 'https://covey.example.com/');
  assert.equal(new URL(manifest.scope, rootManifestUrl).href, 'https://covey.example.com/');
});

test('normalizePublicBase 避免根路径拼出 //manifest.webmanifest', () => {
  assert.equal(normalizePublicBase('/'), '');
  assert.equal(normalizePublicBase('///'), '');
  assert.equal(normalizePublicBase(''), '');
  assert.equal(normalizePublicBase(undefined), '');
  assert.equal(normalizePublicBase(null), '');
  assert.equal(normalizePublicBase('/app/app_demo'), '/app/app_demo');
  assert.equal(normalizePublicBase('/app/app_demo/'), '/app/app_demo');
  assert.equal(normalizePublicBase('app/app_demo'), '');
});

test('isManifestRequest 匹配根路径与带前缀的 manifest.webmanifest', () => {
  assert.equal(isManifestRequest('/manifest.webmanifest', '/'), true);
  assert.equal(isManifestRequest('/manifest.webmanifest', ''), true);
  assert.equal(isManifestRequest('/app/app_demo/manifest.webmanifest', '/app/app_demo'), true);
  assert.equal(isManifestRequest('/app/app_demo/manifest.webmanifest', '/app/app_demo/'), true);
  assert.equal(isManifestRequest('/app/app_demo/projects/manifest.webmanifest', '/app/app_demo'), false);
  assert.equal(isManifestRequest('/app/app_demo/topics/t1', '/app/app_demo'), false);
});

test('index.html 使用 {{publicBase}}/manifest.webmanifest 并带 crossorigin="use-credentials"', () => {
  const html = read('client/index.html');
  assert.match(
    html,
    /<link\s+rel="manifest"\s+href="\{\{publicBase\}\}\/manifest\.webmanifest"\s+crossorigin="use-credentials"\s*\/?>/u,
  );
  assert.match(read('server/modules/view/view.controller.ts'), /publicBase:\s*normalizePublicBase\(/u);
  assert.match(read('server/main.ts'), /createManifestMiddleware\(/u);
});

test('createManifestMiddleware 返回标准 application/manifest+json MIME 且放行其他路径', () => {
  const dir = mkdtempSync(join(tmpdir(), 'covey-manifest-test-'));
  try {
    writeFileSync(join(dir, 'manifest.webmanifest'), '{"name":"Covey","scope":"./","start_url":"./"}');
    const mw = createManifestMiddleware(dir, '/app/app_demo');

    const headers = {};
    let sent = null;
    let nextCalled = false;
    mw(
      { method: 'GET', path: '/app/app_demo/manifest.webmanifest' },
      {
        setHeader: (k, v) => { headers[k] = v; },
        send: (body) => { sent = body; },
        end: () => {},
      },
      () => { nextCalled = true; },
    );
    assert.equal(nextCalled, false);
    assert.equal(headers['Content-Type'], MANIFEST_CONTENT_TYPE);
    assert.ok(Buffer.isBuffer(sent));
    assert.equal(JSON.parse(sent.toString('utf8')).scope, './');

    // 其他路径放行
    let otherNext = false;
    mw(
      { method: 'GET', path: '/app/app_demo/topics/t1' },
      { setHeader: () => {}, send: () => {}, end: () => {} },
      () => { otherNext = true; },
    );
    assert.equal(otherNext, true);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('看板等全部主导航在妙搭 basename 下生成的 URL 均落在带尾斜杠的 PWA scope 内', () => {
  const manifest = JSON.parse(read('client/public/manifest.webmanifest'));
  const origin = 'https://example.feishuapp.com';
  const basename = '/app/app_demo';
  const scope = new URL(manifest.scope, `${origin}${basename}/manifest.webmanifest`).href;
  assert.equal(scope, `${origin}${basename}/`);

  // React Router BrowserRouter prependBasename 行为：pathname === "/" 时返回不含尾斜杠的 basename
  const reactRouterHref = (to) => `${origin}${to === '/' ? basename : `${basename}${to}`}`;
  assert.equal(reactRouterHref('/').startsWith(scope), false, '裸 "/" 会去掉尾斜杠从而掉出 PWA scope');

  for (const to of ['/board', '/butler', '/new', '/projects', '/projects/p1', '/topics/t156', '/settings', '/search', '/usage']) {
    const full = reactRouterHref(to);
    assert.ok(full.startsWith(scope), `${to} -> ${full} 应落在 ${scope} 内`);
  }

  const appTsx = read('client/src/app.tsx');
  assert.match(appTsx, /<Route\s+index\s+element=\{<Navigate\s+to="\/board"\s+replace\s*\/>\}\s*\/>/u);
  assert.match(appTsx, /<Route\s+path="board"\s+element=\{<Board\s*\/>\}\s*\/>/u);

  const shellTsx = read('client/src/cv/Shell.tsx');
  assert.match(shellTsx, /<Link\s+to="\/board"[^>]*title="看板"/u);
  assert.match(shellTsx, /onClick=\{\(\)\s*=>\s*goTab\('\/board'\)\}/u);
  assert.doesNotMatch(shellTsx, /<Link\s+to="\/"[^>]*title="看板"/u);
  assert.doesNotMatch(shellTsx, /goTab\('\/'\)/u);
});

test('restoreCoveyHeadHtml 在妙搭 ogMetaPlugin 之后还原 Covey 图标与全名标题', () => {
  const afterOgMeta = [
    '<html><head>',
    '  <meta charset="UTF-8">',
    '  <link rel="manifest" href="{{publicBase}}/manifest.webmanifest" crossorigin="use-credentials">',
    '  <link rel="apple-touch-icon" sizes="180x180" href="{{publicBase}}/apple-touch-icon.png">',
    '  <title>{{appName}}</title>',
    '  <link rel="icon" href="{{appAvatar}}">',
    '</head><body></body></html>',
  ].join('\n');

  const restored = restoreCoveyHeadHtml(afterOgMeta);
  assert.doesNotMatch(restored, /href="\{\{appAvatar\}\}"/u);
  assert.match(restored, /<title>Covey · 我的 AI 团队<\/title>/u);
  assert.match(restored, /<link rel="icon" type="image\/svg\+xml" href="\{\{publicBase\}\}\/favicon\.svg">/u);
  assert.match(restored, /<link rel="icon" type="image\/png" sizes="192x192" href="\{\{publicBase\}\}\/icon-192\.png">/u);
  assert.match(read('vite.config.ts'), /coveyBrandHead\(\)/u);
  assert.match(read('client/index.html'), /<title>Covey · 我的 AI 团队<\/title>/u);
  assert.match(read('client/selfhost/index.html'), /<title>Covey · 我的 AI 团队<\/title>/u);
});

test('运行时 favicon 守卫与标题格式：还原被覆写的图标、幂等且兼容根路径与子路径', () => {
  assert.equal(normalizeFaviconBase('/'), '');
  assert.equal(normalizeFaviconBase(''), '');
  assert.equal(normalizeFaviconBase('/app/app_demo/'), '/app/app_demo');
  assert.equal(formatDocTitle(''), APP_FULL_NAME);
  assert.equal(formatDocTitle('Covey'), APP_FULL_NAME);
  assert.equal(formatDocTitle(APP_FULL_NAME), APP_FULL_NAME);
  assert.equal(formatDocTitle('看板'), '看板 · Covey');

  const makeLink = (attrs = {}) => {
    const map = new Map(Object.entries(attrs));
    const el = {
      removed: false,
      getAttribute: (k) => (map.has(k) ? map.get(k) : null),
      setAttribute: (k, v) => { map.set(k, v); },
      remove: () => {
        el.removed = true;
        const i = links.indexOf(el);
        if (i >= 0) links.splice(i, 1);
      },
    };
    return el;
  };
  const links = [makeLink({ rel: 'icon', href: 'https://miaoda.example.com/default-avatar.png' })];
  const doc = {
    title: 'Covey 网页工作台',
    head: {
      querySelectorAll: () => [...links],
      appendChild: (node) => { links.push(node); return node; },
    },
    createElement: () => makeLink(),
  };

  assert.equal(syncCoveyFavicons(doc, '/app/app_demo/'), true);
  assert.deepEqual(
    links.map((el) => ({
      rel: el.getAttribute('rel'),
      type: el.getAttribute('type'),
      sizes: el.getAttribute('sizes'),
      href: el.getAttribute('href'),
    })),
    coveyFaviconSpecs('/app/app_demo').map((s) => ({
      rel: s.rel,
      type: s.type,
      sizes: s.sizes ?? null,
      href: s.href,
    })),
  );
  // 再次同步应为幂等 no-op，避免触发 MutationObserver 循环
  assert.equal(syncCoveyFavicons(doc, '/app/app_demo/'), false);
  assert.match(read('client/src/index.tsx'), /installCoveyBrandHeadGuard\(/u);
});
