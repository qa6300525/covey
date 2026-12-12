// 分享隐私脱敏与点击涂红真实行为单测：覆盖 10 类敏感正则、默认开启与复原切换、
// Canvas 像素层斜纹遮挡（原文不进 fillText/drawImage）、坐标点选涂红与只读 HTML 同步脱敏。
// 跑：npm run test:share-redact
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  REDACT_BLOCK_TOKEN,
  REDACT_INLINE_TOKEN,
  SENSITIVE_RULES,
  applyShareRedaction,
  countSensitiveHits,
  extractShareBlocks,
  findSensitiveRanges,
  hitLongImageBlock,
  imageBlockId,
  redactMarkdownText,
  redactText,
  splitSensitiveSegments,
  stripInlineMarks,
  toggleRedactedBlock,
  toggleRestoredHit,
} from '../client/src/cv/shareRedact.ts';
import { renderLongImageWithLayout } from '../client/src/cv/longImage.ts';
import { roundsToShareTurns, shareDocMarkdown, shareTurnsOf, turnsToBodyMarkdown } from '../client/src/cv/shareFormat.ts';
import { idsKey, idsOf } from '../client/src/cv/sharePreview.ts';
import { normalizeShareInput, renderShareDocument } from '../shared/shareHtml.ts';

const readCv = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');

// 运行时拼装假敏感样本，既完整覆盖真实正则形状，又避免源码里出现静态令牌/私网/路径字面量
const FIX = {
  jwt: ['eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9', 'fake'].join('.'),
  jwtHead: 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9',
  skProj: ['sk', 'proj', 'FakeKey1234567890'].join('-'),
  skLive: ['sk', 'live', 'FakeSecret99999'].join('-'),
  ghp: ['ghp', 'FakeToken1234567890abcdef'].join('_'),
  ghp2: ['ghp', 'SecretToken12345678'].join('_'),
  akia: ['AKIA', 'IOSFODNN7EXAMPLE'].join(''),
  ipA: ['192', '168', '10', '24'].join('.') + ':8080',
  ipB: ['10', '20', '30', '40'].join('.'),
  ipC: ['192', '168', '1', '9'].join('.'),
  ipD: ['10', '1', '2', '3'].join('.'),
  unixSsh: ['', 'Users', 'alice', '.ssh', 'config'].join('/'),
  unixMnt: ['', 'mnt', 'bn', 'train', 'secret.json'].join('/'),
  unixHome: ['', 'home', 'dev', 'project'].join('/'),
  publicHomeUrl: 'https://example.com/' + ['home', 'guide'].join('/'),
  publicTmpUrl: 'https://docs.example.org/' + ['tmp', 'overview'].join('/'),
};

const SENSITIVE_SAMPLES = [
  ['bearer', `Authorization: Bearer ${FIX.jwt}`, FIX.jwtHead],
  ['api_token_sk', `调用失败，密钥 ${FIX.skProj} 已过期`, FIX.skProj],
  ['api_token_ghp', `请撤回令牌 ${FIX.ghp}`, FIX.ghp],
  ['api_token_akia', `AWS 凭证 ${FIX.akia} 泄露`, FIX.akia],
  ['secret_kv', '配置项 api_key=my_fake_secret_9876 与 access_token: tok_fake_12345', 'my_fake_secret_9876'],
  ['private_ip', `连到内网 ${FIX.ipA} 和 ${FIX.ipB} 与 127.0.0.1:3000`, FIX.ipA],
  ['email', '负责人邮箱 alice.wang@internal-corp.example 已通知', 'alice.wang@internal-corp.example'],
  ['unix_path', `日志在 ${FIX.unixSsh} 与 ${FIX.unixMnt} 及 ~/private/key.txt`, FIX.unixSsh],
  ['win_path', '本地目录 C:\\Users\\alice\\AppData\\secrets.env 请勿上传', 'C:\\Users\\alice\\AppData\\secrets.env'],
  ['env_assign', '启动参数 OPENAI_API_KEY=fake_val_8899 数据库表 public.user_tokens 分支 feat/auth-secret-fix', 'OPENAI_API_KEY=fake_val_8899'],
];

test('内置 10 类敏感正则自动识别并完整脱敏，同时不误伤普通公网网址', () => {
  assert.ok(SENSITIVE_RULES.length >= 10, `内置敏感规则应不少于 10 类，当前 ${SENSITIVE_RULES.length}`);

  for (const [label, sample, secret] of SENSITIVE_SAMPLES) {
    const hits = findSensitiveRanges(sample);
    assert.ok(hits.length >= 1, `${label} 必须命中至少 1 处敏感信息`);
    const redacted = redactText(sample, true);
    assert.ok(!redacted.includes(secret), `${label} 脱敏后不得残留原文 ${secret}，实际：${redacted}`);
    assert.ok(redacted.includes(REDACT_INLINE_TOKEN), `${label} 脱敏后应替换为统一脱敏标记`);
  }

  // 普通公网网址里的子路径不应误伤成 Unix 本地路径
  const publicUrl = `请查看文档 ${FIX.publicHomeUrl} 和 ${FIX.publicTmpUrl}`;
  assert.equal(findSensitiveRanges(publicUrl).length, 0, '普通公网 URL 不应被误判为本机敏感路径');
  assert.equal(redactText(publicUrl, true), publicUrl);

  // 关闭脱敏（复原）时原样返回
  const raw = `密钥 ${FIX.skProj} 邮箱 bob@corp.example`;
  assert.equal(redactText(raw, false), raw);
  assert.equal(countSensitiveHits(raw), 2);
});

test('applyShareRedaction：默认开启脱敏计数准确，复原与手动区块涂红/取消互不干扰', () => {
  const doc = {
    title: `排查 ${FIX.ipC} 连接异常`,
    subtitle: `路径 ${FIX.unixHome}`,
    theme: 'light',
    turns: [
      {
        role: 'owner',
        who: '我',
        body: '请帮我看 Bearer abcdefgh12345678 为什么报 401',
        images: [{ dataUrl: 'data:image/png;base64,AAAA', alt: '报错图' }],
      },
      {
        role: 'agent',
        who: 'Covey',
        body: '## 定位结论\n\n邮箱 dev@corp.example 的配置里写了 `api_key=fake_secret_42`。\n\n```bash\nexport DB_PASS=fake_pwd_99\n```',
      },
    ],
  };

  const blocks = extractShareBlocks(doc.turns);
  assert.ok(blocks.length >= 4, '应拆出用户文本、图片及助手多区块以供逐块涂红');

  // 1. 默认自动脱敏：标题、副标题、所有轮次原文敏感段均消失
  const autoRes = applyShareRedaction(doc, { autoRedact: true, redactedBlockIds: new Set() });
  assert.ok(autoRes.autoHitCount >= 5, `自动脱敏命中数应 >= 5，当前 ${autoRes.autoHitCount}`);
  assert.equal(autoRes.manualBlockCount, 0);
  const autoJson = JSON.stringify(autoRes.doc);
  for (const leak of [FIX.ipC, FIX.unixHome, 'abcdefgh12345678', 'dev@corp.example', 'fake_secret_42', 'fake_pwd_99']) {
    assert.ok(!autoJson.includes(leak), `自动脱敏结果不得残留 ${leak}`);
  }

  // 2. 手动点击涂红一个正文块和一个图片块，再取消其中一个
  const codeBlock = blocks.find((b) => b.kind === 'code');
  const imgBlock = blocks.find((b) => b.kind === 'image');
  assert.ok(codeBlock && imgBlock, '应能定位代码块与图片块');
  let manual = toggleRedactedBlock(new Set(), codeBlock.id);
  manual = toggleRedactedBlock(manual, imgBlock.id);
  assert.equal(manual.size, 2);

  // 关闭自动脱敏（复原）但保留手动涂红块
  const restoredWithManual = applyShareRedaction(doc, { autoRedact: false, redactedBlockIds: manual });
  assert.equal(restoredWithManual.manualBlockCount, 2);
  assert.ok(restoredWithManual.doc.turns[0].body.includes('Bearer abcdefgh12345678'), '关闭自动脱敏应复原未手动涂红段落');
  assert.equal(restoredWithManual.doc.turns[0].images?.length ?? 0, 0, '手动涂红的图片块不得导出原图 dataUrl');
  assert.ok(!restoredWithManual.doc.turns[1].body.includes('DB_PASS=fake_pwd_99'), '手动涂红代码块即使关闭自动脱敏仍被遮挡');
  assert.ok(restoredWithManual.doc.turns[1].body.includes(REDACT_BLOCK_TOKEN));

  // 再次点击同一块取消涂红
  manual = toggleRedactedBlock(manual, codeBlock.id);
  assert.equal(manual.has(codeBlock.id), false);
});

