"""Connection profile library. File actions are explicit and never start a channel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.connection_profiles import (
    ConnectionProfile,
    ProfileEntry,
    ProfileFiles,
)
from protobench_ui.application.devices.aliases import AliasError, AliasRegistry
from protobench_ui.application.edits import Edit
from protobench_engine.transport import ChannelState
from protobench_ui.presentation import messages
from protobench_ui.application.connection_profiles import ImportIssue, ProfileConflict
from protobench_ui.presentation.connection.profile_tools import import_error, extension_paths
from protobench_ui.presentation.connection.connection_panel import ConnectionPanel
from protobench_ui.presentation.connection.device_text import escape_tooltip, seen_text
from protobench_ui.presentation.connection.profile_tools import choose_json, file_task, import_names
from protobench_ui.presentation.connection.profile_photo import (
    choose_photo,
    edit_photo,
    photo_pixmap,
)
from protobench_ui.presentation.context import UiContext

ACTIONS = (
    ("new", "conn-profile"),
    ("duplicate", "duplicate"),
    ("rename", "save-as"),
    ("delete", "delete"),
    ("export", "profile-export"),
    ("import", "profile-import"),
    ("restore", "profile-reset"),
)
DETAILS = ("name", "channel", "last_used", "file", "copies")


class ProfileEdit:
    """Check and perform disk changes before Qt advances the history cursor."""

    merge_key: str | None = None
    label_key = "connection_profiles.edit"

    def __init__(
        self,
        files: ProfileFiles,
        path: Path,
        before: ConnectionProfile | None,
        after: ConnectionProfile | None,
    ) -> None:
        self.files = files
        self.path = path
        self.before = before
        self.after = after
        profile = after or before
        assert profile is not None
        self.label_args = {"name": profile.name}
        self.applied = False

    def prepare(self, redo: bool) -> None:
        if self.applied != redo:
            before, after = (self.before, self.after) if redo else (self.after, self.before)
            file_task(lambda: self.files.change(self.path, before, after))
            self.applied = redo

    def redo(self) -> None:
        self.prepare(True)

    def undo(self) -> None:
        self.prepare(False)

    def merge(self, other: Edit) -> bool:
        return False


class ProfilesWindow(QDialog):
    """Search, inspect and manage saved snapshots for the current session."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
        *,
        panel: ConnectionPanel | None = None,
        push: Callable[[Edit], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.panel = panel
        self.files = ctx.connection_files
        self.push = push
        self.entries: list[ProfileEntry] = []
        self.backups: list[Path] = []
        self.deleted: ProfileEntry | None = None
        self._notice = ""
        self._issue: ImportIssue | None = None
        self._extras: list[str] = []
        self._handlers: dict[str, Callable[[], None]] = {
            "new": self._new,
            "rename": self._rename,
            "duplicate": self._duplicate,
            "delete": self._delete,
            "restore": self._restore,
            "import": self._import,
            "export": self._export,
            "attach": self._attach,
            "detach": self._detach,
            "apply": self._apply,
            "save": self._save,
            "recover": self._recover,
            "photo": self._choose_photo,
            "photo_edit": self._edit_photo,
            "photo_remove": self._remove_photo,
        }
        self.setObjectName("profiles_window")
        self.search = QLineEdit(self)
        self.search.setObjectName("profiles_search")
        self.search.setClearButtonEnabled(True)
        self.profiles = QListWidget(self)
        self.profiles.setObjectName("profiles_list")
        unit = self.fontMetrics().height()
        self.profiles.setIconSize(QSize(3 * unit, 2 * unit))
        self.profiles.setSpacing(2)
        self._empty = QLabel(self)
        self._empty.setProperty("role", "muted")
        self._empty.setWordWrap(True)
        self.notice = QLabel(self)
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.buttons: dict[str, QPushButton] = {}
        self.details: dict[str, QLineEdit] = {}
        self._labels: dict[str, QLabel] = {}
        self.include = QCheckBox(self)
        self._layout()
        self.profiles.currentRowChanged.connect(self._selection)
        self.profiles.itemDoubleClicked.connect(lambda: self._dispatch("apply"))
        self.search.textChanged.connect(self._filter)
        unsubscribe = ctx.translator.subscribe(lambda lang: self.retranslate())
        self.finished.connect(unsubscribe)
        self.destroyed.connect(unsubscribe)
        self.retranslate()
        self.reload(panel.saved.path if panel and panel.saved else None)

    def _row(self, *names: str) -> QHBoxLayout:
        row = QHBoxLayout()
        for name in names:
            button = QPushButton(self)
            button.setAutoDefault(False)
            button.setObjectName(f"profiles_{name}")
            button.clicked.connect(lambda checked=False, key=name: self._dispatch(key))
            self.buttons[name] = button
            row.addWidget(button)
        return row

    def _photo_card(self) -> QFrame:
        card = QFrame(self)
        card.setProperty("role", "card")
        self.photo_preview = QLabel(card)
        self.photo_preview.setObjectName("profiles_photo_preview")
        self.photo_preview.setProperty("role", "muted")
        self.photo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo_heading = QLabel(card)
        self.photo_heading.setProperty("role", "eyebrow")
        controls = QVBoxLayout()
        controls.addWidget(self.photo_heading)
        controls.addLayout(self._row("photo"))
        controls.addLayout(self._row("photo_edit", "photo_remove"))
        body = QHBoxLayout(card)
        body.addWidget(self.photo_preview, 1)
        body.addLayout(controls, 2)
        return card

    def _show_photo(self, entry: ProfileEntry | None) -> None:
        data = entry.profile.image_png if entry else None
        t = self._ctx.t
        unit = self.fontMetrics().height()
        image = photo_pixmap(data, 8 * unit, 6 * unit)
        if image.isNull():
            self.photo_preview.setText(t("profile_card.empty"))
        else:
            self.photo_preview.setPixmap(image)
        self.buttons["photo"].setText(
            t("profile_card.replace") if data else t("profile_card.choose")
        )
        self.buttons["photo_edit"].setEnabled(not image.isNull())
        self.buttons["photo_remove"].setEnabled(bool(data))

    def _layout(self) -> None:
        left = QVBoxLayout()
        left.addWidget(self.search)
        left.addWidget(self.profiles, 1)
        left.addWidget(self._empty)
        left.addLayout(self._row("new", "import"))
        left.addLayout(self._row("duplicate", "rename", "delete"))
        right = QVBoxLayout()
        right.addWidget(self._photo_card())
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for name in DETAILS:
            field = QLineEdit(self)
            field.setObjectName(f"profiles_detail_{name}")
            field.setReadOnly(True)
            label = QLabel(self)
            label.setBuddy(field)
            self.details[name] = field
            self._labels[name] = label
            form.addRow(label, field)
        right.addLayout(form)
        right.addLayout(self._row("attach", "detach"))
        right.addWidget(self.include)
        right.addLayout(self._row("export", "restore"))
        right.addStretch(1)
        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addLayout(right, 2)
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("profiles_close")
        self.close_button.clicked.connect(self.accept)
        footer = self._row("recover")
        footer.addStretch(1)
        footer.addLayout(self._row("save", "apply"))
        footer.addWidget(self.close_button)
        outer = QVBoxLayout(self)
        outer.addLayout(body, 1)
        outer.addWidget(self.notice)
        outer.addLayout(footer)

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("profiles_window.title"))
        self.search.setPlaceholderText(t("profiles_window.search"))
        self.search.setAccessibleName(t("profiles_window.search"))
        self.profiles.setAccessibleName(t("profiles_window.title"))
        self._empty.setText(t("profiles_window.empty"))
        self.close_button.setText(t("common.close"))
        self.photo_heading.setText(t("profile_card.title"))
        self.photo_preview.setAccessibleName(t("profile_card.title"))
        self.buttons["photo_edit"].setText(t("profile_card.edit"))
        self.buttons["photo_remove"].setText(t("profile_card.remove"))
        self.buttons["photo"].setIcon(self._ctx.icons.icon("open"))
        self.buttons["photo_remove"].setIcon(self._ctx.icons.icon("delete"))
        self.include.setText(t("connection_profiles.include"))
        for name, icon in ACTIONS:
            self.buttons[name].setText(t(f"profiles_window.{name}"))
            self.buttons[name].setIcon(self._ctx.icons.icon(icon))
        for name in ("save", "apply", "attach", "detach", "recover"):
            self.buttons[name].setText(t(f"connection_profiles.{name}"))
        for name, label in self._labels.items():
            label.setText(t(f"profiles_window.detail.{name}"))
            self.details[name].setAccessibleName(label.text())
        self._tell(self._notice, self._issue, self._extras)
        self._selection()

    def _tell(
        self, key: str, problem: ImportIssue | None = None, paths: list[str] | None = None
    ) -> None:
        self._issue = problem
        self._extras = paths or []
        self._notice = key
        self.notice.setVisible(bool(key))
        text = self._ctx.t(key) if key else ""
        if problem:
            text += " " + import_error(self._ctx, problem)
        if paths:
            text += " " + self._ctx.t("connection_profiles.extra", paths=", ".join(paths)[:220])
        self.notice.setText(text)
        self.notice.setToolTip(escape_tooltip("\n".join(self._extras)))

    def _dispatch(self, key: str) -> None:
        if not self.buttons[key].isEnabled():
            return
        self._tell("")
        try:
            self._handlers[key]()
        except ProfileConflict:
            self._tell("connection_profiles.write_conflict")
        except ImportIssue as problem:
            self._tell("connection_profiles.invalid", problem)
        except AliasError as exc:
            self._tell(exc.message_id)
        except (OSError, ValueError):
            self._tell(
                "connection_profiles.invalid"
                if key in ("import", "attach", "restore")
                else "connection_profiles.failed"
            )

    def history_changed(self) -> None:
        self.deleted = None
        self._tell("")
        entry = self.current()
        self.reload(entry.path if entry else None)

    def reload(self, selected: Path | None = None) -> None:
        try:
            self.entries, errors = file_task(self.files.list_profiles)
        except (OSError, ValueError):
            self.entries, errors = [], 1
        if errors:
            self._tell("connection_profiles.invalid")
        self.profiles.blockSignals(True)
        self.profiles.clear()
        size = self.profiles.iconSize()
        fallback = self._ctx.icons.icon("conn-profile")
        for entry in self.entries:
            data = entry.profile.image_png
            picture = photo_pixmap(data, size.width(), size.height())
            icon = fallback if picture.isNull() else QIcon(picture)
            self.profiles.addItem(QListWidgetItem(icon, entry.profile.name))
        self.profiles.blockSignals(False)
        self.search.clear()
        self.profiles.setCurrentRow(
            next((i for i, e in enumerate(self.entries) if e.path == selected), 0)
        )
        self._empty.setVisible(not self.entries)
        if self.panel:
            self.panel.set_profiles(self.entries)
        self._selection()

    def _filter(self, text: str) -> None:
        for i, entry in enumerate(self.entries):
            self.profiles.item(i).setHidden(text.casefold() not in entry.profile.name.casefold())
        self.profiles.setCurrentRow(
            next((i for i in range(len(self.entries)) if not self.profiles.item(i).isHidden()), -1)
        )

    def current(self) -> ProfileEntry | None:
        i = self.profiles.currentRow()
        return self.entries[i] if 0 <= i < len(self.entries) else None

    def _selection(self) -> None:
        entry = self.current()
        has_protocol = bool(entry and entry.profile.protocol)
        self.include.setEnabled(has_protocol)
        self.include.setChecked(has_protocol)
        self.buttons["recover"].setVisible(self.deleted is not None)
        for name, button in self.buttons.items():
            if name not in ("new", "import", "recover"):
                button.setEnabled(bool(entry))
                button.setToolTip("" if entry else self._ctx.t("profiles_window.select_reason"))
        self._show_photo(entry)
        self.buttons["detach"].setEnabled(has_protocol)
        self.buttons["save"].setEnabled(
            bool(entry and self.panel and self.panel.saved and self.panel.saved.path == entry.path)
        )
        self.backups = []
        for field in self.details.values():
            field.clear()
        if entry:
            self._details(entry)
        self.buttons["restore"].setEnabled(bool(self.backups))

    def _details(self, entry: ProfileEntry) -> None:
        try:
            self.backups = file_task(lambda: self.files.copies(entry.path))
        except (OSError, ValueError):
            self._tell("connection_profiles.failed")
        profile = entry.profile
        values = (
            profile.name,
            self._ctx.t(f"connection.kind.{profile.channel.kind.value}"),
            seen_text(self._ctx, int(entry.modified)),
            entry.path.name,
            str(len(self.backups)),
        )
        for key, value in zip(DETAILS, values, strict=True):
            self.details[key].setText(value)
            tip_text = str(entry.path) if key == "file" else value
            self.details[key].setToolTip(escape_tooltip(tip_text))
        if entry.migrated:
            self._tell("connection_profiles.migrated")

    def ask_name(self, value: str) -> str:
        dialog = QInputDialog(self)
        dialog.setWindowTitle(self.windowTitle())
        dialog.setLabelText(self._ctx.t("profiles_window.detail.name"))
        dialog.setTextValue(value)
        dialog.setOkButtonText(self._ctx.t("common.ok"))
        dialog.setCancelButtonText(self._ctx.t("common.cancel"))
        return dialog.textValue().strip() if dialog.exec() else ""

    def _change(
        self, entry: ProfileEntry | None, profile: ConnectionProfile | None, *, bind: bool = False
    ) -> None:
        path = entry.path if entry else self.files.new_path()
        command = ProfileEdit(self.files, path, entry.profile if entry else None, profile)
        command.prepare(True)
        if self.push:
            self.push(command)
        self.reload(path)
        if bind and self.panel:
            self.panel.saved = next((e for e in self.entries if e.path == path), None)
            self.panel.set_profiles(self.entries)
            self._selection()

    def _capture(self, entry: ProfileEntry | None) -> None:
        draft = self.panel.draft() if self.panel else None
        if draft is None or draft.error():
            self._tell(draft.error() if draft else "connection_profiles.setup")
            return
        name = entry.profile.name if entry else self.ask_name("")
        if not name:
            return
        book = self._ctx.aliases
        device = draft.effective_key
        hint = book.registry.get(draft.kind, device) if book and device else None
        base = entry or (self.panel.saved if self.panel else None)
        if (
            base
            and base.profile.channel.effective_key == device
            and base.profile.channel.kind == draft.kind
        ):
            if base.profile.alias:
                previous = base.profile.alias
                hint = replace(previous, alias=hint.alias) if hint else previous
        self._change(
            entry,
            ConnectionProfile(
                name,
                draft,
                replace(hint, entry_id="") if hint else None,
                base.profile.protocol if base else None,
                base.profile.extras if base else "",
                image_png=entry.profile.image_png if entry else None,
            ),
            bind=True,
        )
        self._tell("connection_profiles.saved")

    def _new(self) -> None:
        self._capture(None)

    def _save(self) -> None:
        self._capture(self.current())

    def _duplicate(self) -> None:
        entry = self.current()
        if entry and (name := self.ask_name(entry.profile.name)):
            self._change(None, replace(entry.profile, name=name))

    def _rename(self) -> None:
        entry = self.current()
        if entry and (name := self.ask_name(entry.profile.name)) and name != entry.profile.name:
            self._change(entry, replace(entry.profile, name=name))

    def _delete(self) -> None:
        entry = self.current()
        if entry:
            self._change(entry, None)
            self.deleted = entry
            self.buttons["recover"].show()
            self._tell("connection_profiles.deleted")

    def _recover(self) -> None:
        if self.deleted:
            deleted = self.deleted
            command = ProfileEdit(self.files, deleted.path, None, deleted.profile)
            command.prepare(True)
            if self.push:
                self.push(command)
            self.reload(deleted.path)
            self.deleted = None
            self.buttons["recover"].hide()

    def _restore(self) -> None:
        entry = self.current()
        if not self.backups or not entry:
            return
        dialog = QInputDialog(self)
        dialog.setWindowTitle(self.windowTitle())
        dialog.setLabelText(self._ctx.t("profiles_window.restore"))
        dialog.setOkButtonText(self._ctx.t("common.ok"))
        dialog.setCancelButtonText(self._ctx.t("common.cancel"))
        names = [
            f"{i + 1}. {seen_text(self._ctx, int(path.name.split('.')[-2][:20]) // 10**9)}"
            for i, path in enumerate(self.backups)
        ]
        dialog.setComboBoxItems(names)
        if dialog.exec():
            path = self.backups[names.index(dialog.textValue())]
            profile, migrated = file_task(lambda: self.files.read(path))
            self._change(entry, profile)
            self._tell("connection_profiles.migrated" if migrated else "connection_profiles.saved")

    def _apply(self) -> None:
        entry = self.current()
        if not entry or not self.panel:
            return
        channel = self.panel.channel
        if channel and channel.state not in (ChannelState.CLOSED, ChannelState.FAILED):
            self._tell("connection_profiles.disconnect")
            return
        t = self._ctx.t
        if (
            self.panel.modified()
            and messages.ask(
                self,
                self.windowTitle(),
                t("connection_profiles.discard"),
                [(t("connection_profiles.apply"), "destructive"), (t("common.cancel"), "reject")],
                default=1,
            )
            != 0
        ):
            return
        if not self.panel.network_advanced.confirm_profile(entry.profile.channel.settings):
            return
        self.panel.apply_draft(entry.profile.channel, entry)
        self.accept()

    def _save_photo(self, entry: ProfileEntry, image: bytes | None) -> None:
        query = self.search.text()
        include = self.include.isChecked()
        self._change(entry, replace(entry.profile, image_png=image))
        current = self.current()
        if current and current.path == entry.path:
            row = self.profiles.currentRow()
            self.search.setText(query)
            self.profiles.setCurrentRow(row)
            self.include.setChecked(include)

    def _choose_photo(self) -> None:
        entry = self.current()
        if entry:
            image = choose_photo(self._ctx, self)
            if image is not None and image != entry.profile.image_png:
                self._save_photo(entry, image)

    def _edit_photo(self) -> None:
        entry = self.current()
        if entry and entry.profile.image_png:
            image = edit_photo(self._ctx, self, entry.profile.image_png)
            if image is not None and image != entry.profile.image_png:
                self._save_photo(entry, image)

    def _remove_photo(self) -> None:
        entry = self.current()
        if not entry or not entry.profile.image_png:
            return
        t = self._ctx.t
        if (
            messages.ask(
                self,
                t("profile_card.title"),
                t("profile_card.confirm", name=entry.profile.name),
                [(t("profile_card.remove"), "destructive"), (t("common.cancel"), "reject")],
                default=1,
            )
            == 0
        ):
            self._save_photo(entry, None)

    def _attach(self) -> None:
        entry = self.current()
        if entry and (path := choose_json(self, self._ctx, "connection_profiles.attach")):
            data = file_task(lambda: self.files.read_protocol(path))
            self._change(entry, replace(entry.profile, protocol=data))

    def _detach(self) -> None:
        entry = self.current()
        if entry:
            self._change(entry, replace(entry.profile, protocol=None))

    def _export(self) -> None:
        entry = self.current()
        if entry and (path := choose_json(self, self._ctx, "profiles_window.export", True)):
            profile = (
                entry.profile if self.include.isChecked() else replace(entry.profile, protocol=None)
            )
            book = self._ctx.aliases
            if book and (device := profile.channel.effective_key):
                current = book.registry.get(profile.channel.kind, device)
                if current:
                    hint = replace(profile.alias, alias=current.alias) if profile.alias else current
                    profile = replace(profile, alias=hint)
            file_task(lambda: self.files.export(path, profile))
            self._tell("connection_profiles.exported")

    def _import(self) -> None:
        path = choose_json(self, self._ctx, "profiles_window.import")
        if not path:
            return
        profile, migrated = file_task(lambda: self.files.read(path))
        if any(e.profile.name.casefold() == profile.name.casefold() for e in self.entries):
            name = self.ask_name(profile.name)
            if not name:
                return
            profile = replace(profile, name=name)
        self._change(None, profile)
        alias = profile.alias
        paths = extension_paths(profile.extras)
        if alias:
            paths.extend(extension_paths(alias.extras, "$.alias"))
        self._tell(
            "connection_profiles.migrated" if migrated else "connection_profiles.saved", paths=paths
        )
        book = self._ctx.aliases
        t = self._ctx.t
        if (
            alias
            and book
            and messages.ask(
                self,
                self.windowTitle(),
                t("connection_profiles.offer", name=alias.alias, device=alias.key.value),
                [
                    (t("connection_profiles.add"), "accept"),
                    (t("connection_profiles.skip"), "reject"),
                ],
                default=1,
            )
            == 0
        ):
            import_names(self, self._ctx, book, AliasRegistry((alias,)), self.push)
