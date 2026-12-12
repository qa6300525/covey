// 手机消息大厅（/lobby）标签点击可靠性与上下滚动流畅度回归测试：
// 覆盖保活页解冻中断、弹层退场遮挡、inert/遮罩残留、操作抽屉首点自关、筛选栏触控防截断、
// 虚拟列表去 content-visibility 跳动、O(P+T) 大厅构建、计数缓存、平台浮标局部监听与滚动监听降载。
// 跑：npm run test:mobile-lobby-feel
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as mobileLobby from '../client/src/cv/mobileLobby.ts';
import { dayKey, hhmm, mmdd, shortWhen } from '../client/src/cv/format.ts';
import { badgeIn } from '../client/src/cv/platformBadge.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

function cssDecls(rel, selector) {
  const out = {};
  postcss.parse(read(rel)).walkRules((r) => {
    if (r.selectors.some((s) => s.replace(/\s+/gu, ' ').trim() === selector)) {
      r.walkDecls((d) => {
        out[d.prop] = d.value;
      });
    }
  });
  return out;
}

test('保活池活跃页地址变更立即同步解冻，且 active/liveState 不因漏依赖死锁', () => {
  const ka = read('lib/keepAlive.tsx');
  assert.match(
    ka,
    /const locKey: string = `\$\{location\.pathname\}\$\{location\.search\}\$\{location\.hash\}`;/u,
    'Pane 须跟踪地址键以识别冻结窗口内的筛选或参数点击',
  );
  assert.match(
    ka,
    /if \(active && !liveState && lastLiveLocRef\.current !== null && lastLiveLocRef\.current !== locKey\)/u,
    '保活页露出尚未解冻时若地址改变，须同步解冻放行新 location，不让 FreezeGate 丢掉点击',
  );
  assert.match(
    ka,
    /\}, \[active, liveState\]\);/u,
    '两帧解冻 effect 须监听 liveState，防止快速往返切页时停留在冻结态',
  );
});

test('弹层退场不拦截点击、Select 默认不模态、ConfigBar/SessionChip/ImLightbox 接入失活释放且操作抽屉首点不自关', () => {
  // 1. 底部/右侧抽屉退场期立即穿透点击，不拦底栏
  const drawerEnd = cssDecls('components/ui/ui.css', '.ui-drawer[data-ending-style]');
  assert.equal(drawerEnd['pointer-events'], 'none', '.ui-drawer 退场期必须 pointer-events: none');

  // 2. Dialog 与 Popover（含 Menu/Select）退场期穿透点击
  const dialog = read('components/ui/dialog.tsx');
  const endPointerMatches = dialog.match(/data-ending-style:pointer-events-none/gu) ?? [];
  assert.ok(endPointerMatches.length >= 4, 'DialogContent 与 DialogFullscreenContent 的 Backdrop 与 Popup 都须在退场期穿透点击');
  const popover = read('components/ui/popover.tsx');
  assert.match(popover, /data-ending-style:pointer-events-none/u, 'floatingPopup 退场期须穿透点击');

  // 3. Select 默认不模态，避免透明全屏罩吃掉首次外部点击
  const select = read('components/ui/select.tsx');
  assert.match(select, /modal = false/u, 'Select 须默认 modal = false');
  assert.match(select, /modal=\{modal\}/u, 'Select 须将 modal 传给 BaseSelect.Root');

  // 4. 三个用 useBackgroundInert + createPortal 的弹层全部绑定 usePaneActive，切回大厅绝不残留 inert 与遮罩
  for (const rel of ['cv/ConfigBar.tsx', 'cv/SessionChip.tsx', 'cv/ImLightbox.tsx']) {
    const src = read(rel);
    assert.match(src, /usePaneActive/u, `${rel} 须接入 usePaneActive，保活隐藏时释放背景 inert 与遮罩`);
  }
  assert.match(read('cv/ConfigBar.tsx'), /useBackgroundInert\(open && sheet && paneActive\)/u);
  assert.match(read('cv/SessionChip.tsx'), /useBackgroundInert\(open && !desktop && paneActive\)/u);
  assert.match(read('cv/ImLightbox.tsx'), /useBackgroundInert\(paneActive\)/u);

  // 5. PhoneActionSheet 首次懒加载挂载时不得把刚打开的菜单自关，且受控保持 Sheet 挂载
  const pas = read('cv/m/PhoneActionSheet.tsx');
  assert.match(pas, /prevPathRef/u, 'PhoneActionSheet 仅在路径真正变化时关闭，初次懒加载挂载不得自关');
  assert.doesNotMatch(pas, /if \(!target\) return null;/u, 'PhoneActionSheet 须保持受控 open={Boolean(target)}，避免带 open=true 直接卸载');
  assert.match(pas, /open=\{Boolean\(target\)\}/u);

  // 6. ProjectAvatarPicker 手机端保持 Sheet 受控关闭
  const pap = read('cv/ProjectAvatarPicker.tsx');
  assert.match(pap, /lastTargetRef/u, 'ProjectAvatarPicker 手机端关闭时须保留最近目标让 Sheet 正常走完退场');
});

