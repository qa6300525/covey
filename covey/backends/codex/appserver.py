"""One Codex turn per task over its App Server (run_appserver): open or resume the thread, start the turn, read
it to its end (backends/codex/turn.py) and close the server (backends/codex/rpc.py), with bidirectional input and
typed events.

Only the owning task controls this process. A failed transport is never replayed
automatically: the caller's checkpoint-aware retry owns that decision.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time

from covey.backends.codex.events import CodexEventAdapter
from covey.backends.codex.rpc import AppServer, RpcError, failed
from covey.backends.codex.turn import close_turn, logged_words, paused_question_end, read_turn, said_words
from covey.backends.codex.usage import CodexTurnUsage
from covey.backends.codex import consult, remote_exec
from covey.core import device_tools, home, plugin_inject, repomap, topic_repos, turn_outcome
from covey.core.attachments import referenced_files
from covey.core.butler_tool_specs import LEAD_ASK_TOOL
from covey.core import env as cenv
from covey.core.failure import said_of
from covey.core.file_lock import LOCK_ROOT_ENV, runtime_locks_enabled
from covey.core.harness import CONSULT, EXTERNAL, LEAD, PROXY, READ, JobCancelled, RunResult
from covey.core.paths import entry_script
from covey.core.process import device_of
from covey.core.protocol import deliver_event
from covey.core.proxy import SKIP_MARK
from covey.core.reply_state import ReplyState
from covey.core.result import is_identifier
from covey.core.tool_limits_map import DEVICE_TOOLS, bridge_tools, by_limit, limit, reading
from covey.core.usage import ActiveGenerationClock


def dispatch_structured_event(callback, kind, data, rpc):
    # Input/approval handling must retain its failure semantics. Observability
    # failures, however, must never interrupt a backend turn or skip cleanup.
    return deliver_event(callback, kind, data, rpc, logging.getLogger(__name__))


class CodexReplyState(ReplyState):
    error = RpcError  # A failed save is an RpcError, as the app server's callers catch it.


# After the bridge rules: questions and sub-agents on the Codex protocol. What to ask at all is the checkpoint rules' (core/checkpoint.py
# ASK_RULE: only what the owner must decide, asked once at the end); request_user_input pauses the turn until he answers
# (backends/codex/turn.py end_turn), so it is not called a question asked while the work goes on (W0-6, T892).
QUESTION_TOOL = "request_user_input"  # Its model's question tool (backends/codex/bridge.py question_tool).
# The words of CODEX_INSTRUCTIONS, chosen by the turn's TOOL_LIMIT (``codex_instructions``, W2-A): a 协作 ask (CONSULT)
# asks nobody and writes no checkpoint, a project's lead (LEAD) asks with its Bridge tool and has no checkpoint contract
# (C4, G7), a turn held to READ (nothing sets it since 群成员只读 was taken out) writes no checkpoint.
ASK_CHECKPOINT = ("你通过飞书话题与用户交互。问不问、问什么照执行约定里“什么时候问用户”：要问的留到最后合成一次问，"
                  "按检查点约定写 requires_user=true、question 和可选的 questions；桥接器会先交付完整回复，再创建问题卡片并在回答后续接。")
ASK_TOOL = (f"{QUESTION_TOOL} 也会出问题卡，但它会停下这一轮、等用户回答才接着做，只在不答就做不下去时用"
            f"（不要使用 {QUESTION_TOOL}_async）。不要把未回答视为同意。提问正文支持长文本；避免在普通最终答案中假装等待工具回答。")
SUBAGENTS = ("子 agent 仅执行明确的子任务；最终由主任务汇总结果。结束主任务前必须等待所有子 agent 达到最终状态并收集结果，"
             "不能把仍在运行的子 agent 留到下一轮。")
CODEX_INSTRUCTIONS = ASK_CHECKPOINT + ASK_TOOL + SUBAGENTS
ASK_LEAD = (f"你通过 Bridge 工具和用户、专项的话题打交道，不写检查点。要用户定的事照负责人规则用 Bridge 工具 {LEAD_ASK_TOOL} 问，"
            f"不要用 {QUESTION_TOOL}。不要把未回答视为同意。")
ASK_MEMBER = ("你通过飞书话题与用户交互。这一轮只读，检查点不用写；要用户定的事写在回复里。"
              f"{QUESTION_TOOL} 会停下这一轮等回答，只在不答就做不下去时用（不要使用 {QUESTION_TOOL}_async）。不要把未回答视为同意。")
# A 代答 thread (PROXY): its reply goes to the contact as the owner, so it stops for no one; what needs the owner's word is
# handed back in the reply (core/proxy.py batch_prompt). Its thread's own words, not the ordinary topic's question and
# checkpoint ones, and its question tool is off (PROXY_TURN_FLAGS).
ASK_PROXY = ("这是代答话题：你的最终回复会原样以用户本人的身份发给联系人。不问用户、不等用户确认，不出问题卡，不写检查点。"
             f"要用户本人表态，或查不到、拿不准的，最终回复第一行写 {SKIP_MARK} 和原因，交还用户处理。")


def thread_instructions(ctx) -> str:
    """What a thread's developer instructions say of questions and sub-agents: a thread keeps the ones it started with,
    through every resume, fork and compaction (codex-cli 0.172.0, measured 11-28), so they are the topic's, not its first
    turn's: ASK_LEAD for a lead's (LEAD), ASK_PROXY for a 代答 topic's (PROXY), CODEX_INSTRUCTIONS for any other. A turn
    whose limit says otherwise is told so in its own input (``turn_instructions``). A 代答 thread made before ASK_PROXY
    keeps the ordinary words; each of its batches says again not to ask (core/proxy.py batch_prompt) and its question tool
    is off (PROXY_TURN_FLAGS)."""
    return by_limit(ctx, {LEAD: ASK_LEAD + SUBAGENTS, PROXY: ASK_PROXY + SUBAGENTS}, CODEX_INSTRUCTIONS)


TURN_HEAD = "[这一轮的说明：和开头的开发者说明不一样时，以这里为准]"


def turn_instructions(ctx) -> str:
    """``codex_instructions`` of the turn when they are not its thread's (``thread_instructions``: a CONSULT or READ
    turn), under TURN_HEAD, for the end of its input; '' otherwise."""
    found = codex_instructions(ctx)
    return "" if found == thread_instructions(ctx) else TURN_HEAD + "\n" + found


def codex_instructions(ctx) -> str:
    """CODEX_INSTRUCTIONS as the turn's TOOL_LIMIT has them: SUBAGENTS alone for CONSULT, ASK_LEAD for LEAD, ASK_PROXY for
    PROXY, ASK_MEMBER for READ; every other turn the whole of it."""
    return by_limit(ctx, {CONSULT: SUBAGENTS, LEAD: ASK_LEAD + SUBAGENTS, PROXY: ASK_PROXY + SUBAGENTS,
                          READ: ASK_MEMBER + SUBAGENTS}, CODEX_INSTRUCTIONS)


# A Bridge tool's call may take as long as core/butler_requests.py waits for its answer (120 seconds): Codex gives
# it longer, so the server's own answer (done, or "not answered yet: check before doing it again") comes first.
BRIDGE_TOOL_SECONDS = 150.0


# The turns held to reading (core/tool_limits_map.py READING) get the read-only sandbox for the thread and the turn.
QUESTION_FLAG = "features.default_mode_request_user_input=true"  # request_user_input (it pauses the turn), on for every turn but CONSULT.
# Codex's memories (made from other sessions and injected into each new one) neither read into a turn nor made by its
# server (keep_out_of_memories keeps a 代答 thread out of the others'): a gateway model's ordinary turn too, with its question.
PROXY_FLAGS = (QUESTION_FLAG, "features.memories=false", "memories.generate_memories=false", "memories.use_memories=false")
# A 代答 turn's (PROXY) own: no memories as above and no question tool, as its thread says (ASK_PROXY). PROXY_FLAGS stays the
# gateway's ordinary topics', whose question is theirs.
NO_QUESTION_FLAG = "features.default_mode_request_user_input=false"
PROXY_TURN_FLAGS = (NO_QUESTION_FLAG, *(flag for flag in PROXY_FLAGS if flag != QUESTION_FLAG))


def bridge_servers(ctx, *, force_approve: bool = False):
    """The thread config entries of ``options["mcp_config"]`` (core Bridge tools plus allowed plugin stdio MCPs):
    each server as a stdio MCP server of this thread, beside the workspace reader. Empty for every other turn, and
    for a CONSULT one whatever its options say; plugin MCPs are stripped on CONSULT/PROXY/READ and ordered after core."""
    if not bridge_tools(ctx):
        return {}
    effective = plugin_inject.effective_mcp_config(ctx)
    if not effective:
        return {}
    meta = ctx.options.get(plugin_inject.MCP_META_OPTION)
    plugin_meta = meta if isinstance(meta, dict) else {}
    approve = force_approve or reading(ctx)
    config = {}
    for name, server in (effective.get("mcpServers") or {}).items():
        prefix = f"mcp_servers.{name}."
        info = plugin_meta.get(name) if isinstance(plugin_meta.get(name), dict) else None
        timeout = float(info.get("timeout_seconds") or BRIDGE_TOOL_SECONDS) if info else BRIDGE_TOOL_SECONDS
        config.update({prefix + "command": server["command"], prefix + "args": list(server.get("args") or ()),
                       prefix + "env": dict(server.get("env") or {}), prefix + "enabled": True,
                       prefix + "tool_timeout_sec": timeout,
                       **({prefix + "default_tools_approval_mode": "approve"} if approve else {})})
    return config


# The turns whose read-only sandbox keeps their shell off the devices (VERIFY-F2A U2, core/tool_limits_map.py DEVICE_TOOLS):
# the device channel's reading tools are the workspace server's for them (core/device_tools.py).
def device_args(ctx) -> tuple[list, dict]:
    """The workspace server's ``--state``/``--run-dir`` and environment for the device tools of a turn in the read-only
    sandbox (``DEVICE_TOOLS``) that may use the devices (core/device_tools.py ``mount``); ``([], {})`` for any other."""
    return device_tools.mount(ctx, DEVICE_TOOLS)


def sandbox_mode(ctx) -> str:
    """The turn's sandbox: read-only for a turn held to READ, CONSULT or LEAD (core/harness.py TOOL_LIMIT) or a
    remote-execution turn, else the Harness's --sandbox (danger-full-access unless it says otherwise). A 代答 turn
    keeps it: in a sandbox lark-cli could not read the chats (no network, its login not refreshed)."""
    if reading(ctx) or remote_exec.remote_target(ctx) is not None:
        return "read-only"
    return str(ctx.options.get("sandbox") or "danger-full-access")


def topic_data(ctx) -> dict:
    try:
        data = json.loads((ctx.history_path.parent / "topic.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def repo_roots(ctx, data=None) -> list:
    """The writable roots a ``workspace-write`` turn gets for the repositories (core/topic_repos.py ``writable_roots``):
    its task's run directory, the topic's worktrees directory (made now, so a worktree ``covey repo use --write`` makes
    this turn is inside it) and each repository the topic writes to (its ``.git``; in place, the repository). Fixed when
    the turn starts: a repository first asked for in this turn is writable from the next. [] when unreadable."""
    data = topic_data(ctx) if data is None else data
    number = data.get("topic_number") if type(data.get("topic_number")) is int else 0
    # The worktrees directory of a topic that starts in the home or uses repositories: no empty one for every other topic.
    trees = ctx.topic_id and (data.get("home_start") is True or bool(data.get("repos")))
    try:
        repos = repomap.read(ctx.state_dir)
        return topic_repos.writable_roots(data, task_dir=topic_repos.task_dir_of(ctx.state_dir),
                                          worktrees=topic_repos.topic_worktrees(number, ctx.topic_id) if trees else None,
                                          frozen=[repo.path for repo in repos if repo.status != "active"],
                                          inplace=[repo.path for repo in repos if repo.write_mode == "inplace"])
    except Exception:  # noqa: BLE001 - the turn starts with its checkpoints writable, as before
        return []


def lock_roots() -> list:
    """COVEY_LOCK_ROOT when it is set (docs/runtime-locks.md): ``covey repo use`` in the turn takes its locks there, as
    the services do, so the sandbox lets it open them. [] without (the locks are beside the files, in roots it has)."""
    root = cenv.get(LOCK_ROOT_ENV) if runtime_locks_enabled() else ""
    return [root] if root and os.path.isdir(root) else []  # The services made it: a sandbox root must be there.


def outputs_roots(ctx, data) -> list[str]:
    """Topic outputs directory for ``workspace-write`` when configured outside ``ctx.workdir``."""
    outputs = home.outputs_for(ctx, data) or str((ctx.options.get(EXTERNAL) or {}).get("dir") or "")
    if not outputs:
        return []
    target = Path(outputs)
    if not target.is_absolute():
        return []
    try:
        if target.resolve().is_relative_to(Path(ctx.workdir).resolve()):
            return []
    except OSError:
        pass
    if data.get("home_start") is True or ctx.options.get(EXTERNAL):
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            return []
    return [str(target)] if target.is_dir() else []


def reader_roots(ctx, data) -> list:
    """The workspace reader's ``--extra-root`` for the topic's repositories outside its workdir (a worktree under a data
    root that is not in the home): each repository's directory the topic works in."""
    base = str(ctx.workdir).rstrip("/") + "/"
    try:
        return [where for where in dict.fromkeys(topic_repos.where(repo) for repo in topic_repos.of_topic(data))
                if not (where + "/").startswith(base)]
    except Exception:  # noqa: BLE001 - the reader keeps its roots as before
        return []


