"""Binding table, Hold panel and cleanup result banner for the experiment tab."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QPushButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.program.runner import CleanupVerdict
from protobench.presentation.program_tab.labels import (
    TFunc,
    blank_t,
    role_state_text,
    verdict_text,
)


@dataclass(frozen=True, slots=True)
class SessionChoice:
    session_id: str
    title: str
    protocol_id: str = ""
    channel: str = ""

    def matches(self, protocol_id: str) -> bool:
        return bool(self.protocol_id) and self.protocol_id == protocol_id


class BindingPanel(QWidget):
    """One row per role with session chooser, channel, state and compatibility."""

    COLUMNS = ("role", "protocol", "session", "channel", "state", "compat")

    def __init__(
        self,
        on_rebind: Callable[[str, str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("programs_binding_panel")
        self._t: TFunc = blank_t
        self._on_rebind = on_rebind
        self._loading = False
        self._role_ids: list[str] = []
        self._session_combos: dict[str, QComboBox] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.table = QTableWidget(0, len(self.COLUMNS), self)
        self.table.setObjectName("programs_binding_table")
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.title_label)
        layout.addWidget(self.table)

    def retranslate(self, t: TFunc) -> None:
        self._t = t
        self.title_label.setText(t("programs.bind.title"))
        self.table.setHorizontalHeaderLabels([t(f"programs.bind.column.{c}") for c in self.COLUMNS])
        self.table.setAccessibleName(t("programs.bind.title"))

    def set_state(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str],
        choices: Sequence[SessionChoice],
        role_states: Mapping[str, str],
        *,
        locked: bool,
    ) -> None:
        t = self._t
        self._loading = True
        try:
            for previous in self._session_combos.values():
                previous.hide()
            self.table.setRowCount(len(document.roles))
            self._session_combos = {}
            for row, role in enumerate(document.roles):
                bound = bindings.get(role.id, "")
                self.table.setItem(row, 0, QTableWidgetItem(role.title or role.id))
                self.table.setItem(row, 1, QTableWidgetItem(role.protocol.id))
                combo = QComboBox(self.table)
                combo.setObjectName(f"bind_session_{role.id}")
                combo.addItem(t("programs.bind.compat.unbound"), "")
                chosen_index = 0
                compatible = [ch for ch in choices if ch.matches(role.protocol.id)]
                for ch in compatible:
                    combo.addItem(ch.title, ch.session_id)
                    if ch.session_id == bound:
                        chosen_index = combo.count() - 1
                if bound and chosen_index == 0:
                    # Bound session not currently open/compatible: keep it visible for unbind.
                    combo.insertItem(1, bound, bound)
                    chosen_index = 1
                combo.setCurrentIndex(chosen_index)
                combo.setEnabled(not locked and combo.count() > 1)
                combo.currentIndexChanged.connect(partial(self._combo_changed_idx, role.id, combo))
                self.table.setCellWidget(row, 2, combo)
                self._session_combos[role.id] = combo

                chosen = next((ch for ch in choices if ch.session_id == bound), None)
                channel = chosen.channel if chosen is not None else ""
                state_text = role_state_text(role_states.get(role.id, "unbound"), t)
                if not bound:
                    compat = t("programs.bind.compat.unbound")
                elif chosen is None or not chosen.matches(role.protocol.id):
                    compat = t("programs.bind.compat.missing")
                else:
                    compat = t("programs.bind.compat.ok")
                self.table.setItem(row, 3, QTableWidgetItem(channel))
                self.table.setItem(row, 4, QTableWidgetItem(state_text))
                self.table.setItem(row, 5, QTableWidgetItem(compat))
        finally:
            self._loading = False

    def _combo_changed_idx(self, role_id: str, combo: QComboBox, _index: int) -> None:
        self._combo_changed(role_id, combo)

    def _combo_changed(self, role_id: str, combo: QComboBox) -> None:
        if self._loading:
            return
        session_id = combo.currentData()
        self._on_rebind(role_id, session_id if isinstance(session_id, str) else "")

    def update_states(self, role_states: Mapping[str, str], locked: bool) -> None:
        for row, role_id in enumerate(self._role_ids_from_table()):
            item = self.table.item(row, 4)
            if item is not None:
                item.setText(role_state_text(role_states.get(role_id, "unbound"), self._t))
            combo = self._session_combos.get(role_id)
            if combo is not None:
                combo.setEnabled(not locked and combo.count() > 1)

    def _role_ids_from_table(self) -> list[str]:
        return list(self._session_combos.keys())

    def combo_for_role(self, role_id: str) -> QComboBox | None:
        return self._session_combos.get(role_id)


class HoldPanel(QFrame):
    """Hold banner with reason, role/step context, timeout countdown and choices."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("programs_hold_panel")
        self.setProperty("role", "banner")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._t: TFunc = blank_t
        self._ctx_text = ""
        self._reason = ""
        self._choice_sig: tuple[tuple[str, str], ...] = ()
        self._feedback: tuple[str, dict[str, object]] | None = None

        layout = QVBoxLayout(self)
        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.context_label = QLabel(self)
        self.context_label.setWordWrap(True)
        self.reason_label = QLabel(self)
        self.reason_label.setWordWrap(True)
        self.timeout_label = QLabel(self)
        self.timeout_label.setWordWrap(True)

        buttons = QHBoxLayout()
        self.retry_button = QPushButton(self)
        self.retry_button.setObjectName("programs_hold_retry")
        self.skip_button = QPushButton(self)
        self.skip_button.setObjectName("programs_hold_skip")
        self.reconnect_button = QPushButton(self)
        self.reconnect_button.setObjectName("programs_hold_reconnect")
        self.stop_button = QPushButton(self)
        self.stop_button.setObjectName("programs_hold_stop")
        for b in (
            self.retry_button,
            self.skip_button,
            self.reconnect_button,
            self.stop_button,
        ):
            buttons.addWidget(b)
        buttons.addStretch(1)

        rebind_row = QHBoxLayout()
        self.rebind_combo = QComboBox(self)
        self.rebind_combo.setObjectName("programs_hold_rebind_combo")
        self.rebind_button = QPushButton(self)
        self.rebind_button.setObjectName("programs_hold_rebind")
        rebind_row.addWidget(self.rebind_combo, 1)
        rebind_row.addWidget(self.rebind_button)
        self.rebind_feedback_label = QLabel(self)
        self.rebind_feedback_label.setObjectName("programs_hold_rebind_feedback")
        self.rebind_feedback_label.setWordWrap(True)

        layout.addWidget(self.title_label)
        layout.addWidget(self.context_label)
        layout.addWidget(self.reason_label)
        layout.addWidget(self.timeout_label)
        layout.addLayout(buttons)
        layout.addLayout(rebind_row)
        layout.addWidget(self.rebind_feedback_label)
        self.setVisible(False)

    def retranslate(self, t: TFunc) -> None:
        self._t = t
        self.title_label.setText(t("programs.hold.title"))
        self.retry_button.setText(t("programs.hold.retry"))
        self.skip_button.setText(t("programs.hold.skip"))
        self.stop_button.setText(t("programs.hold.stop"))
        self.reconnect_button.setText(t("programs.hold.reconnect"))
        self.reconnect_button.setAccessibleName(t("programs.hold.reconnect"))
        self.retry_button.setAccessibleName(t("programs.hold.retry"))
        self.skip_button.setAccessibleName(t("programs.hold.skip"))
        self.stop_button.setAccessibleName(t("programs.hold.stop"))
        self.rebind_button.setText(t("programs.hold.rebind_retry"))
        self.rebind_button.setAccessibleName(t("programs.hold.rebind_retry"))
        self.rebind_combo.setAccessibleName(t("programs.bind.column.session"))
        self.rebind_combo.setToolTip(t("programs.hold.rebind_retry"))
        if self.rebind_combo.count():
            self.rebind_combo.setItemText(0, t("programs.hold.choose_session"))
        if self._feedback is not None:
            key, args = self._feedback
            self.rebind_feedback_label.setText(t(key, **args))
        self.reason_label.setText(t("programs.hold.reason", reason=self._reason))
        self.context_label.setText(self._ctx_text or t("programs.hold.title"))

    def set_rebind_choices(
        self, choices: Sequence[SessionChoice], current_session: str = ""
    ) -> None:
        sig = tuple((ch.session_id, ch.title) for ch in choices)
        if sig == self._choice_sig and self.rebind_combo.count() > 0:
            return
        prev = self.rebind_combo.currentData() or current_session
        self.rebind_combo.blockSignals(True)
        try:
            self.rebind_combo.clear()
            self.rebind_combo.addItem(self._t("programs.hold.choose_session"), "")
            selected = 0
            for ch in choices:
                self.rebind_combo.addItem(ch.title or ch.session_id, ch.session_id)
                if ch.session_id == prev:
                    selected = self.rebind_combo.count() - 1
            self.rebind_combo.setCurrentIndex(selected)
        finally:
            self.rebind_combo.blockSignals(False)
        self._choice_sig = sig

    def set_rebind_feedback(self, key: str, **args: object) -> None:
        self._feedback = (key, dict(args))
        self.rebind_feedback_label.setText(self._t(key, **args))

    def update_hold(
        self, role: str, step_label: str, reason: str, remaining_s: float | None
    ) -> None:
        t = self._t
        self._reason = reason
        self._ctx_text = t("programs.hold.context", role=role, step=step_label)
        self.context_label.setText(self._ctx_text)
        self.reason_label.setText(t("programs.hold.reason", reason=reason))
        if remaining_s is not None:
            self.timeout_label.setText(
                t("programs.hold.timeout", seconds=format(remaining_s, ".1f"))
            )
        else:
            self.timeout_label.setText("")
        self.setVisible(True)


