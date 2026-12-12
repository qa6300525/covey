#!/usr/bin/env python3
"""Offline comparison of the prompts and the code guards around them: 27 cases (tests/golden/prompt_eval.jsonl) taken from
what went wrong in real turns, each run against the code without a model, on this checkout and, with ``--base``, on
another revision too, so a change to the rules or the guards shows what it fixed and that nothing that held before broke.

    python3 -B scripts/prompt_eval.py                       # this checkout: every case must pass
    python3 -B scripts/prompt_eval.py --base origin/main    # and the same cases on that revision, side by side
    python3 -B scripts/prompt_eval.py --json out.json       # the results as JSON too

Dimensions: ``ask`` (问题卡退回, core/question_gate.py), ``display`` (local file links, cards/elements.py md),
``format`` (the reminder after a long reply, core/reply_check.py format_reminder), ``fact`` (实查观测, core/fact_check.py),
``memory`` (what the memory learner refuses, app/memory/memory_learn.py refusal) and ``rules`` (what the rules must still
say, and their size: tests/test_prompt_budget.py has every ceiling).

A case a revision has no code for is ``n/a`` there (its guard did not exist yet), never a failure of that revision. The
exit status is 1 when a case fails on this checkout, or passed on the base and fails here (a regression). A base is
read from ``git archive`` into a temporary directory and run there by this same script (``--root``); nothing of the
checkout is changed. No model is called: a live A/B run of the rules on a model is a separate, manual job.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CASES = REPO / "tests" / "golden" / "prompt_eval.jsonl"
PASS, FAIL, NA = "pass", "fail", "n/a"


def load(path: Path = CASES) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _text(given: dict, key: str) -> str:
    """``given[key]``, or ``key + "_repeat"``'s [words, times] repeated, or ``key + "_repeat_folded"``'s inside <details>."""
    if key in given:
        return given[key]
    if key + "_repeat" in given:
        words, times = given[key + "_repeat"]
        return "结论。\n\n" + words * times
    if key + "_repeat_folded" in given:
        words, times = given[key + "_repeat_folded"]
        return "结论。\n\n<details><summary>明细</summary>\n\n" + words * times + "\n\n</details>"
    return ""


def ask(given: dict, expect: dict) -> tuple[bool, dict]:
    from covey.core import question_gate

    bounce = question_gate.check(given["questions"], reply=_text(given, "reply"), request=given.get("request", ""),
                                 first_turn=bool(given.get("first_turn")))
    reasons = list(bounce.reasons) if bounce else []
    prompt = bounce.prompt(question_gate.LEAD if given.get("lead") else question_gate.CHECKPOINT) if bounce else ""
    ok = (reasons == expect["bounce"] and ("labels" not in expect or list(bounce.labels) == expect["labels"])
          and all(words in prompt for words in expect.get("prompt_has", ()))
          and not any(words in prompt for words in expect.get("prompt_lacks", ())))
    return ok, {"bounce": reasons}


def display(given: dict, expect: dict) -> tuple[bool, dict]:
    from covey.cards.elements import md

    shown = md(given["text"])["content"]
    return shown == expect["shown"], {"shown": shown}


def format_(given: dict, expect: dict) -> tuple[bool, dict]:
    from covey.core.reply_check import format_reminder, reply_shape

    line = format_reminder(reply_shape(_text(given, "text")))
    return bool(line) == expect["remind"] and all(words in line for words in expect.get("has", ())), {"line": line}


def fact(given: dict, expect: dict) -> tuple[bool, dict]:
    import time

    from covey.core import fact_check
    from covey.core.trace import ToolTrace

    with tempfile.TemporaryDirectory() as root:
        for name in given.get("files", ()):
            path = Path(root) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        trace = ToolTrace()
        for n, command in enumerate(given.get("commands", ())):
            trace.accept("tool", {"id": f"s{n}", "name": "bash", "detail": command, "status": "completed",
                                  "started_at": time.time()})
        found = fact_check.check(given["reply"], trace=trace, workdir=root)
    ok = all(found["files"]["unfound"] == value if key == "unfound" else found[key] == value for key, value in expect.items())
    return ok, {key: found[key] for key in ("files", "commits", "tests")}


def memory(given: dict, expect: dict) -> tuple[bool, dict]:
    from covey.app.memory.memory_learn import refusal

    why = refusal(given["text"], given["quote"])
    return why == expect["refused"], {"refused": why}


def rules(given: dict, expect: dict) -> tuple[bool, dict]:
    from covey.app.prompts import butler_rules, constraints
    from covey.app.project.project_lead import lead_rules
    from covey.core.checkpoint import checkpoint_rules

    topic = constraints("Claude Code") + "\n" + checkpoint_rules(topic_first=True)
    if "has" in expect:
        missing = [words for words in expect["has"] if words not in topic]
        return not missing, {"missing": missing}
    sizes = {"constraints.topic": constraints("Claude Code"), "rules.butler": butler_rules(),
             "rules.lead": lead_rules(None, noted=True), "checkpoint.topic": checkpoint_rules(topic_first=True)}
    sizes = {name: len(text.encode("utf-8")) for name, text in sizes.items()}
    return all(sizes[name] <= ceiling for name, ceiling in expect["within"].items()), {"bytes": sizes}


HANDLERS = {"ask": ask, "display": display, "format": format_, "fact": fact, "memory": memory, "rules": rules}


def run(cases: list[dict]) -> list[dict]:
    """Each case's result here: its status (PASS, FAIL, or NA when this code has no guard for it) and what it got."""
    saved = dict(os.environ)
    os.environ.clear()  # The machine's own COVEY_ settings would change what the rules say: the cases run without them.
    os.environ.update({name: value for name, value in saved.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))})
    found = []
    try:
        for case in cases:
            try:
                ok, got = HANDLERS[case["dimension"]](case["input"], case["expect"])
                status = PASS if ok else FAIL
            except (ImportError, AttributeError, TypeError) as exc:  # This revision has no such guard, or not this way.
                status, got = NA, {"error": f"{type(exc).__name__}: {exc}"}
            found.append({"id": case["id"], "dimension": case["dimension"], "title": case["title"], "status": status,
                          "got": got})
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return found


