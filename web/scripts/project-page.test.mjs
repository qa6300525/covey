// 专项页的标题栏 ⋯ 菜单和时间轴页的精简（T971，用户 11-29 定）：收尾、停止收进 ⋯，不再单独占一行；时间轴页去掉六块折线磁贴，
// 顶上一行复盘摘要（口径同简报底部的复盘条），token 花在哪、预计 vs 实际用时收进默认折叠的「更多明细」。跑：npm run test:projectpage
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as O from '../client/src/cv/briefOne.ts';
import * as S from '../client/src/data/snapCache.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (name) => readFileSync(join(CV, name), 'utf8');
const H = 3600;

test('收尾、停止收进标题栏的 ⋯：专项页不再画单独一行的按钮（ProjectOps wrap），护栏停住的专项照旧是停住条', () => {
  const page = src('ProjectPage.tsx');
  assert.doesNotMatch(page, /<ProjectOps [^>]*wrap \/>/u);
  // 电脑在页签旁、手机在标题行右边（Head 的 right）；窄桌面（<=360px）把对话/简报/记忆收进专项操作菜单，停住态窄宽也保留视图入口
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} \/>[\s\S]*?\{halted && !narrowTabs \? null : \(\s*<ProjectMenu[\s\S]*?views=\{menuViews\}[\s\S]*?hideOps=\{halted\}/u);
  assert.match(page, /data-testid="project-page"/u);
  assert.match(page, /<ProjectTitleEdit p=\{p\}/u);
  assert.match(page, /\{halted \? <HaltBar key=\{p\.key\} p=\{p\} \/> : null\}/u);
  assert.match(page, /import '\.\/projectmenu\.css';/u);
});

test('⋯ 菜单：点外面、按 Esc 收起；里面是收尾、停止（停止先问一句）；能不能点、回执和那一行按钮同一份逻辑；一颗都不能点时不画', () => {
  // ⋯ 菜单搬进了 ProjectOps.tsx（T1171），是那个文件最后一个声明：切到文件末尾（原来切到 V34Bits.tsx 里它后面的定时回看那段）
  const bits = src('ProjectOps.tsx');
  const menu = bits.slice(bits.indexOf('export const ProjectMenu'));
  assert.ok(menu.length > 200);
  assert.match(menu, /useProjectOps\(p, false, false\)/u);
  assert.match(menu, /<Popover\b/u, 'ProjectMenu 须基于 Base UI Popover（自动点外/Esc/失活收起）');
  assert.match(menu, /<RouteCloseGuard\b/u, 'ProjectMenu 须接入切路由自动关闭');
  const popHook = src('popDismiss.ts');
  assert.match(popHook, /document\.addEventListener\('pointerdown', away, true\)/u);
  assert.match(popHook, /contains\(target\)/u);
  assert.match(popHook, /e\.key === 'Escape'/u);
  assert.match(popHook, /document\.removeEventListener\('keydown', esc\)/u);
  assert.match(menu, /aria-haspopup="menu"/u);
  assert.match(menu, /role="menu"/u);
  assert.match(menu, /<b>收尾<\/b>/u);
  assert.match(menu, /<b>停止<\/b>/u);
  assert.match(menu, /onClick=\{\(\) => o\.setAsking\(true\)\}/u); // 停止不直接停
  assert.match(menu, /<StopConfirm p=\{p\} o=\{o\} \/>/u);
  assert.match(menu, /data-testid="project-menu-rename"/u);
  assert.match(menu, /const hasOps:\s*boolean\s*=\s*!hideOps && \(o\.mayFinish \|\| o\.mayStop \|\| o\.mayAgain \|\| Boolean\(o\.said\) \|\| Boolean\(onRename\)\);/u);
  assert.match(menu, /if \(!hasOps && !hasViews\) return null;/u);
  assert.match(menu, /data-testid=\{`project-menu-view-\$\{v\.key\}`\}/u);
  // 菜单收着时办完的，回执用 toast 说
  assert.match(menu, /if \(openNow\.current\) return;/u);
  // 一行按钮（看板的护栏停住卡、停住条）和 ⋯ 用同一个 useProjectOps：条件只写一处
  const ops = bits.slice(bits.indexOf('export const ProjectOps'), bits.indexOf('export const ProjectMenu'));
  assert.match(ops, /useProjectOps\(p, finishOnly, toastDone\)/u);
  assert.equal((bits.match(/canDo\(ops, 'project_finish'\) && canFinish\(p\)/gu) || []).length, 1);
  assert.match(bits, /确认停止/u);
  const css = src('projectmenu.css');
  assert.match(css, /\.cv \.pj-pop\{[^}]*max-width:calc\(100vw - 24px\)/u); // 手机上不超出屏幕
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,6}\b/u); // 颜色都走主题变量
});

