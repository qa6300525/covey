"""User-mode Feishu cloud document wrapper via ``lark-cli --as user``.

Automatically probes a ready local ``lark-cli`` user profile in order:
``COVEY_PROXY_PROFILE`` -> default profile -> Bridge profile (never comparing ``open_id``
across different ``app_id``s, and never reading credential files directly).

All Markdown writes escape XML-like tags outside code blocks/inline code and pass bodies
through ``--content -`` on stdin to avoid shell/path limits. Overwrite safety checks fetch
the full DocxXML structure plus unresolved comments before allowing a full overwrite.
"""
from __future__ import annotations

import dataclasses
import os
import pwd
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from covey.core import env as cenv, notes
from covey.core.text import safe_text
from covey.feishu.transport import cli_result, lark_argv

FEISHU_LOGIN_HINT = "lark-cli auth login --domain docs,drive,wiki"
BOT_IMPORT_SCOPE_HINT = (
    "机器人应用缺少 docs:document:import 权限，无法导出机器人副本；"
    f"请在飞书开放平台为机器人补充该权限，或直接在本机运行 `{FEISHU_LOGIN_HINT}` 使用个人用户态创建文档"
)
REQUIRED_USER_SCOPES = (
    "docx:document:create",
    "docx:document:readonly",
    "docx:document:write_only",
)
PROBE_TTL_SECONDS = 60.0
# The 精读 body one ack carries at most (the page takes 2 MiB of JSON a result, web ACK_DATA_MAX_BYTES; Chinese escapes
# grow in JSON): a longer doc is cut there, with VIEW_CUT_NOTE at its end.
VIEW_MAX_BYTES = 1_000_000
VIEW_CUT_NOTE = "\n\n……（文档太长，这里只显示前一部分，完整内容请在飞书里看）"
COMMENT_PAGES = 5  # drive +list-comments pages read for one list, 100 cards a page; more than that is said (``truncated``).
COMMENT_TEXT_MAX = 2000  # Characters of one comment or reply kept, an ellipsis after a cut.
# A doc's link is on a subdomain of Feishu's or Lark's own domains; a tenant's own domain counts only when lark-cli gives it back
# for the same document (inspect_doc). The web server (web/server/modules/workbench/workbench.notes.ts feishuDocUrlOf) keeps the
# same rule with these domains alone: the page embeds the link in a frame.
FEISHU_DOC_HOSTS = ("feishu.cn", "larksuite.com", "larkoffice.com")  # privacy: allow 飞书公开的文档域名，不是内部名
BAD_DOC_URL = "请输入合法的飞书文档（/docx/）或知识库（/wiki/）链接"
OTHER_HOST = "只能绑定飞书（feishu.cn、larksuite.com、larkoffice.com）上的文档链接"  # privacy: allow 飞书公开的文档域名，不是内部名
_URL_NOISE_RE = re.compile(r"[\s\x00-\x1f\x7f\u0085\u2028\u2029\\]")
_AUTHORITY_RE = re.compile(r"https://([A-Za-z0-9.-]+)(?::(\d{1,5}))?(?=[/?#]|$)", re.IGNORECASE)
_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
_IP_LABEL_RE = re.compile(r"0x[0-9a-f]*|[0-9]+")  # A last label a browser reads as an IPv4 address.
_DOT_SEGMENT_RE = re.compile(r"(?:^|/)(?:\.|%2e){1,2}(?:/|$)", re.IGNORECASE)
_DOC_PATH_RE = re.compile(r"/(docx|wiki)/([A-Za-z0-9_-]{8,128})(?:/.*)?")

_CODE_XML_RE = re.compile(r"<(?:codeblock|code|pre)\b[^>]*>.*?</(?:codeblock|code|pre)>", re.IGNORECASE | re.DOTALL)
_COMMENT_XML_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_OPEN_TAG_RE = re.compile(r"<([A-Za-z][A-Za-z0-9_-]*)(?:\s|/|>)")
_RICH_TAG_MAP = {
    "img": "image",
    "image": "image",
    "whiteboard": "whiteboard",
    "callout": "callout",
    "bitable": "bitable",
    "sheet": "sheet",
    "synced_reference": "synced_reference",
    "synced_source": "synced_reference",
    "mindnote": "mindnote",
    "diagram": "diagram",
    "file": "file",
    "iframe": "iframe",
    "grid": "grid",
    "okr": "okr",
    "isv": "isv",
    "chat_card": "chat_card",
    "add_ons": "add_ons",
    "wiki_catalog": "wiki_catalog",
}

