"""Antigravity (Google's ``agy`` CLI): Gemini and the other models of the owner's Google account, headless.

One turn is one ``agy --output-format stream-json --input-format stream-json`` process: the prompt goes
in as one ``user`` line on stdin, which is then closed, so agy ends after that turn. Its rows are one
``init`` (the conversation id, the native session), ``step_update`` rows (text deltas, tool steps) and one
``result`` with the turn's answer and status. ``--conversation <id>`` continues the topic's conversation.
agy signs in with the Google account it was logged in with on this machine (``agy`` once, interactively);
the Bridge never sees the token. It has no question a headless run can answer, so a task asks through
the checkpoint file like dsh and Pi; stdin takes text only, so images are given by their path (agy opens
them with its own read_file).

agy takes nothing into a running turn (another ``user`` line is a turn of its own, after this one), so a
supplement stops the turn and goes on with it: SIGINT ends agy at once with ``result.error`` "interrupted"
(its conversation keeps what was done; seen on 1.5.13), the commands it left running are stopped,
and the same conversation goes on in a new process with the supplement as its message (AgyControl). The
job's reply is the last process's answer.

agy prints nothing while its model request is out (it streams no thinking) and gives that request no idle timeout: a
stream its model service left open held the turn until the owner stopped it. StallWatch stops a process that printed
nothing for ``COVEY_AGY_STALL_MINUTES`` while none of its tool or subagent steps is under way, the same way, and the
conversation goes on with STALL_RESUMED, at most MAX_STALLS times a turn; the next one fails it as ``server_fault``.

The butler's turn (``options["mcp_config"]``, its Bridge tools) runs with a home of its own whose MCP config adds them
(backends/agy/home.py): agy reads MCP servers from one file in the home and from nowhere a turn could name. agy has no
system prompt flag either: an ordinary topic with the rules at system level (core/harness.py split_turn) runs with a
home of its own whose ``.gemini/GEMINI.md`` holds them, which each process puts in its system prompt; the turn's context
goes in CONTEXT_FILE of the topic and the message is the owner's words alone.

An extension's ``agy_turn`` hook (core/extensions.py) may give a turn on this machine the environment its first process
runs with and, when a process ends failed on a spent quota, a limit or a sign-in (SWITCHED), another one to go on in
(``switch``): the same conversation goes on there in a new process, at most MAX_SWITCHES times a turn, with SWITCH_RESUMED
when agy had taken the words in (its ``user_input`` step), else with the same words again, and the hook's line in 执行过程.
Which environments there are and when one is better is the extension's (several Google accounts, each a HOME of its own;
agy keeps a conversation in local files, so another account goes on with it); without one a turn runs as before.

On a device (``ctx.device``, docs/configuration.md 多设备) the process is the device's (core/process.py
stream_subprocess_lines with the turn's context): the device's own agy and Google sign-in, an environment from its profile,
the conversation kept there. A running turn there takes no supplement (``capabilities``, AgyControl: the SIGINT and the
process tree a supplement needs are this machine's), and its stderr stays on the device. The launch card's models are this
machine's ``agy models``.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
from pathlib import Path
import re
import os
import shlex
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import traceback

from covey.backends.agy import accounts, child_evidence, trajectory
from covey.backends.agy.custom_agents import BUILTIN_SUBAGENTS, custom_subagent
from covey.backends.agy.home import (STORES, PrivateHome, attachments_out_of_reach, home_config, store,
                                     write_consult_hooks, write_scratch_rules)
from covey.backends.agy.transcript import NoteWatch
from covey.core.harness import (BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec,
                                CONSULT, JobCancelled, LEAD, READ, TOOL_LIMIT, UUID_RE, for_device, split_turn)
from covey.core import env as cenv
from covey.core import agy_home, exec_targets, extensions, keychain, model_health, procfs
from covey.core.agy_home import ScratchHome
from covey.core.failure import said_of
from covey.core.file_lock import file_lock
from covey.core.process import device_of, is_owned, process_identity, stop_group, stream_subprocess_lines
from covey.core.process_env import child_process_env, process_device
from covey.core.protocol import retry_note
from covey.core.reply_state import ReplyState
from covey.core.result import MAX_REPLY_BYTES
from covey.core.state import read_object, update_json
from covey.core.steer import SteerRefused, keeps_running, refuse_steer, steer_text
from covey.core.steps import AnswerNotes, Steps
from covey.core.text import cut_middle, error_reason, redact, tool_detail
from covey.core.usage import TurnTokens

DEFAULT_MODEL = ""  # agy's own default (its saved /model, else the account's).
EFFORTS = ("low", "medium", "high", "xhigh", "max")
STDERR_LINES = 40
MODELS_SECONDS = 15  # Bound the periodic refresh of the local model menu.
# Gateway relay vars stripped before running native ``agy models`` and a native model's turn (native_env), so a
# leaked relay never lists unprefixed gateway slugs as native Google account models nor carries a native turn's requests.
_NATIVE_STRIP_ENV = (
    "AGY_LLM_GATEWAY_URL",
    "AGY_LLM_GATEWAY_API_KEY",
    "AGY_LLM_GATEWAY_MODEL",
    "AGY_LLM_GATEWAY_EXTRA_HEADERS",
)


def native_env(env):
    """``env`` without the gateway relay's variables (_NATIVE_STRIP_ENV): one a turn or a shell of the Bridge's left
    behind would send a native model's requests (or its catalog probe) through a relay that is not its own, which
    answers 404 for good. A gateway model's turn sets its own after this."""
    return {k: v for k, v in env.items() if k not in _NATIVE_STRIP_ENV}
# What agy's error says when the turn failed for the account, not the task (its own words, matched loosely).
REGION_RE = re.compile(
    r"location is not supported|region.{0,24}not supported|country.{0,24}not supported|"
    r"unsupported_country_region|not (?:currently )?available in your (?:location|region|country)|"
    r"eligibility check failed.{0,120}(?:location|region|country)",
    re.I,
)
# Transient proxy/network timeout during OAuth/token handshake (must carry explicit transport/network timeout
# evidence; bare "authentication failed or timed out" stays authentication_error to preserve logged-out & multi-account
# switching semantics).
AUTH_TIMEOUT_RE = re.compile(
    r"(?:authentication\s+failed\s+or\s+timed\s+out|auth\w*\s+timed?\s*out)[^\n]{0,120}"
    r"(?:i/o timeout|tls handshake timeout|context deadline exceeded|dial tcp|proxy|connection reset|connection refused)"
    r"|(?:i/o timeout|tls handshake timeout|context deadline exceeded|dial tcp|proxy)[^\n]{0,120}oauth"
    r"|oauth[^\n]{0,120}(?:i/o timeout|tls handshake timeout|context deadline exceeded|dial tcp|proxy|connection reset|connection refused)",
    re.I,
)
# Broader transient OAuth/TLS timeout signature: only turns authentication_error -> server_fault when local
# agy_home.signed_in(env) confirms credentials are present (so genuine sign-outs stay authentication_error).
AUTH_TRANSIENT_RE = re.compile(
    r"authentication\s+failed\s+or\s+timed\s+out|tls\s+handshake\s+timeout|"
    r"oauth2\.googleapis\.com[^\n]{0,160}(?:timeout|timed?\s*out|deadline|eof|reset|refused|unreachable)",
    re.I,
)
# Explicit interactive login prompt from agy: always a genuine sign-out, never a transient network timeout.
LOGIN_PROMPT_RE = re.compile(
    r"please visit the url to log in|run ['\"]?agy['\"]? to log in|accounts\.google\.com/o/oauth2/auth",
    re.I,
)
AUTH_RE = re.compile(r"authenticat|sign(ed)? ?in|log(ged)? ?in|unauthori[sz]ed|\b401\b|credential", re.I)
LIMIT_RE = re.compile(r"\b429\b|rate.?limit|resource.?exhausted|too many requests|"
                      r"(?:model[_ ])?capacity[_ ]exhausted|no capacity available", re.I)
QUOTA_RE = re.compile(r"quota|credits?\b.*(exhausted|insufficient|out)|out of credits|usage limit|"
                      r"exhausted your capacity", re.I)
# A quota that comes back by itself, as Google words one ("Your quota will reset after 2h31m10s", "… per minute", "model
# … is out of quota until <time>"), or a gateway's quota of tokens or requests a minute (Ark through AGY_LLM_GATEWAY_URL:
# "429: TPM quota exhausted. No spare capacity…", 7 turns failed for good on it 11-30 to 12-01, T1167): a limit,
# retried like one, not a spent one.
WINDOW_RE = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in|at|on)\b|\btry again (?:in|after|at)\b|"
                       r"\bretry (?:after|in)\b|per minute|\buntil\s+\d|\b[TR]PM\b", re.I)
# A passing server fault: Google's status names as agy prints them ("UNAVAILABLE (code 503): …"; upper case only, so
# "internal" in a sentence is none), and the words of an overload or a dropped connection (agy's own "There was a
# network issue connecting to the server, please try again." among them).
FAULT_CODES = re.compile(r"\b(?:UNAVAILABLE|INTERNAL|DEADLINE_EXCEEDED)\b|\(code 50[0234]\)")
# "stream error" as a word of its own: a gateway's "Upstream error (400): … Unsupported mime_type 'video/mp4'" is its
# upstream refusing the request, which a retry sends again as it was.
FAULT_RE = re.compile(r"\b50[0234] (?:internal|bad gateway|service unavailable|gateway time-?out)|overloaded|"
                      r"high demand|temporarily unavailable|service unavailable|connection reset|\beconnreset\b|"
                      r"broken pipe|unexpected eof|\bgoaway\b|i/o timeout|tls handshake timeout|deadline exceeded|"
                      r"\bstream (?:error|closed|disconnected|ended)|network (?:issue|error)|"
                      r"failed to start conversation|empty conversation id", re.I)
# Google's NOT_FOUND once the conversation is under way: a passing fault of its server, retried once in the same
# conversation (``lost_midway``). Before the conversation began it stays what the turn said.
LOST_MIDWAY_RE = re.compile(r"\bNOT_FOUND\b|\(code 404\)")
# Google's INVALID_ARGUMENT that names no reason, once the conversation is under way: one request lost, resumed once
# in the same conversation (``lost_midway``); a second one ends as root_failed (never auto-retried). A 400 that names
# its reason (tool schema, context window, region, unsupported mime_type) stays as it is and is never retried.
BARE_400_RE = re.compile(r"\bINVALID_ARGUMENT \(code 400\): Request contains an invalid argument\."
                         r"(?=[ \t]*(?:\(response may be truncated\))?[ \t]*(?:$|\"))", re.M)
CODE_400_RE = re.compile(r"\(code 400\)")
NOT_FOUND, BARE_400 = "not_found", "bare_400"
BARE_400_EXHAUSTED = "bare_400_exhausted"
# A turn whose last reply was cut off on its way (StreamRows.truncated): agy said SUCCESS and exited 0, but the
# model's stream closed early and the tool call it was writing never ran. ``stream_outcome``'s code alone (a process
# that exited otherwise stays what the exit says); ``run_stream`` goes on once in the same conversation, as after a
# request ``lost_midway`` names, and, cut off again, ends the turn as server_fault. Never a code of the job record.
STREAM_TRUNCATED = "stream_truncated"
# agy's AGY_ERROR line names the request that failed ("error_id":"<trajectory>-<step>"): its step number is no status
# code (e.g. step 401 or 429). Stripped when scanning errors; shown on the failure card as 报错号 (``error_id``).
ERROR_ID_RE = re.compile(r'"error_id"\s*:\s*"([^"]*)"')
LINE_CHARS, LINE_TAIL = 400, 120
INVALID_ARG_RE = re.compile(r"invalid model|not supported|unknown flag|unknown option|invalid argument", re.I)
STARTUP_DELAYS = (1.5, 3.0, 5.0)
# A safety block (Gemini's finish reasons and policy words): never a limit or a fault, whatever else the error says.
POLICY_RE = re.compile(r"\bsafety\b|prohibited.?content|blocklist|recitation|\bspii\b|violat|usage polic|"
                       r"content polic|acceptable use|flagged", re.I)
# The model is not the account's, not with this budget, or no longer anyone's (T872).
MODEL_RE = re.compile(r"invalid model selection|unknown model key|model not found|not recognized as a known model", re.I)
MODEL_NOT_RECOGNIZED_RE = re.compile(r"model\s+([A-Za-z0-9_.:/-]+)\s+is\s+not\s+recognized(?:\s+as\s+a\s+known\s+model)?", re.I)
CATALOG_TTL_SECONDS = 3600
REFRESH_HINT_FILE = ".agy-refresh-hint"
# Transient AGY model-mapping glitches (cold-start or remote catalog race), excluding deterministic effort mismatches.
TRANSIENT_MODEL_MAP_RE = re.compile(r"unknown model key|MODEL_PLACEHOLDER_\w+|model mapping|failed to resolve model", re.I)
EFFORT_MISMATCH_RE = re.compile(r"--effort\s+is\s+not\s+supported", re.I)
# agy refusing the model or its effort before its conversation began: the model catalog it fetched at start may lack
# the model's efforts for a moment. Checked strictly AFTER the 05b80e40c Available models: omission guard so a genuinely
# absent model fails fast as model_unavailable instead of retrying.
UNSTARTED_MODEL_MAP_RE = re.compile(r"invalid model selection|--effort\s+is\s+not\s+supported", re.I)
LONG_RESET = 6 * 3600  # A quota back later than this is a spent one, not a passing limit (app/auto_retry.py MAX_RESET_WAIT).
RESET_RE = re.compile(r"\b(?:reset|refresh)\w*\s+(?:after|in)\s+((?:\d+\s*[dhms]\s*)+)", re.I)
UNSAID = ("root_failed", "process_exit", "root_incomplete", "output_missing")  # Codes that say nothing of their own.
RETRIED = ("rate_limited", "server_fault")  # What app/auto_retry.py retries, of what error_code says.
# A whole page written in one tool call takes the model minutes to generate and can hit a model stream cut off that
# agy takes for whole (StreamRows.truncated). Added only to ordinary topic turns on agy.
BACKGROUND_JOBS = (
    "递归检索限定目录并设超时。跨轮长作业用短脚本通过 subprocess.Popen 启动，设 start_new_session=True、"
    "stdin=DEVNULL、stdout 指向日志、stderr=STDOUT。记录 PID，确认存活和日志后立即退出脚本，"
    "别让长作业留在 run_command 后台，否则会挡住答复和自动回看登记。"
)
WRITE_IN_PARTS = "超过约 300 行或 20 KB 的文件，先写骨架，再分几次追加或编辑，不要在一次工具调用里写完。"
NOT_LOGGED_IN = ("Antigravity 还没有登录：在运行机器人的账号下执行一次 agy，选 Google OAuth 登录"
                 "（远程机器上打开它给的链接、把授权码贴回终端），再重试本轮。")
# A project lead's turn (core/harness.py LEAD): agy's own deny rules for this run alone (``--settings`` is never saved): no
# file written, no command run, no URL read; its reading tools and its MCP tools (the Bridge's) stay. Seen on agy 1.5.14 with
# --dangerously-skip-permissions: write_file and a shell command were refused ("Matches user-configured deny rule"), a
# Bridge tool answered and a file was read.
READ_ONLY_SETTINGS = {"permissions": {"deny": [
    "write_file(*)", "write_to_file(*)", "edit_file(*)", "replace_file_content(*)",
    "multi_replace_file_content(*)", "command(*)", "read_url(*)",
]}}
# Council guest turns (app/model_council.py): also deny web search, subagents, workflows, timers and background tasks
# so guests answer directly from the prompt and context pack instead of looping on search_web or hitting command deny walls.
COUNCIL_READ_ONLY_SETTINGS = {"permissions": {"deny": [
    *READ_ONLY_SETTINGS["permissions"]["deny"],
    "search_web(*)", "invoke_subagent(*)", "define_subagent(*)",
    "run_workflow(*)", "schedule(*)", "manage_task(*)",
]}}
HELD = (LEAD, READ, CONSULT)
OUTSIDE = {"allowNonWorkspaceAccess": True}
# A session with the rules at system level gets the turn's context in this file of its topic (core/harness.py split_turn).
CONTEXT_FILE = "agy-turn.md"
AUTO_COMPACT_ENV = "COVEY_AGY_AUTO_COMPACT_TOKENS"
AGY_AUTO_COMPACT_ENV = "AGY_CLI_AUTO_COMPACT_OVERRIDE"
DEFAULT_AUTO_COMPACT_TOKENS = 400_000


def auto_compact_tokens(environ=None) -> int:
    """COVEY_AGY_AUTO_COMPACT_TOKENS: token threshold passed to agy as AGY_CLI_AUTO_COMPACT_OVERRIDE.
    DEFAULT_AUTO_COMPACT_TOKENS (400000) when unset or not a whole number; <=0 disables injection."""
    raw = str(cenv.get(AUTO_COMPACT_ENV, "", environ) or "").strip()
    if not raw:
        return DEFAULT_AUTO_COMPACT_TOKENS
    try:
        tokens = int(raw)
    except ValueError:
        return DEFAULT_AUTO_COMPACT_TOKENS
    return max(0, tokens)


def with_auto_compact_env(env: dict[str, str], environ=None) -> dict[str, str]:
    """Attach AGY_CLI_AUTO_COMPACT_OVERRIDE for an agy conversation process unless already set in ``env``
    or disabled by COVEY_AGY_AUTO_COMPACT_TOKENS=0."""
    if str(env.get(AGY_AUTO_COMPACT_ENV) or "").strip():
        return env
    tokens = auto_compact_tokens(environ)
    if tokens <= 0:
        return env
    return {**env, AGY_AUTO_COMPACT_ENV: str(tokens)}


def auto_compact_enabled(ctx=None, environ=None) -> bool:
    """Whether agy native auto-compaction is active for ``ctx`` (via COVEY_AGY_AUTO_COMPACT_TOKENS or
    an explicit AGY_CLI_AUTO_COMPACT_OVERRIDE in the target execution environment)."""
    if auto_compact_tokens(environ) > 0:
        return True
    if ctx is not None and device_of(ctx):
        dev = process_device(ctx)
        dev_env = (dev.get("env") if isinstance(dev, dict) else None) or {}
        return bool(str(dev_env.get(AGY_AUTO_COMPACT_ENV) or "").strip())
    source = os.environ if environ is None else environ
    return bool(str(source.get(AGY_AUTO_COMPACT_ENV) or "").strip())

AGY_SPEC = HarnessSpec(
    name="agy", title="Antigravity", prompt_agent_name="Antigravity", idempotency_prefix="agy-lark",
    env_prefix="COVEY_AGY", state_dir_name="agy-bridge", session_filename="agy_session_id",
    session_pattern=UUID_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None)  # The Codex Harness's profile.


def native_home():
    """Where agy keeps its settings, conversations and logs."""
    return Path.home() / ".gemini" / "antigravity-cli"


_TOKEN_READ_MAX = 65536


def _token_file_state(path: Path) -> tuple[str, tuple | None]:
    """Inspect one OAuth token path (following symlinks):
    - ("valid", (name, mtime_ns, size, sha256_prefix)) when readable with non-whitespace content;
    - ("transient_empty", None) when the path is a dangling symlink (ENOENT), empty (0 bytes / whitespace), or
      vanishes mid-read;
    - ("missing", None) when no file or symlink exists at ``path``.
    """
    is_link = path.is_symlink()
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return ("transient_empty" if is_link else "missing"), None
    except OSError:
        return "transient_empty", None
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        return "transient_empty", None
    try:
        with path.open("rb") as handle:
            head = handle.read(_TOKEN_READ_MAX)
    except OSError:
        return "transient_empty", None
    if not head.strip():
        return "transient_empty", None
    digest = hashlib.sha256(head).hexdigest()[:16]
    return "valid", (path.name, st.st_mtime_ns, st.st_size, digest)


def _env_credential_state(env: dict) -> tuple[str, tuple | None]:
    """Classify local credentials in ``env``:
    - ("valid", (env_flags, valid_files)): non-empty env auth or at least one readable non-empty token file
      (or macOS Keychain installation_id);
    - ("transient_empty", None): no valid credential readable, and at least one token path is a dangling symlink
      or empty/unreadable file;
    - ("missing", None): no env auth and no token files or symlinks exist.
    """
    env_flags = tuple(bool(str(env.get(name) or "").strip()) for name in agy_home.SIGN_IN_ENV)
    cli_dir = agy_home.real_home(env) / agy_home.GEMINI / agy_home.CLI
    valid_files = []
    saw_transient_empty = False
    for name in agy_home.TOKENS:
        state, entry = _token_file_state(cli_dir / name)
        if state == "valid":
            valid_files.append(entry)
        elif state == "transient_empty":
            saw_transient_empty = True
    if any(env_flags) or valid_files:
        return "valid", (env_flags, tuple(valid_files))
    if sys.platform == "darwin":
        state, entry = _token_file_state(cli_dir / "installation_id")
        if state == "valid":
            return "valid", (env_flags, (entry,))
        if state == "transient_empty":
            saw_transient_empty = True
    if saw_transient_empty:
        return "transient_empty", None
    return "missing", None


class AntigravitySessionStore:
    def sessions_dir(self, workdir):
        return native_home() / "conversations"

    def transcript(self, workdir, session_id):
        """The conversation's database: in its topic's directory (backends/agy/home.py ``store``), else the shared one."""
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            return None
        own = sorted((native_home().parent / STORES).glob(f"*/conversations/{session_id}*"))
        return next(iter(own + sorted(self.sessions_dir(workdir).glob(f"{session_id}*"))), None)


# agy's tools by the step names the cards know (core/protocol.py STEP_TITLES); any other shows as it is. agy 1.5 renamed some
# (write_file, edit_file); its timer (schedule: wait DurationSeconds, then go on with Prompt), its plan (update_steps) and its
# background commands (manage_task) are named for what they do.
TOOL_NAMES = {"run_command": "bash", "view_file": "read", "read_file": "read", "view_file_outline": "read", "view_code_item": "read",
              "write_to_file": "write", "write_file": "write", "replace_file_content": "edit", "multi_replace_file_content": "edit",
              "edit_file": "edit", "grep_search": "grep", "find_by_name": "glob", "list_dir": "glob", "read_url_content": "webfetch",
              "search_web": "websearch", "invoke_subagent": "agent", "schedule": "定时等待", "update_steps": "更新计划",
              "manage_task": "后台任务", "define_subagent": "定义子 agent"}