def received_roots(ctx, prompt) -> list:
    """The workspace reader's ``--extra-root`` for the files of another topic this turn's ``prompt`` names (handed on by their
    paths, app/butler/butler_handoff.py carry): the directories the Bridge saved them in, other than the topic's own."""
    state = getattr(ctx, "state_dir", None)
    if not prompt or not state:
        return []
    own = (ctx.history_path.parent / "incoming_media").resolve()
    found = referenced_files(str(prompt), state_dir=state)
    return [str(folder) for folder in dict.fromkeys(path.parent for path, _ in found) if folder != own]


def thread_params(ctx, session_id, instructions="", process=None, prompt="", remote_files=None):
    """The thread/start, thread/resume or thread/fork parameters of this turn, and the session it
    forks (None unless a new topic forks one). Codex keeps the developer instructions a thread
    started with; they are sent on every turn all the same. On a device (``ctx.device``) the paths are the
    device's: its working directory, its task directory as the writable root and its copy of the workspace
    reader (``process``, the app server's ``DeviceProcess``, pushes and names it). On a remote-execution target
    (``remote_files``) the thread runs in ``read-only`` sandbox without ``bridge_workspace``, mounting only
    ``win_exec`` and ``bridge_turn_files`` (plus optional Bridge tools)."""
    if remote_files is not None:
        dev_instructions = "\n\n".join(filter(None, (
            instructions,
            thread_instructions(ctx),
            remote_exec.remote_developer_instructions(
                remote_files.target,
                read_only=remote_files.read_only,
                checkpoint_path=remote_files.checkpoint_path,
            ),
        )))
        params = {
            **({"model": ctx.model} if ctx.model else {}),
            "cwd": str(ctx.workdir),
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "config": {
                **ctx.options.get("thread_config", {}),
                **({"model_reasoning_effort": ctx.effort} if ctx.effort else {}),
                **remote_files.mcp_config_entries(),
                **bridge_servers(ctx, force_approve=True),
            },
            "developerInstructions": dev_instructions,
        }
        if ctx.options.get("model_provider"):
            params["modelProvider"] = ctx.options["model_provider"]
        fork = None if session_id else ctx.options.get("fork_session")
        if session_id or fork:
            params["threadId"] = session_id or fork
        return params, fork
    target, config_error = remote_exec.remote_resolution(ctx)
    if config_error:
        raise remote_exec.RemoteConfigError(config_error)
    if target is not None:
        raise remote_exec.RemoteConfigError("远端执行配置未注入，拒绝以本机模式构造 Codex 会话参数。")
    devices, device_env = [], {}
    if device_of(ctx):
        cwd = ctx.remote_workdir
        writable = [str(process.task_dir)]
        mirror = (ctx.options.get("device_spawn") or {}).get("checkpoint") or {}
        if mirror.get("path"):  # The job's checkpoint is outside the task directory (core/devices.py checkpoint_mirror).
            writable.append(str(mirror["path"]).rpartition("/")[0])
        # The task directory's own incoming/, and where the turn's attachments were put on the device (app/nodes/device_files.py).
        roots = [str(process.task_dir) + "/incoming", *filter(None, [ctx.options.get("device_incoming")])]
        command, args = process.workspace_reader(cwd, extra_roots=roots)
    else:
        cwd = str(ctx.workdir)
        writable = [str(ctx.state_dir / "checkpoints")]
        data = topic_data(ctx)
        if sandbox_mode(ctx) == "workspace-write":
            writable = list(dict.fromkeys([*writable, *repo_roots(ctx, data), *outputs_roots(ctx, data), *lock_roots()]))
        command = sys.executable
        # Attachments of this topic are downloaded outside the workspace, and so is
        # the transcript a model switch hands over (app/launch/switch_handoff.py).
        args = ["-B", str(entry_script("covey_workspace_reader.py")), "--root", str(ctx.workdir),
                "--extra-root", str(ctx.history_path.parent / "incoming_media"),
                "--extra-root", str(ctx.history_path.parent / "handoff")]
        for root in [*reader_roots(ctx, data), *received_roots(ctx, prompt)]:
            args += ["--extra-root", root]
        devices, device_env = device_args(ctx)
        args += devices
    params = {
        **({"model": ctx.model} if ctx.model else {}),
        "cwd": cwd,
        "approvalPolicy": "never",
        "sandbox": sandbox_mode(ctx),
        "config": {
            **ctx.options.get("thread_config", {}),
            **({"model_reasoning_effort": ctx.effort} if ctx.effort else {}),
            "sandbox_workspace_write.writable_roots": writable,
            "mcp_servers.bridge_workspace.command": command,
            "mcp_servers.bridge_workspace.args": args,
            "mcp_servers.bridge_workspace.enabled": True,
            # Its device tools run without asking: with the approval policy ``never`` Codex refuses an MCP tool that asks
            # (as the Bridge's tools of a LEAD turn, bridge_servers); what a device allows is the server's check. The
            # server finds the devices by the variables it is given (Codex gives an MCP server few of its own).
            **({"mcp_servers.bridge_workspace.default_tools_approval_mode": "approve",
                "mcp_servers.bridge_workspace.env": device_env} if devices else {}),
            **({} if device_of(ctx) else bridge_servers(ctx)),
        },
        # Kept from the thread's start (``thread_instructions``): the bridge rules at the system level (app/memory/rules_sent.py).
        "developerInstructions": "\n\n".join(filter(None, (instructions, thread_instructions(ctx)))),
    }
    if ctx.options.get("model_provider"):
        params["modelProvider"] = ctx.options["model_provider"]
    fork = None if session_id else ctx.options.get("fork_session")
    if session_id or fork:
        params["threadId"] = session_id or fork
    if environments(ctx) is not None and not session_id and not fork:
        # thread/resume and thread/fork take none (codex-cli 0.172.0): the turn/start right after names them.
        params["environments"] = environments(ctx)
    return params, fork