class CleanupPanel(QFrame):
    """Loud cleanup verdict summary that stays until acknowledged (ES 8.3, 9.7)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("programs_cleanup_result")
        self.setProperty("role", "card")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._t: TFunc = blank_t
        self.verdicts: dict[str, CleanupVerdict] = {}
        self.acknowledged = True
        self._progress: tuple[int, int] | None = None
        self._unconfirmed: dict[str, tuple[str, ...]] = {}

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.ack_button = self._make_ack()
        top.addWidget(self.title_label, 1)
        top.addWidget(self.ack_button)
        self.body_label = QLabel(self)
        self.body_label.setWordWrap(True)
        self.body_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addLayout(top)
        layout.addWidget(self.body_label)
        self.progress_label = QLabel(self)
        self.progress_label.setObjectName("programs_cleanup_stage_progress")
        self.progress_label.setWordWrap(True)
        self.progress_label.setVisible(False)
        layout.addWidget(self.progress_label)
        self.ack_button.clicked.connect(self.acknowledge)
        self.setVisible(False)

    def _make_ack(self) -> QPushButton:
        button = QPushButton(self)
        button.setObjectName("programs_cleanup_ack")
        return button

    def retranslate(self, t: TFunc) -> None:
        self._t = t
        self.title_label.setText(t("programs.cleanup.title"))
        self.ack_button.setText(t("programs.cleanup.ack"))
        self.ack_button.setAccessibleName(t("programs.cleanup.ack"))
        if self._progress is not None:
            stage, total = self._progress
            self.progress_label.setText(
                t("programs.cleanup.stage_progress", stage=stage, total=total)
            )
            self.progress_label.setAccessibleName(
                t("programs.cleanup.stage_progress", stage=stage, total=total)
            )
        self._render()

    def show_progress(
        self,
        stage: int,
        total: int,
        verdicts: Mapping[str, CleanupVerdict] | None = None,
    ) -> None:
        self._progress = (stage, total)
        self._unconfirmed.clear()
        self.verdicts = dict(verdicts or {})
        self.progress_label.setText(
            self._t("programs.cleanup.stage_progress", stage=stage, total=total)
        )
        self.progress_label.setAccessibleName(
            self._t("programs.cleanup.stage_progress", stage=stage, total=total)
        )
        self.progress_label.setVisible(True)
        self._render()
        self.setVisible(True)

    def show_verdicts(
        self,
        verdicts: Mapping[str, CleanupVerdict],
        unconfirmed: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self._progress = None
        self.progress_label.setVisible(False)
        self._unconfirmed = {k: tuple(v) for k, v in (unconfirmed or {}).items() if v}
        self.verdicts = dict(verdicts)
        self.acknowledged = False
        self._render()
        self.setVisible(True)

    def acknowledge(self) -> None:
        self.acknowledged = True
        self.setVisible(False)

    def _set_role(self, role: str) -> None:
        if self.property("role") != role:
            self.setProperty("role", role)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    @property
    def failed(self) -> bool:
        return bool(self._unconfirmed) or any(
            v in (CleanupVerdict.FAILED, CleanupVerdict.NOT_REACHABLE)
            for v in self.verdicts.values()
        )

    def _render(self) -> None:
        t = self._t
        summary = ""
        if self.failed:
            self._set_role("banner")
            summary = t("programs.cleanup.summary_failed")
        elif self._progress is None and CleanupVerdict.DONE in self.verdicts.values():
            self._set_role("cleanupSuccess")
            summary = t("programs.cleanup.summary_ok")
        else:
            self._set_role("card")
        lines = [
            t("programs.cleanup.line", role=rid, verdict=verdict_text(v, t))
            for rid, v in sorted(self.verdicts.items())
        ]
        extra = [
            t("programs.cleanup.unconfirmed_line", role=rid, commands=", ".join(cmds))
            for rid, cmds in sorted(self._unconfirmed.items())
            if cmds
        ]
        self.body_label.setText("\n".join(filter(None, [summary, *lines, *extra])))
