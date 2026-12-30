"""Shared test setup: markers by folder, hypothesis profiles, settings and UI fixtures.

Folders give the marker: ``tests/unit`` -> ``unit``, ``tests/qt`` -> ``qt``, ``tests/fuzz``
-> ``fuzz``, ``tests/security`` -> ``security``. ``ci.py`` selects the stages by marker.

Hypothesis profiles (CI spec, stage fuzz): ``quick`` (fixed seed, the default) and ``full``
(random seed); ``PROTOBENCH_FUZZ_PROFILE`` picks one and ``PROTOBENCH_FUZZ_EXAMPLES`` sets
the number of examples per test.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator, MutableMapping
from pathlib import Path

from qt.offscreen import configure_offscreen_font

from buildtools.workspace import with_sources


def _set_platform_fontdir(platform: str, environ: MutableMapping[str, str]) -> None:
    """Give the offscreen plugin real fonts on platforms whose wheels carry none."""
    if "QT_QPA_FONTDIR" in environ:
        return
    if platform == "win32":
        folder = str(Path(environ.get("WINDIR", "C:\\Windows")) / "Fonts")
    elif platform == "darwin":
        folder = "/System/Library/Fonts"
    else:
        return
    environ["QT_QPA_FONTDIR"] = folder


# pytest's pythonpath applies only to the current interpreter. Give child processes
# the same checkout, including the mutation copy when running inside mutants/.
_ROOT = Path(__file__).resolve().parents[1]
os.environ["PYTHONPATH"] = with_sources(_ROOT, os.environ)["PYTHONPATH"]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The offscreen plugin on Windows reads fonts only from QT_QPA_FONTDIR (by default Qt's
# lib/fonts, which the wheels lack); without fonts every glyph measures as a 12 px box
# and the layout and paint tests see text that is not there. Subprocesses inherit it.
_set_platform_fontdir(sys.platform, os.environ)

configure_offscreen_font()

from typing import TYPE_CHECKING  # noqa: E402

import pytest  # noqa: E402
from hypothesis import HealthCheck, settings  # noqa: E402

from protobench.application.i18n.catalogue import Catalogue, load_catalogue  # noqa: E402
from protobench.application.i18n.translator import Translator  # noqa: E402
from protobench.application.settings.app_keys import LANGUAGES, build_registry  # noqa: E402
from protobench.application.settings.facade import Settings  # noqa: E402
from protobench.application.shortcuts import ActionSpec, load_actions  # noqa: E402
from protobench.resource_files import read_resource  # noqa: E402
from support import MemoryStore  # noqa: E402

if TYPE_CHECKING:
    from protobench.presentation.context import UiContext

TESTS = Path(__file__).resolve().parent
_FOLDER_MARKS = {"unit": "unit", "qt": "qt", "fuzz": "fuzz", "security": "security"}

_examples = int(os.environ.get("PROTOBENCH_FUZZ_EXAMPLES", "0") or 0)
settings.register_profile(
    "quick",
    derandomize=True,
    max_examples=_examples or 200,
    deadline=None,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.register_profile(
    "full",
    max_examples=_examples or 2000,
    deadline=None,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
settings.load_profile(os.environ.get("PROTOBENCH_FUZZ_PROFILE", "quick"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test by its folder."""
    for item in items:
        try:
            folder = item.path.resolve().relative_to(TESTS).parts[0]
        except ValueError:
            continue
        mark = _FOLDER_MARKS.get(folder)
        if mark is not None:
            item.add_marker(getattr(pytest.mark, mark))


@pytest.fixture(scope="session")
def catalogues() -> dict[str, Catalogue]:
    """The shipped dictionaries."""
    return {lang: load_catalogue(read_resource("locales", f"{lang}.toml")) for lang in LANGUAGES}


@pytest.fixture(scope="session")
def action_specs() -> tuple[ActionSpec, ...]:
    """The shipped actions."""
    return load_actions(read_resource("actions.toml"))


@pytest.fixture
def translator(catalogues: dict[str, Catalogue]) -> Translator:
    """An English translator."""
    return Translator(catalogues, "en")


@pytest.fixture
def make_settings(
    action_specs: tuple[ActionSpec, ...],
) -> Callable[..., tuple[Settings, MemoryStore]]:
    """Factory: ``make_settings(values=None, language="en")`` gives settings over memory."""

    def make(
        values: dict[str, str] | None = None, language: str = "en"
    ) -> tuple[Settings, MemoryStore]:
        store = MemoryStore(values)
        registry = build_registry(language, (s.id for s in action_specs))
        return Settings(store, registry), store

    return make


@pytest.fixture
def settings_file(tmp_path: Path) -> Iterator[Path]:
    """A settings INI path in a temporary folder (the file does not exist yet)."""
    yield tmp_path / "config" / "ProtoBench.ini"


@pytest.fixture
def ui_ctx(qapp: object, settings_file: Path) -> Iterator[UiContext]:
    """The real presentation context over a fresh settings file: English, Light theme."""
    from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from protobench.app import build
    from protobench.infrastructure.profile_ini import atomic_write, render_ini

    atomic_write(
        settings_file, render_ini({"ui/language": "en", "ui/theme": "light"}).encode("utf-8")
    )
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, settings_file)
    yield ctx
    # pytest-qt has closed its widgets and posted deleteLater(). An editor stops
    # polling on shutdown, but its validation can still be running in the pool.
    try:
        if isValid(app) and QApplication.instance() is app:
            pool = QThreadPool.globalInstance()
            if not pool.waitForDone(5000):
                pytest.fail(f"Qt jobs still running after 5 s: {pool.activeThreadCount()}")
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    finally:
        ctx.settings.sync()
