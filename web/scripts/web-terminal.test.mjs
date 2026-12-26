import assert from 'node:assert/strict';
import test from 'node:test';
import {
  SPECIAL_KEY_SEQ,
  beginConnectAttempt,
  clampDrawerHeight,
  createConnectGuard,
  ctrlCombo,
  diagnoseTerminalError,
  isCurrentAttempt,
  isTerminalEnabled,
  normalizeCwd,
  parseTerminalTicket,
  planTerminateAction,
  resolveOpenTerminal,
  resolveTerminateClose,
  shortCwdName,
  shouldSwitchWorkspaceOnCwdChange,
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

test('连接中（票据未返回 / 已握手未 ready / 乱序迟到）跨工作区切换不串台，最终仅指向新目录会话', async () => {
  // 构造最小异步连接状态机，与 TerminalPane.tsx 共用同一套 ConnectGuard 代际与目录判定函数
  class FakeWs {
    constructor(url) {
      this.url = url;
      this.closed = false;
      this.sent = [];
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this.onclose = null;
    }
    send(data) {
      this.sent.push(JSON.parse(data));
    }
    close() {
      this.closed = true;
    }
  }

  function makeHarness() {
    const guard = createConnectGuard('/demo/A');
    const sockets = [];
    let activeWs = null;
    let sessionId = '';
    let sessionCwd = '';
    const pendingTickets = new Map();

    const closeQuietly = (ws) => {
      if (!ws) return;
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      ws.close();
    };

    const startConnect = (reqCwd) => {
      if (activeWs) {
        closeQuietly(activeWs);
        activeWs = null;
      }
      sessionId = '';
      sessionCwd = '';
      const seq = beginConnectAttempt(guard, reqCwd, true);
      let resolveTicket;
      const ticketPromise = new Promise((r) => { resolveTicket = r; });
      pendingTickets.set(seq, { cwd: reqCwd, resolve: resolveTicket });

      const run = ticketPromise.then((ticket) => {
        if (!isCurrentAttempt(guard, seq)) return null;
        const ws = new FakeWs(ticket.ws_url);
        sockets.push({ seq, cwd: reqCwd, ws });
        activeWs = ws;
        ws.onopen = () => {
          if (!isCurrentAttempt(guard, seq) || activeWs !== ws) {
            closeQuietly(ws);
            return;
          }
          ws.send(JSON.stringify({ type: 'auth', ticket: ticket.ticket }));
        };
        ws.onmessage = (ev) => {
          if (!isCurrentAttempt(guard, seq) || activeWs !== ws) {
            closeQuietly(ws);
            return;
          }
          const msg = JSON.parse(ev.data);
          if (msg.type === 'ready') {
            sessionId = msg.session_id;
            sessionCwd = normalizeCwd(msg.cwd);
            guard.sessionCwd = sessionCwd;
            guard.targetCwd = sessionCwd;
          }
        };
        ws.onclose = () => {
          if (!isCurrentAttempt(guard, seq) || activeWs !== ws) return;
          activeWs = null;
        };
        return ws;
      });
      return { seq, run };
    };

    const switchTopicTo = (nextCwd) => {
      const uiNext = resolveOpenTerminal({ cwd: guard.targetCwd, topicKey: 'tA', sessionId, sessionCwd }, { cwd: nextCwd, topicKey: 'tB' });
      assert.equal(shouldSwitchWorkspaceOnCwdChange(guard, uiNext.cwd, uiNext.sessionId), true);
      return startConnect(uiNext.cwd);
    };

    return {
      guard,
      sockets,
      pendingTickets,
      startConnect,
      switchTopicTo,
      sendInput: (text) => activeWs?.send(JSON.stringify({ type: 'input', data: text })),
      state: () => ({ activeWs, sessionId, sessionCwd, seq: guard.seq, targetCwd: guard.targetCwd }),
    };
  }

  // 场景 1 & 3：A 票据未返回时切 B，且 A 票据迟于 B 返回 -> 旧票据被丢弃，仅 B 建连并接收输入
  {
    const h = makeHarness();
    const a = h.startConnect('/demo/A');
    // 此时 sessionCwd 尚未赋值，仅 targetCwd='/demo/A'；切到 B 必须触发新建连接
    const b = h.switchTopicTo('/demo/B');

    h.pendingTickets.get(b.seq).resolve({ ws_url: 'wss://b.example/ws', ticket: 'tok-B' });
    const wsB = await b.run;
    assert.ok(wsB);
    wsB.onopen();
    wsB.onmessage({ data: JSON.stringify({ type: 'ready', session_id: 'sess-B', cwd: '/demo/B' }) });

    // A 的迟到票据到达：必须被代际守卫丢弃，绝不新建 WS 或覆盖 B 状态
    h.pendingTickets.get(a.seq).resolve({ ws_url: 'wss://a.example/ws', ticket: 'tok-A' });
    const wsA = await a.run;
    assert.equal(wsA, null);
    assert.equal(h.sockets.length, 1);
    h.sendInput('pwd\n');
    assert.equal(h.state().sessionId, 'sess-B');
    assert.equal(h.state().sessionCwd, '/demo/B');
    assert.deepEqual(wsB.sent.at(-1), { type: 'input', data: 'pwd\n' });
  }

  // 场景 2 & 3：A 已握手发 auth 但未收到 ready 时切 B，随后 A 迟到的 ready/onclose 到来 -> 被忽略且 wsA 已关，最终仅指向 B
  {
    const h = makeHarness();
    const a = h.startConnect('/demo/A');
    h.pendingTickets.get(a.seq).resolve({ ws_url: 'wss://a.example/ws', ticket: 'tok-A' });
    const wsA = await a.run;
    assert.ok(wsA);
    wsA.onopen();
    assert.deepEqual(wsA.sent, [{ type: 'auth', ticket: 'tok-A' }]);

    // 尚未收到 A 的 ready 时切到 B：必须立刻关闭 wsA 并开启 B
    const staleOnMessageA = wsA.onmessage;
    const b = h.switchTopicTo('/demo/B');
    assert.equal(wsA.closed, true);
    assert.equal(wsA.onmessage, null);

    h.pendingTickets.get(b.seq).resolve({ ws_url: 'wss://b.example/ws', ticket: 'tok-B' });
    const wsB = await b.run;
    assert.ok(wsB);
    wsB.onopen();
    wsB.onmessage({ data: JSON.stringify({ type: 'ready', session_id: 'sess-B', cwd: '/demo/B' }) });

    // 即使 A 旧回调在事件队列里延迟触发，也不得覆盖 B 的 sessionId/cwd/activeWs
    staleOnMessageA({ data: JSON.stringify({ type: 'ready', session_id: 'sess-A', cwd: '/demo/A' }) });
    h.sendInput('ls\n');
    assert.equal(h.state().activeWs, wsB);
    assert.equal(h.state().sessionId, 'sess-B');
    assert.equal(h.state().sessionCwd, '/demo/B');
    assert.deepEqual(wsB.sent.at(-1), { type: 'input', data: 'ls\n' });
  }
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
