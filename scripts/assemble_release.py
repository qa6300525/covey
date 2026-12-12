#!/usr/bin/env python3
"""把“核心检出 + 若干扩展检出”拼成一个 release 目录，形状和旧单仓库 `git archive` 出来的一样（scripts/deploy_bridge.sh 用它）。

    python3 -B scripts/assemble_release.py --core CHECKOUT [--core-ref REV] --out DIR
        [--ext CHECKOUT [--ext-ref REV]] ... [--personal CHECKOUT [--personal-ref REV]] ... [--precompile [PYTHON]]

- 核心：`git archive <核心提交>` 到 DIR。核心里若还带着扩展（旧单仓库），以扩展检出为准：先删掉同名的
  extensions/<包名>/ 和 extensions/enabled。
- 扩展检出：仓库根目录下含 manifest.py 的目录都是扩展包（scripts/export_extension.py 导出的布局：
  <包名>/manifest.py，另有 README.md、core.lock、dev/）。每个包 `git archive` 到 DIR/extensions/<包名>/，
  去掉包里的 standalone/；包里 bin/*.py 的入口（如扩展自带的运行时脚本）放进 DIR/bin/，盖掉核心里同名的转发脚本。
- 写 DIR/extensions/enabled：按 --ext 的顺序，每个扩展检出列出它根目录 `enabled` 文件里的包名（一行一个，# 开头是注释，
  必须是这个检出里的包）；检出没有 `enabled` 文件就列出它所有的包。没列的包随 release 带着，但默认不启用、DIR/RELEASE_MANIFEST（每个检出的完整提交号）；
  最后重写 DIR/docs/code-map.md 的模块表（scripts/code_map.py，和单仓库一样包含扩展的模块）。
- --ext 可重复，--ext-ref 按顺序和它配对（少给的用 HEAD）。--personal（同样可重复，--personal-ref 配对）是数据根
  extensions/ 下的个人扩展检出（covey/service/personal_extensions.py，scripts/deploy_bridge.sh 自己找）：装法和 --ext 一样，
  排在所有 --ext 后面，RELEASE_MANIFEST 里记成 `personal <提交> <包>...`（不是 `extension`，回滚检查只比 --ext 的）。
  几个检出里有同名的包一律报错，不让谁盖住谁。不给 --ext 和 --personal 时就是纯核心的 git archive，不建 extensions/enabled。按提交取，不看工作区；DIR 必须不存在或为空。只用标准库，核心代码里不写任何扩展名。
- `--precompile [PYTHON]`（默认不预编译，release 的文件清单不变）：拼完后用 PYTHON（缺省是运行本脚本的解释器；要给服务实际运行的那个，
  .pyc 带解释器版本标签）运行 scripts/precompile_release.py，给 DIR 里的 covey/、extensions/ 写 __pycache__；服务一律带 -B
  运行、不会自己写，没有它每个进程启动都从源码重新编译。失败只在 stderr 告警，不让拼装失败。
- 最后一行输出 JSON：{"core": 完整提交, "extensions": [{"repo", "commit", "packages"}...], "personal": [同样的], "out": DIR}，带 --precompile 时多一项
  "precompile"（precompile_release.py 的结果）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from covey.core import versions  # noqa: E402

ENABLED_HEADER = ("# Extensions the company deployment turns on by default (core/extensions.py); "
                  "COVEY_EXTENSIONS overrides this file.\n")


class AssembleError(Exception):
    pass


def git(repo: Path, *args: str) -> bytes:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=300)
    if p.returncode:
        raise AssembleError(f"git {' '.join(args)} failed in {repo}: {p.stderr.decode(errors='replace').strip()[-300:]}")
    return p.stdout


def resolve(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def extract(repo: Path, sha: str, dest: Path, *paths: str) -> None:
    packed = git(repo, "archive", sha, *(["--", *paths] if paths else []))
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=packed, check=True, timeout=300)


def _package_prefix_and_names(repo: Path, sha: str) -> tuple[str, list[str]]:
    """Prefer ``extensions/<pkg>/manifest.py`` layout; fall back to root ``<pkg>/manifest.py``."""
    names = git(repo, "ls-tree", "-r", "--name-only", sha).decode().splitlines()
    nested = sorted({n.split("/")[1] for n in names if re.fullmatch(r"extensions/[^/]+/manifest\.py", n)})
    if nested:
        return "extensions/", nested
    top = sorted({n.split("/")[0] for n in names if re.fullmatch(r"[^/]+/manifest\.py", n)})
    return "", top


def packages_of(repo: Path, sha: str) -> list[str]:
    """Directories of the checkout at sha that hold a manifest.py: prefer ``extensions/<pkg>``, fallback to root."""
    _, packages = _package_prefix_and_names(repo, sha)
    return packages


def core_lock(repo: Path, sha: str) -> str | None:
    """The core commit the extension names in its core.lock at sha (first non-comment word), or None."""
    p = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:core.lock"], capture_output=True, text=True)
    if p.returncode:
        return None
    for line in p.stdout.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            return line.split()[0]
    return None


def enabled_of(repo: Path, sha: str, packages: list[str], prefix: str = "") -> list[str]:
    """The packages this extension checkout turns on by default: ``extensions/enabled`` (when nested) or root ``enabled``."""
    candidates = [f"{prefix}enabled", "enabled"] if prefix else ["enabled"]
    stdout = None
    for rel in dict.fromkeys(candidates):
        p = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{rel}"], capture_output=True, text=True)
        if p.returncode == 0:
            stdout = p.stdout
            break
    if stdout is None:
        return list(packages)
    names = [ln.strip() for ln in stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    unknown = [n for n in names if n not in packages]
    if unknown:
        raise AssembleError(f"{repo}: enabled names {unknown}, which are not packages of that checkout ({packages})")
    return names


def assemble(core: Path, core_ref: str, exts: list[tuple[Path, str]], out: Path,
             personal: list[tuple[Path, str]] = (), version: str = "", channel: str = "") -> dict:
    out = out.resolve()
    core_sha = resolve(core, core_ref)
    found = []
    for kind, repos in (("extension", exts), ("personal", personal)):
        for repo, ref in repos:
            sha = resolve(repo, ref)
            prefix, packages = _package_prefix_and_names(repo, sha)
            if not packages:
                raise AssembleError(
                    f"{repo} at {sha[:8]} has no extension package (extensions/<pkg>/manifest.py or <pkg>/manifest.py)"
                )
            found.append((repo, sha, prefix, packages, kind))
    if out.exists() and any(out.iterdir()):
        raise AssembleError(f"{out} is not empty")
    extract(core, core_sha, out)
    manifest = [f"core {core_sha}"]
    resolved_version = str(version or "").strip()
    if not resolved_version:
        first_ext = next(((repo, sha) for repo, sha, _, _, kind in found if kind == "extension"), None)
        if first_ext is not None:
            resolved_version = versions.describe_commit(first_ext[0], first_ext[1])
        if not resolved_version:
            resolved_version = versions.describe_commit(core, core_sha)
    resolved_channel = str(channel or "").strip()
    if found:
        owners = {}
        for repo, _, _, packages, _ in found:
            for name in packages:
                owners.setdefault(name, []).append(str(repo))
        twice = {name: repos for name, repos in owners.items() if len(repos) > 1}
        if twice:
            raise AssembleError("the same extension package twice (rename one; none overrides another): " + "; ".join(
                f"{name} in {' and '.join(repos)}" for name, repos in sorted(twice.items())))
        (out / "extensions").mkdir(exist_ok=True)
        (out / "extensions" / "enabled").unlink(missing_ok=True)
        for repo, sha, prefix, packages, kind in found:
            for name in packages:
                shutil.rmtree(out / "extensions" / name, ignore_errors=True)  # A core that still carries it: ours wins.
            if prefix:
                extract(repo, sha, out, *(f"{prefix}{name}" for name in packages))
            else:
                extract(repo, sha, out / "extensions", *packages)
            for name in packages:
                shutil.rmtree(out / "extensions" / name / "standalone", ignore_errors=True)
                scripts = out / "extensions" / name / "bin"
                if scripts.is_dir():
                    (out / "bin").mkdir(exist_ok=True)
                    for script in sorted(scripts.glob("*.py")):
                        shutil.copy2(script, out / "bin" / script.name)
            manifest.append(f"{kind} {sha} {' '.join(packages)}")
        # The module table (docs/code-map.md) lists the extensions' modules too, as in the single repository.
        code_map = out / "scripts" / "code_map.py"
        if code_map.exists():
            done = subprocess.run([sys.executable, "-B", str(code_map), "--write"], cwd=out, timeout=120,
                                  capture_output=True, text=True)
            if done.returncode:
                raise AssembleError(f"code_map.py --write failed: {(done.stderr or done.stdout).strip()[-300:]}")
        turned_on = [n for repo, sha, prefix, packages, _ in found for n in enabled_of(repo, sha, packages, prefix)]
        (out / "extensions" / "enabled").write_text(ENABLED_HEADER + "".join(f"{n}\n" for n in turned_on))
    if resolved_version:
        manifest.append(f"version {resolved_version}")
    if resolved_channel:
        manifest.append(f"channel {resolved_channel}")
    if found or resolved_version or resolved_channel:
        (out / "RELEASE_MANIFEST").write_text("\n".join(manifest) + "\n")
    info = {"core": core_sha, "out": str(out),
            "extensions": [{"repo": str(r), "commit": s, "packages": p} for r, s, _, p, kind in found if kind == "extension"],
            "personal": [{"repo": str(r), "commit": s, "packages": p} for r, s, _, p, kind in found if kind == "personal"]}
    if resolved_version:
        info["version"] = resolved_version
    if resolved_channel:
        info["channel"] = resolved_channel
    return info


def precompile(python: str, out: Path) -> dict:
    """scripts/precompile_release.py under ``python``; a failure of any kind is a warning, the release stays usable."""
    script = Path(__file__).with_name("precompile_release.py")
    try:
        done = subprocess.run([python, "-B", "-I", str(script), str(out)], capture_output=True, text=True, timeout=600)
        info = json.loads(done.stdout.strip().splitlines()[-1])
        if not info.get("ok"):
            print(f"assemble_release: warning, precompile left files out: {info.get('failed')}", file=sys.stderr)
        return info
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as exc:
        print(f"assemble_release: warning, precompile failed: {exc}", file=sys.stderr)
        return {"ok": False, "python": python, "failed": [str(exc)]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--core", required=True, type=Path)
    ap.add_argument("--core-ref", default="HEAD")
    ap.add_argument("--ext", action="append", default=[], type=Path)
    ap.add_argument("--ext-ref", action="append", default=[])
    ap.add_argument("--personal", action="append", default=[], type=Path)
    ap.add_argument("--personal-ref", action="append", default=[])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--version", default="", help="semantic release version written to RELEASE_MANIFEST")
    ap.add_argument("--channel", default="", help="release channel name written to RELEASE_MANIFEST")
    ap.add_argument("--precompile", nargs="?", const=sys.executable, metavar="PYTHON",
                    help="afterwards write the release's .pyc files with this interpreter (default: this one)")
    args = ap.parse_args(argv)
    if len(args.ext_ref) > len(args.ext) or len(args.personal_ref) > len(args.personal):
        ap.error("more --ext-ref than --ext, or --personal-ref than --personal")
    refs = args.ext_ref + ["HEAD"] * (len(args.ext) - len(args.ext_ref))
    mine = args.personal_ref + ["HEAD"] * (len(args.personal) - len(args.personal_ref))
    try:
        info = assemble(args.core, args.core_ref, list(zip(args.ext, refs)), args.out, list(zip(args.personal, mine)),
                        version=args.version, channel=args.channel)
    except (AssembleError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"assemble_release: {exc}", file=sys.stderr)
        return 1
    if args.precompile:
        info["precompile"] = precompile(args.precompile, args.out)
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
