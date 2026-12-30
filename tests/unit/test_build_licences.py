"""Build tooling and the licences record: pinned and verified downloads of the packing tools,
the per-distribution check of a macOS ``.app``, the GPL text next to the LGPL texts and the
records of what is compiled into the runtime and the Qt libraries."""

from __future__ import annotations

import hashlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from dataclasses import replace
from fnmatch import fnmatchcase
from importlib import resources
from pathlib import Path

import pytest
from support import needs_symlinks

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from buildtools import licences_check, package, windows_inventory  # noqa: E402
from protobench.application.licences import Component, load_licences  # noqa: E402

pytestmark = pytest.mark.unit

_RESOURCES = resources.files("protobench_ui") / "resources"
_PAYLOAD = b"\x7fELF payload of a packing tool"
_GOOD = hashlib.sha256(_PAYLOAD).hexdigest()


def shipped() -> tuple[Component, ...]:
    """The record as it is shipped."""
    return load_licences((_RESOURCES / "licences.toml").read_bytes())


def test_nuitka_runtime_texts_match_the_pinned_builder() -> None:
    from importlib import metadata

    runtime = next(c for c in shipped() if c.id == "nuitka-runtime")
    dist = metadata.distribution("nuitka")
    assert runtime.version == dist.version
    for name in (runtime.text, *runtime.extra_texts):
        original = dist.read_text("licenses/" + name.removeprefix("nuitka-"))
        assert original and (_RESOURCES / "licences" / name).read_text("utf-8") == original


class FakeResponse:
    """What ``urllib.request.urlopen`` returns, as a context manager."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.data


def serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, data: bytes | None) -> list[str]:
    """Route ``package._download`` to ``tmp_path``; ``data`` is the body every URL serves
    (``None``: a download is a failure). Returns the list of requested URLs."""
    requested: list[str] = []

    def urlopen(url: str, timeout: float = 0) -> FakeResponse:
        requested.append(url)
        assert data is not None, "no download expected"
        return FakeResponse(data)

    monkeypatch.setattr(package, "TOOLS", tmp_path / "tools")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requested


# ----- F11: the packing tools are pinned and checked ---------------------------------------
def test_download_refuses_a_wrong_hash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    serve(monkeypatch, tmp_path, b"something else")
    target = tmp_path / "tools" / "tool"
    with pytest.raises(RuntimeError, match="SHA-256"):
        package._download("https://example.invalid/tool", target, _GOOD)  # pyright: ignore[reportPrivateUsage]
    assert not target.exists()
    assert not target.with_name("tool.part").exists()


def test_download_accepts_the_right_hash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    requested = serve(monkeypatch, tmp_path, _PAYLOAD)
    target = tmp_path / "tools" / "tool"
    done = package._download("https://example.invalid/tool", target, _GOOD)  # pyright: ignore[reportPrivateUsage]
    assert done == target
    assert target.read_bytes() == _PAYLOAD
    # Windows has no execute bit; the downloaded tools run on Linux only.
    assert sys.platform == "win32" or target.stat().st_mode & 0o100
    assert not target.with_name("tool.part").exists()
    assert requested == ["https://example.invalid/tool"]


def test_download_keeps_a_cached_file_with_the_right_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    serve(monkeypatch, tmp_path, None)
    target = tmp_path / "tools" / "tool"
    target.parent.mkdir()
    target.write_bytes(_PAYLOAD)
    package._download("https://example.invalid/tool", target, _GOOD)  # pyright: ignore[reportPrivateUsage]
    assert target.read_bytes() == _PAYLOAD


def test_download_replaces_a_cached_file_with_the_wrong_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stale cache (the file of the old, unpinned URL) is fetched again from the pin."""
    requested = serve(monkeypatch, tmp_path, _PAYLOAD)
    target = tmp_path / "tools" / "tool"
    target.parent.mkdir()
    target.write_bytes(b"the old continuous build")
    package._download("https://example.invalid/tool", target, _GOOD)  # pyright: ignore[reportPrivateUsage]
    assert target.read_bytes() == _PAYLOAD
    assert requested == ["https://example.invalid/tool"]


def test_download_refuses_a_wrong_replacement_of_a_stale_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    serve(monkeypatch, tmp_path, b"tampered")
    target = tmp_path / "tools" / "tool"
    target.parent.mkdir()
    target.write_bytes(b"the old continuous build")
    with pytest.raises(RuntimeError, match="SHA-256"):
        package._download("https://example.invalid/tool", target, _GOOD)  # pyright: ignore[reportPrivateUsage]
    assert not target.exists()
    assert not target.with_name("tool.part").exists()