test('长图 Canvas 像素层脱敏与点击涂红：敏感原文与涂红块绝不写入 fillText/drawImage，并绘制斜纹遮挡与精确点选坐标', async () => {
  const prevDoc = globalThis.document;
  const fillTexts = [];
  let hatchStrokes = 0;
  let drawImages = 0;

  const makeMockCtx = (record) => ({
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 0,
    globalAlpha: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'top',
    scale: () => {},
    save: () => {},
    restore: () => {},
    clip: () => {},
    beginPath: () => {},
    moveTo: () => {},
    lineTo: () => { if (record) hatchStrokes += 1; },
    arcTo: () => {},
    closePath: () => {},
    fill: () => {},
    stroke: () => {},
    fillRect: () => {},
    fillText: (text) => { if (record) fillTexts.push(String(text)); },
    drawImage: () => { if (record) drawImages += 1; },
    measureText: (s) => ({ width: String(s).length * 8 }),
  });

  let canvasSeq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = canvasSeq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeMockCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };

  try {
    const doc = {
      title: `给 ${FIX.ipD} 排查日志`,
      subtitle: 'T42',
      theme: 'light',
      turns: [
        { role: 'owner', who: '我', body: `令牌是 ${FIX.skLive} 请核对` },
        { role: 'agent', who: 'Covey', body: '普通公开结论段落\n\n这段包含内部讨论需手动涂红的原文' },
      ],
    };

    const blocks = extractShareBlocks(doc.turns);
    const secretPara = blocks.find((b) => b.preview.includes('内部讨论需手动涂红'));
    assert.ok(secretPara, '应提取出待手动涂红的段落块');

    const res = await renderLongImageWithLayout(doc, {
      width: 640,
      theme: 'light',
      redact: {
        auto: true,
        redactedBlocks: new Set([secretPara.id]),
      },
    });

    assert.ok(res.blob instanceof Blob);
    assert.ok(res.width === 640 && res.height > 200);
    assert.ok(res.blocks.length >= 3, '应返回全部可点选涂红区块坐标');

    const painted = fillTexts.join('\n');
    assert.ok(!painted.includes(FIX.ipD), '标题内网 IP 不得进入 Canvas fillText');
    assert.ok(!painted.includes(FIX.skLive), '正文明文密钥不得进入 Canvas fillText');
    assert.ok(!painted.includes('内部讨论需手动涂红'), '手动涂红块原文不得进入 Canvas fillText');
    assert.ok(painted.includes('普通公开结论段落'), '未敏感且未涂红段落正常绘制');
    assert.ok(hatchStrokes >= 4, `Canvas 像素层必须绘制斜纹遮挡线，实际 ${hatchStrokes}`);
    assert.equal(drawImages, 0);

    // 坐标点选命中校验：点击涂红块中心精准命中该 blockId
    const box = res.blocks.find((b) => b.id === secretPara.id);
    assert.ok(box && box.w > 20 && box.h > 14, '涂红块应返回有效布局矩形');
    assert.equal(box.redacted, true);
    const hit = hitLongImageBlock(res.blocks, box.x + box.w / 2, box.y + box.h / 2);
    assert.equal(hit?.id, secretPara.id, '点击长图预览坐标应精准命中对应区块');
  } finally {
    globalThis.document = prevDoc;
  }
});

test('只读网页 shareHtml 同步按脱敏结果输出且渲染清晰涂红样式，ShareModal 默认开启脱敏与点击涂红接线', () => {
  const rawDoc = {
    title: '给 alice@corp.example 的复盘',
    subtitle: ['', 'Users', 'alice', 'work'].join('/'),
    theme: 'light',
    turns: [
      { role: 'owner', who: '我', body: `密钥 ${FIX.ghp2} 怎么换` },
      { role: 'agent', who: 'Covey', body: '步骤一正常公开\n\n第二段整块手动涂红内容' },
    ],
  };
  const blocks = extractShareBlocks(rawDoc.turns);
  const target = blocks.find((b) => b.preview.includes('第二段整块手动涂红'));
  const { doc } = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set([target.id]) });

  const html = renderShareDocument(doc);
  for (const leak of ['alice@corp.example', rawDoc.subtitle, FIX.ghp2, '第二段整块手动涂红']) {
    assert.ok(!html.includes(leak), `导出只读 HTML 不得包含敏感原文 ${leak}`);
  }
  assert.match(html, /class="sh-redact"/u, '只读 HTML 应渲染行内脱敏样式标记');
  assert.match(html, /class="sh-redact-blk"/u, '只读 HTML 应渲染整块涂红斜纹样式');

  const segs = splitSensitiveSegments('前缀 127.0.0.1:8080 后缀', true);
  assert.deepEqual(segs.map((s) => s.kind), ['text', 'masked', 'text']);

  const shareSrc = readCv('ShareModal.tsx');
  assert.match(shareSrc, /useState<boolean>\(true\)/u, 'ShareModal 必须默认开启隐私脱敏');
  assert.match(shareSrc, /applyShareRedaction/u, 'ShareModal 须将脱敏结果同步接到网页导出');
  assert.match(shareSrc, /renderLongImageWithLayout/u, 'ShareModal 须接入带区块坐标的长图渲染以支持点击涂红');
  assert.match(shareSrc, /hitLongImageBlock/u, 'ShareModal 长图预览须支持点击区块涂红/取消');
  assert.match(shareSrc, /toggleRestoredHit/u, 'ShareModal 须支持单条误伤还原');
});

test('脱敏规则补齐与误伤消除：19 类敏感特征全拦截，常见研发字面量零误伤', () => {
  // 动态拼装测试样本，避免仓库静态字面量触发隐私检查，且不使用任何内部域名词
  const dyn = {
    phone: ['138', '1234', '5678'].join(''),
    idCard: ['110101', '19900307', '1234'].join(''),
    ou: ['ou', '7d8a6e6d3c3b2a1f0e9d8c7b6a5f4e3d'].join('_'),
    oc: ['oc', 'a0553eda9014c201e6969b478895c230'].join('_'),
    jwtFull: ['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'].join('.'),
    ghPat: ['github', 'pat', '11ABCDEFG0123456789', 'abcdefghijklmnopqrstuvwxyz'].join('_'),
    glPat: ['glpat', 'AbCdEfGhIjKlMnOpQrSt'].join('-'),
    basic: ['dXNlcjpw', 'YXNzd29yZA=='].join(''),
    cookie: 'Cookie: sessionid=' + ['9f8e7d6c5b4a', '3210fedcba98'].join(''),
    pem: '-----BEGIN OPENSSH PRIVATE KEY-----\n' + ['b3BlbnNzaC1rZXktdjE', 'AAAAABG5vbmUAAAAEbm9uZQ'].join(''),
    rootPath: ['', 'root', '.ssh', 'id_rsa'].join('/'),
    wsPath: ['', 'workspace', 'secret', 'config.yaml'].join('/'),
    internalUrl: 'https://grafana.internal.corp.example/d/abc',
    queryToken: 'https://api.example.com/x?access_token=Zx81LmQ0aB&page=2',
    lowerEnv: 'export ' + ['openai', 'api', 'key'].join('_') + '=' + ['sk', 'live', 'abc12345'].join('_'),
    awsSecret: 'aws_secret_access_key = ' + ['wJalrXUtnFEMI', 'K7MDENG', 'bPxRfiCYEXAMPLEKEY'].join('/'),
    slackHook: ['https://hooks.slack.com', 'services', 'T000', 'B000', 'XXXXXXXXXXXXXXXX'].join('/'),
    zhPwd: '密码：Hunter2Secret',
    appSecret: 'app_secret: Qx9fK2mZpL8vT3wR',
  };

  const mustRedact = [
    ['手机号', `联系 ${dyn.phone}`, dyn.phone],
    ['身份证号', `证件 ${dyn.idCard}`, dyn.idCard],
    ['飞书 open_id', `用户 ${dyn.ou}`, dyn.ou],
    ['飞书 chat_id', `群 ${dyn.oc}`, dyn.oc],
    ['JWT', `令牌 ${dyn.jwtFull}`, 'dozjgNryP4J3jVmNHl0w5N'],
    ['app_secret', dyn.appSecret, 'Qx9fK2mZpL8vT3wR'],
    ['GitHub fine-grained', `token ${dyn.ghPat}`, dyn.ghPat],
    ['GitLab 令牌', `token ${dyn.glPat}`, dyn.glPat],
    ['Basic 认证头', `Authorization: Basic ${dyn.basic}`, dyn.basic],
    ['Cookie 会话', dyn.cookie, '9f8e7d6c5b4a'],
    ['PEM 私钥', dyn.pem, 'OPENSSH PRIVATE KEY'],
    ['/root 路径', `在 ${dyn.rootPath}`, dyn.rootPath],
    ['/workspace 路径', `在 ${dyn.wsPath}`, dyn.wsPath],
    ['内网域名', `打开 ${dyn.internalUrl}`, 'grafana.internal.corp.example'],
    ['URL 查询 access_token', dyn.queryToken, 'Zx81LmQ0aB'],
    ['小写 *_api_key=', dyn.lowerEnv, 'sk_live_abc12345'],
    ['AWS secret', dyn.awsSecret, 'bPxRfiCYEXAMPLEKEY'],
    ['Slack webhook', `告警发到 ${dyn.slackHook}`, 'XXXXXXXXXXXXXXXX'],
    ['中文密码', dyn.zhPwd, 'Hunter2Secret'],
  ];

  for (const [name, sample, secret] of mustRedact) {
    const out = redactText(sample, true);
    assert.ok(!out.includes(secret), `${name} 应脱敏且不残留 ${secret}，实际：${out}`);
    assert.ok(out.includes(REDACT_INLINE_TOKEN), `${name} 应包含脱敏标记`);
  }
  // URL 查询里非敏感后续参数保留
  assert.ok(redactText(dyn.queryToken, true).includes('&page=2'), 'URL 查询脱敏不应误吞后续无害参数');
  // 中文全角标点断句边界：口令/Cookie/环境变量/内网地址后面紧跟中文逗号或括号不得吞掉后文
  const zhPunctCases = [
    ['配置里 password: hunter2secret，同时保留 NODE_ENV=production', 'hunter2secret', '，同时保留 NODE_ENV=production', false],
    ['配置里 **password**: hunter2secret，同时保留 NODE_ENV=production', 'hunter2secret', '，同时保留 NODE_ENV=production', true],
    ['Cookie: sid=9f8e7d6c5b4a，请排查', '9f8e7d6c5b4a', '，请排查', false],
    ['密码：Hunter2Secret（临时）', 'Hunter2Secret', '（临时）', false],
    ['见 https://grafana.internal.corp.example/d/abc，详情如下', 'grafana.internal.corp.example', '，详情如下', false],
  ];
  for (const [sample, secret, tail, isMd] of zhPunctCases) {
    const out = isMd ? redactMarkdownText(sample, true) : redactText(sample, true);
    assert.ok(!out.includes(secret), `应脱敏 ${secret}：${out}`);
    assert.ok(out.includes(tail), `不应误吞中文标点后的正常正文 ${tail}：${out}`);
  }

  const mustKeep = [
    ['NODE_ENV', '启动前设 NODE_ENV=production'],
    ['DEBUG 开关', 'DEBUG=1 npm run dev'],
    ['git SSH 地址', 'git clone git@github.com:org/repo.git'],
    ['release 分支名', '切到 release/2.3 再打 tag'],
    ['Java public.static', 'class A { public.static }'],
    ['包名@版本', 'npm i lodash@4.17.21'],
    ['/tmp 一般说明', '临时文件放在 /tmp/build 下'],
    ['npm scope', '@types/node@20.1.0'],
    ['Basic 英文词组', '开启 Basic Authentication 说明'],
    ['普通 token 数量', '本轮消耗 token: 500'],
    ['代码属性 .local', '读取 window.local 配置'],
  ];

  for (const [name, sample] of mustKeep) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample, `${name} 应保持原样`);
  }
});