_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[str, str, str, str, str], tuple[float, UserDocsProfile]] = {}


class DocsError(ValueError):
    """Structured failure from a ``lark-cli docs/drive --as user`` call."""

    def __init__(
        self,
        text: str,
        *,
        code: int | None = None,
        detail: str = "",
        log_id: str = "",
        missing_scopes: tuple[str, ...] = (),
        uncertain: bool = False,
    ) -> None:
        super().__init__(text)
        self.code = code
        self.detail = detail
        self.log_id = log_id
        self.missing_scopes = missing_scopes
        self.uncertain = uncertain


@dataclasses.dataclass(frozen=True)
class UserDocsProfile:
    """Result of probing local ``lark-cli`` user-mode readiness for Feishu docs."""

    ready: bool
    profile: str = ""
    app_id: str = ""
    hint: str = ""
    reason: str = ""


@dataclasses.dataclass(frozen=True)
class OverwriteSafety:
    """Pre-overwrite check result from DocxXML structure + unresolved comments inspection."""

    safe: bool
    revision_id: int | None = None
    comment_count: int = 0
    rich_blocks: tuple[str, ...] = ()
    conflict_kind: str = ""
    message: str = ""
    remote_content: str = ""


def clear_probe_cache() -> None:
    """Reset the in-memory 60-second profile probe cache."""
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def _lark_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess env ensuring ``HOME`` reaches the real user's ``.lark-cli`` directory."""
    merged = dict(os.environ if env is None else env)
    cur_home = merged.get("HOME", "")
    if not cur_home or not (Path(cur_home) / ".lark-cli").exists():
        try:
            real_home = pwd.getpwuid(os.getuid()).pw_dir
            if real_home and (Path(real_home) / ".lark-cli").exists():
                merged["HOME"] = real_home
        except (KeyError, OSError):
            pass
    return merged


def _pick_str(mapping: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(mapping, dict):
        return ""
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _pick_int(mapping: Any, keys: tuple[str, ...]) -> int | None:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, bool) or val is None:
            continue
        if isinstance(val, int) and val >= 0:
            return val
        if isinstance(val, str) and val.strip().isdigit():
            return int(val.strip())
    return None


def _parse_scopes(raw: Any) -> set[str]:
    if isinstance(raw, str):
        return {part.strip() for part in re.split(r"[\s,]+", raw) if part.strip()}
    if isinstance(raw, (list, tuple, set)):
        return {str(part).strip() for part in raw if isinstance(part, str) and part.strip()}
    return set()


def _docs_error(payload: dict[str, Any] | None, category: str) -> DocsError:
    raw_error = (payload or {}).get("error")
    error = raw_error if isinstance(raw_error, dict) else {}
    raw_code = error.get("code")
    try:
        code = int(raw_code) if raw_code is not None and not isinstance(raw_code, bool) else None
    except (TypeError, ValueError):
        code = None
    detail = safe_text(str(error.get("message") or ""), 200)
    log_id = safe_text(str(error.get("log_id") or ""), 80)
    raw_missing = error.get("missing_scopes")
    missing = tuple(str(item).strip() for item in raw_missing if str(item).strip()) if isinstance(raw_missing, list) else ()
    subtype = str(error.get("subtype") or "")

    if subtype == "app_scope_not_applied" and missing:
        text = f"飞书文档权限未开通（{', '.join(missing)}），请先执行 `{FEISHU_LOGIN_HINT}`"
    elif category == "authentication":
        text = f"本机飞书用户态登录已失效或未授权，请先执行 `{FEISHU_LOGIN_HINT}`"
    elif code is not None:
        text = f"飞书文档接口调用失败（错误码 {code}" + (f"：{detail}" if detail else "") + "）"
    else:
        text = f"飞书文档接口调用失败（{category}）"
    return DocsError(text, code=code, detail=detail, log_id=log_id, missing_scopes=missing)


