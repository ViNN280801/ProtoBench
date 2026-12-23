"""Protocol drafts, interchange and offline S2 vectors."""

from pathlib import Path

import pytest

from protobench import lazy
from protobench.domain.serial import SerialSettings
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.formats.document import FormatError
from protobench.infrastructure.protocol_editor import EditorFiles

pytestmark = pytest.mark.unit


def test_editor_s2_and_disk_conflict(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    first = Draft.new("Demo", "0.1.0.0")
    row = Row("commands", "A")
    draft = first.add(row, "Read").change(row, "code", "10")
    draft = draft.change(
        Row(),
        "defaults.layout.blocks",
        [
            {"id": "start", "kind": "const", "bytes": "02"},
            {"id": "cmd", "kind": "code"},
            {"id": "data", "kind": "payload"},
            {
                "id": "sum",
                "kind": "checksum",
                "algorithm": "XOR",
                "range": {"from": "cmd", "to": "data"},
            },
            {"id": "end", "kind": "const", "bytes": "03"},
        ],
    ).change(row, "payload", [{"id": "x", "kind": "const", "bytes": "01 23"}])
    assert not first.items("commands")
    checked = files.check(draft, "A", None)
    assert checked.frame.wire == bytes.fromhex("02 10 01 23 32 03")
    assert not checked.issues
    target = tmp_path / "protocol.yaml"
    saved = files.save(draft, target, None)
    other = files.read(target)
    assert saved.digest == other.digest == checked.digest
    files.save(draft.change(row, "name", "Changed"), target, saved.disk)
    with pytest.raises(FormatError, match="conflict"):
        files.save(other.draft, target, other.disk)


def test_offline_copy_and_identity_check(tmp_path: Path) -> None:
    import json

    root = tmp_path / "library"
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    assert files.entries() == ()
    root.mkdir()
    sample = Draft.new("Fixture", "0.1.0.0").change(Row(), "protocol.version", "v1")
    doc = files.codec.validate(sample.tree())
    target = root / "fixture.json"
    target.write_bytes(files.codec.encode(doc))
    key = sample.record(Row())["protocol"]["id"]
    entry = {
        "kind": "protocol",
        "id": key,
        "path": "fixture.json",
        "version": "v1",
        "digest": doc.digest,
    }
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"entries": [entry]}))
    (record,) = files.entries()
    copied = files.copy(record)
    assert copied.record(Row())["protocol"]["id"] != key
    assert copied.record(Row())["x-library"]["digest"] == doc.digest
    with pytest.raises(FormatError):
        files.save(copied, target, None)
    with pytest.raises(FormatError):
        files.read(target)
    target.write_bytes(b"{}")
    with pytest.raises(FormatError):
        files.copy(record)
    for invalid in (
        [entry, entry],
        [entry | {"path": "../fixture.json"}],
        [entry | {"path": "C:/x.json"}],
        ["x"],
    ):
        manifest.write_text(json.dumps({"entries": invalid}))
        with pytest.raises(FormatError):
            files.entries()


