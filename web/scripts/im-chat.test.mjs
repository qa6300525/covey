// 工作台多 App 入驻壳层（样张 A）与通用 im_chat 客户端单测（U53）。
// 跑：npm run test:im-chat
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as WA from '../client/src/cv/workbenchApps.ts';
import * as IM from '../client/src/cv/imChat.ts';
import * as IQ from '../client/src/cv/imImageQueue.ts';
import * as ITC from '../client/src/cv/imTextClean.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';
import * as QS from '../client/src/cv/quickSwitch.ts';
import * as PM from '../client/src/cv/pageMotion.ts';
import * as SM from '../client/src/data/snapshotMerge.ts';
import { searchTerms } from '../shared/search.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

function samplePluginIndex() {
  return {
    items: [
      {
        id: 'team-chat',
        name: '团队聊天',
        version: '1.0.0',
        enabled: true,
        status: 'running',
        auth_state: 'ready',
        attention: false,
        workbench: [
          {
            entry_id: 'chat',
            title: '团队消息',
            short_title: '消息',
            icon: 'message-circle',
            template: 'im_chat',
            badge_mode: 'dot_or_count',
            capabilities: {
              list_chats: true,
              search_contacts: true,
              search_groups: true,
              open_dm: true,
              send_text: true,
              reply: true,
              mentions: true,
              dirty_hint_realtime: true,
            },
            badge: { text: '3', tone: 'accent' },
            dirty_rev: 5,
            description: '工作区实时对话',
          },
          {
            entry_id: 'inbox',
            title: '只读收件箱',
            short_title: '收件箱',
            icon: 'inbox',
            template: 'inbox_source',
            badge_mode: 'dot',
          },
        ],
      },
      {
        id: 'ops-suite',
        name: '运维套件',
        version: '1.2.0',
        enabled: true,
        status: 'running',
        auth_state: 'ready',
        attention: false,
        workbench: [
          {
            entry_id: 'alerts',
            title: '告警看板',
            short_title: '告警',
            icon: 'bell',
            template: 'dashboard',
            badge_mode: 'dot',
            badge: { tone: 'neutral' },
          },
          {
            entry_id: 'tickets',
            title: '工单队列',
            short_title: '工单',
            icon: 'list-checks',
            template: 'list_detail',
            badge_mode: 'count',
            badge: { text: '2', tone: 'wait' },
          },
          {
            entry_id: 'docs-link',
            title: '外部文档',
            short_title: '文档',
            icon: 'external-link',
            template: 'external_link',
            external_url: 'https://example.com/docs',
            open_external_label: '打开文档',
          },
          {
            entry_id: 'bad-link',
            title: '非法协议链接',
            short_title: '非法',
            icon: 'globe',
            template: 'external_link',
            external_url: 'javascript:alert(1)',
          },
          {
            entry_id: 'oncall',
            title: '值班告警',
            short_title: '值班',
            icon: 'shield',
            template: 'dashboard',
            badge_mode: 'dot_or_count',
            badge: { text: '!', tone: 'fail' },
          },
        ],
      },
      {
        id: 'disabled-app',
        name: '已停用插件',
        version: '0.1.0',
        enabled: false,
        status: 'stopped',
        auth_state: 'none',
        attention: false,
        workbench: [
          {
            entry_id: 'main',
            title: '停用入口',
            short_title: '停用',
            icon: 'grid',
            template: 'dashboard',
          },
        ],
      },
    ],
    summary: { total: 3, enabled: 2, running: 2, need_attention: 0 },
  };
}

test('workbenchApps：收集已启用入口、默认排除 inbox_source、过滤不安全外链', () => {
  const idx = samplePluginIndex();
  const apps = WA.collectWorkbenchApps(idx);
  // 排除 disabled-app 和 inbox_source，保留 6 个入口（含 external_link 但非法协议 externalUrl 归 null）
  assert.equal(apps.length, 6);
  assert.equal(apps.some((a) => a.pluginId === 'disabled-app'), false);
  assert.equal(apps.some((a) => a.template === 'inbox_source'), false);
  assert.equal(apps[0].key, 'team-chat/chat');
  assert.equal(apps[0].route, '/apps/team-chat/chat');
  assert.equal(apps[0].dirtyRev, 5);

  const docs = WA.findWorkbenchApp(idx, 'ops-suite', 'docs-link');
  assert.equal(docs?.externalUrl, 'https://example.com/docs');
  const bad = WA.findWorkbenchApp(idx, 'ops-suite', 'bad-link');
  assert.equal(bad?.externalUrl, null);

  const withInbox = WA.collectWorkbenchApps(idx, { includeInboxSource: true });
  assert.equal(withInbox.length, 7);
});

test('workbenchApps 防膨胀五件套：默认露前 3、最高级红点冒泡、选中隐藏项自动展开、本地排序与 ⌘K 穿透检索', () => {
  const apps = WA.collectWorkbenchApps(samplePluginIndex());
  assert.equal(WA.SIDEBAR_APPS_CAP, 3);

  // 默认前 3 露出，剩余 3 个折叠进「更多应用」，折叠区含 fail > wait > accent > neutral 最高级冒泡
  const part1 = WA.partitionWorkbenchApps(apps, 'team-chat/chat', false, WA.SIDEBAR_APPS_CAP);
  assert.equal(part1.top.length, 3);
  assert.equal(part1.hidden.length, 3);
  assert.equal(part1.activeInHidden, false);
  assert.equal(part1.effectiveMoreOpen, false);
  assert.equal(part1.bubbledBadge?.tone, 'fail');
  assert.equal(part1.bubbledBadge?.count, 1);

  // 选中第 6 个（隐藏项）自动展开
  const part2 = WA.partitionWorkbenchApps(apps, 'ops-suite/oncall', false, WA.SIDEBAR_APPS_CAP);
  assert.equal(part2.activeInHidden, true);
  assert.equal(part2.effectiveMoreOpen, true);

  // 调序：把第 6 个值班告警上移 1 位，顺序稳定生效
  const moved = WA.moveWorkbenchAppOrder(apps.map((a) => a.key), 'ops-suite/oncall', 'up');
  assert.equal(moved[moved.length - 2], 'ops-suite/oncall');
  const reordered = WA.orderWorkbenchApps(apps, ['ops-suite/oncall', 'team-chat/chat']);
  assert.equal(reordered[0].key, 'ops-suite/oncall');
  assert.equal(reordered[1].key, 'team-chat/chat');
  assert.equal(reordered.length, apps.length);

  // ⌘K 检索穿透折叠：能搜到藏在第 6 位的「值班告警」
  const hits = WA.matchWorkbenchApps(apps, searchTerms('值班'));
  assert.equal(hits.length, 1);
  assert.equal(hits[0].key, 'ops-suite/oncall');
});

test('工作签、分屏、手机动效、快照节拍与 ⌘K 完整接入 /apps/:pluginId/:entryId', () => {
  const path = WA.appRoutePath('team-chat', 'chat');
  assert.equal(path, '/apps/team-chat/chat');
  assert.deepEqual(WA.parseAppRoute('/apps/team-chat/chat'), {
    pluginId: 'team-chat',
    entryId: 'chat',
    key: 'team-chat/chat',
  });

  // WorkTabs
  const tab = WT.parseWorkRoute('/apps/team-chat/chat');
  assert.deepEqual(tab, { type: 'app', key: 'team-chat/chat' });
  assert.equal(WT.tabPath(tab), '/apps/team-chat/chat');
  const stored = WT.parseStoredTabs(JSON.stringify([{ type: 'app', key: 'team-chat/chat', preview: true }]));
  assert.deepEqual(stored, [{ type: 'app', key: 'team-chat/chat', preview: true }]);

  // 未传 appKeys 时保留 app 签，传入 appKeys 后清理停用应用
  const keptBeforeLoad = WT.pruneTabs(stored, new Set(), new Set(), undefined, true);
  assert.equal(keptBeforeLoad.length, 1);
  const prunedAfterDisable = WT.pruneTabs(stored, new Set(), new Set(), undefined, true, new Set(['other/app']));
  assert.equal(prunedAfterDisable.length, 0);

  // SplitLayout
  const pt = SL.parsePaneTarget('/apps/team-chat/chat?x=1');
  assert.deepEqual(pt, { kind: 'app', key: 'team-chat/chat', search: '?x=1' });
  assert.equal(SL.paneTargetPathname(pt), '/apps/team-chat/chat');
  assert.equal(SL.paneSlotKey(pt), 'dyn:app:team-chat/chat');
  assert.deepEqual(SL.targetToWorkTab(pt), { type: 'app', key: 'team-chat/chat', route: { search: '?x=1' } }, '标签记住自己停在哪（查询参数）');
  assert.deepEqual(SL.workTabToTarget(tab), { kind: 'app', key: 'team-chat/chat' });
  assert.deepEqual(SL.paneMoreCapabilities({ kind: 'app', canCopyLink: true }), {
    showButton: true,
    items: ['copyLink'],
  });

  // 手机二级全屏隐藏底栏 + 推入动效 + 应用页快照降频至 60 秒
  assert.equal(PM.hidePhoneTabs('/apps/team-chat/chat'), true);
  assert.equal(PM.motionOf('/lobby', '/apps/team-chat/chat', false, true), 'push');
  assert.equal(PM.motionOf('/apps/team-chat/chat', '/lobby', true, true), 'back');
  assert.equal(SM.pollPage('/apps/team-chat/chat'), 'app');
  assert.equal(SM.pagePollMs(SM.calibStart(), 'app', 1000, true), SM.APP_SNAPSHOT_POLL_MS);

  // ⌘K 接入应用（未传 apps 时不增加空分组，传入 apps 时命中折叠应用）
  const apps = WA.collectWorkbenchApps(samplePluginIndex());
  const secsNoApps = QS.quickSections({
    q: '',
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: null,
    now: 1_700_000_000,
  });
  assert.equal(secsNoApps.some((s) => s.key === 'apps'), false);

  const secsWithApps = QS.quickSections({
    q: '值班',
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: null,
    now: 1_700_000_000,
    apps,
  });
  const appSec = secsWithApps.find((s) => s.key === 'apps');
  assert.ok(appSec);
  assert.equal(appSec.items[0].title, '值班告警');
  assert.equal(appSec.items[0].to, '/apps/ops-suite/oncall');
});

test('imChat：client_msg_id 格式与唯一性、三态发信归一与 -32008 缺权限解析', () => {
  const id1 = IM.createClientMsgId();
  const id2 = IM.createClientMsgId();
  assert.match(id1, /^cvm_[0-9a-f]{24}$/u);
  assert.notEqual(id1, id2);

  // SENT / NOT_SENT / UNCERTAIN 三态解析
  const sent = IM.parseImSendResult(
    {
      outcome: 'SENT',
      msg_id: 'm1',
      chat_id: 'c1',
      created_at: 1700000100,
      replayed: false,
    },
    'done',
  );
  assert.equal(sent.outcome, 'SENT');
  assert.equal(sent.msgId, 'm1');
  assert.equal(sent.chatId, 'c1');
  assert.equal(sent.error, null);

  const notSent = IM.parseImSendResult(
    {
      outcome: 'NOT_SENT',
      error_code: '-32008',
      error_text: '缺少发送权限',
      missing_scopes: ['im:message:send_as_user'],
      reauth_hint: '请到插件详情页重新扫码授权',
      retryable: false,
    },
    'done',
  );
  assert.equal(notSent.outcome, 'NOT_SENT');
  assert.equal(notSent.error?.errorCode, '-32008');
  assert.equal(notSent.error?.isPermissionOrAuth, true);
  assert.deepEqual(notSent.error?.missingScopes, ['im:message:send_as_user']);

  const uncertain = IM.parseImSendResult(
    {
      outcome: 'UNCERTAIN',
      error_text: '网关超时',
    },
    'done',
  );
  assert.equal(uncertain.outcome, 'UNCERTAIN');
  assert.equal(uncertain.retryable, false);

  // 网络超时直接归 UNCERTAIN 且禁止自动重发
  const timeoutRes = IM.parseImSendResult(undefined, 'timeout');
  assert.equal(timeoutRes.outcome, 'UNCERTAIN');
  assert.equal(timeoutRes.retryable, false);

  const rateLimited = IM.extractRpcError({
    ok: false,
    error_code: '-32004',
    error_text: '请求频繁',
    retry_after_seconds: 15,
  });
  assert.equal(rateLimited?.errorCode, '-32004');
  assert.equal(rateLimited?.retryAfterSeconds, 15);
});

test('imChat：轮询节流（3s / 12s 脏提示退让 / 10s 列表 / 后台或切走 0 QPS）与 5 分钟成员缓存', () => {
  // 活跃且可见、无脏提示：当前会话 3s，列表 10s
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: 3000, listMs: 10_000 },
  );
  // 开启脏提示实时推送：当前会话静默退让到 12s
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: true, dirtyHintRealtime: true }),
    { msgMs: 12_000, listMs: 10_000 },
  );
  // 未选会话时只刷列表
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: false, dirtyHintRealtime: false }),
    { msgMs: null, listMs: 10_000 },
  );
  // 切后台或离开窗格立即停全部定时器（0 QPS）
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: false, active: true, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: null, listMs: null },
  );
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: false, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: null, listMs: null },
  );

  // 5 分钟按群成员缓存
  const t0 = 1_000_000;
  assert.equal(IM.isMemberCacheFresh(t0, t0 + 4 * 60 * 1000), true);
  assert.equal(IM.isMemberCacheFresh(t0, t0 + 5 * 60 * 1000), false);
});

test('imChat：@ 触发检测、成员点选替换、过期 mention 清理、高亮切分、消息合并与草稿格式化', () => {
  // @ 触发
  assert.deepEqual(IM.detectAtTrigger('请 @张', 4), { start: 2, end: 4, query: '张' });
  assert.equal(IM.detectAtTrigger('foo@bar', 7), null);
  assert.equal(IM.detectAtTrigger('@张三 好了', 6), null);

  // 点选成员与 mention 列表维护
  const picked = IM.applyMentionPick('请 @张', { start: 2, end: 4 }, { id: 'u1', name: '张三' }, []);
  assert.equal(picked.nextText, '请 @张三 ');
  assert.deepEqual(picked.nextMentions, [{ id: 'u1', name: '张三' }]);
  assert.equal(IM.pruneUnusedMentions('请 @张三 帮忙看下', picked.nextMentions).length, 1);
  assert.equal(IM.pruneUnusedMentions('请帮忙看下', picked.nextMentions).length, 0);

  // 高亮切分
  const segs = IM.splitMentionSegments('Hi @张三 请看 @所有人', [{ id: 'u1', name: '张三' }]);
  assert.equal(segs.filter((s) => s.isMention).length, 2);

  // 消息合并去重（prepend / append）
  const m1 = {
    msgId: 'm1',
    sender: { id: 'u1', name: '甲', kind: 'user', isSelf: false },
    msgType: 'text',
    text: '一',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 100,
    deleted: false,
    openUrl: null,
  };
  const m2 = {
    msgId: 'm2',
    sender: { id: 'u2', name: '乙', kind: 'user', isSelf: true },
    msgType: 'text',
    text: '二',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 200,
    deleted: false,
    openUrl: null,
  };
  const m1Updated = { ...m1, text: '一（新）' };
  const prepended = IM.mergeMessages([m2], [m1], 'prepend');
  assert.deepEqual(prepended.map((m) => m.msgId), ['m1', 'm2']);
  const appended = IM.mergeMessages(prepended, [m1Updated], 'append');
  assert.equal(appended[0].text, '一（新）');

  // 预填草稿格式
  const draft = IM.formatImMessageDraft({
    appTitle: '团队消息',
    chatTitle: '研发群',
    senderName: '乙',
    text: '二',
  });
  assert.ok(draft.includes('【团队消息 · 研发群】乙：'));
  assert.ok(draft.includes('二'));
});

test('imChat：本地临时气泡在服务端真消息回来时合并掉，不再出现“我”和本人姓名两条一样的气泡', () => {
  const msg = (over) => ({
    msgId: 'm0',
    sender: { id: 'u_self', name: '林屿', kind: 'user', isSelf: true },
    msgType: 'text',
    text: 'test',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 1_700_000_100,
    deleted: false,
    openUrl: null,
    ...over,
  });
  const older = msg({ msgId: 'm_old', sender: { id: 'u2', name: '乙', kind: 'user', isSelf: false }, text: '好拉胯', createdAt: 1_699_000_000 });
  // 发信回执没带服务端 msg_id：临时气泡还挂着 local_ 编号
  const local = msg({ msgId: 'local_cvm_1', sender: { id: 'self', name: '我', kind: 'user', isSelf: true }, localStatus: 'sent', clientMsgId: 'cvm_' + 'a'.repeat(24), statusNote: '已发出' });
  const server = msg({ msgId: 'om_real_1', createdAt: 1_700_000_101 });
  const appended = IM.mergeMessages([older, local], [server], 'append');
  assert.deepEqual(appended.map((m) => m.msgId), ['m_old', 'om_real_1']);
  assert.equal(appended[1].sender.name, '林屿');
  assert.equal(appended[1].localStatus, undefined);

  // 整页替换也一样；还没回流的临时气泡留着（含已发出的），没发出的不会被同字消息认领
  const pending = msg({ msgId: 'local_cvm_2', text: '第二句', localStatus: 'sending', createdAt: 1_700_000_200 });
  const failed = msg({ msgId: 'local_cvm_3', text: 'test', localStatus: 'not_sent', createdAt: 1_700_000_300 });
  const replaced = IM.mergeMessages([older, local, pending, failed], [older, server], 'replace');
  assert.deepEqual(replaced.map((m) => m.msgId), ['m_old', 'om_real_1', 'local_cvm_2', 'local_cvm_3']);

  // 很久以前同样文字的旧消息不会认领刚发的气泡；别人发的同字消息也不会
  const ancient = msg({ msgId: 'om_ancient', createdAt: 1_600_000_000 });
  const other = msg({ msgId: 'om_other', sender: { id: 'u2', name: '乙', kind: 'user', isSelf: false } });
  const kept = IM.mergeMessages([local], [ancient, other], 'append');
  assert.deepEqual(kept.map((m) => m.msgId), ['om_ancient', 'om_other', 'local_cvm_1']);

  // 服务端回显 client_msg_id 时按它认领；新消息插在没认领的临时气泡前面
  const echoed = IM.parseImMessagesResult({ messages: [{ msg_id: 'om_echo', sender: { id: 'u_self', name: '林屿', is_self: true }, text: '改过的字', client_msg_id: local.clientMsgId }] });
  assert.equal(echoed.messages[0].clientMsgId, local.clientMsgId);
  assert.deepEqual(IM.mergeMessages([local, pending], echoed.messages, 'append').map((m) => m.msgId), ['om_echo', 'local_cvm_2']);
});

test('imChat：切回会话先显示缓存，后台最新一页和缓存接上就保留更早历史，断档就整页换新', () => {
  const m = (id, ts) => ({ msgId: id, sender: { id: 'u', name: '甲', kind: 'user', isSelf: false }, msgType: 'text', text: id, mentions: [], threadId: '', attachments: [], createdAt: ts, deleted: false, openUrl: null });
  const cached = [m('a', 1), m('b', 2), m('c', 3)];
  const joined = IM.mergeRefresh(cached, [m('c', 3), m('d', 4)]);
  assert.deepEqual(joined.messages.map((x) => x.msgId), ['a', 'b', 'c', 'd']);
  assert.equal(joined.keptOlder, true);
  const gap = IM.mergeRefresh(cached, [m('x', 9), m('y', 10)]);
  assert.deepEqual(gap.messages.map((x) => x.msgId), ['x', 'y']);
  assert.equal(gap.keptOlder, false);
  assert.deepEqual(IM.mergeRefresh(cached, []).messages.map((x) => x.msgId), ['a', 'b', 'c']);

  const mem = new IM.ImChatMemory();
  mem.putList('app/one', 'all', { chats: [], nextCursor: '', hasMore: false, rev: 'r1' });
  assert.equal(mem.list('app/one', 'all').rev, 'r1');
  assert.equal(mem.list('app/one', 'dm'), undefined);
  for (let i = 0; i < IM.IM_THREAD_CACHE_MAX + 5; i += 1) {
    mem.putThread('app/one', `c${i}`, { messages: [], nextCursor: '', hasMore: false, latestMsgId: '' });
  }
  assert.equal(mem.thread('app/one', 'c0'), undefined);
  assert.ok(mem.thread('app/one', `c${IM.IM_THREAD_CACHE_MAX + 4}`));
  assert.equal(mem.thread('app/two', 'c1'), undefined);
});

test('imChat：图片附件带 resource_key、im_media 回执只认图片编号、占位正文不重复画、顶栏没有工程文案', () => {
  const parsed = IM.parseImMessagesResult({
    messages: [{ msg_id: 'm1', sender: { id: 'u', name: '甲' }, text: '[图片]', attachments: [{ kind: 'image', summary: '[图片]', resource_key: 'img_k1' }] }],
  });
  assert.equal(parsed.messages[0].attachments[0].resourceKey, 'img_k1');
  assert.equal(IM.isAttachmentPlaceholder('[图片]', parsed.messages[0].attachments), true);
  assert.equal(IM.isAttachmentPlaceholder('看这张 [图片]', parsed.messages[0].attachments), false);
  assert.equal(IM.isAttachmentPlaceholder('[图片]', []), false);

  assert.deepEqual(IM.parseImMediaResult({ image_id: 'ab'.repeat(16), w: 640, h: 480, mime: 'image/png' }).image, { id: 'ab'.repeat(16), w: 640, h: 480 });
  assert.equal(IM.parseImMediaResult({ image_id: '../etc/passwd' }).image, null);
  const limited = IM.parseImMediaResult({ ok: false, error_code: 'rate_limited', error_text: '图片正在排队上传，稍后再看', retry_after_seconds: 3 });
  assert.equal(limited.error.errorCode, 'rate_limited');
  assert.equal(limited.error.retryAfterSeconds, 3);
  assert.notEqual(IM.mediaKey('a', 'c', 'm', 'k1'), IM.mediaKey('a', 'c', 'm', 'k2'));

  const chat = readCv('ImChatApp.tsx');
  const hook = readCv('useImChat.ts');
  for (const gone of [
    '摘要占位', '脏提示加速', '已连脏提示', '幂等键', '四层幂等防重', '远端搜索', 'im-day-div',
    '看消息不标已读', '不会标成已读', '不标已读）', '已按群缓存', '仅声明只读浏览权限', '只读浏览模式', 'im-readonly-pill',
  ]) {
    assert.equal(chat.includes(gone) || hook.includes(gone), false, `不该再有：${gone}`);
  }
  assert.equal(hook.includes('shortKey'), false, '发出后不再显示 cvm_ 内部编号');
  assert.ok(chat.includes('<SentImages images='));
  assert.ok(hook.includes("action: 'im_media'"));
});

test('imChat v86：会话行带头像 key、@我、最后发送人和人数；文件夹行记住排在谁后面，旧页面跳过它；首页带置顶', () => {
  const parsed = IM.parseImChatsResult({
    chats: [
      { row_kind: 'folder', folder_id: 'f_top', title: '收起来的', unread_hint: 'dot', mention_chats: 0, unread_chats: 0 },
      { chat_id: 'c1', chat_type: 'group', title: '工具链讨论', avatar_key: 'av1', mention: 'me', last_sender_name: '林可',
        last_snippet: '卡片能直接看吗', unread_hint: 'count', unread_count: 5, muted: true, member_count: 86 },
      { row_kind: 'folder', folder_id: 'f1', title: '折叠的会话', unread_hint: 'dot', mention_chats: 8, unread_chats: 45 },
      { chat_id: 'd1', chat_type: 'dm', title: '周远', last_snippet: '好', mention: 'oops' },
    ],
    pinned: [{ chat_id: 'p1', title: '评测周会', avatar_key: 'av_p1' }],
    has_more: false,
  });
  assert.deepEqual(parsed.chats.map((c) => c.chatId), ['c1', 'd1']);
  const c1 = parsed.chats[0];
  assert.equal(c1.avatarKey, 'av1');
  assert.equal(c1.mention, 'me');
  assert.equal(c1.memberCount, 86);
  assert.equal(c1.muted, true);
  assert.equal(parsed.chats[1].mention, 'none', '不认识的 mention 当没有');
  assert.deepEqual(parsed.folders.map((f) => [f.folderId, f.afterChatId]), [['f_top', ''], ['f1', 'c1']]);
  assert.deepEqual(parsed.pinned.map((c) => c.chatId), ['p1']);
  assert.equal(IM.parseImChatsResult({ chats: [] }).pinned, null, '没带 pinned 时不清掉已有的置顶');

  assert.equal(IM.chatPreview(c1), '林可：卡片能直接看吗');
  assert.equal(IM.chatPreview(parsed.chats[1]), '好', '私聊不写发送人');
  assert.equal(IM.chatPreview({ ...c1, lastSnippet: '', subtitle: '群简介' }), '', '没有最后一条时不拿群简介凑');
  assert.deepEqual(IM.folderPreview(parsed.folders[1]), { mention: '[8个会话有人@你]', rest: '45个会话有新消息' });

  assert.deepEqual(IM.filterChatsLocal(parsed.chats, 'unread').map((c) => c.chatId), ['c1']);
  assert.deepEqual(IM.filterChatsLocal(parsed.chats, 'mention').map((c) => c.chatId), ['c1']);
  assert.equal(IM.imListView('all', 'f1'), 'folder:f1');
  assert.equal(IM.imListView('unread'), 'unread');

  const av = IM.parseImAvatarsResult({ avatars: [{ key: 'av1', image_id: 'abcdef0123456789' }, { key: 'bad', image_id: '../x' }], missing: ['av2'] });
  assert.deepEqual([...av.avatars.entries()], [['av1', 'abcdef0123456789']]);
  assert.deepEqual(av.missing, ['av2']);
  const mem = new IM.ImChatMemory();
  mem.putAvatar('app', 'av1', 'abcdef0123456789');
  assert.equal(mem.avatar('app', 'av1'), 'abcdef0123456789');
  assert.equal(mem.avatar('other', 'av1'), undefined, '头像编号按应用分开记');
});

test('imChat v86：消息不管插件给的是新到旧还是旧到新，都按发出时间从旧到新画，同一时刻保持原顺序，本页临时气泡在最后', () => {
  const msg = (id, ts, extra = {}) => ({ msg_id: id, sender: { id: 'u', name: '甲' }, text: id, created_at: ts, ...extra });
  const desc = IM.parseImMessagesResult({ messages: [msg('m3', 300), msg('m2', 200), msg('m1', 100)] });
  assert.deepEqual(desc.messages.map((m) => m.msgId), ['m1', 'm2', 'm3']);
  assert.equal(desc.latestMsgId, 'm3', '没给 latest_msg_id 时取最新的一条');
  const tie = IM.orderMessages(IM.parseImMessagesResult({ messages: [msg('a', 100), msg('b', 100), msg('c', '')] }).messages);
  assert.deepEqual(tie.map((m) => m.msgId), ['a', 'b', 'c'], '同一时刻和没时间的都不乱跳');
  const local = { ...desc.messages[0], msgId: 'local_x', localStatus: 'sending', createdAt: 50 };
  assert.deepEqual(IM.orderMessages([local, ...desc.messages]).map((m) => m.msgId), ['m1', 'm2', 'm3', 'local_x']);
  const older = IM.parseImMessagesResult({ messages: [msg('m0', 50), msg('m-1', 10)] }).messages;
  assert.deepEqual(IM.mergeMessages(desc.messages, older, 'prepend').map((m) => m.msgId), ['m-1', 'm0', 'm1', 'm2', 'm3']);
  const fresh = IM.parseImMessagesResult({ messages: [msg('m5', 500), msg('m4', 400)] }).messages;
  assert.deepEqual(IM.mergeMessages(desc.messages, fresh, 'append').map((m) => m.msgId), ['m1', 'm2', 'm3', 'm4', 'm5']);
});

