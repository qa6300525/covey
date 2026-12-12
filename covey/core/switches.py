"""Deployment settings shown in diagnostics and retired/redundant manifest keys for ``covey_service.py prune-env``.

Which deployment settings a service has set is for the people who help with it: the 复制诊断 block
(app/turns/diag_summary.py) and the doctor (service/doctor.py). Read only, and limited on purpose: a name is shown only when it is one of ``KNOWN``
(non-credential deployment settings; a test keeps docs/configuration.md aligned) and not credential-like
(``SECRET_NAME``), a value only when it is short, plain and unchanged by core/text.py ``redact`` (a path, an address
or anything long reads 已设). The environment is a service manifest's ``environment`` (the names it stores,
core/env.py ``spellings``) or the Bridge's own.

``classify_prunable`` feeds ``covey_service.py prune-env``: it tells which old manifest variables are safe to drop
(retired variables no longer read, personal preferences once migrated to web settings, and legacy internal overrides
whose value equals the built-in default). Standard library only (the doctor and service manager import it).
"""
from __future__ import annotations

import os
import re

from covey.core import env as cenv
from covey.core.text import redact

# Non-credential deployment settings shown in diagnostics (no feature toggles or personal preferences).
KNOWN = (
    "COVEY_DATA_HOME",
    "COVEY_HOME",
    "COVEY_LOCK_ROOT",
    "COVEY_REQUIRED_MOUNT",
    "COVEY_MAX_WORKERS",
    "COVEY_HISTORY_CMD",
    "COVEY_FEISHU_DIRECT",
    "COVEY_FEISHU_WEB_HOST",
    "COVEY_CONSOLE_URL",
    "COVEY_INVITE_URL",
    "COVEY_ARTIFACT_UPLOAD",
    "COVEY_FEISHU_QUIET",
    "COVEY_SIDE_QUIET",
    "COVEY_EXEC_TARGETS",
    "COVEY_SCHEDULED_TOPICS",
    "COVEY_PROXY_PROFILE",
    "COVEY_PROXY_GROUP_NAME",
    "COVEY_WEB_CONFIG",
    "COVEY_WEB_SELFHOST_DIR",
    "COVEY_WEB_SELFHOST_PORT",
    "COVEY_WEB_SELFHOST_PUBLIC",
    "COVEY_WEB_SELFHOST_PUBLIC_PORT",
    "COVEY_WEB_SELFHOST_BIND",
    "COVEY_WEB_SELFHOST_TLS_CERT",
    "COVEY_DEVICES_FILE",
    "COVEY_NODE_LISTEN",
    "COVEY_NODE_ADDRESS",
    "COVEY_NODE_AUTOSTART",
    "COVEY_OUTGOING_MEDIA_DIRS",
    "COVEY_BROWSER_EXECUTABLE",
    "COVEY_PLAYWRIGHT_PYTHON",
    "COVEY_AGY_ACCOUNTS",
    "COVEY_PROJECT_BUDGET",
    "COVEY_EXTENSIONS",
    "COVEY_EXTENSION_PATH",
    "COVEY_REPO_GUARD",
)

OFF_VALUES = ("", "0", "off", "false", "no")
ON_VALUES = frozenset({"1", "true", "on", "yes"})
SECRET_NAME = re.compile(r"SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|(^|_)KEY($|_)")
PLAIN = re.compile(r"[A-Za-z0-9_.:,=+-]{1,32}")
LONG_RUN = re.compile(r"[A-Za-z0-9]{12,}")  # No short value is this long; a key or an id is.
HIDDEN = "已设"
EMPTY = "空"

