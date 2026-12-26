import assert from 'node:assert/strict';
import test from 'node:test';
import {
  SPECIAL_KEY_SEQ,
  clampDrawerHeight,
  ctrlCombo,
  diagnoseTerminalError,
  isTerminalEnabled,
  parseTerminalTicket,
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
  assert.match(diagnoseTerminalError(4001, 'AUTH_FAILED'), /票据/);
  assert.equal(clampDrawerHeight(100, 900), 220);
  assert.equal(clampDrawerHeight(999, 900), Math.floor(900 * 0.82));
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
