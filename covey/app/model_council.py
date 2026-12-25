"""话题内多模型讨论执行引擎（app/model_council.py）：在已有话题中并行邀请 1–3 个只读模型进行 1 轮独立评审、2 轮交叉互评或主持讨论室，并将讨论汇总回当前话题主模型继续定稿。

不新建飞书话题、不污染原话题模型绑定；所有受邀发言以只读模式执行（@模型可写受邀子 Agent 见 app/invited_subagents.py）。
"""
from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
import dataclasses
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from covey.app import council_shared, invited_subagents, model_probe
from covey.backends.agy import bridge as agy_bridge, judge as agy_judge
from covey.backends.codex import judge as codex_judge
from covey.backends.gateway import connection as gateway_conn
from covey.core import agy_home, backup, butler, butler_settings, gateways, model_council as store_mc, model_health, model_names, turn_source
from covey.core.checkpoint import read_checkpoint
from covey.core.harness import AskFailed, READ, RunCallbacks, RunInputs, RunRequest, TOOL_LIMIT, normalize_run_result
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import find_job_record, job_field, job_key
from covey.core.menu_choice import harness_of
from covey.core import background_usage
from covey.core.one_shot import run_lines
from covey.core.process_env import child_process_env
from covey.core.state import ensure_private_dir, read_object
from covey.core.statuses import RUNNING
from covey.core.topics import remember_topic_message

MODEL_TIMEOUT = 180
GATEWAY_TIMEOUT = 120
STAGE0_TIMEOUT = 75
BRIEF_CHARS = 5500
CONTEXT_FILE_CHARS = store_mc.CONTEXT_FILE_CHARS
AGY_LONG_INPUT_CHARS = 12000
AGY_LONG_TIMEOUT = 210
AGY_LAUNCH_STAGGER_SECS = 5.0
CLAUDE_READ_ONLY_FLAGS = (
    "--tools", "Read,Grep,Glob",
    "--strict-mcp-config",
    "--mcp-config", '{"mcpServers":{}}',
    "--settings", '{"disableAllHooks":true}',
    "--setting-sources", "user",
)
ENTRY_PROMPT_CHARS = 5000

_LOCK = threading.Lock()
_AGY_LAUNCH_LOCK = threading.Lock()
_AGY_NEXT_LAUNCH_MONO = 0.0
_STOP_EVENTS: dict[str, threading.Event] = {}
# Only synthesizing councils are polled. The Bridge rebuilds this set once on cold start.
_SYNTHESIS: set[tuple[Path, str, str]] = set()
_COUNCIL_BASE_RO_SYSTEM_NOTE = (
    "\n\n【严格只读约束】你正处于多模型讨论聊天室发言，只能只读查看代码或文件，严禁修改任何文件、严禁执行写操作命令或调用提问弹窗。"
)
_COUNCIL_RO_SYSTEM_NOTE = (
    "\n\n【严格只读约束】你正处于多模型讨论聊天室发言，禁止执行命令与联网搜索，"
    "严禁修改任何文件、调用子代理或提问弹窗，请直接基于题面与背景包作答。"
)
_REPO_READ_HINT_RE = re.compile(
    r"(?:covey/|tests/|src/|web/|docs/|scripts/|"
    r"\b[\w.-]+\.(?:py|tsx?|jsx?|go|rs|java|cpp|c|h|json|ya?ml|toml|sh|md)\b|"
    r"读代码|看代码|查代码|核查代码|源码|代码仓库|代码路径|工作区|文件行号)",
    re.I,
)


class _StopSignal(threading.Event):
    """Stop event that distinguishes explicit owner stop from handoff to host synthesis."""

    def __init__(self) -> None:
        super().__init__()
        self.reason: str = ""

    def trigger(self, reason: str) -> None:
        self.reason = str(reason or "")
        self.set()


def _trigger_signal(ev: threading.Event | None, reason: str) -> None:
    if ev is None:
        return
    if isinstance(ev, _StopSignal):
        ev.trigger(reason)
    else:
        ev.set()


def _is_handed_to_decide(stop_event: threading.Event | None) -> bool:
    return str(getattr(stop_event, "reason", "") or "") == "decide"


def _resolve_card_ctx(env, ctx):
    if ctx is not None:
        return ctx
    topics = getattr(env, "topics", None) if env is not None else None
    apps = getattr(topics, "apps", None) if topics is not None else None
    if isinstance(apps, dict) and apps:
        default_name = getattr(topics, "default", "")
        chosen = apps.get(default_name) or next(iter(apps.values()), None)
        harness = getattr(chosen, "harness", None)
        if harness is not None:
            return getattr(harness, "context", None)
    return None


def _release_project_council_ends(state: Path, topic_id: str) -> None:
    """When ``topic_id`` no longer has an active council, release any project ``thread_end`` receipt held for it."""
    try:
        if store_mc.topic_council_active(state, topic_id):
            return
        import importlib

        importlib.import_module("covey.app.project_loop").release_council_ends(state, topic_id=topic_id)
    except Exception:  # noqa: BLE001 - never break council teardown
        return


def _council_notifier(
    env,
    ctx,
    topic_id: str,
    council_id: str,
    *,
    on_update=None,
    refresh_card: bool = True,
    create_card: bool = False,
):
    """Unified dual-end notifier: one web refresh and one Feishu card refresh."""
    cards = getattr(env, "council_cards", None) if env is not None else None
    touch = getattr(env, "web_touch", None) if env is not None else None
    card_ctx = _resolve_card_ctx(env, ctx)

    def _notify() -> None:
        if on_update is not None:
            council_shared.notify_sync(on_update)
        elif callable(touch):
            council_shared.notify_sync(lambda: touch(topic_id))
        if refresh_card and cards is not None and card_ctx is not None:
            cards.refresh(card_ctx, topic_id, council_id, create=create_card)

    return _notify


def _mutate_record(
    state: Path,
    topic_id: str,
    council_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    mutator,
) -> tuple[bool, Any]:
    changed, saved, result = store_mc.mutate_council(state, topic_id, council_id, mutator)
    if isinstance(saved, dict):
        with rec_lock:
            record.clear()
            record.update(saved)
    return changed, result


def _commit_guest_result(
    state: Path,
    topic_id: str,
    council_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    *,
    guest_key: str = "",
    guest_session: dict[str, Any] | None = None,
    entry_round: int | None = None,
    entry_fields: dict[str, Any] | None = None,
    msg_id: str = "",
    msg_fields: dict[str, Any] | None = None,
) -> bool:
    """Update only this guest's bubble, entry, and session under the council record lock when still running."""
    def _apply(cur: dict[str, Any]) -> bool:
        if cur.get("status") != "running":
            return False
        if guest_key and guest_session:
            cur.setdefault("guest_sessions", {})[guest_key] = dict(guest_session)
        if entry_round is not None and guest_key and entry_fields:
            _update_entry(cur, entry_round, guest_key, **entry_fields)
        if msg_id and msg_fields:
            store_mc.update_message(cur, msg_id, **msg_fields)
        return True

    changed, _ = _mutate_record(state, topic_id, council_id, record, rec_lock, _apply)
    return changed


def watch_synthesis(state: Path, topic: str, council: str) -> None:
    with _LOCK:
        _SYNTHESIS.add((state, topic, council))


def settle_pending(gateway, ctx) -> None:
    """Poll just the handed-off syntheses, including jobs that exited before their first runner started."""
    if getattr(gateway.runtime, 'in_runner', False):
        return
    with _LOCK:
        pending = [entry for entry in _SYNTHESIS if entry[0] == ctx.state_dir]
    for entry in pending:
        try:
            active = store_mc.settle_synthesis(*entry)
        except (OSError, ValueError) as exc:
            gateway.runtime.log(f'council synthesis poll failed id={entry[2]}: {type(exc).__name__}')
            continue
        if not active:
            with _LOCK:
                _SYNTHESIS.discard(entry)
            cards = getattr(gateway, 'council_cards', None)
            if cards is not None:
                try:
                    cards.refresh(ctx, entry[1], entry[2], create=False)
                except Exception as exc:  # noqa: BLE001
                    gateway.runtime.log(f'council card settle refresh failed id={entry[2]}: {type(exc).__name__}')


def recover_on_start(gateway, ctx) -> None:
    """After job adoption, reconcile disk-only invites and rebuild the live Bridge's synthesis watches."""
    if getattr(gateway.runtime, 'in_runner', False):
        return
    state = Path(ctx.state_dir)
    invited_subagents.recover_orphan_invites(state, gateway.runtime.log)
    for path in (state / 'topics').glob('*/councils/*.json'):
        data = read_object(path)
        if data.get('id') != path.stem:
            continue
        status = data.get('status')
        topic, council = path.parent.parent.name, path.stem
        with _LOCK:
            cold = council not in _STOP_EVENTS
        if status == 'running':
            if not cold:
                continue
            now = time.time()
            for entry in data.get('entries') or ():
                if isinstance(entry, dict) and entry.get('status') in ('pending', 'running'):
                    entry['status'] = 'skipped'
                    entry['error'] = '服务重启，讨论已中断'
                    entry['ended_at'] = now
            for msg in data.get('messages') or ():
                if isinstance(msg, dict) and msg.get('status') in ('pending', 'running'):
                    msg['status'] = 'skipped'
                    msg['error'] = '服务重启，本条发言中断'
                    msg['ended_at'] = now
            has_done_guest = (
                data.get('mode') == 'chatroom'
                and any(isinstance(m, dict) and m.get('role') == 'guest' and m.get('status') == 'done' for m in (data.get('messages') or ()))
            )
            if has_done_guest:
                data['status'] = 'awaiting_owner'
                data['stage'] = 'awaiting_owner'
                data['error'] = '服务刚重启，已完成发言均已保留，可继续插话或请主模型决断'
                data['updated_at'] = now
            else:
                data['status'] = 'stopped'
                data['stage'] = 'stopped'
                data['error'] = '服务重启，讨论已中断'
                data['ended_at'] = now
                data['updated_at'] = now
            try:
                store_mc.save_council(state, topic, data)
            except (OSError, ValueError) as exc:
                gateway.runtime.log(f'council running recovery failed id={council}: {type(exc).__name__}')
            continue
        if status == 'awaiting_owner':
            continue
        if status != 'synthesizing':
            continue
        try:
            active = store_mc.settle_synthesis(state, topic, council, cold=cold)
        except (OSError, ValueError) as exc:
            gateway.runtime.log(f'council recovery failed id={council}: {type(exc).__name__}')
            active = True  # A transient read failure can be retried by the outbox.
        if active:
            watch_synthesis(state, topic, council)
        else:
            try:
                _council_notifier(gateway, ctx, topic, council, refresh_card=True, create_card=False)()
            except Exception as exc:  # noqa: BLE001 - recovery must not fail on card refresh
                gateway.runtime.log(f'council recovery card refresh failed id={council}: {type(exc).__name__}')


_ANGLE_INSTRUCTIONS = {
    "balanced": (
        "请从方案完整性、关键风险、边界条件与落地可行性四个维度做客观评审："
        "先简明肯定合理之处，再指出具体漏洞或更优替代方案，最后给出可执行的改进建议。"
    ),
    "critique": (
        "请你扮演严格的「挑刺与风险审阅者」：重点寻找方案里的隐含假设、边界漏洞、数据一致性/并发/回滚风险，"
        "直接指出最容易踩坑的地方并给出防呆或降级手段，少说客套话。"
    ),
    "architecture": (
        "请你扮演「架构与落地审阅者」：重点评估模块边界、复杂度、可维护性、演进成本与分阶段落地路径，"
        "如果能用更简单稳妥的设计达到同等目标，请给出具体方案。"
    ),
}


def _normalize_agy_long_model(model: str, prompt_len: int) -> str:
    """Map ``gemini-4-carbon`` (and ``gemini-4-neon`` / high / medium on long inputs) to ``-low`` to avoid first-token stalls."""
    raw = str(model or "").strip()
    low = raw.lower()
    if low == "gemini-4-carbon":
        return "gemini-4-carbon-low"
    if prompt_len >= AGY_LONG_INPUT_CHARS:
        if low in ("gemini-4-carbon-high", "gemini-4-carbon-medium"):
            return "gemini-4-carbon-low"
        if low in ("gemini-4-neon", "gemini-4-neon-high", "gemini-4-neon-medium"):
            return "gemini-4-neon-low"
    return raw


def _normalize_agy_council_model_effort(model: str, prompt_len: int, explicit_effort: str = "") -> tuple[str, str]:
    """Converge council ``agy`` guest model/effort so guests never inherit workspace ``high`` thinking budgets.

    - ``gemini-4-carbon*`` always converges to ``gemini-4-carbon-low`` (``effort=""``) to avoid first-token stalls.
    - ``gemini-4-neon*`` defaults to ``gemini-4-neon-low`` (allows explicit ``medium`` only on short inputs).
    - Other ``agy`` models cap at ``low`` unless explicitly given ``low``/``medium`` (or already suffixed ``-low``/``-medium``).
    """
    raw = str(model or "").strip()
    low = raw.lower()
    exp = str(explicit_effort or "").strip().lower()
    if low in ("gemini-4-carbon", "gemini-4-carbon-high", "gemini-4-carbon-medium", "gemini-4-carbon-low"):
        return "gemini-4-carbon-low", ""
    if low in ("gemini-4-neon", "gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-neon-low"):
        if prompt_len >= AGY_LONG_INPUT_CHARS:
            return "gemini-4-neon-low", ""
        if exp in ("low", "medium"):
            return f"gemini-4-neon-{exp}", ""
        if low == "gemini-4-neon-medium" and not exp:
            return "gemini-4-neon-medium", ""
        return "gemini-4-neon-low", ""
    norm = _normalize_agy_long_model(raw, prompt_len)
    norm_low = norm.lower()
    if norm_low.endswith("-low") or norm_low.endswith("-medium"):
        return norm, ""
    if exp in ("low", "medium"):
        return norm, exp
    return norm, "low"


def _council_needs_repo_read(prompt: str, workdir: Path | None) -> bool:
    """Return True only when a council turn has a real workdir and the prompt signals repo/file inspection."""
    if workdir is None or not workdir.is_dir():
        return False
    return bool(_REPO_READ_HINT_RE.search(str(prompt or "")))


