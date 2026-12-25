"""UX35 review fixes: clean protocol decode and collision-safe profile persistence."""

from __future__ import annotations

import importlib
from pathlib import Path

from protobench.application.photometer_example import (
    EXAMPLE_PROTOCOL_FILENAME,
    ensure_protocol_file,
    photometer_connection_profile,
    photometer_protocol_draft,
    upsert_example_profile,
)
from protobench.domain.formats.project import Projection
from protobench.domain.network import TcpSettings
from protobench.domain.simulator.world_protocol import photometer_protocol
from protobench.domain.validation import Level
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.protocol_editor import EditorFiles

VERSION = "0.1.0.0"
RU_NAME = (
    "\u0418\u043c\u0438\u0442\u0430\u0442\u043e\u0440 "
    "\u0444\u043e\u0442\u043e\u043c\u0435\u0442\u0440\u0430"
)


def test_saved_protocol_decodes_with_zero_errors_and_warnings(tmp_path: Path) -> None:
    files = EditorFiles(importlib.import_module, VERSION, tmp_path / "library", tmp_path / "drafts")
    draft = photometer_protocol_draft("Photometer simulator", VERSION)
    tree = draft.tree()
    assert "byte_order" not in tree["defaults"]
    assert tree["protocol"]["byte_order"] == "big"

    model = Projection().project(tree)
    reference = photometer_protocol()
    assert model == reference
    assert model.settings.byte_order == "big"

    path = tmp_path / EXAMPLE_PROTOCOL_FILENAME
    ensure_protocol_file(files, draft, path)
    stored = files.read(path)
    assert [i for i in stored.report if i.level is Level.ERROR] == []
    assert [i for i in stored.report if i.level is Level.WARNING] == []
    assert stored.report == ()
    assert Projection().project(stored.draft.tree()) == reference


def test_upsert_reuses_one_profile_across_en_ru_names(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    en = photometer_connection_profile("Photometer simulator", 23456)
    entry1, all1 = upsert_example_profile(files, en)
    assert len(all1) == 1 and entry1.profile == en

    ru = photometer_connection_profile(
        RU_NAME,
        23456,
    )
    entry2, all2 = upsert_example_profile(files, ru)
    assert len(all2) == 1
    assert entry2.path == entry1.path
    assert entry2.profile.name == RU_NAME

    ru2 = photometer_connection_profile(
        RU_NAME,
        24567,
    )
    entry3, all3 = upsert_example_profile(files, ru2)
    assert len(all3) == 1 and entry3.path == entry1.path
    settings = entry3.profile.channel.settings
    assert isinstance(settings, TcpSettings) and settings.port == 24567


def test_upsert_never_clobbers_same_named_user_profiles(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    user_en = photometer_connection_profile("Photometer simulator", 29991)
    user_ru = photometer_connection_profile(
        RU_NAME,
        29992,
    )
    user_en_path = files.new_path()
    user_ru_path = files.new_path()
    files.change(user_en_path, None, user_en)
    files.change(user_ru_path, None, user_ru)
    en_bytes = user_en_path.read_bytes()
    ru_bytes = user_ru_path.read_bytes()
    en_copies = files.copies(user_en_path)
    ru_copies = files.copies(user_ru_path)

    saved_en, entries_en = upsert_example_profile(
        files, photometer_connection_profile("Photometer simulator", 23456)
    )
    assert saved_en.path not in (user_en_path, user_ru_path)
    assert len(entries_en) == 3

    saved_ru, entries_ru = upsert_example_profile(
        files,
        photometer_connection_profile(
            RU_NAME,
            23457,
        ),
    )
    assert saved_ru.path == saved_en.path
    assert len(entries_ru) == 3

    assert user_en_path.read_bytes() == en_bytes
    assert user_ru_path.read_bytes() == ru_bytes
    assert files.copies(user_en_path) == en_copies
    assert files.copies(user_ru_path) == ru_copies
    assert files.read(user_en_path)[0] == user_en
    assert files.read(user_ru_path)[0] == user_ru
