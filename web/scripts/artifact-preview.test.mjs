// 产物页内预览（16 份 LRU 缓存、路由编解码、4 类渲染解析器、拉取与刷新状态机、性能与错误边界回归、安全防线）单测。跑：npm run test:artifact-preview
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as DocRoute from '../client/src/cv/docRoute.ts';
import * as DocCache from '../client/src/cv/docCache.ts';
import * as Model from '../client/src/cv/artifactModel.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';

// 在导入 artifactStore 之前注册模块级 mock 钩子，隔离网络依赖且不在生产代码里塞测试钩子
const mockControl = {
  sendOp: async () => ({ phase: 'done', message: '', data: undefined }),
  downloadUploadFile: async () => new Blob(['mock'], { type: 'image/svg+xml' }),
};
globalThis.__coveyArtifactTestMock = mockControl;

registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL?.endsWith('/artifactStore.ts')) {
      if (specifier === './sendOp' || specifier === './sendOp.ts') {
        return { url: 'covey-mock:sendOp', shortCircuit: true };
      }
      if (specifier === '@client/src/api/workbench') {
        return { url: 'covey-mock:workbenchApi', shortCircuit: true };
      }
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url === 'covey-mock:sendOp') {
      return {
        format: 'module',
        shortCircuit: true,
        source: `export async function sendOp(...args) { return await globalThis.__coveyArtifactTestMock.sendOp(...args); }`,
      };
    }
    if (url === 'covey-mock:workbenchApi') {
      return {
        format: 'module',
        shortCircuit: true,
        source: `export async function downloadUploadFile(...args) { return await globalThis.__coveyArtifactTestMock.downloadUploadFile(...args); }`,
      };
    }
    return next(url, context);
  },
});

const Store = await import('../client/src/cv/artifactStore.ts');

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

const HEX_A = 'a1b2c3d4e5f60718293a4b5c';
const HEX_B = '11223344556677889900aabb';
const HEX_C = '223344556677889900aabbcc';

function makeTextResult(key, name, text, extra = {}) {
  return {
    kind: 'text',
    key,
    name,
    ext: Model.extOfName(name),
    size: extra.size ?? Buffer.byteLength(text, 'utf8'),
    text,
    encoding: 'utf-8',
    truncated: extra.truncated ?? false,
    slice: extra.slice ?? 'full',
    shown_bytes: extra.shown_bytes ?? Buffer.byteLength(text, 'utf8'),
  };
}

function makeFileResult(key, name, fileId, size = 1024) {
  return {
    kind: 'file',
    key,
    name,
    ext: Model.extOfName(name),
    size,
    file_id: fileId,
    mime: 'text/plain',
  };
}

test('路由与旧轮同名兜底：24 位 key 直编，缺 key 以 name: 区分且展示真实文件名', () => {
  assert.equal(DocRoute.artifactRefKey({ name: 'report.md', key: HEX_A }), HEX_A);
  assert.equal(DocRoute.artifactRefKey({ name: 'report.md' }), 'name:report.md');
  assert.deepEqual(DocRoute.parseArtifactRef(HEX_A), { by: 'key', key: HEX_A });
  assert.deepEqual(DocRoute.parseArtifactRef('name:report.md'), { by: 'name', name: 'report.md' });
  assert.deepEqual(DocRoute.parseArtifactRef('legacy.log'), { by: 'name', name: 'legacy.log' });

  const pathByName = DocRoute.artifactDocPath('topic-1', '42', DocRoute.artifactRefKey({ name: 'legacy.log' }));
  const parsed = DocRoute.parseDocRoute(pathByName);
  assert.deepEqual(parsed, {
    docKind: 'artifact',
    topicKey: 'topic-1',
    jobId: '42',
    artifactKey: 'name:legacy.log',
    key: 'artifact/topic-1/42/name:legacy.log',
  });
  const meta = DocRoute.resolveDocDisplayMeta(parsed.key, undefined);
  assert.equal(meta.title, 'legacy.log');
  assert.equal(meta.docKind, 'artifact');
});

test('能力判定：旧 Bridge 缺 artifact_fetch 自动回退原链；新 Bridge 无 link 有 key 或旧轮同名均可页内预览', () => {
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', undefined), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', ['say', 'steps_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', ['artifact_fetch']), true);
  assert.equal(Model.canPreviewArtifact({ name: 'legacy.md' }, '12', ['artifact_fetch']), true);
  assert.equal(Model.canPreviewArtifact({ name: 'bad/path.md' }, '12', ['artifact_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, 'not-a-job', ['artifact_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, null, ['artifact_fetch']), false);
});

