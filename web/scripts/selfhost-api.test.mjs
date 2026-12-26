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
import { gunzipSync, gzipSync } from 'node:zlib';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import net from 'node:net';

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

before(async () => {
  assert.ok(existsSync(MAIN), '先构建：npm run build:selfhost:server');
  let port = 0;
  for (let p = 18690; p <= 18699 && !port; p += 1) if (await freePort(p)) port = p;
  assert.ok(port, '18690-18699 没有空端口');
  pubPort = await takePort();
  dir = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'selfhost-api-'));
  keyFile = join(dir, 'key');
  writeFileSync(keyFile, `${KEY}\n`, { mode: 0o600 });
  const staticDir = join(dir, 'client');
  // 页面带的构建时刻（shared/webBuild.ts）：服务端只在启动时读它，快照和发件的响应带在头里；起来以后删掉这个页面，
  // 后面“没构建前端时 index 是 404 说明”照旧
  mkdirSync(staticDir, { recursive: true });
  writeFileSync(join(staticDir, 'index.html'), `<html><head><meta name="covey-web-build" content="${BUILT}"></head><body></body></html>`);
  child = spawn(process.execPath, [MAIN], {
    cwd: WEB,
    env: { ...process.env, COVEY_WEB_PORT: String(port), COVEY_WEB_DB_DIR: join(dir, 'db'), COVEY_WEB_KEY_FILE: keyFile, COVEY_WEB_STATIC_DIR: staticDir, COVEY_WEB_PUBLIC_NAMES: '127.0.0.1', COVEY_WEB_PUBLIC_PORT: String(pubPort), COVEY_WEB_PUBLIC_HOST: '127.0.0.1', COVEY_WEB_TLS_DIR: join(dir, 'tls'), DATABASE_URL: process.env.SELFHOST_TEST_DATABASE_URL || '', NODE_ENV: 'production' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (d) => output.push(String(d)));
  child.stderr.on('data', (d) => output.push(String(d)));
  base = `http://127.0.0.1:${port}`;
  const t0 = Date.now();
  for (;;) {
    try {
      await fetch(`${base}/api/me`);
      break;
    } catch {
      if (Date.now() - t0 > 60000) throw new Error(`服务没起来：${output.join('')}`);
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

after(async () => {
  const procs = [...extra, ...(child && !child.killed ? [child] : [])];
  await Promise.all(procs.map((p) => new Promise((resolve) => {
    if (p.exitCode !== null) {
      resolve();
      return;
    }
    p.once('exit', () => resolve());
    p.kill('SIGTERM');
    setTimeout(resolve, 1500);
  })));
  if (dir) rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
});

const cookieOf = (res, name) => {
  for (const c of res.headers.getSetCookie()) if (c.startsWith(`${name}=`)) return c;
  return null;
};
const cookiePair = (setCookie) => setCookie.split(';')[0];
const BUILT = 1796116736631;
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
  assert.deepEqual(await ok.json(), { items: [] });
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
        {
          type: 'project',
          key: 'ps',
          rev: 'r1',
          data: {
            title: '排期',
            status: '在做',
            is_steward: true,
            coordinating_count: 2,
            coordinating: ['p1', 'p2'],
            lead_topic_key: 'ls',
            answered_reviews: [
              {
                token: 'aaaaaaaaaaaaaaaa',
                topic_key: 't1',
                source: { id: 'ps', name: '子房', project_key: 'p1', project_name: '专项一', lead: false, risk: '' },
                at: now - 30,
                text: '代答：「专项一」 · 选新版',
                grounds: ['m1 · 统一用新版'],
              },
              { bad: true },
            ],
            updated_at: now,
          },
        },
        { type: 'project', key: 'ps_legacy', rev: 'r1', data: { title: '旧委托', status: '做完', is_steward: true, coordinating_count: 2, lead_topic_key: 'ls2', updated_at: now - 100 } },
        { type: 'topic', key: 't1', rev: 'r1', data: { title: '话题一', state: '等你', number: 1, project_key: 'p1', updated_at: now } },
        { type: 'topic', key: 't2', rev: 'r1', data: { title: '话题二', state: '等你', number: 2, project_key: 'p1', updated_at: now } },
        { type: 'turn', key: 't1:1', rev: 'r1', data: { topic_key: 't1', seq: 1, role: 'owner', status: 'done', body: '你好' } },
        {
          type: 'question',
          key: 'qsteward00000001',
          rev: 'r1',
          data: {
            topic_key: 't1',
            turn_key: 't1:2',
            state: 'open',
            questions: [{ id: '0', question: '是否上线？', options: [{ label: '是' }, { label: '否' }] }],
            steward: {
              id: 'ps',
              name: '子房',
              project_key: 'p1',
              project_name: '专项一',
              lead: false,
              risk: '部署',
              why: '涉及线上发布',
              context: '跨专项窗口一致',
              recommend: '是',
              if_not: '延期一周',
            },
            asked_at: now - 10,
          },
        },
        {
          type: 'question',
          key: 'qlegacy000000002',
          rev: 'r1',
          data: {
            topic_key: 't2',
            turn_key: 't2:1',
            state: 'open',
            questions: [{ id: '0', question: '旧问题', options: [{ label: 'A' }] }],
            steward: { broken: true },
            asked_at: now - 5,
          },
        },
      ],
    },
  });
  assert.equal(res.status < 300, true);
  const body = await res.json();
  assert.equal(body.upserted, 8);
  assert.equal(body.skipped, 0);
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
  const steward = snap.projects.find((p) => p.key === 'ps');
  assert.deepEqual([steward.is_steward, steward.coordinating_count, steward.lead_topic_key], [true, 2, 'ls']);
  assert.deepEqual(steward.coordinating, ['p1', 'p2']);
  assert.equal(steward.answered_reviews.length, 1);
  assert.equal(steward.answered_reviews[0].token, 'aaaaaaaaaaaaaaaa');
  assert.deepEqual(steward.answered_reviews[0].grounds, ['m1 · 统一用新版']);
  const legacySteward = snap.projects.find((p) => p.key === 'ps_legacy');
  assert.equal(legacySteward.answered_reviews, undefined);
  // 幕僚长问题透传 steward 字段，畸形 steward 静默省略，原专项 counts.waiting 扣除已接管题不双计
  const swQ = snap.questions.find((q) => q.token === 'qsteward00000001');
  assert.deepEqual([swQ.steward.id, swQ.steward.risk, swQ.steward.recommend], ['ps', '部署', '是']);
  const legQ = snap.questions.find((q) => q.token === 'qlegacy000000002');
  assert.equal(legQ.steward, undefined);
  const p1 = snap.projects.find((p) => p.key === 'p1');
  assert.equal(p1.counts.waiting, 1, 't1 已被幕僚长接管，p1.counts.waiting 仅计未接管的 t2');
  assert.ok(snap.topics.some((t) => t.key === 't1'));
  const turns = await api('/api/topics/t1/turns', { cookie });
  assert.equal(turns.status, 200);
  const turnsBody = await turns.json();
  assert.equal(turnsBody.turns.length, 1);
  assert.equal(turnsBody.question.steward.id, 'ps');
  const say = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'say-1', kind: 'say', topic_key: 't1', payload: { text: '继续' } } });
  assert.equal(say.status < 300, true, await say.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'say-1' && i.kind === 'say'));
  for (const [i, quote] of [{ key: 't1', text: '暂缓' }, { topic_key: 't1', seq: 1 }].entries()) {
    const payload = { room: true, to: ['steward:new', 'lead1', 'lead2'], text: '来跟进和正常推进', quote };
    const reply = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: `mixed-${i}`, kind: 'say', topic_key: 't1', payload } });
    assert.equal(reply.status, 400);
    assert.match(await reply.text(), /不能带引用/u);
  }
  // 页面不能自己发 login 操作
  const forged = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'login-x', kind: 'login', payload: {} } });
  assert.equal(forged.status, 400);
});

