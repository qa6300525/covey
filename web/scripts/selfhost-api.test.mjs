// 自托管服务的接口级测试：起真服务（构建产物 dist-selfhost，PGlite 用临时目录），走完密钥、登录、会话、频控的全流程。
// 先 npm run build:selfhost:server（test:selfhost-api 脚本会先构建）。端口 18690–18699 里找一个空的。
// 公网 HTTPS 也一并测：公网监听绑 127.0.0.1 的另一个端口（18760–18779），用生成的自签证书做 ca 去连。
// 设了 SELFHOST_TEST_DATABASE_URL 就改连那个外部 Postgres（要一个空库），验 DATABASE_URL 那条路。
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import { X509Certificate } from 'node:crypto';
import { brotliCompressSync, brotliDecompressSync, gunzipSync } from 'node:zlib';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import net from 'node:net';
import { createRequire } from 'node:module';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';

const WEB = new URL('../', import.meta.url).pathname;
const MAIN = join(WEB, 'dist-selfhost/server/selfhost/main.js');
const KEY = 'test-key-not-real-0123456789';
const SECOND_KEY = 'second-key-not-real-abcdef';
const CHROME_MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36';

let dir;
let child;
let base;
let keyFile;
let pubPort;
const output = [];
const extra = []; // 额外起的服务（恢复、证书出错那几个），after 里一起停
const usedPorts = new Set();

function freePort(port) {
  return new Promise((ok) => {
    const s = net.createServer();
    s.once('error', () => ok(false));
    s.listen(port, '127.0.0.1', () => s.close(() => ok(true)));
  });
}

/** 18760–18779 里取一个没人用的端口 */
async function takePort() {
  for (let p = 18760; p <= 18779; p += 1) {
    if (usedPorts.has(p) || !(await freePort(p))) continue;
    usedPorts.add(p);
    return p;
  }
  throw new Error('18760-18779 没有空端口');
}

/** 起一份服务，等回环 /healthz 回的 pid 是它自己才算起来。别的工作树同时在跑这组测试时，查端口空闲和服务真正监听之间有空档，
 *  两边可能挑中同一个端口：后到的那份绑不上会退出，请求却落到对方的服务上，整组测试跟着错。认出来就换个端口重起，最多 5 次 */
async function launch(pickPort, envOf, outs) {
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const port = await pickPort();
    const c = spawn(process.execPath, [MAIN], { cwd: WEB, env: envOf(port), stdio: ['ignore', 'pipe', 'pipe'] });
    c.stdout.on('data', (d) => outs.push(String(d)));
    c.stderr.on('data', (d) => outs.push(String(d)));
    const url = `http://127.0.0.1:${port}`;
    const t0 = Date.now();
    while (c.exitCode === null && c.signalCode === null) {
      try {
        if ((await (await fetch(`${url}/healthz`)).json()).pid === c.pid) return { child: c, port, url };
      } catch {
        // 还没起来
      }
      if (Date.now() - t0 > 60000) {
        c.kill('SIGTERM');
        throw new Error(`服务没起来：${outs.join('')}`);
      }
      await new Promise((r) => setTimeout(r, 200));
    }
  }
  throw new Error(`换了 5 个端口服务都没起来：${outs.join('')}`);
}

const mainTried = new Set();
/** 18690–18699 里取一个没人用、这次还没试过的端口 */
async function mainPort() {
  for (let p = 18690; p <= 18699; p += 1) {
    if (mainTried.has(p) || !(await freePort(p))) continue;
    mainTried.add(p);
    return p;
  }
  throw new Error('18690-18699 没有空端口');
}

before(async () => {
  assert.ok(existsSync(MAIN), '先构建：npm run build:selfhost:server');
  pubPort = await takePort();
  dir = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-api-'));
  keyFile = join(dir, 'key');
  writeFileSync(keyFile, `${KEY}\n`, { mode: 0o600 });
  const staticDir = join(dir, 'client');
  // 页面带的构建时刻（shared/webBuild.ts）：服务端只在启动时读它，快照和发件的响应带在头里；起来以后删掉这个页面，
  // 后面“没构建前端时 index 是 404 说明”照旧
  mkdirSync(staticDir, { recursive: true });
  writeFileSync(join(staticDir, 'index.html'), `<html><head><meta name="covey-web-build" content="${BUILT}"></head><body></body></html>`);
  const up = await launch(
    mainPort,
    (port) => ({ ...process.env, COVEY_WEB_PORT: String(port), COVEY_WEB_DB_DIR: join(dir, 'db'), COVEY_WEB_KEY_FILE: keyFile, COVEY_WEB_STATIC_DIR: staticDir, COVEY_WEB_PUBLIC_NAMES: '127.0.0.1', COVEY_WEB_PUBLIC_PORT: String(pubPort), COVEY_WEB_PUBLIC_HOST: '127.0.0.1', COVEY_WEB_TLS_DIR: join(dir, 'tls'), DATABASE_URL: process.env.SELFHOST_TEST_DATABASE_URL || '', NODE_ENV: 'production' }),
    output,
  );
  child = up.child;
  base = up.url;
  for (let i = 0; i < 300; i += 1) {
    try {
      await fetch(`${base}/api/me`);  // 页面接口也通了（/healthz 挂在 Nest 路由前面）
      break;
    } catch {
      await new Promise((r) => setTimeout(r, 200));
    }
  }
  rmSync(join(staticDir, 'index.html'));
  for (let i = 0; i < 100; i += 1) {
    const h = await (await fetch(`${base}/healthz`)).json();
    if (h.public?.listening || h.public?.error) break;
    await new Promise((r) => setTimeout(r, 100));
  }
});

after(() => {
  for (const e of extra) e.kill('SIGTERM');
  if (child && !child.killed) child.kill('SIGTERM');
  if (dir) rmSync(dir, { recursive: true, force: true });
});

const cookieOf = (res, name) => {
  for (const c of res.headers.getSetCookie()) if (c.startsWith(`${name}=`)) return c;
  return null;
};
const cookiePair = (setCookie) => setCookie.split(';')[0];
const BUILT = 1796116736631;
/** v92：/sync 应答带的这一版网页（测试的 index.html 没写构建提交） */
const PAGE = { web_rev: '', web_build: BUILT, stale_tabs: 0 };
const api = (path, { method = 'GET', cookie = '', body, headers = {} } = {}) =>
  fetch(`${base}${path}`, {
    method,
    headers: { 'user-agent': CHROME_MAC, ...(method !== 'GET' ? { 'x-covey-csrf': '1' } : {}), ...(cookie ? { cookie } : {}), ...(body ? { 'content-type': 'application/json' } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined,
  });
const open = (path, { method = 'GET', body, key = KEY, headers = {} } = {}) =>
  fetch(`${base}/openapi/sync/${path}`, {
    method,
    headers: { ...(key ? { authorization: `Bearer ${key}` } : {}), ...(body ? { 'content-type': 'application/json' } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined,
  });

let ip = 10;
/** 发起一次登录，用 X-Forwarded-For（本机来的才信）换一个来源 IP，避开同 IP 30 秒一次 */
async function startLogin() {
  ip += 1;
  const res = await api('/api/auth/login-requests', { method: 'POST', headers: { 'x-forwarded-for': `203.0.113.${ip}` } });
  return res;
}
const decide = (id, decision) =>
  open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'login', key: id, rev: `d-${decision}`, data: { decision, decided_at: new Date().toISOString() } }] } });

test('开放接口：没有密钥、错密钥、格式不对都拒绝，对的放行', async () => {
  assert.equal((await open('inbox', { key: '' })).status, 401);
  assert.equal((await open('inbox', { key: 'wrong-key' })).status, 401);
  assert.equal((await open('inbox', { key: KEY.slice(0, -1) })).status, 401);
  assert.equal((await fetch(`${base}/openapi/sync/inbox`, { headers: { authorization: KEY } })).status, 401);
  const ok = await open('inbox');
  assert.equal(ok.status, 200);
  assert.deepEqual(await ok.json(), { items: [], max_seq: 0, contract: CONTRACT_VERSION, ...PAGE });
});

test('大小写换个写法也绕不过：/OPENAPI 照样要密钥，/API 照样要会话', async () => {
  for (const p of ['/OPENAPI/sync/inbox', '/OpenApi/sync/inbox', '/openAPI/sync/inbox/']) {
    assert.equal((await fetch(`${base}${p}`)).status, 401, p);
    assert.equal((await fetch(`${base}${p}`, { headers: { authorization: 'Bearer wrong-key' } })).status, 401, p);
    assert.equal((await fetch(`${base}${p}`, { headers: { authorization: `Bearer ${KEY}`, 'x-forwarded-for': '198.51.100.9' } })).status, 403, p);
  }
  const forged = await fetch(`${base}/OPENAPI/sync/upsert`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ items: [{ type: 'login', key: 'a'.repeat(32), rev: 'x', data: { decision: 'approved' } }] }),
  });
  assert.equal(forged.status, 401);
  for (const p of ['/API/home', '/Api/auth/sessions', '/api/HOME']) assert.equal((await api(p)).status, 401, p);
  assert.equal((await api('/API/auth/logout-all', { method: 'POST' })).status, 401);
});

test('开放接口：带转发头的（不是直接从本机来）拒绝；密钥文件换了读到新的', async () => {
  assert.equal((await open('inbox', { headers: { 'x-forwarded-for': '198.51.100.7' } })).status, 403);
  writeFileSync(keyFile, `${SECOND_KEY}\n`);
  const future = new Date(Date.now() + 5000);
  (await import('node:fs')).utimesSync(keyFile, future, future);
  assert.equal((await open('inbox')).status, 401);
  assert.equal((await open('inbox', { key: SECOND_KEY })).status, 200);
});

test('开放接口：推数据、取发件箱', async () => {
  const now = Date.now() / 1000;
  const res = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: 'p1', rev: 'r1', data: { title: '专项一', status: '在做', updated_at: now } },
        { type: 'topic', key: 't1', rev: 'r1', data: { title: '话题一', state: '在做', number: 1, project_key: 'p1', updated_at: now } },
        { type: 'turn', key: 't1:1', rev: 'r1', data: { topic_key: 't1', seq: 1, role: 'owner', status: 'done', body: '你好' } },
      ],
    },
  });
  assert.equal(res.status < 300, true);
  const body = await res.json();
  assert.equal(body.upserted, 3);
  assert.equal(body.skipped, 0);
  // 版本握手（T1165）：响应带这个网页的数据约定版本
  assert.equal(body.contract, CONTRACT_VERSION);
});

test('页面接口：没登录 401；伪造平台身份头也是 401', async () => {
  assert.equal((await api('/api/me')).status, 401);
  assert.equal((await api('/api/snapshot')).status, 401);
  const forged = await api('/api/snapshot', { headers: { 'x-larkgw-suda-webuser': JSON.stringify({ userId: 'selfhost-owner', userName: 'x' }) } });
  assert.equal(forged.status, 401);
  const forgedCookie = await api('/api/snapshot', { cookie: 'covey_session=not-a-real-token' });
  assert.equal(forgedCookie.status, 401);
  assert.equal((await api('/api/auth/sessions')).status, 401);
});

test('页面接口：非 GET 没有 x-covey-csrf 被拒', async () => {
  const res = await fetch(`${base}/api/auth/login-requests`, { method: 'POST', headers: { 'x-forwarded-for': '203.0.113.200' } });
  assert.equal(res.status, 403);
});

let approved; // { cookie, id }
test('登录：发起得到 4 位对照码、绑浏览器的 cookie、发件箱里有 login 操作', async () => {
  const res = await startLogin();
  assert.equal(res.status, 200);
  const { id, code, expires_at } = await res.json();
  assert.match(code, /^[A-Z0-9]{4}$/u);
  assert.match(id, /^[0-9a-f]{32}$/u);
  const left = new Date(expires_at).getTime() - Date.now();
  assert.ok(left > 4 * 60 * 1000 && left <= 5 * 60 * 1000, `过期时间 ${left}`);
  const c = cookieOf(res, 'covey_login');
  assert.ok(c);
  assert.match(c, /HttpOnly/u);
  assert.match(c, /SameSite=Lax/u);
  assert.doesNotMatch(c, /Secure/u);
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  const op = inbox.items.find((i) => i.op_id === `login-${id}`);
  assert.ok(op, '发件箱里没有 login 操作');
  assert.equal(op.kind, 'login');
  assert.equal(op.payload.request_id, id);
  assert.equal(op.payload.code, code);
  assert.equal(op.payload.browser, 'Chrome');
  assert.equal(op.payload.os, 'macOS');
  // 秒数（Covey 按秒算 5 分钟有效期），不是 ISO 字符串
  assert.equal(typeof op.payload.at, 'number');
  assert.ok(Math.abs(op.payload.at - Date.now() / 1000) < 60, `at=${op.payload.at}`);
  approved = { id, loginCookie: cookiePair(c) };
});

test('登录：没批准前一直 pending；别的浏览器（没有 cookie）问不到', async () => {
  const mine = await api(`/api/auth/login-requests/${approved.id}`, { cookie: approved.loginCookie });
  assert.deepEqual(await mine.json(), { state: 'pending' });
  assert.equal(mine.headers.getSetCookie().length, 0);
  assert.equal((await api(`/api/auth/login-requests/${approved.id}`)).status, 404);
  assert.equal((await api(`/api/auth/login-requests/${approved.id}`, { cookie: 'covey_login=other' })).status, 404);
  assert.equal((await api('/api/auth/login-requests/not-an-id', { cookie: approved.loginCookie })).status, 404);
});

test('登录：推 approved 后轮询拿到会话 cookie；一次性', async () => {
  const up = await decide(approved.id, 'approved');
  assert.equal(up.status < 300, true);
  assert.equal((await up.json()).upserted, 1);
  // 别的浏览器仍拿不到
  assert.equal((await api(`/api/auth/login-requests/${approved.id}`, { cookie: 'covey_login=other' })).status, 404);
  const res = await api(`/api/auth/login-requests/${approved.id}`, { cookie: approved.loginCookie });
  assert.deepEqual(await res.json(), { state: 'approved' });
  const s = cookieOf(res, 'covey_session');
  assert.ok(s, '没有会话 cookie');
  assert.match(s, /HttpOnly/u);
  assert.match(s, /SameSite=Lax/u);
  assert.match(s, /Max-Age=2592000/u);
  approved.session = cookiePair(s);
  const again = await api(`/api/auth/login-requests/${approved.id}`, { cookie: approved.loginCookie });
  assert.deepEqual(await again.json(), { state: 'used' });
  assert.equal(cookieOf(again, 'covey_session'), null);
});

test('登录后：读看板、话题、发一句', async () => {
  const cookie = approved.session;
  const me = await api('/api/me', { cookie });
  assert.equal(me.status, 200);
  const snap = await (await api('/api/snapshot', { cookie })).json();
  assert.ok(snap.projects.some((p) => p.key === 'p1'));
  assert.ok(snap.topics.some((t) => t.key === 't1'));
  const turns = await api('/api/topics/t1/turns', { cookie });
  assert.equal(turns.status, 200);
  assert.equal((await turns.json()).turns.length, 1);
  // 遗留无分页旧接口已下线，避免大库全表拉取，/api/topics/:key/turns 与登出接口照常保留
  assert.equal((await api('/api/topics/t1', { cookie })).status, 404);
  assert.equal((await api('/api/home', { cookie })).status, 404);
  const say = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'say-1', kind: 'say', topic_key: 't1', payload: { text: '继续' } } });
  assert.equal(say.status < 300, true, await say.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'say-1' && i.kind === 'say'));
  // 页面不能自己发 login 操作
  const forged = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'login-x', kind: 'login', payload: {} } });
  assert.equal(forged.status, 400);
});

test('话题 repos 透传：snapshot、turns 与 project brief 一致返回合法仓库且过滤负责人', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  const rawRepos = [
    { name: 'covey', mode: 'write', worktree_tail: 'covey', branch: 'topic/T9-abcd', rules_read: true },
    { name: 'docs', mode: 'read', rules_read: false },
    { name: '' },
  ];
  const wantRepos = [
    { name: 'covey', mode: 'write', worktree_tail: 'covey', branch: 'topic/T9-abcd', rules_read: true },
    { name: 'docs', mode: 'read', rules_read: false },
  ];
  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 't-repos', rev: 'r1', data: { title: '带仓库的话题', state: '在做', number: 9, project_key: 'p1', updated_at: now, workspace: 'workplace', repos: rawRepos } },
        { type: 'turn', key: 't-repos:1', rev: 'r1', data: { topic_key: 't-repos', seq: 1, role: 'owner', status: 'done', body: '修仓库透传' } },
        { type: 'topic', key: 't-lead-repos', rev: 'r1', data: { title: '负责人', kind: 'lead', state: '空闲', project_key: 'p1', updated_at: now, workspace: 'workplace', repos: rawRepos } },
      ],
    },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const snap = await (await api('/api/snapshot', { cookie })).json();
  assert.deepEqual(snap.topics.find((t) => t.key === 't-repos')?.repos, wantRepos);
  assert.equal(snap.topics.find((t) => t.key === 't-lead-repos')?.repos, undefined);
  const turns = await (await api('/api/topics/t-repos/turns', { cookie })).json();
  assert.deepEqual(turns.topic.repos, wantRepos);
  const proj = await (await api('/api/projects/p1', { cookie })).json();
  assert.deepEqual(proj.topics.find((t) => t.key === 't-repos')?.repos, wantRepos);
  assert.equal(proj.topics.find((t) => t.key === 't-lead-repos')?.repos, undefined);
});

test('数据约定 v79：owner_send 完整草稿字段经 snapshot/turns 透传，owner_send_act 校验入发件箱', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  const draftId = 'a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4';
  const digest = '0123456789ab';
  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        {
          type: 'topic',
          key: 't-owner-send',
          rev: 'os1',
          data: {
            title: '代发草稿测试话题',
            state: '空闲',
            number: 18,
            updated_at: now,
            owner_send: [
              {
                id: draftId,
                to: '张三',
                state: 'drafted',
                preview: '第一行 第二行',
                created_at: Math.round(now - 30),
                updated_at: Math.round(now - 5),
                to_kind: 'p2p',
                recipient: { name: '张三', department: '算法', email: 'zs@example.com' },
                why: '同步结果',
                text: '第一行\n第二行',
                digest,
                placeholders: ['【日期】'],
              },
              {
                id: 'b'.repeat(32),
                to: '张敏',
                state: 'choose',
                preview: '待选人',
                created_at: Math.round(now - 20),
                candidates: [{ index: 0, name: '张敏', department: '平台', email: 'zm@example.com' }],
              },
            ],
          },
        },
        { type: 'turn', key: 't-owner-send:1', rev: 'os1', data: { topic_key: 't-owner-send', seq: 1, role: 'owner', status: 'done', body: '给张三发个结论' } },
      ],
    },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const snap = await (await api('/api/snapshot', { cookie })).json();
  const topic = snap.topics.find((t) => t.key === 't-owner-send');
  assert.equal(topic?.owner_send?.length, 2);
  assert.equal(topic.owner_send[0].text, '第一行\n第二行');
  assert.equal(topic.owner_send[0].digest, digest);
  assert.deepEqual(topic.owner_send[0].recipient, { name: '张三', department: '算法', email: 'zs@example.com' });
  assert.deepEqual(topic.owner_send[0].placeholders, ['【日期】']);
  assert.equal(topic.owner_send[1].state, 'choose');
  assert.deepEqual(topic.owner_send[1].candidates, [{ index: 0, name: '张敏', department: '平台', email: 'zm@example.com' }]);

  const turns = await (await api('/api/topics/t-owner-send/turns', { cookie })).json();
  assert.equal(turns.topic.owner_send?.[0]?.text, '第一行\n第二行');

  // 合法 owner_send_act(send/drop/pick/ask) 入发件箱，非法返回 400
  const okSend = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'os-send-1', kind: 'owner_send_act', topic_key: 't-owner-send', payload: { draft_id: draftId, action: 'send', digest, text: '改后\n正文' } },
  });
  assert.equal(okSend.status < 300, true, await okSend.clone().text());
  const okPick = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'os-pick-1', kind: 'owner_send_act', topic_key: 't-owner-send', payload: { draft_id: 'b'.repeat(32), action: 'pick', pick: 0 } },
  });
  assert.equal(okPick.status < 300, true, await okPick.clone().text());
  const badDigest = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'os-bad-1', kind: 'owner_send_act', topic_key: 't-owner-send', payload: { draft_id: draftId, action: 'send', digest: 'bad' } },
  });
  assert.equal(badDigest.status, 400);
  const badPick = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'os-bad-2', kind: 'owner_send_act', topic_key: 't-owner-send', payload: { draft_id: draftId, action: 'pick', pick: 9 } },
  });
  assert.equal(badPick.status, 400);

  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  const sentOp = inbox.items.find((i) => i.op_id === 'os-send-1');
  assert.equal(sentOp?.kind, 'owner_send_act');
  assert.equal(sentOp?.payload?.text, '改后\n正文');
  assert.ok(inbox.items.some((i) => i.op_id === 'os-pick-1' && i.payload?.pick === 0));
});

test('没刷新的旧页面：快照和发件带这一版的构建时刻；旧页面发的话拦下（409，写明刷新），新页面、没带的照收', async () => {
  const cookie = approved.session;
  const snap = await api('/api/snapshot', { cookie });
  assert.equal(snap.headers.get('x-covey-web-build'), String(BUILT));
  const say = (id, build) => api('/api/outbox', { method: 'POST', cookie, headers: build ? { 'x-covey-web-build': String(build) } : {}, body: { op_id: id, kind: 'say', topic_key: 't1', payload: { text: '这句' } } });
  const stale = await say('stale-1', BUILT - 60000);
  assert.equal(stale.status, 409);
  assert.match(JSON.stringify(await stale.json()), /网页已经发了新版本，这一页还是旧的/u);
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(!inbox.items.some((i) => i.op_id === 'stale-1'), '旧页面的话不进发件箱');
  for (const [id, build] of [['fresh-1', BUILT], ['newer-1', BUILT + 1], ['nohdr-1', 0]]) {
    const ok = await say(id, build);
    assert.equal(ok.status < 300, true, `${id} ${await ok.clone().text()}`);
    assert.equal(ok.headers.get('x-covey-web-build'), String(BUILT));
  }
  // 页面发的东西不能走 /openapi
  assert.equal((await fetch(`${base}/openapi/sync/inbox`, { headers: { cookie } })).status, 401);
});

test('版本与更新（v39）：Covey 推 upgrade 条目、页面读到理好的形状；发件 upgrade 只收 check、run，不带话题', async () => {
  const cookie = approved.session;
  assert.equal((await (await api('/api/upgrade', { cookie })).text()), ''); // 没推过：空
  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: { items: [{ type: 'settings', key: 'upgrade', rev: 'u1', data: {
      live: 'aaaaaaaa-bbbbbbbb', latest: 'aaaaaaaa-cccccccc', available: true, bridge: true,
      web: { kind: 'selfhost', current: false, manual: false }, count: 2,
      changes: [{ repo: 'covey-internal', sha: 'cccccccc', subject: '升级顺带更新网页', at: 1795600000 }, { repo: 'x', sha: '不是提交号' }],
      checked_at: 1795600000, checking: false, error: '', blocked: '', running: null, last: null } }] },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const got = await (await api('/api/upgrade', { cookie })).json();
  assert.equal(got.rev, 'u1');
  assert.equal(got.data.latest, 'aaaaaaaa-cccccccc');
  assert.equal(got.data.changes.length, 1); // 不认得的提交丢掉
  assert.equal(got.data.count, 2);
  const run = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'up-1', kind: 'upgrade', payload: { action: 'run' } } });
  assert.equal(run.status < 300, true, await run.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'up-1' && i.kind === 'upgrade' && i.payload.action === 'run' && !i.topic_key));
  for (const [id, body] of [['up-2', { kind: 'upgrade', payload: { action: 'rollback' } }], ['up-3', { kind: 'upgrade', topic_key: 't1', payload: { action: 'check' } }],
    ['up-4', { kind: 'upgrade', payload: { action: 'run', ref: 'HEAD' } }]]) {
    assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: id, ...body } })).status, 400, id);
  }
});

test('账号与额度（v42）：Covey 推 quota 条目、页面读到理好的形状；发件 quota_refresh 不带话题、payload 空', async () => {
  const cookie = approved.session;
  assert.equal((await (await api('/api/quota', { cookie })).text()), ''); // 没推过：空
  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: { items: [{ type: 'settings', key: 'quota', rev: 'q1', data: {
      at: 1795600000, read_at: 1795600000, relogin: [{ source: 'agy', name: 'a@example.com' }],
      refresh: { at: 0, busy: false, cooldown: 300 },
      sources: [{ id: 'agy', kind: 'agy', title: 'agy', collected_at: 1795600000, ttl: 600, stale_after: 3600, accounts: [
        { name: '主号', login: 'a@example.com', state: 'ok', pools: [{ key: 'gemini', label: 'Gemini', active: true, state: 'ok', windows: [{ kind: '5h', left: 0.64 }, { kind: '7d', left: 7 }] }] }, { login: 'x@example.com' }] }] } }] },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const got = await (await api('/api/quota', { cookie })).json();
  assert.equal(got.rev, 'q1');
  assert.equal(got.data.sources[0].accounts.length, 1); // 没有名字的号丢掉
  assert.equal(got.data.sources[0].accounts[0].login, 'a@example.com');
  assert.equal(got.data.sources[0].accounts[0].pools[0].windows[1].left, 1); // 超出 0~1 的收回来
  const run = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'qr-1', kind: 'quota_refresh', payload: {} } });
  assert.equal(run.status < 300, true, await run.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'qr-1' && i.kind === 'quota_refresh' && !i.topic_key));
  for (const [id, body] of [['qr-2', { kind: 'quota_refresh', topic_key: 't1', payload: {} }], ['qr-3', { kind: 'quota_refresh', payload: { all: true } }]]) {
    assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: id, ...body } })).status, 400, id);
  }
});

test('编号总账（v98）：Covey 推 topic_ledger 条目，页面只读到七行加起来等于最新号的一份', async () => {
  const cookie = approved.session;
  assert.equal((await (await api('/api/ledger', { cookie })).text()), ''); // 没推过：空
  const rows = { board: 5, archive: 1, lead: 1, empty: 1, outside: 1, unlisted: 0, missing: 1 };
  const push = (rev, data) => open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'settings', key: 'topic_ledger', rev, data }] } });
  const pushed = await push('l1', { latest: 10, rows, outside: { group: 1 }, old_on_board: 2 });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const got = await (await api('/api/ledger', { cookie })).json();
  assert.deepEqual(got, { latest: 10, rows, outside: { group: 1 }, old_on_board: 2 });
  await push('l2', { latest: 11, rows, outside: {}, old_on_board: 0 }); // 加起来对不上：当没有
  assert.equal((await (await api('/api/ledger', { cookie })).text()), '');
});

test('网页签（v94）：Covey 推 browser 条目、页面读到理好的形状；发件 browser_op 要话题、按动作核形状', async () => {
  const cookie = approved.session;
  const topic = 'c0ffee'.repeat(6);
  assert.equal((await (await api('/api/browser', { cookie })).text()), ''); // 没推过：空
  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: { items: [{ type: 'settings', key: 'browser', rev: 'b1', data: {
      on: true, live: { port: 18766, on: true, host: 'dev', ssh: 'ssh -N -L 18766:127.0.0.1:18766 dev', origins: ['http://127.0.0.1'] },
      sessions: [{ topic_key: topic, url: 'https://a.example/', title: '登录', control: 'need_human', drive: 'harness',
        requests: [{ id: 'ab12cd34', kind: 'handoff', reason: '扫码登录' }], warned: false, ticket: 't'.repeat(32),
        ticket_expires_at: 1800000000, viewers: 0, watched: true, frame: { image_id: 'f'.repeat(32), w: 1280, h: 800, at: 1 } },
      { topic_key: 'not-a-topic', control: 'human' }] } }] },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());
  const got = await (await api('/api/browser', { cookie })).json();
  assert.equal(got.rev, 'b1');
  assert.equal(got.data.sessions.length, 1); // 话题编号不对的丢掉
  assert.equal(got.data.sessions[0].control, 'need_human');
  assert.equal(got.data.sessions[0].request.reason, '扫码登录');
  assert.equal(got.data.live.port, 18766);
  const take = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'br-1', kind: 'browser_op', topic_key: topic,
    payload: { action: 'input', takeover: true, events: [{ type: 'text', text: '中文' }] } } });
  assert.equal(take.status < 300, true, await take.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'br-1' && i.kind === 'browser_op' && i.topic_key === topic && i.payload.takeover === true));
  for (const [id, body] of [['br-2', { kind: 'browser_op', payload: { action: 'watch' } }],
    ['br-3', { kind: 'browser_op', topic_key: topic, payload: { action: 'eval' } }],
    ['br-4', { kind: 'browser_op', topic_key: topic, payload: { action: 'input', events: [{ type: 'eval' }] } }],
    ['br-5', { kind: 'browser_op', topic_key: topic, payload: { action: 'answer', request: 'ab12cd34', decision: 'maybe' } }]]) {
    assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: id, ...body } })).status, 400, id);
  }
});

