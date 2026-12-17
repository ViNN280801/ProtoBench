# Changelog

<!-- markdownlint-disable MD024 -->

All notable changes of ProtoBench are recorded in this file. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/); the version rules are in
[VERSIONING.md](VERSIONING.md).

The section marked **in development** collects the changes until the release is made (git
tag, published builds). The version lives only in `pyproject.toml`.

---

## [0.1.0.0] - in development

> Milestone M0: the skeleton of the program, its checks and its build. No connection,
> protocol, terminal, program or plot yet.

### Added

- Main window with session tabs: add, close, rename (undoable), move, next and previous,
  go to 1-9; the sessions, the window geometry and its state come back at the next start.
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
- Release build with PyInstaller (one folder, program files in `_internal`) and an AppImage
  on Linux, both checked with `--check-start`.
- Optional `extra_texts` in licence records, validated during the build and shown in full in
  the Licences window for components that require additional licence texts.

### Changed

- Automatic session names use the lowest free number and follow the current language. Custom
  names, including names that look automatic, stay unchanged and do not reserve an automatic
  number; undo and redo allocate a fresh automatic number when needed to avoid duplicates.
- Profile exports leave out transient window state and the last Settings page. Imports skip
  only known non-profile keys and continue to reject unknown keys.
- The mutation score counts only killed mutants over all generated mutants. Timeouts are
  reported separately and fail the gate above 5 % of the total; zero totals and inconsistent
  outcomes fail closed. Coverage reports must contain branch data.

### Fixed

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

### Security

- The settings file and imported profiles are read by a strict parser before `QSettings`
  sees them: PySide6 `QSettings` unpickles `@Variant(...)` values when it opens an INI file
  (A59). A refused settings file is kept as `<name>.rejected-<UTC time>` and the program
  starts with what was valid.
- Dictionary texts are filled in by an own `{name}` formatter, never by `str.format`.
- Before the first `QSettings` exists, a guarded decoder is bound with an in-memory probe and
  the real `pickle.loads` is restored immediately afterwards. Settings files, including Qt's
  own `QtProject.conf` and files changed while the program runs, cannot execute pickled code;
  Qt's own settings files live in a private folder that is scanned at start.
- A U+FEFF inside a settings value is refused (Qt drops it and would then decode `@...`).