test('网页导出与长图共源去格式脱敏：粗体/行内代码/跨行换行/附图 alt 与敏感链接均严格一致，且不破坏 href', async () => {
  const privIp = ['10', '1', '2', '3'].join('.') + ':8080';
  const mail = 'alice@corp.example';
  const body = [
    '配置里 **password**: hunter2secret',
    '',
    '把 `token`: abcdefgh12345678 填进去',
    '',
    '请求头 Authorization: Bearer\nabcdefgh1234567890xyz',
    '',
    'password =\nhunter2multiline',
    '',
    `见 [监控](http://${privIp}/dash) 与 [负责人](mailto:${mail}) 以及 [${mail}](mailto:${mail})`,
  ].join('\n');

  const round = {
    key: 'r1',
    seq: 1,
    who: 'Covey',
    owner: [
      {
        key: 'o1',
        seq: 1,
        role: 'owner',
        status: 'done',
        body: '查一下配置',
        images: [{ id: 'img1', kind: 'sent', w: 100, h: 100, note: `截图来自 ${mail} 的 ${privIp}` }],
      },
    ],
    agent: { key: 'a1', seq: 2, role: 'agent', status: 'done', body },
  };
  const turns = roundsToShareTurns([round], new Map([['img1', 'data:image/png;base64,AAAA']]));
  const rawDoc = { title: '核对脱敏一致性', subtitle: '', theme: 'light', turns };

  // 1. 隐私条命中计数必须把粗体/行内代码/跨行/链接/附图 alt 全部检出
  const red = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set() });
  assert.ok(red.autoHitCount >= 9, `应检出全部敏感项（含格式内与附图 alt），实际 ${red.autoHitCount}`);
  assert.equal(red.activeAutoHitCount, red.autoHitCount);
  assert.equal(red.restoredHitCount, 0);

  // 2. 只读 HTML 不残留任何敏感原文，不向 href 属性注入 <span>，且 <img alt> 干净脱敏
  const html = renderShareDocument(red.doc);
  for (const leak of ['hunter2secret', 'abcdefgh12345678', 'abcdefgh1234567890xyz', 'hunter2multiline', privIp, mail]) {
    assert.ok(!html.includes(leak), `导出 HTML 不得泄露 ${leak}`);
  }
  assert.doesNotMatch(html, /href="[^"]*<span/u, '敏感链接不得向 href 属性注入脱敏 HTML 导致链接破损');
  assert.doesNotMatch(html, /alt="[^"]*\[\[已脱敏\]\]/u, '附图 alt 不应裸露内部标记字面量');
  assert.match(html, /alt="截图来自 已脱敏 的 已脱敏"/u, '附图 alt 须同步脱敏并转为可读文本');
  assert.match(html, /配置里 <span class="sh-redact"/u, '粗体键名脱敏后不残留孤立星号');
  assert.match(html, /把 <span class="sh-redact"/u, '行内代码键名脱敏后不残留孤立反引号');

  // 3. 长图 Canvas 共用同一份脱敏结果：跨行 Bearer / password 与粗体 / 行内代码均不进 fillText
  const prevDoc = globalThis.document;
  const prevImage = globalThis.Image;
  const fillTexts = [];
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: () => {},
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let seq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = seq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  globalThis.Image = class MockImage {
    set src(_v) {
      this.naturalWidth = 100;
      this.naturalHeight = 100;
      setTimeout(() => this.onload?.(), 0);
    }
  };
  try {
    await renderLongImageWithLayout(rawDoc, { width: 680, theme: 'light', redact: { auto: true, redactedBlocks: new Set() } });
    const painted = fillTexts.join('\n');
    for (const leak of ['hunter2secret', 'abcdefgh12345678', 'abcdefgh1234567890xyz', 'hunter2multiline', privIp, mail]) {
      assert.ok(!painted.includes(leak), `长图 Canvas 不得泄露 ${leak}，实际绘制：\n${painted}`);
    }
    assert.ok(painted.includes('已脱敏'), '长图 Canvas 应绘制脱敏胶囊');

    // 4. 单条还原：只放行某 1 条误伤/指定项，网页与长图同步还原该条，其余继续脱敏
    const targetHit = red.hits.find((h) => h.raw.includes('hunter2secret'));
    assert.ok(targetHit, '命中明细中应包含 password 赋值项');
    const restoredSet = toggleRestoredHit(new Set(), targetHit.id);
    const partial = applyShareRedaction(rawDoc, { autoRedact: true, redactedBlockIds: new Set(), restoredHitIds: restoredSet });
    assert.equal(partial.restoredHitCount, 1);
    assert.equal(partial.activeAutoHitCount, red.autoHitCount - 1);
    const partialHtml = renderShareDocument(partial.doc);
    assert.ok(partialHtml.includes('hunter2secret'), '单条还原后网页导出应放行该条原文');
    assert.ok(!partialHtml.includes('abcdefgh12345678'), '未还原的其余敏感项在网页导出仍须脱敏');

    fillTexts.length = 0;
    seq = 0;
    await renderLongImageWithLayout(rawDoc, {
      width: 680,
      theme: 'light',
      redact: { auto: true, redactedBlocks: new Set(), restoredHitIds: restoredSet },
    });
    const partialPainted = fillTexts.join('\n');
    assert.ok(partialPainted.includes('hunter2secret'), '单条还原后长图 Canvas 应同步放行该条原文');
    assert.ok(!partialPainted.includes('abcdefgh12345678'), '未还原的其余敏感项在长图 Canvas 仍须脱敏');
  } finally {
    globalThis.document = prevDoc;
    globalThis.Image = prevImage;
  }

  // 直接测试 redactMarkdownText 便捷接口与防御性 renderShareDocument 兜底
  assert.equal(redactMarkdownText('配置里 **password**: hunter2secret', true), '配置里 [[已脱敏]]');
  const defensiveHtml = renderShareDocument({
    title: '防御测试',
    turns: [{ role: 'agent', who: 'Covey', body: '见 [旧链接](http://[[已脱敏]]/x)' }],
  });
  assert.doesNotMatch(defensiveHtml, /href="[^"]*<span/u, '即使输入已带脱敏标记的 href 也不得渲染破损 <a>');
});