test('更快的取数（v38）：取件 wait 挂着等、快照 since 增量、回执 wait 挂着等；不带参数和以前一样', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const items0 = (await (await open('inbox', { key: SECOND_KEY })).json());
  assert.equal('waited' in items0, false, '不带 wait 的响应没有 waited，旧 Covey 看到的和以前一样');
  assert.equal(items0.contract, CONTRACT_VERSION, '取件的响应也带数据约定版本（T1165）');
  const after = Math.max(0, ...items0.items.map((i) => i.seq));
  // 没有新操作：挂到 wait 秒才回，带 waited: true
  const t0 = Date.now();
  const idle = await (await open(`inbox?after=${after}&wait=1`, { key: SECOND_KEY })).json();
  assert.deepEqual(idle, { items: [], waited: true, max_seq: after, contract: CONTRACT_VERSION, ...PAGE });
  assert.ok(Date.now() - t0 >= 900 && Date.now() - t0 < 2500, `挂了 ${Date.now() - t0} 毫秒`);
  // 挂着的时候页面发了一条：马上回来，不用等满
  const held = open(`inbox?after=${after}&wait=8`, { key: SECOND_KEY }).then((r) => r.json());
  await sleep(300);
  const t1 = Date.now();
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'wait-1', kind: 'say', topic_key: 't1', payload: { text: '挂着等' } } })).status < 300, true);
  const got = await held;
  assert.ok(got.waited && got.items.some((i) => i.op_id === 'wait-1'), JSON.stringify(got));
  assert.ok(Date.now() - t1 < 1500, `发出后 ${Date.now() - t1} 毫秒才取到`);
  // wait 上限 10 秒、不是数就不等
  const far = await (await open(`inbox?after=999999&wait=abc`, { key: SECOND_KEY })).json();
  assert.deepEqual({ ...far, max_seq: undefined }, { items: [], waited: true, max_seq: undefined, contract: CONTRACT_VERSION, ...PAGE });

  // 快照：每次都带 cursor；since 是现在（什么都没变）时 topics 为空、keys 是全部话题
  const full = await (await api('/api/snapshot', { cookie })).json();
  assert.ok(typeof full.cursor === 'string' && !full.partial && !full.keys);
  const quiet = await (await api(`/api/snapshot?since=${encodeURIComponent(new Date(Date.now() + 1000).toISOString())}`, { cookie })).json();
  assert.equal(quiet.partial, true);
  assert.deepEqual(quiet.topics, []);
  assert.ok(quiet.keys.includes('t1') && quiet.keys.length === full.topics.length);
  assert.ok(quiet.projects.some((p) => p.key === 'p1') && quiet.projects.find((p) => p.key === 'p1').counts.topics >= 1, '专项的话题数照所有话题算');
  // 话题变了：只有它回来；轮次变了也算它变了
  const mark = new Date().toISOString();
  await sleep(50);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'topic', key: 't1', rev: 'v38-a', data: { title: '话题一（改过）', state: '在做', number: 1, project_key: 'p1', updated_at: Date.now() / 1000 } }] } });
  const changed = await (await api(`/api/snapshot?since=${encodeURIComponent(mark)}`, { cookie })).json();
  assert.deepEqual(changed.topics.map((t) => t.key), ['t1']);
  assert.equal(changed.topics[0].title, '话题一（改过）');
  const mark2 = new Date().toISOString();
  await sleep(50);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'turn', key: 't1:2', rev: 'v38-b', data: { topic_key: 't1', seq: 2, role: 'agent', status: 'done', body: '第二轮的回答' } }] } });
  const viaTurn = await (await api(`/api/snapshot?since=${encodeURIComponent(mark2)}`, { cookie })).json();
  assert.deepEqual(viaTurn.topics.map((t) => t.key), ['t1']);
  assert.equal(viaTurn.topics[0].latest, '第二轮的回答');
  // 不合法的 since 当没带：整份
  const bad = await (await api('/api/snapshot?since=不是时间', { cookie })).json();
  assert.ok(!bad.partial && bad.topics.some((t) => t.key === 't1'));

  // 话题的轮次（2026-11-28 T932）：你那一行先推来没图（图还没传上），它后面那一轮在跑；页面只按 after 增量取，那一行再也不换。
  // 带上次的 cursor 做 since：这之后改过的行一起回来；不带 since 和以前一样，只回 after 之后的和在跑的
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'turn', key: 't1:3', rev: 'img-a', data: { topic_key: 't1', seq: 3, role: 'owner', status: 'done', body: '看这张图\n附件：图片 1 张' } },
    { type: 'turn', key: 't1:4', rev: 'img-a', data: { topic_key: 't1', seq: 4, role: 'agent', status: 'running', body: '' } },
  ] } });
  const first = await (await api('/api/topics/t1/turns', { cookie })).json();
  assert.ok(typeof first.cursor === 'string', '每次都带 cursor');
  const later = new Date(Date.now() + 1000).toISOString();
  const plain = await (await api(`/api/topics/t1/turns?after=3&since=${encodeURIComponent(later)}`, { cookie })).json();
  assert.deepEqual(plain.turns.map((t) => t.key), ['t1:4'], '之后没改过：只有在跑的');
  const mark3 = new Date().toISOString();
  await sleep(50);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'turn', key: 't1:3', rev: 'img-b', data: { topic_key: 't1', seq: 3, role: 'owner', status: 'done', body: '看这张图\n附件：图片 1 张', images: [{ id: 'abc', kind: 'sent', w: 10, h: 10 }] } },
  ] } });
  const fresh = await (await api(`/api/topics/t1/turns?after=3&since=${encodeURIComponent(mark3)}`, { cookie })).json();
  assert.deepEqual(fresh.turns.map((t) => t.key), ['t1:3', 't1:4']);
  assert.equal(fresh.turns[0].images?.[0]?.id, 'abc', '换成带图的那一版');
  const old = await (await api('/api/topics/t1/turns?after=3', { cookie })).json();
  assert.deepEqual(old.turns.map((t) => t.key), ['t1:4'], '不带 since：和以前一样');
  const badSince = await (await api('/api/topics/t1/turns?after=3&since=不是时间', { cookie })).json();
  assert.deepEqual(badSince.turns.map((t) => t.key), ['t1:4'], '不合法的 since 当没带');

  // 回执：还没回执时挂着等，Covey 回执后马上回；等满了没回执返回 new；没有这条发件仍是 404
  const none = Date.now();
  assert.equal((await api('/api/outbox/不存在?wait=5', { cookie })).status, 404);
  assert.ok(Date.now() - none < 1500);
  const w0 = Date.now();
  const still = await (await api('/api/outbox/wait-1?wait=1', { cookie })).json();
  assert.equal(still.state, 'new');
  assert.ok(Date.now() - w0 >= 900 && Date.now() - w0 < 2500, `挂了 ${Date.now() - w0} 毫秒`);
  const waiting = api('/api/outbox/wait-1?wait=8', { cookie }).then((r) => r.json());
  await sleep(300);
  const a0 = Date.now();
  await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'wait-1', state: 'done', message: '已作为补充交给在做的任务 #7' }] } });
  const rec = await waiting;
  assert.equal(rec.state, 'done');
  assert.equal(rec.message, '已作为补充交给在做的任务 #7');
  assert.ok(Date.now() - a0 < 1500, `回执后 ${Date.now() - a0} 毫秒才取到`);
  // 不带 wait：马上回，不挂
  const quick = Date.now();
  assert.equal((await (await api('/api/outbox/wait-1', { cookie })).json()).state, 'done');
  assert.ok(Date.now() - quick < 1000);
});

test('灵敏度（T1082）：K1 快照的专项增量、瘦身和版本短路，synced_at 空批节流；Server-Timing；旧页面不带参数和以前一样', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const now = Date.now() / 1000;
  const pushed = await (await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p2', rev: 'k1-a', data: { title: '专项二', status: '在做', updated_at: now, memory: [{ id: 'm1', text: '记一条' }], library: [{ name: 'a.md' }], memory_version: 'abcd1234' } },
  ] } })).json();
  assert.equal(pushed.upserted, 1);
  const res = await api('/api/snapshot?rev=', { cookie, headers: { 'x-covey-intent': 'user' } });
  assert.equal(res.status, 200);
  assert.match(res.headers.get('server-timing') ?? '', /gate;dur=[\d.]+, db;dur=[\d.]+;desc="\d+q", app;dur=[\d.]+/u);
  const full = await res.json();
  assert.match(full.data_rev, /^[0-9a-z.]+-[0-9a-z]+$/u, '计数-最近改动的时刻');
  assert.deepEqual(full.projects.find((p) => p.key === 'p2').memory, [{ id: 'm1', text: '记一条' }]);
  // 旧页面：不带 rev、pinc、compact，响应里没有新键
  const old = await (await api('/api/snapshot', { cookie })).json();
  for (const k of ['data_rev', 'projects_partial', 'project_keys', 'project_counts', 'compact', 'unchanged']) assert.equal(k in old, false, k);
  // 没变：只回三个字段
  const same = await (await api(`/api/snapshot?rev=${full.data_rev}`, { cookie })).json();
  assert.deepEqual(Object.keys(same).sort(), ['data_rev', 'synced_at', 'unchanged']);
  assert.equal(same.unchanged, true);
  assert.equal(same.synced_at, full.synced_at);
  // 空批（rev 没变）、快照以外的条目（用量）：版本不变；空批 30 秒内也不刷新 synced_at
  assert.equal((await (await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p2', rev: 'k1-a', data: { title: '专项二', status: '在做', updated_at: now } },
  ] } })).json()).upserted, 0);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'settings', key: 'usage', rev: 'u-1', data: { tasks: 1 } }] } });
  const still = await (await api(`/api/snapshot?rev=${full.data_rev}`, { cookie })).json();
  assert.equal(still.unchanged, true, '没碰快照的写入不换版本');
  await sleep(20);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'project', key: 'p2', rev: 'k1-a', data: { title: '专项二' } }] } });
  assert.equal((await (await api(`/api/snapshot?rev=${full.data_rev}`, { cookie })).json()).synced_at, still.synced_at, '空批 30 秒内不刷新 synced_at');
  // 专项改了：版本变；pinc 只回改过的专项，外加所有专项的 key 和计数
  const mark = new Date().toISOString();
  await sleep(50);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p2', rev: 'k1-b', data: { title: '专项二（改）', status: '在做', updated_at: now + 1, memory: [{ id: 'm1', text: '记一条' }], library: [] } },
  ] } });
  const moved = await (await api(`/api/snapshot?rev=${full.data_rev}`, { cookie })).json();
  assert.equal(moved.unchanged, undefined);
  assert.notEqual(moved.data_rev, full.data_rev);
  assert.ok(Array.isArray(moved.projects) && Array.isArray(moved.topics));
  const inc = await (await api(`/api/snapshot?since=${encodeURIComponent(mark)}&pinc=1`, { cookie })).json();
  assert.equal(inc.partial, true);
  assert.equal(inc.projects_partial, true);
  assert.deepEqual(inc.projects.map((p) => p.key), ['p2']);
  assert.equal(inc.projects[0].title, '专项二（改）');
  assert.ok(inc.project_keys.includes('p1') && inc.project_keys.includes('p2'));
  assert.ok(inc.project_counts.p1.topics >= 1, JSON.stringify(inc.project_counts));
  assert.deepEqual(Object.keys(inc.project_counts.p2).sort(), ['running', 'topics', 'waiting']);
  // 不带 pinc 的增量（旧页面）：专项照旧整份
  const incOld = await (await api(`/api/snapshot?since=${encodeURIComponent(mark)}`, { cookie })).json();
  assert.ok(incOld.projects.some((p) => p.key === 'p1') && !('projects_partial' in incOld));
  // compact：memory、library 不下发，其余照旧（memory_version 还在）
  const compact = await (await api('/api/snapshot?compact=1', { cookie })).json();
  assert.equal(compact.compact, true);
  const cp2 = compact.projects.find((p) => p.key === 'p2');
  assert.deepEqual([cp2.memory, cp2.library, cp2.title], [[], [], '专项二（改）']);
  assert.ok(compact.projects.find((p) => p.key === 'p1'), '别的专项照旧在');
  assert.equal((await (await api('/api/projects/p2', { cookie })).json()).memory.length, 1, '专项页照旧取得到记忆');
});

test('灵敏度（T1082）：K2 轮次分页、K3 大厅按时间线分页和 ETag/304；relayed_at 不是数的行不进大厅也不报错', async () => {
  const cookie = approved.session;
  const t0 = 1764547200;
  const turns = [1, 2, 3, 4, 5].map((n) => ({ type: 'turn', key: `t9:${n}`, rev: 'r', data: { topic_key: 't9', seq: n, role: n % 2 ? 'owner' : 'agent', status: 'done', body: `第 ${n} 轮`, started_at: t0 + n * 10, ended_at: t0 + n * 10 + 5 } }));
  const butler = [1, 2, 3, 4].map((n) => ({ type: 'turn', key: `bk:${n}`, rev: 'r', data: { topic_key: 'bk', seq: n, role: n % 2 ? 'owner' : 'agent', status: 'done', body: `管家 ${n}`, started_at: t0 + 100 + n * 10, ended_at: t0 + 100 + n * 10 + 5 } }));
  const up = await (await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 't9', rev: 'r', data: { title: '分页话题', state: '空闲', number: 9, updated_at: t0 } },
    { type: 'topic', key: 'bk', rev: 'r', data: { title: '管家', state: '空闲', kind: 'butler', updated_at: t0 + 500 } },
    ...turns, ...butler,
    { type: 'turn', key: 't9:6', rev: 'r', data: { topic_key: 't9', seq: 6, role: 'agent', status: 'done', body: '结论发到私聊', ended_at: t0 + 60, relayed_at: t0 + 300 } },
    { type: 'turn', key: 't9:7', rev: 'r', data: { topic_key: 't9', seq: 7, role: 'agent', status: 'done', body: '坏的 relayed_at', relayed_at: '不是数' } },
  ] } })).json();
  assert.equal(up.upserted, 13, JSON.stringify(up));

  // K2：最近两轮、往前翻、翻到头；不带参数是 200 轮；带 after 没有 has_more
  const last = await (await api('/api/topics/t9/turns?limit=2', { cookie })).json();
  assert.deepEqual(last.turns.map((t) => t.seq), [6, 7]);
  assert.equal(last.has_more, true);
  assert.ok(typeof last.cursor === 'string');
  const page = await (await api('/api/topics/t9/turns?limit=2&before=6', { cookie })).json();
  assert.deepEqual(page.turns.map((t) => t.seq), [4, 5]);
  assert.equal(page.has_more, true);
  assert.equal('cursor' in page, false, '往前翻不推进游标');
  assert.equal(page.topic.key, 't9');
  const head = await (await api('/api/topics/t9/turns?limit=5&before=3', { cookie })).json();
  assert.deepEqual([head.turns.map((t) => t.seq), head.has_more], [[1, 2], false]);
  const all = await (await api('/api/topics/t9/turns', { cookie })).json();
  assert.deepEqual([all.turns.length, all.has_more], [7, false]);
  const incr = await (await api('/api/topics/t9/turns?after=5&limit=1', { cookie })).json();
  assert.deepEqual([incr.turns.map((t) => t.seq), 'has_more' in incr], [[6, 7], false]);
  assert.equal((await api('/api/topics/t9/turns?limit=0', { cookie })).status, 200, 'limit 不合法当没带');

  // K3：时间线上最新的 3 条（管家 4、3 和发到私聊的结论），再往前翻
  const r1 = await api('/api/room?limit=3', { cookie });
  assert.equal(r1.status, 200);
  const room1 = await r1.json();
  assert.deepEqual(room1.turns.map((t) => t.key), ['t9:6', 'bk:4', 'bk:3']);
  assert.equal(room1.has_more, true);
  assert.ok(typeof room1.cursor === 'string');
  assert.ok(!room1.turns.some((t) => t.key === 't9:7'));
  const room2 = await (await api(`/api/room?limit=3&before=${t0 + 130}`, { cookie })).json();
  assert.deepEqual([room2.turns.map((t) => t.key), room2.has_more, room2.cursor], [['bk:2', 'bk:1'], false, null]);
  // 不带 limit、before：和以前一样，没有 has_more；relayed_at 不是数的那行不在
  const roomOld = await (await api('/api/room', { cookie })).json();
  assert.equal('has_more' in roomOld, false);
  assert.ok(roomOld.turns.some((t) => t.key === 't9:6') && !roomOld.turns.some((t) => t.key === 't9:7'));
  // 协作的协助方那一行和第 4 轮共用 seq：同一个 seq 的几行一起进出，翻页不漏
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'turn', key: 't9:collab-x', rev: 'r', data: { topic_key: 't9', seq: 4, role: 'event', status: 'done', body: '已协助 汇总方（看这次协作）', collab: { key: 'c1', role: 'helper' } } },
  ] } });
  const grp = await (await api('/api/topics/t9/turns?limit=2&before=5', { cookie })).json();
  assert.deepEqual([grp.turns.map((t) => t.key), grp.has_more], [['t9:3', 't9:4', 't9:collab-x'], true]);
  const cut = await (await api('/api/topics/t9/turns?limit=1&before=5', { cookie })).json();
  assert.deepEqual(cut.turns.map((t) => t.key), ['t9:4', 't9:collab-x']);
  // before 越界当没带（不是 500）
  const huge = await api('/api/topics/t9/turns?before=10000000000', { cookie });
  assert.equal(huge.status, 200);
  assert.equal((await huge.json()).turns.length, 8);
  assert.equal((await api('/api/room?before=1e15', { cookie })).status, 200);
  // 大厅：同一时刻的两条（relayed_at 按秒，并列常见）要么都在这一页、要么都不在；整页都并列时整组给
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'turn', key: 't9:8', rev: 'r', data: { topic_key: 't9', seq: 8, role: 'agent', status: 'done', body: '同一秒发到私聊的另一条', ended_at: t0 + 70, relayed_at: t0 + 300 } },
  ] } });
  const tie = await (await api('/api/room?limit=1', { cookie })).json();
  assert.deepEqual([tie.turns.map((t) => t.key).sort(), tie.has_more], [['t9:6', 't9:8'], true]);
  const tie2 = await (await api('/api/room?limit=2', { cookie })).json();
  assert.deepEqual(tie2.turns.map((t) => t.key).sort(), ['t9:6', 't9:8']);
  const tie3 = await (await api('/api/room?limit=3', { cookie })).json();
  assert.deepEqual(tie3.turns.map((t) => t.key), ['t9:8', 't9:6', 'bk:4']);
  const next = await (await api(`/api/room?limit=3&before=${t0 + 300}`, { cookie })).json();
  assert.deepEqual(next.turns.map((t) => t.key), ['bk:4', 'bk:3', 'bk:2']);
  // ETag：没变回 304
  const tagged = await api('/api/room', { cookie });
  const tag = tagged.headers.get('etag');
  assert.match(tag ?? '', /^W\//u);
  await tagged.arrayBuffer();
  const notModified = await api('/api/room', { cookie, headers: { 'if-none-match': tag } });
  assert.equal(notModified.status, 304);
  assert.match(notModified.headers.get('server-timing') ?? '', /app;dur=/u);
  // 统计、专项报告也走自己写出；统计只回最近交付（T1165 去掉了页面不画的那些数）
  const stats = await api('/api/stats', { cookie });
  assert.equal(stats.status, 200);
  const st = await stats.json();
  assert.deepEqual(Object.keys(st), ['deliveries']);
  assert.ok(Array.isArray(st.deliveries.items));
  const report = await api('/api/projects/p1/report', { cookie });
  assert.equal(report.status, 200);
  assert.ok(report.headers.get('etag'));
  assert.equal((await report.json()).project_key, 'p1');
  // 用量明细没推过：和以前一样 200、空正文
  const detail = await api('/api/usage/detail', { cookie });
  assert.equal(detail.status, 200);
  assert.equal(await detail.text(), '');
});

test('同步止血：取件带 max_seq（after 比它大也照回）；轮次增量带话题的 last_seq，服务端删掉的旧“在跑”行不再出现；旧话题没推过 last_seq 不带；整批里一条不合法整批 400', async () => {
  const cookie = approved.session;
  const first = await (await open('inbox?after=0&limit=1', { key: SECOND_KEY })).json();
  assert.equal(Number.isInteger(first.max_seq), true, JSON.stringify(first));
  const far = await (await open(`inbox?after=${first.max_seq + 1000}&limit=10`, { key: SECOND_KEY })).json();
  assert.deepEqual([far.items.length, far.max_seq], [0, first.max_seq], '库重建、恢复旧备份后 Covey 的 after 比 max_seq 大：靠它发现');

  const t0 = 1764547200;
  const row = (n, extra = {}) => ({ type: 'turn', key: `tg:${n}`, rev: `r${n}`, data: { topic_key: 'tg', seq: n, role: n % 2 ? 'owner' : 'agent', status: 'done', body: `第 ${n} 轮`, started_at: t0 + n, ...extra } });
  const head = (lastSeq, rev) => ({ type: 'topic', key: 'tg', rev, data: { title: '剪行话题', state: '在做', number: 31, updated_at: t0, last_seq: lastSeq } });
  let up = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [head(4, 'a'), row(1), row(2), row(3), row(4, { status: 'running', body: '' })] } });
  assert.equal(up.status < 300, true);
  const all = await (await api('/api/topics/tg/turns', { cookie })).json();
  assert.deepEqual([all.turns.map((t) => t.seq), all.last_seq], [[1, 2, 3, 4], 4]);
  // 回答进来落在更前的编号上：话题的 last_seq 变 3，服务端删掉 4；页面增量（after=3）拿不到删除，靠 last_seq 剪
  up = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [head(3, 'b'), row(3, { body: '答完' })] } });
  assert.equal(up.status < 300, true);
  const inc = await (await api(`/api/topics/tg/turns?after=3&since=${encodeURIComponent(all.cursor)}`, { cookie })).json();
  assert.equal(inc.last_seq, 3);
  assert.equal(inc.turns.some((t) => t.seq === 4), false, '服务端那一行已经删了');
  const old = await (await api('/api/topics/t1/turns', { cookie })).json();
  assert.equal('last_seq' in old, false, '没推过 last_seq 的话题不带');

  const bad = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [row(5), { type: 'nope', key: 'x', rev: 'r', data: {} }] } });
  assert.equal(bad.status, 400, '整批拒（Covey 对半拆开重发，单条坏的跳过）');
});

test('数据约定 v70（steps_fetch）：按需拉取 664 步经回执 data 返回，常规列表剥离 _data 且不占话题 outbox 槽位', async () => {
  const cookie = approved.session;
  // 形状校验：缺 job_id、非数字、多余字段、带 project_key 一律 400
  for (const bad of [
    { op_id: 'sf-bad-1', kind: 'steps_fetch', topic_key: 't9', payload: {} },
    { op_id: 'sf-bad-2', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: 'abc' } },
    { op_id: 'sf-bad-3', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '42', extra: 1 } },
    { op_id: 'sf-bad-4', kind: 'steps_fetch', topic_key: 't9', project_key: 'p1', payload: { job_id: '42' } },
  ]) {
    const res = await api('/api/outbox', { method: 'POST', cookie, body: bad });
    assert.equal(res.status, 400, JSON.stringify(bad));
  }

  // 正常发件 → Bridge 取件 → 回执带 664 步与 48 条进展说明
  const opId = 'sf-ok-664';
  const post = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: opId, kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1325' } } });
  assert.equal(post.status, 201);
  const posted = await post.json();
  assert.equal(posted.op_id, opId);

  const inbox = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  const row = inbox.items.find((x) => x.op_id === opId);
  assert.ok(row, 'inbox 取到 steps_fetch 发件');
  assert.equal(row.kind, 'steps_fetch');
  assert.equal(row.payload.job_id, '1325');

  const t0 = 1764547200;
  const fullSteps = Array.from({ length: 664 }, (_, i) => ({
    id: `s${i + 1}`,
    kind: i % 3 === 0 ? 'command' : 'read',
    label: `执行命令：第 ${i + 1} 步 &amp; 核对`,
    detail: `echo step-${i + 1}`,
    started_at: t0 + i * 2,
    ended_at: t0 + i * 2 + (i % 50 === 0 ? 7.5 : 0.8),
    status: 'done',
  }));
  const fullNotes = Array.from({ length: 48 }, (_, i) => ({
    id: `pn-${i + 1}`,
    at: t0 + i * 25,
    text: `第 ${i + 1} 段进展说明`,
  }));
  const ack = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{
        seq: row.seq,
        op_id: opId,
        state: 'done',
        message: '已加载全部 664 步',
        data: { steps: fullSteps, total_steps: 664, progress_notes: fullNotes, complete: true },
      }],
    },
  });
  assert.equal(ack.status, 201);
  assert.equal((await ack.json()).updated, 1);

  // GET /api/outbox/:opId 拿到完整 664 步与 48 条进展，并还原 label 的 HTML 实体
  const stRes = await api(`/api/outbox/${opId}`, { cookie });
  assert.equal(stRes.status, 200);
  const st = await stRes.json();
  assert.equal(st.state, 'done');
  assert.ok(st.data, '回执携带 data');
  assert.equal(st.data.total_steps, 664);
  assert.equal(st.data.complete, true);
  assert.equal(st.data.steps.length, 664);
  assert.equal(st.data.steps[0].id, 's1');
  assert.equal(st.data.steps[0].label, '执行命令：第 1 步 & 核对');
  assert.equal(st.data.steps[663].id, 's664');
  assert.equal(st.data.progress_notes.length, 48);

  // 常规话题轮次接口绝不返回 steps_fetch 行与 _data 大负载
  const turnsRes = await (await api('/api/topics/t9/turns', { cookie })).json();
  assert.equal(turnsRes.outbox.some((o) => o.op_id === opId || o.kind === 'steps_fetch'), false);
  assert.doesNotMatch(JSON.stringify(turnsRes.outbox), /_data|step-664/u);

  // GET /api/outbox/:opId 经 respond() 流式响应，带 server-timing 头
  assert.ok(stRes.headers.get('server-timing'), 'GET /api/outbox/:opId 应返回 server-timing');

  // 15 秒内同 (topic_key, job_id) 重复发 steps_fetch 直接复用已完成回执，不重入 inbox
  const reusePost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-reuse-attempt', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1325' } } });
  assert.equal(reusePost.status, 201);
  const reused = await reusePost.json();
  assert.equal(reused.op_id, opId, '15 秒内直接复用已有 done op_id');
  assert.equal(reused.state, 'done');
  assert.equal(reused.data?.steps?.length, 664, '复用已回执的旧单时 POST 直接带回结果数据，页面不用再问一次');
  const inboxAfterReuse = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  assert.equal(inboxAfterReuse.items.some((x) => x.op_id === 'sf-reuse-attempt'), false);
  const reusedStatus = await (await api(`/api/outbox/${reused.op_id}`, { cookie })).json();
  assert.equal(reusedStatus.data.steps.length, 664);

  // 20 秒内在飞（new）同 (topic_key, job_id) 并发发件直接去重返回同一 op_id
  const inflight1 = await (await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-dedup-1', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1326' } } })).json();
  const inflight2 = await (await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-dedup-2', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1326' } } })).json();
  assert.equal(inflight1.op_id, 'sf-dedup-1');
  assert.equal(inflight2.op_id, 'sf-dedup-1', '在飞 steps_fetch 应直接去重');
  const inboxDedup = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  assert.equal(inboxDedup.items.filter((x) => x.kind === 'steps_fetch' && x.payload?.job_id === '1326').length, 1);

  // topic_key / project_key 超 128 UTF-8 字节返回 400（不落数据库报 500）
  for (const longBad of [
    { op_id: 'sf-long-tk', kind: 'steps_fetch', topic_key: 'a'.repeat(129), payload: { job_id: '42' } },
    { op_id: 'sf-long-utf8', kind: 'steps_fetch', topic_key: '话'.repeat(43), payload: { job_id: '42' } },
    { op_id: 'say-long-pk', kind: 'say', topic_key: 't1', project_key: 'p'.repeat(129), payload: { text: 'hi' } },
  ]) {
    const r = await api('/api/outbox', { method: 'POST', cookie, body: longBad });
    assert.equal(r.status, 400, JSON.stringify(longBad));
  }

  // 大体积步骤回执超过 2 MiB 时服务端自动做尾窗口截断并附清晰提示（不整包拒收丢步），而非步骤超大对象和非对象仍置为 failed
  const hugeRow = inboxDedup.items.find((x) => x.op_id === 'sf-dedup-1');
  const bigPad = 'z'.repeat(2200);
  const hugeSteps = Array.from({ length: 1050 }, (_, i) => ({
    id: `b${i}`, kind: 'command', label: `大步骤 ${i}`, detail: bigPad, started_at: t0 + i, ended_at: t0 + i + 1, status: 'done',
  }));
  const hugeAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{
        seq: hugeRow.seq,
        op_id: 'sf-dedup-1',
        state: 'done',
        message: '已加载',
        data: { steps: hugeSteps, total_steps: 1050, complete: true },
      }],
    },
  });
  assert.equal(hugeAck.status, 201);
  const hugeSt = await (await api('/api/outbox/sf-dedup-1', { cookie })).json();
  assert.equal(hugeSt.state, 'done');
  assert.ok(hugeSt.data, '大体积步骤回执应保留最近窗口而非丢弃');
  assert.equal(hugeSt.data.complete, false);
  assert.equal(hugeSt.data.total_steps, 1050);
  assert.ok(hugeSt.data.steps.length > 0 && hugeSt.data.steps.length <= 1050);
  assert.equal(hugeSt.data.steps[hugeSt.data.steps.length - 1].id, 'b1049');
  assert.equal(hugeSt.data.window?.reason, 'max_bytes');
  assert.equal(hugeSt.data.window?.end, 1050);
  assert.equal(hugeSt.data.window?.kept, hugeSt.data.steps.length);
  assert.match(hugeSt.data.notice || hugeSt.message || '', /上限|最近|省略/u);
  assert.ok(Buffer.byteLength(JSON.stringify(hugeSt.data), 'utf8') <= 2 * 1024 * 1024);

  // 单步 detail 合法（<= 600 字）但总计 2800 步中文明细仍超 2 MiB 时，必须按尾窗口裁剪旧步数且严格 <= 2 MiB
  const fatStepsPost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-huge-tail', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1330' } } });
  assert.equal(fatStepsPost.status, 201);
  const fatStepsInbox = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  const fatStepsRow = fatStepsInbox.items.find((x) => x.op_id === 'sf-huge-tail');
  const zhPad = '步'.repeat(500);
  const fatSteps = Array.from({ length: 2800 }, (_, i) => ({
    id: `f${i + 1}`, kind: 'command', label: `长步骤 ${i + 1}`, detail: zhPad, started_at: t0 + i, ended_at: t0 + i + 1, status: 'done',
  }));
  const fatAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{
        seq: fatStepsRow.seq,
        op_id: 'sf-huge-tail',
        state: 'done',
        message: '已加载',
        data: { steps: fatSteps, total_steps: 2800, complete: true },
      }],
    },
  });
  assert.equal(fatAck.status, 201);
  const fatSt = await (await api('/api/outbox/sf-huge-tail', { cookie })).json();
  assert.equal(fatSt.state, 'done');
  assert.equal(fatSt.data.complete, false);
  assert.equal(fatSt.data.total_steps, 2800);
  assert.ok(fatSt.data.steps.length > 0 && fatSt.data.steps.length < 2800, '应裁剪掉头部旧步骤');
  assert.equal(fatSt.data.steps[fatSt.data.steps.length - 1].id, 'f2800');
  assert.equal(fatSt.data.window?.reason, 'max_bytes');
  assert.equal(fatSt.data.window?.omitted, 2800 - fatSt.data.steps.length);
  assert.ok(Buffer.byteLength(JSON.stringify(fatSt.data), 'utf8') <= 2 * 1024 * 1024);

  // 非步骤的超大未知对象（> 2 MiB）仍拒收为 failed
  const hugeUnknownPost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-huge-raw', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1328' } } });
  assert.equal(hugeUnknownPost.status, 201);
  const hugeUnknownInbox = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  const hugeUnknownRow = hugeUnknownInbox.items.find((x) => x.op_id === 'sf-huge-raw');
  const hugeUnknownAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ seq: hugeUnknownRow.seq, op_id: 'sf-huge-raw', state: 'done', message: 'ok', data: { blob: 'x'.repeat(2_200_000) } }] },
  });
  assert.equal(hugeUnknownAck.status, 201);
  const hugeUnknownSt = await (await api('/api/outbox/sf-huge-raw', { cookie })).json();
  assert.equal(hugeUnknownSt.state, 'failed');
  assert.match(hugeUnknownSt.message, /上限/u);
  assert.equal(hugeUnknownSt.data, undefined);

  // 超过 3000 步的步骤回执（即使上游误标 complete: true）应自动窗口截断到最近 3000 步并附窗口与提示
  const over3kPost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-over-3000', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1329' } } });
  assert.equal(over3kPost.status, 201);
  const over3kInbox = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  const over3kRow = over3kInbox.items.find((x) => x.op_id === 'sf-over-3000');
  const steps3200 = Array.from({ length: 3200 }, (_, i) => ({
    id: `m${i + 1}`, kind: 'read', label: `读文件 ${i + 1}`, started_at: t0 + i, ended_at: t0 + i + 1, status: 'done',
  }));
  const over3kAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{
        seq: over3kRow.seq,
        op_id: 'sf-over-3000',
        state: 'done',
        message: '已加载',
        data: { steps: steps3200, total_steps: 3200, complete: true },
      }],
    },
  });
  assert.equal(over3kAck.status, 201);
  const over3kSt = await (await api('/api/outbox/sf-over-3000', { cookie })).json();
  assert.equal(over3kSt.state, 'done');
  assert.equal(over3kSt.data.steps.length, 3000);
  assert.equal(over3kSt.data.total_steps, 3200);
  assert.equal(over3kSt.data.complete, false);
  assert.equal(over3kSt.data.steps[0].id, 'm201');
  assert.equal(over3kSt.data.steps[2999].id, 'm3200');
  assert.deepEqual(over3kSt.data.window, { start: 201, end: 3200, kept: 3000, omitted: 200, reason: 'max_steps' });
  assert.match(over3kSt.data.notice || '', /3000|3,000|201|3200/u);

  // 非对象 data（如数组）也必须置为 failed
  const nonObjPost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sf-nonobj-1', kind: 'steps_fetch', topic_key: 't9', payload: { job_id: '1327' } } });
  assert.equal(nonObjPost.status, 201);
  const nonObjInbox = await (await open('inbox?after=0&limit=50', { key: SECOND_KEY })).json();
  const nonObjRow = nonObjInbox.items.find((x) => x.op_id === 'sf-nonobj-1');
  const nonObjAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ seq: nonObjRow.seq, op_id: 'sf-nonobj-1', state: 'done', message: 'ok', data: [1, 2, 3] }] },
  });
  assert.equal(nonObjAck.status, 201);
  const nonObjSt = await (await api('/api/outbox/sf-nonobj-1', { cookie })).json();
  assert.equal(nonObjSt.state, 'failed');
  assert.equal(nonObjSt.data, undefined);
});

