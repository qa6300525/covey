"""Generate and asynchronously publish 1-minute decision background and delivery review HTML pages."""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from covey.app import answer_cards
from covey.cards.answer_card import review_page_element
from covey.core import background, criteria, projects, web_sync
from covey.core.app_manifest import artifact_upload
from covey.core.checkpoint import artifact_key, checkpoint_delivery, delivery_commits, read_checkpoint
from covey.core.diff import missing_commits
from covey.core.jobs import safe_slug, upsert_job_record
from covey.core.one_min_page import (
    DECISION_KIND,
    DELIVERY_KIND,
    MAX_DIFF_EXCERPT_CHARS,
    build_decision_brief,
    build_delivery_brief,
    decision_page_digest,
    is_substantive_delivery,
    render_decision_page,
    render_delivery_page,
    should_build_decision_page,
)
from covey.core.state import private_folder, read_object, write_private_text
from covey.core.store import update_question
from covey.core.topics import topic_label, topic_title
from covey.core.trace_store import load_trace
from covey.feishu.drive import DriveError, drive_link, drive_upload
from covey.feishu.transport import is_ambiguous_failure, last_failure, set_failure

PAGES_DIR = "one-min-pages"
UPLOAD_CLAIM_TTL = 300.0
SYNC_CLAIM_TTL = 60.0
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_SAFE_NAME_RE = re.compile(r"[^\w.\-一-鿿]+")


def _safe_filename(stem: str, suffix: str = ".html") -> str:
    cleaned = _SAFE_NAME_RE.sub("-", str(stem or "").strip()).strip("-._")
    cleaned = cleaned[:64] or "page"
    return cleaned + suffix


def _topic_meta(state_dir: Path, topic_id: str) -> tuple[str, str, str]:
    label = topic_label(state_dir, topic_id) if topic_id else ""
    title = topic_title(state_dir, topic_id) if topic_id else ""
    project_name = ""
    if topic_id:
        try:
            tp = projects.topic_project(state_dir, topic_id)
            pid = tp[0] if isinstance(tp, tuple) and tp else (tp.get("id") if isinstance(tp, dict) else "")
            if pid:
                proj = projects.read_record(state_dir, pid)
                if isinstance(proj, dict):
                    project_name = str(proj.get("name") or "")
        except (OSError, ValueError, KeyError, TypeError):
            project_name = ""
    return label, title, project_name


def _source_topic_items(state_dir: Path, record: dict) -> tuple[dict, ...]:
    items = []
    for raw in record.get("source_topics") or ():
        if isinstance(raw, dict):
            tid = str(raw.get("topic_key") or raw.get("topic_id") or "").strip()
            label = str(raw.get("label") or (topic_label(state_dir, tid) if tid else "") or tid[:8])
            title = str(raw.get("title") or (topic_title(state_dir, tid) if tid else ""))
            items.append({"label": label, "title": title})
        elif isinstance(raw, str) and raw.strip():
            tid = raw.strip()
            items.append({"label": topic_label(state_dir, tid) or tid[:8], "title": topic_title(state_dir, tid)})
    return tuple(items[:8])


def decision_page_path(state_dir: Path, token: str) -> Path:
    """Stable local HTML path for question ``token``'s 1-minute decision background page."""
    return Path(state_dir) / PAGES_DIR / f"decision-{safe_slug(token, 'decision')[:32]}.html"


