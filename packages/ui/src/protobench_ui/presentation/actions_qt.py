"""``QAction`` objects of the main window built from ``resources/actions.toml``."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QKeyCombination, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QWidget

from protobench_ui.application.i18n.translator import Translator
from protobench_ui.application.shortcuts import ActionSpec, ShortcutMap
from protobench_ui.presentation.icons import IconProvider


def normalise(text: str) -> str:
    """Qt portable text of a key sequence; empty when Qt does not understand all of it (a
    chord Qt reads as an unknown key, or a text that does not read back the same)."""
    portable = QKeySequence.SequenceFormat.PortableText
    sequence = QKeySequence(text, portable)
    chords: list[QKeyCombination] = [
        sequence[i]  # type: ignore[index]  # pyright: ignore[reportIndexIssue]
        for i in range(sequence.count())
    ]
    if any(chord.key() == Qt.Key.Key_unknown for chord in chords):
        return ""
    result = sequence.toString(portable)
    return result if QKeySequence(result, portable).toString(portable) == result else ""


def default_keys(spec: ActionSpec) -> tuple[str, ...]:
    """Platform keys of the spec's standard key, then its own keys, normalised, no repeats."""
    out: list[str] = []
    if spec.standard:
        standard = getattr(QKeySequence.StandardKey, spec.standard)
        out.extend(
            k.toString(QKeySequence.SequenceFormat.PortableText)
            for k in QKeySequence.keyBindings(standard)
        )
    out.extend(normalise(k) for k in spec.keys)
    clean: list[str] = []
    for key in out:
        if key and key not in clean:
            clean.append(key)
    return tuple(clean)


def shortcut_defaults(specs: Iterable[ActionSpec]) -> dict[str, tuple[str, ...]]:
    """Reserve explicit keys first, then accept unclaimed platform alternatives in file order."""
    actions = tuple(specs)
    owners = {(spec.context, normalise(text)): spec.id for spec in actions for text in spec.keys}
    defaults: dict[str, tuple[str, ...]] = {}
    for spec in actions:
        keys: list[str] = []
        for key in default_keys(spec):
            # NextChild can include the same shortcut the application uses for Preferences.
            if owners.setdefault((spec.context, key), spec.id) == spec.id:
                keys.append(key)
        defaults[spec.id] = tuple(keys)
    return defaults


def native(text: str) -> str:
    """Key sequence as the OS shows it."""
    return QKeySequence(text, QKeySequence.SequenceFormat.PortableText).toString(
        QKeySequence.SequenceFormat.NativeText
    )


class ActionManager:
    """Creates, retranslates and re-binds the actions."""

    def __init__(
        self,
        specs: Iterable[ActionSpec],
        translator: Translator,
        icons: IconProvider,
        owner: QWidget,
    ) -> None:
        self.specs = {s.id: s for s in specs}
        self._translator = translator
        self._icons = icons
        self.actions: dict[str, QAction] = {}
        for spec in self.specs.values():
            action = QAction(owner)
            action.setObjectName(f"action_{spec.id}")
            self.actions[spec.id] = action
            owner.addAction(action)
        self.refresh_icons()
        self.retranslate()

    def __getitem__(self, action_id: str) -> QAction:
        return self.actions[action_id]

    def label(self, action_id: str) -> str:
        """Translated label of ``action_id``."""
        return self._translator.t(self.specs[action_id].label_key)

    def retranslate(self) -> None:
        """Set texts and tooltips in the current language."""
        for action_id, action in self.actions.items():
            text = self.label(action_id)
            action.setText(text)
            keys = action.shortcuts()
            hint = (
                f"{text} ({keys[0].toString(QKeySequence.SequenceFormat.NativeText)})"
                if keys
                else text
            )
            action.setToolTip(hint)
            action.setStatusTip(text)

    def refresh_icons(self) -> None:
        """Re-read icons (theme change)."""
        for action_id, action in self.actions.items():
            action.setIcon(self._icons.icon(self.specs[action_id].icon or action_id))

    def apply_shortcuts(self, shortcuts: ShortcutMap) -> None:
        """Bind the effective sequences of every action."""
        for action_id, action in self.actions.items():
            action.setShortcuts(
                [
                    QKeySequence(k, QKeySequence.SequenceFormat.PortableText)
                    for k in shortcuts.effective(action_id)
                ]
            )
        self.retranslate()
