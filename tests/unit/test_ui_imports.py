"""Desktop and embeddable clients share their editors, model and file types."""

import pytest


def test_program_and_plot_editors_keep_their_original_types() -> None:
    from protobench.application import experiment_editor, experiment_editor_run
    from protobench.domain import plot_settings
    from protobench_ui.application import experiment_editor as editor
    from protobench_ui.application import experiment_editor_run as controller
    from protobench_ui.domain import plot_settings as plots

    assert experiment_editor.ProgramCodecPort is editor.ProgramCodecPort
    assert experiment_editor.FilesPort is editor.FilesPort
    assert experiment_editor_run.ProgramRunController is controller.ProgramRunController
    assert plot_settings.PlotSettings is plots.PlotSettings


def test_legacy_profile_access_preserves_the_file_adapter() -> None:
    from protobench.infrastructure import profile_ini
    from protobench_ui.infrastructure import profile_ini as profiles

    assert profile_ini is profiles
    assert profile_ini.IniProfileFile is profiles.IniProfileFile


def test_lazy_editor_dependencies_are_frozen_and_restricted() -> None:
    from protobench import lazy as desktop
    from protobench_ui import lazy

    assert set(lazy.LAZY_MODULES) <= set(desktop.LAZY_MODULES)
    with pytest.raises(ValueError):
        lazy.load("protobench.app")