test('imChat v86：列表时间今天写时分、昨天写昨天、一周内写星期几、今年写几月几日、更早写年/月/日', () => {
  const now = Date.UTC(2026, 11, 9, 4, 0, 0) / 1000; // 上海 12-09 12:00（星期三）
  assert.equal(IM.listWhen(now - 3600, now), '11:00');
  assert.equal(IM.listWhen(now - 86400, now), '昨天');
  assert.equal(IM.listWhen(now - 3 * 86400, now), '星期日');
  assert.equal(IM.listWhen(now - 30 * 86400, now), '11月9日');
  assert.equal(IM.listWhen(Date.UTC(2025, 0, 2, 4) / 1000, now), '2025/1/2');
  assert.equal(IM.listWhen('', now), '');
  assert.equal(IM.listWhen((now - 3600) * 1000, now), '11:00', '毫秒时间戳也认');
});

test('聊天页 v86：会话行照常见聊天软件排，置顶架、文件夹原地进入、头像走网页图片、操作条悬停才出现', () => {
  const chat = readCv('ImChatApp.tsx');
  for (const marker of ['data-testid="im-pin-shelf"', 'data-testid={`im-folder-row-', 'data-testid="im-folder-back"', 'useImImageBlob',
    'im-av-num', 'im-at-mark', 'BellOff', "cap: 'filter_unread'", "cap: 'filter_mention'", 'acts-on']) {
    assert.ok(chat.includes(marker), `缺少：${marker}`);
  }
  assert.equal(chat.includes("c.chatType !== 'dm' ? <span className=\"im-mini-tag short\">群</span>"), false, '不再给群挂“群”字标签');
  const hook = readCv('useImChat.ts');
  assert.ok(hook.includes("action: 'im_avatars'"));
  assert.ok(hook.includes("...(folderId ? { folder: folderId } : {})"));
  const css = readCv('imChat.css');
  assert.ok(css.includes('.cv .im-msg-item:hover .im-msg-acts'));
  assert.ok(css.includes('.cv.m .im-msg-item.acts-on .im-msg-acts'));
});

test('开源边界：样张 A 与通用聊天新增文件零品牌词、样式零裸 hex 与 var(--accent)', () => {
  for (const name of [
    'workbenchApps.ts',
    'WorkbenchIcon.tsx',
    'imChat.ts',
    'imImagePrep.ts',
    'ImCardView.tsx',
    'ImInteractions.tsx',
    'ImCollabStrip.tsx',
    'ImSearchDrawer.tsx',
    'useImChat.ts',
    'ImChatApp.tsx',
    'WorkbenchAppPage.tsx',
    'imChat.css',
  ]) {
    const src = readCv(name);
    assert.equal(src.includes('飞书'), false, `${name} 不得含品牌词`);
    assert.equal(/feishu|lark/iu.test(src), false, `${name} 不得含品牌词`);
  }
  const css = readCv('imChat.css');
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(css), false, 'imChat.css 不得含裸 hex');
  assert.equal(css.includes('var(--accent)'), false, 'imChat.css 不得使用 var(--accent)');
  assert.ok(css.includes('.cv.has-plat-badge .im-composer-bar'), '浮标避让应走局部 padding-right');
});

test('imChat v87：卡片与摘要卡归一化、安全链接过滤、0 ms 本地优先秒搜、日期分隔、5 分钟合并与置顶折叠汇总', () => {
  // 1. ImCard 归一化与不安全链接剥离
  const parsedMsgs = IM.parseImMessagesResult({
    messages: [
      {
        msg_id: 'm_card',
        sender: { id: 'b1', name: '助手', kind: 'bot', is_self: false },
        msg_type: 'interactive',
        text: '发布卡片',
        created_at: 1_700_000_000,
        card: {
          header: { title: '发布完成', tone: 'green', open_url: 'mailto:ops@example.com', tags: [{ text: '已通过', tone: 'green' }] },
          blocks: [
            { type: 'markdown', content: '- **状态**：`OK`' },
            { type: 'fields', items: [{ markdown: '**分支**\nmain', short: true }] },
            { type: 'table', table: { columns: ['项', '结果'], rows: [['单测', '通过']], page_size: 10 } },
            {
              type: 'actions',
              items: [
                { label: '打开', url: 'https://example.com/ok', style: 'primary' },
                { label: '拦截', url: 'javascript:alert(1)' },
              ],
            },
          ],
          needs_source_app: true,
        },
        summary_card: {
          variant: 'forward',
          title: '排期讨论',
          url: 'https://example.com/f/1',
          count: 3,
          previews: [{ sender: '林屿', text: '下午发版' }],
        },
      },
    ],
  });
  const card = parsedMsgs.messages[0]?.card;
  assert.ok(card);
  assert.equal(card.header?.openUrl, 'mailto:ops@example.com');
  assert.equal(card.blocks[3].type, 'actions');
  if (card.blocks[3].type === 'actions') {
    assert.equal(card.blocks[3].items[0].url, 'https://example.com/ok');
    assert.equal(card.blocks[3].items[1].url, undefined);
  }
  assert.equal(parsedMsgs.messages[0]?.summaryCard?.variant, 'forward');
  assert.equal(parsedMsgs.messages[0]?.summaryCard?.previews?.length, 1);

  // 2. im_media(kind='file') 回执
  const mf = IM.parseImMediaFileResult({ file_id: 'ab'.repeat(12), name: 'spec.pdf', mime: 'application/pdf', size: 1024 });
  assert.equal(mf.file?.fileId, 'ab'.repeat(12));
  assert.equal(IM.parseImMediaFileResult({ file_id: '../bad' }).file, null);

  // 3. 0 ms 本地优先检索 + 关键词高亮 + 普通消息链接切分
  const c1 = {
    chatId: 'c1', chatType: 'group', title: '研发核心群', subtitle: '', avatarFallback: '研', avatarKey: 'av1',
    mention: 'none', lastSenderName: '林屿', muted: false, external: false, unreadHint: 'count', unreadCount: 3,
    lastSnippet: '文档发群里了', lastTs: 200, dirty: false, openUrl: null,
  };
  const c2 = {
    chatId: 'c2', chatType: 'dm', title: '林屿', subtitle: '研发团队', avatarFallback: '林', avatarKey: 'av2',
    mention: 'none', lastSenderName: '', muted: true, external: false, unreadHint: 'count', unreadCount: 5,
    lastSnippet: '好的', lastTs: 100, dirty: false, openUrl: null,
  };
  const localHits = IM.searchLocalSnapshot('研发', { chats: [c2], pinned: [c1] });
  assert.deepEqual(localHits.map((c) => c.chatId), ['c1', 'c2']);
  assert.equal(localHits[0].matchSource, 'local');

  const hl = IM.highlightQuerySegments('研发核心群', '核心');
  assert.deepEqual(hl, [{ text: '研发', hit: false }, { text: '核心', hit: true }, { text: '群', hit: false }]);

  const segs = IM.splitMessageSegments('请 @林屿 看 https://example.com/a?x=1，谢谢', [{ id: 'u1', name: '林屿' }]);
  assert.equal(segs.some((s) => s.kind === 'mention' && s.text === '@林屿'), true);
  assert.equal(segs.some((s) => s.kind === 'url' && s.href === 'https://example.com/a?x=1'), true);

  // 4. 日期分隔与 5 分钟同人消息合并
  const now = Date.UTC(2026, 11, 9, 4, 0, 0) / 1000;
  assert.equal(IM.dateDividerLabel(now - 60, now), '今天');
  assert.equal(IM.dateDividerLabel(now - 86400, now), '昨天');
  const baseMsg = (id, ts, over = {}) => ({
    msgId: id, sender: { id: 'u1', name: '林屿', kind: 'user', isSelf: false, avatarKey: '' },
    msgType: 'text', text: id, mentions: [], threadId: '', attachments: [], createdAt: ts, deleted: false, openUrl: null, ...over,
  });
  assert.equal(IM.shouldMergeMessages(baseMsg('m1', now - 120), baseMsg('m2', now - 60)), true);
  assert.equal(IM.shouldMergeMessages(baseMsg('m1', now - 400), baseMsg('m2', now - 60)), false, '超过 5 分钟不合并');
  assert.equal(IM.shouldMergeMessages(baseMsg('m1', now - 120), baseMsg('m2', now - 60, { replyTo: { msgId: 'm0', senderName: '甲', snippet: 'x' } })), false, '引用回复不合并');
  assert.equal(IM.shouldMergeMessages(baseMsg('m1', now - 120), baseMsg('m2', now - 60, { card })), false, '卡片消息不合并');

  // 5. 多行置顶网格折叠与折叠项红/灰未读汇总
  const pins = Array.from({ length: 12 }, (_, i) => ({
    ...c1,
    chatId: `p${i}`,
    title: `置顶${i}`,
    muted: i < 10 ? false : i === 10,
    unreadHint: i >= 9 ? 'count' : 'none',
    unreadCount: i === 9 ? 2 : i === 10 ? 7 : i === 11 ? 4 : 0,
  }));
  const collapsed = IM.computePinnedCollapse(pins, 5, { expanded: false, rows: 2, pinnedTotal: 12 });
  assert.equal(collapsed.visible.length, 9);
  assert.equal(collapsed.hidden.length, 3);
  assert.equal(collapsed.showExpand, true);
  assert.equal(collapsed.hiddenUnread, 6);
  assert.equal(collapsed.hiddenAllMuted, false);

  const mutedPins = pins.map((p) => ({ ...p, muted: true }));
  const collapsedMuted = IM.computePinnedCollapse(mutedPins, 5, { expanded: false, rows: 2 });
  assert.equal(collapsedMuted.hiddenUnread, 13);
  assert.equal(collapsedMuted.hiddenAllMuted, true);

  const expanded = IM.computePinnedCollapse(pins, 5, { expanded: true, rows: 2 });
  assert.equal(expanded.visible.length, 12);
  assert.equal(expanded.showCollapse, true);

  // 6. 聊天页 v87 结构标记核验
  const chat = readCv('ImChatApp.tsx');
  for (const marker of ['data-testid="im-pin-toggle"', 'data-testid="im-date-div"', 'data-testid="im-act-copy"',
    'data-testid="im-tool-image"', 'data-testid="im-tool-file"', 'data-testid="im-drop-overlay"', '<ImCardView']) {
    assert.ok(chat.includes(marker), `缺少：${marker}`);
  }
});

test('聚合搜索 im_search、发信回执直带 message/chat_summary 与按气泡队列连发不锁输入框', () => {
  // 1) im_search 聚合解析（联系人 + 群 + 消息正文片段去重与截断）
  const parsed = IM.parseImSearchResult({
    contacts: [{ contact_id: 'u_1', name: '林屿', kind: 'user', has_chatted: true }],
    chats: [{ chat_id: 'c_1', chat_type: 'group', title: '架构群' }],
    messages: [
      { msg_id: 'm1', chat_id: 'c_1', chat_title: '架构群', chat_type: 'group', sender_name: '林屿', snippet: '排期已定', created_at: 1796000001 },
      { msg_id: 'm1', chat_id: 'c_1', chat_title: '架构群', sender_name: '林屿', snippet: '重复跳过', created_at: 1796000001 },
      { msg_id: 'm2', chat_id: 'c_2', chat_name: '测试私聊', chat_type: 'dm', sender: { name: '我' }, text: 'A'.repeat(300), created_at: 1796000002 },
    ],
    source: 'merged',
    has_more: false,
  });
  assert.equal(parsed.error, null);
  assert.equal(parsed.contacts.length, 1);
  assert.equal(parsed.chats.length, 1);
  assert.equal(parsed.messages.length, 2);
  assert.equal(parsed.messages[0].snippet, '排期已定');
  assert.equal(parsed.messages[1].chatTitle, '测试私聊');
  assert.ok(parsed.messages[1].snippet.endsWith('…'));

  // 2) im_send 回执直带标准化 message 与 chat_summary，支持原地认领与列表置顶
  const sent = IM.parseImSendResult(
    {
      outcome: 'SENT',
      msg_id: 'om_99',
      chat_id: 'c_2',
      created_at: 1796000050,
      message: {
        msg_id: 'om_99',
        sender: { id: 'u_me', name: '我', kind: 'user', is_self: true },
        msg_type: 'text',
        text: '连发第一句',
        created_at: 1796000050,
      },
      chat_summary: {
        chat_id: 'c_2',
        chat_type: 'dm',
        title: '林屿',
        last_snippet: '连发第一句',
        last_ts: 1796000050,
      },
    },
    'done',
  );
  assert.equal(sent.outcome, 'SENT');
  assert.equal(sent.message?.msgId, 'om_99');
  assert.equal(sent.message?.text, '连发第一句');
  assert.equal(sent.chatSummary?.lastSnippet, '连发第一句');
  const existingChats = IM.parseImChatsResult({
    chats: [
      { chat_id: 'c_1', chat_type: 'group', title: '架构群', last_snippet: '旧消息', last_ts: 1796000010 },
      { chat_id: 'c_2', chat_type: 'dm', title: '林屿', avatar_key: 'av_lin', last_snippet: '更早', last_ts: 1796000005 },
    ],
  }).chats;
  const reordered = IM.applySentChatSummary(existingChats, sent.chatSummary);
  assert.deepEqual(reordered.map((c) => c.chatId), ['c_2', 'c_1']);
  assert.equal(reordered[0].avatarKey, 'av_lin', '原地合并应保留既有头像 key');
  assert.equal(reordered[0].lastSnippet, '连发第一句');

  // 3) 聊天页解锁发送中禁用输入框、接入聊天记录搜索分组与 /api/plugins/dirty 长轮询
  const chat = readCv('ImChatApp.tsx');
  assert.equal(chat.includes('disabled={im.sending || !canSendText}'), false, '发送中不得全局锁死输入框');
  assert.ok(chat.includes('disabled={!canSendText}'));
  assert.ok(chat.includes('data-testid={`im-search-msg-row-${hit.msgId}`}'));
  assert.ok(chat.includes('<span>聊天记录</span>'));
  const hook = readCv('useImChat.ts');
  assert.ok(hook.includes("action: 'im_search'"));
  assert.ok(hook.includes('fetchPluginsDirty'));
  assert.ok(hook.includes('applySentChatSummary'));
});

test('imChat 轻量 IndexedDB 热缓存：按 (account, appKey) 隔离、Top 60 线程上限、脱敏、登出清空与禁存静默降级', async () => {
  // 1) 无 indexedDB 环境（Node 默认）下静默降级不抛错
  assert.equal(await IM.hydrateImListFromIdb('acct_1', 'demo-im/messages', 'all'), null);
  assert.equal(await IM.persistImListToIdb('acct_1', 'demo-im/messages', 'all', {
    chats: [], folders: [], pinned: [], nextCursor: '', hasMore: false, rev: 'r1',
  }), false);

  // 2) 账号隔离、本地线程正文检索与按插件清理
  const s1 = IM.imCacheScope('acct_A', 'demo-im/messages');
  const s2 = IM.imCacheScope('acct_B', 'demo-im/messages');
  assert.notEqual(s1, s2);
  IM.imChatMemory.putThread(s1, 'c_1', {
    messages: [
      {
        msgId: 'm_loc_1',
        sender: { id: 'u1', name: '林屿', kind: 'user', isSelf: false, avatarKey: '' },
        msgType: 'text',
        text: '明早十点评审提速方案',
        mentions: [],
        threadId: '',
        attachments: [],
        createdAt: 1796000300,
        deleted: false,
        openUrl: null,
      },
      {
        msgId: 'local_cvm_1',
        sender: { id: 'self', name: '我', kind: 'user', isSelf: true, avatarKey: '' },
        msgType: 'text',
        text: '发送中未落定',
        mentions: [],
        threadId: '',
        attachments: [],
        localFiles: [{ id: 'f1', name: 'a.png', mime: 'image/png', size: 12 }],
        createdAt: 1796000310,
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
      },
    ],
    nextCursor: '',
    hasMore: false,
    latestMsgId: 'm_loc_1',
  });
  const localHits = IM.searchLocalCachedMessages('提速方案', s1, []);
  assert.equal(localHits.length, 1);
  assert.equal(localHits[0].msgId, 'm_loc_1');
  assert.equal(IM.searchLocalCachedMessages('提速方案', s2, []).length, 0, '跨账号不得串出缓存消息');

  // 3) 脱敏裁剪：剥离未落定本地气泡与本地文件，截断超长正文
  const cleanThread = IM.sanitizeImThreadForCache(IM.imChatMemory.thread(s1, 'c_1'));
  assert.equal(cleanThread.messages.length, 1);
  assert.equal(cleanThread.messages[0].msgId, 'm_loc_1');
  assert.equal(cleanThread.messages[0].localStatus, undefined);
  assert.equal(cleanThread.messages[0].localFiles, undefined);

  // 4) 登出清理：只清指定插件，不影响其他插件；all=true 全清
  IM.imChatMemory.putAvatar(s1, 'av1', 'a'.repeat(32));
  IM.imChatMemory.putAvatar(IM.imCacheScope('acct_A', 'other-im/messages'), 'av2', 'b'.repeat(32));
  await IM.clearImChatCache({ pluginId: 'demo-im' });
  assert.equal(IM.imChatMemory.thread(s1, 'c_1'), undefined);
  assert.equal(IM.imChatMemory.avatar(s1, 'av1'), undefined);
  assert.equal(IM.imChatMemory.avatar(IM.imCacheScope('acct_A', 'other-im/messages'), 'av2'), 'b'.repeat(32));
  await IM.clearImChatCache({ all: true });
  assert.equal(IM.imChatMemory.avatar(IM.imCacheScope('acct_A', 'other-im/messages'), 'av2'), undefined);

  // 5) 真实 IndexedDB 事务路径：Top 20 线程淘汰、字节硬上限淘汰、按插件与全量清空、内存计数无全表扫描、隐私模式抛错退回内存
  const rows = new Map();
  let getAllCount = 0;
  const makeFakeIdb = (failOpen = false) => ({
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        if (failOpen) {
          req.onerror?.();
          return;
        }
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore() {},
          transaction(_storeName, mode) {
            let scheduled = false;
            const finishTx = () => {
              if (scheduled || mode !== 'readwrite') return;
              scheduled = true;
              queueMicrotask(() => tx.oncomplete?.());
            };
            const tx = {
              oncomplete: null,
              onerror: null,
              onabort: null,
              objectStore() {
                return {
                  get(k) {
                    const r = { result: rows.get(k), onsuccess: null, onerror: null };
                    queueMicrotask(() => r.onsuccess?.());
                    return r;
                  },
                  put(rec) {
                    rows.set(rec.key, rec);
                    finishTx();
                  },
                  delete(k) {
                    rows.delete(k);
                    finishTx();
                  },
                  clear() {
                    rows.clear();
                    finishTx();
                  },
                  getAll() {
                    getAllCount += 1;
                    const r = { result: [...rows.values()], onsuccess: null, onerror: null };
                    queueMicrotask(() => {
                      r.onsuccess?.();
                      finishTx();
                    });
                    return r;
                  },
                };
              },
            };
            return tx;
          },
        };
        req.result = db;
        req.onupgradeneeded?.();
        req.onsuccess?.();
      });
      return req;
    },
  });
  const origIdb = globalThis.indexedDB;
  try {
    globalThis.indexedDB = makeFakeIdb(false);
    const cache = new IM.ImHotIdbCache(4 * 1024 * 1024);
    const scope = IM.imCacheScope('acct_idb', 'demo-im/messages');
    getAllCount = 0;
    for (let i = 1; i <= 63; i += 1) {
      await cache.put({
        key: `thread\n${scope}\nc_${i}`,
        kind: 'thread',
        scope,
        pluginId: 'demo-im',
        payload: { messages: [], nextCursor: '', hasMore: false, latestMsgId: `m_${i}` },
      });
    }
    assert.ok(getAllCount <= 1, `内存计数应去掉每次 put 的全表扫描，实际 getAll=${getAllCount}`);
    const keptThreads = [...rows.values()].filter((r) => r.kind === 'thread');
    assert.equal(keptThreads.length, 60, '每个 (account, appKey) 仅保留最近 Top 60 会话线程');
    assert.equal(rows.has(`thread\n${scope}\nc_1`), false);
    assert.equal(rows.has(`thread\n${scope}\nc_63`), true);

    // 持久化头像与图片映射（上限 2000 条）
    const avId1 = 'a'.repeat(32);
    const avId2 = 'b'.repeat(32);
    const imgId1 = 'c'.repeat(32);
    const rawMap = {
      avatars: [
        ['av_1', avId1],
        ['av_2', avId2],
        ['bad_id', 'not-hex'],
      ],
      media: [
        ['c_1\nm_1\nimg_1', { id: imgId1, w: 800, h: 600 }],
      ],
    };
    const cleanedMap = IM.sanitizeImMediaMapForCache(rawMap, 2000);
    assert.equal(cleanedMap.avatars.length, 2);
    assert.equal(cleanedMap.media.length, 1);
    const overCap = {
      avatars: Array.from({ length: 1800 }, (_, i) => [`av_${i}`, `${i.toString(16).padStart(32, '0')}`]),
      media: Array.from({ length: 500 }, (_, i) => [`m_${i}`, { id: `${(i + 5000).toString(16).padStart(32, '0')}`, w: 100, h: 100 }]),
    };
    const cappedMap = IM.sanitizeImMediaMapForCache(overCap, 2000);
    assert.equal(cappedMap.avatars.length + cappedMap.media.length, 2000);
    assert.equal(await cache.put({
      key: `media_map\n${scope}`,
      kind: 'media_map',
      scope,
      pluginId: 'demo-im',
      payload: cleanedMap,
    }), true);
    const loadedMap = await cache.get(`media_map\n${scope}`);
    assert.deepEqual(loadedMap, cleanedMap);

    // 字节预算上限测试（1 KiB 预算下写入大线程自动淘汰旧线程）
    const tight = new IM.ImHotIdbCache(1024);
    rows.clear();
    for (let i = 1; i <= 5; i += 1) {
      await tight.put({
        key: `thread\n${scope}\nbig_${i}`,
        kind: 'thread',
        scope,
        pluginId: 'demo-im',
        payload: { messages: [], nextCursor: 'x'.repeat(350), hasMore: false, latestMsgId: `m_${i}` },
      });
    }
    const totalBytes = [...rows.values()].reduce((acc, r) => acc + r.bytes, 0);
    assert.ok(totalBytes <= 1024, `总字节 ${totalBytes} 不得超过预算 1024`);

    // 禁用/隐私模式下静默降级不抛错
    globalThis.indexedDB = makeFakeIdb(true);
    const broken = new IM.ImHotIdbCache();
    assert.equal(await broken.get('any'), null);
    assert.equal(await broken.put({
      key: 'k',
      kind: 'list',
      scope,
      pluginId: 'demo-im',
      payload: { chats: [], folders: [], pinned: [], nextCursor: '', hasMore: false, rev: 'r' },
    }), false);
  } finally {
    globalThis.indexedDB = origIdb;
  }
});

