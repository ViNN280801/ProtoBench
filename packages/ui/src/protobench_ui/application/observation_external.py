"""Attach a single authorized input. Never substitute another device or request elevation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event, Thread
from time import time_ns, monotonic_ns

from protobench_observation.exchange import Record
from protobench_observation.observation import Source

type Emit = Callable[[Record], None]


@dataclass(frozen=True, slots=True)
class Request:
    mode: str
    first: Source
    second: Source | None = None
    tx_only: bool = False
    peer: str = ""
    number: int = 0
    framing: str = ""
    manufacturer: str = ""

    @property
    def source(self) -> Source:
        if self.mode == "usb":
            return self.first
        if self.mode == "tap":
            rx = "" if self.tx_only else self.first.session
            tx = self.first.session if self.tx_only else self.second.session if self.second else ""
            path = f"RX {rx or '-'} / TX {tx or '-'}"
            return Source(
                path,
                path,
                self.manufacturer,
                protocol=f"{self.number} {self.framing}",
                origin="profile",
                coverage="" if rx and tx else "rx" if rx else "tx",
            )
        path = f"{self.peer} · {self.number}"
        return Source(
            self.first.session, self.first.name, self.manufacturer, address=path, origin="profile"
        )


@dataclass(frozen=True, slots=True)
class External:
    choices: Callable[[str], tuple[Source, ...]]
    run: Callable[[Request, Emit, Event], None]


class Receiver:
    """One background reader. Its public interface has no transport commands."""

    def __init__(self, ports: External, request: Request) -> None:
        self.ports = ports
        self.request = request
        self.ready = Event()
        self.done = Event()
        self._stop = Event()
        self.error = ""
        self._last: Record | None = None

    def observe(self, receive: Emit) -> Callable[[], None]:
        Thread(target=self._run, args=(receive,), name="observation-reader", daemon=True).start()
        return self._stop.set

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()

    def _run(self, receive: Emit) -> None:
        request = self.request
        session = request.source.session

        def emit(row: Record) -> None:
            if not self._stop.is_set() or row.event == "observation.lost":
                receive(replace(row, session=session))
                self._last = row
                if row.event == "observation.ready":
                    self.ready.set()

        try:
            choices = self.ports.choices(request.mode)
            if any(
                item is not None and choices.count(item) != 1
                for item in (request.first, request.second)
            ):
                self.error = "observation.changed"
            elif not self._stop.is_set():
                self.ports.run(request, emit, self._stop)
                if not self._stop.is_set():
                    self.error = "observation.interrupted"
        except Exception as exc:
            if not self._stop.is_set():
                self.error = reason(exc, request.mode)
        finally:
            if self.error and self._last is not None:
                receive(
                    Record(
                        session,
                        self._last.seq + 1,
                        monotonic_ns(),
                        time_ns(),
                        self._last.channel,
                        "event",
                        event="observation.interrupted",
                        error=True,
                    )
                )
            self.done.set()


def reason(exc: Exception, mode: str) -> str:
    if isinstance(exc, PermissionError):
        return "observation.denied"
    if isinstance(exc, FileNotFoundError):
        if mode == "usb":
            return "observation.usb_driver"
        return "observation.changed" if mode == "tap" else "observation.net_driver"
    if isinstance(exc, ValueError):
        return "observation.bad_source"
    return "observation.interrupted"
