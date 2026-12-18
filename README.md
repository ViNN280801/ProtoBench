# ProtoBench

A desktop workbench for devices that speak a byte protocol over a serial port, USB or the
network. You describe the protocol once, then send frames, watch the exchange, run small
programs and plot the values. It is written in Python with PySide6 (Qt 6).

**Status:** milestone M0, the skeleton. The window has session tabs, settings, languages,
themes, editable shortcuts, undo and the licences window. There is no connection, protocol
editor, terminal, program or plot yet; those come with the next milestones. The version is
`0.1.0.0` and nothing has been released.

## Requirements

- Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).
- PySide6 6.9.x on every OS (pinned in `pyproject.toml`, architecture A62: Astra Linux
  with glibc 2.28; the pickle guard is proven on this line).
- For the AppImage: `readelf` (binutils); appimagetool and its runtime are fetched into
  `build/tools` once.

## Quick start

```bash
python3 ci.py --preset quick      # creates venv312 with uv, installs from uv.lock, checks
venv312/bin/python -m protobench  # starts the program
```

`python ci.py` (no arguments) runs the full gate. `venv312/bin/python -m protobench
--version` prints the version; `--check-start` paints the main window, prints
`CHECK-START OK first_paint_ms=...` and exits (used by the build check); `--settings-file
PATH` uses another settings file.

## Settings

The settings live in one INI file: `~/.config/ProtoBench/ProtoBench.ini` on Linux and macOS
(or under `$XDG_CONFIG_HOME`), `%APPDATA%\ProtoBench\ProtoBench.ini` on Windows. Every value is
stored as text, lists as JSON.

PySide6 `QSettings` unpickles `@Variant(...)` values when it opens an INI file (A59), so the
program reads the file with its own strict parser first
(`src/protobench/infrastructure/profile_ini.py`). At start a refused file is moved aside as
`<name>.rejected-<UTC time>` and rewritten without the refused or unknown entries; the status
bar says so. A profile import (Settings, page Profile) is refused whole when any entry is
refused. `tests/security/test_a59_pickle.py` proves the attack and the protection.

`QSettings` also reads Qt's own settings. Before the first `QSettings` exists, the program
runs an in-memory probe with a refusing stand-in for `pickle.loads`; PySide6 keeps that
stand-in, and a `finally` block immediately restores the real `pickle.loads`. Python code
outside Qt, including `multiprocessing` and libraries that unpickle, therefore keeps the real
function. The program refuses to start when PySide6 does not use the stand-in. On Linux, Qt's
own settings files (`QtProject.conf` of the
file dialog among them) are kept in a private folder that is scanned at start like the
settings file. On Windows and macOS the file dialog keeps its state in the native store (the
`HKEY_CURRENT_USER` registry, CFPreferences), which neither `QSettings.setPath` nor
`QSettings.setDefaultFormat` can redirect: there the pickle guard is the only protection.
`tests/security/test_a59_qt_files.py` proves both.

## Checks: `ci.py`

One script runs every check, locally and in the (disabled) GitHub workflows. The stages are
env, format, lint, types, i18n, test, coverage, fuzz, mutation, security, bench, exe and
licences; it stops at the first failure and ends with `CI OK`.

| Preset | What it runs |
| --- | --- |
| `quick` | format, lint, types, i18n, test: the check before a commit |
| `gate` (default) | every stage except mutation |
| `full` | every stage, mutation included |
| `release` | `full` with the full fuzz profile |
| `deep` | long fuzzing and mutation, no build |
| `gh-*` | the GitHub workflows (`--no-venv`) |

`python ci.py --preset list` prints them; `--stages a,b` and `--skip-<stage>` pick stages by
hand, and a selection that leaves no stage is an error. A selected stage that this OS cannot
run (mutation on Windows) is skipped with its reason, and the run ends with `CI INCOMPLETE`
and a non-zero exit code; `--allow-os-skip` (also next to a preset) accepts the skip: the run
then ends with `CI OK` and still names what was not checked. The quality gates:

- `ruff format`, `ruff check`, import-linter layer contracts;
- mypy and pyright, both strict;
- i18n: both dictionaries have the same keys, kinds and placeholders, no missing or unused
  key, no letters in widget calls, no Cyrillic outside `resources/locales`;
- coverage: core (domain, application, infrastructure) 95 % of lines and 90 % of branches,
  presentation 85 % and 75 %;
- fuzz (hypothesis): profile `quick` (fixed seed, 200 examples) or `full` (2000), including
  stateful machines and a differential test of the INI parser against `QSettings`;
- mutation (mutmut, Linux and macOS): at least 60 % of all generated mutants of the i18n
  engine and the INI parser killed, with timeouts reported separately and capped at 5 % of
  the total; missing or inconsistent outcomes fail the stage;
- bench: paired base/current start-up comparison, first paint and wall time over a fresh
  `import PySide6.QtWidgets` reference, with regressions above 1.5x;
- exe: the release build starts (`--check-start`), the folder and the AppImage;
- licences: a record for every shipped package and, in a Linux build, for every file.

Tests live in `tests/unit` (no Qt), `tests/qt` (pytest-qt, offscreen), `tests/fuzz` and
`tests/security`; the folder sets the pytest marker.

### Paired startup benchmark

`ci.py` invokes `python -m buildtools.bench --paired`. Feature and detached branches use the
merge-base with `origin/master` (or `master` locally); master uses its first parent. `--base
REV` selects another local commit. A base equal to current runs a current/current control.

The base is extracted offline with `git archive` into a temporary directory under
`build/bench` and imported from its own `src`. No fetch, checkout or worktree is used. Its
`pyproject.toml` and `uv.lock` must be byte-identical to the current files; a missing base or a
lock mismatch fails with `BASE UNAVAILABLE`.

One warm-up and five measured rounds run per variant, alternating base and current. A fresh Qt
import reference precedes every application start. First paint and wall time over the
reference compare medians, with regressions only above 1.5x and a repeat when the first
attempt is suspicious. The same metric must regress in both attempts. History is appended as
telemetry and does not decide the paired result. `python -m buildtools.bench` without
arguments retains the legacy history gate.

### Cache cleanup

`python -m buildtools.clean_caches [ROOT]` lists cache directories and bytecode below ROOT
(the current directory by default) without deleting anything. Add `--apply` to delete the listed
candidates. Version control, virtual environments, build and release outputs are pruned, and
symbolic links are never followed.

## Build

```bash
venv312/bin/python deploy.py              # folder, check-start, AppImage (Linux) or zip
venv312/bin/python deploy.py --no-package # folder only
```

The PyInstaller one-folder build goes to
`build/release/ProtoBench-<version>-pyinstaller-<version>-python<version>-<os>-<arch>`, with the
program's files in `_internal`. On Linux the GTK platform theme, the libraries every desktop
provides (D-Bus, systemd, Kerberos, PAM) and the Astra Linux only libraries are left out; the
AppImage is `<folder name>.AppImage`.

## Architecture

Clean Architecture, checked by import-linter and `tests/unit/test_layers.py`:

- `domain`: plain data and validation issues (keys, never text);
- `application`: use cases, the settings facade, the i18n engine, the undo model; standard
  library only, no Qt;
- `infrastructure`: files and `QSettings` (QtCore only);
- `presentation`: PySide6 windows; `app.py` builds everything.

No Python objects travel through Qt streams. Item data, clipboard and drag-and-drop payloads,
and `QDataStream` content carry plain values such as `str`, `int` and `bytes`. With the pickle
guard, drag and drop of a Python object gives `None` by design.

User-visible text comes only from `src/protobench/resources/locales/{en,ru}.toml`; colours only
from the theme files in `resources/themes`.

## Versioning and changes

See [VERSIONING.md](VERSIONING.md) and [CHANGELOG.md](CHANGELOG.md).
Commit message rules and the check before a push: [CONTRIBUTE.md](CONTRIBUTE.md).

## Licence

MIT, see [LICENSE](LICENSE). The licences of the bundled components are listed in the
program (Help, Licences) and in `src/protobench/resources/licences.toml`.