# Variables retired from runtime code (former feature toggles, internal tuning, auto-detected gates, and legacy ghosts).
# Stored in canonical COVEY_* form (or exact LARK_* form when not COVEY_-prefixed); matching expands cenv.spellings().
RETIRED_MANIFEST_ENV = frozenset({
    "COVEY_ACP_MESSAGE_CHUNK_LIMIT",
    "COVEY_ACP_MESSAGE_FORMAT",
    "COVEY_AGENT_ANYWHERE",
    "COVEY_AGENT_COMMAND",
    "COVEY_AGY_EAGER_BYTES",
    "COVEY_AGY_MESSAGE_CHUNK_LIMIT",
    "COVEY_AGY_MESSAGE_FORMAT",
    "COVEY_AGY_STALL_MINUTES",
    "COVEY_APP_CHECK",
    "COVEY_ARCHIVE_DAYS",
    "COVEY_AUTO_RETRY_LONG",
    "COVEY_AVATARS",
    "COVEY_BUTLER_HUNG_MINUTES",
    "COVEY_BUTLER_TOOL_BUDGET",
    "COVEY_BUTLER_TRACKS_MAX",
    "COVEY_CARD_TRANSPORT",
    "COVEY_CLAUDE_CLI_NORMALIZE",
    "COVEY_CLAUDE_HOOKS",
    "COVEY_COLLAB_QUEUE_SECONDS",
    "COVEY_COLLAB_WINDOW_SECONDS",
    "COVEY_DOWN_NOTICE",
    "COVEY_EVENT_TRANSPORT",
    "COVEY_FIGURES",
    "COVEY_JUDGE_AGY_MODEL",
    "COVEY_JUDGE_CODEX_MODEL",
    "COVEY_LARK_CLI_UPDATE",
    "COVEY_LEAD_THREAD",
    "COVEY_LEDGER_RECONCILE",
    "COVEY_LIMIT_NOTICE",
    "COVEY_LIST_SECONDS",
    "COVEY_LIVE_CHANNEL",
    "COVEY_MENU_SLASH_COMMANDS",
    "COVEY_MESSAGE_CHUNK_LIMIT",
    "COVEY_MESSAGE_FORMAT",
    "COVEY_OWNER_SEND",
    "COVEY_PATROL",
    "COVEY_PROGRESS_STUCK_MINUTES",
    "COVEY_PROJECT_BATCH_SECONDS",
    "COVEY_PROJECT_IDLE_DAYS",
    "COVEY_PROJECT_NUDGE",
    "COVEY_PROJECT_SLASH_TOP",
    "COVEY_PROJECT_STALL_SECONDS",
    "COVEY_PROJECT_TIDY_DAYS",
    "COVEY_PROJECT_TIDY_JUDGE_SECONDS",
    "COVEY_PROJECT_TIDY_MIN_TOPICS",
    "COVEY_PROJECT_TIDY_MODEL",
    "COVEY_PROJECT_TIDY_READ_SECONDS",
    "COVEY_PROJECT_TOKENS",
    "COVEY_PROJECT_TRIAGE",
    "COVEY_PROXY_PYTHON",
    "COVEY_QUICK_ANSWER_SECONDS",
    "COVEY_QUICK_ASK",
    "COVEY_QUOTA",
    "COVEY_RELAY_MERGE_SECONDS",
    "COVEY_REPO_CHECK",
    "COVEY_REVISIT_CHECKS",
    "COVEY_SOURCE_WATCH",
    "COVEY_STEER_URGENT_SECONDS",
    "COVEY_STRANGER_REPLY",
    "COVEY_SYSTEM_RULES",
    "COVEY_TOPIC_STEER",
    "COVEY_TRACK_JUDGE",
    "COVEY_TRACK_JUDGE_MS",
    "COVEY_TRACK_JUDGE_SLIM",
    "COVEY_UI",
    "COVEY_WEB",
    "COVEY_WEB_SELFHOST",
    "COVEY_WELCOME",
    "LARK_CLAUDE_BRIDGE_MESSAGE_CHUNK_LIMIT",
    "LARK_CLAUDE_BRIDGE_MESSAGE_FORMAT",
    "LARK_DSH_BRIDGE_MESSAGE_CHUNK_LIMIT",
    "LARK_DSH_BRIDGE_MESSAGE_FORMAT",
})

# Personal preferences migrated one-time into web settings JSON (core/migrate.py prefs_v1).
# Maps canonical COVEY_* name -> (relative path under state_dir, JSON key).
MIGRATED_PREF_ENV = {
    "COVEY_DIGEST_TIMES": ("main-thread.json", "digest_times"),
    "COVEY_QUIET_HOURS": ("main-thread.json", "quiet_hours"),
    "COVEY_AUTO_UPGRADE": ("main-thread.json", "auto_upgrade"),
    "COVEY_PROXY_REPLY_CHECK": ("proxy/settings.json", "reply_check"),
}

