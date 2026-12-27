from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtGui import QColor, QImage, QImageWriter

from buildtools.manual_screenshots import (
    DEFAULT_BUILD_SHA,
    Rect,
    MAX_SCREENSHOT_BYTES,
    REQUIRED_ENTRY_KEYS,
    SCREEN_NAMES,
    THEME_IDS,
    binary_label,
    build_manifest,
    check_client_bundle,
    child_pids,
    demo_protocol_tree,
    image_rel_path,
    is_non_blank,
    make_manifest_entry,
    parse_csv_list,
    parse_wmctrl_windows,
    pixel_stddev,
    point_in_rect,
    safe_join,
    sha256_file,
    validate_langs,
    validate_quality,
    validate_scale,
    validate_screens,
    validate_themes,
    verify_manifest,
    windows_for_pids,
    write_manifest,
)
from protobench import lazy
from protobench.application.frame_engine import resolve_and_build
from protobench.domain.formats.project import Projection
from protobench.infrastructure.formats import Codec

pytestmark = pytest.mark.unit


def _textured_image(w: int = 320, h: int = 200) -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    for y in range(h):
        for x in range(0, w, 16):
            shade = 20 if (x // 16 + y // 8) % 2 == 0 else 235
            for xx in range(x, min(w, x + 16)):
                img.setPixelColor(xx, y, QColor(shade, shade, shade))
    return img


def _write_jpg(path: Path, image: QImage, quality: int = 85) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = QImageWriter(str(path), b"JPG")
    writer.setQuality(quality)
    assert writer.write(image)


def _make_valid_set(tmp_path: Path) -> tuple[Path, list[dict[str, Any]]]:
    root = tmp_path / "shots"
    entries: list[dict[str, Any]] = []
    for lang in ("ru", "en"):
        rel = image_rel_path(lang, "dark", "start")
        target = safe_join(root, rel)
        _write_jpg(target, _textured_image(360, 220))
        entries.append(
            make_manifest_entry(
                file_path=target,
                rel_file=rel,
                lang=lang,
                theme="dark",
                scale=1.0,
                screen="start",
                source_binary="bundle/ProtoBench",
                build_sha=DEFAULT_BUILD_SHA,
                check_start_ok=True,
            )
        )
    manifest = build_manifest(
        entries,
        source_binary="bundle/ProtoBench",
        source_binary_sha256="b" * 64,
        build_sha=DEFAULT_BUILD_SHA,
        check_start_output="CHECK-START OK simulator=ok",
        scale=1.0,
        themes=["dark"],
        langs=["ru", "en"],
        screens=["start"],
    )
    mpath = root / "manifest.json"
    write_manifest(mpath, manifest)
    return mpath, entries


def test_validate_themes_langs_and_screens() -> None:
    from protobench.application.themes import THEME_ORDER

    assert THEME_IDS == tuple(key for key in THEME_ORDER if key != "system")
    assert validate_themes(["lagoon"]) == ("lagoon",)
    assert validate_themes(["dark", "light"]) == ("dark", "light")
    assert validate_themes(["dark", "dark"]) == ("dark",)
    assert validate_themes(list(reversed(THEME_IDS))) == tuple(reversed(THEME_IDS))
    for bad in ([], ["system"], ["neon"], ["dark", "bad"]):
        with pytest.raises(ValueError):
            validate_themes(bad)
    assert validate_langs(["en", "ru"]) == ("en", "ru")
    for bad in ([], ["fr"], ["ru", "de"]):
        with pytest.raises(ValueError):
            validate_langs(bad)
    assert validate_screens(["plots", "start"]) == ("start", "plots")
    assert set(validate_screens(SCREEN_NAMES)) == set(SCREEN_NAMES)
    for bad in ([], ["unknown"], ["../etc"], ["Start"]):
        with pytest.raises(ValueError):
            validate_screens(bad)


def test_csv_quality_and_scale_validation() -> None:
    assert parse_csv_list(" dark , light ,, ") == ("dark", "light")
    with pytest.raises(ValueError):
        parse_csv_list(" , ")
    assert validate_quality(82) == 82
    for bad in (0, 101, True, -3):
        with pytest.raises(ValueError):
            validate_quality(bad)
    assert validate_scale(2.0) == 2.0
    for sval in (0.0, -1.0, math.nan, math.inf, 10.0, True):
        with pytest.raises(ValueError):
            validate_scale(sval)


def test_safe_paths_and_rect_bounds(tmp_path: Path) -> None:
    assert image_rel_path("ru", "sepia", "protocol") == "ru/sepia/protocol.jpg"
    assert safe_join(tmp_path, "ru/dark/start.jpg").is_relative_to(tmp_path.resolve())
    for rel in ("../escape.jpg", "a/../../b.jpg", "/etc/passwd", "", "."):
        with pytest.raises(ValueError):
            safe_join(tmp_path, rel)
    rect = Rect(10, 20, 100, 50)
    assert point_in_rect(60, 45, rect)
    assert point_in_rect(10, 20, rect, margin=0)
    assert not point_in_rect(11, 21, rect, margin=2)
    assert not point_in_rect(200, 45, rect)
    assert binary_label(Path("/some/user/home/release-dir/ProtoBench")) == "release-dir/ProtoBench"


def test_wmctrl_parser_and_pid_filtering() -> None:
    text = "\n".join(
        [
            "0x05a00011  0 3505682  astra ProtoBench",
            "0x05a00022 -1 3520000  astra Window with spaces in title",
            "0x0260001d -1 705135   astra Desktop @ QRect(0,0 1920x1080)",
            "",
            "garbage line",
            "nothex 0 123 astra title",
            "0x00000009 nope 123 astra title",
            "0x0000000a 0",
        ]
    )
    wins = parse_wmctrl_windows(text)
    assert len(wins) == 3
    assert wins[0].wid == 0x05A00011 and wins[0].pid == 3505682
    assert wins[0].title == "ProtoBench" and wins[0].host == "astra" and wins[0].desktop == 0
    assert wins[1].desktop == -1 and wins[1].title == "Window with spaces in title"
    own = windows_for_pids(wins, {3505682, 3520000}, title="ProtoBench")
    assert [w.wid for w in own] == [0x05A00011]
    assert len(windows_for_pids(wins, {705135})) == 1
    assert child_pids(os.getpid()) == {os.getpid()} or os.getpid() in child_pids(os.getpid())


def test_non_blank_pixel_stddev_on_synthetic_qimage() -> None:
    solid = QImage(240, 120, QImage.Format.Format_RGB32)
    solid.fill(QColor("#112233"))
    assert pixel_stddev(solid) < 1.0
    assert not is_non_blank(solid)
    assert not is_non_blank(QImage())
    textured = _textured_image()
    assert pixel_stddev(textured) > 40.0
    assert is_non_blank(textured)
    tiny = QImage(8, 8, QImage.Format.Format_RGB32)
    tiny.fill(QColor("white"))
    assert not is_non_blank(tiny)


def test_manifest_round_trip_and_schema(tmp_path: Path) -> None:
    mpath, _ = _make_valid_set(tmp_path)
    manifest = verify_manifest(
        mpath,
        expected_build_sha=DEFAULT_BUILD_SHA,
        max_total_bytes=MAX_SCREENSHOT_BYTES,
    )
    images = manifest["images"]
    assert isinstance(images, list) and len(images) == 2
    assert manifest["client_library_free"] is True
    total = 0
    for item in images:
        assert isinstance(item, dict)
        for key in REQUIRED_ENTRY_KEYS:
            assert key in item
        assert item["non_blank"] is True and item["check_start_ok"] is True
        assert item["source_binary_build_sha"] == DEFAULT_BUILD_SHA
        assert item["scale"] == 1.0 and item["stddev"] > 5.0
        total += item["bytes"]
    assert manifest["total_bytes"] == total


def _rewrite_entry(mpath: Path, key: str, value: Any) -> None:
    data = json.loads(mpath.read_text(encoding="utf-8"))
    data["images"][0][key] = value
    mpath.write_text(json.dumps(data), encoding="utf-8")


def test_verify_manifest_rejects_tampered_sha_and_dimensions(tmp_path: Path) -> None:
    mpath, _ = _make_valid_set(tmp_path)
    _rewrite_entry(mpath, "sha256", "0" * 64)
    with pytest.raises(ValueError, match="sha256"):
        verify_manifest(mpath)

    _mpath2, _ = _make_valid_set(tmp_path)
    _rewrite_entry(_mpath2, "width", 99999)
    with pytest.raises(ValueError, match="dimensions"):
        verify_manifest(_mpath2)


def test_verify_manifest_rejects_blank_image(tmp_path: Path) -> None:
    mpath_flags, _ = _make_valid_set(tmp_path / "flags")
    _rewrite_entry(mpath_flags, "non_blank", False)
    with pytest.raises(ValueError, match="flags"):
        verify_manifest(mpath_flags)

    mpath, _ = _make_valid_set(tmp_path / "pixels")
    blank_target = safe_join(mpath.parent, image_rel_path("en", "dark", "start"))
    solid = QImage(360, 220, QImage.Format.Format_RGB32)
    solid.fill(QColor("#202020"))
    _write_jpg(blank_target, solid)
    _rewrite_entry(mpath, "sha256", sha256_file(blank_target))
    _rewrite_entry(mpath, "bytes", blank_target.stat().st_size)
    with pytest.raises(ValueError, match="blank"):
        verify_manifest(mpath)


def test_verify_manifest_rejects_traversal_budget_and_build_sha(tmp_path: Path) -> None:
    mpath, _ = _make_valid_set(tmp_path)
    _rewrite_entry(mpath, "file", "../outside.jpg")
    with pytest.raises(ValueError, match="unsafe"):
        verify_manifest(mpath)

    mpath_clean, _ = _make_valid_set(tmp_path / "fresh")
    with pytest.raises(ValueError, match="budget"):
        verify_manifest(mpath_clean, max_total_bytes=5)
    with pytest.raises(ValueError, match="build sha"):
        verify_manifest(mpath_clean, expected_build_sha="f" * 40)


def test_client_bundle_check_and_synthetic_protocol_fixture(tmp_path: Path) -> None:
    folder = tmp_path / "ProtoBench-test" / "_internal" / "protobench" / "resources" / "library"
    folder.mkdir(parents=True)
    exe = tmp_path / "ProtoBench-test" / "ProtoBench"
    exe.write_bytes(b"fake")
    check_client_bundle(exe)
    (folder / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="library manifest"):
        check_client_bundle(exe)

    codec = Codec(lazy.load)
    doc = codec.validate(demo_protocol_tree())
    assert not [i for i in doc.issues if i.level.value == "error"]
    proto = Projection().project(doc.root.tree())
    bf1 = resolve_and_build(proto, "read_temp", {"channel": 2})
    assert bf1.wire.hex(" ") == "aa 04 03 02 9a"
    bf2 = resolve_and_build(proto, "set_point", {"target": 300})
    assert bf2.wire.hex(" ") == "aa 05 04 01 2c 64 41"
