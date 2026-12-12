// 数据约定 v39（covey docs/web.md）：版本与更新。Covey 推的设置条目 upgrade 怎么理、页面上每句话怎么写、按钮能不能点，
// 发件 upgrade 的校验。跑：npm run test:upgrade
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as U from '../client/src/cv/upgrade.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as S from '../server/modules/workbench/workbench.upgrade.ts';
import { OUTBOX_KINDS, SETTINGS_KEYS, isSettingsKey } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const read = (name) => readFileSync(join(CV, name), 'utf8');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机底栏、页头、共用的导航零件（T1171），接起来读 */
const shellSrc = () => ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map(read).join('\n');
const NOW = Date.parse('2026-11-25T19:00:00+08:00') / 1000;

/** Covey 推来的一份（数据约定 v39 的例子） */
const pushed = (over = {}) => ({
  live: '606a55f9-dcd796d7',
  latest: '606a55f9-86030173',
  available: true,
  bridge: true,
  web: { kind: 'miaoda', current: false, manual: false },
  count: 12,
  changes: [{ repo: 'covey-internal', sha: '86030173e56ef701', subject: './install upgrade 顺带更新网页工作台 (T778)', at: NOW - 600 }],
  checked_at: NOW - 120,
  checking: false,
  error: '',
  blocked: '',
  running: null,
  last: null,
  ...over,
});
const view = (over) => S.upgradeOf(pushed(over));

test('新操作和新的设置条目网页认得：发件 upgrade，settings 的 upgrade', () => {
  assert.ok(OUTBOX_KINDS.includes('upgrade'));
  assert.ok(SETTINGS_KEYS.includes('upgrade'));
  assert.equal(isSettingsKey('upgrade'), true);
});

test('发件 upgrade：不带话题和专项，payload 只有 action，只能是 check 或 run', () => {
  assert.deepEqual(S.upgradeShape({ action: 'check' }, '', ''), { action: 'check' });
  assert.deepEqual(S.upgradeShape({ action: 'run' }, '', ''), { action: 'run' });
  assert.match(S.upgradeShape({ action: 'run' }, 'abc', '').error, /不带 topic_key/u);
  assert.match(S.upgradeShape({ action: 'run' }, '', 'p1').error, /不带 topic_key/u);
  assert.match(S.upgradeShape({ action: 'run', ref: 'HEAD' }, '', '').error, /只有 action/u);
  assert.match(S.upgradeShape({ action: 'rollback' }, '', '').error, /check 或 run/u);
  assert.match(S.upgradeShape({}, '', '').error, /check 或 run/u);
});

test('Covey 推来的条目理成页面要的形状：坏的字段当没有，不认得的提交丢掉', () => {
  assert.equal(S.upgradeOf(null), undefined);
  assert.equal(S.upgradeOf([]), undefined);
  assert.equal(S.upgradeOf({ available: true }), undefined); // 连现网 release 都没有：不画
  const d = view({ web: 'miaoda', running: 'yes', last: { message: '没有 state' }, checked_at: -5, count: 'many',
    changes: [{ repo: 'covey', sha: 'not-a-sha', subject: 'x' }, ...pushed().changes, 7] });
  assert.equal(d.web, null);
  assert.equal(d.running, null);
  assert.equal(d.last, null);
  assert.equal(d.checked_at, 0);
  assert.equal(d.changes.length, 1);
  assert.equal(d.changes[0].sha, '86030173e56e'); // 最多 12 位
  assert.equal(d.count, 1); // count 不对时至少是列出来的个数
  const many = view({ count: 30, changes: Array.from({ length: 30 }, (_, i) => ({ repo: 'covey', sha: `abcd${String(i).padStart(4, '0')}`, subject: `c${i}`, at: NOW })) });
  assert.equal(many.changes.length, S.UPGRADE_CHANGES);
  assert.equal(many.count, 30);
  const tail = Array.from({ length: 40 }, (_, i) => `line ${i}`);
  const done = view({ last: { state: 'partial', message: '网页没更新上', at: NOW - 60, log: '/absolute/x.log', tail: [...tail, 3] } });
  assert.equal(done.last.tail.length, S.UPGRADE_TAIL);
  assert.equal(done.last.tail.at(-1), 'line 39'); // 留最后几行
  assert.equal(done.last.log, '/absolute/x.log');
});

