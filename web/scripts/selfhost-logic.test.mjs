// 自托管的纯逻辑：对照码、UA 解析、频控、cookie、令牌哈希、密钥比较（server/selfhost/auth.logic.ts、config.ts）
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync, utimesSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  CODE_ALPHABET, CODE_LENGTH, LoginLimiter, agentLabel, bearerOk, buildCookie, clearCookie, consumePairToken,
  discoverDataHome, inferFeishuEnabledFromManifests, isLoopback, loginStateOf,
  newLoginCode, newToken, pairFileCandidates, parseCookies, parseUserAgent, safeEqual, sha256Hex,
} from '../server/selfhost/auth.logic.ts';
import { isApiPath, isLoginRoute, isOpenapiPath, openapiGuard, openapiNodeOfPath } from '../server/selfhost/guards.ts';
import { KeySource, NodeKeySource, databaseUrlOf, loadConfig, parseNodeKeys } from '../server/selfhost/config.ts';

test('对照码：4 位，只用不易混淆的字符', () => {
  assert.equal(CODE_LENGTH, 4);
  for (const bad of '0O1ILZ5S8B2') assert.ok(!CODE_ALPHABET.includes(bad), bad);
  for (let i = 0; i < 500; i += 1) assert.match(newLoginCode(), /^[ACDEFGHJKMNPQRTUVWXY3467]{4}$/u);
  assert.equal(newLoginCode(() => 0), 'AAAA');
  assert.equal(new Set(Array.from({ length: 50 }, () => newLoginCode())).size > 40, true);
});

