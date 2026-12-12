# formal：核心状态机的 Lean 模型

这里是 Covey 几个最容易出隐蔽边界问题的状态机的 Lean 4 模型。模型只描述代码里的决策规则，不验证源码本身；它和代码之间靠 `tests/test_formal_*.py`（网页那份靠 `web/scripts/formal-web-ops.test.mjs`）绑在一起。

| 模型 | 对应代码 | 证明了什么 | 怎么和代码对齐 |
| --- | --- | --- | --- |
| `CoveyFormal/Inbound.lean` | `covey/core/inbound_ledger.py` 的 `classify`、`committed_by_record`、`release_if_uncommitted`，以及 `covey/app/butler/butler.py` 的 `supplement` 里“先在标记写明话题、再送补充、送完马上记去向”的顺序 | 有提交记录（任务记录，或标记写明的那个话题下这条补充的送达记录）、有去向或已处理完的消息不会再被路由；只有没提交过、也没有活着的进程拿着时才接管标记；有提交记录的标记不会被 `release_if_uncommitted` 删掉 | 决策表逐格对拍；hypothesis 让两个进程按任意顺序投递、路由（每次路由可以走不同的路：补充或新一轮）、抛错、死掉、同 pid 重启，检查同一时刻最多一个在路由、副作用只做一次 |
| `CoveyFormal/Scheduler.lean` | `covey/core/scheduler.py` 的 `memory_eligible`、`dispatch_pass` | 一次派发不会让同一话题跑两个任务、不超过槽位、普通话题不占保留给管家和负责人的槽位；普通任务只在同话题没有更早的任务、没有排着的回答时开跑 | 2808 种排队情形逐个对拍；hypothesis 跑更长的队列检查同样几条规则 |
| `CoveyFormal/JobStatus.lean` | `covey/core/statuses.py` 的 `JOB_TRANSITIONS`、`merge_job_record` | 已结束的任务只会因安全守卫、投递失败后续接、投递修复改状态，且不会回到排队或运行中 | 转换表对拍；把五万多种晚到的写入逐个合并进各种任务记录，检查同样两条 |
| `CoveyFormal/WebOps.lean` | 网页 `web/client/src/data/opCore.ts` 的 `nextPhase`、`retainOp`、`overlayFresh`，和 `topicSeen.ts` 的 `seenCovers` | 网页发出的操作，Covey 给了结论（办好、拒收）以后，晚到、重复、乱序的回执都不再改它：拒收的不会再画上去，办好的不会画成“没发出去”；服务端只给一个结论时，不管消息怎么先后、来几遍，页面都停在它上面；对账时还没确认的操作 24 小时内、服务端没对上之前一直留着，办好的默认最多再留一分钟（题已关且话题仍在跑、等待回答轮次推回的答题气泡放宽到 10 分钟，同样受有界上限约束），留着的都还画着；已读意图盖不住新一轮、另一个任务的结果 | 转移表、最多三条消息的每种先后、三档时限前后一毫秒的去留、已读覆盖逐条对拍（`formal-web-ops.test.mjs`，只读这两个文件、不装 npm 包）；`op-core.test.mjs` 拿同一张表当参照，用 fast-check 随机排回执、发件箱那一行、新旧快照和时间，驱动真的 `pendingOps` 薄仓核对 |

另外两个文件：

- `CoveyFormal/Explore.lean`：几个模型共用的小规模穷举，从初始状态出发走遍有限步内能到的状态，找最短的违反不变式的路径。
- `Check.lean`：`lake build` 之外的两项检查。一是公理审计：库里每条定理和定义只依赖 Lean 的三个标准公理（`propext`、`Quot.sound`、`Classical.choice`），用了 `sorry`、自定义公理或 `native_decide` 都会点名失败；二是穷举结果：没有反例的那些仍然没有，已知的反例仍然找得到、步数不变（模型不再显出它本该显出的危险，也算失败）。

## 用法

