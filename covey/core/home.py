"""The deployment's home (主目录): where every topic starts, and where its outputs go (``<state>/home.json``).

The home is the service's ``--workdir``: one way to start, no second path (docs/configuration.md 主目录与常用路径); a
topic goes on in the one it started in (``of``, with the outputs template it started with, ``for_topic``). A
taken-over directory gets no file written into it; a home Covey made (``seed_home``: a new install's ``<数据根>/home``)
has a short AGENTS.md (and the same CLAUDE.md: Covey's standard part between two marks, then the user's own), the
rendered repo map, ``.ignore``, ``.skills``, ``tasks/`` with its README, and a mark (``SEED_MARK``) that says so;
``refresh`` (the Bridge's start, a re-run of ./install) brings the standard part to this release's and keeps the rest
(``sync_rules``). ``home.json`` holds the templates of a topic's run and session directories and
whether the Harness's cache variables point into the run directory; a taken-over home without one shows no outputs
directory (its own AGENTS.md says where outputs go). ``env`` is what every Harness process gets: ``COVEY_HOME``,
``COVEY_TOPIC``, ``COVEY_STATE`` and ``<数据根>/bin`` (where ``ensure_shim`` puts the ``covey`` command) first on
``PATH``. Next to it ``ensure_shim`` writes the search shims (``SEARCH_SHIMS``): ``rg``, ``find``, ``du`` ... that refuse a
recursive search of the whole home for every Harness (docs/harnesses.md 主目录搜索垫片).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from covey.core.paths import BIN_DIR, data_home
from covey.core.state import read_json, write_private_text

HOME_FILE = "home.json"
RUN_SCOPES = ("topic_day", "turn")
TEMPLATE_VARS = ("home", "date", "no", "slug", "topic8", "run")
SEED_MARK = ".covey-home"  # In a home Covey made (seed_home); a taken-over directory never gets one.
SHIM = "covey"  # <数据根>/bin/covey: ``covey repo …``, ``covey memory …``, ``covey device …`` and ``covey history …`` (ensure_shim).
SEARCH_SHIMS = ("rg", "find", "fd", "du", "tree", "grep", "ls")  # <数据根>/bin/<name>: the search shims (SEARCH_SHIM_TEXT).
SHIM_MARK = "Covey 的搜索垫片"  # In every search shim: ensure_shim never overwrites a file without it.
GIT_SHIM = "git"  # <数据根>/bin/git: 仓库出口检查's commit guard (GIT_SHIM_TEXT, core/git_guard.py).
GIT_SHIM_MARK = "Covey 的 git 垫片"  # In the git shim: ensure_shim never overwrites a ``git`` without it.
SLUG_CHARS = 24
# Each rule of working from the home, word for word, by key and by where it is said: ``agents`` its line in the home's
# AGENTS.md standard part (RULES), ``turn`` its line in each turn's home block of a topic that uses this machine and
# ``external`` of one that keeps off it (app/turns/home_turn.py RULES, DEVICE_RULE, OUTPUTS_LINE, EXTERNAL). Without the "- "
# of a list. The one place their words are written: change a rule here and both say it. A turn's lines are the prompt
# cache's prefix of every topic: changing one changes every topic's rules (and the standard part changes every home
# Covey made at its next refresh).
RULE_LINES = {
    "home": {"agents": "这是 Covey 的主目录：每个话题都从这里启动。常用的仓库、目录和设备在常用路径里（`repos.md`，Covey 生成，不要手改）。",
             "turn": "主目录：{}（本话题从这里启动，先遵守这里的 AGENTS.md）"},
    "map": {"turn": "常用路径：{}（要动的代码先在这里找仓库）"},
    "sessions": {"agents": "`tasks/sessions/<话题>/`：一次性脚本、排查工具和交接说明（`README.md`：用途、入口命令、怎么接着做）。"},
    "outputs": {"agents": "本话题产物目录（每轮规则里写着）：输入、输出、日志、缓存、临时文件，每次运行一个子目录；"
                          "仓库或「自己的约定」另定了数据目录的，照它的。",
                "turn": "本话题产物目录：{}（输出、日志、临时文件都放这里，每次运行在它下面另建子目录）"},
    "shared": {"agents": "`tasks/shared/<工具>/`：确认要跨任务复用的工具，附用法说明。"},
    "no_tmp": {"agents": "不写系统 `/tmp` 和主目录根：临时目录和缓存显式指到本次运行的目录下。"},
    "scope": {"external": "本话题不用本机的仓库和工作区：只用任务给的材料和外部来源；用户没要求时，不翻本地仓库，也不把结论往本地项目上引。"},
    "search": {"agents": "不在主目录根或数据目录递归搜索（`rg`、`grep -r`、`find`、`ls -R`、`du`）：先查常用路径，只搜具体的仓库或子目录，"
                         "限深度、设超时（如 `timeout 30s`），跳过数据、依赖和产物目录。",
               "turn": "不要在主目录根递归搜索（rg、grep -r、find、ls -R、du），先查常用路径，只搜具体的仓库或子目录。",
               "external": "不要递归搜索主目录或家目录这类大目录。"},
    "read_guide": {"agents": "进仓库先读它的 `AGENTS.md` 或 `CLAUDE.md`，照它的规矩做；已有项目的正式代码和测试留在各自仓库，不散落到主目录根。",
                   "turn": "进一个仓库干活之前先读它的 AGENTS.md 或 CLAUDE.md，照它的规矩做。"},
    "repo_use": {"agents": "改仓库：`covey repo use <名字> --write`，按话题建（或复用）worktree，在打印的目录里改；只读看：`covey repo use <名字>`。",
                 "turn": "要改仓库：covey repo use <仓库> --write，在它打印的目录里改（按话题建 worktree，不动仓库的本地主分支；"
                         "常用路径里写着原地改的除外）。只读：covey repo use <仓库>；本话题用到的：covey repo status。",
                 "external": "用户点名要看本地代码时，先 covey repo use <仓库>（不知道名字用 covey repo list），按它打印的目录和规范读。"},
    "repo_write": {"agents": "写进仓库的东西（代码、注释、文档、提交说明、MR/PR、配置）是给这个仓库的其他人看的：照它的规范和叫法写，用平实直白的中文讲清改动和原因，业界通用英文术语直接保留英文（如 `sidecar`），不逐词硬译也不拼四到七字生造压缩词；不带进对使用者的称呼、话题号、检查点、记忆短码、授权凭证号和本机绝对路径，批准人写名字（或 `git config user.name`）和时间、MR 号，话题号只在提交说明末尾写 `Covey-Topic: T123`。",
                   "turn": "写进仓库的东西（代码、注释、文档、提交说明、MR/PR、配置）是给这个仓库的其他人看的：照它自己的规范和叫法写，用平实直白的中文讲清改动和原因，业界通用英文术语直接保留英文（如 sidecar），不逐词硬译也不拼四到七字生造压缩词；不带进这边的说法：对使用者的称呼、话题号、检查点、记忆短码、授权凭证号、本机绝对路径。要记谁批准的，写名字（不知道就用仓库的 git config user.name）和时间、MR 或提交号；话题号只在提交说明末尾单独一行写 Covey-Topic: T123。Covey 自己的仓库照它的名词表写。"},
    "repo_map": {"turn": "用户明说要记住、改用途或状态、去掉一个常用路径时：covey repo add <路径> [用途]、"
                         "covey repo set <名字> <用途|可用|只读|冻结>、covey repo remove <名字>（一轮结束后生效，不用另写进记忆）。"},
    "device": {"agents": "去别的机器用 `covey device`：先读那边仓库或目录的规范，只读的设备只看不改。",
               "turn": "要用别的设备：设备和设备上的目录在常用路径末尾，用 covey device（covey device --help 看用法）；只读设备只能看，不能改。",
               "lead": "要看别的设备：用 device_list 看有哪些，再用 device_ls、device_stat、device_get 只读查看；要改或跑命令的派话题去做。"},
    "secrets": {"agents": "不读、不打印、不保存密钥和凭据（令牌、密码、登录文件），也不写进代码、日志和文档。"},
    "search_more": {"agents": "搜索超时或被截断就缩小范围再搜，不原样重试、不只加长超时；没搜完不说“没有”。"},
    "stop": {"agents": "停命令停整个进程组（`kill -TERM -- -<PGID>`），停完确认没有留下的进程。"},
    "heredoc": {"agents": "写文件用编辑工具或带引号的 heredoc（`<<'EOF'`）：不带引号时，里面的反引号和 `$(…)` 会先被 shell 执行。"},
    "lessons_memory": {"agents": "个人的长期偏好、协作规矩、放行授权（什么事不用再问）：请用户跟 Covey 说“记住……”，记进记忆。"},
    "lessons_home": {"agents": "本机环境：工具装在哪、数据和缓存放哪、目录约定，写进主目录的 AGENTS.md（下面「自己的约定」）。"},
    "lessons_repo": {"agents": "某个仓库的工程坑和约定：写回那个仓库的 `AGENTS.md`。"},
    "lessons_skills": {"agents": "反复用到的流程：做成 Skill 放 `.skills/`。"},
    "code_boundary": {"agents": "外边界一次校验，内部信任契约：入口把输入与配置整理成明确结构，内部不叠满屏 `.get()` 瀑布或无依据的多别名回退。"},
    "code_clean": {"agents": "不拆单调用短助手、不藏测试钩子：1–3 行且全文件只用一次的逻辑直接内联；不为单测往业务类塞可选 `Callable` 参数或 `isinstance` 替身判断（测试走 mock）。"},
    "code_honest": {"agents": "不静默吞错、不静默截断：内部链路不写无日志的 `except Exception: return None`（外边界隔离异常时记明日志或返回明确错误）；切片截断须补省略号或条数提示。"},
}
# The sections of the standard part, each a heading and the keys of RULE_LINES its list says.
AGENTS_SECTIONS = (("目录分工", ("sessions", "outputs", "shared", "no_tmp")),
                   ("仓库与设备", ("read_guide", "repo_use", "repo_write", "device")),
                   ("安全与搜索", ("secrets", "search", "search_more", "stop", "heredoc")),
                   ("写代码", ("code_boundary", "code_clean", "code_honest")),
                   ("经验写回哪", ("lessons_memory", "lessons_home", "lessons_repo", "lessons_skills")))


def rule_lines(where: str, keys, *, bullet: str = "") -> str:
    """The lines of RULE_LINES ``keys`` as ``where`` (``agents``, ``turn``, ``external``) says them, in order, each
    after ``bullet``, joined by newlines."""
    return "\n".join(bullet + RULE_LINES[key][where] for key in keys)


# The home's AGENTS.md (and CLAUDE.md, the same text) in a home Covey made: ≤45 lines, RULES (the standard part, between
# RULES_BEGIN and RULES_END, which ``sync_rules`` puts this release's into) and OWN (the user's part, never touched again).
# The begin mark says the standard part's version (`` v<RULES_VERSION>``, none before A3: version 0); ``sync_rules`` finds
# the mark by its prefix RULES_BEGIN alone, so a release before the version and one after it each bring the other's to theirs.
# Add one to RULES_VERSION whenever the words of RULES change. v2 (A5): the outputs line says the topic's 产物目录 of each
# turn's rules instead of a fixed tasks/runs/…, and 经验写回哪 has the machine's environment (core/memory_gate.py local_env
# says the same thing for the memory: change one, look at the other). v3 (T1035, from what the deployments had written in
# their own AGENTS.md and memories): a repository's or the owner's own data directory wins over the outputs line, a search
# cut short is narrowed and never said to have found nothing, files are written with a quoted heredoc, and 放行授权 go to
# the memory. v4: coding taste rules. v5: plain-language rule for repo writes (commits, MR/PR, comments, docs).
# v6: replace echoed jargon in code_boundary so AGENTS.md does not model banned words.
RULES_VERSION = 6
RULES_BEGIN = "<!-- covey-home-rules:begin"
RULES_END = "<!-- covey-home-rules:end -->"
RULES_MARK = re.compile(re.escape(RULES_BEGIN) + r"(?: v(\d{1,6}))?")
RULES = (RULES_BEGIN + f" v{RULES_VERSION}（Covey 的标准段：升级时整段换成新版，别在段里改） -->\n# 主目录\n\n"
         + RULE_LINES["home"]["agents"] + "\n\n"
         + "\n".join(f"## {title}\n\n" + rule_lines("agents", keys, bullet="- ") + "\n"
                     for title, keys in AGENTS_SECTIONS)
         + RULES_END + "\n")
# The two folders the standard part names (``sessions``, ``shared``) as RULE_LINES says them: a deployment whose home.json
# puts a topic's sessions elsewhere gets them as its templates make them (``standard_part``), the default's words unchanged.
DEFAULT_FOLDERS = {"sessions": "tasks/sessions", "shared": "tasks/shared"}


def folders(config=None) -> dict:
    """The standard part's folders as ``config`` (HomeConfig) makes them: ``sessions`` its sessions template's directory
    before the first part with a variable (relative to the home when the template starts at ``{home}/``), ``shared`` the
    ``shared`` beside it; DEFAULT_FOLDERS without a config, or for a template that says no directory before its variables."""
    template = str(getattr(config, "sessions_template", "") or "")
    rest = template[len("{home}/"):] if template.startswith("{home}/") else template
    parts = []
    for part in rest.split("/"):
        if "{" in part:
            break
        parts.append(part)
    else:
        return dict(DEFAULT_FOLDERS)  # No variable at all: not a template of a topic's folder.
    sessions = "/".join(parts).rstrip("/")
    if not sessions.strip("/"):
        return dict(DEFAULT_FOLDERS)
    parent = sessions.rsplit("/", 1)[0] if "/" in sessions else ""
    return {"sessions": sessions, "shared": f"{parent}/shared" if parent else "shared"}


def standard_part(config=None) -> str:
    """This release's standard part for a deployment with ``config`` (HomeConfig, core/home.py ``read``): RULES, its two
    folders said as ``folders`` makes them (RULES itself for the defaults, so its words and digest stay as they are)."""
    found = folders(config)
    if found == DEFAULT_FOLDERS:
        return RULES
    out = RULES
    for key, words in DEFAULT_FOLDERS.items():
        out = out.replace(f"`{words}/", f"`{found[key]}/")
    return out


OWN = """
## 自己的约定