test('16 份 LRU 缓存、首次作用域切换不丢失与无测试专用导出', () => {
  // 不应再暴露只给单测用的 clearArtifactDocCache 和长期下载缓存 setCachedArtifactDownload
  assert.equal('clearArtifactDocCache' in DocCache, false, '应删掉仅给单测用的 clearArtifactDocCache 导出');
  assert.equal('setCachedArtifactDownload' in DocCache, false, '下载不再进长期缓存，应删掉 setCachedArtifactDownload');

  // 模拟冷刷新：先处于 default 作用域登记产物名，随后 /api/me 首次定下真实作用域时不得清空已登记名字
  DocCache.setNoteDocCacheScope('default');
  DocCache.clearNoteDocCache();
  DocCache.registerArtifactMeta('t1', '7', HEX_A, { name: 'metrics_summary.json', size: 120 });
  const docKeyA = DocRoute.artifactDocKey('t1', '7', HEX_A);
  assert.equal(DocCache.getArtifactMeta(docKeyA)?.name, 'metrics_summary.json');

  DocCache.setNoteDocCacheScope('siteA:user1');
  assert.equal(
    DocCache.getArtifactMeta(docKeyA)?.name,
    'metrics_summary.json',
    '首次从 default 切到真实作用域不得清空已登记产物名',
  );

  for (let i = 0; i < 18; i += 1) {
    const k = i.toString(16).padStart(24, '0');
    DocCache.setCachedArtifactResult('t1', '7', k, makeTextResult(k, `file-${i}.md`, `# Heading ${i}`));
  }
  assert.equal(DocCache.getArtifactDocCacheSize(), DocCache.ARTIFACT_DOC_LRU_MAX);
  assert.equal(DocCache.getArtifactDocCacheSize(), 16);
  assert.equal(DocCache.getCachedArtifactDoc('t1', '7', '0'.padStart(24, '0')), undefined, '最早写入的条目应被淘汰');
  assert.ok(DocCache.getCachedArtifactDoc('t1', '7', (17).toString(16).padStart(24, '0')), '最新条目应保留');

  // 强制刷新写缓存时必须清掉旧分片
  DocCache.setCachedArtifactResult('t1', '9', HEX_B, makeTextResult(HEX_B, 'eval.log', 'tail v1', { truncated: true, slice: 'tail', size: 8_000_000 }));
  DocCache.setCachedArtifactResult('t1', '9', HEX_B, makeTextResult(HEX_B, 'eval.log', 'head v1', { truncated: true, slice: 'head', size: 8_000_000 }));
  assert.ok(DocCache.getCachedArtifactDoc('t1', '9', HEX_B)?.slices?.head);
  assert.ok(DocCache.getCachedArtifactDoc('t1', '9', HEX_B)?.slices?.tail);

  DocCache.setCachedArtifactResult(
    't1',
    '9',
    HEX_B,
    makeTextResult(HEX_B, 'eval.log', 'tail v2', { truncated: true, slice: 'tail', size: 9_000_000 }),
    { resetSlices: true },
  );
  const afterReset = DocCache.getCachedArtifactDoc('t1', '9', HEX_B);
  assert.equal(afterReset?.slices?.head, undefined, '强制刷新必须清掉旧 head 切片');
  assert.equal(afterReset?.slices?.tail?.text, 'tail v2');

  // 真实账号间切换时仍必须清空产物缓存与元数据，防止串台
  DocCache.setNoteDocCacheScope('siteA:user2');
  assert.equal(DocCache.getArtifactDocCacheSize(), 0);
  assert.equal(DocCache.getArtifactMeta(docKeyA), undefined);
  DocCache.setNoteDocCacheScope('default');
  DocCache.clearNoteDocCache();
});

test('大文件降载：大 Markdown 默认源码阈值、线性标题目录解析防回溯爆炸与条数上限、临时产物签替换释放保活', () => {
  // > 128 KiB 的 Markdown 默认按源码展示
  assert.equal(Model.ARTIFACT_MD_AUTO_RAW_BYTES, 128 * 1024);
  assert.equal(Model.shouldDefaultMarkdownToRaw('a'.repeat(128 * 1024)), false);
  assert.equal(Model.shouldDefaultMarkdownToRaw('a'.repeat(128 * 1024 + 1)), true);
  assert.equal(Model.shouldDefaultMarkdownToRaw('中'.repeat(44_000)), true, '中文按 UTF-8 字节计超 128 KiB 应默认源码');

  // 线性标题解析：对抗输入 # a + 4000 空格 + b 必须在 50ms 内线性完成且结果正确
  const adversarial = `# a${' '.repeat(4000)}b\n## C# and F#\n### 尾井号 ###\n\`\`\`md\n# 代码块里的假标题\n\`\`\`\n`;
  const t0 = performance.now();
  const toc = Model.extractArtifactMarkdownHeadings(adversarial);
  const elapsed = performance.now() - t0;
  assert.ok(elapsed < 50, `标题解析必须线性完成，实际耗时 ${elapsed.toFixed(1)}ms`);
  assert.equal(toc.truncated, false);
  assert.equal(toc.total, 3);
  assert.equal(toc.headings[1].text, 'C# and F#', '不能误删标题内的 #');
  assert.equal(toc.headings[2].text, '尾井号', '应正确去掉收尾 ###');

  // 目录条数上限保护
  const manyHeadings = Array.from({ length: 800 }, (_, i) => `## 节 ${i + 1}`).join('\n');
  const capped = Model.extractArtifactMarkdownHeadings(manyHeadings);
  assert.equal(capped.truncated, true);
  assert.equal(capped.total, 800);
  assert.equal(capped.headings.length, Model.ARTIFACT_TOC_MAX_HEADINGS);

  // 替换临时预览签：产物签原地替换时发出淘汰批次释放保活窗格，话题签原地替换保持不淘汰
  const seq0 = SL.getClosedWorkTabs().seq;
  const k1 = DocRoute.artifactDocKey('t1', '10', HEX_A);
  const k2 = DocRoute.artifactDocKey('t1', '10', HEX_B);
  SL.markPendingPreview({ type: 'doc', key: k1, title: 'big0.md' });
  SL.syncRouteToPanes(DocRoute.artifactDocPath('t1', '10', HEX_A));
  SL.markPendingPreview({ type: 'doc', key: k2, title: 'big1.md' });
  SL.syncRouteToPanes(DocRoute.artifactDocPath('t1', '10', HEX_B));
  const evicted = SL.getClosedWorkTabs();
  assert.equal(evicted.seq, seq0 + 1, '替换产物临时预览签必须同步释放被替换路由的保活窗格');
  assert.deepEqual(evicted.ids, [`doc:${k1}`]);

  // 清理测试签
  SL.closePaneTab(WT.tabId({ type: 'doc', key: k2 }));
});

