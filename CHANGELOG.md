# Changelog

<!-- markdownlint-disable MD024 -->

All notable changes of ProtoBench are recorded in this file. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/); the version rules are in
[VERSIONING.md](VERSIONING.md).

The section marked **in development** collects the changes until the release is made (git
tag, published builds). The version lives only in `pyproject.toml`.

---

## [0.1.0.0] - in development

The current build includes channel connections, a terminal, a protocol editor,
experiment programs, live plots and image, CSV and XLSX export.

### Added

- **Help > Licences** lists components for each module and for the whole
  application. The offline collector exports the same module assignments,
  notice texts and a combined index.
- The `protobench-engine` Python library opens channel sessions, decodes
  replies and runs experiment programs without Qt. Its loopback and dry
  run examples work without hardware or device drivers.
- The `protobench-storage` Python library reads and writes protocol,
  device and experiment files, records measurements and recovers data
  from interrupted runs without Qt or device drivers.
- The `protobench-observation` Python library logs exchanges, filters
  replies and reads and writes offline traces without Qt or device drivers.
- The `protobench-transports` Python library provides channel adapters
  and a loopback simulator. The simulator runs without Qt or device drivers.

- The Device catalog groups bundled profiles by instrument class. Search
  by name or ID, preview an instrument, edit its connection settings and
  choose a compatible example before connecting.
- Scrolling over closed lists and numeric fields preserves their values
  and focus. Related settings can be restored separately in each area.
- New workspaces start with the exchange panel collapsed. Select Exchange
  on the bottom strip to restore the full table. Saved layouts are preserved.
- New settings profiles start with the light Lagoon theme. Existing
  profiles keep their saved theme.

- The read-only Observation window shows both directions of a selected
  session. Filter live traffic or recordings by payload, time, manufacturer
  and other fields. Record the complete stream or export a separate view.
  External inputs support USBPcap on Windows, dedicated serial TAP inputs
  and direct instrument traffic over TCP, UDP or Ethernet with Npcap or libpcap.
- The Program editor lets you define instrument roles, variables and
  measurement series, schedule background polls and configure guards.
  A Plot point step can record several series in one row. These edits
  support undo and redo and are locked during a run.
- The terminal can send a request by command ID with optional JSON
  parameters. It uses the active session's protocol to build the frame
  and match replies. Command mode supports history and repeated sends.
- Windows PyInstaller builds embed and check both file and product
  versions. The licence check now covers individual files in Windows
  release folders, including executables and extension modules.
- Real program runs save a log for the current settings profile. Open
  **File > Run logs...** to export completed runs or recover data from an
  interrupted run. After a restart, ProtoBench offers recovery without
  resuming execution. Simulator trials do not create run logs.
- Time-axis plots can show live numeric samples from program series in
  the same session.

- Each settings profile uses one window. A second launch brings it forward
  and opens a new session with channels closed. Protocol files passed on the
  command line open in new tabs without replacing unsaved work.
- Read-only reference protocol library view with a revision and digest banner and a
  "Create your copy" action, plus bundled starter programs that open with their
  reference protocols in session tabs or save user copies retargeted by new protocol ids.
- Build packaging mode supporting two build editions (`--edition`): default client
  build and an explicit extended build staging the reference library bundle.
- Nuitka onefile by default in deploy and CI. Select PyInstaller explicitly
  with `--builder pyinstaller`. Nuitka uses isolated `build/nuitka` and `build/release-nuitka` outputs,
  hidden imports from the PyInstaller source of truth, `--check-start`, serial
  smoke and unpacked resource/library checks, plus S7 restart coverage of window,
  panels, column widths, language, theme, last profile and last protocol.
- Built-in photometer simulator example (UX35): `Open example: photometer simulator` button
  on the first-start card starts a loopback TCP simulator on `127.0.0.1` (ephemeral port),
  saves and applies a named connection profile, and loads a photometer protocol and an
  absorbance example program (with `lamp_off` cleanup) ready to run.
