// 常用设备的监控图（v50）的纯函数：读数、阈值、曲线分段、悬停找点、画不画图。
// 跑：node --import ./scripts/alias.mjs --test scripts/device-monitor.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as M from '../client/src/cv/deviceMonitor.ts';
import * as D from '../client/src/cv/devicesPage.ts';

const GIB = 1024 ** 3;
const gauges = (extra = {}) => ({ at: 1000, cpu: 12.1, cores: 56, mem: 76.1, mem_used: 176 * GIB, mem_limit: 230 * GIB, disk: 51.5,
  disk_path: '/home/tiger', disk_free: 238 * GIB, disk_total: 491 * GIB, ...extra });
const trend = (cpu, extra = {}) => ({ t0: 600, step: 60, cpu, mem: cpu.map(() => 40), disk: cpu.map(() => null), ...extra });
const row = (node, extra = {}) => ({ alias: 'box', title: '盒子', note: '', access: 'write', listed: true, ssh: 'me@box', runs: true,
  link: null, node, check: null, checking: null, local: false, ...extra });

test('读数：没测写 —，不到 0.5% 不写 0%，超出 0–100 夹住', () => {
  assert.deepEqual([null, undefined, 0, 0.2, 0.6, 76.1, 100.4].map(M.pctText), ['—', '—', '0%', '<1%', '1%', '76%', '100%']);
  assert.equal(M.valueOf(gauges({ cpu: null }), 'cpu'), null);
  assert.equal(M.valueOf(null, 'mem'), null);
});

test('小字：几核、用了多少 / 上限、剩多少；盘在 title 里', () => {
  assert.equal(M.subText('cpu', gauges()), '56 核');
  assert.equal(M.subText('cpu', gauges({ cores: 2.5 })), '2.5 核');
  assert.equal(M.subText('mem', gauges()), '176 GiB / 230 GiB');
  assert.deepEqual(M.subParts('mem', gauges()), ['176 GiB', ' / 230 GiB']); // 手机上只留前半
  assert.equal(M.subText('mem', gauges({ mem_used: 600 * 1024 ** 2 })), '600 MiB / 230 GiB');
  assert.equal(M.subText('disk', gauges()), '剩 238 GiB');
  assert.equal(M.subText('disk', null), '');
  assert.equal(M.bytesText(1.5 * 1024 * GIB), '1.5 TiB');
  assert.equal(M.bytesText(9.5 * GIB), '9.5 GiB');
  assert.equal(M.diskTitle(gauges()), '最满的一块盘：/home/tiger（共 491 GiB）');
});

test('吃紧：到 80%（和看板右栏「机器」标橙同一条线），旁边写词不只靠颜色', () => {
  assert.equal(M.tight('mem', 79.9), false);
  assert.equal(M.tight('mem', 80), true);
  assert.equal(M.tight('disk', 91), true);
  assert.equal(M.tight('cpu', 99), true);
  assert.equal(M.tight('disk', null), false);
  assert.deepEqual([M.tightWord('cpu'), M.tightWord('mem'), M.tightWord('disk')], ['很忙', '紧张', '快满']);
});

test('没数的原因：旧节点在 macOS 上不报 CPU', () => {
  assert.match(M.missingWhy('cpu', gauges({ cpu: null })), /暂未上报 CPU/u);
  assert.equal(M.missingWhy('cpu', gauges()), '');
  assert.equal(M.missingWhy('mem', null), '刚连上，约 10 秒后出第一次读数');
});

test('曲线：每 step 一点，null 断开，单点也是一段，末尾接上最新采样', () => {
  const ps = M.points(trend([10, null, 30, 40, null, 60]), 'cpu');
  assert.deepEqual(ps.map((p) => p.t), [600, 660, 720, 780, 840, 900]);
  assert.deepEqual(M.runs(ps).map((r) => r.map((p) => p.v)), [[10], [30, 40], [60]]);
  assert.equal(M.empty(ps), false);
  assert.equal(M.empty(M.points(trend([null, null]), 'cpu')), true);
  assert.deepEqual(M.points(undefined, 'cpu'), []);
  assert.deepEqual(M.points(trend([1], { step: 0 }), 'cpu'), []);
  const now = M.withNow(ps, 950, 12);
  assert.deepEqual(now[now.length - 1], { t: 950, v: 12 });
  assert.equal(M.withNow(ps, 900, 12).length, ps.length); // 不比最后一点新：不接
  assert.equal(M.withNow(ps, 950, null).length, ps.length);
  assert.deepEqual(M.domain(ps), [600, 900]);
  assert.deepEqual(M.domain([]), [0, 1]);
});

