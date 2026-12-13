// UI-A1：接口 Gzip 压缩、selfhost 静态压缩协商与 4-chunk 稳定 vendor 拆包回归测试
// 跑：node --import ./scripts/alias.mjs --test scripts/ui-a1-compress-chunks.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { brotliCompressSync, brotliDecompressSync, gunzipSync, gzipSync } from 'node:zlib';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(WEB, rel), 'utf8');

async function importWebModule(rel) {
  const full = join(WEB, rel);
  assert.equal(existsSync(full), true, `缺少模块文件: ${rel}`);
  return import(pathToFileURL(full).href);
}

function startExpressLikeServer(middleware, handler) {
  return new Promise((resolve, reject) => {
    const server = createServer((req, res) => {
      const urlObj = new URL(req.url || '/', 'http://127.0.0.1');
      req.path = urlObj.pathname;
      req.originalUrl = req.url || '/';
      let nextCalled = false;
      middleware(req, res, () => {
        nextCalled = true;
        handler(req, res);
      });
      if (!nextCalled && res.writableEnded) return;
    });
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({
        baseUrl: `http://127.0.0.1:${addr.port}`,
        close: () => new Promise((done) => server.close(() => done())),
      });
    });
  });
}

async function rawRequest(baseUrl, path, { method = 'GET', headers = {} } = {}) {
  const http = await import('node:http');
  return new Promise((resolve, reject) => {
    const u = new URL(path, baseUrl);
    const req = http.request(
      {
        hostname: u.hostname,
        port: u.port,
        path: `${u.pathname}${u.search}`,
        method,
        headers,
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          resolve({
            status: res.statusCode || 0,
            headers: res.headers,
            body: Buffer.concat(chunks),
          });
        });
      },
    );
    req.on('error', reject);
    req.end();
  });
}

test('vendorChunk 稳定拆出 react / markdown / syntax / tiptap 四大依赖块，业务代码返回 undefined', async () => {
  const mod = await importWebModule('vite-vendor-chunks.ts');
  assert.equal(typeof mod.vendorChunk, 'function');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/react/index.js'), 'vendor-react');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/react-dom/client.js'), 'vendor-react');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/react-router-dom/dist/index.mjs'), 'vendor-react');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/@tanstack/react-query/build/modern/index.js'), 'vendor-react');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/react-markdown/index.js'), 'vendor-markdown');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/remark-gfm/index.js'), 'vendor-markdown');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/micromark/index.js'), 'vendor-markdown');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/highlight.js/lib/common.js'), 'vendor-syntax');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/@tiptap/react/dist/index.js'), 'vendor-tiptap');
  assert.equal(mod.vendorChunk('/repo/web/node_modules/prosemirror-view/dist/index.js'), 'vendor-tiptap');
  assert.equal(mod.vendorChunk('/repo/web/client/src/cv/Board.tsx'), undefined);
  assert.equal(mod.vendorChunk('/repo/web/client/src/cv/MdTable.tsx'), undefined);
});

test('构建与服务端入口接线：妙搭与 selfhost 均接入稳定拆包与压缩中间件，保留品牌头与静态缓存头', () => {
  const hostedVite = readWeb('vite.config.ts');
  assert.match(hostedVite, /vite-vendor-chunks/u);
  assert.match(hostedVite, /manualChunks/u);
  assert.match(hostedVite, /coveyBrandHead\(\)/u);
  assert.match(hostedVite, /webBuildMeta\(\)/u);

  const selfhostVite = readWeb('vite.selfhost.config.ts');
  assert.match(selfhostVite, /vite-vendor-chunks/u);
  assert.match(selfhostVite, /manualChunks/u);
  assert.match(selfhostVite, /brotliCompressSync/u);
  assert.match(selfhostVite, /gzipSync/u);
  assert.match(selfhostVite, /webBuildMeta\(\)/u);

  const hostedMain = readWeb('server/main.ts');
  assert.match(hostedMain, /workbench\.gzip/u);
  assert.match(hostedMain, /createApiGzipMiddleware|apiGzipMiddleware/u);

  const selfhostMain = readWeb('server/selfhost/main.ts');
  assert.match(selfhostMain, /workbench\.gzip/u);
  assert.match(selfhostMain, /static-compress/u);
  assert.match(selfhostMain, /createStaticCompressMiddleware/u);
  const compressIdx = selfhostMain.indexOf('createStaticCompressMiddleware');
  const staticIdx = selfhostMain.indexOf('useStaticAssets');
  assert.ok(compressIdx > 0 && staticIdx > compressIdx, '静态压缩中间件必须挂在 useStaticAssets 之前');
});