def prepare_decision_page(state_dir: Path, record: dict, *, turn_excerpt: str = "") -> dict | None:
    """Synchronously write the 1-minute decision background HTML page when ``record`` warrants one; no network I/O."""
    if not should_build_decision_page(record):
        return None
    token = str(record.get("token") or "").strip()
    if not token:
        return None
    topic_id = str(record.get("topic_id") or "")
    label, title, project_name = _topic_meta(state_dir, topic_id)
    steward = record.get("steward") if isinstance(record.get("steward"), dict) else {}
    if not project_name and steward.get("project_name"):
        project_name = str(steward["project_name"])
    sources = _source_topic_items(state_dir, record)
    excerpt = str(turn_excerpt or record.get("mirror_output") or "")
    digest = decision_page_digest(
        record,
        topic_label=label,
        topic_title=title,
        project_name=project_name,
        source_topics=sources,
        turn_excerpt=excerpt,
    )
    path = decision_page_path(state_dir, token)
    existing = record.get("decision_page") if isinstance(record.get("decision_page"), dict) else {}
    if existing.get("digest") == digest and existing.get("path") == str(path) and path.is_file():
        return existing

    brief = build_decision_brief(
        record,
        topic_label=label,
        topic_title=title,
        project_name=project_name,
        source_topics=sources,
        turn_excerpt=excerpt,
    )
    html_text = render_decision_page(brief)
    write_private_text(path, html_text)
    tag = label or (f"q-{token[:8]}")
    display_name = _safe_filename(f"1分钟决策背景-{tag}")
    web_url = ""
    try:
        if steward.get("lead") and steward.get("project_key"):
            web_url = web_sync.project_url(str(steward["project_key"]))
        elif topic_id:
            web_url = web_sync.topic_url(topic_id)
    except Exception:  # noqa: BLE001 - optional link only
        web_url = ""
    return {
        "kind": DECISION_KIND,
        "name": display_name,
        "path": str(path),
        "size": len(html_text.encode("utf-8")),
        "digest": digest,
        "url": "",
        **({"web_url": web_url} if web_url else {}),
        "uploading": bool(artifact_upload()),
        "status": "idle",
        "upload_state": "idle",
        "synced_targets": {},
        "syncing_targets": {},
    }


def ensure_decision_page(ctx, record: dict, *, turn_excerpt: str = "") -> dict | None:
    """Prepare the decision page for ``record`` and persist its metadata onto the question record if changed."""
    if not isinstance(record, dict):
        return None
    try:
        page = prepare_decision_page(ctx.state_dir, record, turn_excerpt=turn_excerpt)
    except Exception as exc:  # noqa: BLE001 - never block question delivery
        log = getattr(getattr(ctx, "runtime", None), "log", None)
        if callable(log):
            log(f"decision page build failed: {type(exc).__name__}")
        return None
    if not page:
        return None
    prev = record.get("decision_page") if isinstance(record.get("decision_page"), dict) else {}
    record["decision_page"] = page
    token = str(record.get("token") or "").strip()
    if token and prev != page:
        qpath = ctx.state_dir / "questions" / f"{token}.json"
        if qpath.exists():
            def _merge_page(current):
                cur_page = current.get("decision_page")
                if (
                    isinstance(cur_page, dict)
                    and cur_page.get("digest") == page.get("digest")
                    and cur_page.get("path") == page.get("path")
                ):
                    return current
                return {**current, "decision_page": page}

            try:
                updated = update_question(qpath, _merge_page)
                if isinstance(updated, dict) and isinstance(updated.get("decision_page"), dict):
                    page = updated["decision_page"]
                    record["decision_page"] = page
            except (OSError, ValueError):
                pass
    return page


def _page_status(page: dict | None) -> str:
    if not isinstance(page, dict):
        return ""
    status = str(page.get("status") or "")
    upload_state = str(page.get("upload_state") or "")
    raw = status if (status and status != "idle") else (upload_state or status)
    if raw == "done":
        return "ready"
    return raw


def _upload_exception_is_definite_reject(exc: Exception, failure) -> bool:
    """Rule 1: only a verified pre-send/server rejection is retryable ``failed``; any unconfirmed error is ``uncertain``."""
    exc_ambiguous = getattr(exc, "ambiguous", None)
    if exc_ambiguous is True or is_ambiguous_failure(failure):
        return False
    if exc_ambiguous is False:
        return True
    if isinstance(exc, DriveError) and exc.code is not None:
        return True
    if failure is not None and not is_ambiguous_failure(failure):
        return True
    return False


