"""The launch catalog of ``agy models`` and enabled extensions' ``agy_models`` hooks: each model once, with the budgets its slugs name."""
from __future__ import annotations

import logging
import re
import threading

from covey.backends.gateway import connection
from covey.core import extensions, gateways
from covey.core.budgets import ladder

# The budgets agy's --effort takes (it refuses others). Their order and the one a card preselects are core/budgets.py's: a
# row here says only what the model offers, and its default only where agy or the gateway names one.
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
STANDARD_EFFORTS = ("low", "medium", "high", "xhigh", "max")
GATEWAY_EFFORTS = ("none", "minimal", *STANDARD_EFFORTS)
SLUG_RE = re.compile(r"[a-z][a-z0-9]*(?:[-._][a-z0-9]+)+")
LOG = logging.getLogger(__name__)
_REPORTED = set()  # What was logged already, so a bad row or a failing hook is one line, not one per refresh.
EXTENSION_MODELS_TIMEOUT = 5.0


def catalog_row(slug, display_name, efforts=(), default=""):
    """One model of Antigravity's catalog, matching ``models_from_listing``'s shape."""
    ordered = ladder(e for e in efforts if e in EFFORTS)
    row = {"display_name": str(display_name or slug),
           "supported_reasoning_levels": [{"effort": e} for e in ordered]}
    if default in ordered:
        row["default_reasoning_level"] = default
    return {"slug": str(slug), **row}


def models_from_listing(text):
    """The launch catalog of ``agy models``' output, one ``<slug>\t<name>`` a line (1.5.13: ``gemini-4-neon-high\t
    Gemini 4 Neon (High)``). A slug ending in a budget is that budget of its model (``--model gemini-4-neon --effort
    high``, which agy takes and checks), so the card lists the model once with its budgets; one without
    (``gemini-pro-orchestrator``) is a model of its own. Any other line (``Fetching…``, a heading) is skipped."""
    catalog = {}
    for line in str(text or "").splitlines():
        slug, _, name = line.strip().partition("\t")
        slug, name = slug.strip(), name.strip()
        if not SLUG_RE.fullmatch(slug):
            continue
        base, _, effort = slug.rpartition("-")
        if effort in EFFORTS and base:
            row = catalog.setdefault(base, {"display_name": re.sub(r"\s*\([^()]*\)$", "", name) or base,
                                            "supported_reasoning_levels": []})
            if effort not in [level["effort"] for level in row["supported_reasoning_levels"]]:
                row["supported_reasoning_levels"].append({"effort": effort})
        else:
            catalog.setdefault(slug, {"display_name": name or slug, "supported_reasoning_levels": []})
    for row in catalog.values():
        row["supported_reasoning_levels"] = [{"effort": e} for e in ladder(level["effort"] for level in row["supported_reasoning_levels"])]
    return catalog


def _report(key, message):
    if key not in _REPORTED:
        _REPORTED.add(key)
        LOG.warning("%s", message)


def extension_models():
    """The rows of the enabled packages' ``agy_models`` hooks (``models() -> list of catalog rows``). A row is kept
    only when its slug starts with a prefix the same package's PROVIDERS declare for the agy Harness, so
    core/providers.py can label it; the rest is dropped with one log line. A hook that raises or takes longer than
    EXTENSION_MODELS_TIMEOUT adds nothing."""
    rows = {}
    for extension in extensions.manifests():
        if "agy_models" not in extension.hooks:
            continue
        prefixes = [p["prefix"] for p in extension.providers if p.get("harness") == "agy" and p.get("prefix")]
        found, failed = [], []

        def ask(package=extension.package):
            try:
                found.extend(dict(row) for row in extensions.hook_module(package, "agy_models").models())
            except Exception as error:  # noqa: BLE001: an extension's failure must not touch the native catalog.
                failed.append(error)

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        worker.join(EXTENSION_MODELS_TIMEOUT)
        if worker.is_alive() or failed:
            why = "timed out" if worker.is_alive() else f"{type(failed[0]).__name__}: {failed[0]}"
            _report((extension.package, "hook"), f"extension {extension.package!r} agy_models gave no models ({why})")
            continue
        for row in found:
            slug = row.get("slug") if isinstance(row, dict) else None
            levels = row.get("supported_reasoning_levels") if isinstance(row, dict) else None
            if (not isinstance(slug, str) or not isinstance(levels, list)
                    or not any(slug.startswith(prefix) for prefix in prefixes)):
                _report((extension.package, str(slug)), f"extension {extension.package!r} agy_models row {slug!r} "
                        "dropped: its slug must start with a prefix its PROVIDERS declare for agy")
            elif slug not in rows:
                entry = {"display_name": str(row.get("display_name") or slug),
                         "supported_reasoning_levels": [dict(x) for x in levels if isinstance(x, dict) and x.get("effort") in EFFORTS]}
                default = row.get("default_reasoning_level")
                if isinstance(default, str) and default:
                    entry["default_reasoning_level"] = default
                rows[slug] = entry
    return rows


def gateway_models(ctx, refresh: bool = False) -> dict:
    """Unified model gateways (core/gateways.py) matching ``agy``, formatted as Antigravity catalog rows."""
    state_dir = getattr(ctx, "state_dir", None)
    if not state_dir:
        return {}
    rows = {}
    for gateway in gateways.for_harness("agy"):
        if not gateway.prefix:
            continue
        try:
            fetched = connection.catalog_for_harness(gateway, state_dir, "agy", refresh=refresh)
        except ValueError:
            continue
        _proto, bridged = gateway.wire_for("agy")
        for model, row in fetched.items():
            slug = gateway.prefix + model
            if slug in rows:
                continue
            raw_levels = [
                item["effort"] for item in row.get("supported_reasoning_levels") or []
                if isinstance(item, dict) and item.get("effort") in GATEWAY_EFFORTS
            ]
            # A row that lists no levels gets the standard ones when bridged or when the directory names no protocols;
            # one whose list is empty is a model without reasoning (connection.parse_catalog) and gets none.
            standard = (bridged or gateway.protocol_mode == "default") and not row.get("no_reasoning")
            levels = raw_levels or (list(STANDARD_EFFORTS) if standard else [])
            ordered = ladder(levels)
            display = str(row.get("display_name") or model) + f" ({gateway.display})"
            entry = {
                "display_name": display,
                "supported_reasoning_levels": [{"effort": e} for e in ordered],
            }
            default = str(row.get("default_reasoning_level") or "")
            if default in ordered:
                entry["default_reasoning_level"] = default
            rows[slug] = entry
    return rows


def with_extension_models(catalog):
    """``catalog`` with the extensions' models added after its own; a slug the catalog has stays as it is."""
    try:
        extra = extension_models()
    except Exception as error:  # noqa: BLE001: the manifests failing to load is reported where they are used.
        _report(("manifests", type(error).__name__), f"agy_models skipped: {error}")
        return catalog
    return {**catalog, **{slug: row for slug, row in extra.items() if slug not in catalog}} if extra else catalog
