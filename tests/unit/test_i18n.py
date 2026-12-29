"""i18n engine: formatter grammar, CLDR plurals, catalogue checks, translator."""

from __future__ import annotations

import pytest

from protobench.application.i18n.catalogue import (
    MAX_BYTES,
    MAX_DEPTH,
    MAX_TEXT,
    Catalogue,
    CatalogueError,
    load_catalogue,
)
from protobench.application.i18n.format import (
    TemplateError,
    format_text,
    format_value,
    parse_template,
    placeholders,
)
from protobench.application.i18n.plural import category, operands, required_categories
from protobench.application.i18n.translator import Translator, pick_language

HEAD_EN = 'format = 1\nlanguage = "en"\nplural = "en"\n'


def cat(body: str, head: str = HEAD_EN) -> Catalogue:
    return load_catalogue((head + body).encode("utf-8"))


# ----- formatter -------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("template", "args", "expected"),
    [
        ("plain", {}, "plain"),
        ("{a} and {b_2}", {"a": 1, "b_2": "x"}, "1 and x"),
        ("{{literal}} {a}", {"a": "v"}, "{literal} v"),
        ("}}{{", {}, "}{"),
        ("{missing}", {}, "{missing}"),
        ("{n}", {"n": 2.0}, "2.0"),
        ("{n}", {"n": 2.5}, "2.5"),
        ("", {}, ""),
    ],
)
def test_format_text(template: str, args: dict[str, object], expected: str) -> None:
    assert format_text(template, args) == expected


@pytest.mark.parametrize(
    ("template", "position"),
    [
        ("{", 0),
        ("a}", 1),
        ("{0}", 0),
        ("x{a.b}", 1),
        ("{a[0]}", 0),
        ("{}", 0),
        ("{0.__class__}", 0),
        ("{a!r}", 0),
        ("{a:>3}", 0),
        ("{" + "a" * 65 + "}", 0),
    ],
)
def test_bad_templates_are_refused(template: str, position: int) -> None:
    with pytest.raises(TemplateError) as info:
        parse_template(template)
    assert info.value.position == position


def test_placeholders() -> None:
    assert placeholders("{a} {b} {a} {{c}}") == frozenset({"a", "b"})
    assert placeholders("x" * 3) == frozenset()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3, "3"),
        (3.0, "3.0"),
        (-0.5, "-0.5"),
        (1e16, "1e+16"),
        (float("inf"), "inf"),
        (float("nan"), "nan"),
        ("s", "s"),
        (True, "True"),
    ],
)
def test_format_value_uses_a_decimal_point(value: object, expected: str) -> None:
    assert format_value(value) == expected


# ----- plurals ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("number", "expected"),
    [(0, (0, 0)), (-7, (7, 0)), (1.5, (1, 1)), ("1.0", (1, 1)), ("2.50", (2, 2)), ("12", (12, 0))],
)
def test_operands(number: int | float | str, expected: tuple[int, int]) -> None:
    assert operands(number) == expected


@pytest.mark.parametrize("bad", [True, float("inf"), float("nan"), "abc", "inf", "NaN", ""])
def test_operands_refuse_non_numbers(bad: object) -> None:
    with pytest.raises(ValueError):
        operands(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("number", "ru", "en"),
    [
        (0, "many", "other"),
        (1, "one", "one"),
        (2, "few", "other"),
        (4, "few", "other"),
        (5, "many", "other"),
        (11, "many", "other"),
        (12, "many", "other"),
        (14, "many", "other"),
        (21, "one", "other"),
        (22, "few", "other"),
        (25, "many", "other"),
        (101, "one", "other"),
        (111, "many", "other"),
        (112, "many", "other"),
        (1.5, "other", "other"),
        ("1.0", "other", "other"),
        (-1, "one", "one"),
    ],
)
def test_cldr_categories(number: int | float | str, ru: str, en: str) -> None:
    assert category("ru", number) == ru
    assert category("en", number) == en


def test_required_categories() -> None:
    assert required_categories("ru") == frozenset({"one", "few", "many", "other"})
    assert required_categories("en") == frozenset({"one", "other"})


# ----- catalogue -------------------------------------------------------------------------
def test_catalogue_flattens_tables_and_plurals() -> None:
    catalogue = cat('[menu.file]\nopen = "Open"\n[files]\none = "{count} file"\nother = "x"\n')
    assert catalogue.language == "en"
    assert catalogue.plural == "en"
    assert catalogue.messages["menu.file.open"] == "Open"
    assert catalogue.messages["files"] == {"one": "{count} file", "other": "x"}


def test_a_table_with_some_category_names_is_not_a_plural() -> None:
    catalogue = cat('[group]\none = "a"\nlabel = "b"\n')
    assert catalogue.messages["group.one"] == "a"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"\xff", "syntax"),
        (b"= broken", "syntax"),
        (b'format = 2\nlanguage = "en"\nplural = "en"\n', "format"),
        (b'format = 1\nlanguage = "EN"\nplural = "en"\n', "language"),
        (b'format = 1\nlanguage = 3\nplural = "en"\n', "language"),
        (b'format = 1\nlanguage = "en"\nplural = "xx"\n', "plural_rule"),
        ((HEAD_EN + 'Bad = "x"\n').encode(), "bad_key"),
        ((HEAD_EN + "n = 3\n").encode(), "not_text"),
        ((HEAD_EN + 'a = "{x.y}"\n').encode(), "bad_template"),
        ((HEAD_EN + f'a = "{"x" * (MAX_TEXT + 1)}"\n').encode(), "text_too_long"),
        ((HEAD_EN + '[p]\none = "a"\nfew = "b"\nother = "c"\n').encode(), "plural_forms"),
        ((HEAD_EN + '[p]\nother = "c"\n').encode(), "plural_forms"),
        (b" " * (MAX_BYTES + 1), "too_large"),
    ],
)
def test_catalogue_refusals(data: bytes, code: str) -> None:
    with pytest.raises(CatalogueError) as info:
        load_catalogue(data)
    assert info.value.code == code