test('workbench.gzip：Accept-Encoding q 权重、路径旁路与可压缩 MIME 判定准确', async () => {
  const G = await importWebModule('server/modules/workbench/workbench.gzip.ts');
  assert.equal(G.acceptsGzip('gzip, deflate, br'), true);
  assert.equal(G.acceptsGzip('br, x-gzip;q=0.5'), true);
  assert.equal(G.acceptsGzip('*'), true);
  assert.equal(G.acceptsGzip('gzip;q=0'), false);
  assert.equal(G.acceptsGzip('gzip;q=0, *;q=1'), false);
  assert.equal(G.acceptsGzip('br'), false);
  assert.equal(G.acceptsGzip(''), false);

  assert.equal(G.isCompressibleContentType('application/json; charset=utf-8'), true);
  assert.equal(G.isCompressibleContentType('text/plain; charset=utf-8'), true);
  assert.equal(G.isCompressibleContentType('text/event-stream'), false);
  assert.equal(G.isCompressibleContentType('application/x-ndjson'), false);
  assert.equal(G.isCompressibleContentType('image/png'), false);
  assert.equal(G.isCompressibleContentType('application/octet-stream'), false);

  assert.equal(G.isBypassPath('/api/__platform__/http-forward'), true);
  assert.equal(G.isBypassPath('/api/uploads'), true);
  assert.equal(G.isBypassPath('/api/uploads/u1/parts'), true);
  assert.equal(G.isBypassPath('/app/app_123/api/uploads/u1/done', '/app/app_123'), true);
  assert.equal(G.isBypassPath('/openapi/sync/upload'), true);
  assert.equal(G.isBypassPath('/openapi/node/linux/sync/upload/part'), true);
  assert.equal(G.isBypassPath('/api/snapshot'), false);
  assert.equal(G.isBypassPath('/app/app_123/api/snapshot', '/app/app_123'), false);
});

test('workbench.gzip：/api/snapshot 大 JSON 自动 gzip 且体积降 >=60%，弱化强 ETag，小响应不压', async () => {
  const G = await importWebModule('server/modules/workbench/workbench.gzip.ts');
  const bigPayload = JSON.stringify({
    ok: true,
    topics: Array.from({ length: 80 }, (_, i) => ({
      key: `T${100 + i}`,
      title: `Covey 巡检与优化话题 ${i} — 接口压缩与稳定拆包测试数据`,
      status: i % 3 === 0 ? 'waiting' : 'running',
      summary: '这是一段重复度接近真实快照 JSON 的中文与英文混合摘要字段。',
    })),
  });
  const smallPayload = JSON.stringify({ ok: true });

  const srv = await startExpressLikeServer(G.createApiGzipMiddleware(), (req, res) => {
    if (req.path === '/api/snapshot') {
      res.setHeader('Content-Type', 'application/json; charset=utf-8');
      res.setHeader('ETag', '"snap-v1"');
      res.end(bigPayload);
      return;
    }
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.end(smallPayload);
  });

  try {
    const gzRes = await rawRequest(srv.baseUrl, '/api/snapshot', {
      headers: { 'accept-encoding': 'gzip, deflate, br' },
    });
    assert.equal(gzRes.status, 200);
    assert.equal(gzRes.headers['content-encoding'], 'gzip');
    assert.match(String(gzRes.headers.vary || ''), /Accept-Encoding/iu);
    assert.equal(gzRes.headers.etag, 'W/"snap-v1"');
    const decoded = gunzipSync(gzRes.body).toString('utf8');
    assert.equal(decoded, bigPayload);
    const rawBytes = Buffer.byteLength(bigPayload, 'utf8');
    const reduction = 1 - gzRes.body.length / rawBytes;
    assert.ok(reduction >= 0.6, `期望 gzip 压缩降幅 >= 60%，实测 ${(reduction * 100).toFixed(1)}%`);

    const plainRes = await rawRequest(srv.baseUrl, '/api/snapshot', {
      headers: { 'accept-encoding': 'identity' },
    });
    assert.equal(plainRes.headers['content-encoding'], undefined);
    assert.match(String(plainRes.headers.vary || ''), /Accept-Encoding/iu);
    assert.equal(plainRes.body.toString('utf8'), bigPayload);

    const smallRes = await rawRequest(srv.baseUrl, '/api/me', {
      headers: { 'accept-encoding': 'gzip' },
    });
    assert.equal(smallRes.headers['content-encoding'], undefined);
    assert.equal(smallRes.body.toString('utf8'), smallPayload);
  } finally {
    await srv.close();
  }
});