@pytest.mark.parametrize("pinned", [package.APPIMAGETOOL_URL, package.RUNTIME_URL])
def test_pinned_urls_are_versioned(pinned: str) -> None:
    assert "continuous" not in pinned
    assert re.search(r"/releases/download/[0-9][0-9.]*/", pinned)
    assert "{arch}" in pinned


@pytest.mark.parametrize("hashes", [package.APPIMAGETOOL_SHA256, package.RUNTIME_SHA256])
def test_pinned_hashes_are_sha256_per_architecture(hashes: dict[str, str]) -> None:
    assert set(hashes) == {"x86_64", "aarch64"}
    for digest in hashes.values():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_tools_are_fetched_from_the_pin(
    arch: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """appimagetool is not on PATH: the pinned URL and hash of the architecture are used."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(platform, "machine", lambda: arch)
    seen: list[tuple[str, str]] = []

    def download(url: str, target: Path, sha256: str) -> Path:
        seen.append((url, sha256))
        return target

    monkeypatch.setattr(package, "_download", download)
    monkeypatch.setattr(package, "TOOLS", tmp_path)
    package.appimagetool()
    package.appimage_runtime()
    assert seen == [
        (package.APPIMAGETOOL_URL.format(arch=arch), package.APPIMAGETOOL_SHA256[arch]),
        (package.RUNTIME_URL.format(arch=arch), package.RUNTIME_SHA256[arch]),
    ]


def test_other_architectures_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, Path("/nonexistent"), None)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(platform, "machine", lambda: "riscv64")
    with pytest.raises(RuntimeError, match="riscv64"):
        package.appimagetool()
    with pytest.raises(RuntimeError, match="riscv64"):
        package.appimage_runtime()


def test_appimagetool_on_path_is_used_when_it_is_the_pinned_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = tmp_path / "appimagetool"
    tool.write_bytes(_PAYLOAD)
    monkeypatch.setattr(shutil, "which", lambda _name: str(tool))
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(package, "APPIMAGETOOL_SHA256", {"x86_64": _GOOD, "aarch64": "0" * 64})

    def no_download(url: str, target: Path, sha256: str) -> Path:
        raise AssertionError("the tool on PATH is the pinned one")

    monkeypatch.setattr(package, "_download", no_download)
    assert package.appimagetool() == tool


def test_appimagetool_on_path_with_another_hash_is_not_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tool = tmp_path / "appimagetool"
    tool.write_bytes(b"another build of appimagetool")
    monkeypatch.setattr(shutil, "which", lambda _name: str(tool))
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(package, "APPIMAGETOOL_SHA256", {"x86_64": _GOOD, "aarch64": "0" * 64})
    monkeypatch.setattr(package, "TOOLS", tmp_path / "tools")
    seen: list[tuple[str, str]] = []

    def download(url: str, target: Path, sha256: str) -> Path:
        seen.append((url, sha256))
        return target

    monkeypatch.setattr(package, "_download", download)
    assert package.appimagetool() == tmp_path / "tools" / "appimagetool-x86_64.AppImage"
    assert seen == [(package.APPIMAGETOOL_URL.format(arch="x86_64"), _GOOD)]
    assert "not the pinned appimagetool" in capsys.readouterr().out


def test_licence_record_of_the_appimage_runtime() -> None:
    (runtime,) = (c for c in shipped() if c.id == "appimage-runtime")
    assert runtime.group == "build"
    assert runtime.files == ()
    assert runtime.version in package.RUNTIME_URL
    text = (_RESOURCES / "licences" / runtime.text).read_text(encoding="utf-8")
    for part in ("squashfuse", "libfuse", "zstd", "zlib", "musl", "mimalloc"):
        assert part in runtime.used
        assert part.lower() in text.lower()
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in text
    # libfuse 3.15.0 is LGPL-2.1 only and modified; its source is offered in writing
    assert "LGPL-2.1-only" in runtime.licence and "or-later" not in runtime.licence
    assert "libfuse 3.15.0 modified by patches/libfuse/mount.c.diff" in runtime.used
    assert runtime.source == f"https://github.com/AppImage/type2-runtime/tree/{runtime.version}"
    assert "LGPL-2.1-only" in text and "LGPL-2.1-or-later" not in text
    # the offer is ours, not the LGPL text that also speaks of a written offer
    offer = text.split("Source of the LGPL-2.1 library (libfuse 3.15.0)")[1].split("=====")[0]
    assert "written offer" in offer.lower()
    name = f"ProtoBench-<version>-appimage-runtime-{package.RUNTIME_VERSION}-sources.tar.xz"
    assert name in offer
    assert package.RUNTIME_COMMIT in offer and runtime.source in offer
    assert "https://github.com/ViNN280801/ProtoBench/releases/tag/v<version>" in offer
    assert "valid for at least three years from the release date" in offer
    assert "no more than the cost of distribution" in offer
    assert "/ProtoBench/issues" in offer


def test_licence_text_of_libjpeg_turbo_explains_the_version_string() -> None:
    (jpeg,) = (c for c in shipped() if c.id == "qt-libjpeg-turbo")
    assert jpeg.version == "3.1.2"
    text = (_RESOURCES / "licences" / jpeg.text).read_text(encoding="utf-8")
    assert "libjpeg-turbo version 3.0.3" in text and "jconfigint.h" in text
    assert "libjpeg-turbo 3.1.2 (qtbase v6.9.3, src/3rdparty/libjpeg)" in text


# ----- the source bundle of the runtime (LGPL libfuse) ----------------------------------------
_FUSE = b"fuse tarball"
_SQUASHFUSE = b"squashfuse tarball"


def test_runtime_sources_are_pinned() -> None:
    assert package.RUNTIME_COMMIT == "dd6cebedcbddde9c82f89b011e8e1d40b6e43868"
    assert package.LIBFUSE_URL == (
        "https://github.com/libfuse/libfuse/releases/download/fuse-3.15.0/fuse-3.15.0.tar.xz"
    )
    assert package.LIBFUSE_SHA256 == (
        "70589cfd5e1cff7ccd6ac91c86c01be340b227285c5e200baa284e401eea2ca0"
    )
    assert package.SQUASHFUSE_URL == "https://github.com/vasi/squashfuse/archive/0.5.2.tar.gz"
    assert package.SQUASHFUSE_SHA256 == (
        "db0238c5981dabbd80ee09ae15387f390091668ca060a7bc38047912491443d3"
    )
    assert package.RUNTIME_GIT_URL == "https://github.com/AppImage/type2-runtime.git"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


class SourceWorld:
    """A local stand-in for GitHub: a git repository with the tag of the runtime and the two
    archives served by a replaced ``urlopen``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = tmp_path / "upstream"
        (self.repo / "patches" / "libfuse").mkdir(parents=True)
        (self.repo / "runtime.c").write_text("int main(void) { return 0; }\n", "utf-8")
        (self.repo / "patches" / "libfuse" / "mount.c.diff").write_text("--- a\n+++ b\n", "utf-8")
        git(self.repo, "init", "--quiet")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "--quiet", "-m", "runtime")
        git(self.repo, "tag", package.RUNTIME_VERSION)
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.served = {package.LIBFUSE_URL: _FUSE, package.SQUASHFUSE_URL: _SQUASHFUSE}
        self.requested: list[str] = []
        monkeypatch.setattr(package, "TOOLS", tmp_path / "tools")
        monkeypatch.setattr(package, "RELEASE", tmp_path / "release")
        monkeypatch.setattr(package, "RUNTIME_GIT_URL", self.repo.as_uri())
        monkeypatch.setattr(package, "RUNTIME_COMMIT", self.commit)
        monkeypatch.setattr(package, "LIBFUSE_SHA256", hashlib.sha256(_FUSE).hexdigest())
        monkeypatch.setattr(package, "SQUASHFUSE_SHA256", hashlib.sha256(_SQUASHFUSE).hexdigest())
        monkeypatch.setattr(urllib.request, "urlopen", self.urlopen)

    def urlopen(self, url: str, timeout: float = 0) -> FakeResponse:
        self.requested.append(url)
        return FakeResponse(self.served[url])


