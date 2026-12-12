#!/usr/bin/env python3
"""Switch a service's lock directory (COVEY_LOCK_ROOT) in one go, or back: docs/runtime-locks.md 切换锁目录 as one command.

Under <service root>/deploy.lock from the window's start to its end (a deploy that holds it first is waited for):

1. stop the service (its Bridge ends; task runners go on);
2. wait for every process on its state directory to end, at most --drain-minutes; then stop what is left by process
   group, task runners first (SIGTERM, which interrupts a turn: the Bridge marks it 中断 when it starts again), and go on
   (--on-timeout abort: start the service again and change nothing). Orphans that no task runner will end (a process
   on the state's files whose parent is gone, older than the window) are stopped at once. What was stopped is listed;
3. change the manifest: covey_service.py set/unset's change_settings, which refuses unless the service is stopped and
   nothing is left on its files, and checks the directory; the service stays stopped;
4. replace the Manager, so that the one that starts takes the manifests' lock directory (service/manager.py
   adopt_service_lock_root): the boot watchdog starts it from its boot configuration, else this starts it as the old
   one ran (its command and environment);
5. start the service;
6. verify (docs/runtime-locks.md step 7): the Bridge ready, its environment, the Manager's, ``covey_doctor`` 's ``locks``,
   no FLOCK of theirs left on the state directory's file system, no lock error in bridge.log.

A step after 3 that fails puts the previous value back the same way (stop, drain, set/unset, Manager, start). --dry-run
only looks: what would be waited for and stopped, whether the releases have what this needs, whether deploy.lock is
free, the directory. --detach (from a Covey topic): goes on in a session of its own once the task runner that started
it, or --after-pid, has ended (that runner writes the state too), logging to --log-dir.

    python3 -B scripts/lock_root_switch.py --root <service root> --state-dir <state> --to /dev/shm/lark-bridge-locks-$(id -u) [--dry-run]
    python3 -B scripts/lock_root_switch.py --root <service root> --state-dir <state> --off [--dry-run]

The covey code it uses is the release the service's manifest runs (--release to name another), so that the commands
and the Manager agree with the service. Exit 0 when done (or the dry run found nothing in the way), 1 otherwise; the
result is also in <log dir>/result.json.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import signal
import sys
import time

RUNNERS = ("covey_runner.py", "lark_task_runner.py")
NEEDED = {"covey/service/manager.py": ("def lock_root_refusals", "def state_processes", "def adopt_service_lock_root"),
          "covey/service/doctor.py": ("def locks_row",)}
LOCK_ERRORS = ("unsafe runtime lock", "runtime locks require", "COVEY_LOCK_ROOT must be", "Errno 38")


class Failed(Exception):
    """A step that did not get done; its words go in the log and the result."""


def stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Log:
    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = folder / "switch.log"
        self.result = {"started": stamp(), "steps": [], "stopped": [], "ok": False}

    def __call__(self, line):
        text = f"{stamp()} {line}"
        print(text, flush=True)
        with open(self.path, "a", encoding="utf-8") as file:
            file.write(text + "\n")

    def step(self, name, **fields):
        self.result["steps"].append({"at": stamp(), "step": name, **fields})
        self.save()
        self(f"[{name}] " + json.dumps(fields, ensure_ascii=False, default=str))

    def save(self):
        temporary = self.path.with_name("result.json.tmp")
        temporary.write_text(json.dumps(self.result, ensure_ascii=False, indent=2, default=str) + "\n")
        os.replace(temporary, self.path.with_name("result.json"))


# ---- what the service runs, read with the standard library only (before any covey import) ----

def service_manifest(root: Path, state: Path):
    for path in sorted((root / "services").glob("*.json")):
        try:
            manifest = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(manifest, dict) and os.path.realpath(manifest.get("state_dir", "")) == os.path.realpath(state):
            return manifest
    return None


def release_of(argv) -> Path | None:
    """The code directory a covey process runs: the one above the bin/ of its entry script."""
    for arg in argv:
        if arg.endswith(".py") and Path(arg).parent.name == "bin":
            return Path(arg).resolve().parents[1]
    return None


def lacks(release: Path | None) -> list[str]:
    """What of NEEDED ``release`` does not have (it predates the switch's support)."""
    if release is None:
        return ["no release"]
    missing = []
    for name, words in NEEDED.items():
        try:
            text = (release / name).read_text()
        except OSError:
            missing.append(name)
            continue
        missing += [f"{name}: {word}" for word in words if word not in text]
    return missing


def cmdline(pid) -> list[str]:
    try:
        return [os.fsdecode(arg) for arg in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if arg]
    except OSError:
        return []


def environ_of(pid) -> dict | None:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    return dict(item.split("=", 1) for item in raw.decode("utf-8", "replace").split("\0") if "=" in item)


def stat_fields(pid):
    """(state, ppid, pgid, start ticks) of ``pid``; None when it has gone."""
    try:
        rest = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return rest[0], int(rest[1]), int(rest[2]), int(rest[19])


def flocks(text: str, device: str, pids: set) -> list[str]:
    """The FLOCK lines of /proc/locks ``text`` that one of ``pids`` holds on ``device`` (``major:minor`` in hex)."""
    found = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[1] == "FLOCK" and fields[4].isdigit() and int(fields[4]) in pids:
            if ":".join(fields[5].split(":")[:2]) == device:
                found.append(line.strip())
    return found


def device_of(path) -> str:
    """``path``'s device as /proc/locks writes it (hex major:minor)."""
    dev = os.stat(path).st_dev
    return f"{os.major(dev):02x}:{os.minor(dev):02x}"


# ---- the switch ----

class Switch:
    def __init__(self, args, log):
        from covey.core import env as cenv
        from covey.core.file_lock import LOCK_ROOT_ENV
        from covey.core.process import is_owned, process_identity
        from covey.core.state import read_json
        from covey.service import manager
        self.args, self.log = args, log
        self.cenv, self.LOCK_ROOT_ENV, self.manager = cenv, LOCK_ROOT_ENV, manager
        self.is_owned, self.identity, self.read_json = is_owned, process_identity, read_json
        self.root, self.state = args.root.resolve(), args.state_dir.resolve()
        self.key = manager.service_key(self.state)
        self.target = None if args.off else str(args.to)
        self.window = time.time()

    # -- reading --
    def manifest(self):
        return self.read_json(self.manager.manifest_path(self.root, self.key), None) or {}

    def current(self):
        return self.cenv.get(self.LOCK_ROOT_ENV, None, self.manifest().get("environment") or {})

    def bridge(self):
        status = self.read_json(self.manager.status_path(self.root, self.key), None)
        process = status.get("process") if isinstance(status, dict) else None
        return process if self.is_owned(process) else None

    def manager_process(self):
        record = self.read_json(self.root / "manager.json", None)
        process = record.get("process") if isinstance(record, dict) else None
        return process if self.is_owned(process) else None

    def on_files(self):
        """The processes on the state's files (manager.state_processes), each {pid, ppid, pgid, state, argv, runner,
        orphan, job}: ``orphan`` one whose parent is init and that started before this window."""
        rows = []
        boot_ticks = time.time() - float(Path("/proc/uptime").read_text().split()[0])
        hertz = os.sysconf("SC_CLK_TCK")
        for item in self.manager.state_processes(self.state) or []:
            pid = int(item.split()[0])
            fields = stat_fields(pid)
            if fields is None:
                continue
            argv = cmdline(pid)
            runner = any(arg.endswith(RUNNERS) for arg in argv)
            started = boot_ticks + fields[3] / hertz
            row = {"pid": pid, "ppid": fields[1], "pgid": fields[2], "state": fields[0], "runner": runner,
                   "argv": " ".join(argv)[:300], "orphan": not runner and fields[1] == 1 and started < self.window}
            if runner:
                row["job"] = self.job_of(argv)
            rows.append(row)
        return rows

    def job_of(self, argv):
        """The task a runner runs: its key and job number, and its topic's id and number."""
        given = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "--run-dir"]
        inside = [arg for arg in argv if arg.startswith("/") and Path(arg).resolve().is_relative_to(self.state)]
        directory = Path((given or inside or [""])[0])
        if not directory.is_dir():
            return {}
        try:
            info = self.read_json(directory / "runner.json", None) or {}
            fields = ((self.read_json(directory / "handoff.json", None) or {}).get("job") or {}).get("fields") or {}
        except (OSError, ValueError, AttributeError):
            info, fields = {}, {}
        job = {"key": info.get("key") or directory.name, "job_id": info.get("job_id") or fields.get("job_id"),
               "topic_id": fields.get("topic_id")}
        if job["topic_id"]:
            topic = self.read_json(self.state / "topics" / str(job["topic_id"]) / "topic.json", None) or {}
            job["topic_number"] = topic.get("topic_number")
        return job

    def backup(self):
        """The daily backup (core/backup.py, the Bridge's maintenance thread): the .tmp its Bridge has open now (one a
        restart cut short stays behind, closed), and when the last one was made."""
        now, writing, bridge = time.time(), [], self.bridge()
        folder = os.path.realpath(self.state / "backups")
        with contextlib.suppress(OSError):
            for fd in os.listdir(f"/proc/{bridge['pid']}/fd") if bridge else ():
                with contextlib.suppress(OSError):
                    target = os.readlink(f"/proc/{bridge['pid']}/fd/{fd}")
                    if os.path.dirname(target) == folder and target.endswith(".tmp"):
                        writing.append({"name": os.path.basename(target), "bytes": os.stat(target).st_size})
        status = self.read_json(self.state / "maintenance-status.json", None) or {}
        last = float(status.get("last_backup") or status.get("last_completed") or 0)
        return {"writing": writing, "last_backup": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(last)) if last else None,
                "hours_since": round((now - last) / 3600, 1) if last else None}

    def wait_for_backup(self):
        """Before the service stops (not part of the drain): a daily backup being written ends when its Bridge does, and
        the day goes without one; wait up to --backup-wait-minutes for it, then go on (said)."""
        deadline, said = time.time() + self.args.backup_wait_minutes * 60, False
        while (found := self.backup())["writing"]:
            if time.time() > deadline:
                self.log.step("backup-not-waited", **found)
                return
            if not said:
                self.log.step("waiting-for-backup", **found)
                said = True
            time.sleep(30)
        self.log.step("no-backup-running", **found)

    # -- steps --
    @contextlib.contextmanager
    def deploy_lock(self):
        """deploy.lock held, waiting up to --deploy-wait-minutes for a deploy that holds it. While held, this process's
        own change_settings must not open it again: a second descriptor in one process is refused like another's."""
        deadline, said = time.time() + self.args.deploy_wait_minutes * 60, False
        while True:
            try:
                held = self.manager.deploy_lock(self.root, take=not self.args.dry_run,
                                                what="scripts/lock_root_switch.py " + ("--off" if self.args.off else "--to"))
                held.__enter__()
                break
            except ValueError as exc:
                if self.args.dry_run:
                    self.log.step("deploy-lock", free=False, holder=str(exc))
                    yield False
                    return
                if time.time() > deadline:
                    raise Failed(f"deploy.lock 等了 {self.args.deploy_wait_minutes} 分钟还被占着：{exc}") from None
                if not said:
                    self.log(f"等别的部署结束：{exc}")
                    said = True
                time.sleep(15)
        self.log.step("deploy-lock", free=True, held=not self.args.dry_run)
        real = self.manager.deploy_lock
        self.manager.deploy_lock = lambda *a, **k: contextlib.nullcontext()
        try:
            yield True
        finally:
            self.manager.deploy_lock = real
            held.__exit__(None, None, None)

    def stop(self):
        self.manager.set_desired(self.root, self.state, "stopped")
        deadline = time.time() + 300
        while self.bridge() and time.time() < deadline:
            time.sleep(3)
        if self.bridge():
            raise Failed("停服 5 分钟后 Bridge 还在")
        self.log.step("stopped")

    def start(self):
        self.manager.set_desired(self.root, self.state, "running")
        self.log.step("start-requested")

    def stop_group(self, row, why):
        """SIGTERM ``row`` 's process group, then SIGKILL; True once none of the group is left."""
        pgid = row["pgid"]
        if pgid in (0, 1) or pgid == os.getpgrp():
            return False
        entry = {"pid": row["pid"], "pgid": pgid, "why": why, "argv": row["argv"], **({"job": row["job"]} if row.get("job") else {})}
        for sig, wait in ((signal.SIGTERM, 60), (signal.SIGKILL, self.args.kill_wait)):
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            except PermissionError as exc:
                entry["error"] = str(exc)
                break
            deadline = time.time() + wait
            while time.time() < deadline and self.group_alive(pgid):
                time.sleep(1)
            if not self.group_alive(pgid):
                break
        entry["gone"] = not self.group_alive(pgid)
        self.log.result["stopped"].append(entry)
        self.log.step("stopped-group", **entry)
        return entry["gone"]

    @staticmethod
    def group_alive(pgid):
        for name in os.listdir("/proc"):
            if name.isdigit() and (fields := stat_fields(name)) and fields[2] == pgid and fields[0] != "Z":
                return True
        return False

    def drain(self, minutes):
        """Wait for the processes on the state's files to end; past ``minutes``, stop the rest (or give up: Failed)."""
        deadline, last = time.time() + minutes * 60, None
        while True:
            rows = self.on_files()
            for row in [row for row in rows if row["orphan"]]:
                self.stop_group(row, "游离进程（父进程已不在、窗口前就在）")
            rows = [row for row in self.on_files() if not row["orphan"]]
            if not rows:
                self.log.step("drained")
                return
            summary = sorted((row["pid"], (row.get("job") or {}).get("job_id")) for row in rows)
            if summary != last:
                self.log.step("waiting", processes=[{k: row[k] for k in ("pid", "state", "runner", "argv", "job") if k in row}
                                                    for row in rows])
                last = summary
            if time.time() > deadline:
                break
            time.sleep(15)
        if self.args.on_timeout == "abort":
            raise Failed(f"排空等了 {minutes} 分钟还有 {len(rows)} 个进程")
        for row in sorted(rows, key=lambda row: not row["runner"]):  # Task runners first: their children go with them.
            if stat_fields(row["pid"]) is not None:
                self.stop_group(row, f"排空满 {minutes} 分钟还没结束")
        left = self.on_files()
        if left:
            raise Failed("停不掉的进程：" + ", ".join(f"{row['pid']}({row['state']})" for row in left))
        self.log.step("drained", after_stopping=True)

    def change(self, value):
        report = self.manager.change_settings(self.root, self.state, {"COVEY_LOCK_ROOT": value})
        self.log.step("manifest-changed", changed=report.get("changed"), generation=report.get("generation"))

    def replace_manager(self):
        """End the running Manager; the boot watchdog starts one from its boot configuration within its interval, else
        this starts one as the old one ran. The new one must run a release that takes the manifests' lock directory."""
        old = self.manager_process()
        argv, environment = (cmdline(old["pid"]), environ_of(old["pid"])) if old else (None, None)
        offset = self.size(self.root / "manager.log")
        if old:
            os.kill(int(old["pid"]), signal.SIGTERM)
            deadline = time.time() + 60
            while self.is_owned(old) and time.time() < deadline:
                time.sleep(1)
            if self.is_owned(old):
                os.kill(int(old["pid"]), signal.SIGKILL)
                time.sleep(3)
        deadline = time.time() + self.args.manager_wait
        new = None
        while time.time() < deadline:
            new = self.manager_process()
            if new and (not old or new["pid"] != old["pid"]):
                break
            new = None
            time.sleep(3)
        started_here = False
        if new is None:
            if not argv or environment is None:
                raise Failed("旧 Manager 的命令行或环境读不到，开机守护也没拉起新的")
            import subprocess
            # Not the old one's lock directory: a Manager takes the manifests' when it starts (adopt_service_lock_root).
            environment = {name: value for name, value in environment.items()
                           if name not in self.cenv.spellings(self.LOCK_ROOT_ENV)}
            with open(self.root / "manager.log", "ab") as out:
                subprocess.Popen(argv, cwd="/", env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
            started_here = True
            deadline = time.time() + 60
            while time.time() < deadline and not (new := self.manager_process()):
                time.sleep(2)
            if new is None:
                raise Failed("新 Manager 起不来")
        release = release_of(cmdline(new["pid"]))
        missing = lacks(release)
        self.log.step("manager-replaced", old=old and old["pid"], new=new["pid"], release=str(release),
                      started_by="this script" if started_here else "boot watchdog", missing=missing)
        if missing:
            raise Failed(f"新 Manager 的 release 不认清单里的锁目录：{missing}")
        return new, offset

    @staticmethod
    def size(path):
        try:
            return path.stat().st_size
        except OSError:
            return 0

    @staticmethod
    def since(path, offset):
        """What ``path`` got after ``offset``; when it was rotated meanwhile (shorter now), its .1 from there and it all."""
        def read(name, start):
            try:
                with open(name, "rb") as file:
                    file.seek(start)
                    return file.read().decode("utf-8", "replace")
            except OSError:
                return ""
        if Switch.size(path) >= offset:
            return read(path, offset)
        return read(path.with_name(path.name + ".1"), offset) + read(path, 0)

    def verify(self, value, manager_process, manager_offset, bridge_offset):
        from covey.service.doctor import diagnose, locks_row
        deadline, row = time.time() + self.args.ready_minutes * 60, None
        while time.time() < deadline:
            report = diagnose(self.root, check_events=False)
            row = next((service for service in report["services"] if service["id"] == self.key), None)
            if row and row.get("status") == "ready":
                break
            time.sleep(10)
        if not row or row.get("status") != "ready":
            raise Failed(f"Bridge {self.args.ready_minutes} 分钟内没就绪：{row and row.get('status')}")
        evidence = {"locks": locks_row(self.manifest())}
        problems = []
        locks = evidence["locks"]
        if value is None:
            if locks.get("lock_root"):
                problems.append(f"清单里还有锁目录 {locks['lock_root']}")
        else:
            if (locks.get("lock_root"), locks.get("lock_fs"), locks.get("lock_dir")) != (value, "tmpfs", "private"):
                problems.append(f"doctor locks 不对：{locks}")
        bridge = self.bridge()
        names = set(self.cenv.spellings(self.LOCK_ROOT_ENV))
        seen = {name: val for name, val in (environ_of(bridge["pid"]) or {}).items() if name in names} if bridge else {}
        evidence["bridge"] = {"pid": bridge and bridge["pid"], "env": seen}
        if set(seen.values()) != ({value} if value else set()):
            problems.append(f"Bridge 环境里的锁目录不对：{seen}")
        text = self.since(self.root / "manager.log", manager_offset)
        took = [line for line in text.splitlines() if "用服务清单里的锁目录" in line]
        kept = [line for line in text.splitlines() if "manager keeps its own lock directory" in line]
        manager_env = {name: val for name, val in (environ_of(manager_process["pid"]) or {}).items() if name in names}
        evidence["manager"] = {"pid": manager_process["pid"], "log_took": took[-1:], "log_kept": kept[-1:], "env": manager_env}
        if kept:
            problems.append(f"Manager 没用清单的锁目录：{kept[-1]}")
        if value and not took and set(manager_env.values()) != {value}:
            problems.append("Manager 没说用了清单的锁目录，环境里也没有")
        if not value and (took or manager_env):
            problems.append("Manager 仍带着锁目录")
        if value:
            pids = {bridge["pid"] if bridge else 0, manager_process["pid"]} | {row["pid"] for row in self.on_files()}
            held = flocks(Path("/proc/locks").read_text(), device_of(self.state), {int(pid) for pid in pids})
            evidence["state_fs_flocks"] = held
            if held:
                problems.append(f"Covey 进程还在状态目录的文件系统上 flock：{held[:3]}")
        errors = [line for line in self.since(self.state / "bridge.log", bridge_offset).splitlines()
                  if any(word in line for word in LOCK_ERRORS)]
        evidence["bridge_log_lock_errors"] = errors[-5:]
        if errors:
            problems.append(f"bridge.log 有锁错误：{errors[-1]}")
        self.log.step("verified" if not problems else "verify-failed", value=value, problems=problems, **evidence)
        evidence = {"backup": self.backup()}
        self.log.step("backup-after", **evidence["backup"])
        if problems:
            raise Failed("; ".join(problems))

    def switch_to(self, value):
        """stop → drain → change → Manager → start → verify, for ``value``; Failed with the step it stopped at."""
        self.stop()
        self.drain(self.args.drain_minutes)
        self.change(value)
        manager_process, offset = self.replace_manager()
        bridge_offset = self.size(self.state / "bridge.log")
        self.start()
        self.verify(value, manager_process, offset, bridge_offset)

    # -- the whole run --
    def preconditions(self):
        manifest = self.manifest()
        problems, facts = [], {}
        if not manifest:
            return ["这个状态目录没有注册的服务"], facts
        facts["current"] = self.current()
        facts["target"] = self.target
        if facts["current"] == self.target:
            problems.append(f"清单里已经是 {self.target}")
        bridge_argv = manifest.get("command") or []
        facts["service_release"] = str(release_of(bridge_argv))
        facts["service_release_lacks"] = lacks(release_of(bridge_argv))
        bridge = self.bridge()
        facts["bridge"] = bridge and {"pid": bridge["pid"], "release": str(release_of(cmdline(bridge["pid"])))}
        if bridge:
            facts["bridge_release_lacks"] = lacks(release_of(cmdline(bridge["pid"])))
        process = self.manager_process()
        facts["manager"] = process and {"pid": process["pid"], "release": str(release_of(cmdline(process["pid"])))}
        facts["manager_release_lacks"] = lacks(release_of(cmdline(process["pid"]))) if process else ["no Manager"]
        boot = Path(self.args.boot_config).expanduser()
        if boot.is_file():
            try:
                command = json.loads(boot.read_text()).get("command") or []
            except ValueError:
                command = []
            facts["boot_command_release"] = str(release_of(command))
            facts["boot_release_lacks"] = lacks(release_of(command))
            facts["boot_command_names_lock_root"] = any("LOCK_ROOT=" in arg for arg in command)
            if facts["boot_command_names_lock_root"]:
                problems.append("开机命令里写着锁目录：先不带它重装开机配置")
        for name in ("service_release_lacks", "bridge_release_lacks", "manager_release_lacks", "boot_release_lacks"):
            if facts.get(name):
                problems.append(f"{name}: {facts[name]}")
        if self.target:
            target = Path(self.target)
            parent = target.parent
            if not target.is_absolute() or not parent.is_dir():
                problems.append(f"{self.target} 不是绝对路径或上级目录不存在")
            else:
                info = os.stat(parent)
                if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not info.st_mode & 0o1000):
                    problems.append(f"{parent} 可被他人改写且没有 sticky 位")
                if target.exists():
                    mine = os.stat(target, follow_symlinks=False)
                    if mine.st_uid != os.geteuid() or (mine.st_mode & 0o777) != 0o700 or target.is_symlink():
                        problems.append(f"{target} 已存在但不是本用户 0700 的目录")
            from covey.service.doctor import filesystem
            facts["target_fs"] = filesystem(parent) if parent.is_dir() else None
            if facts["target_fs"] != "tmpfs":
                problems.append(f"{parent} 不在内存文件系统上（{facts['target_fs']}）")
        own_ns = os.readlink("/proc/self/ns/mnt")
        others = [row["pid"] for row in self.on_files() if self.ns(row["pid"]) not in (own_ns, None)]
        for pid in [p for p in (bridge and bridge["pid"], process and process["pid"]) if p]:
            if self.ns(pid) not in (own_ns, None):
                others.append(pid)
        if others:
            problems.append(f"这些进程在别的挂载命名空间（/dev/shm 可能不是同一个）：{others}")
        return problems, facts

    @staticmethod
    def ns(pid):
        try:
            return os.readlink(f"/proc/{pid}/ns/mnt")
        except OSError:
            return None

    def run(self):
        problems, facts = self.preconditions()
        self.log.result.update(action="off" if self.args.off else "to", target=self.target, previous=facts.get("current"),
                               dry_run=self.args.dry_run)
        self.log.step("preconditions", problems=problems, **facts)
        if self.args.dry_run:
            rows = self.on_files()
            self.log.step("would-wait-for", runners=[row.get("job") or row["pid"] for row in rows if row["runner"]],
                          orphans_stopped_at_once=[row["argv"] for row in rows if row["orphan"]],
                          others=[row["argv"] for row in rows if not row["runner"] and not row["orphan"]],
                          drain_minutes=self.args.drain_minutes, on_timeout=self.args.on_timeout, backup=self.backup())
            with self.deploy_lock() as free:
                pass
            self.log.result["ok"] = not problems and free is not False
            return self.log.result["ok"]
        if problems:
            self.log.step("not-started", reason="前置条件不满足，什么都没改")
            return False
        previous = facts.get("current")
        with self.deploy_lock():
            self.log.result["window_start"] = stamp()
            try:
                self.wait_for_backup()
                self.log.result["drain_start"] = stamp()
                self.stop()
                self.drain(self.args.drain_minutes)
            except Exception as exc:  # noqa: BLE001 - nothing changed yet: the service starts again whatever it was
                self.log.step("abandoned", reason=f"{type(exc).__name__}: {exc}")
                self.start()
                self.log.result["window_end"] = stamp()
                return False
            try:
                self.change(self.target)
            except Exception as exc:  # noqa: BLE001 - change_settings refused or failed: the manifest is as it was
                self.log.step("abandoned", reason=f"改清单失败：{type(exc).__name__}: {exc}")
                self.start()
                self.log.result["window_end"] = stamp()
                return False
            try:
                manager_process, offset = self.replace_manager()
                bridge_offset = self.size(self.state / "bridge.log")
                self.start()
                self.verify(self.target, manager_process, offset, bridge_offset)
            except Exception as exc:  # noqa: BLE001 - the manifest changed: put the previous value back, whatever failed
                self.log.step("rolling-back", reason=f"{type(exc).__name__}: {exc}", to=previous)
                self.log.result["rolled_back"] = True
                try:
                    self.switch_to(previous)
                except Exception as again:  # noqa: BLE001
                    self.log.step("rollback-failed", reason=f"{type(again).__name__}: {again}")
                    with contextlib.suppress(Exception):
                        self.start()
                self.log.result["window_end"] = stamp()
                return False
            self.log.result["window_end"] = stamp()
            self.log.result["ok"] = True
            return True


