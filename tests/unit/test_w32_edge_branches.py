"""Targeted unit tests for defensive branches of plot settings, templates and series."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

import protobench.application.plot_templates as pt_mod
from protobench.application.plot_series import PlotSeriesController
from protobench.application.plot_templates import (
    MAX_TEMPLATE_FILE_BYTES,
    PlotTemplateStore,
    load_template_file,
    parse_template_bytes,
    save_template_file,
    validate_template_name,
)
from protobench.application.series_store import SeriesStore
from protobench.application.settings.app_keys import (
    PLOT_TEMPLATE_INDEX,
    PLOT_TEMPLATE_SLOTS,
    build_registry,
)
from protobench.application.settings.facade import Settings
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.domain.plot_settings import (
    CurveSettings,
    PlotSettings,
    merge_overrides,
    nice_step,
    parse_plot_settings,
)
from protobench.domain.plot_sources import parse_series_expression
from protobench.domain.validation import Issue, issue


class _HostileMap(dict[str, Any]):
    def __iter__(self) -> Any:
        raise RuntimeError("hostile mapping iteration")


class _BrokenStore:
    def slice(self, key: tuple[str, str], cursor: int = 0, *, limit: int | None = None) -> Any:
        raise RuntimeError("store failed")


class _FailingFacade:
    def __init__(self) -> None:
        self.inner = Settings(MemorySettingsStore(), build_registry("en", []))
        self.fail_set = False
        self.fail_reset = False
        self.sync_issue: Issue | None = None

    def get(self, key: Any) -> Any:
        return self.inner.get(key)

    def set(self, key: Any, value: Any) -> None:
        if self.fail_set:
            raise RuntimeError("write failed")
        self.inner.set(key, value)

    def reset(self, key: Any) -> None:
        if self.fail_reset:
            raise RuntimeError("reset failed")
        self.inner.reset(key)

    def sync(self) -> Issue | None:
        if self.sync_issue is not None:
            return self.sync_issue
        return self.inner.sync()


class _OddSlotFacade(_FailingFacade):
    def get(self, key: Any) -> Any:
        if key.name == PLOT_TEMPLATE_SLOTS[0].name:
            return 12345
        return super().get(key)


def _c_tree() -> dict[str, Any]:
    return CurveSettings(id="ok", field="I").to_dict()


def test_parse_hostile_mapping_and_types() -> None:
    r = parse_plot_settings(cast("Any", _HostileMap()))
    assert not r.ok and r.settings == PlotSettings()

    base = PlotSettings().to_dict()
    curves65 = []
    for _ in range(65):
        row = _c_tree()
        row["id"] = "ok"
        curves65.append(row)
    cases = [
        ({**base, "x": {**base["x"], "min_value": "str"}}, "plots.err.bad_type"),
        ({**base, "x": {**base["x"], "min_value": 10**400}}, "plots.err.bad_number"),
        ({**base, "x": {**base["x"], "scale": 7}}, "plots.err.bad_type"),
        ({**base, "x": {**base["x"], "min_value": True}}, "plots.err.bad_type"),
        ({**base, "grid": 5}, "plots.err.bad_type"),
        ({**base, "grid": {"major": 5, "minor": base["grid"]["minor"]}}, "plots.err.bad_type"),
        ({**base, "fonts": 5}, "plots.err.bad_type"),
        ({**base, "legend": 5}, "plots.err.bad_type"),
        ({**base, "x": 5}, "plots.err.bad_type"),
        ({**base, "curves": curves65}, "plots.err.bad_value"),
    ]
    for tree, code in cases:
        res = parse_plot_settings(tree)
        assert not res.ok and code in {i.code for i in res.issues}, (tree.get("grid"), res.issues)


def test_merge_and_nice_step_edges() -> None:
    tpl = PlotSettings()
    assert not merge_overrides(tpl, {"grid": 5}).ok
    assert not merge_overrides(tpl, {"curves": "not-list"}).ok
    assert not merge_overrides(tpl, {"curves": [42]}).ok
    assert not merge_overrides(tpl, {"curves": [{}]}).ok
    assert not merge_overrides(tpl, {"curves": [{"id": ""}]}).ok
    assert nice_step(5e-324, 10) == 1.0
    assert nice_step(1.0, 0) > 0


def test_sources_non_str_and_too_long() -> None:
    assert parse_series_expression(123)[1][0].code == "plots.err.bad_type"
    assert parse_series_expression("x" * 5000)[1][0].code == "plots.err.too_large"


def test_series_controller_defensive_paths() -> None:
    c = PlotSeriesController(max_points=0)
    assert c.series_ids() == ()
    assert c.per_series_stats("none").count == 0
    c.add_series(CurveSettings(id="f", source_kind="field", field="I"))
    assert c.add_series(CurveSettings(id="badkind", source_kind="magic")) != ()
    assert c.series_ids() == ("f",)
    assert c.add_series(CurveSettings(id="no_field", source_kind="field", field="")) != ()
    assert (
        c.add_series(
            CurveSettings(id="nan_scale", source_kind="field", field="I", scale=float("nan"))
        )
        != ()
    )
    assert c.add_series(CurveSettings(id="badctrl", field="I\n")) != ()

    assert c.ingest_fields(0.0, {"I": "oops"}, series_id="f") == 0
    assert c.ingest_fields(0.0, {}, series_id="f") == 0
    assert c.add_series(CurveSettings(id="b", source_kind="expression", expression="true")) == ()
    assert c.ingest_fields(1.0, {"I": 1}, series_id="b") == 0
    big = CurveSettings(id="big", source_kind="field", field="I", scale=1e200)
    assert c.add_series(big) == ()
    assert c.ingest_fields(2.0, {"I": 1e200}, series_id="big") == 0

    assert c.ingest_values("missing", [(0.0, 1.0)]) == 0
    assert c.ingest_values("f", cast("Any", None)) == 0

    def broken_gen() -> Any:
        yield (0.0, 1.0)
        raise RuntimeError("stream broke")

    assert c.ingest_values("f", broken_gen()) == 1
    assert c.ingest_values("f", [cast("Any", None), (float("inf"), 1.0)]) == 0

    pr = c.pull_from_store(_BrokenStore(), ("k", "n"), "f")
    assert pr.appended == 0 and pr.next_cursor == 0
    st_store = SeriesStore()
    st_store.append(("k", "n"), 0, 1.0)
    pr_unknown = c.pull_from_store(st_store, ("k", "n"), "not-registered")
    assert pr_unknown.appended == 0 and pr_unknown.next_cursor == 1

    m = PlotSettings()
    m_with_bad = PlotSettings(curves=(CurveSettings(id="f", field=""),))
    before = c.series_ids()
    assert c.configure_from_settings(m_with_bad) != ()
    assert c.series_ids() == before
    m_expr_bad = PlotSettings(
        curves=(CurveSettings(id="e2", source_kind="expression", expression="log10("),)
    )
    assert c.configure_from_settings(m_expr_bad) != ()
    assert c.configure_from_settings(m) == ()
    c2 = PlotSeriesController(max_points=100)
    c2.add_series(CurveSettings(id="v", source_kind="field", field="I"))
    c2.ingest_values("v", [(float(i), float(i)) for i in range(20)])
    assert (
        c2.configure_from_settings(
            PlotSettings(max_points=200, curves=(CurveSettings(id="v", field="I"),))
        )
        == ()
    )
    assert len(c2.points("v")) == 20


def test_templates_defensive_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert validate_template_name(42) != ()
    facade = Settings(MemorySettingsStore(), build_registry("en", []))
    store = PlotTemplateStore(facade)
    facade.set(PLOT_TEMPLATE_INDEX, ("dup", "dup", "valid name"))

    monkeypatch.setattr(pt_mod, "_max_depth", lambda obj: (_ for _ in ()).throw(RecursionError()))
    r = parse_template_bytes(b"{}")
    assert not r.ok and r.issues[0].code == "plots.err.too_deep"
    monkeypatch.undo()

    assert not save_template_file(tmp_path / "x.json", cast("Any", object())).ok
    monkeypatch.setattr(
        pt_mod, "encode_template_bytes", lambda m: b"x" * (MAX_TEMPLATE_FILE_BYTES + 1)
    )
    assert not save_template_file(tmp_path / "big.json", PlotSettings()).ok
    assert not store.save(PlotSettings(), "big").ok
    monkeypatch.undo()

    def fail_replace(a: Any, b: Any) -> None:
        raise OSError("replace failed")

    def fail_unlink(a: Any) -> None:
        raise OSError("unlink failed")

    monkeypatch.setattr("os.replace", fail_replace)
    monkeypatch.setattr("os.unlink", fail_unlink)
    assert not save_template_file(tmp_path / "never.json", PlotSettings()).ok
    monkeypatch.undo()


def test_template_store_facade_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ff = _FailingFacade()
    failing_store = PlotTemplateStore(ff)
    ff.fail_set = True
    assert not failing_store.save(PlotSettings(), "x").ok
    ff.fail_set = False
    assert failing_store.save(PlotSettings(), "x").ok
    ff.fail_reset = True
    assert not failing_store.delete("x")
    ff.fail_reset = False
    ff.sync_issue = issue("plots.err.save_failed")
    assert not failing_store.save(PlotSettings(), "x").ok
    assert not failing_store.save_last_look(PlotSettings()).ok
    ff.sync_issue = None

    assert not failing_store.save_both(PlotSettings(), "bad/name", tmp_path / "a.json").ok
    assert not failing_store.save_both(PlotSettings(), "ok_name", tmp_path).ok

    odd_store = PlotTemplateStore(cast("Any", _OddSlotFacade()))
    odd_store.save(PlotSettings(), "named")
    loaded = odd_store.load("named")
    assert not loaded.ok and loaded.issues

    monkeypatch.setattr(
        pt_mod, "encode_template_bytes", lambda m: (_ for _ in ()).throw(ValueError("nan"))
    )
    assert not failing_store.save_last_look(PlotSettings()).ok
    assert not failing_store.save(PlotSettings(), "another").ok


def test_load_template_file_deep_array_boundary(tmp_path: Path) -> None:
    p = tmp_path / "deep.json"
    p.write_bytes(b"[" * 1500 + b"]" * 1500)
    assert not load_template_file(p).ok


def test_plot_hidden_imports_cover_roots_and_submodules_not_examples() -> None:
    import importlib

    pkg_mod: Any = importlib.import_module("buildtools.package")
    for platform in ("linux", "win32", "darwin"):
        hidden = pkg_mod.hidden_imports(platform)
        roots = {m.split(".")[0] for m in hidden}
        assert {"pyqtgraph", "numpy"} <= roots
        assert "pyqtgraph.graphicsItems.PlotItem" in hidden
        assert "pyqtgraph.widgets.PlotWidget" in hidden
        assert not any(name.startswith("pyqtgraph.examples") for name in hidden)
