// W50 UI Wave 2 · UI-B2′：输入栏手感（LiteComposer 升格、发送后高度复原、粘贴 HTML 链接转 Markdown）、
// 排队消息撤回（双击 Esc / 空框 ↑）与手机全屏编辑、原生 Canvas 懒加载图片标注单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/ui-b2-composer.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as CT from '../client/src/cv/composerText.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(WEB_ROOT, rel), 'utf8');

test('UI-B2′：粘贴 HTML 链接转 Markdown（含飞书片段、协议白名单、代码块保护、裸 URL 去冗余与防重复套娃）', () => {
  assert.equal(typeof CT.htmlLinksToMarkdown, 'function', 'composerText.ts 需导出 htmlLinksToMarkdown');
  assert.equal(typeof CT.applyTextPaste, 'function', 'composerText.ts 需导出 applyTextPaste');

  // 1. 常规网页/飞书带标题链接 -> [标题](url)
  const html = '<!--StartFragment--><p>请看 <a href="https://example.com/doc_(v2)">飞书 [方案] 文档</a> 和 <a href="mailto:hi@example.com">联系我</a></p><!--EndFragment-->';
  assert.equal(
    CT.htmlLinksToMarkdown(html, '请看 飞书 [方案] 文档 和 联系我'),
    '请看 [飞书 \\[方案\\] 文档](https://example.com/doc_%28v2%29) 和 [联系我](mailto:hi@example.com)',
  );

  // 2. 危险协议（javascript:/data:）严禁转为 Markdown 链接
  assert.equal(
    CT.htmlLinksToMarkdown('<a href="javascript:alert(1)">点我</a>', '点我'),
    null,
  );
  assert.equal(
    CT.htmlLinksToMarkdown('<a href="data:text/html,hi">数据</a>', '数据'),
    null,
  );

  // 3. 裸 URL 不冗余包裹为 [url](url)
  assert.equal(
    CT.htmlLinksToMarkdown('<a href="https://covey.dev/docs">https://covey.dev/docs</a>', 'https://covey.dev/docs'),
    null,
  );

  // 4. <pre> 代码块里的 <a> 不转换
  assert.equal(
    CT.htmlLinksToMarkdown('<pre><a href="https://example.com">code</a></pre>', 'code'),
    null,
  );

  // 5. 纯文本里已经是 Markdown 链接时不重复套娃
  assert.equal(
    CT.htmlLinksToMarkdown('<a href="https://example.com/a">标题</a>', '[标题](https://example.com/a)'),
    null,
  );

  // 6. applyTextPaste 正确替换选区并推进光标
  const pasted = CT.applyTextPaste('看这里：旧词 后面', 4, 6, '[文档](https://a.b)');
  assert.deepEqual(pasted, {
    value: '看这里：[文档](https://a.b) 后面',
    start: 4 + '[文档](https://a.b)'.length,
    end: 4 + '[文档](https://a.b)'.length,
  });
});

test('UI-B2′：LiteComposer 首屏秒弹与同帧升格判定（保护源码/草稿/附件，触发 focus、/、@、富粘贴即升格）', () => {
  assert.equal(typeof CT.shouldStartLite, 'function', 'composerText.ts 需导出 shouldStartLite');
  assert.equal(typeof CT.shouldUpgradeLiteOnInput, 'function', 'composerText.ts 需导出 shouldUpgradeLiteOnInput');

  // 首屏无草稿、无附件、非源码 -> 启动轻量原生 textarea
  assert.equal(CT.shouldStartLite({ desktop: false, source: false, hasDraft: false, hasAttachments: false }), true);
  assert.equal(CT.shouldStartLite({ desktop: true, source: false, hasDraft: false, hasAttachments: false }), true);
  // 源码模式 / 已有草稿 / 已有附件 -> 不走 Lite 占位
  assert.equal(CT.shouldStartLite({ desktop: false, source: true, hasDraft: false, hasAttachments: false }), false);
  assert.equal(CT.shouldStartLite({ desktop: false, source: false, hasDraft: true, hasAttachments: false }), false);
  assert.equal(CT.shouldStartLite({ desktop: false, source: false, hasDraft: false, hasAttachments: true }), false);

  // focus、键入 / 或 @、粘贴富文本均触发同帧升格
  assert.equal(CT.shouldUpgradeLiteOnInput({ reason: 'focus' }), true);
  assert.equal(CT.shouldUpgradeLiteOnInput({ reason: 'change', text: '/' }), true);
  assert.equal(CT.shouldUpgradeLiteOnInput({ reason: 'change', text: '@' }), true);
  assert.equal(CT.shouldUpgradeLiteOnInput({ reason: 'change', text: '普通文字' }), true);
  assert.equal(CT.shouldUpgradeLiteOnInput({ reason: 'paste_rich' }), true);
});

