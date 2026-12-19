"""Transient session state: the chosen channel kind and one-shot TLS key passwords."""

from __future__ import annotations

from protobench.application.transport.channel_state import ChannelKindBook, TlsPasswordBook
from protobench.domain.devices import ChannelKind


def test_kind_book_defaults_to_serial_and_forgets() -> None:
    book = ChannelKindBook()
    assert book.get("a") is ChannelKind.SERIAL
    book.set("a", ChannelKind.TCP_SERVER)
    assert book.get("a") is ChannelKind.TCP_SERVER
    assert book.get("b") is ChannelKind.SERIAL
    book.forget("a")
    assert book.get("a") is ChannelKind.SERIAL


def test_password_book_is_one_shot_and_never_keeps_empty_values() -> None:
    book = TlsPasswordBook()
    book.set("s", "secret")
    assert book.take("s") == "secret"
    assert book.take("s") is None
    book.set("s", "again")
    book.set("s", None)
    assert book.take("s") is None
    book.set("s", "provided")
    book.clear("s")
    assert book.take("s") is None


def test_password_provider_consumes_exactly_once() -> None:
    book = TlsPasswordBook()
    book.set("s", "secret")
    provider = book.provider("s")
    assert provider() == "secret"
    assert provider() is None
    assert book.provider("other")() is None
