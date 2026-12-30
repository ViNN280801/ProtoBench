"""Modal file operations and packaged library selection."""

from __future__ import annotations

from dataclasses import dataclass, replace
from weakref import WeakKeyDictionary, ref
from pathlib import Path
from collections.abc import Callable

from PySide6.QtWidgets import QFileDialog, QInputDialog, QWidget

from protobench_ui.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench_ui.application.edits import Edit
from protobench_ui.application.protocol_editor import Draft, Identity, Row, Stored, hint_devices
from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench_storage.formats.document import Finding, FormatError
from protobench_ui.presentation import messages
from protobench_ui.presentation.areas.profiles_window import ProfileEdit
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.context import UiContext


@dataclass(slots=True)
class Baseline:
    snapshot: ref[Draft] | None
    digest: str = ""
    path: Path | None = None
    disk: str | None = None
    report: tuple[Finding, ...] = ()


def choose(ctx: UiContext, parent: QWidget, title: str, save: bool) -> Path | None:
    suffixes = {"json": "json", "yaml": "yaml", "ini": "ini"}
    filters = {ctx.t("editor.filter_" + k): v for k, v in suffixes.items()}
    picker = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
    path, selected = picker(parent, ctx.t(title), "", ";;".join(filters))
    if not path:
        return None
    result = Path(path)
    if save and not result.suffix:
        result = result.with_suffix("." + filters.get(selected, "json"))
    return result


def request_value(
    ctx: UiContext,
    parent: QWidget,
    title: str,
    label: str,
    items: list[str],
    *,
    kind: ChannelKind | None = None,
) -> str:
    dialog = QInputDialog(parent)
    if kind:
        # The list has no default selection, even with just one device.
        dialog.setOption(QInputDialog.InputDialogOption.UseListViewForComboBoxItems)
    if items:
        dialog.setComboBoxItems(items)
        dialog.setComboBoxEditable(False)

    def translate(_language: str) -> None:
        dialog.setWindowTitle(ctx.t(title))
        dialog.setLabelText(
            ctx.t(label, kind=ctx.t(f"connection.kind.{kind.value}")) if kind else ctx.t(label)
        )
        dialog.setOkButtonText(ctx.t("common.ok"))
        dialog.setCancelButtonText(ctx.t("common.cancel"))

    translate(ctx.translator.language)
    unsubscribe = ctx.translator.subscribe(translate)
    try:
        result = dialog.textValue() if dialog.exec() else ""
        return result if items else result.strip()
    finally:
        unsubscribe()
        dialog.deleteLater()


class Workspace:
    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget,
        initial: Draft,
        last_scan: Callable[[ChannelKind], ScanResult | None],
    ):
        self.last_scan = last_scan
        self.ctx = ctx
        self.parent = parent
        self.saved: WeakKeyDictionary[Identity, Baseline] = WeakKeyDictionary(
            {initial.identity: Baseline(ref(initial))}
        )

    def opened(self, path: Path, imported: bool) -> Draft:
        stored = file_task(lambda: self.ctx.protocol_files().read(path))
        return self.attach(stored, None if imported else path)

    def attach(self, stored: Stored, path: Path | None) -> Draft:
        draft = stored.draft
        self.saved[draft.identity] = Baseline(
            ref(draft), stored.digest, path, stored.disk, stored.report
        )
        return draft

    def write(self, draft: Draft, path: Path, export: bool) -> Stored | None:
        old = self.saved.get(draft.identity)
        original = old.path if old else None
        same = original is not None and (
            path == original or file_task(lambda: path.resolve() == original.resolve())
        )
        private = "x-library" in draft.record(Row()) or any(
            "x-library" in item for item in draft.items("commands")
        )
        if private and not self.confirm("editor.private"):
            return None
        disk = old.disk if old and same else None
        if not same and file_task(path.exists):
            disk = file_task(lambda: self.ctx.protocol_files().read(path).disk)
            if not self.confirm("editor.overwrite", path=str(path)):
                return None
        stored = file_task(lambda: self.ctx.protocol_files().save(draft, path, disk))
        if not export or same:
            self.saved[draft.identity] = Baseline(
                ref(draft), stored.edit_digest, path, stored.disk, stored.report
            )
        return stored

    def unsaved(self, names: str, *, keep: bool = False) -> int:
        t = self.ctx.t
        buttons = [
            (t("editor.discard"), "destructive"),
            (t("common.cancel"), "reject"),
            (t("action.file_save"), "accept"),
        ]
        if keep:
            buttons.append((t("editor.keep"), "action"))
            names += "\n\n" + t("editor.keep_details")
        return messages.ask(self.parent, t("editor.unsaved"), names, buttons, default=1)

    def confirm(self, key: str, **args: str) -> bool:
        t = self.ctx.t
        return (
            messages.ask(
                self.parent,
                t("editor.files"),
                t(key, **args),
                [(t("common.ok"), "accept"), (t("common.cancel"), "reject")],
                default=1,
            )
            == 0
        )

    def library(self) -> Draft | None:
        ctx = self.ctx
        entries = file_task(lambda: ctx.protocol_files().entries())
        if not entries:
            messages.inform(
                self.parent,
                ctx.t("editor.library"),
                ctx.t("editor.no_library"),
                ctx.t("common.close"),
            )
            return None
        options = {(f"{e.key} · {e.version}" if e.version else e.key): e for e in entries}
        choice = request_value(
            ctx, self.parent, "editor.library", "editor.library_copy", list(options)
        )
        if not choice:
            return None
        return file_task(lambda: ctx.protocol_files().copy(options[choice]))

    def _device_notice(self, key: str, kind: ChannelKind) -> None:
        t = self.ctx.t
        messages.inform(
            self.parent,
            t("editor.profile"),
            t(key, kind=t(f"connection.kind.{kind.value}")),
            t("common.close"),
        )

    def _choose_device(self, channel: ChannelDraft) -> tuple[DeviceKey, DeviceInfo] | None:
        devices = hint_devices(channel, self.last_scan(channel.kind))
        if not devices:
            self._device_notice("editor.no_profile_device", channel.kind)
            return None
        options = {
            f"{i}. {info.system_name}\n{key.value}": (key, info)
            for i, (key, info) in enumerate(devices.items(), 1)
        }
        choice = request_value(
            self.ctx,
            self.parent,
            "editor.profile",
            "editor.profile_device",
            list(options),
            kind=channel.kind,
        )
        return options.get(choice)

    def profile(self, draft: Draft, push: Callable[[Edit], None]) -> bool:
        ctx = self.ctx
        title = "editor.profile"
        key = request_value(
            ctx, self.parent, title, "editor.channels", [v["id"] for v in draft.items("channels")]
        )
        if not key:
            return False
        channel = file_task(lambda: ctx.protocol_files().hint(draft, key))
        selection = None
        if channel.kind in (ChannelKind.USB, ChannelKind.HID, ChannelKind.ETHERNET):
            selection = self._choose_device(channel)
            if not selection:
                return False
            channel = replace(channel, device=selection[0])
        if channel.error():
            raise FormatError(Finding(channel.error()))
        name = request_value(ctx, self.parent, title, "editor.name", [])
        if not name:
            return False
        if selection:
            current = hint_devices(channel, self.last_scan(channel.kind))
            if current.get(selection[0]) != selection[1]:
                self._device_notice("editor.profile_device_changed", channel.kind)
                return False
        edit = ProfileEdit(
            ctx.connection_files,
            ctx.connection_files.new_path(),
            None,
            ConnectionProfile(name, channel),
        )
        edit.prepare(True)
        push(edit)
        return True