test('脱敏补齐与新误伤清零：JSON/Python字典/全角冒号/下划线强调/CLI 参数全拦截，max_tokens 等零误伤，80k 病态输入线性耗时，链接文字脱敏不破损', () => {
  const mustCatch = [
    ['JSON 引号键（代码块）', '```json\n{"password": "hunter2secret", "api_key": "Qx9fK2mZpL8vT3wR"}\n```', ['hunter2secret', 'Qx9fK2mZpL8vT3wR']],
    ['JSON 引号键（正文）', '配置是 {"password": "hunter2secret"}', ['hunter2secret']],
    ['Python 字典', "cfg = {'api_key': 'Qx9fK2mZpL8vT3wR'}", ['Qx9fK2mZpL8vT3wR']],
    ['下划线粗体键名', '__password__: hunter2secret', ['hunter2secret']],
    ['下划线斜体键名', '_password_: hunter2secret', ['hunter2secret']],
    ['全角冒号', 'password：hunter2secret', ['hunter2secret']],
    ['命令行 --password', 'mysql -u root --password hunter2secret', ['hunter2secret']],
    ['命令行 --token', 'curl --token Qx9fK2mZpL8vT3wR https://example.feishu.cn/docx/Abcdef12', ['Qx9fK2mZpL8vT3wR']],
  ];
  for (const [name, body, secrets] of mustCatch) {
    const r = applyShareRedaction(
      { title: 't', turns: [{ role: 'agent', who: 'Covey', body }] },
      { autoRedact: true, redactedBlockIds: new Set() },
    );
    const out = r.doc.turns[0].body;
    for (const s of secrets) {
      assert.ok(!out.includes(s), `${name} 不得残留原文 ${s}，实际：${out}`);
    }
    assert.ok(out.includes(REDACT_INLINE_TOKEN), `${name} 应替换为脱敏标记`);
  }

  const mustNotFalsePositive = [
    ['max_tokens 参数', '把 max_tokens=4096 调到 8192'],
    ['num_tokens 统计', '日志里 num_tokens=1532'],
    ['OAUTH 开关', 'OAUTH_ENABLED=true 时走单点登录'],
    ['bypass 开关', 'bypass=true 只在本地用'],
    ['author 参数', 'git log --author=alice 看提交'],
    ['passes 计数', 'test passes=12 fails=0'],
    ['settings.local.json', '改了 settings.local.json 里的端口'],
    ['docker-compose.local.yml', '用 docker-compose.local.yml 起服务'],
    ['app.env.local', '把变量写进 app.env.local 文件'],
    ['jdk.internal 包名', 'jdk.internal.misc.Unsafe 不能直接用'],
    ['this.state.private', 'const x = this.state.private;'],
    ['Bearer authentication 说明', '接口用 Bearer authentication 鉴权'],
    ['password 中文规则说明', 'password: 至少8位含大写'],
    ['public.key 文件', '把公钥存为 public.key 再上传'],
    ['中文令牌说明', '令牌：每个用户一份'],
    ['11 位字节数', '共处理 15012345678 字节'],
    ['fix/feat 词组', '提交前缀分 fix/feat 两类'],
  ];
  for (const [name, sample] of mustNotFalsePositive) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample);
  }

  // 病态长输入（8 万字连续 TOKEN）必须在线性毫秒级完成
  const t0 = performance.now();
  const pathological = 'TOKEN'.repeat(16_000);
  assert.equal(findSensitiveRanges(pathological).length, 0);
  const dt = performance.now() - t0;
  assert.ok(dt < 200, `80k 病态输入耗时 ${dt.toFixed(1)}ms 超过 200ms 预算`);

  // 链接文字含脱敏项时，导出只读网页仍渲染为合法 <a> 而不碎成裸 Markdown
  const linkDoc = {
    title: '链接测试',
    turns: [{ role: 'agent', who: 'Covey', body: '打开 [文档 alice@corp.example](https://example.feishu.cn/docx/MockDoc12345678)' }],
  };
  const linkRed = applyShareRedaction(linkDoc, { autoRedact: true, redactedBlockIds: new Set() });
  const linkHtml = renderShareDocument(linkRed.doc);
  assert.ok(!linkHtml.includes('alice@corp.example'));
  assert.match(linkHtml, /<a href="https:\/\/example\.feishu\.cn\/docx\/MockDoc12345678"[^>]*>文档 <span class="sh-redact"[^>]*>已脱敏<\/span><\/a>/u, '链接文字脱敏后须保留合法 <a> 而不退化为裸 Markdown');

  // 超长附图说明先脱敏再截断，尾部令牌不会因先截断漏检，且截断补省略号
  const longNote = `${'正常说明'.repeat(42)} 邮箱 secret@corp.example 结尾`;
  const longTurns = roundsToShareTurns(
    [{ key: 'r1', seq: 1, who: 'Covey', owner: [{ key: 'o1', seq: 1, role: 'owner', status: 'done', body: '看图', images: [{ id: 'im1', kind: 'sent', w: 100, h: 100, note: longNote }] }], agent: null }],
    new Map([['im1', 'data:image/png;base64,AAAA']]),
  );
  const longRed = applyShareRedaction({ title: '长附图说明', turns: longTurns }, { autoRedact: true, redactedBlockIds: new Set() });
  assert.equal(longRed.autoHitCount, 1, '超 160 字位置后的附图敏感信息须照常命中脱敏');
  assert.ok(!longRed.doc.turns[0].images[0].alt.includes('secret@corp.example'));
  assert.ok(longRed.doc.turns[0].images[0].alt.endsWith('…'), '脱敏后截断须补省略号');
});

