"""Named plot templates in the settings facade and as versioned JSON files (PS 7, PS 9).

Persistence goes only through the typed settings facade protocol (never ``QSettings``).
File loads enforce byte, JSON-depth, duplicate-key and non-finite token limits and fall
back to default settings with typed ``Issue`` values instead of raising (QG 3).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol, cast

from protobench_ui.application.settings.app_keys import (
    PLOT_DEFAULT_SETTINGS,
    PLOT_LAST_TEMPLATE,
    PLOT_TEMPLATE_INDEX,
    PLOT_TEMPLATE_SLOTS,
)
from protobench_ui.application.settings.keys import AnyKey, SettingKey
from protobench_ui.domain.plot_settings import (
    PlotSettings,
    is_dict_any,
    is_map_any,
    is_list_any,
    is_str,
    merge_overrides,
    parse_plot_settings,
)
from protobench_core.validation import Issue, issue

MAX_TEMPLATE_FILE_BYTES = 1_048_576
MAX_SETTINGS_JSON_BYTES = 55_000
MAX_JSON_DEPTH = 32
MAX_TEMPLATE_NAME = 64

_SAFE_SLUG = re.compile(r"[^A-Za-z0-9_-]+")


class SettingsFacade(Protocol):
    """Subset of ``application.settings.facade.Settings`` used for persistence."""

    def get[T](self, key: SettingKey[T]) -> T: ...

    def set[T](self, key: SettingKey[T], value: T) -> None: ...

    def reset(self, key: AnyKey) -> None: ...

    def sync(self) -> Issue | None: ...


@dataclass(frozen=True, slots=True)
class TemplateResult:
    settings: PlotSettings
    issues: tuple[Issue, ...] = ()
    found: bool = False

    @property
    def ok(self) -> bool:
        return self.found and not self.issues


@dataclass(frozen=True, slots=True)
class SaveResult:
    ok: bool
    path: Path | None = None
    issues: tuple[Issue, ...] = ()


def validate_template_name(name: object) -> tuple[Issue, ...]:
    """Named templates are non-empty short names without path separators or controls."""
    if not isinstance(name, str):
        return (issue("plots.err.bad_type"),)
    if not name or name != name.strip() or len(name) > MAX_TEMPLATE_NAME:
        return (issue("plots.err.bad_name"),)
    if "/" in name or "\\" in name:
        return (issue("plots.err.bad_name"),)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return (issue("plots.err.bad_name"),)
    return ()


def encode_template_bytes(settings: PlotSettings) -> bytes:
    """Canonical UTF-8 JSON bytes of the single plot settings schema."""
    return json.dumps(
        settings.to_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def template_file_path(directory: Path | str, name: str) -> Path:
    """Deterministic, path-confined ``.json`` file path inside ``directory`` for ``name``."""
    raw_name = name
    digest = hashlib.sha256(raw_name.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
    slug = _SAFE_SLUG.sub("_", raw_name).strip("_")[:24] or "template"
    base = Path(directory)
    candidate = base / f"{slug}-{digest}.json"
    # slug is restricted to [A-Za-z0-9_-], so traversal out of base is impossible.
    return candidate


def parse_template_bytes(raw: bytes | bytearray) -> TemplateResult:
    """Strictly decode and validate template JSON bytes; default + issues on any defect."""
    data = bytes(raw)
    if len(data) > MAX_TEMPLATE_FILE_BYTES:
        return TemplateResult(PlotSettings(), (issue("plots.err.too_large"),))
    try:
        text = data.decode("utf-8")
        loaded: object = json.loads(
            text, parse_constant=_reject_constant, object_pairs_hook=_unique_object
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return TemplateResult(PlotSettings(), (issue("plots.err.bad_json"),))
    try:
        if _max_depth(loaded) > MAX_JSON_DEPTH:
            return TemplateResult(PlotSettings(), (issue("plots.err.too_deep"),))
    except RecursionError:
        return TemplateResult(PlotSettings(), (issue("plots.err.too_deep"),))
    parsed = parse_plot_settings(loaded)
    if not parsed.ok:
        return TemplateResult(PlotSettings(), parsed.issues)
    return TemplateResult(parsed.settings, (), True)


def load_template_file(path: Path | str) -> TemplateResult:
    """Load a template JSON file with size guard; never raises on missing/corrupt files."""
    try:
        p = Path(path)
        with p.open("rb") as handle:
            raw = handle.read(MAX_TEMPLATE_FILE_BYTES + 1)
    except FileNotFoundError:
        return TemplateResult(PlotSettings(), (issue("plots.err.template_missing"),))
    except (OSError, TypeError, ValueError):
        return TemplateResult(PlotSettings(), (issue("plots.err.load_failed"),))
    return parse_template_bytes(raw)


def save_template_file(
    path: Path | str, settings: PlotSettings, *, overwrite: bool = True
) -> SaveResult:
    """Validate and atomically write a template file (temp file + fsync + ``os.replace``)."""
    try:
        target = Path(path)
        checked = PlotSettings.from_dict(settings.to_dict())
        raw = encode_template_bytes(checked)
    except Exception:
        return SaveResult(False, None, (issue("plots.err.bad_value"),))
    if len(raw) > MAX_TEMPLATE_FILE_BYTES:
        return SaveResult(False, target, (issue("plots.err.too_large"),))
    temp_name: str | None = None
    try:
        if not overwrite and target.exists():
            return SaveResult(False, target, (issue("plots.err.template_exists"),))
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
        ) as handle:
            temp_name = handle.name
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
        temp_name = None
        return SaveResult(True, target, ())
    except (OSError, ValueError):
        return SaveResult(False, target, (issue("plots.err.save_failed"),))
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key}")
        out[key] = value
    return out


def _max_depth(obj: object) -> int:
    """Iterative maximum container depth (avoids recursion on deep input)."""
    stack: list[tuple[object, int]] = [(obj, 1)]
    max_seen = 0
    while stack:
        current, depth = stack.pop()
        if depth > max_seen:
            max_seen = depth
        if is_dict_any(current):
            for value in current.values():
                if is_dict_any(value) or is_list_any(value):
                    stack.append((value, depth + 1))
        elif is_list_any(current):
            for value in current:
                if is_dict_any(value) or is_list_any(value):
                    stack.append((value, depth + 1))
    return max_seen if max_seen else 1


class PlotTemplateStore:
    """Named plot templates persisted through a settings facade plus last-used look."""

    def __init__(self, settings: SettingsFacade, *, max_templates: int = 64) -> None:
        self._settings = settings
        self._max_templates = max(1, min(len(PLOT_TEMPLATE_SLOTS), int(max_templates)))

    def names(self) -> tuple[str, ...]:
        raw = self._settings.get(PLOT_TEMPLATE_INDEX)
        clean: list[str] = []
        for item in raw:
            if not validate_template_name(item) and item not in clean:
                clean.append(item)
        return tuple(clean[: self._max_templates])

    def save(self, settings: PlotSettings, name: str | None = None) -> SaveResult:
        raw_name: object = name if name is not None else settings.name
        problems = validate_template_name(raw_name)
        if problems or not is_str(raw_name):
            return SaveResult(False, None, problems or (issue("plots.err.bad_name"),))
        chosen = raw_name
        try:
            checked = PlotSettings.from_dict(settings.to_dict())
            text = encode_template_bytes(replace(checked, name=chosen)).decode("utf-8")
        except Exception:
            return SaveResult(False, None, (issue("plots.err.bad_value"),))
        if len(text.encode("utf-8")) > MAX_SETTINGS_JSON_BYTES:
            return SaveResult(False, None, (issue("plots.err.too_large"),))
        names = self.names()
        try:
            index = names.index(chosen)
        except ValueError:
            index = len(names)
            if index >= self._max_templates:
                return SaveResult(False, None, (issue("plots.err.too_many_templates"),))
            updated_names = (*names, chosen)
        else:
            updated_names = names
        try:
            self._settings.set(PLOT_TEMPLATE_SLOTS[index], text)
            if updated_names != names:
                self._settings.set(PLOT_TEMPLATE_INDEX, updated_names)
            self._settings.set(PLOT_LAST_TEMPLATE, chosen)
        except Exception:
            return SaveResult(False, None, (issue("plots.err.save_failed"),))
        sync_issue = self._settings.sync()
        if sync_issue is not None:
            return SaveResult(False, None, (sync_issue,))
        return SaveResult(True, None, ())

    def save_both(
        self, settings: PlotSettings, name: str, file_path: Path | str, *, overwrite: bool = True
    ) -> SaveResult:
        """Save into settings facade and a template JSON file; both must succeed."""
        stored = self.save(settings, name)
        if not stored.ok:
            return stored
        named = replace(settings, name=name)
        written = save_template_file(file_path, named, overwrite=overwrite)
        if not written.ok:
            return written
        return SaveResult(True, written.path, ())

    def load(self, name: str) -> TemplateResult:
        names = self.names()
        if name not in names:
            return TemplateResult(PlotSettings(), (issue("plots.err.template_missing"),))
        slot = PLOT_TEMPLATE_SLOTS[names.index(name)]
        try:
            text = self._settings.get(slot)
            raw = text.encode("utf-8")
        except Exception:
            return TemplateResult(PlotSettings(), (issue("plots.err.load_failed"),))
        parsed = parse_template_bytes(raw)
        if parsed.ok and parsed.settings.name != name:
            return TemplateResult(PlotSettings(), (issue("plots.err.template_corrupt"),))
        return parsed

    def delete(self, name: str) -> bool:
        names = self.names()
        if name not in names:
            return False
        index = names.index(name)
        remaining = (*names[:index], *names[index + 1 :])
        try:
            for pos in range(index, len(names) - 1):
                self._settings.set(
                    PLOT_TEMPLATE_SLOTS[pos], self._settings.get(PLOT_TEMPLATE_SLOTS[pos + 1])
                )
            self._settings.reset(PLOT_TEMPLATE_SLOTS[len(names) - 1])
            if remaining:
                self._settings.set(PLOT_TEMPLATE_INDEX, remaining)
            else:
                self._settings.reset(PLOT_TEMPLATE_INDEX)
            if self._settings.get(PLOT_LAST_TEMPLATE) == name:
                self._settings.set(PLOT_LAST_TEMPLATE, remaining[-1] if remaining else "")
            self._settings.sync()
        except Exception:
            return False
        return True

    def load_last(self) -> TemplateResult:
        last_name = self._settings.get(PLOT_LAST_TEMPLATE)
        if last_name not in self.names():
            return TemplateResult(PlotSettings(), (), False)
        return self.load(last_name)

    def save_last_look(self, settings: PlotSettings) -> SaveResult:
        try:
            checked = PlotSettings.from_dict(settings.to_dict())
            text = encode_template_bytes(checked).decode("utf-8")
            if len(text.encode("utf-8")) > MAX_SETTINGS_JSON_BYTES:
                return SaveResult(False, None, (issue("plots.err.too_large"),))
            self._settings.set(PLOT_DEFAULT_SETTINGS, text)
        except Exception:
            return SaveResult(False, None, (issue("plots.err.save_failed"),))
        sync_issue = self._settings.sync()
        if sync_issue is not None:
            return SaveResult(False, None, (sync_issue,))
        return SaveResult(True, None, ())

    def load_last_look(self) -> TemplateResult:
        text = self._settings.get(PLOT_DEFAULT_SETTINGS)
        if not text:
            return TemplateResult(PlotSettings(), (), False)
        return parse_template_bytes(text.encode("utf-8"))

    def mark_last_used(self, name: str) -> bool:
        """Record last selected named template pointer in the settings facade."""
        if name not in self.names() or validate_template_name(name):
            return False
        try:
            self._settings.set(PLOT_LAST_TEMPLATE, name)
            self._settings.sync()
        except Exception:
            return False
        return True

    def resolve(self, settings: PlotSettings) -> tuple[PlotSettings, tuple[Issue, ...]]:
        """Resolve ``template_ref`` named template plus non-default inline overrides.

        Fields equal to ``PlotSettings()`` defaults are treated as not overridden so the
        referenced template look is inherited; ``template_ref`` itself is preserved.
        Missing or corrupt referenced template returns input settings with issues.
        """
        ref = settings.template_ref
        if not ref:
            return settings, ()
        base = self.load(ref)
        if not base.ok:
            return settings, base.issues
        overrides = _inline_diff(PlotSettings().to_dict(), settings.to_dict())
        merged = merge_overrides(base.settings, overrides)
        if not merged.ok:
            return settings, merged.issues
        out = merged.settings
        if settings.name:
            out = replace(out, name=settings.name)
        return replace(out, template_ref=ref), ()


def _inline_diff(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in over.items():
        if key == "template_ref":
            continue
        bval: object = base.get(key)
        if key == "curves" and is_list_any(val):
            base_list = bval if is_list_any(bval) else []
            curves = _curves_diff(base_list, val)
            if curves:
                out[key] = curves
        elif isinstance(val, dict) and isinstance(bval, dict):
            sub = _inline_diff(cast("dict[str, Any]", bval), cast("dict[str, Any]", val))
            if sub:
                out[key] = sub
        elif val != bval:
            out[key] = val
    return out


def _curves_diff(base_list: list[Any], over_list: list[Any]) -> list[dict[str, Any]]:
    defaults_by_id: dict[str, dict[str, Any]] = {}
    for c in base_list:
        if is_map_any(c):
            cid_val: object = c.get("id")
            if isinstance(cid_val, str):
                defaults_by_id[cid_val] = {str(k): v for k, v in c.items()}
    changed: list[dict[str, Any]] = []
    for raw_item in over_list:
        if not is_map_any(raw_item):
            continue
        item: dict[str, Any] = {str(k): v for k, v in raw_item.items()}
        cid: object = item.get("id")
        b_curve = defaults_by_id.get(cid) if isinstance(cid, str) else None
        diff: dict[str, Any]
        if b_curve is None or not isinstance(cid, str):
            diff = dict(item)
        else:
            diff = _inline_diff(b_curve, item)
        if diff and isinstance(cid, str):
            diff["id"] = cid
            changed.append(diff)
    return changed
