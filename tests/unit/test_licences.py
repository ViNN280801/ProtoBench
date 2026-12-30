"""The shipped licences record and the loader's refusals."""

from __future__ import annotations

import importlib.metadata as metadata
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from protobench.application.i18n.catalogue import Catalogue
from protobench.application.licences import (
    GROUPS,
    Component,
    LicencesError,
    covered_packages,
    load_licences,
    normalise,
)

pytestmark = pytest.mark.unit

_RESOURCES = resources.files("protobench_ui") / "resources"
_ENTRY = (
    'id = "x"\nname = "X"\ngroup = "program"\nversion = "1"\nlicence = "MIT"\n'
    'copyright = "c"\nsource = "s"\nused = "u"\ntext = "MIT.txt"\n'
)
_LICENCE_REF_KEYS = {
    "LicenseRef-Facts": "licences.ref.facts",
    "LicenseRef-ICC-License": "licences.ref.icc_license",
    "LicenseRef-public-domain": "licences.ref.public_domain",
    (
        "LicenseRef-BSD-3-Clause-with-PCRE2-Binary-Like-Packages-Exception AND BSD-2-Clause"
    ): "licences.ref.pcre2_bsd",
    "CC0-1.0 AND LicenseRef-SHA1-Public-Domain": "licences.ref.cc0_sha1_public_domain",
    "LicenseRef-BSD-variant": "licences.ref.bsd_variant",
    "LicenseRef-Microsoft-Distributable-Code": "licences.ref.microsoft_distributable_code",
}
_PRIMARY_RECHECK = (
    "https://reveng.sourceforge.io/crc-catalogue/all.htm",
    "2026-12-10",
    "113/113 entries",
    "0 mismatches",
    "3e719a62f15aa149bea199e815d914f06d94b48d4861233e9197f021f9373f6d",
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


def test_shipped_text_resources_have_lf_line_ends() -> None:
    """A build ships the bytes of its checkout: with ``core.autocrlf`` a Windows checkout
    would turn the resources into CRLF (the licence texts then differ from what the window
    shows and copies). ``.gitattributes`` keeps them LF on every OS."""
    folder = Path(str(_RESOURCES))
    crlf = sorted(
        p.relative_to(folder).as_posix()
        for p in folder.rglob("*")
        if p.is_file() and p.suffix in {".toml", ".txt"} and b"\r\n" in p.read_bytes()
    )
    assert crlf == []


def test_every_licence_ref_has_a_label_in_both_locales(
    catalogues: dict[str, Catalogue],
) -> None:
    licences = sorted({c.licence for c in shipped() if "LicenseRef-" in c.licence})
    assert licences
    assert set(licences) == set(_LICENCE_REF_KEYS)
    for language in ("en", "ru"):
        missing = [
            _LICENCE_REF_KEYS[licence]
            for licence in licences
            if _LICENCE_REF_KEYS[licence] not in catalogues[language].messages
        ]
        assert not missing, (language, missing)


def test_the_crc_catalogue_data_has_a_provenance_record() -> None:
    record = {c.id: c for c in shipped()}["reveng-crc-catalogue"]
    assert record.group == "program"
    assert record.licence == "LicenseRef-Facts"
    assert "madler/crcany/blob/20aa3c3" in record.source
    assert "akhilles/crc-catalog/blob/6838390" in record.source
    text = (_RESOURCES / "licences" / record.text).read_text(encoding="utf-8")
    assert "Greg Cook" in text and "113 entries" in text
    for value in _PRIMARY_RECHECK:
        assert value in record.source
        assert value in text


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
