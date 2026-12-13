// 点了就有反馈、主线程让路（T1081 灵敏度根治）：预取队列、导航去向、编号表、草稿、轻输入框的 @、接线。纯函数和小仓库，不起浏览器。
// 跑：npm run test:sensitivity
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { createPrefetchQueue } from '../client/src/lib/prefetchQueue.ts';
import { topicSig, syncTopicIndex, useTopicIndexStore } from '../client/src/lib/topicIndex.ts';
import * as N from '../client/src/lib/navIntent.ts';
import { fromLite, liteText, mentionsIn, mentionToken, plainMentions } from '../client/src/cv/mention.ts';
import { Lru } from '../client/src/lib/lru.ts';
import { isCompactSnap, markCompactSnap, subscribeCompactSnap } from '../client/src/lib/compactSnap.ts';
import {
  computeFeedStart,
  enterHold,
  hasDeepLink,
  hasOpenAsk,
  isLocateTerminal,
  isTopicPath,
  locateAction,
  olderBannerState,
  pickQuestion,
  shouldAutoLoadOlder,
  topicKeyOf,
  willWindowExpandStart,
} from '../client/src/cv/topicSlot.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机底栏、页头、共用的导航零件（T1171），接起来读 */
const SHELL = ['cv/Shell.tsx', 'cv/Sidebar.tsx', 'cv/TabBar.tsx', 'cv/Head.tsx', 'cv/shellNav.tsx'];
const shellSrc = () => SHELL.map(read).join('\n');
/** 数据钩子：use-workbench.ts 只是桶文件，代码分在这几个文件里（T1171），跨文件的计数读整组 */
const HOOKS = ['use-workbench', 'query-shared', 'use-snapshot', 'use-turns', 'use-prefetch', 'use-settings-data', 'use-project'];
const hooks = () => HOOKS.map((f) => read(`hooks/${f}.ts`)).join('\n');
/** 对话：Conversation.tsx 的滚动、末屏窗口、点名、停止和小组件分在这几个文件里（T1171） */
const CONV = ['cv/Conversation.tsx', 'cv/ConvBits.tsx', 'cv/useFeedScroll.ts', 'cv/useFeedWindow.ts', 'cv/useConvRoute.tsx', 'cv/useConvStop.ts'];
const convAll = () => CONV.map(read).join('\n');
const tick = () => new Promise((r) => setTimeout(r, 0));

test('预取队列：同时最多 2 个在路上，其余排队；同一个 key 不重复加；取消时只留要去的那个', async () => {
  const q = createPrefetchQueue(2);
  const started = [];
  const aborted = [];
  const done = {};
  const job = (key) => ({
    key,
    run: (signal) => {
      started.push(key);
      signal.addEventListener('abort', () => aborted.push(key));
      return new Promise((r) => { done[key] = r; });
    },
  });
  for (const k of ['a', 'b', 'c', 'd']) q.add(job(k));
  q.add(job('a'));
  assert.deepEqual(started, ['a', 'b']);
  assert.deepEqual(q.size(), { waiting: 2, running: 2 });
  done.a();
  await tick();
  await tick();
  assert.deepEqual(started, ['a', 'b', 'c'], '一个回来了，排着的接上');
  q.abort('c');
  assert.deepEqual(aborted, ['b'], '在路上的除了要去的都取消');
  assert.deepEqual(q.size(), { waiting: 0, running: 1 });
  assert.equal(q.has('c'), true);
  assert.equal(q.has('d'), false, '排着的取消了');
});

test('编号表：只认普通话题的“编号:key”；签名不变不换表（Markdown 不重画），新编号出现才换', () => {
  const t = (key, number, kind = 'topic') => ({ key, number, kind });
  const a = [t('x', 2), t('y', 1), t('m', null), t('b', 9, 'butler')];
  assert.equal(topicSig(a).sig, '1:y,2:x');
  syncTopicIndex(a);
  const first = useTopicIndexStore.getState();
  assert.equal(first.byNumber.get(2), 'x');
  syncTopicIndex([t('y', 1), t('x', 2)]);
  assert.equal(useTopicIndexStore.getState(), first, '顺序变了、对象换了，签名一样：同一张表');
  syncTopicIndex([t('y', 1), t('x', 2), t('z', 3)]);
  assert.notEqual(useTopicIndexStore.getState(), first);
  assert.equal(useTopicIndexStore.getState().byNumber.get(3), 'z');
});

test('导航去向：按下就记下去哪（被点的那项马上亮），点了确认，到了或去了别处清掉；手指滑走（在滚）清掉', () => {
  const seen = [];
  const off = N.onIntent((to) => seen.push(to));
  N.intendDown('/butler?x=1');
  assert.deepEqual([N.useNavIntentStore.getState().to, N.useNavIntentStore.getState().phase], ['/butler', 'down']);
  N.settleIntent('/');
  assert.equal(N.useNavIntentStore.getState().to, '/butler', '还没点，路由没变：不清');
  N.intendGo('/butler');
  assert.deepEqual(seen, ['/butler'], '点了才通知（预取让路）');
  N.settleIntent('/butler');
  assert.equal(N.useNavIntentStore.getState().to, null);
  const p = N.intentProps('/topics/a');
  p.onPointerDown({ button: 0 });
  assert.equal(N.useNavIntentStore.getState().to, '/topics/a');
  p.onPointerCancel();
  assert.equal(N.useNavIntentStore.getState().to, null, '手指滑走是在滚动，不是点');
  p.onPointerDown({ button: 0 });
  p.onClick({ metaKey: true });
  assert.equal(N.useNavIntentStore.getState().to, null, '⌘ 点是新标签页打开，这一页不动');
  p.onPointerDown({ button: 2 });
  assert.equal(N.useNavIntentStore.getState().to, null, '右键不算');
  off();
  N.clearIntent();
});

test('轻输入框的 @：草稿里的记号显示成“@名字”，改过的字认得的“@名字”换回记号；删掉一个字就不再是胶囊；长名字先认', () => {
  const md = `看看 ${mentionToken('k586', 'T586')} 和 ${mentionToken('kb', '管家')} 怎么说`;
  const shown = liteText(md);
  assert.equal(shown, '看看 @T586 和 @管家 怎么说');
  assert.equal(shown, plainMentions(md));
  const known = mentionsIn(md);
  assert.equal(fromLite(shown, known), md, '原样往返');
  assert.equal(fromLite(`${shown}，再问 @T586`, known), `${md}，再问 ${mentionToken('k586', 'T586')}`, '又打了一次同一位');
  assert.equal(mentionsIn(fromLite('看看 @T58 和 @管家 怎么说', known)).map((m) => m.key).join(','), 'kb', '删掉一个字：移出这一位');
  assert.equal(mentionsIn(fromLite('@T5867 你好', known)).length, 0, '后面紧跟数字的不是它');
  const two = [{ key: 'a', label: 'T58' }, { key: 'b', label: 'T586' }];
  assert.equal(mentionsIn(fromLite('@T586 好', two))[0].key, 'b', '长名字先认');
  assert.equal(fromLite('`@T586` 代码里不动', two), '`@T586` 代码里不动');
});

test('Markdown 渲染缓存：LRU 读到的挪到最后，超了从最旧的删', () => {
  const l = new Lru(2);
  l.set('a', 1);
  l.set('b', 2);
  assert.equal(l.get('a'), 1);
  l.set('c', 3);
  assert.equal(l.get('b'), undefined, 'b 最久没用');
  assert.equal(l.get('a'), 1);
  assert.equal(l.size, 2);
});