test('数据约定 v88（artifact_fetch）：按需打开产物经回执 data 返回，15 秒内同键复用，常规列表不带也不留 _data', async () => {
  const cookie = approved.session;
  const key = 'ab'.repeat(12);
  const bad = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'af-bad', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key, path: '/etc/passwd' } } });
  assert.equal(bad.status, 400, '不认识的字段拒收');

  const post = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'af-ok', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: 7, key } } });
  assert.equal(post.status, 201);
  const inbox = await (await open('inbox?after=0&limit=100', { key: SECOND_KEY })).json();
  const row = inbox.items.find((x) => x.op_id === 'af-ok');
  assert.ok(row, 'inbox 取到 artifact_fetch 发件');
  assert.deepEqual(row.payload, { job_id: '7', key, mode: 'preview' });

  // 在途的同一请求直接复用（还没结果，不带 data）；换一种打开方式是另一条
  const dup = await (await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'af-dup', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key } } })).json();
  assert.deepEqual(dup, { seq: dup.seq, op_id: 'af-ok', state: 'new' });
  assert.equal((await (await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'af-tail', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key, mode: 'tail' } } })).json()).op_id, 'af-tail');

  const data = { key, name: 'run.log', ext: '.log', size: 600000, kind: 'text', text: '末尾一行\n', encoding: 'utf-8', truncated: true, slice: 'tail', shown_bytes: 13 };
  const ack = await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ seq: row.seq, op_id: 'af-ok', state: 'done', message: '文件有 585 KB，只取了末尾 512 KB', data: { ...data, path: '/abs/run.log' } }] } });
  assert.equal(ack.status, 201);
  const st = await (await api('/api/outbox/af-ok', { cookie })).json();
  assert.equal(st.state, 'done');
  assert.deepEqual(st.data, data, '只留认得的字段');

  // 已回执带结果的 15 秒内复用，不再进 inbox
  // 线上实测过：刷新页面后 15 秒内再开同一份产物，POST 只回 done 不带正文，页面报「回执缺少产物内容」
  const reusePost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'af-reuse', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key } } });
  assert.equal(reusePost.status, 201);
  const reused = await reusePost.json();
  assert.equal(reused.op_id, 'af-ok');
  assert.equal(reused.state, 'done');
  assert.equal(reused.message, '文件有 585 KB，只取了末尾 512 KB');
  assert.deepEqual(reused.data, data, '复用已回执的旧单时 POST 直接带回产物内容');
  const after = await (await open('inbox?after=0&limit=100', { key: SECOND_KEY })).json();
  assert.equal(after.items.some((x) => x.op_id === 'af-reuse' || x.op_id === 'af-dup'), false);

  // 常规话题轮次接口不带 artifact_fetch 行和 _data
  const turnsRes = await (await api('/api/topics/t9/turns', { cookie })).json();
  assert.equal(turnsRes.outbox.some((o) => o.kind === 'artifact_fetch'), false);
  assert.doesNotMatch(JSON.stringify(turnsRes.outbox), /末尾一行/u);
});

test('数据约定 v88（artifact_fetch）：产物文本按 UTF-8 字节超过上限或形状不对时回执改成 failed 并说明，不给没内容的 done', async () => {
  const cookie = approved.session;
  const key = 'cd'.repeat(12);
  const inbox = async (opId) => (await (await open('inbox?after=0&limit=200', { key: SECOND_KEY })).json()).items.find((x) => x.op_id === opId);
  for (const [opId, mode] of [['af-big', 'preview'], ['af-odd', 'head']]) {
    const post = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: opId, kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '8', key, mode } } });
    assert.equal(post.status, 201);
  }
  const big = await inbox('af-big');
  const odd = await inbox('af-odd');
  // 30 万个 U+FFFD：Covey 那头只读了 300 KB 原始字节，发出来的 UTF-8 是 900 KB
  const text = '\ufffd'.repeat(300 * 1024);
  const base = { key, name: 'mixed.txt', ext: '.txt', size: 400000, encoding: 'utf-8', truncated: false, slice: 'full', shown_bytes: 307200 };
  const ack = await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [
    { seq: big.seq, op_id: 'af-big', state: 'done', message: '已取回', data: { ...base, kind: 'text', text } },
    { seq: odd.seq, op_id: 'af-odd', state: 'done', message: '已取回', data: { ...base, kind: 'picture' } },
  ] } });
  assert.equal(ack.status, 201);
  const bigSt = await (await api('/api/outbox/af-big', { cookie })).json();
  assert.equal(bigSt.state, 'failed');
  assert.equal(bigSt.data, undefined);
  assert.match(bigSt.message, /512 KB/u);
  const oddSt = await (await api('/api/outbox/af-odd', { cookie })).json();
  assert.equal(oddSt.state, 'failed');
  assert.equal(oddSt.data, undefined);
  assert.match(oddSt.message, /格式不对/u);
});

test('网页只读分享、飞书文档导出（share_doc）与历史图片复用（reuse_images）（v71）', async () => {
  const cookie = approved.session;
  // 1. 创建网页分享：未登录被拒，登录后成功
  assert.equal((await api('/api/shares', { method: 'POST', body: { title: '未登录', turns: [{ role: 'owner', who: '我', body: 'hi' }] } })).status, 401);
  const createdRes = await api('/api/shares', {
    method: 'POST',
    cookie,
    body: {
      title: '分享测试 <script>alert(1)</script>',
      subtitle: 'T1',
      expires_days: 7,
      theme: 'dark',
      turns: [
        { role: 'owner', who: '我', body: '请问方案如何？' },
        { role: 'agent', who: 'Covey', body: '结论：**已就绪** [点这里](javascript:alert(1))' },
      ],
    },
  });
  assert.equal(createdRes.status < 300, true, await createdRes.clone().text());
  const created = await createdRes.json();
  assert.match(created.token, /^[0-9a-f]{32}$/u);
  assert.equal(created.url, `/share/${created.token}`);

  // 2. 免登录读取只读网页分享：200 HTML、严格 nonce CSP、禁止索引、XSS 已转义
  const viewRes = await fetch(`${base}${created.url}`);
  assert.equal(viewRes.status, 200);
  assert.match(viewRes.headers.get('content-type') || '', /text\/html/u);
  assert.equal(viewRes.headers.get('x-robots-tag'), 'noindex, nofollow');
  const csp = viewRes.headers.get('content-security-policy') || '';
  const nonceMatch = /script-src 'nonce-([^']+)'/u.exec(csp);
  assert.ok(nonceMatch, `CSP 缺少 nonce: ${csp}`);
  assert.doesNotMatch(csp, /script-src[^;]*'unsafe-inline'/u);
  const html = await viewRes.text();
  assert.ok(html.includes(`<script nonce="${nonceMatch[1]}">`), 'HTML 脚本标签应携带与 CSP 一致的 nonce');
  assert.match(html, /请问方案如何/u);
  assert.match(html, /<strong>已就绪<\/strong>/u);
  assert.doesNotMatch(html, /<script>alert\(1\)<\/script>/u);
  assert.doesNotMatch(html, /href="javascript:/u);

  // 3. 列表可见、撤销后立即 404
  const list = await (await api('/api/shares', { cookie })).json();
  assert.ok(list.some((x) => x.token === created.token));
  const del = await api(`/api/shares/${created.token}`, { method: 'DELETE', cookie });
  assert.equal(del.status, 200);
  assert.equal((await del.json()).ok, true);
  assert.equal((await fetch(`${base}${created.url}`)).status, 404);
  assert.equal((await fetch(`${base}/share/not-a-valid-token`)).status, 404);

  // 4. share_doc 发件与回执 data 回传
  const sdRes = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'sd-1', kind: 'share_doc', topic_key: 't1', payload: { title: '方案文档', markdown: '# 方案\n\n正文' } },
  });
  assert.equal(sdRes.status < 300, true, await sdRes.clone().text());
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'sd-bad', kind: 'share_doc', payload: { title: '空', markdown: '   ' } } })).status, 400);
  const ackRes = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ op_id: 'sd-1', state: 'done', message: '已生成飞书文档', data: { url: 'https://feishu.cn/docx/doc_1', title: '方案文档', token: 'doc_1' } }] },
  });
  assert.equal(ackRes.status < 300, true, await ackRes.clone().text());
  const st = await (await api('/api/outbox/sd-1', { cookie })).json();
  assert.equal(st.state, 'done');
  assert.deepEqual(st.data, { url: 'https://feishu.cn/docx/doc_1', title: '方案文档', token: 'doc_1' });

  // 5. say 复用历史图片校验
  const okReuse = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'reuse-1', kind: 'say', topic_key: 't1', payload: { text: '转发附图', reuse_images: ['0123456789abcdef01234567'] } },
  });
  assert.equal(okReuse.status < 300, true, await okReuse.clone().text());
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'reuse-bad', kind: 'say', topic_key: 't1', payload: { text: '坏图', reuse_images: ['../etc/passwd'] } } })).status, 400);
});

test('专项页的负责人对话（T1144）：/api/room?project= 只取这个专项的那部分来分页、增量；大厅最近几条全是别人的也照样有', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const t1 = 1764600000;
  const turn = (key, topic, seq, role, at, extra = {}) => ({ type: 'turn', key, rev: 'r', data: { topic_key: topic, seq, role, status: 'done', body: key,
    ...(role === 'owner' ? { started_at: at } : { started_at: at - 2, ended_at: at }), ...extra } });
  const toLead = [{ key: 'lead9', kind: 'lead', number: 0, title: '专项九 负责人', project_key: 'p9', how: '' }];
  const up = await (await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p9', rev: 'r', data: { title: '专项九', status: '在做', lead_topic_key: 'lead9', updated_at: t1 } },
    { type: 'topic', key: 'lead9', rev: 'r', data: { title: '专项九 负责人', state: '空闲', kind: 'lead', project_key: 'p9', updated_at: t1 } },
    { type: 'topic', key: 't91', rev: 'r', data: { title: '专项九的话题', state: '空闲', number: 91, project_key: 'p9', updated_at: t1 } },
    { type: 'topic', key: 't81', rev: 'r', data: { title: '别的专项的话题', state: '空闲', number: 81, project_key: 'p8', updated_at: t1 } },
    turn('lead9:1', 'lead9', 1, 'owner', t1 + 10),
    turn('lead9:2', 'lead9', 2, 'agent', t1 + 20),
    turn('lead9:3', 'lead9', 3, 'event', t1 + 25),
    turn('t91:1', 't91', 1, 'agent', t1 + 28, { relayed_at: t1 + 30 }),
    turn('t91:2', 't91', 2, 'agent', t1 + 35),
    turn('t81:1', 't81', 1, 'agent', t1 + 38, { relayed_at: t1 + 40 }),
    // 管家：你说的 11 交给了负责人（看它后面第一条回答 12 的 handed），13 交给了别的话题
    turn('bk:11', 'bk', 11, 'owner', t1 + 50),
    turn('bk:12', 'bk', 12, 'agent', t1 + 55, { handed: toLead }),
    turn('bk:13', 'bk', 13, 'owner', t1 + 60),
    turn('bk:14', 'bk', 14, 'agent', t1 + 65, { handed: [{ key: 't81', kind: 'topic', number: 81, title: '', project_key: 'p8', how: '' }] }),
    // 大厅最近的几条都是别的专项的
    ...[2, 3, 4].map((n) => turn(`t81:${n}`, 't81', n, 'agent', t1 + 98 + n, { relayed_at: t1 + 100 + n })),
    { type: 'collab', key: 'c91', rev: 'r', data: { integrator: 't91', helpers: [], state: 'open', updated_at: t1 } },
    { type: 'collab', key: 'c92', rev: 'r', data: { integrator: 't81', helpers: ['lead9'], state: 'open', updated_at: t1 } },
    { type: 'collab', key: 'c81', rev: 'r', data: { integrator: 't81', helpers: ['t9'], state: 'open', updated_at: t1 } },
  ] } })).json();
  assert.equal(up.upserted, 20, JSON.stringify(up));
  for (const [id, topic] of [['say-p9', 'lead9'], ['say-p8', 't81']]) {
    const r = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: id, kind: 'say', topic_key: topic, payload: { text: id, room: true } } });
    assert.equal(r.status, 201, await r.text());
  }

  // 大厅最近 3 条一条都不是专项九的（以前专项页就只剩“专项建好了”一行）
  const hall = await (await api('/api/room?limit=3', { cookie })).json();
  assert.deepEqual(hall.turns.map((t) => t.key), ['t81:4', 't81:3', 't81:2']);
  // v83 按专项取：删除 butlerToLeadCte 后只取负责人自己（事件行不带）与专项里话题的结论，不再跨房拉管家行
  const p1 = await (await api('/api/room?project=p9&limit=2', { cookie })).json();
  assert.deepEqual([p1.turns.map((t) => t.key), p1.has_more], [['t91:1', 'lead9:2'], true]);
  assert.equal(p1.butler_key, 'bk');
  assert.ok(typeof p1.cursor === 'string');
  assert.deepEqual(p1.outbox.map((o) => o.op_id), ['say-p9']);
  assert.deepEqual(p1.collabs.map((c) => c.key).sort(), ['c91', 'c92']);
  const p2 = await (await api(`/api/room?project=p9&limit=2&before=${t1 + 20}`, { cookie })).json();
  assert.deepEqual([p2.turns.map((t) => t.key), p2.has_more, p2.cursor], [['lead9:1'], false, null]);
  // 不带 limit 也按分页取最新一段（默认 40 条）
  const whole = await (await api('/api/room?project=p9', { cookie })).json();
  assert.deepEqual([whole.turns.map((t) => t.key), whole.has_more], [['t91:1', 'lead9:2', 'lead9:1'], false]);

  // 增量：管家自身新轮次不混入负责人房；负责人自己的新答复照常返回，别的专项不混入
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [turn('bk:15', 'bk', 15, 'owner', t1 + 200)] } });
  const head = await (await api('/api/room?project=p9&limit=40', { cookie })).json();
  assert.ok(!head.turns.some((t) => t.key === 'bk:15'));
  const mark = (await (await api('/api/room?limit=40', { cookie })).json()).cursor;
  assert.ok(mark >= head.cursor);
  await sleep(50);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    turn('bk:16', 'bk', 16, 'agent', t1 + 210, { handed: toLead }),
    turn('lead9:4', 'lead9', 4, 'agent', t1 + 205),
    turn('lead9:5', 'lead9', 5, 'event', t1 + 206),
    turn('t81:5', 't81', 5, 'agent', t1 + 207, { relayed_at: t1 + 208 }),
  ] } });
  const inc = await (await api(`/api/room?project=p9&after=${encodeURIComponent(mark)}`, { cookie })).json();
  assert.deepEqual(inc.turns.map((t) => t.key).sort(), ['lead9:4']);
  assert.equal('has_more' in inc, false);
  assert.ok(inc.cursor > mark);
  // 大厅照旧：增量里有别的专项的，没有 bk:15（它没变）
  const hallInc = await (await api(`/api/room?after=${encodeURIComponent(mark)}`, { cookie })).json();
  assert.ok(hallInc.turns.some((t) => t.key === 't81:5') && !hallInc.turns.some((t) => t.key === 'bk:15'));

  // 没有这个专项：空的，不退回整个大厅；参数不对是 400
  const none = await (await api('/api/room?project=nope&limit=5', { cookie })).json();
  assert.deepEqual([none.turns, none.outbox, none.has_more], [[], [], false]);
  assert.equal((await api('/api/room?project=', { cookie })).status, 400);
  assert.equal((await api('/api/room?project=a&project=b', { cookie })).status, 400);
  assert.equal((await api(`/api/room?project=${'x'.repeat(129)}`, { cookie })).status, 400);
});

test('专项负责人对话页返回转交管家回执（分页与增量均透传结构化 handover 与存量旧回执，继续过滤普通事件行）', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const t3 = 1764700000;
  const mk = (key, seq, role, at, body, extra = {}) => ({
    type: 'turn',
    key,
    rev: `r-${key}`,
    data: { topic_key: 'leadHO', seq, role, status: 'done', body, started_at: at, ended_at: at, ...extra },
  });
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: 'pHO', rev: 'r1', data: { title: '回执专项', status: '在做', lead_topic_key: 'leadHO', updated_at: t3 } },
        { type: 'topic', key: 'leadHO', rev: 'r1', data: { title: '负责人', state: '做完', kind: 'lead', project_key: 'pHO', updated_at: t3 } },
        mk('leadHO:1', 1, 'owner', t3 + 10, '把这两个线上问题转给管家'),
        mk('leadHO:2', 2, 'agent', t3 + 20, '已转交管家，管家安排好后会把回执发回这里。'),
        mk('leadHO:3', 3, 'event', t3 + 22, 'T9 做完了'),
        mk('leadHO:4', 4, 'event', t3 + 25, '⏳ 已转交管家，排队处理中：线上样式修复', { handover: { target: 'butler', phase: 'queued' } }),
        // 存量旧库里没有 handover 字段的已落盘管家回执，也必须立即可见
        mk('leadHO:5', 5, 'event', t3 + 30, '↩ 管家回复（专项「回执专项」负责人 转的事）：已交由对应专项紧急处理。'),
      ],
    },
  });

  const paged = await (await api('/api/room?project=pHO&limit=20', { cookie })).json();
  assert.deepEqual(
    paged.turns.map((t) => t.key),
    ['leadHO:5', 'leadHO:4', 'leadHO:2', 'leadHO:1'],
    '分页查询必须返回结构化与存量转交回执，且继续过滤内部事件行 T9 做完了',
  );
  const queued = paged.turns.find((t) => t.key === 'leadHO:4');
  assert.deepEqual(queued?.handover, { target: 'butler', phase: 'queued' });

  // 增量查询同样返回新落盘的等确认、完成与失败回执，过滤普通事件行
  const cursor = paged.cursor;
  await sleep(50);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        mk('leadHO:6', 6, 'event', t3 + 35, 'T10 做完了'),
        mk('leadHO:7', 7, 'event', t3 + 40, '⏳ 管家正在等你确认（专项「回执专项」负责人 转的事）：确认修复范围', {
          handover: { target: 'butler', phase: 'waiting_user' },
        }),
        mk('leadHO:8', 8, 'event', t3 + 45, '⚠️ 管家处理未完成（专项「回执专项」负责人 转的事）：管家那边这件事没做完', {
          handover: { target: 'butler', phase: 'failed' },
        }),
      ],
    },
  });
  const inc = await (await api(`/api/room?project=pHO&after=${encodeURIComponent(cursor)}`, { cookie })).json();
  assert.deepEqual(inc.turns.map((t) => t.key).sort(), ['leadHO:7', 'leadHO:8']);
  assert.deepEqual(inc.turns.find((t) => t.key === 'leadHO:7')?.handover, { target: 'butler', phase: 'waiting_user' });
  assert.deepEqual(inc.turns.find((t) => t.key === 'leadHO:8')?.handover, { target: 'butler', phase: 'failed' });
});

test('大厅刷爆以后安静专项的负责人对话一条不少（T1144 防回归）：别的话题 100 条加管家 30 问 30 答，/api/room?project= 照样全在，再刷 100 条增量里只有它新的那句，页面合成也全', async () => {
  const cookie = approved.session;
  const t2 = 1764700000;
  const turn = (key, topic, seq, role, at, extra = {}) => ({ type: 'turn', key, rev: 'r', data: { topic_key: topic, seq, role, status: 'done', body: key,
    ...(role === 'owner' ? { started_at: at } : { started_at: at - 2, ended_at: at }), ...extra } });
  const toQ = [{ key: 'leadQ', kind: 'lead', number: 0, title: '安静专项 负责人', project_key: 'pQ', how: '' }];
  const toN = [{ key: 'tN', kind: 'topic', number: 70, title: '', project_key: 'pN', how: '' }];
  const quiet = [
    turn('bk:101', 'bk', 101, 'owner', t2 + 10), turn('bk:102', 'bk', 102, 'agent', t2 + 15, { handed: toQ }),
    turn('leadQ:1', 'leadQ', 1, 'owner', t2 + 20), turn('leadQ:2', 'leadQ', 2, 'agent', t2 + 30),
    turn('leadQ:3', 'leadQ', 3, 'event', t2 + 31),
    turn('tQ1:1', 'tQ1', 1, 'agent', t2 + 38, { relayed_at: t2 + 40 }),
  ];
  const noise = (from, base) => Array.from({ length: 100 }, (_, i) => turn(`tN:${from + i}`, 'tN', from + i, 'agent', base + i, { relayed_at: base + i + 1 }));
  const desk = Array.from({ length: 30 }, (_, i) => [turn(`bk:${201 + 2 * i}`, 'bk', 201 + 2 * i, 'owner', t2 + 2000 + 10 * i),
    turn(`bk:${202 + 2 * i}`, 'bk', 202 + 2 * i, 'agent', t2 + 2005 + 10 * i, { handed: toN })]).flat();
  const up = await (await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'pQ', rev: 'r', data: { title: '安静专项', status: '做完', lead_topic_key: 'leadQ', updated_at: t2 + 50 } },
    { type: 'topic', key: 'leadQ', rev: 'r', data: { title: '安静专项 负责人', state: '空闲', kind: 'lead', project_key: 'pQ', updated_at: t2 } },
    { type: 'topic', key: 'tQ1', rev: 'r', data: { title: '安静专项的话题', state: '空闲', number: 71, project_key: 'pQ', updated_at: t2 } },
    { type: 'topic', key: 'tN', rev: 'r', data: { title: '吵的话题', state: '空闲', number: 70, project_key: 'pN', updated_at: t2 } },
    ...quiet, ...noise(1, t2 + 1000), ...desk] } })).json();
  assert.equal(up.upserted, 4 + quiet.length + 100 + desk.length, JSON.stringify(up));
  const want = ['leadQ:1', 'leadQ:2', 'tQ1:1'];
  // 大厅最近 40 条里一条都没有它的（以前专项页就是在这 40 条里筛）
  const hall = await (await api('/api/room?limit=40', { cookie })).json();
  assert.equal(hall.turns.length, 40);
  assert.ok(!hall.turns.some((t) => want.includes(t.key)), hall.turns.map((t) => t.key).join(','));
  // 按专项取：一页全在、没有更多，事件行、管家行和别处的不带
  const page = await (await api('/api/room?project=pQ&limit=40', { cookie })).json();
  assert.deepEqual([page.turns.map((t) => t.key).sort(), page.has_more], [[...want].sort(), false]);
  // 再刷 100 条别人的，负责人只多一句：增量里只有它，不被挤掉
  await new Promise((r) => setTimeout(r, 50));
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [...noise(101, t2 + 3000), turn('leadQ:4', 'leadQ', 4, 'agent', t2 + 3500)] } });
  const inc = await (await api(`/api/room?project=pQ&after=${encodeURIComponent(page.cursor)}`, { cookie })).json();
  assert.deepEqual(inc.turns.map((t) => t.key), ['leadQ:4']);
  // 页面合成（cv/room.ts 的 buildRoom、onlyLead，专项页用的同一份）：负责人自己的与专项里话题的结论都在
  await import('./alias.mjs');
  const R = await import('../client/src/cv/room.ts');
  const snap = { topics: [{ key: 'leadQ', kind: 'lead', project_key: 'pQ', title: '负责人' }, { key: 'tQ1', kind: 'topic', project_key: 'pQ', number: 71, title: 'Q' },
    { key: 'tN', kind: 'topic', project_key: 'pN', number: 70, title: 'N' }, { key: 'bk', kind: 'butler', title: '管家' }],
    projects: [{ key: 'pQ', title: '安静专项', status: '做完', lead_topic_key: 'leadQ' }] };
  const shown = (r) => R.onlyLead(R.buildRoom({ turns: r.turns, outbox: [], snap, butler: 'bk' }), 'leadQ', 'pQ', snap, 'bk')
    .filter((row) => !row.synth).map((row) => row.key);
  assert.deepEqual(shown({ turns: [...page.turns, ...inc.turns] }).sort(), ['leadQ:1', 'leadQ:2', 'leadQ:4', 'tQ1:1']);
  assert.deepEqual(shown(hall), [], '对照：大厅最近 40 条再筛，一条也剩不下');
});

test('跨版本防误删：旧版后端误发删除管家或在册专项负责人时服务端拦截，普通话题与孤儿负责人照常删除', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  const push = (body) => open('upsert', { method: 'POST', key: SECOND_KEY, body });
  const seed = await push({
    items: [
      { type: 'project', key: 'pGuard', rev: 'r1', data: { title: '防误删专项', status: '在做', lead_topic_key: 'leadGuard', updated_at: now } },
      { type: 'topic', key: 'leadGuard', rev: 'r1', data: { title: '负责人', state: '做完', kind: 'lead', project_key: 'pGuard', updated_at: now } },
      { type: 'turn', key: 'leadGuard:1', rev: 'r1', data: { topic_key: 'leadGuard', seq: 1, role: 'agent', status: 'done', body: '负责人历史保留', started_at: now - 10, ended_at: now - 5 } },
      { type: 'topic', key: 'tDrop', rev: 'r1', data: { title: '过期普通话题', state: '做完', kind: 'topic', number: 999, updated_at: now - 40 * 86400 } },
    ],
  });
  assert.equal(seed.status < 300, true, await seed.clone().text());

  // 模拟旧版后端在全量扫描竞态里误把管家 bk 和在册专项负责人 leadGuard 放进 deleted
  const delRes = await push({
    items: [],
    deleted: [
      { type: 'topic', key: 'bk' },
      { type: 'topic', key: 'leadGuard' },
      { type: 'topic', key: 'tDrop' },
    ],
  });
  assert.equal(delRes.status < 300, true, await delRes.clone().text());
  const delBody = await delRes.json();
  assert.equal(delBody.deleted, 1, '仅普通话题 tDrop 被删除，管家与在册负责人被拦截');

  const snap = await (await api('/api/snapshot', { cookie })).json();
  assert.equal(snap.butler_key, 'bk');
  assert.ok(snap.topics.some((t) => t.key === 'bk' && t.kind === 'butler'));
  assert.ok(snap.topics.some((t) => t.key === 'leadGuard' && t.kind === 'lead'));
  assert.ok(!snap.topics.some((t) => t.key === 'tDrop'));

  const hall = await (await api('/api/room?limit=40', { cookie })).json();
  assert.equal(hall.butler_key, 'bk');
  assert.ok(hall.turns.length > 0);
  const projRoom = await (await api('/api/room?project=pGuard&limit=40', { cookie })).json();
  assert.equal(projRoom.butler_key, 'bk');
  assert.ok(projRoom.turns.some((t) => t.key === 'leadGuard:1'));

  // 专项本身被删除后，对应的孤儿负责人话题仍可正常删除
  const cleanup = await push({ items: [], deleted: [{ type: 'project', key: 'pGuard' }, { type: 'topic', key: 'leadGuard' }] });
  assert.equal(cleanup.status < 300, true);
  assert.equal((await cleanup.json()).deleted, 2);
});