def decision_page_sync_sig(page: dict | None) -> str:
    """Signature of a settled decision page upload state needing card sync; '' while idle or uploading."""
    if not isinstance(page, dict):
        return ""
    digest = str(page.get("digest") or "")
    state = _page_status(page)
    url = str(page.get("url") or "").strip()
    if state not in ("ready", "failed", "uncertain"):
        if url.startswith("https://"):
            state = "ready"
        else:
            return ""
    return f"{digest}:{state}:{url}"


def _decision_card_targets(record: dict) -> list[str]:
    targets = []
    if record.get("question_message_id") and record.get("card_id"):
        targets.append("standalone")
    if record.get("mirror_message_id"):
        targets.append("mirror")
    if not record.get("question_message_id") and record.get("card_id"):
        targets.append("task")
    return targets


def sync_decision_page_display(ctx, questions, token: str) -> list[str]:
    """Idempotently sync the independent decision-page link element on shown pending cards across processes.

    Uses a short cross-process atomic claim under the ``question`` file lock (Rule 1), executes CardKit
    element PUTs outside all record locks, then settles ``synced_targets`` under the short record lock.
    """
    if questions is None or not token:
        return []
    shutdown = getattr(getattr(questions, "runtime", None), "shutdown", None)
    if shutdown is not None and shutdown.is_set():
        return []
    display = getattr(questions, "display", None)
    patcher = getattr(display, "paint_decision_page", None)
    if not callable(patcher):
        return []
    qpath = ctx.state_dir / "questions" / f"{token}.json"
    if not qpath.exists():
        return []
    now = time.time()
    claimed: dict = {"targets": [], "record": None, "digest": "", "sig": ""}

    def claim_targets(current):
        if not isinstance(current, dict) or current.get("status") != "pending" or current.get("display_pending"):
            return current
        cur_page = current.get("decision_page")
        if not isinstance(cur_page, dict):
            return current
        sig = decision_page_sync_sig(cur_page)
        if not sig:
            return current
        digest = str(cur_page.get("digest") or "")
        synced = cur_page.get("synced_targets") if isinstance(cur_page.get("synced_targets"), dict) else {}
        syncing = cur_page.get("syncing_targets") if isinstance(cur_page.get("syncing_targets"), dict) else {}
        available = _decision_card_targets(current)
        next_syncing = {
            k: v for k, v in syncing.items()
            if isinstance(v, dict) and now - float(v.get("at") or 0) < SYNC_CLAIM_TTL
        }
        to_claim = []
        for target in available:
            if synced.get(target) == sig:
                continue
            active = next_syncing.get(target)
            if isinstance(active, dict) and active.get("sig") == sig:
                continue
            to_claim.append(target)
            next_syncing[target] = {"sig": sig, "at": now}
        if not to_claim:
            return current
        next_page = {**cur_page, "syncing_targets": next_syncing}
        next_record = {**current, "decision_page": next_page}
        claimed.update(targets=to_claim, record=next_record, digest=digest, sig=sig)
        return next_record

    try:
        update_question(qpath, claim_targets)
    except (OSError, ValueError):
        return []

    pending_targets = claimed["targets"]
    if not pending_targets or not isinstance(claimed["record"], dict):
        return []

    digest = claimed["digest"]
    sig = claimed["sig"]
    done_targets: list[str] = []
    try:
        done_targets = list(patcher(ctx, claimed["record"], targets=pending_targets) or [])
    finally:
        done_set = set(done_targets)

        def settle_targets(current):
            cur_page = current.get("decision_page")
            if not isinstance(cur_page, dict) or cur_page.get("digest") != digest:
                return current
            prev_syncing = cur_page.get("syncing_targets") if isinstance(cur_page.get("syncing_targets"), dict) else {}
            next_syncing = {
                k: v for k, v in prev_syncing.items()
                if not (k in pending_targets and isinstance(v, dict) and v.get("sig") == sig)
            }
            prev_synced = cur_page.get("synced_targets") if isinstance(cur_page.get("synced_targets"), dict) else {}
            next_synced = dict(prev_synced)
            if done_set and decision_page_sync_sig(cur_page) == sig:
                for target in done_set:
                    next_synced[target] = sig
            return {**current, "decision_page": {**cur_page, "synced_targets": next_synced, "syncing_targets": next_syncing}}

        try:
            update_question(qpath, settle_targets)
        except (OSError, ValueError):
            pass
    return done_targets