test('fetchArtifact 拉取与刷新行为（缓存命中、刷新清切片、下载直发不缓存、并发序号防覆盖、4xx/离线/gone/硬 15s 超时与 Blob octet-stream）', async () => {
  DocCache.setNoteDocCacheScope('siteT:u1');
  DocCache.clearNoteDocCache();
  const fakeQc = {};

  // 1. 首次 preview 拉取 + 二次命中缓存不重发
  let calls = [];
  mockControl.sendOp = async (req) => {
    calls.push(req);
    return {
      phase: 'done',
      message: '',
      data: makeTextResult(HEX_A, 'train.log', 'tail-v1', { truncated: true, slice: 'tail', size: 2_000_000 }),
    };
  };
  const r1 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'preview', qc: fakeQc });
  assert.equal(r1.ok, true);
  assert.equal(r1.fromCache, undefined);
  assert.equal(calls.length, 1);

  const r2 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'preview', qc: fakeQc });
  assert.equal(r2.ok, true);
  assert.equal(r2.fromCache, true);
  assert.equal(calls.length, 1, '二次 preview 应命中缓存零网络请求');

  // 2. 拉 head 切片后，点击下载完整文件每次都直发 mode: 'download'（绝不长期缓存）
  let dlCount = 0;
  mockControl.sendOp = async (req) => {
    calls.push(req);
    if (req.payload.mode === 'head') {
      return { phase: 'done', message: '', data: makeTextResult(HEX_A, 'train.log', 'head-v1', { truncated: true, slice: 'head', size: 2_000_000 }) };
    }
    if (req.payload.mode === 'download') {
      dlCount += 1;
      return { phase: 'done', message: '', data: makeFileResult(HEX_A, 'train.log', `file-v${dlCount}`, 2_000_000) };
    }
    return { phase: 'done', message: '', data: makeTextResult(HEX_A, 'train.log', 'tail-v2', { truncated: true, slice: 'tail', size: 2_500_000 }) };
  };

  const h1 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'head', qc: fakeQc });
  assert.equal(h1.ok, true);
  assert.equal(h1.result?.kind === 'text' ? h1.result.text : '', 'head-v1');

  const d1 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'download', qc: fakeQc });
  const d2 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'download', qc: fakeQc });
  assert.equal(dlCount, 2, '每次下载完整文件都必须直发 mode=download，不得命中旧缓存');
  assert.equal(d1.result?.kind === 'file' ? d1.result.file_id : '', 'file-v1');
  assert.equal(d2.result?.kind === 'file' ? d2.result.file_id : '', 'file-v2');

  // 3. 强制刷新后清掉旧 head 切片：再切 head 必须重新发起请求，不能返回刷新前的 head-v1
  const beforeForceCalls = calls.length;
  const refRes = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'preview', force: true, qc: fakeQc });
  assert.equal(refRes.ok, true);
  assert.equal(refRes.result?.kind === 'text' ? refRes.result.text : '', 'tail-v2');
  assert.equal(calls.length, beforeForceCalls + 1);

  mockControl.sendOp = async (req) => {
    calls.push(req);
    return { phase: 'done', message: '', data: makeTextResult(HEX_A, 'train.log', 'head-v2', { truncated: true, slice: 'head', size: 2_500_000 }) };
  };
  const h2 = await Store.fetchArtifact({ topicKey: 't1', jobId: '5', artifactKey: HEX_A, mode: 'head', qc: fakeQc });
  assert.equal(h2.ok, true);
  assert.equal(h2.fromCache, undefined, '刷新清掉旧切片后再切 head 必须重拉');
  assert.equal(h2.result?.kind === 'text' ? h2.result.text : '', 'head-v2');

  // 4. 并发竞态请求序号：先发慢 head，后发快 force preview；慢 head 晚到不得覆盖新 preview
  let resolveSlow;
  let seqStep = 0;
  mockControl.sendOp = async (req) => {
    seqStep += 1;
    if (seqStep === 1) {
      return await new Promise((resolve) => {
        resolveSlow = () => resolve({ phase: 'done', message: '', data: makeTextResult(HEX_B, 'race.log', 'stale-slice', { truncated: true, slice: 'head' }) });
      });
    }
    return { phase: 'done', message: '', data: makeTextResult(HEX_B, 'race.log', 'fresh-preview', { truncated: true, slice: 'tail' }) };
  };
  const pSlow = Store.fetchArtifact({ topicKey: 't1', jobId: '6', artifactKey: HEX_B, mode: 'head', qc: fakeQc });
  const pFast = Store.fetchArtifact({ topicKey: 't1', jobId: '6', artifactKey: HEX_B, mode: 'preview', force: true, qc: fakeQc });
  const fastOut = await pFast;
  assert.equal(fastOut.ok, true);
  resolveSlow();
  await pSlow;
  const cachedRace = DocCache.getCachedArtifactDoc('t1', '6', HEX_B);
  assert.equal(cachedRace?.result?.kind === 'text' ? cachedRace.result.text : '', 'fresh-preview', '晚到的旧响应不得盖掉新结果');
  assert.equal(cachedRace?.slices?.head, undefined, '晚到的旧切片不得写进新缓存');

  // 5. 4xx 拒收映射为 failed 而非 offline；无状态码网络错误映射为 offline
  mockControl.sendOp = async () => ({ phase: 'unsent', message: '参数不合法', status: 400 });
  const badReq = await Store.fetchArtifact({ topicKey: 't1', jobId: '7', artifactKey: HEX_C, mode: 'preview', qc: fakeQc });
  assert.equal(badReq.ok, false);
  assert.equal(badReq.errorKind, 'failed', '服务端 4xx 拒收应映射为 failed 而非 offline');
  assert.match(badReq.message || '', /参数不合法/u);

  mockControl.sendOp = async () => ({ phase: 'unsent', message: 'Network Error' });
  const netErr = await Store.fetchArtifact({ topicKey: 't1', jobId: '7', artifactKey: HEX_C, mode: 'preview', force: true, qc: fakeQc });
  assert.equal(netErr.ok, false);
  assert.equal(netErr.errorKind, 'offline');

  // 6. 轮询透传 gone，组件离开时中止且不标假 timeout 错误
  let passedGone = null;
  mockControl.sendOp = async (_req, _qc, _onSent, gone) => {
    passedGone = gone;
    return { phase: 'timeout', message: '' };
  };
  const leftOut = await Store.fetchArtifact({
    topicKey: 't1',
    jobId: '8',
    artifactKey: HEX_C,
    mode: 'preview',
    qc: fakeQc,
    gone: () => true,
  });
  assert.equal(typeof passedGone, 'function', 'fetchArtifact 必须向 sendOp 传 gone 回调');
  assert.equal(passedGone(), true);
  assert.equal(leftOut.ok, false);
  assert.equal(leftOut.errorKind, undefined, '因离开页面中止轮询不得标成假 timeout 错误');

  // 6B. 硬 15 秒超时：即使 sendOp 内部长轮询挂死不返回，到 ARTIFACT_FETCH_WAIT_MS 立刻判 timeout 并把 gone 置 true 停轮询
  const prevSetTimeout = globalThis.setTimeout;
  const prevClearTimeout = globalThis.clearTimeout;
  let capturedDelay = 0;
  let hangGone = null;
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms === Model.ARTIFACT_FETCH_WAIT_MS) {
      capturedDelay = ms;
      return prevSetTimeout(fn, 15, ...args);
    }
    return prevSetTimeout(fn, ms, ...args);
  };
  globalThis.clearTimeout = (id) => prevClearTimeout(id);
  try {
    mockControl.sendOp = async (_req, _qc, _onSent, gone) => {
      hangGone = gone;
      return await new Promise(() => {});
    };
    const toOut = await Store.fetchArtifact({
      topicKey: 't1',
      jobId: '9',
      artifactKey: HEX_C,
      mode: 'preview',
      qc: fakeQc,
    });
    assert.equal(capturedDelay, Model.ARTIFACT_FETCH_WAIT_MS, '硬超时必须按 ARTIFACT_FETCH_WAIT_MS 定时');
    assert.equal(toOut.ok, false);
    assert.equal(toOut.errorKind, 'timeout');
    assert.equal(typeof hangGone, 'function');
    assert.equal(hangGone(), true, '硬超时触发后必须将传给 sendOp 的 gone 置 true 以停止后台轮询');
  } finally {
    globalThis.setTimeout = prevSetTimeout;
    globalThis.clearTimeout = prevClearTimeout;
  }

  // 6C. openArtifactPreview 打开产物前先转正来源话题临时签，避免键盘回车打开产物覆盖来源话题签
  SL.markPendingPreview({ type: 'topic', key: 'topic-src-1' });
  SL.syncRouteToPanes('/topics/topic-src-1');
  assert.equal(SL.isWorkTabPreview({ type: 'topic', key: 'topic-src-1' }), true);
  let navTo = '';
  Store.openArtifactPreview({
    topicKey: 'topic-src-1',
    jobId: '99',
    item: { name: 'summary.md', key: HEX_A, size: 512 },
    desktop: true,
    viewportWidth: 1440,
    navigate: (to) => { navTo = String(to); },
  });
  assert.equal(SL.isWorkTabPreview({ type: 'topic', key: 'topic-src-1' }), false, '打开产物前须将来源话题临时签转正');
  SL.syncRouteToPanes(navTo);
  SL.closePaneTab(WT.tabId({ type: 'doc', key: DocRoute.artifactDocKey('topic-src-1', '99', HEX_A) }));
  SL.closePaneTab(WT.tabId({ type: 'topic', key: 'topic-src-1' }));

  // 6D. 冷刷新在途请求跨越 default -> 真实作用域必须正常落库，但跨真实账号切换必须丢弃防串台
  DocCache.setNoteDocCacheScope('default');
  DocCache.clearNoteDocCache();
  let releaseBoot;
  mockControl.sendOp = async () => await new Promise((resolve) => {
    releaseBoot = () => resolve({ phase: 'done', message: '', data: makeTextResult(HEX_A, 'boot.md', '# boot ok') });
  });
  const bootP = Store.fetchArtifact({ topicKey: 't-boot', jobId: '1', artifactKey: HEX_A, mode: 'preview', qc: fakeQc });
  DocCache.setNoteDocCacheScope('siteBoot:u1');
  releaseBoot();
  const bootOut = await bootP;
  assert.equal(bootOut.ok, true, '冷刷新首次 default -> 真实作用域期间在途请求必须正常完成');
  assert.equal(DocCache.getCachedArtifactDoc('t-boot', '1', HEX_A)?.name, 'boot.md');

  let releaseCross;
  mockControl.sendOp = async () => await new Promise((resolve) => {
    releaseCross = () => resolve({ phase: 'done', message: '', data: makeTextResult(HEX_B, 'secret.md', '# secret') });
  });
  const crossP = Store.fetchArtifact({ topicKey: 't-boot', jobId: '2', artifactKey: HEX_B, mode: 'preview', qc: fakeQc });
  DocCache.setNoteDocCacheScope('siteBoot:u2');
  releaseCross();
  const crossOut = await crossP;
  assert.equal(crossOut.ok, false, '真实账号间切换时旧账号在途响应必须被丢弃');
  assert.equal(DocCache.getCachedArtifactDoc('t-boot', '2', HEX_B), undefined, '旧账号在途结果不得串写入新账号缓存');

  // 7. 下载 Blob 强制使用 application/octet-stream，防 SVG/HTML MIME 同源执行
  const createdBlobs = [];
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  URL.createObjectURL = (b) => {
    createdBlobs.push(b);
    return 'blob:safe-test';
  };
  URL.revokeObjectURL = () => {};
  globalThis.document = {
    createElement: () => ({ href: '', download: '', click() {}, remove() {} }),
    body: { appendChild() {} },
  };
  globalThis.window = { setTimeout: () => 1 };
  try {
    mockControl.downloadUploadFile = async () => new Blob(['<svg onload=alert(1)/>'], { type: 'image/svg+xml' });
    const saved = await Store.saveUploadedArtifact({ file_id: 'f1', name: 'trap.svg' });
    assert.equal(saved.ok, true);
    assert.equal(createdBlobs.length, 1);
    assert.equal(createdBlobs[0].type, 'application/octet-stream', '下载 Blob 必须强制包装为 application/octet-stream');
  } finally {
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
    if (prevDoc === undefined) delete globalThis.document;
    else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
  }

  DocCache.setNoteDocCacheScope('default');
  DocCache.clearNoteDocCache();
});

