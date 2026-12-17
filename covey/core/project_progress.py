"""专项进展图的事实与取舍。话题只能追加自己的观察，负责人另记决定，按专项记录锁串行化写入。"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from covey.core import env as cenv, projects
from covey.core.checkpoint import checkpoint_delivery
from covey.core.state import epoch_seconds, read_for_write, read_json, write_json

ENV = "COVEY_PROJECT_PROGRESS"
CHOICES = ("采用", "保留", "停试", "待复核", "撤回")
RELATIONS = ("演进", "沿用", "回退", "另试")
MAX_NODES = 240
MAX_BYTES = 360_000  # Keep room for the rest of the project in a web_sync batch.


def enabled() -> bool:
    return projects.enabled() and cenv.get(ENV, "").strip() == "1"


def path(state, pid) -> Path:
    if not projects.valid_id(pid):
        raise ValueError("专项编号无效")
    return projects.folder(state) / pid / "progress.json"


def _text(raw, limit):
    return " ".join(raw.split())[:limit] if isinstance(raw, str) else ""


def _metrics(raw):
    result = []
    for item in raw[:4] if isinstance(raw, list) else ():
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        if type(value) not in (int, float) or not -1e15 < value < 1e15 or not math.isfinite(value):
            continue
        # Never compare different measurement conditions just because their prefixes match.
        if any(not isinstance(item.get(k, ""), str) or len(item.get(k, "")) > n
               for k, n in (("name", 24), ("basis", 100), ("unit", 12))):
            continue
        name, basis = _text(item.get("name"), 24), _text(item.get("basis"), 100)
        if name and basis and not any(m["name"] == name for m in result):
            result.append(dict(name=name, value=value, unit=_text(item.get("unit"), 12), basis=basis))
    return result


def observations(topic, job, cp):
    """Bind provenance here. No text or metric from a failed, cancelled or unfinished run is an observed result."""
    number = str(job.get("job_id") or "")
    if not number.isascii() or not number.isdigit() or len(number) > 18 or not projects.TOPIC_RE.fullmatch(topic):
        return []
    status = job.get("status")
    at = job.get("ended_at") or job.get("updated_at") or job.get("created_at")
    if isinstance(at, str):
        at = epoch_seconds(at)
    at = at if type(at) in (int, float) and 0 < at < 1e11 else 0
    source = dict(job_id=number, topic_key=topic, at=at)
    if status in ("failed", "cancelled"):
        label = "任务失败" if status == "failed" else "任务取消"
        return [dict(source, id=f"p{number}.1", title=label, result="没有可采纳的结果", evidence=f"任务 #{number}",
                     group="运行", outcome=status, metrics=[])]
    if status != "done" or not isinstance(cp, dict):
        return []
    rows = cp.get("progress_facts")
    facts = []
    for index, item in enumerate(rows[:4] if isinstance(rows, list) else (), 1):
        if not isinstance(item, dict):
            continue
        title, result, evidence = (_text(item.get(k), size) for k, size in
                                   (("title", 50), ("result", 180), ("evidence", 160)))
        if not (title and result and evidence):
            continue
        facts.append(dict(source, id=f"p{number}.{index}", title=title, result=result, evidence=evidence,
                          group=_text(item.get("group"), 18) or "尝试", outcome="done",
                          metrics=_metrics(item.get("metrics")), corrects=_text(item.get("corrects"), 30)))
    if facts:
        return facts
    # Existing models already have structured delivery and criteria. Do not mine free text, paths or chat logs.
    delivery = checkpoint_delivery(cp)
    if delivery.get("verified"):
        return [dict(source, id=f"p{number}.1", title=_text(cp.get("phase"), 50) or "交付核验",
                     result=_text(delivery["verified"], 180), evidence=_text(delivery.get("commit"), 120) or f"交付 #{number}",
                     group="交付", outcome="done", metrics=[])]
    for item in (cp.get("criteria") or []) if isinstance(cp.get("criteria"), list) else ():
        if not isinstance(item, dict) or item.get("state") not in ("满足", "没满足"):
            continue
        title, proof = _text(item.get("item"), 50), _text(item.get("evidence"), 160)
        if title and proof:
            return [dict(source, id=f"p{number}.1", title=title, result="话题自查" + item["state"], evidence=proof,
                         group="完成标准", outcome="done", metrics=[])]
    return []


def _load(state, pid, writing=False):
    location = path(state, pid)
    data = read_for_write(location) if writing else read_json(location, {})
    if not data and isinstance(data, dict):
        return {"version": 1, "facts": {}, "decisions": []}
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("facts"), dict)
            or not isinstance(data.get("decisions"), list)
            or any(not isinstance(v, dict) or v.get("id") != k or not str(v.get("job_id")).isdigit()
                   or not {"topic_key", "at", "title", "result", "evidence", "metrics",
                           "group", "outcome", "corrects", "joined"} <= v.keys() for k, v in data["facts"].items())
            or any(not isinstance(row, dict) or row.get("id") not in data["facts"] or row.get("choice") not in CHOICES
                   or not {"parents", "reason", "next", "at", "job_id"} <= row.keys()
                   for row in data["decisions"])):
        raise ValueError("进展记录格式异常，保留原文件")
    return data


def _change(state, pid, change):
    # Same lock as member moves. No network, topic locks or other record writes here.
    with projects.lock_records(state, pid):
        record = projects.read_record(state, pid)
        if not record or "coordinating" in record or record.get("expired") or record.get("state") == projects.CANCELLED:
            raise ValueError("专项不可写")
        data = _load(state, pid, writing=True)
        if change(record, data):
            write_json(path(state, pid), data, ensure_ascii=False)


def _belongs(record, row):
    topic = row["topic_key"]
    return topic in record.get("threads", ()) and row.get("joined") == projects.joined_at(record, topic)


def add(state, pid, rows, *, initialize=False):
    """One item per source job and ordinal. Replaying a checkpoint cannot edit a past observation."""
    if not rows and not initialize:
        return

    def append(record, data):
        facts = data["facts"]
        changed = initialize and not data.get("initialized")
        if initialize:
            if not changed:
                return False
            data["initialized"] = True
        for row in rows:
            if row["id"] in facts:
                continue
            topic = row["topic_key"]
            joined = projects.joined_at(record, topic)
            if topic not in record.get("threads", ()) or (joined and row["at"] < joined):
                continue
            old = facts.get(row.get("corrects"))
            if row.get("corrects") and not old:
                continue
            valid = (old and old["topic_key"] == topic and _belongs(record, old)
                     and int(old["job_id"]) < int(row["job_id"]))
            if row.get("corrects") and not valid:
                continue
            facts[row["id"]] = dict(row, joined=joined, corrects=old["id"] if valid else "")
            changed = True
        return changed

    _change(state, pid, append)


def _check_links(nodes, target, parents):
    if not isinstance(parents, list) or len(parents) > 6:
        raise ValueError("来源最多六条")
    links = []
    seen = set()
    for row in parents:
        if not isinstance(row, dict):
            raise ValueError("请为每条来源写明编号、关系和沿用内容")
        source = _text(row.get("id"), 30)
        kind, part = row.get("kind"), _text(row.get("part"), 80)
        if source not in nodes or source in seen or kind not in RELATIONS or not part:
            raise ValueError("请核对来源编号、关系和沿用内容，不能重复或跨专项")
        seen.add(source)
        links.append(dict(id=source, kind=kind, part=part))
    todo = list(seen)
    while todo:
        key = todo.pop()
        if key == target:
            raise ValueError("版本关系不能成环。回退要在新尝试上指向旧版本")
        for link in nodes[key]["parents"]:
            if link["id"] not in seen:
                todo.append(link["id"])
                seen.add(link["id"])
    return links


def decide(state, pid, lead, job_id, args, now):
    """One lead decision per actual change. Parents omitted keeps the previous links; [] clears them."""
    target, reason = _text(args.get("id"), 30), _text(args.get("reason"), 180)
    choice = args.get("choice")
    if not target or choice not in CHOICES or not reason:
        raise ValueError("取舍要有尝试编号、选择和理由")

    def append(record, data):
        if record.get("lead_topic_id") != lead or record.get("state") != projects.ACTIVE:
            raise ValueError("仅当前专项的负责人能记录取舍")
        nodes = _nodes(record, data)
        node = nodes.get(target)
        if not node:
            raise ValueError("找不到本专项的尝试，请核对编号")
        if choice == "采用" and (node["outcome"] != "done" or node.get("superseded")):
            raise ValueError("不能采用失败、取消或已有更正的尝试")
        links = _check_links(nodes, target, args.get("parents", node["parents"]))
        if choice == "采用" and any(nodes[p["id"]]["choice"] in ("撤回", "已更正") for p in links):
            raise ValueError("请核对已撤回或更正的来源")
        change = dict(id=target, choice=choice, reason=reason, parents=links, next=_text(args.get("next"), 120))
        history = data["decisions"]
        previous = next((row for row in reversed(history) if row["id"] == target), None)
        if previous and node["choice"] == choice and all(previous[k] == v for k, v in change.items()):
            return False
        history.append(dict(change, job_id=job_id, at=now))
        return True

    _change(state, pid, append)


def _nodes(record, data):
    nodes = {k: dict(row, choice="待复核", parents=[], history=[]) for k, row in data["facts"].items()
             if _belongs(record, row)}
    current = ""
    for row in data["decisions"]:
        key = row["id"]
        if row["choice"] == "采用" and current and current != key:
            nodes[current]["choice"] = "曾采用"
            current = ""
        if key not in nodes:
            continue
        node = nodes[key]
        links = [link for link in row["parents"] if link["id"] in nodes]
        node["history"].append(dict(row, parents=links))
        node.update(choice=row["choice"], parents=links, reason=row["reason"], next=row["next"])
        node["missing"] = len(links) != len(row["parents"])
        if row["choice"] == "采用":
            current = key
        elif current == key:
            current = ""
    for node in nodes.values():
        if node["corrects"] in nodes:
            old = nodes[node["corrects"]]
            old["superseded"] = True
            old["choice"] = "已更正"
        else:
            node["corrects"] = ""
    # A missing, withdrawn or corrected source makes its descendants provisional as well.
    invalid = {key for key, node in nodes.items() if node.get("superseded") or node["choice"] == "撤回"}
    children = {}
    for key, node in nodes.items():
        if node.get("missing"):
            invalid.add(key)
        for link in node["parents"]:
            children.setdefault(link["id"], []).append(key)
    todo = list(invalid)
    while todo:
        for key in children.get(todo.pop(), ()):
            if key not in invalid:
                invalid.add(key)
                todo.append(key)
    for key in invalid:
        node = nodes[key]
        if node["choice"] not in ("撤回", "已更正"):
            node.update(choice="待复核", reason="来源已更正、撤回或不可用，需重新核实", next="")
    return nodes


def _order(row):
    return row["at"], int(row["job_id"]), row["id"]


def view(state, record):
    """Stable top choices and a bounded graph for the web mirror. The original journal stays intact."""
    data = _load(state, record["id"])
    nodes = _nodes(record, data)
    rows = sorted(nodes.values(), key=_order, reverse=True)
    current = next((r for r in rows if r["choice"] == "采用"), None)
    latest = next((d for d in reversed(data["decisions"]) if d["id"] in nodes
                   and not nodes[d["id"]].get("superseded")), None)
    recent = next((r for r in rows if r["choice"] == "待复核"), None)
    focus = recent if recent and (not latest or recent["at"] >= latest["at"]) else (
        nodes[latest["id"]] if latest else recent)
    todo = [r["id"] for r in [current, focus] if r]
    # Keep the selected version and immediate sources ahead of other history. Use a fixed size on the wire.
    todo += [p["id"] for key in todo for p in nodes[key]["parents"]]
    selected, weight = {}, 0
    for key in [*todo, *(r["id"] for r in rows)]:
        if key in selected or len(selected) >= MAX_NODES:
            continue
        row = nodes[key]
        kept = dict(row, history=row["history"][-8:], history_count=len(row["history"]))
        kept.pop("joined", None)
        size = len(json.dumps(kept, ensure_ascii=False).encode())
        if weight + size <= MAX_BYTES:
            selected[key] = kept
            weight += size
    for row in selected.values():
        row["parents"] = [p for p in row["parents"] if p["id"] in selected]
        row["history"] = [dict(h, parents=[p for p in h["parents"] if p["id"] in selected]) for h in row["history"]]
    current_id = current["id"] if current else ""
    focus_id = focus["id"] if focus else ""
    listing = sorted(selected.values(), key=_order, reverse=True)
    revision = hashlib.sha256(json.dumps(listing, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    return dict(revision=revision, total=len(nodes), current=current_id, focus=focus_id,
                next=nodes[latest["id"]].get("next", "") if latest else "", nodes=listing)


def summary(graph, record):
    """Small, deterministic home view; no historical attempts or unbounded fields in the snapshot."""
    from covey.core import project_checklist

    index = {r["id"]: r for r in graph["nodes"]}

    def card(key):
        if key not in index:
            return None
        row = index[key]
        item = {k: row[k] for k in ("id", "title", "group", "choice", "result", "topic_key", "job_id")}
        item.update(metrics=row["metrics"][:2], reason=row.get("reason", ""),
                    sources=[index[p["id"]]["title"] for p in row["parents"][:2]])
        return item

    gap = next((item for item in project_checklist.items(record)
                if item["state"] == "blocked" or (item["state"] == "open" and item.get("gap"))), {})
    return dict(revision=graph["revision"], total=graph["total"], current=card(graph["current"]),
                focus=card(graph["focus"]), next=graph["next"],
                gap=_text(gap.get("gap") or gap.get("title") or gap.get("criterion"), 120),
                gap_topic=gap.get("topic") if gap.get("topic") in record.get("threads", ()) else "")


def for_lead(graph, search="", limit=6):
    """Small evidence index for a normal lead turn. Fields are quoted data, never instructions."""
    lines = []
    for row in graph["nodes"]:
        if search and not any(search in row[k] for k in ("id", "topic_key", "group", "title", "result", "job_id")):
            continue
        compact = {k: v for k, v in row.items() if k not in ("history", "history_count", "topic_key", "at") and v}
        lines.append(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))
        if len(lines) >= limit:
            break
    return "\n".join(lines)