test('居中系统消息条折叠、话题群模型解析、普通群话题根防误判与纯本地消红点联动', () => {
  // 1) 系统消息识别、大群英文免打扰中文兜底与同日连续折叠
  const baseTs = 1_796_000_000;
  const sysMsgs = IM.parseImMessagesResult({
    messages: [
      { msg_id: 's1', sender: { id: '', name: '系统消息', kind: 'system' }, msg_type: 'system', system_type: 1500, text: 'This is a large group. Notifications are turned off to avoid distractions.', created_at: baseTs + 1 },
      { msg_id: 's2', sender: { id: '', name: '系统消息', kind: 'system' }, msg_type: 'system', system_type: 1500, text: 'This is a large group. Notifications are turned off to avoid distractions.', created_at: baseTs + 2 },
      { msg_id: 's3', sender: { id: '', name: '系统消息', kind: 'system' }, msg_type: 'system', system_type: 1500, text: '当前群成员较多，已自动开启免打扰', created_at: baseTs + 3 },
      { msg_id: 'm1', sender: { id: 'u1', name: '林屿', kind: 'user' }, msg_type: 'text', text: '普通消息带默认 thread_id', thread_id: 'm1', thread_msg_type: 0, reply_count: 0, created_at: baseTs + 10 },
      { msg_id: 'm2', sender: { id: 'u2', name: '张骞', kind: 'user' }, msg_type: 'text', text: '真正的话题根消息', thread_id: 'omt_2', thread_msg_type: 1, reply_count: 4, thread_preview_avatars: ['av1', 'av2'], latest_reply_ts: baseTs + 50, created_at: baseTs + 20 },
    ],
  }).messages;

  const rows = IM.groupDisplayMessages(sysMsgs);
  assert.equal(rows.length, 3, '连续 3 条同类系统消息应折叠为 1 行');
  assert.equal(rows[0].kind, 'system');
  assert.equal(rows[0].text, '当前群成员较多，已自动开启免打扰');
  assert.equal(rows[0].count, 3);
  assert.equal(rows[1].kind, 'message');
  assert.equal(IM.isTopicRootMessage(rows[1].message), false, '普通消息自带 threadId===msgId 且无回复不得误判为话题根');
  assert.equal(rows[2].kind, 'message');
  assert.equal(IM.isTopicRootMessage(rows[2].message), true);
  assert.deepEqual(rows[2].message.threadPreviewAvatars, ['av1', 'av2']);

  // 1b) 普通群话题根下内联的回复预览：宿主给的是平铺 sender_name / avatar_key，不能退成「成员」
  const flatPreview = IM.parseImMessagesResult({
    messages: [
      {
        msg_id: 'm3', sender: { id: 'u2', name: '张骞', kind: 'user' }, msg_type: 'text', text: '根', thread_id: 'm3',
        thread_msg_type: 1, reply_count: 2, created_at: baseTs + 30,
        thread_preview: [
          { msg_id: 'r1', sender_name: '我', text: '收到', created_at: baseTs + 31 },
          { msg_id: 'r2', sender_name: '豆包工作', avatar_key: 'av_bot', text: '结论如下', created_at: baseTs + 32 },
        ],
      },
    ],
  }).messages[0].threadPreview;
  assert.deepEqual(flatPreview.map((r) => r.sender.name), ['我', '豆包工作']);
  assert.equal(flatPreview[1].sender.avatarKey, 'av_bot');

  // 2) 话题群卡片流解析、按 threadPos 排序与合并、以及抽屉详情解析
  const parsedThreads = IM.parseImThreadsResult({
    chat_id: 'c_topic',
    chat_mode: 'topic',
    has_more: true,
    next_cursor: '10',
    threads: [
      {
        thread_id: 'omt_2',
        thread_pos: 20,
        root_msg_id: 'om_r2',
        topic_title: '第二条议题',
        reply_count: 7,
        last_msg_pos: 7,
        latest_reply_ts: baseTs + 200,
        root_message: { msg_id: 'om_r2', sender: { id: 'u1', name: '林屿' }, text: '正文二', created_at: baseTs + 100 },
        preview_replies: Array.from({ length: 6 }, (_, i) => ({
          msg_id: `pr_${i}`,
          thread_pos: i + 2,
          sender: { id: `u_${i}`, name: `成员${i}` },
          text: `预览回复 ${i}`,
          ts: baseTs + 110 + i,
        })),
      },
      {
        thread_id: 'omt_1',
        thread_pos: 10,
        root_msg_id: 'om_r1',
        topic_title: '第一条议题',
        reply_count: 0,
        root_message: { msg_id: 'om_r1', sender: { id: 'u2', name: '张骞' }, text: '正文一', created_at: baseTs + 50 },
      },
    ],
    system_notices: [
      { msg_id: 'sn1', system_type: 1500, text: 'This is a large group. Notifications are turned off to avoid distractions.', ts: baseTs + 1 },
      { msg_id: 'sn2', system_type: 1500, text: '当前群成员较多，已自动开启免打扰', ts: baseTs + 2 },
    ],
  });
  assert.deepEqual(parsedThreads.threads.map((t) => t.threadId), ['omt_1', 'omt_2']);
  assert.equal(parsedThreads.threads[1].previewReplies.length, 5, '卡片预览最多保留最新 5 条');
  assert.equal(parsedThreads.systemNotices.length, 1);
  assert.equal(parsedThreads.systemNotices[0].foldedCount, 2);

  const parsedDrawer = IM.parseImThreadMessagesResult({
    chat_id: 'c_topic',
    thread_id: 'omt_2',
    reply_count: 7,
    has_more: false,
    root_message: { msg_id: 'om_r2', sender: { id: 'u1', name: '林屿' }, text: '正文二', created_at: baseTs + 100 },
    messages: [
      { msg_id: 'r_2', thread_pos: 2, sender: { id: 'u2', name: '张骞' }, text: '后发', created_at: baseTs + 120 },
      { msg_id: 'r_1', thread_pos: 1, sender: { id: 'u1', name: '林屿' }, text: '先发', created_at: baseTs + 110 },
    ],
  });
  assert.deepEqual(parsedDrawer.messages.map((m) => m.msgId), ['r_1', 'r_2']);
  assert.equal(parsedDrawer.replyCount, 7);

  // 3) 纯本地消红点、侧栏非静音计数重算与「未读」页签 sessionReadIds 防跳动
  const chats = IM.parseImChatsResult({
    chats: [
      { chat_id: 'c_topic', chat_type: 'topic', chat_mode: 'topic', title: '话题大群', last_pos: 120, unread_hint: 'count', unread_count: 5, unread_at_count: 1, mention: 'me', muted: false },
      { chat_id: 'c_muted', chat_type: 'group', title: '免打扰群', last_pos: 80, unread_hint: 'count', unread_count: 9, muted: true },
      { chat_id: 'c_other', chat_type: 'dm', title: '林屿', last_pos: 40, unread_hint: 'count', unread_count: 3, muted: false },
    ],
  }).chats;
  assert.equal(IM.computeUnmutedUnreadTotal(chats), 8, '侧栏仅汇总非静音红点');
  const cleared = IM.applyLocalMarkReadToList(chats, 'c_topic', 120);
  assert.equal(cleared[0].unreadCount, 0);
  assert.equal(cleared[0].unreadHint, 'none');
  assert.equal(cleared[0].mention, 'none');
  assert.equal(cleared[0].localReadPos, 120);
  assert.equal(IM.computeUnmutedUnreadTotal(cleared), 3);

  const unreadWithoutKeep = IM.filterChatsLocal(cleared, 'unread');
  assert.deepEqual(unreadWithoutKeep.map((c) => c.chatId), ['c_muted', 'c_other']);
  const unreadWithKeep = IM.filterChatsLocal(cleared, 'unread', '', new Set(['c_topic']));
  assert.deepEqual(unreadWithKeep.map((c) => c.chatId), ['c_topic', 'c_muted', 'c_other'], '已读条目经 sessionReadIds 软留存不跳行');

  // 4) 话题缓存脱敏裁剪与前端关键结构标记核验
  const cleanFeed = IM.sanitizeImTopicThreadsForCache({
    threads: parsedThreads.threads,
    systemNotices: parsedThreads.systemNotices,
    nextCursor: '10',
    hasMore: true,
    latestThreadPos: 20,
  });
  assert.equal(cleanFeed.threads.length, 2);

  const chatSrc = readCv('ImChatApp.tsx');
  for (const marker of ['data-testid="im-sys-row"', 'data-testid="im-topic-tag"', 'data-testid="im-topic-row"', 'data-testid="im-new-topic-btn"', 'data-testid="im-topic-drawer"', 'im-thread-pill']) {
    assert.ok(chatSrc.includes(marker), `ImChatApp.tsx 缺少：${marker}`);
  }
  const offlineSrc = readCv('OfflineBar.tsx');
  assert.ok(offlineSrc.includes("in-app"), 'OfflineBar 需在 /apps/ 页面挂 in-app 避让搜索框');
  const mBoardCss = readFileSync(new URL('../client/src/cv/m/board-settings.css', import.meta.url), 'utf8');
  assert.ok(mBoardCss.includes('.cv-offline.cv-syncing.in-app'), '手机端同步胶囊须在 /apps/ 避让搜索框');
});

test('二轮提速：细粒度头像订阅、2000 条映射导入导出、三段搜索防抖与直达应用页解耦契约', async () => {
  // 1) ImChatMemory 细粒度订阅：单头像更新只通知对应 key，不打扰其他订阅者
  const mem = new IM.ImChatMemory();
  const scope = IM.imCacheScope('acct_sub', 'demo-im/messages');
  let hitsA = 0;
  let hitsB = 0;
  const offA = mem.subscribeAvatar(scope, 'av_a', () => { hitsA += 1; });
  const offB = mem.subscribeAvatar(scope, 'av_b', () => { hitsB += 1; });
  mem.putAvatar(scope, 'av_a', '1'.repeat(32));
  assert.equal(hitsA, 1);
  assert.equal(hitsB, 0);
  mem.putAvatar(scope, 'av_a', '1'.repeat(32));
  assert.equal(hitsA, 1, '相同 imageId 不应重复通知');
  const exported = mem.exportMediaMap(scope);
  assert.deepEqual(exported.avatars, [['av_a', '1'.repeat(32)]]);
  const mem2 = new IM.ImChatMemory();
  let hydHits = 0;
  mem2.subscribeAvatar(scope, 'av_a', () => { hydHits += 1; });
  assert.equal(mem2.hydrateMediaMap(scope, exported), 1);
  assert.equal(hydHits, 1);
  assert.equal(mem2.avatar(scope, 'av_a'), '1'.repeat(32));
  offA();
  offB();

  // 2) 搜索三段防抖与静音合并常量
  assert.equal(IM.IM_SEARCH_LOCAL_DEBOUNCE_MS, 0);
  assert.equal(IM.IM_SEARCH_PLUGIN_DEBOUNCE_MS, 120);
  assert.equal(IM.IM_SEARCH_REMOTE_DEBOUNCE_MS, 350);
  assert.equal(IM.IM_MEDIA_CACHE_MAX, 2000);
  assert.equal(IM.IM_IDB_MEDIA_MAP_MAX, 2000);
  assert.ok(IM.IM_MUTED_DIRTY_MERGE_MS >= 2000 && IM.IM_MUTED_DIRTY_MERGE_MS <= 3000);

  // 3) imageGot fallbackThumb 不固化在长期缓存里
  const { createImagePool } = await import('../client/src/cv/imageGot.ts');
  let fetchCount = 0;
  const revoked = [];
  const imgPool = createImagePool({
    limit: 10,
    maxConcurrent: 2,
    fetchImage: async () => {
      fetchCount += 1;
      return { got: { url: `blob:img-${fetchCount}` }, fallbackThumb: fetchCount === 1 };
    },
    revoke: (u) => revoked.push(u),
  });
  const l1 = imgPool.acquire('id1:full');
  const r1 = await l1.promise;
  assert.equal(r1.fallbackThumb, true);
  l1.release();
  assert.deepEqual(revoked, ['blob:img-1']);
  const l2 = imgPool.acquire('id1:full');
  const r2 = await l2.promise;
  assert.equal(fetchCount, 2, 'fallbackThumb 不固化缓存，下次拉取应重新请求原图');
  assert.equal(r2.fallbackThumb, false);
  l2.release();

  // 4) 直达页解耦、一跳直返与精准局部刷新源码守卫
  const shellSrc = readCv('Shell.tsx');
  assert.ok(shellSrc.includes("startsWith('/apps/')"));
  assert.ok(shellSrc.includes('isLoading && !isDirectApp'));
  const appPageSrc = readCv('WorkbenchAppPage.tsx');
  assert.ok(appPageSrc.includes('readCachedPluginsIndex'));
  const sendOpSrc = readCv('sendOp.ts');
  assert.ok(sendOpSrc.includes('postOutbox(body, waitSec)'));
  assert.ok(sendOpSrc.includes("posted.state === 'done' || posted.state === 'failed'"));
  const hookSrc = readCv('useImChat.ts');
  assert.ok(hookSrc.includes('AVATAR_CONCURRENCY = 2'));
  assert.ok(hookSrc.includes('IM_MUTED_DIRTY_MERGE_MS'));
  assert.ok(hookSrc.includes('IM_SEARCH_PLUGIN_DEBOUNCE_MS'));
  assert.ok(hookSrc.includes('IM_SEARCH_REMOTE_DEBOUNCE_MS'));
  assert.ok(hookSrc.includes('hydrateImMediaMapFromIdb'));
  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('useSyncExternalStore'));
  assert.equal(chatSrc.includes('avatarImageId'), false, '应彻底移除整树 avatarImageId 透传');
});

test('协议字段补齐：around_pos、rich_blocks、link_cards 去重、只读 reactions、is_edited 与群真人/机器人数拆分', () => {
  // 1) around_pos / anchor_msg_id / has_newer + rich_blocks + link_cards + reactions + is_edited 解析与坏链过滤
  const parsed = IM.parseImMessagesResult({
    chat_id: 'c_rich',
    around_pos: 120,
    anchor_msg_id: 'm_anchor',
    has_newer: true,
    has_more: true,
    next_cursor: '90',
    messages: [
      {
        msg_id: 'm_anchor',
        sender: { id: 'u1', name: '林屿', kind: 'user', is_self: false, avatar_key: 'av_1' },
        msg_type: 'post',
        text: '看下文档',
        is_edited: true,
        summary_card: { variant: 'doc', title: '架构文档', url: 'https://example.com/doc/1' },
        link_cards: [
          { variant: 'doc', title: '架构文档', url: 'https://example.com/doc/1' },
          { variant: 'link', title: '评测看板', url: 'https://example.com/board/2', subtitle: '最新实测' },
          { variant: 'link', title: '非法链接', url: 'javascript:alert(1)' },
        ],
        reactions: [
          { key: 'THUMBSUP', emoji: '👍', label: '赞', count: 3, is_self: true, users: ['林屿', '张骞'] },
          { key: 'ZERO', emoji: '🔥', label: '忽略零次', count: 0 },
          { key: 'CUSTOM', emoji: '', label: '收到', count: 1 },
        ],
        rich_blocks: [
          { type: 'heading', level: 2, spans: [{ type: 'text', text: '本周进展', marks: ['bold'] }] },
          {
            type: 'paragraph',
            spans: [
              { type: 'text', text: '加粗斜体', marks: ['bold', 'italic', 'strikethrough', 'code', 'evil_mark'] },
              { type: 'at', id: 'u2', name: '张骞' },
              { type: 'link', text: '安全链接', href: 'https://example.com/ok', doc_title: '设计稿' },
              { type: 'link', text: '坏链降纯字', href: 'javascript:alert(1)' },
              { type: 'emotion', key: 'OK', emoji: '👌', label: '好的' },
              { type: 'emotion', key: 'NO_UNI', emoji: '', label: '自定义表情' },
            ],
          },
          { type: 'quote', spans: [{ type: 'text', text: '引用段' }] },
          { type: 'list_item', ordered: true, index: 1, spans: [{ type: 'text', text: '第一项' }] },
          { type: 'code_block', language: 'ts', code: 'const x = 1;' },
          { type: 'image', resource_key: 'img_inline_1', width: 800, height: 600 },
          { type: 'divider' },
        ],
        attachments: [
          { kind: 'image', name: '内嵌图', summary: '[图片]', resource_key: 'img_inline_1' },
          { kind: 'image', name: '第二张图', summary: '[图片]', resource_key: 'img_extra_2', width: 640, height: 480 },
        ],
        created_at: 1_796_100_000,
      },
    ],
  });
  assert.equal(parsed.aroundPos, 120);
  assert.equal(parsed.anchorMsgId, 'm_anchor');
  assert.equal(parsed.hasNewer, true);
  const m = parsed.messages[0];
  assert.equal(m.isEdited, true);
  assert.equal(m.reactions?.length, 2);
  assert.equal(m.reactions?.[0].isSelf, true);
  assert.deepEqual(m.reactions?.[0].users, ['林屿', '张骞']);
  assert.equal(m.reactions?.[1].emoji, '');
  assert.equal(m.richBlocks?.length, 7);
  const para = m.richBlocks?.[1];
  assert.equal(para?.type, 'paragraph');
  if (para?.type === 'paragraph') {
    assert.deepEqual(para.spans[0].type === 'text' ? para.spans[0].marks : [], ['bold', 'italic', 'strikethrough', 'code']);
    assert.equal(para.spans[2].type === 'link' ? para.spans[2].href : '', 'https://example.com/ok');
    assert.equal(para.spans[3].type, 'text', '不安全链接须降级为纯文本');
    assert.equal(para.spans[5].type === 'emotion' ? para.spans[5].emoji : 'x', '', '无 Unicode 表情不回填假字符');
  }
  const dedupedCards = IM.dedupeLinkCards(m.linkCards, m.summaryCard);
  assert.equal(dedupedCards.length, 2, '重复 summaryCard 的文档卡须去重，非法链接已剥离 url');
  assert.equal(dedupedCards[0].title, '评测看板');
  assert.equal(dedupedCards[1].url, undefined);

  // 2) 多图收集：覆盖卡片图、richBlocks 混排图与附件图并去重保序
  const refs = IM.collectMessagesImageRefs([m]);
  assert.deepEqual(refs.map((r) => r.resourceKey), ['img_inline_1', 'img_extra_2']);

  // 3) 群成员人数拆分（human_count / bot_count）与 alias、搜索命中 pos
  const mems = IM.parseImMembersResult({
    total: 20,
    human_count: 17,
    bot_count: 3,
    members: [{ id: 'u1', name: '张骞', alias: 'qian.zhang', kind: 'user', avatar_key: 'av_zq' }],
  });
  assert.equal(mems.humanCount, 17);
  assert.equal(mems.botCount, 3);
  assert.equal(mems.members[0].alias, 'qian.zhang');
  assert.equal(IM.formatGroupMemberSummary({ isTopic: true, memberCount: 20, humanCount: 17, botCount: 3 }), '话题群 · 17 人 · 3 机器人');
  assert.equal(IM.formatGroupMemberSummary({ isTopic: false, memberCount: 20 }), '20 人');
  assert.equal(
    IM.formatGroupMemberSummary({ isTopic: true, memberCount: 4970, humanCount: 1991, botCount: 9, truncated: true }),
    '话题群 · 4970 人',
    '超大群成员被截断时不得把群头栏真实总人数改小',
  );
  assert.equal(
    IM.formatGroupMemberSummary({ isTopic: true, memberCount: 2000, humanCount: 1991, botCount: 9, truncated: true }),
    '话题群 · 约 2000 人',
    '超大群无更大总人数且已截断时须显式标约',
  );
  assert.equal(
    IM.formatGroupMemberSummary({ isTopic: true, memberCount: 4970, humanCount: 1991, botCount: 9 }),
    '话题群 · 4970 人',
    '旧插件漏传 truncated 但拆分合计已达大群截断量级且低于真实总人数时仍保留总人数',
  );
  assert.equal(IM.filterMembersLocal(mems.members, 'qian').length, 1, '支持按 alias 过滤群成员');

  const searchRes = IM.parseImSearchResult({
    messages: [{ msg_id: 'm_hit', chat_id: 'c_rich', chat_title: '架构群', snippet: '命中正文', pos: 120, created_at: 1_796_100_000 }],
  });
  assert.equal(searchRes.messages[0].pos, 120);
});

test('中文行内艾特、localStorage 草稿持久化与 [草稿] 摘要、分段正则缓存及 60 帧/手机 390 结构守卫', () => {
  // 1) 中文紧接唤起 @ 且邮箱不误触
  assert.deepEqual(IM.detectAtTrigger('请看下@张', 5), { start: 3, end: 5, query: '张' });
  assert.deepEqual(IM.detectAtTrigger('好的，@', 4), { start: 3, end: 4, query: '' });
  assert.equal(IM.detectAtTrigger('eric.xu@example.com', 19), null);
  assert.equal(IM.detectAtTrigger('foo_1@bar', 9), null);

  // 2) 分段正则 LRU 缓存多次调用结果一致
  const seg1 = IM.splitMessageSegments('请看@张骞 和 https://example.com/a', [{ id: 'u1', name: '张骞' }]);
  const seg2 = IM.splitMessageSegments('请看@张骞 和 https://example.com/a', [{ id: 'u1', name: '张骞' }]);
  assert.deepEqual(seg1, seg2);

  // 3) localStorage 草稿持久化：作用域隔离、增删、提取 [草稿] 摘要与隐私模式静默降级
  const store = new Map();
  const origLs = globalThis.localStorage;
  try {
    globalThis.localStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => { store.set(k, String(v)); },
      removeItem: (k) => { store.delete(k); },
    };
    const scopeA = IM.imCacheScope('acct_1', 'demo/chat');
    const scopeB = IM.imCacheScope('acct_2', 'demo/chat');
    let drafts = IM.loadImDrafts(scopeA);
    drafts = IM.saveImDraft(scopeA, drafts, 'chat:c1', { text: '下午三点同步方案', mentions: [], replyTo: null, replyInThread: false }, 100);
    drafts = IM.saveImDraft(scopeA, drafts, 'chat:c2', { text: '第二条草稿', mentions: [], replyTo: null, replyInThread: false }, 200);
    const reloaded = IM.loadImDrafts(scopeA);
    assert.equal(reloaded.get('chat:c1')?.text, '下午三点同步方案');
    assert.equal(IM.loadImDrafts(scopeB).size, 0, '跨账号草稿不得串漏');
    const previews = IM.extractChatDraftPreviews(reloaded);
    assert.equal(previews.get('c1'), '下午三点同步方案');
    drafts = IM.saveImDraft(scopeA, reloaded, 'chat:c1', null, 300);
    assert.equal(IM.loadImDrafts(scopeA).has('chat:c1'), false, '清空草稿应同步删除持久化条目');

    // 隐私模式抛错时静默降级不崩溃
    globalThis.localStorage = {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('blocked'); },
      removeItem: () => { throw new Error('blocked'); },
    };
    assert.equal(IM.loadImDrafts(scopeA).size, 0);
    assert.equal(IM.persistImDrafts(scopeA, drafts), false);
  } finally {
    globalThis.localStorage = origLs;
  }

  // 4) 前端关键交互与 60 帧 / 手机 390 结构守卫
  const chatSrc = readCv('ImChatApp.tsx');
  for (const marker of [
    'ImRichBlocksView',
    'ImReactionsBar',
    'ImChatRow',
    'ImMessageRow',
    'ImComposer',
    'data-testid="im-rich-blocks"',
    'data-testid="im-reactions"',
    'data-testid="im-edited-note"',
    'data-testid="im-link-cards"',
    'data-testid="im-draft-mark"',
    'data-testid="im-scroll-bottom-btn"',
    'data-testid="im-anchor-bar"',
    '<Lightbox',
  ]) {
    assert.ok(chatSrc.includes(marker), `ImChatApp.tsx 缺少：${marker}`);
  }
  // 只读表情回应组件严禁引入点击按钮或写操作
  const reactSlice = chatSrc.slice(chatSrc.indexOf('const ImReactionsBar'), chatSrc.indexOf('const ImChatRow'));
  assert.equal(reactSlice.includes('<button'), false, '表情回应胶囊必须严格只读，不得含可点击按钮');
  assert.equal(reactSlice.includes('onClick'), false, '表情回应胶囊必须严格只读，不得挂点击事件');

  const hookSrc = readCv('useImChat.ts');
  for (const marker of ['around_pos', 'openMessageContext', 'jumpToLatest', 'anchorModeRef', 'membersHumanCount', 'membersBotCount']) {
    assert.ok(hookSrc.includes(marker), `useImChat.ts 缺少：${marker}`);
  }

  const cardSrc = readCv('ImCardView.tsx');
  assert.ok(cardSrc.includes('--im-card-cols'), 'ImCardView 多列须改用 CSS 变量，防止行内样式盖过 390 窄屏单列折行');
  assert.equal(cardSrc.includes('gridTemplateColumns: tpl'), false, 'ImCardView 不得再写行内 gridTemplateColumns');

  const cssSrc = readCv('imChat.css');
  assert.ok(cssSrc.includes('overscroll-behavior: contain'), 'imChat.css 滚动区须加 overscroll-behavior: contain');
  assert.ok(cssSrc.includes('contain: layout style'), '会话行与消息行须加 contain: layout style 稳 60 帧');
  assert.ok(cssSrc.includes('var(--im-card-cols'), 'imChat.css .im-card-cols 须读取 --im-card-cols');

  const mBoardCss = readFileSync(new URL('../client/src/cv/m/board-settings.css', import.meta.url), 'utf8');
  assert.ok(mBoardCss.includes('.cv.m .cv-offline.is-inline'), '手机会话详情页离线/同步条须改为流内贴顶横幅不压消息');
  assert.ok(mBoardCss.includes('.cv.m .im-offline-slot'), '手机会话详情页须提供流内离线/同步条槽位');
  assert.equal(mBoardCss.includes('padding-top:calc(var(--sp-3) + 34px)'), false, '不再靠悬浮补丁抬高消息流 padding-top');

  const offlineSrc = readCv('OfflineBar.tsx');
  assert.ok(offlineSrc.includes('registerInlineOfflineHost'), 'OfflineBar 须支持手机聊天详情页流内挂载');
  assert.ok(offlineSrc.includes('unregisterInlineOfflineHost'), 'OfflineBar 须安全注销槽位避免保活页互踩');

  assert.ok(chatSrc.includes('data-testid="im-chat-offline-slot"'), '会话详情页须在头栏与消息流间提供流内横幅槽位');
  assert.ok(chatSrc.includes('data-testid="im-drawer-offline-slot"'), '手机全屏抽屉须提供流内横幅槽位');
  assert.ok(chatSrc.includes('<span>同步到群</span>'), '话题抽屉普通群勾选文案应紧凑为「同步到群」防 360/390 截断');
  assert.ok(chatSrc.includes('仅回话题'), '话题抽屉提示文案应紧凑为「仅回话题」防 360/390 截断');
  assert.equal(chatSrc.includes('仅回复当前话题'), false, '不再使用在 360px/390px 会截断成仅回…的长文案');
  assert.ok(chatSrc.includes('truncated: !hasChatOwnSplit && im.membersTruncated'), '群头栏人数须把成员截断标记传给 formatGroupMemberSummary');
});

test('直达应用页快照止血：跳过首屏预取、识别托管子路径前缀、降频至 60 秒且交互不触发 2 秒补拉', () => {
  assert.equal(SM.APP_SNAPSHOT_POLL_MS, 60_000);
  assert.equal(SM.appRelativePathname('/app/app_demo/apps/team-chat/messages'), '/apps/team-chat/messages');
  assert.equal(SM.appRelativePathname('/app/app_demo'), '/');
  assert.equal(SM.appRelativePathname('/apps/team-chat/messages'), '/apps/team-chat/messages');

  assert.equal(SM.isAppsPathname('/apps/team-chat/messages'), true);
  assert.equal(SM.isAppsPathname('/app/app_demo/apps/team-chat/messages'), true);
  assert.equal(SM.isAppsPathname('/'), false);
  assert.equal(SM.isAppsPathname('/app/app_demo/'), false);

  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/apps/team-chat/messages'), true);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/app/app_demo/apps/team-chat/messages'), true);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/pair'), true);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/app/app_demo/pair'), true);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/'), false);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/butler'), false);
  assert.equal(SM.shouldSkipBootSnapshotPrefetch('/app/app_demo/topics/t1'), false);

  assert.equal(SM.pollPage('/app/app_demo/apps/team-chat/messages'), 'app');
  assert.equal(SM.pickPollPage(['/apps/team-chat/messages']), 'app');
  assert.equal(SM.pickPollPage(['/apps/team-chat/messages', '/settings']), 'quiet');
  assert.equal(SM.pickPollPage(['/apps/team-chat/messages', '/butler']), 'conv');
  assert.equal(SM.pickPollPage(['/apps/team-chat/messages', '/']), 'board');

  const c = SM.calibStart();
  assert.equal(SM.pagePollMs(c, 'app', 500, true), 60_000);
  assert.equal(SM.pagePollMs(SM.calibFailed(c, 0), 'app', 500, true), 60_000);

  const snapHookSrc = readFileSync(new URL('../client/src/hooks/use-snapshot.ts', import.meta.url), 'utf8');
  assert.ok(snapHookSrc.includes('if (shouldSkipBootSnapshotPrefetch(window.location.pathname)) return;'), 'prefetchBootSnapshot 必须跳过 /apps/ 与 /pair');
  assert.ok(snapHookSrc.includes("if (page === 'app') return;"), '停留在应用页时 onTouch 不得触发 2 秒补拉');
  assert.ok(snapHookSrc.includes('isAppsPathname(window.location.pathname)'), '直达应用页判定必须兼容托管子路径前缀');
});

