# Reuse the Python libraries

Use Python 3.12 or 3.13. [protobench-core](core/README.md) defines shared
channel kinds and validation issues. [protobench-frames](frames/README.md)
builds and decodes protocol frames using those types. Neither library opens
a device or imports Qt. The desktop application imports the same classes
through its existing module paths.

## Build and install

Run these commands from the repository root. Each project has a separate
`pyproject.toml`. The shared `uv.lock` records their local dependencies.

```sh
uv build --package protobench-core --out-dir dist
uv build --package protobench-frames --out-dir dist
```

Each build produces a source archive and a wheel. For another project, copy
the two wheels, [the example](examples/frame_roundtrip.py) and
[the tests](tests/test_packages.py) to that project's directory. Put the
wheels under `dist`, the example under `packages/examples` and the tests
under `packages/tests`. In a fresh virtual environment with pip, run the
following commands there. They require no package index.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-frames==0.1.0.0.dev0
python -I packages/examples/frame_roundtrip.py
python -I packages/tests/test_packages.py -v
```

Installing the frames wheel selects its matching core wheel. To use only
the shared types, install `protobench-core==0.1.0.0.dev0` instead. The example and the
nine tests require both libraries.

The example builds an echo command and feeds it back to the decoder in two
chunks. CRC-16/MODBUS over the ASCII bytes `123456789` yields `0x4B37`.
The command sends the low byte first. The expected output is

```text
31 32 33 34 35 36 37 38 39 37 4b
Decoded one complete frame.
```

To install the desktop application from wheels, also run
`uv build --package protobench --out-dir dist` in the checkout. For an
offline installation, add all its third-party runtime wheels for the target
platform and Python version to the same directory. On the target machine run
`python -m pip install --no-index --find-links dist --only-binary=:all: protobench`.
The application and each library own separate files. Removing the application
with `python -m pip uninstall protobench` leaves both libraries installed.

## Develop from the checkout

`uv run --locked -m protobench` resolves both libraries locally. For an
editable install with pip, name all three projects in one command so pip
can resolve the local versions.

```sh
python -m pip install -e packages/core -e packages/frames -e ".[dev]"
```

To run the example without installing anything, set the two source paths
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

For tools that load the application from source, include `src` and those
two library directories from the same checkout. The application also needs
its third-party dependencies.

## Licences

The code is distributed under the MIT licence. See the
[core licence](core/LICENSE), [frames licence](frames/LICENSE) and the
[CRC RevEng data notice](frames/reveng-crc-catalogue.txt).