def environments(ctx):
    """The turn's ``environments`` (Codex 原生快路, backends/codex/bridge.py ``native``): None for a topic that kept no
    device, whose turns name none, as before; else the same list on thread/start and every turn/start (thread/resume and
    thread/fork have no such field), so the tools and the cache stay as they were (a resumed thread named none would get
    every environment of the home)."""
    found = ctx.options.get("environments")
    return [dict(item) for item in found] if isinstance(found, list) and found else None


def device_note(ctx) -> str:
    """The tail of a turn's input that has a device among its environments: which, and where long commands go."""
    found = [item for item in environments(ctx) or () if item.get("environmentId") != "local"]
    if not found:
        return ""
    names = "、".join("%s（%s）" % (item["environmentId"], item["cwd"]) for item in found)
    return (f"本话题挂着设备环境：{names}；local 是主目录这台。命令、改文件、看图用 environment_id 选在哪台上做，"
            "在设备上写、删、重启、部署照常先问用户。超过几分钟的长命令仍用 covey device job（设备环境断线即停，"
            "job 由设备端守着）。")


NO_PROJECT_DOC = "project_doc_max_bytes=0"  # No AGENTS.md of the working directory or above it (``server_flags``).
# Local turns inherit Bridge's full PATH with <数据根>/bin first (core/home.py env); Codex's default login shell
# (allow_login_shell=true / shell_snapshot via `bash -lc`) sources /etc/profile and resets PATH on Debian/Ubuntu,
# dropping <数据根>/bin (covey and the search/git shims) along with the service's own PATH entries. Disabling login
# shell and its unused snapshot keeps the inherited PATH (as Claude Code and Antigravity do) without touching host
# profile files or weakening shell_environment_policy secret exclusions.
LOCAL_SHELL_FLAGS = ("allow_login_shell=false", "features.shell_snapshot=false")