def _run_user_cli(
    profile: str,
    args: tuple[str, ...],
    *,
    timeout: int = 90,
    stdin_text: str | None = None,
    log: Any = None,
    env: dict[str, str] | None = None,
    mutating: bool = False,
) -> dict[str, Any]:
    argv = lark_argv(profile or None, *args)
    try:
        payload, failure = cli_result(
            argv,
            timeout=timeout,
            runner=subprocess.run,
            input=stdin_text,
            env=_lark_env(env),
        )
    except subprocess.TimeoutExpired as exc:
        if log is not None:
            log(f"feishu docs call timed out op={' '.join(args[:2])} timeout={timeout}s mutating={mutating}")
        if mutating:
            raise DocsError(
                "飞书文档写入超时，远端可能已生效（结果不确定）；请先打开飞书文档确认，避免重复操作",
                uncertain=True,
            ) from exc
        raise DocsError("飞书文档请求超时，请稍后重试") from exc
    except OSError as exc:
        if log is not None:
            log(f"feishu docs call failed to start op={' '.join(args[:2])} error={type(exc).__name__}")
        raise DocsError("本机未能启动 lark-cli，请确认已安装并可执行") from exc

    if failure is not None:
        exc = _docs_error(payload, failure.category)
        if log is not None:
            log(
                f"feishu docs call failed op={' '.join(args[:2])} code={exc.code if exc.code is not None else '-'} "
                f"category={failure.category} msg={exc.detail or '-'} log_id={exc.log_id or '-'}"
            )
        raise exc
    if not isinstance(payload, dict):
        raise DocsError("飞书文档接口返回格式异常，请稍后重试")
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _inspect_status_payload(
    payload: dict[str, Any],
    profile: str,
    bot_app_id: str,
    owner_open_id: str,
) -> tuple[UserDocsProfile | None, str]:
    identities = payload.get("identities")
    user = identities.get("user") if isinstance(identities, dict) else None
    if not isinstance(user, dict):
        return None, "尚未登录飞书用户态"
    if str(user.get("status") or "").strip().lower() != "ready":
        return None, "飞书用户态登录未就绪"

    scopes = _parse_scopes(user.get("scope"))
    missing = [scope for scope in REQUIRED_USER_SCOPES if scope not in scopes]
    if missing:
        return None, f"飞书用户态缺少文档权限（{', '.join(missing)}）"

    app_id = _pick_str(payload, ("appId", "app_id"))
    user_open_id = _pick_str(user, ("openId", "open_id"))
    # Feishu open_id is app-scoped: only compare when both identities belong to the same app_id.
    if bot_app_id and owner_open_id and app_id and app_id == bot_app_id and user_open_id and user_open_id != owner_open_id:
        return None, "当前 lark-cli 登录账号与机器人使用者不一致"

    return UserDocsProfile(ready=True, profile=profile, app_id=app_id), ""


def probe_user_docs_profile(
    env: dict[str, str] | None = None,
    *,
    bridge_profile: str = "",
    bot_app_id: str = "",
    owner_open_id: str = "",
    force: bool = False,
    now: float | None = None,
) -> UserDocsProfile:
    """Auto-probe a ready local ``lark-cli --as user`` profile with a 60-second in-memory TTL cache."""
    run_env = _lark_env(env)
    proxy_profile = str(cenv.get("COVEY_PROXY_PROFILE", "", run_env) or "").strip()
    clean_bridge = str(bridge_profile or "").strip()
    clean_app = str(bot_app_id or "").strip()
    clean_owner = str(owner_open_id or "").strip()
    cache_key = (proxy_profile, clean_bridge, clean_app, clean_owner, run_env.get("HOME", ""))
    ts = time.monotonic() if now is None else float(now)

    if not force:
        with _PROBE_LOCK:
            cached = _PROBE_CACHE.get(cache_key)
            if cached is not None and ts - cached[0] < PROBE_TTL_SECONDS:
                return cached[1]

    candidates: list[str] = []
    for cand in (proxy_profile, "", clean_bridge):
        if cand not in candidates:
            candidates.append(cand)

    best_reason = "本机尚未登录飞书用户态"
    found = UserDocsProfile(ready=False, hint=FEISHU_LOGIN_HINT, reason=best_reason)

    for candidate in candidates:
        argv = lark_argv(candidate or None, "auth", "status", "--json")
        try:
            payload, failure = cli_result(argv, timeout=15, runner=subprocess.run, env=run_env)
        except (OSError, subprocess.TimeoutExpired):
            best_reason = "本机调用 lark-cli 检查登录态失败"
            continue
        if failure is not None or not isinstance(payload, dict):
            continue
        ok_profile, reason = _inspect_status_payload(payload, candidate, clean_app, clean_owner)
        if ok_profile is not None:
            found = ok_profile
            break
        if reason:
            best_reason = reason

    if not found.ready:
        found = UserDocsProfile(ready=False, hint=FEISHU_LOGIN_HINT, reason=best_reason)

    with _PROBE_LOCK:
        _PROBE_CACHE[cache_key] = (ts, found)
    return found


