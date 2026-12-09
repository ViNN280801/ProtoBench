"""Actions and editable shortcuts with a conflict check (product spec 14.7, UX72).

Key sequences are Qt portable text (``Ctrl+Shift+K``) normalised by the presentation; this
module compares them as strings. One sequence belongs to one action of the same context.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

MAX_KEYS_PER_ACTION = 4
"""How many keys the user may add to an action besides its defaults (defaults are never cut)."""
_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CONTEXTS = frozenset({"window", "widget"})


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """An action of the menus and toolbars: id, menu group, label key, icon, default keys.

    ``standard`` names a ``QKeySequence.StandardKey`` whose platform keys are the default;
    ``keys`` is used where the standard has none. ``context`` is ``window`` for shortcuts of
    the main window and ``widget`` for keys handled by a focused area.
    """

    id: str
    group: str
    label_key: str
    icon: str
    keys: tuple[str, ...]
    standard: str
    context: str


class ActionsError(ValueError):
    """A refused actions file."""


def load_actions(data: bytes) -> tuple[ActionSpec, ...]:
    """Parse ``resources/actions.toml``: one table per action id."""
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ActionsError("syntax") from exc
    specs: list[ActionSpec] = []
    for action_id, raw in doc.items():
        if not _ID_RE.fullmatch(action_id) or not isinstance(raw, dict):
            raise ActionsError(action_id)
        table: dict[str, object] = raw  # pyright: ignore[reportUnknownVariableType]
        keys = table.get("keys", [])
        fields = (table.get("group"), table.get("label"), table.get("icon", ""))
        standard = table.get("standard", "")
        context = table.get("context", "window")
        if (
            not all(isinstance(f, str) for f in fields)
            or not isinstance(keys, list)
            or not all(isinstance(k, str) for k in keys)  # pyright: ignore[reportUnknownVariableType]
            or not isinstance(standard, str)
            or context not in _CONTEXTS
        ):
            raise ActionsError(action_id)
        group, label, icon = (str(f) for f in fields)
        specs.append(
            ActionSpec(
                action_id,
                group,
                label,
                icon,
                tuple(str(k) for k in keys),  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
                standard,
                str(context),
            )
        )
    return tuple(specs)


class ShortcutConflict(ValueError):
    """``sequence`` already belongs to the action ``owner``."""

    def __init__(self, sequence: str, owner: str) -> None:
        super().__init__(f"{sequence} belongs to {owner}")
        self.sequence = sequence
        self.owner = owner


class ShortcutMap:
    """Effective shortcuts: defaults plus the user's overrides."""

    def __init__(
        self,
        actions: Iterable[ActionSpec],
        defaults: Mapping[str, tuple[str, ...]],
        overrides: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._actions = {a.id: a for a in actions}
        self._defaults = {i: _clean(defaults.get(i, ())) for i in self._actions}
        # Defaults come from actions.toml and the platform's standard keys: never cut.
        self._overrides: dict[str, tuple[str, ...]] = {}
        # All overrides first, then conflicts: a stored "reassign" moved a key from one action
        # to another, and checking one override against the other's defaults would drop it.
        for action_id, seqs in (overrides or {}).items():
            if action_id in self._actions:
                self._set(action_id, self._limit(action_id, _clean(seqs)))
        self._drop_conflicting_overrides()

    def _drop_conflicting_overrides(self) -> None:
        """Drop overrides (in file order) that share a sequence with another action, until
        none does; dropping one brings its defaults back, so the check repeats."""
        changed = True
        while changed:
            changed = False
            for action_id in [a for a in self._actions if a in self._overrides]:
                context = self._actions[action_id].context
                if any(self.owner(s, action_id, context) for s in self._overrides[action_id]):
                    del self._overrides[action_id]
                    changed = True
                    break

    def action_ids(self) -> tuple[str, ...]:
        """All action ids in file order."""
        return tuple(self._actions)

    def default(self, action_id: str) -> tuple[str, ...]:
        """Default sequences of ``action_id``."""
        return self._defaults[action_id]

    def effective(self, action_id: str) -> tuple[str, ...]:
        """Sequences in force for ``action_id``."""
        return self._overrides.get(action_id, self._defaults[action_id])

    def overrides(self) -> dict[str, tuple[str, ...]]:
        """The user's changes (what is persisted)."""
        return dict(self._overrides)

    def owner(self, sequence: str, exclude: str = "", context: str = "window") -> str | None:
        """Return the action of ``context`` that holds ``sequence``, other than ``exclude``."""
        for action_id, spec in self._actions.items():
            if (
                action_id != exclude
                and spec.context == context
                and sequence in self.effective(action_id)
            ):
                return action_id
        return None

    def assign(self, action_id: str, sequences: Iterable[str]) -> None:
        """Set the sequences of ``action_id``; raise :class:`ShortcutConflict` on a clash."""
        seqs = self._limit(action_id, _clean(sequences))
        context = self._actions[action_id].context
        for seq in seqs:
            other = self.owner(seq, action_id, context)
            if other is not None:
                raise ShortcutConflict(seq, other)
        self._set(action_id, seqs)

    def reassign(self, action_id: str, sequence: str) -> str | None:
        """Take ``sequence`` from its owner and add it to ``action_id`` ("Reassign here").

        An action that already has :data:`MAX_KEYS_PER_ACTION` keys besides its defaults gives
        up the oldest of those. Return the previous owner.
        """
        context = self._actions[action_id].context
        other = self.owner(sequence, action_id, context)
        if other is not None:
            self._set(other, tuple(s for s in self.effective(other) if s != sequence))
        kept = [s for s in self.effective(action_id) if s != sequence]
        defaults = self._defaults[action_id]
        added = [s for s in (*kept, sequence) if s not in defaults]
        for oldest in added[: max(0, len(added) - MAX_KEYS_PER_ACTION)]:
            kept.remove(oldest)
        self.assign(action_id, (*kept, sequence))
        return other

    def reset(self, action_id: str) -> None:
        """Return ``action_id`` to its defaults, removing them from other holders."""
        for seq in self._defaults[action_id]:
            other = self.owner(seq, action_id, self._actions[action_id].context)
            if other is not None:
                self._set(other, tuple(s for s in self.effective(other) if s != seq))
        self._overrides.pop(action_id, None)

    def reset_all(self) -> None:
        """Drop every override."""
        self._overrides.clear()

    def _limit(self, action_id: str, seqs: tuple[str, ...]) -> tuple[str, ...]:
        """``seqs`` with at most :data:`MAX_KEYS_PER_ACTION` keys that are not defaults of
        ``action_id`` (the last ones: the oldest go first, as in :meth:`reassign`). Keys that
        are defaults on another OS count as the user's here, so cutting from the front keeps
        the key the user added last."""
        defaults = self._defaults[action_id]
        added = [s for s in seqs if s not in defaults]
        cut = set(added[: max(0, len(added) - MAX_KEYS_PER_ACTION)])
        return tuple(s for s in seqs if s not in cut)

    def _set(self, action_id: str, seqs: tuple[str, ...]) -> None:
        if seqs == self._defaults[action_id]:
            self._overrides.pop(action_id, None)
        else:
            self._overrides[action_id] = seqs


def _clean(sequences: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for seq in sequences:
        text = seq.strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)
