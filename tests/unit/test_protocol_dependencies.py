"""Both protocol parsers must work from the lazy-import boundary."""

from protobench import lazy


def test_protocol_dependencies_are_available_lazily() -> None:
    for name in ("regex", "yaml"):
        assert lazy.load(name).__name__ == name
