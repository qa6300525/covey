#!/usr/bin/env python3
"""Check formal/, the Lean models of the core state machines (formal/README.md), the way CI's Formal models workflow does.

Three steps, each stops the run when it fails:

1. ``lake build``: every proof checks, and none uses ``sorry``.
2. ``lake env lean Check.lean``: every theorem and definition rests on Lean's three standard axioms at most (no
   ``sorry``, no axiom of our own, no ``native_decide``), and the models' bounded explorations find what they should.
3. The cases the models export (``lake exe export``) are the ones in tests/golden/formal/, which tests/test_formal_*.py
   hold the code to: a model changed without exporting again fails here.

``--write`` exports the cases into tests/golden/formal/ instead of comparing (after a model changed on purpose);
``--out DIR`` also leaves the exported cases in DIR (CI uploads them when step 3 fails, for whoever has no Lean).
Needs Lean's ``lake`` on PATH (formal/README.md 用法). Exit status: 0 all hold, 1 one does not, 2 no ``lake``."""
from __future__ import annotations

import argparse
import lzma
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FORMAL = REPO / "formal"
GOLDEN = REPO / "tests" / "golden" / "formal"
EXPORTED = ("inbound_classify.json", "job_transitions.json", "scheduler_dispatch.json", "web_ops.json")
COMPRESSED = {"scheduler_dispatch.json"}  # Kept as .xz in the repository: it is over 300 KB as text.


def step(title: str, argv: list[str]) -> bool:
    """Run ``argv`` in formal/, its output shown; whether it succeeded."""
    print(f"== {title}: {' '.join(argv)}", flush=True)
    done = subprocess.run(argv, cwd=FORMAL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print(done.stdout.rstrip(), flush=True)
    if done.returncode != 0:
        print(f"!! {title} failed (exit {done.returncode})", flush=True)
        return False
    if "declaration uses `sorry`" in done.stdout or "declaration uses 'sorry'" in done.stdout:
        print(f"!! {title}: a declaration uses sorry", flush=True)
        return False
    return True


def golden(name: str) -> bytes | None:
    path = GOLDEN / (name + ".xz" if name in COMPRESSED else name)
    if not path.exists():
        return None
    data = path.read_bytes()
    return lzma.decompress(data) if name in COMPRESSED else data


def write_golden(name: str, data: bytes) -> None:
    if name in COMPRESSED:
        (GOLDEN / (name + ".xz")).write_bytes(lzma.compress(data, preset=9 | lzma.PRESET_EXTREME))
    else:
        (GOLDEN / name).write_bytes(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="formal_check.py", description="编译 formal/ 的 Lean 模型、审计公理和穷举结果、核对导出的对拍用例")
    parser.add_argument("--write", action="store_true", help="把模型导出的用例写进 tests/golden/formal/（改了模型之后）")
    parser.add_argument("--out", type=Path, help="导出的用例另存一份到这个目录")
    args = parser.parse_args(argv)
    lake = shutil.which("lake")
    if lake is None:
        print("找不到 lake：先照 formal/README.md「用法」装 elan（工具链约 3 GB），或把装好的 elan 的 bin 加进 PATH。", file=sys.stderr)
        return 2
    if not step("build", [lake, "build"]) or not step("axioms and explorations", [lake, "env", "lean", "Check.lean"]):
        return 1
    # The export goes under formal/.lake (ignored by git), not the system temp directory.
    (FORMAL / ".lake").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=FORMAL / ".lake", prefix="export-") as into:
        if not step("export", [lake, "exe", "export", into]):
            return 1
        cases = {name: (Path(into) / name).read_bytes() for name in EXPORTED}
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, data in cases.items():
            (args.out / name).write_bytes(data)
    if args.write:
        for name, data in cases.items():
            if golden(name) != data:
                write_golden(name, data)
                print(f"wrote tests/golden/formal/{name}{'.xz' if name in COMPRESSED else ''}")
        print("tests/golden/formal/ 已和模型一致；再跑 tests/test_formal_*.py，代码不符的地方照模型改。")
        return 0
    stale = [name for name, data in cases.items() if golden(name) != data]
    if stale:
        print("!! tests/golden/formal/ 和模型导出的用例不一致：" + "、".join(stale), file=sys.stderr)
        print("   模型是有意改的：python3 -B scripts/formal_check.py --write 重新导出，再让 tests/test_formal_*.py 通过；"
              "不是有意改的：把模型改回去。", file=sys.stderr)
        return 1
    print("ok  tests/golden/formal/ is what the models export")
    return 0


if __name__ == "__main__":
    sys.exit(main())
