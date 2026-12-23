"""USB and HID snapshots and portable settings."""

from dataclasses import replace

import pytest

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.application.transport.channel_state import ChannelKindBook
from protobench.domain.devices import DeviceInfo, DeviceKey
from protobench.domain.usb import UsbSettings, HidSettings
from protobench.infrastructure.connection_json import encode_profile, decode_profile


@pytest.mark.parametrize("settings", [UsbSettings(transfer="interrupt"), HidSettings(report_id=5)])
def test_portable_usb_draft(settings: UsbSettings | HidSettings) -> None:
    key = DeviceKey("serial", "usb:aaaa:bbcc:1234")
    draft = ChannelDraft(settings, device=key)
    profile = ConnectionProfile("Bench", draft)
    assert decode_profile(encode_profile(profile, "1.0.0.0")) == (profile, False)
    assert replace(draft, device=None).error()
    with pytest.raises(ValueError):
        replace(draft, device=DeviceKey("path", "/tmp/x")).check_identity()

    info = DeviceInfo(draft.kind, (key,), "sample", "usb:1-2")
    book = ChannelKindBook()
    book.set("s", draft.kind)
    book.set_device("s", draft, info)
    assert book.device("s") == (draft, info)
    book.forget("s")
    assert book.device("s") is None


def test_all_usb_facade_values_and_invalid_restores() -> None:
    from support import MemoryStore
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.transport.usb_settings import UsbSettingsFacade, USB_KEYS

    usb = UsbSettings(2, 3, 4, 5, 134, "control", 18, 19, True, 192, 12, 28, 40, 55)
    hid = HidSettings("input", 99, 128)
    registry = SettingsRegistry(USB_KEYS)
    settings = Settings(MemoryStore(), registry)
    editor = UsbSettingsFacade(settings)
    editor.save(usb)
    editor.save(hid)
    assert UsbSettingsFacade(settings).load_usb() == usb
    assert UsbSettingsFacade(settings).load_hid() == hid
    broken = MemoryStore({key.name: "bad value" for key in USB_KEYS})
    fallback = UsbSettingsFacade(Settings(broken, registry))
    assert fallback.load_usb() == UsbSettings()
    assert fallback.load_hid() == HidSettings()


@pytest.mark.parametrize("fmt", ["json", "yaml", "ini"])
def test_sparse_channel_hints_round_trip(fmt: str) -> None:
    import json
    from unit.test_formats import sample, decode, encode

    tree = sample()
    tree["channels"] = [
        {
            "id": "u",
            "kind": "usb",
            "settings": {"transfer": "control", "length": 0, "detach": False},
        },
        {"id": "h", "kind": "hid", "settings": {"report": "feature", "report_length": 4095}},
    ]
    document = decode(json.dumps(tree).encode())
    restored = decode(encode(document, fmt), fmt)
    assert json.loads(encode(restored))["channels"] == tree["channels"]


@pytest.mark.parametrize(
    "kind,settings",
    [
        ("usb", {"endpoint_in": 15}),
        ("usb", {"timeout_ms": True}),
        ("usb", {"detach": 1}),
        ("usb", {"request_type": -1}),
        ("usb", {"transfer": "invalid"}),
        ("hid", {"report": "bad"}),
        ("hid", {"report_id": 256}),
        ("hid", {"report_length": 0}),
    ],
)
def test_invalid_hint_fails_before_binding(kind: str, settings: dict[str, object]) -> None:
    import json
    from unit.test_formats import sample, decode
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["channels"] = [{"id": "hint", "kind": kind, "settings": settings}]
    with pytest.raises(FormatError):
        decode(json.dumps(tree).encode())
