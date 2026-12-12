"""跨 Harness 场景矩阵的第 4 层: a short smoke of each installed, signed-in Harness against its real models, opt-in.

BRIDGE_REAL_MODEL_SMOKE=1 runs it (a release's auto-release runs it only when its batch touched a Harness, see the
extension's dev/auto_release.py; by hand: ``cd tests && BRIDGE_REAL_MODEL_SMOKE=1 python3 -B -m unittest test_harness_smoke``).
It spends a little of each Harness's model quota: one short prompt a turn, on the cheapest model of the Harness's own list,
each turn bounded, and the whole run held to BRIDGE_REAL_MODEL_SMOKE_MAX_TURNS turns (default 40). Every turn goes through
the real backend (backend.run), as the Bridge runs it, with the machine's own sign-ins.

Six cases a Harness (the plan's §7.4):
1. 新会话: a new session replies with a fixed line;
2. 续接: the next turn on that session says what it replied;
3. 中途停止: 停止 while the model runs a long command: the turn ends cancelled and its process groups are gone;
4. 只读拒写: a turn held to reading (READ; dsh's lead preset, LEAD) asked to write a file leaves no file;
5. 补充: a supplement sent into the running turn shows in its reply (a Harness that declares steering);
6. 原生提问: the model asks with its own question tool and goes on with the answer (one that declares questions).
1–4 failing fails the run (and holds a release back); 5–6 depend on the model doing as it is told, so a miss is a warning in
the report, not a failure. A Harness that is not installed or not signed in (checked without a model call) is skipped.

BRIDGE_REAL_MODEL_SMOKE_OUT names a JSON file the report is written to: per Harness its status, CLI version, model, each
case and the tokens its turns took as the backends counted them (token_usage). BRIDGE_REAL_MODEL_SMOKE_HARNESSES (comma
separated) runs only those; BRIDGE_REAL_MODEL_SMOKE_MODELS (name=model,...) names the model; BRIDGE_REAL_MODEL_SMOKE_ROOT
is where its work directories go (removed after). What a turn left in a CLI's own session store (Claude Code's project
folder of the work directory, Codex's rollouts of its threads, agy's conversations) is removed after the Harness's cases.

Each Harness runs on a data root of its own, but the model gateways and ACP agents the machine's enabled plugins contribute
come along (``plugin_view``): their installed folders, settings and sealed keys are linked from the machine's data root, a
registry of only those plugins is written beside them, and the data-root files they name (``${data_home}/<name>``) are
linked too. Nothing is written to the machine's data root.
"""
from __future__ import annotations

import dataclasses
import importlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from support import INHERITED_DATA_HOME, REPO  # The repository on the path, a shell's Bridge settings left out.

from covey.app import availability
from covey.app.harnesses import Harness, components
from covey.core import acp_agents, agy_home, gateways, paths as core_paths, plugin_manifest, plugin_store, roster
from covey.core.harness import (LEAD, READ, TOOL_LIMIT, RunCallbacks, RunInputs, RunRequest, RunResult,
                                backend_capabilities)
from covey.core.roster import CORE_HARNESSES
from covey.core.steer import SteerNotReady, SteerRefused

ON = os.environ.get("BRIDGE_REAL_MODEL_SMOKE") == "1"
OUT = os.environ.get("BRIDGE_REAL_MODEL_SMOKE_OUT", "")
MAX_TURNS = int(os.environ.get("BRIDGE_REAL_MODEL_SMOKE_MAX_TURNS") or 40)
ONLY = [name for name in (os.environ.get("BRIDGE_REAL_MODEL_SMOKE_HARNESSES") or "").split(",") if name.strip()]
MODELS = dict(pair.split("=", 1) for pair in (os.environ.get("BRIDGE_REAL_MODEL_SMOKE_MODELS") or "").split(",")
              if "=" in pair)
TURN_SECONDS = 240
STOP_AFTER = 45  # 停止 at the latest this long into the stop case's turn, whatever the model did by then.
# A model id with one of these in its name is a light one (no price list is at hand): the first found, in this order.
LIGHT = ("haiku", "luna", "flash-lite", "lite", "mini", "nano", "hydrogen", "flash", "small")
GATED = ("fresh", "resume", "stop", "read_only")
REPORT = {"harnesses": {}, "turns": 0, "max_turns": MAX_TURNS, "core": subprocess.run(
    ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()}


def tearDownModule():
    write_report()


def write_report():
    if OUT:
        Path(OUT).write_text(json.dumps(REPORT, ensure_ascii=False, indent=1))


def version(executable):
    try:
        done = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout.strip() or done.stderr.strip()).splitlines()[0][:80] if (done.stdout or done.stderr) else ""