test('接线：Markdown 不订阅快照；同步时刻、游标不进快照缓存；导航不走过渡；保活池、虚拟列表、按需分包、触屏不预取', () => {
  const md = read('cv/Md.tsx');
  assert.doesNotMatch(md, /useTopicByNumber|useSnapshot/u, 'Md 读编号表小仓库，不订阅整份快照');
  assert.match(md, /const cache = new Lru<string, Cached>\(MD_CACHE\);/u);
  const wb = hooks();
  assert.match(wb, /return \{ \.\.\.data, synced_at: null \};/u, '快照缓存里不放同步时刻');
  // 游标挂在落进缓存的那份数据对象上（取回来的结果被撤回时游标不前进，结构共享沿用旧对象时游标跟过去）
  assert.match(wb, /mergeTurnsInc\(/u, '话题增量合并');
  assert.match(wb, /return withCursor\(merged, res\.cursor \?\? null\);/u, '轮次游标不进缓存的数据');
  assert.match(wb, /mergeRoomInc\(/u, '大厅增量合并');
  assert.match(wb, /return withCursor\(merged, res\.cursor \?\? after\);/u, '大厅游标不进缓存的数据');
  assert.equal((wb.match(/structuralSharing: keepCursor/gu) ?? []).length, 3, '话题、大厅、预取都让游标跟着进缓存的对象走');
  assert.doesNotMatch(wb, /turnsCursor|roomCursor/u);
  // 三路分房请求统一带上 scope/project/role/unreadOnly，桌面用 ROOM_FIRST、手机保持 ROOM_FIRST_PHONE 轻量
  assert.match(wb, /const roomLimit: number = phone \? ROOM_FIRST_PHONE : ROOM_FIRST;/u);
  assert.match(wb, /\{ limit: roomLimit, intent: 'user', \.\.\.baseOpts \}/u, '分房首屏按端取最近一段（K3）');
  assert.match(wb, /limit: o\.limit \?\? TURNS_FIRST/u, '话题首屏只取最近一段（K2）');
  for (const f of ['index.tsx', 'selfhost/main.tsx']) assert.match(read(f), /useTransitions=\{false\}/u, f);
  const shell = shellSrc();
  assert.match(shell, /<KeepAlivePool[\s\S]*?specs=\{desktop \? KEEP_DESKTOP : KEEP_PHONE\}[\s\S]*?dynamic=\{dynamicKeep\}[\s\S]*?location=\{loc\}[\s\S]*?how=\{how\}[\s\S]*?fallback=\{<Outlet \/>\}[\s\S]*?\/>/u);
  assert.match(shell, /<NavProgress \/>/u);
  assert.match(read('cv/TopicsPage.tsx'), /<VirtualRows/u);
  assert.match(read('lib/virtual.tsx'), /useVirtualizer/u);
  // T1222：滚动区的 ref 挂在父元素上，比子组件的 layout effect 晚挂；只在挂上时的 layout effect 里量列表位置会一直是 0，
  // 手机话题页滚下去顶上一大片空白。挂上后要在 passive effect 里再量，每次提交后也量（上面的组随数据变高变矮）
  const vr = read('lib/virtual.tsx');
  assert.match(vr, /useEffect\(watch, \[\]\)/u, '挂上后父元素 ref 已就位时再量列表位置');
  assert.doesNotMatch(vr, /useLayoutEffect\(watch\);/u, '不得用无依赖 useLayoutEffect(watch) 在每次滚动重绘强测布局');
  assert.match(vr, /MutationObserver/u, '滚动区顶层增删组由直接子元素 MutationObserver 接管重测');
  assert.doesNotMatch(vr, /\}, \[scroller\]\);/u, '只按 scroller 这个 ref 对象重跑的 effect 第一次拿到的是 null');
  // 保活页隐藏态用 display:none + inert 彻底退出布局流与无障碍命中树，保留冻结挡板与两帧解冻
  const ka = read('lib/keepAlive.tsx');
  assert.doesNotMatch(ka, /<Activity/u);
  assert.match(ka, /className=\{active \? 'kp' : 'kp kp-off'\}/u);
  assert.match(ka, /inert=\{!active \|\| undefined\}/u, '隐藏态挂 inert 阻止焦点和无障碍穿透');
  assert.match(ka, /<FreezeGate open=\{live\}>/u);
  assert.match(ka, /requestAnimationFrame\(\(\) => startTransition\(\(\) => setLive\(true\)\)\)/u, '露出来下一帧才解冻');
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /const needOwnTurns: boolean = ownTurnsNeeded\(\{/u, '纯管家与全部动态不双发单话题 turns，专项负责人仅在有题、在交回答或题能撤销时按需拉取');
  assert.match(conv, /useTurns\(topicKey, needOwnTurns \|\| \(!!room\?\.lead && !leadProbed\)\)/u, 'Conversation 按 needOwnTurns 门控单话题 turns 拉取，负责人页挂载另拉一次');
  assert.doesNotMatch(conv, /useState<\{ key: string; text: string \}>/u, '草稿不在对话组件的 state 里');
  assert.match(conv, /<PendingList /u);
  assert.match(conv, /<QuestionSlot /u);
  assert.match(read('cv/Composer.tsx'), /afterSend\(\(\) => addPending\(/u, '发话先发请求，下一个任务再画气泡');
  assert.match(read('cv/Question.tsx'), /afterSend\(/u, '答题先发请求');
  for (const f of [...SHELL, 'cv/Board.tsx', 'cv/TopicsPage.tsx', 'cv/Search.tsx']) {
    assert.doesNotMatch(read(f), /onTouchStart=\{[^}]*prefetchTurns/u, `${f}：手机滑过列表不预取`);
  }
  assert.match(read('cv/pages.tsx'), /export const ButlerPage = page\(\(\) => import\('\.\/ButlerPage'\)\);/u, '各页按需加载');
  assert.match(read('cv/Composer.tsx'), /const RichLazy = React\.lazy/u, '编辑器按需加载');
  for (const f of CONV) assert.doesNotMatch(read(f), /from '\.\/MentionNode'/u, `${f}：对话页不静态引入 TipTap`);
});

test('保活冻结挡板（T1081 二期）：没放开时父组件重画一律挡住；藏着的页取数、计时据 usePaneActive 停', async () => {
  const src = read('lib/keepAlive.tsx');
  assert.match(src, /export const frozen = \(_prev: \{ open: boolean \}, next: \{ open: boolean \}\): boolean => !next\.open;/u);
  const frozen = (_p, n) => !n.open; // 同上（.tsx 不能直接在 node 里导入）
  assert.equal(frozen({ open: true }, { open: false }), true, '藏起来：挡住重画');
  assert.equal(frozen({ open: false }, { open: false }), true);
  assert.equal(frozen({ open: false }, { open: true }), false, '解冻那一下放进去');
  const wb = hooks();
  assert.match(wb, /enabled: enabled && !!key && live,/u, '话题轮次藏着时不轮询');
  assert.match(wb, /enabled: enabled && live,/u, '大厅藏着时不轮询');
  assert.match(wb, /\.\.\.quietWhenHidden\(live\),/u, '快照藏着时不收通知');
  assert.match(wb, /const AUX = \{ staleTime: 30_000, refetchOnWindowFocus: false \} as const;/u);
  assert.equal((wb.match(/\.\.\.useAux\(\)/gu) ?? []).length, 6, '设置、整理、记忆索引、版本、额度、周期任务都 30 秒新鲜');
  assert.match(read('cv/ui.tsx'), /if \(!live\) return undefined;/u, '计时藏着时停');
  const css = read('cv/base-shell.css');
  assert.match(css, /\.cv\s+\.kp\.kp-off\s*\{\s*display:\s*none;/u);
  assert.doesNotMatch(css, /\.kp-off \*/u, '不用通配符停动画（切页时整页重算样式）');
});

test('保活藏起的话题页不留“进度与产物”：桌面并入唯一右侧双页签栏，手机弹层失活即关、回来不自己弹', () => {
  const tp = read('cv/TopicPage.tsx');
  assert.match(tp, /const paneActive: boolean = usePaneActive\(\);/u);
  assert.match(tp, /toggleGlobalRightRail\(/u, '桌面端进度与产物合入唯一右侧双页签栏 GlobalNoteRail');
  assert.doesNotMatch(tp, /createPortal\(/u, '桌面端不再另挂独立 body portal 抽屉');
  assert.match(tp, /<Sheet open=\{drawerOpen && paneActive\}/u, '手机的进度弹层同样只在露着时打开');
  assert.match(tp, /useEffect\(\(\) => \{\n\s*if \(!paneActive\) setDrawerOpen\(false\);\n\s*\}, \[paneActive\]\);/u, '切走时把打开状态复位，切回来不再自己弹出');
  assert.match(tp, /if \(seenKey !== key\) \{[^}]*setDrawerOpen\(!desktop && hasRailParam\);\n\s*\}/u, '同一个页面实例换了话题（手机）：上一个话题的抽屉不带过来');
});

test('二期接线：专项详情补齐 compact=1；主题走 switchTheme 防闪烁且不经外壳重画；编辑器第一次点进才挂；去掉毛玻璃和常驻动画', () => {
  const wb = read('hooks/use-project.ts');
  assert.match(wb, /const compact: boolean = useCompactSnap\(\);\n {2}const live: boolean = usePaneActive\(\);\n {2}return useQuery<ProjectDetailResponse>\(\{ queryKey: projectKey\(key\), queryFn: \(\) => fetchProject\(key\), enabled: enabled && live && !!key && compact,/u, '精简快照时进专项页取 /api/projects/:key；订阅精简标记且保活隐藏时暂停');
  assert.match(read('cv/ProjectBriefOne.tsx'), /const \{ p: full, loading: fullLoading \} = useProjectFull\(p\);/u);
  assert.match(read('cv/ProjectBriefOne.tsx'), /文件载入中…/u, '加载中不误闪“还没有文件”');
  assert.match(read('cv/ProjectBriefOne.tsx'), /p\.library_count \?\? p\.library\?\.length \?\? 0/u);
  assert.match(read('cv/ProjectBriefOne.tsx'), /p\.memory_count \?\? p\.memory\?\.length \?\? 0/u);
  const store = read('cv/store.ts');
  assert.match(store, /switchTheme\(\(\) => \{/u, '切主题走 switchTheme 单帧防闪烁');
  assert.match(store, /document\.querySelectorAll\('\.cv'\)\.forEach\(\(el: Element\) => el\.classList\.toggle\('light', v\)\)/u);
  assert.match(store, /el\.classList\.toggle\('light', v\)\);\n {6}applyChrome\(v\);/u, '顶栏配色同一下换（分到两帧后整页要再重算、重画一遍）');
  assert.doesNotMatch(store, /getAnimations/u, '不把过渡逐个走完（会拖慢下一下点击）');
  const shell = shellSrc();
  assert.doesNotMatch(shell, /useUi\(\)|noTr|no-tr/u, '外壳不订阅主题，也没有 .no-tr');
  assert.doesNotMatch(read('cv/base-shell.css'), /no-tr/u);
  assert.match(shell, /\$\{booting \? ' cv-boot' : ''\}/u, '冷启静默期');
  const comp = read('cv/Composer.tsx');
  assert.doesNotMatch(comp, /whenIdle\(\(\) => \{\s*if \(document\.activeElement/u, '不再空闲时自动挂编辑器');
  assert.match(comp, /onFocus=\{boxMode === 'lite' && wantRich \? upgradeNow : undefined\}/u);
  for (const f of ['cv/base-shell.css', 'cv/desktop-v4.css', 'cv/board-v4.css', 'cv/chat-v4.css']) {
    assert.doesNotMatch(read(f), /backdrop-filter:\s*blur\(12px\)/u, f);
  }
  assert.doesNotMatch(read('cv/desktop-v4.css'), /\.sync\s*\{[^}]*animation/u);
  assert.match(read('cv/Board.tsx'), /\{\.\.\.intentButton\(where, open\)\}>去回答</u);
});

test('常驻转圈用长周期：一周期 120 秒转 100 圈（看上去仍 1.2 秒一圈），不再每 1.2 秒回主线程派一次周期事件', () => {
  for (const f of ['cv/base-shell.css', 'cv/desktop-v4.css', 'cv/board-v4.css', 'cv/chat-v4.css', 'cv/m/mobile-v4.css', 'cv/session.css']) {
    assert.doesNotMatch(read(f), /animation:\s*(?:sx-)?spin\s+1\.2s\s+linear\s+infinite/u, f);
  }
  const baseCss = read('cv/base-shell.css');
  assert.match(baseCss, /@keyframes spin-l\s*\{\s*to\s*\{\s*transform:\s*rotate\(36000deg\);\s*\}\s*\}/u);
  assert.match(baseCss, /animation:\s*spin-l 120s linear infinite/u);
});

test('精简快照标记可订阅（T1089 回归 A）：冷启时页面先挂上、标记后置位，订阅的组件马上收到通知去取专项详情；只通知一次；退订后不再收到', () => {
  assert.equal(isCompactSnap(), false, '还没取到快照');
  let n = 0;
  let seen = null;
  const off = subscribeCompactSnap(() => {
    n += 1;
    seen = isCompactSnap();
  });
  markCompactSnap();
  assert.equal(n, 1, '置位时通知');
  assert.equal(seen, true, '通知时已经是 true（useSyncExternalStore 读到新值、重画、enabled 变真）');
  markCompactSnap();
  assert.equal(n, 1, '已经置位：不再通知（首份线上快照和本地缓存一样时也不白重画）');
  off();
  assert.equal(isCompactSnap(), true);
  const wb = hooks();
  assert.match(wb, /export const useCompactSnap = \(\): boolean => useSyncExternalStore\(subscribeCompactSnap, isCompactSnap, isCompactSnap\);/u);
  assert.doesNotMatch(wb, /let compactSnap\b/u, '不再有不可订阅的模块变量');
  assert.match(shellSrc(), /window\.setTimeout\(end, bootQuietLeft\(fetched, bootAt\.current, Date\.now\(\)\)\)/u, '冷启静默期最多 3 秒（离线冷启兜底）');
});

/** 假的浏览器计时：rAF 和 setTimeout 都排进队列，flush 时按顺序执行（两阶段导航、进度条延迟用） */
function fakeWindow() {
  let id = 0;
  let now = 0;
  const q = [];
  const listeners = {};
  const w = {
    location: { pathname: '/', search: '' },
    addEventListener: (type, f) => { (listeners[type] ??= []).push(f); },
    dispatch: (type) => { for (const f of listeners[type] ?? []) f(); },
    requestAnimationFrame: (f) => { q.push({ id: ++id, at: now + 16, f }); return id; },
    cancelAnimationFrame: (i) => { const k = q.findIndex((x) => x.id === i); if (k >= 0) q.splice(k, 1); },
    setTimeout: (f, ms = 0) => { q.push({ id: ++id, at: now + ms, f }); return id; },
    clearTimeout: (i) => { const k = q.findIndex((x) => x.id === i); if (k >= 0) q.splice(k, 1); },
  };
  const advance = (ms) => {
    const end = now + ms;
    for (;;) {
      q.sort((a, b) => a.at - b.at || a.id - b.id);
      if (!q.length || q[0].at > end) break;
      const x = q.shift();
      now = x.at;
      x.f();
    }
    now = end;
  };
  return { w, advance };
}

test('两阶段导航（T1081 三期）：点了先只亮去向、拦下链接自己的跳转，下一帧才切页；连点只跳最后一个；修饰键、中键、已拦的照旧交给浏览器', () => {
  const { w, advance } = fakeWindow();
  globalThis.window = w;
  try {
    const went = [];
    N.setNavigator((to) => went.push(to));
    let prevented = 0;
    const ev = (extra = {}) => ({ button: 0, preventDefault: () => { prevented += 1; }, ...extra });
    const a = N.intentProps('/butler');
    a.onPointerDown({ button: 0 });
    a.onClick(ev());
    assert.equal(prevented, 1, '拦下链接自己的跳转');
    assert.deepEqual(went, [], '点击这一帧不切页');
    assert.equal(N.useNavIntentStore.getState().to, '/butler', '去向先亮');
    advance(20);
    assert.deepEqual(went, ['/butler'], '下一帧（rAF + setTimeout 0）切页');
    // 连点：只跳最后一个
    N.intentProps('/').onClick(ev());
    N.intentProps('/topics').onClick(ev());
    advance(20);
    assert.deepEqual(went, ['/butler', '/topics'], '前一次排着的取消，只跳最后一次');
    // 修饰键、中键、已拦的：不拦、不跳、去向清掉
    for (const extra of [{ metaKey: true }, { ctrlKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }, { defaultPrevented: true }]) {
      prevented = 0;
      const p = N.intentProps('/projects');
      p.onPointerDown({ button: 0 });
      p.onClick(ev(extra));
      advance(20);
      assert.equal(prevented, 0, JSON.stringify(extra));
      assert.equal(N.useNavIntentStore.getState().to, null, JSON.stringify(extra));
    }
    assert.deepEqual(went, ['/butler', '/topics']);
    // 看板按钮（不是链接）：同样下一帧才跳
    let opened = 0;
    N.intentButton('/topics/a', () => { opened += 1; }).onClick();
    assert.equal(opened, 0);
    advance(20);
    assert.equal(opened, 1);
    // 外壳没交 navigate（单测、外壳外）：不拦，让链接自己跳
    N.setNavigator(null);
    prevented = 0;
    N.intentProps('/').onClick(ev());
    assert.equal(prevented, 0);
  } finally {
    N.setNavigator(null);
    N.cancelPendingGo();
    N.clearIntent();
    delete globalThis.window;
  }
});

test('进度条（T1081 三期）：按下不挂；点了 150 毫秒还没到才挂（slow）；到了、按下别处都清掉', () => {
  const { w, advance } = fakeWindow();
  globalThis.window = w;
  try {
    assert.equal(N.SLOW_MS, 150);
    N.intendDown('/butler');
    advance(500);
    assert.equal(N.useNavIntentStore.getState().slow, false, '按下（可能在滚）不挂');
    N.intendGo('/butler');
    advance(100);
    assert.equal(N.useNavIntentStore.getState().slow, false, '快的切页：150 毫秒内到了就不挂');
    N.settleIntent('/butler');
    advance(100);
    assert.equal(N.useNavIntentStore.getState().slow, false, '到了以后计时作废');
    N.intendGo('/topics');
    advance(160);
    assert.equal(N.useNavIntentStore.getState().slow, true, '慢的切页：150 毫秒还没到才挂');
    N.intendDown('/');
    assert.equal(N.useNavIntentStore.getState().slow, false, '按下别处：收起');
    const shell = shellSrc();
    assert.match(shell, /useNavIntentStore\(\(st: NavIntent\) => st\.slow && st\.to !== null\)/u, 'NavProgress 只认 slow');
    assert.match(read('cv/base-shell.css'), /\.cv\s+\.nav-prog\s*\{[^}]*animation:\s*cv-fade-in 0\.12s both/u);
  } finally {
    N.clearIntent();
    delete globalThis.window;
  }
});

test('侧栏、底栏（T1081 三期）：整块不订阅去向（各项自己订阅）；960 个话题的分组、计数按快照缓存；外壳挂上交 navigate、给 html 挂 cv-on', () => {
  const shell = shellSrc();
  const side = shell.slice(shell.indexOf('const Sidebar: React.FC'), shell.indexOf('/** 妙搭平台在右下角悬浮'));
  assert.doesNotMatch(side, /useNavIntentStore/u, '侧栏整块不订阅去向');
  assert.match(side, /const view = useMemo\(\(\) => \(data \? sideView\(data, now, tidy, snapLive\) : null\), \[data, now, tidy, snapLive\]\);/u);
  const tab = read('cv/TabBar.tsx');
  const tabMain = tab.slice(tab.indexOf('export const TabBar: React.FC'));
  assert.doesNotMatch(tabMain, /useNavIntentStore|useNavOn/u, '底栏外层整块不订阅去向（各标签项独立订阅）');
  assert.match(tabMain, /useMemo\(\(\) => \{[\s\S]*computeMobileBoardCounts\(snap, now, live, tidy\)[\s\S]*\}, \[snap, now, live, tidy\]\)/u);
  assert.match(shell, /function useHere\(match: \(p: string\) => boolean\): boolean \{\n {2}const loc = useLocation\(\);\n {2}return useNavOn\(match, loc\.pathname\);/u, '各项自己订阅');
  for (const c of ['SideNew', 'SideHall', 'SideBoard', 'SideSettings']) {
    assert.match(shell, new RegExp(`const ${c}: React\\.FC[^=]*= \\([^)]*\\) => \\{\\n {2}const on: boolean = useHere\\(`, 'u'), c);
  }
  assert.match(shell, /setNavigator\(\(to: string, o\?: NavOpts\) => navigate\(to, o\)\);\n {4}return \(\) => setNavigator\(null\);/u);
  assert.match(shell, /root\.classList\.add\('cv-on'\);\n {4}return \(\) => root\.classList\.remove\('cv-on'\);/u, '挂上加、卸下摘');
  const baseCss = read('cv/base-shell.css');
  const live = baseCss.replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.doesNotMatch(live, /:has\(\.cv\)/u, '不再有 html/body:has(.cv)（每插一个节点整页重算样式）');
  assert.match(live, /html\.cv-on,\s*html\.cv-on body\s*\{\s*height:\s*100%;\s*overflow:\s*hidden;\s*overscroll-behavior:\s*none;\s*\}/u);
  assert.match(live, /html\.cv-on\s*\{\s*touch-action:\s*pan-x pan-y;\s*\}/u, '照旧不能捏合缩放');
});

test('对话首帧轻绘下一帧桌面扩到 24 组（手机保持 8 组）、滚近顶部 280px 自动续载；“去回答”第 0 帧先画问题卡', () => {
  const conv = convAll();
  assert.match(conv, /export const FEED_WINDOW = 24;/u);
  assert.match(conv, /export const FEED_WINDOW_PHONE = 8;/u);
  assert.match(conv, /const FEED_WINDOW_FIRST = 8;/u);
  assert.match(read('cv/topicSlot.ts'), /export const AUTO_LOAD_TOP_PX = 280;/u);
  assert.match(conv, /shouldAutoLoadOlder\(/u, '滚近顶部 280px 自动续载走纯函数判定，不再受 1.5 秒 userAt 硬门控卡死');
  assert.doesNotMatch(conv, /Date\.now\(\) - userAt\.current < 1500/u);
  assert.match(conv, /\{\(hold \? NO_ROWS : feedRows\)\.map\(/u, 'hold 时不画对话');
  assert.match(conv, /chatMarks\(groups\)/u, '刻度栏按取到的全部组算');
  assert.match(conv, /if \(!el \|\| !loaded \|\| !dataReady \|\| restored\.current \|\| hold \|\| !paneActive \|\| !isLayoutReady\(el\)\) return;/u, '打开时的定位等数据与放开后再做');
  assert.match(conv, /const question: QuestionView \| null = pickQuestion\(\{ hold, turnsReady: !!data && !isPlaceholderData, turnsStale, fromTurns: data\?\.question, fromSnap: snapAsk \}\);/u, '轮次没到先用快照里的题（hold 帧也先用快照里的，T1120 F4）');
  const page = read('cv/TopicPage.tsx');
  assert.doesNotMatch(page, /useParams/u, '藏在保活池里时 useParams 会变空：按冻住的位置取 key');
  assert.match(page, /const key: string = topicKeyOf\(loc\.pathname\);/u);
  assert.match(page, /window\.requestAnimationFrame\(\(\) => startTransition\(\(\) => setHoldKey\(''\)\)\)/u, '下一帧低优先级补齐');
  assert.match(page, /hold=\{hold\}/u);
  assert.match(page, /<ProgressRail topicKey=\{key\} \/>/u, '话题页进度与产物不常驻挤占首屏正文宽度，桌面并入唯一右侧双页签栏、手机走底部弹层');
  // 纯函数
  assert.equal(topicKeyOf('/topics/t%E4%B8%AD1'), 't中1');
  assert.equal(topicKeyOf('/topics/abc'), 'abc');
  assert.equal(topicKeyOf('/topics'), '');
  assert.equal(topicKeyOf('/butler'), '');
  assert.equal(isTopicPath('/topics/a'), true);
  assert.equal(isTopicPath('/topics'), false, '话题列表不是话题页');
  assert.equal(isTopicPath('/topics/a/b'), false);
  assert.equal(isTopicPath('/projects/p/t/a'), false, '专项里的话题不进这个槽');
  const qs = [{ topic_key: 'a', state: 'open' }, { topic_key: 'b', state: 'answered' }];
  assert.equal(hasOpenAsk(qs, 'a'), true);
  assert.equal(hasOpenAsk(qs, 'b'), false, '答过的不算');
  assert.equal(hasOpenAsk(qs, ''), false);
  assert.equal(hasOpenAsk(undefined, 'a'), false);
  // 保活：桌面多标签页启用 LRU 6 槽动态保活（隐藏时暂停轮询），手机端维持不保活话题页（if (!desktop) return undefined）
  const shell = shellSrc();
  assert.match(shell, /if \(!desktop\) return undefined;/u, '手机端话题页不进动态保活池');
  assert.match(shell, /max:\s*6/u, '桌面端工作标签 LRU 保活上限 6 个');
  const css = read('cv/base-shell.css');
  assert.doesNotMatch(css, /kp-park/u);
  assert.match(css, /\.cv\s+\.kp\.kp-off\s*\{\s*display:\s*none;/u);
});

test('切深浅色不起过渡风暴（T1081 三期）：按钮、标签、主题钮的颜色过渡只挂悬停和键盘焦点，高频列表行不挂；保留浅色的字体平滑（T753）', () => {
  const css = read('cv/base-shell.css');
  assert.match(css, /\.cv\s+\.btn,\s*\.cv\s+\.chip,\s*\.cv\s+\.tabs a,\s*\.cv\s+\.theme-tg\s*\{\s*transition-property:\s*none;/u);
  assert.match(css, /\.cv\s+:is\(\.btn,\s*\.chip,\s*\.tabs a,\s*\.theme-tg\):is\(:hover,\s*:focus-visible\):not\(:disabled\)\s*\{[^}]*transition-property:\s*color,\s*background-color,\s*border-color,\s*opacity/u);
  assert.match(css, /\.cv\s+:is\(\.row,\s*\.a-tp,\s*\.nb-row,\s*\.nb-trow,\s*\.mi,\s*\.mcv-item\)\s*\{\s*transition:\s*none;/u);
  assert.match(css, /:active\s*\{\s*transition-duration:\s*0s;/u, '按下那一刻照旧当场变');
  const hover = css.indexOf(':is(.btn, .chip, .tabs a, .theme-tg):is(:hover, :focus-visible)');
  const active = css.indexOf('transition-duration: 0s');
  assert.ok(hover > 0 && active > hover, '按下的 0s 排在悬停后面，同权重时它赢');
  assert.match(css, /\.cv\.light\s*\{[^}]*-webkit-font-smoothing:\s*auto;\s*-moz-osx-font-smoothing:\s*auto;/u, '浅色常规字体平滑保留（主人 T753 定的）');
});

test('T1120 F1：有开着的题、地址带 ?seq=/?turn=/?collab= 时不进 hold；定位在 hold 帧等着、放开后定位到目标（不落到页底）', () => {
  assert.equal(hasDeepLink('?seq=12'), true);
  assert.equal(hasDeepLink('?turn=t1'), true);
  assert.equal(hasDeepLink('?collab=c1'), true);
  assert.equal(hasDeepLink(''), false);
  assert.equal(hasDeepLink('?x=1'), false);
  assert.equal(enterHold(true, ''), true, '有题、没深链：第 0 帧先只画问题卡');
  assert.equal(enterHold(true, '?seq=12'), false, '有题 + ?seq=：不收起对话，直接定位');
  assert.equal(enterHold(true, '?collab=c1'), false, '有题 + ?collab=');
  assert.equal(enterHold(false, ''), false);
  // 定位动作：hold、轮次没到时等着（不算定位过）；画出来了就滚过去；在窗口外更早的组里放大窗口；没取到往前取
  assert.equal(locateAction({ hold: true, loaded: true, found: false, groupIndex: 3, start: 0, canFetchOlder: false }), 'wait');
  assert.equal(locateAction({ hold: false, loaded: false, found: false, groupIndex: -1, start: 0, canFetchOlder: true }), 'wait');
  assert.equal(locateAction({ hold: false, loaded: true, found: true, groupIndex: -1, start: 0, canFetchOlder: false }), 'scroll');
  assert.equal(locateAction({ hold: false, loaded: true, found: false, groupIndex: 2, start: 10, canFetchOlder: false }), 'expand');
  assert.equal(locateAction({ hold: false, loaded: true, found: false, groupIndex: 12, start: 10, canFetchOlder: false }), 'reveal');
  assert.equal(locateAction({ hold: false, loaded: true, found: false, groupIndex: -1, start: 0, canFetchOlder: true }), 'fetch');
  assert.equal(locateAction({ hold: false, loaded: true, found: false, groupIndex: -1, start: 0, canFetchOlder: false }), 'none');
  // 照 React effect 的规则跑一遍：依赖数组有变化才重跑。hold 帧（对话没画）→ 放开（画出来）
  const frames = [{ hold: true, drawn: false }, { hold: false, drawn: true }];
  const run = (withHold) => {
    let prev = null;
    let located = false;
    let done = false;
    for (const f of frames) {
      const deps = withHold ? [12, true, 'k', f.hold] : [12, true, 'k'];
      if (prev && deps.length === prev.length && deps.every((d, i) => Object.is(d, prev[i]))) continue;
      prev = deps;
      if (done) continue;
      const act = locateAction({ hold: f.hold, loaded: true, found: f.drawn, groupIndex: -1, start: 0, canFetchOlder: false });
      if (act === 'scroll') { located = true; done = true; }
    }
    return located;
  };
  assert.equal(run(false), false, '依赖里没有 hold：放开后不再跑，落到页底（就是 F1）');
  assert.equal(run(true), true, '依赖里有 hold：放开那一下再跑，定位到目标');
  // 两个定位 effect 都在 hold 时返回、依赖里有 hold（改用 useLayoutEffect 配合折叠动态组同帧展开后直接滚动）
  const conv = convAll();
  assert.match(conv, /if \(wantSeq === null \|\| hold \|\| !loaded\) return;/u);
  assert.match(conv, /\}, \[wantSeq, targetSeq, loaded, turns, roomTurns, location\.key, jump, start, hold, seqId, locateFetchTick\]\);/u);
  assert.match(conv, /if \(!urlCollab \|\| hold \|\| !loaded\) return;/u);
  assert.match(conv, /\}, \[urlCollab, loaded, groups, location\.key, start, hold\]\);/u);
  assert.match(read('cv/TopicPage.tsx'), /const holdNow: boolean = enterHold\(asking, loc\.search\);/u);
});

test('翻历史防卡死（#7–#9）：未读线钉住起点不记无用 grow、?seq= 找不到不阻塞续载、JSX onScroll 不丢监听且常驻轻量手动按钮', () => {
  // #7：手机大厅 20 组、未读线在第 5 组，首帧 win=4 -> 扩到 8，start 前后都是 3，绝不能记 grow 卡死自动续载
  assert.equal(computeFeedStart(20, 4, 5), 3);
  assert.equal(computeFeedStart(20, 8, 5), 3);
  assert.equal(willWindowExpandStart(20, 4, 8, 5), false, '未读线钉住 start 不变时不得记录 grow');
  assert.equal(willWindowExpandStart(60, 8, 24, 20), false, '电脑大厅未读较多时同样不得记录 grow');
  assert.equal(willWindowExpandStart(20, 4, 8, -1), true, '无未读线且 start 从 16 扩到 12 时需记录 grow 防跳滚');
  assert.equal(willWindowExpandStart(6, 4, 8, 1), false, 'start 已经为 0 时无需记录 grow');

  // #8：?seq= 定位不到（locateAction 返回 none）为终态，不再阻塞顶部自动续载
  const missingAct = locateAction({ hold: false, loaded: true, found: false, groupIndex: -1, start: 0, canFetchOlder: false });
  assert.equal(missingAct, 'none');
  assert.equal(isLocateTerminal(missingAct), true);
  assert.equal(isLocateTerminal('scroll'), true);
  for (const pendingAct of ['wait', 'expand', 'reveal', 'fetch']) {
    assert.equal(isLocateTerminal(pendingAct), false, `${pendingAct} 仍在定位中`);
  }
  assert.equal(
    shouldAutoLoadOlder({
      paneActive: true,
      hold: false,
      loaded: true,
      restored: true,
      canEarlier: true,
      fetchingOlder: false,
      olderError: false,
      scrollTop: 80,
      clientHeight: 720,
      autoChain: 0,
      hasPendingJump: !isLocateTerminal(missingAct),
    }),
    true,
    '定位不到标记终态后自动续载必须恢复放行',
  );

  // 顶部兜底按钮：有更早对话且未加载中时，始终提供轻量「载入更早的对话」手动入口
  assert.equal(olderBannerState({ loaded: true, canEarlier: true, hold: false, fetchingOlder: false, olderError: false, autoCapped: false }), 'more');
  assert.equal(olderBannerState({ loaded: true, canEarlier: true, hold: false, fetchingOlder: false, olderError: false, autoCapped: true }), 'more-capped');
  assert.equal(olderBannerState({ loaded: true, canEarlier: true, hold: false, fetchingOlder: true, olderError: false, autoCapped: false }), 'loading');
  assert.equal(olderBannerState({ loaded: true, canEarlier: true, hold: false, fetchingOlder: false, olderError: true, autoCapped: false }), 'error');
  assert.equal(olderBannerState({ loaded: true, canEarlier: false, hold: false, fetchingOlder: false, olderError: false, autoCapped: false }), 'hidden');

  // #9：滚动监听走 React JSX onScroll 回调，首屏失败点重试重挂 .feed 不丢监听
  const fw = read('cv/useFeedWindow.ts');
  assert.doesNotMatch(fw, /addEventListener\('scroll'/u, '不再手绑易因 .feed 重挂失效的原生 scroll 监听');
  assert.match(read('cv/Conversation.tsx'), /onFeedScroll\(\);/u);
  assert.match(read('cv/Conversation.tsx'), /data-testid="feed-older-btn"/u);
});

/**
 * 手机负责人页的样子：最前面几组普通对话、一条很长的回答，接着 34 条子话题交回（折成一行 36px 的动态组，
 * 组里每条都没单独画出来），最后是用户带图的一句和负责人在跑的一轮。按 Conversation 的接法摆出窗口里每组的上沿和总高。
 */
function phoneLeadRoom() {
  const groups = [
    ...Array.from({ length: 4 }, () => ({ kind: 'dialog', h: 520 })),
    { kind: 'dialog', h: 900 },
    ...Array.from({ length: 34 }, () => ({ kind: 'event' })),
    { kind: 'dialog', h: 560 },
  ];
  const layout = (start) => {
    const tops = new Array(groups.length).fill(null);
    let y = start > 0 ? 40 : 0; // 顶上「载入更早的对话」
    for (let i = start; i < groups.length; i += 1) {
      if (groups[i].kind === 'dialog') {
        tops[i] = y;
        y += groups[i].h;
        continue;
      }
      const run = groups[i - 1]?.kind === 'event' && i > start;
      if (!run) y += 36; // 一串动态只画一行动态组，组里各条不单独画
    }
    return { tops, height: y };
  };
  return { groups, layout };
}

test('手机停在底部、末尾几十条动态折成一行时：回底裁剪按留下的像素定，裁完不落进续载区，不再扩窗缩窗来回跳', async () => {
  const { trimStartByHeight } = await import('../client/src/cv/topicSlot.ts');
  assert.equal(typeof trimStartByHeight, 'function', 'topicSlot 要有按像素选回底裁剪起点的 trimStartByHeight');
  const { groups, layout } = phoneLeadRoom();
  const len = groups.length;
  const client = 685;
  const baseWin = 8;
  // 改前的接法：按组数裁回 8 组，留下的只有 7 条动态折成的一行加最后一组，停在底部 scrollTop 落进 280 的续载区
  const old = layout(computeFeedStart(len, baseWin, -1));
  assert.ok(Math.max(0, old.height - client) <= 280, '按组数裁回 8 组会落进续载区（这就是来回跳的起点）');

  let win = 48; // 刚自动扩过窗：40 组全在
  let changes = 0;
  for (let cycle = 0; cycle < 8; cycle += 1) {
    // 停底 1.5 秒：Conversation 的回底裁剪
    let start = computeFeedStart(len, win, -1);
    let l = layout(start);
    const baseStart = computeFeedStart(len, baseWin, -1);
    if (baseStart > start) {
      const next = trimStartByHeight({ start, baseStart, tops: l.tops, height: l.height, client });
      if (next !== null) {
        assert.ok(next > start && next <= baseStart);
        win = len - next;
        changes += 1;
      }
    }
    // 裁完贴底，下一帧看要不要自动续载
    start = computeFeedStart(len, win, -1);
    l = layout(start);
    const top = Math.max(0, l.height - client);
    const auto = shouldAutoLoadOlder({
      paneActive: true, hold: false, loaded: true, restored: true, canEarlier: start > 0, fetchingOlder: false,
      olderError: false, scrollTop: top, clientHeight: client, autoChain: 0, hasPendingJump: false,
    });
    if (auto) {
      win = Math.max(win, len - start) + 40;
      changes += 1;
    }
  }
  assert.ok(changes <= 1, `停在底部不动时窗口最多裁一次，实际变了 ${changes} 次`);
  const final = layout(computeFeedStart(len, win, -1));
  assert.ok(final.height - client > 280 + client, '裁完停在底部时 scrollTop 至少比续载区高出一屏');
  assert.ok(computeFeedStart(len, win, -1) <= 4, '那条很长的回答和整串动态都留在窗口里');
});

test('回底裁剪按像素选起点：普通长对话照旧裁回 8 组释放 DOM；动态组里没画出来的组按后面第一组算；留不够就不裁', async () => {
  const { trimStartByHeight } = await import('../client/src/cv/topicSlot.ts');
  assert.equal(typeof trimStartByHeight, 'function');
  // 翻上去载了 200 组普通对话（每组 400px）再回到底部：基线起点 192 留下 8 组 3200px，够高，照旧裁回 8 组
  const tops = Array.from({ length: 200 }, (_, i) => 40 + i * 400);
  assert.equal(trimStartByHeight({ start: 0, baseStart: 192, tops, height: 40 + 200 * 400, client: 685 }), 192);
  // 末尾 6 组折在动态组里（null），按最后一组的上沿算；要往前挪到够高的那组
  const mixed = [0, 600, 1200, 1800, null, null, null, null, null, null, 2400];
  assert.equal(trimStartByHeight({ start: 0, baseStart: 6, tops: mixed, height: 3000, client: 685 }), 2, '从第 2 组起留下 1800px，够一屏加续载区再加一屏');
  // 整个窗口都不够高：不裁
  assert.equal(trimStartByHeight({ start: 0, baseStart: 6, tops: mixed, height: 1300, client: 685 }), null);
  // 能留够高的起点不比现在的起点靠后：不裁
  assert.equal(trimStartByHeight({ start: 3, baseStart: 6, tops: mixed, height: 3000, client: 685 }), null);
  // 滚动区还没量出高度：不裁
  assert.equal(trimStartByHeight({ start: 0, baseStart: 192, tops, height: 80040, client: 0 }), null);
});

test('贴底跟随不和扩窗锚定、自动续载护栏、过程卡静默补拉互相拉扯', () => {
  const fw = read('cv/useFeedWindow.ts');
  assert.doesNotMatch(fw, /setWin\(baseWin\)/u, '回底裁剪不再一律裁回基线组数');
  assert.match(fw, /trimStartByHeight\(\{/u, '回底裁剪按 trimStartByHeight 量过像素再定起点');
  assert.match(fw, /groupTops\(curEl, groupsRef\.current, topicKey\)/u, '裁剪前现量每组的上沿');
  // 扩窗、回底裁剪后程序自己贴底那一下的滚动事件不清零续载计数，否则 AUTO_CHAIN_MAX 护栏永远不起作用
  assert.match(fw, /if \(autoChainRef\.current > 0 && scrollCause\.current === 'user'\)/u);
  // 跟随时扩窗锚到底，不按扩窗前量的离底距离（这期间在跑的一轮、图片撑高了下面就差一截）
  assert.match(fw, /if \(fs\.current\.follow\) \{\s*el\.scrollTop = el\.scrollHeight;/u);
  const scroll = read('cv/useFeedScroll.ts');
  assert.match(scroll, /scrollCause\.current = st\.cause;/u, '滚动区记下这次滚动是谁滚的');
  assert.match(read('cv/Conversation.tsx'), /scrollCause, /u, 'Conversation 把滚动来由交给末屏窗口');
  // 在跑轮次超 80 步的静默补拉不是你点开的：不取消跟随
  const wf = read('cv/Waterfall.tsx');
  assert.match(wf, /captureViewportAnchor\(!opts\.silent\)/u);
  assert.match(wf, /if \(anchor\.user\) notifyExpandUnfollow\(\);/u);
});

// 手机对话区手动上下滑动时的跳动和闪动（T1949）。逐帧复现见 misc-tasks 里的双引擎滑动脚本；这里守住每个根因的改法
test('滑动跳动 1：手指按着或惯性还在走时程序不贴底，停稳再贴；回底裁剪也等停稳', async () => {
  const F = await import('../client/src/cv/scrollFollow.ts');
  const { trimWait } = await import('../client/src/cv/topicSlot.ts');
  const base = { restored: true, follow: true, paneActive: true };
  // 在底部附近往下拖、回到 NEAR_BOTTOM 以内跟随就恢复了；在跑的一轮这时刷新，手指还按着就不能把内容拽到底（改前实测一下跳 73px）
  assert.equal(F.followPull({ ...base, quiet: 0 }), 'later', '手指按着：记下来，停稳再贴');
  assert.equal(F.followPull({ ...base, quiet: F.SETTLE_MS - 1 }), 'later', '松手后惯性还在走：等');
  assert.equal(F.followPull({ ...base, quiet: F.SETTLE_MS }), 'now', '停稳了：贴底');
  assert.equal(F.followPull({ ...base, follow: false, quiet: 1e9 }), 'skip', '翻在上面看：不贴');
  assert.equal(F.followPull({ ...base, paneActive: false, quiet: 1e9 }), 'skip', '藏起来的窗格：不贴');
  // 按 Conversation 的接法走一遍：离底 60px，手指按住往下拖回底部（跟随恢复），按着时和松手后各来一次刷新，内容长一截
  const feed = { top: 3000 - 700 - 60, height: 3000, client: 700 };
  let s = F.start(false, feed.top);
  let pending = false;
  const pulls = [];
  for (let t = 0; t <= 4000; t += 16) {
    const touching = t < 3000;
    if (touching && t % 160 === 0 && F.distance(feed) > 1) {
      feed.top += 4;
      s = F.scrolled(s, feed, true).s;
    }
    if ([992, 2992, 3504].includes(t)) {
      feed.height += 30;
      const act = F.followPull({ ...base, follow: s.follow, quiet: touching ? 0 : t - 3000 });
      if (act === 'now') pulls.push(t);
      if (act === 'later') pending = true;
    }
    if (pending && !touching && t - 3000 >= F.SETTLE_MS) {
      pending = false;
      pulls.push(t);
    }
  }
  assert.ok(s.follow, '拖回底部附近，跟随照旧恢复');
  assert.ok(pulls.length > 0 && pulls.every((t) => t >= 3000 + F.SETTLE_MS), `贴底只发生在松手停稳之后，实际在 ${pulls.join(', ')}ms`);
  // 回底裁剪：计时到了但你刚滚过，顺延到停稳满 1.5 秒
  assert.equal(trimWait(200, 1500), 1300);
  assert.equal(trimWait(0, 1500), 1500, '手指还按着');
  assert.equal(trimWait(1500, 1500), 0);
  // 接线
  const scroll = read('cv/useFeedScroll.ts');
  assert.match(scroll, /const act = F\.followPull\(\{[\s\S]*?quiet: quietFor\(\),/u, '贴底走 followPull，带上离你上次动手多久');
  assert.match(scroll, /touching\.current = true;/u, '按下记手指按着');
  assert.match(scroll, /if \(st\.cause !== 'own'\) movedAt\.current = Date\.now\(\);/u, '惯性中的滚动也算在动');
  assert.match(read('cv/Conversation.tsx'), /onTouchCancel=\{onTouchEnd\}/u, '手指离开（含被系统取消）才算松手');
  assert.match(read('cv/useFeedWindow.ts'), /trimWait\(quietForRef\.current\(\), TRIM_IDLE_MS\)/u, '回底裁剪等停稳');
});

test('滑动跳动 2：120Hz 慢慢拖每帧只挪 1～3px，方向按累计位移认，每一下都算你在动', async () => {
  const F = await import('../client/src/cv/scrollFollow.ts');
  let from = 500;
  const dirs = [];
  for (const y of [502, 504, 506, 508, 510, 512]) {
    const d = F.touchDir(from, y);
    if (d) {
      dirs.push(d);
      from = y;
    }
  }
  assert.deepEqual(dirs, ['up', 'up'], '手指一帧挪 2px 往下拖（往上看）：累计过 4px 认一次，再累计过 4px 再认一次');
  assert.equal(F.touchDir(500, 504), null, '不到阈值不认');
  assert.equal(F.touchDir(500, 495), 'down');
  const scroll = read('cv/useFeedScroll.ts');
  assert.match(scroll, /const onTouchMove = \(e: React\.TouchEvent\): void => \{\s*\/\/[^\n]*\n\s*touched\(\);/u, 'touchmove 每一下都刷新你在动的时间');
  assert.match(scroll, /const dir = F\.touchDir\(touchY\.current, y\);\s*if \(!dir\) return;/u, '没过阈值不换起点');
});

test('滑动跳动 3：对话区条目不用 content-visibility；扩窗不按旧的离底距离写回，FeedAnchor 只补浏览器没补的差', async () => {
  // WebKit 嵌套滚动区里等一轮露进视口才画：占位 180px 画出来几百上千像素，变高的正是视口顶端那一行，滚动锚定不补
  const { readdirSync } = await import('node:fs');
  const walkCss = (dir, prefix) => {
    const out = [];
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const rel = `${prefix}/${e.name}`;
      if (e.isDirectory()) out.push(...walkCss(join(dir, e.name), rel));
      else if (e.name.endsWith('.css')) out.push(rel);
    }
    return out;
  };
  const rules = [];
  for (const f of walkCss(join(SRC, 'cv'), 'cv')) {
    postcss.parse(read(f)).walkDecls('content-visibility', (d) => rules.push(`${f}: ${d.parent.selector}`));
  }
  assert.deepEqual(rules.filter((sel) => /\.feed\b/u.test(sel)), [], '全站任意 CSS 的对话区 .feed 条目均不得用 content-visibility');
  const fw = read('cv/useFeedWindow.ts');
  assert.doesNotMatch(fw, /el\.scrollHeight - grow\.current/u, '扩窗后不再按扩窗前量的离底距离写回 scrollTop（甩动中会倒退一截）');
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /<FeedAnchor box=\{box\} fs=\{fs\} steady=\{steady\} rows=\{feedRows\} \/>/u, '每次重画都稳住阅读位置');
  const fa = read('cv/FeedAnchor.tsx');
  assert.match(fa, /getSnapshotBeforeUpdate\(\)/u, '在 DOM 改之前量');
  assert.match(fa, /if \(Math\.abs\(d\) < 1\) return;/u, '浏览器已经补过的不再动');
  assert.match(read('cv/useFeedScroll.ts'), /const steady = \(\): boolean => restored\.current && paneActiveRef\.current && !fs\.current\.follow/u, '跟随贴底时不插手');
});

test('滑动跳动 4：运行胶囊与回到最新浮钮收纳在底部统一浮层容器，显隐不改滚动区高度且互不重叠；续载条各状态同高，载到最早留同高的一条', async () => {
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /<div className="feed-dock" data-testid="feed-bottom-dock">[\s\S]*?data-testid="to-latest"[\s\S]*?\{livePill && topic \? <LivePill topic=\{topic\} \/> : null\}\s*<\/div>/u, '回到最新/未读与运行胶囊统一收纳在 .feed-dock 垂直浮层容器里');
  assert.match(conv, /<div className="feedwrap">/u, '.feedwrap 不再挂废弃的 has-pill / pill-pin 位置类');
  const decl = (file, sel, prop) => {
    let v = null;
    postcss.parse(read(file)).walkRules((r) => {
      if (r.selector.split(',').map((s) => s.trim()).includes(sel)) r.walkDecls(prop, (d) => { v = d.value; });
    });
    return v;
  };
  assert.equal(decl('cv/chat-v4.css', '.cv .feed-dock', 'position'), 'absolute', '底部浮层容器绝对定位于滚动区底边，不占文档流');
  assert.equal(decl('cv/chat-v4.css', '.cv .feed-dock', 'pointer-events'), 'none', '浮层外框透传滚轮和点击，不拦下方正文滚动');
  assert.equal(decl('cv/chat-v4.css', '.cv .feed-dock', 'flex-direction'), 'column', '底部浮层垂直排布，杜绝重叠');
  assert.equal(decl('cv/chat-v4.css', '.cv .btn.sm.to-latest', 'position'), 'relative', '回到最新浮钮由 .feed-dock 垂直排布，且保留 relative 约束热区不泄漏到 .feed-dock');
  assert.equal(decl('cv/chat-v4.css', '.cv .btn.to-latest::after', 'content'), 'none', '关闭 .btn::after 扩区，防止在底栏空白处拦截滚轮与点击');
  assert.equal(decl('cv/chat-v4.css', '.cv .livepill', 'position'), 'static', '运行胶囊由 .feed-dock 垂直排布，不再单独绝对定位叠压按钮');
  assert.equal(decl('cv/m/conversation.css', '.cv.m .feed-dock > .livepill', 'position'), null, '手机端胶囊随 .feed-dock 排布，不另起绝对定位');
  // 续载条：可点那种是按钮（细指针 24px、触屏 44px）加分隔线上下边距；其余两种状态的条要和它一样高
  const baseCss = read('cv/base-shell.css');
  let daysepMargin = null;
  let olderFine = null;
  let olderCoarse = null;
  postcss.parse(baseCss).walkRules((r) => {
    const sels = r.selector.split(',').map((s) => s.trim());
    const inCoarse = r.parent?.type === 'atrule' && r.parent.name === 'media' && /pointer:\s*coarse/u.test(r.parent.params);
    if (sels.includes('.cv .daysep')) r.walkDecls('margin', (d) => { daysepMargin = d.value; });
    if (sels.includes('.cv .feed-older')) {
      r.walkDecls('min-height', (d) => {
        if (inCoarse) olderCoarse = Number.parseFloat(d.value);
        else olderFine = Number.parseFloat(d.value);
      });
    }
  });
  const margin = daysepMargin.split(/\s+/u).map((x) => parseFloat(x));
  const vertical = margin[0] + margin[2];
  assert.equal(olderFine, 24 + vertical, '细指针：条高 = 按钮(24px) + 分隔线上下边距');
  assert.equal(olderCoarse, 44 + vertical, '触屏：条高 = 按钮(44px) + 分隔线上下边距');
  const { olderBannerState } = await import('../client/src/cv/topicSlot.ts');
  const st = { loaded: true, canEarlier: false, hold: false, fetchingOlder: false, olderError: false, autoCapped: false };
  assert.equal(olderBannerState({ ...st, seen: true }), 'end', '往上载到最早一轮：留一条同样高的「已经是最早的对话」');
  assert.equal(olderBannerState({ ...st, seen: false }), 'hidden', '本来就没有更早的：不画');
  assert.match(conv, /olderBanner === 'end' \? \(\s*<div className="feed-older feed-older-end"/u);
});

test('T1120 F4：hold 帧问题卡先用快照里开着的题；平时轮次到了用轮次里的；没到用快照里的', () => {
  const snapQ = { token: 'new', state: 'open' };
  const oldQ = { token: 'old', state: 'answered' };
  assert.equal(pickQuestion({ hold: true, turnsReady: true, fromTurns: oldQ, fromSnap: snapQ }), snapQ, '冷启本地缓存里是答过的旧题：hold 帧不闪它');
  assert.equal(pickQuestion({ hold: true, turnsReady: true, fromTurns: null, fromSnap: snapQ }), snapQ, '缓存里没题：hold 帧也不空白');
  assert.equal(pickQuestion({ hold: false, turnsReady: true, fromTurns: oldQ, fromSnap: snapQ }), oldQ, '放开后以轮次接口为准（最新）');
  assert.equal(pickQuestion({ hold: false, turnsReady: false, fromTurns: oldQ, fromSnap: snapQ }), snapQ, '轮次没到（或是上一个话题的占位）用快照里的');
  assert.equal(pickQuestion({ hold: true, turnsReady: true, fromTurns: oldQ, fromSnap: null }), oldQ, '快照里没有：照旧用轮次里的');
  assert.match(read('cv/Conversation.tsx'), /pickQuestion\(\{ hold, turnsReady: !!data && !isPlaceholderData, turnsStale, fromTurns: data\?\.question, fromSnap: snapAsk \}\)/u);
});

test('T1120 F2/F3：点的就是当前这一页用 replace（不多压历史）；浏览器后退、手指滑走、交给浏览器的点击都取消排着的切页', () => {
  const { w, advance } = fakeWindow();
  globalThis.window = w;
  try {
    const went = [];
    N.setNavigator((to, o) => went.push([to, !!o?.replace]));
    const ev = () => ({ button: 0, preventDefault: () => undefined });
    // F2：在 /butler 上再点大厅 → replace；点看板 → push
    w.location.pathname = '/butler';
    w.location.search = '';
    N.intentProps('/butler').onClick(ev());
    advance(20);
    N.intentProps('/').onClick(ev());
    advance(20);
    assert.deepEqual(went, [['/butler', true], ['/', false]]);
    assert.equal(N.sameTarget('/settings/memory', '/settings/memory'), true);
    assert.equal(N.sameTarget('/settings', '/settings/memory'), false);
    assert.equal(N.sameTarget('/topics/a?seq=3', '/topics/a'), false, '带不同查询串不算同一页');
    assert.equal(N.sameTarget('/x', ''), false);
    // F3：点了、还没执行时浏览器后退（popstate）→ 取消
    went.length = 0;
    N.intentProps('/projects').onClick(ev());
    w.dispatch('popstate');
    advance(50);
    assert.deepEqual(went, [], '后退以后，晚到的那次切页不再执行');
    // 手指滑走（pointercancel）→ 取消
    N.intentProps('/topics').onClick(ev());
    N.intentProps('/topics').onPointerCancel();
    advance(50);
    assert.deepEqual(went, [], '手指滑走：取消');
    // 排着一次，再来一次交给浏览器的点击（⌘ 点）→ 取消排着的
    N.intentProps('/projects').onClick(ev());
    N.intentProps('/topics').onClick({ ...ev(), metaKey: true });
    advance(50);
    assert.deepEqual(went, [], '⌘ 点交给浏览器：排着的也取消');
    // 看板按钮同样
    let opened = 0;
    const b = N.intentButton('/topics/a', () => { opened += 1; });
    b.onClick();
    b.onPointerCancel();
    advance(50);
    assert.equal(opened, 0);
    const shell = shellSrc();
    assert.match(shell, /setNavigator\(\(to: string, o\?: NavOpts\) => navigate\(to, o\)\);/u);
    assert.match(shell, /if \(how === 'POP'\) cancelPendingGo\(\);/u, '路由层也认 POP');
  } finally {
    N.setNavigator(null);
    N.cancelPendingGo();
    N.clearIntent();
    delete globalThis.window;
  }
});

test('网页工作台体检 A 类（T1253）：链接里的状态、字重、动效、悬停兜底、对比度、断网和冷启动、停止钮', async () => {
  const { readdirSync } = await import('node:fs');
  const walkCss = (dir, prefix) => {
    const out = [];
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const rel = `${prefix}/${e.name}`;
      if (e.isDirectory()) out.push(...walkCss(join(dir, e.name), rel));
      else if (e.name.endsWith('.css') && e.name !== 'look.gen.css') out.push(rel);
    }
    return out.sort();
  };
  const allCss = [...walkCss(join(SRC, 'cv'), 'cv'), ...walkCss(join(SRC, 'selfhost'), 'selfhost')];
  // 筛选和页签写进链接，刷新、分享、卡片直达回到同一处
  assert.match(read('cv/TopicsPage.tsx'), /params\.get\('f'\)/u, '话题列表筛选 ?f=');
  assert.match(read('cv/TopicOverview.tsx'), /params\.get\('rail'\)/u, '话题页右栏 ?rail=');
  assert.match(read('cv/UsagePage.tsx'), /params\.get\('by'\)/u, '用量页签 ?by=');
  // 中文字重只用 400/500/600（全量扫 cv/ 与 selfhost/ CSS）
  for (const f of allCss) {
    const clean = read(f).replace(/\/\*[\s\S]*?\*\//gu, '');
    assert.doesNotMatch(clean, /font-weight:\s*(700|650|550|bold)\b|font:\s*700\b/u, f);
  }
  // 平滑滚动尊重“减弱动效”；不再 transition:all；等你的点不呼吸（U24）
  for (const f of CONV.concat(['cv/RoleRules.tsx', 'cv/RoomBits.tsx', 'cv/useCanvasDrag.ts', 'cv/TopicPage.tsx', 'cv/Workspace.tsx', 'cv/TopicOverview.tsx', 'cv/ProjectBriefOne.tsx'])) {
    assert.doesNotMatch(read(f), /behavior: 'smooth'/u, f);
  }
  assert.match(read('cv/scrollMotion.ts'), /prefers-reduced-motion: reduce/u);
  for (const f of allCss) {
    const clean = read(f).replace(/\/\*[\s\S]*?\*\//gu, '');
    assert.doesNotMatch(clean, /transition:\s*all\b/u, f);
  }
  const baseCss = read('cv/base-shell.css');
  assert.match(baseCss, /\.cv\s+\.dot\.wait\s*\{\s*--c:\s*var\(--ui-warn\);\s*\}/u, '等你的点不呼吸（U24）');
  // 悬停才出现的入口，键盘和触屏也够得到
  assert.match(read('cv/secondary-compat.css'), /\.mi:focus-within\s+\.wrong/u);
  assert.match(read('cv/memorycanvas.css'), /\.ProseMirror-focused \.mcv-item\.cur \.mcv-hov\{display:flex/u);
  assert.match(read('cv/desktop-v4.css'), /@media\s*\(hover:\s*none\)\s*\{[\s\S]*?\.a-tpw\s+\.a-tacts/u);
  // 样式层序首行即 layers.css -> tokens.css，紧接方案 A v2 分层表 base-shell.css
  assert.match(read('cv/Shell.tsx'), /import '\.\/layers\.css';\nimport '\.\/tokens\.css';/u);
  assert.match(read('cv/Shell.tsx'), /import '\.\/base-shell\.css';/u);
  // 浅色的绿字（有结果、做完）在白底和浅绿底上都 ≥4.5:1；颜色令牌在 tokens.css
  const lightTokens = {};
  postcss.parse(read('cv/tokens.css')).walkRules('.cv.light', (r) => r.walkDecls((d) => { lightTokens[d.prop] = d.value; }));
  const lum = (hex) => { const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]; };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
  for (const bg of ['#ffffff', lightTokens['--ok-bg']]) assert.ok(ratio(lightTokens['--done'], bg) >= 4.5, `浅色绿字 ${lightTokens['--done']} 在 ${bg} 上`);
  assert.match(baseCss, /::placeholder\s*\{\s*color:\s*var\(--ui-placeholder\);\s*opacity:\s*1;/u);
  assert.match(baseCss, /width:\s*max\(100%,\s*24px\)/u);
  assert.match(baseCss, /width:\s*max\(100%,\s*var\(--hit\)\)/u);
  // 断网有提示；冷启动不白屏；读不到数据时说中文、说影响和下一步
  assert.match(read('cv/Shell.tsx'), /<OfflineBar \/>/u);
  assert.match(read('cv/Shell.tsx'), /loadErrorText\(error\)/u);
  assert.doesNotMatch(read('cv/Shell.tsx'), /\{errorText\(error\)\}/u);
  for (const f of ['index.html', 'selfhost/index.html']) assert.match(readFileSync(join(SRC, '..', f), 'utf8'), /class="boot-ph"/u, f);
  // 大厅里管家在跑、排队中的话题都能停（同一把锁，统一收进 convState.resolveRoomRuntimeState）
  const conv = read('cv/Conversation.tsx');
  const convState = read('cv/convState.ts');
  assert.match(conv, /resolveRoomRuntimeState\(/u);
  assert.match(convState, /const stoppable: boolean = \(running \|\| queuedNow\) && !readonly && canStop;/u);
  assert.match(conv, /onStop=\{stoppable \? stop : undefined\}/u);
});

test('网页工作台 B1–B3（T1253，用户 12-04 定）：窄电脑外壳、话题页一个重点、去光晕和竖条', () => {
  const bp = read('hooks/use-breakpoint.ts');
  assert.match(bp, /const DESKTOP = '\(min-width: 768px\)'/u, '≥768 走电脑外壳，底部标签栏只给更窄的');
  assert.match(bp, /const WIDE = '\(min-width: 1024px\)'/u);
  assert.match(read('cv/Sidebar.tsx'), /const collapsed: boolean = userCollapsed \|\| !wide;/u, '768–1023 侧栏只有图标');
  assert.match(read('cv/Board.tsx'), /data-testid="board-grid"/u, '桌面看板走容器查询双栏/单栏网格');
  assert.match(read('cv/board-v4.css'), /@container main \(min-width: 940px\)/u, '940px 以上双栏、以下单栏');
  assert.match(read('cv/Board.tsx'), /<div className="nb-mrail">\{rail\}<\/div>/u, '手机右栏留在主栏下面');
  assert.match(read('cv/board-v4.css'), /\.cv\s+\.nb-actgrid,\s*\.cv\s+\.nb-rows\s*\{\s*display:\s*flex;\s*flex-direction:\s*column;/u, '看板待办区满宽单列浮胶囊，不留空列');
  assert.match(read('cv/board-v4.css'), /@container\s*\(max-width:\s*600px\)\s*\{[\s\S]*?\.cv\s+\.nb-left\s*\{\s*flex:\s*none;/u, '窄窗/分屏纵向排版时 .nb-left 取消 280px 纵向伸缩基准');
  assert.doesNotMatch(read('cv/TopicOverview.tsx'), /ov2-band/u, '话题页顶部不再渲染重复截断的大框总览卡');
  assert.match(read('cv/TopicOverview.tsx'), /data-testid="topic-wait-strip"/u, '显式开启只读代发草稿时露轻巧无框提示带');
  assert.match(read('cv/TopicAutoWakeBar.tsx'), /data-testid="topic-auto-wake-bar"/u, '活跃后台长命令/定时与条件回看/绑定周期任务停靠在输入框上方');
  assert.match(read('cv/TopicOverview.tsx'), /data-testid="topic-drawer-goal"/u, '目标收进右侧进度与产物抽屉顶部');
  assert.match(read('cv/chatTurn.tsx'), /\{live && \(roomKey \|\| brief\) \? <Pill tone="running" \/> : null\}/u, '话题页的轮次不再标在做');
  assert.match(read('cv/Shell.tsx'), /import '\.\/desktop-v4\.css';\nimport '\.\/board-v4\.css';\nimport '\.\/chat-v4\.css';\nimport '\.\/m\/mobile-v4\.css';/u);
  const glow = [];
  postcss.parse(read('cv/tokens.css')).walkDecls('--glow', (d) => glow.push(`${d.parent.selector}{--glow:${d.value}}`));
  assert.deepEqual(glow, ['.cv{--glow:0}'], '光晕透明度归零，深浅都是（只在 .cv 上定义，浅色不另写）');
  for (const f of ['cv/base-shell.css', 'cv/desktop-v4.css', 'cv/board-v4.css', 'cv/chat-v4.css', 'cv/m/mobile-v4.css']) {
    const clean = read(f).replace(/\/\*[\s\S]*?\*\//gu, '');
    assert.doesNotMatch(clean, /background-clip:\s*text/u, `${f} 看板与正文数字不得用文字渐变`);
    assert.doesNotMatch(clean, /\.cv\.cv(?![\w-])/u, `${f} 彻底清零 .cv.cv 提权覆盖`);
  }
});

test('网页工作台 B4（T1253，用户 12-04 定）：字号收到刻度、间距 4 的倍数（2/6/10 是半档，1px 是对齐微调）', async () => {
  const { readdirSync } = await import('node:fs');
  const walkCss = (dir, prefix) => {
    const out = [];
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const rel = `${prefix}/${e.name}`;
      if (e.isDirectory()) out.push(...walkCss(join(dir, e.name), rel));
      else if (e.name.endsWith('.css') && e.name !== 'look.gen.css') out.push(rel);
    }
    return out.sort();
  };
  const files = [...walkCss(join(SRC, 'cv'), 'cv'), ...walkCss(join(SRC, 'selfhost'), 'selfhost')];
  const sizes = new Set([11, 12, 13, 14, 15, 16, 18, 20, 28, 44, 48, 72]);
  for (const f of files) {
    const css = read(f).replace(/\/\*[\s\S]*?\*\//gu, '');
    for (const m of css.matchAll(/font-size:\s*(\d+(?:\.\d+)?)px|font:\s*(?:(?:italic|normal|oblique)\s+)?(?:(?:\d{3}|bold|normal)\s+)?(\d+(?:\.\d+)?)px/gu)) {
      const px = Number(m[1] ?? m[2]);
      assert.ok(sizes.has(px), `${f}：字号 ${px}px 不在刻度里`);
    }
    for (const m of css.matchAll(/(?<![\w-])(?:padding|margin|gap|row-gap|column-gap)(?:-[a-z-]+)?\s*:\s*([^;{}]+)/gu)) {
      const val = m[1].replace(/(?:calc|var|min|max|clamp)\([^()]*(?:\([^()]*\)[^()]*)*\)/gu, '');
      for (const n of val.matchAll(/(?<![\w.])-?(\d+(?:\.\d+)?)px\b/gu)) {
        const px = Number(n[1]);
        assert.ok(Number.isInteger(px) && ([0, 1, 2, 6, 10].includes(px) || px % 4 === 0), `${f}：间距 ${px}px（${m[0].slice(0, 60)}）`);
      }
    }
  }
});

test('看板首屏不再被字体和额度胶囊挤动（T1253）', () => {
  const css = read('cv/base-shell.css');
  assert.doesNotMatch(css, /font-display:\s*swap/u, '自带字体来得及才用，不在画好以后换字体');
  assert.equal((css.match(/font-display:\s*optional/gu) ?? []).length, 2);
  const side = read('cv/Sidebar.tsx');
  assert.match(side, /const QCAP_KEY = 'side\.qcap';/u);
  assert.match(side, /\{!capsule && held && !mini \? \(/u, '上次见过胶囊就先按上次那句占着位置');
});

test('?seq= 定位补拉失败、空结果或未推进最早序号时只拉一次即收敛，清理 Conversation 重复 olderBanner', async () => {
  const { canFetchTopicForLocate, shouldStopTopicLocateFetch } = await import('../client/src/cv/topicSlot.ts');

  const simulateLocate = (results) => {
    const seqId = 'k1::5:';
    let earliestSeq = 20;
    let stoppedFor = '';
    let fetches = 0;
    let finalAction = 'wait';
    for (let round = 0; round < 6; round += 1) {
      const canFetch = canFetchTopicForLocate({
        room: false,
        older: true,
        earliestSeq,
        wantSeq: 5,
        fetchingFor: '',
        stoppedFor,
        seqId,
      });
      const found = earliestSeq <= 5;
      const act = locateAction({ hold: false, loaded: true, found, groupIndex: -1, start: 0, canFetchOlder: canFetch });
      finalAction = act;
      if (act !== 'fetch') break;
      const step = results[fetches] ?? { status: 'error', nextEarliest: earliestSeq };
      fetches += 1;
      const before = earliestSeq;
      earliestSeq = step.nextEarliest;
      if (shouldStopTopicLocateFetch(step.status, before, earliestSeq)) {
        stoppedFor = seqId;
      }
    }
    return { fetches, finalAction };
  };

  // 失败与空结果都只拉一次就进入 none 终态，绝不无限重拉
  assert.deepEqual(simulateLocate([{ status: 'error', nextEarliest: 20 }]), { fetches: 1, finalAction: 'none' });
  assert.deepEqual(simulateLocate([{ status: 'empty', nextEarliest: 20 }]), { fetches: 1, finalAction: 'none' });
  // loaded 但最早序号未向前推进同样停止
  assert.deepEqual(simulateLocate([{ status: 'loaded', nextEarliest: 20 }]), { fetches: 1, finalAction: 'none' });
  // loaded 且最早序号持续前移时正常连续拉到目标轮次
  assert.deepEqual(
    simulateLocate([
      { status: 'loaded', nextEarliest: 12 },
      { status: 'loaded', nextEarliest: 4 },
    ]),
    { fetches: 2, finalAction: 'scroll' },
  );

  // 进入 none 终态后顶部自动续载立即放行
  assert.equal(isLocateTerminal('none'), true);
  assert.equal(
    shouldAutoLoadOlder({
      paneActive: true,
      hold: false,
      loaded: true,
      restored: true,
      canEarlier: true,
      fetchingOlder: false,
      olderError: false,
      scrollTop: 40,
      clientHeight: 720,
      autoChain: 0,
      hasPendingJump: !isLocateTerminal('none'),
    }),
    true,
  );

  // 接线与死代码清理守卫
  const fw = read('cv/useFeedWindow.ts');
  assert.match(fw, /canFetchTopicForLocate\(/u);
  assert.match(fw, /shouldStopTopicLocateFetch\(/u);
  const conv = read('cv/Conversation.tsx');
  const olderCalls = conv.match(/\bolderBannerState\(/gu) ?? [];
  assert.equal(olderCalls.length, 1, 'Conversation.tsx 只保留一处有效的 olderBannerState 调用');
});

test('保活解耦与防抖落盘：预览签原地替换不发淘汰事件，显式关签才淘汰；切页不阻塞同步写存储', async () => {
  const WT = await import('../client/src/cv/workTabs.ts');
  const SL = await import('../client/src/cv/splitLayout.ts');
  const BI = await import('../client/src/cv/bgInert.ts');

  assert.equal(typeof SL.getClosedWorkTabs, 'function', 'splitLayout 需导出 getClosedWorkTabs');
  assert.equal(typeof SL.flushPaneLayoutStorage, 'function', 'splitLayout 需导出 flushPaneLayoutStorage');
  assert.equal(typeof WT.flushLastWorkPath, 'function', 'workTabs 需导出 flushLastWorkPath');

  // 模拟 localStorage / sessionStorage，验证切页时不立刻同步写盘，显式 flush 后落盘
  const localMap = new Map();
  const sessionMap = new Map();
  let localWrites = 0;
  let sessionWrites = 0;
  const prevWindow = globalThis.window;
  globalThis.window = {
    localStorage: {
      getItem: (k) => (localMap.has(k) ? localMap.get(k) : null),
      setItem: (k, v) => { localWrites += 1; localMap.set(k, String(v)); },
      removeItem: (k) => { localMap.delete(k); },
    },
    sessionStorage: {
      getItem: (k) => (sessionMap.has(k) ? sessionMap.get(k) : null),
      setItem: (k, v) => { sessionWrites += 1; sessionMap.set(k, String(v)); },
      removeItem: (k) => { sessionMap.delete(k); },
    },
    setTimeout: (fn) => setTimeout(fn, 5000),
    clearTimeout: (id) => clearTimeout(id),
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  try {
    const seq0 = SL.getClosedWorkTabs().seq;
    SL.markPendingPreview({ type: 'topic', key: 't-prev-1' });
    SL.syncRouteToPanes('/topics/t-prev-1');
    SL.markPendingPreview({ type: 'topic', key: 't-prev-2' });
    SL.syncRouteToPanes('/topics/t-prev-2');
    assert.equal(SL.getClosedWorkTabs().seq, seq0, '预览签原地替换不得把旧话题记为显式关闭淘汰');
    assert.equal(localWrites, 0, '切页热路径不触发同步 localStorage.setItem');
    assert.equal(sessionWrites, 0, '切页热路径不触发同步 sessionStorage.setItem');
    SL.flushPaneLayoutStorage();
    assert.ok(sessionWrites > 0, 'flushPaneLayoutStorage 立即将窗格布局写入 sessionStorage');
    assert.ok(localWrites > 0, 'flushPaneLayoutStorage 同时给新开的浏览器标签页留一份 localStorage 起点');
    assert.ok(sessionMap.get(SL.PANE_LAYOUT_KEY)?.includes('t-prev-2'), '落盘内容是 v2 布局');

    SL.closePaneTab('topic:t-prev-2');
    assert.equal(SL.getClosedWorkTabs().seq, seq0 + 1, '显式关闭标签必须发出淘汰批次');
    assert.deepEqual(SL.getClosedWorkTabs().ids, ['topic:t-prev-2']);
  } finally {
    WT.flushLastWorkPath();
    SL.flushPaneLayoutStorage();
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
  }

  // bgInert：桌面快切可用 skipInert 仅挂 aria-hidden，避免切 1 万节点 .app.inert 触发长任务
  const attrs = new Map();
  const fakeEl = {
    inert: false,
    setAttribute: (k, v) => attrs.set(k, v),
    removeAttribute: (k) => attrs.delete(k),
  };
  const lock = BI.createBackgroundInertLock(() => fakeEl);
  const releaseAria = lock.acquire({ skipInert: true });
  assert.equal(fakeEl.inert, false, 'skipInert 模式不切换整树 inert');
  assert.equal(attrs.get('aria-hidden'), 'true');
  releaseAria();
  assert.equal(attrs.has('aria-hidden'), false);
});

test('保活真冻结、隐藏停轮询、活动房退避与切页首屏拆包接线守卫', () => {
  // 1. keepAlive.tsx：去匿名 render、PaneContext 移入 FreezeGate 内、隐藏同步关闸、支持 evict 与 useFrozenExternalStore
  const ka = read('lib/keepAlive.tsx');
  assert.doesNotMatch(ka, /render=\{\(\) => dynamic\.render\(slotKey\)\}/u, '动态槽不再传匿名箭头 render 击穿 React.memo(Pane)');
  assert.match(ka, /export function useFrozenExternalStore\b/u, 'keepAlive.tsx 需导出 useFrozenExternalStore');
  assert.match(ka, /evict\?:/u, 'KeepDynamicSpec 需支持显式淘汰批次 evict');
  const gateIdx = ka.indexOf('<FreezeGate open={live}>');
  const bodyPaneCtxIdx = ka.indexOf('<PaneContext.Provider value={paneCtx}>', gateIdx);
  assert.ok(gateIdx > 0 && bodyPaneCtxIdx > gateIdx, 'PaneContext.Provider 须放进 FreezeGate 内部，防止隐藏页穿透重渲染');
  assert.match(ka, /const live: boolean = active && /u, 'active 变 false 当帧同步关闸');

  // 2. Shell.tsx & WorkTabBar.tsx：解耦 keepKeys、剥离 splitStageBundle 对 data 依赖、合并切页同步、滚轮首行短路、冷启深链预加载与弹层懒加载
  const shell = shellSrc();
  assert.match(shell, /useClosedWorkTabs\(\)/u, 'Shell 用显式关闭批次驱动动态槽淘汰，不随预览签替换驱逐');
  assert.doesNotMatch(shell, /keepKeys,/u, 'Shell 不再按 workTabs 构造 keepKeys 逐出替换掉的预览签');
  const bundleDeps = shell.match(/\}, \[([^\]]*viewportWidth[^\]]*)\]\);/u);
  assert.ok(bundleDeps, 'splitStageBundle 依赖数组存在');
  assert.doesNotMatch(bundleDeps[1], /\bdata\b|\bfetched\b/u, 'splitStageBundle 不依赖 data/fetched，避免快照刷新重建全部槽位');
  assert.match(shell, /syncRouteToPanes\(loc\.pathname, loc\.search, loc\.hash\);/u, 'Shell 在同一 layoutEffect 一次同步路由进聚焦分组');
  assert.doesNotMatch(shell, /syncExternalUrlToSplit|syncRouteToWorkTabs/u, '标签与窗格同一份状态，不再两边各同步一遍');
  assert.match(shell, /isWorkTabPreview\(/u, '滚轮预览监听在非预览态首行短路');
  assert.match(shell, /preloadRoute\(loc\.pathname\)/u, '冷启深链与快照并行预加载目标页分包');
  assert.match(shell, /React\.lazy\(\(\) => import\('\.\/QuickSwitch(?:\.tsx)?'\)/u, 'Shell 懒加载隐藏弹层 QuickSwitch');
  assert.match(shell, /React\.lazy\(\(\) => import\('\.\/AvatarLightbox'\)/u, 'Shell 懒加载隐藏弹层 AvatarLightbox');
  assert.match(shell, /React\.lazy\(\(\) => import\('\.\/ProjectAvatarPicker'\)/u, 'Shell 懒加载隐藏弹层 ProjectAvatarPicker');
  const tabBar = read('cv/PaneTabBar.tsx');
  assert.doesNotMatch(tabBar, /syncRouteToPanes\(|syncRouteToWorkTabs\(/u, 'PaneTabBar 删除重复的路由同步，交由 Shell 合并为单次渲染');

  // 3. Board.tsx & BoardRail.tsx：懒加载 ProcessStream、拆分同步时钟并按 paneActive 控 useFlip、取消 BoardRail 整块等待
  const board = read('cv/Board.tsx');
  assert.doesNotMatch(board, /^import\s+\{[^}]*ProcessStream[^}]*\}\s+from\s+'\.\/Waterfall';/mu, 'Board 不静态引入 Waterfall/ProcessStream，斩断 vendor-markdown 首屏依赖');
  assert.match(board, /React\.lazy\(\(\) => import\('\.\/Waterfall'\)/u, 'Board 按需懒加载 ProcessStream');
  const boardBody = board.slice(board.indexOf('const Board: React.FC'));
  assert.doesNotMatch(boardBody, /useSyncedAt\(\)/u, 'Board 主体不再直接订阅 useSyncedAt，避免每秒整页重绘');
  assert.match(boardBody, /useFlip<HTMLDivElement>\([^)]*desktop && paneActive\)/u, 'Board 主区 useFlip 绑定 paneActive');
  assert.match(boardBody, /useFlip<HTMLElement>\([^)]*desktop && paneActive\)/u, 'Board 右栏 useFlip 绑定 paneActive');
  const rail = read('cv/BoardRail.tsx');
  assert.doesNotMatch(rail, /\bextraReady\b/u, 'BoardRail 取消三接口整块捆绑等待');

  // 4. hooks：隐藏停轮询、补齐 quietWhenHidden、活动房同游标退避、hoverProject 接入预取队列
  const auxHook = read('hooks/use-settings-data.ts');
  assert.match(auxHook, /refetchInterval:\s*false\b/u, 'useAux 隐藏时显式关闭 refetchInterval');
  const turnsHook = read('hooks/use-turns.ts');
  assert.match(turnsHook, /useFrozenExternalStore\(/u, 'useTurns 使用 useFrozenExternalStore 冻结隐藏页待确认叠加订阅');
  assert.equal((turnsHook.match(/\.\.\.quietWhenHidden\(live\)/gu) ?? []).length, 2, 'useTurns 与 useRoomTurns 均补齐 quietWhenHidden(live)');
  assert.match(turnsHook, /roomSameCursorStreak/u, '活动房同游标无变化轮询需退避降频');
  const projHook = read('hooks/use-project.ts');
  assert.match(projHook, /\.\.\.quietWhenHidden\(live\)/u, 'useProjectDetail 补齐 quietWhenHidden(live)');
  assert.match(projHook, /enqueuePrefetch\(/u, 'hoverProject / prefetchProject 接入统一预取队列');

  // 5. QuickSwitch.tsx、pages.tsx、Settings.tsx：迁入 Base UI Dialog + 快切性能与首屏拆包
  const qs = read('cv/QuickSwitch.tsx');
  assert.match(qs, /from '@\/components\/ui\/dialog'/u, '⌘K 迁入 Base UI Dialog（不再手切全树 inert）');
  assert.match(qs, /<RouteCloseGuard\b/u, '⌘K 切路由自动关闭');
  assert.match(qs, /useDeferredValue\(/u, '⌘K 过滤使用 useDeferredValue 保持打字流畅');
  assert.match(qs, /React\.memo(?:<[^>]+>)?\(/u, '⌘K 列表行使用 React.memo 避免上下键整表重绘');
  assert.match(qs, /prefetchProject\(/u, '⌘K 支持预取选中专项详情');
  const pages = read('cv/pages.tsx');
  assert.match(pages, /export function lazyPage\b/u, 'pages.tsx 导出 lazyPage 供子页复用');
  assert.match(pages, /export function preloadRoute\b/u, 'pages.tsx 导出 preloadRoute 供冷启深链预加载');
  const warmLine = pages.match(/const WARM:[^\n]+/u)?.[0] ?? '';
  assert.ok(warmLine.length > 0 && !warmLine.includes('SettingsPage'), 'WARM 空闲预加载移出 SettingsPage');
  const settings = read('cv/Settings.tsx');
  assert.doesNotMatch(settings, /^import\s+\{[^}]*MemoryPane[^}]*\}\s+from\s+'\.\/MemoryCenter';/mu, 'Settings 不静态引入 MemoryCenter');
  assert.match(settings, /lazyPage\(\(\) => import\('\.\/MemoryCenter(?:\.tsx)?'\)/u, 'Settings 按子标签懒加载 MemoryCenter');
  assert.match(settings, /lazyPage\(\(\) => import\('\.\/Workspace(?:\.tsx)?'\)/u, 'Settings 按子标签懒加载 Workspace');
  assert.match(settings, /lazyPage\(\(\) => import\('\.\/UsagePage(?:\.tsx)?'\)/u, 'Settings 按子标签懒加载 UsagePage');
  assert.match(settings, /lazyPage\(\(\) => import\('\.\/Upgrade(?:\.tsx)?'\)/u, 'Settings 按子标签懒加载 Upgrade');
  assert.match(settings, /lazyPage\(\(\) => import\('\.\/Quota(?:\.tsx)?'\)/u, 'Settings 按子标签懒加载 Quota');
});
