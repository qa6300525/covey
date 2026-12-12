# 云文件系统上的本机运行锁

`COVEY_LOCK_ROOT` 把互斥锁文件显式移到本机的运行目录。所有记录、会话所有权、保存的回复、配置、日志和轮换后的日志都留在原来的持久路径。没有自动回退：不设这个变量时，Bridge 照旧对原文件用 `flock`，锁不受支持的错误也照旧抛出。

这个模式只支持**一台写入主机，上面可以有多个协作的进程**，不是分布式锁。所有碰同一份持久状态的进程都必须在这台主机上运行，看到同一个运行文件系统和同样的规范云路径，并使用完全相同的设置。各自挂载私有 `/dev/shm` 的不同容器之间不互斥；解析到不同路径的挂载别名之间也不互斥。

## 配置

在 Linux 写入主机上，用内存文件系统里只属于本用户的目录：

```bash
export COVEY_LOCK_ROOT="/dev/shm/lark-bridge-locks-$(id -u)"
```

- Bridge 以权限 `0700` 创建最后一级目录，它的上级目录必须已经存在。已有目录必须属于当前有效用户，权限正好是 `0700`。
- 运行文件必须是普通文件、只有一个硬链接、属于该用户、权限 `0600`。
- 运行目录路径或锁文件里有符号链接、上级目录可被他人写入、相对路径、空值，都拒绝。`/dev/shm` 这类带 sticky 位的共享上级目录允许。
- 设置无效时绝不回退到云上的锁。运维要自己选一个本机、`flock` 可用的内存文件系统；代码不会从目录名推断持久性或文件系统是否支持。

Manager、服务注册和管理命令、Bridge、任务进程、网页服务和后端进程都要用同一个值。Manager 的服务清单本来就会保留这个不含凭据的 `COVEY_*` 设置，Bridge 和它的任务进程从清单拿到它；Manager 自己在启动时也用清单里的（`service/manager.py` 的 `adopt_service_lock_root`：systemd、cron 或开机钩子拉起的 Manager 本来不带这个变量），它自己的值和清单不同、几份清单不一致或目录用不了时照旧用自己的，在 `manager.log` 记一行 `manager keeps its own lock directory`；管理命令（`covey_service.py` 的 `set`、`unset`、`start`、`stop`、`restart`、`launch`，`covey_plugins.py enable|disable`）在终端没设时从服务清单读（`service/manager.py` 的 `adopt_lock_root`），并带给它顺手拉起的 Manager。终端设的值和清单不同、或服务根下几份清单不一致时它们拒绝：`config.lock` 是整个服务根共用的，两个锁目录等于没有互斥。终端里直接跑的 `covey repo`、`covey history`、`covey memory`、`covey_workspaces.py`、`covey_feishu_web.py` 也一样（`core/lock_root.py` 的 `adopt_for_command`）；在服务起的进程里（有 `COVEY_MANAGED`）它们不读清单，用服务给的环境。

话题里跑的 `covey repo`（建话题的 worktree 和只读 worktree、记 `runs/<任务键>/repos.json`）、`covey history` 建索引，以及换主目录、设备回收这几把锁也都经 `core/file_lock.py`，同样落在这个目录：它们从任务进程继承这个变量，Codex 的 `workspace-write` 沙箱把它列进可写目录（`backends/codex/appserver.py` 的 `lock_roots`）。在 Harness 的沙箱里（Codex 的 `read-only`、`workspace-write` 都用用户命名空间），这个目录的上级目录看不出属主（显示成 nobody），`core/file_lock.py` 拒绝它：`covey repo` 和建历史索引说“本机运行锁目录在这里打不开”，要在不带沙箱的轮里做（Codex 默认的 `danger-full-access` 不受影响）。Antigravity 管家的工具预算钩子（`backends/agy/budget_hook.py`，只用标准库）锁不了这个模块，由 `backends/agy/home.py` 在预算状态里写上计数在这个目录里的锁文件（`core/file_lock.py` 的 `runtime_path`），钩子锁它。没设这个变量、文件系统又不支持 `flock` 时，`covey repo use` 和建历史索引直接说要设它，不再抛 `Errno 38` 的堆栈或说成“另一个历史索引正在建”。部署锁 `<服务根>/deploy.lock` 仍在原文件上加锁（`scripts/deploy_bridge.sh` 和 `service/manager.py` 的 `deploy_lock` 共用），服务根所在的文件系统要支持 `flock`。`tests/test_runtime_locks.py` 的 `test_every_flock_locks_a_file_from_file_lock` 核对包里每处 `fcntl.flock` 都锁 `core/file_lock.py` 打开的文件，例外逐个写明原因；新加的锁照这个写法。

