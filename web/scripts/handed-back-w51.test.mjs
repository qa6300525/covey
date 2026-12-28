/**
 * W51 Wave 5（FEAT-034 网页灰字交回状态条）前端与 BFF 契约单测：
 * - handedBackText 纯函数对正常文本、前后空白、空串、纯空白与 null/undefined 的零占位处理；
 * - AnswerFoot 真渲染（react-dom/server）：有 handed_back 时在底部渲染低调灰字状态条（data-testid="turn-handed-back"、role="note"），
 *   纯文本防 HTML 注入，无 handed_back 时严格零占位，仅有 handed_back 的极简轮次不画空复制按钮；
 * - 源码与契约护栏：保持 CONTRACT_VERSION = 63 不升版本、TurnView.handed_back 可选声明、
 *   workbench.query.service.ts 单行清洗与 120 字上限、AnswerFoot React.memo 稳态、chatTurn.tsx 极简轮放行、
 *   covey.css 使用 var(--t3) 令牌并支持双端超长专项名换行防溢出。
 */
import * as workspaceView from '../client/src/cv/workspaceView.ts';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const SRC = path.join(WEB, 'client/src');
const readWeb = (rel) => fs.readFileSync(path.join(WEB, rel), 'utf8');

function loadAnswerFoot() {
  const filePath = path.join(SRC, 'cv/AnswerFoot.tsx');
  const src = fs.readFileSync(filePath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  });
  const icon = (name) => (props) => React.createElement('svg', { 'data-icon': name, ...props });
  const stubs = {
    react: { ...React, default: React },
    'lucide-react': {
      Check: icon('Check'),
      Copy: icon('Copy'),
      CornerDownRight: icon('CornerDownRight'),
    },
    sonner: { toast: { error: () => {} } },
    './lib': {
      fmtDur: (s) => `${s}s`,
      fmtTok: (n) => String(n),
      turnStats: (t) => (t.seconds ? { seconds: t.seconds } : null),
    },
    './workspaceView': workspaceView,
    './filePreview': { openFilePreview: () => {} },
    './v34': {
      criteriaSummary: (items) => {
        if (!Array.isArray(items) || !items.length) return { text: '', unmet: false };
        return { text: `${items.length} 条标准`, unmet: items.some((x) => x.state !== '满足') };
      },
      deliveryBits: (d) => (d?.commit ? [`提交 ${d.commit.slice(0, 8)}`] : []),
    },
  };
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    throw new Error(`Unexpected require in AnswerFoot test: ${id}`);
  };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(fakeRequire, mod, mod.exports);
  return mod.exports;
}

function makeTurn(overrides = {}) {
  return {
    key: 't1:2',
    seq: 2,
    role: 'agent',
    status: 'done',
    body: '子话题已完成修改并停在分支',
    job_id: '42',
    started_at: 1700000000,
    ended_at: 1700000012,
    artifacts: [],
    ran_with: { harness: 'Claude Code', model: 'Opus', effort: 'high' },
    seconds: 12,
    ...overrides,
  };
}

test('handedBackText 纯函数提取与空白零占位', () => {
  const { handedBackText } = loadAnswerFoot();
  assert.equal(typeof handedBackText, 'function');
  assert.equal(
    handedBackText({ handed_back: '  已交回「迁移账单」负责人续推，无需你操作  ' }),
    '已交回「迁移账单」负责人续推，无需你操作',
  );
  assert.equal(handedBackText({ handed_back: '   \n\t  ' }), '');
  assert.equal(handedBackText({ handed_back: '' }), '');
  assert.equal(handedBackText({}), '');
  assert.equal(handedBackText(null), '');
  assert.equal(handedBackText(undefined), '');
});

