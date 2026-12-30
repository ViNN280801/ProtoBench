# Reuse the Python libraries

Use Python 3.12 or 3.13. [protobench-core](core/README.md) defines shared
channel kinds and validation issues. [protobench-frames](frames/README.md)
builds and decodes protocol frames. [protobench-transports](transports/README.md)
exchanges bytes with a simulated device or a [channel adapter](transports/BACKENDS.md).
Frames and transports each need core and work independently of one another.
[protobench-observation](observation/README.md) filters exchanges and
reads and writes offline traces. It needs core and frames. All four
libraries run without Qt.

## Build and install

Run these commands from the repository root. Each project has a separate
`pyproject.toml`. The shared `uv.lock` records their local dependencies.

```sh
uv build --package protobench-core --out-dir dist
uv build --package protobench-frames --out-dir dist
uv build --package protobench-transports --out-dir dist
uv build --package protobench-observation --out-dir dist
```

Each build produces a source archive and a wheel. For another project, copy
the core wheel and the wheels you need to its `dist` directory. Copy
[packages/examples](examples) and [packages/tests](tests) under `packages`
to run the examples and checks below. Use a fresh virtual environment
with pip. The commands need no package index.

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
editable install with pip, name all five projects in one command so pip
can resolve the local versions.

```sh
python -m pip install -e packages/core -e packages/frames -e packages/transports -e packages/observation -e ".[dev]"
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
keep core and frames and add `packages/observation/src`. For the application, include
`src` and all four library source directories from the same checkout.
The application also needs its third-party dependencies.

## Licences

The code is distributed under the MIT licence. See the
[core licence](core/LICENSE), [frames licence](frames/LICENSE),
[transport licence](transports/LICENSE), [observation licence](observation/LICENSE)
and the
[CRC RevEng data notice](frames/reveng-crc-catalogue.txt).
