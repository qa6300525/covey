// T338：设置页纯逻辑 Bug 修复回归检查（不改页面结构与排版，验证失效/回跳/误显修复）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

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