test('手机筛选栏与底栏触控热区、层级与紧凑排版防右端裁切误触', () => {
  const row = cssDecls('cv/m/mobile-v4.css', '.cv.m .m-filter-row');
  assert.equal(row.position, 'relative');
  assert.equal(row['z-index'], 'var(--z-sticky)');
  assert.equal(row['overscroll-behavior-x'], 'contain');
  assert.equal(row['touch-action'], 'manipulation');
  assert.equal(row.gap, '4px');

  const chip = cssDecls('cv/m/mobile-v4.css', '.cv.m .m-flt');
  assert.equal(chip['min-height'], 'var(--hit)');
  assert.equal(chip['font-size'], '13px');
  assert.equal(chip.padding, '0 10px');
  assert.equal(chip['touch-action'], 'manipulation');

  const tab = cssDecls('cv/m/mobile-v4.css', '.cv.m .m-tab');
  assert.equal(tab['touch-action'], 'manipulation');
});

test('大厅长列表去掉 content-visibility 改用 VirtualRows、头像懒解码、行按格式化时间 memo', () => {
  const histCard = cssDecls('cv/m/lobby-history.css', '.cv.m .m-feed-card');
  assert.notEqual(histCard['content-visibility'], 'auto', '不得对 .m-feed-card 使用 content-visibility: auto（WebKit 下估算偏差会导致滚动跳动）');

  const cardStyle = cssDecls('cv/m/mobile-v4.css', '.cv.m .m-feed-card');
  assert.equal(cardStyle['box-shadow'], 'var(--ui-shadow-btn)', '列表卡片使用轻投影替代多层大模糊阴影，降低滚动光栅化开销');

  const virtual = read('lib/virtual.tsx');
  assert.match(virtual, /gap\?: number;/u, 'VirtualRows 须支持 gap 参数以对齐卡片间距');
  assert.match(virtual, /gap,/u);

  const lobby = read('cv/MobileLobbyPage.tsx');
  assert.match(lobby, /<VirtualRows\b/u, 'MobileLobbyPage 长列表须接入 VirtualRows');
  assert.match(lobby, /<RoleAvatar name=\{item\.avatar\} size=\{40\} lazy \/>/u, '大厅行头像须启用 lazy（含 decoding="async"）');
  assert.match(lobby, /timeText=\{(?:item|entry\.item)\.at \? shortWhen\((?:item|entry\.item)\.at, now\) : ''\}/u, 'FeedRow 按格式化后的 timeText 传参，30 秒时钟不击穿全表 memo');
  assert.doesNotMatch(lobby, /useAllRowsShown/u, '虚拟化后不再全量挂载几百张 DOM 卡片');
  assert.match(lobby, /items=\{allEntries\}/u, '「全部」视图头部专项、历史专项条与普通话题合入同一 VirtualRows');
});

test('滚动帧全局监听降载：平台浮标不监听 .cv 子树、ScrollMemory 被动缓存、键盘清零短路、插件缓存跳过重复写', () => {
  const pb = read('cv/platformBadge.ts');
  assert.doesNotMatch(pb, /badgeObserver\.observe\(root, \{ childList: true, subtree: true \}\)/u, '不得对 #root 开启全树 subtree MutationObserver');
  assert.match(pb, /subtree: false/u, '平台浮标监听只看 #root 直接子节点与非 .cv 宿主节点');

  // badgeIn 在有真实 children 且仅非 .cv 节点下存在浮标时仍能准确识别
  const nonCvHost = {
    classList: { contains: () => false },
    matches: () => false,
    querySelector: (sel) => (sel.includes('-watermark') ? {} : null),
  };
  const cvEl = {
    classList: { contains: (c) => c === 'cv' },
    matches: () => false,
    querySelector: () => {
      throw new Error('不应扫描 .cv 子树');
    },
  };
  assert.equal(badgeIn({ children: [cvEl, nonCvHost] }), true);
  assert.equal(badgeIn({ children: [cvEl] }), false);

  const shell = read('cv/Shell.tsx');
  assert.match(shell, /addEventListener\('scroll', on, \{ capture: true, passive: true \}\)/u, 'useScrollMemory 须声明 passive: true');
  assert.match(shell, /WeakMap<HTMLElement/u, 'useScrollMemory 须缓存元素查询结果');

  const pm = read('cv/pageMotion.ts');
  assert.match(pm, /if \(!hadInline && !isKeyboardOpen\(\)\) return;/u, '键盘未打开时 clear() 须短路，避免每次视口滚动反复改 DOM');

  const plugins = read('hooks/use-plugins.ts');
  assert.match(plugins, /lastSerialized/u, '插件清单未变化时跳过重复 localStorage.setItem');
});

