"""UX35 pure builders, storage helpers and loopback photometer simulator server."""

from __future__ import annotations

import importlib
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from support import needs_symlinks

from protobench.application.connection_profiles import (
    ProfileConflict,
)
from protobench.application.protocol_editor import Row
from protobench.application.photometer_example import (
    EXAMPLE_PROGRAM_FILENAME,
    EXAMPLE_PROTOCOL_FILENAME,
    EXAMPLE_PROTOCOL_ID,
    EXAMPLE_ROLE_ID,
    EXAMPLE_SERIES_ID,
    LOOP_COUNT,
    ensure_program_file,
    ensure_protocol_file,
    example_file_paths,
    photometer_connection_profile,
    photometer_profile_draft,
    photometer_program_model,
    photometer_protocol_draft,
    photometer_protocol_model,
    upsert_example_profile,
)
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import KIND
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment import ExperimentDocument, LoopStep, SendStep
from protobench.domain.model.experiment_preflight import path_escapes, validate_static
from protobench.domain.network import TcpSettings
from protobench.domain.program.runner import ProtocolPin, preflight
from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    model_absorbance,
    photometer_protocol,
)
from protobench.domain.validation import Level
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.infrastructure.photometer_example_server import (
    LOCAL_HOST,
    PhotometerExampleServer,
)
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.simulator_net import Server

VERSION = "0.1.0.0"


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    out = bytearray()
    deadline = time.monotonic() + 2.0
    while len(out) < size:
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"short simulator reply {len(out)}/{size}"
        sock.settimeout(remaining)
        chunk = sock.recv(size - len(out))
        assert chunk, "simulator closed the connection"
        out.extend(chunk)
    return bytes(out)