def _resolve_council_timeouts(configured_timeout: int | None) -> tuple[int, int, int, int]:
    """Resolve ``(model_timeout, gateway_timeout, stage0_timeout, agy_long_timeout)`` for a council turn.

    Unconfigured (``None`` or ``<= 0``) keeps built-in defaults verbatim:
    ``(MODEL_TIMEOUT=180, GATEWAY_TIMEOUT=120, STAGE0_TIMEOUT=75, AGY_LONG_TIMEOUT=210)``.
    Configured (``60..600``): CLI & gateway guests share ``t``; agy long input uses ``max(t, 210)``;
    Stage 0 widens safely to ``min(max(75, t // 2), 180)`` when ``t > 180`` (or ``t`` when ``t < 75``).
    """
    t = configured_timeout if type(configured_timeout) is int else 0
    if t <= 0:
        return MODEL_TIMEOUT, GATEWAY_TIMEOUT, STAGE0_TIMEOUT, AGY_LONG_TIMEOUT
    t = max(butler_settings.COUNCIL_TIMEOUT_MIN, min(butler_settings.COUNCIL_TIMEOUT_MAX, t))
    agy_long = max(t, AGY_LONG_TIMEOUT)
    if t > MODEL_TIMEOUT:
        stage0 = min(max(STAGE0_TIMEOUT, t // 2), 180)
    elif t < STAGE0_TIMEOUT:
        stage0 = t
    else:
        stage0 = STAGE0_TIMEOUT
    return t, t, stage0, agy_long


def _record_timeouts(record: dict[str, Any] | None, state: Path | None = None) -> tuple[int, int, int, int]:
    """Effective timeouts for ``record`` (reading ``record['timeout']`` first, falling back to saved settings)."""
    raw = record.get("timeout") if isinstance(record, dict) else None
    if type(raw) is int and raw > 0:
        return _resolve_council_timeouts(raw)
    if state is not None and (not isinstance(record, dict) or "timeout" not in record):
        try:
            saved = butler_settings.load(state).council.timeout
            if saved > 0:
                return _resolve_council_timeouts(saved)
        except Exception:  # noqa: BLE001 - fallback to built-in defaults
            pass
    return _resolve_council_timeouts(0)


def _wait_agy_launch_slot(stop_event: threading.Event | None = None, *, stagger: float | None = None) -> bool:
    """Stagger concurrent ``agy`` guest launches to avoid language-server cold-start contention.

    Returns False if ``stop_event`` is triggered while waiting.
    """
    if stop_event is not None and stop_event.is_set():
        return False
    gap = AGY_LAUNCH_STAGGER_SECS if stagger is None else float(stagger)
    if gap <= 0:
        return True
    global _AGY_NEXT_LAUNCH_MONO
    with _AGY_LAUNCH_LOCK:
        now = time.monotonic()
        slot_at = max(now, _AGY_NEXT_LAUNCH_MONO)
        _AGY_NEXT_LAUNCH_MONO = slot_at + gap
    wait_s = slot_at - now
    if wait_s <= 0:
        return not (stop_event is not None and stop_event.is_set())
    if stop_event is not None:
        return not stop_event.wait(wait_s)
    time.sleep(wait_s)
    return True


_SENSITIVE_DIR_PARTS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker"})
_SENSITIVE_FILE_NAMES = frozenset({
    "auth.json",
    "credentials.json",
    "secrets.json",
    "service-account.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    ".netrc",
    ".npmrc",
    ".pypirc",
})
_ENV_SAFE_EXAMPLES = frozenset({".env.example", ".env.sample", ".env.template"})
_SENSITIVE_SUFFIXES = tuple(backup.CREDENTIALS) + (".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".secret", ".secrets")


def _is_sensitive_context_path(resolved: Path) -> bool:
    """Reject credential/secret files and sensitive dot-directories before sending to external models."""
    parts_low = {p.lower() for p in resolved.parts}
    if parts_low & _SENSITIVE_DIR_PARTS:
        return True
    name = resolved.name.lower()
    if name in _SENSITIVE_FILE_NAMES:
        return True
    if name == ".env" or (name.startswith(".env.") and name not in _ENV_SAFE_EXAMPLES):
        return True
    if any(name.endswith(sfx) for sfx in _SENSITIVE_SUFFIXES):
        return True
    return False


def _read_context_file(
    raw_path: str,
    workdir: Path | None = None,
    *,
    allowed_roots: tuple[Path, ...] = (),
    limit: int = CONTEXT_FILE_CHARS,
) -> str:
    """Read-only loader for an optional prebuilt plain-text evidence pack within ``workdir`` or ``allowed_roots``."""
    text_path = str(raw_path or "").strip()
    if not text_path:
        return ""
    roots: list[Path] = []
    if workdir is not None and workdir.is_dir():
        try:
            roots.append(workdir.resolve())
        except OSError:
            pass
    for root in allowed_roots:
        if root is not None and root.is_dir():
            try:
                roots.append(root.resolve())
            except OSError:
                pass
    if not roots:
        return ""
    try:
        path = Path(text_path).expanduser()
        if not path.is_absolute():
            if workdir is not None and workdir.is_dir():
                path = workdir / path
            else:
                return ""
        resolved = path.resolve(strict=True)
        if not resolved.is_file():
            return ""
        if not any(resolved.is_relative_to(root) for root in roots):
            logging.getLogger(__name__).warning("council context_file outside allowed roots rejected: %s", resolved)
            return ""
        if _is_sensitive_context_path(resolved):
            logging.getLogger(__name__).warning("council context_file sensitive path rejected: %s", resolved.name)
            return ""
        with resolved.open("r", encoding="utf-8", errors="replace") as fh:
            content = fh.read(limit + 1)
    except OSError:
        return ""
    content = content.replace("\x00", "").strip()
    if not content:
        return ""
    if len(content) > limit:
        return content[: limit - 20] + "\n\n（证据包过长，已截断）"
    return content


def _extract_gateway_text(body: str, *, wire: str = "codex") -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    background_usage.observe(data, wire)
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    out_chunks: list[str] = []
    for item in data.get("output") or ():
        if not isinstance(item, dict):
            continue
        if item.get("type") == "message":
            for part in item.get("content") or ():
                if isinstance(part, dict):
                    txt = part.get("text")
                    if isinstance(txt, str) and txt.strip():
                        out_chunks.append(txt.strip())
    if out_chunks:
        return "\n\n".join(out_chunks)
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"].strip()
    content = data.get("content")
    if isinstance(content, list):
        blocks = [b.get("text").strip() for b in content
                  if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str) and b.get("text").strip()]
        if blocks:
            return "\n\n".join(blocks)
    return ""


def _call_gateway(gateway, model: str, system: str, prompt: str, *, harness: str = "codex",
                  timeout: int = GATEWAY_TIMEOUT) -> tuple[bool, str, str]:
    try:
        key = gateway_conn.api_key(gateway)
    except ValueError:
        return False, "", "authentication_error"
    if not key:
        return False, "", "authentication_error"
    bare = model[len(gateway.prefix):] if gateway.prefix and model.startswith(gateway.prefix) else model
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **gateway.header_dict(),
    }
    if harness == "claude":
        auth_env = getattr(gateway, "claude_auth_env", "") or "ANTHROPIC_AUTH_TOKEN"
        if auth_env == "ANTHROPIC_API_KEY":
            headers["x-api-key"] = key
        else:
            headers["Authorization"] = "Bearer " + key
        headers.setdefault("anthropic-version", "2023-06-01")
        url = gateway.url() + "/v1/messages"
        payload = json.dumps({
            "model": bare,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 2048,
        }, ensure_ascii=False).encode("utf-8")
    elif getattr(gateway, "codex_wire_api", "") == "chat":
        headers["Authorization"] = "Bearer " + key
        url = gateway.url() + "/v1/chat/completions"
        payload = json.dumps({
            "model": bare,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "max_tokens": 2048,
        }, ensure_ascii=False).encode("utf-8")
    else:
        headers["Authorization"] = "Bearer " + key
        url = gateway.url() + "/v1/responses"
        payload = json.dumps({
            "model": bare,
            "instructions": system,
            "input": prompt,
            "max_output_tokens": 2048,
        }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers=headers)
    try:
        with gateway_conn.NO_REDIRECT.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(512 * 1024).decode("utf-8", "replace")
            if 200 <= status < 300:
                text = _extract_gateway_text(body, wire="claude" if harness == "claude" else "codex")
                if text:
                    return True, text, ""
                return False, "", "bad_output"
            return False, "", model_probe._classify_text(harness, body, status_code=status, gateway=gateway)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(128 * 1024).decode("utf-8", "replace")
        except OSError:
            body = ""
        code = model_probe._classify_text(harness, body, status_code=exc.code, gateway=gateway)
        return False, "", code if code != "root_failed" else "server_fault"
    except TimeoutError:
        return False, "", "timeout"
    except (OSError, urllib.error.URLError):
        return False, "", "server_fault"


def ask_council_model(
    env,
    state: Path,
    harness: str,
    model: str,
    system: str,
    prompt: str,
    *,
    workdir: Path | None = None,
    timeout: int = MODEL_TIMEOUT,
    stop_event: threading.Event | None = None,
    gateway_timeout: int | None = None,
    hard_read_only: bool = False,
) -> tuple[bool, str, str]:
    """Run one read-only ephemeral turn on ``(harness, model)`` and return ``(ok, text, error_code)``."""
    if stop_event is not None and stop_event.is_set():
        return False, "", "stopped"
    with background_usage.call(state, "model_council", harness, model) as meter:
        result = _ask_council_once(env, state, harness, model, system, prompt, workdir=workdir, timeout=timeout,
                                   stop_event=stop_event, gateway_timeout=gateway_timeout,
                                   hard_read_only=hard_read_only)
        meter.row["status"] = "returned" if result[0] else "failed"
        return result


def _ask_council_once(
    env, state, harness, model, system, prompt, *, workdir, timeout, stop_event, gateway_timeout,
    hard_read_only: bool = False,
):
    harness = str(harness or "").strip().lower()
    model = str(model or "").strip()
    ok, text, code = False, "", "root_failed"

    gateway = gateways.for_model(harness, model) if harness in ("codex", "claude", "pi") else None
    if gateway is not None:
        background_usage.observe(None, harness, backend="gateway", model=model)
        gw_limit = gateway_timeout if (type(gateway_timeout) is int and gateway_timeout > 0) else GATEWAY_TIMEOUT
        if harness == "claude":
            ok, text, code = _call_gateway(gateway, model, system, prompt, harness="claude", timeout=min(timeout, gw_limit))
        else:
            ok, text, code = _call_gateway(gateway, model, system, prompt, timeout=min(timeout, gw_limit))
    else:
        base_env = child_process_env(Path.cwd())
        exe, default_dir = model_probe._executable(env.topics, harness, base_env)
        cwd = workdir if (workdir is not None and workdir.is_dir()) else default_dir
        proc_env = child_process_env(cwd)
        if not exe:
            ok, text, code = False, "", "root_failed"
        elif harness == "agy":
            if not agy_home.signed_in(proc_env):
                ok, text, code = False, "", "authentication_error"
            elif not _wait_agy_launch_slot(stop_event):
                ok, text, code = False, "", "stopped"
            else:
                try:
                    sys_text = system if "禁止执行命令与联网搜索" in system else (system + _COUNCIL_RO_SYSTEM_NOTE)
                    combined = f"{sys_text}\n\n{prompt}"
                    eff_model, _ = _normalize_agy_council_model_effort(model, len(combined))
                    eff_timeout = max(timeout, AGY_LONG_TIMEOUT) if len(combined) >= AGY_LONG_INPUT_CHARS else timeout
                    line = json.dumps({"event": "user", "message": {"content": combined}}, ensure_ascii=False) + "\n"
                    settings = agy_bridge.COUNCIL_READ_ONLY_SETTINGS
                    cmd = [exe, "--output-format", "stream-json", "--input-format", "stream-json",
                           "--disable-slash-commands", "--model", eff_model,
                           "--settings", json.dumps(settings, separators=(",", ":"))]
                    with agy_home.ScratchHome(state / "tmp", proc_env) as home:
                        run_cwd = cwd
                        if len(combined) >= AGY_LONG_INPUT_CHARS or not _council_needs_repo_read(prompt, workdir):
                            empty_cwd = Path(home) / "empty_cwd"
                            empty_cwd.mkdir(parents=True, exist_ok=True)
                            run_cwd = empty_cwd
                        rows = run_lines(cmd, line, env={**proc_env, "HOME": str(home)}, cwd=str(run_cwd),
                                         limit=eff_timeout, done=lambda row: row.get("event") == "result", skip=("oauth2",))
                    background_usage.observe_rows(rows, "agy", eff_model)
                    text = agy_judge.answer_of(rows)
                    ok, code = True, ""
                except AskFailed as exc:
                    reason = str(exc.reason or "")
                    detail = str(exc.detail or "")
                    code = "timeout" if reason == "timeout" else model_probe._classify_text("agy", detail or reason)
                    ok, text = False, ""
        elif harness == "codex":
            try:
                flags = [part for flag in codex_judge.FLAGS for part in ("-c", flag)]
                cmd = [exe, "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "--color", "never",
                       "--json", "-m", model, *flags, "-c", "developer_instructions=" + json.dumps(system), "-"]
                with codex_judge.JudgeHome(state, proc_env) as home_env:
                    rows = run_lines(cmd, prompt, env=home_env, cwd=str(cwd), limit=timeout,
                                     done=lambda row: row.get("type") in ("turn.completed", "turn.failed", "error"))
                background_usage.observe_rows(rows, "codex", model)
                text = codex_judge.answer_of(rows)
                ok, code = True, ""
            except AskFailed as exc:
                reason = str(exc.reason or "")
                detail = str(exc.detail or "")
                code = "timeout" if reason == "timeout" else model_probe._classify_text("codex", detail or reason)
                ok, text = False, ""
        elif harness == "claude":
            try:
                ro_flags = list(CLAUDE_READ_ONLY_FLAGS) if hard_read_only else ["--permission-mode", "plan"]
                proc = subprocess.run(
                    [exe, "-p", "--output-format", "json", "--no-session-persistence",
                     *ro_flags, "--model", model, "--append-system-prompt", system],
                    input=prompt,
                    cwd=str(cwd),
                    env=proc_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                out = str(proc.stdout or "").strip()
                try:
                    envelope = json.loads(out)
                except ValueError:
                    envelope = None
                if isinstance(envelope, dict) and envelope.get("type") == "result":
                    background_usage.observe(envelope, "claude")
                    out = "" if envelope.get("is_error") else str(envelope.get("result") or "").strip()
                if proc.returncode == 0 and out:
                    ok, text, code = True, out, ""
                else:
                    err = ((proc.stderr or "") + "\n" + out).strip()
                    ok, text, code = False, "", model_probe._classify_text("claude", err)
            except subprocess.TimeoutExpired:
                ok, text, code = False, "", "timeout"
            except OSError:
                ok, text, code = False, "", "root_failed"

    if code in model_health.FAILOVER_CODES or ok:
        model_health.observe(
            state,
            harness,
            model,
            status="responded" if ok else "failed",
            error="" if ok else code,
            cooldown=not ok and code in model_health.FAILOVER_CODES,
        )
    return ok, text, code


def _run_stage0_explorer(
    env,
    app,
    state: Path,
    topic_id: str,
    topic_title: str,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    workdir: Path | None,
    stop_event: threading.Event,
    *,
    timeout: int = STAGE0_TIMEOUT,
) -> str:
    """Stage 0: ask the topic's bound local CLI model (read-only) to gather workspace/codebase facts before council Round 1."""
    if stop_event.is_set() or workdir is None or not workdir.is_dir():
        return local_facts
    tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
    harness = str(tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "").strip().lower()
    ctx = getattr(getattr(app, "harness", None), "context", None)
    model = str(tdata.get("model") or getattr(ctx, "model", "") or "").strip()
    if harness not in ("codex", "agy", "claude") or not model:
        return local_facts
    if harness in ("codex", "claude", "pi") and gateways.for_model(harness, model) is not None:
        # Pure HTTP gateway has no local file tools; deterministic local facts already cover topic state.
        return local_facts
    sys_prompt = (
        "你是本话题的主模型背景收集助手（Stage 0：评审前事实备料，严格只读）。"
        "主人即将邀请多个外部模型评审下面的问题，但受邀模型看不到你此前调用工具读过的本地源码与配置。"
        "请你快速只读检索或查看与问题直接相关的关键源码/配置文件（最多做 2–4 次精准只读查看，不要发散），"
        "输出一份客观紧凑的《评审背景事实包》（控制在 600–1500 字）：\n"
        "1. 相关核心模块路径、函数/数据结构与当前实现机制；\n"
        "2. 关键配置项、运行状态或约束边界；\n"
        "3. 最核心的简短代码摘录（如有必要）。\n"
        "注意：只陈述客观代码与系统事实，不要替受邀模型下评审结论。"
    )
    usr_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if local_facts:
        usr_parts.append(f"## 已知话题与产物元数据\n{local_facts}")
    if history_excerpt:
        usr_parts.append(f"## 近期对话摘录\n{history_excerpt[:6000]}")
    usr_parts.append(f"## 即将发起多模型讨论的问题\n{user_prompt}")
    ok, explored, _ = _ask_council_with_stop(
        env, state, harness, model, sys_prompt, "\n\n".join(usr_parts),
        workdir=workdir, timeout=timeout, stop_event=stop_event,
    )
    if ok and explored.strip():
        if local_facts:
            return f"{local_facts}\n\n{explored.strip()}"[:BRIEF_CHARS]
        return explored.strip()[:BRIEF_CHARS]
    return local_facts


def _round1_prompts(
    topic_title: str,
    history_excerpt: str,
    user_prompt: str,
    angle: str,
    context_brief: str = "",
    *,
    brief_limit: int = BRIEF_CHARS,
) -> tuple[str, str]:
    angle_guide = _ANGLE_INSTRUCTIONS.get(angle, _ANGLE_INSTRUCTIONS["balanced"])
    system = (
        "你正受邀参与一个多模型方案评审讨论（第 1 轮：独立评审）。"
        "你是只读评审者，请直接基于给出的背景事实包、对话上下文与问题给出高质量、结构化、务实的中文评审意见。"
        f"\n{angle_guide}\n"
        "输出要求：使用清晰的 Markdown 小标题或要点（建议 300–900 字），直击重点，避免空话。"
    )
    parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if context_brief:
        parts.append(f"## 主模型整理的工作区与背景事实包\n{context_brief[:brief_limit]}")
    if history_excerpt:
        parts.append(f"## 话题已有上下文\n{history_excerpt}")
    parts.append(f"## 本次请你评审/讨论的问题\n{user_prompt}")
    return system, "\n\n".join(parts)


def _round2_prompts(
    topic_title: str,
    history_excerpt: str,
    user_prompt: str,
    my_label: str,
    my_r1: str,
    others_r1: list[tuple[str, str]],
    context_brief: str = "",
    *,
    brief_limit: int = 3500,
) -> tuple[str, str]:
    system = (
        "你正参与多模型方案评审讨论的第 2 轮（交叉互评与收敛）。"
        "你已经看过自己的第 1 轮观点以及其他模型的第 1 轮观点。"
        "请聚焦：\n"
        "1. **认同与吸收**：其他模型指出了哪些你有价值但漏掉的点；\n"
        "2. **分歧与反驳**：如果你不同意其他模型的某项判断，结合背景事实说明理由；如果你修正了自己第 1 轮的看法，也请明确说明；\n"
        "3. **收敛建议**：给出你最终推荐的方案要点（控制在 250–700 字，避免重复第 1 轮已经说过的背景）。"
    )
    parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if context_brief:
        parts.append(f"## 主模型整理的工作区与背景事实包\n{context_brief[:brief_limit]}")
    if history_excerpt:
        parts.append(f"## 话题已有上下文（摘要）\n{history_excerpt[:8000]}")
    parts.append(f"## 用户原问题\n{user_prompt}")
    parts.append(f"## 你（{my_label}）的第 1 轮观点\n{my_r1[:ENTRY_PROMPT_CHARS]}")
    other_blocks = [f"### {label} 的第 1 轮观点\n{body[:ENTRY_PROMPT_CHARS]}" for label, body in others_r1]
    parts.append("## 其他受邀模型的第 1 轮观点\n" + "\n\n".join(other_blocks))
    return system, "\n\n".join(parts)


def _chatroom_transcript(record: dict[str, Any], *, max_chars: int = 12000) -> str:
    """Format completed chatroom bubbles so stateless fallback models or resumed turns have exact shared context."""
    chunks: list[str] = []
    agenda = record.get("agenda") if isinstance(record.get("agenda"), dict) else None
    if agenda:
        pts = "\n".join(f"  {i}. {p}" for i, p in enumerate(agenda.get("focus_points") or (), 1))
        chunks.append(f"### 议题拆解：{agenda.get('title') or ''}\n{agenda.get('summary') or ''}" + (f"\n讨论焦点：\n{pts}" if pts else ""))
    for m in record.get("messages") or ():
        if not isinstance(m, dict) or m.get("status") != "done" or not str(m.get("body") or "").strip():
            continue
        role = m.get("role")
        who = "主持人" if role == "moderator" else ("用户（插话）" if role == "owner" else str(m.get("speaker_label") or m.get("speaker_key") or "受邀模型"))
        rep = f"（回应 {m['reply_to']}）" if m.get("reply_to") else ""
        chunks.append(f"### {who}{rep}\n{str(m.get('body') or '')[:2400]}")
    text = "\n\n".join(chunks)
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


_REPLY_TAG_RE = re.compile(r"^\s*(?:\[回应[:：]\s*([^\]\n]{1,40})\]|【回应[:：]\s*([^】\n]{1,40})】|↪\s*回应\s*([^\s:：]{1,40})[:：]?)\s*", re.MULTILINE)


def _parse_reply_to(body: str, peer_labels: list[str], default_reply_to: str = "") -> tuple[str, str]:
    raw = str(body or "").strip()
    m = _REPLY_TAG_RE.match(raw)
    if m:
        named = next((g.strip() for g in m.groups() if g and g.strip()), "")
        cleaned = raw[m.end():].strip() or raw
        for pl in peer_labels:
            if named.lower() in pl.lower() or pl.lower() in named.lower():
                return pl, cleaned
        return named[:40], cleaned
    return default_reply_to, raw


def _parse_framing_output(raw: str, fallback_prompt: str) -> dict[str, Any]:
    """Extract structured ``{title, summary, focus_points}`` from moderator framing text (JSON or Markdown fallback)."""
    text = str(raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else (text if text.startswith("{") and text.endswith("}") else "")
    if candidate:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                pts = [str(x).strip()[:200] for x in (obj.get("focus_points") or ()) if str(x).strip()][:4]
                title = str(obj.get("title") or "").strip()[:48]
                summary = str(obj.get("summary") or "").strip()[:1200]
                if title or summary or pts:
                    return {
                        "title": title or fallback_prompt.splitlines()[0][:28],
                        "summary": summary,
                        "focus_points": pts,
                    }
        except ValueError:
            pass
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    bullets: list[str] = []
    para: list[str] = []
    for ln in lines:
        b = re.match(r"^(?:[-*•]|\d+[.、)])\s*(.+)$", ln)
        if b and len(bullets) < 4:
            bullets.append(b.group(1).strip()[:200])
        elif not ln.startswith("#") and len(para) < 3:
            para.append(ln)
    return {
        "title": fallback_prompt.splitlines()[0][:28] or "多模型讨论",
        "summary": " ".join(para)[:800],
        "focus_points": bullets[:4],
    }


def _ask_council_with_stop(
    env,
    state: Path,
    harness: str,
    model: str,
    system: str,
    prompt: str,
    *,
    workdir: Path | None = None,
    timeout: int = MODEL_TIMEOUT,
    stop_event: threading.Event | None = None,
    gateway_timeout: int | None = None,
) -> tuple[bool, str, str]:
    """Call ``ask_council_model`` forwarding ``stop_event`` / ``gateway_timeout`` when unmocked (preserving legacy test mocks)."""
    if getattr(ask_council_model, "__module__", "") == __name__:
        return ask_council_model(
            env, state, harness, model, system, prompt,
            workdir=workdir, timeout=timeout, stop_event=stop_event, gateway_timeout=gateway_timeout,
        )
    return ask_council_model(env, state, harness, model, system, prompt, workdir=workdir, timeout=timeout)


def _run_moderator_framing(
    env,
    app,
    state: Path,
    topic_id: str,
    topic_title: str,
    local_facts: str,
    history_excerpt: str,
    user_prompt: str,
    workdir: Path | None,
    stop_event: threading.Event,
    *,
    council_id: str = "",
    moderator: dict[str, Any] | None = None,
    timeout: int = STAGE0_TIMEOUT,
    maso_timeout: int = MODEL_TIMEOUT,
) -> tuple[dict[str, Any], str]:
    """Step 1 of chatroom: host/moderator model frames the agenda (title, summary, focus_points) and codebase facts in one read-only pass."""
    default_agenda = {
        "title": " ".join(user_prompt.splitlines()[0].split())[:28] or "多模型方案讨论",
        "summary": "请围绕主人提出的核心问题，结合当前话题上下文分别给出独立方案与风险权衡。",
        "focus_points": [],
    }
    if stop_event.is_set():
        return default_agenda, local_facts
    mod = moderator if isinstance(moderator, dict) else {}
    tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
    harness = str(mod.get("harness") or tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "").strip().lower()
    ctx = getattr(getattr(app, "harness", None), "context", None)
    model = str(mod.get("model") or tdata.get("model") or getattr(ctx, "model", "") or "").strip()
    if harness not in ("codex", "agy", "claude", "maso") or not model:
        return default_agenda, local_facts
    if harness in ("codex", "claude", "pi") and gateways.for_model(harness, model) is not None:
        return default_agenda, local_facts

    sys_prompt = (
        "你是本场多模型讨论聊天室的「主持人」（严格只读）。"
        "请根据主人的问题与工作区上下文（必要时最多做 2–3 次精准只读文件查看），把讨论议题梳理清楚，避免受邀模型跑偏或缺少代码事实。\n"
        "请严格输出一个 JSON 代码块（```json ... ```），格式如下：\n"
        "{\n"
        '  "title": "20字以内的讨论主题短标题",\n'
        '  "summary": "客观简明的背景事实与代码约束（200–600字，只陈述事实，不替大家下结论）",\n'
        '  "focus_points": ["具体争议/权衡焦点 1", "具体争议/权衡焦点 2", "具体争议/权衡焦点 3"]\n'
        "}"
    )
    usr_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if local_facts:
        usr_parts.append(f"## 已知话题与产物元数据\n{local_facts}")
    if history_excerpt:
        usr_parts.append(f"## 近期对话摘录\n{history_excerpt[:6000]}")
    usr_parts.append(f"## 主人发起讨论的问题\n{user_prompt}")
    usr_text = "\n\n".join(usr_parts)
    if harness == "maso":
        ok, out, _, _ = run_council_guest_turn(
            env,
            state,
            council_id or "mod",
            0,
            {"key": str(mod.get("key") or f"{harness}:{model}"), "harness": harness, "model": model, "label": str(mod.get("label") or model)},
            sys_prompt,
            usr_text,
            workdir=workdir,
            stop_event=stop_event,
            timeout=maso_timeout,
        )
    else:
        ok, out, _ = _ask_council_with_stop(
            env, state, harness, model, sys_prompt, usr_text, workdir=workdir, timeout=timeout,
            stop_event=stop_event,
        )
    if not ok or not out.strip():
        return default_agenda, local_facts
    agenda = _parse_framing_output(out, user_prompt)
    brief = local_facts
    if agenda.get("summary"):
        brief = (f"{local_facts}\n\n### 主持人梳理的背景与约束\n{agenda['summary']}" if local_facts else agenda["summary"])[:BRIEF_CHARS]
    return agenda, brief


def run_council_guest_turn(
    env,
    state: Path,
    council_id: str,
    slot_idx: int,
    part: dict[str, str],
    system: str,
    prompt: str,
    *,
    prev_sid: str = "",
    transcript_fallback: str = "",
    workdir: Path | None = None,
    stop_event: threading.Event | None = None,
    timeout: int = MODEL_TIMEOUT,
    gateway_timeout: int | None = None,
    stateless_direct: bool = False,
) -> tuple[bool, str, str, str]:
    """Run one read-only chatroom turn for ``part``, continuing its native session ``prev_sid`` when supported.
    When ``stateless_direct`` is True (e.g. prebuilt ``context_file`` evidence pack), bypasses tool-capable sessions
    and streams directly via ``ask_council_model``. Returns ``(ok, text, error_code, new_session_id)``."""
    harness = str(part.get("harness") or "").strip().lower()
    model_id = str(part.get("model") or "").strip()
    explicit_effort = str(part.get("effort") or "").strip()
    combined_len = len(system) + len(prompt) + len(transcript_fallback)
    agy_effort = ""
    if harness == "agy":
        model_id, agy_effort = _normalize_agy_council_model_effort(model_id, combined_len, explicit_effort)
        if combined_len >= AGY_LONG_INPUT_CHARS:
            timeout = max(timeout, AGY_LONG_TIMEOUT)
    stop_ev = stop_event or threading.Event()
    if stop_ev.is_set():
        return False, "", "stopped", prev_sid

    target_app = (getattr(getattr(env, "topics", None), "apps", None) or {}).get(harness)
    backend = getattr(getattr(target_app, "harness", None), "backend", None)
    base_tctx = getattr(getattr(target_app, "harness", None), "context", None)
    is_http_gateway = harness in ("codex", "claude", "pi") and gateways.for_model(harness, model_id) is not None

    # Use native read-only backend session continuation when a full HarnessBackend is wired and ask_council_model isn't mocked
    use_backend = (
        not stateless_direct
        and backend is not None
        and base_tctx is not None
        and callable(getattr(backend, "run", None))
        and hasattr(base_tctx, "options")
        and not is_http_gateway
        and getattr(ask_council_model, "__module__", "") == __name__
    )
    if not use_backend:
        full_prompt = f"{transcript_fallback}\n\n{prompt}".strip() if (prev_sid or transcript_fallback) else prompt
        ok, txt, code = _ask_council_with_stop(
            env, state, harness, model_id, system, full_prompt,
            workdir=workdir, timeout=timeout, stop_event=stop_ev, gateway_timeout=gateway_timeout,
        )
        return ok, txt, code, ""

    if harness == "agy":
        effort = agy_effort
    elif explicit_effort:
        effort = explicit_effort
    else:
        cat_default = str(part.get("default_effort") or "").strip()
        base_eff = str(getattr(base_tctx, "effort", "") or "").strip()
        if cat_default:
            effort = cat_default
        elif base_eff.lower() in ("max", "xhigh"):
            effort = "medium"
        else:
            effort = base_eff
    norm = getattr(backend, "normalize_model_settings", None)
    if callable(norm):
        try:
            model_id, effort = norm(base_tctx, model_id, effort)
        except ValueError:
            effort = ""

    clean_opts = {
        k: v for k, v in dict(base_tctx.options or {}).items()
        if k not in (TOOL_LIMIT, "mcp_config", "fork_session", "fork_at", "resume_at", "council_read_only")
    }
    if harness == "maso":
        opts = {**{k: v for k, v in clean_opts.items() if k == "maso_port"}, TOOL_LIMIT: READ}
        guest_topic_id = ""
    elif harness == "codex":
        opts = {**clean_opts, TOOL_LIMIT: READ, "sandbox": "read-only"}
        guest_topic_id = ""
    elif harness == "agy":
        opts = {**clean_opts, TOOL_LIMIT: READ, "council_read_only": True}
        guest_topic_id = f"council-{council_id}-{slot_idx}"
    else:
        opts = {**clean_opts, TOOL_LIMIT: READ}
        guest_topic_id = ""

    cwd = workdir if (workdir is not None and workdir.is_dir()) else getattr(base_tctx, "default_workdir", Path.cwd())
    guest_dir = state / "subagents" / "runs" / f"council-{council_id}-{slot_idx}"
    ensure_private_dir(guest_dir)
    if harness == "agy" and not _council_needs_repo_read(f"{prompt}\n{transcript_fallback}", workdir):
        empty_cwd = guest_dir / "empty_cwd"
        ensure_private_dir(empty_cwd)
        cwd = empty_cwd
    sub_ctx = dataclasses.replace(
        base_tctx,
        workdir=cwd,
        state_dir=state,
        history_path=guest_dir / "history.jsonl",
        session_path=guest_dir / "session_id",
        model=model_id,
        effort=effort,
        timeout=timeout,
        options=opts,
        topic_id=guest_topic_id,
        reply_to_message_id="",
        device="",
        remote_workdir="",
    )

    def _invoke_once(sid_in: str | None, usr_prompt: str) -> tuple[bool, str, str, str]:
        seen_sid = [sid_in or ""]
        streamed = [""]
        ctrl_ref: list[Any] = [None]

        def _on_session(sid: str) -> None:
            if sid and str(sid).strip():
                seen_sid[0] = str(sid).strip()

        def _on_control(ctrl: Any) -> None:
            ctrl_ref[0] = ctrl
            if stop_ev.is_set() and ctrl is not None:
                try:
                    ctrl.close()
                except Exception:  # noqa: BLE001
                    pass

        def _on_event(kind: str, data: dict[str, Any], control: Any = None) -> None:
            if kind == "token_usage":
                meter.report(data)  # Harness events are cumulative and already include cache reads.
                return
            if kind in ("question", "user_question"):
                req_id = data.get("request_id")
                c = control or ctrl_ref[0]
                if c is not None and req_id is not None:
                    try:
                        c.reject_question(req_id, "当前在多模型讨论聊天室只读模式发言，无需弹窗提问，请直接给出你的观点。")
                    except Exception:  # noqa: BLE001
                        pass
                return
            if kind == "answer_snapshot":
                atext = str(data.get("text") or "").replace("\x00", "").strip()
                if atext:
                    streamed[0] = atext[:12000]

        ro_system = system + (_COUNCIL_RO_SYSTEM_NOTE if harness == "agy" else _COUNCIL_BASE_RO_SYSTEM_NOTE)
        if harness == "agy" and not _wait_agy_launch_slot(stop_ev):
            return False, "", "stopped", seen_sid[0]
        with background_usage.call(state, "model_council", harness, model_id) as meter:
            res = normalize_run_result(
                backend.run(
                    RunRequest(
                        context=sub_ctx,
                        prompt=usr_prompt,
                        session_id=sid_in or None,
                        on_progress=None,
                        callbacks=RunCallbacks(event=_on_event, session=_on_session, control=_on_control),
                        inputs=RunInputs(cancel_event=stop_ev, run_id=str(uuid.uuid4())),
                        instructions=ro_system,
                    )
                )
            )
            meter.row["status"] = "failed" if res.is_error else "returned"
        if res.session_id:
            seen_sid[0] = str(res.session_id).strip()
        outcome = res.outcome
        fail_code = str(getattr(outcome, "error_code", "") or "")
        backend_said = str(getattr(res, "backend_said", "") or "").strip()
        final_text = str(res.text or streamed[0] or "").replace("\x00", "").strip()
        if not res.is_error and final_text:
            model_health.observe(state, harness, model_id, status="responded", error="", cooldown=False)
            return True, final_text, "", seen_sid[0]
        if fail_code in model_health.FAILOVER_CODES:
            model_health.observe(state, harness, model_id, status="failed", error=fail_code, cooldown=True)
        if fail_code in council_shared._ERROR_ZH:
            return False, "", fail_code, seen_sid[0]
        if backend_said:
            combined_err = f"{fail_code}: {backend_said}" if fail_code else backend_said
            return False, "", combined_err, seen_sid[0]
        return False, "", fail_code or "error", seen_sid[0]

    if harness == "agy":
        # agy council guests run in an ephemeral ScratchHome (no persistent conversation store),
        # so carry transcript_fallback directly on follow-up turns instead of attempting session resume.
        agy_prompt = f"{transcript_fallback}\n\n{prompt}".strip() if (prev_sid or transcript_fallback) else prompt
        ok, text, code, _ = _invoke_once(None, agy_prompt)
        return ok, text, code, ""

    ok, text, code, new_sid = _invoke_once(prev_sid or None, prompt)
    if not ok and prev_sid and not stop_ev.is_set() and transcript_fallback:
        # Session expired or resume rejected: transparently replay with chatroom transcript on a fresh session
        ok, text, code, new_sid = _invoke_once(None, f"{transcript_fallback}\n\n{prompt}")
    return ok, text, code, new_sid


def _chatroom_synthesis_prompt(record: dict[str, Any]) -> str:
    council_id = str(record.get("id") or "").strip()
    user_prompt = str(record.get("prompt") or "")
    transcript = _chatroom_transcript(record, max_chars=18000)
    id_line = f"本次讨论室 ID：`{council_id}`（本话题记录文件：`councils/{council_id}.json`）\n\n" if council_id else ""
    return (
        f"主人在本话题发起了「多模型讨论聊天室」，原问题如下：\n\n"
        f"{id_line}"
        f"> {user_prompt}\n\n"
        f"以下是主持人议题拆解、各受邀模型的立论与交锋、以及主人中途插话追问的完整聊天室记录：\n\n{transcript}\n\n"
        "请你作为本话题的主模型（讨论主持人），综合上述所有交锋观点与主人的插话意图，输出最终拍板决断结论，结构清晰：\n"
        "1. **最终决断方案**（直接给出明确可执行的推荐方案）\n"
        "2. **各方核心共识**\n"
        "3. **关键分歧与取舍理由**（点名说明哪位模型提出了什么观点、为何采纳或舍弃）\n"
        "4. **落地步骤 / 待确认项**（如有）"
    )


def _synthesis_prompt(record: dict[str, Any]) -> str:
    if record.get("mode") == "chatroom" and record.get("messages"):
        return _chatroom_synthesis_prompt(record)
    council_id = str(record.get("id") or "").strip()
    id_line = f"本次讨论室 ID：`{council_id}`（本话题记录文件：`councils/{council_id}.json`）\n\n" if council_id else ""
    user_prompt = str(record.get("prompt") or "")
    rounds = int(record.get("rounds") or 1)
    entries = record.get("entries") or []
    sections: list[str] = []
    for rnd in range(1, rounds + 1):
        rnd_entries = [e for e in entries if int(e.get("round") or 1) == rnd]
        if not rnd_entries:
            continue
        title = "第 1 轮 · 独立评审" if rnd == 1 else "第 2 轮 · 交叉互评与修正"
        lines = [f"### {title}"]
        for e in rnd_entries:
            label = str(e.get("label") or e.get("key") or "")
            if e.get("status") == "done" and str(e.get("body") or "").strip():
                lines.append(f"#### {label}\n{str(e.get('body') or '')[:ENTRY_PROMPT_CHARS]}")
            else:
                reason = str(e.get("error") or e.get("status") or "未完成")
                lines.append(f"#### {label}\n（未参与本轮：{reason}）")
        sections.append("\n\n".join(lines))
    tb_msgs = [
        m for m in (record.get("messages") or ())
        if isinstance(m, dict) and m.get("stage") == "tiebreaker" and m.get("status") == "done" and str(m.get("body") or "").strip()
    ]
    if tb_msgs:
        tb_lines = ["### 分歧仲裁"]
        for m in tb_msgs:
            tb_lines.append(f"#### {m.get('speaker_label') or m.get('speaker_key') or '仲裁模型'}\n{str(m.get('body') or '')[:ENTRY_PROMPT_CHARS]}")
        sections.append("\n\n".join(tb_lines))
    joined = "\n\n".join(sections)
    return (
        f"主人在本话题发起了多模型讨论（共 {rounds} 轮），原问题如下：\n\n"
        f"{id_line}"
        f"> {user_prompt}\n\n"
        f"以下是受邀模型的完整讨论记录：\n\n{joined}\n\n"
        "请你作为本话题的主模型，结合我们已有的上下文与上述各模型的评审意见，为主人输出最终定稿结论，结构清晰：\n"
        "1. **推荐定稿方案**（清晰可执行）\n"
        "2. **各方共识**\n"
        "3. **关键分歧与取舍**（明确说明哪个模型提出了什么、为什么采纳或不采纳）\n"
        "4. **待拍板项 / 下一步**（如有）"
    )


def _update_entry(record: dict[str, Any], rnd: int, key: str, **fields: Any) -> None:
    for entry in record.get("entries") or ():
        if int(entry.get("round") or 1) == rnd and str(entry.get("key") or "") == key:
            entry.update(fields)
            break
    record["updated_at"] = time.time()


def _run_round(
    env,
    state: Path,
    topic_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    rnd: int,
    tasks: list[tuple[dict[str, str], str, str]],
    workdir: Path | None,
    on_update,
) -> dict[str, str]:
    """Run one round of model calls in parallel, persisting each model's result as soon as it finishes."""
    if not tasks:
        return {}
    succeeded: dict[str, str] = {}
    model_t, gw_t, _, _ = _record_timeouts(record, state)

    def _one(part: dict[str, str], sys_p: str, usr_p: str) -> tuple[str, bool, str, str, float]:
        t0 = time.monotonic()
        if stop_event.is_set():
            return str(part["key"]), False, "", "stopped", 0.0
        ok, text, code = _ask_council_with_stop(
            env, state, str(part["harness"]), str(part["model"]), sys_p, usr_p,
            workdir=workdir, timeout=model_t, stop_event=stop_event, gateway_timeout=gw_t,
        )
        return str(part["key"]), ok, text, code, round(time.monotonic() - t0, 1)

    with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as pool:
        futs = {pool.submit(_one, part, sys_p, usr_p): part["key"] for part, sys_p, usr_p in tasks}
        for fut in as_completed(futs):
            try:
                key, ok, text, code, secs = fut.result()
            except Exception as exc:  # Isolate one failed participant and settle its entry with its siblings.
                key, ok, text, code, secs = futs[fut], False, "", "error", 0.0
                env.runtime.log(f"council round {rnd} participant failed: {type(exc).__name__}")
            now = time.time()
            if _is_handed_to_decide(stop_event):
                continue
            if stop_event.is_set() and not ok:
                efields = {"status": "skipped", "ended_at": now, "seconds": secs, "error": "已停止"}
            elif ok:
                succeeded[key] = text
                efields = {"status": "done", "ended_at": now, "seconds": secs, "body": text, "error": ""}
            else:
                efields = {"status": "failed", "ended_at": now, "seconds": secs, "error": council_shared.human_error(code)}
            if _commit_guest_result(
                state, topic_id, str(record["id"]), record, rec_lock,
                guest_key=key, entry_round=rnd, entry_fields=efields,
            ):
                council_shared.notify_sync(on_update)
    return succeeded


def _enqueue_council_synthesis(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    owner: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    on_update,
    *,
    already_synthesizing: bool = False,
) -> bool:
    """Transition ``record`` to ``synthesizing`` and enqueue the synthesis job on the host topic."""
    council_id = str(record["id"])
    synth_prompt = ""
    if already_synthesizing:
        with rec_lock:
            synth_prompt = _synthesis_prompt(record)
        council_shared.notify_sync(on_update)
    else:
        def _enter_synth(cur: dict[str, Any]):
            if stop_event.is_set():
                if _is_handed_to_decide(stop_event) or cur.get("status") in ("synthesizing", "done", "stopped", "failed"):
                    return False, "skip"
                now_s = time.time()
                cur["status"] = "stopped"
                cur["stage"] = "stopped"
                cur["ended_at"] = now_s
                cur["updated_at"] = now_s
                return True, "stopped"
            if cur.get("status") not in ("running", "awaiting_owner"):
                return False, "skip"
            cur["status"] = "synthesizing"
            cur["stage"] = "synthesizing"
            cur["updated_at"] = time.time()
            return True, _synthesis_prompt(cur)

        changed, res = _mutate_record(state, topic_id, council_id, record, rec_lock, _enter_synth)
        if not changed or res in ("stopped", "skip"):
            if res == "stopped":
                council_shared.notify_sync(on_update)
            return False
        synth_prompt = str(res)
        council_shared.notify_sync(on_update)

    latest_disk = store_mc.load_council(state, topic_id, council_id)
    if stop_event.is_set() or (latest_disk is not None and latest_disk.get("status") != "synthesizing"):
        return False

    mod = record.get("moderator") if isinstance(record.get("moderator"), dict) else {}
    if mod.get("custom") and mod.get("harness") and mod.get("model"):
        mod_part = {
            "key": str(mod.get("key") or f"{mod['harness']}:{mod['model']}"),
            "harness": str(mod["harness"]),
            "model": str(mod["model"]),
            "label": str(mod.get("label") or mod["model"]),
        }
        tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
        raw_dir = str(tdata.get("workdir") or getattr(getattr(app, "harness", None), "context", None) and getattr(app.harness.context, "workdir", "") or "").strip()
        mod_workdir = Path(raw_dir) if raw_dir else None

        def _custom_mod_worker() -> None:
            sys_synth = (
                "你是本场多模型讨论聊天室的指定「主持人」（严格只读）。"
                "请综合各位嘉宾的立论、交锋以及主人的插话偏好，输出结构清晰、可直接执行的最终拍板方案（注明共识结论、采纳取舍与少数派风险提醒）。"
            )
            model_t, gw_t, _, _ = _record_timeouts(record, state)
            ok_m, out_m, code_m, _ = run_council_guest_turn(
                env, state, council_id, 0, mod_part, sys_synth, synth_prompt,
                workdir=mod_workdir, stop_event=stop_event, timeout=model_t, gateway_timeout=gw_t,
            )
            now_done = time.time()

            def _finish_mod(cur: dict[str, Any]):
                if cur.get("status") != "synthesizing":
                    return False, ""
                if ok_m and out_m.strip():
                    verdict = out_m.strip()
                    store_mc.append_message(
                        cur,
                        role="moderator",
                        speaker_key="moderator",
                        speaker_label=f"{mod_part['label']}（主持决断）",
                        harness=mod_part["harness"],
                        stage="done",
                        rnd=int(cur.get("current_round") or 2),
                        status="done",
                        body=verdict,
                        now=now_done,
                    )
                    cur["status"] = "done"
                    cur["stage"] = "done"
                    cur["ended_at"] = now_done
                    cur["updated_at"] = now_done
                    return True, verdict
                cur["status"] = "failed"
                cur["stage"] = "failed"
                cur["ended_at"] = now_done
                cur["updated_at"] = now_done
                cur["error"] = f"指定主持模型（{mod_part['label']}）决断失败：{council_shared.human_error(code_m)}"
                return True, ""

            changed_m, _, verdict = store_mc.mutate_council(state, topic_id, council_id, _finish_mod)
            if not changed_m:
                return
            if verdict:
                synth_msg_id = f"council-synth-{council_id}"
                remember_topic_message(state, topic_id, chat, synth_msg_id)
                where_m = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": synth_msg_id})
                append_history(
                    where_m.history_path,
                    "assistant",
                    f"**[讨论室主持决断 · {mod_part['label']}]**\n\n{verdict}",
                    {"message_id": synth_msg_id, "chat_id": chat},
                )
            council_shared.notify_sync(on_update)
            _release_project_council_ends(state, topic_id)

        threading.Thread(target=_custom_mod_worker, name=f"council-mod-{council_id[:12]}", daemon=True).start()
        return True

    synth_msg_id = f"council-synth-{council_id}"
    queued = None
    enqueue_err = ""
    try:
        remember_topic_message(state, topic_id, chat, synth_msg_id)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": synth_msg_id})
        queued = app.submission.enqueue_chat_job(
            where,
            synth_prompt,
            chat,
            synth_msg_id,
            prompt_content=synth_prompt,
            sender_id=owner,
            source=turn_source.make(
                turn_source.COUNCIL_SYNTH,
                asserted_by=turn_source.PARTY_BRIDGE,
                origin={"topic": topic_id, "chat": chat},
            ),
        )
    except Exception as exc:  # noqa: BLE001 - never leave council stuck in orphan synthesizing
        enqueue_err = f"{type(exc).__name__}: {str(exc)[:120]}"
        logging.getLogger(__name__).warning("council synthesis enqueue failed id=%s: %s", council_id, enqueue_err)
        queued = None

    def _record_synth_job(cur: dict[str, Any]) -> bool:
        if stop_event.is_set() or cur.get("status") != "synthesizing":
            return False
        if queued is not None:
            cur["synth_job_id"] = str(queued.job_id)
            cur["updated_at"] = time.time()
        elif enqueue_err and cur.get("mode") == "chatroom" and store_mc.has_done_guest(cur):
            cur["status"] = "awaiting_owner"
            cur["stage"] = "awaiting_owner"
            cur["updated_at"] = time.time()
            cur.pop("ended_at", None)
            cur["error"] = f"主模型汇总入队异常（{enqueue_err}），已完成发言均已保留，可重新点击决断"
        else:
            cur["status"] = "failed"
            cur["stage"] = "failed"
            cur["ended_at"] = time.time()
            cur["updated_at"] = cur["ended_at"]
            if enqueue_err:
                cur["error"] = f"主模型汇总入队异常（{enqueue_err}），可直接在上方查看各模型原始意见"
            else:
                cur["error"] = "主模型汇总排队失败，可直接在上方查看各模型原始意见"
        return True

    changed_job, _ = _mutate_record(state, topic_id, council_id, record, rec_lock, _record_synth_job)
    if not changed_job:
        return False
    if queued is not None:
        watch_synthesis(state, topic_id, council_id)
    else:
        _release_project_council_ends(state, topic_id)
    council_shared.notify_sync(on_update)
    return queued is not None


def _run_guest_interjection_pass(
    env,
    state: Path,
    topic_id: str,
    topic_title: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    owner_items: list[dict[str, Any]],
    workdir: Path | None,
    on_update,
) -> None:
    """Have targeted (or all active) guest models reply concisely in chatroom style to ``owner_items``."""
    if not owner_items or stop_event.is_set():
        return
    council_id = str(record["id"])
    participants = list(record.get("participants") or ())
    peer_labels = [str(p.get("label") or p["key"]) for p in participants]
    combined_text = "\n\n".join(str(it.get("text") or "").strip() for it in owner_items if str(it.get("text") or "").strip())
    if not combined_text:
        return
    wanted_keys: set[str] = set()
    for it in owner_items:
        for tk in it.get("target_keys") or ():
            if tk:
                wanted_keys.add(str(tk))
    chosen = [p for p in participants if (not wanted_keys or str(p["key"]) in wanted_keys)]
    if not chosen:
        chosen = participants

    now_start = time.time()
    msg_ids: dict[str, str] = {}
    transcript_snap = ""
    sessions_snap: dict[str, Any] = {}

    def _start_ij_pass(cur: dict[str, Any]):
        if cur.get("status") != "running":
            return False, None
        cur["stage"] = "interject_reply"
        cur["current_round"] = int(cur.get("current_round") or 2) + 1
        cur_rnd = cur["current_round"]
        t_snap = _chatroom_transcript(cur)
        s_snap = dict(cur.get("guest_sessions") or {})
        mids: dict[str, str] = {}
        for p in chosen:
            k = str(p["key"])
            m = store_mc.append_message(
                cur,
                role="guest",
                speaker_key=k,
                speaker_label=str(p.get("label") or k),
                harness=str(p.get("harness") or ""),
                stage="interject_reply",
                rnd=cur_rnd,
                reply_to="你",
                status="running",
                now=now_start,
            )
            mids[k] = m["id"]
        return True, (t_snap, s_snap, mids)

    started_ij, ij_meta = _mutate_record(state, topic_id, council_id, record, rec_lock, _start_ij_pass)
    if not started_ij or not ij_meta:
        return
    transcript_snap, sessions_snap, msg_ids = ij_meta
    council_shared.notify_sync(on_update)

    sys_p = (
        "你正在参与「多模型讨论聊天室」的自由追问与交锋环节。"
        "主人刚刚在讨论室里插话提出了追问或新约束。"
        "请用紧凑自然的聊天室发言风格直接回应主人的追问（建议 120–380 字，直奔重点，不要重复开场寒暄；"
        "若同时回应某位同行模型，可在首行写 `[回应: 模型名]`）。"
    )
    usr_p = (
        f"# 所属话题：{topic_title or '当前话题'}\n\n"
        f"## 聊天室最新进展摘录\n{transcript_snap[-6000:]}\n\n"
        f"## 主人刚刚的插话追问\n{combined_text}"
    )

    slot_map = {str(p["key"]): idx for idx, p in enumerate(participants, 1)}

    model_t, gw_t, _, _ = _record_timeouts(record, state)

    def _one_reply(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
        k = str(part["key"])
        t0 = time.monotonic()
        prev = str((sessions_snap.get(k) or {}).get("session_id") or "")
        ok, txt, code, new_sid = run_council_guest_turn(
            env,
            state,
            council_id,
            slot_map.get(k, 1),
            part,
            sys_p,
            usr_p,
            prev_sid=prev,
            transcript_fallback=transcript_snap,
            workdir=workdir,
            stop_event=stop_event,
            timeout=model_t,
            gateway_timeout=gw_t,
        )
        return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

    with ThreadPoolExecutor(max_workers=min(4, len(chosen))) as pool:
        futs = {pool.submit(_one_reply, p): str(p["key"]) for p in chosen}
        for fut in as_completed(futs):
            try:
                k, ok, txt, code, new_sid, secs = fut.result()
            except Exception as exc:  # noqa: BLE001
                k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                env.runtime.log(f"council interject reply failed: {type(exc).__name__}")
            now_end = time.time()
            if _is_handed_to_decide(stop_event):
                continue
            mid = msg_ids.get(k, "")
            sess_payload = None
            if new_sid:
                part_meta = next((p for p in participants if str(p["key"]) == k), {})
                sess_payload = {
                    "harness": str(part_meta.get("harness") or ""),
                    "model": str(part_meta.get("model") or ""),
                    "session_id": new_sid,
                }
            if stop_event.is_set() and not ok:
                mfields = {"status": "skipped", "ended_at": now_end, "seconds": secs, "error": "已停止"}
            elif ok:
                rep_to, cleaned = _parse_reply_to(txt, peer_labels, default_reply_to="你")
                mfields = {"status": "done", "ended_at": now_end, "seconds": secs, "body": cleaned, "reply_to": rep_to, "error": ""}
            else:
                mfields = {"status": "failed", "ended_at": now_end, "seconds": secs, "error": council_shared.human_error(code)}
            if _commit_guest_result(
                state, topic_id, council_id, record, rec_lock,
                guest_key=k, guest_session=sess_payload, msg_id=mid, msg_fields=mfields,
            ):
                council_shared.notify_sync(on_update)


def _drain_owner_queue(record: dict[str, Any], rec_lock: threading.Lock) -> list[dict[str, Any]]:
    with rec_lock:
        disk = record.get("owner_queue")
        if not isinstance(disk, list) or not disk:
            return []
        items = list(disk)
        disk.clear()
        return items


def _sync_disk_owner_queue(state: Path, topic_id: str, council_id: str, record: dict[str, Any], rec_lock: threading.Lock) -> list[dict[str, Any]]:
    """Atomically take pending ``owner_queue`` items under the council record lock and refresh local ``record``."""
    def _take(cur: dict[str, Any]):
        if cur.get("status") != "running":
            return False, []
        q = [x for x in (cur.get("owner_queue") or ()) if isinstance(x, dict)]
        if not q:
            return False, []
        cur["owner_queue"] = []
        return True, q

    _, taken = _mutate_record(state, topic_id, council_id, record, rec_lock, _take)
    return list(taken or ())


_GENERIC_VERDICT_RE = re.compile(
    r'(?i)(?:"verdict"|verdict|总体结论|最终结论|判定结论|结论)\s*[:：=]\s*[`"\'*]*\s*([a-zA-Z0-9_-]+|通过|有问题|存疑|支持|反对)\b'
)
_DISAGREE_RE = re.compile(
    r"(不同意|不认同|持相反|反对该|存在分歧|核心分歧|分歧在于|相反地|\bdisagree\b|\bconflict\b)",
    re.IGNORECASE,
)
_CONSENSUS_RE = re.compile(r"(完全同意|达成一致|没有分歧|无分歧|结论一致|高度一致)")

_DEEP_ROLE_INSTRUCTIONS = (
    "你在本场深度共创中承担【主方案设计】角色：提出清晰、结构完整的推荐方案与核心取舍。",
    "你在本场深度共创中承担【挑刺与风险审阅】角色：重点找隐含假设、边界漏洞、兼容与回滚风险，给出防呆手段。",
    "你在本场深度共创中承担【架构与落地审阅】角色：评估模块边界、复杂度、演进成本与最小分期落地路径。",
)

_CONVERGENCE_SYSTEM = (
    "你是多模型讨论室的收敛裁判。请阅读讨论议题与各方发言摘要，只判断是否存在「会改变最终选择或实施路径」的实质分歧。\n"
    "严格只输出一个 JSON 对象，不要附加解释：\n"
    '{"consensus":"high|medium|low","unresolved_focus":"一句话概括核心分歧，共识高时留空","needs_owner":false,"reason":"不超过30字的判断依据"}\n'
    "规则：\n"
    "1. 各方核心推荐方案与关键前提一致（仅有措辞或细枝末节差异）→ consensus=\"high\"。\n"
    "2. 表面推荐相同但前置条件互斥，或核心方案对立 → consensus=\"medium\" 或 \"low\"，并在 unresolved_focus 写清争点。\n"
    "3. 只有当分歧取决于主人主观偏好、业务目标取舍或风险授权时，needs_owner 才为 true；纯工程/事实权衡为 false。"
)


def _judge_council_convergence(
    env,
    record: dict[str, Any],
    replies: dict[str, str],
    workdir: Path | None,
    *,
    after_debate: bool = False,
) -> dict[str, Any] | None:
    """Single-track out-of-lock convergence check via ``app/track_judge.py``; returns None if judge unavailable."""
    if len(replies) < 2:
        return None
    try:
        from covey.app import track_judge

        apps = getattr(getattr(env, "topics", None), "apps", None) or {}
        if not track_judge.available(apps):
            return None
        backend, ctx = track_judge.tools(apps)
        if backend is None or ctx is None:
            return None
        participants = {str(p.get("key") or ""): str(p.get("label") or p.get("key") or "") for p in (record.get("participants") or ()) if isinstance(p, dict)}
        stage_name = "交锋后" if after_debate else "首轮立论后"
        lines = [
            f"议题：{str(record.get('prompt') or '')[:800]}",
            f"当前阶段：{stage_name}",
            "各方发言摘要：",
        ]
        for k, body in replies.items():
            lbl = participants.get(k, k)
            lines.append(f"### {lbl}\n{str(body or '').strip()[:1500]}")
        cwd = workdir if (workdir is not None and workdir.is_dir()) else Path.cwd()
        via = track_judge.via_of(backend, ctx) or "unknown"
        model = track_judge.MODEL if via == "claude" else ""
        with background_usage.call(ctx.state_dir, "model_council", via, model) as meter:
            raw = track_judge.ask(_CONVERGENCE_SYSTEM, "\n\n".join(lines), backend=backend, ctx=ctx, limit=18.0, cwd=cwd)
            meter.envelope(raw)
            meter.row["status"] = "returned"
        obj = json.loads(track_judge.answer_text(raw, "claude"))
        if not isinstance(obj, dict):
            return None
        consensus = str(obj.get("consensus") or "").strip().lower()
        if consensus not in ("high", "medium", "low"):
            return None
        return {
            "consensus": consensus,
            "unresolved_focus": str(obj.get("unresolved_focus") or "").strip()[:300],
            "needs_owner": bool(obj.get("needs_owner", False)),
            "reason": str(obj.get("reason") or "").strip()[:120],
        }
    except Exception:  # noqa: BLE001 - graceful fallback when judge is unavailable
        return None


def _has_council_disagreement(
    record: dict[str, Any],
    r1_ok: dict[str, str],
    *,
    convergence: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return ``(has_disagreement, reason)`` using single-track convergence verdict or generic fallback."""
    if len(r1_ok) < 2:
        return True, f"首轮仅 {len(r1_ok)} 位受邀模型成功返回，触发仲裁补位"
    if isinstance(convergence, dict):
        cons = convergence.get("consensus")
        if cons == "high":
            return False, ""
        if cons in ("low", "medium"):
            focus = str(convergence.get("unresolved_focus") or convergence.get("reason") or "存在未收敛的核心分歧").strip()
            return True, f"模型分歧未收敛：{focus}"
    latest: dict[str, str] = dict(r1_ok)
    debate_texts: list[str] = []
    for m in record.get("messages") or ():
        if isinstance(m, dict) and m.get("role") == "guest" and m.get("stage") == "debate" and m.get("status") == "done":
            k = str(m.get("speaker_key") or "")
            body = str(m.get("body") or "").strip()
            if k and body:
                latest[k] = body
                debate_texts.append(body)
    for e in record.get("entries") or ():
        if isinstance(e, dict) and int(e.get("round") or 1) == 2 and e.get("status") == "done":
            k = str(e.get("key") or "")
            body = str(e.get("body") or "").strip()
            if k and body and body not in debate_texts:
                latest[k] = body
                debate_texts.append(body)

    verdicts: dict[str, str] = {}
    for k, txt in latest.items():
        m = _GENERIC_VERDICT_RE.search(txt)
        if m:
            tok = m.group(1).lower()
            verdicts[k] = {"通过": "pass", "有问题": "issue", "存疑": "uncertain", "支持": "approve", "反对": "reject"}.get(tok, tok)
    if len(set(verdicts.values())) >= 2:
        detail = " vs ".join(f"{k}={v}" for k, v in verdicts.items())
        return True, f"受邀模型结论分歧（{detail}）"

    if debate_texts:
        has_disagree = any(_DISAGREE_RE.search(t) for t in debate_texts)
        all_consensus = all(_CONSENSUS_RE.search(t) and not _DISAGREE_RE.search(t) for t in debate_texts)
        if has_disagree and not all_consensus:
            return True, "交锋环节存在未收敛反驳与分歧"
    return False, ""


def _run_tiebreaker_pass(
    env,
    state: Path,
    topic_id: str,
    topic_title: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    reason: str,
    context_brief: str,
    has_context_file: bool,
    workdir: Path | None,
    on_update,
) -> bool:
    """Try configured ``record['tiebreakers']`` sequentially until the first one responds with a ``stage='tiebreaker'`` bubble."""
    tiebreakers = [t for t in (record.get("tiebreakers") or ()) if isinstance(t, dict) and t.get("key")]
    if not tiebreakers or stop_event.is_set() or record.get("status") == "stopped":
        return False
    council_id = str(record["id"])
    user_prompt = str(record.get("prompt") or "")
    brief_limit = CONTEXT_FILE_CHARS if has_context_file else BRIEF_CHARS

    def _enter_tb(cur: dict[str, Any]):
        if cur.get("status") != "running":
            return False, None
        cur["stage"] = "tiebreaker"
        rnd_val = int(cur.get("current_round") or 2) + 1
        cur["current_round"] = rnd_val
        t_snap = _chatroom_transcript(cur, max_chars=14000)
        if not t_snap:
            chunks = []
            for e in cur.get("entries") or ():
                if isinstance(e, dict) and e.get("status") == "done" and str(e.get("body") or "").strip():
                    chunks.append(f"### {e.get('label') or e.get('key')}（第 {e.get('round', 1)} 轮）\n{str(e.get('body'))[:ENTRY_PROMPT_CHARS]}")
            t_snap = "\n\n".join(chunks)
        return True, (rnd_val, t_snap)

    entered_tb, tb_meta = _mutate_record(state, topic_id, council_id, record, rec_lock, _enter_tb)
    if not entered_tb or not tb_meta:
        return False
    cur_rnd, transcript_snap = tb_meta
    council_shared.notify_sync(on_update)

    sys_tb = (
        "你是本场「多模型讨论室」的【分歧仲裁专家】（严格只读）。"
        "前方受邀模型在核心判定或归因上出现分歧（或有效返回不足）。"
        "请直接聚焦分歧点与原始证据包，给出明确收敛裁决（建议 250–650 字）：\n"
        "1. 明确点出分歧焦点以及你采纳/否决哪一方的依据；\n"
        "2. 如涉及放宽断言或修改测试，必须显式校验「放宽后旧代码/空补丁（NOP）是否会误过」；\n"
        "3. 给出最终推荐结论与关键证据位置。"
    )
    usr_parts = [f"# 当前话题：{topic_title or '未命名话题'}", f"## 触发仲裁原因\n{reason}"]
    if context_brief:
        usr_parts.append(f"## 背景事实与证据包\n{context_brief[:brief_limit]}")
    usr_parts.append(f"## 讨论问题\n{user_prompt}")
    if transcript_snap:
        usr_parts.append(f"## 前序各方发言记录\n{transcript_snap}")
    usr_tb = "\n\n".join(usr_parts)

    base_slot = len(record.get("participants") or ()) + 10
    for idx, tb in enumerate(tiebreakers, start=1):
        if stop_event.is_set() or record.get("status") == "stopped":
            return False
        tb_key = str(tb["key"])
        tb_harness = str(tb.get("harness") or "")
        tb_model = str(tb.get("model") or "")
        tb_label = str(tb.get("label") or tb_key)
        cooling, info = model_health.is_cooling_down(state, tb_harness, tb_model)
        if cooling:
            err_lbl = model_health.error_label(str(info.get("error") or ""))

            def _skip_cool(cur: dict[str, Any]) -> bool:
                if cur.get("status") != "running":
                    return False
                store_mc.append_message(
                    cur,
                    role="guest",
                    speaker_key=tb_key,
                    speaker_label=f"{tb_label}（仲裁）",
                    harness=tb_harness,
                    stage="tiebreaker",
                    rnd=cur_rnd,
                    status="skipped",
                    error=f"冷却中已跳过（{err_lbl}）",
                )
                return True

            if _mutate_record(state, topic_id, council_id, record, rec_lock, _skip_cool)[0]:
                council_shared.notify_sync(on_update)
            continue

        now_start = time.time()

        def _start_tb_msg(cur: dict[str, Any]):
            if cur.get("status") != "running":
                return False, ""
            m = store_mc.append_message(
                cur,
                role="guest",
                speaker_key=tb_key,
                speaker_label=f"{tb_label}（仲裁）",
                harness=tb_harness,
                stage="tiebreaker",
                rnd=cur_rnd,
                status="running",
                now=now_start,
            )
            return True, m["id"]

        ok_tb_msg, mid = _mutate_record(state, topic_id, council_id, record, rec_lock, _start_tb_msg)
        if not ok_tb_msg or not mid:
            return False
        council_shared.notify_sync(on_update)

        t0 = time.monotonic()
        model_t, gw_t, _, _ = _record_timeouts(record, state)
        ok, txt, code, _ = run_council_guest_turn(
            env,
            state,
            council_id,
            base_slot + idx,
            tb,
            sys_tb,
            usr_tb,
            workdir=workdir,
            stop_event=stop_event,
            timeout=model_t,
            gateway_timeout=gw_t,
            stateless_direct=has_context_file,
        )
        secs = round(time.monotonic() - t0, 1)
        now_end = time.time()
        if _is_handed_to_decide(stop_event):
            return False
        if stop_event.is_set() and not ok:
            _commit_guest_result(
                state, topic_id, council_id, record, rec_lock,
                msg_id=mid, msg_fields={"status": "skipped", "ended_at": now_end, "seconds": secs, "error": "已停止"},
            )
            return False
        if ok and txt.strip():
            if _commit_guest_result(
                state, topic_id, council_id, record, rec_lock,
                msg_id=mid, msg_fields={"status": "done", "ended_at": now_end, "seconds": secs, "body": txt.strip(), "error": ""},
            ):
                council_shared.notify_sync(on_update)
            return True
        if _commit_guest_result(
            state, topic_id, council_id, record, rec_lock,
            msg_id=mid, msg_fields={"status": "skipped", "ended_at": now_end, "seconds": secs, "error": council_shared.human_error(code)},
        ):
            council_shared.notify_sync(on_update)
    return False


def _chatroom_step_framing(
    env,
    app,
    state: Path,
    topic_id: str,
    topic_title: str,
    user_prompt: str,
    local_facts: str,
    history_excerpt: str,
    ext_context: str,
    workdir: Path | None,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    on_update,
) -> tuple[dict[str, Any], str] | None:
    """Step 1: frame agenda & facts (skipped when ``context_file``, ``focus_points``, or preset ``skip_framing`` applies)."""
    council_id = str(record["id"])
    has_context_file = bool(ext_context)
    preset_key = str(record.get("preset") or "").strip().lower()
    preset_cfg = store_mc.PRESETS.get(preset_key) or {}
    preset_focus = [str(x).strip() for x in (record.get("focus_points") or ()) if str(x).strip()]

    def _set_framing(cur: dict[str, Any]) -> bool:
        if cur.get("status") != "running":
            return False
        cur["stage"] = "framing"
        if ext_context:
            cur["brief"] = ext_context[:BRIEF_CHARS]
        elif local_facts:
            cur["brief"] = local_facts
        return True

    if not _mutate_record(state, topic_id, council_id, record, rec_lock, _set_framing)[0]:
        return None
    council_shared.notify_sync(on_update)

    short_title = " ".join(user_prompt.splitlines()[0].split())[:28] or "多模型方案讨论"
    if has_context_file:
        agenda = {
            "title": short_title,
            "summary": f"已加载预置证据包（{len(ext_context)} 字符），跳过重复探查，直接进入盲态独立评审。",
            "focus_points": preset_focus,
        }
        return agenda, ext_context
    if preset_cfg.get("skip_framing") or preset_focus:
        why_skip = "快速把关模式，跳过梳理直接进入盲态独立把关。" if preset_cfg.get("skip_framing") else "已提供核心讨论焦点，跳过重复梳理直接进入盲态独立立论。"
        agenda = {"title": short_title, "summary": why_skip, "focus_points": preset_focus}
        return agenda, local_facts

    model_t, _, stage0_t, _ = _record_timeouts(record, state)
    agenda, context_brief = _run_moderator_framing(
        env,
        app,
        state,
        topic_id,
        topic_title,
        local_facts,
        history_excerpt,
        user_prompt,
        workdir,
        stop_event,
        council_id=council_id,
        moderator=record.get("moderator") if isinstance(record.get("moderator"), dict) else None,
        timeout=stage0_t,
        maso_timeout=model_t,
    )
    if stop_event.is_set():
        _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
        return None
    return agenda, context_brief


def _chatroom_step_opening(
    env,
    state: Path,
    topic_id: str,
    topic_title: str,
    user_prompt: str,
    agenda: dict[str, Any],
    context_brief: str,
    has_context_file: bool,
    history_excerpt: str,
    workdir: Path | None,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    on_update,
) -> dict[str, str] | None:
    """Step 2: blind parallel opening statements (with optional role split for ``deep`` preset)."""
    council_id = str(record["id"])
    participants = list(record.get("participants") or ())
    angle = str(record.get("angle") or "balanced")
    preset_key = str(record.get("preset") or "").strip().lower()
    preset_cfg = store_mc.PRESETS.get(preset_key) or {}
    role_split = bool(preset_cfg.get("role_split"))
    mod_label = str((record.get("moderator") or {}).get("label") or "主模型")
    mod_harness = str((record.get("moderator") or {}).get("harness") or "")
    brief_limit = CONTEXT_FILE_CHARS if has_context_file else BRIEF_CHARS

    focus_pts = agenda.get("focus_points") or []
    framing_lines = [f"**议题：{agenda.get('title') or '多模型讨论'}**"]
    if agenda.get("summary"):
        framing_lines.append(str(agenda["summary"]))
    if focus_pts:
        framing_lines.append("**本场核心讨论点：**\n" + "\n".join(f"{i}. {pt}" for i, pt in enumerate(focus_pts, 1)))

    now_open = time.time()

    def _enter_opening(cur: dict[str, Any]):
        if cur.get("status") != "running":
            return False, {}
        cur["agenda"] = agenda
        cur["brief"] = context_brief[:BRIEF_CHARS] if has_context_file else context_brief
        store_mc.append_message(
            cur,
            role="moderator",
            speaker_key="moderator",
            speaker_label=mod_label,
            harness=mod_harness,
            stage="framing",
            rnd=0,
            status="done",
            body="\n\n".join(framing_lines),
            now=now_open,
        )
        cur["stage"] = "opening"
        cur["current_round"] = 1
        mids: dict[str, str] = {}
        for p in participants:
            k = str(p["key"])
            _update_entry(cur, 1, k, status="running", started_at=now_open)
            m = store_mc.append_message(
                cur,
                role="guest",
                speaker_key=k,
                speaker_label=str(p.get("label") or k),
                harness=str(p.get("harness") or ""),
                stage="opening",
                rnd=1,
                status="running",
                now=now_open,
            )
            mids[k] = m["id"]
        return True, mids

    entered_open, open_msg_ids = _mutate_record(state, topic_id, council_id, record, rec_lock, _enter_opening)
    if not entered_open:
        return None
    council_shared.notify_sync(on_update)

    focus_block = ("\n### 主持人拆解的核心讨论焦点\n" + "\n".join(f"{i}. {pt}" for i, pt in enumerate(focus_pts, 1))) if focus_pts else ""
    angle_guide = _ANGLE_INSTRUCTIONS.get(angle, _ANGLE_INSTRUCTIONS["balanced"])
    usr_open_parts = [f"# 当前话题：{topic_title or '未命名话题'}"]
    if context_brief:
        usr_open_parts.append(f"## 主持人提供的背景事实包\n{context_brief[:brief_limit]}")
    if history_excerpt:
        usr_open_parts.append(f"## 话题已有对话上下文\n{history_excerpt[:8000]}")
    usr_open_parts.append(f"## 主人提出的问题\n{user_prompt}{focus_block}")
    usr_open = "\n\n".join(usr_open_parts)

    r1_ok: dict[str, str] = {}
    slot_map = {str(p["key"]): idx for idx, p in enumerate(participants, 1)}

    def _one_open(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
        k = str(part["key"])
        slot = slot_map.get(k, 1)
        role_note = _DEEP_ROLE_INSTRUCTIONS[(slot - 1) % len(_DEEP_ROLE_INSTRUCTIONS)] if role_split else angle_guide
        sys_open = (
            "你正受邀参加一场主持人控场的「多模型讨论聊天室」（第 1 步：盲态独立立论）。"
            "在此环节你看得到主持人的议题拆解，但看不到其他受邀模型的观点，请独立给出你最真实、犀利、有依据的判断。\n"
            f"{role_note}\n"
            "发言风格要求：像在技术讨论室里发言一样清晰紧凑（建议 220–550 字），按焦点逐点亮明推荐结论与具体方案，"
            "并在末尾用一句话说明「什么关键事实或条件变化会让你改变这个建议」，拒绝空泛套话。"
        )
        t0 = time.monotonic()
        model_t, gw_t, _, _ = _record_timeouts(record, state)
        ok, txt, code, new_sid = run_council_guest_turn(
            env,
            state,
            council_id,
            slot,
            part,
            sys_open,
            usr_open,
            workdir=workdir,
            stop_event=stop_event,
            timeout=model_t,
            gateway_timeout=gw_t,
            stateless_direct=has_context_file,
        )
        return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

    with ThreadPoolExecutor(max_workers=min(4, len(participants))) as pool:
        futs = {pool.submit(_one_open, p): str(p["key"]) for p in participants}
        for fut in as_completed(futs):
            try:
                k, ok, txt, code, new_sid, secs = fut.result()
            except Exception as exc:  # noqa: BLE001
                k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                env.runtime.log(f"chatroom opening participant failed: {type(exc).__name__}")
            now_done = time.time()
            if _is_handed_to_decide(stop_event):
                continue
            mid = open_msg_ids.get(k, "")
            sess_payload = None
            if new_sid:
                part_meta = next((p for p in participants if str(p["key"]) == k), {})
                sess_payload = {
                    "harness": str(part_meta.get("harness") or ""),
                    "model": str(part_meta.get("model") or ""),
                    "session_id": new_sid,
                }
            if stop_event.is_set() and not ok:
                efields = {"status": "skipped", "ended_at": now_done, "seconds": secs, "error": "已停止"}
                mfields = dict(efields)
            elif ok:
                r1_ok[k] = txt
                efields = {"status": "done", "ended_at": now_done, "seconds": secs, "body": txt, "error": ""}
                mfields = dict(efields)
            else:
                err_h = council_shared.human_error(code)
                efields = {"status": "failed", "ended_at": now_done, "seconds": secs, "error": err_h}
                mfields = dict(efields)
            if _commit_guest_result(
                state, topic_id, council_id, record, rec_lock,
                guest_key=k, guest_session=sess_payload, entry_round=1, entry_fields=efields,
                msg_id=mid, msg_fields=mfields,
            ):
                council_shared.notify_sync(on_update)

    if stop_event.is_set():
        _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
        return None
    return r1_ok


def _chatroom_step_debate(
    env,
    state: Path,
    topic_id: str,
    r1_ok: dict[str, str],
    early_owner_note: str,
    unresolved_focus: str,
    has_context_file: bool,
    workdir: Path | None,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    on_update,
) -> dict[str, str]:
    """Step 3: short-bubble cross-debate (optionally focused on ``unresolved_focus``); returns round-2 replies."""
    council_id = str(record["id"])
    participants = list(record.get("participants") or ())
    peer_labels = [str(p.get("label") or p["key"]) for p in participants]
    mod_label = str((record.get("moderator") or {}).get("label") or "主模型")
    mod_harness = str((record.get("moderator") or {}).get("harness") or "")
    preset_key = str(record.get("preset") or "").strip().lower()
    slot_map = {str(p["key"]): idx for idx, p in enumerate(participants, 1)}
    now_deb = time.time()

    mod_intro = (
        f"各方首轮立论已完成，核心分歧聚焦在：**{unresolved_focus}**。下面进入定向短气泡交锋：请直击该争点与彼此盲点（首行可用 `[回应: 模型名]` 点名回应）。"
        if unresolved_focus
        else "各方首轮独立立论已完成。下面进入短气泡交锋：请直击彼此方案的分歧、盲点或可吸收之处（首行可用 `[回应: 模型名]` 点名回应）。"
    )

    def _enter_debate(cur: dict[str, Any]):
        if cur.get("status") != "running":
            return False, None
        cur["stage"] = "debate"
        cur["current_round"] = 2
        store_mc.append_message(
            cur,
            role="moderator",
            speaker_key="moderator",
            speaker_label=mod_label,
            harness=mod_harness,
            stage="debate",
            rnd=2,
            status="done",
            body=mod_intro,
            now=now_deb,
        )
        s_snap = dict(cur.get("guest_sessions") or {})
        t_snap = _chatroom_transcript(cur)
        mids: dict[str, str] = {}
        for p in participants:
            k = str(p["key"])
            if k in r1_ok:
                _update_entry(cur, 2, k, status="running", started_at=now_deb)
                m = store_mc.append_message(
                    cur,
                    role="guest",
                    speaker_key=k,
                    speaker_label=str(p.get("label") or k),
                    harness=str(p.get("harness") or ""),
                    stage="debate",
                    rnd=2,
                    status="running",
                    now=now_deb,
                )
                mids[k] = m["id"]
            else:
                _update_entry(cur, 2, k, status="skipped", ended_at=now_deb, error="首轮未返回，跳过交锋")
        return True, (s_snap, t_snap, mids)

    entered_deb, deb_meta = _mutate_record(state, topic_id, council_id, record, rec_lock, _enter_debate)
    if not entered_deb or not deb_meta:
        return {}
    sessions_snap, transcript_snap, deb_msg_ids = deb_meta
    council_shared.notify_sync(on_update)

    focus_line = f"\n重点围绕分歧焦点交锋：{unresolved_focus}\n" if unresolved_focus else "\n"
    deep_line = "4. 在吸收彼此合理意见的基础上，给出一版修订后可直接落地的合成方案。" if preset_key == "deep" else ""
    sys_deb = (
        "你正处于「多模型讨论聊天室」的第 2 步：短气泡交叉交锋。"
        "你刚才已经给出了自己的首轮立论，现在看到了其他同行模型的首轮立论。"
        f"请用群聊短气泡风格（控制在 150–400 字，严禁重复已知背景）：{focus_line}"
        "1. 在首行用 `[回应: 模型名]` 标出你最主要回应或反驳的对象；\n"
        "2. 直接指出对方哪个假设/设计有坑，或者对方哪一点值得吸收修正你自己的方案；\n"
        "3. 给出收敛后的关键取舍建议。"
        + (f"\n{deep_line}" if deep_line else "")
    )

    r2_ok: dict[str, str] = {}

    def _one_debate(part: dict[str, str]) -> tuple[str, bool, str, str, str, float]:
        k = str(part["key"])
        t0 = time.monotonic()
        others = [
            f"### {o['label']} 的首轮立论\n{r1_ok[str(o['key'])][:ENTRY_PROMPT_CHARS]}"
            for o in participants
            if str(o["key"]) != k and str(o["key"]) in r1_ok
        ]
        focus_section = f"\n\n## 本轮聚焦的核心分歧\n{unresolved_focus}" if unresolved_focus else ""
        usr_deb = "## 其他受邀模型的首轮立论\n" + "\n\n".join(others) + focus_section + early_owner_note
        prev = str((sessions_snap.get(k) or {}).get("session_id") or "")
        model_t, gw_t, _, _ = _record_timeouts(record, state)
        ok, txt, code, new_sid = run_council_guest_turn(
            env,
            state,
            council_id,
            slot_map.get(k, 1),
            part,
            sys_deb,
            usr_deb,
            prev_sid=prev,
            transcript_fallback=transcript_snap,
            workdir=workdir,
            stop_event=stop_event,
            timeout=model_t,
            gateway_timeout=gw_t,
            stateless_direct=has_context_file,
        )
        return k, ok, txt, code, new_sid, round(time.monotonic() - t0, 1)

    deb_parts = [p for p in participants if str(p["key"]) in r1_ok]
    with ThreadPoolExecutor(max_workers=min(4, len(deb_parts))) as pool:
        futs = {pool.submit(_one_debate, p): str(p["key"]) for p in deb_parts}
        for fut in as_completed(futs):
            try:
                k, ok, txt, code, new_sid, secs = fut.result()
            except Exception as exc:  # noqa: BLE001
                k, ok, txt, code, new_sid, secs = futs[fut], False, "", "error", "", 0.0
                env.runtime.log(f"chatroom debate participant failed: {type(exc).__name__}")
            now_done = time.time()
            if _is_handed_to_decide(stop_event):
                continue
            mid = deb_msg_ids.get(k, "")
            sess_payload = None
            if new_sid:
                part_meta = next((p for p in participants if str(p["key"]) == k), {})
                sess_payload = {
                    "harness": str(part_meta.get("harness") or ""),
                    "model": str(part_meta.get("model") or ""),
                    "session_id": new_sid,
                }
            if stop_event.is_set() and not ok:
                efields = {"status": "skipped", "ended_at": now_done, "seconds": secs, "error": "已停止"}
                mfields = dict(efields)
            elif ok:
                my_lbl = next((str(p["label"]) for p in participants if str(p["key"]) == k), "")
                other_lbls = [lbl for lbl in peer_labels if lbl != my_lbl]
                rep_to, cleaned = _parse_reply_to(txt, other_lbls)
                r2_ok[k] = cleaned
                efields = {"status": "done", "ended_at": now_done, "seconds": secs, "body": cleaned, "error": ""}
                mfields = {"status": "done", "ended_at": now_done, "seconds": secs, "body": cleaned, "reply_to": rep_to, "error": ""}
            else:
                err_h = council_shared.human_error(code)
                efields = {"status": "failed", "ended_at": now_done, "seconds": secs, "error": err_h}
                mfields = dict(efields)
            if _commit_guest_result(
                state, topic_id, council_id, record, rec_lock,
                guest_key=k, guest_session=sess_payload, entry_round=2, entry_fields=efields,
                msg_id=mid, msg_fields=mfields,
            ):
                council_shared.notify_sync(on_update)
    return r2_ok


def _chatroom_step_conclude(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    owner: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    stop_event: threading.Event,
    convergence: dict[str, Any] | None,
    on_update,
) -> None:
    """Step 4/5: resolve three-state ``decide_policy`` (always|on_consensus|never) and either synthesize or pause."""
    council_id = str(record["id"])
    mod_label = str((record.get("moderator") or {}).get("label") or "主模型")
    mod_harness = str((record.get("moderator") or {}).get("harness") or "")
    policy = store_mc.resolve_decide_policy(
        decide_policy=str(record.get("decide_policy") or ""),
        auto_decide=record.get("auto_decide") if isinstance(record.get("auto_decide"), bool) else None,
        preset=str(record.get("preset") or ""),
        mode=str(record.get("mode") or "chatroom"),
    )
    cons = str((convergence or {}).get("consensus") or "")
    needs_owner = bool((convergence or {}).get("needs_owner", False))
    focus = str((convergence or {}).get("unresolved_focus") or "").strip()
    reason = str((convergence or {}).get("reason") or "").strip()

    should_auto = False
    conclude_note = ""
    if policy == "always":
        should_auto = True
        conclude_note = "已按快速把关/自动收口策略完成讨论，正在由主模型直接汇总最终结论。"
    elif policy == "on_consensus":
        if needs_owner:
            should_auto = False
        elif cons == "high":
            should_auto = True
            conclude_note = f"各方已达成高度共识{f'（{reason}）' if reason else ''}，自动进入主模型收敛定稿。"
        elif convergence is not None:
            should_auto = True
            conclude_note = (
                f"讨论轮次已满，核心争议属于工程权衡（{focus or reason or '见上方交锋'}），"
                "正由主模型强行收敛输出推荐方案与风险保留项。"
            )
        else:
            # When judge is unavailable under on_consensus, stay safe and let the owner decide.
            should_auto = False

    if should_auto:
        if conclude_note:
            def _post_note(cur: dict[str, Any]) -> bool:
                if cur.get("status") != "running":
                    return False
                store_mc.append_message(
                    cur,
                    role="moderator",
                    speaker_key="moderator",
                    speaker_label=mod_label,
                    harness=mod_harness,
                    stage="synthesizing",
                    rnd=cur.get("current_round") or 1,
                    status="done",
                    body=conclude_note,
                )
                return True

            if _mutate_record(state, topic_id, council_id, record, rec_lock, _post_note)[0]:
                council_shared.notify_sync(on_update)
        _enqueue_council_synthesis(env, app, state, chat, topic_id, owner, record, rec_lock, stop_event, on_update)
        return

    wait_body = (
        f"讨论存在需你拍板的核心分歧：**{focus}**。请直接插话表态，或点击「请主模型决断」由我输出最终方案。"
        if (needs_owner and focus)
        else "首轮立论与交叉交锋已完成。你可以在下方直接插话追问（可指定某位模型回应），或点击「请主模型决断」由我输出最终定稿方案。"
    )

    def _enter_awaiting(cur: dict[str, Any]) -> bool:
        if cur.get("status") != "running":
            return False
        cur["status"] = "awaiting_owner"
        cur["stage"] = "awaiting_owner"
        cur["owner_only_decision"] = bool(policy == "never" or needs_owner)
        store_mc.append_message(
            cur,
            role="moderator",
            speaker_key="moderator",
            speaker_label=mod_label,
            harness=mod_harness,
            stage="awaiting_owner",
            rnd=cur.get("current_round") or 2,
            status="done",
            body=wait_body,
        )
        return True

    if _mutate_record(state, topic_id, council_id, record, rec_lock, _enter_awaiting)[0]:
        council_shared.notify_sync(on_update)


def _run_chatroom_council_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> None:
    """Moderated preset-driven chatroom orchestration: framing -> blind opening -> dynamic debate -> conclude/await."""
    council_id = str(record["id"])
    rec_lock = threading.Lock()
    try:
        council_shared.check_redaction(state, topic_id, "多模型讨论聊天室")
        last_said: dict[str, Any] = {}
        hpath = state / "topics" / str(topic_id) / "history.jsonl"
        if hpath.is_file():
            for hline in history_lines(hpath):
                try:
                    hrow = json.loads(hline)
                except ValueError:
                    continue
                if isinstance(hrow, dict) and hrow.get("role") in ("user", "assistant") and str(hrow.get("content") or "").strip():
                    last_said = hrow
        own_last = (last_said.get("role") == "user" and bool(record.get("message_id"))
                    and last_said.get("message_id") == record.get("message_id"))
        history_excerpt = council_shared.topic_history_excerpt(state, topic_id, exclude_last_user=own_last)
        user_prompt = str(record.get("prompt") or "")
        mod_label = str((record.get("moderator") or {}).get("label") or "主模型")
        mod_harness = str((record.get("moderator") or {}).get("harness") or "")

        local_facts = council_shared.local_topic_facts(state, topic_id)
        handoff_ctx = str(record.get("handoff_context") or "").strip()
        if handoff_ctx:
            local_facts = f"{local_facts}\n\n{handoff_ctx}".strip() if local_facts else handoff_ctx
        ext_context = _read_context_file(
            str(record.get("context_file") or ""),
            workdir=workdir,
            allowed_roots=(state / "topics" / str(topic_id),),
        )
        has_context_file = bool(ext_context)

        # Step 1: Framing
        framed = _chatroom_step_framing(
            env, app, state, topic_id, topic_title, user_prompt, local_facts, history_excerpt,
            ext_context, workdir, record, rec_lock, stop_event, on_update,
        )
        if framed is None:
            return
        agenda, context_brief = framed

        # Step 2: Blind parallel opening
        r1_ok = _chatroom_step_opening(
            env, state, topic_id, topic_title, user_prompt, agenda, context_brief, has_context_file,
            history_excerpt, workdir, record, rec_lock, stop_event, on_update,
        )
        if r1_ok is None:
            return

        if not r1_ok:
            tb_rescued = False
            if record.get("tiebreakers") and not stop_event.is_set():
                tb_rescued = _run_tiebreaker_pass(
                    env, state, topic_id, topic_title, record, rec_lock, stop_event,
                    "首轮受邀模型均未返回，启用仲裁模型兜底", context_brief, has_context_file, workdir, on_update,
                )
            if not tb_rescued:
                def _fail_r1(cur: dict[str, Any]) -> bool:
                    if cur.get("status") != "running":
                        return False
                    now_f = time.time()
                    cur["status"] = "failed"
                    cur["stage"] = "failed"
                    cur["error"] = "受邀模型均未能返回结果，请检查模型健康状态后重试"
                    cur["ended_at"] = now_f
                    cur["updated_at"] = now_f
                    return True

                if _mutate_record(state, topic_id, council_id, record, rec_lock, _fail_r1)[0]:
                    council_shared.notify_sync(on_update)
                return

        # Step 3: Dynamic convergence check & optional focused short-bubble cross-debate
        queued_early = _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)
        if record.get("status") != "running" or stop_event.is_set():
            if stop_event.is_set() or record.get("status") == "stopped":
                _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
            return

        convergence: dict[str, Any] | None = None
        if int(record.get("rounds") or 1) >= 2 and len(r1_ok) >= 2:
            convergence = _judge_council_convergence(env, record, r1_ok, workdir, after_debate=False)
            if convergence and convergence.get("consensus") == "high" and not queued_early:
                why_cons = str(convergence.get("reason") or "各方核心结论一致")

                def _skip_debate_entries(cur: dict[str, Any]) -> bool:
                    if cur.get("status") != "running":
                        return False
                    now_sk = time.time()
                    for e in cur.get("entries") or ():
                        if isinstance(e, dict) and int(e.get("round") or 1) == 2 and e.get("status") == "pending":
                            e["status"] = "skipped"
                            e["ended_at"] = now_sk
                            e["error"] = "首轮已高共识，跳过交锋"
                    store_mc.append_message(
                        cur,
                        role="moderator",
                        speaker_key="moderator",
                        speaker_label=mod_label,
                        harness=mod_harness,
                        stage="opening",
                        rnd=1,
                        status="done",
                        body=f"首轮立论各方已达成高度共识（{why_cons}），跳过冗余交锋轮。",
                        now=now_sk,
                    )
                    return True

                if _mutate_record(state, topic_id, council_id, record, rec_lock, _skip_debate_entries)[0]:
                    council_shared.notify_sync(on_update)
            else:
                broadcast_early = [it for it in queued_early if not (it.get("target_keys") or ())]
                queued_early = [it for it in queued_early if (it.get("target_keys") or ())]
                early_owner_note = ""
                if broadcast_early:
                    early_owner_note = "\n\n## 主人刚刚补充的插话（请一并回应）\n" + "\n".join(
                        str(it.get("text") or "") for it in broadcast_early if str(it.get("text") or "").strip()
                    )
                unresolved_focus = str((convergence or {}).get("unresolved_focus") or "").strip()
                r2_ok = _chatroom_step_debate(
                    env, state, topic_id, r1_ok, early_owner_note, unresolved_focus,
                    has_context_file, workdir, record, rec_lock, stop_event, on_update,
                )
                if len(r2_ok) >= 2 and not stop_event.is_set() and record.get("status") == "running":
                    convergence = _judge_council_convergence(env, record, r2_ok, workdir, after_debate=True) or convergence

        # Step 3.5: Optional tiebreaker arbitration on disagreement or single-model Round 1 survival
        if r1_ok and record.get("tiebreakers") and not stop_event.is_set() and record.get("status") == "running":
            disagreed, dis_reason = _has_council_disagreement(record, r1_ok, convergence=convergence)
            if disagreed:
                _run_tiebreaker_pass(
                    env, state, topic_id, topic_title, record, rec_lock, stop_event,
                    dis_reason, context_brief, has_context_file, workdir, on_update,
                )

        # Drain any owner interjections that arrived during opening or debate
        pending_owner = queued_early + _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)
        while pending_owner and not stop_event.is_set() and record.get("status") == "running":
            _run_guest_interjection_pass(
                env, state, topic_id, topic_title, record, rec_lock, stop_event, pending_owner, workdir, on_update
            )
            pending_owner = _sync_disk_owner_queue(state, topic_id, council_id, record, rec_lock)

        if stop_event.is_set() or record.get("status") == "stopped":
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
            return

        if record.get("status") != "running":
            return

        # Step 4 / Step 5: Resolve three-state decide_policy (always / on_consensus / never)
        _chatroom_step_conclude(
            env, app, state, chat, topic_id, owner, record, rec_lock, stop_event, convergence, on_update,
        )
    except Exception as exc:  # noqa: BLE001
        err_name = type(exc).__name__
        env.runtime.log(f"chatroom council {council_id} failed: {err_name}")

        def _mark_failed(cur: dict[str, Any]) -> bool:
            if cur.get("status") != "running":
                return False
            now_f = time.time()
            cur["status"] = "failed"
            cur["stage"] = "failed"
            cur["error"] = f"讨论室执行出错：{err_name}"
            cur["ended_at"] = now_f
            cur["updated_at"] = now_f
            return True

        if _mutate_record(state, topic_id, council_id, record, rec_lock, _mark_failed)[0]:
            council_shared.notify_sync(on_update)
    finally:
        with _LOCK:
            if _STOP_EVENTS.get(council_id) is stop_event:
                _STOP_EVENTS.pop(council_id, None)


def _mark_council_stopped(
    state: Path,
    topic_id: str,
    record: dict[str, Any],
    rec_lock: threading.Lock,
    on_update,
    *,
    stop_event: threading.Event | None = None,
) -> None:
    if _is_handed_to_decide(stop_event):
        return
    council_id = str(record["id"])
    now = time.time()

    def _apply_stop(cur: dict[str, Any]) -> bool:
        if cur.get("status") in ("synthesizing", "done", "stopped", "failed"):
            return False
        for e in cur.get("entries") or ():
            if e.get("status") in ("pending", "running"):
                e["status"] = "skipped"
                e["error"] = "已停止"
                e["ended_at"] = now
        for m in cur.get("messages") or ():
            if isinstance(m, dict) and m.get("status") in ("pending", "running"):
                m["status"] = "skipped"
                m["error"] = "已停止"
                m["ended_at"] = now
        cur["status"] = "stopped"
        cur["stage"] = "stopped"
        cur["ended_at"] = now
        cur["updated_at"] = now
        return True

    if _mutate_record(state, topic_id, council_id, record, rec_lock, _apply_stop)[0]:
        council_shared.notify_sync(on_update)


def _run_council_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> None:
    try:
        if record.get("mode") == "chatroom":
            _run_chatroom_council_bg(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, on_update)
            return
        _run_classic_council_bg(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, on_update)
    finally:
        _release_project_council_ends(state, topic_id)


def _run_classic_council_bg(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    topic_title: str,
    workdir: Path | None,
    owner: str,
    record: dict[str, Any],
    stop_event: threading.Event,
    on_update,
) -> None:
    council_id = str(record["id"])
    rec_lock = threading.Lock()
    try:
        council_shared.check_redaction(state, topic_id, "多模型讨论")
        # start_council appended this question to the history just before starting this thread, and the prompt carries it
        # on its own: leave it out of the excerpt, but only when the last said line is that very message (a line that came
        # in after it is never dropped).
        last_said: dict[str, Any] = {}
        hpath = state / "topics" / str(topic_id) / "history.jsonl"
        if hpath.is_file():
            for hline in history_lines(hpath):
                try:
                    hrow = json.loads(hline)
                except ValueError:
                    continue
                if isinstance(hrow, dict) and hrow.get("role") in ("user", "assistant") and str(hrow.get("content") or "").strip():
                    last_said = hrow
        own_last = (last_said.get("role") == "user" and bool(record.get("message_id"))
                    and last_said.get("message_id") == record.get("message_id"))
        history_excerpt = council_shared.topic_history_excerpt(state, topic_id, exclude_last_user=own_last)
        user_prompt = str(record.get("prompt") or "")
        angle = str(record.get("angle") or "balanced")
        participants = list(record.get("participants") or ())

        # Stage 0: gather deterministic topic/project facts + optional read-only main-model codebase brief
        local_facts = council_shared.local_topic_facts(state, topic_id)
        handoff_ctx = str(record.get("handoff_context") or "").strip()
        if handoff_ctx:
            local_facts = f"{local_facts}\n\n{handoff_ctx}".strip() if local_facts else handoff_ctx
        ext_context = _read_context_file(
            str(record.get("context_file") or ""),
            workdir=workdir,
            allowed_roots=(state / "topics" / str(topic_id),),
        )
        has_context_file = bool(ext_context)
        brief_limit = CONTEXT_FILE_CHARS if has_context_file else BRIEF_CHARS
        context_brief = ext_context if has_context_file else local_facts
        if has_context_file:
            with rec_lock:
                record["brief"] = ext_context[:BRIEF_CHARS]
                store_mc.save_council(state, topic_id, record)
            council_shared.notify_sync(on_update)
        elif workdir is not None and workdir.is_dir() and not stop_event.is_set():
            with rec_lock:
                record["stage"] = "briefing"
                if local_facts:
                    record["brief"] = local_facts
                for p in participants:
                    _update_entry(record, 1, str(p["key"]), status="pending", started_at=None)
                store_mc.save_council(state, topic_id, record)
            council_shared.notify_sync(on_update)
            _, _, stage0_t, _ = _record_timeouts(record, state)
            context_brief = _run_stage0_explorer(
                env, app, state, topic_id, topic_title, local_facts, history_excerpt, user_prompt, workdir, stop_event,
                timeout=stage0_t,
            )
            now_r1 = time.time()
            with rec_lock:
                record["brief"] = context_brief
                if not stop_event.is_set():
                    record["stage"] = "round_1"
                    for p in participants:
                        _update_entry(record, 1, str(p["key"]), status="running", started_at=now_r1)
                store_mc.save_council(state, topic_id, record)
            council_shared.notify_sync(on_update)
        elif local_facts:
            with rec_lock:
                record["brief"] = local_facts
                store_mc.save_council(state, topic_id, record)
            council_shared.notify_sync(on_update)

        # Round 1: independent review in parallel
        sys1, usr1 = _round1_prompts(topic_title, history_excerpt, user_prompt, angle, context_brief, brief_limit=brief_limit)
        r1_tasks = [(p, sys1, usr1) for p in participants]
        r1_ok = _run_round(env, state, topic_id, record, rec_lock, stop_event, 1, r1_tasks, workdir, on_update)

        if stop_event.is_set():
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
            return

        # Round 2: cross-critique if requested and >= 2 models succeeded in Round 1
        if int(record.get("rounds") or 1) >= 2:
            if len(r1_ok) >= 2:
                now = time.time()
                with rec_lock:
                    record["stage"] = "round_2"
                    record["current_round"] = 2
                    for p in participants:
                        k = str(p["key"])
                        if k in r1_ok:
                            _update_entry(record, 2, k, status="running", started_at=now)
                        else:
                            _update_entry(record, 2, k, status="skipped", ended_at=now, error="第 1 轮未返回，已跳过")
                    store_mc.save_council(state, topic_id, record)
                council_shared.notify_sync(on_update)

                r2_tasks: list[tuple[dict[str, str], str, str]] = []
                for p in participants:
                    k = str(p["key"])
                    if k not in r1_ok:
                        continue
                    others = [(str(o["label"]), r1_ok[str(o["key"])]) for o in participants if str(o["key"]) != k and str(o["key"]) in r1_ok]
                    sys2, usr2 = _round2_prompts(
                        topic_title, history_excerpt, user_prompt, str(p["label"]), r1_ok[k], others, context_brief,
                        brief_limit=12000 if has_context_file else 3500,
                    )
                    r2_tasks.append((p, sys2, usr2))
                _run_round(env, state, topic_id, record, rec_lock, stop_event, 2, r2_tasks, workdir, on_update)
            else:
                now = time.time()
                with rec_lock:
                    for p in participants:
                        _update_entry(record, 2, str(p["key"]), status="skipped", ended_at=now, error="有效模型不足 2 位，跳过互评")
                    store_mc.save_council(state, topic_id, record)
                council_shared.notify_sync(on_update)

        if stop_event.is_set():
            _mark_council_stopped(state, topic_id, record, rec_lock, on_update, stop_event=stop_event)
            return

        if not r1_ok:
            tb_rescued = False
            if record.get("tiebreakers") and not stop_event.is_set():
                tb_rescued = _run_tiebreaker_pass(
                    env, state, topic_id, topic_title, record, rec_lock, stop_event,
                    "第 1 轮受邀模型均未返回，启用仲裁模型兜底", context_brief, has_context_file, workdir, on_update,
                )
            if not tb_rescued:
                with rec_lock:
                    record["status"] = "failed"
                    record["stage"] = "failed"
                    record["error"] = "受邀模型均未能返回结果，请检查模型健康状态后重试"
                    record["ended_at"] = time.time()
                    record["updated_at"] = record["ended_at"]
                    store_mc.save_council(state, topic_id, record)
                council_shared.notify_sync(on_update)
                return
        elif record.get("tiebreakers") and not stop_event.is_set():
            disagreed, dis_reason = _has_council_disagreement(record, r1_ok)
            if disagreed:
                _run_tiebreaker_pass(
                    env, state, topic_id, topic_title, record, rec_lock, stop_event,
                    dis_reason, context_brief, has_context_file, workdir, on_update,
                )

        # Stage 3: hand synthesis to the current topic's native main model
        _enqueue_council_synthesis(env, app, state, chat, topic_id, owner, record, rec_lock, stop_event, on_update)
    except Exception as exc:  # noqa: BLE001 - isolate background failures
        err_name = type(exc).__name__
        env.runtime.log(f"model council {council_id} failed: {err_name}")

        def _mark_classic_failed(cur: dict[str, Any]) -> bool:
            if cur.get("status") != "running":
                return False
            now_f = time.time()
            cur["status"] = "failed"
            cur["stage"] = "failed"
            cur["error"] = f"讨论执行出错：{err_name}"
            cur["ended_at"] = now_f
            cur["updated_at"] = now_f
            return True

        if _mutate_record(state, topic_id, council_id, record, rec_lock, _mark_classic_failed)[0]:
            council_shared.notify_sync(on_update)
    finally:
        with _LOCK:
            if _STOP_EVENTS.get(council_id) is stop_event:
                _STOP_EVENTS.pop(council_id, None)


def _resolve_catalog_entry(catalog: dict[str, dict[str, Any]], key: str) -> tuple[str, dict[str, Any] | None]:
    """Look up ``key`` in ``catalog``, handling common short aliases like ``agy:gemini-4-carbon``."""
    entry = catalog.get(key)
    if entry is not None:
        return key, entry
    aliases = {
        "agy:gemini-4-carbon": ("agy:gemini-4-carbon-low", "agy:gemini-4-carbon-medium"),
        "agy:gemini-4-neon": ("agy:gemini-4-neon-low", "agy:gemini-4-neon-medium"),
    }
    for alt in aliases.get(key, ()):
        if alt in catalog:
            return alt, catalog[alt]
    return key, None


def _model_family(key: str, entry: dict[str, Any]) -> str:
    """Group models by provider family so auto-selection prefers diverse perspectives."""
    text = f"{key} {entry.get('model') or ''} {entry.get('display_name') or ''} {entry.get('label') or ''}".lower()
    if "claude" in text:
        return "claude"
    if "gemini" in text:
        return "gemini"
    if "deepseek" in text:
        return "deepseek"
    if "seed" in text or "doubao" in text:
        return "seed"
    if "gpt" in text or "codex" in text or "o1" in text or "o3" in text or "o4" in text:
        return "openai"
    return str(harness_of(key, entry) or key.partition(":")[0] or "other").lower()


def model_family_of(key: str, entry: dict[str, Any] | None = None) -> str:
    """Public helper returning the normalized model vendor of a catalog key/entry via ``core/model_names.vendor_of``.

    Strips the ``<harness>:`` prefix and avoids Harness display titles so the same Ark/provider model routed through
    different Harnesses (e.g. ``claude:ark/doubao-*`` vs ``codex:ark/doubao-*``) maps to the same vendor.
    """
    ent = entry if isinstance(entry, dict) else {}
    h = harness_of(str(key or ""), ent)
    mid = str(ent.get("model") or str(key or "").partition(":")[2] or "").strip()
    label = str(ent.get("display_name") or ent.get("label") or "").strip()
    # Avoid harness prefix words inside menu labels like "Claude · ..." overriding the real model vendor.
    if "·" in label:
        label = label.split("·")[-1].strip()
    return str(model_names.vendor_of(h, mid, label) or "").strip().lower()


def pick_healthy_models(
    state: Path,
    catalog: dict[str, dict[str, Any]],
    *,
    exclude_key: str = "",
    exclude_families: Iterable[str] = (),
    strict_family: bool = False,
    max_count: int = 3,
) -> list[str]:
    """Pick up to ``max_count`` healthy, diverse models from ``catalog`` for council or independent review.

    When ``exclude_families`` is empty and ``strict_family`` is False (all ordinary council callers), preserves the exact
    historical selection order and ``_model_family`` grouping. When ``exclude_families`` or ``strict_family`` is passed,
    classifies vendors via ``model_family_of`` (``core/model_names.vendor_of``) so cross-harness aliases of the same
    underlying vendor model are not mistaken for distinct vendors.
    """
    if not catalog or max_count <= 0:
        return []
    limit = min(int(max_count), store_mc.MAX_PARTICIPANTS)
    excluded_fams = {str(f).strip().lower() for f in (exclude_families or ()) if str(f).strip()}
    use_vendor_filter = bool(excluded_fams or strict_family)
    picked: list[str] = []
    seen_families: set[str] = set()

    def _healthy(k: str, ent: dict[str, Any]) -> bool:
        h = harness_of(k, ent)
        mid = str(ent.get("model") or k.partition(":")[2])
        return not model_health.is_cooling_down(state, h, mid)[0]

    def _fam(k: str, ent: dict[str, Any]) -> str:
        return model_family_of(k, ent) if use_vendor_filter else _model_family(k, ent)

    # Pass 1: healthy models from distinct families, avoiding duplicating the topic host or excluded families
    for key, entry in catalog.items():
        if len(picked) >= limit:
            break
        if key == exclude_key or not _healthy(key, entry):
            continue
        fam = _fam(key, entry)
        if fam in excluded_fams or fam in seen_families:
            continue
        picked.append(key)
        seen_families.add(fam)

    # Pass 2: fill up to limit with any other healthy models
    if len(picked) < min(2, limit):
        if not use_vendor_filter:
            # Exact legacy order for ordinary councils (including host or same family when needed)
            for key, entry in catalog.items():
                if len(picked) >= limit:
                    break
                if key in picked or not _healthy(key, entry):
                    continue
                picked.append(key)
        else:
            author_mid = str(exclude_key.partition(":")[2] or "").strip().lower() if exclude_key else ""
            # Prefer a different underlying model id, then a different catalog key, then fallback.
            for tier in (0, 1, 2):
                for key, entry in catalog.items():
                    if len(picked) >= limit:
                        break
                    if key in picked or not _healthy(key, entry):
                        continue
                    if strict_family and _fam(key, entry) in excluded_fams:
                        continue
                    cand_mid = str(entry.get("model") or key.partition(":")[2] or "").strip().lower()
                    if tier == 0 and (key == exclude_key or (author_mid and cand_mid == author_mid)):
                        continue
                    if tier == 1 and key == exclude_key:
                        continue
                    picked.append(key)

    return picked


def start_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    op_id: str,
    payload: dict[str, Any],
    *,
    topic_title: str = "",
    workdir: Path | None = None,
    message_id_override: str = "",
    council_id_override: str = "",
    tolerate_unavailable: bool = False,
    skip_history_user: bool | None = None,
    default_preset: str = "",
    on_update=None,
) -> str:
    """Validate and start a multi-model council inside ``topic_id``; returns user-facing receipt message."""
    from covey.app.launch_models import available_models
    from covey.app.web_launch import base_app
    from covey.core.menu_choice import tiers

    text = str(payload.get("text") or payload.get("prompt") or "").strip()
    if not text:
        raise ValueError("请先写清楚要大家讨论的问题")
    if len(text) > 20000:
        raise ValueError("话太长（超过 20000 字）")
    council_shared.check_redaction(state, topic_id, "多模型讨论")

    saved_defaults = butler_settings.load(state).council

    raw_models = payload.get("models")
    explicit_auto = False
    explicit_keys: list[str] = []
    if isinstance(raw_models, list):
        tokens = [str(m or "").strip() for m in raw_models if isinstance(m, str) and str(m).strip()]
        if tokens and all(t.lower() == "auto" for t in tokens):
            explicit_auto = True
        else:
            explicit_keys = list(dict.fromkeys(t for t in tokens if t.lower() != "auto"))
    elif raw_models is not None:
        raw_str = str(raw_models).strip().lower()
        if raw_str == "auto":
            explicit_auto = True
        elif raw_str:
            raise ValueError("models 参数格式不正确")
    if len(explicit_keys) > store_mc.MAX_PARTICIPANTS:
        raise ValueError(f"受邀模型需在 1–{store_mc.MAX_PARTICIPANTS} 个之间")

    used_default_models = not explicit_keys and not explicit_auto and bool(saved_defaults.models)
    configured_keys = list(saved_defaults.models) if used_default_models else explicit_keys

    tolerant = bool(tolerate_unavailable or payload.get("tolerate_unavailable") or not explicit_keys or used_default_models)
    raw_mode = str(payload.get("mode") or saved_defaults.mode or "chatroom").strip().lower()
    mode = raw_mode if raw_mode in store_mc.MODES else "chatroom"
    raw_preset = str(payload.get("preset") or saved_defaults.preset or default_preset or "").strip().lower()
    preset = raw_preset if raw_preset in store_mc.PRESETS else ""
    preset_cfg = store_mc.PRESETS.get(preset) or {}
    raw_policy = str(payload.get("decide_policy") or "").strip().lower()
    raw_auto = payload.get("auto_decide") if isinstance(payload.get("auto_decide"), bool) else None
    decide_policy = store_mc.resolve_decide_policy(
        decide_policy=raw_policy, auto_decide=raw_auto, preset=preset, mode=mode
    )
    auto_decide = decide_policy == "always"
    raw_focus = payload.get("focus_points")
    focus_points = [str(x).strip()[:200] for x in raw_focus if str(x).strip()][:5] if isinstance(raw_focus, list) else []
    context_file = str(payload.get("context_file") or "").strip()
    handoff_context = str(payload.get("handoff_context") or "").strip()[:12000]
    raw_timeout = payload.get("timeout", None)
    if raw_timeout is None or raw_timeout == "" or (type(raw_timeout) is int and raw_timeout == 0):
        configured_timeout = saved_defaults.timeout
    elif type(raw_timeout) is int and butler_settings.COUNCIL_TIMEOUT_MIN <= raw_timeout <= butler_settings.COUNCIL_TIMEOUT_MAX:
        configured_timeout = raw_timeout
    else:
        raise ValueError(
            f"单轮发言超时需在 {butler_settings.COUNCIL_TIMEOUT_MIN}–{butler_settings.COUNCIL_TIMEOUT_MAX} 秒之间"
        )

    with council_shared.claim_topic_start(topic_id):
        # Reject if this topic already has an active main job, active council, or active @model batch
        topic_jobs = env.runtime.jobs.topic_jobs(topic_id, chat)
        if any(getattr(j, "status", "") in RUNNING for j in topic_jobs):
            raise ValueError("当前话题正在执行中，等这一轮结束后再发起多模型讨论")
        if store_mc.topic_council_active(state, topic_id):
            raise ValueError("当前话题已有一场正在进行的多模型讨论")
        if invited_subagents.holds_queue(topic_id):
            raise ValueError("当前话题还有 @模型 子 Agent 正在执行，等结束后再发起多模型讨论")

        _, base_ctx = base_app(env)
        catalog = available_models(env.topics, base_ctx)

        tdata = read_object(state / "topics" / str(topic_id) / "topic.json")
        topic_harness = str(tdata.get("harness_id") or getattr(getattr(app, "spec", None), "name", "") or "")
        topic_model = str(tdata.get("model") or getattr(getattr(getattr(app, "harness", None), "context", None), "model", "") or "")
        topic_mod_key = f"{topic_harness}:{topic_model}" if (topic_harness and topic_model) else ""

        auto_picked = not configured_keys
        default_guests = int(preset_cfg.get("default_guests") or 3)
        model_keys = configured_keys if configured_keys else pick_healthy_models(
            state, catalog, exclude_key=topic_mod_key, max_count=default_guests
        )
        if not model_keys:
            raise ValueError("当前没有可用的受邀模型，请检查模型健康状态")

        participants: list[dict[str, str]] = []
        seen_part_keys: set[str] = set()
        skipped_models: list[str] = []

        def _append_part(key: str, entry: dict[str, Any]) -> None:
            harness = harness_of(key, entry)
            names, _, _ = tiers(catalog, harness)
            model_id = str(entry.get("model") or key.partition(":")[2])
            seen_part_keys.add(key)
            label = str(entry.get("display_name") or entry.get("label") or model_id)
            default_effort = str(entry.get("default") or entry.get("recommended") or "").strip()
            participants.append({
                "key": key,
                "harness": harness,
                "harness_title": names.get(harness, harness),
                "model": model_id,
                "label": label,
                **({"default_effort": default_effort} if default_effort else {}),
            })

        for raw_key in model_keys:
            key, entry = _resolve_catalog_entry(catalog, raw_key)
            if entry is None:
                if tolerant:
                    skipped_models.append(raw_key)
                    continue
                raise ValueError(f"模型 {raw_key} 已不在可选目录中")
            harness = harness_of(key, entry)
            model_id = str(entry.get("model") or key.partition(":")[2])
            if tolerant and not auto_picked and model_health.is_cooling_down(state, harness, model_id)[0]:
                skipped_models.append(str(entry.get("display_name") or entry.get("label") or raw_key))
                continue
            if key in seen_part_keys:
                continue
            _append_part(key, entry)

        # Backfill with healthy diverse models when configured default models had unavailable/cooling entries,
        # or when all explicit tolerant picks were unavailable.
        backfill_target = 0
        if used_default_models and skipped_models:
            backfill_target = min(len(configured_keys), store_mc.MAX_PARTICIPANTS)
        elif not participants and tolerant and not auto_picked:
            backfill_target = min(default_guests, store_mc.MAX_PARTICIPANTS)
        if backfill_target and len(participants) < backfill_target:
            for key in pick_healthy_models(state, catalog, exclude_key=topic_mod_key, max_count=store_mc.MAX_PARTICIPANTS):
                if len(participants) >= backfill_target:
                    break
                entry = catalog.get(key)
                if entry is None or key in seen_part_keys:
                    continue
                _append_part(key, entry)
        if not participants:
            raise ValueError("所选模型均不在目录中或正处于冷却状态，至少需要 1 个可用模型")

        raw_tiebreakers = payload.get("tiebreakers")
        tiebreaker_parts: list[dict[str, str]] = []
        if isinstance(raw_tiebreakers, list):
            seen_tb: set[str] = set()
            for raw_tb in raw_tiebreakers:
                if not isinstance(raw_tb, str) or not raw_tb.strip():
                    continue
                tb_key, tb_entry = _resolve_catalog_entry(catalog, raw_tb.strip())
                if tb_entry is None or tb_key in seen_tb:
                    continue
                seen_tb.add(tb_key)
                tb_harness = harness_of(tb_key, tb_entry)
                tb_names, _, _ = tiers(catalog, tb_harness)
                tb_model = str(tb_entry.get("model") or tb_key.partition(":")[2])
                tb_label = str(tb_entry.get("display_name") or tb_entry.get("label") or tb_model)
                tb_effort = str(tb_entry.get("default") or tb_entry.get("recommended") or "").strip()
                tiebreaker_parts.append({
                    "key": tb_key,
                    "harness": tb_harness,
                    "harness_title": tb_names.get(tb_harness, tb_harness),
                    "model": tb_model,
                    "label": tb_label,
                    **({"default_effort": tb_effort} if tb_effort else {}),
                })

        raw_rounds = payload.get("rounds")
        if raw_rounds is not None:
            rounds = 2 if int(raw_rounds) >= 2 and len(participants) >= 2 else 1
        elif preset_cfg:
            rounds = 2 if int(preset_cfg.get("rounds", 2)) >= 2 and len(participants) >= 2 else 1
        else:
            rounds = 2 if len(participants) >= 2 else 1
        angle = str(payload.get("angle") or "balanced").strip()
        if angle not in store_mc.ANGLES:
            angle = "balanced"

        raw_mod_key = str(payload.get("moderator_model") or "").strip()
        if raw_mod_key and raw_mod_key != "topic":
            mod_entry = catalog.get(raw_mod_key)
            if mod_entry is None:
                raise ValueError(f"主持模型 {raw_mod_key} 已不在可选目录中")
            mod_harness = harness_of(raw_mod_key, mod_entry)
            mod_model = str(mod_entry.get("model") or raw_mod_key.partition(":")[2])
            mod_label = str(mod_entry.get("display_name") or mod_entry.get("label") or mod_model or "主持人")
            mod_key = raw_mod_key
            mod_custom = raw_mod_key != topic_mod_key
        else:
            mod_harness = topic_harness
            mod_model = topic_model
            mod_entry = catalog.get(topic_mod_key) if topic_mod_key else None
            mod_label = str((mod_entry or {}).get("display_name") or (mod_entry or {}).get("label") or mod_model or "主模型")
            mod_key = topic_mod_key
            mod_custom = False

        message_id = str(message_id_override or f"web-{op_id}")
        council_id = str(council_id_override or f"mc-{op_id}")
        owner = env.runtime.owner_open_id or ""
        remember_topic_message(state, topic_id, chat, message_id)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message_id})
        if where.topic_id != topic_id:
            raise ValueError("这个话题现在不能发起讨论")

        # Write the user's question into topic history unless this council was handed off from a checkpoint turn
        # (where the owner's original message is already in history.jsonl).
        omit_history = bool(skip_history_user) if skip_history_user is not None else str(message_id_override or "").startswith("cp-")
        if not omit_history:
            append_history(
                where.history_path,
                "user",
                text,
                {"message_id": message_id, "chat_id": chat, **({"sender_id": owner} if owner else {})},
            )

        record = store_mc.make_council(
            council_id=council_id,
            topic_id=topic_id,
            message_id=message_id,
            prompt=text,
            participants=participants,
            rounds=rounds,
            angle=angle,
            mode=mode,
            preset=preset,
            decide_policy=decide_policy,
            auto_decide=auto_decide,
            focus_points=focus_points,
            moderator_label=mod_label,
            moderator_harness=mod_harness,
            moderator_key=mod_key,
            moderator_model=mod_model,
            moderator_custom=mod_custom,
            context_file=context_file,
            handoff_context=handoff_context,
            tiebreakers=tiebreaker_parts,
        )
        if configured_timeout > 0:
            record["timeout"] = configured_timeout
        store_mc.save_council(state, topic_id, record)

        stop_event = _StopSignal()
        with _LOCK:
            _STOP_EVENTS[council_id] = stop_event

    _combined_update = _council_notifier(
        env,
        getattr(getattr(app, "harness", None), "context", None),
        topic_id,
        council_id,
        on_update=on_update,
        refresh_card=(mode == "chatroom"),
        create_card=(mode == "chatroom"),
    )
    _combined_update()

    worker = threading.Thread(
        target=_run_council_bg,
        args=(env, app, state, chat, topic_id, topic_title, workdir, owner, record, stop_event, _combined_update),
        name=f"council-{council_id[:16]}",
        daemon=True,
    )
    worker.start()

    names_str = "、".join(p["label"] for p in participants)
    skip_note = f"（原定 {'、'.join(skipped_models)} 不可用已跳过）" if skipped_models else ""
    if mode == "chatroom":
        return f"已开启讨论聊天室（受邀：{names_str}）{skip_note}"
    return f"已邀请 {names_str} 开始 {rounds} 轮讨论{skip_note}"


def _resolve_target_keys(text: str, explicit_targets: list[str] | None, participants: list[dict[str, Any]]) -> list[str]:
    valid_keys = {str(p.get("key") or "") for p in participants if isinstance(p, dict)}
    if explicit_targets:
        picked = [str(k).strip() for k in explicit_targets if str(k).strip() in valid_keys]
        if picked:
            return list(dict.fromkeys(picked))
    lowered = text.lower()
    matched: list[str] = []
    for p in participants:
        if not isinstance(p, dict):
            continue
        k = str(p.get("key") or "")
        lbl = str(p.get("label") or "").strip()
        mdl = str(p.get("model") or "").strip()
        if (lbl and f"@{lbl.lower()}" in lowered) or (mdl and f"@{mdl.lower()}" in lowered):
            matched.append(k)
    return list(dict.fromkeys(matched))


def interject_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    council_id: str,
    text: str,
    *,
    target_keys: list[str] | None = None,
    message_id: str = "",
    topic_title: str = "",
    workdir: Path | None = None,
    on_update=None,
) -> str:
    """Append an owner interjection bubble into an active chatroom council and trigger guest follow-up replies."""
    council_id = str(council_id or "").strip()
    clean = str(text or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")
    if not clean:
        raise ValueError("请写清楚要追问或补充的话")
    if len(clean) > 10000:
        raise ValueError("插话内容太长（超过 10000 字）")
    council_shared.check_redaction(state, topic_id, "讨论室插话")

    spawn_record: dict[str, Any] | None = None
    spawn_batch: list[dict[str, Any]] = []
    stop_event: threading.Event | None = None
    err_msg: str | None = None

    def _apply_interject(cur: dict[str, Any]):
        nonlocal spawn_record, spawn_batch, stop_event, err_msg
        if cur.get("mode") != "chatroom":
            err_msg = "只有讨论聊天室模式支持中途插话"
            return False, None
        status = cur.get("status")
        if status not in ("running", "awaiting_owner"):
            err_msg = "这场讨论已经进入汇总或结束，不能再插话"
            return False, None

        participants = list(cur.get("participants") or ())
        resolved_targets = _resolve_target_keys(clean, target_keys, participants)
        target_labels = [str(p.get("label") or p["key"]) for p in participants if str(p.get("key")) in resolved_targets]
        own_msg_id = f"own-{uuid.uuid4().hex[:8]}"
        if message_id:
            existing_q = cur.get("owner_queue") or ()
            if any(isinstance(x, dict) and str(x.get("message_id") or "") == message_id for x in existing_q):
                return False, "dup"
        store_mc.append_message(
            cur,
            role="owner",
            speaker_key="owner",
            speaker_label="你",
            stage=str(cur.get("stage") or "awaiting_owner"),
            rnd=int(cur.get("current_round") or 2),
            reply_to="、".join(target_labels) if target_labels else "",
            target_keys=resolved_targets,
            status="done",
            body=clean,
            msg_id=own_msg_id,
        )
        item = {"id": own_msg_id, "text": clean, "target_keys": resolved_targets, "message_id": message_id}

        with _LOCK:
            has_worker = status == "running" and council_id in _STOP_EVENTS
            if not has_worker:
                stop_event = _StopSignal()
                _STOP_EVENTS[council_id] = stop_event

        if has_worker:
            cur.setdefault("owner_queue", []).append(item)
        else:
            prev_q = [x for x in (cur.get("owner_queue") or ()) if isinstance(x, dict)]
            spawn_batch = prev_q + [item]
            cur["status"] = "running"
            cur["stage"] = "interject_reply"
            cur["owner_queue"] = []
            spawn_record = dict(cur)
        return True, "ok"

    changed, saved, _res = store_mc.mutate_council(state, topic_id, council_id, _apply_interject)
    if saved is None:
        raise ValueError("找不到这场多模型讨论")
    if err_msg:
        raise ValueError(err_msg)

    _combined_update = _council_notifier(
        env,
        getattr(getattr(app, "harness", None), "context", None),
        topic_id,
        council_id,
        on_update=on_update,
        refresh_card=True,
        create_card=False,
    )
    if changed:
        _combined_update()

    if spawn_record is None or stop_event is None:
        return "已收到插话，当前发言完成后受邀模型将立即回应"

    def _interject_worker() -> None:
        rec_lock = threading.Lock()
        mod_label = str((spawn_record.get("moderator") or {}).get("label") or "主模型")
        mod_harness = str((spawn_record.get("moderator") or {}).get("harness") or "")
        try:
            batch = list(spawn_batch)
            while batch and not stop_event.is_set() and spawn_record.get("status") == "running":
                _run_guest_interjection_pass(
                    env, state, topic_id, topic_title, spawn_record, rec_lock, stop_event, batch, workdir, _combined_update
                )
                batch = _sync_disk_owner_queue(state, topic_id, council_id, spawn_record, rec_lock)
            if stop_event.is_set() or spawn_record.get("status") == "stopped":
                _mark_council_stopped(state, topic_id, spawn_record, rec_lock, _combined_update, stop_event=stop_event)
                return

            def _back_to_awaiting(cur: dict[str, Any]) -> bool:
                if cur.get("status") != "running":
                    return False
                cur["status"] = "awaiting_owner"
                cur["stage"] = "awaiting_owner"
                store_mc.append_message(
                    cur,
                    role="moderator",
                    speaker_key="moderator",
                    speaker_label=mod_label,
                    harness=mod_harness,
                    stage="awaiting_owner",
                    rnd=int(cur.get("current_round") or 2),
                    status="done",
                    body="受邀模型已回应你的追问。可继续插话，或点击「请主模型决断」收敛最终方案。",
                )
                return True

            if _mutate_record(state, topic_id, council_id, spawn_record, rec_lock, _back_to_awaiting)[0]:
                _combined_update()
        except Exception as exc:  # noqa: BLE001
            err_name = type(exc).__name__
            env.runtime.log(f"council interject worker {council_id} failed: {err_name}")

            def _recover_ij_err(cur: dict[str, Any]) -> bool:
                if cur.get("status") != "running":
                    return False
                cur["status"] = "awaiting_owner"
                cur["stage"] = "awaiting_owner"
                cur["error"] = f"追问回应异常：{err_name}"
                return True

            if _mutate_record(state, topic_id, council_id, spawn_record, rec_lock, _recover_ij_err)[0]:
                _combined_update()
        finally:
            with _LOCK:
                if _STOP_EVENTS.get(council_id) is stop_event:
                    _STOP_EVENTS.pop(council_id, None)

    threading.Thread(target=_interject_worker, name=f"council-ij-{council_id[:12]}", daemon=True).start()
    return "已发送插话，受邀模型正在回应"


def decide_council(
    env,
    app,
    state: Path,
    chat: str,
    topic_id: str,
    council_id: str,
    *,
    owner_note: str = "",
    message_id: str = "",
    on_update=None,
) -> str:
    """Trigger Step 5 (host synthesis & final decision) on an active chatroom council."""
    council_id = str(council_id or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")
    council_shared.check_redaction(state, topic_id, "多模型讨论决断")

    note_clean = str(owner_note or "").strip()

    def _claim_decide(cur: dict[str, Any]):
        status = cur.get("status")
        if status == "synthesizing":
            return False, "already"
        if status not in ("awaiting_owner", "running"):
            return False, "ended"
        now = time.time()
        if note_clean:
            store_mc.append_message(
                cur,
                role="owner",
                speaker_key="owner",
                speaker_label="你（决断指示）",
                stage="synthesizing",
                rnd=int(cur.get("current_round") or 2),
                status="done",
                body=note_clean,
                now=now,
            )
        for e in cur.get("entries") or ():
            if e.get("status") in ("pending", "running"):
                e["status"] = "skipped"
                e["error"] = "主人提前发起决断"
                e["ended_at"] = now
        for m in cur.get("messages") or ():
            if isinstance(m, dict) and m.get("status") in ("pending", "running"):
                m["status"] = "skipped"
                m["error"] = "主人提前发起决断"
                m["ended_at"] = now
        cur["status"] = "synthesizing"
        cur["stage"] = "synthesizing"
        cur["updated_at"] = now
        with _LOCK:
            old_ev = _STOP_EVENTS.pop(council_id, None)
        _trigger_signal(old_ev, "decide")
        return True, "claimed"

    changed, saved, res = store_mc.mutate_council(state, topic_id, council_id, _claim_decide)
    if saved is None:
        raise ValueError("找不到这场多模型讨论")
    if res == "already":
        return "主模型已经在汇总决断了"
    if res == "ended" or not changed:
        raise ValueError("这场讨论已经结束了")

    owner = env.runtime.owner_open_id or ""
    _combined_update = _council_notifier(
        env,
        getattr(getattr(app, "harness", None), "context", None),
        topic_id,
        council_id,
        on_update=on_update,
        refresh_card=True,
        create_card=False,
    )

    ok = _enqueue_council_synthesis(
        env, app, state, chat, topic_id, owner, saved, threading.Lock(), _StopSignal(), _combined_update,
        already_synthesizing=True,
    )
    if not ok:
        raise ValueError("主模型汇总排队失败，请稍后重试")
    return "已请当前主模型综合各方发言输出最终决断"


def stop_council(
    state: Path,
    topic_id: str,
    council_id: str,
    *,
    env=None,
    ctx=None,
    on_update=None,
) -> str:
    """Stop a running or awaiting_owner multi-model council."""
    council_id = str(council_id or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")

    def _claim_stop(cur: dict[str, Any]):
        with _LOCK:
            ev = _STOP_EVENTS.get(council_id)
        _trigger_signal(ev, "stop")
        if cur.get("status") not in store_mc.ACTIVE_STATUSES:
            return False, "ended"
        now = time.time()
        for e in cur.get("entries") or ():
            if e.get("status") in ("pending", "running"):
                e["status"] = "skipped"
                e["error"] = "已停止"
                e["ended_at"] = now
        for m in cur.get("messages") or ():
            if isinstance(m, dict) and m.get("status") in ("pending", "running"):
                m["status"] = "skipped"
                m["error"] = "已停止"
                m["ended_at"] = now
        cur["status"] = "stopped"
        cur["stage"] = "stopped"
        cur["ended_at"] = now
        cur["updated_at"] = now
        return True, "stopped"

    changed, saved, res = store_mc.mutate_council(state, topic_id, council_id, _claim_stop)
    if saved is None:
        raise ValueError("找不到这场多模型讨论")
    if res == "ended" or not changed:
        return "这场讨论已经结束了"
    _notify = _council_notifier(env, ctx, topic_id, council_id, on_update=on_update, refresh_card=True, create_card=False)
    _notify()
    _release_project_council_ends(state, topic_id)
    return "已停止多模型讨论"


def resolve_council(
    state: Path,
    topic_id: str,
    council_id: str,
    *,
    resolved_by_job_id: str = "",
    resolved_by_key: str = "",
    reason: str = "",
    env=None,
    ctx=None,
    on_update=None,
    release_receipts: bool = True,
) -> str:
    """Explicitly close an ``awaiting_owner`` multi-model council by ID once an authorized main-model turn
    has concluded its decision. Strictly idempotent and refuses to close actively running/synthesizing councils."""
    council_id = str(council_id or "").strip()
    if not council_id:
        raise ValueError("缺少 council_id")

    def _claim_resolve(cur: dict[str, Any]):
        st = str(cur.get("status") or "")
        if st in ("done", "stopped", "failed"):
            return False, "ended"
        if st != "awaiting_owner":
            return False, "running"
        now = time.time()
        cur["status"] = "done"
        cur["stage"] = "done"
        cur["ended_at"] = now
        cur["updated_at"] = now
        if str(resolved_by_job_id or "").strip():
            cur["resolved_by_job_id"] = str(resolved_by_job_id).strip()
        if str(resolved_by_key or "").strip():
            cur["resolved_by_key"] = str(resolved_by_key).strip()
        cur["resolved_reason"] = str(reason or "").strip() or "主模型已明确完成定案收口"
        return True, "resolved"

    changed, saved, res = store_mc.mutate_council(state, topic_id, council_id, _claim_resolve)
    if saved is None:
        raise ValueError("找不到这场多模型讨论")
    if res == "ended":
        return "这场讨论已经结束了"
    if res == "running" or not changed:
        return "这场讨论仍在进行中，暂不能直接收口"
    _notify = _council_notifier(env, ctx, topic_id, council_id, on_update=on_update, refresh_card=True, create_card=False)
    _notify()
    if release_receipts:
        _release_project_council_ends(state, topic_id)
    return "已收口多模型讨论"


def _extract_resolved_council_ids(cp: dict[str, Any]) -> list[str]:
    """Extract explicit council IDs from checkpoint ``resolved_councils`` (never infers from free-form text)."""
    raw = cp.get("resolved_councils")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            cid = item.strip()
        elif isinstance(item, dict):
            cid = str(item.get("council_id") or item.get("id") or "").strip()
        else:
            continue
        if cid and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def _topic_has_open_owner_questions(state: Path, topic_id: str) -> bool:
    """Whether ``topic_id`` still has any pending owner-facing question (core/board_read.py asks)."""
    from covey.core import board_read
    from covey.core.store import directory_store

    return any(
        board_read.asks(row)
        for _, row in directory_store(state / "questions").query(topic_id=topic_id, status="pending")
    )


def stop_topic_councils(
    state: Path,
    topic_id: str,
    *,
    env=None,
    ctx=None,
    on_update=None,
) -> int:
    """Stop every active multi-model council in ``topic_id``; returns the number of councils stopped."""
    stopped = 0
    for rec in store_mc.list_councils(state, topic_id):
        if rec.get("status") not in store_mc.ACTIVE_STATUSES:
            continue
        cid = str(rec.get("id") or "").strip()
        if not cid:
            continue
        try:
            res = stop_council(state, topic_id, cid, env=env, ctx=ctx, on_update=on_update)
            if "已停止" in res:
                stopped += 1
        except ValueError:
            continue
    return stopped


def _checkpoint_council_id(spec: dict[str, Any], jkey: str) -> str:
    raw = str(spec.get("council_id") or spec.get("id") or "").strip()
    if raw:
        safe = "".join(ch for ch in raw if ch.isalnum() or ch in ("-", "_"))[:64]
        if safe:
            return safe if safe.startswith("mc-") else f"mc-cp-{safe}"
    digest = hashlib.sha256(jkey.encode("utf-8")).hexdigest()[:16]
    return f"mc-cp-{digest}"


def _notify_council_skipped(topic_app, state: Path, chat_id: str, topic_id: str, council_id: str, reason: str) -> None:
    """Surface a short notice in the topic when a checkpoint ``council`` block could not be started."""
    try:
        messenger = getattr(topic_app, "messenger", None)
        voice = getattr(topic_app, "voice", None)
        base_ctx = getattr(getattr(topic_app, "harness", None), "context", None)
        if messenger is None or voice is None or base_ctx is None:
            return
        tdata = read_object(state / "topics" / topic_id / "topic.json")
        root_id = str(tdata.get("root_id") or "")
        if not root_id.startswith("om_"):
            return
        reply_ctx = (
            dataclasses.replace(base_ctx, topic_id=topic_id, root_id=root_id)
            if dataclasses.is_dataclass(base_ctx)
            else base_ctx
        )
        messenger.reply(
            reply_ctx,
            chat_id,
            f"讨论室未拉起：{reason}",
            voice.key("council-skip", council_id),
            voice=voice,
        )
    except Exception:  # noqa: BLE001 - best-effort user notice only
        return


def after_runner(gateway, job, ctx) -> None:
    """Bridge hook after a task runner exits (app/detached.py council_after): when an ordinary or project-member
    topic finishes ``done`` with a ``council`` handoff block in its checkpoint, start a native council idempotently.
    Never raises."""
    topic_app = None
    state: Path | None = None
    topic_id = ""
    chat_id = ""
    council_id = ""
    has_spec = False
    try:
        if getattr(gateway.runtime, "in_runner", False) or not getattr(ctx, "state_dir", None):
            return
        state = Path(ctx.state_dir)
        jkey = job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))
        record = find_job_record(state, jkey) or {}
        if record.get("status") != "done":
            return
        behavior = turn_source.behavior(record) if record else None
        if behavior is not None and (not behavior.own_delivery or behavior.read_only):
            return
        topic_id = str(record.get("topic_id") or job_field(job, "topic_id") or "").strip()
        chat_id = str(record.get("chat_id") or job_field(job, "chat_id") or "").strip()
        if not topic_id or not chat_id:
            return
        if butler.is_butler_topic(topic_id, chat_id):
            return
        cp_path = Path(record["checkpoint_path"]) if record.get("checkpoint_path") else (state / "checkpoints" / f"{jkey}.json")
        if not cp_path.is_file():
            return
        cp = read_checkpoint(cp_path)
        resolved_ids = _extract_resolved_council_ids(cp)
        if resolved_ids and not cp.get("requires_user") and not _topic_has_open_owner_questions(state, topic_id):
            allowed_ids = set(
                store_mc.authorized_resolve_councils_for_turn(
                    state,
                    topic_id,
                    message_id=str(record.get("message_id") or job_field(job, "message_id") or ""),
                    user_text=str(record.get("user_text") or job_field(job, "user_text") or ""),
                    prompt_text=str(record.get("prompt_text") or job_field(job, "prompt_text") or ""),
                    turn_source_record=record,
                    explicit_ids=record.get("authorized_resolve_councils"),
                )
            )
            env = getattr(gateway, "butler_env", None)
            touch = getattr(env, "web_touch", None) if env is not None else None
            on_update = (lambda: touch(topic_id)) if callable(touch) else None
            jid_str = str(record.get("job_id") or job_field(job, "job_id") or "")
            resolve_reason = str(cp.get("phase") or "").strip()
            for rcid in resolved_ids:
                if rcid not in allowed_ids:
                    gateway.runtime.log(
                        f"checkpoint council resolve denied (not authorized for turn) topic={topic_id[-8:]} id={rcid} job=#{jid_str}"
                    )
                    continue
                try:
                    existing = store_mc.load_council(state, topic_id, rcid)
                    if (
                        not isinstance(existing, dict)
                        or str(existing.get("topic_key") or topic_id) != topic_id
                        or store_mc.is_owner_only_decision(existing)
                    ):
                        continue
                    res_msg = resolve_council(
                        state,
                        topic_id,
                        rcid,
                        resolved_by_job_id=jid_str,
                        resolved_by_key=jkey,
                        reason=resolve_reason,
                        env=env,
                        ctx=ctx,
                        on_update=on_update,
                    )
                    if "已收口" in res_msg:
                        gateway.runtime.log(f"checkpoint council resolved topic={topic_id[-8:]} id={rcid} job=#{jid_str}")
                except ValueError as exc:
                    gateway.runtime.log(f"checkpoint council resolve skipped topic={topic_id[-8:]} id={rcid}: {exc}")
        spec = cp.get("council")
        if not isinstance(spec, dict):
            return
        has_spec = True
        council_id = _checkpoint_council_id(spec, jkey)
        if store_mc.load_council(state, topic_id, council_id) is not None:
            return  # Idempotent: already started for this job / council_id.
        env = getattr(gateway, "butler_env", None)
        if env is None:
            return
        tdata = read_object(state / "topics" / topic_id / "topic.json")
        harness_id = str(tdata.get("harness_id") or getattr(gateway.topics, "default", "") or "")
        apps = getattr(gateway.topics, "apps", None) or {}
        topic_app = apps.get(harness_id) or apps.get(getattr(gateway.topics, "default", ""))
        if topic_app is None:
            return
        prompt = str(spec.get("prompt") or spec.get("text") or "").strip()
        if not prompt:
            _notify_council_skipped(topic_app, state, chat_id, topic_id, council_id, "检查点里的 council 缺少讨论议题（prompt）")
            return
        raw_models = spec.get("models")
        if isinstance(raw_models, list):
            models_list = raw_models
        elif isinstance(raw_models, str) and raw_models.strip().lower() == "auto":
            models_list = ["auto"]
        else:
            models_list = []
        topic_title = str(tdata.get("title") or "")
        raw_dir = str(tdata.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
        workdir = Path(raw_dir) if raw_dir else None
        touch = getattr(env, "web_touch", None)
        on_update = (lambda: touch(topic_id)) if callable(touch) else None
        payload: dict[str, Any] = {
            "text": prompt,
            "models": models_list,
            "tiebreakers": spec.get("tiebreakers") if isinstance(spec.get("tiebreakers"), list) else [],
            "angle": str(spec.get("angle") or "balanced").strip() or "balanced",
            "context_file": str(spec.get("context_file") or "").strip(),
        }
        if isinstance(spec.get("mode"), str) and spec["mode"].strip():
            payload["mode"] = spec["mode"].strip()
        if isinstance(spec.get("preset"), str) and spec["preset"].strip():
            payload["preset"] = spec["preset"].strip()
        if "rounds" in spec:
            payload["rounds"] = spec["rounds"]
        if isinstance(spec.get("focus_points"), list):
            payload["focus_points"] = spec["focus_points"]
        if isinstance(spec.get("decide_policy"), str) and spec["decide_policy"].strip():
            payload["decide_policy"] = spec["decide_policy"].strip()
        if isinstance(spec.get("auto_decide"), bool):
            payload["auto_decide"] = spec["auto_decide"]
        start_council(
            env,
            topic_app,
            state,
            chat_id,
            topic_id,
            council_id,
            payload,
            topic_title=topic_title,
            workdir=workdir,
            message_id_override=f"cp-{council_id}",
            council_id_override=council_id,
            tolerate_unavailable=True,
            skip_history_user=True,
            default_preset="debate",
            on_update=on_update,
        )
        gateway.runtime.log(f"checkpoint council started topic={topic_id[-8:]} id={council_id}")
    except Exception as exc:  # noqa: BLE001 - never break runner teardown
        gateway.runtime.log(f"checkpoint council after job #{job_field(job, 'job_id')} skipped: {type(exc).__name__}: {exc}")
        if has_spec and topic_app is not None and state is not None and topic_id and chat_id and council_id:
            _notify_council_skipped(topic_app, state, chat_id, topic_id, council_id, str(exc) or type(exc).__name__)