test('灵敏度（T1082）：K5 回执随带条目先落库、回执状态带 patched；K6 取件跳过在途的 seq；旧 Covey 不带参数和以前一样', async () => {
  const cookie = approved.session;
  for (const op of ['k6-a', 'k6-b', 'k5-1']) {
    assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: op, kind: 'say', topic_key: 't9', payload: { text: op } } })).status < 300, true);
  }
  const plain = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.equal('skipping' in plain, false);
  const a = plain.items.find((i) => i.op_id === 'k6-a');
  assert.ok(a && plain.items.some((i) => i.op_id === 'k6-b'));
  const skipped = await (await open(`inbox?skip=${a.seq},abc`, { key: SECOND_KEY })).json();
  assert.equal(skipped.skipping, true);
  assert.ok(!skipped.items.some((i) => i.op_id === 'k6-a') && skipped.items.some((i) => i.op_id === 'k6-b'));
  const waitSkip = await (await open(`inbox?skip=${a.seq}&wait=1`, { key: SECOND_KEY })).json();
  assert.equal(waitSkip.waited, true);
  assert.equal(waitSkip.skipping, true);

  // K5：回执带一个问题条目，先落库，再记回执
  const question = { type: 'question', key: 'q-k5', rev: 'q1', data: { topic_key: 't9', state: 'open', questions: [{ question: '选哪个？', header: '选择', options: [] }], asked_at: Date.now() / 1000 } };
  const acked = await (await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'k5-1', state: 'done', message: '好' }], items: [question] } })).json();
  assert.deepEqual([acked.updated, acked.items_upserted, 'items_error' in acked], [1, 1, false]);
  const status = await (await api('/api/outbox/k5-1', { cookie })).json();
  assert.equal(status.state, 'done');
  assert.deepEqual(status.patched.items, [{ type: 'question', key: 'q-k5' }]);
  assert.ok(typeof status.patched.data_rev === 'string');
  const snap = await (await api('/api/snapshot', { cookie })).json();
  assert.ok(snap.questions.some((q) => q.token === 'q-k5'), '回执前条目已在库里');
  // 发件列表里看不到内部记的 _patched
  const tt = await (await api('/api/topics/t9/turns?limit=1', { cookie })).json();
  const ob = tt.outbox.find((o) => o.op_id === 'k5-1');
  assert.ok(ob && !('_patched' in ob.payload), JSON.stringify(ob));
  // 超了上限：条目不写，回执照记，说明原因
  const many = Array.from({ length: 11 }, (_, i) => ({ type: 'turn', key: `t9:x${i}`, rev: 'r', data: { topic_key: 't9', seq: 100 + i, body: 'x' } }));
  const over = await (await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'k6-a', state: 'done' }], items: many } })).json();
  assert.equal(over.updated, 1);
  assert.match(over.items_error, /最多 10 条/u);
  assert.equal('items_upserted' in over, false);
  const bad = await (await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'k6-b', state: 'done' }], items: [{ type: 'nope', key: 'x', data: {} }] } })).json();
  assert.deepEqual([bad.updated, typeof bad.items_error], [1, 'string']);
  // 旧 Covey：不带 items 的回执和以前一样，回执状态没有 patched
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'k5-old', kind: 'say', topic_key: 't9', payload: { text: 'x' } } })).status < 300, true);
  const oldAck = await (await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'k5-old', state: 'failed', message: '不行' }] } })).json();
  assert.deepEqual(oldAck, { ok: true, updated: 1 });
  const oldStatus = await (await api('/api/outbox/k5-old', { cookie })).json();
  assert.deepEqual([oldStatus.state, 'patched' in oldStatus], ['failed', false]);
});

test('灵敏度二期（T1082）：快照一条查询；K7 keys/questions 集合哈希命中省略、失配照发、换先后不变；K1b 计数与归档话题不带 config；专项页并行', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const oneQuery = (res) => assert.match(res.headers.get('server-timing') ?? '', /db;dur=[\d.]+;desc="1q"/u, res.headers.get('server-timing'));
  const day = 86400;
  const nowS = Date.now() / 1000;
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 'old1', rev: 'a', data: { title: '归档话题', state: '空闲', number: 31, updated_at: nowS - 30 * day, config: { model: 'm', workspace: '/w', effort: 'high' } } },
    { type: 'topic', key: 'old2', rev: 'a', data: { title: '很久了但等你', state: '等你', number: 32, updated_at: nowS - 30 * day, config: { model: 'm', workspace: '/w' } } },
    { type: 'topic', key: 'new1', rev: 'a', data: { title: '最近的', state: '空闲', number: 33, updated_at: nowS - 60, config: { model: 'm', workspace: '/w' } } },
  ] } });

  // 旧页面：不带新参数，没有 K7 的键，问题、keys 照发
  const plain = await api('/api/snapshot', { cookie });
  oneQuery(plain);
  const old = await plain.json();
  for (const k of ['keys_hash', 'keys_unchanged', 'questions_hash', 'questions_unchanged', 'compact']) assert.equal(k in old, false, k);
  assert.ok(Array.isArray(old.questions));
  assert.ok(old.topics.find((t) => t.key === 'old1').config, '不带 compact 的照旧有 config');
  assert.equal('memory_count' in old.projects.find((p) => p.key === 'p2'), false);

  // 新页面整份：pinc=1&compact=1&rev=，一条查询，带两个哈希和 K1b 计数；归档话题不带 config，等你的、最近的照带
  const fres = await api('/api/snapshot?pinc=1&compact=1&rev=', { cookie });
  oneQuery(fres);
  const full = await fres.json();
  assert.match(full.keys_hash, /^[0-9a-f]{16}$/u);
  assert.match(full.questions_hash, /^[0-9a-f]{16}$/u);
  const p2 = full.projects.find((p) => p.key === 'p2');
  assert.deepEqual([p2.memory, p2.library, p2.memory_count, p2.library_count], [[], [], 1, 0]);
  assert.deepEqual([full.projects.find((p) => p.key === 'p1').memory_count, full.compact], [0, true]);
  assert.equal(full.topics.find((t) => t.key === 'old1').config, undefined, '归档话题不带 config');
  assert.ok(full.topics.find((t) => t.key === 'old2').config, '等你的照带');
  assert.equal(full.topics.find((t) => t.key === 'new1').config, undefined, '静止普通话题在首屏轻快照剥离 config');
  const turnsOld = await (await api('/api/topics/old1/turns?limit=1', { cookie })).json();
  assert.equal(turnsOld.topic.config?.model, 'm', '话题页从轮次接口拿到完整 config');
  const turnsNew1 = await (await api('/api/topics/new1/turns?limit=1', { cookie })).json();
  assert.equal(turnsNew1.topic.config?.model, 'm', '静止普通话题打开后从轮次接口拿到完整 config');

  // 增量 + 两个哈希都对上：不发 keys、questions，回 *_unchanged；一条查询
  const mark = new Date().toISOString();
  await sleep(50);
  const q = `since=${encodeURIComponent(mark)}&pinc=1&compact=1&khash=${full.keys_hash}&qhash=${full.questions_hash}`;
  const hres = await api(`/api/snapshot?${q}`, { cookie });
  oneQuery(hres);
  const hit = await hres.json();
  assert.deepEqual([hit.keys_unchanged, hit.questions_unchanged, 'keys' in hit, 'questions' in hit], [true, true, false, false]);
  assert.deepEqual([hit.keys_hash, hit.questions_hash], [full.keys_hash, full.questions_hash]);
  assert.equal(hit.partial, true);
  assert.ok(JSON.stringify(hit).length < 4000, `空闲增量 ${JSON.stringify(hit).length} 字节`);
  // 不带 since 时哈希对上也照发整份（只在增量里省）
  const noSince = await (await api(`/api/snapshot?pinc=1&khash=${full.keys_hash}&qhash=${full.questions_hash}`, { cookie })).json();
  assert.ok(Array.isArray(noSince.questions) && !('keys_unchanged' in noSince));
  // 失配：照发
  const miss = await (await api(`/api/snapshot?since=${encodeURIComponent(mark)}&pinc=1&khash=0000000000000000&qhash=0000000000000000`, { cookie })).json();
  assert.ok(Array.isArray(miss.keys) && Array.isArray(miss.questions));
  assert.equal('keys_unchanged' in miss || 'questions_unchanged' in miss, false);
  assert.ok(miss.keys.includes('old1') && miss.keys.includes('new1'));

  // 两个话题交替动（updated_at 换先后）：keys_hash 不变，变了的话题照常在 topics 里
  for (const [k, at] of [['t1', nowS + 10], ['t9', nowS + 20], ['t1', nowS + 30]]) {
    await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'topic', key: k, rev: `swap-${at}`, data: { title: k, state: '在做', updated_at: at } }] } });
  }
  const swapped = await (await api(`/api/snapshot?${q}`, { cookie })).json();
  assert.equal(swapped.keys_unchanged, true, 'key 集合没变');
  assert.deepEqual(swapped.topics.map((t) => t.key).sort(), ['t1', 't9']);
  // 多一个话题：keys_hash 变，照发 keys
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'topic', key: 'new2', rev: 'a', data: { title: '新来的', state: '空闲', updated_at: nowS } }] } });
  const added = await (await api(`/api/snapshot?${q}`, { cookie })).json();
  assert.notEqual(added.keys_hash, full.keys_hash);
  assert.ok(added.keys.includes('new2') && !('keys_unchanged' in added));
  assert.equal(added.questions_unchanged, true, '问题没变照样省');
  // 开一道新问题：questions_hash 变，照发 questions
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'question', key: 'q-k7', rev: 'q1', data: { topic_key: 'new2', state: 'open', questions: [{ question: '要吗？', header: '确认', options: [] }] } }] } });
  const asked = await (await api(`/api/snapshot?${q}`, { cookie })).json();
  assert.notEqual(asked.questions_hash, full.questions_hash);
  assert.ok(asked.questions.some((x) => x.token === 'q-k7') && !('questions_unchanged' in asked));

  // rev 命中也是一条查询
  const r1 = await (await api('/api/snapshot?pinc=1&rev=', { cookie })).json();
  const rres = await api(`/api/snapshot?since=${encodeURIComponent(mark)}&pinc=1&rev=${encodeURIComponent(r1.data_rev)}`, { cookie });
  oneQuery(rres);
  assert.deepEqual(Object.keys(await rres.json()).sort(), ['data_rev', 'synced_at', 'unchanged']);

  // 专项页：自己写出（带 Server-Timing），记忆、文件全量
  const pres = await api('/api/projects/p2', { cookie });
  assert.equal(pres.status, 200);
  assert.match(pres.headers.get('server-timing') ?? '', /app;dur=/u);
  const pj = await pres.json();
  assert.deepEqual([pj.memory.length, pj.library.length, pj.key], [1, 0, 'p2']);
  assert.equal((await api('/api/projects/没有这个', { cookie })).status, 404);
});

test('数据约定 v76：单调 ver 防旧批覆盖与老 Bridge 兼容、删话题联删与墓碑同步、首屏轻快照瘦身不裁员与过期游标回退', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const oneQuery = (res) => assert.match(res.headers.get('server-timing') ?? '', /db;dur=[\d.]+;desc="1q"/u, res.headers.get('server-timing'));
  const nowS = Date.now() / 1000;
  // 使用真实 16 位毫秒级 bigint 版本基数（> 2^31-1），同步验证 PostgreSQL 参数显式 bigint 绑定
  const VB = 1796497130000000;

  // 1. 单调 ver 防旧批覆盖（topic / turn / question / project / settings）且内容相同仍按 rev 跳过
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p-v76', rev: 'pr-new', ver: VB + 2000, data: { title: '新版专项', status: '在做', updated_at: nowS } },
    { type: 'topic', key: 't-v76', rev: 'tr-new', ver: VB + 2000, data: {
      title: '新版话题', state: '空闲', number: 760, project_key: 'p-v76', updated_at: nowS,
      config: { model: 'm-new', workspace: '/w' },
      repos: [{ name: 'covey', mode: 'write' }],
      session: { mode: 'window', turns: 4, tokens: 12000, window: 200000, next: { code: 'ok', what: 'none', when: '' } },
      context: { used: 12000, limit: 200000 },
      actions: ['steer', 'switch'],
      progress: { phase: '已完成', next_step: '无' },
      gist: { essence: '一句核心要点', goal: '完整目标', involves: 'covey', changed: '改了同步协议', related: [12, 34], updated_at: nowS },
    } },
    { type: 'turn', key: 't-v76:1', rev: 'u1-new', ver: VB + 2000, data: { topic_key: 't-v76', seq: 1, role: 'agent', status: 'done', body: '新版正文', started_at: nowS - 10, ended_at: nowS - 5 } },
    { type: 'turn', key: 't-v76:2', rev: 'u2-new', ver: VB + 2000, data: { topic_key: 't-v76', seq: 2, role: 'agent', status: 'running', body: '新一轮在跑', started_at: nowS - 2 } },
    { type: 'question', key: 'q-v76', rev: 'q-new', ver: VB + 2000, data: { topic_key: 't-v76', turn_key: 't-v76:2', state: 'open', questions: [{ question: '新版问题？', header: '确认', options: [] }] } },
    { type: 'settings', key: 'asks', rev: 'ask-new', ver: VB + 2000, data: { waiting: 1, stopped: 0, stuck: 0 } },
  ] } });

  // 晚到的旧批（VB + 1000）绝不覆盖 VB + 2000，且旧话题 last_seq=1 绝不误删 VB + 2000 的第 2 轮
  const staleRes = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'project', key: 'p-v76', rev: 'pr-old', ver: VB + 1000, data: { title: '旧版专项', status: '暂停', updated_at: nowS - 100 } },
    { type: 'topic', key: 't-v76', rev: 'tr-old', ver: VB + 1000, data: { title: '旧版话题', state: '在做', number: 760, last_seq: 1, updated_at: nowS - 100 } },
    { type: 'turn', key: 't-v76:1', rev: 'u1-old', ver: VB + 1000, data: { topic_key: 't-v76', seq: 1, role: 'agent', status: 'done', body: '旧版正文' } },
    { type: 'question', key: 'q-v76', rev: 'q-old', ver: VB + 1000, data: { topic_key: 't-v76', state: 'open', questions: [{ question: '旧版问题？', header: '旧', options: [] }] } },
    { type: 'settings', key: 'asks', rev: 'ask-old', ver: VB + 1000, data: { waiting: 99, stopped: 0, stuck: 0 } },
  ] } });
  assert.equal((await staleRes.json()).upserted, 0, '旧 ver 整批均被忽略');

  // 相同 rev 且 ver 更大时：不改内容、不计入 upserted，但把 ver 推进到 greatest(t.ver, excluded.ver)，阻止晚到的中间态（A-B-A）覆盖
  const dupRes = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 't-v76', rev: 'tr-new', ver: VB + 2500, data: { title: '新版话题', state: '空闲', number: 760, updated_at: nowS } },
    { type: 'settings', key: 'asks', rev: 'ask-new', ver: VB + 2500, data: { waiting: 1, stopped: 0, stuck: 0 } },
  ] } });
  assert.equal((await dupRes.json()).upserted, 0, '内容相同按 rev 跳过写入但应推进 ver');

  // 晚到的中间态 B（VB + 2200，介于首次写 VB + 2000 与同 rev 推进的 VB + 2500 之间）必须被拦截，不出现 A-B-A 回退
  const abaLate = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 't-v76', rev: 'tr-mid-aba', ver: VB + 2200, data: { title: '中间态回退', state: '在做', number: 760, updated_at: nowS } },
    { type: 'settings', key: 'asks', rev: 'ask-mid-aba', ver: VB + 2200, data: { waiting: 88, stopped: 0, stuck: 0 } },
  ] } });
  assert.equal((await abaLate.json()).upserted, 0, 'A-B-A 晚到中间态被同 rev 抬高的 ver 拦截');

  const checkTurns = await (await api('/api/topics/t-v76/turns', { cookie })).json();
  assert.equal(checkTurns.topic.title, '新版话题');
  assert.equal(checkTurns.topic.ver, VB + 2500);
  assert.deepEqual(checkTurns.turns.map((u) => [u.key, u.body, u.ver]), [
    ['t-v76:1', '新版正文', VB + 2000],
    ['t-v76:2', '新一轮在跑', VB + 2000],
  ], '旧批 last_seq 不得误删高 ver 轮次');
  assert.equal(checkTurns.question?.questions?.[0]?.question, '新版问题？');
  assert.equal(checkTurns.question?.ver, VB + 2000);

  // 2. 老 Bridge 兼容：不带 ver（默认 0）且 rev 变化仍能正常写入
  const legacyRes = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'turn', key: 't-v76:1', rev: 'u1-legacy', data: { topic_key: 't-v76', seq: 1, role: 'agent', status: 'done', body: '老Bridge更新', started_at: nowS - 10, ended_at: nowS - 5 } },
  ] } });
  assert.equal((await legacyRes.json()).upserted, 1, '不带 ver 的老 Bridge 按 rev 兼容写入');
  const afterLegacy = await (await api('/api/topics/t-v76/turns', { cookie })).json();
  assert.equal(afterLegacy.turns.find((u) => u.key === 't-v76:1')?.body, '老Bridge更新');

  // 3. 首屏轻快照瘦身不裁员：静止普通话题保留在列表并剥离重字段，/turns 完整补回
  const lightRes = await api('/api/snapshot?pinc=1&compact=1&rev=', { cookie });
  oneQuery(lightRes);
  const light = await lightRes.json();
  const lightTopic = light.topics.find((t) => t.key === 't-v76');
  assert.ok(lightTopic, '首屏轻快照保留全部话题键，不裁员');
  assert.equal(lightTopic.ver, VB + 2500);
  assert.deepEqual(light.asks, { waiting: 1, stopped: 0, stuck: 0 }, 'settings 同样拦截 A-B-A 晚到中间态');
  assert.equal(lightTopic.repos, undefined);
  assert.equal(lightTopic.session, undefined);
  assert.equal(lightTopic.context, null);
  assert.equal(lightTopic.config, undefined);
  assert.equal(lightTopic.actions, undefined);
  assert.equal(lightTopic.progress, undefined);
  assert.deepEqual(lightTopic.gist, { essence: '一句核心要点' }, 'gist 仅留一句要点');
  assert.ok(checkTurns.topic.repos?.length === 1 && checkTurns.topic.session?.turns === 4 && checkTurns.topic.gist?.involves === 'covey', '/turns 完整补回详情字段');

  // 4. 新版 last_seq 裁剪旧轮次并写入轮次墓碑，经 /turns 增量下发
  const markTurn = new Date().toISOString();
  await sleep(40);
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 't-v76', rev: 'tr-trim', ver: VB + 3000, data: { title: '新版话题', state: '空闲', number: 760, last_seq: 1, updated_at: nowS + 1 } },
  ] } });
  const turnDelta = await (await api(`/api/topics/t-v76/turns?after=1&since=${encodeURIComponent(markTurn)}`, { cookie })).json();
  assert.ok(turnDelta.deleted?.some((d) => d.type === 'turn' && d.key === 't-v76:2' && d.ver >= VB + 3000), '裁剪轮次经 deleted 墓碑传给前端');

  // 5. 删话题：低 ver 删不掉；高 ver 联删 turns 与 questions，写墓碑并防旧批复活，增量快照单 SQL 返回 deleted
  const oldDel = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { deleted: [{ type: 'topic', key: 't-v76', ver: VB + 2500 }] } });
  assert.equal((await oldDel.json()).deleted, 0, '旧 ver 删除不能误删新版本话题');

  const markDel = new Date().toISOString();
  await sleep(40);
  const realDel = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { deleted: [{ type: 'topic', key: 't-v76', ver: VB + 4000 }] } });
  assert.equal((await realDel.json()).deleted, 1, '删除话题返回删除话题条数 1');
  assert.equal((await api('/api/topics/t-v76/turns', { cookie })).status, 404, '话题已删');

  // 晚到的旧批（VB + 3500 <= 墓碑 VB + 4000）不得复活已删话题与轮次
  const reviveRes = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 't-v76', rev: 'tr-revive', ver: VB + 3500, data: { title: '僵尸复活', state: '在做', updated_at: nowS + 2 } },
    { type: 'turn', key: 't-v76:1', rev: 'u1-revive', ver: VB + 3500, data: { topic_key: 't-v76', seq: 1, role: 'agent', status: 'done', body: '僵尸轮次' } },
  ] } });
  assert.equal((await reviveRes.json()).upserted, 0, '墓碑阻止低 ver 旧批复活已删话题与轮次');

  const snapDelRes = await api(`/api/snapshot?since=${encodeURIComponent(markDel)}&pinc=1&compact=1`, { cookie });
  oneQuery(snapDelRes);
  const snapDel = await snapDelRes.json();
  assert.equal(snapDel.partial, true);
  assert.ok(snapDel.deleted?.some((d) => d.type === 'topic' && d.key === 't-v76' && d.ver >= VB + 4000), '增量快照带回话题删除墓碑');
  assert.ok(snapDel.deleted?.some((d) => d.type === 'question' && d.key === 'q-v76'), '删话题同步联删并带回问题墓碑');
  assert.equal(snapDel.keys.includes('t-v76'), false);

  // 6. 超过 6 天墓碑安全窗口的过期 since 自动回退为全量轻快照
  const expiredSince = new Date(Date.now() - 8 * 86400 * 1000).toISOString();
  const fbRes = await api(`/api/snapshot?since=${encodeURIComponent(expiredSince)}&pinc=1&compact=1`, { cookie });
  oneQuery(fbRes);
  const fb = await fbRes.json();
  assert.equal(fb.partial, undefined, '超过 6 天安全窗口的游标自动回退为全量轻快照');
  assert.ok(fb.topics.length >= 2);

  // 7. 最近交付统计查询（走 ended_at 索引友好条件）照常返回有效结果
  const statsRes = await api('/api/stats', { cookie });
  assert.equal(statsRes.status, 200);
  const stats = await statsRes.json();
  assert.ok(typeof stats.deliveries?.topics === 'number' && Array.isArray(stats.deliveries?.items));
});

test('快照最新一轮与在跑那一轮（T1082 三期改 SQL 后照旧）：协助方那一行不算最新一轮；在跑的步骤、计划只取用得到的', async () => {
  const cookie = approved.session;
  const t0 = Date.now() / 1000;
  const steps = Array.from({ length: 40 }, (_, i) => ({ label: `步骤 ${i}`, status: 'done', kind: 'read' }));
  steps.push({ label: 'npm test &amp;&amp; echo ok', status: 'running', kind: 'shell' }, { label: '后面的', status: 'done', kind: 'read' }, 'not-an-object');
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [
    { type: 'topic', key: 'run1', rev: 'a', data: { title: '在跑的话题', state: '在做', number: 41, updated_at: t0 } },
    { type: 'turn', key: 'run1:1', rev: 'a', data: { topic_key: 'run1', seq: 1, role: 'owner', status: 'done', body: '开工', started_at: t0 - 60 } },
    { type: 'turn', key: 'run1:2', rev: 'a', data: { topic_key: 'run1', seq: 2, role: 'agent', status: 'running', body: '干活中', started_at: t0 - 50, job_id: '7',
      steps, plan: [{ title: '甲', state: 'done' }, { title: '乙', state: 'doing' }, { title: '丙', state: 'todo' }] } },
    { type: 'turn', key: 'run1:collab-c9', rev: 'a', data: { topic_key: 'run1', seq: 3, role: 'event', status: 'done', body: '已协助 汇总方（看这次协作）', collab: { key: 'c9', role: 'helper' } } },
    { type: 'topic', key: 'idle1', rev: 'a', data: { title: '没在跑', state: '空闲', number: 42, updated_at: t0 } },
    { type: 'turn', key: 'idle1:1', rev: 'a', data: { topic_key: 'idle1', seq: 1, role: 'agent', status: 'running', body: '状态没跟上的一行', steps: [{ label: 'x', status: 'running' }] } },
  ] } });
  for (const q of ['', '?pinc=1&compact=1']) {
    const snap = await (await api(`/api/snapshot${q}`, { cookie })).json();
    const run1 = snap.topics.find((t) => t.key === 'run1');
    assert.deepEqual([run1.latest, run1.latest_role, run1.latest_key, run1.latest_job_id], ['干活中', 'agent', 'run1:2', '7'], q);
    assert.deepEqual(run1.running, { step_label: 'npm test && echo ok', step_kind: 'shell', plan_done: 1, plan_total: 3, plan_doing: '乙', started_at: t0 - 50 }, q);
    assert.equal(snap.topics.find((t) => t.key === 'idle1').running, null, '不在做的话题不带在跑那一轮');
  }
  const head = await (await api('/api/topics/run1/turns?limit=1', { cookie })).json();
  assert.equal(head.topic.running.step_label, 'npm test && echo ok');
  assert.equal(head.topic.latest, '干活中');
});

test('负责人运行态协议：/api/room（含 ?project=）返回未过滤 last_seq、过滤事件推进水位并清旧在跑、单活去重且管家首屏保底实时步骤', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const t0 = 1765000000;
  const V = Date.now() * 1000 + 50_000_000;
  // 1. 建一个活跃专项与在跑负责人（数字 job_id 也要规整成字符串，不能丢成 null）
  const liveStep1 = [{ id: 'st1', kind: 'command', label: '核对服务端日志', started_at: t0 + 2, ended_at: null, status: 'running' }];
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: 'pLive', rev: 'pr1', ver: V + 1, data: { title: '实时专项', status: '在做', lead_topic_key: 'leadLive', updated_at: t0 + 10 } },
        { type: 'topic', key: 'leadLive', rev: 'tr1', ver: V + 1, data: { title: '实时专项 负责人', kind: 'lead', project_key: 'pLive', state: '在做', last_seq: 3, updated_at: t0 + 10 } },
        { type: 'turn', key: 'leadLive:1', rev: 'u1', ver: V + 1, data: { topic_key: 'leadLive', seq: 1, role: 'owner', status: 'done', body: '启动排查', started_at: t0, ended_at: t0 } },
        { type: 'turn', key: 'leadLive:2', rev: 'u2', ver: V + 1, data: { topic_key: 'leadLive', seq: 2, role: 'event', event: 'member_end', status: 'done', body: 'T1 做完了', started_at: t0 + 1, ended_at: t0 + 1 } },
        {
          type: 'turn', key: 'leadLive:3', rev: 'u3', ver: V + 1,
          data: {
            topic_key: 'leadLive', seq: 3, role: 'agent', status: 'running', job_id: 7701,
            body: '正在检查中', started_at: t0 + 2, ended_at: 0, steps: liveStep1, total_steps: 1,
          },
        },
      ],
    },
  });

  // 首屏分页返回未过滤 last_seq=3（包含被过滤的 member_end），且在跑轮稳定带字符串 job_id='7701' 与 steps
  const projHead = await (await api('/api/room?project=pLive&limit=20', { cookie })).json();
  assert.equal(projHead.last_seq, 3);
  assert.equal(projHead.last_seqs?.leadLive, 3);
  const run1 = projHead.turns.find((t) => t.key === 'leadLive:3');
  assert.equal(run1?.job_id, '7701');
  assert.equal(run1?.steps?.[0]?.label, '核对服务端日志');

  // 2. 模拟子话题交回 member_end 覆写 leadLive:3 并把在跑轮挤到 leadLive:4（同 job_id）
  await sleep(40);
  const liveStep2 = [
    { id: 'st1', kind: 'command', label: '核对服务端日志', started_at: t0 + 2, ended_at: t0 + 6, status: 'done' },
    { id: 'st2', kind: 'edit', label: '修复水位推进', started_at: t0 + 7, ended_at: null, status: 'running' },
  ];
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'leadLive', rev: 'tr2', ver: V + 2, data: { title: '实时专项 负责人', kind: 'lead', project_key: 'pLive', state: '在做', last_seq: 4, updated_at: t0 + 15 } },
        { type: 'turn', key: 'leadLive:3', rev: 'u3-ev', ver: V + 2, data: { topic_key: 'leadLive', seq: 3, role: 'event', event: 'member_end', status: 'done', body: 'T2 做完了', started_at: t0 + 5, ended_at: t0 + 5 } },
        {
          type: 'turn', key: 'leadLive:4', rev: 'u4', ver: V + 2,
          data: {
            topic_key: 'leadLive', seq: 4, role: 'agent', status: 'running', job_id: '7701',
            body: '正在检查中\n\n已定位根因', started_at: t0 + 2, ended_at: 0, steps: liveStep2, total_steps: 2,
          },
        },
      ],
    },
  });

  // 增量拉取：last_seq 推进至 4，只剩 1 条在跑（leadLive:4），且 deleted 下发被过滤覆写的 leadLive:3 供前端立刻清除冻住副本
  const projInc = await (await api(`/api/room?project=pLive&after=${encodeURIComponent(projHead.cursor)}`, { cookie })).json();
  assert.equal(projInc.last_seq, 4);
  assert.equal(projInc.last_seqs?.leadLive, 4);
  assert.deepEqual(projInc.turns.filter((t) => t.status === 'running').map((t) => t.key), ['leadLive:4']);
  assert.ok(projInc.deleted?.some((d) => d.type === 'turn' && d.key === 'leadLive:3' && d.ver >= V + 2), `增量应下发被过滤覆写键的清退信号：${JSON.stringify(projInc.deleted)}`);

  // 3. 仅有被过滤的 member_end 写入时，last_seq 与 cursor 依然推进（不原地踏步）
  await sleep(40);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'leadLive', rev: 'tr3', ver: V + 3, data: { title: '实时专项 负责人', kind: 'lead', project_key: 'pLive', state: '在做', last_seq: 5, updated_at: t0 + 20 } },
        { type: 'turn', key: 'leadLive:5', rev: 'u5-ev', ver: V + 3, data: { topic_key: 'leadLive', seq: 5, role: 'event', event: 'member_end', status: 'done', body: 'T3 做完了', started_at: t0 + 20, ended_at: t0 + 20 } },
      ],
    },
  });
  const evOnlyInc = await (await api(`/api/room?project=pLive&after=${encodeURIComponent(projInc.cursor)}`, { cookie })).json();
  assert.equal(evOnlyInc.last_seq, 5);
  assert.ok(evOnlyInc.cursor && evOnlyInc.cursor > projInc.cursor, '仅写入过滤事件时 cursor 也应推进');

  // 4. 分批/并发推入第二条同话题在跑轮（旧在跑未被覆写），服务端写入与读取单活去重只保留最新 1 条在跑
  await sleep(40);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        {
          type: 'turn', key: 'leadLive:6', rev: 'u6', ver: V + 4,
          data: {
            topic_key: 'leadLive', seq: 6, role: 'agent', status: 'running', job_id: '7701',
            body: '最新在跑轮', started_at: t0 + 2, ended_at: 0, steps: liveStep2, total_steps: 2,
          },
        },
      ],
    },
  });
  const dedupTurns = await (await api('/api/topics/leadLive/turns', { cookie })).json();
  assert.deepEqual(dedupTurns.turns.filter((t) => t.status === 'running').map((t) => t.key), ['leadLive:6']);

  // 5. 大厅新刷入 15 条晚于 leadLive 启动时刻的消息后，管家页首屏 limit=5 依然保底带上在跑负责人及其最新步骤与 last_seqs
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: Array.from({ length: 15 }, (_, i) => ({
        type: 'turn',
        key: `bk:${900 + i}`,
        rev: `bkr-${i}`,
        ver: V + 5,
        data: { topic_key: 'bk', seq: 900 + i, role: 'agent', status: 'done', body: `大厅消息 ${i}`, started_at: t0 + 500 + i, ended_at: t0 + 500 + i },
      })),
    },
  });
  const hallPage = await (await api('/api/room?limit=5', { cookie })).json();
  assert.equal(typeof hallPage.last_seq, 'number');
  assert.ok(hallPage.last_seq >= 914);
  assert.equal(hallPage.last_seqs?.leadLive, 6);
  const hallLeadRun = hallPage.turns.filter((t) => t.topic_key === 'leadLive' && t.status === 'running');
  assert.equal(hallLeadRun.length, 1);
  assert.equal(hallLeadRun[0].key, 'leadLive:6');
  assert.equal(hallLeadRun[0].job_id, '7701');
  assert.equal(hallLeadRun[0].steps?.[1]?.label, '修复水位推进');

  // 6. 同一 job_id 在另一 seq 结束时，旧在跑残余被清理，不再留在 running
  await sleep(40);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'leadLive', rev: 'tr4', ver: V + 6, data: { title: '实时专项 负责人', kind: 'lead', project_key: 'pLive', state: '做完', last_seq: 6, updated_at: t0 + 600 } },
        { type: 'turn', key: 'leadLive:5', rev: 'u5-done', ver: V + 6, data: { topic_key: 'leadLive', seq: 5, role: 'agent', status: 'done', job_id: '7701', body: '已收尾', started_at: t0 + 2, ended_at: t0 + 600 } },
      ],
    },
  });
  const afterDone = await (await api('/api/room?project=pLive&limit=20', { cookie })).json();
  assert.deepEqual(afterDone.turns.filter((t) => t.status === 'running'), []);
});