TARGET = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64")


def test_runtime_sources_bundle_has_the_sources_the_readme_and_the_pinned_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = SourceWorld(tmp_path, monkeypatch)
    bundle = package.runtime_sources(TARGET)
    base = "ProtoBench-1.2.3.4-appimage-runtime-20251108-sources"
    assert bundle == tmp_path / "release" / f"{base}.tar.xz"
    assert world.requested == [package.LIBFUSE_URL, package.SQUASHFUSE_URL]
    with tarfile.open(bundle) as tar:
        names = sorted(tar.getnames())
        assert names == sorted(
            f"{base}/{n}"
            for n in (
                "README",
                "type2-runtime-20251108.tar.gz",
                "fuse-3.15.0.tar.xz",
                "squashfuse-0.5.2.tar.gz",
            )
        )
        member = tar.extractfile(f"{base}/fuse-3.15.0.tar.xz")
        assert member is not None and member.read() == _FUSE
        member = tar.extractfile(f"{base}/squashfuse-0.5.2.tar.gz")
        assert member is not None and member.read() == _SQUASHFUSE
        member = tar.extractfile(f"{base}/README")
        assert member is not None
        readme = member.read().decode("ascii")
        inner = tar.extractfile(f"{base}/type2-runtime-20251108.tar.gz")
        assert inner is not None
        with tarfile.open(fileobj=inner) as runtime:
            assert sorted(runtime.getnames()) == [
                "type2-runtime-20251108",
                "type2-runtime-20251108/patches",
                "type2-runtime-20251108/patches/libfuse",
                "type2-runtime-20251108/patches/libfuse/mount.c.diff",
                "type2-runtime-20251108/runtime.c",
            ]
    for text in (
        "ARCH=x86_64 scripts/docker/build-with-docker.sh",
        "appimagetool --runtime-file <your runtime>",
        "--appimage-extract",
        package.RUNTIME_COMMIT,
        package.LIBFUSE_SHA256,
        package.SQUASHFUSE_SHA256,
    ):
        assert text in readme, text
    assert not (tmp_path / "tools" / "type2-runtime-20251108.tar.gz").exists()  # temporary