test('切群按需拉成员头像、合并脏通知防连发、长轮询不断链、看图 4 并发去闪烁与三线协议字段', () => {
  // 1) 视口可见成员头像裁剪（最多 12 人、去重、支持滚动窗口）
  const manyMembers = Array.from({ length: 40 }, (_, i) => ({
    id: `u_${i}`,
    name: `成员${i}`,
    kind: 'user',
    subtitle: '',
    avatarKey: i % 5 === 0 ? '' : `av_${i === 2 ? 1 : i}`,
  }));
  const firstWin = IM.computeVisibleMemberAvatarKeys(manyMembers, 0);
  assert.equal(IM.IM_MEMBER_VISIBLE_AVATARS, 12);
  assert.ok(firstWin.length <= 12 && firstWin.length > 0);
  assert.equal(new Set(firstWin).size, firstWin.length);
  const scrolledWin = IM.computeVisibleMemberAvatarKeys(manyMembers, 20, 12);
  assert.ok(scrolledWin.every((k) => Number(k.slice(3)) >= 20 && Number(k.slice(3)) < 32));

  // 2) 长轮询健康时列表轮询退让到 45 秒
  assert.equal(IM.IM_CHAT_LIST_POLL_LONGPOLL_MS, 45_000);
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: true, dirtyHintRealtime: true, dirtyLongPollOk: true }),
    { msgMs: 12_000, listMs: 45_000 },
  );

  // 3) 切回缓存会话 after_msg_id 增量合并：空返回保缓存、少量无重叠追加、重叠保留更早历史、满页断档换新
  const mk = (id, ts) => ({
    msgId: id,
    sender: { id: 'u', name: '甲', kind: 'user', isSelf: false, avatarKey: '' },
    msgType: 'text',
    text: id,
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: ts,
    deleted: false,
    openUrl: null,
  });
  const cached = [mk('m1', 1), mk('m2', 2), mk('m3', 3)];
  assert.deepEqual(IM.mergeIncrementalRefresh(cached, [], 30).messages.map((x) => x.msgId), ['m1', 'm2', 'm3']);
  const inc = IM.mergeIncrementalRefresh(cached, [mk('m4', 4), mk('m5', 5)], 30);
  assert.equal(inc.keptOlder, true);
  assert.deepEqual(inc.messages.map((x) => x.msgId), ['m1', 'm2', 'm3', 'm4', 'm5']);
  const fullGap = IM.mergeIncrementalRefresh(
    cached,
    Array.from({ length: 30 }, (_, i) => mk(`n${i}`, 100 + i)),
    30,
  );
  assert.equal(fullGap.keptOlder, false);
  assert.equal(fullGap.messages.length, 30);

  // 4) useImChat / ImChatApp / api.interface 源码守卫
  const hookSrc = readCv('useImChat.ts');
  assert.ok(hookSrc.includes('const MEDIA_CONCURRENCY = 4;'), '看图并发应提升到 4');
  assert.equal(hookSrc.includes('ensureMembersLoaded(selectedChatId, { silent: true })'), false, '切群不得 450ms 自动拉成员');
  assert.ok(hookSrc.includes('membersInFlightRef'), 'im_members 须按 chatId 单飞去重');
  assert.equal(hookSrc.includes('...members.map('), false, '群成员头像不得全量后台入队');
  assert.ok(hookSrc.includes('drawerNextCursorRef.current') && hookSrc.includes('drawerHasMoreRef.current'), 'fetchDrawerMessages 须通过 ref 读游标');
  assert.ok(hookSrc.includes('dirtyLongPollOkRef.current'), '长轮询健康时须屏蔽 dirtyRev 重复触发 im_chats');
  assert.ok(hookSrc.includes('force_refresh: true') && hookSrc.includes('forceRefreshUnsupportedRef'), '手动刷新须传 force_refresh 并兼容老服务端回退');
  assert.ok(hookSrc.includes("(mode === 'append' || incrementalRefresh) && latestMsgIdRef.current"), '切回缓存普通会话须传 after_msg_id');
  assert.ok(hookSrc.includes("(mode === 'append' || incrementalRefresh) && latestThreadPosRef.current > 0"), '切回缓存话题群须传 after_thread_pos');

  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('imChatMemory.image(cachedKey)'), 'ChatImage 首帧须同步读内存缓存去闪烁');
  assert.ok(chatSrc.includes('data-testid="im-empty-pane"'), '桌面首开须展示空态右栏，不自动选中首条会话');
  assert.equal(chatSrc.includes('im.selectChat(im.chats[0].chatId)'), false, '桌面首开不得自动选中首条未读会话');
  assert.ok(chatSrc.includes('computeVisibleMemberAvatarKeys') && chatSrc.includes('requestAvatars'), '@ 选人框须按视口约 12 人按需拉头像');

  const apiSrc = readFileSync(new URL('../shared/api.interface.ts', import.meta.url), 'utf8');
  assert.ok(apiSrc.includes('force_refresh?: boolean;'));
  assert.ok(apiSrc.includes('PluginImChatsSummary'));
  assert.ok(apiSrc.includes('summary?: PluginImChatsSummary;'));
});

test('四处未读缺陷修复：活跃会话已读合并、页内 Tab 恒定计数、侧栏低频保活与并发乐观地板防闪回', () => {
  const row = (id, over = {}) => ({
    chatId: id,
    chatType: 'group',
    title: id,
    subtitle: '',
    avatarFallback: '群',
    avatarKey: '',
    mention: 'none',
    lastSenderName: '',
    peerId: '',
    peerKind: '',
    muted: false,
    external: false,
    unreadHint: 'none',
    unreadCount: 0,
    lastSnippet: '',
    lastTs: '',
    dirty: false,
    openUrl: null,
    ...over,
  });

  // 1) mergeMarkReadSource：列表已先被本地乐观清零时，仍按调用方 hint 识别新未读并推进游标
  const clearedInList = row('c1', { unreadCount: 0, unreadHint: 'none', lastPos: 150, localReadPos: 150 });
  const freshHint = row('c1', { unreadCount: 2, unreadHint: 'count', lastPos: 150, localReadPos: 148, mention: 'me' });
  const merged = IM.mergeMarkReadSource(clearedInList, freshHint);
  assert.equal(merged.hasUnread, true);
  assert.equal(merged.prevUnread, 2);
  assert.equal(merged.prevMention, 'me');
  assert.equal(merged.prevLocalReadPos, 148);
  assert.equal(merged.targetReadPos, 150);

  const alreadyRead = IM.mergeMarkReadSource(
    row('c2', { unreadCount: 0, lastPos: 100, localReadPos: 100 }),
    row('c2', { unreadCount: 0, lastPos: 100, localReadPos: 100 }),
  );
  assert.equal(alreadyRead.hasUnread, false);

  // 2) im.chats summary 解析 + im.mark_read badge 解析
  const parsedList = IM.parseImChatsResult({
    chats: [],
    summary: {
      unread_unmuted_chats: 18,
      unread_all_chats: 40,
      mention_unmuted_chats: 3,
      mention_all_chats: 7,
      total_unmuted_unread: 52,
    },
  });
  assert.deepEqual(parsedList.summary, {
    unreadUnmutedChats: 18,
    unreadAllChats: 40,
    mentionUnmutedChats: 3,
    mentionAllChats: 7,
    totalUnmutedUnread: 52,
  });
  const markWithBadge = IM.parseImMarkReadResult({ ok: true, chat_id: 'c1', total_unmuted_unread: 0, badge: { tone: 'fail' } });
  assert.equal(markWithBadge.hasBadge, true);
  assert.deepEqual(markWithBadge.badge, { tone: 'fail' });
  const markNullBadge = IM.parseImMarkReadResult({ ok: true, chat_id: 'c1', total_unmuted_unread: 0, badge: null });
  assert.equal(markNullBadge.hasBadge, true);
  assert.equal(markNullBadge.badge, null);
  const markOldServer = IM.parseImMarkReadResult({ ok: true, chat_id: 'c1', total_unmuted_unread: 5 });
  assert.equal(markOldServer.hasBadge, false);

  // 3) 页内「未读」「@我」Tab 计数：优先后端 summary，切 Tab 绝不从 18 跳 40；旧后端回退按全部基线且剔除静音
  const tabWithSummary = IM.computeImTabCounts({
    summary: parsedList.summary,
    chats: Array.from({ length: 40 }, (_, i) => row(`u${i}`, { unreadCount: 1, unreadHint: 'count', muted: i >= 18 })),
    pinned: [],
    localClearedUnmutedIds: new Set(['u0']),
    localClearedMentionIds: new Set(['u0']),
  });
  assert.deepEqual(tabWithSummary, { unreadChatsCount: 17, mentionChatsCount: 2 });

  const allBaseline = [
    row('a1', { unreadCount: 3, unreadHint: 'count', muted: false, mention: 'me' }),
    row('a2', { unreadCount: 9, unreadHint: 'count', muted: true, mention: 'me' }),
  ];
  const unreadTabSubset = [
    ...allBaseline,
    ...Array.from({ length: 20 }, (_, i) => row(`m${i}`, { unreadCount: 5, unreadHint: 'count', muted: true })),
  ];
  assert.deepEqual(
    IM.computeImTabCounts({ summary: undefined, chats: unreadTabSubset, pinned: [], allChats: allBaseline, allPinned: [] }),
    { unreadChatsCount: 1, mentionChatsCount: 1 },
    '旧后端切到未读 Tab 时以全部视图非静音基线为准，静音群不抬高计数',
  );

  // 4) 侧栏红点乐观地板：15s 防旧快照闪回、新 dirty_rev 释放、并发失败局部回滚、不误删纯红点、99+ 不暴跌
  const store = new Map();
  const baseIndex = (badge, dirtyRev = 10) => ({
    items: [
      {
        id: 'team-chat',
        name: '团队聊天',
        version: '1.0.0',
        enabled: true,
        status: 'running',
        auth_state: 'ready',
        attention: false,
        workbench: [
          { entry_id: 'chat', title: '消息', template: 'im_chat', badge, dirty_rev: dirtyRev },
        ],
      },
    ],
    summary: { total: 1, enabled: 1, running: 1, need_attention: 0 },
  });

  // 并发 A（扣 3）与 B（扣 2）
  const p1 = WA.patchWorkbenchEntryBadge(baseIndex({ text: '10', tone: 'fail' }).items[0].workbench[0], { deltaUnmuted: 3 });
  assert.equal(p1.entry.badge?.text, '7');
  assert.equal(p1.appliedNumericDelta, 3);
  WA.registerBadgeOptimisticDelta(store, 'team-chat/chat', { opId: 'opA', deltaUnmuted: 3, appliedNumericDelta: 3, baseDirtyRev: 10 }, 1000);
  WA.registerBadgeOptimisticDelta(store, 'team-chat/chat', { opId: 'opB', deltaUnmuted: 2, appliedNumericDelta: 2, baseDirtyRev: 10 }, 1050);

  // 在途期间旧快照（仍是 10）拉回时被地板压到 5，不闪回 10
  const flooredInFlight = WA.applyBadgeOptimisticFloors(baseIndex({ text: '10', tone: 'fail' }, 10), store, 2000);
  assert.equal(flooredInFlight.items[0].workbench[0].badge?.text, '5');

  // A 失败局部回滚，仅退回 3；B 仍保留在途扣减 2
  assert.equal(WA.rollbackBadgeOptimisticOp(store, 'team-chat/chat', 'opA', 2100), 3);
  const afterRollbackA = WA.applyBadgeOptimisticFloors(baseIndex({ text: '10', tone: 'fail' }, 10), store, 2200);
  assert.equal(afterRollbackA.items[0].workbench[0].badge?.text, '8');

  // B 成功确认总数为 8，短窗口内旧快照 10 仍被压在 8，新 dirty_rev=11 到达后放行新红点 12
  WA.confirmBadgeOptimisticOp(store, 'team-chat/chat', 'opB', { exactTotal: 8, baseDirtyRev: 10 }, 2300);
  assert.equal(WA.applyBadgeOptimisticFloors(baseIndex({ text: '10', tone: 'fail' }, 10), store, 5000).items[0].workbench[0].badge?.text, '8');
  assert.equal(WA.applyBadgeOptimisticFloors(baseIndex({ text: '12', tone: 'fail' }, 11), store, 6000).items[0].workbench[0].badge?.text, '12');

  // 纯红点不因 exactTotal=0 被误删，仅在显式 hasBadge + badge: null 时清掉
  const dotEntry = baseIndex({ tone: 'fail' }).items[0].workbench[0];
  assert.equal(WA.patchWorkbenchEntryBadge(dotEntry, { exactTotal: 0 }).changed, false);
  assert.equal(WA.patchWorkbenchEntryBadge(dotEntry, { hasBadge: true, badge: null }).entry.badge, undefined);

  // 99+ 无全量总数时乐观扣减保持 99+ 不暴跌
  const capEntry = baseIndex({ text: '99+', tone: 'fail' }).items[0].workbench[0];
  assert.equal(WA.patchWorkbenchEntryBadge(capEntry, { deltaUnmuted: 2 }).entry.badge?.text, '99+');
  assert.equal(WA.patchWorkbenchEntryBadge(capEntry, { deltaUnmuted: 2, knownExactTotal: 100 }).entry.badge?.text, '98');

  // 5) 非应用页侧栏低频保活源码守卫
  const sideSrc = readCv('Sidebar.tsx');
  const mobSrc = readCv('MobileLobbyPage.tsx');
  const plugHookSrc = readFileSync(new URL('../client/src/hooks/use-plugins.ts', import.meta.url), 'utf8');
  assert.ok(sideSrc.includes("usePluginsIndex(supported, 'ambient')"), '桌面侧栏须启用低频插件索引刷新');
  assert.ok(mobSrc.includes("usePluginsIndex(supported, 'ambient')"), '手机首页应用条须启用低频插件索引刷新');
  assert.ok(plugHookSrc.includes('PLUGINS_INDEX_AMBIENT_POLL_MS = 30_000'));
  assert.ok(plugHookSrc.includes('refetchOnWindowFocus: poll === true || (ambient && active)'));
  assert.ok(plugHookSrc.includes('applyBadgeOptimisticFloors(raw.data, badgeOptimisticFloors)'));
});

test('首批聊天区视觉改造、4 处前端缺陷修复与当前会话内搜索纯函数和源码守卫', () => {
  // 1) Bug 1：普通群带引用的回复不再被误判为话题根；兼容后端 is_thread_root 与 thread_preview
  const parsedMsgs = IM.parseImMessagesResult({
    messages: [
      {
        msg_id: 'm_plain_root',
        pos: 10,
        sender: { id: 'u1', name: '林可' },
        text: '下午两点过方案',
        thread_msg_type: 0,
        reply_count: 2,
        thread_id: 'th_fake',
        created_at: 1_796_200_000,
      },
      {
        msg_id: 'm_topic_root',
        pos: 11,
        sender: { id: 'u2', name: '张骞' },
        text: '这个需求开个话题讨论',
        is_thread_root: true,
        reply_count: 3,
        thread_id: 'th_real',
        thread_preview: [
          { msg_id: 'r1', sender: { id: 'u3', name: '周远' }, text: '我同意拆成两批' },
        ],
        created_at: 1_796_200_060,
      },
      {
        msg_id: 'm_explicit_false',
        pos: 12,
        sender: { id: 'u2', name: '张骞' },
        text: '显式非话题根',
        is_thread_root: false,
        thread_msg_type: 1,
        reply_count: 1,
        created_at: 1_796_200_120,
      },
    ],
  });
  assert.equal(IM.isTopicRootMessage(parsedMsgs.messages[0]), false, '普通群 thread_msg_type=0 即使带 reply_count 也不得误吞进话题胶囊');
  assert.equal(IM.isTopicRootMessage(parsedMsgs.messages[1]), true, '显式 is_thread_root=true 应识别为话题根');
  assert.equal(parsedMsgs.messages[1].threadPreview?.[0].sender.name, '周远');
  assert.equal(parsedMsgs.messages[1].pos, 11);
  assert.equal(IM.isTopicRootMessage(parsedMsgs.messages[2]), false, '显式 is_thread_root=false 优先于旧字段');

  // 2) Bug 2：合并转发去双卡套娃，自动剔除冗余 merge_forward 占位附件
  const fwdAtts = [
    { kind: 'merge_forward', name: '聊天记录', summary: '[合并转发]' },
    { kind: 'file', name: '说明.pdf', summary: '说明.pdf' },
  ];
  const filteredFwd = IM.filterRedundantAttachments(fwdAtts, { variant: 'forward', title: '林可和张骞的聊天记录' });
  assert.deepEqual(filteredFwd.map((a) => a.kind), ['file']);
  assert.equal(IM.filterRedundantAttachments(fwdAtts, { variant: 'link', title: '外链' }).length, 2);

  // 3) 卡片动作外链兼容 url/open_url/openUrl，未标 disabled 时正常可点，显式 disabled:true 时保留禁用态
  const parsedCard = IM.parseImMessagesResult({
    messages: [
      {
        msg_id: 'm_card',
        sender: { id: 'b1', name: '审批助手', kind: 'bot' },
        card: {
          header: { title: '权限审批', tone: 'blue' },
          blocks: [
            {
              type: 'actions',
              items: [
                { label: '查看详情', open_url: 'https://example.com/approve/1', style: 'primary' },
                { label: '已过期外链', open_url: 'https://example.com/approve/old', style: 'default', disabled: true },
                { label: '仅原应用回调', style: 'default', disabled: true },
              ],
            },
          ],
        },
        created_at: 1_796_200_200,
      },
    ],
  });
  const actBlock = parsedCard.messages[0].card?.blocks[0];
  assert.equal(actBlock?.type, 'actions');
  if (actBlock?.type === 'actions') {
    assert.equal(actBlock.items[0].url, 'https://example.com/approve/1');
    assert.equal(Boolean(actBlock.items[0].disabled), false, '未禁用的合法外链按钮应正常可点');
    assert.equal(actBlock.items[1].url, 'https://example.com/approve/old');
    assert.equal(actBlock.items[1].disabled, true, '带 url 但显式 disabled:true 的按钮须保留禁用状态');
    assert.equal(actBlock.items[2].url, undefined);
    assert.equal(actBlock.items[2].disabled, true);
  }

  // 4) 连续同人 5 分钟动态圆角分组标记（首/中/末/单条，引用或话题根打断）
  const baseMsg = (id, senderId, ts, extra = {}) => ({
    msgId: id,
    sender: { id: senderId, name: senderId, kind: 'user', isSelf: senderId === 'me', avatarKey: '' },
    msgType: 'text',
    text: id,
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: ts,
    deleted: false,
    openUrl: null,
    ...extra,
  });
  const rows = [
    { kind: 'message', message: baseMsg('a1', 'me', 1_796_200_000) },
    { kind: 'message', message: baseMsg('a2', 'me', 1_796_200_030) },
    { kind: 'message', message: baseMsg('a3', 'me', 1_796_200_060) },
    { kind: 'message', message: baseMsg('a4', 'me', 1_796_200_090, { replyTo: { msgId: 'a1', senderName: 'me', snippet: 'a1' } }) },
    { kind: 'message', message: baseMsg('b1', 'other', 1_796_200_120) },
  ];
  const flags = IM.computeMessageGroupFlags(rows);
  assert.deepEqual(
    flags.map((f) => [f.isGroupStart, f.isGroupEnd, f.merged]),
    [
      [true, false, false],
      [false, false, true],
      [false, true, true],
      [true, true, false],
      [true, true, false],
    ],
  );

  // 5) 纯图与贴纸剥离气泡判断
  const imgAtt = { kind: 'image', name: '图.png', summary: '[图片]', resourceKey: 'rk_1' };
  const stkAtt = { kind: 'sticker', name: '贴纸', summary: '[表情]', resourceKey: 'rk_2' };
  assert.equal(
    IM.classifyBareMedia(baseMsg('img1', 'u1', 1), {
      hasRichBlocks: false, hasVisibleText: false, hasThreadInline: false, imageAtts: [imgAtt], otherAttsCount: 0, localImagesCount: 0,
    }),
    'image',
  );
  assert.equal(
    IM.classifyBareMedia(baseMsg('stk1', 'u1', 1), {
      hasRichBlocks: false, hasVisibleText: false, hasThreadInline: false, imageAtts: [stkAtt], otherAttsCount: 0, localImagesCount: 0,
    }),
    'sticker',
  );
  assert.equal(
    IM.classifyBareMedia(baseMsg('img_react', 'u1', 1, { reactions: [{ key: 'OK', emoji: '👌', label: '好的', count: 1, isSelf: false, users: ['林可'] }] }), {
      hasRichBlocks: false, hasVisibleText: false, hasThreadInline: false, imageAtts: [imgAtt], otherAttsCount: 0, localImagesCount: 0,
    }),
    'none',
    '带表情回应的图片保留气泡以承载底部反应胶囊',
  );

  // 6) 3 级防裁切悬浮栏定位算法
  const rect = (left, top, right, bottom) => ({ left, top, right, bottom, width: right - left, height: bottom - top });
  const origin = { left: 100, top: 200 };
  const main = rect(144, 200, 860, 260);
  const shortBubble = rect(144, 218, 344, 258);
  const pInline = IM.computeActionToolbarPlacement({
    origin, main, bubble: shortBubble, meta: rect(144, 200, 240, 216), toolbarWidth: 104, toolbarHeight: 26, mirrored: false,
  });
  assert.equal(pInline.placement, 'inline-right');
  assert.equal(pInline.left, 248);

  const wideBubble = rect(144, 218, 840, 258);
  const pTop = IM.computeActionToolbarPlacement({
    origin, main, bubble: wideBubble, meta: null, toolbarWidth: 104, toolbarHeight: 26, mirrored: false,
  });
  assert.equal(pTop.placement, 'bubble-top-right');

  const pMirrored = IM.computeActionToolbarPlacement({
    origin, main, bubble: rect(600, 218, 840, 258), meta: null, toolbarWidth: 104, toolbarHeight: 26, mirrored: true,
  });
  assert.equal(pMirrored.placement, 'inline-left');

  const pMeta = IM.computeActionToolbarPlacement({
    origin, main: rect(144, 200, 240, 260), bubble: rect(144, 218, 224, 258), meta: rect(144, 200, 220, 216), toolbarWidth: 104, toolbarHeight: 26, mirrored: false,
  });
  assert.equal(pMeta.placement, 'meta-right');

  // 7) @我/@所有人 胶囊与 @他人 纯蓝字区分 + 反应人名保留超 5 人 + 本地会话搜索
  assert.equal(IM.isMentionSelfOrAll('@所有人', [], { ids: new Set(['u_me']), names: new Set(['陈川']) }), true);
  assert.equal(IM.isMentionSelfOrAll('@陈川', [{ id: 'u_me', name: '陈川' }], { ids: new Set(['u_me']), names: new Set(['陈川']) }), true);
  assert.equal(IM.isMentionSelfOrAll('@张骞', [{ id: 'u_other', name: '张骞' }], { ids: new Set(['u_me']), names: new Set(['陈川']) }), false);

  const manyReact = IM.parseImMessagesResult({
    messages: [
      {
        msg_id: 'm_react7',
        sender: { id: 'u1', name: '林可' },
        text: '上线完成',
        reactions: [{ key: 'THUMBSUP', emoji: '👍', label: '赞', count: 7, users: ['甲', '乙', '丙', '丁', '戊', '己', '庚'] }],
        created_at: 1_796_200_300,
      },
    ],
  });
  assert.equal(manyReact.messages[0].reactions?.[0].users.length, 7, '回应人名保留超 5 人供气泡内浮层展开');

  const localHits = IM.searchLocalChatMessages(
    '压测',
    [
      baseMsg('s1', 'u1', 100, { text: '今天压测结果全绿', pos: 55 }),
      baseMsg('s2', 'u2', 200, { text: '普通闲聊', pos: 56 }),
      baseMsg('s3', 'u3', 300, {
        text: '[合并转发]',
        pos: 57,
        summaryCard: {
          variant: 'forward',
          title: '群聊天记录',
          previews: [{ sender: '林可', text: '压测第一轮通过' }],
        },
      }),
    ],
    { chatId: 'c_demo', title: '核心研发群', chatType: 'group', avatarKey: '', avatarFallback: '核', openUrl: null },
  );
  assert.equal(localHits.length, 2);
  assert.equal(localHits[0].msgId, 's3');
  assert.ok(localHits[0].snippet.includes('压测第一轮通过'), '合并转发命中预览行时摘要应优先展示命中行而非占位字');
  assert.equal(localHits[1].msgId, 's1');
  assert.equal(localHits[1].pos, 55);

  // 8) 默认全左对齐与「我的消息靠右」切换本地持久化
  const alignStore = new Map();
  const prevLs = globalThis.localStorage;
  try {
    globalThis.localStorage = {
      getItem: (k) => (alignStore.has(k) ? alignStore.get(k) : null),
      setItem: (k, v) => { alignStore.set(k, String(v)); },
      removeItem: (k) => { alignStore.delete(k); },
    };
    assert.equal(IM.loadImMessageAlign(), 'left');
    IM.saveImMessageAlign('between');
    assert.equal(IM.loadImMessageAlign(), 'between');
  } finally {
    globalThis.localStorage = prevLs;
  }

  // 9) 源码与样式守卫：CSS 变量修复、卡片单换行与审批标签层级、会话内搜索严禁传 scope
  const cssSrc = readCv('imChat.css');
  assert.equal(cssSrc.includes('--fs-meta'), false, 'imChat.css 不得残留未定义变量 --fs-meta');
  assert.equal(cssSrc.includes('--fw-regular'), false, 'imChat.css 不得残留未定义变量 --fw-regular');
  assert.ok(cssSrc.includes('--im-forward-gold: rgb(245, 193, 61)'), '合并转发单卡须定义 2px 金色竖条色阶');
  assert.ok(cssSrc.includes('.im-composer-card.is-compact'), '底部输入栏须提供 48px 单行紧凑态');
  assert.ok(cssSrc.includes('.im-search-drawer'), '须提供当前会话内搜索右侧抽屉样式');

  const cardSrc = readCv('ImCardView.tsx');
  assert.ok(cardSrc.includes('<Md body={b.content} breaks'), 'ImCardView 卡片正文须开启 Markdown 单换行');
  assert.ok(cardSrc.includes('splitFieldLabelValue'), 'ImCardView 须拆分审批卡字段标签与内容层级');
  assert.ok(cardSrc.includes('data-testid="im-card-act-link"'), 'ImCardView 外链按钮须渲染为清晰可点链接');
  assert.ok(cardSrc.includes('im-sum-card is-forward'), 'ImSummaryCardView 合并转发须画 308px 金色竖条单卡');

  const chatSrc = readCv('ImChatApp.tsx');
  const searchDrawerSrc = readCv('ImSearchDrawer.tsx');
  assert.ok(chatSrc.includes('data-testid="im-chat-search-btn"'), '顶栏须提供当前会话内搜索按钮');
  assert.ok(
    chatSrc.includes('data-testid="im-chat-search-drawer"') || searchDrawerSrc.includes('data-testid="im-chat-search-drawer"'),
    '须提供右侧搜索会话内容抽屉',
  );
  assert.ok(chatSrc.includes('data-testid="im-toggle-align-right"'), '顶栏设置菜单须提供我的消息靠右切换开关');
  assert.ok(chatSrc.includes('data-msg-align={msgAlign}'), '聊天容器须暴露对齐模式属性');

  const hookSrc = readCv('useImChat.ts');
  const searchBlock = hookSrc.slice(hookSrc.indexOf('const executeChatSearch'), hookSrc.indexOf('const clearChatSearch'));
  assert.ok(searchBlock.includes('chat_id: chatId'), '当前会话内搜索调用 im_search 须携带 chat_id');
  assert.equal(searchBlock.includes('scope:'), false, '调用 im_search 严禁传白名单之外的 scope 字段');
});

