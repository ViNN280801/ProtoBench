# Versioning

ProtoBench uses `MAJOR.MINOR.PATCH.TWEAK`. The first three components follow
[Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html), including any guarantees
of binary compatibility. The fourth number, `TWEAK`, is a project extension.

## How to choose a component

Compare all changes in the release with the last published version on the same release
line. If several rows apply, increment the highest applicable component and reset every
component to its right to zero.

| Component | When to increment it | Example change | After `2.3.4.5` |
| --- | --- | --- | --- |
| `MAJOR` | A change breaks the public API or a binary compatibility guarantee (ABI). | Removing `--settings-file` prevents existing scripts from selecting a separate INI file. | `3.0.0.0` |
| `MINOR` | A new feature preserves API and ABI compatibility, or a public feature is deprecated. | A new optional command-line switch selects the UI language. Without it, ProtoBench uses the saved preference as before. | `2.4.0.0` |
| `PATCH` | A bug fix preserves API and ABI compatibility. | The TCP server once again serves connected clients while a new client completes its TLS handshake. | `2.3.5.0` |
| `TWEAK` | All changes leave functionality, behavior and compatibility unchanged. | A new test checks that keyboard shortcuts survive a profile export and import. Profile contents and shortcut behavior stay the same. | `2.3.4.6` |

A release with a bug fix and new tests increments `PATCH`. Add a compatible feature to
the same release and it increments `MINOR`. A fix that breaks a public contract requires
`MAJOR`.

## What to check for compatibility

- **Public interface.** Check commands in the window and the [command line](src/protobench/app.py).
  Existing scripts must still be able to select a settings file with `--settings-file`,
  read the version with `--version` and verify startup with `--check-start`. Check the
  exit code and the `CHECK-START OK` line that build scripts rely on.
- **Settings and profiles.** Open saved settings and [import a profile](packages/ui/src/protobench_ui/application/settings/profile.py)
  from the previous version. Check that values survive and that importing a profile leaves
  sessions and window layout alone. If older versions must read new files, test that
  direction too.
- **ABI.** Where binary compatibility is guaranteed, verify that existing binaries still
  work without recompilation. Check file formats separately.

Before `1.0.0.0`, public interfaces may change. On the `0.x` line a settings format change
requires at least a `MINOR` increment and a migration in
[Settings.migrate()](packages/ui/src/protobench_ui/application/settings/facade.py) that preserves existing
values. The `meta/format` key stores the settings format number (`CURRENT_FORMAT`), which
is independent of the application version.

## Writing and comparing versions

Each component is a nonnegative integer. Compare components numerically from left to
right. For example, `2.3.4.9 < 2.3.4.10 < 2.3.5.0`.

Set `version` only in [pyproject.toml](pyproject.toml). The program reads the installed
package metadata through [version.py](src/protobench/version.py). Check the number printed
by `python -m protobench --version` and by the packaged executable against the splash
screen, About box, licences window, release folder and package name.

Collect changes under `in development` in [CHANGELOG.md](CHANGELOG.md). At release time,
date the section and tag the release commit `vMAJOR.MINOR.PATCH.TWEAK`.

In three-component SemVer, a prerelease follows a hyphen and precedes the corresponding
release in version order, as in `2.4.0-rc.1 < 2.4.0`. Build metadata follows a plus sign,
as in `2.4.0+build.17`, and does not affect precedence. In the four-component scheme,
`TWEAK` counts when comparing versions.

Keep published versions and their contents unchanged. Publish any correction under a new
version number.
