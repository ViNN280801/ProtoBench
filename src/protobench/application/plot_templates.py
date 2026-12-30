"""Compatibility imports for :mod:`protobench_ui.application.plot_templates`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.plot_templates import (
        encode_template_bytes as encode_template_bytes,
        load_template_file as load_template_file,
        MAX_JSON_DEPTH as MAX_JSON_DEPTH,
        MAX_SETTINGS_JSON_BYTES as MAX_SETTINGS_JSON_BYTES,
        MAX_TEMPLATE_FILE_BYTES as MAX_TEMPLATE_FILE_BYTES,
        MAX_TEMPLATE_NAME as MAX_TEMPLATE_NAME,
        parse_template_bytes as parse_template_bytes,
        PlotTemplateStore as PlotTemplateStore,
        save_template_file as save_template_file,
        SaveResult as SaveResult,
        SettingsFacade as SettingsFacade,
        template_file_path as template_file_path,
        TemplateResult as TemplateResult,
        validate_template_name as validate_template_name,
    )
else:
    from protobench_ui.application import plot_templates as _implementation

    sys.modules[__name__] = _implementation