test('只在 Covey 认 upgrade、也推过条目时出现；旧 Covey 没有 ops，一律不画', () => {
  const r = { rev: '1', data: view(), at: '' };
  assert.equal(U.upgradeOn(undefined, r), false);
  assert.equal(U.upgradeOn(['say', 'memory_edit'], r), false);
  assert.equal(U.upgradeOn(['say', 'upgrade'], null), false);
  assert.equal(U.upgradeOn(['say', 'upgrade'], r), true);
});

test('设置旁的小标记：在升级写“更新中”，有新版本写“有新版本”，最新时不画', () => {
  assert.equal(U.upgradeMark(null), '');
  assert.equal(U.upgradeMark(view()), '有新版本');
  assert.equal(U.upgradeMark(view({ available: false })), '');
  assert.equal(U.upgradeMark(view({ running: { op_id: 'o', started_at: NOW, log: '' } })), '更新中');
});

test('顶上那一句和版本行', () => {
  assert.equal(U.upgradeHeadline(view()), '有 12 个更新');
  assert.equal(U.upgradeHeadline(view({ available: false })), '已经是最新');
  assert.equal(U.upgradeHeadline(view({ checked_at: 0, available: false })), '尚未检查更新');
  assert.equal(U.upgradeHeadline(view({ checking: true })), '正在检查更新…');
  assert.equal(U.upgradeHeadline(view({ count: 0, changes: [], bridge: false })), '网页有新版本'); // Bridge 已是新版、只差网页
  assert.equal(U.upgradeHeadline(view({ running: { op_id: 'o', started_at: NOW, log: '' } })), '正在更新');
  // T996：被拦着时查不到上游，不说“已经是最新”；原因只在红字里说一次
  assert.equal(U.upgradeHeadline(view({ available: false, blocked: 'covey-internal 不在有上游的分支上' })), '暂不可更新');
  assert.equal(U.versionLine(view()), '现在 606a55f9-dcd796d7 → 最新 606a55f9-86030173');
  assert.equal(U.versionLine(view({ latest: '' })), '现在 606a55f9-dcd796d7');
  assert.equal(U.versionLine(view({ latest: '606a55f9-dcd796d7' })), '现在 606a55f9-dcd796d7');
});

test('「全部更新」能不能点：在升级、在查、被拦着、没有更新时都不能，并写原因', () => {
  assert.deepEqual(U.runState(view()), { ok: true, why: '' });
  assert.equal(U.runState(view({ running: { op_id: 'o', started_at: NOW, log: '' } })).ok, false);
  assert.equal(U.runState(view({ checking: true })).ok, false);
  assert.deepEqual(U.runState(view({ blocked: '检出里有没提交的改动' })), { ok: false, why: '检出里有没提交的改动' });
  assert.deepEqual(U.runState(view({ available: false })), { ok: false, why: '已经是最新' });
  assert.deepEqual(U.runState(view({ available: false, checked_at: 0 })), { ok: false, why: '请先检查更新' });
  assert.equal(U.canCheck(view()), true);
  assert.equal(U.canCheck(view({ checking: true })), false);
  assert.equal(U.canCheck(view({ running: { op_id: 'o', started_at: NOW, log: '' } })), false);
});

test('点「全部更新」前问的那句：机器人会不会重启、网页会怎样，只说这次真会发生的', () => {
  assert.equal(U.confirmWords(view()), '机器人将重启数秒，运行中的任务不会中断；网页将重新发布（约需几分钟），完成后刷新页面。');
  assert.equal(U.confirmWords(view({ web: { kind: 'selfhost', current: false, manual: false } })),
    '机器人将重启数秒，运行中的任务不会中断；网页将重新构建（约需几分钟），完成后刷新页面。');
  assert.equal(U.confirmWords(view({ web: { kind: 'miaoda', current: true, manual: false } })), '机器人将重启数秒，运行中的任务不会中断。');
  assert.equal(U.confirmWords(view({ web: { kind: 'miaoda', current: false, manual: true } })), '机器人将重启数秒，运行中的任务不会中断。');
  assert.equal(U.confirmWords(view({ bridge: false })), '网页将重新发布（约需几分钟），完成后刷新页面。');
});