test('UI-B2′：排队消息撤回状态机（双击 Esc 只撤回未消费项，已消费只停不撤回；空框 ↑ 撤回最近一条；无损合入草稿）', () => {
  assert.equal(typeof CT.mergeQueuedInputs, 'function', 'composerText.ts 需导出 mergeQueuedInputs');
  assert.equal(typeof CT.decideDoubleEscAction, 'function', 'composerText.ts 需导出 decideDoubleEscAction');
  assert.equal(typeof CT.canUpArrowRecall, 'function', 'composerText.ts 需导出 canUpArrowRecall');
  assert.equal(typeof CT.mergeRecallIntoDraft, 'function', 'composerText.ts 需导出 mergeRecallIntoDraft');
  assert.equal(CT.ESC_DOUBLE_WINDOW_MS, 650);

  // 合并服务端与乐观队列、剔除隐藏项并应用本地编辑覆盖
  const merged = CT.mergeQueuedInputs(
    [{ id: 'q1', text: '第一条', created_at: 1, updated_at: 1 }, { id: 'q2', text: '第二条', created_at: 2, updated_at: 2 }],
    [{ id: 'q2', text: '重复乐观项', created_at: 2, updated_at: 2 }, { id: 'q3', text: '第三条', created_at: 3, updated_at: 3 }],
    new Set(['q1']),
    { q2: '第二条已改' },
  );
  assert.deepEqual(merged.map((x) => [x.id, x.text]), [['q2', '第二条已改'], ['q3', '第三条']]);

  // 有未消费排队项 -> 双击 Esc 撤回未消费排队项
  assert.equal(
    CT.decideDoubleEscAction({ running: true, stopping: false, unconsumedQueuedCount: 2, hasBlockedOverlay: false }),
    'recall_queued',
  );
  // 排队项已全部被消费（unconsumedQueuedCount=0）但任务在跑 -> 只停止，绝不撤回已消费消息
  assert.equal(
    CT.decideDoubleEscAction({ running: true, stopping: false, unconsumedQueuedCount: 0, hasBlockedOverlay: false }),
    'stop_only',
  );
  // 正在停止中且无未消费排队项 -> 不重复操作
  assert.equal(
    CT.decideDoubleEscAction({ running: true, stopping: true, unconsumedQueuedCount: 0, hasBlockedOverlay: false }),
    'none',
  );
  // 有浮层/弹层阻断 -> 不触发
  assert.equal(
    CT.decideDoubleEscAction({ running: true, stopping: false, unconsumedQueuedCount: 2, hasBlockedOverlay: true }),
    'none',
  );

  // 空框 ↑ 仅在空文本、无附件、无阻断浮层且有未消费排队项时触发
  assert.equal(CT.canUpArrowRecall({ text: '', hasAttachments: false, hasBlockedOverlay: false, unconsumedQueuedCount: 1 }), true);
  assert.equal(CT.canUpArrowRecall({ text: '   ', hasAttachments: false, hasBlockedOverlay: false, unconsumedQueuedCount: 1 }), true);
  assert.equal(CT.canUpArrowRecall({ text: '已有字', hasAttachments: false, hasBlockedOverlay: false, unconsumedQueuedCount: 1 }), false);
  assert.equal(CT.canUpArrowRecall({ text: '', hasAttachments: true, hasBlockedOverlay: false, unconsumedQueuedCount: 1 }), false);
  assert.equal(CT.canUpArrowRecall({ text: '', hasAttachments: false, hasBlockedOverlay: true, unconsumedQueuedCount: 1 }), false);
  assert.equal(CT.canUpArrowRecall({ text: '', hasAttachments: false, hasBlockedOverlay: false, unconsumedQueuedCount: 0 }), false);

  // 无损合入草稿：空草稿直接填入；已有草稿保留不覆盖
  assert.equal(CT.mergeRecallIntoDraft('', '撤回的话'), '撤回的话');
  assert.equal(CT.mergeRecallIntoDraft('正在打的字', '撤回的话'), '撤回的话\n\n正在打的字');
});

