// 双端负责人头像选择器与灯箱无障碍纯逻辑 + 独立进层样式表契约单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/avatar-picker.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import {
  DESKTOP_PICKER_GRID_SIZE,
  DESKTOP_PICKER_PREVIEW_SIZE,
  DESKTOP_PICKER_TARGET_W,
  PHONE_PICKER_GRID_SIZE,
  PHONE_PICKER_PREVIEW_SIZE,
  avatarUsageMeta,
  filterAvatarGroups,
  isDialogCoveredByHigherModal,
  moveGridFocus,
  nextTrapFocusIndex,
  resolvePickerPreview,
  shortAvatarLabel,
  usedAvatarsByOthers,
} from '../client/src/cv/avatarPicker.ts';

const CV_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

test('shortAvatarLabel：提取分隔点后的简短梗名，无分隔点时保留全文', () => {
  assert.equal(shortAvatarLabel('This Is Fine · 一切正常'), '一切正常');
  assert.equal(shortAvatarLabel('几何同事 · 钴蓝'), '钴蓝');
  assert.equal(shortAvatarLabel('A · B · 最终名'), '最终名');
  assert.equal(shortAvatarLabel('地铁老人手机'), '地铁老人手机');
  assert.equal(shortAvatarLabel('  前排吃瓜  '), '前排吃瓜');
  assert.equal(shortAvatarLabel(''), '');
});

test('usedAvatarsByOthers 与 avatarUsageMeta：准确区分当前头像、进行中占用与空闲可用，超出两项显式标数量', () => {
  const projects = [
    { key: 'p-self', title: 'Covey产品体验优化', avatar: 'meme-bongo-cat', status: '在做' },
    { key: 'p-a', title: 'RL实验分析', avatar: 'meme-this-is-fine', status: '在做' },
    { key: 'p-b', title: '推理部署', avatar: 'meme-this-is-fine', status: '等你' },
    { key: 'p-c', title: '慢查询治理', avatar: 'meme-this-is-fine', status: '停住了' },
    { key: 'p-done', title: '历史已做完', avatar: 'meme-red-pepe', status: '做完' },
    { key: 'p-fold', title: '历史已收起', avatar: 'meme-red-pepe', status: '收起' },
    { key: 'p-cancel', title: '历史已取消', avatar: 'meme-red-pepe', status: '已取消' },
    { key: 'p-shared', title: '共建专项', avatar: 'meme-bongo-cat', status: '在做' },
  ];

  const used = usedAvatarsByOthers(projects, 'p-self');
  assert.deepEqual(used.get('meme-this-is-fine'), ['RL实验分析', '推理部署', '慢查询治理']);
  assert.equal(used.has('meme-red-pepe'), false, '已做完/收起/取消的专项不计入在用');
  assert.deepEqual(used.get('meme-bongo-cat'), ['共建专项']);

  const curMeta = avatarUsageMeta('meme-bongo-cat', 'meme-bongo-cat', used);
  assert.equal(curMeta.kind, 'current');
  assert.equal(curMeta.badge, '当前头像');
  assert.match(curMeta.detail, /共建专项/u);

  const curAlone = avatarUsageMeta('meme-bongo-cat', 'meme-bongo-cat', new Map());
  assert.equal(curAlone.kind, 'current');
  assert.equal(curAlone.detail, '本专项正在使用');

  const usedMeta = avatarUsageMeta('meme-this-is-fine', 'meme-bongo-cat', used);
  assert.equal(usedMeta.kind, 'used');
  assert.equal(usedMeta.badge, '在用');
  assert.match(usedMeta.detail, /在做的专项「RL实验分析」、「推理部署」等 3 个专项正在用/u, '超过 2 个专项占用须显式标注总数');

  const freeMeta = avatarUsageMeta('meme-red-pepe', 'meme-bongo-cat', used);
  assert.equal(freeMeta.kind, 'free');
  assert.equal(freeMeta.badge, '空闲可用');
  assert.equal(freeMeta.detail, '目前没有其他在做的专项使用');
});

test('filterAvatarGroups 与 resolvePickerPreview：分组筛选跳过空组，预览项按悬停/聚焦→当前→首项回退', () => {
  const groups = [
    { key: 'bot', title: '几何同事', items: ['bot-cobalt', 'bot-coral'] },
    { key: 'empty', title: '空组', items: [] },
    { key: 'meme', title: '流行热梗', items: ['meme-this-is-fine', 'meme-bongo-cat', 'meme-red-pepe'] },
  ];

  assert.deepEqual(filterAvatarGroups(groups, 'all').map((g) => g.key), ['bot', 'meme']);
  assert.deepEqual(filterAvatarGroups(groups, 'meme').map((g) => g.key), ['meme']);
  assert.deepEqual(filterAvatarGroups(groups, 'unknown').map((g) => g.key), ['bot', 'meme']);

  const memeItems = ['meme-this-is-fine', 'meme-bongo-cat', 'meme-red-pepe'];
  assert.equal(resolvePickerPreview(memeItems, 'meme-red-pepe', 'meme-bongo-cat'), 'meme-red-pepe');
  assert.equal(resolvePickerPreview(memeItems, 'bot-cobalt', 'meme-bongo-cat'), 'meme-bongo-cat', '悬停项不在当前分组时回退当前专项头像');
  assert.equal(resolvePickerPreview(memeItems, 'bot-cobalt', 'bot-coral'), 'meme-this-is-fine', '均不在当前分组时回退首项');
  assert.equal(resolvePickerPreview([], 'meme-red-pepe', 'meme-bongo-cat'), null);
});

