"""Everything the windows need, built by the composition root (``app.py``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from protobench.application.i18n.translator import Translator
from protobench.application.licences import Component
from protobench.application.settings.facade import Settings
from protobench.application.settings.profile import ProfileService
from protobench.application.shortcuts import ActionSpec
from protobench.domain.validation import Issue
from protobench.presentation.icons import IconProvider
from protobench.presentation.theme_qt import ThemeManager


@dataclass
class UiContext:
    """Ports and services for the presentation layer (it never imports infrastructure)."""

    translator: Translator
    settings: Settings
    profiles: ProfileService
    themes: ThemeManager
    icons: IconProvider
    action_specs: tuple[ActionSpec, ...]
    licences: tuple[Component, ...]
    licence_text: Callable[[str], str]
    settings_path: Path
    version: str
    startup_issues: tuple[Issue, ...] = field(default=())

    def t(self, key: str, /, **args: object) -> str:
        """Shortcut for ``translator.t``."""
        return self.translator.t(key, **args)

    def issue_text(self, found: Issue) -> str:
        """Translated text of a validation issue."""
        return self.translator.t(found.code, **found.arguments())
