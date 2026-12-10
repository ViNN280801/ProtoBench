"""UiContext: translation shortcuts and issue texts."""

from __future__ import annotations

import dataclasses

import pytest

from protobench.domain.checksums import Rejected, make_crc_params
from protobench.domain.validation import issue
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def test_t_matches_translator(ui_ctx: UiContext) -> None:
    assert ui_ctx.t("common.close") == ui_ctx.translator.t("common.close")
    ui_ctx.translator.set_language("ru")
    assert ui_ctx.t("common.close") == ui_ctx.translator.t("common.close")


def test_t_fills_placeholders(ui_ctx: UiContext) -> None:
    assert ui_ctx.version in ui_ctx.t("splash.version", version=ui_ctx.version)
    assert "3" in ui_ctx.t("settings.startup.dropped", count=3)


def test_issue_text_uses_code_and_arguments(ui_ctx: UiContext) -> None:
    found = issue("settings.startup.dropped", count=7)
    assert ui_ctx.issue_text(found) == ui_ctx.t("settings.startup.dropped", count=7)
    assert "7" in ui_ctx.issue_text(found)


def test_issue_text_follows_language(ui_ctx: UiContext) -> None:
    found = issue("settings.startup.reset")
    english = ui_ctx.issue_text(found)
    ui_ctx.translator.set_language("ru")
    assert ui_ctx.issue_text(found) != english


def test_issue_text_translates_the_crc_range_field_key(ui_ctx: UiContext) -> None:
    found = make_crc_params(8, 0x07, 0x100, False, False, 0)
    assert isinstance(found, Rejected)
    stored = found.issues[0]
    ui_ctx.translator.set_language("en")
    english = ui_ctx.issue_text(stored)
    assert "Initial value" in english
    assert "checksum.field." not in english
    ui_ctx.translator.set_language("ru")
    russian = ui_ctx.issue_text(stored)
    assert ui_ctx.t("checksum.field.init") in russian
    assert "checksum.field." not in russian
    assert stored.arguments()["field"] == "checksum.field.init"


def test_context_can_be_replaced_field_wise(ui_ctx: UiContext) -> None:
    other = dataclasses.replace(ui_ctx, startup_issues=(issue("settings.startup.reset"),))
    assert other.startup_issues and not ui_ctx.startup_issues
    assert other.settings is ui_ctx.settings