test('大厅与专项首屏保底并入早开工在跑轮时，响应返回常规分页下界 floor 且按 before=floor 往回翻一轮不漏', async () => {
  const cookie = approved.session;
  const tBase = 1850000000;
  const V = 1796510000000000;
  const doneTurn = (key, topic, seq, at, extra = {}) => ({
    type: 'turn',
    key,
    rev: `r-${key}`,
    ver: V,
    data: { topic_key: topic, seq, role: 'agent', status: 'done', body: key, started_at: at - 1, ended_at: at, ...extra },
  });
  // 1. 构造：专项负责人 3 小时前开工仍在跑，之后大厅和专项各写入多条新消息（中间段应完整落在第 2 页）
  const liveStarted = tBase - 10800;
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: 'pFloor', rev: 'pr1', ver: V, data: { title: '分页专项', status: '在做', lead_topic_key: 'leadFloor', updated_at: tBase + 100 } },
        { type: 'topic', key: 'leadFloor', rev: 'tr1', ver: V, data: { title: '分页专项 负责人', kind: 'lead', project_key: 'pFloor', state: '在做', last_seq: 10, updated_at: tBase + 100 } },
        { type: 'topic', key: 'tFloor', rev: 'tr2', ver: V, data: { title: '分页子话题', kind: 'topic', project_key: 'pFloor', number: 88, state: '空闲', updated_at: tBase + 100 } },
        {
          type: 'turn',
          key: 'leadFloor:1',
          rev: 'lr1',
          ver: V,
          data: { topic_key: 'leadFloor', seq: 1, role: 'agent', status: 'running', job_id: '8801', body: '仍在运行', started_at: liveStarted },
        },
        // 专项历史第 2 页应取到的中间轮次（晚于 liveStarted、早于首屏）
        doneTurn('leadFloor:2', 'leadFloor', 2, tBase + 10),
        doneTurn('tFloor:1', 'tFloor', 1, tBase + 20, { relayed_at: tBase + 20 }),
        // 专项首屏（limit=2）应取到的最新 2 条
        doneTurn('leadFloor:3', 'leadFloor', 3, tBase + 30),
        doneTurn('tFloor:2', 'tFloor', 2, tBase + 40, { relayed_at: tBase + 40 }),
        // 大厅额外最新 4 条（limit=3 时，bk:9803..9801 进首屏，bk:9800 与 tFloor:2/leadFloor:3 进第 2 页）
        doneTurn('bk:9800', 'bk', 9800, tBase + 50),
        doneTurn('bk:9801', 'bk', 9801, tBase + 60),
        doneTurn('bk:9802', 'bk', 9802, tBase + 70),
        doneTurn('bk:9803', 'bk', 9803, tBase + 80),
      ],
    },
  });

  try {
    // 2. 大厅首屏 limit=3：保底并入 leadFloor:1，但 floor 必须等于常规窗口最早一条 bk:9801 的时刻（tBase + 60）
    const hall1 = await (await api('/api/room?limit=3', { cookie })).json();
    assert.equal(hall1.has_more, true);
    assert.ok(hall1.turns.some((t) => t.key === 'leadFloor:1' && t.status === 'running'), '首屏应保底并入早开工在跑负责人');
    assert.deepEqual(hall1.turns.filter((t) => t.status !== 'running').map((t) => t.key), ['bk:9803', 'bk:9802', 'bk:9801']);
    assert.equal(hall1.floor, tBase + 60, '大厅首屏 floor 不能被早开工的在跑负责人拉偏到 liveStarted');

    // 按 floor 往回翻第 2 页：中间历史 bk:9800、tFloor:2、leadFloor:3 必须一轮不漏
    const hall2 = await (await api(`/api/room?limit=3&before=${hall1.floor}`, { cookie })).json();
    assert.deepEqual(hall2.turns.map((t) => t.key), ['bk:9800', 'tFloor:2', 'leadFloor:3']);
    assert.equal(hall2.floor, tBase + 30);
    assert.equal(hall2.has_more, true);

    // 3. 专项页首屏 limit=2：保底并入 leadFloor:1，floor 等于常规窗口下界 tBase + 30
    const proj1 = await (await api('/api/room?project=pFloor&limit=2', { cookie })).json();
    assert.equal(proj1.has_more, true);
    assert.ok(proj1.turns.some((t) => t.key === 'leadFloor:1' && t.status === 'running'), '专项首屏应保底并入早开工在跑负责人');
    assert.deepEqual(proj1.turns.filter((t) => t.status !== 'running').map((t) => t.key), ['tFloor:2', 'leadFloor:3']);
    assert.equal(proj1.floor, tBase + 30, '专项首屏 floor 不能被早开工的在跑负责人拉偏');

    // 按 floor 往回翻第 2 页：中间历史 tFloor:1、leadFloor:2 一轮不漏
    const proj2 = await (await api(`/api/room?project=pFloor&limit=2&before=${proj1.floor}`, { cookie })).json();
    assert.deepEqual(proj2.turns.map((t) => t.key), ['tFloor:1', 'leadFloor:2']);
    assert.equal(proj2.floor, tBase + 10);
    assert.equal(proj2.has_more, true);

    // 再翻第 3 页：衔接回 leadFloor:1 并到头
    const proj3 = await (await api(`/api/room?project=pFloor&limit=2&before=${proj2.floor}`, { cookie })).json();
    assert.deepEqual(proj3.turns.map((t) => t.key), ['leadFloor:1']);
    assert.equal(proj3.floor, liveStarted);
    assert.equal(proj3.has_more, false);
  } finally {
    // 收尾：清除在跑状态，避免影响后续测试
    await open('upsert', {
      method: 'POST',
      key: SECOND_KEY,
      body: {
        items: [
          { type: 'topic', key: 'leadFloor', rev: 'tr1-end', ver: V + 1, data: { title: '分页专项 负责人', kind: 'lead', project_key: 'pFloor', state: '做完', last_seq: 10, updated_at: tBase + 120 } },
          { ...doneTurn('leadFloor:1', 'leadFloor', 1, liveStarted + 5, { job_id: '8801' }), ver: V + 1, rev: 'lr1-end' },
        ],
      },
    });
  }
});

test('大厅与专项首屏保底并入早开工 waiting 轮次，且常规分页下界 floor 不被拉偏、往回翻一轮不漏', async () => {
  const cookie = approved.session;
  const tBase = 1850010000;
  const V = 1796520000000000;
  const doneTurn = (key, topic, seq, at, extra = {}) => ({
    type: 'turn',
    key,
    rev: `rw-${key}`,
    ver: V,
    data: { topic_key: topic, seq, role: 'agent', status: 'done', body: key, started_at: at - 1, ended_at: at, ...extra },
  });
  const waitStarted = tBase - 14400;
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: 'pWait', rev: 'pw1', ver: V, data: { title: '等用户专项', status: '在做', lead_topic_key: 'leadWait', updated_at: tBase + 100 } },
        { type: 'topic', key: 'leadWait', rev: 'tw1', ver: V, data: { title: '等用户专项 负责人', kind: 'lead', project_key: 'pWait', state: '等你', last_seq: 10, updated_at: tBase + 100 } },
        { type: 'topic', key: 'tWait', rev: 'tw2', ver: V, data: { title: '等用户子话题', kind: 'topic', project_key: 'pWait', number: 89, state: '空闲', updated_at: tBase + 100 } },
        // 4 小时前进入 waiting 的负责人轮次与管家轮次，会被后续新消息挤出常规首屏窗口
        {
          type: 'turn',
          key: 'leadWait:1',
          rev: 'lw1',
          ver: V,
          data: { topic_key: 'leadWait', seq: 1, role: 'agent', status: 'waiting', job_id: '8901', body: '等你确认方案', started_at: waitStarted, ended_at: 0 },
        },
        {
          type: 'turn',
          key: 'bk:9850',
          rev: 'bw1',
          ver: V,
          data: { topic_key: 'bk', seq: 9850, role: 'agent', status: 'waiting', job_id: '8902', body: '管家等你选择', started_at: waitStarted + 60, ended_at: 0 },
        },
        // 专项历史第 2 页应取到的中间轮次
        doneTurn('leadWait:2', 'leadWait', 2, tBase + 10),
        doneTurn('tWait:1', 'tWait', 1, tBase + 20, { relayed_at: tBase + 20 }),
        // 专项首屏（limit=2）应取到的最新 2 条
        doneTurn('leadWait:3', 'leadWait', 3, tBase + 30),
        doneTurn('tWait:2', 'tWait', 2, tBase + 40, { relayed_at: tBase + 40 }),
        // 大厅额外最新 4 条（limit=3 时，bk:9854..9852 进首屏，bk:9851 与 tWait:2/leadWait:3 进第 2 页）
        doneTurn('bk:9851', 'bk', 9851, tBase + 50),
        doneTurn('bk:9852', 'bk', 9852, tBase + 60),
        doneTurn('bk:9853', 'bk', 9853, tBase + 70),
        doneTurn('bk:9854', 'bk', 9854, tBase + 80),
      ],
    },
  });

  try {
    // 1. 大厅首屏 limit=3：保底并入 leadWait:1 和 bk:9850 两条 waiting 轮次，但 floor 必须等于常规窗口下界 bk:9852（tBase + 60）
    const hall1 = await (await api('/api/room?limit=3', { cookie })).json();
    assert.equal(hall1.has_more, true);
    assert.ok(hall1.turns.some((t) => t.key === 'leadWait:1' && t.status === 'waiting'), '大厅首屏应保底并入早开工的 waiting 负责人轮次');
    assert.ok(hall1.turns.some((t) => t.key === 'bk:9850' && t.status === 'waiting'), '大厅首屏应保底并入早开工的 waiting 管家轮次');
    assert.deepEqual(hall1.turns.filter((t) => t.status !== 'waiting').map((t) => t.key), ['bk:9854', 'bk:9853', 'bk:9852']);
    assert.equal(hall1.floor, tBase + 60, '大厅首屏 floor 不能被保底并入的 waiting 轮次拉偏到 waitStarted');

    // 按 floor 往回翻第 2 页：中间历史 bk:9851、tWait:2、leadWait:3 必须一轮不漏
    const hall2 = await (await api(`/api/room?limit=3&before=${hall1.floor}`, { cookie })).json();
    assert.deepEqual(hall2.turns.map((t) => t.key), ['bk:9851', 'tWait:2', 'leadWait:3']);
    assert.equal(hall2.floor, tBase + 30);
    assert.equal(hall2.has_more, true);

    // 2. 专项页首屏 limit=2：保底并入 leadWait:1（不串入管家 bk:9850），floor 等于常规窗口下界 tBase + 30
    const proj1 = await (await api('/api/room?project=pWait&limit=2', { cookie })).json();
    assert.equal(proj1.has_more, true);
    assert.ok(proj1.turns.some((t) => t.key === 'leadWait:1' && t.status === 'waiting'), '专项首屏应保底并入早开工的 waiting 负责人轮次');
    assert.equal(proj1.turns.some((t) => t.key === 'bk:9850'), false, '专项首屏不应串入非本专项的管家 waiting 轮次');
    assert.deepEqual(proj1.turns.filter((t) => t.status !== 'waiting').map((t) => t.key), ['tWait:2', 'leadWait:3']);
    assert.equal(proj1.floor, tBase + 30, '专项首屏 floor 不能被保底并入的 waiting 轮次拉偏');

    // 按 floor 往回翻第 2、3 页：中间历史与最老 waiting 轮次完整衔接
    const proj2 = await (await api(`/api/room?project=pWait&limit=2&before=${proj1.floor}`, { cookie })).json();
    assert.deepEqual(proj2.turns.map((t) => t.key), ['tWait:1', 'leadWait:2']);
    assert.equal(proj2.floor, tBase + 10);
    assert.equal(proj2.has_more, true);

    const proj3 = await (await api(`/api/room?project=pWait&limit=2&before=${proj2.floor}`, { cookie })).json();
    assert.deepEqual(proj3.turns.map((t) => t.key), ['leadWait:1']);
    assert.equal(proj3.floor, waitStarted);
    assert.equal(proj3.has_more, false);
  } finally {
    await open('upsert', {
      method: 'POST',
      key: SECOND_KEY,
      body: {
        items: [
          { type: 'topic', key: 'leadWait', rev: 'tw1-end', ver: V + 1, data: { title: '等用户专项 负责人', kind: 'lead', project_key: 'pWait', state: '做完', last_seq: 10, updated_at: tBase + 120 } },
          { ...doneTurn('leadWait:1', 'leadWait', 1, waitStarted + 5, { job_id: '8901' }), ver: V + 1, rev: 'lw1-end' },
          { ...doneTurn('bk:9850', 'bk', 9850, waitStarted + 65, { job_id: '8902' }), ver: V + 1, rev: 'bw1-end' },
        ],
      },
    });
  }
});

test('超 64 KiB 正文截断：按 UTF-8 字符边界切分零 U+FFFD 乱码，并温和补闭未闭合代码围栏', async () => {
  const cookie = approved.session;
  const nowS = Math.floor(Date.now() / 1000);
  // 1. 纯中文（3 字节/字）+ 4 字节表情 + 未闭合反引号代码块 + 未闭合波浪线代码块
  const zhBody = 'a' + '汉'.repeat(23000); // 1 + 69000 字节，在 65536 字节边界必切在中文中间
  const emojiBody = 'x' + '🚀'.repeat(17000); // 1 + 68000 字节，在边界必切在 4 字节字符中间
  const fenceBacktickBody = '说明段落\n\n```python\n' + 'print("中文日志行")\n'.repeat(3000) + '```\n';
  const fenceTildeBody = '说明段落\n\n~~~~ts\n' + 'const msg = "测试行";\n'.repeat(3500) + '~~~~\n';

  const up = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 't-clip', rev: 'r1', data: { title: '长正文截断测试', state: '做完', number: 888, updated_at: nowS } },
        { type: 'turn', key: 't-clip:1', rev: 'c1', data: { topic_key: 't-clip', seq: 1, role: 'agent', status: 'done', body: zhBody } },
        { type: 'turn', key: 't-clip:2', rev: 'c2', data: { topic_key: 't-clip', seq: 2, role: 'agent', status: 'done', body: emojiBody } },
        { type: 'turn', key: 't-clip:3', rev: 'c3', data: { topic_key: 't-clip', seq: 3, role: 'agent', status: 'done', body: fenceBacktickBody } },
        { type: 'turn', key: 't-clip:4', rev: 'c4', data: { topic_key: 't-clip', seq: 4, role: 'agent', status: 'done', body: fenceTildeBody } },
      ],
    },
  });
  assert.equal(up.status < 300, true, await up.clone().text());
  const res = await (await api('/api/topics/t-clip/turns', { cookie })).json();
  const bySeq = new Map(res.turns.map((t) => [t.seq, t.body]));

  for (const seq of [1, 2, 3, 4]) {
    const body = bySeq.get(seq);
    assert.ok(body, `seq=${seq} 应存在`);
    assert.equal(body.includes('\uFFFD'), false, `seq=${seq} 不得包含 U+FFFD 乱码`);
    assert.ok(Buffer.byteLength(body, 'utf8') <= 64 * 1024, `seq=${seq} 截断后总字节应 <= 64 KiB`);
    assert.match(body, /已截断/u);
  }
  // 反引号围栏与波浪线围栏均应温和闭合，且截断提示落在围栏之外
  const b3 = bySeq.get(3);
  assert.match(b3, /\n```\n\n…（正文超过 64 KB，已截断）$/u);
  const b4 = bySeq.get(4);
  assert.match(b4, /\n~~~~\n\n…（正文超过 64 KB，已截断）$/u);
});

test('登录后：已登录的浏览器列表标出当前这个', async () => {
  const res = await api('/api/auth/sessions', { cookie: approved.session });
  const { sessions } = await res.json();
  assert.equal(sessions.length, 1);
  assert.equal(sessions[0].current, true);
  assert.equal(sessions[0].browser, 'Chrome');
  assert.equal(sessions[0].os, 'macOS');
  assert.ok(sessions[0].created_at && sessions[0].last_used_at);
  assert.equal('token_hash' in sessions[0], false);
});

test('登录：推 denied 的请求拿不到会话；没批准的重复推送不改状态', async () => {
  const res = await startLogin();
  const { id } = await res.json();
  const loginCookie = cookiePair(cookieOf(res, 'covey_login'));
  assert.equal((await decide(id, 'denied')).status < 300, true);
  const poll = await api(`/api/auth/login-requests/${id}`, { cookie: loginCookie });
  assert.deepEqual(await poll.json(), { state: 'denied' });
  assert.equal(cookieOf(poll, 'covey_session'), null);
  // denied 之后再推 approved 不生效
  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'login', key: id, rev: 'late', data: { decision: 'approved' } }] } });
  const again = await api(`/api/auth/login-requests/${id}`, { cookie: loginCookie });
  assert.deepEqual(await again.json(), { state: 'denied' });
  // 推不合法的 decision 是 400
  const bad = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'login', key: id, rev: 'x', data: { decision: 'maybe' } }] } });
  assert.equal(bad.status, 400);
});

test('频控：同一来源 30 秒内只能发一次（429 + Retry-After）；全局待定最多 5 个', async () => {
  const hdr = { 'x-forwarded-for': '198.51.100.50' };
  const first = await api('/api/auth/login-requests', { method: 'POST', headers: hdr });
  assert.equal(first.status, 200);
  const second = await api('/api/auth/login-requests', { method: 'POST', headers: hdr });
  assert.equal(second.status, 429);
  const retry = Number(second.headers.get('retry-after'));
  assert.ok(retry >= 1 && retry <= 30, `Retry-After ${retry}`);
  // 到这里待定的：上一条（first）+ 再来几个不同来源直到 5 个，第 6 个被拒
  let ok = 1;
  let refused = null;
  for (let i = 0; i < 8 && !refused; i += 1) {
    const r = await startLogin();
    if (r.status === 200) ok += 1;
    else refused = r;
  }
  assert.equal(ok, 5, `待定上限前放行了 ${ok} 个`);
  assert.equal(refused?.status, 429);
  assert.ok(Number(refused.headers.get('retry-after')) >= 1);
});

test('v92 旧标签页：页面取快照带自己的构建时刻，比这一版旧的算进 /sync 应答的 stale_tabs（放在比 /sync 应答整体的用例都晚、登出之前：旧标签页 3 分钟里一直算着）', async () => {
  const cookie = approved.session;
  await api('/api/snapshot', { cookie, headers: { 'x-covey-web-build': String(BUILT) } });  // 这一版的标签页不算
  assert.equal((await (await open('inbox', { key: SECOND_KEY })).json()).stale_tabs, 0);
  await api('/api/snapshot', { cookie, headers: { 'x-covey-web-build': String(BUILT - 60000) } });
  const seen = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.deepEqual([seen.stale_tabs, seen.web_build, seen.web_rev], [1, BUILT, '']);
});

test('登出：logout 只掉当前这个，logout-all 掉全部，会话立刻失效', async () => {
  // 登出后再登录一个新会话，需要一个新的待定名额：把待定的都拒绝掉
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  for (const it of inbox.items.filter((i) => i.kind === 'login')) await decide(it.payload.request_id, 'denied');
  const out1 = await api('/api/auth/logout', { method: 'POST', cookie: approved.session });
  assert.equal(out1.status, 200);
  assert.match(cookieOf(out1, 'covey_session') ?? '', /Max-Age=0/u);
  assert.equal((await api('/api/snapshot', { cookie: approved.session })).status, 401);

  async function login() {
    const r = await startLogin();
    assert.equal(r.status, 200, await r.clone().text());
    const { id } = await r.json();
    const lc = cookiePair(cookieOf(r, 'covey_login'));
    await decide(id, 'approved');
    const p = await api(`/api/auth/login-requests/${id}`, { cookie: lc });
    assert.deepEqual(await p.json(), { state: 'approved' });
    return cookiePair(cookieOf(p, 'covey_session'));
  }
  const a = await login();
  const b = await login();
  assert.equal((await api('/api/snapshot', { cookie: a })).status, 200);
  assert.equal((await api('/api/snapshot', { cookie: b })).status, 200);
  const list = (await (await api('/api/auth/sessions', { cookie: a })).json()).sessions;
  assert.equal(list.length, 2);
  assert.equal(list.filter((s) => s.current).length, 1);
  const all = await api('/api/auth/logout-all', { method: 'POST', cookie: a });
  assert.equal(all.status, 200);
  assert.equal((await api('/api/snapshot', { cookie: a })).status, 401);
  assert.equal((await api('/api/snapshot', { cookie: b })).status, 401);
});

test('页面：没构建前端时 index 是 404 说明，/api 下没有的是 JSON 404', async () => {
  const page = await fetch(`${base}/settings`);
  assert.equal(page.status, 404);
  const missing = await api('/api/nope', { cookie: '' });
  assert.equal(missing.status, 401);
});


// ---------------------------------------------------------------- 公网 HTTPS、健康检查、备份与恢复

/** 走公网 HTTPS 监听：用服务生成的自签证书做 ca */
function pub(path, { method = 'GET', headers = {}, body, cookie = '' } = {}) {
  const ca = readFileSync(join(dir, 'tls', 'cert.pem'));
  return new Promise((ok, fail) => {
    const req = https.request(
      { host: '127.0.0.1', port: pubPort, path, method, ca, headers: { 'user-agent': CHROME_MAC, ...(method !== 'GET' ? { 'x-covey-csrf': '1' } : {}), ...(cookie ? { cookie } : {}), ...headers } },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => ok({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
      },
    );
    req.on('error', fail);
    req.end(body);
  });
}

const backup = (url = base, key = KEY) => fetch(`${url}/openapi/selfhost/backup`, { headers: key ? { authorization: `Bearer ${key}` } : {} });

/** 起一个额外的服务（自己的数据目录、端口），等回环 /healthz 通 */
async function startExtra(root, env = {}) {
  const out = [];
  const { child: c, url } = await launch(
    takePort,
    (port) => ({ ...process.env, COVEY_WEB_PORT: String(port), COVEY_WEB_DB_DIR: join(root, 'db'), COVEY_WEB_KEY_FILE: keyFile, COVEY_WEB_STATIC_DIR: join(root, 'client'), DATABASE_URL: '', NODE_ENV: 'production', ...env }),
    out,
  );
  extra.push(c);
  const stop = () =>
    new Promise((ok) => {
      if (c.exitCode !== null) return ok();
      c.once('exit', () => ok());
      c.kill('SIGTERM');
    });
  return { url, stop, out };
}

test('所有响应都带安全头（回环和公网）', async () => {
  const want = { 'x-frame-options': 'DENY', 'content-security-policy': "frame-ancestors 'none'", 'x-content-type-options': 'nosniff', 'referrer-policy': 'same-origin' };
  for (const r of [await fetch(`${base}/healthz`), await fetch(`${base}/api/me`), await fetch(`${base}/settings`), await fetch(`${base}/openapi/sync/inbox`)]) {
    for (const [k, v] of Object.entries(want)) assert.equal(r.headers.get(k), v, `${r.url} ${k}`);
    assert.equal(r.headers.get('strict-transport-security'), null);
  }
  const p = await pub('/api/me');
  for (const [k, v] of Object.entries(want)) assert.equal(p.headers[k], v, `公网 ${k}`);
});

test('回环 /healthz：不要会话；public 段有指纹、listening=true', async () => {
  const res = await fetch(`${base}/healthz`);
  assert.equal(res.status, 200);
  const h = await res.json();
  assert.equal(h.ok, true);
  assert.equal(h.pid, child.pid);
  assert.equal(h.db, process.env.SELFHOST_TEST_DATABASE_URL ? 'postgres' : 'pglite');
  assert.ok(Math.abs(new Date(h.started_at) - Date.now()) < 120000);
  const cert = new X509Certificate(readFileSync(join(dir, 'tls', 'cert.pem')));
  assert.deepEqual(h.public, {
    host: '127.0.0.1', port: pubPort, names: ['127.0.0.1'], tls: 'self-signed', fingerprint: cert.fingerprint256,
    not_after: new Date(cert.validTo).toISOString(), listening: true, error: '',
  });
  // 大小写换个写法和带斜杠一样
  assert.equal((await fetch(`${base}/HEALTHZ/`)).status, 200);
  const files = readdirSync(join(dir, 'tls')).sort();
  assert.deepEqual(files, ['cert.pem', 'key.pem']);
});

test('回环 /healthz 只给本机直连：经反代来的（带转发头）当没有', async () => {
  for (const h of [{ 'x-forwarded-for': '198.51.100.9' }, { forwarded: 'for=198.51.100.9' }, { 'x-real-ip': '198.51.100.9' }]) {
    const r = await fetch(`${base}/healthz`, { headers: h });
    assert.equal(r.status, 404, JSON.stringify(h));
  }
  assert.equal((await fetch(`${base}/healthz`)).status, 200);
});

test('公网：只有 HTTPS，明文 HTTP 连公网端口失败', async () => {
  const ok = await pub('/api/me');
  assert.equal(ok.status, 401);
  await assert.rejects(
    new Promise((res, rej) => {
      const r = http.get({ host: '127.0.0.1', port: pubPort, path: '/api/me', timeout: 3000 }, (x) => {
        x.resume();
        x.on('end', () => res(x.statusCode));
      });
      r.on('error', rej);
      r.on('timeout', () => r.destroy(new Error('timeout')));
    }),
  );
  // 不信这张证书的客户端连不上（证书是自签的，没有系统信任）
  await assert.rejects(new Promise((res, rej) => https.get({ host: '127.0.0.1', port: pubPort, path: '/' }, res).on('error', rej)), /self[- ]signed|UNABLE_TO|DEPTH_ZERO/iu);
});

test('公网：/openapi 一律 403（有密钥、不分大小写也一样），/healthz 404', async () => {
  for (const p of ['/openapi/sync/inbox', '/OPENAPI/sync/inbox', '/openapi/selfhost/backup', '/Openapi']) {
    const r = await pub(p, { headers: { authorization: `Bearer ${SECOND_KEY}` } });
    assert.equal(r.status, 403, p);
    const nokey = await pub(p);
    assert.equal(nokey.status, 403, `${p} 没密钥`);
  }
  assert.equal((await pub('/openapi/sync/upsert', { method: 'POST', headers: { authorization: `Bearer ${SECOND_KEY}`, 'content-type': 'application/json' }, body: '{"items":[]}' })).status, 403);
  for (const p of ['/healthz', '/HealthZ/']) {
    const r = await pub(p);
    assert.equal(r.status, 404, p);
    assert.doesNotMatch(r.body.toString(), /<html/iu);
  }
});

test('公网：登录 cookie 带 Secure；回环仍不带', async () => {
  const hdr = { 'x-forwarded-for': '198.51.100.77' };
  const r = await pub('/api/auth/login-requests', { method: 'POST', headers: hdr });
  assert.equal(r.status, 200, r.body.toString());
  const c = [].concat(r.headers['set-cookie'] ?? []).find((x) => x.startsWith('covey_login='));
  assert.ok(c);
  assert.match(c, /Secure/u);
  assert.match(c, /HttpOnly/u);
  const { id } = JSON.parse(r.body.toString());
  assert.equal((await decide(id, 'approved')).status < 300, true);
  const poll = await pub(`/api/auth/login-requests/${id}`, { cookie: c.split(';')[0] });
  assert.deepEqual(JSON.parse(poll.body.toString()), { state: 'approved' });
  const sess = [].concat(poll.headers['set-cookie']).find((x) => x.startsWith('covey_session='));
  assert.match(sess, /Secure/u);
  assert.match(sess, /HttpOnly/u);
  // 会话在公网照样能用
  assert.equal((await pub('/api/me', { cookie: sess.split(';')[0] })).status, 200);
});

test('备份：带密钥 200 且是 tar.gz；没密钥或错密钥 401；带转发头 403', { skip: Boolean(process.env.SELFHOST_TEST_DATABASE_URL) }, async () => {
  assert.equal((await backup(base, '')).status, 401);
  assert.equal((await backup(base, 'wrong-key')).status, 401);
  assert.equal((await fetch(`${base}/openapi/selfhost/backup`, { headers: { authorization: `Bearer ${SECOND_KEY}`, 'x-forwarded-for': '198.51.100.7' } })).status, 403);
  assert.equal((await fetch(`${base}/OPENAPI/selfhost/backup`)).status, 401);
  const ok = await backup(base, SECOND_KEY);
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get('content-type'), 'application/gzip');
  const buf = Buffer.from(await ok.arrayBuffer());
  assert.equal(buf.length, Number(ok.headers.get('content-length')));
  assert.ok(gunzipSync(buf).length > 1000);
  const list = spawnSync('tar', ['-tzf', '-'], { input: buf, encoding: 'utf8' });
  assert.equal(list.status, 0, list.stderr);
  assert.match(list.stdout, /^\/?PG_VERSION$/mu);
});

test('备份超过 COVEY_WEB_BACKUP_MAX_BYTES 是 413；.restore 没有完成标记不动它', { skip: Boolean(process.env.SELFHOST_TEST_DATABASE_URL) }, async () => {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-restore-'));
  try {
    mkdirSync(join(root, 'db.restore'));
    writeFileSync(join(root, 'db.restore', 'half'), 'x');
    const s = await startExtra(root, { COVEY_WEB_BACKUP_MAX_BYTES: '100' });
    const big = await backup(s.url, SECOND_KEY);
    assert.equal(big.status, 413);
    assert.equal((await big.json()).error.code, 'TOO_LARGE');
    assert.ok(existsSync(join(root, 'db.restore', 'half')), '没标记的 .restore 原样留着');
    assert.deepEqual(readdirSync(root).filter((n) => n.includes('before-restore')), []);
    assert.match(s.out.join(''), /没有 \.covey-restore-complete/u);
    await s.stop();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('恢复交换：备份解到 db.restore 写上标记，下次启动换上，原库留作 before-restore，数据是备份时的', { skip: Boolean(process.env.SELFHOST_TEST_DATABASE_URL) }, async () => {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-restore-'));
  try {
    const snap = Buffer.from(await (await backup(base, SECOND_KEY)).arrayBuffer());
    // 先起一次空库的服务，让 db/ 存在（里面没有 say-1）
    const first = await startExtra(root);
    const inbox0 = await (await fetch(`${first.url}/openapi/sync/inbox`, { headers: { authorization: `Bearer ${SECOND_KEY}` } })).json();
    assert.equal(inbox0.items.some((i) => i.op_id === 'say-1'), false);
    await first.stop();
    assert.ok(existsSync(join(root, 'db')));
    // 解到 db.restore（成员名带前导 /，tar 会去掉），最后写标记
    mkdirSync(join(root, 'db.restore'));
    const x = spawnSync('tar', ['-xzf', '-', '-C', join(root, 'db.restore')], { input: snap, encoding: 'utf8' });
    assert.equal(x.status, 0, x.stderr);
    writeFileSync(join(root, 'db.restore', '.covey-restore-complete'), '');
    const second = await startExtra(root);
    assert.equal(existsSync(join(root, 'db.restore')), false);
    const aside = readdirSync(root).filter((n) => /^db\.before-restore-\d{8}-\d{6}$/u.test(n));
    assert.equal(aside.length, 1, readdirSync(root).join(','));
    assert.equal(existsSync(join(root, 'db', '.covey-restore-complete')), false);
    const inbox = await (await fetch(`${second.url}/openapi/sync/inbox`, { headers: { authorization: `Bearer ${SECOND_KEY}` } })).json();
    assert.ok(inbox.items.some((i) => i.op_id === 'say-1'), '恢复后应有备份时的 say-1');
    await second.stop();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('证书准备不了：不开公网，回环照常，/healthz 的 public.error 写原因', async () => {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-badtls-'));
  try {
    const port = await takePort();
    const s = await startExtra(root, { COVEY_WEB_PUBLIC_NAMES: '127.0.0.1', COVEY_WEB_PUBLIC_PORT: String(port), COVEY_WEB_PUBLIC_HOST: '127.0.0.1', COVEY_WEB_TLS_CERT: join(root, 'nope-cert.pem'), COVEY_WEB_TLS_KEY: join(root, 'nope-key.pem') });
    const h = await (await fetch(`${s.url}/healthz`)).json();
    assert.equal(h.ok, true);
    assert.equal(h.public.listening, false);
    assert.equal(h.public.tls, 'provided');
    assert.match(h.public.error, /读不了证书/u);
    assert.equal((await fetch(`${s.url}/api/me`)).status, 401);
    assert.equal(await freePort(port), true, '公网端口没被占用');
    assert.match(s.out.join(''), /公网 HTTPS 没开/u);
    await s.stop();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

/** 用给定的 ca 连一次公网监听，返回对方证书的 SHA-256 指纹（大写、冒号分隔，和 /healthz 的写法一样） */
function peerFingerprint(port, ca) {
  return new Promise((ok, fail) => {
    const req = https.request({ host: '127.0.0.1', port, path: '/api/me', ca, agent: false }, (res) => {
      const fp = res.socket.getPeerCertificate().fingerprint256;
      res.resume();
      res.on('end', () => ok(fp));
    });
    req.on('error', fail);
    req.end();
  });
}

test('证书换了（自己的证书续期）：不重启，下次检查就地换上，新连接拿到新证书', async () => {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-renew-'));
  const cli = join(WEB, 'dist-selfhost/server/selfhost/tls-cli.js');
  try {
    const made = ['a', 'b'].map((n, i) => {
      const done = spawnSync(process.execPath, [cli, '--dir', join(root, n), '--names', i ? '127.0.0.1,localhost' : '127.0.0.1'], { encoding: 'utf8' });
      assert.equal(done.status, 0, done.stderr);
      return JSON.parse(done.stdout.trim());
    });
    assert.notEqual(made[0].fingerprint, made[1].fingerprint);
    const own = { cert: join(root, 'own-cert.pem'), key: join(root, 'own-key.pem') };
    writeFileSync(own.cert, readFileSync(made[0].cert));
    writeFileSync(own.key, readFileSync(made[0].key), { mode: 0o600 });
    const port = await takePort();
    const s = await startExtra(root, { COVEY_WEB_PUBLIC_NAMES: '127.0.0.1', COVEY_WEB_PUBLIC_PORT: String(port), COVEY_WEB_PUBLIC_HOST: '127.0.0.1', COVEY_WEB_TLS_CERT: own.cert, COVEY_WEB_TLS_KEY: own.key, COVEY_WEB_TLS_CHECK_SECONDS: '1' });
    try {
      assert.equal(await peerFingerprint(port, readFileSync(made[0].cert)), made[0].fingerprint);
      writeFileSync(own.key, readFileSync(made[1].key), { mode: 0o600 });
      writeFileSync(own.cert, readFileSync(made[1].cert));
      let h = null;
      for (let i = 0; i < 40; i += 1) {
        h = await (await fetch(`${s.url}/healthz`)).json();
        if (h.public.fingerprint === made[1].fingerprint) break;
        await new Promise((r) => setTimeout(r, 250));
      }
      assert.equal(h.public.fingerprint, made[1].fingerprint, '健康口的指纹换成新证书的');
      assert.equal(h.public.listening, true);
      assert.equal(h.public.error, '');
      assert.equal(await peerFingerprint(port, readFileSync(made[1].cert)), made[1].fingerprint, '新连接拿到新证书');
      assert.match(s.out.join(''), /公网证书已换上新的/u);
    } finally {
      await s.stop();
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('500（T1161 D3）：生产环境（妙搭、自托管）不把调用栈和原因回给浏览器，只有 NODE_ENV=development 才带', () => {
  const { GlobalExceptionFilter } = createRequire(import.meta.url)(join(WEB, 'dist-selfhost/server/common/filters/exception.filter.js'));
  const answer = (env) => {
    const saved = process.env.NODE_ENV;
    process.env.NODE_ENV = env;
    try {
      const res = { headersSent: false, status(c) { this.code = c; return this; }, json(b) { this.body = b; return this; } };
      new GlobalExceptionFilter().catch(new Error('boom at /absolute/secret/path.ts', { cause: 'db down' }), { switchToHttp: () => ({ getResponse: () => res }) });
      return res;
    } finally {
      if (saved === undefined) delete process.env.NODE_ENV;
      else process.env.NODE_ENV = saved;
    }
  };
  for (const env of ['production', 'test', '']) {
    const r = answer(env);
    assert.equal(r.code, 500, env);
    assert.equal(r.body.error.message, '服务器内部错误');
    assert.equal('stack' in r.body.error, false, `${env}：不带调用栈`);
    assert.equal('cause' in r.body.error, false, `${env}：不带原因`);
    assert.doesNotMatch(JSON.stringify(r.body), /absolute|boom|db down/u);
  }
  const dev = answer('development');
  assert.match(dev.body.error.stack, /boom/u, '开发环境照旧带调用栈');
  assert.equal(dev.body.error.cause, 'db down');
});

test('老库缺 ver 列与 sync_tombstones 表时：WorkbenchSyncService 写入、裁剪与删除平滑降级不报 500', async () => {
  const req = createRequire(import.meta.url);
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { WorkbenchSyncService } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.sync.service.js'));
  const TS = 'timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP';
  const pg = new PGlite();
  await pg.waitReady;
  try {
    await pg.exec([
      `CREATE TABLE projects (key varchar(128) PRIMARY KEY, title text NOT NULL DEFAULT '', status varchar(16) NOT NULL DEFAULT '在做', rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0, _created_at ${TS}, _updated_at ${TS})`,
      `CREATE TABLE topics (key varchar(128) PRIMARY KEY, project_key varchar(128), number integer, title text NOT NULL DEFAULT '', state varchar(16) NOT NULL DEFAULT '空闲', unseen boolean NOT NULL DEFAULT false, rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0, _created_at ${TS}, _updated_at ${TS})`,
      `CREATE TABLE turns (key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, seq integer NOT NULL DEFAULT 0, role varchar(16) NOT NULL DEFAULT 'agent', status varchar(16) NOT NULL DEFAULT 'done', body text NOT NULL DEFAULT '', rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
      `CREATE TABLE questions (key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, turn_key varchar(160), state varchar(16) NOT NULL DEFAULT 'open', rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
      `CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
      `CREATE TABLE collabs (key varchar(128) PRIMARY KEY, integrator varchar(128) NOT NULL DEFAULT '', state varchar(24) NOT NULL DEFAULT 'open', rev text NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0, _created_at ${TS}, _updated_at ${TS})`,
    ].join(';\n') + ';');
    const dialect = new PgDialect();
    const db = {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    };
    const svc = new WorkbenchSyncService(db);
    const nowS = Math.floor(Date.now() / 1000);
    const first = await svc.upsert({
      items: [
        { type: 'project', key: 'p-leg', rev: 'pr1', ver: 1001, data: { title: '老库专项', status: '在做', updated_at: nowS } },
        { type: 'topic', key: 't-leg', rev: 'tr1', ver: 1001, data: { project_key: 'p-leg', number: 1, title: '老库话题', state: '在做', updated_at: nowS } },
        { type: 'turn', key: 't-leg:1', rev: 'u1', ver: 1001, data: { topic_key: 't-leg', seq: 1, role: 'agent', status: 'done', body: '第一轮' } },
        { type: 'turn', key: 't-leg:2', rev: 'u2', ver: 1001, data: { topic_key: 't-leg', seq: 2, role: 'agent', status: 'done', body: '待裁剪' } },
        { type: 'question', key: 'q-leg', rev: 'qr1', ver: 1001, data: { topic_key: 't-leg', turn_key: 't-leg:1', state: 'open', questions: [] } },
        { type: 'collab', key: 'c-leg', rev: 'cr1', ver: 1001, data: { integrator: 't-leg', state: 'open', updated_at: nowS } },
      ],
    });
    assert.equal(first.upserted, 6);
    // 降级后仍保持整批写开启，同 rev 跳过
    const dup = await svc.upsert({
      items: [{ type: 'topic', key: 't-leg', rev: 'tr1', ver: 1002, data: { project_key: 'p-leg', number: 1, title: '老库话题', state: '在做', updated_at: nowS } }],
    });
    assert.equal(dup.upserted, 0);
    // trimTurns 与改 rev 更新均平滑降级
    const trim = await svc.upsert({
      items: [{ type: 'topic', key: 't-leg', rev: 'tr2', ver: 1003, data: { project_key: 'p-leg', number: 1, title: '老库话题2', state: '空闲', last_seq: 1, updated_at: nowS + 1 } }],
    });
    assert.equal(trim.upserted, 1);
    assert.equal((await pg.query("SELECT count(*)::int AS n FROM turns WHERE topic_key = 't-leg'")).rows[0].n, 1);
    // 逐条写路径（模拟无 batch）同样平滑降级
    const singleSvc = new WorkbenchSyncService(db);
    singleSvc.noBatch = true;
    const single = await singleSvc.upsert({
      items: [{ type: 'topic', key: 't-leg', rev: 'tr3', ver: 1004, data: { project_key: 'p-leg', number: 1, title: '逐条更新', state: '空闲', updated_at: nowS + 2 } }],
    });
    assert.equal(single.upserted, 1);
    // 删除话题联删 turns/questions，再删 project/collab 均不报 42703
    const del = await svc.upsert({
      deleted: [
        { type: 'topic', key: 't-leg', ver: 1005 },
        { type: 'project', key: 'p-leg', ver: 1005 },
        { type: 'collab', key: 'c-leg', ver: 1005 },
      ],
    });
    assert.equal(del.deleted, 3);
    assert.equal((await pg.query("SELECT count(*)::int AS n FROM turns WHERE topic_key = 't-leg'")).rows[0].n, 0);
    assert.equal((await pg.query("SELECT count(*)::int AS n FROM questions WHERE topic_key = 't-leg'")).rows[0].n, 0);
  } finally {
    await pg.close();
  }
});

