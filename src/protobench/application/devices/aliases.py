"""Compatibility imports for :mod:`protobench_ui.application.devices.aliases`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.devices.aliases import (
        AliasBook as AliasBook,
        AliasEdit as AliasEdit,
        AliasError as AliasError,
        ALIASES as ALIASES,
        AliasFormatError as AliasFormatError,
        AliasImport as AliasImport,
        AliasRecord as AliasRecord,
        AliasRegistry as AliasRegistry,
        BookListener as BookListener,
        CANONICAL_VIEW as CANONICAL_VIEW,
        check_alias as check_alias,
        default_id as default_id,
        DEVICE_HISTORY as DEVICE_HISTORY,
        DEVICE_KEYS as DEVICE_KEYS,
        ERROR_CONFLICT as ERROR_CONFLICT,
        ERROR_FULL as ERROR_FULL,
        ERROR_ID as ERROR_ID,
        ERROR_REFERENCE as ERROR_REFERENCE,
        ERROR_TAKEN as ERROR_TAKEN,
        ERROR_TOO_LONG as ERROR_TOO_LONG,
        Fingerprint as Fingerprint,
        FORMAT as FORMAT,
        MAX_ALIAS as MAX_ALIAS,
        MAX_RECORDS as MAX_RECORDS,
        WAITING_DEVICES as WAITING_DEVICES,
    )
else:
    from protobench_ui.application.devices import aliases as _implementation

    sys.modules[__name__] = _implementation