test('产物签标题持久化：key 形式产物签刷新恢复不退回短哈希', () => {
  const k1 = DocRoute.artifactDocKey('t1', '12', HEX_A);
  const k2 = DocRoute.artifactDocKey('t1', '12', HEX_B);
  const k3 = DocRoute.artifactDocKey('t1', '12', HEX_C);

  let tabs = [];
  tabs = WT.openPermanentTab(tabs, { type: 'doc', key: k1, title: 'metrics_summary.json' });
  tabs = WT.openPermanentTab(tabs, { type: 'doc', key: k2, title: 'strategy_251_commit.patch' });
  tabs = WT.openPreviewTab(tabs, { type: 'doc', key: k3, title: 'architecture.svg' });
  tabs = WT.promotePreviewTab(tabs, { type: 'doc', key: k3 });

  // 模拟 localStorage 持久化再冷恢复（内存 docCache 为空）
  const restored = WT.parseStoredTabs(JSON.stringify(tabs));
  assert.equal(restored.length, 3);
  assert.equal(restored[0].title, 'metrics_summary.json');
  assert.equal(restored[1].title, 'strategy_251_commit.patch');
  assert.equal(restored[2].title, 'architecture.svg');

  // 结合 resolveDocDisplayMeta 展示真实文件名而非 "产物 a1b2c3d4"
  const dm0 = DocRoute.resolveDocDisplayMeta(restored[0].key, undefined, { docTitleOverride: restored[0].title });
  assert.equal(dm0.title, 'metrics_summary.json');
  assert.doesNotMatch(dm0.title, /^产物 [0-9a-f]{8}$/u);
});

