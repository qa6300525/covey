// 插件中心（样张 A）与契约 v80 单测：契约常量与正则、服务端 plugin_op 校验与敏感擦除、前端纯逻辑。
// 跑：npm run test:plugins
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import zlib from 'node:zlib';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as API from '../shared/api.interface.ts';
import * as SP from '../server/modules/workbench/workbench.plugins.ts';
import * as P from '../client/src/cv/plugins.ts';
import * as N from '../client/src/cv/settingsNav.ts';
import * as S from '../client/src/cv/settingsSearch.ts';
import * as OT from '../client/src/cv/opTrack.ts';
import * as PA from '../client/src/cv/pluginAuth.ts';

test('数据契约 v81：版本号、plugin_op、工作台模板与 24 图标白名单、PLUGIN_ID_RE 与 isSettingsKey', () => {
  assert.ok(API.CONTRACT_VERSION >= 81);
  assert.equal(API.PLUGIN_WORKBENCH_TEMPLATES.length, 5);
  assert.equal(API.PLUGIN_WORKBENCH_ICONS.length, 24);
  assert.equal(new Set(API.PLUGIN_WORKBENCH_ICONS).size, 24);
  assert.ok(API.OUTBOX_KINDS.includes('plugin_op'));
  assert.equal(API.DEGRADED_HEADER, 'X-Covey-Degraded');

  assert.equal(API.PLUGIN_ID_RE.test('wechat-ilink'), true);
  assert.equal(API.PLUGIN_ID_RE.test('feishu_personal'), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'.repeat(32)), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'.repeat(33)), false);
  assert.equal(API.PLUGIN_ID_RE.test('BadUpper'), false);
  assert.equal(API.PLUGIN_ID_RE.test('../etc'), false);

  assert.equal(API.isSettingsKey('plugin:index'), true);
  assert.equal(API.isSettingsKey('plugin:item:wechat-ilink'), true);
  assert.equal(API.isSettingsKey(`plugin:item:${'a'.repeat(32)}`), true);
  assert.ok(`plugin:item:${'a'.repeat(32)}`.length <= 64);
  assert.equal(API.isSettingsKey('plugin:item:BAD'), false);
  assert.equal(API.isSettingsKey('plugin:other'), false);
});

test('服务端 pluginOpShape：校验动作白名单、禁止带 topic_key/project_key、长度上限与敏感擦除', () => {
  // 禁止带 topic_key 或 project_key
  assert.ok('error' in SP.pluginOpShape({ action: 'catalog_fetch' }, 't1', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'catalog_fetch' }, '', 'p1'));
  assert.ok('error' in SP.pluginOpShape({ action: 'unknown_act' }, '', ''));

  // 只读拉取与重读分类
  assert.deepEqual(SP.pluginOpShape({ action: 'catalog_fetch', source: 'official', q: '微信' }, '', ''), {
    action: 'catalog_fetch',
    source: 'official',
    q: '微信',
  });
  assert.equal(SP.isPluginHeavyReadAction('catalog_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('logs_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('inbox_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('secret_set'), false);
  assert.equal(SP.isPluginHeavyReadAction('auth_poll'), false);

  // logs_fetch 校验
  assert.deepEqual(SP.pluginOpShape({ action: 'logs_fetch', plugin_id: 'wechat-ilink', since_seq: 10, limit: 200, src: 'hub' }, '', ''), {
    action: 'logs_fetch',
    plugin_id: 'wechat-ilink',
    since_seq: 10,
    limit: 200,
    src: 'hub',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'logs_fetch', plugin_id: 'wechat-ilink', limit: 999 }, '', ''));

  // install 需要 preview_id 和 permissions_digest
  assert.ok('error' in SP.pluginOpShape({ action: 'install', plugin_id: 'wechat-ilink' }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'install', plugin_id: 'wechat-ilink', preview_id: 'pv-1234', permissions_digest: 'sha256:abcdef123456', accept_unofficial_risk: true },
      '',
      '',
    ),
    {
      action: 'install',
      plugin_id: 'wechat-ilink',
      preview_id: 'pv-1234',
      permissions_digest: 'sha256:abcdef123456',
      accept_unofficial_risk: true,
    },
  );

  // secret_set 校验与消费即擦
  assert.ok('error' in SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: '   ' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'x'.repeat(17000) }, '', ''));
  const secPayload = SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'secret-value-1234' }, '', '');
  assert.equal('error' in secPayload, false);
  const scrubbedSec = SP.scrubPluginPayload(secPayload);
  assert.deepEqual(scrubbedSec, { action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', scrubbed: true });
  assert.equal('value' in scrubbedSec, false);

  // auth_submit PIN 码校验与消费即擦
  assert.ok('error' in SP.pluginOpShape({ action: 'auth_submit', plugin_id: 'wechat-ilink', session_id: 's1', pin: 'abc' }, '', ''));
  const pinPayload = SP.pluginOpShape({ action: 'auth_submit', plugin_id: 'wechat-ilink', session_id: 's1', track_id: 'default', pin: '482910' }, '', '');
  assert.equal('error' in pinPayload, false);
  const scrubbedPin = SP.scrubPluginPayload(pinPayload);
  assert.deepEqual(scrubbedPin, { action: 'auth_submit', plugin_id: 'wechat-ilink', track_id: 'default', scrubbed: true });
  assert.equal('pin' in scrubbedPin, false);

  // 敏感 _data 60 秒强擦判定
  const baseMs = 1_700_000_000_000;
  const ackAt = new Date(baseMs).toISOString();
  assert.equal(SP.isSensitivePluginDataExpired('auth_poll', ackAt, baseMs + 59_000), false);
  assert.equal(SP.isSensitivePluginDataExpired('auth_poll', ackAt, baseMs + 60_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('auth_start', ackAt, baseMs + 61_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('secret_set', ackAt, baseMs + 61_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('catalog_fetch', ackAt, baseMs + 120_000), false);
});

test('前端插件纯逻辑：角标去重、排序、市场 5 态、验签锁死与旧 Bridge 兼容', () => {
  assert.equal(P.pluginsSupported(['settings', 'plugin_op']), true);
  assert.equal(P.pluginsSupported(['settings', 'upgrade']), false);
  assert.equal(P.pluginsSupported(undefined), false);

  const items = [
    { id: 'disabled-one', name: '已停用工具', summary: '', version: '1.0.0', source: 'official', capabilities: ['connector'], enabled: false, status: 'disabled', auth_state: 'none', attention: false, updated_at: 1 },
    { id: 'ok-wechat', name: '微信 1v1', summary: '', version: '1.2.0', source: 'official', capabilities: ['channel'], enabled: true, status: 'running', auth_state: 'signed_in', attention: false, updated_at: 2 },
    { id: 'broken-feishu', name: '飞书个人通道', summary: '', version: '1.0.0', source: 'private', capabilities: ['channel', 'connector'], enabled: true, status: 'error', auth_state: 'expired', attention: true, has_inbox: true, updated_at: 3 },
    { id: 'perm-wait', name: '需要权限升级', summary: '', version: '1.0.0', source: 'official', capabilities: ['connector'], enabled: true, status: 'running', auth_state: 'none', upgrade_state: 'needs_permission', attention: false, updated_at: 4 },
  ];
  // 同一插件同时满足 error + expired + attention 只计 1 次，加 perm-wait 共 2
  assert.equal(P.pluginsAttentionCount({ v: 80, attention_count: 99, global_auto_upgrade: true, items, markets: [], active_ops: [], rev: 'r1' }), 2);
  const sorted = P.sortInstalledPlugins(items);
  assert.deepEqual(sorted.map((x) => x.id), ['broken-feishu', 'perm-wait', 'ok-wechat', 'disabled-one']);

  // 市场 5 态
  assert.equal(P.marketCardState({ id: 'new-p', version: '1.0.0' }, undefined).state, 'install');
  assert.equal(P.marketCardState({ id: 'ok-wechat', version: '1.3.0' }, items[1]).state, 'upgrade');
  assert.equal(P.marketCardState({ id: 'ok-wechat', version: '1.2.0' }, items[1]).state, 'installed');
  assert.equal(P.marketCardState({ id: 'b', version: '1.0.0', managed_elsewhere: true }, undefined).state, 'elsewhere');
  assert.equal(P.marketCardState({ id: 'x', version: '1.0.0', incompatible_reason: '需要更高版本' }, undefined).state, 'problem');

  // 官方源验签失败必须锁死
  const badOfficial = P.marketSourceBanner({ id: 'official', name: '官方开源', kind: 'official', signature: 'invalid', quarantined: true, count: 3, synced_at: 1 });
  assert.equal(badOfficial?.tone, 'fail');
  assert.equal(badOfficial?.locked, true);
  // 官方源断网仅灰条提示，允许装带哈希缓存
  const offlineOfficial = P.marketSourceBanner({ id: 'official', name: '官方开源', kind: 'official', signature: 'verified', quarantined: false, count: 3, synced_at: 1, error: '连接超时' });
  assert.equal(offlineOfficial?.tone, 'neutral');
  assert.equal(offlineOfficial?.locked, false);
});

test('二维码单路径 SVG、脱敏 *** 切分、表单校验与 SetConfigClearing 联动', () => {
  // 二维码 PNG：签名、尺寸、每块 CRC 都对，解压后像素和点阵一致（1 黑 0 白，四周白边）
  const png = P.qrPngBytes(['110', '010', '101'], 3, 2);
  assert.deepEqual([...png.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const chunks = [];
  for (let at = 8; at < png.length;) {
    const len = new DataView(png.buffer, png.byteOffset + at).getUint32(0);
    const type = String.fromCharCode(...png.subarray(at + 4, at + 8));
    const crc = new DataView(png.buffer, png.byteOffset + at + 8 + len).getUint32(0);
    assert.equal(crc, zlib.crc32(png.subarray(at + 4, at + 8 + len)), `${type} 块 CRC`);
    chunks.push({ type, data: png.subarray(at + 8, at + 8 + len) });
    at += 12 + len;
  }
  assert.deepEqual(chunks.map((c) => c.type), ['IHDR', 'IDAT', 'IEND']);
  const ihdr = new DataView(chunks[0].data.buffer, chunks[0].data.byteOffset);
  assert.equal(ihdr.getUint32(0), 21);
  assert.equal(ihdr.getUint32(4), 21);
  assert.deepEqual([...chunks[0].data.subarray(8)], [1, 0, 0, 0, 0]);
  const raw = zlib.inflateSync(chunks[1].data);
  const stride = Math.ceil(21 / 8) + 1;
  assert.equal(raw.length, stride * 21);
  const black = (x, y) => ((raw[y * stride + 1 + (x >> 3)] >> (7 - (x & 7))) & 1) === 0;
  assert.equal(black(0, 0), false);
  assert.equal(black(6, 6), true); // 第 0 行第 0 格
  assert.equal(black(9, 6), true); // 第 0 行第 1 格
  assert.equal(black(12, 6), false); // 第 0 行第 2 格
  assert.equal(black(6, 9), false); // 第 1 行第 0 格
  assert.equal(black(20, 20), false);
  assert.match(P.qrPngDataUrl(['1']), /^data:image\/png;base64,iVBORw0KGgo/u);

  assert.deepEqual(P.splitRedactedText('token=*** and cookie=**** ok'), [
    { text: 'token=', redacted: false },
    { text: '***', redacted: true },
    { text: ' and cookie=', redacted: false },
    { text: '****', redacted: true },
    { text: ' ok', redacted: false },
  ]);

  assert.equal(P.safeHttpsUrl('https://example.com/docs'), 'https://example.com/docs');
  assert.equal(P.safeHttpsUrl('javascript:alert(1)'), null);
  assert.equal(P.safeHttpsUrl('http://example.com'), null);

  const schema = {
    properties: {
      endpoint: { type: 'string', title: '上游地址', format: 'uri', clears_secrets: ['api_key'] },
      chunk_limit: { type: 'integer', title: '分片上限', minimum: 1000, maximum: 4000 },
    },
    required: ['endpoint'],
  };
  const saved = { endpoint: 'https://api.example.com', chunk_limit: 3500 };
  const draft = { endpoint: 'https://new.example.com', chunk_limit: 5000 };
  assert.equal(P.isConfigDirty(saved, draft), true);
  assert.equal(P.isConfigDirty(saved, { ...saved }), false);
  const errs = P.validateConfigSchema(schema, draft);
  assert.ok(errs.chunk_limit);
  assert.equal(errs.endpoint, undefined);
});

test('设置左栏分组、搜索命中与 opTrack 计划：插件位于「环境与记忆」第 3 项，只读 plugin_op 不触发刷新', () => {
  const tabs = N.composeSettingsTabs({
    baseTabs: [{ key: 'config', label: '模型' }, { key: 'workspace', label: '工作空间' }, { key: 'memory', label: '记忆' }],
    pluginsTab: P.PLUGINS_TAB,
    upgradeTab: { key: 'upgrade', label: '更新' },
  });
  const groups = N.groupSettingsTabs(tabs);
  const work = groups.find((g) => g.key === 'work');
  assert.deepEqual(work?.tabs.map((t) => t.key), ['workspace', 'memory', 'plugins']);

  const searchData = { tabs: [], feishu: '' };
  const idx = {
    v: 80,
    attention_count: 1,
    global_auto_upgrade: true,
    items: [
      { id: 'wechat-ilink', name: '微信官方 1v1 机器人', summary: '微信私聊渠道', version: '1.2.0', source: 'official', capabilities: ['channel'], enabled: true, status: 'needs_setup', auth_state: 'signed_out', attention: true, updated_at: 1 },
    ],
    markets: [],
    active_ops: [],
    rev: 'r1',
  };
  const found = S.filterGroups(S.searchGroups(searchData, tabs, idx), '微信');
  assert.equal(found.length, 1);
  assert.equal(found[0].tab, 'plugins');
  assert.equal(found[0].items[0].to, '/settings/plugins/wechat-ilink');

  // opTrack：只读动作不拉取，写动作拉插件索引与详情
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'catalog_fetch' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'logs_fetch', plugin_id: 'wechat-ilink' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'inbox_fetch' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'toggle', plugin_id: 'wechat-ilink', enabled: true } }), {
    all: [{ t: 'plugins' }, { t: 'plugin_detail', id: 'wechat-ilink' }],
    follow: [{ t: 'plugins' }],
  });
  assert.deepEqual(OT.patchedPulls([{ type: 'settings', key: 'plugin:index' }, { type: 'settings', key: 'plugin:item:wechat-ilink' }]), [
    { t: 'plugins' },
    { t: 'plugin_detail', id: 'wechat-ilink' },
  ]);
});

test('版本格式化、预留能力/分类与市场筛选契约', () => {
  assert.equal(P.formatPluginVersion('1.2.3'), 'v1.2.3');
  assert.equal(P.formatPluginVersion('0.9.0-beta.1'), 'v0.9.0-beta.1');
  assert.equal(P.formatPluginVersion('bundled'), '随系统版本');
  assert.equal(P.formatPluginVersion('dev'), 'dev');
  assert.equal(P.formatPluginVersion(''), '');

  assert.equal(P.PLUGIN_CAP_LABEL.declarative, '对话工具');
  assert.equal(P.PLUGIN_CAP_LABEL.core_hook, '系统扩展');
  assert.equal(P.PLUGIN_CAP_LABEL.environment_adapter, '环境守护');
  assert.equal(P.PLUGIN_CAP_LABEL.acp_agent, '模型后端');
  assert.equal(P.PLUGIN_CAP_LABEL.quota_source, '额度查看');
  assert.equal(P.PLUGIN_CAP_LABEL.model_gateway, '模型网关');
  assert.equal(P.PLUGIN_CAP_LABEL.background_monitor, '服务巡检');

  const catalogItems = [
    {
      id: 'demo-tool',
      name: '外呼小助手',
      summary: '本地工具',
      version: '1.0.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Covey Internal',
      category: 'tool',
      capabilities: ['declarative'],
    },
    {
      id: 'demo-agent',
      name: '外部引擎',
      summary: 'ACP 桥接与额度',
      version: '0.2.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Demo',
      category: 'agent',
      capabilities: ['acp_agent', 'quota_source'],
    },
    {
      id: 'demo-chat',
      name: '消息渠道',
      summary: '收发消息',
      version: '1.1.0',
      source: 'official',
      market_id: 'official',
      market_name: '官方开源',
      publisher: 'Covey',
      category: 'channel',
      capabilities: ['channel'],
    },
  ];
  assert.deepEqual(P.filterMarketItems(catalogItems, { cat: 'tool' }).map((x) => x.id), ['demo-tool']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { cat: 'agent' }).map((x) => x.id), ['demo-agent']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '额度查看' }).map((x) => x.id), ['demo-agent']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '公司内部' }).map((x) => x.id), ['demo-tool']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: 'Covey 官方' }).map((x) => x.id), ['demo-chat']);
});