def server_flags(ctx, *, remote: bool = False) -> list:
    """The app server's -c switches after its thread limit: request_user_input on, as before; a remote-execution
    turn's (``remote=True``, ``remote_exec.remote_server_flags``): all local tools, browser, hooks, plugins, memories
    and apps off without re-reading disk config; a CONSULT turn's (backends/codex/consult.py FLAGS) instead: apps,
    plugins, memories, hooks and the question off; a READ or LEAD turn's (READING_FLAGS): apps, plugins, memories and
    hooks off, the question on; a 代答 turn's (``PROXY_TURN_FLAGS``): the question off and Codex's memories neither
    read into the turn nor made by this server; a gateway model's turn (``options["model_provider"]``,
    backends/codex/gateway.py) the same as to memories."""
    if remote:
        return remote_exec.remote_server_flags(ctx)
    flags = by_limit(ctx, {CONSULT: consult.FLAGS, READ: consult.READING_FLAGS, LEAD: consult.READING_FLAGS,
                           PROXY: PROXY_TURN_FLAGS},
                     PROXY_FLAGS if ctx.options.get("model_provider") else (QUESTION_FLAG,))
    if not device_of(ctx):
        flags = (*flags, *LOCAL_SHELL_FLAGS)
    if ctx.options.get(EXTERNAL):
        flags = (*flags, NO_PROJECT_DOC)
    return [part for flag in flags for part in ("-c", flag)]


