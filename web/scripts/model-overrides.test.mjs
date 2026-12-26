// FEAT-050：设置页「模型」区外部模型覆写只读提示条渲染、展开/收起交互与契约护栏测试
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { createServer } from 'vite';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

const STALE_FIXTURE = {
  status: 'stale',
  headline: '外部配置把 Claude Code 钉死在旧版',
  detail: 'Covey 不会自动修改你的外部脚本或配置文件，请按下面步骤手动解除。',
  items: [
    {
      harness: 'claude',
      tier: 'opus',
      var: 'ANTHROPIC_DEFAULT_OPUS_MODEL',
      source: 'claude_settings',
      source_label: 'Claude Code 配置文件（settings.json）',
      path: '~/.claude/settings.json',
      pinned: 'claude-opus-5-5',
      pinned_display: 'Opus 5.5',
      native: 'claude-opus-5-6',
      native_display: 'Opus 5.6',
      stale: true,
      summary: 'Opus 被锁在 Opus 5.5，CLI 原生已是 Opus 5.6',
    },
  ],
  steps: ['打开 ~/.claude/settings.json，删掉 env 里的 ANTHROPIC_DEFAULT_OPUS_MODEL 后保存。'],
};

const PINNED_FIXTURE = {
  status: 'pinned',
  headline: '检测到外部固定了 Claude Code 模型版本',
  detail: '升级 CLI 后若菜单停在旧版，可按指引解除。',
  items: [
    {
      harness: 'claude',
      tier: 'fable',
      var: 'ANTHROPIC_DEFAULT_FABLE_MODEL',
      source: 'wrapper',
      source_label: '外部启动脚本或包装环境',
      pinned: 'claude-fable-5-2',
      pinned_display: 'Fable 5.2',
      native: '',
      native_display: '',
      stale: false,
      summary: 'Fable 被固定为 Fable 5.2',
    },
  ],
  steps: ['检查启动脚本里是否写死了 ANTHROPIC_DEFAULT_FABLE_MODEL。'],
};

test('ModelOverridesNotice 正确渲染 stale（默认展开步骤）、pinned（默认收起步骤）与空状态', async () => {
  const server = await createServer({
    configFile: false,
    root: ROOT,
    server: { middlewareMode: true, watch: null },
    appType: 'custom',
    logLevel: 'silent',
    resolve: {
      alias: [
        { find: '@client', replacement: join(ROOT, 'client') },
        { find: '@shared', replacement: join(ROOT, 'shared') },
        { find: '@', replacement: join(ROOT, 'client/src') },
      ],
    },
  });
  try {
    const { ModelOverridesNotice, tierLabelOf, defaultStepsOpen } = await server.ssrLoadModule(
      '/client/src/cv/ModelOverridesNotice.tsx',
    );

    assert.equal(tierLabelOf('default'), '默认');
    assert.equal(tierLabelOf('opus'), 'Opus');
    assert.equal(tierLabelOf('fable'), 'Fable');
    assert.equal(tierLabelOf('custom'), 'Custom');
    assert.equal(defaultStepsOpen(STALE_FIXTURE), true);
    assert.equal(defaultStepsOpen(PINNED_FIXTURE), false);
    assert.equal(defaultStepsOpen(undefined), false);

    assert.equal(renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: undefined })), '');
    assert.equal(
      renderToStaticMarkup(
        React.createElement(ModelOverridesNotice, {
          overrides: { status: 'pinned', headline: '', detail: '', items: [], steps: [] },
        }),
      ),
      '',
    );

    const staleHtml = renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: STALE_FIXTURE }));
    assert.match(staleHtml, /data-testid="model-overrides-notice"/);
    assert.match(staleHtml, /role="alert"/);
    assert.match(staleHtml, /aria-expanded="true"/);
    assert.match(staleHtml, /外部配置把 Claude Code 钉死在旧版/);
    assert.match(staleHtml, /Opus 5\.5/);
    assert.match(staleHtml, /Opus 5\.6/);
    assert.match(staleHtml, /ANTHROPIC_DEFAULT_OPUS_MODEL/);
    assert.match(staleHtml, /data-testid="model-overrides-steps"/);

    const pinnedHtml = renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: PINNED_FIXTURE }));
    assert.match(pinnedHtml, /data-testid="model-overrides-notice"/);
    assert.match(pinnedHtml, /role="status"/);
    assert.match(pinnedHtml, /aria-expanded="false"/);
    assert.match(pinnedHtml, /Fable/);
    assert.match(pinnedHtml, /查看解除指引/);
    assert.doesNotMatch(pinnedHtml, /data-testid="model-overrides-steps"/);
  } finally {
    await server.close();
  }
});