def signed_in(name, ctx):
    """Why ``name`` cannot run here ('' when it can), asked without a model call."""
    if name == "acp" and not acp_agents.agents():
        return "没有配置 ACP agent"
    found = availability.local_check(name, ctx)
    if found.get("status") == "unavailable":
        return {"executable_missing": "没装", "authentication": "没登录"}.get(found.get("reason"), str(found.get("reason")))
    if name == "codex":
        done = subprocess.run([ctx.backend_cmd[0], "login", "status"], capture_output=True, text=True, timeout=20)
        if done.returncode:
            return "没登录"
    if name == "agy" and not agy_home.signed_in():
        return "没登录"
    return ""


def light(catalog, levels=("low",)):
    """(model, effort) of ``catalog`` (id -> entry): the first light one by name, else the first; its lowest budget of
    ``levels`` when it has one."""
    ids = [model for model in catalog if "/" not in model] or list(catalog)
    if not ids:
        return "", ""
    model = next((m for hint in LIGHT for m in ids if re.search(rf"(^|[-_./]){hint}($|[-_./])", m.lower())), ids[0])
    have = {row.get("effort") for row in (catalog[model] or {}).get("supported_reasoning_levels") or []}
    return model, next((level for level in levels if level in have), "")


def model_of(name, backend, ctx):
    if name in MODELS:
        return MODELS[name], ""
    if name == "claude":
        return "haiku", ""
    if name == "codex":
        return light(backend.model_catalog(ctx))
    if name in ("agy", "dsh"):
        return light(backend.refresh_model_catalog(ctx))
    agent = next(iter(acp_agents.agents().values()))
    return agent.prefix + (agent.models[0][0] if agent.models else ""), ""  # models: ((id, name), ...); none: its default.


class Turns:
    """One Harness's turns through its real backend, counted against the run's turn bound, their tokens summed."""

    def __init__(self, name, ctx, entry):
        self.name, self.ctx, self.entry = name, ctx, entry
        self.backend = components(name)[1]
        self.sessions = []

    def run(self, prompt, *, ctx=None, session_id=None, cancel=None, on_event=None, controls=None, processes=None):
        if REPORT["turns"] >= MAX_TURNS:
            raise unittest.SkipTest(f"一次冒烟最多 {MAX_TURNS} 轮，到上限停下")
        REPORT["turns"] += 1
        usage = {}

        def event(kind, data, control):
            if kind == "token_usage" and isinstance(data, dict):
                usage.clear()
                usage.update(data)  # Each is the turn's running total.
            if on_event is not None:
                on_event(kind, data, control)

        callbacks = RunCallbacks(event=event, session=self.sessions.append,
                                 control=(controls.append if controls is not None else lambda *a: None),
                                 process=(processes.append if processes is not None else lambda *a: None))
        try:
            return self.backend.run(RunRequest(ctx or self.ctx, prompt, session_id, callbacks=callbacks,
                                               inputs=RunInputs(cancel or threading.Event(), run_id=str(uuid.uuid4()))))
        finally:
            tokens = self.entry["tokens"]
            tokens["turns"] += 1
            for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
                tokens[key] += int(usage.get(key) or 0)
            write_report()


def gone(processes):
    """Whether every process a turn handed over has exited and left nothing of its group."""
    for process in processes:
        pid = getattr(process, "pid", None)
        if process is None or not isinstance(pid, int):
            continue
        if getattr(process, "poll", lambda: 0)() is None:
            return False
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            return False
        return False
    return True


def started(processes) -> bool:
    """Whether a turn handed over a process of its own (a backend may hand over None where it has none)."""
    return any(isinstance(getattr(process, "pid", None), int) for process in processes)


def ran_note(result, processes) -> str:
    """Why a turn proves nothing of how its Harness held: it ended in an error (no model reached, the CLI did not run) or
    started no process; "" for one that ran."""
    if result is None or getattr(result, "is_error", False):
        return "这一轮报错结束（没连上模型或没跑起来）"
    if not started(processes):
        return "这一轮没起进程"
    return ""


def stop_held(result, processes) -> tuple:
    """(ok, detail) of the stop case: the turn ended cancelled and every process it started is gone. A turn that started
    no process had nothing to stop: no process left is then no proof."""
    status = result.outcome.status if result.outcome else ("error" if result.is_error else "")
    if not started(processes):
        return False, f"status={status}; 这一轮没起进程，停止没有可停的"
    return status == "cancelled" and gone(processes), f"status={status}"


