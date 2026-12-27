# ProtoBench

A desktop workbench for devices that speak a byte protocol over a serial port, USB or the
network. You describe the protocol once, then send frames, watch the exchange, run small
programs and plot the values. It is written in Python with PySide6 (Qt 6).

**In development.** The protocol editor, terminal, program editor and live plots
are available in the current build. Channels include serial, TCP client and
server with optional TLS, UDP, raw Ethernet, USB and HID. The current version
is `0.1.0.0`.

Read the [Russian manual](docs/manual/ru.md) or [English manual](docs/manual/en.md).
The [manual index](docs/manual/README.md) links to both editions.

## Requirements

- Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).
- For the default Nuitka build, a C compiler such as MSVC on Windows or GCC
  on Linux. Linux builds also use `patchelf`.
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

## Terminal and exchange

Choose the connection type and endpoint, then connect. For a TCP server,
choose all clients or a single connected peer. Select a send mode in **Terminal**.

- **HEX** accepts bytes such as `00 FF 41`.
- **Text** encodes UTF-8 and accepts `\r`, `\n`, `\t`, `\\` and `\xNN`.
  Choose the line ending separately.
- **Command** builds a request from the checked protocol in the current session.
  Enter a command ID and optional JSON parameters, for example
  `read_temp {"channel": 2}` with the [sample protocol](docs/manual/en.md#sec-verified-example).
  To try a request without hardware, choose **Open example: photometer simulator**,
  wait for the connection, then send `read_a` in **Command** mode. The preview
  estimates frame length with a zero counter. Each send uses the current
  session counter, so escaping may change the actual byte count.

Press Enter to send. Up and Down recall earlier sends until the tab closes.
In HEX and Text modes, **Add** saves a quick button in local settings.
**Clicking a quick button sends immediately** when the channel is available.
Check the recipient and hover over the button to inspect the bytes first.
Right-click to rename, replace or delete it. Avoid saving passwords.

**Start repeat** sends immediately, then at the selected interval. The count
includes the first send. Set the count to zero to repeat until stopped. The terminal skips a
tick if the previous send is still in progress. Disconnecting, a failed
transaction or a change to the protocol for a repeating command ends the repeat.

**Exchange** shows the active session by default. Select all sessions or a subset
for a merged timeline. The filter menu controls direction, client, visible columns
and timestamp precision. Enable **Decoding** to see the fields of matched replies.
Scrolling up pauses following. Ctrl+J restores a collapsed dock.
**View > Panel layouts** manages named arrangements. Settings > Behaviour changes
the default limit of 200000 records per session. The per-session ring also has a 64 MiB
budget including record metadata and payloads. Older records leave the display first.

### Saving and capturing

**Save** writes the displayed records in the selected format. **Start capture**
records new exchanges for the current session independently of filters, display
limits and Clear. Multiple formats can record at once. Capture never restarts
automatically. Recordings can contain sensitive bytes, including TLS plaintext.
Keep them in a private folder. No TLS keys are exported.

The default directory is `ProtoBench Captures` under Documents. Each file uses
the session ID, UTC start time, a random suffix and segment number, for example
`protobench_s7_20261221T091230123456Z_a1b2c3d4_seg001-reconstructed.pcapng`.
Files are created exclusively. By default a writer stops after ten 64 MiB segments
or if the 16 MiB queue fills. The capture status shows the last confirmed record.
Previous segments remain in place. Open **Capture status and recent errors** in
the capture menu to inspect the last 32 close errors until the window closes.
When a tab closes, writers share a 0.5 s wait. Pending writers keep reporting
their status after the tab closes.

- Text uses the selected byte and time formats and the language at capture start. CSV quotes cells and prefixes
  possible spreadsheet formulas. JSON Lines keeps the bytes as hex with metadata.
  Binary concatenates payloads in exchange order without headers.
- pcapng exports application traffic for Wireshark. TCP uses Upper PDU with the
  data dissector. UDP uses synthetic raw IPv4 or IPv6 packets with checksums.
  Select a concrete local IP address for UDP. A wildcard binding cannot identify
  the local endpoint for reconstruction. Generic serial traffic has no standard
  link type. Use another format for serial devices.

## Programs and measurements

On **Program**, use **Definitions** to edit roles, variables and series.
Select a session for each role in **Step properties**. Add steps, schedule
polling in **Monitors** and set conditions in **Guards**. Check **Trial run on
the simulator** to test the sequence without sending commands to instruments.

The shortcuts control the active session. F5 starts or resumes the program,
F6 pauses it, F10 runs one step during a pause and Shift+F5 requests a normal
stop. Ctrl+K disconnects the channel. A shortcut works only when
its panel button is available.

Use **Plots** to watch live measurements or export images, CSV and XLSX.
Real runs also save logs. Use **File > Run logs...** to export a completed
run or recover readings after an interruption. Recovery never resumes the program.

## Connection profiles

Choose the channel type in **Connection**. Set up the channel
and choose **Connection profiles > New** to save it. **Use profile** loads a saved
configuration into the current session. You still choose when to connect.
A changed profile is marked **modified** until you select **Save changes**.
Each session keeps its own draft when you restart.

Use **Reconnect automatically** to enable retries after a temporary failure.
The initial delay defaults to 500 ms and doubles to a maximum of 30000 ms.
Use **Disconnect** to stop retries.

Profiles live in the `profiles` folder beside the settings file. Each save keeps
a copy in the adjacent `backups` folder, up to 20 per file. Use **Restore from
backup** to load an earlier copy. After deleting a profile you can restore it
immediately or import its `.bak` file later. Only one window can write to a
profile library or export folder at a time. If another save is in progress,
reopen the list and retry.

Use **Export** to share a profile. You can attach a protocol JSON file and
choose whether to include it. ProtoBench checks the protocol file structure
and stores it without running commands. Check the addresses and TLS file
paths before sharing. The TLS password is never saved. Imports reject the
whole document if a field name ends in `password`, `passphrase`, `private_key`
or `secret`, ignoring case. This check includes extensions and attached
protocols.

**Session > Devices** imports and exports the device names on this computer.
If a device already has a different name, you can keep yours or use the name
from the file. You can also decline a device name offered by a profile.
Changes to device names and saved profiles share one window undo history.

Portable files use the version 1 JSON schemas for
[`protobench.profile`](src/protobench/resources/schemas/profile-v1.json) and
[`protobench.aliases`](src/protobench/resources/schemas/aliases-v1.json).
Import converts version 0 in memory, adding default retry delays to profiles
and identifiers to alias records. It leaves the source file unchanged.
The device list keeps imported IDs. Entries without IDs use UUIDv5 derived
from the channel kind, key tier and key value. If the same ID identifies two
different devices, the import stops without changing any names. When a file
assigns a new ID to the same device, keeping the local name still imports
the new ID. If existing extensions could reference the previous ID, the
whole import is refused.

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
  `import PySide6.QtWidgets` reference, with regressions above 1.5x, plus absolute
  channel throughput and GUI batch limits;
- `exe` runs `--check-start` on the built executable and any Linux AppImage. On Windows
  it also checks that the EXE file and product versions match the four-part package version.
- `licences` checks every shipped package and every file in Linux and Windows PyInstaller
  release folders. For an unrecognized file, identify its component and verify the licence
  text before adding a specific path to `src/protobench/resources/licences.toml`.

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

### Channel benchmarks

Paired mode also runs a current-tree channel check in a fresh process. It appends
every attempt to `build/bench/<host>-channels.jsonl`. The same limit must fail
twice to fail the stage. An incomplete stream, measurement error or timeout fails
immediately. The history is diagnostic only.

- A virtual serial source supplies complete 1000-byte reads to the channel worker.
  The real session, Qt pump and exchange table receive the data. After warm-up, the
  median of five unpaced runs of 12000 reads must reach **1 MB/s** (decimal) and
  **1000 frames/s**, counting through the final display update. This checks software
  capacity independently of physical ports, baud rates and drivers.
- A separate four-second stream schedules one read every millisecond. Its GUI
  batch p99 must stay at or below **33.33 ms**. In this controlled workload the
  benchmark stops the dock's independent refresh timer. Each nonempty dispatch
  by the production session pump runs the table refresh and synchronous viewport
  repaint within the same timed interval. At least 100 updates must add received
  rows, and all 4000 received rows must be collected within timed batches. Only
  batches adding received rows enter the percentile. A premature drain invalidates
  the measurement. The paced rate includes startup and the final drain.
  `target_drains_s` measures
  cadence between the first and last nonempty drain. `target_early_drains`
  counts intervals shorter than the intended 30 Hz period.
- Latency probes measure worker wake lateness after a 5 ms sleep and queued
  Qt signal delivery (300 samples, nearest-rank p99). Compare the default Python
  switch interval and the application's 1 ms policy under 2 ms GUI work slices.
  The latter also runs idle. The host clock and 5 ms event and queue waits are
  recorded separately. With the 1 ms switch interval under load, the p99 limits
  are 10 ms for wake lateness and 20 ms for signal delivery. The idle and default
  interval measurements remain diagnostic.
- The UDP writer receives 1000 synthetic datagrams at one per millisecond in a
  temporary folder. History includes the confirmed sequence, observed peak
  outstanding records (including writes in progress), file size, queue and segment
  limits. This exercises normal capture without filling the disk.

Run `python -m buildtools.channel_bench` for one diagnostic JSON sample without
history. Use the same Qt platform for comparisons. Linux CI uses offscreen Qt.

### Cache cleanup

`python -m buildtools.clean_caches [ROOT]` lists cache directories and bytecode below ROOT
(the current directory by default) without deleting anything. Add `--apply` to delete the listed
candidates. Version control, virtual environments, build and release outputs are pruned, and
symbolic links are never followed.

## Build

On 64-bit Windows with both x86 and x64 Python installed, select x64 explicitly
in PowerShell before running the commands below. The Qt wheels require it.

```powershell
$env:UV_PYTHON = "cpython-3.12-windows-x86_64"
$env:UV_PROJECT_ENVIRONMENT = "venv312"
```

```bash
uv run --locked --extra standalone deploy.py                        # Nuitka onefile and ZIP
uv run --locked --extra standalone deploy.py --no-package           # executable without ZIP
uv run --locked --extra standalone deploy.py --builder pyinstaller  # folder and OS package
```

Nuitka is the default for both editions in `deploy.py` and the `ci.py` executable stage.
It writes to `build/release-nuitka`. A failed build stops without switching builders.
For a CI run with the folder builder, use `ci.py --builder pyinstaller`.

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

## Protocol simulator

[Model a device and run an exchange on a virtual clock](SIMULATOR.md).
