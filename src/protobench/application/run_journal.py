"""Format journal issues for the desktop and retain the original driver imports."""

from protobench_engine.run_journal import (
    JournaledProgramService,
    SampleRecorder as SampleRecorder,
    build_header,
    header_from_snapshots as header_from_snapshots,
    snapshot_bindings as snapshot_bindings,
)
from protobench_storage.atomic import atomic_write_bytes, fsync_directory
from protobench_storage.journal import CSV_DELIMITERS, DEFAULT_FLUSH_INTERVAL_S, JOURNAL_ISSUE_CODES
from protobench_storage.journal_writer import (
    JournalStats,
    RunJournalWriter,
    error_code_text as error_code_text,
    error_errno as error_errno,
    new_run_id,
)

from protobench.application.i18n.translator import Translator
from protobench.domain.validation import Issue

__all__ = [
    "CSV_DELIMITERS",
    "DEFAULT_FLUSH_INTERVAL_S",
    "JOURNAL_ISSUE_CODES",
    "RunJournalWriter",
    "JournalStats",
    "atomic_write_bytes",
    "fsync_directory",
    "new_run_id",
    "build_header",
    "JournaledProgramService",
    "format_journal_issue",
]


def format_journal_issue(translator: Translator, problem: Issue) -> str:
    """Render a journal ``Issue`` through the runtime translator."""
    return translator.t(problem.code, **problem.arguments())