- Export of plots and run data: PNG, SVG and PDF images (white background by default
  for image export), CSV in `rows`, `long` and `aligned` layouts with delimiter/BOM
  options, full run export folder with `run.json` and formula-safe XLSX written by an
  own stdlib writer with embedded `meta` sheet, chosen through one export dialog with
  background file export, progress and cancellation.
- Simulator world with shared thermostat, photometer and named-variable physics,
  D10 fault injection, scenarios T1-T13 and S9 over TCP and Serial, and world-backed
  virtual dry runs on one scheduler with wire frame encoding and decoding.
- Structured program execution: parallel branches with join and cancellation, common send
  instant and skew checks, settle conditions with sample freshness, `wait_frame` frame
  subscriptions, drift-free monitors and guard actions; roles sharing one session without
  overlapping exchanges; safe dry runs and parameter edits while paused applied on resume.
- Fault recovery and Hold controls: disconnect budgets and auto-reconnect for sessions
  bound to a running experiment (restored afterwards), manual reconnect and rebind to
  a compatible session with compatibility feedback, retry on the new session and
  journal records naming both sessions, manual sends in Paused/Hold sharing the run
  lease queue, parallel cleanup stage deadlines with `not reachable` and unsafe
  outcomes, confirmed non-modal abandon of hanging cleanup, and emergency stop
  cancelling active work before safety cleanup commands.
- Live plot core with lazily loaded pyqtgraph: series from fields and safe expressions
  (including `-log10` formulas), stacked plots with shared X axis, optional second Y axis
  with warning, grid, fonts, legend, colour palette, markers and end labels, zoom, pan,
  cursor read-out, auto-scroll pause, plot templates saved to settings or JSON files,
  last-look restore after first paint and one-step undo in the settings panel.
- Series alignment and combined plots: `rows`, `linear`, `hold` and `nearest` batch
  and incremental alignment without extrapolation, gap and row-skew limits, derived
  series evaluated with safe expressions, X-Y plots across series from different
  roles, series binding by role, dropped-point counter, skew markers and overlay of
  several runs on one plot.
- Program tab with a role binding table, step tree editor and
  properties, live run view with pause, single-step, Hold and operator prompts, fixed
  cleanup block and cleanup results, local undo scoped by run mode, and settings
  persistence. Saving through `ExperimentCodec` and `Files` keeps unknown `x-` extensions
  on `Document.root`, and parameter edits made while paused apply on resume to pending
  steps of the live run. Dry runs execute in virtual time without touching real session
  handles. Verified by S5 (600 timed reads) on the simulator.
- Run journal and recording store: run-keyed series chunks with incremental slice reads
  (`SeriesStore`), step rows and run journal on a single time origin, crash-safe streaming
  CSV and raw capture from a writer thread with bounded flush/fsync, retention of clean
  finished runs, and restart recovery plus export bundles for interrupted runs (ES T13:
  readable to within at most 1 s of a process kill, offered for export on restart).
- Protocol editor with offline frame preview, undo, support for an optional bundled library and
  JSON, YAML and INI import and export.
- Interactive frame block strip in the protocol editor with drag reorder, in-place hex and
  typed value editing, add/remove, split/merge/resize, byte rules, inherited/overridden
  provenance and per-command layout overrides.
- Per-command and one-send overrides with byte rules in three stages, computed fields,
  byte-level provenance, rule removal and byte-identical preview and session send.
- Response field decoding with positioning, scaling, units, token parsing
  and conditional or repeated layouts, plus lossless JSON, YAML and INI
  round-trip.
- Request-response matching by code echo, fixed bytes, parameters, regex and
  next frame, and unsolicited frame decoding in the exchange log.
- Added USB bulk, interrupt and control transfers, HID reports and portable
  connection profiles. Linux uses hidraw for HID and bundled libusb for generic USB.
- Raw Ethernet device sessions with MAC and EtherType selection, VLAN, receive filters,
  driver diagnostics and full Ethernet frames in pcapng captures.

- Channel benchmarks for serial throughput, exchange display time, worker and
  Qt signal latency, and UDP recording. CI checks throughput and display time.