写在这下面：Covey 升级只换上面标准段里的内容，这一段原样保留。
"""
AGENTS_TEXT = RULES + OWN
# The whole AGENTS.md an older release's seed_home wrote: one still word for word this becomes AGENTS_TEXT (sync_rules).
OLD_AGENTS_TEXTS = ("""# 主目录

这是 Covey 的主目录：每个话题都从这里启动。代码仓库和常用目录在常用路径里（`repos.md`，由 Covey 生成，不要手改）。

## 约定

1. 进一个仓库干活之前，先读它的 `AGENTS.md` 或 `CLAUDE.md`，照它的规矩做。
2. 要改仓库：`covey repo use <名字> --write`，按话题建（或复用）worktree，在打印的目录里改；只读看：`covey repo use <名字>`。
3. 不要在主目录根递归搜索（`rg`、`grep -r`、`find`、`ls -R`、`du`）：先查常用路径，只搜具体的仓库或子目录。
4. 任务的输出、日志、临时文件放 `tasks/runs/` 下本话题的目录，不要散落在主目录根。
5. 自己的 Skill 放 `.skills/`。
""",)
RULE_FILES = ("AGENTS.md", "CLAUDE.md")  # Both AGENTS_TEXT; their standard part is kept up to date (sync_rules).
TASKS_README = "tasks/README.md"
# tasks/README.md in a home Covey made: written when missing, never rewritten (the folders' templates: HomeConfig).
TASKS_TEXT = """# tasks：话题的脚本和运行数据

