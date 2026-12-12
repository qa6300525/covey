"""What the doctor checks of how a machine's deployments are set up, beside each service's own health: an Antigravity user
configuration that keeps agy saying how it goes, several bots of one data home that get in each other's way, and how far a bot
is behind with how its daily automatic upgrade went.

Read only and local: files under the service's HOME, the service root's manifests and each bot's state directory; never a
network request (how far a bot is behind is what its last check found, app/panels/self_upgrade.py ``check``, not fetched here)
and never a change (agy's configuration is the user's own: what to add is said, never written). Each is said, never makes a
service degraded (as ``claude_cleanup``, ``agy_custom_agents`` and ``dropped_config``), and is left out where it has nothing to
say, so a plain deployment's report is the same as before. service/doctor.py puts them into its report:

- ``agy_baseline(home)``, a service's ``agy_baseline`` with the agy Harness on: whether ``~/.gemini/config/GEMINI.md`` (or
  ``~/.gemini/GEMINI.md``) has a rule of saying how it goes on the way (PROGRESS_WORDS), and whether ``config/hooks.json`` has a
  PreInvocation command hook (the nudge before a model call after a long silence) whose script is an absolute path that is
  there. A Covey turn runs agy in a HOME of its own (backends/agy/home.py), so ``$HOME`` or ``~`` in a hook's command is that
  home, where the script may not be; a relative one depends on agy's working directory.
- ``upgrade_row(state_dir, release, environment)``, a running service's ``upgrade``: its last check (``<state>/upgrade/status.json``:
  the release then, the newest, how many commits behind, why it cannot upgrade now, when), whether that check is older than the
  release it runs now, and the daily automatic upgrade (COVEY_AUTO_UPGRADE, ``<state>/upgrade/auto.json``). None without
  either record.
- ``instances(bots, now)``, the report's ``instances``: manifests that share a state directory; and in a data home with more
  than one bot, a bot with no ``upgrade.json`` of its own (it upgrades by the data home's, which may be another bot's:
  core/upgrader.py), more than one bot with COVEY_AUTO_UPGRADE on, a running bot with no new task for IDLE_DAYS. None for none.

Standard library and core/ only (a service module imports no app/ or cards/).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from covey.core import butler_settings, upgrader
from covey.core.quiet_hours import TIME

GEMINI, CONFIG, RULES, HOOKS = ".gemini", "config", "GEMINI.md", "hooks.json"
# Words a rule of saying how it goes on the way has (docs/harnesses.md Antigravity 的中途汇报).
PROGRESS_WORDS = ("中途汇报",)
PRE_INVOCATION = "PreInvocation"
# What a hook's command may start with before the script it runs: the script is the first word after it that is no option.
INTERPRETER = re.compile(r"(python[\d.]*|bash|sh|zsh|dash|ksh|node)")
SHELL_INTERPRETER = re.compile(r"(bash|sh|zsh|dash|ksh)")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
ENV_VALUE_OPTS = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
HOME_VAR_RE = re.compile(r"\$\{HOME\}|\$HOME(?![A-Za-z0-9_])|(?<![\w./-])~(?=/|$)")
SHELL_OP_RE = re.compile(r"(?:^|\s)(?:if|then|else|elif|fi|for|while|case|esac)\b")
HOOK_WORDS = {
    "variable": "钩子 {name} 的脚本写成 {script}：Covey 每轮给 agy 一个临时主目录，在那里展开可能找不到它；改成 {fix}",
    "relative": "钩子 {name} 的脚本 {script} 不是绝对路径",
    "missing": "钩子 {name} 的脚本 {script} 不存在",
}
AGY_ADVICE = ("这是 agy 自己的用户配置，Covey 只读不改：规则和钩子怎么写见 docs/harnesses.md「Antigravity 的中途汇报」，"
              "钩子命令里的脚本写真实主目录下的绝对路径")
IDLE_DAYS = 14
# Folders of a state directory that a new task or a new message writes into: their time is when the bot was last used.
ACTIVITY = ("jobs", "inbound-messages")
FINDINGS = 6  # Of the report's ``instances``.


def read_text(path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError:
        return None


def read_object(path) -> dict:
    """The JSON object at ``path``; {} when there is none or it is not one."""
    try:
        found = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


# -- Antigravity's user configuration ----------------------------------------------------------------------------------

def rule_state(paths) -> str:
    """'ok' when one of ``paths`` (agy's rule files) has PROGRESS_WORDS, 'unreadable' when one that is there could not be read
    and none has them, else 'missing'."""
    unreadable = False
    for path in paths:
        text = read_text(path)
        if text is None:
            unreadable = True
        elif any(words in text for words in PROGRESS_WORDS):
            return "ok"
    return "unreadable" if unreadable else "missing"


def _strip_env_prefix(words: list[str]) -> list[str]:
    """Strip leading KEY=VAL assignments and ``env`` wrapper (with its flags/assignments) before the actual command."""
    i = 0
    while i < len(words):
        word = words[i]
        if ENV_ASSIGN.match(word):
            i += 1
            continue
        if os.path.basename(word) == "env":
            i += 1
            while i < len(words):
                opt = words[i]
                if opt == "--":
                    i += 1
                    break
                if opt in ENV_VALUE_OPTS:
                    i += 2
                    continue
                if opt.startswith("-") or ENV_ASSIGN.match(opt):
                    i += 1
                    continue
                break
            continue
        break
    return words[i:]


def _has_unquoted_shell_ops(command: str) -> bool:
    """Whether ``command`` contains unquoted shell control operators (;, &&, ||, |, newline)."""
    text = str(command)
    if "\n" in text:
        return True
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        for tok in lexer:
            if tok in (";", "&&", "||", "|"):
                return True
    except ValueError:
        return False
    return False


def _inline_shell(command: str) -> tuple[bool, str]:
    """Detect ``bash/sh -c <code>`` or compound shell snippets passed to /bin/sh -c; returns (is_inline, code)."""
    text = str(command).strip()
    if _has_unquoted_shell_ops(text):
        return True, text
    try:
        words = _strip_env_prefix(shlex.split(text))
    except ValueError:
        return False, ""
    if not words or not SHELL_INTERPRETER.fullmatch(os.path.basename(words[0])):
        return False, ""
    i = 1
    while i < len(words):
        word = words[i]
        if word == "--":
            return False, ""
        if word == "-c" or (word.startswith("-") and not word.startswith("--") and "c" in word[1:]):
            rest = words[i + 1:]
            return True, (rest[0] if rest else "")
        if word.startswith("-"):
            i += 1
            continue
        return False, ""
    return False, ""


def script_of(command) -> str:
    """The script a hook's ``command`` runs: after stripping leading KEY=VAL and ``env``, its first word or the first
    non-option word after an interpreter (skipping ``exec`` when present)."""
    try:
        words = shlex.split(str(command))
    except ValueError:
        words = str(command).split()
    words = _strip_env_prefix(words)
    if words and words[0] == "exec":
        words = _strip_env_prefix(words[1:])
    if words and INTERPRETER.fullmatch(os.path.basename(words[0])):
        words = [word for word in words[1:] if not word.startswith("-")]
    return words[0] if words else ""


def script_state(script) -> str:
    """'variable' ($HOME, ~: the turn's own HOME), 'relative', 'missing' (absolute and not a file) or 'ok'."""
    if "$" in script or script.startswith("~"):
        return "variable"
    if not os.path.isabs(script):
        return "relative"
    return "ok" if os.path.isfile(script) else "missing"


def real_home(script, home) -> str:
    """``script`` with its leading ``$HOME``, ``${HOME}`` or ``~`` as ``home``: the absolute path it means outside a turn."""
    for lead in ("${HOME}", "$HOME", "~"):
        if script == lead or script.startswith(lead + "/"):
            return str(home) + script[len(lead):]
    return script


def _first_segment_tokens(command: str) -> list[str]:
    """Tokens of the first shell command segment before any unquoted ``;``, ``&&``, ``||``, ``|`` or newline."""
    first_line = str(command).splitlines()[0] if str(command).splitlines() else ""
    try:
        lexer = shlex.shlex(first_line, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = []
        for tok in lexer:
            if tok in (";", "&&", "||", "|"):
                break
            tokens.append(tok)
        return tokens
    except ValueError:
        return []


def _inspect_hook(command: str, home) -> dict:
    """Classify one PreInvocation command hook into {script, state, fix?} without false-positiving on env prefixes or
    inline shell commands that do not depend on $HOME, while still checking an explicit script in a compound command's first segment."""
    inline, code = _inline_shell(command)
    if inline:
        if HOME_VAR_RE.search(code):
            fix = HOME_VAR_RE.sub(lambda _: str(home), code)
            if fix != code:
                return {"script": code, "state": "variable", "fix": fix}
        # Inspect the first segment when it explicitly names a script path or runs an interpreter with a script argument.
        seg = _strip_env_prefix(_first_segment_tokens(code))
        if seg and seg[0] == "exec":
            seg = _strip_env_prefix(seg[1:])
        if seg and not SHELL_OP_RE.search(seg[0]):
            if INTERPRETER.fullmatch(os.path.basename(seg[0])):
                args = [w for w in seg[1:] if not w.startswith("-")]
                target = args[0] if args else ""
            elif "/" in seg[0]:
                target = seg[0]
            else:
                target = ""
            if target and "$" not in target and not target.startswith("~"):
                return {"script": target, "state": script_state(target)}
        return {"script": code or str(command).strip(), "state": "ok"}
    script = script_of(command)
    state = script_state(script)
    if state == "variable":
        fix = real_home(script, home)
        if fix == script:
            return {"script": script, "state": "ok"}
        return {"script": script, "state": "variable", "fix": fix}
    return {"script": script, "state": state}


def nudge_hooks(path) -> tuple:
    """('ok' | 'missing' | 'unreadable', [{name, script, state}]): the PreInvocation command hooks that are on in ``path``
    (agy's hooks.json: {name: {"enabled", "PreInvocation": [{"type": "command", "command"}]}})."""
    text = read_text(path)
    if text is None:
        return "unreadable", []
    if not text.strip():
        return "missing", []
    try:
        data = json.loads(text)
    except ValueError:
        return "unreadable", []
    if not isinstance(data, dict):
        return "unreadable", []
    hooks = []
    home = Path(path).parents[2]  # <home>/.gemini/config/hooks.json
    for name, spec in data.items():
        if not isinstance(spec, dict) or spec.get("enabled") is False or not isinstance(spec.get(PRE_INVOCATION), list):
            continue
        for one in spec[PRE_INVOCATION]:
            if isinstance(one, dict) and one.get("type", "command") == "command" and str(one.get("command") or "").strip():
                hooks.append({"name": str(name), **_inspect_hook(str(one["command"]), home)})
    return "ok", hooks


def agy_baseline(home) -> dict:
    """What the user configuration of agy under ``home`` (the service's HOME) has of the two things that keep it saying how it
    goes: ``rule`` ('ok', 'missing', 'unreadable'), ``hooks_file`` and ``hooks`` (nudge_hooks), and ``problems``, a line each,
    with ``advice`` when there is one. Reads three files at most."""
    gemini = Path(home) / GEMINI
    config = gemini / CONFIG
    rule = rule_state([config / RULES, gemini / RULES])
    hooks_file, hooks = nudge_hooks(config / HOOKS)
    problems = []
    if rule == "missing":
        problems.append(f"{config / RULES} 里没有「中途汇报」规则：agy 会一口气调很多工具、中途不说话")
    elif rule == "unreadable":
        problems.append(f"{config / RULES} 读不出来")
    if hooks_file == "unreadable":
        problems.append(f"{config / HOOKS} 读不成 JSON 对象：agy 不用里面的钩子")
    elif not hooks:
        problems.append(f"{config / HOOKS} 没登记 PreInvocation 轻推钩子：agy 长时间不说话时没有东西提醒它")
    problems += [HOOK_WORDS[hook["state"]].format(**{"fix": "真实主目录下的绝对路径", **hook})
                 for hook in hooks if hook["state"] in HOOK_WORDS]
    row = {"config": str(config), "rule": rule, "hooks_file": hooks_file, "hooks": hooks, "problems": problems}
    if problems:
        row["advice"] = AGY_ADVICE
    return row


# -- versions and the daily automatic upgrade --------------------------------------------------------------------------

def release_of(command, home) -> str:
    """The release a service's ``command`` runs (the folder under ``<home>/releases`` of its entry script, as scripts/upgrade.sh
    names the live one); '' for a checkout or what cannot be read."""
    command = [str(part) for part in command or ()]
    if len(command) < 3:
        return ""
    try:
        relative = Path(command[2]).resolve().relative_to((Path(home) / "releases").resolve())
    except (ValueError, OSError):
        return ""
    return relative.parts[0] if len(relative.parts) > 1 else ""


def same_release(release, live) -> bool:
    """Whether the release a check called ``live`` is ``release`` (a release named by a full commit is said by its first 8)."""
    return release == live or (len(release) == 40 and release[:8] == live)


def auto_at(state_dir) -> str:
    """main-thread.json ``auto_upgrade`` as HH:MM; '' when unset, off or not a time."""
    if not state_dir:
        return ""
    match = TIME.fullmatch(butler_settings.load(state_dir).auto_upgrade.strip())
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else ""


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def upgrade_row(state_dir, release, environment=None) -> dict | None:
    """The upgrade records of the bot of ``state_dir`` running ``release`` ('' unknown) and its daily automatic upgrade
    setting in main-thread.json, in plain values; None without ``status.json`` and ``auto.json``."""
    folder = Path(state_dir) / upgrader.FOLDER
    status, auto = read_object(folder / upgrader.STATUS), read_object(folder / upgrader.AUTO)
    if not status and not auto:
        return None
    row = {"release": release}
    if status:
        count = status.get("count")
        live = str(status.get("live") or "")
        row["check"] = {"live": live, "latest": str(status.get("latest") or ""), "bridge": status.get("bridge") is True,
                        "count": count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0,
                        "blocked": str(status.get("blocked") or "")[:300], "error": str(status.get("error") or "")[:300],
                        "checked_at": number(status.get("checked_at")),
                        # Checked before the release it runs now was deployed (a deploy that is no upgrade checks nothing).
                        "stale": bool(release and live and not same_release(release, live))}
        for extra_key in ("live_version", "latest_version", "channel"):
            if str(status.get(extra_key) or "").strip():
                row["check"][extra_key] = str(status[extra_key]).strip()
    at = auto_at(state_dir)
    if auto or at:
        row["auto"] = {"at": at, **{key: auto.get(key) for key in ("day", "state", "why", "tries", "from", "to", "log")
                                    if auto.get(key) not in (None, "")}}
        when = next((number(auto.get(key)) for key in ("ended_at", "started_at", "next_at") if number(auto.get(key))), None)
        if when:
            row["auto"]["at_time"] = when
    return row


# -- several bots of one data home -------------------------------------------------------------------------------------

def name(state) -> str:
    return Path(str(state)).name or str(state)


def option(command, flag) -> str:
    """The value after ``flag`` in ``command``; '' without one."""
    command = [str(part) for part in command or ()]
    return command[command.index(flag) + 1] if flag in command[:-1] else ""


def real(path) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def last_used(state_dir) -> float | None:
    """When the bot of ``state_dir`` last took a task or a message (ACTIVITY's times); None when none of them is there."""
    times = []
    for folder in ACTIVITY:
        try:
            times.append(os.stat(Path(state_dir) / folder).st_mtime)
        except OSError:
            continue
    return max(times) if times else None


def named_bot(argv, bot, bots) -> str:
    """The name of the bot other than ``bot`` that an upgrader's ``argv`` (``--state-dir``, ``--app-id``) names; ''."""
    state = option(argv, "--state-dir")
    if state:
        return "" if real(state) == bot["real"] else name(state)
    app = option(argv, "--app-id")
    if app and app != bot["app"]:
        return next((one["name"] for one in bots if one["app"] == app), app)
    return ""


def instances(bots, now=None) -> dict | None:
    """What gets in the way among ``bots`` ({id, state, home, running, command, environment}: the root's manifests, each with
    its data home): {count, findings: [{kind, what, ids, states, …}]}; None for nothing to say."""
    now = time.time() if now is None else now
    findings = []
    by_state = {}
    for bot in bots:
        by_state.setdefault(real(bot["state"]), []).append(bot)
    for path, group in by_state.items():
        if len(group) > 1:
            findings.append({"kind": "shared_state", "ids": [bot["id"] for bot in group], "states": [str(bot["state"]) for bot in group],
                             "what": f"{len(group)} 份服务清单用同一个状态目录 {name(path)}：几个进程会同时写同一份记录"})
    by_home = {}
    for path, group in by_state.items():
        bot = next((one for one in group if one["running"]), group[0])
        by_home.setdefault(real(bot["home"]), []).append({**bot, "real": path, "name": name(path),
                                                          "app": option(bot["command"], "--app-id")})
    for home, group in by_home.items():
        if len(group) > 1:
            findings += crowded(Path(home), group, now)
    return {"count": len(by_state), "findings": findings[:FINDINGS]} if findings else None


def crowded(home, bots, now) -> list:
    """The findings of a data home ``home`` with more than one bot."""
    found = []
    shared = home / upgrader.NAME
    if shared.exists():
        argv = read_object(shared).get("run")
        for bot in bots:
            if bot["running"] and not (Path(bot["state"]) / upgrader.NAME).exists():
                other = named_bot(argv if isinstance(argv, list) else [], bot, bots)
                found.append({"kind": "shared_upgrader", "ids": [bot["id"]], "states": [str(bot["state"])], "other": other,
                              "app": bot["app"],
                              "what": f"机器人 {bot['name']} 没有自己的 upgrade.json，网页上的升级和定时自动升级照数据根那份做"
                                      + (f"，那份升的是机器人 {other}" if other else "")
                                      + f"（这个数据根有 {len(bots)} 个机器人）"})
    auto = [bot for bot in bots if bot["running"] and auto_at(bot["state"])]
    if len(auto) > 1:
        used = {str(upgrader.used(home, bot["state"])) for bot in auto}
        same = len(used) == 1 and "None" not in used
        found.append({"kind": "auto_upgrade", "ids": [bot["id"] for bot in auto], "states": [str(bot["state"]) for bot in auto],
                      "same": same, "what": f"同一数据根有 {len(auto)} 个机器人开了定时自动升级："
                      + "、".join(f"{bot['name']} 每天 {auto_at(bot['state'])}" for bot in auto)
                      + ("，用的是同一份 upgrade.json，会各自去升同一套" if same else "")})
    for bot in bots:
        used_at = last_used(bot["state"]) if bot["running"] else None
        if used_at is not None and now - used_at >= IDLE_DAYS * 86400:
            days = int((now - used_at) // 86400)
            found.append({"kind": "idle", "ids": [bot["id"]], "states": [str(bot["state"])], "days": days,
                          "auto": bool(auto_at(bot["state"])),
                          "what": f"机器人 {bot['name']} 已 {days} 天没有新任务，还在运行"
                                  + ("，还开着定时自动升级" if auto_at(bot["state"]) else "")})
    return found
