"""Nodes (节点): the machines that keep a connection to this hub, the hub itself included, and what they report.

On only when ``COVEY_NODE_LISTEN`` says where the hub listens for them (``[::]:<port>``, an IPv4 ``host:port`` or a
port; ``$NAME`` is the environment's NAME): off, nothing here reads or writes a file and no thread starts
(docs/architecture.md "节点", docs/configuration.md "节点与机器状况").

Everything is under ``<state>/nodes/``:
- ``tls/``: the hub's self-signed certificate and key (``ensure_tls``, made once with ``openssl``); a node pins the
  SHA-256 of the certificate's DER (``Tls.pin``), ``curl`` the SPKI hash (``Tls.spki``).
- ``registry.json``: each node by alias, ``{title, key_sha256, joined_at, via, info, revoked_at}``; only the hash of a
  node's key is kept. ``joins.json``: the open join tokens by their hash, ``{alias, title, expires, via}``. Both are
  changed under ``registry.lock``.
- ``<alias>/``: ``latest.json`` (the last sample with the hub's receipt time), ``link.json`` (connected or not, since,
  peer, version, host info, ``skew``: the hub's clock minus the node's at its hello, newer nodes), ``raw/<YYYYMMDD>.jsonl`` (every sample as it came, RAW_DAYS kept), ``minutes/<YYYYMMDD>.jsonl``
  (one row a minute: ``minute_row``), ``alerts.json`` (each rule's state, core/node_rules.py) and ``alerts.jsonl``.
- ``events/``: alert events for the Bridge to send (app/nodes/node_alerts.py), one file each.

The 设备 page draws each node's state as charts (``gauges``: the newest sample's CPU, memory and fullest disk; ``trend``: the
last hour a minute a point and the last day ten minutes a point, read from ``minutes/``, a file's new lines only, ``Trends``).

Standard library plus core/state, core/file_lock and core/env.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import covey.core.env as cenv
from covey.core.file_lock import file_lock
from covey.core.state import ensure_private_dir, read_object, write_json

LISTEN_ENV = "COVEY_NODE_LISTEN"
ADDRESS_ENV = "COVEY_NODE_ADDRESS"  # host:port the nodes dial, when the address the hub works out is not it.
AGENT_FILE = Path(__file__).with_name("node_agent.py")
ALIAS = re.compile(r"[a-z][a-z0-9-]{0,23}\Z")
LOCAL = "local"  # The hub's own node.
JOIN_TTL = 1800.0
RAW_DAYS = 3
MINUTE_DAYS = 30
CERT_DAYS = 3650
ONLINE_SECONDS = 45.0  # A node heard from within this is online.
SKEW_SECONDS = 60  # A node's clock this far from the hub's moves its charts (``trend``).
TREND_SPANS = {"h1": (3600, 60), "d1": (86400, 600)}  # The 设备 page's charts: (seconds shown, seconds a point).


def listen_spec(environ=None):
    return str(cenv.get(LISTEN_ENV, "", environ) or "").strip()


def enabled(environ=None):
    """Whether COVEY_NODE_LISTEN is set (read on every call)."""
    return bool(listen_spec(environ))


def nodes_dir(state_dir) -> Path:
    return Path(state_dir) / "nodes"


def node_dir(state_dir, alias) -> Path:
    if not ALIAS.match(alias or ""):
        raise ValueError("bad node alias %r" % (alias,))
    return nodes_dir(state_dir) / alias


def agent_bytes():
    return AGENT_FILE.read_bytes()


def agent_version():
    return hashlib.sha256(agent_bytes()).hexdigest()[:16]


def key_hash(key):
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- TLS

@dataclass(frozen=True)
class Tls:
    cert: Path
    key: Path
    pin: str  # SHA-256 of the certificate's DER, hex: what node_agent.py pins.
    spki: str  # base64 SHA-256 of the public key's DER: curl's --pinnedpubkey sha256//<spki>.


def ensure_tls(state_dir, *, openssl="openssl"):
    """The hub's certificate, made on first use (EC P-256, CERT_DAYS)."""
    folder = nodes_dir(state_dir) / "tls"
    ensure_private_dir(folder)
    cert, key = folder / "hub.crt", folder / "hub.key"
    with file_lock(folder / "tls.lock"):
        if not (cert.exists() and key.exists()):
            subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", str(CERT_DAYS), "-subj", "/CN=covey-hub"],
                           check=True, capture_output=True, timeout=60)
            os.chmod(key, 0o600)
        der = subprocess.run([openssl, "x509", "-in", str(cert), "-outform", "der"], check=True, capture_output=True,
                             timeout=30).stdout
        pub = subprocess.run([openssl, "x509", "-in", str(cert), "-noout", "-pubkey"], check=True, capture_output=True,
                             timeout=30).stdout
        spki_der = subprocess.run([openssl, "pkey", "-pubin", "-outform", "der"], input=pub, check=True,
                                  capture_output=True, timeout=30).stdout
    return Tls(cert, key, hashlib.sha256(der).hexdigest(), base64.b64encode(hashlib.sha256(spki_der).digest()).decode())


