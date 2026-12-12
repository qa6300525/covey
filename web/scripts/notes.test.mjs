// 旁栏精读笔记与飞书文档打通（契约 v82）单测：契约常量、服务端 noteOpShape 校验、noteMetaOf 与 noteOpResultOf 整形。
// 跑：npm run test:notes
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as API from '../shared/api.interface.ts';
import * as SN from '../server/modules/workbench/workbench.notes.ts';

const TOPIC = 'a'.repeat(32);
const PROJECT = 'proj0001';

test('数据契约 v82：版本号、note_op 与笔记枚举常量', () => {
  assert.ok(API.CONTRACT_VERSION >= 82);
  assert.ok(API.OUTBOX_KINDS.includes('note_op'));
  assert.deepEqual([...API.NOTE_OP_ACTIONS].slice(0, 5), ['fetch', 'save', 'doc_create', 'doc_bind', 'doc_sync']);
  assert.deepEqual([...API.NOTE_SCOPES], ['topic', 'project']);
  assert.deepEqual([...API.NOTE_SYNC_MODES], ['append', 'overwrite_check', 'overwrite_force']);
  assert.equal(API.NOTE_MAX_BYTES, 200_000);
  assert.equal(API.NOTE_TITLE_MAX, 100);
});

test('服务端 noteOpShape：作用域绑定、五动作白名单、200 KB 上限与链接校验', () => {
  // 作用域绑定规则：topic 必带 topic_key 且禁带 project_key；project 反之
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'topic' }, '', ''));
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'topic' }, TOPIC, PROJECT));
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'topic' }, 'bad-topic', ''));
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'project' }, '', ''));
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'project' }, TOPIC, PROJECT));
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'project' }, '', 'BAD_ID'));
  assert.ok('error' in SN.noteOpShape({ action: 'unknown', scope: 'topic' }, TOPIC, ''));

  // fetch：严格白名单
  assert.deepEqual(SN.noteOpShape({ action: 'fetch', scope: 'topic' }, TOPIC, ''), {
    action: 'fetch',
    scope: 'topic',
  });
  assert.ok('error' in SN.noteOpShape({ action: 'fetch', scope: 'topic', extra: 1 }, TOPIC, ''));

  // save：正文、base_rev、force、unsent_count 与 200 KB 上限
  assert.deepEqual(
    SN.noteOpShape(
      { action: 'save', scope: 'topic', markdown: '- 笔记一', base_rev: '', force: false, unsent_count: 1, last_sent_at: 1700000000 },
      TOPIC,
      '',
    ),
    {
      action: 'save',
      scope: 'topic',
      markdown: '- 笔记一',
      base_rev: '',
      force: false,
      unsent_count: 1,
      last_sent_at: 1700000000,
    },
  );
  assert.ok('error' in SN.noteOpShape({ action: 'save', scope: 'topic', markdown: 'x'.repeat(200_001) }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'save', scope: 'topic', markdown: 'ok', base_rev: 'not-hex!' }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'save', scope: 'topic', markdown: 'ok', unsent_count: -1 }, TOPIC, ''));

  // doc_create：标题上限、parent_token 与 fallback_bot
  assert.deepEqual(
    SN.noteOpShape(
      { action: 'doc_create', scope: 'project', title: ' 专项  总记 ', parent_token: 'fldcn12345', fallback_bot: true },
      '',
      PROJECT,
    ),
    {
      action: 'doc_create',
      scope: 'project',
      title: '专项 总记',
      parent_token: 'fldcn12345',
      fallback_bot: true,
    },
  );
  assert.ok('error' in SN.noteOpShape({ action: 'doc_create', scope: 'project', title: '字'.repeat(101) }, '', PROJECT));

  // doc_bind：仅接受合法 HTTPS /docx/ 或 /wiki/ 链接
  assert.deepEqual(
    SN.noteOpShape(
      { action: 'doc_bind', scope: 'topic', doc_url: 'https://example.feishu.cn/wiki/wikcnAbcDef12345' },
      TOPIC,
      '',
    ),
    {
      action: 'doc_bind',
      scope: 'topic',
      doc_url: 'https://example.feishu.cn/wiki/wikcnAbcDef12345',
    },
  );
  assert.ok('error' in SN.noteOpShape({ action: 'doc_bind', scope: 'topic', doc_url: 'http://example.feishu.cn/docx/doxcn12345678' }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'doc_bind', scope: 'topic', doc_url: 'https://example.feishu.cn/sheets/shtcn12345678' }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'doc_bind', scope: 'topic', doc_url: 'https://example.feishu.cn/docx/doxcn12345678#x\u0085y' }, TOPIC, ''));

  // doc_sync：默认 append、校验 sync_mode、append_markdown 上限与 confirm_token
  assert.deepEqual(SN.noteOpShape({ action: 'doc_sync', scope: 'topic' }, TOPIC, ''), {
    action: 'doc_sync',
    scope: 'topic',
    sync_mode: 'append',
  });
  assert.deepEqual(
    SN.noteOpShape({ action: 'doc_sync', scope: 'topic', sync_mode: 'overwrite_check' }, TOPIC, ''),
    { action: 'doc_sync', scope: 'topic', sync_mode: 'overwrite_check' },
  );
  assert.deepEqual(
    SN.noteOpShape({ action: 'doc_sync', scope: 'topic', sync_mode: 'overwrite_force', confirm_token: 'tok_AbcDef123456' }, TOPIC, ''),
    { action: 'doc_sync', scope: 'topic', sync_mode: 'overwrite_force', confirm_token: 'tok_AbcDef123456' },
  );
  assert.ok('error' in SN.noteOpShape({ action: 'doc_sync', scope: 'topic', sync_mode: 'overwrite_force', confirm_token: 'bad!' }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'doc_sync', scope: 'topic', sync_mode: 'bad' }, TOPIC, ''));
  assert.ok(
    'error' in SN.noteOpShape({ action: 'doc_sync', scope: 'topic', append_markdown: 'a'.repeat(200_001) }, TOPIC, ''),
  );
});