test('工作台 v81 协议：10 个新 plugin_op 校验、重读降级/去重分类、opTrack 免回推', () => {
  // 重读保护与 2 秒读去重分类
  for (const act of ['im_chats', 'im_contacts_search', 'im_chats_search', 'im_messages', 'im_members', 'workbench_view']) {
    assert.equal(SP.isPluginHeavyReadAction(act), true, `${act} 应受 MemoryGuard 重读保护`);
    assert.equal(SP.isPluginReadDedupeAction(act), true, `${act} 应支持 2 秒读去重`);
  }
  assert.equal(SP.isPluginReadDedupeAction('im_open_dm'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_send'), false);
  assert.equal(SP.isPluginHeavyReadAction('im_send'), false);

  // 10 个新动作形状校验
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', limit: 30, filter: 'group' }, '', ''), {
    action: 'im_chats',
    plugin_id: 'demo-im',
    limit: 30,
    filter: 'group',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', filter: 'invalid' }, '', ''));
  assert.deepEqual(SP.pluginOpShape({ action: 'im_contacts_search', plugin_id: 'demo-im', query: '林屿', include_bots: true, limit: 10 }, '', ''), {
    action: 'im_contacts_search',
    plugin_id: 'demo-im',
    query: '林屿',
    include_bots: true,
    limit: 10,
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_contacts_search', plugin_id: 'demo-im', query: '  ' }, '', ''));
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats_search', plugin_id: 'demo-im', query: '研发' }, '', ''), {
    action: 'im_chats_search',
    plugin_id: 'demo-im',
    query: '研发',
  });
  assert.deepEqual(SP.pluginOpShape({ action: 'im_open_dm', plugin_id: 'demo-im', contact_id: 'u_1' }, '', ''), {
    action: 'im_open_dm',
    plugin_id: 'demo-im',
    contact_id: 'u_1',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im' }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', target: { kind: 'contact', contact_id: 'u_1' }, limit: 20 }, '', ''),
    { action: 'im_messages', plugin_id: 'demo-im', target: { kind: 'contact', contact_id: 'u_1' }, limit: 20 },
  );
  assert.deepEqual(SP.pluginOpShape({ action: 'im_members', plugin_id: 'demo-im', chat_id: 'c_1', limit: 50 }, '', ''), {
    action: 'im_members',
    plugin_id: 'demo-im',
    chat_id: 'c_1',
    limit: 50,
  });

  // im_send / im_reply 严格校验 client_msg_id (<=50) 与文本/体积上限
  assert.ok('error' in SP.pluginOpShape({ action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'x'.repeat(51), chat_id: 'c_1', text: 'hi' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'cvm_1', chat_id: 'c_1', text: 'a'.repeat(13000) }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'im_send',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_abcdef123456',
      chat_id: 'c_1',
      text: '你好 @林屿',
      mentions: [{ id: 'u_1', name: '林屿' }],
    }, '', ''),
    {
      action: 'im_send',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_abcdef123456',
      chat_id: 'c_1',
      text: '你好 @林屿',
      mentions: [{ id: 'u_1', name: '林屿' }],
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'im_reply',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_r1',
      chat_id: 'c_1',
      reply_to_msg_id: 'm_1',
      in_thread: true,
      text: '收到',
    }, '', ''),
    {
      action: 'im_reply',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_r1',
      chat_id: 'c_1',
      reply_to_msg_id: 'm_1',
      in_thread: true,
      text: '收到',
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'workbench_view',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      route: '/home',
      params: { range: '24h', error: 'none' },
      state: { cursor: 'c1' },
    }, '', ''),
    {
      action: 'workbench_view',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      route: '/home',
      params: { range: '24h', error: 'none' },
      state: { cursor: 'c1' },
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'workbench_action',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      action_id: 'refresh',
      client_action_id: 'act_1',
      payload: { force: true, error: 'ignore' },
      state: { page: 1 },
    }, '', ''),
    {
      action: 'workbench_action',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      action_id: 'refresh',
      client_action_id: 'act_1',
      payload: { force: true, error: 'ignore' },
      state: { page: 1 },
    },
  );

  // opTrack：10 个工作台运行态动作均不触发二次全量插件索引刷新
  for (const act of ['im_chats', 'im_contacts_search', 'im_chats_search', 'im_open_dm', 'im_messages', 'im_members', 'workbench_view', 'im_send', 'im_reply', 'workbench_action']) {
    assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: act, plugin_id: 'demo-im' } }), { all: [], follow: [] });
  }

  assert.equal(P.PLUGIN_CAP_LABEL.environment_adapter, '环境守护');
});

test('插件列表：名字后面只在要人管时写一个词，权限说成人话，系统内置扩展不在列表露面', () => {
  const base = { enabled: true, status: 'running', auth_state: 'none', attention: false };
  assert.equal(P.pluginRowWord(base), null, '正常开着不写“运行中”');
  assert.equal(P.pluginRowWord({ ...base, status: 'stopped' }), null, '按需就绪也不写');
  assert.deepEqual(P.pluginRowWord({ ...base, enabled: false, status: 'disabled' }), { word: '已停用', tone: 'stop' });
  assert.deepEqual(P.pluginRowWord({ ...base, status: 'error_paused' }), { word: '出错了', tone: 'fail' });
  assert.deepEqual(P.pluginRowWord({ ...base, status: 'incompatible' }), { word: '版本不兼容', tone: 'fail' });
  assert.deepEqual(P.pluginRowWord({ ...base, status: 'needs_setup', auth_state: 'signed_out' }), { word: '要登录', tone: 'wait' });
  assert.deepEqual(P.pluginRowWord({ ...base, attention: true, auth_state: 'expired' }), { word: '要登录', tone: 'wait' });
  assert.deepEqual(P.pluginRowWord({ ...base, status: 'needs_setup' }), { word: '要配置', tone: 'wait' });
  assert.deepEqual(P.pluginRowWord({ ...base, upgrade_state: 'needs_permission' }), { word: '有新版本', tone: 'run' });
  assert.equal(P.pluginRowWord({ ...base, upgrade_state: 'available' }), null, '没新增权限的新版本自己装，不打扰');

  const plain = P.plainPermissionLines([
    { key: 'network_hosts', title: '访问网络域名', detail: '*.weixin.qq.com' },
    { key: 'local_data', title: '读写本地数据目录', detail: '仅限该插件专属数据目录' },
    { key: 'host_dir_0', title: '使用本机目录', detail: '~/.lark-cli：飞书命令行的配置' },
    { key: 'connections', title: '账号连接', detail: 'wechat_ilink' },
    { key: 'write_confirmation', title: '外部写操作确认', detail: '所有外部写操作均需人工确认' },
    { key: 'summary_0', title: '能力说明', detail: '只连腾讯官方接口收发微信消息' },
  ]);
  assert.deepEqual(plain, { lines: ['只连腾讯官方接口收发微信消息'], network: '*.weixin.qq.com', dirs: ['~/.lark-cli：飞书命令行的配置'] });

  const items = [
    { id: 'covey_flux', name: 'Flux', summary: '', version: 'bundled', source: 'builtin', capabilities: ['core_hook'], enabled: true, status: 'running', auth_state: 'none', attention: false, updated_at: 1 },
    { id: 'demo-chat', name: '微信', summary: '在微信里和 Covey 聊天', version: '1.0.0', source: 'official', capabilities: ['channel'], enabled: true, status: 'running', auth_state: 'signed_in', attention: false, updated_at: 2 },
  ];
  assert.deepEqual(items.filter((it) => !P.isBuiltinExtension(it)).map((it) => it.id), ['demo-chat']);
  assert.equal(P.pluginsHomeSummary({ items, attention_count: 0 }), '已装 1 个');

  // 进列表页空目录时自动同步一次市场：带搜索词查无结果或同一会话同步过都不再触发
  const auto = { supported: true, offline: false, view: 'market', catalogLoaded: true, catalogItemCount: 0, hasFilter: false, alreadyAttempted: false, busy: false };
  assert.equal(P.shouldAutoSyncEmptyMarket(auto), true);
  assert.equal(P.shouldAutoSyncEmptyMarket({ ...auto, hasFilter: true }), false);
  assert.equal(P.shouldAutoSyncEmptyMarket({ ...auto, alreadyAttempted: true }), false);
});

