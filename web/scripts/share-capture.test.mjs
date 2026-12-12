// 发送前图片标注、长图/文档/网页分享纯逻辑与 XSS 安全防护单测。
// 跑：npm run test:share-capture
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import {
  ANNOTATE_COLORS,
  ANNOTATE_SIZES,
  annotatedFileName,
  clampRect,
  drawAnnotation,
  fitCanvasBox,
  formatAnnotatedName,
  hitHandle,
  isFullCrop,
  mosaicCells,
  moveRect,
  normalizeRect,
  pointInRect,
  resizeRect,
} from '../client/src/cv/imageAnnotator.ts';
import {
  escapeHtml,
  isSafeShareImageUrl,
  normalizeShareInput,
  renderShareDocument,
  renderShareMarkdown,
  safeLinkHref,
} from '../shared/shareHtml.ts';
import {
  MAX_CANVAS_DIM,
  MAX_CANVAS_PIXELS,
  longImageCanvasBudget,
  renderLongImage,
} from '../client/src/cv/longImage.ts';
import {
  MAX_FEISHU_DOC_BYTES,
  MAX_SHARE_PAYLOAD_BYTES,
  MAX_SHARE_TURNS,
  buildForwardToLeadPayload,
  collectRoundImageIds,
  composeShareMarkdown,
  defaultShareTitle,
  roundSelectionSignature,
  roundsToBodyMarkdown,
  roundsToMarkdown,
  roundsToShareTurns,
  selectableLeadProjects,
  shareMarkdownHeader,
  validateFeishuDoc,
  validateFeishuDocPrepared,
  validateWebShare,
  validateWebSharePrepared,
} from '../client/src/cv/shareFormat.ts';

const readCv = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');

test('图片标注几何与画布适配：选区规整、超小图钳制、8 方向缩放、画布缩放与马赛克网格', () => {
  assert.deepEqual(normalizeRect(100, 80, 20, 10), { x: 20, y: 10, w: 80, h: 70 });
  assert.deepEqual(clampRect({ x: -10, y: 50, w: 120, h: 90 }, 100, 100), { x: 0, y: 10, w: 100, h: 90 });
  assert.deepEqual(clampRect({ x: 2, y: 2, w: 3, h: 3 }, 4, 4, 8), { x: 0, y: 0, w: 4, h: 4 }, '图片小于最小边时不超过原图尺寸');
  assert.deepEqual(moveRect({ x: 10, y: 20, w: 40, h: 30 }, 80, 90, 100, 100), { x: 60, y: 70, w: 40, h: 30 });
  assert.equal(isFullCrop({ x: 0, y: 0, w: 200, h: 100 }, 200, 100), true);
  assert.equal(isFullCrop({ x: 10, y: 0, w: 190, h: 100 }, 200, 100), false);

  // 画布等比适配：小图不放大，竖图按容器高收紧
  assert.deepEqual(fitCanvasBox(300, 200, 800, 600), { w: 300, h: 200 });
  assert.deepEqual(fitCanvasBox(400, 1000, 350, 400), { w: 160, h: 400 });
  assert.deepEqual(fitCanvasBox(1000, 500, 400, 500), { w: 400, h: 200 });

  const box = { x: 40, y: 50, w: 100, h: 80 };
  assert.equal(hitHandle(box, 41, 51), 'nw');
  assert.equal(hitHandle(box, 140, 130), 'se');
  assert.equal(hitHandle(box, 90, 90), null);
  assert.equal(pointInRect(box, 90, 90), true);
  assert.equal(pointInRect(box, 5, 5), false);

  const shrunk = resizeRect(box, 'se', -120, -100, 200, 200);
  assert.ok(shrunk.w >= 16 && shrunk.h >= 16, '缩小时保底最小选区尺寸');

  const cells = mosaicCells({ x: 10, y: 10, w: 25, h: 25 }, 10, 100, 100);
  assert.equal(cells.length, 9);
  assert.ok(ANNOTATE_COLORS.length >= 6 && ANNOTATE_SIZES.length >= 3);
  const sampleDate = new Date('2026-12-05T15:30:45Z');
  assert.match(formatAnnotatedName(sampleDate), /^标注图-\d{6}\.png$/u);
  assert.equal(annotatedFileName('photo.jpeg', 'jpg', sampleDate), 'photo.jpg');
  assert.equal(annotatedFileName('demo.png', 'png', sampleDate), 'demo.png');
  assert.match(annotatedFileName('noext', 'jpg', sampleDate), /^标注图-\d{6}\.jpg$/u);
});