Covey 建主目录时生成；可以改，Covey 不会覆盖这份。

- `sessions/`：话题的脚本、排查工具和 `README.md`（用途、入口命令、依赖、运行数据在哪、现在的状态、怎么接着做），一个话题一个目录；同一话题续做时复用原目录。
- `runs/`：话题的产物（输入、输出、日志、缓存、临时文件、虚拟环境和下载），放在本话题产物目录（每轮规则里写着）；每次运行一个子目录，不覆盖别的运行。
- `shared/<工具名>/`：确认要跨任务复用的工具，附 `README.md` 写用法；一次性的脚本仍留在各自话题的目录里。
- 已有项目的正式代码回各自仓库，这里只放不属于任何仓库的杂活。`runs/` 不进 git，搜索时跳过（主目录的 `.ignore` 已写）。
"""
IGNORE_TEXT = """# Covey 主目录：搜索时跳过数据、依赖和产物
*-data/
tasks/runs/
node_modules/
.venv/
__pycache__/
*.log
"""
SHIM_TEXT = """#!/bin/sh
# Covey 的命令入口（Covey 生成，升级时重写）：covey repo …、covey memory …、covey device …、covey bg …、covey history …、covey figure …、covey ui …、covey web …、covey plugins …
if [ -z "${COVEY_DATA_HOME:-}" ] && [ -z "${LARK_BRIDGE_DATA_HOME:-}" ]; then
  export COVEY_DATA_HOME={data_home}
fi
case "$1" in
  repo) shift; exec "{python}" -B "{bin}/covey_repo.py" "$@" ;;
  memory) shift; exec "{python}" -B "{bin}/covey_memory.py" "$@" ;;
  device) shift; exec "{python}" -B "{bin}/covey_device.py" "$@" ;;
  bg) shift; exec "{python}" -B "{bin}/covey_bg.py" "$@" ;;
  history) shift; exec "{python}" -B "{bin}/covey_history.py" "$@" ;;
  figure) shift; exec "{python}" -B "{bin}/covey_figure.py" "$@" ;;
  ui) shift; exec "{python}" -B "{bin}/covey_ui.py" "$@" ;;
  web) shift; exec "{python}" -B "{bin}/covey_web.py" "$@" ;;
  plugins) shift; exec "{python}" -B "{bin}/covey_plugins.py" "$@" ;;
  *) echo "用法：covey repo list|use|status|add|set|remove|prune-plan … ；covey memory … ；covey device list|run|ls|stat|get|put|job … ；covey bg start|list|stop|watch … ；covey history --state-dir <状态目录> search|build|stats … ；covey figure guide|render … ；covey ui guide|check … ；covey web approve|deny|pending|login-link … ；covey plugins list|market|preset|install|upgrade|rollback|uninstall|status|logs|login …" >&2; exit 2 ;;