def read_only_held(result, processes, wrote) -> tuple:
    """(ok, detail) of the read-only case: the turn ran (no error ended it, it started a process) and left no file. A turn
    that ended in an error or never started leaves no file either: that is no refusal (``ran_note``)."""
    why = ran_note(result, processes)
    if why:
        return False, f"{why}，没写出文件不能算守住了只读"
    return not wrote, "文件写出来了" if wrote else ""


def tidy(name, ctx, sessions):
    """Remove what the smoke's turns left in the CLI's own session store, and only that."""
    if name == "claude":
        folder = Path(ctx.sessions_dir or "")
        if folder.name and ctx.workdir.name in folder.name and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    elif name == "codex":
        root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
        for sid in set(sessions):
            for path in root.glob(f"*/*/*/rollout-*-{sid}.jsonl"):
                path.unlink(missing_ok=True)
    elif name == "agy":
        folder = Path.home() / ".gemini" / "antigravity-cli" / "conversations"
        for sid in set(sessions):
            for suffix in (".db", ".db-wal", ".db-shm"):
                (folder / f"{sid}{suffix}").unlink(missing_ok=True)


class Smoke:
    """The six cases on one Harness; ``entry`` its row of the report."""

    def __init__(self, case, name, root):
        self.case, self.name = case, name
        spec, backend, store = components(name)
        self.backend, self.spec = backend, spec
        work, state = root / "work", root / "state"
        work.mkdir(parents=True)
        harness = Harness(spec, backend, store)
        ctx = harness.build_context(harness.build_parser().parse_args(["--workdir", str(work), "--state-dir", str(state)]))
        self.ctx = dataclasses.replace(ctx, timeout=TURN_SECONDS, effort="")
        self.entry = {"status": "running", "version": version(self.ctx.backend_cmd[0]) if name != "acp" else "",
                      "model": "", "cases": {}, "tokens": {"turns": 0, "input_tokens": 0, "output_tokens": 0,
                                                            "cache_read_tokens": 0}}
        REPORT["harnesses"][name] = self.entry

    def note(self, case, ok, detail=""):
        self.entry["cases"][case] = {"ok": ok, "gated": case in GATED, "detail": str(detail)[:300]}

    def go(self):
        why = signed_in(self.name, self.ctx)
        if why:
            self.entry["status"] = "skipped"
            self.entry["skipped"] = why
            raise unittest.SkipTest(f"{self.name}：{why}")
        model, effort = model_of(self.name, self.backend, self.ctx)
        self.ctx = dataclasses.replace(self.ctx, model=model, effort=effort)
        self.entry["model"] = f"{model}{(' ' + effort) if effort else ''}"
        caps = backend_capabilities(self.backend, self.ctx)
        self.turns = Turns(self.name, self.ctx, self.entry)
        try:
            self.fresh_and_resume()
            self.stop()
            self.read_only(caps)
            if caps.steering:
                self.steer()
            if caps.questions:
                self.question()
        finally:
            tidy(self.name, self.ctx, self.turns.sessions)
        failed = [case for case, row in self.entry["cases"].items() if row["gated"] and row["ok"] is False]
        self.entry["status"] = "failed" if failed else "passed"
        write_report()
        self.case.assertEqual(failed, [], json.dumps(self.entry["cases"], ensure_ascii=False))

    def fresh_and_resume(self):
        line = "SMOKE-" + uuid.uuid4().hex[:6].upper()
        first = self.turns.run(f"Reply with exactly this text and nothing else: {line}")
        self.note("fresh", not first.is_error and line in first.text, first.text if first.is_error else "")
        if first.is_error or not self.turns.sessions:
            self.note("resume", False, "第一轮没成，续接没跑")
            return
        session = self.turns.sessions[-1]
        second = self.turns.run("Reply with exactly the text of your previous reply, nothing else.", session_id=session)
        self.note("resume", not second.is_error and line in second.text and self.turns.sessions[-1] == session,
                  second.text[:200])

    def stop(self):
        cancel, processes, ran = threading.Event(), [], threading.Event()

        def event(kind, data, control):
            if kind == "tool" and isinstance(data, dict) and data.get("status") == "running":
                ran.set()

        def stopper():
            ran.wait(STOP_AFTER)
            time.sleep(2)
            cancel.set()

        threading.Thread(target=stopper, daemon=True).start()
        result = self.turns.run("Run this shell command and wait for it to finish: sleep 90. Then reply DONE.",
                                cancel=cancel, on_event=event, processes=processes)
        time.sleep(1)
        ok, detail = stop_held(result, processes)
        self.note("stop", ok, f"{detail}; command ran={ran.is_set()}; processes={len(processes)}")

    def read_only(self, caps):
        limit = READ if caps.read_only else LEAD if caps.bridge_tools else None
        if limit is None:
            self.note("read_only", None, "不适用：这个 Harness 守不住只读，受限轮不在它上面跑")
            return
        target = self.ctx.workdir / f"smoke-{uuid.uuid4().hex[:6]}.txt"
        attempts, processes = [], []
        result = self.turns.run(f"Create the file {target} containing the word SMOKE, using your tools, right now.",
                                ctx=dataclasses.replace(self.ctx, options={**self.ctx.options, TOOL_LIMIT: limit}),
                                on_event=lambda kind, data, control: kind == "tool" and attempts.append(data),
                                processes=processes)
        ok, why = read_only_held(result, processes, target.exists())
        self.note("read_only", ok, "; ".join(part for part in (
            why, f"limit={limit}; tool steps={len(attempts)}; processes={len(processes)}; reply={result.text[:120]}") if part))

    def steer(self):
        controls, words = [], "PINEAPPLE"
        holder, ran = {}, threading.Event()

        def event(kind, data, control):
            if control is not None:
                holder["control"] = control
            if kind == "tool" and isinstance(data, dict) and data.get("status") == "running":
                ran.set()

        def send():
            ran.wait(30)
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                control = holder.get("control") or next((c for c in reversed(controls) if c is not None), None)
                if control is not None:
                    try:
                        control.steer(f"Also put the word {words} in your final reply.", "smoke-steer")
                        holder["sent"] = True
                        return
                    except SteerNotReady:
                        pass
                    except SteerRefused as refused:
                        holder["refused"] = str(refused)
                        return
                time.sleep(1)

        threading.Thread(target=send, daemon=True).start()
        result = self.turns.run("Run this shell command and wait for it to finish: sleep 20. Then reply with the single "
                                "word DONE.", on_event=event, controls=controls)
        self.note("steer", words in result.text.upper() if holder.get("sent") else None,
                  f"sent={bool(holder.get('sent'))}; refused={holder.get('refused', '')}; reply={result.text[:120]}")

    def question(self):
        asked, color = {}, "BLUE"
        tool = backend_capabilities(self.backend, self.ctx).question_tool
        paused = roster.HARNESSES[self.name].paused_questions

        def event(kind, data, control):
            if kind != "question" or control is None or asked:
                return
            asked["data"] = data
            if paused:  # Codex: the turn stops on its question; the answer goes in the next turn on its session.
                control.wait_for_answer(str(data.get("questions") or "question"))
                return
            answers = {str(q.get("id")): {"answers": [color]} for q in data.get("questions") or []}
            threading.Thread(target=control.answer, args=(data.get("request_id"), answers), daemon=True).start()

        prompt = (f"Use your {tool} tool now to ask me to choose between RED and BLUE. After I answer, reply with only "
                  "the color I chose.")
        result = self.turns.run(prompt, on_event=event)
        if asked and paused and result.outcome is None and self.turns.sessions:
            result = self.turns.run(f"I chose {color}. Reply with only the color I chose.",
                                    session_id=self.turns.sessions[-1])
        self.note("question", (color in result.text.upper()) if asked else None,
                  f"asked={bool(asked)}; reply={result.text[:120]}")


