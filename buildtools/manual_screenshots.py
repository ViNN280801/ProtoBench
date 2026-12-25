"""Capture user-manual screenshots from the running built Client binary on X11.

All widget discovery and clicks come from OUTSIDE the child process via the system
AT-SPI bus (ctypes libatspi) and X11 XTest (ctypes libX11/libXtst). Pixels are grabbed
with external ``xwd`` + ImageMagick ``convert`` and encoded as JPEG by ``QImage``.
No production source hooks or CLI flags are added, and only our own child PID windows
and processes are touched.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QImage, QImageWriter

ROOT = Path(__file__).resolve().parents[1]

THEME_IDS: tuple[str, ...] = (
    "light",
    "dark",
    "ocean",
    "forest",
    "graphite",
    "nord",
    "sepia",
    "dusk",
    "sunrise",
)
LANGS: tuple[str, ...] = ("ru", "en")
SCREEN_NAMES: tuple[str, ...] = (
    "start",
    "protocol",
    "connection",
    "programs",
    "exchange",
    "plots",
)
DEFAULT_BUILD_SHA = "050a405e6c45212a23026fffd7ed89575838200f"
MAX_SCREENSHOT_BYTES = 30 * 1024 * 1024
MANIFEST_FORMAT = "protobench-manual-screenshots"
MANIFEST_VERSION = 1

REQUIRED_ENTRY_KEYS = (
    "file",
    "lang",
    "theme",
    "scale",
    "screen",
    "width",
    "height",
    "bytes",
    "sha256",
    "source_binary",
    "source_binary_build_sha",
    "check_start_ok",
    "non_blank",
)

_SCREEN_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class WindowInfo:
    wid: int
    desktop: int
    pid: int
    host: str
    title: str


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True, slots=True)
class NodeInfo:
    handle: int
    name: str
    role: str


@dataclass
class _FlowState:
    wid: int
    root: int
    atspi: AtspiClient
    xin: X11Input
    env: dict[str, str]
    locale: dict[str, Any]
    lang: str
    theme: str
    settings_path: Path
    dock_visible: bool = True


def parse_csv_list(text: str) -> tuple[str, ...]:
    items = tuple(part.strip() for part in text.split(",") if part.strip())
    if not items:
        raise ValueError("empty list")
    return items


def validate_themes(themes: Sequence[str]) -> tuple[str, ...]:
    if not themes:
        raise ValueError("at least one theme is required")
    seen: set[str] = set()
    out: list[str] = []
    for theme in themes:
        if theme not in THEME_IDS:
            raise ValueError(f"unknown color theme: {theme}")
        if theme not in seen:
            seen.add(theme)
            out.append(theme)
    return tuple(out)


def validate_langs(langs: Sequence[str]) -> tuple[str, ...]:
    if not langs:
        raise ValueError("at least one language is required")
    seen: set[str] = set()
    out: list[str] = []
    for lang in langs:
        if lang not in LANGS:
            raise ValueError(f"unsupported language: {lang}")
        if lang not in seen:
            seen.add(lang)
            out.append(lang)
    return tuple(out)


def validate_screens(screens: Sequence[str]) -> tuple[str, ...]:
    if not screens:
        raise ValueError("at least one screen is required")
    unknown = [s for s in screens if s not in SCREEN_NAMES or not _SCREEN_RE.fullmatch(s)]
    if unknown:
        raise ValueError(f"unknown screen names: {', '.join(sorted(set(unknown)))}")
    wanted = set(screens)
    return tuple(s for s in SCREEN_NAMES if s in wanted)


def validate_quality(quality: int) -> int:
    if isinstance(quality, bool) or not 1 <= quality <= 100:
        raise ValueError(f"JPEG quality out of range 1..100: {quality}")
    return quality


def validate_scale(scale: float) -> float:
    if isinstance(scale, bool) or not math.isfinite(scale) or not 0.25 <= scale <= 4.0:
        raise ValueError(f"UI scale out of range 0.25..4: {scale}")
    return float(scale)


def image_rel_path(lang: str, theme: str, screen: str) -> str:
    validate_langs((lang,))
    validate_themes((theme,))
    validate_screens((screen,))
    return f"{lang}/{theme}/{screen}.jpg"


def safe_join(root: Path, rel: str) -> Path:
    rel_path = Path(rel)
    if rel_path.is_absolute() or ".." in rel_path.parts or not rel:
        raise ValueError(f"unsafe relative path: {rel!r}")
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if target == root_resolved or not target.is_relative_to(root_resolved):
        raise ValueError(f"path escapes root: {rel!r}")
    return target


def binary_label(binary: Path) -> str:
    return f"{binary.parent.name}/{binary.name}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def pixel_stddev(image: QImage) -> float:
    if image.isNull() or image.width() < 2 or image.height() < 2:
        return 0.0
    rgb = image.convertToFormat(QImage.Format.Format_RGB32)
    stride = int(rgb.bytesPerLine())
    raw = bytes(rgb.constBits())[: stride * rgb.height()]
    w, h = rgb.width(), rgb.height()
    sx = max(1, w // 180)
    sy = max(1, h // 110)
    total = 0.0
    sq_total = 0.0
    count = 0
    for y in range(0, h, sy):
        row = y * stride
        for x in range(0, w, sx):
            i = row + x * 4
            b, g, r = raw[i], raw[i + 1], raw[i + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            total += luma
            sq_total += luma * luma
            count += 1
    if count < 2:
        return 0.0
    mean = total / count
    variance = max(0.0, sq_total / count - mean * mean)
    return math.sqrt(variance)


def is_non_blank(image: QImage, min_stddev: float = 5.0, min_side: int = 64) -> bool:
    if image.isNull() or image.width() < min_side or image.height() < min_side:
        return False
    return pixel_stddev(image) >= min_stddev


def make_manifest_entry(
    *,
    file_path: Path,
    rel_file: str,
    lang: str,
    theme: str,
    scale: float,
    screen: str,
    source_binary: str,
    build_sha: str,
    check_start_ok: bool,
) -> dict[str, Any]:
    expected_rel = image_rel_path(lang, theme, screen)
    if rel_file != expected_rel:
        raise ValueError(f"manifest rel path {rel_file!r} != {expected_rel!r}")
    image = QImage(str(file_path))
    if image.isNull():
        raise ValueError(f"not a readable image: {file_path}")
    raw = file_path.read_bytes()
    non_blank = is_non_blank(image)
    return {
        "file": rel_file,
        "lang": lang,
        "theme": theme,
        "scale": float(scale),
        "screen": screen,
        "width": int(image.width()),
        "height": int(image.height()),
        "bytes": len(raw),
        "sha256": sha256_bytes(raw),
        "source_binary": source_binary,
        "source_binary_build_sha": build_sha,
        "check_start_ok": bool(check_start_ok),
        "non_blank": non_blank,
        "stddev": round(pixel_stddev(image), 3),
    }


def build_manifest(
    entries: Sequence[dict[str, Any]],
    *,
    source_binary: str,
    source_binary_sha256: str,
    build_sha: str,
    check_start_output: str,
    scale: float,
    themes: Sequence[str],
    langs: Sequence[str],
    screens: Sequence[str],
) -> dict[str, Any]:
    ordered = sorted(entries, key=lambda e: (str(e["lang"]), str(e["theme"]), str(e["screen"])))
    return {
        "format": MANIFEST_FORMAT,
        "version": MANIFEST_VERSION,
        "source_binary": source_binary,
        "source_binary_sha256": source_binary_sha256,
        "source_binary_build_sha": build_sha,
        "check_start_ok": True,
        "check_start_output": check_start_output,
        "client_library_free": True,
        "scale": float(scale),
        "themes": list(themes),
        "langs": list(langs),
        "screens": list(screens),
        "total_bytes": sum(int(e["bytes"]) for e in ordered),
        "images": [dict(e) for e in ordered],
    }


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    path.write_text(text, encoding="utf-8")


def _entry_paths_and_meta(
    item: object, idx: int, root: Path
) -> tuple[Path, str, int, int, int, str]:
    if not isinstance(item, dict):
        raise ValueError(f"entry {idx} is not an object")
    entry = cast(dict[str, Any], item)
    for key in REQUIRED_ENTRY_KEYS:
        if key not in entry:
            raise ValueError(f"entry {idx} missing key {key}")
    if entry["check_start_ok"] is not True or entry["non_blank"] is not True:
        raise ValueError(f"entry flags false at index {idx}")
    rel = entry["file"]
    if not isinstance(rel, str):
        raise ValueError(f"entry {idx} file not a string")
    target = safe_join(root, rel)
    w, h, size, sha = entry["width"], entry["height"], entry["bytes"], entry["sha256"]
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (w, h, size)):
        raise ValueError(f"entry integer field type wrong for {rel}")
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        raise ValueError(f"bad sha256 field for {rel}")
    return target, rel, int(w), int(h), int(size), sha


def _verify_entry(
    item: object,
    idx: int,
    root: Path,
    expected_build_sha: str | None,
) -> int:
    target, rel, w, h, size, sha = _entry_paths_and_meta(item, idx, root)
    if not target.is_file() or target.is_symlink():
        raise ValueError(f"entry file missing or symlink: {rel}")
    raw = target.read_bytes()
    if len(raw) != size or size <= 0 or sha256_bytes(raw) != sha:
        raise ValueError(f"size or sha256 mismatch for {rel}")
    image = QImage(str(target))
    if image.isNull() or image.width() != w or image.height() != h:
        raise ValueError(f"dimensions mismatch for {rel}")
    if not is_non_blank(image):
        raise ValueError(f"blank image rejected: {rel}")
    entry_map = cast(dict[str, Any], item)
    if (
        expected_build_sha is not None
        and entry_map["source_binary_build_sha"] != expected_build_sha
    ):
        raise ValueError(f"entry build sha mismatch for {rel}")
    return size


def verify_manifest(
    manifest_path: Path,
    *,
    expected_build_sha: str | None = None,
    max_total_bytes: int | None = None,
) -> dict[str, Any]:
    parsed: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("manifest root must be an object")
    manifest = cast(dict[str, Any], parsed)
    if manifest.get("format") != MANIFEST_FORMAT:
        raise ValueError("manifest format tag mismatch")
    if manifest.get("check_start_ok") is not True:
        raise ValueError("manifest check_start_ok is not true")
    build_sha = manifest.get("source_binary_build_sha")
    if not isinstance(build_sha, str) or not build_sha:
        raise ValueError("manifest build sha missing")
    if expected_build_sha is not None and build_sha != expected_build_sha:
        raise ValueError(f"manifest build sha {build_sha} != {expected_build_sha}")
    raw_entries = manifest.get("images")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("manifest images list empty")
    items = list(cast(list[object], raw_entries))
    root = manifest_path.parent.resolve()
    total = sum(_verify_entry(it, i, root, expected_build_sha) for i, it in enumerate(items))
    if max_total_bytes is not None and total > max_total_bytes:
        raise ValueError(f"screenshot budget exceeded: {total} > {max_total_bytes}")
    if manifest.get("total_bytes") != total:
        raise ValueError("manifest total_bytes does not match sum of entries")
    return manifest


def parse_wmctrl_windows(text: str) -> list[WindowInfo]:
    out: list[WindowInfo] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 4)
        if len(parts) < 4 or not parts[0].lower().startswith("0x"):
            continue
        try:
            wid = int(parts[0], 16)
            desktop = int(parts[1])
            pid = int(parts[2])
        except ValueError:
            continue
        host = parts[3] if len(parts) >= 4 else ""
        title = parts[4] if len(parts) >= 5 else ""
        out.append(WindowInfo(wid=wid, desktop=desktop, pid=pid, host=host, title=title))
    return out


def windows_for_pids(
    windows: Sequence[WindowInfo],
    pids: set[int],
    *,
    title: str | None = None,
) -> list[WindowInfo]:
    out: list[WindowInfo] = []
    for w in windows:
        if w.pid not in pids:
            continue
        if title is not None and w.title != title:
            continue
        out.append(w)
    return out


def _proc_ppids() -> dict[int, int]:
    mapping: dict[int, int] = {}
    proc_dir = Path("/proc")
    if not proc_dir.is_dir():
        return mapping
    for entry in proc_dir.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "stat").read_text(encoding="ascii")
            close_paren = text.rfind(")")
            rest = text[close_paren + 2 :].split()
            if close_paren < 0 or len(rest) < 2:
                continue
            pid = int(entry.name)
            mapping[pid] = int(rest[1])
        except (OSError, ValueError, IndexError):
            continue
    return mapping


def child_pids(root_pid: int) -> set[int]:
    ppids = _proc_ppids()
    if not ppids:
        return {root_pid}
    children_of: dict[int, list[int]] = {}
    for pid, ppid in ppids.items():
        children_of.setdefault(ppid, []).append(pid)
    pids = {root_pid}
    queue = [root_pid]
    while queue:
        cur = queue.pop()
        for ch in children_of.get(cur, ()):
            if ch not in pids:
                pids.add(ch)
                queue.append(ch)
    return pids


def find_client_bundle(root: Path | None = None) -> Path:
    bases = (
        [root]
        if root is not None
        else [ROOT / "build" / "release", ROOT.parent / "ProtoBench" / "build" / "release"]
    )
    candidates: list[Path] = []
    for base in bases:
        if not base.is_dir():
            continue
        for folder in sorted(base.glob("ProtoBench-*")):
            exe = folder / "ProtoBench"
            if exe.is_file():
                try:
                    check_client_bundle(exe)
                except ValueError:
                    continue
                candidates.append(exe.resolve())
    if not candidates:
        raise FileNotFoundError("no Client PyInstaller bundle found under build/release")
    return candidates[0]


def check_client_bundle(binary: Path) -> None:
    if not binary.is_file():
        raise ValueError(f"binary not found: {binary}")
    lib_dir = binary.parent / "_internal" / "protobench" / "resources" / "library"
    for name in ("manifest.json", "programs_manifest.json"):
        if (lib_dir / name).exists():
            raise ValueError(f"refusing library manifest {name} in public Client screenshots")


def demo_protocol_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {
            "id": "demo_meter",
            "name": "Demo Bench Meter",
            "version": "1.0.0",
            "byte_order": "big",
            "encoding": "ascii",
            "description": "Synthetic bench meter protocol for manual examples",
        },
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "sync", "kind": "const", "bytes": "AA"},
                    {"id": "cmd", "kind": "code"},
                    {
                        "id": "len",
                        "kind": "length",
                        "size": 1,
                        "range": {"from": "cmd", "to": "body"},
                    },
                    {"id": "body", "kind": "payload"},
                    {
                        "id": "crc",
                        "kind": "checksum",
                        "algorithm": "CRC-8/SMBUS",
                        "range": {"from": "cmd", "to": "body"},
                    },
                ]
            },
            "receive": {"mode": "fixed", "size": 4},
            "timing": {"response_timeout_ms": 300, "retries": 1},
        },
        "tables": [
            {
                "id": "status_codes",
                "name": "Status codes",
                "entries": [
                    {"id": "ok", "name": "OK", "value": 0},
                    {"id": "sensor_fault", "name": "Sensor fault", "value": 1},
                ],
            }
        ],
        "commands": [
            {
                "id": "read_temp",
                "name": "Read temperature",
                "code": "04",
                "params": [{"id": "channel", "type": "u8", "default": 1, "min": 1, "max": 16}],
                "payload": [
                    {"id": "chan_field", "kind": "field", "type": "u8", "param": "channel"}
                ],
                "example": {"channel": 2},
                "response": {
                    "match": {"mode": "echo"},
                    "layout": {
                        "blocks": [
                            {"id": "rc", "kind": "code"},
                            {
                                "id": "temp",
                                "kind": "field",
                                "type": "i16",
                                "scale": 0.1,
                                "unit": "C",
                            },
                            {
                                "id": "status",
                                "kind": "field",
                                "type": "u8",
                                "table": "status_codes",
                            },
                        ]
                    },
                },
            },
            {
                "id": "set_point",
                "name": "Set setpoint",
                "code": "05",
                "params": [
                    {
                        "id": "target",
                        "type": "i16",
                        "default": 250,
                        "min": -100,
                        "max": 500,
                    }
                ],
                "payload": [
                    {"id": "target_field", "kind": "field", "type": "i16", "param": "target"}
                ],
                "overrides": {
                    "layout": [
                        {
                            "id": "crc_modbus",
                            "op": "set",
                            "block": "crc",
                            "props": {"algorithm": "CRC-16/MODBUS"},
                        }
                    ]
                },
                "response": {
                    "match": {"mode": "fixed", "offset": 0, "bytes": "85"},
                    "layout": {
                        "blocks": [
                            {"id": "ack_mark", "kind": "const", "bytes": "85"},
                            {"id": "result", "kind": "field", "type": "u16"},
                            {"id": "status", "kind": "field", "type": "u8"},
                        ]
                    },
                },
            },
        ],
    }


def load_locale(lang: str) -> dict[str, Any]:
    path = ROOT / "src" / "protobench" / "resources" / "locales" / f"{lang}.toml"
    data: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    return data


def seed_settings(
    settings_path: Path,
    *,
    lang: str,
    theme: str,
    demo_protocol: Path,
) -> None:
    from protobench.application.settings import app_keys as ak
    from protobench.application.settings.facade import Settings
    from protobench.infrastructure.settings_qt import QSettingsStore

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    actions_data = tomllib.loads(
        (ROOT / "src" / "protobench" / "resources" / "actions.toml").read_text(encoding="utf-8")
    )
    action_ids = [k for k, v in actions_data.items() if isinstance(v, dict) and "label" in v]
    reg = ak.build_registry(lang, action_ids)
    store = QSettingsStore(settings_path)
    settings = Settings(store, reg)
    locale = load_locale(lang)
    sess_name = str(locale["session"]["default_name"]).format(number=1)
    settings.set(ak.THEME, theme)
    settings.set(ak.language_key(lang), lang)
    settings.set(ak.SESSION_NAMES, (sess_name,))
    settings.set(ak.SESSION_AUTO_NUMBERS, ("1",))
    settings.set(ak.SESSION_CURRENT, 0)
    settings.set(ak.PROTOCOL_PATHS[0], str(demo_protocol.resolve()))
    settings.set(ak.PROGRAM_SPLIT, 48)
    settings.set(ak.CONFIRM_EXIT, False)
    settings.sync()
    store.sync()


def point_in_rect(px: int, py: int, rect: Rect, margin: int = 2) -> bool:
    return (
        rect.x + margin <= px <= rect.x + rect.w - margin
        and rect.y + margin <= py <= rect.y + rect.h - margin
    )


class AtspiClient:
    """Small typed wrapper around libatspi client calls via ctypes."""

    def __init__(self) -> None:
        lib_path = ctypes.util.find_library("atspi") or "libatspi.so.0"
        glib_path = ctypes.util.find_library("glib-2.0") or "libglib-2.0.so.0"
        self._lib = ctypes.CDLL(lib_path)
        self._glib = ctypes.CDLL(glib_path)
        gobject_path = ctypes.util.find_library("gobject-2.0") or "libgobject-2.0.so.0"
        self._gobj = ctypes.CDLL(gobject_path)
        self._gobj.g_object_unref.argtypes = [ctypes.c_void_p]
        self._bind()
        self._lib.atspi_init()

    def _bind(self) -> None:
        lib = self._lib
        lib.atspi_init.restype = ctypes.c_int
        lib.atspi_get_desktop.argtypes = [ctypes.c_int]
        lib.atspi_get_desktop.restype = ctypes.c_void_p
        lib.atspi_accessible_get_child_count.argtypes = [ctypes.c_void_p]
        lib.atspi_accessible_get_child_count.restype = ctypes.c_int
        lib.atspi_accessible_get_child_at_index.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.atspi_accessible_get_child_at_index.restype = ctypes.c_void_p
        lib.atspi_accessible_get_name.argtypes = [ctypes.c_void_p]
        lib.atspi_accessible_get_name.restype = ctypes.c_void_p
        lib.atspi_accessible_get_role_name.argtypes = [ctypes.c_void_p]
        lib.atspi_accessible_get_role_name.restype = ctypes.c_void_p
        lib.atspi_accessible_get_process_id.argtypes = [ctypes.c_void_p]
        lib.atspi_accessible_get_process_id.restype = ctypes.c_int
        lib.atspi_accessible_get_component.argtypes = [ctypes.c_void_p]
        lib.atspi_accessible_get_component.restype = ctypes.c_void_p
        lib.atspi_component_get_extents.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.atspi_component_get_extents.restype = ctypes.c_void_p
        lib.atspi_rect_free.argtypes = [ctypes.c_void_p]
        lib.atspi_component_grab_focus.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.atspi_component_grab_focus.restype = ctypes.c_int
        lib.atspi_accessible_get_action.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.atspi_accessible_get_action.restype = ctypes.c_void_p
        lib.atspi_action_do_action.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        lib.atspi_action_do_action.restype = ctypes.c_int
        lib.atspi_accessible_get_selection.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.atspi_accessible_get_selection.restype = ctypes.c_void_p
        lib.atspi_selection_select_child.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
        ]
        lib.atspi_selection_select_child.restype = ctypes.c_int
        self._glib.g_free.argtypes = [ctypes.c_void_p]

    def _take_str(self, ptr: int) -> str:
        addr = int(ptr or 0)
        if not addr:
            return ""
        try:
            return ctypes.string_at(addr).decode("utf-8", errors="replace")
        finally:
            self._glib.g_free(ctypes.c_void_p(addr))

    def name(self, node: int) -> str:
        return self._take_str(int(self._lib.atspi_accessible_get_name(ctypes.c_void_p(node)) or 0))

    def role(self, node: int) -> str:
        return self._take_str(
            int(self._lib.atspi_accessible_get_role_name(ctypes.c_void_p(node)) or 0)
        )

    def process_id(self, node: int) -> int:
        return int(self._lib.atspi_accessible_get_process_id(ctypes.c_void_p(node)))

    def app_root(self, pid: int) -> int | None:
        desktop = int(self._lib.atspi_get_desktop(0) or 0)
        if not desktop:
            return None
        count = int(self._lib.atspi_accessible_get_child_count(ctypes.c_void_p(desktop)))
        for i in range(min(count, 100)):
            app = int(
                self._lib.atspi_accessible_get_child_at_index(ctypes.c_void_p(desktop), i) or 0
            )
            if app and self.name(app) == "ProtoBench" and self.process_id(app) == pid:
                return app
        return None

    def _child_handles(self, node: int) -> list[int]:
        raw_count = int(self._lib.atspi_accessible_get_child_count(ctypes.c_void_p(node)))
        count = max(0, min(raw_count, 400))
        out: list[int] = []
        for i in range(count):
            ch = int(self._lib.atspi_accessible_get_child_at_index(ctypes.c_void_p(node), i) or 0)
            if ch:
                out.append(ch)
        return out

    def snapshot(self, root: int, max_depth: int = 16) -> list[NodeInfo]:
        out: list[NodeInfo] = []
        stack: list[tuple[int, int]] = [(root, 0)]
        while stack:
            node, depth = stack.pop()
            out.append(NodeInfo(handle=node, name=self.name(node), role=self.role(node)))
            if depth < max_depth:
                children = self._child_handles(node)
                for child in reversed(children):
                    stack.append((child, depth + 1))
        return out

    def grab_focus(self, node: int) -> bool:
        comp = int(self._lib.atspi_accessible_get_component(ctypes.c_void_p(node)) or 0)
        if not comp:
            return False
        return bool(self._lib.atspi_component_grab_focus(ctypes.c_void_p(comp), None))

    def do_default_action(self, node: int) -> bool:
        action = int(self._lib.atspi_accessible_get_action(ctypes.c_void_p(node), None) or 0)
        if not action:
            return False
        ok = bool(self._lib.atspi_action_do_action(ctypes.c_void_p(action), 0, None))
        self._gobj.g_object_unref(ctypes.c_void_p(action))
        return ok

    def select_table_child(self, table: int, child_index: int) -> bool:
        sel = int(self._lib.atspi_accessible_get_selection(ctypes.c_void_p(table), None) or 0)
        if not sel:
            return False
        ok = bool(self._lib.atspi_selection_select_child(ctypes.c_void_p(sel), child_index, None))
        self._gobj.g_object_unref(ctypes.c_void_p(sel))
        return ok

    def extents(self, node: int) -> Rect | None:
        comp = int(self._lib.atspi_accessible_get_component(ctypes.c_void_p(node)) or 0)
        if not comp:
            return None
        ptr = int(self._lib.atspi_component_get_extents(ctypes.c_void_p(comp), 0) or 0)
        if not ptr:
            return None
        try:
            vals = (ctypes.c_int * 4).from_address(ptr)
            x, y, w, h = int(vals[0]), int(vals[1]), int(vals[2]), int(vals[3])
            if w <= 0 or h <= 0:
                return None
            return Rect(x, y, w, h)
        finally:
            self._lib.atspi_rect_free(ctypes.c_void_p(ptr))


class X11Input:
    """Minimal Xlib/XTest sender on our own child window geometry."""

    def __init__(self, display: str) -> None:
        x11_path = ctypes.util.find_library("X11") or "libX11.so.6"
        xtst_path = ctypes.util.find_library("Xtst") or "libXtst.so.6"
        self._x11 = ctypes.CDLL(x11_path)
        self._xtst = ctypes.CDLL(xtst_path)
        self._bind()
        self._dpy = int(self._x11.XOpenDisplay(display.encode("utf-8")) or 0)
        if not self._dpy:
            raise RuntimeError(f"cannot open X display {display}")

    def _bind(self) -> None:
        x = self._x11
        t = self._xtst
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XCloseDisplay.restype = ctypes.c_int
        x.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x.XStringToKeysym.restype = ctypes.c_ulong
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XKeysymToKeycode.restype = ctypes.c_uint
        x.XFlush.argtypes = [ctypes.c_void_p]
        t.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_bool,
            ctypes.c_ulong,
        ]
        t.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        t.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_bool,
            ctypes.c_ulong,
        ]

    def close(self) -> None:
        if self._dpy:
            self._x11.XCloseDisplay(ctypes.c_void_p(self._dpy))
            self._dpy = 0

    def _keycode(self, sym: str) -> int:
        code = int(self._x11.XStringToKeysym(sym.encode("ascii")))
        if not code:
            raise ValueError(f"unknown X keysym: {sym}")
        return int(self._x11.XKeysymToKeycode(ctypes.c_void_p(self._dpy), code))

    def press_combo(self, *syms: str) -> None:
        codes = [self._keycode(s) for s in syms]
        for c in codes:
            self._xtst.XTestFakeKeyEvent(ctypes.c_void_p(self._dpy), c, True, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.05)
        for c in reversed(codes):
            self._xtst.XTestFakeKeyEvent(ctypes.c_void_p(self._dpy), c, False, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.12)

    def type_ascii(self, text: str) -> None:
        for ch in text:
            if ord(ch) > 127:
                raise ValueError("type_ascii accepts ASCII only")
            sym = b"space" if ch == " " else ch.encode("ascii")
            ksym = int(self._x11.XStringToKeysym(sym))
            kc = int(self._x11.XKeysymToKeycode(ctypes.c_void_p(self._dpy), ksym))
            self._xtst.XTestFakeKeyEvent(ctypes.c_void_p(self._dpy), kc, True, 0)
            self._xtst.XTestFakeKeyEvent(ctypes.c_void_p(self._dpy), kc, False, 0)
            self._x11.XFlush(ctypes.c_void_p(self._dpy))
            time.sleep(0.025)
        time.sleep(0.1)

    def move_to(self, x: int, y: int) -> None:
        self._xtst.XTestFakeMotionEvent(ctypes.c_void_p(self._dpy), -1, x, y, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))

    def click(self, x: int, y: int) -> None:
        self.move_to(x, y)
        time.sleep(0.05)
        self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), 1, True, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.04)
        self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), 1, False, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.15)

    def wheel(self, x: int, y: int, button: int = 5, count: int = 3) -> None:
        self.move_to(x, y)
        time.sleep(0.05)
        for _ in range(count):
            self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), button, True, 0)
            self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), button, False, 0)
            self._x11.XFlush(ctypes.c_void_p(self._dpy))
            time.sleep(0.05)

    def drag(self, x0: int, y0: int, x1: int, y1: int, steps: int = 14) -> None:
        self.move_to(x0, y0)
        time.sleep(0.08)
        self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), 1, True, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.1)
        for i in range(1, steps + 1):
            xi = x0 + (x1 - x0) * i // steps
            yi = y0 + (y1 - y0) * i // steps
            self.move_to(xi, yi)
            time.sleep(0.02)
        time.sleep(0.08)
        self._xtst.XTestFakeButtonEvent(ctypes.c_void_p(self._dpy), 1, False, 0)
        self._x11.XFlush(ctypes.c_void_p(self._dpy))
        time.sleep(0.25)


def _xwininfo_values(wid: int, env: dict[str, str]) -> dict[str, str]:
    proc = subprocess.run(
        ["xwininfo", "-id", str(wid)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        return {}
    vals: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            vals[k.strip()] = v.strip()
    return vals


def window_client_rect(wid: int, env: dict[str, str]) -> Rect | None:
    vals = _xwininfo_values(wid, env)
    try:
        if vals.get("Map State") != "IsViewable":
            return None
        return Rect(
            int(vals.get("Absolute upper-left X", "0")),
            int(vals.get("Absolute upper-left Y", "0")),
            int(vals.get("Width", "0")),
            int(vals.get("Height", "0")),
        )
    except ValueError:
        return None


def find_main_window(pid: int, env: dict[str, str]) -> int:
    proc = subprocess.run(
        ["wmctrl", "-l", "-p"], env=env, capture_output=True, text=True, timeout=10
    )
    windows = parse_wmctrl_windows(proc.stdout)
    pids = child_pids(pid)
    own = windows_for_pids(windows, pids)
    best: int | None = None
    best_area = -1
    for info in own:
        rect = window_client_rect(info.wid, env)
        if rect is None or rect.w < 800 or rect.h < 500:
            continue
        area = rect.w * rect.h
        if area > best_area:
            best_area = area
            best = info.wid
    if best is None:
        raise RuntimeError(f"no visible main window for child pid {pid}")
    return best


def find_first_node(
    nodes: Sequence[NodeInfo],
    label: str | None = None,
    roles: Sequence[str] | None = None,
) -> list[NodeInfo]:
    out: list[NodeInfo] = []
    for n in nodes:
        if label is not None and n.name != label:
            continue
        if roles is not None and n.role not in roles:
            continue
        out.append(n)
    return out


def capture_window_jpeg(
    wid: int,
    out_path: Path,
    *,
    quality: int,
    display: str,
    root_size: tuple[int, int],
) -> tuple[int, int, float]:
    env = dict(os.environ, DISPLAY=display, QT_QPA_PLATFORM="xcb")
    rect = window_client_rect(wid, env)
    if rect is None:
        raise RuntimeError(f"window {wid} not viewable at capture time")
    root_w, root_h = root_size
    image: QImage | None = None
    last_err = ""
    for _ in range(4):
        xwd = subprocess.run(
            ["xwd", "-silent", "-id", str(wid)],
            capture_output=True,
            timeout=15,
        )
        if xwd.returncode == 0 and xwd.stdout:
            conv = subprocess.run(
                ["convert", "xwd:-", "png:-"],
                input=xwd.stdout,
                capture_output=True,
                timeout=15,
            )
            candidate = QImage.fromData(conv.stdout)
            if not candidate.isNull():
                image = candidate.convertToFormat(QImage.Format.Format_RGB32)
                break
        last_err = xwd.stderr.decode("utf-8", errors="replace").strip()[:200]
        time.sleep(0.4)
    if image is None:
        raise RuntimeError(f"xwd/convert failed for {wid}: {last_err}")

    x0 = max(0, -rect.x)
    y0 = max(0, -rect.y)
    cw = min(image.width() - x0, rect.w - x0, root_w - max(0, rect.x))
    ch = min(image.height() - y0, rect.h - y0, root_h - max(0, rect.y))
    if cw <= 0 or ch <= 0:
        raise RuntimeError(f"window {wid} outside root screen bounds")
    if x0 or y0 or cw != image.width() or ch != image.height():
        image = image.copy(x0, y0, cw, ch).convertToFormat(QImage.Format.Format_RGB32)
    if not is_non_blank(image):
        raise RuntimeError(f"captured window is blank ({image.width()}x{image.height()})")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    writer = QImageWriter(str(out_path), b"JPG")
    writer.setQuality(quality)
    if not writer.write(image):
        raise RuntimeError(f"failed to write JPEG {out_path}: {writer.errorString()}")
    reread = QImage(str(out_path))
    if not is_non_blank(reread):
        raise RuntimeError(f"saved JPEG failed non-blank check: {out_path}")
    return image.width(), image.height(), pixel_stddev(reread)


def check_start(binary: Path, display: str) -> tuple[bool, str]:
    env = dict(os.environ, DISPLAY=display)
    env.pop("QT_QPA_PLATFORM", None)
    proc = subprocess.run(
        [str(binary), "--check-start"],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    text = (proc.stdout + proc.stderr).strip()
    ok = proc.returncode == 0 and "CHECK-START OK" in text
    line = next((ln.strip() for ln in proc.stdout.splitlines() if "CHECK-START" in ln), "")
    fallback = text.splitlines()[-1] if text else f"exit={proc.returncode}"
    return ok, (line or fallback)


def _stop_child(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def write_archive(
    src_dir: Path, archive_path: Path, extra_files: dict[str, Path] | None = None
) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "w:gz") as tf:
        for item in sorted(src_dir.rglob("*")):
            if item.is_file() and not item.is_symlink():
                tf.add(item, arcname=str(item.relative_to(src_dir)))
        for arcname, path in (extra_files or {}).items():
            if path.is_file():
                tf.add(path, arcname=arcname)


class ScreenRunner:
    def __init__(
        self,
        *,
        binary: Path,
        out_dir: Path,
        display: str,
        scale: float,
        quality: int,
        build_sha: str,
        check_line: str,
    ) -> None:
        self.binary = binary
        self.out_dir = out_dir
        self.display = display
        self.scale = scale
        self.quality = quality
        self.build_sha = build_sha
        self.check_line = check_line
        self.root_size = self._root_dimensions()

    def _root_dimensions(self) -> tuple[int, int]:
        env = dict(os.environ, DISPLAY=self.display)
        proc = subprocess.run(
            ["xwininfo", "-root"], env=env, capture_output=True, text=True, timeout=10
        )
        w = h = 0
        for line in proc.stdout.splitlines():
            if "Width:" in line:
                w = int(line.split(":", 1)[1].strip())
            elif "Height:" in line:
                h = int(line.split(":", 1)[1].strip())
        return (w or 1920, h or 1080)

    def run_matrix(
        self,
        themes: Sequence[str],
        langs: Sequence[str],
        screens: Sequence[str],
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="pbdemo_") as tmp:
            base_tmp = Path(tmp)
            demo_path = base_tmp / "demo_meter.json"
            demo_path.write_text(
                json.dumps(demo_protocol_tree(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            for lang in langs:
                for theme in themes:
                    subset_dir = base_tmp / f"{lang}_{theme}"
                    subset_dir.mkdir(parents=True, exist_ok=True)
                    got = self._capture_pair(lang, theme, demo_path, subset_dir, screens)
                    entries.extend(got)
        return entries

    def _capture_pair(
        self,
        lang: str,
        theme: str,
        demo_path: Path,
        pair_tmp: Path,
        screens: Sequence[str],
    ) -> list[dict[str, Any]]:
        settings_path = pair_tmp / "settings.ini"
        seed_settings(settings_path, lang=lang, theme=theme, demo_protocol=demo_path)
        xdg_dir = pair_tmp / "xdg"
        xdg_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update(
            {
                "DISPLAY": self.display,
                "QT_QPA_PLATFORM": "xcb",
                "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",
                "XDG_CONFIG_HOME": str(xdg_dir),
            }
        )
        env.pop("TMPDIR", None)
        if self.scale != 1.0:
            env["QT_SCALE_FACTOR"] = f"{self.scale:g}"
        else:
            env.pop("QT_SCALE_FACTOR", None)

        proc = subprocess.Popen(
            [str(self.binary), "--settings-file", str(settings_path)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        atspi = AtspiClient()
        xin = X11Input(self.display)
        entries: list[dict[str, Any]] = []
        try:
            root = self._wait_app_root(atspi, proc)
            self._prepare_window(proc.pid, env)
            wid = find_main_window(proc.pid, env)
            win_env = dict(env, DISPLAY=self.display)
            locale = load_locale(lang)
            state = _FlowState(
                wid=wid,
                root=root,
                atspi=atspi,
                xin=xin,
                env=win_env,
                locale=locale,
                lang=lang,
                theme=theme,
                settings_path=settings_path,
            )
            handlers: dict[str, Callable[[_FlowState], None]] = {
                "start": self._screen_start,
                "protocol": self._screen_protocol,
                "connection": self._screen_connection,
                "programs": self._screen_programs,
                "exchange": self._screen_exchange,
                "plots": self._screen_plots,
            }
            order = [s for s in SCREEN_NAMES if s in screens]
            for screen in order:
                handlers[screen](state)
                self._activate(state)
                rel = image_rel_path(lang, theme, screen)
                target = safe_join(self.out_dir, rel)
                w, h, stddev = capture_window_jpeg(
                    state.wid,
                    target,
                    quality=self.quality,
                    display=self.display,
                    root_size=self.root_size,
                )
                entry = make_manifest_entry(
                    file_path=target,
                    rel_file=rel,
                    lang=lang,
                    theme=theme,
                    scale=self.scale,
                    screen=screen,
                    source_binary=binary_label(self.binary),
                    build_sha=self.build_sha,
                    check_start_ok=True,
                )
                entry["stddev"] = round(stddev, 3)
                entries.append(entry)
                size_b = target.stat().st_size
                print(f"SHOT {lang}/{theme}/{screen} {w}x{h} {size_b}B", flush=True)
        finally:
            xin.close()
            _stop_child(proc)
        if len(screens) > 1 and "connection" in screens and "exchange" in screens:
            c1 = self.out_dir / image_rel_path(lang, theme, "connection")
            c2 = self.out_dir / image_rel_path(lang, theme, "exchange")
            if sha256_file(c1) == sha256_file(c2):
                raise RuntimeError(f"exchange screenshot duplicated connection for {lang}/{theme}")
        return entries

    @staticmethod
    def _wait_app_root(atspi: AtspiClient, proc: subprocess.Popen[bytes]) -> int:
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"child exited early with code {proc.returncode}")
            root = atspi.app_root(proc.pid)
            if root:
                time.sleep(2.0)
                return root
            time.sleep(0.25)
        raise RuntimeError("AT-SPI application node for child did not appear in time")

    def _prepare_window(self, pid: int, env: dict[str, str]) -> None:
        wid = find_main_window(pid, env)
        hex_id = hex(wid)
        subprocess.run(
            ["wmctrl", "-i", "-r", hex_id, "-b", "remove,maximized_vert,maximized_horz"],
            env=env,
            timeout=10,
            capture_output=True,
        )
        size = "1520,940" if self.scale == 1.0 else "1920,1160"
        subprocess.run(
            ["wmctrl", "-i", "-r", hex_id, "-e", f"0,0,0,{size}"],
            env=env,
            timeout=10,
            capture_output=True,
        )
        subprocess.run(["wmctrl", "-i", "-a", hex_id], env=env, timeout=10, capture_output=True)
        time.sleep(0.8)

    @staticmethod
    def _activate(state: _FlowState) -> None:
        subprocess.run(
            ["wmctrl", "-i", "-a", hex(state.wid)], env=state.env, timeout=10, capture_output=True
        )
        time.sleep(0.2)

    def _ensure_dock(self, state: _FlowState, visible: bool) -> None:
        if state.dock_visible != visible:
            self._activate(state)
            state.xin.press_combo("Control_L", "j")
            time.sleep(0.6)
            state.dock_visible = visible

    def _ext(self, state: _FlowState, node: int) -> Rect | None:
        r = state.atspi.extents(node)
        if r is None:
            return None
        f = self.scale
        return Rect(
            int(round(r.x * f)), int(round(r.y * f)), int(round(r.w * f)), int(round(r.h * f))
        )

    def _client_rect(self, state: _FlowState) -> Rect:
        rect = window_client_rect(state.wid, state.env)
        return rect or Rect(0, 0, 1520, 940)

    def _click_safe(self, state: _FlowState, node: int) -> bool:
        rect = self._ext(state, node)
        if rect is None:
            return False
        cx = rect.x + max(2, rect.w // 2)
        cy = rect.y + max(2, rect.h // 2)
        if not point_in_rect(cx, cy, self._client_rect(state), margin=3):
            return False
        state.xin.click(cx, cy)
        return True

    def _snap(self, state: _FlowState) -> list[NodeInfo]:
        return state.atspi.snapshot(state.root)

    def _click_button(
        self,
        state: _FlowState,
        label: str,
        roles: Sequence[str] = ("push button", "check box"),
    ) -> bool:
        for n in find_first_node(self._snap(state), label, roles):
            if state.atspi.do_default_action(n.handle):
                time.sleep(0.15)
                return True
            if self._click_safe(state, n.handle):
                return True
        return False

    def _screen_start(self, state: _FlowState) -> None:
        self._ensure_dock(state, True)
        state.xin.press_combo("Alt_L", "1")
        time.sleep(0.5)

    def _screen_protocol(self, state: _FlowState) -> None:
        prefix = str(state.locale["editor"]["bytes"]).split("{")[0]
        self._activate(state)
        state.xin.press_combo("Alt_L", "2")
        time.sleep(1.0)
        row_cells: list[tuple[int, int]] = []
        for n in find_first_node(self._snap(state), "Read temperature", ("table cell",)):
            r = self._ext(state, n.handle)
            if r is not None and r.w > 40 and r.h > 10:
                row_cells.append((r.x, n.handle))
        if row_cells:
            _, handle = min(row_cells)
            if self._click_safe(state, handle):
                state.xin.press_combo("Home")
                time.sleep(0.3)
        self._ensure_dock(state, False)
        time.sleep(0.4)
        labels = [n for n in self._snap(state) if n.role == "label" and n.name.startswith(prefix)]
        fy = self._node_y(state, labels[0].handle) if labels else 640
        if self.scale == 1.0:
            self._expand_protocol_blocks(state, fy)
            self._select_crc_card(state, fy)
            win = self._client_rect(state)
            state.xin.wheel(win.x + int(win.w * 0.5), win.y + int(win.h * 0.72), button=5, count=4)
            time.sleep(0.5)

    def _expand_protocol_blocks(self, state: _FlowState, fy: int) -> None:
        win = self._client_rect(state)
        target_y = win.y + int(win.h * 0.30)
        cy0 = self._crc_y(state, fy)
        drag_x = win.x + int(win.w * 0.52)
        for dy in (12, 16, 20, 8, 24):
            handle_y = fy - dy
            if point_in_rect(drag_x, handle_y, win):
                state.xin.drag(drag_x, handle_y, drag_x, max(win.y + 140, target_y))
            time.sleep(0.4)
            if self._crc_y(state, fy) < cy0 - 50:
                break

    def _select_crc_card(self, state: _FlowState, fy: int) -> None:
        win = self._client_rect(state)
        for c in find_first_node(self._snap(state), "crc", ("list item",)):
            r = self._ext(state, c.handle)
            if r is None:
                continue
            if not (win.y + 250 < r.y < win.y + int(win.h * 0.75)):
                continue
            if 40 < r.w < 600 and 40 < r.h < 130:
                self._click_safe(state, c.handle)
                time.sleep(0.4)
                return

    def _node_y(self, state: _FlowState, handle: int) -> int:
        r = self._ext(state, handle)
        return r.y if r is not None else 640

    def _crc_y(self, state: _FlowState, fallback: int) -> int:
        for c in find_first_node(self._snap(state), "crc", ("list item",)):
            r = self._ext(state, c.handle)
            if r is not None and r.w > 40:
                return r.y
        return fallback

    def _open_example(self, state: _FlowState) -> None:
        label = str(state.locale["start"]["example_button"])
        self._ensure_dock(state, True)
        state.xin.press_combo("Alt_L", "1")
        time.sleep(0.7)
        if not self._click_button(state, label, ("push button",)):
            raise RuntimeError("start example button not clickable")
        prog_file = state.settings_path.parent / "examples" / "photometer_program.json"
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline and not prog_file.exists():
            time.sleep(0.2)
        if not prog_file.exists():
            raise RuntimeError("photometer example files were not created after click")
        time.sleep(2.2)

    def _screen_connection(self, state: _FlowState) -> None:
        self._open_example(state)
        self._activate(state)
        state.xin.press_combo("Alt_L", "1")
        time.sleep(0.8)
        win = self._client_rect(state)
        state.xin.wheel(win.x + int(win.w * 0.12), win.y + int(win.h * 0.55), button=5, count=4)
        time.sleep(0.6)
        if self.scale != 1.0:
            self._ensure_dock(state, False)

    def _screen_programs(self, state: _FlowState) -> None:
        loop_label = str(state.locale["programs"]["kind"]["loop"])
        if not (state.settings_path.parent / "examples" / "photometer_program.json").exists():
            self._open_example(state)
        self._activate(state)
        win = self._client_rect(state)
        state.xin.wheel(win.x + int(win.w * 0.12), win.y + int(win.h * 0.4), button=4, count=8)
        time.sleep(0.4)
        state.xin.press_combo("Alt_L", "3")
        time.sleep(0.8)
        self._ensure_dock(state, False)
        for c in find_first_node(self._snap(state), loop_label, ("table cell",)):
            if self._click_safe(state, c.handle):
                state.xin.press_combo("Right")
                time.sleep(0.5)
                break
        time.sleep(0.4)

    def _screen_exchange(self, state: _FlowState) -> None:
        prog_file = state.settings_path.parent / "examples" / "photometer_program.json"
        if not prog_file.exists():
            self._open_example(state)
        self._activate(state)
        state.xin.press_combo("Alt_L", "3")
        time.sleep(0.7)
        run_label = str(state.locale["programs"]["run"])
        if self._click_button(state, run_label, ("push button",)):
            time.sleep(1.8)
        else:
            time.sleep(0.5)
        self._activate(state)
        state.xin.press_combo("Alt_L", "1")
        time.sleep(0.5)
        self._ensure_dock(state, True)
        time.sleep(0.6)
        self._select_decoded_rx_row(state)

    def _select_decoded_rx_row(self, state: _FlowState) -> None:
        if self._select_rx_via_atspi(state):
            time.sleep(0.5)
            return
        win = self._client_rect(state)
        candidates: list[tuple[int, int, int, int]] = []
        for n in self._snap(state):
            if n.role != "table cell" or len(n.name.split()) != 6:
                continue
            r = self._ext(state, n.handle)
            if r is None or r.x > win.x + int(win.w * 0.75):
                continue
            if r.y > win.y + int(win.h * 0.70) and r.y < win.y + int(win.h * 0.92):
                if point_in_rect(r.x + 10, r.y + 10, win):
                    candidates.append((r.y, r.x, r.w, n.handle))
        if not candidates:
            return
        _, _, _, handle = candidates[-1]
        self._click_safe(state, handle)
        time.sleep(0.4)

    def _select_rx_via_atspi(self, state: _FlowState) -> bool:
        win = self._client_rect(state)
        cells: list[int] = []
        for n in self._snap(state):
            if n.role != "table cell":
                continue
            parts = n.name.split()
            if len(parts) != 6 or not all(len(p) == 2 for p in parts):
                continue
            r = self._ext(state, n.handle)
            if r is None or r.w < 40 or r.y < win.y + int(win.h * 0.70):
                continue
            if r.y > win.y + int(win.h * 0.93) or r.x > win.x + int(win.w * 0.75):
                continue
            cells.append(n.handle)
        if not cells:
            return False
        handle = max(cells, key=lambda h: (self._node_y(state, h), h))
        if not state.atspi.grab_focus(handle):
            return False
        state.xin.press_combo("Up")
        state.xin.press_combo("Down")
        return True

    def _screen_plots(self, state: _FlowState) -> None:
        self._activate(state)
        state.xin.press_combo("Alt_L", "4")
        time.sleep(0.8)
        self._ensure_dock(state, False)
        time.sleep(0.4)
        self._click_button(state, str(state.locale["plots"]["add"]), ("push button",))
        time.sleep(1.0)
        self._click_button(state, str(state.locale["plots"]["settings"]), ("check box",))
        time.sleep(0.8)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=None,
        help="Client PyInstaller executable path (auto-discovered under build/release if omitted)",
    )
    parser.add_argument(
        "--out", type=Path, default=ROOT / "docs" / "manual" / "screenshots", help="output root"
    )
    parser.add_argument("--themes", default=",".join(THEME_IDS), help="comma-separated theme ids")
    parser.add_argument("--langs", default="ru,en", help="comma-separated ru,en languages")
    parser.add_argument("--scale", type=float, default=1.0, help="child QT_SCALE_FACTOR")
    parser.add_argument("--quality", type=int, default=82, help="JPEG quality 1..100")
    parser.add_argument(
        "--screens", default=",".join(SCREEN_NAMES), help="comma-separated screen subset"
    )
    parser.add_argument("--display", default=os.environ.get("DISPLAY") or ":10.0")
    parser.add_argument(
        "--build-sha",
        default=DEFAULT_BUILD_SHA,
        help="source commit SHA of the built Client binary",
    )
    parser.add_argument(
        "--manifest-name", default="manifest.json", help="manifest file name inside --out"
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def run_cli(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    themes = validate_themes(parse_csv_list(args.themes))
    langs = validate_langs(parse_csv_list(args.langs))
    screens = validate_screens(parse_csv_list(args.screens))
    scale = validate_scale(float(args.scale))
    quality = validate_quality(int(args.quality))
    binary = args.binary.resolve() if args.binary else find_client_bundle()
    check_client_bundle(binary)
    ok, line = check_start(binary, str(args.display))
    if not ok:
        print(f"check-start failed: {line}", file=sys.stderr)
        return 1
    out_dir: Path = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    qapp = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    del qapp
    runner = ScreenRunner(
        binary=binary,
        out_dir=out_dir,
        display=str(args.display),
        scale=scale,
        quality=quality,
        build_sha=str(args.build_sha),
        check_line=line,
    )
    entries = runner.run_matrix(themes, langs, screens)
    manifest = build_manifest(
        entries,
        source_binary=binary_label(binary),
        source_binary_sha256=sha256_file(binary),
        build_sha=str(args.build_sha),
        check_start_output=line,
        scale=scale,
        themes=themes,
        langs=langs,
        screens=screens,
    )
    manifest_path = out_dir / str(args.manifest_name)
    write_manifest(manifest_path, manifest)
    verify_manifest(manifest_path)
    total_mb = manifest["total_bytes"] / (1024 * 1024)
    print(
        f"MANIFEST OK entries={len(entries)} bytes={manifest['total_bytes']} ({total_mb:.2f} MiB)",
        flush=True,
    )
    return 0


def main() -> None:
    try:
        raise SystemExit(run_cli())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"manual_screenshots error: {' '.join(str(exc).split())}", file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
