// 干活话题备用池前端与服务端白名单单测：覆盖 recover backup 与 settings topic_key 放行、多供应商区分与路由前缀保留、
// 无档位模型 default 思考预算归一、withTurnsConfig 不回填已清除的 worker_failover、失效旧规则不挡新改动、
// 话题顶栏提示条文案/布局/切回刷新、设置页搜索及文案平常话与样式层守卫。
// 跑：npm run test:worker-failover
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as WF from '../client/src/cv/workerFailover.ts';
import * as R from '../client/src/cv/recover.ts';
import * as SS from '../client/src/cv/settingsSearch.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as FP from '../client/src/data/feedPage.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import { RECOVER_ACTIONS } from '../shared/api.interface.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');
const NOW = Date.parse('2026-12-12T10:00:00+08:00') / 1000;

const CATALOG = [
  {
    harness: 'claude',
    label: 'Claude Code',
    providers: [
      {
        id: 'default',
        label: '自带',
        models: [
          {
            id: 'claude-opus-5-5',
            label: 'Opus 5.5',
            default_effort: 'high',
            efforts: [
              { value: 'medium', label: 'medium' },
              { value: 'high', label: 'high' },
              { value: 'xhigh', label: 'xhigh' },
            ],
          },
          {
            id: 'claude-plain-1',
            label: 'Plain 1',
            default_effort: 'default',
            efforts: [{ value: 'default', label: '模型自动管理' }],
          },
        ],
      },
      {
        id: 'flux',
        label: 'Flux',
        models: [
          {
            id: 'flux/claude-opus-5-5',
            label: 'Opus 5.5',
            default_effort: 'high',
            efforts: [
              { value: 'high', label: 'high' },
              { value: 'xhigh', label: 'xhigh' },
            ],
          },
        ],
      },
    ],
  },
  {
    harness: 'agy',
    label: 'Antigravity',
    providers: [
      {
        id: 'default',
        label: '自带',
        models: [
          {
            id: 'gemini-4-neon',
            label: 'Gemini 4 Neon',
            default_effort: 'high',
            efforts: [
              { value: 'high', label: 'high' },
              { value: 'max', label: 'max' },
            ],
          },
        ],
      },
      {
        id: 'flux',
        label: 'Flux',
        models: [
          {
            id: 'flux/gemini-4-neon',
            label: 'Gemini 4 Neon',
            default_effort: 'high',
            efforts: [{ value: 'high', label: 'high' }],
          },
        ],
      },
    ],
  },
];

