"""Qt time zones for the exchange display. Captures keep their original timestamps."""

from functools import cache

from PySide6.QtCore import QDateTime, QTimeZone

from protobench.application.exchange import Record


@cache
def available_time_zones() -> tuple[str, ...]:
    """List Qt's zone IDs once, leaving the UTC and system choices to the selector."""
    ids = (bytes(zone.data()).decode("ascii") for zone in QTimeZone.availableTimeZoneIds())
    return tuple(name for name in ids if name not in ("UTC", "system"))


def _resolve_zone(name: str) -> tuple[str, QTimeZone]:
    if name == "system":
        zone = QTimeZone.systemTimeZone()
    elif name != "UTC" and name in available_time_zones():
        zone = QTimeZone(name.encode("ascii"))
    else:
        return "UTC", QTimeZone.utc()
    return (name, zone) if zone.isValid() else ("UTC", QTimeZone.utc())


class LogTime:
    """Keep one resolved zone and the last formatted second per view."""

    def __init__(self) -> None:
        self._requested = self._name = "UTC"
        self._zone = QTimeZone.utc()
        self._second: int | None = None
        self._hms = ""

    def select(self, name: str) -> str:
        """Return the effective choice even if a saved zone is unavailable on this host."""
        if name != self._requested:
            self._name, self._zone = _resolve_zone(name)
            self._requested = name
            self._second = None
        return self._name

    def stamp(self, record: Record, clock: str, precision: int) -> str:
        if clock != "absolute":
            return record.stamp(clock, precision)
        # Qt resolves daylight saving at the recorded second. Keep subsecond digits as integers.
        second, fraction = divmod(record.wall_ns, 1_000_000_000)
        if second != self._second:
            self._hms = QDateTime.fromSecsSinceEpoch(second, self._zone).toString("HH:mm:ss")
            self._second = second
        return self._hms + (f".{fraction:09}"[: precision + 1] if precision else "")