test('AnswerFoot 渲染灰字交回条、纯文本防注入与无字段零占位', () => {
  const { AnswerFoot } = loadAnswerFoot();
  const handed = '已交回「迁移账单」负责人续推，无需你操作';
  const htmlWith = renderToStaticMarkup(React.createElement(AnswerFoot, { turn: makeTurn({ handed_back: handed }) }));
  assert.match(htmlWith, /class="afoot-handed"/u);
  assert.match(htmlWith, /data-testid="turn-handed-back"/u);
  assert.match(htmlWith, /role="note"/u);
  assert.match(htmlWith, /data-icon="CornerDownRight"/u);
  assert.ok(htmlWith.includes(handed));
  // 位于 afoot-row 之后（底部）
  assert.ok(htmlWith.lastIndexOf('afoot-row') < htmlWith.indexOf('afoot-handed'));

  // 纯文本防 HTML 注入
  const xss = '已交回「<img src=x onerror=alert(1)>」负责人续推，无需你操作';
  const htmlXss = renderToStaticMarkup(React.createElement(AnswerFoot, { turn: makeTurn({ handed_back: xss }) }));
  assert.ok(!htmlXss.includes('<img src=x'));
  assert.ok(htmlXss.includes('&lt;img src=x onerror=alert(1)&gt;'));

  // 缺省与纯空白严格零占位
  for (const blank of [undefined, '', '   \t\n ']) {
    const htmlBlank = renderToStaticMarkup(React.createElement(AnswerFoot, { turn: makeTurn({ handed_back: blank }) }));
    assert.ok(!htmlBlank.includes('afoot-handed'));
    assert.ok(!htmlBlank.includes('turn-handed-back'));
  }

  // 仅有 handed_back 的极简轮次：只渲染灰字状态条，不画多余的空复制按钮
  const minimal = makeTurn({ body: '', ran_with: undefined, seconds: undefined, handed_back: handed });
  const htmlMin = renderToStaticMarkup(React.createElement(AnswerFoot, { turn: minimal }));
  assert.match(htmlMin, /turn-handed-back/u);
  assert.ok(!htmlMin.includes('afoot-copy'));
});

test('契约 v63、BFF 单行截断透传、chatTurn 放行、React.memo 稳态与双端防溢出样式护栏', () => {
  const api = readWeb('shared/api.interface.ts');
  assert.match(api, /export const CONTRACT_VERSION = 63;/u);
  assert.match(api, /\bhanded_back\?: string;/u);

  const querySvc = readWeb('server/modules/workbench/workbench.query.service.ts');
  assert.match(querySvc, /const HANDED_BACK_MAX = 120;/u);
  assert.match(querySvc, /out\.handed_back = oneLine\(d\.handed_back, HANDED_BACK_MAX\)/u);

  const footSrc = readWeb('client/src/cv/AnswerFoot.tsx');
  assert.match(footSrc, /export const AnswerFoot = React\.memo\(AnswerFootInner/u);

  const chatTurn = readWeb('client/src/cv/chatTurn.tsx');
  assert.match(chatTurn, /handedBackText\(turn\)/u);

  const css = readWeb('client/src/cv/covey.css');
  assert.match(css, /\.cv \.afoot-handed\{[^}]*color:var\(--t3\)/u);
  assert.match(css, /\.cv \.afoot-handed-t\{[^}]*overflow-wrap:anywhere/u);
  assert.match(css, /\.cv \.afoot-handed\{[^}]*min-width:0/u);
});

test('AnswerFoot 按每轮 ran_with 显示工作区，在详情里保留已知默认仓', () => {
  const { AnswerFoot } = loadAnswerFoot();
  const render = (ran_with) => renderToStaticMarkup(React.createElement(AnswerFoot, {
    turn: makeTurn({ ran_with: { harness: 'Codex', workspace: 'covey', ...ran_with } }),
  }));
  const text = (html) => html.replace(/<[^>]+>/gu, '');
  const local = render({ project_workspace: 'covey' });
  assert.doesNotMatch(text(local), /covey/u);
  assert.match(text(local), /本轮用量/u);
  assert.match(local, /title="输入：Codex · covey/u);
  assert.match(text(render({})), /covey/u);
  assert.match(text(render({ workspace: 'old', project_workspace: 'covey' })), /old/u);
  assert.match(text(render({ project_workspace: 'covey', worktree: { branch: 'feat/test' } })), /covey · 独立 worktree · feat\/test/u);
});
