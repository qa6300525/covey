// T387 会话跳动零回归自动化门禁（9 场景桌面 + 手机无头 Chromium 像素与 DOM 断言）
// 用法：
//   cd web && npm run build:selfhost:client
//   DRIVER="/home/tiger/covey-data/tmp/t372/browser"
//   LD_LIBRARY_PATH="$DRIVER/wk-libs/usr/lib/x86_64-linux-gnu:$DRIVER/libs/lib" \
//   FONTCONFIG_FILE="$DRIVER/fonts.conf" PLAYWRIGHT_BROWSERS_PATH="$DRIVER/engine" \
//   PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=1 \
//   node scripts/session-jump-e2e.mjs [--out /path/to/result.json]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(SCRIPT_DIR, '..');
const DIST_DIR = process.env.COVEY_E2E_DIST || path.join(WEB_DIR, 'dist-selfhost', 'client');
const DEFAULT_DRIVER = '/home/tiger/covey-data/tmp/t372/browser';
const CHROMIUM = process.env.COVEY_E2E_CHROMIUM || path.join(DEFAULT_DRIVER, 'chromium');
const PW_ENTRY = process.env.COVEY_E2E_PLAYWRIGHT || path.join(DEFAULT_DRIVER, 'node_modules', 'playwright', 'index.mjs');

const outArgIdx = process.argv.indexOf('--out');
const OUT_JSON = outArgIdx >= 0 ? process.argv[outArgIdx + 1] : (process.env.COVEY_E2E_OUT || '');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
};

const TOPIC_KEY = 't387gate000000000000000000000001';
const ROOM_PROJECT = '3943c1785c7e';
const ROOM_LEAD = '31c38d360e59747adab02a2c75bfbdad';
const ROOM_BUTLER = '25e895fe321a6d6773112538d382ad56';
const NOW = Math.floor(Date.now() / 1000) - 300;

function makeTableMd(rows = 12) {
  const header = '| 指标 | 基线 | 现状 | 备注 |\n| --- | --- | --- | --- |';
  const body = Array.from({ length: rows }, (_, i) => `| 场景_${i + 1} | ${100 + i * 7}ms | ${20 + i * 3}ms | 脱敏长表格回归检验行数据 ${i + 1} |`).join('\n');
  return `### 历史长表格（上一轮答复）\n\n${header}\n${body}\n\n` + '这是一段用于占位测试视口回跳的脱敏长段落。'.repeat(12);
}

function makeBaseTurns(pairCount = 6, opts = {}) {
  const { withRunning = true, withLiveEvents = true, bodyText = null } = opts;
  const out = [];
  for (let i = 0; i < pairCount; i += 1) {
    const seqO = i * 2 + 1;
    const seqA = i * 2 + 2;
    out.push({
      key: `${TOPIC_KEY}:${seqO}`,
      topic_key: TOPIC_KEY,
      seq: seqO,
      role: 'owner',
      status: 'done',
      body: `第 ${i + 1} 轮提问：请检查脱敏样本稳定性`,
      started_at: NOW + i * 20,
      ended_at: NOW + i * 20,
      artifacts: [],
    });
    const body = i === pairCount - 1
      ? makeTableMd(14)
      : `**第 ${i + 1} 轮答复。** ` + '脱敏历史文本用于测试滑窗与高度估算差异。'.repeat((i % 5) * 4 + 2);
    out.push({
      key: `${TOPIC_KEY}:${seqA}`,
      topic_key: TOPIC_KEY,
      seq: seqA,
      role: 'agent',
      status: 'done',
      job_id: `job-${seqA}`,
      body,
      started_at: NOW + i * 20 + 2,
      ended_at: NOW + i * 20 + 10,
      artifacts: [],
    });
  }
  if (withRunning) {
    const seqO = pairCount * 2 + 1;
    const seqA = pairCount * 2 + 2;
    out.push({
      key: `${TOPIC_KEY}:${seqO}`,
      topic_key: TOPIC_KEY,
      seq: seqO,
      role: 'owner',
      status: 'done',
      body: '当前运行轮提问：请流式分析并给出表格总结',
      started_at: NOW + pairCount * 20 + 15,
      ended_at: NOW + pairCount * 20 + 15,
      artifacts: [],
    });
    out.push({
      key: `${TOPIC_KEY}:${seqA}`,
      topic_key: TOPIC_KEY,
      seq: seqA,
      role: 'agent',
      status: 'running',
      job_id: 'job-live-1',
      live_seq: 10,
      live_stage: { code: 'streaming', since: NOW + pairCount * 20 + 16 },
      body: bodyText ?? ('正在生成实时长回答：\n\n' + '第一段实时流式正文用于撑开当前运行轮高度，便于观测闪空与骤缩。'.repeat(28)),
      steps: withLiveEvents ? [
        { id: 's1', kind: 'command', label: '检查配置', status: 'done', started_at: NOW + 100, ended_at: NOW + 102 },
        { id: 's2', kind: 'read', label: '读取状态', status: 'done', started_at: NOW + 103, ended_at: NOW + 105 },
        { id: 's3', kind: 'command', label: '运行校验', status: 'running', started_at: NOW + 106 },
      ] : [],
      live_events: withLiveEvents ? [
        { seq: 1, kind: 'reasoning', text: '先检查当前轮次的同步轨迹和游标状态，确认是否发生乱序。'.repeat(4), ts: NOW + 101 },
        { seq: 2, kind: 'content', text: '已完成初步日志比对，正在整理结构化表格与代码定位。'.repeat(3), ts: NOW + 104 },
        { seq: 3, kind: 'reasoning', text: '进一步核对边界条件与双通道状态合并策略。'.repeat(4), ts: NOW + 107 },
      ] : [],
      started_at: NOW + pairCount * 20 + 16,
      ended_at: null,
      artifacts: [],
    });
  }
  return out;
}

