"""Review synthetic events, including a decoded reply delivered after the raw data."""

from protobench_frames import Received
from protobench_observation import Exchange, Filters, Frame, Rx, Source, Tx, display_bytes


def main() -> None:
    source = Source("example", "Thermometer")
    log = Exchange(source.session, limit=100)
    log.post(Tx(1_000_000, b"T?", tx_id=1))
    log.post(Rx(3_000_000, b"21.5", matched_tx_id=1, chunk_id=7))
    batch = log.since(0)

    answer = Received(b"21.5", b"21.5", 3_000_000, command_id="temperature")
    log.post(Frame(answer.t_ns, answer.wire, matched_tx_id=1, received=answer, chunk_id=7))
    changes = log.since(batch.last, revision=batch.revision)
    matches = Filters(query="temperature", mode="fields", direction="rx").compile()
    for row in changes.updated:
        if matches(source, row):
            print(row.stamp("relative"), row.command_id, display_bytes(row.raw, "ascii"))


if __name__ == "__main__":
    main()