test('增减勾选轮次后手动涂红与单条还原不漂移：机密正文与附图绝不漏出到长图、飞书文档与只读网页，且兼容无 key 旧调用', async () => {
  const mk = (key, role, body, extra = {}) => ({
    key,
    seq: 1,
    role,
    body,
    status: 'done',
    started_at: 1_765_000_000,
    ended_at: 1_765_000_060,
    ...extra,
  });
  const safeImgUrl = 'data:image/png;base64,U0FGRUlNRw==';
  const secretImgUrl = 'data:image/png;base64,U0VDUkVUSU1H';
  const imgMap = new Map([
    ['img1', safeImgUrl],
    ['img2', secretImgUrl],
  ]);
  const ALL = [
    {
      key: 'r1',
      seq: 1,
      who: '负责人',
      owner: [mk('o1', 'owner', '上周进度怎样', { images: [{ id: 'img1', kind: 'sent', w: 100, h: 100, note: '公开进度图' }] })],
      agent: mk('a1', 'agent', '上周按计划推进，没有风险。'),
    },
    {
      key: 'r2',
      seq: 2,
      who: '负责人',
      owner: [mk('o2', 'owner', '预算和联系人呢', { images: [{ id: 'img2', kind: 'sent', w: 100, h: 100, note: '内部预算表' }] })],
      agent: mk('a2', 'agent', '机密：项目代号 Falcon，预算 300 万，下月裁 4 人。\n\n公开联系人 dev@corp.example 可外发。'),
    },
  ];
  const pick = (keys) => ALL.filter((r) => keys.includes(r.key));
  const validIdsOf = (rounds) => {
    const built = shareTurnsOf(rounds);
    const ids = new Set(extractShareBlocks(built.turns).map((b) => b.id));
    built.imageCounts.forEach((n, ti) => {
      const turn = built.turns[ti];
      for (let ii = 0; ii < n; ii += 1) ids.add(turn?.key ? imageBlockId(turn, ii, ti) : imageBlockId(ti, ii));
    });
    return ids;
  };

  // 1) 仅选第 2 轮时，手动涂红机密正文段与内部预算表附图，同时单条还原第 2 轮里的公开联系人邮箱
  const onlyR2 = pick(['r2']);
  const r2Turns = shareTurnsOf(onlyR2, imgMap).turns;
  const r2Blocks = extractShareBlocks(r2Turns);
  const secretPara = r2Blocks.find((b) => b.preview.includes('Falcon'));
  const secretImg = r2Blocks.find((b) => b.kind === 'image');
  assert.ok(secretPara && secretImg, '应能提取第 2 轮机密段落与附图块');

  const manualState = new Set([secretPara.id, secretImg.id]);
  const r2InitRed = applyShareRedaction(
    { title: '分享', subtitle: '', turns: r2Turns, theme: 'light' },
    { autoRedact: true, redactedBlockIds: manualState },
  );
  const mailHit = r2InitRed.hits.find((h) => h.raw === 'dev@corp.example');
  assert.ok(mailHit, '应检出第 2 轮邮箱命中');
  const restoredState = new Set([mailHit.id]);

  // 2) 在左栏往前加勾第 1 轮（变成 [r1, r2]），模拟 ShareModal 过滤出当前有效涂红集合
  const both = pick(['r1', 'r2']);
  const activeManual = idsOf(idsKey(manualState, validIdsOf(both)));
  assert.equal(activeManual.size, 2, '前插第 1 轮后，第 2 轮的段落与附图涂红编号须全部保留');

  // 2a) 飞书文档导出：机密原文不漏出、第 1 轮无害内容不被误涂、单条还原的邮箱仍保持放行
  const docOut = applyShareRedaction(
    { title: '分享', subtitle: '', turns: roundsToShareTurns(both) },
    { autoRedact: true, redactedBlockIds: activeManual, restoredHitIds: restoredState },
  );
  const md = shareDocMarkdown(docOut.doc);
  assert.ok(!md.includes('Falcon') && !md.includes('300 万'), `增勾前轮后飞书文档不得泄露已涂红机密：\n${md}`);
  assert.ok(md.includes('没有风险'), '增勾前轮后第 1 轮无害回答不得被漂移误涂');
  assert.ok(md.includes('【已隐私涂红】'), '第 2 轮被涂段落应保留涂红占位');
  assert.ok(md.includes('dev@corp.example'), '增勾前轮后第 2 轮已单条还原的邮箱不应失效');

  // 2b) 只读网页导出：机密正文和被涂附图 dataUrl 均剔除，第 1 轮公开附图完好保留
  const webOut = applyShareRedaction(
    { title: '分享', subtitle: '', turns: roundsToShareTurns(both, imgMap), theme: 'light' },
    { autoRedact: true, redactedBlockIds: activeManual, restoredHitIds: restoredState },
  );
  const html = renderShareDocument(webOut.doc);
  assert.ok(!html.includes('Falcon') && !html.includes('300 万'), '增勾前轮后网页导出不得泄露机密正文');
  assert.ok(!html.includes(secretImgUrl), '增勾前轮后网页导出不得泄露已涂红附图');
  assert.ok(html.includes(safeImgUrl), '增勾前轮后第 1 轮无害附图须正常保留');
  assert.ok(html.includes('没有风险'), '增勾前轮后第 1 轮正文须正常保留');
  assert.match(html, /class="sh-redact-blk"/u);

  // 2c) 长图 Canvas：机密原文不进 fillText、被涂附图不加载绘制、命中框绑定同一稳定编号
  const prevDoc = globalThis.document;
  const prevImage = globalThis.Image;
  const fillTexts = [];
  const loadedSrcs = [];
  const drawnSrcs = [];
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: (im) => { if (rec) drawnSrcs.push(im?.src); },
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let cseq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = cseq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  globalThis.Image = class MockImage {
    set src(v) {
      this._src = v;
      loadedSrcs.push(v);
      this.naturalWidth = 100;
      this.naturalHeight = 100;
      setTimeout(() => this.onload?.(), 0);
    }
    get src() {
      return this._src;
    }
  };
  try {
    const imgRes = await renderLongImageWithLayout(
      { title: '分享', subtitle: '', turns: roundsToShareTurns(both, imgMap), theme: 'light' },
      { width: 680, theme: 'light', redact: { auto: true, redactedBlocks: activeManual, restoredHitIds: restoredState } },
    );
    const painted = fillTexts.join('\n');
    assert.ok(!painted.includes('Falcon') && !painted.includes('300 万'), `长图 Canvas 不得绘制已涂红机密：\n${painted}`);
    assert.ok(painted.includes('没有风险'), '长图 Canvas 须正常绘制第 1 轮无害回答');
    assert.ok(!loadedSrcs.includes(secretImgUrl) && !drawnSrcs.includes(secretImgUrl), '被涂红的附图不得预加载或画上画布');
    assert.ok(drawnSrcs.includes(safeImgUrl), '第 1 轮公开附图须正常画上画布');
    assert.equal(imgRes.blocks.find((b) => b.id === secretPara.id)?.redacted, true, '长图命中框须沿用同一稳定段落编号');
    assert.equal(imgRes.blocks.find((b) => b.id === secretImg.id)?.redacted, true, '长图命中框须沿用同一稳定附图编号');
  } finally {
    globalThis.document = prevDoc;
    globalThis.Image = prevImage;
  }

  // 3) 临时取消第 2 轮只留第 1 轮，第 1 轮 0 涂红；重新勾回第 2 轮后原涂红自动恢复生效
  const onlyR1 = pick(['r1']);
  const activeR1 = idsOf(idsKey(manualState, validIdsOf(onlyR1)));
  assert.equal(activeR1.size, 0, '取消第 2 轮后第 1 轮不应继承任何涂红');
  const rechecked = idsOf(idsKey(manualState, validIdsOf(pick(['r1', 'r2']))));
  assert.deepEqual([...rechecked].sort(), [...activeManual].sort(), '重新勾回第 2 轮后原涂红须自动恢复');

  // 4) 兼容旧调用方：手工构造不带 key 的 ShareTurn 仍按 t{turnIndex} 生成与匹配
  const legacyTurns = [
    { role: 'owner', who: '我', body: '旧格式提问' },
    { role: 'agent', who: 'Covey', body: '旧格式回答' },
  ];
  assert.deepEqual(extractShareBlocks(legacyTurns).map((b) => b.id), ['t0:owner', 't1:b0']);
});