test('workbench.gzip：护栏验证——SSE 流式响应零缓冲不压、Range 请求、/api/uploads、/openapi 下载均不压缩', async () => {
  const G = await importWebModule('server/modules/workbench/workbench.gzip.ts');
  const repeated = JSON.stringify({ data: 'covey-bypass-check-'.repeat(80) });
  let releaseSecondSseChunk = null;

  const srv = await startExpressLikeServer(G.createApiGzipMiddleware(), (req, res) => {
    if (req.path === '/api/stream') {
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache',
      });
      res.write(`data: ${'chunk-1-'.repeat(60)}\n\n`);
      releaseSecondSseChunk = () => {
        res.write('data: chunk-2\n\n');
        res.end();
      };
      return;
    }
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.end(repeated);
  });

  try {
    // 1. SSE 首包必须在 res.end() 之前即时送达，且不能有 Content-Encoding: gzip
    const http = await import('node:http');
    const sseResult = await new Promise((resolve, reject) => {
      const u = new URL('/api/stream', srv.baseUrl);
      const req = http.request(
        {
          hostname: u.hostname,
          port: u.port,
          path: u.pathname,
          headers: { 'accept-encoding': 'gzip' },
        },
        (res) => {
          let firstChunkAt = 0;
          let buf = '';
          res.on('data', (chunk) => {
            buf += chunk.toString('utf8');
            if (!firstChunkAt && buf.includes('chunk-1-')) {
              firstChunkAt = Date.now();
              // 首块到达后再释放第二块并结束流，证明没有缓冲整个响应
              releaseSecondSseChunk?.();
            }
          });
          res.on('end', () => {
            resolve({ headers: res.headers, firstChunkAt, body: buf });
          });
        },
      );
      req.on('error', reject);
      req.end();
    });
    assert.equal(sseResult.headers['content-encoding'], undefined);
    assert.ok(sseResult.firstChunkAt > 0, 'SSE 首块应即时送达而非等待 res.end');
    assert.match(sseResult.body, /chunk-2/u);

    // 2. Range 请求不压缩
    const rangeRes = await rawRequest(srv.baseUrl, '/api/snapshot', {
      headers: { 'accept-encoding': 'gzip', range: 'bytes=0-127' },
    });
    assert.equal(rangeRes.headers['content-encoding'], undefined);
    assert.equal(rangeRes.body.toString('utf8'), repeated);

    // 3. /api/uploads 不压缩
    const uploadRes = await rawRequest(srv.baseUrl, '/api/uploads/up_1/parts', {
      method: 'POST',
      headers: { 'accept-encoding': 'gzip' },
    });
    assert.equal(uploadRes.headers['content-encoding'], undefined);

    // 4. /openapi 下载不压缩
    const openapiRes = await rawRequest(srv.baseUrl, '/openapi/sync/upload/part?id=up_1&n=0', {
      headers: { 'accept-encoding': 'gzip' },
    });
    assert.equal(openapiRes.headers['content-encoding'], undefined);

    // 5. 多块流式 JSON 写入正常压缩并完整还原
    const srv2 = await startExpressLikeServer(G.createApiGzipMiddleware(), (_req, res) => {
      res.setHeader('Content-Type', 'application/json; charset=utf-8');
      res.write('{"part1":"');
      res.write('a'.repeat(300));
      res.write('","part2":"');
      res.write('b'.repeat(300));
      res.end('"}');
    });
    try {
      const multiRes = await rawRequest(srv2.baseUrl, '/api/turns', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(multiRes.headers['content-encoding'], 'gzip');
      const parsed = JSON.parse(gunzipSync(multiRes.body).toString('utf8'));
      assert.equal(parsed.part1.length, 300);
      assert.equal(parsed.part2.length, 300);
    } finally {
      await srv2.close();
    }
  } finally {
    await srv.close();
  }
});