test('渲染器分类与 SVG 源码安全不变量：.svg 强制走 svg-source，绝不当图片或内联 HTML', () => {
  assert.equal(Model.classifyArtifactRenderer('report.md'), 'markdown');
  assert.equal(Model.classifyArtifactRenderer('fix.patch'), 'diff');
  assert.equal(Model.classifyArtifactRenderer('change.diff'), 'diff');
  assert.equal(Model.classifyArtifactRenderer('eval_run.log'), 'log');
  assert.equal(Model.classifyArtifactRenderer('metrics.json'), 'json');
  assert.equal(Model.classifyArtifactRenderer('worker.py'), 'code');
  assert.equal(Model.classifyArtifactRenderer('diagram.svg'), 'svg-source');
  assert.equal(Model.classifyArtifactRenderer('logo.SVG', '.SVG'), 'svg-source');
  assert.equal(Model.highlightLangForExt('.svg'), 'xml');
  assert.equal(Model.highlightLangForExt('.ts'), 'typescript');
  assert.equal(Model.artifactIconKind('diagram.svg'), 'code');
});

test('Unified Diff 解析：多文件树、增删行统计、重命名、二进制与双列行号准确', () => {
  const patch = [
    'From deadbeef Mon Sep 17 00:00:00 2001',
    'Subject: [PATCH] add helper',
    '',
    'diff --git a/src/foo.ts b/src/foo.ts',
    'index 1111111..2222222 100644',
    '--- a/src/foo.ts',
    '+++ b/src/foo.ts',
    '@@ -10,3 +10,4 @@ export function foo() {',
    ' const a = 1;',
    '-const b = 2;',
    '+const b = 3;',
    '+const c = 4;',
    ' return a + b;',
    'diff --git a/src/new.py b/src/new.py',
    'new file mode 100644',
    '--- /dev/null',
    '+++ b/src/new.py',
    '@@ -0,0 +1,2 @@',
    '+print("hi")',
    '+print("ok")',
    'diff --git a/assets/icon.png b/assets/icon.png',
    'Binary files a/assets/icon.png and b/assets/icon.png differ',
  ].join('\n');

  const parsed = Model.parseUnifiedDiff(patch);
  assert.equal(parsed.files.length, 3);
  assert.equal(parsed.totalAdded, 4);
  assert.equal(parsed.totalDeleted, 1);
  assert.ok(parsed.preamble.length >= 2);

  const foo = parsed.files[0];
  assert.equal(foo.path, 'src/foo.ts');
  assert.equal(foo.status, 'modified');
  assert.equal(foo.added, 2);
  assert.equal(foo.deleted, 1);
  const delLine = foo.lines.find((l) => l.kind === 'del');
  const addLines = foo.lines.filter((l) => l.kind === 'add');
  assert.equal(delLine?.oldNum, 11);
  assert.equal(delLine?.newNum, null);
  assert.deepEqual(addLines.map((l) => l.newNum), [11, 12]);

  assert.equal(parsed.files[1].status, 'added');
  assert.equal(parsed.files[2].status, 'binary');
});