test('ModelOverridesNotice 点击切换按钮正确翻转展开/收起状态并同步 aria-expanded', () => {
  const src = readWeb('client/src/cv/ModelOverridesNotice.tsx')
    .replace(/^import[\s\S]*?;$/gmu, '')
    .replace(/\bexport\s+/gu, '');
  const js = ts.transpileModule(src, {
    fileName: 'ModelOverridesNotice.tsx',
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React, jsxFactory: 'el' },
  }).outputText;

  const mount = (fixture) => {
    let openState;
    let toggleBtn = null;
    let stepsShown = false;
    const useState = (init) => {
      if (openState === undefined) openState = init;
      return [
        openState,
        (next) => {
          openState = typeof next === 'function' ? next(openState) : next;
        },
      ];
    };
    const useEffect = () => {};
    const el = (tag, props, ...children) => {
      if (props?.['data-testid'] === 'model-overrides-toggle') toggleBtn = props;
      if (props?.['data-testid'] === 'model-overrides-steps') stepsShown = true;
      return { tag, props, children };
    };
    const Icon = () => null;
    const Comp = new Function(
      'useState',
      'useEffect',
      'el',
      'AlertTriangle',
      'ChevronDown',
      'Info',
      `${js}\nreturn ModelOverridesNotice;`,
    )(useState, useEffect, el, Icon, Icon, Icon);
    const renderOnce = () => {
      toggleBtn = null;
      stepsShown = false;
      Comp({ overrides: fixture });
      return { toggleBtn, stepsShown };
    };
    return renderOnce;
  };

  // pinned 默认收起，点一次展开，再点一次收起
  const renderPinned = mount(PINNED_FIXTURE);
  let snap = renderPinned();
  assert.equal(snap.toggleBtn['aria-expanded'], false);
  assert.equal(snap.stepsShown, false);
  snap.toggleBtn.onClick();
  snap = renderPinned();
  assert.equal(snap.toggleBtn['aria-expanded'], true);
  assert.equal(snap.stepsShown, true);
  snap.toggleBtn.onClick();
  snap = renderPinned();
  assert.equal(snap.toggleBtn['aria-expanded'], false);
  assert.equal(snap.stepsShown, false);

  // stale 默认展开，点一次收起
  const renderStale = mount(STALE_FIXTURE);
  snap = renderStale();
  assert.equal(snap.toggleBtn['aria-expanded'], true);
  assert.equal(snap.stepsShown, true);
  snap.toggleBtn.onClick();
  snap = renderStale();
  assert.equal(snap.toggleBtn['aria-expanded'], false);
  assert.equal(snap.stepsShown, false);
});

test('FEAT-050 契约、接线、只读约束与 6 套主题 CSS 变量护栏', () => {
  const apiSrc = readWeb('shared/api.interface.ts');
  const settingsSrc = readWeb('client/src/cv/Settings.tsx');
  const noticeSrc = readWeb('client/src/cv/ModelOverridesNotice.tsx');
  const cssSrc = readWeb('client/src/cv/settings.css');

  // 严保 CONTRACT_VERSION = 63 不升级，新增字段可选
  assert.match(apiSrc, /export const CONTRACT_VERSION = 63;/u);
  assert.match(apiSrc, /model_overrides\?: SettingsModelOverrides;/u);
  assert.match(apiSrc, /export interface SettingsModelOverrides\s*\{/u);

  // Settings.tsx 接入 ModelOverridesNotice 且保留全部既有定制
  assert.match(settingsSrc, /import \{ ModelOverridesNotice \} from '\.\/ModelOverridesNotice';/u);
  assert.match(settingsSrc, /<ModelOverridesNotice overrides=\{p\.model_overrides\} \/>/u);
  assert.match(settingsSrc, /<StewardPreferences\b/u);
  assert.match(settingsSrc, /<WorkerFailoverCard\b/u);
  assert.match(settingsSrc, /<ProjectMemoryHealthCard\b/u);
  assert.match(settingsSrc, /<RunningDiagCard\b/u);
  assert.match(settingsSrc, /<SettingsHome\b/u);

  // 只读安全：提示组件不发起任何写操作
  assert.doesNotMatch(noticeSrc, /postOutbox|useOutboxOp|ops\.run/u);

  // settings.css 覆写块仅用 6 套主题既有 CSS 变量，不引入上游未定义 token 或硬编码色值
  const ovBlock = cssSrc.slice(cssSrc.indexOf('.cv .st-ov{'), cssSrc.indexOf('.cv .st-form{'));
  assert.ok(ovBlock.length > 200, 'settings.css 应包含 .cv .st-ov 样式块');
  assert.doesNotMatch(ovBlock, /var\(--ui-|var\(--sp-|var\(--fs-|var\(--fw-|var\(--hit/u);
  assert.doesNotMatch(ovBlock, /#[0-9a-fA-F]{3,8}\b/u);
  assert.match(ovBlock, /var\(--wait\)/u);
  assert.match(ovBlock, /var\(--t1\)/u);
  assert.match(ovBlock, /var\(--s1\)/u);
  assert.match(cssSrc, /\.cv \.st-ov-toggle\{min-height:40px;/u);
});