def test_profile_draft_and_official_codec_roundtrip(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    draft = photometer_profile_draft(23456)
    assert draft.kind is ChannelKind.TCP_CLIENT
    assert isinstance(draft.settings, TcpSettings)
    assert draft.settings.host == "127.0.0.1"
    assert draft.settings.port == 23456
    assert draft.settings.tls.enabled is False
    assert draft.retry.enabled is False
    assert draft.error() == ""
    assert draft.effective_key == draft.default_key()
    decoded = files.decode_draft(files.encode_draft(draft))
    assert decoded == draft

    profile = photometer_connection_profile("Photometer simulator", 23456)
    path = files.new_path()
    files.change(path, None, profile)
    assert files.read(path)[0] == profile

    for bad_port in (0, 65536, -3):
        with pytest.raises(ValueError):
            photometer_profile_draft(bad_port)
    with pytest.raises(ValueError):
        photometer_connection_profile("", 23456)


def test_upsert_profile_is_idempotent_and_updates_port(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    other = photometer_connection_profile("Other device", 25000)
    other_path = files.new_path()
    files.change(other_path, None, other)

    p1 = photometer_connection_profile("Photometer simulator", 23456)
    entry1, all1 = upsert_example_profile(files, p1)
    assert len(all1) == 2 and entry1.profile == p1
    backups_after_first = files.copies(entry1.path)

    entry2, all2 = upsert_example_profile(files, p1)
    assert entry2.path == entry1.path and len(all2) == 2
    assert files.copies(entry1.path) == backups_after_first
    assert entry2.path.stat().st_mtime_ns == entry1.path.stat().st_mtime_ns

    p3 = photometer_connection_profile("photometer SIMULATOR", 23999)
    entry3, all3 = upsert_example_profile(files, p3)
    assert entry3.path == entry1.path and len(all3) == 2
    settings = entry3.profile.channel.settings
    assert isinstance(settings, TcpSettings) and settings.port == 23999
    names = [e.profile.name for e in files.list_profiles()[0]]
    assert "Other device" in names and entry3.profile.name in names


def test_upsert_profile_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    p1 = photometer_connection_profile("Photometer simulator", 23456)

    def conflict(path: Path, before: Any, after: Any) -> None:
        raise ProfileConflict("busy")

    monkeypatch.setattr(files, "change", conflict)
    with pytest.raises(ProfileConflict):
        upsert_example_profile(files, p1)

    monkeypatch.setattr(files, "change", lambda path, before, after: None)
    with pytest.raises(OSError, match="missing"):
        upsert_example_profile(files, p1)


def test_protocol_draft_and_ensure_protocol_file(tmp_path: Path) -> None:
    library = tmp_path / "library"
    drafts = tmp_path / "drafts"
    files = EditorFiles(importlib.import_module, VERSION, library, drafts)
    draft = photometer_protocol_draft("Photometer simulator", VERSION)
    assert draft.record(Row())["format"] == KIND

    model = photometer_protocol_model("Photometer simulator", VERSION)
    reference = photometer_protocol()
    assert [c.id for c in model.commands] == [c.id for c in reference.commands]
    assert [c.id for c in model.commands] == ["start", "lamp_off", "measure", "read_a"]
    projected = Projection().project(draft.tree())
    assert projected == model

    path = tmp_path / "out" / EXAMPLE_PROTOCOL_FILENAME
    ensure_protocol_file(files, draft, path)
    assert path.is_file()
    first_bytes = path.read_bytes()
    backups_dir = path.parent / "backups"
    backups_before = sorted(backups_dir.glob("*.bak")) if backups_dir.exists() else []

    ensure_protocol_file(files, draft, path)
    assert path.read_bytes() == first_bytes
    backups_after = sorted(backups_dir.glob("*.bak")) if backups_dir.exists() else []
    assert backups_after == backups_before

    changed = photometer_protocol_draft("Renamed simulator", VERSION)
    ensure_protocol_file(files, changed, path)
    assert files.read(path).draft.name == "Renamed simulator"

    path.write_bytes(b"{broken json")
    ensure_protocol_file(files, draft, path)
    assert files.read(path).draft.name == "Photometer simulator"


@needs_symlinks
def test_example_protocol_refuses_symlink(tmp_path: Path) -> None:
    files = EditorFiles(importlib.import_module, VERSION, tmp_path / "library", tmp_path / "drafts")
    draft = photometer_protocol_draft("Photometer simulator", VERSION)
    path = tmp_path / EXAMPLE_PROTOCOL_FILENAME
    ensure_protocol_file(files, draft, path)
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        ensure_protocol_file(files, draft, link)


def test_program_model_schema_roundtrip_and_ensure_program_file(
    tmp_path: Path,
) -> None:
    model = photometer_program_model("Photometer example", VERSION)
    static_errors = [i for i in validate_static(model) if i.level is Level.ERROR]
    assert static_errors == []
    pins = {role.id: ProtocolPin(default_timeout_ms=1000) for role in model.roles}
    role_map = {EXAMPLE_ROLE_ID: "session-1"}
    run_errors = [i for i in preflight(model, role_map, pins) if i.level is Level.ERROR]
    assert run_errors == []

    protocol = photometer_protocol()
    command_ids = {c.id for c in protocol.commands}
    sends = [s for s in model.all_steps() if isinstance(s, SendStep)]
    assert sends and all(s.send.command in command_ids for s in sends)
    assert "lamp_off" in [s.send.command for s in sends]
    role = model.roles[0]
    assert role.protocol.id == PH_PROTOCOL_ID == EXAMPLE_PROTOCOL_ID
    assert role.protocol.file == EXAMPLE_PROTOCOL_FILENAME
    assert not path_escapes(role.protocol.file)
    assert role.cleanup is not None
    cleanup_cmds = [s.send.command for s in role.cleanup.steps if isinstance(s, SendStep)]
    assert cleanup_cmds == ["lamp_off"]
    loop = next(s for s in model.program if isinstance(s, LoopStep))
    assert loop.count == LOOP_COUNT
    assert role.protocol.digest == ""

    codec = ExperimentCodec(importlib.import_module)
    files: Files = Files(codec, VERSION)
    doc = codec.from_model(model)
    encoded = codec.encode(doc, "json")
    decoded = codec.decode(encoded, "json")
    roundtrip_model: ExperimentDocument = decoded.experiment
    assert roundtrip_model.to_tree() == model.to_tree()

    path = tmp_path / "programs" / EXAMPLE_PROGRAM_FILENAME
    ensure_program_file(codec, files, model, path)
    assert files.read(path).experiment.to_tree() == model.to_tree()
    backups_dir = path.parent / "backups"
    count_first = len(list(backups_dir.glob("*.bak")))

    ensure_program_file(codec, files, model, path)
    assert len(list(backups_dir.glob("*.bak"))) == count_first

    renamed = photometer_program_model("Second run", VERSION)
    ensure_program_file(codec, files, renamed, path)
    assert files.read(path).experiment.name == "Second run"
    assert len(list(backups_dir.glob("*.bak"))) == count_first + 1

    path.write_bytes(b"{not valid")
    ensure_program_file(codec, files, model, path)
    assert files.read(path).experiment.name == model.name

    for bad_loop, bad_pause in ((0, 40), (101, 40), (3, 0), (3, 5001)):
        with pytest.raises(ValueError):
            photometer_program_model("Bad", VERSION, loop_count=bad_loop, pause_ms=bad_pause)


@needs_symlinks
def test_example_program_refuses_symlink(tmp_path: Path) -> None:
    model = photometer_program_model("Photometer example", VERSION)
    codec = ExperimentCodec(importlib.import_module)
    files: Files = Files(codec, VERSION)
    path = tmp_path / EXAMPLE_PROGRAM_FILENAME
    ensure_program_file(codec, files, model, path)
    link = tmp_path / "program_link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        ensure_program_file(codec, files, model, link)


def test_example_file_paths_and_protocol_format_constants(tmp_path: Path) -> None:
    settings_file = tmp_path / "cfg" / "ProtoBench.ini"
    p_path, prog_path = example_file_paths(settings_file)
    assert p_path == settings_file.parent / "examples" / EXAMPLE_PROTOCOL_FILENAME
    assert prog_path == settings_file.parent / "examples" / EXAMPLE_PROGRAM_FILENAME
    assert EXAMPLE_SERIES_ID in [s.id for s in photometer_program_model("x", VERSION).series]


def test_server_frames_lamp_model_reconnect_and_close() -> None:
    server = PhotometerExampleServer(reply_delay_ms=1, measurement_delay_ms=1)
    assert server.port == 0
    server.start()
    first_port = server.port
    assert first_port > 0 and server.closed is False
    thread = server.thread
    assert thread is not None and thread.is_alive()
    server.start()
    assert server.port == first_port and server.thread is thread

    with socket.create_connection((LOCAL_HOST, first_port), timeout=2.0) as sock:
        for command, wire_code in (
            (b"\x10", 0x10),
            (b"\x20", 0x20),
            (b"\x21", 0x21),
        ):
            sock.sendall(command)
            reply = _recv_exact(sock, 6)
            assert reply[0] == wire_code and reply[5] == 0
            value = struct.unpack(">f", reply[1:5])[0]
            assert abs(value - model_absorbance(25.0)) < 0.01
        sock.sendall(b"\x13")
        off_reply = _recv_exact(sock, 6)
        assert off_reply[0] == 0x13 and struct.unpack(">f", off_reply[1:5])[0] == 0.0
        sock.sendall(b"\x21")
        still_off = _recv_exact(sock, 6)
        assert struct.unpack(">f", still_off[1:5])[0] == 0.0
    assert not bool(server.lamp_on)

    # TCP reconnect after peer disconnect is served by the same loop.
    with socket.create_connection((LOCAL_HOST, first_port), timeout=2.0) as sock2:
        sock2.sendall(b"\x10")
        back_on = _recv_exact(sock2, 6)
        assert struct.unpack(">f", back_on[1:5])[0] > 0.4
    deadline = time.monotonic() + 2.0
    while not bool(server.lamp_on) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert bool(server.lamp_on)
    assert server.command_names().count("lamp_off") >= 1

    server.close()
    server.close()
    assert bool(server.closed) and bool(server.joined)
    assert server.thread is not None and not server.thread.is_alive()
    with pytest.raises(OSError):
        socket.create_connection((LOCAL_HOST, first_port), timeout=0.5).close()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((LOCAL_HOST, first_port))
    with pytest.raises(RuntimeError):
        server.start()


def test_server_context_manager_and_settings_validation() -> None:
    with PhotometerExampleServer() as server:
        assert server.port > 0 and not server.closed
    assert bool(server.closed) and bool(server.joined)

    with pytest.raises(ValueError):
        PhotometerExampleServer(reply_delay_ms=-1)
    with pytest.raises(ValueError):
        PhotometerExampleServer(measurement_delay_ms=-1)


def test_server_close_edge_branches() -> None:
    fresh = PhotometerExampleServer()
    fresh.close()
    assert bool(fresh.closed) and bool(fresh.joined) and fresh.thread is None

    own_thread = PhotometerExampleServer()
    own_thread._thread = threading.current_thread()
    own_thread.close()
    assert bool(own_thread.closed) and not bool(own_thread.joined)


def test_server_serve_exception_branches() -> None:
    class FlakyServer:
        def __init__(self, owner: PhotometerExampleServer) -> None:
            self.owner = owner
            self.calls = 0

        def poll(self, timeout: float) -> bool:
            self.calls += 1
            if self.calls == 1:
                raise ValueError("transient poll error")
            self.owner._stop.set()
            raise ValueError("stopping")

    s1 = PhotometerExampleServer()
    fake1 = FlakyServer(s1)
    s1._serve(cast("Server", fake1))
    assert fake1.calls == 2

    class ImmediateStopServer:
        def poll(self, timeout: float) -> bool:
            raise OSError("stop now")

    s1._stop.set()
    s1._serve(cast("Server", ImmediateStopServer()))


def test_server_start_thread_failure_cleans_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = PhotometerExampleServer()
    real_start = threading.Thread.start

    def fail_start(self: threading.Thread) -> None:
        raise RuntimeError("thread start refused")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    try:
        with pytest.raises(RuntimeError, match="thread start refused"):
            s.start()
    finally:
        monkeypatch.setattr(threading.Thread, "start", real_start)
    assert s.closed is True and s._cm is None
    assert s.port > 0
    with pytest.raises(OSError):
        socket.create_connection((LOCAL_HOST, s.port), timeout=0.5).close()
    s.close()
    assert s.joined is True


def test_server_close_second_join_when_thread_unresponsive() -> None:
    class StuckThread:
        def __init__(self) -> None:
            self.join_timeouts: list[float | None] = []

        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            self.join_timeouts.append(timeout)

    s = PhotometerExampleServer()
    stuck = StuckThread()
    s._thread = cast("threading.Thread", stuck)
    s.close()
    assert stuck.join_timeouts == [3.0, 1.0]
    assert s.closed and not s.joined