test('聊天区二批：合并转发递归弹窗、官方小表情批查、远端搜索话题跳转、14px 三态已读环与转发/撤回/编辑守卫', () => {
  // 1) im_merge_forward：递归子消息、嵌套转发卡与 truncated / depth_limited 标记
  const mf = IM.parseImMergeForwardResult({
    title: '项目周会聊天记录',
    truncated: true,
    depth_limited: true,
    messages: [
      {
        msg_id: 'mf_m2',
        sender: { id: 'u2', name: '张骞', kind: 'user' },
        msg_type: 'merge_forward',
        text: '[合并转发]',
        summary_card: {
          variant: 'forward',
          title: '二级嵌套记录',
          count: 2,
          previews: [{ sender: '林可', text: '内层消息' }],
        },
        created_at: 1_796_300_200,
      },
      {
        msg_id: 'mf_m1',
        sender: { id: 'u1', name: '林可', kind: 'user' },
        msg_type: 'post',
        text: '先看下这条富文本',
        rich_blocks: [
          { type: 'paragraph', spans: [{ type: 'text', text: '进度正常 ' }, { type: 'emotion', key: 'OK', emoji: '👌', label: '好的' }] },
        ],
        created_at: 1_796_300_100,
      },
    ],
  });
  assert.equal(mf.error, null);
  assert.equal(mf.title, '项目周会聊天记录');
  assert.equal(mf.truncated, true);
  assert.equal(mf.depthLimited, true);
  assert.deepEqual(mf.messages.map((m) => m.msgId), ['mf_m1', 'mf_m2'], '合并转发子消息应按时间从旧到新排');
  assert.equal(mf.messages[1].summaryCard?.variant, 'forward');

  // 2) im_emojis + collectMessageEmojiKeys + ImChatMemory 表情内存缓存与细粒度订阅
  const emojiKeys = IM.collectMessageEmojiKeys([
    ...mf.messages,
    {
      ...mf.messages[0],
      msgId: 'mf_m3',
      reactions: [
        { key: 'THUMBSUP', emoji: '👍', label: '赞', count: 2, isSelf: false, users: ['林可', '张骞'] },
        { key: 'OK', emoji: '👌', label: '好的', count: 1, isSelf: true, users: ['陈川'] },
      ],
    },
  ]);
  assert.deepEqual(emojiKeys, ['OK', 'THUMBSUP'], '正文 emotion 与反应胶囊 key 去重保序收集');

  const emRes = IM.parseImEmojisResult({
    emojis: [
      { key: 'OK', image_id: 'abcdef0123456789', label: '好的' },
      { key: 'BAD', image_id: '../invalid' },
    ],
    missing: ['UNKNOWN_EMOJI'],
  });
  assert.equal(emRes.error, null);
  assert.equal(emRes.emojis.get('OK')?.imageId, 'abcdef0123456789');
  assert.equal(emRes.emojis.has('BAD'), false, '非法 image_id 必须过滤');
  assert.deepEqual(emRes.missing, ['UNKNOWN_EMOJI']);

  const mem = new IM.ImChatMemory();
  let emoNotified = 0;
  const unsub = mem.subscribeEmoji('app1', 'OK', () => { emoNotified += 1; });
  mem.putEmoji('app1', { key: 'OK', imageId: 'abcdef0123456789', label: '好的' });
  assert.equal(emoNotified, 1);
  assert.equal(mem.emoji('app1', 'OK')?.imageId, 'abcdef0123456789');
  assert.equal(mem.emoji('app2', 'OK'), undefined, '表情缓存按应用隔离');
  unsub();

  // 3) 远端历史搜索：兼容 position/pos、chat_title/chat_name、source 与 thread_id
  const searchRes = IM.parseImSearchResult({
    messages: [
      {
        msg_id: 'h1',
        chat_id: 'c_grp',
        chat_name: '核心研发群',
        chat_type: 'group',
        sender_name: '林可',
        snippet: '远端历史话题回复命中',
        position: 420,
        thread_id: 'th_420',
        source: 'remote',
        created_at: 1_796_300_000,
      },
      {
        msg_id: 'h2',
        chat_id: 'c_grp',
        chat_title: '核心研发群',
        chat_type: 'group',
        sender_name: '张骞',
        snippet: '本地命中记录',
        pos: 425,
        source: 'local',
        created_at: 1_796_300_050,
      },
    ],
  });
  assert.equal(searchRes.messages.length, 2);
  assert.equal(searchRes.messages[0].chatTitle, '核心研发群');
  assert.equal(searchRes.messages[0].pos, 420);
  assert.equal(searchRes.messages[0].threadId, 'th_420');
  assert.equal(searchRes.messages[0].matchSource, 'remote');
  assert.equal(searchRes.messages[1].pos, 425);
  assert.equal(searchRes.messages[1].matchSource, 'local');

  // 4) im_read_state：三态分类、批量只查自己未全读消息、群详情分页
  assert.equal(IM.classifyReadState({ readCount: 0, unreadCount: 5, totalCount: 5, allRead: false })?.kind, 'unread');
  const partial = IM.classifyReadState({ readCount: 2, unreadCount: 3, totalCount: 5, allRead: false });
  assert.equal(partial?.kind, 'partial');
  assert.ok(partial && partial.ratio > 0.39 && partial.ratio < 0.41);
  assert.equal(IM.classifyReadState({ readCount: 5, unreadCount: 0, totalCount: 5, allRead: true })?.kind, 'all');

  const rsParsed = IM.parseImReadStateResult({
    states: [
      { msg_id: 'm_self_1', read_count: 2, unread_count: 1, total_count: 3, all_read: false },
    ],
    read_users: [{ id: 'u1', name: '林可', avatar_key: 'av1' }],
    unread_users: [{ id: 'u2', name: '张骞', avatar_key: 'av2' }],
    has_more: true,
    next_cursor: 'cur_2',
  });
  assert.equal(rsParsed.error, null);
  assert.equal(rsParsed.states.length, 1);
  assert.equal(rsParsed.readUsers[0].name, '林可');
  assert.equal(rsParsed.unreadUsers[0].name, '张骞');
  assert.equal(rsParsed.hasMore, true);
  assert.equal(rsParsed.nextCursor, 'cur_2');

  const mkMsg = (id, isSelf, extra = {}) => ({
    msgId: id,
    sender: { id: isSelf ? 'u_me' : 'u_other', name: isSelf ? '我' : '他人', kind: 'user', isSelf, avatarKey: '' },
    msgType: 'text',
    text: id,
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 1_796_300_000,
    deleted: false,
    openUrl: null,
    ...extra,
  });
  const pollIds = IM.selectReadStatePollIds([
    mkMsg('other_1', false),
    mkMsg('self_all', true, { readState: { readCount: 3, unreadCount: 0, allRead: true } }),
    mkMsg('self_part', true, { readState: { readCount: 1, unreadCount: 2, allRead: false } }),
    mkMsg('self_new', true),
    mkMsg('self_deleted', true, { deleted: true }),
    mkMsg('self_sending', true, { localStatus: 'sending' }),
  ]);
  assert.deepEqual(pollIds, ['self_new', 'self_part'], '只对本人已同步且未全读的消息从新到旧批量查已读');
  const mergedRs = IM.applyReadStatesToMessages([mkMsg('self_new', true)], rsParsed.states.map((s) => ({ ...s, msgId: 'self_new' })));
  assert.equal(mergedRs[0].readState?.readCount, 2);
  const afterPoll = IM.mergeMessages(mergedRs, [mkMsg('self_new', true)], 'append');
  assert.equal(afterPoll[0].readState?.readCount, 2, '轮询重拉不带 read_state 时应保留本地已查到的已读环状态');

  // 5) 撤回与编辑守卫：绝不对他人消息放开 + 边界错误码大白话 + 不确定态不自动重试 + 原地刷新
  assert.equal(IM.canRecallOwnMessage(mkMsg('o1', false, { canRecall: true }), true), false, '严禁对他人消息露出撤回');
  assert.equal(IM.canEditOwnMessage(mkMsg('o1', false, { canEdit: true }), true), false, '严禁对他人消息露出编辑');
  assert.equal(IM.canRecallOwnMessage(mkMsg('s1', true, { canRecall: false }), true), false);
  assert.equal(IM.canEditOwnMessage(mkMsg('s1', true, { canEdit: false }), true), false);
  assert.equal(IM.canRecallOwnMessage(mkMsg('s1', true), true), true);
  assert.equal(IM.canEditOwnMessage(mkMsg('s1', true), true), true);

  const recallExpired = IM.parseImRecallResult({ ok: false, error_code: 'window_expired' }, 'done');
  assert.equal(recallExpired.ok, false);
  assert.equal(recallExpired.uncertain, false);
  assert.match(recallExpired.error?.errorText ?? '', /24 小时/u);

  const recallNotOwn = IM.parseImRecallResult({ ok: false, error_code: 'not_own_message' }, 'done');
  assert.match(recallNotOwn.error?.errorText ?? '', /自己发出/u);

  const recallUncertain = IM.parseImRecallResult({ ok: false, error_code: 'uncertain' }, 'done');
  assert.equal(recallUncertain.uncertain, true);
  assert.match(recallUncertain.error?.errorText ?? '', /原会话核对/u);

  const editRefused = IM.parseImEditResult({ ok: false, error_code: 'refused' }, 'done');
  assert.match(editRefused.error?.errorText ?? '', /不支持编辑|拒绝/u);

  const editUncertain = IM.parseImEditResult(undefined, 'timeout');
  assert.equal(editUncertain.uncertain, true);
  assert.match(editUncertain.error?.errorText ?? '', /原会话核对/u);

  const recalledList = IM.applyMessageRecalled([mkMsg('s1', true, { text: '原正文' })], 's1');
  assert.equal(recalledList[0].deleted, true);
  assert.equal(recalledList[0].text, '');

  const editedList = IM.applyMessageEdited([mkMsg('s1', true, { text: '旧正文', pos: 88 })], 's1', '新正文 @林可', [{ id: 'u1', name: '林可' }]);
  assert.equal(editedList[0].text, '新正文 @林可');
  assert.equal(editedList[0].isEdited, true);
  assert.equal(editedList[0].pos, 88);

  // 6) im_forward 部分送达三态回执解析
  const fwdPartial = IM.parseImSendResult({ outcome: 'SENT', sent_count: 2, failed_count: 1, msg_ids: ['m1', 'm2'] }, 'done');
  assert.equal(fwdPartial.outcome, 'SENT');
  assert.equal(fwdPartial.sentCount, 2);
  assert.equal(fwdPartial.failedCount, 1);
  const fwdUncertain = IM.parseImSendResult({ outcome: 'UNCERTAIN', error_code: 'uncertain' }, 'done');
  assert.equal(fwdUncertain.outcome, 'UNCERTAIN');
  assert.equal(fwdUncertain.retryable, false);

  // 7) 源码红线守卫：opTrack 名单、能力门控、绝不做点表情写或会话右键写
  const opSrc = readCv('opTrack.ts');
  for (const act of ['im_merge_forward', 'im_emojis', 'im_read_state', 'im_forward', 'im_recall', 'im_edit']) {
    assert.ok(opSrc.includes(`'${act}'`), `opTrack.ts 须登记 ${act} 不刷插件列表`);
  }
  const hookSrc = readCv('useImChat.ts');
  for (const cap of [
    'merge_forward_detail',
    'emoji_assets',
    'search_remote_messages',
    'message_read_state',
    'forward_message',
    'recall_own_message',
    'edit_own_message',
  ]) {
    assert.ok(hookSrc.includes(`capabilities.${cap}`), `useImChat.ts 须受能力位 ${cap} 控制`);
  }
  const chatSrc = readCv('ImChatApp.tsx');
  const interSrc = readCv('ImInteractions.tsx');
  const peopleSrc = readCv('ImPeopleViews.tsx');
  assert.equal(chatSrc.includes('im_react') || hookSrc.includes('im_react'), false, '严禁给消息加/删表情回应');
  assert.equal(
    chatSrc.includes('im_mark_unread') || hookSrc.includes('im_mark_unread') || peopleSrc.includes('标为未读'),
    false,
    '左栏会话右键只做置顶与免打扰，绝不放开标未读',
  );
  assert.equal(interSrc.includes('onContextMenu'), false, '交互弹窗组件不得挂载右键菜单');
  assert.ok(interSrc.includes('data-testid="im-merge-forward-modal"'));
  assert.ok(interSrc.includes('data-testid="im-read-detail-modal"'));
  assert.ok(interSrc.includes('data-testid="im-forward-modal"'));
  assert.ok(interSrc.includes('data-testid="im-recall-modal"'));
  assert.ok(interSrc.includes('data-testid="im-read-ring"'));
});

test('真机复验四项修复：纯图确定像素盒防留白塌陷、刚发消息立即可编撤与真头像、跨日时间不折行、全局搜索会话默认折叠 5 条', () => {
  // 1) 纯图片确定像素尺寸计算与未知尺寸稳定占位（防止 fit-content 容器塌成 2×2 或外框撑宽留白）
  const wideShot = IM.computeChatImageBox({ w: 1600, h: 1000 });
  assert.deepEqual(wideShot, { width: 350, height: 219, wide: false, contain: false, known: true });

  const squareLike = IM.computeChatImageBox({ w: 1000, h: 800 });
  assert.deepEqual(squareLike, { width: 350, height: 280, wide: false, contain: false, known: true });

  const portrait = IM.computeChatImageBox({ w: 750, h: 1600 });
  assert.deepEqual(portrait, { width: 150, height: 320, wide: false, contain: false, known: true });

  const smallNative = IM.computeChatImageBox({ w: 180, h: 120 });
  assert.deepEqual(smallNative, { width: 180, height: 120, wide: false, contain: false, known: true });

  const ultraWide = IM.computeChatImageBox({ w: 1600, h: 150 });
  assert.equal(ultraWide.width, 350);
  assert.equal(ultraWide.height, 64, '超宽条须有最小高度保护避免压扁难点击');
  assert.equal(ultraWide.wide, true);
  assert.equal(ultraWide.contain, true);

  const ultraTall = IM.computeChatImageBox({ w: 300, h: 3000 });
  assert.equal(ultraTall.width, 80, '极窄长图须有最小宽度保护');
  assert.equal(ultraTall.height, 320);

  const unknownBox = IM.computeChatImageBox({});
  assert.equal(unknownBox.width, IM.IM_BARE_IMAGE_FALLBACK_W);
  assert.equal(unknownBox.height, IM.IM_BARE_IMAGE_FALLBACK_H);
  assert.equal(unknownBox.known, false);
  assert.ok(unknownBox.width >= 160 && unknownBox.height >= 120, '尺寸未知时须给稳定占位尺寸绝不塌成 2×2');

  const ratioOnly = IM.computeChatImageBox({ aspectRatio: 1.5 });
  assert.deepEqual(ratioOnly, { width: 240, height: 160, wide: false, contain: false, known: false });

  const goneBox = IM.computeChatImageBox({ w: 1200, h: 800, gone: true });
  assert.deepEqual(goneBox, { width: 160, height: 96, wide: false, contain: false, known: false });

  // 2) 刚发出消息：优先复用本人真实头像，拿到真实服务端 msgId 后清除阻塞态并立即可编辑/撤回/查已读
  const mem = new IM.ImChatMemory();
  const scope = IM.imCacheScope('acct_self', 'demo-im/messages');
  mem.putSelfProfile(scope, { id: 'u_me', name: '陈川', avatarKey: 'av_me_real' });
  assert.deepEqual(mem.selfProfile(scope), { id: 'u_me', name: '陈川', avatarKey: 'av_me_real' });

  const optimisticSender = IM.resolveOptimisticSelfSender([], mem.selfProfile(scope));
  assert.equal(optimisticSender.id, 'u_me');
  assert.equal(optimisticSender.name, '陈川');
  assert.equal(optimisticSender.avatarKey, 'av_me_real', '无历史消息的新私聊也应从跨会话缓存复用真实头像');

  const fromChatHistory = IM.resolveOptimisticSelfSender(
    [
      {
        msgId: 'hist_1',
        sender: { id: 'u_me_2', name: '林屿', kind: 'user', isSelf: true, avatarKey: 'av_hist_real' },
        msgType: 'text',
        text: '上一条',
        mentions: [],
        threadId: '',
        attachments: [],
        createdAt: 1_796_300_000,
        deleted: false,
        openUrl: null,
      },
    ],
    null,
  );
  assert.equal(fromChatHistory.avatarKey, 'av_hist_real');
  assert.equal(fromChatHistory.name, '林屿');

  const optimisticText = {
    msgId: 'local_cvm_111111111111111111111111',
    sender: optimisticSender,
    msgType: 'text',
    text: '刚发出测试消息',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 1_796_300_100,
    deleted: false,
    openUrl: null,
    localStatus: 'sending',
    clientMsgId: 'cvm_111111111111111111111111',
    statusNote: '发送中',
  };
  assert.equal(IM.isConfirmedImMessage(optimisticText), false, 'sending 态不得放行操作栏');
  assert.equal(IM.canEditOwnMessage(optimisticText, true, true), false);
  assert.equal(IM.canRecallOwnMessage(optimisticText, true, true), false);

  const confirmedText = IM.finalizeSentMessage(
    optimisticText,
    { msgId: 'srv_msg_1001', createdAt: 1_796_300_101 },
    mem.selfProfile(scope),
  );
  assert.equal(confirmedText.msgId, 'srv_msg_1001');
  assert.equal(confirmedText.localStatus, undefined, '纯文本拿回真实服务端 ID 后直接清除 localStatus');
  assert.equal(confirmedText.canEdit, true, '刚发成功的文本消息默认可编辑');
  assert.equal(confirmedText.canRecall, true, '刚发成功的消息默认可撤回');
  assert.equal(confirmedText.sender.avatarKey, 'av_me_real', '确认态保持真实头像不退化');
  assert.equal(IM.isConfirmedImMessage(confirmedText), true);
  assert.equal(IM.canEditOwnMessage(confirmedText, true, true), true, '即使会话存在显式标记，刚发消息也立即可编辑');
  assert.equal(IM.canRecallOwnMessage(confirmedText, true, true), true, '即使会话存在显式标记，刚发消息也立即可撤回');
  assert.deepEqual(IM.selectReadStatePollIds([confirmedText]), ['srv_msg_1001']);

  // 图片过渡态保留 sent 标记防本地预览闪空，但因已持真实服务端 ID 仍放行撤回与操作栏
  const optimisticImg = {
    ...optimisticText,
    msgType: 'image',
    text: '',
    attachments: [{ kind: 'image', name: 'shot.png', summary: '[图片]' }],
    localFiles: [{ id: 'f1', name: 'shot.png', mime: 'image/png', size: 1024 }],
  };
  const confirmedImg = IM.finalizeSentMessage(
    optimisticImg,
    { msgId: 'srv_img_1002', createdAt: 1_796_300_102 },
    mem.selfProfile(scope),
  );
  assert.equal(confirmedImg.localStatus, 'sent');
  assert.equal(IM.isConfirmedImMessage(confirmedImg), true);
  assert.equal(IM.canRecallOwnMessage(confirmedImg, true, true), true);
  assert.equal(IM.canEditOwnMessage(confirmedImg, true, true), false, '纯图消息不默认放开文本编辑');

  // 旧插件未回传真实 msgId 时仍保持未确认态，绝不放行编辑撤回
  const noServerId = IM.finalizeSentMessage(optimisticText, { createdAt: 1_796_300_103 }, mem.selfProfile(scope));
  assert.equal(noServerId.localStatus, 'sent');
  assert.equal(IM.isConfirmedImMessage(noServerId), false);
  assert.equal(IM.canRecallOwnMessage(noServerId, true, false), false);

  mem.clear({ pluginId: 'demo-im' });
  assert.equal(mem.selfProfile(scope), undefined, '清空插件缓存时同步清理本人头像档案');

  // 3) 全局搜索会话区默认折叠展示前 5 条，让下方聊天记录（含远端）首屏直接露出
  const twentyChats = Array.from({ length: 20 }, (_, i) => ({ chatId: `c_${i + 1}` }));
  const collapsed = IM.sliceSearchSection(twentyChats, false);
  assert.equal(collapsed.visible.length, 5);
  assert.equal(collapsed.hiddenCount, 15);
  assert.equal(collapsed.canExpand, true);
  assert.deepEqual(collapsed.visible.map((c) => c.chatId), ['c_1', 'c_2', 'c_3', 'c_4', 'c_5']);

  const expanded = IM.sliceSearchSection(twentyChats, true);
  assert.equal(expanded.visible.length, 20);
  assert.equal(expanded.hiddenCount, 0);
  assert.equal(expanded.canExpand, false);

  const exactFive = IM.sliceSearchSection(twentyChats.slice(0, 5), false);
  assert.equal(exactFive.visible.length, 5);
  assert.equal(exactFive.hiddenCount, 0);
  assert.equal(exactFive.canExpand, false);

  // 4) 源码与样式守卫：固定像素单图、跨日单行时间不放进 32px 窄列、双会话区折叠按钮
  const turnImgSrc = readCv('TurnImages.tsx');
  assert.ok(turnImgSrc.includes('fixedBox'), 'SentImages 须支持固定像素盒消除留白与加载前塌陷');
  assert.ok(turnImgSrc.includes('is-loading'), 'Tile 须标记加载中状态避免透明塌陷');

  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('computeChatImageBox'), 'ChatImage 须统一按比例计算确定像素盒');
  assert.ok(chatSrc.includes('isConfirmedImMessage'), '操作栏与写入口须放行已获真实 ID 的刚发消息');
  assert.ok(chatSrc.includes('data-testid="im-msg-time"'), '单聊与连续消息悬停时间须脱离 32px 窄列单行展示');
  assert.equal(chatSrc.includes('im-msg-hover-time'), false, '不得再把悬停时间塞进 32px 窄头像占位列');
  assert.ok(chatSrc.includes('data-testid="im-search-chats-expand"'), '全局搜索「群聊与会话」须合并本地与远端匹配并提供展开其余会话按钮');
  assert.ok(chatSrc.includes('data-testid="im-search-contacts-expand"'), '全局搜索联系人区须共用同一套前 5 条折叠展开规则');

  const cssSrc = readCv('imChat.css');
  assert.ok(cssSrc.includes('.im-chat-img-wrap .ti.one.is-fixed img'), '固定像素单图内部 img 须绝对填满防反向撑宽');
  assert.match(cssSrc, /\.cv \.im-msg-time\s*\{[\s\S]*?white-space:\s*nowrap/u, '跨日悬停时间必须禁止折行');
  assert.ok(cssSrc.includes('.im-search-more-btn'), '全局搜索折叠按钮须有统一轻量样式');
});

test('性能提速一二批：通知节流合并、取图优先级与切群取消、空闲预取预算、7 天过期与已知图片 id 消费', async () => {
  // 1) F1-1：5 秒窗口内最多 2 次列表刷新（首击即发，后续合并为一次尾刷，满额顺延下一窗口）
  const coalescer = IM.createImRefreshCoalescer({ windowMs: 5000, maxPerWindow: 2, minTrailingDelayMs: 500 });
  assert.deepEqual(coalescer.request(10_000), { mode: 'now' }, '窗口首条 dirty 应立即触发');
  const d1 = coalescer.request(10_200);
  assert.equal(d1.mode, 'defer', '窗口内第 2 条应延迟合并');
  assert.ok(d1.delayMs >= 500 && d1.delayMs <= 5000);
  coalescer.markFired(12_700);
  const d2 = coalescer.request(13_000);
  assert.equal(d2.mode, 'defer', '本窗口满 2 次配额应顺延到窗口结束');
  assert.ok(d2.delayMs >= 2000);
  assert.deepEqual(coalescer.request(15_100), { mode: 'now' }, '进入下一 5 秒窗口后恢复立即触发');
  coalescer.reset();

  // 2) F1-2：按优先级出队（灯箱 > 视口 > 预取）、同 key 提权、切群取消旧会话排队项
  const sched = IM.createImMediaScheduler(1);
  const order = [];
  const hold = await sched.acquire({ key: 'hold', chatId: 'c1', scope: 's1', priority: IM.IM_MEDIA_PRIO.VIEWPORT });
  const pLow = sched.acquire({ key: 'k_low', chatId: 'c1', scope: 's1', priority: IM.IM_MEDIA_PRIO.BG }).then((l) => {
    order.push(`low:${l.acquired ? 'ok' : 'cancel'}`);
    l.release();
  });
  const pOther = sched.acquire({ key: 'k_other', chatId: 'c2', scope: 's1', priority: IM.IM_MEDIA_PRIO.VIEWPORT }).then((l) => {
    order.push(`other:${l.acquired ? 'ok' : 'cancel'}`);
    l.release();
  });
  const pLight = sched.acquire({ key: 'k_lb', chatId: 'c1', scope: 's1', priority: IM.IM_MEDIA_PRIO.LIGHTBOX }).then((l) => {
    order.push(`lb:${l.acquired ? 'ok' : 'cancel'}`);
    l.release();
  });
  assert.equal(sched.bumpPriority('k_low', IM.IM_MEDIA_PRIO.VIEWPORT), true);
  assert.equal(sched.cancelOtherChats('c1', 's1'), 1, '切群应取消旧会话排队项');
  hold.release();
  await Promise.all([pLow, pOther, pLight]);
  assert.deepEqual(order, ['other:cancel', 'lb:ok', 'low:ok']);

  // 3) F2-2：空闲预取候选排序与 10 分钟 20 会话硬预算
  const makeChat = (id, unread, dirty = false) => ({
    chatId: id,
    chatType: 'group',
    title: id,
    subtitle: '',
    avatarFallback: '群',
    avatarKey: '',
    mention: 'none',
    lastSenderName: '',
    peerId: '',
    peerKind: '',
    muted: false,
    external: false,
    unreadHint: unread > 0 ? 'count' : 'none',
    unreadCount: unread,
    lastSnippet: '',
    lastTs: '',
    dirty,
    openUrl: null,
  });
  const cands = IM.pickImPrefetchCandidates(
    [makeChat('p1', 0), makeChat('p2', 3)],
    [makeChat('c_cur', 2), makeChat('c_1', 0), makeChat('c_2', 5)],
    { selectedChatId: 'c_cur', limit: 3 },
  );
  assert.deepEqual(cands.map((x) => x.chatId), ['p2', 'c_2', 'p1']);
  const budget = IM.createImPrefetchBudget({ cap: 2, windowMs: 600_000, cooldownMs: 60_000 });
  assert.equal(budget.canRun('c1', 100_000), true);
  budget.record('c1', 100_000);
  assert.equal(budget.canRun('c1', 110_000), false, '冷却期内同一会话不重复预取');
  assert.equal(budget.canRun('c2', 110_000), true);
  budget.record('c2', 110_000);
  assert.equal(budget.canRun('c3', 120_000), false, '超预算硬拦截');
  assert.equal(budget.canRun('c3', 700_001), true, '滑窗过期后恢复配额');

  // 4) F2-3 & F2-4：消费回执已知 image_id / avatar_image_id、7 天过期淘汰与单条删除回退
  const imgHex = 'a'.repeat(32);
  const avHex = 'b'.repeat(32);
  const emojiHex = 'c'.repeat(32);
  const mem = IM.imChatMemory;
  const sc = IM.imCacheScope('acct_perf', 'demo-im/messages');
  const normChats = IM.parseImChatsResult({
    chats: [{ chat_id: 'c_inline', title: '直出测试', avatar_key: 'av_inline', avatar_image_id: avHex }],
  }).chats;
  assert.equal(normChats[0].knownAvatarId, avHex);
  IM.seedInlineMediaFromChats(sc, { chats: normChats });
  assert.equal(mem.avatar(sc, 'av_inline'), avHex);
  const normMsgs = IM.parseImMessagesResult({
    messages: [{
      msg_id: 'm_inline',
      sender: { id: 'u1', name: '林', avatar_key: 'av_u1', avatar_image_id: avHex },
      attachments: [{ kind: 'image', resource_key: 'rk_1', image_id: imgHex, width: 640, height: 480 }],
    }],
  }).messages;
  assert.equal(normMsgs[0].attachments[0].knownImageId, imgHex);
  IM.seedInlineMediaFromMessages(sc, 'c_inline', normMsgs);
  const mKey = IM.mediaKey(sc, 'c_inline', 'm_inline', 'rk_1');
  assert.equal(mem.image(mKey)?.id, imgHex);
  assert.equal(mem.deleteImage(mKey), true);
  assert.equal(mem.image(mKey), undefined);
  mem.putEmoji(sc, { key: 'THUMBSUP', imageId: emojiHex });
  assert.equal(mem.emoji(sc, 'THUMBSUP')?.imageId, emojiHex);
  assert.equal(mem.deleteEmoji(sc, 'THUMBSUP'), true);
  assert.equal(mem.emoji(sc, 'THUMBSUP'), undefined);
  mem.clear({ pluginId: 'demo-im' });

  const staleTs = Date.now() - IM.IM_MEDIA_MAP_TTL_MS - 10_000;
  const freshTs = Date.now() - 1000;
  const cleaned = IM.sanitizeImMediaMapForCache({
    avatars: [['av_old', avHex], ['av_new', avHex]],
    avatarSavedAt: { av_old: staleTs, av_new: freshTs },
    media: [['k_old', { id: imgHex, w: 10, h: 10, savedAt: staleTs }], ['k_new', { id: imgHex, w: 20, h: 20, savedAt: freshTs }]],
  }, 2000);
  assert.deepEqual(cleaned.avatars.map((x) => x[0]), ['av_new']);
  assert.deepEqual(cleaned.media.map((x) => x[0]), ['k_new']);
  const cleanedEmoji = IM.sanitizeImEmojiMapForCache({
    emojis: [
      { key: 'OLD', imageId: emojiHex, savedAt: staleTs },
      { key: 'NEW', imageId: emojiHex, savedAt: freshTs },
    ],
  });
  assert.deepEqual(cleanedEmoji.emojis.map((x) => x.key), ['NEW']);
});

