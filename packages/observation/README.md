# ProtoBench Observation

Filter a bounded exchange log and read or write protocol traces offline.
The library needs Python 3.12 or 3.13 and the matching versions of
`protobench-core` and `protobench-frames`. It runs without the desktop
application, Qt or device drivers.

## Save and filter an exchange

Place the core, frames and observation wheels in `dist`. In a fresh
virtual environment, install the local packages with pip.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-observation==0.1.0.0.dev0
```

This example logs a synthetic request and reply, saves both records and
selects the reply after reopening the file.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from protobench_observation import Exchange, Filters, Rx, Source, Trace, Tx, export_trace, read_trace

source = Source("demo", "Thermometer")
log = Exchange(source.session, limit=100)
log.post(Tx(1_000_000, b"T?", tx_id=1))
log.post(Rx(3_000_000, b"21.5", matched_tx_id=1))
batch = log.since(0)

with TemporaryDirectory() as directory:
    path = Path(directory) / "reading.pbtrace"
    export_trace(path, Trace(source, batch.records, lost=batch.lost))
    saved = read_trace(path)

received = Filters(direction="rx").compile()
for row in saved.records:
    if received(saved.source, row):
        print(row.stamp("relative"), row.raw.decode("ascii"))
```

The reply prints `0.002000 21.5`. Event times are monotonic nanoseconds.
Use `row.stamp("absolute")` for the UTC time of day. `export_trace`
preserves record order and fails if the destination already exists.
Check `saved.incomplete` and `saved.lost` before analyzing a recording.

For incremental reads, pass `batch.last` and `revision=batch.revision` to
`log.since`. Append `records` and replace previously seen rows by sequence
number from `updated` when decoding finishes later. The log evicts older
records at its row or memory limit. A `LiveFeed` has its own queue limits
and loss count.

The library uses the MIT licence in `LICENSE`.