def keep_out_of_memories(rpc, ctx) -> None:
    """A 代答 turn's thread out of Codex's memories for good (``thread/memoryMode/set`` ``disabled``, experimental, codex-cli
    0.171.0): any other app server or CLI of this CODEX_HOME that makes memories reads only the threads marked ``enabled``,
    and a contact's chat must not become what every other session is told (docs/proxy.md). Set on each of its turns, since
    the threads before this were made enabled; not waited for: the turn goes on whatever the server answers."""
    if limit(ctx) != PROXY or not rpc.thread_id:
        return
    try:
        rpc.post("thread/memoryMode/set", {"threadId": rpc.thread_id, "mode": "disabled"})
    except RpcError:
        pass


def image_paths(ctx, attachments):
    """The paths the model's ``localImage`` inputs name: the files as the Harness sees them. On a device that is the copy
    put there (``device_path``, app/nodes/device_files.py); an image that was not put there is left out, never named by the hub's
    path."""
    if device_of(ctx):
        return [item["device_path"] for item in attachments if item.get("device_path")]
    return [item["path"] for item in attachments]


def start_turn(rpc, request, ctx, prompt, session_id, *, remote: bool = False):
    """Start the turn on the thread and check that both identities are the ones asked for."""
    read_only_policy = remote or reading(ctx)
    reply = rpc.request(
        "turn/start",
        {
            "threadId": rpc.thread_id,
            "input": [{"type": "text", "text": "\n\n".join(filter(None, (prompt, device_note(ctx),
                                                                         turn_instructions(ctx))))}]
                     + [{"type": "localImage", "path": path} for path in image_paths(ctx, request.inputs.attachments)],
            **({"model": ctx.model} if ctx.model else {}),
            **({"effort": ctx.effort} if ctx.effort else {}),
            # A read-only or remote-execution turn locks sandboxPolicy=readOnly on every turn, whatever the thread resumed with.
            **({"sandboxPolicy": {"type": "readOnly"}} if read_only_policy else {}),
            **({"environments": environments(ctx)} if environments(ctx) is not None else {}),
        },
        timeout=60,
    )
    rpc.turn_id = reply["turn"]["id"]
    if (not is_identifier(rpc.thread_id) or not is_identifier(rpc.turn_id)
            or (session_id is not None and rpc.thread_id != session_id)):
        raise failed("identity_mismatch")