function startServer() {
  const state = {
    topicState: '在做',
    topicTone: 'running',
    turns: makeBaseTurns(6),
    nextTurnsOverride: null,
    roomTurns: [],
    roomTopicMaxSeq: undefined,
    roomPollCount: 0,
    sseClients: new Set(),
    pollCount: 0,
  };

  function makeTopic() {
    return {
      key: TOPIC_KEY,
      number: 387,
      title: 'T387 会话跳动自动化门禁话题',
      kind: 'topic',
      project_key: null,
      state: state.topicState,
      tone: state.topicTone,
      unseen: false,
      updated_at: Math.floor(Date.now() / 1000),
      harness: 'agy',
      model: 'gemini-4-neon',
      model_name: 'Gemini 4 Neon',
      latest: '运行中',
      latest_role: 'agent',
      round: Math.ceil(state.turns.length / 2),
      started_at: NOW,
      context: { used: 32000, limit: 1000000 },
      running: state.topicState === '在做' ? { job_id: 'job-live-1', started_at: NOW + 150 } : null,
      workspace: 'demo',
      project_title: null,
      progress: state.topicState === '在做'
        ? { phase: '正在输出', last_activity_at: Math.floor(Date.now() / 1000), live_stage: { code: 'streaming', since: NOW + 150 } }
        : null,
    };
  }

  function pushSse(event, data) {
    const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
    for (const res of state.sseClients) {
      try { res.write(frame); } catch { state.sseClients.delete(res); }
    }
  }

  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    if (p === '/api/me') {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ name: '测试员', selfhost: true, peers: [] }));
    }
    if (p === '/api/settings') {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ data: { ops: ['stop', 'stop_and_retry', 'stop_and_switch', 'stuck_look'] } }));
    }
    if (p === '/api/snapshot') {
      res.writeHead(200, { 'content-type': 'application/json', etag: `W/"snap-${Date.now()}"` });
      return res.end(JSON.stringify({
        synced_at: new Date().toISOString(),
        butler_key: ROOM_BUTLER,
        projects: [
          {
            key: ROOM_PROJECT,
            title: 'AV效果提升（离线Sol+在线DeepSeek）',
            goal: '',
            status: 'active',
            status_reason: '',
            updated_at: Math.floor(Date.now() / 1000),
            started_at: NOW - 1000,
            lead_topic_key: ROOM_LEAD,
            topic_keys: [],
            memory: [],
            library: [],
            counts: { topics: 0, waiting: 0, running: 1 },
          },
        ],
        questions: [],
        topics: [
          makeTopic(),
          {
            key: ROOM_LEAD,
            number: 0,
            title: '负责人',
            kind: 'lead',
            project_key: ROOM_PROJECT,
            state: '在做',
            tone: 'running',
            unseen: false,
            updated_at: Math.floor(Date.now() / 1000),
            harness: 'codex',
            model: 'gpt-6.3-astra',
            model_name: 'GPT-6.3 Astra',
            latest: '运行中',
            latest_role: 'agent',
            round: 277,
            started_at: NOW - 1000,
            context: null,
            running: { job_id: '8201', started_at: NOW + 150 },
          },
        ],
      }));
    }
    if (p === '/api/room') {
      state.roomPollCount += 1;
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({
        butler_key: ROOM_BUTLER,
        turns: state.roomTurns,
        outbox: [],
        cursor: new Date().toISOString(),
        has_more: false,
        ...(state.roomTopicMaxSeq ? { topic_max_seq: state.roomTopicMaxSeq } : {}),
      }));
    }
    if (p === `/api/topics/${ROOM_LEAD}/turns`) {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({
        topic: {
          key: ROOM_LEAD,
          number: 0,
          title: '负责人',
          kind: 'lead',
          project_key: ROOM_PROJECT,
          state: '在做',
          tone: 'running',
          unseen: false,
          updated_at: Math.floor(Date.now() / 1000),
          harness: 'codex',
          model: 'gpt-6.3-astra',
          model_name: 'GPT-6.3 Astra',
          latest: '运行中',
          latest_role: 'agent',
          round: 277,
          started_at: NOW - 1000,
          context: null,
          running: { job_id: '8201', started_at: NOW + 150 },
          workspace: 'URM',
          project_title: 'AV效果提升（离线Sol+在线DeepSeek）',
        },
        turns: state.roomTurns,
        cursor: new Date().toISOString(),
        question: null,
        outbox: [],
        has_more: false,
      }));
    }
    if (p === `/api/topics/${TOPIC_KEY}/turns`) {
      state.pollCount += 1;
      const turns = typeof state.nextTurnsOverride === 'function'
        ? state.nextTurnsOverride(u, state)
        : state.turns;
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({
        topic: makeTopic(),
        turns,
        cursor: new Date().toISOString(),
        question: null,
        outbox: [],
        has_more: false,
      }));
    }
    if (p === `/api/topics/${TOPIC_KEY}/stream`) {
      res.writeHead(200, {
        'content-type': 'text/event-stream; charset=utf-8',
        'cache-control': 'no-cache',
        connection: 'keep-alive',
        'x-accel-buffering': 'no',
      });
      res.write(`event: connected\ndata: ${JSON.stringify({ topic_key: TOPIC_KEY, ts: Date.now() })}\n\n`);
      state.sseClients.add(res);
      req.on('close', () => state.sseClients.delete(res));
      return;
    }
    if (p === `/api/projects/${ROOM_PROJECT}/report`) {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ project_key: ROOM_PROJECT, turns: [], questions: [] }));
    }
    if (p.startsWith('/api/')) {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({}));
    }
    const rel = p === '/' ? 'index.html' : p.replace(/^\/+/, '');
    let fp = path.join(DIST_DIR, rel);
    if (!fs.existsSync(fp) || fs.statSync(fp).isDirectory()) fp = path.join(DIST_DIR, 'index.html');
    const ext = path.extname(fp);
    res.writeHead(200, { 'content-type': MIME[ext] || 'application/octet-stream' });
    fs.createReadStream(fp).pipe(res);
  });

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({ server, base: `http://127.0.0.1:${port}`, state, pushSse });
    });
  });
}