test('图片标注绘制纯函数：裁切坐标偏移与马赛克无像素降级渲染', () => {
  const ops = [];
  const ctx = {
    strokeStyle: '',
    fillStyle: '',
    lineCap: '',
    lineJoin: '',
    lineWidth: 0,
    font: '',
    textBaseline: '',
    save: () => ops.push(['save']),
    restore: () => ops.push(['restore']),
    strokeRect: (x, y, w, h) => ops.push(['strokeRect', x, y, w, h]),
    fillRect: (x, y, w, h) => ops.push(['fillRect', x, y, w, h, ctx.fillStyle]),
    beginPath: () => ops.push(['beginPath']),
    moveTo: (x, y) => ops.push(['moveTo', x, y]),
    lineTo: (x, y) => ops.push(['lineTo', x, y]),
    closePath: () => ops.push(['closePath']),
    stroke: () => ops.push(['stroke']),
    fill: () => ops.push(['fill']),
    strokeText: (t, x, y) => ops.push(['strokeText', t, x, y]),
    fillText: (t, x, y) => ops.push(['fillText', t, x, y]),
  };

  drawAnnotation(ctx, { id: 'r1', tool: 'rect', rect: { x: 50, y: 60, w: 30, h: 20 }, color: '#ef4444', size: 4 }, null, 10, 20);
  assert.deepEqual(ops.find((o) => o[0] === 'strokeRect'), ['strokeRect', 40, 40, 30, 20]);

  ops.length = 0;
  drawAnnotation(ctx, { id: 'm1', tool: 'mosaic', rect: { x: 20, y: 20, w: 12, h: 12 }, block: 12 }, null, 5, 5);
  assert.deepEqual(ops.find((o) => o[0] === 'fillRect'), ['fillRect', 15, 15, 12, 12, '#888888']);

  ops.length = 0;
  drawAnnotation(ctx, { id: 't1', tool: 'text', at: { x: 40, y: 50 }, text: '说明', color: '#ef4444', size: 4 }, null, 10, 15);
  assert.deepEqual(ops.find((o) => o[0] === 'fillText'), ['fillText', '说明', 30, 35]);
});

