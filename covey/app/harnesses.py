"""The Harnesses of one Bridge, one object each.

A Harness differs from another only by data: its spec, its backend, its session
store, its Feishu voice and the base context built from its own arguments. Behaviour
shared by all of them lives in the app that runs a Harness (app/app.py).
"""
from __future__ import annotations

import argparse
import importlib
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterator

LOG = logging.getLogger(__name__)
_HARNESS_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

from covey.core import acp_agents, env as cenv, gates, job_archive
from covey.core.harness import HARNESS_REGISTRY, BridgeContext, HarnessBackend, HarnessSpec, SessionStore
from covey.core.paths import component_dir
from covey.core.roster import HARNESSES, NAMES, RETIRED
from covey.core.state import canonical_workdir, ensure_private_dir, keyed_json_path
from covey.core.jobs import topic_turns
from covey.core.store import directory_store
from covey.feishu.messenger import Voice


def chat_records(state_dir, topic_id: str, chat_id: str, **filters) -> list[dict[str, Any]]:
    """The topic's chat jobs in ``chat_id`` on every Harness it ran on, newest first; ``filters`` (indexed fields, such
    as status) narrow what is copied."""
    records = [r for _, r in directory_store(Path(state_dir) / "jobs").query(topic_id=topic_id, chat_id=chat_id, **filters)
               if r.get("kind", "chat") == "chat"]
    return sorted(records, key=lambda r: (str(r.get("updated_at") or r.get("created_at") or ""), int(r.get("job_id") or 0)), reverse=True)


def earlier_chat_records(state_dir, topic_id: str, chat_id: str, **filters) -> Iterator[dict[str, Any]]:
    """``chat_records``, then the topic's chat jobs in ``chat_id`` jobs/ no longer has, newest first: a topic quiet a month has
    them all in jobs/archive/ (core/jobs.py topic_turns). A reader of the turns before a new one (the last ended, the last of
    a session) uses this; taken with ``next``, it reads the archive only when jobs/ has none of what it looks for."""
    hot = chat_records(state_dir, topic_id, chat_id, **filters)
    yield from hot
    seen = {record.get("key") for record in hot}
    yield from (record for record in topic_turns(Path(state_dir), topic_id, chat_id=chat_id, **filters)
                if record.get("key") not in seen and record.get("kind", "chat") == "chat")


def components(name):
    """The spec, a new backend and a new session store of a roster Harness."""
    entry = HARNESSES.get(name)
    if entry is None:
        raise ValueError('Harness 不在后端名单中：' + str(name))
    module = importlib.import_module(entry.module)
    store = getattr(importlib.import_module(entry.store_module or entry.module), entry.store)
    return getattr(module, name.upper().replace('-', '_') + '_SPEC'), HARNESS_REGISTRY.create(name), store()


_DECLARED_LOCK = threading.Lock()
_DECLARED: dict = {}


def backend_of(name):
    """A new backend of the roster's Harness ``name``, its module imported when it is not yet."""
    if name not in HARNESS_REGISTRY.names():
        importlib.import_module(HARNESSES[name].module)
    return HARNESS_REGISTRY.create(name)


def _asked(key, test) -> frozenset:
    """The roster's Harnesses, enabled or not, whose backend's capabilities on this machine pass ``test``: asked once a
    process of a backend of each (its class's declaration)."""
    with _DECLARED_LOCK:
        found = _DECLARED.get(key)
    if found is not None:
        return found
    names = set()
    for name in NAMES:
        try:
            if test(backend_of(name).capabilities(None)):
                names.add(name)
        except Exception:  # noqa: BLE001 - a Harness that cannot be made here declares nothing
            continue
    with _DECLARED_LOCK:
        _DECLARED[key] = frozenset(names)
        return _DECLARED[key]


def declared(method) -> frozenset:
    """The roster's Harnesses whose backend declares the optional method ``method`` on this machine (core/gates.py
    PROVIDABLE), enabled or not (``_asked``), for a reader that has a Harness's name only (a job record's ``backend``)."""
    return _asked(("provides", method), lambda caps: gates.provided(caps, method))


def able(feature) -> frozenset:
    """The roster's Harnesses that can do ``feature`` (core/gates.py FEATURES) on this machine, enabled or not."""
    return _asked(("feature", feature), lambda caps: gates.allows(caps, feature))


def title_of(name) -> str:
    """The title of the roster's Harness ``name`` (its spec's, or retired title); ``name`` if unknown."""
    entry = HARNESSES.get(name)
    if entry is None:
        return RETIRED.get(name, name)
    try:
        module = importlib.import_module(entry.module)
    except ImportError:
        return name
    spec = getattr(module, name.upper().replace('-', '_') + '_SPEC', None)
    return str(getattr(spec, "title", "") or name)


