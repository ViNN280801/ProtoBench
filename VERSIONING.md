# Versioning

A ProtoBench version has four components, `MAJOR.MINOR.PATCH.TWEAK`, set in one place:
`version` in `pyproject.toml`. The program reads it from the installed package metadata
(`src/protobench/version.py`), so nothing else holds a number. The changelog is `CHANGELOG.md`
(Keep a Changelog, in English): every version gets its section. A release is a commit tagged
`vMAJOR.MINOR.PATCH.TWEAK`; tags and the move of a section from "in development" to a dated
version are made when the maintainer asks for a release, not by a change that happens to be
merged.

These rules follow those of LumTemplateEditor2 (`VERSIONING.md` there), turned to this
program: what a library calls its API is here what the user does in the window and the
command line (`--settings-file`, `--check-start`, `--version`) that scripts and other programs
start it with; what it calls its ABI is the format of the files ProtoBench writes and reads:
the settings file and the exported settings profile now, the protocol, project and program
files from the milestones that add them.

## What raises which component

| Component | Raised when a release contains | Examples |
| --- | --- | --- |
| MAJOR | an incompatible change for the user or for a program that starts ProtoBench: what worked with the previous version has to be done differently or redone | a command line option stops working or changes its meaning; a settings profile or a protocol file saved by this version cannot be read by the previous one and the old one is not read any more; a command of the window is removed; the meaning of a stored setting changes |
| MINOR | a change of the format of the files or of the saved settings that this version converts by itself: nothing to redo, but what it saves is of a new kind | `CURRENT_FORMAT` of the settings raised with a migration (`Settings.migrate`); a setting renamed or moved with its value carried over; a new element that the writer now puts in every protocol file, with older files still read |
| PATCH | a functional change that keeps the files and the settings as they were | a bug fix; a new setting with a default; a new UI language or a corrected UI string; a new theme; a new command line option (older callers simply do not pass it); a change of what a window shows |
| TWEAK | no functional change | tests and fuzzing; documentation and comments; build scripts, packaging and CI (`deploy.py`, `buildtools/`, `ci.py`, `ci-presets.json`, the workflows); refactoring that keeps the behaviour; bundled resources such as icons and licence texts |

When a release contains several kinds of change, the highest one decides and the components
after it restart at 0: `1.0.2.3` is followed by `1.0.3.0` for a functional change, by
`1.1.0.0` for a change of the file or settings format.

A number belongs to a release, not to a single change: everything merged before a release
goes out under that release's number. Between releases the section of the coming release in
`CHANGELOG.md` is marked "in development", and `pyproject.toml` already carries the number
the release will have.

## Where the project stands

`pyproject.toml` holds `0.1.0.0`, milestone M0 in development. Nothing has been released or
tagged. While the major version is 0 the file formats may still change; every such change is
still a MINOR step with a migration, so that saved settings keep working.

## Where the version is written

- `python -m protobench --version` and the built program's `--version` print it.
- The splash screen, the About box and the licences window show it.
- The release folder carries it in its name:
  `ProtoBench-<version>-pyinstaller-<PyInstaller version>-python<major.minor>-<os>-<arch>`,
  and so do the packages made from it: `<folder name>.AppImage` on Linux, `<folder
  name>.zip` on Windows and macOS.
- The settings file stores the format number (`meta/format`), not the program version.
- Not yet: the Windows version resource (`FileVersion`, `ProductVersion`) of
  `ProtoBench.exe`; it joins with the first Windows release.

## Published releases do not change

A pushed tag and its changelog section stay as they are. A wrong version number is corrected
by the next release and noted in the section of the release that got it; a defective release
is noted in its section and superseded by the next one.
