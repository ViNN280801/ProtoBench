# ProtoBench Storage

Read and write protocol, device and experiment documents, save files
atomically and recover measurements after a run stops unexpectedly.
The library runs on Python 3.12 and 3.13 without Qt or device drivers.

## Install

Put matching wheels for core, frames, transports and storage in `dist`.
In a fresh virtual environment, install from that directory.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-storage==0.1.0.0.dev0
```

The base installation supports JSON and INI. For YAML, add the PyYAML
wheel and request `[yaml]`. For receive patterns that use regular
expressions, add the regex wheel and request `[regex]`. To enable both,
place both wheels for the target Python version and platform in `dist`
and run

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: "protobench-storage[yaml,regex]==0.1.0.0.dev0"
```

Pass `importlib.import_module` to a codec. It loads `yaml` when reading
or writing YAML and `regex` when compiling a receive pattern.

## Save and reopen an experiment

Use `Codec` for protocols, `DeviceCodec` for simulated devices and
`ExperimentCodec` for experiments. The example writes an INI file,
reopens it and converts its contents to JSON.

```python
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from protobench_storage import ExperimentCodec, ExperimentDocument, Files
from protobench_storage.experiment import LogStep, ProtocolRef, Role

experiment = ExperimentDocument(
    id="warmup",
    name="Warmup",
    roles=(Role("sensor", ProtocolRef("thermometer")),),
    program=(LogStep(id="start", message="Begin measurement"),),
)
codec = ExperimentCodec(import_module)
files = Files(codec, writer="1.0.0.0")
with TemporaryDirectory() as directory:
    path = Path(directory) / "warmup.ini"
    saved = files.save(codec.from_model(experiment), path)
    reopened = files.read(path)
    assert reopened.disk_digest == saved.disk_digest
    data = codec.encode(reopened, "json")
    print(codec.decode(data).experiment.name)
```

The example prints `Warmup`. `Files` selects the format from the file
extension and stamps the four-part writer version on save. Use the
document returned by `read` or `save` for subsequent writes. Its
`disk_digest` identifies the file version you saw. A new document with
no disk digest can only create a file. If another writer changes the file,
`save` raises `FormatError` with `problem.code == "formats.conflict"`.
Reopen the file and reconcile the changes before saving again.

The library and current desktop application lock the same empty
`backups/.protobench-writer.guard` file while saving. It remains in
place when unlocked. Leave it there. The desktop also uses `QLockFile`
for compatibility with earlier versions. The library respects an existing
desktop lock and leaves stale lock detection to the desktop. Avoid
concurrent saves from older desktop versions and the library. Older
versions do not check the shared guard.

## Recover a run

Create a `RunJournalWriter` with a unique `JournalHeader`. Each call
to `record_sample` returns a sequence number. Use `wait_for_durable`
to check that the journal has persisted that sequence. Call `finish`
at the end of a completed run and `close` in a `finally` block.

After an interruption, call `RecoveryScanner(root).recoverable_runs()`
to find unfinished runs. Pass a result to `export_run` to export complete
records. A partial final record is omitted from the export and remains
in the original journal.

## Licences

The code uses the MIT licence in `LICENSE`. CRC algorithm aliases come
from Greg Cook's catalogue. See `reveng-crc-catalogue.txt`.