test('插件设置子页路由校验、顶层代答渐进切换查找与 4 级模型绑定纯逻辑', () => {
  assert.equal(P.isValidPageId('proxy-config'), true);
  assert.equal(P.isValidPageId('../bad'), false);
  assert.equal(P.isValidPageId(''), false);

  // 1) 优先读后端 proxy_redirect；其次读已启用插件的 replaces: proxy
  const fromSettings = P.findProxyPluginPage(
    { tabs: [], feishu: '', proxy_redirect: { plugin_id: 'demo-conn', page_id: 'proxy-page', title: '代答管理' } },
    null,
  );
  assert.deepEqual(fromSettings, { pluginId: 'demo-conn', pageId: 'proxy-page', title: '代答管理' });

  const fromPlugins = P.findProxyPluginPage(
    { tabs: [], feishu: '' },
    {
      v: 81,
      attention_count: 0,
      global_auto_upgrade: true,
      markets: [],
      active_ops: [],
      rev: 'r1',
      items: [
        {
          id: 'disabled-conn',
          name: '已停用',
          summary: '',
          version: '1.0.0',
          source: 'official',
          capabilities: ['connector'],
          enabled: false,
          status: 'disabled',
          auth_state: 'none',
          attention: false,
          updated_at: 1,
          settings_pages: [{ id: 'proxy-off', title: '停用代答', icon: 'wrench', replaces: 'proxy' }],
        },
        {
          id: 'active-conn',
          name: '已启用',
          summary: '',
          version: '1.0.0',
          source: 'official',
          capabilities: ['connector'],
          enabled: true,
          status: 'running',
          auth_state: 'signed_in',
          attention: false,
          updated_at: 2,
          settings_pages: [{ id: 'proxy-on', title: '插件代答设置', icon: 'wrench', replaces: 'proxy' }],
        },
      ],
    },
  );
  assert.deepEqual(fromPlugins, { pluginId: 'active-conn', pageId: 'proxy-on', title: '插件代答设置' });
  assert.equal(P.findProxyPluginPage({ tabs: [], feishu: '' }, null), null);

  // 2) 4 级模型绑定归一化与摘要展示
  assert.deepEqual(P.normalizeModelBinding('codex:gpt-5'), { harness: 'codex', model: 'gpt-5' });
  assert.deepEqual(
    P.normalizeModelBinding({ harness: 'claude', provider: 'official', model: 'opus', effort: 'high' }),
    { harness: 'claude', provider: 'official', model: 'opus', effort: 'high' },
  );
  const catalog = [
    {
      harness: 'claude',
      label: 'Claude Code',
      providers: [
        {
          id: 'official',
          label: '官方',
          models: [
            { id: 'opus', label: 'Claude Opus', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] },
          ],
        },
      ],
    },
  ];
  assert.equal(
    P.formatModelBindingLabel({ harness: 'claude', provider: 'official', model: 'opus', effort: 'high' }, catalog),
    'Claude Code · Claude Opus · high',
  );
  assert.equal(P.formatModelBindingLabel({}, catalog), '跟随默认模型');

  // 3) validateConfigSchema 支持顶层 object model_binding 判空与校验
  const schema = {
    type: 'object',
    required: ['default_model'],
    properties: {
      default_model: { type: 'object', title: '默认模型', format: 'model_binding' },
    },
  };
  assert.ok(P.validateConfigSchema(schema, { default_model: {} }).default_model);
  assert.deepEqual(P.validateConfigSchema(schema, { default_model: { harness: 'claude', model: 'opus' } }), {});
});

test('类别图标：市场按 category、已装按能力推，运行环境适配与内置扩展优先，配色不撞状态色', () => {
  const inst = (capabilities, extra = {}) => ({ source: 'private', version: '1.0.0', capabilities, ...extra });
  // 已装列表和详情页没有 category：按能力推，顺序同市场构建的缺省推断（渠道 > 模型 > 连接器 > 工具）
  assert.equal(P.pluginKindOf(inst(['connector', 'channel', 'workbench', 'declarative'])), 'channel');
  assert.equal(P.pluginKindOf(inst(['acp_agent', 'quota_source'])), 'agent');
  assert.equal(P.pluginKindOf(inst(['model_gateway', 'quota_source'])), 'agent');
  assert.equal(P.pluginKindOf(inst(['background_monitor'])), 'tool');
  assert.equal(P.pluginKindOf(inst(['connector'])), 'connector');
  assert.equal(P.pluginKindOf(inst(['declarative'])), 'tool');
  assert.equal(P.pluginKindOf(inst(['quota_source'])), 'tool');
  // 市场卡片用索引里写的 category，哪怕能力推出来不一样
  assert.equal(P.pluginKindOf(inst(['declarative'], { category: 'connector' })), 'connector');
  assert.equal(P.pluginKindOf(inst(['channel'], { category: 'tool' })), 'tool');
  // 运行环境适配、系统内置扩展先于 category
  assert.equal(P.pluginKindOf({ source: 'builtin', version: 'bundled', capabilities: ['core_hook', 'environment_adapter'] }), 'environment');
  assert.equal(P.pluginKindOf({ source: 'builtin', version: 'bundled', capabilities: ['core_hook'] }), 'extension');
  assert.equal(P.pluginKindOf(inst(['channel'], { version: 'bundled' })), 'extension');
  assert.equal(P.pluginKindOf(inst(['core_hook'], { category: 'tool' })), 'extension');

  // 六类各有名字；五类有底色且互不相同，系统扩展不上色；底色不用状态的橙、绿
  const kinds = ['channel', 'connector', 'tool', 'agent', 'environment', 'extension'];
  assert.deepEqual(Object.keys(P.PLUGIN_KIND_LABEL).sort(), [...kinds].sort());
  assert.equal(P.PLUGIN_KIND_HUE.extension, null);
  const hues = kinds.filter((k) => k !== 'extension').map((k) => P.PLUGIN_KIND_HUE[k]);
  assert.equal(new Set(hues).size, 5);
  for (const h of hues) assert.match(h, /^#[0-9A-F]{6}$/);
  for (const bad of ['#C2410C', '#4D7C0F', '#15803D']) assert.ok(!hues.includes(bad), `${bad} 容易和状态色混`);
});


// ---------- 登录弹窗会话、单行账号、行内配置与长枚举（插件登录协议） ----------

const flush = async () => {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
};

/** 记下发出的每条 plugin_op，按动作给预设回执；没给的动作回一个永不返回的 Promise（模拟卡住） */
function fakeSend(script) {
  const sent = [];
  const send = (payload, _ms, aborted) => {
    sent.push({ ...payload, aborted });
    const fn = script[payload.action];
    if (!fn) return new Promise(() => {});
    return Promise.resolve(fn(payload, sent));
  };
  return { sent, send };
}

const qrChallenge = (sid, extra = {}) => ({ session_id: sid, kind: 'qr', status: 'pending', interval_ms: 2000, qr: { size: 1, rows: ['1'] }, ...extra });

test('登录会话：父页面重渲染 3 次（换 3 次回调）只发 1 次 auth_start，旧结果不写进新一轮', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { sent, send } = fakeSend({ auth_start: () => ({ phase: 'done', data: qrChallenge('s1') }) });
  const views = [];
  const s = new PA.PluginAuthSession('demo', [{}], send, { onChange: (v) => views.push(v), onDone: () => {} });
  s.start();
  for (let i = 0; i < 3; i += 1) s.setListener({ onChange: (v) => views.push(v), onDone: () => {} });
  await flush();
  assert.equal(sent.filter((x) => x.action === 'auth_start').length, 1);
  assert.equal(s.current.phase, 'active');
  assert.equal(s.current.challenge.session_id, 's1');

  // 重新开始后，上一轮还在路上的结果按序号丢掉
  let release;
  const slow = new Promise((r) => { release = r; });
  let starts = 0;
  const s2 = new PA.PluginAuthSession('demo', [{}], (p) => {
    if (p.action !== 'auth_start') return new Promise(() => {});
    starts += 1;
    return starts === 1 ? slow : new Promise(() => {});
  }, { onChange: () => {}, onDone: () => {} });
  s2.start();
  s2.start();
  release({ phase: 'done', data: qrChallenge('old') });
  await flush();
  assert.equal(starts, 2);
  assert.equal(s2.current.phase, 'preparing');
  assert.notEqual(s2.current.challenge?.session_id, 'old');
  s.close();
  s2.close();
});

test('登录会话：15 秒没回应停下转圈、关弹窗取消后端会话、失败不排轮询', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const hung = fakeSend({ auth_cancel: () => ({ phase: 'done', data: { ok: true } }) });
  const s = new PA.PluginAuthSession('demo', [{ trackId: 'web' }], hung.send, { onChange: () => {}, onDone: () => {} });
  s.start();
  t.mock.timers.tick(PA.AUTH_STALL_MS - 1);
  assert.equal(s.current.phase, 'preparing');
  t.mock.timers.tick(1);
  assert.equal(s.current.phase, 'failed');
  assert.equal(s.current.problem.kind, 'stalled');
  assert.equal(s.current.problem.showLogs, true);
  s.close();
  await flush();
  const cancel = hung.sent.find((x) => x.action === 'auth_cancel');
  assert.deepEqual({ action: cancel.action, plugin_id: cancel.plugin_id, track_id: cancel.track_id }, { action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' });

  // 拿到会话后关弹窗：带 session_id 取消
  const live = fakeSend({
    auth_start: () => ({ phase: 'done', data: qrChallenge('s9') }),
    auth_cancel: () => ({ phase: 'done', data: { ok: true } }),
  });
  const s2 = new PA.PluginAuthSession('demo', [{}], live.send, { onChange: () => {}, onDone: () => {} });
  s2.start();
  await flush();
  s2.close();
  await flush();
  assert.equal(live.sent.find((x) => x.action === 'auth_cancel').session_id, 's9');

  // 插件说失败：终态，不再轮询，关弹窗也不用再取消
  const failed = fakeSend({
    auth_start: () => ({ phase: 'done', data: { session_id: 's3', kind: 'qr', status: 'failed', error: 'AttributeError: str', error_kind: 'tool_missing' } }),
  });
  const s3 = new PA.PluginAuthSession('demo', [{}], failed.send, { onChange: () => {}, onDone: () => {} });
  s3.start();
  await flush();
  t.mock.timers.tick(10_000);
  await flush();
  assert.equal(s3.current.phase, 'failed');
  assert.equal(s3.current.problem.title, '登录要用的辅助工具没装好');
  assert.equal(s3.current.problem.detail, 'AttributeError: str');
  assert.equal(failed.sent.filter((x) => x.action === 'auth_poll').length, 0);
  s3.close();
  assert.equal(failed.sent.filter((x) => x.action === 'auth_cancel').length, 0);
});

test('登录会话：几份凭证同一个弹窗连续走完，能沿用本机登录的那步自己秒过；设备授权一路轮询到成功', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let polls = 0;
  const { sent, send } = fakeSend({
    auth_start: (p) => (p.track_id === 'cli'
      ? { phase: 'done', data: { session_id: 'a1', kind: 'qr', status: 'confirmed', done: true } }
      : { phase: 'done', data: { session_id: 'b1', kind: 'device_code', status: 'pending', interval_ms: 1500, device_code: { verify_url: 'https://open.example.com/device', user_code: 'AB-12' } } }),
    auth_poll: () => {
      polls += 1;
      return polls < 2
        ? { phase: 'done', data: { session_id: 'b1', kind: 'device_code', status: 'pending', interval_ms: 1500, device_code: { verify_url: 'https://open.example.com/device' } } }
        : { phase: 'done', data: { session_id: 'b1', kind: 'qr', status: 'confirmed', done: true, account: '林屿' } };
    },
  });
  let doneWith = null;
  const steps = [{ trackId: 'cli', label: '读取消息' }, { trackId: 'web', label: '发消息' }];
  const s = new PA.PluginAuthSession('demo', steps, send, { onChange: () => {}, onDone: (a) => { doneWith = a; } });
  s.start();
  await flush();
  assert.equal(s.current.stepIndex, 1);
  assert.equal(s.current.stepCount, 2);
  assert.equal(s.current.challenge.kind, 'device_code');
  t.mock.timers.tick(1500);
  await flush();
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(s.current.phase, 'confirmed');
  assert.equal(doneWith, '林屿');
  assert.deepEqual(sent.filter((x) => x.action === 'auth_start').map((x) => x.track_id), ['cli', 'web']);
});

