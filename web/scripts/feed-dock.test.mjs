import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as F from '../client/src/cv/scrollFollow.ts';

const require = createRequire(import.meta.url);
const { LEGACY } = require('./wrap-legacy-layer.cjs');

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

function splitSelectors(raw) {
  const out = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ',' && depth === 0) {
      out.push(raw.slice(start, i).trim());
      start = i + 1;
    }
  }
  out.push(raw.slice(start).trim());
  return out;
}

function findRules(rel, layerName, selector) {
  const out = [];
  postcss.parse(read(rel)).walkRules((r) => {
    const parent = r.parent;
    const inLayer = parent?.type === 'atrule' && parent.name === 'layer' ? parent.params.trim() : null;
    if (layerName !== undefined && inLayer !== layerName) return;
    const sels = splitSelectors(r.selector);
    if (!sels.includes(selector)) return;
    const decls = {};
    r.walkDecls((d) => { decls[d.prop] = d.value; });
    out.push({ layer: inLayer, selector: r.selector, decls });
  });
  return out;
}

function bottomPaddingPx(paddingVal) {
  const parts = String(paddingVal || '').trim().split(/\s+/u).map((x) => Number.parseFloat(x));
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return parts[0];
  if (parts.length >= 3) return parts[2];
  return Number.NaN;
}

test('底部浮层统一容器结构：回到最新/未读与运行胶囊同在 .feed-dock 内且与顶部待答跳转条分层排布', () => {
  const conv = read('cv/Conversation.tsx');
  const dockMatch = conv.match(
    /\{showBottomDock \? \(\s*<div className="feed-dock" data-testid="feed-bottom-dock">([\s\S]*?)<\/div>\s*\) : null\}/u,
  );
  assert.ok(dockMatch, 'Conversation.tsx 必须仅在有底部浮层时渲染 .feed-dock 容器');
  const dockBody = dockMatch[1];
  assert.match(dockBody, /data-testid="to-unread"/u, '未读跳转按钮必须收纳进 .feed-dock');
  assert.match(dockBody, /data-testid="to-latest"/u, '回到最新按钮必须收纳进 .feed-dock');
  assert.match(dockBody, /<LivePill topic=\{topic\} \/>/u, '运行胶囊必须收纳进 .feed-dock');
  assert.ok(
    dockBody.indexOf('data-testid="to-latest"') < dockBody.indexOf('<LivePill'),
    '跳转按钮排在运行胶囊上方，避免贴近输入框的运行态被遮挡',
  );
  assert.doesNotMatch(conv, /pill-pin/u, '不再靠条件挂载 .pill-pin 动态切换伪元素改变 scrollHeight');
  assert.match(conv, /<div className="ask-jump-wrap"/u, '待答快捷跳转条仍独立挂载在 .feedwrap 顶部');
});

