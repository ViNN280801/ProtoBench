# ProtoBench Engine

Send commands to a device, decode replies and run experiment programs
on Python 3.12 or 3.13. The loopback simulator and dry runs work without
Qt, device drivers or the desktop application.

## Install

Put matching wheels for core, frames, transports, storage and engine in
`dist`. In a fresh virtual environment, install from that directory.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-engine==0.1.0.0.dev0
```

## Try a session

From the source checkout, run `python -I packages/examples/engine_session.py`.
The example sends `01 2a` to an echo device, prints the transmitted and
received bytes and decodes the reply as `{'value': 42}`.

`make_loopback_session` returns a closed `ChannelSession`. Subscribe
to events and set a notifier before calling `open()`. The notifier wakes
the thread that owns the session. On each wake, call
`session.drain_control()` and
`session.drain_bulk(session.clock.monotonic_ns(), force=True)` on that thread.
The example relies on notifications alone. Without `force=True`, the
30 Hz limit can leave data queued. Bulk notifications resume only after
the queue empties and new data arrives.

Wait for `ChannelState.OPEN` before sending commands. In a `finally`
block call `close()` and keep draining until you receive `EventKind.CLOSED`.

For optional logging, set `session.delivery.observer` before opening
the channel. The callback runs on the producer thread while it holds
the queue lock. Return promptly, never raise an exception and never
call back into delivery. Queue expensive work for another thread.

## Run a program

Run `python -I packages/examples/run_program.py` from the checkout.
The example uses `ProgramRunner` and `DryRunDriver` from
`protobench_engine.runner`. Its virtual thermometer replies 5 ms
after each request. You should see three readings at 5, 105 and 205 ms.

For a live program, bind roles to sessions with `ChannelSessionHandle`
and `ProgramService` from `protobench_engine.programs`. Use
`RunCoordinator` from `protobench_engine.run_recording` to record
measurements. See `packages/tests/test_engine_programs.py` for a complete
example with a loopback channel and journal recovery.

## Licence

The code uses the MIT licence in `LICENSE`.