async function measureFeed(page) {
  return page.evaluate(() => {
    const f = document.querySelector('.feed[data-testid="turns"]');
    if (!f) return null;
    const vr = f.getBoundingClientRect();
    const items = [...f.querySelectorAll('.fw-item')].map((el) => {
      const r = el.getBoundingClientRect();
      return {
        key: el.dataset.fwKey,
        top: Math.round(r.top - vr.top),
        bottom: Math.round(r.bottom - vr.top),
        height: Math.round(r.height),
        visible: r.bottom > vr.top && r.top < vr.bottom,
        textLen: (el.innerText || '').length,
      };
    });
    return {
      scrollTop: Math.round(f.scrollTop),
      scrollHeight: Math.round(f.scrollHeight),
      clientHeight: Math.round(f.clientHeight),
      distance: Math.round(f.scrollHeight - f.clientHeight - f.scrollTop),
      hasToLatest: !!document.querySelector('.to-latest'),
      fwStart: Number(f.dataset.fwStart ?? -1),
      fwEnd: Number(f.dataset.fwEnd ?? -1),
      fwTotal: Number(f.dataset.fwTotal ?? -1),
      visibleKeys: items.filter((x) => x.visible).map((x) => x.key),
      lastItem: items.at(-1),
    };
  });
}

