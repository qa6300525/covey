"""Per-turn fingerprints for resumed prompts. Only a successful preceding job in the same session is a baseline."""
from __future__ import annotations

import hashlib
import json


class PromptDelta:
    def __init__(self, previous=None):
        self.previous = previous if isinstance(previous, dict) else {}
        self.current = {}

    def changed(self, name, value) -> bool:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(data.encode()).hexdigest()[:24]
        self.current[name] = digest
        return self.previous.get(name) != digest

    def removed(self, prefix):
        return [name[len(prefix):] for name in self.previous if name.startswith(prefix) and name not in self.current]