test('服务端 noteMetaOf 与 noteOpResultOf：合法透传、异常结构安全过滤', () => {
  const meta = SN.noteMetaOf({
    rev: 'abcdef0123456789',
    updated_at: 1700000100,
    item_count: 3,
    unsent_count: 2,
    feishu: {
      doc_token: 'doxcn12345678',
      doc_url: 'https://example.feishu.cn/docx/doxcn12345678',
      doc_type: 'wiki',
      doc_title: '精读笔记',
      last_revision_id: 12,
      synced_at: 1700000090,
      pending_append: 1,
    },
  });
  assert.deepEqual(meta, {
    rev: 'abcdef0123456789',
    updated_at: 1700000100,
    item_count: 3,
    unsent_count: 2,
    feishu: {
      doc_token: 'doxcn12345678',
      doc_url: 'https://example.feishu.cn/docx/doxcn12345678',
      doc_type: 'wiki',
      doc_title: '精读笔记',
      last_revision_id: 12,
      synced_at: 1700000090,
      pending_append: 1,
    },
  });
  assert.equal(SN.noteMetaOf({ rev: 'BAD!', updated_at: 1, item_count: 0, unsent_count: 0 }), undefined);

  const res = SN.noteOpResultOf({
    action: 'doc_sync',
    scope: 'topic',
    markdown: '- 内容',
    meta,
    feishu_ready: true,
    conflict: {
      kind: 'feishu_has_comments_or_rich',
      remote_rev: 18,
      comment_count: 2,
      rich_blocks: ['whiteboard', 'callout'],
      message: '飞书文档存在未解决评论',
      confirm_token: 'tok_OneTimeConfirm01',
    },
    doc: {
      url: 'https://example.feishu.cn/docx/doxcn12345678',
      token: 'doxcn12345678',
      title: '精读笔记',
      revision_id: 18,
      mode: 'user',
    },
  });
  assert.equal(res?.action, 'doc_sync');
  assert.equal(res?.conflict?.kind, 'feishu_has_comments_or_rich');
  assert.equal(res?.conflict?.confirm_token, 'tok_OneTimeConfirm01');
  assert.deepEqual(res?.conflict?.rich_blocks, ['whiteboard', 'callout']);
  assert.equal(res?.doc?.mode, 'user');
  assert.equal(SN.noteOpResultOf({ action: 'bad', scope: 'topic' }), undefined);

  const divMeta = SN.noteMetaOf({
    rev: 'abcdef0123456789',
    updated_at: 1700000100,
    item_count: 1,
    unsent_count: 1,
    encoding_error: true,
    feishu: {
      doc_token: 'doxcn12345678',
      doc_url: 'https://example.feishu.cn/docx/doxcn12345678',
      doc_type: 'docx',
      diverged: true,
      pending_append: 3,
    },
  });
  assert.equal(divMeta?.encoding_error, true);
  assert.equal(divMeta?.feishu?.diverged, true);
  assert.equal(divMeta?.feishu?.pending_append, undefined);
});

