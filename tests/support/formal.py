"""What a failing tests/test_formal_*.py ends its message with: the code and its Lean model in formal/ went apart."""
from __future__ import annotations


def out_of_sync(code: str, model: str) -> str:
    """The line a failed check of ``code`` (core/inbound_ledger.py) against ``model`` (Inbound.lean) ends with."""
    return (f"{code} and formal/CoveyFormal/{model} went apart. A rule changed on purpose: change the model first, then "
            "python3 -B scripts/formal_check.py --write, then the code (formal/README.md 日常同步); otherwise the code "
            "is what to put back.")