test('下划线边界脱敏修复：紧贴前导/尾随下划线的常见密钥与凭据三端全拦截，普通标识符与路径零误伤', async () => {
  // 动态拼装测试样本，避免静态凭据字面量触碰仓库隐私检查
  const TOK = {
    ghp: ['ghp', 'FakeToken1234567890abcdef'].join('_'),
    gho: ['gho', 'FakeOAuth1234567890abcdef'].join('_'),
    ghs: ['ghs', 'FakeServer1234567890abcde'].join('_'),
    ghPat: ['github', 'pat', '11ABCDEFG0123456789', 'abcdefghijklmnopqrstuvwxyz'].join('_'),
    skProj: ['sk', 'proj', 'FakeKey1234567890'].join('-'),
    skAnt: ['sk', 'ant', 'api03', 'FakeKey12345678'].join('-'),
    skPlainLower: ['sk', 'abcdefghijkl1234'].join('-'),
    skLive: ['sk', 'live', 'FakeSecret123456'].join('_'),
    skTest: ['sk', 'test', 'abc12345xyz'].join('_'),
    glpat: ['glpat', 'AbCdEfGhIjKlMnOpQrSt'].join('-'),
    xoxb: ['xoxb', '1234567890', 'abcdefghij'].join('-'),
    akia: ['AKIA', 'IOSFODNN7EXAMPLE'].join(''),
    asia: ['ASIA', 'IOSFODNN7EXAMPLE'].join(''),
    tHex: ['t', '0123456789abcdef', '0123456789abcdef'].join('-').replace(/-([0-9a-f]{16})$/u, '$1'),
    tV3: ['t', 'g10493ab12cd34ef56ab78cd90ef'].join('-'),
    uTok: ['u', '1a2b3c4d5e6f7g8h9i0j1k'].join('-'),
    jwt: ['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'].join('.'),
    ou: ['ou', '7d8a6e6d3c3b2a1f0e9d8c7b6a5f4e3d'].join('_'),
    oc: ['oc', 'a0553eda9014c201e6969b478895c230'].join('_'),
    ip: ['192', '168', '10', '24'].join('.') + ':8080',
    basic: ['dXNlcjpw', 'YXNzd29yZA=='].join(''),
  };

  // 1) 前导下划线、双下划线、尾随下划线、非敏感键赋值与嵌入式凭据在纯文本和 Markdown 下均须拦截
  const mustRedact = [
    ['前导 _ghp_', `token _${TOK.ghp}`, TOK.ghp],
    ['斜体包裹 _ghp_..._', `_${TOK.ghp}_`, TOK.ghp],
    ['双下划线 __ghp_...__', `__${TOK.ghp}__`, TOK.ghp],
    ['非敏感键赋值 DATA=_ghp_', `DATA=_${TOK.ghp}`, TOK.ghp],
    ['嵌入式 my_ghp_', `my_${TOK.ghp}`, TOK.ghp],
    ['前导 _gho_', `token _${TOK.gho}`, TOK.gho],
    ['前导 _ghs_', `token _${TOK.ghs}`, TOK.ghs],
    ['前导 _github_pat_', `token _${TOK.ghPat}`, TOK.ghPat],
    ['斜体包裹 _github_pat_..._', `_${TOK.ghPat}_`, TOK.ghPat],
    ['前导 _sk-proj-', `token _${TOK.skProj}`, TOK.skProj],
    ['斜体包裹 _sk-proj-..._', `_${TOK.skProj}_`, TOK.skProj],
    ['前导 _sk-ant-', `token _${TOK.skAnt}`, TOK.skAnt],
    ['前导 _sk- 全小写+数字', `token _${TOK.skPlainLower}`, TOK.skPlainLower],
    ['嵌入式 prod_sk-proj-', `prod_${TOK.skProj}`, TOK.skProj],
    ['前导 _sk_live_', `token _${TOK.skLive}`, TOK.skLive],
    ['斜体包裹 _sk_test_..._', `_${TOK.skTest}_`, TOK.skTest],
    ['前导 _glpat-', `token _${TOK.glpat}`, TOK.glpat],
    ['前导 _xoxb-', `token _${TOK.xoxb}`, TOK.xoxb],
    ['斜体包裹 _xoxb-..._', `_${TOK.xoxb}_`, TOK.xoxb],
    ['前导 _AKIA', `token _${TOK.akia}`, TOK.akia],
    ['斜体包裹 _AKIA..._', `_${TOK.akia}_`, TOK.akia],
    ['双下划线 __AKIA...__', `__${TOK.akia}__`, TOK.akia],
    ['嵌入式 aws_AKIA', `aws_${TOK.akia}`, TOK.akia],
    ['前导 _ASIA', `token _${TOK.asia}`, TOK.asia],
    ['裸飞书 t- 十六进制令牌', `token ${TOK.tHex}`, TOK.tHex],
    ['前导 _t- 十六进制令牌', `token _${TOK.tHex}`, TOK.tHex],
    ['斜体包裹 _t-..._', `_${TOK.tHex}_`, TOK.tHex],
    ['前导 _t-g 飞书令牌', `token _${TOK.tV3}`, TOK.tV3],
    ['前导 _u- 飞书用户令牌', `token _${TOK.uTok}`, TOK.uTok],
    ['前导 _JWT', `token _${TOK.jwt}`, 'dozjgNryP4J3jVmNHl0w5N'],
    ['斜体包裹含下划线 _JWT_', `_${TOK.jwt}_`, 'dozjgNryP4J3jVmNHl0w5N'],
    ['前导 _ou_', `用户 _${TOK.ou}`, TOK.ou],
    ['斜体包裹 _ou_..._', `_${TOK.ou}_`, TOK.ou],
    ['嵌入式 user_oc_', `user_${TOK.oc}`, TOK.oc],
    ['前导 _Bearer', 'header _Bearer AbCdEfGh_12345678_', 'AbCdEfGh_12345678'],
    ['前导 _Basic', `header _Basic ${TOK.basic}_`, TOK.basic],
    ['前导 _Cookie', 'header _Cookie: sid=9f8e7d6c5b4a_', '9f8e7d6c5b4a'],
    ['前导 _DB_SECRET=', '_DB_SECRET=fake_val_8899', 'fake_val_8899'],
    ['前导 _token:', '_token: AbCdEfGh12345678', 'AbCdEfGh12345678'],
    ['下划线包裹私网 IP', `_${TOK.ip}_`, TOK.ip],
    ['下划线包裹邮箱', '_alice.wang@internal-corp.example_', 'alice.wang@internal-corp.example'],
  ];

  for (const [name, sample, secret] of mustRedact) {
    const plainOut = redactText(sample, true);
    assert.ok(!plainOut.includes(secret), `纯文本 ${name} 不得残留原文 ${secret}，实际：${plainOut}`);
    assert.ok(plainOut.includes(REDACT_INLINE_TOKEN), `纯文本 ${name} 应命中脱敏标记，实际：${plainOut}`);
    const mdOut = redactMarkdownText(sample, true);
    assert.ok(!mdOut.includes(secret), `Markdown ${name} 不得残留原文 ${secret}，实际：${mdOut}`);
    assert.ok(mdOut.includes(REDACT_INLINE_TOKEN), `Markdown ${name} 应命中脱敏标记，实际：${mdOut}`);
  }

  // 2) 三种分享方式（长图 Canvas、飞书文档、只读网页）端到端验证：前导/包裹下划线密钥零泄露
  const triDoc = {
    title: `核对 _${TOK.akia}_ 与 _${TOK.ghp}`,
    subtitle: `令牌 _${TOK.tV3}`,
    theme: 'light',
    turns: [
      { role: 'owner', who: '我', body: `排查 token _${TOK.ghp} 和 _${TOK.skProj}_ 为啥 401` },
      {
        role: 'agent',
        who: 'Covey',
        body: [
          `正文出现 _${TOK.gho}、_${TOK.ghPat}_、_${TOK.xoxb}_ 和 _${TOK.tHex}_。`,
          '',
          '| 项 | 值 |',
          '| --- | --- |',
          `| 密钥 | __${TOK.akia}__ |`,
          '',
          '```bash',
          `echo _${TOK.skProj}_ _${TOK.ghp}_ _${TOK.ou}_`,
          '```',
        ].join('\n'),
      },
    ],
  };
  const allLeaks = [
    'FakeToken1234567890abcdef',
    'FakeOAuth1234567890abcdef',
    '11ABCDEFG0123456789',
    'FakeKey1234567890',
    '1234567890-abcdefghij',
    'IOSFODNN7EXAMPLE',
    'g10493ab12cd34ef56ab78cd90ef',
    '0123456789abcdef0123456789abcdef',
    '7d8a6e6d3c3b2a1f0e9d8c7b6a5f4e3d',
  ];

  const red = applyShareRedaction(triDoc, { autoRedact: true, redactedBlockIds: new Set() });
  const feishuMd = shareDocMarkdown(red.doc);
  const shareHtml = renderShareDocument(red.doc);
  for (const leak of allLeaks) {
    assert.ok(!feishuMd.includes(leak), `飞书文档导出不得泄露 ${leak}`);
    assert.ok(!shareHtml.includes(leak), `分享网页导出不得泄露 ${leak}`);
  }

  const prevDoc = globalThis.document;
  const fillTexts = [];
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => {}, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: () => {},
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let cseq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = cseq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  try {
    await renderLongImageWithLayout(triDoc, { width: 680, theme: 'light', redact: { auto: true, redactedBlocks: new Set() } });
    const painted = fillTexts.join('\n');
    for (const leak of allLeaks) {
      assert.ok(!painted.includes(leak), `分享长图 Canvas 不得泄露 ${leak}`);
    }
  } finally {
    globalThis.document = prevDoc;
  }

  // 3) 正常代码标识符、路径、kebab-case、分页游标、版本号与时间戳不得误伤
  const mustNotFalsePositive = [
    ['snake_case 函数 parse_ghp_configuration', 'const res = parse_ghp_configuration(cfg);'],
    ['snake_case 变量 mock_sk_test_configuration', 'const mock_sk_test_configuration = loadDefaults();'],
    ['私有函数 _sk_test_helper_fn', 'def _sk_test_helper_fn(): return True'],
    ['私有常量 _github_pat_validation_helper', 'const _github_pat_validation_helper = true;'],
    ['嵌入式 my_github_pat_validation_helper', 'call my_github_pat_validation_helper(input)'],
    ['大写常量 REGION_ASIAPACIFICNORTH', 'const zone = REGION_ASIAPACIFICNORTH;'],
    ['kebab-case 语言包 locale-sk-messages', '加载 locale-sk-messages 与 my-sk-translation'],
    ['含前导短横线 foo-t- 十六进制串', `镜像标签 foo-${TOK.tHex} 已推送`],
    ['纯字母词 t-globalizationprocess', '文章标题 t-globalizationprocess'],
    ['纯数字时间戳 t-202612100024191234', '批次号 t-202612100024191234 完成'],
    ['短话题键 t-gone', 'origin topic_key is t-gone'],
    ['普通词 disk-space-checker / task-manager-v2', '运行 disk-space-checker 与 task-manager-v2'],
    ['分页游标 next_token / page_token', '请求参数 next_token: cursor12345678 和 page_token: page12345678'],
    ['私有非敏感环境变量 _MAX_TOKENS / _OAUTH_ENABLED / _PWD', '_MAX_TOKENS=4096 _OAUTH_ENABLED=true _PWD=/tmp'],
    ['多段版本号/OID 与带字母前缀 IP', `OID 1.${FIX.ipD}.4 与 ${FIX.ipD}.4 以及 v${FIX.ipD}`],
    ['公网仓库路径 my_github_pat_documentation_guide', '见 https://github.com/org/my_github_pat_documentation_guide'],
    ['相对代码路径 parse_ghp_configuration.ts', '源码在 src/utils/parse_ghp_configuration.ts'],
  ];

  for (const [name, sample] of mustNotFalsePositive) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample, `${name} 纯文本应保持原样`);
    assert.equal(redactMarkdownText(sample, true), sample, `${name} Markdown 应保持原样`);
  }

  // 4) 80k 病态下划线输入仍在线性毫秒级完成
  const t0 = performance.now();
  assert.equal(findSensitiveRanges('_'.repeat(80_000)).length, 0);
  assert.equal(findSensitiveRanges('_ghp_'.repeat(16_000)).length, 0);
  const dt = performance.now() - t0;
  assert.ok(dt < 200, `80k 下划线病态输入耗时 ${dt.toFixed(1)}ms 超过 200ms 预算`);
});