test('登录失败原因：按 error_kind 说中文，原文只进查看详情；没分类的给通用一句', () => {
  const net = PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error: 'ConnectionError: [Errno 111]', error_kind: 'network' });
  assert.equal(net.title, '本机连不上登录服务');
  assert.equal(net.detail, 'ConnectionError: [Errno 111]');
  assert.ok(!/Errno/.test(net.title + net.hint));
  const blocked = PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error_kind: 'policy_blocked', verify_url: 'https://open.example.com/approve' });
  assert.equal(blocked.actionUrl, 'https://open.example.com/approve');
  assert.equal(PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'expired' }).kind, 'expired');
  const plain = PA.authProblemOf(null, 'plugin_rpc timeout');
  assert.equal(plain.kind, 'unknown');
  assert.equal(plain.title, '登录没成功');
  assert.equal(plain.detail, 'plugin_rpc timeout');
  for (const kind of API.PLUGIN_AUTH_ERROR_KINDS) {
    assert.ok(PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error_kind: kind }).title);
  }
});

test('单行账号：几份凭证合成一句状态，登录只走缺的步骤，都在时重新登录走一遍', () => {
  const both = [
    { track_id: 'cli', label: '读取消息', state: 'signed_in', can_login: true, can_logout: false },
    { track_id: 'web', label: '发消息', state: 'signed_in', account: '林屿', can_login: true, can_logout: true },
  ];
  const ok = PA.accountSummaryOf(both);
  assert.equal(ok.state, '已登录 · 林屿');
  assert.equal(ok.tone, 'done');
  assert.equal(ok.loginLabel, '重新登录');
  assert.deepEqual(ok.steps.map((x) => x.trackId), ['cli', 'web']);
  assert.equal(ok.canLogout, true);

  const half = PA.accountSummaryOf([{ ...both[0], state: 'signed_out', hint: '本机命令行工具还没授权' }, both[1]]);
  assert.equal(half.state, '登录还差一步');
  assert.equal(half.hint, '本机命令行工具还没授权');
  assert.deepEqual(half.steps.map((x) => x.trackId), ['cli']);

  const expired = PA.accountSummaryOf([both[0], { ...both[1], state: 'expired' }]);
  assert.equal(expired.state, '登录已过期');
  assert.equal(expired.loginLabel, '重新登录');

  const none = PA.accountSummaryOf([{ track_id: 'default', label: '账号登录', state: 'signed_out', can_login: true, can_logout: true, login_label: '扫码登录' }]);
  assert.equal(none.state, '未登录');
  assert.equal(none.loginLabel, '扫码登录');
  assert.equal(none.canLogout, false);
});

test('详情页：长文字枚举改下拉、行内配置按路径取字段、深链指定登录步骤、auth_cancel 校验', () => {
  assert.equal(P.enumControlKind(['开', '关']), 'seg');
  assert.equal(P.enumControlKind(['关闭', '仅提醒与发信', '完整开启']), 'select');
  assert.equal(P.enumControlKind(['a', 'b', 'c', 'd', 'e']), 'select');

  const schema = {
    properties: {
      default_model: { type: 'string', title: '默认模型', format: 'model' },
      web_channel: { type: 'object', title: '网页', properties: { agent_prefix: { type: 'string', title: '前缀', default: '/agent' } } },
    },
  };
  assert.equal(P.schemaFieldAt(schema, 'web_channel.agent_prefix').title, '前缀');
  assert.equal(P.parsePluginsQuery(new URLSearchParams('action=login&track=web')).track, 'web');

  assert.ok(API.PLUGIN_WRITE_ACTIONS.includes('auth_cancel'));
  assert.deepEqual(SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', session_id: 'auth-1' }, '', ''), { action: 'auth_cancel', plugin_id: 'demo', session_id: 'auth-1' });
  assert.deepEqual(SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' }, '', ''), { action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' });
  assert.ok('error' in SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', session_id: 'bad id' }, '', ''));
});

// 把源码里每个 useEffect(...) 拆成 { body, deps }：按括号配对找到整段，依赖取最后一个 [...]
function effectsOf(src) {
  const out = [];
  let at = src.indexOf('useEffect(');
  while (at !== -1) {
    let depth = 0;
    let end = at + 'useEffect'.length;
    for (; end < src.length; end += 1) {
      const ch = src[end];
      if (ch === '(') depth += 1;
      else if (ch === ')') {
        depth -= 1;
        if (depth === 0) break;
      }
    }
    const block = src.slice(at, end + 1);
    const m = /,\s*\[([^\]]*)\]\s*\)$/u.exec(block);
    out.push({ body: block, deps: m ? m[1].split(',').map((d) => d.trim()).filter(Boolean) : null });
    at = src.indexOf('useEffect(', end);
  }
  return out;
}

test('插件弹窗：父页轮询重渲染和点“确认安装”都不重新预检，Esc 监听不带回调依赖', () => {
  const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'settings');
  const read = (name) => readFileSync(join(dir, name), 'utf8');
  const modals = read('PluginModals.tsx');

  // 触发预检的 effect 只跟着“打开”和预检函数本身（目标插件、版本、来源变了它才变）
  const previewEffects = effectsOf(modals).filter((e) => e.body.includes('runPreview()'));
  assert.equal(previewEffects.length, 1);
  assert.deepEqual(previewEffects[0].deps, ['open', 'runPreview']);
  const runPreviewDeps = /const runPreview = useCallback\([\s\S]*?\n {2}\}, \[([^\]]*)\]\);/u.exec(modals);
  assert.ok(runPreviewDeps);
  for (const bad of ['submitting', 'onClose', 'activeOp', 'stage']) {
    assert.equal(runPreviewDeps[1].includes(bad), false, `runPreview 不能依赖 ${bad}`);
  }
  // 晚到的旧预检回执丢掉，不覆盖新一轮
  assert.match(modals, /if \(seq !== previewSeqRef\.current\) return;/u);

  // 插件设置页各弹窗、抽屉：带初始化或拉数据的 effect 不把内联回调和“提交中”当依赖
  for (const name of ['PluginModals.tsx', 'PluginLogsDrawer.tsx', 'PluginDetail.tsx', 'PluginsTab.tsx', 'PluginSettingsPage.tsx']) {
    for (const e of effectsOf(read(name))) {
      if (!e.deps) continue;
      for (const bad of ['onClose', 'submitting', 'busy']) {
        assert.equal(e.deps.includes(bad), false, `${name} 有 effect 依赖 ${bad}：${e.body.slice(0, 80)}`);
      }
    }
  }
  // 弹窗与日志抽屉已统一迁至 Base UI Dialog/Drawer/Sheet 接管 Esc 与焦点，不再手写裸 createPortal 或 useEscapeClose
  assert.match(modals, /<Dialog[\s\S]*disablePointerDismissal=\{submitting\}/u);
  assert.match(modals, /<RouteCloseGuard /u);
  assert.doesNotMatch(modals, /createPortal/u);
  const logsDrawer = read('PluginLogsDrawer.tsx');
  assert.match(logsDrawer, /<Drawer open=\{open\}/u);
  assert.match(logsDrawer, /<RouteCloseGuard /u);
  assert.doesNotMatch(logsDrawer, /createPortal/u);
});

test('im_media（v85/v87）：网页服务端只放行 chat_id、msg_id、resource_key 齐全且 kind 为 image/sticker/file 的请求', () => {
  assert.ok(API.CONTRACT_VERSION >= 87);
  assert.ok(API.PLUGIN_READ_ACTIONS.includes('im_media'));
  const ok = SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'img_k1' }, '', '');
  assert.deepEqual(ok, { action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'img_k1', kind: 'image' });
  const okFile = SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'file_k1', kind: 'file' }, '', '');
  assert.deepEqual(okFile, { action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'file_k1', kind: 'file' });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'k', kind: 'video' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'k', file_path: '/etc/passwd' }, '', ''));
});

test('im_media（v91）：放行 variant（气泡 thumb、打开大图 full，不带的是旧页面）和取图 410/404 的 stale_image_id', () => {
  assert.ok(API.CONTRACT_VERSION >= 91);
  const base = { action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'img_k1' };
  assert.deepEqual(SP.pluginOpShape({ ...base, variant: 'thumb' }, '', ''), { ...base, kind: 'image', variant: 'thumb' });
  assert.deepEqual(SP.pluginOpShape({ ...base, variant: 'full' }, '', ''), { ...base, kind: 'image', variant: 'full' });
  const stale = 'a'.repeat(32);
  assert.deepEqual(SP.pluginOpShape({ ...base, stale_image_id: stale }, '', ''), { ...base, kind: 'image', stale_image_id: stale });
  assert.ok('error' in SP.pluginOpShape({ ...base, variant: 'huge' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ ...base, stale_image_id: '../x' }, '', ''));
});

test('im_send / im_reply（v87）：放行最多 9 个 uploads 附件并允许正文为空，正文和附件不能同时为空', () => {
  const f1 = { id: 'a'.repeat(32), name: 'shot.png', mime: 'image/png', size: 1234 };
  const ok = SP.pluginOpShape({
    action: 'im_send',
    plugin_id: 'demo',
    client_msg_id: 'cvm_1234',
    chat_id: 'c1',
    text: '',
    files: [f1],
  }, '', '');
  assert.deepEqual(ok.files, [f1]);
  assert.equal(ok.text, '');
  const okReply = SP.pluginOpShape({
    action: 'im_reply',
    plugin_id: 'demo',
    client_msg_id: 'cvm_5678',
    chat_id: 'c1',
    reply_to_msg_id: 'm1',
    files: [f1],
  }, '', '');
  assert.deepEqual(okReply.files, [f1]);
  assert.ok('error' in SP.pluginOpShape({
    action: 'im_send',
    plugin_id: 'demo',
    client_msg_id: 'cvm_1234',
    chat_id: 'c1',
    text: '   ',
  }, '', ''));
  assert.ok('error' in SP.pluginOpShape({
    action: 'im_send',
    plugin_id: 'demo',
    client_msg_id: 'cvm_1234',
    chat_id: 'c1',
    text: '',
    files: Array.from({ length: 10 }, (_, i) => ({ id: String(i).repeat(32).slice(0, 32), name: `f${i}.png`, mime: 'image/png', size: 10 })),
  }, '', ''));
  assert.ok('error' in SP.pluginOpShape({
    action: 'im_send',
    plugin_id: 'demo',
    client_msg_id: 'cvm_1234',
    chat_id: 'c1',
    text: '',
    files: [{ id: 'bad-id', name: 'x.png', mime: 'image/png', size: 10 }],
  }, '', ''));
});