test('Log 解析增强：去 ANSI、多生态报错前缀、按错误块计数与末尾片段丢开头残缺半行', () => {
  // 1. Traceback + 异常总结行按同一个错误块计 1（不再重复计 2）
  const log = [
    '2026-12-10 01:00:00 INFO starting eval',
    '2026-12-10 01:00:01 WARN slow disk',
    '2026-12-10 01:00:02 ERROR task failed',
    'Traceback (most recent call last):',
    '  File "run.py", line 42, in main',
    '    raise ValueError("boom")',
    'ValueError: boom',
    '2026-12-10 01:00:03 INFO cleanup done',
  ].join('\n');
  const parsed = Model.parseLogLines(log);
  assert.equal(parsed.lines.length, 8);
  assert.equal(parsed.errorCount, 1, '同一次报错连带 Traceback 和 ValueError 总结行只应计 1 处错误块');
  assert.equal(parsed.warnCount, 1);
  const errOnly = Model.filterErrorLogLines(parsed.lines);
  assert.deepEqual(errOnly.map((l) => l.num), [3, 4, 5, 6, 7]);

  // 2. ANSI 着色、glog、pytest、Rust panicked、Go panic + goroutine 栈全识别
  const multi = [
    '\u001b[31m2026-12-10 01:01:00 | ERROR | loguru failed\u001b[0m',
    '2026-12-10 01:01:01 INFO ok',
    'E1210 01:01:02.123456 42 main.cc:19] glog failure',
    '2026-12-10 01:01:03 INFO ok',
    'FAILED tests/test_core.py::test_x - AssertionError',
    'E       assert 1 == 2',
    '2026-12-10 01:01:04 INFO ok',
    "thread 'main' panicked at src/main.rs:12:5:",
    '  index out of bounds',
    '2026-12-10 01:01:05 INFO ok',
    'panic: runtime error: invalid memory address',
    'goroutine 1 [running]:',
    'main.boom()',
    '  /app/main.go:20 +0x1a',
  ].join('\n');
  const mp = Model.parseLogLines(multi);
  assert.equal(mp.lines[0].text, '2026-12-10 01:01:00 | ERROR | loguru failed', '展示文本应剥离 ANSI 转义序列');
  assert.equal(mp.errorCount, 5, '5 种生态错误块应准确计 5 处');
  const merr = Model.filterErrorLogLines(mp.lines);
  assert.ok(merr.some((r) => r.text.includes('glog failure')));
  assert.ok(merr.some((r) => r.text.includes('assert 1 == 2')));
  assert.ok(merr.some((r) => r.text.includes('panicked at')));
  assert.ok(merr.some((r) => r.text.includes('goroutine 1 [running]:')), 'Go panic 后的 goroutine 栈必须保留');

  // 3. 末尾截断片段丢弃开头残缺半行
  const tailCut = Model.parseLogLines('rtial broken line\n2026-12-10 01:02:00 INFO complete line\n', {
    truncated: true,
    slice: 'tail',
  });
  assert.equal(tailCut.droppedLeadingPartial, true);
  assert.equal(tailCut.lines.length, 1);
  assert.equal(tailCut.lines[0].text, '2026-12-10 01:02:00 INFO complete line');
});

