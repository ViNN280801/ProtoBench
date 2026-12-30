"""The same licence scopes for the desktop, a frozen build and offline collection.

The build checks these edges against the workspace manifests and lock. A frozen
application therefore needs only the component catalogue and its notice texts.
"""

from __future__ import annotations

from dataclasses import dataclass

from protobench_ui.application.licences import Component, LicencesError

MODULE_IDS = ("desktop", "core", "frames", "transports", "observation", "storage", "engine", "ui")
HID_MARKER = "sys_platform != 'linux'"

# Only base dependencies propagate through a distribution dependency.
DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "protobench": (
        *(f"protobench-{name}" for name in MODULE_IDS[1:]),
        "pyside6-essentials",
        "pyserial",
        "psutil",
        "regex",
        "pyusb",
        "libusb-package",
        "pyyaml",
        "pyqtgraph",
        "numpy",
    ),
    "protobench-core": (),
    "protobench-frames": ("protobench-core",),
    "protobench-transports": ("protobench-core",),
    "protobench-observation": ("protobench-core", "protobench-frames"),
    "protobench-storage": ("protobench-core", "protobench-frames", "protobench-transports"),
    "protobench-engine": (
        "protobench-core",
        "protobench-frames",
        "protobench-storage",
        "protobench-transports",
    ),
    "protobench-ui": (
        "protobench-core",
        "protobench-engine",
        "protobench-frames",
        "protobench-observation",
        "protobench-storage",
        "protobench-transports",
        "numpy",
        "psutil",
        "pyside6-essentials",
        "pyqtgraph",
        "pyyaml",
        "regex",
    ),
    "libusb-package": ("importlib-resources",),
    "pyqtgraph": ("colorama", "numpy"),
    "pyside6-essentials": ("shiboken6",),
}

EXTRAS: dict[str, dict[str, tuple[str, ...]]] = {
    "protobench-transports": {
        "serial": ("pyserial",),
        "usb": ("pyusb", "libusb-package"),
        "hid": ("hidapi",),
    },
    "protobench-storage": {"yaml": ("pyyaml",), "regex": ("regex",)},
}
CONDITIONAL: dict[str, dict[str, tuple[str, ...]]] = {"protobench": {"hid": ("hidapi",)}}

# Data files and embedded code carry notices even without distribution metadata.
_NOTICES = {
    "protobench-frames": ("reveng-crc-catalogue",),
    "protobench-storage": ("reveng-crc-catalogue",),
    "protobench-ui": ("protobench-icons", "icons"),
    "libusb-package": ("libusb",),
    "pyyaml": ("libyaml",),
    "regex": ("regex-unicode-data",),
}

# The UI uses the native payloads in the PySide and NumPy wheels. The desktop
# additionally ships a Python runtime, builder code and platform libraries.
_UI_BUNDLED = frozenset(
    """
    numpy-openblas-windows
    qt6 qt-pcre2 qt-double-conversion qt-tinycbor qt-sha3 qt-blake2 qt-rfc6234
    qt-hash-code qt-easing qt-forkfd qt-unicode-data qt-public-suffix-list
    qt-harfbuzz qt-libpng qt-md4c qt-emoji-segmenter qt-grayraster qt-smooth-scaling
    qt-xserver-helper qt-aglfn qt-srgb-icc qt-vulkan-memory-allocator qt-xcb-xinput
    qt-xsvg qt-libjpeg-turbo qt-libtiff qt-libwebp qt-wayland-protocols
    qt-wayland-text-input-v2 qt-wayland-appmenu icu
    """.split()
)
_DESKTOP_BUNDLED = _UI_BUNDLED | frozenset(
    """
    python python-windows libffi-windows msvc-windows
    nuitka-runtime pyinstaller-bootloader appimage-runtime
    system-glib system-util-linux system-gcc-runtime system-libffi system-bzip2
    system-openssl system-liblzma system-pcre system-pcre2 system-selinux
    system-fontconfig system-freetype system-libpng system-brotli system-expat
    system-zlib system-zstd system-libx11 system-libxcb system-xcb-util system-xkbcommon
    """.split()
)


