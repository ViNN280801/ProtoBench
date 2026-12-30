# Reuse the Python libraries

Use Python 3.12 or 3.13. [protobench-core](core/README.md) defines shared
channel kinds and validation issues. [protobench-frames](frames/README.md)
builds and decodes protocol frames. [protobench-transports](transports/README.md)
exchanges bytes with a simulated device or a [channel adapter](transports/BACKENDS.md).
Frames and transports each need core and work independently of one another.
[protobench-observation](observation/README.md) filters exchanges and
reads and writes offline traces. It needs core and frames.
[protobench-storage](storage/README.md) saves documents and recovers
run journals. It needs core, frames and transports.
[protobench-engine](engine/README.md) manages sessions and runs programs.
It needs core, frames, transports and storage. These six libraries run
without Qt. [protobench-ui](ui/README.md) uses all six to provide a
PySide6 window and an embeddable workspace. All seven libraries work
independently of the desktop application.

## Build and install

Run these commands from the repository root. Each project has a separate
`pyproject.toml`. The shared `uv.lock` records their local dependencies.

```sh
uv build --package protobench-core --out-dir dist
uv build --package protobench-frames --out-dir dist
uv build --package protobench-transports --out-dir dist
uv build --package protobench-observation --out-dir dist
uv build --package protobench-storage --out-dir dist
uv build --package protobench-engine --out-dir dist
uv build --package protobench-ui --out-dir dist
```

Each build produces a source archive and a wheel. For another project, copy
the core wheel and the wheels you need to its `dist` directory. Copy
[packages/examples](examples) and [packages/tests](tests) under `packages`
to run the examples and checks below. Use a fresh virtual environment
with pip. The first six libraries can run their examples offline using
only the relevant ProtoBench wheels.

### Simulate a device

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-transports==0.1.0.0.dev0
python -I packages/examples/transport_loopback.py
python -I packages/tests/test_transports.py -v
python -I packages/tests/test_backends.py -v
```

The [loopback example](examples/transport_loopback.py) sends `PING` to
an echo device with a simulated delay. It reads the reply in two chunks
and prints `Echo: 50 49 4e 47`. The tests run without hardware or drivers.

### Build and decode a frame

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-frames==0.1.0.0.dev0
python -I packages/examples/frame_roundtrip.py
python -I packages/tests/test_packages.py -v
```

The example builds an echo command and feeds it back to the decoder in two
chunks. CRC-16/MODBUS over the ASCII bytes `123456789` yields `0x4B37`.
The command sends the low byte first. The expected output is

```text
31 32 33 34 35 36 37 38 39 37 4b
Decoded one complete frame.
```

### Inspect a decoded reply

Use the core, frames and observation wheels. The
[exchange example](examples/observation_log.py) first logs the raw reply.
When decoding finishes, the example filters the updated row by command
and prints `0.002000 temperature 21.5`. The
[trace example](examples/observation_trace.py) saves a measurement with
its unit, reopens the file and prints `Voltmeter 00 ff 255 mV`.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-observation==0.1.0.0.dev0
python -I packages/examples/observation_log.py
python -I packages/examples/observation_trace.py
python -I packages/tests/test_observation.py -v
python -I packages/tests/test_traces.py -v
```

### Save documents and recover a measurement

Use the core, frames, transports and storage wheels. The
[document example](examples/documents.py) converts an experiment to INI
and back to JSON. It prints `Warmup thermometer start`. The
[journal example](examples/run_journal.py) recovers a temperature sample
of 21.25 C after a simulated interruption and prints the exported CSV.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-storage==0.1.0.0.dev0
python -I packages/examples/documents.py
python -I packages/examples/run_journal.py
python -I packages/tests/test_documents.py -v
python -I packages/tests/test_storage_journal.py -v
```

See [Storage](storage/README.md) for the optional YAML and regex wheels
and how to coordinate file updates with the desktop application.

### Send a command and run a program