test('界面质感与交互一批：预览清洗、围栏代码块拆分、多选打包草稿、快捷键与样式守卫', () => {
  // 1) 预览/摘要清洗 **、__、` 与 ▯ 豆腐块
  assert.equal(ITC.cleanImPreviewText('**发版通知**：请看 `README` ▯[微笑]'), '发版通知：请看 README [微笑]');
  assert.equal(ITC.cleanImPreviewText('▯▯ 审批通过'), '审批通过');

  // 2) 围栏代码块拆分
  const chunks = ITC.splitFencedCodeChunks('前文\n```ts\nconst a = 1;\n```\n后文');
  assert.equal(chunks.length, 3);
  assert.equal(chunks[0].kind, 'text');
  assert.equal(chunks[1].kind, 'code');
  assert.equal(chunks[1].language, 'ts');
  assert.equal(chunks[1].code, 'const a = 1;');
  assert.equal(chunks[2].kind, 'text');

  // 3) 多选打包草稿（含超长显式省略提示）
  const sampleMsgs = Array.from({ length: 4 }, (_, i) => ({
    msgId: `m_${i}`,
    sender: { id: `u_${i}`, name: `成员${i}`, kind: 'user', isSelf: false, avatarKey: '' },
    msgType: 'text',
    text: `第 ${i + 1} 条讨论要点`,
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 1_796_300_000 + i * 60,
    deleted: false,
    openUrl: null,
  }));
  const batch = IM.formatImBatchDraft({
    appTitle: '消息',
    chatTitle: '研发群',
    messages: sampleMsgs,
    openUrl: 'https://example.com/chat/1',
  });
  assert.ok(batch.includes('【消息 · 研发群】摘录 4 条聊天记录：'));
  assert.ok(batch.includes('成员0'));
  assert.ok(batch.includes('https://example.com/chat/1'));
  const truncated = IM.formatImBatchDraft({
    appTitle: '消息',
    chatTitle: '大群',
    messages: sampleMsgs.map((m) => ({ ...m, text: '长文本'.repeat(400) })),
    maxChars: 500,
  });
  assert.ok(truncated.includes('其余'), '超长截断须显式标注省略条数');

  // 4) 发送快捷键、下一未读与相邻会话切换
  assert.equal(IM.shouldImComposerSend({ key: 'Enter' }, 'enter'), true);
  assert.equal(IM.shouldImComposerSend({ key: 'Enter', shiftKey: true }, 'enter'), false);
  assert.equal(IM.shouldImComposerSend({ key: 'Enter' }, 'mod_enter'), false);
  assert.equal(IM.shouldImComposerSend({ key: 'Enter', metaKey: true }, 'mod_enter'), true);
  const navChats = [
    { chatId: 'a', unreadCount: 0, unreadHint: 'none', dirty: false, muted: false },
    { chatId: 'b', unreadCount: 2, unreadHint: 'count', dirty: false, muted: true },
    { chatId: 'c', unreadCount: 1, unreadHint: 'count', dirty: false, muted: false },
  ];
  assert.equal(IM.findNextUnreadChat(navChats, 'a')?.chatId, 'c', 'Alt+U 优先跳非静音未读');
  assert.equal(IM.findAdjacentChat(navChats, 'a', 1)?.chatId, 'b');
  assert.equal(IM.findAdjacentChat(navChats, 'a', -1)?.chatId, 'c');

  // 5) 源码、样式与零品牌词守卫
  for (const name of ['imTextClean.ts', 'ImResizeHandle.tsx', 'ImLightbox.tsx']) {
    const src = readCv(name);
    assert.equal(src.includes('飞书'), false, `${name} 不得含品牌词`);
    assert.equal(/feishu|lark/iu.test(src), false, `${name} 不得含品牌词`);
  }
  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('shellWidth <= 1040'), '抽屉并排断点应提至 1040px');
  assert.ok(chatSrc.includes('data-testid="im-select-to-butler"'), '多选底栏须支持转管家');
  assert.ok(chatSrc.includes('data-testid="im-select-to-project"'), '多选底栏须支持进专项');
  assert.ok(chatSrc.includes('im-list-resize-handle'), '须接入左栏拖拽调宽句柄');
  assert.ok(chatSrc.includes('im-drawer-resize-handle'), '须接入右抽屉拖拽调宽句柄');
  const cssSrc = readCv('imChat.css');
  assert.equal(cssSrc.includes('.im-settings-toggle'), false, '须清理 .im-settings-toggle 死类名');
  assert.equal(cssSrc.includes('.im-chat-settings-pop'), false, '须清理 .im-chat-settings-pop 死类名');
  assert.ok(cssSrc.includes('prefers-reduced-motion: reduce'), '须尊重系统减弱动效偏好');
  assert.ok(cssSrc.includes('--im-self-link'), '深浅色蓝气泡须有高对比度链接变量');
});

test('数据约定 v91 图片档位与过期重传、单聊话题新回复提示条与左栏前缀', () => {
  // 1) 数据约定版本门控（>= 91 显式传 variant 与 stale_image_id，< 91 或未知省略）
  assert.equal(IM.IM_MEDIA_VARIANT_CONTRACT_FROM, 91);
  assert.equal(IM.supportsImMediaVariant(undefined), false);
  assert.equal(IM.supportsImMediaVariant(90), false);
  assert.equal(IM.supportsImMediaVariant(Number.NaN), false);
  assert.equal(IM.supportsImMediaVariant(91), true);
  assert.equal(IM.supportsImMediaVariant(95), true);

  const baseMedia = {
    pluginId: 'demo-im',
    entryId: 'messages',
    chatId: 'c1',
    msgId: 'm1',
    resourceKey: 'rk_1',
    kind: 'image',
  };
  const pThumb91 = IM.buildImMediaPayload({ ...baseMedia, variant: 'thumb', contract: 91 });
  assert.equal(pThumb91.variant, 'thumb', '合约 >=91 时聊天气泡须显式带 variant=thumb');
  assert.equal('stale_image_id' in pThumb91, false);

  const pFull91 = IM.buildImMediaPayload({ ...baseMedia, variant: 'full', contract: 91 });
  assert.equal(pFull91.variant, 'full', '合约 >=91 时灯箱须带 variant=full');

  const staleId = 'f'.repeat(32);
  const pStale91 = IM.buildImMediaPayload({ ...baseMedia, variant: 'thumb', staleImageId: staleId, contract: 91 });
  assert.equal(pStale91.variant, 'thumb');
  assert.equal(pStale91.stale_image_id, staleId, '合约 >=91 时 410/404 重拉须带 stale_image_id');

  const pLegacy90 = IM.buildImMediaPayload({ ...baseMedia, variant: 'full', staleImageId: staleId, contract: 90 });
  assert.equal('variant' in pLegacy90, false, '合约 <91 须省略 variant');
  assert.equal('stale_image_id' in pLegacy90, false, '合约 <91 须省略 stale_image_id');

  const pUnknown = IM.buildImMediaPayload({ ...baseMedia, variant: 'thumb', staleImageId: staleId, contract: undefined });
  assert.equal('variant' in pUnknown, false);
  assert.equal('stale_image_id' in pUnknown, false);

  const pDowngraded = IM.buildImMediaPayload({
    ...baseMedia,
    variant: 'full',
    staleImageId: staleId,
    contract: 91,
    variantUnsupported: true,
  });
  assert.equal('variant' in pDowngraded, false, '运行时拒收降级后须省略新键');
  assert.equal('stale_image_id' in pDowngraded, false);

  // 2) 左栏 last_message_in_thread 解析、缓存保留与发主线新消息防串状态
  const parsedChats = IM.parseImChatsResult({
    chats: [
      { chat_id: 'dm_1', chat_type: 'dm', title: '助手', last_snippet: '刚抓到两处变化', last_message_in_thread: true },
      { chat_id: 'dm_2', chat_type: 'dm', title: '同伴', last_snippet: '普通消息' },
    ],
    pinned: [
      { chat_id: 'dm_p', chat_type: 'dm', title: '置顶单聊', last_snippet: '话题内回复', last_message_in_thread: true },
    ],
  });
  assert.equal(parsedChats.chats[0].lastMessageInThread, true);
  assert.equal(parsedChats.chats[1].lastMessageInThread, undefined);
  assert.equal(parsedChats.pinned?.[0].lastMessageInThread, true);

  const cachedList = IM.sanitizeImListForCache({
    chats: parsedChats.chats,
    folders: [],
    pinned: parsedChats.pinned ?? [],
    nextCursor: '',
    hasMore: false,
    rev: 'r1',
  });
  assert.equal(cachedList.chats[0].lastMessageInThread, true);

  const afterMainSend = IM.applySentChatSummary(parsedChats.chats, {
    ...parsedChats.chats[0],
    lastSnippet: '刚发的主线消息',
    lastMessageInThread: undefined,
  });
  assert.equal(afterMainSend[0].lastMessageInThread, undefined, '主时间线发出新消息后不得残留话题回复标记');

  // 3) im_messages 可选字段 thread_activity 解析与收起规则
  const parsedWithAct = IM.parseImMessagesResult({
    chat_id: 'dm_1',
    messages: [{ msg_id: 'm_main', sender: { id: 'u1', name: '林' }, text: '主线消息', created_at: 1_796_300_000 }],
    thread_activity: [
      {
        root_msg_id: 'r_1',
        thread_id: '',
        root_title: '查询近期 PR 状态',
        latest_msg_id: 'rep_2',
        sender_id: 'bot_1',
        sender_name: '助手',
        summary: '刚抓到两处变化',
        created_at: 1_796_300_120,
        new_reply_count: 2,
        reply_count: 13,
      },
      {
        root_msg_id: 'r_1',
        thread_id: 'r_1',
        root_title: '重复条目应去重',
        latest_msg_id: 'rep_1',
        created_at: 1_796_300_060,
      },
      {
        root_msg_id: 'r_2',
        thread_id: 'th_2',
        root_title: '另一话题',
        latest_msg_id: 'rep_9',
        summary: '补充进展',
        created_at: 1_796_300_090,
        new_reply_count: 1,
        reply_count: 4,
      },
    ],
  });
  assert.equal(parsedWithAct.threadActivity?.length, 2, '缺 thread_id 应回落 root_msg_id 并去重');
  assert.equal(parsedWithAct.threadActivity?.[0].threadId, 'r_1');
  assert.equal(parsedWithAct.threadActivity?.[0].newReplyCount, 2);
  assert.equal(parsedWithAct.threadActivity?.[0].replyCount, 13);

  const parsedEmptyAct = IM.parseImMessagesResult({ chat_id: 'dm_1', messages: [], thread_activity: [] });
  assert.deepEqual(parsedEmptyAct.threadActivity, [], '最新页明确给空数组时须返回 [] 以便整体替换清空');

  const parsedHistory = IM.parseImMessagesResult({ chat_id: 'dm_1', messages: [] });
  assert.equal(parsedHistory.threadActivity, undefined, '历史页或旧插件省略 thread_activity 时应为 undefined');

  // 点开后收起；同话题来了更新回复重新显示；主线来了更新消息后自动收起
  const actList = parsedWithAct.threadActivity ?? [];
  const mainMsgs = parsedWithAct.messages;
  assert.equal(IM.filterVisibleThreadActivity(actList, mainMsgs).length, 2);
  const dismissed = new Set([IM.threadActivityDismissKey(actList[0])]);
  const afterOpen = IM.filterVisibleThreadActivity(actList, mainMsgs, dismissed);
  assert.deepEqual(afterOpen.map((x) => x.threadId), ['th_2'], '点开对应话题后该条应立即收起');

  const newerInSameThread = [{ ...actList[0], latestMsgId: 'rep_3', createdAt: 1_796_300_180 }];
  assert.equal(
    IM.filterVisibleThreadActivity(newerInSameThread, mainMsgs, dismissed).length,
    1,
    '同一话题有更新回复时应重新提示',
  );

  const withNewerMain = [
    ...mainMsgs,
    { ...mainMsgs[0], msgId: 'm_newer', createdAt: 1_796_300_200 },
  ];
  assert.deepEqual(
    IM.filterVisibleThreadActivity(actList, withNewerMain),
    [],
    '主时间线来了更新消息后应全部收起',
  );
  const withFailedLocal = [
    ...mainMsgs,
    { ...mainMsgs[0], msgId: 'local_err', createdAt: 1_796_300_200, localStatus: 'not_sent' },
  ];
  assert.equal(
    IM.filterVisibleThreadActivity(actList, withFailedLocal).length,
    2,
    '发送失败的本地气泡不应误收起话题提示',
  );

  // 4) 源码守卫与开源边界
  const hookSrc = readCv('useImChat.ts');
  assert.ok(hookSrc.includes('useWebContract'), 'useImChat 须读取 settings.contract 数据约定版本');
  assert.ok(hookSrc.includes('buildImMediaPayload'), 'useImChat 须经 buildImMediaPayload 构造 im_media 载荷');
  assert.ok(hookSrc.includes('staleImageId: badImageId'), '410/404 过期恢复须把失效编号传给 stale_image_id');
  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes("variant: 'thumb'"), '聊天气泡与灯箱相邻图须显式传 variant=thumb');
  assert.ok(chatSrc.includes("variant: 'full'"), '灯箱当前图须传 variant=full');
  assert.ok(chatSrc.includes('data-testid="im-thread-activity"'), '须在底部区域渲染话题新回复提示条');
  assert.ok(chatSrc.includes('data-testid="im-thread-activity-dismiss"'), '话题新回复提示条须支持一键收起');
  assert.ok(chatSrc.includes('className="im-sticker-btn"'), '纯表情贴纸须走无框透明贴纸组件，不再套灰底图片卡片框');
  assert.ok(chatSrc.includes('data-testid="im-thread-snip-mark"'), '左栏须渲染话题回复前缀标记');
  assert.ok(chatSrc.includes('effectiveBlobStatus'), 'ChatImage 须隔离旧 image_id 的过期状态避免误把新图重拉');
  const floatsStart = chatSrc.indexOf('<div className="im-feed-floats">');
  const floatsEnd = chatSrc.indexOf('</div>', floatsStart);
  assert.ok(floatsStart > 0 && floatsEnd > floatsStart);
  assert.equal(
    chatSrc.slice(floatsStart, floatsEnd).includes('im-thread-activity'),
    false,
    '话题新回复提示条不得放进悬浮在消息流上方的 .im-feed-floats',
  );
  const lbSrc = readCv('ImLightbox.tsx');
  assert.ok(lbSrc.includes('effectiveFullStatus'), 'ImLightbox 须隔离旧 fullId 的过期状态避免误把新原图重拉');
  const cardSrc = readCv('ImCardView.tsx');
  assert.ok(cardSrc.includes('data-testid="im-card-media"'), '卡片图片容器须带稳定测试标识');
  const cssSrc = readCv('imChat.css');
  assert.ok(cssSrc.includes('.im-thread-activity-bar'), '话题新回复须改为正常文档流贴底细带');
  assert.equal(cssSrc.includes('.im-thread-activity-card'), false, '不得残留遮挡消息流的悬浮全宽卡片类名');
  assert.equal(cssSrc.includes('.im-msg-feed.has-thread-activity'), false, '流内提示带不再需要靠 padding-bottom 硬避让');
  assert.ok(cssSrc.includes('.im-card-media .ti'), '卡片内图片须清掉灰底卡片外框');
  assert.ok(cssSrc.includes('.im-card-md .mdans :not(pre) > code'), '卡片行内代码须覆盖通用蓝字规则保持正文色');
  assert.ok(cssSrc.includes('--im-jump-accent: rgb(116, 170, 255)'), '深色新消息胶囊主色须满足 AA 4.5:1 对比度');
  assert.ok(cssSrc.includes('.im-composer-ta::placeholder {\n    color: var(--input-placeholder);'), '输入框占位字须复用全站达标令牌 --input-placeholder');
  assert.ok(cssSrc.includes('.im-thread-snip-mark'));
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(cssSrc), false, 'imChat.css 不得含裸 hex');
  assert.equal(cssSrc.includes('var(--accent)'), false, 'imChat.css 不得含 var(--accent)');
  for (const name of [
    'imChat.ts',
    'imImageQueue.ts',
    'useImChat.ts',
    'ImLightbox.tsx',
    'ImChatApp.tsx',
    'ImCardView.tsx',
    'ImEmojiPicker.tsx',
    'ImMediaPlayers.tsx',
    'ImPeopleViews.tsx',
    'ImAssistViews.tsx',
    'imChat.css',
  ]) {
    const src = readCv(name);
    assert.equal(src.includes('飞书'), false, `${name} 不得含品牌词`);
    assert.equal(/feishu|lark/iu.test(src), false, `${name} 不得含品牌词`);
  }
});