test('令牌：够长、不重复；库里存 sha256', () => {
  const a = newToken();
  assert.ok(a.length >= 43);
  assert.notEqual(a, newToken());
  assert.equal(sha256Hex('abc'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
});

test('UA 解析：浏览器和系统', () => {
  const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36';
  assert.equal(agentLabel(parseUserAgent(mac)), 'Chrome · macOS');
  const edge = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0';
  assert.deepEqual(parseUserAgent(edge), { browser: 'Edge', os: 'Windows' });
  const ff = 'Mozilla/5.0 (X11; Linux x86_64; rv:127.0) Gecko/20100101 Firefox/127.0';
  assert.deepEqual(parseUserAgent(ff), { browser: 'Firefox', os: 'Linux' });
  const safari = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';
  assert.deepEqual(parseUserAgent(safari), { browser: 'Safari', os: 'iOS' });
  const andr = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/126.0.0.0 Mobile Safari/537.36';
  assert.deepEqual(parseUserAgent(andr), { browser: 'Chrome', os: 'Android' });
  assert.deepEqual(parseUserAgent(undefined), { browser: '未知浏览器', os: '未知系统' });
  assert.equal(parseUserAgent('curl/8.5.0').browser, 'curl');
  assert.ok(agentLabel(parseUserAgent('x'.repeat(5000))).length < 40);
});

test('频控：同一 IP 30 秒一次、全局待定最多 5 个，被拒的不顺延窗口', () => {
  const l = new LoginLimiter();
  assert.deepEqual(l.check('1.1.1.1', 0, 1000), { ok: true });
  l.record('1.1.1.1', 1000);
  const v = l.check('1.1.1.1', 0, 11000);
  assert.equal(v.ok, false);
  assert.equal(v.reason, 'ip');
  assert.equal(v.retryAfter, 20);
  assert.deepEqual(l.check('2.2.2.2', 0, 11000), { ok: true });
  assert.deepEqual(l.check('1.1.1.1', 0, 31000), { ok: true });
  const p = l.check('3.3.3.3', 5, 50000);
  assert.equal(p.ok, false);
  assert.equal(p.reason, 'pending');
  assert.ok(p.retryAfter >= 1);
  assert.deepEqual(l.check('3.3.3.3', 4, 50000), { ok: true });
});

test('cookie：HttpOnly、SameSite=Lax、https 才加 Secure，30 天', () => {
  const c = buildCookie('covey_session', 'a b/c', { maxAgeSec: 2592000 });
  assert.match(c, /^covey_session=a%20b%2Fc; Path=\/; HttpOnly; SameSite=Lax; Max-Age=2592000$/u);
  assert.ok(!c.includes('Secure'));
  assert.ok(buildCookie('x', 'y', { secure: true }).includes('; Secure'));
  assert.ok(clearCookie('x').includes('Max-Age=0'));
  assert.deepEqual(parseCookies('a=1; covey_session=a%20b; bad; =x; a=2'), { a: '1', covey_session: 'a b' });
  assert.deepEqual(parseCookies(undefined), {});
});

test('登录请求的状态：过期、拒绝、用过', () => {
  assert.equal(loginStateOf('pending', 2000, 1000), 'pending');
  assert.equal(loginStateOf('pending', 2000, 2000), 'expired');
  assert.equal(loginStateOf('approved', 2000, 1000), 'approved');
  assert.equal(loginStateOf('approved', 2000, 3000), 'expired');
  assert.equal(loginStateOf('denied', 2000, 3000), 'denied');
  assert.equal(loginStateOf('used', 2000, 3000), 'used');
});

test('密钥比较：定长、没配一律拒绝、Bearer 格式', () => {
  assert.equal(safeEqual('abc', 'abc'), true);
  assert.equal(safeEqual('abc', 'abd'), false);
  assert.equal(safeEqual('abc', 'abcd'), false);
  assert.equal(bearerOk('Bearer k1', 'k1'), true);
  assert.equal(bearerOk('bearer k1', 'k1'), true);
  assert.equal(bearerOk('Bearer k2', 'k1'), false);
  assert.equal(bearerOk('k1', 'k1'), false);
  assert.equal(bearerOk('Bearer ', 'k1'), false);
  assert.equal(bearerOk(undefined, 'k1'), false);
  assert.equal(bearerOk('Bearer ', ''), false);
  assert.equal(bearerOk('Bearer x', ''), false);
});

test('回环判断', () => {
  for (const a of ['127.0.0.1', '::1', '::ffff:127.0.0.1', '127.1.2.3']) assert.equal(isLoopback(a), true, a);
  for (const a of ['198.51.100.1', '203.0.113.2', '::ffff:198.51.100.1', '', undefined, '128.0.0.1']) assert.equal(isLoopback(a), false, String(a));
});

test('不需登录的只有查询登录模式、发起和轮询登录', () => {
  assert.equal(isLoginRoute('GET', '/api/auth/mode'), true);
  assert.equal(isLoginRoute('GET', '/API/AUTH/mode/'), true);
  assert.equal(isLoginRoute('POST', '/api/auth/mode'), false);
  assert.equal(isLoginRoute('POST', '/api/auth/login-requests'), true);
  assert.equal(isLoginRoute('GET', '/api/auth/login-requests/abc'), true);
  assert.equal(isLoginRoute('GET', '/api/auth/sessions'), false);
  assert.equal(isLoginRoute('POST', '/api/auth/logout'), false);
  assert.equal(isLoginRoute('POST', '/api/auth/login-requests/abc'), false);
  assert.equal(isLoginRoute('GET', '/api/me'), false);
});

test('路径前缀不分大小写：Express 的路由不分，守卫也不能分（/OPENAPI、/Api 换个写法不能绕过）', () => {
  for (const p of ['/openapi/sync/inbox', '/OPENAPI/sync/inbox', '/OpenApi/sync/upsert', '/openapi', '/OPENAPI/']) assert.equal(isOpenapiPath(p), true, p);
  for (const p of ['/openapix/sync', '/assets/openapi', '/']) assert.equal(isOpenapiPath(p), false, p);
  for (const p of ['/api/home', '/API/home', '/Api/topics/x', '/api', '/API/']) assert.equal(isApiPath(p), true, p);
  for (const p of ['/apix', '/app/api', '/']) assert.equal(isApiPath(p), false, p);
  assert.equal(isLoginRoute('POST', '/API/auth/login-requests'), true);
  assert.equal(isLoginRoute('GET', '/API/AUTH/sessions'), false);
});

test('KeySource：读文件、文件换了读到新的、文件没了当没配；环境变量兜底', () => {
  const dir = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'kf-'));
  try {
    const f = join(dir, 'key');
    writeFileSync(f, 'old-key\n');
    const ks = new KeySource({ COVEY_WEB_KEY_FILE: f });
    assert.equal(ks.current(), 'old-key');
    writeFileSync(f, 'new-key\n');
    utimesSync(f, new Date(Date.now() + 5000), new Date(Date.now() + 5000));
    assert.equal(ks.current(), 'new-key');
    rmSync(f);
    assert.equal(ks.current(), '');
    assert.equal(new KeySource({ COVEY_WEB_OPENAPI_KEY: ' envkey ' }).current(), 'envkey');
    assert.equal(new KeySource({}).current(), '');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('外部库：DATABASE_URL 优先，没设时读连接串文件（文件没有或为空就用进程内 PGlite）；默认只听 127.0.0.1', () => {
  const dir = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'db-'));
  try {
    const f = join(dir, 'database-url');
    assert.equal(databaseUrlOf({ COVEY_WEB_DATABASE_URL_FILE: f }), '');
    writeFileSync(f, ' postgres://u:p@127.0.0.1:5432/covey \n', { mode: 0o600 });
    assert.equal(databaseUrlOf({ COVEY_WEB_DATABASE_URL_FILE: f }), 'postgres://u:p@127.0.0.1:5432/covey');
    assert.equal(databaseUrlOf({ DATABASE_URL: 'postgres://direct/db', COVEY_WEB_DATABASE_URL_FILE: f }), 'postgres://direct/db');
    writeFileSync(f, '\n');
    assert.equal(databaseUrlOf({ COVEY_WEB_DATABASE_URL_FILE: f }), '');
    const cfg = loadConfig({});
    assert.equal(cfg.host, '127.0.0.1');
    assert.equal(cfg.port, 18650);
    assert.equal(cfg.databaseUrl, '');
    assert.equal(cfg.allowRemoteOpenapi, false);
    assert.equal(loadConfig({ COVEY_WEB_PORT: '70000' }).port, 18650);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('自托管设备列表支持退出当前设备：调用 POST /api/auth/logout 并清空本地引导与缓存', () => {
  const panel = readFileSync(new URL('../client/src/selfhost/SessionsPanel.tsx', import.meta.url), 'utf8');
  assert.match(panel, /退出当前设备/u);
  assert.match(panel, /\/api\/auth\/logout/u);
  assert.match(panel, /dropBoot\(\)/u);
  assert.match(panel, /clearStored\(\)/u);
  assert.match(panel, /feishu_enabled === false/u);
  assert.match(panel, /需重新在终端确认登录/u);
});

test('纯网页一次性 /pair 令牌发现、原子消费与清单飞书模式推断', () => {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'sh-pair-'));
  try {
    const dbDir = join(root, 'web', 'db');
    const keyFile = join(root, 'web', 'web-openapi.key');
    const stateDir = join(root, 'harness-custom');
    mkdirSync(dbDir, { recursive: true });
    mkdirSync(join(stateDir, 'web'), { recursive: true });
    mkdirSync(join(root, 'bridge-services', 'services'), { recursive: true });

    assert.equal(discoverDataHome(dbDir, keyFile), root);
    assert.equal(inferFeishuEnabledFromManifests(dbDir, keyFile), null);

    // 写入纯网页服务清单（profile 为空且命令无飞书参数）
    writeFileSync(join(root, 'bridge-services', 'services', 's1.json'), JSON.stringify({
      id: 's1',
      desired_state: 'running',
      state_dir: stateDir,
      profile: '',
      command: ['/usr/bin/python3', '-B', '/repo/bin/covey_bridge.py', '--harness', 'unified'],
    }));
    assert.equal(inferFeishuEnabledFromManifests(dbDir, keyFile), false);

    const candidates = pairFileCandidates(dbDir, keyFile);
    const pairFile = join(stateDir, 'web', 'pair-login.json');
    assert.equal(candidates[0], pairFile);

    const nowMs = 1_796_800_000_000;
    const token = 'pair-one-time-token-test-12345';
    writeFileSync(pairFile, JSON.stringify({
      schema_version: 1,
      kind: 'web_pair',
      sha256: sha256Hex(token),
      issued_at: nowMs / 1000,
      expires_at: nowMs / 1000 + 3600,
      used_at: null,
    }));

    assert.deepEqual(consumePairToken(candidates, '   ', nowMs), { ok: false, reason: 'missing' });
    assert.deepEqual(consumePairToken(candidates, 'wrong-token', nowMs), { ok: false, reason: 'invalid' });
    assert.deepEqual(consumePairToken(candidates, token, nowMs + 3601 * 1000), { ok: false, reason: 'expired' });
    assert.deepEqual(consumePairToken(candidates, token, nowMs + 10_000), { ok: true, path: pairFile });
    // 原子落盘 used_at 后不可重放
    assert.deepEqual(consumePairToken(candidates, token, nowMs + 11_000), { ok: false, reason: 'used' });
    const saved = JSON.parse(readFileSync(pairFile, 'utf8'));
    assert.equal(typeof saved.used_at, 'number');

    // 清单切为启用飞书机器人后推断返回 true
    writeFileSync(join(root, 'bridge-services', 'services', 's1.json'), JSON.stringify({
      id: 's1',
      desired_state: 'running',
      state_dir: stateDir,
      profile: 'bot-main',
      command: ['/usr/bin/python3', '-B', '/repo/bin/covey_bridge.py', '--profile', 'bot-main', '--app-id', 'cli_demo'],
    }));
    assert.equal(inferFeishuEnabledFromManifests(dbDir, keyFile), true);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('自托管前端：/pair 登录完成后跳 / 避免白屏，无飞书登录页展示终端 4 位对照码命令', () => {
  const container = readFileSync(new URL('../client/src/selfhost/AppContainer.tsx', import.meta.url), 'utf8');
  assert.match(container, /window\.location\.replace\('\/'\)/u);
  assert.match(container, /shouldReplaceToRoot/u);
  const login = readFileSync(new URL('../client/src/selfhost/LoginPage.tsx', import.meta.url), 'utf8');
  assert.match(login, /\/api\/auth\/mode/u);
  assert.match(login, /covey web approve/u);
  assert.match(login, /pair_error/u);
});

test('主副节点开放接口密钥隔离：NodeKeySource 热重载与 openapiGuard 路径限制', () => {
  assert.equal(openapiNodeOfPath('/openapi/node/win-pc/sync/inbox'), 'win-pc');
  assert.equal(openapiNodeOfPath('/OPENAPI/NODE/Win-PC/SYNC/upsert'), 'win-pc');
  assert.equal(openapiNodeOfPath('/openapi/sync/nodes'), null);
  assert.equal(openapiNodeOfPath('/openapi/node/win-pc/other'), null);

  const parsed = parseNodeKeys('# comment\nwin-pc = win-secret\nrubrics=rub-secret, bad!=x\n');
  assert.deepEqual([...parsed.entries()], [['win-pc', 'win-secret'], ['rubrics', 'rub-secret']]);

  const dir = mkdtempSync(join(tmpdir(), 'covey-node-keys-'));
  try {
    const f = join(dir, 'node-keys.txt');
    writeFileSync(f, 'win-pc=win-secret-1\n');
    const mainKeys = new KeySource({ COVEY_WEB_OPENAPI_KEY: 'main-secret' });
    const nodeKeys = new NodeKeySource({ COVEY_WEB_NODE_KEYS_FILE: f });
    const guard = openapiGuard(mainKeys, false, nodeKeys);

    const run = (path, token) => {
      let status = 200;
      let passed = false;
      const req = { path, headers: token ? { authorization: `Bearer ${token}` } : {}, socket: { remoteAddress: '127.0.0.1' } };
      const res = {
        status(code) { status = code; return this; },
        json() { return this; },
      };
      guard(req, res, () => { passed = true; });
      return { status, passed };
    };

    assert.deepEqual(run('/openapi/sync/nodes', 'main-secret'), { status: 200, passed: true });
    assert.deepEqual(run('/openapi/sync/peers/topics', 'main-secret'), { status: 200, passed: true });
    assert.deepEqual(run('/openapi/node/win-pc/sync/inbox', 'main-secret'), { status: 200, passed: true });

    assert.deepEqual(run('/openapi/node/win-pc/sync/inbox', 'win-secret-1'), { status: 200, passed: true });
    assert.deepEqual(run('/openapi/node/win-pc/sync/upsert', 'win-secret-1'), { status: 200, passed: true });

    assert.deepEqual(run('/openapi/sync/nodes', 'win-secret-1'), { status: 403, passed: false });
    assert.deepEqual(run('/openapi/sync/peers/topics', 'win-secret-1'), { status: 403, passed: false });
    assert.deepEqual(run('/openapi/sync/upsert', 'win-secret-1'), { status: 403, passed: false });
    assert.deepEqual(run('/openapi/node/rubrics/sync/inbox', 'win-secret-1'), { status: 403, passed: false });
    assert.deepEqual(run('/openapi/selfhost/backup', 'win-secret-1'), { status: 403, passed: false });

    assert.deepEqual(run('/openapi/node/win-pc/sync/inbox', 'wrong-key'), { status: 401, passed: false });

    writeFileSync(f, 'win-pc=win-secret-2\n');
    const later = new Date(Date.now() + 5000);
    utimesSync(f, later, later);
    assert.deepEqual(run('/openapi/node/win-pc/sync/inbox', 'win-secret-1'), { status: 401, passed: false });
    assert.deepEqual(run('/openapi/node/win-pc/sync/inbox', 'win-secret-2'), { status: 200, passed: true });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
