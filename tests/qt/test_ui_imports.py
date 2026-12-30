"""The installed UI and the original desktop imports use the same Qt classes."""


def test_window_context_and_file_adapters_keep_identity() -> None:
    from protobench.infrastructure import connection_files, protocol_editor
    from protobench.presentation import context, main_window, program_tab
    from protobench.presentation.areas import programs
    from protobench_ui.infrastructure import connection_files as profiles
    from protobench_ui.infrastructure import protocol_editor as editor
    from protobench_ui.presentation import context as ui_context
    from protobench_ui.presentation import main_window as window
    from protobench_ui.presentation import messages
    from protobench_ui.presentation import program_tab as tab
    from protobench_ui.presentation.areas import programs as areas

    assert context.UiContext is ui_context.UiContext
    assert main_window.MainWindow is window.MainWindow
    assert programs.ProgramsArea is areas.ProgramsArea
    assert programs.messages is messages
    assert program_tab.__all__ == tab.__all__
    assert program_tab.QtTimer is tab.QtTimer
    assert connection_files.ConnectionFiles is profiles.ConnectionFiles
    assert protocol_editor.EditorFiles is editor.EditorFiles