def upload_decision_page(ctx, artifacts, questions, token: str, expected_digest: str = "") -> str:
    """Upload one question's decision background HTML to Drive (outside record locks) and sync card link.

    Strictly follows Rule 1: distinguishes definite pre-send/server rejection (``failed``), confirmed upload
    (``ready``), and unconfirmed/ambiguous outcome (``uncertain``). Never auto-resends the same digest once
    ``uncertain`` or ``ready``, and deduplicates in-flight uploads across processes by digest.
    """
    if not artifacts or not artifact_upload() or not token:
        return ""
    shutdown = getattr(getattr(artifacts, "runtime", None), "shutdown", None)
    if shutdown is not None and shutdown.is_set():
        return ""
    qpath = ctx.state_dir / "questions" / f"{token}.json"
    if not qpath.exists():
        return ""
    now = time.time()
    claim = {"action": "skip", "digest": "", "path": "", "name": "", "url": ""}

    def claim_upload(current):
        if current.get("status") != "pending":
            return current
        cur_page = current.get("decision_page")
        if not isinstance(cur_page, dict):
            return current
        digest = str(cur_page.get("digest") or "")
        if expected_digest and digest != expected_digest:
            return current
        cur_status = _page_status(cur_page)
        existing_url = str(cur_page.get("url") or "").strip()
        if existing_url.startswith("https://") and cur_status == "ready":
            claim.update(action="already_ready", digest=digest, url=existing_url)
            return current
        if cur_status == "uncertain" and (not cur_page.get("upload_digest") or cur_page.get("upload_digest") == digest):
            claim.update(action="uncertain", digest=digest)
            return current
        if cur_status == "uploading" and (not cur_page.get("upload_digest") or cur_page.get("upload_digest") == digest):
            if now - float(cur_page.get("upload_started_at") or 0) < UPLOAD_CLAIM_TTL:
                claim.update(action="in_flight", digest=digest)
                return current
            # Rule 1: an expired in-flight upload (e.g., process crashed or shut down mid-upload)
            # may already have landed on Drive — never auto-resend the same digest; settle to uncertain.
            claim.update(action="uncertain", digest=digest)
            return {
                **current,
                "decision_page": {
                    **cur_page,
                    "uploading": False,
                    "status": "uncertain",
                    "upload_state": "uncertain",
                    "upload_digest": digest,
                },
            }
        claim.update(
            action="upload",
            digest=digest,
            path=str(cur_page.get("path") or ""),
            name=str(cur_page.get("name") or ""),
        )
        return {
            **current,
            "decision_page": {
                **cur_page,
                "uploading": True,
                "status": "uploading",
                "upload_state": "uploading",
                "upload_digest": digest,
                "upload_started_at": now,
            },
        }

    try:
        update_question(qpath, claim_upload)
    except (OSError, ValueError):
        return ""

    if claim["action"] == "already_ready":
        sync_decision_page_display(ctx, questions, token)
        return claim["url"]
    if claim["action"] == "uncertain":
        sync_decision_page_display(ctx, questions, token)
        return ""
    if claim["action"] != "upload":
        return ""

    digest = claim["digest"]
    source = Path(claim["path"])
    name = claim["name"] or source.name
    url = ""
    outcome = "failed"
    if source.is_file():
        io_started = False
        set_failure(None)
        try:
            with private_folder(ctx.state_dir, "one-min-upload") as stage:
                staged = stage / name
                shutil.copy2(source, staged)
                io_started = True
                data = artifacts.in_day_folder(
                    ctx,
                    lambda folder: drive_upload(ctx.profile, staged, folder, log=artifacts.runtime.log),
                )
            token_val = data.get("file_token") if isinstance(data, dict) else ""
            raw_url = data.get("url") if isinstance(data, dict) else ""
            url = str(raw_url or (drive_link("file", token_val, *artifacts.space_links(ctx)) if token_val else "") or "")
            outcome = "ready" if url.startswith("https://") else "uncertain"
        except Exception as exc:  # noqa: BLE001 - best-effort async upload; local/web preview still works
            artifacts.runtime.log(f"decision page upload failed token={token[:8]}: {type(exc).__name__}")
            url = ""
            if not io_started:
                outcome = "failed"
            else:
                outcome = "failed" if _upload_exception_is_definite_reject(exc, last_failure()) else "uncertain"

    succeeded = outcome == "ready"
    # Rule 1: never drop an already-sent uncertain or ready outcome during shutdown; only definite
    # pre-send/server rejections (outcome == "failed") may skip disk write when shutting down.
    if outcome == "failed" and shutdown is not None and shutdown.is_set():
        return ""
    settled = False

    def settle_upload(current):
        nonlocal settled
        cur_page = current.get("decision_page")
        if not isinstance(cur_page, dict) or cur_page.get("digest") != digest:
            return current  # Stale upload result for a superseded digest: discard.
        if str(cur_page.get("url") or "").startswith("https://") and _page_status(cur_page) == "ready":
            settled = True
            return current
        settled = True
        if succeeded:
            return {
                **current,
                "decision_page": {
                    **cur_page,
                    "url": url,
                    "uploading": False,
                    "status": "ready",
                    "upload_state": "ready",
                    "upload_digest": digest,
                },
            }
        return {
            **current,
            "decision_page": {
                **cur_page,
                "uploading": False,
                "status": outcome,
                "upload_state": outcome,
                "upload_digest": digest,
            },
        }

    try:
        update_question(qpath, settle_upload)
    except (OSError, ValueError):
        return url if succeeded else ""

    if settled and not (shutdown is not None and shutdown.is_set()):
        sync_decision_page_display(ctx, questions, token)
    return url if succeeded else ""


