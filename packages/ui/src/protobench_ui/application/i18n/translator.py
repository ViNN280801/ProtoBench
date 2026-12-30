"""The translator: current language, lookup by key, plurals, change listeners."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from protobench_ui.application.i18n.catalogue import Catalogue
from protobench_ui.application.i18n.format import format_text, format_value
from protobench_ui.application.i18n.plural import category

_log = logging.getLogger(__name__)

FALLBACK_LANGUAGE = "en"

type Listener = Callable[[str], None]


def pick_language(locale_name: str, available: frozenset[str]) -> str:
    """Language for the first start (Q-LANG): the OS locale when shipped, else English."""
    lang = locale_name.replace("-", "_").split("_", 1)[0].lower()
    return lang if lang in available else FALLBACK_LANGUAGE


def _category(rule: str, count: object) -> str:
    """Plural category of ``count``; anything that is not a finite number is ``other``."""
    if isinstance(count, bool) or not isinstance(count, (int, float, str)):
        return "other"
    try:
        return category(rule, count)
    except ValueError:
        return "other"


class Translator:
    """Looks up messages in the current language, then English, then shows the key."""

    def __init__(self, catalogues: Mapping[str, Catalogue], language: str) -> None:
        if FALLBACK_LANGUAGE not in catalogues:
            raise ValueError("the English catalogue is required")
        self._catalogues = dict(catalogues)
        self._language = language if language in catalogues else FALLBACK_LANGUAGE
        self._listeners: list[Listener] = []
        self._missing: set[str] = set()

    @property
    def language(self) -> str:
        """Current language code."""
        return self._language

    def languages(self) -> tuple[str, ...]:
        """Shipped language codes, sorted."""
        return tuple(sorted(self._catalogues))

    @property
    def missing(self) -> frozenset[str]:
        """Keys asked for that no catalogue has (shown as the key itself)."""
        return frozenset(self._missing)

    def set_language(self, language: str) -> None:
        """Switch the language and tell the listeners (open windows retranslate)."""
        if language not in self._catalogues:
            raise ValueError(f"no catalogue for {language!r}")
        if language == self._language:
            return
        self._language = language
        for listener in tuple(self._listeners):
            listener(language)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener(language)`` after a switch; return the unsubscribe function."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def has_message(self, key: str) -> bool:
        """Check an optional translation without logging a missing message."""
        return any(
            key in self._catalogues[language].messages
            for language in (self._language, FALLBACK_LANGUAGE)
        )

    def t(self, key: str, /, **args: object) -> str:
        """Return the message ``key`` with ``args`` substituted."""
        found = self._lookup(key)
        if found is None:
            return key
        catalogue, message = found
        if not isinstance(message, str):
            message = message[_category(catalogue.plural, args.get("count", 0))]
        return format_text(message, args)

    def tn(self, key: str, count: int | float, /, **args: object) -> str:
        """Return the plural message ``key`` for ``count`` (also given as ``{count}``)."""
        return self.t(key, count=format_value(count) if isinstance(count, float) else count, **args)

    def _lookup(self, key: str) -> tuple[Catalogue, str | Mapping[str, str]] | None:
        for lang in (self._language, FALLBACK_LANGUAGE):
            catalogue = self._catalogues[lang]
            message = catalogue.messages.get(key)
            if message is not None:
                return catalogue, message
        if key not in self._missing:
            self._missing.add(key)
            _log.warning("translation key %s is missing", key)
        return None