# ---------------------------------------------------------------- registry and joins

def _lock(state_dir):
    folder = nodes_dir(state_dir)
    ensure_private_dir(folder)
    return file_lock(folder / "registry.lock")


def registry(state_dir) -> dict:
    """alias -> entry of every node, revoked ones included."""
    value = read_object(nodes_dir(state_dir) / "registry.json").get("nodes")
    return value if isinstance(value, dict) else {}


def active(state_dir) -> dict:
    return {alias: entry for alias, entry in registry(state_dir).items() if not entry.get("revoked_at")}


def _save_registry(state_dir, nodes):
    write_json(nodes_dir(state_dir) / "registry.json", {"schema": 1, "nodes": nodes}, ensure_ascii=False, indent=1)


def open_join(state_dir, alias, title, *, via="paste", ttl=JOIN_TTL, now=None):
    """A one-time token that makes the next node presenting it ``alias``; ValueError for a bad or taken alias."""
    if not ALIAS.match(alias or "") or alias == LOCAL:
        raise ValueError("名字要以小写字母开头，只用小写字母、数字和 -，最多 24 个字符，且不能叫 local")
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(24)
    with _lock(state_dir):
        if alias in active(state_dir):
            raise ValueError("已经有一台叫 %s 的设备" % alias)
        path = nodes_dir(state_dir) / "joins.json"
        joins = {k: v for k, v in read_object(path).items() if isinstance(v, dict) and v.get("expires", 0) > now}
        joins[key_hash(token)] = {"alias": alias, "title": title or alias, "expires": now + ttl, "via": via}
        write_json(path, joins, ensure_ascii=False)
    return token


def claim(state_dir, token, info, *, now=None):
    """(alias, key) for a node presenting ``token``; the token is used up. None when it is unknown or expired."""
    now = time.time() if now is None else now
    with _lock(state_dir):
        path = nodes_dir(state_dir) / "joins.json"
        joins = read_object(path)
        entry = joins.pop(key_hash(token), None)
        write_json(path, joins, ensure_ascii=False)
        if not isinstance(entry, dict) or entry.get("expires", 0) <= now:
            return None
        nodes = registry(state_dir)
        alias = entry["alias"]
        if alias in nodes and not nodes[alias].get("revoked_at"):
            return None
        key = secrets.token_urlsafe(32)
        nodes[alias] = {"title": entry.get("title") or alias, "key_sha256": key_hash(key), "joined_at": now,
                        "via": entry.get("via", "paste"), "info": info if isinstance(info, dict) else {}}
        _save_registry(state_dir, nodes)
    return alias, key


