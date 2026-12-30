<p align="center">
  <img src="packaging/icons/linux/hicolor/128x128/apps/protobench.png" width="80" alt="">
</p>
<h1 align="center">ProtoBench</h1>
<p align="center">
  <strong>Send a command, inspect the reply and plot your measurements.</strong><br>
  Windows and Linux · Python 3.12 or 3.13 · PySide6 · <a href="LICENSE">MIT</a>
</p>
<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#programs-and-measurements">Programs and plots</a> ·
  <a href="#observe-traffic">Observe traffic</a> ·
  <a href="#connect-a-device">Connect a device</a> ·
  <a href="#build">Build</a> ·
  <a href="docs/manual/en.md">English manual</a> ·
  <a href="docs/manual/ru.md">Руководство на русском</a>
</p>

![Three absorbance readings from the built-in photometer simulator](docs/images/workspace.png)

ProtoBench is a desktop workbench for testing devices that use byte protocols.
Describe a frame once, then use it in the terminal, in a repeatable measurement
program or in the simulator. Work with serial ports, USB, HID, raw Ethernet,
UDP and TCP clients or servers with optional TLS.

## Quick start

**Linux ZIP** · Extract the archive and run the enclosed `ProtoBench` executable.
If your archive tool did not retain permissions, run `chmod +x ProtoBench` inside the extracted folder.

**Windows ZIP** · Extract the archive and open `ProtoBench.exe`. The package
includes Python and Qt. The built-in example works in either edition.