test('服务端白名单与数据透传：放行 recover backup 和带 topic_key 的切回 settings，且 withTurnsConfig 不回填已清除的 worker_failover', () => {
  assert.ok(RECOVER_ACTIONS.includes('backup'));
  assert.deepEqual(C.recoverShape({ job_id: 108, action: 'backup' }, 'topic-a', ''), { job_id: '108' });
  assert.deepEqual(C.recoverShape({ job_id: '109', action: 'backup' }, 'topic-a', ''), { job_id: '109' });
  assert.match(C.recoverShape({ job_id: '109', action: 'backup' }, '', '').error, /topic_key/u);

  // checkSettings 放行备用池四类 row kind（不带 topic_key 照旧通过，不影响其他设置操作）
  for (const [kind, option] of [
    ['bridge_worker_backup', 'on'],
    ['bridge_worker_backup_refusal', 'off'],
    ['bridge_worker_backup_rules', JSON.stringify([{ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high' } }])],
    ['bridge_worker_backup_restore', 'topic-a'],
  ]) {
    assert.doesNotThrow(() => C.checkSettings({ what: 'row', kind, option }));
  }

  // 必改 #1：切回 settings 带 topic_key 经 checkOutbox / checkSettings 放行；不合法或与 option 不一致拦截
  const restorePayload = WF.workerRestorePayload('topic-a');
  assert.doesNotThrow(() => C.checkSettings(restorePayload, 'topic-a'));
  assert.doesNotThrow(() => C.checkOutbox('settings', restorePayload, { op_id: 'op1', kind: 'settings', topic_key: 'topic-a', payload: restorePayload }));
  assert.throws(() => C.checkSettings(restorePayload, 'topic-other'), /topic_key 要与 option 一致/u);
  assert.throws(() => C.checkSettings(restorePayload, 'bad key/1'), /topic_key 不合法/u);

  // shapes 透传 topic.worker_failover，畸形输入被滤掉
  const wf = S.workerFailoverOf({
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5（high）' },
    reason: 'policy_refusal',
    reason_words: '安全拒答',
    auto: true,
    at: NOW - 30,
    job_id: 42,
  });
  assert.deepEqual(wf, {
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5（high）' },
    reason: 'policy_refusal',
    reason_words: '安全拒答',
    auto: true,
    at: NOW - 30,
    job_id: 42,
  });
  assert.equal(S.workerFailoverOf({ from: { harness: '' }, to: { harness: 'agy' } }), undefined);
  assert.equal(S.workerFailoverOf(null), undefined);

  // 建议 #4：快照 SQL 已直出 worker_failover，withTurnsConfig 不再用旧 turns 缓存补回已清除的 worker_failover
  const snapSrc = readFileSync(join(WEB, 'server', 'modules', 'workbench', 'workbench.snapshot.ts'), 'utf8');
  assert.match(snapSrc, /t\.data->'worker_failover' as worker_failover/u);
  assert.match(snapSrc, /workerFailoverOf\(r\.worker_failover\)/u);
  const cleared = FP.withTurnsConfig({ key: 't1' }, { worker_failover: wf });
  assert.equal(cleared.worker_failover, undefined);
});

test('必改 #2：同一模型不同供应商在提示条、规则列表、冷却列表与失败区均保留区分，绝不剥掉 flux/ 前缀', () => {
  const sameModelFailover = {
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5（high）' },
    reason: 'rate_limited',
    reason_words: '限流',
    auto: true,
    at: NOW,
    job_id: 19,
  };

  // 无目录回退：保留后端 label 中的 flux/ 路由前缀，不再抹成同名
  const barNoCat = WF.formatTopicFailoverBar(sameModelFailover);
  assert.match(barNoCat.toLabel, /flux\/Opus 5\.5（high）/u);
  assert.notEqual(barNoCat.fromLabel, barNoCat.toLabel);

  // 有目录：沿用编辑器多供应商命名（自带 · Opus 5.5 vs Flux · Opus 5.5）
  const barWithCat = WF.formatTopicFailoverBar(sameModelFailover, CATALOG);
  assert.equal(barWithCat.fromLabel, 'Claude Code · 自带 · Opus 5.5（xhigh）');
  assert.equal(barWithCat.toLabel, 'Claude Code · Flux · Opus 5.5（high）');
  assert.equal(barWithCat.lead, '已切到备用模型');
  assert.equal(barWithCat.currentText, '现用 Claude Code · Flux · Opus 5.5（high）');
  assert.equal(barWithCat.originText, '原 Claude Code · 自带 · Opus 5.5（xhigh），因限流');
  assert.equal(barWithCat.originText.includes('） '), false, '全角括号后不留多余空格');

  // 规则列表：两条只差供应商的规则清晰可辨
  assert.equal(
    WF.formatRuleSide({ harness: 'claude', model: 'claude-opus-5-5', label: 'Claude Code · Opus 5.5' }, CATALOG, true),
    'Claude Code · 自带 · Opus 5.5',
  );
  assert.equal(
    WF.formatRuleSide({ harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5（high）' }, CATALOG, false),
    'Claude Code · Flux · Opus 5.5（high）',
  );
  assert.equal(
    WF.formatRuleSide({ harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5（high）' }, [], false),
    'Claude Code · flux/Opus 5.5（high）',
  );

  // 冷却列表：带目录时带供应商名，不带目录时保留 flux/
  const restWithCat = WF.activeRestingRoutes([
    { harness: 'claude', model: 'claude-opus-5-5', label: 'Claude Code · Opus 5.5', code: 'rate_limited', until: NOW + 900 },
    { harness: 'claude', model: 'flux/claude-opus-5-5', label: 'Claude Code · flux/Opus 5.5', code: 'rate_limited', until: NOW + 1200 },
  ], NOW, CATALOG);
  assert.deepEqual(restWithCat.map((x) => x.label), ['Claude Code · 自带 · Opus 5.5', 'Claude Code · Flux · Opus 5.5']);
  const restNoCat = WF.activeRestingRoutes([
    { harness: 'claude', model: 'flux/claude-opus-5-5', label: 'Claude Code · flux/Opus 5.5', code: 'rate_limited', until: NOW + 1200 },
  ], NOW);
  assert.equal(restNoCat[0].label, 'Claude Code · flux/Opus 5.5');

  // 失败恢复区目标模型说明：有目录带供应商名与预算，无目录保留 flux/
  const backup = { harness: 'claude', model: 'flux/claude-opus-5-5', effort: 'high', label: 'Claude Code · flux/Opus 5.5', action: 'backup' };
  assert.equal(WF.formatBackupTargetLabel(backup, CATALOG), 'Claude Code · Flux · Opus 5.5（high）');
  assert.equal(WF.formatBackupTargetLabel(backup, []), 'Claude Code · flux/Opus 5.5（high）');

  // 去掉与 Harness 重复的「自带」前缀（如 Claude Code · Claude 自带 → Claude Code · 自带）
  assert.equal(WF.shortProviderLabel('Claude 自带', 'Claude Code', 'claude'), '自带');
  assert.equal(WF.shortProviderLabel('Claude Code 自带', 'Claude Code', 'claude'), '自带');
  assert.equal(WF.shortProviderLabel('Antigravity 自带', 'Antigravity', 'agy'), '自带');
  assert.equal(WF.shortProviderLabel('Flux', 'Claude Code', 'claude'), 'Flux');
  const prefixedCatalog = [
    {
      harness: 'claude',
      label: 'Claude Code',
      providers: [
        {
          id: 'anthropic',
          label: 'Claude 自带',
          models: [{ id: 'claude-opus-5-5', label: 'Opus 5.5', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] }],
        },
        {
          id: 'flux',
          label: 'Flux',
          models: [{ id: 'flux/claude-opus-5-5', label: 'Opus 5.5', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] }],
        },
      ],
    },
    {
      harness: 'agy',
      label: 'Antigravity',
      providers: [
        {
          id: 'google',
          label: 'Antigravity 自带',
          models: [{ id: 'gemini-4-neon', label: 'Gemini 4 Neon', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] }],
        },
        {
          id: 'flux',
          label: 'Flux',
          models: [{ id: 'flux/gemini-4-neon', label: 'Gemini 4 Neon', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] }],
        },
      ],
    },
  ];
  assert.deepEqual(
    WF.catalogModelsFor(prefixedCatalog, 'claude').map((m) => m.label),
    ['自带 · Opus 5.5', 'Flux · Opus 5.5'],
  );
  assert.equal(
    WF.formatRuleSide({ harness: 'claude', model: 'claude-opus-5-5', effort: 'high' }, prefixedCatalog, false),
    'Claude Code · 自带 · Opus 5.5（high）',
  );
  assert.equal(
    WF.formatRuleSide({ harness: 'agy', model: 'gemini-4-neon' }, prefixedCatalog, true),
    'Antigravity · 自带 · Gemini 4 Neon',
  );
  assert.equal(
    WF.formatRouteText('Claude Code · Claude 自带 · claude-opus-5-5（xhigh）'),
    'Claude Code · 自带 · Opus 5.5（xhigh）',
  );
});

test('建议 #3：无档位模型的 default 思考预算从下拉滤除，校验放行且发送前归一为空串', () => {
  assert.equal(WF.normalizeWorkerEffort('default'), '');
  assert.equal(WF.normalizeWorkerEffort(' DEFAULT '), '');
  assert.equal(WF.normalizeWorkerEffort('high'), 'high');

  const plainEfforts = WF.catalogEffortsFor(CATALOG, 'claude', 'claude-plain-1');
  assert.deepEqual(plainEfforts, []);

  const draft = {
    from: { harness: 'agy', model: '' },
    to: { harness: 'claude', model: 'claude-plain-1', effort: 'default' },
  };
  assert.equal(WF.validateWorkerRuleDraft(draft, [], CATALOG), null);
  const payload = WF.workerRulesPayload([draft]);
  assert.deepEqual(JSON.parse(payload.option), [
    { from: { harness: 'agy', model: '' }, to: { harness: 'claude', model: 'claude-plain-1', effort: '' } },
  ]);
});

test('建议 #5 与规则上限：旧规则原 Harness 停用时标出提醒、不挡住新增或编辑其他规则，上限与冲突校验仍生效', () => {
  const staleOldRule = { from: { harness: 'codex', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high' } };
  const validNewRule = { from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: 'high' } };

  // 失效旧规则可检出清晰提醒
  assert.match(WF.workerRuleIssue(staleOldRule, CATALOG) ?? '', /codex.*未启用/u);
  assert.equal(WF.workerRuleIssue(validNewRule, CATALOG), null);

  // 已有 1 条原 Harness 停用的旧规则时，新增第 2 条合法规则不被挡住
  assert.equal(WF.validateWorkerRuleDraft(validNewRule, [staleOldRule], CATALOG, { editIndex: null, maxRules: 2 }), null);
  // 已有 2 条（含 1 条旧规则）时，编辑第 2 条合法规则也不被第 1 条旧规则挡住
  assert.equal(WF.validateWorkerRuleDraft(validNewRule, [staleOldRule, validNewRule], CATALOG, { editIndex: 1, maxRules: 2 }), null);

  // WorkerFailoverCard 保存路径仅校验当前编辑项，不调用整表 validateWorkerRules
  const cardSrc = readCv('settings/WorkerFailoverCard.tsx');
  assert.equal(cardSrc.includes('validateWorkerRules('), false);
  assert.match(cardSrc, /workerRuleIssue\(rule, catalog\)/u);

  // 超 2 条上限、同模型拦截、同 Harness 通配放行、重源与非法预算仍照常拦截
  const r3 = { from: { harness: 'agy', model: 'gemini-4-neon' }, to: { harness: 'claude', model: 'claude-opus-5-5', effort: '' } };
  assert.match(WF.validateWorkerRuleDraft(r3, [staleOldRule, validNewRule], CATALOG, { maxRules: 2 }), /最多配置 2 条/u);
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'agy', model: 'gemini-4-neon' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: '' } }, [], CATALOG),
    /不能是同一个/u,
  );
  assert.equal(
    WF.validateWorkerRuleDraft({ from: { harness: 'agy', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: '' } }, [], CATALOG),
    null,
  );
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: '' } }, [validNewRule], CATALOG),
    /已有相同原模型/u,
  );
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: 'max' } }, [], CATALOG),
    /不支持思考预算/u,
  );
});

