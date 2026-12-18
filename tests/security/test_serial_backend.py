"""Attacker-controlled endpoint text and backend progress failures stay bounded and explicit."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from protobench.domain.serial import SerialSettings
from protobench.infrastructure.transports.serial.backend import CapabilityError, PySerialBackend


@pytest.mark.parametrize(
    "url",
    [
        "python://local/invalid",
        "http://192.0.2.1/",
        "file:///tmp/payload",
        "loop://@Variant",
    ],
)
def test_unapproved_url_schemes_never_reach_pyserial_plugin_imports(url: str) -> None:
    called = False

    def load() -> Any:
        nonlocal called
        called = True
        raise AssertionError("the module loader must not run")

    backend = PySerialBackend(replace(SerialSettings(), port=url), load, platform="win32")
    with pytest.raises(CapabilityError) as found:
        backend.open()
    assert found.value.message_key == "serial.error.unsupported_url"
    assert not called
