"""Reading a picture or file a plugin saved in its own data directory (the im_chat ``im.media`` answer), without trusting its path.

The plugin says where it put the file; the Bridge reads it only when the path names a regular file inside that plugin's data
directory, reached without following any symlink below the directory itself (each level opened with ``O_NOFOLLOW`` from the one
above, so a link swapped in between the check and the read is refused too) and within the size limit. ``read_picture`` also
verifies the leading magic bytes are one of the picture formats the web page displays.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

MAX_BYTES = 20 * 1024 * 1024  # The largest picture/file read, matching the web upload limit (app/web/web_images.py MAX_SOURCE).


class MediaRefused(ValueError):
    """The plugin's answer names no readable file inside its data directory: the reason in plain words."""


def sniff(data: bytes) -> str | None:
    """The picture type of ``data`` by its first bytes, or None for anything else."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _open_regular_file(root: Path, file_path: object, max_bytes: int, *, label: str = "文件") -> tuple[str, int, os.stat_result]:
    """Validate and open a regular file inside ``root`` without following any symlink below ``root``."""
    if not isinstance(file_path, str) or not file_path or "\x00" in file_path:
        raise MediaRefused(f"插件没给出{label}路径")
    path = Path(file_path)
    if not path.is_absolute() or os.path.normpath(file_path) != file_path:
        raise MediaRefused(f"插件给的{label}路径不是规范的绝对路径")
    try:
        base = root.resolve(strict=True)  # The data root itself may sit behind a link; nothing below it may.
    except OSError as exc:
        raise MediaRefused("插件数据目录不存在") from exc
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        raise MediaRefused(f"{label}不在插件自己的数据目录里") from None
    if not parts:
        raise MediaRefused(f"插件给的{label}路径是目录")
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in parts[:-1]:
            try:
                nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise MediaRefused(f"{label}路径中间有软链或目录不存在") from exc
            os.close(fd)
            fd = nxt
        try:
            leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError as exc:
            raise MediaRefused(f"{label}不存在或是软链" if label == "文件" else f"{label}文件不存在或是软链") from exc
    finally:
        os.close(fd)
    try:
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode):
            raise MediaRefused(f"{label}路径不是普通文件")
        if not 0 < info.st_size <= max_bytes:
            raise MediaRefused(f"{label}大小 {info.st_size} 字节超出范围（上限 {max_bytes} 字节）")
    except Exception:
        os.close(leaf)
        raise
    return str(base.joinpath(*parts)), leaf, info


def inspect_file(root: Path, file_path: object, max_bytes: int, *, label: str = "图片") -> tuple[str, int, int]:
    """Safely validate and stat a regular file inside ``root`` without reading its body: ``(path, size, mtime_ns)``."""
    canonical, leaf, info = _open_regular_file(root, file_path, max_bytes, label=label)
    os.close(leaf)
    return canonical, info.st_size, info.st_mtime_ns


def read_file(root: Path, file_path: object, max_bytes: int, *, label: str = "文件") -> bytes:
    """Read raw bytes of a regular file at ``file_path`` inside ``root`` without following symlinks below ``root``."""
    _, leaf, _ = _open_regular_file(root, file_path, max_bytes, label=label)
    try:
        with os.fdopen(leaf, "rb", closefd=False) as stream:
            data = stream.read(max_bytes + 1)
    finally:
        os.close(leaf)
    if len(data) > max_bytes:
        raise MediaRefused(f"{label}读取时变大了")
    return data


def read_picture(root: Path, file_path: object, max_bytes: int) -> tuple[bytes, str]:
    """The bytes and type of the picture at ``file_path`` inside ``root`` (the plugin's data directory). MediaRefused otherwise."""
    data = read_file(root, file_path, max_bytes, label="图片")
    mime = sniff(data)
    if mime is None:
        raise MediaRefused("文件内容不是能显示的图片格式")
    return data, mime
