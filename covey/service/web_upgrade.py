"""The self-hosted web page brought along when scripts/upgrade.sh upgrades the Bridge (docs/deploy.md 日常升级): the page is a
deployment of its own, so a new Bridge would otherwise run with the old page. A page web/deploy/selfhost/build.sh built
(``COVEY_WEB_SELFHOST=1``, the folder holds its mark) is built again from the new release's web/ with ``--restart``, and the Manager
brings it up; a page made some other way is said and left alone (an extension's installer brings its own kinds along).

``plan`` is what would be done, ``current`` whether the page is the release's already, ``update`` does it. Standard library only."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

MARK = ".covey-selfhost-build"  # What web/deploy/selfhost/build.sh writes in a folder it built: "...; source <its web/>".
SECONDS = 2400  # npm ci and the build take minutes on a slow disk.
WORDS = "自托管网页"
DONE, CURRENT, PLANNED, MANUAL, FAILED = "done", "current", "planned", "manual", "failed"
# Names the page's build must not get from the upgrade's own environment: what the test or deploy tools set for themselves.
DROPPED = ("COVEY_EXTENSIONS", "COVEY_EXTENSION_PATH", "LARK_BRIDGE_EXTENSIONS", "LARK_BRIDGE_EXTENSION_PATH",
           "BASH_ENV", "ENV")


def _clip_tail(text: str, limit: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return "…" + cleaned[-(limit - 1):]


def archive_core(repo, commit, dest) -> Path:
    """Materialize target core commit ``commit`` from ``repo`` into ``dest`` via git archive (atomic staging).
    Idempotent when ``dest/web`` already exists; raises RuntimeError on git/tar failures."""
    dest = Path(dest)
    if (dest / "web").is_dir():
        return dest
    repo_path = Path(repo)
    resolved = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "--verify", f"{commit}^{{commit}}"],
                              capture_output=True, text=True, timeout=60)
    if resolved.returncode != 0 or not resolved.stdout.strip():
        detail = _clip_tail(resolved.stderr or resolved.stdout, 240) or f"exit {resolved.returncode}"
        raise RuntimeError(f"找不到核心提交 {commit}：{detail}")
    sha = resolved.stdout.strip()
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".archive-{sha[:8]}-", dir=dest.parent))
    try:
        packed = subprocess.run(["git", "-C", str(repo_path), "archive", sha], capture_output=True, timeout=300)
        if packed.returncode != 0:
            detail = _clip_tail(packed.stderr.decode(errors="replace"), 240) or f"exit {packed.returncode}"
            raise RuntimeError(f"git archive {sha[:8]} 没成功：{detail}")
        unpacked = subprocess.run(["tar", "-x", "-C", str(stage)], input=packed.stdout, capture_output=True, timeout=300)
        if unpacked.returncode != 0:
            detail = _clip_tail(unpacked.stderr.decode(errors="replace"), 240) or f"exit {unpacked.returncode}"
            raise RuntimeError(f"解压核心归档 {sha[:8]} 没成功：{detail}")
        if not (stage / "web").is_dir():
            raise RuntimeError(f"核心归档 {sha[:8]} 缺少 web/ 目录")
        if dest.exists():
            if any(dest.iterdir()):
                raise RuntimeError(f"归档目标目录非空且缺少 web/：{dest}")
            dest.rmdir()
        stage.rename(dest)
        return dest
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def value(env, name) -> str:
    """The service's setting ``name`` (without its prefix) under either spelling, stripped; '' unset."""
    for key in ("COVEY_" + name, "LARK_BRIDGE_" + name):
        found = str((env or {}).get(key) or "").strip()
        if found:
            return found
    return ""


def plan(manifest, release) -> dict | None:
    """How the service of ``manifest`` gets ``release``'s page: {"kind", "target", "argv"} for a self-hosted page build.sh built,
    {"kind", "note"} for a page made another way (not touched), None for a service without a page of its own here."""
    env = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
    folder = value(env, "WEB_SELFHOST_DIR")
    if not folder:
        if value(env, "WEB_CONFIG"):
            return {"kind": "app", "note": "网页不是在这台机器上自托管的（另外部署的网页应用），没有替你更新：照你部署它时的办法把新的 web/ 发上去"}
        return None
    target = Path(folder).parent if Path(folder).is_absolute() else None
    if target is None or not (target / MARK).is_file():
        return {"kind": "selfhost", "note": f"自托管网页的目录（COVEY_WEB_SELFHOST_DIR={folder or '空'}）不是 "
                                            "web/deploy/selfhost/build.sh 建的，没有替你更新：照你建它时的办法重建"}
    return {"kind": "selfhost", "target": str(target),
            "argv": ["bash", str(Path(release) / "web" / "deploy" / "selfhost" / "build.sh"), str(target), "--restart"]}