test('长串病态输入线性耗时：40KB 下 email/internal_domain/jwt、中文百分号链接与未闭合方括号均在毫秒级完成', () => {
  const pctUrl = 'https://example.com/s?q=' + encodeURIComponent('分享脱敏的中文标题'.repeat(600)).slice(0, 40_960);
  const perfCases = [
    ['a- 40KB', () => findSensitiveRanges('a-'.repeat(20_000))],
    ['a. 40KB', () => findSensitiveRanges('a.'.repeat(20_000))],
    ['中文百分号 URL 40KB', () => findSensitiveRanges(pctUrl)],
    ['eyJ_ 40KB', () => findSensitiveRanges('eyJ_'.repeat(10_000))],
    ['eyJ- 40KB', () => findSensitiveRanges('eyJ-'.repeat(10_000))],
    ['x@+a. 40KB', () => findSensitiveRanges('x@' + 'a.'.repeat(20_000))],
    ['10. 40KB', () => findSensitiveRanges('10.'.repeat(13_500))],
    ['t- 40KB', () => findSensitiveRanges('t-'.repeat(20_000))],
    ['x-a_ 40KB', () => findSensitiveRanges('x-a_'.repeat(10_000))],
    ['PEM 重复头无 END 40KB', () => findSensitiveRanges('-----BEGIN PRIVATE KEY-----\n'.repeat(1_500))],
    ['未闭合 [ 40KB（stripInlineMarks）', () => stripInlineMarks('['.repeat(40_000))],
    ['未闭合 [ 40KB（redactMarkdownText）', () => redactMarkdownText('['.repeat(40_000), true)],
    ['未闭合 [ + 尾部链接 40KB', () => redactMarkdownText('['.repeat(40_000) + '](https://example.com/a)', true)],
    ['未闭合 [a]( 40KB（stripInlineMarks）', () => stripInlineMarks('[a]('.repeat(10_000))],
    ['未闭合 [a]( 40KB（redactMarkdownText）', () => redactMarkdownText('[a]('.repeat(10_000), true)],
    [
      '整份文档 40KB 中文百分号 URL + 未闭合 [',
      () => applyShareRedaction(
        { title: '长串性能', turns: [{ role: 'agent', who: 'Covey', body: `${pctUrl}\n\n${'['.repeat(40_000)}` }] },
        { autoRedact: true, redactedBlockIds: new Set() },
      ),
    ],
  ];

  for (const [name, run] of perfCases) {
    const t0 = performance.now();
    run();
    const dt = performance.now() - t0;
    assert.ok(dt < 120, `${name} 耗时 ${dt.toFixed(1)}ms 超过 120ms 线性预算`);
  }

  // 左边界收紧后正常回归样本须继续命中
  const jwt = ['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'].join('.');
  assert.ok(!redactText('联系 first_last@example.com 与 _alice.wang@corp.example_', true).includes('alice.wang'));
  assert.ok(!redactText('见 http://git.corp/x 和 api.svc.internal:8080 与 Domain=.api.corp.internal', true).includes('corp.internal'));
  assert.ok(!redactText(`token _${jwt} 和 _${jwt}_`, true).includes('dozjgNryP4J3jVmNHl0w5N'));
  assert.equal(stripInlineMarks('见 [Wiki](https://example.com/Foo_(bar)) 说明'), '见 Wiki 说明');
});

test('扩展键值规则与主流密钥前缀全拦截，同时消除私有字段与嵌入式代码标识符误伤', () => {
  const F = 'FAKEFAKE1234567890FAKE';
  const dyn = {
    aiza: ['AIza', 'SyFAKEFAKEFAKEFAKEFAKEFAKEFAKE12345'].join(''),
    hf: ['hf', `${F}abcdef`].join('_'),
    npm: ['npm', `${F}abcdefghijkl`].join('_'),
    pypi: ['pypi', `AgEIcHlwaS5vcmc${F}`].join('-'),
    xapp: ['xapp', '1', 'A0FAKE', '1234', F].join('-'),
    xoxe: ['xoxe.xoxp', '1', F].join('-'),
    rkLive: ['rk', 'live', F].join('_'),
    urTok: ['ur', `FAKEFAKE1234FAKEFAKE5678FAKE`].join('-'),
    uDot: ['u', 'FAKEFAKE1234FAKEFAKE.FAKEtail5678'].join('-'),
    oauth40: '0123456789abcdef0123456789abcdef01234567',
    pgp: '-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQOYBFAKEFAKEFAKEFAKEFAKEFAKEFAKE\n-----END PGP PRIVATE KEY BLOCK-----',
    pemGap: '-----BEGIN PRIVATE KEY-----\nMIIEFAKEFAKEFAKEFAKEFAKEFAKEFAKE\n\nFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE2',
    mysqlIp: 'mysql://root:FAKEpass1234@' + ['10', '1', '2', '3'].join('.') + ':3306/db',
    pgUrl: 'postgres://admin:FAKEpass1234@db.corp.example/x',
  };

  const mustRedact = [
    ['export 双引号 TOKEN', `export FOO_TOKEN="${F}"`, F],
    ['export 单引号 TOKEN', `export FOO_TOKEN='${F}'`, F],
    ['export HF_TOKEN 双引号', `export HF_TOKEN="${dyn.hf}"`, F],
    ['export 任意前缀 KEY', `export CUSTOM_KEY="${F}"`, F],
    ['export 任意前缀 SECRET', `export MY_SECRET="${F}"`, F],
    ['export 任意前缀 PASSWORD', `export SVC_PASSWORD="${F}"`, F],
    ['YAML *_TOKEN', `GITHUB_TOKEN: ${F}`, F],
    ['YAML *_KEY', `SERVICE_KEY: ${F}`, F],
    ['JSON "api_token"', `{"api_token": "${F}"}`, F],
    ['JSON "secret"', `{"secret": "${F}"}`, F],
    ['JSON "bot_token"', `{"bot_token": "${F}"}`, F],
    ['JSON "id_token"', `{"id_token": "${F}"}`, F],
    ['JSON 任意前缀 *_key', `{"custom_key": "${F}"}`, F],
    ['Python api_token =', `api_token = "${F}"`, F],
    ['URL &key=', `https://api.example.com/v1?a=1&key=${F}&page=2`, F],
    ['URL ?X-Amz-Signature=', `https://bucket.example.com/o?X-Amz-Signature=${F}abcdef&foo=bar`, F],
    ['URL &sig=', `https://api.example.com/v1?a=1&sig=${F}`, F],
    ['Authorization token 40hex', `Authorization: token ${dyn.oauth40}`, dyn.oauth40],
    ['Google AIza', `key=${dyn.aiza}`, 'FAKEFAKEFAKE12345'],
    ['HuggingFace hf_', `tok ${dyn.hf}`, F],
    ['npm npm_', `tok ${dyn.npm}`, F],
    ['PyPI pypi-', `tok ${dyn.pypi}`, F],
    ['Slack xapp-', `tok ${dyn.xapp}`, F],
    ['Slack xoxe.xoxp-', `tok ${dyn.xoxe}`, F],
    ['Stripe rk_live_', `tok ${dyn.rkLive}`, F],
    ['飞书 ur- 刷新令牌', `tok ${dyn.urTok}`, 'FAKEFAKE5678FAKE'],
    ['飞书 u- 含点号', `tok ${dyn.uDot}`, 'FAKEtail5678'],
    ['PGP 私钥块', dyn.pgp, 'lQOYBFAKEFAKE'],
    ['PEM 无 END 且正文有空行', dyn.pemGap, 'FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE2'],
    ['MySQL URL 口令', dyn.mysqlIp, 'FAKEpass1234'],
    ['Postgres URL 口令', dyn.pgUrl, 'FAKEpass1234'],
    ['curl -u 口令', 'curl -u admin:FAKEpass1234 https://api.example.com', 'FAKEpass1234'],
  ];

  for (const [name, sample, secret] of mustRedact) {
    const plainOut = redactText(sample, true);
    assert.ok(!plainOut.includes(secret), `纯文本 ${name} 不得残留原文 ${secret}，实际：${plainOut}`);
    assert.ok(plainOut.includes(REDACT_INLINE_TOKEN), `纯文本 ${name} 应命中脱敏标记，实际：${plainOut}`);
    const mdOut = redactMarkdownText(sample, true);
    assert.ok(!mdOut.includes(secret), `Markdown ${name} 不得残留原文 ${secret}，实际：${mdOut}`);
    const docOut = applyShareRedaction(
      { title: 't', turns: [{ role: 'agent', who: 'Covey', body: sample }] },
      { autoRedact: true, redactedBlockIds: new Set() },
    ).doc.turns[0].body;
    assert.ok(!docOut.includes(secret), `文档脱敏 ${name} 不得残留原文 ${secret}，实际：${docOut}`);
  }
  // URL 查询参数脱敏不得误吞后续普通参数
  assert.ok(redactText(`https://api.example.com/v1?a=1&key=${F}&page=2`, true).includes('&page=2'));
  assert.ok(redactText(`https://bucket.example.com/o?X-Amz-Signature=${F}abcdef&foo=bar`, true).includes('&foo=bar'));

  const mustNotFalsePositive = [
    ['JS 私有 _token 属性赋值', 'this._token = options.accessToken;'],
    ['Python 私有 _token 属性赋值', 'self._token = config.token'],
    ['JS 双下划线 __token 属性赋值', 'this.__token = response.data;'],
    ['Python 私有 _password 函数调用', 'self._password=getpass()'],
    ['_TOKEN 环境变量引用', '_TOKEN=os.environ.get'],
    ['token 函数调用', 'token = getAccessToken()'],
    ['token 纯数字计数', 'token: 12345678 个'],
    ['嵌入式 run_sk_test_suite_v2', 'run_sk_test_suite_v2 now'],
    ['嵌入式 load_sk_live_credentials2()', 'load_sk_live_credentials2()'],
    ['21 位大写常量 MAP_ASIAPACIFIC2024REGION', 'const z = MAP_ASIAPACIFIC2024REGION;'],
    ['普通 JSON key 字段', '{"key": "topic_123", "primary_key": "user_id", "cache_key": "snap_v1", "topic_key": "t-gone"}'],
    ['compat 非 pat 键名', 'compat: true'],
    ['backcompat 非 pat 键名', 'backcompat = "legacy_v1"'],
    ['docker -u uid:gid', 'docker run -u 1000:1000 alpine'],
    ['URL 普通短 key 参数', 'https://example.com/page?key=overview'],
    ['分页游标 next_token / page_token', '请求参数 next_token: cursor12345678 和 page_token: page12345678'],
  ];

  for (const [name, sample] of mustNotFalsePositive) {
    assert.equal(findSensitiveRanges(sample).length, 0, `${name} 不应误伤：${sample}`);
    assert.equal(redactText(sample, true), sample, `${name} 纯文本应保持原样`);
    assert.equal(redactMarkdownText(sample, true), sample, `${name} Markdown 应保持原样`);
  }
});