test('W52 FEAT-054：/api/topics/by-number/:number 反查与问题卡 summary/source_topics 透传', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  // 推送带 summary/source_topics/source_topics_omitted/background/evidence/cost 的问题卡与高编号话题
  const push = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 't540', rev: 'r1', data: { title: '老话题五四零', state: '做完', number: 540, project_key: 'p1', updated_at: now } },
        {
          type: 'question',
          key: 'qfeat05400000001',
          rev: 'r1',
          data: {
            topic_key: 't540',
            state: 'open',
            summary: '整卡总背景：参考 T1 与 T540 压测结论',
            source_topic_key: 't1',
            source_topics: [
              { topic_key: 't1', number: 1, title: '话题一', auto_linked: true },
              { topic_key: 't540', number: 540, title: '老话题五四零', inferred: true },
            ],
            source_topics_omitted: 2,
            questions: [
              {
                id: 'q1',
                question: '是否合并 T540？',
                background: '压测已过',
                evidence: '0 报错',
                cost: '暂缓影响本周交付',
                options: [{ label: '合并（推荐）' }, { label: '暂缓' }],
              },
            ],
          },
        },
      ],
    },
  });
  assert.equal(push.status < 300, true, await push.clone().text());

  // 1. 命中活跃 topics 表
  const hitRes = await api('/api/topics/by-number/540', { cookie });
  assert.equal(hitRes.status, 200);
  const hit = await hitRes.json();
  assert.equal(hit.found, true);
  assert.equal(hit.key, 't540');
  assert.equal(hit.number, 540);
  assert.equal(hit.title, '老话题五四零');
  assert.equal(hit.kind, 'topic');

  // 2. 未命中返回 found: false
  const missRes = await api('/api/topics/by-number/888888', { cookie });
  assert.equal(missRes.status, 200);
  assert.deepEqual(await missRes.json(), { found: false, number: 888888 });

  // 3. 非法编号返回 400；未登录返回 401
  assert.equal((await api('/api/topics/by-number/0', { cookie })).status, 400);
  assert.equal((await api('/api/topics/by-number/abc', { cookie })).status, 400);
  assert.equal((await api('/api/topics/by-number/540')).status, 401);

  // 4. snapshot 透传 QuestionView 的 summary / source_topics / source_topics_omitted / 题级字段
  const snap = await (await api('/api/snapshot', { cookie })).json();
  const q54 = snap.questions.find((x) => x.token === 'qfeat05400000001');
  assert.ok(q54, 'snapshot 应包含 qfeat05400000001');
  assert.equal(q54.summary, '整卡总背景：参考 T1 与 T540 压测结论');
  assert.equal(q54.source_topic_key, 't1');
  assert.equal(q54.source_topics.length, 2);
  assert.equal(q54.source_topics[0].auto_linked, true);
  assert.equal(q54.source_topics[1].inferred, true);
  assert.equal(q54.source_topics_omitted, 2);
  assert.equal(q54.questions[0].background, '压测已过');
  assert.equal(q54.questions[0].evidence, '0 报错');
  assert.equal(q54.questions[0].cost, '暂缓影响本周交付');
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