- Frame builder with typed fields, per-channel and per-command overrides,
  checksums, escaping and an optional byte-by-byte trace.
- Receive framing for streams and messages, with bounded regular expressions,
  length and checksum checks, and typed response blocks.

- Versioned JSON, YAML and INI protocol files, with schema generation,
  validation, preservation of extensions and per-file backups.
- Protocol-aware simulated devices with typed replies, state changes, virtual
  delays and communication faults. Startup checks now verify a decoded reply.
- HEX and text terminal with history, saved buttons, repeated sends and statistics.
- Shared exchange log with filtering, per-session recording and export to text,
  CSV, JSON Lines, binary and pcapng.
- Collapsible exchange dock and named panel layouts.

- Byte-level device simulator with scripted responses, a time-dependent register,
  repeatable faults, virtual time, local TCP and UDP, and POSIX pseudo-terminals.
  The packaged startup check now verifies a binary exchange.
- Main window with session tabs: add, close, rename (undoable), move, next and previous,
  go to 1-9; the sessions, the window geometry and its state come back at the next start.
- Named connection profiles for Serial, TCP and UDP. Each session keeps its own draft.
  Export a profile with or without a protocol and recover earlier versions from backups.
- Device name import and export, with conflict resolution and window-level undo for
  profile and device name changes.
- Automatic reconnect with adjustable initial and maximum delays.
- Settings window, changes apply at once: theme, language, keyboard shortcuts, settings
  profile (export, import with a list of changes, reset) and behaviour (confirm on exit,
  restore sessions).
- English and Russian, switched while the program runs; plural forms by the CLDR rules; the
  first start follows the system language.
- Nine colour themes and "System", which follows the light or dark mode of the system; every
  theme meets the WCAG contrast pairs (text 4.5:1, borders and marks 3:1).
- Editable shortcuts with a conflict check and "Reassign here".
- Undo and redo per session; Ctrl+Z stays with a text field that has its own step to undo.
- Splash screen, About box and a licences window listing every bundled component with its
  licence text.
- Command line: `--settings-file`, `--check-start`, `--version`.
- `ci.py` with presets (`ci-presets.json`) and the stages env, format, lint, types, i18n,
  test, coverage, fuzz, mutation, security, bench, exe and licences; GitHub workflows,
  written but commented out.
- `buildtools.clean_caches` lists recursive cache candidates by default and deletes them only
  with `--apply`, while pruning protected source, environment, build and release trees.
- Release build with PyInstaller (one folder, program files in `_internal`) and an AppImage
  on Linux, both checked with `--check-start`.
- Licence records for Ubuntu's PyInstaller standard-library layout and the bundled bzip2,
  OpenSSL, XZ Utils liblzma and PCRE2 libraries.
- Optional `extra_texts` in licence records, validated during the build and shown in full in
  the Licences window for components that require additional licence texts.
- Device lists have two-line entries, type counts, an absent-device group, wait-and-connect
  and forget actions, custom-path and USB list footers, and the remaining UX91 shortcuts.
- Full device details include first-seen and profile information. Compact details include the
  device path, VID:PID, serial number and manufacturer.
- Experiment model and versioned JSON, YAML and INI format kind. Static
  preflight validation with typed issues and lossless extension
  preservation.
- Experiment program runner with period grids, overrun and error policies,
  Hold, staged role cleanup and virtual dry run.
- GUI-thread program service with pinned protocol snapshots, session
  adapter, atomic send counter staging and lease release after cleanup.

### Changed

- Opening the workspace and switching themes take less time. Observation
  keeps all three display modes visible, and Shift+wheel scrolls wide
  panels horizontally.

- PySide6 6.9.x on every OS, not only on Linux: the pickle guard is proven on that line.
  Python 3.12 or 3.13, as PySide6 6.9 does not install on 3.14.
- `ci.py` runs on Windows. A stage that the OS cannot run (mutation on Windows: mutmut needs
  `os.fork`) is skipped with its reason. A run that skipped a selected stage ends with
  `CI INCOMPLETE` and a non-zero exit code; `--allow-os-skip` accepts the skip, and the run
  still names what was not checked.
