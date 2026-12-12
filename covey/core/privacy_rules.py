"""Generic privacy scanning rules shared by ``scripts/privacy_check.py`` and ``covey plugins validate``.

Catches real platform identifiers, private network IPs, common secret token shapes, non-placeholder emails and
personal filesystem paths while honoring inline ``privacy: allow <reason>`` and whole-file ``privacy: allow-file``
exemptions. Standard library only.
"""
from __future__ import annotations

import ipaddress
import re

ALLOW = re.compile(r"privacy:\s*allow\s+(\S.*)")
ALLOW_FILE = re.compile(r"^[ \t]*(?:#|<!--|//)[ \t]*privacy:\s*allow-file\s+(\S.*)", re.M)
PLACEHOLDER_MAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "users.noreply.github.com",
    "noreply.github.com",
    "anthropic.com",
    "localhost",
}
PLACEHOLDER_HOME = {
    "user",
    "me",
    "tiger",
    "name",
    "you",
    "username",
    "your-name",
    "xxx",
    "<user>",
    "$user",
    "home",
    "runner",
}

RULES = (
    ("飞书 open_id", re.compile(r"\bou_[0-9a-f]{16,}\b")),
    ("飞书 union_id", re.compile(r"\bon_[0-9a-f]{16,}\b")),
    ("飞书 chat_id", re.compile(r"\boc_[0-9a-f]{16,}\b")),
    ("飞书消息 id", re.compile(r"\bom_[0-9a-f]{16,}\b")),
    ("飞书 App ID", re.compile(r"\bcli_[0-9a-f]{12,}\b")),
    ("内网 IPv6", re.compile(r"(?<![0-9A-Za-z:.])f[cd][0-9a-f]{2}:[0-9a-f:]*:[0-9a-f:]*(?![0-9A-Za-z:])", re.I)),
    (
        "私网 IP",
        re.compile(
            r"(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
            r"|192\.168\.\d{1,3}\.\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})(?![\d.])"
        ),
    ),
    (
        "令牌形状",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}"
            r"|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
            r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
            r"|t-[0-9a-f]{20,}|u-[A-Za-z0-9]{20,})\b"
        ),
    ),
    ("个人或公司路径 /mnt/bn", re.compile(r"/mnt/bn\b")),  # privacy: allow 通用隐私规则定义本身
    ("个人或公司路径 /opt/tiger", re.compile(r"/opt/tiger\b")),  # privacy: allow 通用隐私规则定义本身
)
EMAIL = re.compile(r"(?<![\w.+-])([\w.+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})(?![\w-])")
SSH_USERS = {"git", "hg"}
HOME = re.compile(r"/home/([A-Za-z0-9._-]+)")
IP_RULE_NAMES = frozenset({"私网 IP", "内网 IPv6"})


def normalize_ip(raw: str) -> str | None:
    """Return canonical IPv4/IPv6 string if ``raw`` is an IP literal, else ``None``."""
    text = str(raw or "").strip().lower().strip("[]")
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def scan_text(text: str, denylist=(), rel: str = "", allowed_ips=()) -> list[tuple[int, str]]:
    """Return ``[(lineno, rule_name), ...]``; lines with ``privacy: allow <reason>`` are skipped."""
    found: list[tuple[int, str]] = []
    active_denylist = [] if ALLOW_FILE.search(text) else [(n, p) for n, p, skip in denylist if not rel.startswith(skip)]
    allowed_ip_set = {norm for raw_ip in allowed_ips if (norm := normalize_ip(raw_ip)) is not None}
    for number, line in enumerate(text.splitlines(), 1):
        if ALLOW.search(line) and not ALLOW_FILE.search(line):
            continue
        hits: list[str] = []
        for name, pat in RULES:
            if allowed_ip_set and name in IP_RULE_NAMES:
                for match in pat.finditer(line):
                    matched_ip = normalize_ip(match.group(0)) or match.group(0).lower()
                    if matched_ip not in allowed_ip_set:
                        hits.append(name)
                        break
            elif pat.search(line):
                hits.append(name)
        for match in EMAIL.finditer(line):
            local_part = match.group(1).lower()
            domain = match.group(2).lower()
            if local_part in SSH_USERS or (local_part.lstrip("-+") in SSH_USERS and line[match.end():match.end() + 1] == ":"):
                continue
            if domain not in PLACEHOLDER_MAIL_DOMAINS and not domain.endswith(".example"):
                hits.append("真实邮箱")
        for match in HOME.finditer(line):
            if match.group(1).lower() not in PLACEHOLDER_HOME:
                hits.append("个人路径 /home/<人名>")
        hits += [name for name, pat in active_denylist if pat.search(line)]
        found += [(number, name) for name in dict.fromkeys(hits)]
    return found