test('JSON 解析边界（超深嵌套区分提示、全部展开 5000 行预算截停）、>512 KiB 截断区间、划词引用与降级原因文案', () => {
  const okJson = Model.tryParseJsonDocument('{"a":1,"b":[true,null]}', false, '.json');
  assert.equal(okJson.ok, true);
  assert.equal(Model.tryParseJsonDocument('{"a":1', true, '.json').ok, false);
  assert.equal(Model.tryParseJsonDocument('{"a":1}\n{"a":2}', false, '.jsonl').ok, false);

  // 超深嵌套合法 JSON 必须区分 too_deep，不能误报为“内容不是完整 JSON”
  const deepText = '['.repeat(5000) + '1' + ']'.repeat(5000);
  const deepRes = Model.tryParseJsonDocument(deepText, false, '.json');
  assert.equal(deepRes.ok, false);
  if (deepRes.ok === false) {
    assert.equal(deepRes.reason, 'too_deep', '超深嵌套 JSON 应返回 reason=too_deep');
  }

  // 全部展开按 5000 行上限截停，不渲染几十万行
  const hugeGrid = Array.from({ length: 120 }, (_, i) =>
    Array.from({ length: 120 }, (_, j) => i * 120 + j),
  );
  const plan = Model.planJsonExpandAll(hugeGrid);
  assert.equal(plan.truncated, true);
  assert.ok(plan.shownRows <= Model.JSON_EXPAND_ALL_MAX_ROWS + 250);
  assert.ok(plan.expandedPaths.has('root'));

  const tailInfo = Model.formatArtifactSliceInfo({
    size: 8 * 1024 * 1024,
    shown_bytes: 512 * 1024,
    slice: 'tail',
    truncated: true,
  });
  assert.match(tailInfo.headline, /8\.0 MB/u);
  assert.match(tailInfo.headline, /末尾 512 KB/u);

  const headInfo = Model.formatArtifactSliceInfo({
    size: 2 * 1024 * 1024,
    shown_bytes: 512 * 1024,
    slice: 'head',
    truncated: true,
  });
  assert.match(headInfo.headline, /开头 512 KB/u);
  assert.match(headInfo.headline, /0 B – 512 KB/u);

  const quote = Model.buildArtifactQuoteSnippet({
    name: 'report.md',
    text: '第一行\n第二行',
    link: 'https://feishu.cn/file/abc',
  });
  assert.match(quote, /\[`report\.md`\]\(https:\/\/feishu\.cn\/file\/abc\)/u);
  assert.match(quote, /> 第一行\n> 第二行/u);

  const tooLarge = Model.describeArtifactFallback('too_large', '超过 20 MB');
  assert.equal(tooLarge.canRetry, false);
  assert.equal(tooLarge.detail, '超过 20 MB');
  assert.equal(Model.describeArtifactFallback('timeout').canRetry, true);
  assert.equal(Model.describeArtifactFallback('offline').canRetry, true);
  assert.equal(Model.describeArtifactFallback('denied').canRetry, false);
});