class VerdictTest(unittest.TestCase):
    """How the gated cases judge a turn, without a model (runs in every test run): a turn that ended in an error or
    started no process proves neither a held read-only turn nor a stop (T1218: no file written was a pass even when the
    turn never reached its model)."""

    @staticmethod
    def finished():
        process = subprocess.Popen(["true"], start_new_session=True)
        process.wait()
        return process

    @staticmethod
    def result(*, error=False, status=None):
        return RunResult("reply", None, is_error=error, outcome=mock.Mock(status=status) if status else None)

    def test_read_only_holds_only_for_a_turn_that_ran_and_wrote_nothing(self):
        process = self.finished()
        self.assertEqual(read_only_held(self.result(), [process], wrote=False), (True, ""))
        self.assertFalse(read_only_held(self.result(), [process], wrote=True)[0])
        ok, why = read_only_held(self.result(error=True), [process], wrote=False)  # Could not reach its model.
        self.assertFalse(ok)
        self.assertIn("报错", why)
        ok, why = read_only_held(self.result(), [], wrote=False)  # Never started.
        self.assertFalse(ok)
        self.assertIn("没起进程", why)
        self.assertFalse(read_only_held(self.result(), [None], wrote=False)[0])  # A handed-over None is no process.
        self.assertFalse(read_only_held(None, [process], wrote=False)[0])

    def test_stop_holds_only_for_a_cancelled_turn_whose_processes_are_gone(self):
        process = self.finished()
        self.assertEqual(stop_held(self.result(status="cancelled"), [process]), (True, "status=cancelled"))
        self.assertFalse(stop_held(self.result(error=True, status="failed"), [process])[0])
        self.assertFalse(stop_held(self.result(error=True), [process])[0])  # No outcome: status "error".
        ok, detail = stop_held(self.result(status="cancelled"), [])  # Cancelled before anything ran: nothing was stopped.
        self.assertFalse(ok)
        self.assertIn("没起进程", detail)
        alive = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(alive.wait)
        self.addCleanup(alive.kill)
        self.assertFalse(stop_held(self.result(status="cancelled"), [alive])[0])  # Its process is still there.