def test_catalogue_depth_limit() -> None:
    deep = "[" + ".".join(f"t{i}" for i in range(MAX_DEPTH)) + ']\nk = "v"\n'
    with pytest.raises(CatalogueError) as info:
        cat(deep)
    assert info.value.code == "too_deep"
    ok = "[" + ".".join(f"t{i}" for i in range(MAX_DEPTH - 1)) + ']\nk = "v"\n'
    assert len(cat(ok).messages) == 1


def test_catalogue_key_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.application.i18n import catalogue as module

    monkeypatch.setattr(module, "MAX_KEYS", 2)
    with pytest.raises(CatalogueError) as info:
        cat('a = "1"\nb = "2"\nc = "3"\n')
    assert info.value.code == "too_many_keys"
    assert str(info.value) == "too_many_keys"


def test_catalogue_error_text_names_the_key() -> None:
    assert str(CatalogueError("bad_key", "a.B")) == "bad_key: a.B"


def test_shipped_catalogues_have_the_same_keys(catalogues: dict[str, Catalogue]) -> None:
    assert set(catalogues) == {"en", "ru"}
    assert set(catalogues["en"].messages) == set(catalogues["ru"].messages)


# ----- translator ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("locale", "expected"),
    [("ru_RU", "ru"), ("ru-RU", "ru"), ("RU", "ru"), ("en_US", "en"), ("de_DE", "en"), ("", "en")],
)
def test_pick_language(locale: str, expected: str) -> None:
    assert pick_language(locale, frozenset({"en", "ru"})) == expected


def make_translator(language: str = "ru") -> Translator:
    en = cat('a = "A {x}"\nonly_en = "E"\n[files]\none = "{count} file"\nother = "{count} files"\n')
    ru = cat(
        'a = "RA {x}"\n[files]\none = "o{count}"\nfew = "f{count}"\nmany = "m{count}"\n'
        'other = "x{count}"\n',
        'format = 1\nlanguage = "ru"\nplural = "ru"\n',
    )
    return Translator({"en": en, "ru": ru}, language)


def test_translator_lookup_fallback_and_missing(caplog: pytest.LogCaptureFixture) -> None:
    tr = make_translator()
    assert tr.language == "ru"
    assert tr.languages() == ("en", "ru")
    assert tr.t("a", x=1) == "RA 1"
    assert tr.t("only_en") == "E"
    assert tr.t("no.such") == "no.such"
    assert tr.t("no.such") == "no.such"
    assert tr.missing == frozenset({"no.such"})
    assert caplog.text.count("no.such") == 1


def test_optional_lookup_checks_language_and_fallback_without_reporting_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    en = cat('only_en = "E"\n')
    ru = cat('only_ru = "R"\n', 'format = 1\nlanguage = "ru"\nplural = "ru"\n')
    tr = Translator({"en": en, "ru": ru}, "ru")
    assert tr.has_message("only_ru")
    assert tr.has_message("only_en")
    assert not tr.has_message("absent")
    tr.set_language("en")
    assert not tr.has_message("only_ru")
    assert not tr.missing and not caplog.records


def test_translator_key_placeholder_does_not_clash() -> None:
    en = cat('k = "{key} belongs to {owner}"\n')
    tr = Translator({"en": en}, "en")
    assert tr.t("k", key="Ctrl+W", owner="close") == "Ctrl+W belongs to close"
    assert tr.tn("k", 1, key="a", owner="b") == "a belongs to b"


@pytest.mark.parametrize(
    ("count", "expected"),
    [(1, "o1"), (3, "f3"), (5, "m5"), (21, "o21"), (1.5, "x1.5"), (2.0, "x2.0")],
)
def test_translator_plurals(count: int | float, expected: str) -> None:
    assert make_translator().tn("files", count) == expected


@pytest.mark.parametrize("count", [True, None, "abc", float("inf"), object()])
def test_plural_with_a_strange_count_uses_other(count: object) -> None:
    tr = make_translator()
    assert tr.t("files", count=count).startswith("x")


def test_plural_without_count_uses_zero() -> None:
    assert make_translator().t("files") == "m{count}"


def test_set_language_notifies_and_unsubscribes() -> None:
    tr = make_translator("en")
    seen: list[str] = []
    unsubscribe = tr.subscribe(seen.append)
    tr.set_language("en")
    tr.set_language("ru")
    assert seen == ["ru"]
    assert tr.tn("files", 1) == "o1"
    unsubscribe()
    unsubscribe()
    tr.set_language("en")
    assert seen == ["ru"]
    with pytest.raises(ValueError):
        tr.set_language("de")


def test_translator_needs_english_and_falls_back_for_unknown_language() -> None:
    ru = cat('a = "x"\n', 'format = 1\nlanguage = "ru"\nplural = "ru"\n')
    with pytest.raises(ValueError):
        Translator({"ru": ru}, "ru")
    assert make_translator("de").language == "en"