test('悬停：找最近的有数的点，落在两格以外的缺口里是 null；左右键挪格、夹在两头', () => {
  const ps = M.points(trend([10, 20, null, null, null, null, 70]), 'cpu');
  assert.equal(M.nearest(ps, 655, 60).v, 20);
  assert.equal(M.nearest(ps, 810, 60), null); // 离 660、960 都超过两格
  assert.equal(M.nearest(ps, 950, 60).v, 70);
  assert.equal(M.nearest([], 0, 60), null);
  assert.equal(M.stepTo(ps, null, -1), 960); // 没悬停时从最后一点开始
  assert.equal(M.stepTo(ps, 660, -1), 600);
  assert.equal(M.stepTo(ps, 600, -10), 600);
  assert.equal(M.stepTo(ps, 900, 10), 960);
  assert.equal(M.stepTo([], 0, 1), null);
});

test('时刻和读屏摘要', () => {
  const now = new Date(2026, 10, 29, 19, 30).getTime() / 1000;
  assert.equal(M.clock(new Date(2026, 10, 29, 9, 5).getTime() / 1000, now), '09:05');
  assert.equal(M.clock(new Date(2026, 10, 28, 23, 50).getTime() / 1000, now), '昨天 23:50');
  assert.equal(M.clock(new Date(2026, 10, 26, 8, 0).getTime() / 1000, now), '11-26 08:00');
  assert.equal(M.whenText(null, false, 1, now), ''); // 平时不写“现在”
  assert.equal(M.whenText(now - 60, false, 1, now), '19:29');
  assert.equal(M.whenText(null, true, new Date(2026, 10, 29, 19, 2).getTime() / 1000, now), '最后 19:02');
  assert.equal(M.whenText(null, true, null, now), '失联');
  const ps = M.points(trend([10, 30, 20]), 'cpu');
  assert.equal(M.summary('CPU', 'h1', 12, ps), 'CPU 现在 12%，近 1 小时最高 30%');
  assert.equal(M.summary('磁盘', 'd1', null, M.points(trend([null]), 'cpu')), '磁盘：近 24 小时没有记录');
  assert.equal(M.peak([]), null);
  assert.equal(M.polyline([{ t: 0, v: 50 }, { t: 1, v: 0 }], (t) => t * 10, (v) => 100 - v), '0.0,50.0 10.0,100.0');
});

test('画不画图：旧 Covey 没有 now/trend 照旧写字；从没连上、没一点记录的也写字；有采样或有记录就画', () => {
  assert.equal(M.showMonitor(row(null)), false);
  assert.equal(M.showMonitor(row({ dot: 'ok', line: 'CPU 3%', grey: '' })), false);
  assert.equal(M.showMonitor(row({ dot: 'never', line: '还没连上过', grey: '', now: null, trend: { h1: trend([null], { mem: [null] }) } })), false);
  assert.equal(M.showMonitor(row({ dot: 'ok', line: '', grey: '', now: gauges(), trend: {} })), true);
  assert.equal(M.showMonitor(row({ dot: 'down', line: '失联 3 小时', grey: '', now: null, trend: { d1: trend([null, 5]) } })), true);
  assert.equal(M.anyMonitor([row(null), row({ dot: 'ok', line: '', grey: '', now: gauges() })]), true);
  assert.equal(M.isRange('d1'), true);
  assert.equal(M.isRange('7d'), false);
});

test('灰字：画了图就不再写监控的数字，失联、从没连上照旧写一句', () => {
  const on = row({ dot: 'ok', line: 'CPU 10% · 内存 76% · 盘 52%', grey: '', now: gauges() });
  assert.equal(D.nodeLine(on, true), '');
  assert.equal(D.nodeLine(on, false), '监控 CPU 10% · 内存 76% · 盘 52%');
  assert.equal(D.nodeLine(row({ dot: 'down', line: '失联 3 小时', grey: '' }), true), '监控 失联 3 小时');
  assert.equal(D.nodeLine(row({ dot: 'never', line: '还没连上过', grey: '' }), true), '监控 还没连上过');
  assert.equal(D.nodeLine(row(null), true), '未装监控');
});
