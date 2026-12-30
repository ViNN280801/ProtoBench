"""Desktop document storage with the same lock as connection profile writers."""

from dataclasses import dataclass, field

from protobench_ui.infrastructure.connection_files import qt_directory_writer
from protobench_storage.formats.files import Files as StorageFiles
from protobench_storage.locks import DirectoryLock


@dataclass(frozen=True, slots=True)
class Files(StorageFiles):
    lock: DirectoryLock = field(default=qt_directory_writer, init=False, repr=False, compare=False)