def ensure_local(state_dir, title="本机", *, now=None):
    """The hub's own node's key: made and registered on first use, kept in ``tls/local.key`` (0600)."""
    path = nodes_dir(state_dir) / "tls" / "local.key"
    ensure_private_dir(path.parent)
    with _lock(state_dir):
        key = path.read_text().strip() if path.exists() else ""
        nodes = registry(state_dir)
        entry = nodes.get(LOCAL) or {}
        if not key or entry.get("key_sha256") != key_hash(key) or entry.get("revoked_at"):
            key = secrets.token_urlsafe(32)
            path.write_text(key)
            os.chmod(path, 0o600)
            nodes[LOCAL] = {"title": title, "key_sha256": key_hash(key), "joined_at": time.time() if now is None else now,
                            "via": "local", "info": {}}
            _save_registry(state_dir, nodes)
    return key


def verify(state_dir, alias, key):
    """The registry entry of ``alias`` when ``key`` is its key; "revoked" for a revoked node; None otherwise."""
    entry = registry(state_dir).get(alias) if isinstance(alias, str) else None
    if not isinstance(entry, dict) or not isinstance(key, str):
        return None
    if not secrets.compare_digest(entry.get("key_sha256", ""), key_hash(key)):
        return None
    return "revoked" if entry.get("revoked_at") else entry


def revoke(state_dir, alias, *, now=None):
    """Marks ``alias`` revoked (its next hello is answered ``revoke``); False when there is no such node."""
    with _lock(state_dir):
        nodes = registry(state_dir)
        if alias not in nodes or nodes[alias].get("revoked_at"):
            return False
        nodes[alias]["revoked_at"] = time.time() if now is None else now
        _save_registry(state_dir, nodes)
    return True


def forget(state_dir, alias):
    """Drops a revoked node's entry once it has been told (or never came back)."""
    with _lock(state_dir):
        nodes = registry(state_dir)
        if nodes.get(alias, {}).get("revoked_at"):
            nodes.pop(alias)
            _save_registry(state_dir, nodes)


def update_info(state_dir, alias, info):
    with _lock(state_dir):
        nodes = registry(state_dir)
        if alias in nodes and isinstance(info, dict) and nodes[alias].get("info") != info:
            nodes[alias]["info"] = info
            _save_registry(state_dir, nodes)


# ---------------------------------------------------------------- what nodes report

def day(epoch):
    return dt.datetime.fromtimestamp(epoch).strftime("%Y%m%d")


def append_line(path: Path, row):
    ensure_private_dir(path.parent)
    with open(path, "a") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def record_sample(state_dir, alias, sample, *, now=None):
    """A sample as it arrived: ``raw/``, and ``latest.json`` when it is the newest: a later sequence number of the same ring
    (the node's clock set back keeps it moving), or a later time (a node whose ring started again)."""
    now = time.time() if now is None else now
    folder = node_dir(state_dir, alias)
    row = dict(sample, got=round(now, 3))
    append_line(folder / "raw" / ("%s.jsonl" % day(sample.get("t") or now)), row)
    latest = read_object(folder / "latest.json")
    later = _number(sample.get("seq")) is not None and _number(latest.get("seq")) is not None and sample["seq"] > latest["seq"]
    if later or float(sample.get("t") or 0) >= float(latest.get("t") or 0):
        write_json(folder / "latest.json", row, ensure_ascii=False)


def last_seq(state_dir, alias):
    return int(read_object(node_dir(state_dir, alias) / "link.json").get("seq") or 0)


def write_link(state_dir, alias, **fields):
    path = node_dir(state_dir, alias) / "link.json"
    ensure_private_dir(path.parent)
    link = read_object(path)
    link.update(fields)
    write_json(path, link, ensure_ascii=False)
    return link


def read_link(state_dir, alias):
    return read_object(node_dir(state_dir, alias) / "link.json")


def read_latest(state_dir, alias):
    return read_object(node_dir(state_dir, alias) / "latest.json")


def online(link, now=None):
    now = time.time() if now is None else now
    return bool(link.get("connected")) and now - float(link.get("heard") or 0) <= ONLINE_SECONDS