test('子页状态行的链接：https 都能点，本机地址只在网页也从本机打开时能点', () => {
  assert.equal(P.statusLinkHref('https://board.example/me', 'covey.example'), 'https://board.example/me');
  assert.equal(P.statusLinkHref('http://127.0.0.1:7796/', '127.0.0.1'), 'http://127.0.0.1:7796/');
  assert.equal(P.statusLinkHref('http://localhost:7796/', 'localhost'), 'http://localhost:7796/');
  assert.equal(P.statusLinkHref('http://127.0.0.1:7796/', 'covey.example'), '');
  for (const bad of ['http://board.example/', 'javascript:alert(1)', 'file:///etc/passwd', 'not a url', '', undefined]) {
    assert.equal(P.statusLinkHref(bad, '127.0.0.1'), '', String(bad));
  }
});

test('权限清单把读家目录、发告警这类额外权限逐条说出来', () => {
  const out = P.plainPermissionLines([
    { key: 'network_hosts', title: '访问网络域名', detail: 'api.example.com' },
    { key: 'grant_home_read', title: '额外权限', detail: '可以读你家目录下各个工具自己的文件（比如各 Agent 的会话记录），只读不改' },
    { key: 'local_data', title: '读写本地数据目录', detail: '仅限该插件专属数据目录' },
  ]);
  assert.deepEqual(out.lines, ['可以读你家目录下各个工具自己的文件（比如各 Agent 的会话记录），只读不改']);
});

test('脱敏日志时间戳格式化：支持字符串浮点秒、整数秒、毫秒、ISO 与 HH:MM:SS', () => {
  const sampleSec = 1796811657.28;
  const expected = P.formatLogClock(sampleSec);
  assert.match(expected, /^\d{2}:\d{2}:\d{2}$/u);
  assert.equal(P.formatLogClock('1796811657.28'), expected);
  assert.equal(P.formatLogClock(' 1796811657 '), expected);
  assert.equal(P.formatLogClock(String(Math.floor(sampleSec * 1000))), expected);
  assert.equal(P.formatLogClock(new Date(sampleSec * 1000).toISOString()), expected);
  assert.equal(P.formatLogClock('09:15:42'), '09:15:42');
  assert.equal(P.formatLogClock(''), '--:--:--');
  assert.equal(P.formatLogClock('bad-ts'), 'bad-ts');
});

test('详情页启停乐观态、纯网页代答柔和说明与手机端分段框防溢出样式', () => {
  // 乐观切换与版本推进清理
  assert.equal(P.resolveOptimisticEnabled(true, null), true);
  const pendingOff = { target: false, baseRev: 'r1', pending: true };
  assert.equal(P.resolveOptimisticEnabled(true, pendingOff), false);
  assert.equal(P.shouldClearOptimisticToggle(true, pendingOff, 'r2'), false, '请求在途时不清理乐观态');
  const settledOff = { target: false, baseRev: 'r1', pending: false };
  assert.equal(P.shouldClearOptimisticToggle(true, settledOff, 'r1'), false, '快照未推进前保持乐观态避免回弹');
  assert.equal(P.shouldClearOptimisticToggle(false, settledOff, 'r2'), true, '服务端状态追平后清理乐观态');
  assert.equal(P.shouldClearOptimisticToggle(true, settledOff, 'r2'), true, '服务端推来更新版本时服从服务端真态');

  // 纯网页模式下代答子区给柔和说明，飞书模式下照常加载
  const proxyPage = { id: 'proxy', replaces: 'proxy' };
  const otherPage = { id: 'rules', replaces: '' };
  const notice = P.pluginPageUnavailableNotice(proxyPage, false);
  assert.ok(notice && notice.includes('飞书机器人'));
  assert.equal(P.pluginPageUnavailableNotice(proxyPage, true), null);
  assert.equal(P.pluginPageUnavailableNotice(proxyPage, undefined), null);
  assert.equal(P.pluginPageUnavailableNotice(otherPage, false), null);

  // 手机端脱敏日志抽屉与插件分段框放开固定高度并收齐 32px 按钮高
  const pluginsCss = readFileSync(new URL('../client/src/cv/plugins.css', import.meta.url), 'utf8');
  const phoneLayer = pluginsCss.split('@layer phone')[1] ?? '';
  assert.match(phoneLayer, /\.cv\.m \.plg-sheet \.st-seg/u);
  assert.match(phoneLayer, /\.cv\.m \.plg-seg\s*\{[^}]*height:\s*auto/u);
  assert.match(phoneLayer, /\.cv\.m \.plg-sheet \.st-seg button/u);
  assert.match(phoneLayer, /\.cv\.m \.plg-seg-btn\s*\{[^}]*height:\s*32px/u);
});

test('聚合搜索 im_search 校验契约与 opTrack 忽略拉图及搜索盲刷', () => {
  assert.equal(SP.isPluginHeavyReadAction('im_search'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_search'), true);
  assert.deepEqual(
    SP.pluginOpShape(
      {
        action: 'im_search',
        plugin_id: 'demo-im',
        query: '排期',
        limit: 25,
        include_bots: true,
        include_remote: false,
        chat_id: 'c_1',
      },
      '',
      '',
    ),
    {
      action: 'im_search',
      plugin_id: 'demo-im',
      query: '排期',
      limit: 25,
      include_bots: true,
      include_remote: false,
      chat_id: 'c_1',
    },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_search', plugin_id: 'demo-im', query: '   ' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_search', plugin_id: 'demo-im', query: 'a', limit: 31 }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_search', plugin_id: 'demo-im', query: 'a', extra: 1 }, '', ''));

  // opTrack：拉图片、拉头像与聚合搜索均不得触发 /api/plugins/index 盲刷
  for (const act of ['im_media', 'im_avatars', 'im_search']) {
    const plan = OT.pullPlan({ kind: 'plugin_op', payload: { action: act, plugin_id: 'demo-im' } });
    assert.deepEqual(plan, { all: [], follow: [] }, `${act} 不应触发插件索引回推`);
  }
});

test('话题群 im_threads / im_thread_messages 与本地消红点 im_mark_read 校验对称且不误入重读限流', () => {
  assert.equal(SP.isPluginHeavyReadAction('im_threads'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_threads'), true);
  assert.equal(SP.isPluginHeavyReadAction('im_thread_messages'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_thread_messages'), true);
  assert.equal(SP.isPluginHeavyReadAction('im_mark_read'), false, 'im_mark_read 绝不能进重读限流');
  assert.equal(SP.isPluginReadDedupeAction('im_mark_read'), false, 'im_mark_read 绝不能进读去重');

  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'im_threads', plugin_id: 'demo-im', entry_id: 'messages', chat_id: 'c_topic', limit: 20, after_thread_pos: 120 },
      '',
      '',
    ),
    { action: 'im_threads', plugin_id: 'demo-im', entry_id: 'messages', chat_id: 'c_topic', limit: 20, after_thread_pos: 120 },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_threads', plugin_id: 'demo-im', chat_id: 'c_topic', limit: 41 }, '', ''));

  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'im_thread_messages', plugin_id: 'demo-im', chat_id: 'c_topic', thread_id: 'omt_1', root_msg_id: 'om_1', limit: 30, after_thread_pos: 5 },
      '',
      '',
    ),
    { action: 'im_thread_messages', plugin_id: 'demo-im', chat_id: 'c_topic', thread_id: 'omt_1', root_msg_id: 'om_1', limit: 30, after_thread_pos: 5 },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_thread_messages', plugin_id: 'demo-im', chat_id: 'c_topic', thread_id: '' }, '', ''));

  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'im_mark_read', plugin_id: 'demo-im', entry_id: 'messages', chat_id: 'c_topic', read_pos: 120, read_ts: 1796000000 },
      '',
      '',
    ),
    { action: 'im_mark_read', plugin_id: 'demo-im', entry_id: 'messages', chat_id: 'c_topic', read_pos: 120, read_ts: 1796000000 },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_mark_read', plugin_id: 'demo-im', chat_id: 'c_topic', read_pos: -1 }, '', ''));

  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'cvm_topic_1', chat_id: 'c_topic', topic_title: '议题', text: '内容' },
      '',
      '',
    ),
    { action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'cvm_topic_1', chat_id: 'c_topic', topic_title: '议题', text: '内容' },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'cvm_topic_2', chat_id: 'c_topic', topic_title: 'x'.repeat(201), text: 'ok' }, '', ''));

  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'im_reply', plugin_id: 'demo-im', client_msg_id: 'cvm_rep_1', chat_id: 'c_grp', reply_to_msg_id: 'om_1', in_thread: true, thread_id: 'omt_1', sync_to_chat: true, text: '同步回复' },
      '',
      '',
    ),
    { action: 'im_reply', plugin_id: 'demo-im', client_msg_id: 'cvm_rep_1', chat_id: 'c_grp', reply_to_msg_id: 'om_1', in_thread: true, thread_id: 'omt_1', sync_to_chat: true, text: '同步回复' },
  );

  for (const act of ['im_threads', 'im_thread_messages', 'im_mark_read']) {
    const plan = OT.pullPlan({ kind: 'plugin_op', payload: { action: act, plugin_id: 'demo-im' } });
    assert.deepEqual(plan, { all: [], follow: [] }, `${act} 不应触发插件索引二次回拉`);
  }
});

test('im_messages around_pos 校验：仅放行正整数，拒绝 0、负数和非整数', () => {
  assert.deepEqual(
    SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: 120, limit: 30 }, '', ''),
    { action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: 120, limit: 30 },
  );
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: 0 }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: -3 }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: 1.5 }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'c_1', around_pos: '90' }, '', ''));
});

test('managed_list 通用区块：初始值、必填与枚举校验、状态 tone 映射和外链过滤', () => {
  assert.equal(P.managedListToneClass('ok'), 'done');
  assert.equal(P.managedListToneClass('warn'), 'wait');
  assert.equal(P.managedListToneClass('fail'), 'fail');
  assert.equal(P.managedListToneClass('unknown'), 'stop');

  const fields = [
    { name: 'source', label: '模型链接或 ID', type: 'text', required: true },
    { name: 'alias', label: '简称', type: 'text', value: 'demo' },
    {
      name: 'mode',
      label: '思考模式',
      type: 'select',
      options: [
        { value: 'auto', label: '自动' },
        { value: 'none', label: '关闭思考' },
      ],
    },
  ];
  assert.deepEqual(P.managedListInitialValues(fields), { source: '', alias: 'demo', mode: 'auto' });

  const missing = P.validateManagedListValues(fields, { source: '   ', alias: 'my-alias', mode: 'none' });
  assert.equal(missing.ok, false);
  assert.match(missing.error, /模型链接或 ID/);

  const badOpt = P.validateManagedListValues(fields, { source: 'https://models.example.com/a', alias: '', mode: 'bogus' });
  assert.equal(badOpt.ok, false);

  const ok = P.validateManagedListValues(fields, { source: '  https://models.example.com/a  ', alias: '  m1 ', mode: 'none' });
  assert.deepEqual(ok, { ok: true, payload: { source: 'https://models.example.com/a', alias: 'm1', mode: 'none' } });

  assert.equal(P.statusLinkHref('https://models.example.com/a', 'workbench.example'), 'https://models.example.com/a');
  assert.equal(P.statusLinkHref('http://127.0.0.1:8080/a', '127.0.0.1'), 'http://127.0.0.1:8080/a');
  assert.equal(P.statusLinkHref('http://127.0.0.1:8080/a', 'workbench.example'), '');
  assert.equal(P.statusLinkHref('javascript:alert(1)', '127.0.0.1'), '');
});

