"""网页本机/跨机文件预览、HTML安全渲染打包、远端打开与历史消息编辑重发 (app/web_ops.py)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import mimetypes
import platform
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from covey.app import binding, project_loop
from covey.core import (
    cross_paths,
    exec_targets,
    history_storage,
    projects,
    queued_inputs,
    remote_mcp_bridge,
    topic_gist,
    topic_memory,
    topics as core_topics,
    web_sync,
)
from covey.core.butler import is_butler_root
from covey.core.history_storage import append_history
from covey.core.locks import topic_lock
from covey.core.session_state import clear_session_pointer
from covey.core.state import read_object, write_private_text
from covey.core.topics import remember_topic_message, topic_file

try:  # Pillow is optional; when present, large raster images are adaptively compressed to WebP.
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - depends on the host environment
    Image = ImageOps = None

SAY_CHARS = 20000
PREFIX = web_sync.PREFIX

MAX_TEXT_BYTES = 200 * 1024
MAX_INLINE_IMAGE_BYTES = 680 * 1024  # Raw bytes -> ~907 KiB base64, safely under the 1 MiB ack limit.
MAX_IMAGE_SOURCE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_PIXELS = 60_000_000
IMAGE_FULL_SIDE = 2400

MAX_HTML_PLAIN_BYTES = 600 * 1024
MAX_HTML_SOURCE_BYTES = 4 * 1024 * 1024
MAX_ACK_JSON_BYTES = 920 * 1024

MAX_PUSH_OPEN_BYTES = 20 * 1024 * 1024
PUSH_CHUNK_BYTES = 360 * 1024  # ~480 KiB base64, safely below the 700 KiB exec-relay payload cap.
REMOTE_PREVIEW_TIMEOUT = 24.0
REMOTE_OPEN_TIMEOUT = 26.0
REMOTE_PROBE_TIMEOUT = 2.5

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"})
HTML_EXTS = frozenset({".html", ".htm"})
BINARY_EXTS = frozenset({
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".parquet",
    ".db", ".sqlite", ".sqlite3", ".dmg", ".pkg", ".mp4", ".mov", ".mp3", ".wav", ".woff2", ".ttf",
})


def _normalize_raw_path(raw: object) -> str:
    raw_s = str(raw or "").strip()
    if not raw_s or len(raw_s) > 1024 or "\0" in raw_s:
        raise ValueError("文件路径不合法")
    if raw_s.startswith("file://"):
        raw_s = unquote(urlsplit(raw_s).path)
    if not raw_s or len(raw_s) > 1024 or "\0" in raw_s:
        raise ValueError("文件路径不合法")
    return raw_s


def _allowed_local_roots() -> tuple[Path, ...]:
    return (Path.home().resolve(), Path("/tmp").resolve(), Path("/private/tmp").resolve())


def _is_under_allowed_roots(p: Path) -> bool:
    allowed_roots = _allowed_local_roots()
    return any(p == root or root in p.parents for root in allowed_roots)


def resolve_local_path(raw: str, *, for_preview: bool) -> Path:
    raw_s = _normalize_raw_path(raw)
    try:
        p = Path(raw_s).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"无法解析路径：{exc}") from exc
    if not _is_under_allowed_roots(p):
        raise ValueError("仅允许访问用户主目录或临时目录下的文件")
    if not p.exists():
        raise ValueError(f"文件不存在：{p.name}")
    if for_preview and cross_paths.is_sensitive_path(p):
        raise ValueError("出于安全原因，禁止在线预览密钥或凭据类文件（可在本机打开查看）")
    return p


def _try_resolve_local_existing(raw_s: str, table: cross_paths.CrossPathTable) -> tuple[Path | None, bool, str | None]:
    """Try resolving ``raw_s`` directly or via ``table.map_to_local``.

    Skips empty remote placeholder workdirs declared in ``exec_targets.json`` so requests route to the real
    remote host directory instead of listing an empty local placeholder.
    Returns ``(resolved_path, is_in_allowed_roots, mapped_from)``.
    """
    in_local_roots = False
    try:
        direct = Path(raw_s).expanduser().resolve()
        if _is_under_allowed_roots(direct):
            in_local_roots = True
            if direct.exists() and cross_paths.is_remote_placeholder_dir(direct) is None:
                return direct, True, None
    except OSError:
        pass

    mapped = table.map_to_local(raw_s)
    if mapped is not None:
        try:
            resolved_mapped = mapped.expanduser().resolve()
        except OSError:
            resolved_mapped = None
        if (
            resolved_mapped is not None
            and _is_under_allowed_roots(resolved_mapped)
            and resolved_mapped.exists()
            and cross_paths.is_remote_placeholder_dir(resolved_mapped) is None
        ):
            return resolved_mapped, True, raw_s
    return None, in_local_roots, None


def _encode_preview_image(
    raw_bytes: bytes,
    ext: str,
    path_str: str,
) -> tuple[bytes, str, bool, int | None, int | None] | None:
    """Return ``(payload_bytes, mime, compressed, width, height)`` or ``None`` if not inline-previewable."""
    size = len(raw_bytes)
    if ext == ".svg":
        if size <= MAX_INLINE_IMAGE_BYTES:
            return raw_bytes, "image/svg+xml", False, None, None
        return None
    if size <= MAX_INLINE_IMAGE_BYTES and ext != ".bmp":
        mime = mimetypes.guess_type(path_str)[0] or "image/png"
        return raw_bytes, mime, False, None, None
    if size > MAX_IMAGE_SOURCE_BYTES or Image is None or ImageOps is None:
        return None

    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            w0, h0 = src.size
            if w0 <= 0 or h0 <= 0 or (w0 * h0) > MAX_IMAGE_PIXELS:
                return None
            img = ImageOps.exif_transpose(src)
            img.load()
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if ("A" in img.mode or "transparency" in img.info) else "RGB")
    except Exception:
        return None

    side = min(IMAGE_FULL_SIDE, max(img.size))
    quality = 88
    while True:
        copy = img.copy()
        copy.thumbnail((side, side))
        buf = io.BytesIO()
        try:
            copy.save(buf, "WEBP", quality=quality, method=4)
        except Exception:
            return None
        out = buf.getvalue()
        if len(out) <= MAX_INLINE_IMAGE_BYTES:
            return out, "image/webp", True, copy.size[0], copy.size[1]
        if quality > 64:
            quality -= 8
        elif side > 320:
            side = max(320, int(side * 0.8))
        else:
            return None


def _dump_json_checked(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _build_file_preview_payload(
    *,
    path_str: str,
    name: str,
    ext: str,
    total_size: int,
    raw_bytes: bytes,
    accept_gzip: bool = False,
    source_node: str = "",
    source_path: str = "",
) -> str:
    """Build the JSON string returned by ``file_preview`` while staying strictly below ``MAX_ACK_JSON_BYTES``."""
    extra: dict[str, object] = {}
    if source_node:
        extra["source_node"] = source_node
    if source_path and source_path != path_str:
        extra["source_path"] = source_path

    if ext in IMAGE_EXTS:
        encoded = _encode_preview_image(raw_bytes, ext, path_str) if len(raw_bytes) == total_size else None
        if encoded is not None:
            img_bytes, mime, compressed, width, height = encoded
            b64 = base64.b64encode(img_bytes).decode("ascii")
            result: dict[str, object] = {
                "kind": "image",
                "path": path_str,
                "name": name,
                "ext": ext,
                "size": total_size,
                "mime": mime,
                "data_url": f"data:{mime};base64,{b64}",
                **extra,
            }
            if compressed:
                result["compressed"] = True
                result["original_size"] = total_size
            if width and height:
                result["width"] = width
                result["height"] = height
            dumped = _dump_json_checked(result)
            if len(dumped.encode("utf-8")) <= MAX_ACK_JSON_BYTES:
                return dumped
        if ext != ".svg":
            return _dump_json_checked({
                "kind": "binary",
                "path": path_str,
                "name": name,
                "ext": ext,
                "size": total_size,
                **extra,
            })

    if ext in BINARY_EXTS or b"\x00" in raw_bytes[:8192]:
        return _dump_json_checked({
            "kind": "binary",
            "path": path_str,
            "name": name,
            "ext": ext,
            "size": total_size,
            **extra,
        })

    render_blocked_reason = ""
    if ext in HTML_EXTS:
        if len(raw_bytes) == total_size and total_size <= MAX_HTML_PLAIN_BYTES:
            html_text = raw_bytes.decode("utf-8", errors="replace")
            total_lines = html_text.count("\n") + (1 if html_text else 0)
            plain_obj: dict[str, object] = {
                "kind": "html",
                "path": path_str,
                "name": name,
                "ext": ext,
                "size": total_size,
                "total_lines": total_lines,
                "truncated": False,
                "content": html_text,
                **extra,
            }
            dumped = _dump_json_checked(plain_obj)
            if len(dumped.encode("utf-8")) <= MAX_ACK_JSON_BYTES:
                return dumped
        if accept_gzip and len(raw_bytes) == total_size and total_size <= MAX_HTML_SOURCE_BYTES:
            gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
            gz_b64 = base64.b64encode(gz_bytes).decode("ascii")
            gz_obj: dict[str, object] = {
                "kind": "html",
                "path": path_str,
                "name": name,
                "ext": ext,
                "size": total_size,
                "truncated": False,
                "encoding": "gzip+base64",
                "content_b64": gz_b64,
                **extra,
            }
            dumped = _dump_json_checked(gz_obj)
            if len(dumped.encode("utf-8")) <= MAX_ACK_JSON_BYTES:
                return dumped
        mb = total_size / (1024 * 1024)
        render_blocked_reason = (
            f"HTML 文件较大（{mb:.2f} MB），超出网页单次安全渲染传输上限，已退回前 200 KB 源码预览；"
            "请点击右上角「在本机打开」用浏览器查看完整页面。"
        )

    truncated = total_size > MAX_TEXT_BYTES or len(raw_bytes) > MAX_TEXT_BYTES
    slice_bytes = raw_bytes[:MAX_TEXT_BYTES]
    text = slice_bytes.decode("utf-8", errors="replace")
    if truncated and "\n" in text:
        text = text.rsplit("\n", 1)[0]
    total_lines = text.count("\n") + (1 if text else 0)
    text_obj: dict[str, object] = {
        "kind": "text",
        "path": path_str,
        "name": name,
        "ext": ext,
        "size": total_size,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": text,
        **extra,
    }
    if render_blocked_reason:
        text_obj["render_blocked_reason"] = render_blocked_reason
    return _dump_json_checked(text_obj)


def _preview_local_path(p: Path, *, accept_gzip: bool, source_path: str = "") -> str:
    ext = p.suffix.lower()
    if p.is_dir():
        entries = []
        try:
            children = sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:200]
            for c in children:
                try:
                    st = c.stat()
                    entries.append({"name": c.name, "is_dir": c.is_dir(), "size": 0 if c.is_dir() else st.st_size})
                except OSError:
                    continue
        except OSError as exc:
            raise ValueError(f"无法读取目录：{exc}") from exc
        out: dict[str, object] = {
            "kind": "dir",
            "path": str(p),
            "name": p.name,
            "ext": "",
            "size": len(entries),
            "entries": entries,
        }
        if source_path and source_path != str(p):
            out["source_path"] = source_path
        return _dump_json_checked(out)

    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ValueError(f"无法读取文件信息：{exc}") from exc

    read_cap = MAX_TEXT_BYTES + 1
    if ext in IMAGE_EXTS and size <= MAX_IMAGE_SOURCE_BYTES:
        read_cap = size
    elif ext in HTML_EXTS and size <= (MAX_HTML_SOURCE_BYTES if accept_gzip else MAX_HTML_PLAIN_BYTES):
        read_cap = size

    try:
        with p.open("rb") as fh:
            raw_bytes = fh.read(read_cap)
    except OSError as exc:
        raise ValueError(f"无法读取文件：{exc}") from exc

    return _build_file_preview_payload(
        path_str=str(p),
        name=p.name,
        ext=ext,
        total_size=size,
        raw_bytes=raw_bytes,
        accept_gzip=accept_gzip,
        source_path=source_path,
    )


def _make_remote_bridge(target: exec_targets.ExecTarget) -> remote_mcp_bridge.RelayBridge:
    if target.config_error:
        raise ValueError(target.config_error)
    try:
        key = target.key_file.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        raise ValueError(f"无法读取远端执行端 {target.node} 密钥文件（{type(exc).__name__}）") from None
    if not key:
        raise ValueError(f"远端执行端 {target.node} 密钥文件为空")
    return remote_mcp_bridge.RelayBridge(
        target.relay_url,
        key,
        target.node,
        Path("/tmp/covey-remote-pull"),
        direct_mode=target.direct_relay,
    )


def _ensure_remote_online(target: exec_targets.ExecTarget) -> None:
    ok, err = exec_targets.probe_online(target, timeout=REMOTE_PROBE_TIMEOUT)
    if not ok:
        raise ValueError(err or f"远端执行端 {target.node} 当前离线")


def _remote_dir_preview(
    bridge: remote_mcp_bridge.RelayBridge,
    remote_path: str,
    node: str,
    deadline: float,
) -> str:
    rem = max(3.0, deadline - time.monotonic())
    res = bridge.invoke_remote(
        "win_list",
        {"path": remote_path, "recursive": False, "max_entries": 200},
        total_timeout=rem,
        strict_timeout=True,
    )
    raw_entries = res.get("entries") if isinstance(res, dict) else []
    entries = []
    if isinstance(raw_entries, list):
        for item in raw_entries[:200]:
            if not isinstance(item, dict):
                continue
            name = Path(str(item.get("path") or "")).name
            if not name:
                continue
            is_dir = str(item.get("type") or "") == "dir"
            entries.append({"name": name, "is_dir": is_dir, "size": 0 if is_dir else int(item.get("size") or 0)})
    root_path = str(res.get("root") or remote_path) if isinstance(res, dict) else remote_path
    return _dump_json_checked({
        "kind": "dir",
        "path": root_path,
        "name": Path(root_path).name or root_path,
        "ext": "",
        "size": len(entries),
        "entries": entries,
        "source_node": node,
    })


def _preview_remote_path(
    target: exec_targets.ExecTarget,
    remote_path: str,
    *,
    accept_gzip: bool,
) -> str:
    if cross_paths.is_sensitive_path(remote_path):
        raise ValueError("出于安全原因，禁止在线预览密钥或凭据类文件（可在本机打开查看）")
    _ensure_remote_online(target)
    deadline = time.monotonic() + REMOTE_PREVIEW_TIMEOUT
    bridge = _make_remote_bridge(target)
    try:
        if remote_path.endswith("/"):
            return _remote_dir_preview(bridge, remote_path, target.node, deadline)

        ext = Path(remote_path).suffix.lower()
        first_max = 384 * 1024 if (ext in IMAGE_EXTS or ext in HTML_EXTS) else (MAX_TEXT_BYTES + 1)
        try:
            first = bridge.invoke_remote(
                "win_pull_file",
                {"path": remote_path, "offset": 0, "max_bytes": first_max},
                total_timeout=max(4.0, deadline - time.monotonic()),
                strict_timeout=True,
            )
        except Exception as exc:
            msg = str(exc)
            if "不是文件" in msg:
                return _remote_dir_preview(bridge, remote_path, target.node, deadline)
            raise ValueError(f"从远端节点 {target.node} 读取文件失败：{msg}") from None

        resolved_path = str(first.get("path") or remote_path)
        filename = str(first.get("filename") or Path(resolved_path).name)
        ext = Path(filename).suffix.lower()
        total_size = int(first.get("total_size") or 0)
        chunk0 = base64.b64decode(str(first.get("data_b64") or ""))
        chunks = [chunk0]
        next_offset = int(first.get("next_offset") or len(chunk0))
        eof = bool(first.get("eof"))

        need_full = (
            (ext in IMAGE_EXTS and total_size <= MAX_IMAGE_SOURCE_BYTES)
            or (ext in HTML_EXTS and total_size <= (MAX_HTML_SOURCE_BYTES if accept_gzip else MAX_HTML_PLAIN_BYTES))
        )
        while need_full and not eof and next_offset < total_size:
            rem = deadline - time.monotonic()
            if rem <= 1.5:
                raise ValueError(f"从远端节点 {target.node} 读取文件超时，请重试或点击「在本机打开」")
            try:
                part = bridge.invoke_remote(
                    "win_pull_file",
                    {"path": resolved_path, "offset": next_offset, "max_bytes": 384 * 1024},
                    total_timeout=rem,
                    strict_timeout=True,
                )
            except Exception as exc:
                raise ValueError(f"从远端节点 {target.node} 分片读取失败：{exc}") from None
            piece = base64.b64decode(str(part.get("data_b64") or ""))
            if not piece:
                break
            chunks.append(piece)
            next_offset = int(part.get("next_offset") or (next_offset + len(piece)))
            eof = bool(part.get("eof"))

        return _build_file_preview_payload(
            path_str=resolved_path,
            name=filename,
            ext=ext,
            total_size=total_size,
            raw_bytes=b"".join(chunks),
            accept_gzip=accept_gzip,
            source_node=target.node,
        )
    finally:
        bridge.close()


def file_preview(ops, payload: dict) -> str:
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能预览本机文件")
    raw_s = _normalize_raw_path(payload.get("path"))
    accept_gzip = bool(payload.get("accept_gzip"))
    if cross_paths.is_sensitive_path(raw_s):
        raise ValueError("出于安全原因，禁止在线预览密钥或凭据类文件（可在本机打开查看）")

    table = cross_paths.load_cross_path_table()
    local_p, in_local_roots, mapped_from = _try_resolve_local_existing(raw_s, table)
    if local_p is not None:
        if cross_paths.is_sensitive_path(local_p):
            raise ValueError("出于安全原因，禁止在线预览密钥或凭据类文件（可在本机打开查看）")
        return _preview_local_path(local_p, accept_gzip=accept_gzip, source_path=mapped_from or "")

    remote_node = table.infer_remote_node(raw_s)
    remote_path = raw_s
    if not remote_node:
        mapped_remote = table.map_to_remote(raw_s, explicit_only=True)
        if mapped_remote is not None:
            remote_node, remote_path = mapped_remote
    if remote_node:
        target = cross_paths.find_remote_target(remote_node)
        if target is not None:
            return _preview_remote_path(target, remote_path, accept_gzip=accept_gzip)

    if in_local_roots:
        raise ValueError(f"文件不存在：{Path(raw_s).name}")
    raise ValueError("仅允许访问用户主目录或临时目录下的文件")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _format_remote_open_error(node: str, exc: Exception) -> str:
    msg = str(exc)
    if "不支持的远端工具" in msg and ("win_open" in msg or "win_push_file" in msg):
        return f"远端执行端 {node} 版本过旧，不支持安全远端打开，请先更新并重启 {node} 上的 remote_exec_agent.py"
    return f"在远端节点 {node} 打开失败：{msg}"


def _push_and_open_on_remote(
    bridge: remote_mcp_bridge.RelayBridge,
    node: str,
    local_p: Path,
    *,
    reveal: bool,
    deadline: float,
) -> str:
    if not local_p.is_file():
        raise ValueError(f"仅支持同步普通文件至 {node} 缓存打开：{local_p.name}")
    if cross_paths.is_sensitive_path(local_p):
        raise ValueError("出于安全原因，禁止将密钥或凭据类文件同步到远端打开")
    if not reveal and cross_paths.is_dangerous_open_ext(local_p):
        raise ValueError(f"出于安全原因，禁止远端缓存并直接运行脚本或安装包：{local_p.name}（可选择在访达显示）")
    try:
        data = local_p.read_bytes()
    except OSError as exc:
        raise ValueError(f"读取待同步文件失败：{exc}") from exc
    total_size = len(data)
    if total_size > MAX_PUSH_OPEN_BYTES:
        mb = total_size / (1024 * 1024)
        raise ValueError(f"文件过大（{mb:.1f} MB），超出跨机缓存打开上限（{MAX_PUSH_OPEN_BYTES // (1024 * 1024)} MB）")

    cache_key = hashlib.sha256(data).hexdigest()[:24]
    offset = 0
    while True:
        rem = deadline - time.monotonic()
        if rem <= 2.0:
            raise ValueError(f"同步文件至远端节点 {node} 超时，请重试")
        chunk = data[offset : offset + PUSH_CHUNK_BYTES]
        eof = (offset + len(chunk)) >= total_size
        try:
            bridge.invoke_remote(
                "win_push_file",
                {
                    "cache_key": cache_key,
                    "filename": local_p.name,
                    "offset": offset,
                    "total_size": total_size,
                    "data_b64": base64.b64encode(chunk).decode("ascii"),
                    "eof": eof,
                    "open_after": eof,
                    "reveal": reveal,
                },
                total_timeout=rem,
                strict_timeout=True,
            )
        except Exception as exc:
            raise ValueError(_format_remote_open_error(node, exc)) from None
        offset += len(chunk)
        if eof:
            break

    return (
        f"已同步至 {node} 缓存并在访达显示 {local_p.name}"
        if reveal
        else f"已同步至 {node} 缓存并打开 {local_p.name}"
    )


def _open_via_remote_mac(raw_s: str, *, reveal: bool, table: cross_paths.CrossPathTable) -> str:
    if cross_paths.is_sensitive_path(raw_s):
        raise ValueError("出于安全原因，禁止通过远端执行端打开密钥或凭据类文件")

    target = cross_paths.find_remote_target(table.remote_node or "mac")
    if target is None:
        raise ValueError("当前主服务运行在 Linux，未配置 Mac 远端执行端，无法在 Mac 打开文件")

    local_p, in_local_roots, _ = _try_resolve_local_existing(raw_s, table)
    if local_p is not None and cross_paths.is_sensitive_path(local_p):
        raise ValueError("出于安全原因，禁止通过远端执行端打开密钥或凭据类文件")

    mac_path: str | None = None
    inferred = table.infer_remote_node(raw_s)
    if inferred and inferred.lower() == target.node.lower():
        mac_path = raw_s
    elif local_p is not None:
        mapped = table.map_to_remote(local_p, node=target.node, explicit_only=True)
        if mapped is not None:
            mac_path = mapped[1]
    else:
        mapped = table.map_to_remote(raw_s, node=target.node, explicit_only=True)
        if mapped is not None:
            mac_path = mapped[1]

    if mac_path is None and local_p is None:
        if in_local_roots:
            raise ValueError(f"文件不存在：{Path(raw_s).name}")
        raise ValueError("仅允许访问用户主目录或临时目录下的文件")

    _ensure_remote_online(target)
    deadline = time.monotonic() + REMOTE_OPEN_TIMEOUT
    bridge = _make_remote_bridge(target)
    try:
        if mac_path is not None:
            if cross_paths.is_sensitive_path(mac_path):
                raise ValueError("出于安全原因，禁止通过远端执行端打开密钥或凭据类文件")
            args: dict[str, object] = {"path": mac_path, "reveal": reveal}
            can_fallback_push = local_p is not None and local_p.is_file()
            if can_fallback_push:
                args["allow_missing"] = True
                try:
                    if local_p.stat().st_size <= MAX_PUSH_OPEN_BYTES:
                        args["require_sha256"] = _file_sha256(local_p)
                except OSError:
                    pass
            try:
                res = bridge.invoke_remote(
                    "win_open",
                    args,
                    total_timeout=max(4.0, deadline - time.monotonic()),
                    strict_timeout=True,
                )
            except Exception as exc:
                if can_fallback_push and "路径越界拒绝访问" in str(exc):
                    return _push_and_open_on_remote(bridge, target.node, local_p, reveal=reveal, deadline=deadline)
                raise ValueError(_format_remote_open_error(target.node, exc)) from None

            if isinstance(res, dict) and res.get("opened") is True:
                opened_name = str(res.get("name") or Path(mac_path).name)
                return f"已在 {target.node} 访达显示 {opened_name}" if reveal else f"已在 {target.node} 打开 {opened_name}"
            if can_fallback_push and isinstance(res, dict) and res.get("reason") in ("not_found", "hash_mismatch"):
                return _push_and_open_on_remote(bridge, target.node, local_p, reveal=reveal, deadline=deadline)
            raise ValueError(f"远端节点 {target.node} 未找到文件：{Path(mac_path).name}")

        assert local_p is not None
        return _push_and_open_on_remote(bridge, target.node, local_p, reveal=reveal, deadline=deadline)
    finally:
        bridge.close()


def file_open(ops, payload: dict) -> str:
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能在本机打开文件")
    raw_s = _normalize_raw_path(payload.get("path"))
    reveal = bool(payload.get("reveal"))
    table = cross_paths.load_cross_path_table()

    if platform.system() != "Darwin":
        return _open_via_remote_mac(raw_s, reveal=reveal, table=table)

    local_p, _, _ = _try_resolve_local_existing(raw_s, table)
    p = local_p if local_p is not None else resolve_local_path(raw_s, for_preview=False)
    cmd = ["open", "-R", str(p)] if reveal else ["open", str(p)]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise ValueError(f"调用本机打开失败：{exc}") from exc
    return f"已在访达显示 {p.name}" if reveal else f"已在本机打开 {p.name}"


def edit_resend(ops, state, chat, row: dict, payload: dict) -> str:
    """截断话题 history.jsonl 至指定用户消息 seq 之前，清空后端原生 session，再用修改后的内容重新开始这一轮。"""
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能编辑历史消息并重跑")
    topic = str(row.get("topic_key") or "")
    text = str(payload.get("text") or "").strip()
    seq = payload.get("seq")
    if not text:
        raise ValueError("修改后的内容不能为空")
    if len(text) > SAY_CHARS:
        raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError("缺少有效的历史消息序号 seq")
    if is_butler_root(topic, chat):
        raise ValueError("大厅暂不支持回退历史消息重跑")
    if projects.lead_record(state, topic, chat):
        raise ValueError("专项负责人对话暂不支持回退历史消息重跑")

    app, ctx = ops.topic(state, chat, topic)
    message = PREFIX + str(row.get("op_id"))
    owner = ops.runtime.owner_open_id or ""
    remember_topic_message(state, topic, chat, message)
    where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if where.topic_id != topic:
        raise ValueError("这个话题现在不能收话")

    from covey.app import session_recovery

    hist_path = Path(where.history_path)
    tdir = hist_path.parent
    # Serialize the rewind's local disk mutations against concurrent submissions/switches (topic_lock before LOCK).
    with topic_lock(where):
        topic_jobs = ops.runtime.jobs.topic_jobs(topic, chat)
        if any(app.steering.steer_stage(j) != "ended" for j in topic_jobs):
            raise ValueError("本话题还有正在运行或排队的任务，请先停止后再修改历史消息重跑")

        # The rows before it, the row itself and how many go: one look and one write of the main file, under the history's
        # lock, the archive left as it is; nothing is cut unless the row is the owner's (core/history_storage.py cut_history).
        try:
            kept_dicts, _, dropped_count = history_storage.cut_history(hist_path, seq, role="user")
        except history_storage.NotThatRole:
            raise ValueError("只能修改你发出的历史消息") from None
        cutoff_time = None
        for prev_row in reversed(kept_dicts):
            ts = core_topics.epoch_seconds(str(prev_row.get("time") or "")) if hasattr(core_topics, "epoch_seconds") else None
            if ts is None:
                from covey.core.state import epoch_seconds as _epoch_s
                ts = _epoch_s(str(prev_row.get("time") or ""))
            if ts is not None:
                cutoff_time = ts
                break
        if cutoff_time is None and not kept_dicts:
            cutoff_time = 0.0

        session_candidates = {
            tdir / "codex_session_id",
            tdir / "agy_session_id",
            tdir / "claude_session_id",
            tdir / "gemini_session_id",
            tdir / "pi_session_id",
            tdir / "dsh_session_id",
            tdir / "deepseek_session_id",
            tdir / "maso_session_id",
        }
        if getattr(where, "session_path", None):
            session_candidates.add(Path(where.session_path))
        apps_map = getattr(getattr(ops.env, "topics", None), "apps", None) or {}
        for each in apps_map.values():
            fname = getattr(getattr(each, "spec", None), "session_filename", "")
            if fname:
                session_candidates.add(tdir / fname)
        prev_sid = ""
        for sp in sorted(session_candidates):
            # Under the pointer's lock, its revision moved on (core/session_state.py): a turn that read it cannot put it
            # back, as a bare unlink let one (T86 体检第 3 条).
            try:
                if sp.is_file():
                    old_sid = clear_session_pointer(sp)
                    prev_sid = prev_sid or old_sid
            except (OSError, ValueError):
                pass
        # Discard stale side-state from the truncated future trajectory so it cannot leak back into the rerun.
        (tdir / "handoff" / "rollover.json").unlink(missing_ok=True)
        (tdir / "compact-next.json").unlink(missing_ok=True)
        if cutoff_time is not None:
            gist = topic_gist.read(state, topic)
            if gist:
                gist_at = float(gist.get("updated_at") or 0)
                if gist_at <= 0 or gist_at > cutoff_time + 1.0:
                    topic_gist.path(state, topic).unlink(missing_ok=True)
            topic_memory.delete_after(state, topic, cutoff_time + 1.0)
        session_recovery.record_rewind(
            hist_path, seq=seq, dropped=dropped_count, prev_session_id=prev_sid, cutoff_time=cutoff_time
        )

        t_path = topic_file(state, topic)
        if t_path.is_file():
            with core_topics.LOCK, core_topics._LOCK:
                tdata = read_object(t_path)
                origin = tdata.get("origin")
                if isinstance(origin, dict) and origin.get("codex_session_id"):
                    origin["prev_codex_session_id"] = origin.pop("codex_session_id")
                    write_private_text(t_path, json.dumps(tdata, ensure_ascii=False, indent=2) + "\n")

        # 舍去被修改消息之后的待发队列（属于旧轨迹）
        for q_item in queued_inputs.list_items(state, topic):
            queued_inputs.remove_item(state, topic, str(q_item.get("id") or ""))

    # Network-bearing question retirement runs outside topic_lock (rules 1 & 2).
    if ops.asking(state, chat, topic):
        binding.retire_open_questions(
            ops.env.topics, app, ctx, chat, reason="rewound", job_status="cancelled", by="web",
            message="已在网页上回退并修改历史消息重跑",
        )

    project_loop.heard(state, topic, text)
    append_history(
        where.history_path,
        "user",
        text,
        {"message_id": message, "chat_id": chat, "edited_from_seq": seq, **({"sender_id": owner} if owner else {})},
    )
    from covey.app.submission import HarnessChanged
    from covey.app.topics import RetiredHarness
    try:
        queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
    except HarnessChanged:
        try:
            lead = projects.lead_record(state, topic, chat)
            app = ops.lead_app(state, lead) if lead else ops.topic(state, chat, topic)[0]
            where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            if where.topic_id != topic:
                raise ValueError("这个话题现在不能收话") from None
            queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
        except (HarnessChanged, RetiredHarness):
            raise ValueError("话题配置已变化，本轮未入队，请重新发送") from None
    if queued is None:
        raise ValueError("已回退历史但未能启动新一轮，请重新发送")
    if ops.on_touch is not None:
        ops.on_touch(topic)
    ops.runtime.log(f"web edit_resend topic={topic[-8:]} seq={seq} dropped={dropped_count} job=#{queued.job_id}")
    return f"已舍去之后 {max(0, dropped_count - 1)} 条记录并按新内容重跑（#{queued.job_id}）"