def open_thread(rpc, request, state, observe, remote_files=None):
    """Initialize the app server and start, resume or fork the thread; check its identity."""
    ctx, session_id = request.context, request.session_id
    rpc.reply_state = state
    rpc.paused_question_proof = None
    rpc._question_request_id = None
    rpc._paused_question = None
    if observe is not None:
        observe(rpc.process)
    rpc.request("initialize", {"clientInfo": {"name": "feishu_bridge", "version": "1.0"},
                "capabilities": {"experimentalApi": True}})
    rpc.send({"method": "initialized"})
    params, fork = thread_params(ctx, session_id, request.instructions, rpc.process, getattr(request, "prompt", ""),
                                 remote_files=remote_files)
    reply = rpc.request("thread/resume" if session_id else "thread/fork" if fork else "thread/start", params, timeout=60)
    rpc.thread_id = reply["thread"]["id"]
    if (not is_identifier(rpc.thread_id) or (session_id is not None and rpc.thread_id != session_id)
            or (fork and rpc.thread_id == fork)):
        raise failed("identity_mismatch")
    request.observers.session(rpc.thread_id)
    state.invalidate()
    keep_out_of_memories(rpc, ctx)


def run_appserver(request, env, *, remote_files=None):
    ctx, prompt, session_id = request.context, request.prompt, request.session_id
    if remote_files is None:
        target, config_error = remote_exec.remote_resolution(ctx)
        if config_error:
            raise remote_exec.RemoteConfigError(config_error)
        if target is not None:
            raise remote_exec.RemoteConfigError("远端执行配置未注入，拒绝以本机模式启动 Codex。")
    state = CodexReplyState(ctx.options, request.inputs.run_id, request.publish)
    rpc = None
    observe, control, callback = request.observers.process, request.observers.control, request.observers.event
    def event(kind, data, owner):
        return dispatch_structured_event(callback, kind, data, owner)
    adapter = None
    started = time.monotonic()
    turn_usage = CodexTurnUsage()
    generation_clock = None
    status, code, text = "failed", "transport_error", ""
    identity = cleanup = protection = False
    native_question = False
    paused_turn_id = ""
    legacy_exception = None
    failure_logged = False
    turn_sent = False
    try:
        # Bound before anything can fail, so that finally closes the server.
        rpc = AppServer(
            [*ctx.backend_cmd, "app-server", "--stdio", "-c", "agents.max_threads=4",
             *server_flags(ctx, remote=remote_files is not None)],
            ctx.workdir, env, **({"ctx": ctx} if device_of(ctx) else {}),
        )
        rpc.no_questions = limit(ctx) == CONSULT  # A 协作 ask asks nobody (backends/codex/turn.py).
        open_thread(rpc, request, state, observe, remote_files=remote_files)
        # Its own thread is never one of its subtasks (CodexEventAdapter.agents).
        adapter = CodexEventAdapter(lambda kind, data: event(kind, data, rpc), rpc.thread_id)
        generation_clock = ActiveGenerationClock()
        first_token_start = generation_clock.last
        start_turn(rpc, request, ctx, prompt, session_id, remote=remote_files is not None)
        turn_sent = True
        identity = True
        control(rpc)
        status, code, text, native_question, paused_turn_id, finished = read_turn(
            rpc, request, ctx, state, adapter, generation_clock, first_token_start, event, started, turn_usage, text)
        if finished:
            event("turn_finished", {}, rpc)
        if status == "failed" and getattr(rpc, "turn_error", None) is not None:
            # Only the run's log hears Codex's own words (app/turns/runs.py); the card shows them too, secrets hidden (said_words).
            event("backend_failure", turn_outcome.failure_data(status, code, stderr=logged_words(rpc.turn_error)), rpc)
            failure_logged = True
    except (JobCancelled, subprocess.TimeoutExpired) as exc:
        # Raised after the server is closed when the turn has no verified reply (the old protocol).
        status, code = turn_outcome.stopped_by(exc)
        legacy_exception = turn_outcome.old_protocol(exc, "codex app-server", ctx.timeout)
    except RpcError as exc:
        status, code = "failed", "storage_failed" if state.storage_failed else exc.code
        if code == "identity_mismatch":
            identity = False
    except Exception:
        status, code = "failed", turn_outcome.broken(state)
    finally:
        if rpc is not None:
            if adapter is not None:  # None before the thread opened: no subtasks to report.
                try:
                    adapter.publish_subtasks(time.time(), force=True)  # Display only, before trace_finished.
                except Exception:
                    pass
            status, code, cleanup, protection = close_turn(rpc, control, event, status, code)
            if status in ("failed", "timed_out") and not failure_logged:
                stderr_lines = []
                for line in list(getattr(rpc, "error_lines", ()) or ()) + list(getattr(rpc, "stderr_tail", ()) or ()):
                    if isinstance(line, str) and line.strip() and line not in stderr_lines:
                        stderr_lines.append(line)
                proc = getattr(rpc, "process", None)
                rc = proc.poll() if proc is not None and callable(getattr(proc, "poll", None)) else None
                data = turn_outcome.failure_data(
                    status, code, "turn" if turn_sent else "open",
                    rc=rc if type(rc) is int else None, stderr=stderr_lines,
                )
                event("backend_failure", data, rpc)
    sid = rpc.thread_id if rpc is not None and rpc.thread_id else session_id
    cancel = request.inputs.cancel_event
    if native_question and status == "completed" and not cancel.is_set():
        refused = paused_question_end(rpc, state, ctx, started, paused_turn_id, identity and cleanup and protection)
        if refused is None:
            return RunResult(text, sid, False)  # Paused question only; never a verified root final.
        status, code = refused
    if legacy_exception is not None and not state.enabled:
        raise legacy_exception
    # trace_finished went out with the controls (close_turn).
    result = state.finish(text, sid, status, code, identity=identity, cleanup=cleanup, protection=protection,
                          cancel_event=cancel)
    said = said_words(getattr(rpc, "turn_error", None)) if rpc is not None and status == "failed" else ""
    if not said and rpc is not None and status == "failed":
        # No turn error said why (the app server ended, a protocol fault): its last error line, else its exit code.
        lines = list(getattr(rpc, "error_lines", None) or ())
        code_of = rpc.process.poll() if getattr(rpc, "process", None) is not None else None
        said = said_of(lines[-1]) if lines else (f"codex app-server {code}，退出码 {code_of}" if type(code_of) is int else "")
    return turn_outcome.with_said(result, said)