test('插件设置页 status 复制命令盒与 390px 窄屏长串防溢出样式守卫', () => {
  // statusCopySpec 规范化：空串和纯空白不渲染，按钮文案默认「复制命令」
  assert.equal(P.statusCopySpec({}), null);
  assert.equal(P.statusCopySpec({ copy_text: '' }), null);
  assert.equal(P.statusCopySpec({ copy_text: '   \n\t  ' }), null);
  assert.deepEqual(
    P.statusCopySpec({ copy_text: "  ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash  " }),
    { text: "ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash", label: '复制命令' },
  );
  assert.deepEqual(
    P.statusCopySpec({ copy_text: 'bash ~/.covey/install-mac-helper.sh', copy_label: '  复制安装命令 ' }),
    { text: 'bash ~/.covey/install-mac-helper.sh', label: '复制安装命令' },
  );
  assert.deepEqual(
    P.statusCopySpec({ copy_text: 'echo hi', copy_label: '   ' }),
    { text: 'echo hi', label: '复制命令' },
  );

  // 组件源码守卫：经全站 copyText({ readonly: true }) 复制并渲染命令盒
  const pageSrc = readFileSync(new URL('../client/src/cv/settings/PluginSettingsPage.tsx', import.meta.url), 'utf8');
  assert.match(pageSrc, /import \{ copyText \} from '@client\/src\/lib\/clipboard'/u);
  assert.match(pageSrc, /copyText\(text, \{ readonly: true \}\)/u);
  assert.match(pageSrc, /className="plg-copy-box"/u);
  assert.match(pageSrc, /className="plg-copy-cmd"/u);
  assert.match(pageSrc, /statusCopySpec\(field\)/u);

  // 样式守卫：@layer ui 长串折行、弹性收缩与命令盒；@layer phone 账号行与竖排命令盒；.st-wrap 禁横滑
  const pluginsCss = readFileSync(new URL('../client/src/cv/plugins.css', import.meta.url), 'utf8');
  const [uiLayer = '', phoneLayer = ''] = pluginsCss.split('@layer phone');
  for (const sel of [
    '.cv .plg-root .st-item-d',
    '.cv .plg-notice > span',
    '.cv .plg-banner > span',
    '.cv .plg-dh-t',
    '.cv .plg-fl-l',
    '.cv .plg-fl-h',
    '.cv .plg-field-err',
    '.cv .plg-rl-name',
    '.cv .plg-title-inline > span',
    '.cv .plg-page-hd > div',
    '.cv .plg-copy-box',
    '.cv .plg-copy-cmd',
  ]) {
    assert.ok(uiLayer.includes(sel), `plugins.css @layer ui 缺少 ${sel}`);
  }
  assert.match(uiLayer, /\.cv \.plg-copy-cmd\s*\{[^}]*font-family:\s*var\(--mono\)[^}]*white-space:\s*pre-wrap[^}]*overflow-wrap:\s*anywhere/su);
  assert.match(uiLayer, /\.cv \.plg-pill\s*\{[^}]*display:\s*inline-block[^}]*text-overflow:\s*ellipsis/su);
  assert.match(uiLayer, /\.cv \.plg-chip\s*\{[^}]*display:\s*inline-block[^}]*text-overflow:\s*ellipsis/su);
  assert.match(uiLayer, /\.cv \.plg-copy-btn > span\s*\{[^}]*overflow:\s*hidden[^}]*text-overflow:\s*ellipsis/su);
  assert.match(uiLayer, /\.cv \.plg-fr\s*\{[^}]*flex-wrap:\s*wrap/su);
  assert.match(uiLayer, /\.cv \.plg-fv\s*\{[^}]*min-width:\s*0[^}]*overflow-wrap:\s*anywhere/su);
  assert.match(uiLayer, /\.cv \.plg-fv > span:not\(\.plg-dot\)\s*\{[^}]*min-width:\s*0/su);
  assert.match(phoneLayer, /\.cv\.m \.plg-fv\s*\{[^}]*max-width:\s*100%/su);
  assert.match(phoneLayer, /\.cv\.m \.plg-fr > \.plg-fl\s*\{[^}]*flex:\s*1 1 120px/su);
  assert.match(phoneLayer, /\.cv\.m \.plg-copy-box\s*\{[^}]*flex-direction:\s*column[^}]*align-items:\s*stretch/su);

  const primCss = readFileSync(new URL('../client/src/cv/m/primitives.css', import.meta.url), 'utf8');
  assert.match(primCss, /\.cv\.m :is\([^)]*\.st-wrap[^)]*\)\{overflow-x:hidden/u);
});

test('im_chats 的 force_refresh：服务端只收布尔，为 true 时透传，发件箱不复用 2 秒内同参的读', async () => {
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', limit: 40, force_refresh: true }, '', ''), {
    action: 'im_chats',
    plugin_id: 'demo-im',
    limit: 40,
    force_refresh: true,
  });
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', force_refresh: false }, '', ''), {
    action: 'im_chats',
    plugin_id: 'demo-im',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', force_refresh: 'yes' }, '', ''));
  // 另外两条增量读参数照旧透传
  assert.equal(SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', chat_id: 'oc_1', after_msg_id: 'om_9' }, '', '').after_msg_id, 'om_9');
  assert.equal(SP.pluginOpShape({ action: 'im_threads', plugin_id: 'demo-im', chat_id: 'oc_1', after_thread_pos: 12 }, '', '').after_thread_pos, 12);

  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const seen = [];
  const db = {
    execute: async (q) => {
      const { sql } = dialect.sqlToQuery(q);
      seen.push(sql);
      if (/^insert into outbox/u.test(sql.trim())) return [{ seq: seen.length, op_id: `op${seen.length}`, state: 'new' }];
      return [];
    },
  };
  const store = new OutboxStore(db);
  const reused = (sqls) => sqls.some((x) => /acked_at > now\(\) - interval '2 seconds'/u.test(x));
  await store.addOutbox({ op_id: 'op_plain', kind: 'plugin_op', payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 40 } });
  assert.ok(reused(seen), '普通的列表读照旧先找 2 秒内同参的');
  seen.length = 0;
  await store.addOutbox({ op_id: 'op_force', kind: 'plugin_op', payload: { action: 'im_chats', plugin_id: 'demo-im', limit: 40, force_refresh: true } });
  assert.equal(reused(seen), false, '点刷新的不复用');
  assert.ok(seen.some((x) => /^insert into outbox/u.test(x.trim())));
});

test('聊天互动 6 个动作：网页服务端入参校验与 Bridge 对称，只读的进重读限流和 2 秒去重，写的不进', () => {
  const shape = (p) => SP.pluginOpShape({ plugin_id: 'demo-im', ...p }, '', '');
  // 只读：合并转发详情、表情图、已读状态
  assert.deepEqual(shape({ action: 'im_merge_forward', chat_id: ' c_1 ', msg_id: 'm_1' }), {
    action: 'im_merge_forward', plugin_id: 'demo-im', chat_id: 'c_1', msg_id: 'm_1',
  });
  assert.ok('error' in shape({ action: 'im_merge_forward', chat_id: 'c_1' }));
  assert.deepEqual(shape({ action: 'im_emojis', keys: ['SMILE', ' SMILE ', 'OK'] }), {
    action: 'im_emojis', plugin_id: 'demo-im', keys: ['SMILE', 'OK'],
  });
  assert.equal(API.PLUGIN_IM_EMOJI_KEYS_MAX, 64);
  assert.ok(!('error' in shape({ action: 'im_emojis', keys: Array.from({ length: 64 }, (_, i) => `k${i}`) })));
  for (const keys of [[], Array.from({ length: 65 }, (_, i) => `k${i}`), [''], [3], 'SMILE', ['x'.repeat(129)]]) {
    assert.ok('error' in shape({ action: 'im_emojis', keys }), JSON.stringify(keys));
  }
  assert.deepEqual(shape({ action: 'im_read_state', chat_id: 'c_1', msg_ids: ['m1', 'm1', 'm2'] }), {
    action: 'im_read_state', plugin_id: 'demo-im', chat_id: 'c_1', msg_ids: ['m1', 'm2'],
  });
  assert.deepEqual(shape({ action: 'im_read_state', chat_id: 'c_1', detail_msg_id: 'm1', cursor: 'p2' }), {
    action: 'im_read_state', plugin_id: 'demo-im', chat_id: 'c_1', detail_msg_id: 'm1', cursor: 'p2',
  });
  assert.ok('error' in shape({ action: 'im_read_state', chat_id: 'c_1' }), 'msg_ids 和 detail_msg_id 至少一个');
  assert.ok('error' in shape({ action: 'im_read_state', chat_id: 'c_1', msg_ids: ['m1'], cursor: 'p2' }), 'cursor 只跟 detail_msg_id');
  assert.ok('error' in shape({ action: 'im_read_state', chat_id: 'c_1', msg_ids: Array.from({ length: 51 }, (_, i) => `m${i}`) }));
  // 写：转发、撤回、编辑
  assert.deepEqual(
    shape({ action: 'im_forward', chat_id: 'c_1', msg_ids: ['m1', 'm2'], target_chat_ids: ['c_a', 'c_a', 'c_b'], mode: 'merge', comment: ' 看下 ', client_msg_id: 'cvm_f1' }),
    { action: 'im_forward', plugin_id: 'demo-im', chat_id: 'c_1', msg_ids: ['m1', 'm2'], target_chat_ids: ['c_a', 'c_b'], mode: 'merge', comment: '看下', client_msg_id: 'cvm_f1' },
  );
  const fwd = { action: 'im_forward', chat_id: 'c_1', msg_ids: ['m1'], target_chat_ids: ['c_a'], mode: 'single' };
  for (const bad of [
    { mode: 'copy' }, { mode: undefined }, { target_chat_ids: [] },
    { target_chat_ids: Array.from({ length: 11 }, (_, i) => `c${i}`) }, { msg_ids: Array.from({ length: 51 }, (_, i) => `m${i}`) },
    { comment: '长'.repeat(1001) }, { client_msg_id: 'bad id' }, { text: 'hi' },
  ]) {
    assert.ok('error' in shape({ ...fwd, ...bad }), JSON.stringify(bad));
  }
  assert.deepEqual(shape({ action: 'im_recall', chat_id: 'c_1', msg_id: 'm1' }), { action: 'im_recall', plugin_id: 'demo-im', chat_id: 'c_1', msg_id: 'm1' });
  assert.ok('error' in shape({ action: 'im_recall', chat_id: 'c_1', msg_id: 'm1', text: 'x' }));
  assert.deepEqual(
    shape({ action: 'im_edit', chat_id: 'c_1', msg_id: 'm1', text: '改了 @林屿', mentions: [{ id: 'u_lin', name: '林屿' }] }),
    { action: 'im_edit', plugin_id: 'demo-im', chat_id: 'c_1', msg_id: 'm1', text: '改了 @林屿', mentions: [{ id: 'u_lin', name: '林屿' }] },
  );
  for (const bad of [{ text: '  ' }, { text: 'a'.repeat(12 * 1024 + 1) }, { msg_id: '' }, { files: [] }]) {
    assert.ok('error' in shape({ action: 'im_edit', chat_id: 'c_1', msg_id: 'm1', text: 'x', ...bad }), JSON.stringify(bad).slice(0, 60));
  }
  for (const act of ['im_merge_forward', 'im_emojis', 'im_read_state']) {
    assert.equal(SP.isPluginReadAction(act), true, act);
    assert.equal(SP.isPluginHeavyReadAction(act), true, act);
    assert.equal(SP.isPluginReadDedupeAction(act), true, act);
  }
  for (const act of ['im_forward', 'im_recall', 'im_edit']) {
    assert.equal(SP.isPluginReadAction(act), false, `${act} 是写`);
    assert.equal(SP.isPluginReadDedupeAction(act), false, `${act} 绝不能被 2 秒去重吞掉`);
    assert.ok((API.PLUGIN_WRITE_ACTIONS).includes(act));
  }
});