// 多台机器共用一个后端（docs/web.md 多台机器）：别的机器走 /openapi/node/<机器名>/sync，页面读它时带 x-covey-node
const openNode = (node, path, { method = 'GET', body, key = SECOND_KEY } = {}) =>
  fetch(`${base}/openapi/node/${node}/sync/${path}`, {
    method,
    headers: { ...(key ? { authorization: `Bearer ${key}` } : {}), ...(body ? { 'content-type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
const RUBRICS = { 'x-covey-node': 'rubrics' };
const LAUNCH = { text: '开个话题', model: 'm', effort: 'high', workspace: 'workspace', run_mode: 'direct', redaction: 'off', work_mode: '' };

test('多台机器：数据机推的话题、问题、设置记在它名下，主节点的看板不混入；专项、用量这类不收', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  const up = await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'r1', rev: 'r1', data: { title: '数据机话题', state: '等你', number: 1, kind: 'topic', workspace: 'workspace', updated_at: now } },
        { type: 'turn', key: 'r1:1', rev: 'r1', data: { topic_key: 'r1', seq: 1, role: 'agent', status: 'done', body: 'hello-rubrics 在数据机', ended_at: now } },
        { type: 'question', key: 'rq1', rev: 'r1', data: { topic_key: 'r1', state: 'open', asked_at: now, items: [] } },
        { type: 'settings', key: 'settings', rev: 'r1', data: { launch: { workspaces: [{ name: 'workspace' }] }, marker: 'rubrics' } },
        { type: 'settings', key: 'asks', rev: 'r1', data: { waiting: 1, stopped: 0, stuck: 0 } },
        { type: 'project', key: 'p-rubrics', rev: 'r1', data: { title: '数据机的专项', status: '在做', updated_at: now } },
        { type: 'settings', key: 'usage', rev: 'r1', data: { days: [] } },
      ],
    },
  });
  assert.equal(up.status < 300, true, await up.clone().text());
  const res = await up.json();
  assert.equal(res.upserted, 5);
  assert.equal(res.skipped, 2);
  // 机器名不合法：400；没密钥：401
  assert.equal((await openNode('Bad!', 'inbox')).status, 400);
  assert.equal((await openNode('rubrics', 'inbox', { key: '' })).status, 401);

  const main = await (await api('/api/snapshot', { cookie })).json();
  assert.ok(main.topics.some((t) => t.key === 't1'));
  assert.ok(!main.topics.some((t) => t.key === 'r1'), '主节点看板混进了数据机话题');
  assert.ok(!main.projects.some((p) => p.key === 'p-rubrics'), '数据机的专项不该收');
  assert.ok(!main.questions.some((q) => q.topic_key === 'r1'));
  assert.ok(main.topics.every((t) => !t.node));

  const node = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  assert.deepEqual(node.topics.map((t) => [t.key, t.node]), [['r1', 'rubrics']]);
  assert.deepEqual(node.projects, []);
  assert.ok(node.questions.some((q) => q.topic_key === 'r1'));
  assert.deepEqual(node.asks, { waiting: 1, stopped: 0, stuck: 0 });
  assert.ok(node.synced_at, '数据机的同步时间没记');

  // 不带请求头也能打开数据机的话题（链接直达），topic.node 标出归属
  const turns = await (await api('/api/topics/r1/turns', { cookie })).json();
  assert.equal(turns.topic.node, 'rubrics');
  assert.equal(turns.turns.length, 1);

  assert.equal((await (await api('/api/settings', { cookie, headers: RUBRICS })).json()).data.marker, 'rubrics');
  const mainSettings = await (await api('/api/settings', { cookie })).text();
  assert.ok(!mainSettings.includes('"marker":"rubrics"'), '主节点的设置被数据机覆盖了');

  const me = await (await api('/api/me', { cookie })).json();
  assert.equal(me.peer.label, '数据机 rubrics');
  assert.equal(me.peer.url, 'node:rubrics');
  assert.ok(typeof me.peer.last_sync === 'string' && !Number.isNaN(Date.parse(me.peer.last_sync)));
  assert.equal(me.peers.length, 1);
  assert.equal(me.peers[0].label, '数据机 rubrics');
  assert.equal(me.peers[0].url, 'node:rubrics');
  assert.ok(typeof me.peers[0].last_sync === 'string' && !Number.isNaN(Date.parse(me.peers[0].last_sync)));

  // 接入第二台副节点 win-pc 后，/api/me 的 peers 同时返回两台（按最近同步降序），且快照/设置彼此隔离
  const winHeaders = { 'x-covey-node': 'win-pc' };
  const winUp = await openNode('win-pc', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'w1', rev: 'w1', data: { title: 'Win 话题', state: '做完', number: 1, updated_at: Math.floor(Date.now() / 1000) } },
        { type: 'settings', key: 'settings', rev: 'w1', data: { marker: 'win-pc' } },
      ],
    },
  });
  assert.equal(winUp.status < 300, true, await winUp.clone().text());
  const me2 = await (await api('/api/me', { cookie })).json();
  assert.deepEqual(
    me2.peers.map((p) => ({ label: p.label, url: p.url })),
    [
      { label: '数据机 win-pc', url: 'node:win-pc' },
      { label: '数据机 rubrics', url: 'node:rubrics' },
    ],
  );
  assert.ok(me2.peers.every((p) => typeof p.last_sync === 'string' && !Number.isNaN(Date.parse(p.last_sync))));
  assert.equal(me2.peer.label, '数据机 win-pc');
  assert.equal(me2.peer.url, 'node:win-pc');
  assert.ok(typeof me2.peer.last_sync === 'string' && !Number.isNaN(Date.parse(me2.peer.last_sync)));
  const winSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  assert.deepEqual(winSnap.topics.map((t) => t.key), ['w1']);
  assert.equal((await (await api('/api/settings', { cookie, headers: winHeaders })).json()).data.marker, 'win-pc');
  const rubricsSnapAgain = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  assert.ok(rubricsSnapAgain.topics.some((t) => t.key === 'r1') && !rubricsSnapAgain.topics.some((t) => t.key === 'w1'));

  // 副节点不支持 seen（回执 failed 且未改写 topics.unseen/tone）时，网页发 seen 后服务端仍持久化已读水位且不回弹；新一轮 updated_at 增大后重新亮起
  const tSeen1 = Math.floor(Date.now() / 1000) + 10;
  const winUnseen = await openNode('win-pc', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'w-seen', rev: 'ws1', data: { title: 'Win 未读测试', state: '做完', tone: 'result', unseen: true, number: 2, updated_at: tSeen1 } },
      ],
    },
  });
  assert.equal(winUnseen.status < 300, true, await winUnseen.clone().text());
  const beforeSeenSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const beforeSeenTopic = beforeSeenSnap.topics.find((t) => t.key === 'w-seen');
  assert.equal(beforeSeenTopic?.unseen, true);
  assert.equal(beforeSeenTopic?.tone, 'result');

  // 页面发 seen（携带页面看到的 updated_at，即使副节点以 results 回执 failed）
  const seenPost = await api('/api/outbox', {
    method: 'POST',
    cookie,
    headers: winHeaders,
    body: { op_id: 'win-seen-1', kind: 'seen', topic_key: 'w-seen', payload: { seen_at: tSeen1 } },
  });
  assert.equal(seenPost.status < 300, true, await seenPost.clone().text());
  const seenAck = await openNode('win-pc', 'ack', {
    method: 'POST',
    body: { results: [{ op_id: 'win-seen-1', state: 'failed', message: 'win-pc 不支持 seen' }] },
  });
  assert.equal(seenAck.status < 300, true, await seenAck.clone().text());
  assert.equal((await seenAck.json()).updated, 1, '副节点失败回执必须真正落库');
  const seenStatus = await (await api('/api/outbox/win-seen-1', { cookie })).json();
  assert.equal(seenStatus.state, 'failed');

  // 刷新快照与详情：unseen 必须为 false、tone 降为 done（不回弹）
  const afterSeenSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const afterSeenTopic = afterSeenSnap.topics.find((t) => t.key === 'w-seen');
  assert.equal(afterSeenTopic?.unseen, false, '已查看后刷新快照 unseen 不应回弹为 true');
  assert.equal(afterSeenTopic?.tone, 'done', '已查看后刷新快照 tone 不应残留 result 绿点');
  const afterSeenTurns = await (await api('/api/topics/w-seen/turns', { cookie })).json();
  assert.equal(afterSeenTurns.topic.unseen, false);
  assert.equal(afterSeenTurns.topic.tone, 'done');

  // 新一轮完成（updated_at 变大且 unseen=true）：未读蓝点与结果绿点重新亮起
  const tSeen2 = tSeen1 + 20;
  const winNextRound = await openNode('win-pc', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'w-seen', rev: 'ws2', data: { title: 'Win 未读测试', state: '做完', tone: 'result', unseen: true, number: 2, updated_at: tSeen2 } },
      ],
    },
  });
  assert.equal(winNextRound.status < 300, true, await winNextRound.clone().text());
  const nextSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const nextTopic = nextSnap.topics.find((t) => t.key === 'w-seen');
  assert.equal(nextTopic?.unseen, true, '新一轮完成后 unseen 应重新亮起');
  assert.equal(nextTopic?.tone, 'result', '新一轮完成后 tone 应重新为 result');

  // 乱序回归（副节点）：旧版本 seen 晚于新一轮到达，不得吞掉新一轮未读蓝点与绿点，且不应进收件箱
  const stalePeerSeen = await api('/api/outbox', {
    method: 'POST',
    cookie,
    headers: winHeaders,
    body: { op_id: 'win-seen-stale', kind: 'seen', topic_key: 'w-seen', payload: { seen_at: tSeen1 } },
  });
  assert.equal(stalePeerSeen.status < 300, true, await stalePeerSeen.clone().text());
  assert.equal((await stalePeerSeen.json()).state, 'done', '过期 seen 应直接收敛为 done 不进收件箱');
  const winInboxAfterStale = (await (await openNode('win-pc', 'inbox')).json()).items.map((i) => i.op_id);
  assert.ok(!winInboxAfterStale.includes('win-seen-stale'), '过期 seen 不应进入副节点收件箱');
  const afterStaleSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const afterStaleTopic = afterStaleSnap.topics.find((t) => t.key === 'w-seen');
  assert.equal(afterStaleTopic?.unseen, true, '旧 seen 晚到不应吞掉新一轮 unseen');
  assert.equal(afterStaleTopic?.tone, 'result', '旧 seen 晚到不应吞掉新一轮 result 绿点');
  const afterStaleTurns = await (await api('/api/topics/w-seen/turns', { cookie })).json();
  assert.equal(afterStaleTurns.topic.unseen, true, '旧 seen 晚到不应吞掉 turns 的 unseen');
  assert.equal(afterStaleTurns.topic.tone, 'result', '旧 seen 晚到不应吞掉 turns 的 result 绿点');

  // 旧客户端空载荷回归（副节点）：不带 seen_at 的 seen 不得用数据库最新版补写网页水位，避免吞掉新结果
  const emptyPeerSeen = await api('/api/outbox', {
    method: 'POST',
    cookie,
    headers: winHeaders,
    body: { op_id: 'win-seen-empty', kind: 'seen', topic_key: 'w-seen', payload: {} },
  });
  assert.equal(emptyPeerSeen.status < 300, true, await emptyPeerSeen.clone().text());
  const afterEmptyPeerSnap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const afterEmptyPeerTopic = afterEmptyPeerSnap.topics.find((t) => t.key === 'w-seen');
  assert.equal(afterEmptyPeerTopic?.unseen, true, '空载荷 seen 不得用库中最新版误清副节点 unseen');
  assert.equal(afterEmptyPeerTopic?.tone, 'result', '空载荷 seen 不得用库中最新版误清副节点 result 绿点');
  const afterEmptyPeerTurns = await (await api('/api/topics/w-seen/turns', { cookie })).json();
  assert.equal(afterEmptyPeerTurns.topic.unseen, true, '空载荷 seen 不得误清副节点 turns unseen');
  assert.equal(afterEmptyPeerTurns.topic.tone, 'result', '空载荷 seen 不得误清副节点 turns result');

  // 随后看到新一轮版本上报 seen（副节点回执 failed）：立即清点；之后再晚到更旧 seen 也不回退水位
  const seenPost2 = await api('/api/outbox', {
    method: 'POST',
    cookie,
    headers: winHeaders,
    body: { op_id: 'win-seen-2', kind: 'seen', topic_key: 'w-seen', payload: { seen_at: tSeen2 } },
  });
  assert.equal(seenPost2.status < 300, true, await seenPost2.clone().text());
  const seenAck2 = await openNode('win-pc', 'ack', {
    method: 'POST',
    body: { results: [{ op_id: 'win-seen-2', state: 'failed', message: 'win-pc 不支持 seen' }] },
  });
  assert.equal((await seenAck2.json()).updated, 1);
  const olderAfterSeen2 = await api('/api/outbox', {
    method: 'POST',
    cookie,
    headers: winHeaders,
    body: { op_id: 'win-seen-older', kind: 'seen', topic_key: 'w-seen', payload: { seen_at: tSeen1 } },
  });
  assert.equal(olderAfterSeen2.status < 300, true, await olderAfterSeen2.clone().text());
  const afterSeen2Snap = await (await api('/api/snapshot', { cookie, headers: winHeaders })).json();
  const afterSeen2Topic = afterSeen2Snap.topics.find((t) => t.key === 'w-seen');
  assert.equal(afterSeen2Topic?.unseen, false, '看到新一轮后应清掉 unseen');
  assert.equal(afterSeen2Topic?.tone, 'done', '看到新一轮后应清掉 result 绿点');

  // 乱序回归（主节点）：过期 seen 晚到时直接记 done 不进主节点收件箱，避免 Bridge 误清新一轮；新版本 seen 正常入队并清点
  const tMain1 = tSeen1;
  const tMain2 = tSeen2;
  assert.equal(
    (await open('upsert', {
      method: 'POST',
      key: SECOND_KEY,
      body: {
        items: [
          { type: 'topic', key: 'm-seen', rev: 'ms1', data: { title: 'Main 未读测试', state: '做完', tone: 'result', unseen: true, number: 9, updated_at: tMain1 } },
        ],
      },
    })).status < 300,
    true,
  );
  assert.equal(
    (await open('upsert', {
      method: 'POST',
      key: SECOND_KEY,
      body: {
        items: [
          { type: 'topic', key: 'm-seen', rev: 'ms2', data: { title: 'Main 未读测试', state: '做完', tone: 'result', unseen: true, number: 9, updated_at: tMain2 } },
        ],
      },
    })).status < 300,
    true,
  );
  const staleMainSeen = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'main-seen-stale', kind: 'seen', topic_key: 'm-seen', payload: { seen_at: tMain1 } },
  });
  assert.equal(staleMainSeen.status < 300, true, await staleMainSeen.clone().text());
  assert.equal((await staleMainSeen.json()).state, 'done', '主节点过期 seen 应直接记 done');
  const mainInboxAfterStale = (await (await open('inbox', { key: SECOND_KEY })).json()).items.map((i) => i.op_id);
  assert.ok(!mainInboxAfterStale.includes('main-seen-stale'), '主节点过期 seen 不应进 Bridge 收件箱');
  const mainSnapAfterStale = await (await api('/api/snapshot', { cookie })).json();
  const mainTopicAfterStale = mainSnapAfterStale.topics.find((t) => t.key === 'm-seen');
  assert.equal(mainTopicAfterStale?.unseen, true, '主节点旧 seen 不应吞掉新一轮 unseen');
  assert.equal(mainTopicAfterStale?.tone, 'result', '主节点旧 seen 不应吞掉新一轮 result 绿点');

  // 旧客户端空载荷回归（主节点）：不带 seen_at 的 seen 不得用数据库最新版补写网页水位
  const emptyMainSeen = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'main-seen-empty', kind: 'seen', topic_key: 'm-seen', payload: {} },
  });
  assert.equal(emptyMainSeen.status < 300, true, await emptyMainSeen.clone().text());
  const mainSnapAfterEmpty = await (await api('/api/snapshot', { cookie })).json();
  const mainTopicAfterEmpty = mainSnapAfterEmpty.topics.find((t) => t.key === 'm-seen');
  assert.equal(mainTopicAfterEmpty?.unseen, true, '空载荷 seen 不得用库中最新版误清主节点 unseen');
  assert.equal(mainTopicAfterEmpty?.tone, 'result', '空载荷 seen 不得用库中最新版误清主节点 result 绿点');

  const freshMainSeen = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'main-seen-2', kind: 'seen', topic_key: 'm-seen', payload: { seen_at: tMain2 } },
  });
  assert.equal(freshMainSeen.status < 300, true, await freshMainSeen.clone().text());
  assert.equal((await freshMainSeen.json()).state, 'new', '主节点当前版本 seen 应正常进入收件箱');
  const mainInboxAfterFresh = (await (await open('inbox', { key: SECOND_KEY })).json()).items.map((i) => i.op_id);
  assert.ok(mainInboxAfterFresh.includes('main-seen-2'), '主节点当前版本 seen 应在收件箱中');
  const mainSnapAfterFresh = await (await api('/api/snapshot', { cookie })).json();
  const mainTopicAfterFresh = mainSnapAfterFresh.topics.find((t) => t.key === 'm-seen');
  assert.equal(mainTopicAfterFresh?.unseen, false);
  assert.equal(mainTopicAfterFresh?.tone, 'done');

  assert.deepEqual((await (await api('/api/search?q=hello-rubrics', { cookie })).json()).map((h) => h.topic_key), []);
  assert.deepEqual((await (await api('/api/search?q=hello-rubrics', { cookie, headers: RUBRICS })).json()).map((h) => h.topic_key), ['r1']);
  const stats = await api('/api/stats', { cookie, headers: RUBRICS });
  assert.equal(stats.status, 200);
  assert.ok((await stats.json()).activity.some((a) => a.topic_key === 'r1'));
  assert.equal((await api('/api/snapshot', { cookie, headers: { 'x-covey-node': 'Bad!' } })).status, 400);
});

