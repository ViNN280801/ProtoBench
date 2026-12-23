from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from protobench import lazy
from protobench.application.frame_blocks import (
    context_for,
    move_block,
    set_byte_rule,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.domain.model.rules import SetByte
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.preview import Preview
from protobench.presentation.protocol.table import COLUMNS, Commands
from protobench.presentation.protocol.properties import Properties


def _draft() -> Draft:
    return Draft(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "w22ui", "name": "W22 UI"},
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "pre", "kind": "const", "bytes": "02"},
                        {"id": "code", "kind": "code"},
                        {"id": "tail", "kind": "const", "bytes": "03"},
                    ]
                }
            },
            "commands": [
                {"id": "a", "name": "A", "code": "10"},
                {"id": "b", "name": "B", "code": "20"},
            ],
        }
    )


def test_details_rule_removal_undo_redo_retarget_and_retranslate(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    t = ui_ctx.t
    area = ProtocolArea(ui_ctx)
    try:
        draft = _draft()
        area._push(draft, Row("commands", "a"), "edit")
        area.row = Row("commands", "a")
        area.block_target = "command"
        area._block_byte_rule(0, 0x5B, "wire")
        rule_id = area.draft.tree()["commands"][0]["overrides"]["rules"][0]["id"]
        count_after_add = area.history.stack.count()
        files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
        checked = files.check(area.draft, "a", None)
        area.details.show_row(area.draft, area.row, None, checked)
        assert area.details.remove_rule_btn.isEnabled() is False
        assert t("blocks.rule.select_first") == area.details.remove_rule_btn.toolTip()
        item = next(
            area.details.rules_list.item(i)
            for i in range(area.details.rules_list.count())
            if area.details.rules_list.item(i).data(Qt.ItemDataRole.UserRole) == rule_id
        )
        area.details.rules_list.setCurrentItem(item)
        assert area.details.remove_rule_btn.isEnabled()
        area.details.remove_rule_btn.click()
        rules_now = area.draft.tree()["commands"][0].get("overrides", {}).get("rules", [])
        assert all(r["id"] != rule_id for r in rules_now)
        assert area.history.stack.count() == count_after_add + 1  # one undo step
        area.history.stack.undo()
        assert any(
            r["id"] == rule_id for r in area.draft.tree()["commands"][0]["overrides"]["rules"]
        )
        area.history.stack.redo()
        assert all(
            r["id"] != rule_id
            for r in area.draft.tree()["commands"][0].get("overrides", {}).get("rules", [])
        )

        # Retarget presentation after moving pre to the end.
        area._block_byte_rule(0, 0x5B, "wire")
        ctx = context_for(area.draft, area.row)
        moved = move_block(area.draft, ctx, "pre", None)
        assert moved is not None
        c2 = files.check(moved, "a", None)
        area.details.show_row(moved, area.row, None, c2)
        texts = [
            area.details.rules_list.item(i).text() for i in range(area.details.rules_list.count())
        ]
        assert any(t("blocks.rule.retargeted_mark") in s for s in texts)

        # Out-of-range rule remains visible with a warning mark and removable.
        d_out = set_byte_rule(area.draft, context_for(area.draft, area.row), 50, 0x11, stage="wire")
        assert d_out is not None
        c_out = files.check(d_out, "a", None)
        area.details.show_row(d_out, area.row, None, c_out)
        out_items = [
            area.details.rules_list.item(i) for i in range(area.details.rules_list.count())
        ]
        assert any(t("blocks.rule.out_of_range_mark") in it.text() for it in out_items)

        ui_ctx.translator.set_language("ru")
        area.details.retranslate()
        assert area.details.remove_rule_btn.text() == t("blocks.rule.remove")
        ui_ctx.translator.set_language("en")
        area.details.retranslate()
    finally:
        ui_ctx.translator.set_language("en")
        area.close()
        area.deleteLater()
        QApplication.processEvents()


def test_one_send_preview_controls_non_persistent_and_adaptive_screenshots(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    draft = _draft()
    before = draft.tree()
    parent = QWidget()
    preview = Preview(ui_ctx, parent)
    out_dir = Path("build/w22-screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        preview.one_send_index.setText("0")
        preview.one_send_value.setText("5B")
        preview.one_send_stage.setCurrentIndex(2)  # wire
        preview.one_send_add.click()
        one_send = preview.send_overrides()
        assert one_send is not None
        first_rule = one_send.rules[0]
        assert isinstance(first_rule, SetByte) and first_rule.value == 0x5B
        checked = files.check(draft, "b", None, send=one_send)
        assert checked.frame.issues == () and checked.frame.wire[0] == 0x5B
        assert draft.tree() == before
        assert "5B" not in preview.hex_line.text() or preview.hex_line.text().startswith("5B")

        # Invalid input never changes active rules.
        preview.one_send_value.setText("GG")
        preview.one_send_add.click()
        assert preview.send_overrides() == one_send

        for lang in ("en", "ru"):
            ui_ctx.translator.set_language(lang)
            preview.retranslate()
            assert preview.one_send_add.text() == ui_ctx.t("blocks.one_send.add")
            for theme in ("light", "dark"):
                try:
                    ui_ctx.themes.apply(theme)
                except Exception:
                    pass
                for size in ((960, 600), (1400, 900)):
                    preview.resize(*size)
                    preview.update_frame(checked)
                    preview.update_context(
                        before, context_for(draft, Row("commands", "b")), ("command", "protocol")
                    )
                    QApplication.processEvents()
                    scale = (
                        "200" if __import__("os").environ.get("QT_SCALE_FACTOR") == "2" else "100"
                    )
                    name = f"onesend_{lang}_{theme}_{size[0]}x{size[1]}_{scale}.png"
                    assert preview.grab().save(str(out_dir / name))
        preview.one_send_clear.click()
        assert preview.send_overrides() is None and not preview.one_send_clear.isEnabled()
    finally:
        ui_ctx.translator.set_language("en")
        try:
            ui_ctx.themes.apply("light")
        except Exception:
            pass
        preview.close()
        preview.deleteLater()
        parent.close()
        parent.deleteLater()


def test_rule_summaries_empty_state_and_byte_tooltips(ui_ctx: UiContext, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    draft = _draft()
    ctx = context_for(draft, Row("commands", "a"))
    d1 = set_byte_rule(draft, ctx, -1, 0x5B, stage="wire")
    assert d1 is not None
    # Add an insert rule directly through Draft tree for summary branch.
    tree = d1.tree()
    rules = tree["commands"][0]["overrides"]["rules"]
    rules.append({"id": "ins_rule", "stage": "wire", "op": "insert", "index": 1, "bytes": "99"})
    rules.append({"id": "del_rule", "stage": "wire", "op": "remove", "index": 0, "count": 1})
    d2 = Draft(tree)
    checked = files.check(d2, "a", None)
    pp = QWidget()
    props = Properties(ui_ctx, lambda r, p, v: None, pp)
    try:
        props.show_row(d2, Row("commands", "a"), None, checked)
        all_text = "\n".join(
            props.rules_list.item(i).text() for i in range(props.rules_list.count())
        )
        assert "ins_rule" not in all_text  # summaries are user phrasing, not raw ids only
        assert "99" in all_text and ui_ctx.t("blocks.rule.remove_op", index=0, count=1) in all_text
        props.show_row(d2, Row(), None, None)
        assert props.rules_list.count() >= 1
        # Provenance tooltip includes byte sources and rule id.
        pv_parent = QWidget()
        preview = Preview(ui_ctx, pv_parent)
        preview.update_context(d2.tree(), ctx, ("command",))
        preview.update_frame(files.check(d1, "a", None))
        cells = [c for c in preview.canvas.list_model.cells if c.provenance]
        assert cells
        tip = preview.canvas._cell_tooltip(cells[0])
        assert cells[0].provenance[0][2] in tip
        preview.close()
        preview.deleteLater()
        pv_parent.close()
        pv_parent.deleteLater()
        # Invalid range one-send input path.
        pv2_parent = QWidget()
        preview2 = Preview(ui_ctx, pv2_parent)
        preview2.one_send_index.setText("99999999")
        preview2.one_send_value.setText("0x16")
        preview2._add_one_send()
        assert preview2.send_overrides() is None
        preview2.one_send_value.setText("0x5B")
        preview2.one_send_index.setText("-1")
        preview2._add_one_send()
        assert preview2.send_overrides() is not None
        preview2._clear_one_send()
        preview2._clear_one_send()  # second clear is a no-op branch
        preview2.close()
        preview2.deleteLater()
        pv2_parent.close()
        pv2_parent.deleteLater()
    finally:
        props.close()
        props.deleteLater()
        pp.close()
        pp.deleteLater()


def test_s3_table_marks_command_and_group_overrides_not_defaults(ui_ctx: UiContext) -> None:
    draft = Draft(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "s3tab", "name": "S3 table"},
            "defaults": {"layout": {"blocks": [{"id": "pre", "kind": "const", "bytes": "02"}]}},
            "groups": [
                {"id": "g", "name": "G", "overrides": {"settings": {"byte_order": "little"}}}
            ],
            "commands": [
                {
                    "id": "a",
                    "name": "A",
                    "code": "10",
                    "overrides": {
                        "rules": [
                            {
                                "id": "ra",
                                "stage": "logical",
                                "op": "set",
                                "index": -1,
                                "value": "16",
                            }
                        ]
                    },
                },
                {"id": "b", "name": "B", "code": "20", "group": "g"},
                {"id": "c", "name": "C", "code": "30"},
            ],
        }
    )
    parent = QWidget()
    model = Commands(ui_ctx, draft, lambda r, p, v: None, parent)
    col = COLUMNS.index("overrides")
    values = {}
    for r, section_row in enumerate(model.rows):
        if model.rows[r].section == "commands":
            values[section_row.key] = model.data(model.index(r, col), Qt.ItemDataRole.DisplayRole)
    assert values.get("a") == "◆" and values.get("b") == "◆" and values.get("c") == ""
    parent.close()
    parent.deleteLater()


def test_protocol_area_invalid_code_keeps_rules_panel_safe(ui_ctx: UiContext) -> None:
    area = ProtocolArea(ui_ctx)
    try:
        area.add_command.click()
        row = area.row
        area.change(row, "code", "xx")
        area.details.show_row(area.draft, row, None, None)
        area.details.update_rules()
        assert area.details.rules_list.count() >= 1
    finally:
        area.close()
        area.deleteLater()
        QApplication.processEvents()


def _pump_for_checked(area: ProtocolArea) -> None:
    import time

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if area.checked is not None and area._checking is None:
            return
        time.sleep(0.01)


def test_f1_one_send_scoped_to_command_switch_and_clear(ui_ctx: UiContext, tmp_path: Path) -> None:
    from protobench.application.frame_blocks import context_for

    t = ui_ctx.t
    tree = _draft().tree()
    tree["defaults"]["layout"]["blocks"].insert(1, {"id": "addr", "kind": "const", "bytes": "01"})
    tree["groups"] = [{"id": "g", "name": "G"}]
    area = ProtocolArea(ui_ctx)
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    try:
        draft = Draft(tree)
        before = draft.tree()
        area._push(draft, Row("commands", "a"), "edit")
        area.select(Row("commands", "a"))
        pv = area.blocks
        b_wire_before = files.check(area.draft, "b", None).frame.wire
        assert b_wire_before[0] == 0x02

        pv.one_send_index.setText("0")
        pv.one_send_value.setText("5B")
        pv.one_send_stage.setCurrentIndex(2)
        pv.one_send_add.click()
        assert pv.send_overrides() is not None

        area.select(Row("commands", "b"))
        assert pv.send_overrides() is None
        _pump_for_checked(area)
        assert area.checked is not None and area.checked.frame is not None
        assert area.checked.frame.wire == b_wire_before

        area.select(Row("commands", "a"))
        assert pv.send_overrides() is None  # clear-on-switch model: no stale rules on return
        pv.one_send_index.setText("0")
        pv.one_send_value.setText("5B")
        pv.one_send_add.click()
        assert pv.send_overrides() is not None

        area.select(Row("groups", "g"))
        assert pv.send_overrides() is None  # non-command row never inherits command A rules

        area.select(Row("commands", "a"))
        pv.one_send_index.setText("1")
        pv.one_send_value.setText("7E")
        pv.one_send_add.click()
        ui_ctx.translator.set_language("ru")
        pv.retranslate()
        assert pv.one_send_stage.itemData(2) == "wire"
        assert pv.one_send_state.text() == t("blocks.one_send.active", count=1)
        ui_ctx.translator.set_language("en")
        pv.retranslate()
        pv.one_send_index.setText("99")
        pv.one_send_clear.click()
        assert pv.send_overrides() is None
        assert pv.one_send_index.text() == "" and pv.one_send_value.text() == ""
        assert pv.one_send_state.text() == t("blocks.one_send.hint")
        assert not pv.one_send_clear.isEnabled()

        pv.one_send_index.setText("0")
        pv.one_send_value.setText("5B")
        pv.one_send_stage.setCurrentIndex(2)
        pv.one_send_add.click()
        for ext in ("json", "yaml", "ini"):
            target = tmp_path / f"one.{ext}"
            files.save(area.draft, target, None)
            assert "one_send_" not in target.read_text(encoding="utf-8")
        assert area.draft.tree() == before
        assert context_for(area.draft, Row("commands", "a")).command_id == "a"
    finally:
        ui_ctx.translator.set_language("en")
        area.close()
        area.deleteLater()
        QApplication.processEvents()


def test_f2_qt_remove_inherited_rule_uses_disable_rules_and_undo(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    t = ui_ctx.t
    tree = _draft().tree()
    tree["defaults"]["rules"] = [
        {"id": "proto_r", "stage": "logical", "op": "set", "index": 1, "value": "AA"}
    ]
    tree["groups"] = [{"id": "g", "name": "G"}]
    tree["commands"][0]["group"] = "g"
    tree["commands"].append({"id": "c", "name": "C", "code": "30"})
    area = ProtocolArea(ui_ctx)
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    try:
        area._push(Draft(tree), Row("commands", "a"), "edit")
        area.select(Row("commands", "a"))
        area.details.show_row(area.draft, area.row, None, files.check(area.draft, "a", None))
        item = next(
            area.details.rules_list.item(i)
            for i in range(area.details.rules_list.count())
            if area.details.rules_list.item(i).data(Qt.ItemDataRole.UserRole) == "proto_r"
        )
        area.details.rules_list.setCurrentItem(item)
        assert area.details.remove_rule_btn.toolTip() == t("blocks.rule.disable_hint")

        count_before = area.history.stack.count()
        area.details.remove_rule_btn.click()
        now = area.draft.tree()
        assert [r["id"] for r in now["defaults"]["rules"]] == ["proto_r"]
        assert now["commands"][0]["overrides"]["disable_rules"] == ["proto_r"]
        assert area.history.stack.count() == count_before + 1
        area.history.stack.undo()
        assert not area.draft.tree()["commands"][0].get("overrides", {}).get("disable_rules")
        area.history.stack.redo()
        assert area.draft.tree()["commands"][0]["overrides"]["disable_rules"] == ["proto_r"]
        area.history.stack.undo()
        assert not area.draft.tree()["commands"][0].get("overrides", {}).get("disable_rules")

        area.select(Row("groups", "g"))
        area.details.show_row(
            area.draft, Row("groups", "g"), None, files.check(area.draft, "a", None)
        )
        gitem = next(
            area.details.rules_list.item(i)
            for i in range(area.details.rules_list.count())
            if area.details.rules_list.item(i).data(Qt.ItemDataRole.UserRole) == "proto_r"
        )
        area.details.rules_list.setCurrentItem(gitem)
        assert area.details.remove_rule_btn.toolTip() == t("blocks.rule.disable_hint")
        area.details.remove_rule_btn.click()
        gtree = area.draft.tree()
        assert [r["id"] for r in gtree["defaults"]["rules"]] == ["proto_r"]
        assert gtree["groups"][0]["overrides"]["disable_rules"] == ["proto_r"]

        # Own command rule removal still deletes only from the owning scope.
        own_ctx = context_for(area.draft, Row("commands", "b"), "command")
        with_own = set_byte_rule(area.draft, own_ctx, 0, 0x5B, stage="wire")
        assert with_own is not None
        area._push(with_own, Row("commands", "b"), "edit")
        area.select(Row("commands", "b"))
        area.details.show_row(area.draft, area.row, None, files.check(area.draft, "b", None))
        own_id = with_own.tree()["commands"][1]["overrides"]["rules"][0]["id"]
        bitem = next(
            area.details.rules_list.item(i)
            for i in range(area.details.rules_list.count())
            if area.details.rules_list.item(i).data(Qt.ItemDataRole.UserRole) == own_id
        )
        area.details.rules_list.setCurrentItem(bitem)
        assert area.details.remove_rule_btn.toolTip() == t("blocks.rule.remove_hint")
        area.details.remove_rule_btn.click()
        b_over = area.draft.tree()["commands"][1]["overrides"]
        assert all(r["id"] != own_id for r in b_over.get("rules", []))
    finally:
        area.close()
        area.deleteLater()
        QApplication.processEvents()