- Startup benchmarking now has a paired mode for CI: an offline archived base and the current
  tree alternate five measured rounds after one warm-up each. First paint and reference-adjusted
  wall time regress only above 1.5x and require confirmation in a repeat. Base selection,
  lock mismatches and missing local commits fail closed; history is telemetry. The no-argument
  benchmark CLI retains the legacy history gate.
- The frame engine supports every CRC of the CRC RevEng
  catalogue by name, custom CRCs of width 1 to 64, SUM8, SUM16, XOR, LRC, RFC1071
  (Internet checksum), FLETCHER-16 and ADLER-32; byte stuffing presets SLIP, HDLC-like and
  DLE; the reversal of 4-byte words before a CRC. Settings of the wrong type and a
  substitute that is itself an escaped byte are refused; a refusal names the CRC field and
  shows the value in hex. The licences window lists the catalogue data as facts, in the
  language of the program.
- Safe expression language for computed fields, conditions and series
  (`protobench.domain.expr`): Python-like syntax with `**` power and `^` xor, exact integers
  in [-2^63, 2^64) with `u8()`..`u64()` / `i8()`..`i64()` wraps and decodes, floats, bytes and
  strings, a whitelist of functions; `counter()` and `now_ms()` stay frozen in the preview.
  Errors are message keys with arguments in both dictionaries; a message with a number
  takes its plural form, and an invisible or look-alike character is shown as U+XXXX.
- Automatic session names use the lowest free number and follow the current language. Custom
  names, including names that look automatic, stay unchanged and do not reserve an automatic
  number; undo and redo allocate a fresh automatic number when needed to avoid duplicates.
- Profile exports leave out transient window state and the last Settings page. Imports skip
  only known non-profile keys and continue to reject unknown keys.
- The mutation score counts only killed mutants over all generated mutants. Timeouts are
  reported separately and fail the gate above 5 % of the total; zero totals and inconsistent
  outcomes fail closed. Coverage reports must contain branch data.
- Device details use the existing splitter at wide sizes and an adaptive overlay over the work
  area at narrow sizes. Esc and Close restore focus, and the open state is restored at start.
- Connection controls stay visible but disabled with a reason when they are unavailable. List
  refill preserves selection and an open popup; rename keeps its original target identity.
- Network identities use interface and MAC information rather than DHCP addresses or synthetic
  wildcard endpoints. Windows MAC addresses use `psutil.AF_LINK`, keyless HID collections have
  distinct identities and usage-page text, and raw-frame privilege is unknown outside Linux.
- Linux HID discovery stays on sysfs with bounded attribute reads, and an idle discovery poller
  waits without a timeout. Aliases merge before write, sync immediately with visible save errors,
  and flush dirty state before the final shutdown sync without late discovery writes.
- Raw-only exchange mode hides the decoding column, menus contain only working items, and
  last-seen dates follow the interface language while files keep ISO dates.
- `--check-start` reports synchronous and Qt event-loop startup failures with a nonzero exit,
  including windowed builds without Python output streams. The build check turns a subprocess
  timeout into a clear startup-stage failure.

### Fixed

- Scheduled sends on Windows use a more precise timer during short waits
  to reduce delays when the interface is busy.

- Connect, Disconnect and the program shortcuts now operate the active
  session and follow the availability of the corresponding panel buttons.
  F5 starts or resumes, F6 pauses, F10 steps while paused, Shift+F5
  requests a normal stop and Ctrl+K disconnects.
- Long-format CSV and XLSX run exports now recover gaps in the recording
  from the journal just like full run folders. They preserve genuine
  repeats and count matching samples once. CSV manifests include the
  same recovery details as the full export.
- Partial receive buffers are capped so unterminated device frames cannot grow
  memory without bound (A1 partial-receive buffer cap).
- Data tooltips escape untrusted text before rendering so device values cannot
  inject markup into HTML tooltips.

- Session timers now respect the 30 Hz bulk delivery limit even after a control
  notification drains queued data. Idle sessions stop polling.