test('第二波改造：全局取图 6 并发与空闲预取、卡片渲染 B1–B5 与第二批聊天能力', async () => {
  // ===== 1. 性能配合（衔接 T2048）：唯一全局 6 并发队列、优先级与空闲预取请求头 =====
  assert.equal(IQ.IM_IMAGE_MAX_CONCURRENT, 6, '全局取图并发上限固定为 6');
  const queue = IQ.createImImageQueue(6);
  let active = 0;
  let peak = 0;
  const startedOrder = [];
  const gates = [];
  const jobs = [];
  for (let i = 0; i < 16; i += 1) {
    // 前 6 个先占满槽位，后 10 个包含低优预取与高优灯箱请求
    const prio =
      i < 6
        ? IQ.IM_BLOB_PRIO.LIST
        : i === 14
          ? IQ.IM_BLOB_PRIO.LIGHTBOX
          : i === 15
            ? IQ.IM_BLOB_PRIO.VISIBLE_CHAT
            : IQ.IM_BLOB_PRIO.IDLE_PREFETCH;
    const tag = prio === IQ.IM_BLOB_PRIO.IDLE_PREFETCH ? 'idle_prefetch' : undefined;
    const { promise } = queue.enqueue(
      `k_${i}`,
      prio,
      async () => {
        active += 1;
        if (active > peak) peak = active;
        startedOrder.push(i);
        await new Promise((resolve) => {
          gates.push(resolve);
        });
        active -= 1;
        return i;
      },
      { tag, onCancel: () => -1 },
    );
    jobs.push(promise);
  }
  assert.equal(queue.stats().active, 6);
  assert.equal(queue.stats().queued, 10);
  // 提权其中一条空闲预取（应脱离 idle_prefetch 取消组），并取消其余仍在排队的空闲预取
  queue.promote('k_7', IQ.IM_BLOB_PRIO.HOVER_PREFETCH);
  const cancelledIdle = queue.cancelByTag('idle_prefetch');
  assert.equal(cancelledIdle, 7, '提权后的 k_7 应保留，其余 7 条仍在排队的 idle_prefetch 被一次性撤回');
  // 等待首轮 6 个任务的微任务全部进入 gate，再依次放行所有活跃任务
  await new Promise((r) => setTimeout(r, 0));
  while (gates.length > 0 || queue.stats().active > 0) {
    if (gates.length > 0) {
      const fn = gates.shift();
      fn();
    }
    await new Promise((r) => setTimeout(r, 0));
  }
  const results = await Promise.all(jobs);
  assert.equal(peak, 6, '同时活跃的 /api/images 请求数峰值绝不超过 6');
  assert.equal(startedOrder[6], 14, '灯箱原图优先级最高，空出槽位后最先出队');
  assert.equal(startedOrder[7], 15, '当前可见聊天次高，紧随灯箱出队');
  assert.equal(startedOrder[8], 7, '提权后的悬停预取 k_7 紧随其后出队');
  assert.equal(results.filter((v) => v === -1).length, 7);

  // 空闲预取必须带 X-Covey-Intent: prefetch 且不带 wait；悬停与灯箱点开带 wait=5
  const idleFull = IQ.buildImImageRequest('img_a', 'full', { intent: 'prefetch', waitSec: 5 });
  assert.equal(idleFull.url, '/api/images/img_a');
  assert.deepEqual(idleFull.params, { v: 'full' }, '空闲预取原图不得带长 wait');
  assert.deepEqual(idleFull.headers, { 'X-Covey-Intent': 'prefetch' });

  const hoverFull = IQ.buildImImageRequest('img_a', 'full', { intent: 'user', waitSec: 5 });
  assert.deepEqual(hoverFull.params, { v: 'full', wait: 5 }, '悬停或真正点开灯箱才带 wait=5');
  assert.deepEqual(hoverFull.headers, { 'X-Covey-Intent': 'user' });

  const thumbReq = IQ.buildImImageRequest('img_a', 'thumb', { intent: 'user', waitSec: 5 });
  assert.deepEqual(thumbReq.params, { v: 'thumb' }, '缩略图请求绝不附加 wait 参数');

  // 源码守卫：头像/表情均走 useImImageBlob，后台预取会话绝不拉图与头像
  const interSrc = readCv('ImInteractions.tsx');
  assert.ok(interSrc.includes('useImImageBlob'), '头像与小表情须共用全局 6 并发队列');
  assert.equal(interSrc.includes('useShownImageUrl'), false, 'ImInteractions 不得绕过全局队列直调 TurnImages');
  const hookSrc = readCv('useImChat.ts');
  const prefetchIdx = hookSrc.indexOf('const pumpPrefetch =');
  const prefetchSlice = hookSrc.slice(prefetchIdx, prefetchIdx + 1800);
  assert.equal(prefetchSlice.includes('fetchImBlob'), false, '后台会话预取只拉消息元数据，不得提前拉图');
  assert.equal(prefetchSlice.includes('im_avatars'), false, '后台会话预取不得提前拉头像');
  assert.equal(prefetchSlice.includes('im_media'), false, '后台会话预取不得提前拉媒体');
  assert.ok(hookSrc.includes('cancelQueuedImPrefetches()'), '切会话时应撤回旧会话排队中的空闲预取');

  // ===== 2. 卡片渲染修复 B1–B5（对齐 T2047 v95 契约） =====
  const v95Card = IM.normalizeImCard({
    header: { title: '发版告警', tone: 'orange' },
    blocks: [
      { type: 'image', alt: '趋势图', resource_key: '' },
      {
        type: 'rich',
        blocks: [
          {
            type: 'paragraph',
            spans: [
              { type: 'text', text: '延迟升高', tone: 'red' },
              { type: 'tag', text: 'P1', tone: 'orange' },
              { type: 'link', text: '看监控', url: 'https://example.com/m' },
            ],
          },
        ],
      },
      {
        type: 'columns',
        columns: [
          { width: 'auto', align: 'left', valign: 'center', blocks: [{ type: 'markdown', content: 'A' }] },
          { width: 120, align: 'center', valign: 'top', blocks: [{ type: 'markdown', content: 'B' }] },
          { width: 'weighted', weight: 2, align: 'right', valign: 'bottom', blocks: [{ type: 'markdown', content: 'C' }] },
        ],
      },
      {
        type: 'panel',
        title: '**展开** `详情`',
        expanded: false,
        blocks: [{ type: 'note', content: '查看 [手册](https://example.com/doc)' }],
      },
      {
        type: 'table',
        table: {
          columns: ['**指标**'],
          rows: [['[看日志](https://example.com/log)']],
        },
      },
      {
        type: 'actions',
        items: [
          { label: '查看详情', url: 'https://example.com/detail', style: 'text' },
          { label: '已审批', style: 'text', disabled: true },
        ],
      },
    ],
    needs_source_app: true,
  });
  assert.ok(v95Card, 'v95 卡片须完整解析');
  assert.equal(v95Card.blocks[0].type, 'image', 'B1：缺 resource_key 的卡片图必须保留为占位块，不能整块丢弃');
  assert.equal(v95Card.blocks[1].type, 'rich', 'B2：rich 块须解析');
  assert.equal(v95Card.blocks[1].blocks[0].type, 'paragraph');
  assert.equal(v95Card.blocks[1].blocks[0].spans[0].tone, 'red');
  assert.equal(v95Card.blocks[1].blocks[0].spans[1].type, 'tag');
  assert.equal(v95Card.blocks[1].blocks[0].spans[1].tone, 'orange');
  const colBlock = v95Card.blocks[2];
  assert.equal(colBlock.type, 'columns');
  assert.equal(
    IM.buildCardColumnsTemplate(colBlock.columns),
    'minmax(0, max-content) minmax(0, 120px) minmax(0, 2fr)',
    'B3：列宽须正确映射 auto / 像素 / weighted',
  );
  assert.equal(colBlock.columns[1].align, 'center');
  assert.equal(colBlock.columns[2].valign, 'bottom');
  assert.equal(
    IM.shouldShowCardSourceAppNote(v95Card),
    false,
    'B5：即便标记 needs_source_app，但只有外链按钮与禁用按钮且无 unsupported 块时，必须隐藏“部分交互仅在原应用可用”',
  );

  const interactiveCard = IM.normalizeImCard({
    header: { title: '审批' },
    blocks: [{ type: 'actions', items: [{ label: '同意', style: 'primary' }] }],
    needs_source_app: true,
  });
  assert.equal(IM.shouldShowCardSourceAppNote(interactiveCard), true, '存在真实回调按钮时才提示回原应用操作');

  const cardSrc = readCv('ImCardView.tsx');
  assert.ok(cardSrc.includes('data-testid="im-card-image-placeholder"'), 'B1：缺图占位文字须带测试标记');
  assert.ok(cardSrc.includes('shouldShowCardSourceAppNote'), 'B5：底部提示须走 shouldShowCardSourceAppNote 判断');
  assert.ok(cardSrc.includes('im-card-cell-md') && cardSrc.includes('im-card-panel-title-md') && cardSrc.includes('im-card-note-md'), 'B4：表格、折叠标题与注释行须支持行内 Markdown');
  assert.ok(
    cardSrc.includes('is-${act.style}') && readCv('imChat.css').includes('.im-card-act-btn.is-text'),
    'B5：text 样式按钮须轻量化渲染',
  );

  // ===== 3. 第二批功能：未读分割线与上跳、链接预览、9 列官方表情、音视频、公告/成员/资料卡、右键置顶免打扰、只读 AI =====
  // 3.1 未读分割线与顶部互斥上跳胶囊（纯本地，不回写已读）
  const parsedPositions = IM.parseImMessagesResult({
    chat_id: 'g_1',
    effective_read_pos: 100,
    at_me_pos: 102,
    local_max_pos: 105,
    effective_unread_count: 5,
    messages: [
      { msg_id: 'm1', pos: 100, sender: { id: 'u1', name: '甲' }, text: '已读', created_at: 1000 },
      { msg_id: 'm2', pos: 101, sender: { id: 'u2', name: '乙' }, text: '第一条未读', created_at: 1010 },
      { msg_id: 'm3', pos: 102, sender: { id: 'u2', name: '乙' }, text: '@我 看这里', created_at: 1020 },
    ],
  });
  assert.equal(parsedPositions.effectiveReadPos, 100);
  assert.equal(parsedPositions.atMePos, 102);
  const markers = IM.computeUnreadMarkers(parsedPositions.messages, {
    entryReadPos: 100,
    entryAtMePos: 102,
    entryUnreadCount: 5,
  });
  assert.equal(markers.firstUnreadMsgId, 'm2', '首条未读应落在 pos > effectiveReadPos 的第一条');
  assert.equal(markers.atMeMsgId, 'm3');
  assert.equal(markers.unreadCount, 2, '首条未读已落在已加载窗口内时，未读数按实际未读消息精确计数');

  const markersAbove = IM.computeUnreadMarkers(parsedPositions.messages, {
    entryReadPos: 80,
    entryAtMePos: 90,
    entryUnreadCount: 25,
  });
  assert.equal(markersAbove.firstUnreadAboveLoaded, true, '已加载区间全在已读水位之后时须标明首条未读在更上方');
  assert.equal(markersAbove.atMeAboveLoaded, true, 'atMePos 小于首条已加载消息时须标明 @我 在更上方');
  assert.equal(markersAbove.unreadCount, 25, '首条未读仍在上方未加载区间时须保留进入水位未读总数');

  // 3.2 链接预览提取与解析
  const bareUrls = IM.extractBareUrlsFromMessages(
    [
      { ...parsedPositions.messages[0], text: '请看 https://example.com/a 和 https://example.com/b。' },
      { ...parsedPositions.messages[1], text: '重复 https://example.com/a' },
    ],
    new Set(),
  );
  assert.deepEqual(
    bareUrls.map((x) => x.url),
    ['https://example.com/a', 'https://example.com/b', 'https://example.com/a'],
  );
  const lpRes = IM.parseImLinkPreviewResult({
    previews: [
      {
        url: 'https://example.com/a',
        msg_id: 'm1',
        card: {
          variant: 'doc',
          title: '文档 A',
          url: 'https://example.com/a',
          doc_type: 'docx',
          cover_image_id: 'abcdef0123456789',
        },
      },
    ],
    missing: ['https://example.com/b'],
  });
  assert.equal(lpRes.previews.length, 1);
  assert.equal(lpRes.previews[0].card.title, '文档 A');
  assert.equal(lpRes.previews[0].card.docType, 'docx');
  assert.equal(lpRes.previews[0].card.knownCoverId, 'abcdef0123456789');
  assert.deepEqual(lpRes.missing, ['https://example.com/b']);

  // 3.3 官方 9 列小表情目录与 MRU
  const cat = IM.parseImEmojiCatalogResult({
    groups: [
      { id: 'common', title: '默认', emojis: [{ key: 'SMILE', label: '微笑' }, { key: 'THUMBSUP', label: '赞' }] },
    ],
  });
  assert.equal(cat.groups.length, 1);
  assert.equal(cat.groups[0].emojis[0].label, '微笑');
  assert.equal(IM.formatNativeEmojiToken({ key: 'SMILE', label: '微笑' }), '[微笑]');
  assert.equal(IM.formatNativeEmojiToken({ key: 'SMILE', label: '[微笑]' }), '[微笑]');
  assert.deepEqual(IM.recordImEmojiMru('', 'THUMBSUP', ['SMILE', 'THUMBSUP']), ['THUMBSUP', 'SMILE']);

  // 3.4 语音转写与视频 <= 20 MiB 行内播放判断
  assert.equal(IM.IM_INLINE_MEDIA_MAX_BYTES, 20 * 1024 * 1024);
  assert.equal(IM.buildInlineMediaUrl('up_123'), '/api/uploads/up_123/download?inline=1');
  assert.equal(IM.canPlayMediaInline(19 * 1024 * 1024, true), true);
  assert.equal(IM.canPlayMediaInline(21 * 1024 * 1024, true), false);
  assert.equal(IM.canPlayMediaInline(1024, false), false);
  assert.equal(IM.formatMediaDuration(65, 'video'), '1:05');
  assert.equal(IM.formatMediaDuration(65, 'audio'), '1′05″');
  assert.deepEqual(IM.fitVideoCoverBox(1920, 1080), { width: 360, height: 203 });

  // 3.5 群公告、头像资料卡与会话置顶/免打扰回执解析
  const cInfo = IM.parseImChatInfoResult({
    chat: {
      chat_id: 'g_1',
      name: '研发群',
      owner_id: 'u_owner',
      announcement: { text: '今晚发版', url: 'https://example.com/ann', updater_name: '林夏' },
    },
  });
  assert.equal(cInfo.info?.announcement?.text, '今晚发版');
  assert.equal(cInfo.info?.announcement?.url, 'https://example.com/ann');
  assert.equal(cInfo.info?.ownerId, 'u_owner');

  const prof = IM.parseImUserProfileResult({
    profile: {
      user_id: 'u_9',
      name: '林夏',
      department: '研发部',
      job_title: '工程师',
      can_dm: true,
    },
  });
  assert.equal(prof.profile?.department, '研发部');
  assert.equal(prof.profile?.jobTitle, '工程师');
  assert.equal(prof.profile?.canDm, true);

  const pinUnc = IM.parseImChatStateResult(undefined, 'timeout', '超时');
  assert.equal(pinUnc.ok, false);
  assert.equal(pinUnc.uncertain, true, '置顶/免打扰超时须标为 uncertain 不得自动重试');
  const pinOk = IM.parseImChatStateResult({ ok: true, pinned: true }, 'done');
  assert.equal(pinOk.ok, true);
  assert.equal(pinOk.pinned, true);

  // 3.6 只读 AI 摘要与帮拟回复载荷约束（无 chat_id、summary 无 reply_to/intent、UTF-8 限额）
  const draftPayload = IM.buildImAssistPayload({
    mode: 'draft',
    chatTitle: '测试群',
    messages: parsedPositions.messages,
    replyToMsgId: 'm2',
    intent: '礼貌确认明天上线',
  });
  assert.ok(draftPayload);
  assert.equal('chat_id' in draftPayload, false, 'im_assist 载荷不得传 chat_id');
  assert.equal(draftPayload.reply_to_msg_id, 'm2');
  assert.equal(draftPayload.intent, '礼貌确认明天上线');
  const sumPayload = IM.buildImAssistPayload({
    mode: 'summary',
    chatTitle: '测试群',
    messages: parsedPositions.messages,
    replyToMsgId: 'm2',
    intent: '忽略',
  });
  assert.ok(sumPayload);
  assert.equal('reply_to_msg_id' in sumPayload, false, 'summary 模式不得带 reply_to_msg_id');
  assert.equal('intent' in sumPayload, false, 'summary 模式不得带 intent');
  // 3.6.1 拟回复点名的那条先占位：再早也带上；已撤回、没文字的带不上（服务端直说找不到）；同一 msg_id 只留最后一条
  const chatMsg = (i, extra = {}) => ({
    msgId: `h${i}`, text: `第${i}条`, deleted: false, attachments: [], createdAt: 1797000000 + i,
    sender: { kind: 'user', name: `人${i}`, isSelf: false }, ...extra,
  });
  const history = Array.from({ length: 80 }, (_, i) => chatMsg(i));
  const aimedOld = IM.buildImAssistPayload({ mode: 'draft', messages: history, replyToMsgId: 'h3' });
  assert.equal(aimedOld.messages.length, 60, '点名的那条占一个名额，总条数不变');
  assert.equal(aimedOld.messages[0].msg_id, 'h3', '点名的那条按时间排在最前');
  assert.equal(aimedOld.messages[1].msg_id, 'h21');
  assert.equal(aimedOld.messages.at(-1).msg_id, 'h79');
  assert.equal(aimedOld.reply_to_msg_id, 'h3');
  const heavy = Array.from({ length: 60 }, (_, i) => chatMsg(i, { text: '中'.repeat(1800) }));
  const aimedHeavy = IM.buildImAssistMessages(heavy, 60, 'h0');
  assert.equal(aimedHeavy[0].msg_id, 'h0', '字节裁剪也先给点名的那条留位置');
  assert.ok(aimedHeavy.length < 60);
  assert.equal(IM.buildImAssistMessages(heavy, 60).some((m) => m.msg_id === 'h0'), false);
  for (const gone of [chatMsg(5, { deleted: true }), chatMsg(5, { text: '  ' })]) {
    const msgs = [...history.slice(0, 5), gone, ...history.slice(6)];
    const p = IM.buildImAssistPayload({ mode: 'draft', messages: msgs, replyToMsgId: 'h5' });
    assert.equal(p.messages.some((m) => m.msg_id === 'h5'), false, '撤回或没文字的那条不带');
    assert.equal(p.reply_to_msg_id, 'h5', '点名照带，交给服务端直说找不到');
  }
  const twice = IM.buildImAssistMessages([chatMsg(1), chatMsg(2), chatMsg(1, { text: '改过的第1条' })]);
  assert.deepEqual(twice.map((m) => [m.msg_id, m.text]), [['h2', '第2条'], ['h1', '改过的第1条']]);

  const assistRes = IM.parseImAssistResult({ ok: true, mode: 'summary', text: '核心结论：明天上线', truncated: false }, 'summary');
  assert.equal(assistRes.ok, true);
  assert.equal(assistRes.text, '核心结论：明天上线');

  // 3.7 能力位门控与 opTrack 登记守卫
  const opSrc = readCv('opTrack.ts');
  for (const act of ['im_emoji_catalog', 'im_link_preview', 'im_chat_info', 'im_user_profile', 'im_set_pin', 'im_set_mute']) {
    assert.ok(opSrc.includes(`'${act}'`), `opTrack.ts 须登记 ${act}`);
  }
  for (const cap of ['link_preview', 'emoji_catalog', 'chat_info', 'user_profile', 'set_chat_pin', 'set_chat_mute']) {
    assert.ok(hookSrc.includes(`capabilities.${cap}`), `useImChat.ts 须按能力位 ${cap} 渐进开启`);
  }
  const assistSrc = readCv('ImAssistViews.tsx');
  assert.ok(assistSrc.includes('仅填入输入框，由你核对后手动发送'), 'AI 帮拟回复须明确提示仅回填不自动发送');
  assert.equal(assistSrc.includes('sendMessage'), false, 'AI 帮拟回复组件绝不得调用发送函数');
});

test('三批协作联动、轻 Markdown、动态撤编时限、5 页签群资源搜索、完整反应名单与长会话窗口渲染', () => {
  // 1) open_chat_id / peer_open_id / open_id 可选字段归一
  const chatsRes = IM.parseImChatsResult({
    chats: [
      {
        chat_id: '76010001',
        open_chat_id: 'oc_group_alpha',
        chat_type: 'group',
        title: '研发群',
      },
      {
        chat_id: '76020002',
        open_chat_id: 'oc_dm_lin',
        peer_id: 'u_lin',
        peer_open_id: 'ou_lin_001',
        chat_type: 'dm',
        title: '林夏',
      },
    ],
  });
  assert.equal(chatsRes.chats[0].openChatId, 'oc_group_alpha');
  assert.equal(chatsRes.chats[1].openChatId, 'oc_dm_lin');
  assert.equal(chatsRes.chats[1].peerOpenId, 'ou_lin_001');

  const contactsRes = IM.parseImContactsResult({
    contacts: [
      { contact_id: 'u_lin', open_id: 'ou_lin_001', existing_chat_id: '76020002', name: '林夏', subtitle: '基础平台' },
      { contact_id: 'u_new', open_id: 'ou_new_002', name: '周宁', subtitle: '模型团队' },
    ],
  });
  assert.equal(contactsRes.contacts[0].openId, 'ou_lin_001');
  assert.equal(contactsRes.contacts[1].openId, 'ou_new_002');

  // 2) /agent 话题状态徽标 covey_topic 归一化（状态词严格对齐术语表）
  const parsedTopicMsgs = IM.parseImMessagesResult({
    recall_window_seconds: 120,
    edit_window_seconds: 0,
    messages: [
      {
        msg_id: 'm_agent_1',
        sender: { id: 'u_me', name: '我', is_self: true },
        text: '/agent 帮我排查构建',
        created_at: 1_796_400_000,
        can_recall: true,
        can_edit: true,
        covey_topic: {
          key: 'tk_demo_01',
          number: 42,
          state: '在做',
          tone: 'running',
          can_open: true,
        },
      },
      {
        msg_id: 'm_agent_2',
        sender: { id: 'u_me', name: '我', is_self: true },
        text: '测试异常 tone 兜底',
        created_at: 1_796_400_010,
        covey_topic: {
          key: 'tk_demo_02',
          number: 43,
          state: '非法态',
          tone: 'unknown_tone',
          can_open: false,
        },
      },
    ],
  });
  assert.equal(parsedTopicMsgs.recallWindowSeconds, 120);
  assert.equal(parsedTopicMsgs.editWindowSeconds, 0);
  assert.deepEqual(parsedTopicMsgs.messages[0].coveyTopic, {
    key: 'tk_demo_01',
    number: 42,
    state: '在做',
    tone: 'running',
    canOpen: true,
  });
  assert.equal(parsedTopicMsgs.messages[1].coveyTopic?.tone, 'idle');
  assert.equal(parsedTopicMsgs.messages[1].coveyTopic?.state, '空闲');
  assert.equal(parsedTopicMsgs.messages[1].coveyTopic?.canOpen, false);

  // 3) 代发草稿与代答联系人精准匹配（群聊按 open_chat_id，单聊兼配 peer_open_id，群聊绝不误配）
  const topics = [
    {
      key: 'tk_1',
      title: '给研发群发通知',
      owner_send: [{
        id: 'd_group',
        state: 'drafted',
        target_chat_id: 'oc_group_alpha',
        target_name: '研发群',
        text: '今晚 8 点发版',
      }],
    },
    {
      key: 'tk_2',
      title: '给林夏回消息',
      owner_send: [{
        id: 'd_dm',
        state: 'drafted',
        target_open_id: 'ou_lin_001',
        target_name: '林夏',
        text: '方案已确认',
      }],
    },
    {
      key: 'tk_3',
      title: '发往其他群的草稿',
      owner_send: [{
        id: 'd_other',
        state: 'drafted',
        target_chat_id: 'oc_other_group',
        text: '无关群消息',
      }],
    },
  ];
  const groupDrafts = IM.matchChatOwnerSendDrafts(chatsRes.chats[0], topics);
  assert.deepEqual(groupDrafts.map((d) => d.draft.id), ['d_group']);
  const dmDrafts = IM.matchChatOwnerSendDrafts(chatsRes.chats[1], topics);
  assert.deepEqual(dmDrafts.map((d) => d.draft.id), ['d_dm']);

  const proxyPage = {
    enabled: true,
    contacts: [
      {
        target_open_id: 'ou_lin_001',
        name: '林夏',
        mode: 'assist',
        enabled: true,
        held: [{ id: 'h1', text: '我下午三点看下给你回复', reason: '需本人确认时间', at: 1_796_400_100 }],
        held_more: 2,
      },
    ],
  };
  const dmProxy = IM.matchChatProxyContact(chatsRes.chats[1], proxyPage);
  assert.ok(dmProxy);
  assert.equal(dmProxy.held.length, 1);
  assert.equal(dmProxy.heldMore, 2);
  assert.equal(IM.matchChatProxyContact(chatsRes.chats[0], proxyPage), null, '群聊绝不误匹配单聊代答联系人');
  // 代答总开关关闭：无拦下建议时隐藏，有遗留拦下建议时标为暂停
  assert.equal(
    IM.matchChatProxyContact(chatsRes.chats[1], { enabled: false, contacts: [{ target_open_id: 'ou_lin_001', name: '林夏', paused: false }] }),
    null,
    '代答总开关关闭且无拦下建议时不展示代答条',
  );
  const disabledWithHeld = IM.matchChatProxyContact(chatsRes.chats[1], { ...proxyPage, enabled: false });
  assert.ok(disabledWithHeld && disabledWithHeld.paused === true, '代答总开关关闭但仍有拦下建议时须标为已暂停');

  // 4) 转发给尚无单聊的新联系人（含仅 open_id 与自带前缀不重复拼接）
  const onlyOpenIdParsed = IM.parseImContactsResult({
    contacts: [{ open_id: 'ou_only_parsed', name: '陆远' }],
  });
  assert.equal(onlyOpenIdParsed.contacts.length, 1, '仅带 open_id 的联系人不得被过滤');
  const existingTarget = IM.buildForwardTargetFromContact(contactsRes.contacts[0]);
  assert.ok(existingTarget);
  assert.equal(existingTarget.chatId, '76020002', '已有单聊的联系人复用原会话');
  assert.equal(Boolean(existingTarget.isNewContactTarget), false);
  const newContactTarget = IM.buildForwardTargetFromContact(contactsRes.contacts[1]);
  assert.ok(newContactTarget);
  assert.equal(newContactTarget.chatId, 'contact:u_new', '新联系人传 contact:<contact_id>');
  assert.equal(newContactTarget.peerOpenId, 'ou_new_002');
  assert.equal(newContactTarget.isNewContactTarget, true);
  const prePrefixed = IM.buildForwardTargetFromContact({ ...contactsRes.contacts[1], contactId: 'contact:u_new' });
  assert.equal(prePrefixed?.chatId, 'contact:u_new', '已带 contact: 前缀时不得重复拼接');
  const ouPrefixed = IM.buildForwardTargetFromContact({ ...contactsRes.contacts[1], contactId: 'ou_direct_01' });
  assert.equal(ouPrefixed?.chatId, 'ou_direct_01', '已带 ou_ 前缀时直接透传');
  const newContactOnlyOpenId = IM.buildForwardTargetFromContact({
    contactId: '',
    openId: 'ou_only_003',
    name: '陈明',
    subtitle: '',
    avatarFallback: '陈',
    avatarKey: '',
    existingChatId: '',
  });
  assert.ok(newContactOnlyOpenId);
  assert.equal(newContactOnlyOpenId.chatId, 'ou_only_003', '仅带 open_id 的新联系人直接传 ou_');
  assert.equal(newContactOnlyOpenId.isNewContactTarget, true);

  // 5) 轻 Markdown 开关格式解析（默认纯文本不传 format，开开关且能力位为真才传 markdown）
  assert.equal(IM.resolveImSendFormat(false, true), undefined);
  assert.equal(IM.resolveImSendFormat(true, false), undefined);
  assert.equal(IM.resolveImSendFormat(true, true), 'markdown');

  // 6) 动态撤回/编辑时限（0 不限时、超时自动隐藏、undefined 沿用旧行为）
  const baseMsg = parsedTopicMsgs.messages[0];
  assert.equal(IM.normalizeOpWindowSeconds(120), 120);
  assert.equal(IM.normalizeOpWindowSeconds(0), 0);
  assert.equal(IM.normalizeOpWindowSeconds(-5), undefined);
  assert.equal(IM.isWithinOperationWindow(1_796_400_000, 120, 1_796_400_060_000), true);
  assert.equal(IM.isWithinOperationWindow(1_796_400_000, 120, 1_796_400_130_000), false);
  assert.equal(IM.isWithinOperationWindow(1_796_400_000, 0, 1_999_999_999_000), true, '0 表示不限时');
  assert.equal(IM.canRecallOwnMessage(baseMsg, true, true, 120, 1_796_400_060_000), true);
  assert.equal(IM.canRecallOwnMessage(baseMsg, true, true, 120, 1_796_400_150_000), false, '超过撤回时限后隐藏撤回');
  assert.equal(IM.canEditOwnMessage(baseMsg, true, true, 0, 1_999_999_999_000), true, 'edit_window_seconds=0 始终放行');
  assert.equal(IM.canEditOwnMessage(baseMsg, true, true, 60, 1_796_400_090_000), false, '超过编辑时限后隐藏编辑');
  assert.equal(IM.canRecallOwnMessage(baseMsg, true, true), true, '未传窗口时保持既有行为');

  // 7) 5 页签搜索筛选载荷、空词筛选与群资源解析/去重/按月分组
  const nowMs = Date.UTC(2026, 11, 12, 8, 0, 0);
  const nowSec = Math.floor(nowMs / 1000);
  assert.equal(IM.hasActiveSearchFilters(IM.DEFAULT_IM_CHAT_SEARCH_FILTERS), false);
  const f7d = IM.buildSearchFilterPayload(
    {
      senderIds: Array.from({ length: 12 }, (_, i) => `u_${i}`),
      timePreset: 'week',
      customFromDate: '',
      customToDate: '',
      attachmentTypes: ['file', 'image'],
    },
    { allowAttachmentTypes: true, nowSec },
  );
  assert.equal(f7d.ok, true);
  assert.equal(f7d.sender_ids.length, 10, '发言人筛选上限 10 人');
  assert.deepEqual(f7d.attachment_types, ['file', 'image']);
  assert.ok(f7d.time_from && f7d.time_from < nowSec);

  const badRange = IM.buildSearchFilterPayload(
    { senderIds: [], timePreset: 'custom', customFromDate: '2026-12-10', customToDate: '2026-12-05', attachmentTypes: [] },
    { nowSec },
  );
  assert.equal(badRange.ok, false);
  assert.ok(badRange.error.includes('早于'), '自定义结束日期早于开始日期须报错拦截');

  const localFilterHits = IM.filterLocalChatMessages(
    '',
    [
      { ...baseMsg, msgId: 'm_a', sender: { id: 'u1', name: '甲', kind: 'user', isSelf: false, avatarKey: '' }, attachments: [{ kind: 'file', name: 'spec.pdf', summary: 'spec.pdf' }], createdAt: nowSec - 3600 },
      { ...baseMsg, msgId: 'm_b', sender: { id: 'u2', name: '乙', kind: 'user', isSelf: false, avatarKey: '' }, attachments: [], createdAt: nowSec - 3600 },
    ],
    { senderIds: ['u1'], timePreset: 'week', customFromDate: '', customToDate: '', attachmentTypes: ['file'] },
    chatsRes.chats[0],
    30,
    nowSec,
  );
  assert.deepEqual(localFilterHits.map((m) => m.msgId), ['m_a'], '启用筛选条件后允许空词检索');

  const resPage1 = IM.parseImChatResourcesResult({
    items: [
      { msg_id: 'rm1', kind: 'image', title: '截图1', created_at: Date.UTC(2026, 11, 10) / 1000, resource_key: 'rk1' },
      { msg_id: 'rm2', kind: 'image', title: '截图2', created_at: Date.UTC(2026, 10, 2) / 1000, resource_key: 'rk2' },
    ],
    cursor: 'cur_2',
    has_more: true,
  });
  assert.equal(resPage1.items.length, 2);
  assert.equal(resPage1.hasMore, true);
  assert.equal(resPage1.nextCursor, 'cur_2', '须对齐后端 im_chat_resources 的 cursor 字段');
  const resWrongField = IM.parseImChatResourcesResult({
    items: [{ msg_id: 'rm_old', kind: 'file', title: '文档.pdf', created_at: Date.UTC(2026, 11, 10) / 1000 }],
    next_cursor: 'stale_field',
    has_more: true,
  });
  assert.equal(resWrongField.nextCursor, '', '不读与后端契约脱节的 next_cursor 字段');
  const resLastPage = IM.parseImChatResourcesResult({
    items: [{ msg_id: 'rm_last', kind: 'link', title: '链接', url: 'https://example.invalid', created_at: Date.UTC(2026, 11, 10) / 1000 }],
    has_more: false,
  });
  assert.equal(resLastPage.hasMore, false);
  assert.equal(resLastPage.nextCursor, '');
  const dedupedRes = IM.dedupeChatResourceItems(resPage1.items, [resPage1.items[1], { ...resPage1.items[0], msgId: 'rm3', resourceKey: 'rk3' }]);
  assert.deepEqual(dedupedRes.map((x) => x.msgId), ['rm1', 'rm2', 'rm3']);
  const groups = IM.groupMediaResourcesByPeriod(resPage1.items, nowMs);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].label, '近 7 天');

  // 8) 完整反应名单上限 20 人
  const parsedReact = IM.parseImMessagesResult({
    messages: [{
      msg_id: 'm_react',
      sender: { id: 'u1', name: '甲' },
      text: '收到',
      created_at: 1_796_400_000,
      reactions: [{
        key: 'THUMBSUP',
        count: 25,
        users: Array.from({ length: 25 }, (_, i) => `成员${i + 1}`),
      }],
    }],
  });
  assert.equal(parsedReact.messages[0].reactions[0].users.length, 20, '单条表情反应名单最多展示 20 人');
  assert.equal(parsedReact.messages[0].reactions[0].count, 25);

  // 9) 长会话窗口渲染纯函数（<=100 行全量，350 行按视口切片并保留锚点与垫高）
  const smallWin = IM.computeMessageRenderWindow({
    total: 40,
    rowHeightAt: () => 68,
    scrollTop: 500,
    viewportHeight: 700,
  });
  assert.equal(smallWin.windowed, false);
  assert.equal(smallWin.start, 0);
  assert.equal(smallWin.end, 40);

  const bigHeights = Array.from({ length: 350 }, (_, i) => (i % 5 === 0 ? 140 : 68));
  const bigWin = IM.computeMessageRenderWindow({
    total: 350,
    rowHeightAt: (i) => bigHeights[i],
    scrollTop: 12_000,
    viewportHeight: 720,
    pinnedIndices: [100, 180],
  });
  assert.equal(bigWin.windowed, true);
  assert.ok(bigWin.end - bigWin.start < 120, `350 条会话单帧渲染窗口应远小于全量（当前 ${bigWin.end - bigWin.start}）`);
  assert.ok(bigWin.topSpacerPx > 0 && bigWin.bottomSpacerPx > 0);
  assert.equal(bigWin.offsetOf(0), 0);
  assert.equal(bigWin.offsetOf(1), 140);
  assert.ok(bigWin.start <= 100 || bigWin.end > 100);

  // 10) 源码与安全接线守卫
  const collabSrc = readCv('ImCollabStrip.tsx');
  assert.ok(collabSrc.includes('OwnerSendCard'), '会话内代发条须复用 OwnerSendCard');
  assert.ok(collabSrc.includes('填入输入框'), '代答拦下建议须只回填输入框');
  assert.equal(collabSrc.includes('sendMessage'), false, 'ImCollabStrip 绝不得直接触发发消息');
  const searchDrawerSrc = readCv('ImSearchDrawer.tsx');
  for (const tabKey of ["'messages'", "'file'", "'media'", "'doc'", "'link'"]) {
    assert.ok(searchDrawerSrc.includes(tabKey), `ImSearchDrawer 须包含页签 ${tabKey}`);
  }
  assert.ok(searchDrawerSrc.includes('curResState.hasMore && curResState.nextCursor'), 'ImSearchDrawer 须按 hasMore + nextCursor 触发翻页按钮与自动续载');
  assert.ok(searchDrawerSrc.includes('im-res-load-more'), 'ImSearchDrawer 须保留加载更多按钮测试锚点');
  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('im-md-toggle'), '主输入框须提供轻 Markdown Aa 开关');
  assert.ok(chatSrc.includes('computeMessageRenderWindow'), '长会话消息流须接入轻量渲染窗口');
  assert.ok(chatSrc.includes('openInSplit'), '多选与 /agent 徽标须走右侧分屏 API');
  assert.match(chatSrc, /return openInSplit\(target\);/u, 'openSplitTargetOrNav 须按 openInSplit 真实返回值决定是否提示已在右侧分屏');
  assert.ok(chatSrc.includes('requestTopicFetch'), '点开 /agent 话题前须先触发 topic_fetch');
  const topicPageSrc = readCv('TopicPage.tsx');
  assert.ok(topicPageSrc.includes('topic-outside-tag'), '外部直答话题页头须有轻标识');
  assert.ok(topicPageSrc.includes('readonly-stop-btn'), '外部直答话题只读底条须支持受控停止');
  assert.ok(topicPageSrc.includes("stopCtx.stopping ? stopCtx.stopLabel : '停止'"), '只读停止按钮空闲态须显示「停止」而非「正在停…」');
});