test('CSS 分层与防碰撞：.feed-dock 绝对定位透传事件、子项静态流式排布，且 legacy 层不再残留冲突定位或着色', () => {
  const dockRules = findRules('cv/chat-v4.css', 'ui', '.cv .feed-dock');
  assert.equal(dockRules.length, 1);
  const dock = dockRules[0].decls;
  assert.equal(dock.position, 'absolute');
  assert.equal(dock['pointer-events'], 'none', '外层容器不挡下方滚轮与正文点击');
  assert.equal(dock.display, 'flex');
  assert.equal(dock['flex-direction'], 'column');
  assert.ok(Number.parseFloat(dock.gap) >= 8, `桌面端按钮与胶囊间距应 >= 8px，实际 ${dock.gap}`);

  const latest = findRules('cv/chat-v4.css', 'ui', '.cv .btn.sm.to-latest')[0]?.decls;
  assert.ok(latest, '桌面 .to-latest 选择器须压过同层 .cv .btn.sm');
  assert.equal(latest.position, 'relative', '保留 relative 防止 base-shell .btn::after 泄漏锚定到整条 .feed-dock');
  assert.equal(latest['pointer-events'], 'auto', '内部交互按钮必须可点');
  assert.equal(latest.height, '32px', '桌面回到最新按钮高度须为 32px（不被 .btn.sm 28px 压回）');
  const latestAfter = findRules('cv/chat-v4.css', 'ui', '.cv .btn.to-latest::after')[0]?.decls;
  assert.equal(latestAfter?.content, 'none', '关闭 .to-latest::after 透明扩区，防止底栏空白处误触发点击或拦截滚轮');
  const latestHover = findRules('cv/chat-v4.css', 'ui', '.cv .btn.to-latest:is(:hover, :focus-visible):not(:disabled)')[0]?.decls;
  assert.equal(latestHover?.background, 'var(--ui-inset)', '悬停与键盘聚焦态须压过 base-shell .btn 通用聚焦规则');

  const unread = findRules('cv/chat-v4.css', 'ui', '.cv .btn.to-latest.to-unread')[0]?.decls;
  assert.ok(unread, '未读按钮主色须留在 @layer ui，避免被 @layer legacy 压掉');
  assert.equal(unread.background, 'var(--ui-brand)');
  assert.equal(unread.color, 'var(--ui-brand-fg)');
  const unreadFocus = findRules('cv/chat-v4.css', 'ui', '.cv .btn.to-latest.to-unread:is(:hover, :focus-visible):not(:disabled)')[0]?.decls;
  assert.equal(unreadFocus?.background, 'var(--ui-brand-hover)', '未读按钮键盘聚焦态保持品牌深底配白字，不回落浅灰底');
  assert.equal(unreadFocus?.color, 'var(--ui-brand-fg)');

  const pill = findRules('cv/chat-v4.css', 'ui', '.cv .livepill')[0]?.decls;
  assert.ok(pill);
  assert.equal(pill.position, 'static');
  assert.equal(pill['pointer-events'], 'none', '被动运行胶囊不阻挡下方滚轮和点击');
  const eta = findRules('cv/chat-v4.css', 'ui', '.cv .livepill .livepill-eta')[0]?.decls;
  assert.equal(eta?.['pointer-events'], 'auto', '预计耗时提示保留悬停说明');

  // 禁止在 chat-v4.css 的 @layer phone 中留存同层竞争的 .cv.m .to-latest
  assert.deepEqual(
    findRules('cv/chat-v4.css', 'phone', '.cv.m .to-latest'),
    [],
    'chat-v4.css 的 @layer phone 不得再与 m/conversation.css 抢写 .cv.m .to-latest',
  );

  // 全量检查 legacy 名单，确认没有任何旧样式表仍对 .to-latest / .livepill 写定位、bottom 或底色
  for (const rel of LEGACY) {
    const root = postcss.parse(read(rel));
    root.walkRules((r) => {
      if (!/(?:\.to-latest|\.to-unread|\.livepill|\.pill-pin)/u.test(r.selector)) return;
      assert.fail(`legacy 样式表 ${rel} 仍残留浮层规则 ${r.selector}，易与 @layer ui/phone 冲突`);
    });
  }
});

test('手机端 @layer phone 排布与键盘态隐藏：真 44px 热区、贴底运行栏与足够底部留白', () => {
  const mDock = findRules('cv/m/conversation.css', 'phone', '.cv.m .feed-dock')[0]?.decls;
  assert.ok(mDock);
  assert.equal(mDock.bottom, '0');
  assert.equal(mDock['align-items'], 'stretch');
  assert.ok(Number.parseFloat(mDock.gap) >= 4, `手机端浮钮与运行栏间距应 >= 4px，实际 ${mDock.gap}`);

  const mLatest = findRules('cv/m/conversation.css', 'phone', '.cv.m .feed-dock > .to-latest')[0]?.decls;
  assert.ok(mLatest);
  assert.equal(mLatest.height, 'var(--hit)', '手机端回到最新保持 44px 真实触控热区');
  assert.equal(mLatest['align-self'], 'flex-end');
  assert.equal(mLatest.position, undefined, '手机端浮钮随 .feed-dock 排布，不另写绝对定位');

  const mPill = findRules('cv/m/conversation.css', 'phone', '.cv.m .feed-dock > .livepill')[0]?.decls;
  assert.ok(mPill);
  assert.equal(mPill.position, undefined, '手机端运行栏随 .feed-dock 排布，不另写绝对定位');
  assert.equal(mPill.width, '100%');

  const kbRules = findRules('cv/m/primitives.css', 'state', '.cv.m.kb-open :is(.rm-lead-head,.feed-dock,.to-latest,.ask-jump-wrap,.livepill,.mdock .rm-invite)');
  assert.equal(kbRules[0]?.decls.display, 'none', '手机软键盘弹起时整组 .feed-dock 收起');
});

