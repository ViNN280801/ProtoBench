"""Exchange binary data over a virtual link and read the reply in small chunks."""

from protobench_transports import Backend, Echo, Faults, LoopbackBackend, Scheduler


def main() -> None:
    backend: Backend = LoopbackBackend(Echo(), Scheduler(), Faults(late_ns=1_000_000))
    backend.open()
    try:
        request = b"PING"
        if backend.write(request, 0.1) != len(request):
            raise OSError("Incomplete write")
        reply = bytearray()
        while len(reply) < len(request):
            chunk = backend.read(2, 0.1)
            if chunk is None or not chunk.data:
                raise TimeoutError("No echo")
            reply.extend(chunk.data)
            if chunk.frame_complete:
                break
        else:
            raise ValueError("Incomplete frame")
        if bytes(reply) != request:
            raise ValueError("Unexpected echo")
        print("Echo:", reply.hex(" "))
    finally:
        backend.close()


if __name__ == "__main__":
    main()