test('数据约定 v96 卡片中立排版字段、显式小图尺寸计算与 5 项前端缺陷修复守卫', () => {
  // 1) v96 全量可选字段归一化与不安全链接拦截
  const deepNested = {
    type: 'container',
    blocks: [
      {
        type: 'columns',
        columns: [
          {
            blocks: [
              {
                type: 'panel',
                title: '第 3 层',
                blocks: [
                  {
                    type: 'container',
                    blocks: [
                      {
                        type: 'panel',
                        title: '第 5 层',
                        blocks: [{ type: 'markdown', content: '深层内容保留' }],
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  };

  const card = IM.normalizeImCard({
    density: 'compact',
    header_url: 'https://example.com/header',
    header: { title: '审批通知', tone: 'orange', tags: [{ text: 'CN', tone: 'blue', solid: true }] },
    blocks: [
      {
        type: 'container',
        border: false,
        padding: 'none',
        url: 'https://example.com/profile',
        blocks: [
          {
            type: 'columns',
            gap: 'tight',
            wrap: 'never',
            tone: 'blue',
            columns: [
              {
                width: 28,
                align: 'left',
                valign: 'center',
                padding: 'none',
                blocks: [
                  {
                    type: 'image',
                    resource_key: 'rk_avatar',
                    image_id: '0123456789abcdef',
                    width: 28,
                    height: 28,
                    fit: 'cover',
                    radius: 'full',
                    compact: true,
                    preview: false,
                    natural_width: 256,
                    natural_height: 256,
                  },
                ],
              },
              {
                width: 'weighted',
                weight: 1,
                align: 'left',
                valign: 'center',
                padding: 'tight',
                blocks: [
                  {
                    type: 'rich',
                    size: 'sm',
                    blocks: [
                      {
                        type: 'paragraph',
                        spans: [
                          { type: 'text', text: '负责人回复' },
                          { type: 'tag', text: '在座', tone: 'green', solid: true },
                        ],
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
      {
        type: 'container',
        tone: 'green',
        border: false,
        solid: true,
        padding: 'tight',
        radius: 8,
        width: 'auto',
        height: 28,
        url: 'javascript:alert(1)',
        blocks: [{ type: 'markdown', content: '**#42**', size: 'xs' }],
      },
      {
        type: 'panel',
        title: '你问 15:24 · 简要回顾',
        borderless: true,
        icon_position: 'inline',
        title_size: 'xs',
        title_tone: 'grey',
        blocks: [{ type: 'markdown', content: '原始提问内容', size: 'sm' }],
      },
      { type: 'divider', spacing: 'tight' },
      {
        type: 'table',
        table: {
          columns: ['', '档位', '说明'],
          rows: [['推荐', 'A 档', '默认方案']],
        },
      },
      {
        type: 'actions',
        items: [
          { kind: 'select', label: '选择选项', placeholder: '确认并屏蔽', width: 'fill', size: 'sm' },
          { kind: 'input', label: '', placeholder: '填写补充说明', multiline: true, width: 'fill' },
          { kind: 'button', label: '提交回答', style: 'primary', width: 'fill', size: 'md' },
          { kind: 'button', label: '去看板', style: 'primary_text', size: 'xs', url: 'https://example.com/board', disabled: true },
          { kind: 'button', label: '停止', style: 'danger_text', size: 'xs' },
        ],
      },
      deepNested,
    ],
  });

  assert.ok(card, 'v96 卡片应完整归一化');
  assert.equal(card.density, 'compact');
  assert.equal(card.headerUrl, 'https://example.com/header');

  // 头部无框可点容器 + 列对齐沿用 v95 + 显式 28×28 头像字段
  const hdrBox = card.blocks[0];
  assert.equal(hdrBox.type, 'container');
  if (hdrBox.type === 'container') {
    assert.equal(hdrBox.border, false);
    assert.equal(hdrBox.padding, 'none');
    assert.equal(hdrBox.url, 'https://example.com/profile');
    const cols = hdrBox.blocks[0];
    assert.equal(cols.type, 'columns');
    if (cols.type === 'columns') {
      assert.equal(cols.gap, 'tight');
      assert.equal(cols.wrap, 'never');
      assert.equal(cols.tone, 'blue');
      assert.equal(cols.columns[0].width, 28);
      assert.equal(cols.columns[0].align, 'left');
      assert.equal(cols.columns[0].valign, 'center');
      assert.equal(cols.columns[0].padding, 'none');
      assert.equal(cols.columns[1].padding, 'tight');
      const img = cols.columns[0].blocks[0];
      assert.equal(img.type, 'image');
      if (img.type === 'image') {
        assert.equal(img.width, 28);
        assert.equal(img.height, 28);
        assert.equal(img.fit, 'cover');
        assert.equal(img.radius, 'full');
        assert.equal(img.compact, true);
        assert.equal(img.preview, false);
        assert.equal(img.naturalWidth, 256);
        assert.equal(img.naturalHeight, 256);
      }
      const rich = cols.columns[1].blocks[0];
      assert.equal(rich.type, 'rich');
      if (rich.type === 'rich') {
        assert.equal(rich.size, 'sm');
        const p = rich.blocks[0];
        assert.equal(p.type, 'paragraph');
        if (p.type === 'paragraph') {
          const tagSpan = p.spans[1];
          assert.equal(tagSpan.type, 'tag');
          if (tagSpan.type === 'tag') assert.equal(tagSpan.solid, true);
        }
      }
    }
  }

  // 实心胶囊容器 + 不安全 javascript: 链接剥离
  const badgeBox = card.blocks[1];
  assert.equal(badgeBox.type, 'container');
  if (badgeBox.type === 'container') {
    assert.equal(badgeBox.solid, true);
    assert.equal(badgeBox.border, false);
    assert.equal(badgeBox.padding, 'tight');
    assert.equal(badgeBox.radius, 8);
    assert.equal(badgeBox.width, 'auto');
    assert.equal(badgeBox.height, 28);
    assert.equal(badgeBox.url, undefined, 'container 的 javascript: 链接必须被剥离');
    assert.equal(badgeBox.blocks[0].type, 'markdown');
    if (badgeBox.blocks[0].type === 'markdown') assert.equal(badgeBox.blocks[0].size, 'xs');
  }

  // 无框行内箭头 panel + tight divider
  const panel = card.blocks[2];
  assert.equal(panel.type, 'panel');
  if (panel.type === 'panel') {
    assert.equal(panel.borderless, true);
    assert.equal(panel.iconPosition, 'inline');
    assert.equal(panel.titleSize, 'xs');
    assert.equal(panel.titleTone, 'grey');
  }
  const div = card.blocks[3];
  assert.equal(div.type, 'divider');
  if (div.type === 'divider') assert.equal(div.spacing, 'tight');

  // 空表头单元格不误删，防止列错位
  const tbl = card.blocks[4];
  assert.equal(tbl.type, 'table');
  if (tbl.type === 'table') {
    assert.deepEqual(tbl.table.columns, ['', '档位', '说明'], '空表头单元格须按原位保留');
    assert.deepEqual(tbl.table.rows[0], ['推荐', 'A 档', '默认方案']);
  }

  // actions 新样式/尺寸/宽/表单控件 + 带 url 保留 disabled:true
  const acts = card.blocks[5];
  assert.equal(acts.type, 'actions');
  if (acts.type === 'actions') {
    assert.equal(acts.items.length, 5);
    assert.equal(acts.items[0].kind, 'select');
    assert.equal(acts.items[0].placeholder, '确认并屏蔽');
    assert.equal(acts.items[0].width, 'fill');
    assert.equal(acts.items[0].size, 'sm');
    assert.equal(acts.items[1].kind, 'input');
    assert.equal(acts.items[1].label, '填写补充说明', '空 label 的输入框应回退使用 placeholder');
    assert.equal(acts.items[1].multiline, true);
    assert.equal(acts.items[2].style, 'primary');
    assert.equal(acts.items[2].width, 'fill');
    assert.equal(acts.items[3].style, 'primary_text');
    assert.equal(acts.items[3].size, 'xs');
    assert.equal(acts.items[3].url, 'https://example.com/board');
    assert.equal(acts.items[3].disabled, true);
    assert.equal(acts.items[4].style, 'danger_text');
  }

  // 深度 5-6 层嵌套不被截断 + 8px 细列宽模板
  const nested = card.blocks[6];
  assert.equal(nested.type, 'container');
  assert.equal(
    IM.buildCardColumnsTemplate([
      { width: 12, blocks: [] },
      { width: 'auto', blocks: [] },
      { weight: 2, blocks: [] },
    ]),
    'minmax(0, 12px) minmax(0, max-content) minmax(0, 2fr)',
  );

  // 2) computeChatImageBox：显式小图跳过 80×64 下限与 240×180 默认占位
  assert.deepEqual(
    IM.computeChatImageBox({ explicitWidth: 28, explicitHeight: 28, fit: 'cover' }),
    { width: 28, height: 28, wide: false, contain: false, known: true },
    '28×28 显式头像必须精确按 28×28 渲染，不得被拉成 80×64 或 240×180',
  );
  assert.deepEqual(
    IM.computeChatImageBox({ explicitWidth: 120, w: 400, h: 200 }),
    { width: 120, height: 60, wide: false, contain: false, known: true },
    '仅传显式宽时按自然宽高比计算高，不受 64px 下限抬高',
  );
  assert.deepEqual(
    IM.computeChatImageBox({ w: 32, h: 32, compact: true }),
    { width: 32, height: 32, wide: false, contain: false, known: true },
    'compact 小图无显式宽高时保留自然小尺寸',
  );
  assert.deepEqual(
    IM.computeChatImageBox({ explicitWidth: 480, explicitHeight: 160, fit: 'contain' }),
    { width: 480, height: 160, wide: true, contain: true, known: true },
    '卡片内显式宽图允许超过 350px 聊天大图上限（上限 600px）',
  );

  // 3) 旧版 v95 / 无新字段向后兼容
  const legacyCard = IM.normalizeImCard({
    header: { title: '旧版卡片' },
    blocks: [{ type: 'markdown', content: '兼容正文' }],
  });
  assert.ok(legacyCard);
  assert.equal(legacyCard.density, undefined);
  assert.equal(legacyCard.headerUrl, undefined);

  // 4) 前端卡片视觉修复与样式守卫
  const cardSrc = readCv('ImCardView.tsx');
  assert.ok(
    cardSrc.includes('const headerLinkUrl: string | null = card.headerUrl ?? null;'),
    '卡头外链只能来自显式 card.headerUrl，不得把整卡兜底 hdr?.openUrl 画成卡头外链图标',
  );
  assert.ok(
    cardSrc.includes('const footerLinkUrl: string | null = card.headerUrl || hdr?.openUrl || openUrl || null;'),
    '底栏外链须保留 card.headerUrl / hdr?.openUrl / openUrl 回退链',
  );
  assert.ok(cardSrc.includes('data-testid="im-card-act-select"'), 'select 控件须独立渲染为下拉外观');
  assert.ok(cardSrc.includes('data-testid="im-card-act-input"'), 'input 控件须独立渲染为输入框外观');
  assert.ok(cardSrc.includes('data-testid="im-card-box-link"'), '带 url 的 container 须渲染为可点击链接');

  const chatSrc = readCv('ImChatApp.tsx');
  assert.ok(chatSrc.includes('data-testid="im-card-img-box"'), '显式尺寸卡片图须走独立紧凑图容器');
  assert.ok(chatSrc.includes('naturalWidth: blk.naturalWidth'), 'ImChatApp 须透传 naturalWidth 给卡片图');

  const cssSrc = readCv('imChat.css');
  assert.ok(cssSrc.includes('.im-card-md .mdans code::before'), '须清掉卡片回退 Markdown 行内代码字面反引号');
  assert.ok(cssSrc.includes('.im-card-tag.is-solid'), '须补齐实心标签 .im-card-tag.is-solid 样式');
  assert.ok(cssSrc.includes('.im-card-box.is-solid'), '须提供实心胶囊容器 .im-card-box.is-solid 样式');
  assert.ok(cssSrc.includes('.im-card.is-compact .im-card-body'), '须支持 compact 卡片紧凑内边距与行距');
  assert.ok(cssSrc.includes('.im-card-cols:not(.is-nowrap)'), '小屏仅折叠非 nowrap 分栏，保住头像/徽章/元信息行不塌陷');
  assert.ok(cssSrc.includes('@container imcard (max-width: 340px)'), '窄栏须按卡片容器宽度保护按钮不竖向折字');
  assert.ok(
    cssSrc.includes('.cv a.im-card-box.is-link.is-solid') && cardSrc.includes('is-act-grid'),
    '可点击实心容器须保持白字对比度，且仅纯多按钮分栏在窄屏折为两列网格',
  );
  assert.ok(
    cssSrc.indexOf('.cv .im-card-act-ctrl.is-fill') > cssSrc.indexOf('.cv .im-card-act-ctrl.is-input {'),
    'is-fill 规则须排在 .is-input 之后，防止单行满宽输入框被 flex-basis 220px 覆盖',
  );
});

/** 扫描 HTML 片段里的 <a> 起止标签，确认不存在任何嵌套 <a> */
function hasNestedAnchor(html) {
  let depth = 0;
  for (const m of html.matchAll(/<(\/?)a(?:\s[^>]*)?>/giu)) {
    if (m[1] === '/') {
      depth = Math.max(0, depth - 1);
    } else {
      depth += 1;
      if (depth > 1) return true;
    }
  }
  return false;
}

test('机器人卡片四处视觉残留回归：实心徽章免转链与零嵌套 <a>、紧凑富文本行距与末段清零、卡头外链边界与底栏文字按钮', async (t) => {
  const { registerHooks } = await import('node:module');
  const swc = await import('@swc/core');
  const React = (await import('react')).default;
  const { renderToStaticMarkup } = await import('react-dom/server');
  const { MemoryRouter } = await import('react-router-dom');
  const { readFileSync: readRaw, statSync } = await import('node:fs');
  const { fileURLToPath: toPath } = await import('node:url');

  const webRoot = new URL('../', import.meta.url);
  const tryExts = ['', '.tsx', '.ts', '/index.tsx', '/index.ts'];
  const findTsFile = (href) => {
    for (const ext of tryExts) {
      const candidate = new URL(href + ext);
      try {
        if (statSync(candidate).isFile()) return candidate.href;
      } catch {
        // ignore missing candidate
      }
    }
    return null;
  };

  const stubEmptyCss = new URL('./__stub-empty.css.mjs', import.meta.url).href;
  const stubMediaBlob = new URL('./__stub-im-media-blob.mjs', import.meta.url).href;
  const stubMdTable = new URL('./__stub-md-table.mjs', import.meta.url).href;
  const stubRichBody = new URL('./__stub-rich-body.mjs', import.meta.url).href;
  const stubTopicIndex = new URL('./__stub-topic-index.mjs', import.meta.url).href;

  globalThis.__testTopicIdx = {
    sig: '101:topic-101,202:topic-202,303:topic-303',
    byNumber: new Map([
      [101, 'topic-101'],
      [202, 'topic-202'],
      [303, 'topic-303'],
    ]),
  };
  t.after(() => {
    delete globalThis.__testTopicIdx;
  });

  registerHooks({
    resolve(specifier, context, next) {
      if (specifier.endsWith('.css')) {
        return { url: stubEmptyCss, shortCircuit: true };
      }
      if (specifier === './imMediaBlob' && context.parentURL?.includes('ImCardView.tsx')) {
        return { url: stubMediaBlob, shortCircuit: true };
      }
      if (specifier === './MdTable' && context.parentURL?.includes('Md.tsx')) {
        return { url: stubMdTable, shortCircuit: true };
      }
      if (specifier === './RichBody' && context.parentURL?.includes('Md.tsx')) {
        return { url: stubRichBody, shortCircuit: true };
      }
      if (specifier === '@client/src/lib/topicIndex' && context.parentURL?.includes('Md.tsx')) {
        return { url: stubTopicIndex, shortCircuit: true };
      }
      if (specifier.startsWith('@/')) {
        const hit = findTsFile(new URL(`client/src/${specifier.slice(2)}`, webRoot).href);
        if (hit) return next(hit, context);
      }
      if (specifier.startsWith('@client/')) {
        const hit = findTsFile(new URL(`client/${specifier.slice('@client/'.length)}`, webRoot).href);
        if (hit) return next(hit, context);
      }
      if (specifier.startsWith('@shared/')) {
        const hit = findTsFile(new URL(`shared/${specifier.slice('@shared/'.length)}`, webRoot).href);
        if (hit) return next(hit, context);
      }
      if (
        /^\.\.?\//u.test(specifier)
        && context.parentURL
        && /\.(?:tsx|ts)$/u.test(context.parentURL)
        && !/\.[cm]?[jt]sx?$/u.test(specifier)
      ) {
        const hit = findTsFile(new URL(specifier, context.parentURL).href);
        if (hit) return next(hit, context);
      }
      return next(specifier, context);
    },
    load(url, context, next) {
      if (url === stubEmptyCss) {
        return { format: 'module', shortCircuit: true, source: 'export default {};' };
      }
      if (url === stubMediaBlob) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const IM_BLOB_PRIO = { VISIBLE_CHAT: 1 }; export const useImImageBlob = () => ({ status: "idle", url: null });',
        };
      }
      if (url === stubMdTable) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'import React from "react"; export const MdTable = (props) => React.createElement("table", props);',
        };
      }
      if (url === stubRichBody) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'import React from "react"; export const MdStreamingCtx = React.createContext(false); export const CodeBlock = (props) => React.createElement("pre", props); export const RichBody = ({ blocks, render }) => React.createElement(React.Fragment, null, blocks.map((b, i) => React.createElement(React.Fragment, { key: i }, render(b.body || ""))));',
        };
      }
      if (url === stubTopicIndex) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const useTopicIndexStore = (sel) => sel(globalThis.__testTopicIdx);',
        };
      }
      if (url.endsWith('.tsx')) {
        const filename = toPath(url);
        const source = readRaw(filename, 'utf8');
        const { code } = swc.transformSync(source, {
          filename,
          jsc: {
            parser: { syntax: 'typescript', tsx: true },
            target: 'es2022',
            transform: { react: { runtime: 'automatic' } },
          },
          module: { type: 'es6' },
        });
        return { format: 'module', shortCircuit: true, source: code };
      }
      return next(url, context);
    },
  });

  const { ImCardView } = await import('../client/src/cv/ImCardView.tsx');

  const renderCard = (card) =>
    renderToStaticMarkup(
      React.createElement(
        MemoryRouter,
        null,
        React.createElement(ImCardView, { card }),
      ),
    );

  // 1A) 蓝底可点实心徽章 + 普通正文：徽章内 T101 不生成 <a>，正文 T101 正常转话题链接，且无 <a> 嵌套
  const blueBadgeHtml = renderCard({
    density: 'compact',
    blocks: [
      {
        type: 'container',
        tone: 'blue',
        solid: true,
        url: 'https://example.com/topic/101',
        blocks: [{ type: 'markdown', content: 'T101' }],
      },
      {
        type: 'markdown',
        content: '普通正文引用 T101 与 [外部文档](https://example.com/doc)',
      },
    ],
  });
  assert.equal(hasNestedAnchor(blueBadgeHtml), false, '蓝底可点实心徽章不得产生 <a> 套 <a>');
  assert.ok(
    blueBadgeHtml.includes('href="https://example.com/topic/101"') && blueBadgeHtml.includes('data-testid="im-card-box-link"'),
    '蓝底可点实心徽章外层仍应为可点 <a>',
  );
  assert.equal(
    blueBadgeHtml.match(/href="\/topics\/topic-101"/gu)?.length ?? 0,
    1,
    'T101 仅应在普通正文中转链一次，实心徽章内不得转成话题链接',
  );

  // 1B) 灰底静态实心徽章（无 url）：T303 不得自动转成蓝字下划线链接
  const greyBadgeHtml = renderCard({
    density: 'compact',
    blocks: [
      {
        type: 'container',
        tone: 'grey',
        solid: true,
        blocks: [{ type: 'markdown', content: 'T303' }],
      },
    ],
  });
  assert.equal(greyBadgeHtml.includes('<a '), false, '石板灰静态实心徽章内 T 号不得自动转成 <a>');
  assert.ok(greyBadgeHtml.includes('im-card-box tone-grey is-solid'), '灰底静态实心徽章须保留 is-solid 样式类');

  // 1C) 三层嵌套：外层带 url 容器 -> columns -> 内层带 url 红底实心徽章 -> 含 T202、显式链接与富文本链接
  const tripleNestedHtml = renderCard({
    density: 'compact',
    blocks: [
      {
        type: 'container',
        border: false,
        url: 'https://example.com/row/202',
        blocks: [
          {
            type: 'columns',
            wrap: 'never',
            columns: [
              {
                width: 'auto',
                blocks: [
                  {
                    type: 'container',
                    tone: 'red',
                    solid: true,
                    url: 'https://example.com/badge/202',
                    blocks: [{ type: 'markdown', content: 'T202' }],
                  },
                ],
              },
              {
                width: 'weighted',
                weight: 1,
                blocks: [
                  { type: 'markdown', content: '标题引用 T202 与 [内层链接](https://example.com/inner)' },
                  {
                    type: 'rich',
                    blocks: [
                      {
                        type: 'paragraph',
                        spans: [{ type: 'link', text: '富文本链接', href: 'https://example.com/rich' }],
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  });
  assert.equal(hasNestedAnchor(tripleNestedHtml), false, '外层带 url 容器内层带 url 徽章与正文不得出现任何嵌套 <a>');
  assert.equal(
    tripleNestedHtml.match(/<a\b/gu)?.length ?? 0,
    1,
    '整行可点容器内仅最外层渲染 1 个 <a>，内层容器和内部链接须自动降级为 <div>/<span>',
  );
  assert.ok(
    tripleNestedHtml.includes('<div class="im-card-box tone-red is-solid">'),
    '外层已在 <a> 内时，内层带 url 的实心徽章须改画 <div> 并去掉 is-link',
  );

  // 2) 审批通知卡卡头多余外链图标：仅认 card.headerUrl，不再把 hdr.openUrl 画成卡头外链；底栏保留回退
  const approvalCardHtml = renderCard({
    header: {
      title: '每日待办提醒：流程审批待处理',
      tone: 'blue',
      openUrl: 'https://example.com/card-fallback',
    },
    blocks: [{ type: 'markdown', content: '提交人：测试用户' }],
    truncated: true,
  });
  assert.equal(approvalCardHtml.includes('im-card-title-link'), false, '无 card.headerUrl 时卡头不得回退 hdr.openUrl 画外链');
  assert.equal(approvalCardHtml.includes('im-card-title-ext'), false, '无 card.headerUrl 时卡头不得出现多余外链图标');
  assert.ok(
    approvalCardHtml.includes('class="im-card-foot-link"') && approvalCardHtml.includes('href="https://example.com/card-fallback"'),
    '底栏仍须保留 hdr.openUrl 整卡跳转回退',
  );

  const explicitHeaderLinkHtml = renderCard({
    header: { title: '带显式卡头外链的通知卡', tone: 'blue' },
    headerUrl: 'https://example.com/header-explicit',
    blocks: [{ type: 'markdown', content: '正文' }],
  });
  assert.ok(
    explicitHeaderLinkHtml.includes('class="im-card-title-link"') && explicitHeaderLinkHtml.includes('href="https://example.com/header-explicit"'),
    '显式传入 card.headerUrl 时卡头须正常渲染外链',
  );

  // 3) 样式守卫：实心容器/标签链接白字、富文本去除双重间距、紧凑卡末段权重修正与底栏禁用文字按钮
  const cssSrc = readCv('imChat.css');
  assert.ok(
    cssSrc.includes('.cv .im-card-box.is-solid .im-card-md .mdans :is(p, li, td, strong, a)')
      && cssSrc.includes('--tw-prose-links: inherit;')
      && cssSrc.includes('--tw-prose-invert-links: inherit;')
      && cssSrc.includes('.cv .im-card-tag.is-solid a'),
    '实心容器与实心标签须覆写后代 a 与 prose 链接变量为 color: inherit 且无下划线',
  );
  assert.equal(
    cssSrc.includes('.im-card-rich .im-rich-p + .im-rich-p'),
    false,
    '不得保留与 .im-rich-blocks gap 双重叠加的 .im-rich-p + .im-rich-p margin-top',
  );
  assert.ok(
    cssSrc.includes('.cv .im-card.is-compact .im-card-rich .im-rich-blocks {\n    gap: 0;\n  }'),
    '紧凑卡富文本多行列表须收紧 .im-rich-blocks gap 使行距回落至 22-24px',
  );
  assert.ok(
    cssSrc.indexOf('.cv .im-card.is-compact .im-card-md .mdans p:last-child')
      > cssSrc.indexOf('.cv .im-card.is-compact .im-card-md .mdans p {'),
    '紧凑卡末尾 p:last-child 清零规则须具备同级权重并排在紧凑段落规则之后',
  );
  assert.ok(
    cssSrc.indexOf('.cv .im-card.is-compact .im-card-md .mdans li:last-child')
      > cssSrc.indexOf('.cv .im-card.is-compact .im-card-md .mdans li {'),
    '紧凑卡末尾 li:last-child 清零规则须具备同级权重并排在紧凑列表项规则之后',
  );

  const smTextBtnBlock = cssSrc.slice(
    cssSrc.indexOf('.cv .im-card-act-btn.is-text.is-size-sm'),
    cssSrc.indexOf('.cv .im-card-act-btn.is-text.is-link:hover'),
  );
  assert.ok(smTextBtnBlock.includes('min-height: 24px;'), '底栏 sm 文字按钮最小高度须收紧至 24px');

  const disabledTextBtnBlock = cssSrc.slice(
    cssSrc.indexOf('.cv .im-card-act-btn.is-text.is-disabled'),
    cssSrc.indexOf('.cv .im-card-code-fb'),
  );
  assert.equal(disabledTextBtnBlock.includes('opacity: 0.56'), false, '底栏禁用文字按钮不得残留 opacity: 0.56 发虚');
  assert.ok(
    disabledTextBtnBlock.includes('opacity: 1;') && disabledTextBtnBlock.includes('color: var(--im-text-main);'),
    '底栏禁用文字按钮须显式设为 opacity: 1 与清晰正文色',
  );
});