test('输入框已移除网页截屏入口，完整保留粘贴/上传图片后的发送前标注与边界防护', () => {
  const composer = readCv('Composer.tsx');
  const files = readCv('ComposerFiles.tsx');
  const annotator = readCv('ImageAnnotator.tsx');
  const logic = readCv('imageAnnotator.ts');
  const attachments = readCv('attachments.ts');

  for (const oldName of ['ScreenCapture.tsx', 'screenCapture.ts', 'screenCapture.css']) {
    assert.equal(existsSync(new URL(`../client/src/cv/${oldName}`, import.meta.url)), false, `旧截屏文件应已清理：${oldName}`);
  }
  for (const [label, src] of [['Composer.tsx', composer], ['ComposerFiles.tsx', files], ['ImageAnnotator.tsx', annotator], ['imageAnnotator.ts', logic]]) {
    assert.doesNotMatch(src, /getDisplayMedia|captureScreenFrame|canScreenCapture|startCapture|截屏并标注/u, `${label} 不应残留网页截屏实现或入口`);
  }
  assert.doesNotMatch(composer, /\bScissors\b/u, 'Composer.tsx 不再引入剪刀截屏图标');

  assert.match(files, /ImageAnnotatorLazy/u, 'ComposerFiles.tsx 保留图片标注弹层懒加载');
  assert.match(files, /<ErrorBoundary/u, '懒加载标注弹层包有 ErrorBoundary 防整页崩溃');
  assert.match(files, /onEdit=\{!noFiles && a\.image && blobOf\(a\.key\)/u, '非答题态图片附件小卡保留发送前标注按钮');
  assert.match(files, /UPLOAD_MAX_BYTES/u, '替换附件前校验文件大小避免先删后拒丢原图');
  assert.match(attachments, /UPLOAD_MAX_FILES - getAttachments\(conv\)\.length/u, '附件替换读取实时列表长度而非旧闭包');

  assert.match(annotator, /aria-label="图片标注"/u, '标注弹层文案贴合图片标注场景');
  assert.match(annotator, /useState<AnnotateTool>\('rect'\)/u, '默认进入画框标注模式');
  assert.match(annotator, /setCrop\(\{ x: 0, y: 0, w, h \}\)/u, '默认选中整图');
  assert.match(annotator, /window\.addEventListener\('keydown', onKey, true\)/u, '捕获阶段拦 Esc 防穿透收回底层放大框');
  assert.match(annotator, /keyCode === 229/u, '兼容 Safari 与飞书内置浏览器中文输入法组字回车');
  assert.match(annotator, /onPointerCancel=\{onPointerCancel\}/u, '处理触屏中断清理草稿状态');
  assert.match(annotator, /exportCanvasBlob\(out, 'image\/jpeg'/u, 'PNG 超 20 MB 自动回退 JPEG 压缩');
  for (const toolId of ["'crop'", "'rect'", "'arrow'", "'pen'", "'mosaic'", "'text'"]) {
    assert.ok(annotator.includes(`id: ${toolId}`), `保留标注工具 ${toolId}`);
  }
});

test('网页分享渲染器：严格转义 XSS、过滤危险协议与图片、支持代码块/表格/折叠块与 nonce', () => {
  assert.equal(escapeHtml('<script>alert("x")</script>'), '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;');
  assert.equal(safeLinkHref('https://example.com/a?b=1'), 'https://example.com/a?b=1');
  assert.equal(safeLinkHref('javascript:alert(1)'), null);
  assert.equal(safeLinkHref('data:text/html,<script>'), null);
  assert.equal(isSafeShareImageUrl('data:image/png;base64,iVBORw0KGgo='), true);
  assert.equal(isSafeShareImageUrl('data:image/svg+xml;base64,PHN2Zz4='), false, '拒绝 SVG data URL 防脚本执行');
  assert.equal(isSafeShareImageUrl('https://evil.example/x.png'), false, '拒绝外链图片防追踪');

  const md = [
    '## 结论 <img src=x onerror=alert(1)>',
    '',
    '点击 [安全链接](https://example.com) 和 [危险链接](javascript:alert(1))。',
    '',
    '| 指标 | 结果 |',
    '| --- | --- |',
    '| 耗时 | 12ms |',
    '',
    '> [!WARNING] 注意事项',
    '> 不可跳过测试',
    '',
    '<details>',
    '<summary>展开日志</summary>',
    '```ts',
    'const x = "<script>";',
    '```',
    '</details>',
    '',
    '- [x] 已验证',
    '- [ ] 待部署',
  ].join('\n');

  const html = renderShareMarkdown(md);
  assert.doesNotMatch(html, /<img[^>]+onerror/iu);
  assert.doesNotMatch(html, /href="javascript:/iu);
  assert.match(html, /<a href="https:\/\/example\.com"/u);
  assert.match(html, /<table><thead><tr><th>指标<\/th><th>结果<\/th><\/tr><\/thead>/u);
  assert.match(html, /class="sh-call sh-call-warning"/u);
  assert.match(html, /<details class="sh-det"><summary>展开日志<\/summary>/u);
  assert.match(html, /&lt;script&gt;/u);
  assert.match(html, /class="sh-chk on"/u);

  const doc = renderShareDocument(
    {
      title: '测试 <script>x</script>',
      subtitle: 'T1342',
      theme: 'dark',
      turns: [
        {
          role: 'owner',
          who: '我',
          body: '看看这张图',
          images: [
            { dataUrl: 'data:image/png;base64,AAAA', alt: '合法图' },
            { dataUrl: 'data:image/svg+xml;base64,AAAA', alt: '非法图' },
          ],
        },
        { role: 'agent', who: 'Claude Code', body: md },
      ],
    },
    { scriptNonce: 'AbCdEf123456==' },
  );
  assert.match(doc, /data-theme="dark"/u);
  assert.match(doc, /<script nonce="AbCdEf123456==">/u);
  assert.match(doc, /data:image\/png;base64,AAAA/u);
  assert.doesNotMatch(doc, /image\/svg\+xml/u);
  assert.doesNotMatch(doc, /<title>.*<script>/u);
});

test('分享与转发格式化：去重图片、筛选可用负责人并构造转发正文与复用图片', () => {
  const round = {
    key: 't:2',
    seq: 2,
    who: 'Claude Code',
    owner: [
      {
        key: 't:1',
        seq: 1,
        role: 'owner',
        status: 'done',
        body: '请排查这张报错截图',
        started_at: 1764918000,
        images: [
          { id: '0123456789abcdef01234567', kind: 'sent', w: 100, h: 100 },
          { id: 'fedcba9876543210fedcba98', kind: 'sent', w: 100, h: 100, gone: true },
        ],
      },
    ],
    agent: {
      key: 't:2',
      seq: 2,
      role: 'agent',
      status: 'done',
      body: '根因已定位，见下方修复步骤。',
      ended_at: 1764918060,
      images: [
        { id: '0123456789abcdef01234567', kind: 'shown', w: 100, h: 100 },
        { id: '11223344556677889900aabb', kind: 'shown', w: 200, h: 200 },
      ],
    },
  };

  assert.deepEqual(collectRoundImageIds([round]), ['0123456789abcdef01234567', '11223344556677889900aabb']);
  const turns = roundsToShareTurns([round], new Map([['0123456789abcdef01234567', 'data:image/png;base64,AAAA']]));
  assert.equal(turns.length, 2);
  assert.equal(turns[0].images?.length, 1);

  const md = roundsToMarkdown('排查记录', 'T99', [round]);
  assert.match(md, /^# 排查记录/u);
  assert.match(md, /请排查这张报错截图/u);
  assert.match(md, /根因已定位/u);

  const fwd = buildForwardToLeadPayload([round], '请跟进修复', '排查记录', true);
  assert.match(fwd.text, /^请跟进修复\n\n【转发自网页对话：排查记录】/u);
  assert.deepEqual(fwd.reuseImages, ['0123456789abcdef01234567', '11223344556677889900aabb']);

  const fwdNoOwner = buildForwardToLeadPayload([round], '', '排查记录', false);
  assert.doesNotMatch(fwdNoOwner.text, /请排查这张报错截图/u);
  assert.deepEqual(fwdNoOwner.reuseImages, ['0123456789abcdef01234567', '11223344556677889900aabb']);

  const projects = [
    { key: 'p-cancel', title: '已取消专项', status: '已取消', lead_topic_key: 'l0', updated_at: 500 },
    { key: 'p-nolead', title: '无负责人', status: '在做', updated_at: 400 },
    { key: 'p-run', title: '前端优化', goal: '图片标注工具', status: '在做', lead_topic_key: 'l1', updated_at: 200 },
    { key: 'p-wait', title: '后端网关', goal: '鉴权', status: '等你', lead_topic_key: 'l2', updated_at: 100 },
  ];
  assert.deepEqual(selectableLeadProjects(projects).map((p) => p.key), ['p-wait', 'p-run']);
  assert.deepEqual(selectableLeadProjects(projects, '标注').map((p) => p.key), ['p-run']);
  assert.equal(defaultShareTitle('大厅', [round]), '请排查这张报错截图');
});

test('服务端分享入参校验：过滤不安全图片、支持长期有效与拒绝空列表', () => {
  const empty = normalizeShareInput({ title: '空', turns: [] });
  assert.equal(empty.ok, false);
  assert.match(empty.error, /至少选择一条对话/u);
  const ok = normalizeShareInput(
    {
      title: '  方案   讨论 ',
      expires_days: 0,
      theme: 'dark',
      turns: [
        {
          role: 'agent',
          who: 'Covey',
          body: '正文',
          images: [
            { dataUrl: 'data:image/png;base64,AAAA' },
            { dataUrl: 'javascript:alert(1)' },
          ],
        },
      ],
    },
    1_700_000_000,
  );
  assert.equal(ok.ok, true);
  assert.equal(ok.value.title, '方案 讨论');
  assert.equal(ok.value.expiresAt, null);
  assert.equal(ok.value.theme, 'dark');
  assert.equal(ok.value.turns[0].images?.length, 1);

  const timed = normalizeShareInput({ title: '7天', expires_days: 7, turns: [{ role: 'owner', who: '我', body: 'hi' }] }, 1_700_000_000);
  assert.equal(timed.ok, true);
  assert.equal(timed.value.expiresAt, 1_700_000_000 + 7 * 86400);
});

test('长图 2x 画布像素上限与分享发前校验：守住 iOS 16M 像素红线、200 KB 飞书文档与 50 条/2 MB 网页分享上限', () => {
  for (const w of [420, 740, 960]) {
    const b = longImageCanvasBudget(w, 2);
    assert.ok(b.maxPhysicalWidth * b.maxPhysicalHeight <= MAX_CANVAS_PIXELS, `${w}px 2x 物理面积超 16M`);
    assert.ok(b.maxPhysicalHeight <= MAX_CANVAS_DIM, `${w}px 2x 物理高度超 16000`);
  }
  assert.equal(validateFeishuDoc('短正文').ok, true);
  const bigDoc = validateFeishuDoc('中'.repeat(Math.ceil(MAX_FEISHU_DOC_BYTES / 3) + 10));
  assert.equal(bigDoc.ok, false);
  assert.match(bigDoc.error, /200 KB/u);

  const manyTurns = Array.from({ length: MAX_SHARE_TURNS + 1 }, (_, i) => ({ role: 'agent', who: 'Covey', body: `第 ${i} 条` }));
  const tooMany = validateWebShare({ title: '多轮', turns: manyTurns, theme: 'light' });
  assert.equal(tooMany.ok, false);
  assert.match(tooMany.error, /50 条/u);

  const hugeTurn = validateWebShare({
    title: '超大',
    turns: [{ role: 'agent', who: 'Covey', body: 'a'.repeat(MAX_SHARE_PAYLOAD_BYTES + 100) }],
    theme: 'light',
  });
  assert.equal(hugeTurn.ok, false);
  assert.match(hugeTurn.error, /2 MB/u);

  const r1 = [{ key: 'k1', seq: 1, who: 'Covey', owner: [{ key: 'o1', seq: 1, role: 'owner', status: 'done', body: '你好' }], agent: null }];
  const r1Clone = structuredClone(r1);
  assert.equal(roundSelectionSignature(r1), roundSelectionSignature(r1Clone), '克隆新数组引用不改变内容指纹');
  r1Clone[0].owner[0].body = '改了正文';
  assert.notEqual(roundSelectionSignature(r1), roundSelectionSignature(r1Clone));

  // 运行中的回复正在流式输出时不频繁触发签名抖动，等回复结束后再更新指纹
  const running1 = [{ key: 'k2', seq: 2, who: 'Covey', owner: [], agent: { key: 'a1', seq: 2, role: 'agent', status: 'running', body: '第一句' } }];
  const running2 = [{ key: 'k2', seq: 2, who: 'Covey', owner: [], agent: { key: 'a1', seq: 2, role: 'agent', status: 'running', body: '第一句加上很多流式输出内容' } }];
  const finished = [{ key: 'k2', seq: 2, who: 'Covey', owner: [], agent: { key: 'a1', seq: 2, role: 'agent', status: 'done', body: '最终定稿' } }];
  assert.equal(roundSelectionSignature(running1), roundSelectionSignature(running2), '运行中回复流式变化不反复触发长图重绘');
  assert.notEqual(roundSelectionSignature(running2), roundSelectionSignature(finished), '回复结束后立即刷新长图指纹');
});

test('长图导出后清空所有画布释放内存：2x 成功、2x 失败降级 1x 与彻底失败都归零画布尺寸', async () => {
  const prevDoc = globalThis.document;
  const makeMockCtx = () => ({
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 0,
    font: '',
    textBaseline: '',
    scale: () => {},
    save: () => {},
    restore: () => {},
    clip: () => {},
    beginPath: () => {},
    moveTo: () => {},
    lineTo: () => {},
    arcTo: () => {},
    arc: () => {},
    quadraticCurveTo: () => {},
    closePath: () => {},
    fill: () => {},
    stroke: () => {},
    fillRect: () => {},
    fillText: () => {},
    drawImage: () => {},
    measureText: (s) => ({ width: String(s).length * 8 }),
  });

  const runWithPolicy = async (toBlobPolicy) => {
    const created = [];
    const seenAtToBlob = [];
    globalThis.document = {
      createElement: (tag) => {
        if (tag !== 'canvas') throw new Error(`unexpected tag ${tag}`);
        const c = {
          width: 0,
          height: 0,
          getContext: () => makeMockCtx(),
          toBlob: (cb) => {
            seenAtToBlob.push({ w: c.width, h: c.height });
            const idx = seenAtToBlob.length - 1;
            const blob = toBlobPolicy(idx);
            setTimeout(() => cb(blob), 0);
          },
        };
        created.push(c);
        return c;
      },
    };
    const input = {
      title: '测试长图',
      subtitle: '对话记录',
      theme: 'light',
      turns: [{ role: 'agent', who: 'Covey', body: '一行测试正文' }],
    };
    try {
      const out = await renderLongImage(input, { width: 420 });
      return { ok: true, out, created, seenAtToBlob };
    } catch (err) {
      return { ok: false, err, created, seenAtToBlob };
    }
  };

  try {
    // 1. 2x 直接成功：toBlob 期间画布尺寸有效，完成后测量画布与绘制画布均归零
    const r2x = await runWithPolicy(() => new Blob(['png'], { type: 'image/png' }));
    assert.equal(r2x.ok, true, String(r2x.err ?? ''));
    assert.equal(r2x.seenAtToBlob.length, 1);
    assert.ok(r2x.seenAtToBlob[0].w > 0 && r2x.seenAtToBlob[0].h > 0, 'toBlob 执行时尚未清空画布');
    assert.ok(r2x.created.length >= 2);
    for (const c of r2x.created) {
      assert.equal(c.width, 0, '导出后画布 width 必须归零');
      assert.equal(c.height, 0, '导出后画布 height 必须归零');
    }

    // 2. 2x 导出返回 null 自动降级 1x 成功：2x 画布、1x 画布与测量画布全部归零
    const rFallback = await runWithPolicy((idx) => (idx === 0 ? null : new Blob(['png1x'], { type: 'image/png' })));
    assert.equal(rFallback.ok, true);
    assert.equal(rFallback.seenAtToBlob.length, 2);
    assert.equal(rFallback.seenAtToBlob[0].w, 840);
    assert.equal(rFallback.seenAtToBlob[1].w, 420);
    for (const c of rFallback.created) {
      assert.equal(c.width, 0);
      assert.equal(c.height, 0);
    }

    // 3. 2x 和 1x 都失败抛错：所有画布依然在 finally 里归零释放
    const rFail = await runWithPolicy(() => null);
    assert.equal(rFail.ok, false);
    for (const c of rFail.created) {
      assert.equal(c.width, 0);
      assert.equal(c.height, 0);
    }
  } finally {
    globalThis.document = prevDoc;
  }
});

test('弹层、标注、会话胶囊与宽表格共享防线：统一进 .cv 与 inert，防抖/竞态保护与统一 HScroll', () => {
  const share = readCv('ShareModal.tsx');
  assert.match(share, /TITLE_DEBOUNCE_MS/u);
  assert.match(share, /onCompositionStart/u);
  // 长图的竞态保护在 sharePreview.ts 的 LongImagePreview：晚到的旧结果按序号丢掉（行为见 share-preview.test.mjs）
  assert.match(share, /preview\.latest\(seq\)/u);
  assert.match(share, /from '@\/components\/ui\/dialog'/u, 'ShareModal 桌面端须迁到 Base UI Dialog（内置 .cv Portal 与焦点/遮罩管理）');
  assert.match(share, /RouteCloseGuard/u, 'ShareModal 须接入切路由自动关闭');

  const ia = readCv('ImageAnnotator.tsx');
  assert.match(ia, /from '@\/components\/ui\/dialog'/u, '标注弹层须迁到 Base UI Dialog（内置 .cv Portal、背景锁定与失活关闭）');
  assert.match(ia, /RouteCloseGuard/u, '标注弹层须接入切路由自动关闭');
  assert.match(ia, /zLayer="annotator"/u, '标注弹层须保持 --z-annotator 顶层层级');
  assert.doesNotMatch(ia, /document\.body/u, '标注弹层不再挂在 document.body');

  const sx = readCv('SessionChip.tsx');
  assert.match(sx, /useBackgroundInert\(open && !desktop && paneActive\)/u);
  assert.doesNotMatch(sx, /zIndex:\s*70\b/u);

  const mdt = readCv('MdTable.tsx');
  assert.match(mdt, /from '@\/components\/ui\/dialog'/u, 'MdTable 放大弹层须迁到 Base UI Dialog');
  assert.match(mdt, /RouteCloseGuard/u, 'MdTable 放大弹层须接入切路由自动关闭');
  assert.match(mdt, /<HScroll className="mdt-scroll"/u);
  assert.doesNotMatch(mdt, /useIsDesktop/u, '桌面与手机统一走 HScroll 透明渐隐与顶部轻工具条');
});

test('二轮补修 #8：分享弹窗标题打字不整份重算 Markdown/turns，增量字节校验与全量结果逐字节一致', () => {
  const utf8Len = (s) => new TextEncoder().encode(s).length;
  const bigRounds = Array.from({ length: 40 }, (_, i) => ({
    key: `t:${i + 1}`,
    seq: i + 1,
    who: 'Claude Code',
    owner: [{ key: `o:${i + 1}`, seq: i + 1, role: 'owner', status: 'done', body: `第 ${i + 1} 轮提问：${'排查细节'.repeat(80)}` }],
    agent: { key: `a:${i + 1}`, seq: i + 1, role: 'agent', status: 'done', body: `第 ${i + 1} 轮回复：\n${'方案说明与日志输出。'.repeat(120)}` },
  }));

  const bodyMd = roundsToBodyMarkdown(bigRounds);
  const bodyBytes = utf8Len(bodyMd);
  const turns = roundsToShareTurns(bigRounds);
  const turnsJsonBytes = utf8Len(JSON.stringify(turns));

  // 1. 组合 Markdown 与全量 roundsToMarkdown 逐字一致，含空标题、中文标题、有无副标题、空轮次
  for (const [title, subtitle, rounds] of [
    ['排查结论与方案', 'T99', bigRounds.slice(0, 3)],
    ['', '', bigRounds.slice(0, 2)],
    ['只有标题没有副标题', '', bigRounds.slice(0, 1)],
    ['空轮次测试', '子标题', []],
  ]) {
    const b = roundsToBodyMarkdown(rounds);
    assert.equal(composeShareMarkdown(title, subtitle, b), roundsToMarkdown(title, subtitle, rounds));
    assert.equal(
      shareMarkdownHeader(title, subtitle).length + (b ? b.length + 3 : 1),
      composeShareMarkdown(title, subtitle, b).length,
    );
    const fullDoc = validateFeishuDoc(roundsToMarkdown(title, subtitle, rounds));
    const prepDoc = validateFeishuDocPrepared(title, subtitle, utf8Len(b), Boolean(b));
    assert.deepEqual(prepDoc, fullDoc, `飞书文档预计算校验必须与全量逐字节一致（title=${title}）`);
  }

  // 2. 网页分享增量字节校验与全量 validateWebShare 逐字节一致（含不同 expiresAt、theme 与超限）
  for (const cfg of [
    { title: '正常中文标题', subtitle: '副标题', theme: 'light', expiresAt: 1_765_000_000 },
    { title: '长期分享 "引号" \\转义', subtitle: '', theme: 'dark', expiresAt: null },
    { title: '无过期参数', subtitle: undefined, theme: 'light', expiresAt: undefined },
  ]) {
    const fullWeb = validateWebShare({ ...cfg, turns });
    const prepWeb = validateWebSharePrepared({ ...cfg, turnsCount: turns.length, turnsJsonBytes });
    assert.deepEqual(prepWeb, fullWeb, `网页分享预计算校验必须与全量逐字节一致（title=${cfg.title}）`);
  }

  // 边界超限校验：飞书文档 > 200 KB、网页分享 > 50 条或 > 2 MB
  const overDoc = validateFeishuDocPrepared('超限', '副标题', MAX_FEISHU_DOC_BYTES, true);
  assert.equal(overDoc.ok, false);
  assert.match(overDoc.error ?? '', /200 KB/u);
  const overTurns = validateWebSharePrepared({ title: '多轮', turnsCount: MAX_SHARE_TURNS + 1, turnsJsonBytes: 100, theme: 'light' });
  assert.equal(overTurns.ok, false);
  assert.match(overTurns.error ?? '', /50 条/u);
  const overBytes = validateWebSharePrepared({ title: '超大', turnsCount: 2, turnsJsonBytes: MAX_SHARE_PAYLOAD_BYTES, theme: 'light' });
  assert.equal(overBytes.ok, false);
  assert.match(overBytes.error ?? '', /2 MB/u);

  // 3. 性能回归：在 40 轮大对话下连续修改 200 次标题仅做 O(1) 标题开销（< 50ms）
  const t0 = performance.now();
  for (let i = 0; i < 200; i += 1) {
    const t = `修改标题第 ${i} 次`;
    validateFeishuDocPrepared(t, '副标题', bodyBytes, Boolean(bodyMd));
    validateWebSharePrepared({ title: t, subtitle: '副标题', turnsCount: turns.length, turnsJsonBytes, theme: 'light', expiresAt: 1_765_000_000 });
  }
  const elapsed = performance.now() - t0;
  assert.ok(elapsed < 50, `200 次标题增量校验耗时 ${elapsed.toFixed(1)}ms，应远低于 50ms`);

  // 4. ShareModal 接线守卫：飞书文档正文按脱敏后的记录缓存，预览字节校验吃防抖后的标题（docTitle）而非逐字重算整份 markdown
  const share = readCv('ShareModal.tsx');
  assert.match(share, /turnsToBodyMarkdown\(redactedTurnsRes\.doc\.turns\)/u);
  assert.match(share, /const docTitle: string = readableRedaction\(titleRedactRes\.doc\.title\)/u);
  assert.match(share, /validateFeishuDocPrepared\(docTitle,/u);
  assert.match(share, /validateWebSharePrepared\(\{\s*title:\s*debouncedTitle,/u);
  assert.doesNotMatch(share, /useMemo\(\(\) => roundsToMarkdown\(/u, '禁止把全量 roundsToMarkdown 绑在随 title 抖动的 useMemo 上');
});