test('话题切回刷新收敛、opTrack 与 Conversation 去噪及设置搜索直达', () => {
  const restorePayload = WF.workerRestorePayload('topic-xyz');
  assert.deepEqual(restorePayload, { what: 'row', kind: 'bridge_worker_backup_restore', option: 'topic-xyz' });

  const plan = K.pullPlan({ kind: 'settings', topic_key: 'topic-xyz', payload: restorePayload });
  assert.deepEqual(plan.all.map(K.pullId), ['turns:topic-xyz', 'snapshot', 'settings']);
  assert.deepEqual(plan.follow.map(K.pullId), ['turns:topic-xyz', 'snapshot']);
  assert.equal(K.settleMs('settings', restorePayload), 8000);
  assert.equal(K.settleMs('settings', { what: 'row', kind: 'bridge_worker_backup', option: 'on' }), K.SETTLE_MS);

  const expect = K.expectation({ op_id: 'op1', kind: 'settings', topic_key: 'topic-xyz', payload: restorePayload }, new Set());
  assert.ok(expect);
  assert.equal(expect({ turns: { topic: { key: 'topic-xyz', worker_failover: { from: {}, to: {} } } } }), false);
  assert.equal(expect({ turns: { topic: { key: 'topic-xyz' } } }), true);
  assert.equal(expect({ snap: { topics: [{ key: 'topic-xyz' }] } }), true);

  // Conversation recentOps 过滤 settings，防止带 topic_key 的切回操作在对话底部多出回执噪声
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /o\.kind !== 'settings'/u);

  // 设置搜索直达 #worker-failover
  const data = {
    config: {
      summary: '',
      topic: { title: '新话题', rows: [] },
      more: [],
      more_note: '',
      locked: '',
      worker_failover: {
        title: '普通话题自动备用',
        note: '默认关。开启后，普通话题受限时按规则自动换用备用模型。',
        enabled: true,
        on_refusal: false,
        rules: [{ from: { harness: 'claude', model: '', label: 'Claude Code' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity · Gemini 4 Neon（high）' } }],
        max_rules: 2,
        kinds: WF.DEFAULT_WORKER_FAILOVER_KINDS,
        resting: [],
      },
    },
  };
  const groups = SS.searchGroups(data, [{ key: 'config', label: '模型' }]);
  const hitPool = SS.filterGroups(groups, '备用池');
  assert.equal(hitPool.length, 1);
  assert.equal(hitPool[0].id, 'config:worker_failover');
  assert.equal(hitPool[0].items[0].to, '/settings/config#worker-failover');
  const hitNewWords = SS.filterGroups(groups, '受限自动备用');
  assert.equal(hitNewWords.length, 1);
  assert.equal(hitNewWords[0].id, 'config:worker_failover');
  const hitInfoWords = SS.filterGroups(groups, '规则说明');
  assert.equal(hitInfoWords.length, 1);
  assert.equal(hitInfoWords[0].items[0].to, '/settings/config#worker-failover');
  const hitRefusal = SS.filterGroups(groups, '安全拒答');
  assert.equal(hitRefusal.length, 1);
  assert.equal(hitRefusal[0].items[0].key, 'wf:refusal');
  // 关闭态且已有旧规则时，搜索预览同步给出「已存 N 条规则，开启后生效」轻提示
  const closedGroups = SS.searchGroups({
    config: { ...data.config, worker_failover: { ...data.config.worker_failover, enabled: false } },
  }, [{ key: 'config', label: '模型' }]);
  const closedHit = SS.filterGroups(closedGroups, '普通话题自动备用');
  assert.equal(closedHit.length, 1);
  assert.match(closedHit[0].items[0].value, /已存 1 条规则，开启后生效/u);
});

test('页面接线、平常话文案与样式层/手机压缩/分屏防截断守卫', () => {
  const barSrc = readCv('WorkerFailoverBar.tsx');
  const cardSrc = readCv('settings/WorkerFailoverCard.tsx');
  const logicSrc = readCv('workerFailover.ts');
  const searchSrc = readCv('settingsSearch.ts');
  const css = readCv('worker-failover.css');

  // 接线与 topic_key / topicLabel 透传
  assert.match(readCv('settings/ConfigTab.tsx'), /<WorkerFailoverCard/u);
  assert.match(readCv('TopicPage.tsx'), /<WorkerFailoverBar topicKey=\{key\} topicLabel=\{t\?\.number \? `T\$\{t\.number\}` : undefined\} failover=\{t\?\.worker_failover\} \/>/u);
  assert.match(readCv('TopicPage.tsx'), /data-testid="chat-handoff-card"/u);
  assert.match(barSrc, /topic_key:\s*topicKey/u);
  assert.match(barSrc, /tagPrefix/u);
  assert.match(readCv('RecoverBits.tsx'), /formatBackupTargetLabel\(plan\.backup, modelCatalog\)/u);
  assert.equal(R.recoverPlan({ title: '限流', actions: ['retry'], backup: { harness: 'agy', model: 'gemini-4-neon', effort: '', label: 'Gemini 4 Neon', action: 'backup' } }, { canSwitch: true }).buttons[0].key, 'backup');

  // 清除自造简称（用户可见文案与搜索值）
  const configSrc = readCv('settings/ConfigTab.tsx');
  const settingsCss = readCv('settings.css');
  const combined = [barSrc, cardSrc, logicSrc, searchSrc, configSrc].join('\n');
  for (const banned of ['切备规则', '已自动切备', '切备续跑', '暂不切入', '暂停切入', '一跳按钮', '原线路']) {
    assert.equal(combined.includes(banned), false, `不应出现自造简称或生硬说法：${banned}`);
  }
  assert.match(cardSrc, /备用规则/u);
  assert.match(cardSrc, /暂时不会被切过去/u);
  assert.match(cardSrc, /自动换用备用模型/u);

  // 方案 A 两分区渐进收拢与减负守卫：默认模型 + 受限自动备用、辅助健康折叠、Base UI Popover 规则说明、关态收起与旧规则轻提示
  assert.match(configSrc, /<h3 className="st-h">默认模型<\/h3>/u);
  assert.match(configSrc, /<h3 className="st-h">受限自动备用<\/h3>/u);
  assert.match(configSrc, /<WorkerFailoverInfoPopover note=\{p\.worker_failover\.note\} backupTitle=\{backupTitle\} \/>/u);
  assert.match(configSrc, /assistHealthSummary\(/u);
  assert.match(configSrc, /<Collapsible open=\{assistOpen\}>/u);
  assert.match(configSrc, /id="worker-failover"/u);
  assert.match(configSrc, /useLocation\(\)/u);
  assert.equal(cardSrc.includes('className="st-lead"'), false, '顶部 3 行说明书墙应已移除');
  assert.equal(cardSrc.includes('随时可手动一键切用'), false, '规则说明不应写成随时可手动一键切用');
  assert.equal(cardSrc.includes('停住卡'), false, '文案统一为失败卡，不混用停住卡');
  assert.equal(cardSrc.includes('id="worker-failover"'), false, '锚点应挂在整分区 section 上');
  assert.equal(cardSrc.includes('hashchange'), false, '改用 react-router useLocation().hash');
  assert.match(cardSrc, /<Popover>/u);
  assert.match(cardSrc, /<span>规则说明<\/span>/u);
  assert.match(cardSrc, /<Collapsible open=\{shownEnabled\}>/u);
  assert.match(cardSrc, /已存 \$\{rules\.length\} 条规则，开启后生效/u);

  // 样式层、零裸色、左侧 2px 引导线、分屏现用模型优先展示与手机 390 44px 触控热区守卫
  assert.match(css, /@layer ui/u);
  assert.match(css, /@layer phone/u);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(css), false, 'worker-failover.css 不允许裸 hex 色值');
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(settingsCss.replace(/url\([^)]*\)/gu, '')), false, 'settings.css 不允许裸 hex 色值');
  assert.match(css, /\.cv \.wf-sub-fold\s*\{[^}]*border-left:\s*2px solid var\(--ui-line-strong\)/u);
  assert.match(css, /\.cv \.wf-to\s*\{[^}]*flex:\s*0 1 auto/u);
  assert.match(css, /\.cv \.wf-origin\s*\{[^}]*flex:\s*1 100 0/u);
  assert.match(css, /\.cv\.m \.wf-bar\s*\{[^}]*grid-template-areas:/u);
  assert.match(css, /\.cv\.m \.wf-restore-btn\s*\{[^}]*min-height:\s*var\(--hit\)/u);
  assert.match(css, /\.cv\.m \.wf-info-btn\s*\{[^}]*min-height:\s*var\(--hit\)/u);
  assert.match(css, /\.cv\.m \.wf-add-btn,\s*\.cv\.m \.wf-act-btn,\s*\.cv\.m \.wf-select-trigger\s*\{[^}]*min-height:\s*var\(--hit\)/u);
});