def schedule_decision_page_upload(ctx, artifacts, questions, record: dict) -> bool:
    """Start a one-shot background upload (existing background.UPLOAD) for ``record``'s decision page."""
    if not artifacts or not artifact_upload() or not isinstance(record, dict):
        return False
    shutdown = getattr(getattr(artifacts, "runtime", None), "shutdown", None)
    if shutdown is not None and shutdown.is_set():
        return False
    token = str(record.get("token") or "").strip()
    page = record.get("decision_page") if isinstance(record.get("decision_page"), dict) else {}
    if token:
        disk = read_object(ctx.state_dir / "questions" / f"{token}.json")
        if isinstance(disk, dict) and isinstance(disk.get("decision_page"), dict):
            page = disk["decision_page"]
            if disk.get("status") != "pending":
                return False
    digest = str(page.get("digest") or "")
    status = _page_status(page)
    if not token or not page.get("path") or str(page.get("url") or "").startswith("https://"):
        return False
    if status in ("ready", "uncertain") and (not page.get("upload_digest") or page.get("upload_digest") == digest):
        return False
    if status == "uploading" and (not page.get("upload_digest") or page.get("upload_digest") == digest):
        if time.time() - float(page.get("upload_started_at") or 0) < UPLOAD_CLAIM_TTL:
            return False
        # Rule 1: expired uploading claim may already have landed on Drive — settle to uncertain, never re-upload.
        qpath = ctx.state_dir / "questions" / f"{token}.json"
        if qpath.exists():
            now = time.time()

            def _expire_to_uncertain(current):
                cur_page = current.get("decision_page")
                if not isinstance(cur_page, dict) or cur_page.get("digest") != digest:
                    return current
                if _page_status(cur_page) != "uploading":
                    return current
                if cur_page.get("upload_digest") and cur_page.get("upload_digest") != digest:
                    return current
                if now - float(cur_page.get("upload_started_at") or 0) < UPLOAD_CLAIM_TTL:
                    return current
                return {
                    **current,
                    "decision_page": {
                        **cur_page,
                        "uploading": False,
                        "status": "uncertain",
                        "upload_state": "uncertain",
                        "upload_digest": digest,
                    },
                }

            try:
                update_question(qpath, _expire_to_uncertain)
            except (OSError, ValueError):
                pass
            sync_decision_page_display(ctx, questions, token)
        return False
    try:
        starter = getattr(artifacts, "in_background", None)
        if callable(starter):
            starter(upload_decision_page, ctx, artifacts, questions, token, digest)
        else:
            background.start(background.UPLOAD, upload_decision_page, ctx, artifacts, questions, token, digest)
        return True
    except RuntimeError:
        return False