工具链版本写在 `lean-toolchain`，只用 Lean 核心库，不依赖 Mathlib。先装 elan，它照 `lean-toolchain` 自动下载对应版本（装完约 3 GB）：

```bash
curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh | sh -s -- -y --default-toolchain none
```

日常只用一条命令，和 CI 做的一样：

```bash
python3 -B scripts/formal_check.py           # 编译全部证明、公理审计和穷举、核对导出的用例
python3 -B scripts/formal_check.py --write   # 改了模型之后：把导出的用例写进 tests/golden/formal/
```

它在 `formal/` 里依次跑 `lake build`、`lake env lean Check.lean`、`lake exe export`，导出的用例和 `tests/golden/formal/` 逐字节比较（`scheduler_dispatch.json` 在仓库里是 xz 压缩的，比较时先解压）。找不到 `lake` 时退出码 2。清空重建约 40 秒，检查和导出约 1 分钟（网络盘上；大半是读工具链的时间）。

证明里不留 `sorry`，不加自定义公理，不用 `native_decide`：`Check.lean` 会拦。

## CI

`.github/workflows/formal.yml`（Formal models）单独跑这套检查，不在普通 CI 里：只有改到 `formal/`、`tests/golden/formal/`、`tests/test_formal_*.py`、`tests/support/formal.py`、被建模的代码（核心的 `covey/core/inbound_ledger.py`、`scheduler.py`、`statuses.py`，网页的 `web/client/src/data/opCore.ts`、`topicSeen.ts`）、`web/scripts/formal-web-ops.test.mjs`、`scripts/formal_check.py` 或工作流本身时才触发，也可以在 Actions 页手动跑（workflow_dispatch）。

- 缓存两样：`~/.elan`（按 `lean-toolchain` 的版本）和 `formal/.lake`（按源文件，源文件变了从同版本工具链最近一次的构建接着编）。
- 步骤：装 elan → `scripts/formal_check.py --out formal-export` → 装 hypothesis 跑 `tests/test_formal_*.py` → 装 Node 22 跑 `web/scripts/formal-web-ops.test.mjs`（只读 `opCore.ts`、`topicSeen.ts`，它们只导入类型，不用 `npm ci`）。
- 失败时把模型导出的用例作为构建产物 `formal-export` 上传：本机没有 Lean 的人改了模型，可以推分支让 CI 编译，再下载这份替换 `tests/golden/formal/`（`scheduler_dispatch.json` 要用 `xz -9e` 压成 `.xz`）。

普通 CI 每个 PR 照样跑 `tests/test_formal_*.py`（约 3 秒）和网页全部 `test:*`（含 `test:formal-ops`、`test:opcore`），所以代码和导出用例的对拍一直有人看着；这个工作流多看的是模型本身：证明、公理和穷举。

## 日常同步

改到下面这些地方时，看一眼这一节。

| 改了什么 | 模型里对应的 |
| --- | --- |
| `core/inbound_ledger.py`：`classify`、`marker_row`、`committed_by_record`、`release_if_uncommitted`、`finish_claim`，或标记里认领判定读的字段（`completed`、`fate`、`in_flight`、`supplement_topic`） | `Inbound.lean` 的 `classify`、`St.recorded`、`release`、`steps` |
| `app/butler/butler.py` 的 `supplement`：在标记写明 `supplement_topic`、送补充、记去向这三步的先后 | `Inbound.lean` 的 `Config.named` 和 `Effect.keyed` |
| `core/scheduler.py`：`memory_eligible`、`dispatch_pass`、`room_for`、`topic_limit` | `Scheduler.lean` 的 `memoryEligible`、`room`、`topicLimit`、`dispatchLoop` |
| `core/statuses.py`：`JOB_TRANSITIONS`、`merge_job_record` | `JobStatus.lean` 的 `next`、`mergeStatus` |
| 网页 `data/opCore.ts`：`nextPhase`、`retainOp`、`overlayFresh`、`PENDING_OP_TTL_MS`、`DONE_HOLD_MS`、`ANSWER_RUNNING_HOLD_MS`；`data/topicSeen.ts` 的 `seenCovers` | `WebOps.lean` 的 `step`、`retain`、`fresh`、`ttl`、`hold`、`longHold`、`doneHold`、`covers` |