test('分享列表轻量化与清理：GET /api/shares 只查摘要列、清理过期占额、POST /api/shares 释放大请求体', async () => {
  const req = createRequire(import.meta.url);
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { WorkbenchSharesService } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.shares.service.js'));
  const { WorkbenchSharesApiController } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.shares.controller.js'));
  const pg = new PGlite();
  await pg.waitReady;
  try {
    await pg.exec(
      "CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP);",
    );
    const dialect = new PgDialect();
    const sqlLog = [];
    const db = {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        sqlLog.push(sql);
        return pg.query(sql, params);
      },
    };
    const svc = new WorkbenchSharesService(db);
    const nowSec = Math.floor(Date.now() / 1000);
    // 先插入 1 条有效分享（含大正文）与 55 条更新更晚的已过期僵尸分享
    const valid = await svc.create({
      title: '有效分享',
      subtitle: 'T42',
      expires_days: 7,
      turns: [{ role: 'agent', who: 'Covey', body: '长'.repeat(20000) }],
    });
    for (let i = 0; i < 55; i += 1) {
      const tok = i.toString(16).padStart(32, '0');
      const expired = {
        token: tok,
        title: `过期分享 ${i}`,
        turns: [{ role: 'agent', who: 'Covey', body: '旧'.repeat(2000) }],
        theme: 'light',
        createdAt: nowSec - 7200,
        expiresAt: nowSec - 60,
      };
      await pg.query(
        'INSERT INTO sync_state(name, value, _updated_at) VALUES ($1, $2::jsonb, now() + interval \'1 second\')',
        [`share:${tok}`, JSON.stringify(expired)],
      );
    }

    sqlLog.length = 0;
    const list = await svc.list();
    // 1. 有效分享不被 55 条过期僵尸挤出 50 条上限
    assert.deepEqual(list.map((x) => x.token), [valid.token]);
    assert.equal(list[0].title, '有效分享');
    assert.equal(list[0].subtitle, 'T42');
    assert.equal(list[0].turns_count, 1);

    // 2. 列表 SELECT 只投影摘要列，不拉整列 value JSONB 进内存
    const selectSql = sqlLog.find((s) => /^\s*select\b/iu.test(s)) || '';
    assert.ok(selectSql, '应执行列表查询 SQL');
    assert.doesNotMatch(selectSql, /\bselect\s+name\s*,\s*value(?!\s*->>?)/iu, `列表查询不得拉取完整 value 列：${selectSql}`);
    assert.match(selectSql, /value->>'title'/iu, `列表查询应只投影标题等摘要列：${selectSql}`);

    // 3. 过期僵尸分享已被实际清理释放存储占额
    const leftCount = (await pg.query("SELECT count(*)::int AS n FROM sync_state WHERE name LIKE 'share:%'")).rows[0].n;
    assert.equal(leftCount, 1);

    // 4. POST /api/shares 控制器在拿到 body 后立即调用 forgetBody(req) 清空大请求体
    const prevOwner = process.env.COVEY_OWNER_USER_ID;
    process.env.COVEY_OWNER_USER_ID = 'owner-test-id';
    try {
      const ctrl = new WorkbenchSharesApiController(svc);
      const bigBody = { title: '控制器测试', expires_days: 7, turns: [{ role: 'owner', who: '我', body: '内容' }] };
      const fakeReq = { userContext: { userId: 'owner-test-id' }, body: bigBody };
      const created = await ctrl.create(fakeReq, bigBody);
      assert.match(created.token, /^[0-9a-f]{32}$/u);
      assert.equal(fakeReq.body, undefined, 'POST /api/shares 必须释放 req.body');
    } finally {
      if (prevOwner === undefined) delete process.env.COVEY_OWNER_USER_ID;
      else process.env.COVEY_OWNER_USER_ID = prevOwner;
    }
  } finally {
    await pg.close();
  }
});


test('插件中心（v80）：GET /api/plugins/index 与 :id 支持 ETag/304；plugin_op 校验、回执 data 与敏感载荷消费即擦/60 秒强擦', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));
  assert.equal(await (await api('/api/plugins/index', { cookie })).text(), '');
  assert.equal((await api('/api/plugins/BAD_ID', { cookie })).status, 400);

  const pushed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        {
          type: 'settings',
          key: 'plugin:index',
          rev: 'plg-idx-1',
          data: {
            v: 80,
            attention_count: 1,
            global_auto_upgrade: true,
            items: [
              {
                id: 'wechat-ilink',
                name: '微信官方 1v1 机器人',
                summary: '微信 1v1 私聊渠道',
                version: '1.2.0',
                source: 'official',
                capabilities: ['channel'],
                enabled: true,
                status: 'needs_setup',
                auth_state: 'signed_out',
                attention: true,
                updated_at: 1796000000,
              },
            ],
            markets: [
              {
                id: 'official',
                name: '官方开源',
                kind: 'official',
                signature: 'verified',
                quarantined: false,
                count: 2,
                synced_at: 1796000000,
              },
            ],
            active_ops: [],
            rev: 'plg-idx-1',
          },
        },
        {
          type: 'settings',
          key: 'plugin:item:wechat-ilink',
          rev: 'plg-item-1',
          data: {
            v: 80,
            id: 'wechat-ilink',
            enabled: true,
            can_toggle: true,
            status: 'needs_setup',
            config_values: { chunk_limit: 3500 },
            secrets: [{ name: 'bot_token', title: 'Bot Token', set: false, required: true }],
            meta: {
              version: '1.2.0',
              publisher: 'Covey',
              source: 'official',
              runtime_kind: 'process',
              capabilities: ['channel'],
              permissions: [{ key: 'net', title: '联网', detail: '访问官方接口' }],
            },
            updates: { can_update: true, auto_upgrade: true, can_rollback: false },
            danger: { can_uninstall: true, has_data_dir: true },
            rev: 'plg-item-1',
          },
        },
      ],
    },
  });
  assert.equal(pushed.status < 300, true, await pushed.clone().text());

  const idxRes = await api('/api/plugins/index', { cookie });
  assert.equal(idxRes.status, 200);
  const idxEtag = idxRes.headers.get('etag');
  assert.ok(idxEtag && idxEtag.startsWith('W/'), `应返回弱 ETag：${idxEtag}`);
  const idxJson = await idxRes.json();
  assert.equal(idxJson.rev, 'plg-idx-1');
  assert.equal(idxJson.data.items[0].id, 'wechat-ilink');
  assert.equal((await api('/api/plugins/index', { cookie, headers: { 'if-none-match': idxEtag } })).status, 304);

  const detRes = await api('/api/plugins/wechat-ilink', { cookie });
  assert.equal(detRes.status, 200);
  const detEtag = detRes.headers.get('etag');
  assert.ok(detEtag && detEtag.startsWith('W/'));
  const detJson = await detRes.json();
  assert.equal(detJson.data.id, 'wechat-ilink');
  assert.equal((await api('/api/plugins/wechat-ilink', { cookie, headers: { 'if-none-match': detEtag } })).status, 304);

  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'plg-bad-1', kind: 'plugin_op', topic_key: 't1', payload: { action: 'catalog_fetch' } } })).status, 400);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'plg-bad-2', kind: 'plugin_op', payload: { action: 'unknown' } } })).status, 400);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'plg-bad-3', kind: 'plugin_op', payload: { action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: '' } } })).status, 400);

  const secOpId = 'plg-sec-1';
  const secPost = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: secOpId, kind: 'plugin_op', payload: { action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'super-secret-token-9f3a' } },
  });
  assert.equal(secPost.status < 300, true, await secPost.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  const secRow = inbox.items.find((x) => x.op_id === secOpId);
  assert.ok(secRow && secRow.kind === 'plugin_op');
  assert.equal(secRow.payload.value, 'super-secret-token-9f3a');

  const secAck = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ seq: secRow.seq, op_id: secOpId, state: 'done', message: '已保存', data: { set: true, hint: '9f3a' } }] },
  });
  assert.equal(secAck.status < 300, true, await secAck.clone().text());
  const secStatus = await (await api(`/api/outbox/${secOpId}`, { cookie })).json();
  assert.equal(secStatus.state, 'done');
  assert.deepEqual(secStatus.data, { set: true, hint: '9f3a' });

  const req = createRequire(import.meta.url);
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { WorkbenchSyncService } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.sync.service.js'));
  const { OutboxStore } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.outbox.js'));
  const pg = new PGlite();
  await pg.waitReady;
  try {
    await pg.exec(
      "CREATE TABLE outbox (seq bigserial PRIMARY KEY, op_id varchar(64) UNIQUE NOT NULL, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128), payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '', _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, acked_at timestamptz(3));"
      + "CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP);",
    );
    const dialect = new PgDialect();
    const db = {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    };
    const syncSvc = new WorkbenchSyncService(db);
    const outboxSvc = new OutboxStore(db);

    await pg.query(
      "INSERT INTO outbox(op_id, kind, payload) VALUES ($1, 'plugin_op', $2::jsonb), ($3, 'plugin_op', $4::jsonb), ($5, 'plugin_op', $6::jsonb)",
      [
        'op-sec', JSON.stringify({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'plain-secret-xyz' }),
        'op-pin', JSON.stringify({ action: 'auth_submit', plugin_id: 'wechat-ilink', session_id: 's1', track_id: 'default', pin: '654321' }),
        'op-qr', JSON.stringify({ action: 'auth_poll', plugin_id: 'wechat-ilink', session_id: 's1' }),
      ],
    );
    await syncSvc.ack({
      results: [
        { op_id: 'op-sec', state: 'done', message: 'ok', data: { set: true, hint: 'xyz0' } },
        { op_id: 'op-pin', state: 'done', message: 'ok', data: { status: 'confirmed' } },
        { op_id: 'op-qr', state: 'done', message: 'ok', data: { session_id: 's1', kind: 'qr', status: 'pending', qr: { size: 3, rows: ['101', '010', '101'] } } },
      ],
    });
    const rows = (await pg.query('SELECT op_id, payload FROM outbox ORDER BY seq')).rows;
    const byId = Object.fromEntries(rows.map((r) => [r.op_id, r.payload]));
    assert.equal(byId['op-sec'].value, undefined, 'secret_set 消费后必须立即擦除明文 value');
    assert.equal(byId['op-sec'].scrubbed, true);
    assert.equal(byId['op-pin'].pin, undefined, 'auth_submit 消费后必须立即擦除明文 pin');
    assert.equal(byId['op-pin'].scrubbed, true);

    const freshQr = await outboxSvc.outboxStatus('op-qr');
    assert.equal(freshQr?.data?.kind, 'qr');
    await pg.query("UPDATE outbox SET acked_at = now() - interval '65 seconds' WHERE op_id = 'op-qr'");
    const expiredQr = await outboxSvc.outboxStatus('op-qr');
    assert.equal(expiredQr?.data, undefined, '超过 60 秒的 auth_poll _data 必须不再回传');

    // v81：工作台与 IM 只读 plugin_op 2 秒同参在途/已完成去重缓存
    const r1 = await outboxSvc.addOutbox({
      op_id: 'im-dedupe-1',
      kind: 'plugin_op',
      payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 20, filter: 'all' },
    });
    const r2 = await outboxSvc.addOutbox({
      op_id: 'im-dedupe-2',
      kind: 'plugin_op',
      payload: { filter: 'all', limit: 20, plugin_id: 'demo-im', action: 'im_chats' },
    });
    assert.equal(r2.op_id, r1.op_id, '2 秒内同参在途读应直接复用 op_id');
    assert.equal(r2.seq, r1.seq);

    const rDiff = await outboxSvc.addOutbox({
      op_id: 'im-dedupe-diff',
      kind: 'plugin_op',
      payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 20, filter: 'group' },
    });
    assert.notEqual(rDiff.op_id, r1.op_id, '不同参数不得误合并');

    await syncSvc.ack({
      results: [{ op_id: 'im-dedupe-1', state: 'done', message: 'ok', data: { chats: [], has_more: false, rev: 'r1' } }],
    });
    const r3 = await outboxSvc.addOutbox({
      op_id: 'im-dedupe-3',
      kind: 'plugin_op',
      payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 20, filter: 'all' },
    });
    assert.equal(r3.op_id, r1.op_id, '2 秒内已完成且带 _data 的同参读应直接复用');

    await pg.query("UPDATE outbox SET acked_at = now() - interval '3 seconds' WHERE op_id = 'im-dedupe-1'");
    const r4 = await outboxSvc.addOutbox({
      op_id: 'im-dedupe-4',
      kind: 'plugin_op',
      payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 20, filter: 'all' },
    });
    assert.equal(r4.op_id, 'im-dedupe-4', '超过 2 秒后应新建读请求');
  } finally {
    await pg.close();
  }
});

test('/api/* 自动 gzip 压缩（端到端真服务）：大 JSON 压缩、弱 ETag 304、小包与图片跳过', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));

  const rawGet = (path, headers = {}) =>
    new Promise((resolveReq, reject) => {
      const u = new URL(path, base);
      const req = http.request(
        {
          hostname: u.hostname,
          port: u.port,
          path: u.pathname + u.search,
          method: 'GET',
          headers: { 'user-agent': CHROME_MAC, cookie, ...headers },
        },
        (res) => {
          const chunks = [];
          res.on('data', (c) => chunks.push(c));
          res.on('end', () => resolveReq({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
        },
      );
      req.on('error', reject);
      req.end();
    });

  // 1. /api/snapshot（大 JSON）带 Accept-Encoding: gzip 触发压缩，不带则明文且有 Vary
  const snapGz = await rawGet('/api/snapshot', { 'accept-encoding': 'gzip' });
  assert.equal(snapGz.status, 200);
  assert.equal(snapGz.headers['content-encoding'], 'gzip');
  assert.match(String(snapGz.headers.vary || ''), /Accept-Encoding/i);
  const snapPlainFromGz = gunzipSync(snapGz.body).toString('utf8');
  assert.ok(snapGz.body.length < Buffer.byteLength(snapPlainFromGz, 'utf8'));
  assert.equal(Array.isArray(JSON.parse(snapPlainFromGz).topics), true);

  const snapRaw = await rawGet('/api/snapshot');
  assert.equal(snapRaw.status, 200);
  assert.equal(snapRaw.headers['content-encoding'], undefined);
  assert.match(String(snapRaw.headers.vary || ''), /Accept-Encoding/i);
  assert.equal(Array.isArray(JSON.parse(snapRaw.body.toString('utf8')).topics), true);

  // 2. /api/plugins/index（带弱 ETag）首次 200 gzip，携带 If-None-Match 命中 304 且无压缩体
  const plgGz = await rawGet('/api/plugins/index', { 'accept-encoding': 'gzip' });
  assert.equal(plgGz.status, 200);
  assert.equal(plgGz.headers['content-encoding'], 'gzip');
  assert.match(String(plgGz.headers.etag || ''), /^W\/"/);
  assert.equal(JSON.parse(gunzipSync(plgGz.body).toString('utf8')).rev, 'plg-idx-1');

  const plg304 = await rawGet('/api/plugins/index', {
    'accept-encoding': 'gzip',
    'if-none-match': String(plgGz.headers.etag),
  });
  assert.equal(plg304.status, 304);
  assert.equal(plg304.headers['content-encoding'], undefined);
  assert.equal(plg304.body.length, 0);
  assert.match(String(plg304.headers.vary || ''), /Accept-Encoding/i);

  // 3. /api/me（< 256B 小响应）跳过 gzip
  const me = await rawGet('/api/me', { 'accept-encoding': 'gzip' });
  assert.equal(me.status, 200);
  assert.equal(me.headers['content-encoding'], undefined);
  assert.ok(me.body.length < 256);

  // 4. /api/images/:id（> 256B 二进制图片）跳过 gzip 并原样返回字节
  const imgBytes = Buffer.alloc(600, 0x42);
  const imgId = '0123456789abcdef0123';
  const upImg = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      id: imgId,
      v: 'full',
      mime: 'image/webp',
      data: imgBytes.toString('base64'),
      w: 16,
      h: 16,
      expires_at: Math.floor(Date.now() / 1000) + 3600,
    },
  });
  assert.equal(upImg.status < 300, true, await upImg.clone().text());
  const imgRes = await rawGet(`/api/images/${imgId}?v=full`, { 'accept-encoding': 'gzip' });
  assert.equal(imgRes.status, 200);
  assert.equal(imgRes.headers['content-encoding'], undefined);
  assert.deepEqual(imgRes.body, imgBytes);
});

