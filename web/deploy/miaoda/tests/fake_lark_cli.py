#!/usr/bin/env python3
"""测试用的假 lark-cli：只认 deploy.py 用到的命令，状态记在 FAKE_LARK_STATE 指的 JSON 里，每次调用记一行到 calls。

环境变量：
  FAKE_LARK_STATE  状态文件（必需）
  FAKE_OWNER       auth status 里登录用户的 open_id
  FAKE_FAIL        create：+create 报 feature_not_available；db_migrate：+db-env-migrate 失败；release_create：+release-create 失败
  FAKE_RELEASE     pending：发布停在审批；throttled：第一次 +release-get 报查得太勤（too many request）；no_url：+release-get 说发完了但不回线上地址
  FAKE_MULTIENV    1：库是 dev/online 两套，建表后 +db-env-diff 有变更
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_LARK_STATE"])
APP = "app_demo01"
UID = "100000000042"


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {"calls": [], "tables": [], "keys": [], "db": False, "env": {}, "polls": 0}


def save(s):
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1))


def out(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def fail(subtype, message, code=1):
    out({"ok": False, "error": {"type": "api", "subtype": subtype, "message": message, "hint": ""}}, code)


def opt(args, name, default=""):
    return args[args.index(name) + 1] if name in args else default


def git(*a, cwd=None):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def init_repo(target: Path):
    remote = STATE.parent / "remote.git"
    if not remote.exists():
        seed = STATE.parent / "seed"
        seed.mkdir()
        files = {
            ".spark/meta.json": json.dumps({"stack": "nestjs-react-fullstack", "app_id": APP}),
            ".spark_project": "run = [\"npm\", \"run\", \"dev\"]\n",
            "README.md": "模板自带的说明\n",
            "scripts/build.sh": "#!/usr/bin/env bash\n# 模板的旧构建脚本\n",
            "client/src/app.tsx": "// 模板的入口\n",
            "client/src/components/business-ui/old.tsx": "// 模板残留\n",
            "server/modules/hello/hello.module.ts": "// 模板残留\n",
            "package.json": "{\"name\": \"fullstack-nestjs-template\"}\n",
        }
        for rel, text in files.items():
            p = seed / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        git("init", "-q", "-b", "sprint/default", cwd=seed)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "add", "-A", cwd=seed)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "模板", cwd=seed)
        git("clone", "-q", "--bare", str(seed), str(remote))
    git("clone", "-q", "-b", "sprint/default", str(remote), str(target))
    return remote


def main():
    args = sys.argv[1:]
    s = load()
    s["calls"].append(" ".join(a for a in args if a not in ("--as", "user", "--format", "json")))
    stdin = sys.stdin.read() if "-" in args and not sys.stdin.isatty() else ""
    try:
        if args[:2] == ["auth", "status"]:
            out({"verified": True, "identities": {"user": {"openId": os.environ.get("FAKE_OWNER", ""), "status": "ready"}}})
        cmd = args[1] if args[:1] == ["apps"] else ""
        if cmd == "+create":
            if os.environ.get("FAKE_FAIL") == "create":
                fail("feature_not_available", "tenant has no miaoda full_stack")
            s["created"] = True
            out({"ok": True, "data": {"app": {"app_id": APP, "name": opt(args, "--name")}}})
        if cmd == "+get":
            out({"ok": True, "data": {"app": {"app_id": opt(args, "--app-id"), "app_type": "full_stack"}}})
        if cmd == "+features":
            out({"ok": True, "data": {"features": [{"name": "database", "enabled": s["db"]}]}})
        if cmd == "+feature-enable":
            s["db"] = True
            out({"ok": True, "data": {"feature": {"name": "database", "enabled": True}}})
        if cmd == "+init":
            target = Path.cwd() / opt(args, "--dir")
            init_repo(target)
            out({"ok": True, "data": {"clone_path": str(target), "branch": "sprint/default"}})
        if cmd == "+git-credential-init":
            out({"ok": True, "data": {}})
        if cmd == "+user-id-convert":
            ids = opt(args, "--ids").split(",")
            out({"ok": True, "data": {"items": [{"index": 0, "source_id": ids[0], "target_id": UID}], "missed": []}})
        if cmd == "+db-table-list":
            out({"ok": True, "data": {"items": [{"name": t} for t in s["tables"]]}})
        if cmd == "+db-execute":
            s["sql"] = stdin
            s["tables"] = sorted(set(s["tables"]) | set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", stdin)))
            s["pending"] = 25 if os.environ.get("FAKE_MULTIENV") else 0
            out({"ok": True, "data": [{"command": "BEGIN"}, {"command": "COMMIT"}]})
        if cmd == "+db-env-diff":
            if not os.environ.get("FAKE_MULTIENV"):
                fail("failed_precondition", "应用未开启多环境")
            out({"ok": True, "data": {"changes": [{"type": "DDL", "table": "projects", "statement": "CREATE TABLE …"}] * s.get("pending", 0)}})
        if cmd == "+db-env-migrate":
            if os.environ.get("FAKE_FAIL") == "db_migrate":
                fail("internal", "migrate failed")
            s["migrated"] = s.get("pending", 0)
            s["pending"] = 0
            out({"ok": True, "data": {"count": s["migrated"]}})
        if cmd == "+env-set":
            s["env"][opt(args, "--environment") + ":" + opt(args, "--key")] = stdin
            out({"ok": True, "data": {}})
        if cmd == "+openapi-key-list":
            out({"ok": True, "data": {"items": s["keys"]}})
        if cmd == "+openapi-key-create":
            s["keys"].append({"name": opt(args, "--name"), "key_preview": "****abcd", "scope_all": "--scope-all" in args})
            out({"ok": True, "data": {"api_key": "fake-secret-abcd"}})
        if cmd == "+release-create":
            if os.environ.get("FAKE_FAIL") == "release_create":
                fail("internal", "release create failed")
            s["polls"] = 0
            if os.environ.get("FAKE_RELEASE") == "pending":
                out({"ok": True, "data": {"release_id": "rel1", "status": "pending",
                                          "current_node_info": {"current_status": "PENDING", "result": {"approval_url": "https://approve.example.com/x"}}}})
            out({"ok": True, "data": {"release_id": "rel1", "status": "publishing", "sync": False}})
        if cmd == "+release-get":
            s["polls"] += 1
            mode = os.environ.get("FAKE_RELEASE", "")
            if mode == "throttled" and not s.get("throttled_done"):
                s["throttled_done"] = True
                fail("rate_limit", "too many request, code 99991400")
            if mode == "no_url":
                out({"ok": True, "data": {"release": {"release_id": "rel1", "status": "finished"}}})
            out({"ok": True, "data": {"release": {"release_id": "rel1", "status": "finished", "online_url": f"https://fake.example.com/app/{APP}"}}})
        if cmd == "+access-scope-set":
            s["scope"] = {"scope": opt(args, "--scope"), "targets": json.loads(opt(args, "--targets", "[]"))}
            out({"ok": True, "data": {}})
        fail("unknown", f"假 lark-cli 不认识：{' '.join(args)}", 2)
    finally:
        save(s)


if __name__ == "__main__":
    main()