class Minutes:
    """Folds samples into one row a minute per node (``minute_row``) and appends the row when the minute ends."""

    def __init__(self):
        self.open = {}  # alias -> (minute, [samples])

    def add(self, state_dir, alias, sample):
        minute = int((sample.get("t") or time.time()) // 60)
        current = self.open.get(alias)
        if current and current[0] != minute:
            self.flush(state_dir, alias)
            current = None
        if current is None:
            current = self.open[alias] = (minute, [])
        current[1].append(sample)

    def flush(self, state_dir, alias):
        current = self.open.pop(alias, None)
        if current and current[1]:
            row = minute_row(current[0] * 60, current[1])
            append_line(node_dir(state_dir, alias) / "minutes" / ("%s.jsonl" % day(row["t"])), row)


def _avg_max(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return (round(sum(values) / len(values), 1), round(max(values), 1)) if values else (None, None)


def minute_row(start, samples):
    """One minute: CPU and memory average and peak, each disk's fullest, GPU utilisation, the top processes of the
    minute's last sample, and whether a burst ran."""
    cpu = _avg_max([(s.get("cpu") or {}).get("pct") for s in samples])
    mem = _avg_max([(s.get("mem") or {}).get("pct") for s in samples])
    last = samples[-1]
    disks = {}
    for s in samples:
        for d in s.get("disk") or []:
            if isinstance(d, dict) and d.get("pct") is not None:
                disks[d["path"]] = max(disks.get(d["path"], 0), d["pct"])
    row = {"t": start, "n": len(samples), "cpu": cpu[0], "cpu_max": cpu[1], "mem": mem[0], "mem_max": mem[1],
           "mem_used": (last.get("mem") or {}).get("used"), "mem_limit": (last.get("mem") or {}).get("limit"),
           "disk": disks, "burst": any(s.get("burst") for s in samples),
           "top": [{k: p.get(k) for k in ("comm", "rss", "cpu", "task") if p.get(k) is not None}
                   for p in (last.get("procs") or [])[:5]]}
    gpu = [g for s in samples for g in (s.get("gpu") or [])]
    if gpu:
        row["gpu"] = _avg_max([g.get("util") for g in gpu])[0]
    return row


def prune(state_dir, *, now=None):
    """Removes raw files older than RAW_DAYS and minute files older than MINUTE_DAYS, of every node."""
    now = time.time() if now is None else now
    removed = 0
    root = nodes_dir(state_dir)
    if not root.is_dir():
        return 0
    for folder in root.iterdir():
        if not folder.is_dir() or not ALIAS.match(folder.name):
            continue
        for sub, days in (("raw", RAW_DAYS), ("minutes", MINUTE_DAYS)):
            cutoff = day(now - days * 86400)
            try:
                names = os.listdir(folder / sub)
            except OSError:
                continue
            for name in names:
                if name.endswith(".jsonl") and name[:8].isdigit() and name[:8] < cutoff:
                    try:
                        os.unlink(folder / sub / name)
                        removed += 1
                    except OSError:
                        pass
    return removed


# ---------------------------------------------------------------- what the 设备 page draws

def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def gauges(latest):
    """A node's newest sample as the 设备 page's charts read it: {at, cpu, cores, mem, mem_used, mem_limit, disk, disk_path,
    disk_free, disk_total}, percentages and bytes; None where the node did not measure it (a CPU before its second sample, a
    machine with no disk listed). ``at`` is when the hub got it (its clock, as the page's). None for no sample at all."""
    if not isinstance(latest, dict) or not latest:
        return None
    cpu, mem = latest.get("cpu") or {}, latest.get("mem") or {}
    disks = [d for d in latest.get("disk") or [] if isinstance(d, dict) and _number(d.get("pct")) is not None]
    fullest = max(disks, key=lambda d: d["pct"]) if disks else {}
    return {"at": _number(latest.get("got")) or _number(latest.get("t")), "cpu": _number(cpu.get("pct")), "cores": _number(cpu.get("cores")),
            "mem": _number(mem.get("pct")), "mem_used": _number(mem.get("used")), "mem_limit": _number(mem.get("limit")),
            "disk": _number(fullest.get("pct")), "disk_path": str(fullest["path"]) if fullest.get("path") else None,
            "disk_free": _number(fullest.get("free")), "disk_total": _number(fullest.get("total"))}


def _point(row):
    """(CPU, memory, fullest disk) of a minute row, None where it has none."""
    disk = [v for v in (row.get("disk") or {}).values() if _number(v) is not None] if isinstance(row.get("disk"), dict) else []
    return _number(row.get("cpu")), _number(row.get("mem")), (max(disk) if disk else None)


class Trends:
    """The minute rows of every node the 设备 page asked for, kept since the oldest a chart shows: a day file is read from where
    the last read stopped (a line not ended yet waits), so the page built every minute reads a minute's new lines, not the day."""

    def __init__(self):
        self.lock = threading.Lock()
        self.nodes = {}  # minutes folder -> {"read": {file name: bytes read}, "rows": {minute start: (cpu, mem, disk)}}

    def rows(self, folder, since, now):
        """{minute start: (cpu, mem, disk)} of ``folder``'s rows from ``since`` on."""
        with self.lock:
            seen = self.nodes.setdefault(str(folder), {"read": {}, "rows": {}})
            day_at = dt.datetime.fromtimestamp(since).date()
            last = dt.datetime.fromtimestamp(now).date()
            wanted = set()
            while day_at <= last:
                name = "%s.jsonl" % day_at.strftime("%Y%m%d")
                wanted.add(name)
                self._read(folder / name, name, seen)
                day_at += dt.timedelta(days=1)
            seen["read"] = {name: at for name, at in seen["read"].items() if name in wanted}
            seen["rows"] = {t: v for t, v in seen["rows"].items() if t >= since}
            return dict(seen["rows"])

    @staticmethod
    def _read(path, name, seen):
        at = seen["read"].get(name, 0)
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() < at:  # The file is shorter than what was read: written again, read it whole.
                    at = 0
                handle.seek(at)
                chunk = handle.read()
        except OSError:
            return
        end = chunk.rfind(b"\n") + 1
        for line in chunk[:end].splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and _number(row.get("t")) is not None:
                seen["rows"][int(row["t"])] = _point(row)
        seen["read"][name] = at + end


TRENDS = Trends()


def _bucket(values, fold):
    values = [v for v in values if v is not None]
    return round(fold(values), 1) if values else None


def trend(state_dir, alias, now=None, *, trends=None, skew=0.0):
    """A node's charts on the 设备 page, by TREND_SPANS key: {t0, step, cpu, mem, disk}, from ``t0`` (epoch seconds) one value a
    ``step`` seconds, None where no minute row is (the node was off or not yet there). ``h1``: the last hour's ended minutes, each
    as its row (CPU and memory the minute's average); ``d1``: the last day by ten minutes up to the one under way, CPU the average
    of its minutes, memory and disk their highest. The minute rows are by the node's clock: with ``skew`` (link.json's, the
    hub's clock minus the node's) of a minute or more the buckets are the node's and ``t0`` is moved onto the hub's clock."""
    now = time.time() if now is None else now
    skew = skew if isinstance(skew, (int, float)) and abs(skew) >= SKEW_SECONDS else 0
    now -= skew
    widest = max(span for span, _ in TREND_SPANS.values())
    rows = (trends or TRENDS).rows(node_dir(state_dir, alias) / "minutes", now - widest - 600, now)
    out = {}
    for key, (span, step) in TREND_SPANS.items():
        count = span // step
        end = int(now // step) * step - (step if step == 60 else 0)  # The minute rows are written when the minute ends.
        t0 = end - (count - 1) * step
        cpu, mem, disk = [], [], []
        for start in range(t0, end + 1, step):
            inside = [rows[t] for t in range(start, start + step, 60) if t in rows]
            cpu.append(_bucket([p[0] for p in inside], lambda v: sum(v) / len(v)))
            mem.append(_bucket([p[1] for p in inside], max))
            disk.append(_bucket([p[2] for p in inside], max))
        out[key] = {"t0": t0 + skew, "step": step, "cpu": cpu, "mem": mem, "disk": disk}
    return out
