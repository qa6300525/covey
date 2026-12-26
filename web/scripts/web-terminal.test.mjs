import assert from 'node:assert/strict';
import test from 'node:test';
import {
  SPECIAL_KEY_SEQ,
  clampDrawerHeight,
  ctrlCombo,
  diagnoseTerminalError,
  isTerminalEnabled,
  normalizeCwd,
  parseTerminalTicket,
  planTerminateAction,
  resolveOpenTerminal,
  resolveTerminateClose,
  shortCwdName,
  terminalCapabilityOf,
} from '../client/src/cv/terminalLogic.ts';
import { terminalTicketShape } from '../server/modules/workbench/workbench.v4.ts';
import { isOutboxKind } from '../shared/api.interface.ts';
import { vendorChunk } from '../vite-vendor-chunks.ts';

test('默认关闭态严格隐藏终端入口，开启且具备 terminal_ticket 能力时才放行', () => {
  assert.equal(isTerminalEnabled(null), false);
  assert.equal(isTerminalEnabled({ rev: '1', at: '', data: { tabs: [], feishu: '', ops: ['say'] } }), false);
  assert.equal(
    isTerminalEnabled({
      rev: '1',
      at: '',
      data: {
        tabs: [],
        feishu: '',
        ops: ['say'],
        capabilities: { terminal: { enabled: true, ws_url: 'wss://devbox.example.com/ws/terminal', default_cwd: '/workspace/demo' } },
      },
    }),
    false,
  );
  const enabledSettings = {
    rev: '1',
    at: '',
    data: {
      tabs: [],
      feishu: '',
      ops: ['say', 'terminal_ticket'],
      capabilities: { terminal: { enabled: true, ws_url: 'wss://devbox.example.com/ws/terminal', default_cwd: '/workspace/demo' } },
    },
  };
  assert.equal(isTerminalEnabled(enabledSettings), true);
  assert.equal(terminalCapabilityOf(enabledSettings)?.default_cwd, '/workspace/demo');
});

test('黏滞 Ctrl 映射与特殊按键序列准确', () => {
  assert.equal(ctrlCombo('c'), '\x03');
  assert.equal(ctrlCombo('C'), '\x03');
  assert.equal(ctrlCombo('d'), '\x04');
  assert.equal(ctrlCombo('l'), '\x0c');
  assert.equal(ctrlCombo('z'), '\x1a');
  assert.equal(ctrlCombo('['), '\x1b');
  assert.equal(ctrlCombo('ab'), null);
  assert.equal(SPECIAL_KEY_SEQ.TAB, '\t');
  assert.equal(SPECIAL_KEY_SEQ.ESC, '\x1b');
  assert.equal(SPECIAL_KEY_SEQ.UP, '\x1b[A');
});

test('票据解析、错误诊断、目录简称与抽屉高度钳制', () => {
  assert.equal(parseTerminalTicket('not-json'), null);
  assert.equal(parseTerminalTicket(JSON.stringify({ ws_url: 'wss://a', ticket: '' })), null);
  const ok = parseTerminalTicket(JSON.stringify({
    ws_url: 'wss://devbox.example.com/ws/terminal',
    ticket: 'tok123',
    expires_at: 1700000000,
    cwd: '/workspace/demo/repos/covey',
  }));
  assert.equal(ok?.ticket, 'tok123');
  assert.equal(shortCwdName('/workspace/demo/repos/covey'), 'covey');
  assert.match(diagnoseTerminalError(1006), /VPN/);
  assert.match(diagnoseTerminalError(1006), /本地网络/);
  assert.match(diagnoseTerminalError(1006), /已断开/);
  assert.doesNotMatch(diagnoseTerminalError(1006), /已中断/);
  assert.match(diagnoseTerminalError(4001, 'AUTH_FAILED'), /票据/);
  assert.equal(clampDrawerHeight(100, 900), 220);
  assert.equal(clampDrawerHeight(999, 900), Math.floor(900 * 0.82));
});

