"""更改主目录 at the Bridge (docs/operations.md 换主目录; docs/web.md 数据约定 v54): the web page's ``home_check``, ``home_set`` and
``home_switch_cancel`` (app/web/web_settings.py), the change's steps, and the new Bridge's look at itself. The record is
core/home_switch.py's <state>/home-switch.json; the manifest is changed only by service/manager.py ``move_home``.

- ``home_check``: core/home.py ``check_home`` of the path (read only, a probe file written and removed), kept as a ``checked``
  record that the home block shows CHECK_FRESH seconds.
- ``home_set``: the path checked again, the mode (``seed`` Covey 新建 / ``adopt`` 接管) and home.json's settings checked, a
  ``queued`` record written; its receipt goes to the page first (rule 6: the operation is finished before anything restarts),
  and only its follow-up (app/card_lanes.py ``after_ack``) moves it to ``waiting``. A Bridge that restarted between the two finds
  ``queued`` from another process and cancels it: the change is never made twice, nor made from an operation the page was told
  was uncertain.
- ``waiting``: every WAIT_EVERY seconds, service/manager.py ``restart_refusals`` (what a restart would cut short: a job
  without a runner of its own, a launch form creating its worktree, a 代答 batch being sent). The topics running in their own
  task runners are never waited for: the next Bridge takes them over and they finish in the home they started in. WAIT_MOST
  seconds of refusals end it as ``timeout``, nothing changed.
- ``preparing``: ``seed`` makes the home (core/home.py ``seed_home``); ``adopt`` with ``add_rules`` puts Covey's standard part at
  the top of its AGENTS.md through core/home_files.py ``save`` (the old text kept as a snapshot first); home.json's settings
  written (the page's, or for a home Covey made the defaults when there is none; the old text kept in the record); the long-lived topics of the old home that never started in it (the butler, its
  tracks, the projects' leads) are pinned to it (``pin``: core/home.py ``pinned``). A failure ends it as ``failed``.
- ``restarting``: ``move_home``; the Manager replaces the Bridge.
- ``verifying``: the new Bridge (another process, ``settle``) checks that its home is the new one, can be listed and written, and
  ``refresh``es it: ``done``, or the old manifest put back (``restore_home``) as ``rolled_back``. A Bridge that never comes up
  is the Manager's to roll back (service/manager.py ``settle_home_switch``).
- The owner hears of the end in the private chat once (core/home_switch.py TOLD, ``told``); a ``rolled_back`` change has
  home.json put back first.
"""
from __future__ import annotations

import dataclasses
import json
import os
import secrets
import threading
import time
from pathlib import Path

from covey.core import home as homes, home_files, home_switch as records
from covey.core.state import Unreadable, read_object, update_json, write_private_text

WAIT_EVERY = 30.0  # Seconds between two looks at what a restart would cut short.
WAIT_MOST = 600.0  # Seconds of such refusals a change waits before it ends as ``timeout``.
CHECK_FRESH = 60.0  # Seconds a ``checked`` record is shown on the home block.
SHOWN = 7 * 86400  # Seconds an ended change is shown on the home block, unless the owner put it away (``dismissed``).
IDLE = 300.0  # Seconds between two looks at the record while no change is under way.
MODES = ("seed", "adopt")
PAYLOAD = ("path", "mode", "add_rules", "config")
_WAKE = threading.Event()  # ``home_set``'s follow-up wakes the thread at once.


def wake() -> None:
    _WAKE.set()


# -- what the page may do -------------------------------------------------------------------------------------------------

def install_dirs() -> list:
    """The code Covey runs from (this release or checkout) and its extensions' directories: never a home (``check_home``)."""
    from covey.core import extensions
    return [str(extensions.ROOT), *extensions.search_path()]


def check(state_dir, current, path) -> homes.Check:
    """``check_home`` of ``path`` for this deployment: its state and data directories, its code, ``current`` the home now."""
    from covey.core.paths import data_home
    return homes.check_home(path, state_dir=state_dir, data_root=str(data_home()), install_dirs=install_dirs(),
                            current=str(current) if current else None)