test('聊天区 v93 的 6 个动作：链接预览、表情面板、会话资料、资料卡只读，置顶、免打扰是写；im_media 多收语音和视频', () => {
  const shape = (p) => SP.pluginOpShape({ plugin_id: 'demo-im', ...p }, '', '');
  const bad = (p) => 'error' in shape(p);

  // im_link_preview：去首尾空白，url 和 msg_id 都相同的只留第一条，保持先后；scheme 大小写不敏感、原样保留
  assert.deepEqual(
    shape({
      action: 'im_link_preview', entry_id: 'chat', chat_id: ' c_1 ',
      items: [
        { url: ' https://example.com/a ', msg_id: ' m1 ' },
        { url: 'https://example.com/a', msg_id: 'm1' },
        { url: 'HTTP://Example.com/b?q=1#x' },
        { url: 'https://example.com/a' },
      ],
    }),
    {
      action: 'im_link_preview', plugin_id: 'demo-im', entry_id: 'chat', chat_id: 'c_1',
      items: [{ url: 'https://example.com/a', msg_id: 'm1' }, { url: 'HTTP://Example.com/b?q=1#x' }, { url: 'https://example.com/a' }],
    },
  );
  assert.equal(API.PLUGIN_IM_LINK_PREVIEW_MAX, 50);
  assert.equal(API.PLUGIN_IM_LINK_URL_MAX_CHARS, 2048);
  const many = (n) => Array.from({ length: n }, (_, i) => ({ url: `https://example.com/${i}` }));
  assert.equal(shape({ action: 'im_link_preview', chat_id: 'c_1', items: many(50) }).items.length, 50);
  // 字数按码点数：2048 个码点（含汉字）收，多一个不收
  const head = 'https://e.cn/';
  const longest = head + '中'.repeat(2048 - head.length);
  assert.equal(shape({ action: 'im_link_preview', chat_id: 'c_1', items: [{ url: longest }] }).items[0].url, longest);
  for (const items of [
    [], 'https://example.com', many(51), ['https://example.com'], [{}], [{ url: 3 }], [{ url: '  ' }],
    [{ url: `${longest}中` }], [{ url: 'ftp://example.com/a' }], [{ url: 'javascript:alert(1)' }], [{ url: '//example.com' }],
    [{ url: 'https://' }], [{ url: 'https:///path' }], [{ url: 'https://?q' }], [{ url: 'https://exa mple.com' }],
    [{ url: 'https://example.com/a\nb' }], [{ url: 'https://example.com/\u0007' }], [{ url: 'https://example.com/\tx' }],
    [{ url: 'https://example.com', msg_id: '' }], [{ url: 'https://example.com', msg_id: 'm'.repeat(129) }],
    [{ url: 'https://example.com', msg_id: 7 }], [{ url: 'https://example.com', title: 'x' }],
  ]) {
    assert.ok(bad({ action: 'im_link_preview', chat_id: 'c_1', items }), JSON.stringify(items).slice(0, 80));
  }
  assert.ok(bad({ action: 'im_link_preview', items: many(1) }), 'chat_id 必填');
  assert.ok(bad({ action: 'im_link_preview', chat_id: 'c'.repeat(129), items: many(1) }));
  assert.ok(bad({ action: 'im_link_preview', chat_id: 'c_1', items: many(1), msg_id: 'm1' }), '多余的键不收');

  // im_emoji_catalog：只有插件和入口
  assert.deepEqual(shape({ action: 'im_emoji_catalog' }), { action: 'im_emoji_catalog', plugin_id: 'demo-im' });
  assert.deepEqual(shape({ action: 'im_emoji_catalog', entry_id: 'chat' }), { action: 'im_emoji_catalog', plugin_id: 'demo-im', entry_id: 'chat' });
  assert.ok(bad({ action: 'im_emoji_catalog', chat_id: 'c_1' }));
  assert.ok(bad({ action: 'im_emoji_catalog', entry_id: 'Bad Entry' }));

  // im_chat_info：chat_id 必填
  assert.deepEqual(shape({ action: 'im_chat_info', chat_id: ' c_1 ' }), { action: 'im_chat_info', plugin_id: 'demo-im', chat_id: 'c_1' });
  for (const p of [{}, { chat_id: '' }, { chat_id: '  ' }, { chat_id: 'c'.repeat(129) }, { chat_id: 3 }, { chat_id: 'c_1', user_id: 'u1' }]) {
    assert.ok(bad({ action: 'im_chat_info', ...p }), JSON.stringify(p).slice(0, 60));
  }

  // im_user_profile：user_id 必填，chat_id 可选
  assert.deepEqual(shape({ action: 'im_user_profile', user_id: ' u_1 ' }), { action: 'im_user_profile', plugin_id: 'demo-im', user_id: 'u_1' });
  assert.deepEqual(shape({ action: 'im_user_profile', user_id: 'u_1', chat_id: 'c_1' }), {
    action: 'im_user_profile', plugin_id: 'demo-im', user_id: 'u_1', chat_id: 'c_1',
  });
  for (const p of [{}, { chat_id: 'c_1' }, { user_id: '' }, { user_id: 'u'.repeat(129) }, { user_id: 'u_1', chat_id: 'c'.repeat(129) }, { user_id: 'u_1', msg_id: 'm1' }]) {
    assert.ok(bad({ action: 'im_user_profile', ...p }), JSON.stringify(p).slice(0, 60));
  }

  // im_set_pin / im_set_mute：chat_id 必填，开关必须是布尔，false 也照样带上
  for (const [action, flag, other] of [['im_set_pin', 'pinned', 'muted'], ['im_set_mute', 'muted', 'pinned']]) {
    for (const on of [true, false]) {
      assert.deepEqual(shape({ action, chat_id: 'c_1', [flag]: on }), { action, plugin_id: 'demo-im', chat_id: 'c_1', [flag]: on });
    }
    for (const p of [{ chat_id: 'c_1' }, { chat_id: 'c_1', [flag]: 'true' }, { chat_id: 'c_1', [flag]: 1 }, { [flag]: true },
      { chat_id: 'c'.repeat(129), [flag]: true }, { chat_id: 'c_1', [flag]: true, [other]: true }]) {
      assert.ok(bad({ action, ...p }), `${action} ${JSON.stringify(p).slice(0, 60)}`);
    }
  }

  // im_media：kind 多了 audio、media；variant 对它们和对 file 一样（照常校验、原样带上）
  assert.deepEqual(API.PLUGIN_IM_MEDIA_KINDS, ['image', 'sticker', 'file', 'audio', 'media']);
  const media = { action: 'im_media', chat_id: 'c_1', msg_id: 'm1', resource_key: 'r1' };
  for (const kind of API.PLUGIN_IM_MEDIA_KINDS) assert.equal(shape({ ...media, kind }).kind, kind);
  assert.equal(shape(media).kind, 'image', '不带 kind 的当图片');
  for (const kind of ['audio', 'media']) {
    assert.deepEqual(shape({ ...media, kind, variant: 'thumb' }), { ...shape({ ...media, kind: 'file', variant: 'thumb' }), kind });
    assert.ok(bad({ ...media, kind, variant: 'huge' }));
  }
  for (const kind of ['video', 'voice', '', 3]) assert.ok(bad({ ...media, kind }), String(kind));

  // 只读的进重读限流和 2 秒去重；写的不进
  for (const act of ['im_link_preview', 'im_emoji_catalog', 'im_chat_info', 'im_user_profile']) {
    assert.equal(SP.isPluginReadAction(act), true, act);
    assert.equal(SP.isPluginHeavyReadAction(act), true, act);
    assert.equal(SP.isPluginReadDedupeAction(act), true, act);
  }
  for (const act of ['im_set_pin', 'im_set_mute']) {
    assert.equal(SP.isPluginReadAction(act), false, `${act} 是写`);
    assert.equal(SP.isPluginHeavyReadAction(act), false, act);
    assert.equal(SP.isPluginReadDedupeAction(act), false, `${act} 绝不能被 2 秒去重吞掉`);
    assert.ok(API.PLUGIN_WRITE_ACTIONS.includes(act));
  }
});

