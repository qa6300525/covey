// 设置页「关于本机」（只读，/settings/about 及「更新与关于」下方折叠区）：取数兜底、4 项实时状态、参数名切等宽、入口和搜索。跑：npm run test:about
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as A from '../client/src/cv/about.ts';
import * as S from '../client/src/cv/settingsSearch.ts';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');
const DEMO = JSON.parse(read('./fixtures/about-demo.json')).about;

test('about 缺了、形状不对是 null（旧 Covey 不推）；新旧格式都能解析出 4 项实时状态', () => {
  assert.equal(A.aboutOf(undefined), null);
  assert.equal(A.aboutOf({}), null);
  assert.equal(A.aboutOf({ about: { host: 'x' } }), null);
  assert.equal(A.aboutOf({ about: { features: 'x' } }), null);
  const minimal = A.aboutOf({ about: { host: 'dev-box', harnesses: ['Codex'], down: [['Antigravity', '没登录'], ['坏的']], extensions: ['covey_internal'] } });
  assert.deepEqual(minimal, {
    host: 'dev-box',
    harnesses: ['Codex'],
    down: [['Antigravity', '没登录']],
    groups: [],
    features: [],
    extensions: ['covey_internal'],
    state_dir: '',
  });
  const legacy = A.aboutOf({ about: DEMO });
  assert.equal(legacy.host, DEMO.host);
  assert.deepEqual(legacy.harnesses, DEMO.harnesses);
});

test('说明里的参数名切出来放等宽字，其余照原样', () => {
  assert.deepEqual(A.codeParts('在部署里配好 COVEY_NODE_LISTEN 启用'), [
    { code: false, text: '在部署里配好 ' }, { code: true, text: 'COVEY_NODE_LISTEN' }, { code: false, text: ' 启用' },
  ]);
  assert.deepEqual(A.codeParts('配好 COVEY_WEB_CONFIG 或 COVEY_HISTORY_CMD=/usr/bin/search').filter((p) => p.code).map((p) => p.text),
    ['COVEY_WEB_CONFIG', 'COVEY_HISTORY_CMD=/usr/bin/search']);
  assert.deepEqual(A.codeParts('菜单「代答」管'), [{ code: false, text: '菜单「代答」管' }]);
  assert.deepEqual(A.codeParts(''), []);
});

test('页面只保留 4 项本机实时状态，不含 22 条默认能力清单与改开关命令', () => {
  const view = read('../client/src/cv/settings/AboutTab.tsx');
  assert.doesNotMatch(view, /--preset showcase|about-cmd|开关 \$\{f\.switch\}|about-group|about-feature|开着 \{g\.on\}/);
  for (const id of ['about-host', 'about-harnesses', 'about-down', 'about-hosting', 'about-extensions']) {
    assert.match(view, new RegExp(`data-testid="${id}"`));
  }
  assert.match(view, /管理插件/);
  const upgrade = read('../client/src/cv/Upgrade.tsx');
  assert.match(upgrade, /<span>关于本机<\/span>/);
  assert.doesNotMatch(upgrade, /<span>关于与能力<\/span>/);
});

test('设置搜索：推了 about 才有「关于本机」一段；搜主机、运行环境、托管、扩展都中，不再塞入 22 条默认能力项', () => {
  const tabs = [{ key: 'config', label: '配置' }, A.ABOUT_TAB];
  const data = { tabs: [], feishu: '', about: DEMO };
  const groups = S.searchGroups(data, tabs);
  const about = groups.find((x) => x.id === 'about:all');
  assert.ok(about);
  assert.equal(about.tab, 'about');
  assert.equal(about.title, '关于本机');
  assert.ok(about.items.every((i) => i.kind === 'link' && i.to === A.ABOUT_TO));
  assert.equal(about.items.some((i) => i.key.startsWith('about:f:')), false);
  for (const q of ['关于本机', '扩展', 'Harness', 'harness', '运行环境']) {
    assert.ok(S.filterGroups(groups, q).some((x) => x.id === 'about:all'), q);
  }
  assert.ok(S.filterGroups(groups, 'Antigravity').find((x) => x.id === 'about:all').items.some((i) => i.key === 'about:down:Antigravity'));
  assert.equal(S.searchGroups({ ...data, about: undefined }, tabs).some((x) => x.id === 'about:all'), false);
  assert.equal(S.searchGroups(data, [{ key: 'config', label: '配置' }]).some((x) => x.id === 'about:all'), false);
});

test('入口：有“更新”页时合并进“更新与关于”且 /settings/about 自动跳转展开；无更新页时退回独立“关于本机”，没推时一句还没同步', () => {
  const page = read('../client/src/cv/Settings.tsx');
  assert.match(page, /tab === ABOUT_TAB\.key && upgradeShown/);
  assert.match(page, /aboutTargetPath\(true\)/);
  assert.match(page, /<UpgradePanel about=\{about\} aboutOpenDefault=\{sp\.get\('at'\) === 'about'\} \/>/);
  assert.match(page, /<AboutTab about=\{about\} \/>/);
  assert.match(read('../client/src/cv/SettingsHome.tsx'), /\n {2}about: Info,\n/);
  const view = read('../client/src/cv/settings/AboutTab.tsx');
  const missing = view.match(/data-testid="about-missing">([^<]+)</)[1];
  assert.ok(!missing.startsWith('暂无') && missing.includes('还没同步'), missing);
  assert.equal(A.ABOUT_TO, `/settings/${A.ABOUT_TAB.key}`);
});

test('搜索结果里跳转的那一下：「关于本机」写“看详情”，别的段缺省“去<分类名>”', () => {
  const view = read('../client/src/cv/settings/SearchResults.tsx');
  assert.match(view, /data-testid="settings-workspace-hit">\{g\.go \?\? `去\$\{g\.tabLabel\}`\}<\/Link>/);
  assert.match(view, /data-testid=\{`settings-\$\{g\.tab\}-hit`\}>\{g\.go \?\? `去\$\{g\.tabLabel\}`\}<\/Link>/);
  assert.doesNotMatch(view, />去工作空间</);
  const g = S.searchGroups({ tabs: [], feishu: '', about: DEMO }, [{ key: 'about', label: '关于' }]).find((x) => x.id === 'about:all');
  assert.equal(g.go, '看详情');
  assert.equal(g.title, '关于本机');
});

test('运行环境托管一行：有就带上，形状不对或没写就不画（旧服务端）', () => {
  const base = { harnesses: [], host: 'h' };
  assert.equal(A.aboutOf({ about: base }).hosting, undefined);
  assert.equal(A.aboutOf({ about: { ...base, hosting: { status: 'ok' } } }).hosting, undefined);
  assert.deepEqual(A.aboutOf({ about: { ...base, hosting: { status: 'ok', summary: '开机会自动拉起（systemd 用户服务）', next: '' } } }).hosting,
    { status: 'ok', summary: '开机会自动拉起（systemd 用户服务）', next: '' });
  assert.equal(A.aboutOf({ about: { ...base, hosting: { status: 'weird', summary: '没核实' } } }).hosting.status, 'unknown');
  assert.equal(A.HOSTING_WORD.fail.word, '没装好');
});