test('UI-B2′：原生 Canvas 标注几何纯函数（裁切夹紧、舞台自适应缩放、标注文件名）', () => {
  assert.equal(typeof CT.fitAnnotatorBox, 'function', 'composerText.ts 需导出 fitAnnotatorBox');
  assert.equal(typeof CT.clampCropRect, 'function', 'composerText.ts 需导出 clampCropRect');
  assert.equal(typeof CT.annotatedFileName, 'function', 'composerText.ts 需导出 annotatedFileName');

  // 舞台小于原图 -> 等比缩小；舞台大于原图 -> 不超过 1:1
  assert.deepEqual(CT.fitAnnotatorBox(1600, 900, 800, 600), { width: 800, height: 450, scale: 0.5 });
  assert.deepEqual(CT.fitAnnotatorBox(300, 200, 800, 600), { width: 300, height: 200, scale: 1 });

  // 裁切区域越界夹紧并保最小尺寸
  assert.deepEqual(CT.clampCropRect({ x: -20, y: 10, w: 500, h: 400 }, 400, 300), { x: 0, y: 10, w: 400, h: 290 });
  const tiny = CT.clampCropRect({ x: 395, y: 295, w: 2, h: 2 }, 400, 300);
  assert.ok(tiny.w >= 16 && tiny.h >= 16 && tiny.x + tiny.w <= 400 && tiny.y + tiny.h <= 300);

  // 标注文件名
  assert.equal(CT.annotatedFileName('shot.png', 'image/png'), 'shot-标注.png');
  assert.equal(CT.annotatedFileName('photo.webp', 'image/jpeg'), 'photo-标注.jpg');
  assert.equal(CT.annotatedFileName('shot-标注.png', 'image/png'), 'shot-标注.png');
});

test('UI-B2′：组件结构、独占文件、手机 46px 圆形发送键、懒加载 Canvas 标注与跨节点替换路由护栏', () => {
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/LiteComposer.tsx')), true, '缺少 LiteComposer.tsx');
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/ImageAnnotator.tsx')), true, '缺少 ImageAnnotator.tsx');
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/imageAnnotator.css')), true, '缺少 imageAnnotator.css');

  const liteSrc = readWeb('client/src/cv/LiteComposer.tsx');
  const composerSrc = readWeb('client/src/cv/Composer.tsx');
  const composerCss = readWeb('client/src/cv/composer.css');
  const queuedSrc = readWeb('client/src/cv/QueuedTray.tsx');
  const queuedCss = readWeb('client/src/cv/queued.css');
  const attsSrc = readWeb('client/src/cv/attachments.ts');
  const annotSrc = readWeb('client/src/cv/ImageAnnotator.tsx');
  const annotCss = readWeb('client/src/cv/imageAnnotator.css');
  const convSrc = readWeb('client/src/cv/Conversation.tsx');

  // LiteComposer 与 Composer 共用发送键组件，手机端保持 .mcomp 单行结构（绝不做两行满宽）
  assert.match(liteSrc, /export const ComposerSendButton\b/u);
  assert.match(liteSrc, /className=\{`mcomp/u);
  assert.match(composerSrc, /import \{[^}]*ComposerSendButton[^}]*LiteComposer[^}]*\} from '\.\/LiteComposer'/u);
  assert.match(composerSrc, /<ComposerSendButton\b/u);

  // field-sizing 发送后高度复原
  assert.match(composerCss, /field-sizing:\s*content/u);
  assert.match(composerSrc, /el\.style\.height = ''/u);

  // 粘贴 HTML 链接转 Markdown 接入
  assert.match(composerSrc, /htmlLinksToMarkdown\(/u);

  // 原生 Canvas 图片标注：React.lazy 懒加载、零第三方绘图依赖、z-index 用 --z-annotator
  assert.match(composerSrc, /lazy\(\(\)\s*=>\s*import\('\.\/ImageAnnotator'\)\)/u);
  assert.match(annotSrc, /getContext\('2d'\)/u);
  assert.match(annotSrc, /'rect'/u);
  assert.match(annotSrc, /'mosaic'/u);
  assert.match(annotSrc, /'crop'/u);
  assert.doesNotMatch(annotSrc, /from ['"](fabric|konva|tui-image-editor|cropperjs)['"]/u);
  assert.match(annotCss, /--z-annotator/u);

  // attachments.ts 暴露 replace 且保持 peerUrl 跨节点上传路由（T246）
  assert.match(attsSrc, /replace:\s*\(key:\s*string,\s*file:\s*File\)\s*=>\s*string/u);
  assert.match(attsSrc, /upload\(conv,\s*key,\s*file,\s*name,\s*peerUrl\)/u);

  // QueuedTray 手机全屏编辑 + 出队防丢草稿保护
  assert.match(queuedSrc, /createPortal\(/u);
  assert.match(queuedSrc, /data-testid="queued-fullscreen-editor"/u);
  assert.match(queuedCss, /\.cv \.qt-fs-wrap\b/u);

  // Conversation 接入双击 Esc 与空框 ↑ 撤回，且与 room.test.mjs（a15aa7f0）契约一致
  assert.match(convSrc, /decideDoubleEscAction\(/u);
  assert.match(convSrc, /canUpArrowRecall\(/u);
  assert.match(convSrc, /waiting && !butler && topic\?\.kind !== 'lead' \? '写你的回答或补充'/u);
});