def test_sparse_hint_and_duplicate_rejection(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    hints = files.parse(
        '[{"id":"a","kind":"serial","settings":{"port":"test","ignored":1}}]', "[Hint]"
    )
    draft = Draft.new("Demo", "0.1.0.0").change(Row(), "channels", hints)
    settings = files.hint(draft, "a").settings
    assert isinstance(settings, SerialSettings) and settings.port == "test"
    with pytest.raises(FormatError):
        files.parse('{"x":1,"x":2}', "{scalar}")


def test_templates_and_variants(tmp_path: Path) -> None:
    from protobench.application.request_template import append_template

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    row = Row("commands", "read")
    draft = Draft.new("Protocol", "0.1.0.0").add(row, "Read").change(row, "code", "")
    binary = append_template(draft, row, "01 03 {addr:u16be} {count:u16}", False)
    binary = binary.change(row, "example", {"addr": 1, "count": 258})
    variants = [
        {"id": "serial", "kinds": ["serial"], "overrides": {}},
        {"id": "udp", "kinds": ["udp"], "overrides": {"settings": {"byte_order": "little"}}},
    ]
    binary = binary.change(Row(), "variants", variants)
    assert files.check(binary, "read", "serial").frame.wire == bytes.fromhex("01 03 00 01 01 02")
    assert files.check(binary, "read", "udp").frame.wire == bytes.fromhex("01 03 00 01 02 01")
    assert files.check(binary, "read", "missing").frame.issues
    assert binary.inherited(row, "byte_order", "udp") == ("little", "udp")
    text = append_template(draft, row, r"MEAS:WL {wl:.1f}\r\n", True).change(
        row, "example", {"wl": 1.125}
    )
    assert files.check(text, "read", None).frame.wire == b"MEAS:WL 1.1\r\n"
    for token in ("{addr:f32}", "{x:no}", "{x", "}", "gg", "{x:u8le:x}"):
        with pytest.raises(ValueError):
            append_template(binary, row, token, False)
    assert not draft.record(row).get("params")


def test_lossless_scopes_and_references(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    group, row = Row("groups", "g"), Row("commands", "c")
    original = Draft.new("Demo", "1.0.0.0").add(group, "Scope").add(row, "C", "g")
    assert original.name == "Demo"
    original = original.change(Row(), "defaults.timing.retries", 2)
    changed = original.change(group, "overrides.settings.timing.retries", 0)
    assert changed.inherited(row, "timing.retries", None) == (0, "g")
    assert changed.inherited(group, "timing.retries", None) == (2, "protocol")
    changed = changed.change(row, "x-data", [-0.0, True, 1])
    copied, second = original.remove([group]).paste([changed.record(row)])
    assert "group" not in copied.record(row)
    assert copied.record(second)["group"] == "g"
    assert copied.record(second)["x-data"] == [-0.0, True, 1]
    assert "x-data" not in original.record(row)
    restored = files.save(changed, tmp_path / "p.ini", None)
    assert restored.report and restored.draft.record(Row())["app"]["version"] == "0.1.0.0"
    assert restored.digest == files.read(tmp_path / "p.ini").digest
    assert files.check(changed, "", None).issues
    with pytest.raises(FormatError):
        files.hint(original, "missing")


def test_manifest_refusals(tmp_path: Path) -> None:
    import json
    from protobench.application.protocol_editor import LibraryEntry

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    entry = LibraryEntry("sample", "v1", "c" * 64, "sample.json")
    with pytest.raises(FormatError):
        files.copy(entry)
    manifest = tmp_path / "manifest.json"
    for raw in [
        b"\xff",
        b"[]",
        b'{"entries":[{}]}',
        b'{"entries":[{"kind":"protocol","id":"bad id","version":"",'
        b'"path":"p.json","digest":"invalid"}]}',
    ]:
        manifest.write_bytes(raw)
        with pytest.raises(FormatError):
            files.entries()
    manifest.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "protocol",
                        "id": entry.key,
                        "version": entry.version,
                        "path": entry.relative,
                        "digest": entry.digest,
                    }
                ]
            }
        )
    )
    (tmp_path / "sample.json").write_bytes(
        files.codec.encode(files.codec.validate(Draft.new("Demo", "0.1.0.0").tree()))
    )
    with pytest.raises(FormatError, match="conflict"):
        files.copy(entry)
    if hasattr(Path, "is_junction"):
        try:
            (tmp_path / "linked").symlink_to(tmp_path, target_is_directory=True)
        except OSError:
            return
        with pytest.raises(FormatError):
            EditorFiles(lazy.load, "0.1.0.0", tmp_path / "linked").entries()


def test_typed_slots_append_without_losing_metadata() -> None:
    from protobench.application.request_template import append_template

    row = Row("commands", "a")
    draft = Draft.new("Demo", "0.1.0.0").add(row, "Read")
    draft = append_template(draft, row, "{x:d} {y:s}", True)
    draft = draft.change(
        row,
        "params",
        [{"id": "x", "type": "i64", "unit": "ms", "x-v": [1]}, {"id": "y", "type": "text"}],
    )
    changed = append_template(draft, row, "{x:i64le}{z:bytes}", False)
    assert changed.record(row)["params"][0]["x-v"] == [1]
    assert changed.record(row)["payload"][-2]["byte_order"] == "little"
    for bad in ("", "{id:.ff}", "{bad id:s}", "{missing}", "{x:d", "{" * 65537):
        with pytest.raises(ValueError):
            append_template(draft, row, bad, True)


def test_hint_network_and_limits(tmp_path: Path) -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.infrastructure.connection_tree import MAX_BYTES

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    with pytest.raises(FormatError, match="limit"):
        files.parse("x" * (MAX_BYTES + 1), "Response")
    for kind in ("tcp_client", "tcp_server", "udp"):
        hints: list[dict[str, object]] = [{"id": "h", "kind": kind, "settings": {}}]
        draft = Draft.new("Demo", "0.1.0.0").change(Row(), "channels", hints)
        assert files.hint(draft, "h").kind == ChannelKind(kind)


