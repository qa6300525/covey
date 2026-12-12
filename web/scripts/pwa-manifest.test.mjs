// PWA 桌面应用清单同源修复单测：覆盖自托管根路径与妙搭 /app/<id> 子路径、CDN 改写防护、MIME 与作用域计算。
// 跑：npm run test:pwa
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  MANIFEST_CACHE_CONTROL,
  MANIFEST_CONTENT_TYPE,
  buildManifestPayload,
  createPwaManifestMiddleware,
  extractCdnBaseFromHtml,
  manifestHrefFor,
  matchManifestRequestPath,
  normalizePwaBasePath,
} from '../server/modules/view/pwa-manifest.ts';
import { rewriteManifestLinkInHtml } from '../vite-pwa-manifest.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(HERE, '..');

test('pwa-manifest：路径规范化、manifestHref 与 CDN 图标前缀提取', () => {
  assert.equal(normalizePwaBasePath(''), '');
  assert.equal(normalizePwaBasePath('/'), '');
  assert.equal(normalizePwaBasePath('/app/app_demo/'), '/app/app_demo');
  assert.equal(normalizePwaBasePath('app/app_demo'), '/app/app_demo');
  assert.equal(normalizePwaBasePath('/app/../etc'), '', '越界路径必须拒绝');
  assert.equal(normalizePwaBasePath('/app/<script>'), '', '非法字符必须拒绝');

  assert.equal(manifestHrefFor('/'), '/manifest.webmanifest');
  assert.equal(manifestHrefFor('/app/app_demo'), '/app/app_demo/manifest.webmanifest');

  assert.equal(
    extractCdnBaseFromHtml('<head><link rel="apple-touch-icon" sizes="180x180" href="https://cdn.example.com/static/apple-touch-icon.png"></head>'),
    'https://cdn.example.com/static/',
  );
  assert.equal(
    extractCdnBaseFromHtml('<head><link rel="apple-touch-icon" href="/apple-touch-icon.png"></head>'),
    '',
  );

  assert.deepEqual(matchManifestRequestPath('/manifest.webmanifest'), { matched: true, pathBase: '' });
  assert.deepEqual(matchManifestRequestPath('/app/app_demo/manifest.webmanifest'), { matched: true, pathBase: '/app/app_demo' });
  assert.deepEqual(matchManifestRequestPath('/app/app_demo/topics/123/manifest.webmanifest', '/app/app_demo'), { matched: false, pathBase: '' }, '深路由任意前缀不应误命中清单中间件');
  assert.deepEqual(matchManifestRequestPath('/app/app_demo/topics/123'), { matched: false, pathBase: '' });
});

test('pwa-manifest：按子路径生成同源 id / start_url / scope，托管态优先公开 CDN 图标', () => {
  const raw = fs.readFileSync(path.join(WEB_ROOT, 'client/public/manifest.webmanifest'), 'utf8');

  // 1. 妙搭子路径 /app/app_demo + 公开 CDN 图标
  const hosted = JSON.parse(buildManifestPayload(raw, {
    basePath: '/app/app_demo',
    cdnIconBase: 'https://cdn.example.com/assets/',
  }));
  assert.equal(hosted.id, '/app/app_demo/');
  assert.equal(hosted.start_url, '/app/app_demo/');
  assert.equal(hosted.scope, '/app/app_demo', 'scope 去掉尾斜杠才能同时覆盖 /app/<id> 与 /app/<id>/*');
  assert.equal(hosted.display, 'standalone');
  assert.equal(hosted.theme_color, '#17181A');
  assert.equal(hosted.icons[0].src, 'https://cdn.example.com/assets/icon-192.png');

  // 2. 自定义域名或自托管根路径 /
  const root = JSON.parse(buildManifestPayload(raw, { basePath: '/' }));
  assert.equal(root.id, '/');
  assert.equal(root.start_url, '/');
  assert.equal(root.scope, '/');
  assert.equal(root.icons[0].src, '/icon-192.png');
});