def enabled_names(config, paths=None):
    """The bot's enabled Harnesses, default first; an omitted list preserves the full roster (but ``acp`` without ACP agents).
    Retired Harnesses (``RETIRED``) and disabled/removed extension Harnesses not in ``NAMES`` are skipped with a warning
    rather than crashing startup; if none remain, falls back to the active roster."""
    if not isinstance(config, dict):
        raise ValueError('Harness config must be a JSON object')
    names = config.get('enabled_harnesses', list(NAMES))
    if (not isinstance(names, list) or not names
            or any(not isinstance(name, str) or not _HARNESS_ID_RE.fullmatch(name) for name in names)
            or len(set(names)) != len(names)):
        raise ValueError('enabled_harnesses must be a non-empty list of distinct Harness IDs: ' + ', '.join(NAMES))
    unavailable = [name for name in names if name not in NAMES and name not in RETIRED]
    if unavailable:
        LOG.warning('harness config enables unavailable Harnesses, left out: %s', ', '.join(unavailable))
    found = tuple(name for name in names if name in NAMES) or NAMES
    if acp_agents.plugin_agents(paths=paths):
        if 'acp' in NAMES and 'acp' not in found:
            found = (*found, 'acp')
    elif not acp_agents.configured(config, paths=paths):  # ACP is off until harnesses.json or a plugin provides an agent.
        found = tuple(name for name in found if name != 'acp') or tuple(name for name in NAMES if name != 'acp')
    return found


def retired_enabled(config):
    """The retired Harnesses (core/roster.py RETIRED) the enabled list of ``config`` names, which ``enabled_names``
    leaves out."""
    names = config.get('enabled_harnesses') if isinstance(config, dict) else None
    return [name for name in names if isinstance(name, str) and name in RETIRED] if isinstance(names, list) else []


def unavailable_enabled(config):
    """Valid Harness IDs in ``enabled_harnesses`` that are neither active in ``NAMES`` nor listed in ``RETIRED``
    (for example, engines provided by a disabled or removed extension)."""
    names = config.get('enabled_harnesses') if isinstance(config, dict) else None
    if not isinstance(names, list):
        return []
    return [
        name for name in names
        if isinstance(name, str) and _HARNESS_ID_RE.fullmatch(name) and name not in NAMES and name not in RETIRED
    ]


def models_first(config, name):
    """The models a Harness's entry in harnesses.json puts first on the model selects (``models_first``: a list of
    model ids, the owner's order; app/launch_models.first_models); () without one. Not in ``args``, so a release
    that does not know it still starts with the file."""
    first = config.get('harnesses', {}).get(name, {}).get('models_first', [])
    if not isinstance(first, list) or not all(isinstance(x, str) and x for x in first):
        raise ValueError('models_first must be a list of model ids: ' + name)
    return tuple(first)


STARTUP_RETRY_SECONDS = 60  # A failed backend startup check is not run again sooner.