def launcher_runner():
    """The nearest ancestor of this process that is a task runner (this was started from a Covey topic): its pid."""
    pid = os.getppid()
    while pid > 1:
        if any(arg.endswith(RUNNERS) for arg in cmdline(pid)):
            return pid
        fields = stat_fields(pid)
        if fields is None:
            return None
        pid = fields[1]
    return None


def detach(log_dir: Path):
    """Go on in a session of its own, its output in ``log_dir``; the caller returns at once with where to look."""
    if os.fork():
        print(json.dumps({"detached": True, "log_dir": str(log_dir)}, ensure_ascii=False), flush=True)
        os._exit(0)
    os.setsid()
    if os.fork():
        os._exit(0)
    os.chdir("/")
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    out = os.open(log_dir / "switch.out", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))  # The caller's pipes: one left open would keep it waiting for this.


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, required=True, help="the service root (manifests, manager.json, deploy.lock)")
    parser.add_argument("--state-dir", type=Path, required=True)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--to", type=Path, help="the lock directory to switch to (absolute, on a memory file system)")
    what.add_argument("--off", action="store_true", help="back to locking the files themselves (unset)")
    parser.add_argument("--release", type=Path, help="the covey code to use (default: the release the manifest runs)")
    parser.add_argument("--drain-minutes", type=float, default=30)
    parser.add_argument("--on-timeout", choices=("stop", "abort"), default="stop",
                        help="past --drain-minutes: stop what is left (default) or give up and start the service again")
    parser.add_argument("--kill-wait", type=float, default=120, help="seconds a SIGKILLed group may take (D state)")
    parser.add_argument("--deploy-wait-minutes", type=float, default=60)
    parser.add_argument("--backup-wait-minutes", type=float, default=90,
                        help="before stopping: wait this long for a daily backup being written (not part of the drain)")
    parser.add_argument("--manager-wait", type=float, default=240, help="seconds to wait for the boot watchdog's Manager")
    parser.add_argument("--ready-minutes", type=float, default=10)
    parser.add_argument("--boot-config", default="~/.config/lark-bridge-service/boot.json")
    parser.add_argument("--log-dir", type=Path)
    parser.add_argument("--after-pid", type=int, help="wait for this process to end first")
    parser.add_argument("--detach", action="store_true", help="go on in a session of its own (from a Covey topic)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.to is not None and not args.to.is_absolute():
        parser.error("--to must be an absolute path")
    manifest = service_manifest(args.root, args.state_dir)
    if manifest is None:
        parser.error(f"no service registered for {args.state_dir} under {args.root}")
    release = args.release or release_of(manifest.get("command") or [])
    if release is None:
        parser.error("the manifest names no release; give --release")
    log_dir = args.log_dir or (args.root.parent / "deploy-runs" /
                               (time.strftime("%Y%m%d-%H%M%S") + "-lock-root" + ("-check" if args.dry_run else "")))
    after = args.after_pid or (launcher_runner() if args.detach else None)
    after_start = stat_fields(after)[3] if after and stat_fields(after) else None
    if args.detach:
        detach(log_dir)
    sys.path.insert(0, str(Path(release).resolve()))
    log = Log(log_dir)
    log.result.update(release=str(release), after_pid=after, pid=os.getpid())
    log(f"release {release}; log {log_dir}")
    if after:
        log(f"等进程 {after} 结束（起这个脚本的任务进程）")
        deadline = time.time() + 3600
        while (fields := stat_fields(after)) and fields[3] == after_start and fields[0] != "Z":
            if time.time() > deadline:
                log.step("not-started", reason=f"进程 {after} 一小时还没结束")
                return 1
            time.sleep(5)
        log.step("after-pid-ended", pid=after)
    from covey.service import manager
    try:
        manager.adopt_lock_root(args.root.resolve(), say=log)
    except ValueError as exc:
        log.step("not-started", reason=str(exc))
        return 1
    try:
        ok = Switch(args, log).run()
    except Exception as exc:  # noqa: BLE001 - said in the result; the service state is in the log's steps
        log.step("crashed", error=f"{type(exc).__name__}: {exc}")
        ok = False
    log.result["ended"] = stamp()
    log.result["ok"] = ok
    log.save()
    log(f"done ok={ok}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