test('网页会不会跟着更新：只在有更新、在更新时说', () => {
  assert.match(U.webLine(view()), /重新发布到妙搭/u);
  assert.match(U.webLine(view({ web: { kind: 'selfhost', current: false, manual: false } })), /重新构建/u);
  assert.match(U.webLine(view({ web: { kind: 'miaoda', current: true, manual: false } })), /已是最新版本/u);
  assert.equal(U.webLine(view({ web: { kind: 'selfhost', current: false, manual: true } })), '需手动更新（非自动部署安装）');
  assert.equal(U.webLine(view({ web: null })), '');
  assert.equal(U.webLine(view({ available: false, web: { kind: 'selfhost', current: false, manual: true } })), ''); // 没有要更新的
  assert.match(U.webLine(view({ available: false, running: { op_id: 'o', started_at: NOW, log: '' } })), /重新发布/u);
});

test('不能更新的原因不露本机路径：旧 Covey 推来的绝对路径只留最后一段', () => {
  const d = view({ available: false, blocked: '/mnt/x/worktrees/T971-abc/covey-internal 不在有上游的分支上，拉不到新提交：在终端里运行 ./install channel master' });
  assert.equal(U.blockedLine(d), 'covey-internal 不在有上游的分支上，拉不到新提交：在终端里运行 ./install channel master');
  assert.equal(U.runState(d).why, U.blockedLine(d));
  assert.equal(U.noPaths('日志 /a/b/deploy-runs/20261129-1209'), '日志 20261129-1209');
});

test('按钮回执：办成了不再写一遍（结果在顶上和红字里），在发、在等、没办成才写', () => {
  assert.equal(U.receiptShown('done'), false);
  assert.equal(U.receiptShown(null), false);
  for (const phase of ['sending', 'waiting', 'failed', 'unsent', 'timeout']) assert.equal(U.receiptShown(phase), true);
});

test('上次更新的结果：做完为 ok、部分更新为 warn（不标红）、没更新成为 bad 标红', () => {
  assert.equal(U.lastLine(view(), NOW), null);
  const at = NOW - 600;
  assert.deepEqual(U.lastLine(view({ last: { state: 'done', message: '升级好了', at } }), NOW), { text: '上次更新完了（10 分钟前）：升级好了', bad: false, tone: 'ok' });
  const part = U.lastLine(view({ last: { state: 'partial', message: '妙搭发布在等审批', at } }), NOW);
  assert.equal(part.bad, false);
  assert.equal(part.tone, 'warn');
  assert.match(part.text, /^上次只更新了机器人，网页未同步更新（10 分钟前）：妙搭发布在等审批$/u);
  const fail = U.lastLine(view({ last: { state: 'failed', message: '', at: 0 } }), NOW);
  assert.equal(fail.bad, true);
  assert.equal(fail.tone, 'bad');
  assert.equal(fail.text, '上次没更新上');
  assert.equal(U.checkedLine(view(), NOW), '上次检查 2 分钟前');
  assert.equal(U.checkedLine(view({ checked_at: 0 }), NOW), '');
  assert.equal(U.moreChanges(view()), 11);
});

test('发出 upgrade 以后重取版本条目（Covey 回执前推了检查结果，开始升级后 running 随后到）', () => {
  assert.deepEqual(K.pullPlan({ kind: 'upgrade', payload: { action: 'check' } }), { all: [{ t: 'upgrade' }], follow: [{ t: 'upgrade' }] });
  assert.equal(K.pullId({ t: 'upgrade' }), 'upgrade');
});

