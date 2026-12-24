"""Unit tests for plot templates in the settings facade and in JSON files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from protobench.application.plot_templates import (
    MAX_TEMPLATE_FILE_BYTES,
    PlotTemplateStore,
    encode_template_bytes,
    load_template_file,
    parse_template_bytes,
    save_template_file,
    template_file_path,
)
from protobench.application.settings.app_keys import (
    PLOT_TEMPLATE_INDEX,
    PLOT_TEMPLATE_SLOTS,
    build_registry,
)
from protobench.application.settings.facade import Settings
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.domain.plot_settings import PlotSettings


def make_settings() -> Settings:
    return Settings(MemorySettingsStore(), build_registry("en", []))


def custom_model(name: str = "absorbance") -> PlotSettings:
    t = PlotSettings(name=name).to_dict()
    t["title_text"] = "A(t)"
    t["grid"]["minor"]["visible"] = True
    t["fonts"]["title"]["size"] = 15.0
    t["curves"] = [
        {
            "id": "a",
            "title": "A",
            "role_title": "",
            "legend_text": "",
            "source_kind": "expression",
            "field": "",
            "expression": "-log10(I / I0)",
            "scale": 1.0,
            "offset": 0.0,
            "axis": "left",
            "unit": "AU",
            "color": "",
            "color_slot": 3,
            "width": 1.6,
            "style": "solid",
            "marker": "o",
            "marker_size": 6.0,
            "visible": True,
            "smoothing": False,
            "end_label": True,
        }
    ]
    return PlotSettings.from_dict(t)


def test_settings_round_trip_overwrite_and_restart(tmp_path: Path) -> None:
    from protobench.infrastructure.settings_qt import QSettingsStore

    ini = tmp_path / "settings.ini"
    s1 = Settings(QSettingsStore(ini), build_registry("en", []))
    store1 = PlotTemplateStore(s1)
    m = custom_model("named")
    res = store1.save(m)
    assert res.ok, res.issues
    s1.sync()
    d = m.to_dict()
    d["title_text"] = "Updated"
    m2 = PlotSettings.from_dict(d)
    assert store1.save(m2).ok
    assert store1.names() == ("named",)
    assert store1.load_last().ok and store1.load_last().settings.title_text == "Updated"
    assert store1.save(custom_model("other")).ok
    assert store1.names() == ("named", "other")
    assert store1.load("named").settings == m2
    assert store1.load_last().settings.name == "other"

    s2 = Settings(QSettingsStore(ini), build_registry("en", []))
    store2 = PlotTemplateStore(s2)
    assert store2.names() == ("named", "other")
    loaded = store2.load("named")
    assert loaded.ok and loaded.settings == m2
    assert store2.delete("named")
    assert not store2.delete("named")
    assert store2.names() == ("other",)
    last = store2.load_last()
    assert last.settings.name != "named" or not last.found


def test_settings_missing_fallback() -> None:
    store = PlotTemplateStore(make_settings())
    missing = store.load("absent")
    assert not missing.ok and not missing.found and missing.settings == PlotSettings()
    assert any(i.code == "plots.err.template_missing" for i in missing.issues)
    assert not store.load_last().found and store.load_last().issues == ()


def test_settings_corrupted_slot_and_index() -> None:
    raw_store = MemorySettingsStore()
    settings = Settings(raw_store, build_registry("en", []))
    store = PlotTemplateStore(settings)
    assert store.save(custom_model("one")).ok
    raw_store.write(PLOT_TEMPLATE_SLOTS[0].name, "{broken json")
    res = store.load("one")
    assert not res.ok and res.settings == PlotSettings()
    assert res.issues[0].code == "plots.err.bad_json"
    raw_store.write(PLOT_TEMPLATE_SLOTS[0].name, json.dumps(custom_model("other").to_dict()))
    mismatched = store.load("one")
    assert not mismatched.ok and mismatched.settings == PlotSettings()
    raw_store.write(PLOT_TEMPLATE_INDEX.name, "not-json")
    assert store.names() == ()


def test_save_limits_and_validation() -> None:
    store = PlotTemplateStore(make_settings(), max_templates=2)
    assert not store.save(custom_model(""), name="").ok
    assert not store.save(custom_model("a"), name="bad/name").ok
    assert not store.save(custom_model("a"), name="x\ny").ok
    assert not store.save(custom_model("a"), name="x" * 100).ok
    assert store.save(custom_model("one"), name="one").ok
    assert store.save(custom_model("two"), name="two").ok
    assert store.save(custom_model("two"), name="two").ok
    full = store.save(custom_model("three"), name="three")
    assert not full.ok and any(i.code == "plots.err.too_many_templates" for i in full.issues)


def test_file_round_trip_atomic_and_overwrite(tmp_path: Path) -> None:
    p = tmp_path / "templates" / "absorbance.json"
    m = custom_model("file_tpl")
    first = save_template_file(p, m)
    assert first.ok and first.path == p and p.is_file()
    raw = p.read_bytes()
    assert b"protobench.plot-template" in raw
    loaded = load_template_file(p)
    assert loaded.ok and loaded.found and loaded.settings == m
    m2 = PlotSettings.from_dict({**m.to_dict(), "title_text": "Changed"})
    assert save_template_file(p, m2).ok
    assert load_template_file(p).settings == m2
    refused = save_template_file(p, m, overwrite=False)
    assert not refused.ok and any(i.code == "plots.err.template_exists" for i in refused.issues)
    assert load_template_file(p).settings == m2


def test_file_errors_never_raise(tmp_path: Path) -> None:
    assert (
        load_template_file(tmp_path / "missing.json").issues[0].code == "plots.err.template_missing"
    )
    bad = tmp_path / "bad.json"
    bad.write_bytes(b"{not json")
    r = load_template_file(bad)
    assert not r.ok and r.settings == PlotSettings() and r.issues
    bad.write_bytes(b'{"schema": NaN}')
    assert load_template_file(bad).issues[0].code == "plots.err.bad_json"
    bad.write_bytes(b"\xff\xfe")
    assert not load_template_file(bad).ok
    bad.write_bytes(b'{"a": 1, "a": 2}')
    assert load_template_file(bad).issues[0].code == "plots.err.bad_json"
    bad.write_bytes(json.dumps(_deep(80)).encode())
    assert load_template_file(bad).issues[0].code in (
        "plots.err.too_deep",
        "plots.err.bad_json",
        "plots.err.missing_key",
        "plots.err.unknown_key",
    )
    huge = tmp_path / "huge.json"
    huge.write_bytes(b" " * (MAX_TEMPLATE_FILE_BYTES + 1))
    assert load_template_file(huge).issues[0].code == "plots.err.too_large"
    target_dir = tmp_path / "adir"
    target_dir.mkdir()
    assert not save_template_file(target_dir, custom_model()).ok
    assert not load_template_file(target_dir).ok


def _deep(n: int) -> dict[str, Any]:
    d: dict[str, Any] = {}
    cur = d
    for _ in range(n):
        nxt: dict[str, Any] = {}
        cur["x"] = nxt
        cur = nxt
    return d


def test_parse_template_bytes_strict_and_old_version() -> None:
    m = custom_model()
    raw = encode_template_bytes(m)
    ok = parse_template_bytes(raw)
    assert ok.ok and ok.settings == m
    old = json.loads(raw.decode("utf-8"))
    old["version"] = 0
    r = parse_template_bytes(json.dumps(old).encode("utf-8"))
    assert not r.ok and r.settings == PlotSettings()
    assert any(i.code == "plots.err.version" for i in r.issues)
    assert parse_template_bytes(b"[1, 2, 3]").issues[0].code == "plots.err.bad_type"
    assert parse_template_bytes(b"NaN").issues[0].code == "plots.err.bad_json"


def test_template_file_path_confined(tmp_path: Path) -> None:
    base = tmp_path / "tpl"
    p1 = template_file_path(base, "../../escape")
    p2 = template_file_path(base, "name with spaces")
    p3 = template_file_path(base, "name with spaces")
    assert p1.parent.resolve() == base.resolve() and p1 != p2 and p2 == p3
    assert p1.suffix == ".json" and ".." not in p1.name
    unicode_p = template_file_path(base, "pogloschenie")
    assert unicode_p.parent.resolve() == base.resolve() and unicode_p.is_relative_to(base.resolve())


def test_save_last_look_and_delete_last() -> None:
    s = make_settings()
    store = PlotTemplateStore(s)
    assert not store.load_last_look().found
    m = custom_model("lastlook")
    assert store.save_last_look(m).ok
    assert store.load_last_look().ok and store.load_last_look().settings == m
    assert store.save(m).ok
    assert store.delete(m.name)
    last = store.load_last()
    assert not last.found or last.settings.name != m.name


@st.composite
def hostile_bytes_strategy(draw: Any) -> Any:
    choice = draw(st.integers(min_value=0, max_value=4))
    if choice == 0:
        return draw(st.binary(min_size=0, max_size=2048))
    if choice == 1:
        obj = {"version": draw(st.integers(-3, 5)), "schema": "protobench.plot-template"}
        return json.dumps(obj).encode("utf-8")
    if choice == 2:
        base = PlotSettings().to_dict()
        base["x"]["min_value"] = draw(
            st.floats(allow_nan=False, allow_infinity=False, min_value=-1e5, max_value=1e5)
        )
        return json.dumps(base).encode("utf-8")
    if choice == 3:
        return json.dumps(_deep(draw(st.integers(1, 60)))).encode("utf-8")
    version = draw(st.integers(-5, 5))
    return b'{"schema": "protobench.plot-template", "version": ' + str(version).encode() + b"}"


@given(hostile_bytes_strategy())
def test_hostile_bytes_never_raise(raw: bytes) -> None:
    res = parse_template_bytes(raw)
    assert isinstance(res.settings, PlotSettings)
    if not res.ok:
        assert res.settings == PlotSettings() and res.issues
