"""Settings profile: export, validated import with a summary of changes, reset."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from protobench_ui.application.ports import ProfileFile
from protobench_ui.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY, Settings
from protobench_core.validation import Issue, issue


class ProfileFormatError(Exception):
    """A profile file refused before any value was looked at (format, size, encoding)."""

    def __init__(self, found: Issue) -> None:
        super().__init__(found.code)
        self.issue = found


class ProfileImportError(Exception):
    """A profile refused because of its entries; ``issues`` lists every finding."""

    def __init__(self, issues: tuple[Issue, ...]) -> None:
        super().__init__(", ".join(i.code for i in issues))
        self.issues = issues


@dataclass(frozen=True, slots=True)
class ProfileChange:
    """One value that an import changes."""

    name: str
    old_text: str
    new_text: str


@dataclass(frozen=True, slots=True)
class ImportPlan:
    """Changes of a validated import, applied by :meth:`ProfileService.apply`."""

    source: Path
    changes: tuple[ProfileChange, ...]
    skipped: tuple[str, ...] = ()
    """Keys of the program that are not part of the profile (sessions, window layout): an
    import leaves them alone."""


class ProfileService:
    """Use cases of the settings window page "Profile"."""

    def __init__(self, settings: Settings, files: ProfileFile) -> None:
        self._settings = settings
        self._files = files

    def export(self, path: Path) -> None:
        """Write every profile value (stored or default) and the format marker to ``path``."""
        entries = self._settings.profile_texts()
        entries[FORMAT_KEY.name] = str(CURRENT_FORMAT)
        self._files.save(path, entries)

    def plan_import(self, path: Path) -> ImportPlan:
        """Read and check ``path``; raise when anything in it is refused.

        Every entry must be a known key with a valid value; a file of a newer format is
        refused. Keys the program knows that are not part of the profile (a copy of the
        settings file holds them) are skipped and listed in the plan. Nothing is applied here.
        """
        entries = self._files.load(path)
        issues: list[Issue] = []
        changes: list[ProfileChange] = []
        skipped: list[str] = []
        registry = self._settings.registry
        for name in sorted(entries):
            text = entries[name]
            if name == FORMAT_KEY.name:
                if not self._settings.check_text(name, text) or int(text) > CURRENT_FORMAT:
                    issues.append(issue("profile.error.format_version", name, value=text))
                continue
            key = registry.get(name)
            if key is None:
                issues.append(issue("profile.error.unknown_key", name, key=name))
                continue
            if not key.in_profile:
                skipped.append(name)
                continue
            if not self._settings.check_text(name, text):
                issues.append(issue("profile.error.bad_value", name, key=name))
                continue
            old = self._settings.text_of(key)
            if old != text:
                changes.append(ProfileChange(name, old, text))
        if issues:
            raise ProfileImportError(tuple(issues))
        return ImportPlan(path, tuple(changes), tuple(skipped))

    def apply(self, plan: ImportPlan) -> None:
        """Store the values of a validated import."""
        self._settings.apply_texts({c.name: c.new_text for c in plan.changes})

    def reset(self) -> None:
        """Return the look-and-feel profile to its defaults (user data stays, UX73)."""
        self._settings.reset_profile()