def test_runtime_sources_name_is_the_one_the_licence_text_offers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    SourceWorld(tmp_path, monkeypatch)
    (runtime,) = (c for c in shipped() if c.id == "appimage-runtime")
    text = (_RESOURCES / "licences" / runtime.text).read_text(encoding="utf-8")
    offered = f"{package.NAME}-<version>-appimage-runtime-{runtime.version}-sources.tar.xz"
    assert offered in text
    assert package.runtime_sources(TARGET).name == offered.replace("<version>", TARGET.version)


def test_runtime_sources_refuse_a_download_with_the_wrong_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = SourceWorld(tmp_path, monkeypatch)
    world.served[package.LIBFUSE_URL] = b"a tarball somebody changed"
    with pytest.raises(RuntimeError, match="SHA-256"):
        package.runtime_sources(TARGET)
    assert not list((tmp_path / "release").glob("*sources*"))
    world.served[package.LIBFUSE_URL] = _FUSE
    world.served[package.SQUASHFUSE_URL] = b"another one"
    with pytest.raises(RuntimeError, match="SHA-256"):
        package.runtime_sources(TARGET)
    assert not list((tmp_path / "release").glob("*sources*"))


def test_runtime_sources_refuse_a_tag_that_points_to_another_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    SourceWorld(tmp_path, monkeypatch)
    monkeypatch.setattr(package, "RUNTIME_COMMIT", "0123456789abcdef0123456789abcdef01234567")
    with pytest.raises(RuntimeError, match="not the pinned"):
        package.runtime_sources(TARGET)
    assert not list((tmp_path / "release").glob("*sources*"))


def test_runtime_sources_use_the_cache_of_the_tools_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The second bundle needs neither the network nor the runtime's repository."""
    world = SourceWorld(tmp_path, monkeypatch)
    first = package.runtime_sources(TARGET).read_bytes()
    monkeypatch.setattr(package, "RUNTIME_GIT_URL", (tmp_path / "gone").as_uri())
    world.served.clear()  # a download would fail
    assert package.runtime_sources(TARGET).read_bytes() == first


# ----- M22: the per-distribution check finds the files of a macOS .app ---------------------
def macos_release(release: Path) -> Path:
    """A synthetic PyInstaller 6.22 onedir ``.app``: code in ``Contents/Frameworks``, data in
    ``Contents/Resources``, each cross-linked into the other (dist-info directories are real in
    Resources and links in Frameworks)."""
    folder = release / "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-macos-arm64"
    contents = folder / "ProtoBench.app" / "Contents"
    for sub in ("MacOS", "Frameworks/ghostpkg", "Resources/ghostpkg-1.0.dist-info"):
        (contents / sub).mkdir(parents=True)
    (contents / "Resources" / "ghostpkg-1.0.dist-info" / "METADATA").write_text("Name: ghostpkg\n")
    (contents / "Frameworks" / "ghostpkg" / "__init__.py").write_text("")
    (contents / "Frameworks" / "ghostpkg-1.0.dist-info").symlink_to(
        "../Resources/ghostpkg-1.0.dist-info", target_is_directory=True
    )
    (contents / "MacOS" / "ProtoBench").write_text("")
    return folder