def manifest_of(state_dir) -> dict | None:
    """The service manifest of ``state_dir`` in this Bridge's Manager (COVEY_SERVICE_ROOT), None when it is not run by one."""
    from covey.core import env as cenv
    from covey.core.paths import service_root
    from covey.core.process import service_key
    if cenv.get("COVEY_MANAGED") != "1":
        return None
    try:
        found = json.loads((service_root() / "services" / (service_key(Path(state_dir).resolve()) + ".json")).read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def can_switch(state_dir, current) -> bool:
    """Whether the page may change the home: a Bridge its Manager runs, registered as running in ``current`` with a ``--workdir``
    (``move_home`` changes that), never one started by hand."""
    manifest = manifest_of(state_dir)
    if not manifest or manifest.get("desired_state") != "running" or not current:
        return False
    command = manifest.get("command") if isinstance(manifest.get("command"), list) else []
    has = any(word == "--workdir" or str(word).startswith("--workdir=") for word in command)
    try:
        same = Path(str(manifest.get("workdir"))).resolve() == Path(str(current)).resolve()
    except (OSError, RuntimeError):
        return False
    return has and same


def first_words(found: homes.Check) -> str:
    """What the first item of ``found`` that failed says."""
    return next((item["words"] for item in found.items if not item["ok"]), "")


def checked(state_dir, current, payload) -> str:
    """``home_check``: ``path`` checked (``check``), kept as the ``checked`` record the home block shows CHECK_FRESH seconds;
    nothing written while a change is under way. The receipt."""
    path = payload.get("path")
    if not isinstance(path, str) or not path.strip() or len(path) > 1000:
        raise ValueError("要给新的主目录路径（path）")
    found = check(state_dir, current, path)
    target = str(Path(os.path.expanduser(path.strip())).resolve()) if os.path.isabs(os.path.expanduser(path.strip())) else path
    record = records.begin(state_dir, {"state": records.CHECKED, "from": str(current or ""), "to": target,
                                       "check": dataclasses.asdict(found)})
    if record is None:
        raise ValueError("正在换主目录，等这次换完再检查")
    return "检查通过" if found.ok else f"检查没通过：{first_words(found)}"


def mode_refusal(mode, facts) -> str:
    """Why ``mode`` cannot be used for a path with ``facts`` (check_home's); '' when it can."""
    if mode == "seed" and facts.get("exists") and not facts.get("empty") and not facts.get("seeded"):
        return "目录里已经有文件了，只能接管"
    if mode == "adopt" and not facts.get("exists"):
        return "目录还不存在，只能选 Covey 新建"
    return ""


def requested(state_dir, current, payload, *, op="", owner_chat="") -> dict:
    """``home_set``: the change asked for, checked and written as a ``queued`` record (its follow-up, ``go``, moves it on). ValueError
    says why not: no Manager to restart the Bridge, a change under way, the path's check, a mode the directory does not allow,
    home.json's settings. The record."""
    extra = sorted(set(payload) - {*PAYLOAD, "what"})
    if extra:
        raise ValueError(f"home_set 不认识 {extra[0]}")
    if not can_switch(state_dir, current):
        raise ValueError("这个 Covey 不是由服务托管的（或清单里没有 --workdir），网页上换不了主目录：在终端用 ./install --workdir <目录>")
    mode, rules = payload.get("mode"), payload.get("add_rules", False)
    if mode not in MODES:
        raise ValueError("mode 要是 seed（Covey 新建）或 adopt（接管）")
    if not isinstance(rules, bool):
        raise ValueError("add_rules 要是 true 或 false")
    found = check(state_dir, current, payload.get("path"))
    if not found.ok:
        raise ValueError(f"检查没通过：{first_words(found)}")
    refused = mode_refusal(mode, found.facts)
    if refused:
        raise ValueError(refused)
    config = payload.get("config")
    if config is not None:
        if not isinstance(config, dict):
            raise ValueError("config 要是产物目录设置（runs_template、sessions_template、cache_env、run_scope）")
        if config:
            config = dataclasses.asdict(home_files.check_config(dict(config), homes.read(state_dir)))
    target = str(Path(os.path.expanduser(str(payload["path"]).strip())).resolve())
    record = records.begin(state_dir, {"state": records.QUEUED, "from": str(Path(str(current)).resolve()), "to": target,
                                       "mode": mode, "add_rules": rules and mode == "adopt", "config": config or None,
                                       "op": str(op or ""), "pid": os.getpid(), "chat": owner_chat, "tries": 0})
    if record is None:
        raise ValueError("已经在换主目录了，等这次换完（或取消它）再改")
    return record


def go(state_dir, switch_id) -> None:
    """``home_set``'s follow-up, after its receipt: the change moves to ``waiting`` and the thread looks at once."""
    if records.move(state_dir, switch_id, records.WAITING, waiting=[]) is not None:
        wake()


def cancelled(state_dir, payload) -> str:
    """``home_switch_cancel``: a change still queued or waiting cancelled; an ended one (or a check) put away from the home
    block (``dismissed``). The receipt."""
    switch_id = payload.get("id")
    if not isinstance(switch_id, str) or not switch_id:
        raise ValueError("要给切换的 id")
    found = records.read(state_dir)
    if found is None or found.get("id") != switch_id:
        raise ValueError("这次切换已经不在了，页面会按最新的重画")
    if found.get("state") in (records.QUEUED, records.WAITING):
        if records.move(state_dir, switch_id, records.CANCELLED, error="你取消了") is not None:
            return "已取消，主目录没换"
        found = records.read(state_dir) or {}
    if found.get("state") in records.ENDED or found.get("state") == records.CHECKED:
        records.note(state_dir, switch_id, dismissed=True)
        return "已收起"
    raise ValueError("已经开始重启，取消不了了；没换成会自动换回")


def view(state_dir, now=None) -> dict | None:
    """The home block's ``switch`` (HomeSwitch): the latest change as the page draws it, None when there is none, a check older
    than CHECK_FRESH, an ended change older than SHOWN or put away."""
    found = records.read(state_dir)
    now = time.time() if now is None else now
    if found is None or found.get("dismissed"):
        return None
    state, at = found.get("state"), float(found.get("at") or 0)
    if state == records.CHECKED and now - at > CHECK_FRESH or state in records.ENDED and now - at > SHOWN:
        return None
    out = {"id": str(found.get("id") or ""), "state": state, "from": str(found.get("from") or ""),
           "to": str(found.get("to") or ""), "mode": found.get("mode") if found.get("mode") in MODES else "adopt",
           "waiting": [str(item) for item in found.get("waiting") or ()][:10], "since": float(found.get("since") or at),
           "at": at, "error": str(found.get("error") or "")}
    if found.get("add_rules"):
        out["add_rules"] = True
    if state == records.CHECKED and isinstance(found.get("check"), dict):
        out["check"] = found["check"]
    return out


# -- the change's steps ---------------------------------------------------------------------------------------------------

def waiting_words(refusals) -> list:
    """service/manager.py ``restart_refusals`` as the page and the owner read them."""
    out = []
    for line in refusals:
        if line.startswith("job #"):
            out.append(line.split(" (")[0].replace("job #", "任务 #") + " 没有自己的任务进程，重启会打断它")
        elif line.startswith("a launch form is creating its worktree"):
            out.append("启动卡正在建 worktree")
        elif line.startswith("a 代答 batch is being sent"):
            out.append("代答批次在发送")
        else:
            out.append(line)
    return out


def deploying(error) -> bool:
    return "a deploy is running" in str(error)


def add_rules(state_dir, home) -> str:
    """Covey's standard part at the top of the AGENTS.md of the taken-over ``home`` (core/home_files.py ``save``: the old text kept as a
    snapshot first, CLAUDE.md following as it does on the page), the deployment's (core/home.py ``standard_part`` of its home.json),
    then the 自己的约定 heading a home Covey made has (``OWN``) and the old text under it, as a new install's AGENTS.md is laid out;
    nothing when it has the marks already. The snapshot's name ('' for none)."""
    disk = home_files.read_disk(Path(home) / home_files.AGENTS)
    text = disk.text if disk.exists else ""
    if disk.exists and text is None:
        raise ValueError("AGENTS.md 不是 UTF-8 文本，加不了标准段")
    if homes.rules_version(text or "") is not None:
        return ""
    done = home_files.save(state_dir, home, home_files.AGENTS, base_sha=disk.sha,
                           text=homes.standard_part(homes.read(state_dir)) + homes.OWN + ("\n" + text if text else ""),
                           op="save")
    return done.get("snapshot") or ""


def long_lived(state_dir, chat) -> list:
    """The topic.json files of the long-lived topics of ``chat`` that never start in the home: the butler, its tracks, the leads."""
    from covey.core import butler, butler_tracks, projects
    from covey.core.topics import topic_file
    if not chat:
        return []
    state = Path(state_dir)
    ids = [butler.butler_topic_id(chat), *(butler_tracks.track_topic_id(chat, slot) for slot in range(1, butler_tracks.SLOTS + 1))]
    for record in projects.records(state, chat):
        pid = record.get("id") if isinstance(record, dict) else None
        if isinstance(pid, str) and pid:
            ids.append(projects.lead_topic_id(chat, pid))
    return [topic_file(state, topic_id) for topic_id in ids]


def pin(state_dir, chat, home) -> int:
    """The long-lived topics (``long_lived``) whose ``workdir`` is ``home`` and that never started in it pinned to it
    (``pinned_home``): their ``COVEY_HOME`` and search hook stay with their directory and session (core/home.py ``pinned``)
    after the service moves to another home. How many."""
    from covey.core.locks import LOCK
    count = 0
    for path in long_lived(state_dir, chat):
        data = read_object(path)
        workdir = data.get("workdir")
        if not data or data.get("home_start") is True or not isinstance(workdir, str) or not os.path.isabs(workdir):
            continue
        if os.path.normpath(workdir) != os.path.normpath(str(home)) or data.get("pinned_home") == workdir:
            continue
        with LOCK:
            try:
                update_json(path, lambda value: {**value, "pinned_home": workdir}, ensure_ascii=False, indent=2)
            except Unreadable:  # Left as it is: a record that cannot be read is never written over.
                continue
        count += 1
    return count


def prepare(state_dir, record) -> dict:
    """``preparing``: the new home made or its standard part added, home.json's settings written, the long-lived topics pinned.
    What the record keeps of it ({prepared, rules_snapshot, home_json, pinned}). Raises (OSError, ValueError) on a failure."""
    to, kept = Path(record["to"]), {}
    if record.get("mode") == "seed":
        made = homes.seed_home(to)
        if not homes.seeded(to):
            raise ValueError("新的主目录没建成（目录里已有别的文件，或写不进）")
        kept["prepared"] = made
    elif record.get("add_rules"):
        kept["rules_snapshot"] = add_rules(state_dir, to)
    # home.json: the settings the page sent; a home Covey made gets the defaults when there is none yet (as the first start in one
    # does, core/home.py migrate_v1), so its topics' rules name their outputs directory.
    wanted = record.get("config") if isinstance(record.get("config"), dict) else None
    if wanted is None and record.get("mode") == "seed" and not homes.configured(state_dir):
        wanted = dataclasses.asdict(homes.HomeConfig())
    if wanted is not None:
        try:
            kept["home_json"] = homes.path(state_dir).read_text(encoding="utf-8")
        except FileNotFoundError:
            kept["home_json"] = None
        homes.write(state_dir, homes.HomeConfig(**{key: wanted[key] for key in homes.HomeConfig.__dataclass_fields__
                                                   if key in wanted}))
    kept["pinned"] = pin(state_dir, record.get("chat") or "", record.get("from") or "")
    return kept


def put_back_config(state_dir, record) -> None:
    """home.json as it was before the change (``prepare`` kept it), for a change rolled back."""
    if "home_json" not in record:
        return
    before = record.get("home_json")
    if before is None:
        try:
            homes.path(state_dir).unlink()
        except FileNotFoundError:
            pass
    else:
        write_private_text(homes.path(state_dir), before)


def probe(folder: Path) -> bool:
    """Whether a file can be made and removed in ``folder``."""
    name = folder / f".covey-probe-{secrets.token_hex(4)}"
    try:
        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        name.unlink()
    except OSError:
        return False
    return True


def verify(current, record, config=None) -> str:
    """The new Bridge's look at itself (``verifying``): its home (``current``, its ``--workdir``) is the change's, it is a directory
    that can be listed and written, and ``refresh`` takes it (with ``config``, the deployment's home.json). '' when it passes,
    else why not."""
    to = Path(str(record.get("to")))
    try:
        if Path(str(current)).resolve() != to.resolve():
            return f"Covey 重启后用的还是 {current}，不是新的主目录"
        if not to.is_dir():
            return "新目录不在了"
        os.listdir(to)
    except OSError as exc:
        return f"新目录读不了（{exc.strerror or type(exc).__name__}）"
    if not probe(to):
        return "新目录写不进（权限不够）"
    try:
        homes.refresh(to, config)
    except OSError as exc:
        return f"新目录的规范文件刷新失败（{exc.strerror or type(exc).__name__}）"
    return ""


def notice_text(record) -> str:
    """The owner's line in the private chat for an ended change (core/home_switch.py TOLD)."""
    state, to, before = record.get("state"), record.get("to"), record.get("from")
    if state == records.DONE:
        return (f"主目录换好了：`{to}`。在跑的话题留在原来的目录（`{before}`）跑完，之后新开的话题从新目录开工。\n"
                f"服务清单和 install.json 已经改成新目录；以后在终端手工跑 deploy_bridge.sh 时，--workdir 要改用 `{to}`，"
                "照抄旧命令会被预检拦下（command_diff）。")
    if state == records.ROLLED_BACK:
        return f"主目录没换成，已自动换回 `{before}`：{record.get('error') or '新目录起不来'}。"
    if state == records.TIMEOUT:
        return f"主目录先没换（还是 `{before}`）：{record.get('error') or '等太久了'}。空下来以后在网页上再点一次。"
    return f"主目录没换成（还是 `{before}`）：{record.get('error') or '准备新目录时出错'}。"


class HomeSwitch:
    """The change of home's thread (``threads``: only with the web page on, or with a change recorded): ``tick`` moves a change on,
    checks a new Bridge's home once at its start (``settle``) and tells the owner how a change ended."""

    def __init__(self, runtime, messenger, voice) -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.settled = False  # This process has looked at the record it found at its start (``settle``).

    def threads(self):
        from covey.core import web_sync
        state = getattr(self.runtime, "state_dir", None)
        on = web_sync.enabled() or (state is not None and records.path(state).exists())
        return (("home-switch", self.run),) if on else ()

    def run(self, ctx) -> None:
        while not self.runtime.shutdown.is_set():
            try:
                busy = self.tick(ctx)
            except Exception as exc:  # noqa: BLE001 - the next tick tries again
                self.runtime.log(f"home switch step failed: {type(exc).__name__}: {exc}")
                busy = True
            _WAKE.wait(WAIT_EVERY if busy else IDLE)
            _WAKE.clear()

    def log(self, text) -> None:
        self.runtime.log(f"home switch: {text}")

    def tick(self, ctx, now=None) -> bool:
        """One look at the record: what this Bridge does about it now. Whether a change is under way (the next look comes sooner)."""
        state = Path(ctx.state_dir)
        if not self.settled:
            self.settled = True
            self.settle(ctx)
        found = records.read(state)
        if found is None:
            return False
        now = time.time() if now is None else now
        if found.get("state") == records.WAITING:
            self.wait_step(ctx, found, now)
        elif found.get("state") == records.ROLLED_BACK and "home_json" in found and not found.get("config_back"):
            put_back_config(state, found)
            records.note(state, found["id"], config_back=True)
        found = records.read(state) or {}
        if found.get("state") in records.TOLD and found.get("told") is False:
            self.tell(ctx, found)
        return found.get("state") in records.ACTIVE

    def settle(self, ctx) -> None:
        """At this Bridge's start: a change another process left behind. ``restarting`` is this Bridge's to check (``verifying``);
        ``verifying`` means the one before died checking it (rolled back); ``queued`` was never acknowledged as started (cancelled);
        ``preparing`` goes back to ``waiting`` (what a restart cuts short looked at again, then prepared again)."""
        state = Path(ctx.state_dir)
        found = records.read(state)
        if found is None or found.get("pid") == os.getpid():
            return
        sid, current = found["id"], homes.service(ctx)
        if found.get("state") == records.QUEUED:
            records.move(state, sid, records.CANCELLED, error="Covey 重启了，这次没换；要换请再点一次")
            self.log(f"{sid} queued by another process, cancelled")
        elif found.get("state") == records.PREPARING:
            records.move(state, sid, records.WAITING, waiting=[])  # Looked at again first; each step may run twice.
        elif found.get("state") == records.RESTARTING:
            moved = records.move(state, sid, records.VERIFYING, pid=os.getpid())
            if moved is not None:
                why = verify(current, moved, homes.read(ctx.state_dir))
                if not why:
                    records.move(state, sid, records.DONE, told=False)
                    self.log(f"{sid} done: {moved['to']}")
                else:
                    self.roll_back(state, sid, why)
        elif found.get("state") == records.VERIFYING:
            self.roll_back(state, sid, "上一次核验新目录时 Covey 退出了")

    def roll_back(self, state, sid, why) -> None:
        """The old manifest put back (service/manager.py ``restore_home``) and the change ``rolled_back`` with ``why``; ``failed`` when it
        cannot be put back."""
        from covey.core.paths import service_root
        from covey.service import manager

        def restore(found):
            manager.restore_home(service_root(), state, found.get("previous"))
            return {"restored_by": "bridge"}
        try:
            done = records.move(state, sid, records.ROLLED_BACK, change=restore, error=f"{why}，已自动换回原来的主目录",
                                told=False)
        except (OSError, ValueError) as exc:
            records.move(state, sid, records.FAILED, told=False,
                         error=f"{why}；换回原来的主目录也没成（{exc}），请在终端用 ./install --workdir <原来的目录> 换回")
            self.log(f"{sid} not rolled back: {type(exc).__name__}: {exc}")
            return
        if done is not None:
            self.log(f"{sid} rolled back: {why}")

    def wait_step(self, ctx, found, now) -> None:
        """``waiting``: what a restart would cut short looked at; none, the change goes on (``restart``); some, written down, and
        after WAIT_MOST seconds of them the change ends as ``timeout``."""
        from covey.service import manager
        state, sid = Path(ctx.state_dir), found["id"]
        refusals = waiting_words(manager.restart_refusals(state))
        if not refusals:
            self.restart(ctx, found)
            return
        if now - float(found.get("since") or now) >= WAIT_MOST:
            records.move(state, sid, records.TIMEOUT, waiting=refusals, told=False,
                         error=f"等了 {WAIT_MOST / 60:.0f} 分钟还有任务会被打断：" + "；".join(refusals))
            self.log(f"{sid} timed out: {'; '.join(refusals)}")
            return
        records.note(state, sid, states=(records.WAITING,), waiting=refusals, tries=int(found.get("tries") or 0) + 1)

    def restart(self, ctx, found) -> None:
        """``preparing`` then ``restarting``: the new home prepared (``prepare``), then the manifest moved to it (``move_home``),
        the record ``restarting`` (with what undoes it, ``previous``) written under the deploy lock before the manifest. Something
        a restart would cut short since, or a deploy running: back to ``waiting``."""
        from covey.core.paths import service_root
        from covey.service import manager
        state, sid = Path(ctx.state_dir), found["id"]
        if found.get("state") == records.WAITING:
            found = records.move(state, sid, records.PREPARING, waiting=[], pid=os.getpid())
            if found is None:
                return  # Cancelled meanwhile.
        try:
            kept = prepare(state, found)
        except (OSError, ValueError) as exc:
            records.move(state, sid, records.FAILED, told=False, error=f"准备新目录时出错：{exc}")
            self.log(f"{sid} failed preparing: {type(exc).__name__}: {exc}")
            return
        records.note(state, sid, states=(records.PREPARING,), **kept)

        def before(previous):
            if records.move(state, sid, records.RESTARTING, previous=previous, pid=os.getpid()) is None:
                raise ValueError("这次切换已经不在了")
        try:
            manager.move_home(service_root(), state, found["to"], before=before)
        except manager.Refused as exc:
            self.back_to_waiting(state, sid, waiting_words(exc.refusals))
            return
        except ValueError as exc:
            if deploying(exc):
                self.back_to_waiting(state, sid, ["正在部署 Covey"])
                return
            records.move(state, sid, records.FAILED, told=False, error=f"改服务清单时出错：{exc}")
            self.log(f"{sid} failed moving: {exc}")
            return
        except OSError as exc:
            records.move(state, sid, records.FAILED, told=False, error=f"改服务清单时出错：{exc}")
            self.log(f"{sid} failed moving: {type(exc).__name__}: {exc}")
            return
        self.log(f"{sid} restarting into {found['to']}")

    def back_to_waiting(self, state, sid, waiting) -> None:
        records.move(state, sid, records.WAITING, waiting=waiting)

    def tell(self, ctx, found) -> bool:
        """The owner's line for the ended change ``found`` in the private chat, once (``told``). Whether it went."""
        from covey.app.panels import pins
        chat = self.runtime.access.owner_chat()
        if not chat:
            return False
        key = self.voice.safe_key(f"home-switch-{found['id']}-{found['state']}")
        sent = self.messenger.send_message(ctx.profile, chat, notice_text(found), key, voice=self.voice,
                                           on_sent=lambda message: pins.remember_notice(ctx.state_dir, chat, message))
        if sent:
            records.note(Path(ctx.state_dir), found["id"], told=True)
        return bool(sent)
