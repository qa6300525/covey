// 远端执行中转（/openapi/sync/exec/* 与 /openapi/node/:node/sync/exec/*）接口级测试：
// 起真实 NestJS + PGlite 服务，验证鉴权、心跳、节点列表、调用入队、原子领取、长轮询即时唤醒、取消与防冲突。
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import net from 'node:net';

const WEB = new URL('../', import.meta.url).pathname;
const MAIN = join(WEB, 'dist-selfhost/server/selfhost/main.js');
const KEY = 'test-exec-relay-key-0123456789';

let dir;
let child;
let base;
const logs = [];

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, '127.0.0.1', () => {
      const addr = s.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      s.close(() => resolve(port));
    });
    s.on('error', reject);
  });
}

async function waitHealth(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${url}/healthz`);
      if (r.ok) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`selfhost server did not become ready:\n${logs.join('')}`);
}

async function req(path, { method = 'GET', body, key = KEY } = {}) {
  const headers = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const r = await fetch(`${base}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  let json = null;
  try {
    json = JSON.parse(text);
  } catch {
    json = text;
  }
  return { status: r.status, json };
}

before(async () => {
  assert.ok(existsSync(MAIN), `请先运行 npm run build:selfhost:server（缺少 ${MAIN}）`);
  dir = mkdtempSync(join(tmpdir(), 'covey-exec-relay-'));
  const keyFile = join(dir, 'openapi.key');
  writeFileSync(keyFile, KEY, { mode: 0o600 });
  const port = await freePort();
  base = `http://127.0.0.1:${port}`;
  child = spawn(process.execPath, [MAIN], {
    env: {
      ...process.env,
      COVEY_WEB_HOST: '127.0.0.1',
      COVEY_WEB_PORT: String(port),
      COVEY_WEB_DB_DIR: join(dir, 'db'),
      COVEY_WEB_KEY_FILE: keyFile,
      COVEY_WEB_PUBLIC: '',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (d) => logs.push(String(d)));
  child.stderr.on('data', (d) => logs.push(String(d)));
  await waitHealth(base);
});

after(async () => {
  if (child && !child.killed) {
    child.kill('SIGTERM');
    await new Promise((r) => child.once('exit', r));
  }
  if (dir) rmSync(dir, { recursive: true, force: true });
});

test('未带密钥或错误密钥访问 /openapi/sync/exec/* 被拒', async () => {
  const r1 = await req('/openapi/sync/exec/nodes', { key: '' });
  assert.equal(r1.status, 401);
  const r2 = await req('/openapi/node/win-pc/sync/exec/poll?wait_ms=0', { key: 'wrong-key' });
  assert.equal(r2.status, 401);
});

test('心跳、长轮询入队唤醒、原子领取、结果回传与即时唤醒完整闭环', async () => {
  // 1. win-pc 上报心跳
  const hb = await req('/openapi/node/win-pc/sync/exec/heartbeat', {
    method: 'POST',
    body: { os: 'Windows', hostname: 'WIN-MR', default_root: 'D:\\PicoMR', tools: ['adb', 'unity'] },
  });
  assert.equal(hb.status, 201);
  assert.equal(hb.json.ok, true);

  // 2. Mac 查询在线节点
  const nodes = await req('/openapi/sync/exec/nodes');
  assert.equal(nodes.status, 200);
  assert.equal(nodes.json.nodes.length, 1);
  assert.equal(nodes.json.nodes[0].node, 'win-pc');
  assert.equal(nodes.json.nodes[0].online, true);
  assert.equal(nodes.json.nodes[0].info.hostname, 'WIN-MR');

  // 3. win-pc 先发起长轮询等待调用，Mac 随后 120ms 发起调用，应即时唤醒
  const pollPromise = req('/openapi/node/win-pc/sync/exec/poll?wait_ms=5000');
  await new Promise((r) => setTimeout(r, 120));
  const enq = await req('/openapi/sync/exec/call', {
    method: 'POST',
    body: { node: 'win-pc', tool: 'win_exec', args: { command: 'adb devices' }, timeout_sec: 30 },
  });
  assert.equal(enq.status, 201);
  assert.ok(enq.json.call_id);
  const callId = enq.json.call_id;

  const polled = await pollPromise;
  assert.equal(polled.status, 200);
  assert.equal(polled.json.call.call_id, callId);
  assert.equal(polled.json.call.tool, 'win_exec');

  // 4. 已被领取的调用不会再被重复领取
  const secondPoll = await req('/openapi/node/win-pc/sync/exec/poll?wait_ms=0');
  assert.equal(secondPoll.status, 200);
  assert.equal(secondPoll.json.call, null);

  // 5. Mac 长轮询等结果，win-pc 回传后即时收到
  const waitResPromise = req(`/openapi/sync/exec/result?call_id=${callId}&wait_ms=5000`);
  await new Promise((r) => setTimeout(r, 120));
  const postRes = await req('/openapi/node/win-pc/sync/exec/result', {
    method: 'POST',
    body: { call_id: callId, ok: true, result: { exit_code: 0, stdout: 'PICO_SPACE_PRO\tdevice' }, error: '' },
  });
  assert.equal(postRes.status, 201);
  assert.equal(postRes.json.ok, true);

  const got = await waitResPromise;
  assert.equal(got.status, 200);
  assert.equal(got.json.status, 'done');
  assert.equal(got.json.call_ok, true);
  assert.equal(got.json.result.stdout, 'PICO_SPACE_PRO\tdevice');
});

test('取消调用与节点隔离（跨节点提交结果被拒）', async () => {
  const enq = await req('/openapi/sync/exec/call', {
    method: 'POST',
    body: { node: 'win-pc', tool: 'win_info', args: {} },
  });
  const callId = enq.json.call_id;

  const wrongNode = await req('/openapi/node/other-pc/sync/exec/result', {
    method: 'POST',
    body: { call_id: callId, ok: true, result: {} },
  });
  assert.equal(wrongNode.json.ok, false);

  const cancel = await req('/openapi/sync/exec/cancel', {
    method: 'POST',
    body: { call_id: callId },
  });
  assert.equal(cancel.json.ok, true);

  const afterCancel = await req(`/openapi/sync/exec/result?call_id=${callId}&wait_ms=0`);
  assert.equal(afterCancel.json.status, 'cancelled');
});