Use the core, frames, transports, storage and engine wheels. The
[session example](examples/engine_session.py) sends a command to an echo
device, decodes its reply and prints `{'value': 42}`. The
[program example](examples/run_program.py) polls a virtual thermometer
three times and prints the readings at 5, 105 and 205 ms.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-engine==0.1.0.0.dev0
python -I packages/examples/engine_session.py
python -I packages/examples/run_program.py
python -I packages/tests/test_engine_session.py -v
python -I packages/tests/test_engine_programs.py -v
```

### Embed the Qt workspace

Use all seven wheels. Install the [UI dependencies](ui/pyproject.toml)
for the target platform and Python version. The commands below use the
configured package index for third-party packages. For offline use,
add their wheels to `dist` and pass `--no-index` to pip.

```sh
python -m pip install --find-links dist protobench-ui==0.1.0.0.dev0 pytest pytest-qt
python -I packages/ui/examples/embed.py --check
python -I -m pytest -c packages/ui/pyproject.toml packages/ui/tests
```

The [Qt example](ui/examples/embed.py) embeds the workbench in an existing
window, opens the protocol editor and exits. Omit `--check` to keep the
window open. See [UI](ui/README.md) for settings and service injection,
shortcuts and shutdown.

### Install the desktop application

To install the desktop application from wheels, also run
`uv build --package protobench --out-dir dist` in the checkout. For an
offline installation, add all its third-party runtime wheels for the target
platform and Python version to the same directory. On the target machine run
`python -m pip install --no-index --find-links dist --only-binary=:all: protobench`.
The application and each library own separate files. Removing the application
with `python -m pip uninstall protobench` leaves the libraries installed.

## Develop from the checkout

`uv run --locked -m protobench` resolves the libraries locally. For an
editable install with pip, name all eight projects in one command so pip
can resolve the local versions.

```sh
python -m pip install -e packages/core -e packages/frames -e packages/transports -e packages/observation -e packages/storage -e packages/engine -e packages/ui -e ".[dev]"
```

To run the frame example without installing anything, set the two source paths
for the process. With a POSIX shell use

```sh
PYTHONPATH=packages/core/src:packages/frames/src python3.12 -P -S packages/examples/frame_roundtrip.py
```

With PowerShell use

```powershell
$previous = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "packages\core\src;packages\frames\src"
    python -P -S packages\examples\frame_roundtrip.py
} finally {
    $env:PYTHONPATH = $previous
}
```

For the loopback example, replace `frames` with `transports` in the source
paths and run `transport_loopback.py`. For either observation example,
keep core and frames and add `packages/observation/src`. For the storage
examples, include core, frames, transports and `packages/storage/src`.
For the session and program examples, add `packages/engine/src` to those paths.
For the UI example, include all seven library source directories and install
the Qt dependencies. For the desktop application, also include `src` and
install the remaining runtime dependencies from the same checkout.

## Licences

The code is distributed under the MIT licence. See the
[core licence](core/LICENSE), [frames licence](frames/LICENSE),
[transport licence](transports/LICENSE), [observation licence](observation/LICENSE),
[storage licence](storage/LICENSE), [engine licence](engine/LICENSE)
and [UI licence](ui/LICENSE).
Both frames and storage include
the [CRC RevEng data notice](frames/reveng-crc-catalogue.txt).

### Collect notices for an SDK or a library

Run these commands from the repository root with Python 3.12 or 3.13.
The source collector uses only the standard library. It works offline
without an installed application or a packaged build. Use a new output
directory for each run.

```sh
python -S -m buildtools.licence_collection --collect build/notices
python -S -m buildtools.licence_collection --module engine --collect build/engine-notices
python -S -m buildtools.licence_collection --module ui --collect build/ui-notices
```

The first command creates `all`, `desktop`, `core`, `frames`, `transports`,
`observation`, `storage`, `engine` and `ui` under `build/notices`. The next two
commands collect notices for Engine in `build/engine-notices/engine` and
for the embeddable UI in `build/ui-notices/ui`. Omit `--collect` to print the
JSON manifest to standard output. Omit `--module` to select all modules.

Build the SDK wheels and generate the notices from the same revision.
For a complete SDK, include the whole `build/notices` directory. For one
library, copy its entire subdirectory beside the matching wheels.

- Start with `NOTICES.txt`. It lists each module's own licence, direct
  and transitive dependencies, optional features and build-specific
  components. Each component has a version, source and paths to its texts.
- `manifest.json` records the same assignments by component ID. The `texts`
  map gives each file's SHA-256 digest. The combined report lists each
  component once, even when several modules use it.
- `texts/` contains the primary and accompanying notices. Modules that
  share one text file each receive a copy in their own directory.

For example, Engine uses Frames and Storage, so its folder includes the
CRC RevEng notice once. Storage's YAML and regex extras and the serial,
USB and HID extras of Transports have their own entries in those modules.
Installing Engine alone does not enable them. If an SDK includes extra
drivers, include the corresponding module's notices too.

### Verify a desktop release

The source catalogue covers several platforms and builders. An entry
marked `from the build system` needs the corresponding build information.
In the configured build environment, run the release audit to check
the installed dependencies and packaged files before exporting notices.
The audit always scans PyInstaller folders under `build/release`. For
Linux and Windows PyInstaller exports, the packaged catalogue and all
notice texts must match the source files. To check a Windows Nuitka
build as well, point `--release-root` to its output directory.

```sh
python -m buildtools.licences_check --release-root build/release-nuitka --collect build/release-notices
python -m buildtools.licences_check --release-root build/release-nuitka --module ui
```

The second command prints the UI manifest as JSON to standard output
and sends audit messages to standard error. Both commands require a
checked build. The audit checks the complete release before exporting
any selected notices. Running `python -m buildtools.licences_check`
without arguments still checks the catalogue and installed dependencies
when no builds exist. Source collection alone cannot establish which
files are present in a particular binary.
