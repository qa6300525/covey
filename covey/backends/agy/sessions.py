"""Where Antigravity (agy) keeps its conversations on this machine, as the Bridge's session store
(AntigravitySessionStore): a topic's in its own store under the real ~/.gemini (backends/agy/home.py ``store``), any
other in agy's shared ``conversations`` directory."""
from __future__ import annotations

from pathlib import Path

from covey.backends.agy.home import STORES
from covey.core.harness import UUID_RE


def native_home():
    """Where agy keeps its settings, conversations and logs."""
    return Path.home() / ".gemini" / "antigravity-cli"


class AntigravitySessionStore:
    def sessions_dir(self, workdir):
        return native_home() / "conversations"

    def transcript(self, workdir, session_id):
        """The conversation's database: in its topic's directory (backends/agy/home.py ``store``), else the shared one."""
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            return None
        own = sorted((native_home().parent / STORES).glob(f"*/conversations/{session_id}*"))
        return next(iter(own + sorted(self.sessions_dir(workdir).glob(f"{session_id}*"))), None)

    def log_transcript(self, workdir, session_id) -> Path | None:
        """The conversation's JSONL transcript under brain/<id>/.system_generated/logs, or None."""
        if not isinstance(session_id, str) or not UUID_RE.fullmatch(session_id):
            return None
        logs = native_home() / "brain" / session_id / ".system_generated" / "logs"
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            candidate = logs / name
            if candidate.is_file():
                return candidate
        return None