def at_base(rev: str, cases_path: Path) -> list[dict]:
    """The cases run on revision ``rev`` (its ``covey`` package, this script and these cases)."""
    with tempfile.TemporaryDirectory(prefix="prompt-eval-") as tmp:
        archive = subprocess.run(["git", "-C", str(REPO), "archive", rev, "covey"], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp, filter="data")
        out = Path(tmp) / "results.json"
        subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--root", tmp, "--cases", str(cases_path),
                        "--json", str(out), "--quiet"], cwd=tmp, check=False)
        return json.loads(out.read_text(encoding="utf-8"))["head"]


def table(head: list[dict], base: list[dict] | None) -> str:
    by_id = {row["id"]: row for row in base or ()}
    lines = ["| 例 | 维度 | 说明 | " + ("基线 | " if base is not None else "") + "这一版 |",
             "| --- | --- | --- | " + ("--- | " if base is not None else "") + "--- |"]
    for row in head:
        old = (by_id.get(row["id"], {}).get("status", NA) + " | ") if base is not None else ""
        lines.append(f"| {row['id']} | {row['dimension']} | {row['title']} | {old}{row['status']} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="a revision to run the same cases on, side by side")
    parser.add_argument("--cases", default=str(CASES))
    parser.add_argument("--json", help="write the results here")
    parser.add_argument("--root", help=argparse.SUPPRESS)  # The checkout whose covey package is run (a base's archive).
    parser.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(args.root) if args.root else REPO))
    cases = load(Path(args.cases))
    head = run(cases)
    base = at_base(args.base, Path(args.cases)) if args.base else None
    passed = sum(row["status"] == PASS for row in head)
    regressed = [row["id"] for row in head if row["status"] != PASS
                 and any(old["id"] == row["id"] and old["status"] == PASS for old in base or ())]
    summary = {"cases": len(cases), "pass": passed, "fail": [row["id"] for row in head if row["status"] == FAIL],
               "n/a": [row["id"] for row in head if row["status"] == NA], "regressed": regressed}
    if base is not None:
        summary["base"] = {"rev": args.base, "pass": sum(row["status"] == PASS for row in base),
                           "n/a": sum(row["status"] == NA for row in base)}
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": summary, "head": head, "base": base}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    if not args.quiet:
        print(table(head, base))
        print(json.dumps(summary, ensure_ascii=False))
    return 1 if summary["fail"] or summary["n/a"] or regressed else 0


if __name__ == "__main__":
    sys.exit(main())