def current(found, release) -> bool:
    """Whether the page of ``found`` (a plan with a target) is built from ``release``'s web/ already (build.sh's mark says so)."""
    if not isinstance(found, dict) or found.get("kind") != "selfhost":
        return False
    try:
        return f"source {Path(release) / 'web'}" in (Path(found["target"]) / MARK).read_text()
    except (OSError, KeyError, TypeError):
        return False


def view(manifest, release) -> dict | None:
    """The ``web`` of an upgrader's status (app/panels/self_upgrade.py clean_status): {kind, current, manual}, None without a page."""
    found = plan(manifest, release)
    if found is None:
        return None
    if found.get("note"):
        return {"kind": found["kind"], "current": False, "manual": True}
    return {"kind": found["kind"], "current": current(found, release), "manual": False}


def _fresh_log_dir(data: Path) -> Path:
    base = Path(data) / "deploy-runs"
    base.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-web"
    for idx in range(1, 1000):
        folder = base / (stamp if idx == 1 else f"{stamp}-{idx}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise FileExistsError(str(base / stamp))


def update(data, manifest, release, say, check_only=False, run=subprocess.run, core_repo=None, core_ref=None) -> str | None:
    """Bring the page to ``release``'s web/, each outcome said with ``say`` (the line app/panels/self_upgrade.py outcome reads starts
    "[网页]"): DONE, CURRENT, PLANNED (``check_only``), MANUAL (made another way, not touched), FAILED, None without a page."""
    found = plan(manifest, release)
    if found is None:
        return None
    if found.get("note"):
        say(f"[网页] {found['note']}")
        return MANUAL
    release = Path(release)
    if current(found, release):
        say(f"[网页] {WORDS}已经是 {release.name} 的版本")
        return CURRENT
    command = shlex.join(found["argv"])
    if check_only:
        say(f"[网页] 升级时会把{WORDS}（{found['target']}）换成 {release.name} 的 web/：\n    {command}")
        return PLANNED
    if core_repo is not None and core_ref and not (release / "web").is_dir():
        try:
            archive_core(core_repo, core_ref, release)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            say(f"[网页] 没更新上（Bridge 已经是新版，不用回滚）：归档目标核心失败：{exc}\n    单独重跑网页这一步：{command}")
            return FAILED
    folder = _fresh_log_dir(Path(data))
    (folder / "tmp").mkdir(parents=True, exist_ok=True)
    log = folder / "web.log"
    say(f"[网页] 把{WORDS}（{found['target']}）换成 {release.name} 的 web/，要几分钟；进度看 {log}")
    env = {key: item for key, item in os.environ.items() if key not in DROPPED}
    env["TMPDIR"] = str(folder / "tmp")
    error = ""
    try:
        with log.open("w") as out:
            out.write(f"$ {command}\n")
            out.flush()
            code = run(found["argv"], cwd=str(release), env=env, stdin=subprocess.DEVNULL, stdout=out,
                       stderr=subprocess.STDOUT, timeout=SECONDS).returncode
    except subprocess.TimeoutExpired:
        code = None
    except OSError as exc:
        code, error = 127, f"{type(exc).__name__}: {exc}"
    try:
        lines = [line.strip() for line in log.read_text(errors="replace").splitlines()[1:] if line.strip()]
    except OSError:
        lines = []
    tail = error or _clip_tail(" / ".join(lines[-3:]), 400) or "没有输出"
    if code == 0:
        if found["kind"] == "selfhost" and not current(found, release):
            say(f"[网页] 没更新上（Bridge 已经是新版，不用回滚）：构建脚本退出 0 但未更新目标版本标记（{release.name}）\n    日志 {log}\n    单独重跑网页这一步：{command}")
            return FAILED
        say(f"[网页] 更新好了（日志 {log}）：网页刷新一下就是新版")
        return DONE
    why = f"超过 {SECONDS} 秒没结束" if code is None else f"退出码 {code}：{tail}"
    say(f"[网页] 没更新上（Bridge 已经是新版，不用回滚）：{why}\n    日志 {log}\n    单独重跑网页这一步：{command}")
    return FAILED
