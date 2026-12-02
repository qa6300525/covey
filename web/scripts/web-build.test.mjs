// 认出没刷新的旧页面（T1122）：构建时刻写进页面、服务端读出同一个数带在响应头里，页面比较；旧页面发的话服务端拦下。
// 跑：npm run test:webbuild
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as W from '../shared/webBuild.ts';
import * as P from '../client/src/cv/webBuild.ts';
import { webBuildMeta } from '../vite-web-build.ts';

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