test('飞书真源四动作：解绑、精读、评论与划词追加的发件校验', () => {
  assert.deepEqual(
    [...API.NOTE_OP_ACTIONS],
    ['fetch', 'save', 'doc_create', 'doc_bind', 'doc_sync', 'doc_unbind', 'doc_fetch_view', 'doc_comments', 'doc_append_excerpt'],
  );

  // doc_unbind：只解绑不删远端，doc_token 可带上防止解掉刚换上的那份
  assert.deepEqual(SN.noteOpShape({ action: 'doc_unbind', scope: 'topic' }, TOPIC, ''), { action: 'doc_unbind', scope: 'topic' });
  assert.deepEqual(
    SN.noteOpShape({ action: 'doc_unbind', scope: 'project', doc_token: ' doxcnBound0001 ' }, '', PROJECT),
    { action: 'doc_unbind', scope: 'project', doc_token: 'doxcnBound0001' },
  );
  assert.ok('error' in SN.noteOpShape({ action: 'doc_unbind', scope: 'topic', doc_token: 'bad token!' }, TOPIC, ''));
  assert.ok('error' in SN.noteOpShape({ action: 'doc_unbind', scope: 'topic', delete_remote: true }, TOPIC, ''));

  // doc_fetch_view、doc_comments：只读，不带别的字段
  for (const action of ['doc_fetch_view', 'doc_comments']) {
    assert.deepEqual(SN.noteOpShape({ action, scope: 'project' }, '', PROJECT), { action, scope: 'project' });
    assert.ok('error' in SN.noteOpShape({ action, scope: 'topic', solved: true }, TOPIC, ''));
  }

  // doc_append_excerpt：摘录必填、200 KB 上限、出处话题与轮次
  assert.deepEqual(
    SN.noteOpShape(
      { action: 'doc_append_excerpt', scope: 'project', excerpt: '> 一句', source_topic_key: TOPIC, source_seq: 3 },
      '',
      PROJECT,
    ),
    { action: 'doc_append_excerpt', scope: 'project', excerpt: '> 一句', source_topic_key: TOPIC, source_seq: 3 },
  );
  assert.deepEqual(
    SN.noteOpShape({ action: 'doc_append_excerpt', scope: 'topic', excerpt: '一句' }, TOPIC, ''),
    { action: 'doc_append_excerpt', scope: 'topic', excerpt: '一句' },
  );
  const bad = [
    {},
    { excerpt: '   ' },
    { excerpt: 'x'.repeat(200_001) },
    { excerpt: 'x', source_seq: 0 },
    { excerpt: 'x', source_seq: 1.5 },
    { excerpt: 'x', source_topic_key: 'not-a-topic' },
    { excerpt: 'x', title: '多余字段' },
  ];
  for (const extra of bad) {
    assert.ok('error' in SN.noteOpShape({ action: 'doc_append_excerpt', scope: 'topic', ...extra }, TOPIC, ''), JSON.stringify(extra).slice(0, 60));
  }
});