def _clean_doc_title(title: str) -> str:
    compact = " ".join(str(title or "").split())
    if len(compact) > notes.TITLE_MAX_CHARS:
        return compact[: notes.TITLE_MAX_CHARS - 1] + "…"
    return compact or "Covey 精读笔记"


def _doc_envelope(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    nested = data.get("document")
    return data, (nested if isinstance(nested, dict) else {})


def create_doc(
    profile: str,
    title: str,
    markdown: str,
    *,
    parent_token: str = "",
    source_title: str = "",
    source_url: str = "",
    timeout: int = 90,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Create a Feishu cloud document as the local user via ``lark-cli docs +create --content -``."""
    clean_title = _clean_doc_title(title)
    header_parts: list[str] = []
    clean_src_title = " ".join(str(source_title or "").split())
    clean_src_url = str(source_url or "").strip()
    if clean_src_title:
        header_parts.append(clean_src_title)
    if clean_src_url.startswith(("https://", "http://")):
        header_parts.append(f"[在 Covey 工作台打开]({clean_src_url})")
    header = f"> 来源：{' · '.join(header_parts)}\n\n" if header_parts else ""
    escaped = notes.escape_feishu_markdown(str(markdown or ""))
    body = (header + escaped) if (header or escaped.strip()) else "\n"

    args: list[str] = ["docs", "+create", "--as", "user", "--doc-format", "markdown", "--title", clean_title]
    clean_parent = str(parent_token or "").strip()
    if clean_parent:
        args.extend(["--parent-token", clean_parent])
    else:
        args.extend(["--parent-position", "my_library"])
    args.extend(["--content", "-"])

    data = _run_user_cli(profile, tuple(args), timeout=timeout, stdin_text=body, log=log, env=env, mutating=True)
    top, doc_obj = _doc_envelope(data)
    token = _pick_str(top, ("document_id", "doc_id", "token")) or _pick_str(doc_obj, ("document_id", "doc_id", "token"))
    url = _pick_str(top, ("url", "doc_url")) or _pick_str(doc_obj, ("url", "doc_url"))
    if not token or not url:
        raise DocsError("飞书文档创建成功但未返回文档链接或编号，请稍后重试")
    try:
        doc_url_shape(url)  # The tenant's own host is taken here: lark-cli made the doc there.
    except ValueError:
        raise DocsError("飞书文档创建成功但返回的链接不像文档链接，请在飞书里打开后用“关联已有文档”绑定") from None
    returned_title = _pick_str(top, ("title",)) or _pick_str(doc_obj, ("title",)) or clean_title
    revision_id = _pick_int(top, ("revision_id",))
    if revision_id is None:
        revision_id = _pick_int(doc_obj, ("revision_id",))
    out: dict[str, Any] = {
        "url": url,
        "token": token,
        "doc_type": "docx",
        "title": returned_title,
        "mode": "user",
    }
    if revision_id is not None:
        out["revision_id"] = revision_id
    return out


def doc_url_shape(doc_url: str) -> tuple[str, str, str]:
    """``(doc_type, token, host)`` of a ``/docx/`` or ``/wiki/`` link as a browser would open it, whatever its host: https on its
    own port, no user part (``a.feishu.cn@evil``), a domain name and never an IP, no ``.``/``..`` segment (``%2e`` too: a browser
    folds ``/docx/<token>/../../x`` to ``/x``), no control character or backslash. ValueError otherwise."""
    clean = str(doc_url or "").strip()
    authority = _AUTHORITY_RE.match(clean)
    if not clean or len(clean) > 1000 or _URL_NOISE_RE.search(clean) or not authority:
        raise ValueError(BAD_DOC_URL)
    try:
        parts = urlsplit(clean)
        port = parts.port
    except ValueError:
        raise ValueError(BAD_DOC_URL) from None
    host = parts.hostname or ""
    matched = _DOC_PATH_RE.fullmatch(parts.path)
    if (parts.scheme != "https" or port not in (None, 443) or not _HOST_RE.fullmatch(host)
            or _IP_LABEL_RE.fullmatch(host.rsplit(".", 1)[-1]) or _DOT_SEGMENT_RE.search(parts.path) or not matched):
        raise ValueError(BAD_DOC_URL)
    return matched.group(1), matched.group(2), host


def feishu_host(host: str, tenant_hosts=()) -> bool:
    """Whether ``host`` (lower case) is a subdomain of FEISHU_DOC_HOSTS or one of ``tenant_hosts``."""
    return host in tenant_hosts or any(host.endswith("." + base) for base in FEISHU_DOC_HOSTS)


def parse_doc_url(doc_url: str, tenant_hosts=()) -> tuple[str, str]:
    """``(doc_type, raw_token)`` of a Feishu ``/docx/`` or ``/wiki/`` link (``doc_url_shape``) on a Feishu host (``feishu_host``)."""
    doc_type, token, host = doc_url_shape(doc_url)
    if not feishu_host(host, tenant_hosts):
        raise ValueError(OTHER_HOST)
    return doc_type, token


def inspect_doc(
    profile: str,
    doc_url: str,
    *,
    timeout: int = 60,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Inspect a ``/docx/`` or ``/wiki/`` URL, unwrap wiki nodes, and verify read access via outline fetch. The link kept is built
    from what lark-cli gave back (its ``url``: the tenant's own host), never the string pasted: a host other than Feishu's own
    domains is taken only when it is that one."""
    url_type, raw_token, pasted_host = doc_url_shape(doc_url)  # lark-cli reads the token alone, never opens the link's host.
    clean_url = str(doc_url).strip()

    inspected = _run_user_cli(
        profile,
        ("drive", "+inspect", "--as", "user", "--url", clean_url, "--format", "json"),
        timeout=timeout,
        log=log,
        env=env,
    )
    returned = _pick_str(inspected, ("url",))
    try:
        canonical = doc_url_shape(returned) if returned else None
    except ValueError:
        canonical = None
        if log is not None:
            log(f"feishu docs inspect gave back a link that is not a doc's ({len(returned)} chars); the pasted host is judged alone")
    host = canonical[2] if canonical else ""
    parse_doc_url(clean_url, (host,) if host else ())
    if canonical and canonical[0] == url_type:
        kept_url = f"https://{host}/{canonical[0]}/{canonical[1]}"
    else:  # A wiki node lark-cli unwrapped to its docx: the wiki link stays, on the host lark-cli named.
        kept_url = f"https://{host or pasted_host}/{url_type}/{raw_token}"
    resolved_type = _pick_str(inspected, ("obj_type", "type", "doc_type")).lower()
    if resolved_type and resolved_type != "docx":
        raise DocsError(f"这个链接对应的内容类型是 {resolved_type}，目前仅支持绑定飞书新版文档（docx）")
    docx_token = _pick_str(inspected, ("obj_token", "token", "document_id", "doc_id")) or (raw_token if url_type == "docx" else "")
    if not docx_token:
        raise DocsError("未能从该链接解析出飞书文档编号，请确认链接有效且你有权访问")

    fetched = _run_user_cli(
        profile,
        ("docs", "+fetch", "--as", "user", "--doc", docx_token, "--scope", "outline"),
        timeout=timeout,
        log=log,
        env=env,
    )
    top, doc_obj = _doc_envelope(fetched)
    title = (
        _pick_str(top, ("title",))
        or _pick_str(doc_obj, ("title",))
        or _pick_str(inspected, ("title", "name"))
        or "未命名飞书文档"
    )
    revision_id = _pick_int(top, ("revision_id",))
    if revision_id is None:
        revision_id = _pick_int(doc_obj, ("revision_id",))

    out: dict[str, Any] = {
        "url": kept_url,
        "token": docx_token,
        "doc_type": url_type,
        "title": title,
        "mode": "user",
    }
    if revision_id is not None:
        out["revision_id"] = revision_id
    return out


def append_doc(
    profile: str,
    doc_token: str,
    markdown: str,
    *,
    revision_id: int | None = None,
    timeout: int = 90,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Safely append Markdown to an existing Feishu doc via ``docs +update --command append``."""
    clean_token = str(doc_token or "").strip()
    if not clean_token:
        raise ValueError("缺少飞书文档编号")
    body = str(markdown or "").strip()
    if not body:
        raise ValueError("没有可追加的新笔记内容")

    args: list[str] = [
        "docs",
        "+update",
        "--as",
        "user",
        "--doc-format",
        "markdown",
        "--doc",
        clean_token,
        "--command",
        "append",
    ]
    if revision_id is not None and revision_id >= 0:
        args.extend(["--revision-id", str(revision_id)])
    args.extend(["--content", "-"])

    escaped = notes.escape_feishu_markdown(body)
    data = _run_user_cli(profile, tuple(args), timeout=timeout, stdin_text=escaped, log=log, env=env, mutating=True)
    top, doc_obj = _doc_envelope(data)
    next_rev = _pick_int(top, ("revision_id",))
    if next_rev is None:
        next_rev = _pick_int(doc_obj, ("revision_id",))
    out: dict[str, Any] = {"token": clean_token}
    if next_rev is not None:
        out["revision_id"] = next_rev
    return out


def _detect_rich_blocks(xml_content: str) -> tuple[str, ...]:
    if not xml_content:
        return ()
    stripped = _COMMENT_XML_RE.sub("", _CODE_XML_RE.sub("", xml_content))
    found: set[str] = set()
    for match in _OPEN_TAG_RE.finditer(stripped):
        canonical = _RICH_TAG_MAP.get(match.group(1).lower())
        if canonical:
            found.add(canonical)
    return tuple(sorted(found))


def _count_reference_comments(fetched: dict[str, Any]) -> int:
    top, doc_obj = _doc_envelope(fetched)
    count = 0
    for container in (top, doc_obj):
        ref_map = container.get("reference_map")
        if not isinstance(ref_map, dict):
            continue
        comments = ref_map.get("comments")
        if isinstance(comments, (dict, list)):
            count = max(count, len(comments))
    return count


def check_overwrite_safety(
    profile: str,
    doc_token: str,
    *,
    expected_revision_id: int | None = None,
    timeout: int = 90,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> OverwriteSafety:
    """Inspect remote revision, unresolved comments, and rich blocks before overwriting a Feishu doc."""
    clean_token = str(doc_token or "").strip()
    if not clean_token:
        raise ValueError("缺少飞书文档编号")

    fetched = _run_user_cli(
        profile,
        ("docs", "+fetch", "--as", "user", "--doc", clean_token, "--doc-format", "xml", "--detail", "full"),
        timeout=timeout,
        log=log,
        env=env,
    )
    comments_resp = _run_user_cli(
        profile,
        (
            "drive",
            "+list-comments",
            "--as",
            "user",
            "--token",
            clean_token,
            "--type",
            "docx",
            "--solved-status",
            "false",
            "--format",
            "json",
        ),
        timeout=timeout,
        log=log,
        env=env,
    )

    top, doc_obj = _doc_envelope(fetched)
    current_rev = _pick_int(top, ("revision_id",))
    if current_rev is None:
        current_rev = _pick_int(doc_obj, ("revision_id",))
    xml_content = _pick_str(top, ("content", "xml")) or _pick_str(doc_obj, ("content", "xml"))
    rich_blocks = _detect_rich_blocks(xml_content)

    raw_items = comments_resp.get("items")
    listed_count = len(raw_items) if isinstance(raw_items, list) else 0
    comment_count = max(listed_count, _count_reference_comments(fetched))

    if comment_count > 0 or rich_blocks:
        parts: list[str] = []
        if comment_count > 0:
            parts.append(f"{comment_count} 条未解决评论")
        if rich_blocks:
            parts.append(f"富文本块（{', '.join(rich_blocks)}）")
        return OverwriteSafety(
            safe=False,
            revision_id=current_rev,
            comment_count=comment_count,
            rich_blocks=rich_blocks,
            conflict_kind="feishu_has_comments_or_rich",
            message=f"飞书文档里包含{'和'.join(parts)}，全量覆盖会清空它们；建议改用安全追加，或确认后再强制覆盖",
            remote_content=xml_content,
        )

    if expected_revision_id is not None and current_rev is not None and current_rev != expected_revision_id:
        return OverwriteSafety(
            safe=False,
            revision_id=current_rev,
            comment_count=0,
            rich_blocks=(),
            conflict_kind="feishu_rev_changed",
            message=f"飞书文档已在别处修改（版本由 {expected_revision_id} 变为 {current_rev}），为防覆盖他人改动已暂停同步",
            remote_content=xml_content,
        )

    return OverwriteSafety(safe=True, revision_id=current_rev, remote_content=xml_content)


def overwrite_doc(
    profile: str,
    doc_token: str,
    markdown: str,
    *,
    revision_id: int | None = None,
    timeout: int = 90,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Overwrite an entire Feishu doc via ``docs +update --command overwrite --content -``."""
    clean_token = str(doc_token or "").strip()
    if not clean_token:
        raise ValueError("缺少飞书文档编号")
    body = str(markdown or "")
    escaped = notes.escape_feishu_markdown(body) if body.strip() else "\n"

    args: list[str] = [
        "docs",
        "+update",
        "--as",
        "user",
        "--doc-format",
        "markdown",
        "--doc",
        clean_token,
        "--command",
        "overwrite",
    ]
    if revision_id is not None and revision_id >= 0:
        args.extend(["--revision-id", str(revision_id)])
    args.extend(["--content", "-"])

    data = _run_user_cli(profile, tuple(args), timeout=timeout, stdin_text=escaped, log=log, env=env, mutating=True)
    top, doc_obj = _doc_envelope(data)
    next_rev = _pick_int(top, ("revision_id",))
    if next_rev is None:
        next_rev = _pick_int(doc_obj, ("revision_id",))
    out: dict[str, Any] = {"token": clean_token}
    if next_rev is not None:
        out["revision_id"] = next_rev
    return out


def fetch_view(
    profile: str,
    doc_token: str,
    *,
    timeout: int = 90,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The latest body of a doc for the page's 精读 view: ``docs +fetch --doc-format im-markdown``, plain Markdown with the
    DocxXML fragments a Markdown renderer cannot draw (callouts, the ``<title>``) turned into Markdown. Reads only.

    Returns ``{markdown, title, revision_id?, truncated}``. im-markdown writes the doc's title as the body's first ``# ``
    line, so that line is the title ('' when the first line is something else); the body keeps it, nothing is dropped.
    A body over ``VIEW_MAX_BYTES`` is cut on a character boundary and ends with ``VIEW_CUT_NOTE``.
    """
    clean_token = str(doc_token or "").strip()
    if not clean_token:
        raise ValueError("缺少飞书文档编号")
    data = _run_user_cli(
        profile,
        ("docs", "+fetch", "--as", "user", "--doc", clean_token, "--doc-format", "im-markdown"),
        timeout=timeout,
        log=log,
        env=env,
    )
    top, doc_obj = _doc_envelope(data)
    markdown = _pick_str(top, ("content",)) or _pick_str(doc_obj, ("content",))
    first = markdown.split("\n", 1)[0]
    title = first[2:].strip() if first.startswith("# ") else ""
    raw = markdown.encode("utf-8")
    truncated = len(raw) > VIEW_MAX_BYTES
    if truncated:
        markdown = raw[:VIEW_MAX_BYTES].decode("utf-8", "ignore").rstrip() + VIEW_CUT_NOTE
    out: dict[str, Any] = {"markdown": markdown, "title": title}
    revision_id = _pick_int(top, ("revision_id",))
    if revision_id is None:
        revision_id = _pick_int(doc_obj, ("revision_id",))
    if revision_id is not None:
        out["revision_id"] = revision_id
    out["truncated"] = truncated
    return out


def _comment_text(reply: dict[str, Any]) -> str:
    """A reply's words from its content elements: text as written, a doc link as its URL, an @ as 「@某人」 (the user's
    open_id belongs to lark-cli's app, so the page could not name it either). Cut to ``COMMENT_TEXT_MAX``."""
    content = reply.get("content")
    elements = content.get("elements") if isinstance(content, dict) else None
    parts: list[str] = []
    for element in elements if isinstance(elements, list) else ():
        kind = element.get("type") if isinstance(element, dict) else ""
        if kind == "text_run":
            parts.append(str((element.get("text_run") or {}).get("text") or ""))
        elif kind == "docs_link":
            parts.append(str((element.get("docs_link") or {}).get("url") or ""))
        elif kind == "person":
            parts.append("@某人")
    text = "".join(parts).strip()
    return text if len(text) <= COMMENT_TEXT_MAX else text[: COMMENT_TEXT_MAX - 1] + "…"


def _comment_card(item: dict[str, Any]) -> dict[str, Any] | None:
    """One comment card as the page lists it; None for one without an id. ``text`` is the first reply (the comment itself,
    as Feishu shows it), ``replies`` the ones after it; ``more_replies`` when Feishu has more than it sent."""
    comment_id = _pick_str(item, ("comment_id",))
    if not comment_id:
        return None
    reply_list = item.get("reply_list")
    raw_replies = reply_list.get("replies") if isinstance(reply_list, dict) else None
    replies = [reply for reply in raw_replies or () if isinstance(reply, dict)]
    card: dict[str, Any] = {
        "comment_id": comment_id,
        "quote": str(item.get("quote") or "").strip(),
        "text": _comment_text(replies[0]) if replies else "",
        "replies": [
            {"reply_id": _pick_str(reply, ("reply_id",)), "text": _comment_text(reply),
             "created_at": _pick_int(reply, ("create_time",)) or 0}
            for reply in replies[1:]
            if _pick_str(reply, ("reply_id",))
        ],
        "created_at": _pick_int(item, ("create_time",)) or 0,
        "updated_at": _pick_int(item, ("update_time",)) or 0,
        "whole": item.get("is_whole") is True,
    }
    if item.get("has_more") is True:
        card["more_replies"] = True
    return card


def list_comments(
    profile: str,
    doc_token: str,
    *,
    timeout: int = 60,
    log: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Every comment card of a docx, unresolved and resolved: ``drive +list-comments --solved-status all``, 100 a page, at
    most ``COMMENT_PAGES`` pages. Reads only. Returns ``{unresolved, resolved, truncated}`` (cards as ``_comment_card``,
    in Feishu's order); ``truncated`` when Feishu still had more after the last page read."""
    clean_token = str(doc_token or "").strip()
    if not clean_token:
        raise ValueError("缺少飞书文档编号")
    cards: list[tuple[bool, dict[str, Any]]] = []  # (resolved, card)
    page_token = ""
    more = False
    for _ in range(COMMENT_PAGES):
        args = ["drive", "+list-comments", "--as", "user", "--token", clean_token, "--type", "docx",
                "--solved-status", "all", "--page-size", "100", "--format", "json"]
        if page_token:
            args.extend(["--page-token", page_token])
        data = _run_user_cli(profile, tuple(args), timeout=timeout, log=log, env=env)
        for item in data.get("items") or ():
            card = _comment_card(item) if isinstance(item, dict) else None
            if card is not None:
                cards.append((item.get("is_solved") is True, card))
        page_token = _pick_str(data, ("page_token",))
        more = data.get("has_more") is True and bool(page_token)
        if not more:
            break
    return {
        "unresolved": [card for solved, card in cards if not solved],
        "resolved": [card for solved, card in cards if solved],
        "truncated": more,
    }