class Harness:
    """One Harness as the Bridge runs it.

    - ``spec``, ``backend``, ``store``: what it is, how it runs a turn, where its native sessions live.
    - ``voice``: the idempotency-key prefix and text settings of everything sent for it.
    - ``context``: its base BridgeContext, from its own arguments (set by the Bridge at startup).
    - ``started``: its backend's startup check passed (``ensure_started``); ``startup_failure``:
      when and why it last failed, refused again without a new check for STARTUP_RETRY_SECONDS.
    """

    def __init__(self, spec: HarnessSpec, backend: HarnessBackend, store: SessionStore) -> None:
        self.spec = spec
        self.backend = backend
        self.store = store
        self.voice = Voice(spec.idempotency_prefix, spec.env_prefix)
        self.context: BridgeContext | None = None
        self.started = False
        self.startup_lock = threading.Lock()
        self.startup_failure: tuple[float, str] | None = None

    @property
    def name(self) -> str:
        return self.spec.name

    def default_state_dir(self) -> Path:
        # Only the default Harness's parser is the Bridge's: the others are always given the Bridge's --state-dir
        # and --profile (app/unified.py), so their <PREFIX>_STATE_DIR and profile variables are not read.
        override = cenv.get(self.spec.env("STATE_DIR"), "").strip() if self.spec.name == NAMES[0] else ""
        if override:
            return Path(override).expanduser()
        return component_dir(self.spec.state_dir_name)

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=f"Feishu/Lark -> {self.spec.title} topic bridge")
        parser.add_argument("--state-dir", type=Path, default=self.default_state_dir())
        parser.add_argument("--workdir", type=Path, default=Path.cwd())
        parser.add_argument("--profile", default=self.spec.default_profile)
        self.backend.add_cli_args(parser)
        return parser

    def build_context(self, args: argparse.Namespace) -> BridgeContext:
        config = self.backend.build_config(args)
        workdir = canonical_workdir(args.workdir)
        if not workdir.is_dir():
            raise SystemExit(f"workdir not found: {workdir}")
        state_dir = args.state_dir.expanduser().resolve()
        ensure_private_dir(state_dir)
        bind_state = getattr(self.store, "bind_state_dir", None)
        if bind_state is not None:
            bind_state(state_dir)
        return BridgeContext(
            profile=args.profile or None, workspace_name=workdir.name, default_workdir=workdir,
            workdir=workdir, state_dir=state_dir, history_path=state_dir / "history.jsonl",
            session_path=state_dir / self.spec.session_filename,
            sessions_dir=self.store.sessions_dir(workdir), model=config.model, effort=config.effort,
            timeout=config.timeout, backend_cmd=config.backend_cmd, skip_permissions=config.skip_permissions,
            options={**config.options, "workspace_selection": True, "harness_id": self.spec.name},
        )

    def ensure_started(self, ctx: BridgeContext) -> None:
        """Run the backend's startup check before its first job, on the thread that runs jobs: one backend's
        takes up to a minute. A failure or timeout raises RuntimeError and is remembered, so jobs for
        the next STARTUP_RETRY_SECONDS are refused at once instead of each running the check again."""
        with self.startup_lock:
            if self.started:
                return
            self.refuse_while_unavailable()
            hook = getattr(self.backend, "on_startup", None)
            try:
                if hook:
                    hook(ctx)
            except subprocess.SubprocessError as exc:  # A timeout is not an OSError: say it like the others.
                why = "超时" if isinstance(exc, subprocess.TimeoutExpired) else f"失败（{type(exc).__name__}）"
                self.startup_failure = (time.monotonic(), f"{self.spec.title} 启动检查{why}")
                raise RuntimeError(self.startup_failure[1]) from None
            except (OSError, ValueError, RuntimeError) as exc:
                self.startup_failure = (time.monotonic(), str(exc) or type(exc).__name__)
                raise
            self.started, self.startup_failure = True, None

    def refuse_while_unavailable(self) -> None:
        """Raise RuntimeError while the last startup check failed less than STARTUP_RETRY_SECONDS ago.
        Never runs the check, so a thread that must not wait (the message consumer) can ask."""
        failure = self.startup_failure
        if failure and time.monotonic() - failure[0] < STARTUP_RETRY_SECONDS:
            raise RuntimeError(failure[1])

    def model_settings_path(self, state_dir: Path) -> Path:
        """This Harness's saved model and effort defaults."""
        return keyed_json_path(state_dir, "model-settings", self.spec.name)

    def runs_jobs_of(self, record) -> bool:
        """Whether job ``record`` is this Harness's."""
        # A removed Harness's job is none's: a button on its card gets 已失效 (app/clicks/card_routing.py job_route).
        return record.get("backend") == self.spec.name

    def topic_records(self, ctx: BridgeContext, chat_id: str, **filters) -> list[dict[str, Any]]:
        """This Harness's chat jobs of the topic, newest first; ``filters`` (indexed fields, such as
        status) narrow what is copied. A topic 🔁 换配置 moved here has its turns before on the other Harness:
        ``chat_records`` has them all."""
        return [r for r in chat_records(ctx.state_dir, ctx.topic_id, chat_id, **filters) if self.runs_jobs_of(r)]

    def earlier_turns(self, ctx: BridgeContext, chat_id: str, **filters) -> Iterator[dict[str, Any]]:
        """``topic_records``, then this Harness's chat jobs of the topic jobs/ no longer has (``earlier_chat_records``)."""
        return (r for r in earlier_chat_records(ctx.state_dir, ctx.topic_id, chat_id, **filters) if self.runs_jobs_of(r))

    def topic_record(self, ctx, chat_id, job_id):
        """Copy only the requested, topic-scoped job for card navigation."""
        found = next((r for _, r in directory_store(ctx.state_dir / "jobs").query(
            topic_id=ctx.topic_id, chat_id=chat_id, job_id=job_id)
            if self.runs_jobs_of(r) and r.get("kind", "chat") == "chat"), None)
        if found is None:  # Archived (core/job_archive.py): an old card still opens its job.
            found = job_archive.find_by_number(ctx.state_dir, job_id, topic_id=ctx.topic_id, chat_id=chat_id)
            found = found if found is not None and self.runs_jobs_of(found) and found.get("kind", "chat") == "chat" else None
        return found
