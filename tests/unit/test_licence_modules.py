"""Licence attribution follows each independent distribution and its opt-in features."""

from dataclasses import replace
from importlib.resources import files

import pytest

from protobench.application.licence_modules import licence_modules
from protobench.application.licences import Component, LicencesError, load_licences

CATALOGUE = load_licences((files("protobench") / "resources/licences.toml").read_bytes())


def ids(components: tuple[Component, ...]) -> set[str]:
    assert len({c.id for c in components}) == len(components)
    return {c.id for c in components}


def test_libraries_retain_their_own_records_and_share_only_required_notices() -> None:
    modules = {m.id: m for m in licence_modules(CATALOGUE)}
    assert list(modules) == [
        "desktop",
        "core",
        "frames",
        "transports",
        "observation",
        "storage",
        "engine",
    ]
    assert ids(modules["core"].components) == {"protobench-core"}
    assert ids(modules["frames"].direct) == {"protobench-core", "reveng-crc-catalogue"}
    assert ids(modules["storage"].direct) == {
        "protobench-core",
        "protobench-frames",
        "protobench-transports",
        "reveng-crc-catalogue",
    }
    assert ids(modules["observation"].transitive) == {"reveng-crc-catalogue"}
    engine = modules["engine"]
    assert ids(engine.direct) == {
        "protobench-core",
        "protobench-frames",
        "protobench-storage",
        "protobench-transports",
    }
    assert ids(engine.transitive) == {"reveng-crc-catalogue"}
    assert (
        ids(engine.components)
        == ids(engine.required)
        == {*ids(engine.direct), "protobench-engine", "reveng-crc-catalogue"}
    )
    for name, module in modules.items():
        assert module.component.licence == "MIT"
        assert module.component.text == "MIT.txt"
        assert module.component in module.required
        assert not ids(module.transitive) & ids(module.direct)
        if name != "desktop":
            assert not module.bundled and not module.conditional
            assert not {"pyside6", "python", "numpy", "qt6", "psutil"} & ids(module.components)


def test_optional_extras_include_native_and_transitive_notices() -> None:
    modules = {m.id: m for m in licence_modules(CATALOGUE)}
    transport = modules["transports"]
    assert ids(transport.required) == {"protobench-transports", "protobench-core"}
    extras = {e.name: e for e in transport.extras}
    assert ids(extras["serial"].components) == {"pyserial"}
    assert ids(extras["usb"].components) == {
        "pyusb",
        "libusb",
        "libusb-package",
        "importlib-resources",
    }
    assert ids(extras["hid"].components) == {"hidapi"}
    assert extras["hid"].marker == "sys_platform != 'linux'"
    storage = modules["storage"]
    assert {e.name: ids(e.components) for e in storage.extras} == {
        "yaml": {"pyyaml", "libyaml"},
        "regex": {"regex", "regex-unicode-data"},
    }
    assert not {"pyyaml", "regex", "hidapi"} & ids(storage.required)
    desktop = modules["desktop"]
    assert not desktop.extras
    assert ids(desktop.components) == ids(CATALOGUE)
    assert "hidapi" not in ids(desktop.required)
    assert ids(desktop.conditional[0].components) == {"hidapi"}
    assert {"pyyaml", "regex", "pyserial", "pyside6"} <= ids(desktop.direct)
    assert {"shiboken6", "colorama", "importlib-resources"} <= ids(desktop.transitive)
    assert {"msvc-windows", "system-glib", "qt6", "nuitka-runtime"} <= ids(desktop.bundled)


def test_incomplete_or_unmapped_components_are_refused() -> None:
    for entries in (
        CATALOGUE[1:],
        CATALOGUE[:-1],
        (*CATALOGUE, CATALOGUE[0]),
        (*CATALOGUE, replace(CATALOGUE[0], id="unknown", packages=())),
    ):
        with pytest.raises(LicencesError):
            licence_modules(entries)
