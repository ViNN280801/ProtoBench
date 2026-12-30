"""Compatibility imports for :mod:`protobench_ui.application.i18n.catalogue`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.i18n.catalogue import (
        Catalogue as Catalogue,
        CatalogueError as CatalogueError,
        FORMAT as FORMAT,
        load_catalogue as load_catalogue,
        MAX_BYTES as MAX_BYTES,
        MAX_DEPTH as MAX_DEPTH,
        MAX_KEYS as MAX_KEYS,
        MAX_TEXT as MAX_TEXT,
        Message as Message,
    )
else:
    from protobench_ui.application.i18n import catalogue as _implementation

    sys.modules[__name__] = _implementation
