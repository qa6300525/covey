# 测试与验收

下面的检查在本地手动跑；推到 GitHub 的 `main` 和 PR 上时，CI 也会跑一遍 Python 这部分（见[GitHub 上的 CI](#github-上的-ci)）。

## 本地测试

### 怎么跑

开发中只跑改动影响的测试；每个阶段结束（或合并后的集成）跑一次全量。在仓库根目录运行，`TMPDIR` 指到自己的数据目录：

```bash
python3 -B scripts/test_map.py run --why "<原因>" [路径 ...]   # 未提交改动（或给定路径）影响的模块
python3 -B scripts/test_map.py run --why "<原因>" --diff main    # 与 main 的全部差异（REV..REV2 比两个提交）
python3 -B scripts/test_map.py build --why "<原因>"              # 阶段末、地图过期时：全部用例含慢速档，重建地图
python3 -B scripts/test_map.py run --why "<原因>" --full         # 阶段末、地图没过期时：默认档全量
python3 -B scripts/test_map.py select [--diff REV] [路径 ...]     # 只打印要跑的 unittest 命令
python3 -B scripts/test_map.py run --why "<原因>" --core-only ...  # 只跑核心 tests/ 的模块，扩展和插件的留给它们自己的运行器
python3 -B scripts/test_map.py flaky                             # 台账里失败过的测试和次数
python3 -B -m unittest discover -s tests -p test_steer.py        # 不经地图直接跑（不进台账）
```

| 项 | 规则 |
| --- | --- |
| 并行 | `run`、`build` 每个测试模块一个子进程，同时 `--jobs` 个（默认按容器的 CPU 配额算，最多 12，见下面「机器资源」；`--jobs 1` 逐个）；按上次耗时先起慢的，耗时含子进程启动和导入。测试自己的输出不显示，失败和错误按 unittest 格式列出 |
| 分片 | 上次超过 `SHARD_SECONDS`（90 秒）的模块按用例 ID 排好、切成 `ceil(秒数 / 90)` 份（最多 4 份），每份一个子进程，结果和耗时合回这个模块；每份各跑一次自己用到的 `setUpClass`、`setUpModule`。所以单个慢模块（如 `test_deploy_extensions`、`test_structure`）不再卡住全量 |
| 超时 | 子进程崩溃、起不来或超过 `MODULE_TIMEOUT`（600 秒）算该模块一个错误，写明当时在跑的测试。超时、Ctrl-C、SIGTERM 杀掉子进程的整个进程组；模块跑完也清掉它留下的进程 |
| 重跑 | 失败的模块不超过 `RETRY`（4）个时，`run`、`build` 把它们再跑一次，用第二次的结果（CI 也这样）。第二次才过的，第一次失败的测试 ID 写进台账这一行的 `flaky`；`flaky` 子命令把它们和失败的运行一起数。失败的模块更多时不重跑 |
| 地图过期 | 加了、移动或改名了模块或测试，地图就过期（`select`、`run` 会提示）。这时 `run --full` 拒绝（退出码 2，`--force` 仍跑），改用 `build` 并提交 `tests/test_map.json` |
| 台账 | 每次 `run`、`build` 追加一行 JSON（原因、范围、计数、失败的测试 ID、HEAD、内容指纹），写到 `--ledger`、`BRIDGE_TEST_LEDGER` 或 `$TMPDIR` 上一级的 `test-ledger.jsonl`。同一内容上已有覆盖本次范围的通过记录时 `run` 跳过，重查偶发失败加 `--force` |
| 临时文件 | 默认放 `/dev/shm` 下本次运行的新目录，跑完删除，每个模块一个子目录作 `TMPDIR`。仓库所有者同意内存盘只用于测试临时文件。`/dev/shm` 是 noexec：要直接执行自己写出的脚本或假 CLI，用 `support.exec_tempdir()`（建在 `BRIDGE_TEST_EXEC_TMPDIR` 下）。`--test-tmpdir DIR` 或 `BRIDGE_TEST_TMPDIR` 换基目录，`inherit` 保持 `$TMPDIR`；直接 `unittest discover` 和扩展自己的解释器不切换 |

- 没改代码不重跑全量，不拿全量当修复循环。
- 新测试要在改动前的代码上失败：`python3 -B scripts/test_map.py prove --base <改动前的提交> [TEST ...]` 把新增或改过的测试方法放到那个提交的 `covey/`、`bin/` 上跑，逐条列 fail/pass（守护旧行为的测试应当 pass，在报告里写明）。
- 卡片 JSON 能否被 CardKit 接受：`scripts/cardkit_check.py --profile <机器人 profile> <样例名|文件>` 只建卡、不发消息（`--dry-run` 只量大小和节点数）。
- `tests/` 不是包，只用 `discover -s tests`；测试模块互不导入，共用的在 `tests/support/`；本地测试不调模型、不发飞书、不继承 Bridge 的环境变量。

### 机器资源：并发、编译缓存和测试槽

`scripts/test_host.py` 管测试运行器共用的三样东西，`test_map.py` 的 `run`、`build` 和扩展的 `dev/ext_tests.py` 都用它：

| 项 | 规则 |
| --- | --- |
| 并发 | `JOBS` 按容器 cgroup 的 CPU 配额算（v2 `cpu.max` 或 v1 `cpu.cfs_quota_us`），最多 12；没有配额时按本进程能用的 CPU 数。`os.cpu_count()` 是宿主机的（56 核配额的容器上是 240），不用它 |
| 编译缓存 | 测试子进程用 `-X pycache_prefix=/dev/shm/covey-pyc-<uid>/<检出路径的哈希>`，每个检出一个目录，里面记着检出路径。子进程仍带 `-B` 启动，由 `test_host.cache_writes` 只把检出目录和 Python 自己库里的模块写进缓存；10 秒内改过的源文件不缓存（编译文件按源文件整秒的修改时间和大小判断是否过期，同一秒内改成同样大小会被当成没变），测试临时目录里的文件也不缓存。改过的源文件按修改时间或大小对不上就重新编译，不会读到旧字节码。测试自己再起的 Python 进程不用这份缓存（实测没有收益，也不改被测代码的环境）。导入一个测试模块从 2.7–3.5 秒降到 1 秒左右 |
| 缓存清理 | 每次 `run`、`build` 顺手清：检出路径已不存在的（worktree 删了）、3 天没用的、建了超过 7 天的（长期用的检出过 7 天清空重来）。目录只在 `/dev/shm` 是可写 tmpfs 时才建（macOS 等没有就照旧不缓存） |
| 测试槽 | 全机 `SLOTS` 个（CPU 配额的一半，至少一轮的 `JOBS`，最多 32；56 核是 28），话题自测、批量合入的全量和自动发版的测试一起用。每个测试子进程起之前拿一个，槽满就排队（提示一次，不报错）。槽是 `/dev/shm/covey-test-slots-<uid>/` 下文件的 `flock`，不能放网络盘；进程退出（包括被杀）自动释放。测试子进程里再起的运行（环境变量 `BRIDGE_TEST_SLOT`）算在它的槽里 |

改回：
- 并发：`--jobs 8`（或改 `test_host.MOST_JOBS`）。
- 编译缓存：把 `test_map.py` 的 `compiled_cache()` 改成返回 `None`，子进程就回到只带 `-B`、不读不写缓存；已有的缓存删掉 `/dev/shm/covey-pyc-<uid>/` 即可，不影响服务和发版（它们照旧 `-B`）。
- 测试槽：把 `test_host.SLOTS` 改成很大的数（比如 1000）就等于不限。

### 文案的自动检查

- `tests/test_glossary.py`：名词表“不再用”一列由 `covey/core/glossary_words.py` 从 `docs/glossary.md` 直接读出（带限定语的旧词在它的 `CONTEXT` 里写怎么查；名词表新加了带限定语的旧词又没写，测试会失败）；状态词默认扫 `covey/` 全部模块和全部卡片样本，字典的键和 `re` 的模式不算，留着旧词的写进 `STATUS_EXEMPT` 并写原因；`RuleWritingTest` 另查核心提示词、规则、工具说明与模型可见模块字面量，防止内部黑话与硬译词回流。扩展的测试也能 `from covey.core import glossary_words` 用同一份词。
- `tests/test_copy.py`：在卡片样本上查 [UI 规范第 6、7 节](ui.md#6-按钮)：正文里让人点的按钮名（点“X”）是现在有的按钮；中文旁边用全角标点和“”，中英文、中文和数字之间留空格（窄位时长除外）；不写“成功”“请注意”、感叹号和营销词；自己的按钮 2 到 5 个汉字、不叫“确定”“好”。每条豁免都写原因，用不上的豁免会让测试失败。
- `tests/test_look.py` 的 `RecommendedMarkTest`：选项的“推荐”标记只用 `core/look.py` 的 `RECOMMENDED_MARK` 认；`scripts/question_stats.py`、`scripts/owner_metrics.py` 各留一份同样的正则（它们只靠 python3 跑），测试核对两边一样。网页那份等网页下次改动时从 `look.json` 导出。
- `scripts/code_taste_check.py`：基于 AST 与增量变更（含纯删除 hunk 与私有助手调用次数降至 1 次的回归）的代码品味检查（禁止静默吞错、无提示静默截断、单调用短助手、业务类测试替身钩子、`except Exception: return None`、内部提示词黑话等）；GitHub CI（`.github/workflows/ci.yml`）与 `scripts/land.py` 入队及批合入门禁均启用 `--strict`，命中即拦。
- `scripts/reply_taste_stats.py`：统计本地真实对话记录中管家、负责人、唤醒轮与话题四类角色的黑话、硬译与排版问题，以及专项沉淀状态，用于定期复盘和前后对照（不进测试门禁，手动运行）。

### 提示词的预算和离线评测

- `tests/test_prompt_budget.py`：各角色每轮都带的规则（管家、负责人、话题的约束段和规则，检查点约定）、Harness 要装的工具说明（管家、负责人的 Bridge 工具，浏览器工具，Antigravity 按字节算预装预算）、辅助模型的提示词，以及代码按需告诉一轮的那几句（问题卡退回、超长提醒），各有一个字节上限，按定下时的大小留约 5% 的余量。超了就删减，或者在同一个提交里调高上限并写明原因；删减了要把上限一起调低（空出一成以上测试就提醒），免得余量又被悄悄用掉。
- `scripts/prompt_eval.py`：27 例离线对比评测（`tests/golden/prompt_eval.jsonl`），例子取自真实轮次里出过的问题：问题卡该不该退回（五类高危原样发、低风险缺代价、首轮要方案却没给的退回，方案已定或重复空话不按字数判）、本地链接、超长提醒、实查观测、记忆该不该记，以及规则里五类高危和三档提问还在、字节没超。不调模型；`--base <提交>` 把同一批例子在那个版本上并排跑（`git archive` 到临时目录，不动检出），那个版本还没有某项检查时记 `n/a`，不算它失败；这一版有例子失败，或者基线过了这一版没过（退化），退出码为 1。`tests/test_prompt_eval.py` 在本版上跑全部 27 例。改提示词或这几处检查的大改，交卷前跑一次 `--base origin/main`，把对比表贴进提交说明。用真模型比较规则长短版要花钱，是另外手动做的事，不在这里。

### 批量合入

同一台机器上几个话题并行改这个仓库时，各自 rebase、各自在最新 `main` 上跑全量再推，会一直追着 `main` 跑：别人一合入，地图就过期，又得再来一遍全量。`scripts/land.py` 把合入收成一处：

```bash
python3 -B scripts/land.py submit --why "<原因>"   # 在话题的 worktree 里交卷，等结果（默认最多 540 秒）
python3 -B scripts/land.py wait [名字]             # 没等到就接着等（退出码 0 合入、1 打回、3 还没定）
python3 -B scripts/land.py status                  # 队列、正在跑的一批、最近的结果
```

- **交卷之前**：分支上提交好（`tests/test_map.json` 的改动不用提交），只跑过本改动相关的测试（`run`）。分支里不要有合并提交，要同步就 rebase。`submit` 入队前先在这个 worktree 里跑几样十几秒内的检查：
  - 并行跑几个模块（`land.py` 的 `GATE`：`test_glossary`、`test_privacy_check`、`test_copy`，公开文档里的话题号和日期、隐私检查拦下的路径和地址、卡片文案规范）；
  - 克隆配了内部名词清单（`git config covey.privacy-denylist <清单文件>`，或环境变量 `COVEY_PRIVACY_DENYLIST`，见[隐私检查](#隐私检查)）时，用 `privacy_check.py --since origin/main` 按清单查这条分支改过的文件，测试样例或文档里写进公司名词在交卷时就打回，不再等合入后扩展的检查才红；
  - 本机有配套扩展时跑扩展冒烟（导入和 `test_extension_hooks`）；
  - `scripts/code_taste_check.py --strict` 增量代码品味门禁。

  这几样有一项没过就直接打回，不再往下跑前端检查（报错里写“the web checks did not run yet”）。都过了，而且分支改动了 `web/` 下的文件，再跑前端门禁（几分钟）：`gen-look.mjs --check`、核心 `.test.mjs` 用例与 `npm run lint`；改到网页服务端 `web/server/`、前后端共用的 `web/shared/` 或 `selfhost-api.test.mjs` 本身时再加跑 `npm run test:selfhost-api`，它先构建自托管服务端再起真服务，约 3 分钟，两个分支各自都过、合在一起才坏的接口查询靠它拦下。前端检查用的 `node_modules`：worktree 自己有就用自己的；没有就用克隆共用的那份（`covey-land/web-node-modules/<package-lock.json 的 sha256>/node_modules`），临时软链进 `web/`，结束时清理。共用的那份按锁文件各装一次（`npm ci`，约 3–4 分钟，同一时刻只有一个在装，别的等它装完直接用），换了锁文件就再装一份，只留最近用过的两份（新锁文件的和上一份，还没 rebase 的分支用得上）；话题自己不用装，worktree 删了也不影响别人交卷。装不上（比如连不上 npm 源）时才去别的 worktree 里找锁文件对得上的，还找不到就直接报错并写明 `npm ci` 的报错，不静默跳过。前端检查都过了，交卷时把这次的输入（`web/` 的树号、整棵树的树号、锁文件哈希、node 版本）和跑过的项记进队列条目（`web_checks`），驱动复验时用。
  - `drive()` 批合入前以及推 `main` 遇到文件重叠重跑时，也会对整批按同样的先后（品味检查、扩展冒烟、前端门禁、全量）重跑，失败时按分支前缀二分定位并打回带错分支。任一项没过就不入队、只打印实际失败项的复现命令，修好提交再交；以前这类问题要等整批全量红了才打回。
- **队列**在这个克隆共用的 git 目录里（`git rev-parse --git-common-dir` 下的 `covey-land/`，交的提交在 `refs/land/<名字>`），同一克隆的各 worktree 都看得见；成批之前什么都不推。
- **一批**：同一时刻只有一个驱动（`submit` 发现没有就在后台起一个，队列空了它自己退出）。它把排队的分支按交卷先后 cherry-pick 到最新的 `origin/main` 上，在自己的 worktree（`covey-land/batch`）里整批跑一次全量（地图过期时跑 `build`，地图随这一批刷新一次），失败的模块照 `test_map.py` 的规矩重跑一次。只改地图的提交不带进来，只在地图上冲突时用 `main` 的。
  - **台账**：驱动的全量固定记在 `covey-land/test-ledger.jsonl`（模块耗时 `test-map-times.json` 也在旁边），不管是哪个话题的交卷把驱动起起来的。以前驱动沿用交卷话题的台账，不同 Harness 的话题台账不同，同样的改动有时跳过全量、有时照跑。
  - **跳过全量时补跑读到的模块**：台账里同一指纹（`covey/`、`bin/`、`tests/`、`scripts/`、`extensions/` 和文档，见上文）已经全量通过过，`run --full` 会整批跳过；但指纹不含 `web/`（以及 `plugins/`、`formal/` 和仓库根下的文件），只改网页的批以前就这样漏掉了读网页源码的 Python 测试（`test_ui_rules`、`test_privacy_check`、`test_move_modules` 等）。现在跳过时，驱动按地图找出读这一批改动所在顶层目录（根下的文件就是那个文件本身）的模块，用 `run --force` 跑它们，`driver.log` 里记一行跑了哪些；地图读不出来时照跑全量。
  - **复用交卷时的前端结果**：交卷时前端检查过了的分支，驱动复验时输入没变的项就不再跑，结果里写 `web_reused`，`driver.log` 记一行。`gen-look`、`lint`、`test:selfhost-api` 只读 `web/`，`web/` 的树号、锁文件哈希和 node 版本都一样就复用；核心 `.test.mjs` 用例和视图守卫还会起 Bridge 的 Python、读 `tests/` 下的样例，要整棵树一样才复用。多分支的批只重跑合并后输入变了的那几项，比如一个分支改网页、另一个分支只改 Python，`gen-look` 和 `lint` 复用，核心用例重跑。
- **同一分支再交一次**：前一份还在批里时又交了新提交，前一份合入或打回后不再删掉新的队列文件和 `refs/land/<名字>`，也不写结果（话题等的是新那份的结果），`driver.log` 记一行；新那份接着排队成批，已经合入的提交 cherry-pick 时自动跳过。
- **绿了**快进推 `main`。这期间 `main` 被别人推过、推不上去时，把这一批搬到新的 `main` 上再推（结果里 `moved_onto_newer_main`，这一批的地图提交留给下一批）；新来的提交也改了这一批改的文件时，先在新 `main` 上跑这一批改动选出的测试（`run --diff`）。搬的时候冲突，或者这些测试没过，就从头再成一批。
- **红了**：先在 `main` 上单独跑失败的模块，`main` 自己也红的算 `main` 的（写进结果的 `mains_own`），这一批照样合入。其余的只跑失败的模块、按分支二分，找出第一个带进失败的分支打回（`kicked`，结果里写着失败的测试），其余重新成批；在那个分支上再跑不出来的失败算负载下的偶发（结果里的 `flaky`），这一批照样合入。和 `main` 或前面的分支冲突的分支也打回（结果里写着冲突的文件）。
- **合入以后**：话题的分支和 `main` 上的提交号不同（是 cherry-pick 上去的），接着改之前 `git fetch && git rebase origin/main`，已经合入的提交会被 rebase 自动去掉。
- **等结果**：`submit`、`wait` 都在前台跑（命令超时给到 600 秒）；没等到（退出码 3）就再前台跑一次 `wait`，不要用 `sleep` 加 `status` 反复查。
- **合入后的钩子**（默认关）：`git config covey.land-hook '<命令>'`（存在这个克隆共用的 `.git/config` 里，各 worktree 都生效）设了时，合入之后驱动在后台起一次这条命令（工作目录是主仓库目录，输出追加到 `covey-land/hook.log`），起不来只在 `driver.log` 记一行，不影响合入。命令里的 `{commit}` 换成 `main` 的新提交，`{batch}` 换成这次合入的分支名（逗号分隔），`{tested}` 换成 `1`（全量正是在这个提交上跑过的）或 `0`（全量红过但照样合入，或者搬到了更新的 `main` 上）。用途举例：扩展的安装器跟着 `main` 自动钉版本并上线本机。`git config --unset covey.land-hook` 关掉。
  - 一批合入时队列里还有别的分支在等，钩子先不起，等这一轮最后一批合入（或后面的批都被打回、队列空了）再起一次：`{commit}` 是那时 `main` 的新提交，`{batch}` 是这期间合入的所有分支，`{tested}` 看最后那批。这样自动发版的测试不再和下一批的全量抢机器，连着几批也只起一轮。等的事记在 `covey-land/hook-pending.json`，驱动中途被停也留给下一个驱动起；最多等 20 分钟（`land.py` 的 `HOOK_DEFER_SECONDS`，约两批），到了就先起一次，免得交卷扎堆时一直不上线。

### 按改动范围挑测试

用地图挑，不用读测试。`tests/test_map.json` 记每个测试模块跑过的函数（子进程也算）和读过的非 Python 文件。改动映射到测试的规则：

| 改动 | 选中的模块 |
| --- | --- |
| 函数体内 | 跑过这个函数的模块（嵌套函数地图不认识时按外层函数） |
| 整段新增或删除的函数、类 | 本身不选，靠改了的调用方 |
| 注释、空行、docstring | 不选（模块 docstring 按读 `__doc__` 的函数选） |
| 函数外的 import、普通赋值 | 读这个名字的函数跑过的模块，加从本文件拿这个名字的文件 |
| 类体里的赋值（dataclass、NamedTuple 字段） | 跑过这个类方法的模块，加把这个名字当属性、关键字或字符串用的函数跑过的模块 |
| 其余函数外的改动、给定的路径 | 整个文件：跑过它的模块加直接导入它的测试模块 |
| 地图不认识的 Python 文件 | 导入它的测试模块（含经 `tests/support/`）；都没有就按目录退回 |
| 地图不认识的其他文件 | 按目录退回：最近一层在地图里有文件的目录下，跑过或读过那些文件的模块；没有这样的目录才全量 |
| Markdown | 不选具体模块；带上 `test_structure` 和 `test_glossary` |

`test_structure`（约 70 秒，读整个包）不再每次都跑：这个分支（`HEAD` 加工作区，和它离开 `origin/main` 的地方比）改了 Markdown、在 `covey/`、`bin/`、`scripts/`、`tests/`、`extensions/` 下增删了文件、改了它整份读或在表里点名的文件，或者改动的行里有它查的写法（导入、读环境变量和选项、登记过的调用和卡片 kind、中间态、模块级常量、复用引号的 f 字符串、模块 docstring）时才带上（`scripts/test_map.py` 的 `guards`，`run` 会说为什么带或不带）。没有 `origin/main` 可比时照旧每次都带。批量合入整批跑全量时照常跑它。

还有几类测试整份读别的测试文件，地图记不下（它不记 `tests/test*`，也不记打开的 `.py`），也由 `guards` 带上：增删测试模块或改了 `tests/support/` 时带上 `test_test_map`（它扫全部测试模块）；改了、增删某个测试模块或 support 文件时，源码里点名它的核心测试模块（比如 `test_matrix` 的 `RESTART_CELLS`、`test_harness_scenarios` 的证明表、`test_old_paths` 读 `support/__init__.py`）。`test_privacy_check` 也扫全部文件，但 `land.py` 交卷时每次都跑它，`guards` 不再带。

地图认不出的文件（新的 `.ts`、`.mjs`、`.lean`，没人导入的新脚本）不再整套全量：往上找最近一层在地图里有文件的目录（不含仓库根），选跑过或读过这个目录下文件的模块。连这样的目录都没有（比如仓库根下的新文件）才全量。

导入扫描按文件缓存在台账旁的 `test-map-scan.json`。常量可能影响没跑过该文件函数的测试，所以阶段末仍要一次全量。改了共享层（worker、保存结果、会话保护、问答）时确认选中了 `test_backend_contract`，扩展启用时还有扩展自己的保存结果用例。

测试模块按被测对象命名（`test_<模块或功能>`），不在这里列全；要知道改动该跑哪些，用 `select`。

### 入口 × Harness × 界面矩阵

`tests/test_matrix.py` 一格一格问同一个问题：管家、负责人、话题（启动卡、换配置、管家开话题）、网页开的话题，在 `core/roster.py` 的每个核心 Harness 上能不能用，一轮做完在飞书卡片和网页工作台上有没有地方出现。各后端的细节仍在它自己的测试里，这里只核对每格都成立。

- 名册里加了 Harness：先在 `SEEN` 里写它的后端怎么接 Bridge 工具、怎么让负责人只读，否则 `test_every_core_harness_says_how_its_cells_are_seen` 失败。
- 某一格在某个 Harness 上做不到：修好，或者写进 `GAPS` 并写明原因（设计如此还是待接上）；`GAPS` 里的格后来做到了也会失败，提醒把它去掉。
- 概念清单（`scripts/concepts.py`、`tests/golden/concepts.json`）见 AGENTS.md 的「概念清单」，由 `test_structure` 的 `ConceptFreezeTest` 核对。
- 中间态（`sending`、`creating`、`running`、`submitting`、`uncertain`）：写这些状态的模块登记在 `tests/golden/midstates.json`，写明重启后怎么收尾；`test_matrix.py` 的 `RESTART_CELLS` 每个模块一行“重启后再点一次”（飞书、网页各一格：现有测试、不适用或缺口）。`test_structure` 的 `MidStateTest` 核对：新写一个中间态没登记、登记了源码里已没有、缺格都失败（G4）。
- 写回同一文件前的读用 `core/state.py` 的 `read_for_write`；还用 `read_object` 这样读的函数列在 `tests/golden/state_writes.json`，只减不增，由 `test_structure` 的 `StateWriteTest` 核对（G1）。

### 不改行为的改动：副作用轨迹与补丁清单

重构、搬模块、收拢重复代码时，用 `scripts/golden_trace.py` 证明行为没变。它每个模块一个子进程，逐个测试记下：Messenger 的调用（参数和返回）、`Runtime.log` 的每一行、原子写入的文件（权限和内容）、新建的文件和目录、删除、`Popen` 的 argv、临时目录删除前 `runs/`、`queued/`、`jobs/` 下的全部文件。随机数和临时目录编号按测试 ID 固定，时间、临时路径、pid 归一化。

```bash
G=/absolute/golden/<批次>   # 不能在仓库、$HOME 或 /tmp 里
python3 -B scripts/golden_trace.py record $G/before --jobs 8 test_cards test_launch …   # 基线
python3 -B scripts/golden_trace.py record $G/before2 --jobs 8 test_cards test_launch …  # 基线再录一次，量噪声
python3 -B scripts/golden_trace.py record $G/after --jobs 8 test_cards test_launch …    # 改动后
python3 -B scripts/golden_trace.py compare $G/before $G/after --noise $G/before2        # 退出码 0：没有真实差异
```

`compare` 的差异分类：

| 类别 | 含义 | 计入 |
| --- | --- | --- |
| ORDER | 只是后台线程之间交错的先后不同，每个后台线程自己的事件和顺序一样 | 否 |
| SEQUENCE | 同一个后台线程里先后变了（比如先发飞书再存意图） | 是 |
| THREADS | 事件换了后台线程做 | 是 |
| NOISE | 两次基线之间也不同 | 否 |

- `--op` 再把 op id 归一（真实任务进程的 op id 是随机的）。测试临时文件放 `/dev/shm/golden-trace-<uid>/s<N>`（`--scratch DIR` 换位置），录完删掉。
- 临时目录名、uuid 和随机数由完整的测试 ID 定。把测试搬到另一个模块后，改动后的录制经 `child` 子命令让 `TestCase.id()` 仍报旧模块名，再把结果并回旧模块名下比较。
- 已知噪声：`test_launch` 里备份清单的哈希（`test_a_backup_keeps_each_chats_defaults`）、`test_harness_switch` 同一秒内的会话记录先后、`test_native_questions` 和 `test_detached_runs` 里两个后台线程写同一条任务记录的先后。
- `golden_trace` 不在默认测试里跑，`test_tooling_scripts` 只做冒烟检查。

把名字移到别的模块之前（整个模块搬进 `app/` 的子包见下一节），先跑 `python3 -B scripts/test_map.py patches <模块>`（`covey.app.turns.detached`、`app.turns.detached` 或文件路径都行）。它静态列出 `tests/` 里按这个模块的导入路径替换名字的地方（`mock.patch("模块.名字")`、`patch.object(模块, …)`、`patch.multiple`、`patch.dict`、`setattr`、写着 `"模块.名字"` 的字符串），格式是 `文件:行 方式 名字 (测试)`。运行时才拼出的目标列为 `dynamic`，要人看一眼。名字搬走后这些补丁不再生效，测试可能照样通过却不再测原来的东西，要一并改到新位置。给类的属性打的补丁跟着类走，不列出。

### 状态机的 Lean 模型

入站消息认领、调度器派发和任务状态合并在 `formal/` 里各有一份 Lean 4 模型（[formal/README.md](../formal/README.md)）。模型证明决策规则的性质，`tests/test_formal_*.py` 把代码和模型绑在一起：决策表和排队情形逐个对拍（用例由 `lake exe export` 导出到 `tests/golden/formal/`），再用 hypothesis 随机生成更长的事件序列（任务状态合并的取值域小，直接逐个穷举），检查模型证明过的几条规则在真实代码上也成立。

- hypothesis 是测试依赖（`pyproject.toml` 的 `test`），CI 会装；本机没装时这几个用例跳过，不影响别的测试。
- 模型本身（证明、公理审计、穷举、导出的用例和仓库里的是否一致）用 `python3 -B scripts/formal_check.py` 检查，要装 Lean；CI 里是单独的 Formal models 工作流（`.github/workflows/formal.yml`），只在改到 `formal/`、导出的用例、`tests/test_formal_*.py` 或三个被建模的核心文件时跑，不拖慢普通 PR。
- 改 `covey/core/inbound_ledger.py` 的认领判定（`classify`、`committed_by_record`、`release_if_uncommitted`）、`covey/app/butler/butler.py` 的 `supplement` 里写明话题、送补充、记去向的先后、`covey/core/scheduler.py` 的 `memory_eligible` 或 `dispatch_pass`、`covey/core/statuses.py` 的转换表或 `merge_job_record` 时，照 [formal/README.md 日常同步](../formal/README.md#日常同步) 做：只是重构就跑 `tests/test_formal_*.py`；有意改规则先改模型、`formal_check.py --write` 重导用例，再改代码。

### 搬模块进子包

`app/` 按功能拆成 13 个子包，分三波搬完（`app/web/`、`app/clicks/`、`app/steer/`、`app/turns/`、`app/collab/`、`app/launch/`、`app/panels/`、`app/proxy/`、`app/project/`、`app/butler/`、`app/memory/`、`app/questions/`、`app/nodes/`），`app/` 根只剩到处用到的底座和组合根。只搬位置、不改文件名：covey/app/proxy_send.py 变成 `covey/app/proxy/proxy_send.py`，导入名 covey.app.proxy_send 变成 `covey.app.proxy.proxy_send`。都用 `scripts/move_modules.py` 做，不手工改：<!-- move_modules: keep -->

```bash
python3 -B scripts/move_modules.py move <映射.json> --dry-run   # 看要搬哪些、要改多少处
python3 -B scripts/move_modules.py move <映射.json>             # 搬，改写整个检出，记进 covey/app/old_paths.py
python3 -B scripts/move_modules.py rewrite [--root <检出>]       # 只改写不搬：别的话题的分支、扩展仓
python3 -B scripts/move_modules.py check [--root <检出>]         # 列出还写着旧路径的地方，有就退出码 1
```

- **映射**：`{"moves": {"<子包>": ["<模块>", …]}, "keep": ["<文件或目录/>", …]}`。`keep` 里的不改写；`CHANGELOG.md`、`docs/history/`、`tests/test_map.json` 和工具自己的记录、测试本来就不改。某一行要保留旧路径时在行里写 `move_modules: keep`。
- **`move` 做的事**：搬之前数 `tests/` 里按每个模块导入路径打的补丁（`test_map.py patches` 的同一套），`git mv`、建空的 `__init__.py`、把搬了什么记进 `covey/app/old_paths.py` 的 `MOVED`，改写整个检出里被 git 跟踪的文本文件，`code_map.py --write`，再按新路径数一遍补丁：哪个模块对不上、或还剩旧路径，就点名并退出 1。再跑一次没有副作用（搬过的不再搬）。
- **改写什么**：Python 里的 `from covey.app import a, b` 按名字现在在哪拆成几句；任何文件里的 `covey.app.<旧名>`（其他导入、`mock.patch` 目标、`runpy`、logger 名、注释、文档）和 `app/<旧名>.py`（文档、注释、golden 里的路径）加上子包。和子包同名的模块（app/proxy.py 搬进 `app/proxy/`）看后面跟的是什么：跟着 `.<子包里的模块>` 或 `import <子包里的模块>` 的已经是新路径，其余 covey.app.proxy 都是旧模块的。<!-- move_modules: keep -->
- **工具看不到的**：运行时拼出来的模块名和路径（`f"covey.app.{name}"`、`PACKAGE / "app" / f"{name}.py"`）、按 `__file__` 往上数几层找发布根的（`Path(__file__).parents[N]`）要手工改；测试里当字符串写的一段源码，工具只改其中的点分名字、不改 `from covey.app import <模块>` 这样的导入，同一个测试的源码和期望会对不上，这类合成源码改用留在 `app/` 根的模块。`tests/test_move_modules.py` 检查整个检出里没有旧路径；`tests/test_old_paths.py` 工具不改，按新路径手工改。
- **别的话题的分支**：一波合进 `main` 以后，还在改这批模块的分支 rebase 到新 `main`（git 按改名认得出搬走的文件），再在自己的 worktree 里跑一次 `rewrite` 改掉自己新写的旧路径、提交。扩展仓同样：`rewrite --root <扩展检出>`。
- **旧导入路径**留一个版本（[弃用预告](compat.md#弃用预告)）：`covey/app/old_paths.py` 的 `install` 在导入系统最前面装一个别名，`covey.app.<旧名>` 就是搬过去的那个模块对象，`import` 和 `mock.patch` 都照常生效，每个旧路径第一次用时往 stderr 写一行。Bridge 和任务进程的入口（`bin/covey_bridge.py`、`bin/covey_runner.py`）和 `tests/support/__init__.py` 在加载扩展之前装好它。和子包同名的模块没有旧路径（那个名字现在是子包）。
- **每一波的检查**：搬之前在基线上录两次 `golden_trace.py record`、搬完录一次再 `compare --noise`；`cross_release.py run` 再 `compare`；核心全量在启用和不启用扩展（`COVEY_EXTENSIONS=''`）下各跑一次；扩展仓 `dev/test.sh all`；`code_map.py --check`、`concepts.py --check`、pyflakes。
- **层序**：`test_structure` 的 `AppLayersTest` 守着子包的上下（`APP_LAYERS`，从上到下 `web` > `clicks` > `steer` > `turns` > `collab` > `launch` > `panels` > `proxy` > `project` > `butler` > `memory` > `questions` > `nodes` > `app/` 根）：模块顶层（函数和类之外，`if TYPE_CHECKING:` 下也算）的导入不往上走；现有的往上导入一条一行列在 `tests/golden/app_layers.json`，新多一条就失败，消掉的一条也要从清单删去（只减不增）。`app/` 根的模块列在 `APP_ROOT`，新模块放进它所属的子包；加子包要先在 `APP_LAYERS` 里定它在哪一层。组合根 `app/unified.py`、`app/app.py` 不参与层序。

### 卡片 JSON 金样

`test_card_golden` 用真实的卡片构造函数画一组固定样本（任务卡、执行过程各状态及其增量写、启动卡、问题卡、代答面板、补充表单、恢复卡、回退卡、导出、换配置、本周用量、菜单面板），冻结时间（UTC+8），键排序后和 `tests/golden/cards.json`（仓库里是压缩的 `cards.json.xz`；`GOLDEN_CARDS=update` 写出 `cards.json`，用 `lzma` 压成 `.xz` 再删掉它）逐字节比较；不一致时列出新增、删除和变了的样本及第一处不同。

有意改卡片时：确认列出的样本都是这次要改的，重写文件、和改动一起提交，再做客户端验收（[卡片的客户端限制](cards.md#卡片的客户端限制)）：

```bash
GOLDEN_CARDS=update python3 -B -m unittest discover -s tests -p test_card_golden.py
git diff --stat tests/golden/cards.json
```

用户拍板的 UI 规则（[UI 规范 · 拍板记录](ui.md#13-拍板记录)）由 `tests/test_ui_rules.py` 读这份金样逐条核对，`MATRIX` 给每条规则按入口（管家、负责人、话题、专项的话题、网页开的话题）列出查哪些样本；重写金样不会让它通过，它不过就是把定好的样子改回去了。改外观之前的样张用 `scripts/ui_samples.py` 做和查（[改外观先选样张](ui.md#12-改外观先选样张)）。

金样只覆盖这组样本。改到样本没画的分支（新卡片、新状态、新按钮、超预算才走的折叠和截断）时先补样本，并临时改一处文案确认测试会失败。样本只用假的 open_id、群和消息 ID，路径写 `/absolute/...`。

### 卡片示意图

README（中英文）和[使用说明](usage.md#第一次使用)里的卡片图（`docs/media/screenshots/` 的 `01` 到 `09`：私聊、任务卡、答案卡、启动卡、问题卡、停住了、换配置、看板）由 `scripts/card_sketches.py` 画：用真实的卡片构造函数和一组演示数据（话题 T7「给 demo-app 加登录页」）拼出卡片 JSON，再用脚本自带的小渲染器画成 HTML，无头 Chromium 截图。不连飞书、不用任何账号，图里没有水印。卡片样式变了（`tests/golden/cards.json` 有大的 diff，或 [UI 规范](ui.md)换了样子）时重渲一次：

```bash
python3 -B scripts/card_sketches.py --out /absolute/sketches                    # 只出 HTML，先在浏览器里看
/absolute/venv/bin/python -B scripts/card_sketches.py --out /absolute/sketches --png [--browser /absolute/chrome]
python3 -B scripts/card_sketches.py --out /absolute/sketches --install          # 压成 128 色 PNG 放进 docs/media/screenshots
```

- `--png` 要装了 Playwright 的 Python；没装 Playwright 自带的浏览器时，用 `--browser` 指一个 Chromium 或 headless_shell。`--install` 要 Pillow，图压成调色板 PNG，每张 40–80 KB。
- 示意图要的字体：Noto Sans CJK（中文）、DejaVu Sans Mono（代码）。机器上没有彩色 emoji 字体，✅、⏳、⏹ 这类画成小圆标。
- 渲染器只认这几张卡用到的元素，碰到不认识的 tag 或底色直接报错，不悄悄跳过：卡片用了新元素时在 `Page.render` 里补上。颜色按 [UI 规范](ui.md#2-颜色)的浅色近似值，卡片自带的 `config.style.color`（结论带）照卡片里写的画。
- 只用演示数据：不写真名、内部名、群名、open_id 和本机路径。换数据改脚本里的 `ASK`、`TITLE`、`INPUTS` 和各 `*_sketch` 函数。
- 换了图要核对 README、`README.en.md` 和使用说明里的图注还对得上。
- README 链着的三步演示页 `docs/demo/index.html`（派到话题、回答一道题、看答案和产物）是同一批卡片和演示数据拼成的一个静态网页，页头写明是演示数据，不引用别处的脚本和字体。卡片变了和重渲示意图时一起重新生成：`python3 -B scripts/card_sketches.py --demo`（只要标准库和本仓库，不要浏览器）。

### 网页截图

README 里网页工作台的 4 张图（`docs/media/screenshots/` 的 `10` 到 `13`：看板、专项页、大厅、手机上的看板）由 `scripts/web_shots.py` 拍：在 127.0.0.1 上起一个自托管版的网页（一次性的库和密钥），用一个只有演示数据的状态目录（话题 T7「给 demo-app 加登录页」等几个话题、专项「demo-app 账号体系」和它的负责人、记忆）经 Covey 自己的同步推上去，照网页的登录流程拿到会话，再用无头 Chromium 把看板、专项、大厅和一个话题页按桌面、手机，深色、浅色各拍一张；拍完连同进程组停掉服务。网页样子变了（`web/client/` 改过页面）时重拍一次：

```bash
bash web/deploy/selfhost/build.sh /absolute/covey-web                                        # 先构建自托管版，要 Node 22+
/absolute/venv/bin/python -B scripts/web_shots.py --build /absolute/covey-web --out /absolute/shots [--browser /absolute/headless_shell]
python3 -B scripts/web_shots.py --out /absolute/shots --install                               # 挑 4 张缩小、压成调色板 PNG 放进 docs/media/screenshots
```

- 拍要装了 Playwright 的 Python（演示数据用的是本仓库和 `tests/support`，不要别的包）；`--install` 要 Pillow，按八叉树压成 256 色（中位切分会把等你的橙色压成停住了的红色），每张不到 100 KB。
- 构建目录放在检出之外：检出里留着 `web/dist*` 会让隐私检查报错。
- 只用演示数据，改数据改脚本里的 `demo_state`；换了图同样核对两份 README 的图注。

### 网页稳定性检查

`scripts/web_shots.py --stability` 不截图，用同一套自托管网页和演示数据量“页面跑不跑”：电脑和手机上把每个路由各打开一次（看板、专项、大厅、等你的话题、在做的话题、专项页里的负责人对话、话题列表、设置和它的模型、用量两页、专项一览、搜索、新话题、周期任务；`STABLE_PAGES`），量首屏 4 秒里的布局位移，再看几条规矩。有一条不对就列出来、退出码 1，量到的数写在 `--out` 下的 `stability.json`：

```bash
/absolute/venv/bin/python -B scripts/web_shots.py --build /absolute/covey-web --out /absolute/check --stability [--browser /absolute/headless_shell]
```

- 每页首屏的布局位移（CLS）不超过 `MAX_SHIFT`（0.1，超过人就看得出“跳了一下”）；
- 整页不能上下滚、不横向溢出（工作台自己管滚动）；各页自己竖着滚的滚动区（看板、话题、专项一览、对话、设置这些，`PAGE_SCROLLERS`）也不横向溢出：html、body 不滚，横向越界的是它们，手指能把整页左右拖、露出右边一大块空白（看板的代发草稿在手机上撑宽过一行；演示数据带两条比手机还宽的代发草稿，`demo_drafts`）。手机上这几个滚动区另有 `overflow-x:hidden` 兜底（`mobile.css` 第 8 节），越界照样在这里报；电脑各页标题在同一高度（[UI 规范](ui.md#13-拍板记录) U25）；
- 对话（话题页、大厅、专项页里的负责人对话）不满一屏时从顶上排：第一块离对话区上沿不超过 `MAX_FEED_GAP`（48px）；
- 设置各页画出来的输入框、下拉和按钮（`SETTINGS_CONTROLS`）都有宽度，也不被外面 `overflow` 是 `hidden`、`clip` 的盒子横着裁掉（`auto`、`scroll` 的能滚过去，不算）：扩展自己的一节曾把几行套在带 `container-type:inline-size` 的盒子里，放进按内容收缩宽度的一列后量成 0 宽，控件全被裁掉、那一节只剩大片空白。演示数据的「模型」页带一节扩展设置（一个文字框、三个下拉）；
- 手机上：一级页（看板、大厅、专项、话题、设置；`PHONE_FIRST`）都有底部标签栏（U27）、话题页和专项详情页没有（U24），话题页输入框至少 16px（iOS 对更小的字聚焦时整页放大），`viewport` 禁缩放、`html` 的 `touch-action` 只留滑动。

量完这几条接着跑第二段[手机矩阵](#手机矩阵)（`--scale` 时不跑），退出码两段一起算。改了网页的样子或外壳（`web/client/src/cv/` 的页面、`Shell.tsx`、`feel.css`、入口 HTML）时，截图验收前跑一次；规则本身的单测在 `tests/test_web_stability.py`。

### 手机矩阵

`--stability` 的第二段。先另推一批压力夹具：`demo_stress` 造的 40 字专项和同样长名字的负责人、铺满 18 天的成员轮次（简报的日期条一天一项）、同一刻刚做完的两个话题、带 30 列表格和原样 Markdown 链接的回答、在跑 200 步长命令的话题、看板「在做」里长短标题混在一起的几个在跑话题（折两行的长标题、写得很长的这一步、跑了一个多小时的，和只有两三个字的；`STRESS_RUNNING`）、换配置要的模型目录，加上额度（两个窗口用量差得很远的账号）、记忆、看板右栏、设备、角色规则几份演示数据。它们推在第一段量完之后，第一段量到的页面和以前一样。

然后按 7 档视口（`MATRIX_SIZES`：375×667、390×844、402×874、402×768 飞书内置浏览器、402×432 飞书加中文键盘、430×932、820×1180 窄电脑外壳）× 深浅色，每档每色一个进程、一个浏览器，把全部路由（`MATRIX_PAGES`：看板、大厅、专项一览，专项的对话、简报、规矩与文件、记忆，长名字专项和它的简报，等你、做完、在做、停住的话题，宽表格回答，200 步长命令，搜索，新话题，周期任务，设置和它的各页，打开着的用量日历和换配置）各打开一次，每页截一张图、跑一遍探针（`PROBE`，名字和说明在 `PROBES`）：

1. 越界：整页横向溢出；能横着滚却没标 `data-hscroll` 的盒子；伸出屏幕、又没被祖先裁住的元素。
2. 硬裁：`overflow-x` 是 `hidden`、`clip` 的盒子内容比它宽，又没有省略号或 `line-clamp`。
3. 重叠：每行字的字形中间那段、图标、图片两两比，叠出 2px² 以上算（先扣掉祖先的裁切；吸顶和固定层里的只和同一层比）；图标给了尺寸却画到 1.5 倍以上也算。
4. 热区小：每个能点的控件沿中线逐 2px 用 `elementFromPoint` 打点，量出真点得中的宽高，有一边小于 44px 算（段落里的行内链接不算；一部分滚出滚动区、上下沿被底栏或吸顶页头这类别的固定层盖住的不量，量出来的只是露出来那截；窄电脑外壳按鼠标量，不量这条）。
5. 热区互撞：控件的边框盒并上 `::after` 扩出去的框、扣掉祖先裁切，两两叠出宽高都超过 4px 算一对，写明点中间算谁的；只比点得到的（被遮罩盖住的不算）、同一层的（正文从固定底栏下面滚过不算）。
6. 安全区：按每档的状态栏和 Home 条（`SAFE_AREAS`，用 Chromium 的安全区模拟，同时把 `--sa-t`、`--sa-b` 设成这两个数），页面没开 `viewport-fit=cover` 算一处；开了以后控件真画在这两条里的算（在那一条里打点点中的是它自己；被底部标签栏盖住、被滚动区裁掉的不在那里，不算）。
7. 键盘态：402×432 这档的对话页先按 402×768 打开，聚焦输入框打一段字，再缩到 432 高，走页面自己的键盘逻辑；沿对话区中线打点，点中的是对话本身（不是叠在上面的回到最新、等你跳转条）才算能看的高度，不到 240px 算。别的视口也记下这个高度。
8. 右下角：主确认键（`.btn.pri`、换配置的确认）和发送键，中心落在右下角 120×56 的平台浮标区，或一半以上被它盖住，算。
9. 冷启动（402×768 深色）：专项页的对话接口先压住，800ms 时对话区既没有上一屏的缓存也没有骨架算一处，同一个浏览器再开一次还空着再算一处；放开以后负责人的轮次要出来。
10. 深链（402×874 深色）：从链接直接打开专项里的话题，按页头返回两次内要到一级页；从一个专项到另一个专项，两次点击内要到。
11. 列表行对齐：占满一行宽的链接、按钮（横排又写明 `justify-content:center` 的按钮除外）里，字、图标、图片和状态点这类画出来的空元素整体被居中，或者竖排的某一层被居中，或者伸过行的右内边距，各算一处；滚出屏幕的行也量（字和图标只按行里面的裁切算）。手机看板「在做」曾挂着电脑那行的类、跟着它的 `align-items:center` 整块居中，长的第二行顶出屏幕；演示数据里只有一条短标题时看不出来，这里量画出来的样子，祖先传下来的 `text-align`、组件拼出来的类也算（写死的 `className` 另有[静态规则](#手机端静态规则) `column-align` 在合入时拦）。

量到的都写在 `--out` 下的 `phone.json`（每档、每种主题、每页：几处、每处一句，对话区能看的高度，页头和底部各多高），截图在 `album/<视口>/<主题>/<页>.png`（按 CSS 像素存）。红灯按「探针 → 页@视口 → 处数」（深浅色取多的那边）和 `tests/golden/phone-probes.json` 比：多了列出来、退出码 1；少了提示收紧。改好一批红灯后加 `--write-known` 重跑，把基线收紧，和改动一起提交：

```bash
/absolute/venv/bin/python -B scripts/web_shots.py --build /absolute/covey-web --out /absolute/check --stability [--sizes 402x432,402x768] [--write-known]
```

- `--sizes` 只跑其中几档（只改键盘态时跑 402x432 快得多），也只和这几档的基线比；`--write-known` 时没跑的档在基线里照旧留着。
- 浏览器时钟钉在推演示数据的那一刻，相对时间每次都一样，处数才能和基线比；每页等拿到线上快照（外壳去掉 `cv-boot`、同步提示条收起）再等 0.6 秒，把会结束的动画放完（开着安全区模拟时无头 Chromium 偶尔不推进动画，淡入卡在第一帧）才量。一页 30 秒没打开再试一次，还打不开就列出来、退出码 1，这页不和基线比。
- 只跑 Chromium：Playwright 的 WebKit 在 Linux 上要 GTK4、GStreamer 等系统库，机器上没装时起不来。
- 改动前后各跑一次，两份 `album/` 对着看，就是这批改动的前后截图；规则的单测在 `tests/test_web_stability.py` 的 `PhoneMatrixTest`。

### 手机端静态规则

`web/scripts/phone-rules.test.mjs`（`npm run test:phonerules`，也在 `scripts/land.py` 的 `WEB_CORE_TESTS` 里）秒级读样式表和页面代码，数几类在手机上反复出问题的写法：

| 规则 | 管什么 |
| --- | --- |
| `breakpoint` | 屏宽断点只用 767/768（手机）和 1023/1024（窄电脑），组件按自己的宽度变用 `@container`；`matchMedia` 里的宽度也查 |
| `layer` | 样式规则都写在 `@layer` 里：没进层的样式压过所有层。旧样式表名单（`web/scripts/wrap-legacy-layer.cjs` 的 `LEGACY`）里的文件先按构建的样子整个包进 `legacy` 再数，新样式表要自己写 |
| `safe-area` | `env(safe-area-inset-*)` 只在 `cv/tokens.css` 里读，别处用它定义的变量 |
| `vh` | 手机上生效的样式和行内样式不用裸 `vh`，用 `dvh` 或 `--app-h` |
| `fixed-width` | 手机上生效的样式不写没有 `max-width` 的 360px 以上固定宽，行内样式里的 `width: 376` 也算 |
| `badge-lift` | 不为右下角平台浮标整块抬高整页、底部固定区或常驻留空带（禁 `--badge-lift`、`--badge-safe`、`usePlatformBadge`）；`--wm-inset` 与 `--wm-clear-y` 仅许用于无底栏手机列表的末尾 `padding-bottom` 与底部弹层 `.m-sheet` 的 `padding-bottom` |
| `global-svg` | 不对 `.cv` 下所有 `svg` 写死宽高和描边（`svg:where(.lucide)` 这种在括号里收窄到一类的不算） |
| `nowrap` | `white-space:nowrap` 要配省略号（同一条，或同一个类在别处配了），或者是 `tags.css` 短标签表里的类、`[data-hscroll]` 里的东西 |
| `actions` | `cv/actions.ts`（共用操作清单）每个动作写 `phone`（手机上从哪进）或 `desktopOnly`（只在电脑上有，和理由）；文件还没有时不数 |
| `tokens` | `cv/tokens.css` 里有的变量，别的样式表不在同一处（`:root`，或 `.cv` 自己身上：`.cv`、`.cv.light`、`.cv:not(.light)` 这类）再定义一份：旧样式表的层在令牌上面，一定义就把令牌盖了；后代上局部改不算 |
| `column-align` | 手机上竖排的 flex 行自己定横向对齐：把它竖过来的那条规则（胜出的 `display`、`flex-direction` 里更晚的那条）没写对齐时，更早、更低的规则里的 `align-items:center`、`text-align:center`（多半是旧样式表里它横排时的写法，同一个类的也算）会让整块内容居中、长行顶出右边；竖过来的 `<button>` 还要写 `text-align`（按钮默认字居中）。只认页面代码里写死的 `className`，胜出按 `@layer` 先后、优先级、出现先后比 |

“手机上生效”看祖先的 `@media`（`min-width` 768 以上、`hover:hover`、`pointer:fine` 的不算）和选择器（`:not(.m)`、`.cv.narrow` 的不算）。每条规则在每个文件里现有几处记在棘轮基线 `tests/golden/phone-rules.json`：比它多就失败，列出这个文件里每一处的行号；比它少也失败，提示收紧。改好以后：

```bash
node web/scripts/phone-rules.test.mjs --write   # 重写基线，和改动一起提交
node web/scripts/phone-rules.test.mjs --list    # 列出现在每一处：规则、文件:行、写法
```

### 改样式不改样子：改前改后截图对比

收拾样式（删用不到的规则、把旧版本叠上去的补丁合回组件、换成统一尺寸）应当一个像素都不变。`scripts/web_shots.py --against <改前的构建>` 拿这一点验：同一个服务、同一份演示数据，页面的时钟钉在演示数据的时刻，每页按电脑 1440、窄电脑 1024、手机 390 和 402 四档宽度（`AGAINST_SIZES`，`--sizes desktop,narrow,phone,402x874` 只跑其中几档，可以分几个进程换 `--port` 并行跑），深色、浅色各开两次，各用一个新的浏览器上下文，一次用改前那份构建的前端文件，一次用 `--build` 这份（两边的页面文件都由脚本从各自的目录直接给，接口照旧走服务）；动画先定住（会结束的放完，转圈这类一直转的停在开头），浏览器关掉 LCD 字体抗锯齿（字在不在单独图层上都画成一样），再比整屏截图的每个像素（任一颜色通道差不超过 2/255 的不算：转圈的环、字的抗锯齿边每次画都会差一两级），和页面上每个元素（连同 `::before`、`::after`）的计算样式（严格相等；只有改后页面上才有的自定义属性不比，写在 `compare.json` 的 `added`：新加的令牌没人读就画不出东西，有人读就会体现在读它的属性上）。两边的 `index.html` 按改后那份的构建时刻给，改前那份不会被认成发版前没刷新的旧页面、多出“网页有新版本”的提示。一对不一样就换个先后顺序重拍，最多再拍两次（页面自己偶尔有一两帧不稳，比如字的抗锯齿、记忆画布当前选中的那条），每次都不一样才列出来、退出码 1；元素和每个元素的样式全一样、只有页面上的字不一样（时间、刚读到的列表）时，像素差算字变了、不算样式变了，写在 `compare.json` 的 `words`；`--out` 下留着两边的截图、不一样的那几页的差异图（变了的像素标红），`compare.json` 写着哪页、多少像素、哪些元素的哪些属性变了：

```bash
bash web/deploy/selfhost/build.sh /absolute/web-before && cp -r /absolute/web-before/dist-selfhost/client /absolute/before-client   # 改之前
bash web/deploy/selfhost/build.sh /absolute/web-before                                                                              # 改完，同一个目录再构建一次
/absolute/venv/bin/python -B scripts/web_shots.py --build /absolute/web-before --out /absolute/compare --against /absolute/before-client \
  --pages board,project,hall,topic,running,assist,memory,quota,rail,schedules,usage [--browser /absolute/headless_shell]
```

- 只比静止的页面：悬停、展开的菜单、拖动中的样子不在里面；改到这些的，另外截那个状态看。
- 计算样式比的是浏览器最后算出来的值，规则写法换了、值没变不算变化。改动只该删掉匹配不到任何元素的规则时，这一项也应当全一样。
- 要 Pillow（比像素）；页面和 `--pages` 的名字同上，另有 `running`（在做的话题）和 `projects`、`search`、`new`、`topics`（专项一览、搜索、新话题、话题列表）。样式表是全局的，收样式时把这些页都比一遍。

### 门面素材

README 顶部的横幅、工作流图，仓库的分享封面和 README 里的流程动图都从仓库里重新生成，只用演示数据：

```bash
python3 -B scripts/brand_svgs.py                                       # 标志、横幅、工作流图（中英 × 深浅）写进 docs/media/brand
python3 -B scripts/card_sketches.py --demo                             # 演示页 docs/demo/index.html；动图从它截
/absolute/venv/bin/python -B scripts/brand_assets.py panels --work /absolute/dir [--browser /absolute/headless_shell]
python3 -B scripts/brand_assets.py demo --out /absolute/covey/docs/media --work /absolute/dir [--font /absolute/NotoSansCJK-Regular.ttc]
/absolute/venv/bin/python -B scripts/brand_assets.py social --out /absolute/covey/docs/media [--browser /absolute/headless_shell]
```

- SVG 不手改：每张图的中英、深浅四份要一致，改 `scripts/brand_svgs.py` 里的字或颜色再生成。字是读者系统字体的 SVG 文本，不引用字体文件和外部资源，GitHub 用 `<img>` 显示它们。
- 动图四份：`docs/media/demo/flow-{zh,en}-{light,dark}.gif`。步骤标题条分中、英文（卡片内容保持中文，和产品一致），页面底色分浅色和深色（`#0d1117`），卡片面板带圆角和细边框，每份约 100 KB（上限 600 KB）。`panels` 要装了 Playwright 的 Python，把演示页的四个场景按 1 倍字号截成 624 px 宽的面板；`demo` 要 Pillow，把面板配上标题条合成 640×476 的 GIF。四步同一缩放比例，README 以 600 px 宽显示时卡片正文约 13 px；第 1、2 步是同一个场景（话题 T7 那一行原地出现），问题卡停留约 4.6 秒，全程约 12 秒。调色板取自全部场景，等你的橙色、停住的红色、有结果的绿色不会被压成一样。演示页或卡片样式变了，先重生成演示页，再重跑 `panels` 和 `demo`。
- 封面（1280×640，不到 1 MB）：左边字标和中英定位，右边一张完整的问题卡加半张答案卡，按钮不被盖住，缩到 600 px 宽仍看得出是卡片；由 `docs/media/screenshots/` 的卡片示意图拼成，重渲示意图后重新生成。
- 演示页的 `og:title`、`og:description`、`og:image`（`raw.githubusercontent.com` 上 `main` 的封面，绝对地址）和 `twitter:card` 在 `scripts/card_sketches.py` 的 `SHARE_META`；页面不引用外部脚本、样式、图片（`tests/test_demo_page.py` 核对），所以没有 favicon。手机上的宽度改后用 390 宽视口看 `scrollWidth` 不超过视口宽。
- 封面要在仓库的 Settings → Social preview 手动上传，README 不引用它。

### 支持包与后端契约

`tests/support/` 不会被发现为测试。常用的：

| 文件 | 用途 |
| --- | --- |
| `world.py` | 临时状态目录里的 app；删目录前停掉 app 的后台线程，有后台线程不停就让测试失败 |
| `records.py` | 临时状态目录；`write_topic`、`write_job`、`run_files` 经生产的写函数写 topic.json、任务记录和 runs/ 文件；`saved` 读回 |
| `butler.py` | 管家测试的共同 setUp（`ButlerCase`：开关、临时状态目录、话题上下文、写 main-thread/opened 记录）；只要开关时用 `switch_on` |
| `fake_lark.py` | 记录出站发送；`FakeCardKit` 替换 Messenger 查找的 CardKit 函数，记录每次请求，可逐次指定返回或失败 |
| `fake_backends.py` | 假后端（`RecordingBackend.declare` 声明能力）、`codex_server` |
| `backend_drivers.py` | `test_backend_contract` 的后端驱动；启用的扩展在它自己测试的 `support/<包名>_drivers.py` 里给 `DRIVERS`，由 `extension_drivers` 收进来 |
| `worker_seams.py` | 去掉 worker 一轮之外的附带工作 |
| `clock.py`、`processes.py`、`git.py`、`cards.py`、`sessions.py` | 不真等的时钟；`leftover_check()`（有后台线程或子进程活过模块就失败）；git 夹具；卡片断言；直接写会话标识 |
| `step_contract.py` | 每个 Harness 适配器都守的步骤生命周期（`check_step_lifecycle`），扩展子类化 `StepDriver` 跑同一套 |
| `form_transitions.py` | 测试期检查表单记录的状态变化（见下） |
| `memguard.py`、`proxy.py` | 内存看门狗的 `GuardCase`，代答的 `ProxyCase`（换上假的代答发送器 `fake_sender`，不靠扩展） |

- 核心测试不按名字引用扩展：测扩展自己行为的用例放在扩展仓；核心里要经扩展钩子才跑的用 `requires_hook`、`require_hook`（`support/__init__.py`），没有提供这个钩子的扩展时跳过。能用 mock 换上假钩子的就换上，带不带扩展都真跑：代答的几组测试经 `support/proxy.py` 的 `fake_sender` 拿发送器，发送器自己怎么发由它的扩展或插件测。`requires_extension`、`require_extension` 要写明包名，给扩展自己的测试用。
- `@slow`（`support/__init__.py`）只在 `BRIDGE_TESTS_SLOW=1` 时运行，`build` 总是带上。`tests/fixtures/` 是合成或脱敏的线上格式。
- `support/__init__.py` 装上 `form_transitions.install()`：covey 每写一次启动卡、换配置、回退的表单记录，都拿旧状态和新状态比对 `core/statuses.py` 的 `FORM_TRANSITIONS`，表外的变化让当时的用例失败。测试自己写的记录（调用栈里没有 covey 的帧）不查；子进程里的写入也不查。`BRIDGE_FORM_TRANSITIONS_LOG=<文件>` 把每次变化写成一行 JSON。
- 边界上的替身优先于按模块路径打补丁：任务记录写到 `records.state_dir` 再 `records.saved` 读回；CardKit 写用 `FakeCardKit`，不给 `cardkit_api` 打补丁。替身保留原函数签名，参数不对时测试失败。
- 断言整句界面文字时，从产品模块导入这句话的常量，不在测试里另抄一份；产品里还是行内字面量的，先提成模块常量。

`test_backend_contract` 对每个后端驱动（codex、claude、dsh、agy，扩展启用时再加扩展给的驱动）跑同一组投递不变量：保存的回复只重投一次、不重跑模型；部分结果带说明发出、会话保持封住；部分失败不清掉更新的会话指针；失败的一轮不授权、不发正文；重启后 outbox 只发已授权的回复。`HarnessContractTests`、`SharedResultGateTests` 用假后端检查接口和结果闸门。加后端时加一个驱动。完整链用例只替换模型、进程传输、外部发送等边界，模拟通过不等于真实 SDK、进程清理或飞书发送已通过。

### 任务进程协议与跨版本检查

新旧 release 的 Bridge 和任务进程只经 `runs/<任务键>/` 和任务记录交流（AGENTS.md 规则 10，协议见[排队与任务进程](architecture.md#排队与任务进程)）。两道检查：

- `test_run_dir_golden`：调用 `core/run_dir.py`，以及 `app/turns/runner_spawn.py`、`app/runner_ipc.py`、`app/turns/detached.py` 经它写的 handoff.json、runner.json、wake.json、`queued/`，固定时间和随机数，把文件名、JSON 键、权限、op 格式、消息格式和两侧的回执语义（补充、回答、点击、续接请求）和 `tests/golden/run_dir.json` 比。有意改协议时用 `GOLDEN_RUN_DIR=update python3 -B -m unittest discover -s tests -p test_run_dir_golden.py` 重新生成，看 diff，再跑跨版本检查。
- `scripts/cross_release.py`：改公共核心（锁、记录与状态、调度、投递、服务管理）或 runs/ 协议之前，对现网 release 跑一次（AGENTS.md 合并约定第 5 条）。它用 git archive 导出旧提交，真起进程跑交接、唤醒、补充回执、请求与回复、Bridge 重启后接管、done 与 exit、SIGTERM、SIGKILL、部署与回滚；组合是新 Bridge + 旧任务进程、旧 Bridge + 新任务进程和两个同版本基线。环境清空，HOME 和状态目录在输出目录里，飞书调用全换成记录，非回环连接一律拒绝。新版本是本检出的工作区（含未提交的改动）。

```bash
python3 -B scripts/cross_release.py run --old <现网 release 的提交> --out /absolute/runs/cross-<提交> --jobs 6
python3 -B scripts/cross_release.py compare /absolute/runs/cross-<提交>   # 末行 all equal，退出码 0
```

- 输出目录必须给出，不能在本检出、`$HOME` 或 `/tmp` 里；非空目录只接受这个脚本先前写过的（有它的 `meta.json`）。
- `compare` 列出每个跨版本组合和同版本基线的差异，以及每次运行实际用的 release；缺结果、结果不是这次跑的、一对也没比成，都不算 all equal。时间、进程号、op id 归一化，timing 行和后台线程间先后不比。
- 有差异时先看 `base-new vs base-old`：两个 release 本来就不同的地方，跨版本组合也会出现。
- 多设备（[架构：设备](architecture.md#设备多设备默认关)）有两个只给它的场景。`devices-empty-new`：新 release 开着 `COVEY_DEVICES=1`、`devices.json` 里没有设备，把每个变体再跑一遍，要同 `base-new`、`base-old` 一样（开关开着但没有设备，行为同关着）。`device-rollback`（变体 `device_rollback`、`device_rollback_on`）：新 Bridge 建一个设备话题（`topic.json` 存 `gpu1:/home/user/proj`），旧 Bridge 和旧任务进程收到该话题的下一条消息；这一轮必须被拒绝（任务进程里没有 `backend.run`、记录是 `failed`），`compare` 打印旧 release 的说法，在本机跑了就退出 1。后一个变体是旧进程仍带着 `COVEY_DEVICES=1` 和同一份 `devices.json`。
- 本机运行锁和[本机实时通道](runtime-locks.md#本机实时通道)有一组 `lr-` 场景：每个进程都设 `COVEY_LOCK_ROOT`（`/dev/shm` 下这次运行自己的私有目录，跑完删掉），`lr-live-` 的再设 `COVEY_LIVE_CHANNEL=1`。锁根把 `runner.lock` 挪出运行目录，所以它们只和设了锁根、没开通道的 `lr-base-old`、`lr-base-new` 比：`lr-live-new` 和新 Bridge 旧任务进程、旧 Bridge 新任务进程、部署、回滚四种混搭都要和两个基线一样（通道不改变任何看得见的结果）；“live channel” 开头的日志行和 timing 行一样不比。

### 网页工作台的测试

网页源码在 `web/`（[网页工作台](web.md)，部署见 `web/README.md`），要 Node 22 及以上。命令（`npm ci`、`npm run lint`、`test:` 开头的各组单测、两种部署的构建）在 `web/README.md` 的「本地开发和检查」。

- 单测用 `node --test`，不连飞书、不连部署平台。`test:selfhost-tls`、`test:selfhost-api` 会先构建自托管服务端，后者再起真服务，走完密钥、登录、会话和公网 HTTPS。
- 一键部署脚本有自己的测试（假的 `lark-cli` 和本机 git 仓库），命令也在 `web/README.md`。
- 数据契约两头对着：Covey 一侧是 `core/web_sync.py`，网页一侧是 `web/shared/`；改了契约（字段、操作、版本）两边一起改，并更新 [网页工作台 · 版本一览](web.md#版本一览)。`look.json` 由 `scripts/export_look.py` 导出，词和颜色变了要重新导出。
- CI（`.github/workflows/ci.yml` 的 `web` 任务）在 `web/` 里跑 `npm ci`、`lint`、全部 `test:*`、`web/scripts/gen-look.mjs` 的 `--check`、一键部署脚本的测试（`npm run check:deploy`），以及两种部署的构建（一键部署的应用 `npm run build:hosted`、自托管 `npm run build:selfhost`）。改了网页，交卷前本地照样把 `lint`、相关的 `test:*` 和两种构建跑过。

### 静态检查

- `pyflakes covey bin tests scripts extensions`：只允许 2 条有意的未使用导入，都在扩展里：它的后端模块为兼容再导出的两个名字（扩展不在时没有这两条）。
- `bash -n scripts/*.sh`；装了 ruff 时加 `ruff check --select F821`。
- `python3 -B scripts/code_map.py --check`：[模块表](code-map.md)（`docs/code-map.md`）和各模块 docstring 一致。加、删、搬模块或改了 docstring 首句后跑 `--write`（`test_structure` 的 `CodeMapTest` 也查）。
- 文档引用：`test_structure.DocReferenceTest`（改了 Markdown 就跑），检查 `AGENTS.md`、`README.md` 和 `docs/*.md`（不含 `docs/history/`）。反引号里的仓库路径（代码地图里相对 `covey/` 的也算）和相对链接（含 `#标题`）必须存在；有意不在仓库里的路径列在 `DOC_UNTRACKED_PATHS`。代码里找不到的反引号名字只打印，外来的名字列在 `DOC_EXTERNAL_NAMES`。
- 名词：`test_glossary` 检查[名词表](glossary.md)里“不再用”的词不出现在四处：卡片金样里所有样本的文字、管家和负责人的规则全文（含唤醒说明和交给话题的说明）、两者看到的全部工具说明，以及 `covey/` 里所有字符串字面量（不含注释和 docstring）。必须保留旧词的字面量（如认旧记录的写法）列在测试的 `ALLOWED`，写明原因。
- 环境变量与选项：`test_structure.InventoryTest` 核对代码读的环境变量、命令行选项和 [configuration.md 的一览表](configuration.md#环境变量与选项一览)。

### 隐私检查

`python3 -B scripts/privacy_check.py [路径…]` 扫公开前不该出现的个人和公司信息，有命中退出码 1，输出 `文件:行: 规则`。不给路径时扫核心集合（`covey bin scripts docs tests skills README.md AGENTS.md pyproject.toml`），不扫 `extensions/`、`docs/history/`、`tests/test_map.json`。

- 通用规则在脚本里：飞书 open_id、union_id、chat_id、消息 id、App ID（`cli_` 开头）的实值形状，私网和内网 IP，真实邮箱（`example.com` 等占位除外，`git@host` 的 SSH 地址不算），令牌形状，`/mnt/bn`、`/opt/tiger`、`/home/<人名>` 这类路径。<!-- privacy: allow 规则说明里列出被查的路径名 -->
- 公司域名和内部名词的清单不进核心：`COVEY_PRIVACY_DENYLIST` 指向清单文件（每行一个词，不分大小写、按单词边界匹配；`词 | skip=tests/` 表示这些路径前缀下不查），公司扩展里放着一份 `privacy-denylist.txt`。没设置时只跑通用规则。
- 豁免：同一行写 `privacy: allow <原因>`；整个文件免查内部名词在单独一行注释里写 `privacy: allow-file <原因>`（通用规则照查；正文里提到这个写法不算）。原因必须写。
- 用法：`COVEY_PRIVACY_DENYLIST=/absolute/path/to/privacy-denylist.txt python3 -B scripts/privacy_check.py` 应当干净；`tests/test_privacy_check.py` 在清单存在时对核心集合跑一遍。
- 只查一条分支：`--since <提交>` 只扫相对它和 `HEAD` 的分叉点改过或新加（含未提交）、仍在核心集合里的文件，几秒就完，`main` 上别处的旧命中不算这条分支的。批量合入交卷时按 `git config covey.privacy-denylist /absolute/path/to/privacy-denylist.txt`（存在克隆共用的 `.git/config` 里，各 worktree 都生效；`COVEY_PRIVACY_DENYLIST` 优先）跑它；指向的文件不存在时交卷直接报错，`git config --unset covey.privacy-denylist` 关掉。

### 耗时与偶发

- 规模在 130 个测试模块上下；8 个并行时 `build` 约 45 秒（机器负载高时到 70 秒），逐个串行约 140 秒。在 NAS 上约慢 4 倍。
- 默认档跳过 `test_claude` 的慢速档。其余跳过取决于机器：要扩展自己的 SDK、显式开启的 Claude CLI 契约、无特权 PID namespace 或开发机身份的用例。
- 子进程导入时读 NFS 上的 `.py` 可能卡在 D 状态（约 10 秒的整数倍），所以新起子进程的用例用宽的等待上限（`CHILD_DEADLINE`），模块耗时偶尔多出 10–30 秒是正常的。
- 在 Harness 的 shell 里跑测试时，`tests/support` 先把 PATH 里 Covey 的垫片目录（`<数据根>/bin`，git、rg、find 都是 shell 脚本）去掉，测试用系统自己的工具，和 CI 一样；不然每次 git 都要先从数据根的盘上起一个 sh，盘慢时一个模块能多出几百秒。`support/git.py` 的 `run_git` 限 120 秒，卡住的一次调用尽快失败、交给模块重跑。
- 单个模块超过 600 秒（`test_map.py` 的 `MODULE_TIMEOUT`）算超时：一个类占了模块大半时间的，拆成自己的模块并行跑（如 `test_deploy_extensions` 从 `test_tooling_scripts` 拆出，共用夹具放 `tests/support/deploy.py`）。
- 已知偶发：`test_claude.ClaudeLiveQuestionDeliveryTests` 在同机并发跑多个全量时失败；`test_native_questions` 在并行下偶尔卡约 185 秒（NFSv4.1 委托等待）。单独重跑确认，`flaky` 看历史。

### GitHub 上的 CI

`.github/workflows/ci.yml` 在推 `main` 和 PR 时运行两类任务：Python 侧用 Python 3.10、3.11、3.12、3.13 矩阵各跑一遍静态检查、隐私检查、文档链接、`scripts/code_taste_check.py --strict`（按校验过的真实 base commit 做增量比对）和 `run --full`；前端 `web` 任务用 Node 22 跑 `npm ci`、`npm run lint`、全部 `test:*`、`gen-look.mjs --check`、`npm run check:deploy` 及托管/自托管两种构建。

- 时区设成 `Asia/Shanghai`，和跑 Covey 的机器一样；测试里写死的日期、时刻按 UTC+8 写。新测试仍别依赖机器时区：代码按固定 +08:00 算的（如早晚汇总的时刻）就用同一个时区算期望值，按本机时间算的就在测试里固定 `TZ`。
- 测试里的时间串按线上写法 `+08:00` 带冒号；`%z` 写出的 `+0800` 在 3.10 的 `fromisoformat` 上读不出。
- CI 不装公司扩展，整模块 `require_hook(...)` 的测试（要扩展提供钩子）在那里收不到用例；`test_map.py` 比对用例清单时不算这些模块，开着扩展 `build` 出的地图在 CI 上也不算过期。
- CI 除了 pyflakes 什么包都不装（核心不依赖第三方包）。测试和核心代码在模块加载时只导入标准库和本仓库的模块；可选的包（Pillow、lark-oapi、Playwright）放进 `try … except ImportError` 或用到它的函数里，要它的用例用 `unittest.skipUnless` 跳过，这样没装它的机器上用例数不变。`test_structure` 的 `StandardLibraryTest` 查这一条。本机想看 CI 收到的用例，用 `COVEY_EXTENSIONS='' python3 -S`（不加载第三方包）跑。
- 某个测试模块在这台机器上导入不了时，`run` 先指出它和导入错误，再照常跑（它算一个错误），不说地图过期；`build` 拒绝写地图。
- 全量有失败时，`scripts/ci_retry_modules.py` 从台账（`/var/lib/covey-ci/`，`test_map.py` 不在 `$HOME` 和临时目录下记台账，GitHub 的 `runner.temp` 在 `$HOME` 下）最后一行取失败的模块（最多 4 个，台账要列全每个失败），再跑一次，第二次还失败才算 CI 失败；第一次的失败留在日志里，并有一条 warning。
- 连着推时，后一次推送取消前一次还没跑完的运行（`concurrency`），被取消的运行不发失败邮件。

## 真实环境验证

- 跨 Harness 场景矩阵分四层，同一份格对每个 Harness 一样问，做不到的格登记缺口和原因（成立了测试就失败，提醒删掉）：
  - 第 1、2 层 `tests/test_harness_scenarios.py`，默认跑：纯函数和配置，以及真实后端接 `tests/fixtures/harness` 的假 CLI。每格是一个 `check_*` 函数，扩展的 Harness 在扩展自己的测试里用自己的缺口和 `Column` 问同一份。
  - 第 3 层 `tests/test_harness_real_cli.py`，`BRIDGE_C8_REAL_CLI=1` 才跑：本机真实 CLI 接本地脚本化模型，不花模型费。Claude Code 和 dsh 接 Anthropic Messages，Codex 接 Responses，Antigravity 经 `AGY_LLM_GATEWAY_URL` 接 Gemini，各自用独立的配置目录或 HOME。每个 CLI 核对三件事：受限轮真的拒写、续接真的续上、停止时命令连进程组一起退出。升级任一 CLI 后跑一次。
  - 第 4 层 `tests/test_harness_smoke.py`，`BRIDGE_REAL_MODEL_SMOKE=1` 才跑：本机装好、登录了的 Harness 用自己目录里最轻的模型跑最短 6 条（新会话、续接、中途停止、只读拒写、补充、原生提问），会花少量模型额度。`BRIDGE_REAL_MODEL_SMOKE_OUT` 写报告（每个 Harness 的状态、CLI 版本、模型、实际用的 token）。前 4 条失败算失败，补充和原生提问是模型没照做时只记警告。
- 常驻浏览器 `tests/test_browser_live.py`：本机有装了 Playwright 的 Python 和它下载的浏览器时，起真的无头 Chromium 对本地测试页跑（多步操作、改数据前确认、用户接管、几个话题并排、登录资料锁、Chromium 被杀、画面帧），约 40 秒。`test_map.py` 的子进程清掉了数据根的环境变量，找不到 Playwright 会整个跳过；改了 `service/browser_host.py` 或 `core/browser_drive.py` 后，在带数据根的 shell 里 `cd tests && python3 -B -m unittest test_browser_live` 跑一次。
  - 网页签两档（直连实时通道、看进度）和请人接手提醒的整套真浏览器验证在 `scripts/browser_live_check.py`（`WebTabTest` 调它，约 90 秒）：临时数据根里起服务、本机起测试站点和验证页（`scripts/browser_live_page.html`），另开一个无头浏览器当网页签逐项跑，结果写成 JSON（`--out`）。改了 `service/browser_live.py`、`app/web/web_browser.py`、`app/turns/browser_waits.py` 或验证页时直接跑一次：`python3 -B scripts/browser_live_check.py --out /absolute/results.json`。
- Claude CLI 契约：`CLAUDE_BRIDGE_REAL_CLI=1 python3 -B -m unittest discover -s tests -p test_claude.py -k InstalledClaudeContractTests`，本机 `claude` 连本地模拟接口，配置隔离。升级 Claude Code 后跑一次。
- ACP agent（`backends/acp/`）：接一个新 agent 或升级它之后，在 `harnesses.json` 配好 `acp_agents`，用后端（`AcpBackend.run`）或 Bridge 的任务路径（`BridgeApp.process_reply_job`）各跑三件事：开话题回一句固定文字、续接问上一句（要答得出；答不出说明 `session/load` 没接上，执行过程里会有“续接失败”或“不支持续接”的说明）、一条跑得久的命令跑到一半点停止（要在几秒内以已停止收尾，进程组里不留 agent 和命令）。测试里的替身是 `tests/fixtures/harness/acp_agent.py`。按 Cursor CLI 2026.11.19 验证过。
- 扩展自己的 `--check-runtime`（有的话）：解释器、固定 revision、关键接口；不加载模型。
- 交接摘要（Codex，`backends/codex/handoff.py`）：升级 `codex` 后，在单独的 `CODEX_HOME`（只链登录和 `config.toml`）里用后端跑一轮带 shell 调用的小任务，再对这个会话调后端的 `handoff_summary`：要写出摘要；提示词让它执行命令时没有工具执行、不生成文件；超时和停止几秒内返回空；源会话文件、会话目录和 Codex 的状态库（`state_5.sqlite` 的 threads、`thread_history_1.sqlite`）都不变，没有残留目录和进程。`codex features list` 里要还有 `backends/codex/handoff.py` 的 `FLAGS` 关掉的每个功能（它不认识的键会忽略）。
- 部署或重启后在 Bridge 的实际环境里发一次无副作用的真实模型请求（[健康诊断](troubleshooting.md#健康诊断)），终端里成功不能代替。

## 飞书客户端验收

卡片表单、按钮回调和渲染只有真实客户端能证明（[卡片的客户端限制](cards.md#卡片的客户端限制)）。改了卡片结构、表单、按钮或回调就要做：

1. 在专门的验收群里开新话题（不在机器人的主私聊里）、选小工作区，由本人或授权的自动化操作。确认部署已生效（`covey_service.py status` 的进程身份已换）再开新任务，旧任务进程按旧代码响应（[部署新版本](deploy.md#部署新版本)）。
2. 卡片文字、按钮名和提示和代码里的字符串逐字一致。
3. 每次点击在 `bridge.log`（转发的还有 `runs/<任务键>/runner.log`）里有一行 `card action kind=<按钮类型> message=<消息 ID 末 10 位> event=<事件 ID 末 10 位> outcome=<结果> elapsed_ms=<耗时>`。提交回答（原任务已结束）后还有一行 `card follow-up kind=bridge_question …`。行数少于点击数：点击没到（[排障](troubleshooting.md)）；outcome 不是 `handled`、`forwarded`、`workspace_manager`、`launch_option`、`directory`：被拒绝，按 outcome 查（[事件、执行过程与卡片](cards.md)），旧卡上预期 `retired` 或 `retired_harness`。
4. 对照记录：任务的 `status`、`execution_status`、`delivery_ok`，问题的 `status`、`delivery_state`，补充的 `status`。

场景：快速双击只入队一次、换配置或选目录后开始、续接、补充回执只前进、多题表单、重投不重跑模型、停止、翻页、机器人重启后卡片接着刷新（日志 `adopted task runner`）；每个 Harness 在独立工作区跑同一组，覆盖运行中的阻塞提问。计时和任务记录的 `timings`、`latency_ms` 对齐（[执行指标口径](architecture.md#执行指标口径)），只报观察到的区间。

### 飞书网页端的验收工具

在网页飞书上看卡片、点按钮的验收工具，用用户在代答里登录过的网页端 profile（`<state>/proxy/web`，只由下面的浏览器服务打开，别的工具要用先复制一份）；代答发送本身不经过它。

### 网页端

代答发送不经网页端。`feishu/web_client.py` 只剩验收页面要用的：打开会话列表（`open_messenger`，设备未授权时报 `UNAUTHORIZED`）、按名称找会话（`find_chat`、`openers`，至多 `CANDIDATES` 个同名的）、`header`、`clear`、`reset`、`launch`。`core/proxy.py` 的 `LAUNCH_FAILED` 等旧原因文字仍留着，给旧批次用；`settings.json` 的 `web_python`、`web_home` 照样能读。

### 浏览器服务

`feishu/web_service.py`：常驻进程（`bin/covey_feishu_web.py serve --home <state>/proxy/web`，用装了 Playwright 的解释器起），是网页端登录 profile 唯一的打开者，只给验收页面用。Bridge 不起、不认领它；验收客户端用 `--start` 起。

- 单实例锁 `service.lock`，本机 socket `web.sock`（0600，目录 0700），日志 `service.log`。连续 `IDLE_SECONDS`（30 分钟，`--idle` 可改）没有命令就退出。
- 每条命令一行 JSON，回答最后一行 `"done": true`：`ping`（随时立即回）、`stop` 和 `accept_*`；其余命令按到达顺序一条条跑。旧的 `send`、`login`、`status` 一律 `refused`。
- **停靠**（`park`，`accept_close` 时）：换成新标签页加载会话列表，免得打开的会话把对方消息标成已读；列表 `STUCK_SECONDS` 不出来就 `reset` 再试，还不行停到 `PARK`。`accept_open` 遇到还在加载的停靠页先等（`WARM_SECONDS`）。
- **验收页面**：`bin/covey_feishu_web.py accept open|post|text|click|fill|scroll|shot|close --home <state>/proxy/web [--title …] [--text …] [--at 名字] [--dy 像素] [--out PNG] [--start PYTHON]`（或 `web_service.accept`），一行 JSON 结果。`click`、`fill` 作用在最后 `NEWEST_ROWS` 行里最新的那张卡，主列表没有时用右侧打开的话题面板。`open`、`post`、`click`、`fill`、`scroll` 先核对会话标题在 `accept_chats()` 里（`COVEY_ACCEPT_CHATS` 逗号分隔的会话标题），不在就拒绝；没设这个变量时一律拒绝。只把专门用来验收的群和测试机器人的私聊写进去：打开会话会把消息标成用户已读。

## 发布记录要求

- **实跑结果**：命令、项数、跳过及原因、失败项；全部实跑通过才能写全部通过。
- **基线失败**：如实列出，写明改动前的主干是否同样失败、和改动是否有关。
- **分类**：本地模拟、真实接口、真实客户端分开写。
- **客户端待验**：改了卡片、表单、按钮或回调而没在真实客户端点过的，标“客户端待验”并写场景。
- **部署证据**：部署前 `restart_blockers` 为空，Bridge 进程身份变了，仍在运行的任务进程和 release（`runs/*/runner.json`），Session 文件和原生会话目录不变。
- **独立验收**：整机重启、真实八小时长任务、各模型账号的可用性单独验收；没做就写没做。

部署记录和验收数据写在自己的数据根，不进仓库。
