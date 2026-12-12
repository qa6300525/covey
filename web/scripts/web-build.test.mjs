// 认出没刷新的旧页面（T1122）：构建时刻写进页面、服务端读出同一个数带在响应头里，页面比较；旧页面发的话服务端拦下。
// 跑：npm run test:webbuild
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as W from '../shared/webBuild.ts';
import * as P from '../client/src/data/webBuild.ts';
import { buildRev, webBuildMeta } from '../vite-web-build.ts';
import * as S from '../server/modules/workbench/workbench.webbuild.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => readFileSync(join(WEB, rel), 'utf8');
const AT = 1796116736631;

test('构建插件写的 meta，服务端从 index.html 读回同一个数（带引号、压缩后不带引号、属性先后不论）', () => {
  const [tag] = webBuildMeta(AT).transformIndexHtml();
  assert.deepEqual(tag, { tag: 'meta', attrs: { name: 'covey-web-build', content: String(AT) }, injectTo: 'head' });
  assert.equal(W.buildOfHtml(`<head><meta charset="UTF-8"><meta name="covey-web-build" content="${AT}"></head>`), AT);
  assert.equal(W.buildOfHtml(`<meta name=covey-web-build content=${AT}><title>Covey</title>`), AT);
  assert.equal(W.buildOfHtml(`<meta content='${AT}' name='covey-web-build' />`), AT);
  // 别的 meta、没有标记、写坏的：0
  assert.equal(W.buildOfHtml(`<meta name="theme-color" content="${AT}">`), 0);
  assert.equal(W.buildOfHtml('<html><head></head></html>'), 0);
  assert.equal(W.buildOfHtml('<meta name="covey-web-build" content="soon">'), 0);
  assert.equal(W.buildOfHtml('<meta name="covey-web-build-x" content="1796116736631">'), 0);
});

test('头里的构建时刻：数字或数字串，axios 给的数组取第一个，别的都是 0', () => {
  assert.equal(W.buildOf(String(AT)), AT);
  assert.equal(W.buildOf(` ${AT} `), AT);
  assert.equal(W.buildOf(AT), AT);
  assert.equal(W.buildOf([String(AT)]), AT);
  for (const bad of [undefined, null, '', 'abc', '12', -5, 1.5, {}, `${AT}x`]) assert.equal(W.buildOf(bad), 0, String(bad));
});

test('旧页面：两边都认得、服务端的新才算；服务端旧（发版时新旧实例并存）或任一边没有标记都不算', () => {
  assert.equal(W.behind(AT, AT + 1), true);
  assert.equal(W.behind(AT, AT), false);
  assert.equal(W.behind(AT + 1, AT), false);
  assert.equal(W.behind(0, AT), false);
  assert.equal(W.behind(AT, 0), false);
  assert.equal(W.staleRefusal(String(AT), AT + 60000), W.STALE_WORDS);
  assert.equal(W.staleRefusal(String(AT), AT), '');
  assert.equal(W.staleRefusal(undefined, AT), '');  // 加标记之前的页面不带头：认不出，不拦
});

test('页面：记下服务端的版本（只往新的记），比自己的新就是旧页面；发件带自己的构建时刻', () => {
  P.resetWebBuild(AT, 0);
  assert.equal(P.isStale(), false);
  assert.deepEqual(P.buildHeader(), { 'X-Covey-Web-Build': String(AT) });
  P.noteServed({ 'x-covey-web-build': String(AT) });
  assert.equal(P.isStale(), false);
  P.noteServed({ 'x-covey-web-build': String(AT + 5) });
  assert.equal(P.isStale(), true);
  P.noteServed({ 'x-covey-web-build': String(AT) });  // 旧实例回的不把记下的往回拨
  assert.equal(P.isStale(), true);
  P.noteServed(undefined);
  P.noteServed({});
  assert.equal(P.isStale(), true);
  // 没有标记的页面（开发环境）：不带头、永远不算旧
  P.resetWebBuild(0, AT + 5);
  assert.deepEqual(P.buildHeader(), {});
  assert.equal(P.isStale(), false);
  P.resetWebBuild();
});