@needs_symlinks
def test_builds_include_the_frameworks_folder_of_an_app(tmp_path: Path) -> None:
    release = tmp_path / "release"
    app = macos_release(release)
    for name in ("linux-x86_64", "windows-x86_64"):
        (release / f"ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-{name}" / "_internal").mkdir(
            parents=True
        )
    (release / "ProtoBench-0.1.0.0.AppImage").write_text("")
    found = licences_check.find_builds(release)
    assert [
        (folder.name, internal.relative_to(folder).as_posix()) for folder, internal in found
    ] == [
        ("ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-linux-x86_64", "_internal"),
        (app.name, "ProtoBench.app/Contents/Frameworks"),
        ("ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-windows-x86_64", "_internal"),
    ]
    assert licences_check.find_builds(tmp_path / "missing") == []


@needs_symlinks
def test_check_of_a_macos_build_reports_distributions_without_a_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = macos_release(tmp_path / "release")
    monkeypatch.setattr(licences_check, "RELEASE_DIR", tmp_path / "release")
    assert licences_check.main() == 1
    out = capsys.readouterr().out
    assert f"build {app.name}: " in out
    assert "package ghostpkg has no licences record" in out


# ----- M23: the GPL text next to the LGPL text, third-party code of Qt ---------------------
def test_gpl_text_ships_with_every_lgpl_3_text() -> None:
    """LGPL-3.0 section 4: the GNU GPL text must accompany the combined work."""
    folder = _RESOURCES / "licences"
    lgpl = [c for c in shipped() if "LGPL-3.0" in c.licence]
    assert lgpl
    gpl = folder / "GPL-3.0.txt"
    assert gpl.is_file()
    assert "GNU GENERAL PUBLIC LICENSE" in gpl.read_text(encoding="utf-8")
    assert "Version 3, 29 June 2007" in gpl.read_text(encoding="utf-8")
    for component in lgpl:
        assert (folder / component.text).is_file()
        assert "GPL-3.0.txt" in component.extra_texts


def licence_resources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    resources = tmp_path / "resources"
    folder = resources / "licences"
    folder.mkdir(parents=True)
    monkeypatch.setattr(licences_check, "RESOURCES", resources)
    return folder


_HOSTILE_TEXT_NAMES = [
    "../outside.txt",
    "nested/../../outside.txt",
    "/outside.txt",
    "C:/outside.txt",
    "C:\\outside.txt",
    "//server/share/outside.txt",
    "\\\\server\\share\\outside.txt",
    "..\\outside.txt",
    "MIT.txt:stream",
]


@pytest.mark.parametrize("name", _HOSTILE_TEXT_NAMES)
def test_check_refuses_an_unsafe_primary_text(
    name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder.parent / "outside.txt").write_text("outside", encoding="utf-8")
    component = replace(shipped()[0], text=name, extra_texts=())

    assert licences_check.check((component,), set()) == [
        f"protobench: licence text {name} is unsafe"
    ]


def test_check_refuses_an_absolute_primary_text_even_inside_the_licence_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    text = folder / "MIT.txt"
    text.write_text("MIT", encoding="utf-8")
    component = replace(shipped()[0], text=str(text), extra_texts=())

    problems = licences_check.check((component,), set())

    assert problems[0] == f"protobench: licence text {text} is unsafe"
    assert f"protobench: licence text {text} missing" not in problems


@needs_symlinks
def test_check_refuses_a_primary_text_symlink_that_leaves_the_licence_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    outside = folder.parent / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (folder / "MIT.txt").symlink_to(outside)
    component = replace(shipped()[0], extra_texts=())

    problems = licences_check.check((component,), set())

    assert problems[0] == "protobench: licence text MIT.txt is unsafe"
    assert "protobench: licence text MIT.txt missing" not in problems


def test_check_accepts_and_normalizes_a_safe_nested_primary_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "nested").mkdir()
    (folder / "nested" / "MIT.txt").write_text("MIT", encoding="utf-8")
    component = replace(shipped()[0], text="nested/./MIT.txt", extra_texts=())

    assert licences_check.check((component,), set()) == []