@dataclass(frozen=True, slots=True)
class LicenceExtra:
    """Additional records for a named extra or a platform-specific requirement."""

    name: str
    marker: str
    direct: tuple[Component, ...]
    transitive: tuple[Component, ...]

    @property
    def components(self) -> tuple[Component, ...]:
        return self.direct + self.transitive


@dataclass(frozen=True, slots=True)
class ModuleLicences:
    """One distribution, its base dependency closure and separate conditional records."""

    id: str
    component: Component
    direct: tuple[Component, ...]
    transitive: tuple[Component, ...]
    extras: tuple[LicenceExtra, ...]
    conditional: tuple[LicenceExtra, ...]
    bundled: tuple[Component, ...]
    components: tuple[Component, ...]

    @property
    def required(self) -> tuple[Component, ...]:
        return (self.component, *self.direct, *self.transitive)


def _closure(names: tuple[str, ...]) -> set[str]:
    """Resolve base dependencies and the notices embedded in those distributions."""
    pending = list(names)
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            pending.extend(DEPENDENCIES.get(name, ()))
            pending.extend(_NOTICES.get(name, ()))
    return seen


def _module(key: str, catalogue: tuple[Component, ...]) -> ModuleLicences:
    by_id = {c.id: c for c in catalogue}

    def select(names: set[str] | frozenset[str]) -> tuple[Component, ...]:
        ids = {"pyside6" if name == "pyside6-essentials" else name for name in names}
        missing = ids - by_id.keys()
        if missing:
            raise LicencesError(f"{key}: missing {sorted(missing)}")
        return tuple(c for c in catalogue if c.id in ids)

    def extra(name: str, roots: tuple[str, ...]) -> LicenceExtra:
        marker = HID_MARKER if name == "hid" else ""
        return LicenceExtra(name, marker, select(set(roots)), select(_closure(roots) - set(roots)))

    dist = "protobench" if key == "desktop" else f"protobench-{key}"
    required = _closure((dist,))
    direct = set(DEPENDENCIES[dist]) | set(_NOTICES.get(dist, ()))
    base = select(required)
    extras = tuple(extra(k, v) for k, v in EXTRAS.get(dist, {}).items())
    conditional = tuple(extra(k, v) for k, v in CONDITIONAL.get(dist, {}).items())
    payloads = {"desktop": _DESKTOP_BUNDLED, "ui": _UI_BUNDLED}
    bundled = select(payloads[key]) if key in payloads else ()
    used = {*base, *bundled}
    for feature in (*extras, *conditional):
        used.update(feature.components)
    return ModuleLicences(
        key,
        by_id[dist],
        select(direct),
        select(required - direct - {dist}),
        extras,
        conditional,
        bundled,
        tuple(c for c in catalogue if c in used),
    )


def ui_licences(components: tuple[Component, ...]) -> ModuleLicences:
    """Select the standalone UI notices without requiring desktop components."""
    if len({c.id for c in components}) != len(components):
        raise LicencesError("duplicate component")
    return _module("ui", components)


def display_modules(components: tuple[Component, ...]) -> tuple[ModuleLicences, ...]:
    """Accept the exact UI subset for an embedded window or the full desktop catalogue."""
    if any(c.id == "protobench" for c in components):
        return licence_modules(components)
    ui = ui_licences(components)
    if ui.components != components:
        raise LicencesError("unassigned components in UI catalogue")
    return (ui,)


def licence_modules(components: tuple[Component, ...]) -> tuple[ModuleLicences, ...]:
    """Reject missing, duplicated or unassigned records instead of silently dropping notices."""
    if len({c.id for c in components}) != len(components):
        raise LicencesError("duplicate component")
    modules = tuple(_module(key, components) for key in MODULE_IDS)
    unassigned = {c.id for c in components} - {c.id for m in modules for c in m.components}
    if unassigned:
        raise LicencesError(f"unassigned components: {sorted(unassigned)}")
    return modules