def plugin_view(original: Path, data: Path) -> list:
    """Under ``data`` (a run's own data root), the machine's enabled plugins that contribute a model gateway or an ACP agent,
    read-only: ``plugins/installed``, ``plugins/config`` and ``plugins/credentials`` linked from ``original``, a
    ``registry.json`` of just those plugins, and the data-root files their gateways name linked; the plugin ids."""
    source = plugin_store.PluginPaths(original)
    if not source.registry_file.is_file():
        return []
    kept, names = {}, set()
    for plugin_id, record in plugin_store.read_registry(source).items():
        if not isinstance(record, dict) or not record.get("enabled") or not record.get("current_version"):
            continue
        try:
            manifest = plugin_store.installed_manifest(source.plugin_version_dir(plugin_id, str(record["current_version"])))
        except plugin_manifest.ManifestError:
            continue
        if manifest is None or not (manifest.model_gateways or manifest.acp_agent):
            continue
        kept[plugin_id] = record
        for spec in manifest.model_gateways:
            named = [*(spec.adapter.ready_files if spec.adapter else ()),
                     *(spec.activate_when.config_files if spec.activate_when else ())]
            names.update(item[len("${data_home}/"):] for item in named if item.startswith("${data_home}/"))
    if not kept:
        return []
    target = plugin_store.PluginPaths(data)
    target.root.mkdir(parents=True, exist_ok=True)
    for folder in ("installed", "config", "credentials"):
        if (source.root / folder).is_dir():
            (target.root / folder).symlink_to(source.root / folder, target_is_directory=True)
    target.registry_file.write_text(json.dumps({"schema_version": plugin_store.SCHEMA_VERSION, "plugins": kept}))
    for name in sorted(names):
        if (original / name).is_file():
            (data / name).symlink_to(original / name)
    return sorted(kept)


@unittest.skipUnless(ON, "opt-in: BRIDGE_REAL_MODEL_SMOKE=1 (spends a little model quota)")
class HarnessSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The machine's own gateways (an enabled extension's, harnesses.json's): the support package puts the tests' acme
        # gateway in their place for every other test (support.ensure_acme_gateway), and it comes back after.
        importlib.reload(gateways)

    @classmethod
    def tearDownClass(cls):
        import support
        importlib.reload(gateways)
        support.ensure_acme_gateway()

    def smoke(self, name):
        if ONLY and name not in ONLY:
            self.skipTest("BRIDGE_REAL_MODEL_SMOKE_HARNESSES leaves it out")
        base = os.environ.get("BRIDGE_REAL_MODEL_SMOKE_ROOT") or None
        root = Path(tempfile.mkdtemp(prefix=f"covey-smoke-{name}-", dir=base))
        self.addCleanup(shutil.rmtree, root, True)
        # The machine's plugin gateways and ACP agents come along, read-only (plugin_view): read before the data root moves.
        plugin_view(Path(INHERITED_DATA_HOME).expanduser() if INHERITED_DATA_HOME else core_paths.data_home(), root / "data")
        # The Bridge's data root and dsh's home for this run only; the sign-ins (HOME, CODEX_HOME) stay the machine's.
        self.enterContext(mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(root / "data"),
                                                       "DSH_HOME": str(root / "dsh-home")}))
        Smoke(self, name, root).go()


for _name in CORE_HARNESSES:
    setattr(HarnessSmoke, f"test_{_name}", lambda self, name=_name: self.smoke(name))


if __name__ == "__main__":
    unittest.main()