test('对话区底部留白足够承接滚底运行胶囊，桌面与手机均 >= 48px 且不被 desktop 层回压', () => {
  const desktopFeed = findRules('cv/chat-v4.css', 'ui', '.cv .feed')[0]?.decls;
  const desktopPb = bottomPaddingPx(desktopFeed?.padding);
  assert.ok(desktopPb >= 48, `桌面 .feed 底留白需 >= 48px 以防运行胶囊压住最后几行正文，实际 ${desktopFeed?.padding}`);

  // 确认 @layer desktop 不再把桌面 .feed 底留白压回 20px（--sp-5）
  for (const sel of ['.cv:not(.m) .conv.conv-room .feed', '.cv:not(.m) .conv.conv-topic .feed']) {
    for (const rule of findRules('cv/conversation-c.css', 'desktop', sel)) {
      assert.equal(rule.decls['padding-bottom'], undefined, `@layer desktop 中 ${sel} 不得压小 .feed 底部留白`);
    }
  }

  for (const sel of ['.cv.m .conv.conv-room .feed', '.cv.m .conv.conv-topic .feed']) {
    const mobileFeed = findRules('cv/m/conversation.css', 'phone', sel)[0]?.decls;
    const pb = bottomPaddingPx(mobileFeed?.padding);
    assert.ok(pb >= 48, `手机 ${sel} 底留白需 >= 48px，实际 ${mobileFeed?.padding}`);
  }
});

test('任意显隐状态组合推导：运行中上滚、未读、待答三类浮层组合可同时存在且有清晰上下分层', () => {
  const combos = [
    // 运行中未出轮次 + 滚底：仅 LivePill
    { running: true, ownHasRunningTurn: false, stage: 'none', liveCardSeen: false, askSeen: false, queueEditing: false, isLeadRoom: false, asking: false, expect: { jump: false, pill: true, askJump: false } },
    // 运行中有过程卡 + 上滚离场：to-latest + LivePill 同时入 .feed-dock
    { running: true, ownHasRunningTurn: true, stage: 'latest', liveCardSeen: false, askSeen: false, queueEditing: false, isLeadRoom: false, asking: false, expect: { jump: true, pill: true, askJump: false } },
    // 运行中未出轮次 + 房间有未读上滚：to-unread + LivePill 同时入 .feed-dock
    { running: true, ownHasRunningTurn: false, stage: 'unread', liveCardSeen: false, askSeen: false, queueEditing: false, isLeadRoom: true, asking: false, expect: { jump: true, pill: true, askJump: false } },
    // 专项负责人待答 + 未读 + 运行中上滚：顶部 ask-jump + 底部 to-unread + 底部 LivePill 三浮层共存
    { running: true, ownHasRunningTurn: false, stage: 'unread', liveCardSeen: false, askSeen: false, queueEditing: false, isLeadRoom: true, asking: true, expect: { jump: true, pill: true, askJump: true } },
    // 底部问题卡可见：隐藏跳转按钮与顶部 ask-jump，仅留 LivePill（若未出轮次）
    { running: true, ownHasRunningTurn: false, stage: 'latest', liveCardSeen: false, askSeen: true, queueEditing: false, isLeadRoom: true, asking: true, expect: { jump: false, pill: true, askJump: false } },
    // 排队编辑态：隐藏底部全部浮层
    { running: true, ownHasRunningTurn: false, stage: 'latest', liveCardSeen: false, askSeen: false, queueEditing: true, isLeadRoom: false, asking: false, expect: { jump: false, pill: false, askJump: false } },
  ];

  for (const c of combos) {
    const pill = !c.queueEditing && c.running && F.shouldShowLivePill({
      hasRunningTurn: c.ownHasRunningTurn,
      stage: c.stage,
      liveCardVisible: c.liveCardSeen,
    });
    const jump = !c.askSeen && !c.queueEditing && (c.stage === 'unread' || c.stage === 'latest');
    const askJump = F.shouldShowAskJump({
      isLeadRoom: c.isLeadRoom,
      hasAsking: c.asking,
      hold: false,
      mounted: c.asking,
      questionVisible: c.askSeen,
    });
    assert.deepEqual({ jump, pill, askJump }, c.expect);
  }
});