# A define_subagent or invoke_subagent step about a custom agent (backends/agy/custom_agents.py): what its line in 执行过程
# leads with, since agy bills that agent's requests at four times the quota (antigravity-cli#1890).
CUSTOM_AGENT_WORDS = "自定义 agent「{name}」，按 4 倍扣额度"
# Where agy keeps a conversation under a HOME: one SQLite database each, ``<id>.db`` (``tool_summary``).
CONVERSATIONS = Path(".gemini") / "antigravity-cli" / "conversations"
# agy's states that end a step. Besides DONE, agy 1.5.20 ends a tool that failed ERROR (with tool_info.error, "file does
# not exist") and one whose command was stopped CANCELED; INVALID ends an unknown/rejected tool call; the others are the
# ending words its binary has. Only DONE without an error is a success (T1051). Any other state keeps its step under way;
# a state neither here nor ACTIVE is logged once.
ENDED = frozenset({"DONE", "ERROR", "INVALID", "CANCELED", "CANCELLED", "FAILED", "INTERRUPTED", "HALTED"})
_new_states = set()


def ended(state) -> bool:
    """Whether a step_update's ``state`` ends its step (``ENDED``); a row without one does not."""
    state = str(state or "")
    if state and state not in ENDED and state != "ACTIVE" and state not in _new_states:
        _new_states.add(state)
        logging.getLogger(__name__).warning("agy step state %r not seen before: its step is taken as still under way",
                                            state)
    return state in ENDED


SUMMARY_ROWS = 8  # Rows before a tool step's own looked at for its call: one model response may call several tools.
SUMMARY_BYTES = 262144  # Of a row's payload, read for its calls.
SUMMARY_TRIES = 64  # JSON objects tried in a row's payload.


def tool_summary(home, conversation, index, parameters):
    """What agy's model said a tool call is for, its ``toolSummary`` (the bridge rules ask for it in the owner's language,
    app/prompts.py LANGUAGE_RULE), which agy's stream-json leaves out of the call's ``parameters``: on 1.5.14 a run_command
    streams its CommandLine alone while the call carries toolSummary and WaitMsBeforeAsync (2026-11-24 T738: 1753 of 1807
    run_command calls in this machine's latest conversations had one). Read from the call as agy keeps it on this machine:
    ``<home>/.gemini/antigravity-cli/conversations/<conversation>.db``, table ``steps``, whose ``idx`` is the stream's
    step_index and whose ``step_payload`` holds the call's arguments as a JSON object; the call is the object there with a
    toolSummary whose values are the streamed ``parameters`` (none streamed: the step's own row only). Read only, with a
    short wait for agy's lock, and only to say what a step is for: None for anything it cannot read or find, a format agy
    no longer has among them, and the step keeps what it streamed."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation) or type(index) is not int:
        return None
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    wanted = {str(key): value for key, value in (parameters or {}).items()} if isinstance(parameters, dict) else {}
    try:
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            rows = db.execute("SELECT step_payload FROM steps WHERE idx BETWEEN ? AND ? ORDER BY idx DESC",
                              (index if not wanted else index - SUMMARY_ROWS, index)).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return None
    decoder = json.JSONDecoder()
    for (payload,) in rows:
        if not isinstance(payload, (bytes, bytearray)):
            continue
        text = bytes(payload[:SUMMARY_BYTES]).decode("utf-8", "replace")
        at, tried = text.find('{"'), 0
        while at != -1 and tried < SUMMARY_TRIES:
            tried += 1
            try:
                found = decoder.raw_decode(text, at)[0]
            except ValueError:
                found = None
            said = found.get("toolSummary") if isinstance(found, dict) else None
            if isinstance(said, str) and said.strip() and all(str(found.get(key)) == str(value) for key, value in wanted.items()):
                return " ".join(said.split())[:160]
            at = text.find('{"', at + 2)
    return None


def _scan_json_objects(payload: bytes, *, max_bytes: int = SUMMARY_BYTES, max_tries: int = SUMMARY_TRIES) -> list[dict]:
    if not isinstance(payload, (bytes, bytearray)):
        return []
    text = bytes(payload[:max_bytes]).decode("utf-8", "replace")
    decoder = json.JSONDecoder()
    found, at, tried = [], text.find("{"), 0
    while at != -1 and tried < max_tries:
        tried += 1
        try:
            obj = decoder.raw_decode(text, at)[0]
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            found.append(obj)
        at = text.find("{", at + 1)
    return found


def subagent_invoke_info(home, conversation, index) -> dict | None:
    """Read an invoke_subagent step's Prompt, Role, TypeName and created conversationId from agy's local WAL db."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation) or type(index) is not int:
        return None
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    try:
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute("SELECT step_payload FROM steps WHERE idx = ?", (index,)).fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return None
    if not row or not isinstance(row[0], (bytes, bytearray)):
        return None
    out = {}
    for obj in _scan_json_objects(row[0]):
        if isinstance(obj.get("Prompt"), str) and obj["Prompt"].strip() and not out.get("prompt"):
            out["prompt"] = obj["Prompt"].strip()
        if isinstance(obj.get("Role"), str) and obj["Role"].strip() and not out.get("role"):
            out["role"] = obj["Role"].strip()
        if isinstance(obj.get("TypeName"), str) and obj["TypeName"].strip() and not out.get("type_name"):
            out["type_name"] = obj["TypeName"].strip()
        cid = obj.get("conversationId") or obj.get("conversation_id")
        if isinstance(cid, str) and UUID_RE.fullmatch(cid) and not out.get("conversation_id"):
            out["conversation_id"] = cid
    return out or None


def subagent_message_info(home, conversation, index) -> dict | None:
    """Read a system_message step's sender subagent conversationId and message body from agy's local WAL db."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation) or type(index) is not int:
        return None
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    try:
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute("SELECT step_payload FROM steps WHERE idx = ?", (index,)).fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return None
    if not row or not isinstance(row[0], (bytes, bytearray)):
        return None
    payload = row[0]
    sender, content = child_evidence.envelope(payload)
    if not sender:
        return None
    command = child_evidence.COMMAND.match(content)
    if command:
        return {"command_id": command[1]}
    message = content
    status = ""
    if content.startswith("{"):
        try:
            obj, _ = json.JSONDecoder().raw_decode(content)
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict):
            msg = obj.get("Message") or obj.get("message")
            if isinstance(msg, str) and msg.strip():
                message = msg.strip()
                status = str(obj.get("Status") or obj.get("status") or "").lower()
    return {"conversation_id": sender, "message": message, "status": status}


SERVERS_OPEN, SERVERS_CLOSE = b"<mcp_servers>", b"</mcp_servers>"
PROMPT_SNAPSHOT_MARKERS = (b"<identity>", b"<user_information>", b"<guidelines>", SERVERS_OPEN)
GEN_ROWS = 16
CLI_LOG_TAIL_BYTES = 65536
CLI_LOG_HEAD_BYTES = 8192
CLI_LOG_SCAN_LIMIT = 20
CLI_LOG_MAX_LINES = 8
CLI_LOG_PID_RE = re.compile(r'Starting language server process with pid\s+(\d+)\b')
# Covey-injected MCP servers essential to a turn's role (butler/project lead or remote exec): missing mount triggers
# one side-effect-free retry with a fresh private home.
CRITICAL_MCP_SERVERS = frozenset({"bridge", "win_exec"})
# Fail-closed allowlist of strictly read-only tools that never produce external side effects before an MCP retry.
MCP_RETRY_SAFE_TOOLS = frozenset({
    "read", "search", "glob", "grep",
    "read_file", "view_file", "view_file_outline", "view_code_item",
    "list_dir", "find_by_name", "grep_search",
    "list_resources", "read_resource",
})
MCP_UNKNOWN_CALL_RE = re.compile(r'unknown tool:\s*["\']?call_mcp_tool["\']?', re.I)
MCP_SERVER_NOT_ALLOWED_RE = re.compile(r'\bserver\s+["\']?([A-Za-z0-9_.-]+)["\']?\s+is not allowed\b', re.I)
MCP_SERVER_RUNTIME_ERR_RE = re.compile(
    r'\bmcp\s+server\s+["\']?([A-Za-z0-9_.-]+)["\']?\s+'
    r'(?:not found|not connected|unavailable|disabled|failed|timed out|closed|terminated|not allowed)\b',
    re.I,
)
MCP_DIRECT_UNKNOWN_RE = re.compile(r'unknown tool:\s*["\']?mcp_+([A-Za-z0-9-]+)_+[A-Za-z0-9_.-]+["\']?', re.I)
MCP_STDERR_ERR_RE = re.compile(
    r'(?:'
    r'\bmcp(?:_manager|\s+server|\s+client|\s+tool|\s+config)\b.*?'
    r'(?:fail|error|timeout|timed out|refus|closed|terminat|invalid|not allowed|not found|handshake|disconnect|eof|crash|exit)'
    r'|(?:fail|error|timeout|timed out|refus|closed|terminat|invalid|handshake).*?\bmcp(?:_manager|\s+server|\s+client|\s+config)\b'
    r'|fetchAdminControls.*?(?:fail|timeout|error)'
    r'|loadCodeAssist.*?(?:TLS handshake timeout|timeout|deadline exceeded)'
    r'|\bserver\s+["\']?[A-Za-z0-9_.-]+["\']?\s+is not allowed\b'
    r')',
    re.I,
)


def listed_in_prompt(block, server):
    """The tools ``block`` (the text of a ``<mcp_servers>`` block) names under the line "# ``server``"; None when absent."""
    lines = [line.strip() for line in block.splitlines()]
    if f"# {server}" not in lines:
        return None
    names = set()
    for line in lines[lines.index(f"# {server}") + 1:]:
        if line.startswith("#") or line.startswith("</"):
            break
        if line and line not in ("Eager:", "Lazy:"):
            names.add(line)
    return names


def latest_gen_idx(home, conversation) -> int | None:
    """Highest ``gen_metadata.idx`` recorded for ``conversation`` before a process starts; None if unavailable."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation):
        return None
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    try:
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute("SELECT MAX(idx) FROM gen_metadata").fetchone()
            return int(row[0]) if row and row[0] is not None else None
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None


def inspect_prompt_mcp(home, conversation, required_servers=(), listed=None, *, min_gen_idx=None) -> dict:
    """Verify ``required_servers`` (lazy or eager) and optional ``listed`` ({server: [tool]}) against the latest
    full prompt snapshot in ``conversation``'s ``gen_metadata`` written after ``min_gen_idx``."""
    out = {"checked": False, "has_block": None, "missing_servers": [], "missing_tools": {}}
    required = tuple(str(s) for s in (required_servers or ()) if s)
    listed = dict(listed or {})
    if not home or (not required and not listed) or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation):
        return out
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    snapshot = None
    try:
        if not path.is_file():
            return out
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            if min_gen_idx is not None:
                rows = db.execute(
                    "SELECT data FROM gen_metadata WHERE idx > ? ORDER BY idx DESC LIMIT ?",
                    (int(min_gen_idx), GEN_ROWS),
                ).fetchall()
            else:
                rows = db.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT ?", (GEN_ROWS,)).fetchall()
            for (data,) in rows:
                if not isinstance(data, (bytes, bytearray)):
                    continue
                if any(marker in data for marker in PROMPT_SNAPSHOT_MARKERS):
                    snapshot = data
                    break
    except (sqlite3.Error, OSError, ValueError):
        return out
    if snapshot is None:
        return out
    out["checked"] = True
    at = snapshot.rfind(SERVERS_OPEN)
    if at < 0:
        out["has_block"] = False
        out["missing_servers"] = list(required)
        out["missing_tools"] = {server: list(names) for server, names in listed.items() if names}
        return out
    end = snapshot.find(SERVERS_CLOSE, at)
    block = bytes(snapshot[at:end if end >= 0 else None]).decode("utf-8", "replace")
    out["has_block"] = True
    missing_servers = []
    for server in required:
        named = listed_in_prompt(block, server)
        if not named:
            missing_servers.append(server)
    out["missing_servers"] = missing_servers
    missing_tools = {}
    for server, names in listed.items():
        named = listed_in_prompt(block, server)
        gone = [name for name in names if named is None or name not in named]
        if gone:
            missing_tools[server] = gone
    out["missing_tools"] = missing_tools
    return out


def left_out(home, conversation, listed):
    """Of ``listed`` ({server: [tool]}), the tools agy did not give its model in ``conversation``'s latest request."""
    return inspect_prompt_mcp(home, conversation, listed=listed)["missing_tools"]


def _extract_mcp_runtime_errors(text: str) -> list[str]:
    """Pull definitive MCP mount/tool rejection messages out of a step error string or protobuf blob."""
    if not text:
        return []
    found = []
    for pattern in (MCP_UNKNOWN_CALL_RE, MCP_SERVER_NOT_ALLOWED_RE, MCP_SERVER_RUNTIME_ERR_RE, MCP_DIRECT_UNKNOWN_RE):
        for match in pattern.finditer(text):
            snip = cut_middle(redact(" ".join(match.group(0).split())), 200, 60)
            if snip and snip not in found:
                found.append(snip)
    return found


