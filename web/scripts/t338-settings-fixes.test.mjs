// T338：设置页纯逻辑 Bug 修复回归检查（不改页面结构与排版，验证失效/回跳/误显修复）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('幕僚长偏好：同值保存后显示规范称呼，失败或未确认时保留草稿', async () => {
  const src = readWeb('client/src/cv/Settings.tsx').match(/^const StewardPreferences:[\s\S]*?^\};/mu)[0];
  const js = ts.transpileModule(src, {
    fileName: 'Settings.tsx',
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React, jsxFactory: 'element' },
  }).outputText;
  // 直接驱动表单的输入和点击；回读值始终相同，不触发组件重挂载。
  let state;
  const useState = (initial) => [state === undefined ? initial : state, (next) => { state = next; }];
  const fields = {};
  const element = (tag, props) => { if (tag === 'input' || tag === 'button') fields[tag] = props; };
  const form = new Function('useState', 'element', 'Note', 'CustomSelect', 'Receipt', js + '\nreturn StewardPreferences;')(useState, element);
  const section = { name: '子房', styles: [] };
  for (const result of ['failed', 'late', 'done']) {
    const render = () => form({ section, ops: { st: {}, run: async () => result } });
    render();
    fields.input.onChange({ target: { value: ' 子房 ' } });
    render();
    assert.equal(fields.button.disabled, false);
    await fields.button.onClick();
    render();
    assert.equal(fields.input.value, result === 'done' ? '子房' : ' 子房 ');
    assert.equal(fields.button.disabled, result === 'done');
  }
});

test('T338 #1：TermsEditor 在保存 done（含词表未变化）时清空草稿', () => {
  const src = readWeb('client/src/cv/Settings.tsx');
  assert.match(src, /if \(s\?\.phase === 'done'\) setDraft\(null\);\s*\}, \[base, s\?\.phase\]\);/u);
  assert.match(src, /ops\.run\('redaction:terms', \{ what: 'terms', add: plan\.add, remove: plan\.remove \}\)\.then\(\(res: OpEnd\) => \{\s*if \(res === 'done'\) setDraft\(null\);/u);
});

test('T338 #2：GroupRow 免@ 乐观态仅在 saving 生效，避免失败 8 秒 fade 后回跳失败选项', () => {
  const src = readWeb('client/src/cv/Settings.tsx');
  assert.match(src, /const mode: string \| null = want !== null && fs\?\.phase === 'saving' \? want : \(g\.free_mode \?\? null\);/u);
  assert.doesNotMatch(src, /want !== null && fs\?\.phase !== 'failed'/u);
});

test('T338 #3：LaneQuietSection 关闭副线静默时不因禁用时间/星期阻断保存，且文案无矛盾', () => {
  const src = readWeb('client/src/cv/Settings.tsx');
  assert.match(src, /const timeInvalid: boolean = enabled && \(/u);
  assert.match(src, /const daysInvalid: boolean = enabled && days\.length === 0;/u);
  assert.match(src, /已暂停副线按时段静默 · 全天仅需回应时弹飞书/u);
});

test('T338 #4：RedactionTab 记录时间兼容 epoch 秒与格式化字符串；NodeRow 按 dot 判定在线/失联样式', () => {
  const src = readWeb('client/src/cv/Settings.tsx');
  assert.match(src, /typeof r\.time === 'number' \? ago\(r\.time, now\) : String\(r\.time \|\| ''\)/u);
  assert.match(src, /const offline: boolean = n\.dot === 'down' \|\| n\.dot === 'never';/u);
  assert.doesNotMatch(src, /n\.grey \? 'st-faint' : 'st-usev'/u);
});

test('T338 #5：CouncilPicker 弹窗在后台刷新新默认配置且用户未手动改动时自动回填', () => {
  const src = readWeb('client/src/cv/CouncilPicker.tsx');
  assert.match(src, /const touchedRef = useRef<boolean>\(false\);/u);
  assert.match(src, /const defaultsSig = /u);
  assert.match(src, /if \(justOpened \|\| !touchedRef\.current\)/u);
});

test('T338 #6：M115/M901/M191 落地护栏（独立运行诊断页、自动切备可编辑、侧栏换肤统一文案、清理 trusted 死代码与修复未定义 CSS 变量）', () => {
  const settings = readWeb('client/src/cv/Settings.tsx');
  const wfCard = readWeb('client/src/cv/WorkerFailoverCard.tsx');
  const wfCss = readWeb('client/src/cv/worker-failover.css');
  const shell = readWeb('client/src/cv/Shell.tsx');
  const serverSvc = readWeb('server/modules/workbench/workbench.query.service.ts');

  // M115: 诊断收归独立 DiagTab，群聊/设备/代答合入 ChannelsTab（严格 4 组 8 页），不再挂载全局顶部/底部诊断
  assert.match(settings, /const ChannelsTab: React\.FC/u);
  assert.match(settings, /const DiagTab: React\.FC/u);
  assert.match(settings, /const CouncilTab: React\.FC/u);
  assert.match(settings, /const NotificationsTab: React\.FC/u);
  assert.doesNotMatch(settings, /const diagBlock =/u);
  // M191: 已下线 trusted 死代码已清理；侧栏换肤浮层使用独立 sf-seg 并直接展示统一 BADGE_STYLES 名称
  assert.doesNotMatch(settings, /const Trusted:|记住的工作区/u);
  assert.match(shell, /className="sf-seg"/u);
  assert.doesNotMatch(shell, /b\.name === '低饱和微彩' \? '微彩'/u);
  // 样式变量修复与节点副行恢复
  assert.doesNotMatch(wfCss, /var\(--ok\)/u);
  assert.match(wfCss, /var\(--done\)/u);
  assert.doesNotMatch(settings, /var\(--danger|var\(--c-stop|var\(--bg-subtle|var\(--border\)/u);
  assert.match(settings, /\{n\.grey \? <div className="st-path">\{n\.grey\}<\/div> : null\}/u);
  // M901: 自动切备可编辑 + 服务端校验
  assert.match(wfCard, /data-testid="failover-save-btn"/u);
  assert.match(wfCard, /data-testid="failover-enabled-switch"/u);
  assert.match(serverSvc, /what === 'auto_fallback'/u);
});

test('T338 #7：旧链接冷启动（/settings/groups|nodes|proxy）等待 snap 到达与目标分区挂载后再滚动定位', () => {
  const settings = readWeb('client/src/cv/Settings.tsx');
  const nav = readWeb('client/src/cv/settingsNav.ts');
  // 全部三条旧路径都映射到 channels 对应锚点
  assert.match(nav, /groups:\s*'st-sec-groups'/u);
  assert.match(nav, /nodes:\s*'st-sec-nodes'/u);
  assert.match(nav, /proxy:\s*'st-sec-proxy'/u);
  // 首帧即可捕获初始旧路由锚点，且不得在 snap 未返回时提前 60ms 清空
  assert.match(settings, /useState<\{ tab: string; sectionId: string \} \| null>\(\(\) =>\s*canonical\.sectionId \?/u);
  assert.match(settings, /if \(needsSnap && !snap\) return undefined;/u);
  assert.match(settings, /\}, \[pendingAnchor, activeTab, snap\]\);/u);
  assert.doesNotMatch(settings, /setPendingSection\(''\);\s*\}, 60\)/u);
});