test('旁栏笔记（v82）：note_meta 快照透传、note_op 发件校验与瞬态 _data 回执及 outboxOf 过滤', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));

  const topicKey = 'd'.repeat(32);
  const projectKey = 'noteproj1';
  const nowSec = 1765000000;
  const noteMeta = {
    rev: '1234567890abcdef',
    updated_at: nowSec,
    item_count: 2,
    unsent_count: 1,
    feishu: {
      doc_token: 'doxcnNoteApi01',
      doc_url: 'https://example.feishu.cn/docx/doxcnNoteApi01',
      doc_type: 'docx',
      doc_title: '端到端精读笔记',
      last_revision_id: 7,
      synced_at: nowSec - 10,
      pending_append: 1,
    },
  };

  // 1. upsert 写入 topic / project 的 note_meta，完整快照、compact 快照与 /turns 均正确透传
  const up = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: projectKey, rev: 'rp1', data: { title: '笔记专项', status: '在做', updated_at: nowSec, note_meta: noteMeta } },
        { type: 'topic', key: topicKey, rev: 'rt1', data: { title: '笔记话题', state: '做完', number: 88, project_key: projectKey, updated_at: nowSec, note_meta: noteMeta } },
      ],
    },
  });
  assert.equal(up.status < 300, true, await up.clone().text());

  const snapFull = await (await api('/api/snapshot', { cookie })).json();
  const snapCompact = await (await api('/api/snapshot?compact=1', { cookie })).json();
  const turnsRes = await (await api(`/api/topics/${topicKey}/turns`, { cookie })).json();
  assert.deepEqual(snapFull.topics.find((t) => t.key === topicKey)?.note_meta, noteMeta);
  assert.deepEqual(snapCompact.topics.find((t) => t.key === topicKey)?.note_meta, noteMeta);
  assert.deepEqual(snapFull.projects.find((p) => p.key === projectKey)?.note_meta, noteMeta);
  assert.deepEqual(turnsRes.topic.note_meta, noteMeta);

  // 2. note_op 发件校验：非法作用域/超长正文返回 400，合法发件返回 201
  assert.equal(
    (await api('/api/outbox', {
      method: 'POST',
      cookie,
      body: { op_id: 'note-bad-1', kind: 'note_op', topic_key: topicKey, project_key: projectKey, payload: { action: 'fetch', scope: 'topic' } },
    })).status,
    400,
  );
  assert.equal(
    (await api('/api/outbox', {
      method: 'POST',
      cookie,
      body: { op_id: 'note-bad-2', kind: 'note_op', topic_key: topicKey, payload: { action: 'save', scope: 'topic', markdown: 'x'.repeat(200_001) } },
    })).status,
    400,
  );

  const okFetch = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'note-ok-1', kind: 'note_op', topic_key: topicKey, payload: { action: 'fetch', scope: 'topic' } },
  });
  assert.equal(okFetch.status, 201, await okFetch.clone().text());

  // 3. ack 携带 _data 与 K5 items，GET /api/outbox/:opId 返回结构化 NoteOpResult，但 /turns.outbox 不暴露 note_op
  const ackRes = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{
        op_id: 'note-ok-1',
        state: 'done',
        message: '已读取笔记',
        data: {
          action: 'fetch',
          scope: 'topic',
          markdown: '- 摘录 1\n- 摘录 2',
          meta: noteMeta,
          feishu_ready: true,
        },
      }],
    },
  });
  assert.equal(ackRes.status < 300, true, await ackRes.clone().text());

  const st = await (await api('/api/outbox/note-ok-1', { cookie })).json();
  assert.equal(st.state, 'done');
  assert.equal(st.data?.action, 'fetch');
  assert.equal(st.data?.markdown, '- 摘录 1\n- 摘录 2');
  assert.equal(st.data?.feishu_ready, true);
  assert.deepEqual(st.data?.meta, noteMeta);

  const turnsAfter = await (await api(`/api/topics/${topicKey}/turns`, { cookie })).json();
  assert.equal(
    turnsAfter.outbox.some((o) => o.kind === 'note_op'),
    false,
    'note_op 不得污染常规话题 outbox 列表',
  );

  // 4. 直接验证 WorkbenchSyncService.ack 将 note_op:save 与 doc_sync(append_markdown) 压成摘要，不滞留完整 Markdown 正文，并按 TTL 清理旧保存行
  const req = createRequire(import.meta.url);
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { WorkbenchSyncService } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.sync.service.js'));
  const { OutboxStore } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.outbox.js'));
  const pg = new PGlite();
  await pg.waitReady;
  try {
    await pg.exec(
      "CREATE TABLE outbox (seq bigserial PRIMARY KEY, op_id varchar(64) UNIQUE NOT NULL, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128), payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '', _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, acked_at timestamptz(3));"
      + "CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP);",
    );
    const dialect = new PgDialect();
    const db = {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    };
    const syncSvc = new WorkbenchSyncService(db);
    const outboxSvc = new OutboxStore(db);
    const bodyText = '敏感或很长的笔记正文内容\n'.repeat(200);
    const appendText = '追加片段内容\n'.repeat(50);
    // 先插一条 48 小时前已回执且无 _data 的旧 note_op:save 行，用于验证节流清理不会删掉最大 seq
    await pg.query(
      "INSERT INTO outbox(op_id, kind, topic_key, payload, state, message, acked_at) VALUES ($1, 'note_op', $2, $3::jsonb, 'done', 'ok', now() - interval '48 hours')",
      ['note-save-stale', topicKey, JSON.stringify({ action: 'save', scope: 'topic', bytes: 12, compacted: true })],
    );
    await pg.query(
      "INSERT INTO outbox(op_id, kind, topic_key, payload) VALUES ($1, 'note_op', $2, $3::jsonb), ($4, 'note_op', $2, $5::jsonb), ($6, 'note_op', $2, $7::jsonb)",
      [
        'note-save-compact',
        topicKey,
        JSON.stringify({ action: 'save', scope: 'topic', markdown: bodyText, base_rev: 'abcdef0123456789', force: false }),
        'note-sync-compact',
        JSON.stringify({ action: 'doc_sync', scope: 'topic', sync_mode: 'append', append_markdown: appendText }),
        'note-excerpt-compact',
        JSON.stringify({ action: 'doc_append_excerpt', scope: 'topic', excerpt: appendText, source_seq: 3 }),
      ],
    );
    await syncSvc.ack({
      results: [
        { op_id: 'note-save-compact', state: 'done', message: '已保存笔记', data: { action: 'save', scope: 'topic', meta: noteMeta } },
        { op_id: 'note-sync-compact', state: 'done', message: '已追加', data: { action: 'doc_sync', scope: 'topic', meta: noteMeta } },
        { op_id: 'note-excerpt-compact', state: 'done', message: '已追加到飞书文档', data: { action: 'doc_append_excerpt', scope: 'topic' } },
      ],
    });
    // 等待异步清理微任务完成
    await new Promise((resolve) => setTimeout(resolve, 60));
    const rows = (await pg.query("SELECT op_id, payload FROM outbox ORDER BY seq ASC")).rows;
    const byId = Object.fromEntries(rows.map((r) => [r.op_id, r.payload]));
    assert.equal(byId['note-save-stale'], undefined, '超过 24 小时且无 _data 的旧保存行应被清理');
    assert.equal(byId['note-save-compact'].markdown, undefined, '回执后 outbox 不得保留 note_op:save 原文');
    assert.equal(byId['note-save-compact'].compacted, true);
    assert.equal(byId['note-save-compact'].bytes, Buffer.byteLength(bodyText, 'utf8'));
    assert.equal(byId['note-save-compact'].base_rev, 'abcdef0123456789');
    assert.equal(byId['note-sync-compact'].append_markdown, undefined, '回执后 outbox 不得保留 append_markdown 原文');
    assert.equal(byId['note-sync-compact'].compacted, true);
    assert.equal(byId['note-sync-compact'].append_bytes, Buffer.byteLength(appendText, 'utf8'));
    assert.equal(byId['note-excerpt-compact'].excerpt, undefined, '回执后 outbox 不得保留划词摘录原文');
    assert.equal(byId['note-excerpt-compact'].compacted, true);
    assert.equal(byId['note-excerpt-compact'].excerpt_bytes, Buffer.byteLength(appendText, 'utf8'));

    // GET /api/outbox/:opId 仍完整拿到 _data
    const stSave = await outboxSvc.outboxStatus('note-save-compact', 0);
    assert.equal(stSave.state, 'done');
    assert.equal(stSave.data?.meta?.rev, noteMeta.rev);
  } finally {
    await pg.close();
  }
});

test('分房接口与跨端已读水位（v83）：GET /api/room?scope= 三路隔离、PUT /api/room/read 防回退与 /api/snapshot 未读联动', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));

  const nowS = Math.floor(Date.now() / 1000) + 100_000;
  const butlerKey = 'v83_butler_root';
  const leadKey = 'v83_lead_p';
  const projKey = 'v83proj1';
  const indKey = 'e'.repeat(32);

  const up = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'project', key: projKey, rev: 'v83p1', data: { title: '分房专项', status: '在做', lead_topic_key: leadKey, updated_at: nowS } },
        { type: 'topic', key: butlerKey, rev: 'v83b1', data: { kind: 'butler', title: '管家', state: '空闲', updated_at: nowS + 10 } },
        { type: 'topic', key: leadKey, rev: 'v83l1', data: { kind: 'lead', project_key: projKey, title: '分房专项', state: '空闲', updated_at: nowS } },
        { type: 'topic', key: indKey, rev: 'v83i1', data: { kind: 'topic', title: '独立查单', number: 91, state: '做完', updated_at: nowS } },
        {
          type: 'turn', key: `${butlerKey}:1`, rev: 'v83u1',
          data: { topic_key: butlerKey, seq: 1, role: 'agent', status: 'done', body: '纯管家回复', started_at: nowS + 1, ended_at: nowS + 2, home_room: 'butler', turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: nowS + 2 },
        },
        {
          type: 'turn', key: `${leadKey}:1`, rev: 'v83u2',
          data: { topic_key: leadKey, seq: 1, role: 'agent', status: 'done', body: '负责人汇报', started_at: nowS + 3, ended_at: nowS + 4, home_room: `lead:${projKey}`, turn_project_key: projKey, feed_scopes: [`lead:${projKey}`, 'activity'], room_at: nowS + 4, feishu_deduped: true },
        },
        {
          type: 'turn', key: `${indKey}:1`, rev: 'v83u3',
          data: { topic_key: indKey, seq: 1, role: 'agent', status: 'done', body: '独立结论', started_at: nowS + 5, ended_at: nowS + 6, home_room: `topic:${indKey}`, turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: nowS + 6 },
        },
      ],
    },
  });
  assert.equal(up.status < 300, true, await up.clone().text());

  // 1. 非法 scope / role 返回 400
  assert.equal((await api('/api/room?scope=invalid', { cookie })).status, 400);
  assert.equal((await api('/api/room?scope=lead', { cookie })).status, 400);
  assert.equal((await api('/api/room?scope=activity&role=oops', { cookie })).status, 400);

  // 2. 三路分房严格隔离
  const bRoom = await (await api('/api/room?scope=butler&limit=20', { cookie })).json();
  const bKeys = new Set(bRoom.turns.map((u) => u.key));
  assert.equal(bKeys.has(`${butlerKey}:1`), true);
  assert.equal(bKeys.has(`${indKey}:1`), true);
  assert.equal(bKeys.has(`${leadKey}:1`), false);

  const lRoom = await (await api(`/api/room?scope=lead&project=${projKey}&limit=20`, { cookie })).json();
  assert.deepEqual(lRoom.turns.map((u) => u.key), [`${leadKey}:1`]);
  assert.equal(lRoom.turns[0]?.feishu_deduped, true);

  const actLead = await (await api('/api/room?scope=activity&role=lead&limit=20', { cookie })).json();
  assert.equal(actLead.turns.some((u) => u.key === `${leadKey}:1`), true);
  assert.equal(actLead.turns.some((u) => u.key === `${butlerKey}:1`), false);

  // 3. PUT /api/room/read 未登录 401、缺 CSRF 403、非法 room_key 400、合法单条与批量单调防回退
  assert.equal((await api('/api/room/read', { method: 'PUT', body: { room_key: 'butler', turn_key: '', read_at: nowS } })).status, 401);
  assert.equal((await fetch(`${base}/api/room/read`, {
    method: 'PUT',
    headers: { cookie, 'content-type': 'application/json' },
    body: JSON.stringify({ room_key: 'butler', turn_key: '', read_at: nowS }),
  })).status, 403);
  assert.equal((await api('/api/room/read', { method: 'PUT', cookie, body: { room_key: 'bad', turn_key: '', read_at: nowS } })).status, 400);

  const initRead = await api('/api/room/read', {
    method: 'PUT',
    cookie,
    body: {
      items: [
        { room_key: 'butler', turn_key: '', read_at: nowS },
        { room_key: `lead:${projKey}`, turn_key: '', read_at: nowS },
        { room_key: 'activity', turn_key: '', read_at: nowS },
      ],
    },
  });
  assert.equal(initRead.status, 200, await initRead.clone().text());

  const snap1 = await (await api('/api/snapshot?compact=1', { cookie })).json();
  assert.equal(snap1.room_reads?.butler?.at, nowS);
  assert.equal(snap1.room_unread?.butler, 2);
  assert.equal(snap1.room_unread?.[`lead:${projKey}`], 1);

  // 标纯管家已读到最新那条（页面标已读时 read_at 就是那条的 room_at）：纯管家归零，全部动态同步扣除这两条；旧水位写回不回退。
  // 不能写成比它晚的时刻：服务端把水位夹在“库里现在 + 60 秒”和全库最新 room_at 里大的那个以内，这里的 nowS 在未来，
  // 写 nowS + 10 能不能原样写进去，就看前面别的用例有没有留下更晚的轮次
  const markButler = await api('/api/room/read', {
    method: 'PUT',
    cookie,
    body: { room_key: 'butler', turn_key: `${indKey}:1`, read_at: nowS + 6 },
  });
  assert.equal(markButler.status, 200);
  assert.deepEqual(await markButler.json(), { room_key: 'butler', turn_key: `${indKey}:1`, read_at: nowS + 6 });

  const regressed = await api('/api/room/read', {
    method: 'PUT',
    cookie,
    body: { room_key: 'butler', turn_key: `${butlerKey}:1`, read_at: nowS + 2 },
  });
  assert.equal(regressed.status, 200);
  assert.deepEqual(await regressed.json(), { room_key: 'butler', turn_key: `${indKey}:1`, read_at: nowS + 6 });

  const snap2 = await (await api('/api/snapshot?compact=1', { cookie })).json();
  assert.equal(snap2.room_unread?.butler, 0);
  assert.equal(snap2.room_unread?.[`lead:${projKey}`], 1);
  const bRoomAfter = await (await api('/api/room?scope=butler&limit=10', { cookie })).json();
  assert.deepEqual(bRoomAfter.room_read, { key: `${indKey}:1`, at: nowS + 6 });
});

test('数据约定 v87：OpenAPI 分片传文件、/api/uploads/:id/download 安全下载头与 plugin_op im_send 校验附件存在', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));
  const payloadBytes = Buffer.from('%PDF-1.4\nv87 chat attachment sample\n', 'utf8');

  // 1. Bridge 侧走 POST /openapi/sync/upload -> /part -> /done 写入既有 uploads 表
  const startedRes = await open('upload', {
    method: 'POST',
    key: SECOND_KEY,
    body: { name: '架构说明.pdf', mime: 'application/pdf', size: payloadBytes.length },
  });
  assert.equal(startedRes.status < 300, true, await startedRes.clone().text());
  const started = await startedRes.json();
  assert.match(started.id, /^[0-9a-f]{16,64}$/u);
  assert.equal(started.parts, 1);

  const partRes = await open(`upload/part?id=${started.id}`, {
    method: 'POST',
    key: SECOND_KEY,
    body: { id: started.id, n: 0, data: payloadBytes.toString('base64') },
  });
  assert.equal(partRes.status < 300, true, await partRes.clone().text());

  const doneRes = await open(`upload/done?id=${started.id}`, {
    method: 'POST',
    key: SECOND_KEY,
    body: { id: started.id },
  });
  assert.equal(doneRes.status < 300, true, await doneRes.clone().text());
  const done = await doneRes.json();
  assert.equal(done.id, started.id);
  assert.equal(done.size, payloadBytes.length);

  // 2. 浏览器安全下载：未登录 401，登录后返回原字节并强制附带 attachment / nosniff / sandbox CSP
  assert.equal((await api(`/api/uploads/${started.id}/download`)).status, 401);
  const dlRes = await api(`/api/uploads/${started.id}/download`, { cookie });
  assert.equal(dlRes.status, 200);
  assert.equal(dlRes.headers.get('x-content-type-options'), 'nosniff');
  assert.match(dlRes.headers.get('content-disposition') ?? '', /^attachment;/u);
  assert.match(dlRes.headers.get('content-security-policy') ?? '', /sandbox/u);
  assert.equal(dlRes.headers.get('content-type'), 'application/octet-stream');
  const gotBuf = Buffer.from(await dlRes.arrayBuffer());
  assert.deepEqual(gotBuf, payloadBytes);

  // 3. 发件箱 plugin_op im_send 带合法已完结 uploads 文件且正文为空放行；带不存在编号被拒 400
  const okSend = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: {
      op_id: 'v87-im-send-ok',
      kind: 'plugin_op',
      payload: {
        action: 'im_send',
        plugin_id: 'demo-im',
        client_msg_id: 'cvm_0123456789abcdef01234567',
        chat_id: 'c_1',
        text: '',
        files: [{ id: started.id, name: '架构说明.pdf', mime: 'application/pdf', size: payloadBytes.length }],
      },
    },
  });
  assert.equal(okSend.status < 300, true, await okSend.clone().text());

  const badSend = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: {
      op_id: 'v87-im-send-missing-file',
      kind: 'plugin_op',
      payload: {
        action: 'im_send',
        plugin_id: 'demo-im',
        client_msg_id: 'cvm_0123456789abcdef01234568',
        chat_id: 'c_1',
        text: '',
        files: [{ id: 'f'.repeat(24), name: 'ghost.pdf', mime: 'application/pdf', size: 12 }],
      },
    },
  });
  assert.equal(badSend.status, 400);
});

test('数据约定 v93：语音视频带 inline=1 在页面里直接播放，单段 Range 回 206、不可满足回 416；别的类型和不带 inline 照旧按附件下载', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));
  const upload = async (name, mime, bytes) => {
    const started = await (await open('upload', { method: 'POST', key: SECOND_KEY, body: { name, mime, size: bytes.length } })).json();
    const part = await open(`upload/part?id=${started.id}`, { method: 'POST', key: SECOND_KEY, body: { id: started.id, n: 0, data: bytes.toString('base64') } });
    assert.equal(part.status < 300, true, await part.clone().text());
    const done = await open(`upload/done?id=${started.id}`, { method: 'POST', key: SECOND_KEY, body: { id: started.id } });
    assert.equal(done.status < 300, true, await done.clone().text());
    return started.id;
  };
  const get = (path, range) => api(path, { cookie, headers: range ? { range } : {} });
  const voice = Buffer.from('OggS v93 voice sample 0123456789abcdef', 'utf8');
  const size = voice.length;
  const id = await upload('语音.ogg', 'audio/ogg; codecs=opus', voice);
  const inline = `/api/uploads/${id}/download?inline=1`;

  // 1. 内联全量：规范化后的类型、inline、Accept-Ranges，安全头照旧
  const full = await get(inline);
  assert.equal(full.status, 200);
  assert.equal(full.headers.get('content-type'), 'audio/ogg');
  assert.equal(full.headers.get('content-disposition'), `inline; filename="__.ogg"; filename*=UTF-8''${encodeURIComponent('语音.ogg')}`);
  assert.equal(full.headers.get('accept-ranges'), 'bytes');
  assert.equal(full.headers.get('x-content-type-options'), 'nosniff');
  assert.equal(full.headers.get('content-security-policy'), "default-src 'none'; sandbox");
  assert.equal(full.headers.get('cache-control'), 'private, max-age=3600, no-transform');
  assert.equal(full.headers.get('content-length'), String(size));
  assert.deepEqual(Buffer.from(await full.arrayBuffer()), voice);

  // 2. 单段三种写法回 206，只给那一段
  for (const [range, start, end] of [['bytes=2-5', 2, 5], [`bytes=${size - 4}-`, size - 4, size - 1], ['bytes=-6', size - 6, size - 1], ['bytes=0-99999', 0, size - 1]]) {
    const r = await get(inline, range);
    assert.equal(r.status, 206, range);
    assert.equal(r.headers.get('content-range'), `bytes ${start}-${end}/${size}`, range);
    assert.equal(r.headers.get('content-length'), String(end - start + 1), range);
    assert.equal(r.headers.get('content-type'), 'audio/ogg');
    assert.match(r.headers.get('content-disposition') ?? '', /^inline;/u);
    assert.deepEqual(Buffer.from(await r.arrayBuffer()), voice.subarray(start, end + 1), range);
  }

  // 3. 多段：忽略 Range 回 200 全量
  const multi = await get(inline, 'bytes=0-1,4-5');
  assert.equal(multi.status, 200);
  assert.deepEqual(Buffer.from(await multi.arrayBuffer()), voice);

  // 4. 不可满足：416，带 bytes */size
  for (const range of [`bytes=${size}-`, 'bytes=-0', 'bytes=9-3', 'bytes=x-1']) {
    const r = await get(inline, range);
    assert.equal(r.status, 416, range);
    assert.equal(r.headers.get('content-range'), `bytes */${size}`, range);
    await r.arrayBuffer();
  }

  // 5. 不带 inline=1：完全照旧（attachment、octet-stream、不认 Range）
  for (const q of ['', '?inline=0', '?inline=true']) {
    const r = await get(`/api/uploads/${id}/download${q}`, 'bytes=2-5');
    assert.equal(r.status, 200, q);
    assert.equal(r.headers.get('content-type'), 'application/octet-stream', q);
    assert.match(r.headers.get('content-disposition') ?? '', /^attachment;/u);
    assert.equal(r.headers.get('accept-ranges'), null);
    assert.equal(r.headers.get('content-range'), null);
    assert.deepEqual(Buffer.from(await r.arrayBuffer()), voice, q);
  }

  // 6. 不能在页面里播放的类型带 inline=1 也按附件给
  const pdfBytes = Buffer.from('%PDF-1.4 v93 not playable', 'utf8');
  const pdf = await upload('说明.pdf', 'application/pdf', pdfBytes);
  const asFile = await get(`/api/uploads/${pdf}/download?inline=1`, 'bytes=0-1');
  assert.equal(asFile.status, 200);
  assert.equal(asFile.headers.get('content-type'), 'application/octet-stream');
  assert.match(asFile.headers.get('content-disposition') ?? '', /^attachment;/u);
  assert.deepEqual(Buffer.from(await asFile.arrayBuffer()), pdfBytes);
  assert.equal((await api(inline)).status, 401, '没登录照旧 401');
});

test('数据约定 v93（im_assist）：发件校验、回执结果过滤，回执后发件行只留 mode 和条数，只读旧行 15 分钟后删掉', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));
  const messages = [{ sender: ' 林屿 ', text: '周三能上线吗？', at: 1765400000, msg_id: 'm1' }, { sender: '我', text: '可以', is_self: true }];
  const post = (body) => api('/api/outbox', { method: 'POST', cookie, body });

  // 1. 发件校验：带 topic_key、摘要带 intent 的不收；合法的收下，Covey 取到的是理过的 payload
  assert.equal((await post({ op_id: 'assist-bad-1', kind: 'im_assist', topic_key: 'a'.repeat(32), payload: { mode: 'summary', messages } })).status, 400);
  assert.equal((await post({ op_id: 'assist-bad-2', kind: 'im_assist', payload: { mode: 'summary', messages, intent: '概括' } })).status, 400);
  const before = (await (await open('inbox?after=999999999', { key: SECOND_KEY })).json()).max_seq;
  const okRes = await post({ op_id: 'assist-ok-1', kind: 'im_assist', payload: { mode: 'summary', messages, chat_title: '发布群', chat_kind: 'group' } });
  assert.equal(okRes.status, 201, await okRes.clone().text());
  const inbox = await (await open(`inbox?after=${before}`, { key: SECOND_KEY })).json();
  const got = inbox.items.find((i) => i.op_id === 'assist-ok-1');
  assert.ok(got, JSON.stringify(inbox).slice(0, 300));
  assert.equal(got.kind, 'im_assist');
  assert.deepEqual(got.payload.messages[0], { sender: '林屿', text: '周三能上线吗？', at: 1765400000, msg_id: 'm1' });

  // 2. 回执：data 只留认得的字段（via 丢掉）；形状不对的改成 failed 并说明
  const ack = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ op_id: 'assist-ok-1', state: 'done', message: '', kind: 'im_assist', data: { ok: true, mode: 'summary', text: '- 周三上线', via: 'Codex', ms: 1500, used: 2 } }] },
  });
  assert.equal(ack.status < 300, true, await ack.clone().text());
  const st = await (await api('/api/outbox/assist-ok-1', { cookie })).json();
  assert.equal(st.state, 'done');
  assert.deepEqual(st.data, { ok: true, mode: 'summary', text: '- 周三上线', ms: 1500, used: 2 });
  assert.equal((await post({ op_id: 'assist-ok-2', kind: 'im_assist', payload: { mode: 'draft', messages, intent: '委婉推迟' } })).status, 201);
  // 旧 Covey 不带 kind 时服务端自己查库认出 im_assist
  await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'assist-ok-2', state: 'done', message: '', data: { ok: true, mode: 'draft' } }] } });
  const st2 = await (await api('/api/outbox/assist-ok-2', { cookie })).json();
  assert.equal(st2.state, 'failed');
  assert.match(st2.message, /格式不对/u);
  assert.equal(st2.data, undefined);

  // 3. 直接对库验证：回执后 payload 只剩 mode、message_count（外加给页面取的 _data），超过 15 分钟的只读旧行删掉、写操作的行留着
  const req = createRequire(import.meta.url);
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { WorkbenchSyncService } = req(join(WEB, 'dist-selfhost/server/modules/workbench/workbench.sync.service.js'));
  const pg = new PGlite();
  await pg.waitReady;
  try {
    await pg.exec(
      "CREATE TABLE outbox (seq bigserial PRIMARY KEY, op_id varchar(64) UNIQUE NOT NULL, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128), payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '', _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, acked_at timestamptz(3));"
      + "CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP, _updated_at timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP);",
    );
    const dialect = new PgDialect();
    const db = {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    };
    const syncSvc = new WorkbenchSyncService(db);
    const stale = "INSERT INTO outbox(op_id, kind, payload, state, message, acked_at) VALUES ($1, $2, $3::jsonb, 'done', '', now() - interval '20 minutes')";
    await pg.query(stale, ['assist-stale', 'im_assist', JSON.stringify({ mode: 'summary', message_count: 3 })]);
    await pg.query(stale, ['send-stale', 'plugin_op', JSON.stringify({ action: 'im_send', plugin_id: 'demo-im', chat_id: 'c_1', text: 'hi' })]);
    await pg.query(
      "INSERT INTO outbox(op_id, kind, payload) VALUES ($1, 'im_assist', $2::jsonb), ($3, 'im_assist', $4::jsonb)",
      ['assist-db-1', JSON.stringify({ mode: 'summary', messages }), 'assist-db-2', JSON.stringify({ mode: 'draft', messages: messages.slice(0, 1), intent: '推迟' })],
    );
    await syncSvc.ack({
      results: [
        { op_id: 'assist-db-1', state: 'done', message: '', kind: 'im_assist', data: { ok: true, mode: 'summary', text: '要点', via: 'Codex' } },
        { op_id: 'assist-db-2', state: 'failed', message: '辅助模型没答出来', kind: 'im_assist' },
      ],
    });
    await new Promise((resolve) => setTimeout(resolve, 60));
    const rows = (await pg.query('SELECT op_id, payload FROM outbox ORDER BY seq ASC')).rows;
    const byId = Object.fromEntries(rows.map((r) => [r.op_id, r.payload]));
    assert.equal(byId['assist-stale'], undefined, '超过 15 分钟、_data 已清的 im_assist 旧行删掉');
    assert.ok(byId['send-stale'], '写操作的发件行不删');
    assert.deepEqual(byId['assist-db-1'], { mode: 'summary', message_count: 2, _data: { ok: true, mode: 'summary', text: '要点' } });
    assert.deepEqual(byId['assist-db-2'], { mode: 'draft', message_count: 1 }, '没带结果的回执也不留聊天原文和意图');
  } finally {
    await pg.close();
  }
});

test('免飞书模式暴露 GET /api/auth/mode 与一次性 GET /pair?token=... 兑换重定向闭环', async () => {
  const { createHash } = await import('node:crypto');
  const sha256 = (s) => createHash('sha256').update(s, 'utf8').digest('hex');

  // 1. /api/auth/mode 未登录可访问，按 settings.feishu_enabled 返回当前是否启用飞书机器人
  const m0 = await fetch(`${base}/api/auth/mode`);
  assert.equal(m0.status, 200);
  assert.deepEqual(await m0.json(), { feishu_enabled: true });

  const upOff = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [{
        type: 'settings',
        key: 'settings',
        rev: 'auth-mode-off-1',
        ver: 900001,
        data: { tabs: [], feishu: '', feishu_enabled: false },
      }],
    },
  });
  assert.equal(upOff.status < 300, true, await upOff.clone().text());
  const mOff = await fetch(`${base}/api/auth/mode`);
  assert.equal(mOff.status, 200);
  assert.deepEqual(await mOff.json(), { feishu_enabled: false });

  // 2. /pair 缺 token、无效 token、过期 token 均 302 跳回带 pair_error 的首页且不发会话 cookie
  const noTok = await fetch(`${base}/pair`, { redirect: 'manual' });
  assert.equal(noTok.status, 302);
  assert.equal(noTok.headers.get('location'), '/?pair_error=missing');
  assert.equal(cookieOf(noTok, 'covey_session'), null);

  const pairPath = join(dir, 'harness-local', 'web', 'pair-login.json');
  mkdirSync(join(dir, 'harness-local', 'web'), { recursive: true });
  const expiredToken = 'expired-pair-token-test-9999';
  writeFileSync(pairPath, JSON.stringify({
    schema_version: 1,
    kind: 'web_pair',
    sha256: sha256(expiredToken),
    issued_at: Date.now() / 1000 - 7200,
    expires_at: Date.now() / 1000 - 10,
    used_at: null,
  }), { mode: 0o600 });

  const expRes = await fetch(`${base}/pair?token=${encodeURIComponent(expiredToken)}`, { redirect: 'manual' });
  assert.equal(expRes.status, 302);
  assert.equal(expRes.headers.get('location'), '/?pair_error=expired');
  assert.equal(cookieOf(expRes, 'covey_session'), null);

  const badRes = await fetch(`${base}/pair?token=definitely-wrong-token`, { redirect: 'manual' });
  assert.equal(badRes.status, 302);
  assert.equal(badRes.headers.get('location'), '/?pair_error=invalid');
  assert.equal(cookieOf(badRes, 'covey_session'), null);

  // 3. 合法一次性 token 兑换成功：写 HttpOnly 会话 cookie 并 302 跳 /，带该 cookie 可直调 /api/me；二次重放返回 used
  const validToken = 'valid-pair-token-test-20261209';
  writeFileSync(pairPath, JSON.stringify({
    schema_version: 1,
    kind: 'web_pair',
    sha256: sha256(validToken),
    issued_at: Date.now() / 1000,
    expires_at: Date.now() / 1000 + 3600,
    used_at: null,
  }), { mode: 0o600 });

  const okRes = await fetch(`${base}/pair?token=${encodeURIComponent(validToken)}`, {
    redirect: 'manual',
    headers: { 'user-agent': CHROME_MAC },
  });
  assert.equal(okRes.status, 302);
  assert.equal(okRes.headers.get('location'), '/');
  assert.equal(okRes.headers.get('referrer-policy'), 'no-referrer');
  const pairCookie = cookieOf(okRes, 'covey_session');
  assert.ok(pairCookie, '有效 /pair 令牌必须下发 covey_session cookie');
  const meRes = await api('/api/me', { cookie: cookiePair(pairCookie) });
  assert.equal(meRes.status, 200);

  const replayRes = await fetch(`${base}/pair?token=${encodeURIComponent(validToken)}`, { redirect: 'manual' });
  assert.equal(replayRes.status, 302);
  assert.equal(replayRes.headers.get('location'), '/?pair_error=used');
  assert.equal(cookieOf(replayRes, 'covey_session'), null);

  // 恢复飞书启用态，不污染后续测试
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [{
        type: 'settings',
        key: 'settings',
        rev: 'auth-mode-on-2',
        ver: 900002,
        data: { tabs: [], feishu: 'https://applink.feishu.cn/client/bot/open?appId=cli_x', feishu_enabled: true },
      }],
    },
  });
  const mOn = await fetch(`${base}/api/auth/mode`);
  assert.deepEqual(await mOn.json(), { feishu_enabled: true });
});