test('局部错误边界与关键接线护栏：畸形 covey-topic 链接不崩、ErrorBoundary 降级、旧版本交付物走原链、Alt+点击对齐、虚拟滚动与 CSS 安全', () => {
  // Md.tsx 对 covey-topic: 解码保护
  assert.equal(Model.decodeCoveyTopicHref('covey-topic:%E0'), null, '畸形 %E0 不得抛 URIError');
  assert.equal(Model.decodeCoveyTopicHref('covey-topic:topic%2F1'), 'topic/1');
  const mdSrc = readCv('Md.tsx');
  assert.match(mdSrc, /decodeCoveyTopicHref|try\s*\{[\s\S]{0,160}decodeURIComponent/u, 'Md.tsx 必须对 covey-topic: 解码加保护');
  assert.match(mdSrc, /cacheable\s*=\s*true/u, 'Md.tsx 须支持 cacheable 参数控制不入全局 LRU');

  // ArtifactDocView 错误边界、settings.isError 与刷新按钮接线核对
  const docView = readCv('ArtifactDocView.tsx');
  assert.match(docView, /<ErrorBoundary\b/u, 'ArtifactDocView 必须在 .ad-stage 外包局部 ErrorBoundary');
  assert.match(docView, /resetKeys=\{\[docKey,\s*result\]\}/u, 'ErrorBoundary 须配 resetKeys={[docKey, result]}');
  assert.match(docView, /按纯文本查看/u, 'ErrorBoundary 降级卡须提供按纯文本查看入口');
  assert.match(docView, /settingsQuery\.isError/u, 'ArtifactDocView 须区分 settings.isError 与旧 Bridge 不支持');
  assert.match(docView, /disabled=\{runtime\.loading \|\| runtime\.sliceLoading\}/u, '刷新按钮须同时在 sliceLoading 时禁用');
  assert.doesNotMatch(docView, /e\.metaKey/u, 'ArtifactDocView 快切条去 metaKey 统一用 Alt+点击');

  // 虚拟滚动、只看 ERROR 换 key、>128KB Markdown 默认源码且 cacheable={false}、React.memo
  const renderers = readCv('ArtifactRenderers.tsx');
  assert.match(renderers, /@tanstack\/react-virtual/u, 'ArtifactRenderers 须使用 @tanstack/react-virtual 虚拟滚动');
  assert.match(renderers, /cacheable=\{false\}/u, '产物 Markdown 须传 cacheable={false} 不占全局 Md 缓存');
  assert.match(renderers, /按 Markdown 渲染/u, '超大 Markdown 须提供按 Markdown 渲染按钮');
  assert.match(renderers, /key=\{errorOnly \? ['"]err['"] : ['"]all['"]\}/u, '只看 ERROR 切列表须换独立 key 防全量比对');
  assert.doesNotMatch(renderers, /dangerouslySetInnerHTML/u, '产物渲染器严禁使用 dangerouslySetInnerHTML');
  assert.match(renderers, /looksSvg/u, 'ArtifactImageView 须对 .svg 做纵深防线拦截');

  // TopicOverview 旧版本 v1/v2 走飞书原链，只对最新版页内预览，统一用 Alt+点击
  const overview = readCv('TopicOverview.tsx');
  assert.match(overview, /canPreviewArtifact\(/u, 'TopicOverview FilesPanel 须接入页内预览');
  assert.doesNotMatch(overview, /e\.metaKey\s*\|\|\s*e\.altKey|e\.altKey\s*\|\|\s*e\.metaKey/u, 'TopicOverview 不得用 metaKey 触发分屏，须统一用 Alt+点击');
  const olderIdx = overview.indexOf('f.versions.slice(1, 4)');
  assert.ok(olderIdx > 0);
  const olderSlice = overview.slice(olderIdx, olderIdx + 700);
  assert.doesNotMatch(olderSlice, /openVersion|artifactDocPath|canPreviewArtifact/u, '交付物旧版本 v1/v2 不得走页内预览，应恢复飞书原链');

  // Alt+点击对齐：AnswerFoot 去 metaKey 统一用 Alt+点击
  const foot = readCv('AnswerFoot.tsx');
  assert.match(foot, /canPreviewArtifact\(/u, 'AnswerFoot 须按 canDo(artifact_fetch) 能力分流');
  assert.match(foot, /openArtifactPreview\(/u, 'AnswerFoot 单击须开顶部临时预览签');
  assert.match(foot, /openArtifactInSplit\(/u, 'AnswerFoot 须支持右侧分屏打开');
  assert.doesNotMatch(foot, /e\.metaKey \|\| e\.altKey/u, 'AnswerFoot 须去掉 metaKey 拦截，统一 Alt+点击');
  assert.match(foot, /e\.altKey/u, 'AnswerFoot 须支持 Alt + 点击右侧分屏');
  assert.match(foot, /data-testid="artifact-split-btn"/u);
  assert.match(foot, /data-testid="artifact-feishu-link"/u);

  const conv = readCv('Conversation.tsx');
  assert.match(conv, /o\.kind !== 'artifact_fetch'/u, 'Conversation recentOps 必须过滤 artifact_fetch 防冒回执气泡');

  const docPage = readCv('DocTabPage.tsx');
  assert.match(docPage, /<ArtifactDocView\b/u, 'DocTabPage 须用 ArtifactDocView 替换占位页');
  assert.doesNotMatch(docPage, /doc-artifact-placeholder/u, 'DocTabPage 不得残留占位标记');

  const css = readCv('artifacts.css');
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'artifacts.css 严禁写裸十六进制色值');
  assert.match(css, /@layer ui\s*\{/u, 'artifacts.css 样式须归入 @layer');
  assert.match(css, /content-visibility:\s*auto/u, '换行态分块须配置 content-visibility: auto');
});