test('mobileLobby 纯函数：行高估算准确、计数同快照复用缓存、50 专项 + 500 话题 O(P+T) 快速构建', () => {
  assert.equal(typeof mobileLobby.estimateLobbyRowHeight, 'function', '须导出 estimateLobbyRowHeight 供 VirtualRows 估算行高');
  assert.equal(mobileLobby.estimateLobbyRowHeight({ name: '管家' }), 70);
  assert.equal(mobileLobby.estimateLobbyRowHeight({ name: '这是一条非常长的移动端消息大厅会话标题在三百九十宽屏幕上肯定会折成两行显示' }), 88);
  const sampleNow = 1_790_000_000;
  assert.equal(mobileLobby.estimateLobbyRowHeight({ name: 'demo-app 演示专项 31', at: sampleNow - 60 }, sampleNow), 70);
  assert.equal(mobileLobby.estimateLobbyRowHeight({ name: 'demo-app 演示专项 31', at: sampleNow - 86400 * 3 }, sampleNow), 88);

  const now = 1_790_000_000;
  const projects = Array.from({ length: 50 }, (_, i) => ({
    key: `p-${i}`,
    title: `专项 ${i}`,
    status: i < 15 ? '进行中' : '做完',
    avatar: 'fox',
    updated_at: now - i * 100,
    lead_topic_key: `lead-${i}`,
    goal: `目标 ${i}`,
  }));
  const leads = projects.map((p, i) => ({
    key: `lead-${i}`,
    kind: 'lead',
    number: null,
    project_key: p.key,
    title: `${p.title} · 负责人`,
    tone: i < 3 ? 'running' : 'done',
    state: i < 3 ? '在做' : '做完',
    updated_at: now - i * 90,
    latest: `负责人最新摘要 ${i}`,
  }));
  const topics = Array.from({ length: 500 }, (_, i) => ({
    key: `t-${i}`,
    kind: 'topic',
    number: 2000 - i,
    project_key: i < 350 ? `p-${i % 50}` : undefined,
    title: `话题标题 #${i}：检查构建与运行状态`,
    tone: i < 5 ? 'waiting' : i < 15 ? 'running' : i < 30 ? 'result' : 'done',
    state: i < 5 ? '等你' : i < 15 ? '在做' : '做完',
    board: i >= 15 && i < 30 ? 'result' : undefined,
    unseen: i >= 15 && i < 30,
    updated_at: now - i * 30,
    latest: `最新进展：正在执行第 ${i} 项回归校验 **正常** \`ok\``,
  }));
  const snap = {
    synced_at: new Date(now * 1000).toISOString(),
    butler_key: 'butler-1',
    projects,
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: now - 10, latest: '在听' },
      ...leads,
      ...topics,
    ],
    questions: Array.from({ length: 5 }, (_, i) => ({
      key: `q-${i}`,
      topic_key: `t-${i}`,
      token: `tok-${i}`,
      state: 'open',
      questions: [{ id: 'a', question: '确认？' }],
    })),
  };

  // 同快照同参数两次调用 computeMobileBoardCounts 命中缓存返回同一引用
  const c1 = mobileLobby.computeMobileBoardCounts(snap, now, true, null);
  const c2 = mobileLobby.computeMobileBoardCounts(snap, now, true, null);
  assert.equal(c1, c2, 'TabBar 与 MobileLobbyPage 共享同快照计数结果，不重复扫全量话题');

  // 性能守卫：50 专项 + 500 话题的 buildMobileLobby 多次平均耗时保持在低毫秒级
  const t0 = performance.now();
  let view;
  for (let k = 0; k < 5; k += 1) {
    view = mobileLobby.buildMobileLobby(snap, now, true, 'all', undefined, null);
  }
  const avgMs = (performance.now() - t0) / 5;
  assert.equal(view.filterCounts.projects, 50);
  assert.equal(view.earlierProjects.length, 35);
  assert.equal(view.feed.filter((x) => x.kind === 'topic').length, 500);
  assert.ok(avgMs < 50, `50 专项 + 500 话题构建应足够快，实测 ${avgMs.toFixed(1)}ms`);

  // format.ts UTC+8 算术与 Intl Asia/Shanghai 逐值严格等价（跨零点、跨年、闰日）
  const intlDay = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });
  const intlHm = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  const intlMd = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' });
  const samples = [
    Date.UTC(2024, 1, 28, 16, 0, 0) / 1000, // 2024-02-29 00:00 上海闰日零点
    Date.UTC(2024, 1, 29, 15, 59, 0) / 1000, // 2024-02-29 23:59 上海
    Date.UTC(2026, 11, 31, 16, 5, 0) / 1000, // 2027-01-01 00:05 上海跨年
    Date.UTC(2026, 11, 11, 18, 22, 0) / 1000, // 2026-12-12 02:22 上海
  ];
  for (const s of samples) {
    const d = new Date(s * 1000);
    assert.equal(dayKey(s), intlDay.format(d));
    const hmParts = intlHm.formatToParts(d);
    const expHm = `${hmParts.find((x) => x.type === 'hour').value}:${hmParts.find((x) => x.type === 'minute').value}`;
    const mdParts = intlMd.formatToParts(d);
    const expMd = `${mdParts.find((x) => x.type === 'month').value}-${mdParts.find((x) => x.type === 'day').value}`;
    assert.equal(hhmm(s), expHm);
    assert.equal(mmdd(s), expMd);
    assert.equal(shortWhen(s, s + 30), expHm);
    assert.equal(shortWhen(s, s + 86400 * 2), `${expMd} ${expHm}`);
  }
});