test('主节点 OpenAPI 只读查询副节点：nodes、topics、turns、search 与防反读/路由隔离', async () => {
  // 1) 已同步副节点列表与 last_sync
  const nodesRes = await open('nodes', { key: SECOND_KEY });
  assert.equal(nodesRes.status, 200, await nodesRes.clone().text());
  const nodesBody = await nodesRes.json();
  assert.deepEqual(nodesBody.nodes.map((n) => n.node), ['win-pc', 'rubrics']);
  assert.ok(nodesBody.nodes.every((n) => typeof n.at === 'string' && n.at.length > 0));

  // 2) 按节点查副节点话题列表、筛选与截断
  const topicsRes = await open('peers/topics?node=rubrics&limit=10', { key: SECOND_KEY });
  assert.equal(topicsRes.status, 200, await topicsRes.clone().text());
  const topicsBody = await topicsRes.json();
  assert.equal(topicsBody.node, 'rubrics');
  assert.ok(topicsBody.synced_at);
  assert.deepEqual(topicsBody.topics.map((t) => t.key), ['r1']);
  assert.equal(topicsBody.total, 1);
  assert.equal(topicsBody.truncated, false);
  assert.equal((await open('peers/topics?node=Bad!', { key: SECOND_KEY })).status, 400);

  // 3) 查指定副节点话题轮次正文与状态，且严禁查主节点或跨节点越权
  const turnsRes = await open('peers/topics/r1/turns?node=rubrics', { key: SECOND_KEY });
  assert.equal(turnsRes.status, 200, await turnsRes.clone().text());
  const turnsBody = await turnsRes.json();
  assert.equal(turnsBody.node, 'rubrics');
  assert.ok(turnsBody.synced_at);
  assert.equal(turnsBody.topic.key, 'r1');
  assert.ok(turnsBody.turns.some((t) => String(t.body).includes('hello-rubrics')));

  // 查主节点话题 t1 必须 403
  assert.equal((await open('peers/topics/t1/turns', { key: SECOND_KEY })).status, 403);
  // 指定 node=win-pc 查 rubrics 的 r1 必须 403
  assert.equal((await open('peers/topics/r1/turns?node=win-pc', { key: SECOND_KEY })).status, 403);

  // 4) 按节点搜索
  const searchRes = await open('peers/search?node=rubrics&q=hello-rubrics&limit=10', { key: SECOND_KEY });
  assert.equal(searchRes.status, 200, await searchRes.clone().text());
  const searchBody = await searchRes.json();
  assert.equal(searchBody.node, 'rubrics');
  assert.deepEqual(searchBody.hits.map((h) => h.topic_key), ['r1']);
  assert.equal((await open('peers/search?node=rubrics&q=', { key: SECOND_KEY })).status, 400);

  // 5) 副节点路由 /openapi/node/:node/sync/* 绝不挂载只读查询路由（404）
  assert.equal((await openNode('win-pc', 'nodes')).status, 404);
  assert.equal((await openNode('win-pc', 'peers/topics?node=rubrics')).status, 404);
  assert.equal((await openNode('win-pc', 'peers/topics/r1/turns')).status, 404);

  // 6) 200+ 话题按 number 精确查询（不受最近 200 条截断）与 200+ 轮次 total_turns/turns_truncated 口径
  const bulkItems = [];
  const baseTs = 1700000000;
  for (let i = 101; i <= 305; i += 1) {
    bulkItems.push({
      type: 'topic',
      key: `win-bulk-${i}`,
      rev: `wb-${i}`,
      data: { number: i, title: `批量话题 ${i}`, state: '空闲', kind: 'normal', workspace: 'ws', updated_at: baseTs + i },
    });
  }
  const bulkTopicsUp = await openNode('win-pc', 'upsert', { method: 'POST', body: { items: bulkItems } });
  assert.equal(bulkTopicsUp.status < 300, true, await bulkTopicsUp.clone().text());

  const exactOldRes = await open('peers/topics?node=win-pc&number=101&limit=5', { key: SECOND_KEY });
  assert.equal(exactOldRes.status, 200, await exactOldRes.clone().text());
  const exactOld = await exactOldRes.json();
  assert.deepEqual(exactOld.topics.map((t) => t.key), ['win-bulk-101']);
  assert.equal(exactOld.total, 1);

  const bulkTurns = [];
  for (let seq = 1; seq <= 205; seq += 1) {
    bulkTurns.push({
      type: 'turn',
      key: `win-bulk-101:${seq}`,
      rev: `wt-${seq}`,
      data: { topic_key: 'win-bulk-101', seq, role: 'agent', status: 'done', body: `轮次 ${seq}`, ended_at: baseTs + seq },
    });
  }
  const bulkTurnsUp = await openNode('win-pc', 'upsert', { method: 'POST', body: { items: bulkTurns } });
  assert.equal(bulkTurnsUp.status < 300, true, await bulkTurnsUp.clone().text());

  const manyTurnsRes = await open('peers/topics/win-bulk-101/turns?node=win-pc', { key: SECOND_KEY });
  assert.equal(manyTurnsRes.status, 200, await manyTurnsRes.clone().text());
  const manyTurns = await manyTurnsRes.json();
  assert.equal(manyTurns.turns.length, 200);
  assert.equal(manyTurns.total_turns, 205);
  assert.equal(manyTurns.turns_truncated, true);
});

