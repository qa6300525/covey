// 视图层防绕过统一选择器静态守卫测试：验证 11 个视图层文件全部零违规，并验证反例必被拦截
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { Linter } = require('eslint');
const tsParser = require('@typescript-eslint/parser');
const { GUARDED_VIEW_FILES, coveyViewPlugin } = require('./eslint-view-selectors.cjs');

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

function lintCode(code, filename) {
  const linter = new Linter({ configType: 'flat' });
  return linter.verify(code, [
    {
      files: ['**/*.{ts,tsx}'],
      languageOptions: {
        parser: tsParser,
        parserOptions: {
          ecmaVersion: 2022,
          sourceType: 'module',
          ecmaFeatures: { jsx: true },
        },
      },
      plugins: {
        'covey-view': coveyViewPlugin,
      },
      rules: {
        'covey-view/no-raw-view-state': 'error',
      },
    },
  ], { filename, allowInlineConfig: false });
}

test('全部 17 个受保护视图层文件通过 covey-view/no-raw-view-state 检查（零绕过）', () => {
  assert.equal(GUARDED_VIEW_FILES.length, 17);
  for (const required of [
    'client/src/cv/TopicPage.tsx',
    'client/src/cv/TopicOverview.tsx',
    'client/src/cv/ProjectPage.tsx',
    'client/src/cv/PaneTabBar.tsx',
    'client/src/cv/Conversation.tsx',
    'client/src/cv/briefOne.ts',
  ]) {
    assert.ok(GUARDED_VIEW_FILES.includes(required), `缺少受管核心页面：${required}`);
  }
  for (const rel of GUARDED_VIEW_FILES) {
    const abs = join(WEB_ROOT, rel);
    const code = readFileSync(abs, 'utf8');
    const msgs = lintCode(code, abs);
    assert.deepEqual(
      msgs.map((m) => `${rel}:${m.line}:${m.column} ${m.message}`),
      [],
      `${rel} 出现绕过选择器的原料状态访问`,
    );
  }
});

test('反例测试：绕过选择器直接读 .unseen / .board / .latest_status 或比对原料状态必被拦截', () => {
  const violations = [
    ['直接读 topic.unseen', 'const a = (t: any) => Boolean(t.unseen);'],
    ['直接读 topic.board', 'const a = (t: any) => t.board === "stopped";'],
    ['直接读 topic.latest_status', 'const a = (t: any) => t.latest_status === "failed";'],
    ['直接比对中文 state', 'const a = (t: any) => t.state === "在做";'],
    ['直接比对专项中文 status', 'const a = (p: any) => p.status !== "已取消";'],
    ['数组 includes 比对中文 status', 'const a = (p: any) => ["做完", "收起", "已取消"].includes(p.status);'],
    ['直接比对问题 state=open', 'const a = (q: any) => q.state === "open";'],
    ['直接比对轮次 status=stopped', 'const a = (r: any) => r.status !== "stopped";'],
    ['直接比对轮次 status=done', 'const a = (r: any) => r.status === "done";'],
    ['switch 分支比对中文 state', 'function f(t: any) { switch (t.state) { case "等你": return 1; default: return 0; } }'],
    ['从 ./lib 引入 toneOf/isRunning', 'import { toneOf, isRunning } from "./lib"; export { toneOf, isRunning };'],
    ['从 ./lib 引入 bootSafeTone/resolveTopicRunning', 'import { bootSafeTone, resolveTopicRunning } from "./lib"; export { bootSafeTone, resolveTopicRunning };'],
    ['从 ./topicText 引入 listTone/isStopped/stopPressing', 'import { listTone, isStopped, stopPressing } from "./topicText"; export { listTone, isStopped, stopPressing };'],
    ['从 ./quota 引入 capsuleOf', 'import { capsuleOf } from "./quota"; export { capsuleOf };'],
    ['直接比对 .tone === running', 'const a = (t: any) => t.tone === "running";'],
    ['数组 includes 比对 .tone', 'const a = (t: any) => ["waiting", "stuck"].includes(t.tone);'],
    ['switch 比对 .tone', 'function f(t: any) { switch (t.tone) { case "stopped": return 1; default: return 0; } }'],
    ['直接比对 .kind === lead', 'const a = (t: any) => t.kind === "lead";'],
    ['直接比对 .kind !== lead', 'const a = (t: any) => t.kind !== "lead";'],
    ['解构绕过 board', 'const a = (t: any) => { const { board } = t; return board; };'],
    ['解构绕过 unseen', 'const a = (t: any) => { const { unseen } = t; return unseen; };'],
    ['解构绕过 latest_status', 'const a = (t: any) => { const { latest_status } = t; return latest_status; };'],
    ['解构绕过原料 tone', 'const a = (t: any) => { const { tone } = t; return tone; };'],
    ['解构绕过原料 state', 'const a = (t: any) => { const { state } = t; return state; };'],
    ['解构绕过原料 status', 'const a = (p: any) => { const { status } = p; return status; };'],
    ['解构绕过原料 kind', 'const a = (t: any) => { const { kind } = t; return kind; };'],
  ];

  for (const [label, snippet] of violations) {
    const msgs = lintCode(snippet, join(WEB_ROOT, 'client/src/cv/Board.tsx'));
    assert.ok(msgs.length > 0, `反例未触发拦截：${label}`);
    assert.ok(msgs.every((m) => m.ruleId === 'covey-view/no-raw-view-state'), label);
  }
});

test('正例测试：通过 topicSelectors / quotaSelectors 或读取 UI 视图态（ActionView / 设备链接）不误报', () => {
  const allowed = [
    'import { selectTopicView, openQuestionKeys, isLeadTopic } from "./topicSelectors"; export const f = (t: any) => selectTopicView(t).unreadResult && isLeadTopic(t);',
    'import { selectQuotaCapsule } from "./quotaSelectors"; export const f = (o: any, q: any) => selectQuotaCapsule(o, q);',
    'export const f = (v: any) => v.state === "done" || v.state !== "done";',
    'export const f = (r: any) => (r.link?.state === "ok" ? "ok" : r.link?.state === "down" ? "down" : "never");',
    'export const f = (s: any) => s.state !== "files";',
    'export const f = (p: any) => { const { tone } = projectPill(p, [], undefined); return tone; };',
    'export const C = ({ tone, state }: { tone: string; state: string }) => `${tone}:${state}`;',
  ];

  for (const snippet of allowed) {
    const msgs = lintCode(snippet, join(WEB_ROOT, 'client/src/cv/Board.tsx'));
    assert.deepEqual(msgs, [], `合法写法被误报：${snippet}`);
  }
});