def db_mcp_step_errors(home, conversation, step_indices=None, *, resumed: bool = False) -> list[str]:
    """Read definitive MCP tool rejection errors from ``conversation``'s SQLite ``steps`` table for this turn only."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation):
        return []
    if resumed and not step_indices:
        return []
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    found = []
    try:
        if not path.is_file():
            return []
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            if step_indices:
                indices = sorted({int(i) for i in step_indices if type(i) is int})
                if not indices:
                    return []
                placeholders = ",".join("?" for _ in indices)
                rows = db.execute(
                    f"SELECT error_details FROM steps WHERE idx IN ({placeholders}) AND error_details IS NOT NULL",
                    indices,
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT error_details FROM steps WHERE error_details IS NOT NULL ORDER BY idx ASC"
                ).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return []
    for (raw,) in rows:
        if not raw:
            continue
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        for item in _extract_mcp_runtime_errors(text):
            if item not in found:
                found.append(item)
    return found


def schema_dir_fresh(home, server: str, started_at: float) -> bool:
    """Whether ``<home>/.gemini/antigravity-cli/mcp/<server>/*.json`` has at least one schema written for this turn."""
    if not home or not server or "/" in server or "\\" in server or server in (".", ".."):
        return False
    mcp_dir = Path(home) / ".gemini" / "antigravity-cli" / "mcp" / server
    try:
        if not mcp_dir.is_dir():
            return False
        floor = float(started_at or 0.0) - 1.0
        with os.scandir(mcp_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                try:
                    if entry.stat().st_mtime >= floor:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def mcp_stderr_lines(stderr) -> list[str]:
    """Redacted stderr lines naming MCP initialization/handshake/connection failures or admin-controls timeouts."""
    found = []
    for line in str(stderr or "").splitlines():
        if not line.strip() or "oauth2" in line:
            continue
        if MCP_STDERR_ERR_RE.search(line):
            cleaned = cut_middle(redact(line.strip()), LINE_CHARS, LINE_TAIL)
            if cleaned not in found:
                found.append(cleaned)
    return found[-STDERR_LINES:]


def _read_cli_log_head_tail(path: Path, size: int) -> tuple[str, str]:
    with path.open("rb") as handle:
        head = handle.read(CLI_LOG_HEAD_BYTES).decode("utf-8", "replace")
        if size <= CLI_LOG_TAIL_BYTES:
            if size <= CLI_LOG_HEAD_BYTES:
                return head, head
            handle.seek(0)
            tail = handle.read(CLI_LOG_TAIL_BYTES).decode("utf-8", "replace")
            return head, tail
        handle.seek(size - CLI_LOG_TAIL_BYTES)
        tail = handle.read(CLI_LOG_TAIL_BYTES).decode("utf-8", "replace")
        return head, tail


def _select_cli_log(home, started_at: float, *, pid: int | None = None, conversation: str = "") -> tuple[Path, str] | None:
    """Pick the active agy CLI log for this process: prefer ``log/cli-*.log`` matching ``pid`` / ``conversation`` /
    private home path (avoiding concurrent agy processes), then latest recent ``log/cli-*.log`` without a conflicting
    PID, and finally fall back to ``cli.log``."""
    cli_dir = Path(home) / ".gemini" / "antigravity-cli"
    floor = float(started_at or 0.0) - 1.0
    candidates: list[tuple[float, int, Path]] = []
    log_dir = cli_dir / "log"
    try:
        if log_dir.is_dir():
            with os.scandir(log_dir) as entries:
                for entry in entries:
                    if not (entry.name.startswith("cli-") and entry.name.endswith(".log")):
                        continue
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    if st.st_mtime >= floor:
                        candidates.append((st.st_mtime, st.st_size, Path(entry.path)))
    except OSError:
        pass
    candidates.sort(key=lambda item: item[0], reverse=True)
    candidates = candidates[:CLI_LOG_SCAN_LIMIT]

    fallback_log = cli_dir / "cli.log"
    try:
        st_fb = fallback_log.stat()
        if st_fb.st_mtime >= floor:
            candidates.append((st_fb.st_mtime, st_fb.st_size, fallback_log))
    except OSError:
        pass

    if not candidates:
        return None

    pid_str = str(int(pid)) if isinstance(pid, int) and pid > 0 else ""
    conv = str(conversation or "").strip() if isinstance(conversation, str) and UUID_RE.fullmatch(conversation) else ""
    home_marker = str(Path(home)) if home else ""
    best_unclaimed: tuple[Path, str] | None = None

    for _mtime, size, path in candidates:
        try:
            head, tail = _read_cli_log_head_tail(path, size)
        except OSError:
            continue
        pid_match = CLI_LOG_PID_RE.search(head)
        log_pid = pid_match.group(1) if pid_match else ""
        if pid_str and log_pid == pid_str:
            return path, tail
        if conv and (conv in head or conv in tail):
            return path, tail
        if home_marker and f"CLI app data directory: {home_marker}" in head:
            return path, tail
        # Never attribute a log explicitly owned by a different PID to this process.
        if pid_str and log_pid and log_pid != pid_str:
            continue
        if best_unclaimed is None:
            best_unclaimed = (path, tail)
    return best_unclaimed


def cli_log_mcp_lines(home, started_at: float, *, pid: int | None = None, conversation: str = "") -> list[str]:
    """Best-effort redacted MCP/admin-controls error lines from agy's active ``log/cli-*.log`` (or ``cli.log``
    fallback) written during this turn."""
    if not home or not started_at:
        return []
    picked = _select_cli_log(home, started_at, pid=pid, conversation=conversation)
    if picked is None:
        return []
    _path, chunk = picked
    found = []
    for line in chunk.splitlines():
        if not line.strip() or "oauth2" in line or "Not reloading plugin MCP servers" in line:
            continue
        if MCP_STDERR_ERR_RE.search(line):
            cleaned = cut_middle(redact(line.strip()), LINE_CHARS, LINE_TAIL)
            if cleaned not in found:
                found.append(cleaned)
    return found[-CLI_LOG_MAX_LINES:]


def missing_servers_from_errors(required_servers, runtime_errors, stderr_errors=(), schema_fresh=None) -> list[str]:
    """Infer which ``required_servers`` failed to mount based on runtime tool rejections or explicit stderr failures."""
    required = tuple(str(s) for s in (required_servers or ()) if s)
    if not required:
        return []
    req_set = set(required)
    missing = []

    def add(name):
        if name in req_set and name not in missing:
            missing.append(name)

    for err in runtime_errors or ():
        if MCP_UNKNOWN_CALL_RE.search(err):
            for srv in required:
                add(srv)
            continue
        for pat in (MCP_SERVER_NOT_ALLOWED_RE, MCP_SERVER_RUNTIME_ERR_RE, MCP_DIRECT_UNKNOWN_RE):
            for match in pat.finditer(err):
                add(match.group(1))
    fresh_map = dict(schema_fresh or {})
    for line in stderr_errors or ():
        for srv in required:
            if fresh_map.get(srv) is True:
                continue
            if re.search(rf'(?<![A-Za-z0-9_-]){re.escape(srv)}(?![A-Za-z0-9_-])', line):
                add(srv)
    return missing


def schedule_words(parameters):
    """A schedule call (agy's timer) as 执行过程 says it: what it comes back to do and when, "查看波次 2C 的结果（3 分钟后）"."""
    prompt = " ".join(str((parameters or {}).get("Prompt") or "").split())
    seconds = (parameters or {}).get("DurationSeconds")
    when = ""
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0:
        when = (f"{round(seconds)} 秒后" if seconds < 90 else f"{round(seconds / 60)} 分钟后" if seconds < 5400
                else f"{seconds / 3600:.1f} 小时后".replace(".0 ", " "))
    return f"{prompt}（{when}）" if prompt and when else prompt or (f"{when}回来接着做" if when else "")


# A tool parameter by the key tool_detail reads.
PARAMETER_KEYS = {"commandline": "command", "command": "command", "absolutepath": "path", "targetfile": "path",
                  "file": "path", "path": "path", "searchpath": "path", "directorypath": "path",
                  "searchdirectory": "path", "query": "query", "pattern": "pattern", "url": "url"}
DETAIL_KEYS = ("command", "path", "pattern", "query", "url")
# Of a step's detail kept: a script's first lines often only set it up (strict mode, the proxy variables, assignments), and
# what it runs (core/text.py command_core) comes after them; at 500 it was cut before it (T738).
DETAIL_CHARS = 4000


def tool_inputs(parameters):
    """agy's parameters (``CommandLine``, ``AbsolutePath``…) under the keys tool_detail reads."""
    if not isinstance(parameters, dict):
        return {}
    found = {}
    for key, value in parameters.items():
        name = PARAMETER_KEYS.get(str(key).replace("_", "").lower())
        if name and name not in found and isinstance(value, (str, int, float)) and str(value).strip():
            found[name] = str(value)
    return found


def usage_counts(usage):
    """(output, uncached input, cache reads) of agy's usage: its ``input_tokens`` leaves the cache reads out
    (``total_tokens`` is input plus output; seen on 1.5.13), its output counts the thinking."""
    if not isinstance(usage, dict):
        return None
    output, uncached, read = (usage.get(k) for k in ("output_tokens", "input_tokens", "cache_read_tokens"))
    if type(output) is not int:
        return None
    return output, uncached, read


def spent_tokens(usage):
    """Whether agy's ``usage`` counts any token: True, False when every count it has is 0, None when it has none (no
    usage, or one without counts)."""
    counts = [value for value in usage.values() if type(value) is int] if isinstance(usage, dict) else []
    return any(value > 0 for value in counts) if counts else None


def _agy_context_window(model, usage=None):
    """Reported or known context window size for ``model`` on Antigravity; None when unknown."""
    if isinstance(usage, dict):
        for key in ("context_window", "max_context_tokens", "model_context_window"):
            val = usage.get(key)
            if type(val) is int and val > 0:
                return val
    slug = str(model or "").strip().lower()
    if not slug:
        return None
    if "gemini" in slug:
        return 1_000_000
    if "claude" in slug:
        return 200_000
    if slug.startswith(("gpt-", "o1", "o3", "o4")):
        return 258_400
    return None


class AntigravityEventAdapter:
    """``step_update`` rows to public Harness events. Thinking and tool output are never published."""

    def __init__(self, emit, model=""):
        self.emit = emit
        self.model = str(model or "")
        self.steps = Steps(emit)
        self.notes = AnswerNotes(emit)
        # Where the process that runs now keeps its conversations (its HOME), None on a device (``tool_summary``), and the
        # conversation its init row named: a tool step's detail leads with its call's toolSummary when they find it.
        self.home, self.conversation = None, None
        self.summarized = set()  # The step keys whose detail has the call's toolSummary.
        self.custom = set()  # The custom agents (custom_subagent) the turn's steps named, each written to the log once.
        self.texts = {}  # step key -> the text streamed so far
        self.segment = 0  # Which agy process of the turn (a supplement starts the next one).
        self.tokens = TurnTokens()
        self.context_extra = {}  # Latest model request's context_tokens / context_window
        self.counted = False  # Whether a model request's usage was added.
        # Whether the process that runs now started its conversation (run_stream sets it for each): agy's result.usage
        # is the whole conversation's, so it is this turn's only then (T776: a butler turn stopped for a supplement
        # before its first request had ended took the conversation's 164M as its own).
        self.fresh = True
        self.first_output = False
        # The turn's AgyControl (run_stream sets it): told when a tool or subagent step starts and ends, so a supplement
        # waits for the running step instead of stopping it (AgyControl.steer).
        self.control = None
        self.open = set()  # The step keys the control was told are running (``step_started``) and not yet ended.
        self.lock = threading.Lock()  # Serializes stream rows with NoteWatch's early progress notes.
        self.top = None  # Highest root step_index printed by the running agy process; None until the first step_update.
        self.blockage_reported = False  # Once per turn, even when the CLI is resumed.
        self.early = set()  # Step keys whose progress note NoteWatch already published before stream-json caught up.
        self.subagents = {}  # confirmed subagent conversation_id -> agent_state dict
        self.segment_children = set()  # Includes linked progress even when the child's execution epoch is unknown.
        self.pending_subagent_steps = {}  # Unverified steps and messages, bounded per process.
        self.child_indices = {}
        self.root_ids = set()
        self.command_receipts = set()
        self.subagent_counted = set()  # (conversation, segment, step) terminal events may repeat.
        self.subagent_usage = {}  # subagent conversation_id -> {"input_tokens", "output_tokens", "cache_read_tokens"}

    @property
    def tools(self):
        return self.steps.steps

    def key(self, index):
        """The step key of step ``index`` of the running process: a supplement's next process starts keys of its own."""
        return f"step-{index}" if not self.segment else f"step-{self.segment}-{index}"

    def early_note(self, index, text, now):
        """``text``, what the model wrote before the tool calls of step ``index``, as that step's progress note now,
        while agy still holds the step's rows back (backends/agy/transcript.py): only for a step after the last one
        the running process printed, and once. True when it was published. Under ``lock``."""
        key = self.key(index)
        if self.top is None or index <= self.top or key in self.early:
            return False
        self.early.add(key)
        if self.notes.held:  # Written before it: its note goes first.
            self.notes.to_notes(now)
        self.emit("progress_note", {"id": key, "text": text, "received_at": now})
        return True

    def _subagent_db_path(self, sub_id: str) -> str:
        if not self.home or not UUID_RE.fullmatch(sub_id):
            return ""
        candidate = Path(self.home) / CONVERSATIONS / f"{sub_id}.db"
        try:
            resolved = candidate.resolve()
            return str(resolved)
        except OSError:
            return str(candidate)

    def directory(self):
        return Path(self.home) / CONVERSATIONS if self.home else None

    def root(self, sid):
        return not sid or sid.lower() == str(self.conversation or "").lower() or sid.lower() in self.root_ids

    def defer_child(self, sid, kind, data, now):
        # Cap the whole backlog as well as each sender. Never replay across process segments.
        for key, queue in list(self.pending_subagent_steps.items()):
            if now - queue[-1][2] > 60:
                del self.pending_subagent_steps[key]
        if len(self.pending_subagent_steps) >= 32 and sid not in self.pending_subagent_steps:
            return
        queue = self.pending_subagent_steps.setdefault(sid, [])
        if len(queue) >= 32:
            if kind != "message":
                return
            queue.pop(0)
        queue.append((kind, data, now))

    def _upsert_subagent(self, sub_id, now, *, name="", role="", description="", status="running",
                         summary="", ended_at=None, reason="", returned=False, parent="", dispatched=False):
        sub_id = str(sub_id or "").strip()
        if self.root(sub_id):
            return None
        cur = self.subagents.get(sub_id)
        new = cur is None
        if new:
            cur = {"id": sub_id, "name": str(name or role or sub_id[:8])[:80], "started_at": now,
                   "status": "running", "usage_status": "unreported"}
            # A native link proves parentage, not that this segment dispatched the child.
            if dispatched:
                cur["run_epoch"] = self.segment
            if parent:
                cur["parent_id"] = parent
            if self.model:
                cur["model"] = self.model
            db_path = self._subagent_db_path(sub_id)
            if db_path:
                cur["rollout_path"] = db_path
            self.subagents[sub_id] = cur
            self.segment_children.add(sub_id)
        previous = cur.copy()
        if name and cur["name"] in ("", "子任务", sub_id, sub_id[:8]):
            cur["name"] = str(name)[:80]
        if role:
            cur.setdefault("role", str(role)[:80])
        if description and len(str(description).strip()) > len(cur.get("description", "")):
            cur["description"] = str(description).strip()
        if returned and not cur.get("returned_at"):
            cur["returned_at"] = now
            cur["summary"] = str(summary).strip()
        elif summary and not cur.get("returned_at") and len(summary) > len(cur.get("summary", "")):
            cur["summary"] = str(summary).strip()
        if cur["status"] == "running" and status != "running":
            cur.update(status=status, ended_at=ended_at or now, end_reason=reason or status)
        if new or previous != cur:
            # A synthetic interruption is not a child heartbeat.
            if status != "interrupted" or returned or new:
                cur["last_activity_at"] = max(now, cur.get("last_activity_at", 0))
            if self.control and new and cur["status"] == "running":
                self.control.child_started(sub_id)
            self.emit("agent_state", cur.copy())
            if self.control and cur["status"] != "running":
                self.control.child_ended(sub_id)
        if new:
            for kind, data, at in self.pending_subagent_steps.pop(sub_id, []):
                if now - at <= 60:
                    if kind == "step":
                        self._apply_subagent_step(sub_id, data, at)
                    else:
                        self.child_message(data, at)
            if sub_id not in self.subagent_usage:
                self._emit_subagent_usage()
        return cur

    def child_message(self, info, now):
        sid = str(info.get("conversation_id") or "").lower()
        if self.root(sid):
            return
        message = info.get("message") or ""
        if not message or child_evidence.COMMAND.match(message):
            return
        if sid not in self.subagents:
            parents = self.root_ids | ({self.conversation.lower()} if self.conversation else set())
            if not child_evidence.linked(self.directory(), sid, parents):
                self.defer_child(sid, "message", info, now)
                return
        if info.get("status") in ("running", "progress", "pending"):
            if sid not in self.subagents:
                self._upsert_subagent(sid, now)
            return
        if info.get("status") in ("failed", "error", "cancelled", "stopped"):
            reason = child_evidence.failure(message.encode())
            self._upsert_subagent(sid, now, status="errored", reason=reason)
            return
        self._upsert_subagent(sid, now, status="completed", summary=message, reason="child_reply", returned=True)

    def reconcile_children(self, now):
        pending = {sid: self.child_indices.get(sid, 0) for sid, item in self.subagents.items()
                   if item["status"] == "running"}
        if not pending:
            return
        messages, errors = child_evidence.reconcile(self.directory(), self.conversation, pending, min(pending.values()))
        for sid, index in messages.items():
            info = subagent_message_info(self.home, self.conversation, index)
            if info and info.get("conversation_id") == sid:
                self.child_message(info, now)
        for sid, reason in errors.items():
            if self.subagents[sid]["status"] == "running":
                self._upsert_subagent(sid, now, status="errored", reason=reason)

    def settle_children(self, now, reason):
        self.reconcile_children(now)
        for sid, item in list(self.subagents.items()):
            if item["status"] == "running":
                self._upsert_subagent(sid, now, status="interrupted", reason=reason)

    def _emit_subagent_usage(self):
        agents = {}
        for sid, counts in self.subagent_usage.items():
            info = self.subagents.get(sid) or {}
            agents[sid] = {
                "name": info.get("name") or sid[:8],
                "level": 1,
                "input_tokens": counts["input_tokens"],
                "cache_read_tokens": counts["cache_read_tokens"],
                "cache_write_tokens": 0,
                "output_tokens": counts["output_tokens"],
            }
        if self.subagents:
            self.emit("subtask_usage", {"agents": agents, "unreported": len(self.subagents) - len(agents), "pending": 0})

    def _record_invoke_subagent(self, step, parameters, info, index, now, parent=""):
        sub_info = step.get("subagent_info") if isinstance(step.get("subagent_info"), dict) else {}
        listed = sub_info.get("subagents") if isinstance(sub_info.get("subagents"), list) else []
        db_info = subagent_invoke_info(self.home, parent or self.conversation, index) if self.home else None
        db_info = db_info or {}
        for n, entry in enumerate(listed or [{}]):
            if not isinstance(entry, dict):
                continue
            native_id = db_info.get("conversation_id") if n == 0 else ""
            sid = str(native_id or entry.get("conversation_id") or entry.get("id") or "").strip().lower()
            if self.root(sid) or sid == parent:
                continue
            name = str(entry.get("role") or db_info.get("role") or parameters.get("Role") or "")
            role = str(entry.get("type_name") or db_info.get("type_name") or parameters.get("TypeName") or "")
            desc = str(db_info.get("prompt") or parameters.get("Prompt") or "")
            state = step.get("state")
            failed = ended(state) and (state != "DONE" or bool(info.get("error")))
            if type(index) is int:
                self.child_indices.setdefault(sid, index if not parent else 0)
            self._upsert_subagent(sid, now, name=name, role=role, description=desc, parent=parent, dispatched=True,
                                  status="errored" if failed else "running", reason="dispatch_failed" if failed else "")

    def _apply_subagent_step(self, sub_id, step, now):
        kind, index = step.get("step_type"), step.get("step_index")
        item = self.subagents[sub_id]
        if item["status"] != "running":
            return
        item["last_activity_at"] = max(item["last_activity_at"], now)
        if kind == "subagent" or step.get("tool_name") == "invoke_subagent":
            info = step.get("tool_info") or {}
            self._record_invoke_subagent(step, info.get("parameters") or {}, info, index, now, parent=sub_id)
            return
        if kind == "error" or (kind == "agent_response" and step.get("state") in ("ERROR", "FAILED")):
            reason = child_evidence.failure(str(step.get("error") or "").encode())
            self._upsert_subagent(sub_id, now, status="errored", reason=reason)
            return
        skey = f"sub-{sub_id[:8]}-{self.segment}-{index}"
        if kind == "tool":
            info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
            native = str(step.get("tool_name") or info.get("name") or "tool")
            parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
            detail = tool_detail(tool_inputs(parameters), DETAIL_KEYS, "")[:DETAIL_CHARS]
            if skey not in self.steps:
                self.steps.start(skey, TOOL_NAMES.get(native, native), detail, now, child_id=sub_id)
            state = step.get("state")
            if ended(state):
                self.steps.finish(skey, state == "DONE" and not info.get("error"), now)
        elif kind == "agent_response":
            if step.get("state") == "DONE":
                counts = usage_counts(step.get("usage"))
                if counts is None:
                    return
                out_t, uncached, read_t = counts
                if read_t is None:
                    read_t = 0
                if not all(type(n) is int and n >= 0 for n in (out_t, uncached, read_t)) or not any(counts):
                    return
                # Prefer a stable native identifier for replay. Anonymous completions with no
                # identifier are distinct requests, even if they happen to cost the same.
                if index is None:
                    step_id = step.get("step_id") or step.get("id") or step.get("request_id")
                    index = ("id", str(step_id)) if step_id is not None else object()
                key = (sub_id, self.segment, index)
                if key not in self.subagent_counted:
                    self.subagent_counted.add(key)
                    self.subagents[sub_id]["usage_status"] = "reported"
                    acc = self.subagent_usage.setdefault(sub_id, {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0})
                    acc["input_tokens"] += uncached + read_t
                    acc["output_tokens"] += out_t
                    acc["cache_read_tokens"] += read_t
                    self._emit_subagent_usage()

    def accept_subagent(self, step, now):
        """Handle a subagent's own step_update (conversation_id != root).
        Only confirmed children publish activity."""
        if not isinstance(step, dict):
            return
        sub_id = str(step.get("conversation_id") or "").strip().lower()
        if self.root(sub_id):
            return
        if sub_id not in self.subagents:
            self.defer_child(sub_id, "step", step, now)
            return
        self._apply_subagent_step(sub_id, step, now)

    def accept(self, row, now):
        if row.get("event") == "result":
            res = row.get("result") if isinstance(row.get("result"), dict) else {}
            if not self.counted and self.fresh:  # No model request said its usage: the turn's total, untimed.
                turns = res.get("num_turns")
                self.add_usage(res.get("usage"), single_request=turns in (None, 1))
            reason = self.control.settling() if self.control else "parent_finished"
            if reason == "parent_finished" and res.get("status") != "SUCCESS":
                reason = "parent_failed"
            self.settle_children(now, reason)
            return
        step = row.get("step_update")
        if row.get("event") != "step_update" or not isinstance(step, dict):
            return
        kind, index = step.get("step_type"), step.get("step_index")
        key = self.key(index)
        if type(index) is int:
            self.top = index if self.top is None else max(self.top, index)
        if kind == "agent_response":
            delta = step.get("text_delta")
            if isinstance(delta, str) and delta and key not in self.early:
                if not self.first_output:
                    self.first_output = True
                    self.emit("model_output", {"received_at": now})
                self.texts[key] = self.texts.get(key, "") + delta
                if self.texts[key].strip():
                    self.notes.text(key, self.texts[key])
            if step.get("state") == "DONE":
                # One model request: its usage and the time it took (thinking and text, no tool).
                seconds = step.get("duration_seconds")
                self.add_usage(step.get("usage"), seconds if isinstance(seconds, (int, float)) else None,
                               single_request=True)
        elif kind == "system_message":
            self.notes.to_notes(now)  # A subagent came back: what the model wrote before it is a progress note.
            if ended(step.get("state")):
                msg_info = subagent_message_info(self.home, self.conversation, index) if self.home else None
                if msg_info and msg_info.get("command_id"):
                    # Native output stays in the command transcript. Never publish its body as an agent answer.
                    command = msg_info["command_id"]
                    if command not in self.command_receipts:
                        self.command_receipts.add(command)
                        self.emit("tool", {"id": "background-" + command, "name": "background",
                                           "detail": "后台命令已返回 " + command, "status": "done",
                                           "started_at": now, "ended_at": now})
                elif msg_info:
                    self.child_message(msg_info, now)
        elif kind == "checkpoint":
            if key not in self.steps:
                self.notes.to_notes(now)
                self.steps.start(key, "context_compaction", "Antigravity 自动压缩", now)
            state = step.get("state")
            if ended(state):
                usage = step.get("usage")
                seconds = step.get("duration_seconds")
                self.add_usage(usage, seconds if isinstance(seconds, (int, float)) else None, single_request=False)
                out = usage.get("output_tokens") if isinstance(usage, dict) else None
                detail = (f"Antigravity 自动压缩 · 摘要约 {out:,} token"
                          if isinstance(out, int) and out > 0 else "Antigravity 自动压缩")
                self.steps.finish(key, state == "DONE", now, detail=detail)
        elif kind in ("tool", "subagent"):
            info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
            native = str(step.get("tool_name") or info.get("name") or "tool")
            parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
            if key not in self.steps:
                self.notes.to_notes(now)
                self.steps.start(key, TOOL_NAMES.get(native, native),
                                 self.detail(key, native, parameters, index, step.get("subagent_info")), now)
            if kind == "subagent" or native == "invoke_subagent":
                self._record_invoke_subagent(step, parameters, info, index, now)
            state = step.get("state")
            if not ended(state):
                if self.control is not None and key not in self.open:
                    self.open.add(key)
                    # The command a shell tool runs (``keeps_running`` looks at it); "" for any other step.
                    command = tool_inputs(parameters).get("command", "") if TOOL_NAMES.get(native) == "bash" else ""
                    self.control.step_started(key, command)
            else:
                # A call agy had not written down when it started: its summary is looked for once more.
                again = ({} if key in self.summarized
                         else {"detail": self.detail(key, native, parameters, index, step.get("subagent_info"))})
                self.steps.finish(key, state == "DONE" and not info.get("error"), now, **again)
                self.open.discard(key)
                if self.control is not None:
                    self.control.step_done(key)

    def detail(self, key, native, parameters, index, subagents=None):
        """A tool step's detail: a schedule's words (``schedule_words``), else its parameter (core/text.py tool_detail),
        led by what the model said the call is for (``tool_summary``, when it is found); a step about a custom agent
        (``custom_subagent``, ``subagents`` a subagent step's ``subagent_info``) leads with CUSTOM_AGENT_WORDS, and the log
        says it once a turn."""
        if native == "schedule":
            return schedule_words(parameters)[:DETAIL_CHARS]
        said = tool_summary(self.home, self.conversation, index, parameters) if self.home else None
        if said:
            self.summarized.add(key)
        text = tool_detail(tool_inputs(parameters), DETAIL_KEYS, said or "", said=said or "")
        custom = custom_subagent(native, parameters, subagents)
        if custom:
            if custom not in self.custom:
                self.custom.add(custom)
                logging.getLogger(__name__).warning(
                    "agy %s custom agent %r: its requests take four times the quota of the default agent's "
                    "(antigravity-cli#1890); agy's own subagents are %s", native, custom, ", ".join(sorted(BUILTIN_SUBAGENTS)))
            text = CUSTOM_AGENT_WORDS.format(name=custom) + (f"：{text}" if text else "")
        return text[:DETAIL_CHARS]

    def stopped(self, now):
        """The process was stopped for a supplement, or failed and the turn goes on in another environment: its steps
        still running end failed (their command was stopped), what it wrote becomes a note, and the next process's
        steps get keys of their own."""
        for key in self.steps.running():
            self.steps.finish(key, False, now)
        self.open.clear()
        self.pending_subagent_steps.clear()
        self.segment_children.clear()
        self.notes.to_notes(now)
        self.segment += 1
        self.top = None

    def add_usage(self, usage, seconds=None, *, single_request=True):
        counts = usage_counts(usage)
        if counts is not None and self.tokens.add(*counts, 0, seconds=seconds):
            self.counted = True
            if single_request:
                output, uncached, read = counts
                ctx_tokens = (
                    (uncached if type(uncached) is int and uncached >= 0 else 0)
                    + (read if type(read) is int and read >= 0 else 0)
                    + (output if type(output) is int and output >= 0 else 0)
                )
                if ctx_tokens > 0:
                    window = _agy_context_window(self.model, usage)
                    self.context_extra = {
                        "context_tokens": ctx_tokens,
                        **({"context_window": window} if type(window) is int and window > 0 else {}),
                    }
            self.emit("token_usage", self.tokens.payload(**self.context_extra))


SLUG_RE = re.compile(r"[a-z][a-z0-9]*(?:[-._][a-z0-9]+)+")
DEFAULT_EFFORTS = ("high", "medium")  # The budget a model's card preselects, the first it has.
_SLASH_CMD_RE = re.compile(r"^/[a-zA-Z][a-zA-Z0-9_-]*(?:\s|$)")
_USER_MSG_MARKERS = ("用户最新的消息：\n", "用户最新的飞书消息：\n")


def _hoist_slash_command(prompt: str) -> tuple[str, bool]:
    """If the owner's message starts with a slash command (/goal, /plan, /skill, ...), hoist it to
    line 1 so ``agy`` natively expands it when ``--disable-slash-commands`` is omitted."""
    text = str(prompt or "")
    stripped = text.lstrip()
    if _SLASH_CMD_RE.match(stripped):
        return stripped, True
    for marker in _USER_MSG_MARKERS:
        idx = text.rfind(marker)
        if idx < 0:
            continue
        after = text[idx + len(marker):]
        first_line = after.splitlines()[0].strip() if after else ""
        if _SLASH_CMD_RE.match(first_line):
            return f"{first_line}\n\n{text}", True
    return text, False


def models_from_listing(text):
    """The launch catalog of ``agy models``' output, one ``<slug>\t<name>`` a line (1.5.13: ``gemini-4-neon-high\t
    Gemini 4 Neon (High)``). A slug ending in a budget is that budget of its model (``--model gemini-4-neon --effort
    high``, which agy takes and checks), so the card lists the model once with its budgets; one without
    (``gemini-pro-orchestrator``) is a model of its own. Any other line (``Fetching…``, a heading) is skipped."""
    catalog = {}
    for line in str(text or "").splitlines():
        slug, _, name = line.strip().partition("\t")
        slug, name = slug.strip(), name.strip()
        if not SLUG_RE.fullmatch(slug):
            continue
        base, _, effort = slug.rpartition("-")
        if effort in EFFORTS and base:
            row = catalog.setdefault(base, {"display_name": re.sub(r"\s*\([^()]*\)$", "", name) or base,
                                            "supported_reasoning_levels": []})
            if effort not in [level["effort"] for level in row["supported_reasoning_levels"]]:
                row["supported_reasoning_levels"].append({"effort": effort})
        else:
            catalog.setdefault(slug, {"display_name": name or slug, "supported_reasoning_levels": []})
    for row in catalog.values():
        row["supported_reasoning_levels"].sort(key=lambda level: EFFORTS.index(level["effort"]))
        levels = [level["effort"] for level in row["supported_reasoning_levels"]]
        default = next((effort for effort in DEFAULT_EFFORTS if effort in levels), levels[0] if levels else "")
        if default:
            row["default_reasoning_level"] = default
    return catalog


def resolve_model_effort(model: str, effort: str, levels: list[str] | None) -> tuple[str, str]:
    """Resolve ``(model, effort)`` CLI arguments for ``agy`` from base ``model``, desired ``effort`` and catalog
    ``levels``.

    Current production contract preserves native combined ``<base>-<effort>`` slugs (omitting ``--effort``) when the
    saved catalog confirms ``effort`` is a valid level for ``model``; models listed with ``levels == []`` drop
    ``effort``; legacy combined slugs already ending with ``-<effort>`` are kept without double-suffixing.
    Centralized here so ``AntigravityBackend._command`` and ``handoff.summary_argv`` share a single switch point.
    """
    resolved_model = str(model or "")
    resolved_effort = "" if levels == [] else str(effort or "")
    if (resolved_model and resolved_effort and levels and resolved_effort in levels
            and not resolved_model.endswith(f"-{resolved_effort}")):
        return f"{resolved_model}-{resolved_effort}", ""
    return resolved_model, resolved_effort


def _is_ordinary_topic_turn(ctx) -> bool:
    """Whether ``ctx`` is an ordinary topic turn (eligible for ``WRITE_IN_PARTS``): excludes coordinator turns
    (butler/lead/steward), tool-limited turns (LEAD/CONSULT/PROXY/READ/LOOK), council guests, and remote read-only."""
    opts = ctx.options or {}
    if (opts.get(TOOL_LIMIT) or opts.get("mcp_config") or opts.get("compact_instructions")
            or opts.get("coordinator") or council_guest(ctx) or remote_read_only(ctx)):
        return False
    return True


class AntigravityBackend(BackendRuntime):
    def add_cli_args(self, parser):
        parser.add_argument("--agy-cmd", default="agy")
        parser.add_argument("--agy-timeout", type=int, default=0)
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--reasoning-effort", default="")
        parser.add_argument("--no-skip-permissions", dest="skip_permissions", action="store_false")

    def build_config(self, args):
        return BackendConfig(args.model, args.reasoning_effort, args.agy_timeout, shlex.split(args.agy_cmd),
                             args.skip_permissions, {"harness_id": "agy"})

    def resolve_model_effort(self, model: str, effort: str, levels: list[str] | None) -> tuple[str, str]:
        return resolve_model_effort(model, effort, levels)

    def capabilities(self, ctx):
        # A supplement stops agy with SIGINT and looks for what it left in this machine's process tree (AgyControl): on a
        # device, whose program passes on TERM and KILL only, a running turn takes none (the next turn takes the words).
        # rate_limit_retry, fault_retry: what stream_outcome tells apart in agy's error. bridge_tools: the butler's tools through
        # a home of its own (backends/agy/home.py), a lead's turn held to reading by READ_ONLY_SETTINGS. ask_once:
        # backends/agy/judge.py (this machine's only: DEVICE_OFF). system_instructions: an ordinary topic's rules in the
        # GEMINI.md of a home of its own (Homes), the turn's context in a file of the topic (core/harness.py split_turn).
        # collab, read_only: a 协作 ask's turn (CONSULT) in a scratch home with consult_hook.py's allow list, without
        # --dangerously-skip-permissions and with READ_ONLY_SETTINGS (``Homes``, ``argv``, ``settings_args``), from the
        # helper's record and its conversation read off its database (``session_digest``).
        here = not device_of(ctx)
        return for_device(HarnessCapabilities(steering=here, steer_reads=here, command_stop=here, bridge_tools=True,
                                              collab=here, read_only=here,
                                              rate_limit_retry=True, fault_retry=True, ask_once=True,
                                              system_instructions=here,
                                              auto_compaction=auto_compact_enabled(ctx)), ctx)

    def ask_once(self, ctx, system, data, *, heavy=False, limit, cwd=None):
        """One question to agy and nothing else (backends/agy/judge.py): the answer's text, or AskFailed."""
        from covey.backends.agy.judge import ask_once
        return ask_once(self, ctx, system, data, heavy=heavy, limit=limit, cwd=cwd, settings=READ_ONLY_SETTINGS)

    def session_digest(self, ctx, session_id, limit=trajectory.LIMIT):
        """What the conversation ``session_id`` did, as a 协作 ask of its topic reads it (backends/agy/trajectory.py
        ``digest``, read only off this machine's database): '' on a device, without one, or when it cannot be read."""
        if device_of(ctx):
            return ""
        path = AntigravitySessionStore().transcript(ctx.workdir, session_id)
        return trajectory.digest(path, limit) if path is not None else ""

    def handoff_summary(self, ctx, session_id, prompt, *, redact, cancel=None, run_id=""):
        """(text, outcome) of a handoff summary on an isolated SQLite copy of ``session_id``
        (backends/agy/handoff.py), for 🔁 换配置 (app/switch_handoff.py) and session rollover
        (app/session_recovery.py). Never writes to the original conversation or real HOME."""
        from covey.backends.agy.handoff import NOT_REDACTED, summarize
        if redact:
            return "", NOT_REDACTED
        if device_of(ctx):
            return "", "原会话在设备上"
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            return "", "原会话标识不对"
        source = AntigravitySessionStore().transcript(ctx.workdir, session_id)
        if source is None:
            return "", "找不到原会话文件"
        try:
            self.normalize_model_settings(ctx, ctx.model, ctx.effort)
        except ValueError as exc:
            return "", "出错（" + str(exc).split("；")[0].split("。")[0][:60] + "）"
        env = native_env(self.environment(ctx))
        try:
            with extension_turn(ctx, env, run_id=run_id) as (turn_env, _):
                return summarize(self, ctx, source, session_id, prompt, turn_env, READ_ONLY_SETTINGS, cancel=cancel)
        except (OSError, RuntimeError, ValueError) as exc:
            return "", f"出错（{type(exc).__name__}）"

    def environment(self, ctx):
        return child_process_env(ctx.workdir, device=process_device(ctx))

    def start_refusal(self, ctx):
        """(error code, words, reset, {"group"}) when a turn would only fail, refused before it starts (app/runs.py):
        offline remote execution target (core/exec_targets.py) or held quota on ``ctx.model``."""
        if device_of(ctx):
            return None
        target, config_error = remote_resolution(ctx)
        if config_error:
            return ("workdir_missing", config_error, 0.0)
        if target is not None:
            refused = exec_targets.harness_refusal(target, "agy")
            if refused:
                return ("workdir_missing", refused, 0.0)
            ok, reason, code = exec_targets.probe_online_detail(target)
            if not ok:
                return (code or exec_targets.classify_probe_error(reason), reason, 0.0)
        if not ctx.model:
            return None
        try:
            now = time.time()
            if accounts.configured():
                found = accounts.refusal(ctx.state_dir, ctx.model, now=now)
                if found is not None:
                    return ("quota_exhausted", found["detail"] + "；这一轮没有开始", float(found["reset_at"]),
                            {"group": found["group"]})
            elif extensions.hook("agy_turn") is None:
                found = accounts.holding(ctx.state_dir, ctx.model, now)
                if found is not None:
                    return ("quota_exhausted", failure_words(ctx, "quota_exhausted", "", found["reset_at"], now),
                            float(found["reset_at"]), {"group": accounts.group_of(ctx.state_dir, ctx.model)})
        except Exception:  # noqa: BLE001 - a check that fails never stops a turn
            logging.getLogger(__name__).warning("agy start check failed", exc_info=True)
        return None

    def model_catalog(self, ctx):
        path = Path(ctx.state_dir) / "launch-models" / "agy.json"
        try:
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict):
                return {}
            updated_at = raw.get("updated_at")
            if isinstance(updated_at, (int, float)) and not isinstance(updated_at, bool):
                if time.time() - float(updated_at) > CATALOG_TTL_SECONDS:
                    return {}
            saved = raw.get("models") or {}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}
        return {model: {"display_name": row.get("display_name") or model,
                        "supported_reasoning_levels": [{"effort": e} for e in row.get("levels") or ()],
                        **({"default_reasoning_level": row["default"]} if row.get("default") else {})}
                for model, row in saved.items() if isinstance(row, dict)}

    def _native_catalog_env(self, ctx, base=None):
        """Native environment and selected account name for catalog probing and fingerprinting."""
        env = native_env(self.environment(ctx)) if base is None else base
        account = ""
        try:
            loaded = accounts.load(env)
            if loaded:
                records = accounts.Records(ctx.state_dir)
                picked = accounts.pick(records.read(), loaded, "gemini", time.time(), agy_home.real_home(env))
                if picked is not None:
                    account = picked.name
                    if picked.home is not None:
                        env = {**env, "HOME": str(picked.home)}
        except Exception:  # noqa: BLE001 - fingerprint/probe falls back to base env
            pass
        return env, account

    def _valid_auth_cache(self) -> dict:
        cache = getattr(self, "_native_catalog_last_valid_auth", None)
        if cache is None:
            cache = {}
            self._native_catalog_last_valid_auth = cache
        return cache

    def _remember_valid_auth(self, cache_key: tuple, auth_fp, cred_fp) -> None:
        self._valid_auth_cache()[cache_key] = (auth_fp, cred_fp)

    def _last_valid_auth(self, cache_key: tuple):
        return self._valid_auth_cache().get(cache_key)

    def _has_valid_auth(self, cache_key: tuple) -> bool:
        return cache_key in self._valid_auth_cache()

    def _stable_auth_fingerprint(self, cache_key: tuple, env: dict):
        """Auth fingerprint that ignores transient symlink read-empty / ENOENT by retaining the last valid
        non-empty auth fingerprint for ``cache_key``."""
        cred_state, cred_fp = _env_credential_state(env)
        raw_fp = agy_home.auth_fingerprint(env)
        if cred_state == "valid":
            self._remember_valid_auth(cache_key, raw_fp, cred_fp)
            return raw_fp
        saved = self._last_valid_auth(cache_key)
        if saved is not None:
            return saved[0]
        return raw_fp

    def _login_held_fingerprint(self, ctx, base: dict) -> tuple | None:
        """Auth-fingerprint tuple across every enabled account when all are held out for login or unsigned-in
        with unchanged token file marks; None otherwise."""
        if device_of(ctx):
            return None
        try:
            listed = accounts.load(base)
        except ValueError:
            return None
        if not listed:
            return None
        state = accounts.Records(ctx.state_dir).read()
        logins = state.get("login")
        logins = logins if isinstance(logins, dict) else {}
        real = agy_home.real_home(base)
        state_key = str(getattr(ctx, "state_dir", None) or "")
        entries = []
        for account in listed:
            acc_env = base if account.home is None else {**base, "HOME": str(account.home)}
            acc_key = (state_key, account.name)
            fp = self._stable_auth_fingerprint(acc_key, acc_env)
            row = logins.get(account.name)
            held_by_record = (
                isinstance(row, dict)
                and row.get("reason") != "eligibility"
                and row.get("mark", False) == accounts.login_mark(account, real)
            )
            if not held_by_record and (agy_home.signed_in(acc_env) or self._has_valid_auth(acc_key)):
                return None
            entries.append((account.name, fp))
        return tuple(entries)

    def _single_account_unlogged_fingerprint(self, ctx, base: dict):
        """Auth fingerprint when running in single-account mode with no local agy login (token file or env); None
        otherwise (including transient symlink read-empty / ENOENT states)."""
        if device_of(ctx):
            return None
        try:
            if accounts.load(base):
                return None
        except ValueError:
            pass
        cache_key = (str(getattr(ctx, "state_dir", None) or ""), "")
        cred_state, _cred_fp = _env_credential_state(base)
        if cred_state == "transient_empty" or self._has_valid_auth(cache_key):
            return None
        if not agy_home.signed_in(base):
            return agy_home.auth_fingerprint(base)
        return None

    def catalog_credential_fingerprint(self, ctx):
        """Fingerprint of valid, non-empty native credentials only (for clearing transient backoff on real re-login).
        Returns None when credentials are missing, empty, or transiently unreadable (dangling symlink / ENOENT), so
        transient races and unrelated fingerprint changes never puncture backoff."""
        if device_of(ctx):
            return None
        base = native_env(self.environment(ctx))
        state_key = str(getattr(ctx, "state_dir", None) or "")
        try:
            listed = accounts.load(base)
        except ValueError:
            listed = ()
        if listed:
            entries = []
            any_valid_now = False
            for account in listed:
                acc_env = base if account.home is None else {**base, "HOME": str(account.home)}
                acc_key = (state_key, account.name)
                cred_state, cred_fp = _env_credential_state(acc_env)
                if cred_state == "valid":
                    any_valid_now = True
                    self._remember_valid_auth(acc_key, agy_home.auth_fingerprint(acc_env), cred_fp)
                    entries.append((account.name, cred_fp))
                else:
                    saved = self._last_valid_auth(acc_key)
                    if saved is not None:
                        entries.append((account.name, saved[1]))
            return ("multi", tuple(entries)) if any_valid_now and entries else None
        env, account = self._native_catalog_env(ctx, base)
        cache_key = (state_key, account)
        cred_state, cred_fp = _env_credential_state(env)
        if cred_state != "valid":
            return None
        self._remember_valid_auth(cache_key, agy_home.auth_fingerprint(env), cred_fp)
        return ("single", account, cred_fp)

    def catalog_fingerprint(self, ctx):
        """Stat-only fingerprint of the active native Antigravity login, account, CLI command, refresh hint, and login-hold state."""
        if device_of(ctx):
            return None
        from covey.core.model_settings import command_fingerprint
        base = native_env(self.environment(ctx))
        env, account = self._native_catalog_env(ctx, base)
        held_fp = self._login_held_fingerprint(ctx, base)
        hint_mtime = 0
        if getattr(ctx, "state_dir", None):
            try:
                hint_mtime = (Path(ctx.state_dir) / "launch-models" / REFRESH_HINT_FILE).stat().st_mtime_ns
            except OSError:
                hint_mtime = 0
        cache_key = (str(getattr(ctx, "state_dir", None) or ""), account)
        auth_fp = self._stable_auth_fingerprint(cache_key, env)
        return account, auth_fp, command_fingerprint(getattr(ctx, "backend_cmd", None) or ("agy",)), hint_mtime, held_fp

    def catalog_refresh_skip(self, ctx) -> bool:
        """Skip periodic background refresh while native agy is unsigned-in or all enabled accounts stay login-held
        with an unchanged auth fingerprint; explicit manual refresh still probes and raises clearly."""
        if device_of(ctx):
            return False
        base = native_env(self.environment(ctx))
        held_fp = self._login_held_fingerprint(ctx, base)
        if held_fp is not None:
            skip_key = (str(ctx.state_dir), "held", held_fp)
            last_skip = getattr(self, "_native_catalog_skip_fp", None)
            last_fail = getattr(self, "_native_catalog_auth_fail_fp", None)
            prev_env_flags = (
                {name: fp[0] for name, fp in last_skip[2]}
                if (last_skip is not None and last_skip[0] == str(ctx.state_dir) and last_skip[1] == "held") else {}
            )
            env_changed = any(name in prev_env_flags and prev_env_flags[name] != fp[0] for name, fp in held_fp)
            has_env_auth = any(any(fp[0]) for _name, fp in held_fp)
            if not (env_changed or (has_env_auth and last_fail != skip_key and last_skip != skip_key)):
                if last_skip != skip_key:
                    self._native_catalog_skip_fp = skip_key
                    names = ", ".join(name for name, _fp in held_fp)
                    logging.getLogger(__name__).warning(
                        "agy models native probe skipped (all enabled accounts held out for login: %s)",
                        names,
                    )
                return True
        single_fp = self._single_account_unlogged_fingerprint(ctx, base)
        if single_fp is not None:
            skip_key = (str(ctx.state_dir), "single_unsigned", single_fp)
            if getattr(self, "_native_catalog_skip_fp", None) != skip_key:
                self._native_catalog_skip_fp = skip_key
                logging.getLogger(__name__).warning(
                    "agy models native probe skipped (not signed in; waiting for auth fingerprint change)",
                )
            return True
        env, account = self._native_catalog_env(ctx, base)
        cache_key = (str(ctx.state_dir), account)
        fail_key = (str(ctx.state_dir), "auth_fail", self._stable_auth_fingerprint(cache_key, env))
        if getattr(self, "_native_catalog_auth_fail_fp", None) == fail_key:
            return True
        self._native_catalog_skip_fp = None
        return False

    def _is_catalog_auth_failure(
        self,
        output: str,
        env: dict,
        cache_key: tuple,
        cred_fp_before,
        *,
        background: bool,
    ) -> bool:
        """Whether non-zero ``agy models`` output is a genuine sign-out rather than a transient OAuth/TLS/proxy
        timeout or a concurrent symlink read-empty/ENOENT token swap."""
        if not auth_failure(output):
            return False
        cleaned = ERROR_ID_RE.sub("", output or "")
        cred_state_after, cred_fp_after = _env_credential_state(env)
        signed_in_now = cred_state_after == "valid" or agy_home.signed_in(env)
        if signed_in_now and AUTH_TRANSIENT_RE.search(cleaned) and not LOGIN_PROMPT_RE.search(cleaned):
            return False
        if background:
            if cred_state_after == "transient_empty":
                return False
            if cred_state_after == "missing" and self._has_valid_auth(cache_key):
                return False
            if cred_fp_before is not None and cred_fp_after != cred_fp_before:
                return False
        return True

    def refresh_model_catalog_background(self, ctx):
        """Background periodic catalog refresh; records auth failure fingerprints to avoid repeated log spam."""
        return self.refresh_model_catalog(ctx, background=True)

    def refresh_model_catalog(self, ctx, background: bool = False):
        """The models ``agy models`` lists for the signed-in account; none (not signed in, not installed) raises.
        Runs inside ``ScratchHome`` (login only, no conversations) so non-topic invocations never touch conversation DBs."""
        base = native_env(self.environment(ctx))
        env, account = self._native_catalog_env(ctx, base)
        cache_key = (str(ctx.state_dir), account)
        cred_state_before, cred_fp_before = _env_credential_state(env)
        if cred_state_before == "valid":
            self._remember_valid_auth(cache_key, agy_home.auth_fingerprint(env), cred_fp_before)
        elif background and (cred_state_before == "transient_empty" or self._has_valid_auth(cache_key)):
            # Symlink read-empty or transient ENOENT during concurrent token refresh: never poison
            # _native_catalog_auth_fail_fp and let launch_models keep the last good catalog with backoff.
            raise RuntimeError("agy 登录凭据暂时不可读（瞬态读空/ENOENT）")
        if not agy_home.signed_in(env):
            raise ValueError(NOT_LOGGED_IN)
        try:
            with ScratchHome(Path(ctx.state_dir) / "tmp", env) as home:
                done = subprocess.run([*ctx.backend_cmd, "models"], cwd=str(ctx.workdir), env={**env, "HOME": str(home)},
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=MODELS_SECONDS,
                                      start_new_session=True, check=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("agy models 没有回应") from None
        except OSError as exc:
            raise ValueError(f"agy 不能运行：{exc.strerror or exc}") from None
        if done.returncode != 0:
            combined = f"{done.stderr or ''}\n{done.stdout or ''}"
            if self._is_catalog_auth_failure(combined, env, cache_key, cred_fp_before, background=background):
                if background:
                    held_fp = self._login_held_fingerprint(ctx, base)
                    if held_fp is not None:
                        self._native_catalog_auth_fail_fp = (str(ctx.state_dir), "held", held_fp)
                    else:
                        self._native_catalog_auth_fail_fp = (
                            str(ctx.state_dir), "auth_fail", self._stable_auth_fingerprint(cache_key, env),
                        )
                raise ValueError(NOT_LOGGED_IN)
            # A command failure (or transient OAuth/TLS timeout / symlink race) yielded no list.
            # Let the launch menu keep the last verified catalog temporarily.
            raise RuntimeError(f"agy models 失败（退出码 {done.returncode}）")
        catalog = models_from_listing(done.stdout)
        if not catalog:
            raise ValueError("agy models 没有列出模型")
        self._native_catalog_auth_fail_fp = None
        self._native_catalog_skip_fp = None
        if account:
            records = accounts.Records(ctx.state_dir)
            if account in (records.read().get("login") or {}):
                try:
                    records.change(lambda s: s["login"].pop(account, None))
                except (OSError, ValueError) as exc:
                    logging.getLogger(__name__).warning(
                        "agy login hold clear failed for %s: %s", account, type(exc).__name__,
                    )
        return catalog

    def normalize_model_settings(self, ctx, model, effort):
        """An empty model is agy's own default; a budget agy does not know never reaches it, nor one the saved
        catalog says the model lacks (agy refuses those itself, after starting)."""
        if effort and effort not in EFFORTS:
            raise ValueError("Antigravity 不支持所选推理档位")
        levels = self.levels(ctx, model)
        if effort and levels and effort not in levels:
            raise ValueError("此模型不支持所选推理档位")
        return model, effort

    def levels(self, ctx, model):
        """The budgets the saved catalog lists for ``model``; None when the catalog does not know it."""
        row = self.model_catalog(ctx).get(model) if model else None
        return None if row is None else [level["effort"] for level in row["supported_reasoning_levels"]]

    def _listed_model_aliases(self, ctx, effort: str) -> tuple[str, ...]:
        """Catalog display-name aliases for ``ctx.model`` (with and without ``effort``) for Available models matching."""
        if not ctx.model:
            return ()
        row = self.model_catalog(ctx).get(ctx.model)
        display = str((row or {}).get("display_name") or "").strip()
        if not display:
            return ()
        aliases = [display]
        if effort:
            aliases.insert(0, f"{display} ({effort})")
        return tuple(aliases)

    def argv(self, ctx, session_id, *, allow_slash=False):
        argv, _ = self._command(ctx, session_id, allow_slash=allow_slash)
        return argv

    def _command(self, ctx, session_id, *, allow_slash):
        """Return the command and the exact native model name verified by the catalog used to build it."""
        # A model the catalog lists without budgets takes no --effort (agy refuses one).
        # Model/effort resolution is centralized in ``resolve_model_effort`` (shared with handoff.summary_argv).
        levels = self.levels(ctx, ctx.model)
        model, effort = resolve_model_effort(ctx.model, ctx.effort, levels)
        is_consult = consulting(ctx)
        is_council = council_guest(ctx)
        return [*ctx.backend_cmd, "--output-format", "stream-json", "--input-format", "stream-json",
                *([] if allow_slash and not is_consult and not is_council else ["--disable-slash-commands"]),
                *(["--dangerously-skip-permissions"] if ctx.skip_permissions and not is_consult else []),
                *(["--conversation", session_id] if session_id and not is_consult and not is_council else []),
                *(["--model", model] if model else []),
                *(["--effort", effort] if effort else []),
                *settings_args(ctx)], model if levels is not None and (not effort or effort in levels) else ""

    def run(self, request):
        request.check_cancelled()
        ctx = request.context
        if (consulting(ctx) or council_guest(ctx)) and request.session_id:
            # Its scratch home went with its last turn (``Homes``): always starts a fresh conversation.
            request = dataclasses.replace(request, session_id=None)
        self.normalize_model_settings(ctx, ctx.model, ctx.effort)
        options = {**ctx.options, "harness_id": "agy", "harness_label": "Antigravity",
                   "error_texts": {**ctx.options.get("error_texts", {}), "authentication_error": NOT_LOGGED_IN}}
        request = dataclasses.replace(request, context=dataclasses.replace(ctx, options=options))
        rules, message = split_turn(request, CONTEXT_FILE)
        prompt_text, has_slash = _hoist_slash_command(message)
        stdin = json.dumps({"event": "user", "message": {"content": prompt_text}}, ensure_ascii=False) + "\n"
        argv, listed_model = self._command(ctx, request.session_id, allow_slash=has_slash)
        listed_aliases = self._listed_model_aliases(ctx, ctx.effort) if listed_model else ()
        env = native_env(self.environment(ctx))
        checkpoint_path = request.inputs.checkpoint_path if request.inputs else ""
        homes = Homes(ctx, rules, request.session_id, checkpoint_path=checkpoint_path)
        try:
            with extension_turn(ctx, env, run_id=request.inputs.run_id) as (env, switch):
                base_env = [env]

                def _switch(failure):
                    found = switch(failure)
                    if found is None:
                        return None
                    new_env, note = found
                    base_env[0] = new_env
                    return homes.env(new_env), note

                result = run_stream(request, argv, stdin, homes.env(env), listed_model=listed_model,
                                    listed_aliases=listed_aliases,
                                    switch=None if switch is None else _switch,
                                    homes=homes, refresh_env=lambda: homes.env(base_env[0]))
                if not homes.verified:
                    homes.check(result.session_id)
                settle = getattr(switch, "settle", None)
                return settle(result) if callable(settle) else result
        finally:
            homes.close()

    def prompt_runtime_note(self, ctx):
        if consulting(ctx):
            return "Antigravity 权限模式：只读咨询，只能读文件和搜索，写文件、执行命令、联网和子代理都会被拒绝"
        if ctx.options.get(TOOL_LIMIT) == LEAD:
            return ("Antigravity 权限模式：只读，这一轮写文件、执行命令和读网址都会被拒绝，Bridge 工具照常可用"
                    + ("；话题收到的附件（incoming_media 里的绝对路径）用 bridge_workspace 的 workspace_read_file 读"
                       if attachments_out_of_reach(ctx) else ""))
        target = remote_target(ctx)
        if target is not None:
            root_note = f"（根目录 {target.remote_root}）" if target.remote_root else ""
            if remote_read_only(ctx):
                return (f"Antigravity 远端只读模式：模型运行在本机，仅允许通过 win_exec MCP 只读访问节点 {target.node}{root_note}；"
                        "远端写入/命令与本机写/命令工具均已被移除并硬拦截")
            return (f"Antigravity 远端执行模式：模型运行在本机，所有远端代码读写与命令通过 win_exec MCP 发往节点 {target.node}{root_note}；"
                    "本机工作区为空占位目录，本机命令与非白名单文件读写已被守卫硬拦截")
        return ("Antigravity 权限模式：always-proceed（--dangerously-skip-permissions）" if ctx.skip_permissions
                else "Antigravity 权限模式：request-review，要批准的操作会被跳过")

    def prompt_notes(self, ctx):
        if consulting(ctx):
            return ()
        if ctx.options.get(TOOL_LIMIT) == LEAD:
            return ("跨轮等待或定时回看只通过检查点或负责人下一轮交接处理，禁止调用原生 schedule 工具。",)
        parts = (WRITE_IN_PARTS,) if _is_ordinary_topic_turn(ctx) else ()
        if parts and not device_of(ctx):
            parts += (BACKGROUND_JOBS,)
        return ("调 invoke_subagent 派发只读子代理后，不要循环调 manage_subagents 忙轮询，等系统异步唤醒交回结果；"
                "跨轮等待只写检查点 revisit，不要调用原生 schedule 工具。", *parts)

    def startup_lines(self, ctx):
        return [f"agy_cmd={ctx.backend_cmd} model={ctx.model or '(agy default)'} effort={ctx.effort or '(default)'} "
                f"home={native_home()}"]


def consulting(ctx) -> bool:
    """Whether ``ctx`` is a 协作 ask's turn on this machine (CONSULT; app/tool_limits.py refuses one on a device)."""
    return ctx.options.get(TOOL_LIMIT) == CONSULT and not device_of(ctx)


def council_guest(ctx) -> bool:
    """Whether ``ctx`` is a council guest turn on this machine: runs in a clean ScratchHome without owner MCP/plugins."""
    return bool(ctx.options.get("council_read_only")) and not device_of(ctx)


REMOTE_MCP_BRIDGE = Path(exec_targets.__file__).with_name("remote_mcp_bridge.py")
REMOTE_GUARD_HOOK = Path(__file__).with_name("remote_guard_hook.py")
REMOTE_GUARD_HOOK_NAME = "covey-remote-exec"
REMOTE_EXEC_SETTINGS = {"permissions": {"deny": ["command(*)", "run_command(*)"]}}
REMOTE_RULES_TEMPLATE = """# 远端执行模式（大脑在本机 · 执行环境在 {node}）

当前话题运行在 **模型与执行机器解耦模式**：
- 推理运行在本机，**真实文件与执行环境在远端节点 `{node}`**{root_hint}；本机工作目录仅为不含代码的空占位目录。
- **严禁**调用本机命令或读写本机代码（已被工具守卫硬拦截）；本机只放行当前话题上下文 `agy-turn.md`、本轮检查点文件、拉回的附件与 MCP schema。
- 所有远端操作必须经 `win_exec` MCP 服务器完成（Lazy 工具先用 `read_file` 读 `<appDataDir>/mcp/win_exec/<tool>.json` 再 `call_mcp_tool(ServerName="win_exec")`）：
  - `win_info` / `win_list` / `win_read` / `win_grep`：查环境、列目录、读和搜索远端文件；
  - `win_write` / `win_edit` / `win_exec`：修改远端文件或在远端执行命令（直接作用于远端机器，网络出错返回 `[uncertain]` 时禁止盲重试，须先只读核查远端状态）；
  - `win_pull_file`：把远端图片或日志拉回本机临时目录后再用 `read_file` 查看。
"""


REMOTE_RULES_READ_ONLY_TEMPLATE = """# 远端只读执行模式（大脑在本机 · 只读访问 {node}）

当前话题运行在 **远端只读模式（READ / LEAD）**：
- 推理运行在本机，**远端节点 `{node}`**{root_hint} 仅开放只读 MCP 工具（`win_info` / `win_list` / `win_read` / `win_grep` / `win_pull_file`）。
- **严禁**任何远端或本机写入、编辑或命令执行（`win_write`、`win_edit`、`win_exec` 与本机写/命令工具均已被移除并硬拦截）。
"""


def remote_read_only(ctx) -> bool:
    """Whether a remote-execution turn is restricted to read-only tools (e.g. READ or LEAD)."""
    return ctx.options.get(TOOL_LIMIT) in HELD


def remote_resolution(ctx):
    """Resolve ``(target, config_error)`` for ``ctx.workdir``; refuses unreadable primary or target config."""
    if device_of(ctx) or consulting(ctx) or council_guest(ctx):
        return None, ""
    return exec_targets.resolve(getattr(ctx, "workdir", None))


def remote_target(ctx):
    """Configured remote execution target (core/exec_targets.py) for ``ctx.workdir``, or None."""
    target, _ = remote_resolution(ctx)
    return target


def settings_args(ctx) -> list:
    """agy's ``--settings`` of a turn: READ_ONLY_SETTINGS for LEAD/READ, COUNCIL_READ_ONLY_SETTINGS for council guests,
    REMOTE_EXEC_SETTINGS for remote execution targets, plus ``OUTSIDE`` for CONSULT."""
    limit = ctx.options.get(TOOL_LIMIT)
    if limit == CONSULT:
        found = {**READ_ONLY_SETTINGS, **OUTSIDE}
    elif ctx.options.get("council_read_only"):
        found = COUNCIL_READ_ONLY_SETTINGS
    elif limit in HELD:
        found = READ_ONLY_SETTINGS
    else:
        target, config_error = remote_resolution(ctx)
        found = REMOTE_EXEC_SETTINGS if (target is not None or config_error) else None
    return ["--settings", json.dumps(found, separators=(",", ":"))] if found else []


@contextlib.contextmanager
def extension_turn(ctx, env, *, run_id=""):
    """``(env, switch)`` of a turn on this machine: ``accounts`` when two or more are configured, else the ``agy_turn``
    extension hook, else ``(env, None)``. A device's turn runs with the device's own agy and sign-in."""
    if device_of(ctx):
        yield env, None
        return
    if accounts.configured():
        with accounts.turn(ctx, env, run_id=run_id) as found:
            yield found
        return
    hook = extensions.hook("agy_turn")
    if hook is None:
        yield env, None
        return
    with hook.turn(ctx, env, run_id=run_id) as found:
        yield found


class Homes:
    """A turn of a topic on this machine, the butler's turn (``options["mcp_config"]``) and every turn with ``rules`` at
    system level run each agy process in a home of its own (backends/agy/home.py) over its environment's HOME; a CONSULT
    turn runs in a ScratchHome with ``consult_hook.py``. Any other turn runs in the environment as it is."""

    def __init__(self, ctx, rules="", conversation="", *, checkpoint_path=""):
        self.ctx, self.home, self.rules = ctx, None, "" if device_of(ctx) else str(rules or "")
        self.conversation = str(conversation or "")
        self.checkpoint_path = str(checkpoint_path or "")
        self.verified = False

    def env(self, env):
        """``env`` for the next process, the home of the one before removed."""
        self.close()
        if consulting(self.ctx):
            return self.consult_env(env)
        if council_guest(self.ctx):
            scratch = ScratchHome(Path(self.ctx.state_dir) / "tmp", env)
            path = scratch.__enter__()
            self.home = scratch
            if self.rules:
                try:
                    write_scratch_rules(path, self.rules)
                except OSError:
                    self.close()
                    raise
            return {**env, "HOME": str(path)}
        target, config_error = remote_resolution(self.ctx)
        if config_error:
            raise RuntimeError(config_error)
        if target is not None:
            return self.remote_env(env, target)
        config = home_config(self.ctx)
        key = "" if device_of(self.ctx) else str(getattr(self.ctx, "topic_id", "") or "")
        if not config and not self.rules and not key:
            return with_auto_compact_env(env)
        # The same name at each turn of the topic (even across AccountHome switches), so agy's prompt prefix stays cached.
        home = PrivateHome(self.ctx.state_dir, env.get("HOME") or Path.home(), config, env, key=key,
                           rules=self.rules, name_home=Path.home(), conversation=self.conversation,
                           workdir=getattr(self.ctx, "workdir", None))
        path = home.__enter__()
        self.home = home
        if home.note:
            logging.getLogger(__name__).warning("agy private home: %s", home.note)
        return {**with_auto_compact_env(env), "HOME": str(path)}

    def remote_env(self, env, target):
        """PrivateHome for a remote-execution workspace: isolated win_exec MCP + fail-closed PreToolUse guard."""
        refused = exec_targets.harness_refusal(target, "agy")
        if refused:
            raise RuntimeError(refused)
        read_only = remote_read_only(self.ctx)
        key = str(getattr(self.ctx, "topic_id", "") or "")
        real_home = Path(env.get("HOME") or Path.home())
        name_home = Path.home()
        state_dir = Path(self.ctx.state_dir)
        pull_dir = state_dir / "tmp" / "remote-pull" / (key or "turn")
        root_hint = f"（允许根目录 `{target.remote_root}`）" if target.remote_root else ""
        template = REMOTE_RULES_READ_ONLY_TEMPLATE if read_only else REMOTE_RULES_TEMPLATE
        remote_rules = template.format(node=target.node, root_hint=root_hint)
        full_rules = (self.rules.rstrip("\n") + "\n\n" + remote_rules) if self.rules else remote_rules
        base_servers = exec_targets.filter_remote_mcp_servers(
            ((self.ctx.options.get("mcp_config") or {}).get("mcpServers")) or {}
        )
        allow_servers = ["win_exec", *sorted(base_servers.keys())]

        def make_extra_files(home_path: Path, cfg_dir: Path) -> dict[str, str]:
            allow_read_dirs = [str(pull_dir)]
            for server_name in allow_servers:
                allow_read_dirs.append(str(home_path / ".gemini" / "antigravity-cli" / "mcp" / server_name))
                allow_read_dirs.append(str(real_home / ".gemini" / "antigravity-cli" / "mcp" / server_name))
                if key:
                    allow_read_dirs.append(str(store(key, name_home) / "mcp" / server_name))
            allow_read_files = []
            allow_write_files = []
            if key:
                topic_dir = state_dir / "topics" / key
                allow_read_dirs.append(str(topic_dir / "incoming_media"))
                allow_read_dirs.append(str(topic_dir / "handoff"))
                allow_read_files.append(str(topic_dir / CONTEXT_FILE))
            if self.checkpoint_path:
                allow_read_files.append(self.checkpoint_path)
                if not read_only:
                    allow_write_files.append(self.checkpoint_path)
            exec_cfg = {
                "relay_url": target.relay_url,
                "key_file": str(target.key_file),
                "node": target.node,
                "pull_dir": str(pull_dir),
                "direct_relay": target.direct_relay,
                "read_only": read_only,
            }
            guard_cfg = {
                "node": target.node,
                "read_only": read_only,
                "allow_mcp_servers": allow_servers,
                "allow_read_dirs": allow_read_dirs,
                "allow_read_files": allow_read_files,
                "allow_write_files": allow_write_files,
            }
            return {
                "remote-exec.json": json.dumps(exec_cfg, ensure_ascii=False, indent=2),
                "remote-guard.json": json.dumps(guard_cfg, ensure_ascii=False, indent=2),
            }

        def make_config(home_path: Path, cfg_dir: Path) -> dict:
            servers = dict(base_servers)
            servers["win_exec"] = {
                "command": sys.executable,
                "args": ["-I", "-B", str(REMOTE_MCP_BRIDGE.resolve()), str(cfg_dir / "remote-exec.json")],
                "env": {},
            }
            return {"mcpServers": servers}

        def make_hooks(home_path: Path, cfg_dir: Path) -> dict:
            command = " ".join(
                shlex.quote(str(part))
                for part in (
                    sys.executable, "-I", "-B",
                    str(REMOTE_GUARD_HOOK.resolve()),
                    str(cfg_dir / "remote-guard.json"),
                )
            )
            return {
                REMOTE_GUARD_HOOK_NAME: {
                    "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": command}]}]
                }
            }

        home = PrivateHome(
            self.ctx.state_dir, real_home, make_config, env, key=key, rules=full_rules,
            name_home=name_home, conversation=self.conversation,
            hooks=make_hooks, isolated_mcp=True, extra_files=make_extra_files,
            server_timeouts={"win_exec": target.timeout_seconds},
        )
        try:
            path = home.__enter__()
        except OSError as exc:
            raise RuntimeError(f"远端执行工具守卫没有写好（{type(exc).__name__}），这一轮没有启动") from None
        self.home = home
        if home.note:
            logging.getLogger(__name__).warning("agy private home: %s", home.note)
        return {**with_auto_compact_env(env), "HOME": str(path)}

    def consult_env(self, env):
        """A 协作 ask's turn (CONSULT): a scratch home over ``env``'s HOME with ``consult_hook.py`` as its one hook."""
        scratch = ScratchHome(Path(self.ctx.state_dir) / "tmp", env)
        path = scratch.__enter__()
        self.home = scratch
        try:
            write_consult_hooks(path)
        except OSError as exc:
            self.close()
            raise RuntimeError(f"只读咨询的工具守卫没有写好（{type(exc).__name__}），这一轮没有启动") from None
        return {**env, "HOME": str(path)}

    def switched(self, found):
        """The hook's ``(env, note)`` with this turn's home over ``env``; None stays None."""
        if found is None:
            return None
        env, note = found
        return self.env(env), note

    def required_servers(self) -> tuple[str, ...]:
        """Covey-injected MCP servers configured on the active private home (e.g. ('bridge',), ('win_exec',))."""
        home = self.home
        if home is None or device_of(self.ctx):
            return ()
        return tuple(getattr(home, "required_servers", ()) or ())

    def mcp_started_at(self) -> float:
        home = self.home
        return float(getattr(home, "mcp_started_at", 0.0) or 0.0) if home is not None else 0.0

    def verify_mcp(self, conversation, rows, stderr="", *, min_gen_idx=None) -> dict:
        """Verify required Covey-injected MCP servers actually mounted for this turn (lazy or eager),
        distinguishing stale historical schema files from real mount, and collect redacted diagnostics."""
        self.verified = True
        stderr_errors = mcp_stderr_lines(stderr)
        report = {
            "required": (),
            "missing": [],
            "missing_tools": {},
            "runtime_errors": [],
            "stderr_errors": stderr_errors,
            "cli_log_errors": [],
            "prompt_checked": False,
            "prompt_has_block": None,
            "schema_fresh": {},
            "reason": "",
        }
        home = self.home
        if home is None or device_of(self.ctx):
            return report
        required = self.required_servers()
        listed = getattr(home, "listed", None) or {}
        report["required"] = required
        if not required and not listed:
            return report
        home_path = home.path or home.home
        started_at = self.mcp_started_at()
        try:
            prompt_info = inspect_prompt_mcp(home_path, conversation, required, listed, min_gen_idx=min_gen_idx)
        except Exception:
            logging.getLogger(__name__).debug("agy prompt MCP check failed", exc_info=True)
            prompt_info = {"checked": False, "has_block": None, "missing_servers": [], "missing_tools": {}}
        report["prompt_checked"] = prompt_info["checked"]
        report["prompt_has_block"] = prompt_info["has_block"]
        report["missing_tools"] = prompt_info["missing_tools"]
        schema_fresh = {srv: schema_dir_fresh(home_path, srv, started_at) for srv in required}
        report["schema_fresh"] = schema_fresh
        runtime_errors = list(getattr(rows, "mcp_errors", ()) or ())
        if required and conversation:
            db_errs = db_mcp_step_errors(
                home_path, conversation,
                getattr(rows, "root_step_indices", None),
                resumed=bool(getattr(rows, "resumed", False)),
            )
            for item in db_errs:
                if item not in runtime_errors:
                    runtime_errors.append(item)
        report["runtime_errors"] = runtime_errors
        called_ok = set(getattr(rows, "mcp_called_ok", ()) or ())
        missing = []
        for srv in prompt_info["missing_servers"]:
            if srv not in called_ok and srv not in missing:
                missing.append(srv)
        for srv in missing_servers_from_errors(required, runtime_errors, stderr_errors, schema_fresh):
            if srv not in called_ok and srv not in missing:
                missing.append(srv)
        report["missing"] = missing
        if missing or stderr_errors:
            proc = getattr(rows, "process", None)
            proc_pid = getattr(proc, "pid", None) if proc is not None else None
            report["cli_log_errors"] = cli_log_mcp_lines(home_path, started_at, pid=proc_pid, conversation=conversation)
        reasons = []
        if missing:
            if prompt_info["checked"] and prompt_info["has_block"] is False:
                reasons.append("prompt 缺少 <mcp_servers>")
            elif prompt_info["missing_servers"]:
                reasons.append("prompt 缺少 " + ",".join(prompt_info["missing_servers"]))
            if runtime_errors:
                reasons.append(runtime_errors[0])
            if not reasons and stderr_errors:
                reasons.append(stderr_errors[0])
            stale_only = [s for s in missing if not schema_fresh.get(s)]
            if stale_only:
                reasons.append("无本轮新鲜 schema")
        elif stderr_errors:
            reasons.append(stderr_errors[0])
        report["reason"] = "；".join(reasons)
        return report

    def check(self, conversation):
        """Log any required MCP servers or tools agy dropped from ``conversation``'s latest request."""
        home = self.home
        if home is None or device_of(self.ctx):
            return
        required = self.required_servers()
        listed = getattr(home, "listed", None) or {}
        if not required and not listed:
            return
        try:
            prompt_info = inspect_prompt_mcp(home.path or home.home, conversation, required, listed)
        except Exception:
            logging.getLogger(__name__).debug("agy tools check failed", exc_info=True)
            return
        for server in prompt_info["missing_servers"]:
            logging.getLogger(__name__).warning(
                "agy left required MCP server %s out of the turn's prompt (has_block=%s)",
                server, prompt_info["has_block"],
            )
        for server, tools in prompt_info["missing_tools"].items():
            logging.getLogger(__name__).warning("agy left %d tool(s) of %s out of the turn's prompt: %s",
                                                len(tools), server, ", ".join(tools))

    def close(self):
        home, self.home = self.home, None
        if home is not None:
            home.__exit__(None, None, None)


class StreamRows:
    """What one run printed, fed line by line by the shared reader."""

    def __init__(self, request, adapter, expected_session, control=None, *, resumed=False):
        self.request, self.adapter, self.expected_session = request, adapter, expected_session
        self.control, self.resumed = control, resumed
        self.sid = self.result = None
        self.invalid = False
        self.process = None
        self.kinds = {}  # step_index -> step_type, of the root conversation's steps
        self.texts = {}  # step_index -> what an agent_response step wrote
        self.reply_usage = {}  # step_index -> the usage an agent_response step of the root ended DONE with
        # For StallWatch: when the process last printed a line (time.monotonic), the tool and subagent steps of any
        # conversation under way, until when a timer (schedule) of its waits, and whether a background subagent is out.
        self.last = time.monotonic()
        self.started_wall = int(time.time())
        self.user_index = None
        self.commands = frozenset()  # Immutable snapshot for the transcript reader.
        self.under_way = set()
        self.quiet_until = 0.0
        self.subagents_out = False
        # Root-turn MCP mount evidence & fail-closed external side-effect tracking (for safe auto-retry).
        self.root_step_indices = set()
        self.mcp_errors = []
        self.mcp_called_ok = set()
        self.mcp_in_flight = set()
        self.side_effect_tools = []

    def has_side_effects(self) -> bool:
        """Whether this process executed any step that may have caused external side effects (fail-closed)."""
        return bool(self.side_effect_tools or self.mcp_in_flight)

    def _track_root_mcp_and_effects(self, step) -> None:
        kind = step.get("step_type")
        index = step.get("step_index")
        if type(index) is int:
            self.root_step_indices.add(index)
        if kind == "subagent":
            self.side_effect_tools.append("subagent")
            return
        if kind != "tool":
            return
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        native = str(step.get("tool_name") or info.get("name") or "tool")
        params = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
        state = str(step.get("state") or "")
        err = str(info.get("error") or step.get("error") or "").strip()
        for item in _extract_mcp_runtime_errors(err):
            if item not in self.mcp_errors:
                self.mcp_errors.append(item)
        normalized = TOOL_NAMES.get(native, native)
        if native == "call_mcp_tool" or native.startswith(("mcp__", "mcp_")):
            step_key = index if type(index) is int else native
            if not ended(state):
                self.mcp_in_flight.add(step_key)
                return
            self.mcp_in_flight.discard(step_key)
            if state == "DONE" and not err:
                srv = str(params.get("ServerName") or params.get("server_name") or "").strip()
                if srv:
                    self.mcp_called_ok.add(srv)
                self.side_effect_tools.append(f"{native}:{srv}" if srv else native)
            return
        if normalized in MCP_RETRY_SAFE_TOOLS or native in MCP_RETRY_SAFE_TOOLS:
            return
        self.side_effect_tools.append(native)

    def reply(self):
        """The turn's answer: what the model wrote after its last step that was not writing (a tool, a subagent, a
        system message such as a subagent's return). agy's ``result.response`` joins everything the model wrote in
        the turn: the progress lines GEMINI.md asks for and the "waiting for the subagents" lines before the answer.
        '' when the answer is not the end of ``response`` (then ``response`` is taken as it is)."""
        response = str((self.result or {}).get("response") or "").strip()
        last = max((index for index, kind in self.kinds.items() if kind != "agent_response"), default=-1)
        answer = "".join(self.texts[index] for index in sorted(self.texts) if index > last).strip()
        return answer if answer and response.endswith(answer) else response

    @property
    def truncated(self) -> bool:
        """Whether the root conversation's last reply was cut off on its way: its agent_response step ended DONE with
        no token counted and no tool or subagent step after it. A step with no usage at all counts only when the
        result's usage says 0 too (an agy that tells its usage on the result alone)."""
        if self.result is None or not self.reply_usage:
            return False
        # ``default``: a malformed row may have said another step_type for the step since (``kinds`` keeps the last).
        last = max((index for index, kind in self.kinds.items() if kind == "agent_response"), default=None)
        if last is None or last not in self.reply_usage or any(
                kind in ("tool", "subagent") and index > last for index, kind in self.kinds.items()):
            return False
        spent = spent_tokens(self.reply_usage[last])
        return spent is False or (spent is None and spent_tokens(self.result.get("usage")) is False)

    def observe(self, p):
        self.process = p
        self.last = time.monotonic()  # Quiet from its start: not any preparation before it.
        if self.control is not None:
            self.control.started(p)
        try:
            self.request.observers.process(p)
        except Exception:
            pass

    def track(self, step):
        """``under_way``, ``quiet_until`` and ``subagents_out`` after a step_update of any conversation."""
        conversation = step.get("conversation_id") or self.sid
        kind = step.get("step_type")
        if conversation == self.sid and kind == "system_message":
            self.subagents_out = False
        if kind not in ("tool", "subagent"):
            return
        if conversation == self.sid and kind == "subagent" and ended(step.get("state")):
            self.subagents_out = True
        key = (conversation, step.get("step_index"))
        if ended(step.get("state")):
            self.under_way.discard(key)
        else:
            self.under_way.add(key)
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
        index = step.get("step_index")
        if conversation == self.sid and kind == "tool" and type(index) is int:
            if ended(step.get("state")):
                self.commands -= {index}
            elif (step.get("tool_name") or info.get("name")) == "run_command":
                self.commands |= {index}
        seconds = parameters.get("DurationSeconds")
        if (str(step.get("tool_name") or info.get("name") or "") == "schedule" and isinstance(seconds, (int, float))
                and not isinstance(seconds, bool) and seconds > 0):
            self.quiet_until = max(self.quiet_until, time.monotonic() + min(float(seconds), MAX_TIMER_SECONDS))

    def on_line(self, line):
        # Never raise here: the shared reader still owns draining and reaping the process.
        self.last = time.monotonic()
        try:
            row = json.loads(line)
        except ValueError:
            self.invalid = True
            return
        if not isinstance(row, dict):
            self.invalid = True
            return
        kind = row.get("event")
        if kind == "init":
            init = row.get("init") if isinstance(row.get("init"), dict) else {}
            value = row.get("conversation_id") or init.get("conversation_id")
            if (self.sid is not None or not isinstance(value, str) or not UUID_RE.fullmatch(value)
                    or (self.expected_session is not None and value != self.expected_session)):
                self.invalid = True
                return
            self.sid = value
            self.adapter.conversation = value
            self.adapter.root_ids.update(child_evidence.aliases(self.adapter.directory(), value))
            self.adapter.root_ids.add(value.lower())
            if not self.resumed:  # A process after a supplement goes on with the conversation already reported.
                try:
                    self.request.observers.session(value)
                except Exception:
                    pass
            return
        if kind == "result":
            result = row.get("result")
            if self.result is not None or not isinstance(result, dict):
                self.invalid = True
                return
            if self.sid is not None and result.get("conversation_id") not in (None, "", self.sid):
                self.invalid = True
                return
            self.result = result
        elif kind == "step_update":
            step = row.get("step_update")
            if self.sid is None or self.result is not None or not isinstance(step, dict):
                self.invalid = True
                return
            try:
                self.track(step)
            except Exception:
                pass  # Only StallWatch reads it.
            if step.get("conversation_id") not in (None, self.sid):
                # A subagent's steps carry their own conversation; never the root's answer.
                try:
                    with self.adapter.lock:
                        self.adapter.accept_subagent(step, time.time())
                except Exception:
                    pass
                return
            try:
                self._track_root_mcp_and_effects(step)
            except Exception:
                pass
            index = step.get("step_index")
            if type(index) is int:
                self.kinds[index] = str(step.get("step_type") or "")
                if self.kinds[index] == "user_input":
                    self.user_index = index
                    if self.control is not None:
                        # Only now has agy taken this process's words into the conversation: a supplement's SIGINT
                        # between init and user_input aborts the initial send and loses the turn's original message.
                        with self.control.lock:
                            self.control.ready = not self.control.closing
                    try:
                        self.adapter.emit("model_request", {})
                    except Exception:
                        pass
                if self.kinds[index] == "agent_response" and isinstance(step.get("text_delta"), str):
                    self.texts[index] = self.texts.get(index, "") + step["text_delta"]
                if self.kinds[index] == "agent_response" and step.get("state") == "DONE":
                    self.reply_usage[index] = step.get("usage")
        try:
            with self.adapter.lock:
                self.adapter.accept(row, time.time())
        except Exception:
            pass  # Observability never decides the outcome.


def error_code(error):
    """The failure code agy's ``result.error`` names, '' for none of these: a region block, a login (never retried),
    a safety block (``policy_refusal``), a model the account cannot use (``model_unavailable``), a spent quota
    (never retried), a limit or a quota that resets by itself (``rate_limited``), a passing server fault
    (``server_fault``); the last two are what app/auto_retry.py retries."""
    if REGION_RE.search(error):
        return "region_blocked"
    if AUTH_TIMEOUT_RE.search(error):
        return "server_fault"
    if AUTH_RE.search(error):
        return "authentication_error"
    if POLICY_RE.search(error):
        return "policy_refusal"
    if MODEL_RE.search(error):
        return "model_unavailable"
    if QUOTA_RE.search(error) and not WINDOW_RE.search(error):
        return "quota_exhausted"
    if LIMIT_RE.search(error) or QUOTA_RE.search(error):
        return "rate_limited"
    if FAULT_CODES.search(error) or FAULT_RE.search(error):
        return "server_fault"
    return ""


def parse_available_models(stderr) -> list[str]:
    """Parse ``Available models:`` entries emitted by agy on stderr (indented lines or inline comma list)."""
    lines = str(stderr or "").splitlines()
    found: list[str] = []
    collecting = False
    for raw in lines:
        m = re.match(r"^\s*Available models:\s*(.*)$", raw, re.I)
        if m:
            collecting = True
            tail = m.group(1).strip()
            if tail:
                for part in tail.split(","):
                    item = part.strip()
                    if item:
                        found.append(item)
            continue
        if collecting:
            if not raw.strip():
                collecting = False
                continue
            if raw[0] in (" ", "\t", "-", "*"):
                item = raw.lstrip(" \t-*").strip()
                if item:
                    found.append(item)
            else:
                collecting = False
    return found


def _normalize_model_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")


def _split_model_effort(slug: str) -> tuple[str, str]:
    base, _, effort = slug.rpartition("-")
    if effort in EFFORTS and base:
        return base, effort
    return slug, ""


def _stem_and_versions(base_slug: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    tokens = [tok for tok in base_slug.split("-") if tok]
    stem = tuple(tok for tok in tokens if not tok.isdigit())
    versions = tuple(tok for tok in tokens if tok.isdigit())
    return stem, versions


def _model_forms(text: str) -> list[str]:
    """Normalized slug forms for a model label or ``Available models:`` entry (``slug (Display Name)``,
    ``slug\\tDisplay Name``, plain slug, or plain display name)."""
    raw = str(text or "").strip()
    if not raw:
        return []
    forms: list[str] = []
    if "\t" in raw:
        left, _, right = raw.partition("\t")
        for part in (left, right):
            slug = _normalize_model_slug(part)
            if slug and slug not in forms:
                forms.append(slug)
        return forms
    idx = raw.find("(")
    if idx > 0 and raw.endswith(")") and " " not in raw[:idx].strip():
        prefix = raw[:idx].strip()
        inner = raw[idx + 1:-1].strip()
        for part in (prefix, inner):
            slug = _normalize_model_slug(part)
            if slug and slug not in forms:
                forms.append(slug)
    full = _normalize_model_slug(raw)
    if full and full not in forms:
        forms.append(full)
    return forms


def _model_slugs_match(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    l_base, l_eff = _split_model_effort(left)
    r_base, r_eff = _split_model_effort(right)
    if l_eff and r_eff and l_eff != r_eff:
        return False
    if l_base == r_base:
        return True
    l_stem, l_ver = _stem_and_versions(l_base)
    r_stem, r_ver = _stem_and_versions(r_base)
    # Display names may omit the numeric family version (e.g. "Gemini Neon (High)" vs "gemini-4-neon-high"),
    # while distinct explicit numeric versions (e.g. "gemini-3-neon" vs "gemini-4-neon") must never match.
    return bool(l_stem and l_stem == r_stem and (not l_ver or not r_ver))


def _explicit_versions(forms: list[str]) -> set[tuple[str, ...]]:
    versions: set[tuple[str, ...]] = set()
    for form in forms:
        base, _ = _split_model_effort(form)
        _, ver = _stem_and_versions(base)
        if ver:
            versions.add(ver)
    return versions


def available_models_contains(available: list[str], model: str, *, aliases: tuple[str, ...] = ()) -> bool:
    """Whether ``model`` (slug or display name, plus optional catalog ``aliases``) matches any entry parsed from
    ``Available models:``."""
    if not available:
        return False
    targets: list[str] = []
    for raw in (model, *aliases):
        for form in _model_forms(raw):
            if form not in targets:
                targets.append(form)
    if not targets:
        return False
    target_versions = _explicit_versions(targets)
    for entry in available:
        forms = _model_forms(entry)
        entry_versions = _explicit_versions(forms)
        # If both the target and the entry declare explicit numeric versions (e.g. gemini-3-neon vs
        # "gemini-4-neon-high (Gemini Neon (High))"), they must agree — never bypass via the unversioned display name.
        if target_versions and entry_versions and target_versions.isdisjoint(entry_versions):
            continue
        if any(_model_slugs_match(target, form) for target in targets for form in forms):
            return True
    return False


def _touch_catalog_refresh_hint(state_dir) -> None:
    """Bump a stat-only hint file so Bridge's catalog watcher refreshes launch-models/agy.json asynchronously."""
    if not state_dir:
        return
    try:
        hint = Path(state_dir) / "launch-models" / REFRESH_HINT_FILE
        hint.parent.mkdir(parents=True, exist_ok=True)
        hint.write_text(f"{time.time():.3f}\n", encoding="utf-8")
    except OSError:
        pass


def is_transient_model_map(words, began: bool = False, *, stderr: str = "", listed_model: str = "",
                           listed_aliases: tuple[str, ...] = ()) -> bool:
    """Whether ``words`` indicates a transient AGY model-mapping lookup miss eligible for 1x short retry.

    Guard order (preserving 05b80e40c):
    1. When stderr includes a non-empty ``Available models:`` list that omits the requested model, returns False
       immediately so the turn fails fast as ``model_unavailable`` instead of retrying an absent/removed model.
    2. Before the conversation began (``not began``), ``UNSTARTED_MODEL_MAP_RE`` (``invalid model selection`` or
       ``--effort is not supported``) qualifies for one short retry.
    3. Once the conversation began, ``EFFORT_MISMATCH_RE`` is never retried; transient lookup misses
       (``TRANSIENT_MODEL_MAP_RE`` or listed ``not recognized``) still qualify.
    """
    text = str(words or "")
    if not text:
        return False
    avail = parse_available_models(stderr)
    m = MODEL_NOT_RECOGNIZED_RE.search(f"{text}\n{stderr or ''}")
    target = listed_model or (m.group(1) if m else "")
    if avail and target and not available_models_contains(avail, target, aliases=listed_aliases):
        return False
    if not began and UNSTARTED_MODEL_MAP_RE.search(text):
        return True
    if EFFORT_MISMATCH_RE.search(text):
        return False
    if TRANSIENT_MODEL_MAP_RE.search(text):
        return True
    if listed_model and m is not None and (not avail or available_models_contains(avail, listed_model, aliases=listed_aliases)):
        return True
    return False


def stream_outcome(rows, rc, cancel_event, stderr=""):
    """(status, code) of a run whose output the reader has drained; ("completed", "") when the result's
    ``response`` is the reply, never when its last reply was cut off (STREAM_TRUNCATED)."""
    result = rows.result or {}
    status, error = result.get("status"), str(result.get("error") or "")
    if rows.invalid:
        return "failed", "protocol_error"
    if status == "ERROR" or (rows.result is None and type(rc) is int and rc != 0):
        code = error_code(error) or (
            error_code(ERROR_ID_RE.sub("", str(stderr or ""))) if rows.sid is None
            else ("authentication_error" if auth_failure(stderr) else "")
        )
        if code in RETRIED and cancel_event is not None and cancel_event.is_set():
            return "cancelled", "cancelled"  # The stop's own end (a cut stream, a closed connection): no fault.
        if code:
            return "failed", code
    if status in ("CANCELED", "INTERRUPTED") and cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    if type(rc) is not int or rc != 0:
        return "failed", "process_exit" if rows.result is None else "root_failed"
    if not (rows.sid and rows.result is not None):
        return "failed", "root_incomplete"
    if status != "SUCCESS":
        return "failed", "root_failed"
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    if getattr(rows, "truncated", False):
        return "failed", STREAM_TRUNCATED
    text = result.get("response")
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        return "failed", "output_missing"
    return "completed", ""


def stderr_lines(stderr):
    """agy's last lines of stderr for the failure log, credentials hidden and its sign-in URL left out; a long one cut in
    its middle (LINE_CHARS), its end kept."""
    lines = [line for line in str(stderr or "").splitlines() if line.strip() and "oauth2" not in line]
    return [cut_middle(redact(line), LINE_CHARS, LINE_TAIL) for line in lines[-STDERR_LINES:]]


def auth_failure(stderr):
    """Whether agy stopped for want of a login (excluding transient network/proxy auth timeouts)."""
    cleaned = ERROR_ID_RE.sub("", stderr or "")
    if AUTH_TIMEOUT_RE.search(cleaned):
        return False
    return bool(AUTH_RE.search(cleaned))


def bare_400(words) -> bool:
    """Whether ``words`` name a 400 of Google's and every one of them is its INVALID_ARGUMENT with no reason (BARE_400_RE)."""
    bare = len(BARE_400_RE.findall(words))
    return bare > 0 and bare == len(CODE_400_RE.findall(words))


def lost_midway(rows, stderr) -> str:
    """Which model request of its conversation under way a failed process lost, '' for none: one answered NOT_FOUND
    (LOST_MIDWAY_RE) or INVALID_ARGUMENT with no reason (``bare_400``), both of Google's server. The steps before it are
    done and kept, so run_stream goes on in the same conversation once; a second one ends the turn, a NOT_FOUND as the
    server fault ``outcome`` says it, a bare 400 as root_failed, not retried later."""
    if rows.sid is None:
        return ""
    words = error_words(rows, stderr)
    return NOT_FOUND if LOST_MIDWAY_RE.search(words) else BARE_400 if bare_400(words) else ""


def error_id(stderr) -> str:
    """The ``error_id`` agy's last AGY_ERROR line gives the failed request ("<trajectory>-<step>"), '' for none: the
    failure card's 报错号, what Antigravity's side would look the request up by."""
    for line in reversed(str(stderr or "").splitlines()):
        found = ERROR_ID_RE.search(line) if "AGY_ERROR" in line else None
        if found:
            return found[1]
    return ""


# The last reply is the turn's whole answer: StreamRows.reply() takes only what the last process wrote.
WHOLE_REPLY = "最后的回复要写完整的结论，不要只写补充之后的部分。"
RESUMED = ("用户补充（你刚才的执行被这条补充打断了，已经做完的仍然有效，停下来的命令没有跑完；"
           f"先看补充，再决定怎么接着做。{WHOLE_REPLY}）：\n")
# A supplement that waited for the running step to end (AgyControl.step_done): nothing was cut off.
BETWEEN_RESUMED = ("用户补充（上一步做完后停下来读这条补充，已经做完的仍然有效；"
                   f"先看补充，再决定怎么接着做。{WHOLE_REPLY}）：\n")
STOP_SECONDS = 5  # How long the commands a stopped turn left running get to exit before they are killed.
# A process that failed as one of these may go on in another environment, when the agy_turn hook gives one (``switch``).
SWITCHED = ("quota_exhausted", "rate_limited", "authentication_error")
MAX_SWITCHES = 3  # How many times one turn goes on in another environment.
SWITCH_RESUMED = f"（刚才的执行因为模型额度或登录的问题停下了，已经做完的仍然有效；接着完成上面的要求。{WHOLE_REPLY}）"
SWITCH_NOTE = "换个环境接着做"  # The line in 执行过程 when the hook gives none.
# agy missed its model mapping once (is_transient_model_map) after it had taken the words in.
MAX_MAP_RETRIES = 1
MAP_RETRY_DELAY = 1.5
MAP_RESUMED = ("（刚才那次模型请求 Antigravity 偶发没找到模型映射，Bridge 在同一个会话里接着做：已经做完的仍然有效，"
               f"没有命令被打断；上一条回复如果已经写完，把它完整地再写一遍。{WHOLE_REPLY}）")
# agy started without mounting a required Covey-injected MCP server (bridge / win_exec) and no external side effects
# happened yet: reconnect in a fresh private home once within the same conversation.
MAX_MCP_RETRIES = 1
MCP_RETRY_DELAY = 1.5
MCP_RESUMED = ("（刚才那次启动因 Antigravity 偶发漏挂必需的 MCP 工具（{servers}），Bridge 已重新拉起进程并在同一个会话里重连 MCP；"
               f"请直接调用所需 MCP 工具完成上面的用户要求。{WHOLE_REPLY}）")
MCP_RETRY_NOTE = "Antigravity 启动偶发漏挂必需 MCP（{servers}），正在自动重连并重试一次"
# One model request of the conversation answered NOT_FOUND (code 404), or INVALID_ARGUMENT (code 400) with no reason, by
# Antigravity's server (lost_midway, LOST_WHAT says which): the conversation and its steps are whole, so it goes on once
# in the same conversation.
MAX_LOST = 1
LOST_RETRY_DELAY = 1.5  # Short backoff before resuming after a bare 400 so transient server/session state settles.
LOST_WHAT = {"not_found": "NOT_FOUND（404）", "bare_400": "INVALID_ARGUMENT（400，没说原因）"}
LOST_RESUMED = ("（刚才那次模型请求被 Antigravity 的服务端回了 {what}，只丢了这一次请求，Bridge 在同一个会话里接着做："
                f"已经做完的仍然有效，没有命令被打断；上一条回复如果已经写完，把它完整地再写一遍。{WHOLE_REPLY}）")
LOST_NOTE = "Antigravity 服务端对一次模型请求回了 {what}，在同一个会话里接着做"
# The root conversation's last reply was cut off on its way though agy took it for whole (StreamRows.truncated):
# the tool call it was writing never ran. Goes on once in the same conversation; cut off again fails as server_fault.
TRUNCATED_WHAT = "你上一条回复在生成途中被截断了：Bridge 只收到了前面一部分，里面要调的工具一个都没有执行"
TRUNCATED_RESUMED = (f"（{TRUNCATED_WHAT}。Bridge 在同一个会话里接着做：已经做完的仍然有效，接着把没做完的做完；"
                     f"要写的大文件分几次写，先写骨架，再分次追加或编辑，每次不超过约 300 行。{WHOLE_REPLY}）")
TRUNCATED_BEFORE = f"（{TRUNCATED_WHAT}；要写的大文件分几次写，每次不超过约 300 行。）\n\n"
TRUNCATED_NOTE = "模型回复在生成中被截断，在同一个会话里接着做"
TRUNCATED_SAID = "Antigravity 的模型回复在生成途中被截断：只收到前面一部分，没有用量，也没有工具调用"
# StallWatch (T1051): a process that printed nothing this long while none of its steps was under way is stopped, its
# model request hung.
STALL_SWITCH = "COVEY_AGY_STALL_MINUTES"
STALL_MINUTES = 10
FIRST_EVENT_SWITCH = "COVEY_AGY_FIRST_EVENT_SECONDS"
FIRST_EVENT_DEFAULT = 0  # 0: disabled by default; set e.g. 90 to fail fast when no CLI/model event arrives.
MAX_STALLS = 2  # Hung requests of one turn that go on in the same conversation; the next one fails it as server_fault.
STALL_LOOK = 5.0  # Seconds between two looks of StallWatch.
MAX_TIMER_SECONDS = 86400  # Longest wait of a timer (schedule) StallWatch allows for.
STALL_RESUMED = ("（刚才那次模型请求{quiet}没有任何回应，Bridge 停下了它，在同一个会话里接着做：已经做完的仍然有效，"
                 "没有命令被打断。{subagents}上一条回复如果已经写完，把它完整地再写一遍。最后的回复要写完整的结论。）")
SUBAGENTS_CUT = "在后台跑的子 Agent 也一起停了，还要它的结果就重新派。"
STALL_NOTE = "模型请求{quiet}没有回应，已停下这次请求，在同一个会话里接着做（第 {n} 次）"
STALL_SAID = "Antigravity 的模型请求连续 {n} 次{quiet}没有回应"
STALL_SAID_ONCE = "Antigravity 的模型请求{quiet}没有回应"


def child_grace_seconds():
    if cenv.get("COVEY_AGY_STEER_WAIT", "").strip() != "1":
        return 0
    try:
        seconds = int(cenv.get("COVEY_AGY_STEER_WAIT_SECONDS", "30"))
    except ValueError:
        return 30
    return seconds if 1 <= seconds <= 300 else 30


def stall_seconds() -> float:
    """COVEY_AGY_STALL_MINUTES (STALL_MINUTES when unset or not a whole number of 0 to 1440) in seconds; 0: no
    StallWatch."""
    raw = str(cenv.get(STALL_SWITCH, "") or "").strip()
    try:
        minutes = int(raw) if raw else STALL_MINUTES
    except ValueError:
        minutes = STALL_MINUTES
    return float((minutes if 0 <= minutes <= 1440 else STALL_MINUTES) * 60)


def quiet_words(seconds) -> str:
    """" 10 分钟" (" 30 秒" under a minute): how long a hung request said nothing, as STALL_RESUMED says it."""
    return f" {round(seconds / 60)} 分钟" if seconds >= 60 else f" {round(seconds)} 秒"


def descendants(root):
    """The identities of this user's processes under ``root`` now (agy's commands and helpers)."""
    parents = procfs.all_ppids()
    found, frontier = [], [root]
    while frontier:
        parent = frontier.pop()
        for pid, ppid in parents.items():
            if ppid == parent:
                identity = process_identity(pid)
                if identity is not None:
                    found.append(identity)
                    frontier.append(pid)
    return found


def stop_left(identities):
    """Stop the processes of ``identities`` still alive, each checked against its identity first (never a
    recycled PID): TERM, STOP_SECONDS, then KILL."""
    alive = [identity for identity in identities if is_owned(identity)]
    for signum in (signal.SIGTERM, signal.SIGKILL):
        for identity in alive:
            if is_owned(identity):
                try:
                    os.kill(int(identity["pid"]), signum)
                except OSError:
                    pass
        deadline = time.monotonic() + STOP_SECONDS
        while signum == signal.SIGTERM and time.monotonic() < deadline and any(map(is_owned, alive)):
            time.sleep(0.1)


class AgyControl:
    """The task's controls: a supplement is held and is the next process's message. While a tool or subagent step runs
    it waits for the step to end (``step_done``), then stops the running agy (SIGINT); with no step running it stops it
    at once. ``stop_command`` stops the step's command for an urgent one. Writes are never replayed (rule 6): an
    accepted supplement is held here until a process takes it. On a device (``device``) there is no supplement:
    ``supports_steer`` is false, so app/steering.py sends none."""
    native_blocking_questions = False
    supports_steer = True
    awaiting_answer = False

    def __init__(self, emit, *, device=False):
        self.emit = emit
        self.device = bool(device)
        if self.device:
            self.supports_steer = False
        self.user_requests = set()
        self.lock = threading.Lock()
        self.process = None
        # The running process took its words in (root user_input step, StreamRows.on_line); a supplement before it
        # gets SteerNotReady so steering holds and retries it once agy has accepted the prompt.
        self.ready = False
        self.closing = False
        self.pending = []  # (text, event id), until a process takes them
        self.child_grace = 0 if device else child_grace_seconds()
        self.children = set()
        self.timer = None
        self.child_deadline = None
        self.draining = False
        self.adapter = None
        self.reaper = None  # The thread that stops what a stopped process left running, once it has exited.
        self.stopping = False
        self.steps = {}  # The running process's tool and subagent steps still running: step key -> its command ("" none).
        self.cut = False  # The process was stopped while a step ran or at once (not between two steps): RESUMED says so.
        self.note = ""  # What stop_command tells the model of why its command ended, ahead of the supplements.
        self.stalled = False  # StallWatch stopped the running process: its model request hung (``take_stall``).

    def child_started(self, sid):
        with self.lock:
            self.children.add(sid)
            # A supplement may already be held for the invoke step, before the
            # CLI publishes the child ID. Use the original deadline, even then.
            if self.child_deadline is not None:
                self.arm(max(0, self.child_deadline - time.monotonic()))

    def arm(self, seconds):
        if self.timer or self.stopping or self.draining or self.closing or not self.children:
            return
        timer = threading.Timer(seconds, lambda: self.expire(timer))
        timer.daemon = True
        self.timer = timer
        timer.start()

    def child_ended(self, sid):
        with self.lock:
            self.children.discard(sid)
            if self.timer and not self.children:
                self.disarm()
                if self.pending and not self.steps and not self.closing and not self.draining:
                    self.interrupt(cut=False)

    def disarm(self):
        # Caller holds self.lock. A callback already running must also match by identity.
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def expire(self, timer):
        # Same lock order as the stream reader. No control/record lock during SQLite reads or emits.
        adapter = self.adapter
        with adapter.lock if adapter else contextlib.nullcontext():
            with self.lock:
                if self.timer is not timer:
                    return
            try:
                if adapter:
                    adapter.reconcile_children(time.time())
            finally:
                with self.lock:
                    if self.timer is timer:
                        self.disarm()
                        if self.pending and not self.steps and not self.closing and not self.draining:
                            self.interrupt(cut=True)

    def settling(self):
        with self.lock:
            self.draining = True
            self.disarm()
            if self.closing:
                return "turn_stopped"
            if self.stalled:
                return "stall"
            return "steer_cut" if self.pending else "parent_finished"

    def steer(self, text, event_id):
        if self.device:
            raise SteerRefused("设备上的 Antigravity 不能在执行中补充，请发送下一轮要求")
        with self.lock:
            refuse_steer(text, closing=self.closing, ready=self.ready or self.stopping, label="Antigravity")
            self.pending.append((steer_text(text), event_id))
            if self.child_grace and len(self.pending) == 1:
                self.child_deadline = time.monotonic() + self.child_grace
                self.arm(self.child_grace)
            if self.stopping or self.steps or self.timer or (self.child_grace and self.draining):
                # Already stopping for an earlier one: both go on together. A step runs: its end (step_done) stops the
                # process, so a command such as the whole test run is not cut off by a supplement.
                return
            self.interrupt(cut=True)

    def interrupt(self, *, cut):
        """Stop the running agy with SIGINT, its reaper after it. Under ``self.lock``. Nothing when there is none
        running (between two processes: the next one takes the supplements)."""
        process = self.process
        if self.stopping or process is None or process.poll() is not None:
            return False
        self.disarm()
        self.stopping = True
        self.cut = self.cut or cut
        left = descendants(process.pid)
        try:
            os.kill(process.pid, signal.SIGINT)
        except OSError:
            pass
        # Once agy has exited: a command it left may hold its output open, so this cannot wait for its end.
        self.reaper = threading.Thread(target=self.reap, args=(process, left), daemon=True)
        self.reaper.start()
        return True

    def step_started(self, key, command=""):
        with self.lock:
            self.steps[key] = str(command or "")

    def step_done(self, key):
        """A step ended. The last one running with a supplement held stops the process, once (``stopping``)."""
        with self.lock:
            self.steps.pop(key, None)
            if self.steps or not self.pending or self.closing or self.timer or (self.child_grace and self.draining):
                return
            self.interrupt(cut=False)

    def stop_command(self, note=""):
        """Stop the command the running step is, so the supplements held are read now (app/steer_interrupt.py): the
        same SIGINT as a supplement at once, ``note`` (why the command ended) ahead of them in the next process's
        message. Returns {"stopped": [commands]}, {"kept": command} for one never stopped (core/steer.py
        ``keeps_running``), or {"reason": why nothing was stopped}."""
        with self.lock:
            if self.device:
                return {"reason": "任务在设备上运行，不能从这里停命令"}
            if self.closing:
                return {"reason": "任务正在收尾"}
            if self.stopping:
                return {"reason": "任务正在停下来读补充"}
            if not self.steps:
                return {"reason": "模型现在没有在等命令"}
            commands = [command for command in self.steps.values() if command]
            if not commands:
                return {"reason": "模型现在在等子任务，不是命令"}
            kept = next((command for command in commands if keeps_running(command)), None)
            if kept is not None:
                return {"kept": kept}
            if not self.pending:
                return {"reason": "没有等着读的补充"}
            if not self.interrupt(cut=True):
                return {"reason": "任务进程已经结束"}
            if note:
                self.note = steer_text(note)
        return {"stopped": commands}

    @staticmethod
    def reap(process, left):
        """Until agy has exited, keep adding what runs under it (a command it was starting as it was stopped), then
        stop what is left; one that will not exit in STOP_SECONDS * 6 is stopped with its group."""
        seen = {identity["pid"]: identity for identity in left}
        deadline = time.monotonic() + STOP_SECONDS * 6
        while process.poll() is None and time.monotonic() < deadline:
            seen.update((identity["pid"], identity) for identity in descendants(process.pid))
            time.sleep(0.05)
        if process.poll() is None:
            stop_group(process, STOP_SECONDS)
        stop_left(list(seen.values()))

    def take(self):
        """The held supplements as the next process's message and their event ids; ('', []) when none."""
        with self.lock:
            self.disarm()
            self.draining = True
            reaper, self.reaper = self.reaper, None
        if reaper is not None:
            reaper.join()
        with self.lock:
            pending, self.pending = self.pending, []
            cut, note, self.cut, self.note = self.cut, self.note, False, ""
            self.stopping, self.ready = False, False
            self.steps.clear()
            self.children.clear()
            self.child_deadline = None
        if not pending:
            return "", []
        words = "\n\n".join(text for text, _ in pending)
        if self.child_grace and self.adapter:
            with self.adapter.lock:
                missing = [sid for sid, item in self.adapter.subagents.items()
                           if item.get("end_reason") == "steer_cut" and not item.get("returned_at")
                           and sid in self.adapter.segment_children]
            if missing:
                words = ("切换前未收到回传的子 Agent（已中断）：" + "、".join(missing)
                         + "。先核对已有结果和副作用，不要自动重派。\n\n" + words)
        return (RESUMED if cut else BETWEEN_RESUMED) + (note + "\n\n" if note else "") + words, [event_id for _, event_id in pending]

    def stall(self, process):
        """StallWatch found ``process``'s request hung: stop it as for a supplement between two steps, once. False when
        it is not the running one (a watch late after its process ended), stopping already, ending or gone."""
        with self.lock:
            if (process is None or process is not self.process or self.closing or self.stopping or self.timer
                    or not self.interrupt(cut=False)):
                return False
            self.stalled = True
            return True

    def take_stall(self):
        """Whether StallWatch stopped the process that ended, once (after ``take``)."""
        with self.lock:
            stalled, self.stalled = self.stalled, False
        return stalled

    def started(self, process):
        with self.lock:
            self.process, self.ready = process, False
            self.draining = False

    def answer(self, request_id, answers):
        raise SteerRefused("Antigravity 没有原生问题")

    def reject_question(self, request_id, reason):
        raise SteerRefused("Antigravity 没有原生问题")

    def wait_for_answer(self, question):
        pass

    def close(self):
        with self.lock:
            self.closing, self.ready = True, False
            self.disarm()
            process = self.process
        if process is not None and process.poll() is None:
            stop_group(process, STOP_SECONDS)


def first_event_seconds() -> float:
    """COVEY_AGY_FIRST_EVENT_SECONDS (0 when unset or invalid; clamped 0..1800): early stall threshold before any step arrives."""
    raw = str(cenv.get(FIRST_EVENT_SWITCH, "") or "").strip()
    try:
        secs = int(raw) if raw else FIRST_EVENT_DEFAULT
    except ValueError:
        secs = FIRST_EVENT_DEFAULT
    return float(secs if 0 <= secs <= 1800 else FIRST_EVENT_DEFAULT)


class StallWatch:
    """One agy process's watch: once it has printed nothing for ``seconds`` (``rows.last``, or the end of a timer it waits
    for, ``rows.quiet_until``) while none of its tool or subagent steps is under way (``rows.under_way``), its model
    request hung, and ``control.stall`` stops it. When ``first_event`` > 0 and no step has arrived yet, that shorter
    threshold applies first. Looks every ``look`` seconds until ``stop``; both 0: never."""

    def __init__(self, control, rows, seconds, look=None, *, first_event: float = 0.0):
        self.control, self.rows, self.seconds = control, rows, seconds
        self.first_event = float(first_event or 0.0)
        self.look = STALL_LOOK if look is None else look
        self.done = threading.Event()

    def start(self):
        if self.seconds > 0 or self.first_event > 0:
            threading.Thread(target=self.run, name="agy-stall-watch", daemon=True).start()
        return self

    def threshold(self) -> float:
        if self.first_event > 0 and not self.rows.kinds:
            return min(self.seconds, self.first_event) if self.seconds > 0 else self.first_event
        return self.seconds

    def hung(self, now):
        rows = self.rows
        limit = self.threshold()
        if limit <= 0:
            return False
        # Once agy said its result the turn is over: a process slow to exit after it is no hung request.
        return (rows.result is None and not rows.under_way
                and now - max(rows.last, rows.quiet_until) >= limit)

    def run(self):
        while not self.done.wait(self.look):
            if self.hung(time.monotonic()) and not self.done.is_set() and self.control.stall(self.rows.process):
                logging.getLogger(__name__).warning("agy printed nothing for %ss with no step under way: its model "
                                                    "request hung, stopped to go on in the same conversation",
                                                    round(self.threshold()))
                return

    def stop(self):
        self.done.set()


def stall_words(rows, argv, stdin, seconds, message=""):
    """The argv and words of the process that goes on after ``rows``' one hung: in its conversation when it said one;
    STALL_RESUMED, then the supplements held (``message``), when agy had taken the words in (its ``user_input`` step),
    else the same words again."""
    if rows.sid is not None:
        argv = resume_argv(argv, rows.sid)
    if "user_input" in rows.kinds.values():
        words = STALL_RESUMED.format(quiet=quiet_words(seconds), subagents=SUBAGENTS_CUT if rows.subagents_out else "")
        return argv, user_line(words + (f"\n\n{message}" if message else ""))
    return argv, stdin


def resume_argv(argv, session_id):
    """``argv`` resuming ``session_id``: its --conversation set to it."""
    argv = list(argv)
    if "--conversation" in argv:
        argv[argv.index("--conversation") + 1] = session_id
        return argv
    return [*argv, "--conversation", session_id]


def user_line(text):
    return json.dumps({"event": "user", "message": {"content": text}}, ensure_ascii=False) + "\n"


def next_words(rows, argv, stdin, resumed=SWITCH_RESUMED):
    """The argv and words of the process that goes on after ``rows``' one failed: in its conversation when it said
    one; ``resumed`` when agy had taken its words in (its ``user_input`` step), else the same words again."""
    if rows.sid is not None:
        argv = resume_argv(argv, rows.sid)
    if "user_input" in rows.kinds.values():
        return argv, user_line(resumed)
    return argv, stdin


QUOTA_HOLD_FILE = "agy-quota-hold.json"
RECHECK_SECONDS = 600  # Re-check after 10 minutes in case the local login was changed or topped up.


def _agy_clock(stamp: float, now: float) -> str:
    today = time.localtime(stamp)[:3] == time.localtime(now)[:3]
    return time.strftime("%H:%M" if today else "%m-%d %H:%M", time.localtime(stamp))


def _hold_agy_quota(state_dir, model: str, reset_at: float, now: float) -> None:
    if not state_dir or not model or reset_at <= now:
        return
    path = Path(state_dir) / QUOTA_HOLD_FILE
    try:
        with file_lock(path.with_suffix(".lock")):
            update_json(path, lambda data: {
                **{k: v for k, v in data.items() if isinstance(v, dict) and float(v.get("until") or 0) > now},
                model: {"reset_at": float(reset_at), "held_at": float(now),
                        "until": float(min(reset_at, now + RECHECK_SECONDS))},
            })
    except OSError:
        pass


def _holding_agy_quota(state_dir, model: str, now: float | None = None) -> dict | None:
    if not state_dir or not model:
        return None
    now = time.time() if now is None else now
    row = read_object(Path(state_dir) / QUOTA_HOLD_FILE).get(model)
    if not isinstance(row, dict):
        return None
    until, reset_at = float(row.get("until") or 0), float(row.get("reset_at") or 0)
    return row if until > now and reset_at > now else None


def error_words(rows, stderr) -> str:
    """What agy said of a failure: its result's ``error`` and the error lines of its stderr (``AGY_ERROR``, ``error:``),
    without AGY_ERROR's error_id field (whose step number is not an HTTP status code)."""
    lines = [ERROR_ID_RE.sub("", line) for line in str(stderr or "").splitlines()
             if re.match(r"\s*(?:AGY_ERROR|error)\b", line, re.I)]
    return "\n".join([str((rows.result or {}).get("error") or ""), *lines[-STDERR_LINES:]]).strip()


def outcome(rows, rc, stderr, cancel_event, listed_model="", *, signed_in: bool = False,
            listed_aliases: tuple[str, ...] = ()):
    """``stream_outcome``, with a process that ended for want of a login said as ``authentication_error``
    (or ``server_fault`` when local credentials exist and stderr shows a transient OAuth/TLS timeout), one that said
    nothing of its own whose stderr names a safety block, region block or unusable model said as that, and, its
    conversation under way, a NOT_FOUND of Google's (LOST_MIDWAY_RE) as a passing server fault. A non-empty
    ``Available models:`` list omitting the target model is NEVER rewritten to ``server_fault``."""
    status, code = stream_outcome(rows, rc, cancel_event, stderr=stderr)
    cancelled = cancel_event is not None and cancel_event.is_set()
    if code in ("process_exit", "root_incomplete", "root_failed") and auth_failure(stderr):
        code = "authentication_error"
    elif status == "failed" and code in UNSAID:
        words = error_words(rows, stderr)
        said = error_code(words)
        if said in ("policy_refusal", "model_unavailable", "region_blocked", "authentication_error"):
            code = said
        elif not said and rows.sid is not None and LOST_MIDWAY_RE.search(words) and not cancelled:
            code = "server_fault"
    if code == "model_unavailable" and rows.sid is None and listed_model:
        # Only treat "not recognized" as a transient server_fault when stderr has no Available models list
        # (online catalog fetch transiently failed) OR Available models actually contains listed_model.
        avail = parse_available_models(stderr)
        miss = f"model {listed_model} is not recognized as a known model or custom model in settings"
        if miss in error_words(rows, stderr) and (not avail or available_models_contains(
                avail, listed_model, aliases=listed_aliases)):
            if cancelled:
                return "cancelled", "cancelled"
            code = "server_fault"
    if code == "authentication_error":
        if keychain.is_session_broken(stderr):
            code = "keychain_unavailable"
        elif signed_in:
            combined = ERROR_ID_RE.sub("", f"{(rows.result or {}).get('error') or ''}\n{stderr or ''}")
            if AUTH_TRANSIENT_RE.search(combined) and not LOGIN_PROMPT_RE.search(combined):
                if cancelled:
                    return "cancelled", "cancelled"
                code = "server_fault"
    return status, code


def reset_of(words, now):
    """When the quota ``words`` say is back ("Resets in 157h33m41s", "reset after 4h12m"), epoch seconds; None."""
    found = RESET_RE.search(str(words or ""))
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    seconds = sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", found.group(1), re.I)) if found else 0
    return now + seconds if seconds > 0 else None


def failure_words(ctx, code, words, reset, now) -> str:
    """What the failure card's title says of a failed turn in agy's terms (RunResult.failure_detail): the model it could
    not use, or a spent quota with when it is back; "" otherwise (agy's own words are in 技术详情, ``said_words``)."""
    model = ctx.model or "所选模型"
    if code == "authentication_error":
        return NOT_LOGGED_IN
    if code == "keychain_unavailable":
        return "本机 macOS 钥匙串会话失效或已锁定，Antigravity 暂时读不到本地凭据（不是账号登录过期）；服务管理器会在空闲时自动重启恢复"
    if code == "model_unavailable":
        return f"Antigravity 不认 {model}（账号没有它的权限、它已下线，或不支持所选档位）"
    if code == "quota_exhausted" and reset:
        return f"Antigravity 的 {model} 额度用完了，{_agy_clock(reset, now)} 恢复；恢复前重试不会成功，可以换个模型接着做"
    return ""


def said_words(rows, stderr, rc=None) -> str:
    """What agy said of a failed turn (RunResult.backend_said, core/failure.py said_of): its result's error, else the
    last ``AGY_ERROR`` line's short_error, else its last ``error:`` line, else its last line of stderr (a sign-in URL
    left out, ``stderr_lines``), else its exit code."""
    said = str((rows.result or {}).get("error") or "").strip()
    if not said:
        for line in reversed(str(stderr or "").splitlines()):
            short = re.search(r'"short_error"\s*:\s*"((?:[^"\\]|\\.)*)"', line) if "AGY_ERROR" in line else None
            if short or re.match(r"\s*error\b", line, re.I):
                said = short[1] if short else line.strip()
                break
    if not said:
        lines = stderr_lines(stderr)
        said = lines[-1] if lines else (f"agy 退出码 {rc}" if type(rc) is int and rc else "")
    return said_of(said)


def failed_turn(result, ctx, code, words, reset, now, said="", ref="", *, bare_400_exhausted=False,
                tool_events_seen=False):
    """``result`` of a failed turn with its words (``failure_words``), what agy said (``said``) and the failed request's
    ``error_id`` (``ref``), and a spent quota's reset (``limit.reset_at``), and that quota held on single-login machines
    (``accounts.hold``); when a same-session ``bare_400`` retry was exhausted, ``limit`` also carries
    ``bare_400_exhausted`` (and ``tool_events_seen`` if any tool/subagent step ran); any other result as it is."""
    if not result.is_error:
        return result
    detail = result.failure_detail or failure_words(ctx, code, words, reset, now)
    limit = dict(result.limit) if isinstance(result.limit, dict) else {}
    if reset:
        limit["reset_at"] = reset
    if bare_400_exhausted:
        limit[BARE_400_EXHAUSTED] = True
        if tool_events_seen:
            limit["tool_events_seen"] = True
    limit = limit or None
    if (code == "quota_exhausted" and reset and not device_of(ctx)
            and not accounts.configured() and extensions.hook("agy_turn") is None):
        accounts.hold(ctx.state_dir, ctx.model, reset, now)
    return dataclasses.replace(result, failure_detail=detail, limit=limit, backend_said=said, backend_error_id=ref)


def _can_startup_retry(rows, adapter, status, code, stderr) -> bool:
    """Whether a pre-tool startup failure is transient and safe to retry immediately inside the same turn."""
    if status != "failed" or code in ("authentication_error", "protocol_error", "quota_exhausted", "region_blocked",
                                      "model_blocked", "policy_refusal", "model_unavailable"):
        return False
    if adapter.steps.steps or any(k in ("tool", "subagent") for k in rows.kinds.values()):
        return False
    combined = f"{(rows.result or {}).get('error') or ''}\n{stderr or ''}"
    if POLICY_RE.search(combined) or INVALID_ARG_RE.search(combined) or MODEL_RE.search(combined):
        return False
    reset = reset_of(combined, 0)
    if reset is not None and reset > 60:
        return False
    return code in ("server_fault", "rate_limited") or (
        rows.sid is None and code in ("process_exit", "root_incomplete", "root_failed")
    )


def _emit_mcp_diagnostic(request, rc, stderr, diag: dict, *, retrying: bool = False) -> None:
    """Persist redacted stderr and structured warning diagnostics when a completed agy turn hits MCP issues."""
    missing = list(diag.get("missing") or ())
    stderr_errs = list(diag.get("stderr_errors") or ())
    cli_errs = list(diag.get("cli_log_errors") or ())
    runtime_errs = list(diag.get("runtime_errors") or ())
    code = "mcp_unmounted" if missing else "mcp_stderr_warning"
    reason = str(diag.get("reason") or "")
    lines = []
    for item in (*stderr_errs, *(stderr_lines(stderr) if missing else ()), *cli_errs):
        if item and item not in lines:
            lines.append(item)
    if missing and not lines and runtime_errs:
        lines.extend(runtime_errs[:6])
    log = logging.getLogger(__name__)
    if missing:
        log.warning(
            "agy completed with missing required MCP server(s) %s (retrying=%s, reason=%s, runtime_errors=%s, diag_lines=%d)",
            ",".join(missing), retrying, reason or "unknown", runtime_errs[:3], len(lines),
        )
    elif stderr_errs:
        log.warning("agy completed with MCP stderr warning (%d line(s)): %s", len(stderr_errs), stderr_errs[0])
    try:
        request.emit("backend_failure", {
            "status": "completed",
            "code": code,
            "stage": "mcp_check",
            "reason": reason[:200] if reason else (",".join(missing) or "mcp_stderr"),
            **({"exit_code": rc} if type(rc) is int else {}),
            "stderr": lines[-STDERR_LINES:],
        }, None)
    except Exception:
        pass


def said_cut_off(rows, then) -> None:
    """Say in runner.log that ``rows``' last reply was cut off (StreamRows.truncated) and what the turn does ``then``."""
    logging.getLogger(__name__).warning(
        "agy reply cut off: conversation %s, its step %s ended DONE with no usage and no tool after it; %s",
        rows.sid, max(rows.reply_usage), then,
    )


def run_stream(request, argv, stdin, env, switch=None, *, listed_model="", listed_aliases=(), homes=None,
               refresh_env=None):
    """One job's turn: agy processes, the first with the prompt, each next one resuming the same conversation with
    the supplements that stopped the one before (AgyControl), or, after one that failed as SWITCHED, in the environment
    ``switch`` gives for the failure (the agy_turn hook's ``(env, note)``; None: the turn fails as it did)."""
    ctx, expected_session = request.context, request.session_id
    state = ReplyState(ctx.options, request.inputs.run_id, request.publish)
    adapter = AntigravityEventAdapter(lambda kind, data: request.emit(kind, data, None), model=ctx.model)
    control = AgyControl(lambda kind, data: request.emit(kind, data, control), device=bool(device_of(ctx)))
    adapter.control = control
    control.adapter = adapter
    cancel_event = request.inputs.cancel_event
    deadline = time.monotonic() + ctx.timeout if ctx.timeout > 0 else None
    rows = StreamRows(request, adapter, expected_session, control)
    rc, stderr, forced_cleanup = None, "", False
    raised = {}  # The exception that ended the turn, if one did, as the backend_failure event says it.
    status, code, text = "failed", "root_incomplete", ""
    cut = False  # The turn ended on a reply cut off (STREAM_TRUNCATED), reported as server_fault.
    switches = 0
    startup_retries = 0
    map_retries = 0
    mcp_retries = 0
    lost = 0
    lost_kinds: list[str] = []
    bare_400_exhausted = False
    saw_tool_steps = False
    stall, stalls, hung = (0.0 if device_of(ctx) else stall_seconds()), 0, False
    try:
        request.observers.control(control)
    except Exception:
        pass
    try:
        state.invalidate()
        while True:
            # This process's own: one that fails to start after a retry has no exit code, and the last one's words are
            # not its (an OSError with an exit code reads as transport_error).
            rc, stderr = None, ""
            left = 0 if deadline is None else max(1, int(deadline - time.monotonic()))
            # Where this process keeps its conversations (its HOME, the account the agy_turn hook gave it): a tool step's
            # summary is read there (tool_summary); a device's are on the device.
            adapter.home = None if device_of(ctx) else (env or {}).get("HOME") or str(Path.home())
            adapter.fresh = rows.expected_session is None  # Not resuming a conversation: its result.usage is the turn's.
            before_gen_idx = (
                latest_gen_idx(homes.home.path or homes.home.home, rows.expected_session)
                if homes is not None and homes.home is not None and rows.expected_session and not device_of(ctx)
                else None
            )
            watch = StallWatch(control, rows, stall, first_event=first_event_seconds()).start()
            # What the model says while a background command holds the stream back, read from its transcript.
            notes = NoteWatch(adapter, rows).start()
            try:
                rc, stderr = stream_subprocess_lines(argv, stdin_text=stdin, timeout=left, on_line=rows.on_line,
                                                     env=env, cwd=str(ctx.workdir), cancel_event=cancel_event,
                                                     process_observer=rows.observe, ctx=ctx)
            finally:
                watch.stop()
                notes.stop()
            if any(k in ("tool", "subagent") for k in rows.kinds.values()) or rows.has_side_effects():
                saw_tool_steps = True
            # A killed CLI may close without a result row. Commit the interrupted children
            # before building the next process input, including when a supplement cut the stream.
            with adapter.lock:
                reason = control.settling()
                if not cancel_event.is_set() and not control.closing:
                    adapter.settle_children(time.time(), reason)
            message, event_ids = control.take()
            stalled = control.take_stall()
            if cancel_event.is_set() or rows.invalid or control.closing:
                break
            if stalled:
                # Its model request hung: the same conversation goes on (with the supplements held), or the turn fails.
                if stalls >= MAX_STALLS or (message and "user_input" not in rows.kinds.values()):
                    hung = True
                    break
                stalls += 1
                argv, stdin = stall_words(rows, argv, stdin, stall, message)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-stall-{stalls}", "received_at": now,
                                               "text": STALL_NOTE.format(quiet=quiet_words(stall), n=stalls)})
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            if message and rows.sid is None:
                break
            if message:
                # Stopped for a supplement (or one came as it ended): the same conversation goes on with it. One that
                # came as a reply cut off ended it (agy had exited, nothing was stopped) goes with what happened.
                signed_in = bool(not device_of(ctx) and agy_home.signed_in(env))
                if outcome(rows, rc, stderr, cancel_event, listed_model, signed_in=signed_in,
                           listed_aliases=listed_aliases)[1] == STREAM_TRUNCATED:
                    said_cut_off(rows, "going on with the supplement")
                    message = TRUNCATED_BEFORE + message
                argv, stdin = resume_argv(argv, rows.sid), user_line(message)
                rows = StreamRows(request, adapter, rows.sid, control, resumed=True)
                adapter.stopped(time.time())
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            signed_in = bool(not device_of(ctx) and agy_home.signed_in(env))
            status, code = outcome(rows, rc, stderr, cancel_event, listed_model, signed_in=signed_in,
                                   listed_aliases=listed_aliases)
            if status == "completed":
                mcp_diag = (
                    homes.verify_mcp(rows.sid, rows, stderr, min_gen_idx=before_gen_idx)
                    if homes is not None
                    else {"missing": [], "missing_tools": {}, "runtime_errors": [],
                          "stderr_errors": mcp_stderr_lines(stderr), "cli_log_errors": [], "reason": ""}
                )
                for srv, tools in (mcp_diag.get("missing_tools") or {}).items():
                    logging.getLogger(__name__).warning("agy left %d tool(s) of %s out of the turn's prompt: %s",
                                                        len(tools), srv, ", ".join(tools))
                missing_mcp = list(mcp_diag.get("missing") or ())
                critical_missing = [s for s in missing_mcp if s in CRITICAL_MCP_SERVERS]
                with control.lock:
                    has_pending_steer = bool(control.pending)
                can_mcp_retry = (
                    bool(critical_missing)
                    and mcp_retries < MAX_MCP_RETRIES
                    and not rows.has_side_effects()
                    and not has_pending_steer
                    and not cancel_event.is_set()
                    and not control.closing
                )
                if missing_mcp or mcp_diag.get("stderr_errors"):
                    _emit_mcp_diagnostic(request, rc, stderr, mcp_diag, retrying=can_mcp_retry)
                if can_mcp_retry:
                    mcp_retries += 1
                    servers_text = "、".join(critical_missing)
                    now = time.time()
                    adapter.stopped(now)
                    adapter.emit("progress_note", {
                        "id": f"agy-mcp-retry-{mcp_retries}",
                        "received_at": now,
                        "text": MCP_RETRY_NOTE.format(servers=servers_text),
                    })
                    if cancel_event.wait(MCP_RETRY_DELAY) or control.closing:
                        break
                    if callable(refresh_env):
                        env = refresh_env()
                    argv, stdin = next_words(rows, argv, stdin, MCP_RESUMED.format(servers=servers_text))
                    rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                      resumed=rows.resumed or rows.sid is not None)
                    continue
                if lost > 0:
                    logging.getLogger(__name__).warning(
                        "agy lost midway recovered: conversation %s, lost_retries=%d, kinds=%s",
                        rows.sid, lost, ",".join(lost_kinds),
                    )
                break
            if code == STREAM_TRUNCATED:
                said_cut_off(rows, "going on in the same conversation" if lost < MAX_LOST and not control.closing
                             else "the turn fails as server_fault")
            map_words = error_words(rows, stderr) or "\n".join(stderr_lines(stderr))
            if (status == "failed"
                    and code in ("model_unavailable", "server_fault", "process_exit", "root_failed", "root_incomplete")
                    and map_retries < MAX_MAP_RETRIES
                    and is_transient_model_map(map_words, rows.sid is not None, stderr=stderr,
                                               listed_model=listed_model, listed_aliases=listed_aliases)
                    and not cancel_event.is_set() and not control.closing):
                map_retries += 1
                if cancel_event.wait(MAP_RETRY_DELAY) or control.closing:
                    break
                # In the conversation the failed process opened or resumed, as after a stall: a new one would fail
                # session_guard (two roots in one turn), and resumed=False would book its history's tokens as this turn's.
                argv, stdin = next_words(rows, argv, stdin, MAP_RESUMED)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-model-map-{map_retries}", "received_at": now,
                                               "text": "Antigravity 偶发丢模型映射，正在自动重试一次"})
                continue
            if status == "failed" and code == "model_unavailable":
                _touch_catalog_refresh_hint(getattr(ctx, "state_dir", None))
            # A reply cut off is outcome's own (it weighs the exit code); lost_midway names the requests agy said it lost.
            what = ("" if status != "failed" or lost >= MAX_LOST or cancel_event.is_set() or control.closing
                    else STREAM_TRUNCATED if code == STREAM_TRUNCATED
                    else lost_midway(rows, stderr) if code == "server_fault" or code in UNSAID else "")
            if what:
                delay = LOST_RETRY_DELAY if what == BARE_400 else 0.0
                if delay > 0 and (cancel_event.wait(delay) or control.closing):
                    break
                lost += 1
                lost_kinds.append(what)
                if what == STREAM_TRUNCATED:
                    resumed, note = TRUNCATED_RESUMED, TRUNCATED_NOTE
                else:
                    said_what = LOST_WHAT[what]
                    logging.getLogger(__name__).warning(
                        "agy lost midway (%s): conversation %s, lost_retries=%d/%d, backoff=%.1fs, error_id=%s",
                        what, rows.sid, lost, MAX_LOST, delay, error_id(stderr) or "-",
                    )
                    resumed, note = LOST_RESUMED.format(what=said_what), LOST_NOTE.format(what=said_what)
                argv, stdin = next_words(rows, argv, stdin, resumed)
                rows = StreamRows(request, adapter, rows.sid, control, resumed=True)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-lost-{lost}", "text": note,
                                               "received_at": now})
                continue
            switched_env = False
            if switch is not None and switches < MAX_SWITCHES and status == "failed" and code in SWITCHED:
                try:
                    found = switch({"code": code, "error": str((rows.result or {}).get("error") or ""),
                                    "stderr": stderr_lines(stderr), "model": ctx.model, "conversation": rows.sid or ""})
                except Exception:
                    logging.getLogger(__name__).warning("agy_turn switch failed", exc_info=True)
                    found = None
                if found is not None and not cancel_event.is_set() and not control.closing:
                    env, note = found
                    switches += 1
                    switched_env = True
                    argv, stdin = next_words(rows, argv, stdin)
                    rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                      resumed=rows.resumed or rows.sid is not None)
                    now = time.time()
                    adapter.stopped(now)
                    adapter.emit("progress_note", {"id": f"agy-switch-{switches}", "text": str(note or SWITCH_NOTE)[:300],
                                                   "received_at": now})
            if switched_env:
                continue
            if (startup_retries < len(STARTUP_DELAYS)
                    and _can_startup_retry(rows, adapter, status, code, stderr)
                    and not cancel_event.is_set() and not control.closing):
                startup_retries += 1
                delay = STARTUP_DELAYS[startup_retries - 1]
                now = time.time()
                adapter.stopped(now)
                reason = "上游限流" if code == "rate_limited" else "启动连接临时异常"
                note = retry_note(startup_retries, reason, received_at=now, limit=len(STARTUP_DELAYS))
                note["text"] = f"{reason}，正在自动重试（第 {startup_retries}/{len(STARTUP_DELAYS)} 次）…"
                adapter.emit("progress_note", note)
                if getattr(ctx, "state_dir", None) and getattr(ctx, "model", ""):
                    try:
                        model_health.observe(ctx.state_dir, "agy", ctx.model, status="degraded", error=code, retries=startup_retries)
                    except OSError:
                        pass
                if cancel_event.wait(delay) or control.closing:
                    break
                argv, stdin = next_words(rows, argv, stdin)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                continue
            break
        signed_in = bool(not device_of(ctx) and agy_home.signed_in(env))
        status, code = outcome(rows, rc, stderr, cancel_event, listed_model, signed_in=signed_in,
                               listed_aliases=listed_aliases)
        if code == STREAM_TRUNCATED:
            cut, code = True, "server_fault"  # Cut off again: app/auto_retry.py tries again later.
        if status == "failed" and code == "model_unavailable":
            _touch_catalog_refresh_hint(getattr(ctx, "state_dir", None))
        if hung and status != "completed" and not cancel_event.is_set():
            status, code = "failed", "server_fault"  # app/auto_retry.py tries again later.
        final_words = error_words(rows, stderr) if status == "failed" else ""
        bare_400_exhausted = (
            status == "failed"
            and not cancel_event.is_set()
            and BARE_400 in lost_kinds
            and (code in UNSAID or code == "server_fault")
            and (rows.sid is not None or rows.expected_session is not None)
            and not LOST_MIDWAY_RE.search(final_words)
            and bare_400(final_words)
        )
        if status != "completed" and lost > 0:
            logging.getLogger(__name__).warning(
                "agy turn failed after lost_retries=%d (%s): conversation %s, code=%s, error_id=%s%s",
                lost, ",".join(lost_kinds), rows.sid, code, error_id(stderr) or "-",
                ", bare_400_exhausted=true" if bare_400_exhausted else "",
            )
        if status == "completed":
            text = rows.reply()
            state.preserve(rows.sid, ("antigravity-stream", rows.sid, state.run_id), ("final:" + state.run_id,), text)
    except JobCancelled:
        if not state.enabled:
            raise
        status, code = "cancelled", "cancelled"
    except subprocess.TimeoutExpired:
        if not state.enabled:
            raise subprocess.TimeoutExpired("agy", ctx.timeout) from None
        status, code = "timed_out", "timeout"
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "agy turn ended by %s; its stderr: %s\n%s",
            error_reason(exc, LINE_CHARS),
            " | ".join(stderr_lines(stderr)) or "(nothing)",
            "".join(traceback.format_tb(exc.__traceback__)).rstrip(),
        )
        raised = {"exception": type(exc).__name__}
        if type(exc.errno) is int:
            raised["errno"] = exc.errno
        code = "process_exit" if rc is None else "transport_error"
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "agy turn ended by %s; its stderr: %s\n%s",
            error_reason(exc, LINE_CHARS),
            " | ".join(stderr_lines(stderr)) or "(nothing)",
            "".join(traceback.format_tb(exc.__traceback__)).rstrip(),
        )
        raised = {"exception": type(exc).__name__}
        code = "storage_failed" if state.storage_failed else "protocol_error"
    finally:
        with control.lock:
            control.disarm()
            control.closing, control.ready = True, False
        # Only an exceptional exit leaves the process unreaped; signal its private group.
        process = rows.process
        if process is not None and process.poll() is None:
            forced_cleanup = True
            stop_group(process, 5)
        try:
            request.observers.control(None)
        except Exception:
            pass
    if status != "completed":
        try:
            request.emit("backend_failure", {"status": status, "code": code, "stage": "turn",
                                             **({"exit_code": rc} if type(rc) is int else {}),
                                             **({"lost_retries": lost} if lost else {}),
                                             **({BARE_400_EXHAUSTED: True} if bare_400_exhausted else {}),
                                             **raised,
                                             "stderr": stderr_lines(stderr)}, None)
        except Exception:
            pass
    observed = process.poll() if process is not None else None
    now = time.time()
    words = error_words(rows, stderr) if status == "failed" else ""
    reset = reset_of(words, now) if code in ("rate_limited", "quota_exhausted") else None
    if reset is not None and reset - now > LONG_RESET:
        # "Individual quota reached … Resets in 157h33m41s" (T872): back in days, not minutes.
        code = "quota_exhausted"
    untouched = (
        status != "completed"
        and rows.sid is None
        and not rows.invalid
        and "user_input" not in rows.kinds.values()
    )
    sid = rows.sid or (None if untouched else expected_session)
    result = state.finish(text, sid, status, code,
                          identity=bool(rows.sid and rows.result is not None and not rows.invalid),
                          cleanup=not forced_cleanup and type(observed) is int and (rc is None or observed == rc),
                          cancel_event=cancel_event, emit=request.emit, session_untouched=untouched)
    said = ("" if status != "failed" else TRUNCATED_SAID if cut
            else said_words(rows, stderr, rc) if not (hung and code == "server_fault")
            else STALL_SAID.format(n=stalls + 1, quiet=quiet_words(stall)) if stalls
            else STALL_SAID_ONCE.format(quiet=quiet_words(stall)))
    return failed_turn(result, ctx, code, words, reset, now, said, error_id(stderr) if status == "failed" else "",
                       bare_400_exhausted=bare_400_exhausted, tool_events_seen=saw_tool_steps)


HARNESS_REGISTRY.register("agy", AntigravityBackend)