- Failed settings saves are reported on the Keys page and when the application closes. A
  sticky `QSettings` status no longer hides a successful write, and `--check-start` stays
  non-interactive.
- Shortcut input rejects sequences that Qt parses only in part, and the four-key cap keeps
  the user's newest keys during both assignment and reassignment.
- The splash uses the stored language and theme, appears before application loading and
  processes events and repaints immediately.
- Profile import rejects named pipes and other non-regular files before opening them. Format
  numbers accept ASCII digits only, rejected-copy pruning treats file names literally, and
  the Settings window elides a long settings path while keeping the full path in its tooltip.
- Qt settings scans preserve safe comma lists, `@Invalid()` and digit key segments, redirect
  both user and system scopes, and move symbolic links aside without touching their targets.
- Build checks cover Wayland and unexpected host-library resolution, including the approved
  glibc loaders. AppImage tools and the runtime use pinned hashes, and the source offer,
  licence records and approved deployment package set cover the bundled components.
- Added direct writer coverage for refusing U+FEFF, an explicit Splash `processEvents`
  regression assertion, and architecture documentation for the Qt stream data contract.
- Discovery no longer loses a wake-up between panels, and a closed or refreshed device list
  cannot move a rename or selection to another device.
- Alias undo and redo cannot create duplicate names or exceed the record cap. Dirty alias state
  is included in shutdown coverage, including the ordering of discovery stop and the last sync.
- Linux-only discovery fixtures skip on Windows, offscreen layout tests use the Windows or macOS
  system font folder only when `QT_QPA_FONTDIR` is unset, and settings geometry tests account for
  the window's actual minimum width without an expected failure.

### Security

- Operator prompt messages from experiment files are shown as plain text, so HTML
  markup in a prompt is never rendered.
- Program step tooltips escape step summary and validation text so markup is shown
  literally.
- Device list tooltips escape USB and HID serial numbers and descriptor text so
  markup is shown literally.
- Simple unquoted YAML block programs with too many top-level steps are
  rejected before the full experiment is decoded.
- Export formula and lifecycle hardening (ATK-xlsx-export-1 to ATK-xlsx-export-4): leading NUL
  runs can no longer bypass CSV formula guards in plot, run bundle and journal exports, CSV
  header cells are guarded, plot export snapshots are taken off the GUI thread, and export
  worker cleanup at exit no longer overrides non-zero process exit codes.

- Fixed attacker-confirmed editor open quadratic freezes and slow step-limit refusals, blinded safety
  guards on non-finite monitor replies, unsolicited frame pump blocks and unbounded in-memory runner
  frame journal, plot template HTML markup injection, quadratic live alignment pushes, uncapped
  live plot and derived buffers past the points limit, and full history replay on look-only settings.
- Expressions are read by an own lexer and Pratt parser and run by an own evaluator, never
  by `eval`, `exec` or Python's `ast`. There is no attribute access, names starting with `_`
  are refused, and every evaluation is bounded: 1000 characters, 256 nodes, depth 32, 64 KiB
  values, 20000 steps (work over bytes and text costs one step per 64 bytes), int
  exponents up to 64 and shifts up to 64. An arithmetic, value, memory or recursion failure
  the checks missed becomes an internal expression error instead of an exception.

- The settings file and imported profiles are read by a strict parser before `QSettings`
  sees them: PySide6 `QSettings` unpickles `@Variant(...)` values when it opens an INI file
  (A59). A refused settings file is kept as `<name>.rejected-<UTC time>` and the program
  starts with what was valid.
- Dictionary texts are filled in by an own `{name}` formatter, never by `str.format`.
- Before the first `QSettings` exists, a guarded decoder is bound with an in-memory probe and
  the real `pickle.loads` is restored immediately afterwards. Settings files, including Qt's
  own `QtProject.conf` and files changed while the program runs, cannot execute pickled code;
  on Linux Qt's own settings files live in a private folder that is scanned at start (on
  Windows and macOS the file dialog keeps its state in the native store).
- A U+FEFF inside a settings value is refused (Qt drops it and would then decode `@...`).