test('飞书真源回执：精读正文与评论列表按形状透传，坏条目丢掉', () => {
  const view = SN.noteOpResultOf({
    action: 'doc_fetch_view',
    scope: 'topic',
    feishu_ready: true,
    doc: { url: 'https://example.feishu.cn/docx/doxcn12345678', token: 'doxcn12345678', title: '精读笔记', mode: 'user' },
    view: { markdown: '# 标题\n\n正文', title: '标题', revision_id: 19, fetched_at: 1700000000, truncated: true },
  });
  assert.deepEqual(view?.view, { markdown: '# 标题\n\n正文', title: '标题', revision_id: 19, fetched_at: 1700000000, truncated: true });
  assert.equal(SN.noteOpResultOf({ action: 'doc_fetch_view', scope: 'topic', view: { title: '没有正文' } })?.view, undefined);

  const listed = SN.noteOpResultOf({
    action: 'doc_comments',
    scope: 'project',
    comments: {
      unresolved: [
        {
          comment_id: 'c1',
          quote: '原句',
          text: '改一下',
          replies: [{ reply_id: 'r1', text: '好', created_at: 2 }, { text: '没编号的回复' }],
          created_at: 1,
          updated_at: 3,
          whole: false,
          more_replies: true,
        },
        { quote: '没编号的评论' },
      ],
      resolved: [{ comment_id: 'c2', quote: '', text: '已处理', replies: [], created_at: 4, updated_at: 5, whole: true }],
      truncated: true,
    },
  });
  assert.deepEqual(listed?.comments, {
    unresolved: [
      {
        comment_id: 'c1',
        quote: '原句',
        text: '改一下',
        replies: [{ reply_id: 'r1', text: '好', created_at: 2 }],
        created_at: 1,
        updated_at: 3,
        whole: false,
        more_replies: true,
      },
    ],
    resolved: [{ comment_id: 'c2', quote: '', text: '已处理', replies: [], created_at: 4, updated_at: 5, whole: true }],
    truncated: true,
  });
});

test('飞书文档链接按浏览器打开它的样子校验：只认飞书和 Lark 域名的子域，doc_bind 与读回的 note_meta 同一套', () => {
  const good = [
    'https://example.feishu.cn/docx/doxcn12345678',
    'https://a.b.larksuite.com/wiki/wikcnAbcDef12345?from=x#h',
    'https://example.larkoffice.com:443/docx/doxcn12345678/', // privacy: allow 飞书公开的文档域名，不是内部名
  ];
  for (const url of good) assert.equal(SN.feishuDocUrlOf(url), url, url);
  const bad = [
    'https://evil.example/docx/doxcn12345678',
    'https://example.feishu.cn@evil.example/docx/doxcn12345678',
    'https://user:@example.feishu.cn/docx/doxcn12345678',
    'https://example.feishu.cn.evil.example/wiki/wikcnAbcDef12345',
    'https://xfeishu.cn/docx/doxcn12345678',
    'https://127.0.0.1/docx/doxcn12345678',
    'https://0x7f.1/docx/doxcn12345678',
    'https://[::1]/docx/doxcn12345678',
    'https://example.feishu.cn:8443/docx/doxcn12345678',
    'https://example.feishu.cn/docx/doxcn12345678/../../app/other/index.html',
    'https://example.feishu.cn/docx/doxcn12345678/%2e%2e/%2E%2E/app/x',
    'https://example.feishu.cn\\evil.example/docx/doxcn12345678',
    'https://example.ｆeishu.cn/docx/doxcn12345678',
    'javascript:alert(1)//docx/doxcn12345678',
  ];
  for (const url of bad) {
    assert.equal(SN.feishuDocUrlOf(url), undefined, url);
    assert.ok('error' in SN.noteOpShape({ action: 'doc_bind', scope: 'topic', doc_url: url }, TOPIC, ''), url);
    const meta = SN.noteMetaOf({
      rev: 'abcdef0123456789', updated_at: 1, item_count: 0, unsent_count: 0,
      feishu: { doc_token: 'doxcn12345678', doc_url: url, doc_type: 'docx' },
    });
    assert.equal(meta?.feishu, undefined, `note.md 里被改过的链接不进页面：${url}`);
  }
});