1. **先分清是不是改规则**：重构、改名、加日志、换实现但结果不变，不用动模型；跑 `tests/test_formal_*.py`（几秒）过了就行。
2. **有意改规则**：先改模型、`python3 -B scripts/formal_check.py` 过证明和穷举，再 `--write` 重导用例，最后改代码到 `tests/test_formal_*.py` 通过；模型、用例、代码放在同一个提交里。改动让某个已知反例消失了（比如修好了它），把 `Check.lean` 里对应那行的预期改成 `none`，并在下面“模型找到的、写进测试的结论”里写一句。
3. **没打算改规则，测试却失败了**：是代码改出了问题，照失败信息改代码，不要去改模型或用例迁就它。hypothesis 失败时会打印一串最短的步骤（`Falsifying example`），照着能在旧代码上重现。
4. **本机没有 Lean**：推分支或开 PR，让 Formal models 工作流编译和导出（见上面的 CI）；`tests/test_formal_*.py` 本身不需要 Lean。
5. **不手改 `tests/golden/formal/`**：它只由 `formal_check.py --write`（或 CI 的产物）生成。
6. 本机没装 hypothesis 时，状态机和随机序列那几个用例跳过，其余照跑；`pip install "hypothesis>=6.100"` 后全跑（CI 装了）。

## 模型找到的、写进测试的结论

- 入站消息，副作用不留记录：路由时如果副作用既没有和任务记录一起写下，也没有按消息 id 去重，路由抛错后 `release_if_uncommitted` 删掉标记，重试会把副作用再做一次（`tests/test_formal_inbound.py` 的 `ModelCounterexampleTest`）。所以每条路由都要么建任务记录，要么让副作用按消息 id 去重。
- 入站消息，两次路由走了不同的路（已修）：同一条消息第一次被管家当补充送进在跑的一轮，路由在记下去向之前抛错（或进程死掉），`release_if_uncommitted` 删掉标记；重试时那一轮刚好结束，这条消息就变成新的一轮，同样的话做了两遍。模型在 5 步内找到它，`test_message_races.py` 的 `RetriedSupplementTest` 在真实代码上重现过（多路并行开、关都会，开着时重试还可能落到另一个话题）。现在管家送补充前先在标记写明送往的话题，这条补充在那个话题的送达记录（没被拒）和任务记录一样算提交，认领时直接判重复、`release_if_uncommitted` 也不删；去向在送达后马上记，不等后面的暂扣处理。`Check.lean` 里保留了修之前的那条反例（`named := false`），确认模型仍然看得出这种危险。
- 任务状态：投递修复只把状态改回这一轮结束时的样子，不改回排队或运行中（`merge_job_record` 里的 `not in RUNNING`）。
- 网页发出的操作（已修）：以前发件流程、发件箱对账、旧发件接口各自直接写阶段。模型穷举 2 步就丢了 Covey 的结论：最短的一条是发件箱那一行先说办好、这页的 POST 回包才到，阶段从办好退回等回执；同样两步的还有发件箱先说了拒收、接着回执等满超时（或页面走开），阶段被改回“等 Covey 确认”，拒收的改名、置顶又画了上去，最长挂 24 小时；Covey 已经办好、这页的 POST 才报错时画成“没发出去”（再发一遍就重复了）。现在都只走 `opCore.nextPhase`，`send-op.test.mjs` 末尾三条和 `op-core.test.mjs` 的旧发件接口那条在旧代码上都失败。`Check.lean` 里保留了旧写法（`stepBefore`）的那条反例。
- 网页多标签页合并（已修，fast-check 找到）：存进 IndexedDB 时，本页同一槽位（同一话题的改名、置顶……）的两条操作会按先后互相挤掉，刷新后本页还在等回执的那条就没了；现在只拿掉库里别的标签页才有的同槽位旧操作。
