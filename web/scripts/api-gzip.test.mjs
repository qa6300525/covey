import assert from 'node:assert/strict';
import http from 'node:http';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';

const here = dirname(fileURLToPath(import.meta.url));
const serverDir = resolve(here, '..', 'server', 'modules', 'workbench');

function requestRaw(port, path, { method = 'GET', headers = {} } = {}) {
  return new Promise((resolveReq, reject) => {
    const req = http.request({ hostname: '127.0.0.1', port, path, method, headers }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolveReq({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
    });
    req.on('error', reject);
    req.end();
  });
}

async function withServer(middleware, handler, fn) {
  const srv = http.createServer((req, res) => {
    middleware(req, res, () => handler(req, res));
  });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const { port } = srv.address();
  try {
    await fn(port);
  } finally {
    await new Promise((r) => srv.close(r));
  }
}

test('acceptsGzip 与 MIME / no-transform / ETag 弱化纯函数边界正确', async () => {
  const G = await import(resolve(serverDir, 'workbench.gzip.ts'));
  assert.equal(G.API_GZIP_THRESHOLD, 256);

  // Accept-Encoding 解析（含 q=0 与 x-gzip 与 *）
  assert.equal(G.acceptsGzip('gzip'), true);
  assert.equal(G.acceptsGzip('br, gzip;q=0.8'), true);
  assert.equal(G.acceptsGzip('x-gzip'), true);
  assert.equal(G.acceptsGzip('deflate, *;q=0.5'), true);
  assert.equal(G.acceptsGzip('gzip;q=0, *;q=1'), false);
  assert.equal(G.acceptsGzip('deflate, *;q=0'), false);
  assert.equal(G.acceptsGzip('br, deflate'), false);
  assert.equal(G.acceptsGzip(''), false);
  assert.equal(G.acceptsGzip(undefined), false);

  // 可压缩 MIME 与跳过流式/SSE/二进制
  assert.equal(G.isCompressibleContentType('application/json; charset=utf-8'), true);
  assert.equal(G.isCompressibleContentType('application/problem+json'), true);
  assert.equal(G.isCompressibleContentType('text/plain; charset=utf-8'), true);
  assert.equal(G.isCompressibleContentType('image/svg+xml'), true);
  assert.equal(G.isCompressibleContentType('text/event-stream'), false);
  assert.equal(G.isCompressibleContentType('application/x-ndjson'), false);
  assert.equal(G.isCompressibleContentType('image/webp'), false);
  assert.equal(G.isCompressibleContentType('image/png'), false);
  assert.equal(G.isCompressibleContentType('application/octet-stream'), false);
  assert.equal(G.isCompressibleContentType('application/gzip'), false);
  assert.equal(G.isCompressibleContentType(''), false);

  // no-transform 与弱 ETag
  assert.equal(G.hasNoTransform('private, no-transform'), true);
  assert.equal(G.hasNoTransform('private, no-cache'), false);
  assert.equal(G.weakenEtag('"abc123"'), 'W/"abc123"');
  assert.equal(G.weakenEtag('W/"abc123"'), 'W/"abc123"');
});

test('/api/* 自动 gzip 压缩：256B UTF-8 阈值、Vary 去重、弱 ETag 与 304 正常', async () => {
  const G = await import(resolve(serverDir, 'workbench.gzip.ts'));
  const R = await import(resolve(serverDir, 'workbench.respond.ts'));
  const mw = G.createApiGzipMiddleware();

  const bigPayload = { items: Array.from({ length: 24 }, (_, i) => ({ id: i, text: `第 ${i} 条长对话快照记录内容` })) };
  const smallPayload = { ok: true, msg: '短包' }; // < 256B
  const cjk255 = '中'.repeat(85); // 255 UTF-8 bytes
  const cjk258 = '中'.repeat(86); // 258 UTF-8 bytes

  await withServer(
    mw,
    (req, res) => {
      if (req.url === '/api/big') {
        R.sendJson(req, res, bigPayload, { etag: true });
        return;
      }
      if (req.url === '/api/strong-etag') {
        const buf = Buffer.from(JSON.stringify(bigPayload), 'utf8');
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('ETag', '"strong-tag"');
        res.setHeader('Vary', 'Origin');
        res.setHeader('Content-Length', String(buf.length));
        res.end(buf);
        return;
      }
      if (req.url === '/api/small') {
        R.sendJson(req, res, smallPayload);
        return;
      }
      if (req.url === '/api/cjk255') {
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
        res.end(cjk255);
        return;
      }
      if (req.url === '/api/cjk258') {
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
        res.end(cjk258);
        return;
      }
      if (req.url === '/api/image') {
        const raw = Buffer.alloc(1024, 0xab);
        res.setHeader('Content-Type', 'image/webp');
        res.setHeader('Content-Length', String(raw.length));
        res.end(raw);
        return;
      }
      if (req.url === '/api/sse') {
        res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
        res.write(`data: ${'x'.repeat(400)}\n\n`);
        res.end();
        return;
      }
      if (req.url === '/api/no-transform') {
        const buf = Buffer.from(JSON.stringify(bigPayload), 'utf8');
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('Cache-Control', 'private, no-transform');
        res.end(buf);
        return;
      }
      if (req.url === '/api/stream-big') {
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.write('{"chunk":"');
        res.write('a'.repeat(300));
        res.end('"}');
        return;
      }
      if (req.url === '/api/stream-small') {
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
        res.write('hello ');
        res.end('world');
        return;
      }
      if (req.url === '/api/null') {
        R.sendJson(req, res, null);
        return;
      }
      res.statusCode = 204;
      res.end();
    },
    async (port) => {
      // 1. 大响应带 Accept-Encoding: gzip -> 压缩生效 + 弱 ETag 保留 + Vary
      const r1 = await requestRaw(port, '/api/big', { headers: { 'Accept-Encoding': 'gzip, deflate' } });
      assert.equal(r1.status, 200);
      assert.equal(r1.headers['content-encoding'], 'gzip');
      assert.match(String(r1.headers.vary || ''), /Accept-Encoding/i);
      assert.match(String(r1.headers.etag || ''), /^W\/"/);
      assert.equal(Number(r1.headers['content-length']), r1.body.length);
      const rawJson = JSON.stringify(bigPayload);
      assert.ok(r1.body.length < Buffer.byteLength(rawJson, 'utf8'));
      assert.deepEqual(JSON.parse(gunzipSync(r1.body).toString('utf8')), bigPayload);

      // 2. 带上刚才返回的弱 ETag 发 If-None-Match -> 304、无 content-encoding、空 body、带 Vary
      const r304 = await requestRaw(port, '/api/big', {
        headers: { 'Accept-Encoding': 'gzip', 'If-None-Match': String(r1.headers.etag) },
      });
      assert.equal(r304.status, 304);
      assert.equal(r304.headers['content-encoding'], undefined);
      assert.equal(r304.body.length, 0);
      assert.match(String(r304.headers.vary || ''), /Accept-Encoding/i);

      // 3. 强 ETag 自动弱化为 W/"..."，且保留已有 Vary: Origin
      const rStrong = await requestRaw(port, '/api/strong-etag', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rStrong.headers['content-encoding'], 'gzip');
      assert.equal(rStrong.headers.etag, 'W/"strong-tag"');
      assert.match(String(rStrong.headers.vary || ''), /Origin/i);
      assert.match(String(rStrong.headers.vary || ''), /Accept-Encoding/i);

      // 4. 客户端不接受 gzip（缺失或 q=0）-> 明文返回且带 Vary
      const rPlain = await requestRaw(port, '/api/big');
      assert.equal(rPlain.status, 200);
      assert.equal(rPlain.headers['content-encoding'], undefined);
      assert.match(String(rPlain.headers.vary || ''), /Accept-Encoding/i);
      assert.deepEqual(JSON.parse(rPlain.body.toString('utf8')), bigPayload);

      const rReject = await requestRaw(port, '/api/big', { headers: { 'Accept-Encoding': 'gzip;q=0' } });
      assert.equal(rReject.headers['content-encoding'], undefined);

      // 5. 256B UTF-8 字节边界（255B 明文、258B 压缩、小包明文、null 空包明文）
      const rSmall = await requestRaw(port, '/api/small', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rSmall.headers['content-encoding'], undefined);
      assert.deepEqual(JSON.parse(rSmall.body.toString('utf8')), smallPayload);

      const r255 = await requestRaw(port, '/api/cjk255', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(r255.headers['content-encoding'], undefined);
      assert.equal(r255.body.toString('utf8'), cjk255);

      const r258 = await requestRaw(port, '/api/cjk258', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(r258.headers['content-encoding'], 'gzip');
      assert.equal(gunzipSync(r258.body).toString('utf8'), cjk258);

      const rNull = await requestRaw(port, '/api/null', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rNull.status, 200);
      assert.equal(rNull.headers['content-encoding'], undefined);
      assert.equal(rNull.body.length, 0);

      // 6. 二进制、SSE、no-transform、HEAD、204 跳过压缩
      const rImg = await requestRaw(port, '/api/image', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rImg.headers['content-encoding'], undefined);
      assert.equal(rImg.body.length, 1024);

      const rSse = await requestRaw(port, '/api/sse', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rSse.headers['content-encoding'], undefined);
      assert.match(rSse.body.toString('utf8'), /^data: x+/);

      const rNoTrans = await requestRaw(port, '/api/no-transform', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rNoTrans.headers['content-encoding'], undefined);

      const rHead = await requestRaw(port, '/api/big', { method: 'HEAD', headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rHead.headers['content-encoding'], undefined);
      assert.equal(rHead.body.length, 0);

      const r204 = await requestRaw(port, '/api/204', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(r204.status, 204);
      assert.equal(r204.headers['content-encoding'], undefined);

      // 7. 多块 res.write：>=256B 流式 gzip，<256B 明文合发
      const rStreamBig = await requestRaw(port, '/api/stream-big', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rStreamBig.headers['content-encoding'], 'gzip');
      assert.deepEqual(JSON.parse(gunzipSync(rStreamBig.body).toString('utf8')), { chunk: 'a'.repeat(300) });

      const rStreamSmall = await requestRaw(port, '/api/stream-small', { headers: { 'Accept-Encoding': 'gzip' } });
      assert.equal(rStreamSmall.headers['content-encoding'], undefined);
      assert.equal(rStreamSmall.body.toString('utf8'), 'hello world');
    },
  );
});

test('WorkbenchModule 统一为 hosted 与 selfhost 的 /api/* 挂载自动 gzip 中间件', () => {
  const mod = readFileSync(resolve(serverDir, 'workbench.module.ts'), 'utf8');
  assert.match(mod, /workbench\.gzip/u);
  assert.match(mod, /apiGzipMiddleware/u);
  assert.match(mod, /forRoutes\(['"]\/api['"],\s*['"]\/api\/\*['"]\)/u);
});

test('/api/__platform__/ 跳过 gzip、流式 pipe 正确透传背压 drain 且支持数组 Set-Cookie', async () => {
  const { Readable } = await import('node:stream');
  const G = await import(resolve(serverDir, 'workbench.gzip.ts'));
  const mw = G.createApiGzipMiddleware();
  assert.equal(G.isPlatformBypassPath('/api/__platform__/http-forward'), true);
  assert.equal(G.isPlatformBypassPath('/api/__platform__'), true);
  assert.equal(G.isPlatformBypassPath('/api/snapshot'), false);

  const chunk = 'x'.repeat(64 * 1024);
  const count = 20;
  let drainFired = 0;

  await withServer(
    mw,
    (req, res) => {
      if (req.url === '/api/__platform__/http-forward') {
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.end(JSON.stringify({ forwarded: 'a'.repeat(1024) }));
        return;
      }
      if (req.url === '/api/pipe-big') {
        res.setHeader('Content-Type', 'text/plain; charset=utf-8');
        res.on('drain', () => {
          drainFired += 1;
        });
        const src = Readable.from(
          (function* () {
            for (let i = 0; i < count; i += 1) yield Buffer.from(chunk);
          })(),
        );
        src.pipe(res);
        return;
      }
      if (req.url === '/api/set-cookie-array') {
        res.writeHead(200, ['Set-Cookie', 'a=1', 'Set-Cookie', 'b=2', 'Content-Type', 'application/json']);
        res.end(JSON.stringify({ body: 'z'.repeat(1024) }));
        return;
      }
      res.statusCode = 404;
      res.end();
    },
    async (port) => {
      // 1. /api/__platform__/* 原样透传，不加 gzip 也不加 Vary
      const rPlat = await requestRaw(port, '/api/__platform__/http-forward', {
        headers: { 'Accept-Encoding': 'gzip' },
      });
      assert.equal(rPlat.status, 200);
      assert.equal(rPlat.headers['content-encoding'], undefined);
      assert.equal(JSON.parse(rPlat.body.toString('utf8')).forwarded.length, 1024);

      // 2. 1.3 MB 流式 pipe 触发 gzip 背压并正常透传 drain 收尾
      const rPipe = await requestRaw(port, '/api/pipe-big', {
        headers: { 'Accept-Encoding': 'gzip' },
      });
      assert.equal(rPipe.status, 200);
      assert.equal(rPipe.headers['content-encoding'], 'gzip');
      assert.equal(gunzipSync(rPipe.body).length, chunk.length * count);
      assert.ok(drainFired > 0, 'expected res drain event to fire during streaming backpressure');

      // 3. writeHead 原始数组形式多个 Set-Cookie 全部保留
      const rCookie = await requestRaw(port, '/api/set-cookie-array', {
        headers: { 'Accept-Encoding': 'gzip' },
      });
      assert.equal(rCookie.headers['content-encoding'], 'gzip');
      assert.deepEqual(rCookie.headers['set-cookie'], ['a=1', 'b=2']);
    },
  );
});