test('createPwaManifestMiddleware：同源响应标准 MIME、子路径与自定义域名区分、支持 HEAD', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'covey-pwa-test-'));
  try {
    const raw = fs.readFileSync(path.join(WEB_ROOT, 'client/public/manifest.webmanifest'), 'utf8');
    fs.writeFileSync(path.join(tmp, 'manifest.webmanifest'), raw);
    fs.writeFileSync(
      path.join(tmp, 'index.html'),
      '<!doctype html><head><link rel="apple-touch-icon" href="https://cdn.example.com/p/apple-touch-icon.png"></head>',
    );
    const mw = createPwaManifestMiddleware({ clientDir: tmp, defaultBasePath: '/app/app_fallback' });

    const run = (method, reqPath, headers = {}) => {
      let nextCalled = false;
      const resHeaders = {};
      let endedBody = null;
      const res = {
        statusCode: 0,
        setHeader(k, v) { resHeaders[k.toLowerCase()] = String(v); },
        end(chunk) { endedBody = chunk ?? null; },
      };
      mw({ method, path: reqPath, url: reqPath, headers }, res, () => { nextCalled = true; });
      return { nextCalled, statusCode: res.statusCode, headers: resHeaders, body: endedBody };
    };

    // 子路径请求
    const sub = run('GET', '/app/app_live/manifest.webmanifest');
    assert.equal(sub.nextCalled, false);
    assert.equal(sub.statusCode, 200);
    assert.equal(sub.headers['content-type'], MANIFEST_CONTENT_TYPE);
    assert.equal(sub.headers['cache-control'], MANIFEST_CACHE_CONTROL);
    const subJson = JSON.parse(sub.body.toString('utf8'));
    assert.equal(subJson.scope, '/app/app_live');
    assert.equal(subJson.start_url, '/app/app_live/');
    assert.equal(subJson.icons[1].src, 'https://cdn.example.com/p/icon-512.png');

    // 自定义域名根路径请求（忽略 defaultBasePath）
    const custom = run('GET', '/manifest.webmanifest', { 'x-miaoda-custom-host': 'covey.example.com' });
    assert.equal(custom.statusCode, 200);
    const customJson = JSON.parse(custom.body.toString('utf8'));
    assert.equal(customJson.scope, '/');
    assert.equal(customJson.start_url, '/');

    // 自定义域名且网关附带 /app/<id> 前缀（无 x-miaoda-tenant-host）仍一律对齐根路径
    const customPrefixed = run('GET', '/app/app_live/manifest.webmanifest', { 'x-miaoda-custom-host': 'covey.example.com' });
    assert.equal(customPrefixed.statusCode, 200);
    const customPrefixedJson = JSON.parse(customPrefixed.body.toString('utf8'));
    assert.equal(customPrefixedJson.scope, '/');
    assert.equal(customPrefixedJson.start_url, '/');

    // 同时存在租户域名头时保留子路径
    const tenantWithCustom = run('GET', '/app/app_live/manifest.webmanifest', {
      'x-miaoda-custom-host': 'covey.example.com',
      'x-miaoda-tenant-host': 'tenant.example.com',
    });
    assert.equal(tenantWithCustom.statusCode, 200);
    assert.equal(JSON.parse(tenantWithCustom.body.toString('utf8')).scope, '/app/app_live');

    // 深层路由下的误拼 manifest 路径应放行不拦截
    const deep = run('GET', '/app/app_live/topics/abc/manifest.webmanifest');
    assert.equal(deep.nextCalled, true);

    // HEAD 请求不回正文
    const head = run('HEAD', '/app/app_live/manifest.webmanifest');
    assert.equal(head.statusCode, 200);
    assert.equal(head.body, null);
    assert.equal(head.headers['content-type'], MANIFEST_CONTENT_TYPE);

    // 非 manifest 路径放行
    const other = run('GET', '/app/app_live/topics/abc');
    assert.equal(other.nextCalled, true);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('vite-pwa-manifest：构建后置钩子把被 Vite 改到 CDN 的 manifest 拉回同源并补 crossorigin="use-credentials"', () => {
  const cdnHtml = '<!doctype html><head><link rel="manifest" href="https://cdn.example.com/static/manifest.webmanifest"><link rel="apple-touch-icon" href="https://cdn.example.com/static/apple-touch-icon.png"></head>';
  const hostedOut = rewriteManifestLinkInHtml(cdnHtml, { hosted: true });
  assert.doesNotMatch(hostedOut, /cdn\.example\.com\/static\/manifest\.webmanifest/u, '托管 HTML 不得把 manifest 指向跨域 CDN');
  assert.match(hostedOut, /href="\{\{#if manifestHref\}\}\{\{\{manifestHref\}\}\}\{\{else\}\}\/manifest\.webmanifest\{\{\/if\}\}" crossorigin="use-credentials"/u);
  assert.match(hostedOut, /cdn\.example\.com\/static\/apple-touch-icon\.png/u, 'CDN 图标链接应保留');

  const selfOut = rewriteManifestLinkInHtml('<head><link rel="manifest" href="/manifest.webmanifest"></head>', { hosted: false });
  assert.match(selfOut, /<link rel="manifest" href="\/manifest\.webmanifest" crossorigin="use-credentials">/u);
});

test('托管入口接线守卫：createPwaManifestMiddleware 必须在 configureApp 之前注册', () => {
  const mainSrc = fs.readFileSync(path.join(WEB_ROOT, 'server/main.ts'), 'utf8');
  const pwaIdx = mainSrc.indexOf('createPwaManifestMiddleware');
  const cfgIdx = mainSrc.indexOf('await configureApp(');
  assert.ok(pwaIdx > 0 && cfgIdx > pwaIdx, 'PWA 清单中间件须早于 configureApp 注册，压过平台默认 octet-stream 静态中间件');

  const viewSrc = fs.readFileSync(path.join(WEB_ROOT, 'server/modules/view/view.controller.ts'), 'utf8');
  assert.match(viewSrc, /manifestHref:\s*manifestHrefFor\(/u);
});