test('接线：两份构建配置都写 meta，服务端两个入口都读 index.html，快照和发件带头，发件只拦旧页面的 say', () => {
  for (const f of ['vite.config.ts', 'vite.selfhost.config.ts']) assert.match(read(f), /webBuildMeta\(\)/u, f);
  assert.match(read('server/main.ts'), /loadServedBuild\(join\(process\.cwd\(\), 'dist\/client\/index\.html'\)\)/u);
  assert.match(read('server/selfhost/main.ts'), /loadServedBuild\(join\(cfg\.staticDir, 'index\.html'\)\)/u);
  const ctl = read('server/modules/workbench/workbench.controller.ts');
  const snap = ctl.slice(ctl.indexOf("@Get('snapshot')"), ctl.indexOf("@Get('topics/:key/turns')"));
  assert.match(snap, /stampBuild\(res\)/u);
  const out = ctl.slice(ctl.indexOf("@Post('outbox')"));
  assert.match(out, /body\?\.kind === 'say' \? staleRefusal\(/u);
  assert.match(out, /throw new ConflictException\(stale\)/u);
  const api = read('client/src/api/workbench.ts');
  assert.match(api, /url: '\/api\/outbox', method: 'POST'[^\n]*\.\.\.buildHeader\(\)/u);
  assert.match(api, /url: '\/api\/snapshot'[^]*?noteServed\(res\.headers\)/u);
  assert.match(read('client/src/cv/Shell.tsx'), /useStaleReload\(\);/u);
});

test('妙搭服务端运行时会加载的平台包，它们 require 的东西都装着（T1165：删了没人声明、却被平台包 require 的 @nestjs/config，妙搭发布启动失败）', () => {
  const req = createRequire(join(WEB, 'package.json'));
  req('reflect-metadata');
  for (const p of ['@lark-apaas/fullstack-nestjs-core', '@lark-apaas/nestjs-logger', '@lark-apaas/cache-service']) assert.doesNotThrow(() => req(p), p);
});

const REV = 'c0ffee12' + '0'.repeat(32);

test('v92 构建提交：部署脚本写的 shared/build-meta.json 进页面的第二个 meta，服务端从 index.html 读回同一个提交', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'covey-webrev-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  assert.equal(buildRev(dir), '');  // 没有这个文件（开发环境、本地构建）：不写
  mkdirSync(join(dir, 'shared'));
  writeFileSync(join(dir, W.WEB_REV_FILE), JSON.stringify({ web_rev: REV.toUpperCase() }));
  assert.equal(buildRev(dir), REV);
  for (const bad of ['{', JSON.stringify({ web_rev: 'main' }), JSON.stringify([REV])]) {
    writeFileSync(join(dir, W.WEB_REV_FILE), bad);
    assert.equal(buildRev(dir), '', bad);
  }
  const tags = webBuildMeta(AT, REV).transformIndexHtml();
  assert.deepEqual(tags[1], { tag: 'meta', attrs: { name: 'covey-web-rev', content: REV }, injectTo: 'head' });
  assert.equal(webBuildMeta(AT, '').transformIndexHtml().length, 1);
  assert.equal(W.revOfHtml(`<meta name="covey-web-build" content="${AT}"><meta name="covey-web-rev" content="${REV}">`), REV);
  assert.equal(W.revOfHtml(`<meta name=covey-web-rev content=${REV}>`), REV);
  assert.equal(W.revOfHtml(`<meta name="covey-web-rev" content="nope">`), '');
  assert.equal(W.revOfHtml('<html></html>'), '');
});

test('v92 服务端：/sync 应答带构建提交、构建时刻和最近还来取快照的旧构建标签页数', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'covey-served-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const index = join(dir, 'index.html');
  writeFileSync(index, `<head><meta name="covey-web-build" content="${AT}"><meta name="covey-web-rev" content="${REV}"></head>`);
  assert.equal(S.loadServedBuild(index), AT);
  const now = AT + 1000;
  assert.deepEqual(S.pageVersion(now), { web_rev: REV, web_build: AT, stale_tabs: 0 });
  S.noteTab(String(AT), now);  // 这一版自己的标签页不算
  S.noteTab(String(AT - 5000), now);
  S.noteTab([String(AT - 9000)], now);  // axios 给的数组取第一个
  S.noteTab('junk', now);
  S.noteTab(undefined, now);
  assert.equal(S.pageVersion(now).stale_tabs, 2);
  assert.equal(S.staleTabs(now + S.TAB_SEEN_MS - 1), 2);
  assert.equal(S.staleTabs(now + S.TAB_SEEN_MS + 1), 0);  // 十分钟没来取快照：关掉了，不算
  for (let i = 0; i < S.TAB_BUILDS_MAX + 5; i += 1) S.noteTab(String(AT - 100000 - i), now);
  assert.equal(S.staleTabs(now), S.TAB_BUILDS_MAX);
  S.loadServedBuild(join(dir, 'missing.html'));  // 读不到：什么都不说
  assert.deepEqual(S.pageVersion(now + S.TAB_SEEN_MS + 1), { web_rev: '', web_build: 0, stale_tabs: 0 });
});

test('v92 接线：快照请求带构建时刻、服务端记下，/sync 的两个应答带 pageVersion', () => {
  const api = read('client/src/api/workbench.ts');
  assert.match(api, /url: '\/api\/snapshot'[^\n]*\.\.\.buildHeader\(\)/u);
  const ctl = read('server/modules/workbench/workbench.controller.ts');
  const snap = ctl.slice(ctl.indexOf("@Get('snapshot')"), ctl.indexOf("@Get('topics/:key/turns')"));
  assert.match(snap, /noteTab\(req\.headers\[WEB_BUILD_HEADER\.toLowerCase\(\)\]\)/u);
  const open = read('server/modules/workbench/workbench.openapi.controller.ts');
  assert.ok((open.match(/contract: CONTRACT_VERSION, \.\.\.pageVersion\(\)/gu)?.length ?? 0) >= 2);
  assert.match(read('.gitignore'), /^shared\/build-meta\.json$/mu);
});