def test_manifest_sentinel(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    manifest = tmp_path / "manifest.json"
    data = b'{"entries":[]}'.ljust(1024 * 1024)
    manifest.write_bytes(data)
    assert files.entries() == ()
    manifest.write_bytes(data + b" ")
    with pytest.raises(FormatError, match="limit"):
        files.entries()


@pytest.mark.parametrize("stage", ["logical", "wire"])
def test_deterministic_error_across_selections_and_variants(stage: str, tmp_path: Path) -> None:
    from protobench.domain.validation import Level

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    row = Row("commands", "c")
    first = Draft.new("Demo", "0.1.0.0").add(row, "C")
    draft = first.change(
        Row(),
        "variants",
        [
            {"id": "A", "kinds": ["serial"], "overrides": {}},
            {
                "id": "B",
                "kinds": ["udp"],
                "overrides": {
                    "rules": [{"id": "bad", "stage": stage, "op": "set", "index": 9, "value": "11"}]
                },
            },
        ],
    )
    for command, variant in [("", None), ("c", "A"), ("c", "B")]:
        problems = files.check(draft, command, variant).issues
        assert any(
            p.level == Level.ERROR and p.path.startswith(row.path) and p.code == "frame.error.size"
            for p in problems
        )
    with pytest.raises(FormatError):
        files.save(draft, tmp_path / "blocked.json", None)
    assert not (tmp_path / "blocked.json").exists()
    param = first.change(row, "params", [{"id": "value", "type": "u8"}])
    session = first.change(
        row, "payload", [{"id": "dest", "kind": "address", "source": "session", "type": "u8"}]
    )
    for i, missing in enumerate((param, session)):
        checked = files.check(missing, "c", None)
        assert checked.frame.issues and checked.frame.issues[0].level == Level.WARNING
        files.save(missing, tmp_path / f"{i}.json", None)


def test_recovery_bounds_and_corruption(tmp_path: Path) -> None:
    from protobench.application.protocol_editor import Recovery

    root = tmp_path / "drafts"
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library", root)
    draft = Draft.new("Invalid", "0.1.0.0").change(Row(), "defaults.timing.retries", "bad")
    with pytest.raises(FormatError):
        files.recover("../unsafe")
    with pytest.raises(FormatError):
        EditorFiles(lazy.load, "0.1.0.0", tmp_path).keep(Recovery(draft))
    with pytest.raises(FormatError):
        files.keep(Recovery(draft.change(Row(), "commands", "bad")))
    token = files.keep(Recovery(draft))
    assert files.recover(token).draft.tree() == draft.tree()
    (path,) = root.glob("*.json")
    with pytest.raises(FormatError):
        files.save(Draft.new("Other", "0.1.0.0"), path, None)
    assert files.recover(token).draft.tree() == draft.tree()
    path.write_bytes(b"{}")
    with pytest.raises(FormatError, match="conflict"):
        files.recover(token)
    files.forget(token)
    assert not path.exists()
    with pytest.raises(FormatError, match="limit"):
        files.keep(Recovery(draft.change(Row(), "protocol.name", "x" * (16 * 1024 * 1024))))


def test_invalid_frame_even_with_advanced_reply(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    row = Row("commands", "read")
    draft = Draft.new("Advanced", "0.1.0.0").add(row, "Read")
    draft = draft.change(
        row,
        "response",
        {
            "match": {"mode": "fixed", "offset": 0, "bytes": "01"},
            "layout": {"blocks": [{"kind": "const", "bytes": "01", "id": "a"}]},
        },
    )
    draft = draft.change(
        Row(), "defaults.rules", [{"id": "bad", "op": "set", "index": 9, "value": "01"}]
    )
    assert files.check(draft, "", None).issues[0].code == "frame.error.size"


@pytest.mark.parametrize("stage", ["logical", "framed", "wire"])
def test_missing_value_does_not_hide_bad_rule(stage: str, tmp_path: Path) -> None:
    from protobench.domain.validation import Level

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    row = Row("commands", "read")
    draft = Draft.new("Parameterized", "0.1.0.0").add(row, "Read").change(row, "code", "00")
    draft = draft.change(row, "params", [{"id": "v", "type": "u8"}])
    field = {"id": "data_v", "kind": "field", "type": "u8", "param": "v"}
    draft = draft.change(row, "payload", [field])
    rule = {"id": "bad", "op": "set", "index": 9, "value": "11", "stage": stage}
    blocked = draft.change(Row(), "defaults.rules", [rule])
    for selected in ("", "read"):
        issues = files.check(blocked, selected, None).issues
        assert any(p.level == Level.WARNING and p.code == "frame.error.parameter" for p in issues)
        assert any(
            p.level == Level.ERROR and p.code == "frame.error.size" and "bad" in p.path
            for p in issues
        )
    with pytest.raises(FormatError):
        files.save(blocked, tmp_path / "blocked.json", None)
    assert not (tmp_path / "blocked.json").exists()
    valid = draft.change(Row(), "defaults.rules", [rule | {"index": 1}])
    files.save(valid, tmp_path / "ok.json", None)
    variable = blocked.change(row, "params", [{"id": "v", "type": "bytes"}])
    variable = variable.change(row, "payload", [field | {"type": "bytes"}])
    files.save(variable, tmp_path / "variable.json", None)
    example = variable.change(row, "example", {"v": "00 " * 8 + "00"})
    assert files.check(example, "read", None).frame.wire == bytes(9) + b"\x11"


@pytest.mark.parametrize(
    ("op", "index", "count"),
    [("insert", -4, 0), ("remove", -1, 2), ("remove", 1, 2), ("set", -3, 0)],
)
def test_rule_bounds_with_missing_input(op: str, index: int, count: int, tmp_path: Path) -> None:
    from protobench.domain.validation import Level

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    row = Row("commands", "read")
    draft = Draft.new("Parameterized", "0.1.0.0").add(row, "Read").change(row, "code", "00 01")
    draft = draft.change(row, "params", [{"id": "v", "type": "u8"}])
    extra = {"count": count} if count else {"bytes" if op == "insert" else "value": "11"}
    rule = {"id": "bad", "op": op, "index": index, **extra}
    draft = draft.change(Row(), "defaults.rules", [rule])
    assert any(
        i.level == Level.ERROR and i.code == "frame.error.size"
        for i in files.check(draft, "", None).issues
    )


def test_missing_input_preserves_possible_stage_widths(tmp_path: Path) -> None:
    from protobench.domain.validation import Level

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    row = Row("commands", "read")
    draft = Draft.new("Stages", "0.1.0.0").add(row, "Read")
    draft = draft.change(row, "params", [{"id": "v", "type": "u8"}])
    draft = draft.change(row, "payload", [{"id": "n", "kind": "field", "type": "u8", "param": "v"}])
    draft = draft.change(Row(), "defaults.escaping", {"enabled": True, "preset": "dle"})
    rules = [
        {"id": "set", "op": "set", "index": 2, "stage": "wire", "value": "11"},
        {"id": "cut", "op": "remove", "count": 1, "index": 0, "stage": "framed"},
        {"id": "add", "op": "insert", "index": -1, "bytes": "00"},
    ]
    draft = draft.change(Row(), "defaults.rules", rules)
    assert all(i.level == Level.WARNING for i in files.check(draft, "", None).issues)
    assert (
        files.check(draft.change(row, "example", {"v": 16}), "read", None).frame.wire
        == b"\x10\x10\x11"
    )
    field = {"id": "n", "kind": "field", "type": "bytes", "value": "00 01"}
    for size in (None, {"expr": "2"}):
        payload = [field if not size else field | {"size": size}]
        literal = draft.change(row, "payload", payload).change(
            Row(), "defaults.rules", [{"id": "r", "op": "set", "index": 3, "value": "11"}]
        )
        assert any(i.level == Level.ERROR for i in files.check(literal, "", None).issues)


def test_hint_devices_require_a_unique_stable_key_of_the_requested_kind() -> None:
    from dataclasses import replace
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.protocol_editor import hint_devices
    from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
    from protobench.domain.usb import UsbSettings

    channel = ChannelDraft(UsbSettings())
    kind = channel.kind
    serial = DeviceKey("serial", "usb:aaaa:bbbb:ABC")
    location = DeviceKey("location", "usb:aaaa:bbbb@2-3")
    path = DeviceKey("path", "/dev/fixture")
    row = DeviceInfo(kind, (serial, location, path), "Fixture", "target")
    scan = ScanResult(kind, (row,))
    assert hint_devices(channel, scan) == {serial: row}
    duplicate = replace(row, keys=(serial, path), open_target="other")
    assert hint_devices(channel, ScanResult(kind, (row, duplicate))) == {location: row}
    assert hint_devices(channel, replace(scan, errors=("devices.error.scan_failed",))) == {}
    assert hint_devices(channel, replace(scan, kind=ChannelKind.HID)) == {}
    assert hint_devices(channel, ScanResult(kind, (replace(row, kind=ChannelKind.HID),))) == {}
    invalid = replace(row, keys=(DeviceKey("serial", "bad"),))
    assert hint_devices(channel, ScanResult(kind, (invalid,))) == {}
    assert channel.device is None