test('多台机器：指令只交给该做的那台——对着话题的按话题所在机器，开新话题按请求头', async () => {
  const cookie = approved.session;
  const post = (op, headers = {}) => api('/api/outbox', { method: 'POST', cookie, body: op, headers });
  assert.equal((await post({ op_id: 'node-say-r1', kind: 'say', topic_key: 'r1', payload: { text: '数据机接着做' } })).status < 300, true);
  assert.equal((await post({ op_id: 'node-say-t1', kind: 'say', topic_key: 't1', payload: { text: 'Mac 接着做' } })).status < 300, true);
  assert.equal((await post({ op_id: 'node-launch-r', kind: 'launch', payload: { ...LAUNCH, _node: 'spoof' } }, RUBRICS)).status < 300, true);
  assert.equal((await post({ op_id: 'node-launch-m', kind: 'launch', payload: LAUNCH })).status < 300, true);
  const mainIds = (await (await open('inbox', { key: SECOND_KEY })).json()).items.map((i) => i.op_id);
  const nodeItems = (await (await openNode('rubrics', 'inbox')).json()).items;
  const nodeIds = nodeItems.map((i) => i.op_id);
  assert.ok(nodeIds.includes('node-say-r1') && nodeIds.includes('node-launch-r'), JSON.stringify(nodeIds));
  assert.ok(!nodeIds.includes('node-say-t1') && !nodeIds.includes('node-launch-m'), JSON.stringify(nodeIds));
  assert.ok(mainIds.includes('node-say-t1') && mainIds.includes('node-launch-m'), JSON.stringify(mainIds));
  assert.ok(!mainIds.includes('node-say-r1') && !mainIds.includes('node-launch-r'), JSON.stringify(mainIds));
  // 记机器名的字段不交给 Covey；页面自己塞的 _node 不算数
  const launch = nodeItems.find((i) => i.op_id === 'node-launch-r');
  assert.equal(launch.payload._node, undefined);
  assert.equal(launch.payload.workspace, 'workspace');
  assert.equal((await (await openNode('spoof', 'inbox')).json()).items.length, 0);
  // 跨节点 ack 隔离：副节点不能回执主节点或其他副节点的指令，主节点也不能回执副节点的指令
  const crossPeerAckMain = await openNode('rubrics', 'ack', {
    method: 'POST',
    body: { results: [{ op_id: 'node-launch-m', state: 'done', message: '越权回执主节点' }] },
  });
  assert.equal((await crossPeerAckMain.json()).updated, 0);
  const crossOtherPeerAck = await openNode('win-pc', 'ack', {
    method: 'POST',
    body: { results: [{ op_id: 'node-launch-r', state: 'done', message: '越权回执 rubrics' }] },
  });
  assert.equal((await crossOtherPeerAck.json()).updated, 0);
  const crossMainAckPeer = await open('ack', {
    method: 'POST',
    key: SECOND_KEY,
    body: { results: [{ op_id: 'node-launch-r', state: 'done', message: '主节点越权回执 rubrics' }] },
  });
  assert.equal((await crossMainAckPeer.json()).updated, 0);
  assert.equal((await (await api('/api/outbox/node-launch-r', { cookie })).json()).state, 'new');
  assert.equal((await (await api('/api/outbox/node-launch-m', { cookie })).json()).state, 'new');

  // 数据机回执后，页面看到结果
  const ack = await openNode('rubrics', 'ack', { method: 'POST', body: { results: [{ op_id: 'node-launch-r', state: 'done', message: '开了 T2' }] } });
  assert.equal((await ack.json()).updated, 1);
  const st = await (await api('/api/outbox/node-launch-r', { cookie })).json();
  assert.equal(st.state, 'done');
});

test('多台机器：删数据只删自己机器的', async () => {
  const cookie = approved.session;
  const del = async (node, items) => (node ? openNode(node, 'upsert', { method: 'POST', body: { items: [], deleted: items } })
    : open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [], deleted: items } })).then((r) => r.json());
  assert.equal((await del('rubrics', [{ type: 'topic', key: 't1' }, { type: 'turn', key: 't1:1' }, { type: 'project', key: 'p1' }])).deleted, 0);
  assert.equal((await del('', [{ type: 'topic', key: 'r1' }, { type: 'question', key: 'rq1' }])).deleted, 0);
  const main = await (await api('/api/snapshot', { cookie })).json();
  assert.ok(main.topics.some((t) => t.key === 't1') && main.projects.some((p) => p.key === 'p1'));
  assert.equal((await del('rubrics', [{ type: 'question', key: 'rq1' }, { type: 'topic', key: 'r1' }])).deleted, 2);
  const node = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  assert.deepEqual(node.topics, []);
});

test('多台机器：数据机推来的管家和负责人不收，大厅管家始终归主节点', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  const mainUp = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'b-main', rev: 'bm1', data: { title: '管家', state: '空闲', kind: 'butler', workspace: 'workspace', updated_at: now - 100 } },
        { type: 'turn', key: 'b-main:1', rev: 'bm1', data: { topic_key: 'b-main', seq: 1, role: 'agent', status: 'done', body: '主节点管家在线', ended_at: now - 100 } },
      ],
    },
  });
  assert.equal(mainUp.status < 300, true, await mainUp.clone().text());
  // 数据机推一个更新的管家和负责人：后端必须跳过，不能抢走大厅的管家
  const peerUp = await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'b-rubrics', rev: 'br1', data: { title: '管家', state: '空闲', kind: 'butler', workspace: 'workspace', updated_at: now + 100 } },
        { type: 'topic', key: 'l-rubrics', rev: 'lr1', data: { title: '负责人', state: '空闲', kind: 'lead', workspace: 'workspace', updated_at: now + 100 } },
      ],
    },
  });
  assert.equal(peerUp.status < 300, true, await peerUp.clone().text());
  const peerRes = await peerUp.json();
  assert.equal(peerRes.upserted, 0);
  assert.equal(peerRes.skipped, 2);

  const room = await (await api('/api/room', { cookie })).json();
  assert.equal(room.butler_key, 'b-main');
  const nodeSnap = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  assert.equal(nodeSnap.butler_key, null);
  assert.deepEqual(nodeSnap.topics, []);

  // 网页在大厅给管家发话，必须进入主节点收件箱而非数据机
  const post = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'node-butler-say', kind: 'say', topic_key: room.butler_key, payload: { text: '找一下文档', room: true } },
  });
  assert.equal(post.status < 300, true, await post.clone().text());
  const mainIds = (await (await open('inbox', { key: SECOND_KEY })).json()).items.map((i) => i.op_id);
  const peerIds = (await (await openNode('rubrics', 'inbox')).json()).items.map((i) => i.op_id);
  assert.ok(mainIds.includes('node-butler-say'), JSON.stringify(mainIds));
  assert.ok(!peerIds.includes('node-butler-say'), JSON.stringify(peerIds));
});

test('额度启用后，主人能提交刷新并读到发布的额度', async () => {
  const cookie = approved.session;
  const quota = { id: 'codex', name: 'Codex', status: 'ok', updatedAt: 1795900000, stale: false,
    windows: [{ id: 'week', label: '每周', remainingPct: 75, resetsAt: null }], balances: [] };
  const push = async (key, rev, data) => {
    const res = await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [{ type: 'settings', key, rev, data }] } });
    assert.ok(res.ok, await res.text());
  };
  const usage = { history: { days: [{ date: '2026-11-28' }] } };
  await push('usage', 'usage-off', usage);
  await push('resource_quota', 'quota-data', { resources: [quota] });
  assert.equal((await (await api('/api/usage', { cookie })).json()).resourceQuota, undefined);
  await push('usage', 'usage-on', { ...usage, resource_quota_enabled: true });
  assert.deepEqual((await (await api('/api/usage', { cookie })).json()).resourceQuota, [quota]);
  const body = { op_id: 'quota-test', kind: 'quota_refresh', payload: {} };
  assert.equal((await api('/api/outbox', { method: 'POST', body })).status, 401);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { ...body, payload: { source: 'codex' } } })).status, 400);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { ...body, payload: { skip: 'codex' } } })).status, 400);
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body: { ...body, op_id: 'quota-skip', payload: { skip: ['claude_share'] } } })).ok);
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body })).ok);
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((item) => item.op_id === body.op_id && item.kind === body.kind));
});

