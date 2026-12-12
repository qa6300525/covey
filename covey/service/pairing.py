#!/usr/bin/env python3
"""Issue a one-time owner pairing code for an explicitly configured bot app."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import time

from covey.core.locks import resource_lock
from covey.core.state import read_json, update_json, write_durable_json as save

WEB_PAIR_FILE = "pair-login.json"
WEB_PAIR_TTL = 86400


def issue(state, app_id):
    identity = state / 'bot-identity.json'
    if identity.exists() and read_json(identity).get('owner'):
        raise ValueError('bot already has an owner; pairing cannot replace it')
    code = secrets.token_urlsafe(24)
    path = state / 'owner-pairing.json'
    save(path, {'app_id': app_id, 'sha256': hashlib.sha256(code.encode()).hexdigest(),
                'expires_at': time.time() + 86400})
    return code, path


def issue_web_pair(state, page_url, *, ttl=WEB_PAIR_TTL, now=None):
    """Issue a one-time 24h SHA-256 ``/pair`` login link for a Feishu-free self-hosted web workbench."""
    base = str(page_url or "").strip().rstrip("/")
    if not base or not base.startswith(("http://", "https://")):
        raise ValueError("page_url must start with http:// or https://")
    now_ts = time.time() if now is None else float(now)
    code = secrets.token_urlsafe(24)
    path = Path(state) / "web" / WEB_PAIR_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    save(path, {
        "schema_version": 1,
        "kind": "web_pair",
        "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
        "issued_at": now_ts,
        "expires_at": now_ts + float(ttl),
        "used_at": None,
    })
    os.chmod(path, 0o600)
    return f"{base}/pair?token={code}", code, path


def verify_web_pair(state, token, now=None) -> bool:
    """Verify and atomically consume a one-time ``/pair`` login token stored in ``state``."""
    raw = str(token or "").strip()
    if not raw:
        return False
    path = Path(state) / "web" / WEB_PAIR_FILE
    if not path.is_file():
        return False
    now_ts = time.time() if now is None else float(now)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    accepted = False
    with resource_lock("web-pair", str(path)):
        def _consume(current):
            nonlocal accepted
            if (current.get("kind") != "web_pair"
                    or current.get("used_at") is not None
                    or float(current.get("expires_at") or 0) <= now_ts):
                return current
            expected = str(current.get("sha256") or "")
            if expected and hmac.compare_digest(expected, digest):
                accepted = True
                return {**current, "used_at": now_ts}
            return current

        update_json(path, _consume, ensure_ascii=False, indent=2)
    return accepted


def main():
    p = argparse.ArgumentParser(prog="covey_pairing.py", description=__doc__)
    p.add_argument('--state-dir', type=Path, required=True)
    p.add_argument('--app-id', required=True)
    args = p.parse_args()
    code, path = issue(args.state_dir.expanduser().resolve(), args.app_id)
    print(json.dumps({'pairing_file': str(path), 'message': '/pair ' + code, 'expires_in_hours': 24}))


if __name__ == '__main__':
    main()
