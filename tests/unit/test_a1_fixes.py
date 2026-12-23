"""A1 security fixes: bounded partial receive buffers and literal escaped tooltips."""

from __future__ import annotations

import html
import queue
import time
from collections.abc import Callable
from html.parser import HTMLParser

import pytest
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QTreeWidgetItem

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.application.devices.device_list import DeviceEntry
from protobench.application.i18n.catalogue import load_catalogue
from protobench.application.i18n.translator import Translator
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.devices import ChannelKind, DeviceInfo, Prop
from protobench.domain.model.layout import MAX_FRAME
from protobench.domain.model.protocol import Receive, Settings
from protobench.domain.receive import ReceivePlan
from protobench.domain.network import TcpSettings
from protobench.domain.transport import (
    ChannelError,
    Chunk,
    ControlOp,
    Frame,
    Rx,
    SendRequest,
    TransactionDone,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.worker import (
    MAX_PARTIAL_PEERS,
    ChannelWorker,
    PartialAction,
    PartialFramePool,
)
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.connection.device_details import DeviceDetailsFrame
from protobench.presentation.context import UiContext
from protobench.resource_files import read_resource

LIMIT_CODE = "receive.error.limit"


class QueueBackend:
    """In-memory backend feeding scripted chunks and recording close state."""

    def __init__(self) -> None:
        self.incoming: queue.Queue[Chunk] = queue.Queue()
        self.closed = False
        self.cancelled = False
        self.read_count = 0

    def open(self) -> None:
        return None

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        del max_bytes
        if self.closed:
            return None
        try:
            chunk = self.incoming.get(timeout=min(max(timeout_s, 0.001), 0.02))
        except queue.Empty:
            return None
        self.read_count += 1
        return chunk

    def write(self, data: bytes, timeout_s: float) -> int:
        del timeout_s
        return len(data)

    def control(self, op: ControlOp) -> None:
        del op

    def cancel(self) -> None:
        self.cancelled = True

    def close(self) -> None:
        self.closed = True


class MultiPeerBackend(QueueBackend):
    def __init__(self, peers: tuple[str, ...]) -> None:
        super().__init__()
        self.current_peers = peers

    def set_target(self, peer: str | None) -> None:
        del peer

    def peers(self) -> tuple[str, ...]:
        return self.current_peers


def _drain(delivery: SessionDelivery, seen: list[object]) -> None:
    seen.extend(delivery.drain_control())
    seen.extend(delivery.drain_bulk(time.monotonic_ns(), force=True))


def _wait_until(seen: list[object], delivery: SessionDelivery, pred: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        _drain(delivery, seen)
        if pred():
            return
        time.sleep(0.005)
    _drain(delivery, seen)
    assert pred(), "condition was not met before the deadline"


def _delivered_sizes(events: list[object]) -> list[int]:
    sizes: list[int] = []
    for ev in events:
        if isinstance(ev, (Rx, Frame)):
            sizes.append(len(ev.data))
        elif isinstance(ev, TransactionDone) and ev.response is not None:
            sizes.append(len(ev.response))
    return sizes


def _rx_payloads(events: list[object]) -> list[bytes]:
    return [ev.data for ev in events if isinstance(ev, Rx)]


def _start_worker(
    factory: Callable[[], QueueBackend], max_frame: int | None = None
) -> tuple[ChannelWorker, SessionDelivery, list[object]]:
    delivery = SessionDelivery(lambda _lane: None)
    if max_frame is None:
        worker = ChannelWorker(factory, delivery, PerfCounterClock())
    else:
        worker = ChannelWorker(factory, delivery, PerfCounterClock(), max_frame=max_frame)
    seen: list[object] = []
    worker.start()
    return worker, delivery, seen


def test_partial_pool_bounds_discard_and_total_budget() -> None:
    default_pool = PartialFramePool()
    assert default_pool.max_frame == MAX_FRAME
    assert default_pool.max_total == 16 * MAX_FRAME
    with pytest.raises(ValueError, match="partial frame limits"):
        PartialFramePool(max_frame=0)
    with pytest.raises(ValueError, match="partial frame limits"):
        PartialFramePool(max_peers=0)
    with pytest.raises(ValueError, match="partial total budget"):
        PartialFramePool(max_total=0)

    pool = PartialFramePool(max_frame=10, max_peers=5, max_total=25)
    assert pool.append_partial("a", None, b"x" * 9) is PartialAction.BUFFERED
    assert pool.append_partial("a", None, b"") is PartialAction.BUFFERED
    completed = pool.complete("a", b"y")
    assert completed is not None and len(completed) == 10

    assert pool.append_partial("a", None, b"x" * 10) is PartialAction.BUFFERED
    assert pool.complete("a", b"") == b"x" * 10

    assert pool.append_partial("a", None, b"x" * 10) is PartialAction.BUFFERED
    refusals_before = pool.refusals
    assert pool.complete("a", b"z") is None
    assert pool.refusals == refusals_before + 1
    assert "a" not in pool.parts

    assert pool.append_partial("a", None, b"x" * 11) is PartialAction.REFUSED
    assert pool.is_discarding("a") and "a" not in pool.parts
    assert pool.append_partial("a", None, b"TAIL") is PartialAction.IGNORED
    assert "a" not in pool.parts

    assert pool.complete("standalone-big", b"q" * 11) is None
    assert pool.complete("standalone-small", b"q") == b"q"

    pool.clear_peer("a")
    assert not pool.is_discarding("a")
    assert pool.append_partial("a", None, b"OK") is PartialAction.BUFFERED

    peer_pool = PartialFramePool(max_frame=10, max_peers=5, max_total=25)
    assert peer_pool.append_partial("p0", None, b"0" * 10) is PartialAction.BUFFERED
    assert peer_pool.append_partial("p1", None, b"1" * 10) is PartialAction.BUFFERED
    assert peer_pool.append_partial("p2", None, b"2" * 5) is PartialAction.BUFFERED
    sum_before = sum(len(p.data) for p in peer_pool.parts.values())
    assert sum_before == 25
    assert peer_pool.append_partial("p2", None, b"2") is PartialAction.REFUSED
    total_after = sum(len(p.data) for p in peer_pool.parts.values())
    assert total_after <= peer_pool.max_total and "p2" not in peer_pool.parts
    assert peer_pool.is_discarding("p2")
    peer_pool.retain_peers(["p0"])
    assert set(peer_pool.parts) == {"p0"} and "p2" not in peer_pool.discarding
    peer_pool.clear()
    assert not peer_pool.parts and not peer_pool.discarding

    count_pool = PartialFramePool(max_frame=10, max_peers=2, max_total=100)
    assert count_pool.append_partial("p0", None, b"a") is PartialAction.BUFFERED
    assert count_pool.append_partial("p1", None, b"b") is PartialAction.BUFFERED
    assert count_pool.append_partial("p2", None, b"c") is PartialAction.REFUSED
    assert set(count_pool.parts) == {"p0", "p1"}

    evict_pool = PartialFramePool(max_frame=4, max_peers=1)
    for index in range(evict_pool.max_discard + 2):
        assert evict_pool.append_partial(f"peer{index}", None, b"12345") is PartialAction.REFUSED
    assert len(evict_pool.discarding) == evict_pool.max_discard


def test_worker_partial_cap_boundary_discard_and_recovery() -> None:
    backend = QueueBackend()
    worker, delivery, seen = _start_worker(lambda: backend, max_frame=64)
    try:
        backend.incoming.put(Chunk(b"A" * 63, False))
        _wait_until(
            seen, delivery, lambda: sum(len(p.data) for p in worker._rx_parts.values()) == 63
        )
        backend.incoming.put(Chunk(b"B", True))
        _wait_until(seen, delivery, lambda: b"A" * 63 + b"B" in _rx_payloads(seen))

        backend.incoming.put(Chunk(b"C" * 64, False))
        _wait_until(
            seen, delivery, lambda: sum(len(p.data) for p in worker._rx_parts.values()) == 64
        )
        backend.incoming.put(Chunk(b"D", False))
        _wait_until(seen, delivery, lambda: worker.partial_refusals >= 1)
        backend.incoming.put(Chunk(b"TAIL", False))
        backend.incoming.put(Chunk(b"boundary", True))
        backend.incoming.put(Chunk(b"OK", True))
        _wait_until(seen, delivery, lambda: b"OK" in _rx_payloads(seen))
        time.sleep(0.05)
        _drain(delivery, seen)

        assert worker.is_alive()
        assert worker.partial_refusals == 1
        payloads = _rx_payloads(seen)
        assert b"TAIL" not in payloads and b"boundary" not in payloads
        assert b"C" * 64 + b"D" not in payloads
        assert max(_delivered_sizes(seen)) <= 64
        errors = [ev for ev in seen if isinstance(ev, ChannelError) and ev.code == LIMIT_CODE]
        assert errors
        catalogues = {
            lang: load_catalogue(read_resource("locales", f"{lang}.toml")) for lang in ("en", "ru")
        }
        en_text = Translator(catalogues, "en").t(LIMIT_CODE)
        ru_text = Translator(catalogues, "ru").t(LIMIT_CODE)
        assert en_text == "The received frame exceeds the size limit."
        assert ru_text != LIMIT_CODE and ru_text != en_text and "Traceback" not in ru_text
    finally:
        worker.close()
        assert worker.join(2.0)


def test_worker_complete_cap_and_invalid_max_frame() -> None:
    backend = QueueBackend()
    delivery = SessionDelivery(lambda _lane: None)
    clock = PerfCounterClock()
    for bad in (0, -1, MAX_FRAME + 1):
        with pytest.raises(ValueError, match="invalid max_frame"):
            ChannelWorker(lambda: QueueBackend(), delivery, clock, max_frame=bad)

    worker, delivery, seen = _start_worker(lambda: backend, max_frame=32)
    try:
        backend.incoming.put(Chunk(b"X" * 33, True))
        _wait_until(seen, delivery, lambda: worker.partial_refusals >= 1)
        backend.incoming.put(Chunk(b"good", True))
        _wait_until(seen, delivery, lambda: b"good" in _rx_payloads(seen))
        assert max(_delivered_sizes(seen)) <= 32
        assert b"X" * 33 not in _rx_payloads(seen)
        assert worker.is_alive()
    finally:
        worker.close()
        worker.join(2.0)


def test_worker_multi_peer_total_budget_and_peer_disconnect_cleanup() -> None:
    peers = tuple(f"p{i}" for i in range(24))
    backend = MultiPeerBackend(peers)
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock(), max_frame=100)
    worker.start()
    seen: list[object] = []
    try:
        for peer in peers:
            backend.incoming.put(Chunk(b"p" * 90, False, peer=peer))
        _wait_until(seen, delivery, lambda: backend.read_count == len(peers))
        total = sum(len(p.data) for p in worker._rx_parts.values())
        assert total <= worker._partials.max_total
        assert all(len(p.data) <= 100 for p in worker._rx_parts.values())
        assert len(worker._rx_parts) <= MAX_PARTIAL_PEERS

        backend.current_peers = ("p0",)
        _wait_until(seen, delivery, lambda: set(worker._rx_parts) <= {"p0"})
        assert set(worker._partials.discarding) <= {"p0"}
        assert worker.is_alive()
    finally:
        worker.close()
        worker.join(2.0)


def test_worker_discard_and_partials_cleared_on_reconnect_and_inbound() -> None:
    created: list[QueueBackend] = []

    def factory() -> QueueBackend:
        backend = QueueBackend()
        created.append(backend)
        return backend

    worker, delivery, seen = _start_worker(factory, max_frame=64)
    try:
        _wait_until(seen, delivery, lambda: bool(created))
        created[0].incoming.put(Chunk(b"S" * 64, False))
        created[0].incoming.put(Chunk(b"S", False))
        _wait_until(
            seen,
            delivery,
            lambda: worker.partial_refusals >= 1 and worker._partials.is_discarding(""),
        )
        worker.reconnect()
        _wait_until(seen, delivery, lambda: len(created) >= 2)
        assert not worker._rx_parts and not worker._partials.discarding
        created[1].incoming.put(Chunk(b"fresh", True))
        _wait_until(seen, delivery, lambda: b"fresh" in _rx_payloads(seen))
        assert b"S" * 64 not in b"".join(_rx_payloads(seen))

        created[1].incoming.put(Chunk(b"P" * 64, False))
        created[1].incoming.put(Chunk(b"P", False))
        _wait_until(seen, delivery, lambda: worker._partials.is_discarding(""))
        worker.set_inbound(None)
        _wait_until(seen, delivery, lambda: not worker._partials.discarding)
        assert not worker._rx_parts
        created[1].incoming.put(Chunk(b"after-inbound", True))
        _wait_until(seen, delivery, lambda: b"after-inbound" in _rx_payloads(seen))
        assert worker.is_alive()
    finally:
        worker.close()
        worker.join(2.0)


def test_worker_protocol_partial_registry_cap_and_token_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.infrastructure.transports.worker import _Active

    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: QueueBackend(), delivery, PerfCounterClock())
    monkeypatch.setattr(worker, "_protocol", lambda *args: None)
    plan = ReceivePlan(Settings(receive=Receive("terminator", terminator=b"!")))
    request = SendRequest(1, b"q", expect_response=True, timeout_ms=2000, receive=plan)
    now = PerfCounterClock().monotonic_ns()
    active = _Active(request, now, now + 5_000_000_000, 1, 1)
    worker._active = active
    for index in range(MAX_PARTIAL_PEERS):
        worker._receive(Chunk(b"a", False, peer=f"peer{index}"), now, active)
    assert len(worker._rx_parts) == MAX_PARTIAL_PEERS
    worker._receive(Chunk(b"b", False, peer="peer0"), now, active)
    assert len(worker._rx_parts) == MAX_PARTIAL_PEERS
    worker._receive(Chunk(b"z", False, peer="newpeer"), now, active)
    assert len(worker._rx_parts) == MAX_PARTIAL_PEERS
    assert "newpeer" in worker._rx_parts and "peer1" in worker._rx_parts
    assert "peer0" not in worker._rx_parts
    worker.close()

    raw_backend = QueueBackend()
    raw_worker, raw_delivery, raw_seen = _start_worker(lambda: raw_backend)
    try:
        raw_backend.incoming.put(Chunk(b"part-", False))
        _wait_until(raw_seen, raw_delivery, lambda: bool(raw_worker._rx_parts))
        raw_worker.submit(SendRequest(2, b"q", expect_response=True, timeout_ms=1000))
        _wait_until(raw_seen, raw_delivery, lambda: raw_worker._active is not None)
        raw_backend.incoming.put(Chunk(b"end", True))
        _wait_until(raw_seen, raw_delivery, lambda: b"part-end" in _rx_payloads(raw_seen))
    finally:
        raw_worker.close()
        raw_worker.join(2.0)


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.data: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.data.append(data)


