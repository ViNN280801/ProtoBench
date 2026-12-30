"""Compatibility imports for :mod:`protobench_ui.presentation.program_tab.builder`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.program_tab.builder import (
        NewProgramDialog as NewProgramDialog,
        ProgramSource as ProgramSource,
    )
else:
    from protobench_ui.presentation.program_tab import builder as _implementation

    sys.modules[__name__] = _implementation
