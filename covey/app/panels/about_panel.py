"""关于本机 on the web page's 设置 (app/web/web_settings.py ``about``): read-only live status of this machine
(hostname, available/unavailable Harnesses with reasons, boot hosting status, and enabled user-visible extensions).

The retired 22-row default capability checklist is no longer populated; ``groups`` and ``features`` remain as empty
lists in ``facts()`` so older web builds keep parsing ``about`` without error.

It has no record of its own: ``facts`` reads the deployment at each push of the page's settings.
"""
from __future__ import annotations

from pathlib import Path
import platform
import time

from covey.app.panels import welcome
from covey.core import extensions

GROUPS: tuple = ()
FEATURES: tuple = ()


class Probe:
    """Kept for callers constructing a probe; ``features()`` returns an empty list."""

    def __init__(self, state_dir, apps, runtime):
        self.state_dir, self.apps, self.runtime = state_dir, apps, runtime


def features(probe) -> list:
    """Retired default capability checklist: returns an empty list for wire compatibility."""
    return []


HOSTING_SECONDS = 600  # How long one reading of the hosting is shown: it may ask systemctl, launchctl or crontab.
HOSTING_TONES = {"✓": "ok", "!": "warn", "✗": "fail"}  # service/doctor_words.py's marks, as the page's tones.
_hosting: dict = {}  # Service root -> (monotonic time read, the row).


def hosting(root=None) -> dict:
    """运行环境托管 in one line, for 更新 and 关于本机 (web/client/src/cv/Upgrade.tsx, settings/AboutTab.tsx): whether this
    deployment comes back by itself after a reboot, as ``covey doctor`` says it (service/doctor.py ``boot_report``, words
    from service/doctor_words.py ``boot_row``), whatever hosts it: systemd, launchd, cron or an extension's own. {status,
    summary, next}; read at most every HOSTING_SECONDS."""
    from covey.core.paths import service_root
    from covey.service import doctor, doctor_words

    folder = Path(root) if root is not None else service_root()
    kept = _hosting.get(str(folder))
    if kept is not None and time.monotonic() - kept[0] < HOSTING_SECONDS:
        return dict(kept[1])
    try:
        mark, summary, step = doctor_words.boot_row(doctor.boot_report(folder), "")
        row = {"status": HOSTING_TONES.get(mark, "unknown"), "summary": summary, "next": step}
    except (OSError, ValueError) as exc:
        row = {"status": "unknown", "summary": f"读不出来（{type(exc).__name__}）", "next": ""}
    _hosting[str(folder)] = (time.monotonic(), row)
    return dict(row)


def facts(state_dir, apps, runtime) -> dict:
    """The deployment now: hostname, available/unavailable Harnesses, hosting status, user-visible extensions, and
    wire-compatible empty ``groups``/``features`` lists."""
    titles, down = welcome.harnesses(apps, runtime)
    try:
        enabled_pkgs = extensions.enabled()
        loaded = {ext.package: ext for ext in extensions.manifests()}
        packages = [
            pkg for pkg in enabled_pkgs
            if (loaded[pkg].visibility if pkg in loaded else "user") != "internal"
        ]
    except extensions.ExtensionError:
        packages = []
    return {
        "host": platform.node(),
        "harnesses": titles,
        "down": down,
        "groups": [],
        "features": [],
        "extensions": list(packages),
        "state_dir": str(state_dir),
        "hosting": hosting(),
    }
