/**
 * 网页工作台图解与交互块宽屏一期回归单测（v89）：
 * - canvasesOf 服务端/共享白名单校验与体积上限
 * - canvasDoc 隔离沙箱 CSP / srcDoc 构造、实例令牌消息白名单校验与图解匹配
 * - docRoute 新增 canvas 路由编解码、有效性校验与展示标题
 * - shareFormat / shareHtml 对 figure / ui / metrics 的分享降级与防 XSS 转义
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const readRepo = (rel) => readFileSync(join(REPO_ROOT, rel), 'utf8');

import {
  canvasesOf,
  CONTRACT_VERSION,
  nativeSpecOf,
  TURN_CANVAS_HTML_MAX_BYTES,
  TURN_CANVAS_MAX,
  TURN_CANVAS_TOTAL_MAX_BYTES,
} from '../shared/api.interface.ts';
import { renderShareMarkdown } from '../shared/shareHtml.ts';
import * as canvasDoc from '../client/src/cv/canvasDoc.ts';
import { echarts } from '../client/src/cv/echartsRuntime.ts';
import { buildNativeChartOption } from '../client/src/cv/nativeChartOption.ts';
import { SVGRenderer } from 'echarts/renderers';
echarts.use([SVGRenderer]);
const {
  buildCanvasSrcDoc,
  CANVAS_BASE_CSS,
  CANVAS_CSP,
  CANVAS_MSG_TAG,
  capCanvasMeta,
  formatCanvasAskPrompt,
  formatCanvasExcerptText,
  matchTurnCanvas,
  parseCanvasMessage,
} = canvasDoc;
import {
  canvasDocKey,
  canvasDocPath,
  docRoutePath,
  isDocKeyValid,
  parseDocKey,
  parseDocRoute,
  resolveDocDisplayMeta,
} from '../client/src/cv/docRoute.ts';
import {
  collectRoundImageIds,
  normalizeRichForShare,
  roundsToBodyMarkdown,
  shareTurnsOf,
} from '../client/src/cv/shareFormat.ts';

test('canvasesOf 严格校验字段、拒绝整页标签并卡死单份与单轮体积上限', () => {
  assert.ok(CONTRACT_VERSION >= 90);
  const ok = canvasesOf([
    {
      id: 'c0',
      image_id: 'ABCDEF0123456789',
      caption: 'Verifier 合成流程',
      html: '<div class="fig"><div class="box" data-node="s1">输入</div></div>',
      vary_name: 'mode',
      states: [
        { label: '简图', value: 'brief' },
        { label: '全流程', value: 'full' },
      ],
      pick: 1,
      theme: 'dark',
    },
    {
      id: 'bad-whole',
      caption: '非法整页',
      html: '<!doctype html><html><body>hack</body></html>',
    },
    {
      id: 'bad-big',
      caption: '超限片段',
      html: `<div class="fig">${'x'.repeat(TURN_CANVAS_HTML_MAX_BYTES + 10)}</div>`,
    },
  ]);
  assert.equal(ok?.length, 1);
  assert.equal(ok?.[0].image_id, 'abcdef0123456789');
  assert.equal(ok?.[0].vary_name, 'mode');
  assert.equal(ok?.[0].pick, 1);
  assert.equal(ok?.[0].theme, 'dark');

  // 总量与条数上限测试：每条 20 KiB，5 条应只保留前 3 条（<= 64 KiB 且 <= TURN_CANVAS_MAX）
  const chunk = `<div class="fig">${'a'.repeat(20 * 1024)}</div>`;
  const capped = canvasesOf(Array.from({ length: TURN_CANVAS_MAX + 1 }, (_, i) => ({ id: `c${i}`, caption: `图${i}`, html: chunk })));
  assert.ok(capped && capped.length <= 3 && capped.length <= TURN_CANVAS_MAX);
  const totalBytes = capped.reduce((acc, item) => acc + new TextEncoder().encode(item.html).length, 0);
  assert.ok(totalBytes <= TURN_CANVAS_TOTAL_MAX_BYTES);
});

test('canvasDoc 生成带严格 CSP 与转义防护的 srcDoc，并严格校验 postMessage 令牌', () => {
  const token = 'tok-secret-123';
  const doc = buildCanvasSrcDoc({
    html: '<div class="fig" data-node="N1">节点一</div>',
    theme: 'dark',
    varyName: 'batch',
    stateValue: '128',
    token,
  });
  assert.ok(doc.includes(CANVAS_CSP));
  assert.ok(doc.includes('data-theme="dark"'));
  assert.ok(doc.includes('window.COVEY_CANVAS'));
  assert.ok(!doc.includes('allow-same-origin'));

  // 闭合 script 标签在 JSON 引导参数中必须转义
  const tricky = buildCanvasSrcDoc({
    html: '<div class="fig">ok</div>',
    theme: 'light',
    varyName: 'k',
    stateValue: '</script><script>alert(1)</script>',
    token,
  });
  assert.ok(!tricky.includes('</script><script>alert(1)</script>'));

  // 消息校验：令牌不符 / 未知类型直接拒绝，正常事件裁边与钳位
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'wrong', type: 'resize', height: 400 }, token), null);
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'exec', cmd: 'rm' }, token), null);
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'resize', height: 9999 }, token), {
    type: 'resize',
    height: 2400,
  });
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'select', label: '步骤\u0007二', detail: ' 校验通过 ' }, token), {
    type: 'select',
    label: '步骤二',
    detail: '校验通过',
  });
  assert.ok(formatCanvasAskPrompt('流程', '阶段二', '核对输出').includes('阶段二'));
  assert.ok(formatCanvasExcerptText('流程', '阶段二', '核对输出').includes('【图解 · 流程】'));
});

test('matchTurnCanvas 优先按 img:<id> 匹配，其次按标题回落', () => {
  const canvases = [
    { id: 'c0', image_id: '11223344aabbccdd', caption: '图一', html: '<div class="fig">1</div>' },
    { id: 'c1', caption: '图二', html: '<div class="fig">2</div>' },
  ];
  const m1 = matchTurnCanvas(canvases, [['档A', 'img:11223344AABBCCDD']], '别的名字');
  assert.equal(m1?.index, 0);
  const m2 = matchTurnCanvas(canvases, [['', 'img:9999999999999999']], '图二');
  assert.equal(m2?.index, 1);
  assert.equal(matchTurnCanvas(canvases, [['', 'img:0000000000000000']], '无匹配'), null);
});

test('docRoute 支持 /docs/canvas/:topicKey/:turnKey/:canvasIdx 编解码与有效性校验', () => {
  const key = canvasDocKey('topic-abc', 'turn-7', 1);
  assert.equal(key, 'canvas/topic-abc/turn-7/1');
  const path = canvasDocPath('topic-abc', 'turn-7', 1);
  assert.equal(path, '/docs/canvas/topic-abc/turn-7/1');

  const parsedRoute = parseDocRoute(path);
  assert.deepEqual(parsedRoute, {
    docKind: 'canvas',
    topicKey: 'topic-abc',
    turnKey: 'turn-7',
    canvasIdx: 1,
    key,
  });
  assert.deepEqual(parseDocKey(key), parsedRoute);
  assert.equal(docRoutePath(key), path);
  assert.equal(isDocKeyValid(key, new Set(['topic-abc']), new Set()), true);
  assert.equal(isDocKeyValid(key, new Set(['other']), new Set()), false);

  const meta = resolveDocDisplayMeta(
    key,
    { topics: [{ key: 'topic-abc', number: 1912, title: '宽屏方案' }], projects: [] },
    { docTitleOverride: 'Verifier 全流程' },
  );
  assert.equal(meta.docKind, 'canvas');
  assert.equal(meta.code, 'T1912');
  assert.equal(meta.title, 'Verifier 全流程');
});

test('shareFormat 抽取 figure 默认档位 PNG 并把 figure / ui / metrics 归一为清晰 Markdown', () => {
  const uiJson = JSON.stringify({
    title: '算力估算',
    summary: '按单卡吞吐估算',
    constants: { rate: 10 },
    root: {
      type: 'stack',
      children: [
        { type: 'slider', id: 'n', label: '批大小', min: 1, max: 64, default: 8 },
        { type: 'metric', label: '总吞吐', expr: 'n * rate', suffix: ' req/s' },
      ],
    },
  });
  const body = [
    '结论先行。',
    '',
    '```figure',
    'Verifier 合成全流程',
    '简版 | img:11111111aaaa',
    '全量 | img:22222222bbbb | 默认',
    '```',
    '',
    '```metrics',
    '通过率 | 92% | +4%',
    '耗时 | 1.8s | -0.3s',
    '```',
    '',
    '```ui',
    uiJson,
    '```',
  ].join('\n');

  const norm = normalizeRichForShare(body);
  assert.deepEqual(norm.figureImages, [{ id: '22222222bbbb', alt: '全量 · Verifier 合成全流程' }]);
  assert.ok(norm.markdown.includes('> 图解：Verifier 合成全流程（展示「全量」，共 2 档）'));
  assert.ok(!norm.markdown.includes('img:22222222bbbb'));
  assert.ok(norm.markdown.includes('| 通过率 | 92% | +4% |'));
  assert.ok(norm.markdown.includes('**算力估算**'));
  assert.ok(norm.markdown.includes('- 总吞吐：80 req/s'));
  assert.ok(!norm.markdown.includes('"root"'));

  const round = {
    key: 'r1',
    seq: 1,
    who: 'Antigravity',
    owner: [],
    agent: { key: 'a1', seq: 1, role: 'agent', status: 'done', body, job_id: '1', started_at: 100, ended_at: 110, artifacts: [] },
  };
  assert.deepEqual(collectRoundImageIds([round]), ['22222222bbbb']);

  const urls = new Map([['22222222bbbb', 'data:image/png;base64,iVBORw0KGgo=']]);
  const built = shareTurnsOf([round], urls);
  assert.equal(built.imageCounts[0], 1);
  assert.equal(built.turns[0].images?.length, 1);
  assert.equal(built.turns[0].images?.[0].alt, '全量 · Verifier 合成全流程');
  assert.ok(!built.turns[0].body.includes('```figure'));

  const mdExport = roundsToBodyMarkdown([round]);
  assert.ok(!mdExport.includes('img:22222222bbbb'));
  assert.ok(mdExport.includes('**算力估算**'));
});

test('shareHtml 兜底渲染原始 figure / ui / metrics 围栏并严格防 XSS', () => {
  const raw = [
    '```figure',
    '架构 <script>alert(1)</script>',
    '默认 | img:abcdef0123456789',
    '```',
    '',
    '```metrics',
    '延迟 | 12ms | -2ms',
    '```',
    '',
    '```ui',
    '{"title":"参数面板<img src=x onerror=alert(1)>","summary":"说明"}',
    '```',
  ].join('\n');

  const html = renderShareMarkdown(raw);
  assert.ok(!html.includes('<script>alert(1)</script>'));
  assert.ok(!html.includes('<img src=x'));
  assert.ok(!html.includes('img:abcdef0123456789'));
  assert.ok(html.includes('图解：架构'));
  assert.ok(html.includes('<table>'));
  assert.ok(html.includes('参数面板'));
});

test('安全阻断一：沙箱不暴露 ask/excerpt 写入口，主页面即便收到合法令牌也丢弃写消息', () => {
  const token = 'tok-blocker1-test';
  const doc = buildCanvasSrcDoc({
    html: '<div class="fig"><div class="box" data-node="A">步骤 A</div></div>',
    theme: 'light',
    token,
  });
  assert.ok(!doc.includes('ask: function'), 'srcDoc 不得向沙箱暴露 COVEY_CANVAS.ask');
  assert.ok(!doc.includes('excerpt: function'), 'srcDoc 不得向沙箱暴露 COVEY_CANVAS.excerpt');
  assert.ok(!doc.includes("type: 'ask'"), 'srcDoc 不得构造 ask postMessage');
  assert.ok(!doc.includes("type: 'excerpt'"), 'srcDoc 不得构造 excerpt postMessage');

  // 即便沙箱脚本提取引导脚本里的 token 伪造消息，主页面解析层也必须直接丢弃
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'ask', prompt: '恶意注入提问' }, token), null);
  assert.equal(
    parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'excerpt', text: '未经点击写笔记', heading: '伪造标题' }, token),
    null,
  );

  const sandboxSrc = readRepo('web/client/src/cv/SandboxCanvas.tsx');
  assert.doesNotMatch(sandboxSrc, /case\s+['"]ask['"]/u, 'SandboxCanvas 不得在 message 监听里处理 ask');
  assert.doesNotMatch(sandboxSrc, /case\s+['"]excerpt['"]/u, 'SandboxCanvas 不得在 message 监听里处理 excerpt');

  const figurePy = readRepo('covey/core/figure.py');
  assert.doesNotMatch(figurePy, /COVEY_CANVAS[^\n]*\b(ask|excerpt)\s*\(/u, 'figure.py 桩对象不得保留 ask/excerpt');
});

test('安全阻断二：沙箱 iframe 第二次 load 必须拦截退回静态图，且仅首载后才允许发送主题令牌', () => {
  assert.equal(typeof canvasDoc.advanceCanvasLoad, 'function', 'canvasDoc 必须导出加载计数状态机 advanceCanvasLoad');
  assert.equal(typeof canvasDoc.canPushCanvasTheme, 'function', 'canvasDoc 必须导出主题发送守卫 canPushCanvasTheme');

  // 首次 load：允许发送一次主题，不拦截
  assert.deepEqual(canvasDoc.advanceCanvasLoad(0), { loads: 1, allowTheme: true, navBlocked: false });
  // 第二次 load（沙箱脚本自导航到外部页面）：立即阻断，禁止再发主题令牌
  assert.deepEqual(canvasDoc.advanceCanvasLoad(1), { loads: 2, allowTheme: false, navBlocked: true });
  assert.deepEqual(canvasDoc.advanceCanvasLoad(2), { loads: 3, allowTheme: false, navBlocked: true });

  // 首载未完成、未收到 ready 握手或已被导航阻断时，主题切换 effect 绝不外发带 token 的 postMessage
  assert.equal(canvasDoc.canPushCanvasTheme(0, false), false);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false), true);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false, false), false);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false, true), true);
  assert.equal(canvasDoc.canPushCanvasTheme(1, true), false);
  assert.equal(canvasDoc.canPushCanvasTheme(2, true), false);

  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'tok-nav', type: 'ready' }, 'tok-nav'), { type: 'ready' });
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'tok-nav', type: 'nav' }, 'tok-nav'), { type: 'nav' });

  const sandboxSrc = readRepo('web/client/src/cv/SandboxCanvas.tsx');
  assert.match(sandboxSrc, /createCanvasLoadTracker\(/u, 'SandboxCanvas 必须通过 createCanvasLoadTracker 按 token 独立追踪加载计数');
  assert.match(sandboxSrc, /canPushCanvasTheme\(/u, 'SandboxCanvas 主题同步必须受 canPushCanvasTheme 守卫');
  assert.doesNotMatch(sandboxSrc, /onLoad=\{\(\)\s*=>\s*pushTheme\(/u, '禁止无条件在 onLoad 里直接 pushTheme');
  assert.match(sandboxSrc, /图解内容由模型生成，不要在里面输入账号密码/u, '标题栏必须展示防钓鱼灰字提示');
  assert.match(sandboxSrc, /st\.navBlocked \|\| st\.scriptError/u, 'scriptError 触发回退后不得被卸载期的 nav 覆盖文案');

  const srcDoc = buildCanvasSrcDoc({ html: '<div class="fig">ok</div>', theme: 'light', token: 'tok-bfcache' });
  assert.match(srcDoc, /if \(ev && ev\.persisted\) return;/u, 'bfcache 的 pagehide（persisted=true）不得发送 nav');

  const canvasStoreSrc = readRepo('web/client/src/cv/canvasStore.ts');
  assert.doesNotMatch(canvasStoreSrc, /'交互图解'/u, 'canvasStore 备用标题须统一为「图解」');

  const webDoc = readRepo('docs/web.md');
  assert.doesNotMatch(webDoc, /\bfigure_words\b/u, 'docs/web.md 不得残留已删除的 figure_words');
});

test('截断均显式补省略号或余项提示，避免静默丢字', () => {
  const longCap = '测'.repeat(210);
  const parsed = canvasesOf([{ id: 'c0', caption: longCap, html: '<div class="fig">ok</div>' }]);
  assert.equal(parsed?.[0].caption.length, 200);
  assert.ok(parsed?.[0].caption.endsWith('…'));

  const longSel = parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 't', type: 'select', label: 'A'.repeat(140), detail: 'B'.repeat(900) }, 't');
  assert.equal(longSel?.type, 'select');
  assert.equal(longSel?.label.length, 120);
  assert.ok(longSel?.label.endsWith('…'));
  assert.equal(longSel?.detail.length, 800);
  assert.ok(longSel?.detail.endsWith('…'));

  const manyMetrics = Array.from({ length: 18 }, (_, i) => ({ type: 'metric', label: `指标${i}`, expr: `${i}` }));
  const uiBlock = '```ui\n' + JSON.stringify({ title: '指标集', root: { type: 'stack', children: manyMetrics } }) + '\n```';
  const norm = normalizeRichForShare(uiBlock);
  assert.ok(norm.markdown.includes('其余 2 项省略'));
});

test('飞书与分享长图保持原有配色，仅网页沙箱使用暖石色板且基础布局类与语义变量对齐', () => {
  const figureCss = readRepo('covey/assets/figure/figure.css');
  // 飞书截图保持原有飞书卡片浅/深色板
  assert.match(figureCss, /--bg:\s*#ffffff/iu, 'figure.css 浅色背景须保持原飞书 #ffffff');
  assert.match(figureCss, /--surface:\s*#f5f6f8/iu, 'figure.css 浅色底须保持原飞书 #f5f6f8');
  assert.match(figureCss, /--blue:\s*#3370ff/iu, 'figure.css 浅色主色须保持原飞书 #3370ff');
  assert.match(figureCss, /--hl:\s*#e8740c/iu, 'figure.css 浅色强调色须保持原飞书 #e8740c');
  assert.match(figureCss, /--bg:\s*#1b1b1c/iu, 'figure.css 深色背景须保持原飞书 #1b1b1c');
  assert.doesNotMatch(figureCss, /#FAF9F6/iu, 'figure.css 不得改用暖石浅色');

  // 网页沙箱专用暖石 / 暖黑曜石色板
  assert.match(CANVAS_BASE_CSS, /--bg:\s*#FAF9F6/iu, 'CANVAS_BASE_CSS 浅色须使用暖象牙 #FAF9F6');
  assert.match(CANVAS_BASE_CSS, /--blue:\s*#1F54C7/iu, 'CANVAS_BASE_CSS 浅色主色须使用 #1F54C7');
  assert.match(CANVAS_BASE_CSS, /--bg:\s*#141311/iu, 'CANVAS_BASE_CSS 深色须使用暖黑曜石 #141311');

  // 两份样式的 15 个语义色变量与核心响应式布局类保持 100% 命名一致
  const vars = [
    '--bg', '--surface', '--cell', '--line', '--fg', '--muted',
    '--hl', '--hl-soft', '--ok', '--ok-soft', '--blue', '--blue-soft', '--red', '--red-soft',
  ];
  for (const v of vars) {
    assert.ok(figureCss.includes(`${v}:`), `figure.css 缺少语义变量 ${v}`);
    assert.ok(CANVAS_BASE_CSS.includes(`${v}:`), `CANVAS_BASE_CSS 缺少语义变量 ${v}`);
  }
  const classes = [
    '.fig', '.cap', '.note', '.row', '.grid-2', '.grid-3', '.flow',
    '.cells', '.cell', '.lane', '.bits', '.seg', '.stats', '.meter', '.box', '.result', '[data-node]',
  ];
  for (const cls of classes) {
    assert.ok(figureCss.includes(cls), `figure.css 缺少基础类 ${cls}`);
    assert.ok(CANVAS_BASE_CSS.includes(cls), `CANVAS_BASE_CSS 缺少基础类 ${cls}`);
  }
});

/** 轻量 CSS 规则解析器：按属性粒度提取顶层与 @container 内的归一化声明表，防止 figure.css 与 CANVAS_BASE_CSS 悄悄分叉 */
function parseNormalizedCssRules(cssText) {
  const clean = cssText.replace(/\/\*[\s\S]*?\*\//gu, '');
  const rules = new Map();
  const parseDecls = (body) => {
    const props = new Map();
    for (const raw of body.split(';')) {
      const item = raw.trim();
      if (!item) continue;
      const idx = item.indexOf(':');
      if (idx < 0) continue;
      const prop = item.slice(0, idx).trim();
      const val = item
        .slice(idx + 1)
        .trim()
        .replace(/\s+/gu, ' ')
        .replace(/0\.(\d+)/gu, '.$1');
      props.set(prop, val);
    }
    return props;
  };

  const walk = (src, prefix) => {
    let i = 0;
    while (i < src.length) {
      while (i < src.length && /\s/u.test(src[i])) i += 1;
      if (i >= src.length) break;
      const open = src.indexOf('{', i);
      if (open < 0) break;
      const head = src.slice(i, open).replace(/\s+/gu, ' ').trim();
      let depth = 1;
      let j = open + 1;
      while (j < src.length && depth > 0) {
        if (src[j] === '{') depth += 1;
        else if (src[j] === '}') depth -= 1;
        j += 1;
      }
      const inner = src.slice(open + 1, j - 1);
      if (head.startsWith('@container')) {
        walk(inner, `${head} :: `);
      } else {
        const key = `${prefix}${head}`;
        const prev = rules.get(key) || new Map();
        for (const [prop, val] of parseDecls(inner).entries()) {
          prev.set(prop, val);
        }
        rules.set(key, prev);
      }
      i = j;
    }
  };
  walk(clean, '');
  return rules;
}

test('防分叉守卫：figure.css 与 CANVAS_BASE_CSS 所有非白名单属性逐条声明一致', () => {
  const figureRules = parseNormalizedCssRules(readRepo('covey/assets/figure/figure.css'));
  const canvasRules = parseNormalizedCssRules(CANVAS_BASE_CSS);

  // 整块有意不同的仅限浅/深两套主题色板变量声明块
  const ALLOWED_WHOLE_DIFF = new Set([
    ':root, [data-theme="light"]',
    '[data-theme="dark"]',
  ]);
  // 其余共享选择器仅按属性级白名单放行（例如 320px 卡片宽 vs 100% 满宽、暖石底色与过渡动效），其余属性必须完全一致
  const ALLOWED_PROP_DIFF = new Map([
    ['html, body', new Set(['background', 'color', 'padding'])],
    ['body', new Set(['width', 'max-width', 'font', 'color', '-webkit-font-smoothing', 'overflow-x'])],
    ['.fig', new Set(['width', 'max-width', 'padding', 'border-radius', 'overflow'])],
    ['.seg .on', new Set(['background'])],
    ['.result', new Set(['background'])],
    ['[data-node]', new Set(['transition'])],
  ]);
  const CANVAS_ONLY = new Set([
    '@container (min-width: 520px) :: .lane',
    '@container (min-width: 560px) :: .stats',
    '[data-node]:hover',
    '[data-node].is-selected',
  ]);

  for (const [sel, fProps] of figureRules.entries()) {
    assert.ok(canvasRules.has(sel), `CANVAS_BASE_CSS 缺失 figure.css 的规则：${sel}`);
    if (ALLOWED_WHOLE_DIFF.has(sel)) continue;
    const cProps = canvasRules.get(sel);
    const allowedProps = ALLOWED_PROP_DIFF.get(sel) || new Set();
    const allProps = new Set([...fProps.keys(), ...cProps.keys()]);
    for (const prop of allProps) {
      if (allowedProps.has(prop)) continue;
      assert.equal(
        cProps.get(prop),
        fProps.get(prop),
        `figure.css 与 CANVAS_BASE_CSS 在「${sel}」的属性「${prop}」发生样式分叉`,
      );
    }
  }
  for (const sel of canvasRules.keys()) {
    if (CANVAS_ONLY.has(sel)) continue;
    assert.ok(figureRules.has(sel), `CANVAS_BASE_CSS 新增了未同步进 figure.css（且未进白名单）的规则：${sel}`);
  }
});

test('加载计数按 token 独立追踪：数据刷新不闪烁，旧帧迟到 load 被忽略，二次 load 立刻拦截', () => {
  const tracker = canvasDoc.createCanvasLoadTracker();
  tracker.setActive('tok-A', 'light');
  assert.deepEqual(tracker.onLoad('tok-A', 'light'), { loads: 1, allowTheme: true, navBlocked: false });

  // 同一 token 重复调用 setActive（模拟 useTurns 数据轮询刷新）：不重置计数，不闪烁
  tracker.setActive('tok-A', 'light');
  assert.equal(tracker.get('tok-A', 'light').loads, 1);

  // 切换到新 token 后，即便新帧 onLoad 抢在 useEffect 前到来，从 0 -> 1 正常首载
  tracker.setActive('tok-B', 'dark');
  assert.deepEqual(tracker.onLoad('tok-B', 'dark'), { loads: 1, allowTheme: true, navBlocked: false });

  // 旧 token 迟到的 load 被直接忽略，不干扰新 token 状态
  assert.equal(tracker.onLoad('tok-A', 'light'), null);
  assert.equal(tracker.get('tok-B', 'dark').navBlocked, false);

  // 同一激活 token 的第二次 load（异常自导航）立刻拦截
  assert.deepEqual(tracker.onLoad('tok-B', 'dark'), { loads: 2, allowTheme: false, navBlocked: true });
  assert.equal(tracker.get('tok-B', 'dark').navBlocked, true);
});

test('v90 原生宽屏视图契约：flow/chart/table 白名单校验、零 iframe 与分屏摘录联动', () => {
  const flowSpec = {
    kind: 'flow',
    caption: 'Verifier 合成全流程',
    subtitle: '点击节点查看机制',
    views: [
      {
        label: '整体流程',
        stages: [
          { title: '1. 输入', nodes: [{ id: 'n1', title: '解析工单', tone: 'blue', tag: '入口' }] },
          { title: '2. 校验', nodes: [{ id: 'n2', title: '合并检查', tone: 'red', detail: '旧单漏合并' }] },
        ],
      },
    ],
  };
  const chartSpec = {
    kind: 'chart',
    caption: '24 小时并发供给对比',
    y_unit: '槽',
    views: [
      {
        label: '稳健推荐',
        x: ['00:00', '14:00'],
        kpis: [{ label: '峰余量', value: '+292', unit: '槽', tone: 'ok' }],
        series: [
          { name: '常驻', type: 'bar', stack: 'cap', tone: 'blue', data: [1600, 1600] },
          { name: '峰值', type: 'line', tone: 'red', data: [1100, 2508] },
        ],
        lines: [{ label: '底盘', value: 2800, tone: 'blue', dashed: true }],
      },
    ],
  };
  const tableSpec = {
    kind: 'table',
    caption: '飞书读写 P50/P90 耗时拆解',
    views: [
      {
        label: 'P90',
        default_sort: { col: 'p90', dir: 'desc' },
        filter_col: 'cat',
        columns: [
          { key: 'op', label: '操作', type: 'text', align: 'left', sortable: true },
          { key: 'cat', label: '类别', type: 'badge', align: 'left', sortable: true },
          { key: 'p90', label: 'P90', type: 'number', align: 'right', sortable: true, unit: 'ms', red_above: 5000 },
          { key: 'parts', label: '构成', type: 'bar', align: 'left', sortable: true, hide_mobile: true },
        ],
        rows: [
          {
            id: 'r1',
            tone: 'red',
            cells: {
              op: '冷会话翻页',
              cat: '读',
              p90: 7450,
              parts: [{ label: '排队', value: 6210, tone: 'red' }],
            },
            detail: '全量同步期持锁',
          },
        ],
      },
    ],
  };

  assert.equal(nativeSpecOf(flowSpec)?.kind, 'flow');
  assert.equal(nativeSpecOf(chartSpec)?.kind, 'chart');
  assert.equal(nativeSpecOf(tableSpec)?.kind, 'table');
  assert.equal(nativeSpecOf({ kind: 'chart', caption: 'bad', views: [{ label: '', x: ['a'], series: [{ name: 's', type: 'line', data: [Number.NaN] }] }] }), null);

  const parsed = canvasesOf([
    { id: 'c0', kind: 'native', image_id: '11223344aabbccdd', caption: '流程', spec: flowSpec, html: '<script>evil()</script>' },
    { id: 'c1', kind: 'native', caption: '图', spec: chartSpec },
    { id: 'c2', kind: 'native', caption: '表', spec: tableSpec },
    { id: 'bad', kind: 'native', caption: '缺规格' },
  ]);
  assert.equal(parsed?.length, 3);
  assert.equal(parsed?.[0].kind, 'native');
  assert.equal(parsed?.[0].html, undefined, '原生视图绝不携带 html 载荷');
  assert.equal(parsed?.[0].spec?.kind, 'flow');
  assert.equal(parsed?.[1].spec?.kind, 'chart');
  assert.equal(parsed?.[2].spec?.kind, 'table');

  // 原生视图组件零 iframe、零 dangerouslySetInnerHTML、ECharts 独立拆包且分屏页接通摘录
  for (const rel of [
    'web/client/src/cv/NativeFlowView.tsx',
    'web/client/src/cv/NativeChartView.tsx',
    'web/client/src/cv/NativeTableView.tsx',
  ]) {
    const src = readRepo(rel);
    assert.doesNotMatch(src, /<iframe\b/iu, `${rel} 不得使用 iframe`);
    assert.doesNotMatch(src, /dangerouslySetInnerHTML/u, `${rel} 不得使用 dangerouslySetInnerHTML`);
  }
  assert.match(readRepo('web/vite-vendor-chunks.ts'), /vendor-echarts/u, 'ECharts 须拆入独立 vendor-echarts 分块');
  assert.match(readRepo('web/client/src/cv/CanvasDocView.tsx'), /NoteExcerptCtx\.Provider/u, '分屏画布页须接通 NoteExcerptCtx');
  assert.match(readRepo('web/client/src/cv/CanvasDocView.tsx'), /SelectionToolbar/u, '分屏画布页须支持原生划词摘录浮条');
  assert.match(readRepo('web/client/src/cv/GlobalNoteRail.tsx'), /parsed\?\.docKind === 'canvas'/u, '全局笔记栏须自动跟随画布分屏所属话题');
});

test('二期复审回归：超限拒收不静默截断、ID 去重、emoji 码点截断、ECharts 重试与手机划词', () => {
  // 1. 超上限数组直接拒收，不静默丢弃
  assert.equal(
    nativeSpecOf({
      kind: 'chart',
      caption: '超KPI',
      views: [{
        label: '',
        x: ['a'],
        kpis: Array.from({ length: 7 }, (_, i) => ({ label: `k${i}`, value: `${i}` })),
        series: [{ name: 's', type: 'line', data: [1] }],
      }],
    }),
    null,
  );
  assert.equal(
    nativeSpecOf({
      kind: 'chart',
      caption: '超参考线',
      views: [{
        label: '',
        x: ['a'],
        lines: Array.from({ length: 5 }, (_, i) => ({ label: `l${i}`, value: i })),
        series: [{ name: 's', type: 'line', data: [1] }],
      }],
    }),
    null,
  );
  assert.equal(
    nativeSpecOf({
      kind: 'table',
      caption: '超堆叠段',
      views: [{
        label: '',
        columns: [{ key: 'op', label: '操作', type: 'text' }, { key: 'b', label: '构成', type: 'bar' }],
        rows: [{ cells: { op: 'a', b: Array.from({ length: 7 }, (_, i) => ({ label: `s${i}`, value: 1 })) } }],
      }],
    }),
    null,
  );

  // 2. 流程图节点与表格行 ID 查重且不抢占显式 ID，40 码点截断后仍去重
  const longBase = 'x'.repeat(45);
  const dedupFlow = nativeSpecOf({
    kind: 'flow',
    caption: '🔥'.repeat(205),
    views: [{
      label: '',
      stages: [{
        title: '阶段',
        nodes: [
          { title: '无ID' },
          { id: 'n1', title: '显式n1' },
          { id: 'dup', title: '重复1' },
          { id: 'dup', title: '重复2' },
          { id: 'dup-2', title: '显式dup-2' },
          { id: `${longBase}A`, title: '长1' },
          { id: `${longBase}B`, title: '长2' },
        ],
      }],
    }],
  });
  assert.ok(dedupFlow && dedupFlow.kind === 'flow');
  // emoji 截断按码点切，绝不产生孤立代理项
  assert.equal(Array.from(dedupFlow.caption).length, 200);
  assert.ok(dedupFlow.caption.endsWith('…'));
  assert.doesNotThrow(() => encodeURIComponent(dedupFlow.caption));
  const fIds = dedupFlow.views[0].stages[0].nodes.map((n) => n.id);
  assert.deepEqual(fIds.slice(0, 5), ['n2', 'n1', 'dup', 'dup-3', 'dup-2']);
  assert.equal(new Set(fIds).size, fIds.length);
  assert.ok(fIds.every((id) => Array.from(id).length <= 40));

  const dedupTable = nativeSpecOf({
    kind: 'table',
    caption: '行去重',
    views: [{
      label: '',
      columns: [{ key: 'op', label: '操作', type: 'text' }],
      rows: [
        { cells: { op: 'a' } },
        { id: 'r1', cells: { op: 'b' } },
        { id: 'row', cells: { op: 'c' } },
        { id: 'row', cells: { op: 'd' } },
      ],
    }],
  });
  assert.ok(dedupTable && dedupTable.kind === 'table');
  assert.deepEqual(dedupTable.views[0].rows.map((r) => r.id), ['r2', 'r1', 'row', 'row-2']);

  // 3. capCanvasMeta 不静默截断，超上限显式给出余项计数提示
  const ten = Array.from({ length: 10 }, (_, i) => ({ k: `项${i}`, v: `${i}` }));
  const capped = capCanvasMeta(ten, 8);
  assert.equal(capped.length, 8);
  assert.deepEqual(capped[7], { k: '更多', v: '其余 3 项见上方说明' });
  assert.equal(capCanvasMeta(ten.slice(0, 6), 8).length, 6);

  // 4. 关键交互与错误恢复源码契约
  const chartSrc = readRepo('web/client/src/cv/NativeChartView.tsx');
  assert.match(chartSrc, /echartsLoader = null/u, 'ECharts 加载失败必须清掉缓存以便重试');
  assert.match(chartSrc, /console\.error\(/u, 'ECharts 加载失败必须记日志');
  assert.match(chartSrc, /data-testid="native-chart-retry"/u, 'ECharts 失败界面须提供重试加载按钮');
  assert.doesNotMatch(chartSrc, /hasFallbackImages/u, '不得保留走不到的 hasFallbackImages 分支');
  assert.doesNotMatch(chartSrc, /#[0-9A-Fa-f]{6}/u, 'readPalette 应直接读 tokens.css 变量，不写死过时兜底色');

  const docSrc = readRepo('web/client/src/cv/CanvasDocView.tsx');
  assert.match(docSrc, /copyText\(/u, '画布页复制须走共享 copyText');
  assert.match(docSrc, /toast\.error\('没复制上，请手动复制'\)/u, '复制失败须给明确提示');
  assert.match(docSrc, /addEventListener\('touchend'/u, '手机全屏画布页须监听 touchend 弹划词条');
  assert.match(docSrc, /addEventListener\('selectionchange'/u, '手机全屏画布页须监听 selectionchange 弹划词条');
  assert.match(docSrc, /bodyEl\?\.addEventListener\('scroll',\s*onScrollOrResize,\s*\{\s*passive:\s*true,\s*capture:\s*true\s*\}\)/u, '滚动收起浮条须仅挂在画布 body 容器的 capture 阶段');
  assert.doesNotMatch(docSrc, /window\.addEventListener\('scroll'/u, '不得把 scroll capture 挂在 window 上以免分屏左侧对话滚动误关浮条');
  assert.match(docSrc, /topicAllows\(topic, 'say'\)/u, '只读话题须隐藏追问入口');
  assert.match(docSrc, /data-canvas-host="1"/u, '画布页须使用 data-canvas-host 而非假 seq');
  assert.doesNotMatch(docSrc, /effectiveSeq \?\? 1/u, '画布页不得伪造 data-seq=1');

  for (const rel of [
    'web/client/src/cv/NativeFlowView.tsx',
    'web/client/src/cv/NativeTableView.tsx',
    'web/client/src/cv/NativeChartView.tsx',
  ]) {
    assert.doesNotMatch(readRepo(rel), /\.slice\(0,\s*6\)/u, `${rel} 不得对详情元信息做静默 slice(0, 6)`);
  }
  const canvasCss = readRepo('web/client/src/cv/canvas.css');
  assert.match(canvasCss, /\.cv-flow-node\s*\{[^}]*-webkit-user-select:\s*text/su, '流程节点须覆盖 feel.css 的 [role=button] user-select:none 以支持 Safari/iOS 划词');
  assert.match(canvasCss, /\.cv\.m\s+\.cv-tbl-sort\s*\{[^}]*min-height:\s*var\(--hit\)/su, '手机端热区须统一使用 44px --hit 令牌');
  const clipSrc = readRepo('web/client/src/lib/clipboard.ts');
  assert.match(clipSrc, /savedRanges/u, 'copyText 回退 execCommand 失败时须恢复原选区 Range，避免 WebKit 下清空用户选区');
  assert.match(clipSrc, /finally\s*\{/u, 'copyText 回退路径须用 finally 清理隐藏 textarea 与恢复选区');
});

test('ECharts 6.1 真实 SSR 渲染行为：参考线超出数据范围、无右轴数据系列、图例藏系列与负阈值均真实绘出', () => {
  const testPal = {
    colors: ['#1F54C7', '#147548', '#C25E00', '#B82626', '#5E47C2', '#64748B'],
    tone: { neutral: '#64748B', blue: '#1F54C7', ok: '#147548', warn: '#C25E00', red: '#B82626' },
    grid: 'rgba(28, 27, 24, 0.09)',
    axis: '#5B574E',
    text: '#1C1B18',
    tipBg: '#FFFFFF',
    tipLine: 'rgba(28, 27, 24, 0.16)',
  };

  const renderWithMeta = (spec, extraOption, width = 640) => {
    const inst = echarts.init(null, null, { renderer: 'svg', ssr: true, width, height: 320 });
    try {
      const opt = buildNativeChartOption(spec, spec.views[0], testPal, width);
      if (extraOption) Object.assign(opt, extraOption);
      inst.setOption(opt);
      const svg = inst.renderToSVGString();
      const linePixels = (spec.views[0].lines || []).map((ln) => ({
        label: ln.label,
        y: Number(inst.convertToPixel({ yAxisIndex: ln.y_axis === 1 ? 1 : 0 }, ln.value)),
      }));
      return { svg, linePixels };
    } finally {
      inst.dispose();
    }
  };
  const renderSvg = (spec, extraOption, width = 640) => renderWithMeta(spec, extraOption, width).svg;
  const extractDashedYs = (svg) =>
    [...svg.matchAll(/<path[^>]*d="M[\d.+-]+\s+([\d.+-]+)L[\d.+-]+\s+([\d.+-]+)"[^>]*stroke-dasharray="[^"]+"/gu)]
      .filter((m) => Math.abs(Number(m[1]) - Number(m[2])) < 1)
      .map((m) => Number(m[1]));
  const minLeftTickGap = (svg) => {
    const ys = [...svg.matchAll(/<text[^>]*transform="translate\(([\d.]+)\s+([\d.]+)\)"[^>]*>([^<]+)<\/text>/gu)]
      .map((m) => ({ x: Number(m[1]), y: Number(m[2]) }))
      .filter((t) => Math.abs(t.x - 44) < 2)
      .map((t) => t.y)
      .sort((a, b) => a - b);
    let gap = Infinity;
    for (let i = 1; i < ys.length; i += 1) gap = Math.min(gap, ys[i] - ys[i - 1]);
    return { count: ys.length, gap };
  };

  // 场景 A：左轴数据 100~300，阈值参考线 500（高于全部数据）-> SVG 必须画出参考线与标签，且虚线 y 落在绘图区内
  const svgA = renderSvg({
    kind: 'chart',
    caption: '阈值高于数据',
    y_unit: 'ms',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: '耗时', type: 'line', tone: 'blue', data: [100, 200, 300] }],
      lines: [{ label: '上限 500', value: 500, tone: 'red', dashed: true }],
    }],
  });
  assert.ok(svgA.includes('上限 500'), '场景 A：高于数据的参考线标签必须渲染进 SVG');
  const ysA = extractDashedYs(svgA);
  assert.ok(ysA.length >= 1 && ysA.every((y) => y > 25 && y < 275), `场景 A：参考虚线须落在绘图区内，实际 y=${ysA.join(',')}`);
  assert.ok(svgA.includes('>600<'), '场景 A：顶刻度应圆整到 600 以留出标签空间');

  // 场景 B：左轴有 QPS，右轴仅有 SLO 2% 参考线、无任何右轴数据系列 -> 必须绘出 SLO 2%，且右轴不能退回 0~1 空刻度
  const svgB = renderSvg({
    kind: 'chart',
    caption: '右轴仅参考线',
    y_label: 'QPS',
    y2_label: '错误率',
    y2_unit: '%',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: 'QPS', type: 'bar', tone: 'blue', data: [1000, 2000, 3000] }],
      lines: [{ label: 'SLO 2%', value: 2, tone: 'warn', dashed: true, y_axis: 1 }],
    }],
  });
  assert.ok(svgB.includes('SLO 2%'), '场景 B：无右轴数据系列时右轴参考线必须绘出');
  const ysB = extractDashedYs(svgB);
  assert.ok(ysB.length >= 1 && ysB.every((y) => y > 25 && y < 275), `场景 B：右轴参考虚线须落在绘图区内，实际 y=${ysB.join(',')}`);
  assert.ok(svgB.includes('>2.5<'), '场景 B：右轴刻度须覆盖到 2.5，不得退回 0~1 空刻度');
  assert.ok(!svgB.includes('>0.2<'), '场景 B：右轴不得出现 0~1 默认空刻度');

  // 场景 C：右轴数据 1~3 + SLO 2%，通过图例隐藏全部右轴数据系列后，参考线仍必须留在图上
  const specC = {
    kind: 'chart',
    caption: '藏图例保参考线',
    y_label: 'QPS',
    y2_label: '错误率',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [
        { name: 'QPS', type: 'bar', tone: 'blue', data: [1000, 2000, 3000] },
        { name: '错误率', type: 'line', tone: 'red', y_axis: 1, data: [1, 2, 3] },
      ],
      lines: [{ label: 'SLO 2%', value: 2, tone: 'warn', dashed: true, y_axis: 1 }],
    }],
  };
  const baseOptC = buildNativeChartOption(specC, specC.views[0], testPal, 640);
  const svgC = renderSvg(specC, {
    legend: { ...(baseOptC.legend), selected: { QPS: true, 错误率: false } },
  });
  assert.ok(svgC.includes('SLO 2%'), '场景 C：图例隐藏右轴唯一数据系列后，SLO 2% 仍须留在 SVG 中');
  const ysC = extractDashedYs(svgC);
  assert.ok(ysC.length >= 1 && ysC.every((y) => y > 25 && y < 275), `场景 C：隐藏系列后虚线仍须落在绘图区内，实际 y=${ysC.join(',')}`);

  // 场景 D：右轴数据 0.1~0.3，SLO 2%（远高于右轴数据）-> 必须绘出参考线
  const svgD = renderSvg({
    kind: 'chart',
    caption: '右轴数据远低于 SLO',
    y_label: 'QPS',
    y2_label: '错误率',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [
        { name: 'QPS', type: 'bar', tone: 'blue', data: [1000, 2000, 3000] },
        { name: '错误率', type: 'line', tone: 'red', y_axis: 1, data: [0.1, 0.2, 0.3] },
      ],
      lines: [{ label: 'SLO 2%', value: 2, tone: 'warn', dashed: true, y_axis: 1 }],
    }],
  });
  assert.ok(svgD.includes('SLO 2%'), '场景 D：右轴参考线高于右轴数据时仍须绘出');
  const ysD = extractDashedYs(svgD);
  assert.ok(ysD.length >= 1 && ysD.every((y) => y > 25 && y < 275), `场景 D：右轴高于数据参考虚线须落在绘图区内，实际 y=${ysD.join(',')}`);

  // 场景 E：左轴正数据 + 负值参考线 -5 -> 必须向下扩展纵轴并绘出
  const svgE = renderSvg({
    kind: 'chart',
    caption: '负参考线',
    views: [{
      label: '',
      x: ['A', 'B', 'C'],
      series: [{ name: '差值', type: 'line', tone: 'blue', data: [10, 20, 30] }],
      lines: [{ label: '下限 -5', value: -5, tone: 'red', dashed: true }],
    }],
  });
  assert.ok(svgE.includes('下限 -5'), '场景 E：负参考线须向下扩展纵轴并绘出');
  const ysE = extractDashedYs(svgE);
  assert.ok(ysE.length >= 1 && ysE.every((y) => y > 25 && y < 275), `场景 E：负参考虚线须落在绘图区内，实际 y=${ysE.join(',')}`);

  // 场景 F：全系列放右轴时，左轴 yAxis[0].show 为 false，不画空左轴刻度
  const specF = {
    kind: 'chart',
    caption: '全右轴',
    y2_label: '总量',
    views: [{
      label: '',
      x: ['A', 'B'],
      series: [{ name: '总量', type: 'bar', tone: 'blue', y_axis: 1, data: [100, 200] }],
    }],
  };
  const optF = buildNativeChartOption(specF, specF.views[0], testPal, 640);
  assert.equal(optF.yAxis[0].show, false, '场景 F：全右轴时左轴应隐藏不画空刻度');

  // 场景 G：窄屏大数值（355M + 400M 参考线）走紧凑刻度格式（M/K），不被超长数字挤占或裁切
  const svgG = renderSvg({
    kind: 'chart',
    caption: '大数值紧凑刻度',
    y_unit: '次',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: '调用', type: 'bar', tone: 'blue', data: [120000000, 280000000, 355800000] }],
      lines: [{ label: '上限 400M', value: 400000000, tone: 'red', dashed: true }],
    }],
  }, null, 360);
  assert.ok(svgG.includes('>400M<') && svgG.includes('>500M<'), '场景 G：大数值刻度应格式化为 400M/500M 紧凑写法');
  assert.ok(!svgG.includes('400,000,000'), '场景 G：不得在窄屏输出超长未缩写数字刻度');
  assert.ok(svgG.includes('上限 400M'), '场景 G：大数值参考线标签须正常绘出');

  // 场景 H：3 位以上小数参考线（precision: -1），不得被四舍五入到 0 或 0.01 导致错位/消失
  const h1 = renderWithMeta({
    kind: 'chart',
    caption: '小数 SLO',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: '错误率', type: 'line', tone: 'blue', data: [0.001, 0.002, 0.003] }],
      lines: [{ label: 'SLO 0.002', value: 0.002, tone: 'warn', dashed: true }],
    }],
  });
  const ysH1 = extractDashedYs(h1.svg);
  assert.equal(ysH1.length, 1, '场景 H1：0.002 参考线必须真实绘出');
  assert.ok(
    Math.abs(ysH1[0] - h1.linePixels[0].y) < 1.5,
    `场景 H1：0.002 虚线 y=${ysH1[0]} 应紧贴 convertToPixel=${h1.linePixels[0].y}，不得落回纵轴 0 位置`,
  );

  const h2 = renderWithMeta({
    kind: 'chart',
    caption: '小数上限',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: '错误率', type: 'line', tone: 'blue', data: [0.001, 0.002, 0.003] }],
      lines: [{ label: '上限 0.005', value: 0.005, tone: 'red', dashed: true }],
    }],
  });
  const ysH2 = extractDashedYs(h2.svg);
  assert.ok(h2.svg.includes('上限 0.005') && ysH2.length === 1, '场景 H2：0.005 不得取整为 0.01 出界消失');
  assert.ok(
    Math.abs(ysH2[0] - h2.linePixels[0].y) < 1.5,
    `场景 H2：0.005 虚线 y=${ysH2[0]} 应紧贴 convertToPixel=${h2.linePixels[0].y}`,
  );

  const h3 = renderWithMeta({
    kind: 'chart',
    caption: '三位小数阈值',
    views: [{
      label: '',
      x: ['10:00', '11:00', '12:00'],
      series: [{ name: '比例', type: 'line', tone: 'blue', data: [0.1, 0.2, 0.3] }],
      lines: [{ label: '阈值 0.125', value: 0.125, tone: 'warn', dashed: true }],
    }],
  });
  const ysH3 = extractDashedYs(h3.svg);
  assert.equal(ysH3.length, 1);
  assert.ok(
    Math.abs(ysH3[0] - h3.linePixels[0].y) < 1.5,
    `场景 H3：0.125 虚线 y=${ysH3[0]} 应紧贴 convertToPixel=${h3.linePixels[0].y}，不得偏到 0.13`,
  );

  // 场景 I：上下双参考线（+500 & -50）与负数据配正阈值（-30..-10 & 5），相邻纵轴刻度间距 >= 20px 不叠字
  const i1 = renderSvg({
    kind: 'chart',
    caption: '上下双参考线',
    views: [{
      label: '',
      x: ['A', 'B', 'C'],
      series: [{ name: '差值', type: 'line', tone: 'blue', data: [100, 200, 300] }],
      lines: [
        { label: '上限 500', value: 500, tone: 'red', dashed: true },
        { label: '下限 -50', value: -50, tone: 'warn', dashed: true },
      ],
    }],
  });
  const gapI1 = minLeftTickGap(i1);
  assert.ok(gapI1.count >= 4 && gapI1.gap >= 20, `场景 I1：上下双参考线纵轴刻度须整齐不叠字，实际 gap=${gapI1.gap}`);
  assert.ok(i1.includes('上限 500') && i1.includes('下限 -50'));

  const i2 = renderSvg({
    kind: 'chart',
    caption: '负数据配正阈值',
    views: [{
      label: '',
      x: ['A', 'B', 'C'],
      series: [{ name: '偏移', type: 'line', tone: 'blue', data: [-30, -20, -10] }],
      lines: [{ label: '阈值 5', value: 5, tone: 'warn', dashed: true }],
    }],
  });
  const gapI2 = minLeftTickGap(i2);
  assert.ok(gapI2.count >= 4 && gapI2.gap >= 20, `场景 I2：负数据配正阈值纵轴刻度须整齐不叠字，实际 gap=${gapI2.gap}`);
  assert.ok(i2.includes('阈值 5'));
});
