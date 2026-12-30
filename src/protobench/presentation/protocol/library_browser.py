"""Compatibility imports for :mod:`protobench_ui.presentation.protocol.library_browser`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.protocol.library_browser import (
        _check_outside_library as _check_outside_library,
        _library_root as _library_root,
        _preflight_errors_free as _preflight_errors_free,
        _protocol_bytes as _protocol_bytes,
        _role_refs as _role_refs,
        _write_staged_bytes as _write_staged_bytes,
        atomic_write_bytes as atomic_write_bytes,
        browse_program_library as browse_program_library,
        choose_program_save_path as choose_program_save_path,
        choose_reference_entry as choose_reference_entry,
        confirm_overwrite as confirm_overwrite,
        discard_materialized_program as discard_materialized_program,
        materialize_program_copy as materialize_program_copy,
        MaterializedProgram as MaterializedProgram,
        MaterializedProtocol as MaterializedProtocol,
        ProgramLibraryDialog as ProgramLibraryDialog,
        reference_banner_text as reference_banner_text,
        save_program_copies as save_program_copies,
    )
else:
    from protobench_ui.presentation.protocol import library_browser as _implementation

    sys.modules[__name__] = _implementation
