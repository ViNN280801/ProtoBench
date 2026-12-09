"""A59: ``QSettings`` unpickles ``@Variant`` values when it loads an INI file.

A live payload is made by ``QSettings`` itself: a Python object whose pickle opens (creates)
a marker file. One test proves that the payload fires through plain ``QSettings``; the
others show that the program's start-up and the profile import never let it reach Qt.
Every step runs in its own process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

WRITER = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings

    class Payload:
        def __reduce__(self):
            return (open, (sys.argv[2], "w"))

    qs = QSettings(sys.argv[1], QSettings.Format.IniFormat)
    qs.setValue("ui/theme", Payload())
    qs.setValue("ui/language", "en")
    qs.sync()
    """
)

PLAIN_QSETTINGS = textwrap.dedent(
    """
    import sys
    from PySide6.QtCore import QSettings
    QSettings(sys.argv[1], QSettings.Format.IniFormat).value("ui/theme")
    """
)

PROGRAM_START = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings import app_keys

    app = QApplication(sys.argv[:1])
    ctx, splash = build(app, Path(sys.argv[1]))
    splash.close()
    sys.stdout.write("REPORT " + json.dumps({
        "issues": [i.code for i in ctx.startup_issues],
        "theme": ctx.settings.get(app_keys.THEME),
        "language": ctx.translator.language,
    }) + "\\n")
    """
)

PROFILE_IMPORT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from protobench.application.settings.app_keys import build_registry
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.profile import ProfileImportError, ProfileService
    from protobench.infrastructure.profile_ini import IniProfileFile

    class Store:
        def __init__(self): self.v = {}
        def read(self, n): return self.v.get(n)
        def write(self, n, t): self.v[n] = t
        def remove(self, n): self.v.pop(n, None)
        def names(self): return list(self.v)
        def sync(self): pass

    service = ProfileService(Settings(Store(), build_registry("en", [])), IniProfileFile())
    try:
        service.plan_import(Path(sys.argv[1]))
        codes = []
    except ProfileImportError as exc:
        codes = [i.code for i in exc.issues]
    sys.stdout.write("REPORT " + json.dumps(codes) + "\\n")
    """
)


def run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )


def report(done: subprocess.CompletedProcess[str]) -> object:
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    return json.loads(line.removeprefix("REPORT "))


@pytest.fixture
def payload(tmp_path: Path) -> tuple[Path, Path]:
    """A settings file with a live pickle payload, and the marker it would create."""
    ini = tmp_path / "config" / "ProtoBench.ini"
    ini.parent.mkdir()
    marker = tmp_path / "PWNED"
    done = run(WRITER, str(ini), str(marker))
    assert done.returncode == 0, done.stderr[-2000:]
    assert "@Variant(" in ini.read_text(encoding="utf-8", errors="replace")
    marker.unlink(missing_ok=True)
    return ini, marker


def test_the_payload_fires_through_plain_qsettings(payload: tuple[Path, Path]) -> None:
    ini, marker = payload
    run(PLAIN_QSETTINGS, str(ini))
    assert marker.exists(), "A59 no longer reproduces: review the pre-parser's reason to exist"


def test_program_start_never_hands_the_payload_to_qt(payload: tuple[Path, Path]) -> None:
    ini, marker = payload
    found = report(run(PROGRAM_START, str(ini)))
    assert not marker.exists()
    assert found == {"issues": ["settings.startup.dropped"], "theme": "system", "language": "en"}
    rejected = list(ini.parent.glob("ProtoBench.ini.rejected-*"))
    assert len(rejected) == 1
    assert "@Variant(" not in ini.read_text(encoding="utf-8")
    # The rewritten file is safe for plain QSettings too.
    run(PLAIN_QSETTINGS, str(ini))
    assert not marker.exists()


def test_profile_import_refuses_the_payload(payload: tuple[Path, Path]) -> None:
    ini, marker = payload
    # Qt writes the payload with \0 escapes, so the escape check refuses it first.
    codes = report(run(PROFILE_IMPORT, str(ini)))
    assert codes in (["profile.error.bad_escape"], ["profile.error.variant_value"])
    assert not marker.exists()