def may_need_delivery_page(record: dict) -> bool:
    """Fast local pre-check so pure chat/Q&A turns do not spawn a background worker for delivery review pages."""
    if not isinstance(record, dict) or record.get("status") not in {"done", "continued", "waiting_user"}:
        return False
    diff_json = str(record.get("diff_json_path") or "").strip()
    if diff_json and Path(diff_json).is_file():
        return True
    cp_path = str(record.get("checkpoint_path") or "").strip()
    if not cp_path:
        return False
    cp = read_checkpoint(Path(cp_path))
    return bool(cp.get("delivery") or cp.get("acceptance"))


def delivery_page_path(state_dir: Path, record: dict) -> Path:
    """Path for a finished job's 1-minute delivery review HTML page (exempt from .local-state denylist)."""
    cp_path = str(record.get("checkpoint_path") or "").strip()
    job_id = safe_slug(str(record.get("job_id") or "turn"), "turn")[:24]
    if cp_path:
        try:
            parent = Path(cp_path).resolve().parent / "artifacts"
            return parent / f"delivery-review-{job_id}.html"
        except (OSError, RuntimeError):
            pass
    key_slug = safe_slug(str(record.get("key") or job_id), "delivery")[:32]
    return Path(state_dir) / PAGES_DIR / f"delivery-{key_slug}.html"


def _collect_delivery_images(record: dict, cp: dict) -> list[dict]:
    found = []
    seen = set()

    def add(path_str: str, note: str = "", role: str = "") -> None:
        raw = str(path_str or "").strip()
        if not raw or raw in seen:
            return
        if Path(raw).suffix.lower() not in _IMAGE_SUFFIXES:
            return
        seen.add(raw)
        found.append({"path": raw, "note": str(note or ""), "role": str(role or "")})

    for item in record.get("shown_image_files") or ():
        if isinstance(item, dict):
            add(item.get("path"), item.get("note"), item.get("role"))
    for item in cp.get("show_images") or ():
        if isinstance(item, dict):
            add(item.get("path"), item.get("note"), item.get("role"))
    for raw in cp.get("artifacts") or ():
        if isinstance(raw, str):
            add(raw)
    return found


def _read_diff_data(record: dict) -> tuple[dict, str]:
    diff_data = {}
    diff_json = str(record.get("diff_json_path") or "").strip()
    if diff_json:
        loaded = read_object(Path(diff_json))
        if isinstance(loaded, dict):
            diff_data = loaded
    diff_excerpt = ""
    diff_md = str(record.get("diff_artifact_path") or "").strip()
    if diff_md:
        try:
            p = Path(diff_md)
            if p.is_file():
                diff_excerpt = p.read_text(encoding="utf-8", errors="replace")[:MAX_DIFF_EXCERPT_CHARS]
        except OSError:
            diff_excerpt = ""
    return diff_data, diff_excerpt