def test_check_accepts_an_existing_extra_text_inside_the_licence_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "MIT.txt").write_text("MIT", encoding="utf-8")
    (folder / "nested").mkdir()
    (folder / "nested" / "GPL-3.0.txt").write_text("GPL", encoding="utf-8")
    component = replace(shipped()[0], extra_texts=("nested/GPL-3.0.txt",))

    assert licences_check.check((component,), set()) == []


def test_check_reports_a_missing_extra_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "MIT.txt").write_text("MIT", encoding="utf-8")
    component = replace(shipped()[0], extra_texts=("GPL-3.0.txt",))

    assert licences_check.check((component,), set()) == [
        "protobench: extra licence text GPL-3.0.txt missing"
    ]


@pytest.mark.parametrize("name", _HOSTILE_TEXT_NAMES)
def test_check_refuses_an_extra_text_outside_the_licence_root(
    name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "MIT.txt").write_text("MIT", encoding="utf-8")
    component = replace(shipped()[0], extra_texts=(name,))

    assert licences_check.check((component,), set()) == [
        f"protobench: extra licence text {name} is unsafe"
    ]


def test_check_refuses_extra_text_resolution_that_leaves_the_licence_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "MIT.txt").write_text("MIT", encoding="utf-8")
    candidate = folder / "GPL-3.0.txt"
    outside = tmp_path / "outside.txt"
    original_resolve = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path == candidate:
            return outside
        return original_resolve(path, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    component = replace(shipped()[0], extra_texts=("GPL-3.0.txt",))

    assert licences_check.check((component,), set()) == [
        "protobench: extra licence text GPL-3.0.txt is unsafe"
    ]


def test_check_reports_a_licence_text_without_a_component_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "MIT.txt").write_text("MIT", encoding="utf-8")
    (folder / "GPL-3.0.txt").write_text("GPL", encoding="utf-8")

    assert licences_check.check((shipped()[0],), set()) == [
        "licence text GPL-3.0.txt has no licences record"
    ]


