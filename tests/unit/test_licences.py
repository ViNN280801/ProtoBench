"""The shipped licences record and the loader's refusals."""

from __future__ import annotations

import importlib.metadata as metadata
from collections.abc import Iterator
from importlib import resources

import pytest
from packaging.requirements import Requirement

from protobench.application.licences import (
    GROUPS,
    Component,
    LicencesError,
    covered_packages,
    load_licences,
    normalise,
)

pytestmark = pytest.mark.unit

_RESOURCES = resources.files("protobench") / "resources"
_ENTRY = (
    'id = "x"\nname = "X"\ngroup = "program"\nversion = "1"\nlicence = "MIT"\n'
    'copyright = "c"\nsource = "s"\nused = "u"\ntext = "MIT.txt"\n'
)


def shipped() -> tuple[Component, ...]:
    """The record as it is shipped."""
    return load_licences((_RESOURCES / "licences.toml").read_bytes())


def runtime_distributions(name: str, seen: set[str] | None = None) -> Iterator[str]:
    """Normalised names of the runtime dependencies of ``name``, recursively."""
    seen = set() if seen is None else seen
    for line in metadata.requires(name) or []:
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        key = normalise(req.name)
        if key in seen:
            continue
        seen.add(key)
        yield key
        try:
            yield from runtime_distributions(req.name, seen)
        except metadata.PackageNotFoundError:
            continue


def test_shipped_record_is_consistent() -> None:
    components = shipped()
    assert components
    ids = [c.id for c in components]
    assert len(ids) == len(set(ids))
    for c in components:
        assert c.group in GROUPS
        for text in (c.text, *c.extra_texts):
            assert (_RESOURCES / "licences" / text).read_text(encoding="utf-8").strip()


def test_every_runtime_distribution_has_a_record() -> None:
    covered = covered_packages(shipped())
    wanted = {"protobench", *runtime_distributions("protobench")}
    assert wanted <= covered, sorted(wanted - covered)


@pytest.mark.parametrize(
    "data",
    [
        b"component = 1\n",
        b"x = 1\n",
        b"[[component]]\n" + _ENTRY.replace('name = "X"\n', "").encode(),
        b"[[component]]\n" + _ENTRY.replace("program", "nowhere").encode(),
        b"[[component]]\n" + _ENTRY.encode() + b"[[component]]\n" + _ENTRY.encode(),
        b"[[component]\nid = ",
        b"\xff\xfe",
    ],
    ids=[
        "not-a-list",
        "absent",
        "missing-field",
        "unknown-group",
        "duplicate-id",
        "bad-toml",
        "bad-utf8",
    ],
)
def test_loader_refuses(data: bytes) -> None:
    with pytest.raises(LicencesError):
        load_licences(data)


def test_loader_accepts_one_entry() -> None:
    (c,) = load_licences(b"[[component]]\n" + _ENTRY.encode() + b'packages = ["Some_Pkg"]\n')
    assert c.packages == ("some_pkg",)
    assert covered_packages((c,)) == {"some-pkg"}


def test_files_patterns_are_parsed_and_checked() -> None:
    from protobench.application.licences import LicencesError, load_licences

    base = (
        '[[component]]\nid = "x"\nname = "X"\ngroup = "system"\nversion = "1"\n'
        'licence = "MIT"\ncopyright = "c"\nsource = "s"\nused = "u"\ntext = "MIT.txt"\n'
    )
    (component,) = load_licences((base + 'files = ["_internal/libx.so*"]\n').encode())
    assert component.files == ("_internal/libx.so*",)
    assert load_licences(base.encode())[0].files == ()
    for bad in ('files = "x"\n', "files = [1]\n", 'files = [""]\n'):
        with pytest.raises(LicencesError):
            load_licences((base + bad).encode())


def test_extra_texts_are_parsed_and_optional() -> None:
    (component,) = load_licences(
        b"[[component]]\n" + _ENTRY.encode() + b'extra_texts = ["GPL-3.0.txt"]\n'
    )
    assert component.extra_texts == ("GPL-3.0.txt",)
    assert load_licences(b"[[component]]\n" + _ENTRY.encode())[0].extra_texts == ()


@pytest.mark.parametrize(
    "value",
    ['extra_texts = "GPL-3.0.txt"\n', "extra_texts = [1]\n", 'extra_texts = [""]\n'],
)
def test_loader_refuses_malformed_extra_texts(value: str) -> None:
    with pytest.raises(LicencesError):
        load_licences(b"[[component]]\n" + _ENTRY.encode() + value.encode())