test('多台机器（M1 + M2）：拒绝数据机推来的管家/负责人轮次与问题、禁止跨机器同 key 覆盖、支持同批先推轮次后推话题、子 Agent 返回 parent.node', async () => {
  const cookie = approved.session;
  const now = Math.floor(Date.now() / 1000) + 100;

  // 1) 数据机推管家或负责人的 turn / question（含指向主节点管家 b-main 的）：一律拒绝，upserted === 0
  const peerSpecial = await (await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'b-rubrics-2', rev: 'r1', data: { title: '数据机管家', state: '空闲', kind: 'butler', updated_at: now } },
        { type: 'turn', key: 'b-rubrics-2:1', rev: 'r1', data: { topic_key: 'b-rubrics-2', seq: 1, role: 'agent', status: 'done', body: '不该落库', ended_at: now } },
        { type: 'question', key: 'q-rubrics-butler', rev: 'r1', data: { topic_key: 'b-rubrics-2', questions: [], state: 'open' } },
        { type: 'turn', key: 'b-main:99', rev: 'r1', data: { topic_key: 'b-main', seq: 99, role: 'agent', status: 'done', body: '抢写主管家', ended_at: now } },
        { type: 'question', key: 'q-hijack-main-butler', rev: 'r1', data: { topic_key: 'b-main', questions: [], state: 'open' } },
      ],
    },
  })).json();
  assert.equal(peerSpecial.upserted, 0, JSON.stringify(peerSpecial));
  const mainRoom = await (await api('/api/room', { cookie })).json();
  assert.equal(mainRoom.turns.some((t) => t.key === 'b-main:99' || t.key === 'b-rubrics-2:1'), false);

  // 2) 跨机器同 key 防覆盖：主节点行不能被数据机改写，数据机行也不能被主节点改写
  const seedMain = await (await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'm1-main-t', rev: 'v1', data: { title: '主节点原题', state: '在做', number: 501, updated_at: now } },
        { type: 'turn', key: 'm1-main-t:1', rev: 'v1', data: { topic_key: 'm1-main-t', seq: 1, role: 'agent', status: 'done', body: '主节点正文', ended_at: now } },
        { type: 'question', key: 'm1-main-q', rev: 'v1', data: { topic_key: 'm1-main-t', questions: [{ id: 'q1', header: 'H', question: '主节点问题' }], state: 'open' } },
      ],
    },
  })).json();
  assert.equal(seedMain.upserted, 3);

  const collideFromPeer = await (await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'm1-main-t', rev: 'v2', data: { title: '数据机篡改', state: '空闲', number: 501, updated_at: now + 10 } },
        { type: 'turn', key: 'm1-main-t:1', rev: 'v2', data: { topic_key: 'm1-main-t', seq: 1, role: 'agent', status: 'done', body: '数据机篡改正文', ended_at: now + 10 } },
        { type: 'question', key: 'm1-main-q', rev: 'v2', data: { topic_key: 'm1-main-t', questions: [{ id: 'q1', header: 'H', question: '篡改问题' }], state: 'open' } },
      ],
    },
  })).json();
  assert.equal(collideFromPeer.upserted, 0, JSON.stringify(collideFromPeer));

  const mainSnapAfter = await (await api('/api/snapshot', { cookie })).json();
  assert.equal(mainSnapAfter.topics.find((t) => t.key === 'm1-main-t')?.title, '主节点原题');
  assert.equal(mainSnapAfter.questions.find((q) => q.token === 'm1-main-q')?.questions?.[0]?.question, '主节点问题');
  const mainTurnsAfter = await (await api('/api/topics/m1-main-t/turns', { cookie })).json();
  assert.equal(mainTurnsAfter.turns.find((t) => t.key === 'm1-main-t:1')?.body, '主节点正文');

  // 3) 数据机同一批同时推新普通话题 + turn + question，且 turn/question 在 items 数组里排在 topic 前面：全部成功并标记 node=rubrics
  const batchPeer = await (await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'turn', key: 'm1-peer-t:1', rev: 'p1', data: { topic_key: 'm1-peer-t', seq: 1, role: 'agent', status: 'done', body: '数据机首轮', ended_at: now + 20 } },
        { type: 'question', key: 'm1-peer-q', rev: 'p1', data: { topic_key: 'm1-peer-t', questions: [{ id: 'q1', header: 'H', question: '数据机提问' }], state: 'open' } },
        {
          type: 'topic',
          key: 'm1-peer-t',
          rev: 'p1',
          data: {
            title: '数据机新话题',
            state: '等你',
            number: 502,
            workspace: 'workspace',
            updated_at: now + 20,
            subagents: [{ thread_id: 'sa-rubrics-1', name: '探索器', status: 'completed', task: '查日志', updated_at: now + 20 }],
          },
        },
        { type: 'turn', key: 'subagent:sa-rubrics-1:1', rev: 'p1', data: { topic_key: 'subagent:sa-rubrics-1', seq: 1, role: 'agent', status: 'done', body: '子 Agent 结论', ended_at: now + 20 } },
      ],
    },
  })).json();
  assert.equal(batchPeer.upserted, 4, JSON.stringify(batchPeer));

  // 反向同 key 覆盖检查：主节点尝试写 m1-peer-t / m1-peer-t:1 / m1-peer-q 也必须被拒（0 覆盖）
  const collideFromMain = await (await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'm1-peer-t', rev: 'p2', data: { title: '主节点反向篡改', state: '空闲', number: 502, updated_at: now + 30 } },
        { type: 'turn', key: 'm1-peer-t:1', rev: 'p2', data: { topic_key: 'm1-peer-t', seq: 1, role: 'agent', status: 'done', body: '反向篡改正文', ended_at: now + 30 } },
        { type: 'question', key: 'm1-peer-q', rev: 'p2', data: { topic_key: 'm1-peer-t', questions: [{ id: 'q1', header: 'H', question: '反向篡改问题' }], state: 'open' } },
      ],
    },
  })).json();
  assert.equal(collideFromMain.upserted, 0, JSON.stringify(collideFromMain));

  const peerSnap = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  const peerTopic = peerSnap.topics.find((t) => t.key === 'm1-peer-t');
  assert.equal(peerTopic?.title, '数据机新话题');
  assert.equal(peerTopic?.node, 'rubrics');
  assert.equal(peerSnap.questions.find((q) => q.token === 'm1-peer-q')?.questions?.[0]?.question, '数据机提问');
  const peerTurns = await (await api('/api/topics/m1-peer-t/turns', { cookie, headers: RUBRICS })).json();
  assert.equal(peerTurns.turns.find((t) => t.key === 'm1-peer-t:1')?.body, '数据机首轮');

  // 4) M2：GET /api/subagents/:threadId 返回数据机父话题的 parent.node === 'rubrics' 及其轮次
  const saRes = await api('/api/subagents/sa-rubrics-1', { cookie });
  assert.equal(saRes.status, 200, await saRes.clone().text());
  const saBody = await saRes.json();
  assert.equal(saBody.parent.key, 'm1-peer-t');
  assert.equal(saBody.parent.node, 'rubrics');
  assert.equal(saBody.turns.length, 1);
  assert.equal(saBody.turns[0].body, '子 Agent 结论');
});