test('插件提速接口：/openapi/sync/images/have 支持 v=thumb 查重，/api/plugins/dirty 实时唤醒且不被 :id 路由吞掉', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));

  // 1) 单传 thumb 头像图：v=thumb 查重命中、默认查重不命中、/api/images/:id?v=full 自动回退到 thumb
  const avatarId = 'e1e2e3e4e5e6e7e8e9eaebecedeeef01';
  const tinyWebp = Buffer.from('RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00', 'binary');
  const upThumb = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      id: avatarId,
      v: 'thumb',
      mime: 'image/webp',
      w: 96,
      h: 96,
      data: tinyWebp.toString('base64'),
      expires_at: Math.floor(Date.now() / 1000) + 3600,
    },
  });
  assert.equal(upThumb.status < 300, true, await upThumb.clone().text());

  const haveThumb = await open('images/have', {
    method: 'POST',
    key: SECOND_KEY,
    body: { ids: [avatarId], v: 'thumb' },
  });
  assert.equal(haveThumb.status < 300, true);
  assert.deepEqual((await haveThumb.json()).have, [avatarId]);

  const haveBoth = await open('images/have', {
    method: 'POST',
    key: SECOND_KEY,
    body: { ids: [avatarId] },
  });
  assert.equal(haveBoth.status < 300, true);
  assert.deepEqual((await haveBoth.json()).have, []);

  // v91：查重带 expires_at 时已有的顺手延期，响应带 extended；没有的照旧不在 have 里
  const haveExtend = await open('images/have', {
    method: 'POST',
    key: SECOND_KEY,
    body: { ids: [avatarId, 'f'.repeat(32)], v: 'thumb', expires_at: Math.floor(Date.now() / 1000) + 7 * 86400 },
  });
  assert.equal(haveExtend.status < 300, true);
  const extended = await haveExtend.json();
  assert.deepEqual([extended.have, extended.extended], [[avatarId], true]);

  const imgRes = await api(`/api/images/${avatarId}?v=full`, { cookie });
  assert.equal(imgRes.status, 200);
  assert.deepEqual(Buffer.from(await imgRes.arrayBuffer()), tinyWebp);

  // 2) /api/plugins/dirty 未登录 401，登录后不带 since 立刻回，带 since 挂等并在 plugin:index 更新时毫秒唤醒
  assert.equal((await api('/api/plugins/dirty')).status, 401);
  const pushIndex = (dirtyRev, ver) => open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [{
        type: 'settings',
        key: 'plugin:index',
        rev: `dirty-test-${dirtyRev}`,
        ver,
        data: {
          schema_version: 1,
          items: [{
            id: 'demo-im',
            name: '消息示例',
            workbench: [{ entry_id: 'messages', kind: 'im_chat', dirty_rev: dirtyRev }],
          }],
        },
      }],
    },
  });
  assert.equal((await pushIndex(11, 910001)).status < 300, true);
  const firstDirty = await api('/api/plugins/dirty', { cookie });
  assert.equal(firstDirty.status, 200);
  assert.equal(firstDirty.headers.get('cache-control'), 'no-store');
  const d1 = await firstDirty.json();
  assert.equal(d1.rev, 'd:demo-im/messages=11');
  assert.equal(d1.dirty_revs['demo-im/messages'], 11);

  const t0 = Date.now();
  const waitReq = api(`/api/plugins/dirty?wait=10&since=${encodeURIComponent(d1.rev)}`, { cookie });
  await new Promise((r) => setTimeout(r, 150));
  assert.equal((await pushIndex(12, 910002)).status < 300, true);
  const wokeRes = await waitReq;
  assert.equal(wokeRes.status, 200);
  const d2 = await wokeRes.json();
  assert.ok(Date.now() - t0 < 3000, '应由 plugin:index 写入触发唤醒而非等满 10 秒');
  assert.equal(d2.changed, true);
  assert.equal(d2.waited, true);
  assert.equal(d2.rev, 'd:demo-im/messages=12');

  // 3) im_search 动作能经 /api/outbox 校验放行
  const okSearch = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: {
      op_id: 'im-search-e2e-1',
      kind: 'plugin_op',
      payload: { action: 'im_search', plugin_id: 'demo-im', query: '联调', limit: 20, include_remote: true },
    },
  });
  assert.equal(okSearch.status < 300, true, await okSearch.clone().text());
});

test('包 A 性能优化端到端：精简快照剥离专项大字段、辅助接口 ETag/304、大厅折叠步骤直查与自托管静态 .br 压缩', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  assert.equal(polled.status, 200);
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));
  const now = Math.floor(Date.now() / 1000) + 50000;
  const V = 1796600000000000;
  const steps = Array.from({ length: 6 }, (_, i) => ({
    id: `ps-${i}`,
    kind: i % 2 === 0 ? 'think' : 'tool',
    label: `步骤 ${i}`,
    started_at: now + i,
    ended_at: now + i + 1,
    status: 'done',
  }));
  const notes = [{ id: 'pn-1', at: now + 1, text: '进展记录 1' }];

  const up = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        {
          type: 'project',
          key: 'pPackA',
          rev: 'pa-p1',
          ver: V,
          data: {
            title: '包A专项',
            goal: '验证瘦身与按需加载',
            status: '在做',
            updated_at: now,
            checklist: [{ id: 'c1', criterion: '达标', topic: '', needs: [], evidence: '', gap: '', state: 'open', at: now }],
            milestones: [{ id: 'm1', at: now, kind: 'milestone', text: '里程碑' }],
            decisions: [{ id: 'd1', at: now, kind: 'note', text: '决定' }],
            actions: [{ id: 'a1', title: '动作', note: '推进中', items: ['c1'], topics: [], state: 'open', at: now }],
            topic_keys: ['tPackA'],
            background: '背景文本内容',
            gaps: [{ id: 'g1', thread: 'tPackA', text: '缺口', at: now }],
          },
        },
        {
          type: 'turn',
          key: 'bk:pack-a-done',
          rev: 'pa-t1',
          ver: V,
          data: {
            topic_key: 'bk',
            seq: 99910,
            role: 'agent',
            status: 'done',
            body: '包A已完成轮次',
            job_id: '9910',
            started_at: now + 10,
            ended_at: now + 20,
            room_at: now + 20,
            feed_scopes: ['butler', 'activity'],
            steps,
            total_steps: 6,
            progress_notes: notes,
          },
        },
        { type: 'settings', key: 'settings', rev: 'pa-s1', ver: V, data: { version: 'test-pack-a' } },
        { type: 'settings', key: 'memory', rev: 'pa-s2', ver: V, data: { entries: [] } },
        { type: 'settings', key: 'schedules', rev: 'pa-s5', ver: V, data: { at: now, items: [] } },
        { type: 'settings', key: 'tidy', rev: 'pa-s6', ver: V, data: { proposals: [] } },
        { type: 'settings', key: 'usage', rev: 'pa-s7', ver: V, data: { at: now, history: { days: [{ date: '2026-12-10', tasks: 2, tokens: 1000 }], spans: [], first: '2026-12-10' } } },
      ],
    },
  });
  assert.equal(up.status < 300, true, await up.clone().text());

  // 1) compact=1 快照剥离专项大字段，/api/projects/pPackA 按需返回并支持 ETag/304
  const snap = await (await api('/api/snapshot?pinc=1&compact=1', { cookie })).json();
  const cp = snap.projects.find((p) => p.key === 'pPackA');
  assert.ok(cp);
  assert.equal(cp.checklist, undefined);
  assert.equal(cp.actions, undefined);
  assert.equal(cp.background, undefined);
  assert.equal(cp.gaps, undefined);
  assert.deepEqual(cp.topic_keys, []);

  const projRes = await api('/api/projects/pPackA', { cookie });
  assert.equal(projRes.status, 200);
  const projEtag = projRes.headers.get('etag');
  assert.match(projEtag ?? '', /^W\/"/u);
  const projBody = await projRes.json();
  assert.equal(projBody.checklist?.length, 1);
  assert.equal(projBody.actions?.length, 1);
  assert.equal(projBody.background, '背景文本内容');
  assert.equal((await api('/api/projects/pPackA', { cookie, headers: { 'if-none-match': projEtag } })).status, 304);

  // 2) 辅助只读接口全部支持弱 ETag 与 304
  for (const path of ['/api/settings', '/api/memory', '/api/upgrade', '/api/quota', '/api/schedules', '/api/tidy', '/api/stats', '/api/usage']) {
    const r1 = await api(path, { cookie });
    assert.equal(r1.status, 200, path);
    const etag = r1.headers.get('etag');
    assert.match(etag ?? '', /^W\/"/u, `${path} 必须返回弱 ETag`);
    const r2 = await api(path, { cookie, headers: { 'if-none-match': etag } });
    assert.equal(r2.status, 304, `${path} 带 If-None-Match 必须返回 304`);
  }

  // 3) 大厅已完成轮次折叠 steps/progress_notes 并保留计数，/api/turns/:key/steps 直查补齐且带 ETag/304
  const roomRes = await (await api('/api/room?scope=butler&limit=40', { cookie })).json();
  const dt = roomRes.turns.find((t) => t.key === 'bk:pack-a-done');
  assert.ok(dt);
  assert.equal(dt.steps, undefined);
  assert.equal(dt.progress_notes, undefined);
  assert.equal(dt.steps_count, 6);
  assert.equal(dt.tool_steps, 3);
  assert.equal(dt.think_steps, 3);
  assert.equal(dt.progress_notes_count, 1);

  const stepsRes = await api(`/api/turns/${encodeURIComponent('bk:pack-a-done')}/steps`, { cookie });
  assert.equal(stepsRes.status, 200);
  const stepsEtag = stepsRes.headers.get('etag');
  assert.match(stepsEtag ?? '', /^W\/"/u);
  const stepsData = await stepsRes.json();
  assert.equal(stepsData.steps.length, 6);
  assert.equal(stepsData.total_steps, 6);
  assert.equal(stepsData.progress_notes?.length, 1);
  assert.equal((await api(`/api/turns/${encodeURIComponent('bk:pack-a-done')}/steps`, { cookie, headers: { 'if-none-match': stepsEtag } })).status, 304);

  // 4) 自托管静态资源 .br 压缩传输与 304 校验
  const assetsDir = join(dir, 'client', 'assets');
  mkdirSync(assetsDir, { recursive: true });
  const jsText = 'export const packA = "' + 'covey-static-compress-'.repeat(80) + '";\n';
  const jsPath = join(assetsDir, 'pack-a-test.js');
  writeFileSync(jsPath, jsText);
  writeFileSync(`${jsPath}.br`, brotliCompressSync(Buffer.from(jsText)));
  try {
    const rawGet = (path, headers) => new Promise((resolve, reject) => {
      const req = http.get(`${base}${path}`, { headers }, (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
      });
      req.on('error', reject);
    });
    const rBr = await rawGet('/assets/pack-a-test.js', { 'accept-encoding': 'br, gzip' });
    assert.equal(rBr.status, 200);
    assert.equal(rBr.headers['content-encoding'], 'br');
    assert.match(String(rBr.headers.vary ?? ''), /Accept-Encoding/iu);
    assert.equal(brotliDecompressSync(rBr.body).toString('utf8'), jsText);
    const r304 = await rawGet('/assets/pack-a-test.js', { 'accept-encoding': 'br', 'if-none-match': rBr.headers.etag });
    assert.equal(r304.status, 304);
  } finally {
    rmSync(assetsDir, { recursive: true, force: true });
  }
});

test('二轮提速端到端：images/batch、缩略图缓存、full?wait=5 唤醒、outbox?wait=5 一跳直返与 dirty 增量载荷', async () => {
  const lr = await startLogin();
  assert.equal(lr.status, 200);
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const polled = await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie });
  const cookie = cookiePair(cookieOf(polled, 'covey_session'));

  // 1) POST /openapi/sync/images/batch：批量上传缩略图 + 非 thumb 进 rejected + 超 20 张 400
  const tinyWebp = Buffer.from('RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00', 'binary');
  const fullWebp = Buffer.from('RIFF\x1c\x00\x00\x00WEBPVP8L\x0f\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00\xaa\xbb', 'binary');
  const exp = Math.floor(Date.now() / 1000) + 3600;
  const bIds = ['f1000000000000000000000000000001', 'f1000000000000000000000000000002'];
  const batchRes = await open('images/batch', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { id: bIds[0], v: 'thumb', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
        { id: bIds[1], v: 'thumb', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
        { id: 'f1000000000000000000000000000003', v: 'full', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
      ],
    },
  });
  assert.equal(batchRes.status < 300, true, await batchRes.clone().text());
  const batchBody = await batchRes.json();
  assert.deepEqual(batchBody.uploaded.sort(), bIds);
  assert.equal(batchBody.rejected?.length, 1);

  const tooMany = await open('images/batch', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: Array.from({ length: 21 }, (_, i) => ({
        id: `f2${String(i).padStart(30, '0')}`,
        v: 'thumb',
        mime: 'image/webp',
        w: 64,
        h: 64,
        expires_at: exp,
        data: tinyWebp.toString('base64'),
      })),
    },
  });
  assert.equal(tooMany.status, 400);

  // 1b) POST /openapi/sync/image 兼容接收批量体（items 数组，免旧妙搭密钥重签）：最多 20 张、总解码字节 <= 1 MiB
  const compatIds = ['f3000000000000000000000000000001', 'f3000000000000000000000000000002'];
  const compatRes = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { id: compatIds[0], v: 'thumb', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
        { id: compatIds[1], v: 'thumb', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
        { id: 'f3000000000000000000000000000003', v: 'full', mime: 'image/webp', w: 96, h: 96, expires_at: exp, data: tinyWebp.toString('base64') },
      ],
    },
  });
  assert.equal(compatRes.status < 300, true, await compatRes.clone().text());
  const compatBody = await compatRes.json();
  assert.deepEqual(compatBody.uploaded.sort(), compatIds);
  assert.equal(compatBody.rejected?.length, 1);

  const compatThumbGet = await api(`/api/images/${compatIds[0]}?v=thumb`, { cookie });
  assert.equal(compatThumbGet.status, 200);
  assert.equal(compatThumbGet.headers.get('x-image-variant'), 'thumb');

  const compatTooMany = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: Array.from({ length: 21 }, (_, i) => ({
        id: `f4${String(i).padStart(30, '0')}`,
        v: 'thumb',
        mime: 'image/webp',
        w: 64,
        h: 64,
        expires_at: exp,
        data: tinyWebp.toString('base64'),
      })),
    },
  });
  assert.equal(compatTooMany.status, 400);

  const bigChunk = Buffer.alloc(600 * 1024, 0x2a).toString('base64');
  const compatTooBig = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { id: 'f5000000000000000000000000000001', v: 'thumb', mime: 'image/webp', w: 64, h: 64, expires_at: exp, data: bigChunk },
        { id: 'f5000000000000000000000000000002', v: 'thumb', mime: 'image/webp', w: 64, h: 64, expires_at: exp, data: bigChunk },
      ],
    },
  });
  assert.equal(compatTooBig.status, 400);

  // 2) GET /api/images/:id?v=thumb 正常命中 immutable；仅有 thumb 时 ?v=full 回 no-store + X-Image-Variant: thumb；
  //    带 ?v=full&wait=5 挂等，原图补传后毫秒唤醒返回真原图 + immutable
  const thumbGet = await api(`/api/images/${bIds[0]}?v=thumb`, { cookie });
  assert.equal(thumbGet.status, 200);
  assert.equal(thumbGet.headers.get('x-image-variant'), 'thumb');
  assert.ok((thumbGet.headers.get('cache-control') || '').includes('immutable'));

  const fullFallback = await api(`/api/images/${bIds[0]}?v=full`, { cookie });
  assert.equal(fullFallback.status, 200);
  assert.equal(fullFallback.headers.get('x-image-variant'), 'thumb');
  assert.equal(fullFallback.headers.get('cache-control'), 'no-store');

  const tImg = Date.now();
  const waitFull = api(`/api/images/${bIds[0]}?v=full&wait=5`, { cookie });
  await new Promise((r) => setTimeout(r, 120));
  const upFull = await open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: { id: bIds[0], v: 'full', mime: 'image/webp', w: 800, h: 600, expires_at: exp, data: fullWebp.toString('base64') },
  });
  assert.equal(upFull.status < 300, true);
  const fullReady = await waitFull;
  assert.equal(fullReady.status, 200);
  assert.ok(Date.now() - tImg < 2500, '原图补传后应毫秒唤醒 ?v=full&wait=5');
  assert.equal(fullReady.headers.get('x-image-variant'), 'full');
  assert.ok((fullReady.headers.get('cache-control') || '').includes('immutable'));
  assert.deepEqual(Buffer.from(await fullReady.arrayBuffer()), fullWebp);

  // 3) POST /api/outbox?wait=5：只读 plugin_op 一跳直返带 data；写操作忽略 wait 立刻返回 state='new'
  const readOpId = `op_read_wait_${Date.now()}`;
  const tOut = Date.now();
  const readWaitReq = api('/api/outbox?wait=5', {
    method: 'POST',
    cookie,
    body: {
      op_id: readOpId,
      kind: 'plugin_op',
      payload: { action: 'im_chats', plugin_id: 'demo-im', entry_id: 'messages', filter: 'all', limit: 20 },
    },
  });
  await new Promise((r) => setTimeout(r, 120));
  const ackRead = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [{ op_id: readOpId, state: 'done', message: 'ok', data: { ok: true, chats: [], rev: 'r_fast' } }],
    },
  });
  assert.equal(ackRead.status < 300, true);
  const readWaitRes = await readWaitReq;
  assert.equal(readWaitRes.status, 201);
  assert.ok(Date.now() - tOut < 2500, '只读 plugin_op 应由 ack 唤醒一跳直返');
  const readBody = await readWaitRes.json();
  assert.equal(readBody.state, 'done');
  assert.equal(readBody.waited, true);
  assert.equal(readBody.data?.rev, 'r_fast');

  const writeOpId = `op_write_nowait_${Date.now()}`;
  const tWrite = Date.now();
  const writeRes = await api('/api/outbox?wait=5', {
    method: 'POST',
    cookie,
    body: {
      op_id: writeOpId,
      kind: 'plugin_op',
      payload: { action: 'im_mark_read', plugin_id: 'demo-im', entry_id: 'messages', chat_id: 'c_1', read_pos: 10 },
    },
  });
  assert.equal(writeRes.status, 201);
  assert.ok(Date.now() - tWrite < 1500, '写操作应忽略 ?wait=5 立刻返回');
  assert.equal((await writeRes.json()).state, 'new');

  // 4) /api/plugins/dirty 端到端增量 chat_ids 与 badge_changed
  const pushDirty = (dirtyRev, badgeRev, badge, dirtyLog, ver) => open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [{
        type: 'settings',
        key: 'plugin:index',
        rev: `dirty-e2e-${dirtyRev}-${badgeRev}`,
        ver,
        data: {
          schema_version: 1,
          items: [{
            id: 'demo-im',
            name: '消息示例',
            workbench: [{
              entry_id: 'messages',
              kind: 'im_chat',
              dirty_rev: dirtyRev,
              badge_rev: badgeRev,
              ...(badge ? { badge } : {}),
              dirty_log: dirtyLog,
            }],
          }],
        },
      }],
    },
  });
  assert.equal((await pushDirty(30, 1, { text: '4', tone: 'fail' }, [{ rev: 30, chats: ['c_a'] }], 920001)).status < 300, true);
  const s1 = await (await api('/api/plugins/dirty', { cookie })).json();
  const waitDirty = api(`/api/plugins/dirty?wait=10&since=${encodeURIComponent(s1.rev)}`, { cookie });
  await new Promise((r) => setTimeout(r, 120));
  assert.equal((await pushDirty(31, 1, { text: '4', tone: 'fail' }, [{ rev: 30, chats: ['c_a'] }, { rev: 31, chats: ['c_b'] }], 920002)).status < 300, true);
  const s2 = await (await waitDirty).json();
  assert.equal(s2.changed, true);
  assert.equal(s2.badge_changed, false);
  assert.equal(s2.full_refresh, false);
  assert.deepEqual(s2.chat_ids, ['c_b']);
});

test('取缩略图（T2048）：传上来的进内存、取时标 img;desc=memory；放不进内存的一批同时取合批查库、重复的共用一次；到点失效回 410，查重延期的跟着延', async () => {
  const lr = await startLogin();
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const cookie = cookiePair(cookieOf(await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie }), 'covey_session'));
  const up = (id, data, expiresAt) => open('image', {
    method: 'POST',
    key: SECOND_KEY,
    body: { id, v: 'thumb', mime: 'image/webp', w: 96, h: 96, expires_at: expiresAt, data: data.toString('base64') },
  });
  const hour = Math.floor(Date.now() / 1000) + 3600;

  // 1) 小缩略图传上来就进内存：取它不查库
  const small = Buffer.from('RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00', 'binary');
  const memId = 'e2048000000000000000000000000001';
  assert.equal((await up(memId, small, hour)).status < 300, true);
  const hit = await api(`/api/images/${memId}?v=thumb`, { cookie });
  assert.equal(hit.status, 200);
  assert.match(hit.headers.get('server-timing') || '', /img;desc=memory/u);
  assert.ok((hit.headers.get('cache-control') || '').includes('immutable'));
  assert.deepEqual(Buffer.from(await hit.arrayBuffer()), small);

  // 2) 超过单图缓存上限（256 KiB）的缩略图不进内存：6 张加 2 个重复同时取，都对，都从库里拿
  const bigIds = Array.from({ length: 6 }, (_, i) => `e20480000000000000000000000001${String(i).padStart(2, '0')}`);
  const bigOf = (i) => Buffer.alloc(300 * 1024, 0x40 + i);
  for (const [i, id] of bigIds.entries()) assert.equal((await up(id, bigOf(i), hour)).status < 300, true);
  const wanted = [...bigIds, bigIds[0], bigIds[3]];
  const got = await Promise.all(wanted.map((id) => api(`/api/images/${id}?v=thumb`, { cookie })));
  for (const [k, res] of got.entries()) {
    assert.equal(res.status, 200);
    assert.match(res.headers.get('server-timing') || '', /img;desc=db/u);
    const i = bigIds.indexOf(wanted[k]);
    assert.deepEqual(Buffer.from(await res.arrayBuffer()), bigOf(i), `${wanted[k]} 拿到自己的字节`);
  }

  // 3) 两秒后过期的两张：一张查重延了一小时、一张没延。到点后没延的回 410，延过的照样从内存给
  const soon = Math.floor(Date.now() / 1000) + 2;
  const shortId = 'e2048000000000000000000000000201';
  const keptId = 'e2048000000000000000000000000202';
  assert.equal((await up(shortId, small, soon)).status < 300, true);
  assert.equal((await up(keptId, small, soon)).status < 300, true);
  const extend = await open('images/have', { method: 'POST', key: SECOND_KEY, body: { ids: [keptId], v: 'thumb', expires_at: hour } });
  assert.deepEqual((await extend.json()).have, [keptId]);
  assert.equal((await api(`/api/images/${shortId}?v=thumb`, { cookie })).status, 200);
  await new Promise((r) => setTimeout(r, (soon + 1) * 1000 - Date.now()));
  assert.equal((await api(`/api/images/${shortId}?v=thumb`, { cookie })).status, 410, '到点不再从内存给，库里也过期了');
  const still = await api(`/api/images/${keptId}?v=thumb`, { cookie });
  assert.equal(still.status, 200);
  assert.match(still.headers.get('server-timing') || '', /img;desc=memory/u, '查重延过期的，内存里的也跟着延');

  // 4) 没有的回 404
  assert.equal((await api('/api/images/e2048000000000000000000000000999?v=thumb', { cookie })).status, 404);
});

test('W50 B7：stuck_look 按需指令走完入队/拉取/回执携带诊断数据，副节点多机只读与跨节点 ack 隔离', async () => {
  const lr = await startLogin();
  const { id: lid } = await lr.json();
  const loginCookie = cookiePair(cookieOf(lr, 'covey_login'));
  assert.equal((await decide(lid, 'approved')).status < 300, true);
  const cookie = cookiePair(cookieOf(await api(`/api/auth/login-requests/${lid}`, { cookie: loginCookie }), 'covey_session'));
  const openNode = (node, path, { method = 'GET', body, key = SECOND_KEY } = {}) =>
    fetch(`${base}/openapi/node/${node}/sync/${path}`, {
      method,
      headers: { authorization: `Bearer ${key}`, ...(body ? { 'content-type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });

  // 1) B1 stuck_look：带 topic_key 和不带 topic_key（全局诊断）都可入队并带回 data
  const postLook = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'b7-stuck-look-1', kind: 'stuck_look', topic_key: 't1', payload: { job_id: 'job-1' } },
  });
  assert.equal(postLook.status < 300, true, await postLook.clone().text());
  const postGlobal = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'b7-stuck-look-all', kind: 'stuck_look', payload: {} },
  });
  assert.equal(postGlobal.status < 300, true, await postGlobal.clone().text());

  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((x) => x.op_id === 'b7-stuck-look-1' && x.kind === 'stuck_look'));
  assert.ok(inbox.items.some((x) => x.op_id === 'b7-stuck-look-all' && x.kind === 'stuck_look'));

  const ackLook = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      results: [
        {
          op_id: 'b7-stuck-look-1',
          state: 'done',
          message: '进程还在跑，没有明显进展',
          data: {
            mode: 'topic',
            job_id: 'job-1',
            status: 'running',
            verdict: '可能在等命令输出',
            quiet_seconds: 360,
            checked_at: 1700000000,
            lines: ['pytest 持续静默 6 分钟'],
            processes: [{ name: 'pytest', state: 'S', depth: 1, busy: false }],
            steps: [{ at: 1699999640, did: '执行 pytest -q' }],
          },
        },
        {
          op_id: 'b7-stuck-look-all',
          state: 'done',
          message: '1 个在跑，1 个疑似卡住',
          data: {
            mode: 'overview',
            checked_at: 1700000000,
            stuck_after: 300,
            running_count: 1,
            maybe_stuck_count: 1,
            command_silent_count: 1,
            over_24h_count: 0,
            items: [{ job_id: 'job-1', key: 't1', topic_id: 't1', status: 'running', phase: '跑命令', elapsed_seconds: 400, quiet_seconds: 360, last_activity_at: 1699999640, last_activity: 'pytest', maybe_stuck: true, runner_alive: true }],
          },
        },
      ],
    },
  });
  assert.equal((await ackLook.json()).updated, 2);

  const gotTopic = await (await api('/api/outbox/b7-stuck-look-1', { cookie })).json();
  assert.equal(gotTopic.state, 'done');
  assert.equal(gotTopic.data.verdict, '可能在等命令输出');
  assert.equal(gotTopic.data.processes[0].name, 'pytest');
  const gotAll = await (await api('/api/outbox/b7-stuck-look-all', { cookie })).json();
  assert.equal(gotAll.state, 'done');
  assert.equal(gotAll.data.mode, 'overview');
  assert.equal(gotAll.data.maybe_stuck_count, 1);

  // 2) 多节点只读查询与跨节点 ack 隔离（4.4 第 2 类 1d 补回）
  const now = Math.floor(Date.now() / 1000);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: { items: [{ type: 'topic', key: 'b7-main-t1', rev: 'm1', data: { number: 800, title: '主节点话题', state: '空闲', kind: 'topic', workspace: 'ws', updated_at: now } }] },
  });
  const upPeer = await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'b7-r1', rev: 'r1', data: { number: 801, title: '副节点话题', state: '空闲', kind: 'topic', workspace: 'ws', updated_at: now } },
        { type: 'turn', key: 'b7-r1:1', rev: 'rt1', data: { topic_key: 'b7-r1', seq: 1, role: 'agent', status: 'done', body: 'hello-b7-rubrics', ended_at: now } },
      ],
    },
  });
  assert.equal(upPeer.status < 300, true, await upPeer.clone().text());

  const nodesBody = await (await open('nodes', { key: SECOND_KEY })).json();
  assert.ok(nodesBody.nodes.some((n) => n.node === 'rubrics'));
  const peerTopics = await (await open('peers/topics?node=rubrics&limit=10', { key: SECOND_KEY })).json();
  assert.ok(peerTopics.topics.some((t) => t.key === 'b7-r1'));
  const peerTurns = await (await open('peers/topics/b7-r1/turns?node=rubrics', { key: SECOND_KEY })).json();
  assert.ok(peerTurns.turns.some((t) => String(t.body).includes('hello-b7-rubrics')));
  // 禁止通过 peers 接口反读主节点或跨节点越权
  assert.equal((await open('peers/topics/b7-main-t1/turns', { key: SECOND_KEY })).status, 403);
  assert.equal((await open('peers/topics/b7-r1/turns?node=win-pc', { key: SECOND_KEY })).status, 403);
  assert.equal((await openNode('rubrics', 'nodes')).status, 404);

  // 跨节点 ack 隔离：副节点不能回执主节点指令，主节点不能回执副节点指令
  const launchBody = { text: '发任务', workspace: 'ws', model: 'codex:gpt-5', effort: 'medium', work_mode: '', redaction: 'off', run_mode: 'direct' };
  const mPost = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'b7-node-m', kind: 'launch', payload: launchBody } });
  assert.equal(mPost.status < 300, true, await mPost.clone().text());
  const rPost = await api('/api/outbox', { method: 'POST', cookie, headers: { 'x-covey-node': 'rubrics' }, body: { op_id: 'b7-node-r', kind: 'launch', payload: launchBody } });
  assert.equal(rPost.status < 300, true, await rPost.clone().text());
  assert.equal((await (await openNode('rubrics', 'ack', { method: 'POST', body: { results: [{ op_id: 'b7-node-m', state: 'done', message: '越权' }] } })).json()).updated, 0);
  assert.equal((await (await open('ack', { method: 'POST', key: SECOND_KEY, body: { results: [{ op_id: 'b7-node-r', state: 'done', message: '越权' }] } })).json()).updated, 0);
  assert.equal((await (await api('/api/outbox/b7-node-m', { cookie })).json()).state, 'new');
  assert.equal((await (await api('/api/outbox/b7-node-r', { cookie })).json()).state, 'new');
});
