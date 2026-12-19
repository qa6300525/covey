// W51 Wave 2 W2-C 回归单测：FEAT-025（手机问题卡/看板长选项防溢出精简版）+ FEAT-029（非 standalone 裸 vh 清零、.rtl-ok 对比度、路由标签防竖折与长问题卡首屏对齐）。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/mobile-details-w51.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as F from '../client/src/cv/scrollFollow.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC_ROOT = join(WEB_ROOT, 'client', 'src');
const CV = join(SRC_ROOT, 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

function walkFiles(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const abs = join(dir, name);
    const st = statSync(abs);
    if (st.isDirectory()) walkFiles(abs, out);
    else if (/\.(?:css|ts|tsx)$/u.test(name)) out.push(abs);
  }
  return out;
}

function stripComments(text) {
  return text.replace(/\/\*[\s\S]*?\*\//gu, '').replace(/^\s*\/\/.*$/gmu, '');
}

function hexLuminance(hex) {
  const raw = hex.replace('#', '');
  const full = raw.length === 3 ? raw.split('').map((c) => c + c).join('') : raw;
  const rgb = [0, 2, 4].map((i) => {
    const v = parseInt(full.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
}

function contrastRatio(fgHex, bgHex) {
  const l1 = hexLuminance(fgHex);
  const l2 = hexLuminance(bgHex);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

test('FEAT-025：手机问题卡与看板长选项按钮防溢出（内层 span 单行省略 + min-width:0 + 44px --hit，不引入 .nb-msub）', () => {
  const board = readCv('Board.tsx');
  const question = readCv('Question.tsx');
  const covey = readCv('covey.css');
  const recover = readCv('recover.css');
  const mob = readCv('mobile-native.css');

  // 1. 不引入上游 .nb-msub 两步提交，保留本地直接点选并包进内层 span + title
  assert.doesNotMatch(board, /\bnb-msub\b/u, '不得引入上游 .nb-msub 两步提交');
  assert.match(board, /<span className="nb-opt-tx">\{cleanLabel\(o\)\}<\/span>/u, '看板快捷选项须包进内层 .nb-opt-tx span');
  assert.match(board, /title=\{`\$\{cleanLabel\(o\)\}/u, '看板快捷选项按钮须附完整选项标题');

  // 2. Question.tsx 按钮文案包进 span，且 .opt 移动端不得被行内 minHeight:32 压过 44px --hit
  assert.match(question, /<span>\{label\}<\/span>/u, 'Lesser 按钮文案须包进 span');
  assert.match(question, /<span className="opt-tx">/u, '问题卡选项文案须包进 .opt-tx span');
  assert.match(question, /style=\{desktop \? \{ height: 'auto', minHeight: 32, padding: '6px 10px' \} : undefined\}/u, '移动端 .opt 不得被行内 32px 覆盖 44px 热区');
  assert.match(question, /<span>\{uploadingCount > 0 \? `上传中 \(\$\{uploadingCount\}\)…` : '提交回答'\}<\/span>/u, '提交按钮文案须包进 span');

  // 3. 基础按钮与问题卡/看板容器具备 min-width:0、max-width:100%、box-sizing:border-box 与 overflow-wrap:anywhere
  assert.match(covey, /\.cv \.btn\{[^}]*max-width:100%[^}]*min-width:0[^}]*box-sizing:border-box/u);
  assert.match(covey, /\.cv \.btn>span\{[^}]*min-width:0[^}]*max-width:100%[^}]*overflow:hidden[^}]*text-overflow:ellipsis[^}]*white-space:nowrap/u);
  assert.match(covey, /\.cv \.qc\{[^}]*max-width:100%[^}]*min-width:0[^}]*box-sizing:border-box/u);
  assert.match(covey, /\.cv \.opt\{[^}]*max-width:100%[^}]*min-width:0[^}]*box-sizing:border-box/u);
  assert.match(covey, /\.cv \.opt \.opt-tx,\.cv \.opt \.opt-desc\{[^}]*overflow-wrap:anywhere/u);
  assert.match(covey, /\.cv \.nb-clamp2\{[^}]*overflow-wrap:anywhere/u);
  assert.match(covey, /\.cv \.nb-opts \.btn\{[^}]*max-width:100%[^}]*min-width:0[^}]*overflow-wrap:anywhere/u);

  // 4. 手机端快捷选项单行省略 + 44px --hit 触控热区保护（recover.css + mobile-native.css）
  assert.match(recover, /\.cv \.nb-act \.nb-opts \.btn\{[^}]*height:var\(--hit,44px\)[^}]*overflow:hidden/u);
  assert.match(recover, /\.cv \.nb-act \.nb-opts \.btn>\.nb-opt-tx\{[^}]*overflow:hidden[^}]*white-space:nowrap[^}]*text-overflow:ellipsis/u);
  assert.match(mob, /\.cv\.m \.nb-act \.nb-opts \.btn\s*\{[\s\S]*?min-width:\s*0;[\s\S]*?max-width:\s*100%;[\s\S]*?box-sizing:\s*border-box;[\s\S]*?height:\s*var\(--hit\);[\s\S]*?overflow:\s*hidden;/u);
  assert.match(mob, /\.cv\.m \.nb-act \.nb-opts \.btn > \.nb-opt-tx\s*\{[\s\S]*?overflow:\s*hidden;[\s\S]*?white-space:\s*nowrap;[\s\S]*?text-overflow:\s*ellipsis;/u);
  assert.match(mob, /\.cv\.m \.nb-act \.nb-btns \.btn,\s*\.cv\.m \.qc \.qf \.btn,\s*\.cv\.m \.qc \.q-lesser-btn\s*\{[\s\S]*?min-height:\s*var\(--hit\);/u);
});

test('FEAT-029：非 standalone 裸 vh 全仓清零，且 mobile-native.css L59-98 standalone 100vh 规则严格保留', () => {
  const bareVhRe = /\b\d+(?:\.\d+)?vh\b/gu;
  const violations = [];
  for (const abs of walkFiles(SRC_ROOT)) {
    const rel = relative(SRC_ROOT, abs).replaceAll('\\', '/');
    if (rel === 'cv/mobile-native.css') continue;
    const cleaned = stripComments(readFileSync(abs, 'utf8'));
    const hits = cleaned.match(bareVhRe);
    if (hits && hits.length > 0) {
      violations.push(`${rel}: ${hits.join(', ')}`);
    }
  }
  assert.deepEqual(violations, [], `web/client/src 非 standalone 源码不得残留裸 vh：${violations.join('; ')}`);

  // mobile-native.css：非 L59-98 区域不得有裸 vh，L59-98 standalone 100vh 全部 6 处完整保留
  const mobLines = readCv('mobile-native.css').split('\n');
  const standaloneBlock = mobLines.slice(58, 98).join('\n');
  const outsideStandalone = stripComments([...mobLines.slice(0, 58), ...mobLines.slice(98)].join('\n'));
  assert.equal(outsideStandalone.match(bareVhRe), null, 'mobile-native.css L59-98 之外不得出现裸 vh');
  assert.match(standaloneBlock, /@media \(display-mode: standalone\), \(display-mode: fullscreen\)/u);
  assert.match(standaloneBlock, /html\.covey-standalone \.cv\.m\s*\{[\s\S]*?height:\s*100vh;/u);
  assert.equal((standaloneBlock.match(/100vh/gu) ?? []).length, 6, 'standalone L59-98 应原样保留 6 处 100vh 声明');

  // 核实 Question.tsx 手机高度限制已切换 62dvh
  assert.match(readCv('Question.tsx'), /maxHeight:\s*'62dvh'/u);
});

test('FEAT-029：.rtl-ok 深浅色 WCAG AA 对比度达标（>=4.5）且 collab.css 桌面路由标签防竖折', () => {
  const covey = readCv('covey.css');
  const unify = readCv('unify.css');
  const collab = readCv('collab.css');

  const darkRule = /\.rtl-ok\{([^}]+)\}/u.exec(covey);
  assert.ok(darkRule, 'covey.css 应定义 .rtl-ok');
  const darkFgMatch = /color:\s*(#[0-9a-fA-F]{3,6})/u.exec(darkRule[1]);
  assert.ok(darkFgMatch, '.rtl-ok 深色模式须显式设置高对比度前景色');

  const lightRule = /\.cv\.light \.rtl-ok\{([^}]+)\}/u.exec(covey);
  assert.ok(lightRule, 'covey.css 应定义 .cv.light .rtl-ok');
  const lightFgMatch = /color:\s*(#[0-9a-fA-F]{3,6})/u.exec(lightRule[1]);
  assert.ok(lightFgMatch, '.cv.light .rtl-ok 浅色模式须显式设置前景色');

  const darkDone = /html \.cv:not\(\.light\)\{[^}]*--done:(#[0-9a-fA-F]{6})/u.exec(unify)?.[1] ?? '#3DD68C';
  const lightDone = /html \.cv\.light\{[^}]*--done:(#[0-9a-fA-F]{6})/u.exec(unify)?.[1] ?? '#146c36';
  const darkRatio = contrastRatio(darkFgMatch[1], darkDone);
  const lightRatio = contrastRatio(lightFgMatch[1], lightDone);
  assert.ok(darkRatio >= 4.5, `深色模式 .rtl-ok 对比度应 >= 4.5（实测 ${darkRatio.toFixed(2)}）`);
  assert.ok(lightRatio >= 4.5, `浅色模式 .rtl-ok 对比度应 >= 4.5（实测 ${lightRatio.toFixed(2)}）`);

  // 桌面端用户气泡路由标签防竖折
  assert.match(collab, /\.cv:not\(\.m\) \.um \.rt\{[^}]*flex-shrink:0/u);
  assert.match(collab, /\.cv:not\(\.m\) \.um \.rt \.who-n\{[^}]*max-width:240px[^}]*white-space:nowrap[^}]*text-overflow:ellipsis/u);
});

test('FEAT-029：长待答问题卡首屏顶对齐（短卡保持滚底、纯增量接入不改写 T372/T387 流式状态机）', () => {
  assert.equal(typeof F.tallQuestionLandingTop, 'function', 'scrollFollow 应导出 tallQuestionLandingTop');
  assert.equal(F.QUESTION_TOP_GAP, 12);

  // 1. 长问题卡滚底会把题干顶到 -230px：改为对齐顶部锚点并留 12px 顶距
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 133, panelHeight: 897, scrollHeight: 1094, clientHeight: 731 }),
    121,
  );
  // 2. 贴顶的长问题卡夹紧到 0，绝不出负 scrollTop
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 6, panelHeight: 880, scrollHeight: 920, clientHeight: 731 }),
    0,
  );
  // 3. 滚底后顶部安全间距不足 12px（仅剩 4px）：同样顶对齐
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 204, panelHeight: 720, scrollHeight: 931, clientHeight: 731 }),
    192,
  );
  // 4. 短问题卡滚底后顶部仍在可视区 190px 处：返回 null 维持滚底
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 294, panelHeight: 477, scrollHeight: 835, clientHeight: 731 }),
    null,
  );
  // 5. 未布局或空容器直接返回 null
  assert.equal(F.tallQuestionLandingTop({ panelTop: 100, panelHeight: 0, scrollHeight: 800, clientHeight: 731 }), null);
  assert.equal(F.tallQuestionLandingTop({ panelTop: 100, panelHeight: 500, scrollHeight: 800, clientHeight: 0 }), null);

  // 6. Question.tsx 仅在待答展开态挂锚点与 token
  const questionSrc = readCv('Question.tsx');
  assert.match(questionSrc, /data-question-anchor="1"/u);
  assert.match(questionSrc, /data-question-token=\{question\.token\}/u);

  // 7. useScrollFollow.ts 增量接入 tallQuestionLandingTop，并保留 T372/T387 流式跟随状态机与单卡一次性记录
  const hookSrc = readCv('useScrollFollow.ts');
  assert.match(hookSrc, /F\.tallQuestionLandingTop\(/u);
  assert.match(hookSrc, /landedQuestionToken\.current/u);
  assert.match(hookSrc, /OWN_SCROLL_TOKEN_MS/u);
  assert.match(hookSrc, /heightShrunk/u);
  assert.match(hookSrc, /F\.scrolled\(/u);
  assert.match(hookSrc, /F\.pulled\(/u);
});

test('W2-C 红线护栏：不搬全仓 hover-only 门禁、保 46px 圆键与契约 v63', () => {
  assert.equal(existsSync(join(WEB_ROOT, 'scripts', 'hover-only.cjs')), false, '不得引入上游全仓 hover-only.cjs 门禁');
  const mob = readCv('mobile-native.css');
  assert.match(mob, /\.cv\.m \.mcomp \.send\s*\{[\s\S]*?width:\s*46px;[\s\S]*?height:\s*46px;[\s\S]*?border-radius:\s*50%;/u);
  const api = readFileSync(join(WEB_ROOT, 'shared', 'api.interface.ts'), 'utf8');
  assert.match(api, /CONTRACT_VERSION\s*=\s*63\b/u, '必须保持前端契约 v63 不变');
});