test('页面接线：先问一句再更新，按钮走操作追踪；设置页和侧栏只在 Covey 认 upgrade 时取条目', () => {
  const panel = read('Upgrade.tsx');
  assert.match(panel, /确认更新/u);
  assert.match(panel, /kind: 'upgrade', payload: \{ action: 'run' \}/u);
  assert.match(panel, /kind: 'upgrade', payload: \{ action: 'check' \}/u);
  assert.match(panel, /useOutboxOp\('upgrade:run'\)/u);
  assert.match(panel, /onClick=\{\(\) => setAsking\(true\)\}/u); // 「全部更新」只打开确认，不直接发
  // T996：不能点的原因只在悬停提示里；不写本机路径、不写页脚说明
  assert.match(panel, /title=\{go\.ok \? '将机器人和网页更新至最新版本' : go\.why\}/u);
  assert.doesNotMatch(panel, /className="st-faint">\{go\.why\}/u);
  assert.doesNotMatch(panel, /日志 \{d\.(running|last)/u);
  assert.doesNotMatch(panel, /「全部更新」拉 Covey/u);
  assert.match(panel, /receiptShown\(run\.phase\)/u);
  assert.match(panel, /upgrade-releases/u);
  assert.match(panel, /upgrade-channel/u);
  const settings = read('Settings.tsx');
  assert.match(settings, /canDo\(snap\?\.data\.ops, 'upgrade'\)/u);
  assert.match(settings, /useUpgrade\(upgradable\)/u);
  const shell = shellSrc();
  assert.match(shell, /canDo\(ops, 'upgrade'\)/u);
  assert.match(shell, /useUpgrade\(on\)/u);
});

test('数据约定 v71：语义化版本号、更新通道与结构化发布说明清洗和展示，旧数据平滑兼容', () => {
  const d = view({
    live_version: 'v0.2.0',
    latest_version: 'v0.3.0',
    channel: 'stable',
    releases: [
      {
        version: 'v0.3.0',
        date: '2026-12-05',
        title: '版本化发布与更新说明',
        highlights: ['网页直接展示版本号与更新亮点', '支持按版本号升级与回滚'],
        breaking: ['旧版配置项请按提示清理'],
      },
      { version: '', date: 'bad', highlights: [] }, // 缺版本号的条目丢弃
    ],
    last: { state: 'done', message: '升级好了', at: NOW - 60, version: 'v0.2.0' },
  });
  assert.equal(d.live_version, 'v0.2.0');
  assert.equal(d.latest_version, 'v0.3.0');
  assert.equal(d.channel, 'stable');
  assert.equal(d.releases.length, 1);
  assert.equal(d.releases[0].version, 'v0.3.0');
  assert.deepEqual(d.releases[0].breaking, ['旧版配置项请按提示清理']);
  assert.equal(d.last.version, 'v0.2.0');
  assert.equal(U.channelLabel('stable'), '正式版');
  assert.equal(U.channelLabel('master'), '开发版');
  assert.equal(U.channelLabel('main'), '开发版');
  assert.equal(U.upgradeHeadline(d), '有新版本 v0.3.0');
  assert.equal(U.versionLine(d), '现在 v0.2.0 → 最新 v0.3.0');
  assert.equal(U.releaseHashLine(d), '构建 606a55f9-dcd796d7 → 606a55f9-86030173');
  const multi = view({
    live_version: 'v0.2.0',
    latest_version: 'v0.4.0',
    releases: [
      { version: 'v0.4.0', date: '2026-12-10', title: '四版', highlights: ['新功能 A'] },
      { version: 'v0.3.0', date: '2026-12-05', title: '三版', highlights: ['新功能 B'] },
    ],
  });
  assert.equal(U.upgradeHeadline(multi), '有 2 个新版本（最新 v0.4.0）');
  // 没有版本号的旧数据不画构建辅助行
  assert.equal(U.releaseHashLine(view()), '');
});

test('全量分项计数与结构化拦下项：消除总数与分项矛盾，过滤终端路径与“按上面”提示', () => {
  const twenty = Array.from({ length: 20 }, (_, i) => ({
    repo: i < 11 ? 'covey' : 'covey-internal',
    sha: `abcd${String(i).padStart(4, '0')}`,
    subject: i < 4 ? `网页改进 ${i}` : `fix ${i}`,
    at: NOW - i * 60,
  }));
  const full = view({ count: 39, core_count: 25, ext_count: 14, web_count: 6, changes: twenty });
  assert.equal(full.core_count, 25);
  assert.equal(full.ext_count, 14);
  assert.equal(full.web_count, 6);
  assert.equal(U.summarizeChanges(full), '共 39 项更新（核心 25 项 · 扩展 14 项，含网页工作台改动 6 项）');
  const zeroWeb = view({ count: 5, core_count: 5, ext_count: 0, web_count: 0, changes: twenty.slice(0, 5) });
  assert.equal(zeroWeb.ext_count, 0);
  assert.equal(zeroWeb.web_count, 0);
  assert.equal(U.summarizeChanges(zeroWeb), '共 5 项更新（核心 5 项）');

  // 老版 Bridge 未提供 web_count 时不按标题正则猜测网页数，且截断时明示“最近 20 条含…”
  const truncated = view({ count: 39, changes: twenty });
  assert.equal(U.summarizeChanges(truncated), '共 39 项更新（最近 20 条含核心 11 项 · 扩展 9 项）');
  // 真实报错里裸露的 docs/ 相对路径应保留，仅清理“按上面”和整句括注提示
  assert.equal(
    U.cleanWebText('冲突文件 docs/deploy.md 未提交（各项含义见核心 docs/deploy.md「升级与回滚」）'),
    '冲突文件 docs/deploy.md 未提交',
  );

  const blocked = view({
    available: false,
    blocked: '预检没过，什么都没换。按上面“拦下”的项处理（各项含义见核心 docs/deploy.md「升级与回滚」）',
    blockers: [
      { code: 'rollback', title: '当前运行版本与目标版本存在分叉', detail: '/absolute/x/covey 本地分叉', action: '处理分叉后再试（见 docs/deploy.md）' },
      { code: 'bad', title: '' },
    ],
    last: {
      state: 'failed',
      message: '预检没过，什么都没换。按上面“拦下”的项处理（各项含义见核心 docs/deploy.md「升级与回滚」）',
      at: NOW - 60,
      blockers: [{ code: 'rollback', title: '现网版本分叉', detail: '17d5e0f1 不在主干', action: '先合入或回退本地改动' }],
    },
  });
  assert.equal(blocked.blockers.length, 1);
  assert.equal(U.blockedLine(blocked), '预检没过，什么都没换');
  assert.equal(U.blockerItems(blocked)[0].detail, 'covey 本地分叉');
  assert.equal(U.blockerItems(blocked)[0].action, '处理分叉后再试');
  const last = U.lastLine(blocked, NOW);
  assert.ok(last && !last.text.includes('按上面') && !last.text.includes('docs/deploy.md'));
  assert.equal(U.lastBlockerItems(blocked)[0].title, '现网版本分叉');

  const panel = read('Upgrade.tsx');
  assert.match(panel, /upgrade-blockers/u);
  assert.match(panel, /upgrade-last-blockers/u);
  assert.match(panel, /cleanWebText/u);
});

test('v92 交付进度：Covey 推来的 pipeline 原样带给页面，不是对象、没有 stages、超过 16 KiB 都当没有', () => {
  const pipeline = { v: 1, role: 'maintainer', live: { core: 'c0ffee120000', ext: '', release: 'r' },
    stages: [{ key: 'land', label: '合入排队', state: 'done', detail: '' }],
    align: { state: 'aligned', label: '已对齐', detail: 'Bridge 和网页是同一版', bridge: 'c0ffee120000', web: 'c0ffee120000' } };
  assert.deepEqual(view({ pipeline }).pipeline, pipeline);
  assert.equal('pipeline' in view({}), false);  // 旧 Covey 不推：页面照旧
  for (const bad of [null, [], 'x', { v: 1 }, { ...pipeline, stages: 'x' }]) assert.equal('pipeline' in view({ pipeline: bad }), false, JSON.stringify(bad));
  const big = { ...pipeline, landed: Array.from({ length: 400 }, (_, i) => ({ name: `topic-T${i}`.padEnd(60, 'x') })) };
  assert.equal('pipeline' in view({ pipeline: big }), false);
});
