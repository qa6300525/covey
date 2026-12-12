"""Narrow fail-closed stdio MCP server for Codex remote turns: reads whitelisted local turn files and writes only the single task checkpoint."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

PROTOCOLS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})
SERVER_INFO = {"name": "bridge-turn-files", "version": "1.0"}
MAX_READ_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_BYTES = 48 * 1024
MAX_CHECKPOINT_BYTES = 512 * 1024
MAX_DIR_ENTRIES = 10_000

READ_TOOLS = [
    {
        "name": "turn_read_file",
        "description": (
            "Read a UTF-8 text file from the turn's whitelisted local directories "
            "(incoming_media, remote-pull, handoff) or the task checkpoint file. "
            "Symlinks, parent traversal, and arbitrary host paths are denied."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "turn_list_dir",
        "description": (
            "List entries in one of the turn's whitelisted local directories "
            "(incoming_media, remote-pull, handoff). Does not follow symlinks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
]

WRITE_CHECKPOINT_TOOL = {
    "name": "turn_write_checkpoint",
    "description": (
        "Atomically overwrite the current task's single checkpoint JSON file with a valid JSON object string. "
        "Cannot write any other file on the host."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "Complete JSON object text for the task checkpoint."},
        },
        "required": ["content"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
}


def _validate_abs_nonroot(raw_path: str | Path, label: str) -> Path:
    text = str(raw_path).strip()
    if not text:
        raise ValueError(f"{label} must be a non-empty path")
    candidate = Path(text)
    if not candidate.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    if ".." in candidate.parts:
        raise ValueError(f"{label} must not contain parent traversal")
    if len(candidate.parts) <= 1 or not candidate.name:
        raise ValueError(f"{label} must not be the filesystem root")
    return candidate


def validate_config(raw: Any) -> dict[str, Any]:
    """Validate turn-files config strictly (fail-closed on missing, relative, root, or symlink paths)."""
    if not isinstance(raw, dict):
        raise ValueError("turn-files config must be a JSON object")
    read_only = raw.get("read_only")
    if type(read_only) is not bool:
        raise ValueError("turn-files config requires boolean read_only")
    allow_read_dirs = raw.get("allow_read_dirs")
    if not isinstance(allow_read_dirs, list) or not all(
        isinstance(p, (str, Path)) and str(p).strip() for p in allow_read_dirs
    ):
        raise ValueError("turn-files config requires list[str] allow_read_dirs")
    raw_dirs_in = raw.get("allow_read_raw_dirs")
    raw_dirs: list[Path] = []
    dirs: list[Path] = []
    for idx, item in enumerate(allow_read_dirs):
        raw_dir = _validate_abs_nonroot(
            raw_dirs_in[idx] if isinstance(raw_dirs_in, list) and idx < len(raw_dirs_in) else item,
            "allow_read_dirs entry",
        )
        if raw_dir.is_symlink():
            raise ValueError("Refusing symlink directory in allow_read_dirs")
        resolved = raw_dir.resolve(strict=False)
        if len(resolved.parts) <= 1:
            raise ValueError("allow_read_dirs entry must not resolve to filesystem root")
        raw_dirs.append(raw_dir)
        dirs.append(resolved)

    checkpoint_in = raw.get("checkpoint_raw") if raw.get("checkpoint_raw") is not None else raw.get("checkpoint_path", "")
    if checkpoint_in is None or (isinstance(checkpoint_in, str) and not checkpoint_in.strip()):
        checkpoint = None
        checkpoint_raw = None
    elif isinstance(checkpoint_in, (str, Path)):
        checkpoint_raw = _validate_abs_nonroot(checkpoint_in, "checkpoint_path")
        if checkpoint_raw.is_symlink():
            raise ValueError("Refusing symlink checkpoint_path")
        parent_resolved = checkpoint_raw.parent.resolve(strict=False)
        checkpoint = parent_resolved / checkpoint_raw.name
        if checkpoint.is_symlink():
            raise ValueError("Refusing symlink checkpoint_path")
    else:
        raise ValueError("turn-files config checkpoint_path must be a string")
    return {
        "read_only": read_only,
        "checkpoint_path": checkpoint,
        "checkpoint_raw": checkpoint_raw,
        "allow_read_dirs": dirs,
        "allow_read_raw_dirs": raw_dirs,
    }


def load_config(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return validate_config(data)


class TurnFilesServer:
    """Fail-closed handler for ``bridge_turn_files`` MCP calls."""

    def __init__(self, config: dict[str, Any]):
        self.config = validate_config(config)
        self.read_only: bool = self.config["read_only"]
        self.checkpoint_path: Path | None = self.config["checkpoint_path"]
        self.checkpoint_raw: Path | None = self.config["checkpoint_raw"]
        self.allow_read_dirs: list[Path] = self.config["allow_read_dirs"]
        self.allow_read_raw_dirs: list[Path] = self.config["allow_read_raw_dirs"]

    def tools(self) -> list[dict[str, Any]]:
        if not self.read_only and self.checkpoint_path is not None:
            return [*READ_TOOLS, WRITE_CHECKPOINT_TOOL]
        return list(READ_TOOLS)

    def _open_under_root(self, root: Path, rel: Path, *, directory: bool) -> tuple[int, str]:
        if ".." in rel.parts:
            raise ValueError("Parent traversal is not allowed")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for idx, part in enumerate(rel.parts):
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if idx < len(rel.parts) - 1 or directory:
                    flags |= os.O_DIRECTORY
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
                raise ValueError("Expected a directory" if directory else "Only regular files can be read")
            return fd, str(root / rel)
        except BaseException:
            os.close(fd)
            raise

    def _open_allowed(self, raw_path: Any, *, directory: bool) -> tuple[int, str]:
        if not isinstance(raw_path, str) or not raw_path.strip() or len(raw_path) > 4096:
            raise ValueError("path must be a non-empty string")
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            raise ValueError("path must be an absolute whitelisted path")
        if ".." in candidate.parts:
            raise ValueError("Parent traversal is not allowed")
        if not directory and self.checkpoint_path is not None:
            if candidate == self.checkpoint_path or (self.checkpoint_raw is not None and candidate == self.checkpoint_raw):
                if (self.checkpoint_raw is not None and self.checkpoint_raw.is_symlink()) or self.checkpoint_path.is_symlink():
                    raise ValueError("Refusing to read through a symlink checkpoint path")
                return self._open_under_root(self.checkpoint_path.parent, Path(self.checkpoint_path.name), directory=False)
        for root_resolved, root_raw in zip(self.allow_read_dirs, self.allow_read_raw_dirs):
            rel: Path | None = None
            for base in (root_resolved, root_raw):
                try:
                    rel = candidate.relative_to(base)
                    break
                except ValueError:
                    continue
            if rel is not None:
                return self._open_under_root(root_resolved, rel, directory=directory)
        raise ValueError("路径不在本轮白名单目录内（仅允许读取 incoming_media、remote-pull、handoff 或当前检查点）")

    def _read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        start_line = args.get("start_line", 1)
        limit = args.get("limit", 200)
        if type(start_line) is not int or not 1 <= start_line <= MAX_READ_BYTES:
            raise ValueError("Invalid start_line")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("Invalid limit")
        fd, shown = self._open_allowed(args.get("path"), directory=False)
        try:
            with os.fdopen(os.dup(fd), "rb") as stream:
                data = stream.read(MAX_READ_BYTES + 1)
        finally:
            os.close(fd)
        if len(data) > MAX_READ_BYTES:
            raise ValueError("File exceeds 4 MiB limit")
        if b"\0" in data:
            raise ValueError("Binary files are not supported by turn_read_file")
        lines = data.decode("utf-8").splitlines()
        start = start_line - 1
        page, used = [], 0
        for number, line in enumerate(lines[start:start + limit], start + 1):
            row = f"{number}: {line}"
            size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if used + size > MAX_OUTPUT_BYTES:
                if not page:
                    raise ValueError("Single line exceeds output limit")
                break
            page.append(row)
            used += size
        end = start + len(page)
        return {
            "path": shown,
            "total_lines": len(lines),
            "content": "\n".join(page),
            "next_line": end + 1 if end < len(lines) else None,
        }

    def _list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        offset = args.get("offset", 0)
        limit = args.get("limit", 100)
        if type(offset) is not int or not 0 <= offset <= MAX_DIR_ENTRIES:
            raise ValueError("Invalid offset")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Invalid limit")
        fd, shown = self._open_allowed(args.get("path"), directory=True)
        rows: list[dict[str, str]] = []
        truncated = False
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    if len(rows) >= MAX_DIR_ENTRIES:
                        truncated = True
                        break
                    rows.append({
                        "name": entry.name,
                        "type": (
                            "symlink" if entry.is_symlink()
                            else "directory" if entry.is_dir(follow_symlinks=False)
                            else "file" if entry.is_file(follow_symlinks=False)
                            else "special"
                        ),
                    })
        finally:
            os.close(fd)
        rows.sort(key=lambda item: item["name"])
        page: list[dict[str, str]] = []
        used = 0
        for row in rows[offset:offset + limit]:
            size = len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
            if used + size > MAX_OUTPUT_BYTES:
                if not page:
                    raise ValueError("Single directory entry exceeds output limit")
                break
            page.append(row)
            used += size
        end = offset + len(page)
        return {
            "path": shown,
            "entries": page,
            "total": len(rows),
            "truncated": truncated,
            "next_offset": end if end < len(rows) else None,
        }

    def _write_checkpoint(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.read_only or self.checkpoint_path is None:
            raise ValueError("当前轮次为只读模式或未配置检查点，禁止写入检查点")
        content = args.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty JSON string")
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_CHECKPOINT_BYTES:
            raise ValueError("Checkpoint exceeds 512 KiB limit")
        try:
            parsed = json.loads(content)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid checkpoint JSON: {type(exc).__name__}") from None
        if not isinstance(parsed, dict):
            raise ValueError("Checkpoint content must be a JSON object")
        try:
            normalized = json.dumps(parsed, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid checkpoint JSON: {type(exc).__name__}") from None
        normalized_bytes = normalized.encode("utf-8")
        if len(normalized_bytes) > MAX_CHECKPOINT_BYTES:
            raise ValueError("Checkpoint exceeds 512 KiB limit")
        dest = self.checkpoint_path
        if (self.checkpoint_raw is not None and self.checkpoint_raw.is_symlink()) or dest.is_symlink():
            raise ValueError("Refusing to write through a symlink checkpoint path")
        if self.checkpoint_raw is not None and self.checkpoint_raw.parent.resolve(strict=False) != dest.parent:
            raise ValueError("Checkpoint parent path changed")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            raise ValueError("Refusing to write through a symlink checkpoint path")
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".cp-", suffix=".tmp", dir=str(dest.parent))
        try:
            try:
                handle = os.fdopen(tmp_fd, "w", encoding="utf-8")
            except BaseException:
                os.close(tmp_fd)
                raise
            with handle:
                handle.write(normalized)
            os.chmod(tmp_name, 0o600)
            if (self.checkpoint_raw is not None and self.checkpoint_raw.is_symlink()) or dest.is_symlink():
                raise ValueError("Refusing to write through a symlink checkpoint path")
            os.replace(tmp_name, dest)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return {"ok": True, "path": str(dest), "bytes": len(normalized_bytes)}

    def call(self, name: Any, args: Any) -> dict[str, Any]:
        if not isinstance(args, dict):
            raise ValueError("Tool arguments must be an object")
        allowed_specs = {spec["name"]: spec for spec in self.tools()}
        spec = allowed_specs.get(name)
        if spec is None:
            raise ValueError(f"Tool not allowed: {name}")
        extra = set(args) - set(spec["inputSchema"]["properties"])
        if extra:
            raise ValueError(f"Unexpected arguments: {sorted(extra)}")
        if name == "turn_read_file":
            return self._read_file(args)
        if name == "turn_list_dir":
            return self._list_dir(args)
        if name == "turn_write_checkpoint":
            return self._write_checkpoint(args)
        raise ValueError(f"Unknown tool: {name}")


def serve(server: TurnFilesServer, source=sys.stdin, destination=sys.stdout) -> None:
    for line in source:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or "id" not in row:
            continue
        method = row.get("method")
        params = row.get("params") or {}
        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            result: dict[str, Any] = {
                "protocolVersion": requested if requested in PROTOCOLS else "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            }
        elif method == "tools/list":
            result = {"tools": server.tools()}
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            try:
                if not isinstance(params, dict):
                    raise ValueError("Tool parameters must be an object")
                output = server.call(params.get("name"), params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False)}], "isError": False}
            except (ValueError, OSError) as exc:
                msg = str(exc) if isinstance(exc, ValueError) else f"Local turn file access failed ({type(exc).__name__})"
                result = {"content": [{"type": "text", "text": msg}], "isError": True}
        else:
            destination.write(
                json.dumps({"jsonrpc": "2.0", "id": row["id"], "error": {"code": -32601, "message": "Unsupported method"}})
                + "\n"
            )
            destination.flush()
            continue
        destination.write(json.dumps({"jsonrpc": "2.0", "id": row["id"], "result": result}, ensure_ascii=False) + "\n")
        destination.flush()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not args[0].strip():
        sys.stderr.write("Usage: remote_turn_files.py <config.json>\n")
        return 2
    try:
        server = TurnFilesServer(load_config(args[0]))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"Invalid turn-files config: {exc}\n")
        return 2
    serve(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