def prepare_delivery_page(state_dir: Path, record: dict) -> dict | None:
    """Build and persist the 1-minute delivery review HTML page when ``record`` has substantive code/UI changes."""
    if not isinstance(record, dict) or not record.get("key"):
        return None
    cp = read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else {}
    diff_data, diff_excerpt = _read_diff_data(record)
    images = _collect_delivery_images(record, cp)
    should, category = is_substantive_delivery(record, cp, diff_data=diff_data, images=images)
    if not should:
        return None

    topic_id = str(record.get("topic_id") or "")
    label, title, project_name = _topic_meta(state_dir, topic_id)
    try:
        trace_data = load_trace(state_dir, record)
    except Exception:  # noqa: BLE001 - trace is optional enrichment
        trace_data = None
    topic_criteria = criteria.read(state_dir, topic_id) if topic_id else []
    cp_criteria = cp.get("criteria") if isinstance(cp.get("criteria"), list) else None
    criteria_items = cp_criteria if cp_criteria else [{"item": c, "state": "没查", "evidence": ""} for c in topic_criteria]

    absent = []
    delivery = checkpoint_delivery(cp)
    commits = delivery_commits(delivery)
    if commits and record.get("workdir") and not record.get("device"):
        absent = missing_commits(record["workdir"], commits) or []

    brief = build_delivery_brief(
        record,
        cp,
        topic_label=label,
        topic_title=title,
        project_name=project_name,
        diff_data=diff_data,
        diff_excerpt=diff_excerpt,
        trace_data=trace_data,
        criteria_items=criteria_items,
        absent_commits=absent,
        images=images,
        category=category,
    )
    html_text = render_delivery_page(brief)
    path = delivery_page_path(state_dir, record)
    write_private_text(path, html_text)
    tag = label or f"job-{record.get('job_id', '')}"
    display_name = _safe_filename(f"1分钟交付核对-{tag}-#{record.get('job_id', '')}")
    web_url = ""
    try:
        if topic_id:
            web_url = web_sync.topic_url(topic_id)
    except Exception:  # noqa: BLE001
        web_url = ""
    page = {
        "kind": DELIVERY_KIND,
        "category": category,
        "name": display_name,
        "path": str(path),
        "size": len(html_text.encode("utf-8")),
        "url": "",
        **({"web_url": web_url} if web_url else {}),
    }
    record["delivery_page_path"] = str(path)
    record["delivery_page"] = page
    try:
        upsert_job_record(
            state_dir,
            record["key"],
            delivery_page_path=str(path),
            delivery_page=page,
        )
    except (OSError, ValueError):
        pass
    return page


def sync_delivery_page_url(state_dir: Path, record: dict, ledger: dict | None) -> dict | None:
    """Update ``record['delivery_page']['url']`` from the Drive upload ``ledger`` when available."""
    page = record.get("delivery_page") if isinstance(record.get("delivery_page"), dict) else None
    raw_path = str(record.get("delivery_page_path") or (page or {}).get("path") or "")
    if not page or not raw_path:
        return page
    files = (ledger or {}).get("files") if isinstance((ledger or {}).get("files"), dict) else {}
    up = files.get(artifact_key(raw_path))
    url = ""
    if isinstance(up, dict):
        url = str(up.get("url") or (ledger or {}).get("folder_url") or "")
    if url.startswith("https://") and page.get("url") != url:
        page = {**page, "url": url}
        record["delivery_page"] = page
        try:
            upsert_job_record(state_dir, record["key"], delivery_page=page)
        except (OSError, ValueError):
            pass
    return page


def publish_review_page_to_answer_cards(ctx, record: dict, artifacts, ledger: dict | None = None) -> int:
    """Patch a standalone 1-minute delivery review link onto answer cards that did not already hold an 产物 panel."""
    page = sync_delivery_page_url(ctx.state_dir, record, ledger)
    if not page:
        return 0
    if answer_cards.holds_files(ctx.state_dir, record["key"]):
        return 0
    element = review_page_element(page)
    if element is None:
        return 0
    return answer_cards.put_review_page(
        ctx.state_dir,
        ctx.profile,
        artifacts.messenger,
        record["key"],
        element,
        artifacts.runtime.log,
        answer_message_id=str(record.get("answer_message_id") or ""),
    )