test('专项页的负责人对话（T1144）：/api/room?project= 只取该专项分页与增量，且严格保持主节点隔离', async () => {
  const cookie = approved.session;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const t1 = Math.floor(Date.now() / 1000) + 1000;
  const turn = (key, topic, seq, role, at, extra = {}) => ({
    type: 'turn',
    key,
    rev: 'r',
    data: {
      topic_key: topic,
      seq,
      role,
      status: 'done',
      body: key,
      ...(role === 'owner' ? { started_at: at } : { started_at: at - 2, ended_at: at }),
      ...extra,
    },
  });
  const toLead = [{ key: 'lead9', kind: 'lead', number: 0, title: '专项九 负责人', project_key: 'p9', how: '' }];
  const up = await (await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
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
        turn('b-main:11', 'b-main', 11, 'owner', t1 + 50),
        turn('b-main:12', 'b-main', 12, 'agent', t1 + 55, { handed: toLead }),
        turn('b-main:13', 'b-main', 13, 'owner', t1 + 60),
        turn('b-main:14', 'b-main', 14, 'agent', t1 + 65, { handed: [{ key: 't81', kind: 'topic', number: 81, title: '', project_key: 'p8', how: '' }] }),
        ...[2, 3, 4].map((n) => turn(`t81:${n}`, 't81', n, 'agent', t1 + 98 + n, { relayed_at: t1 + 100 + n })),
        { type: 'collab', key: 'c91', rev: 'r', data: { integrator: 't91', helpers: [], state: 'open', updated_at: t1 } },
        { type: 'collab', key: 'c92', rev: 'r', data: { integrator: 't81', helpers: ['lead9'], state: 'open', updated_at: t1 } },
        { type: 'collab', key: 'c81', rev: 'r', data: { integrator: 't81', helpers: ['t9'], state: 'open', updated_at: t1 } },
      ],
    },
  })).json();
  assert.equal(up.upserted, 20, JSON.stringify(up));

  // 数据机推同 project_key=p9 的普通话题和 relayed_at 轮次：绝不能漏进大厅或 /api/room?project=p9
  const peerLeak = await (await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        { type: 'topic', key: 'peer-p9-t', rev: 'r', data: { title: '数据机伪专项话题', state: '空闲', number: 99, project_key: 'p9', updated_at: t1 + 120 } },
        turn('peer-p9-t:1', 'peer-p9-t', 1, 'agent', t1 + 118, { relayed_at: t1 + 120 }),
      ],
    },
  })).json();
  assert.equal(peerLeak.upserted, 2);

  for (const [id, topic] of [['say-p9', 'lead9'], ['say-p8', 't81']]) {
    const r = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: id, kind: 'say', topic_key: topic, payload: { text: id, room: true } } });
    assert.ok(r.ok, await r.text());
  }

  const hall = await (await api('/api/room?limit=3', { cookie })).json();
  assert.deepEqual(hall.turns.map((t) => t.key), ['t81:4', 't81:3', 't81:2']);
  assert.equal(hall.turns.some((t) => t.key === 'peer-p9-t:1'), false);

  const p1 = await (await api('/api/room?project=p9&limit=3', { cookie })).json();
  assert.deepEqual([p1.turns.map((t) => t.key), p1.has_more], [['b-main:12', 'b-main:11', 't91:1'], true]);
  assert.equal(p1.butler_key, 'b-main');
  assert.ok(typeof p1.cursor === 'string');
  assert.deepEqual(p1.outbox.map((o) => o.op_id), ['say-p9']);
  assert.deepEqual(p1.collabs.map((c) => c.key).sort(), ['c91', 'c92']);
  const p2 = await (await api(`/api/room?project=p9&limit=3&before=${t1 + 30}`, { cookie })).json();
  assert.deepEqual([p2.turns.map((t) => t.key), p2.has_more, p2.cursor], [['lead9:2', 'lead9:1'], false, null]);
  const whole = await (await api('/api/room?project=p9', { cookie })).json();
  assert.deepEqual([whole.turns.map((t) => t.key), whole.has_more], [['b-main:12', 'b-main:11', 't91:1', 'lead9:2', 'lead9:1'], false]);

  await open('upsert', { method: 'POST', key: SECOND_KEY, body: { items: [turn('b-main:15', 'b-main', 15, 'owner', t1 + 200)] } });
  const head = await (await api('/api/room?project=p9&limit=40', { cookie })).json();
  assert.ok(!head.turns.some((t) => t.key === 'b-main:15'));
  const hallMarkCursor = (await (await api('/api/room?limit=40', { cookie })).json()).cursor;
  assert.ok(hallMarkCursor >= head.cursor);
  const mark = new Date().toISOString();
  assert.ok(Date.parse(mark) - Date.parse(hallMarkCursor) >= 55_000, '房间游标往前留 60 秒重叠防并发漏行');
  await sleep(50);
  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        turn('b-main:16', 'b-main', 16, 'agent', t1 + 210, { handed: toLead }),
        turn('lead9:4', 'lead9', 4, 'agent', t1 + 205),
        turn('lead9:5', 'lead9', 5, 'event', t1 + 206),
        turn('t81:5', 't81', 5, 'agent', t1 + 207, { relayed_at: t1 + 208 }),
      ],
    },
  });
  const inc = await (await api(`/api/room?project=p9&after=${encodeURIComponent(mark)}`, { cookie })).json();
  assert.deepEqual(inc.turns.map((t) => t.key).sort(), ['b-main:15', 'b-main:16', 'lead9:4']);
  assert.equal('has_more' in inc, false);
  assert.ok(inc.cursor > hallMarkCursor);

  const none = await (await api('/api/room?project=nope&limit=5', { cookie })).json();
  assert.deepEqual([none.turns, none.outbox, none.has_more], [[], [], false]);
  assert.equal((await api('/api/room?project=', { cookie })).status, 400);
  assert.equal((await api('/api/room?project=a&project=b', { cookie })).status, 400);
  assert.equal((await api(`/api/room?project=${'x'.repeat(129)}`, { cookie })).status, 400);
});

test('停止状态与话题置顶（v58 stopping + v59 topic_pin / pinned_at）：快照透传、参数校验、多节点路由', async () => {
  const cookie = approved.session;
  const now = Math.floor(Date.now() / 1000) + 2000;

  await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        {
          type: 'topic',
          key: 'stop-pin-main',
          rev: 's1',
          data: {
            title: '正在停且置顶的话题',
            state: '在做',
            number: 601,
            pinned_at: 1700000123.5,
            progress: { phase: '跑单测', stopping: true },
            updated_at: now,
          },
        },
        {
          type: 'turn',
          key: 'stop-pin-main:1',
          rev: 's1',
          data: { topic_key: 'stop-pin-main', seq: 1, role: 'agent', status: 'running', stopping: true, body: '', started_at: now - 5 },
        },
      ],
    },
  });
  await openNode('rubrics', 'upsert', {
    method: 'POST',
    body: {
      items: [
        {
          type: 'topic',
          key: 'pin-peer-1',
          rev: 'sp1',
          data: { title: '数据机置顶话题', state: '空闲', number: 602, pinned_at: 1700000456, updated_at: now },
        },
      ],
    },
  });

  const mainSnap = await (await api('/api/snapshot', { cookie })).json();
  const mainT = mainSnap.topics.find((t) => t.key === 'stop-pin-main');
  assert.equal(mainT?.pinned_at, 1700000123.5);
  assert.equal(mainT?.progress?.stopping, true);
  const turnsRes = await (await api('/api/topics/stop-pin-main/turns', { cookie })).json();
  assert.equal(turnsRes.turns[0]?.stopping, true);

  const peerSnap = await (await api('/api/snapshot', { cookie, headers: RUBRICS })).json();
  assert.equal(peerSnap.topics.find((t) => t.key === 'pin-peer-1')?.pinned_at, 1700000456);

  // stop 的 payload.room 校验
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'stop-room-ok', kind: 'stop', topic_key: 'lead9', payload: { room: true } } })).ok);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'stop-room-bad', kind: 'stop', topic_key: 'lead9', payload: { room: 'yes' } } })).status, 400);

  // topic_pin 校验与多节点路由
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'pin-ok-1', kind: 'topic_pin', topic_key: 'stop-pin-main', payload: { pinned: true } } })).ok);
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'pin-ok-2', kind: 'topic_pin', topic_key: 'stop-pin-main', payload: { pinned: true, at: 120 } } })).ok);
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'pin-ok-3', kind: 'topic_pin', topic_key: 'stop-pin-main', payload: { pinned: false } } })).ok);
  assert.ok((await api('/api/outbox', { method: 'POST', cookie, headers: RUBRICS, body: { op_id: 'pin-peer-op', kind: 'topic_pin', topic_key: 'pin-peer-1', payload: { pinned: true } } })).ok);

  for (const badPayload of [{}, { pinned: 'yes' }, { pinned: true, at: -5 }, { pinned: false, extra: 1 }]) {
    const r = await api('/api/outbox', { method: 'POST', cookie, body: { op_id: `pin-bad-${Math.random()}`, kind: 'topic_pin', topic_key: 'stop-pin-main', payload: badPayload } });
    assert.equal(r.status, 400, JSON.stringify(badPayload));
  }
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'pin-no-topic', kind: 'topic_pin', payload: { pinned: true } } })).status, 400);
  assert.equal((await api('/api/outbox', { method: 'POST', cookie, body: { op_id: 'pin-with-proj', kind: 'topic_pin', topic_key: 'stop-pin-main', project_key: 'p9', payload: { pinned: true } } })).status, 400);

  const mainInbox = (await (await open('inbox', { key: SECOND_KEY })).json()).items.map((i) => i.op_id);
  const peerInbox = (await (await openNode('rubrics', 'inbox')).json()).items.map((i) => i.op_id);
  assert.ok(mainInbox.includes('pin-ok-1') && !peerInbox.includes('pin-ok-1'));
  assert.ok(peerInbox.includes('pin-peer-op') && !mainInbox.includes('pin-peer-op'));
});

test('行事偏好走设置发件，主快照只带称呼，旧设置没有称呼也可读', async () => {
  const cookie = approved.session;
  const profile = { name: '文若', persona: '荀彧', traits: '只写在偏好里的补充' };
  const save = (values) => api('/api/outbox', { method: 'POST', cookie,
    body: { op_id: 'save-steward', kind: 'settings', payload: { what: 'steward_profile', ...values } } });
  assert.equal((await save({ ...profile, traits: [] })).status, 400);
  assert.ok((await save(profile)).ok);
  const items = (await (await open('inbox', { key: SECOND_KEY })).json()).items;
  assert.deepEqual(items.find((row) => row.op_id === 'save-steward').payload, { what: 'steward_profile', ...profile });
  for (const [rev, steward] of [['named', profile], ['old', { rows: [] }]]) {
    const up = await open('upsert', { method: 'POST', key: SECOND_KEY, body: {
      items: [{ type: 'settings', key: 'settings', rev, data: { config: { steward } } }],
    } });
    assert.ok(up.ok);
    const snap = await (await api('/api/snapshot', { cookie })).json();
    assert.equal(snap.steward_name, steward.name);
    assert.ok(!JSON.stringify(snap).includes(profile.traits));
  }
});

