"""Old import paths of the modules moved into app/'s subpackages, kept for one release: ``covey.app.<name>`` is the module ``covey.app.<subpackage>.<name>``.

app/ is split into subpackages in waves; ``scripts/move_modules.py`` moves the files, rewrites every reference in a
checkout and records each move in MOVED here. An extension outside the repository may still import a moved module,
or patch a name in it, by its old path. ``install`` puts a meta path finder first on ``sys.meta_path`` that answers an
old path with the moved module itself (the same object, so ``mock.patch`` on the old path patches what the code
uses), and the first import by each old path writes one line to stderr. It is installed before an extension's code
loads: on importing app/unified.py (every process that builds the Bridge, the task runner's too), first thing in
bin/covey_bridge.py and bin/covey_runner.py, in bin/covey_plugins.py (a deploy's check imports every hook module) and
in tests/support/__init__.py.

A module named like its subpackage (app/proxy.py, now app/proxy/proxy.py) has no old path: ``covey.app.proxy`` is
the subpackage now. The old paths go in a release after 0.2.0 (CHANGELOG.md 弃用, docs/compat.md 弃用预告).
This module is the one place that names them; scripts/move_modules.py leaves it alone.
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys

PACKAGE = "covey.app"
# A moved module's name -> the subpackage of app/ it is in. Written by scripts/move_modules.py, sorted.
MOVED = {
    "batch_switch": "butler",
    "butler": "butler",
    "butler_asks": "butler",
    "butler_env": "butler",
    "butler_handoff": "butler",
    "butler_knowledge": "butler",
    "butler_memory": "butler",
    "butler_model_choice": "butler",
    "butler_projects": "butler",
    "butler_relay": "butler",
    "butler_reply": "butler",
    "butler_search": "butler",
    "butler_tools": "butler",
    "butler_topics": "butler",
    "butler_tracks": "butler",
    "compact_runner": "butler",
    "compaction": "butler",
    "config_basis": "butler",
    "forks": "butler",
    "idle_compaction": "butler",
    "quiet_delivery": "butler",
    "relay_send": "butler",
    "relay_stops": "butler",
    "relay_targets": "butler",
    "track_digest": "butler",
    "track_judge": "butler",
    "unstick": "butler",
    "card_routing": "clicks",
    "cards": "clicks",
    "fold_close": "clicks",
    "interaction": "clicks",
    "task_card": "clicks",
    "task_controls": "clicks",
    "task_details": "clicks",
    "collab_cards": "collab",
    "collab_channel": "collab",
    "collab_checks": "collab",
    "collab_flow": "collab",
    "directory_picker": "launch",
    "harness_switch": "launch",
    "home_switch": "launch",
    "launch": "launch",
    "launch_receipt": "launch",
    "launch_submit": "launch",
    "model_picker": "launch",
    "model_usage": "launch",
    "path_notes": "launch",
    "preselection": "launch",
    "repo_peers": "launch",
    "rewind": "launch",
    "switch_handoff": "launch",
    "workspace_gists": "launch",
    "workspace_manager": "launch",
    "knowledge_collect": "memory",
    "knowledge_turn": "memory",
    "memory_collect": "memory",
    "memory_learn": "memory",
    "memory_observe": "memory",
    "memory_picks": "memory",
    "memory_proof": "memory",
    "memory_tidy": "memory",
    "memory_turn": "memory",
    "memory_weekly": "memory",
    "rule_layers": "memory",
    "rules_sent": "memory",
    "device_files": "nodes",
    "devices": "nodes",
    "node_alerts": "nodes",
    "node_gateway": "nodes",
    "nodes": "nodes",
    "about_panel": "panels",
    "app_setup": "panels",
    "auto_upgrade": "panels",
    "bot_menu": "panels",
    "digest": "panels",
    "first_import": "panels",
    "group_boards": "panels",
    "group_context": "panels",
    "group_menu": "panels",
    "memguard_alerts": "panels",
    "overview": "panels",
    "owner_ledger": "panels",
    "pins": "panels",
    "quota_notice": "panels",
    "quota_return": "panels",
    "quota_watch": "panels",
    "revisits": "panels",
    "schedules": "panels",
    "self_upgrade": "panels",
    "status_cards": "panels",
    "storage_alerts": "panels",
    "strangers": "panels",
    "topic_seen": "panels",
    "weekly_usage": "panels",
    "welcome": "panels",
    "dispatch_cards": "project",
    "lead_harness": "project",
    "project_approvals": "project",
    "project_cards": "project",
    "project_clicks": "project",
    "project_context": "project",
    "project_end": "project",
    "project_facts": "project",
    "project_lead": "project",
    "project_loop": "project",
    "project_members": "project",
    "project_sorter": "project",
    "project_tidy": "project",
    "project_tools": "project",
    "projects": "project",
    "tidy_apply": "project",
    "tidy_clicks": "project",
    "tidy_facts": "project",
    "tidy_proposals": "project",
    "tidy_run": "project",
    "tidy_state": "project",
    "tidy_web": "project",
    "tidy_words": "project",
    "triage": "project",
    "triage_view": "project",
    "owner_send": "proxy",
    "proxy": "proxy",
    "proxy_commands": "proxy",
    "proxy_intake": "proxy",
    "proxy_panel": "proxy",
    "proxy_resend": "proxy",
    "proxy_send": "proxy",
    "proxy_topics": "proxy",
    "checkpoint_questions": "questions",
    "held_notes": "questions",
    "native_questions": "questions",
    "provenance": "questions",
    "question_dedup": "questions",
    "question_display": "questions",
    "questions": "questions",
    "source_watch": "steer",
    "steer_forms": "steer",
    "steer_interrupt": "steer",
    "steer_receipts_flow": "steer",
    "steering": "steer",
    "answer_cards": "turns",
    "answer_delivery": "turns",
    "auto_retry": "turns",
    "detached": "turns",
    "diag_summary": "turns",
    "home_turn": "turns",
    "job_dispatch": "turns",
    "leftovers": "turns",
    "limit_notice": "turns",
    "live": "turns",
    "outbox": "turns",
    "policy_guard": "turns",
    "policy_retry": "turns",
    "quota_failure": "turns",
    "record_cards": "turns",
    "recovery_cards": "turns",
    "redelivery": "turns",
    "repos_turn": "turns",
    "runner": "turns",
    "runner_spawn": "turns",
    "runs": "turns",
    "saved_send": "turns",
    "sessions": "turns",
    "stuck_check": "turns",
    "subagent_recovery": "turns",
    "tool_limits": "turns",
    "turn_delivery": "turns",
    "turn_images": "turns",
    "turn_settle": "turns",
    "worker": "turns",
    "web_collect": "web",
    "web_files": "web",
    "web_images": "web",
    "web_launch": "web",
    "web_login": "web",
    "web_memory": "web",
    "web_ops": "web",
    "web_pairing": "web",
    "web_panels": "web",
    "web_push_client": "web",
    "web_quota": "web",
    "web_room": "web",
    "web_said": "web",
    "web_session": "web",
    "web_settings": "web",
    "web_switch": "web",
    "web_sync": "web",
    "web_turns": "web",
}
SUBPACKAGES = frozenset(MOVED.values())
_told: set[str] = set()


def new_path(old: str) -> str | None:
    """``covey.app.<subpackage>.<name>`` for a moved module's old path ``covey.app.<name>``; None for any other name."""
    if not old.startswith(PACKAGE + "."):
        return None
    name = old[len(PACKAGE) + 1:]
    subpackage = MOVED.get(name)
    if subpackage is None or name in SUBPACKAGES:
        return None
    return f"{PACKAGE}.{subpackage}.{name}"


def _tell(old: str, new: str) -> None:
    if old not in _told:
        _told.add(old)
        print(f"covey: {old} moved to {new}; import the new path (the old one goes in a release after 0.2.0)",
              file=sys.stderr, flush=True)


class _Alias(importlib.abc.Loader):
    """Loads an old path as the moved module object itself."""

    def __init__(self, real):
        self.real, self.spec = real, real.__spec__

    def create_module(self, spec):
        return self.real

    def exec_module(self, module):
        # The import system has just set the old path's spec on the module: put the module's own back.
        module.__spec__, module.__name__, module.__loader__ = self.spec, self.spec.name, self.spec.loader


class Finder(importlib.abc.MetaPathFinder):
    """Answers ``covey.app.<old name>`` with the moved module; every other name goes on to the next finder."""

    def find_spec(self, fullname, path=None, target=None):
        new = new_path(fullname)
        if new is None:
            return None
        real = importlib.import_module(new)
        _tell(fullname, new)
        return importlib.machinery.ModuleSpec(fullname, _Alias(real))


def install() -> None:
    """Put the finder first on sys.meta_path, once per process."""
    if not any(isinstance(finder, Finder) for finder in sys.meta_path):
        sys.meta_path.insert(0, Finder())