test('进展报告与时间轴默认折成一行真实统计，点开原地展开时间轴与明细，带 /report 锚点自动展开', () => {
  const rep = src('ProjectReport.tsx');
  assert.doesNotMatch(rep, /<Tile\b|rtiles|DurValue|label=\{<>/u);
  assert.doesNotMatch(rep, /更多明细|setMore|BackToBrief|返回简报|export default/u);
  assert.doesNotMatch(rep, /#6f7a99/u, '禁止裸十六进制色值');
  assert.match(rep, /export const ProjectTimeline: React\.FC/u);
  assert.match(rep, /defaultOpen\?: boolean/u);
  assert.match(rep, /const \[open, setOpen\] = useState<boolean>\(Boolean\(defaultOpen\)\);/u);
  assert.doesNotMatch(rep, /useTick\(5000\)/u);
  assert.match(rep, /const m: ProjectMetrics = useMemo\(\(\) => metrics\(rep, p, topics\), \[rep, p, topics\]\);/u);
  assert.match(rep, /<section className="bo-tl" id=\{TIMELINE_ID\} aria-label="进展报告与时间轴">/u);
  const tl = rep.slice(rep.indexOf('export const ProjectTimeline'));
  for (const w of ['进展报告与时间轴', '历时', '找你 <b>{retro.asked}</b> 次', '展开时间轴与明细', 'data-testid="brief-retro-toggle"', 'data-testid="brief-retro-body"']) assert.ok(tl.includes(w), w);
  assert.match(tl, /const retro: Retro \| null = rep \? retroOf\(model\) : null;/u);
  assert.ok(tl.indexOf('rpt-sum') < tl.indexOf('<b>时间轴</b>'));
  assert.ok(tl.indexOf('<b>时间轴</b>') < tl.indexOf('<TokenTable model='));
  assert.match(tl, /\{rep && model\.rounds\.length \? \(\s*<div className="rgrid bo-tl-more">\s*<TokenTable model=\{model\} desktop=\{desktop\} overs=\{overs\} \/>\s*\{noTopics \? null : <PlanVsActual model=\{model\} sum=\{sum\} desktop=\{desktop\} \/>\}/u);
  assert.match(tl, /noTopics \? \(\s*<p className="bo-muted bo-tl-empty">还没有话题/u);
  // 蓝色当前时刻竖线严格收束在主轨道容器（rtl-tracks）内，底部折叠汇总区（rtl-folds）独立在下方，去掉截断 T 号长串与重复展开提示
  const tracksIdx = rep.indexOf('className="rtl-tracks"');
  const nowIdx = rep.indexOf('className="rtl-nowbox"');
  const foldsIdx = rep.indexOf('className="rtl-folds"');
  assert.ok(tracksIdx > 0 && nowIdx > tracksIdx && foldsIdx > nowIdx, 'rtl-nowbox 必须位于 rtl-tracks 内部且在 rtl-folds 之前');
  assert.doesNotMatch(rep, /这段时间还做完|停掉或专项里没跑过|className="t3 names"|className="more"/u);
  assert.match(rep, /timelineFoldLabel\(/u);
  assert.match(rep, /<button[\s\S]*?className=\{`rtl-fold\$\{open \? ' is-open' : ''\}`\}[\s\S]*?aria-expanded=\{open\}/u);
  const briefCss = src('briefone.css');
  assert.match(briefCss, /\.cv \.bo-tl \.rtl-tracks > \.rtl-nowbox\s*\{[^}]*top:\s*0;[^}]*bottom:\s*0;[^}]*left:\s*var\(--nmw\);[^}]*right:\s*var\(--smw\);/u);
  assert.match(briefCss, /\.cv \.bo-tl \.rtl-folds\s*\{/u);
});

test('复盘摘要的数：和简报复盘条同一个 retroOf；开张至今按 waited 写到分钟', () => {
  const lane = (label, lead, waits) => ({ label, lead, waits: waits.map(([s, e]) => ({ s, e, open: false })) });
  const r = O.retroOf({ lanes: [lane('T675', false, [[0, 28 * H]]), lane('负责人', true, [[0, 2 * H]])], questions: [1, 2, 3, 4], leadAnswered: 2, reworks: [1] });
  assert.deepEqual([r.asked, r.byLead, r.rework, r.longest[0]], [4, 2, 1, { sec: 28 * H, who: 'T675' }]);
  assert.equal(O.waited(6 * 86400 + 30 * 60), '6 天');
  assert.equal(O.waited(28 * H), '1 天 4 小时');
});

test('专项页顶部内联三分段页签（对话/简报/记忆），取消电脑二级叠头；手机上没有那一排页签', () => {
  const page = src('ProjectPage.tsx');
  assert.doesNotMatch(page, /查看简报/u);
  assert.doesNotMatch(page, /className="rm-lead-head"/u);
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} \/>/u);
  assert.doesNotMatch(page, /mseg|<ProjectTabs [^>]*mobile/u);
});

/* ---------- 手机端重构第 3 批：专项页的手机样子、冷启动、专项一览 ---------- */

test('对话最上面那条简报摘要：等你 / 待核对 / 在做 / 做完几个动作；什么都没有要动的时候不画', () => {
  const v = (n) => Array.from({ length: n }, (_, i) => ({ i }));
  assert.equal(O.stripWords({ actions: v(7) }, { you: v(1), lead: [], run: v(2), open: v(4), done: v(3) }), '等你 1 · 在做 2 · 做完 3/7');
  assert.equal(O.stripWords({ actions: v(2) }, { you: [], lead: [], run: [], open: [], done: v(2) }), '', '动作都做完了不画');
  assert.equal(O.stripWords({ actions: [] }, { you: [], lead: [], run: [], open: [], done: [] }), '', '还没拆动作、也没有在做的不画');
  assert.equal(O.stripWords({ actions: [] }, { you: [], lead: v(1), run: [], open: [], done: [] }), '待核对 1');
});

test('手机专项卡：动作按要紧排（等你、待核对、在做、将要做、做完），只露 3 条，其余数出来', () => {
  const a = (n, state) => ({ n, state, action: { id: `a${n}`, title: `动作${n}` } });
  const b = { actions: [a(1, 'done'), a(2, 'next'), a(3, 'doing'), a(4, 'owner'), a(5, 'check'), a(6, 'doing')] };
  const r = O.phoneActs(b, false);
  assert.deepEqual(r.shown.map((x) => x.n), [4, 5, 3]);
  assert.equal(r.rest, 3);
  assert.deepEqual(O.phoneActs(b, true).shown.map((x) => x.n), [4, 5, 3, 6, 2, 1]);
  const list = src('ProjectsPage.tsx');
  assert.match(list, /desktop \? <BriefBlock b=\{brief\} base=\{base\} \/> : <PhoneBriefBlock b=\{brief\} base=\{base\} \/>/u);
  const phone = list.slice(list.indexOf('const PhoneBriefBlock'), list.indexOf('/** 管家卡与专项卡共用'));
  assert.doesNotMatch(phone, /pb-on/u, '手机卡不写动作编号');
  assert.match(phone, /`其余 \$\{rest\} 条`/u);
});

test('手机专项页：一行页头（返回 · 专项名 · 简报/对话胶囊 · ⋯），没有三段页签和负责人那一条；⋯ 面板里三个去处、当前那处标出来', () => {
  const page = src('ProjectPage.tsx');
  assert.match(page, /head=\{desktop \? undefined : room\.data \? null : <div className="pj-skelbox"><ChatSkel \/><\/div>\}/u, '电脑取消二级叠头、手机保留悬浮骨架，拿掉时对话不跳');
  assert.match(page, /lead=\{desktop \? undefined : <BriefStrip p=\{p\} snap=\{snap\} base=\{base\} \/>\}/u, '简报摘要条在对话滚动区最上面，跟着滚走');
  assert.match(page, /<SwitchCap to=\{view === 'brief' \? base : `\$\{base\}\/brief`\} brief=\{view === 'brief'\} \/>/u);
  for (const v of ['chat', 'brief', 'memory']) assert.match(page, new RegExp(`on=\\{view === '${v}'\\}`, 'u'), `面板里 ${v} 那一处会标成当前`);
  assert.match(page, /<Sheet open=\{open\} onClose=\{onClose\} title=\{p\.title\} className="pj-sheet">/u);
  assert.match(page, /<ProjectOps p=\{p\} className="pj-sh-ops" \/>/u, '收尾、停止也在面板里');
  // /memory 在手机上有自己的标题，返回回到对话；旧 /rail 跳到简报话题文件区
  assert.match(page, /const panelWord: string = view === 'memory' \? '记忆' : '';/u);
  const css = src('m/project-brief.css');
  assert.match(css, /\.cv\.m \.pj-strip-in\{[^}]*height:34px/u, '摘要条 34px');
  assert.match(css, /\.cv\.m \.pj-strip\{[^}]*min-height:var\(--hit\)/u, '整条能点、44px 高');
  assert.doesNotMatch(css.replace(/\/\*[\s\S]*?\*\//gu, ''), /(?<![\w-])\d+vh\b|env\(safe-area/u);
});

test('冷启动：专项页默认直出对话与会话胶囊（免骨架屏闪烁），简报与记忆用 lazyPage 按需预热，room 传参稳定 memo', () => {
  const page = src('ProjectPage.tsx');
  for (const m of ['Conversation', 'SessionChip']) {
    assert.match(page, new RegExp(`^import [^;]*\\b${m}\\b[^;]*from '\\./${m}';`, 'mu'), `${m} 静态引入，首进专项不闪骨架屏`);
    assert.doesNotMatch(page, new RegExp(`const ${m} = React\\.lazy\\(`, 'u'), `${m} 不再裸 React.lazy`);
  }
  for (const m of ['ProjectBriefOne', 'ProjectMemory']) {
    assert.match(page, new RegExp(`const ${m} = lazyPage\\(`, 'u'), `${m} 改用 lazyPage 支持预热免挂起`);
    assert.doesNotMatch(page, new RegExp(`^import [^;]*\\b${m}\\b[^;]*from '\\./${m}';`, 'mu'), `${m} 不静态引入`);
  }
  assert.match(page, /useMemo\([\s\S]{0,160}scope:\s*'lead'/u, 'Conversation 的 room 对象使用 useMemo 保持引用稳定');
  assert.doesNotMatch(page, /ProjectRail/u, '不再引入已合并的 ProjectRail');
  assert.doesNotMatch(page, /from '\.\/ProjectReport'/u, '时间轴的锚点常量从 reportView.ts 拿，不为它载入整个时间轴');
  assert.match(page, /className="pj-skel"/u);
  assert.match(page, /<Suspense fallback=\{view === 'chat' \? <ChatSkel \/>/u);
});

test('分房对话尾巴（含纯管家、全部动态与最近专项）：最多留 8 个、各存最后 25 轮（去掉游标），本页取到的盖过冷启动读到的，最近的在前；读回来时过期、形状不对的丢掉', () => {
  const NOW_MS = 1_800_000_000_000;
  const turns = (n, p) => Array.from({ length: n }, (_, i) => ({ key: `${p}${i}`, seq: i + 1, role: 'agent', body: 'x', started_at: i, ended_at: i, status: 'done', topic_key: 'lead' }));
  const room = (p, n = 40) => ({ butler_key: 'b', turns: turns(n, p), outbox: [], cursor: 'c' });
  const stored = Object.fromEntries(['p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8'].map((p, i) => [p, { at: NOW_MS - (10 - i) * 1000, data: room(p, 5) }]));
  const seen = new Map([['p1', { at: NOW_MS, data: room('p1') }], ['p9', { at: NOW_MS - 1, data: room('p9') }]]);
  const kept = S.keepRooms(stored, seen);
  assert.deepEqual(Object.keys(kept), ['p1', 'p9', 'p8', 'p7', 'p6', 'p5', 'p4', 'p3'], '最近的 8 个，本页取到的 p1 盖过存着的');
  assert.equal(kept.p1.data.turns.length, 25, '只留最后 25 轮');
  assert.equal('cursor' in kept.p1.data, false, '不带游标：下次一定取一整段再并');
  const back = S.checkRooms({ ...kept, bad: { at: NOW_MS, data: { turns: 'x' } }, old: { at: NOW_MS - 40 * 86400 * 1000, data: room('o', 1) } }, NOW_MS);
  assert.deepEqual(Object.keys(back).sort(), ['p1', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8', 'p9']);
  assert.equal(S.bootRoom('p1'), null, '没读过就没有');
  const hook = readFileSync(join(CV, '..', 'hooks', 'use-turns.ts'), 'utf8');
  assert.match(hook, /initialData: \(\): RoomWire \| undefined => bootRoom\(cacheSlot\)\?\.data/u, '分房对话拿对应槽位做初始数据');
  assert.match(hook, /if \(cacheSlot\) rememberRoom\(cacheSlot, merged\);/u);
  const cache = readFileSync(join(CV, '..', 'data', 'snapCache.ts'), 'utf8');
  assert.match(cache, /if \(k !== mine && k !== rooms\) await idbDel\(k, st\);/u, '清别的身份时不删自己的分房尾巴');
});


test('重新打开专项、停住条和停住卡的继续：专项先画成在做，按钮那一条马上换掉，所以带 keep 等回执，没办成 toast 说原因（12-09 17:11）', () => {
  const ops = src('ProjectOps.tsx');
  const fn = ops.slice(ops.indexOf('export async function reopenProject'), ops.indexOf('export async function reopenProject') + 600);
  assert.match(fn, /op\.run\(\{ op_id: newOpId\(\), kind: 'reopen', project_key: key, payload: \{\} \}, true\)/u);
  assert.match(fn, /toast\.error\(opWords\(r\.phase, r\.message\)\)/u);
  const page = src('ProjectPage.tsx');
  const ended = page.slice(page.indexOf('const EndedReadOnlyBar'), page.indexOf('const HaltBar'));
  const halt = page.slice(page.indexOf('const HaltBar'), page.indexOf('const ChatSkel'));
  for (const part of [ended, halt, src('Board.tsx').slice(src('Board.tsx').indexOf('const HaltCard'))]) {
    assert.match(part, /reopenProject\(op, p\.key\)/u);
    assert.doesNotMatch(part.slice(0, 1600), /kind: 'reopen'/u, '不再各自发一条不带 keep 的 reopen');
  }
});
