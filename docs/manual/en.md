# ProtoBench - User Manual

ProtoBench version `0.1.0.0` (development stage, built from `master` with library and export updates). Other manual language: [Русский](ru.md). Documentation index: [README](README.md).

This manual describes what the program actually does in this build. Button captions, menu items, tabs, and field labels are quoted in backticks exactly as they appear in the English interface dictionary (`en.toml`). Menu names are written without `&` (the ampersand in a dictionary value only marks the keyboard mnemonic letter). The decimal separator is always a period `.`, including in expressions, parameter values, and exports. Where a capability exists in the core or Python API but is not yet wired into a settings page or panel button, the text says so explicitly so that nobody expects a missing control at the bench.

<a id="contents"></a>
## Contents

- [1. Introduction and quick start](#sec-intro)
  - [1.1 Purpose and capabilities](#sec-purpose)
  - [1.2 First launch and the main window](#sec-first-window)
  - [1.3 Built-in example: photometer simulator](#sec-ux35)
  - [1.4 Command-line options](#sec-cli)
  - [1.5 Basic bench workflow](#sec-workflow)
- [2. Editions and the protocol library](#sec-editions)
  - [2.1 Client and Extended builds](#sec-edition-kinds)
  - [2.2 Read-only reference protocols](#sec-ref-readonly)
  - [2.3 The button to create your own copy](#sec-ref-copy)
  - [2.4 Starter programs and running a copy](#sec-program-run)
  - [2.5 Saving your own copies of a set](#sec-save-copies)
- [3. Connections, channels, and sessions](#sec-connections)
  - [3.1 Connection panel and channel types](#sec-conn-panel)
  - [3.2 Serial port](#sec-serial)
  - [3.3 TCP and UDP](#sec-network)
  - [3.4 USB generic and USB HID](#sec-usb)
  - [3.5 Raw Ethernet L2 frames](#sec-ethernet)
  - [3.6 Connection profiles and settings profile](#sec-profiles)
  - [3.7 Session tabs and the terminal](#sec-sessions-terminal)
  - [3.8 Exchange log and traffic capture](#sec-exchange-capture)
  - [3.9 Reconnection, channel lease, and safe closing](#sec-lease-reconnect)
- [4. Protocol editor](#sec-protocol-editor)
  - [4.1 Files, opening, importing, and saving](#sec-proto-files)
  - [4.2 Metadata, commands, groups, and parameters](#sec-proto-model)
  - [4.3 Frame blocks and field types](#sec-blocks-types)
  - [4.4 Prefixes, length, checksums, and escaping](#sec-framing-crc)
  - [4.5 Override scopes and byte rules](#sec-overrides)
  - [4.6 Interactive blocks and frame preview](#sec-frame-blocks)
  - [4.7 Frame reception and response matching](#sec-response-match)
  - [4.8 Channel variants, value tables, and channel hints](#sec-variants-channels)
  - [4.9 JSON, YAML, INI, and unknown fields](#sec-interchange)
- [5. Device simulator and virtual world](#sec-simulator)
  - [5.1 Entry points: GUI and Python API](#sec-sim-entry)
  - [5.2 The protobench.device format](#sec-device-format)
  - [5.3 State machine rules and replies](#sec-device-rules)
  - [5.4 Fault injection and transport factories](#sec-sim-faults)
  - [5.5 The shared W30 and UX35 world](#sec-world-sim)
- [6. Programs and experiments](#sec-programs)
  - [6.1 Experiment model and roles](#sec-exp-model)
  - [6.2 Binding roles to sessions](#sec-role-binding)
  - [6.3 Step kinds and the properties panel](#sec-step-kinds)
  - [6.4 Variables and the expr expression language](#sec-expr)
  - [6.5 Monitors and guards](#sec-monitors-guards)
  - [6.6 Preflight checks and limits](#sec-preflight)
  - [6.7 Run, pause, hold, and stop lifecycle](#sec-run-lifecycle)
  - [6.8 Role cleanup and safe state](#sec-cleanup)
  - [6.9 Trial run and time scale](#sec-dry-run)
  - [6.10 Run logs and recovery](#sec-journal-status)
- [7. Plots](#sec-plots)
  - [7.1 Plot area and settings panel](#sec-plots-area)
  - [7.2 Series, X axis, and derived series expressions](#sec-plot-series)
  - [7.3 Axes, ranges, grid, and second Y axis](#sec-plot-axes)
  - [7.4 Series alignment, hold-back, and run overlays](#sec-alignment)
  - [7.5 Plot templates](#sec-plot-templates)
- [8. Image and data export](#sec-export)
  - [8.1 The export dialog and its segments](#sec-export-dialog)
  - [8.2 PNG, SVG, and PDF images](#sec-export-images)
  - [8.3 CSV: table layouts and dialect](#sec-export-csv)
  - [8.4 XLSX workbook: data sheet and meta sheet](#sec-export-xlsx)
  - [8.5 Full run bundle and safe CSV opening](#sec-run-bundle-safety)
- [9. Settings, appearance, keys, and licences](#sec-settings)
  - [9.1 Colour themes and screenshot gallery](#sec-themes)
  - [9.2 Interface language and live retranslation](#sec-language)
  - [9.3 Settings pages and behaviour options](#sec-settings-pages)
  - [9.4 Panel layouts](#sec-panel-layouts)
  - [9.5 Keyboard shortcut editor and conflicts](#sec-keys-editor)
  - [9.6 Default shortcuts and active session controls](#sec-keys-defaults)
  - [9.7 Settings storage, INI protection, and S7 recovery](#sec-settings-storage)
  - [9.8 Licences, about window, and source offer](#sec-licences)
- [10. Troubleshooting](#sec-troubleshooting)
  - [10.1 Where to read diagnostics](#sec-diagnostics)
  - [10.2 Symptom - cause - remedy table](#sec-trouble-table)
  - [10.3 Backups, safe reset, and diagnostic package](#sec-backups-reset)
- [11. Appendices](#sec-appendices)
  - [11.1 Building from source and deploy.py](#sec-build-appendix)
  - [11.2 Verified sample protocol and test vectors](#sec-verified-example)
  - [11.3 Verified sample experiment](#sec-verified-experiment)
  - [11.4 Glossary and screenshot provenance](#sec-glossary-provenance)

<a id="sec-intro"></a>
## 1. Introduction and quick start

### 1.1 Purpose and capabilities

<a id="sec-purpose"></a>
ProtoBench is an engineering desktop workbench for byte-level communication with instruments. A device can be connected over a serial UART/COM port (including network serial ports), a TCP client socket, a TCP server socket or UDP socket, USB bulk/interrupt/control or HID reports, or raw Ethernet Layer 2 frames. A protocol is described once in a declarative version 1 file (`protobench.protocol`, `format_version` = 1): request and response frame layouts, fields and their types, byte order, length rules, checksums, byte escaping, timeouts, channel variants, and per-command overrides.

On top of a protocol description, the program builds and parses frames through one shared engine used by the editor preview, the terminal, and programs. Around that exchange sit session tabs with independent channels and undo stacks, an Exchange log with filters and field decoding, multi-format traffic capture to disk, a protocol editor with an interactive frame-block strip, experiments (`protobench.experiment`) with roles, steps, conditions, loops, parallel branches, monitors, guards, and a cleanup block, plus plots with series alignment and image/tabular export.

The application is written in Python with a PySide6 (Qt 6, 6.9.x series) interface. All UI strings come from two dictionaries: Russian (`ru`) and English (`en`). Protocol, experiment, connection-profile, and settings files are passive data when opened: reading or importing a file never executes arbitrary code, never opens a socket to a physical instrument by itself, and never starts a periodic sender. Expressions are evaluated by a restricted interpreter with its own lexer and parser - there is no Python `eval`, no imports, and no filesystem access.

Verified target environments are Linux and Windows. Code paths for macOS exist for individual channels, but packaging and native hardware acceptance on macOS are outside the verified release matrix. Raw Ethernet L2 on macOS additionally requires `libpcap` and access to BPF devices.

### 1.2 First launch and the main window

<a id="sec-first-window"></a>
Run from source with `venv312/bin/python -m protobench` (after creating the environment with `ci.py`), or launch the `ProtoBench` executable inside a built distribution folder. A splash screen with the version number is shown briefly at startup; its language and theme are read directly from `ui/language` and `ui/theme` of the settings file with a safe pre-parser before the main application modules are loaded.

The main window is titled `ProtoBench` in both languages and has a minimum size of `960 x 600` logical points. On a first launch with no saved geometry, it opens at `1280 x 800`. The menu bar has exactly six top-level menus: `File`, `Edit`, `View`, `Session`, `Settings` (stored in the dictionary as `Se&ttings`), and `Help`. A `Program` menu string exists in the dictionary (`menu.program`), but it is not added to the main menu bar.

The centre is occupied by session tabs. Initially one tab is open with the automatic name `Session 1`. The right end of the tab bar holds the new-session button. Tabs are closed with the cross on the tab and reordered by mouse drag. Unsaved protocol changes are marked with a dot after the session name; a running or prompting program appends ` [running]`, ` [dry run]`, or ` [operator prompt]` to the tab title.

Each session tab is divided into three zones:

- On the left is the `Connection` panel. Until a channel type is chosen, it prompts you to select a connection type. The panel can be hidden with `View` -> `Connection panel` (`Ctrl+B`). On narrow windows it collapses to a narrow vertical strip with an icon button; reopening it shows it over the work area, and `Esc` closes the overlay.
- On the right is the work area with four fixed-order tabs: `Terminal` (`Alt+1`), `Protocol` (`Alt+2`), `Program` (`Alt+3`), and `Plots` (`Alt+4`). They can also be switched from the `View` menu.
- On first launch, select `Exchange` in the narrow strip at the bottom to see the message table. Subsequent launches restore the saved layout. The expanded panel is a detachable dock with tabs `Exchange`, `Events`, and `Problems`. `View` -> `Exchange panel` (`Ctrl+J`) hides and restores the whole bottom dock and also restores it from a collapsed strip. `View` -> `Events` and `View` -> `Problems` select the corresponding tab of the bottom dock.

Scrolling over a closed list or a numeric field scrolls its surrounding area. Focus and values stay unchanged. An open list scrolls independently. Hold `Shift` to scroll horizontally.

`Defaults` affects the current group. In Settings it restores the current View, Language or Behaviour page. In the catalog it restores the selected device preset. Terminal defaults restore the mode, line ending and repeat options while keeping the input text. In Observation, reset the filters and recording limits separately. Use the corresponding Exchange menus to restore display and recording defaults. To reset the entire settings profile, use the profile reset command.

Inside a fresh session, the `Terminal` tab shows the start card `Where to start` until a connection type is chosen. The card holds its heading, hint, a `Language:` combo with `Русский` and `English`, a `Theme:` combo, the main button to open the built-in example, and a `Connection profiles...` button. As soon as a channel type is selected on the left panel, the start card is replaced by the manual terminal controls (input line, `HEX`, `Text` or `Command` mode, `Send` button, repeat controls, and counters). To get back to the start card with the example button, create a new session (`Ctrl+T`) with the connection type left unselected.

The status bar at the very bottom shows the latest status or translated error message on the left (for example `Ready` where applicable, or `Profile, protocol and program loaded...`) and stream rates on the right. Status messages are stored as a message code plus arguments, so they are automatically retranslated when the interface language changes.

Below is the main window in the `Light` theme with the start card:

![ProtoBench main window with start card in Light theme](screenshots/en/light/start.jpg)

### 1.3 Built-in example: photometer simulator

<a id="sec-ux35"></a>
The fastest way to see a channel, protocol, program, and decoded exchange working together is to press `Open example: photometer simulator` on the start card (tooltip: `Start the photometer simulator on 127.0.0.1 and load its profile, protocol and program`).

One press performs the following sequence:

1. Starts a local TCP simulator server inside the same process on `127.0.0.1` and an ephemeral port assigned by the OS (not a fixed port number). The server models the shared W30 thermostat and photometer physical world with random seed `42`, absorbance noise `0.0`, and measurement delay `5` ms, so its replies are deterministic and the simulator never exposes itself on non-loopback network interfaces.
2. Writes two files into an `examples` subfolder next to the active settings file: protocol `photometer_protocol.json` and program `photometer_program.json`. Names inside the files are localized to the current language: the protocol is named `Photometer simulator` (key `start.example_name`), the program is named `Photometer absorbance example` (`start.example_program_name`).
3. Opens this protocol in the `Protocol` tab and the program in the `Program` area. Files are written atomically and rewritten only when their content differs.
4. Creates or updates a dedicated managed TCP client connection profile named `Photometer simulator` in the `profiles` folder next to the settings file. Its file name is deterministic, so opening the example again in another language does not spawn duplicate profiles or overwrite user profiles that happen to share the visible name (a conflicting foreign profile name gets a ` (example)` suffix). The profile is applied to the current connection panel and the session connects to the simulator automatically.

When it finishes, the status bar shows one of two main messages. If the channel is open, opening, or reconnecting, it shows `Profile, protocol and program loaded. The session is connected or connecting to 127.0.0.1:{port}. Press Run to measure absorbance.` (with the real port). If the server is listening but the channel has not opened yet, the message asks you to press `Connect` and then `Run`. If the simulator server factory is unavailable in the build, the message `The photometer simulator is unavailable in this build.` is shown.

The teaching photometer protocol has identifier `w30_photometer` and four commands with a single-byte code:

| Command ID | Code HEX | Role in the teaching model |
| --- | --- | --- |
| `start` | `10` | Switch the lamp on and start warm-up/measurement; the reply already carries field `A`. |
| `lamp_off` | `13` | Switch the lamp off (the lamp's safe state). |
| `measure` | `20` | Perform an absorbance measurement cycle and return the current `A`. |
| `read_a` | `21` | Read the current absorbance value without starting a new measurement cycle. |

A request frame consists of the single command-code byte. A response is always exactly 6 bytes, framed with `receive.mode` = `fixed` and `size` = 6, and matched with rule `echo` (the first response byte equals the command code): byte 0 is the echoed code, bytes 1-4 are float field `A` of type `f32` in big-endian IEEE-754 order, and byte 5 is integer field `status` of type `u8`. For example, to `lamp_off` (`13`) the model replies `13 00 00 00 00 00`, where absorbance `A` is `0.0` and `status` is `0`. The default protocol response timeout is `500` ms; the example program role sets `response_timeout_ms` = `1000` ms.

The teaching program has five top-level steps (the loop row expands to show its children):

| Order | Step kind | What it executes |
| --- | --- | --- |
| 1 | `Send command` | `start` on role `photometer`. |
| 2 | `Wait` | Fixed `40` ms warm-up pause. |
| 3 | `Loop` | `3` repeats: send `measure`, `Plot point` for series `absorbance`, and a `40` ms pause. |
| 4 | `Send command` | Control read with `read_a`. |
| 5 | `Send command` | Normal lamp switch-off with `lamp_off`. |

Role `photometer` also has a cleanup block with a `5000` ms `deadline_ms` and one `lamp_off` send so the lamp is switched off after an error or manual stop as well.

![Photometer example connection panel and exchange in Forest theme](screenshots/en/forest/connection.jpg)

### 1.4 Command-line options

<a id="sec-cli"></a>
`app.py` accepts only the flags listed below; there are no hidden startup flags.

| Flag | Purpose and behaviour |
| --- | --- |
| `--settings-file PATH` | Use the specified INI settings file instead of the standard per-user `ProtoBench.ini`. All sibling directories (`profiles`, `drafts`, `examples`, `library_copies`) are built relative to the folder of this file. Useful for benches with separate configurations and for isolated tests. If the parent directory exists and is writable, the file is created when settings are saved. If an existing file cannot be read safely, settings stay in memory and do not overwrite the original file on disk. |
| `--check-start` | Build self-test mode: starts the program, paints the main window, performs a real exchange through an internal simulator (raw loopback packet `00 16 5b ff` and a protocol exchange), prints `CHECK-START OK first_paint_ms=... simulator=ok protocol=ok` and exits with code `0`. On failure it prints `CHECK-START FAILED ...` and exits non-zero (`1`, or `3` on first-paint timeout). It uses its own temporary settings file in an isolated folder and does not modify user settings. |
| `--version` | Prints the version (for example `0.1.0.0`) to standard output and exits immediately without creating a window. A Windows windowed build without a console may have no standard output attached. |
| `-h`, `--help` | Prints `argparse` help for these options and exits. |

```bash
./ProtoBench --settings-file /tmp/pb-stand-a/settings.ini
./ProtoBench --version
./ProtoBench --check-start
```

### 1.5 Basic bench workflow

<a id="sec-workflow"></a>
A typical bench session follows a safe sequence in which nothing reaches the instrument until you explicitly ask for it:

1. **Describe or open the protocol.** Open your protocol file in `Protocol` (`Ctrl+O`), import a JSON/YAML/INI file into a fresh unlinked draft, or build a new protocol with blocks. Check the `Frame HEX` preview against a known frame from the device manual. In the Client edition the built-in protocol library is not bundled; use your own protocol files.
2. **Configure and open the channel.** On the `Connection` panel choose `Connection type`, pick `Device` (or enter a path/`host:port`), review `Main settings` and `More settings`, and press `Connect` at the bottom of the panel. Wait until the channel state is `Open` (or the localized state label shown in the panel) and the `Connect` button has switched to `Disconnect`. Applying a saved connection profile also does not open the channel by itself - press `Connect` afterwards.
3. **Check a request and its reply.** In `Terminal`, choose `Command`, enter a request ID and any parameters (Section 3.7), then press `Send`. Enable `Decoding` in `Exchange` and inspect the reply fields in `Record decoding`. To send exact frame bytes instead, copy them from `Frame HEX` into `HEX` mode. The log shows transport details for raw data.
4. **Prepare and bind an experiment.** Open a program file with `Open...` on the `Program` area, check `Role bindings` so every role points to an open session with `Compatible` in the `Compatibility` column. If roles show `No session bound`, select the correct session in the role's `Session` combo.
5. **Test logic without hardware first.** Enable `Trial run on the simulator` and press `Run` in the `Program` area to run the document on virtual clocks. Understand what this does in the current build (Section 6.9): it runs a deterministic `DryRunDriver` logic simulation, not network frames against a device server. For real frame exchange against a simulated instrument, connect a `TCP client` session to the photometer example server or to your own simulator server from Chapter 5.
6. **Save results.** Clear `Trial run on the simulator` before a real run. To capture the traffic, choose `Start capture` in `Exchange` before pressing `Run` (`F5`). Each real run creates a log. Use `File` -> `Run logs...` to export the measurements (Section 6.10).
7. **Finish safely.** Always let the cleanup block run. If the `Cleanup result` card reports `device unreachable` or `failed` for any role, physically check and make safe lamps, heaters, valves, and actuators before pressing `Acknowledge` (Section 6.8).

<a id="sec-editions"></a>
## 2. Editions and the protocol library

### 2.1 Client and Extended builds

<a id="sec-edition-kinds"></a>
Two delivery editions are built from the same application code, with the same window layout and file formats:

- **Client build** - the public default build (`deploy.py` without `--edition`). Its `_internal/protobench/resources/library` directory contains neither `manifest.json` nor `programs_manifest.json`, so the build carries no bundled reference protocols and no starter programs. The build stage explicitly verifies that these manifests are absent from a Client artefact. In a Client build, pressing the `Library` button on the protocol editor toolbar shows an information message with text `This build has no bundled protocols. Use Open protocol to choose a file.` The `Program examples` button in the `Program` area opens a window titled `Bundled program examples` with text `This build has no bundled starter programs.` and a `Close` button. Working with any of your own protocol and program files is fully supported in the Client build.
- **Extended build** - a build bundled with a pre-verified reference library set. `deploy.py --edition extended --library-input PATH` accepts a flat library directory containing protocol manifest `manifest.json`, starter-program manifest `programs_manifest.json` (optional for programs), and exactly the flat `.json` files declared by those manifests. The build verifies identifier grammar and uniqueness, safe flat relative file names (no directory traversal and no symlinks), 64-character lowercase hex sha256 digests, matching `protocol.id` and `protocol.version` against the manifest, and presence of every protocol referenced by a program's roles. Unrelated files (tools, logs, vectors) in the input folder cause a build error. Both builders check the bundled files and digests again. Any mismatch stops the build. Extended release folders get a `-extended` suffix (unless a custom `--release-root` is passed), so they do not overwrite the Client release folder.

A protocol manifest is an object with an `entries` array; each entry has `kind: "protocol"`, `id`, a frozen `version` string (date or revision), `digest` (canonical document sha256, 64 lowercase hex digits), and `path` (flat file name `<id>.json` beside the manifest). The starter-program manifest is structured similarly (`kind: "program"`, `key` matching 1-64 characters of letters, digits, `_`, or `-`, `version`, `digest` = sha256 of the exact program file bytes, and flat `path`). Manifest reads are capped at `1` MiB; duplicate keys and duplicate paths in program manifests are rejected. If `programs_manifest.json` is absent, the starter-program list is simply empty without a read error.

Reference entries are described in this manual in generic terms - as a reference protocol from the library and a starter program. The concrete composition of a library set depends on the Extended delivery. Private reference tables are deliberately not listed in this public manual or shown in public screenshots (all screenshots in this manual come from a Client build without library manifests).

**Prepare a device session**

In the Extended build, stop the program and disconnect the channel. Select `Device catalog` to the right of the session tabs. Search by name or protocol ID. Use `Device class` to narrow the results. The icon next to each name identifies its class. When a picture is available, compare it with your instrument. For similar models, check the protocol ID and the connection type. Select `All classes` to include devices without a class. The Client build has no bundled profiles.

Choose a device and review the channel settings. The `Example program` list contains compatible single-device programs. Select `Keep current program` to preserve the program in the editor. For programs with multiple roles, use the program library.

Select `Use in session`. The application opens the read-only reference protocol, fills in the connection settings and loads the example if you selected one. After checking the settings, connect the device and run the program manually. To inspect just the protocol, open the library on the protocol tab.

### 2.2 Read-only reference protocols

<a id="sec-ref-readonly"></a>
To open a reference protocol in an Extended build, switch to `Protocol` (`Alt+2`) and press `Library` on the editor toolbar. A modal picker titled `Bundled protocol library` opens with the label `Select a reference protocol to view`. After you choose an entry, it is re-read from the application resources with manifest verification: a bounded byte count is read, the `(id, version, digest)` triple is checked, absence of an `x-library` marker in the original library entry is verified, and the file's membership in `entries` is confirmed.

The selected protocol opens in an explicit read-only mode. Above the command table and frame strip, a banner with the `library.reference_banner` format appears:

`Read-only reference protocol {id}, revision {version}, sha256 {digest}. Create your copy to edit and save.`

Here `{id}`, `{version}`, and `{digest}` are the reference protocol identifier, its frozen library revision (typically a date `YYYY-MM-DD` or a revision string such as `YYYY-MM-DD-rN`), and its manifest sha256 digest. `version` denotes the library source revision, not necessarily the instrument firmware version: choose the reference revision that matches your device's age and specification.

In read-only mode, property fields and interactive block editing are locked; `Save` (`Ctrl+S`), `Save as...` (`Ctrl+Shift+S`), and `Export protocol...` are disabled, while `Create your copy` on the banner is active. Bundled files inside application resources are never overwritten. If you copy commands from a read-only reference into another normal protocol, the program asks for confirmation (`The selected commands contain bundled library data. Paste them into this protocol?`). Saving a copy that carries the `x-library` marker likewise asks `This copy includes data from the bundled library. Save it to the selected file?` confirmation about bundled library data. Respect the library's distribution terms before sharing such a file with third parties.

### 2.3 The button to create your own copy

<a id="sec-ref-copy"></a>
The button `Create your copy` (tooltip: `Create an editable user copy of this reference protocol with a new id`) materializes an editable user draft directly in the open protocol editor. The library file helper performs four steps:

1. Writes an origin object `x-library` into the root of the copy with exactly three fields: `{"id": entry.id, "version": entry.version, "digest": entry.digest}`. It records the original library identifier, its frozen revision, and the original manifest digest. The marker lives among tree extensions and survives saving to JSON, YAML, or INI.
2. Replaces `protocol.id` of the copy with a fresh random identifier `uuid4().hex` - 32 lowercase hex digits without hyphens - so the copy never collides with the library original by protocol ID.
3. Leaves `protocol.version` initially inherited from the source document (you can change it in the `Version` property field to your own revision label). The `app.version` header is updated to the running editor version when the file is actually saved.
4. Clears read-only mode, hides the reference banner, unlocks property fields and frame blocks, and re-enables `Save`. The copy is not written to disk yet: press `Save` (`Ctrl+S`) or `Save as...` (`Ctrl+Shift+S`) and choose your own folder. Application resource folders are never used as a save target for user copies.

The saved copy file therefore contains both a new `protocol.id` and the `x-library` provenance marker pointing to the reference it came from. Further editing behaves like any other protocol with the shared `Undo` (`Ctrl+Z`) / `Redo` history. Reopening the original reference later through `Library` opens it again read-only from the verified bundled resource.

### 2.4 Starter programs and running a copy

<a id="sec-program-run"></a>
Starter programs are opened from the `Program` area (`Alt+3`) via the `Program examples` button on the second toolbar row. In an Extended build with programs, it opens the modal window `Bundled program examples`:

- label and combo box with accessible name `Starter program` (`library.entry_label`);
- each entry formatted as `{key} - version {version} (sha256 {digest})`;
- a preview line `Name: {name}; roles: {count}; revision: {version}` (or `Program preview is unavailable for this entry.` if the preview cannot be read);
- three action buttons: `Open copy to run`, `Create my copies`, and `Cancel`.

Clicking `Open copy to run` runs the `_on_library_run_copy` flow:

1. The verified library program file and all verified library protocols referenced by its roles are written unchanged (same bytes, IDs, and digests) into a fresh isolated subfolder of your local copy cache: `<settings folder>/library_copies/<slug>-<12 hex digits>/`. Writing into the library itself is rejected by path checks. Protocol file names are flat base names placed next to the program file so relative `ProtocolRef.file` paths resolve directly.
2. The program is opened in the `Program` area of the current originating session tab (asking first to confirm discarding unsaved program edits if present). Each referenced protocol is then opened in a protocol editor: the first in the originating session tab, and each additional distinct protocol in a newly created session tab. The originating tab stays on `Program` and becomes the current session tab; extra tabs open on the `Protocol` editor.
3. For each target tab, channel opening is checked: if the channel is `Closed` or `Connection failed` and its `Connect` button is enabled, the program clicks it automatically. States such as `Open`, `Opening...`, and `Reconnecting...` count as already open or connecting.
4. A one-shot map of pending role-binding targets is registered (which role should be bound to which target session). Initially roles without an open channel have a temporary empty target so automatic own-session binding does not grab the wrong channel. As soon as a target session's channel reaches the `OPEN` state, session synchronization rebinds the role to that channel (`rebind_role`) and removes that entry from the pending map. Once the pending map is empty, it is discarded and performs no further rebinding.
5. Manual user rebinding is never overridden by this automation. Any manual change of a role's session in `Role bindings` (`binding_rebound`) immediately removes that role from the pending map (and hold-rebinding removes it from the hold map as well).

Exactly one of two status messages is shown after opening a run copy:

- `Starter copy opened from {path}; protocols loaded and channel ready or connecting.` (`library.program_run_ready`) - all needed protocols opened, all expected roles entered the target map, and target channels are open or connecting;
- `Starter copy opened from {path}; protocols loaded. Channel is connecting, or select and connect a channel to run.` (`library.program_run_pending`) - otherwise, for instance if a target tab has no channel type configured, the connect button is disabled, a file failed to open, or an explicit device selection is needed.

After `Open copy to run`, check each session that opened. If needed, choose a `Device` under `Connection` and press `Connect`. Return to the session with the program and check `Role bindings`. Use the `Session` list to select a specific instrument for a role. Once each role shows `ready` and `Compatible`, choose `Run` or press `F5`.

### 2.5 Saving your own copies of a set

<a id="sec-save-copies"></a>
The second button in the examples window, `Create my copies`, creates an independent user set of files in a folder you choose, unlike `Open copy to run` which works with byte-identical originals in a working cache folder.

Steps of `Create my copies`:

1. Verifies manifest entries and presence of all protocols referenced by the program roles. Opens a system save dialog titled `Save program copy as` with filter `Programs (*.json)`. If the entered file name does not end in `.json`, the `.json` extension is enforced. Both the target program file and its parent folder must lie outside the bundled library resource directory.
2. If the target program file already exists, asks `Replace the existing file at {path}?` with `OK` and `Cancel`. Choosing `Cancel` leaves every source file untouched.
3. Clones each required reference protocol via `files.copy(entry)`: a fresh random 32-hex `protocol.id` and an `x-library` origin record (`id`, `version`, `digest` of the source reference). Cloned protocol file names are derived from a safe stem of your chosen program name plus an index so they never collide with the program file or with each other. Each cloned protocol is codec-validated and round-trip re-encoded with digest identity verification, producing canonical JSON.
4. Retargets all role `ProtocolRef` references in the program tree from the original reference IDs to the clones (`retarget_program_protocol`): new clone `id`, its `version` (if declared), flat relative `file` name next to the program, and the new canonical sha256 `digest` of the cloned protocol. The role and step structure itself - expressions, command IDs, parameters, and cleanup blocks - is unchanged.
5. Validates the retargeted program with its codec, runs `preflight` against the cloned protocol models requiring zero preflight error findings, and encodes it with round-trip digest verification. Path escapes outside the chosen folder and symlink targets are rejected.
6. Writes the whole set (all `.json` protocols plus the final `.json` program) as one coherent set transaction: contents are first prepared into temporary files, then moved into the target folder, and if a failure occurs partway through, already-moved files are rolled back. You never end up with a new program file pointing at an old protocol set or with half a set of clones.

On a validation failure, permission problem, or attempt to write inside the library, the message `Could not create user copies from the library. Check the target folder and file permissions.` is displayed. After a successful save, the user `.json` files can be moved together as a self-contained program folder and opened with `Open...` in the `Program` area. When moving the set, keep all its cloned protocol files in the same folder next to the program file because `ProtocolRef.file` links are relative.

<a id="sec-connections"></a>
## 3. Connections, channels, and sessions

### 3.1 Connection panel and channel types

<a id="sec-conn-panel"></a>
The `Connection` panel on the left belongs to the current session tab: every session holds its own selected channel, channel settings draft, selected connection profile, and connection state. At the top of the panel is `Connection profiles...` (also in `File` -> `Connection profiles...`). Below it are:

- `Connection type` with default `Choose a type...` and exactly seven channel types;
- `Device` (found devices of that type plus a manual-path item for serial ports), a refresh-list button next to the list;
- checkbox `Canonical view`: when checked, system names are listed first; when unchecked, your own names come first;
- device and connection action buttons, the `About the device` card with `Identified by: ...`, and buttons `Rename` (your alias name), `Forget name`, `All details`, and `Wait and connect`;
- `Main settings` and a `More settings` section with searchable advanced parameter groups (`Find a setting`, `Only changed` with `{count} changed`).

| Label in the list (EN) | Label in RU UI | Transport opened |
| --- | --- | --- |
| `Serial port` | `Последовательный порт` | Classic UART/COM port via pyserial or a serial URL (`loop://`, `rfc2217://`, `socket://`). |
| `TCP client` | `TCP клиент` | Outgoing TCP connection to a given `host:port`, optionally with TLS. |
| `TCP server` | `TCP сервер` | Listening local address and port, accepting multiple clients, with a target-peer choice for sends. |
| `UDP` | `UDP-сокет` | UDP datagrams with local bind, remote address, broadcast, and multicast support. |
| `Ethernet L2 (raw frames)` | `Ethernet L2 (сырые кадры)` | Layer 2 frames via a Linux raw socket or Npcap/libpcap. |
| `USB generic` | `USB общий` | Bulk, Interrupt, and Control transfers via pyusb with bundled libusb (`libusb-package`). |
| `USB HID` | `USB HID-устройство` | HID report exchange via `hidapi` (Windows/macOS) or `hidraw`/sysfs (Linux). |

Device discovery runs in the background off the GUI thread. The list auto-refreshes every second while visible (`The list refreshes every second while it is visible.`). When no devices of the chosen type are present, `No devices of this type found` is shown; when no type is chosen yet, the hint `Choose the connection type first: the list of devices of that type appears below.` is displayed.

An own name (alias) helps recognize the same instrument after moving its USB plug. `Identified by` in `About the device` states the key tier used: serial number, USB socket, system path, MAC address, system interface name, or network address. Own names are allowed only for devices with a sufficiently stable key and a unique representation; if two identical devices are connected simultaneously, naming is refused (`Several connected devices look the same: an own name is not possible.`). Alias registry limits are `200` names and `65536` total characters. Renaming and removing aliases participate in the main window `Undo` / `Redo` history.

`Wait and connect` is useful for a device that resets when powered on: the session waits for the selected device to appear in discovery and begins connecting automatically as soon as it returns. For an absent device listed under `Not found now (named devices)`, connecting is disabled with reason `The device is not connected now: connecting is not possible.`

Use `Connect` and `Disconnect` at the bottom of `Connection` to open and close the channel. Use `Wait and connect` if the device is expected to appear later. `Ctrl+K` disconnects the active session. `Session` -> `Reconnect` (`Ctrl+Shift+K`) requests a new connection. To assign a shortcut to `Connect`, open `Settings` -> `Keyboard shortcuts...` (Section 9.6).

Channel state strings come from `channel.state`: `Closed` (`closed`), `Opening...` (`opening`), `Open` (`open`), `Reconnecting...` (`reconnecting`), `Closing...` (`closing`), `Not responding` (`stuck`), and `Connection failed` (`failed`). State transitions (`Opening...`, `Open`, etc.) are also written to the `Exchange` log as `Event` records.

`All details` opens the detailed device-properties panel (beside or over the work area when space is tight). Its groups are `ProtoBench`, `Identity`, `Location`, `System`, `Device descriptor`, `Configuration`, `HID`, `USB`, `Addresses`, `State`, and `Rights`, with columns `Field`, `Value`, `Source`. Here you can read rights warnings (`Raw frames need extra rights (on Linux: CAP_NET_RAW).` and USB access warnings) plus VID:PID, serial number, interface and alternate-setting numbers, USB endpoint addresses and transfer types, HID report sizes, MAC address, MTU, and network interface flags. Press `Esc` to close this panel.

### 3.2 Serial port

<a id="sec-serial"></a>
For `Serial port`, pick a port in `Device` or choose `Custom path: rfc2217://, socket://, /dev/...` at the bottom of the list to focus the path input (placeholder `COMx, /dev/tty*, rfc2217://, socket://`).

| Label | `SerialSettings` field | Values, defaults, and constraints |
| --- | --- | --- |
| `Baud rate` | `baudrate` | Standard list from `1200` to `921600` (including `9600`, `115200`, `230400`), default `115200`. A custom positive integer baud rate supported by OS and driver can be typed; otherwise `Enter a positive integer baud rate accepted by the operating system.` is shown. |
| `Data bits` | `data_bits` | `5`, `6`, `7`, or `8`; default `8`. |
| `Parity` | `parity` | Five options: `None` (`none`), `Even` (`even`), `Odd` (`odd`), `Mark` (`mark`, Russian `Маркер (1)`), `Space` (`space`, Russian `Пробел (0)`). Default `None`. Mark/Space availability depends on pyserial support on the host OS. |
| `Stop bits` | `stop_bits` | `1`, `1.5`, or `2` (stored as strings), default `1`. On POSIX systems `1.5` is disabled because pyserial would silently substitute `2`: `1.5 stop bits are unavailable on this POSIX system: pyserial would silently select 2 instead.` |
| `Flow control` | `flow_control` | `None` (`none`), `RTS/CTS (hardware)` (`rts_cts`), `DSR/DTR (hardware)` (`dsr_dtr`), `XON/XOFF (software)` (`xon_xoff`), all passed to pyserial. Default `None`. |

Advanced groups under `More settings`:

| Group | Parameters inside and defaults |
| --- | --- |
| `Control lines` | `DTR at open` (on by default), `RTS at open` (on by default), `Manual line control` (enables manual `DTR` and `RTS` line changes while open), input-line indicators and `on`/`off`/`unknown` line states, `Send Break`, and `Break duration, ms` (default `250` ms). |
| `Timeouts` | `Read timeout, ms` (default `100` ms), `Write timeout, ms` (default `1000` ms), `Inter-byte timeout, ms` (blank = unset; for `rfc2217://` write timeout is not locally overridden in the backend). |
| `Buffers` | `RX buffer, bytes` and `TX buffer, bytes` (both default `4096`), `Flush buffers on open` (on by default). Explicit RX/TX buffer sizes are Windows-only: elsewhere disabled with `RX and TX buffer sizes can be set only on Windows.` |
| `RS-485` | `Enable RS-485`, `RTS high for transmission`, `RTS high for reception`, `Delay before TX, ms`, `Delay after TX, ms`, `Receive during transmission (loopback)`. On Windows only RTS high for TX / low for RX without delays or loopback is supported; other options are disabled with the `serial.capability.rs485_windows` explanation. Unsupported RTS levels, delays, or loopback on a given driver/OS are disabled with a tooltip reason. |
| `Access and turnaround` | `Exclusive access to the port` (on by default; Windows always opens exclusively: `Windows always opens a serial port exclusively; shared access is unavailable.`), `Minimum gap between frames, ms` (default `0`), `Delay between bytes, ms` (default `0`), `Custom XON byte (decimal)` and `Custom XOFF byte (decimal)` (default `17` and `19`, i.e. `0x11` and `0x13`). Custom XON/XOFF bytes are unsupported by pyserial, so these fields are disabled with a note that standard `0x11` and `0x13` are used. |

For virtual and network endpoints (PTYs, `loop://`, `socket://`, `rfc2217://`), physical UART-specific features such as DTR/RTS control or RS-485 levels can be unavailable with tooltip `This UART or RS-485 setting is unavailable for virtual and network endpoints.`

Serial URL schemes are validated strictly: if the path string contains `://`, its scheme (case-insensitive) must be one of `loop`, `rfc2217`, or `socket`; otherwise `Only loop://, rfc2217:// and socket:// serial URLs are supported.` is shown. For `loop`, the text after `loop://` must be either empty (`loop://`) or start with `?` (pyserial URL parameters such as `loop://?...`); an arbitrary suffix like `loop://foo` is rejected.

Loopback test without a cable:

1. Choose `Serial port`, choose `Custom path: rfc2217://, socket://, /dev/...`, and type `loop://`.
2. Press `Connect`. This opens pyserial's built-in loop handler: every byte written to the port comes back on read of the same port.
3. Leave the terminal in `HEX` mode (line endings are not appended in HEX mode), enter `AA 55 01`, and press `Send`. The `Exchange` log shows TX `AA 55 01` and mirrored RX `AA 55 01`.
4. To reach a network serial server, use a path such as `socket://127.0.0.1:7000` (raw TCP byte stream to a serial-over-TCP port) or `rfc2217://127.0.0.1:7000` (RFC2217 protocol with remote port-parameter control). With `rfc2217://`, baud rate and control lines are negotiated with the remote RFC2217 server.

### 3.3 TCP and UDP

<a id="sec-network"></a>
For `TCP client`, `TCP server`, and `UDP` (`UDP-сокет` in Russian), the main address is entered in `Address and port` (`connection.endpoint`, placeholder `host:port`). Validation is strict: IPv4 addresses and host names use `host:port`, and IPv6 addresses must be bracketed (`[::1]:5000`). Otherwise `Enter a valid host:port; IPv6 addresses use brackets.` appears. Port is validated as an integer; `0` is allowed for a local bind port (assigned by the OS) but not as a remote destination port.

| Group / parameter (EN) | Default and meaning |
| --- | --- |
| `Bind address` (`connection.network.bind_host`) and `Bind port` / `Local bind address` | Empty bind address = all local addresses (`Empty - all local addresses` hint). Local port `0` = OS assigns an ephemeral port. For UDP defaults are local `127.0.0.1:5000` and remote `127.0.0.1:5000`. |
| `Reconnect automatically` | Off by default for TCP client. Retries start with `Initial delay, ms` (default `500` ms) and double up to `Maximum delay, ms` (default `30000` ms): `After a connection failure the delay doubles up to the maximum. Retries continue until you disconnect.` Clicking `Disconnect` stops retry attempts. |
| `TCP server` group (for TCP server) | `Listen backlog` (default `16`), `Maximum clients` (default `16`), `Per-client buffer, bytes` (default `1048576`), `Send to` (`All clients` or `Selected client`). When sending to a selected client, choose a connected peer in `To` / peer list; otherwise sending is blocked (`Select a connected client before sending.` or `No client is connected to the server.`). |
| `TCP socket and timeouts` | `Connect timeout, ms` (default `5000`), `Disable Nagle algorithm (TCP_NODELAY)` (on by default to reduce small-command latency), `Keep-alive` (off by default) with `Keep-alive idle time, s` (`60`), `Keep-alive interval, s` (`10`), `Keep-alive probe count` (`3`), `Receive buffer, bytes` / `Send buffer, bytes` (`0` = keep OS size), `Reuse address (SO_REUSEADDR)` (off by default), `Linger on close` and `Linger time, s` (default `0`). |

Here `Keep-alive` means the OS-level TCP socket keep-alive mechanism, not application-level periodic polling from the protocol file. On Windows `Keep-alive probe count` cannot be set (`Windows cannot set the keep-alive probe count: only the idle time and the probe interval apply.`).

UDP options and multicast:

- `Reply to the last sender` (off by default). If enabled before any datagram has arrived and without an explicit remote host, sending is blocked with `No sender to reply to yet: receive a datagram first or set a remote host.`
- `Maximum datagram, bytes` (default `65507`, the IPv4 UDP payload limit; larger sends fail with `The datagram is larger than the configured maximum size.`).
- `Reuse address (SO_REUSEADDR)` and `Reuse port (SO_REUSEPORT)` (both off by default; `SO_REUSEPORT` is unavailable on Windows).
- `Broadcast (SO_BROADCAST)` for subnet or limited broadcast addresses.
- `UDP multicast` group: `Multicast groups` (comma-separated group addresses, e.g. `224.0.0.1, 239.1.1.1`; malformed lists give `Enter multicast group addresses separated by commas.`), `Multicast interface` (IPv4 address or interface index matching the address family), `Multicast TTL` (default `1`), and `Multicast loopback` (default on).
- One UDP socket uses exactly one address family: mixing an IPv4 bind (such as `0.0.0.0`) with an IPv6 remote target produces `IPv4 and IPv6 addresses are mixed: use one address family per UDP socket.`

TLS settings group (`TLS`) appears for `TCP client` and `TCP server`:

| Label | Model (`TlsSettings`) and behaviour |
| --- | --- |
| `Use TLS` | Enables encrypted TLS transport. Off by default. |
| `Server verification` | For a client, two options: `Certificate chain and host name` (`verify` - verifies both chain and host identity) and `Encryption only` (`encrypt_only` - verifies neither certificate nor host name). Selecting `Encryption only` opens a warning dialog titled `Encryption only` explaining interception risk and requiring an explicit click on `Enable encryption only`; without that confirmation the mode is not enabled. Use it only knowingly on a trusted bench network. |
| `Trusted certificates` | `System` (system trusted CA store) or `Custom CA file`, in which case `CA file` must be filled. |
| `CA file` | Path to a PEM CA certificate file (`Browse...`, filter `PEM certificates and keys (*.pem *.crt *.key);;All files (*)`). Validated as a usable trust store. |
| `TLS server name (SNI and identity)` | Optional SNI / certificate identity name when connecting by IP to a server whose certificate is issued for a DNS name. |
| `Present a client certificate` and `Certificate file`, `Private key file` | Client PEM certificate and matching private key for mutual TLS authentication. |
| `Client certificates` (on a server) | `Do not request` (`none`), `Request` (`request`), or `Require` (`require`). For a TLS server, server certificate and private key files are mandatory. |
| `Key password (not saved)` | Password for an encrypted private key. Kept only in process memory for the current session and never written to settings or a connection profile. Must be entered again for a new connection if the key is encrypted. |

Certificate and key file checks run in the background (`Checking TLS files...`). Security rules are strict: symlinks are rejected (`Symbolic links are not accepted for certificate and key files.`), only regular readable files up to `16` MiB are accepted, and a file that changes while being read is refused as unstable (`The certificate or key file changed while it was being read.`). After TLS negotiation completes, details show `Negotiated: {version}, {cipher}`.

### 3.4 USB generic and USB HID

<a id="sec-usb"></a>
For `USB generic` and `USB HID`, select the device in `Device`. Discovery reads USB descriptors and OS device nodes. Checkbox `Show all USB devices (including system-occupied)` includes interfaces claimed by system drivers or other applications (`The list includes every USB device reported by the system, including occupied ones.`). Devices are identified by serial number, physical USB port/socket path, or system path; `All details` shows the identity key plus VID:PID, manufacturer, product string, configuration/interface/alternate numbers, endpoints with address, direction, and transfer type, and the current driver.

Automatic reconnect requires a stable identity key: without a serial number or unambiguous USB port location, auto-reconnect is refused (`Automatic reconnect needs a unique serial number or USB port. Turn off automatic reconnect.`).

`USB generic` settings:

| Label | Model field and range / default |
| --- | --- |
| `Configuration` | `configuration` - USB configuration number (default `1`). Take it from the active descriptor in `All details`. |
| `Interface` | `interface` - claimed interface number (default `0`). Claimed until you disconnect. |
| `Alternate setting` | `alternate` - interface alternate setting that provides the endpoints (default `0`). |
| `OUT endpoint` | `endpoint_out` - address of the Bulk or Interrupt OUT endpoint; validated in `1..15` (`0x01..0x0F`, direction bit not set). Default `1` (`0x01`), entered in hex with `0x` display. |
| `IN endpoint` | `endpoint_in` - address of the IN endpoint with direction bit `0x80` set; validated in `129..143` (`0x81..0x8F`). Default `129` (`0x81`). Wrong addresses produce `Check the endpoint addresses and transfer type in device details.` |
| `Transfer type` | Three options: `Bulk` (`bulk`), `Interrupt` (`interrupt`), `Control` (`control`). Default `bulk`. Hints adapt to the mode: for Bulk read endpoints from device details and prefer Serial for CDC/ACM (`Use the endpoint addresses in device details. For CDC/ACM choose Serial.`); Interrupt transfers separate messages; Control requires exact request fields. |
| `Timeout, ms` | `timeout_ms` - maximum wait per transfer (default `1000` ms). Reads use short intervals so disconnect stays responsive. |
| `Read limit, bytes` | `max_packet` - maximum read buffer per Bulk/Interrupt transfer (default `512` bytes). |
| `Detach kernel driver` | `detach` (off by default) - temporarily detach a Linux kernel driver from the selected interface before claiming. Linux-only (`Detaching a kernel driver is available only on Linux.`). Requires matching active configuration, otherwise `Cannot detach a driver across configurations. Select the active USB configuration or disable driver detachment.` validation applies (`usb.error.configuration`). |

Control transfer fields (mode `Control`): `bmRequestType` (`request_type`, default `128` = `0x80`), `bRequest` (`request`, default `6` = `0x06` GET_DESCRIPTOR), `wValue` (`value`, default `256` = `0x0100`), `wIndex` (`index`, default `0`), and `wLength` (`length`, default `18`, range `0..65535`). Hints remind you: set bit 7 in `bmRequestType` for IN (`0x80` for standard device-to-host), `wIndex` is often the interface number, and `wLength` is maximum IN length or exact OUT length.

Sending control requests differs by direction:

- For IN direction and zero-length requests, use the dedicated `Send control request` button in the USB settings panel (`usb.send_control`). Do not send an empty line from the terminal: the program answers with `Use the control request button for IN transfers without a payload.`
- For a control OUT transfer with data, type the data in the terminal and press `Send` in the terminal. The input byte count must equal `wLength` exactly, otherwise `Send exactly wLength bytes for a control OUT transfer.` is shown.

`USB HID` settings:

| Label | Field and rules |
| --- | --- |
| `Report type` | Three values: `Output and input` (`output`, default), `Input only` (`input` - receive only; terminal sends rejected with `Input only. Select Output or Feature to send data.`), and `Feature` (`feature` - device parameter reports). |
| `Report ID` | `report_id` - integer `0..255`, default `0`. `0` means unnumbered reports; otherwise use the ID from the HID report descriptor. |
| `Payload length, bytes` | `report_length` - report payload length `1..4095` bytes, default `64`. The length EXCLUDES the report ID byte: the program prepends `report_id` when sending and strips it when reading. Short source output reports are zero-padded (`Use ID 0 for unnumbered reports. Short output reports are padded with zeros.`). Invalid lengths give `Check the report ID and payload length. The length excludes the ID.` |

To read a Feature report use `Read feature report` (`usb.get_feature`) in the USB panel; in Feature mode terminal `Send` writes a feature report. On Windows and macOS HID uses `hidapi`; on Linux it uses `hidraw`/sysfs. On Windows, generic USB interfaces must be bound to `WinUSB` (`Check that the selected USB interface uses WinUSB and close other applications using it.`). If libusb is missing from a broken bundle, the message `The USB library is missing. Reinstall ProtoBench with its bundled drivers.` is shown.

### 3.5 Raw Ethernet L2 frames

<a id="sec-ethernet"></a>
`Ethernet L2 (raw frames)` sends and receives Layer 2 Ethernet frames directly, bypassing the host TCP/IP stack. It is intended for specialized instruments using custom EtherTypes. The network adapter itself appends and checks FCS (CRC-32 trailer); ProtoBench works with frame bytes up to FCS.

Select a physical wired Ethernet adapter in `Device` (use refresh to re-read interfaces). Before opening, the interface is checked: it must have a unicast MAC address, be administratively up (`is_up`) with carrier, and not be loopback, tunnel, or PPP (`Check the link and select an active Ethernet adapter.`). Raw-socket privilege availability is shown in `All details` under `Rights` -> `Raw frames allowed`.

| Label | `EthernetSettings` field (default) | Behaviour and constraints |
| --- | --- | --- |
| `Destination MAC` | `destination` (empty default) | Required: 17-character string like `02:00:00:00:00:01` (hex pairs separated by colons, normalized to lowercase). Must not be all-zero `00:00:00:00:00:00`. Unicast, group, or broadcast destination is allowed subject to the `Receive from MAC` rule below. |
| `Source MAC` | `source` (empty default) | Empty = send using the selected adapter's MAC. If a custom unicast MAC is set, it also becomes the local MAC to which replies are matched. Zero or multicast source is refused: `Use a unicast source MAC address or leave the field empty.` |
| `EtherType (hex)` | `ether_type` (`0x88B5` default) | 16-bit value `0..65535` in hex (default `0x88B5` is the local experimental EtherType). With VLAN enabled, the EtherType sits after the 4-byte 802.1Q tag. |
| `Add 802.1Q tag` | `vlan` (off default) | Adds one `0x8100` tag to outgoing frames and filters incoming frames strictly by that TPID and VLAN ID. Without the checkbox, VLAN fields are disabled (`Enable the 802.1Q tag to set the VLAN ID and priority.`). |
| `VLAN ID` | `vlan_id` (`1` default) | Integer `1..4094`. Incoming frames must carry TPID `0x8100` at bytes 12-13 and the matching 12-bit VLAN ID. |
| `Priority` | `priority` (`0` default) | Three PCP priority bits in outgoing VLAN tag, integer `0..7`. |
| `Only this EtherType` | `filter_type` (on default) | Accept only replies with the specified EtherType. Even if disabled, frames whose position-12 type is an unexpected nested VLAN tag (`0x8100` or `0x88A8`) are dropped rather than passed up as data. |
| `Receive from MAC` | `receive_source` (empty default) | Empty = accept replies from source MAC equal to `Destination MAC`. When set explicitly, must be the unicast MAC of the replying instrument. Important with group/broadcast destination: leaving `Receive from MAC` empty with a multicast destination fails the `unicast(peer)` check (`Enter a unicast MAC address for the device that replies.`). A reply is accepted only if its destination MAC equals your local MAC or the group/broadcast MAC used as the request destination. |
| `Promiscuous mode` | `promiscuous` (off default) | Enables adapter promiscuous mode (helps when the NIC drops replies addressed to a manually overridden `Source MAC`). Software checks of sender, recipient, and VLAN still apply. |
| `Pad to 60 bytes` | `padding` (on default) | Zero-pads short outgoing frames to `60` bytes total before FCS (`ljust(60, 0)` after header+data; without VLAN that is `14` header bytes plus at least `46` payload bytes; with an 802.1Q tag header is `18` bytes and total before FCS is still padded to `60`). |
| `BPF filter` | `bpf` (empty default, max `256` characters) | Optional extra filter on accepted frames over the restricted numeric BPF subset below. Offsets count from byte `0` of the full wire frame before VLAN stripping. |

Padding caveat on receive: `decode_frame` strips only the Ethernet header (and VLAN tag if present) and returns all remaining bytes after EtherType without trimming trailing zero padding. If a short instrument reply was padded to `60` bytes by its NIC, those extra zero bytes can land at the end of the response body. Use exact field sizes, `fixed`/`length` receive framing, or `optional: true` only on trailing fields so padding zeros do not shift your last numeric field.

Supported `BPF filter` syntax is parsed by a strict internal grammar (`domain/ethernet.py`), not the full tcpdump language. Only conjunctions joined by `and` are accepted (case-insensitive `and`, one or more spaces around it). No `or`, `not`, parentheses, or host-name lookups: an unsupported expression is rejected as a whole with `Check the Ethernet BPF syntax. Use only numeric values and the supported terms.` The three allowed condition forms are:

1. `ether src <MAC>` - compares 6-byte source MAC at offset `6` of the full frame (`ether dst <MAC>` - destination at offset `0`).
2. `ether proto <number>` - compares 2 bytes at offset `12` in big-endian order (hex `0x...` or decimal without leading zeros). On VLAN frames offset `12` is the outer TPID `0x8100`, not the inner protocol EtherType! For VLAN frames test the inner EtherType with `ether[16:2] = 0x88b5`, and use `ether proto 0x8100` to match the outer tag itself.
3. `ether[<offset>:<size>] = <number>` (also allows `==` or no spaces around `=`) - compares an unsigned big-endian field at offset `0..65552` of the full frame. Field size `:1` (or omitted colon-size, default `1`), `:2`, or `:4` bytes only; sizes like `3` are rejected. Number may be `0x...` hex or decimal integer without leading zero (Python `int(text, 0)` rejects `01`) and must fit the field width.

Example: `ether proto 0x88b5 and ether[14:2] = 1`. Offsets are checked against the pre-VLAN-stripped wire frame. If you clear `BPF filter`, MAC, VLAN, and EtherType checks still protect against unrelated traffic.

OS privileges and drivers:

- **Linux (`CAP_NET_RAW`):** without raw-socket privilege you see `Raw frames need extra rights (on Linux: CAP_NET_RAW).` and `Raw Ethernet access denied. Ask your administrator to grant CAP_NET_RAW to the application, then restart it.` For a PyInstaller folder build an administrator grants the capability once (no root runtime needed):
  ```bash
  # Run once as an administrator (root) after installing/unpacking the build:
  setcap cap_net_raw+ep /path/to/release-folder/ProtoBench
  getcap /path/to/release-folder/ProtoBench
  ```
  Fully restart ProtoBench afterwards. Note that `setcap` on an external `.AppImage` file does not grant capabilities inside the mounted squashfs image - use a folder build with `cap_net_raw+ep` or an appropriately privileged launch policy. Never move the `ProtoBench` executable away from its `_internal` folder, and repeat `setcap` after replacing or re-copying the binary (copying/rebuilding resets extended attributes). On filesystems mounted `noexec` or without capability support, file capabilities may not apply.
- **Windows (Npcap):** missing driver gives `Npcap is unavailable.` and `Npcap is unavailable. Ask your administrator to install Npcap from npcap.com and restart the application.` Install Npcap from `npcap.com` as administrator and restart ProtoBench (legacy WinPcap without Npcap is not what the app probes for). `Cannot open the Npcap adapter. Check the driver, adapter selection and your access rights.` points to adapter state or permissions; close competing sniffers such as Wireshark and refresh the device list. Concurrent adapter capture gives `The adapter is busy. Close the other session or wait for the driver to finish before reconnecting.`
- **macOS:** the code path uses `libpcap` and BPF devices (`Check that libpcap is available and ask your administrator for access to BPF devices.`), but packaging and native hardware acceptance on macOS are deferred in this release.

Other L2 errors include `Use different MAC addresses for the local sender and the device that replies.` (`ethernet.error.self`), `The payload exceeds the interface MTU. Shorten the message.` (`ethernet.error.mtu` - raw L2 frames are not IP-fragmented by the OS stack), `The driver did not confirm the send in time. Check the device before sending again.` (`ethernet.error.uncertain`), and `The selected adapter is missing or ambiguous. Refresh the list and select it again.` (`ethernet.error.missing`).

### 3.6 Connection profiles and settings profile

<a id="sec-profiles"></a>
Three distinct entities coexist in the program; do not confuse them:

1. **Connection profile** - saved settings for one channel (channel kind, address/port or device, UART/TCP/UDP/USB/Ethernet parameters, and reconnect delays). Stored as individual JSON files of schema `protobench.profile` version 1 in the `profiles` folder next to the active settings file (for standard Linux settings `~/.config/ProtoBench/profiles`; with `--settings-file /tmp/bench/stand.ini` it is `/tmp/bench/profiles`).
2. **Device own names (aliases)** - mapping from a stable device identifier to a human name. Stored separately and exported/imported in format `protobench.aliases` version 1 via the `Devices` window.
3. **Settings appearance profile (INI)** - export/import/reset of application UI settings (theme, language, keyboard shortcuts, and selected `in_profile=True` options). Stored in an INI file and does not contain connection profiles.

Working with connection profiles. Press `Connection profiles...` to open the manager window titled `Connection profiles` with search placeholder `Find profile`, a table with columns `Name`, `Channel`, `Modified`, `File`, `Backup copies` (`profiles_window.detail.copies`), and buttons:

- `New` - saves the current configured channel draft as a new profile. If no connection type is chosen, or a device is required and missing, it asks you to choose a type on the connection panel and check parameters (`Choose a channel in the connection panel and check its settings before saving a new profile.`) or select a device (`Select a device before saving the profile.`). Column `Modified` shows last modification time.
- `Duplicate`, `Rename...`, `Delete` - manage a named profile. Names are unique case-insensitively. Concurrent writes from another window are blocked by an inter-process lock file in `backups` (`.protobench-writer.lock`), producing `Another window changed this file or is still saving here. Reopen the list and try again.` After a successful delete the message `Profile deleted. Backup copies are still available.` appears with a `Restore` button to undo it immediately.
- `Export...` and `Import...` - export to a portable `.json` file or import a previously saved file (filter `JSON files and backups (*.json *.bak)` lets you import a `.bak` file directly).
- `Restore from backup...` - restores a profile from a backup copy in `backups`.

**Instrument photo.** Select a saved profile in Connection profiles or use New to create one. Click Add photo... and choose a still PNG, JPEG or WebP file up to 24 MiB and 32 megapixels, with neither side over 16384 pixels.

Choose a frame shape, zoom in and reposition the image by dragging or using the arrow keys. Enter a rotation from 0 to 360° in 0.1° increments or use the quarter-turn buttons. Preview shows just the framed area. Reset to defaults starts over. Apply saves the result.

The photo appears next to the profile name and on the connection panel when you apply the profile. Exports and backups include the cropped PNG, up to 384 pixels on its longest side. The original file stays unchanged. Use Crop and rotate... to edit the saved crop again. To recover areas outside it, use Replace photo... and select the original. Remove photo asks for confirmation before removing the image from this profile.

In the panel itself, `Use profile` (`connection_profiles.apply`) and `Save changes` (`connection_profiles.save`) work next to the profile selector. Applying a profile does NOT auto-connect the channel: after parameters are copied to the panel, press `Connect` yourself. If current channel parameters differ from the saved profile, the profile name carries the suffix ` (modified)` (`{name} (modified)`). Changing profiles while the channel is open requires disconnecting first (`Disconnect the channel before applying another profile.`). Applying over unsaved parameter edits asks `Discard unsaved connection changes and apply this profile?`.

Profiles are not rigidly tied to one physical USB socket when a device is recognized by serial number, but they track device identity: if the saved device disappears or changes key, a hint shows its name (`Device name in this profile: {name}`) and asks you to verify the device before saving.

Backups for connection profiles: every save of a modified profile copies the previous bytes into `profiles/backups/` named `<file name>.<20-digit ns time>-<32 hex uuid>.bak`. At most `20` backups per file are kept (`MAX_COPIES = 20`); older ones beyond 20 are deleted. Backup files and the `.protobench-writer.lock` lock are written atomically and never through symlinks; a symlinked `backups` directory is rejected by safety checks.

Portable profile export and import: export writes a version 1 JSON document with schema header and metadata. You may embed a protocol: `Attach protocol...` / `Remove protocol` choose a protocol `.json` file, and `Include the protocol in the export` includes it in the document. The embedded protocol is validated structurally as data and remains passive. Before emailing a profile to a colleague, review internal host addresses and TLS file paths (paths to CA or key files on your PC may not exist on theirs). TLS private-key passwords are never stored.

Import validates the entire document and any embedded protocol strictly:

- If any key at any nesting level (including unknown extensions and the embedded protocol) case-insensitively ends with `password`, `passphrase`, `private_key`, or `secret`, the entire import is refused - the file cannot smuggle cleartext secrets.
- Schema, types, format version, item counts, and file size are checked; errors report exact field and line (`Check {path} on line {line}.` or `This format requires a newer app. The file was written by version {version} ({path}, line {line}).`).
- Unknown fields are not silently dropped: after import the notice `Unrecognized fields were preserved: {paths}.` is shown.

Version `0` profiles are converted in memory to version 1: default reconnect delays are added to profiles and identifiers to device-name entries, without modifying the original file on disk (`Converted from version 0 to version 1 with default retry delays. The original file is unchanged.`). Entries lacking an ID get a deterministic `UUIDv5` from channel kind, key tier, and key value, so re-importing the same file yields identical IDs. Conflicts are resolved explicitly: one ID assigned to two different devices aborts import with no changes; an ID change that could break extension references is refused; if a device already has a different local name, the dialog asks with choices `Keep current name`, `Use name from file`, or cancel; a non-conflicting new name offers `Add` or `Skip`.

Custom device names are managed in `Session` -> `Devices...` (window title `Devices`, columns `Type`, `Own name`, `Identified by`, `System name`, `Last seen`, plus `Import device names` and `Export device names` buttons). Pressing `F2` on a device row also starts alias editing. Empty window hint: `No device has an own name yet. Rename a device in the connection panel or press F2 in its list.`

Settings appearance profile (INI). This belongs to the `Settings` menu: `Export profile...`, `Import profile...`, and `Reset profile...` (same three buttons on the `Profile` page of the Settings window). The file has `.ini` extension (filter `Settings profile (*.ini)`).

Included in an appearance profile: window/panel look settings, `ui/theme`, `ui/language`, `keys/...` shortcuts, and parameters with `in_profile=True` (such as exit/restore behaviour flags and editor splitter proportions). NOT included and NOT changed on profile reset (all `in_profile=False`): main window geometry and dock state, open session list and current selection, session channel drafts, session protocol paths and draft-recovery tokens, connection profiles, protocols themselves, programs themselves, `session/details_open`, and the last export folder.

- Export profile opens a save dialog titled `Export settings profile` and writes validated values through a strict INI renderer. On failure: `The profile could not be written.`
- Import profile NEVER hands the file straight to `QSettings` (PySide6 `QSettings` can unpickle `@Variant(...)` values when opening a file). Instead a strict custom pre-parser (`profile_ini.py`) checks size limit, UTF-8, no line continuations, closed quotes, no control characters, no duplicate keys, known key and section names, and rejects values starting with `@` (`Line {line}: a value starting with @ is refused (it could run code).`).
  - If rejected: `The profile was not imported: nothing has been changed.` plus the specific reason with line number (for example `Line {line}: expected key = value.`, `Unknown setting: {key}.`, `Invalid value of the setting {key}.`, `The profile is from a newer version of ProtoBench (format {value}).`). Not a single setting is modified.
  - If valid and different from current values: a summary dialog titled `Import settings profile` opens, stating `The profile changes {count} setting:` / `{count} settings:` with `- {name}` lines and a footnote if non-profile keys were skipped (`{count} settings that are not part of the profile (sessions, window layout) were skipped.`). Press `Apply` to apply or `Cancel` to abort. If values are identical: `The profile holds the same values as the current settings: nothing to change.`
- Reset profile shows `Reset settings profile` with text `Return the look, language and keys to their defaults? Connection profiles, protocols and programs stay.` and three buttons:
  - `Export and reset...` - first offers to save a backup `.ini` of your current appearance profile and then resets;
  - `Reset` - immediately resets look, language, and keys to defaults;
  - `Cancel` - closes without changes.

Connection profiles on disk (`profiles/`), protocol files, and program files remain untouched on disk by an appearance reset.

### 3.7 Session tabs and the terminal

<a id="sec-sessions-terminal"></a>
Session tabs. The number of simultaneously open sessions is bounded by the settings model: session names list holds up to `64` entries and the current index lies in `0..63`. Automatic names take the smallest free number (`Session 1`, `Session 2`, ...), so closing session 2 frees number 2 for the next created tab according to `SessionManager` numbering.

| Action | Exact label (EN) | Default shortcuts (details in 9.6) |
| --- | --- | --- |
| Create a session | `New session` | `Ctrl+T` |
| Close current session | `Close session` | `Ctrl+W` and `Ctrl+F4`; closing the last open session replaces it with a new empty session rather than leaving zero tabs |
| Rename current session | `Rename session...` | `F2` (dialog `Rename session` with field `Session name:`) |
| Next session | `Next session` | `Ctrl+Tab`, `Ctrl+PgDown`, `Ctrl+F6` (plus mouse Forward button in Qt standard keys) |
| Previous session | `Previous session` | `Ctrl+Shift+Tab` (also stored as `Ctrl+Shift+Backtab`), `Ctrl+PgUp`, `Ctrl+Shift+F6` (and mouse Back) |
| Jump to a specific session | submenu `Go to session` | Items `Session 1`..`Session 8` (`Ctrl+1`..`Ctrl+8`) and `Last session` (`Ctrl+9`) |

Note: `Last session` (`Ctrl+9`) really switches to the last tab in tab order, not the ninth tab - even if 12 tabs are open.

When closing a tab or exiting with unsaved protocols, behaviour depends on `Restore sessions at start` (on by default). The dialog `Unsaved protocols` lists `Session · Protocol name` pairs and offers `Save`, `Don't save` (localized discard action), `Cancel`, and - when session restore is enabled and no draft is corrupt - `Keep drafts` (`editor.keep`). Choosing `Keep drafts` stores local drafts on this computer in `drafts/` next to the settings file (`Kept drafts stay on this computer until you save or discard them.`). On the next start the program tries to restore them; until restoration succeeds the original protocol file is protected from overwriting over someone else's draft (`A local draft still uses this file. Choose another file.`). If a local draft cannot be restored, deletion is offered only with explicit confirmation.

Manual terminal. Located on the `Terminal` work tab. It talks to the open channel of the current session and does not depend on the protocol editor in byte modes:

- quick-button bar `Quick:` and button `Add` (tooltip `Add a quick button from the current line`);
- `Send mode` selector with three items: `HEX`, `Text`, and `Command`;
- input field `Send line` (accessible name `Send line`) and `Send` button. Pressing `Enter` (`returnPressed`) in the input triggers `Send` if enabled;
- for `TCP server` on the right: recipient `To` (`All clients` / `Selected client`) and the connected peer list;
- repeat block: checkbox `Repeat every`, period field in ms (default `1000` ms, accessible name `Repeat period, ms`), label `Send count:` and count spin (default `0`, side hint `0 - until stopped`), and button `Start repeat` / `Stop repeat`;
- length and input-error line: `Length: {n} B   •   ↑ ↓ History`;
- session counters line at the bottom: `Sent: {bytes} B · Frames: {frames}`, `Received: {bytes} B · Frames: {frames}`, `Checksum errors: {n}`, `Timeouts: {n}`, `Receive rate: {rate} KiB/s`, and `Reset` button that zeroes them.

`HEX` mode (default): pairs of hex digits separated by whitespace (`00 FF 41`). Parsing uses `bytes.fromhex` (spaces, tabs, and newlines between bytes are fine), but every byte must have exactly two hex digits. On error the line below the input shows `Enter two hex digits per byte. Check position {position}.` with a 1-based character position, marks the field invalid, and disables `Send`. In HEX mode the selected line ending is NOT appended.

`Text` mode: the line is encoded in UTF-8, and only five escape sequences are recognized: `\r` (`0D`), `\n` (`0A`), `\t` (`09`), `\\` (`5C`), and `\xNN` (exactly two hex digits, such as `\x16` or `\x00`). Any other character after a backslash gives `Invalid escape at position {position}. Use \r, \n, \t, \\ or \xNN.` The `Line ending` selector is visible only in `Text` mode and appends the chosen sequence after all entered bytes and escapes:

| Label (EN) | Label (RU) | Bytes appended (HEX) |
| --- | --- | --- |
| `No ending` | `Без окончания` | none (`none`) |
| `Carriage return (CR)` | `Возврат каретки (CR)` | `0D` (`cr`) |
| `Line feed (LF)` | `Перевод строки (LF)` | `0A` (`lf`) |
| `CRLF` | `CRLF` | `0D 0A` (`crlf`) |

Sending an empty payload is not allowed: `Send` is enabled only when `n > 0` bytes and there is no input error. Other reasons `Send` is disabled (shown instead of byte length and in its tooltip):

- channel not open: `Not connected. Choose a port on the left and press "Connect".` and button tooltip `Not connected: sending is unavailable`;
- a previous request is still in progress (`Sending...`), including any wait for a reply.
- session lease held by another owner (e.g. a running program): tooltip uses `Another owner already holds this session's lease.`;
- `TCP server` target set to `Selected client` with no connected client chosen (`Select a connected client before sending.`) or no clients connected.

**Send a protocol request in `Command` mode**

1. To try this without hardware, choose `Open example: photometer simulator` on the start screen. Wait for `Open` and switch to `Terminal` in that session. Leave the program stopped so the terminal can use the channel.
2. Set `Send mode` to `Command`. Type `read_a` and press `Enter` or `Send`. The terminal builds the frame from the protocol in this session. Enable `Decoding` in `Exchange` to inspect the matched reply.
3. For a request with parameters, type the command ID, a space and a JSON object. For example, with `demo_meter` from Section 11.2, `read_temp {"channel": 2}` builds `AA 04 03 02 9A`. The ID alone uses the protocol defaults where defined. Use the exact parameter IDs, each once. For `bytes` and `hex_text` values, enter hex pairs in a JSON string such as `"AA 05"`.

In `Command` mode, the length below the input is an estimate. The preview uses a counter of `0` and leaves the session counter unchanged. On each send, the terminal rebuilds the frame with the current counter. Escaping can change the byte count. Check the TX record in `Exchange` for the actual length.

`Send` stays disabled while the editor checks the current protocol or reports errors. Check the message below the line for an invalid ID, a missing parameter or a value outside its range. Only outgoing requests can be sent. The selected mode is saved. Quick buttons are available in `HEX` and `Text` only.

**History.** Use the Up and Down arrow keys in the input field to recall up to `100` queued lines with their mode and line ending. Consecutive identical entries count once. Move past the newest entry to return to your unsent draft. Closing the session clears its history.

**Clicking a quick button sends its saved bytes immediately** when the channel is available. Check the active session and recipient first. Hover over the button to preview the bytes in HEX, including any saved line ending. No separate press of `Send` is required.

To create a button under `Quick:`, enter a valid line in `HEX` or `Text` mode and choose `Add`. Use up to `1900` characters for the line and `1` to `40` characters for the name. You can save up to `32` buttons. Right-click a button to choose `Rename button...`, `Use current line` or `Delete button`. The lines are stored locally in `terminal/buttons`. Keep passwords out of them.

**Repeat sending.** The first send starts immediately and counts toward the total. Set the count to `0` for continuous sending. While repeat is active, the line, mode, ending, interval, count, recipient and quick buttons are locked. If the previous transaction is still in progress when the timer fires, the terminal skips that tick. Repeat continues after a successful send or matched reply. A timeout, failure, disconnect or change to the checked protocol of a repeating command stops it. To end the sequence yourself, choose `Stop repeat`.

### 3.8 Exchange log and traffic capture

<a id="sec-exchange-capture"></a>
The `Exchange` dock shows channel traffic and events with transport-level summaries and, when decoding is enabled, protocol field decoding. It can be docked at the bottom, collapsed to a strip with `Collapse`, or floated into its own window with `Float`.

First toolbar row under the `Exchange` / `Events` / `Problems` tabs:

- session scope selector (accessible name `Sessions shown`): `Session: current`, `Session: all`, or a chosen subset via `Choose sessions` - all selected sessions share one chronological time scale;
- `Decoding` checkbox (`Decoding` / Russian `Расшифровка`, on by default). Its tooltip explains it: off = bytes only; on = colour-tinted bytes and an extra `Decoded` column. Decoding uses the protocol associated with the session (open in that session's editor) and never changes the connection;
- `Pause` checkbox: pauses automatic scrolling to read older rows (incoming data keeps arriving into storage);
- search field with placeholder `Search: bytes or text` (accessible name `Search in the log`);
- `Filter` opens a menu for direction, TCP server client and visible columns. `Decimal places` sets timestamp precision, with 6 digits by default. Filters affect only the records shown.
- right-hand icon buttons: `Copy` (copies selected records to clipboard in current display format), `Save` (saves the visible log view to a file), `Clear` (clears the exchange log; same as `Ctrl+L` or `Session` -> `Clear` - leaves `Events` and `Problems` untouched), `Collapse`, and `Float`.

On the second row of `Exchange`, use `Display bytes as` to select `HEX`, `ASCII`, `HEX + ASCII`, `DEC` or `BIN`. The `Timestamp` selector is next to it. This row also contains the capture file format, `Start capture` / `Stop capture`, `Capture settings` and the capture status indicator.

**Log time zone**

1. Open the timestamp selector next to the byte format. It shows `UTC` by default. Choose `Time zone...`.
2. Choose UTC, the system time zone or a zone available on this computer. Search by country, city, an ID such as `Europe/Moscow` or an offset such as `+05:45`. The `Now` column shows the current offset. Each record uses the offset in effect on its date, including daylight saving time.
3. Click `Choose` or press `Enter`. The log switches to absolute time and remembers the zone across restarts. Press `Esc` to cancel. ProtoBench reads the system zone at startup or when you switch to that option.

The change applies to existing rows, the collapsed log and the terminal preview. `Copy` puts the displayed timestamps on the clipboard. The zone setting leaves capture data unchanged. Absolute timestamps in TXT files stay in UTC. `Since start` and `Interval` show durations and preserve your time zone choice. Bottom-left of the log shows `TX {tx} · RX {rx} B` / `TX {tx} · RX {rx} KiB/s`.

Table columns in EN: `Time`, `Session`, `Dir.`, `Bytes`, `Decoded`, plus optional `Channel` and `Client` from the column filter. Direction cells show short labels `RX`, `TX`, or `Event`. When you scroll up away from the tail, a `Latest (+{n})` button appears to jump back to the end, and `Follow new records` controls auto-scroll.

On the right is the detail pane `Record decoding` (`exchange.detail.title`). Before you select a row it says `Select a record`. Clicking a row fills the pane with detailed decoding (field structure, byte offsets/typed values, transport details, and ` · Request {n}` correlation ID for a matched reply), and `Copy decoding` copies that text. Result headers in the log and details are:

- matched response to a command: header `Matched command: {command}` (`exchange.decoded.matched_header`) and summary `{command}: {fields}` (`exchange.decoded.summary_matched`, Russian summary template `Ответ {command}: {fields}`, producing for example `lamp_off: A=0, status=0` in EN and `Ответ lamp_off: A=0, status=0` in RU);
- known unsolicited incoming message: `Unsolicited message: {command}` or `Unsolicited message ({command}): {fields}`;
- unsolicited frame with no matching queued request: `Unsolicited frame without a matching request`;
- frame rejected during decoding: `Rejected frame: {reason}` (`exchange.decoded.summary_problem`) with a localized reason (e.g. received-checksum mismatch, bad length). Such a frame stays visible in the log but never satisfies a command's pending response and never resets a program's timeout. If no protocol is attached to the session, decoding shows transport details only with `Protocol decoding is unavailable. Only transport details are shown.`

Memory and retention limits of the log:

- maximum records per session on the `Behaviour` settings page (`Maximum records per session: `, key `exchange/limit`) defaults to `200000` records per session; the spin range is `1` to `2000000`;
- independently of the count limit, each session ring buffer has a `64` MiB memory budget covering both payload bytes and record metadata. Whichever limit is reached first evicts the oldest records from the on-screen ring, and the log shows `Older records discarded: {n}`. This bounds UI memory on multi-megabit streams without stopping file capture on disk;
- when filters hide everything, the table body shows `No matching records`; a completely empty log says `No records. Connect and send bytes from the Terminal.`.

Tabs `Events` and `Problems` sit beside `Exchange` in the same dock. `Events` has columns `Time`, source, and message (empty hint when no events exist). `Problems` has severity level, location, and description columns. Both can be selected from buttons on the collapsed dock strip.

Capture to disk. File writing runs in parallel with the on-screen log and is independent of filters, row-count limits, `Clear`, and scrolling. Capture NEVER restarts automatically after an application restart or channel reconnect: it starts only by explicit `Start capture` (dock button or `Session` -> `Start capture`) and stops with `Stop capture` (or `Stop all formats` for all formats). Multiple formats can be enabled simultaneously, each with its own independent writer.

| Capture format label | What goes into the file |
| --- | --- |
| `JSON Lines` (`monitor.fmt.jsonl`, default format `jsonl`) | One JSON object per line - bytes as a hex string plus record metadata (time, direction, session, event/client). |
| `Text` | Human-readable lines in the chosen byte display format (`HEX`, `ASCII`, etc.), timestamp format, and the interface language that was active when capture started on that file. Switching UI language mid-capture does not reformat an already open text file. |
| `CSV` | CSV table text with proper delimiter and quoting; spreadsheet-dangerous text cells are protected with a leading apostrophe (Section 8.5). |
| `Binary` | Pure payload bytes of transmitted and received packets concatenated in exchange order with no headers or timestamps. Useful for byte-exact comparison with an external analyzer. |
| `pcapng` (`monitor.fmt.pcapng`) | `pcapng` file for Wireshark. TCP streams are exported in Upper PDU blocks with a data dissector; UDP packets are written as synthetic raw IPv4 or IPv6 packets with recomputed checksums. For UDP pcapng you must choose a specific local IPv4/IPv6 bind address rather than wildcard `0.0.0.0`: with a wildcard bind the local endpoint of the synthetic packet cannot be reconstructed unambiguously. For serial, USB, and HID channels pcapng is unavailable: `Serial, USB and HID traffic cannot be exported to pcapng. Use JSONL, CSV, text or binary.` |

Captures and decrypted TLS traffic can contain sensitive instrument data. With TLS capture enabled, saved payloads are reconstructed plaintext after TLS termination (TLS session keys themselves are NOT exported). Before saving, dialogs warn: `Files can contain sensitive data. Save without redaction?` and, for TLS, `TLS data will be saved as reconstructed plaintext without session keys. Continue?` Keep capture folders access-restricted and delete archived dumps after analysis.

Capture folders, files, and limits:

- default capture folder is `ProtoBench Captures` inside the user's `Documents` directory. Change it with `Choose capture folder...` or open it in the file manager with `Open folder`;
- every file is created with exclusive-create flags (never overwrites an existing file): the name contains session identifier, UTC start time with microseconds, a random suffix, and a segment number. After closing a segment file of a fixed format, the writer rolls to the next segment;
- `Segment size (MiB)` (default `64` MiB per segment) and `Segment limit` / `Segment limit` count (default `10` segments). Writing stops if the segment count limit is reached OR if the internal write queue overflows (queue budget `16` MiB, protecting against a disk that cannot keep up with the stream). Data already flushed in completed segments stays on disk;
- status indicator format is `{session} · {format} · {state} · #{seq}` showing the last confirmed written sequence number, or `<session> · Capture off` (`{session} · Capture off`) when idle. Capture states (`monitor.state.*`): `Opening` (`starting`), `Recording` (`active`), `Saved` (`done`), `Queue full` (`overflow`), `Segment limit reached` (`limit`), `File error. Check folder and free space.` (`io_error`), `Check endpoints, record size and TLS permission.` (`invalid`), `Finishing` (`stopping`), `Flush incomplete` (`timeout`);
- `Capture status and recent errors...` opens a summary window of all writers and the last `32` close errors kept until application exit. When a session tab closes, active writers get a shared short `0.5` s close grace period; a writer still flushing reports its status after tab close without freezing the GUI.

**Read-only observation and trace files**

1. Choose **View > Observe device traffic...** and select a session. **Start observing** subscribes to new requests, replies and channel events. It does not open the port, change line settings or request administrator rights. A disconnect ends observation. A session in another application requires a compatible recording from that application or a separate passive source.
2. For a full recording, choose **Record all...** and a new `.pbtrace` file before sending the first request. The default limit is ten files of 64 MiB each. Existing files stay intact. The writer stops at the limit, on a disk error or when its 16 MiB queue fills. Check the recording status and loss count before closing. Traces can contain identifiers and cleartext application data even on TLS channels.
3. Search for text or HEX such as `20 ?? ?? ?? ?? 00`. Use `?` in **Manufacturer** for devices without a known maker. **More filters** includes UTC dates, lengths, errors and channel type. Right-click a cell to include or exclude a value, or select two rows to set the time range. Presets last for this window and omit payload searches. **Pause scrolling** leaves recording active.
4. **Export view...** creates a separate selection from the matching rows still in memory. The live history retains at most 200 000 events or 64 MiB. Its loss counter is separate from the writer. **Stop recording** finishes the file. After **Stop observing**, use **Open dump...** on the first part to read a recording without the device.

The reader also accepts single-session ProtoBench JSON Lines and reconstructed ProtoBench pcapng. It marks incomplete data, including an interrupted recording or a history limited by the reader (200 000 rows or 128 MiB). Keep the original parts together.

**Observe a device used by another application**

To observe without connecting to the device from ProtoBench, choose **Observation > Choose interface...** or **Connection > Listen on interface...**. The **Session** list on the Observation page contains only ProtoBench sessions.

**Connection** shows detected devices and saved entries. Select an input type to see the devices or local interfaces suitable for observation. The counter shows how many available inputs match your search. Ports in use by ProtoBench sessions are counted separately. Enter part of a name, address or VID/PID, such as `0403:6001`. Use **Refresh** to update the device list.

Select an input. For a network or TAP source you can enter the instrument manufacturer as a label. Select **Start observing**, wait for the source to connect, then enable recording before you start your external application. ProtoBench does not elevate privileges or install drivers.

| Source | Setup and limits |
| --- | --- |
| USB, USB-Serial or HID on Windows | Requires an available USBPcap driver, USBPcapCMD and administrator access. Select one device with an unambiguous address. USB requests and completions are separate rows, with endpoint and status. USB-serial adapters may include bridge headers. HID data is available for vendor-defined instruments. A standalone mouse is limited to transfer sizes and status. Keyboards and ambiguous devices are excluded. |
| Serial TAP | Use physically isolated monitor outputs. Assign **RX** to the instrument-to-PC line and **TX** to PC-to-instrument. Confirm the inputs, baud rate and framing. A single input gives a partial trace. Buffering affects host timestamps. Never select the working port. Opening a port can change modem lines through its driver. |
| TCP and UDP | Select a local interface, the instrument's IP address and a port. For TCP select this PC's role and the server port. For UDP use the instrument port. The trace contains direct unicast Ethernet frames with headers. VLAN tags, fragments and IPv6 extension headers are unsupported. TLS stays encrypted. |
| Ethernet | Select the interface, the instrument's MAC address and the EtherType in hex. Only unicast frames between the two MAC addresses with that EtherType are included. |

For network inputs, Windows uses Npcap and Linux uses libpcap. Access depends on local permissions. If a source is unavailable, check the driver and permissions or use **Open dump...**. Stop observing before replacing a device. The USB identity check runs about once a second. A quick replacement at the same address can go undetected, especially when two identical devices lack serial numbers.

Use **Fields** to search by command, address, endpoint or decoded value. Right-click a column heading to choose visible columns. Drag a heading to reorder it. A recorded loss or a partial source remains marked during review.

### 3.9 Reconnection, channel lease, and safe closing

<a id="sec-lease-reconnect"></a>
Three protections surround each session channel against races: a channel worker thread off the GUI thread, a single active `Lease` per session, and time-bounded close/read operations.

Reconnection. Enable automatic reconnection in the channel settings (`Reconnect automatically` for TCP client; for other channel types, the reconnect group on the panel with enable checkbox and delays). Initial delay defaults to `500` ms and doubles after each failed attempt up to a maximum of `30000` ms (`30` s): `After a connection failure the delay doubles up to the maximum. Retries continue until you disconnect.` Pressing `Disconnect` explicitly turns off automatic attempts for that session. While reconnecting, state is shown as `Reconnecting...`. `Session` -> `Reconnect` (`Ctrl+Shift+K`) requests an immediate reconnect of the current session. The separate `Wait and connect` mode waits for the physical appearance of the selected device rather than trying to open a missing port immediately.

Automatic reconnect behaves differently during a running experiment:

- a session bound to a running experiment temporarily keeps automatic reconnection enabled and restores the user's original `auto_reconnect` flag after the program ends;
- on link loss during an experiment, the runner never silently retries a command that was already in flight when the link broke: a transaction completion with disconnect error (`TxDoneEvent.error == "disconnected"`, rule D16) goes to `fault_policy.on_disconnect` (`Hold` or `Stop program`). `fault_policy.reconnect_wait_ms` (default `30000` ms) is the budget for waiting for auto-reconnection; once it expires, a message reports that session auto-reconnect time expired and an operator decision is awaited, while total hold time remains bounded by `hold_timeout_ms`.

Channel lease. In a `ChannelSession` there can be only one active `Lease` at a time. Manual terminal sending takes a short lease for owner `"terminal"` around queueing and completing its transaction; a program or another owner holds its lease for its period of control. Attempting an action while another owner holds the lease raises `SessionStateError` with these dictionary messages:

- `channel.error.session_busy`: `Another owner already holds this session's lease.`
- `channel.error.manual_gate_closed`: `Manual sending is held by the session owner.` (when the transaction owner closed the manual-pass gate)
- `channel.error.lease_released`: `This lease has been released or does not own the session.` (reusing a stale finished lease transaction from code/API)
- `channel.error.not_open`: `Open the channel before sending data or changing its lines.`
- `channel.error.invalid_state`: `This action is not available in the current connection state.`

For `TCP server`, target-peer selection is also tracked: `The selected client is not connected.` (`peer_not_connected`) and `The remote device closed the connection.` (`peer_closed`) guard against sending to a disconnected peer.

Bounded close time and partial sends. Closing a channel worker must never hang forever, and opening a new worker on the same device is forbidden until the previous worker has stopped. If the worker does not close within the allowed window (2 seconds in the current build, matching the message), protective messages appear:

- `The channel did not close within 2 seconds. Reopening is blocked until its worker stops.` (`channel.error.close_stuck`) - e.g. a USB or network driver call stuck inside the OS kernel; wait for the driver call to unwind, unplug/reconnect the device, or restart the application;
- `The previous worker is still stopping; reopening this device is blocked.` (`channel.error.still_closing`) - transient normal shutdown state: retry opening after a second;
- `Only part of the command was sent. The connection was closed. Check the device before sending again.` (`channel.error.interrupted_frame`) - critical bench safety warning: part of the command bytes may already have reached the instrument before the break. The program closes the connection and never retransmits the tail automatically. Before sending again, check the physical state of the mechanism, heater, or pump (the instrument may have executed part or all of the command if its UART buffer already held the rest of the frame). If the protocol has an idempotent state-read command, reconnect and read state first before repeating a power command.

All background reads and writes run in `ChannelWorker` off the GUI thread (no I/O on the UI thread): even when a network peer or driver is slow, the window stays responsive to mouse and keyboard, and transfers are bounded by the channel timeout settings.

<a id="sec-protocol-editor"></a>
## 4. Protocol editor

### 4.1 Files, opening, importing, and saving

<a id="sec-proto-files"></a>
The `Protocol` work tab (`Alt+2`) hosts the full editor for `protobench.protocol` files (`format_version` = 1). Every session has its own independent protocol draft and its own undo stack: opening a protocol in one session tab never replaces the protocol in another tab. The protocol open on a session tab also determines which commands have response layouts and match rules for transactions on that session (raw manual terminal sends have a separate nuance described in 3.8 and 10.2).

Layout of the protocol editor from top to bottom:

1. Top toolbar row: `Filter commands` field and icon buttons with accessible names/tooltips: `Command` (add command, accessible name `Add command`), `Group` (`Add group`), `Delete` (accessible name `Delete rows`, disabled-state hint to select a command or group first), `Copy commands`, `Paste commands` (key `editor.paste` is `Paste commands`), `Move up`, `Move down`, then four text buttons `New protocol` (`editor.new`), `Open protocol...` (`action.file_open_protocol`), `Save` (`action.file_save`), and `Library` (`editor.library`).
2. Middle vertical zone (splitter proportion saved in `protocol/split`, default 55%):
   - left: command table with columns `Name`, `Group`, `Code and request template`, `Parameters`, `Expected response`, `Timeout, ms`, `Retries`, `Delay after, ms`, `Description`, `Overrides` (column header `Overrides`), and `Status` (visible columns are configurable and saved in `protocol/columns`). The first row is the protocol root row `Protocol · {name}` (a group row is `Group · {name}`); clicking it shows protocol-level properties;
   - right: properties panel with three tabs `Properties` (`protocol.props.title`), `Overrides` (`protocol.overrides.title`), and a problems counter tab `Issues ({n})` (e.g. `Issues (0)` in EN, `Проблемы (0)` in RU). The `Overrides` tab lists values that differ from inherited ones (`Values that differ from the inherited ones are listed here.`) and offers a revert button to return a selected value to its inherited state (`Revert to inherited value`).
3. Bottom `Frame` zone (`blocks.title` = `Frame`, vertical splitter `protocol_body_splitter` with `protocol/block_split` default 62% for the top part): heading `Frame · {n} B` (e.g. `Frame · 5 B`), direction combo (`Request` / `Response`), build-stage combo, `Select variant` combo (shown only for protocols with `variants`), read-only `Frame HEX` line with single spaces between bytes, single-send rule panel, interactive block strip, and the selected-block properties panel.

File operations are in the `File` menu and mirror the toolbar buttons:

| Menu action (EN) | Behaviour |
| --- | --- |
| `Open protocol...` (`Ctrl+O`) | Switches the current session's work tab to `Protocol` and opens the file dialog. Binds the draft to the opened file (`self.filename` = path): subsequent `Save` writes changes back to this file. If the editor has unsaved changes, confirmation to replace them is asked first. The empty-state button `Open protocol` opens the same dialog. |
| `Import protocol...` (in `File` menu) | Chooses a JSON, YAML, or INI file and loads it as a NEW unlinked draft (`attach(stored, None)`): the source file path is NOT bound to the draft. Afterwards `Save` behaves as `Save as...`, so you cannot accidentally overwrite an imported YAML file or someone else's INI. If reading produced warnings about kept unknown fields or normalized aliases, a dialog titled `Import notices · {n}` (`editor.report`) is shown. |
| `Save` (`Ctrl+S`) | Saves a bound protocol to its current file by atomic write after checking that the file on disk was not modified by another tab or program (otherwise refuses with a conflict message about the file changed or locked by another program). For an unbound new/imported draft, acts as `Save as...`. The button and global action are enabled only when the editor permits saving (no validation errors and not in library read-only mode). |
| `Save as...` (`Ctrl+Shift+S`) | Saves the draft to a chosen file and binds the draft to that new file (new `Baseline`, dirty flag cleared). If the target file already exists, confirmation is asked with template `Replace the protocol at {path}? A backup will be kept.` |
| `Export protocol...` (in `File` menu) | Writes the current draft to a chosen file and format (`JSON (*.json)`, `YAML (*.yaml *.yml)`, or `INI (*.ini)` - filters `editor.filter_json`, `editor.filter_yaml`, `editor.filter_ini`) WITHOUT changing the draft's bound file when exporting elsewhere (`export=True` keeps the previous `Baseline` when the target is not the same file). Exporting onto the same bound file updates binding and baseline digest like a normal save. Overwrite confirmation with backup notice is shown for existing targets. |

Backups on protocol save: before overwriting an existing file, `_backup` in `packages/storage/src/protobench_storage/formats/files.py` copies previous bytes into a `backups` folder next to the protocol (for example `bench/backups/meter.json.<20 digits>-<32 hex>.bak`) and keeps at most `20` most recent copies per file. On the first save after a format migration, the original on-disk pre-migration version is backed up. Saving is atomic (temporary file in the same folder plus atomic replace after full close) and is not an undoable edit on the undo stack (`Ctrl+Z` undoes document edits, not a disk file write - restore a previous disk version from `backups`).

Validation runs in a background task-pool worker so the UI does not freeze on large files (`Checking the protocol...`). Validation results carry a request number and stale results from older text are dropped. `Level.ERROR` findings block saving, protocol-based sending, and running a program with that protocol; `Level.WARNING` findings (such as preserved unknown fields or normalized checksum aliases) do not block editing or saving.

### 4.2 Metadata, commands, groups, and parameters

<a id="sec-proto-model"></a>
The protocol file root (`Document` in `protocol-v1.json`) contains required keys `format`, `format_version`, `app`, `protocol`, `defaults`, `commands` and optional `groups`, `channels`, `variants`, `tables`, `link`, `keepalive`. File header and protocol version are separate things:

- `format` = `"protobench.protocol"` - exact format tag string;
- `format_version` = `1` - positive integer file schema version; a file with a higher version is refused with a message naming both format version and author program version;
- `app.version` - version string of the program that wrote the file (four numeric parts `MAJOR.MINOR.PATCH.TWEAK`, e.g. `"0.1.0.0"`); updated to the current ProtoBench version on a real editor save;
- `protocol` - protocol metadata: `id` (required identifier), `name` (required display name), and optional `version` (independent revision/version string such as `"1.0.0"` or `"2026-12-01"`), `description`, `device` (device model/type), `author`, `byte_order` (`"big"` default or `"little"`), and `encoding` (`"ascii"` default; one of `ascii`, `utf-8`, `latin-1`, `cp1251`, `utf-16le`, `utf-16be`). Optional empty strings are omitted on write when cleared.

With the root `Protocol · {name}` row selected, `Properties` shows `Name`, `Description`, `Author`, `Version`, `Device`, `Byte order`, `Encoding`, and timing fields `Timeout, ms`, `Retries`, `Delay after, ms`, `Min. interval, ms`, and `Byte gap, ms`, plus structural editor buttons:

- `Set up frame and CRC...` (`editor.framing`) - configure a standard frame and choose its checksum.
- `Frame layout (JSON)...` (`editor.layout`) - full `defaults.layout.blocks` array in JSON;
- `Receive framing...` (`editor.receive`, RU `Границы ответа...`), `Escaping...` (`editor.escaping`), `Byte rules...` (`editor.rules`), `Value tables...` (`editor.tables`), `Channel variants...` (`editor.variants`), `Channel settings...` (`editor.channels`), `Link monitoring...` (`editor.link`), and `Keep-alive...` (`editor.keepalive`).

These structural buttons open a JSON text dialog (`QPlainTextEdit` with error highlighting) with hint `Enter a JSON value of type {shape}. Clear the field to remove it.` The text is parsed by `protocol_files().parse(raw, shape)` in a background task; on a syntax or schema error the dialog does not close and prints `Line {line} · {path} · {message}` (`editor.position`), for example `Line 3 · commands[read_temp].response · ...`. `Cancel` or `Esc` discards the text. Clearing the field removes an optional key (or sets an empty block list for a layout), preserving the difference between a missing key, an empty list, and `false`/`0`.

`Byte order` and `Encoding` are edited in text/combo fields (`big`/`little` for byte order; encoding from the six allowed encodings) with a revert-to-default button. Inherited settings show source attribution: template `{value} · {source}` (`editor.source`), e.g. `big · Protocol`. Commands and groups have the same timing and byte-order/encoding properties which can be set locally or left empty to inherit from the higher level.

Commands. An item in `commands` has required `id` and `name`, optional `group` (group ID), `description`, `code` (command bytes in HEX such as `"04"` or `"02 10"`), `params` (parameter list), `payload` (child blocks of payload data substituted into the `payload` slot), `example` (parameter values for preview), `response` (response description), `direction` (`"request"` default or `"unsolicited"` for an incoming spontaneous message definition), `await` (`"response"` or `"none"`), and `overrides` (`Overrides`).

A schema detail that matters: `direction` and `await` belong on the command object next to `id` and `response`, whereas `response` holds `match`, `layout` (or `variants` instead of a fixed `layout`), `separator`, and `error_codes`. Example of an unsolicited command entry:

```json
{
  "id": "fault_event",
  "name": "Device fault event",
  "direction": "unsolicited",
  "await": "none",
  "response": {
    "match": { "mode": "fixed", "offset": 0, "bytes": "E0 01" },
    "layout": {
      "blocks": [
        { "id": "f0", "kind": "field", "type": "u8", "value": 224 },
        { "id": "code", "kind": "field", "type": "u8" }
      ]
    }
  }
}
```

Response-wait rule: by default `await` resolves to `response` when the command has `response` and `none` when it does not. Fire-and-forget (`await: "none"`) completes as soon as bytes are written to the transport. `await: "response"` without a `response` structure is invalid, and `direction: "unsolicited"` forbids `match.mode` = `next` (an unsolicited message is described by frame content and never opens an outgoing transaction).

Clicking `Command` creates a command with a fresh ID, base name, and empty structure. Groups (`groups`) are a flat list of `{id, name, description?, overrides?}`; nested groups are forbidden. Assign a command to a group via the `Group` property (`None` or a group name). Deleting a group leaves commands with a dangling group reference highlighted as a `frame.error.reference` problem until fixed (unassign commands to `None` first).

Parameters (`Parameters...` / `editor.params`). Edited as a JSON array of `[Parameter]` with keys `id`, `type` (required), `name`, `unit`, `default`, `min`, `max`, `table` (optional). Parameter `type` uses the same field-type token list as blocks (4.3), and `min`/`max` numeric bounds apply to numeric types. Semantics:

- Parameter value type, inclusive bounds `min <= value <= max`, and membership in `table` (when specified) are all checked. Floats in a file must be finite; `null` is forbidden anywhere in the tree.
- On a real send, explicitly passed step/call parameters win; for a parameter not passed, its `default` is used (if set). If a required parameter has neither a passed value nor `default`, sending is blocked with `Supply the required parameters and remove any undeclared ones.` style error (`frame.error.parameter`).
- `example` (`Preview values...` / `editor.example`, mapping `{param_id: scalar}`) provides values for the editor's preview picture and preview calculation ONLY. `example` values are never substituted for missing required parameters on a real instrument send - sample data from a file never reaches hardware by accident.
- Inside a frame, a parameter binds to a block via the block's `param` property (parameter ID). In the request-template dialog (`Append request template...` / `editor.template`), insertion syntax is explained by `editor.template_hint`: the template appends payload bytes after the command code and current request content. Examples: hex template `01 03 {{addr:u16be}}` inserts a typed `u16` big-endian field for parameter `addr`; text template `MEAS:WL {{wl:.1f}}\r\n` formats `wl` with one digit after the decimal point and appends CRLF. Generated template fields use schema types. Malformed braces, bytes, or parameter types produce `Check the bytes, braces and parameter types.` (`editor.template_invalid`). After adding a template, define the new entries in `params` and check sample values via `Preview values...`.

### 4.3 Frame blocks and field types

<a id="sec-blocks-types"></a>
A frame layout (`defaults.layout.blocks` for requests and `response.layout.blocks` for responses) is an ordered array of blocks. Every block has required `id` and `kind` and optional `enabled` (default `true`; disabled blocks stay in the list and emit zero bytes) and `optional` (default `false`, allowed only on trailing response blocks). The interactive strip displays nine request-side block kinds from `blocks.kind.*` plus the response repeat group:

| `kind` in JSON | Label (EN) | Purpose and key block properties |
| --- | --- | --- |
| `const` | `Constant bytes` | Fixed byte sequence from `bytes` (`"AA 55"`). Can be split, merged with neighbours, and resized. Checked as a constant on receive. |
| `raw` | `Raw bytes` | Untyped editable `bytes` (manual layout without a computable field type). Like `const`, supports `Split block`, `Merge with next`, and resize. |
| `field` | `Data field` | Typed field: `type`, `size` (for types without fixed width), `byte_order`, `encoding`, `table`, `text_format`, `sign_magnitude`, `reverse_bits`, `representation`, plus exactly one send-value source: `value`, `param`, or `expr`. |
| `address` | `Address` | Device-address field: same type properties as `field`, plus can take address from the current session (`source: "session"`) when configured in the address model. |
| `code` | `Command code` | Inserts the selected command's `code` bytes once. An active request layout must not contain more than one active `code` block; range references use its ID. |
| `payload` | `Payload` | Slot into which the command's `payload` list is expanded once. Even when the list is empty, the slot keeps its ID so `from`/`to` range references stay valid while contributing `0` bytes. A `payload` block cannot recursively contain `payload` inside it. |
| `length` | `Length` | Computed length field: `range` (`{"from": id1, "to": id2}`), `size` (1, 2, or 4 bytes), `adjust` (signed integer, default `0`), `byte_order`, `encoding` (`binary`, `decimal`, `hex_upper`, `hex_lower`), `width` (required character width for text encodings). |
| `checksum` | `Checksum` | Computed checksum: `range` (inclusive of both boundary block IDs), `algorithm` (name string or custom CRC object), `byte_order`, `form` (`binary`, `hex_upper`, `hex_lower`), `input_word_reverse`, `check`, `check_input`. |
| `bits` | `Bit fields` | Packed word of `size` bytes (`byte_order`) with nested `fields` array. Each field has `id`, `offset` (bit number from the least significant bit of the word), `width` (> 0 bits), optional `table`, and value source (`value`/`param`/`expr`). Overlapping masks or bits outside the word width are rejected; unused bits are `0` on send. |
| `repeat` | Repeat group (response layouts) | Response `Block_repeat` with required `count_expr` (safe expression for repeat count) and `blocks` (nested array for one iteration body). Count is evaluated and checked as an integer from `0` up to `MAX_REPEAT_COUNT`; `0` legitimately yields zero group occurrences with no bytes. Nested template `blocks` must not be empty, and iteration/size/nesting budgets are enforced - exceeding them rejects the frame with `receive.error.repeat`. |

Field types (`type` tokens, 23 total):

- unsigned integers `u8`, `u16`, `u24`, `u32`, `u40`, `u48`, `u56`, `u64` (byte multiples from 1 to 8 bytes);
- signed integers `i8`, `i16`, `i24`, `i32`, `i40`, `i48`, `i56`, `i64`: two's complement by default, or sign-and-magnitude when `sign_magnitude: true` (top bit is sign, remaining bits magnitude);
- floats `f32` and `f64` (finite IEEE-754 values in chosen `byte_order`; `NaN` and infinities on send/receive are rejected by field-value validation);
- `bcd` - packed BCD: each nibble holds a decimal digit, high nibble first; on send every nibble must be digit `0..9` (nibbles `A..F` are invalid BCD);
- strings and raw byte types `ascii`, `text`, `bytes`, and `hex_text`, whose byte size is set by `size` (positive integer; for `text`/`ascii` this is the byte-region length in the field's `encoding`, not Unicode code-point count for multi-byte UTF-8). Text is encoded with field `encoding` (one of `ascii`, `utf-8`, `latin-1`, `cp1251`, `utf-16le`, `utf-16be`); lone surrogates or characters not representable in the encoding are rejected before frame build.

Three forms of block `size` (`$defs.size`):

1. Positive integer byte count (e.g. `2` or `32`).
2. Object `{"expr": "<expression>"}` - safe expression evaluated BEFORE buffer allocation; must yield a finite positive integer within frame limits. Useful for data-length sizes derived from an earlier parameter or counter.
3. String `"rest"` - variable remainder inside a bounded container/frame (for a trailing variable-length field when total frame size is bounded by receive `max_frame` or an outer `size`). Outside a bounded container `"rest"` makes size ambiguous and fails validation.

Other field properties:

- `byte_order`: `"big"` (most significant byte first) or `"little"` (least significant first). If omitted, inherits active protocol/variant/command byte order. Byte-order combo options are `Default` (`Default`), `Big-endian`, and `Little-endian`.
- `representation` (for `code`, `payload`, `field`, `bits`, `address`, `const`, `raw`): exactly two allowed values - `"binary"` (default, identity) and `"hex_upper"` (each byte becomes TWO ASCII hex characters in UPPERCASE, e.g. byte `0xAB` becomes bytes `41 42` = ASCII `"AB"`). `hex_lower` is NOT allowed for `representation` (`$defs.sign` has only `binary` and `hex_upper`); lowercase hex exists separately on checksum/length `form`/`encoding`. `representation` is applied once at encoding stage 1, so a represented `payload` converts the expanded payload byte set once rather than re-converting children repeatedly. A `35`-byte payload with `representation: "hex_upper"` occupies `70` logical bytes before length, checksum, and escaping. On receive, framing/length/checksum are checked on the represented bytes, then covered blocks are converted back from ASCII hex to bytes for `code` matching and typed field reads (odd hex length or non-hex character is a receive error).
- `text_format` (text representation of numeric fields): object with `style` (`decimal`, `fixed`, `hex_upper`, or `hex_lower`) and optional `width` (minimum/fixed string width) and `precision` (digits after decimal point for `fixed`). Formatting runs through a restricted formatter without arbitrary Python format specs; overflowing `width` is rejected rather than silently truncating a value.
- `table`: ID of a table from root `tables` (or model built-in table). On an integer field it acts as an enumeration: on send a string entry name or numeric value is checked against the table; on receive membership in the table is checked (`Select a value from the specified table.` on violation), while the parameter UI offers human-readable table entry names.
- `reverse_bits` (boolean): reverses bit order inside each byte before hex rendering / after parsing - useful for UART peripherals that put LSB first on the wire inside a byte.
- `scale` and `unit` (numeric fields): decoded `published = raw_value * scale + offset_value` where `scale` defaults to `1` and offset to `0`, tagged with `unit` (Section 4.7).

### 4.4 Prefixes, length, checksums, and escaping

<a id="sec-framing-crc"></a>
Select the top protocol row and click `Set up frame and CRC...` (`editor.framing`) in `Properties`. The dialog has four fields.

- `Prefix, HEX` (`editor.prefix`) - non-empty constant start-of-frame bytes (creates/updates a constant block before command code);
- `Suffix, HEX` (`editor.suffix`) - constant end-of-frame bytes;
- `Length field, bytes` (`editor.length`) - computed length size (`None`/`0` or 1, 2, or 4 bytes; inserted before payload slot; hint explains that length covers data bytes and checksum runs from command code to end of data by default);
- `Checksum` (`editor.checksum`) - choose `None`, one of the first seven algorithms, or one of the 113 CRC models. The models are sorted by width, then by name. Click `Choose CRC...` next to the list to search.

For frames with custom blocks, the `Choose CRC...` and `OK` buttons in this dialog are disabled. Close the dialog and choose a CRC in the block properties to keep the frame layout intact.

**Find a CRC by name or alias**

1. For a standard frame, click `Choose CRC...` next to `Checksum`. To edit a specific block, select a command, click its `Checksum` block under `Frame` and check `Where to edit`. Choose `This command` to limit the change to the selected command. Click `Choose CRC...` next to `Algorithm`.
2. Enter part of a name or an alias. The search ignores case, spaces, hyphens and slashes. For example, `crc32c` finds `CRC-32/ISCSI`. Try `darc` and set `Width, bits` to `82`. Only `CRC-82/DARC` remains. Click `Clear filters` to see all 113 models again.
3. Click a result or use ↑ and ↓ in the search field. Compare Poly, Init, XorOut, RefIn, RefOut and Residue with the device manual. For `CRC-82/DARC`, the `CRC of 123456789` is `0x09EA83F625023801FD612`. This is the check value for the nine ASCII digits.
4. Click `Select`, press Enter or double-click the row. The algorithm field shows the canonical name. In the standard frame dialog, click `OK` to apply the change. Block properties update the draft immediately. To leave the previous algorithm unchanged, click `Cancel` or press Esc in the catalogue.

Drag the divider between the results and the parameters to resize the panels. ProtoBench remembers the position. Double-click the divider to restore the original proportions.

Seven non-CRC checksums (`SUMS` names are canonical in files):

| Algorithm name | Width and definition |
| --- | --- |
| `SUM8` | Sum of all bytes modulo `2^8` (1 byte). |
| `SUM16` | Sum of all bytes modulo `2^16` (2 bytes serialized in `byte_order`). |
| `XOR` | Bitwise XOR of all bytes (1 byte). Example: for `51` and `2A`, `0x51 ^ 0x2A = 0x7B`. |
| `LRC` | Two's complement of `SUM8` (`(-sum) & 0xFF`), so the sum of frame bytes including LRC gives `00`. This is the only canonical LRC name in files. |
| `RFC1071` | 16-bit internet header checksum: sum of 16-bit big-endian words with end-around carry and one's complement of the result. An odd trailing byte is zero-padded on the right. Verified vector: input `00 01 F2 03 F4 F5 F6 F7` gives `22 0D` big-endian; without last byte `F7` it gives `23 04`. |
| `FLETCHER-16` | Two-component Fletcher sum over 8-bit bytes, 16-bit result. |
| `ADLER-32` | 32-bit Adler checksum (`zlib.adler32`). |

Greg Cook's RevEng CRC catalogue is built into the application and available offline. Case and punctuation matter in protocol files. On import, ProtoBench replaces an exact catalogue alias with the canonical name, for example `CRC-8` with `CRC-8/SMBUS`, and displays `Replaced checksum name {alias} with {name}.` (`formats.alias`). Unknown names and incorrect case produce `Unknown checksum algorithm: {name}.` (`checksum.error.unknown`).

On a selected `Checksum` block, the block properties panel offers:

- `Algorithm` (`blocks.field.algorithm`) - combo of all `120` algorithms plus an entry showing an already-defined custom CRC (`Custom CRC-{width} (poly={poly}, init={init}, xorout={xorout})`, `blocks.algo.custom`);
- `Format` (`blocks.field.form`) - `Binary` (`binary`), `Uppercase HEX` (`hex_upper`), or `Lowercase HEX` (`hex_lower`). With `binary`, checksum bytes are emitted numerically according to `byte_order`; with `hex_upper`/`hex_lower`, the numeric result is converted to ASCII HEX characters (checksum byte count on the frame doubles: a CRC-16 in `hex_upper` takes `4` ASCII bytes);
- `Byte order` - explicit byte order for serializing checksum bytes (inherited from frame by default), letting you serialize CRC little-endian while keeping payload big-endian;
- `From` and `To` (`blocks.field.from` / `blocks.field.to`, RU `от` / `до`) - start and end block IDs of coverage in the current active block order. BOTH endpoints are inclusive, along with all blocks between them (and bytes inserted inside the range by `insert` rules).

Custom CRC object (Rocksoft/Williams parametrized model) in `algorithm`:

| `algorithm` key | Type and validation |
| --- | --- |
| `width` | Integer `1` to `64` (custom CRC width; named catalogue CRCs can be wider, e.g. `CRC-82/DARC` has width 82). Outside range gives the CRC width error (`checksum.error.width`). |
| `poly` | Unsigned integer within `width` bits, normal polynomial form WITHOUT implicit top term `x^width`. Must be odd (least significant bit 1, `x^0` term present); an even polynomial is rejected (`checksum.error.poly_even`). Example: `0x07` for CRC-8 or `0x8005` for CRC-16/MODBUS are both odd. |
| `init` | Integer `0 .. 2^width - 1` - initial register value. |
| `refin` | Boolean `true` or `false` (NOT `1`/`0` - numbers and strings for reflection flags are rejected by type): input byte/bit reflection before polynomial processing. |
| `refout` | Boolean `true` or `false` - output reflection of final register. |
| `xorout` | Integer `0 .. 2^width - 1` - final XOR mask applied to the register. |

Optional checksum block keys extending verification and input:

- `byte_order` - byte order for binary CRC serialization (also determines byte-to-hex order for `hex_*` form, with a partial leading byte's unused high bits zero-padded for non-multiple-of-8 widths);
- `input_word_reverse` - positive integer word size in bytes. Before computing, bytes within each FULL word of the covered input are reversed without changing payload bytes in the frame. If covered data length is not divisible by `input_word_reverse`, calculation fails with `Data length {length} is not a multiple of the word size {word_size}.` (`checksum.error.word_length`);
- `check` and `check_input` - `check_input` is an explicit reference byte string (HEX) for which the program computes the checksum and compares it to `check` (written as full-width big-endian hex). For ordinary untransformed algorithms without explicit `check_input`, the default check input is ASCII `"123456789"` (RevEng published check value). For an algorithm with `input_word_reverse` or other custom transformation, provide explicit `check_input`. A mismatch rejects the checksum config with `The checksum does not match the reference value.` (`frame.error.check`). You can compute a reference directly in Python: `from protobench.domain.checksums import registry; registry.algorithm("CRC-16/MODBUS").compute(bytes.fromhex("04 03 02"))`.

Frame build stages and length. Order is strict:

1. Encode field values and placeholders of final width (applying `representation` and `size` expressions).
2. Apply byte rules at stage `logical` (before checksum) and recompute covered spans if byte counts changed.
3-5. Evaluate computed fields and length fields, then checksums in block order along the layout. Length counts represented UNESCAPED bytes of blocks in its `range` plus `adjust`; a negative total or overflow of `size`/`width` capacity is rejected. Checksum dependence on its own computed bytes (or on a field that itself depends on that checksum) is detected and rejected as a dependency cycle (`frame.error.dependency`).
6-8. Apply byte rules at stage `framed` (after checksum, without recomputing length or checksum), then apply `escaping` byte-stuffing in its `range`, then apply `wire` stage rules on the final wire bytes.

Every intermediate and final frame is capped at `65536` bytes (`A21`); size allocations are checked before allocation (`frame.error.size`).

Escaping (`escaping`) is edited as JSON (`Escaping...`). All bytes in format files are written in UPPERCASE hex: a single byte as 2 hex characters (`"7D"`), a byte list as space-separated pairs (`"7E 7D"`):

- `enabled` (boolean, default `false`) - while `false`, bytes are untouched regardless of other fields;
- `preset` - one of four presets: `"slip"`, `"hdlc"`, `"dle"`, or `"custom"`. Fixed tables from `domain/frame/escape.py`:
  - `"slip"` -> `SLIP`: escape marker `0xDB` (`"DB"`), escaped set `C0` and `DB` (`"C0 DB"`), replacements `0xC0 -> 0xDC` and `0xDB -> 0xDD` (RFC 1055 SLIP pairs, not simple `0x20` XOR);
  - `"hdlc"` -> `HDLC`: escape marker `0x7D` (`"7D"`), escaped set `7D` and `7E` (`"7D 7E"`), replacements `0x7D -> 0x5D` and `0x7E -> 0x5E` (equivalent to XOR `0x20`);
  - `"dle"` -> `DLE`: escape marker `0x10` (`"10"`), escaped byte `10`, replacement `0x10 -> 0x10` - doubling DLE itself (`10` is sent as `10 10`, the one allowed self-substitution exception for the escape byte itself);
- for `custom`, three keys: `escape` (2 hex chars, e.g. `"7D"`), `set` (space-separated HEX byte list, e.g. `"7E 7D"`), and `xor` (2-hex-char mask, e.g. `"20"`). The custom substitution builds `b ^ xor` for every byte in `set` plus the `escape` byte itself (`xor_scheme`): source byte `b` is sent on wire as pair `<escape> <b ^ xor>`;
- `range` (optional `{"from": id, "to": id}` block IDs) - logical frame region to stuff. By default the body inside prefix and suffix is escaped (or the whole frame if none per format boundary rules); delimiter prefix/suffix bytes outside `range` are not escaped. An empty range is skipped.

Reversibility checks (`escape.error.*` with 0-based byte offset `{offset}` and hex `{value}`) guarantee unambiguous decoding:

- `escape` byte must belong to the escaped set (`The escape byte {value} must be in the escaped set.` for contradictory explicit sets);
- no replacement `b ^ xor` (other than allowed escape-byte self-substitution) may itself belong to the escaped set - otherwise on unescape it would be misread as a fresh marker (`escape.error.substitute` / set self-membership error);
- two distinct source bytes cannot share the same replacement pair (`Two bytes have the same substitute.` style check);
- all byte strings must be valid 2-character uppercase hex `00`..`FF`.

Worked `custom` example: `escape = "7D"`, `set = "7E 7D"`, `xor = "20"`. Source byte `7E` gives `0x7E ^ 0x20 = 0x5E`, so on wire it becomes `7D 5E`. Source byte `7D` gives `0x7D ^ 0x20 = 0x5D`, so it becomes `7D 5D`. On receive, wire pair `7D 5E` unescapes back to `0x5E ^ 0x20 = 0x7E` and `7D 5D` to `0x5D ^ 0x20 = 0x7D`.

In the editor enable escaping and switch the preview stage combo between `Fields`, `Length and checksum`, `Escaping`, and `On the wire` to compare logical bytes (where length and checksum are computed) with actual stuffed wire bytes. A dangling escape byte at end of stream reports `Byte {offset}: the data ends with the escape byte.` (`escape.error.dangling`) and an invalid byte after marker reports `Byte {offset}: {value} cannot follow the escape byte.` (`escape.error.substitute`).

### 4.5 Override scopes and byte rules

<a id="sec-overrides"></a>
One shared set of commands serves different interfaces, command groups, and one-off differences through layered `Overrides` rather than duplicating near-identical commands. Understanding the scope chain is the main key to editing: you see not only final bytes, but which level each property and block came from.

Exact priority order in the resolver (`domain/resolve/resolver.py`, `resolve` applying layers lowest to highest):

1. `protocol` - base protocol settings and layout (`defaults.layout.blocks`, `defaults` timing/receive/escaping settings grouped into settings, plus `defaults.rules`). Scope label `Protocol` (`editor.base`/`editor.scope.protocol`), block-card letter `P` in EN (`П` in RU).
2. `variant` - patch from the selected channel entry in `variants` (applied right after base protocol, before group). Label `Variant` (`editor.scope.variant`), card letter `V` in EN (`В` in RU).
3. `group` - `overrides` of the command's group when `group` is set. Label `Group` (`editor.scope.group`), card letter `G` in EN (`Г` in RU).
4. `command` - `overrides` of the command itself. Label `Command` (`editor.scope.command`), card letter `C` in EN (`К` in RU).
5. `send` - one-send overrides passed to the engine for one calculation/send only and never saved to a file. Label `Single send` (`editor.scope.send`), card letter `S` in EN (`О` in RU).

A lower layer (e.g. `Command`) overrides inherited settings and block properties from higher layers without erasing sibling sections it did not touch.

How `Overrides` merge. An `overrides` record can contain `settings`, `layout`, `detached_layout`, `rules`, `disable_rules`, and `response_layout` (`settings` covers `timing`, `receive`, `escaping`, `byte_order`, and `encoding`):

- `settings` deep-merges leaf fields (`_merge` for `timing`, `receive`, `escaping` and scalar `byte_order`/`encoding`): if a command changes only `response_timeout_ms`, sibling fields `retries`, `after_ms`, `min_interval_ms`, and `inter_byte_ms` stay inherited. Lists, however, replace lists wholesale rather than concatenating by index.
- `layout` - list of operations on the inherited block layout, applied strictly in array order. Each operation has `id` (operation ID unique within this patch list) and `op`:
  - `set` - requires `block` (ID of an existing block in the layout) and `props` (properties to change; changes `props` but cannot change the block's own `id` or immutable identity keys; trying to change ID is rejected as `frame.error.patch`);
  - `insert` - inserts a new `block` record (with a new unique `block.id`) relative to an anchor: field `after` (ID of an existing block) places it AFTER that block; when `after` is omitted, the new block is inserted FIRST in the layout (not last - remember this in hand-written JSON!);
  - `remove` - removes block by `block` ID (check `range` references - dangling references produce a `reference` error that can be fixed or undone with `Ctrl+Z`);
  - `move` - moves existing block `block` to just after `after` (or to the start when `after` is omitted).

Cyclic move chains (a block moving into its own descendant chain via `after`) and references to nonexistent anchor IDs are resolve errors. A broken layout is NOT hidden from you: the editor keeps it visible with highlighted problems for repair or `Ctrl+Z`, while sending a frame with unresolved references is blocked.

- `detached_layout` (`{"blocks": [...]}`) - explicitly detaches the layout from inheritance: the full own `blocks` list is used instead of patching the parent layout. Button `Detach frame layout` (`blocks.action.detach`) on the bottom block panel creates it; removing `detached_layout` (or reverting an inherited block) rejoins inheritance.
- `response_layout` - array of the same `set`/`insert`/`remove`/`move` operations applied to the RESPONSE block layout (starting from command `response.layout.blocks` or applicable conditional layouts in `response.variants`). Response block IDs and `response_layout` operation IDs live in their own namespace separate from request IDs and are checked against their own targets.
- `rules` - list of new byte-change rules for the current scope. Rules from all levels accumulate into one effective list (level order from protocol to single send), but each lower level subtracts by `id` the rules listed in its `disable_rules` - so a command can disable ONE specific inherited protocol rule while keeping the rest.

Byte rules panel in properties. When a protocol, group, or command row is selected, the properties panel shows `Byte rules` (`blocks.rule.title`). It lists effective rules for the selected row (empty text: `No effective byte rules for this command.`). Rule item format (`blocks.rule.item`): `[{scope}] {summary}` in EN (RU `Область «{scope}» · {summary}`), where `{summary}` is one of:

- `byte {index}: 0x{value}, mask 0x{mask}` - set byte with mask;
- `insert at {index}: {data}` - insert bytes;
- `remove at {index}, byte count: {count}` - remove bytes.

Item tooltip shows origin and stage: `Source: {scope}; stage: {stage}; current block: {block}` (`blocks.rule.origin_tip`), with one of three stage labels `Before checksum` / `After checksum` / `On the wire` (`blocks.rule.stage.logical`, `framed`, `wire`).

Three application stages (`stage` defaults to `logical`):

- `logical` (`Before checksum`): applied BEFORE length and checksum computation, so inserted or removed bytes within their range are included in recomputed length and checksum;
- `framed` (`After checksum`): applied to the already-checksummed logical frame WITHOUT recomputing length or checksum (useful for adding a transport byte excluded from checksum or patching a bit before escaping); indices refer to the frame after logical and computed stages;
- `wire` (`On the wire`): applied AFTER escaping on final wire bytes. Because stuffing shifts positions, interactive per-byte preview rules are available only at `On the wire` stage (`blocks.reason.escape_rule`: switch the stage selector to `On the wire` first).

Rule operation parameters (`domain/model/rules.py`, `SetByte`, `InsertBytes`, `RemoveBytes`):

- `set` (`SetByte`): fields `id`, `index`, `stage` (default `logical`), `value` (in format file a 2-uppercase-hex string `"5B"`), and optional `mask` (2-hex string, default `"FF"` = all bits). Buffer update formula is `data[pos] = (data[pos] & ~mask) | (value & mask)`: with `mask` = `0x0F` only the low nibble is replaced and high nibble preserved. Setting a flag bit with `0x80` does not clobber lower data bits.
- `insert` (`InsertBytes`): inserts a non-empty HEX byte string `bytes` (e.g. `"02 1C"`) BEFORE position `index`. Inserted bytes belong to the next block after the insertion point, or to the last block when inserted at the very end - which determines whether they fall inside a `length` or `checksum` `range` that spans blocks!
- `remove` (`RemoveBytes`): removes `count` (positive integer) bytes starting at `index`. The whole removal span must exist inside the buffer - partial removal past end of frame is rejected.

Signed indices `index`: for existing bytes `0` is first byte from start of region/frame (for `set` and `remove` byte index at the chosen stage), and `-1` means the LAST byte (`-1` from end); negative indices from `-1` down to `-len` count from the end. For an INSERTION point (`insert`), `-1` by specification convention inserts AFTER the last byte (at end of frame), while a non-negative position inserts before the byte at that index. A rule whose `index` falls outside the frame at its stage is not silently executed on a neighbour - it gets an out-of-range mark and blocks saving and sending until fixed.

`Remove byte rule` button (`blocks.rule.remove`) behaves differently depending on rule ownership:

- if the rule belongs to the currently edited scope (`rule.scope == scope`), it deletes the rule from `rules` at this level (tooltip `Remove this rule from the current scope.`);
- if the rule is INHERITED from a higher scope (`rule.scope != scope`, e.g. a Protocol rule viewed on a Command), the button does not delete someone else's object - it disables that inherited rule for this scope only by adding its `id` to this level's `disable_rules` (tooltip `Disable this inherited rule for the current scope only.`). A `disable_rules` entry must reference an existing inherited rule (`frame.error.rule`).

`retargeted` and `out of range` marks. Structural edits (dragging a block, splitting, merging, resizing, or deleting a block) shift byte positions while numeric `index` values of old `set`/`insert`/`remove` rules stay integers. The resolver compares the owning block at the index before and after the edit and appends warning marks via `{item} ({marks})` (`blocks.rule.marked`):

- `retargeted` (`blocks.rule.retargeted_mark`): index is still inside the frame but now points to a DIFFERENT block. Tooltip explains that after moving, resizing, or removing a block this index points at another block. Inspect the target block visually and fix `index` or remove the rule before running;
- `out of range` (`blocks.rule.out_of_range_mark`): index no longer exists in the frame at that stage. Sending and saving are genuinely blocked until such a rule is corrected or removed.

Single-send rule panel in preview. Under the frame header is the group `Single send (rules for one send, not saved)` (`blocks.one_send.title`):

- field `Index` (`blocks.one_send.index_label`, placeholder `0 or -1`);
- field `Byte (HEX)` (`blocks.one_send.value_label`, placeholder `For example, 5B`);
- `Rule stage` combo (`logical`/`framed`/`wire` with the three stage labels);
- buttons `Add for single send` and `Clear` plus a status hint line (`No single-send rules. Saved command overrides are unchanged.` or `Single send. Rule count: {count}`).

How it works in this build (`Preview.send_overrides()` and `ProtocolArea._check`): each added row becomes a temporary `SetByte` rule for frame calculation; on editor recheck the engine calls `factory().check(draft, command, variant, send=one_send)` with `Overrides(rules=...)` at scope `send` and immediately recomputes the preview, block strip, `Frame HEX` field, and byte-provenance display. An invalid index or non-hex byte shows `Enter an integer index and a hex byte from 00 to FF.` in the status hint, otherwise rule count is shown. Saved command overrides are NOT modified and these rules are NOT written to a file. `Clear` removes all temporary rules and restores the saved calculation. To send the exact preview, copy `Frame HEX` at the `On the wire` stage to the terminal in `HEX` mode. In `Command` mode the terminal builds a new frame without the temporary preview rules.

Byte provenance and property sources. Every assembled byte carries provenance: which block produced it (`{block}`), from which scope its structure or patch came (`{scope}`), at which stage (`{stage}` - `Encoding`, `Length`, `Checksum`, `Escaping`, `Expression` in `editor.trace.*`), and under which rule it was changed (`{rule}`). Provenance string template (`editor.origin`): `Byte {index} · {block} · {scope} · {stage} {rule}`. In preview models these appear in cells and tooltips with localized scope (`Protocol`, `Variant`, `Group`, `Command`, `Single send`) and stage names. Block cards themselves show the owning scope letter (`P`/`V`/`G`/`C`/`S` in EN, `П`/`В`/`Г`/`К`/`О` in RU) and state `Inherited` or `Overridden` (`state.inherited`/`state.overridden`; card tooltip `Block {id} ({kind}) · {state} · {source}`). Next to inherited settings in properties you also see `{value} · {source}` (e.g. `300 · Protocol`), answering at a glance why a byte is `3` when the base code was `0`.

### 4.6 Interactive blocks and frame preview

<a id="sec-frame-blocks"></a>
The block strip (`BlockCanvas`) is a graphical layout editor synchronized with the JSON block structure and HEX string. Any edit in any view (properties, block drag, JSON dialog) goes through `packages/ui/src/protobench_ui/application/frame_blocks.py` and becomes an ordinary undoable `Edit` command on the session's shared undo stack.

Header controls of the `Frame` panel:

- current size heading `Frame · {n} B` (or `Frame` before a command is selected, with empty hint `Select a command to see its frame as blocks.` - `blocks.empty`);
- direction combo with two values: `Request` and `Response` - switches editing/viewing between `defaults`+command request and `response` (or a conditional response variant). When a command has no response layout, the response view explains `No response layout` (`editor.no_reply`);
- stage combo of four values (`blocks.stage.*` indices 0 to 3 in `protocol/stage`): `Fields`, `Length and checksum`, `Escaping`, and `On the wire` (`protocol/stage` default is 3 = `On the wire`, so wire bytes after length, checksum, and escaping are shown immediately). The chosen stage is persisted in settings;
- `Select variant` combo (`editor.choose_variant`, shown only for protocols with `variants`) lets you choose a variant explicitly for offline preview before connecting a channel; while unselected, the panel prompts to choose a channel variant;
- read-only `Frame HEX` line (`blocks.hex_label`, accessible name; visually next to selectors): always shows exact bytes of the selected stage separated by one space, in sync with block cards. Each block card also shows its local logical bytes before byte rules and escaping in its `Block HEX` (`blocks.field.hex`) row, with tooltip `Logical block bytes before byte rules and escaping.`

Mouse gestures on the strip (described by hint `Drag a block to reorder; double-click it to edit its hex.`):

- drag-and-drop a block card to a new position reorders blocks, creating a `move` operation in `overrides.layout` of the chosen scope;
- double-click a card to edit its bytes/value (`hex_edit`): entering hex for a typed field updates the typed value (rule A12), and invalid hex does not destroy the current value.

Keyboard commands on a focused block strip work locally in the widget (independent of main-window global shortcuts and NOT reassignable on the `Keys` settings page):

| Keys on focused strip | Action |
| --- | --- |
| Left/Right arrows (and Up/Down by selection) | Select previous/next byte or block on the strip (moves byte cursor by 1). |
| `Alt` + Left/Right | Move selected block one position earlier or later (`move_block`). |
| `Shift` + Left/Right | Shrink or grow selected block size (`resize_smaller` / `resize_bigger`) if the block type allows resizing. |
| `Insert` | Add a block after current position/selection. |
| `Delete` | Delete selected block (`remove_block`) if removable in current scope. |
| `F2` or `Enter` | Edit bytes (or value) of the selected block - start block edit mode. |
| Printable hex digits `0`-`9` and `A`-`F` (either case) | First hex character is stored as high nibble, second completes the byte and immediately sets a rule for that byte at the selected stage. While the first character is entered, hint shows `Byte {index}: {digit}`. |
| `Ctrl+Shift+D` | Split selected frame block in two (`split_block`). |
| `Ctrl+Shift+M` | Merge selected block with the next block (`merge_blocks`). |
| `Esc` | Cancel unfinished byte nibble input or cancel current HEX editing without applying. |

Below the strip, the selected-block panel (`BlockProperties`) exposes the same operations as buttons and disables invalid ones in advance with explanatory `reason.*` tooltips:

- scope selector `Where to edit` (`blocks.scope.label`): three edit scopes `This command` (`command`), `Group` (`group`), and `Protocol` (`protocol`). Model checks which scope may modify a given block: e.g. some structural changes work only in `This command` scope and otherwise explain `Switch to This command scope to edit this block.` (`blocks.reason.scope`). All edits from this selector write strictly into `overrides` of the chosen scope.
- action buttons (`blocks.action.*`):
  - `Add block` - insert a new frame block of the chosen kind;
  - `Remove block` - remove block from current scope;
  - `Split block` - cut selected block into two halves;
  - `Merge with next` - join adjacent blocks into one;
  - `Convert to raw bytes` (`to_raw`) - explicitly remove type binding from a field or address into computed `raw` bytes so it can then be split and merged like ordinary bytes;
  - `Revert to inherited` (`reset`) - drop local overrides of this block and restore the inherited version from the parent scope;
  - `Detach frame layout` (`detach`) - create `detached_layout` with its own independent block list;
  - expand/collapse long byte arrays (`Expand long block bytes` / `Collapse long block bytes`) - visual display folding only, never changing bytes.
- edit fields: `Block HEX` (`blocks.field.hex`), `Value` (`blocks.field.value` - value/param/expr source), `From` and `To` (for `length`/`checksum` range), `Byte order` (`Default`, `Big-endian`, `Little-endian`), `Length field, bytes` (`size` 1/2/4 for length blocks), `Algorithm` and `Format` (`Binary`, `Uppercase HEX`, `Lowercase HEX`) for checksums, plus reason/error line.

Exact structural restrictions (`blocks.reason.*`) - these protect computable templates:

- `kind`: split is allowed only for `const` and `raw` blocks (`Split is available only for constant or raw byte blocks.`).
- `typed`: typed `field`/`address` blocks with computed bytes must first be converted with `Convert to raw bytes` (`Convert the field to raw bytes first.`) - losing type binding is an explicit user action, never silent.
- `small`: a 1-byte block cannot split into two non-empty blocks (`At least two bytes are required to split a block.`).
- `merge`: only adjacent `const` or `raw` blocks with the same format can merge (not a field with a constant or non-adjacent blocks).
- `resize`: only constant/raw byte blocks and length fields can change size (`Resize is available for constant or raw byte blocks and length fields.`).
- `hex_length`: length and checksum bytes are computed automatically - type their coverage range and size in properties instead of typing hex manually.
- `escape_rule`: escaping shifts byte positions - select `On the wire` stage for byte rules on wire positions.
- `scope`: switch `Where to edit` to `This command` for scope-restricted structural edits.
- `reset_insert`: a newly added block has no inherited version (`A newly added block has no inherited version. Use "Remove block" to delete it.`) - use `Remove block`.
- `to_raw`: only a field or address with computed bytes can convert to raw bytes (not a constant or `code` slot).

Frame layout (JSON)... and Response layout... let you inspect and edit the full block arrays and `response` object directly. JSON and strip edits share one undo history: `Edit` -> `Undo` (`Ctrl+Z`, also standard `Alt+Backspace` from Qt `StandardKey.Undo` on Linux) and `Redo` (`Ctrl+Y`, `Ctrl+Shift+Z`, `Alt+Shift+Backspace`) undo and redo block, size, property, insert, remove, and move operations. Switching session tabs switches the active `QUndoGroup` stack to that session's stack, so `Ctrl+Z` never undoes an edit in a neighbouring session.

### 4.7 Frame reception and response matching

<a id="sec-response-match"></a>
Reception has two levels: first `receive` cuts the incoming byte stream into candidate frames (`Receive framing...`), then `response.match` matches a cut frame against the command's expected response and decodes fields via `response.layout.blocks` or `response.variants`.

Receive framing object (`Receive` model) keys in `defaults.receive` (or overridden via `overrides.settings.receive`): `mode` (one of seven values), `max_frame`, `sync`, `terminator`, `start`, `size`, `offset`, `byte_order`, `encoding` (wire encoding `binary`, `decimal`, `hex_upper`, `hex_lower` - not the text codec!), `width`, `adjust`, `gap_ms`, `pattern`, `timeout_ms`.

| `mode` | Required / key parameters | How the stream is cut |
| --- | --- | --- |
| `none` (default mode) | `max_frame` (default `65536` bytes, range `1..65536`) | No delimiter: stream is grouped by read-idle boundaries (idle chunk grouping), and on message-boundary transports (such as UDP datagrams) message boundaries are preserved. Each resulting chunk is shown as a data chunk (`Chunk` / `{kind}, {n} B`) for the log. |
| `idle` | `gap_ms` (positive silence time in ms) | Frame ends after a gap in the stream of at least `gap_ms` ms with no new bytes. |
| `terminator` | `terminator` (non-empty delimiter bytes in HEX) | Stream is split on the included delimiter: `terminator` bytes ARE part of the completed frame and visible to `const`/response blocks. |
| `start_end` | `start` (non-empty start bytes) and `terminator` (non-empty end delimiter) | Frame begins with `start` and ends at the first `terminator`; start and end bytes belong to the frame. Garbage before `start` is discarded while searching for start. |
| `fixed` | `size` (positive logical frame byte count, at most `max_frame`) | Incremental logical framing of exactly `size` LOGICAL bytes after unescaping (W16 algorithm below). One network packet may hold several frames - leftover bytes stay buffered for the next frame; socket read boundaries never terminate a frame. |
| `length` | `offset` (integer `>= 0`, logical index of length field in frame from `0`), `size` (1, 2, or 4 field bytes), `byte_order`, `encoding` (`wire` codes: `binary` default, `decimal`, `hex_upper`, `hex_lower`; for text encodings `width` character count is required), and `adjust` (signed integer, default `0`) | Waits for the length field in the logical buffer (even if the field itself is split across an escape pair!), reads its value in the given encoding, and computes total logical frame size as `total = decoded_value + adjust`. Target size must be positive, cover the length field itself, and stay within `max_frame`. |
| `regex` | `pattern` (non-empty restricted regex string) and `timeout_ms` (positive search budget in ms) | Finds frame completion with a restricted regex engine (no catastrophic backtracking/ReDoS: on exceeding `timeout_ms` search stops with a regex timeout error). Zero-length matches are forbidden at validation. |

Optional key `sync` (non-empty preamble bytes) specifies a response preamble that differs from the transmit prefix (e.g. a half-duplex device replying with a different sync byte). `max_frame` (`1..65536`) bounds both logical size after unescaping and received wire byte count including prefix and suffix.

Escaping and cutting boundary (W16). For modes `none`, `idle`, `terminator`, `start_end`, and `regex`, the program first locates the frame boundary in the WIRE stream and then unescapes inside `range`. For `fixed` and `length` a stricter incremental algorithm is used because `size` and `offset` are defined in LOGICAL bytes (after unstuffing), not wire bytes:

1. Parsing runs from logical offset `0` (including frame prefix). Bytes outside escaping `range` pass through unchanged. Inside `range`, an `escape` byte waits for the next substitution byte; pair `escape X` yields EXACTLY ONE logical byte (`X ^ xor` for XOR schemes or the single byte per preset table), while an incomplete lone `escape` stays waiting for the next read and is never emitted as a data byte.
2. Unescaping happens strictly once. A length field is read only when exactly the required number of logical bytes (`size` or `width` characters) has accumulated in the logical buffer - even if another network packet arrived in between. Target logical size is then computed.
3. `adjust` for `length` reflects the difference between what the device stores in its length field and the full frame size. Example: length field sits at the start and counts only 2 payload bytes after itself, while the whole frame has 1 command byte + 1 length byte + 2 data bytes + 1 checksum byte = 5 logical bytes; the field stores `2`, so to reach total `5` use `offset: 0, size: 1, adjust: 3` (accounting also for checksum and any other bytes outside the count). For a field that counts the entire frame including itself, `adjust` is `0`. Tune `adjust` by testing one known frame in preview and verifying a second frame.
4. Framing completes strictly on collecting the exact logical size with no dangling escape byte. The next wire byte stays untouched for the next frame even if it arrived in the same `recv()`. Both wire and logical limits are checked BEFORE appending to the buffer, so a garbage flood cannot grow memory beyond `max_frame`. On an invalid substitution, impossible size, limit breach, or timeout with an incomplete frame, the incremental parser records a receive error count, discards the partial fragment, resets escape-pair state, and resynchronizes on subsequent bytes.

Verified W16 vector: `escape = 0x7D`, `set = {0x7E, 0x7D}` (bytes `7E 7D`), `xor = 0x20`, range = whole frame. Logical frame `02 7E` travels on wire as `02 7D 5E`. With `fixed` `size = 2`, feed the channel in two reads: `02 7D` then `5E`. After the first read NO frame is emitted (one logical byte `02` plus an unclosed pair `7D`); after the second, exactly one logical frame `02 7E` is produced from two wire fragments, preserving the original wire bytes for the log. All 32 packet-boundary splits of this sequence give the same result - a good property to test in a custom simulator harness.

Integrity check before matching. A cut frame is unescaped (for wire-delimited modes after cutting; for `fixed`/`length` incrementally along the way), checked for declared length, `const`/`field` constants (`value`), and checksum over the unescaped and representation-decoded buffer. Decode failures are shown with `Rejected frame: {reason}` (`exchange.decoded.summary_problem`) and keys:

- `receive.error.length` - wrong received frame length;
- `receive.error.checksum` - received frame checksum mismatch (`The received frame checksum is incorrect.` concept; exact EN text in dictionary);
- `receive.error.constant` - a constant byte in the received frame has an unexpected value;
- `receive.error.escape` - invalid escape sequence in the received frame;
- `receive.error.limit` - received frame exceeds the allowed maximum size;
- `receive.error.incomplete` - frame received incompletely (cut short before complete layout).

A frame with such an error stays in the exchange log marked with its problem and increments error counters (`Checksum errors: {n}`), but NEVER satisfies a command transaction's response wait, a `wait_frame` step, or link supervision.

`response.match` (`Match` schema with `oneOf`) has exactly five modes (schema `oneOf` requires fields of the chosen mode only; extra fields from another mode are a validation error):

| `mode` | Schema keys | Match condition on a valid received frame |
| --- | --- | --- |
| `echo` | only `mode` (`"echo"`) | Frame starts with the sent command's code (`code`, in `command_code` of response plan) respecting effective response layout/representation. Most common for command-echo protocols (our `demo_meter` and the photometer example). |
| `fixed` | `mode`, `offset` (integer `>= 0`), `bytes` (non-empty reference HEX string) | Starting at `offset` of the frame (offset counted from start of working frame buffer after preamble when `sync` is set - check against actual leading response bytes in the log), bytes are exactly `bytes`. Good for instruments replying with a fixed ACK signature such as `85` regardless of command code. |
| `param` | `mode`, `offset` (`>= 0`), `param` (ID of command parameter) | At offset `offset` the frame carries the encoded value of the specified parameter of THIS request (taken from actual send arguments and encoded by its codec and byte order). Ideal when a reply echoes a register number or sub-module address. |
| `regex` | `mode`, `pattern` (non-empty restricted regex), `timeout_ms` (integer ms up to `MAX_TIMEOUT_MS`) | Compiled by restricted engine with `timeout_ms`; per-match budget `budget_s` in the response plan is capped at `min(timeout_ms, 100) / 1000` seconds - at most `100` ms per match attempt so a complex regex cannot stall stream processing. For variable-structure text responses where `echo`/`fixed`/`param` do not fit. |
| `next` | only `mode` (`"next"`) | Next valid received frame queued for this request without signature comparison (for protocols with varying response codes, outgoing commands ONLY: forbidden by validation for `direction: "unsolicited"`). |

Bad `match` settings produce `receive.error.match` (check response matching mode, code, offset, expected bytes, or parameter). A valid frame that does not match the current command's expected response is NOT discarded from the log: it remains in `Exchange` as unsolicited/unmatched traffic, available to `wait_frame` steps and unsolicited message definitions. Late-reply protection (`A73`): if a transaction is cancelled by timeout or stop, the old request's matcher and network buffer are retained until its original deadline so a late answer to an old command is not accepted as the answer to the next send on that session. A next command on the session does not start on top of an unfinished open transaction on the same handle (FIFO non-overlap rule).

Decoding response fields (`response.layout.blocks` and `response.variants`). The decoder walks layout blocks with a moving position cursor:

- by default each block is read at the current cursor and advances it by its decoded width;
- optional `offset` (integer `>= 0` on a response field block) sets an explicit start offset relative to the start of the parsed frame body instead of advancing sequentially;
- optional `after_marker` (non-empty HEX byte string) finds that marker in the frame and reads the field immediately after it. If marker is missing, decoding fails with marker-not-found (`receive.error.marker`);
- only the final consecutive run of blocks at the end of a layout may have `optional: true` (`Only trailing response blocks can be optional.` - `frame.error.optional`). If the frame is shorter because trailing optional fields are absent, it decodes cleanly as a shorter result; truncation in the middle of a present field is always an error (`receive.error.field`), never half a value. A trailing `bits` slot can be omitted entirely under optional-block rules when its optional bit fields are unset;
- a text field on receive can use `token` (0-based integer token index in frame text split by `response.separator`, default `","`) and `text_parse` (`int` or `float`). Decimal separator for `float` is ALWAYS `.` (decimal comma is rejected as invalid token). Missing token or undecodable bytes give token/decoding error (`receive.error.token`);
- an integer `table` field's value is checked for membership in the table values; if `value` (or `const` block) is set, received value must equal that constant; if a response field has `param` (request parameter ID), the program ALSO compares the value read in the response to the actual request parameter value passed (`self.params[b.param]`) - mismatch of an echoed parameter gives constant error `receive.error.constant`. `error_codes` on `response` (table ID of device error codes, alongside `match`, `layout`, `variants`, `separator`) names the table used to interpret device error codes;
- numeric published value formula: after reading raw number `raw_value`, `published = raw_value * scale + offset_value` with `scale` default `1` and offset default `0`. Example: raw `i16` `0x00FD` = `253` with `scale: 0.1` and `unit: "C"` publishes float `25.3` in `C` (verified with the real decoder). Alongside `published`, decode results keep the raw byte slice `raw` and positions `start`/`end` so the detail pane can highlight which bytes produced each field. Non-finite arithmetic results (`inf`/`NaN`) are rejected rather than published.

Conditional response variants (`response.variants`): instead of one `layout.blocks` array you can supply `variants` (items `{id, when, layout}`, where `when` is a safe boolean expression over already-read field values and parameters). For each received frame candidate conditions `when` are evaluated: EXACTLY ONE variant must match. Zero matches yields variant mismatch (`receive.error.variant`); more than one match stops decoding with ambiguity error `Ambiguous response layout` (`receive.error.ambiguous` = two or more response descriptions fit this frame). Write mutually exclusive and collectively exhaustive `when` conditions over realistic status ranges (e.g. `status == 0` and `status != 0`, or `status == 0`, `status == 1`, `status >= 2`), referencing fields read earlier in the layout.

### 4.8 Channel variants, value tables, and channel hints

<a id="sec-variants-channels"></a>
Channel variants `variants`. Root array `variants` lets one protocol share commands across different physical connections of one instrument (for example the same command set over `serial` in binary and over `tcp_client` in ASCII hex or with a different envelope). Each element (`Variant`) has `id` (unique variant ID), `kinds` (non-empty list of channel-kind strings from `serial`, `tcp_client`, `tcp_server`, `udp`, `ethernet`, `usb`, `hid` - without duplicates), and `overrides` (`Overrides` for request; for response use `overrides.response_layout` inside the same `overrides` object).

Hard selection rules (`P4` and `_select` in resolver):

- `kinds` sets of different variants in one protocol must be PAIRWISE DISJOINT. Listing one channel kind in two variants is a document error (`frame.error.variant`).
- On a real send to an open channel of a given `ChannelKind`, EXACTLY ONE matching variant is searched. If no variant contains this channel kind (or more than one matches), sending does NOT fall back to base protocol - it is blocked with `frame.error.variant`. This prevents an engineer who thinks they are sending a COM-port frame from silently sending a base template into another interface.
- If `variants` array is absent from the file, base protocol layout is used directly for any channel.
- You can open a file and inspect structure without connecting: pick a variant explicitly in `Select variant` on the `Frame` panel for offline preview. With explicit `variant` the resolver resolves that variant directly (passing both `channel` and conflicting `variant` at once is rejected). Changing channel/variant recomputes preview and receive framing together in one resolve so request and response never come from different variants.

Inside a variant's `overrides` are available `settings` (deep merge of timings, receive, escaping, `byte_order`, `encoding`), `layout` (request patch `set`/`insert`/`remove`/`move`), `response_layout` (response patch), and `rules`/`disable_rules`. Changing a session's channel recomputes layout without mutating the shared base command in the file.

Value tables `tables` (`Value tables...` / `editor.tables`). Array of `Table` objects: `id`, `name`, and non-empty `entries` list of `{id, name, value, description?}` items, where `value` is an integer or string (typed table value). Tables hold status enums, error codes, register addresses, and string codes. Entry IDs and entry values must not duplicate within one table; a field, `bits` subfield, or parameter references a table by `table` key.

Channel hints `channels` and creating a profile from a protocol (`Channel settings...` and `Create connection profile...`). Root array `channels` (button `Channel settings...` / `editor.channels`, schema `ChannelHint`) stores channel-opening parameters recommended by the protocol author: entries `{id, kind, settings}` where `kind` is one of the channel kinds and `settings` are validated against W11 channel settings for that `kind`. These are only hints for creating a user's connection profile: they contain no passwords or secrets, do NOT auto-select a network device by address, and never open a port when the protocol file is read.

When a protocol has at least one `channels` entry, the root properties panel shows active button `Create connection profile...` (`editor.profile`):

1. If the hint belongs to a channel kind with physical devices (USB or serial), the program looks for a connected device of that kind with a unique stable identifier. If no unique device is found right now, dialog `Choose a device for the profile ({kind})` explains to select `{kind}` on the connection panel, refresh the list, and retry. If a previously selected device changed or disappeared before profile creation, a message asks to refresh the device list and try again.
2. From the hint and selected device data a `ChannelDraft` is built and saved as a named connection profile into `profiles/` (`profile_created` signal refreshes profile lists). Creating the profile does NOT open the device or send any command.

`link` and `keepalive` protocol policies - honest status. Root buttons `Link monitoring...` (`editor.link`) and `Keep-alive...` (`editor.keepalive`) let you edit JSON objects:

- `link` (`Link` schema): required `timeout_ms` (positive integer ms) and optional `message` (ID of incoming message/command by which link liveness is judged). By W13 specification contract, such a policy should maintain a monotonic deadline refreshed only by valid incoming frames of `message` (or any valid frames if omitted), emitting one link-loss event per outage and one recovery event on valid input, with no automatic command sending and no forced socket close;
- `keepalive` (`Keepalive` schema - application polling, distinct from OS socket TCP keep-alive): required `period_ms` and `command` (ID of request command), optional `params` (literal values) and `params_expr` (parameter expressions; ID sets of `params` and `params_expr` must be disjoint). By contract polling goes through the common FIFO and normal encoder with at most one outstanding keepalive request and missed ticks skipped without catch-up bursts, and arming must be explicit per user action on the current connection or confirmed on run start (`P3`: opening or previewing a file never turns on a sender).

Practical limitation verified in the current source: the resolver's `Protocol` data model and `ChannelSession` in `packages/engine/src/protobench_engine/session.py` currently do not include a running scheduler that executes protocol-file `link`/`keepalive` policies (the format codec accepts and round-trips these keys, and the buttons edit and save their JSON, but there is no periodic sender loop wired in the channel worker). Therefore DO NOT rely on a protocol file's `link` or `keepalive` section as an active heartbeat in this version. For real periodic polling that executes today, use:

- an experiment monitor (`Monitor` with `period_ms` on drift-free `PeriodGrid`, executed by `ProgramRunner` during a run - Section 6.5);
- terminal repeat sending (`Repeat every` with period and count) while the session stays open;
- a `Loop` program step with `period_ms` and send steps inside a program with logic and cleanup.

For network-level link supervision use TCP socket `Keep-alive` (`Keep-alive` checkbox in `TCP socket and timeouts`, which really configures the OS socket), and for non-response supervision use normal transaction timeouts/retries with `FaultPolicy` and monitors.

### 4.9 JSON, YAML, INI, and unknown fields

<a id="sec-interchange"></a>
Format v1 is designed so ONE document tree is stored losslessly in three file formats. We verified on the sample protocol in Section 11.2 that canonical sha256 document digest after reading JSON, after encoding to YAML and reading back, and after encoding to INI and reading back are byte-for-byte identical (the same 64-hex `digest`).

Shared read limits applied BEFORE building unbounded Python objects:

- maximum file size on read is `16` MiB (`16777216` bytes); on export the encoder likewise checks that serialized output fits the read budget before atomic replacement;
- file encoding must be strict UTF-8 (broken UTF-8 fails `formats.syntax`; canonical JSON files have no BOM); maximum tree nesting is `64` levels (root = level 1), maximum node count `1000000`, maximum single string or key length in UTF-8 `1` MiB; parse/traversal budgets guard against parser bombs;
- tree values are only Unicode strings without lone surrogates, booleans `true`/`false`, integers from `-9223372036854775808` up to `18446744073709551615` (`2^64 - 1` for unsigned 64-bit values in format tree schema - expression arithmetic `Limits` uses its own signed range, see 6.4), finite IEEE-754 binary64 floats, objects, and arrays. `null` is FORBIDDEN in protocol/experiment trees and extensions, infinity and `NaN` are rejected, strings are not coerced to numbers silently, and `True` never counts as integer `1`;
- missing keys inherit schema defaults; explicit `false`, `0`, `""` (empty byte string where zero bytes are allowed), `[]`, and `{}` are preserved as distinct values rather than collapsed to absent.

JSON format. Parsed with strict pre-checks before building dicts: duplicate pair names in one object at any depth (even differing only in `\uXXXX` escape spelling) are rejected as `formats.duplicate`; comments, trailing commas, and single quotes are forbidden; `NaN`/`Infinity` are rejected by constant hooks. Canonical serialization for digest computation is compact UTF-8 JSON with no indentation or inter-token whitespace and no trailing `\n`, where known fields come first in descriptor declaration order (`format`, `format_version`, `app` first), followed by unknown `x-`/extension keys sorted by Unicode code points; map keys and opaque object keys are sorted, while array element order is always preserved. Strings use `ensure_ascii=False`, floats use Python representation with decimal point `.` and keep float type (`1.0` never collapses to integer `1`). On save from the editor, canonical sha256 of the whole tree (including `app.version` header and all `x-` extensions) is recomputed in lowercase hex.

YAML format. Restricted safe parser under AD 5.4: anchors `&anchor`, aliases `*alias`, merge keys `<<`, `!!python/...` tags and all non-standard tags, and duplicate keys are forbidden. Every mapping key must be a string. Ambiguous-looking strings and keys such as `"no"`, `"n"`, `"016"`, or `"0x16"` are quoted on output so a YAML parser on the other side does not turn `"no"` into boolean `false` or `"016"` into integer 16. Floats with exponent notation are printed with a decimal point. Schema `$ref` URLs are never fetched over the network - schemas are local files (`packages/ui/src/protobench_ui/resources/schemas/protocol-v1.json`, `device-v1.json`, etc.). YAML error positions come from real parser line marks.

INI format (for protocol exchange files, NOT for `QSettings` settings files). A protocol `.ini` has its own strict rules and never passes through Qt settings parsing (nor vice versa):

- parsed with `ConfigParser(interpolation=None, strict=True, empty_lines_in_values=False)` and `optionxform = str` (key/path case preserved); assignment separator only `=`; no multiline value continuations, no `[DEFAULT]` section or inheritance, no inline trailing comments; whole-line comments (`;` or `#` at start) and blank lines are tolerated on input only and never enter the model;
- every key value is written on one physical line as a JSON literal (strings double-quoted `"protobench.protocol"`, numbers `1`, booleans `true`/`false`), with `{}` / `[]` representation for empty containers; nested non-record objects use dotted keys (`receive.mode = "fixed"`), an empty nested object is `key = {}`;
- section `[file]` holds file header (`format`, `format_version`, `app.version` dotted key), root scalars, and flat extensions; then root record sections `[protocol]` and `[defaults]` follow; each named list-record item gets a section path ending with its `id`, without repeating `id` inside that section. Real fragment from `codec.encode(doc, "ini")` for a `demo_meter` variant:

```ini
[file]
format = "protobench.protocol"
format_version = 1
app.version = "0.1.0.0"

[protocol]
id = "demo_meter"
name = "Demo Bench Meter"
version = "1.0.0"
description = "Synthetic bench meter protocol for manual examples"
byte_order = "big"
encoding = "ascii"

[defaults]
receive.mode = "fixed"
receive.size = 4
timing.response_timeout_ms = 300
timing.retries = 1

[defaults.layout.blocks.sync]
kind = "const"
bytes = "AA"

[commands.read_temp]
name = "Read temperature"
code = "04"
example.channel = 2
response.match.mode = "echo"

[commands.read_temp.params.channel]
type = "u8"
default = 1
min = 1
max = 16

[commands.read_temp.response.layout.blocks.temp]
kind = "field"
type = "i16"
scale = 0.1
unit = "C"
```

List-item path segments map to record descriptors (`Block`, `Parameter`, etc.), so discriminated `kind` is found independently of key order inside a section. A repeated section path, duplicate key, mixing scalar `commands = []` with `[commands.X]` sections, or missing required `id` in a section is rejected as a form conflict (`formats.duplicate`/`formats.key`). Every leaf is written exactly once. Round-trip equivalence compares values and types, not whitespace, object key order, or comments.

Error positions and import report. Every finding (`Finding`/`Issue`) carries severity (`error` or `warning`), translation key and arguments, source path, logical tree path like `commands[read_temp].payload[chan_field].type`, and line number when available (`line` from YAML marks, INI line counter, or JSON positional index). UI prints `Line {line} · {path} · {message}` (`editor.position`); syntax errors with approximate position attach to the nearest known parent path. Text is rendered with `Qt.TextFormat.PlainText` (no HTML interpretation of `<` and `>` from a file). `Issues ({n})` lists all current draft findings, and the offending field is highlighted in properties.

Format version migrations. Files are versioned by integer `format_version` (current version `1`). If an older registered `format_version` is found, the reader runs registered pure tree-conversion steps one by one in memory (no network, no disk writes) and records report `Converted file format from version {previous} to {current}.` (`formats.migrated`). Unknown migration path or unsupported schema migration gives `formats.migration`. If `format_version` is greater than `1`, reading is refused with a message naming format version and writer `app.version` (`formats.future`). Opening or migrating NEVER overwrites the source file by itself: disk changes only on explicit save, which backs up the pre-migration version first.

Unknown keys, `x-` prefix, and rule `Q-UNKNOWN`/`A27`:

- At EVERY nesting level (root, `protocol`, blocks inside `layout.blocks`, parameters, operations, list rows) any field name not in that object's descriptors is preserved as an extension (`extras`) on its parent object. It is NOT nested inside a wrapper key named `extras` - on disk export it is written back alongside known fields at its original place in the hierarchy.
- Key grammar: known schema fields match `^[a-z][a-z0-9_]*$`; unknown extensions match `^[A-Za-z_][A-Za-z0-9_-]*$` (recommended style is `x-...` such as `x-vendor-note`, though general extension identifiers like `x_retry` are allowed). Matching is case-sensitive. A key with dots, spaces, parentheses, or Cyrillic letters in an unknown extension name is rejected (`Invalid field name or section path.` - `formats.key`); duplicate names or collision with a migration-created name fail `formats.duplicate`. Keys inside parameter maps (`send.params`, `params_expr`) are declared parameter IDs and validated more strictly.
- An unknown extension value may be any valid v1 tree value (numbers, strings without `null`, lists, nested objects) under the same depth and size budgets, including unknown lists of objects kept as opaque JSON subtrees. Presence of an extension NEVER changes frame build/parse behaviour - extensions never enable extra mechanisms outside schema.
- Each preserved unknown field produces a `Level.WARNING` finding with key `formats.unknown` (`Unknown field preserved. It has no effect.`) at that field's path, appearing in `Import notices · {n}`. This warning never blocks save or run. Special case: extension `x-transport` is also preserved, but gets its own warning `formats.transport` because deferred transport modes are not executed in v1.
- An unknown value for a KNOWN enum (such as `byte_order: "middle"`, unknown block `kind`, or unknown `match.mode`) is NOT an extension - it is a validation ERROR that is not preserved and blocks saving until fixed.
- Unknown extensions participate in canonical document digest (`digest`) and survive JSON <-> YAML <-> INI round-trips at any level. Practical consequence: adding your own `x-...` comment to a protocol changes its canonical `digest`, so existing programs pinned to `ProtocolRef.digest` show a digest-change warning (warning only, not a block - see 6.1). Deleting a parent object deletes its extensions too, and `Ctrl+Z` restores them together with the parent.

Example of placing a bench-development note on a block without changing wire bytes:

```json
{
  "id": "crc",
  "kind": "checksum",
  "algorithm": "CRC-8/SMBUS",
  "range": { "from": "cmd", "to": "body" },
  "x-bench-note": "Bench B, firmware 4.2 - parameter verified on mockup 2026-12-20"
}
```

On save `x-bench-note` is written back on that same `crc` block, and the import report lists its path with `Unknown field preserved. It has no effect.`

<a id="sec-simulator"></a>
## 5. Device simulator and virtual world

### 5.1 Entry points: GUI and Python API

<a id="sec-sim-entry"></a>
Four related simulator capabilities coexist, with different entry points on this master commit. Know which is which so you do not hunt for a nonexistent simulator settings tab in the main window:

1. **Built-in photometer simulator UX35 (available right in the window with one button).** `Open example: photometer simulator` on the start card starts a real local TCP server in a background thread with the W30 physical world model and loads its protocol and teaching program. After that you talk to it through the normal terminal, Exchange log, and program steps as with a real TCP instrument on `127.0.0.1` (Sections 1.3 and 5.5).
2. **Trial run of a program (`Trial run on the simulator` checkbox on `Program`).** This is NOT a network device server: it is a virtual execution of the experiment document on virtual clocks without opening a physical port (exact behaviour in Section 6.9).
3. **Declarative W20 device simulator (`protobench.device` format, command/reply state rules).** On master there is NO dedicated tab or panel in the main window for visually assembling device rules and starting a socket server from the GUI. A device is defined by a `protobench.device` file (JSON, YAML, or INI) and served from Python API modules (`domain.simulator`, `infrastructure.formats.device`, `infrastructure.formats.files`, `infrastructure.simulator_net`). Opening a device file in a file manager or the protocol editor starts nothing - it is passive JSON. A server you start with your script accepts ordinary ProtoBench windows connecting as a normal `TCP client`, `UDP`, or serial PTY channel (on Linux).
4. **Shared physical world W30 (thermostat with first-order thermal ODE and photometer with temperature-dependent absorbance, shared variables, heater and link faults).** The world core runs inside the built-in UX35 server and can be launched directly from Python (`SimulatorWorld`, `WorldDevice`, `tcp_server`/`pty_pair`, and helper rigs `WorldTcpRig`/`WorldTcpPtyRig` in `infrastructure/simulator_world_net.py`). There is no GUI panel for tuning world physical coefficients (thermal time constant, runaway drift, oscillation amplitude); those are set in the Python script that starts the server. W30 ready-made scenarios (T1-T13 and S9 from wave history) are domain/test-level scenarios, not scenario buttons in the GUI window.

Scripts below were verified by real execution and can be saved and run inside `venv312` from the repository root (or with an installed `protobench` package). They use only loopback address `127.0.0.1` or an in-memory loop and never touch physical instruments. When running a server alongside the GUI for a long session, keep the server thread alive while you work in the window.

### 5.2 The protobench.device format

<a id="sec-device-format"></a>
A device document is a separate file with format header and a reference to a protocol identifier (schema `packages/ui/src/protobench_ui/resources/schemas/device-v1.json`). Top-level keys of `Device` (`$defs`): `format`, `format_version`, `app`, `protocol`, `digest` (optional), `initial_state` (optional), `link` (optional), and `rules`.

| Top-level key | Value and validation |
| --- | --- |
| `format` and `format_version` | String `"protobench.device"` and integer `1`. Other format tags fail format/kind validation. |
| `app.version` | Version string of the program that wrote the file, e.g. `"0.1.0.0"`. |
| `protocol` | String equal to `protocol.id` of the associated protocol file (`meter` in the example below). On `bind`, device and protocol identifiers must match or binding is refused. |
| `digest` | Optional pin of `protocol.digest` (canonical protocol sha256). When set, binding requires exact protocol digest equality so a simulator does not silently run against an altered protocol revision. |
| `initial_state` | Name of initial state-machine state; defaults to `"start"`. Entered at creation and after full `device.reset()`. |
| `link` | Optional `DeviceLink` line-degradation object: keys `stall_until_ms`, `late_ms`, `chunk_size`, `gap_ms`, `up_ms`, `down_ms` (times in milliseconds, chunk size in bytes; details in 5.4). |
| `rules` | List of reply rules (`DeviceRule` objects, at most `4096` rules per device). |

Protocol and device files are read through the same `Files(codec, writer_version)` file port with codecs `Codec(lazy.load)` and `DeviceCodec(lazy.load)`. Both support JSON, YAML, and INI under shared format v1 rules (strict types, size/depth budgets, no duplicate keys and no `null`, `x-` extension preservation with warnings in `document.issues`). Rule `id` values in `rules` must be unique; duplicate IDs and invalid value assignments are rejected by the codec. Fields outside `DeviceRule` schema are preserved as extensions and do not change behaviour.

`devices.bind(device_doc, protocol_stored, channel_kind)` binds a device to a specific transport kind (pass the matching `ChannelKind`: `ChannelKind.TCP_CLIENT` for `tcp_server`, `ChannelKind.UDP` for `udp_server`, or `ChannelKind.SERIAL` for `pty_pair`/loopback). Binding checks:

- equality of `protocol.id` and (if present) `digest`;
- that each applicable command's response layout is supported by the reply builder, and all rule fields and parameters exist in that command with correct types;
- if the protocol declares `variants`, exactly ONE channel variant must apply to the given `ChannelKind` - frame layout and escaping are taken from that channel variant, so the `ChannelKind` passed to `bind` must match the real server transport.

The bound object (`meter` below) exposes:

- `meter.device` - bound model device to pass to a server factory;
- `meter.faults` - initial link `Faults` built from document `link`;
- `meter.loopback(clock)` - synchronous in-memory loop link on virtual `Scheduler` clocks for unit tests without sockets or ports (never opens a physical port).

Save these two small synthetic files (from standard `SIMULATOR.md` documentation, verified unchanged). Save as `meter.json`:

```json
{
  "format": "protobench.protocol",
  "format_version": 1,
  "app": { "version": "1.0.0.0" },
  "protocol": { "id": "meter", "name": "Meter" },
  "defaults": { "layout": { "blocks": [ { "id": "cmd", "kind": "code" } ] } },
  "commands": [
    {
      "id": "read",
      "name": "Read",
      "code": "51",
      "response": {
        "match": { "mode": "echo" },
        "layout": {
          "blocks": [
            { "id": "cmd", "kind": "code" },
            { "id": "reading", "kind": "field", "type": "u8" },
            {
              "id": "check",
              "kind": "checksum",
              "algorithm": "XOR",
              "range": { "from": "cmd", "to": "reading" }
            }
          ]
        }
      }
    }
  ]
}
```

And `device.json` beside it:

```json
{
  "format": "protobench.device",
  "format_version": 1,
  "app": { "version": "0.1.0.0" },
  "protocol": "meter",
  "rules": [
    { "id": "cold", "command": "read", "values": { "reading": 42 }, "delay_ms": 5 },
    { "id": "warm", "command": "read", "after_ms": 1000, "values": { "reading": 43 } }
  ]
}
```

Manual XOR arithmetic check: command code `0x51` plus `reading` `42` (`0x2A`) gives XOR checksum `0x51 ^ 0x2A = 0x7B`, so the cold reply is 3 bytes `51 2A 7B`. For `reading` = `43` (`0x2B`) the XOR sum is `0x51 ^ 0x2B = 0x7A`, so the warm reply is `51 2B 7A`.

Below is a verified run of this device as a local TCP server on `127.0.0.1` in a background thread. We ran it and observed `51 2A 7B` before the 1000 ms threshold and `51 2B 7A` after 1000 ms in the same state. To connect the ProtoBench GUI, keep the script running (e.g. `thread.join()` or `time.sleep` loop until `KeyboardInterrupt`) and point a `TCP client` in the window to `127.0.0.1:<printed port>`.

```python
import threading
from pathlib import Path

from protobench import lazy
from protobench.domain.devices import ChannelKind
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.infrastructure.formats.files import Files
from protobench.infrastructure.simulator_net import tcp_server

devices = DeviceCodec(lazy.load)
protocol = Files(Codec(lazy.load), "0.1.0.0").read(Path("meter.json"))
device_doc = Files(devices, "0.1.0.0").read(Path("device.json"))
bound = devices.bind(device_doc, protocol, ChannelKind.TCP_CLIENT)

stop = threading.Event()
with tcp_server(bound.device, faults=bound.faults, host="127.0.0.1") as server:
    def pump() -> None:
        while not stop.is_set():
            try:
                server.poll(0.01)
            except ConnectionError:
                # The client closed this TCP connection; the server waits for the next one.
                stop.wait(0.05)

    thread = threading.Thread(target=pump, name="sim-pump", daemon=True)
    thread.start()
    print(f"SIM READY 127.0.0.1:{server.port}", flush=True)
    try:
        thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        thread.join(timeout=2.0)
```

`server.port` is the actual OS-assigned listening port on `127.0.0.1`. Catching `ConnectionError` in the pump loop matters when a client (including the ProtoBench window) closes or reconnects TCP: otherwise a `peer closed` exception escaping `poll` would kill your pump thread.

Loopback-only guarantee of network simulator factories: `tcp_server` and `udp_server` accept `host` ONLY equal to the literal string `"127.0.0.1"`; any other `host` raises `ValueError("simulator requires literal IPv4 loopback")`. A device simulator started by this API cannot bind to a public or LAN interface.

### 5.3 State machine rules and replies

<a id="sec-device-rules"></a>
A `DeviceRule` object (`$defs.DeviceRule`) has keys `id`, `command`, `params`, `address`, `state`, `after_ms`, `next_state`, `values`, `values_expr`, `delay_ms`, `fault`, `garbage`, and `count`.

| Rule field | Required and meaning |
| --- | --- |
| `id` | Unique rule identifier within `rules`. |
| `command` | Command ID in the bound protocol whose reply this rule models. |
| `params` | Optional map of request parameter values by ID (including byte values as uppercase space-separated HEX strings such as `"02 1C"` for byte parameters). From `command` and `params` the builder pre-generates the EXACT request byte template: a device recognizes an incoming request by matching against this template. For a parameterized command, add a separate rule for each parameter combination the simulator must distinguish; requests with other combinations stay unanswered (silence -> client timeout). For stream servers (TCP and PTY), templates of different rules in one rule set must not have one template be a substring of another - such sets are rejected when building the stream matcher so the start of one request cannot be confused with another complete request. |
| `address` | Optional session/slave address (substituted into the frame address block when generating the request template if protocol uses `address`/`source: "session"`). |
| `state` | Optional state name. If omitted, rule applies in the INITIAL state (`initial_state`, default `"start"`). If present, applies only while current device state equals this name. |
| `after_ms` | Optional threshold of AGE OF CURRENT STATE in ms (default `0`). Among all rules matching current state and request template, the winner is the rule with the LARGEST `after_ms` already reached since entering the current state. Two rules tied on both selection and `after_ms` threshold are rejected at build time as an ambiguous tie (`ties are rejected`). |
| `next_state` | Optional next state name. When a rule fires, the device moves to `next_state` and RESETS state-age timer to `0` relative to transition time - even if `next_state` equals the previous state name (a self-transition resets state age!). |
| `values` | Map `output response field ID or bit-field ID -> concrete value`. Byte-field values are written as uppercase space-separated HEX strings. |
| `values_expr` | Map `field ID -> expression string` in the safe restricted expression language. Each response field may have its source either in `values` or in `values_expr` - listing the same field in both is forbidden (duplicate assignment rejected by codec). |
| `delay_ms` | Optional extra reply delay after request arrival in ms (default `0`). Replies to different rules preserve request order (FIFO): queued requests never reorder their responses relative to one another. |

How `values` and `values_expr` work at reply build (important W20 model property):

- Field values are computed and assigned ONCE when building the bound rule's reply template, NOT re-evaluated live on every poll. For `values_expr` expressions, request time is taken as `0` and reply moment inside evaluation as the rule's `after_ms` threshold. There is no free-running auto-increment counter inside a W20 device (stateful expressions are bounded by expression language restrictions). For a value that changes continuously over time (e.g. warming temperature), use rules with `after_ms` thresholds (stepwise state-age changes) or the W30 physical ODE world.
- Values may target response fields and bit fields not occupied by constants/code; request parameters are also available inside expressions. A field left unassigned in both `values` and `values_expr` must be an optional trailing response field and part of the contiguous trailing run of unassigned `optional` fields: several trailing optional fields may be omitted together and the reply is sent shorter. Leaving a gap in the middle (an unassigned field before an assigned later field) or omitting a non-optional field rejects rule binding. An optional `bits` block can be omitted whole when all its subfields are unset - matching ProtoBench's response decoder optional-tail rule.
- After substituting values into response structure, the builder applies channel response layout of the variant: inserts code blocks and constants, packs bit fields, computes length and checksum blocks, and ONLY THEN applies frame escaping. On receive ProtoBench first validates a normal response with the standard decoder (framing, length, checksum, constants); injected faults apply to the already-validated frame except special `fault` kinds that intentionally replace or corrupt the frame (5.4).

Link disconnects and reset: a channel break (closing the socket connection) clears accumulated partial input bytes and the queue of not-yet-sent replies, but CURRENT STATE and its AGE survive reconnecting a new client to the same server object. Full model reset is `bound.device.reset()`: clears reply queue and partial input, resets entry time into `initial_state` (state age `0` again) at the current instant, and discards undelivered tail of a partial write. Shared scheduler clocks and link-fault schedules keep running across `reset()`, and bytes already handed to the OS socket buffer may still arrive at the client - a frame already on the wire cannot be recalled.

### 5.4 Fault injection and transport factories

<a id="sec-sim-faults"></a>
In a reply rule, `fault` takes one of four enum strings (for a normal reply OMIT the `fault` key entirely - `null` is forbidden in JSON). Extra rule fields `garbage` and `count` supply parameters:

| `fault` value | What happens to the reply and required extra fields |
| --- | --- |
| `silence` | Models device silence: normal reply is completely suppressed (not queued). The client waits up to its response timeout and then follows its retry/error policy. Ideal for testing `Timeout`, retry budgets, and transition to `Hold`. |
| `garbage` | Normal reply is replaced ENTIRELY by arbitrary bytes from required non-empty `garbage` (HEX byte string, e.g. `"FF 00 A5"`). ProtoBench receive framing will either report length/constant/checksum failure or, if `receive.mode` = `none`, display raw uninterpreted garbage without command correlation. |
| `wrong_checksum` | Corrupts the FIRST checksum block in the response structure BEFORE escaping (changes its value, then re-encodes and re-escapes the frame). This honestly tests CRC robustness: frame envelope and length can be perfect, but the receive decoder must reject the frame (received checksum mismatch key `receive.error.checksum`) and NOT count it as a valid command reply (checksum error counter and/or response timeout follows). Use only on commands whose response layout has a `checksum` block. |
| `flood` | Instead of one reply, queues a burst of `count` identical frames. `count` must be an integer from `2` to `256`. Before queueing copies, remaining output-queue capacity (up to `4096` frames or `1` MiB total) is checked: if the burst does not fit in remaining capacity, the rule refuses the ENTIRE burst before adding any copies - never a half-queued partial flood. |

Besides per-reply faults there are LINK degradations. Specify them in the device JSON `link` section (`bind` builds `meter.faults` for you) OR construct `protobench.domain.simulator.Faults` in Python and pass `faults=...` to a server factory. Be careful with units in the two places:

| Meaning | JSON `link` key (`_ms`, milliseconds) | Python `Faults` field (`_ns`, nanoseconds) | Semantics |
| --- | --- | --- | --- |
| Initial line stall | `stall_until_ms` | `stall_until_ns` (default `0`) | Line is treated as stalled for this duration measured from first link open; requests inside this window are not answered normally. |
| Extra constant delay | `late_ms` | `late_ns` (default `0`) | Constant additional delay added to delivery of every reply. |
| Trickling chunk size | `chunk_size` | `chunk_size` (default `1048576` bytes = 1 MiB in `Faults`) | Maximum piece size when delivering a long reply in trickled chunks. For UDP, `chunk_size` smaller than reply size deliberately turns delivery into separate datagrams (fragmentation-fault model). |
| Gap between chunks | `gap_ms` | `gap_ns` (default `0`) | Pause between sending adjacent pieces of one split reply. |
| Periodic link flaps | `up_ms` and `down_ms` (pair) | `up_ns` and `down_ns` (pair, both default `0`) | Repeating availability cycles: how long link is `up` and how long `down`. Both must be given together (`bool(up) == bool(down)` in `__post_init__`); giving only one is rejected. A zero pair disables flapping. All durations must be non-negative integers. |

Local server factories in `protobench.infrastructure.simulator_net` (all context managers closing sockets/fds and threads on exiting `with`):

1. TCP server: `tcp_server(device, *, faults=..., host="127.0.0.1")` -> context manager `Server` with `server.port`. Stream-oriented: matches incoming byte stream against pre-built request templates, skipping foreign noise between them (can find a complete request among garbage), but requires no request template to be a substring of another in the set. Needs `server.poll(timeout_s)` called repeatedly in a pump thread. ProtoBench window connects to it as a normal `TCP client` on `127.0.0.1` and `server.port` (with `ChannelKind.TCP_CLIENT` at `bind` all framings line up).
2. UDP server: `udp_server(device, *, faults=..., host="127.0.0.1")` -> context manager `Server` with `server.port`. Datagram server preserves each request's boundary. On IPv4 UDP both request template and reply must fit in `65507` bytes (checked at `bind` to UDP and again before sending - oversized templates/replies are refused before socket open). By default one reply is sent as ONE complete datagram. If `chunk_size` is explicitly set smaller than reply size, each piece is intentionally sent as a SEPARATE datagram - modelling fragmentation splits, so a receiver with `receive.mode` `none` sees several separate datagrams while strict `fixed`/`length` modes either reassemble them from stream-like buffered bytes or reject depending on transport backend. `gap_ms`/`gap_ns` sets interval between adjacent sends.
3. POSIX pseudo-terminal PTY (`pty_pair(device, *, faults=...)` - no `host` argument) for serial-port testing in Linux/macOS without hardware: opens a `pty` via `os.openpty()`, leaves non-blocking master fd to `Server`, and exposes the slave terminal path in `server.path` like `/dev/pts/N`. Use `ChannelKind.SERIAL` at `bind`. To connect the GUI, choose `Serial port` on the connection panel, select `Custom path: rfc2217://, socket://, /dev/...`, enter `server.path` (e.g. `/dev/pts/7`), and press `Connect`. The GUI opens the slave side itself through pyserial while `Server` owns the master fd (closed on context exit). PTY stream matching matches whole request templates in the byte stream, skipping noise.
4. Memory / synchronous loopback without sockets: `meter.loopback(clock)` with `clock = Scheduler()` from `protobench.domain.simulator` (methods `clock.advance_to(t_ns)`, `link.read(max_bytes, timeout_s)`, and `link.write(data, timeout_s)`). Use for automated Python tests that fast-forward virtual time by milliseconds. Verified behaviour: after writing a read request with `delay_ms` 5, `link.read(3, 0.004)` is still `None` 4 ms later, then after advancing 1 ms more returns `51 2A 7B`.

Declarative simulator resource budgets:

- up to `4096` rules per device document;
- maximum single template or reply frame size `65536` bytes;
- total size of all request templates and reply templates across rules up to `4` MiB;
- at most `131072` states in the stream-match finite-state recognizer (TCP/PTY);
- output reply queue up to `4096` frames or `1` MiB total;
- use ONE binding per link (`Use one binding per link`): never share the same `meter.device` instance between two simultaneously running network servers, or their reply queues and state machine mix between clients. For multiple independent virtual instruments, create separate `bind(...)` objects with separate server ports.

### 5.5 The shared W30 and UX35 world

<a id="sec-world-sim"></a>
The W30 world (`SimulatorWorld` in `domain/simulator/world.py`) models live coupled physical processes of two instruments on one bench: a bath thermostat and a photometer whose absorbance depends on bath temperature. World time is monotonic (supplied by an external clock port `clock` or internal monotonic wall time) and advances in integer nanoseconds via `advance_to(t_ns)`. Internal calculations are guarded by an `RLock`, so a control script can safely read and drive the world while a server thread answers device requests.

`WorldConfig` constructor fields (defaults from `world.py`, times in seconds, temperatures in degrees Celsius):

| `WorldConfig` field | Default | What it models |
| --- | --- | --- |
| `start_temp_c` | `25.0` | Initial bath temperature of the thermostat. |
| `tau_s` | `2.5` | First-order thermal time constant of bath temperature approaching setpoint (`tau_s > 0` required). |
| `thermostat_noise_c` | `0.004` | Thermostat temperature measurement noise amplitude (`>= 0`). |
| `overshoot_c` | `0.0` | Overshoot amplitude on setpoint step (at `0.0` step response has no extra overshoot). |
| `overshoot_tau_s` | `5.0` | Overshoot decay time constant (`> 0`). |
| `photometer_noise` | `0.001` | Photometer absorbance noise (`>= 0`; set to `0.0` in UX35). |
| `measurement_delay_ms` | `20` | Measurement result readiness delay in ms (reduced to `5` ms in UX35). |
| `thermostat_reply_delay_ms` | `2` | Base reply delay of thermostat commands in ms. |
| `runaway_target_c` | `96.0` | Target bath temperature of runaway heating fault started by `start_runaway`. |
| `runaway_ramp_s` | `2.0` | Characteristic duration of runaway temperature ramp (seconds, `> 0`). |
| `seed` | `42` | Seed of local pseudo-random noise generator (repeatable measurements for identical scenario and clock schedule). |

World state can be read directly from Python: properties `temp_c` (current bath temperature), `last_absorbance` (last computed absorbance), `runaway_active` and `runaway_reached_ns` (runaway flag and when target was reached), methods `read_temperature(at_ns=None)` and `read_absorbance(at_ns=None)`, and mapping `variables`. At creation `w.variables` contains three base keys (verified by running): `bath_temp_c` (current float bath temperature), `thermostat_setpoint_c` (current setpoint, default `25.0`), and `thermostat_heater_on` (whether heater is currently on). Beyond them, shared named variables are supported via `set_variable(name, value)` / `get_variable(name, default=None)` / `read_variable(name)` / `write_variable(name, value)` with typed values (numbers, booleans, strings under domain `Value` validation). Thermostat and photometer devices in one world read and write shared physical state: a setpoint command changes future bath heating, and rising bath temperature changes photometer absorbance per model `A(T)`.

Scenario injection and physical-fault methods on `SimulatorWorld`:

- `set_setpoint(target_c, at_ns=None)` - set a new temperature setpoint (returns bath temperature at application instant);
- `safe_off(at_ns=None)` - switch thermostat heating into safe off state (equivalent to thermostat's own safety cut-off);
- `start_runaway(...)` - start uncontrolled heater runaway towards `runaway_target_c` with ramp `runaway_ramp_s`;
- `set_never_settle(enabled=True, amplitude_c=0.3)` - turn on/off persistent temperature oscillation of amplitude `amplitude_c` around setpoint so a program `Settle` step can NEVER converge within its band while the fault is active. Excellent for verifying settle timeout and program `on_error` handling of stuck stabilization.

Individual `WorldDevice` also accepts `WorldDeviceFaults` (dataclass fields): `mute` (do not reply), `never_settle` and `osc_amplitude_c` (forced temperature instability on the device), `cable_pulled` (device-level cable/link break), `gone` (device vanished from bus), `drop_commands` (number of requests silently swallowed without reply), `stall_until_ns` (initial stall deadline in ns), `trickle_chunk_size` and `trickle_gap_ns` (piecewise reply trickling with gaps), `late_reply_ns` (extra reply delay in ns), and `flap_up_ns`/`flap_down_ns` (repeating device availability drops). Pass `faults=...` to the `WorldDevice` constructor or update through link methods; on a shared world TCP line transport `Faults` also apply (`update_faults(faults)` on the world link in `application/simulator_world.py`).

TCP and PTY world rigs live in `infrastructure/simulator_world_net.py`: `WorldTcpRig(scale=1.0, owner="w30-tcp")` and `WorldTcpPtyRig(world=None, config=None, scale=150.0)` with `open()`, `pump()`, and `close()`. `WorldTcpPtyRig` places thermostat and photometer on PTYs with `ScaledClock(scale)` so world physics runs in accelerated time (default `150`x faster than real, letting tens of seconds of thermal inertia be tested in fractions of a second). These rigs and scenarios T1-T13/S9 are used by W30 integration tests and Python hosts, not opened directly by the GUI window.

How the UX35 button builds this world (`PhotometerExampleServer` in `infrastructure/photometer_example_server.py`):

- `SimulatorWorld(WorldConfig(photometer_noise=0.0, measurement_delay_ms=5, thermostat_noise_c=0.0), seed=42)` - zero absorbance and thermostat noise for an ideally clean teaching curve, fixed seed `42`;
- command model `photometer_protocol()` (`w30_photometer`) and `WorldDevice(world, protocol, kind="photometer", reply_delay_ns=5_000_000, measurement_delay_ns=5_000_000)` (`5` ms reply delay and `5` ms measurement time);
- server started via `tcp_server(device, faults=Faults(), host="127.0.0.1")` (bound strictly to loopback `127.0.0.1`) on port `0` (OS-assigned ephemeral port), with background daemon thread named `ux35-photometer-server` looping `server.poll(0.01)` roughly every 10 ms;
- server tracks lamp state through `device.lamp_on` and command journal `command_log`. Closing (`close()`) sets the stop flag, waits up to `3` seconds for thread exit, and exits the socket-server context. The example button closes the server when the session tab closes or the session window is destroyed (`_close_example_server`).

In the GUI you interact with this world through standard panels: session connected as TCP client to `127.0.0.1`, the teaching program measures real `A` from the physical world model, you can send codes `10`, `20`, `21`, `13` in `HEX` from the terminal, and watch decoded `A` and `status` in `Exchange`. Running the teaching program turns the lamp on, warms it, measures absorbance three times, and switches the lamp off - in RX you see absorbance values and both normal and cleanup `lamp_off` return `A` near zero (`A=0.0` for lamp-off). You cannot change `WorldConfig` (e.g. turn on noise or runaway) inside the built-in button server through the window - for those scenarios run your own `SimulatorWorld` and `WorldDevice` server script from Python and connect the window to it with an ordinary TCP profile.

<a id="sec-programs"></a>
## 6. Programs and experiments

Open a protocol and choose **Programs → New program**. Enter a name, pick a command or start empty and select **Create**. You can edit commands offline. Select a step to set parameters, timeout and error policy. The arrow next to **Add step** offers more step types. To add a child, select a loop or condition, choose the destination and click **Insert**. Use **Save** to choose a file. Check the role bindings and cleanup steps before running.

The current step marker clears when the run ends. A green summary confirms successful cleanup. Check the device and any unconfirmed commands if the warning is red.

### 6.1 Experiment model and roles

<a id="sec-exp-model"></a>
Instrument programs in ProtoBench are called experiments and are stored in their own format `protobench.experiment` with `format_version` = 1 - even when a program drives only one instrument. Separating protocol ("which bytes and frame meanings") from experiment ("in what order, with what logic, and on which roles to send commands") lets one protocol serve dozens of scenarios.

Required root fields: `format` (`"protobench.experiment"`), `format_version` (`1`), `app` (`version`), `id`, `name`, `roles`, and `program`. Other top-level fields of `ExperimentDocument` (`domain/model/experiment.py`) with defaults:

| `ExperimentDocument` field | Type / default | Purpose |
| --- | --- | --- |
| `id`, `name` | strings, required | `id` - document identifier; `name` - human title (shown on open in `Opened program: {name}`). |
| `description` | string, `""` | Free-text description of the experiment. |
| `roles` | list of `Role` | Instrument roles in the scenario. A real run requires at least one role (`experiment.no_roles`). |
| `variables` | list of `Variable` | Declared program variables: `id`, `type` (`float` default / `int` / `bool` / `string`), `initial` value, `unit`. |
| `series` | list of `Series` | Named data series for `Plot point` (`Record`) steps and plots: `id`, `title`, `unit`, optional `source` (`SeriesSource` with `role`, `command`, `field`) or `expression` and `base` for computed derived series. |
| `program` | list of steps | Main top-level step sequence. |
| `monitors` | list of `Monitor` | Background cyclic polls: `id`, `send`, `period_ms` (default `1000`), `during_pause` (default `True`), `max_misses` (default `5`). |
| `guards` | list of `Guard` | Guard conditions and actions: `id`, `when`, `action` (default `stop`), `message` (default `""`). |
| `fault_policy` | `FaultPolicy` | Program fault policy: `on_step_error` (default `hold` = `Hold`), `on_disconnect` (default `hold`), `reconnect_wait_ms` (default `30000` ms), `hold_timeout_ms` (default `600000` ms = `10` minutes), `on_hold_timeout` (default `stop`). `FaultAction` values are only `hold` and `stop`. |
| `alignment` | `Alignment` | Default series alignment settings (`method`, optional `max_gap_ms` and `max_row_skew_ms`) consumed by plot bindings. |
| `plots` | list of `PlotBinding` | Document plot bindings (`id`, `x`, `y`, `title`, `alignment`, `template`, curve `style`). |

Identifiers of internal experiment objects (`Role.id`, all step IDs, `Branch.id` IDs, variable IDs, series IDs, monitor/guard/plot IDs) follow `IDENT_RE`: lowercase ASCII letter first, then lowercase ASCII letters, digits, or `_`, length `1` to `32` characters (`^[a-z][a-z0-9_]*$` plus length cap 32). Violation gives a localized identifier error naming 1-32 characters starting with a letter. External references (`protocol.id`, protocol command IDs, parameter IDs, and field IDs such as `read_temp` or `A`) keep their original protocol case and allowed characters - do not change their case to fit experiment ID rules.

**Define the inputs and measurements for a program**

To record a temperature from the example protocol in Section 11.2, open `demo_meter.json` in a fresh session. Select `Program` -> `Definitions`. The first role in a new program is `meter`.

1. Choose `Roles`, select `meter` and click `Edit...`. Keep the role ID. Set `Protocol ID` to `demo_meter` and the reply timeout to `300` ms, then click `OK`. Leave the timeout blank to use the protocol setting. Use `Add...` for another instrument.
2. A new role or a change of protocol ID requires a session selection. Under `Step properties` -> `Role bindings`, choose the open session with this protocol (Section 6.2). If working offline, type the command and field IDs and bind the session before the real run. Return to `Definitions` and choose `Series` -> `Add...`. Set the ID to `temp_c`, the title to `Temperature` and the unit to `C`. For `Response field`, select role `meter`, command `read_temp` and field `temp`. Confirm with `OK`.
3. To count measurements, choose `Variables` -> `Add...`. Enter `iterations_done`, choose `Integer`, check `Set an initial value` and enter `0`. Confirm with `OK`. Leave the box clear for variables that only receive a value later. The unit is optional. Variable and series IDs must be distinct.
4. Return to `Step properties`. Add a `Send command` step for `meter` and `read_temp`, then a `Plot point` step. Check `Series` in `Step properties`. A new recording step selects the first series by default. Add a `Set variable` step. In the `Variable` text field, replace the current ID with `iterations_done`. Type `iterations_done + 1` in `Value`. Save the program. Section 11.3 shows these operations in a loop.

For a calculated series choose `Expression` and enter a formula, for example `temp_c * 1.8 + 32`. You can also select a `Base series`. If the response field has additional settings, create a separate series for the expression to preserve them. Before using `Remove` or changing an ID, update any steps, expressions and rules that reference it. Program `Undo` and `Redo` include definition changes. Editing definitions is locked throughout a run, including pauses.

Roles (`Role`). Each role is one instrument's logical slot in the experiment. Fields of `Role`:

- `id` - unique role ID (`photometer`, `meter`);
- `title` - optional human title;
- `protocol` - `ProtocolRef` with:
  - `id` (expected `protocol.id`, required for compatibility checks);
  - `file` (relative path to protocol file from the program file's folder, e.g. `"demo_meter.json"`; absolute paths, `..` escaping above the program root, symlinks escaping out, and OS device paths are refused by `experiment.path_escape`);
  - `version` (optional `protocol.version` pin for revision check; empty `""` means do not pin exact version string) and
  - `digest` (canonical protocol sha256, 64 lowercase hex characters, pinning protocol content at save time);
- `profile` - optional connection-profile name hint;
- `response_timeout_ms` - role response timeout in ms (default `None`, then timeout comes from protocol/command). Fallback timeout for steps without an explicit `Step timeout, ms`;
- The role setting `sample_time` accepts `mid` (default, halfway between sending the request and receiving the response), `tx` (request sent) and `rx` (response received). For `source` fields, the run log currently uses the response receipt time for all three settings.
- `cleanup` - optional `CleanupBlock` for safe shutdown (`deadline_ms` default `5000`, `stage` default `1`, `steps` list).

Behaviour of references when opening a program file: opening a program never opens channels or sends commands. Relative `protocol.file` resolves relative to the program file location. If the file at that relative path is unavailable, lookup by known `id` in a known protocol library is attempted when a library exists (with ambiguity resolution); in the Client build there is no library fallback - place the protocol file beside the program under the specified `file` name. Before a real run, the window checks that each bound session has a known protocol ID that exactly matches the role's `protocol.id`. Preflight also checks the required commands, parameters and response fields (Section 6.6).

Program file controls in the window (`Program` area second toolbar row):

- `Open...` (tooltip/accessible name `Open...`, dialog `Open program`, filter `Programs (*.json *.yaml *.yml *.ini)` - programs are read via `ExperimentCodec` in JSON, YAML, and INI);
- `Save` (dialog `Save program` if unsaved; writes to current file otherwise);
- `Save as...` (saves under a new file name).

Status messages after file operations: `Opened program: {name}` after successful open, `Program saved: {path}` after save, `Program file error: {reason}` on error. The folder of the last opened/saved program is remembered in `programs/last_path` as the initial folder of the next file dialog (the file itself is NOT auto-opened on next start). Saving is atomic with a backup of the previous file in `backups/` beside the program (up to 20 copies). Closing the window or replacing the program via library/example with unsaved program edits asks confirmation before discarding changes. Opening and saving program files never opens instrument channels or executes a single step.

### 6.2 Binding roles to sessions

<a id="sec-role-binding"></a>
On `Program`, select `Step properties`. Below `Variables`, find `Role bindings` (`programs.bind.title`). Its columns (`programs.bind.column.*`) are `Role`, `Protocol`, `Session`, `Channel`, `State` and `Compatibility`.

How binding behaves:

- For a real program run, each role must be bound to an open session whose channel is open and whose protocol is compatible. An unbound row shows `No session bound` (`programs.bind.compat.unbound`) in `Compatibility`, and preflight emits unbound-role errors.
- The `Protocol` column shows the ID required by the role. In `Session`, choose an open session with that exact protocol ID, including case. The `Channel` column shows its channel type. `State` shows the role state (`ready`, `busy`, `waiting`, `fault`, `cleanup`, `safe`, `unsafe`, `unbound` or `closed`).
- Explicitly unbinding or manually selecting a session is remembered: a manual empty binding (`""`) is not overwritten by automatic "own session" assignment.
- `Compatible` means the session is available and its protocol ID matches. If you open a protocol with another ID in a bound session, the selection stays visible as `Incompatible` (`bind.compat.missing`). A real run is blocked until you restore the expected protocol or select a matching session. Preflight checks the commands and fields separately (Section 6.6).
- If no previous choice exists, ProtoBench can bind the session containing the program automatically when its channel is open and its protocol ID matches. For a role added on `Definitions` or assigned a different protocol ID, select the session explicitly. Renaming an unused role keeps its session if the protocol ID stays the same.

![Program editor with expanded Loop step and Role bindings in Dark theme](screenshots/en/dark/programs.jpg)

### 6.3 Step kinds and the properties panel

<a id="sec-step-kinds"></a>
`StepKind` defines exactly 11 step kinds. All 11 appear in the `Add step` menu in the fixed order of `_ADD_KIND_ORDER` (`packages/ui/src/protobench_ui/presentation/areas/programs.py`), identical in Russian and English UI:

| Menu order | `StepKind` (JSON `kind`) | Menu label (EN) | Model class |
| --- | --- | --- | --- |
| 1 | `send` | `Send command` | `SendStep` |
| 2 | `wait` | `Wait` | `WaitStep` |
| 3 | `loop` | `Loop` | `LoopStep` |
| 4 | `if` | `If` | `IfStep` |
| 5 | `set` | `Set variable` | `SetStep` |
| 6 | `record` | `Plot point` | `RecordStep` |
| 7 | `prompt` | `Operator prompt` | `PromptStep` |
| 8 | `log` | `Log message` | `LogStep` |
| 9 | `parallel` | `Parallel` | `ParallelStep` |
| 10 | `settle` | `Settle` | `SettleStep` |
| 11 | `wait_frame` | `Wait for frame` | `WaitFrameStep` |

Buttons and step table. `Add step` is a compound `QToolButton`: clicking its main body adds a `Send command` step immediately (first item), and clicking the arrow on its right opens the menu of all 11 kinds above (menu items have `objectName` `programs_add_kind_<kind>`). Nearby icon buttons with labels/tooltips:

- `Remove step` (also `Delete` key when the step table widget has focus and a non-fixed step is selected);
- `Move up` and `Move down` - swap selected step with its neighbour UP or DOWN strictly within its CURRENT containing list (`move_step` swaps `index` and `index +- 1` in the same container; it cannot jump across a parent-list boundary);
- `Undo` and `Redo` (buttons plus local widget `Undo`/`Redo` shortcuts in the program area when focus is inside it). Program edits use `ExperimentEditor` with typed undo labels (`Add step`, `Remove step`, `Move step`, `Edit step`, `Change step error policy`, `Change step parameters`, `Edit program variables`, `Edit experiment role`, `Change program error policy`).

The step table (`Program steps`) has columns `No.`, `Step`, `What it does`, `On error`, and `Progress`. Container steps (`loop`, `if` branches `then`/`else`, `parallel` branches `Branch`, else label `Else`) display as a tree with expansion arrows. Row numbers `No.` run continuously across visible nodes, so an expanded loop's child steps get numbers between the loop row and the following sibling. At the bottom sits a non-deletable fixed row `Cleanup block` with note `Always runs after completion, stop, or error.` (`programs.cleanup.fixed_note`) - its delete/move buttons stay disabled.

`Progress` column during a run shows `current`, `done`, `{done} of {count}` (for loops), `running`, or `cleanup`.

Current UI limitation on nesting. In `ProgramsArea`, `add_step_of_kind` calls model insertion with `parent_id=None` (and W27 steps via `add_w27_default_step` also append to top-level `model.program`):

- `Add step` always adds a new step to the top-level `program` list, NOT inside a selected loop or branch;
- `Move up`/`Move down` reorder only within the current list, and the tree does not support drag-and-drop reparenting (`reparent_step` exists in `ExperimentEditor` Python API, but is not wired to buttons or tree drag-and-drop in the window);
- nested steps already present in an opened program file (or created via Python `editor.add_step(kind, parent_id=..., slot=...)`) are fully displayed as a tree, can be expanded with arrows or `Right`, and selected to edit their properties in `Step properties`.

Practical takeaway: for programs with loop bodies or `If` branches, either write/load the simple `.json`/`.yaml` experiment structure (see verified example 11.3) or build them with `ExperimentEditor` in a script and open the saved file in the window. Afterwards editing step parameters, `On error`, `Enabled`, titles, and reordering inside sibling lists works directly in the window.

Common fields in `Step properties` (`programs.props.title`; empty hint to select a step to edit its properties). Header shows step-kind title (e.g. `Send command` or `Loop`), followed by hint and fields:

- `Title` (`programs.props.name` = `Title`) - free-text step title; step label in tree and log uses `title` if non-empty, else auto-summary;
- `Enabled` (`Enabled`) - checkbox `enabled`; a disabled step (`enabled=False`) is skipped by the runner as if absent but stays in program and file;
- `On error` (`On error`, `on_error` combo) with five options from `OnError` (`programs.onerror.*`):
  - `Default (from program settings)` (`inherit`) - follow program-wide `fault_policy.on_step_error`;
  - `Retry step` (`retry`) - retry up to step retry budget (`SendSpec.retries` extra attempts for exchange steps, then fall through to inherited policy if still failing; non-exchange expression errors do not retry sends);
  - `Skip step` (`skip`) - skip failed step and ALWAYS log a warning (`program.warning.step_skipped`: step skipped after error with reason) - a skip is never silent;
  - `Hold` (`hold`) - enter `Hold` (`HOLD`) with the hold panel and `hold_timeout_ms` deadline;
  - `Stop program` (`stop`) - stop execution into role cleanup with outcome `Stopped with error` (`failed`).

At the bottom of properties (with a step selected) is `Program error policy` (`programs.policy.label`): a combo editing the whole experiment's `fault_policy.on_step_error` with exactly TWO options - `Hold` and `Stop program` (`onerror.hold` and `onerror.stop`). It sets default `FaultAction.HOLD` vs `FaultAction.STOP` for step errors (disconnects separately follow `fault_policy.on_disconnect`). Disabled while a run is active.

Structure locks during a run. During an active run a banner `Program is running: editing is disabled` with hint `While paused, only step parameter values can be changed.` appears. While paused, `Command` and `Role` selectors and structural fields are locked (`programs.props.paused_only_params`), and only these remain editable:

- command parameter values under `Command parameters` (for `Send command` steps);
- `Step timeout, ms` for a `send` step.

Changes queue via `update_pending_params` and are applied on resume/next step execution rather than corrupting a transaction already on the wire. On resume, updated parameters pass preflight checks before pause is lifted.

Parameters of each step kind (visible panel fields plus JSON-only model fields):

1. **`send` - `Send command` (`SendStep` with nested `send: SendSpec`).**
   - Panel: `Command` (combo of role/session protocol commands), `Role` (combo of experiment roles), `Step timeout, ms` (`Step timeout, ms` spin with special text `from command or role` at value `0`, range up to `86400000` ms = one day), `Command parameters` (form rows for `params` of chosen command, or no-parameters label).
   - JSON `send` (`SendSpec`): `role`, `command`, `params` (literal parameter values), `params_expr` (parameter expression strings evaluated at send time; merged as `dict(spec.params)` overridden by evaluated `params_expr` keys, so `params_expr` wins on key collision and unknown parameter IDs fail validation), `override` (optional per-call `Overrides` tree passed via `overrides_from_tree` for this send only), `await` (`response` by default when reply exists, or `none` to finish immediately after write without awaiting reply), `timeout_ms` (budget of the WHOLE send step in ms INCLUDING retries - engine divides into per-attempt budgets `_attempt_timeout_ms` rather than timing out each attempt separately), and `retries` (integer, JSON default `0` - number of ADDITIONAL attempts: total attempts are `1 + retries`, so `0` means no automatic resend of this program step on timeout regardless of protocol `defaults.timing.retries`). Failures produce `program.error.step_timeout` (step timed out) or `program.error.tx_failed` (exchange status error) and then follow `on_error`.
2. **`wait` - `Wait` (`WaitStep`).**
   - Panel: `Duration, ms` (`duration_ms`, shown when `duration_ms is not None`) and `Step timeout, ms` (special text from role/command at `0`).
   - Model/JSON: either `duration_ms` fixed wait or `until` boolean expression string with `timeout_ms` cap. `duration_ms <= 0` with no `until` completes immediately. With `until`: if already true on entry, completes immediately; otherwise waits on ticks/events until condition becomes true or `timeout_ms` deadline expires. Special behaviour: an `unknown_name` in `until` (field/series never observed yet) is treated as condition currently `False` rather than an error, so step keeps waiting for first observation. Any other expression error (wrong result type, division by zero) is a real step error. `until` is set in the experiment file or Python API (not a separate panel row).
3. **`loop` - `Loop` (`LoopStep`).**
   - Panel: `Repeat count` (`count` - shown only for count-based loops where `count is not None`; switching loop mode cannot be done in panel - use file/API) and `Period, ms` (`period_ms` - entering `0` in spin clears period back to `None`). Summary text uses plural forms such as `{count} passes, period {period} ms` or `Loop for {ms} ms`.
   - Model/JSON: termination conditions combine with OR - loop ends as soon as ANY specified limit is reached: `count` repeats (`count >= 0`), elapsed duration `duration_ms` from loop start, or `until` expression becoming true. At least one of `count`, `duration_ms`, or `until` is required (`program.error.invalid_loop`). `period_ms` if given sets drift-free period grid and must be `>= 1` ms (`program.error.invalid_period`). `index` (index variable name such as `"idx"`) is set to iteration number `0 .. n-1` before each body launch (`self._ext[spec.index] = index`) and restored/removed after loop exit (lexical scope of the index). Body steps are in `steps`.
   - `on_overrun` (`OverrunPolicy`, default `skip`) on absolute time grid `t0 + k*T` (timer jitter does not accumulate):
     - `skip` (default): a late tick runs ONE immediate iteration now and moves next grid tick to nearest future instant strictly greater than current time; skipped grid slots increment `skipped_total` and phase anchor `t0` is preserved with no catch-up burst;
     - `shift`: overrun starts next iteration immediately at current time and shifts grid phase anchor to `now_ns` (subsequent periods run from shifted anchor), recording shift `shift_ns` and `overrun_count`;
     - `stop`: lateness triggers `STOP_OVERRUN` and step error path with reason `program.error.overrun` (loop stopped due to period overrun), following loop `on_error`.
4. **`if` - `If` (`IfStep`).**
   - Panel: `Condition` (`when` input string).
   - Model/JSON: `when` must evaluate strictly to boolean `True` or `False` (an `int` `1` or non-empty string does not pass condition type check - `expr.error.condition_type`). Branches `then_steps` and `else_steps` (`Else` label shown in tree when `else_steps` non-empty). Empty branch produces `Level.WARNING` `branch_empty` (does not block run, but check you did not leave a branch empty by accident). Nesting allowed up to `MAX_DEPTH = 16`.
5. **`set` - `Set variable` (`SetStep`).**
   - Type the variable ID in `Variable` and the expression to assign in `Value`. If the program has no variables, adding this step creates a `float` variable initialized to `0.0` and fills in its ID.
   - Variable must be declared in `variables` (else `program.error.unknown_variable`), and result type must match declared `VariableType` (`float`, `int`, `bool`, `string`; `bool` is not accepted as `int` under strict type check) - otherwise `program.error.variable_type`. Stored in runner `_vars` scope, immediately visible to subsequent expressions by variable name.
6. **`record` - `Plot point` (`RecordStep`).**
   - In `Step properties`, choose the primary series under `Series`. When the program defines more than one series, `Additional series` appears. Check the series to record in the same row. Press `Space` to toggle the highlighted entry. For example, select `temp_c` and check a second series for pressure to record both in one step. The step accepts up to `64` distinct series IDs in total.
   - If you choose an additional series as the primary one, it swaps places with the previous primary. Choosing a series outside the selection replaces only the primary. Use `Undo` to restore the previous selection.
   - If no series exist, the editor creates one with the expression `0`. Set its source on `Definitions` before recording measurements.
   - A `source` series takes its value from the latest matching response field (`role`, `command`, `field`). The run log timestamps the measurement when the response arrives, regardless of the role's `sample_time` setting. During a real run, ProtoBench logs the `Record` step and updates matching time-axis plots in the same session (Sections 6.10 and 7.1).
7. **`prompt` - `Operator prompt` (`PromptStep`).**
   - Panel: `Message` (`message` text) and `Step timeout, ms`. Remaining fields are set in JSON `PromptStep`: `mode` (`info`, `confirm`, `input`; default `info`), `variable` (variable ID storing operator answer; `""` for info prompt without variable write), `timeout_ms` (own operator-response timeout in ms; when omitted no countdown runs and prompt waits for a human indefinitely), and `on_timeout` (`"continue"`, `"hold"`, or `"stop"`; when omitted runner uses `continue`).
   - Operator sees banner `Operator prompt`, tab suffix ` [operator prompt]`, prompt text and context `Step {step}`. With several parallel prompts awaiting answers simultaneously, selector `Pending prompts ({count})` switches which prompt is displayed. With a deadline, countdown `Response timeout: {seconds} s` is shown.
   - Three modes and buttons:
     - `info`: button `Continue` shown (`No` hidden); pressing `Continue` answers `True` (stored into `variable` if set).
     - `confirm`: buttons `Continue` (answer `True`) and `No` (`programs.prompt.no` = `No`, answer `False`) both resolve prompt.
     - `input`: input field with label `Operator response` appears below; `Enter` equals `Continue`. Text is coerced by target variable type: for `int` via `int(text.strip())` (unparseable text passes through and then fails variable type check), `float` via `float(text.strip())` with `.` point, `bool` accepts case-insensitive `"true"`/`"1"` -> `True` and `"false"`/`"0"` -> `False` (other strings fail `bool` variable check), `string` stays string. Always use a decimal point.
   - Button `Stop program` (`programs.prompt.stop`) on the right does not guess an answer - it triggers normal soft stop (`controller.stop(emergency=False)`) with role cleanup.
   - `on_timeout` on expiry: `continue` (and default `None`) closes prompt and proceeds to next step logging `prompt_timeout_continue`; `hold` enters `HOLD`; `stop` stops with step timeout error (`program.error.step_timeout`) and outcome `failed`.
8. **`log` - `Log message` (`LogStep`).**
   - Panel: `Message` (`message`). Emits a log/program-journal entry (`Log: {message}` summary in `What it does`) and continues immediately. Together with `Send command` and fixed `Wait`, one of the three step kinds allowed inside a role cleanup block.
9. **`parallel` - `Parallel` (`ParallelStep`).**
   - Menu button creates via `w27_default_step` a step with `timeout_ms` = `5000` ms, `join` = `all`, and two empty `Branch` lists (unique IDs derived from step ID). Because UI `Add step` appends to top-level `program`, populate `branches` in JSON or Python API for real parallel branches (empty branches warn `branch_empty`).
   - Panel fields: common (`Title`, `Enabled`, `On error`), `Step timeout, ms` (required `timeout_ms` from `1` to `86400000` ms), and `Program error policy`.
   - JSON model: `branches` (list `{id, steps}` with `MIN_BRANCHES = 2` to `MAX_BRANCHES = 32` branches), `join` (`"all"` default or `"any"`), `timeout_ms` (overall parallel deadline), and optional `max_skew_ms` (max skew between branches' first sends in ms).
   - Join semantics:
     - `all`: succeeds only when ALL branches finish without error. On a branch error, step error policy applies; runner stops launching new work in sibling branches and waits for safe drain of already in-flight sibling transactions (sibling drain).
     - `any`: as soon as ANY branch succeeds, runner cancels remaining branches including in-flight transactions and completes the parallel step successfully (useful for first-successful-read races). Warning: an EMPTY branch in `any` mode finishes instantly and can immediately win and cancel real measurement branches - never leave branches empty under `join: any`.
   - First-send skew and `max_skew_ms`: runner plans a common first-send instant `at_ns` for branches, measures actual `skew_ns = max(first_tx_ns) - min(first_tx_ns)` after start, and logs a `skew` journal record for parallel steps with 2+ transmitting branches. If `max_skew_ms` is set and `skew_ms` exceeds it, warning `program.warning.skew_exceeded` is logged (`skew_ms` formatted to 3 decimals). If `parallel` `on_error` is `hold` or `stop`, exceeding `max_skew_ms` also becomes a step error (`skew_exceeded`) handled by that policy; otherwise it remains a log warning.
   - Static conflict bans: two branches may not use the same role concurrently (`program.error.parallel_role`), write the same variable in multiple branches (`experiment.parallel_write`), or read a variable in one branch while another writes it (`experiment.parallel_read_write`). Checked statically before power goes to hardware.
10. **`settle` - `Settle` (`SettleStep`).**
    - Menu default (`w27_default_step`): `value` from first series in `series` (creating a `"0"` series if none), mode `within`, `tolerance` = `0.1`, `hold_ms` = `1000` ms, `timeout_ms` = `5000` ms, `target` string `"0"`.
    - Panel fields: `Series` (`Series` - stores selected series ID into model field `value`, so in JSON `value` of a settle step is the series ID string!) and `Step timeout, ms` (`timeout_ms` `1..86400000` ms - required positive cap for preflight).
    - Other JSON fields: `mode` (`SettleMode`: `"within"` band around target, or `"stable"` spread stability), `target` (target expression string for `within`), `tolerance` (allowed deviation `>= 0` finite), `hold_ms` (continuous window duration `> 0` ms), `min_samples` (minimum sample count in window, default `2`, `>= 1`), `period_ms` (optional sampling period), `max_gap_ms` (optional max allowed sample gap inside window and at window edges), and `sample` (optional `SendSpec` poll command executed periodically to refresh values when other steps do not feed the series).
    - Exact window condition (`settle_window_satisfied`): window is `[t - hold_ms, t]` clipped below by window-reset floor `floor_ns` (so samples before restart/pause do not count); sample count `>= min_samples`; continuous time coverage: left edge to first sample gap `<= edge_gap`, last sample to current `t` gap `<= edge_gap` (a silent sensor with stale tail cannot fake stability!), and neighbour sample gaps inside window within inner gap limit. With explicit `max_gap_ms` both gap limits equal `max_gap_ms`; otherwise edge limit defaults to `max(1, hold_ms // max(1, min_samples))` ms and inner limit to `hold_ms` ms. In `within`, EVERY window sample must satisfy `abs(value - target) <= tolerance`, and any new sample outside the band immediately resets window start (`window_floor_ns = t + 1`). In `stable`, spread `(max - min)` in window must not exceed `tolerance` (`target` unused). After a program pause, settle window restarts fresh (`post-pause window restart`, rule E26). Timeout before window converges fails step with timeout following `on_error`.
11. **`wait_frame` - `Wait for frame` (`WaitFrameStep`).**
    - Menu default: waits for first role (or chosen role), protocol-default command, positive `timeout_ms`.
    - Panel: `Command` input (`objectName` `prop_wait_frame_command`) and `Step timeout, ms` (`1..86400000` ms - `0` not allowed here). `role` exists in `WaitFrameStep` model but panel role combo is only wired for `send` steps, so `role` of `wait_frame` is chosen at creation or set via JSON `role` key.
    - Semantics: this does NOT send a command and await its direct reply (use `send` for that). `wait_frame` subscribes to SPONTANEOUS/unsolicited incoming frames (`FrameEvent` per D15 Unsolicited) arriving on the bound role's session. Frame matches by session kind and command ID `command`: matching frame before `timeout_ms` completes the step; timeout goes through `step_timeout` and `on_error`. When matched, frame field values are published into shared scope under `<role>.<command>.<field>` just like normal command responses, so subsequent `If` or `Set variable` steps can read them. Use with `direction: "unsolicited"` commands in protocol. In `DryRunDriver` trial runs a synthetic frame with values `{"ok": 1}` is generated automatically before step deadline (6.9).

Variables live table. Below step properties on the right sits `Variables` with columns `Name`, `Value`, `Unit`, `Updated`. Before a run it shows declared initial values; during a run UI timer refreshes current variable values and last update time so the operator can watch counters and intermediate calculations without opening journal files.

### 6.4 Variables and the expr expression language

<a id="sec-expr"></a>
All computations in protocols (`size` expressions, `expr` field sources, `count_expr`, `params_expr`, `when` in response variants) and programs (`when` of `if`, `until` of `loop`/`wait`, `value` of `set`, `params_expr` parameters, derived series expressions, and guard `when` conditions) share one safe expression language in `protobench.domain.expr`. It is NOT Python `eval` and not a Python expression: it has its own lexer, precedence parser (Pratt parser), and AST interpreter with strict time and memory budgets. Any unknown character, stray invisible Unicode format character, special attribute access, or call to an unlisted function is rejected with a localized `expr.error.*` message.

Literals, names, and types:

- integers: decimal (`42`, `-5` where minus is unary operator), hexadecimal `0x` or `0X` (`0x1F`), binary `0b` or `0B` (`0b101`); octal prefix `0o` is not in lexer prefixes - write octal values in decimal or hex;
- floats: only with decimal POINT (`1.25`, `0.1`, `2.5e-3` - scientific notation supported); decimal comma is forbidden;
- strings: in double `"..."` or single `'...'` quotes with escapes (`\n`, `\t`, `\r`, `\\`, quote escape, and `\xNN` with exactly two hex digits);
- byte literals: special syntax `x"02 1C"` or `x'...'` - hex pairs inside quotes with optional spaces (`x"02 1C"` yields two bytes of type `bytes`; empty `x""` yields zero bytes - test emptiness with `len(x) == 0`);
- booleans: capitalized `True` and `False` ONLY - lowercase `true`/`false` are NOT boolean keywords and become unknown variable names. Reserved keywords cannot be used as variable names (`expr.error.reserved_name`);
- variable and field names: identifiers of letters, digits, `_` starting with a letter (a segment never starts with `_`), and dotted compound names such as `photometer.measure.A` - lexer reads `a.b.c` as ONE compound name string in scope dictionary, not Python object attribute access. `x=1` assignment is forbidden (`=` is not an operator; comparison is `==`, error `expr.error.use_equals`).

Operator precedence from weakest to strongest:

1. Conditional ternary `a if cond else b`.
2. Logical `or`.
3. Logical `and`.
4. Unary logical `not` (right-associative).
5. Comparisons `==`, `!=`, `<`, `<=`, `>`, `>=` - single comparison ONLY, never chained! `0 < x < 100` is rejected (`Chained comparisons` -> `expr.error.chained_comparison`: write `"a < b and b < c"`). Write `0 < x and x < 100`. Operator `in` is not a lexer keyword - test membership with equality comparisons joined by `or`.
6. Bitwise OR `|` (integers).
7. Bitwise XOR `^` (integers).
8. Bitwise AND `&` (integers; distinguish from boolean `and`).
9. Bit shifts `<<` and `>>` (shift count must be `0` to `max_shift` = `64`; negative or larger shift count fails `expr.error.shift_count`).
10. Addition and subtraction `+`, `-` (`+` works on numbers and compatible string/bytes concatenation per type rules; `str + int` fails `expr.error.operand_types`).
11. Multiplication, division, floor division, modulo `*`, `/`, `//`, `%` (`/` returns float; division or modulo by zero always rejected - `expr.error.division_by_zero`).
12. Unary signs `-`, `+` and bitwise inversion `~` (integers).
13. Power `**` (right-associative; integer exponent capped at `max_int_exponent` = `64` - larger integer exponent fails `expr.error.exponent_too_large`; combinations yielding complex or infinite results rejected by domain/finite checks).
14. Postfix indexing `buf[i]` and slicing `buf[a:b]` (for `bytes` and `str`, index out of bounds gives `expr.error.index_range`, slice bounds checked), plus function call `name(arg1, arg2)` strictly by a whitelisted function name - you cannot call a computed expression like `(f)(1)`.

Whitelist of built-in functions (`BUILTINS` in `domain/expr/functions.py`): exactly 27 built-in functions = 19 base functions + 8 fixed-width functions (`u8`, `i8`, `u16`, `i16`, `u32`, `i32`, `u64`, `i64` for widths 8, 16, 32, 64 only). There is NO `u24` or `i24` function in `BUILTINS` (`u24` exists as a frame field type, not as an expression function); to assemble 3 bytes use byte shifts, e.g. `u8(b[0]) * 65536 + u16(b[1:3], "be")`.

| Function and arity | Argument types and behaviour |
| --- | --- |
| `len(x)` (1 arg) | Length in elements/bytes for `bytes` or `str` (not numbers). |
| `abs(x)` (1 arg) | Absolute value of `int` or `float` preserving integer type for ints. |
| `min(a, b, ...)` and `max(a, b, ...)` (2 to 255 args) | Minimum or maximum of two or more numbers. |
| `round(x)` or `round(x, digits)` (1-2 args) | With one arg result is always `int`; with two args `digits` is an integer: for integer `x` and `digits >= 0` returns `x`, negative `digits` rounds to tens/hundreds; for float `x` result is `float` checked for finiteness. |
| `int(x)` (1 arg) | Converts number (`int`, `float` truncating fraction) or `bool` (`True` -> `1`) to integer in allowed 64-bit range. Does NOT parse string `"12"` (type error - text-to-int parsing happens in field `text_parse` outside expressions). |
| `float(x)` (1 arg) | Converts number or bool to finite `float` (too large value rejected `float_not_finite`). |
| `log10(x)` (1 arg) | Base-10 logarithm; argument must be strictly `> 0` (otherwise `math_domain` error). Used for optical density such as `-log10(t)` or `-log10(t / t0)`. |
| `ln(x)` (1 arg) | Natural logarithm; argument `> 0`. |
| `exp(x)` (1 arg) | Exponential `e^x`; overflow to infinity rejected by finite check. |
| `sqrt(x)` (1 arg) | Square root; argument must be `>= 0`. |
| `sum8(data)` (1 arg) | Sum of all bytes of `bytes` modulo `256` (same as `SUM8`). Charges budget proportionally to data length. |
| `xor8(data)` (1 arg) | XOR of all bytes (`0..255`), equivalent to `XOR` algorithm. |
| `crc(name, data)` (2 args) | Checksum of bytes `data` by exact `name` string from RevEng/checksum catalogue (e.g. `"CRC-16/MODBUS"`, `"CRC-8/SMBUS"`, or `"XOR"`). Requires checksum provider attached in engine environment (present in frame builds); unknown name gives unknown-checksum error. Result is integer CRC (for `be`/`le` bytes combine as `be(crc("CRC-16/MODBUS", body), 2)`). |
| `be(value, size)` and `le(value, size)` (2 args) | Encodes integer `value` into exactly `size` bytes (`size` integer `1..8`) big-endian (`be`) or little-endian (`le`). Negative values encoded as two's complement within range `-(1 << (bits-1))` to `(1 << bits) - 1` (`value < 1 << bits`), so 1 byte holds `-128` to `255` and `256` is rejected (`encode_range`). |
| `bytes_of(text)` or `bytes_of(text, encoding)` (1-2 args) | Encodes STRING `text` (first arg must be `str`) to `bytes`. Optional encoding must be one of six `ENCODINGS` keys: `"ascii"`, `"utf-8"` (default), `"latin-1"`, `"cp1251"`, `"utf-16le"` (no BOM), `"utf-16be"`. Unknown encoding or unencodable character raises a localized error. |
| `counter()` (0 args) | Message counter from session/build environment. Cached once per single expression evaluation (`site.readings`): ALL `counter()` calls inside one formula see the SAME number. In `Mode.SEND` first read advances counter by 1; in `Mode.PREVIEW` only peeks current value without advancing. Without provider raises `provider_unavailable` (never silently substitutes zero). |
| `now_ms()` (0 args) | Milliseconds from environment clock (`Environment.clock`), also cached once per expression evaluation. In preview mode returns fixed `preview_now_ms` without reading real clock; in program uses monotonic milliseconds since run start. Missing clock raises `provider_unavailable`. |
| `u8`, `u16`, `u32`, `u64`, `i8`, `i16`, `i32`, `i64` (1-2 args) | Dual behaviour: (a) with INTEGER first arg wraps integer modulo `2^width` into unsigned `0..2^w-1` or signed `[-2^(w-1), 2^(w-1)-1]` range (e.g. `i8(255)` -> `-1`, `u8(257)` -> `1`); second arg with integer is invalid (`byte_order_int` - byte order applies only to `bytes`); (b) with `bytes` first arg and optional `"be"` (default) or `"le"` second arg READS exactly `width // 8` bytes (`decode_size` requires input length to equal size exactly - e.g. 4 bytes for `u32`). |

Scope of names in program expressions (runner `_scope` merges `dict(self._ext)` updated by `self._vars`, so program variables win on exact key collision):

- Program variable IDs from `variables` directly by name (`iterations_done`, `target_set`).
- Latest measured response field values per role: on successful `TxOutcome.ANSWERED` reply each value in `values` is stored under THREE-segment key `<role>.<command>.<field>` (`self._ext[f"{role}.{command}.{field}"] = value`). After a send on role `photometer` with command `measure`, field `A` is available in subsequent `If` conditions as `photometer.measure.A` (e.g. `photometer.measure.A > 0.5`). Monitor answers and spontaneous frames also update these keys as readings arrive, so `until` and guard `when` can write `meter.read_temp.temp > 25.5`.
- Latest cached value of each declared series by its `series_id` name (also placed into `_ext` when series value is recorded).
- Loop index variable when `LoopStep.index` is set (`idx` inside loop body, restored after loop exit).
- In simulator `values_expr` expressions, parameter values come from the current request parameters per reply-builder rules.

Write compound field references in exact three-segment dotted form without spaces and without surrounding quotes (`meter.read_temp.temp`). Unknown name error reports `Unknown name "{name}".` and may include a spelling suggestion (`unknown_name_hint`: `Unknown name "{name}". Did you mean "{hint}"?`). Exception is `wait.until`, where a not-yet-observed name simply evaluates as currently `False` until first observation.

Budgets and limits (`DEFAULT_LIMITS` in `domain/expr/limits.py`):

| `Limits` field | Default | What it bounds |
| --- | --- | --- |
| `max_chars` | `1000` characters | Source text length of one expression (`expr.error.too_long`). |
| `max_nodes` | `256` nodes | AST node count (`expr.error.too_many_nodes`). |
| `max_depth` | `32` levels | Parenthesis/operation nesting depth (`expr.error.too_deep`). |
| `max_value_bytes` | `65536` bytes (`64` KiB) | Maximum size of a string or byte value that may be constructed (`expr.error.value_too_large`). |
| `max_steps` | `20000` steps | AST evaluation step budget per evaluation (`Budget` charged per node plus `charge_units` for functions over byte/string arrays; overrun gives `expr.error.budget` pluralized message). |
| `max_int_exponent` | `64` | Maximum integer exponent for `**`. |
| `max_shift` | `64` bits | Maximum bit-shift count. |
| `int_min` / `int_max` | `-2^63` inclusive and `2^64` exclusive (`[int_min, int_max)` in `checked_int`) | Half-open interval checked for every integer result (`int_result`); keep arithmetic integers within standard signed 64-bit `-2^63 .. 2^63-1` in practice. `float` results are all checked for finiteness (`float_not_finite`). |

In `if` `when`, `wait.until`, and guard `when` an expression must produce `bool`: write `x != 0` or `x > 0` rather than bare integer `x`.

Verified expression examples:

| Task | Example expression | Result |
| --- | --- | --- |
| Scale by parameter `n` | `n * 2 + 1` | Number. |
| Channel number from loop index `idx` (channels 1..4 over 4 passes) | `idx + 1` | `1`, `2`, `3`, `4` for `idx` = `0..3`. |
| Pack integer 258 into 2 big-endian bytes | `be(258, 2)` | Bytes `01 02`. |
| Low status byte non-zero test | `(status_byte & 0xFF) != 0` | Boolean `True`/`False`. |
| Assemble 24-bit unsigned integer from 3 bytes `b` | `u8(b[0]) * 65536 + u16(b[1:3], "be")` | Unsigned 24-bit value without `u24` function. |
| CRC-16 Modbus of body as 2 big-endian bytes | `be(crc("CRC-16/MODBUS", body), 2)` | Two CRC bytes big-endian (for `body = x"05 04 01 2C"` integer CRC is `0x6441` = 25665). |
| Sane temperature range check on last meter reading | `meter.read_temp.temp > 0.0 and meter.read_temp.temp < 80.0` | Boolean (no chained comparison). |
| Conditional parameter choice | `250 if mode == 1 else 0` | `250` when `mode == 1`, else `0`. |
| Absorbance from transmittance `t` via `-log10` (derived series) | `-log10(t)` or `-log10(t / t0)` | Float; for `t <= 0` expression fails log domain and derived series drops that point without crashing UI (7.2). |

### 6.5 Monitors and guards

<a id="sec-monitors-guards"></a>
Open `Program`. The `Monitors` and `Guards` tabs beside `Step properties` show how many rules the experiment contains. A monitor polls a device while the program runs. A guard checks a condition and acts when it becomes true.

**Example of a guard that uses a poll reply**

1. Use a program with a wait step long enough for several polls. The example assumes that role `meter` has a command `read` with a numeric reply field `v`. Substitute your own protocol IDs.
2. On `Monitors`, choose `Add...`. Enter `poll` as the identifier, select role `meter` and choose or type `read`. Set the period to `1000` ms and the reply timeout to `500` ms. Check whether polling should continue while paused.
3. Leave the two parameter boxes empty for a command without parameters. For a command that takes parameters, enter a JSON object such as `{"channel": 1}` in `Values (JSON)`. Use `Expressions (JSON)` for expressions such as `{"gain": "2 + 1"}`. Give each parameter in only one box. Confirm with `OK`.
4. On `Guards`, choose `Add...`. Enter the identifier `limit`, condition `meter.read.v > 5` and action `Pause`. Confirm with `OK`. The condition reads the reply field directly. You do not need to declare a series.
5. Save the program. With this example, a reading above `5` pauses the running program. Check the role binding and the field name against your protocol before running.

Select an entry and choose `Edit...` to inspect or change it. The monitor dialog preserves existing send overrides, reply mode and retry settings and displays them read-only when present. `Cancel` discards a draft. `Remove` deletes the selected rule. The program's `Undo` and `Redo` buttons include these edits. Editing is locked throughout a run, including pauses. The experiment file stores both lists.

Monitor (`Monitor`) fields and defaults:

- `id` - unique monitor ID (1-32 lowercase identifier rule; duplicates across monitors rejected by `experiment.duplicate_id`).
- `send` - `SendSpec` poll command (`role` and `command` required plus `params`/`params_expr`). Safety rule: a monitor's `params_expr` must NOT read a program variable that the program itself modifies in its steps (`experiment.monitor_variable` - monitor cannot use variable in send parameters because program changes it), preventing background polls from varying frame content unpredictably relative to main steps. Set `send.timeout_ms` (or role-resolvable timeout): preflight requires a positive resolvable timeout.
- `period_ms` - poll period in ms (default `1000`, integer `>= 1` ms; `0` or negative rejected by value limits).
- `during_pause` - whether monitor keeps polling while main program is paused (default `True`; `False` suspends new launches during pause). Session lease stays held while paused, and monitor exchanges share the session FIFO and response correlation engine.
- `max_misses` - consecutive-miss budget (default `5`, integer `>= 1`).

Monitor execution in `ProgramRunner`:

1. Polls are scheduled on a drift-free `PeriodGrid` (absolute grid instants rather than accumulating reply latency drift). While a monitor has an outstanding request in flight (`ms.req_id` is not `None`), a new overlapping request for that monitor is NOT launched - a slow device never accumulates hundreds of duplicate in-flight polls.
2. On reply (`TxDoneEvent`) the monitor's active request is cleared. Monitors stop launching polls and ignore late answers once cleanup begins or in `STOPPING`/`FINISHED` states - background polling never interferes with safe shutdown of roles.
3. On `ANSWERED` reply, non-finite numeric values (`NaN`/`inf`) are checked: for a clean reply the consecutive-miss counter resets to `0` (`ms.misses = 0`), `ms.last_sample_ns` is updated, response field values are published to `<role>.<command>.<field>` names and matching series sources, and guard check `_check_guards(now)` runs immediately. Semantic journal records `monitor_ok` with current miss count.
4. On `TxOutcome.TIMEOUT` or `TxOutcome.ERROR`, `_monitor_miss` increments miss count and logs `monitor_miss` with current streak. As soon as streak reaches `max(1, max_misses)` while runner is not in cleanup/stopping, a monitor failure with ID `monitor_misses` is raised (as `program.error.tx_failed` with `status="monitor_misses"`), then handled by `fault_policy.on_step_error`:
   - `Stop program` (`FaultAction.STOP`): run ends as failed (`RunOutcome.FAILED`) and role cleanup runs;
   - `Hold` (`FaultAction.HOLD`, default in `FaultPolicy`): runner enters `HOLD` with this cause and awaits operator decision.

Because a successful `ANSWERED` reply resets the miss streak, `max_misses` is a budget of CONSECUTIVE failed polls. Inspect `monitor_miss`/`monitor_ok` journal records when diagnosing complex partial/non-finite cases.

Guard (`Guard`) fields: `id`, `when` (string of safe boolean expression), `action` (`GuardAction` - `"pause"`, `"stop"`, or `"emergency_stop"`, default `"stop"`), and `message` (free explanation string recorded in trigger log).

Guard behaviour in `ProgramRunner`:

- Guards are evaluated on input-value changes (step replies, monitor replies, spontaneous frames touching guard inputs), but never interrupt an already started shutdown: skipped if guard list empty, cleanup started, or state is `STOPPING`, `FINISHED`, `IDLE` (or soft `stop_after_active` already scheduled).
- `when` must return boolean `True`/`False`. Only newly-true guards fire (rising edge from false to true on this input update, so a persistent fault does not spam trigger messages on every tick). Runner also checks input staleness for guards so stale monitor inputs do not leave a guard silently convinced of safety on old data.
- If several guards become true on one event with different actions, the one with highest severity wins by `GUARD_SEVERITY`: `pause` rank `1` (mildest), `stop` rank `2`, `emergency_stop` rank `3` (strictest). An emergency stop is never overridden by a pause in the same millisecond.
- Trigger logs warning `program.warning.guard_triggered` (`Guard "{guard}" triggered action {action}.`) and journal `guard` entry, then executes internal runner command:
  - `pause` -> `PauseCommand` into `PAUSED` state (operator investigates and resumes via pause/resume control);
  - `stop` -> `StopCommand` with `emergency=False` (normal stop with role cleanup);
  - `emergency_stop` -> `StopCommand` with `emergency=True` (immediate cancellation of active work followed by safe role cleanup commands).

Bench safety practice: put hard limits (temperature or pressure above safe threshold) into `Guard`s with `action: "stop"` or `"emergency_stop"` for fast reaction on fresh monitor data (choose a sufficiently short monitor `period_ms`), AND put heater/lamp power-off commands into each role's `cleanup` block so shutdown commands still run regardless of how the program ended.

### 6.6 Preflight checks and limits

<a id="sec-preflight"></a>
ProtoBench checks the experiment document and its session bindings separately.

1. The static check (`editor.static_issues()`) validates syntax, field types, identifiers, references within the experiment and limits. It can run without an open session.
2. Before a real run, the `Program` panel checks that each role is bound to an open session with the exact protocol ID the role requires. It checks the commands, parameters and response fields used by the experiment against the protocol in that session. If a check fails, the run stops before recording begins or any command is sent.

In `Hold`, selecting `Rebind and retry` makes the panel check the replacement session's protocol ID again. If the ID is missing or differs from the one required by the role, the panel refuses the new binding and leaves the step on hold.

`BoundProtocol` (fields `model`, `ref`, `timeout_ms`) describes the protocol bound to a role's session with optional identity from its file:

- `model` - protocol model projection available on the session;
- `ref` - file/version/digest info when known;
- `timeout_ms` - effective default timeout on session/protocol.

At run start an immutable protocol projection snapshot is taken per open session (`ProtocolPin` / `snapshot`, rule `A44`). If you open or edit a protocol in another window/tab mid-run, the running experiment continues with its pinned start-time snapshot of command layouts, timeouts, and frame structures rather than switching to modified bytes halfway through. Rebinding a role explicitly in hold binds a fresh pin of the target session's snapshot.

Severity levels: `Level.ERROR` vs `Level.WARNING` - not every message in a problems list stops a program. `Level.ERROR` blocks run (and for protocol errors blocks protocol save). Main `Level.ERROR` keys:

| Key | Message meaning and cause |
| --- | --- |
| `experiment.no_roles` | `roles` list is empty (a run needs at least one role). |
| `experiment.unbound_role` / `program.error.missing_binding` | Role is not bound to a session (or unbound at step runtime). |
| `experiment.session_closed` | Bound session is not open/active. |
| `experiment.compat_missing_protocol` / `experiment.compat_id` | The window blocks a real run if the bound session has no known protocol ID or its ID differs from the one required by the role. |
| `experiment.path_escape` | `ProtocolRef.file` is absolute, escapes folder via `..`, or points to an OS device (`Path "{ref}" escapes the experiment folder or points to a device.`). |
| `experiment.bad_ident` / `experiment.duplicate_id` | Bad identifier syntax (not 1-32 lowercase chars starting with a letter) or duplicate object/step ID. |
| `experiment.unknown_id` | Reference to nonexistent object (e.g. unknown variable or series ID in `record`). |
| `experiment.timeout_missing` / `program.error.missing_timeout` | Step (`send` not `await: none`, `settle`, `wait_frame`, `wait` with `until`) needs a positive finite timeout resolvable from step, role, or protocol defaults. |
| `experiment.value_range` / `experiment.limit` / `experiment.step_shape` | Numeric field out of allowed range, collection count above maximum, or invalid/missing required field combination of a step. |
| `experiment.compat_command` | Role protocol lacks the command ID used by a step or monitor. |
| `experiment.compat_param` | Command lacks parameter ID passed in `params`/`params_expr`. |
| `experiment.compat_param_type` | Parameter value has wrong type for declared parameter. |
| `experiment.compat_response` | Command has no response structure, but step expects a response. |
| `experiment.compat_missing_protocol` | Open session's protocol is unknown or cannot be projected for role compatibility check. |
| `experiment.compat_field` | Response field named in `SeriesSource` or monitor is missing from command's response. |
| `experiment.cleanup_kind` / `cleanup_role` / `cleanup_variable` / `cleanup_deadline` / `program.error.cleanup_step` | Cleanup violation: disallowed step kind (only `send`, fixed `wait`, `log` allowed), command addressed to another role, variable without initial value or with dotted/field reference, or worst-case cleanup duration above `deadline_ms`. |
| `experiment.parallel_write` / `parallel_read_write` / `program.error.parallel_role` | Concurrent write of same variable in parallel branches, simultaneous read/write, or concurrent use of one role across branches. |
| `experiment.type_mismatch` / `program.error.variable_type` | `Variable.initial` or assigned value type does not match declared `Variable.type`. |
| `experiment.monitor_variable` | Monitor `params_expr` reads a variable modified by the program. |
| `experiment.depth_limit` | Step nesting depth exceeds `MAX_DEPTH` = `16`. |
| `program.error.invalid_period` / `invalid_loop` | Loop period below `1` ms or loop without count, duration, or exit condition. |
| `program.error.expression` | Step expression is syntactically invalid or exceeds expression budgets (`program.error.expression` names step and reason). |

`Level.WARNING` findings do NOT block editing or running a program (absent `Level.ERROR`):

- When both references are available, preflight reports a different protocol version (`experiment.compat_version`) or digest (`experiment.compat_digest`) as a warning. The standalone `BoundProtocol` check also reports an ID mismatch as a warning. The window enforces the separate ID check above before a real run.
- `experiment.branch_empty` - branch contains zero steps (`Level.WARNING`).

Preflight UI display: when start is refused, `problem_banner` appears on the program panel listing errors with pluralized header `programs.plural.preflight_errors`, and offending steps are marked in tree problem column (`set_step_issues`). On successful start old banner is cleared.

Experiment numeric limits (constants in `experiment_preflight.py`):

| Constant | Value | Bounds |
| --- | --- | --- |
| `DAY_LIMIT` | `31622400000` ms (`366` days) | Maximum value of time fields in ms in model schema. |
| `MAX_ROLES` | `32` | Maximum roles per experiment. |
| `MAX_STEPS` | `10000` | Maximum total steps including nested (`all_steps` traversal). |
| `MAX_DEPTH` | `16` | Maximum structural step nesting depth (`loop`/`if`/`parallel` etc.). |
| `MIN_BRANCHES` / `MAX_BRANCHES` | `2` and `32` | Allowed branch count in one `parallel` step. |
| `MAX_VARIABLES` | `256` | Maximum declared variables. |
| `MAX_SERIES` | `256` | Maximum declared `series`. |
| `MAX_MONITORS` / `MAX_GUARDS` | `64` and `64` | Maximum monitors and guards per document. |
| `MAX_PLOTS` / `MAX_PLOT_CURVES` | `32` and `32` | Maximum plot bindings in experiment and curves per binding. |
| `MAX_RECORD_SERIES` | `64` | Maximum series recorded by one `Record` step. |
| `MAX_CLEANUP_STEPS` | `32` | Maximum steps in one role cleanup block. |
| `MAX_STAGE` | `16` | Maximum `stage` number of a role cleanup block. |

Protocol frame limits are separate: maximum final and intermediate frame size `65536` bytes, and maximum receive window `max_frame` also `65536` bytes.

### 6.7 Run, pause, hold, and stop lifecycle

<a id="sec-run-lifecycle"></a>
Run controls in the first toolbar row of `Program`: `Run` (`programs.run`), `Pause` (`programs.pause`), `Stop` (`programs.stop`), `Step` (`programs.step`), then `Emergency stop` (`programs.emergency`) and `Abandon cleanup` (`programs.cleanup.abandon`), with checkboxes `Trial run on the simulator` (`programs.dry_run`) and `Follow the step` (`programs.follow` - on by default, saved in `programs/follow`, highlights/scrolls current executing step in tree) in second row.

Status label beside buttons uses `programs.state.*`: `Ready` (`idle`), `Running` (`running`), `Paused` (`paused`), `Hold` (`hold`), `Stopping` (`stopping`), `Finished` (`finished`). Final outcome labels (`programs.outcome.*`): `Completed`, `Stopped by operator`, `Stopped with error`. Session tab suffixes while active: ` [running]` and ` [operator prompt]`.

Check the active session and the `Trial run on the simulator` box before pressing `F5`. Program shortcuts open `Program` in that session and use the same controls as the buttons. Use `F6` to pause, then `F10` for one step or `F5` to resume. `Shift+F5` requests a normal stop (Section 9.6).

`Run` button and resume after pause (`start_run` in `ProgramsArea`):

- In `IDLE` (`Ready`) or `FINISHED` (`Finished`): starts a fresh run (closes previous cleanup card via `acknowledge()` and clears error banner). If `Trial run on the simulator` is checked, runs trial mode (6.9); otherwise requires at least one open channel handle (if none, banner `Open an instrument session before running the program` - `programs.no_handles_reason`) and starts real run `controller.start(model, bindings, handles, dry_run=False)`. Preflight errors are displayed without starting exchange.
- In `PAUSED` (`Paused`): run/resume control calls `controller.resume()` to lift pause and apply queued parameter edits made during pause. Resume runs preflight on edited parameters - invalid new values keep pause from lifting into a broken state.

`Pause` button calls `controller.pause()`: stops launching new main-flow steps and enters `PAUSED`; an already in-flight instrument transaction is finished to reply or timeout through transaction drain so pausing is safe. Monitors with `during_pause=True` keep polling and operator prompts remain answerable.

`Step` button (`step_once()`, `StepOnceCommand`) executes exactly one step and returns to/stays in `PAUSED` awaiting next operator step; `single_inflight` prevents starting a second step while the previous exchange is still active. `Follow the step` highlights current position.

Soft `Stop` vs `Emergency stop` and pressing `Stop` again (`ProgramRunner._ev_stop` and `_begin_stop`):

- `Stop` (`emergency=False`): if a `send` step has an in-flight transaction (`_active.kind == "send"` and `req_id` is not `None`), runner does NOT cut the reply off mid-stream: sets `_stop_after_active = RunOutcome.STOPPED`, clears stack of not-yet-started steps (`self._stack.clear()` so no new main steps start), and waits for current transaction to finish or hit its normal timeout. It then immediately begins role cleanup (`_begin_cleanup` with `STOPPED` -> `Stopped by operator`). With no active exchange, stop enters cleanup immediately.
- `Emergency stop` (`emergency=True`): cancels active work IMMEDIATELY without waiting for current reply, sends `Cancel` for pending transactions on all bound sessions, clears active monitor requests (`req_id = None`, `deadline_ns = None`), and ENTERS ROLE CLEANUP COMMANDS. `emergency=True` changes how pre-cleanup active transactions are handled, NOT whether cleanup runs: cleanup still runs so safe commands like `lamp_off` are still attempted.
- Pressing `Stop` again while already in `STOPPING` is IGNORED by the runner (rule E25: a second stop never abandons cleanup halfway). The ONLY way to interrupt a running cleanup block is the separate `Abandon cleanup` button with explicit risk-confirmation dialog.

`Hold` state (`RunState.HOLD`, status `Hold`, log `program.hold.entered`) is entered when:

- a step fails and its `on_error` (or `fault_policy.on_step_error`) is `hold` - including monitor `monitor_misses`, `skew_exceeded` with `hold` policy, prompt timeout `on_timeout: "hold"`, and `Settle` timeout with `on_error = hold`;
- channel disconnect occurs on a bound session (`reconnecting`/`failed`/`stuck`/`closed`) and `fault_policy.on_disconnect` is `hold` (default);
- note distinction: a guard with `action: "pause"` runs `PauseCommand` into `PAUSED`, whereas error policies with `hold` enter `HOLD` with decision panel and hold deadline;
- while already in `HOLD`, if `hold_timeout_ms` (default `600000` ms) expires, `on_hold_timeout` runs (default `stop` = stop with cleanup) and `program.hold.timeout` is logged. Re-entering `HOLD` from an existing `HOLD` preserves the original held step and original hold deadline - a secondary failure while waiting never extends the timer indefinitely.

In `HOLD` the `Program hold` panel (`programs.hold.title`) appears with:

- `Reason: {reason}` and context `Role {role}, step {step}`;
- countdown `Stop with cleanup in {seconds} s`;
- decision buttons with exact EN labels:

| Button (EN) | Runner decision and when to use |
| --- | --- |
| `Retry step` | `HoldChoice.RETRY`: re-runs the held step with current parameters (including values edited during pause/hold). Use after removing temporary cause (e.g. device reconnected and answers again). |
| `Skip step` | `HoldChoice.SKIP`: skips problem step and continues with next step (skip is recorded in journal, never hidden). For non-critical readings when subsequent steps do not require its value. |
| `Stop with cleanup` | `HoldChoice.STOP`: finishes program as stopped and immediately runs role cleanup blocks (switching lamps off, resetting setpoints to safe point). Safest choice on unclear bench fault when no need to repeat reading. |
| `Reconnect` | Requests manual reconnect of session bound to role (`reconnect_session_for_role`). When session reopens in hold, event `program.hold.reconnected` displays message telling operator to retry the step to continue. Reconnecting the socket alone does NOT auto-resume held step - operator must then press `Retry step`. |
| `Rebind and retry` (with combo `Select a session` - `programs.hold.choose_session`) | Rebinds role to chosen new session and on success retries step. Checked twice: role state must be `HOLD` and role must be bound, and target session must pass role protocol compatibility check. Success shows feedback `Role {role} rebound to session {session}.` and journal event naming old and new sessions; monitors of role are rebound too. Failure leaves program in `HOLD` and shows `Role {role} cannot be rebound: {reason}` - common causes: target session has a different/incompatible protocol open or channel not open, or role is not in hold. |

If auto-reconnect did not bring session back within `fault_policy.reconnect_wait_ms`, a notification about reconnect time expiry is shown and program waits for your choice (`Reconnect`, `Rebind and retry` to a healthy session, or `Stop with cleanup`). Remember D16: an in-flight transaction broken by link loss (`disconnected`) is never auto-retried by the runner - retry after inspecting the instrument is an explicit operator choice.

Manual sends during `Pause` and `Hold` (D5) - what exists and where available. Core runner and run service have a tested mechanism `send_manual(role_id, command_id, params, timeout_ms=..., expect_response=...)` on `ProgramRunService` / `ProgramRunController` (gated by `can_send_manual(role_id)` returning `True` only in `PAUSED` or `HOLD` with an open bound channel): it sends through the program's existing `Lease` and session FIFO (`handle.send_manual(...)`) so manual frames never interleave bytes with step frames, and logs `program.hold.manual_send`.

The `ProgramsArea` panel has no button for manual commands. A Python host can call `controller.send_manual(...)` through `ProgramRunController` in `packages/ui/src/protobench_ui/application/experiment_editor_run.py`. While the program owns a session, including during pause and hold, `ChannelSession.manual_allowed` is `False`. The `Terminal` shows `Another owner already holds this session's lease.` and disables `Send` to protect the measurement. Choose the appropriate action below.

- use the hold panel decisions (`Retry step`, `Skip step`, `Rebind and retry`, etc.) and parameter edits on pause;
- for full manual service intervention, stop the program cleanly (`Stop` or `Stop with cleanup`) and wait for cleanup to finish - after leaving active run the session lease is released and terminal `HEX` sending works again;
- for manual commands to a DIFFERENT device/port not used by the program, open a separate session tab for it: leases are per session, so other tabs send normally from terminal while first program is paused.

### 6.8 Role cleanup and safe state

<a id="sec-cleanup"></a>
A role cleanup block (`CleanupBlock` on `role.cleanup`) is the guaranteed stage returning physical instruments to a safe state. Its fixed row label in the step tree is `Cleanup block` with note `Always runs after completion, stop, or error.` (`programs.cleanup.fixed_note`). It is part of the fixed role plan, not a removable user step.

When and how cleanup executes (`_begin_stop`, `_begin_cleanup`):

- Triggered on normal completion (`completed`), operator soft stop (`stopped`), emergency stop, stop-on-error with policy `stop` (`failed`), hold timeout with `on_hold_timeout` `stop`, guards `stop` and `emergency_stop`, and monitor miss budget when policy is `stop`.
- Before cleanup commands, runner cancels outstanding transactions on all bound sessions (`Cancel`) and resets open monitor requests (`ms.req_id = None`), auto-reconnect deadlines, and hold timer. New main-program and background monitor requests no longer launch during cleanup.
- Per-role decision and `not needed` verdict: if a role has NO `cleanup` block (or empty `steps`) OR the program never sent a single command to any instrument during this run (`not self._sent_any` checked in `_begin_cleanup`), role immediately gets `not needed` (`CleanupVerdict.NOT_NEEDED`, code `not_needed`) and nothing is sent to it - avoiding pointless device actuation when the bench was never energized by the run.
- Roles whose session is unbound or not connected to an open channel at cleanup time get `device unreachable` (`CleanupVerdict.NOT_REACHABLE`, code `not_reachable`) WITHOUT hanging forever on send (logs unreachable event) and role is marked `unsafe` in summary because safe state could not be confirmed programmatically.
- Role cleanup blocks are grouped by integer `stage` (`1` to `16`, `MAX_STAGE = 16`, default `1`). Stages execute strictly in ascending order. Within one stage, blocks of different roles run IN PARALLEL with independent cursors and deadlines, each bounded by its own `deadline_ms` counted from start of its stage. A hung or silent device in one role never delays another role's lamp-off in the same stage beyond that role's `deadline_ms`, nor delays transition to the next stage longer than its own `deadline_ms`. Total worst-case cleanup duration is the sum of maximum active `deadline_ms` per stage. Progress shows `Cleanup stage {stage} of {total}` (`cleanup.stage_progress`).

Allowed step kinds inside one cleanup block are ONLY three (`experiment.cleanup_kind` / `program.error.cleanup_step`): `send` (`Send command`), fixed `wait` with literal `duration_ms` (`Wait` for exact milliseconds - `until` conditions are forbidden inside cleanup so cleanup cannot hang on an unpredictable condition), and `log` (`Log message`). Loops, parallel branches, `if`, or commands on another role are forbidden: every `send` inside a role's cleanup must address THAT role itself (`experiment.cleanup_role`). In cleanup `params_expr`, only variables with an initial value and no field/dotted references are allowed (`experiment.cleanup_variable` - also forbids variable names containing a dot or `initial` of `None`).

Exact worst-case duration formula at preflight (`_cleanup_send_worst` summed over steps):

- for `send` with `await_mode != "none"`: contribution is `timeout * (max(0, retries) + 1)` ms where `timeout` is resolved send timeout (step -> role -> protocol) and `retries` is step's extra retry count;
- for `await: "none"` send: preflight worst-time contribution is `0` ms (bytes still go out physically via queue, but reply is not awaited);
- for fixed `wait`: contribution `duration_ms` ms; for `log`: `0` ms;
- sum `worst` must be `<= deadline_ms` of cleanup block, else preflight error `experiment.cleanup_deadline`. Example: `set_point` to safe `target = 0` with role timeout `300` ms and default `retries` = 0 gives `worst = 300 * (0 + 1) = 300` ms, comfortably inside `deadline_ms = 2000` ms in Section 11.3 example. For several cleanup steps sum their worst times sequentially and give `deadline_ms` generous headroom for queue delivery (in UX35 one `lamp_off` step with `response_timeout_ms` 1000 ms, `retries` 0, and `deadline_ms` 5000 ms has worst budget 1000 ms well inside 5 s).

Cleanup result card (`Cleanup result` / `programs.cleanup.title` on `cleanup_panel`) appears after cleanup stages finish:

- one line per role `Role {role}: {verdict}` (`cleanup.line`) where `{verdict}` is one of four localized values from `programs.cleanup.verdict`:
  - `completed` (code `done`) - role cleanup ran and required commands were confirmed;
  - `failed` (code `failed`) - cleanup commands failed or exceeded `deadline_ms` (log notes role cleanup execution failure);
  - `device unreachable` (code `not_reachable`) - role had no reachable open channel at cleanup time, commands did not reach device;
  - `not needed` (code `not_needed`) - role had no cleanup block or no command was sent before stopping.
- overall summary: if all roles are `done` or `not_needed`, shows `Cleanup completed for all roles.` (`cleanup.summary_ok`). If ANY role has another verdict, shows warning summary that cleanup was not completed for all roles and that instruments must be checked and brought to safe state manually, plus unconfirmed commands line per role (`Role {role} unconfirmed commands: {commands}`).
- button `Acknowledge` (`programs.cleanup.ack`) hides the result card after you have read the verdict and, if needed, physically checked the instruments.

Force-abandoning a hung cleanup (`Abandon cleanup` / `programs.cleanup.abandon`) is enabled during cleanup stage. Clicking it does not silently kill the thread: a non-modal confirmation dialog titled `Abandon cleanup?` (`cleanup.abandon_title`) opens with warning:

> `Instruments may remain in an unsafe state and remaining cleanup commands will not be executed. Confirm only if you can bring the bench to a safe state manually.`

The dialog offers destructive confirm button `Abandon cleanup` (`cleanup.abandon_confirm`) and `Cancel`. Only confirmation emits `AbandonCleanupEvent` and ends wait on hung cleanup (marking unconfirmed commands and role outcomes in journal so they do not look safely finished). Use it ONLY when you know why cleanup is stuck (e.g. instrument mains power is already switched off or cable pulled) and you are ready to bring bench energy sources to a safe state physically yourself.

Designing safe `lamp_off` blocks:

1. Place dangerous-actuator off command (lamp, heater, dump valve) in TWO layers: last step of normal program AND inside `role.cleanup`. Normal finish switches off cleanly right away, and on send failure, cancel, or missing reply runner still reaches cleanup and retries safe shutdown.
2. Safety command should be idempotent (sending `lamp_off` to an already-off lamp is harmless) and not require waiting for a complex unstable measurement. If it has a simple ACK reply, give role a reasonable `response_timeout_ms` and consider a small explicit `retries` (e.g. `1` extra attempt with `deadline_ms` sized for `2 * timeout` worst budget) so cleanup can retry `lamp_off` on a single lost frame rather than giving up after one attempt. Check preflight's computed `worst` and leave queue margin.
3. For devices with several independent hazardous aggregates, split shutdown commands across stages `stage`: stage `1` cuts heat and power across all roles in parallel immediately, stage `2` releases pressure or resets setpoints afterwards - one silent channel never delays stage `1` of other roles.

### 6.9 Trial run and time scale

<a id="sec-dry-run"></a>
On `Program` tab there is checkbox `Trial run on the simulator` (`objectName` `programs_dry_run`) on the second toolbar row. To run a trial, check it and press `Run` in the `Program` toolbar (`start_run` checks `self.dry_run.isChecked()`).

Exact behaviour in the standard main window on master (verified in `ProgramsArea.start_run` and `_start_virtual_dry_run`, and absence of `set_dry_run_handles` calls in `main_window.py`):

- `ProgramsArea` supports an internal `self._dry_handles` dict (simulator session handles that an embedding host could set via `set_dry_run_handles(...)`), but standard `MainWindow` never calls that method - `_dry_handles` stays empty `{}`. Therefore checking `Trial run on the simulator` in the standard window calls `_start_virtual_dry_run()`, which executes a deterministic run of the document on virtual clocks via `DryRunDriver.run_document(...)` WITHOUT connecting to a real or network device server and WITHOUT physical ports. Read that literally: despite the checkbox label mentioning simulator, the window today runs a virtual logic-execution model (simulated runner responses), NOT wire frames with a W20/W30 network server. To verify real protocol frame exchange with an instrument, use the built-in UX35 server on `127.0.0.1` (or your server from Chapter 5) and run a real program with a connected `TCP client` to that server.

What `DryRunDriver` actually does (`domain/program/runner.py`):

1. Checks static document issues (`static_issues()`): if `Level.ERROR` issues exist, trial run does not start and banner lists those errors. Driver builds a virtual binding map using `role.id` in place of unassigned session IDs, so physical open channels are NOT needed - you can trial-run before connecting any cables. `RunnerPreflightError` on virtual start (missing step timeout, invalid loop period, parallel conflict) is shown as a problem list; an unexpected execution failure shows `Trial run could not complete: {reason}` (`programs.dry_failed`).
2. Runs synchronously in the calling function on virtual time scheduler: no channel threads or network waits. Virtual timers jump straight to next scheduled wake-up or simulated reply instant, so a loop with 10 virtual minutes of pauses and dozens of periodic polls completes in fractions of a real second on PC.
3. Modelled responses in built-in trial mode:
   - a command expecting a response (`expect_response=True`) gets a simulated response after virtual delay `latency_ms` (default `5` ms in `DryRunDriver`);
   - response field values without a custom `responder` get driver-generated placeholder values: fields referenced by series sources (`SeriesSource`) default to value `1` (`_fields_by_cmd` initialization). They are NOT real physical temperatures or voltages of your device, so `if` conditions depending on real measured voltage follow the branch corresponding to these default test values;
   - for an active `Wait for frame` step driver schedules a synthetic frame event with fields `{"ok": 1}` at the nearest virtual instant (no later than step deadline) so subscription logic is tested deterministically;
   - all `Operator prompt` steps are auto-answered immediately on the same virtual instant with `prompt_answer = True` (operator dialog does NOT pop up and never stalls batch trial runs - do not expect prompt popups during a trial run).
4. What user sees after trial run finishes:
   - program immediately reaches finished state (`_last_dry_result` stored, `_dry_run_completed = True`, `_ran_once = True`) and repaints;
   - cleanup result card fills with modelled role cleanup verdicts `result.verdicts` (`Cleanup result` card with `completed` etc. for roles);
   - notes line shows `Trial run result: {outcome}` (`programs.dry.done`), where `{outcome}` is localized `Completed`, `Stopped by operator`, or `Stopped with error`;
   - session tab gets suffix ` [dry run]` (`programs.tab.dry_suffix`) via `is_dry` so trial results are distinguished from real runs until dry-run flag is unchecked or a new real run starts (unchecking `Trial run on the simulator` resets completed dry-result flag).
5. Full Python API result is a `DryRunResult` dataclass with `outcome`, `journal` (tuple of semantic `JournalEntry` records with `seq` and virtual `run_ns` since run start - no PC wall time), `verdicts` (cleanup verdict map by role ID), `virtual_elapsed_ns` (virtual nanoseconds elapsed), and `wall_elapsed_ns` (modelled time scaled by `time_scale`, in ns). GUI displays outcome and verdicts.

Time-scale parameter `time_scale` is Python-API only (no GUI slider/field for it on panel). Constructor `DryRunDriver(..., time_scale=1.0)` and classmethod `DryRunDriver.run_document(document, *, bindings=..., time_scale=1.0, latency_ms=5, prompt_answer=True, max_ticks=200_000, responder=...)`:

- `time_scale` must be strictly greater than `0` (`time_scale <= 0` raises `program.error.time_scale` error);
- runner virtual clock advances by `virtual_delta` model time while scaled modelled wall time advances by `virtual_delta / time_scale` (`time_scale = 10` runs modelled schedule 10x faster). Journal timestamps `at_ns` and `run_ns` read virtual clock only, so step order, transitions, and journal contents of scaled and unscaled runs are IDENTICAL (`identical journal` contract). Verified on Section 11.3 experiment: at `time_scale = 1.0` `virtual_elapsed` = `610` ms and `wall_elapsed` = `610` ms; at `time_scale = 10.0` `virtual_elapsed` is still `610` ms while `wall_elapsed` = `61` ms (`610 / 10 = 61`), with 22 journal entries in both. `max_ticks` = `200000` guards against infinite tight loops (e.g. `loop` with empty zero-duration body and never-true exit).

For custom trial responses from Python (realistic field values or simulating device silence to test hold/retry branches), pass `responder` of type `DryRunResponder`: `responder(role, command_id, params, sent_at_ns) -> DryRunReply | None` returning `DryRunReply(values={...}, delay_ns=...)` with field values and optional delay in ns (`None` delay uses default `latency_ms`). Key testing technique: returning `None` from `responder` enqueues NO simulated reply for that request - modelling instrument SILENCE so driver reaches virtual step timeout and exercises `retries` and `on_error` / `HOLD` on pure virtual time.

### 6.10 Run logs and recovery

<a id="sec-journal-status"></a>
Press `Run` on the `Program` tab to start a real run. ProtoBench prepares its log before sending commands. If preparation fails, check the message on the tab, available disk space and write permissions. Pausing and resuming a run keeps the same log. Wait for `Run log saved` and the run ID before exporting. `Trial run on the simulator` creates no log or live plot samples.

ProtoBench groups logs by the path to the settings file. If you use `--settings-file`, reopen the same profile to find its runs. Each run has its own folder.

- Windows uses `%LOCALAPPDATA%/ProtoBench/runs/<profile>/<run_id>`.
- Linux uses `$XDG_DATA_HOME/ProtoBench/runs/<profile>/<run_id>`. The default base folder is `~/.local/share`.

The folder contains `journal.jsonl` with the experiment snapshot, events and measurements, `run.json` with run metadata and `recording.csv` with sample values and times. For a separate trace of the raw exchange, use `Start capture` in `Exchange`.

In `Exchange`, the `Save` button (tooltip `Save the log to a file`) saves the visible exchange records. To export measurements and events from a program run, use `File` -> `Run logs...`.

**Export a saved or interrupted run**

1. Open `File` -> `Run logs...`. After startup, ProtoBench checks this profile in the background and opens the window automatically if it finds interrupted runs. You can close it and return later. ProtoBench never restarts the program or deletes the source log during recovery.
2. Select a run by its ID and start time. Interrupted runs appear first. Runs still recording or saving stay hidden. Choose `Refresh` after saving finishes.
3. Choose `Export...` and select a parent folder outside the run storage folder. ProtoBench creates a subfolder named after the run ID. If it already exists, choose a different parent folder.
4. Wait for the result before closing ProtoBench. The export contains `rows.csv` and `long.csv` (UTF-8, comma separator), `run.json`, `experiment.json` and `journal.jsonl`. If the log was interrupted or damaged, check the recovery details in `run.json` for missing records. The original files stay in place.

**Read saved logs from Python**

`RecoveryScanner` and `read_journal` for reading and finding interrupted runs:

- `RecoveryScanner(data_root, *, max_line_bytes=4194304, max_read_bytes=536870912, max_corrupt_records=32)` scans run data folder with safe read limits (default max `4` MiB per line, `512` MiB total, and `32` tolerated corrupt records). Methods `scan()` and `recoverable_runs()` return `RunSummary` items including interrupted runs without clean final record that can be recovered/exported. Operates strictly inside its own `data_root` rejecting `..` and symlink path escapes (containment checks and non-overlap of sibling run folders).
- `read_journal(path)` reads `journal.jsonl` resilient to sudden power loss or `kill -9` mid-write. Damage diagnostics (`journal.recovery.*` keys):
  - incomplete last line (torn tail at write moment) - skipped without breaking the rest of file, with warning reporting skipped byte count (`torn_tail`);
  - corrupt individual line mid-file - reports line number and byte offset (`corrupt_line`), continuing up to allowed corruption limit (`damage_limit` with line number once cap reached);
  - broken `seq` sequence order - warning naming expected and actual sequence numbers (`seq_gap`);
  - overly long line (`line_too_large` with `{line}` and `{limit}`) or total read limit exceeded (`truncated_file` with stop byte `{offset}`) - reading stops safely at boundary keeping what was already read;
  - invalid journal header (`bad_header` - journal lacks valid header record); unreadable/invalid `run.json` manifest gives warning (`manifest_invalid`: could not read run.json, using journal instead) and recovery continues from journal contents itself.

Exporting a run folder from Python (`export_run` in `packages/storage/src/protobench_storage/recovery.py`):

```python
export_run(
    run,  # RunSummary | Path | str (path to run folder, or run_id together with data_root)
    *,
    data_root=None,
    dest_dir=None,
    new_dest_only=False,
    delimiter=",",
    bom=False,
    include_value_times=True,
    platform=sys.platform,
) -> ExportBundle
```

It runs file operations synchronously in the calling thread (call from a worker thread when used inside a GUI application). Source data is never altered:

- live `journal.jsonl` and `run.json` in source run folder are NEVER modified; symlinks in source or destination path are rejected (`ValueError` with path-escape key);
- destination folder is validated against allowed `data_root` containment (cannot export one run inside another run's folder or over another `data_root`, cannot overwrite unrelated protected files);
- `long.csv` combines the measurements in `recording.csv` and the journal. Each matching sample appears once. If the CSV stops early, the journal can supply the remaining measurements. Genuine repeated measurements are preserved.
- In `run.json`, `dropped_samples` counts drops reported by both writers. A sample dropped by one writer may still be present in the other file. When the export fills a gap or the CSV writer reports drops, the `recovery` section separates `journal_dropped_samples` and `csv_dropped_samples` and shows the number of measurements restored from the journal in `samples_from_journal`.
- The returned `ExportBundle` includes file paths, row and sample counts, `clean_finished`, `dropped_samples`, `samples_from_journal` and reading issues.

To export interrupted runs from Python, set `data_root` to a folder of inactive runs. The example uses `new_dest_only=True` to preserve existing exports.

```python
from pathlib import Path
from protobench_storage.recovery import RecoveryScanner, export_run

data_root = Path("run_data")
out_root = Path("run_exports")
out_root.mkdir(parents=True, exist_ok=True)

scanner = RecoveryScanner(data_root)
for summary in scanner.recoverable_runs():
    dest = out_root / summary.run_id
    bundle = export_run(summary, data_root=data_root, dest_dir=dest, new_dest_only=True)
    print(f"exported run_id={summary.run_id} clean={bundle.clean_finished} dropped={bundle.dropped_samples} issues={len(bundle.issues)}")
```

For a completed run, pass its folder directly to `export_run`. For example, `export_run(Path("run_data/my_run_id"), dest_dir=Path("run_exports/my_run_id"), new_dest_only=True)`. Only export a run after its writer has stopped.

<a id="sec-plots"></a>
## 7. Plots

In **Data**, choose a numeric reply field or a program series. If the list is empty, choose **Open terminal**, send a command with a numeric reply field and return to **Plots**. Click **Plot signal** for the first trace and **Add plot** for another. Further replies extend the trace. The session keeps up to 512 recent values for each of 128 fields before plotting. Switching protocols clears reply history.

Opening **Plots** displays a simple declared single-series graph against run time. A series source can specify `counted_csv` with `period_ms` and `samples` for an ASCII block containing the cumulative count followed by comma-separated samples, newest first. The first sample has count one. Overlap is discarded and incomplete capture is reported at the end of a completed run.

### 7.1 Plot area and settings panel

<a id="sec-plots-area"></a>
The plots area opens on the `Plots` work tab (`Alt+4` or `View` -> `Plots`). The rendering engine (`pyqtgraph`) is imported lazily when the first plot canvas is actually created (`add_plot_widget`), keeping startup and first paint of the main window fast.

Top button row of `Plots` area:

- **Add plot** adds the selected source to a separate canvas.
- `Export` (`plots.export`, tooltip `Export image, data or plot template` - opens modal `Plot export` dialog). On master this button is enabled (`self.export.setEnabled(True)`) and connected to `open_export_dialog`.
- `Cursor` (`plots.cursor`, checkable `check box`) - enables cursor value readout on the plot. When active, a readout line in format `t = {x}, y = {y}` (`plots.cursor_values`) shows coordinates along X (time or series-X value in X-Y mode) and Y.
- `Follow` (`plots.follow`, tooltip `Resume auto-scroll to the latest points` - button `plots.follow`) - resumes auto-scrolling to the newest tail after you dragged or wheeled back into earlier data. Distinct from `Auto-scroll` checkbox in the right settings panel (`lbl_auto_scroll`): toolbar `Follow` is a one-click jump-to-tail-and-follow command, whereas the checkbox edits model property `auto_scroll` and auto-scroll window in seconds.
- `Settings` (`plots.settings` check box, tooltip `Show or hide the plot settings`) - shows or hides the right-hand properties panel (`settings_panel`) of the active plot.

When the area has no canvases yet (or no series to show), an empty-state card is shown with heading `No series` (`plots.empty.title`), hint `Add a "Plot point" step to a program, or a series here.`, and button `Add series` (`plots.empty.action`). Note what `_on_empty_action` actually does: it calls `add_default_plot()` - creating a canvas with default series rather than opening a manual series-creation wizard dialog. Configuring series, X/Y sources, and expressions afterwards happens in right-hand `Settings` sections and `PlotsArea` methods.

Structure of right settings panel (`PlotSettingsPanel` in `packages/ui/src/protobench_ui/presentation/plots/panel.py`) - sections created via `_box_into` with `plots.sec_*` titles:

1. `Title` (`sec_title`) - title text and visibility;
2. `Axes` (`sec_axes`) - axis titles, units, scales, ranges, and second Y axis;
3. `Grid` (`sec_grid`) - major and minor grid;
4. `Fonts` (`sec_fonts`) - font family, size, bold/italic for title, axis titles, tick labels, and legend;
5. `Curves` (`sec_signals` - EN heading is `Curves`, not `Series`) - curve selector, colour, marker, line width/style, end label, visibility, and curve Y axis;
6. `Legend` (`sec_legend`) - legend visibility, frame, background, and position;
7. `View and auto-scroll` (`sec_view`) - auto-scroll, auto-scroll window, mouse pan, and wheel zoom;
8. `Export` (`sec_export`) - `Image background` selector (`White (for print)` default or `As on screen`);
9. `Template` (`sec_template`) - save and apply plot appearance templates.

Below the appearance sections is also the binding and alignment group `Alignment and series binding` (`sec_alignment`) with fields for role, X source, Y series, alignment method, max gap and row skew limits, and `Apply series binding` button (`plots.apply_binding`).

**Live measurements.** After a real run starts, open `Plots` in the same session and press `Plot`. Each new plot selects the next program series in document order. Existing time-axis curves receive numeric samples when their role and series ID match. Time is measured in seconds from the start of the log. The next real run clears the previous buffers for bound curves. Export a previous run through `File` -> `Run logs...` (Section 6.10).

To check a missing curve, verify the role, series and `Plot point` step in the program. Inspect the `Variables` table and the `Decoded` column of `Exchange` for incoming values.

Below is a plot canvas with open axes/grid settings panel in `Dark` theme:

![Plot canvas and settings panel in Dark theme](screenshots/en/dark/plots.jpg)

### 7.2 Series, X axis, and derived series expressions

<a id="sec-plot-series"></a>
`Curves` section and `Alignment and series binding` control which points are drawn on which curve and against which X values.

In `Curves`, first select the curve to edit in combo `Curve` (`plots.lbl_curve`). For the chosen curve (`CurveSettings` in `domain/plot_settings.py`) are available:

| Label (EN) | Property and behaviour |
| --- | --- |
| `Curve colour` | Colour choice: `Automatic colour` (`plots.color_auto` - uses palette colour from current theme by slot `color_slot`) or explicit palette slot `Palette colour {n}` (`palette_slot` - theme palette colours by slot number). Theme palette has exactly `8` distinct hex colours (`series_1`..`series_8` tokens; palette error states palette must contain 8 different hex colours). Custom colour validated in `#RRGGBB` format (7 characters with `#` and 6 hex digits, error `A colour must be written as #RRGGBB` - `plots.err.bad_color`). |
| `Line width` | Curve line width in screen points (`plots.lbl_curve_width` -> `Line width`, bounded numeric setting from `plot_settings`). |
| `Line style` | Four line styles (`plots.style_*`): `Solid`, `Dashed`, `Dotted`, and `Dash-dot`. |
| `Marker` | Point marker shape at data vertices (`plots.lbl_curve_marker`): `No marker`, `Circle`, `Square`, `Diamond`, `Triangle`, `Cross`. Default marker size in model is `6.0` (`marker_size`). Helpful to distinguish similar lines or overlaid runs. |
| `Show end label` | Checkbox showing text label next to the last point of the series (`end_label`). |
| `Curve visible` | Visibility of this curve (`visible`) - temporarily hide one curve without deleting its settings or affecting other curves. |
| `Curve Y axis` | Y scale assignment: `Left` (`axis_left`) or `Right` (`axis_right`). `Right` takes effect when second Y axis is enabled (7.3). |

`Legend` section options: `Show legend` (`lbl_legend_visible`), `Legend frame` (`lbl_legend_frame`), `Legend background` (`lbl_legend_bg`), and `Legend position` (`lbl_legend_pos`) with five positions (`plots.pos_*`): `Top left`, `Top right`, `Bottom left`, `Bottom right`, and `Above plot`.

X-axis modes and series sources. In `Alignment and series binding` (and `PlotSettings.x_mode`, default `"time"`): labels `X axis mode` (`lbl_x_mode`), `Role` (`lbl_role`), `X source` (`lbl_x_series`), `Y series` (`lbl_y_series`), plus binding button. Three X modes (`plots.x_mode_*`):

- `Run time` (`x_mode_time` / code `time`, default): X is time in seconds relative to run/series start (timestamps `t_s` anchored to start; default source label `Program run time` - `x_source_time`).
- `Absolute time` (`x_mode_absolute`): X axis shows absolute timestamps rather than time-since-start (useful for aligning with external dated event logs).
- `Another series (X-Y)` (`x_mode_series`, `x_mode` code `"series"`): horizontal X values come from selected X-source series (`X source` combo) and vertical Y values from `Y series` combo bound to chosen `Role`. Enables current-voltage curves (I vs V), absorbance vs temperature (`A` vs `bath_temp_c`), and cross-role X-Y plots where X is measured by one instrument (e.g. thermostat) and Y by another (e.g. photometer). Since values from different roles are sampled at different instants, series alignment method (`lbl_alignment_method`) aligns them at matching points (7.4).

`Apply series binding` button (`plots.apply_binding`, tooltip `Add or update the Y series and set the X source using the selected alignment method.`): commits chosen role, X source, Y series, and alignment method into active plot model - adding a new curve or updating existing Y binding immediately rather than waiting for window reload. Manual curve settings changes commit via `commit_settings` / `set_plot_settings` into plot-settings undo stack with undo label `Edit plot settings` (`plots.undo_edit`).

Expressions and derived series (`expression` / derived series). A series can be defined either by direct response-field reference (`SeriesSource(role, command, field)`) or by a safe `expr` expression in `Series.expression` (and `role_expressions` in document - `Expressions` section `plots.role_expressions`). Classic example: converting transmittance to optical absorbance with `-log10` formula such as `-log10(t)` or `-log10(t / t0)` for transmittance `t`.

When feeding `LivePlotAlignment` or batch series view (`packages/ui/src/protobench_ui/application/plot_series.py`), a derived series is computed on already-aligned input values:

- missing or unresolved base series `base` gives `plots.err.derived_base` (`Base series {series} not found for the derived series`);
- unresolved input series for expression gives `plots.err.derived_input` (`Input series {series} not found for the derived series`);
- invalid syntax, unknown names, or exceeded `expr` limits give `plots.err.derived_expr` (`The derived series expression is invalid or exceeds its limits`), or for general series expression `plots.err.expression` (`The series expression is empty or invalid`). Expressions are compiled once and cached (`_D_compiled` caches compiled `Expression` and `Limits` rather than recompiling per point).
- In live `LivePlotAlignment`, derived curves are computed from finalized aligned inputs and extend monotonically in time. If at a point expression yields a non-finite value (`NaN` or infinity, e.g. `log10` of negative value early in run) or non-number, that point is silently dropped and counted in `dropped_samples` - it never raises into UI or draws an infinite vertical spike.

### 7.3 Axes, ranges, grid, and second Y axis

<a id="sec-plot-axes"></a>
`Title` and `Axes` sections control scales and ranges. Exact field labels (`plots.lbl_*`):

- `Title` section (`sec_title`): `Show title` (`lbl_title_visible`) and `Title text` (`lbl_title`). Default title `Current plot`.
- `Axes` section (`sec_axes`): `X axis title` (`lbl_axis_x`, default `Time` - `axis_time`), `Left Y axis title` (`lbl_axis_y`, default `Value` - `axis_value`), `Right Y axis title` (`lbl_right_axis`), `X axis unit` (`lbl_x_unit`), `Y axis unit` (`lbl_y_unit`), and `Right Y axis unit` (`lbl_right_y_unit` - unit label shown on right axis when enabled).

Scales and ranges are chosen independently for X and Y (linear time with logarithmic magnitude or vice versa):

| Label (EN) | Options and meaning |
| --- | --- |
| `X axis scale` (`lbl_x_scale`) and `Y axis scale` (`lbl_y_scale`) | `Linear` (`scale_linear`) or `Logarithmic` (`scale_log`). Negative and zero values are mathematically undefined on log scale: data must be strictly positive, otherwise points do not display or axis degenerates - never enable log scale for a series that can reach `0` or below. |
| `X range mode` (`lbl_x_range_mode`) and `Y range mode` (`lbl_y_range_mode`) | Three options (`plots.range_*`): `Auto` (`range_auto` - bounds chosen automatically from visible-window data), `Fixed` (`range_fixed` - manual bounds that do not drift), and `Rolling window` (`range_follow` - window slides with incoming points at fixed width). |
| Numeric bound fields | In `Fixed` mode `X min` (`lbl_x_min`), `X max` (`lbl_x_max`), `Y min` (`lbl_y_min`), and `Y max` (`lbl_y_max`) apply. Values must be finite (`bad_number` on `NaN`/`inf` in string settings input) and lower bound must be below upper (`bad_value` out of range). |
| Follow-window fields | For rolling/follow tracking `X follow (s)` (`lbl_x_follow`, time window width in seconds) and `Y follow (s)` (`lbl_y_follow` - label kept literally as in dictionary even for span along Y). |

`Grid` section (`sec_grid`): `Major grid` checkbox (`lbl_major_grid` - on by default on standard canvas), `Minor grid` (`lbl_minor_grid`), `Minor grid spacing` (`lbl_minor_spacing_mode` - combo with `Auto` etc.), and `Minor grid step` (`lbl_minor_spacing_value` - numeric minor spacing value shown with fixed decimals such as `2.0000` on panel).

`View and auto-scroll` section (`sec_view`):

- `Auto-scroll` (`lbl_auto_scroll`) - automatic window following of new points;
- `Auto-scroll window (s)` (`lbl_auto_scroll_window`) - auto-scroll time window width in seconds (`PlotSettings.auto_scroll_window_s` default `30.0` s);
- `Pan with mouse` (`lbl_pan`) - allows mouse drag panning to inspect older history (uncheck to prevent accidental drag from disturbing chosen view);
- `Zoom with mouse wheel` (`lbl_zoom`) - allows mouse-wheel zoom on the plot. Manual viewing backwards while auto-scroll is active pauses following (or `Follow` button on top toolbar jumps back to tail and resumes following). `Cursor` measurements on toolbar work independently of auto-scroll.

`Fonts` section (`sec_fonts`) configures four independent targets via font target selector: `Title font` (`font_target_title`), `Axis title font` (`font_target_axis`), `Tick font` (`font_target_ticks`), and `Legend font` (`font_target_legend`), each with `Family` (`lbl_font_family`), `Size` (`lbl_font_size`), `Bold` (`lbl_bold`), and `Italic` (`lbl_italic`). Axis and legend colours come from theme tokens so contrast is preserved.

Second Y axis and UX warning. In `Axes` group row `Second Y axis` (`lbl_second_y`) has button/checkbox `Enable second Y axis` (`second_y_button`). Model fields: `second_y_enabled` (default `False`) and `second_y_confirmed` (default `False` - records explicit user confirmation of dual-scale risk). `enable_secondary_y_axis(..., confirm=False)` asks confirmation dialog (`_confirm_second_y`/`_request_second_y`) when `second_y_confirmed` is not yet set.

Dialog/warning title is `Second Y axis on one plot` (`secondary_y_warning_title`) and text warns that two Y scales on one plot are easy to misread, that stacked separate plots sharing an X axis are clearer, and to enable a second Y axis only if really needed. Follow that advice: first consider separate stacked plots with shared X (`Plot` button stacks canvases with common X), and enable second Y only when a physical correlation on one frame is genuinely clearer. After enabling, set desired curves' `Curve Y axis` to `Right` and fill `Right Y axis title` and `Right Y axis unit` (e.g. dimensionless absorbance `A` on left, temperature in `C` on right) so readers know which curve belongs to which scale.

Configured plot appearance (title, axes, scales, ranges, colours, styles, alignment, and curves) is saved in settings facade as last look (`plots/default_look` and `plots/last_template`): on next start plot area schedules deferred restore after first window paint (`restore_last_look`, `_schedule_restore_timer`) so restoring canvases never delays initial window paint speed. Panel settings edits support undoing the last change (`packages/ui/src/protobench_ui/presentation/plots/undo.py`, label `Edit plot settings`, `Ctrl+Z` when plot settings context has undo focus).

### 7.4 Series alignment, hold-back, and run overlays

<a id="sec-alignment"></a>
When X and Y series are sampled at different times, arrive from different roles (different channels/sessions), or are written by different program steps, simply connecting their points in arrival order draws false loops and phase lags. Series alignment to base-series time points solves this (`domain/alignment.py` and incremental `packages/ui/src/protobench_ui/application/plot_series.py`).

`Alignment and series binding` section (`sec_alignment`) contains:

- `Alignment method` combo (`lbl_alignment_method`, tooltip explaining alignment to base timestamps per ES 5.5);
- `Max gap (ms)` (`lbl_max_gap_ms` - max time gap in ms; special label `Auto` - `max_gap_auto`, with tooltip explaining `Auto` uses three times the larger of the two nominal series periods);
- `Max row skew (ms)` (`lbl_max_row_skew_ms` - max spread of measurement times within one row in ms; special option `Off` - `skew_off` disables skew check; tooltip explains this);
- checkbox `Same record step (rows auto)` (`lbl_same_record_step` - indicates both values were recorded by the same `record` step so `auto` picks `rows`);
- checkbox `Mark rows exceeding skew limit` (`lbl_show_skew_markers` - shows markers on points where skew exceeded limit);
- checkbox `Show dropped point count` (`lbl_show_dropped_count`) - displays counter `Dropped points: {count}` (`plots.dropped_count`).

Five method values (`ALIGNMENT_METHOD_CHOICES` = `auto`, `rows`, `linear`, `hold`, `nearest`) with exact panel labels (`plots.align_*`) and exact `domain/alignment.py` algorithms:

| Method code | Panel label (EN) | Exact algorithm |
| --- | --- | --- |
| `auto` | `Auto (rows or linear)` | Resolves to `rows` when `same_record_step` is True (and for run journal when base and value series were recorded by the same `record` step), otherwise `linear`. Practical default without choosing method manually. |
| `rows` | `By row (rows)` | Joins values STRICTLY by `row_id` (`int` or `str`), NOT comparing timestamps to compute values. Every point must carry `row_id` - else config error `The rows method requires a row_id on every data point` (`plots.err.missing_row_id`: missing `row_id` message). If one `row_id` occurs multiple times in X, first X reading with that `row_id` is used (deterministic). Designed for X and Y values recorded in one measurement row of one record step. |
| `linear` | `Linear interpolation (linear)` | For base time `u` strictly between two adjacent distinct X timestamps `t_i < u < t_{i+1}`, linearly interpolates between last X sample at `t_i` and first at `t_{i+1}` ONLY IF gap width `t_{i+1} - t_i <= max_gap_ms` (larger gap drops point rather than inventing data across missing measurements). Division by zero excluded by distinct-neighbour check and `max_gap_ms` bound. |
| `hold` | `Previous value (hold)` | Zero-order hold: for a `u` that is not an exact node, takes latest X sample with `t_i <= u`, but ONLY if sample age `u - t_i <= max_gap_ms`. If no X sample in immediate past within `max_gap_ms` exists, point is dropped rather than stretched across a huge time hole. |
| `nearest` | `Nearest value (nearest)` | Finds X sample minimizing `abs(t_x - u)` (ties broken in favour of earliest time index), accepting it only if distance is at most `max_gap_ms`. |

Strict additional rules for all time-based methods (`linear`, `hold`, `nearest`) guaranteeing no data fabrication:

- Exact node `u` (base timestamp exactly present among X timestamps): k-th base reading at time `u` (0-based occurrence index `k` among equal timestamps) pairs with k-th X sample from group of X samples at `[t] == u`. Hence aligning a series with itself (`align(X, X)`) returns X unchanged even with duplicate timestamps. If occurrence `k` exceeds group size of X, deterministic fallback is last X sample of group for `linear`/`hold` and first for `nearest`. Value at exact node always equals one of actual X values at that instant.
- NO extrapolation EVER outside X's time span (`no extrapolation ever`, ES 5.5 / W34 principle): base time `u` must lie inside closed span `[t_min, t_max]` of first and last valid X times. Base points with `u < t_min` or `u > t_max` are dropped with reason `outside_range`. Tail of a live base-driven curve may briefly lag while waiting for next X point to cover that instant - every plotted value still rests on real X measurements.
- In streaming incremental mode base timestamps are expected non-decreasing: a base point with `t` less than maximum already accepted base time (`t < max preceding base t`) is deterministically dropped with reason `non_monotonic` (one out-of-order late base point never stalls subsequent normal points!). Non-finite base times or values (`NaN`/`inf`) are dropped immediately with reason `non_finite`; non-finite X timestamps are ignored and never widen `[t_min, t_max]`.
- Unknown method or negative/non-finite `max_gap_ms`/`max_row_skew_ms` in settings fails validation with `Unknown alignment method or invalid alignment parameter` (`plots.err.bad_alignment`).

Row skew `max_row_skew_ms` and skew markers. For rows produced by method (especially `rows` where pairing ignores time), actual time spread between source sample times used is computed: for a pair X and Y `abs(t_x - u_y)`, for a group `max(times) - min(times)`. If `max_row_skew_ms` is enabled (not `Off`) and skew exceeds limit, the row is FLAGGED `skewed` but KEPT in output (measurements are not silently discarded - you see they came from times far apart). With `Mark rows exceeding skew limit` enabled, those positions go into `skew_points` and are drawn with special markers on plot (`CurveAlignmentView` stores both `ys` and `skew_pts` for marker overlay). With skew `Off`, skew flagging is disabled. Exported `aligned` table also writes measured skew in numeric column `row_skew_ms` (8.3).

Live tail hold-back, stability of shown history, and memory compaction (`LivePlotAlignment`):

1. Only FINALIZED aligned points are emitted to canvas. A base point near the live tail is held in buffer until the horizon of known X samples (or proven `max_gap_ms` bound) determines whether an interpolation exists for `u` or point truly falls into an unbridgeable gap. This hold-back keeps already shown points from shifting on the next packet from another session and prevents network jitter between roles from causing false `dropped` losses.
2. Previously emitted output points are NEVER recomputed or moved when new data arrives - drawn history stays visually stable for the operator and new curve values extend to the right only.
3. Samples live in bounded ring buffers (`PlotSettings.max_points` default `50000` points per series - effective cap minimum of user `max_points` and `DEFAULT_MAX_POINTS_PER_SERIES`). When a long run exceeds retention window, history is compacted (`compact_window`) carrying over pending state and X horizon nodes so aligned output and dropped count match uncompacted operation without duplicates or false drops.
4. Panel `dropped_count` cumulatively counts ALIGNMENT losses only (outside X range, gap above `max_gap_ms`, non-finite or non-monotonic values, derived expression failures and derived input losses). Evicting oldest points from bounded on-screen ring storage to cap display memory is NOT added to alignment loss counter - two separate mechanisms kept distinct.
5. Updating plot settings rebuilds live alignment buffers only when an alignment-affecting field changed (method, gap, skew, X source, or curve list - signature `_live_alignment_signature`). Changing only curve colour, line width, font, or title never recomputes live buffers or clears a running plot. Raw accumulated source samples are never modified or resampled in place - alignment is a pure view over raw data.

X-Y plots between roles and multi-run overlays (`run overlays`). Method `add_aligned_plot(settings, data)` creates a canvas with explicit `PlotSettings` populated from full source arrays with alignment. Method `render_run_overlay(y_series, runs, *, x_series="", method="auto", same_record_step=False, title="")` overlays one series from SEVERAL separate runs onto ONE graph (e.g. today's run against yesterday's, or 5 repeats side by side):

- `runs` mapping `{run_id: {field_name: iterable of points}}` per compared run is passed in; series from different runs are NOT merged into one shared stream or aligned against each other;
- each run gets its own curve with palette colour slot `idx % 8` and circular `o` marker to tell lines apart, and legend label by localized template `{title} (run {run})` (`plots.overlay_label`), with `{title}` from `title` or series title and `{run}` = `run_id`;
- each curve tagged `source = run_id` (matching first element of `SeriesKey` tuple in store) so first run's data is never overwritten by second run's values when read from shared `SeriesStore`;
- in X-Y overlay mode (when `x_series` given), X of each run is aligned ONLY to the base Y series of THAT SAME run (`within the same run` docstring contract) - impossible to pair time of run 1 with Y value from run 3;
- overlay model created with `auto_scroll=False` so historical comparison does not auto-scroll, alignment method from `method`, and title `title` or default.

Overlay and batch operations are available through the `PlotsArea` Python API. For live time-axis curves, see Section 7.1.

### 7.5 Plot templates

<a id="sec-plot-templates"></a>
A plot template is a saved set of plot appearance and structure settings (axes, scales, ranges, curve styles and colours, alignment parameters, fonts, legend, and series references/names) WITHOUT measured data points or live values. Configure a bench plot once, save it as a template, and apply the same look to the next measurement or new session in a couple of clicks.

In right settings panel `Template` section (`sec_template`) there are:

- input field `Template name` (`lbl_template`, placeholder `Enter template name`);
- combo `Saved templates` (`lbl_saved_templates` - names already stored in settings library; when library empty button tooltip shows `No saved templates` - `plots.no_templates_reason`);
- four buttons in order:

  - `Save template` (`plots.template_save`) - saves current plot settings under name from `Template name` into template library in settings (`plots/template_00`..`plots/template_63` slots in `PLOT_TEMPLATE_SLOTS` and name index `plots/template_index`);
  - `Apply template` (`plots.template_load`) - applies template chosen in `Saved templates` (or named in input field) to current plot settings after full schema validation so a broken template cannot half-apply;
  - `Save to file...` (`plots.template_save_file`) - saves template to chosen `.json` file via dialog `Save plot template to file` (`plots.template_save_file_title`, filter `Plot template (*.json)`);
  - `Load from file...` (`plots.template_load_file`) - reads template from saved `.json` file via dialog `Load plot template from file` with same filter, validating whole template before applying.

Name rules and library limits (`packages/ui/src/protobench_ui/application/plot_templates.py` and `plots.err.*`):

- template name is non-empty string of at most `64` characters (`MAX_TEMPLATE_NAME = 64`), with no leading/trailing whitespace (`name == name.strip()`) and no path separators `/` or `\`; violation gives `Enter a short template name without path separators` (`plots.err.bad_name`);
- at most `64` templates stored in settings library (`max_templates` default `64`, bounded by 1..64 `PLOT_TEMPLATE_SLOTS`); saving a 65th NEW template gives `The limit of saved plot templates has been reached` (`plots.err.too_many_templates`). Save to `.json` file with `Save to file...` to archive templates externally or overwrite an existing template name;
- JSON size per settings slot limited (`MAX_SETTINGS_JSON_BYTES` = `55000` bytes) and max template file size on disk `MAX_TEMPLATE_FILE_BYTES` = `1048576` bytes (`1` MiB); JSON nesting max depth `MAX_JSON_DEPTH` = `32` levels (errors `The plot template exceeds the size limit` `too_large` and `The template data is nested too deeply` `too_deep`);
- file template is schema-versioned: unsupported version/schema gives `The plot template schema or version is not supported` (`plots.err.version`); missing required field gives `A required plot setting is missing` (`missing_key`); unknown settings key gives `The plot template contains an unknown setting` (`unknown_key` - strict key check catches typos); wrong value type gives `A plot setting has the wrong data type` (`bad_type`); out-of-range number gives `A plot setting is outside the allowed range` (`bad_value`); non-finite number gives `A numeric setting must be a finite number` (`bad_number`); unknown choice option gives `A setting has an unknown option value` (`bad_choice`);
- template integrity checks: corrupted stored template or internal name mismatch with list name gives `template_corrupt` error; missing requested name gives `template_missing`; malformed JSON gives `bad_json`; file read failure gives `load_failed`. Disk save does NOT silently overwrite an existing file of the same name: existing file produces `A template file with this name already exists` (`template_exists`) and save is refused without clobbering the old file (choose another file name in save dialog). To update a slot inside the settings library, save under that existing slot name in `Template name`.

Connection to `Plot export` dialog (`Plot template` segment). The third segment of modal export window is also about templates and contains two DIFFERENT actions that are easy to confuse:

- inside segment page are field `Template name` (`plots.export_template_name_label`, prefilled from current plot model title if known) and button `Save to library` (`plots.export_template_save_library`) - immediately saves template with this name into settings slot library WITHOUT opening a file dialog and shows status `Template saved: {name}` (`plots.export_template_saved`). Enabled when plot area was passed to dialog;
- pressing the shared footer button `Export` (`plots.export_submit`) while `Plot template` segment is active calls `_export_template_file()`: opens save file dialog `Save plot template to file` (filter `Plot template (*.json)`, default suggestion `<base name>.json` in last export folder; `.json` appended automatically if missing) and saves template TO FILE on disk. On success status line shows `Template exported: {path}` (`plots.export_done_template`) and `Open folder` button appears, and only last export folder is persisted (this action does NOT add the template to settings library slots).

To transfer a template between computers use export to a `.json` file and `Load from file...` (or copy JSON file into a shared bench methods folder) - template files are human-readable JSON and contain no connection passwords.

<a id="sec-export"></a>
## 8. Image and data export

### 8.1 The export dialog and its segments

<a id="sec-export-dialog"></a>
Open `Plot export` with `Export` at the top of `Plots` to save data from the plot. The dialog can also be opened from Python for a saved run folder (`source_preset="run"` and `run_dir`). To export a saved run directly in ProtoBench, use `File` -> `Run logs...` as described in Section 6.10.

First form row is label `What` (`plots.export_what_label`) and three mutually exclusive toggle buttons (`setCheckable` in exclusive auto-group, so active segment stays highlighted and you cannot select two at once). Three segments in fixed order:

1. `Image` (`plots.export_image_tab`) - snapshot of plot in PNG, SVG, or PDF. Default first segment for `plot` source (`initial_segment or "image"`).
2. `Data` (`plots.export_data_tab`) - tabular export to CSV or XLSX. Note naming change in approved design: segment is localized simply `Data` (RU `Данные`), while format choice `CSV`/`XLSX` lives inside segment under `Data format` combo. Default segment for `run` source.
3. `Plot template` (`plots.export_template_tab`) - save template to settings library or `.json` file (Section 7.5).

Below segment page stack are progress and footer controls:

- background job progress bar (`QProgressBar`), percentage string `Exporting: {pct}%` in EN (RU template `Экспорт: {pct} %` has a space before `%`, EN has none), and job cancel button `Cancel` (`export_cancel_job`);
- operation status/result line with accessible name `Export status` (`plots.export_status_label`), printing plain-text success or failure;
- button `Open folder` (`plots.export_open_folder` = `Open folder`) - appears after successful operation and opens folder of saved file/bundle in OS file manager;
- bottom-right confirm button `Export` (`plots.export_submit` = `Export` - note on `Plots` toolbar button is also `Export` in EN, while in RU toolbar is `Экспорт` and dialog submit is `Экспортировать`) and `Cancel` (`plots.export_cancel` = `Cancel` - closes dialog normally).

Cancel and error behaviour:

- `Escape` cancels dialog with zero side effects: never starts a save and never writes changed dialog selections to settings (`Escape` = Cancel without persisting settings). While background export job is running, submit `Export` is disabled to prevent double launch, and cancellation uses job `Cancel`: worker gets cooperative cancel signal (`cancel_check`), stops write iteration, deletes unfinished temporary file, and leaves previously existing target file of user untouched. Status shows `Export cancelled` (`plots.export_cancelled`).
- Dialog settings (last format, delimiter, BOM flag, per-value times flag, image format and background, table layout, alignment method, base series, and last export folder) are stored via typed `app_keys` and persisted on SUCCESSFUL export only (`persist_settings()` and `persist_folder(...)` in `_on_success`). A failed export or `Cancel` does not overwrite your last successful dialog settings.
- Tabular export runs on background `ExportThread` off GUI thread (`start_export` -> `_launch_job`), so tables of hundreds of thousands of rows do not freeze the window: UI repaints progress percentage and responds to cancel. On completion status shows localized summary: for tables `Exported rows: {rows}; dropped points: {dropped}` (`plots.export_done_summary`), for image `Image exported: {path}` (`plots.export_done_image`), for template `Template exported: {path}`. On failure `Export failed: {error}` (`plots.export_failed_summary`), and any previous file at that path remains intact and unchanged (`os.replace` happens only after complete successful close of temporary file).
- All outputs are written to a temporary file in target folder followed by atomic `os.replace` to final name. A symlink target is refused (never overwrite file pointed to by someone else's link); a directory target is refused. Protected live-run files (`run.json`, `journal.jsonl`, `recording.csv`, `experiment.json`, `raw_capture.jsonl`) are never allowed as export targets - path is rejected before a single byte is written (`PROTECTED_RUN_FILENAMES` and `validate_target_path`).

Target extension rule: dialog checks `p.suffix.lower()` of chosen name and appends expected suffix (`.png`, `.svg`, `.pdf`, `.csv`, or `.xlsx` per selected format) if not equal. Thus `myplot` becomes `myplot.csv` (or `myplot.xlsx` for XLSX), while entering `data.txt` for CSV produces `data.txt.csv` - prefer a clean base name without extra extension. Save dialogs use titles `Save image` and `Save data` with filters `PNG image (*.png)`, `SVG image (*.svg)`, `PDF document (*.pdf)`, `CSV table (*.csv)`, and `Excel workbook (*.xlsx)`.

### 8.2 PNG, SVG, and PDF images

<a id="sec-export-images"></a>
`Image` segment form is short and has two rows:

| Label (EN) | Controls and options |
| --- | --- |
| `Format` (`plots.export_format_label`, combo `export_image_format`) | Three formats in fixed list: `PNG` (lossless raster bitmap - best for documents and messages without compression artifacts), `SVG` (vector graphics - curves and text stay sharp at any zoom and editable in vector editors), and `PDF` (PDF page - convenient for printing and reports). Last image format remembered in `plots/export_image_format` (default `png`). |
| `Image background` (`plots.lbl_export_bg`, combo `export_image_bg`) | Two options (`plots.bg_print` and `plots.bg_screen`): `White (for print)` (`print`, default `EXPORT_IMAGE_BG` = `"print"`) and `As on screen` (`screen` - keeps canvas background colour of current theme, e.g. dark background for dark presentation). |

Why white background is default: in dark themes (`Dark`, `Graphite`, etc.) on-screen canvas is dark and text/grid colours are chosen for dark background. Exporting that dark screenshot unchanged onto white printer paper produces either a heavy ink-toner black rectangle or white labels invisible on white paper. `White (for print)` renders image with white paper background and print-suited colours (`render_plot_image` uses selected `bg` when rendering). For a dark-background presentation switch `Image background` to `As on screen` - label, legend, and grid colours match on-screen appearance.

Image export requires an existing plot canvas: if plot area has no plot yet, dialog status shows `There are no plots yet` (`plots.no_plots_reason`). Create a canvas first with `Plot` (or `Add series` on empty card) and style it as needed. Image export runs synchronously inside dialog (`_export_image_sync`), completes quickly, and immediately shows `Image exported: {path}` plus `Open folder` button.

### 8.3 CSV: table layouts and dialect

<a id="sec-export-csv"></a>
Switch segment to `Data` and select `CSV` in `Data format` row (`plots.export_data_format_label`, combo `export_data_format`). Format combo has two items in fixed order: `CSV` (default first) and `XLSX`.

With `CSV` selected, CSV-specific dialect controls are visible and enabled (container `csv_dialect_widget` gets `setVisible(True)` and `setEnabled(True)`; selecting `XLSX` hides and disables them):

- `Column delimiter` (`plots.export_delimiter_label`, combo `export_delimiter`) - three options (`plots.export_delim_*`):
  - `Comma (,)` (`export_delim_comma` - `","`, default `EXPORT_DELIMITER` = `"comma"`);
  - `Semicolon (;)` (`export_delim_semicolon` - `";"`, often convenient for European/Russian-locale Excel or LibreOffice import where semicolon separates columns - never confuse column delimiter with decimal separator inside numbers);
  - `Tab character` (`export_delim_tab` - tab `"\t"`, handy for text containing many commas).
- checkbox `Add BOM for spreadsheets` (`plots.export_bom`, checkbox `export_bom`, off by default). When checked, three UTF-8 BOM bytes (`EF BB BF`) are written at very start of CSV file. For Excel on Windows BOM signals UTF-8 encoding so non-ASCII labels and units read correctly on double-click. When reading in Python `csv` module, open with `"utf-8-sig"` so BOM is stripped and does not become part of first column name. Formula-safety guard strips leading BOM before prefix checks, so BOM never weakens protection.
- hint line at bottom of page: `Decimal separator is always a dot.` (`plots.export_csv_hint`). Inviolable rule: floating-point numbers are written with `.` regardless of interface language or column delimiter. If your spreadsheet locale uses comma as decimal separator, open CSV through text/CSV import wizard specifying English (US) decimal separator or column decimal settings; double-clicking a semicolon-separated file without decimal-point locale settings can make `25.3` parse as text or date. File contents themselves stay clean and unchanged.

Next form row is `Table layout` (`plots.export_layout_label`, combo `export_layout`). Its three items show raw canonical machine IDs from `LAYOUTS` = `("rows", "long", "aligned")` literally as `rows`, `long`, and `aligned` - NOT translated into Russian in RU UI either, because they are stable schema identifiers matching file names `rows.csv` and Excel sheet name `rows` (`addItem(layout_id, layout_id)`).

Further toggles enable strictly by selected layout (`_sync_data_controls`):

- `Per-value time columns` (`plots.export_value_times`, default on `True`) - enabled only for `rows` layout (`is_rows`); disabled for `long` and `aligned` which have their own fixed time columns;
- `aligned` parameter block (`aligned_widget`) - visible/enabled only for `aligned` layout, hidden for `rows` and `long`. Inside are three controls:
  - `Base series` (`plots.export_base_series_label`, combo `export_base_series` - ID of base series whose timestamps anchor alignment; saved in `plots/export_base_series`);
  - `Alignment method` (`plots.export_method_label`, combo `export_align_method`) with five concise labels (`plots.export_method_*`): `Auto` (`auto`, default), `By row` (`rows`), `Linear interpolation` (`linear`), `Previous value` (`hold`), and `Nearest value` (`nearest`). Notice labels differ between the two places by design: settings panel alignment combo uses detailed labels with code suffix (`By row (rows)`), export dialog uses concise labels without `(rows)` - both pass the same canonical codes `rows`/`linear`/`hold`/`nearest`;
  - numeric field `Max gap (ms)` (`plots.export_max_gap_label`, spin `export_max_gap_ms`, range `0.0` to `1000000000.0` ms, three decimals `setDecimals(3)`). Initial value prefilled from computed series-period default (`default_max_gap_for_samples` - triple larger nominal period rule, until user manually edits `_gap_user_edited`; fallback `_default_gap_ms` = `3000.0` ms before data load). Once user edits `Max gap (ms)` manually, changing base series or method no longer overwrites that manual limit.

Canonical column headers (identical in Russian and English UI) are part of stable ES 6.4 machine schema contract, not localized UI text. Write your `csv.DictReader` or `pandas.read_csv` scripts against these exact English technical names:

| Layout | Exact column header order |
| --- | --- |
| `rows` | `row`, then `t_s`, then for each series in `series_ids` order a pair `<series_id>` and (when `Per-value time columns` enabled) `t_<series_id>_s`. Exact generator shape from `rows_csv_header`: `row, t_s, <series 1>, t_<series 1>_s, <series 2>, t_<series 2>_s, ...` (no space after commas at default `,` delimiter). With per-value times off, `t_<series>_s` columns are omitted leaving `row, t_s` plus one column per series. |
| `long` | Exactly 9 columns fixed: `t_s, series, value, unit, role, row, step, t_tx_s, t_rx_s`. |
| `aligned` | Starts with `t_s`, then base series `<base_series>` (first series column), then remaining selected series in deterministic sorted series-ID order excluding base (`aligned_series_order`), and ALWAYS ends with numeric column `row_skew_ms` (`("t_s", *aligned_series_order(...), "row_skew_ms")`). |

Cell contents by source kind (verified in `export_layouts.py`):

- For a saved run, `t_s` is the time in seconds since the start of the run. In `rows`, `row` identifies the measurement row in the journal. Each `<series_id>` column holds its value and `t_<series_id>_s` gives the receipt time of that value. In `long`, each line represents one sample with its time, series, value, unit, role, row and step. The send and receive times `t_tx_s` and `t_rx_s` are blank when unknown.
- The `long` layout in CSV and XLSX uses the same readings as `long.csv` in a full run export. ProtoBench compares complete entries from `recording.csv` with samples in `journal.jsonl`. It keeps matching entries once, preserves repeated measurements and fills gaps from the journal. A sample missing from both files cannot be recovered.
- For PLOT BUFFER source (`PlotSeriesSource` from plot buffers - used by `Export` on `Plots` toolbar):
  - in `rows`, time-sorted value streams of different series merge via streaming `heapq.merge` on exact equal timestamp `t` (memory `O(number of series)` rather than holding millions of rows in heap): each group of samples sharing exact same `t` yields one row where `row` is consecutive 1-based integer row number (`1, 2, 3, ...` from `enumerate(..., start=1)`), `t_s` is common group time `t`, and each series column holds that series' value at `t` or an EMPTY CELL if series had no sample at `t`. With `Per-value time columns` on, `t_<series>_s` repeats `t` when value exists and is empty when value missing. To merge series with different timestamps by interpolation/hold rules, choose `aligned` (or `long` which never merges series).
  - in `long` points of first series are written, then second series, and so on over ordered series IDs (`iter_plot_long_cells`), keeping only finite `(t, val)` pairs (`math.isfinite` skips `NaN`/`inf`): `t_s` is time `t` float, `series` = `sid`, `value` = `float(val)`, `unit` from `source.units` (or empty string), `role` from `source.roles` (or empty string if role not given), and `row`, `step`, `t_tx_s`, `t_rx_s` columns for pure plot buffers without journal are empty (`None` -> empty cell, `step` empty string) - program never invents experiment row numbers or send times not stored in plot buffers.
- Missing-value rule in all layouts: absent value -> EMPTY CELL, never numeric `0`. A missing measurement must never turn into a measured `0` temperature or voltage (`pandas` reads empty cells as `NaN`, Excel leaves them blank). Negative numbers (e.g. `-25.3`) are written as plain numbers WITHOUT leading apostrophe - formula guard apostrophe applies only to text strings, never numeric values (8.5).
- `aligned` layout exports from FULL accumulated series buffers (`samples_from_plot_points` / series source from `SeriesStore` or plot buffers - NOT the pixel-decimated screen curve drawn on canvas!). Screen decimation for smooth rendering of millions of points must never cut exported data down to screen pixels (ES 6.3). In `aligned`, base series points give reference times `t_s`, and other series are valued by chosen method (`auto`/`rows`/`linear`/`hold`/`nearest`) respecting `Max gap (ms)`. Outside allowed gap or range corresponding series cells stay EMPTY (no extrapolation) and are counted in total `dropped_samples` shown in completion summary.

CSV rows are serialized by standard `csv.writer` rules (embedded quotes doubled `""` inside quoted field, fields containing delimiter, quote, or newline enclosed in double quotes; allowed delimiters `,`, `;`, and `\t` via `render_csv_row`). Numbers use canonical decimal-point formatting with no extra spaces.

### 8.4 XLSX workbook: data sheet and meta sheet

<a id="sec-export-xlsx"></a>
Select `XLSX` in `Data format` on `Data` segment. As soon as `data_format` is `"xlsx"`, CSV dialect container (`Column delimiter` and `Add BOM for spreadsheets`) is hidden and disabled. Shared table options remain: `Table layout` (`rows`/`long`/`aligned`, default `rows` and last choice remembered in `plots/export_layout`), `Per-value time columns` (available for `rows`), `aligned` block (`Base series`, `Alignment method`, `Max gap (ms)` for `aligned`), and decimal-point hint at bottom.

Pressing `Export` opens save dialog titled `Save data` (filter `Excel workbook (*.xlsx)`). `.xlsx` suffix is appended automatically if missing case-insensitively. File is written on background `ExportThread` with progress (`Exporting: {pct}%`, updated every `PROGRESS_EVERY_ROWS` = `256` rows written so progress bar moves smoothly on small and large tables) and `Cancel` button.

Sheet composition (single-layout design `layout_single` per `Q-XLSX-DLG-1`): one created `.xlsx` file contains EXACTLY TWO sheets in fixed order:

1. First sheet is data sheet named by selected table layout ID: `rows`, `long`, or `aligned`. Sheet names are NOT localized (`rows` stays `rows` in Russian UI too), always short ASCII tokens without Excel-forbidden characters (`[ ] : * ? / \`), far below Excel's 31-character limit, and row 1 holds exact canonical column headers described for matching CSV layout in 8.3. Row 2 onward holds data rows. Program does NOT write all three layouts `rows`+`long`+`aligned` into one workbook by default - you pick one layout and get one data sheet.
2. Second (last) sheet is `meta` with fixed ASCII name `meta`. It is a key-value table of two columns with stable English snake_case keys (`key` / `value` sense; exact key list and order fixed in `META_FIXED_KEYS`).

Exact fixed key list on `meta` in `META_FIXED_KEYS` order from `xlsx_writer.py`:

| Key on `meta` | Meaning |
| --- | --- |
| `format` | Data format tag: for run-journal source `run` the journal format constant (`JOURNAL_FORMAT`); for plot source `plot` string tag `"protobench-plot-export"`. |
| `version` | Version of source format: for `run` journal version (`JOURNAL_VERSION`), for `plot` metadata tag version `1` (`XLSX_META_VERSION`). |
| `xlsx_meta_version` | Integer version of `meta` sheet schema - `1` (`XLSX_META_VERSION = 1`). |
| `run_id` | Run identifier (for `run` source) or plot source identifier/name (`run_id` from `PlotSeriesSource` - from `source.title` or `"plot"`). |
| `source` | Data source type string: `"run"` (run journal) or `"plot"` (plot buffer). |
| `layout` | Selected layout: `"rows"`, `"long"`, or `"aligned"`. |
| `header_json` | JSON representation of headers and column/source description stored as a string inside one Excel text cell (never as a formula or scattered cells). |
| `alignment_method` | Resolved/effective alignment method for chosen layout (or applicable source method). |
| `base_series` | Selected/resolved base series for alignment (empty or series ID). |
| `method` | Requested alignment method from dialog (`auto`, `rows`, `linear`, `hold`, or `nearest`). |
| `max_gap_ms` | Effective max gap limit in ms (numeric when applicable, otherwise empty cell). |
| `max_row_skew_ms` | Effective max row skew limit in ms if set (otherwise empty cell). |
| `count_rows` | Number of written data rows excluding header row (filled with final row counter after writing completes). |
| `count_samples` | For a saved run, `rows` and `long` count samples after recovery. `aligned` counts the input values used for alignment. |
| `count_journal_records` | Number of run-journal records accounted in export (for `run` source; `0` for plot-only source without journal). |
| `count_dropped` | Same value as `dropped_samples`. |
| `dropped_samples` | For a saved run in `rows` or `long`, the sum of drops reported by both writers. For `aligned`, the number of samples dropped during alignment. |
| `clean_finished` | Boolean cell (`t="b"` stored as `1`/`0` which Excel and `openpyxl` read as booleans): whether source run finished cleanly. |
| `outcome` | Final status/outcome string from run journal (for `run` source; outcome string or empty cell `None`). |
| `sanitized_chars` | Count of characters in string values replaced by Unicode replacement character `U+FFFD` due to XML 1.0 invalidity (`0` when all strings clean). |

The `meta` sheet can also list alignment losses by series as `dropped_<series_id>`. A drop reported by one writer can still be recovered from the other file. To check the number of samples restored from the journal, look for `recovery.samples_from_journal` in the run manifest (Section 6.10).

A standalone XLSX workbook stores its summary in `meta`. For a CSV exported from a run, ProtoBench also writes `run.json` beside the table. All three CSV layouts use the same manifest as the full run folder, including recovery details. If an existing `run.json` is invalid or belongs to another run, choose a different destination folder. A CSV exported from the plot buffer alone has no manifest.

ProtoBench exports `.xlsx` files with the Python standard library. The writer in `packages/storage/src/protobench_storage/xlsx_writer.py` streams XML into temporary files and packages them with `ZipFile.open`. You can export a workbook without installing Office or extra Python packages. The development tests use `openpyxl` to read the generated workbooks independently.

Workbook properties and numeric precision:

- Exact typed cells and numeric precision: `int` and `float` values go into real numeric XML `<v>` elements with numeric cell type (never text strings). For `float`, shortest exact round-trip representation `repr(v)` is written with `.` point (XML Schema double, independent of OS/Excel locale) so reading back gives EXACT same IEEE-754 float (not rounded to 2 or 4 display decimals of plot!). Negative numbers stay ordinary numeric values without apostrophes. Cell number format is standard `General`. Booleans written with `t="b"` (`1` or `0`).
- Empty and non-finite values: `None` and non-finite floats (`NaN`, `inf`, `-inf`) are written as EMPTY cells (value element absent so Excel and `openpyxl` read blank/`None`) - never replaced with `0`, never triggering OOXML repair prompts.
- Strings strictly as inline text (`t="inlineStr"`), zero `<f>` formulas in archive: text cells are inline strings with `<is><t>` and `xml:space="preserve"` attribute when leading/trailing spaces exist (preventing Excel from trimming spaces of series names). No `<f>` formula element is generated anywhere in the `.xlsx` archive - workbook physically contains no formula-recalculation instructions. Shared string table (`sharedStrings.xml`) is not used (each string stored locally in its cell, saving memory on big workbooks).
- Streaming write for large datasets and atomic replacement: each sheet streams to a temporary XML spool file on disk rather than building a giant DOM tree in RAM, so workbooks of hundreds of thousands of rows do not exhaust window RAM. After packaging into temp zip in destination folder and closing fully, file moves into place via `os.replace`. On `Cancel` or disk error, temp zip and spools are deleted and user's previous file stays byte-identical.
- XML 1.0 invalid character sanitization: characters forbidden by XML 1.0 (control codes `0x00..0x08`, `0x0B`, `0x0C`, `0x0E..0x1F`, lone UTF-16 surrogates, and non-characters `U+FFFE`/`U+FFFF`) are deterministically replaced by official Unicode replacement character `U+FFFD` so workbooks always open cleanly in strict XML parsers of Excel, LibreOffice, and `openpyxl` without corrupt-XML warnings. Number of replaced characters is counted and honestly recorded in `sanitized_chars` on `meta`.

### 8.5 Full run bundle and safe CSV opening

<a id="sec-run-bundle-safety"></a>
Full run bundle (`export_folder_bundle` / `Full run bundle (with run.json)`). On `Data` page there is checkbox `Full run bundle (with run.json)` (`plots.export_folder_bundle`). Visibility is strictly controlled by dialog source: `self.bundle_check.setVisible(self.source_preset == "run")` - for ordinary export opened via `Export` on `Plots` toolbar (`source_preset="plot"`) checkbox is HIDDEN and unavailable because a full `run.json` bundle requires an existing run journal folder (`run_dir` in dialog model). It appears and works when dialog is opened for run source (`source_preset="run"` with `run_dir` supplied).

When source is `run` and bundle checkbox is checked, clicking `Export` opens a TARGET FOLDER chooser titled `Choose export folder` (`plots.export_choose_folder_title`) instead of a single-file dialog. Background job `export_run_bundle` then runs:

- bundle is first assembled completely in a temporary sibling staging folder (with prefix `.bundle_stage.` inside destination's parent folder) - user never sees a half-populated folder with final names, and live source run folder is untouched;
- standard bundle always includes CSV tables `rows.csv` and `long.csv` (regardless of `layout` choice; `aligned.csv` is never written), `run.json` metadata in exact W29 `export_run` structure, and companion files `experiment.json` and `journal.jsonl` (plus `{layout}.xlsx` only when `include_xlsx=True` - exact set from `_bundle_file_names(opts.layout, opts.include_xlsx)`);
- if `Data format` = `XLSX` while bundle is checked, `include_xlsx` becomes `True` (`current_options`: `include_xlsx=bool(self.bundle_check.isChecked()) and self.data_format == "xlsx"`) and workbook `<layout>.xlsx` is added into the same bundle folder (with one chosen-layout sheet and its own embedded `meta` sheet as always);
- name conflicts in final folder are checked before moving anything; after all files written into staging, `cancel_check` and disk errors are checked, and only then finished files are moved into chosen destination folder. Pressing `Cancel` during packaging deletes staging folder completely and leaves pre-existing user files in destination byte-for-byte unchanged.

For programmatic bundle export without dialog, use `application.export_xlsx.export_run_bundle` or lower-level `export_run` from `run_journal_recovery.py` (script in 6.10) writing `rows.csv`, `long.csv`, and `run.json` into destination folder.

Protection against formula injection and control characters in Excel / LibreOffice (AD 6.7, A65). String values arriving in exports (series names, units, role IDs, text response fields, `header_json` metadata) could theoretically start with `=` and be interpreted by a spreadsheet as a formula (classic CSV Formula Injection via malicious device/channel name or response text). ProtoBench protects on TWO levels - both XLSX and CSV:

1. XLSX protection is structural by construction. First, writer sets string cells to explicit `t="inlineStr"` type which Excel never evaluates as formula and generates zero `<f>` elements anywhere in workbook. Second, even text content of those cells passes a safety predicate: after stripping leading Unicode BOM `U+FEFF`, if string begins with `=`, `+`, `-`, or `@` (after leading whitespace) OR begins with tab, carriage return (`\r`), or newline (`\n`), a leading apostrophe `'` is prepended. Strings like `=HYPERLINK(...)`, `+cmd`, `=1+1`, or `@SUM(A1:A2)` stay harmless visible text in cell. Numeric `int`/`float` values never go through this string check - negative number `-5` is written as numeric `<v>-5</v>`, NOT string `'-5`, so SUM formulas and charts over numeric columns work in Excel (verified with `openpyxl` reading numeric vs string cell types).
2. CSV applies equivalent BOM/NUL-resistant text guard. `safe_csv_text` (`packages/storage/src/protobench_storage/journal.py`, documented identical to BOM/NUL-safe guard `_safe` in `packages/observation/src/protobench_observation/capture.py`) processes each text cell:
   - strips leading BOM characters (`\ufeff` - multiple consecutive via `lstrip`);
   - checks whether cleaned text starts with tab, `\r`, or `\n`, or after stripping leading Python whitespace (`lstrip()`) starts with one of four dangerous characters `=`, `+`, `-`, `@` - if so prepends apostrophe `'` before whole string (`=1+1` becomes `'=1+1`, and ` -2` becomes `'-2`);
   - if first pass did not trigger (e.g. hidden NUL byte `\x00` before formula `=...`), runs a SECOND check on string stripped of leading `\x00` and `\ufeff`: if a formula prefix is revealed after removing invisible characters, apostrophe is prepended to cleaned string too. This blocks bypass attempts via NUL byte or double BOM where Excel drops NULs on open and sees bare formula;
   - standard `csv.writer` quoting adds second defence layer: fields containing delimiter, quotes, or line breaks are enclosed in double quotes with internal quotes doubled, so one data row cannot split into new fake rows carrying formulas.
3. What user sees when opening protected text. If a device text field started with `=` or `+`, you may see one apostrophe `'` at start of that cell in CSV or XLSX - it is an intentional safety marker, not an export typo (Excel usually hides leading apostrophe on sheet grid as a text indicator and shows it in formula bar as escape). Never enable macros or external data connections in spreadsheet apps when opening CSV from untrusted sources; for suspicious data prefer ProtoBench XLSX (which contains zero formulas by construction) or plain-text editor preview. Export target path matching a live `run.json` or symlink is blocked up front, and an unrelated `run.json` already in destination folder for single-run CSV produces a clear `Export failed: ...` error instead of overwriting foreign data - choose another folder or file name.

<a id="sec-settings"></a>
## 9. Settings, appearance, keys, and licences

### 9.1 Colour themes and screenshot gallery

<a id="sec-themes"></a>
The program offers 11 theme choices in settings: `System` (follows OS light/dark mode) and **10 colour themes** from token files `packages/ui/src/protobench_ui/resources/themes/<id>.toml`. Theme lists (`View` -> `Theme` submenu, `Theme:` combo on start card, and theme list on `Appearance` settings page) follow strict order `THEME_ORDER` in `packages/ui/src/protobench_ui/application/themes.py`:

`system`, `light`, `dark`, `ocean`, `forest`, `graphite`, `nord`, `sepia`, `dusk`, `sunrise`, `lagoon`.

Exact localized theme names from `[theme]` dictionary section and their `ui/theme` INI values:

| Theme ID (`ui/theme`) | Name in EN UI | Name in RU UI | Palette and token character |
| --- | --- | --- | --- |
| `system` | `System` | `Системная` | Special alias without own colour file: follows OS between light and dark variants (`light`/`dark` via `os_prefers_dark()`, switching handled by `ThemeManager` on system theme change). |
| `light` | `Light` | `Светлая` | Classic light daytime theme with high-contrast text and light plot canvas. |
| `dark` | `Dark` | `Темная` | Base dark blue-graphite theme for dim laboratory lighting. |
| `ocean` | `Ocean` | `Океан` | Deep blue-teal cool shade with wave accents. |
| `forest` | `Forest` | `Лес` | Muted green tonality with soft background and green accent palette. |
| `graphite` | `Graphite` | `Графит` | Neutral monochrome dark-grey theme without strong colour cast. |
| `nord` | `Nord` | `Норд` | Cool polar Nord-inspired palette (muted blue-grey background and icy accents). |
| `sepia` | `Sepia` | `Сепия` | Warm paper palette with beige background and brown text shades - comfortable for long reading under artificial light. |
| `dusk` | `Dusk` | `Сумерки` | Evening theme with warm twilight accents on dark background. |
| `sunrise` | `Sunrise` | `Рассвет` | Light warm theme with rosy-peach shades and soft dawn accents. |
| `lagoon` | `Lagoon` | `Лагуна` | Light with teal accents. This is the default on first launch. Upgrades keep your saved theme. |

Three equivalent ways to switch theme (all apply immediately without restart):

1. Main menu `View` -> `Theme` (`menu.theme` - shown as `Theme` without `&` on screen) - lists all 11 theme names with checkmark on active one.
2. On first-launch start card field `Theme:` (`start.theme`) - combo with same 11 names.
3. Settings window (`Ctrl+,` or `Settings` -> `Preferences...`) -> `Appearance` page -> list labelled `Theme` (`settings.view.theme`) showing all 11 names.

On switch `ThemeManager` rebuilds `QPalette` and QSS style sheet from tokens of chosen colour file and shared base token file `tokens.base.toml` (interface font, monospace font, sizes and radii shared across themes), repaints custom-drawn widgets (frame-block preview using block tokens for `prefix`, `code`, `length`, `payload`, `checksum`, `suffix` and pyqtgraph plots using `canvas_bg`/`grid`/`series_1..8` tokens), and refreshes action icon colours (`refresh_icons`). Contrast of text, buttons, borders, tooltips, and block colours against background is verified by automated WCAG tests for all 10 colour themes (at least 4.5:1 for text and 3.0:1 for borders/elements in `CONTRAST_PAIRS` of `themes.py`). Selected choice is written to `ui/theme` and already shown on the splash screen of the next launch.

**Theme gallery.** These images show the nine colour themes available in the reference Client build at 100% scale. Lagoon was added later.

| EN theme name (ID) | Screenshot of start window in this theme |
| --- | --- |
| `Light` (`light`) | ![Light theme](screenshots/en/light/start.jpg) |
| `Dark` (`dark`) | ![Dark theme](screenshots/en/dark/start.jpg) |
| `Ocean` (`ocean`) | ![Ocean theme](screenshots/en/ocean/start.jpg) |
| `Forest` (`forest`) | ![Forest theme](screenshots/en/forest/start.jpg) |
| `Graphite` (`graphite`) | ![Graphite theme](screenshots/en/graphite/start.jpg) |
| `Nord` (`nord`) | ![Nord theme](screenshots/en/nord/start.jpg) |
| `Sepia` (`sepia`) | ![Sepia theme](screenshots/en/sepia/start.jpg) |
| `Dusk` (`dusk`) | ![Dusk theme](screenshots/en/dusk/start.jpg) |
| `Sunrise` (`sunrise`) | ![Sunrise theme](screenshots/en/sunrise/start.jpg) |

Additional screenshots in specific themes appear in their feature chapters (`connection`, `programs`, `exchange` below, `plots` above and `protocol` in the sample protocol appendix).

### 9.2 Interface language and live retranslation

<a id="sec-language"></a>
Interface ships with two complete dictionaries - Russian and English - whose keys and placeholder names are checked strictly by automated CI `i18n` stage. Each language names itself in its own language so you can find your native language from an unfamiliar UI: items are `Русский` and `English` (`[languages]` keys `ru` and `en`).

Three menu/UI places switch language with the same instant effect (plus settings page):

- main menu `View` -> `Language` (submenu `menu.language` with checkmark on active language);
- first-launch start card `Language:` combo with `Русский` or `English`;
- `Settings` window -> `Language` navigation page (`settings.page.language`) -> heading `Interface language` (`settings.language.title`) with two language buttons `English` and `Русский`. Below them is always the hint `Open windows switch at once, without a restart. The decimal separator is always a point.` (`settings.language.hint`).

What happens on language switch without restart (live subscriptions to `ctx.translator.subscribe`):

- Everything already open retranslates immediately: menu bar and all submenus of main window (including theme and language menus, panel-layout menus), work-tab titles `Terminal`/`Protocol`/`Program`/`Plots`, `Connection` panel, `Exchange`/`Events`/`Problems` panels, protocol editor, program editor, and plot panel buttons and labels, and status bar text.
- Already open ADDITIONAL windows also retranslate live: `Settings` window (title, all 5 navigation page names, labels on every page, and theme names in list), `Licences` window (subscribed to `translator.subscribe`), connection-profile and device windows, and modal `Plot export` dialog if open at the moment of switch (`_on_translator_changed` calls `retranslate()` on open dialogs). You do NOT need to close and reopen settings or dialogs to see them in the new language.
- Automatic session names `Session 1`, `Session 2` translate to `Сессия 1`/`Сессия 2` on switch to Russian and back on switch to English because they are tracked as automatic numbers. A custom name you gave manually via `Rename session...` (e.g. `Bench B4`) stays your text and is never overwritten by language switch (metadata `session/auto_numbers` distinguishes auto names from manual ones).
- Current status-bar info or error message also reformulates on the new language because the window stores the structured `Issue` code and arguments rather than a pre-rendered English string. Names and text inside an already opened or previously saved protocol file (such as `Read temperature`) are file data and are not translated by UI dictionary - reopening the photometer example after a language switch recreates its localized names in the new language, while your own protocol file keeps its own command names.

Decimal separator for numbers in expressions, input, and exports always remains `.` regardless of language. Language and theme are saved in `ui/language` and `ui/theme` keys of settings INI. On next launch splash reads them before full window creation and displays version and theme in the right language and colour theme. If `ui/language` is missing or outside allowed `("en", "ru")`, language is chosen from OS system locale (`pick_language` on `QLocale.system().name()` -> `ru` for Russian locale, otherwise default `en`); if `ui/theme` is unknown, `system` theme is used.

### 9.3 Settings pages and behaviour options

<a id="sec-settings-pages"></a>
The Settings window opens via:

- `Settings` menu (`Se&ttings` with mnemonic in dictionary) -> `Preferences...` (`action.settings_open` = `Preferences...` - note it is `Preferences...` in EN and `Параметры...` in RU, NOT `Settings...`; shortcut `Ctrl+,`);
- menu item `Keyboard shortcuts...` (`action.settings_keys` = `Keyboard shortcuts...`, no default global shortcut) - opens the same Settings window directly on `Keys` page (`open_settings("keys")`);
- window remembers last opened page: next `Preferences...` opens on the page you last viewed (key `window/settings/page` among the five page IDs).

Window title is `Settings` (`settings.title`). Left side has navigation list with accessible name `Settings pages` (`settings.pages`), right side `QStackedWidget` page stack, and bottom `Close` button (`common.close` = `Close`). Five pages in fixed `SETTINGS_PAGES` order:

1. `view` - `Appearance` in EN (`View` in RU, `settings.page.view`);
2. `language` - `Language` (`settings.page.language`);
3. `keys` - `Keys` in EN (`Клавиши` in RU, `settings.page.keys`);
4. `profile` - `Profile` (`settings.page.profile`);
5. `behaviour` - `Behaviour` (`settings.page.behaviour`).

Contents of each page:

- `Appearance` (`view`): label `Theme` (`settings.view.theme`) and theme list `theme_list` of all 11 names (`System`, `Light`, `Dark`, `Ocean`, `Forest`, `Graphite`, `Nord`, `Sepia`, `Dusk`, `Sunrise`, `Lagoon` in `THEME_ORDER` after `system`). Clicking a row applies theme immediately.
- `Language` (`language`): heading `Interface language`, two choice buttons `English` and `Русский`, and explanation `Open windows switch at once, without a restart. The decimal separator is always a point.`
- `Keys` (`keys`): full shortcut editor (`ShortcutEditor`) described in 9.5 and 9.6.
- `Profile` (`profile`): heading `Settings profile file` (`settings.profile.title`), label displaying full path of the actual INI settings file in use (including custom `--settings-file` path when launched with one), explanatory text `The profile holds the look of windows and panels, theme, language and keys. Connection profiles, protocols and programs are not in it and stay as they are on a reset.` (`settings.profile.hint`), and three buttons in a row: `Export profile...`, `Import profile...`, and `Reset profile...` (`objectName` `settings_profile_export`, `settings_profile_import`, `settings_profile_reset`, labels from `action.settings_export_profile`, `action.settings_import_profile`, `action.settings_reset_profile`). Their dialogs are detailed in 3.6.
- `Behaviour` (`behaviour`): three controls affecting window behaviour and memory:
  - `Ask before exiting` checkbox (`settings.behaviour.confirm_exit`, key `behaviour/confirm_exit`, default ON `True`). When on, closing main window asks exit confirmation (dialog titled `Exit ProtoBench` with text `Close ProtoBench?` and confirm button `Exit` from `[exit]` section). Uncheck if you open/close many isolated copies daily and do not want an extra click (unsaved protocol data is still protected by save/draft rules regardless). Included in appearance profile (`in_profile=True`).
  - `Restore sessions at start` checkbox (`settings.behaviour.restore_sessions`, key `behaviour/restore_sessions`, default ON `True`, also in appearance profile). When on, next launch reopens the same session tabs with names, order, current tab, channel setting drafts, protocol files at saved paths, and kept local drafts. When off, session list is not restored from `session/names` at next start. Useful to start with a clean desk after a day with 10 open tabs while keeping theme, language, keys, and connection profiles.
  - numeric spin field with label prefix `Maximum records per session: ` (`monitor.limit_label` - dictionary string includes trailing colon and space; key `exchange/limit`): spin `record_limit` from `1` to `2000000`, default `200000`. Maximum records in the on-screen `Exchange` ring buffer per session. Independently, the `64` MiB memory budget per session ring still applies: with large payloads old records are evicted by memory budget before count limit and counted in `Older records discarded: {n}`.

All values on these pages write through the settings facade immediately on change (`Close` simply closes window rather than confirming/rolling back a modal form - there is no `OK, apply all` button in Settings). Settings writes are atomic through facade/`QSettings`; on file write failure (permissions or full disk) warning `The settings could not be saved; the latest changes may be lost.` (`settings.save_failed`) is shown.

### 9.4 Panel layouts

<a id="sec-panel-layouts"></a>
Besides manual drag of docks and splitters, named panel-layout presets save main-window dock arrangement for a task (`packages/ui/src/protobench_ui/presentation/panel_layouts.py`, class `PanelLayouts`).

Open layout submenu via `View` -> `Panel layouts` (`monitor.layouts` = `Panel layouts` in EN, nested menu inside `View` created by `PanelLayouts`).

Contents of `Panel layouts` submenu in order (`retranslate` in `PanelLayouts`):

1. Four built-in action items (also registered as global actions in `actions.toml`, but with NO default shortcut keys since `view_layout_*` entries have no `keys` field):

   - `Layout: Terminal` (`action.view_layout_terminal`) - built-in layout for entering commands and watching stream (`Layout("terminal")`);
   - `Layout: Protocol` (`action.view_layout_protocol`) - built-in layout focused on protocol description (`Layout("protocol", 1, 0, 1)`);
   - `Layout: Measurement` (`action.view_layout_measure`) - built-in layout for measurement runs (`measure` entry);
   - `Reset layout` (`action.view_reset_layout`) - returns dock arrangement to initial default layout state.

2. Separator and `Save layout as...` (`monitor.new_layout`) - opens input dialog titled `Panel layouts` with field label `Layout name` (`monitor.layout_name`), `OK` (`common.ok`) and `Cancel` (`common.cancel`).

3. For each user-saved custom layout, the submenu adds its own sub-menu named after it (any `&` in a user name is escaped as `&&` so it is not treated as a random keyboard mnemonic) containing four items:
   - `Apply` (`monitor.apply_layout`) - applies saved layout to window;
   - `Replace with current layout` (`monitor.update_layout`) - overwrites saved layout with a snapshot of CURRENT dock positions on your desktop;
   - `Rename...` (`monitor.rename_layout`) - input dialog for new name and rename of saved layout;
   - `Delete` (`monitor.delete_layout`) - removes custom layout after confirmation dialog naming layout with `Delete` / `Cancel` buttons.

Custom layout name validation and storage (`monitor.layout_error`, `Layout.pack`):

- name is unique, `1` to `40` printable characters (`name.isprintable()`), non-blank after strip; at most `32` custom layouts stored (exact error text `Enter a unique name (1-40 characters). Up to 32 custom layouts are supported.`). Model `_validate` rejects duplicate names rather than silently overwriting.
- Each `Layout.pack()` stores a compact text string of ten pipe-separated `|` fields: name, active work tab, connection-panel visibility/position and mode, bottom dock state, active bottom-dock tab, dock area (`Top`/`Bottom`/`Left`/`Right` valid Qt zones), relative area and side-panel percentages (clamped on read back to `1..95` so a zero-size panel never restores as an invisible strip), floating detach flag, and details-panel width percent. Invalid stored strings are skipped harmlessly on startup.
- Custom layout list and current layout name are stored in settings keys `window/layouts` and `window/current_layout`. Applied at startup after restoring geometry and window state (`self.layouts.restore()` in main window `__init__`). Manual `Ctrl+J` (`Exchange panel`) and `Ctrl+B` (`Connection panel`) toggles continue to work afterwards.

Example for a bench: arrange wide connection panel on left, protocol open above and compact exchange log below, press `View` -> `Panel layouts` -> `Save layout as...` and name it `Debug bench`. Then switch to a program-running layout and return via `Apply` whenever needed.

### 9.5 Keyboard shortcut editor and conflicts

<a id="sec-keys-editor"></a>
`Keys` page (`settings.page.keys`) of Settings window or menu `Settings` -> `Keyboard shortcuts...` opens `ShortcutEditor` (`packages/ui/src/protobench_ui/presentation/shortcut_editor.py`). It edits global main-window action shortcuts defined in `packages/ui/src/protobench_ui/resources/actions.toml` (`ActionSpec`).

Page elements with exact `[keys]` labels:

- search field with placeholder `Find an action or a key` (`keys.search`): filters table by action-name or key-combination substring (quickly find who binds `Ctrl+W`, or find session actions). Built-in clear button in field.
- `Reset all` button (`keys.reset_all`) in top row - immediately restores factory default shortcuts for ALL actions in list and persists via `save_shortcuts` (clears shortcut override entries; if file save fails an error label appears below).
- three-column table with single row selection (`SingleSelection`) and no direct cell edit on double-click (editing goes through recorder field below so stray clicks cannot wipe keys):
  - `Action` (`keys.column.action`) - localized human action name (e.g. `New session`, `Exchange panel`), retranslated on language switch;
  - `Shortcut` (`keys.column.keys`) - effective shortcuts currently assigned to this action (or defaults if never modified), displayed in native form for current OS (`native()` / `join_native` separated by `; ` such as `Ctrl+Y; Ctrl+Shift+Z`);
  - `Default` (`keys.column.default`) - factory default shortcuts for this OS (including Qt `StandardKey` shortcuts such as `Ctrl+F4` for session close - so you can compare factory and current).
- below table edit row with three controls:
  - key-recorder field `QKeySequenceEdit` with placeholder/accessible label `New shortcut` (`keys.recorder`, clear button inside field);
  - `Remove shortcut` button (`keys.remove`) - clears assigned shortcuts of selected action (until reassigned action is reachable only via menu/button; restore factory binding with `Default` button);
  - `Default` button (`keys.reset`) - restores factory shortcuts for ONLY the selected action without touching your other custom assignments.
- bottom hint label: `Select an action, then press the new shortcut in the field. One shortcut belongs to one action.` (`keys.hint`).

How to assign a shortcut safely. Select action row in table, click in `New shortcut` field and physically press desired key combination on keyboard (e.g. `Ctrl+Shift+P` or `F4`). Recorder captures sequence; program checks canonical normalized representation and conflicts against other actions.

- If combination is FREE (unused by other actions and not on protected reserved list), it is written immediately into `ShortcutMap` for that action, applied to main-window `QAction` via `apply_shortcuts` (window uses new keys at once without restart), and saved via `save_shortcuts` to settings file (`keys/<action_id>` keys in `keys` group stored as string lists with limits up to `16` sequences per action and max `64` characters per sequence entry, per `shortcut_settings.py` validation).
- If combination is ALREADY assigned to another action, a conflict banner (`keys_conflict`) appears with template `keys.conflict`: `{key} is already assigned to "{action}".` (substituted with pressed shortcut string and current owner's action title). Banner has two buttons:
  - `Reassign here` (`keys.reassign`) - confirms takeover: `ShortcutMap.reassign` removes this sequence from previous owner and assigns it to your chosen action, enforcing the invariant "one shortcut belongs to one action" (never ambiguous firing of two commands on one key). New state is then saved to settings and applied to window;
  - banner cancel button (`common.cancel` = `Cancel`) - declines conflicting assignment and leaves shortcuts as they were.

If saving shortcuts to settings file fails (disk write denied or settings validation budget exceeded), red save-error label (`objectName` `keys_save_error`) appears below table rather than silently losing edit only in memory.

What the key editor does NOT reassign (fixed widget-local keys). `Keys` page edits only entries from `actions.toml`. Local widget shortcuts live separately and continue working where that widget has focus:

- interactive frame-block strip: `Alt`+arrows, `Shift`+arrows, `Insert`, `Delete`, `F2`/`Enter`, `Ctrl+Shift+D`, `Ctrl+Shift+M`, hex digits, and `Esc` (Section 4.6);
- program step table: `Delete` on selected step and local widget `Undo`/`Redo` `QShortcut`s in `WidgetWithChildrenShortcut` context inside program area;
- terminal input field: `↑` and `↓` history navigation (handled by input event filter) and `Enter` to trigger send;
- overlay panels (device details and connection popover): `Esc` closes overlay and returns focus to main area (`Esc` in modal export dialog = `Cancel`);
- in standard Qt combos and text inputs (`QComboBox`, `QLineEdit`) basic text editing keys (`Ctrl+A`, `Ctrl+C`, `Ctrl+V`) are handled by focused text widgets themselves.

Practical advice: do not bind global actions to plain single letters you type in `HEX` or text inputs (factory global shortcuts all include `Ctrl`/`Alt` or function keys `F1`-`F12` precisely to avoid stealing typing). If shortcuts get tangled, `Reset all` restores the fully verified factory set.

### 9.6 Default shortcuts and active session controls

<a id="sec-keys-defaults"></a>
Default shortcuts below are verified against `load_shortcuts` / `actions.toml` on Linux. Qt `StandardKey` bindings can add platform standard equivalents on Windows/macOS.

| Action (ID in `actions.toml`) | EN label (without `&`) | Default shortcuts (Linux) | Actual behaviour in this build |
| --- | --- | --- | --- |
| `file_new_session` | `New session` | `Ctrl+T` | Opens new empty session tab. |
| `file_close_session` | `Close session` | `Ctrl+F4`, `Ctrl+W` | Closes current session; last session is replaced by new empty one. |
| `file_exit` | `Exit` | `Ctrl+Q` | Closes main window (with normal save/draft checks and exit confirmation if enabled). |
| `edit_undo` | `Undo` | `Ctrl+Z`, `Alt+Backspace` | Undoes edit in focused area: in programs its experiment edit, in session/protocol session or window edit according to `_history` choice. |
| `edit_redo` | `Redo` | `Ctrl+Y`, `Alt+Shift+Backspace`, `Ctrl+Shift+Z` | Redoes undone edit in corresponding area. |
| `view_full_screen` | `Full screen` | `F11`, `Alt+Enter` | Toggles full-screen mode of main window (`View` -> `Full screen`, menu check reflects state). |
| `session_rename` | `Rename session...` | `F2` | Opens rename dialog for current session (`Rename session`). |
| `session_next` | `Next session` | `Ctrl+Tab`, `Ctrl+F6`, `Forward`, `Ctrl+PgDown` | Switches to next session tab cyclically. |
| `session_previous` | `Previous session` | `Ctrl+Shift+Backtab` (equivalent to `Ctrl+Shift+Tab`), `Ctrl+Shift+F6`, `Back`, `Ctrl+Shift+Tab`, `Ctrl+PgUp` | Switches to previous session tab cyclically. |
| `session_go_1`..`session_go_8` | `Session 1` .. `Session 8` | `Ctrl+1` .. `Ctrl+8` | Jumps to tab with that ordinal number if open (nonexistent index is ignored). |
| `session_go_9` | `Last session` | `Ctrl+9` | Jumps to LAST tab in tab order (not ninth tab). |
| `settings_open` | `Preferences...` | `Ctrl+,` | Opens Settings window on last opened page. |
| `settings_keys` | `Keyboard shortcuts...` | none by default | Opens Settings window directly on `Keys` page. |
| `settings_export_profile` | `Export profile...` | none by default | Exports settings INI profile. |
| `settings_import_profile` | `Import profile...` | none by default | Imports settings INI profile with strict validation and summary. |
| `settings_reset_profile` | `Reset profile...` | none by default | Opens appearance profile reset dialog (three choices). |
| `help_licences` | `Licences` | none by default | Opens licences window (`Help` -> `Licences`). |
| `help_about` | `About ProtoBench` | none by default | Opens about window `About ProtoBench` with version and licence note. |
| `file_open_protocol` | `Open protocol...` | `Ctrl+O` | Switches current session to `Protocol` and opens protocol file dialog. |
| `file_save` | `Save` | `Ctrl+S` | Saves protocol of current session (active only when protocol editor `Save` is enabled - inactive `Ctrl+S` overwrites nothing). |
| `file_save_as` | `Save as...` | `Ctrl+Shift+S` | Switches to `Protocol` and runs protocol `Save as...` (NOT program save! For program file use `Save as...` button on program toolbar, which is separate and has no global shortcut). |
| `file_import_protocol` | `Import protocol...` | none by default | Switches to `Protocol` and imports file as a new unlinked draft. |
| `file_export_protocol` | `Export protocol...` | none by default | Switches to `Protocol` and exports copy without changing draft binding. |
| `view_layout_terminal` | `Layout: Terminal` | none by default | Built-in layout in `View` -> `Panel layouts`. |
| `view_layout_protocol` | `Layout: Protocol` | none by default | Built-in layout there. |
| `view_layout_measure` | `Layout: Measurement` | none by default | Built-in layout there. |
| `view_reset_layout` | `Reset layout` | none by default | Reset layout item in `Panel layouts` submenu. |
| `view_exchange` | `Exchange panel` | `Ctrl+J` | Shows/hides bottom `Exchange` dock and restores collapsed panel. |
| `view_connection_panel` | `Connection panel` | `Ctrl+B` | Shows/hides left `Connection` panel across session tabs (checkable item in `View` menu). |
| `view_terminal` | `Terminal` | `Alt+1` | Switches central work area of current session to `Terminal`. |
| `view_protocol` | `Protocol` | `Alt+2` | Switches central work area to `Protocol`. |
| `view_programs` | `Program` | `Alt+3` | Switches central work area to `Program`. |
| `view_plots` | `Plots` | `Alt+4` | Switches central work area to `Plots`. |
| `view_events` | `Events` | none by default | Selects `Events` tab in bottom dock (`exchange.show_tab(1)`, second tab). |
| `view_problems` | `Problems` | none by default | Selects `Problems` tab in bottom dock (`exchange.show_tab(2)`, third tab). |
| `session_reconnect` | `Reconnect` | `Ctrl+Shift+K` | `Session` -> `Reconnect` requests a new connection for the active session. |
| `session_devices` | `Devices...` | none by default | Opens device-name management window (`Session` -> `Devices...`). |
| `session_profiles` | `Connection profiles...` | none by default | Opens connection profiles window (item in `File` and button on connection panel). |
| `session_clear_exchange` | `Clear` | `Ctrl+L` | Clears `Exchange` log rows leaving `Events` and `Problems` tabs alone (`clear_log()`, `Session` menu item labelled `Clear`). |
| `capture_start` | `Start capture` | none by default | Starts session traffic capture in selected formats (`Session` menu and dock button). |
| `capture_stop` | `Stop capture` | none by default | Stops session traffic capture. |

The following six actions operate the **active session**. They appear on the `Keys` settings page and have no menu entries. Each shortcut works only when its panel button is available. The program shortcuts also bring `Program` into view. In earlier builds these actions displayed `Not available in this version yet.` (`common.not_implemented`).

| Action ID | Label | Default shortcut | Effect |
| --- | --- | --- | --- |
| `session_connect` | `Connect` | Unassigned | Opens a configured channel from `Closed` or `Connection failed`. |
| `session_disconnect` | `Disconnect` | `Ctrl+K` | Closes an open channel or cancels a connection attempt, including reconnection. |
| `program_run` | `Run` | `F5` | Starts a program with at least one step using the selected trial or real mode. During a pause, invokes `Resume`. |
| `program_pause` | `Pause` | `F6` | Pauses a running program. The current exchange can finish. |
| `program_stop` | `Stop` | `Shift+F5` | Cancels a pending start or requests a normal stop while running, paused or in `Hold`. |
| `program_step` | `Step` | `F10` | Runs one step while paused. |

After `Shift+F5`, wait for cleanup and check its result. To cancel an active exchange immediately before cleanup, use the separate `Emergency stop` button (Section 6.7).

### 9.7 Settings storage, INI protection, and S7 recovery

<a id="sec-settings-storage"></a>
Where the active INI settings file lives:

- on Linux by default: `$XDG_CONFIG_HOME/ProtoBench/ProtoBench.ini` when environment variable `XDG_CONFIG_HOME` is set to an ABSOLUTE path (empty or relative `XDG_CONFIG_HOME` is ignored per XDG spec), otherwise `~/.config/ProtoBench/ProtoBench.ini` (use `~` home notation; on macOS Qt INI settings also resolve to `~/.config/ProtoBench/ProtoBench.ini` for this specific file rather than CFPreferences plist store, per `config_dir` docstring);
- on Windows: `%APPDATA%\ProtoBench\ProtoBench.ini`;
- when launched with `--settings-file /path/to/stand.ini`, THAT exact file is used and sibling data folders (`profiles`, `drafts`, `examples`, `library_copies`) live beside it.

Sibling directories beside active settings file:

| Folder next to settings file | Contents and code creating it |
| --- | --- |
| `profiles/` | Connection profile `.json` files (`ConnectionFiles(path.parent / "profiles", version())` in `app.py`) and managed photometer simulator profile. |
| `profiles/backups/` | `.bak` backup copies of connection profiles (up to `20` per file) and inter-process folder lock file `.protobench-writer.lock` (checked for absence of symlinks so neither folder nor lock can be swapped for a symlink). |
| `drafts/` | Local drafts of unsaved protocols left via `Keep drafts` or held for session recovery (`EditorFiles(..., path.parent / "drafts")` in `app.py`). Draft-recovery tokens are recorded in `session/protocol_draft_<i>` and `session/protocol_cleanup_<i>` in INI; actual draft payloads live as files in `drafts`. |
| `examples/` | Two generated example files `photometer_protocol.json` and `photometer_program.json` written by `Open example: photometer simulator` (`example_file_paths(settings_path)`). |
| `library_copies/` | Isolated copies of library starter programs and their library protocols for `Open copy to run` (each time a new `<slug>-<hex12>` subfolder - created only in Extended build when library used). |

What is remembered between launches ("in the morning") - keys and recovery:

| State item | Stored where (INI keys) and how restored |
| --- | --- |
| Main window size and position | `window/main/geometry` (`MAIN_GEOMETRY` - Qt `saveGeometry()` bytes applied via `restoreGeometry()` in `_restore`; unreadable geometry falls back to safe default `1280 x 800`). |
| Dock positions, widths and visibility | `window/main/state` (`MAIN_STATE` - Qt `saveState()` bytes via `restoreState`), plus custom layouts `window/layouts` and last layout `window/current_layout` (`PanelLayouts`). |
| Session order, names, and which is active | `session/names` (name list), `session/auto_numbers` (metadata of automatic numbering so auto names translate correctly to new language and custom names stay untouched), `session/current` (active index `0..63`). Closing last tab replaces it with empty session and records that fact. |
| Connection-parameter draft of each session and chosen profile | `session/draft_0`..`session/draft_63` (`SESSION_DRAFTS` - serialized `ChannelDraft` via `connection_files.encode_draft`: channel type, chosen path/host/port or device, UART/TCP/UDP/USB settings and repeat settings) and `session/profile_ids` (`SESSION_PROFILES` - selected saved connection profile ID per session). On startup `_restore_drafts` applies them to panel WITHOUT auto-opening a port - channel stays `Closed` until you explicitly press `Connect` (`apply_draft` docstring states "Restore a session draft or open a saved profile, without opening any device"). Important bench safety guarantee. |
| Last opened protocol file per session | `session/protocol_0`..`session/protocol_63` (`PROTOCOL_PATHS` - absolute paths checked for absoluteness, no UNC bypass and no NUL characters, then queued via `queue_restore` for background reading after first window paint). Valid protocol opens in that session's editor. |
| Unsaved protocol changes you chose to keep | Keys `session/protocol_draft_<i>` and `session/protocol_cleanup_<i>` (`PROTOCOL_DRAFTS`, `PROTOCOL_CLEANUP` - validated by `valid_recovery_token`) plus draft files in `drafts`. At start `Restoring protocol...` (`editor.loading`) progress is shown, and an unrecovered draft protects its original file path from accidental overwrite (`A local draft still uses this file. Choose another file.` - `editor.recovery_path`). |
| UI language and theme | `ui/language` and `ui/theme` - read twice: safe pre-parser for splash and settings facade for main UI. |
| Protocol column widths/visibility, splitter ratios, preview stage | `protocol/columns` (column widths and hidden flags), `protocol/split` (table/properties splitter percent 15..85), `protocol/stage` (stage index 0..3 `Fields`..`On the wire`), `protocol/block_split` (table/frame strip splitter percent 15..90), and `protocol/block_scope` (selected `Where to edit` scope - `command`/`group`/`protocol`). |
| Program panel layout | `programs/split` (`PROGRAM_SPLIT` - program centre splitter ratio 15..85) and `programs/follow` (`PROGRAM_FOLLOW` - `Follow the step` flag). |
| Device details panel | `session/details_open` (`DETAILS_OPEN` - whether `All details` panel open). |
| Plot last look and last template | `plots/default_look` (`PLOT_DEFAULT_SETTINGS` - last plot look JSON) and `plots/last_template` (`PLOT_LAST_TEMPLATE` - last template name), saved templates in `plots/template_00`..`plots/template_63` and index `plots/template_index` - applied after first paint. |
| Last export parameters | `plots/export_last_folder`, `plots/export_layout`, `plots/export_format`, `plots/export_delimiter`, `plots/export_bom`, `plots/export_value_times`, `plots/export_image_format`, `plots/export_image_bg`, `plots/export_align_method`, and `plots/export_base_series` (all export keys have `in_profile=False` - per-computer working preferences, not transferred in appearance profile). |
| Custom keys, exit behaviour and log limit | Group `keys/<action_id>` (`keys/*` overridden shortcut lists), `behaviour/confirm_exit`, `behaviour/restore_sessions`, and `exchange/limit`, plus terminal settings (`terminal/period`, `terminal/count`, `terminal/ending`, `terminal/mode` - last mode `hex`, `text` or `command`, `terminal/buttons` - saved quick buttons) and log/capture settings (`exchange/decode`, `exchange/follow`, `exchange/view`, `exchange/clock`, `exchange/precision`, `exchange/columns`, `exchange/collapsed`, `capture/folder`, `capture/format`, `capture/size`, `capture/count` - last limits and capture settings, but ACTIVE CAPTURE ITSELF NEVER RESUMES AUTOMATICALLY on restart!). |
| Log time zone | `exchange/time_zone` stores `UTC` by default, `system` for the system time zone, or a zone ID. If the saved zone is unavailable, the log shows UTC. |
| Log column widths | `Events` uses `exchange/event_time_width` and `exchange/event_source_width`. `Problems` uses `exchange/problem_severity_width` and `exchange/problem_where_width`. Widths range from 1 to 8192 pixels, with 0 for the default width. The last column fills the remaining space. Choose `Restore display defaults` in the `Filter` menu to restore default widths and UTC. |

In the INI file itself values are stored as text (lists are JSON strings with escaped quotes, for example `[session]` `names=[...]`; window byte geometries `window/main/geometry` are stored as base64 strings of the `BytesCodec` codec, and nested slash-separated Qt group keys appear in sections such as `[window]` with key `main\geometry` - `QSettings` backslash group encoding is read back transparently by the facade).

**Protection against unsafe INI values (architecture A59).** PySide6 `QSettings` on an ordinary INI file tries to call Python `pickle.loads` for any value starting with `@Variant(` or similar Qt markers, which could execute arbitrary Python code before the window appears. ProtoBench closes this hole at TWO independent layers:

1. Its own strict pre-parser `profile_ini.py` reads the settings file as plain text BEFORE `QSettings` sees it: checks UTF-8, physical single-line values, single `=` separator, absence of control characters, duplicate keys, allowed section/key names, value syntax, and presence of the key in `SettingsRegistry` with a value type valid for that key's codec. Any value starting with `@` (a potential encoded-object marker) is rejected. A file format version newer than `FORMAT_KEY` (`CURRENT_FORMAT`) is refused rather than silently overwritten.
2. For Python's own snapshot and Qt's own settings (`QtProject.conf`) during startup initialization, Python installs a guard stub on `pickle.loads` while PySide6 is being configured and immediately restores the real `pickle.loads` inside a `finally` block so `multiprocessing` and external libraries behave normally. The program refuses to start if PySide6 is not using the guarded hook. On Linux Qt's own settings files (such as file dialog directory history in `QtProject.conf`) are redirected into a private folder under the app config folder (`QT_FOLDER` under `config_dir()`), and that folder is scanned by the same pre-parser at startup. (On Windows and macOS native file dialogs keep history in native registry `HKCU` or `CFPreferences` where `QSettings.setPath` does not redirect them, so the pickle guard carries the main protection there.)

**What happens when the settings file is damaged, unknown, or unreadable at startup.** The app uses `startup_issues` and `open_store` from `app.py`:

- Syntactically damaged or incompatible format file (`format_error` from `ProfileFormatError`): the bad file's bytes are moved aside next to the original location (original bytes preserved for user inspection, backup name built with rejection/timestamp suffix), settings start at defaults and are later saved as a clean verified file, and the status message `The settings file could not be read and was put aside; default settings are used.` (`settings.startup.reset`) is shown.
- File parsed, but contains unknown keys or individual unsafe/invalid entries (`check.dropped`): removed entries are dropped from the working set, the original file is kept beside it, and a localized notice with the exact count of removed entries is shown (CLDR plural forms of `settings.startup.dropped`, for example `{count} unknown or unsafe entries were removed from the settings file; the original was kept next to it.`). All remaining valid settings are preserved.
- File is physically unreadable (I/O error or read permission denied - `unreadable` `OSError`): `QSettings` NEVER opens this file and the file is NOT moved aside! Instead the app uses in-process `MemorySettingsStore`, settings start at defaults, and the status message `The settings file could not be opened ({reason}); default settings are used and changes are not saved.` (`settings.startup.unreadable`) is shown with the OS reason in `{reason}`. Because `MemorySettingsStore` is not backed by the file, **changes made to settings during this run are NOT saved to disk on exit** - this protects an important file from being overwritten with a blank default template when a network mount failed or permissions were temporarily wrong. Check permissions and the `--settings-file` path and restart.
- Every setting lives in `SettingsRegistry` with typed codecs and validators (`ChoiceCodec` checks allowed values, `IntCodec` checks min/max range, `BoolCodec` strict booleans, `StrListCodec` item count and length, etc.): a syntactically valid INI value that violates the codec domain (such as `ui/theme=neon123` or a negative log limit) falls back to that setting's safe default without crashing the window (quality rule 3).
- The facade detects concurrent external edits: `QSettingsStore` keeps an in-memory `FileSnapshot` of original file bytes and compares identity and content with disk at sync time; if another program changed the file externally, sync reports an external-change conflict, and writes use atomic replace from a temporary file so no half-written INI is left behind.

Active capture never auto-restarts on launch, channel ports never auto-open from drafts, and file protocols open only via verified background restore paths.

### 9.8 Licences, about window, and source offer

<a id="sec-licences"></a>
Open the `Help` menu and choose `Licences` to find a module's licence, check which components it uses and copy a licence with its notices. If you need the application version for a support request, choose `About ProtoBench` in the same menu. This window also identifies the application's `MIT` licence.

**Find a component**

1. In `Module`, choose `All modules` to browse the combined catalogue. Each component appears once. To narrow the list, choose `Desktop app` or one of the seven libraries (`ProtoBench Core`, `ProtoBench Frames`, `ProtoBench Transports`, `ProtoBench Observation`, `ProtoBench Storage`, `ProtoBench Engine`, `ProtoBench UI`). With an empty search, the window selects the module's own record first.
2. In `Name, source or licence`, enter part of a component name or ID, a source location or a licence identifier or label. The search ignores case and checks these fields only. It does not search inside the licence files.
3. For example, choose `ProtoBench Frames` and type `crcany`. This matches the source URL of `CRC RevEng catalogue (data)`. The counter at the bottom reads `Showing 1 of 3 components`. Press `Enter` to move to the tree and use the arrow keys to select a record.
4. Switching modules keeps your search. Clear the field to see every component for the selected module. Choose `Reset filters` to clear the search and return to the combined catalogue.

The window starts with `All modules` on first use. It remembers the module as soon as you select it and saves the window size and position when you close it. The search field opens empty. If the saved module is unavailable, the window opens the combined catalogue. Exporting a settings profile leaves out the module selection.

**Read the component details**

The `Components` tree shows only groups with matching records. `Program` and `Icons` contain ProtoBench materials. The other groups are `Qt and PySide6`, `Runtime`, `System libraries` and `Build environment`. Hover over a shortened name to read it in full. Select a component row to open `Component details`.

The card includes `Licence`, `Version`, `Copyright holder`, `Source code` and `What is used`. Some records show a label in place of a licence identifier, such as `Facts, no licence` for CRC parameters. The `Modules` field shows the component's role in each module that uses it, even when you filter the tree to one module.

| Label | Meaning |
| --- | --- |
| `Module licence` | The record for the module itself. |
| `Direct dependency` | The module uses the component directly. For example, both Frames and Storage use the CRC data. |
| `Transitive dependency` | The module needs the component through another module. Engine lists the CRC data once even though both Frames and Storage use it. |
| `Optional [usb]` | The component supports USB in Transports. The name in brackets identifies the optional feature. Transports also offers `serial` and `hid`, while Storage offers `yaml` and `regex`. |
| `Platform requirement` | The dependency applies under the stated condition. For example, the desktop app lists `sys_platform != 'linux'` for `hidapi`. |
| `Depends on the build` | The platform or packaging method determines whether the component ships in a particular build. |

The catalogue covers multiple builds. To check a particular release or collect notices for all modules or one library, see the [module and release instructions](../../packages/README.md#licences).

**Read and copy the full text**

Expand `Full licence text`. The `Licence text` area shows the main text followed by any accompanying notices. For example, the PySide6 record includes `Additional licence text: GPL-3.0.txt`. Switching languages translates the labels and headings while preserving the original texts.

Choose `Copy` to copy the selected component's full text and all additional sections to the clipboard, even when the text area is collapsed. The confirmation `Copied` appears next to `Close`.

- If the window reports `Module data is incomplete. Showing all available records.`, the module selector is disabled. You can read the available records, but you cannot establish which components belong to a specific module.
- If any file for the selected component is missing, empty or unreadable, the window reports `Could not load the full licence and notices. Check the application files.` The copy button is disabled. Check the installation and reopen the record after restoring the files.

**Qt note.** Selecting a component in `Qt and PySide6` displays the following note.

`The desktop app loads Qt and PySide6 dynamically. In a PyInstaller folder build, you can replace the libraries in _internal with your own build of the same version. A Nuitka single-file build extracts them at startup. The source code is available on written request for 3 years.`

<a id="sec-troubleshooting"></a>
## 10. Troubleshooting

### 10.1 Where to read diagnostics

<a id="sec-diagnostics"></a>
Before rebooting a bench or reinstalling the program, check three places inside the window: in most cases the cause is already written there in your language rather than buried in a traceback.

1. Main window status bar (bottom left). Shows latest explicit action result or refusal (`Profile saved.` equivalent in EN, channel error text, import refusal reason, preflight result, etc.). Message is stored as structured `Issue` with dictionary code and arguments, so switching language retranslates it instead of leaving stale language text. Stream rates `TX`/`RX` in KiB/s appear on right. Some actions (such as starting a run successfully) reset previous message, so read status bar right after an error occurs.
2. Bottom dock and its three tabs `Exchange`, `Events`, `Problems` (`View` menu toggles dock and selects tabs).
   - On `Exchange` with `Decoding` checked you see both `TX`/`RX` bytes and decode outcome: matched command (`Matched command: {command}` header and `{command}: {fields}` summary), unsolicited message, or rejection reason (`Rejected frame: {reason}`). Select a row to read full breakdown in right-hand `Record decoding` pane (`Select a record` hint when nothing selected). Manual terminal sends sent as raw bytes without a command `ReceivePlan` show chunk summary plus `Protocol decoding is unavailable. Only transport details are shown.` - that is a property of raw send, not a broken protocol. Sending via a program `Send command` step carries command response plan and produces decoded values like `lamp_off: A=0, status=0` in `Decoded` column.

![Exchange tab with frame log and selected row decoding panel in Dark theme](screenshots/en/dark/exchange.jpg)
   - `Events` tab shows columns `Time`, source, and message - log of channel events, state changes, timeouts, and actions. When empty, empty-hint label is shown. Quick open via `View` -> `Events` (no global shortcut by default).
   - `Problems` tab shows columns severity level, location, and description. Quick open via `View` -> `Problems`. Empty list shows its empty-hint text.
3. Editor-embedded problem panels.
   - In protocol editor, third tab of right properties group is `Issues ({n})` (`editor.problems`, RU `Проблемы (N)`), where `N` is current draft finding count. If count is `0` and `Save` is enabled, file passes structural and semantic checks without errors. Field error line below properties (`editor.position`) prints `Line {line} · {path} · {message}`. Problematic command rows also carry `Status` (`protocol.column.problem` = `Status`) column, and frame preview may be empty for invalid draft.
   - In `Program` area preflight failure opens coloured banner `problem_banner` listing validation errors and marks offending steps in problem/status column (`protocol.column.problem` / step issue column). Notes line below panel (`status_note`) prints extra status summaries including trial result and a dismiss button with accessible name `Dismiss` (`programs.problem.close`).

All diagnostic texts in window render as PLAIN TEXT (`Qt.TextFormat.PlainText` on error labels and record detail) rather than HTML: if an instrument sends `<b>` or `<script>` in response, window displays characters literally instead of rendering markup or fake buttons. Long byte fields in log table are shortened visually, but full content can be copied via `Copy` or written to capture file without display truncation.

If a message contains a short English technical token such as `session_busy` inside a reason string - some exception branches pass a technical reason token instead of a dictionary code (for instance `reason` in rebind error `Role {role} cannot be rebound: {reason}` can carry technical refusal token from compatibility check). Section 10.2 decodes both exact localized texts and such technical tokens.

### 10.2 Symptom - cause - remedy table

<a id="sec-trouble-table"></a>
Tables below quote exact English `en.toml` error strings (and give the dictionary key in parentheses where helpful) so you can match either screen text or code key. Remedies are ordered from least disruptive to most disruptive.

Channel ownership, connection state and shortcuts

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| `Another owner already holds this session's lease.` (`channel.error.session_busy`) or `Send` disabled with this reason during program | Session is busy: an experiment program or another owner's active transaction holds the single session lease. Manual terminal pass is closed for experiment lifecycle (also during pause/hold). | Do not send around program on this channel. To continue program use hold panel choices (`Retry step`, etc.). To regain manual control press `Stop` on `Program` area and wait for cleanup completion (status leaves `Running`/`Stopping`), or open a separate session tab to another free port. |
| `Manual sending is held by the session owner.` (`channel.error.manual_gate_closed`) | Transaction or program closed internal manual-send gate under its lease. | Wait for current transaction/step or finish run normally. Check the same port is not also open in a second session tab - keep one port on one session tab. |
| `This lease has been released or does not own the session.` (`channel.error.lease_released`) | Reuse of an already closed transaction lease (usually external script/API late callback). | Start operation as a fresh transaction through normal path (terminal after opening channel or new program run); do not reuse stored old transaction handle. |
| `Open the channel before sending data or changing its lines.` (`channel.error.not_open`) and `This action is not available in the current connection state.` (`channel.error.invalid_state`) | Channel not yet open, already closed, or in transition (`Opening...` / `Closing...`). | Wait for stable `Open` or `Closed` state and perform action again. |
| `The channel did not close within 2 seconds. Reopening is blocked until its worker stops.` (`channel.error.close_stuck`) and `The previous worker is still stopping; reopening this device is blocked.` (`channel.error.still_closing`) | Driver read/write thread stuck (often network drop, hung USB kernel call, or unresponsive device not answering OS cancel). A second worker on same device is intentionally forbidden to prevent double access. | For `still_closing` wait 5-10 s and try connect again. For persistent `close_stuck` physically unplug/replug USB or network cable so OS breaks hung I/O; if driver still holds interface, close window and restart ProtoBench (window close is time-bounded and will not hang OS forever). |
| `Only part of the command was sent. The connection was closed. Check the device before sending again.` (`channel.error.interrupted_frame`) | Write interrupted mid-frame (USB/UART unplug or TCP close during write). Instrument may have received part or whole frame from its buffer. | NEVER blindly press resend on a mechanical or power command. Reconnect channel, first perform safe state read and bring mechanism to known safe position, and only then repeat operation manually. |
| `Ctrl+K`, `F5`, `F6`, `Shift+F5` or `F10` has no effect | The active tab belongs to another session, the action is disabled or the binding has changed. | Select the session that owns the channel or program. Check the corresponding panel button and the shortcut on `Keys`. `F10` requires a pause. In `Hold`, use the decision panel (Section 6.7). |

Serial port issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| Port missing from `Device` list or vanishes right after pressing `Connect` | Charge-only USB cable without data wires, port claimed by modem service, missing USB-UART bridge driver, or device browning out. | Press `Refresh the list`, check OS `dmesg`/`lsusb` for UART bridge detection and `/dev/ttyUSB*`/`/dev/ttyACM*` (Linux) or COM number in Device Manager (Windows), replace with known data-capable USB cable, stop ModemManager or service grabbing port. |
| Open failure `The channel could not be opened: {detail}` (`channel.error.open_failed`) and warning `No access rights to the device for this user (on Linux: group dialout or a udev rule).` (`devices.warning.no_access`) | User not in serial-device owner group (`dialout` or `uucp` depending on distro) or lacks permission on `/dev/tty*`. | Ask administrator to add user to port group (on Linux admin runs `usermod -aG dialout <user>` then you MUST log completely out of desktop session and log back in for new group membership to apply - restarting app alone is not enough). Verify with `id`. |
| Port busy in another program (`PermissionError(13, 'Device or resource busy')` or busy message) | Another app (serial monitor, IDE, ModemManager, second ProtoBench copy, or second session tab) opened this port. With `Exclusive access to the port` OS enforces exclusivity. | Close other program/tab using port or choose different port. Keep `Exclusive access to the port` enabled on measurement stands to protect frames from interleaving. On Windows ports always open exclusively. |
| `Select a serial device or enter its path.` (`serial.error.port_required`) | Path field empty. | Choose detected port in `Device` or select `Custom path: rfc2217://, socket://, /dev/...` and enter path or URL. |
| `Only loop://, rfc2217:// and socket:// serial URLs are supported.` (`serial.error.unsupported_url`) | Unsupported scheme before `://` (e.g. `tcp://`) or `loop://` followed by non-`?` suffix (e.g. `loop://echo`). | Use plain device path (`/dev/ttyUSB0` or `COM3`) without `://`, or one of three schemes: `loop://`, `rfc2217://host:port`, `socket://host:port`. For local loopback use plain `loop://` (or `loop://?...` parameters). |
| `Enter a positive integer baud rate accepted by the operating system.` (`serial.error.custom_baud`) | Baud entered with zero, minus, decimal fraction, letters, or bridge driver rejects non-standard rate. | Enter positive integer (`9600`, `115200`, `460800`). For non-standard rate check bridge chip support (some low-cost bridges support only a fixed rate table). |
| `DTR`/`RTS`/`Break`/RS-485/buffer fields greyed out though port configured | Disabled by OS, endpoint type, or driver capability - reason is in field tooltip. | Hover mouse over disabled field and read `serial.capability.*` tooltip: `1.5 stop bits are unavailable on this POSIX system: pyserial would silently select 2 instead.`, `RX and TX buffer sizes can be set only on Windows.`, custom XON/XOFF unsupported by pyserial (`0x11` and `0x13` used), or `This UART or RS-485 setting is unavailable for virtual and network endpoints.` on `loop://`/`rfc2217://`/`socket://` or PTYs. |
| Settings revert after selecting another found port | Selecting device applies channel settings associated with device/profile (or saved profile re-applied). | Save parameter edits with profile `Save changes` before switching devices (watch ` (modified)` suffix), or re-enter parameters before `Connect`. Session parameter changes are saved as session draft `session/draft_N` on normal app exit. |

TCP, UDP, and TLS network issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| `The host name could not be resolved.` (`network.error.resolve_failed`) | Typo in DNS name, local DNS lacks record, or DNS connectivity lost. | Check host name in `Address and port`, check DNS, or temporarily enter device IP `192.0.2.50:5000` (`[2001:db8::50]:5000` for IPv6). |
| `The remote side refused the connection.` (`network.error.connect_refused`) | Nothing listening on given host/port (device off, server not started or on different port), or firewall actively rejects with TCP RST. | Check which TCP port server/device actually listens on. Compare by running built-in photometer simulator locally: if connecting to `127.0.0.1` simulator works, fault is on remote server or network path. |
| `The connection was not established in time.` (`network.error.connect_timeout`) | Unroutable host, firewall DROP without RST, wrong subnet/VLAN, or connect timeout too short for high-latency link. | Check route table, subnet mask, increase `Connect timeout, ms` (default `5000` ms), check firewalls on PC and routers between bench and device. |
| `The port is already in use.` (`network.error.port_in_use`) | `TCP server` listen port already bound by another process, or local `Bind port` of client/UDP occupied. | Find socket owner (`ss -ltnp` on Linux / `netstat -ano` on Windows) and close it or change bind port. `Reuse address (SO_REUSEADDR)` helps only OS-permitted restart cases, never lets two live servers listen on one port. `SO_REUSEPORT` unavailable on Windows. |
| `The operating system denied access to this address or port.` (`network.error.permission_denied`) | Binding privileged port below `1024` as unprivileged user on Linux or firewall rule block. | Use port `>= 1024` for listening (e.g. `5000` or `8000`), or have OS admin grant appropriate capability. |
| `This local address is not available on this computer.` (`network.error.address_unavailable`) | `Bind address` has IP not assigned to any active interface (e.g. stale IP from unplugged Ethernet cable). | Leave `Bind address` empty (`Empty - all local addresses`) or pick actual current adapter IP (shown in `All details` of interface or OS adapter properties). |
| `The network or host is unreachable.` (`network.error.unreachable`) | No route to destination network, unplugged cable/adapter, wrong gateway. | Connect physical network, check link light, subnet mask and gateway. For isolated direct bench link place PC and device in same static subnet (e.g. PC `192.168.10.2/24`, device `192.168.10.50/24` - illustrative numbers). |
| `Enter a valid host:port; IPv6 addresses use brackets.` (`connection.invalid_endpoint`) | Bad host/port pair: missing colon, spaces inside address, unbracketed IPv6 with port (`::1:5000`), or non-numeric port. | Write `host:port` strictly, e.g. `192.0.2.10:4000` or `[::1]:4000`. Remote port range `1` to `65535`. |
| `IPv4 and IPv6 addresses are mixed: use one address family per UDP socket.` (`network.error.address_family_mismatch`) | UDP socket bound for IPv4 (`0.0.0.0`) but remote host or multicast group is IPv6 (or vice versa). | Use one family for bind, remote address, and multicast interface: all IPv4 or all IPv6 (brackets in `host:port`). |
| `Select a connected client before sending.` (`network.error.peer_required`) and `No client is connected to the server.` (`network.error.no_clients`) | `TCP server` in `Selected client` mode has no peer chosen, no client connected yet, or chosen peer disconnected. | Wait for client and choose it in `To` peer list, or set `Send to` to `All clients` (if profile requires target `target_required` choose peer explicitly as demanded). |
| `The remote device closed the connection.` (`network.error.peer_closed`), `The selected client is not connected.`, or `The data was not delivered to any client.` (`network.error.send_failed`) | Remote device closed TCP socket on its side (reboot, watchdog, wrong protocol/TLS mode from client, idle close). | Reconnect via `Connect` or enable `Reconnect automatically`. If device drops immediately after first packet, verify wire bytes and frame signature - many controllers close socket on unknown signature. |
| `No sender to reply to yet: receive a datagram first or set a remote host.` (`network.error.no_sender`) and `Enter the remote host or turn on the reply to the last sender.` (`network.error.remote_required`) | `Reply to the last sender` enabled, but no datagram received since socket open and no explicit remote host set. | Either send/receive a datagram from device first, or turn off last-sender reply and fill `Remote host` and `Remote port` explicitly. |
| `The datagram is larger than the configured maximum size.` (`network.error.datagram_too_large`) | Packet length exceeds `Maximum datagram, bytes` (model max `65507`, user limit may be smaller). | Reduce packet length or raise max datagram field within UDP limit (`65507` max IPv4; keep physical path MTU in mind - avoid UDP payloads above 1472 bytes where losing one IP fragment loses whole datagram). |
| `Check the network settings: some values are not accepted.` (`connection.network.error.invalid`) / `Enter multicast group addresses separated by commas.` | Negative/malformed numeric socket field, bad port, or semicolon-separated multicast list. | Review edited fields in `TCP socket and timeouts` / `UDP` (non-negative integers, delay/buffer limits) and separate multicast groups with plain commas (`224.0.0.1, 239.1.1.1`). |
| `TLS on a server needs a certificate file.` (`network.error.tls_cert_required`) and `Choose a CA file for the custom trust settings.` (`network.error.tls_ca_path_required`) | TLS enabled on server role without cert path, or `Custom CA file` chosen with empty `CA file`. | Specify PEM server cert (and private key) files, and readable PEM CA cert for custom trust store. |
| `The CA file cannot be used as a trust store.` (`network.error.tls_ca_rejected`) | File has no trustable certificates (private key file, binary DER instead of PEM, or empty file). | Save public CA certificate in text PEM format (`-----BEGIN CERTIFICATE-----` blocks) and point to it. |
| `Symbolic links are not accepted for certificate and key files.` (`network.error.tls_file_symlink`), `The certificate or key path is not a regular file.` (`tls_file_not_regular`), or `The certificate or key file cannot be read.` (`tls_file_unreadable`) | Security rule rejects symlink (e.g. "latest key" symlink), directory, or unreadable file. | Point directly to real regular file (copy cert into protected bench folder as real file with `chmod 600` on private key). Size must also be at most `16` MiB (`tls_file_too_large`). |
| `Choose a client certificate file or turn off client certificate presentation.` (`network.error.tls_client_cert_required`) or `Choose a certificate or key file.` (`network.error.tls_file_required`) | Client cert presentation enabled without both cert and key paths. | Fill both `Certificate file` and `Private key file` with matching pair, or turn off `Present a client certificate` if server does not require it. |
| `TLS rejected the certificate or the private key.` (`network.error.tls_cert_rejected`) | Cert and private key do not match, broken PEM line endings, or DER format instead of PEM. | Verify key pair match (compare modulus fingerprints in OpenSSL), ensure PEM format and proper line breaks. |
| `The private key is encrypted: enter its password.` (`network.error.tls_password_required`) and `The password does not open the private key.` (`network.error.tls_password_rejected`) | Encrypted key file with empty `Key password (not saved)` or mistyped password (layout, leading/trailing spaces). | Enter correct password before connecting. Password is intentionally NOT saved between runs/sessions - security feature, not a memory bug. |
| `The server certificate did not pass verification: the chain or the host name does not match.` (`network.error.tls_verify_failed`) | `Certificate chain and host name` enabled, internal CA not trusted, connected IP/host differs from SAN/CN, or cert expired/not yet valid. | Point `Custom CA file` to internal root CA, check PC clock, and connect by DNS name on cert (or set `TLS server name (SNI and identity)` when connecting by IP). `Encryption only` (after `Enable encryption only`) removes server identity check, but exposes to MITM interception - fix CA/cert on production bench rather than disabling verification permanently. |
| `The TLS handshake failed.` (`network.error.tls_handshake_failed`) and `The TLS handshake did not finish in time.` (`network.error.tls_handshake_timeout`) | Plaintext service on other end while TLS enabled (or vice versa), TLS version/cipher mismatch, or server `Require` client cert that client does not send. | Check whether instrument supports TLS on that port and `Use TLS` matches both ends (plain control port and TLS gateway port often differ). When server has `Client certificates` = `Require`, enable and configure client cert on client. |
| UDP receive port not receiving though send works | Firewall blocks inbound UDP on local port, or instrument replies from ephemeral port to last sender while you listen on another port. | Check local `Bind port` and inbound firewall rule. If instrument sends from unpredictable port and answers last sender, enable `Reply to the last sender` so replies return from your bound port to actual sender address:port. |

USB and HID issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| `Access denied. Check device permissions and the USB driver. On Linux check the udev rules.` (`usb.error.access`) | No access permission on USB device node or `hidraw` for your UID (missing udev rule for this `VID:PID`). | Admin adds udev rule for exact `VID` and `PID` from `All details` (`prop.vid_pid`) in `/etc/udev/rules.d/` (e.g. `SUBSYSTEM=="usb", ATTR{idVendor}=="<4 hex>", ATTR{idProduct}=="<4 hex>", TAG+="uaccess"` for local active user or `GROUP="plugdev", MODE="0660"`), reloads udev rules, and user physically reconnects cable. `hidraw` nodes often need matching `SUBSYSTEM=="hidraw"` rule or parent-device rule too. |
| `Check that the selected USB interface uses WinUSB and close other applications using it.` (`usb.error.winusb`) | Windows generic USB interface bound to standard OS driver (HID or CDC serial) instead of `WinUSB`, or occupied by another app. | For generic Bulk/Interrupt on Windows bind interface to `WinUSB` per device vendor instructions (`.inf` or admin tool like Zadig), close competing apps. For USB CDC/ACM virtual COM port use `Serial port` instead of `USB generic`. Standard HID keyboards/mice/scanners fit `USB HID`. |
| `The interface is busy. Close the other application or check the driver binding.` (`usb.error.busy`) | Interface claimed by another program or Linux kernel driver (serial driver or another USB session). | Close other app/session using interface. On Linux with kernel driver attached enable `Detach kernel driver` (in active configuration) - temporarily detaches kernel driver for session and returns it on close. |
| `Detaching a kernel driver is available only on Linux.` (`usb.error.detach`) or wrong-configuration detach error (`usb.error.configuration`) | Detach flag enabled on non-Linux OS, or `Configuration` field differs from device active configuration. | Turn off `Detach kernel driver` outside Linux. On Linux read real `Active configuration` (`prop.active_configuration`) in `All details` and enter that exact number in `Configuration` (usually `1`). |
| `Could not restore the USB kernel driver. Reconnect the device and check the driver binding.` (`usb.error.restore`) | Detached kernel driver could not reattach on close (device re-enumerated itself and changed bus address). | Physically unplug and reconnect USB cable - OS re-enumerates and binds proper kernel driver fresh. Then refresh list in ProtoBench. |
| `Check the configuration, interface and alternate setting in device details.` (`usb.error.interface`) and `Check the endpoint addresses and transfer type in device details.` (`usb.error.endpoints`) | Interface/alternate number or `OUT`/`IN` addresses do not exist in active descriptor (e.g. IN endpoint missing `0x80` bit or taken from another interface). | Press `Refresh the list`, select device, press `All details` and read `Configuration` and endpoint groups (`Interface number`, `Alternate setting`, `Address`, `Transfer type` `bulk`/`interrupt`/`control`). Copy exact values into USB fields. |
| `USB transfer timed out. Check the device and timeout.` (`usb.error.timeout`) | Device did not answer within `Timeout, ms` (busy with long measurement, wrong IN endpoint, timeout shorter than measurement, or waiting for start-stream command). | Increase `Timeout, ms` for real measurement duration, verify `IN` and `OUT` addresses in details and device init sequence. For Interrupt transfers remember each transfer is a separate message. |
| `Incomplete USB transfer. Check the report or packet size before retrying.` (`usb.error.partial`), `The HID operation may still complete. Check the device before sending again.` (`usb.error.uncertain`), `USB transfer failed. Check the connection, interface, permissions and driver.` (`usb.error.io`) | Short write (fewer bytes sent than requested), USB disconnect mid-call, or close cancellation while command delivery is uncertain. | Check USB connector/hub reliability (plug device directly into PC port without long low-quality hub), verify HID report length (`Payload length, bytes` excluding `Report ID` byte added by program) and `Read limit, bytes`. After `partial`/`uncertain` do not blindly repeat power command - query current state with read command first. |
| `Use the control request button for IN transfers without a payload.` (`usb.error.empty`) and `Send exactly wLength bytes for a control OUT transfer.` (`usb.error.length`) | Mixed control-request send paths: pressed terminal `Send` for IN, or OUT byte count differs from `wLength`. | For IN (`bmRequestType` bit 7 set, e.g. `0x80`) press `Send control request` button in USB settings panel (reads up to `wLength` bytes). For OUT (bit 7 clear) enter exactly `wLength` bytes in `HEX` terminal and press `Send`. |
| `Input only. Select Output or Feature to send data.` (`usb.error.input`) and `Check the report ID and payload length. The length excludes the ID.` (`usb.error.report_length`) | HID `Report type` = `Input only` but trying to send, or payload length includes `+1` for Report ID. | For terminal sends select `Output and input` (`output`) or `Feature` (send via terminal, read Feature via `Read feature report`). Set `Payload length, bytes` strictly per report descriptor excluding `report_id`, and `Report ID` = `0` for unnumbered reports. |

Ethernet L2 issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| Warning `Raw frames need extra rights (on Linux: CAP_NET_RAW).` and error `Raw Ethernet access denied. Ask your administrator to grant CAP_NET_RAW to the application, then restart it.` (`ethernet.error.linux`) | Missing Linux capability `CAP_NET_RAW` for `AF_PACKET` raw socket as normal user. | Admin runs `setcap cap_net_raw+ep /path/to/folder/ProtoBench` on folder-bundle binary, verifies with `getcap`, then you fully restart ProtoBench. `setcap` on outer `.AppImage` does not apply inside squashfs - use folder build with capability or privileged launch policy. Re-running `setcap` is required after replacing binary or copying without extended attributes. |
| `Npcap is unavailable. Ask your administrator to install Npcap from npcap.com and restart the application.` (`ethernet.error.driver`) and warning `Npcap is unavailable.` | Npcap driver not installed on Windows. | Install Npcap from `npcap.com` as administrator and restart ProtoBench. Use modern Npcap rather than old WinPcap. |
| `Cannot open the Npcap adapter. Check the driver, adapter selection and your access rights.` (`ethernet.error.win32`) | Npcap installed, but adapter down/busy, GUID stale after hardware change, or insufficient open rights. | Press `Refresh the list` and select active adapter anew (check `Npcap device` in `All details`), close other sniffers (Wireshark), run with admin rights by agreement with bench admin if needed. |
| `Enter a destination MAC address, for example 02:00:00:00:00:01.` (`ethernet.error.destination`), `Use a unicast source MAC address or leave the field empty.` (`ethernet.error.source`) | Destination empty or formatted with hyphens/dots instead of colons, wrong length, all-zero, or multicast source. | Use hex pairs with colons (`02:00:00:00:00:01`), exact length 17, not all-zero. For `Source MAC` give unicast MAC or leave empty for adapter MAC. |
| `Enter a unicast MAC address for the device that replies.` (`ethernet.error.receive_source`) | `Destination MAC` is group/broadcast while `Receive from MAC` left empty, making expected peer multicast. | Fill `Receive from MAC` with unicast MAC of the specific device answering - then you can send to group and receive only from that known instrument. |
| `Use different MAC addresses for the local sender and the device that replies.` (`ethernet.error.self`) | Local source MAC equals replying device MAC `peer`. | Ensure `Source MAC` (or adapter MAC in `All details`) and peer MAC belong to different physical interfaces. |
| `Check the link and select an active Ethernet adapter.` (`ethernet.error.interface`) | Selected Wi-Fi/loopback/tunnel/VPN/PPP instead of wired Ethernet adapter, interface down (`is_up` false), or no carrier. | Choose wired physical Ethernet adapter (in `All details` verify `Kind` = `Ethernet`, `Enabled` = `yes`, `Cable connected` = `yes`, `Link state` = `up`) and plug Ethernet cable into active bench port. |
| `Check the Ethernet BPF syntax. Use only numeric values and the supported terms.` (`ethernet.error.bpf`) | Full tcpdump operators (`or`, `not`, `ip`, `port`, parentheses, names), field size not `1`, `2`, `4`, decimal with leading zero (`01`), or length above `256`. | Use only `and`-joined terms `ether src <MAC>`, `ether dst <MAC>`, `ether proto 0x88b5`, and `ether[offset:1/2/4] = <number>` (decimal without leading zero or `0x` hex). For VLAN inner EtherType check `ether[16:2] = 0x88b5` (`ether proto` sees outer `0x8100`). To test hypothesis clear `BPF filter` temporarily - MAC/VLAN/type filters remain active. |
| `Enable the 802.1Q tag to set the VLAN ID and priority.` (`enable_vlan`) or replies rejected with VLAN on | VLAN fields need VLAN checkbox, or VLAN `1` default enabled on untagged network / wrong VLAN. | On untagged network leave `Add 802.1Q tag` unchecked so untagged replies are not filtered and no tag sent. In VLAN enable checkbox and exact `VLAN ID` (`1..4094`). |
| `The payload exceeds the interface MTU. Shorten the message.` (`ethernet.error.mtu`) | Payload plus frame header exceeds adapter MTU (standard Ethernet MTU `1500`). | Shorten payload of command or use application-layer chunking supported by device; raw L2 frames are never IP-fragmented by OS. |
| `The adapter is busy. Close the other session or wait for the driver to finish before reconnecting.` (`ethernet.error.busy`) or `The driver did not confirm the send in time. Check the device before sending again.` (`ethernet.error.uncertain`) | Concurrent adapter access from another session or driver stall. | Close other sessions/sniffers on adapter. After `uncertain` check device state before repeating send. |
| Reply arrives, but last field decodes shifted or with extra trailing zeros | `Pad to 60 bytes` (on sender side or device NIC) padded short frame with zeros and `decode_frame` returns body tail without trimming. | Use length field in response framing, exact field sizes, and `optional: true` only on trailing fields - or account for fixed 60-byte body length so trailing zeros do not fall inside numeric field. |

Protocol, framing, checksum, and terminal send issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| `Enter two hex digits per byte. Check position {position}.` (`monitor.bad_hex`) | Odd hex digits between spaces, non-hex letter, or quotes in `HEX` terminal. | Separate bytes by spaces in pairs (`AA 55 01 0F`, not `A 5` or `AA-55`). Message position is 1-based (internal index 0-based). |
| `Invalid escape at position {position}. Use \r, \n, \t, \\ or \xNN.` (`monitor.bad_escape`) | Backslash followed by unsupported character in `Text` terminal (`\x1` missing second hex digit or `\0`). | Use only `\r`, `\n`, `\t`, `\\`, or `\x` plus exactly two hex digits (`\x00`, `\x16`, `\xFF` upper or lower case hex digits). Single NUL byte is `\x00`. |
| `Command` mode has a disabled `Send` button, or the log shows only transport details | The protocol is missing or still being checked, the request is invalid or the data was sent in a raw mode. | Open the protocol in this session, resolve any editor errors and check the request ID and JSON parameters (Section 3.7). Send in `Command` mode with `Decoding` enabled in `Exchange`. |
| `Unknown checksum algorithm: {name}.` (`checksum.error.unknown`) | Typo or incorrect case, for example `crc-16/modbus`. | Click `Choose CRC...` in `Set up frame and CRC...` or in the checksum block properties. Find the model and use its canonical name in the file, for example `CRC-16/MODBUS`. |
| Custom CRC width/poly/range errors (`checksum.error.width`, `poly_even`, field out of `{width}` bits) | Wrong type or value: width outside `1..64`, even `poly` (last hex digit even -> bit `x^0` zero), `init`/`xorout` exceeding `2^width - 1` or negative, `refin`/`refout` given `0`/`1` instead of `true`/`false`. | Use `width` `1..64`, odd `poly` without implicit top bit (e.g. `0x07` or `0x8005` - both odd), `init`/`xorout` within bit width, booleans `true`/`false` for `refin`/`refout`. Start from RevEng row of a known CRC of your width and tweak needed field. |
| `Data length {length} is not a multiple of the word size {word_size}.` word-length error (`checksum.error.word_length`) | `input_word_reverse` enabled and covered byte count not divisible by word size (5 bytes with 2-byte word). | Adjust checksum `range` so covered length is multiple of `input_word_reverse` (or use 1-byte word where reversal is identity and unnecessary). |
| Reference check mismatch (`frame.error.check`) | `check` reference value does not match computed checksum: wrong reference hex, wrong `byte_order`/`form`, or missing `check_input` for transformed CRC (default `"123456789"` not valid unchanged when `input_word_reverse` set). | Verify in Python with `registry.algorithm("CRC-16/MODBUS").compute(bytes.fromhex("04 03 02"))` and convert resulting integer to full-width big-endian hex (4 hex chars for CRC-16) for `check`. Keep `byte_order` and `form` separate from numeric `compute` result. |
| Received checksum mismatch (`receive.error.checksum`) and rising `Checksum errors: {n}` while frames visibly arrive | Device computes CRC with different parameters (poly/name, `init`, `xorout`, `refin`/`refout`), different coverage `range` (e.g. excludes `AA` sync and length byte while yours starts at `sync`), different result byte order, or text `form` instead of `binary`. | Copy several real wire RX frames from `Exchange` in HEX, pick one invariant or known CRC value, compute candidate ranges in Python for device spec algorithm, find exact `{from, to}` and `byte_order` of `crc` block, then check preview. Remember `range` covers WHOLE blocks by ID: if device CRC excludes length field, put length block outside CRC range (before `from`, or reorder layout). |
| Constant mismatch (`receive.error.constant`) in received frame | `const` block, `value` field, or `param` echo in response layout does not match bytes device actually sent (wrong command reply, firmware format difference, constant at another offset). | Compare raw received HEX byte by byte with `response.layout.blocks`. Check whether reply starts with status/address byte rather than command `code` - adjust `match` and leading `const`/`param` fields accordingly. |
| Length/framing errors (`receive.error.length`, incomplete frame, frame over `max_frame`) | `receive` mode misconfigured: `fixed` `size` differs from logical frame length; `length` has wrong `offset`, `size` or `adjust`; wrong terminator; frame exceeds `max_frame`; slow device answer exceeds timeout. | Determine exact logical frame size: exact `size` for `fixed`; for `length` check logical `offset` after prefix, field `size` (`1`/`2`/`4`) and `adjust` added to field value. With escaping remember `fixed`/`length` count LOGICAL bytes after unstuffing. Raise `max_frame` (up to `65536`) for huge packets and `Timeout, ms` for slow instrument. |
| `Reply timed out` (`monitor.timeout`) or step timeout `Step "{step}" timed out.` (`program.error.step_timeout`) | Instrument physically connected but sent no frame satisfying `response.match` within `timeout_ms`: wrong `match.mode` (`fixed` expecting `85` at 0 when device replies command code first), timeout too short for measurement, `TCP server` sent to wrong client, reply went to `unsolicited`, or frame rejected earlier for checksum/length. | Watch `Exchange` (temporarily disable errors-only filter): (a) no RX bytes at all -> check physical link, baud/port settings, device address and TCP-server peer target; (b) RX arrives marked rejected -> read rejection reason and fix length/checksum/constant; (c) RX arrives clean but stays unsolicited -> fix `match` (e.g. switch `fixed` to `echo` or correct `offset`/`bytes`/`param`) and raise `Timeout, ms` in protocol/role/step to match instrument datasheet response time. |
| `receive.error.match` response-match validation error | Invalid `match` combination (`param` ID not in command params, negative `offset`, empty `bytes` for `fixed`, or `next` on `unsolicited` command). | Open `Response layout...` and compare `match` against the five-mode table in 4.7: `fixed` and `param` require `offset` and `bytes`/`param`; `regex` requires `pattern` and positive `timeout_ms`; `next` only for outgoing `request`. |
| Marker/token/field decode errors (`receive.error.marker`, `receive.error.token`, `receive.error.field`) | Response field layout mismatches real payload: `after_marker` absent, `token` index exceeds parts split by `response.separator` (or wrong separator), field runs past end or cuts mid-number, or value not in `table`. | Check offsets against real response HEX: fix `after_marker` bytes, 0-based `token` index, `response.separator` (`" "` or `"\t"` instead of `","`), field `size`/type, `optional: true` strictly on trailing blocks. For alternate response lengths use `response.variants` with mutually exclusive `when`. |
| Variant mismatch / ambiguity (`receive.error.variant`, `receive.error.ambiguous`) | Conditions `when` in `response.variants` overlap or leave status values uncovered. | Make `when` conditions mutually exclusive and exhaustive (`status == 0` and `status != 0`, or `status == 0`, `status == 1`, `status >= 2`) referencing fields read earlier in layout. |
| Escaping errors (`escape.error.dangling`, `receive.error.escape`, substitution not allowed after escape) | Wrong `escaping` params (`xor` or preset mismatch, e.g. SLIP `0xDB` device configured as `custom` `0x7D`), wrong escaping `range` (unescaping unstuffed prefix/sync or failing to escape escaped prefix), or real link corruption. | Verify preset constants (`slip`/`hdlc`/`dle` or exact `custom` `escape`, `set`, `xor` uppercase hex) and `range` boundaries with device doc. Temporarily disable `enabled` in `escaping` and compare raw wire RX bytes to see actual markers (`0xDB`/`0x7D`) and stuffing boundary. |
| Byte rule marked `retargeted` or `out of range` in list, save/send blocked | Block move/split/merge/resize/delete shifted positions while numeric `index` of old rule stayed unchanged. | In `Byte rules` select marked item: `out of range` must be removed with `Remove byte rule` (or `index` fixed), `retargeted` needs verifying which block now sits at that index and correcting/removing rule. `Ctrl+Z` on last structural step can help compare. |
| Program command send fails though preview builds | Command `variants` declared, but session channel kind fits no variant `kinds` (or offline preview chose different `variant`), or required parameter missing value (`frame.error.parameter`). | Connect a session channel matching variant `kinds` or adjust `variants.kinds`. Pass required params in program step or set `default` in protocol `params` - `example` preview values never substitute on real send. |

Program, binding, preflight, hold, and cleanup issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| `Open an instrument session before running the program` (`programs.no_handles_reason`) on `Run` | No open session tab currently has channel in open state (real run needs at least one open channel handle). | Connect device via `Connect` on `Connection` panel and wait for `Open`. To test logic without instrument enable `Trial run on the simulator` first. |
| Empty roles error `experiment.no_roles` | `roles` array in experiment is empty. | Add at least one role with `id` and `protocol` reference in JSON experiment file and reopen it. |
| Role in `Role bindings` shows `No session bound` (`programs.bind.compat.unbound`) and unbound-role errors | Role session not connected, explicitly unbound earlier (`""` remembered and never auto-overwritten), or role bound to session whose channel closed. | Select desired open session in `Session` combo of role row in `Role bindings` and check `Compatibility` column reads `Compatible`. |
| `Incompatible` in `Role bindings` or an ID error (`experiment.compat_id`) | The selected session is unavailable or its protocol ID no longer matches the role. | Open the expected protocol and connect the channel, or choose a session with the exact ID shown under `Protocol`. |
| The role shows `Compatible`, but preflight reports `compat_command`, `compat_param`, `compat_param_type`, `compat_field` or `compat_response` | The ID matches, but the protocol lacks a required command, parameter or reply layout, or a type differs. | Check the protocol revision and the step settings. Resolve the errors before starting. Section 6.6 explains version and digest warnings. |
| Path escape `experiment.path_escape` (`ProtocolRef.file` outside experiment folder or OS device) | Absolute path in `ProtocolRef.file` (`/tmp/...` or `C:\...`), upward `../other.json` escape, or `/dev/...` device path. | Use relative file name only, placed next to program file in same folder (e.g. `"meter.json"`), with no `..` and no leading slash. |
| Timeout errors: `timeout_missing` preflight error, `program.error.step_timeout` step timed out | Step timeout resolves to `0` (inherited from command/role) and none of role/command/protocol set positive timeout, or real device reply took longer than step budget. | Set explicit positive `Step timeout, ms` larger than expected response time (`wait_frame`, `settle`, `parallel` require `>= 1` ms anyway), or check role `response_timeout_ms` and protocol timeout. For `settle` increase `timeout_ms` if device stabilizes slower than default 5 s. |
| Expression errors (`program.error.expression`, unknown name/function) | Syntax error, chained comparison `a < b < c`, decimal comma in fraction, lowercase `true`/`false` instead of `True`/`False`, unlisted function (`u24(...)` - only `u8/u16/u32/u64` widths exist), or malformed field reference. | Fix using 6.4: `True`/`False`, decimal point `.`, single comparison joined with `and`, three-segment reference `role.command.field` (`meter.read_temp.temp`), functions strictly from whitelist. Test in trial run first. |
| Variable type errors (`program.error.variable_type`, `experiment.type_mismatch`) | Assigned expression or prompt `input` reply yields wrong type for declared `Variable.type` (operator typed non-numeric text into `float`/`int` variable, expression returned string for `int`). | Declare matching `type` in `variables` (`int`/`float`/`bool`/`string`), matching `initial`, and state expected format in prompt `message` (e.g. `Enter integer channel count, e.g. 4`). |
| Parallel conflicts: `parallel_role`, `parallel_write`, `parallel_read_write` | Two branches in `ParallelStep` use one channel/role or race on shared variable. | Assign concurrent branches to DIFFERENT roles (and different physical channels), write shared variables sequentially BEFORE or AFTER parallel block (merge branch results after parallel block via `Set variable`). On shared physical bus with multiple addresses send sequentially rather than parallel branches on same role. |
| Warning `branch_empty` (branch contains no steps) | Empty `steps: []` branch in `parallel` or `if`. Warning only, does not block run - but under `join: any` an instant-finished empty branch can win first-success immediately and cancel all real working branches! | Always fill branches with real steps before using `join: any`, or remove unneeded branch from `branches` (respect minimum `MIN_BRANCHES` = 2 branches in `parallel`). |
| Warning skew exceeded `program.warning.skew_exceeded`, entering hold/stop if `on_error` = `hold`/`stop` | Actual first sends of branches in `parallel` diverged by more than `max_skew_ms` (one channel busy with prior transaction, slow open, or differing network latency). | Ensure prior queues drain before parallel block, check preceding `period_ms`/`retries`, and use realistic `max_skew_ms` for two separate network instruments (e.g. `10` ms may be physically unreachable with network jitter - raise `max_skew_ms` or set `null` in file if logging skew suffices). |
| Loop overrun message (`program.error.overrun`) or period-late notices | For `LoopStep` with `on_overrun` = `"stop"` body of one iteration (exchange + processing + inner `wait`) exceeded `period_ms` and grid tick came late. | Increase `period_ms` comfortably above worst iteration time including `retries` and response timeout (`timeout_ms` * `(1 + retries)` plus in-body waits), or set `on_overrun` to `"skip"` (no phase shift, no catch-up bursts - suits most measurement loops) or `"shift"` (phase shift acceptable). |
| Cleanup deadline error `experiment.cleanup_deadline` and `cleanup_kind`/`cleanup_role`/`cleanup_variable` errors | Sum of worst-case `timeout * (1+retries)` (for awaiting sends) plus `duration_ms` waits exceeds `deadline_ms`, or forbidden step kind (`loop`/`if`), other role's command, or variable without `initial` / with dot. | Recalculate `deadline_ms` above `worst` with margin (1.5-2x), or reduce `timeout_ms`/`retries` of cleanup sends, or use fire-and-forget `await: "none"` only deliberately where reply confirmation is unnecessary (0 worst contribution, but confirmation unchecked). Keep steps strictly to this role's `send`, fixed `wait`, `log`, with constant or initialized variable expressions. |
| Program appears stuck on `Operator prompt` step and tab shows ` [operator prompt]` | Awaiting real human answer: `prompt` `on_timeout` defaults to `continue`, BUT `continue` fires only after `timeout_ms`, and when `timeout_ms` is not set prompt waits for operator indefinitely until button pressed. | Switch to `Program` tab, find `Operator prompt` banner (with several choose one in `Pending prompts ({count})`) and respond: `Continue`/`No` or type value into `Operator response` and click `Continue`, or click `Stop program`. For unattended benches set `timeout_ms` and desired `on_timeout` (`"continue"`, `"hold"`, `"stop"`) on `prompt` in file. |
| Program entered `Hold` after link drop and reports session open again | Session reconnected, runner intentionally awaits operator confirmation (`HoldChoice.RETRY`) so interrupted step is not restarted blindly. | Check physical device state after reconnect and press `Retry step` in hold panel. If session still closed press `Reconnect` first and wait for `Open`. |
| `Role {role} cannot be rebound: {reason}` (`hold.rebind_feedback_err`) and rebind refused | Role is NOT in `HOLD` state (`Rebind and retry` button is for hold state only), or `Select a session` combo points to session with different/incompatible protocol or closed channel. | Confirm program status really is `Hold` (for ordinary pre-run binding use `Session` combo in `Role bindings` - works outside HOLD). For hold rebind open matching protocol on target tab and connect channel to `Open`, select session in hold combo and click `Rebind and retry`. |
| `Cleanup result` card shows role verdict `device unreachable` or `failed` and warning summary not all roles completed cleanup | One or more roles could not execute cleanup: port disconnected/cable pulled (`device unreachable`), or shutdown command did not confirm within `deadline_ms` (`failed`) - so safe power-off is not confirmed by device. | DO NOT walk away from bench assuming lamp/heater is off just because program finished! Physically check heaters, lamps, valves, and actuators and put them in safe state manually (bench switch or power button), restoring cabling/power if needed. Only after physical verification press `Acknowledge`. |
| Shutdown (`Stopping`) hangs a long time and `Stop` button or `Emergency stop` does not instantly release cleanup | Both normal stop and emergency stop transition INTO role cleanup, but a cleanup command itself is waiting inside its `deadline_ms` (or channel close waits on driver up to its limit) - pressing `Stop` again during `STOPPING` is ignored by E25 protection. | Wait maximum `deadline_ms` of current cleanup stage (`Cleanup stage {stage} of {total}` shown with limits). If bench is already physically safe or instrument mains is manually cut and you want overlay closed immediately, press `Abandon cleanup` and confirm in separate dialog `Abandon cleanup` knowing warning that instruments may remain unsafe. |
| Window does not close on exit or closing session due to drafts prompt, or `A local draft still uses this file. Choose another file.` (`editor.recovery_path`) | Unsaved protocol edits have local recovery draft in `drafts/` not yet reattached to original file path, and you try to save another document over that exact file. | Save current/new protocol via `Save as...` to a DIFFERENT file (not occupied by earlier draft), or return to original file and choose draft fate in dialog (`Save`, `Discard`/`Don't save`, or `Keep drafts`). If offered to delete unrecoverable corrupt local draft, confirm only if draft has no needed work - otherwise copy `drafts` folder next to settings file to backup first! |

Plots, export, and spreadsheet issues:

| Symptom or UI text (EN) | Likely cause | Remedy |
| --- | --- | --- |
| A program is running but no curve appears in `Plots`. | No time-axis plot is bound to a matching numeric series, the program has yet to record a value, or a simulator trial is running. | Open `Plots` in the same session and press `Plot`. Check the series ID, role and `Plot point` step (Section 7.1). |
| Empty plot with `No series` (`plots.empty.title`) and no curve button, or `There are no plots yet` on image export | No canvas created yet in plot area (empty state). | Click `Add series` on empty card or `Plot` on toolbar - canvas with default series appears and enables styling and image export. Tabular export from live plot panel also requires at least one canvas (`has_canvases`). |
| Alignment error missing `row_id` or `Unknown alignment method or invalid alignment parameter` (`plots.err.bad_alignment`) | `By row (rows)` chosen while points arrive without `row_id` (plain time samples carry no `row_id`), or negative/`NaN` `max_gap_ms`/`max_row_skew_ms`. | For ordinary time streams from different channels choose `Linear interpolation (linear)`, `Previous value (hold)`, `Nearest value (nearest)`, or `Auto (rows or linear)` with `Same record step (rows auto)` unchecked. Use `rows` only with sources genuinely tagged by one record step carrying `row_id`. Keep `Max gap (ms)` non-negative finite number. |
| Many gaps on plot or large `Dropped points: {count}` with `linear`/`hold`/`nearest` | Role series sampled with large phase offset and `Max gap (ms)` too small (default `Auto` = 3x larger nominal period is tight on jittery network), or points outside shorter X series lifetime (no extrapolation ever). | Check real sampling periods and set explicit `Max gap (ms)` slightly above normal spacing (e.g. 3-5x median interval for network jitter, still physically meaningful so real outages are not bridged). Tail gaps after end of shorter series are normal. With `hold` verify holding previous value across gap is physically valid (for instantaneous events prefer `nearest` or `linear`). |
| Derived series missing or points dropped, `derived_base`/`derived_input`/`derived_expr`/`expression` errors | Wrong `base` ID in `Series`, misspelled input series names in `expression`, invalid `expr` function or exceeded `expr` budgets, or domain errors (`log10` of `0` or negative `t` for `-log10(t)`). | Check `base` and series IDs in `series` array match exact strings, and expression syntax uses 6.4 whitelist. `log10` and `ln` require `> 0` and `sqrt` `>= 0`: filter invalid domain before computing log rather than substituting fake numbers. |
| Second Y axis enabled, but curve not visible or squashed at zero | Curve `Curve Y axis` left at `Left`, or two quantities on very different scales (e.g. `0..0.5` and `0..100`) squash one to flat line. | In `Curves` set curve's `Curve Y axis` to `Right`, label `Right Y axis title` and `Right Y axis unit`, and check right scale range mode. Often better to add separate second plot via `Plot` with shared X instead of two units on one frame. |
| Colour/palette errors (`bad_color` `A colour must be written as #RRGGBB`, palette must have 8 different hex colours) | Colour written as `red` or short `#FFF` or without `#`, or palette has duplicate colours or count other than 8. | Write colours as full 7-char `#RRGGBB` (`#1A7F37`) and exactly 8 DIFFERENT colours in palette list. |
| Template errors (`bad_name`, `too_many_templates`, `unknown_key`, `missing_key`, `version`, `template_exists`) | Name longer than 64 chars, leading/trailing spaces or `/` `\`; all 64 library slots used; hand-edited JSON has invented/misspelled key or wrong schema version; or file with same name already exists on disk (no-overwrite protection). | Use short name without slashes/edge spaces; save old templates to `.json` and overwrite slot under existing name (or remove unused). For template file choose new file name in save dialog. When hand-editing template JSON change values of existing keys only without adding invented keys or altering version. |
| Export fails with `Export failed: {error}` (`plots.export_failed_summary`) or target refusal | Destination folder not writable (permissions or offline network drive), file open/locked by Excel on Windows (atomic replace of locked file fails), symlink target, or unrelated protected `run.json` in folder during run CSV export. | Close `.csv`/`.xlsx` in Excel and retry (also close in LibreOffice to be safe); choose local writable folder with free space; enter real file path not symlink; for `run.json` conflict choose clean empty subfolder. Atomic temp-file write means previous version of your file stays undamaged on any error. |
| CSV/XLSX export saves nothing on `Export` or immediately shows `There are no plots yet` (`plots.no_plots_reason`) | Exporting from live plot panel with zero canvases (`has_canvases` False), or explicit plot source has no points (`total_pts == 0` refused by default `allow_empty=False` in `export_plot_data`). | Create canvas with `Plot`/`Add series` and supply data (live buffer collector allows `allow_empty=True` for non-empty series list with 0 points -> headers-only CSV, whereas missing canvas or empty explicit source refuses). |
| Excel opens CSV showing dates or text instead of numbers (`25.3` turns into date), glues columns into one, or XLSX shows leading `'` on text | Double-clicking CSV bypassed import wizard and used system delimiters (file `,` vs Excel locale `;` or reverse; dot decimal parsed as date separator in comma-decimal locale). Leading `'` in XLSX is deliberate formula-safety guard, not error. | For important data do not open CSV via plain double-click: in Excel use Data -> From Text/CSV, set encoding `65001: Unicode (UTF-8)` (or enable `Add BOM for spreadsheets` in export dialog for double-click), and pick exact `Column delimiter` (`Comma`, `Semicolon`, or `Tab`) matching export dialog. Set decimal separator to `.` (period). Or use `XLSX` format - numeric cells are strictly numeric and text cells safely stored as text without import dialogs. |
| No `run.json` appeared next to an XLSX file | The workbook stores a summary on the `meta` sheet. | Open `meta` for counts, `clean_finished` and `outcome`. For the detailed recovery report, export a CSV from the saved run or the full run folder (Section 8.5). |

### 10.3 Backups, safe reset, and diagnostic package

<a id="sec-backups-reset"></a>
Where backup files physically live (verified in sources). Program copies previous contents automatically on every overwriting save - you do not have to remember manual backups before each experiment, but knowing paths helps recovery:

| File type | Main file location | `.bak` backup location | Count and file-name format |
| --- | --- | --- | --- |
| Connection profile `.json` | `<settings folder>/profiles/<file name>.json` (managed profiles named `<32 hex>.json`; user profiles get safe generated file names). | Sibling `backups` subfolder right beside it: `<profiles folder>/backups/`. | At most `20` copies per file (`MAX_COPIES = 20` in `connection_files.py`). Name `<original name>.<20-digit ns time>-<32 hex uuid>.bak`. Copies older than newest 20 deleted on next save. |
| Protocol file (`protobench.protocol`) in `.json`, `.yaml`, or `.ini` | Folder where you saved it in bench project. | Subfolder `backups` beside protocol file (`path.parent / "backups"` in `_backup` of `packages/storage/src/protobench_storage/formats/files.py`). | Also at most `20` copies per file (trim `previous[MAX_COPIES - 1:]`, `MAX_COPIES = 20`, same `.<20 digits>-<32 hex>.bak` pattern). Previous bytes copied before overwrite (on format migration original pre-migration version backed up on first save). |
| Program/experiment file via shared `Files` port | Your project folder with experiment `*.json`/`*.yaml`/`*.ini`. | Folder `backups` next to experiment file (`formats/files.py`). | Up to `20` versions in `backups`, atomic write of `.bak` copy itself. |

Backup safety rules:

- Program never stores symlinks as `.bak` files: entries in `backups` must be regular non-symlink files (`not p.is_symlink() and p.is_file()`), and both `backups` folder and lock `backups/.protobench-writer.lock` are checked for absence of symlinks. Do NOT replace `backups` with a symlink - profile writes are then refused as suspicious.
- `backups` folders can grow with old channel settings and protocols: archive and clean old `backups` manually ONLY while program is CLOSED (or not writing that file), and never delete the latest `.bak` copies needed for rollback.
- To restore an earlier connection profile do not hand-copy `.bak` into live directory: open `Connection profiles...` and click `Restore from backup...` (or `Import...` whose filter accepts `*.json *.bak`) and import needed `.bak` through verified path. For protocol in `backups`, copy desired `.bak` to a temporary working file such as `restored.json` in scratch folder (or type `*.bak` name in open dialog), open in `Protocol` editor, and `Save as...` to working folder. Do not rename `.bak` in place to `.json` inside `backups` - keep backup intact.

Safe reset when program misbehaves after settings changes. Distinguish two kinds of reset and never use the broad one to fix what a narrow reset fixes:

1. Soft reset of appearance and keys only (built-in, safe): menu `Settings` -> `Reset profile...` (or `Reset profile...` button on `Profile` page). Dialog explicitly states connection profiles, protocols, and programs stay (`settings.profile.hint`). Prefer `Export and reset...` - first save backup `*.ini` of current appearance profile into bench folder, then confirm reset. Connection profiles in `profiles/` stay in place; look, theme, language, and custom shortcuts return to factory defaults (if only keys are broken, `Reset all` on `Keys` page resets just hotkeys).
2. Resetting one damaged settings INI manually while preserving all data folders: if window fails to start normally, saved geometry is off-screen so you cannot reach buttons, or INI is physically corrupted and program reports settings file put aside:
   - close all ProtoBench copies (verify no hung window remains in process manager locking file);
   - find settings file: default `~/.config/ProtoBench/ProtoBench.ini` on Linux (or under `$XDG_CONFIG_HOME/ProtoBench/`), `%APPDATA%\ProtoBench\ProtoBench.ini` on Windows, or your custom `--settings-file` path;
   - DO NOT delete file and DO NOT touch `profiles`, `drafts`, or `backups` folders! Rename settings file, e.g. from `ProtoBench.ini` to `ProtoBench.before-reset.ini` (or copy it to a separate archive folder). On next start without `--settings-file` (or with same `--settings-file` now pointing to absent path) program creates clean default INI, while `profiles` (connection profiles and their `backups`), `drafts`, and `examples` remain in same parent folder and are available to clean session;
   - on first start with clean INI choose theme and language again, pick connection profiles afresh from profile selector on connection panel, and open protocol files anew via `Open protocol...`. If you want to restore one specific setting (such as `ui/language` or `ui/theme`) prefer switching in UI (validated by registry codecs) or edit `[ui]` section in new clean INI with program closed;
   - if bench runs with `--settings-file /path/to/stand.ini`, after manual reset always launch with the SAME `--settings-file` flag, otherwise program opens general user default INI rather than bench INI.

What to attach to a bench problem report (so issue is reproduced in minutes rather than weeks) - review and redact sensitive details before sending to third parties:

1. Version and launch info: output of `./ProtoBench --version` (or `Help` -> `About ProtoBench` version `0.1.0.0`), OS version/kernel (`uname -a` on Linux or Windows build), distribution form (PyInstaller folder build vs AppImage), and whether `--settings-file` was passed.
2. Channel type and exact settings: screenshot of `Connection` panel with `Main settings` expanded and `More settings` groups you edited (Sections 3.2-3.5 exact field labels and values including selected port/address; if IP is confidential substitute documentation IP while noting IPv4/IPv6 and port number), plus whether TLS is enabled and verification mode (`Certificate chain and host name` vs `Encryption only`).
3. Status bar error text and contents of `Events` and `Problems` tabs (copy text via selection/`Copy` or write exact message as text, not only tiny-font photo). For program preflight error copy full `problem_banner` text with step names.
4. Minimal reproducible protocol and program files: replace proprietary instrument/command names with neutral names while keeping exact layout bytes, checksum/escaping parameters, and `response.match` that reproduce error (use Section 11.2 template to build a synthetic 5-10 line example with same failure without revealing commercial protocol). Attach program JSON with `roles` and `steps` when problem involves a program.
5. Raw byte recording around failure: enable `Start capture` in `JSON Lines` format (hex bytes and metadata without column truncation) or `CSV` for 30-60 seconds around reproducing the fault. Remember window warning: captures may contain sensitive device data, and TLS capture records decrypted plaintext payloads without session keys. Open capture in text editor and remove private fields from the excerpt shared for support without losing relevant bytes. TLS encryption keys themselves are never dumped and key password is never saved in settings.
6. Set-aside settings file copy: if startup message says settings file was put aside or had entries removed, attach preserved original backup (after checking for personal user names in paths if that matters).

<a id="sec-appendices"></a>
## 11. Appendices

### 11.1 Building from source and deploy.py

<a id="sec-build-appendix"></a>
Run `deploy.py` from the repository root. Both Client and Extended use Nuitka by default. The executable stage of `ci.py` uses the same selection. A build error stops the process without changing builders.

```bash
# Creates venv312 via uv, installs locked dependencies from uv.lock, and runs quick check preset:
python3 ci.py --preset quick

# Run the application from source (Linux/macOS shell):
venv312/bin/python -m protobench

# Check version and run self-check with real exchange through internal simulator:
venv312/bin/python -m protobench --version
```

```bash
# Build and check the Nuitka executable and create a ZIP
venv312/bin/python deploy.py

# Choose PyInstaller explicitly and keep just the verified folder
venv312/bin/python deploy.py --builder pyinstaller --no-package
```

Before running `deploy.py`, dependencies including the `standalone` extra (pinned `pyinstaller==6.22.3` and pinned `nuitka==4.3.5`) are installed into `venv312`. A normal local CI gate is `venv312/bin/python ci.py` with no arguments (default preset `gate` from `ci-presets.json`: 12 stages - `env`, `format`, `lint`, `types`, `i18n`, `test`, `coverage`, `fuzz`, `security`, `bench`, `exe` and `licences`; `mutation` is not part of default preset and is never run without explicit decision). Tests and test data are NEVER packaged into the executable (`tests/` excluded by build packaging rules).

Nuitka requires a C compiler and writes a single executable under `build/release-nuitka`. Specify `--builder pyinstaller` to build a folder under `build/release` and a Windows ZIP or Linux AppImage. The AppImage comes with its runtime source archive.

`deploy.py` flags (`main()` of `deploy.py` on this master - 5 flags):

| `deploy.py` flag | Values, defaults, and behaviour in code |
| --- | --- |
| `--no-package` (`store_true` flag, no value, default off) | Do not package output into AppImage/`.zip` (leaves PyInstaller folder only, or Nuitka onefile folder without `.zip`). Build checks (`package.check_build`), real binary `--check-start` (`package.check_start`), and frozen serial smoke all run BEFORE packaging step, so they still execute and pass with `--no-package`. |
| `--edition {client,extended}` (choice string, default `"client"`) | Build edition: `client` (public build without library manifests) or `extended` (verified reference protocol library and starter programs). For `client` passing `--library-input` is FORBIDDEN (`library_input is only allowed for the extended edition`); client library folder is verified by `verify_built_library(folder, None, edition="client")` to have no manifests. Unknown `--edition` value is rejected by `argparse` with exit code `2`, while internal validation/build failures print a single clean `error: ...` line to stderr with exit code `1` and NO Python traceback (`except (ValueError, RuntimeError)` in `main()`). |
| `--library-input PATH` (`Path`, default `None`) | Path to verified FLAT library folder for `extended` edition. Required with `--edition extended` (without it error `--library-input is required for the extended edition`). Folder must contain `manifest.json` and `programs_manifest.json` and ONLY flat `.json` files declared in those manifests with matching digests, `id` and `version`. |
| `--release-root PATH` | Override the output root for the selected builder. |
| `--builder {nuitka,pyinstaller}` | The default `nuitka` produces one executable. Select `pyinstaller` explicitly to ship a folder. Both build modes check startup, serial communication and any bundled reference library. |

**Release folder names and contents.** Per convention 14.4 a PyInstaller release folder name follows `ProtoBench-<version>-<builder>-<builder version>-python<python version>-<os>-<arch>` (Linux example: `ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-linux-x86_64`). Extended builds append `-extended` to the folder name so an extended build never overwrites or mixes with the public Client folder (and a custom `--release-root` further isolates outputs). For Nuitka the name uses `-nuitka-<nuitka version>-` in place of `-pyinstaller-<pyinstaller version>-` inside default `build/release-nuitka`. Inside the PyInstaller release folder are:

- the executable launcher `ProtoBench` (on Windows `ProtoBench.exe`);
- hidden service folder `_internal` containing all Python modules, resources (themes, `locales` dictionaries, `schemas`, icons and `licences.toml`), PySide6/Qt libraries, pyusb/libusb, numpy and pyqtgraph. Never move files out of `_internal` and never copy the executable alone without `_internal` - always carry and launch the release folder as a whole;
- for extended builds, additionally the verified library folder under `_internal/protobench/resources/library/` with exact verified file set and manifests. In a Client build these library manifest files are absent. For Nuitka onefile, the single `ProtoBench` executable unpacks its runtime payload into a private temporary directory at launch by itself, so you still distribute the folder (or its `.zip`) as released.

**Windows build checks.** Each builder writes the four-part version from the package metadata into both the file and product versions of `ProtoBench.exe`. Each component must be in the range `0` to `65535`. The build reads back both numeric versions before startup and fails if either is missing or differs.

The `licences` stage checks every file in the Linux and Windows PyInstaller folders it finds under `build/release` against `licences.toml`. Windows path matching ignores case. An `.exe`, `.dll` or `.pyd` needs a matching binary pattern. If a file lacks a record, check its origin and licence before adding a specific path to the relevant component.

On Linux explicit PyInstaller packaging produces the neighbouring `<release folder name>.AppImage`. After copying or downloading AppImage to another Linux computer give it execute permission (`chmod +x <file>.AppImage`). If FUSE mounting is unavailable or disabled on the target system, modern AppImage type2 runtime supports extraction-and-run via `--appimage-extract-and-run` or environment variable `APPIMAGE_EXTRACT_AND_RUN=1` (the exact variable used by `deploy.py` itself in `check_appimage`). If assigning Linux capabilities with `setcap`, apply `setcap` to an unpacked folder binary rather than to a compressed AppImage file (capability on AppImage wrapper does not grant raw socket right to the inner program cleanly) - keep the unpacked PyInstaller folder build handy for raw Ethernet `CAP_NET_RAW` use.

All binary checks in `deploy.py` rely on honest `--check-start`: the executable opens a window and performs a real protocol and loop exchange through the internal simulator rather than merely starting and hanging. Builds also run `frozen_serial_smoke`. Presence of `CHECK-START OK` with exit code `0` and matching `pyproject.toml`/`uv.lock` is the basis of release trust, which is why exact Python and builder versions are fixed in the release folder name.

**Environment requirements for building from source.** Building follows pinned project versions: Python `>=3.12,<3.14` (project pins Python 3.12 via `.python-version` and `venv312` for `uv`), PySide6 pinned in `pyproject.toml` for consistent Qt ABI and hooks (upgrading PySide6 without checking pickle guard and native hooks is not supported without full matrix verification), `uv` for locked sync, a C toolchain not needed for normal PyInstaller builds, and standard Linux utilities (`readelf` from `binutils` for shared-library checks of PyInstaller output and AppImage tooling). Building Nuitka additionally requires a C compiler (`gcc`) and `patchelf` for ELF binary patching on Linux. Verify exact available flags on your source revision with `venv312/bin/python deploy.py --help`.

Version numbering of program releases uses four components `MAJOR.MINOR.PATCH.TWEAK` (summary of `VERSIONING.md` relevant to application users):

| Component bumped | When bumped | Example change and new number after `2.3.4.5` |
| --- | --- | --- |
| `MAJOR` | Breaks public interface (window or command line) or binary compatibility guarantee. If one release touches several levels, highest level wins and components to its right reset to zero. | Removing `--settings-file` flag so scripts cannot select separate INI -> `3.0.0.0`. |
| `MINOR` | New backwards-compatible feature without breaking public interface, deprecation with compatibility preserved, or (on `0.x` line) settings format change migrated automatically at startup via `Settings.migrate()` preserving old values. | New optional CLI language flag whose absence uses saved setting as before -> `2.4.0.0`. |
| `PATCH` | Bug fix preserving public contracts and formats. | Fixing TCP server serving already-connected clients while a new client's TLS handshake runs -> `2.3.5.0`. |
| `TWEAK` | Changes that alter no functionality, behaviour, or compatibility (docs, build, tests, resources without behaviour change). | Adding automated test for shortcut persistence in profile export -> `2.3.4.6`. |

### 11.2 Verified sample protocol and test vectors

<a id="sec-verified-example"></a>
Everything in this appendix was executed against real code of this build. Protocol `demo_meter` is synthetic and generic: it contains no private instrument identifiers and is ideal as a minimal starting template and as a regression vector when editing blocks or checksums.

Complete JSON file `demo_meter.json` (`protobench.protocol`, `format_version` = 1):

```json
{
  "format": "protobench.protocol",
  "format_version": 1,
  "app": {
    "version": "0.1.0.0"
  },
  "protocol": {
    "id": "demo_meter",
    "name": "Demo Bench Meter",
    "version": "1.0.0",
    "byte_order": "big",
    "encoding": "ascii",
    "description": "Synthetic bench meter protocol for manual examples"
  },
  "defaults": {
    "layout": {
      "blocks": [
        {
          "id": "sync",
          "kind": "const",
          "bytes": "AA"
        },
        {
          "id": "cmd",
          "kind": "code"
        },
        {
          "id": "len",
          "kind": "length",
          "size": 1,
          "range": {
            "from": "cmd",
            "to": "body"
          }
        },
        {
          "id": "body",
          "kind": "payload"
        },
        {
          "id": "crc",
          "kind": "checksum",
          "algorithm": "CRC-8/SMBUS",
          "range": {
            "from": "cmd",
            "to": "body"
          }
        }
      ]
    },
    "receive": {
      "mode": "fixed",
      "size": 4
    },
    "timing": {
      "response_timeout_ms": 300,
      "retries": 1
    }
  },
  "tables": [
    {
      "id": "status_codes",
      "name": "Status codes",
      "entries": [
        {
          "id": "ok",
          "name": "OK",
          "value": 0
        },
        {
          "id": "sensor_fault",
          "name": "Sensor fault",
          "value": 1
        }
      ]
    }
  ],
  "commands": [
    {
      "id": "read_temp",
      "name": "Read temperature",
      "code": "04",
      "params": [
        {
          "id": "channel",
          "type": "u8",
          "default": 1,
          "min": 1,
          "max": 16
        }
      ],
      "payload": [
        {
          "id": "chan_field",
          "kind": "field",
          "type": "u8",
          "param": "channel"
        }
      ],
      "example": {
        "channel": 2
      },
      "response": {
        "match": {
          "mode": "echo"
        },
        "layout": {
          "blocks": [
            {
              "id": "rc",
              "kind": "code"
            },
            {
              "id": "temp",
              "kind": "field",
              "type": "i16",
              "scale": 0.1,
              "unit": "C"
            },
            {
              "id": "status",
              "kind": "field",
              "type": "u8",
              "table": "status_codes"
            }
          ]
        }
      }
    },
    {
      "id": "set_point",
      "name": "Set setpoint",
      "code": "05",
      "params": [
        {
          "id": "target",
          "type": "i16",
          "default": 250,
          "min": -100,
          "max": 500
        }
      ],
      "payload": [
        {
          "id": "target_field",
          "kind": "field",
          "type": "i16",
          "param": "target"
        }
      ],
      "overrides": {
        "layout": [
          {
            "id": "crc_modbus",
            "op": "set",
            "block": "crc",
            "props": {
              "algorithm": "CRC-16/MODBUS"
            }
          }
        ]
      },
      "response": {
        "match": {
          "mode": "fixed",
          "offset": 0,
          "bytes": "85"
        },
        "layout": {
          "blocks": [
            {
              "id": "ack_mark",
              "kind": "const",
              "bytes": "85"
            },
            {
              "id": "result",
              "kind": "field",
              "type": "u16"
            },
            {
              "id": "status",
              "kind": "field",
              "type": "u8"
            }
          ]
        }
      }
    }
  ]
}
```

Canonical sha256 `digest` of this document computed by `Codec(lazy.load)` is `822024f11231168f998d1bb4b1f2ac8721d9c218aeaab81a2ff3024227d9234b`. We verified identical digest after saving to JSON, re-encoding to YAML and reading back, and re-encoding to INI and reading back.

Block-by-block role in `read_temp` request assembly:

| Block ID | Kind (`kind`) | Role in request build | Example for `read_temp` with `channel` = `2` |
| --- | --- | --- | --- |
| `sync` | `const` | Constant sync byte before frame body: `"AA"`. NOT included in `length` or `crc` ranges below. | `AA` (1 byte) |
| `cmd` | `code` | Selected command's `code`: for `read_temp` `"04"`, for `set_point` `"05"`. | `04` (1 byte) |
| `len` | `length` | Length field `size` = `1` byte with range `cmd` to `body` inclusive. Range covers command byte `cmd` (1), `len` itself (1, since `len` lies between `cmd` and `body` in active block list), and payload `body` (`chan_field` = 1 byte). Total `1 + 1 + 1 = 3` -> writes `0x03`. | `03` (1 byte) |
| `body` | `payload` | Slot expanding command's `payload` array: for `read_temp` it is `chan_field` of type `u8` with `param: "channel"`, so parameter `channel` value is written. | `02` (1 byte - channel `2`) |
| `crc` | `checksum` | Algorithm `CRC-8/SMBUS` (RevEng poly `0x07`, init `0x00`, no reflections, xorout `0x00`), range `from: "cmd"` to `to: "body"` - computed from `cmd` through end of `body` including `len` between them, excluding `sync`. Inherits `byte_order` `big`. | `9A` (CRC-8 of `04 03 02` equals `0x9A` = decimal 154) |

Verified wire vector for `read_temp` with `channel` = `2`:

| Byte index | Byte HEX | Block | Meaning |
| --- | --- | --- | --- |
| `0` | `AA` | `sync` (`const`) | Constant start marker. |
| `1` | `04` | `cmd` (`code`) | `read_temp` command code. |
| `2` | `03` | `len` (`length`) | Covered length `cmd`..`body` = 3 logical bytes. |
| `3` | `02` | `body` -> `chan_field` (`u8` field) | Parameter `channel` = 2. |
| `4` | `9A` | `crc` (`checksum`) | CRC-8/SMBUS of bytes `04 03 02`. |

Whole TX frame hex: `AA 04 03 02 9A`.

Response matching and decoding for `read_temp`: `response.match` is `{"mode": "echo"}` and `response.layout.blocks` are `rc` (`code`), `temp` (`i16`, `scale` = `0.1`, `unit` = `"C"`), `status` (`u8`, `table` = `status_codes`). Protocol `receive` is `fixed` with `size` = `4` - which is the 4-byte response length (`rc` 1 + `temp` 2 + `status` 1), NOT including request prefix `AA` or CRC byte (request CRC is not repeated in response layout).

Verified response bytes `04 00 FD 00`:

| Field (`id`) | Bytes and range (`start`..`end`) | Raw value and order | Published value and unit |
| --- | --- | --- | --- |
| `rc` (`kind` = `code`) | Byte `0` (`0..1`), hex `04` | Matches command code `b'\x04'`. | Response code field (matched by `echo`). |
| `temp` (`kind` = `field`, `type` = `i16`, `scale` = `0.1`, `unit` = `C`) | Bytes `1..3` (indices `1` and `2`), hex `00 FD` | Signed integer `0x00FD` = `253` big-endian. | Formula `253 * 0.1 + 0` gives `25.3`, unit `"C"`. |
| `status` (`kind` = `field`, `type` = `u8`, `table` = `status_codes`) | Byte `3` (index `3`), hex `00` | Integer `0`. | Value `0` (member of `status_codes`: entry `id` `"ok"`, `name` `"OK"`, `value` `0`). |

Second command `set_point` demonstrates command-scope checksum override and parameter range validation:

```json
"overrides": {
  "layout": [
    { "id": "crc_modbus", "op": "set", "block": "crc", "props": { "algorithm": "CRC-16/MODBUS" } }
  ]
}
```

With `target = 300` (`0x012C`, `i16` big-endian payload), command `set_point` code is `05` and `len` = `3` covers `cmd`..`body` (`05 03 01 2C`? Note: `cmd` 1 byte + `len` 1 byte + `body` `i16` 2 bytes = `4` -> `len` byte is `04`). Exact verified wire vector for `set_point` `target = 300` is `AA 05 04 01 2C 64 41` with default `byte_order: "big"` checksum bytes (CRC-16/MODBUS over `05 04 01 2C` = `0x6441` -> bytes `64 41` big-endian). If you override checksum block with `byte_order: "little"` the last two bytes become `41 64` instead. Response layout is `match` mode `fixed` with `offset` `0` and `bytes` `"85"` (`ack_mark` const `85`, `result` `u16` big-endian, `status` `u8`), so `receive` `fixed` size for that response must be `4` logical bytes (for the sample `85 01 2C 00` decode gives `result` = `300` and `status` = `0`; adjust protocol `receive.size` when switching between different response lengths or use per-command/variant receive settings so both commands frame cleanly).

How to try `demo_meter` without hardware: save JSON above as `demo_meter.json`, create a tiny W20 simulator device bound to `ChannelKind.TCP_CLIENT` whose rules match templates for `read_temp` (with `params` `{"channel": 2}` and `values` `{"temp": 253, "status": 0}`) and `set_point` (with `params` `{"target": 300}` and reply values matching its layout) and run `tcp_server` on `127.0.0.1` per Section 5.2. Connect `TCP client` session to `127.0.0.1:<server.port>`, open `demo_meter.json` in `Protocol`, and run `Send command` steps to see decoded `temp` = `25.3` and `result` = `300` in `Exchange`. For `demo_meter` you can also compute its CRC directly with `from protobench.domain.checksums import registry; registry.algorithm("CRC-8/SMBUS").compute(bytes.fromhex("04 03 02"))` which returns `0x9A`.

![Protocol editor of demo_meter with block strip and CRC block selected](screenshots/en/dusk/protocol.jpg)

### 11.3 Verified sample experiment

<a id="sec-verified-experiment"></a>
Below is a complete experiment document `demo_temp_scan` referencing protocol `demo_meter` from 11.2 by relative file name `"demo_meter.json"` and pinned canonical `digest` `822024f11231168f998d1bb4b1f2ac8721d9c218aeaab81a2ff3024227d9234b`. Save it as `demo_temp_scan.json` in the SAME folder as `demo_meter.json` (`ProtocolRef.file` is relative to program folder).

```json
{
  "format": "protobench.experiment",
  "format_version": 1,
  "id": "demo_temp_scan",
  "name": "Demo temperature scan",
  "roles": [
    {
      "id": "meter",
      "protocol": {
        "id": "demo_meter",
        "version": "1.0.0",
        "digest": "822024f11231168f998d1bb4b1f2ac8721d9c218aeaab81a2ff3024227d9234b",
        "file": "demo_meter.json"
      },
      "title": "Bench meter",
      "response_timeout_ms": 300,
      "cleanup": {
        "deadline_ms": 2000,
        "steps": [
          {
            "id": "cleanup_off",
            "kind": "send",
            "send": {
              "role": "meter",
              "command": "set_point",
              "params": {
                "target": 0
              }
            }
          }
        ]
      }
    }
  ],
  "program": [
    {
      "id": "scan_loop",
      "kind": "loop",
      "steps": [
        {
          "id": "read_step",
          "kind": "send",
          "send": {
            "role": "meter",
            "command": "read_temp",
            "params_expr": {
              "channel": "idx + 1"
            }
          }
        },
        {
          "id": "rec_step",
          "kind": "record",
          "series": [
            "temp_c"
          ]
        },
        {
          "id": "inc_step",
          "kind": "set",
          "variable": "iterations_done",
          "value": "iterations_done + 1"
        }
      ],
      "count": 4,
      "period_ms": 200,
      "index": "idx"
    }
  ],
  "app": {
    "version": "0.1.0.0"
  },
  "variables": [
    {
      "id": "iterations_done",
      "type": "int",
      "initial": 0
    }
  ],
  "series": [
    {
      "id": "temp_c",
      "title": "Temperature",
      "unit": "C",
      "source": {
        "role": "meter",
        "command": "read_temp",
        "field": "temp"
      }
    }
  ]
}
```

What each element does:

| Element | Content in file and meaning |
| --- | --- |
| Root | `id` = `"demo_temp_scan"`, `name` = `"Demo temperature scan"`, `app.version` = `"0.1.0.0"`. Codec fills model defaults for omitted optional root fields: `fault_policy` holds on step error (`on_step_error: "hold"`) and on disconnect (`on_disconnect: "hold"`), `reconnect_wait_ms` `30000` ms, `hold_timeout_ms` `600000` ms, `on_hold_timeout` `"stop"`. |
| Role `meter` | `id` = `"meter"`, `title` = `"Bench meter"`, `protocol` references `"demo_meter.json"` with pinned digest above, `response_timeout_ms` = `300` ms. Cleanup block `cleanup` has `deadline_ms` = `2000` ms (default `stage` `1`) and one safety send `set_point` with `target = 0` (drive setpoint back to safe zero even if main loop was stopped midway). |
| Variable `iterations_done` | Type `int`, `initial` = `0` - counts successfully completed and recorded iterations. |
| Series `temp_c` | Title `"Temperature"`, unit `"C"`, value source `SeriesSource`: role `meter`, command `read_temp`, response field `temp` (decoded value of `temp` after `0.1` scaling from protocol). |
| Top-level step `Loop` (`kind`: `"loop"`) | `id` = `"scan_loop"`, `count` = `4` (four passes), `period_ms` = `200` ms (iteration start period grid), `index` = `"idx"` (local iteration index `0, 1, 2, 3`), with 3 child steps in `steps`. Shown in program tree as expandable node with children (like loop in 6.2 screenshot), even though `Add step` button in GUI adds top-level steps only. |
| Child 1 `Send command` | `id` = `"read_step"`, command `read_temp` on role `meter`, parameter `channel` set via `params_expr` expression `"idx + 1"` (not fixed literal): pass 1 reads channel `1` (`idx = 0` -> `1`), pass 2 channel `2`, pass 3 channel `3`, pass 4 channel `4`. Step `timeout_ms` omitted -> `300` ms role `response_timeout_ms` used; step `retries` JSON default `0` (one attempt per step in this file model). |
| Child 2 `Plot point` | `id` = `"rec_step"`, `series` = `["temp_c"]`. Records the temperature after the reply. For a real run, see Section 7.1 to plot the series. |
| Child 3 `Set variable` | `id` = `"inc_step"`, variable `iterations_done`, `value` expression `"iterations_done + 1"` - increments counter by `1` after each pass (`1` after pass 1, `4` after pass 4). |

Verified results from running this exact document through `DryRunDriver.run_document` with preflight against `BoundProtocol` for role `meter`:

- preflight issues list was empty (`0` findings, zero `Level.ERROR` and zero `Level.WARNING` against matching `demo_meter` model);
- default `outcome` = `completed` (`Completed` localized label);
- virtual elapsed time = `610` ms at `time_scale = 1.0` with scaled wall time `610` ms, and at `time_scale = 10.0` virtual elapsed remains `610` ms while scaled wall time is `61` ms;
- semantic journal contains `22` entries in both runs, and role cleanup verdict map reports `done` (`completed`) for role `meter` (`deadline_ms` 2000 vs worst `300` ms cleanup send budget passes cleanly).

To run it in the GUI window for real frames instead of virtual dry-run numbers, bind protocol simulator server with `read_temp` and `set_point` rules (Section 5.2 pattern, with request templates generated for parameter combinations `channel` 1..4 or per rule `params` matching `read_temp` values and `set_point` `target` values - remember parameterized commands need a rule per parameter combination your script wants simulator to distinguish), connect `TCP client` session on `127.0.0.1:<port>`, open `demo_meter.json` on that session's `Protocol` tab and `demo_temp_scan.json` on `Program` tab, confirm `Role bindings` maps `meter` to that session with `Compatible` and channel is `Open`, then press `Run` on `Program` toolbar (leave `Trial run on the simulator` unchecked for real TCP exchange). Turn on `Start capture` in `Exchange` beforehand to save all decoded replies to disk.

### 11.4 Glossary and screenshot provenance

<a id="sec-glossary-provenance"></a>
This glossary keeps one consistent vocabulary across manual prose, interface, and format files. Basis is real labels of `en.toml` and `ru.toml` (with initial capital adjusted at start of a sentence). Note that a few legacy dictionary strings use synonyms `session` / `seance`-equivalents (`Maximum records per session: ` vs Russian `Предел записей в сеансе: ` and `Choose sessions` vs `Выбор сеансов`) - manual prose consistently uses `session`, while backticks always quote literal dictionary string as-is.

| English term in manual / UI | Russian term in manual / UI | Connection to program concept |
| --- | --- | --- |
| `session` (`Session 1`, `Session` menu) | `сессия` (`Сессия 1`, menu `Сессия`) | Tab with its own channel, connection draft, editor protocol, and undo stack. Socket connects only on explicit user command. |
| `connection` / `channel` | `подключение` / `канал` | `Connection` is left configuration panel; channel is an open transport session object (`ChannelSession`) in worker thread, not merely kind of link. |
| `baud rate` (`Baud rate`) | `скорость, бод` (`Скорость, бод`) | UART symbol rate in bauds (`baudrate`, default `115200`), not payload bits/s or bytes/s. |
| `parity` (`Parity`) | `четность` (`Четность`) | Parity check (`none`, `even`, `odd`, `mark`, `space`). |
| `flow control` (`Flow control`) | `управление потоком` | Hardware RTS/CTS, hardware DSR/DTR, or software XON/XOFF (`FLOW_CONTROLS`). |
| `checksum` (CS in prose) | `контрольная сумма` (КС) | `checksum` block algorithm (`SUM8`/`XOR`/CRC etc.); terminal counter `Checksum errors: {n}` counts checksum failures of received frames. |
| `escaping` (byte-stuffing) | `экранирование` | Substituting byte pairs to protect reserved byte values (`slip`, `hdlc`, `dle`, `custom` XOR), unrelated to HTML or JSON quote escaping. |
| `preview` (frame preview) | `предпросмотр` | Computed frame of chosen command/variant without sending to device, including stages and byte provenance; preview values come from `example` (`Preview values...`). |
| `override` and `scope` | `переопределение` and `скоуп` | Layered patch of settings, layout, and byte rules with priority protocol -> variant -> group -> command -> single send. |
| `copy` / `your copy` (`Create your copy`) | `копия` (`Создать свою копию`) | Editable user protocol with new random 32-hex `id` and `x-library` origin marker from source reference. |
| `Create my copies` | `Создать свои копии` | Saving a coherent set of cloned protocols plus retargeted `.json` program into chosen folder as one transaction set. |
| `Open copy to run` | `Открыть копию для запуска` | Materializing verified library originals into `library_copies` cache with protocol loading in sessions and one-shot auto role rebinding on connect. |
| `reference protocol` (`Bundled protocol library`) | `эталонный протокол библиотеки` | Manifest entry of Extended library with frozen `version` revision and sha256 `digest`, opened strictly read-only. |
| `template` (request or plot) | `шаблон` | In protocol `Append request template...` - parameterized request-layout template; in plots `Template` - saved plot appearance and structure (without measured points). |
| `role` (`Role`) | `роль` | Named instrument slot in experiment (`roles` of `protobench.experiment`) bound to an open session in `Role bindings`. |
| `simulator` | `имитатор` | Local or model device emulator; built-in example starts `Photometer simulator` on `127.0.0.1`. |
| `trial run` (`Trial run on the simulator`) | `пробный запуск` | Check of experiment document execution; in current standard window runs `DryRunDriver` virtual execution on virtual clocks without physical port. |
| `hold` (`Hold`, `HOLD`) | `удержание` | Pause of starting new main steps due to fault with held step and `hold_timeout_ms` deadline, waiting for explicit operator decision on `Program hold` panel. |
| `cleanup` / `cleanup block` (`Cleanup block`) | `блок завершения` | Final role block of safe shutdown commands with stages `stage` and `deadline_ms`; per-role verdict shown in `Cleanup result` card. |
| `alignment` and `skew` | `выравнивание рядов` и `разнос` | Aligning series values onto common X times (`rows`/`linear`/`hold`/`nearest`) without extrapolation, bounded by `max_gap_ms` and row skew `max_row_skew_ms`. |
| `monitor` and `guard` | `монитор` и `защита` | Background periodic poll `Monitor` (consecutive miss budget `max_misses` on `period_ms` grid) and reaction rule `Guard` with boolean `when` and action `pause`/`stop`/`emergency_stop`. |

Provenance and honesty of screenshots in this manual. All illustrations in `screenshots/` were captured by external automated capture of the REAL RUNNING built binary of ProtoBench Client edition (PyInstaller folder bundle), not drawn in a graphics editor and not mocked with HTML. The used bundle was built from source commit `c865be572f2463e61be17543389b31f8f7128120` (full commit SHA recorded in `source_binary_build_sha` of image manifest `screenshots/manifest.json`), built on Linux x86_64 with Python 3.12 and PyInstaller 6.22.3 (folder name `ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-linux-x86_64`). Before capture the executable passed its official `--check-start` flag with real exchange through internal simulator (`check_start_ok` = `true` in manifest and `CHECK-START OK` line saved in `check_start_output` manifest field).

Across all screenshots:

- each image uses the theme named in its path (the 9 colour themes available in that build from `resources/themes`: `light`, `dark`, `ocean`, `forest`, `graphite`, `nord`, `sepia`, `dusk`, and `sunrise`) and stated language (`ru` or `en`) at interface scale 100% (`scale` = `1.0`) for committed illustrations. A separate set of screenshots at `QT_SCALE_FACTOR=2` (200%) is built for CI artefacts (per policy of keeping theme-and-scale screenshot sets as CI artefacts without pixel-diff comparison, since font rendering differs across machines and would cause false pixel-diff failures);
- the bundle is public Client build - `_internal/protobench/resources/library` contains no `manifest.json` and no `programs_manifest.json`, so no reference or private library protocol can physically appear on screenshots (capture script refuses to run against a bundle containing library manifests). All protocol content used (synthetic `demo_meter` from 11.2 or built-in `w30_photometer` teaching protocol) and channel/environment settings are synthetic, and simulator serving connection/program/exchange shots is the public built-in photometer simulator UX35 on loopback `127.0.0.1`;
- settings of every child process were passed via isolated `--settings-file` inside a fresh temporary directory with separate isolated `XDG_CONFIG_HOME` (so even Qt's own `QtProject.conf` never touches real user configuration directory). Temporary paths used by the capture script live outside the user home and contain no personal directory names. After capture each child process is terminated cleanly and its simulator server closes;
- window content was driven from outside the process via OS accessibility interface AT-SPI and X11 XTest on that child window only (plus keyboard shortcuts `Alt+1`..`Alt+4`, `Ctrl+J` and AT-SPI default button actions), with no test-only flags, hidden commands, or debug buttons added to application code;
- saving to compact colour JPEG used Qt `QImageWriter` (JPEG quality `82` by default) with size and non-blank pixel checks (pixel brightness standard deviation non-zero - solid black or grey rectangles are rejected by script and verifier). For every file `screenshots/manifest.json` records relative path, `lang`, `theme`, `scale`, `screen`, pixel `width` and `height`, exact `bytes` count, file `sha256`, source binary label and build commit, flags `check_start_ok` and `non_blank`, and measured brightness `stddev` - integrity of every image can be verified independently from that manifest by script or documentation test.