test('回答头 who（话题标题）在五个分享出口全部脱敏并计入命中明细、支持单条还原且长图/网页渲染干净', async () => {
  const secretKey = ['sk', 'proj', 'FakeWhoSecret123456'].join('-');
  const secretIp = ['10', '20', '30', '40'].join('.');
  const secretMail = 'ops@corp.example';
  const doc = {
    title: '普通分享标题',
    subtitle: 'T12',
    theme: 'light',
    turns: [
      { key: 'o1', role: 'owner', who: '我', body: '帮我查一下 401 原因' },
      {
        key: 'a1',
        role: 'agent',
        who: `排查 ${secretKey} 连 ${secretIp} 与 ${secretMail} 为什么 401`,
        badge: 'T12',
        time: '10:30',
        body: '已定位到上游鉴权配置问题。',
      },
      {
        key: 'a2',
        role: 'agent',
        who: `${secretKey} 开头的超长无徽标话题标题测试用来验证六十字符截断不劈断标记而且首字头像不为方括号`,
        body: '第二条正常结论。',
      },
    ],
  };

  // 1) applyShareRedaction 对 turn.who 按 plainOnly 脱敏并记入命中明细
  const red = applyShareRedaction(doc, { autoRedact: true, redactedBlockIds: new Set() });
  assert.ok(!red.doc.turns[1].who.includes(secretKey), '脱敏后 turn.who 不得残留密钥');
  assert.ok(!red.doc.turns[1].who.includes(secretIp), '脱敏后 turn.who 不得残留内网 IP');
  assert.ok(!red.doc.turns[1].who.includes(secretMail), '脱敏后 turn.who 不得残留邮箱');
  assert.ok(red.doc.turns[1].who.includes(REDACT_INLINE_TOKEN));
  const whoHits = red.hits.filter((h) => h.where === '第 2 条 · 回答人');
  assert.equal(whoHits.length, 3, `第 2 条回答头应计入 3 条敏感命中，实际 ${whoHits.length}`);
  assert.ok(whoHits.every((h) => h.id.startsWith('k:a1:who|')), 'who 命中 ID 须绑定稳定轮次键');

  // 2) 飞书文档与复制 Markdown 出口：均脱敏且不裸露 [[已脱敏]]
  const feishuMd = shareDocMarkdown(red.doc);
  const copyMd = turnsToBodyMarkdown(red.doc.turns);
  for (const out of [feishuMd, copyMd]) {
    for (const leak of [secretKey, secretIp, secretMail]) {
      assert.ok(!out.includes(leak), `Markdown 出口回答头不得泄露 ${leak}`);
    }
    assert.ok(out.includes('【已脱敏】'), 'Markdown 出口回答头应转为可读脱敏标记');
    assert.ok(!out.includes(REDACT_INLINE_TOKEN), 'Markdown 出口不得裸露内部标记字面量');
  }

  // 3) 分享网页（normalizeShareInput + renderShareDocument）与离线 HTML 出口
  const norm = normalizeShareInput({ title: red.doc.title, subtitle: red.doc.subtitle, turns: red.doc.turns, theme: 'light' });
  assert.equal(norm.ok, true);
  const onlineHtml = renderShareDocument({ ...norm.value, createdAt: 1_765_000_000 });
  const offlineHtml = renderShareDocument(red.doc);
  for (const html of [onlineHtml, offlineHtml]) {
    for (const leak of [secretKey, secretIp, secretMail]) {
      assert.ok(!html.includes(leak), `HTML 出口回答头不得泄露 ${leak}`);
    }
    assert.ok(!html.includes(REDACT_INLINE_TOKEN), 'HTML 出口回答头不得裸露 [[已脱敏]] 字面量');
    assert.match(html, /class="sh-who"[\s\S]*?<span class="sh-redact"/u, 'HTML 回答头应渲染脱敏胶囊样式');
    assert.doesNotMatch(html, /<span class="sh-av">\[<\/span>/u, '以脱敏项开头的回答头首字头像不得显示左方括号');
  }

  // 4) 单条还原：只放行回答头里的邮箱，密钥与 IP 继续脱敏
  const mailHit = whoHits.find((h) => h.raw === secretMail);
  assert.ok(mailHit, '应能在回答头命中明细里找到邮箱条目');
  const partial = applyShareRedaction(doc, {
    autoRedact: true,
    redactedBlockIds: new Set(),
    restoredHitIds: toggleRestoredHit(new Set(), mailHit.id),
  });
  assert.ok(partial.doc.turns[1].who.includes(secretMail), '单条还原后回答头应放行该邮箱');
  assert.ok(!partial.doc.turns[1].who.includes(secretKey), '未还原的回答头密钥仍须脱敏');

  // 5) 长图 Canvas 出口：回答头名字栏使用脱敏后的值并绘制斜纹胶囊，绝不进 fillText 或裸画 [[已脱敏]]
  const prevDoc = globalThis.document;
  const fillTexts = [];
  let hatchStrokes = 0;
  const makeCtx = (rec) => ({
    fillStyle: '', strokeStyle: '', lineWidth: 0, globalAlpha: 1, font: '', textAlign: 'left', textBaseline: 'top',
    scale: () => {}, save: () => {}, restore: () => {}, clip: () => {},
    beginPath: () => {}, moveTo: () => {}, lineTo: () => { if (rec) hatchStrokes += 1; }, arcTo: () => {}, closePath: () => {},
    fill: () => {}, stroke: () => {}, fillRect: () => {},
    fillText: (t) => { if (rec) fillTexts.push(String(t)); },
    drawImage: () => {},
    measureText: (s) => ({ width: String(s).length * 8 }),
  });
  let cseq = 0;
  globalThis.document = {
    createElement: () => {
      const idx = cseq++;
      return {
        width: 0,
        height: 0,
        getContext: () => makeCtx(idx > 0),
        toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 0),
      };
    },
  };
  try {
    await renderLongImageWithLayout(doc, {
      width: 480,
      theme: 'light',
      redact: { auto: true, redactedBlocks: new Set() },
    });
    const painted = fillTexts.join('\n');
    for (const leak of [secretKey, secretIp, secretMail]) {
      assert.ok(!painted.includes(leak), `长图回答头 Canvas 不得泄露 ${leak}，实际绘制：\n${painted}`);
    }
    assert.ok(!painted.includes('[[已脱敏]]'), `长图回答头不得原样绘制 [[已脱敏]] 字面量：\n${painted}`);
    assert.ok(!painted.includes('[['), `长图回答头截断时不得残留半截标记 [[：\n${painted}`);
    assert.ok(painted.includes('已脱敏'), '长图回答头应绘制脱敏胶囊');
    assert.ok(hatchStrokes >= 4, '长图回答头应绘制斜纹遮挡');
    assert.ok(!fillTexts.includes('['), '无徽标回答头首字头像不得绘制左方括号');
  } finally {
    globalThis.document = prevDoc;
  }
});