# Legacy internal switches kept temporarily for test isolation: prunable from a service manifest only when
# the manifest holds the built-in default value (explicit non-default overrides stay untouched).
REDUNDANT_DEFAULT_ENV = {
    "COVEY_BUTLER": ON_VALUES,
    "COVEY_BUTLER_RULES": ON_VALUES,
    "COVEY_BUTLER_TRACKS": ON_VALUES,
    "COVEY_COLLAB": ON_VALUES,
    "COVEY_DEVICES": ON_VALUES,
    "COVEY_DISPATCH_CARD": ON_VALUES,
    "COVEY_GROUP_CONTEXT": ON_VALUES,
    "COVEY_KNOWLEDGE": ON_VALUES,
    "COVEY_MEMORY": ON_VALUES,
    "COVEY_MEMORY_LEARN": ON_VALUES,
    "COVEY_PINNED_OVERVIEW": ON_VALUES,
    "COVEY_PINNED_TOPICS": ON_VALUES,
    "COVEY_PROJECTS": ON_VALUES,
    "COVEY_PROJECT_ASK": ON_VALUES,
    "COVEY_PROJECT_AUTOWAKE": ON_VALUES,
    "COVEY_PROJECT_MEMORY": ON_VALUES,
    "COVEY_PROJECT_TIDY": frozenset({"suggest"}),
    "COVEY_PROJECT_UPGRADE": frozenset({"butler", "word"}),
    "COVEY_REVISIT": ON_VALUES,
    "COVEY_SCHEDULES": ON_VALUES,
    "COVEY_TOPIC_FIRST": ON_VALUES,
    "COVEY_WORKSPACE_GISTS": frozenset({"3"}),
}


def _spelling_map(items):
    table = {}
    for name in items:
        for spelling in cenv.spellings(name):
            table[spelling] = name
    return table


_RETIRED_SPELLINGS = _spelling_map(RETIRED_MANIFEST_ENV)
_MIGRATED_SPELLINGS = _spelling_map(MIGRATED_PREF_ENV)
_REDUNDANT_SPELLINGS = _spelling_map(REDUNDANT_DEFAULT_ENV)


def classify_prunable(name: str, value) -> tuple[str, str]:
    """Classify a service manifest entry for ``covey_service.py prune-env``.

    Returns ``(kind, canonical_name)`` where ``kind`` is one of:
    - ``"retired"``: retired variable no longer read (or retired flag), safe to remove.
    - ``"migrated_pref"``: personal preference moved to web settings (safe to remove once prefs_v1 finished).
    - ``"redundant_default"``: legacy override set to the built-in default value, safe to remove.
    - ``"keep"``: deployment setting or explicit non-default value, keep untouched.
    """
    if name in _RETIRED_SPELLINGS:
        return "retired", _RETIRED_SPELLINGS[name]
    if name in _MIGRATED_SPELLINGS:
        return "migrated_pref", _MIGRATED_SPELLINGS[name]
    canonical = _REDUNDANT_SPELLINGS.get(name)
    if canonical is not None:
        normalized = ("" if value is None else str(value)).strip().lower()
        if normalized in REDUNDANT_DEFAULT_ENV[canonical]:
            return "redundant_default", canonical
    return "keep", name


def shown_value(value) -> str:
    """``value`` when it is short, plain and no secret; else HIDDEN (EMPTY for an empty one)."""
    text = "" if value is None else str(value).strip()
    if not text:
        return EMPTY
    if PLAIN.fullmatch(text) and not LONG_RUN.search(text) and redact(text) == text:
        return text
    return HIDDEN


def shown(environ=None) -> list:
    """[(name, value as shown)] of the ``KNOWN`` deployment settings ``environ`` sets, in table order. Never raises."""
    environ = os.environ if environ is None else environ
    found = []
    try:
        for name in KNOWN:
            if SECRET_NAME.search(name):
                continue
            value = next((environ[spelling] for spelling in cenv.spellings(name) if spelling in environ), None)
            if value is not None:
                found.append((name, shown_value(value)))
    except (AttributeError, TypeError):
        return []
    return found


def words(pairs) -> str:
    """The pairs as "NAME=value" apart by "；"; "" without one."""
    return "；".join(f"{name}={value}" for name, value in pairs)