test('聊天区 v95：Markdown 发送、搜索筛选和会话资源的服务端入参校验和 Bridge 对称，会话资源是只读且进重读限流和去重', () => {
  const shape = (p) => SP.pluginOpShape({ plugin_id: 'demo-im', ...p }, '', '');
  const bad = (p) => 'error' in shape(p);
  assert.ok(API.CONTRACT_VERSION >= 95);

  // format：markdown 才往下传，plain 和不带都不传；别的值不收
  const send = { action: 'im_send', client_msg_id: 'c1', chat_id: 'c_md', text: '**粗**' };
  assert.equal(shape({ ...send, format: 'markdown' }).format, 'markdown');
  assert.equal('format' in shape({ ...send, format: 'plain' }), false);
  assert.equal('format' in shape(send), false);
  assert.ok(bad({ ...send, format: 'html' }));
  assert.equal(shape({ action: 'im_reply', client_msg_id: 'c2', chat_id: 'c', reply_to_msg_id: 'm', text: 'x', format: 'markdown' }).format, 'markdown');
  assert.equal(shape({ action: 'im_edit', chat_id: 'c', msg_id: 'm', text: 'x', format: 'markdown' }).format, 'markdown');
  assert.ok(bad({ action: 'im_edit', chat_id: 'c', msg_id: 'm', text: 'x', format: 1 }));

  // im_search 筛选：带了筛选条件时 query 可以空；发送人去重、附件类型去重；时间是秒级非负整数且 from 不晚于 to
  assert.deepEqual(
    shape({ action: 'im_search', query: '', chat_id: 'c', sender_ids: ['u1', 'u1', 'u2'], time_from: 10, time_to: 20, attachment_types: ['file', 'doc', 'file'] }),
    { action: 'im_search', plugin_id: 'demo-im', query: '', chat_id: 'c', sender_ids: ['u1', 'u2'], time_from: 10, time_to: 20, attachment_types: ['file', 'doc'] },
  );
  assert.equal(shape({ action: 'im_search', query: '周报' }).query, '周报');
  for (const extra of [
    {}, { sender_ids: [] }, { sender_ids: Array.from({ length: 11 }, (_, i) => `u${i}`) }, { time_from: -1 }, { time_from: 1.5 },
    { time_from: '10' }, { time_from: 30, time_to: 20 }, { attachment_types: [] }, { attachment_types: ['zip'] }, { attachment_types: 'file' },
  ]) {
    assert.ok(bad({ action: 'im_search', query: '', ...extra }), JSON.stringify(extra));
  }

  // im_chat_resources：kind 是 file、media、doc、link；limit 最多 50；不收 attachment_types
  assert.deepEqual(
    shape({ action: 'im_chat_resources', entry_id: 'chat', chat_id: 'c1', kind: 'media', limit: 50, cursor: 'n1', sender_ids: ['u1'], time_to: 99 }),
    { action: 'im_chat_resources', plugin_id: 'demo-im', entry_id: 'chat', chat_id: 'c1', kind: 'media', limit: 50, cursor: 'n1', sender_ids: ['u1'], time_to: 99 },
  );
  assert.deepEqual(API.PLUGIN_IM_RESOURCE_KINDS, ['file', 'media', 'doc', 'link']);
  for (const p of [
    { chat_id: 'c1', kind: 'image' }, { kind: 'file' }, { chat_id: 'c1', kind: 'file', limit: 51 },
    { chat_id: 'c1', kind: 'file', attachment_types: ['file'] }, { chat_id: 'c1', kind: 'file', time_from: 5, time_to: 1 },
  ]) {
    assert.ok(bad({ action: 'im_chat_resources', ...p }), JSON.stringify(p));
  }
  assert.equal(SP.isPluginReadAction('im_chat_resources'), true);
  assert.equal(SP.isPluginHeavyReadAction('im_chat_resources'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_chat_resources'), true);
});

test('附件内联播放（v93）：能播放的类型和大小、单段 Range 三种写法、多段与别的单位回全量、不可满足回 416、按记下的段长跨段切片', async () => {
  const D = await import('../server/modules/workbench/workbench.download.ts');

  // 能不能内联：去掉参数、去空白、小写后在白名单里，且 0 < size ≤ 上限
  assert.equal(D.inlineMediaMime('audio/ogg; codecs=opus', 10), 'audio/ogg');
  assert.equal(D.inlineMediaMime(' Video/MP4 ', 10), 'video/mp4');
  assert.equal(D.inlineMediaMime('audio/mpeg', API.INLINE_MEDIA_MAX_BYTES), 'audio/mpeg');
  for (const [mime, size] of [['audio/mpeg', 0], ['audio/mpeg', API.INLINE_MEDIA_MAX_BYTES + 1], ['text/html', 10],
    ['image/svg+xml', 10], ['application/octet-stream', 10], ['video/mp4x', 10], ['', 10]]) {
    assert.equal(D.inlineMediaMime(mime, size), null, `${mime} ${size}`);
  }
  assert.equal(D.contentDisposition('inline', '语音 "1".ogg'), `inline; filename="__ _1_.ogg"; filename*=UTF-8''${encodeURIComponent('语音 "1".ogg')}`);
  assert.equal(D.contentDisposition('attachment', '全中文'), `attachment; filename="___"; filename*=UTF-8''${encodeURIComponent('全中文')}`);

  // 单段三种写法；终点超过末尾的截到末尾
  const size = 100;
  const ok = [
    ['bytes=0-9', 0, 9], ['bytes=90-', 90, 99], ['bytes=-10', 90, 99], ['bytes=-500', 0, 99],
    ['bytes=95-200', 95, 99], ['BYTES= 5-5 ', 5, 5], ['bytes=0-', 0, 99], ['bytes=99-99', 99, 99],
  ];
  for (const [header, start, end] of ok) assert.deepEqual(D.parseByteRange(header, size), { start, end }, header);
  // 不带、多段、别的单位：忽略 Range，回全量
  for (const header of [undefined, '', '  ', 'bytes=0-1,5-6', 'bytes=0-1, 5-', 'items=0-1']) {
    assert.equal(D.parseByteRange(header, size), 'full', String(header));
  }
  // 语法错、起点越界、-0、倒着的：416
  for (const header of ['bytes=100-', 'bytes=100-200', 'bytes=-0', 'bytes=5-3', 'bytes=abc', 'bytes=-', 'bytes=1.5-2', 'bytes=0-1 x', 'bytes=--1', 'bytes=']) {
    assert.equal(D.parseByteRange(header, size), 'unsatisfiable', header);
  }
  assert.equal(D.parseByteRange('bytes=0-', 0), 'unsatisfiable', '空文件取不到任何字节');

  // 按记下的段长切：三段 4、3、5 字节（不是等长）
  const file = Buffer.from('abcdefghijkl');
  const parts = [{ n: 0, bytes: 4 }, { n: 1, bytes: 3 }, { n: 2, bytes: 5 }];
  const bufs = [file.subarray(0, 4), file.subarray(4, 7), file.subarray(7, 12)];
  assert.deepEqual(D.planPartSlices(parts, 12, { start: 2, end: 5 }), [{ n: 0, from: 2, to: 4, bytes: 4 }, { n: 1, from: 0, to: 2, bytes: 3 }]);
  assert.deepEqual(D.planPartSlices(parts, 12, { start: 4, end: 6 }), [{ n: 1, from: 0, to: 3, bytes: 3 }], '正好一整段只读这一段');
  assert.deepEqual(D.planPartSlices(parts, 12, { start: 11, end: 11 }), [{ n: 2, from: 4, to: 5, bytes: 5 }], '只读最后一段');
  assert.equal(D.planPartSlices(parts, 12, { start: 0, end: 11 }).length, 3);
  // 任意起止都切得和整个文件的那一截一样
  for (let start = 0; start < 12; start += 1) {
    for (let end = start; end < 12; end += 1) {
      const got = Buffer.concat(D.planPartSlices(parts, 12, { start, end }).map((s) => bufs[s.n].subarray(s.from, s.to)));
      assert.deepEqual(got, file.subarray(start, end + 1), `${start}-${end}`);
    }
  }
  // 解析和切片连起来：最后 5 个字节跨两段
  const tail = D.parseByteRange('bytes=-5', 12);
  assert.deepEqual(D.planPartSlices(parts, 12, tail).map((s) => s.n), [2]);
  const mid = D.parseByteRange('bytes=3-7', 12);
  assert.deepEqual(D.planPartSlices(parts, 12, mid).map((s) => s.n), [0, 1, 2]);
  // 记录对不上就报错，不硬切
  assert.throws(() => D.planPartSlices([{ n: 0, bytes: 4 }, { n: 1, bytes: 3 }, { n: 2, bytes: 4 }], 12, { start: 0, end: 1 }), /对不上/u);
  assert.throws(() => D.planPartSlices([{ n: 0, bytes: 4 }, { n: 2, bytes: 8 }], 12, { start: 0, end: 1 }), /记录不对/u);
  assert.throws(() => D.planPartSlices([{ n: 0, bytes: 12 }, { n: 1, bytes: 0 }], 12, { start: 0, end: 1 }), /记录不对/u);
  assert.throws(() => D.planPartSlices(parts, 12, { start: 5, end: 12 }), /不在/u);
});

test('插件市场目录共享缓存（N1 / S-1 / S-2）：停留超 5 分钟重渲染不清空、刷新保留旧列表、强制重拉不被旧在途回执覆盖', async (t) => {
  const { registerHooks } = await import('node:module');
  const React = (await import('react')).default;
  const { renderToStaticMarkup } = await import('react-dom/server');

  const pending = [];
  let seq = 0;
  globalThis.__testCatalogSendOp = () => new Promise((resolve) => {
    seq += 1;
    pending.push({ id: seq, resolve });
  });

  registerHooks({
    resolve(specifier, context, next) {
      if (context.parentURL?.includes('usePluginCatalog.ts')) {
        if (specifier === '../sendOp') return { url: 'stub://catalog-send-op', shortCircuit: true };
        if (specifier === '@client/src/hooks/use-workbench') return { url: 'stub://catalog-workbench', shortCircuit: true };
        if (specifier === '@tanstack/react-query') return { url: 'stub://catalog-rq', shortCircuit: true };
      }
      return next(specifier, context);
    },
    load(url, context, next) {
      if (url === 'stub://catalog-send-op') {
        return { format: 'module', shortCircuit: true, source: 'export const sendOp = (...a) => globalThis.__testCatalogSendOp(...a);' };
      }
      if (url === 'stub://catalog-workbench') {
        return { format: 'module', shortCircuit: true, source: 'let n = 0; export const newOpId = () => `op-${++n}`;' };
      }
      if (url === 'stub://catalog-rq') {
        return { format: 'module', shortCircuit: true, source: 'export const useQueryClient = () => ({});' };
      }
      return next(url, context);
    },
  });

  let fakeNow = 1_797_000_000_000;
  t.mock.method(Date, 'now', () => fakeNow);

  const mod = await import('../client/src/cv/settings/usePluginCatalog.ts');
  const readHook = () => {
    let seen = null;
    function Probe() {
      seen = mod.usePluginCatalog(true, true);
      return null;
    }
    renderToStaticMarkup(React.createElement(Probe));
    return seen;
  };

  const makeCatalog = (names) => ({
    markets: [{ id: 'team', name: '私有源', kind: 'private', signature: 'verified', quarantined: false, count: names.length, synced_at: 1 }],
    items: names.map((name, i) => ({
      id: `p-${i + 1}`,
      name,
      summary: `${name}简介`,
      version: '1.0.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Covey',
      category: 'tool',
      capabilities: ['declarative'],
    })),
  });

  try {
    // 1) 首次拉取成功，并验证 5 分钟内缓存命中且不重发
    const p1 = mod.fetchPluginCatalog({}, false);
    assert.equal(pending.length, 1);
    pending.shift().resolve({ phase: 'done', message: '', data: makeCatalog(['外呼小助手', '云端连接器']) });
    await p1;

    const at0 = readHook();
    assert.deepEqual(at0.catalog.items.map((x) => x.name), ['外呼小助手', '云端连接器']);
    assert.equal(at0.loading, false);
    await mod.fetchPluginCatalog({}, false);
    assert.equal(pending.length, 0, '5 分钟内直接命中缓存不重发');

    // 2) N1：停留超过 5 分钟（快进 6 分钟）后触发组件重渲染，已有可安装列表不得消失
    fakeNow += mod.CATALOG_CACHE_MS + 60_000;
    const at6m = readHook();
    assert.deepEqual(
      at6m.catalog?.items.map((x) => x.name),
      ['外呼小助手', '云端连接器'],
      '超过 5 分钟后重渲染仍须保留已有目录',
    );
    assert.equal(at6m.loading, false);
    assert.equal(at6m.error, '');

    // 下次进入/搜索触发非强制拉取时，按过期后台重拉，且在途期间继续展示旧列表直到新数据返回
    const pStale = mod.fetchPluginCatalog({}, false);
    assert.equal(pending.length, 1, '超过 5 分钟后下次触发拉取应后台重拉');
    assert.deepEqual(readHook().catalog?.items.map((x) => x.name), ['外呼小助手', '云端连接器'], '后台重拉期间不清空旧列表');
    assert.equal(readHook().loading, true);

    // 3) S-2：旧在途请求（pStale）尚未返回时触发强制刷新，后者先返回后，前者再晚到绝不能覆盖新目录
    const pForce = mod.fetchPluginCatalog({}, true);
    assert.equal(pending.length, 2, '强制刷新发出新请求');
    const [reqOld, reqNew] = [pending.shift(), pending.shift()];

    reqNew.resolve({ phase: 'done', message: '', data: makeCatalog(['最新插件']) });
    await pForce;
    assert.deepEqual(readHook().catalog?.items.map((x) => x.name), ['最新插件']);
    assert.equal(readHook().loading, false);

    reqOld.resolve({ phase: 'done', message: '', data: makeCatalog(['过期旧插件']) });
    await pStale;
    assert.deepEqual(readHook().catalog?.items.map((x) => x.name), ['最新插件'], '迟到的旧回执不得覆盖已落地的最新目录');
    assert.equal(readHook().loading, false);

    // 4) S-1：点刷新市场或装完插件调用 clearPluginCatalogCache 后，列表仍保留；若重拉失败也不白屏
    mod.clearPluginCatalogCache();
    assert.deepEqual(readHook().catalog?.items.map((x) => x.name), ['最新插件'], '清缓存只标旧时间不清空已有列表');

    const pFail = mod.fetchPluginCatalog({}, true);
    assert.equal(pending.length, 1);
    assert.deepEqual(readHook().catalog?.items.map((x) => x.name), ['最新插件'], '刷新在途期间旧列表继续展示');
    pending.shift().resolve({ phase: 'failed', message: '网络暂时不通' });
    await pFail;
    const afterFail = readHook();
    assert.deepEqual(afterFail.catalog?.items.map((x) => x.name), ['最新插件'], '重拉失败后仍保留旧列表，不白屏');
    assert.equal(afterFail.loading, false);
    assert.equal(afterFail.error, '网络暂时不通');

    // 5) 裸英文 Axios/网络报错必须转成中文，不能直接把 Request failed with status code 403 露给用户
    const p403 = mod.fetchPluginCatalog({}, true);
    pending.shift().resolve({ phase: 'unsent', status: 403, message: 'Request failed with status code 403' });
    await p403;
    assert.doesNotMatch(readHook().error, /Request failed|status code|Network Error|timeout of/iu, '市场报错不能裸露英文 Axios 原文');
    assert.match(readHook().error, /权限|403/u);

    const p502 = mod.fetchPluginCatalog({}, true);
    pending.shift().resolve({ phase: 'unsent', status: 502, message: 'Request failed with status code 502' });
    await p502;
    assert.doesNotMatch(readHook().error, /Request failed|status code/iu);
    assert.match(readHook().error, /服务|不可用|502/u);

    const pNet = mod.fetchPluginCatalog({}, true);
    pending.shift().resolve({ phase: 'unsent', message: 'Network Error' });
    await pNet;
    assert.doesNotMatch(readHook().error, /Network Error/iu);
    assert.match(readHook().error, /网络|连不上/u);

    // 6) 托管版 client-toolkit 拦截器会把 HTTP 403 降级为 resolved response，workbench.ts 必须按 status >= 400 显式抛错
    const wbSrc = readFileSync(new URL('../client/src/api/workbench.ts', import.meta.url), 'utf8');
    assert.match(wbSrc, /res\.status\s*>=\s*400/u, 'postOutbox / fetchOutboxStatus 须拦截托管版降级兑现的 403 响应');
  } finally {
    delete globalThis.__testCatalogSendOp;
  }
});