**From source** · Install [uv](https://docs.astral.sh/uv/) and run this command
from the repository root. uv prepares the environment using `uv.lock`.

```sh
uv run --locked -m protobench
```

### Measure absorbance without hardware

![Getting started with Profiles, Connection and Simulator](docs/images/start.png)

1. On **Getting started**, click **Simulator**. The photometer example opens
   in **Programs**. It connects to a local TCP simulator and loads the
   connection profile, protocol and program together.
2. Choose **Run** or press <kbd>F5</kbd>. The program warms up the simulated
   lamp, takes three measurements and switches it off.
3. In **Plots**, choose **Program · absorbance (absorbance)** under **Data**
   and click **Plot signal**. The three dots have the same height because
   the simulator returns a fixed reading.
4. Open **Exchange** from the status bar, enable **Decoding** and select a
   reply to inspect the absorbance `A` and `status` fields.

Try one request by hand after the run. In **Terminal**, select **Command**,
type `read_a` and press <kbd>Enter</kbd>. Look for a one-byte request `21`
in **TX** and a six-byte reply in **RX**. The first byte echoes the command,
the next four encode `A` and the last byte is the status.

[Explore the built-in example](docs/manual/en.md#sec-ux35) ·
[Model your own device](SIMULATOR.md)

## Observe traffic

Open **Observation**. Choose a ProtoBench session for
new requests, replies and channel events, **External device...** for a
[separate passive source](#observe-an-external-device), or **Open dump...**
for a file. Watching an existing session requires no additional privileges
and never reopens its port. The observer has no send or replay controls.

![Observation window with a traffic timeline, filters and the selected record](docs/images/observation.png)

### Record a run and find a reply

1. Select the photometer session and click **Start observing**. To keep the
   entire next run, set the file size and count, then choose **Record all...**
   and a new `.pbtrace` file **before** starting the program.
2. Return to **Program** and press <kbd>F5</kbd>. Back in **Observation**,
   use **Pause scrolling** to hold your place while new events arrive.
3. Select **HEX** and search for `20 ?? ?? ?? ?? 00`. This matches a
   measurement reply with any four-byte reading and status zero. Select a row
   to compare its bytes, UTF-8 text and decoded fields, when available.
4. Click **Reset** to bring the requests back into view. Select a measurement
   reply and choose **Request / reply** to jump to its matching request.
5. Click **Stop recording** and wait for **Recording saved**. Choose
   **Stop observing**, then **Open dump...** to review the run offline.

![A masked HEX search isolates three replies and highlights the four absorbance bytes](docs/images/filter.png)

In this run, the mask matched **3 of 14** events. The recorder saved all 14.
Select the `A` field above the hex viewer to highlight the four bytes of the
reading. Right-click a column heading to show or hide columns.

| Find | How |
| --- | --- |
| A payload | Choose **Text** or **HEX**. In HEX, `?` matches one digit and `??` matches one byte. |
| A command or a field | Choose **Fields** and try `measure`, an endpoint or a decoded value. |
| One direction or device maker | Choose **TX**, **RX** or **Event**. Enter part of a **Manufacturer** name, or `?` for unknown. |
| Failures or unusually long frames | Open **More filters** and combine a channel, **Min bytes**, **Max bytes** and **Errors only**. |
| A time interval | Set **From (UTC)** and **To (UTC)** down to milliseconds, or select two rows and right-click **Time between selected rows**. |
| Recent activity | Choose **Last 10 seconds**, **Last minute** or **Last hour**. The end stays fixed at the last event available when you selected the interval. |
| An exact value | Right-click a cell and choose **Include this value** or **Exclude this value**. Disable or remove the condition to broaden the view. |

**Save preset** keeps up to 16 named filter combinations in the current window.
Presets omit the search query and conditions on packet data.

**Record all...** saves new events independently of the display filters.
Recording stops at the file limit or if the queue fills. Check the written and
lost counts before relying on a trace. **Export view...** saves the rows
currently matching the filters as a separate `.pbtrace` selection. **Open dump...**
also reads single-session JSON Lines and reconstructed pcapng files from ProtoBench.
Open the first file of a segmented recording and keep the other parts beside
it. The live view holds up to 200,000 records or 64 MiB. Offline review is
limited to 200,000 records or a 128 MiB reading budget. Check the incomplete
indicator on large or interrupted recordings.

> **Privacy**
>
> Dumps and exchange captures can contain device identifiers, credentials and
> decrypted TLS messages. Store them in a private location and review them
> before sharing. ProtoBench does not export TLS keys.

### Observe an external device

1. Choose **External device...** and select the input type. Use **Refresh**
   after connecting an adapter. Search by name, address, manufacturer or USB ID.
2. Select your instrument using the table below. For a network or serial
   input, you can supply the instrument manufacturer as a label.
3. Click **Start observing** and wait for **Read-only source connected**.
   Start the recorder before operating your instrument in its usual software.
4. Stop before unplugging or replacing an instrument. A rapid swap of
   identical USB devices can go undetected. Select the device again to begin a new trace.
   If access is unavailable, return to **Open dump...** to inspect a saved run.

| Input | What to select | What you will see |
| --- | --- | --- |
| USB or USB-Serial on Windows | One device with a unique address in [USBPcap](https://desowin.org/usbpcap/). The driver, USBPcapCMD and administrator access are required. | USB requests and completions, endpoints, status and available bytes. Bridge headers may be present. The working COM port stays closed to the observer. |
| USB HID on Windows | A device with vendor-defined HID usages. | Instrument reports. A standalone mouse offers sizes and status only. Keyboards and ambiguous input devices are excluded. |
| Serial TAP | One isolated monitor output per direction. Set baud rate, data bits, parity and stop bits to match the line. | Two streams timestamped on arrival at the PC. A single input is marked incomplete. **Never select the instrument's working port as a TAP.** |
| TCP client or server | Local interface, instrument IP and the server's port. Select the role of this PC. | Ethernet frames for that endpoint, including headers. TLS payloads remain encrypted. |
| UDP | Local interface, instrument IP and the instrument's port. | Direct unicast datagrams with headers. |
| Ethernet | Local interface, instrument MAC address and hexadecimal EtherType. | Direct frames between those two MAC addresses. |

Network inputs use [Npcap](https://npcap.com/guide/npcap-users-guide.html)
on Windows or libpcap on Linux. The adapter must have capture permission.
IP filters support direct TCP and UDP over Ethernet, excluding VLAN tags,
fragments and IPv6 extension headers. ProtoBench never installs drivers or
requests elevation on your behalf.

## Connect a device

1. Open a new session. In **Connection**, choose the [channel](docs/manual/en.md#sec-connections)
   and configure the port, device or network endpoint. Choose **Connect**.
   For a TCP server, select one connected peer or all clients.
2. In **Terminal**, choose the mode that matches your device. Check the target
   and bytes before pressing <kbd>Enter</kbd> to send.
3. Inspect **Exchange**. If the panel is hidden, restore it with
   <kbd>Ctrl</kbd>+<kbd>J</kbd>. Choose sessions to merge their timelines
   and filter by direction or client. Scrolling up pauses following.

| Mode | Input | What ProtoBench sends |
| --- | --- | --- |
| **HEX** | `00 FF 41` | Three raw bytes. |
| **Text** | `STATUS` | UTF-8 text with the selected line ending. Escapes include `\r`, `\n`, `\t`, `\\` and `\xNN`. |
| **Command** | `read_temp {"channel": 2}` | A frame built from the [sample protocol](docs/manual/en.md#sec-verified-example). Parameters are an optional JSON object. |

<details>
<summary>Repeat sends, quick buttons and exchange history</summary>

Use the up and down arrows to recall sends until the session closes. For a
command, the length preview uses a zero counter. The actual session counter
can change how many bytes need escaping.

In HEX or Text mode, **Add** saves a quick button in local settings.
**A quick button sends immediately** when the channel is available. Hover to
inspect its bytes, or right-click to rename, replace or delete it. Avoid saving
passwords.

**Start repeat** sends immediately. The count includes the first send, and
zero means repeat until stopped. A busy sender skips a tick. Disconnecting,
a failed transaction or a protocol change for a repeating command ends the repeat.

**View > Panel layouts** manages named arrangements. **Settings > Behaviour**
changes the default limit of 200,000 records per session. A separate 64 MiB
budget includes metadata and payloads. Oldest records leave the display first.

</details>

<details>
<summary>Exchange export formats and continuous capture</summary>

In **Exchange**, **Save** writes the displayed records. **Start capture** records
new exchanges for the current session independently of filters, display limits
and **Clear**. Multiple formats can record at once. Capture never restarts
automatically.

| Format | Contents |
| --- | --- |
| Text | Selected byte and time formats and the language at capture start. |
| CSV | Quoted cells with protection against possible spreadsheet formulas. |
| JSON Lines | Hex payloads and record metadata. |
| Binary | Concatenated payloads in exchange order, without headers. |
| pcapng | Application traffic reconstructed for Wireshark. TCP uses Upper PDU with the data dissector. UDP uses synthetic IPv4 or IPv6 packets with checksums and requires a concrete local IP address. Choose another format for serial traffic. |

Captures go to `ProtoBench Captures` under Documents by default. Names include
the session ID, UTC start time, random suffix and segment number. Writers create
new files and preserve earlier segments. Each writer stops after ten 64 MiB
segments by default, or if its 16 MiB queue fills.

The status shows the last confirmed record. **Capture status and recent errors...**
keeps up to 32 close errors until the window closes. On tab close, writers
share a 0.5 s wait. Pending writers continue reporting their status.

</details>

## Programs and measurements

### Write your first program

Open your device protocol or start with the photometer above. You can
prepare a program offline. Creating a program sends no commands.

1. Choose **Programs → New program**. Enter a name. Pick a first command
   by name or choose **Start with no steps**, then click **Create**.

   ![Naming a program and choosing Measure absorbance](docs/images/new-program.png)

2. Select a row and edit its command, parameters, timeout and error action
   in **Step properties**. The arrow next to **Add step** offers other step
   types. To repeat a request, add a loop, set its count or duration, select
   the loop and use **Insert** to add a command inside it. **Add step**
   continues the outer sequence.
3. Click **Save** to choose a program file. In **Role bindings**, check
   that each role uses the intended session. Review the cleanup steps
   before running on hardware. **Trial run on the simulator** lets you
   test the sequence without sending it to the device.

![Editing a command, timeout and role binding beside the step list](docs/images/edit-program.png)

Select **After a duration** and enter `30000` ms to poll for 30 seconds.
Place a wait and the measurement command inside the loop. The wait
prevents back-to-back requests.

![A timed loop with a wait and a measurement request](docs/images/loop.png)

During a run, **Current** follows the active step. After completion, check
the progress column and the cleanup summary. Green means cleanup succeeded.
A red warning identifies a failure or an unconfirmed command. Check the
instrument before starting another run.

### Plot a reply or a recorded series

- **From the terminal** · Send a request in **Command** mode. In **Plots**,
  open **Data**, choose a numeric field such as **Reply · read_a / A** and
  click **Plot signal**. Send the request again to extend the same trace.
  Before plotting, the session keeps up to 512 readings per field for up to
  128 command/field pairs. Switching protocols clears these reply traces.
- **From a program** · Choose a **Program** series. When a program specifies
  a single time-based curve, opening **Plots** displays it automatically.
  Use **Add plot** for a second signal and **Export** for an image or table.
- **If the list is empty** · Use **Open terminal** and send a command with
  a numeric reply. A raw byte dump alone has no named numeric fields.
  You can also define a series under **Programs → Definitions**.

The example below shows a real RI-201 refractive index detector. The
instrument returned overlapping blocks of samples. The program used the
sample counter to reconstruct 300 readings at 100 ms intervals. The blue
trace shows the signal in nRIU. The time axis includes program setup.
The standard client ships without instrument profiles.

![Thirty seconds of actual RI-201 detector signal on the Plots page](docs/images/rid-signal.png)

Open **Run logs** to export a completed run or recover readings after an
interruption. Recovery never resumes the program.

| Run or resume | Pause | Step while paused | Normal stop | Disconnect |
| --- | --- | --- | --- | --- |
| <kbd>F5</kbd> | <kbd>F6</kbd> | <kbd>F10</kbd> | <kbd>Shift</kbd>+<kbd>F5</kbd> | <kbd>Ctrl</kbd>+<kbd>K</kbd> |

Shortcuts apply to the active session when the corresponding button is available.
See [Programs and experiments](docs/manual/en.md#sec-programs) and
[Plots](docs/manual/en.md#sec-plots).

## Connection profiles and settings

Open **Profiles** and choose **New** to save a configuration. **Use profile**
loads it into the current session. Choose **Connect** when ready. A changed
profile is marked **modified** until you select **Save changes**.

Select a saved profile and click **Add photo...**. Choose a still PNG,
JPEG or WebP, drag to reframe, zoom, rotate through 360° and click **Apply**.
**Reset** restores the framing before you apply it. A portable PNG of up to
384 pixels per side travels with the profile. Keep the original if you want
to include an area outside the saved crop later.

![Profile photo editor with crop grid, zoom and rotation](docs/images/profile-photo.png)

**Reconnect automatically** retries after a temporary failure. By default the
delay starts at 500 ms and doubles up to 30 seconds. **Disconnect** stops retries.

<details>
<summary>Share profiles, manage device names and restore backups</summary>

Profiles live in the `profiles` folder beside the settings file. Each save keeps
a copy in the adjacent `backups` folder, up to 20 per file. Use **Restore from
backup...** to load an earlier copy. After deleting a profile you can restore it
immediately or import its `.bak` file later. Only one window can write to a
profile library or export folder at a time. If another save is in progress,
reopen the list and retry.

Use **Export...** to share a profile. You can attach a protocol JSON file and
choose whether to include it. ProtoBench checks the protocol file structure
and stores it without running commands. Check the addresses and TLS file
paths before sharing. The TLS password is never saved. Imports reject the
whole document if a field name ends in `password`, `passphrase`, `private_key`
or `secret`, ignoring case. This check includes extensions and attached
protocols.

**Session > Devices...** imports and exports the device names on this computer.
If a device already has a different name, you can keep yours or use the name
from the file. You can also decline a device name offered by a profile.
Changes to device names and saved profiles share one window undo history.

Portable files use the version 1 JSON schemas for
[`protobench.profile`](packages/ui/src/protobench_ui/resources/schemas/profile-v1.json) and
[`protobench.aliases`](packages/ui/src/protobench_ui/resources/schemas/aliases-v1.json).
Import converts version 0 in memory, adding default retry delays to profiles
and identifiers to alias records. It leaves the source file unchanged.
The device list keeps imported IDs. Entries without IDs use UUIDv5 derived
from the channel kind, key tier and key value. If the same ID identifies two
different devices, the import stops without changing any names. When a file
assigns a new ID to the same device, keeping the local name still imports
the new ID. If existing extensions could reference the previous ID, the
whole import is refused.

</details>

<details>
<summary>Settings locations and command-line options</summary>

| Platform | Default settings file |
| --- | --- |
| Windows | `%APPDATA%\ProtoBench\ProtoBench.ini` |
| Linux | `$XDG_CONFIG_HOME/ProtoBench/ProtoBench.ini` or `~/.config/ProtoBench/ProtoBench.ini` |

```sh
uv run --locked -m protobench --settings-file demo.ini
uv run --locked -m protobench --version
uv run --locked -m protobench --check-start
```

The first command opens a separate settings file. The last paints the main
window, prints `CHECK-START OK first_paint_ms=...` and exits.

Settings are text, with lists stored as JSON. A strict [INI parser](packages/ui/src/protobench_ui/infrastructure/profile_ini.py)
checks the file before Qt reads it. On startup ProtoBench preserves a rejected
file as `<name>.rejected-<UTC time>` and reports removed entries in the status bar.
Settings profile imports reject the entire file if any entry is unsafe.

ProtoBench also verifies that Qt cannot unpickle arbitrary Python objects from
settings. The startup check leaves Python's own `pickle.loads` available to
other libraries. Linux uses a separate, scanned directory for Qt settings.
On Windows, the native file dialog keeps state in the user registry.

</details>

## Reuse the protocol libraries

Build and decode frames from a Python program without installing the desktop
application, Qt or device drivers. [Install the libraries](packages/README.md)
and try the [echo example](packages/examples/frame_roundtrip.py) with Python
3.12 or 3.13. It splits the incoming frame between the two checksum bytes.

For a byte-level exchange, try the [loopback example](packages/examples/transport_loopback.py).
It sends `PING` to a simulated device and reads the reply two bytes at a time.
The [transport adapters](packages/transports/BACKENDS.md) use the same interface.

Use [Observation](packages/observation/README.md) to save an exchange and
filter the recorded replies offline. The [log example](packages/examples/observation_log.py)
shows how to update a row when its decoded fields arrive later.

Use [Storage](packages/storage/README.md) to read and write protocol, device
and experiment files. Try [converting an experiment](packages/examples/documents.py)
or [recovering data from an interrupted run](packages/examples/run_journal.py).

Use [Engine](packages/engine/README.md) to run a program without opening
the desktop application. Try [sending a command](packages/examples/engine_session.py)
to a simulated device or [polling a virtual thermometer](packages/examples/run_program.py)
at 100 ms intervals.

Use [UI](packages/ui/README.md) to embed the workspace in a PySide6
application or open a separate window. The [example](packages/ui/examples/embed.py)
starts with an offline editor and keeps the host in charge of the event loop.

## Build

**Nuitka is the default** for both editions in `deploy.py` and the `ci.py`
executable stage. A failed build stops without switching builders.

Install a C compiler such as MSVC on Windows or GCC on Linux. Linux also needs
`patchelf`. The project pins PySide6 to 6.9.x for compatibility with Astra Linux
on glibc 2.28. On Windows with both x86 and x64 Python installed, select x64
in PowerShell before running uv.

```powershell
$env:UV_PYTHON = "cpython-3.12-windows-x86_64"
```

Build the single-file executable and ZIP in `build/release-nuitka`.

```sh
uv run --locked --extra standalone deploy.py
```

Add `--no-package` for the executable alone. The default client edition ships
without a device library. To build the extended edition, point `--library-input`
at the directory containing `manifest.json`, `programs_manifest.json` and the
files they declare. Replace `../profiles/library` with that directory.

```sh
uv run --locked --extra standalone deploy.py --edition extended --library-input ../profiles/library
uv run --locked --extra standalone deploy.py --help --release-root
```

The extended output has an `-extended` suffix. Use `--release-root DIR`
to choose another output directory or `--help` to see all build options.

The Windows release catalogue currently covers 64-bit CPython 3.12.0
for x86-64. Source builds support Python 3.12 and 3.13. Before packaging
another interpreter version, review its native files and update the licence
records and notices.

On Windows, Nuitka builds also produce a `*.windows-files.json` report beside
the release folder. It records files seen during extraction, SHA-256 and PE file
versions for native modules, matching installation files and unresolved entries.
Keep it for review. The ZIP contains only the application. A local build can
finish with unresolved entries. Before a Windows Nuitka release, run
`python -m buildtools.licences_check --release-root build/release-nuitka`
in the build environment. Replace `build/release-nuitka` with the output
directory for a custom build. Missing builds, outdated reports and
unresolved entries fail the check.

The Windows inventory checks the compiled entry DLL against the digest
recorded by Nuitka before packing. It compares runtime files with the
interpreter, wheel records and the Visual C++ Redistributable. For a custom
Visual Studio installation, set `VCToolsRedistDir` to the MSVC redistributable
directory containing `x64/Microsoft.VC14*.CRT`. Review the catalogue and
notices when changing the Windows interpreter or runtime versions. The
inventory does not establish redistribution rights.

Optional fields on protocol entries in the library manifest control the
catalog display. Use `device_class` for the class filter and `preview_png`
for a Base64-encoded PNG up to 520 by 344 pixels and 64 KiB decoded.
Keep the complete manifest within 1 MiB. Neither field changes the
protocol file or the digest that example programs reference. A library
without these fields remains usable.

<details>
<summary>Optional PyInstaller folder build</summary>

PyInstaller runs only when you explicitly pass `--builder pyinstaller`.

```sh
uv run --locked --extra standalone deploy.py --builder pyinstaller
uv run --no-project --python 3.12 ci.py --builder pyinstaller
```

The first command builds a folder and its platform package. The second runs
the complete default check with the same builder. Output goes to
`build/release/ProtoBench-<version>-pyinstaller-<version>-python<version>-<os>-<arch>`,
with support files in `_internal`.

Windows packages the folder as a ZIP. The build checks each native dependency
against the installed interpreter or wheel records and compares the bundled
licence catalogue and notices with the source files. A sibling ZIP must match
the folder, even after a build with `--no-package`. Use a separate output
directory to keep an earlier build. The Windows folder uses the system UCRT,
Qt raster rendering and the OpenSSL libraries supplied by CPython.

On Linux the AppImage build needs
`readelf` from binutils and fetches appimagetool and its runtime into
`build/tools` once. The Linux folder omits the GTK platform theme, system
libraries such as D-Bus, systemd, Kerberos and PAM, and Astra-specific libraries.

</details>

## Development

```sh
uv run --no-project --python 3.12 ci.py --preset quick
uv run --no-project --python 3.12 ci.py
```

`ci.py` manages its own `venv312` with uv and installs from `uv.lock`.
The first command checks a local change. The second runs the default gate,
including a build. The script stops on the first failure and prints `CI OK`
on success.

| Preset | Checks |
| --- | --- |
| `quick` | Formatting, lint, types, translations and tests |
| `gate` (default) | All stages except mutation testing |
| `full` | All stages |
| `release` | All stages with the full fuzz profile |
| `deep` | Long fuzzing and mutation testing without a build |

<details>
<summary>Test suites and quality thresholds</summary>

List stages in execution order, inspect one flag or run a subset from the project root.

```sh
python ci.py --stages list
python ci.py --preset list
python ci.py --help --test-workers
python ci.py --stages test,coverage --test-workers 4
python ci.py --stages fuzz --fuzz-profile quick --fuzz-examples 500
```

Help and lists leave the Python environment untouched. Use `--skip-<stage>`
to exclude a stage. The coverage stage runs tests if needed. An empty selection
is an error. A stage unavailable on your OS, such as mutation testing on Windows,
produces `CI INCOMPLETE` and a nonzero exit code unless you pass
`--allow-os-skip`. The output still lists skipped stages.

Tests are grouped by folder in [tests](tests). Unit tests run without Qt.
GUI tests use pytest-qt with an offscreen platform. Fuzz and security tests
have separate suites.

- Ruff checks formatting and lint. Import Linter enforces layer boundaries.
  Both mypy and Pyright run in strict mode.
- Translation checks compare keys, kinds and placeholders across both dictionaries
  and look for missing, unused or hard-coded text.
- Core coverage requires 95% of lines and 90% of branches. The presentation
  layer requires 85% and 75% respectively.
- Hypothesis uses 200 examples with a fixed seed in the quick profile and 2,000
  in the full profile, including stateful tests and INI parser comparisons with Qt.
- On Linux and macOS, mutation testing covers the six Qt-free libraries
  and selected UI code for translations, settings and file formats.
  The tests must kill at least 60% of generated mutants. Timeouts are capped
  at 5%. Missing or inconsistent outcomes fail the stage.
- The executable stage runs `--check-start` on the built application and any
  Linux AppImage. On Windows it also checks that the executable's file and
  product versions match the four-part package version.
- Licence checks cover runtime dependencies and licence texts, plus every file
  in Linux and Windows PyInstaller release folders and the Windows Nuitka
  inventory for each onefile build.

</details>

<details>
<summary>Startup, throughput and latency benchmarks</summary>

### Paired startup benchmark

Run `uv run --locked --extra dev -m buildtools.bench --paired` to compare
the current tree with a local revision. On `master` the base is its first
parent. Other branches and detached checkouts use the merge base with
`origin/master` or local `master`. Use `--base REV` to choose a revision.
Selecting the current revision runs a control.

The benchmark extracts the base offline with `git archive` under `build/bench`.
Each revision loads its own sources. A missing base or a difference in the
dependency lock or project manifests produces `BASE UNAVAILABLE`. The benchmark
also recognizes specific changes to the local packages. It checks the
initial core and frames split against the old dependency graph. For each
subsequent split (transports and observation), it checks both sets of
manifests and locks against their recorded SHA-256 digests. External
dependencies must match in every case.

Each variant gets a warm-up and five measured rounds,
alternating between revisions. Each start has a fresh Qt import as a reference.
The same median, first paint or wall time over the reference, must exceed
1.5 times its baseline on two attempts to fail. History is diagnostic in
paired mode. Omit `--paired` to compare with history.

### Channel benchmarks

Paired mode also checks the current tree in a fresh process. Each attempt
goes to `build/bench/<host>-channels.jsonl`. The same limit must fail twice.
An incomplete stream, measurement error or timeout fails immediately.

| Workload | What it measures |
| --- | --- |
| Virtual serial, five runs of 12,000 reads of 1,000 bytes | Median throughput through the final display update must reach 1 MB/s and 1,000 frames/s. |
| One read per millisecond for four seconds | All 4,000 rows must reach the table in at least 100 nonempty updates. GUI batch p99 including repaint must stay at or below 33.33 ms. |
| 300 samples with a 1 ms Python switch interval under 2 ms GUI work slices | The p99 limits are 10 ms of wake lateness after a 5 ms sleep and 20 ms for queued Qt signal delivery. Idle and default-interval measurements are diagnostic. |
| UDP writer, 1,000 synthetic datagrams at one per millisecond | The check records the confirmed sequence, peak outstanding writes, file size and queue and segment limits. |

On Windows 10 version 2004 and later, the channel worker requests a 1 ms
period when it waits within 50 ms of a scheduled send. It releases the
request before writing. Linux, older Windows versions and systems where
the request fails use the normal timer resolution. Windows 11 may ignore
the request for a hidden window.

The idle and busy probes at the 1 ms Python switch interval share the
same timer request across both sample sets. The timings exclude the cost
of acquiring and releasing it for each send. The default probe runs
before the request.

For one sample without history, run
`uv run --locked --extra dev -m buildtools.channel_bench`.
Keep the Qt platform consistent across runs. Linux CI uses offscreen Qt.

</details>

<details>
<summary>Cache cleanup</summary>

Run `uv run --locked --extra dev -m buildtools.clean_caches` to list cache
directories and bytecode below the current directory. Append a path to inspect
another directory. Add `--apply` to delete the listed candidates. The tool
skips version control, virtual environments, build and release outputs, and
never follows symbolic links.

</details>

<details>
<summary>Source layout</summary>

| Layer | Responsibility |
| --- | --- |
| [Core](packages/core) | Channel kinds and structured validation issues |
| [Frames](packages/frames) | Protocol definitions, command resolution, checksums and decoding |
| [Transports](packages/transports) | Channel settings, device adapters and loopback simulation |
| [Observation](packages/observation) | Exchange history, filters and offline trace files |
| [Storage](packages/storage) | Document formats, atomic saves, run journals and recovery |
| [Engine](packages/engine) | Channel sessions, command execution and experiment programs |
| [Domain](src/protobench/domain) | Application data types and compatibility imports for the libraries |
| [UI](packages/ui) | Reusable Qt window and workspace with [settings, translations and undo](packages/ui/src/protobench_ui/application) |
| [Application](src/protobench/application) | Desktop services and compatibility imports |
| [Infrastructure](src/protobench/infrastructure) | Files, transport integration and QtCore settings |
| [Presentation](packages/ui/src/protobench_ui/presentation) | PySide6 windows and controls |

[app.py](src/protobench/app.py) assembles the application. Qt streams, item
data, clipboard and drag-and-drop payloads use plain values such as `str`,
`int` and `bytes`. Interface text lives in the [translation files](packages/ui/src/protobench_ui/resources/locales)
and colours in the [themes](packages/ui/src/protobench_ui/resources/themes).

</details>

[Manual index](docs/manual/README.md) · [Contributing](CONTRIBUTE.md) ·
[Versioning](VERSIONING.md) · [Changelog](CHANGELOG.md)

## Licence

ProtoBench uses the [MIT licence](LICENSE). Open **Help > Licences** and
choose a **Module** to see its own licence, dependencies and optional
components. Choose **All modules** to browse the combined
[component catalogue](packages/ui/src/protobench_ui/resources/licences.toml).

From the repository root, collect notices for the desktop application,
each library and the complete workspace with Python 3.12 or 3.13.
Source collection works offline and does not require a build.

```sh
python -S -m buildtools.licence_collection --collect build/notices
python -S -m buildtools.licence_collection --module ui --collect build/ui-notices
```

Open `build/notices/all/NOTICES.txt` for the combined index and
`build/ui-notices/ui/NOTICES.txt` for the Qt library. See
[Module licences](packages/README.md#licences) to collect one module,
read the manifests and check the contents of a release.