async function run() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, 'index.html')), `缺少前端构建产物：${DIST_DIR}/index.html（请先运行 npm run build:selfhost:client）`);
  assert.ok(fs.existsSync(PW_ENTRY), `缺少 Playwright：${PW_ENTRY}`);
  assert.ok(fs.existsSync(CHROMIUM), `缺少 Chromium：${CHROMIUM}`);

  const { chromium } = await import(pathToFileURL(PW_ENTRY).href);
  const srv = await startServer();
  const browser = await chromium.launch({ executablePath: CHROMIUM, args: ['--disable-gpu', '--no-sandbox'] });
  const results = {};
  const failures = [];

  const check = (id, fn) => async () => {
    try {
      const detail = await fn();
      results[id] = { pass: true, ...detail };
      console.log(`[PASS] ${id}:`, JSON.stringify(detail));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      results[id] = { pass: false, error: msg };
      failures.push({ id, error: msg });
      console.error(`[FAIL] ${id}: ${msg}`);
    }
  };

  try {
    // S1 (R1): SSE 下发 full_text: "" 不得清空已有运行轮正文
    await check('S1_R1_full_text_empty_no_flash', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      srv.state.turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: false });
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        const before = await measureFeed(page);
        srv.pushSse('live', {
          topic_key: TOPIC_KEY,
          turn_seq: 14,
          job_id: 'job-live-1',
          live_seq: 11,
          live_stage: { code: 'tool_use', since: NOW + 160 },
          full_text: '',
        });
        await page.waitForTimeout(450);
        const after = await measureFeed(page);
        const scrollHeightDropPx = before.scrollHeight - after.scrollHeight;
        const prevTablePulledBack = !before.visibleKeys.includes(`${TOPIC_KEY}:11`) && after.visibleKeys.includes(`${TOPIC_KEY}:11`);
        assert.ok(scrollHeightDropPx <= 24, `空 full_text 引发高度骤缩 ${scrollHeightDropPx}px (>24px)`);
        assert.ok((after.lastItem?.textLen ?? 0) >= (before.lastItem?.textLen ?? 0) - 20, '运行轮正文被空 full_text 清空');
        assert.equal(prevTablePulledBack, false, '上一轮历史长表格被拉回视口');
        return { scrollHeightDropPx, textLenBefore: before.lastItem?.textLen, textLenAfter: after.lastItem?.textLen, distance: after.distance };
      } finally {
        await ctx.close();
      }
    })();

    // S2 (R2): 手机端长回答 running -> done 结算瞬间保持展开不折叠骤缩
    await check('S2_R2_mobile_done_no_320px_collapse', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      const longBody = '## 结论汇总\n\n' + Array.from({ length: 24 }, (_, i) => `${i + 1}. 手机端运行中正在全展开阅读的长段落第 ${i + 1} 条，包含详细指标与代码行号说明。`).join('\n\n');
      const turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: false, bodyText: longBody });
      srv.state.turns = turns;
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 393, height: 852 }, isMobile: true, hasTouch: true, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(800);
        const before = await measureFeed(page);
        srv.state.topicState = '做完';
        srv.state.topicTone = 'result';
        const doneTurns = structuredClone(turns);
        doneTurns[doneTurns.length - 1].status = 'done';
        doneTurns[doneTurns.length - 1].ended_at = Math.floor(Date.now() / 1000);
        srv.state.turns = doneTurns;
        srv.pushSse('done', { topic_key: TOPIC_KEY, turn_seq: 14, job_id: 'job-live-1', live_seq: 12, status: 'done' });
        await page.waitForTimeout(800);
        const after = await measureFeed(page);
        const foldedAttr = await page.locator('[data-seq="14"] .rf-body').first().getAttribute('data-folded').catch(() => null);
        const scrollHeightDropPx = before.scrollHeight - after.scrollHeight;
        const prevTurnExposed = !before.visibleKeys.includes(`${TOPIC_KEY}:11`) && after.visibleKeys.includes(`${TOPIC_KEY}:11`);
        assert.notEqual(foldedAttr, '1', '刚结算的长回答在手机端被强制折叠至 320px');
        assert.ok(scrollHeightDropPx <= 160, `结算高度骤缩 ${scrollHeightDropPx}px (>160px)`);
        assert.equal(prevTurnExposed, false, '结算瞬间把上一轮旧回复拉回首屏');
        return { scrollHeightDropPx, foldedAttr, distance: after.distance };
      } finally {
        await ctx.close();
      }
    })();

    // S3 (R3b): 桌面端点击 .feed 空白处后 150ms 内 SSE 仅推 delta_events 增高（body 不变），保持自动跟随贴底
    await check('S3_R3b_click_feed_then_live_events_keep_follow', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      const turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: true, bodyText: '' });
      srv.state.turns = turns;
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        const before = await measureFeed(page);
        const box = await page.locator('.feed[data-testid="turns"]').boundingBox();
        await page.mouse.click(box.x + 80, box.y + box.height - 120);
        await page.waitForTimeout(150);
        const extraEvents = [
          ...turns[turns.length - 1].live_events,
          ...Array.from({ length: 6 }, (_, i) => ({
            seq: 4 + i,
            kind: 'content',
            text: `新增过程说明第 ${i + 1} 段：` + '用于验证点击空白后 150ms 仅推 delta_events 增高不断跟。'.repeat(4),
            ts: NOW + 120 + i * 2,
          })),
        ];
        srv.pushSse('live', {
          topic_key: TOPIC_KEY,
          turn_seq: 14,
          job_id: 'job-live-1',
          live_seq: 11,
          live_stage: { code: 'reasoning', since: NOW + 160 },
          delta_events: extraEvents,
        });
        await page.waitForTimeout(600);
        const after = await measureFeed(page);
        const heightGrowthPx = after.scrollHeight - before.scrollHeight;
        assert.ok(heightGrowthPx > 100, `测试未成功增高（仅 ${heightGrowthPx}px）`);
        assert.ok(after.distance <= 2, `点空白后过程增高失跟：distance=${after.distance}px`);
        assert.equal(after.hasToLatest, false, '点空白后误出「回到最新」按钮');
        return { heightGrowthPx, distance: after.distance, hasToLatest: after.hasToLatest };
      } finally {
        await ctx.close();
      }
    })();

    // S4 (R3c): 手机端轻触 .feed 后 200ms 内软键盘弹出压缩视口 -340px，保持自动跟随贴底
    await check('S4_R3c_mobile_tap_then_keyboard_shrink_keep_follow', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      srv.state.turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: true });
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 393, height: 852 }, isMobile: true, hasTouch: true, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        const box = await page.locator('.feed[data-testid="turns"]').boundingBox();
        await page.mouse.click(box.x + 120, box.y + box.height - 100);
        await page.waitForTimeout(200);
        await page.setViewportSize({ width: 393, height: 512 });
        await page.waitForTimeout(500);
        const after = await measureFeed(page);
        assert.ok(after.distance <= 2, `手机弹键盘视口缩短后失跟：distance=${after.distance}px`);
        assert.equal(after.hasToLatest, false, '手机弹键盘后误出「回到最新」按钮');
        return { clientHeight: after.clientHeight, distance: after.distance, hasToLatest: after.hasToLatest };
      } finally {
        await ctx.close();
      }
    })();

    // S5 (R4): 排队补充位于末尾且增量 poll 漏带 running agent(:14) 时不闪空
    await check('S5_R4_queued_supplement_keeps_running_agent', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      const turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: true });
      turns.push({
        key: `${TOPIC_KEY}:15`,
        topic_key: TOPIC_KEY,
        seq: 15,
        role: 'owner',
        status: 'queued',
        body: '顺便把手机端边界也一起核对下（排队中）',
        started_at: NOW + 220,
        ended_at: null,
        artifacts: [],
      });
      srv.state.turns = turns;
      let servedInitial = false;
      srv.state.nextTurnsOverride = (u) => {
        if (servedInitial && u.searchParams.get('after')) {
          return [turns[turns.length - 1]];
        }
        servedInitial = true;
        return turns;
      };
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(800);
        const before = await measureFeed(page);
        const beforeHasWfc = await page.locator('.wfc').count();
        await page.evaluate(() => window.dispatchEvent(new Event('online')));
        await page.waitForTimeout(800);
        const after = await measureFeed(page);
        const afterHasWfc = await page.locator('.wfc').count();
        const scrollHeightDropPx = before.scrollHeight - after.scrollHeight;
        assert.equal(beforeHasWfc, 1, '初始运行轮未挂载 .wfc');
        assert.equal(afterHasWfc, 1, '排队补充下增量 poll 漏带导致运行轮 .wfc 闪空卸载');
        assert.ok(scrollHeightDropPx <= 4, `运行轮高度发生跌落：${scrollHeightDropPx}px`);
        return { beforeHasWfc, afterHasWfc, scrollHeightDropPx };
      } finally {
        await ctx.close();
      }
    })();

    // S6 (R5): 44 轮长对话上翻后跨 1024px 断点（1280 -> 900）保持阅读锚点不卸载不跳位
    await check('S6_R5_breakpoint_1024px_anchor_preserved', async () => {
      srv.state.topicState = '做完';
      srv.state.topicTone = 'result';
      srv.state.turns = makeBaseTurns(44, { withRunning: false });
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        await page.evaluate(async () => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          for (let i = 0; i < 12; i += 1) {
            f.dispatchEvent(new WheelEvent('wheel', { deltaY: -100, bubbles: true }));
            f.scrollBy(0, -100);
            await new Promise((r) => requestAnimationFrame(r));
          }
        });
        await page.waitForTimeout(400);
        const before = await measureFeed(page);
        const anchorKey = before.visibleKeys[0];
        const anchorBefore = await page.evaluate(() => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          if (!f) return null;
          const vr = f.getBoundingClientRect();
          for (const node of f.querySelectorAll('[data-seq]')) {
            const r = node.getBoundingClientRect();
            if (r.bottom > vr.top + 1) {
              return { seq: node.dataset.seq, top: Math.round(r.top - vr.top) };
            }
          }
          return null;
        });
        assert.ok(anchorBefore, '未找到当前可见阅读锚点 [data-seq]');
        await page.setViewportSize({ width: 900, height: 800 });
        await page.waitForTimeout(500);
        const anchorAfter = await page.evaluate(({ k, seq }) => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          const fwEl = f?.querySelector(`.fw-item[data-fw-key="${k}"]`);
          const seqEl = f?.querySelector(`[data-seq="${seq}"]`);
          return {
            fwMounted: !!fwEl,
            top: seqEl ? Math.round(seqEl.getBoundingClientRect().top - f.getBoundingClientRect().top) : null,
          };
        }, { k: anchorKey, seq: anchorBefore.seq });
        assert.equal(anchorAfter.fwMounted, true, `跨 1024px 断点后阅读锚点组 ${anchorKey} 被滑窗卸载`);
        assert.notEqual(anchorAfter.top, null, `跨 1024px 断点后阅读锚点 [data-seq="${anchorBefore.seq}"] 被卸载`);
        const anchorShiftPx = anchorAfter.top - anchorBefore.top;
        assert.ok(Math.abs(anchorShiftPx) <= 12, `跨 1024px 断点锚点跳位 ${anchorShiftPx}px (超过 ±12px 红线)`);
        return { anchorKey, anchorSeq: anchorBefore.seq, anchorBeforeTop: anchorBefore.top, anchorAfterTop: anchorAfter.top, anchorShiftPx };
      } finally {
        await ctx.close();
      }
    })();

    // S7 (R6): 带 ?seq=5 首次直达 44 轮长对话，绝不先写底部空白 spacer 再回跳
    await check('S7_R6_initial_seq_zero_overshoot', async () => {
      srv.state.topicState = '做完';
      srv.state.topicTone = 'result';
      srv.state.turns = makeBaseTurns(44, { withRunning: false });
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.addInitScript(() => {
          window.__stWrites = [];
          const desc = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
          Object.defineProperty(Element.prototype, 'scrollTop', {
            ...desc,
            set(v) {
              const old = desc.get.call(this);
              desc.set.call(this, v);
              const cur = desc.get.call(this);
              if (this.matches && this.matches('.feed')) {
                window.__stWrites.push({ from: Math.round(old), to: Math.round(cur), req: Math.round(v), h: Math.round(this.scrollHeight) });
              }
            },
          });
        });
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}?seq=5`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        const writes = await page.evaluate(() => window.__stWrites);
        const finalFeed = await measureFeed(page);
        const jumpedToBottom = writes.some((w) => w.h > 2000 && w.to > 2000);
        assert.equal(jumpedToBottom, false, `直达 ?seq=5 发生先拉底过冲：${JSON.stringify(writes)}`);
        assert.ok(finalFeed.scrollTop < 1200, `直达 ?seq=5 终态位置异常：scrollTop=${finalFeed.scrollTop}`);
        assert.ok(finalFeed.visibleKeys.includes(`${TOPIC_KEY}:5`), '直达 ?seq=5 后目标轮未落在可视区内');
        return { writes, finalScrollTop: finalFeed.scrollTop };
      } finally {
        await ctx.close();
      }
    })();

    // S8 (R7): live_events 32 窗左移 1 条并重排 seq=1..32，DOM 卸载节点 <= 2（杜绝 17 节点整树重建）
    await check('S8_R7_live_events_32_window_no_mass_remount', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      const turns = makeBaseTurns(2, { withRunning: true, withLiveEvents: true });
      const liveEvs = Array.from({ length: 32 }, (_, i) => ({
        seq: i + 1,
        kind: i % 2 === 0 ? 'reasoning' : 'content',
        text: `第 ${i + 1} 条过程思考记录：核查流式事件窗口移位稳定性`,
        ts: NOW + 100 + i * 2,
      }));
      turns[turns.length - 1].live_events = liveEvs;
      turns[turns.length - 1].body = '';
      srv.state.turns = turns;
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        await page.evaluate(() => {
          window.__muts = { added: 0, removed: 0 };
          const flow = document.querySelector('.pt-flow') || document.querySelector('.wfc');
          const mo = new MutationObserver((list) => {
            for (const m of list) {
              window.__muts.added += m.addedNodes.length;
              window.__muts.removed += m.removedNodes.length;
            }
          });
          mo.observe(flow, { childList: true });
        });
        const shifted = [
          ...liveEvs.slice(1).map((e, i) => ({ ...e, seq: i + 1 })),
          { seq: 32, kind: 'reasoning', text: '第 33 条新到达的过程思考记录', ts: NOW + 200 },
        ];
        srv.pushSse('live', {
          topic_key: TOPIC_KEY,
          turn_seq: 6,
          job_id: 'job-live-1',
          live_seq: 11,
          delta_events: shifted,
        });
        await page.waitForTimeout(500);
        const muts = await page.evaluate(() => window.__muts);
        assert.ok(muts.removed <= 2, `32 窗左移 1 条却卸载了 ${muts.removed} 个顶层步骤节点（期望 <= 2）`);
        return { domAddedSteps: muts.added, domRemovedSteps: muts.removed };
      } finally {
        await ctx.close();
      }
    })();

    // S9 (R8): 结算后 2.6s 自动折叠已展开工具批次时，正在阅读下方最终答复的视口锚点补偿 <= 12px
    await check('S9_R8_2600ms_autofold_anchor_compensated', async () => {
      srv.state.topicState = '在做';
      srv.state.topicTone = 'running';
      const longReply = '### 最终结论与实施清单\n\n' + Array.from({ length: 18 }, (_, i) => `${i + 1}. 结算后正在阅读的正文段落 ${i + 1}，验证上方过程区 2.6s 自动折叠时正文不跳位。`).join('\n\n');
      const turns = makeBaseTurns(6, { withRunning: true, withLiveEvents: true, bodyText: longReply });
      turns[turns.length - 1].steps = Array.from({ length: 6 }, (_, i) => ({
        id: `tool-${i + 1}`,
        kind: i % 2 === 0 ? 'command' : 'read',
        label: `执行验证步骤 ${i + 1}：核查滚动锚点与折叠补偿`,
        status: 'done',
        started_at: NOW + 100 + i * 2,
        ended_at: NOW + 101 + i * 2,
      }));
      turns[turns.length - 1].live_events = [
        { seq: 1, kind: 'content', text: '准备执行 6 步验证工具并汇总最终答复。', ts: NOW + 99 },
      ];
      srv.state.turns = turns;
      srv.state.nextTurnsOverride = null;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/topics/${TOPIC_KEY}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        // 点开工具批次（触发 hasOpenProcessRef=true）
        const toolBtn = page.locator('.pt-tools-h').first();
        assert.equal(await toolBtn.count(), 1, '未找到工具批次按钮 .pt-tools-h');
        await toolBtn.click();
        await page.waitForTimeout(250);
        // 结算 done（此刻 .wfc 保留 2.6s，正文挂载在 .wfc 下方）
        srv.state.topicState = '做完';
        srv.state.topicTone = 'result';
        const doneTurns = structuredClone(turns);
        doneTurns[doneTurns.length - 1].status = 'done';
        doneTurns[doneTurns.length - 1].ended_at = Math.floor(Date.now() / 1000);
        srv.state.turns = doneTurns;
        srv.pushSse('done', { topic_key: TOPIC_KEY, turn_seq: 14, job_id: 'job-live-1', live_seq: 12, status: 'done' });
        await page.waitForTimeout(500);
        // 模拟用户稍微上翻停在最终答复正文开头阅读（非贴底状态，上方仍有 .wfc）
        await page.evaluate(async () => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          f.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true }));
          f.scrollBy(0, -180);
          await new Promise((r) => requestAnimationFrame(r));
        });
        await page.waitForTimeout(200);
        const beforeWfc = await page.locator('[data-seq="14"] .wfc').count();
        const replyBeforeTop = await page.evaluate(() => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          const h3 = f?.querySelector('[data-seq="14"] .mdans h3');
          return h3 ? Math.round(h3.getBoundingClientRect().top - f.getBoundingClientRect().top) : null;
        });
        assert.equal(beforeWfc, 1, '结算后 2.6s 内 .wfc 应仍挂载');
        assert.notEqual(replyBeforeTop, null, '未找到最终答复锚点 h3');
        // 等待 2.6s 自动折叠触发
        await page.waitForTimeout(2600);
        const afterWfc = await page.locator('[data-seq="14"] .wfc').count();
        const replyAfterTop = await page.evaluate(() => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          const h3 = f?.querySelector('[data-seq="14"] .mdans h3');
          return h3 ? Math.round(h3.getBoundingClientRect().top - f.getBoundingClientRect().top) : null;
        });
        assert.equal(afterWfc, 0, '2.6s 后 .wfc 未按预期自动折叠');
        const replyAnchorShiftPx = replyAfterTop - replyBeforeTop;
        assert.ok(Math.abs(replyAnchorShiftPx) <= 12, `2.6s 自动折叠导致下方阅读正文跳位 ${replyAnchorShiftPx}px (超过 ±12px 红线)`);
        return { beforeWfc, afterWfc, replyBeforeTop, replyAfterTop, replyAnchorShiftPx };
      } finally {
        await ctx.close();
      }
    })();

    // S10 (2026-12-18 10:17 专项房 seq 前移 -1 回归): 真实 Chromium 渲染专项房，验证严禁双用户气泡且运行轮持续可见
    await check('S10_room_seq_shift_no_duplicate_owner', async () => {
      const promptText = '汇报下现状 ，都在干啥， 遇到啥问题了，后续计划怎么办？';
      const runningText = '目前分级准确率还没法验收，四箱真机补验也没启动。';
      const prevAns = {
        key: `${ROOM_LEAD}:276`,
        topic_key: ROOM_LEAD,
        seq: 276,
        role: 'agent',
        status: 'done',
        body: 'T236 复现了 4 种错误或空响应被误判为成功的情况，未签发探测回执。',
        job_id: '8196',
        started_at: NOW + 10,
        ended_at: NOW + 20,
        artifacts: [],
      };
      const ownerTurn = {
        key: `${ROOM_LEAD}:277`,
        topic_key: ROOM_LEAD,
        seq: 277,
        role: 'owner',
        status: 'done',
        body: promptText,
        job_id: null,
        started_at: NOW + 100,
        ended_at: NOW + 100,
        artifacts: [],
      };
      const agentTurn = {
        key: `${ROOM_LEAD}:278`,
        topic_key: ROOM_LEAD,
        seq: 278,
        role: 'agent',
        status: 'running',
        body: runningText,
        job_id: '8201',
        started_at: NOW + 101,
        ended_at: 0,
        artifacts: [],
      };
      srv.state.roomTurns = [prevAns, ownerTurn, agentTurn];
      srv.state.roomTopicMaxSeq = { [ROOM_LEAD]: 278 };
      srv.state.roomPollCount = 0;

      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block' });
      try {
        const page = await ctx.newPage();
        await page.goto(`${srv.base}/projects/${ROOM_PROJECT}`);
        await page.locator('.feed[data-testid="turns"]').waitFor({ timeout: 5000 });
        await page.waitForTimeout(700);
        const beforePolls = srv.state.roomPollCount;

        // 模拟 10:17:52 服务端 seq 整体 -1（:278 被删除，:275/:276/:277 前移）
        srv.state.roomTurns = [
          { ...prevAns, key: `${ROOM_LEAD}:275`, seq: 275 },
          { ...ownerTurn, key: `${ROOM_LEAD}:276`, seq: 276 },
          { ...agentTurn, key: `${ROOM_LEAD}:277`, seq: 277 },
        ];
        srv.state.roomTopicMaxSeq = { [ROOM_LEAD]: 277 };

        // 等待下一次 /api/room 增量轮询落盘并渲染
        const deadline = Date.now() + 4000;
        while (Date.now() < deadline && srv.state.roomPollCount <= beforePolls) {
          await page.waitForTimeout(150);
        }
        await page.waitForTimeout(350);

        const domCheck = await page.evaluate((needle) => {
          const f = document.querySelector('.feed[data-testid="turns"]');
          if (!f) return null;
          const allText = f.innerText || '';
          const ownerMatches = [...f.querySelectorAll('.u-bub, .msg-u, [data-role="owner"], .row-u, .me')]
            .filter((el) => (el.innerText || '').includes(needle.prompt)).length;
          const totalPromptOccurrences = allText.split(needle.prompt).length - 1;
          const hasRunningAgent = allText.includes(needle.running);
          return { ownerMatches, totalPromptOccurrences, hasRunningAgent };
        }, { prompt: '汇报下现状', running: '目前分级准确率还没法验收' });

        assert.ok(domCheck, '未找到专项房对话容器');
        assert.equal(domCheck.totalPromptOccurrences, 1, `专项房 DOM 中用户请求出现了 ${domCheck.totalPromptOccurrences} 次（应严格为 1 次）`);
        assert.equal(domCheck.hasRunningAgent, true, 'seq 前移 -1 后运行中的负责人答复被吞掉');
        return { pollsAfterShift: srv.state.roomPollCount - beforePolls, ...domCheck };
      } finally {
        await ctx.close();
      }
    })();
  } finally {
    await browser.close();
    srv.server.close();
  }

  if (OUT_JSON) {
    fs.mkdirSync(path.dirname(OUT_JSON), { recursive: true });
    fs.writeFileSync(OUT_JSON, JSON.stringify({
      generated_at: new Date().toISOString(),
      passed: Object.keys(results).length - failures.length,
      total: Object.keys(results).length,
      results,
    }, null, 2));
  }

  const total = Object.keys(results).length;
  const passed = total - failures.length;
  console.log(`\n[session-jump-e2e] ${passed}/${total} scenarios passed`);
  if (failures.length > 0) {
    process.exit(1);
  }
}

run().catch((e) => {
  console.error(e);
  process.exit(1);
});