def test_check_requires_the_gpl_text_on_lgpl_3_records(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = licence_resources(monkeypatch, tmp_path)
    (folder / "LGPL-3.0.txt").write_text("LGPL", encoding="utf-8")
    component = replace(shipped()[0], licence="LGPL-3.0-only", text="LGPL-3.0.txt")

    assert licences_check.check((component,), set()) == [
        "protobench: LGPL-3.0 component must declare extra text GPL-3.0.txt"
    ]


QT_THIRD_PARTY = (
    "qt-pcre2", "qt-double-conversion", "qt-tinycbor", "qt-sha3", "qt-blake2", "qt-rfc6234",
    "qt-hash-code", "qt-easing", "qt-forkfd", "qt-unicode-data", "qt-public-suffix-list",
    "qt-harfbuzz", "qt-libpng", "qt-md4c", "qt-emoji-segmenter", "qt-grayraster",
    "qt-smooth-scaling", "qt-xserver-helper", "qt-aglfn", "qt-srgb-icc",
    "qt-vulkan-memory-allocator", "qt-xcb-xinput", "qt-xsvg", "qt-libjpeg-turbo",
    "qt-libtiff", "qt-libwebp", "qt-wayland-protocols", "qt-wayland-text-input-v2",
    "qt-wayland-appmenu",
)  # fmt: skip
"""Third-party code compiled into the Qt libraries and plugins (checked in the Linux build)."""


def test_qt_third_party_records_exist_and_ride_on_the_qt6_record() -> None:
    by_id = {c.id: c for c in shipped()}
    assert set(QT_THIRD_PARTY) <= set(by_id)
    for rid in QT_THIRD_PARTY:
        c = by_id[rid]
        assert c.group == "qt"
        assert c.packages == ()
        assert c.files == ()  # inside the libQt6* files the "qt6" record covers
        assert (
            c.version and c.licence and c.copyright and c.source.startswith(("http://", "https://"))
        )
        text = (_RESOURCES / "licences" / c.text).read_text(encoding="utf-8")
        assert c.version in text and c.licence in text
        assert len(text) > 800
    assert by_id["qt6"].files
    assert by_id["qt-libpng"].version == "1.6.50"
    assert by_id["qt-harfbuzz"].version == "11.5.0"
    assert by_id["qt-pcre2"].version == "10.46"


def test_every_licence_text_is_used_by_a_record() -> None:
    used = {text for c in shipped() for text in (c.text, *c.extra_texts)}
    folder = Path(str(_RESOURCES / "licences"))
    assert {p.name for p in folder.glob("*.txt")} - used == set()


WINDOWS_FILE_RECORDS = {
    "ProtoBench.exe": "pyinstaller-bootloader",
    "_internal/numpy/random/mtrand.cp312-win_amd64.pyd": "numpy",
    "_internal/base_library.zip": "python-windows",
    "_internal/python312.dll": "python-windows",
    "_internal/_ssl.pyd": "python-windows",
    "_internal/select.pyd": "python-windows",
    "_internal/PySide6/msvcp140.dll": "msvc-windows",
    "_internal/PySide6/msvcp140_1.dll": "msvc-windows",
    "_internal/PySide6/msvcp140_2.dll": "msvc-windows",
    "_internal/PySide6/vcruntime140.dll": "msvc-windows",
    "_internal/PySide6/vcruntime140_1.dll": "msvc-windows",
    "_internal/libcrypto-3.dll": "system-openssl",
    "_internal/libusb_package/libusb-1.0.dll": "libusb",
    "_internal/hid.cp312-win_amd64.pyd": "hidapi",
    "_internal/PySide6/QtCore.pyd": "pyside6",
    "_internal/PySide6/QtTest.pyd": "pyside6",
    "_internal/PySide6/Qt6Test.dll": "qt6",
    "_internal/PySide6/plugins/generic/qtuiotouchplugin.dll": "qt6",
    "_internal/PySide6/plugins/platforms/qdirect2d.dll": "qt6",
    "_internal/PySide6/pyside6.abi3.dll": "pyside6",
    "_internal/shiboken6/Shiboken.pyd": "shiboken6",
    "_internal/PySide6/Qt6Core.dll": "qt6",
    "_internal/PySide6/plugins/platforms/qwindows.dll": "qt6",
    "_internal/PySide6/translations/qtbase_ru.qm": "qt6",
}


def test_numpy_windows_extensions_and_openblas_require_their_own_records(tmp_path: Path) -> None:
    folder = tmp_path / "ProtoBench-windows-x86_64"
    records = shipped()
    modules = (
        "_multiarray_tests",
        "_operand_flag_tests",
        "_rational_tests",
        "_struct_ufunc_tests",
        "_umath_tests",
    )
    extensions = [
        f"_internal/numpy/_core/{module}.cp{abi}-win_amd64.pyd"
        for module in modules
        for abi in ("312", "313")
    ]
    binary = "_internal/numpy.libs/libscipy_openblas64_-4e39871015dc1470c682dc512497ee22.dll"
    for relative in [*extensions, binary]:
        file = folder / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    assert licences_check.uncovered_files(folder, records) == []
    assert licences_check.uncovered_files(
        folder, (c for c in records if c.id != "numpy")
    ) == sorted(extensions)
    assert licences_check.uncovered_files(
        folder, (c for c in records if c.id != "numpy-openblas-windows")
    ) == [binary]
    (blas,) = (c for c in records if c.id == "numpy-openblas-windows")
    assert blas.version == "0.3.34.237.2"
    text = (_RESOURCES / "licences" / blas.text).read_text(encoding="utf-8")
    assert text.count(r"Files: numpy.libs\libscipy_openblas*.dll") == 3
    for part in ("OpenBLAS", "LAPACK", "GCC runtime library"):
        assert f"Name: {part}" in text


def test_windows_file_patterns_identify_the_component() -> None:
    records = licences_check.FileRecords(shipped(), windows=True)
    for relative, expected in WINDOWS_FILE_RECORDS.items():
        assert {component.id for component in records.match(relative)} == {expected}, relative


def test_windows_build_checks_file_records_and_distributions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check a Windows folder on any host, including case variations in DLL names."""
    name = "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-windows-x86_64"
    folder = tmp_path / name
    # This fixture checks paths only. Real DLL contents have a separate inventory test.
    monkeypatch.setattr(windows_inventory, "check_pyinstaller", lambda *_: [])
    for relative in (*WINDOWS_FILE_RECORDS, "_internal/LIBSSL-3.DLL"):
        file = folder / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    monkeypatch.setattr(licences_check, "RELEASE_DIR", tmp_path)

    assert licences_check.main() == 0
    out = capsys.readouterr().out
    assert f"build {name}: every file has a record" in out
    assert re.search(rf"build {re.escape(name)}: [0-9]+ distributions", out)
    assert "skipped" not in out


def test_windows_build_reports_every_unknown_file_and_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    name = "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-windows-aarch64-extended"
    folder = tmp_path / name
    unknown = (
        "extra.exe",
        "_internal/foreign.dll",
        "_internal/_foreign.pyd",
        "_internal/libpython3unknown.dll",
        "_internal/PySide6/Qt6Unknown.dll",
        "_internal/PySide6/plugins/platforms/qforeign.dll",
        "_internal/numpy.libs/foreign.dll",
        "_internal/numpy.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86009.dll",
        "_internal/numpy.libs/libscipy_openblas64_-unverified.dll",
        "_internal/numpy.libs/extra/libscipy_openblas64_-4e39871015dc1470c682dc512497ee22.dll",
        "_internal/shiboken6/vcruntime140_2.dll",
        "_internal/PySide6/msvcp140_3.dll",
        "_internal/PySide6/opengl32sw.dll",
        "_internal/numpy/random/mtrand.cp312-win_amm64.pyd",
        "_internal/numpy/random/subdir/mtrand.cp312-win_amd64.pyd",
        "_internal/regex/_regex.cp312-win_ard64.pyd",
        "_internal/vendor/hid.cp312-win_amd64.pyd",
        "_internal/ghostpkg-1.0.dist-info/METADATA",
    )
    for relative in unknown:
        file = folder / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    monkeypatch.setattr(licences_check, "RELEASE_DIR", tmp_path)

    assert licences_check.main() == 1
    out = capsys.readouterr().out
    for relative in unknown:
        assert f"{name}: no record for {relative}" in out
    assert "package ghostpkg has no licences record" in out
    assert "every file has a record" not in out
    assert "skipped" not in out


def test_packaging_tools_never_enter_the_build() -> None:
    """setuptools is a build tool: a Windows analysis pulled it in without any importer, and
    it then had no licences record."""
    assert {"setuptools", "_distutils_hack", "pkg_resources", "distutils"} <= set(package.EXCLUDES)


UBUNTU_STDLIB_MODULES = (
    "_bz2",
    "_codecs_cn",
    "_codecs_hk",
    "_codecs_iso2022",
    "_codecs_jp",
    "_codecs_kr",
    "_codecs_tw",
    "_contextvars",
    "_ctypes",
    "_decimal",
    "_hashlib",
    "_json",
    "_lzma",
    "_multibytecodec",
    "resource",
    "termios",
    "xxsubtype",
)
UBUNTU_FILE_RECORDS = {
    "_internal/libbz2.so.1.0": "system-bzip2",
    "_internal/libcrypto.so.3": "system-openssl",
    "_internal/liblzma.so.5": "system-liblzma",
    "_internal/libpcre2-8.so.0": "system-pcre2",
    **{
        f"_internal/python3.12/lib-dynload/{name}.cpython-312-x86_64-linux-gnu.so": "python"
        for name in UBUNTU_STDLIB_MODULES
    },
}


def test_ubuntu_pyinstaller_files_map_to_their_records(tmp_path: Path) -> None:
    """The 21 files of the Ubuntu WSL licences failure map to their intended records."""
    components = shipped()
    assert len(UBUNTU_FILE_RECORDS) == 21
    for relative, expected in UBUNTU_FILE_RECORDS.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        matching = [
            component.id
            for component in components
            if any(fnmatchcase(relative, pattern) for pattern in component.files)
        ]
        assert matching == [expected], relative
    assert licences_check.uncovered_files(tmp_path, components) == []

    python = next(component for component in components if component.id == "python")
    legacy = "_internal/lib-dynload/_ssl.cpython-312-x86_64-linux-gnu.so"
    assert any(fnmatchcase(legacy, pattern) for pattern in python.files)


def test_windows_interpreter_records_keep_their_own_notices() -> None:
    records = {component.id: component for component in shipped()}
    python = records["python-windows"]
    assert python.version == "3.12.0"
    assert python.text == "PSF-2.0.txt"
    assert "python-windows.txt" in python.extra_texts
    assert "Additional Conditions" in (_RESOURCES / "licences" / "python-windows.txt").read_text(
        encoding="utf-8"
    )
    ffi = records["libffi-windows"]
    assert "1996-2022" in (_RESOURCES / "licences" / ffi.text).read_text(encoding="utf-8")
    runtime = records["msvc-windows"]
    assert runtime.licence == "LicenseRef-Microsoft-Distributable-Code"
    assert "https://learn.microsoft.com/" in (_RESOURCES / "licences" / runtime.text).read_text(
        encoding="utf-8"
    )
