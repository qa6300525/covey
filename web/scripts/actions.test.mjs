/** 双端共用操作清单（cv/actions.ts）、手机首开与路由恢复（workTabs.ts）、方向 B 双态切换圆钮（TabBar.tsx）纯函数与对等单测。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CV = path.resolve(HERE, '../client/src/cv');

function loadTsModule(filePath, stubs = {}) {
  const src = fs.readFileSync(filePath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    throw new Error(`未提供 stub 的依赖：${id}`);
  };
  const fn = new Function('require', 'module', 'exports', 'importMeta', outputText.replace(/import\.meta/gu, 'importMeta'));
  fn(fakeRequire, mod, mod.exports, { env: { BASE_URL: '/' } });
  return mod.exports;
}

const docRoute = loadTsModule(path.join(CV, 'docRoute.ts'));
const workTabs = loadTsModule(path.join(CV, 'workTabs.ts'), {
  react: { useSyncExternalStore: () => [] },
  './docRoute': docRoute,
});

const actionsMod = loadTsModule(path.join(CV, 'actions.ts'), {
  react: { useSyncExternalStore: () => null },
  sonner: { toast: { message: () => {}, error: () => {} } },
  './topicSelectors': {
    selectProjectStatus: (p) => ({
      canEditMeta: p.status !== '已取消',
      canCreateTopic: p.status !== '做完' && p.status !== '已取消',
    }),
  },
  '@client/src/hooks/use-workbench': { useSettings: () => ({ data: undefined }) },
  './groups': {
    topicAllows: (t, op) => !t?.chat?.left && !(t?.ops && !t.ops.includes(op)) && !(t?.actions && !t.actions.includes(op)),
  },
  './PinBits': { useCanPin: () => true },
  './TitleEdit': {
    useCanProjectAvatar: () => true,
    useCanProjectRename: () => true,
    useCanRename: () => true,
    useCanTopicMove: () => true,
  },
});

const tabBarMod = loadTsModule(path.join(CV, 'TabBar.tsx'), {
  react: { default: {}, useMemo: (f) => f() },
  'react-router-dom': { Link: () => null, useLocation: () => ({ pathname: '/lobby', search: '' }) },
  'lucide-react': { LayoutGrid: () => null, MessageSquare: () => null },
  '@client/src/hooks/use-workbench': {
    useSnapshot: () => ({ data: undefined }),
    useSnapshotLive: () => true,
  },
  '@client/src/lib/navIntent': { useNavOn: () => false },
  './mobileLobby': {
    computeMobileBoardCounts: () => ({ lobbyUnread: 0, actTotal: 0 }),
  },
  './ui': { useTick: () => 0 },
  './m/lobby-history.css': {},
});

test('actions.ts：话题动作权限矩阵覆盖普通话题、归属专项、群聊与退群话题', () => {
  const caps = {
    canRename: true,
    canPin: true,
    canMove: true,
    canProjectRename: true,
    canProjectAvatar: true,
    canLaunch: true,
    canProjectNew: true,
  };
  const projects = [
    { key: 'p1', title: '专项一', status: '在做' },
    { key: 'p2', title: '专项二', status: '等你' },
    { key: 'p3', title: '已完结', status: '做完' },
    { key: 'p4', title: '已取消', status: '已取消' },
  ];

  const loose = actionsMod.topicActionFlags({ key: 't1', kind: 'topic', title: '独立话题' }, caps, projects);
  assert.equal(loose.rename, true);
  assert.equal(loose.pin, true);
  assert.equal(loose.move, true);
  assert.equal(loose.moveOut, false);
  assert.deepEqual(loose.moveTargets.map((p) => p.key), ['p1', 'p2']);

  const inProj = actionsMod.topicActionFlags({ key: 't2', kind: 'topic', project_key: 'p1', title: '专项话题' }, caps, projects);
  assert.equal(inProj.moveOut, true);
  assert.equal(inProj.openProject, true);
  assert.deepEqual(inProj.moveTargets.map((p) => p.key), ['p2']);

  const groupTopic = actionsMod.topicActionFlags({ key: 't3', kind: 'topic', chat: { key: 'c1', name: '群' } }, caps, projects);
  assert.equal(groupTopic.move, false);
  assert.equal(groupTopic.rename, true);
  assert.equal(groupTopic.pin, true);

  const leftGroup = actionsMod.topicActionFlags({ key: 't4', kind: 'topic', chat: { key: 'c2', left: true } }, caps, projects);
  assert.equal(leftGroup.pin, false);
  assert.equal(leftGroup.move, false);

  const outsideTopic = actionsMod.topicActionFlags(
    { key: 't5', kind: 'topic', outside: { title: '外部群' }, ops: ['seen', 'stop'] },
    caps,
    projects,
  );
  assert.equal(outsideTopic.rename, false, '外部直答话题按 ops 隐藏重命名');
  assert.equal(outsideTopic.pin, false, '外部直答话题按 ops 隐藏置顶');
  assert.equal(outsideTopic.move, false, '外部直答话题禁止移动进专项');
});

test('actions.ts：专项与管家动作遵循状态与权限限制', () => {
  const caps = {
    canRename: true,
    canPin: true,
    canMove: true,
    canProjectRename: true,
    canProjectAvatar: true,
    canLaunch: true,
    canProjectNew: true,
  };
  const live = actionsMod.projectActionFlags({ key: 'p1', title: '进行中', status: '在做' }, caps);
  assert.deepEqual(live, { newTopic: true, rename: true, avatar: true, copyLink: true });

  const done = actionsMod.projectActionFlags({ key: 'p2', title: '已做完', status: '做完' }, caps);
  assert.deepEqual(done, { newTopic: false, rename: true, avatar: true, copyLink: true });

  const cancelled = actionsMod.projectActionFlags({ key: 'p3', title: '已取消', status: '已取消' }, caps);
  assert.deepEqual(cancelled, { newTopic: false, rename: false, avatar: false, copyLink: true });

  assert.deepEqual(actionsMod.butlerActionFlags(caps), { newTopic: true, copyLink: true });
  assert.deepEqual(actionsMod.butlerActionFlags({ ...caps, canLaunch: false }), { newTopic: false, copyLink: true });
});

test('workTabs.ts：手机首开默认落消息大厅 /lobby，停在看板保留 /，带参或深链不劫持', () => {
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', null), '/lobby');
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/topics/abc'), '/lobby');
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/'), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/', '?board=1', '', null), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/topics/abc', '', '', null), null);
  assert.equal(workTabs.isRestorableWorkPath('/settings/general'), false);
  assert.equal(workTabs.isRestorableWorkPath('/new'), false);
  assert.equal(workTabs.isRestorableWorkPath('/lobby'), true);
  assert.equal(workTabs.isRestorableWorkPath('/butler'), true);
  assert.equal(workTabs.isRestorableWorkPath('/'), true);
});

test('TabBar.tsx：两标签底栏角标格式化（0 隐藏、1–99 原样、超 99 写 99+）', () => {
  assert.deepEqual(tabBarMod.computeTabBadges(3, 2), { lobbyUnread: 3, boardAct: 2, lobbyText: '3', boardText: '2' });
  assert.deepEqual(tabBarMod.computeTabBadges(105, 0), { lobbyUnread: 105, boardAct: 0, lobbyText: '99+', boardText: '' });
  assert.deepEqual(tabBarMod.computeTabBadges(0, 100), { lobbyUnread: 0, boardAct: 100, lobbyText: '', boardText: '99+' });
  assert.deepEqual(tabBarMod.computeTabBadges(-2, 0), { lobbyUnread: 0, boardAct: 0, lobbyText: '', boardText: '' });
});

test('actions.ts：buildActionHref 始终基于当前页面 origin 与 CLIENT_BASE_PATH，不被 CDN 绝对 BASE_URL 污染', () => {
  const prevWindow = globalThis.window;
  const prevBasePath = process.env.CLIENT_BASE_PATH;
  try {
    globalThis.window = { location: { origin: 'https://app.example.com' } };
    // 托管构建（BASE_URL 指向静态 CDN，CLIENT_BASE_PATH 为挂载子路径）
    process.env.CLIENT_BASE_PATH = '/app/app_demo';
    const cdnActions = loadTsModule(path.join(CV, 'actions.ts'), {
      react: { useSyncExternalStore: () => null },
      sonner: { toast: { message: () => {}, error: () => {} } },
      './topicSelectors': { selectProjectStatus: () => ({ canEditMeta: true, canCreateTopic: true }) },
      '@client/src/hooks/use-workbench': { useSettings: () => ({ data: undefined }) },
      './groups': { topicAllows: () => true },
      './PinBits': { useCanPin: () => true },
      './TitleEdit': {
        useCanProjectAvatar: () => true,
        useCanProjectRename: () => true,
        useCanRename: () => true,
        useCanTopicMove: () => true,
      },
    });
    assert.equal(cdnActions.buildActionHref('/topics/t1'), 'https://app.example.com/app/app_demo/topics/t1');
    assert.equal(cdnActions.buildActionHref('/butler'), 'https://app.example.com/app/app_demo/butler');

    // 自托管根路径部署
    process.env.CLIENT_BASE_PATH = '/';
    assert.equal(cdnActions.buildActionHref('/topics/t1'), 'https://app.example.com/topics/t1');

    // 即使 CLIENT_BASE_PATH 意外为完整绝对地址（如静态 CDN），也忽略之并直接拼回当前页面 origin 根路径
    process.env.CLIENT_BASE_PATH = 'https://cdn.example.com/static/app_demo/';
    assert.equal(cdnActions.buildActionHref('/projects/p1'), 'https://app.example.com/projects/p1');
  } finally {
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
    if (prevBasePath === undefined) delete process.env.CLIENT_BASE_PATH;
    else process.env.CLIENT_BASE_PATH = prevBasePath;
  }
});

test('workTabs.ts：isWorkPathValid 正确识别已删除的话题与专项，避免冷启恢复落入无效页面', () => {
  const topics = new Set(['t1']);
  const projects = new Set(['p1']);
  assert.equal(workTabs.isWorkPathValid('/', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/butler', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/butler', topics, projects, undefined, false), false);
  assert.equal(workTabs.isWorkPathValid('/topics/t1', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/topics/gone', topics, projects, undefined, true), false);
  assert.equal(workTabs.isWorkPathValid('/topics/gone', topics, projects, new Set(['gone']), true), true);
  assert.equal(workTabs.isWorkPathValid('/projects/p1/brief', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/projects/gone', topics, projects, undefined, true), false);
});
