"""Generate and asynchronously publish 1-minute decision background and delivery review HTML pages."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from covey.app import answer_cards
from covey.cards.answer_card import review_page_element
from covey.core import background, criteria, projects, web_sync
from covey.core.app_manifest import artifact_upload
from covey.core.checkpoint import artifact_key, checkpoint_delivery, delivery_commits, read_checkpoint
from covey.core.diff import missing_commits
from covey.core.jobs import safe_slug, upsert_job_record
from covey.core.locks import resource_lock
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
from covey.feishu.drive import drive_link, drive_upload

PAGES_DIR = "one-min-pages"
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
            try:
                update_question(qpath, lambda current: {**current, "decision_page": page})
            except (OSError, ValueError):
                pass
    return page


def upload_decision_page(ctx, artifacts, questions, token: str) -> str:
    """Upload one question's decision background HTML to Drive (outside record locks) and repaint if still pending."""
    if not artifacts or not artifact_upload() or not token:
        return ""
    qpath = ctx.state_dir / "questions" / f"{token}.json"
    with resource_lock("decision-page-upload", str(qpath)):
        record = read_object(qpath)
        page = record.get("decision_page") if isinstance(record.get("decision_page"), dict) else {}
        if not page:
            return ""
        if str(page.get("url") or "").startswith("https://"):
            return str(page["url"])
        digest = str(page.get("digest") or "")
        revision_before = record.get("revision")

        def _clear_uploading() -> None:
            should_repaint = False

            def clear_flag(current):
                nonlocal should_repaint
                cur_page = current.get("decision_page")
                if not isinstance(cur_page, dict) or cur_page.get("digest") != digest:
                    return current
                if str(cur_page.get("url") or "").startswith("https://") or not cur_page.get("uploading"):
                    return current
                should_repaint = (
                    current.get("status") == "pending"
                    and current.get("revision") == revision_before
                    and not current.get("display_pending")
                )
                return {**current, "decision_page": {**cur_page, "uploading": False}}

            try:
                updated = update_question(qpath, clear_flag)
            except (OSError, ValueError):
                return
            if questions is not None and isinstance(updated, dict) and should_repaint:
                try:
                    questions.paint_question_state(ctx, updated)
                except Exception as exc:  # noqa: BLE001 - local/web preview still works
                    artifacts.runtime.log(f"decision page card repaint failed token={token[:8]}: {type(exc).__name__}")

        source = Path(str(page.get("path") or ""))
        if not source.is_file():
            _clear_uploading()
            return ""
        name = str(page.get("name") or source.name)
        try:
            with private_folder(ctx.state_dir, "one-min-upload") as stage:
                staged = stage / name
                shutil.copy2(source, staged)
                data = artifacts.in_day_folder(
                    ctx,
                    lambda folder: drive_upload(ctx.profile, staged, folder, log=artifacts.runtime.log),
                )
            url = str(data.get("url") or drive_link("file", data["file_token"], *artifacts.space_links(ctx)) or "")
        except Exception as exc:  # noqa: BLE001 - best-effort async upload; local/web preview still works
            artifacts.runtime.log(f"decision page upload failed token={token[:8]}: {type(exc).__name__}")
            _clear_uploading()
            return ""
        if not url.startswith("https://"):
            _clear_uploading()
            return ""

        should_repaint = False

        def apply_url(current):
            nonlocal should_repaint
            cur_page = current.get("decision_page")
            if not isinstance(cur_page, dict) or cur_page.get("digest") != digest:
                return current
            should_repaint = (
                current.get("status") == "pending"
                and current.get("revision") == revision_before
                and not current.get("display_pending")
            )
            return {**current, "decision_page": {**cur_page, "url": url, "uploading": False}}

        try:
            updated = update_question(qpath, apply_url)
        except (OSError, ValueError):
            return url
        if questions is not None and isinstance(updated, dict) and should_repaint:
            try:
                questions.paint_question_state(ctx, updated)
            except Exception as exc:  # noqa: BLE001 - URL is persisted for next render/web sync
                artifacts.runtime.log(f"decision page card repaint failed token={token[:8]}: {type(exc).__name__}")
        return url


def schedule_decision_page_upload(ctx, artifacts, questions, record: dict) -> bool:
    """Start a one-shot background upload (existing background.UPLOAD) for ``record``'s decision page."""
    if not artifacts or not artifact_upload() or not isinstance(record, dict):
        return False
    shutdown = getattr(getattr(artifacts, "runtime", None), "shutdown", None)
    if shutdown is not None and shutdown.is_set():
        return False
    page = record.get("decision_page") if isinstance(record.get("decision_page"), dict) else {}
    token = str(record.get("token") or "").strip()
    if not token or not page.get("path") or str(page.get("url") or "").startswith("https://"):
        return False
    try:
        starter = getattr(artifacts, "in_background", None)
        if callable(starter):
            starter(upload_decision_page, ctx, artifacts, questions, token)
        else:
            background.start(background.UPLOAD, upload_decision_page, ctx, artifacts, questions, token)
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