test('static-compress：优先协商 .br/.gz 伴随文件，缺失/过期自动回退实时压缩，支持 304 并跳过 Range 与路径穿越', async () => {
  const S = await importWebModule('server/selfhost/static-compress.ts');
  assert.equal(S.pickEncoding('gzip, deflate, br'), 'br');
  assert.equal(S.pickEncoding('br;q=0, gzip;q=1'), 'gzip');
  assert.equal(S.pickEncoding('br;q=0.2, gzip;q=0.8'), 'gzip');
  assert.equal(S.pickEncoding('identity'), null);

  const dir = mkdtempSync(join(tmpdir(), 'covey-static-compress-'));
  try {
    mkdirSync(join(dir, 'assets'), { recursive: true });
    const jsText = `export const payload = "${'covey-selfhost-static-chunk-'.repeat(80)}";\n`;
    const jsPath = join(dir, 'assets', 'vendor-react-abc123.js');
    writeFileSync(jsPath, jsText, 'utf8');
    writeFileSync(`${jsPath}.br`, brotliCompressSync(Buffer.from(jsText, 'utf8')));
    writeFileSync(`${jsPath}.gz`, gzipSync(Buffer.from(jsText, 'utf8')));

    // 无伴随文件的 CSS 走实时压缩
    const cssText = `.covey-box { ${'border-radius: 8px; padding: 12px; '.repeat(40)} }\n`;
    const cssPath = join(dir, 'assets', 'style-xyz.css');
    writeFileSync(cssPath, cssText, 'utf8');

    // 过期的伴随文件应回退到实时压缩新内容
    const stalePath = join(dir, 'assets', 'stale.js');
    writeFileSync(stalePath, `export const v = "${'fresh-content-'.repeat(60)}";\n`, 'utf8');
    writeFileSync(`${stalePath}.gz`, gzipSync(Buffer.from('old-stale-body', 'utf8')));
    const oldTime = new Date(Date.now() - 60_000);
    utimesSync(`${stalePath}.gz`, oldTime, oldTime);

    const srv = await startExpressLikeServer(S.createStaticCompressMiddleware(dir), (req, res) => {
      res.statusCode = 200;
      res.setHeader('X-Fallback', 'next');
      res.end(`fallback:${req.path}`);
    });

    try {
      // 1. 优先返回 .br + immutable 缓存头 + Vary + 弱 ETag
      const brRes = await rawRequest(srv.baseUrl, '/assets/vendor-react-abc123.js', {
        headers: { 'accept-encoding': 'gzip, deflate, br' },
      });
      assert.equal(brRes.status, 200);
      assert.equal(brRes.headers['content-encoding'], 'br');
      assert.equal(brRes.headers['cache-control'], 'public, max-age=31536000, immutable');
      assert.match(String(brRes.headers.vary || ''), /Accept-Encoding/iu);
      assert.match(String(brRes.headers.etag || ''), /^W\/"/u);
      assert.equal(brotliDecompressSync(brRes.body).toString('utf8'), jsText);

      // 2. 命中 If-None-Match 返回 304
      const notMod = await rawRequest(srv.baseUrl, '/assets/vendor-react-abc123.js', {
        headers: {
          'accept-encoding': 'gzip, deflate, br',
          'if-none-match': String(brRes.headers.etag),
        },
      });
      assert.equal(notMod.status, 304);
      assert.equal(notMod.body.length, 0);

      // 3. 仅支持 gzip 时返回 .gz
      const gzRes = await rawRequest(srv.baseUrl, '/assets/vendor-react-abc123.js', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(gzRes.headers['content-encoding'], 'gzip');
      assert.equal(gunzipSync(gzRes.body).toString('utf8'), jsText);

      // 4. 缺失伴随文件走实时压缩
      const dynRes = await rawRequest(srv.baseUrl, '/assets/style-xyz.css', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(dynRes.headers['content-encoding'], 'gzip');
      assert.equal(gunzipSync(dynRes.body).toString('utf8'), cssText);

      // 5. 过期伴随文件不返回旧内容，回退实时压缩最新内容
      const freshRes = await rawRequest(srv.baseUrl, '/assets/stale.js', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(freshRes.headers['content-encoding'], 'gzip');
      assert.match(gunzipSync(freshRes.body).toString('utf8'), /fresh-content-/u);

      // 6. Range 请求必须跳过压缩交给下游
      const rangeRes = await rawRequest(srv.baseUrl, '/assets/vendor-react-abc123.js', {
        headers: { 'accept-encoding': 'br, gzip', range: 'bytes=0-15' },
      });
      assert.equal(rangeRes.headers['content-encoding'], undefined);
      assert.equal(rangeRes.headers['x-fallback'], 'next');

      // 7. 路径穿越与 /openapi、/api 必须放行给下游
      const travRes = await rawRequest(srv.baseUrl, '/%2e%2e/package.json', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(travRes.headers['x-fallback'], 'next');
      const apiRes = await rawRequest(srv.baseUrl, '/api/snapshot', {
        headers: { 'accept-encoding': 'gzip' },
      });
      assert.equal(apiRes.headers['x-fallback'], 'next');
    } finally {
      await srv.close();
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