test('v63 流式直推与 SSE：gzip turn-live → /stream 实时帧 → /turns?live_only=1 热叠加 → stop_and_retry/switch 发件', async () => {
  const cookie = approved.session;
  const now = Date.now() / 1000;
  // 未登录不可订阅 SSE
  assert.equal((await api('/api/topics/t_sse/stream')).status, 401);

  // 写入话题与运行中轮次
  const seed = await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 't_sse', rev: 'r1', data: { title: '流式直推测试', state: '在做', number: 99, updated_at: now } },
        { type: 'turn', key: 't_sse:1', rev: 'r1', data: { topic_key: 't_sse', seq: 1, role: 'agent', status: 'running', body: '', job_id: 'job-sse-1', started_at: now } },
      ],
    },
  });
  assert.equal(seed.status < 300, true);

  // 建立真实 HTTP SSE 连接并解析帧
  const ac = new AbortController();
  const sseRes = await fetch(`${base}/api/topics/t_sse/stream`, {
    headers: { 'user-agent': CHROME_MAC, cookie },
    signal: ac.signal,
  });
  assert.equal(sseRes.status, 200);
  assert.match(sseRes.headers.get('content-type') || '', /text\/event-stream/u);
  assert.equal(sseRes.headers.get('x-accel-buffering'), 'no');
  const reader = sseRes.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  const frames = [];
  const nextFrame = async (timeoutMs = 5000) => {
    const deadline = Date.now() + timeoutMs;
    while (frames.length === 0) {
      const left = deadline - Date.now();
      if (left <= 0) throw new Error(`等待 SSE 帧超时，当前缓冲：${buf}`);
      const chunk = await Promise.race([
        reader.read(),
        new Promise((_, rej) => setTimeout(() => rej(new Error('SSE read timeout')), left)),
      ]);
      if (chunk.done) break;
      buf += dec.decode(chunk.value, { stream: true });
      for (;;) {
        const idx = buf.indexOf('\n\n');
        if (idx < 0) break;
        const raw = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        if (!raw || raw.startsWith(':')) continue;
        let event = 'message';
        let data = '';
        for (const line of raw.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim();
          else if (line.startsWith('data:')) data += line.slice(5).trim();
        }
        frames.push({ event, data: data ? JSON.parse(data) : null });
      }
    }
    return frames.shift();
  };

  try {
    // 1. 建连立即收到 event: connected
    const connected = await nextFrame();
    assert.equal(connected.event, 'connected');
    assert.equal(connected.data.topic_key, 't_sse');

    // 2. 通过 gzip POST /openapi/sync/turn-live 推送增量思考与文本
    const gzPayload = gzipSync(Buffer.from(JSON.stringify({
      items: [{
        topic_key: 't_sse',
        turn_seq: 1,
        job_id: 'job-sse-1',
        live_seq: 1,
        live_stage: { code: 'streaming', since: now },
        delta_text_offset: 0,
        delta_text: '你好，流式世界',
        metrics: { tps: 42.5, output_tokens: 18, ttft_ms: 620 },
      }],
    })));
    const pushRes = await fetch(`${base}/openapi/sync/turn-live`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${SECOND_KEY}`,
        'content-type': 'application/json',
        'content-encoding': 'gzip',
      },
      body: gzPayload,
    });
    assert.equal(pushRes.status < 300, true, await pushRes.clone().text());
    const pushBody = await pushRes.json();
    assert.equal(pushBody.ok, true);
    assert.equal(pushBody.accepted, 1);
    assert.deepEqual(pushBody.capabilities, ['turn_live', 'sse_v1']);

    // 3. SSE 客户端实时收到 event: live
    const liveFrame = await nextFrame();
    assert.equal(liveFrame.event, 'live');
    assert.equal(liveFrame.data.topic_key, 't_sse');
    assert.equal(liveFrame.data.live_seq, 1);
    assert.equal(liveFrame.data.delta_text, '你好，流式世界');
    assert.equal(liveFrame.data.metrics.tps, 42.5);

    // 4. 降级快查接口 /api/topics/t_sse/turns?live_only=1 立即命中内存热态叠加
    const liveOnlyRes = await api('/api/topics/t_sse/turns?live_only=1', { cookie });
    assert.equal(liveOnlyRes.status, 200);
    const liveOnlyBody = await liveOnlyRes.json();
    assert.equal(liveOnlyBody.turns.length, 1);
    assert.equal(liveOnlyBody.turns[0].body, '你好，流式世界');
    assert.equal(liveOnlyBody.turns[0].live_seq, 1);
    assert.equal(liveOnlyBody.turns[0].live_stage.code, 'streaming');

    // 5. 推送终态 turn-live -> SSE 收到 event: done
    const doneRes = await open('turn-live', {
      method: 'POST',
      key: SECOND_KEY,
      body: {
        items: [{
          topic_key: 't_sse',
          turn_seq: 1,
          job_id: 'job-sse-1',
          live_seq: 2,
          status: 'done',
          delta_text_offset: 7,
          delta_text: '！',
        }],
      },
    });
    assert.equal(doneRes.status < 300, true);
    const doneFrame = await nextFrame();
    assert.equal(doneFrame.event, 'done');
    assert.equal(doneFrame.data.status, 'done');
  } finally {
    ac.abort();
    await reader.cancel().catch(() => undefined);
  }

  // 6. 新原子发件：stop_and_retry 与 stop_and_switch 均可正常入箱
  const sr = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'sr-1', kind: 'stop_and_retry', topic_key: 't_sse', payload: { reason: 'slow' } },
  });
  assert.equal(sr.status < 300, true, await sr.clone().text());
  const sw = await api('/api/outbox', {
    method: 'POST',
    cookie,
    body: { op_id: 'sw-1', kind: 'stop_and_switch', topic_key: 't_sse', payload: { harness: 'codex', model: 'o3', resend_prompt: true } },
  });
  assert.equal(sw.status < 300, true, await sw.clone().text());
  const inbox = await (await open('inbox', { key: SECOND_KEY })).json();
  assert.ok(inbox.items.some((i) => i.op_id === 'sr-1' && i.kind === 'stop_and_retry'));
  assert.ok(inbox.items.some((i) => i.op_id === 'sw-1' && i.kind === 'stop_and_switch'));
});

test('v63 兼容可选字段 handed_back：透传、压单行截断至 120 字、空白剔除', async () => {
  const cookie = approved.session;
  const t0 = Math.floor(Date.now() / 1000) - 60;
  const longLine = `已交回「${'长'.repeat(130)}」\n负责人续推，无需你操作`;
  const up = await (await open('upsert', {
    method: 'POST',
    key: SECOND_KEY,
    body: {
      items: [
        { type: 'topic', key: 'thb', rev: 'r1', data: { title: '交回测试话题', state: '空闲', number: 441, updated_at: t0 } },
        { type: 'turn', key: 'thb:1', rev: 'r1', data: { topic_key: 'thb', seq: 1, role: 'agent', status: 'done', body: 'ok1', started_at: t0, ended_at: t0 + 1, handed_back: '已交回「专项A」负责人续推，无需你操作' } },
        { type: 'turn', key: 'thb:2', rev: 'r1', data: { topic_key: 'thb', seq: 2, role: 'agent', status: 'done', body: 'ok2', started_at: t0 + 2, ended_at: t0 + 3, handed_back: longLine } },
        { type: 'turn', key: 'thb:3', rev: 'r1', data: { topic_key: 'thb', seq: 3, role: 'agent', status: 'done', body: 'ok3', started_at: t0 + 4, ended_at: t0 + 5, handed_back: '   \n\t  ' } },
      ],
    },
  })).json();
  assert.equal(up.upserted, 4);
  const got = await (await api('/api/topics/thb/turns', { cookie })).json();
  const byKey = Object.fromEntries((got.turns || []).map((t) => [t.key, t]));
  assert.equal(byKey['thb:1']?.handed_back, '已交回「专项A」负责人续推，无需你操作');
  assert.ok(byKey['thb:2']?.handed_back && !byKey['thb:2'].handed_back.includes('\n'));
  assert.equal(byKey['thb:2'].handed_back.length, 121);
  assert.ok(byKey['thb:2'].handed_back.endsWith('…'));
  assert.equal('handed_back' in (byKey['thb:3'] || {}), false);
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
  const port = await takePort();
  const out = [];
  const c = spawn(process.execPath, [MAIN], {
    cwd: WEB,
    env: { ...process.env, COVEY_WEB_PORT: String(port), COVEY_WEB_DB_DIR: join(root, 'db'), COVEY_WEB_KEY_FILE: keyFile, COVEY_WEB_STATIC_DIR: join(root, 'client'), DATABASE_URL: '', NODE_ENV: 'production', ...env },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  c.stdout.on('data', (d) => out.push(String(d)));
  c.stderr.on('data', (d) => out.push(String(d)));
  extra.push(c);
  const url = `http://127.0.0.1:${port}`;
  const t0 = Date.now();
  for (;;) {
    try {
      await fetch(`${url}/healthz`);
      break;
    } catch {
      if (Date.now() - t0 > 60000) throw new Error(`额外服务没起来：${out.join('')}`);
      await new Promise((r) => setTimeout(r, 200));
    }
  }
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