上述任一进程在运行时，不要改这个变量，也不要替换目录。在云上锁和运行锁之间切换前，先停下并排空所有写入方，包括旧 release 的任务进程：新旧两种锁模式混用时互不排斥。步骤见下面的[切换锁目录](#切换锁目录)。

锁文件名是原锁路径规范化后的 SHA-256 加 `.lock`。映射覆盖记录和卡片的旁路锁文件、会话状态、原生会话守卫、保存的结果、任务进程的运行锁（`runs/<任务键>/runner.lock`，见[排队与任务进程](architecture.md#排队与任务进程)）、Manager 配置、日志轮换、飞书网页服务，以及扩展后端的会话租约（见扩展自己的 README 里讲运行锁模式下诊断的一节）。日志轮换只移走互斥锁，复制和截断仍作用在原日志的 inode 上。

持有锁的最后一个描述符关闭时，内核释放这把锁，进程退出或被 SIGKILL 也一样。锁文件保持为空并被复用，没有常驻的打开描述符登记表。在线维护从不删除运行锁（运行锁模式下也不删旧的旁路锁文件，每日维护的锁文件规则也不去扫它们），因为等待者可能还拿着旧 inode：`flock` 不更新锁文件的修改时间，天天在用的锁看上去也像一周没动过；在维护查完 `/proc` 之后才打开、在删除之后才加上锁的进程，锁住的是已删掉的文件，下一个进程新建文件再加锁，两边同时“持锁”。**不要运行在线清理锁文件的程序。** 空文件会一直累积到重启；只有所有写入方都停下后才能手工删除。重启后目录和锁会重建，不丢持久记录。

扩展提供的托管方式的开机注册写在扩展自己的 README（讲开机托管的一节）。

## 切换锁目录

打开、关闭或换掉 `COVEY_LOCK_ROOT` 都按这个顺序做；不要在 Covey 自己的任务里做（那个任务进程本身就是旧模式的写入方）。部署工具不切换它：`scripts/deploy_bridge.sh` 的预检见终端和清单不一致就拦下（`env_missing`、`env_extra`、`env_value_diff`），扩展的 `./install upgrade` 照清单部署、丢掉终端里的值。

1. **只有一台写入主机**：碰这份状态的进程都在这台机器上，看到同一个 `/dev/shm`（同一挂载命名空间）。
2. **停服务**：`covey_service.py stop --state-dir "$STATE_DIR"`。Bridge 停下，任务进程照旧跑到结束；停服期间没人收消息和点击。
3. **等排空**：`pgrep -af covey_runner.py` 里没有这个状态目录的任务进程（数据根有别名时两个名字都看）；卡在内核里（`ps` 状态 `D`）的要等它出来再结束。
4. **改清单**：`covey_service.py set --state-dir "$STATE_DIR" COVEY_LOCK_ROOT=/dev/shm/lark-bridge-locks-$(id -u)`（关掉用 `unset … COVEY_LOCK_ROOT`）。它只在服务停着、Bridge 不在、没有进程的命令行参数落在这个状态目录里时才改，先在新目录里打开一次 `config.lock` 校验，改完服务仍是停着的（`service/manager.py` 的 `lock_root_refusals`）；服务在跑时拒绝。
5. **换 Manager**：结束 `manager.json` 记录的 Manager，让开机托管或下一条管理命令重新拉起，新的 Manager 启动时用清单里的值。开机命令自己写着这个变量的（扩展的开机托管在安装时终端设了它）要先重装开机配置，否则新 Manager 仍用开机命令里的值。
6. **启动**：`covey_service.py start --state-dir "$STATE_DIR"`。
7. **验证**：`covey_doctor.py --json` 里这个服务的 `locks` 写着这个目录、`lock_fs` 是内存文件系统、`lock_dir` 是 `private`；Bridge 和新任务进程的 `/proc/<pid>/environ` 里有这个变量；锁目录属于本用户、权限 `0700`；`/proc/locks` 里这些进程的 `FLOCK` 落在内存文件系统的设备上，状态目录所在设备上只剩 `deploy.lock`。

回滚是同样的七步，第 4 步用 `unset`。

`scripts/lock_root_switch.py` 把第 2 到 7 步做成一条命令，全程持有 `<服务根>/deploy.lock`（有部署在跑就先等它）：Bridge 正在写每日备份时先等它写完（`--backup-wait-minutes`，不算在排空里，切完报告上次备份的时间），再停服、排空（`--drain-minutes`，默认 30 分钟；到点按进程组停掉剩下的，任务进程收到 SIGTERM 是中断，重启后标“中断”；`--on-timeout abort` 改成放弃并重新启动），父进程已不在、窗口前就在的游离进程立即停掉，再改清单、换 Manager、启动、按第 7 步验证；改了清单之后任何一步失败都按同样的步骤改回原来的值再启动。停掉的进程（任务号、话题号）和每一步记在 `<数据根>/deploy-runs/<时间>-lock-root/result.json`。从 Covey 的话题里起时加 `--detach`：它在自己的会话里接着跑，先等起它的那个任务进程结束（那个任务进程也写这份状态）。

```bash
python3 -B scripts/lock_root_switch.py --root "$SERVICE_ROOT" --state-dir "$STATE_DIR" --to /dev/shm/lark-bridge-locks-$(id -u) --dry-run
python3 -B scripts/lock_root_switch.py --root "$SERVICE_ROOT" --state-dir "$STATE_DIR" --to /dev/shm/lark-bridge-locks-$(id -u) [--detach]
python3 -B scripts/lock_root_switch.py --root "$SERVICE_ROOT" --state-dir "$STATE_DIR" --off      # 回到原文件上的锁
```

它用服务清单里命令所在的 release 的代码（`--release` 另指），前置检查要求服务、Bridge、Manager 和开机配置的 release 都认清单里的锁目录，不满足时什么都不改。

## 本机实时通道

配了 `COVEY_LOCK_ROOT`（本机运行锁）时，本机实时通道自动启用、无需单独开关：任务进程每把一条记录写进状态目录，就立刻经锁根里的 socket 把刚写的内容交给 Bridge 的内存；网页工作台、看板、手上的事、管家工具从内存读，不再从网络盘读回来。前提和本机运行锁一样：一台写入主机，Bridge 和它的任务进程在同一台机器上、用同一个锁根。没设 `COVEY_LOCK_ROOT` 时通道不启。

- **socket**：`<锁根>/live-<状态目录的 key>.sock`（key 是状态目录真实路径 SHA-256 的前 24 位，同 `core/process.py` 的 `service_key`），`SOCK_DGRAM`，0600，只有 Bridge 建；锁根照本机运行锁的规则校验。Bridge 正常退出时删掉，崩溃留下的由下一个 Bridge 起步时替换。
- **发什么**（`core/live_channel.py`）：`jobs/`、`questions/`、`held-notes/` 每次写盘后的整条记录；执行过程追加的那一行（带字节偏移）；检查点变了以后的内容；任务进程交卷（`done.json`）、退出（`exit.json`）和有请求时的信号；任务进程起步和 Bridge 重启后的问好。每条在写盘成功之后才发。
- **盘仍是准源**：写照旧在记录锁里读盘、合并、写盘；Bridge 内存里的只给读用。消息丢了、晚了、被拒了，Bridge 照旧从盘上追上来（每个记录目录一条 `store-follow-*` 后台线程，每秒一次），只是慢一些。旧 release 的任务进程不发，新 release 的任务进程遇到不收的旧 Bridge 发不出去就丢，`runs/<任务键>/` 和记录的格式都不变。
- **先后**：任务记录和问题记录按记录里的 `revision` 比，没有的按写时取的本机单调时钟比；执行过程按字节偏移接，接不上就后台补读那一段。
- **网页和看板读的小文件**（`core/file_cache.py`）：通道开着时，网页同步的快看、触碰、重读三个线程和手上的事取数时读的小文件（网页配置 `page_url`，任何线程都算、而且一直留着；专项记录、代发草稿、`topic.json`、`history.jsonl`、话题要点、回看、协作、`main-thread/opened`、回带、模型菜单、代答设置等）以及它们所在文件夹的列举和 stat，第一次读盘以后都从内存给；全量那一遍只取已经留着的、自己读的不留，执行过程和检查点文件不留。`file-cache` 线程在背后 stat：快看每秒都读的每秒一次，其余每分钟一次，变了才重读或重列；留着列举的文件夹里的文件看列举里的 inode，不单独 stat。10 分钟没人读的放掉，总量超过 64 MiB 或 6000 个时最久没用的整条放掉；Bridge 自己写的（`atomic_write_bytes`）当场更新。诊断里 `bridge.live.files` 有记着的个数、字节、累计放掉数 `evicted`、上一轮耗时 `round_ms`。这几个线程以外照旧读盘；超过 2 MiB 的文件不留，照旧在用的地方读。
- **不等**：发送不阻塞（`MSG_DONTWAIT`）；Bridge 来不及收或正在重启时，每条记录只留最新一份，下一次发送时一起带上，任务进程收尾时最多再等 0.5 秒。
- **回退**：去掉 `COVEY_LOCK_ROOT` 回到文件锁时通道随之关闭；盘始终是准源。