test('moveGridFocus：按分组网格响应方向键与 Home/End，跨组上下移保持同列对齐不跳行', () => {
  const groups = [
    ['bot-cobalt', 'bot-coral', 'bot-emerald', 'bot-amber'],
    ['G-1', 'G-3', 'G-7', 'G-9', 'sea-octopus', 'sea-puffer', 'sea-sponge'],
    ['meme-chill-guy', 'meme-this-is-fine', 'meme-stonks', 'meme-red-pepe'],
  ];
  assert.equal(moveGridFocus(groups, 'bot-cobalt', 'ArrowRight', 4), 'bot-coral');
  assert.equal(moveGridFocus(groups, 'bot-cobalt', 'ArrowLeft', 4), 'bot-cobalt', '首项左移钳制在首项');
  assert.equal(moveGridFocus(groups, 'bot-amber', 'ArrowRight', 4), 'G-1', '右移跨组连续进下一组首项');
  assert.equal(moveGridFocus(groups, 'G-9', 'ArrowDown', 4), 'sea-sponge', '不满整行的末列下移钳制到本组末行末项，不跳组');
  assert.equal(moveGridFocus(groups, 'sea-octopus', 'ArrowDown', 4), 'meme-chill-guy', '跨组下移保持第 0 列对齐');
  assert.equal(moveGridFocus(groups, 'sea-puffer', 'ArrowDown', 4), 'meme-this-is-fine', '跨组下移保持第 1 列对齐');
  assert.equal(moveGridFocus(groups, 'meme-chill-guy', 'ArrowUp', 4), 'sea-octopus', '跨组上移回到上一组末行第 0 列');
  assert.equal(moveGridFocus(groups, 'meme-red-pepe', 'ArrowUp', 4), 'sea-sponge', '跨组上移遇短末行钳制到该行末项');
  assert.equal(moveGridFocus(groups, 'G-7', 'Home', 4), 'bot-cobalt');
  assert.equal(moveGridFocus(groups, 'G-7', 'End', 4), 'meme-red-pepe');
  assert.equal(moveGridFocus(groups, null, 'ArrowRight', 4), 'bot-cobalt');
  assert.equal(moveGridFocus(groups, 'G-7', 'Enter', 4), null, '非导航键返回 null');
  assert.equal(moveGridFocus([[]], 'G-7', 'ArrowDown', 4), null);
});

test('nextTrapFocusIndex：Tab 与 Shift+Tab 在模态弹层内无缝循环', () => {
  assert.equal(nextTrapFocusIndex(0, -1, false), -1);
  assert.equal(nextTrapFocusIndex(3, -1, false), 0, '焦点在容器本身时 Tab 进首项');
  assert.equal(nextTrapFocusIndex(3, -1, true), 2, '焦点在容器本身时 Shift+Tab 进末项');
  assert.equal(nextTrapFocusIndex(3, 0, true), 2, '首项 Shift+Tab 回环到末项');
  assert.equal(nextTrapFocusIndex(3, 2, false), 0, '末项 Tab 回环到首项');
  assert.equal(nextTrapFocusIndex(3, 1, false), 2);
  assert.equal(nextTrapFocusIndex(3, 1, true), 0);
});

test('isDialogCoveredByHigherModal：灯箱下方遇到 ⌘K（高层 z-index）判定被覆盖，隐藏高层不算覆盖', () => {
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  const prevNode = globalThis.Node;
  try {
    const mkEl = (zIndex, opts = {}) => ({
      hidden: Boolean(opts.hidden),
      inert: Boolean(opts.inert),
      parentElement: opts.parent ?? null,
      _z: zIndex,
      _display: opts.display ?? 'block',
      _visibility: opts.visibility ?? 'visible',
      _order: opts.order ?? 0,
      closest: () => null,
      contains: () => false,
      compareDocumentPosition(other) {
        return other._order > this._order ? 4 : 2;
      },
    });
    const body = { parentElement: null };
    const lbx = mkEl('70', { order: 1, parent: body });
    const qsScrim = mkEl('75', { order: 2, parent: body });
    const qsDialog = mkEl('auto', { order: 3, parent: qsScrim });
    const hiddenModal = mkEl('90', { order: 4, parent: body, hidden: true });
    const lowerModal = mkEl('50', { order: 0, parent: body });

    globalThis.Node = { DOCUMENT_POSITION_FOLLOWING: 4 };
    globalThis.document = { body, documentElement: body };
    globalThis.window = {
      getComputedStyle: (el) => ({ zIndex: el._z ?? 'auto', display: el._display ?? 'block', visibility: el._visibility ?? 'visible' }),
    };

    const docOnlyLower = { querySelectorAll: () => [lbx, lowerModal, hiddenModal] };
    assert.equal(isDialogCoveredByHigherModal(lbx, docOnlyLower), false, '更低层和隐藏模态框不应判定覆盖灯箱');

    const docWithQs = { querySelectorAll: () => [lbx, qsDialog] };
    assert.equal(isDialogCoveredByHigherModal(lbx, docWithQs), true, '⌘K 祖先层 z-index 75 > 灯箱 70 须判定覆盖');
    assert.equal(isDialogCoveredByHigherModal(qsDialog, docWithQs), false, '顶层 ⌘K 自身不被灯箱覆盖');
  } finally {
    globalThis.window = prevWin;
    globalThis.document = prevDoc;
    globalThis.Node = prevNode;
  }
});