esac
"""


@dataclass(frozen=True)
class HomeConfig:
    runs_template: str = "{home}/tasks/runs/{date}-T{no}-{slug}/{run}"
    sessions_template: str = "{home}/tasks/sessions/{date}-T{no}-{slug}"
    cache_env: bool = False
    run_scope: str = "topic_day"  # RUN_SCOPES


def path(state_dir) -> Path:
    return Path(state_dir) / HOME_FILE


def read(state_dir) -> HomeConfig:
    """``home.json``'s settings over the defaults; the defaults when it is missing or unreadable."""
    try:
        data = json.loads(path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return HomeConfig()
    if not isinstance(data, dict):
        return HomeConfig()
    known = {key: data[key] for key in HomeConfig.__dataclass_fields__ if key in data}
    if not all(isinstance(known.get(key, ""), str) for key in ("runs_template", "sessions_template", "run_scope")):
        return HomeConfig()
    if known.get("run_scope", "topic_day") not in RUN_SCOPES:
        known.pop("run_scope")
    known["cache_env"] = bool(known.get("cache_env", False))
    return HomeConfig(**known)


def configured(state_dir) -> bool:
    """Whether ``home.json`` is there: only then a topic's rules name its outputs directory."""
    return path(state_dir).is_file()


def write(state_dir, config: HomeConfig) -> None:
    write_private_text(path(state_dir), json.dumps({"version": 1, **asdict(config)}, ensure_ascii=False, indent=2) + "\n")


def home_dir(workdir) -> Path:
    """The home of a deployment whose service runs with ``--workdir`` ``workdir``."""
    return Path(workdir)


def service(ctx) -> Path:
    """The home of ``ctx``'s deployment: its service's ``--workdir`` (``default_workdir``), where a new topic starts."""
    return home_dir(getattr(ctx, "default_workdir", None) or ctx.workdir)


def _topic_of(ctx) -> dict:
    """``ctx``'s topic.json (beside its ``history_path``); {} when it has none or it cannot be read. No lock: rule 2."""
    try:
        data = read_json(Path(ctx.history_path).parent / "topic.json")
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def started_in(topic) -> str:
    """The home a topic (its topic.json ``topic``) started in when it started in the home (``home_start``): the ``home``
    core/topics.py mark_home wrote, else (a topic from before that was written) its ``workdir``, the home then; '' for
    any other topic, or one whose value is no absolute path (a device's ``alias:/path``)."""
    if not isinstance(topic, dict) or topic.get("home_start") is not True:
        return ""
    for key in ("home", "workdir"):
        value = topic.get(key)
        if isinstance(value, str) and os.path.isabs(value.strip()):
            return value.strip()
    return ""


def pinned(topic) -> str:
    """The home a long-lived topic that never starts in the home (the butler, its tracks, a project's lead) was left in when
    the service moved to another home (``pinned_home``, app/launch/home_switch.py ``pin``), while its ``workdir`` is still that
    directory; '' for any other topic, and for one that has moved on since."""
    if not isinstance(topic, dict) or topic.get("home_start") is True:
        return ""
    value, workdir = topic.get("pinned_home"), topic.get("workdir")
    if not isinstance(value, str) or not os.path.isabs(value) or not isinstance(workdir, str):
        return ""
    return value if os.path.normpath(workdir) == os.path.normpath(value) else ""


def of(ctx, topic=None) -> Path:
    """The home ``ctx``'s topic works from: the one it started in (``started_in``) for a topic that started in the home,
    so a service moved to another home leaves its rules, ``COVEY_HOME``, search hook and outputs directory where they
    were (DESIGN 6.5); the one a long-lived topic was pinned to when the service moved (``pinned``: the butler keeps its
    directory and session, and its ``COVEY_HOME`` and search hook with them); for any other (a topic from before the home,
    no topic at all) the deployment's, ``service``. ``topic`` is its topic.json when the caller has read it; read beside
    ``ctx.history_path`` else."""
    data = _topic_of(ctx) if topic is None else topic
    return home_dir(started_in(data) or pinned(data) or service(ctx))


def resolved(ctx) -> Path:
    """``service(ctx)`` as a new topic starts in it and is compared with: ``~`` expanded, symbolic links resolved
    (app/launch/launch_submit.py home_selection, app/submission.py start_workspace). Never a topic's own: a new topic always
    starts in the deployment's home of now."""
    return service(ctx).expanduser().resolve()


def render(template: str, **values) -> str:
    """``template`` with ``TEMPLATE_VARS`` filled; a variable not given stays as written."""
    out = str(template)
    for name in TEMPLATE_VARS:
        if name in values:
            out = out.replace("{" + name + "}", str(values[name]))
    return out


def seeded(home) -> bool:
    """Whether Covey made ``home`` (``seed_home``): a taken-over directory is never written into."""
    return (Path(home) / SEED_MARK).is_file()


def kind(home) -> str:
    """``seeded``, a home Covey made (``seed_home``, its mark ``SEED_MARK``: its standard part kept up to date, its
    repo map in it, its repositories written in place), or ``adopted``, a directory taken over as it was (never
    written into)."""
    return "seeded" if seeded(home) else "adopted"


def rules_span(text: str):
    """(begin, end) line numbers of the standard part's marks in ``text``: one RULES_BEGIN line (found by its prefix)
    before one RULES_END line; None without that pair (none, several, or the end before the begin)."""
    lines = text.splitlines()
    begins = [n for n, line in enumerate(lines) if line.lstrip().startswith(RULES_BEGIN)]
    ends = [n for n, line in enumerate(lines) if line.strip() == RULES_END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        return None
    return begins[0], ends[0]


def rules_version(text: str) -> int | None:
    """The version of the standard part ``text`` holds (its begin mark's `` v<n>``; 0 for a mark from before versions), None
    when it has no begin mark at all."""
    for line in text.splitlines():
        found = RULES_MARK.match(line.lstrip())
        if found:
            return int(found.group(1) or 0)
    return None


def sync_rules(text: str, rules: str = "") -> str | None:
    """What an AGENTS.md (or CLAUDE.md) of a home Covey made holding ``text`` becomes: the lines from RULES_BEGIN to
    RULES_END replaced by this release's RULES, every line outside kept as it is; AGENTS_TEXT for one still word for word
    an older release's whole text (OLD_AGENTS_TEXTS). None to leave it: already this release's, written by hand without
    the marks, or the marks not one begin before one end. ``rules``: the deployment's standard part (``standard_part``;
    RULES when not given)."""
    rules = rules or RULES
    if text in OLD_AGENTS_TEXTS:
        return rules + OWN
    lines = text.splitlines(keepends=True)
    begins = [n for n, line in enumerate(lines) if line.lstrip().startswith(RULES_BEGIN)]
    ends = [n for n, line in enumerate(lines) if line.strip() == RULES_END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        return None
    tail = "".join(lines[ends[0] + 1:])
    out = "".join(lines[:begins[0]]) + rules + tail
    return None if out == text else out


def seed_home(home, rules: str = "") -> list[str]:
    """Make the home's few files (AGENTS.md, CLAUDE.md, .ignore, tasks/README.md, .skills with the Harnesses' links to
    it, tasks/) in ``home`` when it is missing, empty or one Covey made; a file already there is kept, but for the
    standard part of AGENTS.md and CLAUDE.md, which ``sync_rules`` brings to this release's. A directory with anything
    else in it is taken over: nothing is written and [] comes back. The paths made or brought up to date, relative to
    ``home``. ``rules``: the deployment's standard part (``standard_part``; RULES when not given)."""
    rules = rules or RULES
    home = Path(home)
    try:
        if home.exists() and not seeded(home) and any(home.iterdir()):
            return []
    except OSError:
        return []
    made = []
    home.mkdir(parents=True, exist_ok=True)
    for folder in (".skills", "tasks/sessions", "tasks/runs", "tasks/shared"):
        if not (home / folder).is_dir():
            (home / folder).mkdir(parents=True, exist_ok=True)
            made.append(folder + "/")
    files = {SEED_MARK: json.dumps({"version": 1, "seeded_at": int(time.time())}) + "\n", "AGENTS.md": rules + OWN,
             "CLAUDE.md": rules + OWN, ".ignore": IGNORE_TEXT, TASKS_README: TASKS_TEXT}
    for name, text in files.items():
        target = home / name
        if not target.exists():
            write_private_text(target, text)
            made.append(name)
        elif name in RULE_FILES and target.is_file() and not target.is_symlink():
            synced = sync_rules(target.read_text(encoding="utf-8", errors="replace"), rules)
            if synced is not None:
                write_private_text(target, synced)
                made.append(name)
    for link in (".claude/skills", ".agents/skills"):
        target = home / link
        if not target.exists() and not target.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to("../.skills")
            made.append(link)
    return made


def refresh(home, config=None) -> list[str]:
    """At the Bridge's start and a re-run of ./install: ``seed_home`` on a home Covey made (its mark, ``SEED_MARK``), so an
    upgrade brings its AGENTS.md and CLAUDE.md standard part and its missing files up to this release's. A taken-over home
    gets nothing written but the standard part of its AGENTS.md and CLAUDE.md where the owner put one in (the marks, one
    pair: the web page's 加上 Covey 标准段), brought to this release's by ``sync_rules`` the same way, the file's mode kept;
    a link, a file without the marks or with them broken is left as it is. What was made or brought up to date; [] when
    it could not. ``config``: the deployment's home.json (``read``), whose templates name the standard part's folders
    (``standard_part``); the defaults when not given."""
    rules = standard_part(config)
    try:
        if seeded(home):
            return seed_home(home, rules)
        return _sync_marked(Path(home), rules)
    except OSError:
        return []


def replace_file(target, data: bytes, mode: int | None = None) -> None:
    """``data`` as the whole of the file ``target`` in the home: written to a temp file in its directory (the link's
    target's, for a link) and renamed over it, so a reader sees the old text or the new one; the old file's mode kept
    (``mode`` for a new file, 0644 unless said). Unlike core/state.py ``atomic_write_bytes`` (private 0600 records),
    a file of the home keeps what its owner gave it."""
    import tempfile

    real = Path(os.path.realpath(target))
    try:
        mode = real.stat().st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o644 if mode is None else mode
    fd, name = tempfile.mkstemp(prefix=f".{real.name}.covey-", suffix=".tmp", dir=real.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, real)
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def _sync_marked(home: Path, rules: str = "") -> list[str]:
    """``refresh`` of a taken-over home: RULE_FILES that are plain files with one pair of marks, synced (``sync_rules``)
    and replaced whole, mode kept (``replace_file``)."""
    made = []
    for name in RULE_FILES:
        target = home / name
        if target.is_symlink() or not target.is_file():
            continue
        try:
            text = target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue  # Not text this could write back as it was.
        if rules_span(text) is None:
            continue
        synced = sync_rules(text, rules)
        if synced is not None:
            replace_file(target, synced.encode("utf-8"))
            made.append(name)
    return made


def slug(title) -> str:
    """A short name of ``title`` for a directory: its latin letters and digits, lower case, joined by '-', at most
    ``SLUG_CHARS``; ``topic`` when it has none (a Chinese title)."""
    words = re.findall(r"[a-z0-9]+", str(title or "").lower())
    out = "-".join(words)[:SLUG_CHARS].strip("-")
    return out or "topic"


def _day(when) -> str:
    return datetime.datetime.fromtimestamp(float(when)).strftime("%Y%m%d")


def topic_dir(config: HomeConfig, home, *, number, topic_id, title="", started=None) -> str:
    """The topic's outputs directory: ``runs_template`` up to its ``{run}`` part, ``{date}`` the topic's start day."""
    template = config.runs_template
    head = template[:template.index("{run}")].rstrip("/") if "{run}" in template else template
    return render(head, home=str(home), date=_day(started if started else time.time()), no=number or 0,
                  slug=slug(title), topic8=str(topic_id or "")[:8])


def run_dir_for(config: HomeConfig, home, *, number, topic_id, title="", started=None, task_key="", now=None) -> str:
    """A run's outputs directory (``runs_template``): ``{run}`` is ``YYYYMMDD-HHMM-<task key's first 4>``; with
    ``run_scope`` ``topic_day`` every run of the topic on one day shares ``YYYYMMDD``."""
    now = time.time() if now is None else now
    if config.run_scope == "topic_day":
        run = _day(now)
    else:
        run = datetime.datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M") + "-" + re.sub(r"[^0-9A-Za-z]", "", task_key)[:4]
    return render(config.runs_template, home=str(home), date=_day(started if started else now), no=number or 0,
                  slug=slug(title), topic8=str(topic_id or "")[:8], run=run)


def started_template(topic) -> str:
    """The ``runs_template`` a topic (its topic.json ``topic``) recorded when it started (core/topics.py mark_home); ''
    for one from before that was written, or one that started with no ``home.json``."""
    value = topic.get("runs_template") if isinstance(topic, dict) else None
    return value if isinstance(value, str) and value.strip() else ""


def for_topic(config: HomeConfig, topic) -> HomeConfig:
    """``config`` with the ``runs_template`` ``topic`` started with (``started_template``), when it recorded one: its
    outputs never move when ``home.json`` changes after. The rest of ``config`` is as it is now."""
    template = started_template(topic)
    return replace(config, runs_template=template) if template and template != config.runs_template else config


def outputs_for(ctx, topic, *, config: HomeConfig | None = None, task_key: str | None = None) -> str:
    """The outputs directory of ``ctx``'s topic (``topic_dir``; ``topic`` its topic.json: its ``topic_number``,
    ``slug`` and ``started_at`` name it), or with ``task_key`` the run's under it (``run_dir_for``), by the template it
    started with (``for_topic``; a topic from before that was recorded, ``config``: ``home.json``, read when not given)
    in the home it started in (``of``); '' when the topic recorded no template, ``home.json`` is not there and no
    ``config`` is given (a taken-over home's own AGENTS.md says where outputs go)."""
    topic = topic if isinstance(topic, dict) else {}
    if config is None:
        if not configured(ctx.state_dir) and not started_template(topic):
            return ""
        config = read(ctx.state_dir)
    config = for_topic(config, topic)
    number = topic.get("topic_number") if type(topic.get("topic_number")) is int else 0
    named = {"number": number, "topic_id": ctx.topic_id, "title": topic.get("slug") or "",
             "started": topic.get("started_at")}
    if task_key is None:
        return topic_dir(config, of(ctx, topic), **named)
    return run_dir_for(config, of(ctx, topic), task_key=task_key, **named)


def task_roots(config: HomeConfig, home) -> tuple[str, ...]:
    """The roots of the home's run and session directories (``runs_template``, ``sessions_template`` up to their first
    variable after ``{home}``; a seed home's ``<home>/tasks/runs`` and ``<home>/tasks/sessions``): a git repository under
    one is a draft or a fixture of a topic's, never one the repo map takes in (core/topic_repos.py ``skip_roots``). A root
    that is not below the home (a template that puts runs straight in it) is left out."""
    base = os.path.normpath(str(home))
    found = []
    for template in (config.runs_template, config.sessions_template):
        rendered = render(template, home=base)
        head = rendered[:rendered.index("{")] if "{" in rendered else rendered
        root = os.path.normpath(head if head.endswith("/") else os.path.dirname(head))
        if root.startswith(base + os.sep) and root not in found:
            found.append(root)
    return tuple(found)


def in_work_tree(directory) -> bool:
    """Whether ``directory`` is in a git work tree (``git rev-parse --is-inside-work-tree``); when git cannot be run, whether
    it or a directory above it holds ``.git``."""
    import subprocess

    try:
        done = subprocess.run(["git", "-C", str(directory), "rev-parse", "--is-inside-work-tree"], capture_output=True,
                              text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        here = Path(directory)
        return any((folder / ".git").exists() for folder in (here, *here.parents))
    return done.returncode == 0 and done.stdout.strip() == "true"


def external_start(found) -> str:
    """Where the process of a Harness with no setting that keeps the home's instruction files out (Antigravity,
    ``HarnessCapabilities.external_cwd``) starts for a topic that keeps off this machine's files: ``found`` is the turn's
    ``options[EXTERNAL]`` (core/harness.py), and the answer its outputs directory when the home is in no git work tree;
    '' when it starts in its workdir as before (no such topic, no directory, or a home in a work tree, where it reads the
    instruction files up to the repository's top from wherever it starts: tests/test_matrix.py GAPS)."""
    if not isinstance(found, dict) or not found.get("dir") or not found.get("home"):
        return ""
    return "" if in_work_tree(found["home"]) else str(found["dir"])


def external_cwd(ctx) -> str:
    """Where the process of a Harness that declares ``external_cwd`` starts for ``ctx``'s turn: ``external_start`` of its
    ``options[EXTERNAL]``, else its workdir."""
    from covey.core.harness import EXTERNAL

    return external_start(ctx.options.get(EXTERNAL)) or str(ctx.workdir)


def cache_env(run_dir) -> dict:
    """The cache variables (TMPDIR, XDG_CACHE_HOME, PIP_CACHE_DIR, UV_CACHE_DIR, npm_config_cache) under ``run_dir``'s
    tmp/ and cache/, once both are made and writable; {} when they are not (never quietly /tmp: the caller says so)."""
    run = Path(run_dir)
    try:
        for folder in ("tmp", "cache"):
            (run / folder).mkdir(parents=True, exist_ok=True)
            probe = run / folder / f".covey-probe-{os.getpid()}"
            probe.write_text("")
            probe.unlink()
    except OSError:
        return {}
    cache = str(run / "cache")
    return {"TMPDIR": str(run / "tmp"), "XDG_CACHE_HOME": cache, "PIP_CACHE_DIR": cache + "/pip",
            "UV_CACHE_DIR": cache + "/uv", "npm_config_cache": cache + "/npm"}


SEARCH_SHIM_TEXT = """#!/bin/sh
# Covey 的搜索垫片（Covey 生成，升级时重写）：Harness 进程的 PATH 里，这个目录在最前。
# 不限深度地递归搜索主目录（或它的上级）时拒绝；别的命令、判定出错、解释器起不来，一律原样执行真程序。
name=${0##*/}
shimdir=${0%/*}
quick=0
real() {
  oifs=$IFS
  IFS=:
  for d in $PATH; do
    [ -n "$d" ] || d=.
    [ "$d" = "$shimdir" ] && continue
    [ -f "$d/$name" ] && [ -x "$d/$name" ] || continue
    [ "$d/$name" -ef "$0" ] && continue
    IFS=$oifs
    exec "$d/$name" "$@"
  done
  IFS=$oifs
  echo "$name: command not found" >&2
  exit 127
}
[ -n "$COVEY_HOME" ] || real "$@"
[ -f "{bin}/covey_tool_guard.py" ] || real "$@"
case "$name" in
  grep) skip=1
    for a; do case "$a" in --recursive|--dereference-recursive|--directories=recurse|recurse) skip=0 ;; --*) ;; -*[rR]*|-d*) skip=0 ;; esac; done
    [ "$skip" = 1 ] && real "$@" ;;
  ls) skip=1
    for a; do case "$a" in --recursive) skip=0 ;; --*) ;; -*R*) skip=0 ;; esac; done
    [ "$skip" = 1 ] && real "$@" ;;
esac
h=$(cd -P -- "$COVEY_HOME" 2>/dev/null && pwd -P)
if [ -n "$h" ]; then
  # Python is for what the text alone cannot settle: a start directory that is the home or above it, or a path that is.
  here=$(pwd -P)
  case "$h/" in "$here"/*) ;; *) quick=1 ;; esac
  [ "$here" = / ] && quick=0
  for a; do
    case "$a" in
      /*//*|/*/.|/*/./*|*..*|~*|*=/*|*\\$*) quick=0 ;;
      "$h"/?*) ;;
      /*) quick=0 ;;
    esac
  done
  [ "$quick" = 1 ] && real "$@"
fi
"{python}" -I -S -B "{bin}/covey_tool_guard.py" --mode shim "$name" "$@"
[ "$?" = 3 ] && exit 2
real "$@"
"""


# The git shim: with COVEY_REPO_GUARD on (and COVEY_REPO_GUARD_SKIP not), a Harness process's ``git commit`` asks
# core/git_guard.py first and is not run when it says no (3); anything else runs the real git at once, in sh alone.
GIT_SHIM_TEXT = """#!/bin/sh
# Covey 的 git 垫片（Covey 生成，升级时重写）：Harness 进程的 PATH 里，这个目录在最前。
# 开了 COVEY_REPO_GUARD 时，git commit 之前查这次要提交的新增行和提交说明，有 Covey 的内部说法就不提交；
# 别的命令、开关关着、判定出错、解释器起不来，一律原样执行真的 git。
shimdir=${0%/*}
git=
oifs=$IFS
IFS=:
for d in $PATH; do
  [ -n "$d" ] || d=.
  [ "$d" = "$shimdir" ] && continue
  [ -f "$d/git" ] && [ -x "$d/git" ] || continue
  [ "$d/git" -ef "$0" ] && continue
  git=$d/git
  break
done
IFS=$oifs
[ -n "$git" ] || { echo "git: command not found" >&2; exit 127; }
export GIT_PAGER=cat
[ -n "$COVEY_HOME" ] || exec "$git" "$@"
case "${COVEY_REPO_GUARD:-$LARK_BRIDGE_REPO_GUARD}" in ""|0|[Oo][Ff][Ff]|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]) exec "$git" "$@" ;; esac
case "${COVEY_REPO_GUARD_SKIP:-$LARK_BRIDGE_REPO_GUARD_SKIP}" in ""|0|[Oo][Ff][Ff]|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]) ;; *) exec "$git" "$@" ;; esac
sub=
next=0
for a; do
  if [ "$next" = 1 ]; then next=0; continue; fi
  case "$a" in
    -C|-c|--git-dir|--work-tree|--namespace|--config-env|--super-prefix) next=1 ;;
    -*) ;;
    *) sub=$a; break ;;
  esac
done
[ "$sub" = commit ] || exec "$git" "$@"
[ -f "{bin}/covey_git_guard.py" ] || exec "$git" "$@"
"{python}" -I -S -B "{bin}/covey_git_guard.py" --git "$git" -- "$@"
[ "$?" = 3 ] && exit 1
exec "$git" "$@"
"""


def bin_dir(root=None) -> Path:
    """``<数据根>/bin``: the ``covey`` command (``ensure_shim``), first on every Harness process's ``PATH``."""
    return Path(root or data_home()) / "bin"


def shim_text(tool_bin=None, python=None, data_root=None) -> str:
    resolved_data = Path(data_root).expanduser().resolve() if data_root is not None else data_home()
    return (
        SHIM_TEXT
        .replace("{python}", python or _python())
        .replace("{bin}", str(tool_bin or BIN_DIR))
        .replace("{data_home}", shlex.quote(str(resolved_data)))
    )


def search_shim_text(tool_bin=None, python=None) -> str:
    # Not ``format``: the sh text is full of ``${...}``.
    return SEARCH_SHIM_TEXT.replace("{python}", python or _python()).replace("{bin}", str(tool_bin or BIN_DIR))


def git_shim_text(tool_bin=None, python=None) -> str:
    return GIT_SHIM_TEXT.replace("{python}", python or _python()).replace("{bin}", str(tool_bin or BIN_DIR))


def _python() -> str:
    import sys
    return sys.executable or "python3"


def ensure_shim(root=None, *, tool_bin=None, force=False) -> Path | None:
    """Write ``<数据根>/bin/covey`` (``SHIM_TEXT``), the search shims (``SEARCH_SHIMS``, ``SEARCH_SHIM_TEXT``) and the
    git shim (``GIT_SHIM``, ``GIT_SHIM_TEXT``: it does nothing but run the real git unless COVEY_REPO_GUARD is on)
    naming this release's bin/ when one is missing, names a bin/ that is gone, or ``force`` (a deploy points them at the
    new release). A file in bin/ without ``SHIM_MARK`` (``GIT_SHIM_MARK``) that is not ``covey`` is never overwritten.
    The ``covey`` path; None when it cannot be written (a shim that cannot be is skipped: that check is then just not
    made)."""
    data_root = Path(root).expanduser().resolve() if root is not None else data_home()
    tool_bin = Path(tool_bin or BIN_DIR)
    target = bin_dir(data_root) / SHIM
    try:
        _write_shim(target, shim_text(tool_bin, data_root=data_root), tool_bin, "covey_repo.py", force,
                    require_text="COVEY_DATA_HOME=")
    except OSError:
        return None
    for name in SEARCH_SHIMS:
        try:
            _write_shim(target.parent / name, search_shim_text(tool_bin), tool_bin, "covey_tool_guard.py", force,
                        mark=SHIM_MARK)
        except OSError:
            continue
    try:
        _write_shim(target.parent / GIT_SHIM, git_shim_text(tool_bin), tool_bin, "covey_git_guard.py", force,
                    mark=GIT_SHIM_MARK)
    except OSError:
        pass
    return target


def _write_shim(target, text, tool_bin, script, force, mark="", require_text="") -> None:
    if target.exists() and not target.is_symlink() and mark:
        if mark not in target.read_text(encoding="utf-8", errors="replace"):
            return  # Not ours.
    if not force and target.is_file():
        existing = target.read_text(encoding="utf-8", errors="replace")
        named = re.search(r'"([^"]+)/' + re.escape(script) + '"', existing)
        if named and Path(named.group(1), script).is_file() and (not require_text or require_text in existing):
            return
    target.parent.mkdir(parents=True, exist_ok=True)
    write_private_text(target, text)
    target.chmod(0o755)


# The temporary directories: never a home (check_home) nor a 常用路径 (core/path_memory.py, which takes them from here).
TEMP_ROOTS = ("/tmp", "/var/tmp", "/dev/shm", "/proc", "/sys", "/dev", "/run")
# With TEMP_ROOTS, the directories a home is never in or under (check_home).
SYSTEM_ROOTS = ("/usr", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/boot")
# check_home's items, in order: one a rule of DESIGN 6.3.
CHECKS = ("absolute", "home_dir", "system", "data", "install", "parent", "writable", "same", "local")
CHECK_WORDS = {  # Why an item of check_home failed, by its key; "root" and "not_dir" are two more ways to fail one.
    "absolute": "要写完整路径，从 / 开头",
    "home_dir": "这是家目录：话题会在家目录里到处放东西，Harness 的配置也在这里。换一个它下面的子目录",
    "root": "这是根目录：话题会在整台机器上到处放东西。换一个具体的子目录",
    "system": "这是系统目录",
    "data": "这是 Covey 自己的数据目录",
    "install": "这是 Covey 的安装目录",
    "parent": "父目录不存在",
    "not_dir": "这是一个文件，不是目录",
    "writable": "Covey 写不进",
    "same": "和现在的一样",
    "local": "只能是本机路径",
}
NO_FACTS = {"exists": False, "empty": False, "entries": 0, "agents": False, "claude": False, "seeded": False,
            "git": False, "free": None}


@dataclass(frozen=True)
class Check:
    """What ``check_home`` found: ``ok`` when every item is; ``items`` the rules looked at, in CHECKS order, each
    {"key", "ok", "words"} (``words`` why not, '' when ok); ``facts`` what the path holds (NO_FACTS's keys), said and
    never refused."""
    ok: bool
    items: list
    facts: dict


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _forms(folder) -> set:
    """``folder`` as written (``~`` expanded, normalised) and resolved: a root is compared both ways (/tmp is
    /private/tmp on macOS; a home directory may be a link)."""
    plain = os.path.normpath(os.path.expanduser(str(folder)))
    return {plain, os.path.realpath(plain)}


def _under_any(path: str, folders) -> bool:
    return any(_inside(path, root) for folder in folders if folder for root in _forms(folder))


def _facts(target: Path) -> dict:
    """What the first level of ``target`` holds (never deeper) and the free bytes of its disk (of the nearest folder
    above it that is there); reads, writes nothing."""
    import shutil

    facts = dict(NO_FACTS)
    try:
        if target.is_dir():
            with os.scandir(target) as found:
                names = {entry.name for entry in found}
            facts.update(exists=True, empty=not names, entries=len(names), agents=(target / "AGENTS.md").is_file(),
                         claude=(target / "CLAUDE.md").is_file(), seeded=(target / SEED_MARK).is_file(),
                         git=".git" in names)
        elif target.exists():
            facts["exists"] = True
        there = target
        while not there.exists() and there != there.parent:
            there = there.parent
        facts["free"] = shutil.disk_usage(there).free
    except OSError:
        pass
    return facts


def _probe(folder: Path) -> bool:
    """Whether a file can be made in ``folder``: ``.covey-probe-<random>`` made and removed."""
    import secrets

    probe = folder / f".covey-probe-{secrets.token_hex(4)}"
    try:
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        probe.unlink()
    except OSError:
        return False
    return True


def check_home(path, *, state_dir=None, data_root=None, install_dirs=(), current=None) -> Check:
    """Whether ``path`` may become the home, as the web page's change of home checks it (DESIGN 6.3), never at the
    start: a deployment whose home is the user's own home directory still starts. Each rule an item of CHECKS:

    - ``absolute``: a full path; ``~`` expanded, then resolved (links followed), and every rule after compares that;
    - ``home_dir``: not ``/``, the user's home directory (``$HOME`` and resolved) or /root;
    - ``system``: not in or under a temporary or system directory (TEMP_ROOTS, SYSTEM_ROOTS);
    - ``data``: not ``data_root`` nor anything in it but ``<data_root>/home`` (a new install's home) and what is under
      that, and not in ``state_dir``; a home that holds the data root is fine (a deployment's often does);
    - ``install``: not in a release or a checkout of ``install_dirs``;
    - ``parent``: a directory, or when it is not there yet, its parent one;
    - ``writable``: a file can be made in it (or in that parent): a probe written and removed, only when the rules
      before passed, so nothing is ever tried in a home, system or data directory;
    - ``same``: not ``current``, the home now;
    - ``local``: a path of this machine, never a device's ``alias:path``.

    A device's path or one that is not absolute is looked at no further (its one item, NO_FACTS). The facts (``_facts``)
    read the first level only. Takes no lock: call it outside LOCK, it reads (and probes) the disk."""
    from covey.core.devices import device_shaped

    raw = "" if path is None else str(path)
    if device_shaped(raw):
        return Check(False, [{"key": "local", "ok": False, "words": CHECK_WORDS["local"]}], dict(NO_FACTS))
    if not raw.strip() or not os.path.isabs(os.path.expanduser(raw)):
        return Check(False, [{"key": "absolute", "ok": False, "words": CHECK_WORDS["absolute"]}], dict(NO_FACTS))
    target = Path(os.path.expanduser(raw)).resolve()
    where = str(target)
    found = {"absolute": ""}  # Key -> why it failed ('' passed), in CHECKS order.
    found["home_dir"] = "root" if where == "/" else ("home_dir" if where in _forms("~") | {"/root"} else "")
    found["system"] = "system" if _under_any(where, (*TEMP_ROOTS, *SYSTEM_ROOTS)) else ""
    in_data = bool(data_root) and _under_any(where, [data_root]) and not _under_any(where, [Path(data_root) / "home"])
    found["data"] = "data" if in_data or _under_any(where, [state_dir]) else ""
    found["install"] = "install" if _under_any(where, install_dirs) else ""
    placed = not any(found.values())
    folder = target if target.exists() else target.parent
    if target.exists():
        found["parent"] = "" if target.is_dir() else "not_dir"
    else:
        found["parent"] = "" if folder.is_dir() else "parent"
    if placed and not found["parent"]:
        found["writable"] = "" if _probe(folder) else "writable"
    found["same"] = "same" if current and where in _forms(current) else ""
    found["local"] = ""
    items = [{"key": key, "ok": not found[key], "words": CHECK_WORDS[found[key]] if found[key] else ""}
             for key in CHECKS if key in found]
    return Check(all(entry["ok"] for entry in items), items, _facts(target))


TURN_ENV = ("COVEY_HOME", "COVEY_TOPIC", "COVEY_STATE")  # What ``env`` adds for a turn: never a service's setting.


def env(ctx) -> dict:
    """What the Harness process of ``ctx``'s turn gets on top of the Bridge's environment: ``COVEY_HOME`` (the home its
    topic works from, ``of``), ``COVEY_TOPIC`` (the topic, '' for none), ``COVEY_STATE`` (the state directory),
    ``PATH`` with ``<数据根>/bin`` first, ``GIT_PAGER=cat``, and ``TMPDIR``/``TMP``/``TEMP`` when ``COVEY_TMPDIR`` is
    configured and writable. Nothing for a device's turn: its process has the device's environment, never
    the hub's names."""
    if getattr(ctx, "device", ""):
        return {}
    first = str(bin_dir())
    rest = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part and part != first]
    result = {"COVEY_HOME": str(of(ctx)), "COVEY_TOPIC": str(getattr(ctx, "topic_id", "") or ""),
              "COVEY_STATE": str(ctx.state_dir), "PATH": os.pathsep.join([first, *rest]), "GIT_PAGER": "cat"}
    from covey.core.paths import tmpdir_override
    tmp = tmpdir_override()
    if tmp is not None:
        try:
            tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            # Leave the process's existing TMPDIR untouched when the configured path cannot be created.
            pass
        else:
            result.update(TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
    return result


def migrate_v1(state_dir, workdir) -> str:
    """The home's step of the migration (core/migrate.py): a home Covey made gets ``home.json``'s defaults once; a
    taken-over one gets none (its own AGENTS.md says where outputs go) and nothing written into it. The log line."""
    home = home_dir(workdir)
    if configured(state_dir):
        return f"home_v1: home.json already there ({home})"
    if not seeded(home):
        return f"home_v1: taken-over home {home}, no home.json written"
    write(state_dir, HomeConfig())
    return f"home_v1: home.json written with the defaults ({home})"