def _assert_literal_tooltip(tip: str, original: str) -> None:
    collector = _TagCollector()
    collector.feed(tip)
    collector.close()
    assert collector.tags == []
    assert "".join(collector.data) == original
    assert html.unescape(tip) == original
    if "\n" not in original:
        doc = QTextDocument()
        doc.setHtml(tip)
        assert doc.toPlainText() == original


def test_escape_tooltip_and_device_details_sibling_tooltips(ui_ctx: UiContext) -> None:
    values = [
        "<font color='#ff0000'>SIB1</font>",
        "quote \"double\" and 'single' & <img src=x onerror=alert(1)>",
        "&lt;script&gt;alert(1)&lt;/script&gt;",
    ]
    keys = ("system_name", "serial_number", "firmware")
    props = tuple(
        Prop("protobench", key, value, "test") for key, value in zip(keys, values, strict=True)
    )
    info = DeviceInfo(ChannelKind.SERIAL, (), "dev-sibling", "loop", properties=props)
    frame = DeviceDetailsFrame(ui_ctx, lambda: None)
    try:
        frame.show_entry(DeviceEntry(ChannelKind.SERIAL, None, info, None, True))
        frame.show()
        QApplication.processEvents()
        items: list[QTreeWidgetItem] = []
        for row in range(frame.tree.topLevelItemCount()):
            group = frame.tree.topLevelItem(row)
            assert group is not None
            for child in range(group.childCount()):
                item = group.child(child)
                assert item is not None
                if item.toolTip(1):
                    items.append(item)
        assert len(items) == len(values)
        by_text = {html.unescape(item.toolTip(1)): item.toolTip(1) for item in items}
        for value in values:
            _assert_literal_tooltip(by_text[value], value)
    finally:
        frame.close()
        frame.deleteLater()
        QApplication.processEvents()


def test_profiles_window_name_file_and_extra_path_tooltips(ui_ctx: UiContext) -> None:
    profile_name = "<font color='#ff0000'>PNAME</font>"
    draft = ChannelDraft(TcpSettings(host="127.0.0.1", port=12345))
    files = ui_ctx.connection_files
    managed = files.new_path()
    files.change(managed, None, ConnectionProfile(profile_name, draft))
    win = ProfilesWindow(ui_ctx)
    try:
        win.reload()
        win.profiles.setCurrentRow(0)
        win._selection()
        entry = next(e for e in win.entries if e.profile.name == profile_name)
        _assert_literal_tooltip(win.details["name"].toolTip(), profile_name)
        _assert_literal_tooltip(win.details["file"].toolTip(), str(entry.path))

        extra_paths = ["<b>evil</b>.json", "dir/quote'&\".json"]
        win._tell("connection_profiles.migrated", None, extra_paths)
        _assert_literal_tooltip(win.notice.toolTip(), "\n".join(extra_paths))
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()