test('跨工作区打开终端不复用旧目录会话，同目录收起再展开保持恢复原会话', () => {
  assert.equal(normalizeCwd('/workspace/a/'), '/workspace/a');
  assert.equal(normalizeCwd('/'), '/');

  const boundA = {
    cwd: '/workspace/a',
    topicKey: 'topic-a',
    sessionId: 'sess-a',
    sessionCwd: '/workspace/a',
  };

  // 同目录（含尾部斜杠归一化）收起再展开：保留原 sessionId
  const sameDir = resolveOpenTerminal(boundA, { cwd: '/workspace/a/', topicKey: 'topic-a' });
  assert.equal(sameDir.sessionId, 'sess-a');
  assert.equal(sameDir.cwd, '/workspace/a');

  // 侧栏无目标目录再次打开：保留原 sessionId
  const sidebarReopen = resolveOpenTerminal(boundA, undefined);
  assert.equal(sidebarReopen.sessionId, 'sess-a');
  assert.equal(sidebarReopen.cwd, '/workspace/a');

  // 从不同工作区的话题 B 打开：必须清空旧 sessionId，改在新目录建会话
  const crossDir = resolveOpenTerminal(boundA, { cwd: '/workspace/b', topicKey: 'topic-b' });
  assert.equal(crossDir.sessionId, '');
  assert.equal(crossDir.sessionCwd, '');
  assert.equal(crossDir.cwd, '/workspace/b');
  assert.equal(crossDir.topicKey, 'topic-b');

  // 未提供 cwd 但切换到另一话题时也不盲目复用旧会话
  const crossTopicNoCwd = resolveOpenTerminal(boundA, { cwd: '', topicKey: 'topic-c' });
  assert.equal(crossTopicNoCwd.sessionId, '');
  assert.equal(crossTopicNoCwd.topicKey, 'topic-c');
});

test('断线点结束保留 sessionId 与重连入口，在线点结束待服务端确认后才清空会话', () => {
  const offlinePlan = planTerminateAction(false, 'sess-live-1');
  assert.equal(offlinePlan.ok, false);
  assert.equal(offlinePlan.terminating, false);
  assert.equal(offlinePlan.keepSessionId, 'sess-live-1');
  assert.match(offlinePlan.bannerText, /未连接/);
  assert.match(offlinePlan.bannerText, /重连/);

  const onlinePlan = planTerminateAction(true, 'sess-live-1');
  assert.equal(onlinePlan.ok, true);
  assert.equal(onlinePlan.terminating, true);
  assert.equal(onlinePlan.keepSessionId, 'sess-live-1');
  assert.match(onlinePlan.bannerText, /正在结束/);

  // 服务端正常关闭（1000）确认结束 -> 清空 sessionId
  const confirmed = resolveTerminateClose(1000, 'sess-live-1');
  assert.equal(confirmed.confirmed, true);
  assert.equal(confirmed.nextSessionId, '');

  // 异常断线（1006）未收到结束确认 -> 保留 sessionId 供重连核实
  const dropped = resolveTerminateClose(1006, 'sess-live-1');
  assert.equal(dropped.confirmed, false);
  assert.equal(dropped.nextSessionId, 'sess-live-1');
  assert.match(dropped.bannerText, /保留/);
});

test('服务端 terminalTicketShape 参数校验与 vendor-xterm 独立分块', () => {
  assert.equal(isOutboxKind('terminal_ticket'), true);
  assert.deepEqual(terminalTicketShape({ cwd: '/workspace/demo/repos/covey', attach_id: 'abc_123' }, ''), {
    cwd: '/workspace/demo/repos/covey',
    attach_id: 'abc_123',
  });
  assert.ok('error' in terminalTicketShape({}, 'proj_1'));
  assert.ok('error' in terminalTicketShape({ unknown: 1 }, ''));
  assert.ok('error' in terminalTicketShape({ attach_id: 'bad id!' }, ''));
  assert.equal(vendorChunk('/abs/node_modules/@xterm/xterm/lib/xterm.mjs'), 'vendor-xterm');
  assert.equal(vendorChunk('/abs/node_modules/@xterm/addon-fit/lib/addon-fit.mjs'), 'vendor-xterm');
});