test('尺寸刻度与 avatar-picker.css 契约：全量进 @layer、零裸色值、桌面大预览与手机 >= 44px 触控', () => {
  assert.ok(DESKTOP_PICKER_TARGET_W >= 600, '桌面选择器宽度应足够承载双栏大格与实时预览');
  assert.ok(DESKTOP_PICKER_GRID_SIZE >= 48, '桌面候选头像格至少 48px');
  assert.ok(DESKTOP_PICKER_PREVIEW_SIZE >= 144, '桌面高清预览头像至少 144px');
  assert.ok(PHONE_PICKER_GRID_SIZE >= 52, '手机宽敞大格头像至少 52px');
  assert.ok(PHONE_PICKER_PREVIEW_SIZE >= 88, '手机顶部预览头像至少 88px');

  const cssPath = path.join(CV_DIR, 'avatar-picker.css');
  assert.ok(fs.existsSync(cssPath), '必须存在独立分层样式表 cv/avatar-picker.css');
  const css = fs.readFileSync(cssPath, 'utf8');
  assert.doesNotMatch(css, /(?<![\w-])#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/u, 'avatar-picker.css 不得写裸十六进制色值');
  assert.match(css, /@container\s*\(/u, '桌面选择器须用 @container 适配窄分屏');

  const root = postcss.parse(css);
  const unlayered = [];
  const uiRules = new Map();
  const phoneRules = new Map();
  root.walkRules((rule) => {
    let layer = null;
    let inReduced = false;
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer') layer = p.params.trim();
      if (p.type === 'atrule' && p.name === 'media' && /prefers-reduced-motion/u.test(p.params)) inReduced = true;
    }
    if (!layer) {
      unlayered.push(rule.selector);
      return;
    }
    if (inReduced) return;
    const target = layer === 'ui' ? uiRules : layer === 'phone' ? phoneRules : null;
    if (!target) return;
    for (const sel of rule.selectors) {
      const k = sel.trim();
      const map = target.get(k) || {};
      rule.each((d) => {
        if (d.type === 'decl') map[d.prop.toLowerCase()] = d.value.trim();
      });
      target.set(k, map);
    }
  });
  assert.deepEqual(unlayered, [], 'avatar-picker.css 所有样式规则必须写在 @layer 内');
  assert.equal((uiRules.get('.cv .pj-av-check') || {}).background, 'var(--btn-bg)', '选中对勾底色须用高对比 --btn-bg（深色 AA 达标）');
  assert.equal((uiRules.get('.cv .pj-av-preview') || {})['min-height'], '0', '桌面预览栏须设 min-height: 0 配合独立竖滚防矮屏裁切');
  assert.equal((uiRules.get('.cv .pj-av-preview') || {})['overflow-y'], 'auto');
  assert.equal((uiRules.get('.cv .pj-av-m-grid') || {})['grid-template-columns'], 'repeat(3, minmax(0, 1fr))', '手机端采用 3 列宽敞大格');
  assert.equal((phoneRules.get('.cv.m .pj-av-tab') || {})['min-height'], 'var(--hit)', '手机分组切换热区至少 44px');
  assert.ok(
    Number.parseInt((phoneRules.get('.cv.m .pj-av-m-grid .pj-av-opt') || {})['min-height'] || '0', 10) >= 96,
    '手机头像大格高度远超 44px 触控下限',
  );

  assert.equal(fs.existsSync(path.join(CV_DIR, 'scheme1.css')), false, '旧 scheme1.css 已清退，由进层样式表接管');

  const roleAvatarSrc = fs.readFileSync(path.join(CV_DIR, 'RoleAvatar.tsx'), 'utf8');
  const pickerSrc = fs.readFileSync(path.join(CV_DIR, 'ProjectAvatarPicker.tsx'), 'utf8');
  assert.match(roleAvatarSrc, /loading=\{lazy \? 'lazy' : undefined\}/u, 'RoleAvatar 须支持 loading="lazy"');
  assert.match(pickerSrc, /PHONE_PICKER_GRID_SIZE\} zoom=\{false\} lazy/u, '手机头像网格须启用懒加载');
  assert.match(pickerSrc, /DESKTOP_PICKER_GRID_SIZE\} zoom=\{false\} lazy/u, '桌面头像网格须启用懒加载');
});
